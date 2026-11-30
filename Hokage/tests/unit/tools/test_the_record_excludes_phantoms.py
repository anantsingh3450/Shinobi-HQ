"""Every reader of `positions` that claims to describe the RECORD must say so.

2026-07-15: the reduce-only exit runaway minted 292 rows in `positions`. They
were deliberately kept, never deleted, because an audit trail that edits itself
is worthless — each carries a `failure_reason` beginning "PHANTOM". 208 closed
at entry and contribute no PnL; the other **84 carry +26,770** which the tag
itself calls "churn between phantom positions, not trading".

So 292 of 425 rows — 68% — are a bug's bookkeeping, and any reader that counts
them is describing the bug.

TWO WRONG FILTERS, BOTH OF WHICH LOOK RIGHT.

  `realized_pnl <> 0`  catches 208 of the 292 and leaves exactly the 84 that
                       distort a gross total. This is the one that produced a
                       "book loss rate of 22%" on 2026-11-14 — which would be
                       a 78% win rate, and was absurd enough to catch itself.

  `opened_at != '2026-07-15'`  is correct today and only today. All 292 happen
                       to share one date, so a date filter works until the
                       second cascade, and then fails silently with no test
                       noticing. Two production readers still do this; they are
                       listed below with that stated as the reason, because
                       changing a working gate needs its own decision.

THE TAG IS THE FILTER:

    AND (failure_reason IS NULL OR failure_reason NOT LIKE 'PHANTOM%')

WHAT THIS RAIL IS FOR. On 2026-11-30 an audit of all 20 files that query
`positions` found exactly ONE genuinely contaminated reader (`theta_lab`, whose
median hold times were being dragged towards zero by 292 same-minute rows) and
one more that was saved only by a downstream join. The other eighteen were
already correct. The point of writing that audit down as a test is that it was
expensive to establish and costs nothing to keep.
"""
from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]

#: Files that read `positions` WITHOUT the tag filter, each with the reason it
#: does not need one. A new reader must either carry the filter or be argued
#: onto this list — which is the whole point: the argument has to be made.
ALLOWED: dict[str, str] = {
    # --- not a record: the persistence layer itself -----------------------
    "src/shared/persistence/sqlite_stores.py":
        "the writer and generic row access; callers decide what a record is",
    "src/shared/persistence/sqlite_engine.py":
        "the engine; same reason as sqlite_stores",

    # --- not a record: scoped so tightly that July cannot be in range -----
    "src/bots/strategy/strategy_engine.py":
        "today's entry counts only, to rebuild per-day caps after a restart",
    "src/bots/autonomous/hokage_tools.py":
        "status <> CLOSED, so it reads only OPEN positions; phantoms are closed",
    "tools/research/trail_arm_lab.py":
        "one symbol and one day at a time, from the mark archive's own keys",
    "tools/ops/trade_watch.py":
        "diffs the row set to spot NEW positions; history is not its subject",
    "tools/research/chest_cap_lab.py":
        "account_id = 'paper_mcx'; all 292 phantoms are on 'paper'",

    # --- clean by DATE, which is the fragile kind. Flagged, not fixed. ----
    "tools/research/real_capital_projection.py":
        "excludes CASCADE_DAY by date - correct until a second cascade",
    "tools/research/live_readiness.py":
        "excludes the cascade by date in Python, and prints that it did",
}

#: The spelling that counts as filtering on the tag.
TAG = re.compile(r"PHANTOM", re.IGNORECASE)
QUERIES = re.compile(r"\bfrom\s+positions\b", re.IGNORECASE)


def _readers() -> list[str]:
    """Every file under src/ or tools/ that queries the positions table."""
    found = []
    for base in ("src", "tools"):
        for path in (ROOT / base).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if QUERIES.search(text):
                found.append(path.relative_to(ROOT).as_posix())
    return sorted(found)


def test_there_are_readers_to_check():
    """An empty sweep would let every assertion below pass vacuously."""
    readers = _readers()
    assert len(readers) >= 15, f"only found {len(readers)}: the sweep is broken"


@pytest.mark.parametrize("rel", sorted(ALLOWED))
def test_the_allowlist_has_no_stale_entries(rel):
    """An exemption for a file that no longer reads `positions` is a licence
    nobody is using, and the next reader at that path inherits it silently."""
    assert rel in _readers(), f"{rel} no longer queries positions; drop it"


@pytest.mark.parametrize("rel", sorted(ALLOWED))
def test_every_exemption_states_a_reason(rel):
    assert len(ALLOWED[rel].strip()) > 20, f"{rel}: give a real reason"


def test_every_reader_either_filters_or_is_argued_for():
    """THE RAIL. A new reader of `positions` that means to describe the record
    must carry the tag filter; one that does not must be argued onto ALLOWED
    with its reason, where the next reader of this file can see and judge it."""
    offenders = []
    for rel in _readers():
        if rel in ALLOWED:
            continue
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        if not TAG.search(text):
            offenders.append(rel)
    assert not offenders, (
        "these read `positions` without excluding the 2026-07-15 phantoms, "
        "and are not on the allowlist with a reason: " + ", ".join(offenders))


def test_the_two_labs_fixed_on_2026_11_30_still_filter():
    """Pinned by name, because these are the two the audit actually caught and
    a revert would be invisible otherwise."""
    for rel in ("tools/research/theta_lab.py",
                "tools/research/transfer_lab.py"):
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        assert "NOT LIKE 'PHANTOM%'" in text, rel


def test_nobody_filters_on_realized_pnl_instead():
    """THE WRONG FILTER THAT LOOKS RIGHT. It keeps the 84 churn rows, which
    are precisely the ones that move a total."""
    bad = re.compile(r"realized_pnl\s*(<>|!=)\s*0", re.IGNORECASE)
    offenders = []
    for rel in _readers():
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            stripped = line.strip()
            # Skip prose: the comment explaining this trap necessarily
            # contains the trap (cf. source-rails-must-skip-their-own-prose).
            if stripped.startswith("#") or stripped.startswith('"'):
                continue
            if bad.search(line):
                offenders.append(f"{rel}: {stripped[:60]}")
    assert not offenders, (
        "`realized_pnl <> 0` is not a phantom filter - it keeps the 84 churn "
        "rows: " + "; ".join(offenders))
