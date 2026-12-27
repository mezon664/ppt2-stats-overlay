"""The tray menu's restart, and the HUD's window made again when the captures
show it as a black sheet over the game."""
import sys
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "hud"), str(ROOT / "scripts")]

import capture_check  # noqa: E402

BLACK = np.zeros((64, 64, 3), np.uint8)
GAME = np.full((64, 64, 3), 90, np.uint8)


class Screen:
    """What a capture of the game's place shows."""

    def __init__(self, game=GAME, sheet=True, mended_by_rebuild=True):
        self.game, self.sheet, self.mended = game, sheet, mended_by_rebuild
        self.hidden, self.hides, self.rebuilds = False, 0, 0

    def grab(self):
        return BLACK if self.sheet and not self.hidden else self.game

    def hide(self):
        self.hidden = True
        self.hides += 1

    def show(self):
        self.hidden = False

    def rebuild(self):
        self.rebuilds += 1
        self.sheet = not self.mended


def _run(screen, seconds, check=None, start=0):
    check = check or capture_check.CaptureCheck(screen.grab, screen.hide, screen.show, screen.rebuild)
    return check, [r for r in (check.tick(float(start + i)) for i in range(seconds)) if r]


def test_a_black_hud_window_is_made_again():
    s = Screen()
    check, got = _run(s, 30)
    assert got == ["fixed"] and s.rebuilds == 1 and not s.hidden


def test_the_games_own_black_is_left_alone():
    s = Screen(game=BLACK)
    _, got = _run(s, 50)
    assert got == ["game"] and s.rebuilds == 0 and not s.hidden   # (looked under it once a minute at most)


def test_a_short_black_or_no_black_never_hides_the_hud():
    s = Screen()
    check, got = _run(s, int(capture_check.BLACK_S))
    s.sheet = False
    _, more = _run(s, 100, check, start=10)
    assert got == more == [] and s.hides == 0


def test_gives_up_when_a_new_window_doesnt_help():
    s = Screen(mended_by_rebuild=False)
    _, got = _run(s, 1000)
    assert got == ["failed"] * capture_check.MAX_FAILED and s.rebuilds == capture_check.MAX_FAILED


def test_the_hud_is_shown_again_even_if_the_look_fails():
    s = Screen()
    calls = []

    def grab():
        if s.hidden:
            raise OSError("capture")
        return calls.append(1) or BLACK
    check = capture_check.CaptureCheck(grab, s.hide, s.show, s.rebuild)
    with pytest.raises(OSError):
        for i in range(30):
            check.tick(float(i))
    assert not s.hidden


@pytest.mark.parametrize("wanted", [True, False])
def test_launch_starts_again_only_when_asked_and_after_the_server_stopped(monkeypatch, wanted):
    out, err = sys.stdout, sys.stderr
    import launch
    sys.stdout, sys.stderr = out, err   # (launch.py sends them to its log)
    order = []
    handle = {"atexit_callback": lambda: None}
    fake = types.ModuleType("overlay")
    fake.restart_wanted = wanted

    def hud_main():
        order.append("hud")
        raise SystemExit(0)   # (as overlay.main ends)
    fake.main = hud_main
    monkeypatch.setitem(sys.modules, "overlay", fake)
    monkeypatch.setattr(launch, "start_server", lambda: handle)
    monkeypatch.setattr(launch, "stop_server", lambda h: order.append("server stopped"))
    monkeypatch.setattr(launch.subprocess, "Popen", lambda cmd, **k: order.append(Path(cmd[-1]).name))
    with pytest.raises(SystemExit):
        launch.main()
    assert order == ["hud", "server stopped"] + (["launch.py"] if wanted else [])
