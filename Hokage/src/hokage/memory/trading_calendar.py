"""Which days the market trades, and which part of the day.

2026-10-20. Hokage sat awake and blind all morning and I told the commander
five times to log in. It was Dussehra. Nothing in this system knew.

Worse than the wasted attention: the day was NOT a write-off, and nothing
knew that either. NSE and BSE were shut, but MCX ran an EVENING SESSION
FROM 17:00 — which is exactly SessionShift's window, the only one that has
produced a trade this month. A calendar that only answered "open or closed"
would have been wrong in the other direction and written the day off.

So this answers three states, not two:

    FULL      the normal session
    EVENING   MCX only, from 17:00 — an exchange holiday for equities
    CLOSED    nothing trades

MISSING IS A FOURTH STATE AND IT IS NOT "OPEN". A date this calendar has
never heard of returns None, and a caller must treat that as "I do not
know" rather than assuming a normal session. Guessing open is how a holiday
becomes five hours of nagging; guessing closed is how a live evening gets
written off.

WHERE THE DATES COME FROM. The exchange publishes them; they are entered
here as data. The candle archive CONFIRMS them retroactively — a weekday
with no NIFTY candles was a holiday, and `confirmed_holidays_from_archive`
reads them straight out of the tape. That cross-check found ten for 2026
and all ten match the published list, which is the only reason to trust the
hand-entered part of this file.

NOTHING HERE IS INFERRED FROM A WEEKDAY RULE BEYOND THE WEEKEND. Saturday
and Sunday are closed by exchange rule and need no list. Everything else is
data or it is None.

THE DATA RUNS OUT, AND THE EXPIRY IS THE DANGEROUS PART. Every function
here answers None for a year nobody has entered, and every caller handles
None correctly — so nothing breaks, nothing errors, and SIX behaviours
quietly revert at midnight on 31 December:

    the 08:45 checklist goes back to red-flagging every Saturday
    the blind-feed alarm goes back to nagging for a login on a holiday
    both EOD reports go back to reporting "no trades" about a shut market
    the watchdog's staleness window goes back to expecting a dead feed
    the option archive goes back to storing a chain nobody traded
    and a holiday with an MCX evening in it gets written off entirely

That is 2026-10-20 and 2026-11-07 arriving together, on a date known
years in advance, with nothing on fire. So THIS FILE SAYS HOW LONG IT HAS
LEFT (`coverage_warning`), from 75 days out, in the log at boot and in the
08:45 checklist he reads every morning. The warning names the fix, and it
escalates once the date has passed.

COVERAGE IS DERIVED FROM THE DATA, NEVER DECLARED BESIDE IT. A year is
covered because its holidays are entered, so there is no second fact to
forget: `_EQUITY_HOLIDAYS[2027] = {}` is NOT coverage, it is a year half
typed, and it answers None exactly like a year nobody touched. A declared
span that can disagree with the dates under it is how a correctly entered
year gets silently ignored, and the fail-safe direction is unknown.

ONLY THE EXCHANGE'S OWN LIST GOES IN. Checked 2026-11-10, NSE had not yet
published 2027 (they publish in December) and six third-party lists
disagreed with each other on Holi, Ambedkar Jayanti, Muharram, Id-ul-Fitr
and Balipratipada. A guessed holiday is worse than no holiday: it is the
nagging and the written-off evening at the same time, with the authority
of a typed date. Wait for the circular.
"""
from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

from hokage.memory.resolver import brain_root

FULL = "FULL"
EVENING = "EVENING"
MUHURAT = "MUHURAT"
CLOSED = "CLOSED"

#: MCX's evening-only session on an equity holiday starts here.
EVENING_SESSION_START = dt.time(17, 0)

#: NSE/BSE equity and F&O holidays, BY YEAR. Hand-entered from the exchange
#: list and cross-checked against the candle archive (see
#: confirmed_holidays_from_archive). The ten 2026 dates before 2026-10-20
#: are each confirmed by an absence of NIFTY candles on a weekday.
#:
#: A YEAR IS COVERED BECAUSE ITS DATES ARE HERE. Adding a year is one block
#: and nothing else; an empty block is a year half typed and is not coverage
#: (see `covers`). To add 2027: take the dates from the NSE circular at
#: nseindia.com - not from a holiday website, which on 2026-11-10 disagreed
#: with five other holiday websites - add the block, add any MCX evenings to
#: the set below, and the warning stops on its own.
_EQUITY_HOLIDAYS: dict[int, dict[dt.date, str]] = {}

