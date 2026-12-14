"""Moving chest between strategies must not create any.

2026-11-30: SessionShift won GOLDM five times in its window and filled none. One
ATM December lot cost 43,900 against a budget of 36,819 - 39.3% of a 111,572
chest where MAX_PREMIUM_CHEST_FRACTION is 33%. Meanwhile 183,746 sat in two
ARCHIVED strategies that cannot place an order at all.

Commander directive 2026-12-01: "session shift cant trade due to shortage of
funds / fix all such issues." tools/ops/fund_chests.py is that fix.

WHY IT DOES NOT RAISE TOTAL RISK. `exposure.MAX_TOTAL_PREMIUM` (47,619 - an 8%
drawdown of 100,000 against a 16.8% stop-out, p90 of 74 real losing trades,
approved 2026-11-09) caps open premium across the WHOLE account and nothing in
the tool touches it. A chest is a per-strategy allowance for competing over that
same ceiling, so funding a blocked cell changes who may use the 47,619, not how
much exists. That distinction is the entire safety argument, and
`test_the_account_rail_is_untouched` is what keeps it true.

THE TARGET IS DERIVED. A cell is funded to MAX_TOTAL_PREMIUM divided by
MAX_PREMIUM_CHEST_FRACTION = 144,300, the smallest chest whose own cap stops
binding below the account rail. Funding to the exact shortfall instead would
re-break on the next tick: gold moved 41,490 -> 44,060 inside two days.

THE INVARIANT. Every rupee added to a recipient is removed from an ARCHIVED
donor in the same book, so each book's total `capital.starting` is unchanged.
`main()` recomputes that total after applying and refuses to write if it moved.

AND THE TOTAL IS NOT A CONSTANT. The live check at the bottom of this file used
to pin the MCX book at the 700,000 the 2026-12-01 transfer left, which made it
fire on 2026-12-14 for something this tool did not do: commit 02b2461 funded
every cell +200,000 and opened two more, taking MCX to 2,300,000 and the index
book 200,000 -> 1,000,000. That was deliberate and it is fully accounted for.
What distinguishes a re-funding from invented money is not the figure but its
ROUNDNESS: chests are opened and topped up in whole lakhs, while what this tool
moves is a shortfall and shortfalls are not round. Note also that the chests are
VIEWS of one real 100,000 seed and are NOT additive - 2,300,000 is not money
that exists - which is exactly why the account rail, and not any chest, is what
caps risk.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
TOOL = ROOT / "tools" / "ops" / "fund_chests.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("fund_chests", TOOL)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _strat(name, status, starting, realized=0.0, charges=0.0, assets=("GOLDM",)):
    return {
        "name": name,
        "status": status,
        "supported_assets": list(assets),
        "capital": {"starting": starting, "realized_pnl": realized,
                    "charges_paid": charges},
    }


def _book(**strategies):
    return {"strategies": dict(strategies)}


def _total(book):
    return sum(float((s.get("capital") or {}).get("starting", 0.0) or 0.0)
               for s in book["strategies"].values())


#: The real 2026-12-01 state.
LIVE = {"GOLDM": 42_405.0, "SENSEX": 9_915.0, "NATURALGAS": 27_375.0}


# ======================================================== the target is derived
def test_the_target_is_the_account_rail_not_a_chosen_number(mod):
    from bots.execution import exposure
    from bots.execution.options_router import (
        MAX_PREMIUM_CHEST_FRACTION, chest_ceiling,
    )

    want = mod.target_chest()
    assert want == pytest.approx(
        exposure.MAX_TOTAL_PREMIUM / MAX_PREMIUM_CHEST_FRACTION)
    assert want == pytest.approx(144_300, abs=1)
    # At the target the per-cell cap equals the account rail, so past this
    # point the governor is the measured, approved ceiling.
    assert chest_ceiling(want) == pytest.approx(exposure.MAX_TOTAL_PREMIUM)


def test_the_account_rail_is_untouched(mod):
    """THE SAFETY ARGUMENT. If this ever fails, funding a chest really does
    raise total exposure and the tool's reasoning collapses."""
    from bots.execution import exposure
    from bots.execution.options_router import MAX_PREMIUM_CHEST_FRACTION

    assert exposure.MAX_TOTAL_PREMIUM == pytest.approx(47_619.05, abs=0.01)
    assert exposure.ACCOUNT_CAPITAL == 100_000.0
    assert exposure.DRAWDOWN_BUDGET_PCT == 8.0
    assert MAX_PREMIUM_CHEST_FRACTION == 0.33

    # ASK THE AST, NOT THE TEXT. A grep for "MAX_PREMIUM_CHEST_FRACTION ="
    # fires on the tool's own history-event string, which names the constant to
    # explain where the target came from - a rail firing on the prose that
    # documents the trap it guards, for the fifth time in this codebase.
    import ast

    guarded = {"MAX_TOTAL_PREMIUM", "MAX_PREMIUM_CHEST_FRACTION",
               "ACCOUNT_CAPITAL", "DRAWDOWN_BUDGET_PCT", "STOP_OUT_LOSS_PCT"}
    tree = ast.parse(TOOL.read_text(encoding="utf-8"))
    written = set()
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for t in targets:
            if isinstance(t, ast.Name):
                written.add(t.id)
            elif isinstance(t, ast.Attribute):
                written.add(t.attr)
    assert not (written & guarded), (
        f"the tool assigns risk constants: {sorted(written & guarded)}")


