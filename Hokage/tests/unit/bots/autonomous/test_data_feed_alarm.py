"""Hokage must say so when it goes blind.

On 2026-07-27 the Zerodha data token had been dead for seven days. Every scan
failed with `Incorrect api_key or access_token`, the entry path correctly failed
closed — and nothing told the commander. The only mid-session token alarm,
`_check_broker_session_health`, returns early unless execution_mode is LIVE, and
Hokage is paper-locked, so it was dead code in the only mode it ever runs.

Paper trading is real data with fake money: a dead feed is a dead system no
matter where the orders go.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from bots.autonomous.autonomous_bot import AutonomousTradingBot

_PROBE = AutonomousTradingBot._check_data_feed_session


def _stub(price_error: Exception | None = None, send_ok: bool = True) -> SimpleNamespace:
    price_source = MagicMock()
    if price_error is not None:
        price_source.get_price.side_effect = price_error
    else:
        price_source.get_price.return_value = 25000.0

    telegram = MagicMock()
    telegram.send_message.return_value = send_ok

    bot = SimpleNamespace(
        orchestrator=SimpleNamespace(price_source=price_source),
        telegram_bot=telegram,
        _AUTH_ERROR_TAGS=AutonomousTradingBot._AUTH_ERROR_TAGS,
        _NETWORK_ERROR_TAGS=AutonomousTradingBot._NETWORK_ERROR_TAGS,
        # Added 2026-09-02 with the network-rebuild path. A persistent "network"
        # failure now rebuilds the broker client after this many consecutive
        # misses, because on that date a stuck connection pool kept Hokage blind
        # for 47 minutes while the internet was fine.
        _NETWORK_REBUILD_AFTER=AutonomousTradingBot._NETWORK_REBUILD_AFTER,
        _consecutive_network_failures=0,
        _last_feed_alert_date=None,
        _feed_outage_announced=False,
        _now_ist=lambda: datetime(2026, 7, 27, 12, 0, 0),
        # Default to "recovery not possible" so the alerting tests below still
        # exercise the alarm; the recovery tests override it explicitly.
        _try_broker_reconnect=lambda: False,
    )
    # Bind the real classifier; tests that need the ambiguous path override it
    # so no test ever reaches out to Kite.
    bot._diagnose_feed_failure = lambda reason: AutonomousTradingBot._diagnose_feed_failure(bot, reason)
    # And the real recorder, not a no-op. Added 2026-10-13: the outcome of this
    # probe is now the only non-stale answer to "can Hokage see the market",
    # because a connection flag stays CONNECTED after the token dies - on that
    # date /broker/zerodha/status answered connected: true for thirteen minutes
    # while this alarm fired every sixty seconds. Stubbing it out here would
    # leave the thing those readers depend on untested.
    bot._record_feed_probe = lambda ok, reason: AutonomousTradingBot._record_feed_probe(bot, ok, reason)
    # And the real calendar check, added 2026-11-07 after this alarm demanded a
    # Zerodha login on a Saturday. Bound rather than stubbed for the same
    # reason as the two above: a stub here would let the alarm be silenced on a
    # trading day without a single test noticing. Every date in this file is a
    # normal session, so the alarm below must still fire.
    bot._last_feed_quiet_date = None
    bot._nothing_trades_today = lambda: AutonomousTradingBot._nothing_trades_today(bot)
    # The blind alarm's window logic, bound real for the same reason as the
    # three above (2026-12-09). Until that date the alarm was latched to the
    # IST date, so the 04:30 token death - which Kite performs every single
    # day - spent the day's only sentence while the commander was asleep;
    # measured at 71.3 hours of market-open blindness across 28 days. A stub
    # here would let that latch come back without a test noticing.
    #
    # `_blind_alert_phase` asks `orchestrator.session_manager`, which this
    # namespace does not have, so it takes its own "unknown is not shut"
    # branch and answers "open". That is deliberate: every alarm below is
    # therefore tested on the loudest path, and the quiet paths are asserted
    # explicitly in test_the_blind_alarm_speaks_again_at_the_open.py.
    bot._BLIND_ALARM_EXCHANGES = AutonomousTradingBot._BLIND_ALARM_EXCHANGES
    bot._BLIND_REASSERT_EVERY = AutonomousTradingBot._BLIND_REASSERT_EVERY
    bot._BLIND_REASSERTS_WHILE_OPEN = AutonomousTradingBot._BLIND_REASSERTS_WHILE_OPEN
    bot._BLIND_ALERTS_PER_DAY = AutonomousTradingBot._BLIND_ALERTS_PER_DAY
    bot._BLIND_PHASE_NOTE = AutonomousTradingBot._BLIND_PHASE_NOTE
    bot._last_feed_alert_phase = None
    bot._last_feed_alert_at = None
    bot._feed_alert_reasserts = 0
    bot._feed_alerts_today = 0
    bot._feed_alerts_today_date = None
    bot._blind_alert_phase = lambda now_utc=None: AutonomousTradingBot._blind_alert_phase(bot, now_utc)
    bot._blind_alarm_due = lambda today, phase, now_ist=None: AutonomousTradingBot._blind_alarm_due(bot, today, phase, now_ist)
    bot._note_blind_alarm_sent = lambda today, phase, now_ist=None: AutonomousTradingBot._note_blind_alarm_sent(bot, today, phase, now_ist)
    bot._clear_blind_alarm = lambda: AutonomousTradingBot._clear_blind_alarm(bot)
    return bot


def test_expired_token_alerts_the_commander():
    bot = _stub(price_error=Exception("Incorrect `api_key` or `access_token`."))
    _PROBE(bot)

    bot.telegram_bot.send_message.assert_called_once()
    body = bot.telegram_bot.send_message.call_args[0][0]
    assert "LOGIN NEEDED" in body
    assert "log in" in body.lower()
    assert bot._last_feed_alert_date == "2026-07-27"


def test_network_outage_is_reported_as_unreachable_not_as_a_login_problem():
    """Telling the commander to re-login when the WiFi is down wastes his time."""
    bot = _stub(price_error=Exception("getaddrinfo failed"))
    _PROBE(bot)

    body = bot.telegram_bot.send_message.call_args[0][0]
    assert "UNREACHABLE" in body
    assert "LOGIN NEEDED" not in body


def test_wrapped_auth_failure_is_still_reported_as_a_login_problem():
    """The live restart on 2026-07-27 surfaced a rejected token as the generic
    "Venue is not connected." — matching neither tag set. Classifying that as a
    network fault would have sent the commander to check his WiFi while the real
    fix was a two-minute login."""
    bot = _stub(price_error=Exception("Venue is not connected."))
    bot._diagnose_feed_failure = lambda reason: "auth"
    _PROBE(bot)

    assert "LOGIN NEEDED" in bot.telegram_bot.send_message.call_args[0][0]


def test_feed_failure_with_valid_credentials_does_not_blame_the_token():
    """Only reached once recovery has been tried and failed."""
    bot = _stub(price_error=Exception("Venue is not connected."))
    bot._diagnose_feed_failure = lambda reason: "unknown"
    bot._try_broker_reconnect = lambda: False
    _PROBE(bot)

    body = bot.telegram_bot.send_message.call_args[0][0]
    assert "LOGIN NEEDED" not in body
    assert "not a token problem" in body


def test_a_mid_session_login_heals_the_feed_silently():
    """Live credentials + dead feed is the stale-client signature a mid-session
    login produces. Reconnect and carry on — a feed that heals itself needs no
    alarm, and must not burn the day's alert."""
    bot = _stub(price_error=Exception("Venue is not connected."))
    bot._diagnose_feed_failure = lambda reason: "unknown"
    bot._try_broker_reconnect = lambda: True
    _PROBE(bot)

    bot.telegram_bot.send_message.assert_not_called()
    assert bot._last_feed_alert_date is None


