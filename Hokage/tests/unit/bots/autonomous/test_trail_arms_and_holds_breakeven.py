"""The trail protected one trade in 107. Now it arms at +5% and holds breakeven.

Measured 2026-08-24 over 107 distinct trades, after the corpus was deduplicated
and put excursions were sign-corrected:

    50 trades reached profit.  TWENTY finished in a LOSS.
    Every one of the twenty had peaked under +11.11%, so the trail — which was
    only offered once peak*(1-0.10) cleared entry — never armed on any of them.

        SENSEX2681378500PE   peaked +8.13%   ended -22.11%
        SENSEX2672378000CE   peaked +7.14%   ended -28.36%
        NIFTY2680424300CE    peaked +6.04%   ended -17.64%

    274 percentage-points of premium surrendered, mean 13.70pp each, with
    nothing underneath but the -12% hard backstop.

THE SHAPE OF THE FIX. Arming earlier with the OLD floor would have broken the
rung's founding invariant: at +5% peak, peak*0.90 = 0.945 of entry, so an armed
trail would sit BELOW entry and permit a winner to become a loser. Taking
max(trail, entry) keeps that invariant exactly and adds a breakeven floor for
the modest winners the proportional trail could never reach.

WHAT THESE TESTS PIN, in order of importance:
  1. the floor never sits below entry, at any peak
  2. it arms at +5% rather than +11.11%
  3. a large winner still gets the proportional trail, not a breakeven scratch
  4. the reason string still contains TRAIL_LOCK, or the exit grader silently
     regrades every trailing exit as PREMATURE again

AMENDED 2026-12-08, COMMANDER-APPROVED. Pins 1, 3 and 4 are untouched. Pin 2
moved: the arm is now +2% and the floor is entry x 1.01, not entry.

The reasoning above is still right about its own blind spot. It says an early
arm was refused because "MFE records the peak and not the path", so a sweep
could not see a winner shaken out through an early floor and recovering.
`premium_path.position_marks` now holds the path - per-minute premium for
every open position - and over 32 positions matched to the ledger the floor
at +1% armed at +2% is worth +11,555 net, with a HOLD-OUT delta of +6,018 on
17 positions it was not fitted to. Of 13 fires, 12 helped and one hurt by
-2,625: a gas call that dipped through the early floor and ran to +10.07%,
which is precisely the shake-out predicted here.

AND THE FLOOR AT ENTRY WAS ITS OWN DEFECT. "max(trail, entry)" keeps a winner
from becoming a loser in GROSS terms only. At a measured 87 of charges per
trade, a round trip to exactly entry realises -87. Ten measured positions
peaked +4.53% to +9.38% and exited -0.16% to -8.02%; the eight that cleared
the old +5% arm all armed a floor at entry and paid the charges anyway.
"""
from __future__ import annotations

import pytest

from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

FRACTION = Bot._OPTION_TRAIL_LOCK_FRACTION
ARM = Bot._OPTION_TRAIL_ARM_PCT
FLOOR = Bot._OPTION_PROFIT_FLOOR_PCT


def _floor(entry: float, peak: float):
    """The shipped floor rule, isolated. Kept honest by
    test_the_ladder_uses_max_of_trail_and_entry below.

    The second term was `entry` until 2026-12-08. It is now entry x (1+FLOOR):
    a floor AT entry costs the round trip in charges, which is the opposite of
    what this rung exists for."""
    if peak < entry * (1.0 + ARM):
        return None
    return max(peak * (1.0 - FRACTION), entry * (1.0 + FLOOR))


# --------------------------------------------------------------- the invariant
@pytest.mark.parametrize("peak_pct", [5.0, 6.0, 8.13, 11.11, 15.0, 30.0, 100.0])
def test_the_floor_is_never_below_entry(peak_pct):
    """The rung exists so a winner cannot round-trip into a loser. Arming
    earlier must not buy protection by giving that up."""
    entry = 100.0
    f = _floor(entry, entry * (1 + peak_pct / 100.0))
    assert f is not None
    assert f >= entry, f"peak +{peak_pct}% put the floor at {f}, below entry"
    # STRICTLY above, since 2026-12-08: entry exactly is a charges-sized loss.
    assert f > entry, f"peak +{peak_pct}% floored at entry, which pays -87"


# ------------------------------------------------------------------- arming
def test_it_does_not_arm_below_the_threshold():
    """AMENDED 2026-12-08: the threshold is +2%, so +4.9% now arms.

    Both lines are kept deliberately. The first is the live rule; the second
    records that the old +5% example is no longer unarmed, which is the whole
    behavioural change and the thing a reader will come here to check.
    """
    assert _floor(100.0, 100.0 + 100.0 * ARM - 0.01) is None
    assert _floor(100.0, 104.9) is not None, "4.9% used to arm nothing"


