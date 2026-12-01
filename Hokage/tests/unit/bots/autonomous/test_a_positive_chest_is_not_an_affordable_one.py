"""The chest audit measured positivity and announced affordability.

`audit_strategy_chests` exists to catch one failure, and its own docstring
names it: a strategy that "will win auctions and fill nothing". It caught the
2026-08-12 case, where SessionShift's chest was -1,280 and it won sixteen
auctions in a single session.

It could only ever catch that shape, because the whole test was:

    chest = self._chest_of(strat)
    if chest > 0:
        continue

ON 2026-11-30 THE SAME FAILURE HAPPENED WITH A POSITIVE CHEST. SessionShift
held 111,572 and was scoped to GOLDM. One ATM GOLDM December lot cost 43,900
(premium 4,390 x lot 10) - 39.3% of the chest, where MAX_PREMIUM_CHEST_FRACTION
is 33%. `int(budget // premium_per_lot)` was 0, so it won FIVE auctions between
17:15 and 18:15 and filled none of them.

And at boot that morning Hokage logged:

    Strategy chest audit: every competing strategy can afford to trade.

That sentence was false as it was written. Nothing was broken - the cap did
exactly its job, and the 2026-07-31 capital note had predicted this outcome in
writing ("against a 100,000 chest and the 33% premium cap, three of the four
commodities were unaffordable"). The defect is that nothing SAID it.

TWO DENOMINATORS, which is the subtler half. `_announce_capital_regime` already
reported affordability - against ACCOUNT EQUITY. The router refuses against the
PER-STRATEGY CHEST. A cell can look affordable on one and be refused on the
other, which is precisely what `_chest_of`'s docstring warns about: two
definitions of "can afford to trade" disagreeing is how an asset gets reported
as covered by a strategy that cannot fill. Pricing now runs through one seam,
`OptionsRouter.price_one_lot`.

UNPRICED IS NOT AFFORDABLE. Before the open nothing quotes, and the old wording
turned that silence into a clean bill of health. A cell that cannot be priced is
now recorded UNVERIFIED and the all-clear is never claimed over it.
"""
from __future__ import annotations

import pathlib
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[4]
BOT = ROOT / "src" / "bots" / "autonomous" / "autonomous_bot.py"
ROUTER = ROOT / "src" / "bots" / "execution" / "options_router.py"

#: Yesterday's real numbers, read from auction_signals.block_reason.
GOLDM_LOT = 43_900.0
SESSIONSHIFT_CHEST = 111_571.55


# ------------------------------------------------------------------ the seam
def test_the_router_and_the_audit_share_one_price():
    """`price_one_lot` must be what route_to_options itself uses. If the router
    kept its own copy the two could drift, and the audit would bless a cell the
    router refuses - the exact failure `_chest_of` documents."""
    src = ROUTER.read_text(encoding="utf-8")
    assert "def price_one_lot" in src
    body = src.split("def route_to_options")[1]
    assert "self.price_one_lot(" in body, (
        "route_to_options no longer delegates to price_one_lot; the audit and "
        "the router can now disagree about what a lot costs")


def test_chest_ceiling_is_the_one_cap_expression():
    from bots.execution.options_router import (
        MAX_PREMIUM_CHEST_FRACTION, chest_ceiling,
    )
    assert chest_ceiling(SESSIONSHIFT_CHEST) == pytest.approx(
        SESSIONSHIFT_CHEST * MAX_PREMIUM_CHEST_FRACTION)
    assert chest_ceiling(SESSIONSHIFT_CHEST) == pytest.approx(36_818.6, abs=0.5)


