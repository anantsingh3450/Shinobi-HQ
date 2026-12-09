"""One gold lot is four fifths of the whole account's premium rail.

On 2026-12-09 the commander said "fund another module on goldm". Every line
Hokage prints about affordability speaks about CHESTS, which are per strategy,
so the obvious reading was that a second gold module needed a scope entry and a
chest big enough to clear the 33% cap. Four runs of the labs later the binding
number turned out to be somewhere else entirely:

    exposure.MAX_TOTAL_PREMIUM = 8% drawdown of 1,00,000 / a 16.80% stop-out
                               = 47,619 of premium open at once, BOTH leagues

    one GOLDM lot (2026-12-08 close, 29 Dec expiry) = 36,000 - 38,460
                                                    = 76% - 81% of that rail

While gold is held there is about 9,000-11,600 of room for the entire account,
which is not enough for a second gold lot. So two gold cells can NEVER both
hold gold, whatever their chests say: a second gold module does not add a slot,
it competes for the one that exists. That is why the answer to the instruction
was no, and the reason it had to be worked out by hand is that nothing in the
boot output said it.

The regime line now says it. REPORTING ONLY - the router owns every refusal;
this states out loud what it will refuse.
"""
from __future__ import annotations

import ast
import pathlib
import types

ROOT = pathlib.Path(__file__).resolve().parents[4]
BOT = ROOT / "src" / "bots" / "autonomous" / "autonomous_bot.py"

#: The real close of 2026-12-08: GOLDM spot 1,28,706, ATM 1,28,500, lot 10.
GOLDM_LOT = 38_460.0
GOLDM_PE_LOT = 36_000.0
GAS_LOT = 8_000.0
NIFTY_LOT = 23_000.0

ARENA_EQUITY = 417_635.0
DOJO_EQUITY = 182_244.0


def _strat(name, assets, status="ACTIVE", starting=132_728.6):
    return {
        "strategy_id": f"strat-{name.lower()}-mcx-v1",
        "name": name,
        "status": status,
        "supported_assets": list(assets),
        "capital": {"starting": starting, "realized_pnl": 0.0,
                    "charges_paid": 0.0},
    }


def _bot(monkeypatch, *, costs, mcx=None, dojo=None, equity=None):
    from bots.autonomous.autonomous_bot import AutonomousTradingBot

    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    bot.telegram_bot = None
    bot.strategy_portfolio = types.SimpleNamespace(
        portfolio={"strategies": dojo or {
            "a": _strat("MacroBreakout", ["NIFTY", "SENSEX"])}})
    bot.mcx_strategy_portfolio = types.SimpleNamespace(
        portfolio={"strategies": mcx or {
            "a": _strat("SessionShift", ["GOLDM"])}})
    equity = equity or {"paper": DOJO_EQUITY, "paper_mcx": ARENA_EQUITY}
    monkeypatch.setattr(type(bot), "_account_equity",
                        lambda self, acct: equity.get(acct), raising=False)
    monkeypatch.setattr(type(bot), "price_universe_lots",
                        lambda self, syms: dict(costs), raising=False)
    return bot


def _lines(monkeypatch, bot) -> list[str]:
    import bots.autonomous.autonomous_bot as mod

    said: list[str] = []
    monkeypatch.setattr(mod.logger, "info", lambda m: said.append(str(m)))
    monkeypatch.setattr(mod.logger, "critical", lambda m: said.append(str(m)))
    monkeypatch.setattr(mod.logger, "debug", lambda m: None)
    bot._announce_capital_regime()
    return said


def _rail_lines(said):
    return [l for l in said if "ACCOUNT RAIL" in l]


# ============================================ the arithmetic that decided it
def test_one_gold_lot_leaves_no_room_for_a_second():
    """THE FACT. Not a log line - the reason the funding answer was no."""
    from bots.execution import exposure

    rail = exposure.MAX_TOTAL_PREMIUM
    for lot in (GOLDM_PE_LOT, GOLDM_LOT):
        assert lot > rail / 2.0, (lot, rail)
        assert exposure.remaining_budget(lot) < lot, (
            "if the room left after one gold lot could buy another, two gold "
            "cells could hold gold at once and the premise collapses")


def test_the_rail_is_smaller_than_two_gold_lots():
    from bots.execution import exposure

    assert GOLDM_PE_LOT * 2 > exposure.MAX_TOTAL_PREMIUM


# ================================================== what the boot line says
def test_the_rail_is_announced_per_league(monkeypatch):
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "SENSEX": 26_000.0,
                            "GOLDM": GOLDM_LOT}))
    rails = _rail_lines(said)
    assert len(rails) == 2, rails
    assert any("Index Dojo" in l for l in rails)
    assert any("MCX Arena" in l for l in rails)


def test_it_states_the_rails_own_number(monkeypatch):
    from bots.execution import exposure

    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "GOLDM": GOLDM_LOT}))
    want = f"{exposure.MAX_TOTAL_PREMIUM:,.0f}"
    assert all(want in l for l in _rail_lines(said)), _rail_lines(said)


def test_a_gold_lot_is_named_as_monopolising(monkeypatch):
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "GOLDM": GOLDM_LOT}))
    mcx = [l for l in _rail_lines(said) if "MCX Arena" in l][0]
    assert "ONE LOT MONOPOLISES IT" in mcx, mcx
    assert "GOLDM" in mcx and "81%" in mcx, mcx


