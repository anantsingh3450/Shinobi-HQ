"""Winning an asset is not holding it, and the archive could not tell them apart.

`mark_filled`'s own docstring has said since it was written:

    WINNING IS NOT FILLING. A winner still faces the bias veto, the
    correlation cap, the IV guard and affordability — on 2026-10-26 the gas
    winner was blocked by "underlying tape is MIXED" after winning.

It was right, and nothing acted on it. Until 2026-11-30 the function had ONE
caller and that caller only ever passed `True`, so a blocked winner left
`filled` as NULL — which is also what the column means before anyone has
asked. Measured across the commodity league that day:

    3,960 auction rows     333 fired     186 won     24 filled=1
    filled = 0  ..........  ZERO ROWS, EVER

So 162 refusals were invisible, and recovering even one reason meant joining
`no_trade_decisions` on timestamps and grepping prose for "MIXED". The answer
turned out to be the CE/PE direction gate, 125 times on gas — which the table
sitting closest to the question could not say.

ELEVEN BRANCHES sit between winning and holding: the conduct/bias veto, no
live price, the correlation cap, a missing ATR, the daily churn cap, two
options-routing refusals, an exhausted war chest, and three order failures.
Every one of them already had its reason as a string, for the log. None of
them reached the archive.

ABSENT IS NOT FALSE, which is the whole lesson: NULL meant "not asked" and was
being read as "not filled". A refusal is now stamped with `filled = 0` and the
branch's own words.
"""
from __future__ import annotations

import ast
import pathlib
import sqlite3

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
BOT = ROOT / "src" / "bots" / "autonomous" / "autonomous_bot.py"

T0 = "2026-11-30T17:05:00+05:30"
SID = "strat-sessionshift-mcx-v1"


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """The archive pointed at a throwaway brain."""
    from hokage.memory import signal_archive

    monkeypatch.setattr(signal_archive, "db_path",
                        lambda: tmp_path / "candles.db")
    with signal_archive.connect() as conn:
        conn.execute(
            "INSERT INTO auction_signals (scanned_at, day, symbol, "
            "strategy_id, fired, won) VALUES (?,?,?,?,?,?)",
            (T0, "2026-11-30", "GOLDM", SID, 1, 1))
    return signal_archive


def _row(archive, column="block_reason"):
    with archive.connect() as conn:
        return conn.execute(
            f"SELECT filled, {column} FROM auction_signals "
            "WHERE scanned_at = ?", (T0,)).fetchone()


# ===================================================== the refusal is recorded
def test_a_refusal_is_zero_and_not_null(archive):
    """THE DEFECT. NULL is what the column says before anyone asks, so a
    refusal stored as NULL is indistinguishable from an unanswered row."""
    assert archive.mark_filled("GOLDM", SID, T0, False, "conduct: tape MIXED")
    filled, _ = _row(archive)
    assert filled == 0
    assert filled is not None


def test_the_reason_is_kept(archive):
    archive.mark_filled("GOLDM", SID, T0, False,
                        "conduct: underlying tape is MIXED")
    _, reason = _row(archive)
    assert reason == "conduct: underlying tape is MIXED"


def test_a_fill_carries_no_block_reason(archive):
    """A filled row has nothing to explain, and storing prose on it would
    make `block_reason IS NOT NULL` useless as a filter."""
    archive.mark_filled("GOLDM", SID, T0, True, "ignored")
    filled, reason = _row(archive)
    assert filled == 1
    assert reason is None


def test_a_refusal_with_no_reason_is_still_recorded(archive):
    """The stamp matters more than the prose. A caller that has no words must
    not be the reason the refusal goes unrecorded."""
    archive.mark_filled("GOLDM", SID, T0, False)
    filled, reason = _row(archive)
    assert filled == 0
    assert reason is None


def test_a_very_long_reason_is_truncated(archive):
    archive.mark_filled("GOLDM", SID, T0, False, "x" * 5000)
    _, reason = _row(archive)
    assert len(reason) == 400


def test_a_later_fill_overwrites_an_earlier_refusal(archive):
    """Order failures retry. The last word on a scan is the true one."""
    archive.mark_filled("GOLDM", SID, T0, False, "order returned None")
    archive.mark_filled("GOLDM", SID, T0, True)
    filled, reason = _row(archive)
    assert filled == 1 and reason is None


def test_an_unknown_row_is_not_invented(archive):
    """mark_filled UPDATEs; it must never create a row for a scan that was
    never archived, or the table grows rows with no signal behind them."""
    assert archive.mark_filled("SILVERM", SID, T0, False, "nope") is False
    with archive.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM auction_signals").fetchone()[0] == 1


