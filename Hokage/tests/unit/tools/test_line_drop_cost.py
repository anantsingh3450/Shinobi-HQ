"""Measuring an outage without measuring the complaints about it.

2026-11-14. The commander asked how much market time the network drops had
eaten. Three separate mistakes were made getting to the answer, and each one
produced a number that looked usable:

  1. POOLING THE HOSTS. "The line was down" counted api.telegram.org 12,133,
     api.kite.trade 3,444 and hc-ping.com 27 as one thing. They are three
     different damages - he cannot see the market / he cannot be TOLD / the
     dead-man switch cannot check in - and the first run reported mostly the
     wrong one.

  2. COUNTING THE REPORT AS THE EVENT. Hokage's own alert reads "HOKAGE IS
     BLIND - MARKET DATA UNREACHABLE", so every delivery line for it carries
     the word UNREACHABLE and was counted as a fresh failure: 1,711 of them, a
     third of all the minutes measured. Same family as the rail that fired on
     the comment explaining the trap it guarded (2026-11-09) - a matcher that
     reads prose about a fault will find the fault in the prose.

  3. THE WRONG DENOMINATOR. The overlap table ("did a drop land while money
     was on?") was compared against a book loss rate of 22%, which would mean
     a 78% win rate. 292 of the 425 rows in `positions` are tagged PHANTOM
     from the 2026-07-15 reduce-only runaway, and 84 of those carry non-zero
     PnL that the tag itself calls churn rather than trading. Filtering on
     `realized_pnl <> 0` caught 208 of the 292 and left the rest.

The third mistake is the one that matters beyond this tool, because the same
contaminated population had already been quoted in a decision.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

_spec = importlib.util.spec_from_file_location(
    "line_drop_cost", ROOT / "tools" / "ops" / "line_drop_cost.py"
)
ldc = importlib.util.module_from_spec(_spec)
sys.modules["line_drop_cost"] = ldc
_spec.loader.exec_module(ldc)

KITE = "api.kite.trade"

DNS_KITE = (
    "2026-11-14 12:36:48,027 [WARNING] Hokage.KiteConnection: Zerodha is "
    "UNREACHABLE and the session is not the problem: HTTPSConnectionPool("
    "host='api.kite.trade', port=443): Max retries exceeded with url: "
    "/user/profile (Caused by NameResolutionError(\"HTTPSConnection("
    "host='api.kite.trade', port=443): Failed to resolve 'api.kite.trade' "
    "([Errno 11001] getaddrinfo failed)\"))")

DNS_TELEGRAM = (
    "2026-11-14 12:36:50,100 [WARNING] Hokage.TelegramBot: HTTPSConnectionPool"
    "(host='api.telegram.org', port=443): Max retries exceeded (Caused by "
    "NameResolutionError(\"Failed to resolve 'api.telegram.org' "
    "([Errno 11001] getaddrinfo failed)\"))")

#: The trap. A DELIVERY REPORT for the blind-feed alert, whose own text
#: contains the word the matcher looks for.
REPORT = (
    "2026-11-14 12:37:01,000 [INFO] Hokage.TelegramBot: Telegram NOT SENT: "
    "⚠️ *HOKAGE IS BLIND - MARKET DATA UNREACHABLE* ⚠️ "
    "The Kite feed has not answered for 3 polls.")

#: An auth failure. Before 2026-11-13 these arrived labelled "Network Error",
#: which is the defect that week fixed - so they are excluded on their text.
AUTH_LINE = (
    "2026-11-14 05:06:00,000 [WARNING] Hokage.MarketDataWatchdog: Kite API "
    "Network Error fetching NSE:NIFTY 50. Retrying in 2s... (Incorrect "
    "`api_key` or `access_token`.)")

#: A Kite failure that names no host - ('Connection aborted.', ...) does this.
NO_HOST_KITE = (
    "2026-11-04 12:05:00,000 [WARNING] Hokage.MarketDataWatchdog: Kite API "
    "Network Error fetching NSE:NIFTY 50. Retrying in 1s... "
    "(('Connection aborted.', ConnectionResetError(10054, 'reset')))")


@pytest.fixture
def logs(tmp_path, monkeypatch):
    """A logs/ directory the module reads instead of the real one."""
    monkeypatch.setattr(ldc, "LOGS", tmp_path)

    def write(*lines: str) -> None:
        (tmp_path / "hokage_1_err.log").write_text(
            "\n".join(lines), encoding="utf-8")

    return write


# ======================================================= host attribution
def test_each_host_is_counted_separately(logs):
    logs(DNS_KITE, DNS_TELEGRAM)
    found = ldc.failing_minutes(None)
    assert set(found) == {KITE, "api.telegram.org"}
    assert sum(len(v) for v in found[KITE].values()) == 1
    assert sum(len(v) for v in found["api.telegram.org"].values()) == 1


def test_telegram_being_down_is_not_market_blindness():
    """He cannot be TOLD is not he cannot SEE. Pooling them was the first
    mistake, and it put two thirds of the minutes in the wrong column."""
    assert ldc.MARKET_HOST == KITE


def test_a_kite_failure_with_no_host_is_attributed_by_its_logger(logs):
    logs(NO_HOST_KITE)
    found = ldc.failing_minutes(None)
    assert set(found) == {KITE}


def test_an_unknown_logger_with_no_host_is_not_guessed(logs):
    logs("2026-11-04 12:05:00,000 [WARNING] Hokage.ResearchIntel: "
         "Failed to fetch RSS: <urlopen error getaddrinfo failed>")
    found = ldc.failing_minutes(None)
    assert set(found) == {""}, "an unknown host must get its own bucket"


# ============================================ the report is not the event
def test_a_delivery_report_is_not_an_outage(logs):
    """THE TRAP. The alert's own text says UNREACHABLE, so counting lines that
    mention it counts Hokage complaining, not the network failing."""
    logs(REPORT)
    assert ldc.failing_minutes(None) == {}


def test_the_report_does_not_inflate_a_real_outage(logs):
    logs(DNS_KITE, REPORT, REPORT, REPORT)
    found = ldc.failing_minutes(None)
    assert sum(len(v) for v in found[KITE].values()) == 1


@pytest.mark.parametrize("phrase", [
    "Telegram NOT SENT", "Telegram sent", "Dropping a deferred",
    "Deferred Telegram queue is full",
])
def test_every_delivery_phrasing_is_rejected(logs, phrase):
    logs(f"2026-11-14 12:00:00,000 [INFO] Hokage.TelegramBot: {phrase}: "
         f"MARKET DATA UNREACHABLE getaddrinfo failed")
    assert ldc.failing_minutes(None) == {}


# ====================================================== auth is not transport
def test_an_expired_token_is_not_a_line_drop(logs):
    logs(AUTH_LINE)
    assert ldc.failing_minutes(None) == {}


def test_an_auth_failure_wrapped_in_a_connection_error_is_still_auth(logs):
    logs("2026-11-14 05:06:00,000 [WARNING] Hokage.KiteConnection: "
         "HTTPSConnectionPool(host='api.kite.trade'): Max retries exceeded "
         "(Caused by TokenException('Incorrect `api_key` or `access_token`.'))")
    assert ldc.failing_minutes(None) == {}


# ============================================================ minutes, not lines
def test_a_retry_burst_is_one_minute(logs):
    """One dropped poll writes three retry lines plus the watchdog's own.
    Counting lines counts the retry loop."""
    logs(DNS_KITE, DNS_KITE.replace("12:36:48", "12:36:49"),
         DNS_KITE.replace("12:36:48", "12:36:55"))
    found = ldc.failing_minutes(None)
    assert sum(len(v) for v in found[KITE].values()) == 1


def test_two_different_minutes_are_two_minutes(logs):
    logs(DNS_KITE, DNS_KITE.replace("12:36:48", "12:37:48"))
    found = ldc.failing_minutes(None)
    assert sum(len(v) for v in found[KITE].values()) == 2


# ================================================================= clustering
def test_minutes_within_a_poll_interval_are_one_outage():
    base = dt.datetime(2026, 11, 14, 12, 36)
    minutes = {base, base + dt.timedelta(minutes=10),
               base + dt.timedelta(minutes=20)}
    runs = ldc.cluster(minutes)
    assert len(runs) == 1
    assert runs[0] == (base, base + dt.timedelta(minutes=20))


def test_a_longer_gap_is_two_outages():
    base = dt.datetime(2026, 11, 14, 12, 36)
    runs = ldc.cluster({base, base + dt.timedelta(minutes=11)})
    assert len(runs) == 2


def test_a_single_failing_minute_is_not_stretched():
    base = dt.datetime(2026, 11, 14, 12, 36)
    assert ldc.cluster({base}) == [(base, base)]


# ============================================================= market overlap
def test_an_overnight_outage_costs_no_market_time():
    start = dt.datetime(2026, 11, 12, 6, 30)
    end = dt.datetime(2026, 11, 12, 7, 41)
    assert ldc.overlap(start, end, ldc.MCX) == 0
    assert ldc.overlap(start, end, ldc.NSE) == 0


def test_an_outage_at_the_open_costs_all_of_it():
    start = dt.datetime(2026, 11, 5, 9, 0)
    end = dt.datetime(2026, 11, 5, 9, 32)
    assert ldc.overlap(start, end, ldc.MCX) == 33
    # NSE equity options do not open until 09:15.
    assert ldc.overlap(start, end, ldc.NSE) == 18


def test_an_outage_straddling_the_close_is_clipped():
    start = dt.datetime(2026, 11, 5, 15, 20)
    end = dt.datetime(2026, 11, 5, 16, 30)
    assert ldc.overlap(start, end, ldc.NSE) == 11


# ====================================================== the right denominator
def _db(tmp_path, rows):
    path = tmp_path / "hokage.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE positions (market TEXT, opened_at TEXT, "
                "closed_at TEXT, realized_pnl REAL, failure_reason TEXT)")
    con.executemany("INSERT INTO positions VALUES (?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


PHANTOM = ("PHANTOM: minted by the 2026-07-15 reduce-only exit runaway; "
           "closed at entry so it contributes no PnL.")
CHURN = ("PHANTOM: closed leg of the 2026-07-15 exit runaway; PnL is churn "
         "between phantom positions, not trading.")


def test_phantom_rows_are_excluded(tmp_path, monkeypatch):
    monkeypatch.setattr(ldc, "DB", _db(tmp_path, [
        ("NIFTY26NOV", "2026-11-01 05:00:00", "2026-11-01 06:00:00",
         -500.0, None),
        ("NIFTY26JUL", "2026-07-15 05:00:00", "2026-07-15 05:01:00",
         0.0, PHANTOM),
    ]))
    assert len(ldc.open_positions()) == 1


def test_a_phantom_that_carries_pnl_is_still_a_phantom(tmp_path, monkeypatch):
    """THE THIRD MISTAKE. 84 of the 292 phantom rows carry non-zero PnL -
    +26,770 of churn - so filtering on `realized_pnl <> 0` leaves them in and
    they are the ones that distort a gross figure. The TAG is the filter."""
    monkeypatch.setattr(ldc, "DB", _db(tmp_path, [
        ("NIFTY26NOV", "2026-11-01 05:00:00", "2026-11-01 06:00:00",
         -500.0, None),
        ("NIFTY26JUL", "2026-07-15 05:00:00", "2026-07-15 05:01:00",
         18000.0, CHURN),
    ]))
    rows = ldc.open_positions()
    assert len(rows) == 1
    assert rows[0][3] == -500.0, "the churn must not reach a gross total"


def test_the_loss_rate_is_computed_on_real_rows_only(tmp_path, monkeypatch):
    monkeypatch.setattr(ldc, "DB", _db(tmp_path, [
        ("A", "2026-11-01 05:00:00", "2026-11-01 06:00:00", -100.0, None),
        ("B", "2026-11-01 05:00:00", "2026-11-01 06:00:00", +100.0, None),
        ("C", "2026-07-15 05:00:00", "2026-07-15 05:01:00", 0.0, PHANTOM),
        ("D", "2026-07-15 05:00:00", "2026-07-15 05:01:00", 0.0, PHANTOM),
        ("E", "2026-07-15 05:00:00", "2026-07-15 05:01:00", 0.0, PHANTOM),
    ]))
    assert ldc.position_loss_rate() == pytest.approx(50.0)


def test_utc_is_shifted_to_ist(tmp_path, monkeypatch):
    """The DB stores UTC and the log is IST. Without the shift every overlap
    below is five and a half hours wrong, and silently."""
    monkeypatch.setattr(ldc, "DB", _db(tmp_path, [
        ("A", "2026-11-01 05:00:00", "2026-11-01 06:00:00", -100.0, None),
    ]))
    opened, closed, _, _ = ldc.open_positions()[0]
    assert (opened.hour, opened.minute) == (10, 30)
    assert (closed.hour, closed.minute) == (11, 30)


def test_an_offset_aware_timestamp_does_not_crash_the_comparison(tmp_path,
                                                                 monkeypatch):
    """Some rows carry an offset and some do not, and comparing the two raises
    rather than being quietly wrong - which is how this was found."""
    monkeypatch.setattr(ldc, "DB", _db(tmp_path, [
        ("A", "2026-11-01 05:00:00+00:00", "2026-11-01 06:00:00+00:00",
         -100.0, None),
    ]))
    opened, closed, _, _ = ldc.open_positions()[0]
    assert opened.tzinfo is None and closed.tzinfo is None
    assert opened < closed


# ================================================== it measures, it never acts
def test_the_tool_only_reads():
    """Asked of the SQL, not of the file's text.

    A first version grepped the source for "INSERT" and failed on
    `sys.path.insert` - a text rail hitting Python that merely shares a word
    with the thing it guards. So the strings that look like SQL are pulled out
    of the AST and only those are judged.
    """
    import ast

    src = (ROOT / "tools" / "ops" / "line_drop_cost.py").read_text(
        encoding="utf-8")
    assert "mode=ro" in src, "the ledger is opened read-only"

    tree = ast.parse(src)
    # ASK FOR WHAT IS EXECUTED, nothing else. Two looser versions of this rail
    # failed on the file's own English: a verb list matched "dropping a
    # deferred" (a log phrase this tool searches for) and a table-name anchor
    # then matched the module docstring, which explains the `positions` table.
    # The only question worth asking is what reaches the cursor.
    statements = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if getattr(node.func, "attr", "") not in ("execute", "executemany"):
            continue
        assert node.args, "an execute() with no statement"
        sql = node.args[0]
        joined = ""
        if isinstance(sql, ast.Constant) and isinstance(sql.value, str):
            joined = sql.value
        elif isinstance(sql, ast.JoinedStr):
            joined = "".join(v.value for v in sql.values
                             if isinstance(v, ast.Constant)
                             and isinstance(v.value, str))
        assert joined, "a statement this rail cannot read is not approved"
        statements.append(joined.strip())

    assert statements, "found no executed SQL to check"
    for sql in statements:
        assert sql.lower().startswith("select"), f"not a read: {sql[:60]}"
