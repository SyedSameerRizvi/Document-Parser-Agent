"""Shows a checked document with its issues highlighted: red for issues, orange for "needs review"."""
# Rendering libraries and the same location helpers used by the checks.
import io
import re
from html import escape

import pymupdf
from openpyxl.utils import column_index_from_string, get_column_letter
from PIL import Image, ImageDraw, ImageFont

import checks

# Shared issue colours and size limits for the simplified preview.
RED, ORANGE = "#d62828", "#e07b00"
MAX_PAGES = 20
MAX_ROWS = 300


# Assign each location the number and severity of its issue in the report.
def _marks(report):
    return [(number, RED if issue.certain else ORANGE, where, text)
             for number, issue in enumerate(report["issues"] + report["needs_review"], 1)
             for where, text in issue.marks]


# ---------- Prepare locations for the interactive viewer ----------
def viewer_data(report):
    """Original bytes and locations for the read-only browser viewer. Call under file_lock."""
    doc = report["document"]
    issues = report["issues"] + report["needs_review"]
    items = [dict(problem=i.problem, why=i.why, where=i.where, certain=i.certain, targets=[]) for i in issues]
    data = doc.data
    marks = _marks(report)
    # PDF pages and images use scaled rectangles. Word and spreadsheets use text or cell addresses.
    if doc.kind == "PDF":
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            for page, boxes in _pdf_boxes(pdf, doc, marks).items():
                for box, number, _ in boxes:
                    items[number - 1]["targets"].append(dict(page=page + 1, box=box))
    elif doc.kind in ("PNG", "JPG"):
        name, data = doc.images[0]  # includes phone photo rotation
        for box, number, _ in _picture_boxes(doc, marks, name):
            items[number - 1]["targets"].append(dict(box=box))
    elif doc.kind == "DOCX":
        for number, _, where, text in marks:
            items[number - 1]["targets"].append(dict(place=where, text=text))
    else:
        for sheet, rows in doc.sheets.items():
            for number, _, row, col in _sheet_targets(sheet, rows, marks):
                items[number - 1]["targets"].append(dict(sheet=sheet, row=row, col=col))
    return dict(kind=doc.kind, data=data, items=items)


# ---------- Build the simplified preview and track unplaced marks ----------
def build_preview(report):
    """(parts, numbers of the issues that could not be placed). A part is image bytes or an HTML string."""
    doc = report["document"]
    marks = _marks(report)
    if not doc.readable:
        return [], sorted({number for number, *_ in marks})
    placed = set()
    if doc.kind == "PDF":
        parts = _pdf(doc, marks, placed)
    elif doc.kind in ("PNG", "JPG"):
        parts = _pictures(doc, marks, placed)
    else:
        parts = [_word(doc, marks, placed)] if doc.kind == "DOCX" else _sheets(doc, marks, placed)
        parts += _pictures(doc, marks, placed)
    return parts, sorted({number for number, *_ in marks} - placed)


# ---------- PDF and images ----------

