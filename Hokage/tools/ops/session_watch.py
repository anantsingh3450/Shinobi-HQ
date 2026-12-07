"""Watch a running Hokage and emit one line per thing worth knowing.

WHY THIS EXISTS. Two monitors on the raw log expired silent on 2026-12-07,
and silence from a log tail is indistinguishable from the process being dead:
`tail -f` on a file nobody is writing to looks exactly like `tail -f` on a
file whose writer exited. The first filter had no heartbeat at all; the second
used the capital-regime line as one, which turns out to print only at boot.

So this does not tail anything. It polls, and it reports a CHANGE:

  * the process going away, or coming back                     -> always
  * an ERROR or CRITICAL line that is new since the last poll  -> always
  * a position opening or closing                              -> always
  * the blocking reason for an asset changing                  -> always
  * nothing having changed, once an hour                       -> heartbeat

A repeated THIN_TAPE every twelve minutes is not news and is not emitted; it
turning into something else is. The hourly heartbeat exists so that silence
means "the watcher died", not "the system is fine" - the distinction the two
dead monitors could not make.

Read-only. Opens both databases with mode=ro and never writes to either.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import sqlite3
import sys
import time

#: Emit an "all quiet" line after this long with nothing to say, so that
#: silence from this script can only mean the script is gone.
HEARTBEAT_SECONDS = 3600

#: How often to look. The scan cycle is ~12-15 min, so this is far finer than
#: the thing it watches and costs two indexed queries.
POLL_SECONDS = 60

ERROR_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \[(ERROR|CRITICAL)\]")


def brain_root() -> pathlib.Path:
    return pathlib.Path(os.environ.get("HOKAGE_BRAIN_ROOT", r"C:\Hokage\hokage_brain"))


def say(text: str) -> None:
    """One event, one line, flushed. stdout is the event stream."""
    print(f"{dt.datetime.now():%H:%M:%S} {text}", flush=True)


def ro(path: pathlib.Path) -> tuple[sqlite3.Connection | None, str]:
    """Open read-only, and SAY WHY if it could not.

    A watcher that cannot reach its database must not look calm. My previous
    day-watch reported "no trade" for four days because a relative path
    resolved to nothing and the failure was swallowed as "no change" - the
    quiet answer and the healthy answer were the same sentence. So the caller
    gets a reason string it is expected to emit, not a bare None.
    """
    if not path.exists():
        return None, f"cannot see the ledger: {path} does not exist"
    try:
        return sqlite3.connect(
            f"{path.as_uri()}?mode=ro", uri=True, timeout=5), ""
    except sqlite3.Error as exc:
        return None, f"cannot open the ledger {path}: {exc}"


def alive(pid: int) -> bool:
    """Whether the process is still there, without signalling it."""
    if sys.platform == "win32":
        import subprocess
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return False
    return True


def first_reason(raw: str | None) -> str:
    """The leading blocker, short enough for one line."""
    try:
        items = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return (raw or "")[:90]
    if not items:
        return "no reason recorded"
    text = str(items[0])
    # "VolumeEngine: THIN_TAPE: Volume ratio 0.274x < required 0.500x" is the
    # useful part; the strategy name repeated twice is not.
    return text[:110]


#: Any run of digits, with or without a decimal point or a colon.
_NUMBERS = re.compile(r"\d+(?:[.:]\d+)*")


def blocker_key(reason: str) -> str:
    """What the blocker IS, with the measurements taken out.

    The reasons carry live numbers - "Volume ratio 0.330x < required 0.500x",
    "(clock 10:45)" - so comparing whole sentences makes every scan a change
    and the watch floods, which is its own kind of blindness: a stream nobody
    can read, and one the monitor shuts off for volume. The identity of the
    gate is what changes rarely and matters: THIN_TAPE for two hours is one
    fact, THIN_TAPE becoming something else is news.
    """
    return _NUMBERS.sub("#", reason)


def latest_reasons(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Per asset: (timestamp, leading reason) from the newest journal row."""
    rows = conn.execute(
        "SELECT asset, timestamp, reasons FROM no_trade_decisions "
        "WHERE timestamp >= ? ORDER BY timestamp",
        ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=14))
         .strftime("%Y-%m-%dT%H:%M"),),
    ).fetchall()
    out: dict[str, tuple[str, str]] = {}
    for asset, stamp, reasons in rows:
        out[asset] = (stamp, first_reason(reasons))
    return out


