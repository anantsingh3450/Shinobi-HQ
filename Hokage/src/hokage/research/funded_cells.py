"""The cells that carry capital, pre-committed, with the reasoning that chose
them.

APPROVED BY THE COMMANDER 2026-11-09.

WHY A PRE-COMMITTED FAMILY AT ALL
The audit scores every (module, asset) pair it can and the ship bar is
corrected for how many it looked at: 40 cells gives t >= 3.22. Three cells
already cleared a flat 2.0 and failed only on that correction. Testing forty
things and demanding each survive the penalty for forty is a way of proving
nothing - the correction is right, and the answer to it is to look in fewer
places rather than to weaken it.

At three cells the bar is 2.39, and the nearest answer moves from 133 sessions
to twelve.

HOW THESE THREE WERE CHOSEN, AND WHY THAT IS LEGITIMATE
Not by their t-statistic. Picking the top three by t is exactly the selection
the correction exists to punish, and a bar lowered around a choice made that
way is a bar lowered around nothing.

They were chosen on COST, which is reasoning independent of the statistics
being corrected. Measured live on 2026-11-09 against the real books, with
charges quoted from the broker's published schedule, only three underlyings
carry a measured edge larger than one full round trip:

    GOLDM    cost 0.58-0.81%   edge 1.64%
    SENSEX   cost 0.82-0.89%   edge 1.20%
    NIFTY    cost 0.81-0.85%   edge 1.06%

    BANKNIFTY  0.69-0.75% vs 0.65%     CRUDEOIL   0.56-0.58% vs 0.29%
    SILVERM    0.69-0.70% vs 0.24%     NATURALGAS 0.73-0.75% vs 0.22%

That the two methods agree is the strongest thing in the file: power_lab,
from the statistics alone, had already ranked these same three nearest the
bar. The fourth it named - TrendRider/CRUDEOIL, 257 sessions away - is a cell
whose edge is BELOW its cost, so those sessions would have proven a loss more
precisely.

WHAT THIS DOES AND DOES NOT CHANGE
Everything else is still MEASURED. An unfunded cell keeps being scored every
audit; it simply cannot move capital, and it cannot be declared confirmed at
the funded bar - a number found among forty needs the correction for forty.
That is what `bar_for` enforces.

WHEN TO CHANGE THIS FILE
Adding a cell RE-OPENS the family and raises the bar for every cell in it,
including ones already confirmed. That is not a reason never to add one; it is
a reason to add one on stated reasoning and to re-read the confirmations
afterwards. A cell dropped for cost should be noted here rather than deleted,
so the next reader can see what was considered.
"""
from __future__ import annotations

#: When this family was fixed, and by whose decision.
COMMITTED_ON = "2026-11-09"
COMMITTED_BY = "commander"

#: THE NUMBERS THAT CHOSE THE FAMILY, in one machine-readable place.
#:
#: These lived only in the prose above, which meant the decision could not be
#: re-checked without a human re-reading a paragraph - and a second reader
#: needing them (theta_lab) would have had to re-type them, which is how two
#: copies of one fact start disagreeing.
#:
#: `edge` is the hold-out edge as a percentage of premium. `cost_lo`/`cost_hi`
#: bracket one round trip: the live bid/ask measured on 2026-11-09 plus
#: brokerage and statutory charges from the broker's published schedule.
#:
#: THETA IS NOT IN THESE COSTS. It is measured separately by
#: `tools/research/theta_lab.py`, is worth between 0.05% and 1.2% of premium
#: over a realised hold, and is therefore large enough to change some of these
#: verdicts once it is measured well enough to state. Treating cost_hi as the
#: whole cost is the one mistake this comment exists to prevent.
MEASURED: dict[str, dict[str, float]] = {
    "GOLDM":      {"edge": 1.64, "cost_lo": 0.58, "cost_hi": 0.81},
    "SENSEX":     {"edge": 1.20, "cost_lo": 0.82, "cost_hi": 0.89},
    "NIFTY":      {"edge": 1.06, "cost_lo": 0.81, "cost_hi": 0.85},
    "BANKNIFTY":  {"edge": 0.65, "cost_lo": 0.69, "cost_hi": 0.75},
    "CRUDEOIL":   {"edge": 0.29, "cost_lo": 0.56, "cost_hi": 0.58},
    "SILVERM":    {"edge": 0.24, "cost_lo": 0.69, "cost_hi": 0.70},
    "NATURALGAS": {"edge": 0.22, "cost_lo": 0.73, "cost_hi": 0.75},
}

