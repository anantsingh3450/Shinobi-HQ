"""The recorder guarded one edge of the day and archived stale prints at the other.

2026-12-04, 19:47 IST. NSE closed four hours earlier. The log said:

    Option chain: 504 contract(s) read, 252 intraday mark(s) archived at
    19:47 IST. option_marks, NOT the daily close.

Measured against the rows: all 42 NIFTY contracts held an IDENTICAL
`last_price` across 17 captures from 15:44 to 19:47, while GOLDM - whose MCX
session was live - changed on 0 of 30. So two of the six underlyings were
contributing seventeen copies of the 15:30 close per day, each stamped with a
different `captured_at` and therefore counting as a separate observation.

    14,196 of 62,156 rows (22.8%) are stamped after their own market's close.
    NIFTY 6,426 and SENSEX 6,426 over 5 days; the four MCX symbols 336 each,
    past their own 23:30.

THE GUARD FOR THIS ALREADY EXISTED, TESTED, AND WAS NEVER CALLED HERE. The
loop asks `market_was_open` (about the DAY) and `is_before_open` (about being
too early), and the comment on the second one states the harm exactly:

    "at 08:00 on an ordinary Friday it says True and the broker answers with
    YESTERDAY's closing prints, which would enter the corpus stamped as
    today's intraday marks"

The other end of the day does the same thing with TODAY's close.
`is_after_close` is per-symbol (NIFTY 15:30, MCX 23:30 or 23:55 by season -
they cannot share one
guard), is covered by test_option_archive_mcx.py, and had exactly one caller:
`tools/ops/archive_options.py`. The bot never asked it.

A frozen price is not an observation. Seventeen copies of one read as
seventeen, which is the same defect as a blind day scoring as a covered one -
a non-measurement entering the corpus as a measurement.
"""
from __future__ import annotations

import datetime as dt
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "src"))

from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

#: NSE is shut, MCX is trading. This is the moment the defect was caught.
EVENING = dt.datetime(2026, 12, 4, 19, 47, tzinfo=IST)
#: Both shut.
LATE = dt.datetime(2026, 12, 4, 23, 45, tzinfo=IST)
#: 23:56 on the same evening: NOW everything is shut.
#:
#: AMENDED 2026-12-07. LATE was used by three tests below to mean "every
#: market has closed". It does not: 2026-12-04 falls inside the MCX
#: extended-hours window, where the commodity session runs to 23:55, so at
#: 23:45 GOLDM and CRUDEOIL are still trading. Those tests were pinning the
#: 23:30 constant, not the exchange. LATE is deliberately NOT moved, because
#: "MCX is still live at 23:45" is the recovered behaviour and now has a test
#: of its own below.
AFTER_EVERYTHING = dt.datetime(2026, 12, 4, 23, 56, tzinfo=IST)
#: Both trading.
MIDDAY = dt.datetime(2026, 12, 4, 11, 0, tzinfo=IST)


def _runner(monkeypatch, when):
    """The capture loop with every write replaced by a recording stub.

    `mark` IS STUBBED DELIBERATELY. It writes to the real
    `hokage_brain/candles.db`, and a test that archives rows into the
    commander's corpus would be putting synthetic prices in the one place the
    data doctrine forbids them.
    """
    bot = object.__new__(Bot)
    bot._now_ist = lambda: when
    bot._chain_capture_running = True
    bot.orchestrator = SimpleNamespace(
        kite_connection=SimpleNamespace(get_kite_client=lambda: object()))
    # Phase 2 quotes held contracts by tradingsymbol; not under test here.
    bot._observe_exited_contracts = lambda kite, when_: None

    asked: list[str] = []

    fake_ao = types.ModuleType("archive_options")
    fake_ao.UNDERLYINGS = {"NIFTY": ("NFO", "NSE:NIFTY 50"),
                           "SENSEX": ("BFO", "BSE:SENSEX"),
                           "GOLDM": ("MCX", None),
                           "CRUDEOIL": ("MCX", None)}

    def capture(kite, symbol, segment, spot_key, when_):
        asked.append(symbol)
        return [{"symbol": symbol, "strike": 100.0, "option_type": "CE",
                 "last_price": 1.0}]

    fake_ao.capture = capture
    monkeypatch.setitem(sys.modules, "archive_options", fake_ao)

    marked: list[dict] = []

    import hokage.memory.option_archive as oa
    monkeypatch.setattr(oa, "now_ist", lambda: when)
    monkeypatch.setattr(oa, "market_was_open", lambda s, d: True)
    monkeypatch.setattr(oa, "mark",
                        lambda rows, when_: marked.extend(rows) or len(rows))
    return bot, asked, marked


