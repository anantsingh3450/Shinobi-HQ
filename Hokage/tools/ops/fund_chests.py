"""Move idle chest from ARCHIVED strategies to live cells that cannot fill.

APPROVED 2026-12-01: "session shift cant trade due to shortage of funds / fix
all such issues."

THE FAILURE THIS FIXES. On 2026-11-30 SessionShift won GOLDM five times in its
17:00-18:30 window and filled none. One ATM December lot cost 43,900 against a
budget of 36,819 - 39.3% of a 111,572 chest where MAX_PREMIUM_CHEST_FRACTION is
33% - so `int(budget // premium_per_lot)` was 0 every time. Meanwhile 183,746
sat in two ARCHIVED strategies that cannot place an order at all.

WHY THIS DOES NOT RAISE TOTAL RISK, which is the whole reason it is safe:
`exposure.MAX_TOTAL_PREMIUM` (47,619, being an 8% drawdown of 100,000 against a
16.8% stop-out, p90 of 74 real losing trades, commander-approved 2026-11-09) is
the ACCOUNT-wide ceiling on open premium and NOTHING here touches it. A chest is
a per-strategy allowance for competing over that same ceiling. Funding a blocked
cell changes WHO may use the 47,619, not how much of it exists.

THE TARGET IS DERIVED, NOT PICKED. A cell is funded to

    MAX_TOTAL_PREMIUM / MAX_PREMIUM_CHEST_FRACTION  =  144,300

which is the smallest chest whose own 33% cap stops binding below the account
rail. Past that point the governor is the measured, approved account ceiling
instead of a per-strategy number nobody measured. It also survives premium
drift: gold moved 41,490 -> 44,060 inside two days, and funding to the exact
shortfall would re-break on the next tick up.

NO MONEY IS CREATED. Every rupee added to a recipient is removed from an
ARCHIVED donor in the SAME book, so each book's total `starting` is unchanged.
A donor is never taken below a zero chest. This mirrors 2026-08-12, where
200,000 moved from archived TrendRider to SessionShift and the arena total
stayed at 400,000.

WHAT IT DOES NOT TOUCH
Risk constants (MAX_PREMIUM_CHEST_FRACTION, exposure.*), strategy status, scope,
open positions, realized P&L or charges. Only `capital.starting`, and only on
cells this run names.

WHY THIS IS A TOOL AND NOT AN EDIT
A RUNNING HOKAGE OVERWRITES THE PORTFOLIO JSON FROM MEMORY. He holds the book in
process and writes it back, so a hand-edit made while he is up disappears at the
next save with nothing logged. So this refuses to apply unless the process is
gone, and an unknown answer counts as RUNNING - the dangerous direction is
writing into a race. It copies both books first, because the brain backup task
is still not registered.

THE RULE THIS HONOURS, from bots/strategy/mcx_portfolio.py:
    "Whenever a strategy's status or supported_assets moves, check
    capital.starting in the same edit. A strategy with a zero or negative chest
    does not fail loudly - it competes, wins, and silently never fills."
A donor left at a zero chest WILL be caught if it is ever un-archived, because
`audit_strategy_chests` reports any non-archived cell whose chest is <= 0. Both
sides of every transfer get a history entry saying what moved and why.

USAGE
    python tools/ops/fund_chests.py              # show the plan, change nothing
    python tools/ops/fund_chests.py --apply      # Hokage must be stopped
"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

BOOKS = ("strategy_portfolio.json", "mcx_strategy_portfolio.json")

#: Below this, a transfer is noise. The derived target is a division, so a
#: cell sitting AT it can still read as short by fractions of a rupee - and a
#: 15-paise transfer would rewrite two records and append two history entries
#: to change nothing. Found by test_an_instrument_too_big_even_at_target.
MIN_TRANSFER = 100.0

#: Statuses that cannot place an order, so an idle chest on one is spare.
DEAD = {"ARCHIVED"}
#: Statuses that are not competing today. PARKED keeps being measured and is
#: reversible, so it is neither a donor nor a recipient: taking its chest would
#: quietly make un-parking impossible, and funding it would fund a cell that is
#: deliberately not trading.
BENCHED = {"PARKED"}


def hokage_is_running() -> bool:
    """True if any process is running start.py. Unknown counts as RUNNING.

    Same asymmetry as tools/ops/fund_cells.py: the dangerous direction is
    writing into a race, so a check that cannot answer must block the write.
    """
    try:
        import subprocess

        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*start.py*' }).ProcessId"],
            capture_output=True, text=True, timeout=30)
        return bool(out.stdout.strip())
    except Exception:
        return True


def chest_of(strat: dict) -> float:
    """Net of the broker, the same definition the bot's `_chest_of` uses."""
    cap = strat.get("capital") or {}
    return (float(cap.get("starting", 0.0) or 0.0)
            + float(cap.get("realized_pnl", 0.0) or 0.0)
            - float(cap.get("charges_paid", 0.0) or 0.0))