#: When these were measured, so a reader can see how old the basis is.
MEASURED_ON = "2026-11-09"

#: Why each cell is in. Keyed (module_id, asset).
FUNDED: dict[tuple[str, str], str] = {
    ("strat-sessionshift-mcx-v1", "GOLDM"):
        "edge 1.64% of premium against a 0.58-0.81% round trip - the widest "
        "margin measured, and t +2.19 on the hold-out",
    ("strat-macrobreakout-commodities-v1", "SENSEX"):
        "edge 1.20% against 0.82-0.89%, and the nearest cell to the bar at "
        "t +2.31",
    ("strat-macrobreakout-commodities-v1", "NIFTY"):
        "edge 1.06% against 0.81-0.85%, t +2.14",
}

#: Considered and left out, with the measured reason. Kept rather than
#: deleted: the next reader needs to see what was weighed, and an asset that
#: becomes cheap to trade should be reconsidered from the record, not from
#: memory.
PARKED_FOR_COST: dict[str, str] = {
    "BANKNIFTY": "edge 0.65% against a 0.69-0.75% round trip",
    "CRUDEOIL": "edge 0.29% against 0.56-0.58%",
    "SILVERM": "edge 0.24% against 0.69-0.70%",
    # Joined 2026-11-14 by commander directive, after three weeks of being
    # traded against this very number for the record. See below.
    "NATURALGAS": "edge 0.22% against 0.73-0.75% - and 37 trades to prove it",
}

#: TRADED DESPITE THE COST. EMPTY SINCE 2026-11-14, AND KEPT.
#:
#: A third category, neither funded nor parked: an asset the scan loop reaches
#: on a directive while the measurement stands against it. NATURALGAS was the
#: only member, from 2026-10-21 (restated 2026-11-09) to 2026-11-14.
#:
#: WHY THE DISTINCTION IS LOAD-BEARING, AND WHY IT STAYS IN THE FILE EMPTY.
#: Unparked means the scan loop reaches it. Funded means its cells answer to
#: the three-cell bar. Gas was the first and never the second, so a gas change
#: still needed t >= 3.22 to ship. Treating "he told me to trade it" as "the
#: evidence bar is lower" is how a directive turns into a measurement, and
#: this file exists to stop that. The next directive of this shape needs the
#: same firewall, so the category outlives its member.
#:
#: HOW IT ENDED, 2026-11-14, by commander directive. The record the directive
#: bought was read: 37 closed gas positions, gross +2,312, net about -674 at
#: the 80.7 a trade the book charges. 33.3% hits at a 2:1 payoff (avg win
#: 1,719, avg loss -862) against the 36.5% that payoff needs to clear charges
#: - three points short, for three months. Re-measured the same day with the
#: real entry modules on the real gas tape at the 30-60 minute horizon the
#: holds run, nothing clears t=2 and TrendRider and EventRider measure
#: negative.
#:
#: THE PRICE WAS STATED IN ADVANCE AND IT WAS PAID. The note here used to read
#: "expect the gas column to lose money - that is the price of the record". It
#: lost about 674 net and bought a verdict. That is the category working, not
#: failing: a directive that spends paper money on evidence, and evidence that
#: then decides. Gas is in PARKED_FOR_COST above; the tape keeps accumulating,
#: because a parked asset stays in candle_archive.ASSETS and weekly_audit's
#: UNIVERSE. Measurement is still the only route back.
TRADED_FOR_THE_RECORD: dict[str, str] = {}

