"""A default verdict replaced a measured one, 128 milliseconds later.

2026-12-04, GOLDM26DEC126000PE. Two lines in the log, from the same exit:

    17:04:57.613  Exit reason recorded: Underlying Thesis Stop: GOLDM moved
                  427.00 against position (>= 3.0 x ATR 132.43)
    17:04:57.741  Exit reason recorded: Kakashi Risk Analysis: Loss triggered
                  on GOLDM26DEC126000PE. Causes: Trend reversal invalidation
                  under structural consolidation

The ledger kept the second. Both writers aim at `positions.failure_reason`:
the exit path writes the mechanism, then `_log_post_mortem_failure` runs on a
loss and wrote its narrative over the top.

WHAT MAKES IT WORSE THAN A TIE. "Trend reversal invalidation under structural
consolidation" is Kakashi's FALLBACK - the clause it emits when none of its
causes matched. So the field lost a precise, measured, true sentence and
gained one that means almost nothing, and it only ever happens on losses,
which are the rows where the mechanism is worth the most.

7 of 7 losses since the recorder was fixed on 2026-11-09 read that way. 3 of 3
wins kept their mechanism, because no second writer runs on a win - which is
why this looked like a working fix for three weeks.

SCOPE, HONESTLY. The measurement is NOT affected: `exit_lab` classifies from
`decision_outcomes.exit_reason`, a different table no post-mortem touches, and
it is clean across all 137 rows. `positions.failure_reason` is what the
dashboard and the plain-English end-of-day report fall back to. So the only
reader being handed a default verdict in place of a measured one was the
commander - the same shape as the 2026-11-?? review grades, where a default
grade WAS a fabricated verdict.

THE FIX IS TO APPEND, NOT TO CHOOSE. Kakashi's reasons are worth keeping; they
name slippage drag and IV collapse, which the mechanism does not. The
mechanism goes first because that is the prefix every reader greps.
"""
from __future__ import annotations

import ast
import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "src"))

BOT = ROOT / "src" / "bots" / "autonomous" / "autonomous_bot.py"

from bots.portfolio.models import Account, Position  # noqa: E402
from bots.portfolio.models import TradeDirection, TradeStatus  # noqa: E402

#: The real string, from the real exit. Nothing secret in it.
MECHANISM = ("Underlying Thesis Stop: GOLDM moved 427.00 against position "
             "(>= 3.0 x ATR 132.43)")
FALLBACK = "Trend reversal invalidation under structural consolidation"


class _Store:
    def __init__(self, accounts: dict[str, Account]):
        self.accounts = accounts
        self.saves: list[str] = []

    def load_account(self, account_id: str) -> Account:
        return self.accounts[account_id]

    def save_account(self, account: Account) -> None:
        self.saves.append(account.account_id)


class _Venue:
    def __init__(self, account_id: str):
        self._account_id = account_id


class _Orchestrator:
    """Shaped like the real pipeline: `mcx_venue` is its own attribute.

    See test_the_ledger_records_why_a_position_closed - a double that puts the
    MCX account in `paper_venues` tests the double, not the system.
    """

    def __init__(self, store, account_ids):
        self.portfolio_store = store
        self.paper_venue = _Venue(account_ids[0])
        self.mcx_venue = (_Venue(account_ids[1])
                          if len(account_ids) > 1 else None)
        self.paper_venues = {}


def _position(reason: str | None = None) -> Position:
    """Today's losing GOLDM leg, to the rupee."""
    return Position(
        position_id="1e1b86b8-7d82-4b73-bea9-046f6cfd6179",
        market="GOLDM26DEC126000PE", direction=TradeDirection.LONG,
        quantity=10.0, entry_price=3952.0, current_price=3897.5,
        unrealized_pnl=0.0, realized_pnl=-545.0, status=TradeStatus.CLOSED,
        opened_at=dt.datetime(2026, 12, 4, 17, 0, 49),
        closed_at=dt.datetime(2026, 12, 4, 17, 4, 56),
        failure_reason=reason)


@pytest.fixture
def bot():
    from bots.autonomous.autonomous_bot import AutonomousTradingBot

    class Stub:
        _record_exit_reason = AutonomousTradingBot._record_exit_reason
        _paper_account_ids = AutonomousTradingBot._paper_account_ids

    stub = Stub()

    def _wire(position: Position) -> Position:
        account = Account(account_id="paper_mcx", initial_balance=100000.0,
                          cash=100000.0, currency="INR",
                          positions={position.position_id: position})
        stub.orchestrator = _Orchestrator(
            _Store({"paper_mcx": account}), ["paper_mcx"])
        return position

    stub.wire = _wire
    return stub


