import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import streamlit as st

import checks
from agent import check_document
from preview import build_preview

LOOKS = {"Pass": (":material/check_circle:", "green"), "Fail": (":material/cancel:", "red"),
         "Incomplete": (":material/warning:", "orange")}
WORDS = {"Pass": "passed", "Fail": "failed", "Incomplete": "incomplete"}
CHECKED = """
| File | What is checked |
|---|---|
| Every file | Opens, isn't blank, matches its extension. Has a title, a date and an author. Hasn't expired. Names, dates and reference numbers agree |
| PDF | Follows the company template: sections, order, logo, header and footer |
| PNG, JPG | Has a date stamp |
| DOCX | No comments, tracked changes or placeholders left in |
| XLSX, CSV | No empty required cells, duplicate rows or wrong totals |
"""
STYLE = """<style>
.st-key-files button, .st-key-files button > div { justify-content: flex-start; text-align: left; }
.st-key-show button, .st-key-show button * { color: inherit !important; }
.stMainBlockContainer { padding-top: 3.5rem; }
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


def plain(text):
    """Shows text from a document exactly as written, not as formatting, links or pictures."""
    return re.sub(r"([\\`*_\[\]<>$!#~:|])", r"\\\1", text)


def count(number, word):
    return f"{number} {word}{'' if number == 1 else 's'}"


def forget_results():
    for key in ("reports", "open", "show"):
        st.session_state.pop(key, None)


def clear():
    forget_results()
    st.session_state.round = st.session_state.get("round", 0) + 1  # a new key empties the file picker


def open_document(number):
    st.session_state.open = number


def flip_theme():
    st.session_state.dark = not st.session_state.dark
    st.session_state.reported_dark = st.context.theme.type == "dark"  # still the theme from before this click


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
    st.write("Upload documents to check them for problems. Their text is sent to OpenAI or NVIDIA, so use made-up samples only.")
    if switch:
        st.html(SWITCH_THEME.replace("THEME", "Dark" if dark else "Light"), unsafe_allow_javascript=True)


def show_summary(reports):
    results = Counter(report["result"] for report in reports)
    line = f"**{count(len(reports), 'document')} checked** "
    for result, (icon, colour) in LOOKS.items():
        if results[result]:
            line += f" :{colour}-badge[{icon} {results[result]} {WORDS[result]}]"
    st.write(f"{line} {count(sum(len(report['issues']) for report in reports), 'issue')} found")


def show_files(reports):
    kinds = [kind for kind in LOOKS if any(report["result"] == kind for report in reports)]
    chosen = st.segmented_control("Show", ["All", *kinds], default="All", required=True, key="show",
                                  label_visibility="collapsed") if len(kinds) > 1 else "All"
    shown = [(n, report) for n, report in enumerate(reports) if chosen in ("All", report["result"])]
    with st.container(key="files", height=270 if len(shown) > 5 else "content", border=len(shown) > 5, gap="xsmall"):
        for number, report in shown:
            found, review = len(report["issues"]), len(report["needs_review"])
            notes = [count(found, "issue")] * bool(found) + [f"{review} to review"] * bool(review)
            icon, colour = LOOKS[report["result"]]
            is_open = number == st.session_state.open
            mark = icon if is_open else f":{colour}[{icon}]"  # a coloured icon can't be seen on the open file's button
            st.button(f"{mark} {plain(report['file_name'])}" + (f" ({', '.join(notes)})" if notes else ""),
                      key=f"open{number}", width="stretch", on_click=open_document, args=(number,),
                      type="primary" if is_open else "secondary")


def show_issues(report):
    icon, colour = LOOKS[report["result"]]
    with st.container(horizontal=True, vertical_alignment="center"):
        st.badge(report["result"], icon=icon, color=colour)
        st.write(f"File type: {report['file_type']}")
    for reason in report["incomplete"]:
        st.warning(plain(reason))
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
    if report["steps"]:
        with st.expander("What the agent did"):
            for step in report["steps"]:
                st.write("- " + plain(step))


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


st.set_page_config(page_title="Document Parser Agent", page_icon="📄", layout="wide")
st.html(STYLE)
show_header()

files = st.file_uploader("Documents (PDF, PNG, JPG, DOCX, XLSX, CSV)", accept_multiple_files=True,
                         key=f"files{st.session_state.get('round', 0)}", on_change=forget_results)
with st.container(horizontal=True):
    check = st.button("Check documents", type="primary", disabled=not files, icon=":material/fact_check:")
    st.button("Clear", on_click=clear, disabled=not files, icon=":material/delete:")
if check:
    forget_results()
    reports, progress = [], st.progress(0.0, f"Checking {count(len(files), 'document')}...")
    with ThreadPoolExecutor(3) as pool:
        for report in pool.map(lambda file: check_document(file.name, file.getvalue()), files):
            reports.append(report)
            progress.progress(len(reports) / len(files), f"Checked {len(reports)} of {count(len(files), 'document')}")
    progress.empty()
    st.session_state.reports = reports
    # Open the first document that has something to show.
    st.session_state.open = next((n for n, r in enumerate(reports) if r["issues"]), 0)

if reports := st.session_state.get("reports"):
    show_summary(reports)
    results, document = st.columns([2, 3], gap="medium")
    opened = reports[st.session_state.open]
    with results:
        show_files(reports)
        show_issues(opened)
    with document:
        show_document(opened)
elif not files:
    st.markdown(CHECKED)
