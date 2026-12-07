"""One sighted row out of fifty-two relabelled an outage as thin evidence.

The BLIND bucket exists because the fix differs from MISSED: a missed session
is a process or a machine, a blind session is a login. Its first cut asked for
`sighted == 0` - a unanimity test - so a session that managed four sighted
scans out of fifty-two fell through to `partial`, which is a statement about
how MUCH evidence a day produced and says nothing about why there was none.

Measured 2026-12-07 over the whole archive, 125 sessions:

    2026-09-04    3 sighted of 33    91% blind    partial -> BLIND
    2026-11-05    3 sighted of 75    96% blind    partial -> BLIND
    2026-12-02    4 sighted of 52    92% blind    partial -> BLIND

`covered` does not move - 50 sessions either way - so this changes no coverage
percentage. What it changes is the stated cause on three days, and the
blackout run: `dark` is `missed | blind`, so under the old rule each of those
days silently BROKE a run of dark sessions it should have extended.

The dominance test is deliberately `unsighted > sighted` and not a percentage.
A day is blind when blindness outweighed sight, which needs no threshold
anyone has to defend, and it only applies to a day that already failed the
full-session bar - a day with 500 sighted rows and 600 blind ones is a day
that worked.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import pathlib
import sqlite3
import sys

import pytest

ROOT = next(p for p in pathlib.Path(__file__).resolve().parents
            if (p / "pyproject.toml").is_file())
sys.path.insert(0, str(ROOT / "src"))

_spec = importlib.util.spec_from_file_location(
    "session_coverage", ROOT / "tools" / "ops" / "session_coverage.py"
)
sc = importlib.util.module_from_spec(_spec)
sys.modules["session_coverage"] = sc
_spec.loader.exec_module(sc)

#: Verbatim from the journal row that started this - the row shape matters,
#: because `is_blind` matches the cause anywhere in the reasons JSON.
BLIND_ROW = '["Scan pipeline error for NIFTY: Venue is not connected."]'
SIGHTED_ROW = ('["VolumeEngine: THIN_TAPE: Volume ratio 0.274x < required '
               '0.500x (trend entry)."]')

WINDOW = (dt.date(2026, 9, 21), dt.date(2026, 9, 25))
WEEK = ["2026-09-21", "2026-09-22", "2026-09-23", "2026-09-24", "2026-09-25"]
BLIND_DAY = "2026-09-23"


@pytest.fixture
def brain(tmp_path, monkeypatch):
    monkeypatch.setenv("HOKAGE_BRAIN_ROOT", str(tmp_path))
    return tmp_path


def _archive(brain, days: list[str]) -> None:
    conn = sqlite3.connect(brain / "candles.db")
    conn.execute("CREATE TABLE IF NOT EXISTS candles (symbol TEXT, ts TEXT, "
                 "contract TEXT, open REAL, high REAL, low REAL, close REAL, "
                 "volume REAL, PRIMARY KEY (symbol, ts))")
    conn.executemany(
        "INSERT OR IGNORE INTO candles VALUES (?,?,?,?,?,?,?,?)",
        [(sc.SESSION_SYMBOL, f"{d} 09:15:00", "SPOT", 1, 1, 1, 1, 0)
         for d in days])
    conn.commit()
    conn.close()


def _journal(brain, per_day: dict[str, tuple[int, int]]) -> None:
    """per_day maps a day to (sighted rows, blind rows)."""
    conn = sqlite3.connect(brain / "hokage.db")
    conn.execute("CREATE TABLE IF NOT EXISTS no_trade_decisions (asset TEXT, "
                 "timestamp TEXT, decision TEXT, confidence REAL, "
                 "reasons TEXT)")
    rows = []
    for day, (sighted, blind) in per_day.items():
        for i in range(sighted + blind):
            rows.append(("NIFTY", f"{day}T0{4 + i % 5}:{i % 60:02d}:00+00:00",
                         "NO_TRADE", 0.0,
                         SIGHTED_ROW if i < sighted else BLIND_ROW))
    conn.executemany("INSERT INTO no_trade_decisions VALUES (?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def _run(brain, per_day):
    _archive(brain, WEEK)
    _journal(brain, per_day)
    return sc.coverage(*WINDOW)


# ======================================================== the regression
def test_a_day_that_is_mostly_blind_is_BLIND_not_partial(brain):
    """12-02 to the row: 4 sighted, 48 blind."""
    out = _run(brain, {d: (50, 0) for d in WEEK} | {BLIND_DAY: (4, 48)})
    assert out["blind"] == 1, "a 92%-blind session was not called blind"
    assert out["partial"] == 0
    assert out["blind_days"] == [dt.date.fromisoformat(BLIND_DAY)]


def test_a_genuinely_thin_day_is_still_partial(brain):
    """The control, and the reason this is not just a renamed bucket.

    Four sighted rows and nothing blind is a process that booted late. The
    fix is the process, not a login, so it must not be called blind.
    """
    out = _run(brain, {d: (50, 0) for d in WEEK} | {BLIND_DAY: (4, 0)})
    assert out["partial"] == 1
    assert out["blind"] == 0, "a late boot is not an outage"


def test_an_entirely_blind_day_is_still_blind(brain):
    """The original rule's case has to keep working."""
    out = _run(brain, {d: (50, 0) for d in WEEK} | {BLIND_DAY: (0, 48)})
    assert out["blind"] == 1
    assert out["partial"] == 0


