"""Four production files held the MCX close as the literal 23:30.

FOUND 2026-12-07, reading the exit of a GOLDM put squared off at 23:15:19 IST
for -150 gross and -258 net after peaking +3.0%. MCX's own Market Operations
page says, verbatim:

    "Monday to Friday: 09:00 A.M. to 11:30 P.M. (up to 11:55 P.M. on account
    of day light savings typically between every November and March of the
    following year) ... Bullions, Metals and Energy products are available up
    to 11:30 pm / 11.55 PM"

The extension tracks the US clock: when the United States leaves daylight
saving in November its session falls later in IST, so MCX pushes its close
out and pulls it back in March.

HOKAGE'S OWN TAPE IS THE PROOF, and the only reason to trust any of it. Last
fifteen-minute candle of each MCX evening in candles.db:

    Feb 2026 - 8 Mar 2026      23:45
    9 Mar 2026 - 1 Nov 2026    23:15      168 days
    from 2 Nov 2026            23:45      24 of 26 days

Both transitions land on a published revision (circular 068/2026 effective
9 March 2026; the November revision effective 2 November 2026). A 23:45 bar
is the quarter-hour BEGINNING 23:45, so it exists only if the session ran
past 23:45 - which the 23:30 constant says cannot happen.

WHAT THE CONSTANT COST, measured the same evening:

  - 3,036 of 3,404 MCX rows in the option archive since 2 November (89.2%)
    were captured at 23:40 and stamped as the day's SETTLED CLOSE. They were
    mid-session marks, and that corpus is what the labs measure edge on.
  - The in-process chain recorder stopped reading MCX at 23:30, discarding
    the last 25 minutes of every evening's tape - the end of the US overlap,
    which is the entire thesis of SessionShift.
  - session_manager reported CLOSED from 23:30 while the exchange was open.
  - The watchdog stopped expecting quotes at 23:30, so a feed dying in the
    live 23:30-23:55 window raised nothing.

AND IT FLIPS TWICE A YEAR WITH NOTHING ERRORING: correct in October, wrong
in November, correct again in March, no exception anywhere. Same shape as
a-handled-none-reverts-six-fixes.

THE SQUARE-OFF WAS DELIBERATELY NOT MOVED BY THIS FIX, and the `min` in
`_square_off_time` is what guaranteed that: a truer close can only ever widen
the gap it closes, so correcting the calendar could not push an exit later.
That property is still tested below, because "my fix did not quietly extend
how long his money sits in the market" is the single most important thing in
this file.

IT WAS MOVED ON 2026-12-09, SEPARATELY AND ON THE COMMANDER'S WORD ("fix the
mcx square off"), once it was clear that 23:15 had never been an independent
constant at all: it is `23:30 - 15`, the base close minus the league buffer,
hardcoded beside the formula that derives exactly that. The ordinary answer
is now derived from the seasonal close, so it reads 23:40 while the extended
window runs and 23:15 the moment it lapses. The risk constants are the
buffers, and they did not move. The assertions below were rewritten to pin
the derivation rather than the literal - see
test_the_square_off_tracks_the_seasonal_close.
"""
from __future__ import annotations

import ast
import datetime as dt
import pathlib
from types import SimpleNamespace

import pytest

from hokage.memory import trading_calendar as tc

ROOT = next(p for p in pathlib.Path(__file__).resolve().parents
            if (p / "pyproject.toml").is_file())

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

EXTENDED = dt.date(2026, 12, 7)         # the evening this was found
BASE = dt.date(2026, 10, 15)            # before the November revision
FIRST_DAY = dt.date(2026, 11, 2)        # the revision's effective date
LAST_DAY = dt.date(2027, 3, 1)          # where the entered window ends
LAPSED = dt.date(2027, 3, 2)            # one day past it


# ===================================================== the source of truth
@pytest.mark.parametrize("day,expected", [
    (BASE, dt.time(23, 30)),
    (dt.date(2026, 11, 1), dt.time(23, 30)),      # day before the revision
    (FIRST_DAY, dt.time(23, 55)),
    (EXTENDED, dt.time(23, 55)),
    (LAST_DAY, dt.time(23, 55)),                  # inclusive
    (LAPSED, dt.time(23, 30)),
    (dt.date(2026, 6, 1), dt.time(23, 30)),
])
def test_the_mcx_close_follows_the_entered_window(day, expected):
    assert tc.ordinary_session_end(day, "MCX") == expected


@pytest.mark.parametrize("day", [BASE, EXTENDED, LAPSED, dt.date(2027, 9, 9)])
def test_the_index_close_really_is_a_constant(day):
    """The asymmetry is the point: only one of the two leagues moves."""
    assert tc.ordinary_session_end(day, "NSE") == dt.time(15, 30)
    assert tc.ordinary_session_end(day, "BSE") == dt.time(15, 30)


