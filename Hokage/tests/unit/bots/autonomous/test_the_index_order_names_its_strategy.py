"""Who the ledger says made an index trade.

Found 2026-12-09 while checking why the post-exit corpus and `positions`
disagreed about the only SENSEX trade in the book. The corpus said
`strat-macrobreakout-commodities-v1`; the ledger said "Heuristic SENSEX
Strategy". The corpus was right.

THE DEFECT. The index entry path built its `OrderRequest` with
`strategy_id=proposal.name` - the text `generators.py` composes as
f"Heuristic {market} Strategy". A venue copies an order's strategy_id onto
the trade and the portfolio copies it onto the position, so the field that is
supposed to name the ARENA STRATEGY carried a PLAYBOOK's display label. The
MCX path, twelve hundred lines earlier, passes `selected_sid` and is
therefore attributed correctly - which is the only reason this was visible at
all.

THE COST, measured. The entire index record is two positions, SENSEX on
30 November and BANKNIFTY on 24 August, and both carry a Heuristic name. So
`strat-macrobreakout-commodities-v1` - the one ACTIVE strategy in the index
book - reads n=0 in `positions` while having traded twice. Every reader that
measures per strategy off the ledger sees a strategy that never traded.

NOTHING IS LOST. `playbook_id` already carries HEURISTIC_SENSEX_STRATEGY, so
the playbook identity has its own field; the two were never alternatives.

`positions` is the ledger. `trades` is the exit writer's dead table and has
produced three wrong answers already - so an attribution bug here is not
cosmetic, it is the number every per-strategy decision divides by.
"""
from __future__ import annotations

import ast
import pathlib


def _bot_source() -> str:
    root = next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    return (root / "src" / "bots" / "autonomous"
            / "autonomous_bot.py").read_text(encoding="utf-8")


def _order_requests(src: str) -> list[ast.Call]:
    """Every OrderRequest(...) built anywhere in the bot."""
    return [n for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == "OrderRequest"]


def _kw(call: ast.Call, name: str):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def test_no_order_is_stamped_with_a_playbook_display_name():
    """THE REGRESSION TEST. Asked of the AST, so the comment explaining the
    trap cannot satisfy its own rail."""
    offenders = []
    for call in _order_requests(_bot_source()):
        sid = _kw(call, "strategy_id")
        if (isinstance(sid, ast.Attribute) and sid.attr == "name"
                and isinstance(sid.value, ast.Name)):
            offenders.append(f"{sid.value.id}.name at line {sid.lineno}")
    assert not offenders, (
        "an order's strategy_id must name the arena strategy, not a "
        "playbook or proposal: " + ", ".join(offenders))


def test_the_index_entry_order_carries_the_resolved_strategy_id():
    src = _bot_source()
    calls = [c for c in _order_requests(src)
             if isinstance(_kw(c, "execution_reason"), ast.Constant)
             and "Autonomous CIO Allocation" in _kw(c, "execution_reason").value]
    assert len(calls) == 1, "expected exactly one index entry order"
    sid = _kw(calls[0], "strategy_id")
    assert isinstance(sid, ast.Name) and sid.id == "selected_sid", (
        "the index order must carry the same id this path uses to draw the "
        "strategy's war chest")


def test_the_playbook_still_has_its_own_field():
    """The two were never alternatives. Losing playbook_id to fix
    strategy_id would re-break what the MCX path was fixed for: all 42
    commodity positions once had playbook_id NULL and the boot-time cap
    recovery had nothing to match on."""
    src = _bot_source()
    calls = [c for c in _order_requests(src)
             if isinstance(_kw(c, "execution_reason"), ast.Constant)
             and "Autonomous CIO Allocation" in _kw(c, "execution_reason").value]
    assert _kw(calls[0], "playbook_id") is not None


def test_both_leagues_name_their_strategy_the_same_way():
    """The index side was wrong for as long as it existed and only became
    visible by comparison with MCX. A divergence here is the defect."""
    src = _bot_source()
    named = []
    for call in _order_requests(src):
        sid = _kw(call, "strategy_id")
        reason = _kw(call, "execution_reason")
        text = reason.value if isinstance(reason, ast.Constant) else ""
        # The entry orders, not the exit writer (strategy_id="AutonomousExit")
        # or the ghost flattener.
        if isinstance(sid, ast.Name):
            named.append((sid.id, str(text)[:40]))
    ids = {sid for sid, _ in named}
    assert ids <= {"selected_sid", "manual_strategy_id", "stored_strategy_id"}, (
        f"an entry order names its strategy some other way: {sorted(ids)}")
