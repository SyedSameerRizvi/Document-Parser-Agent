"""Creates the made-up sample files in samples/. Run: python make_samples.py"""
# Libraries for writing the original examples in each supported file format.
import csv
import io
from pathlib import Path

import pymupdf
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Use the same fictional issuer across the original sample set.
OUT = Path(__file__).parent / "samples"
COMPANY = "Brightleaf Services Ltd"


# ---------- Shared image assets and PDF template ----------
def font(size):
    return ImageFont.load_default(size)


# Draw the same logo used by the PDF template check.
def logo():
    image = Image.new("RGB", (160, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse((10, 10, 150, 150), fill="#1f7a4d")
    draw.polygon([(80, 30), (120, 90), (80, 130), (40, 90)], fill="white")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


# Build a service agreement from an ordered list of sections and an optional logo.
def pdf(name, sections, reference, with_logo=True):
    document = pymupdf.open()
    page = document.new_page()
    if with_logo:
        page.insert_image(pymupdf.Rect(50, 30, 95, 75), stream=logo())
    page.insert_text((110, 58), COMPANY, fontsize=13)
    page.insert_text((50, 125), "Service Agreement", fontsize=20)
    page.insert_text((50, 150), f"Reference: {reference}", fontsize=11)
    page.insert_text((50, 167), "Date: 1 December 2026", fontsize=11)
    # Leave space for each section body before placing the next heading.
    y = 205
    for number, (heading, body) in enumerate(sections, 1):
        page.insert_text((50, y), f"{number}. {heading}", fontsize=13)
        page.insert_textbox(pymupdf.Rect(50, y + 8, 545, y + 75), body, fontsize=11)
        y += 95
    page.insert_text((50, 815), f"{COMPANY} - Service Agreement", fontsize=9)
    document.save(OUT / name)


# Reuse the same section text so missing and reordered sections stand out in tests.
PARTIES = ("Parties", f"This agreement is between {COMPANY} and Harbour Lane Bakery.")
SCOPE = ("Scope of Work", "Brightleaf will clean the bakery's shop floor and windows twice a week.")
PAYMENT = ("Payment Terms", "The client pays 450 USD per month within 30 days of each invoice.")
SIGNATURES = ("Signatures", "Signed for agreement BLS-2026-014 by Maria Okafor (Brightleaf) and Tom Reyes (Harbour Lane Bakery).")


# ---------- Image samples for OCR and date checks ----------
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
    # Leave the corner empty when the sample should fail the date stamp check.
    if stamp:
        draw.text((640, 645), stamp, fill="#ffdd33", font=font(26))
    image.save(OUT / name, kind)


# ---------- Word comments, revisions and policy samples ----------
def comment(document, paragraph, text):
    document.add_comment(paragraph.runs, text=text, author="Reviewer", initials="R")


# Write a real revision element so the checker can distinguish additions from deletions.
def tracked(paragraph, text, tag="w:ins"):
    """Adds text as a tracked change: w:ins for added text, w:del for deleted text."""
    change = OxmlElement(tag)
    for key, value in {"id": "90", "author": "Reviewer", "date": "2026-12-01T09:00:00Z"}.items():
        change.set(qn(f"w:{key}"), value)
    run, node = OxmlElement("w:r"), OxmlElement("w:t" if tag == "w:ins" else "w:delText")
    node.text = text
    run.append(node)
    change.append(run)
    paragraph._p.append(change)


# Create two versions of the policy using the same headings and issuer.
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
    # Plant draft text, an open comment, a tracked insertion and conflicting policy numbers.
    if faulty:
        document.add_paragraph("Questions go to [Insert name] in the training team.")
        document.add_paragraph("Training budget: TBD")
        comment(document, document.add_paragraph("Sessions are held every Monday."), "Is this still correct?")
        tracked(document.add_paragraph("Lunch is provided."), " Bring your own drinks.")
        document.add_paragraph("This is the end of policy number HR-270.")
    else:
        document.add_paragraph("Questions go to Maria Okafor in the training team.")
        document.add_paragraph("This is the end of policy number HR-207.")
    document.save(OUT / name)


# ---------- Matching spreadsheet and CSV examples ----------
def rows(faulty):
    items = [["INV-01", "Mop heads", 10, 45.50], ["INV-02", "Window cleaner", 6, 27.00],
             ["INV-03", "Gloves", 20, 60.00], ["INV-04", "Bin bags", 15, 22.50]]
    total = 155.00
    # Introduce three independent errors in the order data.
    if faulty:
        items[2][1] = None  # empty required cell
        items.append(list(items[0]))  # duplicate row
        total = 250.00  # the rows add up to 200.50
    return [["Title", "Cleaning Supplies Order"], ["Issued by", COMPANY], ["Date", "2026-12-01"],
            ["Valid until", "2024-03-31" if faulty else "2030-12-31"], [],
            ["Item ID", "Item", "Quantity", "Cost"], *items, ["Total", None, None, total]]


# Write the order as an Excel worksheet without a default software author.
def xlsx(name, faulty):
    book = Workbook()
    book.active.title = "Order"
    book.properties.creator = None
    for row in rows(faulty):
        book.active.append(row)
    book.save(OUT / name)


# Write the same values as CSV to test both readers against identical records.
def csv_file(name, faulty):
    with open(OUT / name, "w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerows(rows(faulty))


# ---------- more faulty files, each with its own mix of problems ----------

# Exercise page-specific checks on an agreement with a second page.
def two_page_agreement(name):
    """The second page has no header or footer, the client's name is misspelled and the one-year term is over."""
    document = pymupdf.open()
    for number, sections in enumerate((
            [("Parties", f"This agreement is between {COMPANY} and Riverside Primary School."),
             ("Scope of Work", "Brightleaf will clean twelve classrooms and the dining hall every weekday evening."),
             ("Payment Terms", "The client pays 1,200 USD per month within 30 days of each invoice.")],
            [("Validity", "This agreement lasts for one year from 1 March 2023."),
             ("Signatures", "Signed by Maria Okafor (Brightleaf) and Daniel Marsh (Riverside Primery School).")]), 1):
        page, y = document.new_page(), 90
        if number == 1:
            page.insert_image(pymupdf.Rect(50, 30, 95, 75), stream=logo())
            page.insert_text((110, 58), COMPANY, fontsize=13)
            page.insert_text((50, 125), "Service Agreement", fontsize=20)
            page.insert_text((50, 150), "Reference: BLS-2023-031", fontsize=11)
            page.insert_text((50, 167), "Date: 1 March 2023", fontsize=11)
            page.insert_text((50, 815), f"{COMPANY} - Service Agreement", fontsize=9)
            y = 205
        for heading, body in sections:
            page.insert_text((50, y), heading, fontsize=13)
            page.insert_textbox(pymupdf.Rect(50, y + 8, 545, y + 75), body, fontsize=11)
            y += 95
    document.save(OUT / name)


# Use a quotation to test a complete mismatch with the agreement template.
def quotation(name):
    """Does not follow the company template, has no date, and the offer has expired."""
    document = pymupdf.open()
    page = document.new_page()
    page.draw_rect(pymupdf.Rect(0, 0, 595, 90), fill=(0.16, 0.27, 0.45), color=None)
    page.insert_text((50, 55), "Quotation", fontsize=26, color=(1, 1, 1))
    lines = ["Prepared by: Northgate Repairs", "Prepared for: Harbour Lane Bakery", "Quote number: NR-5512", "",
             "Replace two window frames: 640 USD", "Repair the back door: 180 USD", "Total: 820 USD", "",
             "This offer is valid until 30 June 2025."]
    for i, line in enumerate(lines):
        page.insert_text((50, 140 + 24 * i), line, fontsize=12)
    document.save(OUT / name)


# Rasterize the source PDF so that extracting text requires OCR.
def scanned(name, source):
    """A picture of a page, slightly turned, like a real scan. It holds no text that can be selected."""
    picture = pymupdf.open(OUT / source)[0].get_pixmap(dpi=130)
    page = Image.open(io.BytesIO(picture.tobytes("png"))).rotate(0.6, fillcolor="white", resample=Image.BICUBIC)
    buffer = io.BytesIO()
    page.convert("L").save(buffer, "JPEG", quality=80)
    document = pymupdf.open()
    document.new_page().insert_image(pymupdf.Rect(0, 0, 595, 842), stream=buffer.getvalue())
    document.save(OUT / name)


# Test whether missing metadata and unfinished wording are found together.
def proposal_docx(name):
    """An unfinished draft without an author or a date."""
    document = Document()
    document.core_properties.author = ""
    document.add_heading("Office Cleaning Proposal", 0)
    document.add_paragraph("Prepared for: {{client_name}}")
    document.add_heading("Summary", 1)
    document.add_paragraph("Lorem ipsum dolor sit amet, consectetur adipiscing elit.")
    document.add_heading("Price", 1)
    comment(document, document.add_paragraph("The monthly price is 900 USD."), "Finance has not approved this price yet.")
    tracked(document.add_paragraph("Windows are cleaned once a month."), " Carpets are cleaned for free.", "w:del")
    document.add_paragraph("Start date: to be confirmed")
    document.save(OUT / name)


# Give the agent two versions of the same meeting details to compare.
def minutes_docx(name):
    """Gives two dates for one meeting and spells the chair's name in two ways."""
    document = Document()
    document.core_properties.author = ""
    document.add_heading("Safety Meeting Minutes", 0)
    document.add_paragraph(f"Issued by: {COMPANY}")
    document.add_paragraph("Meeting date: 4 November 2026")
    document.add_paragraph("Chair: Maria Okafor")
    document.add_heading("Decisions", 1)
    document.add_paragraph("New ladders will be bought for both vans.")
    comment(document, document.add_paragraph("Every van gets a first aid kit."), "Who will order these?")
    document.add_heading("Close", 1)
    document.add_paragraph("These minutes record the meeting held on 14 November 2026, chaired by Maria Okafer.")
    document.save(OUT / name)


# Keep certificate and cost problems on separate worksheets to test locations.
def certificates_xlsx(name):
    """Expired certificates and an empty cell on one sheet, a repeated row and a wrong total on the other."""
    book = Workbook()
    book.properties.creator = None
    sheet = book.active
    sheet.title = "Certificates"
    for row in [["Title", "Staff Certificate Register"], ["Issued by", COMPANY], ["Date", "2026-12-01"], [],
                ["Staff ID", "Name", "Certificate", "Expiry date"],
                ["S-01", "Amina Khan", "First aid", "2027-05-31"], ["S-02", "Tom Reyes", "Working at height", "2025-02-28"],
                ["S-03", "Lena Fischer", None, "2028-01-15"], ["S-04", "Omar Haddad", "Fire warden", "2024-09-30"]]:
        sheet.append(row)
    # Repeat a booking without including it in the stated total.
    costs = book.create_sheet("Course costs")
    for row in [["Course", "Places", "Cost"], ["First aid", 6, 480], ["Fire warden", 4, 300], ["Working at height", 3, 390],
                ["Fire warden", 4, 300], ["Total", None, 1170]]:
        costs.append(row)
    book.save(OUT / name)


# Test a missing amount alongside incorrect group and overall totals.
def expenses_csv(name):
    """No issuer, a wrong subtotal, a wrong total and a missing amount."""
    with open(OUT / name, "w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerows([
            ["Title", "November Travel Expenses"], ["Date", "2026-11-30"], [],
            ["Expense ID", "Description", "Amount"], ["EX-01", "Fuel", "82.40"], ["EX-02", "Parking", "15.00"],
            ["Subtotal", "", "107.40"], ["EX-03", "Train ticket", "46.00"], ["EX-04", "Hotel", ""],
            ["Subtotal", "", "46.00"], ["Grand total", "", "163.40"]])


# ---------- Image examples with dated and undated objects ----------
def badge(name):
    """A contractor badge that has expired."""
    image = Image.new("RGB", (640, 900), "#1f7a4d")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((40, 40, 600, 860), 30, fill="white")
    image.paste(Image.open(io.BytesIO(logo())).resize((110, 110)), (70, 70))
    draw.text((200, 105), COMPANY, fill="#1f7a4d", font=font(34))
    draw.ellipse((245, 250, 395, 400), fill="#c9d3d9")
    draw.pieslice((195, 410, 445, 660), 180, 360, fill="#c9d3d9")
    draw.text((320, 600), "Contractor Badge", fill="#111111", font=font(46), anchor="mm")
    draw.text((320, 665), "Tom Reyes", fill="#333333", font=font(38), anchor="mm")
    draw.text((320, 780), "VALID UNTIL 30 JUN 2025", fill="#333333", font=font(32), anchor="mm")
    image.save(OUT / name, "PNG")


# Exercise the best-before label on packaging.
def label(name):
    """A package label whose best before date has passed."""
    image = Image.new("RGB", (1000, 640), "#c99b63")
    draw = ImageDraw.Draw(image)
    draw.rectangle((110, 80, 890, 560), fill="#fffdf5", outline="#333333", width=4)
    draw.text((150, 115), "Floor Cleaner Concentrate", fill="#111111", font=font(50))
    draw.text((150, 200), f"Made by {COMPANY}", fill="#333333", font=font(32))
    draw.text((150, 260), "5 litres. Keep away from children.", fill="#333333", font=font(28))
    draw.text((150, 390), "BEST BEFORE 12 JAN 2025", fill="#111111", font=font(38))
    for i in range(60):
        draw.rectangle((150 + i * 6, 470, 150 + i * 6 + (2 if i % 3 else 4), 530), fill="#111111")
    image.save(OUT / name, "JPEG", quality=92)


# Put the expiry evidence on the inspection tag.
def extinguisher_tag(name):
    """A fire extinguisher with an inspection tag that is out of date."""
    image = Image.new("RGB", (1000, 800), "#e6e2da")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 690, 1000, 800), fill="#9a948a")
    draw.rounded_rectangle((120, 210, 350, 720), 70, fill="#c62222")
    draw.rectangle((205, 140, 265, 215), fill="#333333")
    draw.line((265, 160, 390, 250, 385, 470), fill="#222222", width=18, joint="curve")
    draw.rectangle((150, 380, 320, 520), fill="white")
    draw.text((235, 450), "FIRE", fill="#c62222", font=font(52), anchor="mm")
    draw.line((265, 175, 520, 200), fill="#777777", width=4)
    draw.rounded_rectangle((470, 190, 930, 620), 18, fill="#fff3b0", outline="#8a7a2a", width=4)
    draw.text((700, 250), "Inspection Tag", fill="#111111", font=font(46), anchor="mm")
    for i, line in enumerate((f"Checked by {COMPANY}", "Extinguisher no. 7", "Location: loading bay")):
        draw.text((500, 310 + 50 * i), line, fill="#333333", font=font(25))
    draw.text((500, 510), "VALID UNTIL 15 MAR 2025", fill="#111111", font=font(32))
    image.save(OUT / name, "JPEG", quality=92)


