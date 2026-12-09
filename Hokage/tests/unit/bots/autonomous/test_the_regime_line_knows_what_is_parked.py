"""The capital-regime line named four standing decisions as tradable capacity.

On the 2026-12-01 boot Hokage logged these within one second of each other:

    Asset coverage audit: every UNPARKED asset has a live strategy that can
      trade it. Parked and not scanned: BANKNIFTY, CRUDEOIL, NATURALGAS,
      SILVERM.

    Capital regime - MCX Arena: account equity 417,635 -> SCALE regime | the
      ACCOUNT could hold CRUDEOIL, GOLDM, NATURALGAS, SILVERM | but NO
      STRATEGY CHEST can buy CRUDEOIL (no live strategy scoped to it);
      SILVERM (no live strategy scoped to it)

    Capital regime - Index Dojo: ... | the ACCOUNT could hold BANKNIFTY,
      NIFTY, SENSEX | but NO STRATEGY CHEST can buy BANKNIFTY (no live
      strategy scoped to it)

The audit knew. The regime line, one line later, did not: it offered three
parked assets as capacity and then raised the parking itself as a finding —
"no live strategy scoped to it" is what a park LOOKS like, not a gap. Three
false findings per boot, recorded on `_regime_chest_gaps`, in the field that
exists to remove false reassurance.

PARKED_ASSETS says this in its own docstring: "The coverage audit reports the
two differently so a standing choice cannot desensitise the commander to a
real orphan." The reconciliation shipped on 2026-12-01 had not read it.

IT COST A WRONG ANSWER THE SAME DAY. The captain told the commander that the
evening MCX modules could still fire on "gold, silver and crude". Silver and
crude are parked, and every MCX module except SessionShift is scoped to parked
gas or is ARCHIVED, so GOLDM carries exactly ONE live module. This line is
where that read came from.

WHAT MUST NOT HAPPEN: going silent on parked assets. An asset that vanishes
from the line is an asset nobody re-examines. They are still named, as a
decision.
"""
from __future__ import annotations

import pathlib
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[4]
BOT = ROOT / "src" / "bots" / "autonomous" / "autonomous_bot.py"

#: The real numbers from that boot.
ARENA_EQUITY = 417_635.0
DOJO_EQUITY = 182_244.0
LOT = {"NIFTY": 23_000.0, "SENSEX": 26_000.0, "BANKNIFTY": 24_000.0,
       "CRUDEOIL": 30_000.0, "NATURALGAS": 8_000.0, "GOLDM": 42_405.0,
       "SILVERM": 35_000.0}


def _strat(name, assets, status="ACTIVE", starting=100_000.0, realized=0.0):
    return {
        "strategy_id": f"strat-{name.lower()}-v1",
        "name": name,
        "status": status,
        "supported_assets": list(assets),
        "capital": {"starting": starting, "realized_pnl": realized,
                    "charges_paid": 0.0},
    }


def _bot(monkeypatch, *, dojo=None, mcx=None, equity=None, costs=None):
    """A bot with only what `_announce_capital_regime` reads."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot

    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    bot.telegram_bot = None
    bot.strategy_portfolio = types.SimpleNamespace(
        portfolio={"strategies": dojo or {}})
    bot.mcx_strategy_portfolio = types.SimpleNamespace(
        portfolio={"strategies": mcx or {}})
    equity = equity or {"paper": DOJO_EQUITY, "paper_mcx": ARENA_EQUITY}
    monkeypatch.setattr(type(bot), "_account_equity",
                        lambda self, acct: equity.get(acct), raising=False)
    monkeypatch.setattr(type(bot), "price_universe_lots",
                        lambda self, syms: dict(costs if costs is not None
                                                else LOT), raising=False)
    return bot


def _lines(monkeypatch, bot) -> list[str]:
    import bots.autonomous.autonomous_bot as mod

    said: list[str] = []
    monkeypatch.setattr(mod.logger, "info", lambda m: said.append(str(m)))
    monkeypatch.setattr(mod.logger, "critical", lambda m: said.append(str(m)))
    monkeypatch.setattr(mod.logger, "debug", lambda m: None)
    bot._announce_capital_regime()
    return said


# ============================================= parked is not capacity
def test_a_parked_asset_is_not_offered_as_capacity(monkeypatch):
    """THE DEFECT, in the MCX Arena's own words from that boot."""
    bot = _bot(monkeypatch,
               mcx={"a": _strat("SessionShift", ["GOLDM"], realized=44_300.0)})
    # ONE REGIME LINE PER LEAGUE, still. Since 2026-12-09 the method also
    # emits an ACCOUNT RAIL line per league (one gold lot is 89% of the whole
    # account's premium ceiling), so this selects the regime line by its own
    # denominator instead of counting mentions of the league.
    arena = [l for l in _lines(monkeypatch, bot)
             if "MCX Arena" in l and "account equity" in l]
    assert len(arena) == 1, arena
    line = arena[0]
    holds = line.split("the ACCOUNT could hold")[1].split("|")[0]
    for parked in ("CRUDEOIL", "NATURALGAS", "SILVERM"):
        assert parked not in holds, f"{parked} is parked and was offered"
    assert "GOLDM" in holds


