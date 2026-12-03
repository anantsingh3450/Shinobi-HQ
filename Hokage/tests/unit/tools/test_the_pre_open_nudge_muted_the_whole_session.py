"""Two windows, two alarms, and they shared one latch.

`in_pre_open` says it in its own docstring: the pre-open and market-hours
windows "alarm about different things, and merging them would either wake him
for a process that is supposed to be down or stay quiet about the token." Both
of them then set the SAME `state.alerted` flag.

MEASURED 2026-12-03 against the 12-02 session, which the commander did not log
in for. `C:\\Hokage\\hokage_brain\\state\\liveness.json` holds the whole story:

    {'at': '2026-12-02T07:30:05', 'event': 'pre_open_session',
     'reason': 'pre-open: broker session is EXPIRED'}
    {'at': '2026-12-03T10:30:03', 'event': 'recovered'}

One message, at 07:30, ninety minutes before the open. Then nothing for
twenty-seven hours. In between, Hokage scanned a market he could not see from
09:15 to 15:30 and wrote 48 "Venue is not connected" rows, and
"HOKAGE IS NOT TRADING ... he is scanning a market he cannot see" never fired
— because the 07:30 nudge had already spent the flag. `logs/liveness.log`
shows all 68 of that day's checks reading `-> BAD` in silence.

THE ANTI-FLOOD LATCH IS RIGHT AND STAYS. It was built after an alarm that cost
real trust (see the probe's own header, 2026-08-24). This does not loosen it:
each window speaks ONCE, and a login clears both. The cost is exactly one
extra message on a day the commander has actually missed the login, and none
on any normal day.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
from datetime import datetime

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
PROBE = ROOT / "tools" / "ops" / "liveness_probe.py"

spec = importlib.util.spec_from_file_location("liveness_probe_latch", PROBE)
lp = importlib.util.module_from_spec(spec)
sys.modules["liveness_probe_latch"] = lp
spec.loader.exec_module(lp)

#: 2026-08-27 is a Thursday the calendar knows trades.
PRE_OPEN_HOUR = datetime(2026, 8, 27, 7, 30)
TRADING = datetime(2026, 8, 27, 14, 30)
AFTER_HOURS = datetime(2026, 8, 27, 23, 50)


def run(now, reachable, session, state=None, times=1):
    state = state or lp.State()
    msg = ""
    for _ in range(times):
        msg, state = lp.assess(now, reachable, session, state)
    return msg, state


# ======================================================== the muted session
def test_the_pre_open_nudge_does_not_mute_market_hours():
    """THE DEFECT, in the exact order 2026-12-02 ran: nudge at 07:30, then a
    whole session blind."""
    msg, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    assert msg, "the 07:30 nudge must still fire"
    assert state.pre_open_alerted

    # ONE CHECK, not three. The pre-open window already banked its strikes
    # against a session that was EXPIRED the whole time, so the first
    # in-hours check speaks. That is the point: the probe's own header says a
    # dead token at the open used to cost "at least half an hour of blind
    # market before the commander could hear about it, every time".
    msg, state = run(TRADING, True, "EXPIRED", state=state)
    assert msg, "he was blind through the open and was told nothing"
    assert "scanning a market he cannot see" in msg
    assert state.alerted


def test_each_window_still_speaks_only_once():
    """THE ANTI-FLOOD LATCH, which this must not weaken. 68 checks on
    2026-12-02; two messages is the ceiling, not 68."""
    msgs = []
    state = lp.State()
    for _ in range(12):
        msg, state = lp.assess(PRE_OPEN_HOUR, True, "EXPIRED", state)
        msgs.append(msg)
    for _ in range(40):
        msg, state = lp.assess(TRADING, True, "EXPIRED", state)
        msgs.append(msg)
    assert len([m for m in msgs if m]) == 2


def test_the_two_messages_ask_for_different_things():
    """"Log in before the open" and "you have been blind since the bell" are
    different requests. Sending the same text twice would be the flood the
    latch exists to prevent."""
    pre, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    hours, _ = run(TRADING, True, "EXPIRED", state=state)
    assert pre != hours
    assert "NOT TRADING" in hours and "NOT TRADING" not in pre


# ================================================================ recovery
def test_a_login_clears_both_latches():
    """The login he was asked for at 07:30 is the same good news as a process
    coming back, and it must re-arm both windows for tomorrow."""
    _, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    _, state = run(TRADING, True, "EXPIRED", state=state, times=lp.STRIKES)
    assert state.alerted and state.pre_open_alerted

    msg, state = run(TRADING, True, "LIVE Anant Singh", state=state)
    assert "back" in msg.lower()
    assert not state.alerted and not state.pre_open_alerted
    assert state.strikes == 0


def test_recovery_is_announced_when_only_the_nudge_had_fired():
    """2026-12-03 10:30 was exactly this: the pre-open nudge was the only
    thing that had spoken, and 'recovered' still had to be said."""
    _, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    assert state.pre_open_alerted and not state.alerted
    msg, state = run(TRADING, True, "LIVE Anant Singh", state=state)
    assert msg and "back" in msg.lower()


def test_a_healthy_check_says_nothing_when_nothing_had_spoken():
    msg, state = run(TRADING, True, "LIVE Anant Singh")
    assert msg == ""
    assert not state.alerted and not state.pre_open_alerted


def test_a_deliberate_stop_clears_both():
    """A stop the commander ordered is not an outage, and must not leave a
    latch set that swallows tomorrow's real one."""
    _, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    msg, state = lp.assess(TRADING, False, "UNKNOWN", state,
                           "stopped for the day")
    assert msg == ""
    assert not state.alerted and not state.pre_open_alerted
    assert state.strikes == 0


# =============================================================== the state
def test_the_new_latch_survives_a_restart():
    """The probe is a scheduled task: every check is a fresh process, so a
    flag that does not persist does not exist."""
    state = lp.State(strikes=5, alerted=False, pre_open_alerted=True,
                     last_reason="pre-open: broker session is EXPIRED")
    import json
    raw = json.loads(json.dumps({
        "strikes": state.strikes, "alerted": state.alerted,
        "pre_open_alerted": state.pre_open_alerted,
        "last_reason": state.last_reason, "history": [],
    }))
    assert raw["pre_open_alerted"] is True
    src = PROBE.read_text(encoding="utf-8")
    save = src.split("def save(")[1].split("def ")[0]
    load = src.split("def load(")[1].split("def ")[0]
    assert "pre_open_alerted" in save, "a latch that is not saved is not a latch"
    assert "pre_open_alerted" in load


def test_an_old_state_file_loads_without_the_new_key(tmp_path):
    """The live state file predates this field. ABSENT IS NOT TRUE: a missing
    key must read as 'has not spoken', never as 'already spoken' — which would
    mute the first morning after the upgrade."""
    import json
    p = tmp_path / "liveness.json"
    p.write_text(json.dumps({"strikes": 2, "alerted": False,
                             "last_reason": "", "history": []}),
                 encoding="utf-8")
    state = lp.State.load(p)
    assert state.pre_open_alerted is False
    assert state.strikes == 2


def test_strikes_still_reset_outside_the_windows():
    """Unchanged: strikes must not accumulate overnight into an instant alarm
    at the next open."""
    _, state = run(TRADING, True, "EXPIRED", times=2)
    assert state.strikes == 2
    _, state = run(AFTER_HOURS, True, "EXPIRED", state=state)
    assert state.strikes == 0


def test_the_strike_count_is_unchanged():
    """This task changed WHICH latch each window sets, never how many bad
    checks it takes to speak."""
    assert lp.STRIKES == 3
