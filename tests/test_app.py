from pathlib import Path
from unittest.mock import Mock

from streamlit.testing.v1 import AppTest

import agent

ROOT = Path(__file__).parent.parent


def test_sample_picker(monkeypatch):
    # Keep the real file readers and skip all provider calls.
    monkeypatch.setattr(agent, "make_clients", Mock(side_effect=agent.AgentError("offline")))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    assert set(app.multiselect[0].options) == {path.name for path in (ROOT / "samplesv2").iterdir() if path.is_file()}
    names = ["faulty.pdf", "good.docx", "good.jpg", "faulty.png"]
    app.multiselect[0].set_value(names).run()
    next(button for button in app.button if button.label == "Check documents").click().run()
    assert not app.exception
    reports = app.session_state["reports"]
    assert [r["file_name"] for r in reports] == names
    for report in reports:
        assert report["document"].data == (ROOT / "samplesv2" / report["file_name"]).read_bytes()

    app.file_uploader[0].upload("upload.csv", b"item,price\npen,5").run()
    assert "reports" not in app.session_state
    app.multiselect[0].set_value(["good.pdf"]).run()
    next(button for button in app.button if button.label == "Check documents").click().run()
    assert [r["file_name"] for r in app.session_state["reports"]] == ["upload.csv", "good.pdf"]

    next(button for button in app.button if button.label == "Clear").click().run()
    assert not app.file_uploader[0].value
    assert not app.multiselect[0].value
    assert "reports" not in app.session_state
