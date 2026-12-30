"""Scores the agent on real, public documents that come with the right answers.

    python evaluate.py                      all five sets
    python evaluate.py receipts contracts   only these

The files are downloaded into datasets/ (not part of the repository) and can also be opened in the app.
receipts, photos and contracts use the AI. word and spreadsheets only use the exact checks.
"""
# Libraries for downloading public datasets, reading archives and comparing results.
import csv
import datetime as dt
import io
import json
import random
import re
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

import openpyxl
from docx import Document as WordFile

import agent
import checks

# Local dataset cache, public endpoints and concurrency limit.
FOLDER = Path(__file__).parent / "datasets"
HUB = "https://huggingface.co/datasets/"
ROWS = "https://datasets-server.huggingface.co/rows?config=default"
AT_ONCE = 5
# These seeds pick photos and contracts that were not looked at while the agent was being improved.
PHOTO_SEED, CONTRACT_SEED = 364, 1074


# ---------- downloading ----------

# Retry temporary download errors but stop immediately on a rate limit response.
def fetch(url, **headers):
    for attempt in range(4):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "dataset-sampler/1.0", **headers})
            return urllib.request.urlopen(request, timeout=60).read()
        except OSError as error:
            if attempt == 3 or getattr(error, "code", None) == 429:
                raise
            time.sleep(2 * attempt + 1)


# Expose a remote archive as a seekable file for the ZIP reader.
class RemoteFile(io.RawIOBase):
    """Reads parts of a file on the web, so that a few photos don't need the whole 660 MB archive."""

    # Request one byte to discover the archive size and final download URL.
    def __init__(self, url):
        request = urllib.request.Request(url, headers={"User-Agent": "dataset-sampler/1.0", "Range": "bytes=0-0"})
        with urllib.request.urlopen(request, timeout=60) as reply:
            self.url, self.size = reply.geturl(), int(reply.headers["Content-Range"].split("/")[1])
        self.at, self.start, self.block = 0, 0, b""

    # Tell the archive reader which file operations it can use.
    def readable(self):
        return True

    seekable = readable

    def tell(self):
        return self.at

    # Resolve an offset from the beginning, current position or end of the archive.
    def seek(self, offset, whence=0):
        self.at = (0, self.at, self.size)[whence] + offset
        return self.at

    # Return the requested byte range without reading past the end of the file.
    def read(self, count=-1):
        count = min(count if count >= 0 else self.size, self.size - self.at)
        if count <= 0:
            return b""
        # Fetch a larger block on a cache miss so nearby reads can reuse it.
        if not self.start <= self.at <= self.at + count <= self.start + len(self.block):
            end = min(self.at + max(count, 1 << 18), self.size) - 1
            self.start, self.block = self.at, fetch(self.url, Range=f"bytes={self.at}-{end}")
        first = self.at - self.start
        self.at += count
        return self.block[first:first + count]


# Only mark the dataset as downloaded once its loader returns.
def downloaded(name, download):
    """The folder with this set. It is filled the first time."""
    folder = FOLDER / name
    if not (folder / "done").exists():
        folder.mkdir(parents=True, exist_ok=True)
        download(folder)
        (folder / "done").touch()
    return folder


# Pair each receipt image with the reference company and date.
def get_receipts(folder):
    labels = {}
    for offset in random.Random(1).sample(range(0, 620, 10), 18)[12:]:  # the first twelve were used while improving the agent
        page = json.loads(fetch(f"{ROWS}&dataset=jsdnrs/ICDAR2019-SROIE&split=train&offset={offset}&length=10"))
        for row in (r["row"] for r in page["rows"]):
            (folder / f"{row['key']}.jpg").write_bytes(fetch(row["image"]["src"]))
            labels[f"{row['key']}.jpg"] = row["entities"]
    (folder / "labels.json").write_text(json.dumps(labels), encoding="utf-8")


# Read selected product photos in archive order to reuse downloaded blocks.
def get_photos(folder):
    archive = zipfile.ZipFile(RemoteFile(f"{HUB}dimun/ExpirationDate/resolve/main/Products-Real.zip"))
    base = "Products-Real/evaluation/"
    (folder / "labels.json").write_bytes(archive.read(base + "annotations.json"))
    names = sorted(n for n in archive.namelist() if n.startswith(base + "images/") and n.endswith(".jpg"))
    for name in sorted(random.Random(PHOTO_SEED).sample(names, 60), key=lambda n: archive.getinfo(n).header_offset):
        (folder / Path(name).name).write_bytes(archive.read(name))


