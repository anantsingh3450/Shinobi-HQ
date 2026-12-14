"""A watcher's silence must mean one thing only: the watcher is gone.

TWO MONITORS EXPIRED SILENT on 2026-12-07 watching a healthy Hokage. The
first filtered the log for failures and had no heartbeat, so "nothing wrong"
and "process dead" were the same output. The second used the capital-regime
line as a heartbeat; that line prints once at boot, so it was the same bug
with more words. And before either, my day-watch reported "no trade" for four
days because a relative path resolved to nothing and the error was swallowed
as "no change" - it missed a real +1,505 win.

Every one of those is the same defect: a quiet channel that looks healthy.
So the property under test here is not "does it report events" but:

    THERE IS NO STATE IN WHICH THIS SCRIPT STAYS QUIET AND KEEPS RUNNING.

It is quiet only between changes, and only for as long as the heartbeat
allows. It screams when it cannot read what it is watching, which is the
case that burned me, and it reports a dead process once rather than every
poll, so the stream stays readable.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import pathlib
import sqlite3
import sys
import time

import pytest

ROOT = next(p for p in pathlib.Path(__file__).resolve().parents
            if (p / "pyproject.toml").is_file())

_spec = importlib.util.spec_from_file_location(
    "session_watch", ROOT / "tools" / "ops" / "session_watch.py")
sw = importlib.util.module_from_spec(_spec)
sys.modules["session_watch"] = sw
_spec.loader.exec_module(sw)

THIN = ('["VolumeEngine: THIN_TAPE: Volume ratio 0.330x < required 0.500x '
        '(trend entry)."]')
WINDOW = ('["EntrySignal: SessionShift: SessionShift: outside the 17:00-18:30 '
          'IST US-overlap window (clock 10:45)."]')
PID = 4321


@pytest.fixture
def brain(tmp_path, monkeypatch):
    monkeypatch.setenv("HOKAGE_BRAIN_ROOT", str(tmp_path))
    conn = sqlite3.connect(tmp_path / "hokage.db")
    conn.execute("CREATE TABLE no_trade_decisions (asset TEXT, timestamp TEXT, "
                 "decision TEXT, confidence REAL, reasons TEXT)")
    # `position_id TEXT PRIMARY KEY`, as production declares it in
    # src/shared/persistence/sqlite_engine.py. Without the key INSERT OR
    # REPLACE has nothing to replace, so closing a position APPENDS a second
    # row carrying the same id and the same `opened_at` - and `open_ledger`
    # reduces the table to a dict keyed on position_id, so which of the two
    # the watcher ends up holding is decided by whichever row SQLite happens
    # to yield last out of an ORDER BY tie. That is unspecified, and this file
    # was reading it as though it were the close.
    conn.execute("CREATE TABLE positions (position_id TEXT PRIMARY KEY, "
                 "account_id TEXT, "
                 "market TEXT, direction TEXT, quantity REAL, entry_price REAL, "
                 "status TEXT, opened_at TEXT, closed_at TEXT, "
                 "realized_pnl REAL, failure_reason TEXT)")
    conn.commit()
    conn.close()
    return tmp_path


def _journal(brain, asset: str, reasons: str, minute: int) -> None:
    stamp = (dt.datetime.now(dt.timezone.utc)
             .replace(minute=0, second=0, microsecond=0)
             + dt.timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    conn = sqlite3.connect(brain / "hokage.db")
    conn.execute("INSERT INTO no_trade_decisions VALUES (?,?,?,?,?)",
                 (asset, stamp, "NO_TRADE", 0.0, reasons))
    conn.commit()
    conn.close()


def _position(brain, pid: str, market: str, *, closed: str | None = None,
              pnl: float | None = None, why: str | None = None) -> None:
    conn = sqlite3.connect(brain / "hokage.db")
    conn.execute("INSERT OR REPLACE INTO positions VALUES "
                 "(?,?,?,?,?,?,?,?,?,?,?)",
                 (pid, "acct", market, "LONG", 10.0, 3950.0,
                  "CLOSED" if closed else "OPEN",
                  "2026-12-07T04:00:00+00:00", closed, pnl, why))
    conn.commit()
    conn.close()


class _Clock:
    """The watcher's clock, and nobody else's.

    This was `monkeypatch.setattr(sw.time, "sleep", _sleep)` - a patch on the
    real `time` module, which is process-wide and shared by every thread -
    and the between-poll change was driven from it. So ANY other caller of
    `time.sleep` while a test was running spent the gap instead of the
    watcher.

    MEASURED 2026-12-09, by counting threads: a full `pytest tests/` run
    arrives at this file with SIXTEEN `HokageSseHealthPublisher` threads
    still alive, each sitting in `while True: time.sleep(5.0)` with no stop
    flag at all (src/hokage/dashboard/api.py), alongside seventy-six orphaned
    command-queue workers - those block in `queue.get` and are harmless here.
    Sixteen threads on a five-second cycle is about three `time.sleep` calls
    a second, so a window a few milliseconds wide is hit about once in a few
    hundred runs. It failed once; seven clean full runs afterwards could not
    reproduce it. One stray `time.sleep(0)` inside the window is enough -
    confirmed by hand.

    The close then landed BEFORE the first poll, and the watcher correctly
    said nothing: a close already on disk at startup is history, which is the
    property `test_the_book_already_on_disk_is_not_announced_as_news` pins.
    So this file failed on the money, and nothing in its output or its own
    source could say why.

    Handing `session_watch` a clock of its own removes the coupling rather
    than racing it: nothing else holds a reference, so nothing else can spend
    the gap. It also advances only when the watcher sleeps, so the heartbeat
    is decided by the watcher's polls and not by how long the rest of the
    suite took to get here.
    """

    def __init__(self, gaps) -> None:
        self._gaps = list(gaps)
        self.now = 0.0
        self.slept = 0

    def sleep(self, seconds: float) -> None:
        self.slept += 1
        self.now += seconds
        if self._gaps:
            self._gaps.pop(0)()

    def monotonic(self) -> float:
        return self.now

    @property
    def unspent(self) -> int:
        return len(self._gaps)


def _run(monkeypatch, capsys, *, passes: int, alive: bool = True,
         log: pathlib.Path | None = None, heartbeat: float = 999_999,
         between=()) -> str:
    """Run `passes` polls in ONE process and return everything it said.

    `between` is a list of callables applied one per gap between polls. It
    has to work this way: the watcher's whole job is to compare a poll
    against the one before it, and that state lives inside a single `main`.
    Calling `main` twice gives two processes that have each seen the world
    once, which is how the first draft of this file managed to assert
    change-detection while never exercising it.

    The gaps are driven by `_Clock`, which only `session_watch` can see, and
    every one of them is checked to have been spent - see that class for the
    flake that bought the check.
    """
    monkeypatch.setattr(sw, "alive",
                        alive if callable(alive) else (lambda pid: alive))
    clock = _Clock(between)
    monkeypatch.setattr(sw, "time", clock)
    argv = ["session_watch", "--pid", str(PID), "--passes", str(passes),
            "--poll", "0", "--heartbeat", str(heartbeat)]
    if log is not None:
        argv += ["--log", str(log)]
    monkeypatch.setattr(sys, "argv", argv)
    sw.main()
    assert clock.unspent == 0, (
        f"{clock.unspent} of {len(between)} between-poll changes never "
        f"happened - the watcher slept {clock.slept} time(s) - so the "
        f"assertions below are about a world that never moved")
    return capsys.readouterr().out


def _watchlist(brain) -> dict[str, str]:
    """What the watcher is holding, read through the watcher's own reader.

    For stating the precondition out loud. On 2026-12-08 a test in this repo
    went green while probing an empty window: every assertion it made about
    what was not said held, because nothing was being watched at all.
    """
    conn, why = sw.ro(brain / "hokage.db")
    assert conn is not None, why
    try:
        return sw.open_ledger(conn)
    finally:
        conn.close()


def _ledger_rows(brain) -> int:
    conn = sqlite3.connect(brain / "hokage.db")
    try:
        return conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    finally:
        conn.close()


# ============================================ the case that burned me before
def test_a_ledger_it_cannot_read_is_shouted_not_swallowed(tmp_path,
                                                          monkeypatch, capsys):
    """The exact shape of the four-day blind watch: a path to nothing."""
    monkeypatch.setenv("HOKAGE_BRAIN_ROOT", str(tmp_path / "nowhere"))
    out = _run(monkeypatch, capsys, passes=1)
    assert "cannot see the ledger" in out
    assert "hokage.db" in out


def test_the_unreadable_ledger_is_said_once_not_every_poll(tmp_path,
                                                           monkeypatch, capsys):
    monkeypatch.setenv("HOKAGE_BRAIN_ROOT", str(tmp_path / "nowhere"))
    out = _run(monkeypatch, capsys, passes=4)
    assert out.count("cannot see the ledger") == 1, (
        "a standing fault must not fill the stream")


# ====================================================== quiet means unchanged
def test_a_repeated_blocker_is_not_repeated(brain, monkeypatch, capsys):
    """THIN_TAPE every twelve minutes is not news."""
    _journal(brain, "NIFTY", THIN, 1)
    out = _run(monkeypatch, capsys, passes=3)
    assert out.count("THIN_TAPE") == 1


def test_the_same_gate_with_moving_numbers_is_not_a_change(brain, monkeypatch,
                                                           capsys):
    """THIN_TAPE at 0.330x then 0.255x is one fact, reported once.

    The reasons carry live measurements and a clock, so comparing whole
    sentences would make every twelve-minute scan a "change" - roughly
    fifteen lines an hour saying nothing, which is the volume the monitor
    shuts a watch off for. A flooded stream is as blind as a silent one.
    """
    _journal(brain, "NIFTY", THIN, 1)
    moved = THIN.replace("0.330x", "0.255x")
    assert moved != THIN
    out = _run(monkeypatch, capsys, passes=2,
               between=[lambda: _journal(brain, "NIFTY", moved, 2)])
    assert out.count("THIN_TAPE") == 1, "the same gate was reported twice"


def test_the_clock_moving_in_a_reason_is_not_a_change(brain, monkeypatch,
                                                      capsys):
    """GOLDM's reason prints the wall clock, so it differs on every scan."""
    _journal(brain, "GOLDM", WINDOW, 1)
    later = WINDOW.replace("clock 10:45", "clock 11:00")
    assert later != WINDOW
    out = _run(monkeypatch, capsys, passes=2,
               between=[lambda: _journal(brain, "GOLDM", later, 2)])
    assert out.count("US-overlap window") == 1