def test_parked_assets_are_still_named(monkeypatch):
    """SILENCE IS THE OTHER FAILURE. An asset that disappears from the line is
    an asset nobody re-examines."""
    bot = _bot(monkeypatch,
               mcx={"a": _strat("SessionShift", ["GOLDM"], realized=44_300.0)})
    arena = [l for l in _lines(monkeypatch, bot) if "MCX Arena" in l][0]
    assert "PARKED, not scanned:" in arena
    for parked in ("CRUDEOIL", "NATURALGAS", "SILVERM"):
        assert parked in arena.split("PARKED, not scanned:")[1]


def test_the_index_line_does_not_offer_banknifty(monkeypatch):
    """Same defect, other league. BANKNIFTY was parked 2026-11-09 on cost."""
    bot = _bot(monkeypatch, dojo={
        "a": _strat("MacroBreakout", ["NIFTY", "SENSEX"], realized=11_571.0)})
    dojo = [l for l in _lines(monkeypatch, bot) if "Index Dojo" in l][0]
    assert "BANKNIFTY" not in dojo.split("PARKED, not scanned:")[0]
    assert "BANKNIFTY" in dojo.split("PARKED, not scanned:")[1]


# ================================ a park is not a chest gap
def test_a_park_is_not_reported_as_a_chest_gap(monkeypatch):
    """THE FALSE FINDING. "no live strategy scoped to it" is what a park looks
    like; raising it as a gap is how a real orphan gets ignored."""
    bot = _bot(
        monkeypatch,
        dojo={"d": _strat("MacroBreakout", ["NIFTY", "SENSEX"],
                          realized=11_571.0)},
        mcx={"a": _strat("SessionShift", ["GOLDM"], realized=44_300.0)})
    lines = _lines(monkeypatch, bot)
    for line in lines:
        gap = line.split("NO STRATEGY CHEST can buy")
        if len(gap) == 1:
            continue
        for parked in ("CRUDEOIL", "NATURALGAS", "SILVERM", "BANKNIFTY"):
            assert parked not in gap[1], f"{parked} raised as a gap"
    assert not getattr(bot, "_regime_chest_gaps", [])


def test_a_real_orphan_is_still_reported(monkeypatch):
    """THE RAIL THAT MATTERS MOST. An UNPARKED asset with no strategy scoped
    to it is a bug, and this must keep saying so — otherwise the fix for the
    noise has silenced the signal."""
    bot = _bot(monkeypatch, mcx={})  # GOLDM unparked, nothing scoped to it
    arena = [l for l in _lines(monkeypatch, bot) if "MCX Arena" in l][0]
    assert "NO STRATEGY CHEST can buy" in arena
    assert "GOLDM (no live strategy scoped to it)" in arena
    assert any("GOLDM" in g for g in bot._regime_chest_gaps)


def test_a_chest_too_small_is_still_reported(monkeypatch):
    """The 2026-12-01 finding this reconciliation was built for: a live
    strategy scoped to the asset whose chest cannot buy a lot."""
    bot = _bot(monkeypatch,
               mcx={"a": _strat("SessionShift", ["GOLDM"], realized=11_571.55)})
    arena = [l for l in _lines(monkeypatch, bot) if "MCX Arena" in l][0]
    assert "NO STRATEGY CHEST can buy" in arena
    assert "GOLDM needs 42,405" in arena
    assert "SessionShift" in arena


# ============================================== the starvation alarm
def test_the_starvation_alarm_names_an_asset_he_would_buy(monkeypatch):
    """TWO defects lived in that one line. `costs` includes parked assets, so
    it could answer "the cheapest is NATURALGAS" about a standing decision not
    to trade; and it spans BOTH leagues, so the MCX Arena's alarm came back
    naming NIFTY — an asset the arena cannot trade at all. Found by this test
    on 2026-12-03. GOLDM is the only thing the arena may buy."""
    bot = _bot(monkeypatch,
               mcx={"a": _strat("SessionShift", ["GOLDM"], realized=44_300.0)},
               equity={"paper_mcx": 1_000.0})
    starved = [l for l in _lines(monkeypatch, bot) if "CAPITAL STARVED" in l]
    assert len(starved) == 1
    assert "GOLDM at 42,405" in starved[0]
    assert "NATURALGAS" not in starved[0], "named a parked asset"
    assert "NIFTY" not in starved[0], "named the other league's asset"