def test_the_cap_genuinely_refused_yesterdays_lot():
    """Anchors the arithmetic the finding reports, so a cap change that makes
    this test fail is a deliberate decision rather than a silent one."""
    from bots.execution.options_router import chest_ceiling
    assert GOLDM_LOT > chest_ceiling(SESSIONSHIFT_CHEST)
    assert int(chest_ceiling(SESSIONSHIFT_CHEST) // GOLDM_LOT) == 0


# -------------------------------------------------------------- the audit now
def _bot(strategies: dict, cheapest):
    """A bot carrying only what audit_strategy_chests touches."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot

    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    bot.strategy_portfolio = None
    bot.mcx_strategy_portfolio = types.SimpleNamespace(
        portfolio={"strategies": strategies})
    bot._cheapest_lot_for = lambda assets: cheapest
    return bot


def _strat(realized, assets, status="ACTIVE", name="SessionShift"):
    return {
        "strategy_id": "strat-sessionshift-mcx-v1",
        "name": name,
        "status": status,
        "supported_assets": list(assets),
        "capital": {"starting": 100_000.0, "realized_pnl": realized,
                    "charges_paid": 0.0},
    }


def test_a_positive_chest_that_cannot_buy_a_lot_is_reported():
    """THE DEFECT. 111,572 is comfortably positive and bought nothing."""
    bot = _bot({"s": _strat(11_571.55, ["GOLDM"])},
               (GOLDM_LOT, "GOLDM PE", []))
    findings = bot.audit_strategy_chests()
    assert len(findings) == 1
    said = findings[0]
    assert "SessionShift" in said and "GOLDM" in said
    assert "43,900" in said
    assert "39.3%" in said
    assert "33%" in said
    assert "fill nothing" in said


def test_an_affordable_chest_is_silent():
    bot = _bot({"s": _strat(11_571.55, ["GOLDM"])},
               (20_000.0, "GOLDM PE", []))
    assert bot.audit_strategy_chests() == []


def test_the_cheaper_side_is_what_decides_it():
    """A cell that cannot afford a call but can afford a put still fills, so
    the verdict must be driven by the cheaper leg."""
    bot = _bot({"s": _strat(11_571.55, ["GOLDM"])},
               (36_000.0, "GOLDM PE", ["GOLDM CE: 48,000 too dear"]))
    assert bot.audit_strategy_chests() == []


def test_a_zero_chest_still_reports_the_old_way():
    """The 2026-08-12 case must not regress while fixing the 2026-11-30 one."""
    bot = _bot({"s": _strat(-100_000.0, ["GOLDM", "SILVERM"])},
               (20_000.0, "GOLDM CE", []))
    findings = bot.audit_strategy_chests()
    assert len(findings) == 1
    assert "has a chest of" in findings[0]
    assert "fill nothing" in findings[0]


def test_an_archived_strategy_is_left_alone():
    """An idle chest on something that cannot trade is fine by design."""
    bot = _bot({"s": _strat(11_571.55, ["GOLDM"], status="ARCHIVED")},
               (GOLDM_LOT, "GOLDM PE", []))
    assert bot.audit_strategy_chests() == []


# --------------------------------------------- unpriced is not affordable
def test_an_unpriceable_cell_is_unverified_not_healthy():
    """Before the open nothing quotes. That must never read as a pass."""
    bot = _bot({"s": _strat(11_571.55, ["GOLDM"])},
               (None, "", ["GOLDM CE: Premium quote unavailable"]))
    assert bot.audit_strategy_chests() == []
    assert bot._chest_audit_unverified, (
        "a cell that could not be priced was neither reported nor recorded as "
        "unverified, so silence reads as affordable again")
    assert "SessionShift" in bot._chest_audit_unverified[0]


def test_the_success_line_cannot_claim_what_it_did_not_price():
    """THE SENTENCE THAT WAS FALSE. The all-clear may only be printed when
    nothing was left unverified."""
    src = BOT.read_text(encoding="utf-8")
    assert "every competing strategy can afford to trade" not in src, (
        "the old unconditional all-clear is back; it was printed on the "
        "morning of 2026-11-30 while SessionShift could not afford a lot")
    announce = src.split("def _announce_broke_strategies")[1].split("    def ")[0]
    assert "_chest_audit_unverified" in announce
    assert "UNVERIFIED" in announce


def test_the_audit_prices_both_sides():
    """_cheapest_lot_for must try CE and PE; a one-sided read answers a
    different question than the router asks."""
    src = BOT.read_text(encoding="utf-8")
    helper = src.split("def _cheapest_lot_for")[1].split("    def ")[0]
    assert '("CE", "PE")' in helper
    assert "price_one_lot" in helper


def test_the_capital_regime_still_prices_calls_only():
    """DELIBERATE ASYMMETRY. price_universe_lots feeds the capital-regime
    STARVATION alarm; pricing the cheaper side there would make that alarm
    quieter rather than more accurate. Pinned so the two aggregations are not
    "unified" into one by a later reader who sees duplication."""
    src = BOT.read_text(encoding="utf-8")
    fn = src.split("def price_universe_lots")[1].split("    def ")[0]
    assert '"CE"' in fn
    assert '"PE"' not in fn
