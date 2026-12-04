"""Hokage may retire his own failures. He may not promote himself.

The ImprovementBot wrote 430 autopsies and applied ZERO improvements — wired to
a strategy id in neither portfolio, writing to fields nothing reads, and
ignoring its own strategy_id argument. Phase 2 replaces it with a policy whose
central property is ASYMMETRY:

    reducing risk  -> may act alone (an archived strategy cannot open anything)
    raising risk   -> always asks, at any confidence

A loop allowed to reduce risk on its own can be wrong and cost opportunity. A
loop allowed to raise risk on its own can be wrong and cost the account.
"""
from __future__ import annotations

from bots.autonomous import evolution as ev


#: The measurement basis every snapshot is stamped with. Two snapshots are only
#: consecutive evidence if they agree on it — see
#: test_a_change_of_measurement_basis_resets_the_retirement_clock.
#:
#: bar3.16 -> bar3.22 on 2026-10-23, when FadeRange and RiderTrend took the
#: family from 32 cells to 40 and Sidak moved the bar with it. Read from the
#: audit rather than retyped: a hand-copied constant here would drift from the
#: one production stamps with, and these tests would then be checking that two
#: strings nobody uses agree with each other.
import sys as _sys  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

_ROOT = next(p for p in _Path(__file__).resolve().parents
             if (p / "pyproject.toml").is_file())
_sys.path.insert(0, str(_ROOT / "tools" / "research"))
from weekly_audit import GEOMETRY  # noqa: E402,F401


#: The one league every fixture asset is pooled under. RAIL 2 reads the
#: module-wide number through it - see
#: test_pooled_evidence_justifies_retirement.py.
FIXTURE_LEAGUE = "Fixture League"


def _snap(day: str, rows: dict, lineup: dict, bar: float = 2.0,
          geometry: str = GEOMETRY, pooled: dict | None = None) -> dict:
    """rows: {(module, asset): t}

    The default pooled reading is the MEAN of the cell `t`s the fixture was
    given - a fixture convenience, not a real pooled statistic. RAIL 2 needs
    the module-wide reading to AGREE with the cell, and in production it
    usually does, so this default keeps every test written before that rail
    existed saying exactly what it always said. A test that needs the two to
    DISAGREE passes `pooled=` and says so out loud.

    BOTH HALVES, from 2026-12-04. A production cell carries `t_train` and
    `t` and the audit's own `confirmed` verdict; this fixture wrote only `t`,
    which stopped being a model of a cell once `_clears_both_halves` started
    guarding revivals. A one-number model of a two-half measurement cannot
    express the thing the train/hold split exists to catch.

    One `t` in `rows` therefore sets BOTH halves to that value, which is what
    every test written before this assumed: a cell at -1.2 is below the bar on
    both halves, a cell at +4.2 clears both. A test that needs the halves to
    DISAGREE — the TrendPullback case, -2.74 train against +3.53 hold — passes
    a (train, hold) tuple and says so out loud, exactly like `pooled=`.
    """
    measurements: dict[str, dict] = {}
    per_module: dict[str, list[float]] = {}
    for (module, asset), t in rows.items():
        t_train, t_hold = t if isinstance(t, tuple) else (t, t)
        measurements.setdefault(asset, {})[module] = {
            "n": 300, "t": t_hold, "edge_atr": 0.2, "accuracy": 50.0,
            "n_train": 300, "t_train": t_train,
            "confirmed": bool(t_train >= bar and t_hold >= bar),
            # THE PER-CELL BAR, which a production row has carried since the
            # funded family was declared and this fixture did not. Every test
            # here judges one family at one bar, so row bar == ship_bar and
            # nothing any existing test asserts changes - but a fixture whose
            # rows are shaped differently from production rows tests the
            # fixture. `evolution.cell_bar` reads this key, and until
            # 2026-12-05 it did not exist to read.
            "bar": bar,
            "funded": False,
        }
        per_module.setdefault(module, []).append(t_hold)
    if pooled is None:
        pooled = {FIXTURE_LEAGUE: {
            module: {"n": 300 * len(ts), "t": sum(ts) / len(ts),
                     "edge_atr": 0.2, "accuracy": 50.0}
            for module, ts in per_module.items()
        }}
    return {"date": day, "ship_bar": bar, "lineup": lineup,
            "geometry": geometry, "measurements": measurements,
            "leagues": {FIXTURE_LEAGUE: sorted(measurements)},
            "pooled": pooled}


