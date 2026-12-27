"""Replacing a kept file while something else may be reading it."""
import time

TRIES, WAIT_S = 10, 0.03


def replace(tmp, path):
    """tmp takes path's place. Windows refuses while anyone has the file open
    (the server reads the settings as the settings window saves them; a virus
    scanner or a sync tool, too): tried again for a moment instead of losing
    what was being saved."""
    for left in range(TRIES - 1, -1, -1):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if not left:
                raise
            time.sleep(WAIT_S)


def read_text(path):
    """path's text; a file that's there but busy is tried again for a moment."""
    for left in range(TRIES - 1, -1, -1):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if not left:
                raise
            time.sleep(WAIT_S)