def test_recovery_is_announced_only_if_the_outage_was():
    """Telling the commander it is fixed is noise if he was never told it broke."""
    bot = _stub(price_error=Exception("Venue is not connected."))
    bot._diagnose_feed_failure = lambda reason: "unknown"
    bot._try_broker_reconnect = lambda: True
    bot._feed_outage_announced = True
    _PROBE(bot)

    body = bot.telegram_bot.send_message.call_args[0][0]
    assert "CAN SEE AGAIN" in body
    assert bot._feed_outage_announced is False


def test_classifier_reads_plain_message_without_calling_kite():
    """Tag-matched failures must never trigger the network round trip."""
    bot = _stub()
    assert AutonomousTradingBot._diagnose_feed_failure(bot, "Incorrect `api_key`.") == "auth"
    assert AutonomousTradingBot._diagnose_feed_failure(bot, "Max retries exceeded") == "network"


def test_alert_fires_once_per_window_not_once_per_minute():
    """The probe runs every 60s loop iteration; it must not spam.

    Renamed from "once per day" on 2026-12-09, because once per day is no
    longer the rule and a test name is a claim. The alarm may now speak again
    when the window the commander can act in changes, and hourly while a
    market is open - see test_the_blind_alarm_speaks_again_at_the_open.py.
    Five probes at ONE instant, in ONE window, must still be one message.
    """
    bot = _stub(price_error=Exception("Incorrect `api_key` or `access_token`."))
    for _ in range(5):
        _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 1