#: Two live strategies, so archiving one never orphans an asset by default.
TWO_LIVE = {
    "mod-a": {"strategy_id": "s-a", "name": "Alpha", "status": "SHADOW_MODE",
              "scope": ["GOLDM"]},
    "mod-b": {"strategy_id": "s-b", "name": "Beta", "status": "SHADOW_MODE",
              "scope": ["GOLDM"]},
}


def test_one_bad_week_retires_nothing():
    """One week below the bar is noise; acting on it would churn the lineup
    every quiet fortnight."""
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): 2.6}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    assert [d for d in ev.plan([now, prev]) if d.action == "archive"] == []


def test_two_consecutive_bad_weeks_retires_AUTONOMOUSLY():
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    archives = [d for d in ev.plan([now, prev]) if d.action == "archive"]
    assert len(archives) == 1
    d = archives[0]
    assert d.is_autonomous
    assert d.strategy_id == "s-a"
    assert d.evidence["t_previous"] == -0.8 and d.evidence["t_now"] == -1.2


def test_it_will_NOT_leave_an_asset_with_no_live_strategy():
    """RAIL 2, the most important one. Ceasing to trade an asset silently is a
    worse failure than trading it badly, and nothing alarms when nothing
    happens."""
    only_live = {"mod-a": {"strategy_id": "s-a", "name": "Alpha",
                           "status": "SHADOW_MODE", "scope": ["GOLDM"]}}
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, only_live)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, only_live)
    d, = [x for x in ev.plan([now, prev]) if x.action == "archive"]
    assert not d.is_autonomous
    assert d.tier == ev.TIER_PROPOSE
    assert "no live strategy" in d.blocked_reason


def test_only_one_strategy_is_retired_per_run():
    """RAIL 3. A correlated measurement error across a league must not empty
    the arena in a single pass."""
    lineup = {
        f"mod-{k}": {"strategy_id": f"s-{k}", "name": k.upper(),
                     "status": "SHADOW_MODE", "scope": ["GOLDM", "SILVERM"]}
        for k in ("a", "b", "c")
    }
    rows_prev = {("mod-a", "GOLDM"): -1.1, ("mod-b", "GOLDM"): -1.2,
                 ("mod-c", "GOLDM"): -1.3}
    rows_now = {("mod-a", "GOLDM"): -1.4, ("mod-b", "GOLDM"): -1.0,
                ("mod-c", "GOLDM"): -0.9}
    decisions = ev.plan([_snap("2026-08-21", rows_now, lineup),
                         _snap("2026-08-14", rows_prev, lineup)])
    archives = [d for d in decisions if d.action == "archive"]
    assert len(archives) == 3, "all three should be identified"
    assert sum(1 for d in archives if d.is_autonomous) == 1
    blocked = [d for d in archives if not d.is_autonomous]
    assert all("per run" in d.blocked_reason for d in blocked)


def test_the_WORST_measured_strategy_is_the_one_retired():
    lineup = {
        "mod-a": {"strategy_id": "s-a", "name": "Alpha", "status": "SHADOW_MODE",
                  "scope": ["GOLDM"]},
        "mod-b": {"strategy_id": "s-b", "name": "Beta", "status": "SHADOW_MODE",
                  "scope": ["GOLDM"]},
        "mod-c": {"strategy_id": "s-c", "name": "Gamma", "status": "SHADOW_MODE",
                  "scope": ["GOLDM"]},
    }
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.2, ("mod-b", "GOLDM"): -1.9}, lineup)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -0.1, ("mod-b", "GOLDM"): -1.8}, lineup)
    acting = [d for d in ev.plan([now, prev]) if d.is_autonomous]
    assert len(acting) == 1
    assert acting[0].strategy_name == "Beta", "the worst performer should go first"


def test_reviving_an_archived_strategy_is_NEVER_autonomous():
    """Bringing a strategy back ADDS risk. That is Tier 3 behaviour and must
    always reach the commander, however good the measurement."""
    lineup = {"mod-z": {"strategy_id": "s-z", "name": "Zeta",
                        "status": "ARCHIVED", "scope": ["GOLDM"]}}
    now = _snap("2026-08-21", {("mod-z", "GOLDM"): 4.9}, lineup)
    revivals = [d for d in ev.plan([now]) if d.action == "revive"]
    assert len(revivals) == 1
    assert not revivals[0].is_autonomous
    assert "ADDS risk" in revivals[0].blocked_reason