_EQUITY_HOLIDAYS[2026] = {
    dt.date(2026, 3, 3): "Holi",
    dt.date(2026, 3, 26): "exchange holiday",
    dt.date(2026, 3, 31): "exchange holiday",
    dt.date(2026, 4, 3): "Good Friday",
    dt.date(2026, 4, 14): "Dr Ambedkar Jayanti",
    dt.date(2026, 5, 1): "Maharashtra Day",
    dt.date(2026, 5, 28): "exchange holiday",
    dt.date(2026, 6, 26): "exchange holiday",
    dt.date(2026, 9, 14): "Ganesh Chaturthi",
    dt.date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    dt.date(2026, 10, 20): "Dussehra",
    dt.date(2026, 11, 10): "Diwali Balipratipada",
    dt.date(2026, 11, 24): "Guru Nanak Jayanti",
    dt.date(2026, 12, 25): "Christmas",
}

#: Equity holidays on which MCX still runs its evening session. This is the
#: norm rather than the exception for commodity markets, but it is listed
#: explicitly rather than assumed: being wrong in this direction writes off
#: a tradeable evening, and being wrong the other way sends Hokage hunting
#: a market that is shut.
#:
#: 2026-10-20 is confirmed by the broker's own notice: "MCX and NCOM will
#: operate only during the evening session, starting at 5:00 PM".
#:
#: 2026-11-11: SIX OF THESE WERE MISSING AND THE TAPE IS WHAT FOUND THEM.
#: `session_kind(2026-11-10, "MCX")` answered CLOSED on a day the archive
#: holds 27 fifteen-minute bars per commodity, 17:00 to 23:30. Hokage logged
#:
#:     Session calendar: 2026-11-10: Diwali Balipratipada - everything closed
#:
#: and stood both live assets down through the entire 17:00-22:30 entry
#: window of a session that genuinely ran. The day's whole record was the two
#: window rows written at 22:30, because the line that actually refused -
#: `if not session_manager.is_tradable(symbol): continue` - was a bare
#: `continue`. That is the comment in this file's own header coming true:
#: "being wrong in this direction writes off a tradeable evening".
#:
#: NOT ONE OF THESE DATES CAME FROM A HOLIDAY WEBSITE. Each is a day the
#: archive HAS candles for while this table called MCX shut, which is exactly
#: the standard `unlisted_sessions_from_archive` already applies to weekends:
#: a day with candles in it is a session that happened, and the tape cannot
#: be mistyped. From his own Kite history:
#:
#:     2026-03-03  Holi                  17:00-23:45
#:     2026-03-26  exchange holiday      17:00-23:15
#:     2026-03-31  exchange holiday      17:00-23:15
#:     2026-05-28  exchange holiday      17:00-23:15
#:     2026-06-26  exchange holiday      17:00-23:15
#:     2026-11-10  Diwali Balipratipada  17:00-23:30
#:
#: Only the last one cost anything. `no_trade_decisions` starts 2026-07-14
#: and `positions` 2026-07-15, so the other five are evidence about the
#: EXCHANGE, not about him.
#:
#: 2026-04-03 (Good Friday) and 2026-12-25 (Christmas) STAY SHUT. The archive
#: has no candles for either, and absent is not false: he was switched off on
#: one and the other has not happened yet. A guessed evening is the precise
#: error this file exists to prevent, so they wait for the tape - which is
#: now watched for both leagues, see `unlisted_sessions_by_segment`.
_MCX_EVENING_ON_EQUITY_HOLIDAY: set[dt.date] = {
    dt.date(2026, 3, 3),
    dt.date(2026, 3, 26),
    dt.date(2026, 3, 31),
    dt.date(2026, 4, 14),
    dt.date(2026, 5, 1),
    dt.date(2026, 5, 28),
    dt.date(2026, 6, 26),
    dt.date(2026, 9, 14),
    dt.date(2026, 10, 2),
    dt.date(2026, 10, 20),
    dt.date(2026, 11, 10),
    dt.date(2026, 11, 24),
}

