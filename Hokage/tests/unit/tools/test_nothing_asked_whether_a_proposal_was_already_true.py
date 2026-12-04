"""Three proposals described changes already in force, and nothing ever looked.

MEASURED 2026-12-04. Five rows stood PENDING. Replayed through the reconciler
this file tests, the five sort exactly as the hand analysis did:

    ALREADY TRUE  retire-d77bc395  72d  MeanReversion/BANKNIFTY  book: ARCHIVED
    ALREADY TRUE  sweep-88f7a75b   72d  SessionShift/GOLDM       code: 570
    ALREADY TRUE  retire-132d4980  27d  EventRider/NATURALGAS    book: ARCHIVED
    WAITING       sweep-e9ddbcd6   99d  RangeFade/NATURALGAS     gap 0.1 != 0.08
    WAITING       retire-87965e0b  34d  RangeFade/NATURALGAS     ACTIVE != ARCHIVED

No audit, alarm or report had ever compared a PENDING row to the live state, so
the three settled rows simply aged — two of them settled by `fund_cells.py` on
2026-11-09 and left standing for twenty-four more days.

THREE VERDICTS, NOT TWO. "I cannot tell" is a real answer here, and collapsing
it into either of the others is the failure being guarded: UNVERIFIABLE must
never read as SETTLED, because a close is a claim about reality and an
unchecked claim is what produced this state.

AND THE FIRST RUN CAUGHT A DEFECT IN ITS OWN CALLER. With
`portfolio_manager=None` — an accepted shape in this repo — `portfolio_managers`
was `[None, book, book]`, because `extra` was filtered for None and the primary
never was. `_find_strategy` raised AttributeError on the FIRST element and never
reached the real books, so all three retirement rows came back CANNOT CHECK. The
tool was honest about a caller that could not have been right.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
for _p in (ROOT / "src", ROOT / "tools" / "ops", ROOT / "tools" / "research"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import proposal_reconcile as R                               # noqa: E402
from hokage.research import proposals as _proposals           # noqa: E402


def _ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _row(pid, strategy_id, new_values, *, action="ARCHIVE_STRATEGY",
         asset="NATURALGAS", age=30, status=None, name="Mod"):
    return {
        "proposal_id": pid,
        "strategy_id": strategy_id,
        "strategy_name": name,
        "asset": asset,
        "timestamp": _ago(age),
        "action": action,
        "previous_values": {},
        "new_values": new_values,
        "rationale": "",
        "expected_improvement": 0.0,
        "status": status or _proposals.PENDING,
        "approving_commander": None,
        "applied_at": None,
        "actual_post_change_performance": None,
        "measured_geometry": None,
    }


def _finder(book: dict):
    def find(strategy_id):
        return ("book", book.get(strategy_id))
    return find


def _verdicts(rows, **kw):
    return {f.proposal_id: f.verdict for f in R.reconcile(rows, **kw)}


# ================================================== status rows, via the book
def test_a_retirement_whose_module_is_already_archived_reads_settled():
    """retire-132d4980's shape: the book already says ARCHIVED."""
    rows = [_row("retire-1", "strat-eventrider-mcx-v1",
                 {"status": "ARCHIVED", "asset": "NATURALGAS"})]
    book = {"strat-eventrider-mcx-v1": {"status": "ARCHIVED"}}
    f, = R.reconcile(rows, find_strategy=_finder(book))
    assert f.verdict == R.SETTLED
    assert f.source == "book"
    assert f.matched == {"status": "ARCHIVED"}
    assert "already reads" in f.detail


def test_a_retirement_the_book_disagrees_with_reads_open():
    """retire-87965e0b: RangeFade is still ACTIVE, so it is a real decision —
    one whose evidence has since reversed, but that is a separate question."""
    rows = [_row("retire-2", "strat-rangefade-mcx-v1", {"status": "ARCHIVED"})]
    book = {"strat-rangefade-mcx-v1": {"status": "ACTIVE"}}
    f, = R.reconcile(rows, find_strategy=_finder(book))
    assert f.verdict == R.OPEN
    assert "status is 'ACTIVE', wants 'ARCHIVED'" in f.detail


def test_a_strategy_in_no_book_cannot_be_checked():
    """UNVERIFIABLE, never SETTLED. This is also the exact symptom of the
    None-primary defect below."""
    rows = [_row("retire-3", "strat-nowhere-v1", {"status": "ARCHIVED"})]
    f, = R.reconcile(rows, find_strategy=_finder({}))
    assert f.verdict == R.UNVERIFIABLE
    assert "no portfolio book" in f.detail


def test_a_lookup_that_raises_is_not_a_pass():
    """`_find_strategy` raised AttributeError for real on 2026-12-04. An
    exception must become CANNOT CHECK, not a silent SETTLED."""
    def boom(_):
        raise AttributeError("'NoneType' object has no attribute 'portfolio'")
    rows = [_row("retire-4", "strat-eventrider-mcx-v1", {"status": "ARCHIVED"})]
    f, = R.reconcile(rows, find_strategy=boom)
    assert f.verdict == R.UNVERIFIABLE