def test_an_archived_strategy_is_never_archived_again():
    lineup = {"mod-z": {"strategy_id": "s-z", "name": "Zeta",
                        "status": "ARCHIVED", "scope": ["GOLDM"]}}
    prev = _snap("2026-08-14", {("mod-z", "GOLDM"): 0.1}, lineup)
    now = _snap("2026-08-21", {("mod-z", "GOLDM"): 0.2}, lineup)
    assert [d for d in ev.plan([now, prev]) if d.action == "archive"] == []


def test_a_module_out_of_scope_on_an_asset_is_not_judged_on_it():
    """SessionShift measures negative on NATURALGAS and is deliberately not
    scoped there. Retiring it for ground it never trades would archive a module
    doing exactly what it was told."""
    lineup = {"mod-a": {"strategy_id": "s-a", "name": "Alpha",
                        "status": "SHADOW_MODE", "scope": ["GOLDM"]},
              "mod-b": {"strategy_id": "s-b", "name": "Beta",
                        "status": "SHADOW_MODE", "scope": ["GOLDM"]}}
    prev = _snap("2026-08-14", {("mod-a", "NATURALGAS"): -1.0}, lineup)
    now = _snap("2026-08-21", {("mod-a", "NATURALGAS"): -1.2}, lineup)
    assert [d for d in ev.plan([now, prev]) if d.action == "archive"] == []


def test_a_single_snapshot_acts_on_nothing():
    """With no prior week there is no trend, so nothing may be autonomous."""
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): 0.1}, TWO_LIVE)
    assert [d for d in ev.plan([now]) if d.is_autonomous] == []


def test_no_snapshots_is_not_an_error():
    assert ev.plan([]) == []


def test_a_strategy_above_the_bar_is_left_alone():
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): 3.1}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): 3.4}, TWO_LIVE)
    assert ev.plan([now, prev]) == []


def test_the_summary_separates_acting_from_asking(monkeypatch):
    monkeypatch.setattr(ev, "AUTONOMOUS_ENABLED", True)
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    text = ev.summarise(ev.plan([now, prev]))
    # The two sections must stay distinguishable — what Tier 1 has cleared on
    # its own, and what needs the commander. The heading wording changed on
    # 2026-08-28 (see test_the_summary_never_claims_an_archive_that_nothing
    # _performs); what this test guards is the SEPARATION, not the phrasing.
    assert "RETIRE" in text.upper()
    assert "reduces risk" in text
    assert "NEEDS YOUR DECISION" not in text, (
        "a lone Tier 1 decision must not also appear as a question"
    )


def test_two_readings_DAYS_apart_are_not_two_weeks_of_evidence():
    """Caught on a 2026-08-17 dry run: the policy compared that day's
    re-measurement against the 2026-08-15 baseline and called two readings TWO
    DAYS apart "two consecutive weeks below the bar". They are largely the same
    tape measured twice, so one bad week would masquerade as a trend."""
    prev = _snap("2026-08-15", {("mod-a", "GOLDM"): 1.46}, TWO_LIVE)
    now = _snap("2026-08-17", {("mod-a", "GOLDM"): 1.24}, TWO_LIVE)
    assert [d for d in ev.plan([now, prev]) if d.action == "archive"] == []


def test_a_full_week_apart_DOES_count():
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): 1.46}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): 1.24}, TWO_LIVE)
    assert len([d for d in ev.plan([now, prev]) if d.action == "archive"]) == 1


