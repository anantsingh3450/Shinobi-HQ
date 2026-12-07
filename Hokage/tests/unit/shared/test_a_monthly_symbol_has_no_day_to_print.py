"""The "26" in GOLDM26DEC129000PE is the year, and it was printed as the day.

FOUND 2026-12-07, reading the entry alert for the trade that had just opened:

    ENTRY - Gold Mini - 1,29,000 PUT - 26 Dec expiry

The contract is `GOLDM26DEC129000PE` and the router's own log line says
`expiry 2026-12-29`. The alert was three days early, and the learner paragraph
beneath it was explicit about it: "expires on 26 Dec - after that date it is
worthless."

WHERE IT CAME FROM. `shared.instrument` parses two shapes. The weekly one,
`NIFTY2672124100PE`, really does carry a day, and renders "21 Jul". The
monthly one carries only YY + MMM, and rendered `f"{yy} {mon}"` - the same
two-token shape, in the same field, read by the same eye. So for the whole of
2026 every monthly contract claimed to expire on the 26th. The module's own
docstring made the same mistake first ("the expiry (26 Aug)"), and the test
file copied it into five pinned assertions, which is why it survived.

THE COLLISION, which is what makes it more than a cosmetic slip: a Dec-2026
monthly and a 26-Dec-2026 weekly rendered the IDENTICAL string. Nothing in
the output distinguished a real date from a year wearing a date's clothes.

HOW MUCH OF THE RECORD. Measured over `positions` on the day of the fix: 414
of 429 rows are monthly symbols - 122 of them real, non-phantom trades - and
every one of them rendered a day the symbol never carried. Only 15 rows are
weeklies.

WHY NOT DERIVE THE REAL DATE. The last trading day needs the exchange holiday
calendar, which covers 2026 only and has nothing for 2027 until NSE publishes
the circular. A guessed date is worse than an honest month, so a monthly says
the month and the year and stops there, and `expiry_is_exact` tells a caller
which kind of thing it is holding.
"""
from __future__ import annotations

import re

import pytest

from bots.autonomous.trade_explainer import LEARNER, TradeContext, explain
from shared.instrument import _MONTHS, parse

#: The contract that was open when this was found, and its true expiry.
LIVE = "GOLDM26DEC129000PE"
TRUE_EXPIRY_DAY = 29


# =========================================================== the live case
def test_the_open_trades_alert_no_longer_names_a_day_it_does_not_know():
    inst = parse(LIVE)
    assert inst.parsed
    assert inst.expiry_text == "Dec 2026"
    assert "26 Dec" not in inst.headline(), (
        "the alert claimed the 26th for a contract expiring on the 29th")


def test_the_headline_still_names_everything_it_used_to():
    """The fix must not cost the thing the module exists for."""
    head = parse(LIVE).headline()
    assert "Gold Mini" in head, "GOLDM is the MINI contract and must say so"
    assert "1,29,000" in head, "the strike, in lakh grouping"
    assert "PUT" in head
    assert "Dec 2026" in head
    assert LIVE not in head


def test_no_monthly_prints_a_number_where_a_day_would_go():
    """THE PROPERTY, not one example. A monthly's rendering must never begin
    with a bare number, because that is the slot the weekly form uses for a
    real day-of-month."""
    for yy in ("26", "27", "31"):
        for mon in _MONTHS:
            text = parse(f"GOLDM{yy}{mon}129000PE").expiry_text
            assert not re.match(r"^\d", text), (
                f"GOLDM{yy}{mon}129000PE rendered {text!r}, which reads as a "
                f"day of the month")
            assert text == f"{mon.title()} {2000 + int(yy)}"


# ============================================================ the collision
def test_a_monthly_and_a_weekly_can_no_longer_render_the_same_string():
    """The exact pair that proved it: GOLDM Dec-2026 against a NIFTY weekly
    expiring 26 Dec 2026. Both used to be "26 Dec"."""
    monthly = parse("GOLDM26DEC129000PE").expiry_text
    weekly = parse("NIFTY26D2624100PE").expiry_text
    assert monthly != weekly
    assert monthly == "Dec 2026"
    assert weekly == "26 Dec 2026"


