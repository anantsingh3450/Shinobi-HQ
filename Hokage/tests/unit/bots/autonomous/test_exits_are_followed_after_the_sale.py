"""Recording an exit and watching the contract afterwards.

Commander-approved 2026-11-12. Phases 1 and 2 of the post-exit roadmap: write
down what we sold, then keep quoting that exact contract while the window is
open. `post_exit_lab` judges; this is the plumbing that gives it something to
judge.

THREE WAYS THE PLUMBING COULD DO HARM, each tested:

  1. BREAKING AN EXIT. The recording sits in the exit path, immediately after
     the fill is booked. A measurement that can raise there is a measurement
     that can leave a position open - the 2026-07-15 shape, where a discarded
     exit response produced 207 phantoms.
  2. DOUBLE-COUNTING. The exit path can be reached twice for one position (a
     partial fill, then the remainder). A second row would count that exit
     twice in every aggregate.
  3. QUOTING THE WRONG CONTRACT. A post-exit quote needs
     EXCHANGE:TRADINGSYMBOL, and MCX options are not on NFO. Getting it wrong
     silently records nothing, which reads as "the exit was fine".
"""
from __future__ import annotations

import datetime as dt
import inspect
import textwrap
from types import SimpleNamespace

import pytest

from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot
from integrations.brokers.models import OrderSide, VenuePosition
from integrations.data.models import Exchange, Instrument