# Reuse the same permit design for current and expired dates.
def parking_permit(name, stamp):
    image = Image.new("RGB", (1000, 640), "#24476b")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((40, 40, 960, 600), 24, fill="#f4f8fb")
    draw.rounded_rectangle((80, 90, 300, 310), 20, fill="#24476b")
    draw.text((190, 200), "P", fill="white", font=font(180), anchor="mm")
    draw.text((340, 100), "Parking Permit", fill="#111111", font=font(60))
    draw.text((340, 190), f"Issued by {COMPANY}", fill="#333333", font=font(32))
    draw.text((340, 245), "Bay 12, rear yard", fill="#333333", font=font(32))
    draw.line((80, 380, 920, 380), fill="#24476b", width=4)
    draw.text((500, 480), stamp, fill="#111111", font=font(52), anchor="mm")
    image.save(OUT / name, "PNG")


# Use a month and year stamp to exercise end-of-month expiry.
def first_aid_box(name, stamp):
    image = Image.new("RGB", (1000, 720), "#dfe7df")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 600, 1000, 720), fill="#a88a68")
    draw.rounded_rectangle((400, 95, 600, 170), 25, outline="#145c38", width=18)
    draw.rounded_rectangle((130, 140, 870, 630), 30, fill="#1f7a4d", outline="#145c38", width=6)
    draw.rectangle((205, 215, 255, 365), fill="white")
    draw.rectangle((155, 265, 305, 315), fill="white")
    draw.text((345, 220), "First Aid Kit", fill="white", font=font(64))
    draw.text((345, 310), f"Supplied by {COMPANY}", fill="white", font=font(30))
    draw.rectangle((345, 430, 745, 540), fill="white")
    draw.text((545, 485), stamp, fill="#111111", font=font(46), anchor="mm")
    image.save(OUT / name, "JPEG", quality=92)


