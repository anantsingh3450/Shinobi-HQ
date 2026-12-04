"""There was no way to say no, and no way to close a row reality had settled.

MEASURED 2026-12-04. Five proposals stood PENDING, the oldest a hundred days
old, and not one of them was a decision waiting:

    #1 08-26  RangeFade/NATURALGAS  gap 0.10->0.08   claimed hold t=+3.30,
                                                     today that cell is +0.46
    #2 09-22  archive MeanReversion on BANKNIFTY     already ARCHIVED
    #3 09-22  SessionShift/GOLDM    end 630->570     570 live since f208a76
    #4 10-30  archive RangeFade on NATURALGAS        justified on -0.63,
                                                     today +2.13 / +0.46
    #5 11-06  archive EventRider on NATURALGAS       already ARCHIVED

Two faults kept them there.

ONE: `apply_improvement_proposal` was the only verb in the class. There was no
way to record a rejection at all, so a change the commander declined had
nowhere to go but PENDING, for ever.

TWO: the "ALREADY DONE IS NOT FAILED" close, added 2026-11-10, was
UNREACHABLE. Its own comment names the two rows it was written for — "two of
three PENDING retirements named modules that fund_cells.py had already archived
on 11-09: EventRider and MeanReversion". On 2026-12-04, twenty-four days later,
both were STILL PENDING: the staleness gate stood in front of it and returned
False first. Neither row carries the current basis and neither ever will, so
the branch could never run for exactly the rows it existed for.

The staleness gate is RIGHT and still guards every real change. What was wrong
was its position: the already-done branch fires only when every target field
ALREADY matches the book, so it changes nothing by construction, and a
measurement basis is evidence for making a change, not for recording that one
already happened.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "src").is_dir() and (parent / "tests").is_dir():
            return parent
    raise AssertionError("could not find the repository root")


ROOT = _repo_root()
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from bots.improvement.improvement_bot import ImprovementBot  # noqa: E402
from hokage.memory.resolver import PathResolver              # noqa: E402
from hokage.research import proposals as _proposals           # noqa: E402

COMMANDER = "Commander Anant Singh"


class _Book:
    def __init__(self, strategies: dict) -> None:
        self.portfolio = {"strategies": strategies}
        self.saves = 0

    def save(self) -> None:
        self.saves += 1


def _book(status: str = "ACTIVE") -> _Book:
    return _Book({"strat-eventrider-mcx-v1":
                  {"status": status, "supported_assets": ["NATURALGAS"],
                   "history": []}})


def _bot(tmp_path, book: _Book) -> ImprovementBot:
    return ImprovementBot(portfolio_manager=book,
                          resolver=PathResolver(tmp_path))


def _row(*, basis, new_values=None, status=None) -> dict:
    """#5, verbatim in shape: an archive whose basis is not today's."""
    return {
        "proposal_id": "retire-132d49804c3e",
        "strategy_id": "strat-eventrider-mcx-v1",
        "strategy_name": "EventRider",
        "asset": "NATURALGAS",
        "timestamp": "2026-11-06T18:16:21+00:00",
        "action": "ARCHIVE_STRATEGY",
        "previous_values": {"status": "LIVE"},
        "new_values": new_values or {"status": "ARCHIVED",
                                     "asset": "NATURALGAS"},
        "rationale": "pooled -1.69 at n=512, 39.1% accuracy",
        "expected_improvement": 0.0,
        "status": status or _proposals.PENDING,
        "approving_commander": None,
        "applied_at": None,
        "actual_post_change_performance": None,
        "measured_geometry": basis,
    }


def _wire(bot, monkeypatch, row):
    saved: list = []
    monkeypatch.setattr(bot, "load_proposals", lambda: [row])
    monkeypatch.setattr(bot, "_save_proposals_atomic",
                        lambda ps: saved.append(ps))
    monkeypatch.setattr(bot, "_log_applied_improvement_immutable",
                        lambda p: None)
    return saved


# ============================================== 1. the unreachable close
#: The real #5: written before the basis stamp carried `funded3`, so stale.
STALE = "holdout-split+stop-per-cell+target+tradedbars+bar3.22"


def test_the_basis_on_the_real_rows_is_genuinely_stale():
    """Anchors every test below: if these ever read fresh, the fixtures have
    drifted away from the rows this file is about."""
    assert _proposals.is_stale(STALE) is True
    assert _proposals.is_stale(None) is True
    assert _proposals.is_stale(_proposals.stamp(3.22)) is False


