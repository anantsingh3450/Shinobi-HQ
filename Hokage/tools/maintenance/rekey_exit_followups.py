"""Re-key the post-exit corpus from the CONTRACT to one row per EXIT.

WHY. `exit_followups.position_id` is the PRIMARY KEY and the write is INSERT
OR IGNORE. For the first 26 days the caller put the CONTRACT there, because
it read `pos.position_id` off a VenuePosition that has no such field and fell
through a silent `or` chain to the bare symbol. Two of the nine exits in that
era were therefore thrown away without an error - both of them the SECOND
exit of a strike the book re-entered.

WHAT THIS DOES AND DOES NOT RECOVER. It cannot recover the two lost exits:
an option's premium history dies with the contract and those windows closed
weeks ago. All it does is give the seven surviving rows the same grain the
fixed caller now writes, so the corpus is not half keyed by contract and half
by position - the mixed-grain trap that put 500 contracts into 4 rows in the
option archive.

THE NEW KEY for a historical row is CONTRACT@minute, taken from the row's own
`exited_at`. That is exactly what the fixed caller's fallback produces for a
position with no decision_id, which is what every one of these rows was.

Read-only unless --apply. Run it with Hokage up: the watchlist has been empty
since 7 Dec, so no capture is writing to these rows, and the single
transaction below is serialised against the chain archiver by SQLite itself.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from hokage.memory.resolver import brain_root  # noqa: E402


def new_key(contract: str, exited_at: str) -> str:
    """CONTRACT@YYYYmmddTHHMM, from the row's own exit stamp."""
    stamp = str(exited_at)[:16].replace("-", "").replace(":", "")
    return f"{contract}@{stamp}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                    help="write the new keys; otherwise only report")
    args = ap.parse_args()

    db = brain_root() / "candles.db"
    conn = sqlite3.connect(db, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT position_id, contract, exited_at FROM exit_followups"
            " ORDER BY exited_at").fetchall()
        plan = []
        for r in rows:
            old = r["position_id"]
            if old != r["contract"]:
                continue                      # already per-exit; leave it
            plan.append((old, new_key(r["contract"], r["exited_at"])))

        print(f"{db}")
        print(f"  follow-up rows      : {len(rows)}")
        print(f"  still keyed by      : {len(plan)} contract(s)")
        for old, new in plan:
            n = conn.execute(
                "SELECT count(*) FROM exit_observations WHERE position_id = ?",
                (old,)).fetchone()[0]
            print(f"    {old:<24} -> {new:<40} ({n} mark(s))")
        if not plan:
            print("  nothing to do.")
            return 0
        if not args.apply:
            print("\n  read-only. Re-run with --apply to write.")
            return 0

        # One transaction: a half-migrated corpus would orphan observations.
        conn.execute("BEGIN IMMEDIATE")
        for old, new in plan:
            conn.execute("UPDATE exit_observations SET position_id = ?"
                         " WHERE position_id = ?", (new, old))
            conn.execute("UPDATE exit_followups SET position_id = ?"
                         " WHERE position_id = ?", (new, old))
        conn.commit()

        orphans = conn.execute(
            "SELECT count(*) FROM exit_observations o WHERE NOT EXISTS"
            " (SELECT 1 FROM exit_followups f"
            "  WHERE f.position_id = o.position_id)").fetchone()[0]
        print(f"\n  re-keyed {len(plan)} row(s). orphaned marks: {orphans}")
        return 0 if orphans == 0 else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
