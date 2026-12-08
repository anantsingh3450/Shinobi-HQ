"""The one sentence Hokage was allowed to say, he said while the commander slept.

THE DEFECT. Kite invalidates the overnight access token at 04:30 IST every
single day - 04:30 IST is 23:00 UTC, and the logs on disk show 2026-12-01,
12-02, 12-04, 12-05, 12-08 and 12-09 all refused at 04:30:xx. The blind alarm
fired correctly at 04:30, set `_last_feed_alert_date` to that date, and by
that act muted itself for the rest of the day: nothing at 09:00 when MCX
opens, nothing at 09:15 when the indices do, nothing at 10:00 with scans
already lost. On 2026-12-08 the commander logged in at 10:21.

THE MEASUREMENT that justifies this change, taken from the self-heal's own
retry streak across every log on disk - that loop re-reads the env file once a
minute and runs only while the session is being refused, so its minutes are a
lower bound on blindness:

    41 days carried an auth outage; 28 of them lost market-open time
    4,280 minutes - 71.3 hours - blind WHILE A MARKET WAS OPEN
    worst single day 2026-12-02: 890 minutes, the entire session
    2026-12-08: 81 minutes

`tools/ops/line_drop_cost.py` could not have found it: by design it counts
transport drops and excludes auth, so the largest measured source of lost
market time in the record sat outside the only tool that measures lost market
time.

WHAT IS PINNED HERE. That the window comes from the session manager rather
than a fresh copy of an opening bell; that an overnight alert cannot mute the
open; that a repeat inside one window is still silent; that the re-assert is
hourly and BOUNDED, because an alarm he has ignored four times is noise by the
fifth; and that a quote coming back re-arms every part of the latch, not just
the date.
"""
from __future__ import annotations

import ast
import datetime as dt
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot
from integrations.data.models import Exchange

_PROBE = Bot._check_data_feed_session
AUTH = Exception("Incorrect `api_key` or `access_token`.")

#: A normal Tuesday, so the calendar never silences the alarm for us.
DAY = dt.date(2026, 12, 8)


class _Clock:
    """A clock the test moves, so "an hour later" is a fact not a sleep."""

    def __init__(self, at: dt.time) -> None:
        self.now = dt.datetime.combine(DAY, at)

    def advance(self, minutes: int) -> None:
        self.now += dt.timedelta(minutes=minutes)


def _stub(at: dt.time, statuses: dict | None = None,
          raises: bool = False) -> SimpleNamespace:
    """A bot whose only live organ is this alarm, with a real session manager
    stand-in. `statuses` maps Exchange to what the manager answers; anything
    unnamed is CLOSED."""
    price_source = MagicMock()
    price_source.get_price.side_effect = AUTH

    telegram = MagicMock()
    telegram.send_message.return_value = True
    telegram.escape_markdown = lambda text: text

    clock = _Clock(at)
    statuses = statuses or {}

    session_manager = MagicMock()
    if raises:
        session_manager.get_exchange_status.side_effect = RuntimeError(
            "session manager is not available")
    else:
        session_manager.get_exchange_status.side_effect = (
            lambda exchange, when: statuses.get(exchange, "CLOSED"))

    bot = SimpleNamespace(
        orchestrator=SimpleNamespace(price_source=price_source,
                                     session_manager=session_manager,
                                     publish_heartbeat=lambda *a, **k: None),
        telegram_bot=telegram,
        clock=clock,
        _AUTH_ERROR_TAGS=Bot._AUTH_ERROR_TAGS,
        _NETWORK_ERROR_TAGS=Bot._NETWORK_ERROR_TAGS,
        _NETWORK_REBUILD_AFTER=Bot._NETWORK_REBUILD_AFTER,
        _BLIND_ALARM_EXCHANGES=Bot._BLIND_ALARM_EXCHANGES,
        _BLIND_REASSERT_EVERY=Bot._BLIND_REASSERT_EVERY,
        _BLIND_REASSERTS_WHILE_OPEN=Bot._BLIND_REASSERTS_WHILE_OPEN,
        _BLIND_PHASE_NOTE=Bot._BLIND_PHASE_NOTE,
        _consecutive_network_failures=0,
        _last_feed_alert_date=None,
        _last_feed_alert_phase=None,
        _last_feed_alert_at=None,
        _feed_alert_reasserts=0,
        _feed_alerts_today=0,
        _feed_alerts_today_date=None,
        _BLIND_ALERTS_PER_DAY=Bot._BLIND_ALERTS_PER_DAY,
        _last_feed_quiet_date=None,
        _feed_outage_announced=False,
        _try_broker_reconnect=lambda: False,
        _now_ist=lambda: clock.now,
    )
    bot._diagnose_feed_failure = lambda reason: Bot._diagnose_feed_failure(bot, reason)
    bot._record_feed_probe = lambda ok, reason: Bot._record_feed_probe(bot, ok, reason)
    bot._nothing_trades_today = lambda: Bot._nothing_trades_today(bot)
    bot._blind_alert_phase = lambda now_utc=None: Bot._blind_alert_phase(bot, now_utc)
    bot._blind_alarm_due = lambda today, phase, now_ist=None: Bot._blind_alarm_due(
        bot, today, phase, now_ist)
    bot._note_blind_alarm_sent = lambda today, phase, now_ist=None: Bot._note_blind_alarm_sent(
        bot, today, phase, now_ist)
    bot._clear_blind_alarm = lambda: Bot._clear_blind_alarm(bot)
    return bot


