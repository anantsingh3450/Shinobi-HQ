"""An alarm that demands the wrong remedy is worse than one that admits it does
not know.

2026-11-14. The liveness probe got a pre-open window that morning so that a
token found dead at 07:30 reaches the commander ninety minutes before MCX
opens, instead of at 09:30 with the market already running. Within the hour its
very first real run printed a verdict the new branch had not considered:

    2026-11-14 11:45:04  dashboard=up  session=UNREACHABLE  strikes=0  -> BAD

UNREACHABLE is the line being down, not the session being refused - and the new
message would have said "LOG IN BEFORE THE OPEN" about a token that was fine.
That is precisely the defect fixed in `kite_connection` on 2026-11-13, where a
dropped hotspot shouted "TOKEN EXPIRED, log in again" for forty minutes; it had
simply moved up a layer, into the alarm that was built to catch it.

AND THE VERDICT ITSELF WAS DECIDED BY A SUBSTRING MATCH. `check_broker_session`
grepped the lowercased exception text for "token", "auth", "session",
"api_key", "forbidden", "403" - the same string-matching this project has now
replaced twice - with UNREACHABLE as the fallback. The fallback is the worse
half: that script exists to answer "does he still need to log in?", and an auth
failure the list did not recognise came out as "the line is down". Silence on a
dead token is a blind session; a needless login is thirty seconds. So the
unknown case must lean EXPIRED, which is what `is_transport_failure` already
decides, asymmetrically and on purpose.

Three faults, three remedies, and they must not be swapped:

    EXPIRED        the daily token death         -> log in
    NO_CREDENTIALS nothing configured            -> log in
    UNREACHABLE    the line to Zerodha is down   -> no login helps
"""
from __future__ import annotations

import ast
import importlib.util
import socket
import sys
from datetime import datetime
from pathlib import Path

import pytest
import requests
from kiteconnect import exceptions as kite_exceptions

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

_spec = importlib.util.spec_from_file_location(
    "liveness_probe", ROOT / "tools" / "ops" / "liveness_probe.py"
)
lp = importlib.util.module_from_spec(_spec)
sys.modules["liveness_probe"] = lp
_spec.loader.exec_module(lp)

CHECK_SRC = ROOT / "tools" / "check_broker_session.py"

#: Thursday 2026-08-27 at 07:30 - inside the pre-open window.
PRE_OPEN_HOUR = datetime(2026, 8, 27, 7, 30)

LOGIN = "LOG IN BEFORE THE OPEN"
CONNECTION = "CHECK THE CONNECTION BEFORE THE OPEN"


def _dns_failure() -> Exception:
    """What a dropped hotspot actually produces."""
    err = requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='api.kite.trade', port=443): Max retries "
        "exceeded (Caused by NameResolutionError(...))")
    err.__cause__ = socket.gaierror(11001, "getaddrinfo failed")
    return err


# ====================================================== the pre-open message
@pytest.mark.parametrize("session", ["EXPIRED", "NO_CREDENTIALS"])
def test_a_refused_session_asks_for_a_login(session):
    msg = lp.pre_open_message(PRE_OPEN_HOUR, session)
    assert LOGIN in msg
    assert CONNECTION not in msg


def test_a_dropped_line_does_not_ask_for_a_login():
    """THE DEFECT THIS FILE IS NAMED FOR. No login fixes a dead hotspot, and
    being told to log in is how he wastes the ninety minutes the pre-open
    window was built to give him."""
    msg = lp.pre_open_message(PRE_OPEN_HOUR, "UNREACHABLE")
    assert LOGIN not in msg
    assert CONNECTION in msg
    assert "the session itself may be fine" in msg


def test_a_dropped_line_still_says_something():
    """Quiet is not the fix either. He may be able to reconnect before 09:00,
    and that is the whole value of asking early."""
    msg = lp.pre_open_message(PRE_OPEN_HOUR, "UNREACHABLE")
    assert msg.strip()
    assert "09:00" in msg


def test_a_check_that_could_not_run_says_so_plainly():
    msg = lp.pre_open_message(PRE_OPEN_HOUR, "UNKNOWN")
    assert LOGIN not in msg, "an unknown verdict is not a known token death"
    assert "could not run (UNKNOWN)" in msg


def test_every_verdict_names_what_is_at_stake():
    for session in ("EXPIRED", "NO_CREDENTIALS", "UNREACHABLE", "UNKNOWN"):
        msg = lp.pre_open_message(PRE_OPEN_HOUR, session)
        assert "09:00" in msg and "09:15" in msg, session
        assert "cannot see" in msg, session