#: SPECIAL SESSIONS: days the exchange TRADES that every ordinary rule in
#: this file would call shut. They exist, they are announced weeks ahead, and
#: they are the one case where a weekend is not a weekend.
#:
#: 2026-11-07 is why this table is here. The five senders had just been taught
#: to go quiet when the calendar says everything is closed, and the calendar
#: answered CLOSED for Sunday 2026-11-08 on the weekend rule alone, without
#: consulting any list. That is Diwali Muhurat trading. The gate shipped that
#: afternoon would have silenced the feed alarm, the login prompt, the morning
#: checklist and both reports THROUGH A LIVE SESSION - a silence far worse
#: than the nagging it replaced, because nagging is visible and silence is not.
#:
#: THE WINDOW IS PER SEGMENT AND IT IS NOT THE USUAL ONE. Muhurat is an
#: afternoon session, so MCX does NOT run its 17:00 evening here.
#:
#: NSE's window is the EQUITY F&O window, 14:20-15:40, because index options
#: are the entire tradable universe. Cash equities close at 15:30 (15:15 for
#: closing-auction stocks) and that difference is not Hokage's to care about.
_SPECIAL_SESSIONS: dict[dt.date, dict] = {
    dt.date(2026, 11, 8): {
        "name": "Diwali Muhurat trading (Samvat 2083)",
        "windows": {
            "NSE": (dt.time(14, 20), dt.time(15, 40)),   # equity F&O
            "MCX": (dt.time(14, 20), dt.time(15, 30)),
        },
        # The broker's own bulletin, which is the standard the 2026-10-20
        # MCX evening entry was held to. Press reports disagreed on the
        # close (15:30 vs 15:40) and on whether MCX ran at all; the bulletin
        # for HIS account is the one that decides.
        "source": "Zerodha bulletin 461711, 27 Oct 2026",
        # Worth knowing before reading a fill: F&O credits and 06 Nov
        # intraday equity profits are NOT in available funds during this
        # session, because settlement is shut.
        "settlement_holiday": True,
    },
}

#: How long before the cliff this file starts saying so. NSE publishes the
#: next year's holidays in December, so 75 days before 31 December is the
#: earliest the warning could be acted on - it starts nagging in the middle
#: of October and the circular arrives inside the window.
COVERAGE_WARNING_DAYS = 75

#: Where the dates come from, named in the warning so the fix needs no
#: memory. No underscores, brackets or asterisks in any warning text: these
#: go out over legacy Telegram Markdown, where one unpaired control
#: character used to eat the whole message.
COVERAGE_SOURCE = "the NSE circular at nseindia.com"


def covered_years() -> tuple[int, ...]:
    """The years whose holidays are actually entered, in order.

    A year with an EMPTY table is not in here. That is the fail-safe
    direction: a year half typed answers None like a year nobody touched,
    rather than calling Republic Day a normal session.
    """
    return tuple(sorted(y for y, table in _EQUITY_HOLIDAYS.items() if table))


def covers(day: dt.date) -> bool:
    """Whether this calendar has data for the year `day` falls in."""
    if not isinstance(day, dt.date):
        return False
    return bool(_EQUITY_HOLIDAYS.get(day.year))


def covered_until(today: dt.date | None = None) -> dt.date | None:
    """The last day covered by an unbroken run of years from `today`.

    UNBROKEN IS THE POINT. With 2026 and 2028 entered and 2027 missing, the
    answer is 2026-12-31 - a gap in the middle is a cliff like any other,
    and reporting the furthest year entered would hide it.

    None when this calendar does not cover `today` at all.
    """
    today = _today() if today is None else today
    if not covers(today):
        return None
    year = today.year
    while _EQUITY_HOLIDAYS.get(year + 1):
        year += 1
    return dt.date(year, 12, 31)


def days_of_coverage(today: dt.date | None = None) -> int | None:
    """Days until the data runs out. 0 on the last covered day.

    None when `today` itself is uncovered - already past the cliff, where
    "how many days left" has no answer and `coverage_warning` speaks
    instead.
    """
    today = _today() if today is None else today
    until = covered_until(today)
    return None if until is None else (until - today).days


