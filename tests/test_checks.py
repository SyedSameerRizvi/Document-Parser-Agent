"""Fast tests that need no API key: python -m pytest tests/test_checks.py"""
import datetime as dt
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace as Obj

import pymupdf
import pytest
from PIL import Image

# ---------- Offline test setup and shared helpers ----------
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import agent
import checks

# Use a fixed comparison date for tests that supply their own clock.
TODAY = dt.date(2026, 12, 30)


# Reset the vision service cooldown so one simulated failure cannot affect later tests.
@pytest.fixture(autouse=True)
def image_models_are_up(monkeypatch):
    monkeypatch.setattr(agent, "_images_down_until", 0.0)


# Build small spreadsheet examples entirely in memory.
def csv_doc(text):
    return checks.load("x.csv", text.encode())


# Run the local rules on a sample without creating an AI client.
def problems(name):
    doc = checks.load(name, (ROOT / "samples" / name).read_bytes())
    found = list(doc.issues)
    if doc.readable:
        for check in checks.CHECKS[doc.kind].values():
            found += check(doc)
    return " / ".join(f"{i.problem} @ {i.where}" for i in found)


# ---------- Date parsing and expiry rules ----------
@pytest.mark.parametrize("text, expected, ambiguous", [
    ("03/04/2027", dt.date(2027, 4, 3), True), ("25/12/2027", dt.date(2027, 12, 25), False),
    ("08/25/2027", dt.date(2027, 8, 25), False), ("2027-03-04", dt.date(2027, 3, 4), False),
    ("14 AUG 2027", dt.date(2027, 8, 14), False), ("August 14, 2027", dt.date(2027, 8, 14), False),
    ("14.08.27", dt.date(2027, 8, 14), False), ("1st March 2027", dt.date(2027, 3, 1), False),
    ("5th of December 2026", dt.date(2026, 12, 5), False), ("EXP 01/24", dt.date(2024, 1, 31), False),
    ("14 AUG'27", dt.date(2027, 8, 14), False), ("Feb 2028", dt.date(2028, 2, 29), False), ("04/2027", dt.date(2027, 4, 30), False)])
def test_dates(text, expected, ambiguous):
    [found] = checks.find_dates(text)
    assert (found.value, found.ambiguous) == (expected, ambiguous)


# Reject impossible dates and unrelated strings containing digits.
@pytest.mark.parametrize("text", ["31/02/2027", "BLS-2026-014", "call 555 1234", "00/0000"])
def test_not_dates(text):
    assert checks.find_dates(text) == []


# Distinguish expiry wording from issue dates and validity start dates.
@pytest.mark.parametrize("line, expired", [
    ("Valid from 01/01/2025 to 31/12/2030", False), ("Issued 1 Jan 2020, valid until 1 Jan 2030", False),
    ("Expiry date: 29/12/2026", True), ("Expires 30/12/2026", False), ("Date: 1 Jan 2020", False),
    ("Valid from: 1 Jan 2025", False), ("No expiry. Issued 1 Jan 2020", False),
    ("A valid passport was presented on 5 May 2024", False), ("Invalid if altered after 5 May 2024", False),
    ("Validity: 5 years from 1 Jan 2025", False), ("Issued 1 Jan 2020, expires 1 Jan 2030", False),
    ("Valid until 31 December 2024. Next review 1 January 2030", True), ("Validity: 1 Jan 2023 \u2013 1 Jan 2025", True),
    ("On 31 December 2024 this agreement expires", True), ("EXP 01/24", True), ("Valid until | 2024-03-31 | ", True)])
def test_expiry(line, expired):
    doc = checks.Document("x", kind="DOCX", lines=[("p1", line)])
    assert any(i.certain for i in checks.check_expiry(doc, TODAY)) == expired