def _bodies(bot) -> list[str]:
    return [call[0][0] for call in bot.telegram_bot.send_message.call_args_list]


# =============================================== the date in this file is real
def test_the_day_in_this_file_is_a_trading_day():
    """An alarm test on a holiday proves nothing - the calendar would silence
    it and every assertion below would pass for the wrong reason."""
    from hokage.memory import trading_calendar as tc

    assert tc.anything_trades(DAY) is True
    assert tc.nothing_trades(DAY) is False


# ============================================= the window is asked, not copied
def test_the_window_comes_from_the_session_manager():
    bot = _stub(dt.time(10, 0), {Exchange.NSE: "OPEN"})
    assert bot._blind_alert_phase() == "open"

    bot = _stub(dt.time(9, 5), {Exchange.NSE: "PRE_OPEN"})
    assert bot._blind_alert_phase() == "pre_open"

    bot = _stub(dt.time(4, 30))
    assert bot._blind_alert_phase() == "shut"


def test_an_mcx_evening_is_open_even_with_the_indices_shut():
    """The leagues keep different hours, and MCX runs to 23:40 in winter. A
    phase that only asked NSE would call a live MCX evening "shut"."""
    bot = _stub(dt.time(22, 0), {Exchange.NSE: "CLOSED",
                                 Exchange.BSE: "CLOSED",
                                 Exchange.MCX: "OPEN"})
    assert bot._blind_alert_phase() == "open"


def test_open_outranks_pre_open():
    """At 09:05 MCX is trading while the indices are in pre-open. Something is
    being lost, so the louder answer has to win."""
    bot = _stub(dt.time(9, 5), {Exchange.NSE: "PRE_OPEN", Exchange.MCX: "OPEN"})
    assert bot._blind_alert_phase() == "open"


def test_a_session_manager_that_cannot_answer_says_open():
    """UNKNOWN IS NOT SHUT. This value only decides whether an alarm may
    speak, and the expensive mistake is silence - the same rule the calendar
    check follows."""
    bot = _stub(dt.time(4, 30), raises=True)
    assert bot._blind_alert_phase() == "open"


# ================================================= THE DEFECT, by its own hour
def test_the_0430_alert_does_not_mute_the_open():
    """2026-12-08, exactly. The token dies at 04:30 while he is asleep and the
    alarm speaks; by 09:15 the market is open, Hokage still cannot see, and
    under the old date latch he would never be told again."""
    bot = _stub(dt.time(4, 30))
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 1
    assert bot._last_feed_alert_phase == "shut"

    # Through the night: still shut, still blind, nothing new to say.
    for _ in range(10):
        bot.clock.advance(30)
        if bot.clock.now.time() >= dt.time(9, 0):
            break
        _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 1

    # The bell. This is the message that did not exist.
    bot.clock = _Clock(dt.time(9, 15))
    bot._now_ist = lambda: bot.clock.now
    bot.orchestrator.session_manager.get_exchange_status.side_effect = (
        lambda exchange, when: "OPEN" if exchange == Exchange.NSE else "CLOSED")
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 2, (
        "the open must get its own alert even though 04:30 already had one")
    assert bot._last_feed_alert_phase == "open"