def coverage_warning(today: dt.date | None = None) -> str | None:
    """The loud line, or None while there is nothing to say.

    THIS IS THE WHOLE POINT OF THE EXPIRY BEING KNOWN IN ADVANCE. It goes
    in the boot log and the 08:45 checklist, and it names the fix.
    """
    today = _today() if today is None else today
    years = covered_years()
    if not years:
        return ("The trading calendar has NO DATA AT ALL, so every holiday "
                "check answers unknown. Enter a year from "
                f"{COVERAGE_SOURCE} in the calendar file under "
                "src/hokage/memory/.")

    left = days_of_coverage(today)
    if left is None:
        # The last year covered BEFORE today, not the furthest year in the
        # table: with 2027 missing and 2028 entered, 2027 is still a cliff.
        earlier = [y for y in years if y < today.year]
        if not earlier:
            return ("The trading calendar does not cover today at all - it "
                    f"starts in {years[0]}, so every holiday check answers "
                    "unknown.")
        last = dt.date(earlier[-1], 12, 31)
        gone = (today - last).days
        return (f"The trading calendar EXPIRED {gone} day"
                f"{'' if gone == 1 else 's'} ago, on {last}. Hokage no "
                "longer knows what day it is: the 08:45 checklist will "
                "red-flag every Saturday, the blind-feed alarm will nag for "
                "a login on a holiday, both EOD reports will talk about a "
                f"market that never opened, and a holiday with an MCX "
                f"evening in it gets written off. Enter {today.year} from "
                f"{COVERAGE_SOURCE} in the calendar file under "
                "src/hokage/memory/.")

    if left > COVERAGE_WARNING_DAYS:
        return None
    when = (f"TODAY, {covered_until(today)}" if left == 0 else
            f"in {left} day{'' if left == 1 else 's'}, on "
            f"{covered_until(today)}")
    return (f"The trading calendar runs out {when}. After "
            f"that every holiday check answers unknown and six "
            "calendar-gated behaviours revert, starting with the 08:45 "
            f"checklist red-flagging every Saturday. Enter "
            f"{covered_until(today).year + 1} "
            f"from {COVERAGE_SOURCE} in the calendar file under "
            "src/hokage/memory/.")


def coverage_problems() -> list[str]:
    """Ways the tables above contradict each other. [] when they agree.

    A HALF-TYPED YEAR IS SAFE BUT SILENT, and silent is what this file
    exists to stop. Read at boot and asserted in the suite.
    """
    out = []
    for year, table in sorted(_EQUITY_HOLIDAYS.items()):
        if not table:
            out.append(f"{year} is listed with no holidays in it, so it is "
                       f"NOT covered - every {year} date answers unknown")
            continue
        wrong = sorted(d for d in table if d.year != year)
        if wrong:
            # isoformat, not repr: this line goes to Telegram, where
            # "datetime.date(2028, 1, 26)" says nothing to a reader.
            out.append(f"{year}'s table contains "
                       f"{', '.join(d.isoformat() for d in wrong)}, which "
                       f"are not {year} dates and will never be found")
    for day in sorted(_MCX_EVENING_ON_EQUITY_HOLIDAY):
        if day not in _EQUITY_HOLIDAYS.get(day.year, {}):
            out.append(f"{day} is listed as an MCX evening but is not an "
                       f"equity holiday, so the evening is unreachable")
    for day in sorted(_SPECIAL_SESSIONS):
        if not covers(day):
            out.append(f"{day} is a special session in a year this calendar "
                       f"does not cover, so it answers unknown and every "
                       f"calendar-gated sender goes silent through it")
    return out


def _today() -> dt.date:
    """Today in IST, which is the only timezone the exchange has.

    Deliberately not `session_manager.KolkataTime` - that module imports
    this one.
    """
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()


def session_kind(day: dt.date, segment: str = "NSE") -> str | None:
    """FULL, EVENING, CLOSED, or None when this calendar cannot say.

    `segment` is "NSE" (equities and index options) or "MCX".
    """
    if not isinstance(day, dt.date):
        return None
    if not covers(day):
        return None            # outside the data, not "normal"

    # BEFORE the weekend rule, which is the whole point: a Muhurat session on
    # a Sunday is a trading day, and asking "is it Saturday or Sunday" first
    # is how a live session reads as closed.
    special = _SPECIAL_SESSIONS.get(day)
    if special is not None:
        window = special["windows"].get(segment.upper())
        return MUHURAT if window else CLOSED

    if day.weekday() >= 5:
        return CLOSED          # exchange rule, no list needed
    if day not in _EQUITY_HOLIDAYS[day.year]:
        return FULL

    if segment.upper() == "MCX":
        return EVENING if day in _MCX_EVENING_ON_EQUITY_HOLIDAY else CLOSED
    return CLOSED


def holiday_name(day: dt.date) -> str | None:
    if not isinstance(day, dt.date):
        return None
    return _EQUITY_HOLIDAYS.get(day.year, {}).get(day)