# Choose small labeled contracts and download the PDFs concurrently.
def get_contracts(folder):
    listing = json.loads(fetch("https://huggingface.co/api/datasets/theatticusproject/cuad/tree/main"
                               "?recursive=true&limit=1000"))
    link = lambda path: f"{HUB}theatticusproject/cuad/resolve/main/{urllib.parse.quote(path)}"
    (folder / "labels.csv").write_bytes(fetch(link("CUAD_v1/master_clauses.csv")))
    small = sorted(f["path"] for f in listing if f["path"].lower().endswith(".pdf") and f["size"] < 600_000)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        list(pool.map(lambda path: (folder / Path(path).name).write_bytes(fetch(link(path))),
                      random.Random(CONTRACT_SEED).sample(small, 40)))


# Sample English Word documents and stop if the host limits downloads.
def get_word(folder):
    for offset in random.Random(1).sample(range(500, 600_000, 1000), 5):
        page = json.loads(fetch(f"{ROWS}&dataset=superdoc-dev/docx-corpus&split=train&offset={offset}&length=60"))
        for row in [r["row"] for r in page["rows"] if r["row"]["language"] == "en"][:20]:
            try:
                (folder / f"{row['id'][:16]}.docx").write_bytes(fetch(row["url"]))
            except urllib.error.HTTPError as error:
                if error.code == 429:
                    print("The Word site allows no more downloads for now, so this set is smaller")
                    return
            time.sleep(0.5)


# Choose one small workbook per sampled spreadsheet task.
def get_spreadsheets(folder):
    data = fetch(f"{HUB}KAKA22/SpreadsheetBench/resolve/main/spreadsheetbench_verified_400.tar.gz")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        first = {}  # one workbook for each task
        for member in archive.getmembers():
            if member.name.endswith(".xlsx") and member.size < 300_000:
                first.setdefault(Path(member.name).parent.name, member)
        for task in random.Random(1).sample(sorted(first), 120):
            (folder / f"{task}.xlsx").write_bytes(archive.extractfile(first[task]).read())


# ---------- scoring ----------

# Allow punctuation differences, partial names and close spellings.
def same_name(ours, label):
    ours, label = checks._plain(str(ours or "")), checks._plain(str(label or ""))
    return bool(ours and label) and (ours in label or label in ours or SequenceMatcher(None, ours, label).ratio() > 0.8)


# Compare dates as calendar values regardless of their original format.
def dates_in(*texts):
    return {date.value for text in texts for date in checks.find_dates(str(text or ""))}


# Exclude examples without a usable label from the accuracy denominator.
def share(name, right):
    right = [r for r in right if r is not None]
    print(f"  {name}: {sum(right)} of {len(right)}" + (f" ({sum(right) / len(right):.0%})" if right else ""))


# Save per-file evidence alongside the downloaded dataset.
def save_details(folder, rows):
    (folder / "results.json").write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")


# Include uncertain findings in the detailed evaluation output.
def problems(report):
    return [[i.problem, i.where, i.why] for i in report["issues"] + report["needs_review"]]


# ---------- Receipt text and issuer accuracy ----------
def receipts():
    folder = downloaded("receipts", get_receipts)

    # Compare the OCR date and the reported company with the receipt labels.
    def check(item):
        name, label = item
        report = agent.check_document(name, (folder / name).read_bytes())
        return {"file": name, "label": label, "result": report["result"], "problems": problems(report),
                "date": bool(dates_in(label["date"]) & dates_in(*(text for _, text in report["document"].lines))),
                "company": same_name(report["findings"].get("issuer_or_author"), label["company"]),
                "found": report["findings"]}

    with ThreadPoolExecutor(AT_ONCE) as pool:
        rows = list(pool.map(check, json.loads((folder / "labels.json").read_text(encoding="utf-8")).items()))
    save_details(folder, rows)
    print(f"Receipts ({len(rows)} scanned receipts)")
    share("date read correctly", [r["date"] for r in rows])
    share("company read correctly", [r["company"] for r in rows])
    share("no conflict reported", [not any("onflicting" in p[0] for p in r["problems"]) for r in rows])