def test_the_boundaries_are_inclusive_on_both_ends():
    """An off-by-one here is a whole evening mispriced."""
    assert tc.ordinary_session_end(FIRST_DAY - dt.timedelta(days=1),
                                   "MCX") == dt.time(23, 30)
    assert tc.ordinary_session_end(FIRST_DAY, "MCX") == dt.time(23, 55)
    assert tc.ordinary_session_end(LAST_DAY, "MCX") == dt.time(23, 55)
    assert tc.ordinary_session_end(LAST_DAY + dt.timedelta(days=1),
                                   "MCX") == dt.time(23, 30)


def test_segment_is_case_insensitive_and_unknown_is_not_mcx():
    assert tc.ordinary_session_end(EXTENDED, "mcx") == dt.time(23, 55)
    assert tc.ordinary_session_end(EXTENDED, "Mcx") == dt.time(23, 55)
    # Anything that is not MCX gets the index close, not the extended one.
    assert tc.ordinary_session_end(EXTENDED, "") == dt.time(15, 30)
    assert tc.ordinary_session_end(EXTENDED, "COMEX") == dt.time(15, 30)


# ============================================== never widen, that is the rule
def test_a_junk_day_gets_the_BASE_close_never_the_extended_one():
    """THE DANGEROUS DIRECTION, and the one this must never take.

    Believing the market open when it is shut is what makes a square-off wait
    for quotes that never come - the precise hazard `_square_off_time` was
    written against on 2026-11-08. So every degraded path answers 23:30.
    """
    for junk in (None, "2026-12-07", 0, object()):
        assert tc.ordinary_session_end(junk, "MCX") == tc.MCX_BASE_CLOSE


def test_the_base_close_is_the_earlier_of_the_two():
    """Stated as a test because every fallback in this change relies on it."""
    assert tc.MCX_BASE_CLOSE < tc.MCX_EXTENDED_CLOSE


def test_every_entered_window_is_ordered_and_sane():
    assert tc.MCX_EXTENDED_CLOSE_WINDOWS, "no window entered at all"
    for first, last in tc.MCX_EXTENDED_CLOSE_WINDOWS:
        assert isinstance(first, dt.date) and isinstance(last, dt.date)
        assert first <= last, f"{first} comes after {last}"
        # A window longer than a year means a typo, not an exchange rule.
        assert (last - first).days <= 366


# ======================================================= the lapse warning
def test_there_is_no_warning_in_the_middle_of_a_window():
    assert tc.mcx_hours_warning(dt.date(2026, 12, 1)) is None


def test_the_warning_arrives_before_the_window_runs_out():
    """Same discipline as the holiday calendar: say it early, name the fix."""
    warn = tc.mcx_hours_warning(LAST_DAY - dt.timedelta(days=30))
    assert warn and "runs out" in warn
    assert "2027-03-01" in warn
    assert "mcxindia.com" in warn, "a warning that does not name the fix"


def test_the_warning_says_so_after_the_window_has_lapsed():
    warn = tc.mcx_hours_warning(dt.date(2027, 3, 10))
    assert warn and "ENDED" in warn
    assert "23:30" in warn and "squaring off early" in warn


def test_a_warning_carries_no_markdown_control_characters():
    """These go out over legacy Telegram Markdown, where one unpaired
    character used to eat the whole message - the same rule COVERAGE_SOURCE
    carries."""
    for day in (LAST_DAY - dt.timedelta(days=30), dt.date(2027, 3, 10)):
        warn = tc.mcx_hours_warning(day) or ""
        for ch in "_*[]`":
            assert ch not in warn, f"{ch!r} in: {warn}"


def test_covered_until_answers_only_inside_a_window():
    assert tc.mcx_hours_covered_until() in (LAST_DAY, None)


# ====================================================== the archive's label
@pytest.mark.parametrize("day,at,symbol,shut", [
    # The scheduled nightly run, both seasons. Same clock, opposite answers.
    (EXTENDED, dt.time(23, 40), "GOLDM", False),
    (BASE, dt.time(23, 40), "GOLDM", True),
    # The index is past its close at 23:40 every day of the year.
    (EXTENDED, dt.time(23, 40), "NIFTY", True),
    (BASE, dt.time(23, 40), "NIFTY", True),
    # Genuinely after the extended close.
    (EXTENDED, dt.time(23, 56), "GOLDM", True),
    # And the 16:00 trap that started all of this still holds.
    (EXTENDED, dt.time(16, 0), "GOLDM", False),
    (EXTENDED, dt.time(16, 0), "NIFTY", True),
])
def test_is_after_close_asks_the_calendar_per_day(day, at, symbol, shut):
    from hokage.memory import option_archive as oa

    when = dt.datetime.combine(day, at, tzinfo=IST)
    assert oa.is_after_close(when, symbol) is shut