def test_a_repeat_inside_one_window_is_still_silent():
    """The fix must not become the every-60-seconds alarm nobody reads."""
    bot = _stub(dt.time(4, 30))
    for _ in range(5):
        _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 1


def test_while_the_market_is_open_it_re_asserts_hourly():
    bot = _stub(dt.time(9, 15), {Exchange.NSE: "OPEN"})
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 1

    bot.clock.advance(59)
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 1, "59 minutes is not an hour"

    bot.clock.advance(1)
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 2


def test_the_re_asserts_are_bounded():
    """An alarm he has ignored four times is noise by the fifth, and the
    reason the calendar check exists at all is alarm fatigue."""
    bot = _stub(dt.time(9, 15), {Exchange.NSE: "OPEN"})
    for _ in range(12):
        _PROBE(bot)
        bot.clock.advance(60)
    assert bot.telegram_bot.send_message.call_count == (
        1 + Bot._BLIND_REASSERTS_WHILE_OPEN)


def test_a_new_window_gets_a_fresh_budget():
    """Three re-asserts spent in the morning must not silence the MCX evening,
    which on this day runs until 23:40."""
    bot = _stub(dt.time(9, 15), {Exchange.NSE: "OPEN"})
    for _ in range(12):
        _PROBE(bot)
        bot.clock.advance(60)
    spent = bot.telegram_bot.send_message.call_count

    # 16:00: equities shut, MCX not yet in its evening - a different window.
    bot.clock = _Clock(dt.time(16, 0))
    bot._now_ist = lambda: bot.clock.now
    bot.orchestrator.session_manager.get_exchange_status.side_effect = (
        lambda exchange, when: "CLOSED")
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == spent + 1
    assert bot._feed_alert_reasserts == 0, "the budget resets with the window"


# ================================================ the words have to differ too
def test_each_window_says_what_is_at_stake():
    """Three identical alerts read as a stuck loop; these have to read as a
    clock running down, or the repeat is worse than the silence."""
    shut = _stub(dt.time(4, 30))
    _PROBE(shut)
    assert "nothing is lost" in _bodies(shut)[0]

    pre = _stub(dt.time(9, 5), {Exchange.NSE: "PRE_OPEN"})
    _PROBE(pre)
    assert "opens in minutes" in _bodies(pre)[0]

    live = _stub(dt.time(10, 0), {Exchange.NSE: "OPEN"})
    _PROBE(live)
    assert "THE MARKET IS OPEN AND HOKAGE IS BLIND" in _bodies(live)[0]

    # And all three still carry the instruction, which is the point of the
    # message: the note is an addition, never a replacement.
    for body in _bodies(shut) + _bodies(pre) + _bodies(live):
        assert "LOGIN NEEDED" in body
        assert "log in" in body.lower()


def test_the_three_windows_are_three_different_messages():
    bodies = set()
    for at, statuses in ((dt.time(4, 30), {}),
                         (dt.time(9, 5), {Exchange.NSE: "PRE_OPEN"}),
                         (dt.time(10, 0), {Exchange.NSE: "OPEN"})):
        bot = _stub(at, statuses)
        _PROBE(bot)
        bodies.add(_bodies(bot)[0])
    assert len(bodies) == 3


# ====================================================== re-arming on a quote
def test_a_quote_coming_back_re_arms_every_part_of_the_latch():
    """Leaving the window or the budget behind would mute the afternoon
    because the morning had already spent it."""
    bot = _stub(dt.time(9, 15), {Exchange.NSE: "OPEN"})
    _PROBE(bot)
    assert bot._last_feed_alert_date is not None

    bot.orchestrator.price_source.get_price.side_effect = None
    bot.orchestrator.price_source.get_price.return_value = 25000.0
    _PROBE(bot)

    assert bot._last_feed_alert_date is None
    assert bot._last_feed_alert_phase is None
    assert bot._last_feed_alert_at is None
    assert bot._feed_alert_reasserts == 0


def test_the_alarm_still_fires_again_after_a_recovery_the_same_day():
    bot = _stub(dt.time(9, 15), {Exchange.NSE: "OPEN"})
    _PROBE(bot)
    bot.orchestrator.price_source.get_price.side_effect = None
    bot.orchestrator.price_source.get_price.return_value = 25000.0
    _PROBE(bot)
    bot.orchestrator.price_source.get_price.side_effect = AUTH
    bot.clock.advance(5)
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count >= 2