def test_the_known_blind_spot_of_the_identity_key_is_stated():
    """A change that is ONLY a number is invisible to this watch.

    Pinned deliberately rather than discovered later: if a required
    threshold moved from 0.500x to 0.400x and nothing else changed, the key
    is identical and no line is emitted. That is the price of not flooding,
    and it is cheap here because a threshold only moves when someone changes
    the code or restarts him - both of which this watch reports by other
    means. Written down so the next reader judges the trade rather than
    trusting it.
    """
    before = "VolumeEngine: THIN_TAPE: ratio 0.330x < required 0.500x"
    after = "VolumeEngine: THIN_TAPE: ratio 0.330x < required 0.400x"
    assert sw.blocker_key(before) == sw.blocker_key(after)

    # But the GATE changing is never invisible, which is the point.
    other = "EntrySignal: SessionShift: outside the 17:00-18:30 IST window"
    assert sw.blocker_key(before) != sw.blocker_key(other)


def test_a_changed_blocker_is_reported(brain, monkeypatch, capsys):
    """And this is the whole point of being quiet about the repeats."""
    _journal(brain, "NIFTY", THIN, 1)
    out = _run(monkeypatch, capsys, passes=2,
               between=[lambda: _journal(brain, "NIFTY", WINDOW, 2)])
    assert "THIN_TAPE" in out, "the first reading is the baseline"
    assert "US-overlap window" in out, "the change was not reported"
    assert out.count("blocked by") == 1, (
        "the change is a change, not a second first-sighting")


