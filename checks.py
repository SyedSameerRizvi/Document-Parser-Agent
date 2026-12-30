"""Opens documents and runs every check that has one exact answer. No AI in this file."""
# Libraries for parsing files, dates, tables and images.
import calendar
import csv
import datetime as dt
import io
import json
import re
import threading
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import cv2
import numpy as np
import openpyxl
import pymupdf
from lxml import etree
from openpyxl.utils import get_column_letter
from PIL import Image, ImageOps

# ---------- Supported formats, templates and reading limits ----------
HERE = Path(__file__).parent
TEMPLATES = json.loads((HERE / "template.json").read_text(encoding="utf-8"))
EXTENSIONS = {"pdf": "PDF", "png": "PNG", "jpg": "JPG", "jpeg": "JPG", "docx": "DOCX", "xlsx": "XLSX", "csv": "CSV"}
MAX_SCANNED_PAGES = 50
MAX_UNZIPPED = 200_000_000
file_lock = threading.Lock()  # PyMuPDF can't be used by two threads at once
UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")
# Libraries write these as the "author"; they are not a person or company.
TOOL_AUTHORS = {"openpyxl", "python-docx", "anonymous", "unspecified", "user"}


# One finding can point to several places, such as two conflicting reference numbers.
@dataclass
class Issue:
    problem: str
    where: str
    certain: bool = True  # False = shown as "needs review", does not fail the document
    marks: list = None  # [(where, text to highlight or None)] for the preview
    why: str = ""  # the reason this is a problem, for the reader

    # Use the reported location when a check supplies no finer highlight.
    def __post_init__(self):
        self.marks = self.marks or [(self.where, None)]


# Shared document state passed from the file reader to the agent, checks and preview.
@dataclass
class Document:
    name: str
    kind: str = "Unknown"
    data: bytes = b""
    issues: list = field(default_factory=list)
    lines: list = field(default_factory=list)  # (where, text)
    images: list = field(default_factory=list)  # (where, image bytes) whose text has to be read
    areas: dict = field(default_factory=dict)  # which part of its page a picture covers, as fractions
    boxes: list = field(default_factory=list)  # (where, text, picture, box as fractions) for text read from images
    sheets: dict = field(default_factory=dict)  # sheet name -> rows
    properties: dict = field(default_factory=dict)  # title / author stored in the file
    incomplete: list = field(default_factory=list)  # reasons why some checks could not run
    readable: bool = True


# ---------- opening files ----------

