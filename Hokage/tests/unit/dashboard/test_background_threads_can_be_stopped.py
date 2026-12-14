"""A thread nobody can stop is a thread that outlives its reason to exist.

`create_dashboard_api` starts an SSE health publisher, and the orchestrator
pipeline starts a command-queue worker. Neither had a reachable stop until
2026-12-11: `stop_worker` existed but only boot called it, and the publisher
ran `while True: time.sleep(5.0)` with no flag at all.

What that cost, measured rather than imagined. A full `pytest tests/` run
ended with sixteen publishers and seventy-six workers alive. Boot's shutdown
closed the SQLite pool underneath a publisher still reading the brain every
five seconds. And because `time.sleep` is one function shared by every thread
in the process, a test that patched it to carry state had that state taken by
whichever thread called first - which is what made
tests/unit/tools/test_the_watcher_cannot_go_quiet.py flaky on 2026-12-09,
with nothing wrong in the watcher it was testing.
"""
from __future__ import annotations

import ast
import pathlib
import threading

import pytest

from hokage.dashboard import api
from hokage.orchestrator.command_queue import CommandQueue, stop_all_workers

PUBLISHER = "HokageSseHealthPublisher"


def _publishers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == PUBLISHER and t.is_alive()]


def test_the_sse_health_publisher_stops_when_asked(tmp_path):
    before = len(_publishers())
    api.create_dashboard_api(brain_root=tmp_path)
    started = [t for t in _publishers()]
    assert len(started) == before + 1, (
        "building the dashboard should start exactly one publisher")

    assert api.stop_sse_health_publishers(timeout=5.0) >= 1
    for t in started:
        t.join(timeout=5.0)
    assert len(_publishers()) == before, (
        "a publisher outlived the stop it was asked for")


def test_stopping_is_safe_with_nothing_to_stop():
    """Called from a teardown that runs after every test, so it must be dull."""
    api.stop_sse_health_publishers(timeout=0.1)
    assert api.stop_sse_health_publishers(timeout=0.1) == 0


def test_a_command_queue_worker_can_be_stopped_without_going_through_boot():
    """The 76 orphans: reachable now, rather than only from `boot.shutdown`."""
    q = CommandQueue(orchestrator=None)
    q.start_worker()
    assert q.active_worker is not None and q.active_worker.is_alive()

    assert stop_all_workers() >= 1
    # It is parked in a one-second `queue.get`, so it leaves within that.
    q.active_worker.join(timeout=5.0)
    assert not q.active_worker.is_alive(), "the worker ignored the stop"
    assert q.is_running is False


def test_the_publisher_does_not_tick_on_the_process_wide_clock():
    """Asked of the AST, not of the text.

    The comments beside this loop name `time.sleep` in order to explain the
    trap they guard, so a text rail would fire on its own prose - the
    2026-11-09 lesson. The structure is what matters: the tick must be the
    publisher's own Event, which nothing outside it holds, and never the one
    `time.sleep` every thread in the process shares.
    """
    tree = ast.parse(pathlib.Path(api.__file__).read_text(encoding="utf-8"))
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)
               and n.name == "sse_health_publisher"), None)
    assert fn is not None, "the publisher has been renamed; this rail is blind"

    sleeps = [n.lineno for n in ast.walk(fn)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr == "sleep"
              and isinstance(n.func.value, ast.Name) and n.func.value.id == "time"]
    assert not sleeps, f"the publisher calls time.sleep at line(s) {sleeps}"

    waits = [n for n in ast.walk(fn)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "wait"]
    assert waits, "nothing waits on the stop flag; the loop would spin"


def test_the_doctor_cleans_up_after_its_route_audit_and_spares_the_live_one(
        tmp_path):
    """The hazard the handle exists for.

    `_audit_routing_and_endpoints` builds a whole dashboard app purely to read
    its route table, then throws it away - one leaked publisher per doctor
    run. But the module-wide stop would be the wrong cure: the doctor can run
    INSIDE the process serving the real dashboard, and would then silently
    take down the publisher that process depends on. So it stops its own, by
    the handle the app carries, and a bystander must survive.
    """
    from hokage.router.doctor import HokageDoctor

    live = api.create_dashboard_api(brain_root=tmp_path / "live")
    _live_stop, live_thread = live.extensions["hokage_sse_health"]
    assert live_thread.is_alive(), "the bystander never started"
    before = len(_publishers())

    HokageDoctor(brain_root=tmp_path / "doc")._audit_routing_and_endpoints()

    assert len(_publishers()) == before, (
        "the doctor left its own publisher running")
    assert live_thread.is_alive(), (
        "the doctor stopped a publisher it did not start")