# ================================================== the regression that bit
def test_the_narrative_no_longer_erases_the_mechanism(bot):
    """The exact sequence from 17:04:57 today, in order."""
    pos = bot.wire(_position())

    assert bot._record_exit_reason("GOLDM26DEC126000PE", MECHANISM)
    assert bot._record_exit_reason(
        "GOLDM26DEC126000PE", f"Kakashi: {FALLBACK}", append=True)

    assert MECHANISM in pos.failure_reason, (
        "the measured reason was overwritten again")
    assert FALLBACK in pos.failure_reason, (
        "Kakashi's causes are worth keeping too")


def test_the_mechanism_stays_at_the_front(bot):
    """Readers grep this field by prefix.

    `exit_lab`, `theta_lab` and `line_drop_cost` all key off the start of the
    string (`PHANTOM%`, `TARGET_HIT`, ...). An appended narrative must not
    become the prefix.
    """
    pos = bot.wire(_position())
    bot._record_exit_reason("GOLDM26DEC126000PE", "TARGET_HIT: premium 4353.00")
    bot._record_exit_reason("GOLDM26DEC126000PE", "Kakashi: drag", append=True)

    assert pos.failure_reason.startswith("TARGET_HIT")


def test_appending_twice_does_not_stack_duplicates(bot):
    """The exit loop can revisit a symbol; a retry must be idempotent."""
    pos = bot.wire(_position())
    bot._record_exit_reason("GOLDM26DEC126000PE", MECHANISM)
    for _ in range(3):
        assert bot._record_exit_reason(
            "GOLDM26DEC126000PE", "Kakashi: drag of 3.18%", append=True)

    assert pos.failure_reason.count("Kakashi") == 1


def test_append_onto_nothing_writes_the_narrative_alone(bot):
    """The mechanism write can MISS.

    It logs an error and returns False when no ledger position matches the
    symbol - the 2026-11-11 MCX case. If that happened, appending must still
    leave the row saying something rather than nothing.
    """
    pos = bot.wire(_position())

    assert bot._record_exit_reason(
        "GOLDM26DEC126000PE", "Kakashi: drag", append=True)
    assert pos.failure_reason == "Kakashi: drag"


def test_a_plain_write_still_replaces(bot):
    """`append` is opt-in.

    The exit path's own write must keep overwriting, because a position can be
    reopened in the same contract (today's GOLDM did exactly that, 25 minutes
    later) and the startup-cleanup note must be replaceable by a real exit.
    """
    pos = bot.wire(_position(reason="Startup cleanup: stale OPEN position"))

    assert bot._record_exit_reason("GOLDM26DEC126000PE", MECHANISM)
    assert pos.failure_reason == MECHANISM


def test_a_phantom_annotation_still_survives_an_append(bot):
    """The 292 rows from the 2026-07-15 runaway are the audit record.

    The guard that protects them lives in the match filter, so it must hold on
    the append path too - otherwise the new argument quietly re-opens a door
    that was deliberately shut.
    """
    pos = bot.wire(_position(
        reason="PHANTOM: minted by the 2026-07-15 reduce-only exit runaway"))

    assert bot._record_exit_reason(
        "GOLDM26DEC126000PE", "Kakashi: drag", append=True) is False
    assert pos.failure_reason.startswith("PHANTOM")
    assert "Kakashi" not in pos.failure_reason


# ============================================== the shape of it, at the source
def test_the_post_mortem_appends():
    """Pinned in the source, because the call is one keyword away from the bug.

    `_log_post_mortem_failure` runs AFTER the mechanism is written, every time,
    on every loss. A future edit that drops `append=True` restores the exact
    defect with no test failing anywhere else.
    """
    tree = ast.parse(BOT.read_text(encoding="utf-8"))
    target = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            if node.name == "_log_post_mortem_failure":
                target = node
    assert target is not None, "_log_post_mortem_failure not found"

    calls = [n for n in ast.walk(target)
             if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)
             and n.func.attr == "_record_exit_reason"]
    assert calls, "the post-mortem no longer records its reason at all"
    for call in calls:
        kwargs = {k.arg for k in call.keywords}
        assert "append" in kwargs, (
            "the post-mortem writes without append=True, which overwrites the "
            "exit mechanism - the 2026-12-04 defect")