# ============================================================== the invariant
def test_a_transfer_creates_no_money(mod):
    """THE 2026-12-01 CASE, with its real numbers."""
    book = _book(
        ss=_strat("SessionShift", "ACTIVE", 100_000.0, 11_915.0, 343.45),
        er=_strat("EventRider", "ARCHIVED", 100_000.0, 375.0),
    )
    before = _total(book)
    transfers, _notes = mod.plan_book(book, LIVE)
    assert len(transfers) == 1
    assert transfers[0]["donor"] == "EventRider"
    assert transfers[0]["recipient"] == "SessionShift"
    assert transfers[0]["amount"] == pytest.approx(32_729, abs=1)

    mod.apply_transfers(book, transfers)
    assert _total(book) == pytest.approx(before)
    assert mod.chest_of(book["strategies"]["ss"]) == pytest.approx(144_300, abs=1)


def test_the_recipient_can_then_afford_the_lot(mod):
    from bots.execution.options_router import chest_ceiling

    book = _book(
        ss=_strat("SessionShift", "ACTIVE", 100_000.0, 11_915.0, 343.45),
        er=_strat("EventRider", "ARCHIVED", 100_000.0, 375.0),
    )
    transfers, _ = mod.plan_book(book, LIVE)
    mod.apply_transfers(book, transfers)
    assert chest_ceiling(mod.chest_of(book["strategies"]["ss"])) >= LIVE["GOLDM"]


def test_both_sides_of_a_transfer_are_recorded(mod):
    """mcx_portfolio's own rule: a chest change must be visible on the record,
    because a strategy with a wrong chest competes, wins, and never fills."""
    book = _book(
        ss=_strat("SessionShift", "ACTIVE", 100_000.0, 11_915.0, 343.45),
        er=_strat("EventRider", "ARCHIVED", 100_000.0, 375.0),
    )
    transfers, _ = mod.plan_book(book, LIVE)
    mod.apply_transfers(book, transfers)
    for key, word in (("ss", "received"), ("er", "released")):
        hist = book["strategies"][key]["history"]
        assert len(hist) == 1
        assert word in hist[0]["event"]
        assert "2026-12-01" in hist[0]["event"]
        assert "no synthetic cash" in hist[0]["event"]


# ================================================= who may give and who may take
def test_only_archived_strategies_donate(mod):
    """A live cell's chest is in use. Taking it would fix one starvation by
    causing another."""
    book = _book(
        ss=_strat("SessionShift", "ACTIVE", 100_000.0, 11_915.0, 343.45),
        rf=_strat("RangeFade", "ACTIVE", 100_000.0, 23_462.5, 145.71,
                  assets=("NATURALGAS",)),
    )
    transfers, notes = mod.plan_book(book, LIVE)
    assert transfers == []
    assert any("unfunded" in n for n in notes)
    assert any("No money was invented" in n for n in notes)


def test_a_parked_cell_is_neither_donor_nor_recipient(mod):
    """PARKED is reversible and still measured. Taking its chest would make
    un-parking impossible; funding it would fund a cell deliberately idle."""
    book = _book(
        pk=_strat("Parked", "PARKED", 100_000.0),
        er=_strat("EventRider", "ARCHIVED", 100_000.0),
    )
    transfers, _ = mod.plan_book(book, LIVE)
    assert transfers == []

    book2 = _book(
        ss=_strat("SessionShift", "ACTIVE", 100_000.0, 11_915.0, 343.45),
        pk=_strat("Parked", "PARKED", 500_000.0),
    )
    transfers2, notes2 = mod.plan_book(book2, LIVE)
    assert transfers2 == [], "a PARKED chest was raided"
    assert any("unfunded" in n for n in notes2)


def test_a_donor_is_never_taken_below_zero(mod):
    """A negative chest on a strategy that is later un-archived is exactly the
    2026-08-12 bug: it competes, wins and fills nothing."""
    book = _book(
        ss=_strat("SessionShift", "ACTIVE", 100_000.0, 11_915.0, 343.45),
        er=_strat("EventRider", "ARCHIVED", 5_000.0),
    )
    transfers, notes = mod.plan_book(book, LIVE)
    mod.apply_transfers(book, transfers)
    assert mod.chest_of(book["strategies"]["er"]) >= 0
    assert any("unfunded" in n for n in notes), "a partial fund went unreported"