def price_lots(symbols: list[str]) -> tuple[dict[str, float], list[str]]:
    """Cheapest of CE and PE per symbol, through the router's own seam.

    Returns (costs, problems). A symbol that will not price is left OUT of
    costs and named in problems - an asset we could not PRICE is not an asset
    we cannot AFFORD, and funding against a guess is how an approval inherits
    the wrong numbers.
    """
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")

    from bots.execution.options_router import OptionsRouter, OptionsRoutingError
    from integrations.brokers.kite_connection import KiteConnectionManager
    from integrations.brokers.kite_market_data_provider import KiteMarketDataProvider
    from integrations.brokers.secrets import SecretManager

    problems: list[str] = []
    manager = KiteConnectionManager(SecretManager())
    status = manager.connect()
    if not getattr(status, "connected", bool(status)):
        return {}, ["broker session is not live - log in first, then re-run"]

    provider = KiteMarketDataProvider(manager)
    router = OptionsRouter(price_source=provider)
    costs: dict[str, float] = {}
    for symbol in symbols:
        if not OptionsRouter.routes(symbol):
            problems.append(f"{symbol}: not options-routed")
            continue
        try:
            spot = float(provider.get_price(symbol))
        except Exception as exc:
            problems.append(f"{symbol}: no underlying quote ({exc})")
            continue
        best = None
        for option_type in ("CE", "PE"):
            try:
                _c, _p, per_lot = router.price_one_lot(symbol, option_type, spot)
            except (OptionsRoutingError, Exception) as exc:
                problems.append(f"{symbol} {option_type}: {exc}")
                continue
            if best is None or per_lot < best:
                best = per_lot
        if best is not None:
            costs[symbol.upper()] = best
    return costs, problems


def target_chest() -> float:
    """The smallest chest whose own cap stops binding below the account rail."""
    from bots.execution import exposure
    from bots.execution.options_router import MAX_PREMIUM_CHEST_FRACTION

    return exposure.MAX_TOTAL_PREMIUM / MAX_PREMIUM_CHEST_FRACTION


def plan_book(book: dict, costs: dict[str, float]) -> tuple[list[dict], list[str]]:
    """Which cells are blocked, and which idle chest pays for them.

    Returns (transfers, notes). A transfer is
    {recipient, recipient_id, donor, donor_id, amount, reason}.
    """
    from bots.execution.options_router import chest_ceiling

    strategies = book.get("strategies") or {}
    notes: list[str] = []
    want = target_chest()

    blocked: list[tuple[str, dict, float, float, str]] = []
    for sid, strat in strategies.items():
        status = str(strat.get("status") or "").upper()
        if status in DEAD or status in BENCHED:
            continue
        chest = chest_of(strat)
        if chest <= 0:
            notes.append(f"{strat.get('name', sid)} has a chest of {chest:,.0f} "
                         f"- broke, not merely short; the chest audit owns that")
            continue
        scope = {str(a).upper() for a in (strat.get("supported_assets") or [])}
        priced = {a: c for a, c in costs.items() if not scope or a in scope}
        if not priced:
            notes.append(f"{strat.get('name', sid)}: nothing in its scope "
                         f"priced, so affordability is UNVERIFIED - not funded")
            continue
        asset, cheapest = min(priced.items(), key=lambda kv: kv[1])
        if cheapest <= chest_ceiling(chest):
            continue
        blocked.append((sid, strat, chest, cheapest, asset))

    # Donors: ARCHIVED cells with a positive chest, richest first, so the
    # fewest records are disturbed.
    donors = sorted(
        ((sid, s, chest_of(s)) for sid, s in strategies.items()
         if str(s.get("status") or "").upper() in DEAD and chest_of(s) > 0),
        key=lambda row: row[2], reverse=True)

    transfers: list[dict] = []
    for sid, strat, chest, cheapest, asset in blocked:
        shortfall = want - chest
        if shortfall < MIN_TRANSFER:
            # Already at target and still blocked: the instrument is simply
            # too big for this account, and no reshuffle fixes that.
            notes.append(
                f"{strat.get('name', sid)} is already at the {want:,.0f} target "
                f"(chest {chest:,.0f}) and its cheapest lot ({asset} at "
                f"{cheapest:,.0f}) still does not fit. This is not a funding "
                f"problem and no reshuffle will make it one")
            continue
        remaining = shortfall
        for i, (d_sid, d_strat, d_chest) in enumerate(donors):
            if remaining <= 0 or d_chest <= 0:
                continue
            take = min(remaining, d_chest)
            if take < MIN_TRANSFER:
                continue
            transfers.append({
                "book_recipient": sid,
                "recipient": strat.get("name", sid),
                "donor_id": d_sid,
                "donor": d_strat.get("name", d_sid),
                "amount": round(take, 2),
                "reason": (f"{strat.get('name', sid)} is scoped to {asset}, whose "
                           f"cheapest lot is {cheapest:,.0f}, against a cap of "
                           f"{chest_ceiling(chest):,.0f} on a {chest:,.0f} chest"),
            })
            donors[i] = (d_sid, d_strat, d_chest - take)
            remaining -= take
        if remaining > 0:
            notes.append(
                f"{strat.get('name', sid)} is short {shortfall:,.0f} and only "
                f"{shortfall - remaining:,.0f} of idle archived chest exists in "
                f"this book; {remaining:,.0f} unfunded. No money was invented")
    return transfers, notes