# ========================================================= the process itself
def test_a_dead_process_is_announced(brain, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, passes=1, alive=False)
    assert f"HOKAGE PID {PID} IS GONE" in out


def test_a_dead_process_is_announced_once(brain, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, passes=5, alive=False)
    assert out.count("IS GONE") == 1


def test_coming_back_is_announced_too(brain, monkeypatch, capsys):
    """A restart mid-watch is a thing he needs to see, not a silent recovery."""
    states = iter([False, True, True])
    out = _run(monkeypatch, capsys, passes=3,
               alive=lambda pid: next(states))
    assert "IS GONE" in out
    assert "answering again" in out


# ================================================================= the log
def test_a_new_error_line_is_emitted_and_an_info_line_is_not(
        brain, tmp_path, monkeypatch, capsys):
    log = tmp_path / "err.log"
    log.write_text("2026-12-07 10:00:00,001 [INFO] Hokage: all well\n",
                   encoding="utf-8")

    def append():
        with log.open("a", encoding="utf-8") as fh:
            fh.write("2026-12-07 10:01:00,002 [INFO] Hokage: still well\n")
            fh.write("2026-12-07 10:02:00,003 [ERROR] Hokage: Venue is not "
                     "connected.\n")

    out = _run(monkeypatch, capsys, passes=2, log=log, between=[append])
    assert "Venue is not connected" in out
    assert "still well" not in out, "an INFO line is not an event"
    assert "all well" not in out, "the backlog at startup is not news either"