# ============================================== the regression that was found
def test_a_closed_index_is_not_captured_while_mcx_trades(monkeypatch):
    """19:47 IST. The exact moment from the log.

    NIFTY and SENSEX closed at 15:30; GOLDM and CRUDEOIL run to 23:30. A guard
    that answered for the whole sweep would either keep archiving the frozen
    index chain or throw away the live commodity one - which is why
    `is_after_close` takes a symbol.
    """
    bot, asked, marked = _runner(monkeypatch, EVENING)
    bot._run_option_chain_capture()

    assert "NIFTY" not in asked, "the 15:30 close was read again at 19:47"
    assert "SENSEX" not in asked
    assert "GOLDM" in asked, "MCX is open until 23:30 and must still record"
    assert "CRUDEOIL" in asked
    assert {row["symbol"] for row in marked} == {"GOLDM", "CRUDEOIL"}


def test_after_both_closes_nothing_is_captured(monkeypatch):
    """AMENDED 2026-12-07: moved from 23:45 to 23:56. At 23:45 on this date
    the MCX session has ten minutes left -- see AFTER_EVERYTHING."""
    bot, asked, marked = _runner(monkeypatch, AFTER_EVERYTHING)
    bot._run_option_chain_capture()

    assert asked == []
    assert marked == []


def test_mid_session_everything_is_still_captured(monkeypatch):
    """The guard must not cost the thing it protects.

    This is the case that matters most: 22.8% of the corpus was junk, and a
    fix that also dropped the good 77.2% would be worse than the defect.
    """
    bot, asked, marked = _runner(monkeypatch, MIDDAY)
    bot._run_option_chain_capture()

    assert set(asked) == {"NIFTY", "SENSEX", "GOLDM", "CRUDEOIL"}
    assert len(marked) == 4


def test_a_closed_market_does_not_raise_the_alarm(monkeypatch, caplog):
    """A correct skip must stay quiet.

    `_say_chain_capture_blocked` warns that "the premium path will not exist
    later". At 23:45 that is not true and not a fault, and an alarm that fires
    nightly for right behaviour is how a real one gets ignored - the
    parked-asset noise of 2026-10-13 in a new costume.
    """
    bot, _asked, _marked = _runner(monkeypatch, AFTER_EVERYTHING)
    with caplog.at_level(logging.DEBUG):
        bot._run_option_chain_capture()

    assert "recorded NOTHING" not in caplog.text
    assert "Not a fault" in caplog.text


def test_the_quiet_line_does_not_blame_the_wrong_edge(monkeypatch, caplog):
    """It used to say "no segment has opened yet".

    After the 23:30 MCX close that is a false explanation of correct
    behaviour, and a log line that explains itself wrongly sends the next
    reader looking in the wrong place. There is now a second true cause, so
    the wording has to carry both.
    """
    bot, _asked, _marked = _runner(monkeypatch, AFTER_EVERYTHING)
    with caplog.at_level(logging.INFO):
        bot._run_option_chain_capture()

    assert "has opened yet" not in caplog.text
    assert "outside its session" in caplog.text


def test_mcx_is_still_recorded_at_2345_in_the_extended_window(monkeypatch):
    """THE TWENTY-FIVE MINUTES THAT WERE BEING THROWN AWAY.

    MCX runs to 23:55 from 2 November to the March reversion, and this
    recorder stopped asking at 23:30 because that was the constant. So the
    last 25 minutes of every commodity evening -- the end of the US overlap,
    which is the entire thesis of SessionShift -- went unrecorded, and the
    counterfactual for a position squared off at 23:15 cannot be built from
    tape that was never kept.

    The index pair must stay excluded at the same moment: the fix recovers
    the live league, it does not reopen the shut one.
    """
    bot, asked, marked = _runner(monkeypatch, LATE)
    bot._run_option_chain_capture()

    assert set(asked) == {"GOLDM", "CRUDEOIL"}
    assert "NIFTY" not in asked and "SENSEX" not in asked
    assert len(marked) == 2


# ================================================== the guard itself, per symbol
@pytest.mark.parametrize("symbol,shut_at_1947", [
    ("NIFTY", True), ("SENSEX", True),
    ("GOLDM", False), ("SILVERM", False),
    ("CRUDEOIL", False), ("NATURALGAS", False),
])
def test_is_after_close_splits_the_two_segments_at_1947(symbol, shut_at_1947):
    """Pinned at 19:47 because that is where the two leagues disagree.

    If this ever answers the same for both, one league is archiving stale
    prints and the other is losing live ones.
    """
    import hokage.memory.option_archive as oa

    assert oa.is_after_close(EVENING, symbol) is shut_at_1947