def test_a_broke_cell_is_left_to_the_chest_audit(mod):
    """Zero or negative is a different finding and already CRITICAL there."""
    book = _book(
        br=_strat("Broke", "ACTIVE", 0.0, -50_000.0),
        er=_strat("EventRider", "ARCHIVED", 100_000.0),
    )
    transfers, notes = mod.plan_book(book, LIVE)
    assert transfers == []
    assert any("broke, not merely short" in n for n in notes)


# ===================================================== honesty about what it can
def test_an_affordable_cell_is_left_alone(mod):
    book = _book(
        mb=_strat("MacroBreakout", "ACTIVE", 100_000.0, 1_603.0,
                  assets=("NIFTY", "SENSEX")),
        er=_strat("EventRider", "ARCHIVED", 100_000.0),
    )
    transfers, _ = mod.plan_book(book, LIVE)
    assert transfers == []


def test_an_unverified_scope_is_not_funded(mod):
    """Funding against a price we could not read is how an approval inherits
    the wrong numbers."""
    book = _book(
        ss=_strat("SessionShift", "ACTIVE", 100_000.0, assets=("SILVERM",)),
        er=_strat("EventRider", "ARCHIVED", 100_000.0),
    )
    transfers, notes = mod.plan_book(book, {"GOLDM": 42_405.0})
    assert transfers == []
    assert any("UNVERIFIED" in n for n in notes)


def test_an_instrument_too_big_even_at_target_is_said_so(mod):
    """Not every refusal is a funding problem, and reshuffling capital for ever
    would never fix one that is not."""
    book = _book(
        ss=_strat("SessionShift", "ACTIVE", 144_300.0, assets=("GOLD",)),
        er=_strat("EventRider", "ARCHIVED", 500_000.0),
    )
    transfers, notes = mod.plan_book(book, {"GOLD": 250_000.0})
    assert transfers == []
    assert any("not a funding problem" in n for n in notes)


# ================================================== it refuses to race Hokage
def test_an_unknown_process_check_counts_as_running(mod, monkeypatch):
    """A RUNNING HOKAGE OVERWRITES THE BOOK FROM MEMORY, so a check that
    cannot answer must block the write, never allow it."""
    def boom(*a, **k):
        raise OSError("no powershell")

    monkeypatch.setattr(mod.subprocess if hasattr(mod, "subprocess") else mod,
                        "run", boom, raising=False)
    import subprocess as real
    monkeypatch.setattr(real, "run", boom)
    assert mod.hokage_is_running() is True


def test_apply_is_gated_on_the_process_and_on_a_backup(mod):
    src = TOOL.read_text(encoding="utf-8")
    body = src.split("def main(")[1]
    assert "hokage_is_running()" in body
    assert "REFUSING" in body
    assert "shutil.copy2" in body
    # And the total-unchanged guard must abort rather than warn.
    assert "No money may be" in body
    assert "return 1" in body.split("No money may be")[1][:200]


def test_showing_is_the_default(mod):
    src = TOOL.read_text(encoding="utf-8")
    assert '"--apply" in sys.argv' in src
    body = src.split("def main(")[1]
    assert "Shown only" in body


# ============================================ the live state it actually produced
#: Chests are opened and topped up in whole lakhs, so a book's total
#: `capital.starting` is a round multiple of this. What this TOOL moves is a
#: shortfall, and shortfalls are not round - the 2026-12-01 transfer moved
#: 32,728.60 - so a transfer leaves the total a whole number of lakhs and
#: money invented out of a shortfall does not.
SEED_LOT = 100_000


def _live_books() -> list[tuple[str, dict]]:
    """Both live books, where the brain is on this machine."""
    folder = pathlib.Path("C:/Hokage/hokage_brain/portfolio")
    return [(name, json.loads((folder / name).read_text(encoding="utf-8-sig")))
            for name in ("mcx_strategy_portfolio.json",
                         "strategy_portfolio.json")
            if (folder / name).exists()]


def _total_starting(book: dict) -> float:
    return sum(float((s.get("capital") or {}).get("starting", 0.0) or 0.0)
               for s in book["strategies"].values())


def _starved(book: dict, floor: float) -> list[str]:
    """ACTIVE cells whose CURRENT chest sits below `floor`.

    Current rather than starting: a cell can LOSE its way down to this, and a
    chest that cannot buy a lot is just as blocked however it got there.
    ARCHIVED cells are skipped because they cannot place an order at all, so
    their chest is a donor, not a fault.
    """
    out = []
    for key, s in book["strategies"].items():
        if s.get("status") != "ACTIVE":
            continue
        c = s.get("capital") or {}
        chest = (float(c.get("starting", 0.0) or 0.0)
                 + float(c.get("realized_pnl", 0.0) or 0.0)
                 - float(c.get("charges_paid", 0.0) or 0.0))
        if chest < floor:
            out.append(f"{s.get('name') or key} at {chest:,.2f}")
    return out


