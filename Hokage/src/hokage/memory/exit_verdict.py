"""Judging one exit on what the contract did AFTER it was sold.

WHY THIS IS ITS OWN MODULE. The verdict used to live only inside
`tools/research/post_exit_lab.py`. On 2026-12-09 the commander asked for the
same three verdicts in the nightly Telegram report, and a trading-loop module
cannot import a research tool. Copying the rule across would have made two
definitions of "EXIT COST US" that drift apart - the shape that had four
files holding their own copy of the MCX close and the square-off disagreeing
with the real bell for a week. So the rule moved here and the lab imports it.

WHAT IT DOES NOT DO. It does not decide anything. Nothing here tunes an exit
rule, and nothing may: the arm threshold, the lock and the backstop are
commander-approved risk constants, and a level read off this table is fitted
to the past. It reports, and the report says so out loud.

THE MONEY. The verdict was always in percent. The commander asked for rupees
too, which needs the quantity - so money is reported only when the stored row
carries one, and is left as None rather than guessed. For a bought option:

    left on the table  = (high after - exit) x quantity   (an EXIT COST US)
    further loss avoided = (exit - low after) x quantity   (an EXIT SAVED US)

Both are counterfactual: they assume the whole position could have been sold
at the single best or worst print inside the window, which no real exit
achieves, and they do NOT charge theta. The caller must say so.
"""
from __future__ import annotations

#: A move smaller than this, either way, is noise rather than a verdict.
#: Expressed against the EXIT price so it scales with the premium, and set at
#: the measured GOLDM round trip (0.47%) because a difference smaller than
#: the cost of acting on it is not a difference worth a verdict.
MATERIAL_PCT = 0.5


class Verdict:
    SAVED = "EXIT SAVED US"
    COST = "EXIT COST US"
    SAME = "NO DIFFERENCE"
    UNWATCHED = "NOT WATCHED"


def pct(a: float, b: float) -> float:
    return ((a - b) / b * 100.0) if b else 0.0


def _num(value) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def judge(row: dict) -> dict:
    """One exit, judged on its aftermath. Pure: no clock, no database."""
    marks = row.get("observations") or []
    exit_price = float(row.get("exit_price") or 0.0)
    quantity = _num(row.get("quantity"))
    out = {
        "position_id": row.get("position_id"),
        "contract": row.get("contract"),
        "underlying": row.get("underlying"),
        "strategy_id": row.get("strategy_id"),
        "exit_reason": row.get("exit_reason"),
        "exit_price": exit_price,
        "quantity": quantity,
        "target_price": row.get("target_price"),
        "stop_price": row.get("stop_price"),
        "gross_pnl": row.get("gross_pnl"),
        "marks": len(marks),
        "high_after": None, "low_after": None,
        "best_pct": None, "worst_pct": None,
        #: Signed rupees, from the verdict's own side: negative when the exit
        #: cost us, positive when it saved us, zero on NO DIFFERENCE. None
        #: when the row carries no quantity - an unknown is not a zero.
        "money": None,
        "money_pct": None,
        "reached_target": None, "reached_stop": None,
        "verdict": Verdict.UNWATCHED,
    }
    prices = [float(m["last_price"]) for m in marks
              if m.get("last_price") is not None]
    if not prices or exit_price <= 0:
        return out

    high, low = max(prices), min(prices)
    out["high_after"], out["low_after"] = high, low
    out["best_pct"] = pct(high, exit_price)
    out["worst_pct"] = pct(low, exit_price)

    target = row.get("target_price")
    stop = row.get("stop_price")
    # The position was LONG the option in every case - the mandate is
    # options buying - so "target" is above and "stop" below.
    if target:
        out["reached_target"] = high >= float(target)
    if stop:
        out["reached_stop"] = low <= float(stop)

    up, down = out["best_pct"], -out["worst_pct"]
    if up < MATERIAL_PCT and down < MATERIAL_PCT:
        out["verdict"] = Verdict.SAME
        out["money_pct"] = 0.0
        if quantity is not None:
            out["money"] = 0.0
    elif up >= down:
        out["verdict"] = Verdict.COST
        out["money_pct"] = -up
        if quantity is not None:
            out["money"] = -(high - exit_price) * quantity
    else:
        out["verdict"] = Verdict.SAVED
        out["money_pct"] = down
        if quantity is not None:
            out["money"] = (exit_price - low) * quantity
    return out


def summarise(rows: list[dict]) -> dict:
    """Judge a batch and total it up.

    THE PERCENTAGE HAS A STATED DENOMINATOR. A total percent only means
    something against something, and the honest one here is the premium
    actually sold - sum(exit price x quantity) - because that is the money
    that was on the table. Averaging the per-trade percentages would weight a
    tiny position the same as a large one.

    An exit with no quantity is judged and counted in the verdict tally but
    contributes nothing to either money figure, and `money_unknown` says how
    many those were. Silently dropping them would make the rupee totals look
    complete when they are not.
    """
    judged = [judge(r) for r in rows]
    watched = [j for j in judged if j["verdict"] != Verdict.UNWATCHED]
    counts = {Verdict.COST: 0, Verdict.SAVED: 0, Verdict.SAME: 0}
    for j in watched:
        counts[j["verdict"]] += 1

    left = sum(-j["money"] for j in watched
               if j["verdict"] == Verdict.COST and j["money"] is not None)
    saved = sum(j["money"] for j in watched
                if j["verdict"] == Verdict.SAVED and j["money"] is not None)
    premium = sum(j["exit_price"] * j["quantity"] for j in watched
                  if j["quantity"] is not None)
    unknown = sum(1 for j in watched if j["money"] is None)

    return {
        "judged": judged,
        "watched": watched,
        "unwatched": len(judged) - len(watched),
        "counts": counts,
        "left_on_table": left,
        "loss_avoided": saved,
        "net": saved - left,
        "premium_sold": premium,
        "left_pct": (left / premium * 100.0) if premium else None,
        "avoided_pct": (saved / premium * 100.0) if premium else None,
        "net_pct": ((saved - left) / premium * 100.0) if premium else None,
        "money_unknown": unknown,
    }
