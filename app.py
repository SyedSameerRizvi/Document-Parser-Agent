import re
from concurrent.futures import ThreadPoolExecutor

import streamlit as st

import checks
from agent import check_document
from preview import build_preview

ICONS = {"Pass": "✅", "Fail": "❌", "Incomplete": "⚠️"}


def plain(text):
    """Shows text from a document exactly as written, not as formatting, links or pictures."""
    return re.sub(r"([\\`*_\[\]<>$!#~:|])", r"\\\1", text)


def forget_results():
    st.session_state.pop("reports", None)
    st.session_state.pop("open", None)


def clear():
    forget_results()
    st.session_state.round = st.session_state.get("round", 0) + 1  # a new key empties the file picker


def show_result(number, report):
    with st.container(border=True):
        st.subheader(f"{ICONS[report['result']]} {report['result']}: {plain(report['file_name'])}")
        st.write(f"File type: {report['file_type']}")
        for reason in report["incomplete"]:
            st.warning(plain(reason))
        first = 1
        for heading, key in (("Issues found", "issues"), ("Needs review", "needs_review")):
            if report[key]:
                st.write(f"**{heading}**")
                st.table([{"No.": str(n), "What is wrong": plain(i.problem), "Why": plain(i.why),
                           "Where": plain(i.where)}
                          for n, i in enumerate(report[key], first)], hide_index=True)
                first += len(report[key])
        if report["result"] == "Pass":
            st.write("No issues found.")
        is_open = st.session_state.open == number
        if st.button("Document is open" if is_open else "Show document", key=f"open{number}", disabled=is_open):
            st.session_state.open = number
            st.rerun()
        if report["steps"]:
            with st.expander("What the agent did"):
                for step in report["steps"]:
                    st.write("- " + plain(step))


def show_document(report):
    st.subheader(plain(report["file_name"]))
    if "preview" not in report:
        with checks.file_lock:
            report["preview"] = build_preview(report)
    parts, unplaced = report["preview"]
    if parts and (report["issues"] or report["needs_review"]):
        st.caption("Red marks an issue and orange marks something to review. The numbers match the list of issues.")
    if parts and unplaced:
        st.info(f"Not marked, because there is no exact place to show: {', '.join(f'#{n}' for n in unplaced)}")
    if not parts:
        st.info("This file is blank, damaged or not supported, so there is nothing to show.")
        return
    if report["file_type"] == "DOCX":
        st.caption("Word files are shown as simple text, without their full layout.")
    with st.container(height=800):
        for part in parts:
            if isinstance(part, str):
                st.html(part)
            else:
                st.image(part, width="stretch")


st.set_page_config(page_title="Document Parser Agent", page_icon="📄", layout="wide")
st.title("Document Parser Agent")
st.write("Upload documents to check them for problems. Their text is sent to OpenAI or NVIDIA, so use made-up samples only.")

files = st.file_uploader("Documents (PDF, PNG, JPG, DOCX, XLSX, CSV)", accept_multiple_files=True,
                         key=f"files{st.session_state.get('round', 0)}", on_change=forget_results)
with st.container(horizontal=True):
    check = st.button("Check documents", type="primary", disabled=not files)
    st.button("Clear", on_click=clear, disabled=not files)
if check:
    with st.spinner(f"Checking {len(files)} document(s)..."), ThreadPoolExecutor(3) as pool:
        st.session_state.reports = list(pool.map(lambda file: check_document(file.name, file.getvalue()), files))
    # Open the first document that has something to show.
    st.session_state.open = next((n for n, r in enumerate(st.session_state.reports) if r["issues"]), 0)

if reports := st.session_state.get("reports"):
    results, document = st.columns(2)
    with results.container(height=950, border=False):  # its own scroll area, so the document stays in view
        for number, report in enumerate(reports):
            show_result(number, report)
    with document:
        show_document(reports[st.session_state.open])