def holidays(year: int | None = None) -> dict[dt.date, str]:
    """Every entered holiday, or one year's. A copy, not the table.

    THE PUBLIC WAY IN. Three tests used to read the module's private dict
    and broke the day it was keyed by year; a reader that wants the dates
    should not have to know the shape of the storage.
    """
    if year is not None:
        return dict(_EQUITY_HOLIDAYS.get(year, {}))
    merged: dict[dt.date, str] = {}
    for table in _EQUITY_HOLIDAYS.values():
        merged.update(table)
    return merged


def anything_trades(day: dt.date) -> bool | None:
    """True when ANY segment trades. None when unknown."""
    kinds = [session_kind(day, s) for s in ("NSE", "MCX")]
    if any(k is None for k in kinds):
        return None
    return any(k in (FULL, EVENING, MUHURAT) for k in kinds)


def nothing_trades(day: dt.date) -> bool:
    """True ONLY when this calendar positively says every segment is shut.

    THE ONE PLACE THAT COMPARISON IS ALLOWED TO LIVE. `anything_trades`
    answers None for a date outside the data, and the difference between

        if anything_trades(day) is False:      # correct - unknown alarms
        if not anything_trades(day):           # silences on None

    is one word and a silent alarm. On 2026-11-07 four separate senders each
    needed this question - the feed probe, the watchdog's staleness window,
    the 08:45 morning checklist and the 09:00 login confirmation - and four
    copies of that comparison is four chances to write the second one.

    Callers that want to SUPPRESS something ask this. Nothing else should
    compare `anything_trades` to a boolean.
    """
    return anything_trades(day) is False


def segment_shut(day: dt.date, segment: str) -> bool:
    """True ONLY when this calendar positively says THIS segment is shut.

    THE SECOND PLACE THAT COMPARISON LIVES, and the only one allowed to ask
    about one league on its own. `nothing_trades` is the right question for a
    whole-system alarm; it is the WRONG question for a per-league report.

    2026-10-20, Dussehra: equities CLOSED all day, MCX trading from 17:00. So
    `nothing_trades` is False and the 15:35 equity report would still have
    said "no trades today" about a market that never opened, while the 23:35
    MCX report must fire, because MCX genuinely ran.

    Unknown is not shut, exactly as in `nothing_trades`: outside the data
    every report keeps sending. An unmaintained calendar must go back to
    being noisy, never to being quiet.
    """
    return session_kind(day, segment) == CLOSED


def special_session(day: dt.date) -> dict | None:
    """The special-session record for this day, or None.

    Callers that need the WINDOW rather than the verdict ask this - the
    watchdog's staleness window and the engine's own session status both do.
    """
    if not isinstance(day, dt.date):
        return None
    return _SPECIAL_SESSIONS.get(day)


def session_window(day: dt.date, segment: str) -> tuple[dt.time, dt.time] | None:
    """When this segment actually trades, for a day whose hours are not the
    usual ones. None means "the ordinary hours, or nothing" - it is NOT a
    statement that the segment is shut, so ask `segment_shut` for that.

    Only special sessions answer today. The ordinary 09:15-15:30 and the MCX
    evening live in the engine's own session manager, and duplicating them
    here would create a third calendar to disagree with the other two.
    """
    special = _SPECIAL_SESSIONS.get(day) if isinstance(day, dt.date) else None
    if special is None:
        return None
    return special["windows"].get(segment.upper())


def session_span(day: dt.date) -> tuple[dt.time, dt.time] | None:
    """The widest window any segment trades on a special-session day.

    For an alarm that only needs to know "should a quote be arriving right
    now" rather than which league it belongs to. None means this day has no
    special hours, which is NOT a statement that it is shut.
    """
    special = _SPECIAL_SESSIONS.get(day) if isinstance(day, dt.date) else None
    if not special:
        return None
    windows = [w for w in special["windows"].values() if w]
    if not windows:
        return None
    return min(w[0] for w in windows), max(w[1] for w in windows)


