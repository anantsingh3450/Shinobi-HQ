"""Both index funded cells were queued for archiving, on a bar they are exempt from.

2026-12-04, 23:45. The weekly audit's own report, under NEEDS YOUR DECISION:

    [archive] MacroBreakout on SENSEX - measured below the t>=3.22 bar in both
              of the last two audits, 21 days apart (+2.31 then +2.41)
    [archive] MacroBreakout on NIFTY  - measured below the t>=3.22 bar in both
              of the last two audits, 21 days apart (+2.35 then +2.59)

Both cells are FUNDED. The snapshot says so in three places - `funded_cells`
lists them, `funded_bar` is 2.39, and each measurement row carries
`"bar": 2.39, "funded": true`. Against their own bar:

    NIFTY   2.35 -> 2.59    2.59 >= 2.39, so the NEWER reading CLEARS it
    SENSEX  2.31 -> 2.41    2.41 >= 2.39, so the NEWER reading CLEARS it

Neither is two consecutive readings below anything. Two of the three cells
Hokage funds - and the only two in the Index Dojo - were in the commander's
decision queue for removal because of a number they had been excused from.

THE SAME DEFECT, IN THE OTHER HALF OF THE SYSTEM. `weekly_audit` has
computed a per-cell bar since the funded family was declared, and the comment
at its own demotion gate reads:

    PER-CELL BAR here too. A funded cell judged at 3.22 would be flagged for
    demotion on the very bar it was exempted from, which would undo the
    decision in the other direction.

`evolution.plan`, which writes the queue the commander actually reads, opened
with `bar = float(current.get("ship_bar", 2.0))` - one number for every cell -
and never read `funded_bar`, `funded_cells`, the row's `bar`, or its `funded`
flag. Four separate statements of the right answer were sitting in the
snapshot it was reading.

WHY IT MATTERS MORE THAN A WRONG LABEL. RETIRE_T=0 held: neither was
autonomous, both came through as a proposal. But an approval inherits its
numbers - a plain "yes do it" on that queue would have archived MacroBreakout
on both index assets, which is the entire live index lineup above the funded
bar. The guard that saved it was the one for a different problem.

Replayed against the two real snapshots, the fix takes the queue from 5
decisions to 3; the three that remain are all NATURALGAS, unfunded, at the
3.22 family bar, which is correct.
"""
from __future__ import annotations

import pytest

from bots.autonomous import evolution as ev

#: Verbatim from hokage_brain/research/snapshots/*.json.
SHIP_BAR = 3.22
FUNDED_BAR = 2.39

REAL = {
    "NIFTY": {"prev": 2.35, "now": 2.59, "train_prev": 1.76, "train_now": 1.91},
    "SENSEX": {"prev": 2.31, "now": 2.41, "train_prev": 1.60, "train_now": 1.68},
}

LINEUP = {
    "entry-macrobreakout-v1": {
        "strategy_id": "strat-macrobreakout-commodities-v1",
        "name": "MacroBreakout", "status": "LIVE",
        "scope": ["NIFTY", "SENSEX"]},
    # A second live module so archiving the first never orphans an asset -
    # RAIL 2 would otherwise block for an unrelated reason and the test would
    # pass without proving anything about the bar.
    "entry-trendpullback-v1": {
        "strategy_id": "strat-trendpullback-v1",
        "name": "TrendPullback", "status": "LIVE",
        "scope": ["NIFTY", "SENSEX"]},
}


def _row(t_hold: float, t_train: float, *, bar: float, funded: bool) -> dict:
    """A measurement row in the shape the audit really writes."""
    return {"n": 68, "accuracy": 60.0, "edge_atr": 0.33,
            "t": t_hold, "n_train": 58, "t_train": t_train,
            "train_below_min_n": False, "bar": bar, "funded": funded,
            "confirmed": bool(t_train >= bar and t_hold >= bar)}


