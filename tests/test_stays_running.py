"""The app keeps running, or gets going again by itself, where users' stopped:
the server ending, a read that hangs, a page that stops reading, files busy
or broken."""
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
for d in ("scripts", ""):
    sys.path.insert(0, str(ROOT / d))
import config_store
import data_server
import live_capture
import opener_stats
import safe_file
import server_keeper
from apm_tracker import APMWindowTracker


# --- the server started again (launch.py) ---
class Proc:
    returncode = None

    def poll(self):
        return self.returncode


def keeper(answers=lambda: True, attached=False, monkeypatch=None):
    made, stopped = [], []

    def start():
        h = None if attached and not made else {"proc": Proc(), "stopped": False}
        made.append(h)
        return h
    clock = {"t": 0.0}
    k = server_keeper.ServerKeeper(start, stopped.append, answers, note=lambda *_: None, clock=lambda: clock["t"])
    k.handle = k._start()
    k._started_t = k._asked_t = 0.0
    return k, made, stopped, clock


def test_a_server_that_ended_is_started_again(monkeypatch):
    monkeypatch.setattr(server_keeper, "WAITS_S", (0,))
    k, made, stopped, _ = keeper()
    assert not k.check() and len(made) == 1            # running: left alone
    made[0]["proc"].returncode = 1
    assert k.check() and len(made) == 2 and k.handle is made[1]
    k.end()
    assert stopped == [made[1]]
    made[1]["proc"].returncode = 0
    assert not k.check() and len(made) == 2            # closing: no new one


def test_one_that_keeps_ending_waits_longer_each_time(monkeypatch):
    k, made, _, clock = keeper()
    waits = []
    monkeypatch.setattr(k._ending, "wait", lambda s: waits.append(s) and False)
    for _ in range(7):
        k.handle["proc"].returncode = 1
        assert k.check()
    assert waits == [1, 3, 10, 30, 60, 60, 60]
    clock["t"] += server_keeper.STEADY_S               # (up for a good while: from the first again)
    k.handle["proc"].returncode = 1
    k.check()
    assert waits[-1] == 1


def test_a_start_that_fails_is_tried_again(monkeypatch):
    monkeypatch.setattr(server_keeper, "WAITS_S", (0,))
    k, made, _, _ = keeper()
    good, tries = k._start, []

    def start():
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("port in use")
        return good()
    k._start = start
    made[0]["proc"].returncode = 1
    assert not k.check()
    assert k.check() and k.handle is made[1]


def test_anothers_server_that_went_away_is_replaced(monkeypatch):
    monkeypatch.setattr(server_keeper, "WAITS_S", (0,))
    there = {"yes": True}
    k, made, _, clock = keeper(answers=lambda: there["yes"], attached=True)
    assert k.handle is None
    for _ in range(5):
        clock["t"] += server_keeper.ATTACHED_CHECK_S
        assert not k.check()
    there["yes"] = False
    done = []
    for _ in range(server_keeper.ATTACHED_MISSES):
        clock["t"] += server_keeper.ATTACHED_CHECK_S
        done.append(k.check())
    assert done == [False, False, True] and k.handle is made[1]


# --- the server itself ---
def test_the_numbers_can_be_read_while_they_are_counted():
    tr, stop, errors = APMWindowTracker(), threading.Event(), []

    def count():
        t = 0.0
        while not stop.is_set():
            t += 0.05
            tr.add_event(t, 4)
    th = threading.Thread(target=count)
    th.start()
    end = time.monotonic() + 1.5
    try:
        while time.monotonic() < end:
            try:
                tr.snapshot(1.0)
            except RuntimeError as e:
                errors.append(e)
    finally:
        stop.set()
        th.join()
    assert not errors


def test_an_error_while_sending_does_not_end_the_server(monkeypatch):
    calls = []

    async def failing():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("deque mutated during iteration")
        await asyncio.sleep(60)
    monkeypatch.setattr(data_server, "_broadcast", failing)
    monkeypatch.setattr(data_server, "BROADCAST_RETRY_S", 0.01)

    async def go():
        task = asyncio.create_task(data_server.broadcaster())
        await asyncio.sleep(0.3)
        running = not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return running, task.cancelled()
    assert asyncio.run(go()) == (True, True) and len(calls) == 3


