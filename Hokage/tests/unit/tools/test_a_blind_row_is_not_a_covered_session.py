"""A journal row is not proof Hokage could see.

Found 2026-12-03, analysing the previous sessions. The commander did not log
in on 12-02. Hokage stayed up all day, scanned on schedule, and wrote 52 rows
into `no_trade_decisions` — 48 of them:

    Scan pipeline error for NIFTY: Venue is not connected.

No prices reached him, no setup could form, and no trade was ever possible.
`session_coverage.py` counts rows in that table, with
MIN_DECISIONS_FOR_A_FULL_SESSION = 20, so it was about to score that day as a
FULL COVERED SESSION on the strength of 48 outage records.

That is the warning in the tool's own docstring arriving from the other side:
the no-trade journal is the uptime proxy, so padding it forges coverage. The
index league writes a journal row when a scan dies on the broker session; the
MCX league writes none and logs ARENA BLACKOUT instead. One league inflates
the proxy, the other does not, and the reader handled neither.

Measured over the archive on the day of the fix: 655 of 6,182 journal rows are
blindness, and five days change classification once they stop counting.
2026-07-27 (27 rows, all blind) and 2026-09-21 (9 rows, all blind) had been
scored as sessions Hokage was present for.

WHY IT MATTERS MORE THAN THE PERCENTAGE. The go-live gate is a count of
sessions as much as a count of setups, and every cell's sample size is
denominated in sessions. A forged session inflates the denominator of the
whole measurement programme.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import pathlib
import sqlite3
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
TOOL = ROOT / "tools" / "ops" / "session_coverage.py"


def _load(monkeypatch, brain: pathlib.Path):
    """Import the tool with `brain_root` pointed at a temp brain."""
    sys.path.insert(0, str(ROOT / "src"))
    from hokage.memory import resolver

    monkeypatch.setattr(resolver, "brain_root", lambda: brain)
    spec = importlib.util.spec_from_file_location("session_coverage_t", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "brain_root", lambda: brain)
    return mod


#: Verbatim from the journal on 2026-12-02.
BLIND_ROW = '["Scan pipeline error for NIFTY: Venue is not connected."]'
#: Verbatim from the same table, a real decision against real prices.
SIGHTED_ROW = ('["EntrySignal: MacroBreakout: MacroBreakout: price 26104.00 '
               'still inside 25966.00-26192.80 range."]')


def _brain(tmp_path, journal: dict[str, list[str]],
           candle_days: list[str]) -> pathlib.Path:
    """A brain holding just enough to answer the coverage question."""
    brain = tmp_path / "brain"
    brain.mkdir()
    hk = sqlite3.connect(brain / "hokage.db")
    hk.execute("CREATE TABLE no_trade_decisions (asset TEXT, timestamp TEXT, "
               "decision TEXT, confidence REAL, reasons TEXT, "
               "invalidated_setups TEXT, next_review_time TEXT)")
    for day, rows in journal.items():
        for i, reasons in enumerate(rows):
            hk.execute("INSERT INTO no_trade_decisions "
                       "(asset,timestamp,decision,reasons) VALUES (?,?,?,?)",
                       ("NIFTY", f"{day}T{4 + i // 60:02d}:{i % 60:02d}:00",
                        "NO_TRADE", reasons))
    hk.commit()
    hk.close()

    cd = sqlite3.connect(brain / "candles.db")
    cd.execute("CREATE TABLE candles (symbol TEXT, ts TEXT, contract TEXT, "
               "open REAL, high REAL, low REAL, close REAL, volume REAL)")
    for day in candle_days:
        cd.execute("INSERT INTO candles (symbol, ts, close) VALUES (?,?,?)",
                   ("NIFTY", f"{day} 09:15:00", 26000.0))
    cd.commit()
    cd.close()
    return brain


# ============================================================ the predicate
def test_the_outage_causes_are_the_ones_actually_observed(monkeypatch, tmp_path):
    """Grounded in the table, not in a guess at what an outage looks like.
    Each of these was read off `no_trade_decisions` on the day of the fix."""
    mod = _load(monkeypatch, _brain(tmp_path, {}, []))
    for reason in (
        '["Scan pipeline error for NIFTY: Venue is not connected."]',
        '["Scan pipeline error for SENSEX: HTTPSConnectionPool(host=\'api.'
        'kite.trade\', port=443): Max retries exceeded"]',
        '["Scan pipeline error for NIFTY: Incorrect `api_key` or '
        '`access_token`."]',
        '["Scan pipeline error for NIFTY: Request failed (kt-common)."]',
    ):
        assert mod.is_blind(reason), reason


def test_a_real_refusal_is_not_blindness(monkeypatch, tmp_path):
    """THE OTHER DIRECTION, and the one that would do damage. Over-matching
    here would erase genuine sessions from the record."""
    mod = _load(monkeypatch, _brain(tmp_path, {}, []))
    for reason in (
        SIGHTED_ROW,
        '["EntrySignal: SessionShift: SessionShift: outside the 17:00-18:30 '
        'IST US-overlap window (clock 16:45)."]',
        '["EntrySignal: SessionShift: SessionShift: long side is not scoped '
        'on GOLDM - it measured negative there."]',
        '["VolumeEngine: FAKE_BREAKOUT: Volume ratio 0.853x < required '
        '1.100x (breakout entry)."]',
        '["Opening Bell Observation Protocol: Prohibited from executing '
        'entry orders until 09:30 IST."]',
        '["MCX entry window is not open yet: 00:00 IST is outside '
        '09:30-22:30."]',
        '["Re-entry cooldown: SENSEX exited 12m ago."]',
    ):
        assert not mod.is_blind(reason), reason


def test_an_empty_reason_is_not_blindness(monkeypatch, tmp_path):
    """A row with no reason recorded is a different defect. Counting it as an
    outage would hide that one inside this one."""
    mod = _load(monkeypatch, _brain(tmp_path, {}, []))
    assert not mod.is_blind(None)
    assert not mod.is_blind("")


# ====================================================== the day that forged it
def test_the_12_02_shape_is_no_longer_a_covered_session(monkeypatch, tmp_path):
    """THE DEFECT. 48 outage rows and 4 real ones, which is over the
    20-decision bar on raw rows and far under it on sighted ones.

    AMENDED 2026-12-07. This test originally ended
    `assert out["blind"] == 0, "it saw 4 real prices, so it is partial not
    blind"` - the unanimity rule, asserted deliberately. That was the wrong
    call and the file says why three tests further down: the buckets exist
    because the fixes differ, and BLIND is a login. On 12-02 the commander
    did not log in; seeing 4 prices out of 52 does not make the fix "boot
    earlier". `partial` describes how much evidence a day produced, which is
    a true sentence pointing at the wrong cause. The bucket now follows
    dominance - see test_a_mostly_blind_day_is_a_blind_day.py. What this test
    was built to prove is untouched and still asserted first: 48 outage rows
    must not buy a covered session.
    """
    day = "2026-12-02"
    brain = _brain(tmp_path,
                   {day: [BLIND_ROW] * 48 + [SIGHTED_ROW] * 4},
                   [day])
    mod = _load(monkeypatch, brain)
    out = mod.coverage(dt.date(2026, 12, 1), dt.date(2026, 12, 3))
    assert out["covered"] == 0, "48 outage rows must not buy a covered session"
    assert out["blind"] == 1, "48 blind rows against 4 sighted is a blind day"
    assert out["partial"] == 0


def test_a_wholly_blind_day_is_blind_not_covered(monkeypatch, tmp_path):
    """2026-07-27's shape: 27 rows, every one an outage, scored as recorded."""
    day = "2026-07-27"
    mod = _load(monkeypatch, _brain(tmp_path, {day: [BLIND_ROW] * 27}, [day]))
    out = mod.coverage(dt.date(2026, 7, 26), dt.date(2026, 7, 28))
    assert out["blind"] == 1
    assert out["blind_days"] == [dt.date(2026, 7, 27)]
    assert out["covered"] == 0 and out["partial"] == 0