# ================================================== the ceiling on a flaky day
def test_a_flapping_session_manager_cannot_flood_him():
    """A new window is always worth a sentence, so the window rule has no
    budget of its own. A session manager answering intermittently would walk
    shut / open / shut and alert on every step - unbounded, at one probe a
    minute. The daily ceiling is the backstop."""
    bot = _stub(dt.time(10, 0), {Exchange.NSE: "OPEN"})
    flip = {"n": 0}

    def answer(exchange, when):
        # Counted on the FIRST exchange only, so the whole probe sees one
        # answer. Raising mid-loop would not model this: the unknown branch
        # short-circuits to "open", so an intermittent error never alternates.
        if exchange == Bot._BLIND_ALARM_EXCHANGES[0]:
            flip["n"] += 1
        return "OPEN" if flip["n"] % 2 else "CLOSED"

    bot.orchestrator.session_manager.get_exchange_status.side_effect = answer
    for _ in range(60):
        _PROBE(bot)
        bot.clock.advance(1)

    assert bot.telegram_bot.send_message.call_count == Bot._BLIND_ALERTS_PER_DAY


def test_the_ceiling_is_not_refilled_by_a_recovery():
    """A feed that breaks and heals in a loop must not refill its own budget
    each time round - a backstop that resets on every heal is not one."""
    bot = _stub(dt.time(10, 0), {Exchange.NSE: "OPEN"})
    good = 25000.0
    for _ in range(Bot._BLIND_ALERTS_PER_DAY + 4):
        bot.orchestrator.price_source.get_price.side_effect = AUTH
        _PROBE(bot)
        bot.orchestrator.price_source.get_price.side_effect = None
        bot.orchestrator.price_source.get_price.return_value = good
        _PROBE(bot)
        bot.clock.advance(5)

    assert bot.telegram_bot.send_message.call_count == Bot._BLIND_ALERTS_PER_DAY
    assert bot._feed_alerts_today == Bot._BLIND_ALERTS_PER_DAY


def test_a_new_day_refills_the_ceiling():
    """The ceiling is per day. Tomorrow's token death has to be heard."""
    bot = _stub(dt.time(10, 0), {Exchange.NSE: "OPEN"})
    bot._feed_alerts_today_date = "2026-12-07"
    bot._feed_alerts_today = Bot._BLIND_ALERTS_PER_DAY
    _PROBE(bot)
    assert bot.telegram_bot.send_message.call_count == 1
    assert bot._feed_alerts_today == 1


# ================================================================== the rails
def _code_lines(path: Path) -> list[str]:
    """Executable lines only. A text rail over a whole file fires on the
    comment explaining the trap it guards - four times on 2026-11-09 - so the
    docstrings come out via the AST before anything is searched."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    skip: set[int] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            skip.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return [ln.split("#", 1)[0] for i, ln in enumerate(lines, 1) if i not in skip]


def test_the_latch_is_only_ever_burned_through_the_helper():
    """A raw `_last_feed_alert_date = today` anywhere else is the old defect
    coming back by hand: it would set the date without the window, and a
    window of None matches nothing, so the alarm would fall back to speaking
    once a day exactly as it did before."""
    path = Path(inspect.getsourcefile(Bot))
    body = "\n".join(_code_lines(path))
    write = "self._last_feed_alert_date = today"
    # Exactly one place sets the date, and it is the place that sets the window
    # beside it. A second one, anywhere, is the old defect back by hand: the
    # date without the window, and a window of None matches nothing.
    assert body.count(write) == 1
    owner = body[body.index("def _note_blind_alarm_sent"):
                 body.index("def _clear_blind_alarm")]
    assert write in owner, "the date is set outside the helper that owns it"
    # The only writers at all are that helper and the one that re-arms.
    assert body.count("self._last_feed_alert_date = ") == 2


def test_no_opening_bell_is_written_down_here():
    """The phase must stay a question put to the session manager. A literal
    09:15 in this path is how the square-off came to disagree with the real
    MCX close for a week (2026-12-09)."""
    path = Path(inspect.getsourcefile(Bot))
    src = path.read_text(encoding="utf-8")
    start = src.index("def _blind_alert_phase")
    end = src.index("def _blind_alarm_due")
    region = src[start:end]
    for bell in ("9, 15", "9, 0", "09:15", "09:00"):
        assert bell not in region, f"{bell} is restated instead of asked"
