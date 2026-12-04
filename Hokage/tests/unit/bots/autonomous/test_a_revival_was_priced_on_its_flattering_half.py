"""The hold-out half alone proposed three revivals on a negative edge.

Found 2026-12-04 while restarting a measure organ that had been silent for 21
days. The first audit in three weeks produced seven decisions, and two of them
were revivals — the only action in `evolution.plan()` that ADDS risk:

    [revive] TrendPullback on NIFTY  — archived, but now measures t=+3.53 on
                                        NIFTY over n=412
    [revive] TrendPullback on SENSEX — archived, but now measures t=+3.97 on
                                        SENSEX over n=410

Both above the 3.22 ship bar, and both the highest t in the system. The other
half of the very same measurement, from the very same snapshot:

    cell                      t_train   t_hold   snapshot's own `confirmed`
    TrendPullback/NIFTY         -2.74    +3.53   False
    TrendPullback/SENSEX        -1.70    +3.97   False
    TrendPullback/BANKNIFTY     -1.77    +2.76   False

A negative edge on ~400 train signals, then a strong positive one on ~410 hold
signals. That sign flip is the single thing the train/hold split exists to
catch, and the audit HAD caught it — `confirmed` was already False in the file
being read. The revive branch tested `stat["t"]` and never looked.

Same shape as the-funded-bar-never-reached-the-audit, where power_lab priced
every cell "at the wide bar and on its flattering half". Shipping a knob change
has required both halves since 2026-08-26; bringing a whole MODULE back was
held to less.
"""
from __future__ import annotations

import pytest

from bots.autonomous import evolution

BAR = 3.22


def _snapshot(stat: dict, *, status: str = "ARCHIVED") -> dict:
    """A snapshot with one module on one asset, in the shape plan() reads."""
    return {
        "date": "2026-12-04",
        "geometry": "g",
        "ship_bar": BAR,
        "lineup": {"entry-trendpullback-v1": {
            "name": "TrendPullback",
            "strategy_id": "strat-trendpullback-v1",
            "status": status,
        }},
        "measurements": {"NIFTY": {"entry-trendpullback-v1": stat}},
    }


def _revivals(stat, **kw) -> list:
    plan = evolution.plan([_snapshot(stat, **kw)])
    return [d for d in plan if d.action == "revive"]


# ========================================================== the real numbers
#: Verbatim from hokage_brain/research/snapshots/2026-12-04.json.
REAL_NIFTY = {"t": 3.530486112926721, "t_train": -2.7437657203948533,
              "n": 412, "n_train": 400, "edge_atr": 0.18156537643393894,
              "edge_train": -0.12806574061703177, "bar": BAR,
              "confirmed": False, "accuracy": 59.46601941747572}
REAL_SENSEX = {"t": 3.9655595713197394, "t_train": -1.70, "n": 410,
               "n_train": 431, "bar": BAR, "confirmed": False}


@pytest.mark.parametrize("stat", [REAL_NIFTY, REAL_SENSEX])
def test_a_negative_train_half_is_not_a_revival(stat):
    """THE DEFECT, on the exact rows that produced it."""
    assert _revivals(stat) == [], (
        "a cell measuring negative on its train half must not be proposed "
        "for revival on its hold-out half alone")


def test_the_audits_own_confirmed_verdict_is_obeyed():
    """ONE DEFINITION OF 'BOTH HALVES'. The audit computes `confirmed` as
    train >= bar AND hold >= bar. Re-deriving it here would let the two drift
    apart, which is how a cell gets judged by two different rules."""
    stat = dict(REAL_NIFTY, confirmed=False, t_train=+9.0)
    assert _revivals(stat) == [], "the snapshot's verdict wins"


def test_a_cell_clearing_both_halves_is_still_proposed():
    """THE BEHAVIOUR THIS MUST NOT COST. A genuine revival candidate still
    reaches the commander — the rail tightens the evidence, it does not close
    the door."""
    stat = {"t": 3.60, "t_train": 3.40, "n": 412, "n_train": 400,
            "bar": BAR, "confirmed": True}
    out = _revivals(stat)
    assert len(out) == 1
    assert out[0].strategy_name == "TrendPullback"


def test_the_reason_quotes_BOTH_halves():
    """The reason line IS the justification a Tier 3 decision is made on. It
    used to quote one number; a reader cannot see a sign flip in one number."""
    stat = {"t": 3.60, "t_train": 3.40, "n": 412, "n_train": 400,
            "bar": BAR, "confirmed": True}
    reason = _revivals(stat)[0].reason
    assert "train +3.40" in reason
    assert "hold +3.60" in reason
    assert "BOTH" in reason


def test_a_revival_is_never_autonomous():
    """Unchanged, and the reason the above matters: reviving adds risk, so the
    commander decides and the number he is shown has to be the honest one."""
    stat = {"t": 3.60, "t_train": 3.40, "n": 412, "n_train": 400,
            "bar": BAR, "confirmed": True}
    d = _revivals(stat)[0]
    assert d.is_autonomous is False
    assert d.will_be_applied is False
    assert "ADDS risk" in (d.blocked_reason or "")


# =============================================================== absent keys
def test_a_missing_train_half_is_not_a_pass():
    """ABSENT IS NOT TRUE. A snapshot written before `t_train` existed carries
    no evidence about that half, and no evidence must read as 'did not clear
    it' — never as 'fine'."""
    assert _revivals({"t": 3.60, "n": 412, "bar": BAR}) == []


def test_a_train_half_with_too_few_signals_is_not_a_pass():
    """`train_below_min_n` stores t_train as None. Same rule."""
    assert _revivals({"t": 3.60, "t_train": None, "n": 412,
                      "n_train": 3, "bar": BAR,
                      "train_below_min_n": True}) == []


def test_a_missing_hold_half_is_not_a_pass():
    assert _revivals({"t": None, "t_train": 3.4, "n": 0, "bar": BAR}) == []


def test_a_live_module_is_never_revived():
    """Unchanged: only an ARCHIVED module is a revival candidate."""
    stat = {"t": 3.60, "t_train": 3.40, "n": 412, "n_train": 400,
            "bar": BAR, "confirmed": True}
    assert _revivals(stat, status="LIVE") == []


def test_the_helper_is_what_the_branch_uses():
    """So the rail cannot be bypassed by an edit that forgets it."""
    import inspect

    src = inspect.getsource(evolution.plan)
    assert "_clears_both_halves(" in src
    assert 'stat["t"] < bar' not in src, (
        "the hold-out-only test is what caused this")
