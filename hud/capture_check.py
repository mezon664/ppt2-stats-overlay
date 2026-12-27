"""Notices the HUD's own window hiding the game from the recognition.

The HUD is kept out of screen captures (WDA_EXCLUDEFROMCAPTURE), so the
recognition sees the game under it. Once, after the app had run for most of a
day, Windows still said so, but captures showed a black sheet where the HUD
was: the numbers stopped, with no error anywhere. Hiding the HUD brought the
game back in the captures, and so did a new window.

So: when the game's place has been black for BLACK_S, the HUD is hidden for a
moment and the place captured again. Still black: the game itself is black
(loading, fullscreen) and nothing is done. Not black: the HUD's window is what
was black, and it's made again.
"""

BLACK_S = 6.0      # longer than the game's own black between screens
RETRY_S = 60.0     # after a look that found nothing to mend, or a mend
MAX_FAILED = 3     # new windows that didn't help before giving up


def is_black(frame):
    """Every sampled pixel (near) black (as live_capture.is_black)."""
    return int(frame[::8, ::8].max()) <= 8


class CaptureCheck:
    """tick(now) about once a second. grab() -> the game's place as captured
    (or None), hide() / show(): the HUD's window for a moment, rebuild(): a
    new window. Returns None, "game" (the game is black), "fixed" or "failed"."""

    def __init__(self, grab, hide, show, rebuild, note=lambda text: None):
        self.grab, self.hide, self.show, self.rebuild, self.note = grab, hide, show, rebuild, note
        self.black_since = None
        self.not_before = 0.0
        self.failed = 0

    def reset(self):
        self.black_since = None

    def _black(self):
        frame = self.grab()
        return None if frame is None else is_black(frame)

    def tick(self, now):
        if now < self.not_before or self.failed >= MAX_FAILED:
            return None
        black = self._black()
        if not black:
            self.black_since = None
            return None
        if self.black_since is None:
            self.black_since = now
        if now - self.black_since < BLACK_S:
            return None
        self.black_since = None
        self.not_before = now + RETRY_S
        try:
            self.hide()
            under = self._black()
        finally:
            self.show()
        if under is not False:
            return "game"
        self.rebuild()
        if self._black() is False:
            self.failed = 0
            self.note("the HUD's window showed black in screen captures: made again, the game is seen")
            return "fixed"
        self.failed += 1
        self.note(f"the HUD's window shows black in screen captures: made again, still black ({self.failed})")
        return "failed"


DWM_SETTLE_S = 2.0   # after Windows' new compositor started, before the new window


def dwm_pids():
    """Windows' compositor (dwm.exe), one for each signed-in screen."""
    import psutil
    return {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "dwm.exe"}


class CompositorWatch:
    """Windows' compositor (dwm.exe) puts every window on the screen. When it
    fails (a graphics driver's trouble) Windows starts another, and a window
    drawn over a game may not come back, or come back black in captures — with
    everything this app can ask about it still saying it shows. tick(now)
    about once a second: True once, when the window should be made again."""

    def __init__(self, find=dwm_pids, alive=None):
        if alive is None:
            import psutil
            alive = psutil.pid_exists
        self.find, self.alive = find, alive
        self.pids = None
        self.since = None      # a new one seen since then

    def tick(self, now):
        if self.pids is None:
            self.pids = self.find()
            return False
        if self.pids and not all(self.alive(p) for p in self.pids):
            self.pids = self.find()     # (looked up only then: it goes through every process)
            self.since = now
        if self.since is not None and self.pids and now - self.since >= DWM_SETTLE_S:
            self.since = None
            return True
        if self.since is not None and not self.pids:
            self.pids = self.find()
        return False
