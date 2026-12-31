# Streamlit entry point for uploading files, running the agent and reviewing results.
import re
from pathlib import Path
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import streamlit as st
from streamlit.components.v1 import declare_component

import checks
from agent import check_document
from preview import build_preview, viewer_data

# ---------- Viewer location, status labels and interface styles ----------
VIEWER = Path(__file__).parent / "viewer" / "public"
SAMPLES = {path.name: path for path in (Path(__file__).parent / "samplesv2").glob("*")
           if path.is_file() and path.suffix[1:].lower() in checks.EXTENSIONS}

LOOKS = {"Pass": (":material/check_circle:", "green"), "Fail": (":material/cancel:", "red"),
         "Incomplete": (":material/warning:", "orange")}
WORDS = {"Pass": "passed", "Fail": "failed", "Incomplete": "incomplete"}
# Explain the checks available for each upload format before the first run.
CHECKED = """
| File | What is checked |
|---|---|
| Every file | Opens, isn't blank, matches its extension. Has a title, a date and an author. Hasn't expired. Names, dates and reference numbers agree |
| PDF | Follows the company template: sections, order, logo, header and footer |
| PNG, JPG | Has a date stamp |
| DOCX | No comments, tracked changes or placeholders left in |
| XLSX, CSV | No empty required cells, duplicate rows or wrong totals |
"""
# Keep the uploader centered and leave room for side-by-side results.
STYLE = """<style>
.stMainBlockContainer { padding:3.4rem clamp(1rem, 3vw, 3.5rem) 2rem; max-width:1750px; }
.stMain h1 { font-size:1.65rem; padding:0; letter-spacing:-.04em; }
.st-key-show button, .st-key-show button * { color: inherit !important; }
.st-key-upload { max-width:850px; margin:3vh auto; }
.st-key-upload [data-testid="stFileUploaderDropzone"] { min-height:140px; border:1px dashed #7793ad; }
@media(max-width:640px) { .stMain h1 {font-size:1.27rem} .st-key-upload {margin:0} }
</style>"""
# Streamlit has no command for changing the theme, so this presses the buttons in its own menu.
# shortcut: relies on the menu of the Streamlit version in requirements.txt, check it when upgrading.
SWITCH_THEME = """<script>
(() => {
  const find = (id) => document.querySelector(`[data-testid="${id}"]`);
  const menu = find("stMainMenuButton") || document.querySelector('[data-testid="stMainMenu"] button');
  if (!menu) return;
  menu.click();
  let tries = 0;
  const wait = setInterval(() => {
    const choice = find("stMainMenuItem-theme-THEME");
    if (choice) choice.click();
    if (choice || ++tries > 40) {
      clearInterval(wait);
      setTimeout(() => find("stMainMenuPopover") && menu.click(), 50);
    }
  }, 25);
})();
</script>"""


# ---------- Display helpers and session state ----------
def plain(text):
    """Shows text from a document exactly as written, not as formatting, links or pictures."""
    return re.sub(r"([\\`*_\[\]<>$!#~:|])", r"\\\1", text)


# Use singular or plural labels for file and issue counts.
def count(number, word):
    return f"{number} {word}{'' if number == 1 else 's'}"


# Discard stale reports and selections whenever the upload list changes.
def forget_results():
    for key in ("reports", "open", "show", "document"):
        st.session_state.pop(key, None)


# Reset the file picker as well as the results when the user clicks Clear.
def clear():
    forget_results()
    st.session_state.round = st.session_state.get("round", 0) + 1  # a new key empties the file picker


# Remember the requested theme while Streamlit updates the browser.
def flip_theme():
    st.session_state.dark = not st.session_state.dark
    st.session_state.reported_dark = st.context.theme.type == "dark"  # still the theme from before this click