@pytest.mark.parametrize("basis", [STALE, None])
def test_a_stale_row_whose_outcome_exists_is_now_closed(tmp_path, monkeypatch,
                                                        basis):
    """THE DEFECT. The book already reads ARCHIVED; the row still said PENDING
    because the staleness gate answered first."""
    book = _book("ARCHIVED")
    bot = _bot(tmp_path, book)
    row = _row(basis=basis)
    saved = _wire(bot, monkeypatch, row)

    assert bot.apply_improvement_proposal(row["proposal_id"], COMMANDER) is True
    assert row["status"] == _proposals.APPLIED
    assert row["already_in_target_state"] is True
    assert row["approving_commander"] == COMMANDER
    assert saved, "the ledger must be persisted"


def test_closing_an_already_done_row_changes_no_status(tmp_path, monkeypatch):
    """It records, it does not act. The book's status must be untouched —
    which it trivially is, because it already held the target value."""
    book = _book("ARCHIVED")
    bot = _bot(tmp_path, book)
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)
    bot.apply_improvement_proposal(row["proposal_id"], COMMANDER)
    assert book.portfolio["strategies"]["strat-eventrider-mcx-v1"]["status"] \
        == "ARCHIVED"


# ====================================== 2. the gate that must still hold
def test_a_stale_row_that_would_change_the_book_is_still_refused(
        tmp_path, monkeypatch):
    """THE GUARD. This is the whole reason the staleness gate exists, and the
    reorder must not have cost it: the module is ACTIVE, so applying would
    genuinely archive it on a retired measurement. Refused, book untouched."""
    book = _book("ACTIVE")
    bot = _bot(tmp_path, book)
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)

    assert bot.apply_improvement_proposal(row["proposal_id"], COMMANDER) is False
    assert book.portfolio["strategies"]["strat-eventrider-mcx-v1"]["status"] \
        == "ACTIVE"
    assert book.saves == 0, "nothing may be written on a refused application"
    assert row["status"] == _proposals.PENDING, "the row must stay open"


def test_an_unstamped_row_that_would_change_the_book_is_still_refused(
        tmp_path, monkeypatch):
    """ABSENT IS NOT FRESH. A row predating the stamp carries no basis, which
    must read as 'unknown', never as 'fine'."""
    book = _book("ACTIVE")
    bot = _bot(tmp_path, book)
    row = _row(basis=None)
    _wire(bot, monkeypatch, row)
    assert bot.apply_improvement_proposal(row["proposal_id"], COMMANDER) is False
    assert book.saves == 0


def test_a_fresh_row_still_applies_normally(tmp_path, monkeypatch):
    """The ordinary path, unaffected."""
    book = _book("ACTIVE")
    bot = _bot(tmp_path, book)
    row = _row(basis=_proposals.stamp(3.22))
    _wire(bot, monkeypatch, row)

    assert bot.apply_improvement_proposal(row["proposal_id"], COMMANDER) is True
    assert book.portfolio["strategies"]["strat-eventrider-mcx-v1"]["status"] \
        == "ARCHIVED"
    assert book.saves == 1


def test_a_tune_the_book_cannot_verify_is_not_claimed_as_done(
        tmp_path, monkeypatch):
    """#3's shape. `WINDOW_END_MIN` is a CODE constant, not a portfolio field,
    so the book cannot prove it. The already-done branch must NOT fire on a
    key the book simply does not carry — that would close a row by mistaking
    'absent' for 'equal'. It falls through and the staleness gate refuses it,
    which is the honest answer from this class."""
    book = _book("ACTIVE")
    bot = _bot(tmp_path, book)
    row = _row(basis=STALE, new_values={"WINDOW_END_MIN": 570})
    _wire(bot, monkeypatch, row)

    assert bot.apply_improvement_proposal(row["proposal_id"], COMMANDER) is False
    assert row["status"] == _proposals.PENDING
    assert "already_in_target_state" not in row


# ================================================== 3. saying no at all
def test_a_proposal_can_finally_be_rejected(tmp_path, monkeypatch):
    """THE MISSING VERB. #1 and #4 had their evidence reverse sign and there
    was no way to record that."""
    book = _book("ACTIVE")
    bot = _bot(tmp_path, book)
    row = _row(basis=STALE)
    saved = _wire(bot, monkeypatch, row)

    assert bot.resolve_proposal(
        row["proposal_id"], COMMANDER, _proposals.REJECTED,
        "justified on -0.63; today the cell measures +0.46 on both halves",
    ) is True
    assert row["status"] == _proposals.REJECTED
    assert row["approving_commander"] == COMMANDER
    assert saved