def test_a_page_that_stops_reading_does_not_hold_up_the_others():
    import websockets

    async def go():
        async with websockets.serve(data_server.handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            # a page that never reads: its buffers fill up
            reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=1024)
            writer.write(b"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n")
            await writer.drain()
            async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=None) as ws:
                while len(data_server.CLIENTS) < 2:
                    await asyncio.sleep(0.01)
                big = "x" * 1_000_000
                for i in range(20):
                    websockets.broadcast(list(data_server.CLIENTS), big)
                    assert len(await asyncio.wait_for(ws.recv(), 3)) == len(big)
            writer.transport.abort()
    asyncio.run(go())
    src = (ROOT / "scripts" / "data_server.py").read_text(encoding="utf-8")
    assert "websockets.broadcast(list(CLIENTS), payload)" in src and "await ws.send" not in src


def test_an_error_out_of_the_capture_loop_starts_it_again_on_the_same_clock(monkeypatch):
    t0s = []

    def loop(t0=None):
        t0s.append(t0)
        if len(t0s) < 3:
            raise MemoryError()
    monkeypatch.setattr(data_server, "capture_loop_live", loop)
    monkeypatch.setattr(data_server.time, "sleep", lambda s: None)
    data_server.capture_forever()
    assert len(t0s) == 3 and len(set(t0s)) == 1


def test_a_read_that_never_comes_back_is_said_and_ends_the_server(monkeypatch):
    monkeypatch.setattr(data_server, "CAPTURE_STATUS", {"ok": True, "message": "capturing"})
    monkeypatch.setattr(data_server.logging, "shutdown", lambda: None)
    ended, looks = [], []

    def moving(_):
        looks.append(1)
        data_server.CAPTURE_BEAT["n"] += 1
    data_server.watch_capture(end=ended.append, wait=moving, rounds=200)
    assert not ended and data_server.CAPTURE_STATUS["ok"]      # going round: nothing
    data_server.watch_capture(end=ended.append, wait=lambda s: None, rounds=data_server.STUCK_SHOWN_S + 1)
    assert not ended and data_server.CAPTURE_STATUS["message"] == data_server.STUCK_REASON
    assert data_server.CAPTURE_STATUS["message_en"] != data_server.STUCK_REASON
    data_server.watch_capture(end=ended.append, wait=lambda s: None, rounds=200)
    assert ended == [data_server.STUCK_EXIT_CODE]


# --- a camera ---
def test_a_camera_survives_an_error_and_is_opened_again_after_silence(monkeypatch):
    monkeypatch.setattr(live_capture, "CAMERA_RETRY_S", 0.05)
    picture = np.random.default_rng(1).integers(40, 220, (1080, 1920, 3), dtype=np.uint8)
    devices = []

    class Device:
        def __init__(self):
            self.n, self.dead, self.released = 0, False, False
            devices.append(self)

        def isOpened(self):
            return True

        def read(self):
            time.sleep(0.005)
            self.n += 1
            if self.n == 2:
                raise MemoryError()     # (cv2.error, on a PC short of memory)
            return (False, None) if self.dead else (True, picture)

        def release(self):
            self.released = True
    cam = live_capture.CameraCapture(0, open_device=lambda i: Device())
    cam._sizes = live_capture.SizeSettler(0.0)

    def until(want, s=5):
        end = time.monotonic() + s
        while time.monotonic() < end:
            if want(cam.grab()):
                return True
            time.sleep(0.01)
        return False
    assert until(lambda r: r[1] and devices[0].n > 5)          # (past the error)
    monkeypatch.setattr(live_capture, "CAMERA_REOPEN_S", 0.3)
    devices[0].dead = True
    assert until(lambda r: len(devices) == 2 and r[1])
    assert devices[0].released
    cam.close()