def test_it_arms_at_the_threshold_and_floors_above_entry():
    """AMENDED 2026-12-08: was `approx(100.0)`, the breakeven floor."""
    assert _floor(100.0, 100.0 * (1 + ARM)) == pytest.approx(100.0 * (1 + FLOOR))
    assert _floor(100.0, 105.0) == pytest.approx(101.0)


def test_the_old_threshold_left_these_twenty_unprotected():
    """The give-backs, at their real peaks. Under the old rule none armed."""
    for peak_pct, ended in ((8.13, -22.11), (7.14, -28.36), (6.04, -17.64),
                            (7.02, -9.26), (5.34, -12.64)):
        entry = 100.0
        peak = entry * (1 + peak_pct / 100.0)
        assert peak * (1 - FRACTION) < entry, "old rule would have armed"
        f = _floor(entry, peak)
        # AMENDED 2026-12-08: was approx(entry). A floor at entry surrenders
        # the charges; these twenty would each have paid 87 to scratch.
        assert f == pytest.approx(entry * (1 + FLOOR)), "must floor above entry"
        assert f > entry * (1 + ended / 100.0), "must beat where it actually ended"


# ------------------------------------------------- large winners keep the trail
def test_a_large_winner_still_gets_the_proportional_trail():
    """Above +11.11% the trail out-floors breakeven and must win, or a runner
    would be capped at entry and the rung would lose its original purpose."""
    entry, peak = 100.0, 130.0
    f = _floor(entry, peak)
    assert f == pytest.approx(117.0)
    assert f > entry


def test_the_crossover_is_exactly_the_old_arming_point():
    """At +11.11% the two floors coincide — below it breakeven binds, above it
    the trail does. The old rule was that crossover with nothing beneath."""
    # AMENDED 2026-12-08. The crossover is where peak x 0.90 overtakes the
    # profit floor, so raising the floor from entry to entry x 1.01 moves it
    # from +11.11% to +12.22%. Below it the profit floor binds, above it the
    # trail does - the shape is unchanged, the point moved.
    entry = 100.0
    crossover = entry * (1 + FLOOR) / (1 - FRACTION)
    assert crossover == pytest.approx(112.22, abs=0.01)
    assert _floor(entry, crossover) == pytest.approx(entry * (1 + FLOOR),
                                                     abs=0.01)
    assert _floor(entry, crossover * 1.10) > entry * (1 + FLOOR)


# ------------------------------------------------------------ the reason string
def test_both_labels_still_say_trail_lock():
    """position_review greps the reason for TRAIL_LOCK to grade an exit
    TRAILING. Lose the token and every trailing exit silently becomes
    PREMATURE again — the exact bug fixed on 2026-08-19."""
    import ast
    import inspect
    import textwrap

    src = textwrap.dedent(inspect.getsource(Bot._evaluate_option_exit_ladder))
    tree = ast.parse(src)
    literals = [
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    trail_labels = [s for s in literals if "TRAIL_LOCK" in s]
    assert len(trail_labels) >= 2, (
        "both the breakeven and proportional labels must carry TRAIL_LOCK"
    )


def test_the_ladder_uses_max_of_trail_and_the_profit_floor():
    """Guards production against the helper above drifting from it.

    AMENDED 2026-12-08, AND THIS RAIL HAD JUST GONE VACUOUS. It grepped the
    source for the literal "max(trail_floor, entry_premium)". The 2026-12-08
    change replaced that expression with max(trail_floor, profit_floor) - and
    the rail still PASSED, because the comment explaining the change quotes
    the old expression verbatim. A text rail that reads its own prose proves
    nothing; comments are stripped before asking.
    """
    import inspect

    src = inspect.getsource(Bot._evaluate_option_exit_ladder)
    code = " ".join(line.split("#")[0] for line in src.splitlines())
    assert "max(trail_floor, profit_floor)" in code, (
        "the floor must be the greater of the trail and the profit floor"
    )
    assert "max(trail_floor, entry_premium)" not in code, (
        "the floor is back at entry, which costs the charges on a round trip"
    )
    assert "_OPTION_TRAIL_ARM_PCT" in code, "arming must read the constant"
    assert "_OPTION_PROFIT_FLOOR_PCT" in code, "the floor must read its constant"

    # AND THE BEHAVIOURAL FORM, which no comment can satisfy.
    assert _floor(100.0, 106.0) > 100.0
