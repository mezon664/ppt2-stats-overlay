"""One-click start: runs the recognition server in the background and the
HUD (with its tray icon and settings window) in front. Quitting the HUD from
the tray also stops the server it started.

Double-click start.bat (no console window), or: python launch.py
Server output goes to logs/server.log.
"""

import os
# numpy's maths library keeps a work area for each thread it might use, one a
# CPU core, and claims it as soon as numpy loads: 750 MB on a 28-core PC, in
# each of the HUD and the server, for maths this app doesn't do (no matrix
# products). A user's streaming PC ran out of memory ("認識処理でエラーが
# 発生しました: error", OpenCV's "Insufficient memory"). One thread: 25 MB.
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")
import atexit
import json
import os
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# pythonw.exeでも起動時のエラーを記録する
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)

_launch_log = open(
    LOG_DIR / "launch.log",
    "a",
    encoding="utf-8",
    buffering=1
)

sys.stdout = _launch_log
sys.stderr = _launch_log

print("\n========== PPTetrics launch ==========")
print("Python:", sys.executable)
print("Arguments:", sys.argv)


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hud"))


from startup_error import show_startup_error  # noqa: E402  (stdlib only: works on any Python)


try:
    from config_store import load_settings, repair_settings  # noqa: E402
    import psutil  # noqa: E402
    from server_control import identify, identify_legacy, request_shutdown, server_pid_is_ours  # noqa: E402
    from server_keeper import ServerKeeper  # noqa: E402
except Exception as e:      # (the PC's own Python without the app's libraries, mostly)
    show_startup_error(e)
    raise SystemExit(1)


def server_already_running(host, port):
    """Return the identity of a compatible PPTetrics server, if one answers."""
    try:
        return identify(host, port + 1, timeout=0.5)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    try:
        return identify_legacy(host, port, timeout=0.5)
    except Exception:
        return None


LOCK_STALE_S = 60.0   # (a start takes at most 15 s)


def _acquire_start_lock(path, host, control_port, timeout=15):
    """Serialize launcher startup; never remove a lock owned by a live process."""
    deadline = time.monotonic() + timeout
    lock_id = uuid.uuid4().hex
    payload = {"pid": os.getpid(), "lock_id": lock_id, "created": time.time()}
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f)
                f.flush()
                os.fsync(f.fileno())
            return lock_id
        except FileExistsError:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, ValueError):
                text = None
            try:
                existing = json.loads(text)
                existing = existing if isinstance(existing, dict) else {}
            except (TypeError, ValueError):
                existing = {}   # (being written just now, or broken: only its age tells)
            if _stale_lock(path, existing):
                try:
                    if text is None or path.read_text(encoding="utf-8") == text:   # (still the same one)
                        path.unlink()
                        continue
                except (OSError, ValueError):
                    pass
            server = server_already_running(host, control_port - 1)
            if server:
                return None
            if time.monotonic() >= deadline:
                raise TimeoutError("another PPTetrics launch is still starting (or its lock is ambiguous)")
            time.sleep(0.1)


def _stale_lock(path, existing):
    """The lock was left by a start that never finished (the PC went off or
    the app was killed just then): its process is gone, its number now
    belongs to something started later, or the file is empty or broken and
    old. Left as it was, the app wouldn't start again until it was deleted."""
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    try:
        owner, created = int(existing["pid"]), float(existing.get("created") or 0)
    except (KeyError, TypeError, ValueError):
        return age > LOCK_STALE_S
    try:
        return psutil.Process(owner).create_time() > created + 1.0
    except psutil.NoSuchProcess:
        return True
    except psutil.Error:
        return age > LOCK_STALE_S


def _release_start_lock(path, lock_id):
    if not lock_id:
        return
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
        if current.get("lock_id") == lock_id:
            path.unlink()
    except (OSError, ValueError, json.JSONDecodeError):
        print("Could not safely release startup lock")