def test_without_a_finder_a_status_row_is_not_guessed():
    rows = [_row("retire-5", "strat-eventrider-mcx-v1", {"status": "ARCHIVED"})]
    f, = R.reconcile(rows)
    assert f.verdict == R.UNVERIFIABLE


# ============================================== the asset key is not a target
def test_asset_is_scope_and_never_a_field_to_match():
    """`new_values` carries `asset` as SCOPE. Counting it as a target would let
    a row close itself on the one key that is ALWAYS already true.

    THE DISCRIMINATING CASE, and the first draft of this test did not have it.
    It paired a matching `asset` with a DIFFERING `status`, which reads OPEN
    whether or not `asset` is counted - so the test passed with the rule
    reverted and proved nothing. The case that separates them is a row whose
    only matching key is `asset`: counted, it reads SETTLED and the row closes
    on nothing at all.
    """
    rows = [_row("retire-6", "strat-x", {"asset": "NATURALGAS"})]
    book = {"strat-x": {"asset": "NATURALGAS"}}
    f, = R.reconcile(rows, find_strategy=_finder(book))
    assert f.verdict != R.SETTLED, (
        "a row whose only match is its own scope is not settled")
    assert f.verdict == R.UNVERIFIABLE

    # And with a real target beside it, the scope key must not pad the count.
    rows = [_row("retire-6b", "strat-x", {"status": "ARCHIVED",
                                          "asset": "NATURALGAS"})]
    book = {"strat-x": {"status": "ACTIVE", "asset": "NATURALGAS"}}
    f, = R.reconcile(rows, find_strategy=_finder(book))
    assert f.verdict == R.OPEN
    assert "asset" not in f.detail, (
        "scope must not appear in the list of fields that differ")


def test_a_row_naming_no_field_is_unverifiable():
    rows = [_row("retire-7", "strat-x", {"asset": "NATURALGAS"})]
    f, = R.reconcile(rows, find_strategy=_finder({"strat-x": {}}))
    assert f.verdict == R.UNVERIFIABLE
    assert "no field to change" in f.detail


# ================================================== knob rows, via the code
class _Module:
    module_id = "entry-fake-v1"
    WINDOW_END_MIN = 630
    WINDOW_END_MIN_BY_ASSET = {"GOLDM": 570}
    MAX_TREND_GAP_PCT = 0.12
    MAX_TREND_GAP_PCT_BY_ASSET = {"NATURALGAS": 0.10}
    TUNABLES = {
        "WINDOW_END_MIN": {"values": (570, 630),
                           "per_asset": "WINDOW_END_MIN_BY_ASSET"},
        "MAX_TREND_GAP_PCT": {"values": (0.08, 0.10),
                              "per_asset": "MAX_TREND_GAP_PCT_BY_ASSET"},
    }


@pytest.fixture
def fake_modules(monkeypatch):
    monkeypatch.setattr(R, "_modules", lambda: {"entry-fake-v1": _Module()})


def test_a_knob_already_in_force_reads_settled(fake_modules):
    """sweep-88f7a75b exactly: WINDOW_END_MIN 630 -> 570, and the PER-ASSET
    table already holds 570 for GOLDM. Reading the class scalar (630) would
    have called this OPEN and the row would still be standing."""
    rows = [_row("sweep-1", "entry-fake-v1", {"WINDOW_END_MIN": 570},
                 action="TUNE_PARAMETER", asset="GOLDM")]
    f, = R.reconcile(rows)
    assert f.verdict == R.SETTLED
    assert f.source == "code"
    assert "570" in f.detail


def test_a_knob_that_differs_reads_open(fake_modules):
    """sweep-e9ddbcd6: production uses 0.10 for NATURALGAS, the row wants
    0.08."""
    rows = [_row("sweep-2", "entry-fake-v1", {"MAX_TREND_GAP_PCT": 0.08},
                 action="TUNE_PARAMETER", asset="NATURALGAS")]
    f, = R.reconcile(rows)
    assert f.verdict == R.OPEN
    assert "0.1" in f.detail and "0.08" in f.detail


def test_the_per_asset_override_is_what_is_compared(fake_modules):
    """An asset with NO override falls back to the class scalar, and the two
    must not be confused: 570 is live for GOLDM and not for SILVERM."""
    rows = [_row("sweep-3", "entry-fake-v1", {"WINDOW_END_MIN": 570},
                 action="TUNE_PARAMETER", asset="SILVERM")]
    f, = R.reconcile(rows)
    assert f.verdict == R.OPEN, "SILVERM still runs the 630 class default"


def test_a_knob_the_module_does_not_declare_cannot_be_checked(fake_modules):
    """Resolving an undeclared knob would mean reading an attribute that may
    not exist and treating absence as a value."""
    rows = [_row("sweep-4", "entry-fake-v1", {"NOT_A_KNOB": 1},
                 action="TUNE_PARAMETER", asset="GOLDM")]
    f, = R.reconcile(rows)
    assert f.verdict == R.UNVERIFIABLE
    assert "NOT_A_KNOB" in f.detail


