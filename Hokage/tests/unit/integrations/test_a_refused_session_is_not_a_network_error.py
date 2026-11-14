"""A refused session is not a network error, and a cached flag is not a session.

2026-11-14. The access token expired at its usual hour, around 05:05 IST, and
the commander was never told. For the next hour the log carried, once a minute:

    WARNING  Hokage.MarketDataWatchdog: Kite API Network Error fetching
    NSE:NIFTY 50. Retrying in 2s... (Incorrect `api_key` or `access_token`.)
    ERROR    Hokage.MarketDataWatchdog: Kite API Network Error on
    NSE:NIFTY 50 after 3 attempts: Incorrect `api_key` or `access_token`.

CRITICALs in the whole day's log: ZERO. MCX opened three hours later.

TWO FAULTS, AND THEY COVER FOR EACH OTHER.

  1. `kite_market_data_provider.get_quote` caught bare `Exception` and called
     every failure a "Network Error" - the exact mirror of the defect fixed in
     `kite_connection` the day before, where a dropped line was called an
     expired token. It then retried a dead token three times with backoff,
     which no amount of waiting can fix.

  2. `connect()` is the only place that raises the login demand, and it runs
     only when the manager believes it is disconnected. It believed it was
     CONNECTED - a flag cached from the previous day's successful connect. So
     the demand was unreachable precisely when it was needed. That is the
     stale-flag failure of 2026-08-05 again, in a different seat.

THE ASYMMETRY HERE IS THE OPPOSITE WAY ROUND, DELIBERATELY. `connect()` asks
"do I tell him to log in?", where silence on a dead token is the expensive
error, so the unknown case is treated as auth. This path asks "do I tear down
a session that is currently working?", where a false positive takes a live
system off the air over an unrelated bug. So only a RECOGNISED auth failure
tears it down, and the unknown case is left to the ordinary retry.
"""
from __future__ import annotations

import ast
import logging
import pathlib
import socket
from unittest.mock import MagicMock

import pytest
from kiteconnect import exceptions as kite_exceptions

from integrations.brokers import kite_connection
from integrations.brokers.kite_connection import KiteConnectionManager
from integrations.brokers.kite_market_data_provider import KiteMarketDataProvider
from integrations.brokers.models import ConnectionState

SRC = pathlib.Path("src/integrations/brokers/kite_market_data_provider.py")
CONN_SRC = pathlib.Path("src/integrations/brokers/kite_connection.py")

ACTION = "ACTION REQUIRED"
EXPIRED = kite_exceptions.TokenException(
    "Incorrect `api_key` or `access_token`.")


def _dns_failure() -> Exception:
    """What a dropped hotspot actually produces."""
    import requests

    err = requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='api.kite.trade', port=443): Max retries "
        "exceeded (Caused by NameResolutionError(...))")
    err.__cause__ = socket.gaierror(11001, "getaddrinfo failed")
    return err


@pytest.fixture
def manager():
    """A manager in the state the bug needed: believing it is connected."""
    mgr = KiteConnectionManager.__new__(KiteConnectionManager)
    mgr._secrets_manager = MagicMock()
    mgr._kite = MagicMock()
    mgr._connection_state = ConnectionState.CONNECTED
    return mgr


@pytest.fixture
def provider(manager):
    """A provider wired to that manager, with everything but `quote` stubbed."""
    prov = KiteMarketDataProvider.__new__(KiteMarketDataProvider)
    prov._connection_manager = manager
    prov.resolve_instrument = lambda market: MagicMock()
    prov._kite_quote_symbol = lambda market: "NSE:NIFTY 50"
    return prov


# ================================================= the session being refused
def test_an_expired_token_is_not_logged_as_a_network_error(provider, caplog):
    provider._connection_manager._kite.quote.side_effect = EXPIRED
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(kite_exceptions.TokenException):
            provider.get_quote("NIFTY")

    said = "\n".join(r.getMessage() for r in caplog.records)
    assert "Network Error" not in said, (
        "a token Zerodha refused has nothing to do with the network")
    assert "REFUSED THE SESSION" in said


def test_an_expired_token_is_not_retried(provider):
    """Three attempts with backoff cannot refresh a token. They only delay
    the one poll that might have raised the alarm."""
    client = provider._connection_manager._kite
    client.quote.side_effect = EXPIRED
    with pytest.raises(kite_exceptions.TokenException):
        provider.get_quote("NIFTY")
    assert client.quote.call_count == 1


def test_an_expired_token_reaches_the_commander(provider, caplog):
    """THE WHOLE POINT. The demand must be raised from the path that was
    actually refused, because the path that owns the demand is never asked."""
    provider._connection_manager._kite.quote.side_effect = EXPIRED
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(kite_exceptions.TokenException):
            provider.get_quote("NIFTY")

    said = "\n".join(r.getMessage() for r in caplog.records)
    assert ACTION in said
    assert "TOKEN EXPIRED" in said
    assert any(r.levelno == logging.CRITICAL for r in caplog.records)