# ---------- Expiry stamp recognition on product photos ----------
def photos():
    folder = downloaded("photos", get_photos)
    labels, clients = json.loads((folder / "labels.json").read_text(encoding="utf-8")), agent.make_clients()

    # Compare recognized dates only with annotations for product expiry.
    def check(path):
        label = [a.get("transcription") for a in labels[path.name]["ann"] if a["cls"] == "exp"]
        with checks.file_lock:
            doc = checks.load(path.name, path.read_bytes())
        agent.read_images(clients, doc, [])
        wanted, found = dates_in(*label), dates_in(*(text for _, text in doc.lines))
        return {"file": path.name, "label": label, "found": sorted(found), "lines": doc.lines[:20],
                "right": bool(wanted & found) if wanted else None}

    with ThreadPoolExecutor(AT_ONCE) as pool:
        rows = list(pool.map(check, sorted(folder.glob("*.jpg"))))
    save_details(folder, rows)
    print(f"Photos ({len(rows)} photos of expiry dates on packages)")
    share("expiry date read correctly", [r["right"] for r in rows])
    print(f"  not scored, because the label is not a full date: {sum(r['right'] is None for r in rows)}")


# ---------- Contract metadata and expiry accuracy ----------
def contracts():
    folder = downloaded("contracts", get_contracts)
    key = lambda name: re.sub(r"\W", "", Path(name).stem.lower())  # the names differ a little in punctuation
    labels = {key(row["Filename"]): row for row in csv.DictReader(
        io.StringIO((folder / "labels.csv").read_text(encoding="utf-8-sig", errors="replace")))}

    # Read the dataset's month-first labels separately from document dates.
    def us_date(text):
        try:
            month, day, year = map(int, text.strip().split("/"))
            return dt.date(year + (2000 if year < 50 else 1900) if year < 100 else year, month, day)
        except ValueError:
            return None

    # Score explicit expiry dates separately from dates implied by a contract length.
    def check(path):
        label = labels[key(path.name)]
        report = agent.check_document(path.name, path.read_bytes())
        found, made, ends = report["findings"], us_date(label["Agreement Date-Answer"]), us_date(label["Expiration Date-Answer"])
        written = ends in dates_in(label["Expiration Date"])  # not only worked out from "for three years"
        flagged = dates_in(*(p[0] for p in problems(report) if "expir" in p[0].lower()))
        parties = re.sub(r"\([^)]*\)", "", label["Parties-Answer"]).split(";")
        return {"file": path.name, "problems": problems(report), "found": found, "incomplete": report["incomplete"],
                "label": {k: label[k] for k in ("Document Name-Answer", "Parties-Answer", "Agreement Date-Answer",
                                                "Expiration Date-Answer", "Expiration Date")},
                "title": same_name(found.get("title"), label["Document Name-Answer"]),
                "party": any(same_name(found.get("issuer_or_author"), party) for party in parties),
                "date": made in dates_in(found.get("document_date")) if made else None,
                "ended": ends in flagged if ends and written and ends < dt.date.today() else None,
                "ended_by_length": any(abs((ends - day).days) <= 1 for day in flagged) if ends and not written and ends < dt.date.today() else None}

    # Evaluate only PDFs that can be matched to a label row.
    with ThreadPoolExecutor(AT_ONCE) as pool:
        rows = list(pool.map(check, sorted(p for p in folder.iterdir()
                                         if p.suffix.lower() == ".pdf" and key(p.name) in labels)))
    save_details(folder, rows)
    print(f"Contracts ({len(rows)} PDF contracts)")
    share("title read correctly", [r["title"] for r in rows])
    share("company read correctly", [r["party"] for r in rows])
    share("agreement date read correctly", [r["date"] for r in rows])
    share("past end date flagged, when the date is written out", [r["ended"] for r in rows])
    share("past end date flagged, when only a length such as 'three years' is given", [r["ended_by_length"] for r in rows])
    print(f"  conflicts reported: {sum('onflicting' in p[0] for r in rows for p in r['problems'])} (no labels, check by eye)")


