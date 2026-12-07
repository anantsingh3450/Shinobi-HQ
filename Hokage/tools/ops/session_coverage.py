"""How many sessions was Hokage actually awake for?

    python tools/ops/session_coverage.py
    python tools/ops/session_coverage.py --weeks 12

WHY THIS EXISTS. On 2026-10-16 the question was why no trade had been taken
since 2026-09-22. The gate tally said entry modules were standing aside, the
signal-rate lab said the modules fire as often as they ever have, and both
were answering a question nobody had checked the premise of.

The premise was false. Hokage's last process before the gap died at
2026-09-23 06:27, and the next one started 2026-10-09 18:26 — sixteen
calendar days, twelve trading sessions, with no process, no decisions and no
log file. There was a second gap from 09-05 to 09-20.

AND THE WATCH DID NOT CATCH IT. `logs/liveness.log` has no entries for those
days either. The external liveness probe was built after a 3h39m death that
Hokage reported as "Health Score 100/100", on the principle that his own
watchdog dies with him — but it runs as a Windows scheduled task on the same
laptop under the same interactive logon. It is independent of the PROCESS and
not of the MACHINE, and the machine is what went away. A probe that shares a
failure domain with the thing it watches cannot report that domain failing.

So the single largest determinant of how fast Hokage learns is not his
strategy. It is how many sessions he is awake for, and nothing measured it.

WHAT COUNTS AS A SESSION. The candle archive, not a hardcoded calendar. A day
with archived index candles is a day the market traded; this needs no holiday
list and stays correct as the archive grows. A day the archive does not know
about is reported as unknown, never as a day Hokage missed.

AND A JOURNAL ROW IS NOT PROOF HE COULD SEE. Added 2026-12-03: a day can have
rows in the journal and still be worth nothing, because a scan that failed on
the broker session writes a row like any other. 2026-12-02 wrote 52 of them,
48 saying "Venue is not connected", and would have scored as a full session.
Those days are now reported as BLIND — not covered, not missed. See
BLIND_CAUSES.

THIS MEASURES, IT DOES NOT ALARM. The fix for an unwatched machine is a watch
that does not live on it, and that is the commander's call to make.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from hokage.memory.resolver import brain_root  # noqa: E402

#: The index whose archived days define "the market was open". An index is a
#: calculation published on every trading day, so its presence is the cleanest
#: available proxy for a session and it carries no holiday table to rot.
SESSION_SYMBOL = "NIFTY"

#: A session with fewer decisions than this is counted as PARTIAL rather than
#: covered. A process that booted at 15:00 and recorded four rows was not
#: awake for that session in any sense that produces learning.
MIN_DECISIONS_FOR_A_FULL_SESSION = 20

#: A ROW IN THE JOURNAL IS NOT PROOF HOKAGE COULD SEE.
#:
#: Found 2026-12-03, analysing 12-02 — a session the commander did not log in
#: for. Hokage was up the whole day and wrote 52 journal rows, 48 of which say
#: "Scan pipeline error for NIFTY: Venue is not connected." He had no prices,
#: no setups and no chance of a trade, and this tool was about to count it as
#: a FULL COVERED SESSION on the strength of those 48 rows.
#:
#: That is the failure this file's own docstring warns about from the other
#: side: the no-trade journal is the uptime proxy, so padding it forges
#: coverage. The index league writes a journal row for a blind scan; the MCX
#: league writes none and logs ARENA BLACKOUT instead. So one league inflates
#: the proxy and the other does not, and neither was being read correctly.
#:
#: Over the archive: 655 of 6,182 journal rows are blindness, and five days
#: change classification once they stop counting — 2026-07-27 and 2026-09-21
#: were entirely blind while being scored as recorded sessions.
#:
#: BLINDNESS IS SCORED BY DOMINANCE, NOT UNANIMITY. The first cut of this rule
#: asked for `sighted == 0`, which left the other three of those five days in
#: `partial` — and `partial` is a statement about how much evidence a session
#: produced, not about why. Re-measured 2026-12-07 across 125 sessions: three
#: move from partial to BLIND, `covered` does not change, and every one of
#: them was 91-96% blind (09-04 3 sighted of 33, 11-05 3 of 75, 12-02 4 of
#: 52). A session that could see for 4 of 52 scans had a login problem, and
#: calling it thin points the fix at the wrong thing.
#:
#: These are the causes actually observed in the table, not a guess at what an
#: outage might look like. Every one is a broker/line/auth failure reaching
#: the scan loop, and a row carrying any of them is not evidence of sight.
#: Matching a cause anywhere in the row errs toward reporting LESS coverage,
#: which is the safe direction for a number the go-live gate reads.
BLIND_CAUSES = (
    "Venue is not connected",        # no broker handle at all
    "HTTPSConnectionPool",           # DNS / connection refused — the wifi drop
    "api_key",                       # Incorrect `api_key` or `access_token`
    "access_token",
    "Request failed (kt-common)",    # broker returned an error, not a price
)


def is_blind(reasons: str | None) -> bool:
    """Whether this journal row was written while Hokage could not see.

    A blind row documents an outage, which is worth keeping. It is simply not
    a decision, and must never be counted as one.
    """
    text = reasons or ""
    return any(cause in text for cause in BLIND_CAUSES)


def trading_days(start: dt.date, end: dt.date) -> list[dt.date]:
    """Days the market traded, from the candle archive."""
    db = brain_root() / "candles.db"
    if not db.exists():
        return []
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT substr(ts,1,10) FROM candles "
            "WHERE symbol=? AND ts>=? AND ts<=? ORDER BY 1",
            (SESSION_SYMBOL, start.isoformat(), end.isoformat() + " 23:59:59"),
        ).fetchall()
    finally:
        conn.close()
    return [dt.date.fromisoformat(r[0]) for r in rows]


def decisions_by_day(start: dt.date, end: dt.date
                    ) -> dict[dt.date, tuple[int, int]]:
    """Per day: (rows written, rows written while he could actually see).

    Both numbers are returned because the difference is the finding. A day
    with rows but no sighted ones is a day Hokage was awake and blind, which
    is neither a covered session nor a missed one.
    """
    db = brain_root() / "hokage.db"
    if not db.exists():
        return {}
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT substr(timestamp,1,10) d, reasons FROM no_trade_decisions "
            "WHERE timestamp>=? AND timestamp<=?",
            (start.isoformat(), end.isoformat() + "T23:59:59Z"),
        ).fetchall()
    finally:
        conn.close()
    out: dict[dt.date, tuple[int, int]] = {}
    for d, reasons in rows:
        day = dt.date.fromisoformat(d)
        total, sighted = out.get(day, (0, 0))
        out[day] = (total + 1, sighted + (0 if is_blind(reasons) else 1))
    return out


def coverage(start: dt.date, end: dt.date) -> dict:
    """Sessions the market was open against sessions Hokage recorded."""
    sessions = trading_days(start, end)
    seen = decisions_by_day(start, end)
    if not sessions:
        return {"sessions": 0}

    covered, partial, missed, blind = [], [], [], []
    for day in sessions:
        total, sighted = seen.get(day, (0, 0))
        unsighted = total - sighted
        if total == 0:
            missed.append(day)
        elif sighted == 0:
            # Awake, writing rows, and unable to see a single price.
            blind.append(day)
        elif sighted < MIN_DECISIONS_FOR_A_FULL_SESSION and unsighted > sighted:
            # DOMINANT, NOT UNANIMOUS. `sighted == 0` alone is a unanimity
            # test, and one late sighted row was enough to relabel an outage
            # as thin evidence: 2026-12-02 wrote 52 rows, 48 of them "Venue
            # is not connected", and scored `partial`. That label points at
            # the AMOUNT of evidence; the cause was a login that never
            # happened. The two buckets exist because the fixes differ -
            # missed is a process or a machine, blind is a login - so the
            # bucket has to follow the cause, and a day whose blindness
            # outweighs its sight belongs here. It also puts the day back
            # into `dark` below, which is what makes it extend a blackout
            # run instead of silently breaking one.
            blind.append(day)
        elif sighted < MIN_DECISIONS_FOR_A_FULL_SESSION:
            partial.append(day)
        else:
            covered.append(day)

    # The longest unbroken run of sessions that gathered NO evidence. A blind
    # day belongs in this run: it produced no setups, no decisions and no
    # learning, and calling it anything else is how a two-week hole hides.
    dark = set(missed) | set(blind)
    longest, run, worst = 0, 0, []
    current: list[dt.date] = []
    for day in sessions:
        if day in dark:
            run += 1
            current.append(day)
            if run > longest:
                longest, worst = run, list(current)
        else:
            run, current = 0, []

    return {
        "sessions": len(sessions),
        "covered": len(covered),
        "partial": len(partial),
        "missed": len(missed),
        "blind": len(blind),
        "blind_days": blind,
        "missed_days": missed,
        "longest_blackout": longest,
        "blackout_days": worst,
        "first": sessions[0],
        "last": sessions[-1],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--weeks", type=int, default=8)
    args = ap.parse_args()

    end = dt.date.today()
    start = end - dt.timedelta(weeks=args.weeks)

    print("=" * 76)
    print("  SESSION COVERAGE — how many sessions Hokage was awake for")
    print(f"  sessions come from the {SESSION_SYMBOL} candle archive, so no")
    print("  holiday calendar can go stale. A day the archive does not know")
    print("  about is not counted against him.")
    print("=" * 76)

    out = coverage(start, end)
    if not out.get("sessions"):
        print(f"\n  The candle archive holds no {SESSION_SYMBOL} days in this "
              f"window, so coverage cannot be measured.")
        print("  That is missing data, not a perfect record.")
        return 1

    pct = out["covered"] / out["sessions"] * 100.0
    print(f"\n  window            {out['first']} .. {out['last']}")
    print(f"  market sessions   {out['sessions']}")
    print(f"    recorded        {out['covered']}   ({pct:.0f}%)")
    print(f"    partial         {out['partial']}   "
          f"(fewer than {MIN_DECISIONS_FOR_A_FULL_SESSION} sighted decisions)")
    print(f"    BLIND           {out['blind']}   "
          f"(awake, but line/broker outages outweighed what he saw)")
    print(f"    MISSED          {out['missed']}   (no process at all)")
    if out["longest_blackout"]:
        days = out["blackout_days"]
        print(f"\n  longest blackout  {out['longest_blackout']} sessions   "
              f"{days[0]} .. {days[-1]}")
    def _days(label: str, days: list) -> None:
        if not days:
            return
        print(f"\n  {label}")
        line = "   "
        for day in days:
            if len(line) > 66:
                print(line)
                line = "   "
            line += f" {day.isoformat()}"
        if line.strip():
            print(line)

    _days("blind sessions (up, but mostly or wholly without prices):",
          out["blind_days"])
    _days("missed sessions:", out["missed_days"])

    print("\n  " + "-" * 72)
    if pct >= 95:
        print("  He is awake for the market. Uptime is not the bottleneck.")
    else:
        print(f"  He recorded {out['covered']} of {out['sessions']} sessions. "
              f"Every missed one is")
        print("  evidence not gathered — and the target for going live is a")
        print("  hundred paper round trips, which is a count of sessions as")
        print("  much as it is a count of setups.")
        print("  The liveness probe cannot catch this: it is a scheduled task")
        print("  on the same machine under the same interactive logon, so it")
        print("  goes down with what it is watching.")
    print("")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