def test_a_rejection_never_touches_the_book(tmp_path, monkeypatch):
    """Bookkeeping carries no gates BECAUSE it makes no change. If it could
    write a portfolio, skipping those gates would be a hole."""
    book = _book("ACTIVE")
    bot = _bot(tmp_path, book)
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)
    bot.resolve_proposal(row["proposal_id"], COMMANDER,
                         _proposals.REJECTED, "evidence reversed")
    assert book.saves == 0
    assert book.portfolio["strategies"]["strat-eventrider-mcx-v1"]["status"] \
        == "ACTIVE"


def test_the_closure_record_says_how_it_was_verified(tmp_path, monkeypatch):
    """An APPLIED row closed because a CONSTANT was edited by hand is not the
    same evidence as one the book can prove, and the ledger has to show
    which."""
    bot = _bot(tmp_path, _book("ACTIVE"))
    row = _row(basis=None, new_values={"WINDOW_END_MIN": 570})
    _wire(bot, monkeypatch, row)
    bot.resolve_proposal(row["proposal_id"], COMMANDER, _proposals.APPLIED,
                         "570 live since commit f208a76 (2026-09-22)",
                         applied_at="2026-09-22", verified_by="commit")
    rec = row["actual_post_change_performance"]
    assert rec["verified_by"] == "commit"
    assert rec["changed_the_book"] is False
    assert rec["basis_on_the_row"] is None
    assert "f208a76" in rec["closed_because"]
    assert row["applied_at"] == "2026-09-22"


def test_applied_at_is_not_invented(tmp_path, monkeypatch):
    """EventRider's archival can only be bracketed to 10-30..12-01 from the
    dated portfolio backups. A close is not a licence to stamp a date nobody
    measured."""
    bot = _bot(tmp_path, _book("ACTIVE"))
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)
    bot.resolve_proposal(row["proposal_id"], COMMANDER, _proposals.APPLIED,
                         "already ARCHIVED; the date is not on record",
                         verified_by="book")
    assert row["applied_at"] is None


def test_no_new_status_word_may_be_invented(tmp_path, monkeypatch):
    """`proposals.py` exists because two spellings of PENDING made measured
    proposals invisible for weeks. A SUPERSEDED row would be invisible to
    every `status IN (...)` check in the codebase instead of closed."""
    bot = _bot(tmp_path, _book("ACTIVE"))
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)
    for bad in ("SUPERSEDED", "CLOSED", "MOOT", "pending", ""):
        with pytest.raises(ValueError):
            bot.resolve_proposal(row["proposal_id"], COMMANDER, bad, "why")


def test_a_close_needs_a_reason(tmp_path, monkeypatch):
    bot = _bot(tmp_path, _book("ACTIVE"))
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)
    for bad in ("", "   ", None):
        with pytest.raises(ValueError):
            bot.resolve_proposal(row["proposal_id"], COMMANDER,
                                 _proposals.REJECTED, bad)


def test_a_close_needs_a_named_commander(tmp_path, monkeypatch):
    """Same rule as applying: the ledger records WHO decided."""
    bot = _bot(tmp_path, _book("ACTIVE"))
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)
    for bad in ("", "   ", None):
        with pytest.raises(ValueError):
            bot.resolve_proposal(row["proposal_id"], bad,
                                 _proposals.REJECTED, "why")


def test_a_closed_row_is_not_reopened(tmp_path, monkeypatch):
    """Rewriting a decided row would let a later pass overturn the
    commander's verdict silently."""
    bot = _bot(tmp_path, _book("ACTIVE"))
    row = _row(basis=STALE, status=_proposals.REJECTED)
    _wire(bot, monkeypatch, row)
    assert bot.resolve_proposal(row["proposal_id"], COMMANDER,
                                _proposals.APPLIED, "second thoughts") is False
    assert row["status"] == _proposals.REJECTED


def test_an_unknown_proposal_id_is_refused(tmp_path, monkeypatch):
    bot = _bot(tmp_path, _book("ACTIVE"))
    row = _row(basis=STALE)
    _wire(bot, monkeypatch, row)
    assert bot.resolve_proposal("sweep-nope", COMMANDER,
                                _proposals.REJECTED, "why") is False