# Vary the camera timestamp independently of the parcel scene.
def delivery_photo(name, stamp):
    """Like a phone photo: a parcel on a doorstep, a bit crooked and soft. The stamp is added by the camera."""
    image = Image.new("RGB", (1200, 900), "#b9b2a6")
    draw = ImageDraw.Draw(image)
    draw.rectangle((330, 0, 870, 560), fill="#3f5a4a")
    draw.ellipse((800, 280, 835, 315), fill="#d8b04a")
    draw.rectangle((0, 560, 1200, 900), fill="#8c877e")
    draw.polygon([(330, 470), (420, 400), (960, 400), (870, 470)], fill="#d3a970")
    draw.polygon([(870, 470), (960, 400), (960, 700), (870, 790)], fill="#a77c47")
    draw.rectangle((330, 470, 870, 790), fill="#bf9259")
    draw.rectangle((370, 520, 780, 740), fill="white")
    for i, (line, size) in enumerate((("Proof of Delivery", 40), (f"From: {COMPANY}", 28), ("To: Harbour Lane Bakery", 28))):
        draw.text((390, 540 + 60 * i), line, fill="#111111", font=font(size))
    image = image.rotate(-2, resample=Image.BICUBIC, fillcolor="#8c877e").filter(ImageFilter.GaussianBlur(0.8))
    if stamp:
        ImageDraw.Draw(image).text((800, 840), stamp, fill="#ffb347", font=font(34))
    image.save(OUT / name, "JPEG", quality=85)