def describe(day: dt.date) -> str:
    """One line for a log or an alert."""
    nse = session_kind(day, "NSE")
    mcx = session_kind(day, "MCX")
    if nse is None or mcx is None:
        years = covered_years()
        covered = ", ".join(str(y) for y in years) if years else "no year"
        return (f"{day}: outside this calendar — unknown, which is not the "
                f"same as open. Entered: {covered}; the rest comes from "
                f"{COVERAGE_SOURCE}.")
    if nse == FULL:
        return f"{day}: normal session"

    special = _SPECIAL_SESSIONS.get(day)
    if special is not None:
        parts = []
        for segment in ("NSE", "MCX"):
            window = special["windows"].get(segment)
            if window:
                parts.append(f"{segment} {window[0].strftime('%H:%M')}-"
                             f"{window[1].strftime('%H:%M')}")
        hours = ", ".join(parts) if parts else "no segment trading"
        return f"{day}: {special['name']} — SPECIAL SESSION, {hours}"

    name = holiday_name(day) or "weekend"
    if mcx == EVENING:
        return (f"{day}: {name} — equities CLOSED, MCX evening session from "
                f"{EVENING_SESSION_START.strftime('%H:%M')}")
    return f"{day}: {name} — everything closed"


def unlisted_sessions_from_archive(symbol: str = "NIFTY",
                                   segment: str = "NSE") -> list[dt.date]:
    """Days the archive has candles for that this file calls closed.

    THE OTHER HALF OF THE CROSS-CHECK, and the only part of this file that can
    notice its own gap. `confirmed_holidays_from_archive` catches a day listed
    as open that did not trade; this catches the dangerous inverse - a day that
    TRADED while every rule here called it shut, which is exactly what Diwali
    Muhurat trading is and exactly the state in which five senders go silent
    through a live session.

    It cannot be fooled and it cannot be mistyped: a day with candles in it is
    a session that happened. It also cannot anticipate - it speaks only after
    the tape exists - so it is a backstop for an unmaintained table, not a
    substitute for entering the dates.

    IT USED TO LOOK ONLY AT WEEKENDS, AND ONLY AT NIFTY. Both halves of that
    were blind to the same bug. On 2026-11-10, a WEEKDAY equity holiday, MCX
    ran a full evening session that this table called CLOSED; the day was not
    a weekend, so the old test skipped it, and the probe symbol was NIFTY,
    which has no MCX candles to disagree with. Six such evenings had stacked
    up unnoticed since March. The question is not "was it a weekend" but
    "does this file positively call it shut", which is `session_kind`.

    THE WEEKEND RULE IS KEPT SEPARATELY ON PURPOSE. `session_kind` answers
    None outside the entered years, so asking it alone would switch this
    backstop off the moment the table runs out - 2026-12-31, 51 days from
    writing - which is precisely when a backstop is needed. An uncovered
    weekend with candles in it is still a session that happened.

    Returns [] when the archive is absent: missing data, never an assertion.
    """
    path = brain_root() / "candles.db"
    if not path.exists():
        return []
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT substr(ts,1,10) FROM candles WHERE symbol=?",
            (symbol,)).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()

    out = []
    for (stamp,) in rows:
        try:
            day = dt.date.fromisoformat(stamp)
        except ValueError:
            continue
        kind = session_kind(day, segment)
        if kind == CLOSED:
            # Positively shut for THIS segment, and candles exist anyway:
            # a weekend, or a holiday whose evening session is missing.
            out.append(day)
        elif kind is None and day.weekday() >= 5 and day not in _SPECIAL_SESSIONS:
            # Outside the entered years the exchange's weekend rule still
            # holds without any list, so the backstop keeps working after
            # this table expires.
            out.append(day)
    return sorted(out)


#: Which archived symbol speaks for which segment. More than one each,
#: because a segment's probe must not depend on one symbol being present:
#: NIFTY has no MCX candles and GOLDM has no index candles, so a single
#: default probe is blind to the other league by construction.
_SEGMENT_PROBES: dict[str, tuple[str, ...]] = {
    "NSE": ("NIFTY", "BANKNIFTY", "SENSEX"),
    "MCX": ("GOLDM", "CRUDEOIL", "NATURALGAS", "SILVERM"),
}


def unlisted_sessions_by_segment() -> dict[str, list[dt.date]]:
    """Every segment's traded-but-unlisted days, keyed by segment.

    WHAT BOOT ASKS, because asking about one league is how the other one's
    missing sessions stay missing. `unlisted_sessions_from_archive()` on its
    defaults is an NSE question, and for six months it was the only question
    anyone asked - while MCX quietly accumulated six evenings this file
    called shut (see `_MCX_EVENING_ON_EQUITY_HOLIDAY`).

    A parked asset is still probed. Parking stops the money, not the archive,
    and the tape is what makes the answer trustworthy.

    Segments with nothing to report are absent rather than empty, so a caller
    can treat a truthy result as "there is something to say".
    """
    out: dict[str, list[dt.date]] = {}
    for segment, symbols in _SEGMENT_PROBES.items():
        days: set[dt.date] = set()
        for symbol in symbols:
            days.update(unlisted_sessions_from_archive(symbol, segment))
        if days:
            out[segment] = sorted(days)
    return out


