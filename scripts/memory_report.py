"""What was using the PC's memory when a step ran out of it.

A user's log showed only OpenCV "Insufficient memory" errors for 1-3 MB
images: the whole PC had run out, but nothing said which program had it.
When an error is a memory error, the log gets one extra line: the PC's
memory and commit (RAM + page file, what Windows actually runs out of),
this app's own use, and the programs using the most.
"""
import ctypes
import logging
import os
import sys
import time

log = logging.getLogger(__name__)

TOP_N = 5
EVERY_S = 60.0   # at most one report a minute: a bad spell fails every frame
_last_t = None


def is_memory_error(exc):
    if isinstance(exc, MemoryError):   # numpy's _ArrayMemoryError is one
        return True
    text = str(exc)
    return "Insufficient memory" in text or "OutOfMemoryError" in text


def _commit():
    """(used MB, limit MB) of the commit charge, or None off Windows."""
    if sys.platform != "win32":
        return None

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(st)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        return None
    limit = st.ullTotalPageFile
    return (limit - st.ullAvailPageFile) // 2**20, limit // 2**20


def _private_mb(proc):
    mi = proc.memory_info()
    return getattr(mi, "private", mi.rss) // 2**20


def report():
    """One line on the PC's memory; programs are summed by name (a browser
    is many processes)."""
    import psutil
    vm = psutil.virtual_memory()
    parts = [f"RAM {vm.percent:.0f}% used ({vm.available // 2**20} MB free of {vm.total // 2**20} MB)"]
    commit = _commit()
    if commit:
        parts.append(f"commit {commit[0]}/{commit[1]} MB")
    try:
        parts.append(f"this app {_private_mb(psutil.Process(os.getpid()))} MB")
    except psutil.Error:
        pass
    by_name = {}
    for p in psutil.process_iter(["name"]):
        try:
            by_name[p.info["name"] or "?"] = by_name.get(p.info["name"] or "?", 0) + _private_mb(p)
        except (psutil.Error, OSError):
            continue
    top = sorted(by_name.items(), key=lambda kv: -kv[1])[:TOP_N]
    parts.append("most: " + ", ".join(f"{name} {mb} MB" for name, mb in top))
    return "; ".join(parts)


def log_if_memory_error(exc, now=None):
    """Log report() when exc is a memory error, at most once every EVERY_S.
    Never raises: it runs inside error handlers."""
    global _last_t
    if not is_memory_error(exc):
        return False
    now = time.monotonic() if now is None else now
    if _last_t is not None and now - _last_t < EVERY_S:
        return False
    _last_t = now
    try:
        log.warning("out of memory — %s", report())
    except Exception:
        log.exception("could not read the PC's memory")
    return True
