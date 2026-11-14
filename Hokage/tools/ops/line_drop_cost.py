"""How much market time has the network eaten, and did it eat it with money on?

    python tools/ops/line_drop_cost.py
    python tools/ops/line_drop_cost.py --days 30
    python tools/ops/line_drop_cost.py --positions

WHY THIS EXISTS. On 2026-11-14 the commander's line dropped nine times in a
day. Every one was logged correctly - the classifier added the day before
called them UNREACHABLE and refused to blame the token - and that is exactly
why they needed measuring rather than reading: a correctly-handled failure is
invisible in the only way that matters, because nothing is wrong except the
missing minutes.

WHAT IT MEASURES, AND WHAT IT CANNOT.

  * A DROP IS A MINUTE, NOT A LINE. One dropped poll writes several lines -
    three retries inside `get_quote`, plus the watchdog's own - so counting
    lines counts the retry loop. Minutes are deduplicated.

  * THE SPAN IS A LOWER BOUND. Success is not logged; only failure is. So an
    outage can only be measured from its first failing minute to its last,
    plus one poll interval for the minutes after the last failure and before
    the next success. A single isolated failing minute is reported as its own
    class - "at least one poll" - and never inflated into a duration.

  * IT IS NOT THE CANDLE ARCHIVE'S STORY. `candle_sync` backfills from Kite's
    historical API, so the archive can be complete across an outage the live
    feed slept through. The archive measures what Hokage can LEARN from; this
    measures what he could SEE at the time. A drop costs the second without
    touching the first, which is why a full archive is not evidence that
    nothing was lost.

  * AUTH IS NOT TRANSPORT. Lines are counted only when they carry a transport
    marker and no auth marker. Before 2026-11-13 both arrived labelled "Kite
    API Network Error" - that mislabelling is the defect those two days fixed
    - so the auth exclusion is done on the message text, which is the only
    thing the old log has.

  * WHICH HOST WENT AWAY DECIDES WHAT IT COST, and a first version of this
    tool did not ask. Across every log on disk the failures split
    api.telegram.org 12,133 / api.kite.trade 3,444 / hc-ping.com 27 - so
    counting "the line was down" pooled three different damages and reported
    mostly the wrong one:

        api.kite.trade   he cannot see the market    - a missed scan, and an
                                                      unmanaged stop if a
                                                      position is open
        api.telegram.org he cannot TELL the commander - the trade still runs;
                                                      the alert is what dies
        hc-ping.com      the dead-man switch cannot check in

    Telegram failing alone is its own finding and not a market outage: Indian
    ISPs block it far more often than they lose a route to Zerodha.

THE NUMBER THAT MATTERS IS THE LAST ONE. Minutes outside market hours cost
nothing. Minutes inside market hours cost a scan. Minutes inside market hours
WITH A POSITION OPEN are the only ones that can cost money, because a stop
that cannot see a price cannot fire - which is how a critical-battery sleep
turned into a 7.5h unmanaged position on 2026-08-2x.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

# NO FALLBACK, DELIBERATELY. The watchdogs carry one because a watchdog that
# cannot start because the code it watches fails to import is worse than no
# watchdog. That argument does not reach a measurement tool: one that cannot
# find the brain must stop, not quietly measure a different one. On 2026-10-09
# a duplicated lookup read a stale marker in OneDrive minutes after the brain
# moved to C:/Hokage, and reported a deliberate stop that was not there.
from hokage.memory.resolver import brain_root as _brain_root

BRAIN = _brain_root()
DB = BRAIN / "hokage.db"
LOGS = ROOT / "logs"

STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}):\d{2}")

#: A failure of the LINE. Lower-cased comparison.
TRANSPORT = (
    "getaddrinfo failed", "nameresolutionerror", "max retries exceeded",
    "read timed out", "connection aborted", "connection refused",
    "temporary failure in name resolution", "unreachable",
)

#: A failure of the SESSION. Any of these disqualifies the line, however many
#: transport markers it also carries - a wrapped auth failure inside a
#: ConnectionError is still the token.
AUTH = (
    "incorrect `api_key`", "incorrect api_key", "access_token",
    "tokenexception", "permissionexception", "authentication failed",
    "token expired",
)

#: How often the reconnect loop asks. Measured from the 2026-11-14 clusters,
#: which arrived at 12:36, 12:46, 12:56, 13:06, 13:16, 13:26 - ten minutes
#: apart to the second. Two failing minutes further apart than this are two
#: outages, not one long one.
POLL_MINUTES = 10

#: Exchange hours, IST. MCX is the wider of the two and the one that matters
#: for an evening drop; NSE equity options close at 15:30.
NSE = (dt.time(9, 15), dt.time(15, 30))
MCX = (dt.time(9, 0), dt.time(23, 30))


HOSTS = re.compile(r"host='([^']+)'|Failed to resolve '([^']+)'")
LOGGER = re.compile(r"\[(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\]\s+([\w.]+):")

#: The host whose absence blinds him to the market. Everything else costs
#: something, but not a price.
MARKET_HOST = "api.kite.trade"

#: Loggers that only ever talk to Zerodha, for the lines that report a
#: connection error without naming the host - ('Connection aborted.', ...)
#: arrives that way.
KITE_LOGGERS = ("hokage.marketdatawatchdog", "hokage.kiteconnection",
                "hokage.kitemarketdataprovider")

#: A REPORT ABOUT AN OUTAGE IS NOT AN OUTAGE, and this is the whole reason the
#: first run of this tool was wrong. Hokage's own blind-feed alert reads
#: "HOKAGE IS BLIND - MARKET DATA UNREACHABLE", so every delivery line for it
#: carries the word UNREACHABLE and was counted as a fresh failure: 1,711 of
#: them, a third of all the minutes measured, filed under "host not named".
#:
#: Same family as the rail that fired on the comment explaining the trap it
#: guarded (2026-11-09). A matcher that reads prose about the fault will find
#: the fault in the prose.
REPORT_LINES = (
    "telegram not sent", "telegram sent", "dropping a deferred",
    "deferred telegram queue", "telegram failed",
)


def _host(line: str) -> str:
    """Which host this line is complaining about.

    Returns '' when the line names no host and no logger that implies one,
    and None-like '' is reported in its own bucket rather than guessed into a
    real one. Lines that merely REPORT an outage are rejected upstream.
    """
    m = HOSTS.search(line)
    if m:
        return (m.group(1) or m.group(2) or "").lower()
    found = LOGGER.search(line)
    if found and found.group(1).lower() in KITE_LOGGERS:
        return MARKET_HOST
    return ""


def failing_minutes(days: int | None) -> dict[str, dict[dt.date, set]]:
    """Failing minutes BY HOST and date.

    Reads both streams: the `_err.log` carries WARNING and above, the plain
    log the rest, and which one a given line landed in has changed over the
    months. A minute present in both is one minute.

    A line that names no host lands under '' and is reported separately
    rather than being guessed into one of the real buckets.
    """
    cutoff = None
    if days:
        cutoff = dt.date.today() - dt.timedelta(days=days)

    out: dict[str, dict[dt.date, set]] = defaultdict(
        lambda: defaultdict(set))
    for path in sorted(LOGS.glob("hokage_*.log")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for line in text.splitlines():
            low = line.lower()
            if not any(t in low for t in TRANSPORT):
                continue
            if any(a in low for a in AUTH):
                continue
            if any(r in low for r in REPORT_LINES):
                continue
            m = STAMP.match(line)
            if not m:
                continue
            try:
                when = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M")
            except ValueError:
                continue
            if cutoff and when.date() < cutoff:
                continue
            out[_host(line)][when.date()].add(when)
    return out


def cluster(minutes: set[dt.datetime]) -> list[tuple[dt.datetime, dt.datetime]]:
    """Consecutive failing minutes into outages. Returns (first, last) pairs."""
    runs: list[tuple[dt.datetime, dt.datetime]] = []
    for when in sorted(minutes):
        if runs and (when - runs[-1][1]).total_seconds() <= POLL_MINUTES * 60:
            runs[-1] = (runs[-1][0], when)
        else:
            runs.append((when, when))
    return runs


def overlap(start: dt.datetime, end: dt.datetime,
            window: tuple[dt.time, dt.time]) -> int:
    """Minutes of [start, end] that fall inside a same-day clock window."""
    day = start.date()
    lo = dt.datetime.combine(day, window[0])
    hi = dt.datetime.combine(day, window[1])
    first = max(start, lo)
    last = min(end, hi)
    if last < first:
        return 0
    return int((last - first).total_seconds() // 60) + 1


def traded(day: dt.date) -> tuple[bool, bool]:
    """(NSE traded, MCX traded) for this date, per the calendar."""
    try:
        from hokage.memory import trading_calendar as tc
        nse = tc.session_kind(day, "NSE")
        mcx = tc.session_kind(day, "MCX")
        shut = tc.CLOSED
        return (nse is not None and nse != shut,
                mcx is not None and mcx != shut)
    except Exception:
        weekday = day.weekday() < 5
        return weekday, weekday


#: The alert Hokage raises when he cannot see a price.
BLIND_ALERT = "market data unreachable"


def alert_delivery() -> dict[str, int]:
    """Did the alarm about the outage survive the outage?

    THE ALARM SHARES A FAILURE DOMAIN WITH THE FAULT. Hokage tells the
    commander he is blind over Telegram, and the thing that blinds him is the
    line going away - which takes api.telegram.org with it. So the one message
    that matters is sent at exactly the moment it cannot be.

    This is the founding principle of the liveness probe, one layer out: "his
    own watchdog dies with him". The deferral queue is supposed to rescue it,
    and the counts below say how often it managed to.
    """
    counts = {"not_sent": 0, "sent": 0, "too_old": 0, "queue_full": 0}
    for path in sorted(LOGS.glob("hokage_*.log")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for line in text.splitlines():
            low = line.lower()
            if "too old to be worth sending" in low:
                counts["too_old"] += 1
            if "deferred telegram queue is full" in low:
                counts["queue_full"] += 1
            if BLIND_ALERT not in low:
                continue
            if "telegram not sent" in low:
                counts["not_sent"] += 1
            elif "telegram sent" in low:
                counts["sent"] += 1
    return counts


def by_hour(minutes_by_day: dict) -> dict[int, int]:
    """Failing minutes per hour of the IST clock.

    The most actionable view by a distance: a third of all market blindness
    sits in 06:00-08:00, where it costs nothing, and the expensive hour is
    09:00 - the MCX open - where four separate days begin a drop at exactly
    09:00. A total alone hides both facts.
    """
    hours: dict[int, int] = {h: 0 for h in range(24)}
    for mins in minutes_by_day.values():
        for when in mins:
            hours[when.hour] += 1
    return hours


def open_positions() -> list[tuple[dt.datetime, dt.datetime, str, float]]:
    """(opened, closed, market, realized) in IST for every closed position.

    `hokage.db` stores UTC and the log is IST, so one of the two has to move
    or every intersection below is 5h30m wrong.
    """
    if not DB.exists():
        return []
    rows = []
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        con.row_factory = sqlite3.Row
        # PHANTOMS EXCLUDED, and the count is the reason. 292 of the 425 rows
        # in `positions` are tagged PHANTOM from the 2026-07-15 reduce-only
        # exit runaway; 84 of those carry non-zero PnL totalling +26,770, which
        # the tag itself calls "churn between phantom positions, not trading".
        #
        # A first version of this tool asked only for realized_pnl <> 0, caught
        # 208 of the 292, and printed a book loss rate of 22% - which would be
        # a 78% win rate, and was wrong enough to make the overlap table below
        # look like a finding. The tag is the filter, not the PnL.
        for r in con.execute(
                "SELECT market, opened_at, closed_at, realized_pnl "
                "FROM positions WHERE opened_at IS NOT NULL "
                "AND (failure_reason IS NULL "
                "     OR failure_reason NOT LIKE 'PHANTOM%')"):
            try:
                opened = dt.datetime.fromisoformat(str(r["opened_at"]))
                closed = (dt.datetime.fromisoformat(str(r["closed_at"]))
                          if r["closed_at"] else None)
            except Exception:
                continue
            # Some rows carry an offset and some do not, and comparing the two
            # raises rather than being wrong quietly. Everything is stored UTC
            # either way, so the offset is dropped and the shift applied once.
            opened = opened.replace(tzinfo=None)
            if closed is not None:
                closed = closed.replace(tzinfo=None)
            shift = dt.timedelta(hours=5, minutes=30)
            rows.append((opened + shift,
                         (closed + shift) if closed else None,
                         str(r["market"] or ""),
                         float(r["realized_pnl"] or 0.0)))
    finally:
        con.close()
    return rows


def position_loss_rate() -> float | None:
    """What share of REAL closed positions lost money.

    The denominator for any "the outage overlapped losers" claim. Without it
    the overlap table reads as causation, which it is not. `open_positions`
    excludes the phantom rows, so this is 133 trades and not 425.
    """
    rows = open_positions()
    closed = [r for r in rows if r[1] is not None]
    if not closed:
        return None
    return sum(1 for r in closed if r[3] < 0) * 100 / len(closed)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=None,
                    help="only the last N days (default: every log on disk)")
    ap.add_argument("--positions", action="store_true",
                    help="list the outages that overlapped an open position")
    args = ap.parse_args()

    by_host = failing_minutes(args.days)
    if not by_host:
        print("No transport failures found in logs/.")
        return 0

    print("WHICH HOST WENT AWAY  (failing minutes, all hours)")
    for host in sorted(by_host, key=lambda h: -sum(
            len(v) for v in by_host[h].values())):
        minutes = sum(len(v) for v in by_host[host].values())
        days = len(by_host[host])
        label = host or "(host not named in the line)"
        note = "  <- blind to the market" if host == MARKET_HOST else ""
        print(f"  {label:<34} {minutes:>6} min over {days:>3} days{note}")
    print()

    by_day = by_host.get(MARKET_HOST, {})
    if not by_day:
        print(f"No {MARKET_HOST} failures in range - nothing blinded him.")
        return 0

    span = f"{min(by_day)} to {max(by_day)}"
    print("=" * 70)
    print(f"BLIND TO THE MARKET  ({MARKET_HOST})")
    print(f"  {span}  -  {len(by_day)} days with at least one drop")
    print()

    total_minutes = 0
    total_nse = 0
    total_mcx = 0
    singles = 0
    outages = 0
    worst: list[tuple[int, dt.datetime, dt.datetime]] = []
    all_runs: list[tuple[dt.datetime, dt.datetime]] = []

    for day in sorted(by_day):
        nse_open, mcx_open = traded(day)
        for first, last in cluster(by_day[day]):
            all_runs.append((first, last))
            outages += 1
            if first == last:
                singles += 1
            # The minutes after the last logged failure and before the next
            # successful poll are unmeasurable; one interval is the floor.
            minutes = int((last - first).total_seconds() // 60) + POLL_MINUTES
            total_minutes += minutes
            if mcx_open:
                total_mcx += overlap(first, last + dt.timedelta(
                    minutes=POLL_MINUTES), MCX)
            if nse_open:
                total_nse += overlap(first, last + dt.timedelta(
                    minutes=POLL_MINUTES), NSE)
            worst.append((minutes, first, last))

    print(f"  outages                 {outages}")
    print(f"  of those, single-poll   {singles}  "
          f"({singles * 100 // max(outages, 1)}%)")
    print(f"  wall-clock minutes      {total_minutes:,}  "
          f"({total_minutes / 60:.1f}h)  [lower bound]")
    print()
    print("  INSIDE EXCHANGE HOURS, on days the exchange traded:")
    print(f"    MCX 09:00-23:30       {total_mcx:,} min  "
          f"({total_mcx / 60:.1f}h)")
    print(f"    NSE 09:15-15:30       {total_nse:,} min  "
          f"({total_nse / 60:.1f}h)")
    print()

    hours = by_hour(by_day)
    peak = max(hours.values()) or 1
    print("  BY HOUR OF DAY (IST)")
    for hour in range(24):
        count = hours[hour]
        if not count:
            continue
        tag = ""
        if hour == 9:
            tag = "   <- MCX opens 09:00"
        elif hour == 15:
            tag = "   <- NSE closes 15:30"
        elif 6 <= hour < 8:
            tag = "   <- before any market opens"
        print(f"    {hour:02d}:00  {count:>4} min  "
              f"{'#' * int(count * 34 / peak)}{tag}")
    print()

    worst.sort(reverse=True)
    print("  LONGEST OUTAGES")
    for minutes, first, last in worst[:8]:
        nse_open, mcx_open = traded(first.date())
        tag = "trading day" if (nse_open or mcx_open) else "exchange shut"
        print(f"    {first:%Y-%m-%d %H:%M} to {last:%H:%M}  "
              f"{minutes:>4} min   {tag}")
    print()

    # ------------------------------- did the alarm survive the outage?
    alerts = alert_delivery()
    attempted = alerts["not_sent"] + alerts["sent"]
    if attempted:
        rate = alerts["sent"] * 100 / attempted
        print("  DID THE ALARM GET OUT?  (the 'MARKET DATA UNREACHABLE' alert)")
        print(f"    delivered                     {alerts['sent']:,} of "
              f"{attempted:,}   ({rate:.1f}%)")
        print(f"    deferred then dropped as old  {alerts['too_old']:,}")
        print(f"    deferral queue overflowed     {alerts['queue_full']:,}")
        print("    The line that blinds him takes api.telegram.org with it,")
        print("    so the alarm is sent exactly when it cannot be.")
        print()

    # ------------------------------------------------- the money question
    positions = open_positions()
    if not positions:
        print("  WITH A POSITION OPEN: no position history to compare.")
        return 0

    hits: list[tuple[dt.datetime, dt.datetime, str, float, int]] = []
    for first, last in all_runs:
        end = last + dt.timedelta(minutes=POLL_MINUTES)
        for opened, closed, market, pnl in positions:
            if closed is None:
                continue
            if opened <= end and first <= closed:
                blind = int((min(end, closed) - max(first, opened))
                            .total_seconds() // 60) + 1
                hits.append((first, last, market, pnl, blind))

    print(f"  WITH A POSITION OPEN: {len(hits)} overlaps")
    if hits:
        blind_total = sum(h[4] for h in hits)
        losers = [h for h in hits if h[3] < 0]
        print(f"    blind minutes on live money   {blind_total:,}")
        print(f"    overlapped a LOSING position  {len(losers)} of {len(hits)}"
              f"   ({sum(h[3] for h in losers):,.0f})")
        # AND THAT PROPORTION IS NOT EVIDENCE OF ANYTHING ON ITS OWN. The book
        # loses roughly 71% of its trades, so "most of the overlaps lost" is
        # what a coin would produce. Splitting taken trades by outcome and
        # reading the split as a cause is the error retracted on 2026-11-13;
        # the base rate is printed beside it so the comparison is unavoidable.
        base = position_loss_rate()
        if base is not None:
            share = len(losers) * 100 / max(len(hits), 1)
            print(f"    ... against a book loss rate of {base:.0f}%"
                  f"  (this sample: {share:.0f}%)")
            print("    A difference this small at n="
                  f"{len(hits)} is not a finding. The blind minutes are the")
            print("    cost; which trades they landed on is noise.")
        if args.positions:
            print()
            for first, last, market, pnl, blind in sorted(hits)[:40]:
                print(f"    {first:%Y-%m-%d %H:%M}-{last:%H:%M}  "
                      f"{market:<28} {pnl:>10,.0f}  blind {blind:>3} min")
        else:
            print("    (--positions lists them)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