def confirmed_holidays_from_archive(symbol: str = "NIFTY") -> list[dt.date]:
    """Weekdays inside the archive's span that produced no candles.

    THE CROSS-CHECK, and the only reason the hand-entered list above is
    trustworthy. A weekday the exchange did not trade leaves a hole in the
    tape, and the tape cannot be mistyped. Returns [] when the archive is
    absent — missing data, never an assertion that there were no holidays.
    """
    path = brain_root() / "candles.db"
    if not path.exists():
        return []
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT substr(ts,1,10) FROM candles WHERE symbol=?",
            (symbol,)).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    if not rows:
        return []

    traded = {dt.date.fromisoformat(r[0]) for r in rows}
    first, last = min(traded), max(traded)
    out = []
    day = first
    while day <= last:
        if day.weekday() < 5 and day not in traded:
            out.append(day)
        day += dt.timedelta(days=1)
    return out


# =====================================================================
# WHEN THE ORDINARY SESSION ENDS, WHICH FOR MCX IS NOT A CONSTANT
# =====================================================================
#
# Found 2026-12-07, reading the exit of a GOLDM put that was squared off at
# 23:15:19 IST. Four production files held the MCX close as the literal
# 23:30. MCX's own Market Operations page says otherwise, verbatim:
#
#     "Monday to Friday: 09:00 A.M. to 11:30 P.M. (up to 11:55 P.M. on
#     account of day light savings typically between every November and
#     March of the following year) ... Bullions, Metals and Energy products
#     are available up to 11:30 pm / 11.55 PM"
#
# The extension tracks the US clock: when the United States leaves daylight
# saving in November its session falls later in IST, so MCX pushes its close
# out to 23:55 and pulls it back in March.
#
# HOKAGE'S OWN TAPE CONFIRMS IT, which is the only reason to trust any of
# this. Last fifteen-minute candle of each MCX evening in candles.db:
#
#     Feb 2026 - 8 Mar 2026     23:45
#     9 Mar 2026 - 1 Nov 2026   23:15      168 days
#     from 2 Nov 2026           23:45      24 of 26 days
#
# The two transitions land on the two published revisions (circular 068/2026
# effective 9 March 2026; the November revision effective 2 November 2026).
# A 23:45 bar is the quarter-hour beginning 23:45, so it exists only if the
# session ran past 23:45 - which the 23:30 constant says is impossible.
#
# WHAT THE WRONG CONSTANT COST, measured the same evening:
#
#   - 3,036 of 3,404 MCX rows in the option archive since 2 November (89.2%)
#     were captured at 23:40 and stamped as the day's SETTLED CLOSE. They
#     were mid-session marks. That corpus is what the labs measure edge on.
#   - The in-process chain recorder stopped reading MCX at 23:30, throwing
#     away the last 25 minutes of every evening's tape.
#   - session_manager reported CLOSED from 23:30 while the exchange was open.
#   - The watchdog stopped expecting quotes at 23:30, so a feed that died in
#     the live 23:30-23:55 window raised no alarm.
#   - The MCX end-of-day report fires at 23:35 titled "how today went",
#     twenty minutes before the day ends. That is the same defect fixed for
#     the index league in 204ea1c, in the other league, and the comment
#     written there asserting "MCX trades until 23:30" was itself wrong.
#
# AND IT FLIPS TWICE A YEAR WITH NOTHING ERRORING - the shape recorded in
# a-handled-none-reverts-six-fixes. Correct in October, wrong in November,
# correct again in March, and no exception anywhere.

#: The base close, and the only value used outside an entered window.
MCX_BASE_CLOSE = dt.time(23, 30)

#: The extended close during the US standard-time months.
MCX_EXTENDED_CLOSE = dt.time(23, 55)