def open_ledger(conn: sqlite3.Connection) -> dict[str, str]:
    """The newest rows, each rendered as the one line that describes it.

    PHANTOMS ARE LABELLED, NOT DROPPED. 292 of the 428 rows in `positions`
    carry a PHANTOM tag in `failure_reason` - the ghost-sync churn - so a
    reader that treats every row as a trade is wrong about two thirds of the
    book. A lab measuring the record must exclude them outright. This is not
    a lab: it is a live watch, and a phantom APPEARING is itself worth
    seeing, because that is the ghost flattening a real paper trade. So it
    is carried with the word in front of it, where it can never be read as
    an entry.
    """
    rows = conn.execute(
        "SELECT position_id, market, direction, quantity, entry_price, status, "
        "closed_at, realized_pnl, failure_reason "
        "FROM positions ORDER BY opened_at DESC LIMIT 60"
    ).fetchall()
    out = {}
    for pid, market, direction, qty, entry, status, closed, pnl, why in rows:
        if not closed:
            state = "OPEN"
        elif pnl is not None:
            state = f"CLOSED {pnl:+,.0f}"
        else:
            state = "CLOSED"
        phantom = "PHANTOM " if str(why or "").upper().startswith("PHANTOM") else ""
        out[str(pid)] = (f"{phantom}{market} {direction} qty {qty:g} "
                         f"@ {entry} -> {state}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pid", type=int, required=True,
                    help="the Hokage process to watch")
    ap.add_argument("--log", default="", help="its error log, for ERROR lines")
    ap.add_argument("--once", action="store_true",
                    help="one pass and exit, for tests")
    ap.add_argument("--passes", type=int, default=0,
                    help="run exactly this many polls and exit (0 = forever)")
    ap.add_argument("--poll", type=float, default=POLL_SECONDS,
                    help="seconds between polls")
    ap.add_argument("--heartbeat", type=float, default=HEARTBEAT_SECONDS,
                    help="seconds of nothing-to-say before an all-quiet line")
    args = ap.parse_args()
    passes = 1 if args.once else args.passes

    hokage = brain_root() / "hokage.db"
    reasons: dict[str, tuple[str, str]] = {}
    ledger: dict[str, str] = {}
    log_size = 0
    was_alive = True
    last_said = time.monotonic()
    first = True
    db_complaint = ""
    done = 0

    logp = pathlib.Path(args.log) if args.log else None
    if logp and logp.exists():
        log_size = logp.stat().st_size

    while True:
        spoke = False

        # ---------------------------------------------------- is he there
        now_alive = alive(args.pid)
        if not now_alive and was_alive:
            say(f"*** HOKAGE PID {args.pid} IS GONE ***")
            spoke = True
        elif now_alive and not was_alive:
            say(f"PID {args.pid} is answering again")
            spoke = True
        was_alive = now_alive

        # ------------------------------------------- new ERROR/CRITICAL
        if logp and logp.exists():
            size = logp.stat().st_size
            if size < log_size:
                # Rotated or replaced - a new boot writes a new file.
                say(f"log shrank ({log_size} -> {size}); following from the top")
                log_size, spoke = 0, True
            if size > log_size:
                with logp.open("r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(log_size)
                    for line in fh:
                        if ERROR_LINE.match(line):
                            say(line.rstrip()[:200])
                            spoke = True
                log_size = size

        # ------------------------------------------------ ledger changes
        conn, why = ro(hokage)
        if conn is None:
            # Emit the reason once, and again only if it changes. A watcher
            # that cannot read the ledger says so; it does not go quiet.
            if why != db_complaint:
                say(f"*** {why} ***")
                db_complaint, spoke = why, True
        else:
            if db_complaint:
                say("ledger readable again")
                db_complaint, spoke = "", True
            try:
                now_ledger = open_ledger(conn)
                for pid, desc in now_ledger.items():
                    if not first and now_ledger.get(pid) != ledger.get(pid):
                        say(f"LEDGER {desc}")
                        spoke = True
                ledger = now_ledger

                now_reasons = latest_reasons(conn)
                for asset, (stamp, reason) in now_reasons.items():
                    before = reasons.get(asset, ("", ""))[1]
                    # Compared on identity, reported with the live numbers.
                    if blocker_key(reason) != blocker_key(before):
                        verb = "blocked by" if before else "first seen"
                        say(f"{asset}: {verb} {reason}")
                        spoke = True
                reasons = now_reasons
            finally:
                conn.close()

        first = False
        if spoke:
            last_said = time.monotonic()
        elif time.monotonic() - last_said >= args.heartbeat:
            assets = ", ".join(sorted(reasons)) or "no assets journalled"
            say(f"all quiet - PID {args.pid} up, unchanged: {assets}")
            last_said = time.monotonic()

        done += 1
        if passes and done >= passes:
            return 0
        time.sleep(args.poll)


if __name__ == "__main__":
    raise SystemExit(main())
