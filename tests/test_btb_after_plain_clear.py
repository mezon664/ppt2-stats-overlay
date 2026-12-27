"""A T-SPIN right after a plain clear takes its own flash, not the plain
clear's: the T-SPIN's flash used to be counted as a plain clear as well, which
ended the Back-to-Back (users: BtB missed at times)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from banner_detect import load_templates  # noqa: E402
from live_pipeline import PlayerPipeline  # noqa: E402

FRAME = np.zeros((692, 1232, 3), np.uint8)


def player():
    p = PlayerPipeline(side="left", templates=load_templates())
    p.emitted, emit = [], p._emit_attack_event

    def noted(t, ev, lines, result):
        p.emitted.append((ev["clear_type"], ev["btb"]))
        return emit(t, ev, lines, result)
    p._emit_attack_event = noted
    return p


def flash(p, t, rows):
    p._pending_flashes.append({"flash_t": t, "n_lines": rows})
    p._clear_flash_times.append(t)
    p._banner_flash_times.append((t, rows, rows))


def banner(p, t, kind):
    """The banner tracker's event, on the streak at once as it does."""
    streak = p.tracker.streak
    before = (streak.consecutive_clears, streak.b2b_streak)
    ren, b2b = streak.register_clear(p.table, kind)
    ev = {"clear_type": kind, "btb": b2b >= 2, "ren_count": ren, "ren_source": "estimated", "t": t}
    p._emit_banner_events(p._keep_flash_backed_banners([ev], t, before), t, before)


def log_of(p):
    return p.emitted


@pytest.mark.parametrize("kind,rows,plain", [("tspin_double", 2, 1), ("tspin_double", 2, 2), ("tspin_single", 1, 1),
                                             ("tspin_triple", 3, 1)])
def test_plain_clear_then_tspin_then_tspin(kind, rows, plain):
    p = player()
    flash(p, 10.0, plain)
    flash(p, 10.5, rows)
    banner(p, 10.6, kind)
    p._resolve_pending_flashes(12.0)
    assert log_of(p) == [(f"clear_{plain}", False), (kind, False)]
    assert p.tracker.streak.b2b_streak == 1 and p.tracker.streak.ren_count == 1
    flash(p, 15.0, rows)
    banner(p, 15.1, kind)
    p._resolve_pending_flashes(17.0)
    assert log_of(p)[-1] == (kind, True) and len(log_of(p)) == 3


def test_a_plain_clear_waiting_ends_the_btb_before_the_tspin():
    """T-SPIN, a plain clear, a T-SPIN: the second gets no BtB."""
    p = player()
    flash(p, 5.0, 2)
    banner(p, 5.1, "tspin_double")
    flash(p, 10.0, 1)
    flash(p, 10.6, 2)
    banner(p, 10.7, "tspin_double")
    assert log_of(p) == [("tspin_double", False), ("clear_1", False), ("tspin_double", False)]


def test_two_tspins_in_a_row_keep_the_btb():
    p = player()
    for t in (5.0, 6.0, 7.0):
        flash(p, t, 2)
        banner(p, t + 0.1, "tspin_double")
    p._resolve_pending_flashes(20.0)
    assert log_of(p) == [("tspin_double", False), ("tspin_double", True), ("tspin_double", True)]


def test_a_fades_flicker_still_finds_no_flash_left():
    p = player()
    flash(p, 9.8, 2)
    flash(p, 10.5, 2)
    banner(p, 10.6, "tspin_double")
    banner(p, 10.8, "tspin_double")
    assert [k for k, _ in log_of(p)].count("tspin_double") == 1