# Identify the actual file type from its bytes and the contents of Office archives.
def detect_kind(data, extension):
    if data.lstrip()[:5] == b"%PDF-":
        return "PDF"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if data.startswith(b"\xff\xd8\xff"):
        return "JPG"
    if data.startswith(b"PK"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return "Unknown"
        if "word/document.xml" in names:
            return "DOCX"
        if "xl/workbook.xml" in names:
            return "XLSX"
        return "Unknown"
    if extension == "csv" and (b"\0" not in data or data[:2] in UTF16_MARKS):
        return "CSV"
    return "Unknown"


# Validate the upload and dispatch it to the reader for its detected format.
def load(name, data):
    doc = Document(name, data=data)
    extension = Path(name).suffix.lower().lstrip(".")
    claimed = EXTENSIONS.get(extension)

    # Preserve the failure reason and prevent later checks from treating unreadable files as valid.
    def stop(problem, why):
        doc.issues.append(Issue(problem, "whole file", why=why))
        doc.readable = False
        return doc

    if not claimed:
        doc.kind = extension.upper() or "Unknown"
        return stop("Unsupported file type. Use PDF, PNG, JPG, DOCX, XLSX or CSV",
                    "There are no checks for this type of file, so it can't be passed.")
    if not data.strip():
        doc.kind = claimed
        return stop("The file is blank", "The file holds no data at all, so there is nothing to check.")
    doc.kind = detect_kind(data, extension)
    if doc.kind == "Unknown":
        doc.kind = claimed
        return stop(f"The file is damaged or is not really a {claimed} file",
                    f"The contents don't look like a {claimed} file, or like any other type that can be checked.")
    # Report a misleading extension but continue with the detected format.
    if doc.kind != claimed:
        doc.issues.append(Issue(f"The extension is .{extension} but the file is really a {doc.kind}", "file name",
                                why="The name says one type and the contents are another, so other programs may refuse to "
                                    "open it. It may have been renamed by mistake."))
    try:
        {"PDF": _load_pdf, "PNG": _load_image, "JPG": _load_image,
         "DOCX": _load_docx, "XLSX": _load_xlsx, "CSV": _load_csv}[doc.kind](doc)
    except Exception as error:  # parsers raise many different errors on damaged files
        return stop(f"The file could not be opened ({type(error).__name__})",
                    "The file is damaged or protected by a password, so nobody can check what is in it.")
    if not doc.lines and not doc.images:
        return stop("The document is blank", "The file opens, but there is no text or picture in it.")
    return doc


# ---------- PDF and image extraction ----------
def _load_pdf(doc):
    pdf = pymupdf.open(stream=doc.data, filetype="pdf")
    if pdf.needs_pass:
        raise ValueError("password protected")
    doc.properties = {k: pdf.metadata.get(k) for k in ("title", "author")}
    scanned = 0
    # Keep selectable text in page order and queue scans or large illustrations for OCR.
    for number, page in enumerate(pdf, 1):
        text = [line.strip() for line in page.get_text(sort=True).splitlines() if line.strip()]
        pictures = []
        if text:
            doc.lines += [(f"page {number}", line) for line in text]
            # A page can mix typed text with a scan, so large pictures are read too.
            pictures = [(f"page {number} picture", clip) for info in page.get_image_info()
                        if (clip := pymupdf.Rect(info["bbox"]) & page.rect).get_area() > 0.2 * page.rect.get_area()]
        elif page.get_images() or page.get_drawings():
            pictures = [(f"page {number}", page.rect)]
        # Save the image position on its page so OCR results can be placed back on the PDF.
        if pictures:
            scanned += 1
            if scanned <= MAX_SCANNED_PAGES:
                for where, clip in pictures:
                    doc.images.append((where, page.get_pixmap(dpi=150, clip=clip).tobytes("png")))
                    w, h = page.rect.width, page.rect.height
                    doc.areas[where] = (clip.x0 / w, clip.y0 / h, clip.x1 / w, clip.y1 / h)
    if scanned > MAX_SCANNED_PAGES:
        doc.incomplete.append(f"Only the first {MAX_SCANNED_PAGES} of {scanned} scanned pages were read")


# Reject solid-colour images and apply the camera orientation before OCR.
def _load_image(doc):
    image = Image.open(io.BytesIO(doc.data))
    image.load()
    if all(low == high for low, high in image.convert("RGB").getextrema()):
        return  # one flat colour: nothing in it
    if image.getexif().get(0x0112, 1) != 1:  # a phone photo stored sideways
        buffer = io.BytesIO()
        ImageOps.exif_transpose(image).convert("RGB").save(buffer, "PNG")
        doc.images.append(("image", buffer.getvalue()))
    else:
        doc.images.append(("image", doc.data))


# ---------- Office archive and Word XML helpers ----------
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
W15 = "{http://schemas.microsoft.com/office/word/2012/wordml}"


# Check the total expanded size before reading the files in the archive.
def _open_zip(doc):
    archive = zipfile.ZipFile(io.BytesIO(doc.data))
    if sum(item.file_size for item in archive.infolist()) > MAX_UNZIPPED:
        raise ValueError("file is too large once unzipped")
    return archive


# Disable entity expansion and network lookups when parsing uploaded XML.
def _xml(archive, name):
    return etree.fromstring(archive.read(name), etree.XMLParser(resolve_entities=False, no_network=True))


# Word can include a second copy of a drawing for older readers.
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _parts(doc):
    """Yields (area, XML root) for the headers, body, notes and footers of a DOCX."""
    archive = _open_zip(doc)
    pattern = r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml"
    for part in sorted(n for n in archive.namelist() if re.fullmatch(pattern, n)):
        root = _xml(archive, part)
        for copy in list(root.iter(MC_FALLBACK)):  # Word stores text boxes twice
            copy.getparent().remove(copy)
        yield re.sub(r"\d", "", Path(part).stem), root


# Use stable paragraph numbers in the body and named locations for headers and notes.
def _paragraphs(doc):
    for area, root in _parts(doc):
        for number, paragraph in enumerate(root.iter(W + "p"), 1):
            yield (f"paragraph {number}" if area == "document" else area), paragraph


# Keep nested text boxes separate from the surrounding paragraph.
def _own(paragraph, *tags):
    """Matching nodes of this paragraph, without those of a text box nested inside it."""
    return [node for node in paragraph.iter(*(W + tag for tag in tags))
            if next(node.iterancestors(W + "p"), None) is paragraph]


# Join formatted runs into a line while preserving spaces at tabs and breaks.
def _text(element, tag="t"):
    spaces = {W + "tab", W + "br", W + "cr"}
    nodes = _own(element, tag, "tab", "br", "cr") if element.tag == W + "p" else element.iter(W + tag, *spaces)
    return "".join(" " if node.tag in spaces else node.text or "" for node in nodes).strip()


# Extract embedded Word and Excel pictures into the same OCR queue as standalone images.
def _add_pictures(doc, archive):
    """Queues the pictures inside a DOCX or XLSX file to be read."""
    names = [n for n in sorted(archive.namelist()) if re.match(r"(word|xl)/media/.", n)]
    for number, name in enumerate(names, 1):
        try:
            image = Image.open(io.BytesIO(archive.read(name))).convert("RGB")
        except Exception:  # drawing formats such as EMF
            doc.issues.append(Issue("This picture could not be read. Check it by eye", f"picture {number}", certain=False,
                                    why="It is stored in a drawing format that this tool can't read."))
            continue
        if min(image.size) >= 60:  # smaller ones are icons
            buffer = io.BytesIO()
            image.save(buffer, "PNG")
            doc.images.append((f"picture {number}", buffer.getvalue()))


# Read Word paragraphs and the title and author stored in document properties.
def _load_docx(doc):
    archive = _open_zip(doc)
    doc.lines = [(where, _text(p)) for where, p in _paragraphs(doc) if _text(p)]
    if "docProps/core.xml" in archive.namelist():
        for node in _xml(archive, "docProps/core.xml"):
            key = {"title": "title", "creator": "author"}.get(etree.QName(node).localname)
            if key:
                doc.properties[key] = node.text
    _add_pictures(doc, archive)


# ---------- Spreadsheet extraction and row locations ----------
def _load_xlsx(doc):
    _add_pictures(doc, _open_zip(doc))
    # Compare saved values with formula cells to detect a missing calculation result.
    values = openpyxl.load_workbook(io.BytesIO(doc.data), data_only=True)
    formulas = openpyxl.load_workbook(io.BytesIO(doc.data))
    doc.properties = {"title": values.properties.title, "author": values.properties.creator}
    for sheet in values.worksheets:
        rows = [list(row) for row in sheet.iter_rows(min_row=1, min_col=1, values_only=True)]
        for r, row in enumerate(formulas[sheet.title].iter_rows(min_row=1, min_col=1, values_only=True)):
            for c, formula in enumerate(row):
                if formula is not None and rows[r][c] is None:
                    rows[r][c] = "(formula not calculated)"
                    doc.incomplete.append(f"Sheet '{sheet.title}', cell {get_column_letter(c + 1)}{r + 1} holds a "
                                          "formula with no saved result. Open and save the file in Excel first")
        if any(not _blank(cell) for row in rows for cell in row):
            doc.sheets[sheet.title] = rows
    _sheet_lines(doc)


# Decode common spreadsheet exports and infer the separator from the first few rows.
def _load_csv(doc):
    try:
        text = doc.data.decode("utf-16" if doc.data[:2] in UTF16_MARKS else "utf-8-sig")
    except UnicodeDecodeError:
        text = doc.data.decode("cp1252")
    try:
        dialect = csv.Sniffer().sniff(text[:5000], ",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if any(not _blank(cell) for row in rows for cell in row):
        doc.sheets[""] = rows
    _sheet_lines(doc)


# Use consistent text for cell comparisons and the document preview.
def _show(cell):
    if isinstance(cell, dt.datetime):
        return cell.date().isoformat()
    return "" if cell is None else str(cell).strip()


# Count whitespace as blank while preserving numeric zero.
def _blank(cell):
    return _show(cell) == ""


# Include the worksheet name for Excel and use bare row or cell addresses for CSV.
def _at(sheet, place):
    return f"sheet '{sheet}', {place}" if sheet else place


# Give the model a line of text per populated row with its original row number.
def _sheet_lines(doc):
    for sheet, rows in doc.sheets.items():
        for number, row in enumerate(rows, 1):
            if any(not _blank(cell) for cell in row):
                doc.lines.append((_at(sheet, f"row {number}"), " | ".join(_show(cell) for cell in row)))


# ---------- dates ----------

# Recognize numeric dates, month names, compact stamps and month-only expiry dates.
MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name}
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_YEAR = r"\d{2}(?=\d{2}:\d{2}:\d{2})|\d{4}|\d{2}"  # receipts can print the time right after: 22Mar 1812:44:00
DATE = re.compile(
    r"(?<!\d)(?:"
    r"(?P<y1>\d{4})[-/.](?P<m1>\d{1,2})[-/.](?P<d1>\d{1,2})"
    rf"|(?P<a>\d{{1,2}})\s?[-/.]\s?(?P<b>\d{{1,2}})\s?[-/.]\s?(?P<y2>{_YEAR})"
    rf"|(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+(?:day\s+)?of)?[\s-]*(?P<m3>{_MONTH})[\s,'’-]*(?P<y3>{_YEAR})"
    rf"|(?P<m4>\b{_MONTH})\s*(?P<d4>\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,\s*|\s+)(?P<y4>\d{{4}})"
    rf"|(?P<m5>\b{_MONTH})\s*(?P<y5>\d{{4}})"
    r"|(?P<m6>\d{1,2})/(?P<y6>\d{4})"
    r"|(?<![\w-])(?P<y7>20\d{2})(?P<gap>\s?)(?P<m7>0[1-9]|1[0-2])(?P=gap)(?P<d7>0[1-9]|[12]\d|3[01])"  # stamps: 20210419
    r")(?:(?!\d)|(?=\d{2}:\d{2}))", re.I)


# Keep the parsed date together with the matched text, its position and any ambiguity.
@dataclass
class FoundDate:
    raw: str
    value: dt.date
    ambiguous: bool
    start: int
    end: int


# Normalize dash characters and short expiry years before matching.
def _tidy(text):
    """Same dashes everywhere, and card-style 'EXP 01/24' written out as 'EXP 01/2024'."""
    text = re.sub(r"[\u2010-\u2015]", "-", text)
    return re.sub(r"(\b(?:exp|expiry|expires|thru|until)\b\W*\d{1,2}/)(\d{2})(?![\d/])", r"\g<1>20\2", text, flags=re.I)


# Parse recognized formats and skip dates that cannot exist on the calendar.
def find_dates(text):
    """Every date in the text. Numeric dates are read day first."""
    text = _tidy(text)
    found = []
    for match in DATE.finditer(text):
        g = {k: v for k, v in match.groupdict().items() if v}
        month_of = lambda name: MONTHS[name[:3].lower()]
        ambiguous = False
        # The matched group names identify which date format supplied each part.
        if "y1" in g:
            year, month, day = int(g["y1"]), int(g["m1"]), int(g["d1"])
        elif "y7" in g:
            year, month, day = int(g["y7"]), int(g["m7"]), int(g["d7"])
        elif "a" in g:
            day, month, year = int(g["a"]), int(g["b"]), int(g["y2"])
            if month > 12 >= day:
                day, month = month, day  # 08/25/2027 can only be month first
            else:
                ambiguous = day <= 12 and day != month
        elif "d3" in g:
            year, month, day = int(g["y3"]), month_of(g["m3"]), int(g["d3"])
        elif "d4" in g:
            year, month, day = int(g["y4"]), month_of(g["m4"]), int(g["d4"])
        else:  # month and year only: good until the end of that month
            year = int(g.get("y5") or g["y6"])
            month = month_of(g["m5"]) if "m5" in g else int(g["m6"])
            day = calendar.monthrange(year, month)[1] if 1 <= month <= 12 and year else 0
        # Interpret two-digit years in the 2000s and validate the day against its month.
        try:
            value = dt.date(year + 2000 if year < 100 else year, month, day)
        except ValueError:
            continue
        found.append(FoundDate(match.group().strip(), value, ambiguous, match.start(), match.end()))
    return found


# Expiry phrases can occur before a date, after it or around a range.
EXPIRY = re.compile(r"expir|\bexp\b|\bvalid(ity)?\b|best before|use by|\blapses?\b", re.I)
# A label right before a date, so that the date is certainly the expiry date.
LABEL = re.compile(r"(?:\bvalid(?:ity)?(?:\s+(?:date|period))?(?:\s*:)?(?:\s+(?:until|till?|through|thru|to|up to))?"
                   r"|\b(?:expir(?:y|es?|ed|ing|ation)|exp|lapses?)\b\.?(?:\s+date)?|best before|use by)"
                   r"(?:\s+(?:on|is|by|the|end of))*[\s:.|(-]*$", re.I)
PERIOD = re.compile(r"\bvalid(?:ity)?\b[^.;]*?(?:from)?[\s:|(-]*$", re.I)
RANGE = re.compile(r"\s*(?:to|until|till?|through|thru|and|-)[\s:]*(?:the\s+)?", re.I)
VERB_AFTER = re.compile(r"[^.;\d]{0,60}\b(?:expires?|lapses?)\b", re.I)


# Use nearby wording to distinguish expiry dates from start dates and uncertain matches.
def _expiries_in(text):
    """(date, certain) for the dates in one line that say when something stops being valid."""
    text = _tidy(text)
    dates, found = find_dates(text), []
    for i, date in enumerate(dates):
        before = text[dates[i - 1].end if i else 0:date.start]
        if LABEL.search(before) and not (i + 1 < len(dates) and RANGE.fullmatch(text[date.end:dates[i + 1].start])):
            found.append((date, True))
        elif i and RANGE.fullmatch(before) and PERIOD.search(text[dates[i - 2].end if i > 1 else 0:dates[i - 1].start]):
            found.append((date, True))  # "valid from X to Y"
        elif i + 1 == len(dates) and VERB_AFTER.match(text[date.end:]):
            found.append((date, True))  # "on X this agreement expires"
        else:
            sentence = re.split(r"[.;]\s", before)[-1]
            start_only = re.search(r"\bvalid\s+from[\s:]*$|\bno expir", before, re.I)
            next_in_range = i + 1 < len(dates) and RANGE.fullmatch(text[date.end:dates[i + 1].start])
            if EXPIRY.search(sentence) and not start_only and not next_in_range:
                found.append((date, False))
    return found


# Clamp month and year terms to the last valid day of the destination month.
def end_of_term(start, length, unit):
    """The date some days, months or years after the start."""
    if unit == "days":
        return start + dt.timedelta(days=length)
    months = start.month - 1 + length * (12 if unit == "years" else 1)
    year, month = start.year + months // 12, months % 12 + 1
    return dt.date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


# Collect expiry evidence from prose and spreadsheet columns.
def expiry_dates(doc):
    """(where, FoundDate, certain) for each date that is labelled as an expiry or validity date."""
    found = []
    in_table = table_rows(doc)
    for i, (where, text) in enumerate(doc.lines):
        if where in in_table:
            continue  # table columns are handled below, using their header
        found += [(where, date, certain) for date, certain in _expiries_in(text)]
        label = LABEL.search(text)
        if label and i + 1 < len(doc.lines):  # label at the end of one line, date at the start of the next
            where, following = doc.lines[i + 1]
            size = len(label.group()) + 1
            found += [(where, date, certain) for date, certain in _expiries_in(f"{label.group()} {following}")
                      if date.start <= size + 12]
    # Use the header to identify expiry cells and preserve each cell address.
    for sheet, _, header, body in tables(doc):
        for column, title in enumerate(header):
            if EXPIRY.search(_show(title)) and not re.search(r"\bfrom\b|\bstart", _show(title), re.I):
                for number, row in body:
                    cell = _show(row[column]) if column < len(row) else ""
                    found += [(_at(sheet, f"cell {get_column_letter(column + 1)}{number}"), d, True)
                              for d in find_dates(cell)[:1]]
    # The same date can be found through its own line and the line before it.
    return list({(where, d.value): (where, d, certain)
                 for where, d, certain in sorted(found, key=lambda f: f[2])}.values())


# Flag past validity dates and separately warn about ambiguous day and month order.
def check_expiry(doc, today=None):
    today = today or dt.date.today()
    issues = []
    for where, date, certain in expiry_dates(doc):
        line = next((text for place, text in doc.lines if place == where and date.raw in _tidy(text)), None)
        marks = [(where, date.raw if line and date.raw in line else line)]
        late = (today - date.value).days
        if late > 0:
            issues.append(Issue(f"Expired: '{date.raw}' ({date.value:%d %B %Y}) has passed" if certain else
                                f"'{date.raw}' has passed. Check whether it is an expiry date", where, certain, marks,
                                why=f"This date was {late:,} day{'s' * (late > 1)} ago (today is {today:%d %B %Y}), " + (
                                    "so it is no longer valid." if certain else
                                    "but the wording does not make clear that the document expires on it.")))
        if date.ambiguous and certain:
            issues.append(Issue(f"'{date.raw}' could be read two ways. It was read day first, as "
                                f"{date.value:%d %B %Y}", where, False, marks,
                                why="The day and the month are both 12 or less, so in some countries this is another date."))
    return issues


# A standalone image needs at least one readable date stamp.
def check_image_date(doc):
    if any(find_dates(text) for _, text in doc.lines):
        return []
    return [Issue("No date stamp was found in the image", "whole image",
                  why="Every image needs a date that shows when it was made or until when it is valid. None could be read.")]


# ---------- PDF ----------

# Normalize text for comparisons across headings, OCR and model answers.
def _plain(text):
    return " ".join(re.findall(r"\w+", text.lower()))


# Strip common section numbering before matching a heading against a template.
HEADING_NUMBER = re.compile(r"^\s*(?:(?:section|article|clause|part)\s+\w+\s*[.):–-]*\s+"
                            r"|\(?\d+(?:\.\d+)*\s*[.):–-]*\s*|\(?(?:[ivxlc]+|[a-z])[.)]+\s*)", re.I)


# Prefer a matching document title and use common section names to break ties.
def _pick_template(headings):
    """The template whose title is in the document, or else the one sharing the most sections."""
    return max(TEMPLATES, key=lambda t: (_plain(t["title"]) in headings,
                                         sum(_plain(section) in headings for section in t["sections"])))


# Compare the expected logo at several sizes against the page header.
def has_logo(page, logo_file):
    """Looks for the company logo in the top third of a page. Works for typed and scanned pages."""
    top = page.get_pixmap(dpi=100, colorspace="gray", alpha=False,
                          clip=pymupdf.Rect(0, 0, page.rect.width, page.rect.height / 3))
    area = np.frombuffer(top.samples, np.uint8).reshape(top.height, top.stride)[:, :top.width]
    logo = np.array(Image.open(HERE / logo_file).convert("L"))
    best = 0
    for width in range(30, 260, 3):  # the logo can be any size
        height = round(width * logo.shape[0] / logo.shape[1])
        if height < area.shape[0] and width < area.shape[1]:
            small = cv2.resize(logo, (width, height), interpolation=cv2.INTER_AREA)
            best = max(best, cv2.matchTemplate(area, small, cv2.TM_CCOEFF_NORMED).max())
    return best > 0.75


# Format page numbers for a single issue covering several pages.
def _pages(numbers):
    """'page 3', 'pages 1 to 32' or 'pages 1, 4, 6'."""
    if len(numbers) == 1:
        return f"page {numbers[0]}"
    in_a_row = len(numbers) > 2 and numbers[-1] - numbers[0] == len(numbers) - 1
    return f"pages {numbers[0]} to {numbers[-1]}" if in_a_row else f"pages {', '.join(map(str, numbers))}"


# Check the PDF structure and branding against the closest template.
def check_template(doc):
    issues = []
    headings = {}
    for position, (where, text) in enumerate(doc.lines):
        # The last match wins, so a contents list at the front does not count as the real section.
        headings[_plain(HEADING_NUMBER.sub("", text))] = (position, where, text)
    # Collect missing sections separately so they cannot distort the ordering check.
    template = _pick_template(headings)
    present, missing = [], []
    for section in template["sections"]:
        if _plain(section) in headings:
            present.append((*headings[_plain(section)], section))
        else:
            missing.append(section)
    if not present:
        issues.append(Issue(f"None of the template's sections were found: {', '.join(missing)}", "whole document",
                            why=f"The document does not follow the company's {template['title']} template at all."))
    else:
        issues += [Issue(f"Section '{section}' is missing", "whole document",
                         why=f"The {template['title']} template needs this section, and no heading with this name was found.")
                   for section in missing]
    # Compare the order of the sections that actually appear in the document.
    actual = [section for *_, section in sorted(present)]
    expected = [section for *_, section in present]
    if actual != expected:
        moved = [(where, text) for (_, where, text, section), right in zip(sorted(present), expected) if section != right]
        page = moved[0][0]
        issues.append(Issue(f"Sections are in the wrong order: found {', '.join(actual)}; "
                            f"expected {', '.join(expected)}", page.split(",")[0], marks=moved,
                            why=f"The {template['title']} template sets the order, and the marked sections are not in their place."))

    # Inspect the header and footer on each page, using OCR lines for scans.
    pdf = pymupdf.open(stream=doc.data, filetype="pdf")
    without = {"header": [], "footer": []}
    for number, page in enumerate(pdf, 1):
        where, height = f"page {number}", page.rect.height
        if page.get_text().strip():
            top = page.get_text(clip=pymupdf.Rect(0, 0, page.rect.width, height * 0.15))
            bottom = page.get_text(clip=pymupdf.Rect(0, height * 0.88, page.rect.width, height))
        else:  # scanned page: use what was read from it, first and last few lines
            read = [text for place, text in doc.lines if place.startswith(where + ",")]
            if not read:
                continue
            top, bottom = " ".join(read[:4]), " ".join(read[-3:])
        if _plain(template["header"]) not in _plain(top):
            without["header"].append(number)
        if _plain(template["footer"]) not in _plain(bottom):
            without["footer"].append(number)
    # Group repeated omissions in one issue while keeping a mark for every affected page.
    for part, side in (("header", "top"), ("footer", "bottom")):
        if numbers := without[part]:
            issues.append(Issue(f"The {part} '{template[part]}' is missing", f"{_pages(numbers)}, {side}",
                                marks=[(f"page {n}, {side}", None) for n in numbers],
                                why=f"The template needs this text at the {side} of every page. "
                                    f"It is missing from {len(numbers)} of {len(pdf)} page{'s' if len(pdf) > 1 else ''}."))
    # Only the first page needs the template logo.
    if template["logo"] and not has_logo(pdf[0], template["logo"]):
        issues.append(Issue("The company logo is missing or is not the right one", "page 1, top",
                            why="Nothing in the top third of the first page looks like the logo in the template."))
    return issues


# ---------- DOCX ----------

# Recognize unfinished fields and common drafting instructions.
_BLANK_NAME = r"(?:name|date|company|client|customer|address|title|amount|number|email|phone|signature|department)"
PLACEHOLDER = re.compile(r"\b(?:TBD|TBC|TODO|FIXME|XXX+)\b|lorem ipsum|to be (?:determined|confirmed|decided)"
                         r"|click or tap here to enter|\{\{[^}]+\}\}"
                         r"|[\[<{]\s*(?:insert|enter|add|your)\b[^\]>}]*[\]>}]"
                         rf"|[\[<{{]\s*(?:{_BLANK_NAME}\s+)*{_BLANK_NAME}\s*[\]>}}]", re.I)


# Find draft text, pending edits and open comments throughout the Word file.
def check_drafts(doc):
    issues, comment_at = [], {}
    not_final = "Somebody still has to accept or reject this change, so the text is not final."
    for where, paragraph in _paragraphs(doc):
        for match in PLACEHOLDER.finditer(_text(paragraph)):
            issues.append(Issue(f"Placeholder text '{match.group()}' was left in", where,
                                marks=[(where, match.group())],
                                why="This is filler text that should have been replaced before the document was finished."))
        # Remember which paragraph each comment belongs to before opening the comments file.
        for mark in _own(paragraph, "commentRangeStart", "commentReference"):
            comment_at.setdefault(mark.get(W + "id"), where)
        # Use the deleted text for removals and the current text for additions and moves.
        for tag, action, text_tag in (("ins", "added", "t"), ("del", "deleted", "delText"),
                                      ("moveFrom", "moved", "t")):
            for change in _own(paragraph, tag):
                text = _text(change, text_tag)
                who = change.get(W + "author") or "unknown"
                detail = f"{action} '{text[:60]}'" if text else f"{action} a paragraph break"
                issues.append(Issue(f"Tracked change not accepted: {who} {detail}", where, marks=[(where, text or None)],
                                    why=not_final))
        if _own(paragraph, "rPrChange", "pPrChange"):
            issues.append(Issue("Tracked formatting change not accepted", where, why=not_final))
    # Word stores entire row edits on the table row itself.
    for area, root in _parts(doc):
        for row in root.iter(W + "trPr"):
            for tag, action in (("ins", "added"), ("del", "deleted")):
                if row.find(W + tag) is not None:
                    text = " | ".join(filter(None, (_text(p) or _text(p, "delText") for p in row.getparent().iter(W + "p"))))
                    issues.append(Issue(f"Tracked change not accepted: table row {action} '{text[:60]}'", area, why=not_final))

    # Match comment bodies to their anchors and skip resolved threads and replies.
    archive = _open_zip(doc)
    names = archive.namelist()
    if "word/comments.xml" in names:
        done = set()
        if "word/commentsExtended.xml" in names:
            threads = list(_xml(archive, "word/commentsExtended.xml"))
            done = {c.get(W15 + "paraId") for c in threads if c.get(W15 + "done") in ("1", "true")}
            done |= {c.get(W15 + "paraId") for c in threads if c.get(W15 + "paraIdParent") in done}  # replies
        for comment in _xml(archive, "word/comments.xml").iter(W + "comment"):
            if done & {p.get(W14 + "paraId") for p in comment.iter(W + "p")}:
                continue
            issues.append(Issue(f"Unresolved comment from {comment.get(W + 'author') or 'unknown'}: "
                                f"'{_text(comment)[:80]}'", comment_at.get(comment.get(W + "id"), "comments"),
                                why="The comment was never marked as resolved, so a question about the text may still be open."))
    return issues


# ---------- XLSX / CSV ----------

# Identify totals, charges, notes and columns that should never be summed.
_MONEY = r"(?:USD|EUR|GBP|PKR|INR|AED|Rs\.?)"
TOTAL = re.compile(r"(?:(?P<sub>sub)[- ]?|(?:net|gross|grand|overall|invoice|order|final)\s+)?(?:totals?|sum)"
                   rf"(?:\s+(?:amount|cost|price|due|payable|{_MONEY}))*(?:\s?\(.*\))?\s*:?"
                   r"|(?P<unsure>(?:amount|balance)\s+(?:due|payable))\s*:?", re.I)
EXTRA_CHARGE = re.compile(r"(?:sales )?(?:tax|vat|gst|discount|shipping|delivery)\b.*", re.I)
SIGN_OFF = re.compile(r"(?:prepared|approved|checked|signed|reviewed|authori[sz]ed|notes?|remarks?|contact)\b.*", re.I)
NOT_ADDED_UP = re.compile(r"\b(?:unit|rate|average|avg|year|percent)\b|%", re.I)


DETAIL = re.compile(r"(?:title|date|issue[dr]?|author|valid|expir|ref|company|prepared|created|document|subject)", re.I)


# Parse currency, negative amounts and regional decimal separators using exact decimals.
def _number(cell):
    if isinstance(cell, bool) or _blank(cell):
        return None
    text = re.sub(rf"[\s$€£₹]|^{_MONEY}|{_MONEY}$", "", _show(cell), flags=re.I)
    if re.fullmatch(r"\(.+\)", text):
        text = "-" + text[1:-1]
    if re.fullmatch(r"-?(?:\d+|\d{1,3}(?:\.\d{3})+),\d{1,2}", text):  # 1.234,50
        text = text.replace(".", "").replace(",", ".")
    text = text.replace(",", "")
    if not re.fullmatch(r"[-+]?\d*\.?\d+", text):
        return None
    return Decimal(text)


# Split each sheet into tables while retaining source row numbers.
def tables(doc):
    """(sheet, header row number, header, [(row number, row)]) for every table. Blank rows separate tables."""
    result = []
    for sheet, rows in doc.sheets.items():
        filled = [sum(not _blank(c) for c in row) for row in rows]
        first = lambda i: _show(next(c for c in rows[i] if not _blank(c)))
        # A trailing empty row closes the last block even when the file ends with data.
        blocks, start = [], None
        for i, count in enumerate(filled + [0]):
            if count and start is None:
                start = i
            elif not count and start is not None:
                blocks.append((start, i))
                start = None
        # Decide whether each block starts a table or continues the previous one.
        body = None
        for start, end in blocks:
            widest = max(filled[start:end])
            while filled[start] < widest and filled[start] <= 2 and DETAIL.match(first(start)):
                start += 1  # "Title", "Date" and similar rows directly above a table
            if all(filled[i] <= 2 and DETAIL.match(first(i)) for i in range(start, end)):
                continue  # only title rows, no table
            block = range(start, end)
            has_values = any(_number(c) is not None or find_dates(_show(c)) for i in block[1:] for c in rows[i])
            starts_table = (widest > 1 and len(block) > 1 and not SIGN_OFF.match(first(start))
                            and all(_number(c) is None and not find_dates(_show(c)) for c in rows[start])
                            and not _total_label(rows[start])
                            and (has_values or body is None or filled[start] != sum(not _blank(c) for c in result[-1][2])))
            if starts_table:
                header_at = next(i for i in block if filled[i] == widest)
                body = [(i + 1, rows[i]) for i in range(header_at + 1, end)]
                result.append((sheet, header_at + 1, rows[header_at], body))
            elif body is not None:  # the table goes on after a blank row; lone cells and sign-offs are notes
                body += [(i + 1, rows[i]) for i in block if filled[i] > 1 and not SIGN_OFF.fullmatch(first(i))]
    return result


# Collect table locations so record values stay separate from document-level details.
def table_rows(doc):
    """The places, such as 'row 7', that are inside a table."""
    return {_at(sheet, f"row {n}") for sheet, head, _, body in tables(doc)
            for n in [head, *(number for number, _ in body)]}


# Recognize reference codes while excluding currency amounts.
CODE = re.compile(r"\b(?!(?:RM|USD|EUR|GBP|PKR|INR|AED)\d)([A-Z]{2,})[-/]?\d[\dA-Z/-]*\b")


# Look for possible reference typos outside tables where different IDs are expected.
def similar_codes(doc):
    """Pairs of different reference numbers with the same prefix, such as HR-207 and HR-270, outside tables."""
    in_table, codes = table_rows(doc), {}
    for where, text in doc.lines:
        if where not in in_table:
            for match in CODE.finditer(text):
                codes.setdefault(match.group(1), {})[match.group()] = where
    return [(first, other) for first, *others in map(list, codes.values()) for other in others[:3]]


# Find a total label in any column, including rows with leading blanks.
def _total_label(row):
    return next((m for c in row if (m := TOTAL.fullmatch(_show(c)))), None)


# Find missing values under required headings, excluding totals and extra charges.
def check_empty_cells(doc):
    issues = []
    for sheet, _, header, body in tables(doc):
        empty = {}
        for number, row in body:
            if _total_label(row) or any(EXTRA_CHARGE.fullmatch(_show(cell)) for cell in row[:1]):
                continue
            for column, title in enumerate(header):
                if _blank(title) or "(optional)" in _show(title).lower():
                    continue
                if column >= len(row) or _blank(row[column]):
                    empty.setdefault(column, []).append(number)
        # Group large sets of missing cells by column and retain their individual addresses.
        for column, numbers in empty.items():
            title, letter = _show(header[column]), get_column_letter(column + 1)
            rule = "Every column with a heading must be filled in unless the heading says (optional)."
            if len(numbers) > 5:  # one line for the whole column, or a big sheet gives thousands of issues
                issues.append(Issue(f"Required column '{title}' has {len(numbers):,} empty cells",
                                    _at(sheet, f"cells {letter}{numbers[0]} to {letter}{numbers[-1]}"),
                                    marks=[(_at(sheet, f"cell {letter}{number}"), None) for number in numbers],
                                    why=f"{len(numbers):,} of {len(body):,} rows have no value under '{title}'. {rule}"))
                continue
            issues += [Issue(f"Required cell '{title}' is empty", _at(sheet, f"cell {letter}{number}"),
                             why=f"Row {number} has no value under '{title}'. {rule}") for number in numbers]
    return issues


# Compare rows within each table after normalizing case and surrounding spaces.
def check_duplicates(doc):
    issues = []
    for sheet, _, _, body in tables(doc):
        seen = {}
        for number, row in body:
            if _total_label(row):
                continue
            key = tuple("" if cell is None else str(cell).strip().lower() for cell in row)
            if key in seen:
                issues.append(Issue(f"Row {number} is a duplicate of row {seen[key]}", _at(sheet, f"row {number}"),
                                    why="Every cell is the same in both rows, so the entry may be counted twice."))
            else:
                seen[key] = number
    return issues


# Recalculate numeric totals without counting earlier subtotal rows as data.
def check_totals(doc):
    issues = []
    for sheet, _, header, body in tables(doc):
        # Track both the full table and the rows since the last total.
        everything, since_total = [], []
        for number, row in body:
            label = _total_label(row)
            if not label:
                everything.append(row)
                since_total.append(row)
                continue
            if not any(_number(cell) is not None or "formula" in _show(cell) for cell in row):
                issues.append(Issue("The total is empty", _at(sheet, f"row {number}"),
                                    why="The row is labelled as a total but has no amount in it."))
            for column, cell in enumerate(row):
                stated = _number(cell)
                title = _show(header[column]) if column < len(header) else ""
                if stated is None or NOT_ADDED_UP.search(title):
                    continue
                add = lambda rows: sum((_number(r[column]) or 0 for r in rows if column < len(r)), Decimal(0))
                # Subtotals cover the current group. Other totals can cover the group or the full table.
                options = [add(since_total)] if label["sub"] else [add(everything), add(since_total)]
                if all(abs(stated - option) > Decimal("0.005") for option in options):
                    issues.append(Issue(f"The total is {stated} but the values above add up to {options[0]}",
                                        _at(sheet, f"cell {get_column_letter(column + 1)}{number}"),
                                        certain=not label["unsure"],
                                        why=f"The total is {abs(stated - options[0])} too "
                                            f"{'high' if stated > options[0] else 'low'}. A value or the total is wrong."))
            since_total = []
    return issues


# ---------- Register the checks available to the agent for each format ----------
CHECKS = {
    "PDF": {"check_template": check_template},
    "PNG": {"check_image_date": check_image_date},
    "JPG": {"check_image_date": check_image_date},
    "DOCX": {"check_drafts": check_drafts},
    "XLSX": {"check_empty_cells": check_empty_cells, "check_duplicates": check_duplicates, "check_totals": check_totals},
}
# CSV shares Excel's table rules. Every supported format also gets an expiry check.
CHECKS["CSV"] = CHECKS["XLSX"]
for _checks in CHECKS.values():
    _checks["check_expiry"] = check_expiry


# ---------- locating what the model reports ----------

# Match reported values to source evidence before accepting them as findings.
def locate(doc, value):
    """Where a value appears in the document, or None. Stops the model from inventing details."""
    wanted = _plain(str(value or ""))
    if not wanted:
        return None
    for where, text in doc.lines:
        if f" {wanted} " in f" {_plain(text)} ":
            return where
    # Allow text split across lines and metadata stored outside the visible body.
    if f" {wanted} " in f" {_plain(' '.join(text for _, text in doc.lines))} ":
        return "across several lines"
    for key in ("title", "author"):
        stored = _plain(doc.properties.get(key) or "")
        if stored and stored == wanted and stored not in TOOL_AUTHORS:
            return "file properties"
    return None