def test_blind_is_not_missed(monkeypatch, tmp_path):
    """They have different fixes. MISSED is a process or a machine that went
    away; BLIND is a login. Averaging them would point the commander at the
    wrong one."""
    mod = _load(monkeypatch, _brain(
        tmp_path,
        {"2026-12-02": [BLIND_ROW] * 30},
        ["2026-12-01", "2026-12-02"]))
    out = mod.coverage(dt.date(2026, 12, 1), dt.date(2026, 12, 2))
    assert out["blind"] == 1 and out["missed"] == 1
    assert out["missed_days"] == [dt.date(2026, 12, 1)]
    assert out["blind_days"] == [dt.date(2026, 12, 2)]


def test_a_good_session_is_untouched(monkeypatch, tmp_path):
    """THE REGRESSION GUARD. 2026-12-01 had two blind scans among 111 rows and
    is a real session; this must not take it away."""
    day = "2026-12-01"
    mod = _load(monkeypatch, _brain(
        tmp_path, {day: [BLIND_ROW] * 2 + [SIGHTED_ROW] * 109}, [day]))
    out = mod.coverage(dt.date(2026, 12, 1), dt.date(2026, 12, 1))
    assert out["covered"] == 1
    assert out["blind"] == 0 and out["partial"] == 0


# ======================================================== the evidence-free run
def test_a_blind_day_extends_the_blackout_run(monkeypatch, tmp_path):
    """A blind day gathered no evidence, exactly like a missed one, so a hole
    made of both is one hole. Breaking the run on it would report two short
    gaps where there is one long one."""
    mod = _load(monkeypatch, _brain(
        tmp_path,
        {"2026-12-02": [BLIND_ROW] * 30},
        ["2026-12-01", "2026-12-02", "2026-12-03"]))
    out = mod.coverage(dt.date(2026, 12, 1), dt.date(2026, 12, 3))
    assert out["longest_blackout"] == 3


