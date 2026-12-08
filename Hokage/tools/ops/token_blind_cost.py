"""How much market time has the DEAD TOKEN eaten, and was anyone told?

    python tools/ops/token_blind_cost.py
    python tools/ops/token_blind_cost.py --days 14
    python tools/ops/token_blind_cost.py --alerts

WHY THIS EXISTS. `line_drop_cost.py` measures what the NETWORK costs and
excludes auth on purpose - a dropped line and a refused session are different
damages with different fixes. That left the larger one unmeasured: Kite
invalidates the overnight access token at 04:30 IST every single day, because
04:30 IST is 23:00 UTC, and nothing in the system can renew it. Only the
commander can, by hand, and until 2026-12-09 the alarm that asks him to was
latched to the IST date - so it spent the day's only sentence at 04:30 while
he was asleep.

Run on 2026-12-09, before that change, over every log on disk:

    41 days carried an auth outage; 28 of them lost market-open time
    4,280 minutes - 71.3 hours - blind WHILE A MARKET WAS OPEN
    worst single day 2026-12-02: 890 minutes, the entire session

This tool exists so that number can be re-derived rather than remembered, and
so the alerting change can be judged against it in a month.

WHAT IT MEASURES, AND WHAT IT CANNOT.

  * THE ORACLE IS THE SELF-HEAL'S OWN RETRY STREAK. When the session is
    refused, the bot re-reads the env file once a minute looking for a token
    the commander has replaced, and logs it. That loop runs ONLY while blind,
    so its minutes are the cleanest available record of blindness. It is an
    accident of a log line rather than a designed record, which is a real
    fragility: quieting that logger would silently kill this measurement.

  * IT IS A LOWER BOUND, like the network tool and for a better reason. The
    retry loop can only log while the process is alive. A blindness that
    begins with Hokage himself dead is not counted here at all - ask
    `session_coverage.py` for that.

  * THE HEARTBEAT CANNOT ANSWER THIS. `watchdog_heartbeats` holds the one
    signal that provably means "a quote came back", and it is upserted: one
    row per subsystem, latest only, no history. The brain cannot say when
    Hokage could last see. That is why this reads logs.

  * MARKET-OPEN MINUTES ARE THE ONLY ONES THAT COST ANYTHING, and the close
    is seasonal - MCX runs to 23:55 between November and March. The session
    bounds come from `trading_calendar`, never from a literal here.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hokage.memory import trading_calendar as tc  # noqa: E402

_STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d):\d\d,\d+ \[")

#: A refused SESSION, never a dropped line. Both were labelled "Kite API
#: Network Error" before 2026-11-13; these are the post-fix markers.
_REFUSED = ("REFUSED THE SESSION", "Market data feed is DOWN (auth)")

#: The self-heal re-reading the env file, once a minute, only while blind.
_RETRY = "Loaded variables from secure local env wrapper"

#: The alarm actually reaching Telegram, so "was he told" is answerable.
_TOLD = "HOKAGE IS BLIND"

#: MCX opens first on an ordinary day, so it bounds the union session. Asked
#: of nothing else here because the OPEN is not seasonal; the close is, and
#: that comes from the calendar.
_FIRST_BELL = dt.time(9, 0)


def scan(log_dir: Path) -> tuple[dict, dict]:
    """(blind minutes by date, alert count by date)."""
    blind: dict[dt.date, set[dt.time]] = {}
    told: dict[dt.date, int] = {}
    for path in sorted(glob.glob(str(log_dir / "hokage_*_err.log"))):
        refused = False
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                found = _STAMP.match(line)
                if not found:
                    continue
                stamp = dt.datetime.strptime(found.group(1), "%Y-%m-%d %H:%M")
                if any(marker in line for marker in _REFUSED):
                    refused = True
                if _TOLD in line:
                    told[stamp.date()] = told.get(stamp.date(), 0) + 1
                if refused and _RETRY in line:
                    blind.setdefault(stamp.date(), set()).add(stamp.time())
    return blind, told


def open_minutes(day: dt.date, minutes: set[dt.time]) -> int:
    """How many of those minutes fell inside the day's union session."""
    if tc.nothing_trades(day):
        return 0
    close = tc.ordinary_session_end(day, "MCX")
    return sum(1 for at in minutes if _FIRST_BELL <= at < close)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=0,
                        help="only the last N days (default: every log on disk)")
    parser.add_argument("--alerts", action="store_true",
                        help="show how many times he was actually told")
    parser.add_argument("--logs", default=str(ROOT / "logs"))
    args = parser.parse_args()

    blind, told = scan(Path(args.logs))
    if not blind:
        print("No auth outage found in any log. Either the token has not "
              "lapsed, or the self-heal is not logging - check before "
              "believing the first one.")
        return 0

    days = sorted(blind)
    if args.days:
        cutoff = max(days) - dt.timedelta(days=args.days)
        days = [day for day in days if day >= cutoff]

    header = f"{'day':<12}{'blind':>8}{'while OPEN':>12}"
    if args.alerts:
        header += f"{'told':>6}"
    header += "   first -> last"
    print(header)
    print("-" * (len(header) + 8))

    total = total_open = costly = 0
    for day in days:
        minutes = sorted(blind[day])
        cost = open_minutes(day, blind[day])
        total += len(minutes)
        total_open += cost
        costly += 1 if cost else 0
        row = f"{day}{len(minutes):>8}{cost:>12}"
        if args.alerts:
            row += f"{told.get(day, 0):>6}"
        shut = "  (market shut)" if tc.nothing_trades(day) else ""
        row += (f"   {minutes[0].strftime('%H:%M')} -> "
                f"{minutes[-1].strftime('%H:%M')}{shut}")
        print(row)

    print("-" * (len(header) + 8))
    print(f"days with an auth outage: {len(days)}   "
          f"of them losing market-open time: {costly}")
    print(f"blind: {total} min ({total / 60:.1f} h)   "
          f"blind WHILE A MARKET WAS OPEN: {total_open} min "
          f"({total_open / 60:.1f} h)")
    if args.alerts:
        spoken = sum(told.get(day, 0) for day in days)
        print(f"alerts actually sent across those days: {spoken}"
              f"  ({spoken / len(days):.1f} per day)")
    print("\nLower bound: the retry loop can only log while Hokage is alive. "
          "A blindness that starts with the process already dead is not here "
          "- ask session_coverage.py.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
