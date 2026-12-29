"""Creates the made-up sample files in samples/. Run: python make_samples.py"""
import csv
import io
from pathlib import Path

import pymupdf
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).parent / "samples"
COMPANY = "Brightleaf Services Ltd"


def font(size):
    return ImageFont.load_default(size)


def logo():
    image = Image.new("RGB", (160, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse((10, 10, 150, 150), fill="#1f7a4d")
    draw.polygon([(80, 30), (120, 90), (80, 130), (40, 90)], fill="white")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def pdf(name, sections, reference, with_logo=True):
    document = pymupdf.open()
    page = document.new_page()
    if with_logo:
        page.insert_image(pymupdf.Rect(50, 30, 95, 75), stream=logo())
    page.insert_text((110, 58), COMPANY, fontsize=13)
    page.insert_text((50, 125), "Service Agreement", fontsize=20)
    page.insert_text((50, 150), f"Reference: {reference}", fontsize=11)
    page.insert_text((50, 167), "Date: 1 December 2026", fontsize=11)
    y = 205
    for number, (heading, body) in enumerate(sections, 1):
        page.insert_text((50, y), f"{number}. {heading}", fontsize=13)
        page.insert_textbox(pymupdf.Rect(50, y + 8, 545, y + 75), body, fontsize=11)
        y += 95
    page.insert_text((50, 815), f"{COMPANY} - Service Agreement", fontsize=9)
    document.save(OUT / name)


PARTIES = ("Parties", f"This agreement is between {COMPANY} and Harbour Lane Bakery.")
SCOPE = ("Scope of Work", "Brightleaf will clean the bakery's shop floor and windows twice a week.")
PAYMENT = ("Payment Terms", "The client pays 450 USD per month within 30 days of each invoice.")
SIGNATURES = ("Signatures", "Signed for agreement BLS-2026-014 by Maria Okafor (Brightleaf) and Tom Reyes (Harbour Lane Bakery).")


def picture(name, title, issuer, stamp, kind):
    """A drawn warehouse shelf with a small date stamp in the corner."""
    image = Image.new("RGB", (1000, 700), "#d9e2e8")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 560, 1000, 700), fill="#8d8478")
    for x in (120, 400, 680):
        draw.rectangle((x, 300, x + 200, 560), fill="#b98a55", outline="#6e4f2c", width=4)
        draw.line((x, 380, x + 200, 380), fill="#6e4f2c", width=3)
    draw.rectangle((60, 40, 940, 200), fill="white", outline="#333333", width=3)
    draw.text((90, 60), title, fill="#111111", font=font(48))
    draw.text((90, 135), issuer, fill="#333333", font=font(32))
    if stamp:
        draw.text((640, 645), stamp, fill="#ffdd33", font=font(26))
    image.save(OUT / name, kind)


def comment(document, paragraph, text):
    document.add_comment(paragraph.runs, text=text, author="Reviewer", initials="R")


def tracked_insert(paragraph, text):
    change = OxmlElement("w:ins")
    for key, value in {"id": "90", "author": "Reviewer", "date": "2026-12-01T09:00:00Z"}.items():
        change.set(qn(f"w:{key}"), value)
    run, node = OxmlElement("w:r"), OxmlElement("w:t")
    node.text = text
    run.append(node)
    change.append(run)
    paragraph._p.append(change)


def docx(name, faulty):
    document = Document()
    document.core_properties.author = ""
    document.add_heading("Staff Training Policy", 0)
    document.add_paragraph(f"Issued by: {COMPANY}")
    document.add_paragraph("Date: 1 December 2026")
    document.add_paragraph("Policy number: HR-207")
    document.add_paragraph("Valid until: " + ("31 March 2024" if faulty else "31 December 2030"))
    document.add_heading("Purpose", 1)
    document.add_paragraph("All staff complete safety training in their first month.")
    document.add_heading("Contact", 1)
    if faulty:
        document.add_paragraph("Questions go to [Insert name] in the training team.")
        document.add_paragraph("Training budget: TBD")
        comment(document, document.add_paragraph("Sessions are held every Monday."), "Is this still correct?")
        tracked_insert(document.add_paragraph("Lunch is provided."), " Bring your own drinks.")
        document.add_paragraph("This is the end of policy number HR-270.")
    else:
        document.add_paragraph("Questions go to Maria Okafor in the training team.")
        document.add_paragraph("This is the end of policy number HR-207.")
    document.save(OUT / name)


def rows(faulty):
    items = [["INV-01", "Mop heads", 10, 45.50], ["INV-02", "Window cleaner", 6, 27.00],
             ["INV-03", "Gloves", 20, 60.00], ["INV-04", "Bin bags", 15, 22.50]]
    total = 155.00
    if faulty:
        items[2][1] = None  # empty required cell
        items.append(list(items[0]))  # duplicate row
        total = 250.00  # the rows add up to 200.50
    return [["Title", "Cleaning Supplies Order"], ["Issued by", COMPANY], ["Date", "2026-12-01"],
            ["Valid until", "2024-03-31" if faulty else "2030-12-31"], [],
            ["Item ID", "Item", "Quantity", "Cost"], *items, ["Total", None, None, total]]


def xlsx(name, faulty):
    book = Workbook()
    book.active.title = "Order"
    book.properties.creator = None
    for row in rows(faulty):
        book.active.append(row)
    book.save(OUT / name)


def csv_file(name, faulty):
    with open(OUT / name, "w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerows(rows(faulty))


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    (Path(__file__).parent / "template_logo.png").write_bytes(logo())
    pdf("good.pdf", [PARTIES, SCOPE, PAYMENT, ("Validity", "This agreement is valid until 31 December 2030."), SIGNATURES],
        "BLS-2026-014")
    pdf("faulty.pdf", [PARTIES, SCOPE, SIGNATURES, ("Validity", "This agreement is valid until 31 March 2024.")],
        "BLS-2026-041", with_logo=False)
    picture("good.png", "Fire Safety Certificate", f"Issued by {COMPANY}", "VALID UNTIL 31/12/2030", "PNG")
    picture("faulty.png", "Fire Safety Certificate", f"Issued by {COMPANY}", None, "PNG")
    picture("good.jpg", "Warehouse Inspection", f"Inspected by {COMPANY}", "15 DEC 2026", "JPEG")
    picture("faulty.jpg", "Warehouse Inspection Pass", f"Issued by {COMPANY}", "EXPIRES 14/08/2024", "JPEG")
    docx("good.docx", False)
    docx("faulty.docx", True)
    xlsx("good.xlsx", False)
    xlsx("faulty.xlsx", True)
    csv_file("good.csv", False)
    csv_file("faulty.csv", True)
    Document().save(OUT / "blank.docx")
    (OUT / "wrong_extension.pdf").write_bytes((OUT / "good.png").read_bytes())
    print(f"Created {len(list(OUT.iterdir()))} files in {OUT}")
