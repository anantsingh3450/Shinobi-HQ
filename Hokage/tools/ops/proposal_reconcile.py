"""Which standing proposals has reality already answered?

WHY THIS EXISTS. On 2026-12-04 five proposals stood PENDING, the oldest a
hundred days old, and THREE of them described changes that were already in
force:

    retire-d77bc395  archive MeanReversion on BANKNIFTY   already ARCHIVED
    sweep-88f7a75b   SessionShift/GOLDM end 630 -> 570     570 live since f208a76
    retire-132d4980  archive EventRider on NATURALGAS      already ARCHIVED

Nothing in Hokage ever compared a PENDING row against the live state. No audit,
no alarm, no report. So a row whose question had been settled simply aged, and
the table slowly stopped describing anything. Two of those three were settled by
`fund_cells.py` on 2026-11-09 and sat for twenty-four more days.

WHAT THIS DOES AND DELIBERATELY DOES NOT DO. It reports. It closes nothing,
writes nothing and decides nothing: closing a row records the commander's
verdict and that stays his (`ImprovementBot.resolve_proposal`). This is the
thing that tells him there is a verdict worth giving.

TWO SOURCES OF TRUTH, AND THEY ARE NOT INTERCHANGEABLE. A status change lives
in a portfolio book, which can be read. A knob lives in a CODE constant, which
the book knows nothing about — so it is resolved through the same
`sweep_lab.effective()` the sweep itself uses, including per-asset override
tables, because sweeping a class scalar while an override silently wins measures
a setting the asset never sees. One resolver, not a second copy of one.

AND THE TWO NAMESPACES ARE A TRAP. Retirement rows carry `strat-*` ids (the
portfolio's spelling), sweep rows carry `entry-*` ids (the module's). Keying one
on the other is how the FUNDED bar never reached the audit. A row whose id does
not belong to the namespace its action needs is UNVERIFIABLE, never SETTLED.

UNVERIFIABLE IS NOT SETTLED. Absent is not equal. If this cannot resolve the
live value it says so and leaves the row alone — a close is a claim about
reality, and a claim nobody checked is what put three rows in this state.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "src", ROOT / "tools" / "research"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from hokage.research import proposals as _proposals  # noqa: E402

#: Verdicts. Three, because the honest answer to "is this already true?" is
#: sometimes "I cannot tell", and collapsing that into either of the others is
#: the whole failure this file guards.
SETTLED = "SETTLED"            # reality already matches every target field
OPEN = "OPEN"                  # a real decision is waiting
UNVERIFIABLE = "UNVERIFIABLE"  # the live value could not be resolved


@dataclass
class Finding:
    proposal_id: str
    strategy_name: str
    asset: str
    action: str
    verdict: str
    #: Where the live value came from: "book" for a portfolio status, "code"
    #: for a module constant. Mirrors `resolve_proposal(verified_by=...)` so a
    #: close can record the same provenance this check used.
    source: str
    detail: str
    age_days: int | None = None
    matched: dict = field(default_factory=dict)


def _modules() -> dict:
    from bots.strategy.components.entries import ENTRY_MODULES
    from bots.strategy.components.mcx_entries import MCX_ENTRY_MODULES

    merged = {**ENTRY_MODULES, **MCX_ENTRY_MODULES}
    return {getattr(m, "module_id", k): m for k, m in merged.items()}


def _age_days(timestamp: str | None) -> int | None:
    from datetime import datetime, timezone

    if not timestamp:
        return None
    try:
        then = datetime.fromisoformat(str(timestamp))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).days


def _targets(new_values: dict) -> dict:
    """The fields a proposal actually wants changed.

    `asset` is scope, not a target — it says WHERE the change applies. Treating
    it as a field to match is how a row could close itself on the one key that
    is always already true.
    """
    return {k: v for k, v in (new_values or {}).items() if k != "asset"}


def _check_status_row(prop: dict, strat: dict | None) -> Finding:
    targets = _targets(prop.get("new_values") or {})
    base = dict(
        proposal_id=prop["proposal_id"],
        strategy_name=prop.get("strategy_name") or prop["strategy_id"],
        asset=prop.get("asset") or "-",
        action=prop.get("action") or "?",
        source="book",
        age_days=_age_days(prop.get("timestamp")),
    )
    if strat is None:
        return Finding(verdict=UNVERIFIABLE, detail=(
            f"{prop['strategy_id']} is in no portfolio book, so the live "
            f"status cannot be read"), **base)
    already = {k: v for k, v in targets.items() if strat.get(k) == v}
    if already and len(already) == len(targets):
        return Finding(verdict=SETTLED, matched=already, detail=(
            f"the book already reads {already}"), **base)
    differs = {k: (strat.get(k), v) for k, v in targets.items()
               if strat.get(k) != v}
    return Finding(verdict=OPEN, detail=(
        "the book differs: "
        + ", ".join(f"{k} is {have!r}, wants {want!r}"
                    for k, (have, want) in differs.items())), **base)


def _check_knob_row(prop: dict, modules: dict) -> Finding:
    import sweep_lab

    targets = _targets(prop.get("new_values") or {})
    asset = prop.get("asset") or ""
    base = dict(
        proposal_id=prop["proposal_id"],
        strategy_name=prop.get("strategy_name") or prop["strategy_id"],
        asset=asset or "-",
        action=prop.get("action") or "?",
        source="code",
        age_days=_age_days(prop.get("timestamp")),
    )
    module = modules.get(prop["strategy_id"])
    if module is None:
        return Finding(verdict=UNVERIFIABLE, detail=(
            f"{prop['strategy_id']} is not a known entry module, so its live "
            f"constants cannot be resolved (retirement rows carry strat-* ids, "
            f"sweep rows carry entry-* — they are different namespaces)"),
            **base)
    tunables = getattr(module, "TUNABLES", None) or {}
    already, differs, unknown = {}, {}, []
    for knob, want in targets.items():
        spec = tunables.get(knob)
        if spec is None:
            unknown.append(knob)
            continue
        try:
            live = sweep_lab.effective(module, knob, spec, asset)
        except Exception as exc:
            unknown.append(f"{knob} ({type(exc).__name__})")
            continue
        if live == want:
            already[knob] = want
        else:
            differs[knob] = (live, want)
    if unknown:
        return Finding(verdict=UNVERIFIABLE, detail=(
            "could not resolve " + ", ".join(unknown)
            + " on this module, so the row is left alone"), **base)
    if already and not differs:
        return Finding(verdict=SETTLED, matched=already, detail=(
            f"production already uses {already} for {asset}"), **base)
    return Finding(verdict=OPEN, detail=(
        "production differs: "
        + ", ".join(f"{k} is {have!r}, wants {want!r}"
                    for k, (have, want) in differs.items())), **base)


def reconcile(proposals: list[dict], find_strategy=None) -> list[Finding]:
    """One Finding per PENDING proposal. Reads only.

    `find_strategy` is injected so this can be tested without a brain and so
    the caller supplies the SAME lookup the applier uses — both books, primary
    first. Without it, status rows come back UNVERIFIABLE rather than guessing.
    """
    modules = _modules()
    out: list[Finding] = []
    for prop in proposals:
        if not _proposals.is_pending(prop.get("status")):
            continue
        targets = _targets(prop.get("new_values") or {})
        if not targets:
            out.append(Finding(
                proposal_id=prop["proposal_id"],
                strategy_name=prop.get("strategy_name") or prop["strategy_id"],
                asset=prop.get("asset") or "-",
                action=prop.get("action") or "?",
                verdict=UNVERIFIABLE, source="-",
                age_days=_age_days(prop.get("timestamp")),
                detail="the row names no field to change"))
            continue
        if "status" in targets:
            strat = None
            if find_strategy is not None:
                try:
                    _, strat = find_strategy(prop["strategy_id"])
                except Exception:
                    strat = None
            out.append(_check_status_row(prop, strat))
        else:
            out.append(_check_knob_row(prop, modules))
    return out


def render(findings: list[Finding]) -> str:
    """The audit section. Empty when there is nothing standing at all."""
    if not findings:
        return ""
    settled = [f for f in findings if f.verdict == SETTLED]
    unver = [f for f in findings if f.verdict == UNVERIFIABLE]
    open_ = [f for f in findings if f.verdict == OPEN]
    lines = ["", "-" * 60, "STANDING PROPOSALS vs REALITY"]
    for f in settled:
        age = f"{f.age_days}d old" if f.age_days is not None else "age unknown"
        lines.append(f"  ALREADY TRUE  {f.proposal_id}  ({age})")
        lines.append(f"      {f.strategy_name} / {f.asset}: {f.detail}")
    for f in open_:
        age = f"{f.age_days}d old" if f.age_days is not None else "age unknown"
        lines.append(f"  WAITING       {f.proposal_id}  ({age})")
        lines.append(f"      {f.strategy_name} / {f.asset}: {f.detail}")
    for f in unver:
        lines.append(f"  CANNOT CHECK  {f.proposal_id}")
        lines.append(f"      {f.strategy_name} / {f.asset}: {f.detail}")
    if settled:
        lines += [
            "",
            "  ALREADY TRUE means the change exists and the row was never",
            "  closed. Three such rows aged 73-104 days before anything",
            "  compared them to the live state. Nothing here is closed",
            "  automatically - a close records YOUR verdict.",
        ]
    if unver:
        lines += [
            "",
            "  CANNOT CHECK is not an argument for closing. Absent is not",
            "  equal, and a claim nobody verified is what put rows in this",
            "  state to begin with.",
        ]
    return "\n".join(lines)


def both_books() -> list:
    """Both leagues' portfolio books, index first.

    BOTH, ALWAYS. Handing a tool one book is how every MCX retirement failed
    for weeks and was reported as "verify it is pending approval" — a wiring
    fault blamed on the commander's input. The first run of this file made the
    same mistake in miniature: with no books at all, all three retirement rows
    came back CANNOT CHECK, which is the tool being honest about bad wiring
    rather than the wiring being right.

    Built the way `AutonomousTradingBot` builds them, including the MCX file
    name and starting capital, because a manager pointed at the default file
    would read the index book under an MCX name and answer confidently.
    """
    from bots.strategy.portfolio import StrategyPortfolioManager
    from bots.strategy.mcx_portfolio import (
        generate_mcx_seed_portfolio, MCX_STRATEGY_STARTING_CAPITAL)
    from hokage.memory.resolver import PathResolver, brain_root

    resolver = PathResolver(brain_root())
    return [
        StrategyPortfolioManager(resolver),
        StrategyPortfolioManager(
            resolver,
            file_name="mcx_strategy_portfolio.json",
            starting_capital=MCX_STRATEGY_STARTING_CAPITAL,
            seed_generator=generate_mcx_seed_portfolio,
        ),
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report", action="store_true",
                    help="print the standing proposals and change nothing")
    args = ap.parse_args()
    if not args.report:
        ap.print_help()
        return 1

    from bots.improvement.improvement_bot import ImprovementBot
    from hokage.memory.resolver import brain_root

    books = both_books()
    bot = ImprovementBot(portfolio_manager=books[0], resolver=None,
                         extra_portfolio_managers=books[1:])
    findings = reconcile(bot.load_proposals(), find_strategy=bot._find_strategy)
    print(f"brain={brain_root()}")
    if not findings:
        print("  no proposal is standing.")
        return 0
    print(render(findings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