def apply_transfers(book: dict, transfers: list[dict]) -> None:
    """Move `capital.starting` only, and record both sides."""
    now = datetime.now(timezone.utc).isoformat()
    strategies = book["strategies"]
    for t in transfers:
        rec = strategies[t["book_recipient"]]
        don = strategies[t["donor_id"]]
        amount = float(t["amount"])

        for strat, delta, other, direction in (
            (rec, +amount, t["donor"], "received"),
            (don, -amount, t["recipient"], "released"),
        ):
            cap = strat.setdefault("capital", {})
            before = float(cap.get("starting", 0.0) or 0.0)
            cap["starting"] = round(before + delta, 2)
            strat.setdefault("history", []).append({
                "timestamp": now,
                "event": (
                    f"Commander directive 2026-12-01 (\"session shift cant trade "
                    f"due to shortage of funds / fix all such issues\"): "
                    f"capital.starting {before:,.0f} -> {cap['starting']:,.0f}, "
                    f"{direction} {amount:,.0f} "
                    f"{'from' if direction == 'received' else 'to'} {other}. "
                    f"{t['reason']}. Funded to "
                    f"MAX_TOTAL_PREMIUM / MAX_PREMIUM_CHEST_FRACTION = "
                    f"{target_chest():,.0f}, the smallest chest whose own cap "
                    f"stops binding below the account-wide rail. Book total "
                    f"unchanged; no synthetic cash. Risk constants untouched."
                ),
            })


def main() -> int:
    from hokage.memory.resolver import brain_root
    from bots.execution.options_router import chest_ceiling

    apply = "--apply" in sys.argv[1:]
    folder = Path(brain_root()) / "portfolio"

    universe = ["NIFTY", "BANKNIFTY", "SENSEX",
                "CRUDEOIL", "NATURALGAS", "GOLDM", "SILVERM"]
    costs, problems = price_lots(universe)
    print("ONE LOT, CHEAPEST OF CE/PE (live chain)")
    for a in sorted(costs):
        print(f"  {a:12} {costs[a]:>11,.0f}")
    for p in problems:
        print(f"  ! {p}")
    if not costs:
        print("\nNothing priced. Refusing to plan a funding move against no "
              "prices - that is how an approval inherits the wrong numbers.")
        return 1
    print(f"\nTARGET CHEST {target_chest():,.0f}  "
          f"(= MAX_TOTAL_PREMIUM / MAX_PREMIUM_CHEST_FRACTION)")

    all_transfers: list[tuple[Path, dict, list[dict]]] = []
    for name in BOOKS:
        path = folder / name
        if not path.exists():
            print(f"\n{name}: not found, skipped")
            continue
        book = json.loads(path.read_text(encoding="utf-8-sig"))
        transfers, notes = plan_book(book, costs)
        print(f"\n=== {name}")
        for n in notes:
            print(f"  note: {n}")
        if not transfers:
            print("  every live cell can already afford a lot in its scope.")
        for t in transfers:
            print(f"  {t['donor']} (ARCHIVED) -> {t['recipient']}: "
                  f"{t['amount']:,.0f}")
            print(f"      because {t['reason']}")
        if transfers:
            all_transfers.append((path, book, transfers))

    if not all_transfers:
        print("\nNothing to do.")
        return 0

    if not apply:
        print("\nShown only. Re-run with --apply (Hokage must be stopped).")
        return 0

    if hokage_is_running():
        print("\nREFUSING: Hokage is running (or could not be checked). He holds "
              "the book in memory and writes it back, so this edit would "
              "vanish at his next save with nothing logged. Stop him first.")
        return 1

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for path, book, transfers in all_transfers:
        backup = path.with_name(f"{path.stem}.{stamp}.before-fund-chests.json")
        shutil.copy2(path, backup)
        print(f"\nbacked up -> {backup}")

        before_total = sum(float((s.get('capital') or {}).get('starting', 0.0) or 0.0)
                           for s in book["strategies"].values())
        apply_transfers(book, transfers)
        after_total = sum(float((s.get('capital') or {}).get('starting', 0.0) or 0.0)
                          for s in book["strategies"].values())
        if round(before_total, 2) != round(after_total, 2):
            print(f"ABORTED on {path.name}: book total would change "
                  f"{before_total:,.2f} -> {after_total:,.2f}. No money may be "
                  f"created or destroyed here. Nothing written.")
            return 1

        path.write_text(json.dumps(book, indent=2), encoding="utf-8")
        print(f"written  -> {path}")
        for sid, s in book["strategies"].items():
            if any(t["book_recipient"] == sid or t["donor_id"] == sid
                   for t in transfers):
                c = chest_of(s)
                print(f"  {s.get('name', sid):16} {str(s.get('status')):9} "
                      f"chest {c:>11,.0f}  cap {chest_ceiling(c):>10,.0f}")
    print("\nDone. Restart Hokage to load it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