def test_each_starved_league_answers_from_its_own_scope(monkeypatch):
    """When both leagues starve there are two different cheapest lots, and one
    number cannot be true of both."""
    bot = _bot(monkeypatch,
               dojo={"d": _strat("MacroBreakout", ["NIFTY", "SENSEX"])},
               mcx={"a": _strat("SessionShift", ["GOLDM"])},
               equity={"paper": 1_000.0, "paper_mcx": 1_000.0})
    starved = [l for l in _lines(monkeypatch, bot) if "CAPITAL STARVED" in l]
    assert len(starved) == 1, "one alarm, not two — the channel stays readable"
    assert "Index Dojo cannot afford" in starved[0]
    assert "MCX Arena cannot afford" in starved[0]
    assert "NIFTY at 23,000" in starved[0]
    assert "GOLDM at 42,405" in starved[0]


def test_a_parked_asset_can_no_longer_mask_starvation(monkeypatch):
    """A cheap parked asset used to land in `affordable` and suppress the
    alarm. The arena can afford NATURALGAS at 8,000 and nothing it trades."""
    bot = _bot(monkeypatch,
               mcx={"a": _strat("SessionShift", ["GOLDM"], realized=44_300.0)},
               equity={"paper_mcx": 30_000.0})
    said = _lines(monkeypatch, bot)
    assert any("CAPITAL STARVED" in l for l in said)


# ==================================================== unchanged behaviour
def test_an_unpriced_asset_is_still_stated(monkeypatch):
    """COULD NOT PRICE is an UNKNOWN and must stay visible — for unparked
    assets. A parked asset that does not quote is not a problem."""
    costs = {k: v for k, v in LOT.items() if k not in ("SENSEX", "SILVERM")}
    bot = _bot(monkeypatch, costs=costs,
               dojo={"a": _strat("MacroBreakout", ["NIFTY"], realized=11_571.0)})
    dojo = [l for l in _lines(monkeypatch, bot) if "Index Dojo" in l][0]
    assert "COULD NOT PRICE SENSEX" in dojo
    assert "SILVERM" not in dojo.split("COULD NOT PRICE")[1].split("|")[0]


def test_the_line_still_names_its_denominator(monkeypatch):
    """Carried from test_the_regime_line_says_which_money: "can trade X" was
    a claim about the account phrased as a claim about the system."""
    src = BOT.read_text(encoding="utf-8")
    fn = src.split("def _announce_capital_regime")[1].split("\n    def ")[0]
    assert "account equity" in fn
    assert "the ACCOUNT could hold" in fn
    assert '" | can trade ' not in fn


def test_parking_is_read_from_the_registry_not_a_copy():
    """A second list of parked assets would rot the moment one is un-parked.
    PARKED_ASSETS is the enforcement and must be the only source.

    ASKS THE AST, NOT THE TEXT. The first draft of this rail swept the
    function for parked asset NAMES and fired on
    `index_universe = ["NIFTY", "BANKNIFTY", "SENSEX"]` — the scan universe,
    which legitimately names a parked asset. That is the sixth time a text
    rail in this repo has fired on the very code it guards. A copied registry
    looks like a COLLECTION of parked names, so that is what this looks for.
    """
    import ast

    from bots.autonomous.autonomous_bot import AutonomousTradingBot as B

    tree = ast.parse(BOT.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef)
              and n.name == "_announce_capital_regime")

    assert any(isinstance(n, ast.Attribute) and n.attr == "is_parked"
               for n in ast.walk(fn)), "parking must be read from the registry"

    parked = set(B.PARKED_ASSETS)
    for node in ast.walk(fn):
        if not isinstance(node, (ast.List, ast.Set, ast.Tuple, ast.Dict)):
            continue
        items = node.keys if isinstance(node, ast.Dict) else node.elts
        names = {e.value for e in items
                 if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        assert len(names & parked) < 2, (
            f"a collection of parked assets is hardcoded here ({names & parked});"
            " it must come from PARKED_ASSETS")


def test_no_risk_constant_moved():
    """Reporting only. The cap and the account ceiling are the commander's."""
    from bots.execution import exposure
    from bots.execution.options_router import MAX_PREMIUM_CHEST_FRACTION

    assert MAX_PREMIUM_CHEST_FRACTION == 0.33
    assert exposure.ACCOUNT_CAPITAL == 100_000.0
    assert exposure.MAX_TOTAL_PREMIUM == pytest.approx(47_619.05, abs=0.01)


def test_the_parked_registry_is_untouched():
    """This task changed who READS the registry, never what is in it.
    Un-parking an asset is a commander decision."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as B

    assert set(B.PARKED_ASSETS) == {"CRUDEOIL", "NATURALGAS", "BANKNIFTY",
                                    "SILVERM"}
    assert B.FUNDED_ASSETS == ("NIFTY", "SENSEX", "GOLDM")
