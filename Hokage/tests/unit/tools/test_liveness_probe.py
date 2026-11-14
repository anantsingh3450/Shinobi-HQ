"""Notice the outage, and only the outage.

2026-08-27, 07:44. Hokage had been dead since 04:14 — 3h39m — and his last words
were "Overall Health Score: 100.0/100." His own watchdog cannot report that he
is gone; it dies with him. On the same morning the Zerodha token had expired, so
even a living Hokage would have been scanning a market he could not see.

Third time for this class of failure: nine days blind on a dead token in July, a
7.5h battery sleep with a position open, and now a silent death. Each was
invisible while it happened.

WHAT MAKES AN ALARM WORTH HAVING is entirely in what it stays quiet about. A
false "Hokage is dead" on 2026-08-24 (a mangled `tasklist` filter) cost real
trust, and an orphan alarm that fired every boot for a decision already made is
why PARKED_ASSETS exists. So the tests below spend most of their length on
silence: overnight, at weekends, on a single missed poll, and on the sixteenth
consecutive check of the same four-hour outage.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

_spec = importlib.util.spec_from_file_location(
    "liveness_probe", ROOT / "tools" / "ops" / "liveness_probe.py"
)
lp = importlib.util.module_from_spec(_spec)
#: Registered BEFORE exec_module because @dataclass resolves its annotations
#: through sys.modules[cls.__module__]; without this the decorator sees None and
#: dies during collection.
sys.modules["liveness_probe"] = lp
_spec.loader.exec_module(lp)

#: Thursday 2026-08-27, mid-session.
TRADING = datetime(2026, 8, 27, 14, 30)
#: The hour Hokage actually died, which is outside MCX hours.
NIGHT = datetime(2026, 8, 27, 4, 14)
SATURDAY = datetime(2026, 8, 29, 14, 30)
#: 20:15 IST on EIA Thursday — the week's one scheduled gas event.
EIA_HOUR = datetime(2026, 8, 27, 20, 15)
#: 07:30 on the same Thursday: inside the pre-open window, 90 minutes before
#: MCX opens. The token dies daily around 05:00-07:30, so this is when the
#: commander can still do something about it.
PRE_OPEN_HOUR = datetime(2026, 8, 27, 7, 30)
#: 06:00: before the window. Nothing is watched yet.
TOO_EARLY = datetime(2026, 8, 27, 6, 0)
#: Christmas 2026 falls on a Friday and the calendar positively knows BOTH
#: segments are shut. A weekday the weekday test cannot catch.
HOLIDAY = datetime(2026, 12, 25, 14, 30)
HOLIDAY_PRE_OPEN = datetime(2026, 12, 25, 7, 30)
#: A Tuesday past the end of the calendar's data. `anything_trades` answers
#: None here, and the alarm must stay ON.
UNCOVERED = datetime(2027, 6, 15, 14, 30)


def run(now, reachable, session, state=None, times=1):
    state = state or lp.State()
    msg = ""
    for _ in range(times):
        msg, state = lp.assess(now, reachable, session, state)
    return msg, state


# ---------------------------------------------------------------- the alarm
def test_a_dead_process_alarms_after_three_strikes():
    msg, state = run(TRADING, False, "UNKNOWN", times=lp.STRIKES)
    assert msg
    assert "not answering" in msg and "process is gone" in msg
    assert state.alerted


def test_a_living_but_blind_hokage_alarms_too():
    """The more dangerous failure: every dashboard green, every log line INFO,
    and nine days of July spent scanning a market he could not see."""
    msg, _ = run(TRADING, True, "EXPIRED", times=lp.STRIKES)
    assert msg
    assert "EXPIRED" in msg and "cannot see" in msg


def test_the_alarm_says_how_to_fix_it():
    msg, _ = run(TRADING, False, "UNKNOWN", times=lp.STRIKES)
    assert "Start-Hokage.ps1" in msg


def test_missing_credentials_are_reported_distinctly():
    msg, _ = run(TRADING, True, "NO_CREDENTIALS", times=lp.STRIKES)
    assert "credentials" in msg


def test_a_failed_check_is_reported_rather_than_assumed_healthy():
    """UNKNOWN means the probe itself could not run. Reading that as "fine" is
    how a monitor becomes decorative."""
    msg, _ = run(TRADING, True, "UNKNOWN", times=lp.STRIKES)
    assert msg and "could not run" in msg


# --------------------------------------------------------------- the silence
def test_one_missed_poll_says_nothing():
    """A restart takes longer than a poll interval. Alarming on a single miss
    produced the false 2026-08-24 death report."""
    msg, state = run(TRADING, False, "UNKNOWN", times=1)
    assert msg == ""
    assert state.strikes == 1


def test_two_strikes_still_says_nothing():
    msg, _ = run(TRADING, False, "UNKNOWN", times=lp.STRIKES - 1)
    assert msg == ""


def test_an_outage_alarms_exactly_once():
    """A four-hour outage at a 15-minute cadence is sixteen checks. Sixteen
    identical messages is how the commander learns to mute the channel."""
    _, state = run(TRADING, False, "UNKNOWN", times=lp.STRIKES)
    msg, _ = run(TRADING, False, "UNKNOWN", state=state, times=13)
    assert msg == ""


def test_nothing_is_said_outside_market_hours():
    """04:14 — the hour he actually died. He is SUPPOSED to be idle then, and a
    bot the commander stopped on purpose must not be nagged about."""
    msg, _ = run(NIGHT, False, "UNKNOWN", times=10)
    assert msg == ""


def test_nothing_is_said_at_the_weekend():
    msg, _ = run(SATURDAY, False, "UNKNOWN", times=10)
    assert msg == ""


def test_overnight_strikes_do_not_carry_into_the_open():
    """If the night accumulated strikes, the 09:00 check would alarm instantly
    on a bot that is merely starting up."""
    _, state = run(NIGHT, False, "UNKNOWN", times=20)
    assert state.strikes == 0
    msg, _ = run(TRADING, False, "UNKNOWN", state=state, times=1)
    assert msg == ""


# -------------------------------------------------------------- the recovery
def test_recovery_is_announced_and_re_arms_the_alarm():
    _, state = run(TRADING, False, "UNKNOWN", times=lp.STRIKES)
    msg, state = run(TRADING, True, "LIVE Anant", state=state)
    assert "back" in msg
    assert not state.alerted and state.strikes == 0

    msg, _ = run(TRADING, False, "UNKNOWN", state=state, times=lp.STRIKES)
    assert msg, "a second outage must alarm again"


def test_a_healthy_check_with_no_prior_outage_stays_quiet():
    msg, _ = run(TRADING, True, "LIVE Anant")
    assert msg == ""


def test_only_a_live_session_counts_as_healthy():
    for verdict in ("EXPIRED", "NO_CREDENTIALS", "UNKNOWN", ""):
        _, state = run(TRADING, True, verdict, times=1)
        assert state.strikes == 1, verdict


# ------------------------------------------------------- the hour that matters
def test_the_eia_hour_is_inside_the_watched_window():
    """Today's whole point: gas has one scheduled event a week, at 20:00 IST on
    a Thursday. A silent death at 19:00 would cost the entire week."""
    assert lp.in_market_hours(EIA_HOUR)
    msg, _ = run(EIA_HOUR, False, "UNKNOWN", times=lp.STRIKES)
    assert msg


@pytest.mark.parametrize("hour,watched", [
    (8, False), (9, True), (14, True), (23, True), (0, False), (4, False),
])
def test_the_watched_window_matches_mcx_hours(hour, watched):
    assert lp.in_market_hours(datetime(2026, 8, 27, hour, 15)) is watched


@pytest.mark.parametrize("hour,pre_open", [
    (4, False), (6, False), (7, True), (8, True), (9, False), (14, False),
])
def test_the_pre_open_window_is_the_run_up_only(hour, pre_open):
    assert lp.in_pre_open(datetime(2026, 8, 27, hour, 15)) is pre_open


def test_the_two_windows_never_overlap():
    """They alarm about different things. A clock that is in both would give
    the session two chances to speak and the process a contradiction."""
    for hour in range(24):
        for minute in (0, 15, 30, 45):
            now = datetime(2026, 8, 27, hour, minute)
            assert not (lp.in_pre_open(now) and lp.in_market_hours(now)), now


# ========================================= the pre-open window (2026-11-14)
def test_a_dead_token_alarms_before_the_open():
    """THE GAP THIS CLOSES. On 2026-11-14 the token expired at 05:05 and the
    probe's first check of the day was 09:00 — three strikes later, 09:30,
    with MCX open since 09:00 and NSE since 09:15."""
    msg, _ = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    assert msg


def test_the_pre_open_message_asks_for_a_login_not_a_restart():
    """At 07:30 Hokage is fine and the token is not. Telling him Hokage is
    dead would be false, and telling him to restart would be useless."""
    msg, _ = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    assert "LOG IN BEFORE THE OPEN" in msg
    assert "NOT TRADING" not in msg
    assert "Start-Hokage" not in msg
    assert "EXPIRED" in msg


def test_the_pre_open_window_does_not_watch_the_process():
    """He boots at 08:45. A dashboard that does not answer at 07:30 is a bot
    that is SUPPOSED to be starting shortly, and an overnight death heals
    itself at 08:45 without waking anyone. Alarming here would be the
    2026-08-24 false 'Hokage is dead' again — every single morning."""
    msg, state = run(PRE_OPEN_HOUR, False, "UNKNOWN", times=20)
    assert msg == ""
    assert state.strikes == 0


def test_the_pre_open_alarm_speaks_once_a_morning():
    """Nine checks between 07:00 and 09:00. Nine messages is how a log stops
    being read."""
    _, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    msg, _ = run(PRE_OPEN_HOUR, True, "EXPIRED", state=state, times=10)
    assert msg == ""


def test_one_missed_pre_open_check_says_nothing():
    msg, _ = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES - 1)
    assert msg == ""


def test_logging_in_clears_the_pre_open_alarm_and_re_arms_it():
    _, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    msg, state = run(PRE_OPEN_HOUR, True, "LIVE Anant", state=state)
    assert "back" in msg
    assert not state.alerted and state.strikes == 0
    msg, _ = run(PRE_OPEN_HOUR, True, "EXPIRED", state=state, times=lp.STRIKES)
    assert msg, "tomorrow's expiry must alarm again"


def test_the_pre_open_alarm_does_not_repeat_itself_at_the_open():
    """One outage, one message. Having alarmed at 07:30 it must not alarm
    again at 09:30 about the same dead token."""
    _, state = run(PRE_OPEN_HOUR, True, "EXPIRED", times=lp.STRIKES)
    msg, _ = run(TRADING, True, "EXPIRED", state=state, times=lp.STRIKES)
    assert msg == ""


def test_nothing_is_said_before_the_pre_open_window():
    msg, _ = run(TOO_EARLY, True, "EXPIRED", times=20)
    assert msg == ""


def test_the_pre_open_window_is_silent_at_the_weekend():
    msg, _ = run(datetime(2026, 8, 29, 7, 30), True, "EXPIRED", times=20)
    assert msg == ""


def test_three_strikes_at_fifteen_minutes_fit_before_the_open():
    """The window is SIZED by the strike count. Three consecutive checks at
    fifteen minutes is forty-five, so a token found dead at 07:00 is reported
    by 07:45 with over an hour to spare. Raising STRIKES or widening the
    interval without widening the window would push the first message past
    09:00 and quietly restore the gap this was built to close."""
    open_min = lp.MARKET_OPEN.hour * 60 + lp.MARKET_OPEN.minute
    start_min = lp.PRE_OPEN.hour * 60 + lp.PRE_OPEN.minute
    assert open_min - start_min >= lp.STRIKES * 15 + 30


# ============================================== the calendar, and unknown days
def test_a_confirmed_holiday_is_silent_in_both_windows():
    """The weekday test catches Saturdays. It does not catch Christmas, and
    asking him to log in for a market that will not open is the noise this
    whole file exists to avoid."""
    assert lp.shut_all_day(HOLIDAY)
    assert lp.in_market_hours(HOLIDAY) is False
    assert lp.in_pre_open(HOLIDAY_PRE_OPEN) is False
    assert run(HOLIDAY, False, "UNKNOWN", times=20)[0] == ""
    assert run(HOLIDAY_PRE_OPEN, True, "EXPIRED", times=20)[0] == ""


def test_an_uncovered_day_still_alarms():
    """ABSENT IS NOT FALSE. Past the end of the calendar's data
    `anything_trades` answers None, and an unmaintained calendar must go back
    to being noisy — never to being quiet."""
    assert lp.shut_all_day(UNCOVERED) is False
    assert lp.in_market_hours(UNCOVERED) is True
    assert run(UNCOVERED, False, "UNKNOWN", times=lp.STRIKES)[0]


def test_a_calendar_that_will_not_import_leaves_the_alarm_on(monkeypatch):
    """A watchdog that cannot start because the code it watches fails to
    import is worse than no watchdog. The failure direction is ON.

    Blocking the PARENT package, not the submodule: `hokage.memory` is
    already imported by the time this runs and carries `trading_calendar` as
    an attribute, so poisoning the submodule's sys.modules entry does not
    stop `from hokage.memory import trading_calendar` resolving it - a first
    version of this test passed on a calendar that imported fine.
    """
    monkeypatch.setitem(sys.modules, "hokage.memory", None)
    assert lp.shut_all_day(HOLIDAY) is False
    assert lp.in_market_hours(HOLIDAY) is True


def test_a_calendar_that_raises_leaves_the_alarm_on(monkeypatch):
    from hokage.memory import trading_calendar

    def boom(_day):
        raise RuntimeError("calendar table is corrupt")

    monkeypatch.setattr(trading_calendar, "nothing_trades", boom)
    assert lp.shut_all_day(HOLIDAY) is False
    assert lp.in_market_hours(HOLIDAY) is True


# ================================ the schedule is no longer only in Windows
def _ps1_code() -> str:
    """The registration script with its COMMENTS STRIPPED.

    A text rail fires on the prose explaining the trap it guards — that cost
    four false hits on 2026-11-09. The header of that script necessarily
    quotes the old 09:00-23:30 window to explain what went wrong, so the rails
    below must not read it."""
    src = (ROOT / "tools" / "ops" / "Register-LivenessWatch.ps1").read_text(
        encoding="utf-8")
    lines = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    code = chr(10).join(lines)
    assert "New-ScheduledTaskTrigger" in code, "stripped too much"
    return code


def test_the_watched_window_covers_both_alarms():
    assert lp.WATCH_START <= lp.PRE_OPEN
    assert lp.WATCH_END >= lp.MARKET_CLOSE


def test_the_registration_script_takes_the_window_from_the_probe():
    """THE TRIGGER WAS REGISTERED BY HAND and nothing in the repository knew
    what window it covered. It was 09:00-23:30 while the probe's own
    constants said something unrelated — two numbers with no link, and the
    one that mattered lived in a Task Scheduler database nobody reads."""
    code = _ps1_code()
    assert "WATCH_START" in code and "WATCH_END" in code
    for restated in ("09:00", "23:30", "23:45", "07:00"):
        assert restated not in code, (
            f"{restated} is restated in the script; it must come from the probe")


# ------------------------------------------------------------- it never acts
def test_the_probe_never_restarts_or_trades():
    """Reviving a crash-looping bot turns one outage into a hundred, and a bot
    stopped on purpose must stay stopped. This reports; the human decides."""
    import inspect

    src = inspect.getsource(lp)
    for forbidden in ("Popen", "Start-Process", "start.py", "place_order"):
        assert forbidden not in src, forbidden


def test_it_never_prints_a_credential():
    """It shells out to check_broker_session.py precisely because that script
    returns a verdict and never a token."""
    import inspect

    src = inspect.getsource(lp)
    assert "access_token" not in src and "api_key" not in src


# --------------------------------------------------------------- state on disk
def test_state_survives_a_round_trip(tmp_path):
    path = tmp_path / "liveness.json"
    state = lp.State(strikes=2, alerted=True, last_reason="dashboard down")
    state.save(path)
    back = lp.State.load(path)
    assert (back.strikes, back.alerted, back.last_reason) == (2, True, "dashboard down")


def test_a_missing_or_corrupt_state_file_starts_clean(tmp_path):
    """A monitor that crashes on its own state file is worse than no monitor."""
    assert lp.State.load(tmp_path / "nope.json").strikes == 0
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert lp.State.load(bad).strikes == 0


# ----------------------------------------------- a stop the commander ordered
def test_a_deliberate_stop_is_not_an_outage():
    """2026-08-28 21:22: the commander said "stop hokage for today". Three
    checks later, at 22:00, this probe would have Telegrammed him "HOKAGE IS NOT
    TRADING" about a stop he had just ordered.

    The docstring already said a bot stopped on purpose must stay stopped; the
    probe simply had no way to tell which kind of silence it was looking at."""
    # Exactly STRIKES calls: going further would return "" because an outage
    # alarms ONCE, which is the rule tested above.
    msg, _ = run(TRADING, False, "UNKNOWN", times=lp.STRIKES)
    assert msg, "sanity: an unexplained outage must still alarm"

    state = lp.State()
    for _ in range(lp.STRIKES * 3):
        msg, state = lp.assess(TRADING, False, "UNKNOWN", state,
                               "stopped for the day")
    assert msg == ""
    assert state.strikes == 0, "a deliberate stop must not bank strikes"
    assert "stopped on purpose" in state.last_reason


def test_the_marker_does_not_silence_a_LIVING_but_blind_hokage():
    """The marker explains a process that is GONE. If Hokage is up and his token
    is dead, that is a real fault regardless of any stale marker."""
    msg, _ = lp.assess(TRADING, True, "EXPIRED", lp.State(), "stopped for the day")
    _, state = run(TRADING, True, "EXPIRED", times=lp.STRIKES - 1)
    msg, _ = lp.assess(TRADING, True, "EXPIRED", state, "stopped for the day")
    assert msg, "an expired token on a running Hokage must still alarm"


def test_seeing_him_up_again_clears_the_marker(tmp_path, monkeypatch):
    """The self-healing property. Without it, one deliberate stop would leave
    the alarm permanently deaf — a far worse failure than the false alarm it
    prevents."""
    marker = tmp_path / "stopped.json"
    monkeypatch.setattr(lp, "STOP_MARKER", marker)
    monkeypatch.setattr(lp, "STATE_PATH", tmp_path / "liveness.json")
    monkeypatch.setattr(lp, "dashboard_answers", lambda *a, **k: True)
    monkeypatch.setattr(lp, "broker_session", lambda: "LIVE Anant")
    monkeypatch.setattr(lp, "send", lambda text: True)
    monkeypatch.setattr(lp.sys, "argv", ["liveness_probe.py"])

    lp.mark_stopped("stopped for the day", marker)
    assert marker.exists()
    lp.main()
    assert not marker.exists(), "seeing Hokage up must re-arm the alarm"


def test_the_marker_survives_a_round_trip(tmp_path):
    marker = tmp_path / "stopped.json"
    lp.mark_stopped("stopped for the day", marker)
    assert lp.deliberate_stop(marker) == "stopped for the day"


def test_no_marker_reads_as_no_deliberate_stop(tmp_path):
    assert lp.deliberate_stop(tmp_path / "absent.json") is None


def test_a_corrupt_marker_counts_as_absent(tmp_path):
    """A monitor that crashes on its own state file is worse than no monitor —
    and failing OPEN here means the alarm stays armed, which is the safe
    direction for a corrupt marker."""
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert lp.deliberate_stop(bad) is None


def test_boot_clears_the_marker_so_it_cannot_go_stale():
    """2026-09-02: the marker written on 08-28 21:26 was STILL on disk when
    Hokage was restarted at 08:33 after several days away, because only the
    probe cleared it and the probe does not run before 09:00. Had he died at
    08:40, the 09:00 check would have seen him down, found the marker, and said
    nothing.

    A stale marker masking a real death is the "permanently deaf" failure the
    self-healing design exists to prevent, so boot clears it at the moment the
    stop actually ends. The probe still clears it too, as the backstop for any
    start path that bypasses boot."""
    import ast
    import inspect

    from hokage.boot import HokageBootManager as BootManager

    src = inspect.getsource(BootManager)
    assert "_clear_deliberate_stop_marker" in src

    import textwrap

    tree = ast.parse(textwrap.dedent(
        inspect.getsource(BootManager._clear_deliberate_stop_marker)))
    assert any(getattr(n.func, "attr", None) == "unlink"
               for n in ast.walk(tree) if isinstance(n, ast.Call)), \
        "the boot hook must actually delete the marker"

    # It must never be able to stop him booting.
    assert any(isinstance(n, ast.Try) for n in ast.walk(tree))


def test_the_boot_hook_actually_deletes_the_file(tmp_path, monkeypatch):
    """RUN it, do not merely read its shape.

    The first version of this hook used `self.brain_root`, which is None unless
    a caller passes one — start.py does not — and died with "argument should be
    a str or an os.PathLike object ... not 'NoneType'". The try/except kept
    Hokage booting and the AST test above passed, so the marker survived a real
    restart on 2026-09-02 and nothing said so.

    Verifying the SHAPE of a call and never executing it is exactly how the
    `_symbol` NameError reached production on 2026-08-24."""
    from hokage.boot import HokageBootManager

    marker = tmp_path / "state" / "stopped_deliberately.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"reason": "stopped for the day"}', encoding="utf-8")

    boot = object.__new__(HokageBootManager)
    boot.brain_root = None          # exactly what start.py leaves it as

    class _Resolver:
        def __init__(self, _root=None):
            pass

        def resolve_brain_root(self):
            return tmp_path

    monkeypatch.setattr("hokage.boot.PathResolver", _Resolver)
    HokageBootManager._clear_deliberate_stop_marker(boot)

    assert not marker.exists(), "boot must delete the marker, not log a warning"


def test_clearing_a_marker_that_is_not_there_is_silent(tmp_path, monkeypatch):
    from hokage.boot import HokageBootManager

    class _Resolver:
        def __init__(self, _root=None):
            pass

        def resolve_brain_root(self):
            return tmp_path

    monkeypatch.setattr("hokage.boot.PathResolver", _Resolver)
    boot = object.__new__(HokageBootManager)
    boot.brain_root = None
    HokageBootManager._clear_deliberate_stop_marker(boot)   # must not raise


def test_boot_and_probe_agree_on_the_marker_path():
    """Two clearers, one file. A path that drifts would leave the marker
    uncleared by boot and the window open again."""
    from hokage.boot import HokageBootManager as BootManager

    assert BootManager._STOP_MARKER.replace("/", "\\").endswith(
        "stopped_deliberately.json")
    assert lp.STOP_MARKER.name == "stopped_deliberately.json"
    assert lp.STOP_MARKER.parent.name == "state"
    assert BootManager._STOP_MARKER.split("/")[0] == "state"
