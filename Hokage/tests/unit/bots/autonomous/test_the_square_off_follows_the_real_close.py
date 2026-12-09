"""A square-off seven and three quarter hours after the market shut.

MCX positions square off one buffer before the MCX close - 23:15 against a
23:30 close, and since 2026-12-09 23:40 against the seasonal 23:55 one. On
Sunday 2026-11-08, Diwali Muhurat trading, MCX closes at 15:30. So a position opened
that afternoon would have waited for 23:15 with no quotes to exit against from
15:30 onward, failed to exit, and carried overnight into Monday - through a
weekend gap, with no stop having ever run. That is the same shape as the
critical-battery sleep that suspended Hokage mid-session and cost every stop
on an open position.

The same pair of numbers also drives the option target's runway, where being
wrong is quieter and just as real: at 14:30 that day an MCX position would be
credited 525 minutes of runway against a market closing in 60, inflating the
expected move by sqrt(105/12) and putting the target beyond the session it has
to be reached in.

NEVER LATER THAN THE ORDINARY TIME. Equity F&O runs to 15:40 that day, so
matching the close would push the 15:20 square-off out to 15:30 - loosening a
risk control because of a calendar entry. It does not move.
"""
from __future__ import annotations

import ast
import datetime as dt
from types import SimpleNamespace

import pytest

from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

MUHURAT = dt.date(2026, 11, 8)          # NSE F&O to 15:40, MCX to 15:30
MONDAY = dt.date(2026, 11, 9)
DEAD_SUNDAY = dt.date(2026, 11, 15)


def _bot(day: dt.date, hhmm: str = "14:30"):
    hour, minute = (int(x) for x in hhmm.split(":"))
    bot = SimpleNamespace(
        _now_ist=lambda: dt.datetime.combine(day, dt.time(hour, minute)),
        _SQUARE_OFF_BUFFER_MIN=Bot._SQUARE_OFF_BUFFER_MIN,
    )
    bot._special_window_today = lambda seg: Bot._special_window_today(bot, seg)
    return bot


def _square_off(day: dt.date, is_mcx: bool) -> tuple[int, int]:
    return Bot._square_off_time(_bot(day), is_mcx)


# ======================================================== the ordinary days
@pytest.mark.parametrize("day", [MONDAY, DEAD_SUNDAY])
def test_an_ordinary_day_is_one_buffer_before_that_day_s_close(day):
    """WHAT A RISK CONTROL HERE ACTUALLY IS, after 2026-12-09.

    This asserted a flat (23, 15) until then, on the belief that 23:15 was a
    published constant. It is not: it is `23:30 - 15`. Both days below fall
    inside the extended MCX window (from 2 November), where the ordinary
    close is 23:55, so the answer is 23:40 - and it is 23:40 for the same
    reason it used to be 23:15, which is the buffer. The buffer is the risk
    control and it is asserted as such, so this test cannot be satisfied by
    writing a new literal.
    """
    import hokage.memory.trading_calendar as tc

    assert _square_off(day, False) == (15, 20)
    for is_mcx, segment in ((False, "NSE"), (True, "MCX")):
        hour, minute = _square_off(day, is_mcx)
        close = tc.ordinary_session_end(day, segment)
        assert (close.hour * 60 + close.minute) - (hour * 60 + minute) == \
            Bot._SQUARE_OFF_BUFFER_MIN[segment]
    assert _square_off(day, True) == (23, 40)


# ====================================================== the special session
def test_mcx_is_flat_before_the_muhurat_close():
    """THE HAZARD. 15:15 is fifteen minutes before MCX shuts at 15:30 - the
    same buffer the 23:15/23:30 pair already uses."""
    assert _square_off(MUHURAT, True) == (15, 15)


def test_the_equity_square_off_does_not_move_outward():
    """Equity F&O runs to 15:40 that day. Matching it would mean holding 10
    minutes longer than on any ordinary day, which is a loosened stop dressed
    up as a calendar fix."""
    assert _square_off(MUHURAT, False) == (15, 20)
    assert _square_off(MUHURAT, False) == _square_off(MONDAY, False)