def _snapshot(day: str, key: str, *, bar: float, funded: bool,
              pooled_t: float = 3.94) -> dict:
    """One snapshot with both MacroBreakout cells at their real readings."""
    measurements = {}
    for asset, v in REAL.items():
        measurements[asset] = {
            "entry-macrobreakout-v1": _row(
                v[key], v["train_" + key], bar=bar, funded=funded),
            # Well clear, so it is never itself a candidate and never the
            # reason a decision is blocked.
            "entry-trendpullback-v1": _row(
                9.0, 9.0, bar=SHIP_BAR, funded=False),
        }
    return {
        "date": day,
        "geometry": "holdout-split+stop-per-cell+target+tradedbars+funded3+bar3.22",
        "ship_bar": SHIP_BAR,
        "funded_bar": FUNDED_BAR,
        "funded_cells": ["strat-macrobreakout-commodities-v1/NIFTY",
                         "strat-macrobreakout-commodities-v1/SENSEX",
                         "strat-sessionshift-mcx-v1/GOLDM"],
        "lineup": LINEUP,
        "measurements": measurements,
        "parked_assets": ["BANKNIFTY"],
        "leagues": {"Index Dojo": ["NIFTY", "SENSEX"]},
        "pooled": {"Index Dojo": {
            "entry-macrobreakout-v1": {"n": 204, "t": pooled_t,
                                       "edge_atr": 0.29, "accuracy": 60.3},
            "entry-trendpullback-v1": {"n": 1237, "t": 5.88,
                                       "edge_atr": 0.17, "accuracy": 57.6},
        }},
    }


def _archives(*, bar: float, funded: bool) -> list:
    now = _snapshot("2026-12-04", "now", bar=bar, funded=funded)
    prev = _snapshot("2026-11-13", "prev", bar=bar, funded=funded)
    return [d for d in ev.plan([now, prev])
            if d.action == "archive"
            and d.strategy_name == "MacroBreakout"]


# =========================================================== the regression
def test_a_funded_cell_clearing_its_own_bar_is_not_queued():
    """The whole defect, at the real numbers."""
    assert _archives(bar=FUNDED_BAR, funded=True) == [], (
        "a funded cell above its funded bar was queued for archiving")


def test_the_same_cell_at_the_family_bar_IS_still_queued():
    """The control.

    If this also came back empty the test above would be proving that
    something else blocks the decision, not that the bar is being read.
    """
    queued = _archives(bar=SHIP_BAR, funded=False)
    assert {d.asset for d in queued} == {"NIFTY", "SENSEX"}


def test_a_funded_cell_below_its_funded_bar_is_still_queued():
    """Exempt from the SHIP bar, not from measurement.

    Funding lowers the bar; it does not remove it. A funded cell under 2.39
    on both readings must still reach the queue, or the exemption has become
    immunity.
    """
    now = _snapshot("2026-12-04", "now", bar=FUNDED_BAR, funded=True)
    prev = _snapshot("2026-11-13", "prev", bar=FUNDED_BAR, funded=True)
    for snap in (now, prev):
        for asset in REAL:
            row = snap["measurements"][asset]["entry-macrobreakout-v1"]
            row["t"] = 0.4
            row["t_train"] = 0.3
    queued = [d for d in ev.plan([now, prev])
              if d.action == "archive" and d.strategy_name == "MacroBreakout"]
    assert queued, "a funded cell below its own bar must still be reported"


def test_the_queue_entry_says_which_bar_it_used():
    """The commander reads this sentence and answers yes or no to it.

    The old text named 3.22 while the cell was judged at 2.39 - so the
    justification printed and the rule applied were different numbers, which
    is how an approval inherits the wrong ones.
    """
    now = _snapshot("2026-12-04", "now", bar=FUNDED_BAR, funded=True)
    prev = _snapshot("2026-11-13", "prev", bar=FUNDED_BAR, funded=True)
    for snap in (now, prev):
        for asset in REAL:
            row = snap["measurements"][asset]["entry-macrobreakout-v1"]
            row["t"] = 0.4
            row["t_train"] = 0.3
    queued = [d for d in ev.plan([now, prev])
              if d.action == "archive" and d.strategy_name == "MacroBreakout"]
    assert queued
    for d in queued:
        # The JUSTIFICATION - the opening clause, the thing being answered
        # yes or no - must name the bar actually applied.
        assert d.reason.startswith("measured below the t>=2.39 bar"), d.reason
        # The family bar may appear, but only as the contrast that explains
        # why this cell's bar is lower. It must never be the justification.
        assert "below the t>=3.22" not in d.reason, d.reason
        assert "FUNDED" in d.reason, (
            "a queue entry on a funded cell must say it is funded")