def test_the_cached_connected_flag_is_cleared(provider):
    """A flag from yesterday's successful connect is what made the demand
    unreachable. Clearing it is what lets the reconnect path run at all."""
    mgr = provider._connection_manager
    mgr._kite.quote.side_effect = EXPIRED
    with pytest.raises(kite_exceptions.TokenException):
        provider.get_quote("NIFTY")

    assert mgr._connection_state is ConnectionState.DISCONNECTED
    assert mgr._kite is None
    with pytest.raises(RuntimeError, match="Venue is not connected"):
        mgr.get_kite_client()


def test_a_permission_failure_is_treated_the_same(provider, caplog):
    provider._connection_manager._kite.quote.side_effect = (
        kite_exceptions.PermissionException("not permitted"))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(kite_exceptions.PermissionException):
            provider.get_quote("NIFTY")
    assert ACTION in "\n".join(r.getMessage() for r in caplog.records)


def test_an_auth_failure_buried_under_a_wrapper_is_found(provider, caplog):
    outer = RuntimeError("quote failed")
    outer.__cause__ = EXPIRED
    provider._connection_manager._kite.quote.side_effect = outer
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(RuntimeError):
            provider.get_quote("NIFTY")
    assert ACTION in "\n".join(r.getMessage() for r in caplog.records)


# ===================================================== the line being down
def test_a_dropped_line_is_still_retried_and_still_a_network_error(provider,
                                                                   caplog):
    """The fix must not swallow the case this retry loop was built for."""
    client = provider._connection_manager._kite
    client.quote.side_effect = _dns_failure()
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(Exception):
            provider.get_quote("NIFTY")

    said = "\n".join(r.getMessage() for r in caplog.records)
    assert client.quote.call_count == 3, "a dropped line is worth retrying"
    assert "Network Error" in said
    assert ACTION not in said, "no login fixes a dropped line"


def test_a_dropped_line_does_not_tear_down_the_session(provider):
    """A session that is merely unreachable is still the session. Marking it
    dead would force a pointless login every time the wifi blinked."""
    mgr = provider._connection_manager
    mgr._kite.quote.side_effect = _dns_failure()
    with pytest.raises(Exception):
        provider.get_quote("NIFTY")
    assert mgr._connection_state is ConnectionState.CONNECTED


def test_an_unrecognised_failure_does_not_tear_down_the_session(provider,
                                                                caplog):
    """THE ASYMMETRY, AND IT POINTS THE OTHER WAY HERE. In `connect()` an
    unknown failure is treated as auth, because silence on a dead token is a
    blind session. Here it must not be: taking a working session off the air
    over an unrelated bug is the expensive error."""
    mgr = provider._connection_manager
    mgr._kite.quote.side_effect = ValueError("something new")
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ValueError):
            provider.get_quote("NIFTY")

    assert mgr._connection_state is ConnectionState.CONNECTED
    assert ACTION not in "\n".join(r.getMessage() for r in caplog.records)


# ================================================== saying it once, and once
def test_the_demand_is_not_repeated_every_minute(manager, caplog):
    """`get_quote` runs on a once-a-minute poll. Sixty copies an hour is how
    a log stops being read, and the line that matters is always the first."""
    with caplog.at_level(logging.DEBUG, logger="Hokage.KiteConnection"):
        for _ in range(5):
            manager.note_session_refused(EXPIRED)
    assert len(caplog.records) == 1


def test_it_shares_the_rate_limiter_with_connect(manager, monkeypatch,
                                                 caplog):
    """Two limiters would let the same demand print twice a minute, once per
    path. Both say "auth", so both hold the same cooldown."""
    import integrations.brokers.kite_connection as mod

    client = MagicMock()
    client.profile.side_effect = EXPIRED
    monkeypatch.setattr(mod, "KiteConnect", MagicMock(return_value=client))
    manager._secrets_manager.get_secret.side_effect = lambda n: {
        "api_key": "key", "access_token": "token"}.get(n)

    with caplog.at_level(logging.DEBUG, logger="Hokage.KiteConnection"):
        manager.note_session_refused(EXPIRED)
        with pytest.raises(RuntimeError):
            manager.connect()
    assert len(caplog.records) == 1


# ======================================================= one copy of the text
def test_the_login_instruction_exists_exactly_once():
    """Two copies of a demand drift, and the second copy is the one that
    stops matching reality. Both callers read `_AUTH_DEMAND`."""
    src = CONN_SRC.read_text(encoding="utf-8")
    assert src.count("ACTION REQUIRED") == 1
    assert src.count("_AUTH_DEMAND") >= 3     # the definition and both callers
    assert ACTION in kite_connection._AUTH_DEMAND


def test_the_provider_asks_the_classifier_rather_than_the_message():
    """A string match on "Incorrect `api_key`" would miss PermissionException
    and break on any wording change at Zerodha's end. Pinned on the AST so
    the comment explaining the trap cannot satisfy the rail
    (tests/.../source rails must skip their own prose)."""
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "is_auth_failure" in names, (
        "get_quote must classify the exception, not grep its text")
    assert "note_session_refused" not in {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}, (
        "reached through the manager, not imported as a free function")


def test_both_classifiers_disagree_about_the_unknown_case():
    """The one line that is easiest to 'tidy' into a bug: these are not each
    other's negation, and a future reader will want to make them so."""
    unknown = ValueError("something new")
    assert kite_connection.is_transport_failure(unknown) is False
    assert kite_connection.is_auth_failure(unknown) is False