# --- files ---
def test_saving_waits_for_a_file_being_read(tmp_path, monkeypatch):
    path = tmp_path / "overlay_settings.json"
    monkeypatch.setattr(config_store, "CONFIG_PATH", path)
    config_store.save_settings({"a": 1})
    f = open(path, encoding="utf-8")                           # (the server, reading it)
    threading.Timer(0.1, f.close).start()
    config_store.save_settings({"a": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 2}


@pytest.mark.parametrize("text", ["", "{\"display\": {", "[]"])
def test_settings_that_cant_be_read_dont_keep_the_app_from_starting(tmp_path, monkeypatch, text):
    path = tmp_path / "overlay_settings.json"
    monkeypatch.setattr(config_store, "CONFIG_PATH", path)
    path.write_text(text, encoding="utf-8")
    assert config_store.repair_settings(lambda *_: None)
    assert (tmp_path / "overlay_settings.broken.json").read_text(encoding="utf-8") == text
    assert config_store.load_settings()["server"]["port"]
    assert not config_store.repair_settings(lambda *_: None)   # good ones are left alone


def test_a_busy_history_is_not_written_over(tmp_path, monkeypatch):
    path = tmp_path / "h.json"
    opener_stats.save([{"t": 1, "match_start_t": 1}], path)

    def busy(_):
        raise PermissionError("in use")
    monkeypatch.setattr(safe_file, "read_text", busy)
    with pytest.raises(PermissionError):
        opener_stats.add({"t": 9000, "match_start_t": 2}, path)
    monkeypatch.undo()
    assert len(opener_stats.load(path)) == 1


# --- the start lock ---
def test_a_lock_left_by_a_start_that_never_finished_is_let_go(tmp_path):
    import os
    import launch
    path = tmp_path / "lock"

    def left(content, age):
        path.write_text(content, encoding="utf-8")
        t = time.time() - age
        os.utime(path, (t, t))
    mine = {"pid": os.getpid(), "lock_id": "x"}
    for content, age in (("", 120), ("{bro", 120),                                # empty, broken
                         (json.dumps({**mine, "created": time.time() - 9e6}), 9e6)):   # its number is another's now
        left(content, age)
        assert launch._acquire_start_lock(path, "127.0.0.1", 1, timeout=2)
    for content in ("", json.dumps({**mine, "created": time.time()})):            # a start going on: waited for
        left(content, 0)
        with pytest.raises(TimeoutError):
            launch._acquire_start_lock(path, "127.0.0.1", 1, timeout=0.3)
        assert path.exists()


# --- the overlay without its server ---
def test_the_overlay_says_the_reading_stopped_and_comes_back():
    from test_match_screen import hud_with
    import overlay
    win = hud_with({"match_screen": True}, show_clock=True, language="ja")
    state = win._last_raw_state
    win._say_silent(1.0)
    assert win.clock.status_text == ""
    win._say_silent(overlay.SILENT_S + 1)
    assert "認識が止まりました" in win.clock.status_text and win.stats["left"].dim
    win.on_state(state)                 # (the very same state again)
    assert win.clock.status_text == "" and not win.stats["left"].dim


def test_the_obs_page_retries_whatever_drawing_does():
    html = (ROOT / "obs" / "overlay.html").read_text(encoding="utf-8")
    close = html[html.index("ws.onclose"):]
    assert close.index("setTimeout(connect") < close.index("render(")


def test_a_new_window_after_windows_compositor_failed():
    from capture_check import DWM_SETTLE_S, CompositorWatch
    now_running = {"pids": {10, 11}}
    looks = []

    def find():
        looks.append(1)
        return set(now_running["pids"])
    w = CompositorWatch(find=find, alive=lambda p: p in now_running["pids"])
    assert [w.tick(t) for t in range(5)] == [False] * 5 and len(looks) == 1    # (not looked up each second)
    now_running["pids"] = {11}                 # one failed, the next not up yet
    assert not w.tick(10)
    now_running["pids"] = set()
    assert not w.tick(11) and not w.tick(12)
    now_running["pids"] = {20}
    done = [w.tick(13 + i) for i in range(int(DWM_SETTLE_S) + 4)]
    assert done.count(True) == 1


def test_the_window_made_again_keeps_the_setting_to_show_in_captures():
    from test_match_screen import hud_with
    win = hud_with({"match_screen": True}, show_clock=True)
    win._want_excluded = False
    win.show()
    try:
        win.rebuild_window()
        assert win._want_excluded is False and win.isVisible()
    finally:
        win.hide()


def test_the_copied_diagnostic_says_when_and_why_the_overlay_went_away(tmp_path):
    import diag_summary

    def line(t, screen, why, parts):
        return (f"2026-12-27 {t} server: connected, last state 0.0s ago | game window: (0, 0, 1, 1) | HUD window: "
                f"(0, 0, 1, 1) visible=True over the game=True | match_screen={screen} frozen=False capture_ok=True"
                f" | hidden because: {why} | parts shown: {parts} | kept out of screen captures: True")
    (tmp_path / "hud.log").write_text("\n".join([
        line("10:00:00", "True", "-", "stats_left, clock"),
        line("10:01:00", "False", "not the match screen", "none"),
        line("10:01:05", "False", "switched off", "none"),          # (already away: not again)
        line("10:02:00", "True", "-", "stats_left"),
        "2026-12-27 10:03:00 Traceback (most recent call last):",
        "2026-12-27 10:04:00 the HUD's window showed black in screen captures: made again, the game is seen",
    ]), encoding="utf-8")
    (tmp_path / "launch.log").write_text("2026-12-27 10:05:00 The server ended by itself (code 1); starting it\n",
                                         encoding="utf-8")
    text = diag_summary.summary(tmp_path, "x")
    assert "drawing errors 1 | window made again 1 (last 12/27 10:04:00) | server ended by itself 1 (last 12/27 10:05:00)" in text
    assert text.count("not the match screen") == 1 and "12/27 10:01:00" in text and "switched off" not in text
