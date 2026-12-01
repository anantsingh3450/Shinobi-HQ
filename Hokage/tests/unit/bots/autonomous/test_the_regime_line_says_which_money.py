"""Two affordability reports, two denominators, and they contradicted each other.

On the 2026-12-01 boot (commit 359739c) Hokage logged both of these, twenty
seconds apart:

    09:58:13 [CRITICAL] BROKE STRATEGY - MCX Arena: SessionShift (ACTIVE) holds
             a chest of 111,572 and is scoped to GOLDM, but the CHEAPEST lot it
             can buy is GOLDM PE at 42,135 - 37.8% of the chest, where the cap
             is 33% (36,819). It will win auctions and fill nothing.

    09:58:33 [INFO]     Capital regime - MCX Arena: 417,635 -> SCALE regime |
             can trade CRUDEOIL, GOLDM, NATURALGAS, SILVERM

Both were true about different money. 417,635 x 33% = 137,819, so the ACCOUNT
could genuinely hold a gold lot; no strategy in the arena has a chest within
reach of one, so nothing could actually buy it. `_announce_capital_regime`
measures against ACCOUNT EQUITY via `_account_equity`; the router refuses
against the PER-STRATEGY CHEST via `chest_ceiling`.

Only the cheerful line used to exist. "can trade GOLDM" reads as a statement
about the system while being a statement about the account, which is the same
shape of false reassurance as the all-clear that the chest audit used to print
("every competing strategy can afford to trade") on the morning SessionShift
won five auctions and filled none.

So the line now NAMES ITS DENOMINATOR ("account equity ... the ACCOUNT could
hold") and cross-checks the live chests, reporting any asset the account could
hold that no chest can buy, with the closest chest named and how far short it
falls.

NO SECOND ALARM. The chest audit already escalates this to CRITICAL and
Telegram; duplicating it here would be two messages for one fact, and this
codebase has been burned by alert floods before. The gap is stated on the
regime line and recorded on `_regime_chest_gaps`, nothing more.
"""
from __future__ import annotations

import pathlib
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[4]
BOT = ROOT / "src" / "bots" / "autonomous" / "autonomous_bot.py"

#: The real numbers from that boot.
GOLDM_LOT = 42_135.0
SESSIONSHIFT_CHEST = 111_571.55
ARENA_EQUITY = 417_635.0


def _mgr(strategies: dict):
    return types.SimpleNamespace(portfolio={"strategies": strategies})


def _strat(name, realized, assets, status="ACTIVE"):
    return {
        "strategy_id": f"strat-{name.lower()}-mcx-v1",
        "name": name,
        "status": status,
        "supported_assets": list(assets),
        "capital": {"starting": 100_000.0, "realized_pnl": realized,
                    "charges_paid": 0.0},
    }


def _bot():
    from bots.autonomous.autonomous_bot import AutonomousTradingBot
    return AutonomousTradingBot.__new__(AutonomousTradingBot)


# ================================================== the cross-check itself
def test_the_account_can_hold_what_no_chest_can_buy():
    """THE CONTRADICTION. The arena's equity clears a gold lot four times over
    and not one chest in it can buy one."""
    from bots.execution.options_router import (
        MAX_PREMIUM_CHEST_FRACTION, chest_ceiling,
    )
    # The account's own ceiling says yes.
    assert ARENA_EQUITY * MAX_PREMIUM_CHEST_FRACTION > GOLDM_LOT
    # Every chest in the arena says no.
    assert chest_ceiling(SESSIONSHIFT_CHEST) < GOLDM_LOT

    bot = _bot()
    mgr = _mgr({"a": _strat("SessionShift", 11_571.55, ["GOLDM"])})
    assert bot._chests_that_could_buy(mgr, {"GOLDM": GOLDM_LOT}) == {}


def test_a_chest_that_can_buy_is_returned_with_its_numbers():
    bot = _bot()
    mgr = _mgr({"a": _strat("SessionShift", 11_571.55, ["GOLDM"])})
    got = bot._chests_that_could_buy(mgr, {"GOLDM": 20_000.0})
    assert "GOLDM" in got
    name, chest, ceiling = got["GOLDM"]
    assert name == "SessionShift"
    assert chest == pytest.approx(SESSIONSHIFT_CHEST)
    assert ceiling == pytest.approx(36_818.6, abs=0.5)


def test_the_widest_chest_wins_the_asset():
    """An asset is buyable if ANY live strategy can buy it, so the richest
    chest scoped to it is the one that decides."""
    bot = _bot()
    mgr = _mgr({
        "a": _strat("SessionShift", 11_571.55, ["GOLDM"]),     # cap 36,819
        "b": _strat("RangeFade", 23_316.79, ["GOLDM"]),        # cap 40,695
    })
    got = bot._chests_that_could_buy(mgr, {"GOLDM": 40_000.0})
    assert got["GOLDM"][0] == "RangeFade"