def test_session_end_for_without_a_day_falls_back_to_the_base():
    """The fallback must be the SHORTER session. A caller that forgets the
    date gets a conservative answer, not a widened one."""
    from hokage.memory import option_archive as oa

    assert oa.session_end_for("GOLDM") == dt.time(23, 30)
    assert oa.session_end_for("GOLDM", EXTENDED) == dt.time(23, 55)
    assert oa.session_end_for("NIFTY", EXTENDED) == dt.time(15, 30)


# ============================================== the feed window and the venue
def test_the_watchdog_expects_quotes_until_the_real_close():
    from shared.watchdog.watchdog import Watchdog as W

    assert W.feed_window_end(EXTENDED) == dt.time(23, 55)
    assert W.feed_window_end(BASE) == dt.time(23, 30)
    # No day at all leaves the alarm exactly where it was.
    assert W.feed_window_end(None) == W.FEED_WINDOW_END_IST


def test_the_venue_calls_mcx_open_until_the_real_close():
    from integrations.brokers.session_manager import TradingSessionManager as T

    assert T._mcx_close(EXTENDED) == dt.time(23, 55)
    assert T._mcx_close(BASE) == dt.time(23, 30)


# ================================== THE RISK CONSTANT DID NOT MOVE
def _bot():
    """Enough of the bot to call `_square_off_time` unbound, the way the
    calendar tests already do."""
    from bots.autonomous import autonomous_bot as mod

    Bot = mod.AutonomousTradingBot
    bot = SimpleNamespace(
        _SQUARE_OFF_BUFFER_MIN=Bot._SQUARE_OFF_BUFFER_MIN,
        _now_ist=lambda: dt.datetime.combine(EXTENDED, dt.time(20, 0),
                                             tzinfo=IST),
    )
    return bot, Bot


@pytest.mark.parametrize("day,expected", [(BASE, (23, 15)),
                                          (EXTENDED, (23, 40)),
                                          (LAPSED, (23, 15))])
def test_the_square_off_tracks_the_seasonal_close(day, expected):
    """THE MOST IMPORTANT TEST IN THIS FILE, and it changed meaning once.

    It used to assert a flat (23, 15) on all three days, which was right
    while the calendar fix was the only thing shipping: that fix must not
    extend how long the commander's money sits in the market, and the `min`
    guaranteed it did not.

    On 2026-12-09, on his word, the ordinary answer became derived. So the
    thing to pin is no longer a literal but the RELATIONSHIP: the square-off
    is always exactly one league buffer before whatever that day's ordinary
    close is, in both seasons, and it returns to 23:15 by itself when the
    extended window lapses. LAPSED proving (23, 15) is what says no second
    edit will be needed in March.
    """
    bot, Bot = _bot()
    assert Bot._square_off_time(bot, True, day) == expected
    #: and it IS the buffer, not a coincidence
    close = tc.ordinary_session_end(day, "MCX")
    h, m = expected
    assert (close.hour * 60 + close.minute) - (h * 60 + m) ==         Bot._SQUARE_OFF_BUFFER_MIN["MCX"]


def test_the_square_off_never_lands_after_the_close():
    """THE INVARIANT THAT MUST SURVIVE EVERY FUTURE EDIT. Whatever the season
    and whatever the calendar says, the square-off is strictly before the
    bell, because an exit with no quotes to trade against is the hazard the
    whole helper exists to prevent.
    """
    bot, Bot = _bot()
    for day in (BASE, EXTENDED, LAPSED):
        h, m = Bot._square_off_time(bot, True, day)
        close = tc.ordinary_session_end(day, "MCX")
        assert (h * 60 + m) < (close.hour * 60 + close.minute)


def test_an_unreadable_calendar_squares_off_on_the_base_close():
    """THE DEGRADED PATH, which now carries the only literal left. It must
    choose 23:15 and never 23:40: understating the close costs opportunity,
    overstating it leaves an exit waiting for quotes that never come.
    """
    bot, Bot = _bot()
    real = tc.ordinary_session_end
    tc.ordinary_session_end = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("calendar unreadable"))
    try:
        assert Bot._square_off_time(bot, True, EXTENDED) == (23, 15)
        assert Bot._square_off_time(bot, False, EXTENDED) == (15, 20)
    finally:
        tc.ordinary_session_end = real
    #: and the stub really was reached - otherwise this proves nothing
    assert Bot._square_off_time(bot, True, EXTENDED) == (23, 40)