def test_the_special_time_can_only_bring_the_square_off_forward():
    """The rule, stated as a comparison rather than as two literals: whatever
    the calendar says, neither league may be flat later than it would be on
    an ordinary day."""
    for is_mcx in (False, True):
        assert _square_off(MUHURAT, is_mcx) <= _square_off(MONDAY, is_mcx)


def test_the_buffers_are_the_ones_already_in_force():
    """Not new policy, and this is the test that proves the 12-09 change
    added no slack. 15:30 close minus 10 is the long-standing 15:20; 23:30
    minus 15 is the long-standing 23:15; and 23:55 minus the SAME 15 is
    23:40, which is the only reason the square-off moved.
    """
    assert Bot._SQUARE_OFF_BUFFER_MIN == {"NSE": 10, "MCX": 15}
    assert (15, 30 - Bot._SQUARE_OFF_BUFFER_MIN["NSE"]) == (15, 20)
    assert (23, 30 - Bot._SQUARE_OFF_BUFFER_MIN["MCX"]) == (23, 15)
    assert (23, 55 - Bot._SQUARE_OFF_BUFFER_MIN["MCX"]) == (23, 40)


def test_an_unreadable_calendar_falls_back_to_the_base_close():
    """THIS TEST WAS VACUOUS and the 12-09 change is what exposed it.

    It stubbed `_special_window_today`, which `_square_off_time` does not
    call - it imports the calendar itself - and then asserted on a DIFFERENT,
    unstubbed bot. So it proved only that an ordinary Monday answers; the
    degraded path it is named for was never entered. Same family as
    source-rails-must-skip-their-own-prose: a guard that passes for a reason
    unrelated to what it claims.

    It now breaks the function production actually calls, and asserts the
    conservative direction: the BASE close, never the extended one, because
    an exit scheduled after the bell waits for quotes that never come. The
    last line proves the stub was reached, so this cannot go vacuous again.
    """
    import hokage.memory.trading_calendar as tc

    real = tc.ordinary_session_end
    tc.ordinary_session_end = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("calendar unreadable"))
    try:
        assert Bot._square_off_time(_bot(MONDAY), True, MONDAY) == (23, 15)
        assert Bot._square_off_time(_bot(MONDAY), False, MONDAY) == (15, 20)
    finally:
        tc.ordinary_session_end = real
    assert Bot._square_off_time(_bot(MONDAY), True, MONDAY) == (23, 40)


# ================================================ the runway uses the same
def test_the_runway_is_measured_to_the_square_off_not_the_exchange_close():
    """Both call sites read one helper, so a session cannot have an exit time
    and a target that disagree about when the day ends."""
    import pathlib

    root = next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    src = (root / "src" / "bots" / "autonomous" / "autonomous_bot.py").read_text(
        encoding="utf-8")
    #: WAS `== 2`. `_minutes_of_runway` is a legitimate third caller added
    #: 2026-12-09, and a bare count turns every new honest caller into a test
    #: failure while still permitting a second COPY of the time, which is the
    #: thing actually worth forbidding (see
    #: test_no_executable_line_spells_the_square_off_out).
    assert src.count("self._square_off_time(") >= 2
    # and the pair of literals now lives in exactly ONE place: the helper.
    assert "(23, 15) if is_mcx_instrument else (15, 20)" not in src
    assert src.count("(23, 15) if is_mcx else (15, 20)") == 1
    helper = src.split("def _square_off_time")[1].split("def _describe_today")[0]
    assert "(23, 15) if is_mcx else (15, 20)" in helper


def test_the_inflated_runway_is_gone():
    """At 14:30 on the Muhurat Sunday an MCX position had 525 minutes of
    runway against a market closing in 60."""
    bot = _bot(MUHURAT, "14:30")
    hour, minute = Bot._square_off_time(bot, True)
    minutes_left = (hour - 14) * 60 + (minute - 30)
    assert minutes_left == 45
    bars_left = minutes_left / 5          # MCX reads 5-minute bars
    assert bars_left == 9.0               # was 105.0


