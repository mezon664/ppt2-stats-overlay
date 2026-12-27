"""The yellow line under the match time (試合終了 / 試合中断中 / スタート待ち):
off until switched on; the ⚠ lines always show."""
from pathlib import Path

from test_match_screen import hud_with

ROOT = Path(__file__).resolve().parents[1]


def texts(win):
    return [line[0] for line in win.clock._lines()]


def test_off_at_first_and_on_when_asked():
    import overlay
    assert overlay.display_settings({})["show_match_state"] is False
    paused = {"match_screen": True, "paused": True}
    assert texts(hud_with(paused, show_clock=True)) == ["0:10"]
    win = hud_with(paused, show_clock=True, show_match_state=True, language="ja")
    assert texts(win) == ["0:10", "試合中断中"]
    win.apply_display(dict(win.display, show_match_state=False), local=True)   # at once, with no new state
    assert texts(win) == ["0:10"]


def test_a_reading_problem_still_shows():
    win = hud_with({"match_screen": True, "capture": {"ok": False, "message": "x"}}, show_clock=True, language="ja")
    assert texts(win) == ["0:10", "⚠ x"]


def test_obs_has_the_same_default():
    html = (ROOT / "obs" / "overlay.html").read_text(encoding="utf-8")
    assert "show_match_state: false" in html and "c.stateText && c.showState" in html


def test_the_settings_window_saves_it():
    import settings_window
    src = Path(settings_window.__file__).read_text(encoding="utf-8")
    assert '"show_match_state": self.show_match_state.isChecked()' in src