# Check that a column heading can supply the expiry label for the rows below.
def test_expiry_column_in_spreadsheet():
    doc = csv_doc("Item,Expiry date\nMilk,2024-01-01\nRice,2030-01-01\n")
    assert [i.where for i in checks.check_expiry(doc, TODAY)] == ["cell B2"]


# ---------- Spreadsheet arithmetic and required fields ----------
def test_subtotals_and_grand_total():
    good = "Item,Cost\nA,10\nB,20\nSubtotal,30\nC,5\nSubtotal,5\nGrand total,35\n"
    assert checks.check_totals(csv_doc(good)) == []
    assert [i.where for i in checks.check_totals(csv_doc(good.replace("l,35", "l,36")))] == ["cell B7"]


# Optional cells may stay blank and currency symbols must not change the sum.
def test_optional_column_and_currency():
    doc = csv_doc('Item,Cost,Notes (optional)\nA,"$1,000.50",\nB,$2.00,\nTotal,"$1,002.50",\n')
    assert checks.check_empty_cells(doc) == [] and checks.check_totals(doc) == []


# ---------- Expected results for samples and unreadable files ----------
@pytest.mark.parametrize("name, expected", [
    ("good.pdf", []), ("good.docx", []), ("good.xlsx", []), ("good.csv", []),
    ("faulty.pdf", ["'Payment Terms' is missing", "wrong order", "logo is missing", "Expired"]),
    ("faulty.docx", ["[Insert name]", "'TBD'", "Tracked change", "Unresolved comment", "Expired"]),
    ("faulty.xlsx", ["cell B9", "duplicate of row 7", "cell D12", "Expired"]),
    ("faulty.csv", ["cell B9", "duplicate of row 7", "cell D12", "Expired"]),
    ("blank.docx", ["blank"])])
def test_samples(name, expected):
    found = problems(name)
    assert all(text in found for text in expected)
    assert expected or not found


# Exercise validation before any model request is needed.
@pytest.mark.parametrize("name, data, message", [
    ("a.txt", b"hello", "Unsupported"), ("a.pdf", b"", "blank"), ("a.pdf", b"%PDF-1.7 broken", "could not be opened"),
    ("a.docx", b"PK broken", "damaged"), ("a.csv", b"\n\n", "blank")])
def test_bad_files(name, data, message):
    report = agent.check_document(name, data, clients=None)
    assert report["result"] == "Fail" and message in report["issues"][0].problem


# ---------- Simulated agent responses ----------
class FakeClient:
    """Submits fixed findings at once, without choosing any check."""

    # Start with a complete submission and let each case replace individual fields.
    def __init__(self, answer="YES", **findings):
        self.answer = answer
        self.findings = {"title": "Service Agreement", "issuer_or_author": checks.TEMPLATES[0]["header"],
                         "document_date": "1 December 2026", "expiry_dates": [], "conflicts": [],
                         "leftover_placeholders": [], **findings}
        self.chat = Obj(completions=Obj(create=self.create))
        self.with_options = lambda **_: self

    # Expose the NVIDIA adapter so these tests exercise the Chat Completions path.
    def get(self, service):
        return self if service == "nvidia" else None

    # Return either a structured submission or an answer to a conflict question.
    def create(self, tools=None, **_):
        call = Obj(id="1", function=Obj(name="submit_findings", arguments=json.dumps(self.findings)),
                   model_dump=lambda **_: {})
        return Obj(choices=[Obj(message=Obj(content=self.answer, tool_calls=[call] if tools else None))])


# Run the full agent on a sample with the test's chosen client.
def run(name, client):
    return agent.check_document(name, (ROOT / "samples" / name).read_bytes(), client)


# Check that Python still runs every required rule when the model submits immediately.
def test_checks_the_ai_skips_still_run():
    report = run("faulty.pdf", FakeClient("NO"))
    assert report["result"] == "Fail" and len(report["issues"]) == 4


