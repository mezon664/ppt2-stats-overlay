"""Keeps the recognition server running (launch.py).

The server is its own process. If it ended by itself (a user's PC short of
memory), nothing started it again: the overlay stayed with the numbers
stopped, and starting the app once more didn't help either — the new copy
found the first one's window still there and closed itself, with the server
it had just started. Here a server that ended is started again, and the
overlay connects to it by itself.
"""
import threading
import time

CHECK_S = 1.0             # how often it's looked at
WAITS_S = (1, 3, 10, 30, 60)   # before each new start in a row; the last one repeats
STEADY_S = 300.0          # up this long: the next end counts as the first again
ATTACHED_CHECK_S = 5.0    # a server someone else started: asked this often
ATTACHED_MISSES = 3       # no answer this many times in a row: it's gone


class ServerKeeper:
    """start() -> a handle ({"proc", "stopped", ...}) or None when a server
    was already there; stop(handle); answers() -> whether a server is there."""

    def __init__(self, start, stop, answers, note=print, clock=time.monotonic):
        self._start, self._stop, self._answers = start, stop, answers
        self._note, self._clock = note, clock
        self._lock = threading.Lock()      # (held while starting or stopping)
        self._ending = threading.Event()
        self._thread = None
        self.handle = None
        self.restarts = 0
        self._failed_in_a_row = 0
        self._started_t = None
        self._asked_t = None
        self._misses = 0

    def begin(self):
        """The first start: its error goes to the caller (shown on screen)."""
        self.handle = self._start()
        self._started_t = self._asked_t = self._clock()
        self._thread = threading.Thread(target=self._run, name="pptetrics-server-keeper", daemon=True)
        self._thread.start()
        return self.handle

    def _run(self):
        while not self._ending.wait(CHECK_S):
            try:
                self.check()
            except Exception as e:
                self._note(f"Server check failed: {type(e).__name__}: {e}")

    def _gone(self):
        if self.handle is not None:
            return self.handle["proc"].poll() is not None and not self.handle["stopped"]
        now = self._clock()
        if self._asked_t is not None and now - self._asked_t < ATTACHED_CHECK_S:
            return False
        self._asked_t = now
        self._misses = 0 if self._answers() else self._misses + 1
        return self._misses >= ATTACHED_MISSES

    def check(self):
        """Starts the server again if it's gone. True when it was started."""
        if not self._gone():
            return False
        now = self._clock()
        if self._started_t is not None and now - self._started_t >= STEADY_S:
            self._failed_in_a_row = 0
        wait = WAITS_S[min(self._failed_in_a_row, len(WAITS_S) - 1)]
        code = self.handle["proc"].returncode if self.handle is not None else None
        self._note(f"{time.strftime('%Y-%m-%d %H:%M:%S')} The server ended by itself (code {code}); "
                   f"starting it again in {wait} s")
        if self._ending.wait(wait):
            return False
        with self._lock:
            if self._ending.is_set():
                return False
            self._failed_in_a_row += 1
            self._started_t = self._asked_t = self._clock()
            self._misses = 0
            try:
                self.handle = self._start()
            except Exception as e:      # (tried again at the next check, after a longer wait)
                self._note(f"Starting the server again failed: {type(e).__name__}: {e}")
                return False
            self.restarts += 1
            return True

    def end(self):
        """The app is closing: no more starts, and the server it started stops."""
        self._ending.set()
        with self._lock:
            if self.handle is not None:
                self._stop(self.handle)