# ---------- Page header and batch summary ----------
def show_header():
    # Streamlit only learns about a new theme on the next run, so the button keeps track of it as well.
    reported = st.context.theme.type == "dark"
    if reported != st.session_state.get("reported_dark"):
        st.session_state.reported_dark = st.session_state.dark = reported
    dark = st.session_state.dark
    with st.container(horizontal=True, vertical_alignment="center"):
        st.title("Document Parser Agent", width="stretch")
        switch = st.button("Light mode" if dark else "Dark mode", key="theme",
                           icon=":material/light_mode:" if dark else ":material/dark_mode:", on_click=flip_theme)
    if switch:
        st.html(SWITCH_THEME.replace("THEME", "Dark" if dark else "Light"), unsafe_allow_javascript=True)


# Count the outcome of each file once, regardless of how many issues it contains.
def show_summary(reports):
    results = Counter(report["result"] for report in reports)
    line = f"**{count(len(reports), 'document')} checked** "
    for result, (icon, colour) in LOOKS.items():
        if results[result]:
            line += f" :{colour}-badge[{icon} {results[result]} {WORDS[result]}]"
    st.markdown(line)


# Filter the batch by outcome and return the file selected for review.
def show_files(reports):
    kinds = [kind for kind in LOOKS if any(report["result"] == kind for report in reports)]
    with st.container(horizontal=True, vertical_alignment="center"):
        chosen = st.segmented_control("Filter by result", ["All", *kinds], default="All", required=True,
                                      key="show", label_visibility="collapsed") if len(kinds) > 1 else "All"
        shown = [n for n, report in enumerate(reports) if chosen in ("All", report["result"])]
        # Keep the current file open only while it matches the selected filter.
        opened = st.session_state.open
        if st.session_state.get("document") not in shown:
            st.session_state.document = opened if opened in shown else shown[0]

        # Show issue and review counts in the document picker.
        def label(n):
            report = reports[n]
            notes = [report["file_name"], report["result"]]
            if report["issues"]:
                notes.append(count(len(report["issues"]), "issue"))
            if report["needs_review"]:
                notes.append(f"{len(report['needs_review'])} to review")
            return "   ·   ".join(notes)

        st.session_state.open = st.selectbox("Document", shown, format_func=label, key="document",
                                             label_visibility="collapsed", width="stretch")
        st.button("Clear", on_click=clear, icon=":material/delete:")
    return reports[st.session_state.open]


# ---------- Simplified review for files the browser viewer cannot open ----------
def show_issues(report):
    icon, colour = LOOKS[report["result"]]
    with st.container(horizontal=True, vertical_alignment="center"):
        st.badge(report["result"], icon=icon, color=colour)
        st.write(f"File type: {report['file_type']}")
    # Number confirmed and uncertain findings in the same order as the preview marks.
    number = 0
    for heading, key, colour in (("Issues found", "issues", "red"), ("Needs review", "needs_review", "orange")):
        if report[key]:
            st.write(f"**{heading}**")
        for issue in report[key]:
            number += 1
            with st.container(border=True, gap="xsmall"):
                st.write(f":{colour}-badge[{number}] **{plain(issue.problem)}**")
                st.write(plain(issue.why))
                st.caption(f":material/location_on: {plain(issue.where)}")
    if report["result"] == "Pass":
        st.success("No issues found.", icon=":material/check_circle:")


# Cache preview parts across reruns and list findings without a visible location.
def show_document(report):
    st.subheader(plain(report["file_name"]), anchor=False)
    if "preview" not in report:
        with checks.file_lock:
            report["preview"] = build_preview(report)
    parts, unplaced = report["preview"]
    if not parts:
        st.info("This file is blank, damaged or not supported, so there is nothing to show.")
        return
    notes = []
    if report["issues"] or report["needs_review"]:
        notes.append("Red marks an issue and orange marks something to review. The numbers match the list of issues.")
    if unplaced:
        notes.append(f"Not marked, because there is no exact place to show: {', '.join(f'no. {n}' for n in unplaced)}.")
    if report["file_type"] == "DOCX":
        notes.append("Word files are shown as simple text, without their full layout.")
    if notes:
        st.caption(" ".join(notes))
    with st.container(height=800):
        for part in parts:
            if isinstance(part, str):
                st.html(part)
            else:
                st.image(part, width="stretch")