def test_failed_send_is_retried_rather_than_silently_swallowed():
    """Same mark-before-send trap that swallowed the login prompt."""
    bot = _stub(price_error=Exception("Incorrect `api_key` or `access_token`."), send_ok=False)
    _PROBE(bot)
    assert bot._last_feed_alert_date is None

    bot.telegram_bot.send_message.return_value = True
    _PROBE(bot)
    assert bot._last_feed_alert_date == "2026-07-27"
    assert bot.telegram_bot.send_message.call_count == 2


def test_healthy_feed_is_silent_and_rearms_the_alarm():
    bot = _stub()
    bot._last_feed_alert_date = "2026-07-27"
    _PROBE(bot)

    bot.telegram_bot.send_message.assert_not_called()
    # Latch cleared, so an outage later the same day still gets announced.
    assert bot._last_feed_alert_date is None


def test_a_broker_outage_is_never_reported_as_a_login_problem():
    """2026-08-05 17:51: Kite returned 502 Bad Gateway. No tag matched, the
    fallback blamed auth, and the commander was told to log in while his
    session was perfectly valid. Sending him to a login page during Zerodha's
    own outage is the exact misdirection this classifier exists to prevent."""
    bot = _stub()
    err = ("Unknown Content-Type (text/html) with response: "
           "(b'<html><head><title>502 Bad Gateway</title></head></html>')")
    assert AutonomousTradingBot._diagnose_feed_failure(bot, err) == "network"


def test_gateway_errors_all_read_as_network_not_auth():
    """5xx and HTML error pages are the broker's side, never the token's."""
    bot = _stub()
    for err in ("503 Service Unavailable", "504 Gateway Time-out",
                "Unknown Content-Type (text/html)"):
        assert AutonomousTradingBot._diagnose_feed_failure(bot, err) == "network", err


# ----------------------------------------------------------------------------
# What the probe leaves behind
#
# /broker/zerodha/status and Start-Hokage.ps1 both decide from this. The flag
# they used to read said CONNECTED from 06:22:44 on 2026-10-13 and never
# changed when the token was invalidated around 06:33 - so a launcher would
# have skipped the restart it needed and the dashboard showed a blind Hokage
# as healthy.
# ----------------------------------------------------------------------------
def test_a_failed_probe_is_recorded_with_its_reason():
    bot = _stub(price_error=Exception("Incorrect `api_key` or `access_token`."))
    _PROBE(bot)

    assert bot._feed_probe_ok is False
    assert "access_token" in bot._feed_probe_reason
    assert bot._feed_probe_at is not None


def test_a_successful_probe_is_recorded_as_ok():
    bot = _stub()
    _PROBE(bot)

    assert bot._feed_probe_ok is True
    assert bot._feed_probe_reason == ""


def test_the_recorded_time_is_timezone_aware():
    """A naive timestamp subtracted from an aware now() raises, and the reader
    turns that into "unknown" - which would silently disable the freshness
    check that makes this record worth anything."""
    bot = _stub()
    _PROBE(bot)
    assert bot._feed_probe_at.tzinfo is not None