# Paint highlights on a copy of the image so the uploaded bytes stay unchanged.
def _draw(image, found):
    """Draws a numbered frame for each (box, number, colour). Boxes are fractions of the image."""
    image = image.convert("RGB")
    # Merge overlapping labels for identical boxes and give confirmed issues priority.
    frames = {}
    for box, number, colour in found:
        numbers, old = frames.get(box, ([], colour))
        frames[box] = (numbers + [number] * (number not in numbers), RED if RED in (old, colour) else colour)
    layer = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(layer)
    size = max(14, image.width // 55)
    font = ImageFont.load_default(size)
    for (x0, y0, x1, y1), (numbers, colour) in frames.items():
        pad = size // 4
        frame = (max(0, x0 * image.width - pad), max(0, y0 * image.height - pad),
                 min(image.width - 1, x1 * image.width + pad), min(image.height - 1, y1 * image.height + pad))
        draw.rectangle(frame, fill=colour + "38", outline=colour, width=max(2, size // 7))
        label = ", ".join(map(str, numbers))
        width = draw.textlength(label, font=font) + size * 0.7
        # The label goes to the right of the frame, or inside it if there is no room.
        left = frame[2] if frame[2] + width < image.width else frame[2] - width
        draw.rectangle((left, frame[1], left + width, frame[1] + size * 1.35), fill=colour)
        draw.text((left + size * 0.35, frame[1] + size * 0.05), label, fill="white", font=font)
    buffer = io.BytesIO()
    Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB").save(buffer, "PNG")
    return buffer.getvalue()


# Match the reported text to OCR boxes, falling back to the named region.
def _read_boxes(doc, where, text, picture=None):
    """(picture, box) of lines read from an image at this place that contain the text."""
    lines = [(name, box) for place, line, name, box in doc.boxes
             if place == where and picture in (None, name) and (not text or checks._plain(text) in checks._plain(line))]
    return lines or ([(name, box) for place, _, name, box in doc.boxes if place == where] if text else [])


# Find PDF targets in selectable text, scanned regions or page margins.
def _pdf_boxes(pdf, doc, marks):
    found = {}
    for number, colour, where, text in marks:
        at = re.match(r"page (\d+)", where)
        for index in [int(at.group(1)) - 1] if at else range(len(pdf)) if text else []:
            if not 0 <= index < len(pdf):
                continue
            page = pdf[index]
            w, h = page.rect.width, page.rect.height
            # Search results ignore page rotation, so they are turned to match the picture of the page.
            boxes = [(r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h)
                     for r in (rect * page.rotation_matrix for rect in (page.search_for(text) if text else []))]
            # Translate OCR coordinates inside an embedded picture into full-page coordinates.
            if not boxes:
                for picture, box in _read_boxes(doc, where, text):
                    x0, y0, x1, y1 = doc.areas[picture]
                    boxes.append((x0 + box[0] * (x1 - x0), y0 + box[1] * (y1 - y0),
                                  x0 + box[2] * (x1 - x0), y0 + box[3] * (y1 - y0)))
            # For absent text such as a missing footer, mark the area where it should appear.
            if not boxes and at:
                boxes = [(.02, .01, .98, .12) if where.endswith(", top") else
                         (.02, .93, .98, .99) if where.endswith(", bottom") else (.01, .01, .99, .99)]
            if boxes:
                found.setdefault(index, []).extend((box, number, colour) for box in boxes)
    return found


# Give pages with findings priority within the preview limit, then restore reading order.
def _pdf(doc, marks, placed):
    with pymupdf.open(stream=doc.data, filetype="pdf") as pdf:
        found = _pdf_boxes(pdf, doc, marks)
        shown = sorted(sorted(range(len(pdf)), key=lambda i: i not in found)[:MAX_PAGES])
        placed.update(n for i in shown for _, n, _ in found.get(i, []))
        return [_draw(Image.open(io.BytesIO(pdf[i].get_pixmap(dpi=110).tobytes("png"))), found.get(i, [])) for i in shown]


# Use the image border if the issue has no more specific OCR box.
def _picture_boxes(doc, marks, name):
    for number, colour, where, text in marks:
        if where == "whole image" or where == name or where.startswith(name + ","):
            boxes = [box for _, box in _read_boxes(doc, where, text, name)] or [(.005, .005, .995, .995)]
            for box in boxes:
                yield box, number, colour


# Render standalone or embedded images and record which issues were shown.
def _pictures(doc, marks, placed):
    parts = []
    for name, data in doc.images:
        found = list(_picture_boxes(doc, marks, name))
        placed.update(n for _, n, _ in found)
        image = Image.open(io.BytesIO(data))
        image.thumbnail((1400, 1400))
        parts.append(_draw(image, found))
    return parts


# ---------- Word and spreadsheets ----------

# Build the numbered labels shared by text and table highlights.
def _tag(numbers, colour):
    return (f'<sup style="background:{colour};color:white;border-radius:3px;padding:0 4px;margin-left:2px">'
            f'{", ".join(map(str, sorted(set(numbers))))}</sup>')


# Wrap already escaped content with a visible colour and issue number.
def _mark(content, numbers, colour):
    return (f'<mark style="background:{colour}38;color:inherit;border-bottom:2px solid {colour}">{content}</mark>'
            f'{_tag(numbers, colour)}')


# Combine overlapping text matches without printing any part of the line twice.
def _highlight(line, wanted):
    """Escapes a line and marks the wanted [(text, number, colour)] in it. Unknown text marks the whole line."""
    spans = []
    for text, number, colour in wanted:
        at = line.lower().find(text.lower()) if text else -1
        spans.append((at, at + len(text), number, colour) if at >= 0 else (0, len(line), number, colour))
    html, position = "", 0
    whole = [(n, c) for s, e, n, c in spans if (s, e) == (0, len(line))]
    for start, end, number, colour in sorted(span for span in spans if (span[0], span[1]) != (0, len(line))):
        if start < position:  # overlaps the one before: only add its number
            html += _tag([number], colour)
            continue
        html += escape(line[position:start]) + _mark(escape(line[start:end]), [number], colour)
        position = end
    html += escape(line[position:])
    if whole:
        colour = RED if any(c == RED for _, c in whole) else ORANGE
        html = _mark(html or "&nbsp;", [n for n, _ in whole], colour)
    return html


# Reconstruct Word paragraphs, including deleted text that can explain a tracked change.
def _word(doc, marks, placed):
    html, area = [], None
    for where, paragraph in checks._paragraphs(doc):
        line = checks._text(paragraph)
        deleted = checks._text(paragraph, "delText")
        wanted = [(text, number, colour) for number, colour, place, text in marks
                  if place == where or (text and place == "across several lines" and text.lower() in line.lower())]
        placed.update(number for _, number, _ in wanted)
        if not line and not deleted and not wanted:
            continue
        name = where.split()[0]
        if name != area and name != "paragraph":
            html.append(f'<div style="opacity:.6;font-size:12px;margin-top:14px">{escape(name.capitalize())}</div>')
        area = name
        style = paragraph.find(f"{checks.W}pPr/{checks.W}pStyle")
        style = style.get(checks.W + "val", "") if style is not None else ""
        size = "font-size:24px;font-weight:700" if style == "Title" else \
            "font-size:18px;font-weight:600" if style.startswith("Heading") else "font-size:15px"
        if deleted and deleted not in line:
            line = f"{line} {deleted}".strip()
        html.append(f'<p style="margin:8px 0;{size}">{_highlight(line, wanted)}</p>')
    return f'<div style="padding:4px 12px">{"".join(html)}</div>'


# Translate report locations into one-based spreadsheet coordinates for both viewers.
def _sheet_targets(sheet, rows, marks):
    for number, colour, where, text in marks:
        at = re.fullmatch(re.escape(checks._at(sheet, "")) + r"(?:cell ([A-Z]+)|row )(\d+)", where)
        if not at or not 1 <= (r := int(at[2])) <= len(rows):
            continue
        if at[1]:
            yield number, colour, r, column_index_from_string(at[1])
        else:
            hits = [c for c, cell in enumerate(rows[r - 1], 1) if text and text.lower() in checks._show(cell).lower()]
            for col in hits or [None]:  # None marks the entire row
                yield number, colour, r, col


# Build a simplified table for each sheet, keeping the original row and column labels.
def _sheets(doc, marks, placed):
    parts = []
    for sheet, rows in doc.sheets.items():
        # Expand whole-row findings across cells and collect all marks for each address.
        cells = {}
        for number, colour, r, col in _sheet_targets(sheet, rows, marks):
            placed.add(number)
            for c in [col] if col else range(1, len(rows[r - 1]) + 1):
                cells.setdefault((r, c), []).append((number, colour))
        width = max([len(row) for row in rows] + [c for _, c in cells])
        shown = range(1, len(rows) + 1)
        if len(rows) > MAX_ROWS:  # a long sheet: the rows around each issue, then the start
            near = {r + step for r, _ in cells for step in range(-3, 4) if 0 < r + step <= len(rows)}
            shown = sorted(sorted(shown, key=lambda r: r not in near)[:MAX_ROWS])
        # Render the selected rows and explicitly indicate any gaps.
        border = "border:1px solid #8886;padding:4px 8px"
        head = "".join(f'<th style="{border};opacity:.6">{get_column_letter(c)}</th>' for c in range(1, width + 1))
        body, before = [], 0
        for r in shown:
            if r != before + 1:
                body.append(f'<tr><td colspan="{width + 1}" style="{border};opacity:.6">rows left out</td></tr>')
            before = r
            line = f'<td style="{border};opacity:.6">{r}</td>'
            for c in range(1, width + 1):
                content = escape(checks._show(rows[r - 1][c - 1])) if c <= len(rows[r - 1]) else ""
                if hits := cells.get((r, c)):
                    colour = RED if any(k == RED for _, k in hits) else ORANGE
                    # Print a shared issue number only on the first cell in a highlighted run.
                    first = c == 1 or not {n for n, _ in hits} <= {n for n, _ in cells.get((r, c - 1), [])}
                    line += (f'<td style="{border};background:{colour}38;outline:2px solid {colour};outline-offset:-2px">'
                             f'{content}{_tag([n for n, _ in hits], colour) if first else ""}</td>')
                else:
                    line += f'<td style="{border}">{content}</td>'
            body.append(f"<tr>{line}</tr>")
        title = f'<div style="font-weight:600;margin-bottom:6px">Sheet: {escape(sheet)}</div>' if sheet else ""
        parts.append(f'{title}<div style="overflow-x:auto"><table style="border-collapse:collapse;font-size:14px">'
                     f'<tr><th style="{border}"></th>{head}</tr>{"".join(body)}</table></div>')
    return parts