def _owned_child(handle):
    """Verify the Popen child is still the exact process this launch created."""
    proc = handle["proc"]
    if proc.poll() is not None:
        return False, "child already exited"
    try:
        child = psutil.Process(proc.pid)
        exe = os.path.normcase(os.path.realpath(child.exe()))
        expected_exe = os.path.normcase(os.path.realpath(sys.executable))
        cmdline = [os.path.normcase(os.path.realpath(x)) if os.path.isabs(x) else x
                   for x in child.cmdline()]
        expected_script = os.path.normcase(os.path.realpath(ROOT / "scripts" / "data_server.py"))
        if abs(child.create_time() - handle["create_time"]) > 1.0:
            return False, "process start time changed"
        if exe != expected_exe or expected_script not in cmdline:
            return False, "executable or server script does not match"
        if "--instance-id" not in cmdline or handle["instance_id"] not in cmdline:
            return False, "launch ID is missing from child command line"
        return True, "verified"
    except (psutil.Error, OSError, ValueError) as e:
        return False, f"process ownership could not be verified: {e}"


def _port_user(port):
    """The program listening on port ("name.exe", "?" if it can't be told), or None."""
    try:
        pid = next((c.pid for c in psutil.net_connections(kind="tcp")
                    if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port), None)
        if pid is None:
            return None
    except (psutil.Error, OSError):
        return None
    try:
        return psutil.Process(pid).name()
    except psutil.Error:
        return "?"


def _busy_ports(port):
    """What to say when another program has the server's ports, or None."""
    for p in (port, port + 1):
        name = _port_user(p)
        if name:
            return (f"ポート {p} を別のプログラム（{name}）が使っているため、開始できませんでした。"
                    f"そのプログラムを終了するか、PC を再起動してから、もう一度お試しください。\n"
                    f"Port {p} is in use by another program ({name}). Close it or restart the PC, then try again.")
    return None


def start_server():
    settings = load_settings()
    host, port = settings["server"]["host"], settings["server"]["port"]
    if not isinstance(port, int) or not 1 <= port < 65535:
        raise ValueError(f"server port must be between 1 and 65534 for the control channel: {port!r}")
    control_host, control_port = "127.0.0.1", port + 1
    existing = server_already_running(host, port)
    if not existing and _port_user(port):
        # someone's there but didn't answer in time: a PC short of memory or
        # very busy (a user's start failed 14 times in a row like this)
        try:
            existing = identify(control_host, control_port, timeout=5.0)
        except (OSError, ValueError, TypeError):
            existing = None
    if existing:
        print(f"Attached to identified PPTetrics server instance_id={existing['instance_id']} pid={existing.get('pid')}")
        return None
    lock_path = ROOT / "logs" / "server-start.lock"
    lock_id = _acquire_start_lock(lock_path, host, control_port)
    if lock_id is None:
        existing = server_already_running(host, port)
        if existing:
            print(f"Attached to concurrently started PPTetrics server instance_id={existing['instance_id']}")
            return None
        raise RuntimeError("startup lock is held but no identifiable PPTetrics server is ready")
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}   # the log has Japanese in it
    instance_id, token = uuid.uuid4().hex, uuid.uuid4().hex + uuid.uuid4().hex
    cmd = [sys.executable, str(ROOT / "scripts" / "data_server.py"), "--source", "live",
           "--control-host", control_host, "--control-port", str(control_port),
           "--instance-id", instance_id, "--control-token", token,
           "--parent-pid", str(os.getpid())]   # the server ends itself if this launcher goes away
    try:
        proc = subprocess.Popen(cmd, cwd=str(ROOT / "scripts"), stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=flags, env=env, close_fds=True)
        try:
            create_time = psutil.Process(proc.pid).create_time()
        except (psutil.Error, OSError) as e:
            proc.wait(timeout=0.1) if proc.poll() is not None else None
            raise RuntimeError(f"could not record server process identity: {e}") from e
        handle = {"proc": proc, "create_time": create_time, "instance_id": instance_id,
                  "token": token, "host": control_host, "port": control_port,
                  "stopped": False}
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(_busy_ports(port) or
                                   f"data_server exited during startup (code {proc.returncode}); check logs/server.log")
            try:
                identity = identify(control_host, control_port, timeout=0.3)
                valid, reason = _owned_child(handle)
                ours = server_pid_is_ours(identity.get("pid"), proc.pid)
                if identity.get("instance_id") == instance_id and ours and valid:
                    print(f"Server ready instance_id={instance_id} pid={proc.pid}")
                    return handle
                if identity.get("instance_id") != instance_id or not ours:
                    raise RuntimeError("control port answered for a different server; refusing to attach")
                if not valid:
                    raise RuntimeError(f"server process identity check failed: {reason}")
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                time.sleep(0.1)
        raise TimeoutError("data_server did not complete its identity handshake within 15 seconds")
    except Exception:
        # A process started here may be stopped only after the same ownership checks.
        if "handle" in locals():
            stop_server(handle)
        elif "proc" in locals() and proc.poll() is None:
            # proc is the Popen handle returned for this exact child, so this
            # emergency cleanup does not reopen or target a process by PID.
            print(f"Startup failed; stopping this launch's unverified child pid={proc.pid} via its Popen handle")
            try:
                proc.terminate()
                proc.wait(timeout=3)
                print(f"Unverified child exit confirmed pid={proc.pid} code={proc.returncode}")
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                    print(f"Unverified child killed and exit confirmed pid={proc.pid} code={proc.returncode}")
                except (OSError, subprocess.TimeoutExpired) as e:
                    print(f"Could not confirm unverified child exit pid={proc.pid}: {e}")
            except OSError as e:
                print(f"Could not stop this launch's child pid={proc.pid}: {e}")
        raise
    finally:
        _release_start_lock(lock_path, lock_id)


