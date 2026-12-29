import re
from concurrent.futures import ThreadPoolExecutor

import streamlit as st

from agent import check_document

ICONS = {"Pass": "✅", "Fail": "❌", "Incomplete": "⚠️"}


def plain(text):
    """Shows text from a document exactly as written, not as formatting, links or pictures."""
    return re.sub(r"([\\`*_\[\]<>$!#~:|])", r"\\\1", text)


st.set_page_config(page_title="Document Parser Agent", page_icon="📄")
st.title("Document Parser Agent")
st.write("Upload documents to check them for problems. Their text is sent to OpenAI or NVIDIA, so use made-up samples only.")

files = st.file_uploader("Documents (PDF, PNG, JPG, DOCX, XLSX, CSV)", accept_multiple_files=True,
                         on_change=lambda: st.session_state.pop("reports", None))
if st.button("Check documents", type="primary", disabled=not files):
    with st.spinner(f"Checking {len(files)} document(s)..."), ThreadPoolExecutor(3) as pool:
        st.session_state.reports = list(pool.map(lambda file: check_document(file.name, file.getvalue()), files))

for report in st.session_state.get("reports", []):
    with st.container(border=True):
        st.subheader(f"{ICONS[report['result']]} {report['result']}: {plain(report['file_name'])}")
        st.write(f"File type: {report['file_type']}")
        for reason in report["incomplete"]:
            st.warning(reason)
        for heading, key in (("Issues found", "issues"), ("Needs review", "needs_review")):
            if report[key]:
                st.write(f"**{heading}**")
                st.table([{"What is wrong": plain(i.problem), "Where": plain(i.where)} for i in report[key]])
        if report["result"] == "Pass":
            st.write("No issues found.")
        if report["steps"]:
            with st.expander("What the agent did"):
                for step in report["steps"]:
                    st.write("- " + plain(step))