# ============================== the clock it is given, not the one on the wall
def test_an_explicit_day_beats_the_wall_clock():
    """THE BUG THIS FUNCTION SHIPPED WITH, and the reason it now takes a day.

    `_adaptive_premium_target` is handed an injectable clock; the first version
    of `_square_off_time` read `self._now_ist()` from inside it. On 2026-11-07
    the two agreed and nothing showed. On 2026-11-08 - a special session - the
    real date pulled the MCX square-off to 15:15 and silently rewrote the
    runway of a position filled two days earlier, breaking five tests that had
    passed the night before. A function given a clock must use it.
    """
    bot = _bot(MUHURAT)                 # "today" is the special session
    #: 6 November is an ordinary day inside the extended MCX window, so the
    #: MCX answer is 23:40 - the point being that it is NOT the special
    #: session's 15:15 that the wall clock would have produced.
    assert Bot._square_off_time(bot, True, dt.date(2026, 11, 6)) == (23, 40)
    assert Bot._square_off_time(bot, False, dt.date(2026, 11, 6)) == (15, 20)
    # and with no day it still reads today, which IS the session
    assert Bot._square_off_time(bot, True) == (15, 15)


def test_both_call_sites_pass_the_session_date():
    """Each one holds a `now_ist` already. Passing it is the whole fix."""
    import pathlib

    root = next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    src = (root / "src" / "bots" / "autonomous" / "autonomous_bot.py").read_text(
        encoding="utf-8")
    assert "self._square_off_time(\n                is_mcx_instrument, now_ist.date())" in src
    assert "self._square_off_time(is_mcx, now_ist.date())" in src
    # no call site may omit the date
    assert "self._square_off_time(is_mcx_instrument)" not in src
    assert "self._square_off_time(is_mcx)" not in src


def test_the_target_does_not_depend_on_what_day_it_is_read_on():
    """The symptom, stated directly: a position's runway is a property of the
    session it was filled in, not of the day someone asks about it."""
    filled = dt.datetime(2026, 11, 6, 10, 30, 37)
    bot = Bot.__new__(Bot)
    bot.tp_percent = 0.10
    answer = bot._adaptive_premium_target(
        14.55, 279.40, 1.307142857142862, "strat-rangefade-mcx-v1",
        "NATURALGAS", True, filled)
    #: 16.73 until 2026-12-09, then 16.77 when the MCX square-off moved from
    #: 23:15 to 23:40 and this position gained 25 minutes of runway (the target
    #: is sqrt-damped, so +25 minutes on 765 is +0.23%). Then 15.83 the same
    #: day, when the runway stopped being counted in five-minute bars while the
    #: ATR it multiplies is a fifteen-minute ATR - see
    #: AutonomousTradingBot._target_bar_minutes. Recomputed each time, never
    #: adjusted to taste. WHAT THIS TEST ASSERTS IS UNCHANGED: the answer is a
    #: property of the session the position was filled in.
    assert round(answer, 2) == 15.83

# ============================ nobody keeps their own copy of the time
EXTENDED = dt.date(2026, 12, 9)         # inside the extended MCX window
BASE_SEASON = dt.date(2027, 4, 1)       # after it lapses


def _code_lines(path):
    """(lineno, code) for every line NOT inside a docstring, comments stripped.

    source-rails-must-skip-their-own-prose, fourth occurrence and counting:
    the docstrings of the code below quote "23:15" while explaining why it is
    no longer written anywhere, so a text rail over the whole file either
    fires on the explanation or is satisfied by it. Docstring spans come from
    the AST; everything else is executable.
    """
    text = path.read_text(encoding="utf-8")
    spans = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            spans.append((body[0].lineno, body[0].end_lineno))
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if any(a <= i <= b for a, b in spans):
            continue
        out.append((i, line.split("#")[0]))
    return out


def _repo_root():
    import pathlib

    return next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())


@pytest.mark.parametrize("day,mcx", [(EXTENDED, "23:40"), (BASE_SEASON, "23:15")])
def test_the_label_is_the_engine_s_own_answer(day, mcx):
    """A LABEL THAT DISAGREES WITH THE ENGINE IS THE DEFECT, not a typo.

    On 2026-12-09 four places held their own "23:15": a journal line, two
    dashboard ladder descriptions and the dashboard's `square_off_ist` field.
    All four would have told the commander 23:15 while positions were held to
    23:40 - the same shape as the `floor` printed on every poll that could
    not stop anything.
    """
    assert Bot.square_off_label(True, day) == mcx
    assert Bot.square_off_label(False, day) == "15:20"
    hour, minute = Bot._square_off_time(_bot(day), True, day)
    assert Bot.square_off_label(True, day) == "%02d:%02d" % (hour, minute)