# Unsupported model claims belong in the review list.
def test_invented_values_do_not_fail_a_document():
    report = run("good.pdf", FakeClient(title="Made Up", conflicts=[
        "junk", {"what": "name", "first_value": "Nobody", "second_value": "Maria Okafor"}]))
    assert report["result"] == "Pass" and "Made Up" in report["needs_review"][0].problem


# Only a confirmed contradiction should fail the file.
@pytest.mark.parametrize("answer, result", [("YES", "Fail"), ("NO", "Pass"), ("Hard to say", "Pass")])
def test_conflict_is_confirmed(answer, result):
    conflict = {"what": "name", "first_value": "Tom Reyes", "second_value": "Maria Okafor"}
    assert run("good.pdf", FakeClient(answer, conflicts=[conflict]))["result"] == result


# A required field can be genuinely absent even when the rest of the reply is valid.
def test_missing_title_fails():
    assert run("good.pdf", FakeClient(title=None))["result"] == "Fail"


# Simulate an unconfigured installation and check the incomplete result.
def test_no_key_is_never_a_pass(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert run("good.pdf", None)["result"] == "Incomplete"
    report = run("good.png", None)
    assert report["result"] == "Incomplete" and not report["issues"]


# ---------- Document layout and formatting edge cases ----------
def test_expiry_label_and_date_on_separate_lines():
    lines = [("p1", "Valid from: 1 Jan 2025"), ("p2", "Valid until:"), ("p3", "1 Jan 2026"), ("p4", "Signed 1 Jan 2020")]
    found = [i for i in checks.check_expiry(checks.Document("x", lines=lines), TODAY) if i.certain]
    assert [i.where for i in found] == ["p3"]


# Check which total labels should trigger a confirmed arithmetic error.
@pytest.mark.parametrize("label, fails", [
    ("Net total", True), ("Total payable", True), ("Total USD", True), ("Invoice total", True), ("Total tax", False)])
def test_total_labels(label, fails):
    assert bool(checks.check_totals(csv_doc(f"Item,Cost\nA,10 USD\nB,20 USD\n{label},99 USD\n"))) == fails


# Exclude notes and other non-data rows from the table checks.
def test_spreadsheet_false_alarms():
    assert checks.check_totals(csv_doc("Item,Year,Unit price,Cost\nA,2024,5,10\nB,2025,7,20\nTotal,2025,6,30\n")) == []
    assert checks.check_totals(csv_doc('Item;Cost\nA;1.234,50\nB;20,5\nTotal;1.255,00\n')) == []
    invoice = csv_doc("ID,Item,Cost\n1,A,10\nSubtotal,,10\nTax,,2\nTotal,,12\n\nPrepared by,Sam,\n")
    assert checks.check_empty_cells(invoice) == [] and checks.check_totals(invoice) == []


# Exercise encoding detection alongside an empty total row.
def test_empty_total_and_utf16():
    assert "empty" in checks.check_totals(csv_doc("Item,Cost\nA,10\nTotal,\n"))[0].problem
    assert checks.load("x.csv", "Item,Cost\nA,10\n".encode("utf-16")).readable


# Distinguish unfinished Word fields from ordinary prose.
@pytest.mark.parametrize("text, found", [
    ("[Address]", True), ("{{client_name}}", True), ("to be determined", True), ("[Client Name]", True),
    ("Click or tap here to enter text.", True), ("<name@example.com>", False), ("[name withheld]", False)])
def test_placeholders(text, found):
    assert bool(checks.PLACEHOLDER.search(text)) == found


# Exercise Word content that a simple body-paragraph reader would miss.
def test_docx_tabs_footnotes_and_text_boxes():
    import zipfile
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
    box = "<w:txbxContent><w:p><w:r><w:t>TODO</w:t></w:r></w:p></w:txbxContent>"
    body = (f"<w:document {w} {mc}><w:body><w:p><w:r><w:t>Budget</w:t><w:tab/><w:t>TBD</w:t></w:r></w:p>"
            f"<w:p><w:r><mc:AlternateContent><mc:Choice>{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback>"
            "</mc:AlternateContent></w:r></w:p><w:tbl><w:tr><w:trPr><w:ins/></w:trPr><w:tc><w:p/></w:tc></w:tr></w:tbl>"
            "</w:body></w:document>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", body)
        archive.writestr("word/footnotes.xml", f"<w:footnotes {w}><w:p><w:r><w:t>TBC</w:t></w:r></w:p></w:footnotes>")
    doc = checks.load("x.docx", buffer.getvalue())
    found = [i.problem for i in checks.check_drafts(doc)]
    assert [sum(word in p for p in found) for word in ("TBD", "TODO", "TBC", "table row")] == [1, 1, 1, 1], found


# Ignore numbering variations when matching PDF section titles.
@pytest.mark.parametrize("text", ["I. Parties", "1.0 Parties", "(1) Parties", "Article 1 Parties", "Section 1: Parties",
                                  "Parties", "1 Parties", "a) Parties"])
def test_heading_numbers(text):
    assert checks._plain(checks.HEADING_NUMBER.sub("", text)) == "parties"


# ---------- Unexpected model replies and retry behaviour ----------
@pytest.mark.parametrize("bad", [{"conflicts": 5}, {"expiry_dates": None}, {"conflicts": {"what": "x"}}])
def test_malformed_findings_are_never_a_pass(bad):
    assert run("good.pdf", FakeClient(**bad))["result"] == "Incomplete"


# A non-date supplied by the model needs human review.
def test_a_date_that_is_not_a_date_is_noted():
    report = run("good.pdf", FakeClient(document_date="Service Agreement"))
    assert "not a date" in report["needs_review"][0].problem
    assert run("good.pdf", FakeClient(title="Unknown"))["result"] == "Fail"


# Exercise the table checks on a large generated input.
def test_big_sheet_is_fast():
    import time
    doc = csv_doc("Item,Cost\n" + "".join(f"item {n},{n}\n" for n in range(5000)))
    start = time.time()
    checks.check_expiry(doc)
    assert time.time() - start < 2


# Different records in a table can legitimately have different values.
def test_different_table_rows_are_not_a_conflict():
    conflict = {"what": "item ID", "first_value": "INV-01", "second_value": "INV-03"}
    client = FakeClient(title="Cleaning Supplies Order", document_date="2026-12-01", conflicts=[conflict])
    assert run("good.xlsx", client)["result"] == "Pass"


# Simulate temporary and persistent rate limits without waiting in real time.
@pytest.mark.parametrize("failures, result", [(3, "Pass"), (99, "Incomplete")])
def test_rate_limit_is_waited_out(monkeypatch, failures, result):
    from openai import RateLimitError
    monkeypatch.setattr(agent.time, "sleep", lambda seconds: None)
    client, left = FakeClient(), [failures]
    answer = client.create

    def create(**request):
        if left[0]:
            left[0] -= 1
            raise RateLimitError.__new__(RateLimitError)  # its arguments differ between versions
        return answer(**request)

    client.chat.completions.create = create
    assert run("good.pdf", client)["result"] == result


# Check the second opinion requested for reference mismatches found by Python.
@pytest.mark.parametrize("answer, result", [("YES", "Fail"), ("NO", "Pass")])
def test_overlooked_reference_conflict_is_raised_by_python(answer, result):
    text = "Title,Order\nIssued by,Acme\nDate,1 Dec 2026\nRef,HR-207\nRef,HR-300\n\nID,Cost\nAA-1,5\nAA-2,6\n"
    client = FakeClient(answer, title="Order", issuer_or_author="Acme", document_date="1 Dec 2026")
    report = agent.check_document("x.csv", text.encode(), client)
    assert report["result"] == result
    assert [i.problem for i in report["issues"]] == (
        ["Conflicting reference number: 'HR-207' and 'HR-300'"] if answer == "YES" else [])


# Keep document metadata separate from tables with few columns.
def test_title_rows_are_not_taken_for_a_small_table():
    doc = csv_doc("Title,Order\nIssued by,Acme\nDate,1 December 2026\nValid until,03/04/2030\n\nID,Cost\nA,5\nTotal,6\n")
    assert [i.where for i in checks.check_totals(doc)] == ["cell B8"]
    assert "two ways" in checks.check_expiry(doc, TODAY)[0].problem


# ---------- images and scans ----------

# Simulate a vision service that can return OCR lines or an API error.
class ImageClient(FakeClient):
    """A vision model that reads the given lines, or fails if there are none. Counts how often it is asked."""

    def __init__(self, lines=None, **findings):
        super().__init__(**findings)
        self.lines, self.asked = lines, 0

    def create(self, tools=None, **request):
        if tools:
            return super().create(tools=tools)
        self.asked += 1
        if self.lines is None:
            raise agent.OpenAIError("image input is down")
        reply = "```json\n" + json.dumps({"lines": [{"text": t, "position": "top left"} for t in self.lines]}) + "\n```"
        return Obj(choices=[Obj(message=Obj(content=reply, tool_calls=None))])


# Encode generated test pictures in memory.
def png(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


# Build an image-only PDF from a sample page at a controlled resolution.
def scan(name, pages=1, dpi=150):
    source = pymupdf.open(ROOT / "samples" / name)
    pdf = pymupdf.open()
    for _ in range(pages):
        pdf.new_page().insert_image(source[0].rect, pixmap=source[0].get_pixmap(dpi=dpi))
    return pdf.tobytes()


# Verify when local OCR is enough and when the vision backup is contacted.
@pytest.mark.parametrize("name, problem, asked", [
    ("good.png", None, 0), ("good.jpg", None, 0), ("faulty.jpg", "Expired", 0), ("faulty.png", "No date stamp", 2)])
def test_images_are_read_locally(name, problem, asked):
    title = "Fire Safety Certificate" if name.endswith("png") else "Warehouse Inspection"
    client = ImageClient(title=title)
    report = run(name, client)
    assert [i.problem for i in report["issues"] if problem not in i.problem] == [] if problem else report["result"] == "Pass"
    assert report["result"] == ("Fail" if problem else "Pass")
    assert client.asked == asked  # both image models, and only when no date was found


# Supply a date through the backup reader after the local pass misses it.
def test_vision_model_can_find_a_date_the_local_reader_missed():
    client = ImageClient(["Fire Safety Certificate", "Issued by Brightleaf Services Ltd", "VALID UNTIL 31/12/2030"],
                         title="Fire Safety Certificate")
    assert run("faulty.png", client)["result"] == "Pass"


# Check the outcome when neither image reader can supply evidence.
def test_unreadable_image_is_never_judged(monkeypatch):
    def broken(data):
        raise agent.AgentError("no reader")
    monkeypatch.setattr(agent, "_read_locally", broken)
    report = run("good.png", ImageClient())
    assert report["result"] == "Incomplete" and not report["issues"]


# Apply the same document rules to a scanned agreement.
def test_scanned_pdf_gets_every_check():
    assert agent.check_document("scan.pdf", scan("good.pdf"), ImageClient())["result"] == "Pass"
    found = " / ".join(i.problem for i in agent.check_document("scan.pdf", scan("faulty.pdf"), ImageClient())["issues"])
    assert all(text in found for text in ("'Payment Terms' is missing", "wrong order", "logo", "Expired")), found


# Cover the scan limit and the warning about unread pages.
def test_long_scan_is_read_to_the_limit(monkeypatch):
    monkeypatch.setattr(checks, "MAX_SCANNED_PAGES", 2)
    report = agent.check_document("scan.pdf", scan("good.pdf", pages=3), ImageClient())
    assert report["result"] == "Incomplete" and "first 2 of 3" in report["incomplete"][0], report


# Look for image text even when the PDF also has selectable text.
def test_scan_inside_a_typed_pdf_page_is_read():
    pdf = pymupdf.open(ROOT / "samples" / "good.pdf")
    page = pdf.new_page()
    page.insert_text((110, 58), checks.TEMPLATES[0]["header"])
    page.insert_text((50, 815), checks.TEMPLATES[0]["footer"])
    page.insert_image(pymupdf.Rect(50, 150, 545, 500), filename=ROOT / "samples" / "faulty.jpg")
    report = agent.check_document("mixed.pdf", pdf.tobytes(), ImageClient())
    assert [i.where for i in report["issues"]] == ["page 2 picture, bottom right"], report


# Check the logo against several possible marks in the header.
@pytest.mark.parametrize("draw, right_logo", [
    (lambda page, logo: page.insert_image(pymupdf.Rect(450, 40, 530, 120), stream=logo), True),
    (lambda page, logo: page.insert_image(pymupdf.Rect(50, 30, 80, 60), stream=logo), True),
    (lambda page, logo: page.insert_image(pymupdf.Rect(50, 30, 95, 75), stream=png(Image.new("RGB", (90, 90), "red"))), False),
    (lambda page, logo: page.draw_circle((72, 52), 22, fill=(0.1, 0.5, 0.3)), False),
    (lambda page, logo: None, False)])
def test_logo_must_be_the_right_one(draw, right_logo):
    page = pymupdf.open().new_page()
    page.insert_text((110, 58), "Brightleaf Services Ltd", fontsize=13)
    page.insert_text((50, 125), "Service Agreement", fontsize=20)
    draw(page, (ROOT / "template_logo.png").read_bytes())
    assert checks.has_logo(page, "template_logo.png") == right_logo


# Prefer the template named by the document title.
def test_template_is_picked_by_title(monkeypatch):
    invoice = {"title": "Invoice", "header": "Brightleaf", "footer": "Brightleaf", "logo": None, "sections": ["Items", "Total"]}
    monkeypatch.setattr(checks, "TEMPLATES", [invoice, *checks.TEMPLATES])
    assert "Payment Terms" in problems("faulty.pdf") and problems("good.pdf") == ""


# Check that the Office readers queue embedded pictures for OCR.
def test_pictures_inside_word_and_excel_are_read():
    from docx import Document
    from openpyxl import load_workbook
    from openpyxl.drawing.image import Image as Picture
    word, excel = io.BytesIO(), io.BytesIO()
    document = Document(ROOT / "samples" / "good.docx")
    document.add_picture(str(ROOT / "samples" / "faulty.jpg"))
    document.save(word)
    book = load_workbook(ROOT / "samples" / "good.xlsx")
    book.active.add_image(Picture(ROOT / "samples" / "faulty.jpg"), "H2")
    book.save(excel)
    for name, data, title in (("x.docx", word, "Staff Training Policy"), ("x.xlsx", excel, "Cleaning Supplies Order")):
        report = agent.check_document(name, data.getvalue(), ImageClient(title=title, document_date="1 December 2026"
                                                                         if name == "x.docx" else "2026-12-01"))
        assert [(i.problem[:7], i.where) for i in report["issues"]] == [("Expired", "picture 1, bottom right")], report


# Keep the rows and totals of separate tables independent.
def test_several_tables_on_one_sheet():
    doc = csv_doc("Title,Order\nItem,Quantity,Cost\nA,1,10\nB,,20\n\nC,3,5\nTotal,,35\n\nPrepared by,Sam\n\n"
                  "Worker,Hours\nAnn,8\nAnn,8\nTotal,17\n")
    assert [t[1] for t in checks.tables(doc)] == [2, 11]
    assert [i.where for i in checks.check_empty_cells(doc)] == ["cell B4"]
    assert [i.where for i in checks.check_duplicates(doc)] == ["row 13"]
    assert [i.where for i in checks.check_totals(doc)] == ["cell B14"]


# Exercise model fallback after a failed request.
def test_backup_model_takes_over():
    client, used = FakeClient(), []
    answer = client.create

    def create(model, **request):
        used.append(model)
        if model == agent.TEXT_MODELS[1][1]:
            raise agent.OpenAIError("down")
        return answer(**request)

    client.chat.completions.create = create
    assert run("good.pdf", client)["result"] == "Pass" and used == [model for _, model in agent.TEXT_MODELS[1:]]


# Try rotated stamps and dates with unusual spacing.
@pytest.mark.parametrize("stamp, turn", [("12 11 2024", 0), ("14/08/2027", 90), ("14/08/2027", 180), ("14 AUG '27", 0)])
def test_awkward_date_stamps(stamp, turn):
    from PIL import ImageDraw, ImageFont
    image = Image.new("RGB", (900, 700), "#7d8f9a")
    ImageDraw.Draw(image).text((560, 600), stamp, fill="#ffdd33", font=ImageFont.load_default(40))
    assert agent._has_date(agent._read_locally(png(image.rotate(turn, expand=True))))


# ---------- Simulated OpenAI Responses API and provider selection ----------
class FakeOpenAI:
    """Follows the Responses API: chooses one check, then submits. Fails if given an error."""

    def __init__(self, error=None):
        self.error, self.requests = error, []
        self.responses = Obj(create=self.create)

    def create(self, **request):
        self.requests.append(request)
        if self.error:
            raise self.error
        name, arguments = ("check_expiry", "") if len(self.requests) == 1 else (
            "submit_findings", json.dumps(FakeClient().findings))
        return Obj(output_text="", output=[Obj(type="reasoning"), Obj(type="function_call", call_id=f"c{len(self.requests)}",
                                                                      name=name, arguments=arguments)])


# Verify the first provider used when both clients are configured.
def test_openai_is_used_first():
    openai, nvidia = FakeOpenAI(), FakeClient()
    nvidia.chat.completions.create = None  # would crash if it were called
    report = run("good.pdf", {"openai": openai, "nvidia": nvidia})
    assert report["result"] == "Pass", report
    assert "The document was read by gpt-6-luna" in report["steps"] and "AI chose check_expiry" in report["steps"]
    assert [item["type"] for item in openai.requests[1]["input"][2:]] == ["function_call", "function_call_output"]
    assert all(request["store"] is False for request in openai.requests)


# An exhausted quota should trigger the backup without a retry delay.
def test_nvidia_takes_over_without_waiting_when_openai_has_no_credit(monkeypatch):
    from openai import RateLimitError
    monkeypatch.setattr(agent.time, "sleep", lambda seconds: pytest.fail("should not wait"))
    error = RateLimitError.__new__(RateLimitError)
    error.code = "insufficient_quota"
    report = run("good.pdf", {"openai": FakeOpenAI(error), "nvidia": FakeClient()})
    assert report["result"] == "Pass" and any("nemotron-3-ultra" in step for step in report["steps"]), report
    assert run("good.pdf", {"openai": FakeOpenAI(error)})["result"] == "Incomplete"


# ---------- Regression cases for document dates and report quality ----------
@pytest.mark.parametrize("text, expected", [
    ("made this 25th day of May, 1999", (1999, 5, 25)), ("effective July 11 , 2006", (2006, 7, 11)),
    ("22Mar 1812:44:00PM", (2018, 3, 22)), ("02/01/1611:41:47AM", (2016, 1, 2)), ("02/01/201611:41:47", (2016, 1, 2)),
    ("20210419 A", (2021, 4, 19)), ("2021 08 24", (2021, 8, 24)), ("03 Jun 2016 12:26pm", (2016, 6, 3))])
def test_dates_as_real_documents_write_them(text, expected):
    assert [d.value for d in checks.find_dates(text)] == [dt.date(*expected)]


# Keep compact IDs and phone numbers out of date detection.
@pytest.mark.parametrize("text", ["INV-20260101", "ORD20260101", "2010 2011 2012", "20211350", "call 0120210419"])
def test_numbers_that_are_not_dates(text):
    assert not checks.find_dates(text)


# Every confirmed issue and review item should explain its reasoning.
@pytest.mark.parametrize("name", sorted(p.name for p in (ROOT / "samples").glob("*") if "good" not in p.name))
def test_every_issue_says_why(name):
    client = (ImageClient if name.endswith(("png", "jpg")) else FakeClient)(
        title=None, document_date=None, conflicts=[{"what": "name", "first_value": "Brightleaf", "second_value": "Date"}])
    report = run(name, client)
    assert report["issues"] and all(i.why for i in report["issues"] + report["needs_review"])


# Preserve the model's reason when confirming a conflict.
def test_reason_for_a_conflict_comes_from_the_ai():
    conflict = {"what": "name", "first_value": "Tom Reyes", "second_value": "Maria Okafor"}
    report = run("good.pdf", FakeClient("Reason: Two people are named as owner.\nYES", conflicts=[conflict]))
    assert report["issues"][0].why == "Two people are named as owner."


# Group the same missing template element across many pages.
def test_same_problem_on_many_pages_is_one_issue():
    pdf = pymupdf.open()
    for _ in range(12):
        pdf.new_page().insert_text((50, 300), "Some other contract")
    problems = [(i.problem, i.where) for i in checks.check_template(checks.load("x.pdf", pdf.tobytes()))]
    assert len(problems) == 4 and problems[1][1] == "pages 1 to 12, top", problems


# Allow for single-character OCR errors only when the source is an image.
@pytest.mark.parametrize("first, second, misread", [
    ("VE0S", "VE05", True), ("1160", "11.60", True), ("BLS-2026-041", "BLS-2026-014", False), ("Tom", "Maria", False)])
def test_one_misread_character_in_a_picture_is_not_a_conflict(first, second, misread):
    doc = checks.Document("x.png", boxes=[("image", first, "image", None), ("image", second, "image", None)])
    assert agent._could_be_misread(doc, first, second) == misread
    assert not agent._could_be_misread(checks.Document("x.docx"), first, second)


# Group missing values while retaining one highlight per missing cell.
def test_many_empty_cells_in_a_column_are_one_issue():
    text = "Item,Cost\n" + "".join(f"item {n},\n" for n in range(40)) + "last,5\n"
    issues = checks.check_empty_cells(checks.load("x.csv", text.encode()))
    assert [(i.problem, i.where, len(i.marks)) for i in issues] == [
        ("Required column 'Cost' has 40 empty cells", "cells B2 to B41", 40)]


# Check end-of-month calculations and reject terms without usable evidence.
@pytest.mark.parametrize("term, ended", [
    ({"start_date": "1 December 2020", "length": 3, "unit": "years"}, "01 December 2023"),
    ({"start_date": "31 January 2020", "length": 1, "unit": "months"}, "29 February 2020"),
    ({"start_date": "1 December 2020", "length": 90, "unit": "years"}, None),
    ({"start_date": "5 May 2011", "length": 1, "unit": "years"}, None),  # this date is not in the document
    ({"start_date": "soon", "length": 1, "unit": "years"}, None),
    ({"start_date": "1 December 2020", "length": 10 ** 9, "unit": "days"}, None), ("three years", None), (None, None)])
def test_term_that_is_over(term, ended):
    if isinstance(term, dict):
        term["words"] = "runs for a while"
    doc = checks.Document("x.pdf", "PDF", lines=[("page 1", "Made on 1 December 2020 or 31 January 2020. It runs for a while.")])
    issues = agent._ended_term(doc, term)
    assert [i.problem for i in issues] == ([f"The term may have expired on {ended}"] if ended else [])
    assert not any(i.certain for i in issues)