# Test a readable safety notice with no date anywhere in the image.
def poster(name):
    """A safety notice that nobody dated."""
    image = Image.new("RGB", (800, 1000), "#ffd21f")
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, 760, 960), outline="#111111", width=12)
    draw.polygon([(400, 110), (580, 420), (220, 420)], fill="#111111")
    draw.text((400, 330), "!", fill="#ffd21f", font=font(190), anchor="mm")
    draw.text((400, 510), "Wet Floor Notice", fill="#111111", font=font(68), anchor="mm")
    for i, line in enumerate(("Walk slowly near the entrance.", "Report spills at the front desk.", f"Issued by {COMPANY}")):
        draw.text((400, 630 + 70 * i), line, fill="#111111", font=font(36), anchor="mm")
    image.save(OUT / name, "PNG")


# Create image pairs with current, expired and absent stamps.
def more_images():
    extinguisher_tag("faulty_extinguisher.jpg")
    parking_permit("faulty_parking_permit.png", "EXPIRES 31/10/2025")
    parking_permit("good_parking_permit.png", "EXPIRES 31/12/2030")
    first_aid_box("faulty_first_aid.jpg", "EXP 08/2025")
    first_aid_box("good_first_aid.jpg", "EXP 11/2030")
    delivery_photo("faulty_delivery.jpg", None)
    delivery_photo("good_delivery.jpg", "18 DEC 2026 14:32")
    poster("faulty_poster.png")