def test_a_sighted_day_breaks_the_run(monkeypatch, tmp_path):
    mod = _load(monkeypatch, _brain(
        tmp_path,
        {"2026-12-02": [SIGHTED_ROW] * 30},
        ["2026-12-01", "2026-12-02", "2026-12-03"]))
    out = mod.coverage(dt.date(2026, 12, 1), dt.date(2026, 12, 3))
    assert out["longest_blackout"] == 1


# ================================================================== reporting
def test_the_report_names_blind_sessions(monkeypatch, tmp_path, capsys):
    """A number with no days behind it cannot be acted on."""
    day = "2026-12-02"
    mod = _load(monkeypatch, _brain(tmp_path, {day: [BLIND_ROW] * 30}, [day]))
    monkeypatch.setattr(sys, "argv", ["session_coverage.py", "--weeks", "1"])
    monkeypatch.setattr(mod.dt, "date", type(
        "D", (dt.date,), {"today": staticmethod(lambda: dt.date(2026, 12, 3))}))
    mod.main()
    text = capsys.readouterr().out
    assert "BLIND" in text
    assert "2026-12-02" in text
    assert "outage" in text


def test_the_tool_still_measures_and_does_not_alarm():
    """Stated in the docstring and still true. This file reports; the alarm
    for a dead feed is HOKAGE IS BLIND, which already fires from the bot."""
    src = TOOL.read_text(encoding="utf-8")
    body = src.split('"""', 2)[2]
    assert "telegram" not in body.lower()
    assert "CRITICAL" not in body


def test_the_min_decisions_bar_is_unchanged():
    """This task changed WHICH rows count, never HOW MANY are needed. Moving
    both at once would make the before/after impossible to attribute."""
    src = TOOL.read_text(encoding="utf-8")
    assert "MIN_DECISIONS_FOR_A_FULL_SESSION = 20" in src


def test_sessions_still_come_from_the_archive(monkeypatch, tmp_path):
    """A day the candle archive does not know about is not a day Hokage
    missed, however many rows the journal holds for it."""
    mod = _load(monkeypatch, _brain(
        tmp_path, {"2026-12-02": [SIGHTED_ROW] * 30}, []))
    out = mod.coverage(dt.date(2026, 12, 1), dt.date(2026, 12, 3))
    assert out == {"sessions": 0}