def test_the_remedy_reaches_the_alarm_through_assess():
    """The branch, not just the builder: a correct message that assess never
    returns is a test passing over a live bug."""
    state = lp.State()
    for _ in range(lp.STRIKES):
        msg, state = lp.assess(PRE_OPEN_HOUR, True, "UNREACHABLE", state)
    assert CONNECTION in msg and LOGIN not in msg

    state = lp.State()
    for _ in range(lp.STRIKES):
        msg, state = lp.assess(PRE_OPEN_HOUR, True, "EXPIRED", state)
    assert LOGIN in msg


def test_no_message_ever_prints_a_credential():
    for session in ("EXPIRED", "NO_CREDENTIALS", "UNREACHABLE", "UNKNOWN",
                    "LIVE Anant Singh"):
        msg = lp.pre_open_message(PRE_OPEN_HOUR, session).lower()
        for leak in ("access_token", "api_secret", "request_token", "api_key="):
            assert leak not in msg, (session, leak)


# ================================================== the verdict that feeds it
def _verdict(exc: BaseException) -> str:
    """What check_broker_session would print for this failure.

    The script's classification is three lines inside a bare `except`, so it
    is reproduced here through the SAME function it now calls rather than by
    re-importing a module that would try to reach Zerodha on import.
    """
    from integrations.brokers.kite_connection import is_transport_failure

    return "UNREACHABLE" if is_transport_failure(exc) else "EXPIRED"


def test_a_dropped_line_reads_as_unreachable():
    assert _verdict(_dns_failure()) == "UNREACHABLE"


def test_an_expired_token_reads_as_expired():
    assert _verdict(kite_exceptions.TokenException(
        "Incorrect `api_key` or `access_token`.")) == "EXPIRED"


def test_an_unrecognised_failure_leans_towards_asking_him_to_log_in():
    """THE ASYMMETRY, AND THE HALF THAT WAS BACKWARDS. The old fallback was
    UNREACHABLE, so anything the substring list missed told the one caller
    that asks "does he need to log in?" that the line was down."""
    assert _verdict(ValueError("something new from Zerodha")) == "EXPIRED"


def test_a_reworded_auth_error_no_longer_depends_on_the_wording():
    """`PermissionException` carries no "token" and no "auth" in its text, so
    the substring list would have called it UNREACHABLE."""
    assert _verdict(kite_exceptions.PermissionException(
        "You do not have access to this resource")) == "EXPIRED"


# ============================================================= source rails
def _check_code() -> str:
    """The script with its comments and docstring stripped.

    A text rail fires on the prose explaining the trap it guards - four false
    hits on 2026-11-09 - and the comment added above that `except` necessarily
    quotes every substring the old version matched.
    """
    tree = ast.parse(CHECK_SRC.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            node.value.value = ""
    return ast.unparse(tree)


def test_the_session_check_no_longer_greps_the_message():
    code = _check_code()
    assert "is_transport_failure" in code
    for grepped in ('"token"', "'token'", '"forbidden"', "'forbidden'",
                    '"403"', "'403'", "str(exc).lower()"):
        assert grepped not in code, f"{grepped} is still being matched"


def test_the_session_check_still_answers_in_the_four_known_words():
    """Its callers branch on these exact strings: Start-Hokage.ps1, the
    liveness probe, and the probe's message builder."""
    code = _check_code()
    for verdict in ("NO_CREDENTIALS", "LIVE", "EXPIRED", "UNREACHABLE"):
        assert verdict in code, verdict


def test_the_probe_handles_every_verdict_the_check_can_print():
    """The gap that produced this file: UNREACHABLE was printable from day one
    and the pre-open branch had never been shown one."""
    code = _check_code()
    printed = {c.value for n in ast.walk(ast.parse(code))
               if isinstance(n, ast.Call)
               and getattr(n.func, "id", "") == "print"
               for c in ast.walk(n) if isinstance(c, ast.Constant)
               and isinstance(c.value, str)}
    verdicts = {p.split()[0] for p in printed if p.strip()}
    assert verdicts, "found no verdicts to check"
    for verdict in verdicts:
        if verdict == "LIVE":
            continue
        msg = lp.pre_open_message(PRE_OPEN_HOUR, verdict)
        assert msg.strip(), verdict
        assert (LOGIN in msg) == (verdict in lp._LOGIN_FIXES), verdict