def test_an_invented_rupee_shows_up_as_a_remainder():
    """THE RAIL ITSELF, on books built for it rather than on the brain.

    The live check below cannot be proved by mutation - writing to
    C:/Hokage/hokage_brain to see a test go red is not a thing to do - so the
    arithmetic it depends on is proved here instead.
    """
    moved = _book(
        donor=_strat("donor", "ARCHIVED", 100_000.0 - 32_728.60),
        recipient=_strat("recipient", "ACTIVE", 100_000.0 + 32_728.60),
    )
    assert round(_total_starting(moved)) % SEED_LOT == 0, (
        "a one-for-one transfer must leave the total a whole number of lakhs")

    invented = _book(
        donor=_strat("donor", "ARCHIVED", 100_000.0),
        recipient=_strat("recipient", "ACTIVE", 100_000.0 + 32_728.60),
    )
    assert round(_total_starting(invented)) % SEED_LOT != 0, (
        "a rupee with no donor must leave a remainder behind")


def test_a_starved_cell_is_named_and_an_archived_one_is_not():
    """The other rail, likewise proved on a book made for it."""
    floor = 144_300.0
    named = _starved(_book(
        thin=_strat("thin", "ACTIVE", 100_000.0),
        bled=_strat("bled", "ACTIVE", 200_000.0, realized=-60_000.0),
        charged=_strat("charged", "ACTIVE", 150_000.0, charges=10_000.0),
        archived=_strat("archived", "ARCHIVED", 1_000.0),
        funded=_strat("funded", "ACTIVE", 200_000.0),
    ), floor)
    assert any(n.startswith("thin") for n in named)
    assert any(n.startswith("bled") for n in named), (
        "a cell that LOST its way below the floor is starved too")
    assert any(n.startswith("charged") for n in named), (
        "charges come out of the chest and can put it under the floor")
    assert not any(n.startswith("archived") for n in named), (
        "an archived cell cannot place an order, so its chest is not a fault")
    assert not any(n.startswith("funded") for n in named)


def test_the_real_books_conserve_what_this_tool_moved():
    """Reads the brain if present. Skipped where there is no brain.

    WHAT THIS USED TO ASSERT, AND WHY IT FELL. It pinned the MCX book's total
    at exactly 700,000 - the figure the 2026-12-01 transfer left - and on
    2026-12-14 it failed for a reason that has nothing to do with this tool:
    commit 02b2461 funded every cell +200,000 and opened two new ones, taking
    MCX to 2,300,000 and the index book to 1,000,000. Every rupee of that is
    accounted for (seven cells at +200,000 plus a new 200,000 cell) and none
    of it came from here.

    A constant cannot tell a deliberate re-funding from invented money, and
    pinning one here made this file's rail fire on somebody else's correct
    work. The roundness can tell them apart, it is what the module docstring
    promised all along, and it survives the next re-funding.
    """
    books = _live_books()
    if not books:
        pytest.skip("no brain on this machine")

    for name, book in books:
        total = _total_starting(book)
        assert total > 0, f"{name} carries no capital at all"
        assert round(total) % SEED_LOT == 0, (
            f"{name} total starting is {total:,.2f}, which is not a whole "
            f"number of lakhs: a transfer conserves a book's total, so the "
            f"remainder is money that came from nowhere")


def test_no_live_cell_sits_under_the_chest_that_stops_binding():
    """THE HALF THIS FILE NEVER ASSERTED. Its docstring has always promised
    that no live cell sits at a chest which cannot buy its cheapest scoped
    lot; nothing checked it, and the starvation it describes is the whole
    reason the tool exists - SessionShift won GOLDM five times and filled
    none.

    The floor is derived, never chosen: MAX_TOTAL_PREMIUM divided by
    MAX_PREMIUM_CHEST_FRACTION is the smallest chest whose own cap stops
    binding before the account rail does.
    """
    from bots.execution import exposure
    from bots.execution.options_router import MAX_PREMIUM_CHEST_FRACTION

    books = _live_books()
    if not books:
        pytest.skip("no brain on this machine")

    floor = exposure.MAX_TOTAL_PREMIUM / MAX_PREMIUM_CHEST_FRACTION
    starved = [f"{name}:{cell}"
               for name, book in books for cell in _starved(book, floor)]
    assert not starved, (
        f"live cells sitting under {floor:,.2f}, so their own chest cap binds "
        f"before the account rail and they can win an auction without being "
        f"able to fill it: {starved}")