#: WHAT THE LEDGER SAYS ABOUT ALL OF THE ABOVE, measured 2026-11-10.
#:
#: The header calls the agreement between this file's two methods "the
#: strongest thing in the file". Both methods are model-side: power_lab scores
#: a signal's forward move on the UNDERLYING, and the cost side prices a
#: hypothetical contract on a live book. Neither had ever been compared with
#: the account's own record. `tools/research/model_vs_ledger.py` does that,
#: and the two disagree.
#:
#: FIRST, A DEFECT IN THE NUMBERS ABOVE. Every `edge` in MEASURED was an ATR
#: edge multiplied by 3.31% of premium per ATR - one constant for all seven
#: underlyings. `transfer_lab` warns in its own docstring that it "POOLS
#: ASSETS ... per-asset slopes need an n this does not have", and the fifteen
#: rows it was fitted on contain exactly ONE SILVERM trade. Fitted per asset
#: over 93 closed positions instead:
#:
#:     SENSEX +8.53  NIFTY +7.36  GOLDM +5.40  SILVERM +4.43
#:     CRUDEOIL +3.39  NATURALGAS +3.30  BANKNIFTY +3.19   (% of premium/ATR)
#:
#: Re-running the comparison on each asset's own slope WIDENS all three
#: funded margins and leaves all four parked assets parked. The verdicts above
#: survive the better measurement; the numbers behind them do not.
#:
#: SECOND, AND HARDER. In ATR - the model's own unit, with no conversion and
#: no cost in the way - the hold-out edges do not predict what the system
#: actually captured over the holds it took:
#:
#:     GOLDM/SessionShift    edge +0.496   captured +0.013 over 15 (t +0.02)
#:     SILVERM/SessionShift  edge +0.072   captured +0.374 over  8 (t +0.50)
#:
#: The widest-margin cell in the system, and the only funded MCX cell, has
#: captured three percent of its measured edge. The asset parked beside it is
#: the only one in the ledger with a positive net record (PF 1.96 over 30
#: round trips, net of charges).
#:
#: NOTHING HERE IS A REASON TO MOVE A CELL. No figure on either side clears a
#: ship bar: the realised samples run t +0.02 to +1.64, and the index rows are
#: July and August trades carrying defects since fixed. Two unconfirmed
#: numbers disagreeing is a reason to measure again, not to swap one for the
#: other - and un-parking an asset or defunding a cell is the commander's
#: call, on evidence that clears the bar, not on this note.
#:
#: WHAT WOULD SETTLE IT: sessions on GOLDM and SILVERM under the current
#: geometry, scored per cell against the hold-out, with the gap between
#: measured edge and captured ATR tracked as its own number. That gap is the
#: thing nobody was watching.

#: Modules whose hold-out edge is negative on EVERY asset they trade. This is
#: a module-level verdict rather than a per-cell one, and no amount of further
#: tape improves it: more data drives a negative t further from the bar.
NEGATIVE_EVERYWHERE: dict[str, str] = {
    "strat-eventrider-mcx-v1":
        "negative on all four MCX assets (CRUDEOIL -0.087, NATURALGAS -0.129, "
        "GOLDM -0.067, SILVERM -0.064) - answered, not underpowered",
}


