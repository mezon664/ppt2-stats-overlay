import threading
import unittest
from pathlib import Path
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import data_server


class LiveCaptureRecoveryTests(unittest.TestCase):
    def test_capture_exception_marks_failure_and_retries_without_killing_server_loop(self):
        stopped = threading.Event()
        created = []

        class Capture:
            def __init__(self, fails):
                self.fails = fails
                self.closed = False

            def grab(self):
                if self.fails:
                    raise RuntimeError("temporary capture failure")
                return object(), True, None, type("Profile", (), {
                    "client_w": 1232, "client_h": 692, "scale_x": 1.0})()

            def close(self):
                self.closed = True

        def factory():
            capture = Capture(fails=not created)
            created.append(capture)
            return capture

        pipeline = Mock()
        pipeline.process_frame.side_effect = lambda *_: stopped.set()
        original_pipeline, original_status = data_server.PIPELINE, data_server.CAPTURE_STATUS
        try:
            data_server.PIPELINE = pipeline
            data_server.CAPTURE_STATUS = {"ok": True, "message": "previous state"}
            with patch.object(data_server.log, "exception"):
                data_server.capture_loop_live(fps_target=1000, stop_event=stopped,
                                             capture_factory=factory)
            self.assertEqual(len(created), 2)
            self.assertTrue(created[0].closed)
            self.assertEqual(data_server.CAPTURE_STATUS["ok"], True)
            self.assertEqual(data_server.CAPTURE_STATUS["message"], "capturing")
            pipeline.process_frame.assert_called_once()
        finally:
            data_server.PIPELINE, data_server.CAPTURE_STATUS = original_pipeline, original_status


if __name__ == "__main__":
    unittest.main()


def test_a_big_game_window_is_shrunk_to_the_reference_width():
    """User report (a 2155-wide window): too few frames a second got read,
    T-SPINs were missed. Bigger frames are read at the reference size."""
    import numpy as np
    from live_capture import shrink_for_recognition
    from capture_profile import REFERENCE_W
    frame, profile = shrink_for_recognition(np.zeros((1211, 2155, 3), np.uint8))
    assert frame.shape[1] == REFERENCE_W and profile.ok and abs(profile.scale_x - 1.0) < 0.01
    small, p2 = shrink_for_recognition(np.zeros((692, 1232, 3), np.uint8))
    assert small.shape[:2] == (692, 1232) and p2.ok


def test_a_recognition_error_says_where_and_keeps_the_capture_open():
    """A user's stream showed only "認識処理でエラーが発生しました: error" and the
    numbers stopped; no log could be had. The message now says where, and the
    capture (a camera takes a while to open again) stays open."""
    import cv2
    stopped = threading.Event()
    created, calls = [], []

    class Capture:
        closed = False

        def grab(self):
            return object(), True, None, type("Profile", (), {"client_w": 1232, "client_h": 692, "scale_x": 1.0})()

        def close(self):
            self.closed = True

    def factory():
        created.append(Capture())
        return created[-1]

    def process(*_):
        calls.append(1)
        if len(calls) == 1:
            raise cv2.error("OpenCV(4.x) error: (-215:Assertion failed)")
        calls.append(created[0].closed)
        stopped.set()
    seen = []
    pipeline = Mock()
    pipeline.process_frame.side_effect = lambda *a: (seen.append(dict(data_server.CAPTURE_STATUS)), process(*a))
    original_pipeline, original_status = data_server.PIPELINE, data_server.CAPTURE_STATUS
    try:
        data_server.PIPELINE = pipeline
        with patch.object(data_server.log, "exception"):
            data_server.capture_loop_live(fps_target=1000, stop_event=stopped, capture_factory=factory)
        assert len(created) == 1 and calls[-1] is False            # (not closed and opened again)
        msg = seen[1]["message"]
        assert msg.startswith("認識処理でエラーが発生しました: error (") and "test_live_capture_recovery.py:" in msg
    finally:
        data_server.PIPELINE, data_server.CAPTURE_STATUS = original_pipeline, original_status


def test_a_black_frame_just_after_an_error_is_left_out():
    """A user's stream (PC short of memory): after an error the capture's first
    picture was black, and mid-match the numbers went to 0 ("0:00 スタート待ち")."""
    import numpy as np
    black, game = np.zeros((692, 1232, 3), np.uint8), np.full((692, 1232, 3), 90, np.uint8)
    assert data_server.unsettled_black(black, 102.0, opened_t=0.0, last_error_t=100.0)
    assert data_server.unsettled_black(black, 3.0, opened_t=0.0, last_error_t=-1e9)
    assert not data_server.unsettled_black(game, 102.0, opened_t=0.0, last_error_t=100.0)
    assert not data_server.unsettled_black(black, 200.0, opened_t=0.0, last_error_t=100.0)   # (a real black: counted)
