"""The answer to "fund another module on goldm" had nowhere to live.

On 2026-12-09 the instruction was one line. Answering it honestly took four
runs of the labs: every MCX entry module measured on gold's own tape under full
production geometry, a 38-cell sweep of the candidates' own knobs, the exact
shipping configuration measured as one thing rather than two knobs separately,
and finally the funded cell's own window to see whether widening it was the
cheaper route. The answer was no on all four counts, and the numbers are the
whole content of it.

Without somewhere to put them the next session repeats all four runs, and the
one after that repeats them again - and the third time somebody will accept
+0.135 ATR because it is positive and nobody is holding the comparison. The
file already does this for ASSETS (`PARKED_FOR_COST`, since 2026-11-09); it
did it for no cell.

A DECLINED CELL IS NOT A RETIRED ONE. It holds no capital, it is scored every
audit exactly like any other unfunded cell, and new tape is a reason to weigh
it again. What it must never become is a third category with a bar of its own:
that is the mistake `TRADED_FOR_THE_RECORD` exists to prevent, and this file
asserts the registry moves no bar at all.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for extra in ("src", "tools/research"):
    p = str(ROOT / extra)
    if p not in sys.path:
        sys.path.insert(0, p)

from hokage.research import funded_cells  # noqa: E402

DECLINED = funded_cells.CONSIDERED_AND_DECLINED


# ====================================================== it moves nothing
def test_the_funded_family_is_still_three():
    assert funded_cells.family_size() == 3
    assert sorted(funded_cells.funded_assets()) == ["GOLDM", "NIFTY", "SENSEX"]


def test_a_declined_cell_is_not_funded():
    for module, asset in DECLINED:
        assert not funded_cells.is_funded(module, asset), (module, asset)
        assert funded_cells.reason(module, asset) is None


def test_declining_a_cell_does_not_defund_its_asset():
    """GOLDM stays funded through SessionShift. Reading a declined gold cell
    as "gold was declined" would retire the widest margin in the system."""
    assert funded_cells.is_funded_asset("GOLDM")
    assert funded_cells.is_funded("strat-sessionshift-mcx-v1", "GOLDM")


def test_a_declined_cell_answers_to_the_full_bar():
    """THE TRAP. An unfunded cell is still one of forty and still needs the
    correction for forty."""
    import weekly_audit as audit

    for module, asset in DECLINED:
        assert audit.bar_for(module, asset) == audit.SHIP_BAR, (module, asset)
        assert audit.bar_for(module, asset) > audit.FUNDED_BAR


def test_the_registry_is_not_read_by_the_funded_predicates():
    """Source-level, because the danger is a future helper quietly consulting
    it. Only `describe` may mention it."""
    import ast

    src = (ROOT / "src" / "hokage" / "research" / "funded_cells.py").read_text(
        encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name == "describe":
            continue
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        assert "CONSIDERED_AND_DECLINED" not in names, node.name


# ====================================================== the keys are real
def test_every_key_names_a_module_that_exists():
    """A typo'd key is a note nobody can act on and nothing would error. One
    missing `strategy_id` hid ten crashes for a week on 2026-11-28."""
    from bots.strategy.components.entries import ENTRY_MODULES
    from bots.strategy.components.mcx_entries import MCX_ENTRY_MODULES

    known = set(ENTRY_MODULES) | set(MCX_ENTRY_MODULES)
    for module, _asset in DECLINED:
        assert module in known, (module, sorted(known))


def test_every_key_names_an_asset_hokage_knows():
    from bots.strategy.mcx_portfolio import MCX_UNIVERSE

    known = {a.upper() for a in MCX_UNIVERSE} | {"NIFTY", "BANKNIFTY", "SENSEX"}
    for _module, asset in DECLINED:
        assert asset in known, (asset, sorted(known))


def test_no_cell_is_both_funded_and_declined():
    assert not (set(DECLINED) & set(funded_cells.FUNDED))


# ====================================================== the numbers are there
def test_each_reason_carries_its_numbers():
    """A verdict with no evidence is what this registry exists to replace. The
    reason must quote a sample size or a t-statistic, not a conclusion."""
    for key, why in DECLINED.items():
        assert re.search(r"\d", why), key
        assert ("t " in why or "ATR" in why or "%" in why), key
        assert len(why) > 200, (key, len(why))


def test_the_gold_cell_records_why_it_lost():
    why = DECLINED[("strat-rangefade-mcx-v1", "GOLDM")]
    # the three facts that decided it, each a measurement
    assert "0 of 288" in why          # never collides with the funded window
    assert "-0.011" in why            # and loses its edge once made safe
    assert "47,619" in why            # and the account rail allows one lot


# ====================================================== it reaches a reader
def test_describe_prints_the_declined_cells():
    """`mirror-experiment-was-never-read`: an archive nobody reads told him
    nothing for eleven days. A registry outside `describe` is that again."""
    block = funded_cells.describe()
    for module, asset in DECLINED:
        assert f"{module}/{asset}" in block, (module, asset)
    assert "declined on measurement" in block


def test_describe_still_separates_them_from_the_funded():
    block = funded_cells.describe()
    head = block.split("asked for and declined")[0]
    for module, asset in DECLINED:
        assert f"{module}/{asset}" not in head, (module, asset)
