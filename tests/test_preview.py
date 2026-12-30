"""Checks that issues are highlighted in the right place: python -m pytest tests/test_preview.py"""
import io
import re

import pymupdf
import pytest
from PIL import Image

from test_checks import ROOT, FakeClient, ImageClient, agent, png, run, scan
from preview import build_preview

# ---------- Expected image locations and pixel comparisons ----------
EXPIRED_STAMP = (0.62, 0.90, 0.92, 0.98)  # where make_samples.py puts it in faulty.jpg


# Measure highlight bounds independently of the preview's own coordinates.
def red_area(part):
    """The part of an image that is framed in red, as fractions."""
    image = Image.open(io.BytesIO(part)).convert("RGB")
    pixels = image.load()
    red = [(x, y) for x in range(image.width) for y in range(image.height) if pixels[x, y] == (0xD6, 0x28, 0x28)]
    if not red:
        return None
    xs, ys = zip(*red)
    return min(xs) / image.width, min(ys) / image.height, max(xs) / image.width, max(ys) / image.height


# Allow for the border thickness and small differences in OCR placement.
def inside(area, limits, slack=0.06):
    return (area[0] > limits[0] - slack and area[1] > limits[1] - slack
            and area[2] < limits[2] + slack and area[3] < limits[3] + slack)


# ---------- Clean documents and missing content ----------
def test_good_files_have_no_marks():
    parts, unplaced = build_preview(run("good.pdf", FakeClient()))
    assert red_area(parts[0]) is None and not unplaced
    parts, _ = build_preview(run("good.docx", FakeClient(title="Staff Training Policy")))
    assert "<mark" not in parts[0]


# A missing document-wide section has no text to mark.
def test_only_missing_things_are_not_marked_in_a_pdf():
    report = run("faulty.pdf", FakeClient())
    parts, unplaced = build_preview(report)
    assert red_area(parts[0]) and [report["issues"][n - 1].where for n in unplaced] == ["whole document"]


# ---------- Image, scan and page orientation ----------
def test_expired_stamp_is_framed_in_an_image():
    parts, _ = build_preview(run("faulty.jpg", ImageClient(title="Warehouse Inspection Pass")))
    assert inside(red_area(parts[0]), EXPIRED_STAMP), red_area(parts[0])


# Save a rotated photo with an EXIF correction and check the displayed position.
def test_photo_stored_sideways_is_shown_upright():
    image = Image.open(ROOT / "samples" / "faulty.jpg").rotate(90, expand=True)
    exif, buffer = Image.Exif(), io.BytesIO()
    exif[0x0112] = 6  # "turn a quarter clockwise to view"
    image.save(buffer, "JPEG", exif=exif, quality=95)
    report = agent.check_document("x.jpg", buffer.getvalue(), ImageClient(title="Warehouse Inspection Pass"))
    parts, _ = build_preview(report)
    assert inside(red_area(parts[0]), EXPIRED_STAMP), red_area(parts[0])


# Compare the OCR highlight with the original PDF text location.
def test_scanned_and_embedded_pictures_are_marked_on_the_page():
    data = scan("faulty.pdf")
    line = next(r for r in pymupdf.open(ROOT / "samples" / "faulty.pdf")[0].search_for("31 March 2024"))
    report = agent.check_document("scan.pdf", data, ImageClient())
    report["issues"] = [i for i in report["issues"] if "Expired" in i.problem]
    area = red_area(build_preview(report)[0][0])
    assert area[1] < line.y0 / 842 < area[3] + 0.01 and area[3] - area[1] < 0.06, area


# A horizontal line becomes a narrow vertical region on a rotated page.
def test_rotated_pdf_page():
    pdf = pymupdf.open(ROOT / "samples" / "faulty.pdf")
    pdf[0].set_rotation(90)
    report = agent.check_document("x.pdf", pdf.tobytes(), FakeClient())
    report["issues"] = [i for i in report["issues"] if "Expired" in i.problem]
    area = red_area(build_preview(report)[0][0])
    assert area[2] - area[0] < 0.12 and area[3] - area[1] < 0.25, area


# ---------- Word and spreadsheet highlight accuracy ----------
def test_word_marks_the_exact_text():
    html = build_preview(run("faulty.docx", FakeClient(title="Staff Training Policy")))[0][0]
    marked = re.findall(r"<mark[^>]*>(.*?)</mark>", html)
    assert {"[Insert name]", "TBD", "31 March 2024", "HR-207", "HR-270"} <= set(marked), marked


# Require the same issue coordinates in both versions of the order.
@pytest.mark.parametrize("name", ["faulty.xlsx", "faulty.csv"])
def test_spreadsheet_marks_the_exact_cells(name):
    html = build_preview(run(name, FakeClient(title="Cleaning Supplies Order", document_date="2026-12-01")))[0][0]
    rows = re.findall(r"<tr>(.*?)</tr>", html)
    marked = {(r, c) for r, row in enumerate(rows) for c, cell in enumerate(re.findall(r"<td.*?</td>", row)) if "#d62828" in cell}
    assert marked == {(4, 2), (9, 2), (11, 1), (11, 2), (11, 3), (11, 4), (12, 4)}, marked


# Ensure uploaded text cannot insert active HTML into the simplified preview.
def test_document_text_cannot_add_html():
    text = 'Title,<script>alert(1)</script>\nIssued by,Acme\nDate,1 Dec 2026\nValid until,1 Jan 2020 <img src=x>\n\nID,Cost\nA,5\n'
    html = build_preview(agent.check_document("x.csv", text.encode(), FakeClient()))[0][0]
    assert "<script" not in html and "<img" not in html and "&lt;script&gt;" in html


# Keep a finding near the end of a large sheet within the preview limit.
def test_long_sheet_still_shows_the_issue():
    text = "Item,Cost\n" + "".join(f"item {n},{n}\n" for n in range(2000)) + "last,\n"
    html = build_preview(agent.check_document("x.csv", text.encode(), FakeClient()))[0][0]
    assert ">2002<" in html and "rows left out" in html and html.count("<tr>") < 310


# A damaged file should retain its issue even when no preview can be built.
def test_unreadable_file():
    assert build_preview(agent.check_document("a.pdf", b"%PDF-1.7 broken", FakeClient())) == ([], [1])