# ---------- Interactive document review ----------
def review(report):
    for reason in report["incomplete"]:
        st.warning(plain(reason))
    doc = report["document"]
    available = (VIEWER / "dist/review.js").is_file()
    fallback = not available or not doc.readable
    # Prepare the original file and its targets once, then hand them to the browser component.
    if not fallback:
        viewer = declare_component("document_review", path=VIEWER)
        if "viewer" not in report:
            with checks.file_lock:
                report["viewer"] = viewer_data(report)
        # Keep the viewer state separate for each upload batch and file.
        key = f"review-{st.session_state.round}-{st.session_state.open}"
        fallback = viewer(**report["viewer"], result=report["result"], key=key) == "fallback"
        if fallback:
            st.info("This file couldn't open in the viewer. Showing a simplified preview.")
    # Keep findings visible if the component is missing or cannot render this document.
    if fallback:
        if not available and doc.readable:
            st.info("Showing the simplified preview. See the viewer setup in README.md to enable the full layout.")
        results, document = st.columns([1, 2], gap="medium")
        with results:
            show_issues(report)
        with document:
            show_document(report)
    # Show OCR highlights for pictures inside Office files when requested.
    elif doc.kind in ("XLSX", "DOCX") and doc.images:
        with st.expander("Embedded images", on_change="rerun") as images:
            if images.open:
                with checks.file_lock:
                    parts, _ = build_preview(report)
                for part in parts:
                    if isinstance(part, bytes):
                        st.image(part, width="stretch")
    # Let the user inspect the agent's steps without rerunning the checks.
    if report["steps"]:
        with st.expander("What the agent did"):
            for step in report["steps"]:
                st.write("- " + plain(step))


# ---------- Streamlit startup and upload form ----------
st.set_page_config(page_title="Document Parser Agent", page_icon="📄", layout="wide")
st.html(STYLE)
show_header()
reports = st.session_state.get("reports")
# Collapse the file picker after checking so the review has room on screen.
with st.expander("Change documents") if reports else st.container(key="upload"):
    st.caption("Use made-up samples only. Checks can send document text and images to OpenAI or NVIDIA.")
    batch = st.session_state.get("round", 0)
    uploads = st.file_uploader("Documents (PDF, PNG, JPG, DOCX, XLSX, CSV)", accept_multiple_files=True,
                               key=f"files{batch}", on_change=forget_results)
    samples = st.multiselect("Try sample documents (v2)", sorted(SAMPLES),
                             placeholder="Choose one or more samples, or search by file type",
                             key=f"samples{batch}", on_change=forget_results)
    empty = not uploads and not samples
    with st.container(horizontal=True):
        check = st.button("Check documents", type="primary", disabled=empty, icon=":material/fact_check:")
        if not reports:
            st.button("Clear", on_click=clear, disabled=empty, icon=":material/delete:")
    if not reports:
        with st.expander("What gets checked"):
            st.markdown(CHECKED)

# ---------- Batch processing ----------
if check:
    forget_results()
    files = [(file.name, file.getvalue()) for file in uploads]
    files.extend((name, SAMPLES[name].read_bytes()) for name in samples)
    reports, progress = [], st.progress(0.0, f"Checking {count(len(files), 'document')}...")
    # Check up to three files at a time and collect results in upload order.
    with ThreadPoolExecutor(3) as pool:
        for report in pool.map(lambda file: check_document(*file), files):
            reports.append(report)
            progress.progress(len(reports) / len(files), f"Checked {len(reports)} of {count(len(files), 'document')}")
    progress.empty()
    # Save the batch and open the first file with a confirmed issue.
    st.session_state.reports = reports
    st.session_state.round = st.session_state.get("round", 0)
    st.session_state.open = next((n for n, r in enumerate(reports) if r["issues"]), 0)
    st.rerun()

# Reuse saved reports when the user switches files, filters or themes.
if reports:
    show_summary(reports)
    review(show_files(reports))