#: Windows in which the extended close applies, as (first day, last day)
#: inclusive. ENTERED FROM A PUBLISHED SOURCE, NEVER DERIVED. The start is
#: the revision's effective date; the end is NOT published in advance, so it
#: is set to the conservative date described below and must be replaced from
#: the circular that actually reverts the hours.
#:
#: WHY THE END IS DELIBERATELY EARLY. Believing the market is OPEN when it
#: is shut is the dangerous direction: a square-off derived from a close that
#: has already passed sits waiting for quotes that never come, which is the
#: precise hazard _square_off_time was written to prevent on 2026-11-08. So
#: this window ends on 1 March 2027, before any plausible reversion. From
#: that date Hokage falls back to 23:30 and loses the last 25 minutes of the
#: evening until the circular is entered - the cheap failure, not the
#: expensive one.
MCX_EXTENDED_CLOSE_WINDOWS: tuple[tuple[dt.date, dt.date], ...] = (
    (dt.date(2026, 11, 2), dt.date(2027, 3, 1)),
)

#: Where the hours come from, named in the warning so the fix needs no
#: memory. Same no-underscores-or-brackets rule as COVERAGE_SOURCE: this
#: text goes out over legacy Telegram Markdown.
MCX_HOURS_SOURCE = ("the MCX trading-hours circular at mcxindia.com, "
                    "Circulars then Trading and Surveillance")

#: The ordinary index close. Unlike MCX this one really is a constant.
EQUITY_CLOSE = dt.time(15, 30)


def ordinary_session_end(day: dt.date, segment: str) -> dt.time:
    """When this segment's ORDINARY session ends on `day`.

    "Ordinary" means the normal published hours. A special session overrides
    it and is answered by `session_window`, which callers should still ask
    first; this function has no opinion about holidays and will happily give
    the ordinary close for a day the market was shut, because that is what
    its callers need to label and bound a snapshot.

    THE DATE IS NOT OPTIONAL. Taking the answer from a wall clock is how the
    seasonal part of this gets lost again: the caller always knows which
    day's session it is asking about, and two readers disagreeing about that
    day is the whole defect. Passing None falls back to today and is kept
    only for the alarm paths that genuinely mean "right now".
    """
    seg = (segment or "").upper()
    if seg != "MCX":
        return EQUITY_CLOSE
    if not isinstance(day, dt.date):
        return MCX_BASE_CLOSE
    for first, last in MCX_EXTENDED_CLOSE_WINDOWS:
        if first <= day <= last:
            return MCX_EXTENDED_CLOSE
    return MCX_BASE_CLOSE


def mcx_hours_covered_until() -> dt.date | None:
    """The last day an entered extended window covers, or None if none does.

    None is the honest answer when the table holds nothing for the current
    season, and it means Hokage is using the conservative 23:30.
    """
    today = _today()
    for first, last in MCX_EXTENDED_CLOSE_WINDOWS:
        if first <= today <= last:
            return last
    return None


def mcx_hours_warning(today: dt.date | None = None) -> str | None:
    """The loud line about the MCX hours table, or None when it is fine.

    Mirrors `coverage_warning`: it fires from COVERAGE_WARNING_DAYS out, in
    the boot log and the morning checklist, and it names the fix. Without
    it the window lapses in March and Hokage silently goes back to leaving
    the last 25 minutes of every evening on the table.
    """
    today = _today() if today is None else today

    inside = None
    for first, last in MCX_EXTENDED_CLOSE_WINDOWS:
        if first <= today <= last:
            inside = last
            break

    if inside is None:
        # Not in a window. That is correct for roughly March to November and
        # needs no warning; it is only worth saying when a window has just
        # run out underneath us.
        for first, last in MCX_EXTENDED_CLOSE_WINDOWS:
            gone = (today - last).days
            if 0 < gone <= COVERAGE_WARNING_DAYS:
                return (f"The MCX extended-hours window ENDED {gone} day"
                        f"{'' if gone == 1 else 's'} ago, on {last}, so "
                        "Hokage is now treating 23:30 as the MCX close. If "
                        "the exchange is still running to 23:55 he is "
                        "squaring off early, recording no tape after 23:30 "
                        "and labelling a mid-session snapshot as the day's "
                        f"close. Enter the current hours from "
                        f"{MCX_HOURS_SOURCE} in the calendar file under "
                        "src/hokage/memory/.")
        return None

    left = (inside - today).days
    if left > COVERAGE_WARNING_DAYS:
        return None
    when = f"TODAY, {inside}" if left == 0 else (
        f"in {left} day{'' if left == 1 else 's'}, on {inside}")
    return (f"The MCX extended-hours window runs out {when}. After that "
            "Hokage falls back to a 23:30 close, which is the safe "
            "direction but costs the last 25 minutes of every evening "
            f"while the exchange is still open. Enter the next window from "
            f"{MCX_HOURS_SOURCE} in the calendar file under "
            "src/hokage/memory/.")