# ================================================== the column reaches old brains
def test_the_column_is_added_to_a_table_that_already_exists(tmp_path,
                                                            monkeypatch):
    """CREATE TABLE IF NOT EXISTS does nothing to an existing table, so a new
    column has to be migrated or every brain already in service keeps writing
    the old shape and the lab reads NULLs for ever."""
    from hokage.memory import signal_archive

    path = tmp_path / "candles.db"
    monkeypatch.setattr(signal_archive, "db_path", lambda: path)

    # A pre-2026-11-30 table: everything except block_reason.
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE auction_signals (scanned_at TEXT NOT NULL, day TEXT "
        "NOT NULL, symbol TEXT NOT NULL, strategy_id TEXT NOT NULL, "
        "module_id TEXT, fired INTEGER NOT NULL, direction TEXT, "
        "confidence REAL, won INTEGER NOT NULL, filled INTEGER, "
        "underlying REAL, reason TEXT, option_symbol TEXT, "
        "option_premium REAL, PRIMARY KEY (scanned_at, symbol, strategy_id))")
    conn.execute(
        "INSERT INTO auction_signals (scanned_at, day, symbol, strategy_id, "
        "fired, won) VALUES (?,?,?,?,?,?)",
        (T0, "2026-11-30", "GOLDM", SID, 1, 1))
    conn.commit()
    conn.close()

    assert signal_archive.mark_filled("GOLDM", SID, T0, False, "migrated")
    with signal_archive.connect() as c:
        got = c.execute("SELECT filled, block_reason FROM auction_signals "
                        "WHERE scanned_at = ?", (T0,)).fetchone()
    assert got == (0, "migrated")


def test_block_reason_is_on_the_migration_list():
    """Belt and braces: it is in SCHEMA for a fresh brain and in
    _ADDED_COLUMNS for an existing one. Only the second is easy to forget."""
    from hokage.memory import signal_archive

    assert "block_reason" in signal_archive.SCHEMA
    assert any(name == "block_reason"
               for name, _ in signal_archive._ADDED_COLUMNS)


# ======================================= instrumentation never breaks trading
def test_the_stamp_swallows_its_own_failures(monkeypatch):
    """A missing archive row costs a measurement. An exception on this path
    would cost the exit that follows it."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot
    from hokage.memory import signal_archive

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk is gone")

    monkeypatch.setattr(signal_archive, "mark_filled", boom)
    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    bot._stamp_not_filled("GOLDM", SID, T0, "whatever")      # must not raise


@pytest.mark.parametrize("stamp,sid", [(None, SID), (T0, None), (None, None)])
def test_nothing_is_stamped_without_a_scan_to_stamp(monkeypatch, stamp, sid):
    """No scan stamp means no archived row to update, and a winner with no
    strategy id is not a winner. Writing either would be fiction."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot
    from hokage.memory import signal_archive

    called = []
    monkeypatch.setattr(signal_archive, "mark_filled",
                        lambda *a, **k: called.append(a))
    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    bot._stamp_not_filled("GOLDM", sid, stamp, "reason")
    assert called == []


# ============================================ no new silent refusal may appear
def _mcx_scan() -> ast.FunctionDef:
    tree = ast.parse(BOT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and \
                node.name == "_scan_and_enter_mcx_opportunities":
            return node
    raise AssertionError("the MCX scan function moved")


def _stamp_line(fn: ast.FunctionDef) -> int:
    """The line the scan is archived on. Only refusals AFTER this point have
    a row to stamp; the gates before it (parked asset, window shut) are
    refusals of a scan that was never recorded."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "_scan_stamp" for t in node.targets):
            return node.lineno
    raise AssertionError("_scan_stamp assignment moved")


def test_every_refusal_after_the_archive_write_stamps_itself():
    """THE RAIL. Eleven branches had a reason in hand and dropped it; the
    twelfth would too. For each block that bails out with `continue` after
    the scan is archived, that same block must stamp the non-fill — so
    adding a new gate cannot quietly restore the blind spot."""
    fn = _mcx_scan()
    after = _stamp_line(fn)

    def stamps(body) -> bool:
        return any(
            isinstance(n, ast.Call)
            and getattr(n.func, "attr", "") == "_stamp_not_filled"
            for stmt in body for n in ast.walk(stmt))

    offenders = []
    for node in ast.walk(fn):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        for stmt in body:
            if isinstance(stmt, ast.Continue) and stmt.lineno > after:
                if not stamps(body):
                    offenders.append(stmt.lineno)

    assert not offenders, (
        "these bail out of an archived scan without recording why: "
        f"{sorted(offenders)} in autonomous_bot.py")


def test_the_rail_has_something_to_check():
    """A rail that found no branches would pass for ever on an empty sweep."""
    fn = _mcx_scan()
    after = _stamp_line(fn)
    found = [n.lineno for n in ast.walk(fn)
             if isinstance(n, ast.Continue) and n.lineno > after]
    assert len(found) >= 8, f"only {len(found)} refusal paths found"
