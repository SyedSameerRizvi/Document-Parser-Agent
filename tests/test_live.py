"""Runs the real agent on every sample. Needs an API key in .env: python -m pytest tests/test_live.py"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

# Import the project agent so it can load the configured API keys.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import agent

# Skip paid or remote model requests when neither service has credentials.
pytestmark = pytest.mark.skipif(not (os.getenv("OPENAI_API_KEY") or os.getenv("NVIDIA_API_KEY")), reason="no API key is set")

# Expected issue text for each sample. Empty lists identify the passing examples.
EXPECTED = {
    "good.pdf": [], "good.docx": [], "good.xlsx": [], "good.csv": [], "good.png": [], "good.jpg": [],
    "faulty.pdf": ["'Payment Terms' is missing", "wrong order", "logo", "Expired", "Conflicting"],
    "faulty.docx": ["[Insert name]", "'TBD'", "Tracked change", "Unresolved comment", "Expired", "Conflicting"],
    "faulty.xlsx": ["is empty", "duplicate", "total is", "Expired"],
    "faulty.csv": ["is empty", "duplicate", "total is", "Expired"],
    "faulty.png": ["No date stamp"], "faulty.jpg": ["Expired"],
    "faulty_school_agreement.pdf": ["header", "footer", "Conflicting"],
    "faulty_wrong_template.pdf": ["None of the template's sections", "header", "footer", "logo", "date is missing", "Expired"],
    "faulty_scan.pdf": ["'Payment Terms' is missing", "wrong order", "logo", "Expired", "Conflicting"],
    "faulty_proposal.docx": ["{{client_name}}", "Lorem ipsum", "to be confirmed", "Unresolved comment", "deleted",
                             "date is missing", "author or issuer is missing"],
    "faulty_minutes.docx": ["Unresolved comment", "Conflicting"],
    "faulty_certificates.xlsx": ["is empty", "Expired: '2025-02-28'", "Expired: '2024-09-30'", "duplicate", "total is"],
    "faulty_expenses.csv": ["author or issuer is missing", "is empty", "total is 107.40", "total is 163.40"],
    "faulty_badge.png": ["Expired"], "faulty_label.jpg": ["Expired"], "faulty_no_date.jpg": ["No date stamp"],
    "faulty_damaged.xlsx": ["damaged"],
    "good_parking_permit.png": [], "good_first_aid.jpg": [], "good_delivery.jpg": [],
    "faulty_extinguisher.jpg": ["Expired: '15 MAR 2025'"], "faulty_parking_permit.png": ["Expired: '31/10/2025'"],
    "faulty_first_aid.jpg": ["Expired: '08/2025'"],
    "faulty_delivery.jpg": ["No date stamp"], "faulty_poster.png": ["No date stamp"],
    "blank.docx": ["blank"], "wrong_extension.pdf": ["really a PNG"],
}


# Check each sample once per test module and reuse its live report.
@pytest.fixture(scope="module")
def reports():
    with ThreadPoolExecutor(4) as pool:  # four at a time stays under the free API limit
        jobs = {name: pool.submit(agent.check_document, name, (ROOT / "samples" / name).read_bytes())
                for name in EXPECTED}
        return {name: job.result() for name, job in jobs.items()}


# Verify the final status and every expected problem for this file.
@pytest.mark.parametrize("name", EXPECTED)
def test_sample(reports, name):
    report = reports[name]
    found = " / ".join(issue.problem for issue in report["issues"])
    assert report["result"] == ("Fail" if EXPECTED[name] else "Pass"), report
    assert all(text in found for text in EXPECTED[name]), found