#: Cells ASKED FOR and declined on measurement, with the numbers that
#: declined them. Keyed (module_id, asset), exactly as FUNDED is.
#:
#: WHY A REGISTRY AND NOT A COMMIT MESSAGE
#: On 2026-12-09 the instruction was "fund another module on goldm". Answering
#: it honestly took four runs of the labs - every MCX entry module on gold's
#: own tape, then a 38-cell knob sweep, then the exact shipping configuration,
#: then the funded cell's own window. Without somewhere to put the answer the
#: next session repeats all four, and the one after that repeats them again.
#: `PARKED_FOR_COST` has done this for ASSETS since 2026-11-09; nothing did it
#: for cells.
#:
#: A cell here is NOT retired, NOT archived and NOT negative-everywhere. It was
#: weighed for capital and lost on the evidence of that day. New tape is a
#: reason to weigh it again - which is the whole point of writing the numbers
#: down rather than the verdict.
#:
#: THIS DICT MOVES NO BAR. It is deliberately not consulted by `is_funded`,
#: `family_size` or `bar_for`: a declined cell is scored exactly like any other
#: unfunded cell, at the full family's correction. Reading it as a third
#: category with its own bar would be the mistake `TRADED_FOR_THE_RECORD`
#: exists to prevent, one dict further down the file.
CONSIDERED_AND_DECLINED: dict[tuple[str, str], str] = {
    ("strat-rangefade-mcx-v1", "GOLDM"):
        "asked for 2026-12-09. The ONLY module whose window never collides "
        "with the funded cell - 0 of 288 gold signals landed inside "
        "17:00-18:30 - and the only one with a real signal rate on gold. Its "
        "best gold setting (trend guard 0.08) measures +0.157 ATR on train "
        "and +0.135 on the hold-out, t +1.12 / +1.03, against a 38-cell bar "
        "of 3.34; the funded cell beside it runs +0.715 at t +3.56. Ending it "
        "at 16:00 so its holds clear the funded window takes the hold-out to "
        "-0.011: the edge is in the 16:00-17:00 hour, and that hour's holds "
        "are the ones that run into 17:00 (MCX holds median 48 min, p90 165). "
        "And one GOLDM lot is 36,000-38,460, which is 76-81% of the 47,619 "
        "account premium rail - so the two cells can never both hold gold. A "
        "second gold cell does not add a slot, it takes the one there is",
    ("strat-trendrider-mcx-v1", "GOLDM"):
        "weighed the same day and declined on the same tape. 1,031 gold "
        "signals, the largest sample of any candidate, and the hold-out short "
        "side reaches t +2.16 - but train is +0.26, the long side is negative, "
        "and 21.5% of its signals land inside the funded cell's 90 minutes. "
        "It is also ARCHIVED with a real negative gold record (10 trades, "
        "expectancy -1,420), and it is the deliberate control arm: see the "
        "portfolio history before anyone proposes reviving it",
}

def is_funded(module_id: str, asset: str) -> bool:
    return (module_id, str(asset).upper()) in FUNDED


def funded_assets() -> set[str]:
    return {asset for _, asset in FUNDED}


def is_funded_asset(asset: str) -> bool:
    """Whether ANY funded cell trades this underlying.

    Distinct from `is_funded`, which asks about one (module, asset) pair. An
    asset can be reached by several modules and funded through only one of
    them.
    """
    return str(asset).upper() in funded_assets()


def beats_its_cost(asset: str) -> bool | None:
    """Does the measured edge exceed a whole round trip? None if unmeasured.

    THETA IS NOT IN THIS. See `MEASURED`. This answers the question that chose
    the family on 2026-11-09, not the question of whether the cell is
    profitable - those became different questions the moment decay was found
    to be worth up to 1.2% of premium.
    """
    row = MEASURED.get(str(asset).upper())
    if row is None:
        return None
    return row["edge"] > row["cost_hi"]


def funded_modules() -> set[str]:
    return {module for module, _ in FUNDED}


def family_size() -> int:
    """How many cells the funded bar is corrected for."""
    return len(FUNDED)


def reason(module_id: str, asset: str) -> str | None:
    return FUNDED.get((module_id, str(asset).upper()))


def describe() -> str:
    """One block for an audit header or a log."""
    lines = [f"funded family ({family_size()} cells, committed "
             f"{COMMITTED_ON} by the {COMMITTED_BY}):"]
    for (module, asset), why in sorted(FUNDED.items()):
        lines.append(f"  {module}/{asset}")
        lines.append(f"      {why}")
    if PARKED_FOR_COST:
        lines.append("parked on cost, still measured:")
        for asset, why in sorted(PARKED_FOR_COST.items()):
            lines.append(f"  {asset}: {why}")
    if TRADED_FOR_THE_RECORD:
        lines.append("traded despite the cost, for the tape - NOT funded, so "
                     "still judged at the full family's bar:")
        for asset, why in sorted(TRADED_FOR_THE_RECORD.items()):
            lines.append(f"  {asset}: {why}")
    if CONSIDERED_AND_DECLINED:
        lines.append("asked for and declined on measurement - "
                     "unfunded, scored at the full family's bar, "
                     "re-weighable on new tape:")
        for (module, asset), why in sorted(
                CONSIDERED_AND_DECLINED.items()):
            lines.append(f"  {module}/{asset}")
            lines.append(f"      {why}")
    return "\n".join(lines)