def test_a_shorter_log_means_a_new_boot_and_is_said_so(
        brain, tmp_path, monkeypatch, capsys):
    """A restart writes a NEW log file. Seeking past its end would make the
    watcher blind to everything the new process says - which is exactly the
    state it would be left in after the restart it is meant to survive."""
    log = tmp_path / "err.log"
    log.write_text("x" * 5000, encoding="utf-8")

    def reboot():
        log.write_text(
            "2026-12-07 11:00:00,001 [CRITICAL] Hokage: fresh boot\n",
            encoding="utf-8")

    out = _run(monkeypatch, capsys, passes=2, log=log, between=[reboot])
    assert "log shrank" in out
    assert "fresh boot" in out, "the new process's lines must be read"


# ================================================================ the ledger
def test_a_position_opening_is_reported(brain, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, passes=2,
               between=[lambda: _position(brain, "p1", "GOLDM26DEC126000PE")])
    assert "LEDGER" in out and "GOLDM26DEC126000PE" in out and "OPEN" in out


def test_a_position_closing_is_reported_with_the_money(brain, monkeypatch,
                                                        capsys):
    _position(brain, "p1", "GOLDM26DEC126000PE")

    # The precondition, stated. Every assertion below can be satisfied by a
    # watch that was looking at nothing, so say first that it was not.
    opening = _watchlist(brain)
    assert "p1" in opening, (
        f"the watcher's own reader cannot see the position: {opening}")
    assert "-> OPEN" in opening["p1"], opening["p1"]

    out = _run(monkeypatch, capsys, passes=2, between=[
        lambda: _position(brain, "p1", "GOLDM26DEC126000PE",
                          closed="2026-12-07T07:13:41+00:00", pnl=4030.0)])

    # And the close replaced the open row rather than appending a second one
    # for the same id, which would leave the watcher a coin to flip.
    assert _ledger_rows(brain) == 1, (
        "closing appended a row instead of closing one")
    closing = _watchlist(brain)
    assert "CLOSED" in closing["p1"], closing["p1"]

    # Split, so a failure says which half of the job broke.
    assert "LEDGER" in out, f"the close was never reported at all: {out!r}"
    assert "CLOSED" in out, f"reported, but not as a close: {out!r}"
    assert "+4,030" in out, f"reported without the money: {out!r}"


def test_a_stranger_sleeping_cannot_steal_the_poll_gap(brain, monkeypatch,
                                                       capsys):
    """THE FLAKE OF 2026-12-09, PINNED.

    Somebody who is not the watcher calls `time.sleep` inside the watcher's
    own window, once per pass. Under the old harness that call spent the
    between-poll gap: the close landed before the first poll, the watcher
    rightly stayed quiet, and the money assertion failed with no sign of why.
    `alive` is the injection point only because the watcher calls it every
    pass - the stranger could be any library, or any daemon thread an earlier
    test left looping. See `_Clock`.
    """
    _position(brain, "p1", "GOLDM26DEC126000PE")

    def a_stranger_sleeps(pid):
        time.sleep(0)
        return True

    out = _run(monkeypatch, capsys, passes=2, alive=a_stranger_sleeps,
               between=[lambda: _position(brain, "p1", "GOLDM26DEC126000PE",
                                          closed="2026-12-07T07:13:41+00:00",
                                          pnl=4030.0)])
    assert "CLOSED" in out and "+4,030" in out, (
        f"a stranger's sleep took the close out of the gap: {out!r}")


def test_the_fixture_ledger_is_keyed_the_way_production_keys_it(brain):
    """`position_id` is the identity `open_ledger` reduces the table to.

    Production declares it PRIMARY KEY in
    src/shared/persistence/sqlite_engine.py. A fixture without the key lets
    one position exist twice - a state the real watcher can never be shown,
    and one it has no defined answer for.
    """
    conn = sqlite3.connect(brain / "hokage.db")
    try:
        keyed = [row[1] for row in conn.execute("PRAGMA table_info(positions)")
                 if row[5]]
    finally:
        conn.close()
    assert keyed == ["position_id"], f"the fixture ledger is keyed on {keyed}"