def test_an_unparseable_date_refuses_to_act():
    """Without knowing the gap we cannot claim a trend, and refusing is the
    safe direction."""
    prev = _snap("not-a-date", {("mod-a", "GOLDM"): 1.4}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    assert [d for d in ev.plan([now, prev]) if d.action == "archive"] == []


def test_the_summary_is_empty_when_there_is_nothing_to_say():
    assert ev.summarise([]) == ""


def test_every_decision_carries_the_evidence_that_justified_it():
    """So it can be read back and reversed. An autonomous change with no
    recorded reason is indistinguishable from a bug."""
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    for d in ev.plan([now, prev]):
        assert d.reason
        assert d.evidence.get("measured_on")
        assert "t_now" in d.evidence


def test_only_archiving_is_ever_autonomous():
    """THE INVARIANT THAT OUTLIVES THE ROLLOUT.

    Autonomy was armed on 2026-08-24 after the observed cycle, so asserting the
    flag is False no longer means anything. What must NEVER change is the
    asymmetry: Tier 1 archives and only archives. An archived strategy cannot
    open a position, so a wrong autonomous decision costs opportunity, never a
    larger loss. Reviving or rescoping ADDS risk and stays with the commander
    however good the measurement looks.
    """
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    for d in ev.plan([now, prev]):
        if d.is_autonomous:
            assert d.action == "archive", (
                f"{d.action!r} must never be autonomous - only archiving "
                f"reduces risk on its own"
            )


def test_a_revival_is_never_autonomous_however_well_it_measures():
    lineup = dict(TWO_LIVE)
    lineup["mod-b"] = {**lineup["mod-b"], "status": "ARCHIVED"}
    prev = _snap("2026-08-14", {("mod-b", "GOLDM"): 3.9}, lineup)
    now = _snap("2026-08-21", {("mod-b", "GOLDM"): 4.2}, lineup)
    revivals = [d for d in ev.plan([now, prev]) if d.action == "revive"]
    assert revivals, "a strongly measuring archived module should be raised"
    for d in revivals:
        assert not d.is_autonomous
        assert d.blocked_reason


def test_a_revival_needs_both_halves_not_the_flattering_one():
    """2026-12-04: the first audit in three weeks proposed reviving
    TrendPullback on NIFTY at "t=+3.53 over n=412" while the same snapshot
    measured -2.74 on its train half and recorded `confirmed: False`.

    Reviving ADDS risk and is Tier 3, so that one number WAS the justification
    the commander would have decided on. Full evidence and the rail live in
    tests/unit/bots/autonomous/test_a_revival_was_priced_on_its_flattering_half.py;
    this keeps the tier file honest about it too.
    """
    lineup = dict(TWO_LIVE)
    lineup["mod-b"] = {**lineup["mod-b"], "status": "ARCHIVED"}
    rows = {("mod-b", "GOLDM"): (-2.74, 4.2)}   # (train, hold)
    prev = _snap("2026-08-14", rows, lineup)
    now = _snap("2026-08-21", rows, lineup)
    assert [d for d in ev.plan([now, prev]) if d.action == "revive"] == []


def test_the_policy_still_reports_its_verdict_while_disarmed(monkeypatch):
    """The switch must gate APPLYING, not THINKING — the observed cycle is
    worthless if the policy stays silent."""
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    d, = [x for x in ev.plan([now, prev]) if x.action == "archive"]

    monkeypatch.setattr(ev, "AUTONOMOUS_ENABLED", False)
    assert d.is_autonomous is True, "the policy's verdict must survive the switch"
    assert d.will_be_applied is False, "nothing may be applied while disarmed"

    monkeypatch.setattr(ev, "AUTONOMOUS_ENABLED", True)
    assert d.will_be_applied is True


def test_the_summary_says_plainly_that_nothing_changed(monkeypatch):
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    decisions = ev.plan([now, prev])

    monkeypatch.setattr(ev, "AUTONOMOUS_ENABLED", False)
    assert "WOULD RETIRE" in ev.summarise(decisions)
    assert "nothing changed" in ev.summarise(decisions)

    # 2026-08-28: this used to assert "RETIRING (autonomous", which is a claim
    # that something HAPPENED — and nothing did. `plan()` returns Decisions,
    # `weekly_audit` prints `summarise()`, and NOTHING in the codebase writes an
    # archive to a portfolio. AUTONOMOUS_ENABLED only suppressed the caveat, so
    # the Friday report would have announced a retirement that never occurred.
    # A system that reports an action it did not take is worse than one that
    # takes no action, because the commander stops checking.
    # 2026-11-10: the wording moved, as this test's sibling said it should the
    # day an applier landed. `ImprovementBot.apply_improvement_proposal` does
    # apply a retirement and `hokage improve <id>` reaches it - it had simply
    # never been able to see the MCX book, so no commodity retirement could
    # land. What is STILL true, and what this test exists for, is that nothing
    # in this path applies anything: the audit runs at 23:45 with Hokage up,
    # and he rewrites the portfolio book from memory, so a write made
    # underneath him disappears at his next save with nothing logged.
    monkeypatch.setattr(ev, "AUTONOMOUS_ENABLED", True)
    armed = ev.summarise(decisions)
    assert "NOT APPLIED" in armed
    assert "lineup is unchanged" in armed
    assert "hokage improve" in armed, (
        "a cleared retirement must name the command that applies it")


def test_the_summary_never_claims_an_archive_that_nothing_performs(monkeypatch):
    """Guards the gap directly: while the module exposes no applier, the summary
    must not use language that reads as a completed action. Delete this test the
    day an applier lands — and change the wording in the same commit."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(ev.__file__).read_text(encoding="utf-8"))
    functions = {n.name for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    has_applier = any("apply" in name for name in functions)

    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    monkeypatch.setattr(ev, "AUTONOMOUS_ENABLED", True)
    text = ev.summarise(ev.plan([now, prev]))

    if not has_applier:
        assert "RETIRING (autonomous" not in text, (
            "the summary announces a retirement, but no function in evolution.py "
            "applies one — the lineup would be unchanged"
        )


def test_the_module_cannot_write_anything():
    """plan() returns decisions; the caller applies them. Keeps the policy
    testable without a brain, and keeps a policy bug from mutating state."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(ev.__file__).read_text(encoding="utf-8"))
    called = {
        n.func.attr for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    for forbidden in ("write_text", "execute", "commit", "save", "place_order",
                      "send_message"):
        assert forbidden not in called, f"policy module performs I/O: {forbidden}()"


# --------------------------------------------------- the measurement basis
def test_a_change_of_measurement_basis_resets_the_retirement_clock():
    """A retirement is justified by a TREND, and there is no trend across a
    change of instrument.

    2026-08-28: the weekly audit moved from a 105-day POOLED window on raw
    forward edge with NO stop to a train/hold split measured inside the
    production 1.25 ATR stop. Including the stop alone can move a module's
    number by a full point — crude read +2.06 raw and +0.82 with geometry — so
    comparing last week's basis against this week's would call a change of
    ruler a decline in edge, and retire a strategy for it.
    """
    old = _snap("2026-08-21", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE,
                geometry="pooled-105d-nostop")
    new = _snap("2026-08-28", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)

    assert ev.plan([new, old]) == [], "two bases are not two weeks of evidence"

    # Same numbers, same dates, same basis -> the retirement stands.
    matched = _snap("2026-08-21", {("mod-a", "GOLDM"): -0.8}, TWO_LIVE)
    assert ev.plan([new, matched]), "a same-basis decline must still retire"


def test_a_snapshot_written_before_the_field_existed_never_matches():
    """The two snapshots already on disk (2026-08-15, 2026-08-21) carry no
    geometry at all. Absent must not read as 'compatible' — that would let the
    old no-stop numbers retire a strategy on the new footing."""
    legacy = {"date": "2026-08-21", "ship_bar": 2.0, "lineup": TWO_LIVE,
              "measurements": {"GOLDM": {"mod-a": {"n": 300, "t": 1.8,
                                                   "edge_atr": 0.2,
                                                   "accuracy": 50.0}}}}
    new = _snap("2026-08-28", {("mod-a", "GOLDM"): -1.2}, TWO_LIVE)
    assert ev.plan([new, legacy]) == []


def test_two_snapshots_missing_geometry_do_not_compare_either():
    """Neither side stamped: still not comparable. Anything else would make the
    guard vanish the moment both sides were legacy."""
    a = {"date": "2026-08-21", "ship_bar": 2.0, "lineup": TWO_LIVE,
         "measurements": {"GOLDM": {"mod-a": {"n": 300, "t": 1.8,
                                              "edge_atr": 0.2, "accuracy": 50.0}}}}
    b = dict(a, date="2026-08-28")
    b["measurements"] = {"GOLDM": {"mod-a": {"n": 300, "t": 1.2,
                                             "edge_atr": 0.2, "accuracy": 50.0}}}
    assert ev.plan([b, a]) == []


def test_the_audit_stamps_the_basis_it_actually_measured_with():
    """The guard is only as good as the stamp. If weekly_audit stopped writing
    `geometry`, every future comparison would silently refuse forever — which is
    safe, but would quietly disable Tier 1 and nobody would notice."""
    import importlib.util
    import sys
    from pathlib import Path

    root = next(p for p in Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    sys.path.insert(0, str(root / "tools" / "research"))
    spec = importlib.util.spec_from_file_location(
        "weekly_audit_probe", root / "tools" / "research" / "weekly_audit.py")
    wa = importlib.util.module_from_spec(spec)
    sys.modules["weekly_audit_probe"] = wa
    spec.loader.exec_module(wa)

    assert wa.GEOMETRY == GEOMETRY, (
        "the audit's stamp and this test's expectation have diverged; a "
        "deliberate basis change should update both in the same commit"
    )
    assert wa.PROD_STOP_ATR == 1.25
    # The bar is part of the stamp now, so a bar change also resets the
    # clock. Raised 2026-10-14 from a flat 2.0 to the value corrected for
    # the 32 cells this audit looks at.
    assert f"bar{wa.SHIP_BAR:.2f}" in wa.GEOMETRY


def test_the_orphan_reason_names_the_MODULE_not_the_decided_asset():
    """RAIL 2 checks module-wide coverage, so its reason must say so.

    The 2026-10-09 audit told the commander this, verbatim:

        [archive] MacroBreakout on NIFTY
            why not automatic: archiving this would leave BANKNIFTY with no
            live strategy at all.

    A decision about NIFTY, justified by a consequence for BANKNIFTY. The CHECK
    was right -- _assets_still_covered asks what survives if the module were
    retired outright, which is the conservative reading and stays. The SENTENCE
    was a non-sequitur, and it is the sentence he is meant to decide on.
    """
    wide = {"mod-a": {"strategy_id": "s-a", "name": "MacroBreakout",
                      "status": "SHADOW_MODE",
                      "scope": ["NIFTY", "BANKNIFTY", "SENSEX"]}}
    prev = _snap("2026-10-02", {("mod-a", "NIFTY"): -0.78}, wide)
    now = _snap("2026-10-09", {("mod-a", "NIFTY"): -1.51}, wide)

    d, = [x for x in ev.plan([now, prev]) if x.action == "archive"]
    assert d.asset == "NIFTY"
    assert d.tier == ev.TIER_PROPOSE

    reason = d.blocked_reason
    assert "MacroBreakout" in reason, (
        "the reason must name the module whose retirement is being weighed, "
        f"otherwise it reads as a non-sequitur: {reason}"
    )
    # NIFTY and SENSEX, not BANKNIFTY. BANKNIFTY was parked on 2026-11-09 on
    # cost, and a parked asset left with no live strategy is a DECISION rather
    # than an orphan - naming it here would turn a standing choice back into
    # an alarm, which is the whole reason PARKED_ASSETS exists.
    assert "NIFTY" in reason and "SENSEX" in reason, (
        "the orphaned assets are still worth naming")
    assert "BANKNIFTY" not in reason, (
        "a parked asset is not orphaned - it is decided")
    # The old wording. "archiving this" attached a module-wide consequence to a
    # single-asset decision.
    assert "archiving this would leave" not in reason


def test_the_orphan_reason_reads_correctly_for_a_single_asset():
    """Grammar is not a nicety here -- the commander acts on this sentence."""
    only_live = {"mod-a": {"strategy_id": "s-a", "name": "Alpha",
                           "status": "SHADOW_MODE", "scope": ["GOLDM"]}}
    prev = _snap("2026-08-14", {("mod-a", "GOLDM"): -0.8}, only_live)
    now = _snap("2026-08-21", {("mod-a", "GOLDM"): -1.2}, only_live)
    d, = [x for x in ev.plan([now, prev]) if x.action == "archive"]

    assert "GOLDM with no live strategy" in d.blocked_reason
    assert "covers it." in d.blocked_reason, "singular, for one orphaned asset"
    assert "covers them" not in d.blocked_reason


def test_rail_2_still_blocks_exactly_what_it_blocked_before():
    """The wording changed; the RAIL must not have. A narrower check would let
    more archives run autonomously -- loosening a safety rail, not fixing it."""
    wide = {"mod-a": {"strategy_id": "s-a", "name": "MacroBreakout",
                      "status": "SHADOW_MODE",
                      "scope": ["NIFTY", "BANKNIFTY", "SENSEX"]}}
    prev = _snap("2026-10-02", {("mod-a", "NIFTY"): 0.78}, wide)
    now = _snap("2026-10-09", {("mod-a", "NIFTY"): 1.51}, wide)
    d, = [x for x in ev.plan([now, prev]) if x.action == "archive"]

    # Sole live module over three assets: retiring it orphans all three, so
    # this must still be a proposal even though only NIFTY was measured.
    assert not d.is_autonomous
    assert d.tier == ev.TIER_PROPOSE