def test_a_strat_id_on_a_knob_row_is_the_namespace_trap(fake_modules):
    """Retirement rows carry strat-*, sweep rows carry entry-*. Keying one on
    the other is how the FUNDED bar never reached the audit."""
    rows = [_row("sweep-5", "strat-sessionshift-mcx-v1",
                 {"WINDOW_END_MIN": 570},
                 action="TUNE_PARAMETER", asset="GOLDM")]
    f, = R.reconcile(rows)
    assert f.verdict == R.UNVERIFIABLE
    assert "namespace" in f.detail


# =========================================================== what it will not do
def test_only_pending_rows_are_examined():
    """A closed row is not re-opened or re-judged."""
    rows = [_row("retire-8", "strat-x", {"status": "ARCHIVED"},
                 status=_proposals.REJECTED),
            _row("retire-9", "strat-x", {"status": "ARCHIVED"},
                 status=_proposals.APPLIED)]
    assert R.reconcile(rows, find_strategy=_finder({"strat-x": {}})) == []


def test_it_closes_nothing():
    """REPORTS ONLY. Closing a row records the commander's verdict and stays
    his. If this module ever writes, that has to be a deliberate decision
    rather than a drift.

    ASKED OF THE AST, NOT THE TEXT. The first draft swept the source for the
    substrings and fired on the module's own DOCSTRING, which names
    `resolve_proposal` precisely to say that closing is not this file's job.
    That is the seventh time a text rail in this repo has fired on the prose
    explaining the trap it guards - strip the comments or ask the tree.
    """
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(R))
    forbidden = {"resolve_proposal", "_save_proposals_atomic",
                 "apply_improvement_proposal", "save", "commit", "executemany"}
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute):
                called.add(fn.attr)
            elif isinstance(fn, ast.Name):
                called.add(fn.id)
    assert not (called & forbidden), (
        f"this module must only read, but it calls {called & forbidden}")

    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "sqlite3" not in imported, (
        "a reporting check has no business opening the ledger directly")


def test_the_rendering_names_the_age():
    """A row's AGE is the finding. "73-104 days" is what made this a defect
    rather than a backlog."""
    rows = [_row("retire-10", "strat-x", {"status": "ARCHIVED"}, age=104)]
    out = R.render(R.reconcile(rows, find_strategy=_finder(
        {"strat-x": {"status": "ARCHIVED"}})))
    assert "104d old" in out
    assert "ALREADY TRUE" in out


def test_an_empty_queue_renders_nothing():
    """No section at all when nothing is standing - the audit report must not
    grow a permanent empty heading."""
    assert R.render([]) == ""


def test_cannot_check_is_never_sold_as_a_reason_to_close():
    rows = [_row("retire-11", "strat-nowhere-v1", {"status": "ARCHIVED"})]
    out = R.render(R.reconcile(rows, find_strategy=_finder({})))
    assert "CANNOT CHECK" in out
    assert "not an argument for closing" in out


# ================================= the defect this found in its own caller
def test_a_none_primary_book_no_longer_poisons_every_lookup():
    """`portfolio_manager=None` is an accepted shape in this repo. It used to
    make portfolio_managers `[None, book, book]`, and `_find_strategy` raised
    on the first element before reaching either real book."""
    from bots.improvement.improvement_bot import ImprovementBot
    from hokage.memory.resolver import PathResolver
    import tempfile

    class _Book:
        def __init__(self, strategies):
            self.portfolio = {"strategies": strategies}

        def save(self):
            pass

    mcx = _Book({"strat-eventrider-mcx-v1": {"status": "ARCHIVED"}})
    with tempfile.TemporaryDirectory() as tmp:
        bot = ImprovementBot(portfolio_manager=None,
                             resolver=PathResolver(Path(tmp)),
                             extra_portfolio_managers=[mcx])
        assert bot.portfolio_managers == [mcx], (
            "a None primary must be filtered, not carried")
        manager, strat = bot._find_strategy("strat-eventrider-mcx-v1")
        assert manager is mcx
        assert strat == {"status": "ARCHIVED"}
        assert bot._find_strategy("strat-nothing") == (None, None)


def test_the_primary_and_the_extras_obey_the_same_none_rule():
    from bots.improvement.improvement_bot import ImprovementBot
    from hokage.memory.resolver import PathResolver
    import tempfile

    class _Book:
        def __init__(self):
            self.portfolio = {"strategies": {}}

    a = _Book()
    with tempfile.TemporaryDirectory() as tmp:
        res = PathResolver(Path(tmp))
        assert ImprovementBot(portfolio_manager=None, resolver=res,
                              extra_portfolio_managers=[None]
                              ).portfolio_managers == []
        # Dedup unchanged: the same book passed twice is searched once.
        assert ImprovementBot(portfolio_manager=a, resolver=res,
                              extra_portfolio_managers=[a, None]
                              ).portfolio_managers == [a]