def _venue_position(symbol: str = "GOLDM26NOV138500PE", qty: float = 10.0,
                    avg: float = 2669.0) -> VenuePosition:
    """The REAL object the exit path hands the recorder.

    NOT a SimpleNamespace, and that is the whole point. The old fixtures
    handed in a namespace carrying `position_id`, so the key derivation took
    its first branch in every test while production - where VenuePosition is
    frozen with slots and has no such field - fell through to the bare
    contract on every exit for 26 days and threw 2 of 9 away. A stub that can
    grow a field the real class cannot have is a test that proves nothing.
    """
    return VenuePosition(
        instrument=Instrument(symbol=symbol, exchange=Exchange.MCX),
        side=OrderSide.BUY, quantity=qty, average_price=avg,
        current_price=avg, unrealized_pnl=0.0, venue_id="mcx_venue")


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A real exit_followup store, pointed at a throwaway brain."""
    monkeypatch.setenv("HOKAGE_BRAIN_ROOT", str(tmp_path))
    import importlib

    from hokage.memory import exit_followup as ef
    importlib.reload(ef)
    return ef


# ===================================================== Phase 1: recording
def test_an_exit_is_written_down_with_its_target_and_floor(store):
    """The whole point: the target it abandoned and the stop it avoided,
    taken from the LIVE tracking dict, which is the only record of what this
    position was aiming at."""
    bot = object.__new__(Bot)
    bot._active_positions_tracking = {
        "GOLDM26NOV138500PE": {"target_price": 3149.42, "stop_price": 2669.0,
                               "_traced_peak": 2808.0,
                               "strategy_id": "strat-sessionshift-mcx-v1"}}
    pos = _venue_position("GOLDM26NOV138500PE", 10.0, 2669.0)

    bot._remember_exit_for_followup(
        symbol="GOLDM26NOV138500PE", pos=pos, fill_price=2608.0,
        exit_reason="TRAIL_LOCK: breakeven floor held", live_pnl=-610.0,
        charges=87.13)

    rows = store.followups()
    assert len(rows) == 1
    row = rows[0]
    assert row["contract"] == "GOLDM26NOV138500PE"
    assert row["exit_price"] == pytest.approx(2608.0)
    assert row["target_price"] == pytest.approx(3149.42)
    assert row["stop_price"] == pytest.approx(2669.0)
    assert row["peak_price"] == pytest.approx(2808.0)
    assert row["gross_pnl"] == pytest.approx(-610.0)
    assert row["charges"] == pytest.approx(87.13)


def test_the_exchange_is_resolved_so_the_quote_key_works(store):
    """GUARD 3. MCX options are not on NFO. The archiver already maps every
    underlying to its segment, so that map is the single source."""
    bot = object.__new__(Bot)
    bot._active_positions_tracking = {}
    pos = _venue_position("GOLDM26NOV138500PE", 10.0, 100.0)
    bot._remember_exit_for_followup(
        symbol="GOLDM26NOV138500PE", pos=pos, fill_price=99.0,
        exit_reason="x", live_pnl=-1.0, charges=None)
    row = store.followups()[0]
    assert row["underlying"] == "GOLDM"
    assert row["exchange"] == "MCX", "an MCX quote key must not say NFO"


def test_the_same_exit_recorded_twice_stores_one_row(store):
    """GUARD 2. A partial fill then the remainder reaches this path twice.

    Keyed off the entry's own decision_id, so the answer does not depend on
    three calls landing inside one wall-clock minute.
    """
    bot = object.__new__(Bot)
    bot._active_positions_tracking = {
        "GOLDM26NOV1PE": {"decision_id": "dec-same-exit"}}
    pos = _venue_position("GOLDM26NOV1PE", 10.0, 100.0)
    for _ in range(3):
        bot._remember_exit_for_followup(
            symbol="GOLDM26NOV1PE", pos=pos, fill_price=99.0,
            exit_reason="x", live_pnl=-1.0, charges=None)
    assert len(store.followups()) == 1


@pytest.mark.parametrize("broken", ["tracking", "pos"])
def test_a_recording_fault_cannot_break_the_exit(store, broken):
    """GUARD 1. This runs inside the exit path, right after the fill is
    booked. A raise here is a position left open."""
    bot = object.__new__(Bot)
    if broken == "tracking":
        bot._active_positions_tracking = "not a dict"
        pos = _venue_position("GOLDM26NOV1PE", 1.0, 1.0)
    else:
        bot._active_positions_tracking = {}
        pos = None
    bot._remember_exit_for_followup(            # must not raise
        symbol="GOLDM26NOV1PE", pos=pos, fill_price=1.0,
        exit_reason="x", live_pnl=0.0, charges=None)


def test_the_recorder_is_called_from_the_exit_path_after_the_fill():
    """Recorded where the FILL price and the ladder's target are both in
    scope. Anywhere later would read a different number than the exit was
    judged against."""
    import pathlib

    root = next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    src = (root / "src" / "bots" / "autonomous"
           / "autonomous_bot.py").read_text(encoding="utf-8")
    assert "_remember_exit_for_followup(" in src
    before, after = src.split("_remember_exit_for_followup(\n", 1)
    # it must come after the fill price is established, not before
    assert "fill_price = float(getattr(resp" in before


# ================================================== Phase 2: the watching
def test_only_contracts_inside_their_window_are_watched(store):
    now = dt.datetime(2026, 11, 12, 18, 0, tzinfo=dt.timezone.utc)
    store.remember_exit(
        position_id="open-one", contract="A", underlying="GOLDM",
        exchange="MCX", strategy_id=None, quantity=1, entry_price=1,
        exit_price=1, exit_reason="x", target_price=None, stop_price=None,
        peak_price=None, gross_pnl=None, charges=None,
        exited_at=now, follow_minutes=120)
    store.remember_exit(
        position_id="expired-one", contract="B", underlying="GOLDM",
        exchange="MCX", strategy_id=None, quantity=1, entry_price=1,
        exit_price=1, exit_reason="x", target_price=None, stop_price=None,
        peak_price=None, gross_pnl=None, charges=None,
        exited_at=now - dt.timedelta(hours=5), follow_minutes=120)

    watching = store.watchlist(now + dt.timedelta(minutes=30))
    assert [w["position_id"] for w in watching] == ["open-one"]


def test_the_watch_quotes_everything_in_one_call(store):
    """A call per contract would multiply broker traffic for no resolution."""
    now = dt.datetime(2026, 11, 12, 18, 0, tzinfo=dt.timezone.utc)
    for pid, contract in (("p1", "GOLDM26NOV1PE"), ("p2", "NATURALGAS26NOV2CE")):
        store.remember_exit(
            position_id=pid, contract=contract, underlying="GOLDM",
            exchange="MCX", strategy_id=None, quantity=1, entry_price=1,
            exit_price=100.0, exit_reason="x", target_price=None,
            stop_price=None, peak_price=None, gross_pnl=None, charges=None,
            exited_at=now)

    calls = []

    class _Kite:
        def quote(self, keys):
            calls.append(list(keys))
            return {k: {"last_price": 110.0,
                        "depth": {"buy": [{"price": 109.0}],
                                  "sell": [{"price": 111.0}]}} for k in keys}

    bot = object.__new__(Bot)
    bot._observe_exited_contracts(_Kite(), now + dt.timedelta(minutes=15))

    assert len(calls) == 1, "one quote call for the whole watchlist"
    assert sorted(calls[0]) == ["MCX:GOLDM26NOV1PE", "MCX:NATURALGAS26NOV2CE"]
    marks = {r["position_id"]: r["observations"] for r in store.followups()}
    assert len(marks["p1"]) == 1
    assert marks["p1"][0]["last_price"] == pytest.approx(110.0)
    assert marks["p1"][0]["bid"] == pytest.approx(109.0)


def test_a_broken_quote_does_not_raise(store):
    class _Kite:
        def quote(self, keys):
            raise RuntimeError("broker timed out")

    now = dt.datetime(2026, 11, 12, 18, 0, tzinfo=dt.timezone.utc)
    store.remember_exit(
        position_id="p1", contract="X", underlying="GOLDM", exchange="MCX",
        strategy_id=None, quantity=1, entry_price=1, exit_price=1,
        exit_reason="x", target_price=None, stop_price=None, peak_price=None,
        gross_pnl=None, charges=None, exited_at=now)
    bot = object.__new__(Bot)
    bot._observe_exited_contracts(_Kite(), now)      # must not raise


def test_an_empty_watchlist_makes_no_broker_call(store):
    calls = []

    class _Kite:
        def quote(self, keys):
            calls.append(keys)
            return {}

    bot = object.__new__(Bot)
    bot._observe_exited_contracts(_Kite(), dt.datetime.now(dt.timezone.utc))
    assert calls == []


def test_the_capture_loop_calls_the_watch():
    src = textwrap.dedent(inspect.getsource(Bot._run_option_chain_capture))
    assert "_observe_exited_contracts(" in src


# ========================================= coverage is reported honestly
def test_coverage_separates_watched_from_unwatched(store):
    now = dt.datetime(2026, 11, 12, 18, 0, tzinfo=dt.timezone.utc)
    for pid in ("seen", "unseen"):
        store.remember_exit(
            position_id=pid, contract=pid, underlying="GOLDM",
            exchange="MCX", strategy_id=None, quantity=1, entry_price=1,
            exit_price=100.0, exit_reason="x", target_price=None,
            stop_price=None, peak_price=None, gross_pnl=None, charges=None,
            exited_at=now)
    store.observe("seen", 101.0, when=now)

    cover = store.coverage()
    assert cover["exits"] == 2
    assert cover["with_observations"] == 1
    assert cover["without_observations"] == 1


def test_a_mark_without_a_price_is_not_stored(store):
    """None is not a price. Storing it would read as a trade at zero."""
    now = dt.datetime(2026, 11, 12, 18, 0, tzinfo=dt.timezone.utc)
    store.remember_exit(
        position_id="p", contract="X", underlying="GOLDM", exchange="MCX",
        strategy_id=None, quantity=1, entry_price=1, exit_price=1,
        exit_reason="x", target_price=None, stop_price=None, peak_price=None,
        gross_pnl=None, charges=None, exited_at=now)
    assert store.observe("p", None, when=now) is False
    assert store.coverage()["marks"] == 0


def test_the_store_lives_beside_the_other_corpora_not_in_hokage_db(store):
    """hokage.db reached 1.5 GB on telemetry once already."""
    assert store.db_path().name == "candles.db"


# ====================== one contract is not one position (fixed 2026-12-09)
def test_two_exits_of_one_contract_are_two_rows(store):
    """THE REGRESSION TEST.

    `position_id` is the PRIMARY KEY and the write is INSERT OR IGNORE, so a
    contract-shaped key does not error on the second exit of a strike - it
    throws it away. Re-entering a strike is ordinary here, and it cost two of
    the nine exits recorded between 12 Nov and 9 Dec:

        NATURALGAS26NOV310CE  13 Nov 07:53  net -1,312.50
        GOLDM26DEC126000PE     4 Dec 13:13  net +4,030.00

    The second is the best exit of the whole live era and its aftermath is
    gone for good - option premium history dies with the contract.
    """
    bot = object.__new__(Bot)
    pos = _venue_position("GOLDM26DEC126000PE", 10.0, 3952.0)

    bot._active_positions_tracking = {
        "GOLDM26DEC126000PE": {"decision_id": "dec-first",
                               "target_price": 4220.17}}
    bot._remember_exit_for_followup(
        symbol="GOLDM26DEC126000PE", pos=pos, fill_price=3897.5,
        exit_reason="Underlying Thesis Stop", live_pnl=-545.0, charges=0.0)

    bot._active_positions_tracking = {
        "GOLDM26DEC126000PE": {"decision_id": "dec-second",
                               "target_price": 4300.0}}
    bot._remember_exit_for_followup(
        symbol="GOLDM26DEC126000PE", pos=pos, fill_price=4300.0,
        exit_reason="TARGET_HIT", live_pnl=4030.0, charges=0.0)

    rows = store.followups()
    assert len(rows) == 2, "the second exit of a re-entered strike was dropped"
    assert {r["position_id"] for r in rows} == {"dec-first", "dec-second"}
    assert {r["contract"] for r in rows} == {"GOLDM26DEC126000PE"}


def test_the_key_is_never_the_bare_contract(store):
    """What made the loss silent: a plausible-looking string in the column.

    Nothing raised, a row landed, and `post_exit_lab` reported a corpus that
    was missing every re-entry.
    """
    bot = object.__new__(Bot)
    bot._active_positions_tracking = {
        "GOLDM26DEC126000PE": {"decision_id": "dec-xyz"}}
    bot._remember_exit_for_followup(
        symbol="GOLDM26DEC126000PE", pos=_venue_position("GOLDM26DEC126000PE"),
        fill_price=1.0, exit_reason="x", live_pnl=0.0, charges=None)
    row = store.followups()[0]
    assert row["position_id"] != row["contract"]


def test_a_position_held_across_a_restart_is_still_keyed_per_exit(store,
                                                                 monkeypatch):
    """The tracking dict is in-memory only, so a position carried through a
    restart reaches this path with no decision_id at all. The fallback must
    still separate two exits of one contract - it carries the minute."""
    bot = object.__new__(Bot)
    bot._active_positions_tracking = {}
    pos = _venue_position("NATURALGAS26NOV310CE", 1250.0, 14.95)

    for minute in (52, 53):
        when = dt.datetime(2026, 11, 13, 7, minute, 0, tzinfo=dt.timezone.utc)
        monkeypatch.setattr(store, "now_utc", lambda w=when: w)
        bot._remember_exit_for_followup(
            symbol="NATURALGAS26NOV310CE", pos=pos, fill_price=14.9,
            exit_reason="x", live_pnl=-62.5, charges=None)

    rows = store.followups()
    assert len(rows) == 2
    assert {r["position_id"] for r in rows} == {
        "NATURALGAS26NOV310CE@20261113T0752",
        "NATURALGAS26NOV310CE@20261113T0753"}


def test_one_exit_reported_twice_in_a_minute_is_still_one_row(store,
                                                             monkeypatch):
    """GUARD 2 must survive the fallback: a partial fill and its remainder
    reach this path inside the same loop pass, not a minute apart."""
    when = dt.datetime(2026, 11, 13, 7, 52, 0, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(store, "now_utc", lambda: when)
    bot = object.__new__(Bot)
    bot._active_positions_tracking = {}
    for _ in range(3):
        bot._remember_exit_for_followup(
            symbol="NATURALGAS26NOV310CE",
            pos=_venue_position("NATURALGAS26NOV310CE"),
            fill_price=14.9, exit_reason="x", live_pnl=0.0, charges=None)
    assert len(store.followups()) == 1


def test_both_open_windows_on_one_contract_get_the_mark(store):
    """The other half of the same confusion.

    Re-enter a strike and exit again inside the two-hour window and both rows
    are being watched at once. The quote is keyed by contract, so a dict of
    one position per contract gave the mark to whichever row was written last
    and left the other with no aftermath - which `coverage` would then report
    as "we did not look", correctly but for the wrong reason.
    """
    now = dt.datetime(2026, 12, 4, 11, 40, tzinfo=dt.timezone.utc)
    for pid in ("dec-first", "dec-second"):
        store.remember_exit(
            position_id=pid, contract="GOLDM26DEC126000PE",
            underlying="GOLDM", exchange="MCX", strategy_id=None, quantity=10,
            entry_price=3952.0, exit_price=3897.5, exit_reason="x",
            target_price=None, stop_price=None, peak_price=None,
            gross_pnl=None, charges=None, exited_at=now)

    calls = []

    class _Kite:
        def quote(self, keys):
            calls.append(list(keys))
            return {k: {"last_price": 4245.0,
                        "depth": {"buy": [{"price": 4240.0}],
                                  "sell": [{"price": 4250.0}]}} for k in keys}

    bot = object.__new__(Bot)
    bot._observe_exited_contracts(_Kite(), now + dt.timedelta(minutes=15))

    assert calls == [["MCX:GOLDM26DEC126000PE"]], "still one quote, not two"
    marks = {r["position_id"]: r["observations"] for r in store.followups()}
    assert len(marks["dec-first"]) == 1, "the earlier window got no mark"
    assert len(marks["dec-second"]) == 1
    assert marks["dec-first"][0]["last_price"] == pytest.approx(4245.0)


def test_the_dead_attribute_read_does_not_come_back():
    """A source rail, because the defect was invisible at runtime.

    VenuePosition is frozen with slots and has no `position_id`, so that read
    could only ever return None - and the `or` chain turned that None into a
    contract key without a word in any log. Asked of the AST, not of the
    text, so the explanation above cannot satisfy its own rail.
    """
    import ast
    import pathlib

    root = next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    path = root / "src" / "bots" / "autonomous" / "autonomous_bot.py"
    fn = next(n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
              if isinstance(n, ast.FunctionDef)
              and n.name == "_remember_exit_for_followup")

    # BOTH SPELLINGS. The first draft of this rail only looked for an
    # ast.Attribute, so restoring the exact `getattr(pos, "position_id",
    # None)` that caused the loss passed all twenty tests. A rail that misses
    # the mutation it was written for is not a rail.
    dotted = {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
    getattrs = {n.args[1].value for n in ast.walk(fn)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "getattr" and len(n.args) >= 2
                and isinstance(n.args[1], ast.Constant)}
    assert "position_id" not in dotted | getattrs,         "position_id is always None on a VenuePosition - do not read it"

    reads = {n.args[0].value for n in ast.walk(fn)
             if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "get"
             and n.args and isinstance(n.args[0], ast.Constant)}
    assert "decision_id" in reads, "the key must come from the entry's identity"
    assert "position_id" not in reads, "tracking has never held that key"