def test_an_archived_chest_cannot_buy_anything():
    """Archived strategies hold idle chests by design and cannot trade, so
    counting one would report an asset as buyable when it is not."""
    bot = _bot()
    mgr = _mgr({"a": _strat("TrendRider", -16_628.68, ["GOLDM"],
                            status="ARCHIVED")})
    assert bot._chests_that_could_buy(mgr, {"GOLDM": 1_000.0}) == {}


def test_scope_fails_open_exactly_as_the_entry_path_does():
    """`_strategy_supports` treats a missing or empty supported_assets as "no
    restriction recorded". Reading it as "scoped to nothing" here would invent
    a gap the entry path does not have."""
    bot = _bot()
    mgr = _mgr({"a": _strat("Unscoped", 11_571.55, [])})
    got = bot._chests_that_could_buy(mgr, {"GOLDM": 20_000.0})
    assert got["GOLDM"][0] == "Unscoped"


def test_a_broke_chest_is_left_to_the_chest_audit():
    """A zero or negative chest is already a CRITICAL finding elsewhere; it
    must not also surface here as a regime gap."""
    bot = _bot()
    mgr = _mgr({"a": _strat("Broke", -100_000.0, ["GOLDM"])})
    assert bot._chests_that_could_buy(mgr, {"GOLDM": 1_000.0}) == {}


# ============================================== explaining the gap it found
def test_the_gap_names_the_closest_chest():
    bot = _bot()
    mgr = _mgr({
        "a": _strat("SessionShift", 11_571.55, ["GOLDM"]),
        "b": _strat("RangeFade", 23_316.79, ["NATURALGAS"]),
    })
    got = bot._widest_live_ceiling(mgr, "GOLDM")
    assert got is not None
    assert got[0] == "SessionShift"
    assert got[2] == pytest.approx(36_818.6, abs=0.5)


def test_no_strategy_scoped_at_all_is_a_different_finding():
    """That is the coverage audit's business, and must be said differently
    rather than reported as a chest that is too small."""
    bot = _bot()
    mgr = _mgr({"a": _strat("RangeFade", 23_316.79, ["NATURALGAS"])})
    assert bot._widest_live_ceiling(mgr, "GOLDM") is None


def test_the_explainer_ignores_affordability_on_purpose():
    """_widest_live_ceiling exists to explain a gap already established, so it
    must return the closest chest even though that chest cannot buy the lot -
    otherwise the gap would be reported with nothing to compare against."""
    bot = _bot()
    mgr = _mgr({"a": _strat("SessionShift", 11_571.55, ["GOLDM"])})
    assert bot._chests_that_could_buy(mgr, {"GOLDM": GOLDM_LOT}) == {}
    widest = bot._widest_live_ceiling(mgr, "GOLDM")
    assert widest is not None and widest[2] < GOLDM_LOT


# ===================================================== what the line now says
def test_the_line_names_its_denominator():
    """THE WORDING THAT MISLED. "can trade X" was a claim about the account
    phrased as a claim about the system."""
    src = BOT.read_text(encoding="utf-8")
    fn = src.split("def _announce_capital_regime")[1].split("    def ")[0]
    assert "account equity" in fn
    assert "the ACCOUNT could hold" in fn
    assert '" | can trade ' not in fn, (
        "the old unqualified wording is back; it said the system could trade "
        "GOLDM on a boot where no chest could buy a lot of it")


def test_the_line_cross_checks_the_chests():
    src = BOT.read_text(encoding="utf-8")
    fn = src.split("def _announce_capital_regime")[1].split("    def ")[0]
    assert "_chests_that_could_buy" in fn
    assert "NO STRATEGY CHEST can buy" in fn


def test_the_reconciliation_raises_no_second_alarm():
    """The chest audit already sends CRITICAL plus Telegram for this exact
    fact. A second message for one fact is how an alert channel stops being
    read."""
    src = BOT.read_text(encoding="utf-8")
    fn = src.split("def _announce_capital_regime")[1].split("    def ")[0]
    gap_block = fn.split("NO STRATEGY CHEST can buy")[1].split("lines.append")[0]
    assert "telegram" not in gap_block.lower()
    assert "critical" not in gap_block.lower()


def test_no_risk_constant_moved():
    """This task is reporting only. The cap and the account ceiling are the
    commander's to change."""
    from bots.execution import exposure
    from bots.execution.options_router import MAX_PREMIUM_CHEST_FRACTION

    assert MAX_PREMIUM_CHEST_FRACTION == 0.33
    assert exposure.ACCOUNT_CAPITAL == 100_000.0
    assert exposure.MAX_TOTAL_PREMIUM == pytest.approx(47_619.05, abs=0.01)


def test_the_starvation_alarm_still_prices_calls_only():
    """Unchanged by this task, and pinned again here because the two
    aggregations keep looking like duplication to a fresh reader."""
    src = BOT.read_text(encoding="utf-8")
    fn = src.split("def price_universe_lots")[1].split("    def ")[0]
    assert '"CE"' in fn and '"PE"' not in fn