# Generate the additional failure cases after their source files exist.
def more_faulty_files():
    two_page_agreement("faulty_school_agreement.pdf")
    quotation("faulty_wrong_template.pdf")
    scanned("faulty_scan.pdf", "faulty.pdf")
    proposal_docx("faulty_proposal.docx")
    minutes_docx("faulty_minutes.docx")
    certificates_xlsx("faulty_certificates.xlsx")
    expenses_csv("faulty_expenses.csv")
    badge("faulty_badge.png")
    label("faulty_label.jpg")
    picture("faulty_no_date.jpg", "Forklift Inspection", f"Inspected by {COMPANY}", None, "JPEG")
    # Truncate a valid workbook to simulate a damaged upload.
    (OUT / "faulty_damaged.xlsx").write_bytes((OUT / "good.xlsx").read_bytes()[:2000])


# ---------- Rebuild the original samples and template logo ----------
if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    (Path(__file__).parent / "template_logo.png").write_bytes(logo())
    # Generate the passing agreement and a version with several template violations.
    pdf("good.pdf", [PARTIES, SCOPE, PAYMENT, ("Validity", "This agreement is valid until 31 December 2030."), SIGNATURES],
        "BLS-2026-014")
    pdf("faulty.pdf", [PARTIES, SCOPE, SIGNATURES, ("Validity", "This agreement is valid until 31 March 2024.")],
        "BLS-2026-041", with_logo=False)
    # Cover valid, absent and expired image dates.
    picture("good.png", "Fire Safety Certificate", f"Issued by {COMPANY}", "VALID UNTIL 31/12/2030", "PNG")
    picture("faulty.png", "Fire Safety Certificate", f"Issued by {COMPANY}", None, "PNG")
    picture("good.jpg", "Warehouse Inspection", f"Inspected by {COMPANY}", "15 DEC 2026", "JPEG")
    picture("faulty.jpg", "Warehouse Inspection Pass", f"Issued by {COMPANY}", "EXPIRES 14/08/2024", "JPEG")
    # Write paired Word, Excel and CSV samples.
    docx("good.docx", False)
    docx("faulty.docx", True)
    xlsx("good.xlsx", False)
    xlsx("faulty.xlsx", True)
    csv_file("good.csv", False)
    csv_file("faulty.csv", True)
    # Exercise blank content and a misleading file extension.
    Document().save(OUT / "blank.docx")
    (OUT / "wrong_extension.pdf").write_bytes((OUT / "good.png").read_bytes())
    # Build the cases that depend on the base examples.
    more_faulty_files()
    more_images()
    print(f"Created {len(list(OUT.iterdir()))} files in {OUT}")
