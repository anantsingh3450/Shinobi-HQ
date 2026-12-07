"""The plain-English report called Gold Mini "Goldm".

FOUND 2026-12-07, reading the report the 17:30 GOLDM trade would produce:

    Hokage bought a Goldm PUT option (a bet that Goldm would go DOWN).

`plain_report._INDEX_NICE` holds six INDEX roots and nothing else, so every
commodity symbol fell through to `root.title()`:

    GOLDM      -> "Goldm"        should be "Gold Mini"
    SILVERM    -> "Silverm"      should be "Silver Mini"
    CRUDEOIL   -> "Crudeoil"     should be "Crude Oil"
    NATURALGAS -> "Naturalgas"   should be "Natural Gas"

WHY IT IS NOT COSMETIC. GOLDM and SILVERM are the MINI contracts, and that is
the single most load-bearing fact in their names - a different lot size and a
different amount of money at risk. `shared.instrument.DISPLAY_NAMES` was
built in August 2026 for exactly this reason, after a live alert read
"SILVERM26AUG237000CE / CMP: 4638.00" with nothing to say that SILVERM is
Silver Mini or that 4,638 was the premium and not the price of silver. This
report never used that table, and the MCX league is where nearly all of
Hokage's trading happens: 117 of the real non-phantom entries in the ledger
are MCX, against 15 index weeklies.

The index table is kept as an override, because it says "Nifty" where the
shared table says "Nifty 50" and the surrounding sentence reads better short.
"""
from __future__ import annotations

import pytest

from bots.autonomous.plain_report import build_plain_report, humanize_instrument
from shared.instrument import DISPLAY_NAMES


# ======================================================== the mini contracts
@pytest.mark.parametrize("symbol,name", [
    ("GOLDM26DEC129000PE", "Gold Mini"),
    ("SILVERM26AUG237000CE", "Silver Mini"),
])
def test_a_mini_contract_is_named_as_mini(symbol, name):
    """The one fact that must never be dropped: it is the MINI."""
    text = humanize_instrument(symbol)
    assert name in text
    assert "Mini" in text
    # The old rendering, which hid it.
    assert name.replace(" ", "") not in text.replace(name, "")


@pytest.mark.parametrize("symbol,name", [
    ("CRUDEOIL26AUG7200PE", "Crude Oil"),
    ("NATURALGAS26SEP265CE", "Natural Gas"),
    ("GOLD26DEC129000PE", "Gold"),
    ("SILVER26DEC237000CE", "Silver"),
])
def test_the_other_commodity_roots_are_two_words_where_they_should_be(
        symbol, name):
    assert name in humanize_instrument(symbol)


def test_every_commodity_root_hokage_trades_has_a_name():
    """Swept from the shared table rather than listed here, so a root added
    there cannot quietly go back to .title() in this report."""
    for root, name in DISPLAY_NAMES.items():
        text = humanize_instrument(f"{root}26DEC129000PE")
        assert name in text or root in ("NIFTY",), f"{root} rendered {text!r}"


# ================================================= the direction still reads
@pytest.mark.parametrize("symbol,name", [
    ("GOLDM26DEC129000PE", "Gold Mini"),
    ("CRUDEOIL26AUG7200PE", "Crude Oil"),
])
def test_the_put_sentence_names_the_instrument_both_times(symbol, name):
    """The sentence uses the name twice - "a X PUT option (a bet that X would
    go DOWN)" - and both have to be the real name."""
    text = humanize_instrument(symbol)
    assert text == f"a {name} PUT option (a bet that {name} would go DOWN)"


def test_a_commodity_call_reads_the_same_way():
    assert humanize_instrument("GOLDM26DEC129000CE") == (
        "a Gold Mini CALL option (a bet that Gold Mini would go UP)")


# =============================================================== the controls
@pytest.mark.parametrize("symbol,expected", [
    ("NIFTY2672124150CE", "Nifty"),
    ("BANKNIFTY2672150000PE", "Bank Nifty"),
    ("SENSEX2681378300PE", "Sensex"),
    ("FINNIFTY2672124150CE", "Fin Nifty"),
    ("MIDCPNIFTY2672124150CE", "Midcap Nifty"),
    ("BANKEX2672150000PE", "Bankex"),
])
def test_the_index_names_are_unchanged(symbol, expected):
    """The index table wins on purpose. "Nifty 50 CALL option (a bet that
    Nifty 50 would go UP)" is worse English, and these six names were already
    right."""
    text = humanize_instrument(symbol)
    assert f"a {expected} " in text


def test_an_unknown_root_still_degrades_to_something_readable():
    """It must never raise, and must never print an empty name."""
    assert "Wheat" in humanize_instrument("WHEAT26DEC100CE")
    assert humanize_instrument("") == ""
    assert humanize_instrument("GARBAGE") == "Garbage"


def test_the_report_itself_names_the_mini_contract():
    """End to end, in the text that is actually sent."""
    out = build_plain_report(
        [{"symbol": "GOLDM26DEC129000PE", "entry_price": 4026.5,
          "exit_price": 4200.0, "quantity": 10, "pnl": 1735.0,
          "charges": 95.0, "exit_reason": "TARGET_HIT"}],
        [], "Monday, 07 Dec 2026", league="MCX Commodity Arena")
    assert "Gold Mini PUT option" in out
    assert "Goldm" not in out


def test_an_open_mcx_position_is_named_too():
    """The holdings paragraph calls the same helper, and it was wrong there
    as well."""
    out = build_plain_report(
        [], [{"symbol": "SILVERM26AUG237000CE", "entry_price": 4638.0,
              "current_price": 4700.0, "quantity": 5,
              "unrealized_pnl": 310.0}],
        "Monday, 07 Dec 2026", league="MCX Commodity Arena")
    assert "Silver Mini" in out
    assert "Silverm" not in out