@pytest.mark.parametrize("day", [BASE, EXTENDED, LAPSED])
def test_the_index_square_off_stays_at_1520(day):
    bot, Bot = _bot()
    assert Bot._square_off_time(bot, False, day) == (15, 20)


def test_the_gap_to_the_close_is_equal_in_both_seasons():
    """THE WHOLE POINT OF THE 12-09 CHANGE, as one assertion.

    Before it, this test asserted an UNEQUAL gap - 15 minutes in the base
    season and 40 in the extended one - and that inequality was the defect
    written down as a finding. The gap is the buffer now, so it is the same
    number in both seasons, and that is what makes the behaviour seasonal
    without being a second constant.
    """
    bot, Bot = _bot()
    gaps = set()
    for day in (BASE, EXTENDED, LAPSED):
        h, m = Bot._square_off_time(bot, True, day)
        close = tc.ordinary_session_end(day, "MCX")
        gaps.add((close.hour * 60 + close.minute) - (h * 60 + m))
    assert gaps == {Bot._SQUARE_OFF_BUFFER_MIN["MCX"]}


# ========================================= nothing decides on a literal again
def test_no_production_code_compares_a_clock_to_a_literal_mcx_close():
    """THE RAIL, and it asks the AST rather than the text.

    A text search fires on the comments that explain the trap - this change
    added a dozen of them - which is the lesson of
    source-rails-must-skip-their-own-prose. So this looks for the one thing
    that is actually forbidden: a COMPARISON against a 23:30 or 23:55
    literal. Assignments keep their literals, because the base constants and
    the degraded-path fallbacks are legitimate and tested above.
    """
    bad = []
    for path in (ROOT / "src").rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:                       # not ours to police
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            for side in [node.left, *node.comparators]:
                if not isinstance(side, ast.Call):
                    continue
                name = getattr(side.func, "attr", None) or getattr(
                    side.func, "id", "")
                if name not in ("time", "dt_time"):
                    continue
                args = [a.value for a in side.args
                        if isinstance(a, ast.Constant)]
                if args[:2] in ([23, 30], [23, 55]):
                    bad.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not bad, (
        "ask trading_calendar.ordinary_session_end instead of comparing a "
        "clock to a hardcoded MCX close:\n  " + "\n  ".join(bad))


def test_the_still_trading_sentence_asks_for_the_close():
    """The 15:35 index report tells him MCX is still running "until HH:MM".
    That sentence said 23:30 as a literal on the day it was written, while
    MCX had been closing at 23:55 for five weeks."""
    src = (ROOT / "src" / "bots" / "autonomous"
           / "autonomous_bot.py").read_text(encoding="utf-8")
    block = src.split("still_open = (")[1].split("report = ")[0]
    assert "_mcx_close_label()" in block
    assert "23:30" not in block, "the close is asserted, not asked"


@pytest.mark.parametrize("day,expected", [
    (EXTENDED, "23:55"),
    (BASE, "23:30"),
])
def test_the_label_reads_the_calendar(day, expected):
    from bots.autonomous import autonomous_bot as mod

    bot = SimpleNamespace(
        _now_ist=lambda: dt.datetime.combine(day, dt.time(15, 35),
                                             tzinfo=IST))
    label = mod.AutonomousTradingBot._mcx_close_label(bot)
    assert label == expected


def test_the_label_degrades_to_the_base_close():
    """A sentence must still go out if the calendar cannot be read, and
    understating the close is the safe direction in prose too."""
    from bots.autonomous import autonomous_bot as mod

    def boom():
        raise RuntimeError("no clock")

    bot = SimpleNamespace(_now_ist=boom)
    assert mod.AutonomousTradingBot._mcx_close_label(bot) == "23:30"


@pytest.mark.parametrize("day,at,expected", [
    # 23:40 in the extended window: the exchange is open, so a dead feed
    # here is a real fault and the alarm has to be armed.
    (EXTENDED, dt.time(23, 40), True),
    # The same clock time in the base season: correctly quiet.
    (BASE, dt.time(23, 40), False),
    # Controls either side, which must be unaffected in both seasons.
    (EXTENDED, dt.time(23, 20), True),
    (BASE, dt.time(23, 20), True),
    (EXTENDED, dt.time(23, 56), False),
    (EXTENDED, dt.time(8, 30), False),
])
def test_feed_expected_now_uses_the_real_close(day, at, expected):
    """THE CALLER, not just the helper.

    Added after a mutation run: reverting `feed_expected_now` to the flat
    constant left all 43 tests green, because every one of them asked
    `feed_window_end` directly. A helper nobody is proven to call is the
    shape of a-no-op-that-reported-success.
    """
    from shared.watchdog.watchdog import Watchdog as W

    when = dt.datetime.combine(day, at)      # naive: the method localises
    assert W.feed_expected_now(when) is expected
