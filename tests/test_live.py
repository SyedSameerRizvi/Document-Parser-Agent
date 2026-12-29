"""Runs the real agent on every sample. Needs an API key in .env: python -m pytest tests/test_live.py"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import agent

pytestmark = pytest.mark.skipif(not (os.getenv("OPENAI_API_KEY") or os.getenv("NVIDIA_API_KEY")), reason="no API key is set")

EXPECTED = {
    "good.pdf": [], "good.docx": [], "good.xlsx": [], "good.csv": [], "good.png": [], "good.jpg": [],
    "faulty.pdf": ["'Payment Terms' is missing", "wrong order", "logo", "Expired", "Conflicting"],
    "faulty.docx": ["[Insert name]", "'TBD'", "Tracked change", "Unresolved comment", "Expired", "Conflicting"],
    "faulty.xlsx": ["is empty", "duplicate", "total is", "Expired"],
    "faulty.csv": ["is empty", "duplicate", "total is", "Expired"],
    "faulty.png": ["No date stamp"], "faulty.jpg": ["Expired"],
    "blank.docx": ["blank"], "wrong_extension.pdf": ["really a PNG"],
}


@pytest.fixture(scope="module")
def reports():
    with ThreadPoolExecutor(4) as pool:  # four at a time stays under the free API limit
        jobs = {name: pool.submit(agent.check_document, name, (ROOT / "samples" / name).read_bytes())
                for name in EXPECTED}
        return {name: job.result() for name, job in jobs.items()}


@pytest.mark.parametrize("name", EXPECTED)
def test_sample(reports, name):
    report = reports[name]
    found = " / ".join(issue.problem for issue in report["issues"])
    assert report["result"] == ("Fail" if EXPECTED[name] else "Pass"), report
    assert all(text in found for text in EXPECTED[name]), found