def test_the_evidence_records_both_bars():
    """A decision has to be re-readable against what justified it.

    `ship_bar` alone could not distinguish "judged at 2.39 because funded"
    from "the family bar is 2.39 this week".
    """
    now = _snapshot("2026-12-04", "now", bar=FUNDED_BAR, funded=True)
    prev = _snapshot("2026-11-13", "prev", bar=FUNDED_BAR, funded=True)
    for snap in (now, prev):
        for asset in REAL:
            row = snap["measurements"][asset]["entry-macrobreakout-v1"]
            row["t"] = 0.4
            row["t_train"] = 0.3
    d = [x for x in ev.plan([now, prev])
         if x.action == "archive" and x.strategy_name == "MacroBreakout"][0]

    assert d.evidence["ship_bar"] == FUNDED_BAR
    assert d.evidence["family_bar"] == SHIP_BAR
    assert d.evidence["funded"] is True


def test_the_blocked_reason_calls_it_the_FUNDED_bar_not_the_ship_bar():
    """2.39 is not "the SHIP bar", and saying so would be a small lie in the
    one sentence that explains why the decision is not automatic."""
    now = _snapshot("2026-12-04", "now", bar=FUNDED_BAR, funded=True)
    prev = _snapshot("2026-11-13", "prev", bar=FUNDED_BAR, funded=True)
    for snap in (now, prev):
        for asset in REAL:
            row = snap["measurements"][asset]["entry-macrobreakout-v1"]
            row["t"] = 0.4
            row["t_train"] = 0.3
    d = [x for x in ev.plan([now, prev])
         if x.action == "archive" and x.strategy_name == "MacroBreakout"][0]

    assert "t>=2.39 FUNDED bar" in d.blocked_reason, d.blocked_reason
    assert "SHIP bar" not in d.blocked_reason, d.blocked_reason


# ======================================================= the fallback, pinned
def test_a_row_without_its_own_bar_falls_back_to_the_family_bar():
    """Snapshots written before rows carried a bar must still be readable.

    `plan` compares this week against a snapshot up to weeks old. A fallback
    that returned 0.0, or raised, would silently change every historical
    comparison.
    """
    now = _snapshot("2026-12-04", "now", bar=SHIP_BAR, funded=False)
    prev = _snapshot("2026-11-13", "prev", bar=SHIP_BAR, funded=False)
    for snap in (now, prev):
        for asset in REAL:
            snap["measurements"][asset]["entry-macrobreakout-v1"].pop("bar")

    queued = [d for d in ev.plan([now, prev])
              if d.action == "archive" and d.strategy_name == "MacroBreakout"]
    assert queued, "a bar-less row must still be judged at the family bar"
    assert queued[0].evidence["ship_bar"] == SHIP_BAR


@pytest.mark.parametrize("value", [None, "3.22", "", {}])
def test_an_unusable_bar_falls_back_rather_than_crashing(value):
    """`absent is not false`, and a string is not a float.

    One missing key once cost a week of an approved fix; a malformed one must
    not take the whole audit down with it.
    """
    now = _snapshot("2026-12-04", "now", bar=SHIP_BAR, funded=False)
    prev = _snapshot("2026-11-13", "prev", bar=SHIP_BAR, funded=False)
    for snap in (now, prev):
        for asset in REAL:
            snap["measurements"][asset]["entry-macrobreakout-v1"]["bar"] = value

    queued = [d for d in ev.plan([now, prev])
              if d.action == "archive" and d.strategy_name == "MacroBreakout"]
    assert queued
    assert queued[0].evidence["ship_bar"] == SHIP_BAR