def test_a_full_session_is_never_demoted_by_its_outages(brain):
    """A day with plenty of sight is a day that worked.

    The dominance test is guarded by the full-session bar on purpose: 50
    sighted scans is a working session even if the line also dropped 60
    times, and reclassifying it would make every flaky-wifi day a blind one.
    """
    out = _run(brain, {d: (50, 0) for d in WEEK} | {BLIND_DAY: (50, 60)})
    assert out["covered"] == 5
    assert out["blind"] == 0
    assert out["partial"] == 0


def test_an_even_split_is_not_dominant(brain):
    """`unsighted > sighted`, strictly. A tie is not a dominated day, and
    picking the stricter side of the boundary keeps the bucket honest."""
    out = _run(brain, {d: (50, 0) for d in WEEK} | {BLIND_DAY: (6, 6)})
    assert out["partial"] == 1
    assert out["blind"] == 0


def test_one_more_blind_row_than_sighted_tips_it(brain):
    """The other side of the same boundary."""
    out = _run(brain, {d: (50, 0) for d in WEEK} | {BLIND_DAY: (6, 7)})
    assert out["blind"] == 1
    assert out["partial"] == 0


# ============================================ what the bucket is FOR
def test_a_mostly_blind_day_extends_a_blackout_run(brain):
    """This is the consequence that matters more than the label.

    `dark` is `missed | blind`. Under the unanimity rule a mostly-blind day
    sat in `partial`, which is not dark, so it BROKE the run of dark sessions
    around it - and the longest-blackout line is how a two-week hole gets
    noticed at all. Here: Mon missed, Tue mostly blind, Wed missed. That is
    one run of three, not two runs of one.
    """
    _archive(brain, WEEK)
    _journal(brain, {"2026-09-21": (50, 0),
                     "2026-09-23": (3, 40),
                     "2026-09-25": (50, 0)})
    out = sc.coverage(*WINDOW)
    assert out["longest_blackout"] == 3, (
        "a mostly-blind day between two missed days broke the run")
    assert out["blackout_days"] == [dt.date(2026, 9, 22),
                                    dt.date(2026, 9, 23),
                                    dt.date(2026, 9, 24)]


def test_the_legend_no_longer_claims_every_row_was_an_outage(
        brain, capsys, monkeypatch):
    """The printed line is read by the commander and has to be true.

    "every row was a broker/line outage" stopped being true the moment the
    bucket accepted a dominated day.
    """
    _run(brain, {d: (50, 0) for d in WEEK} | {BLIND_DAY: (4, 48)})
    # `main` reads sys.argv, which under pytest holds pytest's own arguments.
    # The window has to be wide enough to reach the fixture's September week.
    monkeypatch.setattr(sys, "argv", ["session_coverage", "--weeks", "26"])
    sc.main()
    text = capsys.readouterr().out
    assert "every row was a broker/line outage" not in text
    assert "no prices reached him" not in text, (
        "the day-list label also overstated it")
    assert "BLIND" in text
