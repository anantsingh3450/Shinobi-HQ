"""A floor at entry is not protection, it is a guaranteed small loss.

COMMANDER-APPROVED 2026-12-08 ("do the floor"). Until then the protective
level was `max(peak x 0.90, entry)`, armed once peak cleared +5%. Two
consequences, both measured:

  - between peak +5% and peak +11.1% the floor sat EXACTLY at entry, so a
    winner that round-tripped realised zero gross and -87 net;
  - below peak +5% there was no floor at all.

MEASURED over 32 positions holding a per-minute premium path
(`premium_path.position_marks`), matched to the ledger for size and charges,
forward-walking with no lookahead:

    actual net over the 32                            -6,172
    positions that peaked >= +4% and exited <= 0          10
      what they were worth at their peaks            +16,500
      what they actually realised, net               -12,284

    arm +2% floor +1%   fired 13/32   delta  +11,555
      train n=15 +5,537    HOLD-OUT n=17 +6,018
    arm +3% floor +1.5% fired 13/32   delta   +7,850
      train n=15 +6,135    HOLD-OUT n=17 +1,715   <- collapses, rejected

+2%/+1% was taken because its out-of-sample delta exceeds its in-sample one,
and because the single largest contributor (+6,070, 2026-11-02) sits in the
train half: the hold-out earns +6,018 without it, on 8 fires that all helped.

THE MECHANISM ACCOUNTS FOR ALL TEN, which is why the fix is the floor and not
the entry signal:

    peaked +4.53%, +4.93%    -> never armed, no floor at all
    peaked +5.02% .. +9.38%  -> armed, floor at entry, exited -0.16% to -8.02%

WHAT IT COSTS. Of the 13 fires, 12 helped (+14,180) and one hurt: a NATURALGAS
call that dipped through the early floor and recovered to +10.07%, costing
-2,625. That is exactly the shake-out the August 2026 arming comment
predicted when it refused the sweep's optimum, on the grounds that "MFE
records the peak and not the path". The path now exists, the shake-out is
priced, and it is 1 in 13.

The 10-15% oscillation band is still real, which is why this is +2% and not
the +0.5% that comment rightly refused.
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from bots.autonomous.autonomous_bot import AutonomousTradingBot
from integrations.brokers.models import OrderSide

ENTRY = 4026.50          # the 2026-12-07 GOLDM put, which peaked +3.01%
QTY = 10.0


@pytest.fixture
def bot():
    b = AutonomousTradingBot.__new__(AutonomousTradingBot)
    b.intraday_override = {}
    b._get_validated_live_price = MagicMock(return_value=(None, "no data"))
    b._now_ist = lambda: datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc)
    return b


def _walk(bot, prices, entry=ENTRY, qty=QTY, symbol="GOLDM26DEC129000PE"):
    """Feed a price path through the ladder, one poll at a time.

    Returns (fired, reason, floor_at_each_step). The tracking dict is reused
    across polls exactly as the live loop reuses it, because the ratchet and
    the peak both live in there.
    """
    tracking = {"entry_price": entry, "peak_price": entry}
    floors = []
    for px in prices:
        hit, reason, tracking = bot._evaluate_cascading_exits(
            symbol=symbol, side=OrderSide.BUY, quantity=qty,
            average_price=entry, current_price=px, tracking=tracking,
            is_tick=True, venue=None)
        floors.append(tracking.get("stop_price"))
        if hit:
            return True, reason, floors
    return False, "", floors


# ===================================================== the constants themselves
def test_the_two_constants_are_what_was_approved():
    """Pinned so a silent edit is a failing test and not a quiet drawdown."""
    assert AutonomousTradingBot._OPTION_TRAIL_ARM_PCT == 0.02
    assert AutonomousTradingBot._OPTION_PROFIT_FLOOR_PCT == 0.01


def test_the_giveback_fraction_was_not_touched():
    """The trailing rung is commander-approved from 2026-08-06 and sits at the
    bottom of a measured 10-15% oscillation band. This change lowers the arm
    and raises the floor; it does not widen the giveback."""
    assert AutonomousTradingBot._OPTION_TRAIL_LOCK_FRACTION == 0.10


def test_the_floor_is_strictly_above_entry():
    """THE WHOLE POINT. A floor AT entry loses the round trip by construction:
    87 of charges on a zero-gross exit."""
    assert AutonomousTradingBot._OPTION_PROFIT_FLOOR_PCT > 0.0


# ======================================================== the rung's shape
@pytest.mark.parametrize("peak_pct,expected_floor_pct", [
    (2.0, 1.0),        # the moment it arms
    (5.0, 1.0),        # where the OLD rung armed, and held entry
    (9.4, 1.0),        # the worst measured giveback (2026-12-04, +9.38%)
    (11.1, 1.0),       # where peak x 0.90 finally reaches entry
    (12.2, 1.0),       # ...and where it reaches entry x 1.01
    (15.0, 3.5),       # above that the trailing rung takes over
    (25.0, 12.5),
])
def test_the_floor_level_by_peak(peak_pct, expected_floor_pct):
    """max(peak x 0.90, entry x 1.01), computed off the real constants."""
    peak = ENTRY * (1 + peak_pct / 100)
    floor = max(peak * (1 - AutonomousTradingBot._OPTION_TRAIL_LOCK_FRACTION),
                ENTRY * (1 + AutonomousTradingBot._OPTION_PROFIT_FLOOR_PCT))
    assert floor / ENTRY - 1.0 == pytest.approx(expected_floor_pct / 100,
                                                abs=1e-4)


def test_a_peak_below_the_arm_sets_no_profit_floor(bot):
    """+1.9% is not a real move. Nothing arms, and the stored floor stays
    below entry where the entry path seeded it."""
    fired, _, floors = _walk(bot, [ENTRY * 1.019, ENTRY * 1.005])
    assert not fired
    assert all(f is None or f < ENTRY for f in floors if f is not None)


def test_the_round_trip_that_used_to_pay_nothing_now_pays(bot):
    """The 2026-12-07 shape: up +2%, back to flat.

    Under the old rung this peaked below +5%, armed nothing, and the clock
    closed it at -0.37% for -258 net. Now it arms at +2% and the floor at
    +1% catches it on the way down.
    """
    fired, reason, _ = _walk(bot, [
        ENTRY * 1.0201,      # arms
        ENTRY * 1.0150,
        ENTRY * 1.0005,      # through the +1% floor
    ])
    assert fired
    assert "TRAIL_LOCK" in reason and "profit floor" in reason


@pytest.mark.parametrize("peak_pct", [5.02, 5.47, 5.56, 6.21, 6.28, 6.44,
                                      6.47, 9.38])
def test_every_measured_giveback_peak_now_arms_a_positive_floor(bot, peak_pct):
    """The eight measured positions that ARMED the old rung and still exited
    at or below zero, because the floor it armed was entry itself."""
    fired, reason, floors = _walk(bot, [
        ENTRY * (1 + peak_pct / 100),
        ENTRY * 1.0005,
    ])
    assert fired, f"peak +{peak_pct}% still has no floor beneath it"
    live = [f for f in floors if f]
    assert live and max(live) > ENTRY, "the floor is still at or below entry"


def test_the_floor_only_ever_rises(bot):
    """The ratchet is older than this change and must survive it."""
    _, _, floors = _walk(bot, [
        ENTRY * 1.03, ENTRY * 1.18, ENTRY * 1.12, ENTRY * 1.16,
    ])
    live = [f for f in floors if f]
    assert live == sorted(live), f"the floor fell: {live}"


def test_a_runner_is_not_capped_by_the_profit_floor(bot):
    """+1% is a FLOOR, not a target. A position that keeps running must not be
    closed by it — the trailing rung, 10% off peak, is what eventually binds."""
    fired, _, _ = _walk(bot, [
        ENTRY * 1.03, ENTRY * 1.06, ENTRY * 1.10, ENTRY * 1.14, ENTRY * 1.20,
    ])
    assert not fired


def test_the_label_no_longer_claims_breakeven(bot):
    """It said "breakeven floor held at entry 4026.50" while holding entry —
    which was true and is the bug. Now it must name the real level."""
    _, reason, _ = _walk(bot, [ENTRY * 1.025, ENTRY * 1.0005])
    assert "breakeven" not in reason.lower()
    assert "profit floor" in reason
    assert f"{ENTRY * 1.01:.2f}" in reason, "the floor's real level is unnamed"


# ============================== the premium that CAUSES an exit is recorded
def _archive_spy(bot):
    seen = []
    bot._archive_mark = lambda *a, **k: seen.append(a)
    return seen


@pytest.mark.parametrize("label,entry,path", [
    # Rung 1, the hard backstop: entry 250 is the 200-500 tier, -20% cap.
    ("hard backstop", 250.0, [187.0]),
    # Rung 4, the profit floor.
    ("profit floor", ENTRY, [ENTRY * 1.025, ENTRY * 1.0005]),
])
def test_the_exit_tick_is_archived_too(bot, label, entry, path):
    """FOUND 2026-12-08 WHILE MEASURING THE FLOOR, and it is why the measuring
    nearly failed.

    All four rungs leave this function with `return True`, and `_archive_mark`
    used to sit AFTER them — so the one premium never recorded was the premium
    that ended the trade. Across 32 recorded paths not one ever dipped to or
    below entry after arming (minimum after arming ran +0.26% to +6.48%) while
    the ledger had those same trades exiting -0.16% to -8.02%. The corpus
    could not see the move that ends a position, which is the half that
    decides whether an exit rule was right.
    """
    seen = _archive_spy(bot)
    fired, _, _ = _walk(bot, path, entry=entry, qty=QTY)
    assert fired, f"{label} did not fire, so this proves nothing"
    assert seen, f"the tick that fired {label} was never archived"
    # The LAST archived mark must carry the premium that actually fired.
    assert seen[-1][2] == pytest.approx(path[-1])


def test_a_quiet_tick_is_still_archived_once(bot):
    """The move to the top must not double-write, and must not stop writing
    on the ordinary no-exit path either."""
    seen = _archive_spy(bot)
    fired, _, _ = _walk(bot, [ENTRY * 1.004])
    assert not fired
    assert len(seen) == 1


# ================================================= the other rungs still work
def test_the_backstop_still_outranks_the_profit_floor(bot):
    """Loss protection first: a gap straight through both must report the
    backstop, not the floor."""
    fired, reason, _ = _walk(bot, [ENTRY * 1.03, ENTRY * 0.80], entry=ENTRY)
    assert fired
    assert "Backstop" in reason


def test_the_thesis_stop_is_unaffected(bot):
    """It reads the UNDERLYING and this change never touched it."""
    bot._get_validated_live_price = MagicMock(return_value=(128000.0, "ok"))
    tracking = {
        "entry_price": ENTRY, "peak_price": ENTRY,
        "underlying": "GOLDM",
        "entry_underlying_price": 129000.0,
        "entry_underlying_atr": 200.0,
    }
    hit, reason, _ = bot._evaluate_cascading_exits(
        symbol="GOLDM26DEC129000CE", side=OrderSide.BUY, quantity=QTY,
        average_price=ENTRY, current_price=ENTRY, tracking=tracking,
        is_tick=True, venue=None)
    assert hit and "Thesis Stop" in reason