def test_the_label_degrades_to_the_base_close():
    """Same direction as the helper: a broken calendar must understate."""
    import hokage.memory.trading_calendar as tc

    real = tc.ordinary_session_end
    tc.ordinary_session_end = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("calendar unreadable"))
    try:
        assert Bot.square_off_label(True, EXTENDED) == "23:15"
    finally:
        tc.ordinary_session_end = real
    assert Bot.square_off_label(True, EXTENDED) == "23:40"


def test_no_executable_line_spells_the_square_off_out():
    """THE RAIL. One permitted literal: the documented degraded-path fallback,
    which must stay the BASE close. Anything else is a second copy waiting to
    go stale, which is the whole defect of 2026-12-09.
    """
    permitted = ("fallback = (23, 15)", 'return "23:15"',
                 "(23, 30 - Bot._SQUARE_OFF", "(23, 55 - Bot._SQUARE_OFF")
    offenders = []
    for rel in ("src/bots/autonomous/autonomous_bot.py",
                "src/hokage/dashboard/api.py",
                "tools/research/sweep_lab.py"):
        for lineno, code in _code_lines(_repo_root() / rel):
            if "23:15" not in code and "23, 15" not in code:
                continue
            if any(ok in code for ok in permitted):
                continue
            offenders.append("%s:%d: %s" % (rel, lineno, code.strip()))
    assert not offenders, ("a literal square-off outside the fallback:\n"
                           + "\n".join(offenders))


def test_the_runway_sentence_is_derived_too():
    """The journal line said "45 minutes of runway" - 22:30 to the stale
    23:15. To a 23:40 square-off it is 70, so the sentence was wrong in the
    same breath as the time it named."""
    b = Bot.__new__(Bot)
    assert b._minutes_of_runway(EXTENDED) == 70
    assert b._minutes_of_runway(BASE_SEASON) == 45
    last_h, last_m = Bot._MCX_LAST_ENTRY
    hour, minute = Bot._square_off_time(_bot(EXTENDED), True, EXTENDED)
    assert b._minutes_of_runway(EXTENDED) == \
        (hour * 60 + minute) - (last_h * 60 + last_m)


def test_the_lab_sizes_its_runway_from_production():
    """A LAB WITH ITS OWN COPY MEASURES A SYSTEM THAT NO LONGER EXISTS.

    `sweep_lab._bars_left` held `(23, 15)`. Left alone it would have modelled
    every MCX exit at 23:15 while the engine ran to 23:40, sizing each swept
    target from a session 25 minutes shorter than the one the trade actually
    ran in.

    IT HELD A SECOND COPY, FOUND 2026-12-09: `5 if is_mcx else 15`, the bar
    length. That one was wrong in production too - a fifteen-minute ATR over
    five-minute bars - so both now come from the bot. The numbers below are a
    third of what they were (14 bars at 22:30 became 4.67) because the bars are
    three times longer, which is the whole point of asking rather than copying.
    """
    import sweep_lab

    at_2230 = dt.datetime(2026, 12, 9, 22, 30)
    #: On the CLASS, not this file's SimpleNamespace stub: the bar
    #: length is a class constant and the stub carries only what
    #: _square_off_time needs. Same call shape sweep_lab uses.
    minutes = Bot._target_bar_minutes(Bot, True)
    assert minutes == 15
    #: 23:40 - 22:30 = 70 minutes of runway in the extended season.
    assert sweep_lab._bars_left(at_2230, "GOLDM") == 70 / 15
    #: and 23:15 - 22:30 = 45 once it lapses.
    assert sweep_lab._bars_left(dt.datetime(2027, 4, 1, 22, 30), "GOLDM") == 3.0
    hour, minute = Bot._square_off_time(_bot(EXTENDED), True, EXTENDED)
    assert sweep_lab._bars_left(at_2230, "GOLDM") == (
        ((hour * 60 + minute) - (22 * 60 + 30)) / minutes)