def test_a_phantom_is_never_reported_as_a_trade(brain, monkeypatch, capsys):
    """Two thirds of `positions` is ghost-sync churn.

    A live watch should still SHOW one appearing - that is the ghost
    flattening a real paper trade - but it must arrive with the word in
    front of it, because "LEDGER GOLDM LONG qty 10" read at a glance is a
    trade, and 292 of the 428 rows in that table are not.
    """
    out = _run(monkeypatch, capsys, passes=2, between=[
        lambda: _position(brain, "ghost", "GOLDM26DEC126000PE",
                          closed="2026-12-07T05:00:00+00:00", pnl=0.0,
                          why="PHANTOM: ghost sync flattened this")])
    assert "PHANTOM" in out
    line = [ln for ln in out.splitlines() if "GOLDM" in ln][0]
    assert line.index("PHANTOM") < line.index("GOLDM"), (
        "the tag has to come before the instrument to be read in time")


def test_a_real_trade_carries_no_phantom_tag(brain, monkeypatch, capsys):
    """The control: the label must distinguish, not decorate."""
    out = _run(monkeypatch, capsys, passes=2, between=[
        lambda: _position(brain, "real", "GOLDM26DEC126000PE",
                          closed="2026-12-07T05:00:00+00:00", pnl=4030.0,
                          why="TARGET_HIT: premium 4353.00 reached target")])
    assert "LEDGER" in out and "+4,030" in out
    assert "PHANTOM" not in out


def test_the_book_already_on_disk_is_not_announced_as_news(brain, monkeypatch,
                                                           capsys):
    """428 closed positions at startup are history, not events.

    Without this the watcher would open with a wall of old trades every
    time it is re-armed, and the real one would be lost in it.
    """
    for i in range(5):
        _position(brain, f"old{i}", f"NIFTY26D0{i}CE",
                  closed="2026-11-30T08:33:00+00:00", pnl=406.0)
    out = _run(monkeypatch, capsys, passes=2)
    assert "LEDGER" not in out


# ===================================================== silence has a deadline
def test_nothing_to_say_still_says_something_eventually(brain, monkeypatch,
                                                        capsys):
    """THE PROPERTY. With a zero-second heartbeat every poll must speak, so
    there is no configuration in which a living watcher is indefinitely
    quiet. This is what the two expired monitors could not do."""
    _journal(brain, "NIFTY", THIN, 1)
    out = _run(monkeypatch, capsys, passes=3, heartbeat=0)
    assert out.count("all quiet") >= 2
    assert f"PID {PID} up" in out


def test_the_quiet_line_names_what_it_checked(brain, monkeypatch, capsys):
    """"All quiet" with nothing behind it is the rubber stamp a heartbeat
    becomes when nobody states its evidence."""
    _journal(brain, "NIFTY", THIN, 1)
    _journal(brain, "GOLDM", WINDOW, 2)
    out = _run(monkeypatch, capsys, passes=2, heartbeat=0)
    quiet = [ln for ln in out.splitlines() if "all quiet" in ln][0]
    assert "GOLDM" in quiet and "NIFTY" in quiet


# ======================================================== it only ever reads
def test_it_opens_the_ledger_read_only(brain, monkeypatch, capsys):
    """Read-only by construction: the live bot owns these files."""
    conn, why = sw.ro(brain / "hokage.db")
    assert why == ""
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("CREATE TABLE nope (x INT)")
    conn.close()


def test_the_source_never_writes_to_the_brain():
    """Asked of the AST, not of the text.

    The first version of this searched the source for "INSERT", "DROP" and
    the rest, and failed on the sentence "PHANTOMS ARE LABELLED, NOT
    DROPPED" in the docstring that explains why phantoms are kept - a rail
    firing on the prose describing the trap it guards. So: only real string
    literals, with docstrings excluded, and real attribute calls.
    """
    import ast

    tree = ast.parse((ROOT / "tools" / "ops" / "session_watch.py")
                     .read_text(encoding="utf-8"))

    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef,
                             ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None) or []
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))

    sql = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docstrings):
            sql.append(node.value.upper())
    assert sql, "no string literals found; the walk is broken"

    for verb in ("INSERT", "UPDATE ", "DELETE", "DROP ", "CREATE ", "PRAGMA"):
        bad = [s for s in sql if verb in s]
        assert not bad, f"a watcher must not {verb.strip()}: {bad}"

    calls = {node.attr for node in ast.walk(tree)
             if isinstance(node, ast.Attribute)}
    for forbidden in ("commit", "executemany", "executescript"):
        assert forbidden not in calls, f"a watcher must not call {forbidden}"