def stop_server(handle):
    if handle["stopped"]:
        return
    handle["stopped"] = True
    proc = handle["proc"]
    print(f"Shutdown requested instance_id={handle['instance_id']} pid={proc.pid}")
    try:
        accepted = request_shutdown(handle["host"], handle["port"], handle["instance_id"], handle["token"])
        print(f"Control shutdown {'accepted' if accepted else 'rejected'} instance_id={handle['instance_id']}")
    except Exception as e:
        accepted = False
        print(f"Control shutdown failed instance_id={handle['instance_id']}: {e}")
    try:
        proc.wait(timeout=5)
        print(f"Server exit confirmed instance_id={handle['instance_id']} code={proc.returncode}")
        return
    except subprocess.TimeoutExpired:
        print(f"Server did not exit after control request (accepted={accepted}) instance_id={handle['instance_id']}")
    owned, reason = _owned_child(handle)
    if not owned:
        print(f"Refusing OS termination instance_id={handle['instance_id']}: {reason}")
        return
    try:
        proc.terminate()
        print(f"OS terminate sent instance_id={handle['instance_id']}")
        proc.wait(timeout=3)
        print(f"Server exit confirmed after terminate instance_id={handle['instance_id']} code={proc.returncode}")
        return
    except subprocess.TimeoutExpired:
        print(f"Server still running after terminate instance_id={handle['instance_id']}")
    except OSError as e:
        print(f"OS terminate failed instance_id={handle['instance_id']}: {e}")
        if proc.poll() is not None:
            print(f"Server exit confirmed after terminate error instance_id={handle['instance_id']} code={proc.returncode}")
            return
    owned, reason = _owned_child(handle)
    if not owned:
        print(f"Refusing force termination instance_id={handle['instance_id']}: {reason}")
        return
    try:
        proc.kill()
        print(f"OS kill sent instance_id={handle['instance_id']}")
        proc.wait(timeout=3)
        print(f"Server exit confirmed after kill instance_id={handle['instance_id']} code={proc.returncode}")
    except subprocess.TimeoutExpired:
        print(f"Server termination could not be confirmed instance_id={handle['instance_id']}")
    except OSError as e:
        print(f"Server kill failed instance_id={handle['instance_id']}: {e}")


def start_again():
    """The tray menu's 再起動: a new copy, once this one's server has stopped."""
    from updater import restart_command
    print("Restarting")
    flags = 0x08000000 | 0x00000200 if sys.platform == "win32" else 0   # no window, its own process group
    subprocess.Popen(restart_command(), cwd=str(ROOT), creationflags=flags, close_fds=True)


def server_answers():
    settings = load_settings()
    try:
        identify("127.0.0.1", settings["server"]["port"] + 1, timeout=2.0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def main():
    repair_settings(print)
    keeper = ServerKeeper(start_server, stop_server, server_answers)
    keeper.begin()
    atexit.register(keeper.end)
    overlay = None
    try:
        import overlay  # hud/overlay.py
        overlay.main()  # runs until "終了 / Quit" in the tray menu
    finally:
        atexit.unregister(keeper.end)
        keeper.end()
        if getattr(overlay, "restart_wanted", False):
            start_again()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        show_startup_error(e)
        raise SystemExit(1)
