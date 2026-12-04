"""Hokage stopped evolving for 21 days and nothing was broken.

MEASURED 2026-12-04. The newest audit snapshot was 2026-11-13. The commander
asked why Hokage is not self-evolving, and the answer was not the policy — the
policy is armed and correct. It was that the MEASURE organ is a single weekly
appointment:

    Fri 2026-11-20   0 journal rows all day   -> the host was off
    Sat 2026-11-21   0 journal rows all day
    Fri 2026-11-27   0 journal rows all day   -> the host was off
    Sat 2026-11-28   0 journal rows all day
    Mon 2026-11-30   StartWhenAvailable fired the catch-up at 11:38:10
                     and it ended 0xC000013A (terminated). No snapshot.

One trigger, one catch-up attempt, no retry. And `evolution.plan()` retires a
module only on two audits that agree, so a skipped run does not postpone a
decision — IT STOPS THE CLOCK THAT WOULD JUSTIFY ONE. Three weeks of a shut
laptop bought three weeks of a lineup nobody re-scored.

Three fixes are pinned here, and one piece of reasoning that must NOT be
"fixed":

1. `signal_lab.load_bars` read the archive first and then called Kite to top it
   up — unguarded. A dead token raised out of a branch whose archive read had
   already succeeded, every symbol landed in `failed`, and the run died with
   "No asset could be measured" while 105 days of tape sat in the archive.
2. `weekly_audit --if-stale` makes the job idempotent, so it can be scheduled
   daily and a missed Friday costs a day instead of a week.
3. `job_watch` discarded `_send`'s return value and latched `alerted = True`
   regardless. The alarm that correctly said "He is not evolving" could have
   been eaten by Telegram and would then never have spoken again.
4. `_far_enough_apart` has a FLOOR AND NO CEILING, and that is deliberate.
   See test_the_evidence_window_has_no_ceiling_and_must_not_grow_one.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "research"))
sys.path.insert(0, str(ROOT / "tools" / "ops"))
sys.path.insert(0, str(ROOT / "src"))


# ===================================================================== 1. tape
# A dead broker session must not be able to erase what the archive holds.
def _sl():
    import signal_lab
    return signal_lab


def test_a_dead_token_falls_back_to_the_archive(monkeypatch):
    """THE DEFECT. The archive read succeeded; the top-up raised; the whole
    symbol was lost."""
    sl = _sl()
    import candle_archive

    cached = [{"close": 1.0}, {"close": 2.0}]
    monkeypatch.setattr(candle_archive, "load", lambda *a: list(cached))

    def dead(*a, **k):
        raise RuntimeError("Incorrect `api_key` or `access_token`.")

    monkeypatch.setattr(sl, "_fetch_from_kite", dead)
    monkeypatch.setattr(sl, "TOPUP_FAILURES", [])

    bars = sl.load_bars("GOLDM", "2026-09-01", "2026-12-04")
    assert bars == cached, "the archive's answer must survive a dead token"


def test_the_fallback_is_recorded_so_it_can_be_said_out_loud(monkeypatch):
    """A shorter window measured silently is how a stale reading gets read as
    a fresh one. The caller has to be able to report it."""
    sl = _sl()
    import candle_archive

    monkeypatch.setattr(candle_archive, "load", lambda *a: [{"close": 1.0}])
    monkeypatch.setattr(sl, "_fetch_from_kite",
                        lambda *a, **k: (_ for _ in ()).throw(
                            RuntimeError("HTTPSConnectionPool: wifi dropped")))
    monkeypatch.setattr(sl, "TOPUP_FAILURES", [])

    sl.load_bars("SILVERM", "2026-09-01", "2026-12-04")
    assert len(sl.TOPUP_FAILURES) == 1
    symbol, reason = sl.TOPUP_FAILURES[0]
    assert symbol == "SILVERM"
    assert "HTTPSConnectionPool" in reason


def test_a_working_top_up_still_deepens_the_corpus(monkeypatch):
    """THE BEHAVIOUR THIS MUST NOT COST. Reading the archive first exists so
    the series GROWS — 'anything ever seen stays seen'. The fallback must not
    turn into a reason to stop writing through."""
    sl = _sl()
    import candle_archive

    written: list = []
    store = [{"close": 1.0}]
    fresh = [{"close": 1.0}, {"close": 2.0}, {"close": 3.0}]

    monkeypatch.setattr(candle_archive, "load", lambda *a: list(store))
    monkeypatch.setattr(candle_archive, "remember",
                        lambda sym, bars: written.append((sym, len(bars))))
    monkeypatch.setattr(sl, "_fetch_from_kite", lambda *a, **k: list(fresh))
    monkeypatch.setattr(sl, "TOPUP_FAILURES", [])

    sl.load_bars("NIFTY", "2026-09-01", "2026-12-04")
    assert written == [("NIFTY", 3)], "a longer fetch must be written through"
    assert sl.TOPUP_FAILURES == []


def test_a_cold_archive_with_no_connection_still_raises(monkeypatch):
    """DELIBERATELY NOT GUARDED. With nothing archived and nobody able to
    look, an empty list would read as 'this module found no setups' — a
    fabricated verdict. It must fail loudly instead."""
    sl = _sl()
    import candle_archive

    monkeypatch.setattr(candle_archive, "load", lambda *a: [])
    monkeypatch.setattr(sl, "_fetch_from_kite",
                        lambda *a, **k: (_ for _ in ()).throw(
                            RuntimeError("Venue is not connected")))
    monkeypatch.setattr(sl, "TOPUP_FAILURES", [])

    with pytest.raises(RuntimeError):
        sl.load_bars("CRUDEOIL", "2026-09-01", "2026-12-04")


# ================================================================ 2. catch-up
def _audit():
    import weekly_audit
    return weekly_audit


def test_a_current_snapshot_makes_the_catch_up_a_no_op(monkeypatch):
    """Scheduled daily, this must measure nothing on a week that already has
    its snapshot. `live_lineup` raising proves the gate returned BEFORE any
    measurement started."""
    audit = _audit()
    monkeypatch.setattr(audit, "newest_snapshot_date",
                        lambda: date.today() - timedelta(days=3))
    monkeypatch.setattr(audit, "live_lineup",
                        lambda: pytest.fail("measured despite a fresh snapshot"))
    monkeypatch.setattr(sys, "argv", ["weekly_audit.py", "--if-stale"])
    assert audit.main() == 0


def test_a_stale_snapshot_lets_the_audit_through(monkeypatch):
    """The 21-day hole. The gate must NOT swallow this run."""
    audit = _audit()
    monkeypatch.setattr(audit, "newest_snapshot_date",
                        lambda: date.today() - timedelta(days=21))
    reached = {"yes": False}

    def _mark():
        reached["yes"] = True
        raise RuntimeError("stop here; the gate is what is under test")

    monkeypatch.setattr(audit, "live_lineup", _mark)
    monkeypatch.setattr(sys, "argv", ["weekly_audit.py", "--if-stale"])
    with pytest.raises(RuntimeError):
        audit.main()
    assert reached["yes"], "a 21-day-old snapshot must trigger a catch-up"


def test_having_never_measured_counts_as_stale(monkeypatch):
    """ABSENT IS NOT CURRENT. A brain with no snapshots at all is the most
    stale state there is, and must not read as 'nothing to catch up'."""
    audit = _audit()
    monkeypatch.setattr(audit, "newest_snapshot_date", lambda: None)
    reached = {"yes": False}

    def _mark():
        reached["yes"] = True
        raise RuntimeError("stop")

    monkeypatch.setattr(audit, "live_lineup", _mark)
    monkeypatch.setattr(sys, "argv", ["weekly_audit.py", "--if-stale"])
    with pytest.raises(RuntimeError):
        audit.main()
    assert reached["yes"]


def test_a_normal_week_is_never_measured_twice(monkeypatch):
    """WHY THE BAR IS EIGHT AND NOT SEVEN. The weekly trigger owns Friday. A
    bar of seven would let the daily catch-up fire on the Friday BEFORE the
    real run, and two snapshots a day apart are the same tape measured twice —
    which `evolution.MIN_DAYS_BETWEEN_SNAPSHOTS` exists to refuse."""
    audit = _audit()
    assert audit.CATCHUP_AFTER_DAYS == 8
    for age in range(0, audit.CATCHUP_AFTER_DAYS):
        monkeypatch.setattr(audit, "newest_snapshot_date",
                            lambda a=age: date.today() - timedelta(days=a))
        monkeypatch.setattr(
            audit, "live_lineup",
            lambda a=age: pytest.fail(f"measured at {a}d old"))
        monkeypatch.setattr(sys, "argv", ["weekly_audit.py", "--if-stale"])
        assert audit.main() == 0


def test_without_the_flag_nothing_is_gated(monkeypatch):
    """The Friday trigger passes no flag and must keep running unconditionally.
    A catch-up that quietly disabled the primary job would be worse than the
    hole it fills."""
    audit = _audit()
    monkeypatch.setattr(audit, "newest_snapshot_date",
                        lambda: date.today())
    reached = {"yes": False}

    def _mark():
        reached["yes"] = True
        raise RuntimeError("stop")

    monkeypatch.setattr(audit, "live_lineup", _mark)
    monkeypatch.setattr(sys, "argv", ["weekly_audit.py", "--telegram"])
    with pytest.raises(RuntimeError):
        audit.main()
    assert reached["yes"]


def test_the_newest_snapshot_is_read_by_filename_not_mtime(tmp_path,
                                                           monkeypatch):
    """A restored backup or an editor touching a file must not pass for this
    week's measurement. The filename is the date the audit CLAIMS."""
    audit = _audit()
    snaps = tmp_path / "snapshots"
    snaps.mkdir()
    (snaps / "2026-11-13.json").write_text("{}", encoding="utf-8")
    old = snaps / "2026-09-22.json"
    old.write_text("{}", encoding="utf-8")
    # Make the OLDER file the most recently modified.
    import os
    import time
    os.utime(old, (time.time() + 10_000, time.time() + 10_000))
    (snaps / "not-a-date.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(audit, "SNAPSHOT_DIR", snaps)
    assert audit.newest_snapshot_date() == date(2026, 11, 13)


# ==================================================================== 3. alarm
def _jw():
    path = ROOT / "tools" / "ops" / "job_watch.py"
    spec = importlib.util.spec_from_file_location("job_watch_latch", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["job_watch_latch"] = mod
    spec.loader.exec_module(mod)
    return mod


def _stale_brain(tmp_path, monkeypatch, jw):
    """A brain whose newest snapshot is 21 days old — the real 12-04 state."""
    snaps = tmp_path / "snapshots"
    snaps.mkdir(parents=True)
    old = date.today() - timedelta(days=21)
    (snaps / f"{old}.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(jw, "SNAPSHOT_DIR", snaps)
    monkeypatch.setattr(jw, "STATE_PATH", tmp_path / "job_watch.json")
    # Keep the candle half of the check quiet; the snapshot half is the point.
    monkeypatch.setattr(jw, "newest_candle_date", lambda p: date.today())
    monkeypatch.setattr(sys, "argv", ["job_watch.py", "--check"])


def test_an_undelivered_alarm_does_not_latch(tmp_path, monkeypatch, capsys):
    """THE DEFECT. `_send` returns False and the alarm was marked as spoken
    anyway, so the one watcher that correctly said 'He is not evolving' could
    have gone quiet for good."""
    jw = _jw()
    _stale_brain(tmp_path, monkeypatch, jw)
    monkeypatch.setattr(jw, "_send", lambda text: False)

    assert jw.main() == 1
    state = jw.State.load(jw.STATE_PATH)
    assert state.alerted is False, "an alarm nobody received was not raised"
    assert state.last_reason == ""
    assert "NOT delivered" in capsys.readouterr().out


def test_a_delivered_alarm_latches_once(tmp_path, monkeypatch):
    """THE ANTI-FLOOD LATCH, which this must not weaken."""
    jw = _jw()
    _stale_brain(tmp_path, monkeypatch, jw)
    sent: list[str] = []
    monkeypatch.setattr(jw, "_send", lambda text: sent.append(text) or True)

    jw.main()
    jw.main()
    jw.main()
    assert len(sent) == 1, "a delivered alarm speaks once, not every day"
    assert jw.State.load(jw.STATE_PATH).alerted is True


def test_an_undelivered_alarm_retries_the_next_day(tmp_path, monkeypatch):
    """The cost of the fix, stated: one repeat per day while delivery is
    broken. Daily is not a flood, and silence is not an option."""
    jw = _jw()
    _stale_brain(tmp_path, monkeypatch, jw)
    tries: list[str] = []
    monkeypatch.setattr(jw, "_send",
                        lambda text: tries.append(text) or False)

    jw.main()
    jw.main()
    assert len(tries) == 2


def test_the_undelivered_alarm_is_still_written_to_the_log(tmp_path,
                                                           monkeypatch,
                                                           capsys):
    """2026-10-09 the audit failed and left NO EVIDENCE AT ALL. Whatever
    happens to Telegram, the reason must be readable afterwards."""
    jw = _jw()
    _stale_brain(tmp_path, monkeypatch, jw)
    monkeypatch.setattr(jw, "_send", lambda text: False)
    jw.main()
    out = capsys.readouterr().out
    assert "not evolving" in out.lower() or "snapshot" in out.lower()


# ================================================================= 4. the gap
def test_the_retirement_reason_states_the_real_gap():
    """It used to say 'for two consecutive audits'. On 2026-12-04 the two
    newest snapshots were 21 days apart with two unmeasured Fridays between
    them. The readings were sound; the word 'consecutive' implied a cadence
    that had not happened."""
    from bots.autonomous import evolution

    src = (ROOT / "src" / "bots" / "autonomous" / "evolution.py").read_text(
        encoding="utf-8")
    assert "for two consecutive \"\n" not in src
    assert "days apart" in src
    assert evolution._snapshot_gap_days(
        {"date": "2026-12-04"}, {"date": "2026-11-13"}) == 21
    assert evolution._snapshot_gap_days({"date": "2026-12-04"}, None) is None
    assert evolution._snapshot_gap_days(
        {"date": "nonsense"}, {"date": "2026-11-13"}) is None


def test_the_evidence_window_has_no_ceiling_and_must_not_grow_one():
    """READ THIS BEFORE "FIXING" IT. A ceiling looks like the obvious guard
    and is backwards.

    The audit measures `LOOKBACK_DAYS = 105`. Two snapshots 7 days apart share
    98 of those days; two 21 days apart share 84. A WIDER gap is therefore
    MORE independent evidence, not less. The floor exists because two readings
    days apart are the same tape measured twice; there is no symmetric hazard
    at the other end, and capping it would freeze retirement for ever after a
    single missed Friday — which is the failure this whole file is about.

    I nearly shipped that ceiling on 2026-12-04 and caught it by checking
    LOOKBACK_DAYS. The honest fix was the sentence, not the statistics.
    """
    from bots.autonomous import evolution
    import weekly_audit

    assert weekly_audit.LOOKBACK_DAYS == 105
    far = {"date": "2026-12-04", "geometry": "g"}
    old = {"date": "2026-11-13", "geometry": "g"}
    assert evolution._far_enough_apart(far, old) is True, (
        "a three-week gap is still distinct evidence; see the docstring")
    near = {"date": "2026-12-04", "geometry": "g"}
    next_day = {"date": "2026-12-03", "geometry": "g"}
    assert evolution._far_enough_apart(near, next_day) is False
    assert evolution.MIN_DAYS_BETWEEN_SNAPSHOTS == 5


def test_no_risk_constant_moved():
    """This task made the MEASURING more reliable. It changed nothing about
    what Hokage is allowed to do with money."""
    from bots.autonomous import evolution

    assert evolution.RETIRE_T == 0.0
    assert evolution.CONSECUTIVE_WEEKS_TO_ARCHIVE == 2
    assert evolution.MAX_ARCHIVES_PER_RUN == 1
    assert evolution.AUTONOMOUS_ENABLED is True