def test_no_monthly_rendering_collides_with_any_weekly_rendering():
    """Swept rather than sampled: every month of 2026 as a monthly, against
    every day-in-month of 2026 as a weekly."""
    monthlies = {parse(f"GOLDM26{m}129000PE").expiry_text for m in _MONTHS}
    codes = [str(i) for i in range(1, 10)] + ["O", "N", "D"]
    weeklies = {parse(f"NIFTY26{c}{d:02d}24100PE").expiry_text
                for c in codes for d in range(1, 29)}
    assert not (monthlies & weeklies), sorted(monthlies & weeklies)


# ====================================================== exactness is declared
def test_a_weekly_is_exact_and_carries_its_year():
    """The weekly form knows its date, so it says so - with the year, which it
    did not print before. "21 Jul" left the year to be guessed in exactly the
    place a year had been mistaken for a day."""
    inst = parse("NIFTY2672124100PE")
    assert inst.expiry_is_exact is True
    assert inst.expiry_text == "21 Jul 2026"


def test_a_monthly_is_not_exact():
    assert parse(LIVE).expiry_is_exact is False


def test_an_unparsed_symbol_is_not_exact_either():
    """The default must be the cautious one: a caller that trusts
    `expiry_is_exact` on junk would write "expires on " and nothing."""
    inst = parse("NOTASYMBOL")
    assert inst.parsed is False
    assert inst.expiry_is_exact is False
    assert inst.expiry_text == ""


# ================================================== the sentence he reads
def test_the_learner_paragraph_no_longer_promises_a_date_for_a_monthly():
    """This is the one that actually lied to him: a full sentence asserting a
    day, with "after that date it is worthless" behind it."""
    text = explain(TradeContext(tradingsymbol=LIVE, side="entry",
                                strategy="SessionShift", premium=4026.5,
                                lot_size=10), LEARNER)
    assert "expires in Dec 2026" in text
    assert "26 Dec" not in text
    assert "expires on" not in text, (
        "a monthly symbol has no date to put after 'on'")


def test_the_learner_paragraph_still_says_on_for_a_real_date():
    """The control. Dropping "on" everywhere would lose real information for
    the 15 weekly rows in the book."""
    text = explain(TradeContext(tradingsymbol="NIFTY2672124100PE",
                                side="entry", strategy="MacroBreakout",
                                premium=120.0, lot_size=75), LEARNER)
    assert "expires on 21 Jul 2026" in text
    assert "expires in" not in text


def test_the_worthless_warning_survives():
    """It is the point of the sentence and must not be lost in the rewrite."""
    for symbol in (LIVE, "NIFTY2672124100PE"):
        text = explain(TradeContext(tradingsymbol=symbol, side="entry",
                                    premium=100.0, lot_size=10), LEARNER)
        assert "worthless" in text


# ======================================================== the shape invariant
@pytest.mark.parametrize("symbol", [
    "GOLDM26DEC129000PE", "SILVERM26AUG237000CE", "CRUDEOIL27JAN7200PE",
    "NATURALGAS26SEP265CE", "BANKNIFTY26AUG57000PE",
    "NIFTY2672124100PE", "NIFTY26O1424500CE", "NIFTY26N1124500CE",
    "NIFTY26D0224500CE", "SENSEX2681378300PE",
])
def test_every_rendering_is_one_of_exactly_two_readable_shapes(symbol):
    """THE INVARIANT behind both halves of this fix, swept over both forms.

    A rendering is either "D Mon YYYY" - a day the symbol really carried,
    with its year - or "Mon YYYY" with no day at all. Nothing else is
    allowed, and in particular nothing may end in a bare "Mon": that was the
    old shape, and it is the one where a year and a day are indistinguishable.
    The flag has to agree with the shape, because callers write sentences off
    the flag and the commander reads the shape.
    """
    inst = parse(symbol)
    assert inst.parsed, symbol
    exact = re.fullmatch(r"([1-9]|[12]\d|3[01]) [A-Z][a-z]{2} (20\d\d)",
                         inst.expiry_text)
    month = re.fullmatch(r"[A-Z][a-z]{2} (20\d\d)", inst.expiry_text)
    assert exact or month, f"{symbol} rendered {inst.expiry_text!r}"
    assert inst.expiry_is_exact is bool(exact), (
        f"{symbol} rendered {inst.expiry_text!r} but declared "
        f"expiry_is_exact={inst.expiry_is_exact}")


def test_the_parser_still_never_raises():
    """Unchanged contract: an alert must not fail to send over a symbol."""
    for junk in ["", "WEIRD123", "NIFTY-FUT", "GOLDM26DECPE", "GOLDM99XXX1CE"]:
        assert parse(junk).parsed is False
