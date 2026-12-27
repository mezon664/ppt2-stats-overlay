"""Out-of-memory errors leave a line on what was using the PC's memory."""
import logging
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import memory_report  # noqa: E402
import live_pipeline  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh():
    memory_report._last_t = None
    yield
    memory_report._last_t = None


def _cv2_oom():
    import cv2
    return cv2.error("OpenCV(5.0.0) alloc.cpp:73: error: (-4:Insufficient memory) "
                     "Failed to allocate 2810304 bytes in function 'cv::OutOfMemoryError'")


def test_knows_memory_errors():
    assert memory_report.is_memory_error(MemoryError())
    assert memory_report.is_memory_error(np._core._exceptions._ArrayMemoryError((693, 1232, 3), np.dtype("uint8")))
    assert memory_report.is_memory_error(_cv2_oom())
    assert not memory_report.is_memory_error(ValueError("bad"))


def test_report_names_the_big_users():
    line = memory_report.report()
    assert "RAM" in line and "this app" in line and "most:" in line
    if sys.platform == "win32":
        assert "commit" in line
    assert line.split("most: ")[1].count(" MB") == memory_report.TOP_N


def test_logged_once_a_minute(caplog):
    caplog.set_level(logging.WARNING, logger="memory_report")
    assert memory_report.log_if_memory_error(_cv2_oom(), now=100.0)
    assert not memory_report.log_if_memory_error(_cv2_oom(), now=130.0)
    assert memory_report.log_if_memory_error(_cv2_oom(), now=161.0)
    assert not memory_report.log_if_memory_error(ValueError("x"), now=500.0)
    assert len([r for r in caplog.records if "out of memory" in r.message]) == 2


def test_report_failing_never_raises(monkeypatch, caplog):
    monkeypatch.setattr(memory_report, "report", lambda: 1 / 0)
    assert memory_report.log_if_memory_error(MemoryError(), now=1.0)
    assert "could not read" in caplog.text


def test_a_guarded_step_reports_it(caplog):
    caplog.set_level(logging.WARNING)

    def boom():
        raise _cv2_oom()

    assert live_pipeline._guard("[right] reading", boom, default="x") == "x"
    assert "out of memory — RAM" in caplog.text


def test_the_server_loop_reports_it():
    src = (Path(__file__).resolve().parents[1] / "scripts" / "data_server.py").read_text(encoding="utf-8")
    assert "log_if_memory_error(e)" in src