# ---------- Word draft checks ----------
def word():
    folder, rows, pick = downloaded("word", get_word), [], random.Random(1)
    for path in sorted(folder.glob("*.docx")):
        data = path.read_bytes()
        doc = checks.load(path.name, data)
        if not doc.readable:
            rows.append({"file": path.name, "opened": False, "problems": [i.problem for i in doc.issues]})
            continue
        # Use raw Word XML as an independent check for revisions and comments.
        archive = zipfile.ZipFile(io.BytesIO(data))
        xml = "".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist()
                      if re.fullmatch(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml", n))
        notes = archive.read("word/comments.xml").decode("utf-8", "replace") if "word/comments.xml" in archive.namelist() else ""
        before = [i.problem for i in checks.check_drafts(doc)]
        row = {"file": path.name, "opened": True, "problems": before,
               "changes": bool(re.search(r"<w:(ins|del|moveFrom|rPrChange|pPrChange)[ >]", xml)) == any("racked" in p for p in before),
               "comments": bool(re.search(r"<w:comment[ >]", notes)) == any("comment" in p for p in before)}
        # Insert a known placeholder in memory and check for one additional finding.
        file, text = WordFile(io.BytesIO(data)), pick.choice(["TBD", "[Insert name]", "lorem ipsum", "{{client_name}}"])
        filled = [p for p in file.paragraphs if p.text.strip()]
        if filled:
            pick.choice(filled).add_run(f" {text}")
            changed = io.BytesIO()
            file.save(changed)
            after = [i.problem for i in checks.check_drafts(checks.load("x.docx", changed.getvalue()))]
            row["added"] = sum(text in p for p in after) == sum(text in p for p in before) + 1
        rows.append(row)
    save_details(folder, rows)
    print(f"Word ({len(rows)} documents)")
    share("opened", [r["opened"] for r in rows])
    share("tracked changes: right about having them or not", [r.get("changes") for r in rows])
    share("comments: right about having them or not", [r.get("comments") for r in rows])
    share("placeholder found after we added one", [r.get("added") for r in rows])


# ---------- Spreadsheet checks ----------
def spreadsheets():
    folder, rows, pick = downloaded("spreadsheets", get_spreadsheets), [], random.Random(1)

    # Collect exact locations even when one issue groups several missing cells.
    def found(data):
        doc = checks.load("x.xlsx", data)
        return doc, [(i.problem, where) for check in (checks.check_empty_cells, checks.check_duplicates, checks.check_totals)
                     for i in check(doc) for where, _ in i.marks] if doc.readable else []

    for path in sorted(folder.glob("*.xlsx")):
        doc, before = found(path.read_bytes())
        row = {"file": path.name, "opened": doc.readable, "problems": before[:20], "count": len(before)}
        rows.append(row)
        # Choose the largest eligible table and exclude total rows from the test data.
        options = [(sheet, header, [line for line in body if not checks._total_label(line[1])])
                   for sheet, _, header, body in (checks.tables(doc) if doc.readable else [])]
        options = [o for o in options if len(o[2]) > 2]
        if not options:
            continue
        sheet, header, body = max(options, key=lambda o: len(o[2]))
        full = [(n, c) for n, line in body for c, cell in enumerate(line[:len(header)])
                if not checks._blank(cell) and not checks._blank(header[c])]

        # Start each deliberate edit from the same original workbook and save it in memory.
        def changed(change):
            book = openpyxl.load_workbook(path)
            change(book[sheet])
            data = io.BytesIO()
            book.save(data)
            return found(data.getvalue())[1]

        # Empty a populated cell and verify that the reported address matches.
        number, column = pick.choice([f for f in full if f[0] != body[0][0]] or full)
        cell = checks._at(sheet, f"cell {checks.get_column_letter(column + 1)}{number}")
        row["empty"] = any(where == cell for _, where in changed(
            lambda s: setattr(s.cell(number, column + 1), "value", None)))
        (source, line), (target, _) = body[0], body[-1]

        # Copy the first row to the last while avoiding read-only merged cells.
        def copy_row(s):
            for c in range(1, s.max_column + 1):
                if type(s.cell(target, c)).__name__ != "MergedCell":
                    s.cell(target, c).value = line[c - 1] if c <= len(line) else None
                if type(s.cell(source, c)).__name__ != "MergedCell":
                    s.cell(source, c).value = line[c - 1] if c <= len(line) else None
        row["duplicate"] = any(where == checks._at(sheet, f"row {target}") and "duplicate" in problem
                               for problem, where in changed(copy_row))
    save_details(folder, rows)
    print(f"Spreadsheets ({len(rows)} workbooks from Excel help forums)")
    share("opened", [r["opened"] for r in rows])
    share("empty cell found after we emptied one", [r.get("empty") for r in rows])
    share("duplicate found after we copied a row", [r.get("duplicate") for r in rows])


# ---------- Command-line dataset selection ----------
SETS = {f.__name__: f for f in (receipts, photos, contracts, word, spreadsheets)}

# Run the requested datasets or the full evaluation when no names are given.
if __name__ == "__main__":
    for chosen in sys.argv[1:] or SETS:
        SETS[chosen]()
