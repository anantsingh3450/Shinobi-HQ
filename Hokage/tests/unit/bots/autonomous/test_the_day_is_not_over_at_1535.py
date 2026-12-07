"""The plain-English recap announced a quiet day eight hours before MCX shut.

FOUND 2026-12-07. At 15:35 IST the report went out:

    Hokage — how today went (Monday, 07 Dec 2026)
    No trades today — Hokage watched the market but didn't find a setup
    worth the risk.

At 17:30 the same Hokage bought GOLDM26DEC129000PE. Nothing had gone wrong
with the trade: the report is wired to the NSE close, and MCX trades until
23:30. The MCX league does have its own report at 23:35, but the 15:35 one
carried the whole system's name and claimed the whole day.

MEASURED over the real ledger, phantoms excluded:

    days with a non-phantom entry          41
    MCX traded and the index did not        31   <- false on every one
    both leagues traded                      7
    index only                               3

    real MCX entries at/after 16:00 IST     92 of 117

So on three quarters of the days Hokage has opened a position, the recap he
reads announced a quiet day before most of that day's trades existed. It is
not a near-miss either: GOLDM's SessionShift window is 17:00-18:30 IST, which
is after this report by construction, so every GOLDM SessionShift trade ever
taken was preceded by "No trades today".

THE SHAPE OF THE BUG, which this project has met before: a two-league system
read through one league's clock. A holiday closes one league and not both; a
close does the same thing. The fix is the same both times - say which league
you are talking about.
"""
from __future__ import annotations

import pytest

from bots.autonomous.plain_report import build_plain_report

NOTE = ("The MCX commodity league is still trading until 23:30 tonight — it "
        "gets its own report then. This one covers the index league only.")

#: The shape of the 15:35 report on an MCX-only day: the index book is empty.
EMPTY: list = []
#: One finished index trade, so the "there were trades" path is exercised too.
TRADED = [{"symbol": "NIFTY2672124150CE", "entry_price": 124.0,
           "exit_price": 150.0, "quantity": 65, "pnl": 1690.0,
           "exit_reason": "TARGET_HIT", "charges": 90.0}]


# ======================================================== the false sentence
def test_a_quiet_index_day_no_longer_claims_the_whole_day():
    out = build_plain_report(EMPTY, EMPTY, "Monday, 07 Dec 2026",
                             league="Index Dojo", also_running=NOTE)
    assert "No trades in the Index Dojo today" in out
    assert "No trades today" not in out, (
        "the unqualified sentence is the one that was false 31 times")
    assert "MCX commodity league is still trading" in out


def test_the_header_names_the_league_it_covers():
    out = build_plain_report(EMPTY, EMPTY, "Monday, 07 Dec 2026",
                             league="Index Dojo", also_running=NOTE)
    assert out.splitlines()[0].endswith("(Monday, 07 Dec 2026)")
    assert "Index Dojo — how today went" in out
    assert "Hokage — how today went" not in out


def test_the_still_running_note_also_reaches_a_day_that_did_trade():
    """It is the DAY that is unfinished, not the book. A report with index
    trades in it is just as wrong to sign off on the day."""
    out = build_plain_report(TRADED, EMPTY, "Monday, 07 Dec 2026",
                             league="Index Dojo", also_running=NOTE)
    assert "MCX commodity league is still trading" in out
    assert "1 of 1 made money" in out, "the report's own content must survive"
    # Before the sign-off, where it will actually be read.
    assert out.index(NOTE) < out.index("paper money on real prices")


def test_the_mcx_report_names_its_own_league_in_the_header():
    """It used to weld the league onto the date: "Hokage — how today went
    (MCX Arena — Monday, 07 Dec 2026)"."""
    out = build_plain_report(EMPTY, EMPTY, "Monday, 07 Dec 2026",
                             league="MCX Commodity Arena")
    assert "MCX Commodity Arena — how today went (Monday, 07 Dec 2026)" in out
    assert "No trades in the MCX Commodity Arena today" in out


# ================================================================ the controls
def test_the_default_caller_is_untouched():
    """The dashboard, /report and any other caller that really does mean all
    of Hokage must read exactly as before. A scope label on those would be a
    different false statement."""
    out = build_plain_report(EMPTY, EMPTY, "Friday, 17 Jul 2026")
    assert "📊 Hokage — how today went (Friday, 17 Jul 2026)" in out
    assert "No trades today — Hokage watched the market" in out
    assert "in the Hokage" not in out


def test_no_note_means_no_empty_lines_added():
    """`also_running` defaults to nothing, and nothing must be printed for
    it - not a blank line, not a stray dash."""
    plain = build_plain_report(EMPTY, EMPTY, "Friday, 17 Jul 2026")
    assert plain == plain.rstrip()
    assert "\n\n\n" not in plain
    full = build_plain_report(TRADED, EMPTY, "Friday, 17 Jul 2026")
    assert "\n\n\n" not in full


@pytest.mark.parametrize("league", ["Index Dojo", "MCX Commodity Arena"])
def test_the_note_is_optional_for_every_league(league):
    """A holiday closes one league and not both, so on a day MCX is shut the
    index report must be able to say nothing about it rather than promise a
    report that will never arrive."""
    out = build_plain_report(EMPTY, EMPTY, "Monday, 07 Dec 2026",
                             league=league, also_running="")
    assert "still trading" not in out
    assert f"No trades in the {league} today" in out