def test_it_says_what_is_left_after_that_lot(monkeypatch):
    from bots.execution import exposure

    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "GOLDM": GOLDM_LOT}))
    mcx = [l for l in _rail_lines(said) if "MCX Arena" in l][0]
    left = exposure.MAX_TOTAL_PREMIUM - GOLDM_LOT
    assert f"{left:,.0f}" in mcx, (mcx, left)


def test_a_cheap_lot_is_not_called_a_monopoliser(monkeypatch):
    """Flagging everything flags nothing.

    MUST USE AN UNPARKED ASSET. The first version of this test priced
    NATURALGAS, which is parked and therefore never in `scoped` at all - so
    the assertion held no matter what the threshold was, and a mutation that
    flagged EVERY priced lot passed all thirteen tests. An index lot is the
    honest case: NIFTY and SENSEX are the Dojo's live scope.
    """
    from bots.execution import exposure

    half = exposure.MAX_TOTAL_PREMIUM / 2.0
    assert NIFTY_LOT < half and 20_000.0 < half, half
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "SENSEX": 20_000.0,
                            "GOLDM": GOLDM_LOT}))
    dojo = [l for l in _rail_lines(said) if "Index Dojo" in l][0]
    assert "ONE LOT MONOPOLISES" not in dojo, dojo
    assert "room for" in dojo, dojo


def test_exactly_half_the_rail_is_not_a_monopoliser(monkeypatch):
    """The boundary, pinned. Two lots at exactly half fit, so neither of them
    monopolises anything."""
    from bots.execution import exposure

    half = exposure.MAX_TOTAL_PREMIUM / 2.0
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": half, "SENSEX": half, "GOLDM": GOLDM_LOT}))
    dojo = [l for l in _rail_lines(said) if "Index Dojo" in l][0]
    assert "ONE LOT MONOPOLISES" not in dojo, dojo


def test_a_rupee_over_half_the_rail_is_a_monopoliser(monkeypatch):
    """One rupee the other side of the same boundary."""
    from bots.execution import exposure

    over = exposure.MAX_TOTAL_PREMIUM / 2.0 + 1.0
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": over, "SENSEX": 20_000.0,
                            "GOLDM": GOLDM_LOT}))
    dojo = [l for l in _rail_lines(said) if "Index Dojo" in l][0]
    assert "ONE LOT MONOPOLISES" in dojo and "NIFTY" in dojo, dojo
    assert "SENSEX" not in dojo.split("MONOPOLISES IT:")[1].split("|")[0], dojo


def test_it_counts_lots_of_this_leagues_own_cheapest(monkeypatch):
    """The starvation alarm was once told the MCX Arena's cheapest asset was
    NIFTY. This line reads `scoped`, which is one league's own prices."""
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "SENSEX": 26_000.0,
                            "GOLDM": GOLDM_LOT}))
    mcx = [l for l in _rail_lines(said) if "MCX Arena" in l][0]
    assert "NIFTY" not in mcx, mcx
    assert "GOLDM" in mcx


def test_a_parked_asset_is_not_priced_into_the_rail_line(monkeypatch):
    """SILVERM and CRUDEOIL are parked. A rail line that counted their lots
    would answer about assets Hokage does not scan."""
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "GOLDM": GOLDM_LOT,
                            "SILVERM": 20_000.0, "CRUDEOIL": 19_000.0}))
    mcx = [l for l in _rail_lines(said) if "MCX Arena" in l][0]
    assert "SILVERM" not in mcx and "CRUDEOIL" not in mcx, mcx


def test_a_zero_price_does_not_divide(monkeypatch):
    """A venue that quotes 0 is a feed fault, not free money."""
    said = _lines(monkeypatch, _bot(
        monkeypatch, costs={"NIFTY": NIFTY_LOT, "GOLDM": 0.0}))
    mcx = [l for l in _rail_lines(said) if "MCX Arena" in l][0]
    assert "room for" not in mcx, mcx


# ================================================== it must not hold a copy
def _method() -> ast.FunctionDef:
    tree = ast.parse(BOT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.FunctionDef)
                and node.name == "_announce_capital_regime"):
            return node
    raise AssertionError("_announce_capital_regime is gone")


def test_the_rail_number_is_read_not_re_spelled():
    """AST, so the prose above the code (which quotes 47,619 deliberately)
    cannot satisfy or trip this - see the comment rail that fired four times
    on 2026-11-09 against the comment explaining the trap it guarded."""
    from bots.execution import exposure

    node = _method()
    attrs = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
    assert "MAX_TOTAL_PREMIUM" in attrs, sorted(attrs)
    numbers = {n.value for n in ast.walk(node)
               if isinstance(n, ast.Constant) and isinstance(n.value, (int, float))}
    assert exposure.MAX_TOTAL_PREMIUM not in numbers, (
        "the rail's value is a literal in the method; it must be asked of "
        "bots.execution.exposure so a change there reaches this line")


def test_no_risk_constant_moved():
    """This change is REPORTING. The three inputs to the rail are the
    commander's, approved 2026-11-09."""
    from bots.execution import exposure

    assert exposure.DRAWDOWN_BUDGET_PCT == 8.0
    assert exposure.STOP_OUT_LOSS_PCT == 16.80
    assert exposure.MAX_TOTAL_PREMIUM == round(
        exposure.ACCOUNT_CAPITAL * 0.08 / 0.168, 2)


def test_the_premium_cap_is_untouched():
    from bots.execution.options_router import MAX_PREMIUM_CHEST_FRACTION

    assert MAX_PREMIUM_CHEST_FRACTION == 0.33
