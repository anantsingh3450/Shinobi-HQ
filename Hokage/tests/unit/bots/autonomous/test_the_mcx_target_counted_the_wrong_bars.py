"""A fifteen-minute ATR divided into five-minute bars, found and corrected.

`_adaptive_premium_target` sizes the target from `atr * sqrt(bars_left)`. The
ATR is a FIFTEEN-minute ATR - every intraday fetch in the live path asks for
`CandleInterval.FIFTEEN_MINUTES` and this bot never requests five-minute
candles - but the runway to the square-off was counted in five-minute bars on
MCX. So `sqrt(bars_left)` was sqrt(3) too large and every MCX target sat
further out than its own formula intended. The index branch was always right,
and `_INTRADAY_LOOKBACK_DAYS` had the number next door the whole time: "58
[bars] on MCX" is 870 minutes over 15.

MEASURED FIRST, by replaying all 35 recorded MCX targets in `position_marks`
against the real 14-period ATR rebuilt at each instant:

    20 of 35 targets would move - EVERY ONE of them NATURALGAS or SILVERM,
    where the premium is small next to atr x sqrt(bars) so the adaptive term
    beats the 1.5x-risk floor. Widest: gas 26NOV315CE, 2026-11-13,
    +17.4% -> +10.0%.

    0 of 14 GOLDM targets move. On gold the FLOOR bound every single time, so
    the only live MCX asset never saw this bug.

THE PRICE WAS PUT TO HIM BEFORE IT WAS PAID, because the ledger says the
correction is not free. exit_lab: TARGET HIT is 35 of 137 exits and +96,616
net, the most profitable mechanism in the book, and MCX target rates (GOLDM
21%, gas 24%, crude 27%, silver 37%) are HIGHER than the index ones (SENSEX
14%, BANKNIFTY 20%, NIFTY 25%) - the MCX target was reachable, not unreachable.
The NATURALGAS 280 CE of 2026-11-06 is the one MCX trade whose target fired at
a level the adaptive term set rather than the floor:

    target as it ran    16.77    sold at 16.65 for +2,625
    target corrected    15.83    would have fired at about +1,600

- 1,025 less, on the single trade in the book that can speak to it. A nearer
target takes profit sooner: more hits, each smaller, and which way that lands
on NET is still unmeasured.

CORRECTED 2026-12-09 ON HIS WORD, with that number in front of him. It is inert
on today's book - gas parked 2026-11-14, silver on cost, gold floor-bound,
index unchanged - so the first trade it touches is the first gas or silver
trade after an unpark. RE-MEASURE IT THERE. Nothing here says the correction
earns more, only that the formula now computes what it says.

These tests pin the corrected value AND the cost, so neither can be quietly
reverted and nobody has to rediscover the 1,025.
"""
from __future__ import annotations

import ast
import datetime as dt
import math
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[4]
BOT = ROOT / "src" / "bots" / "autonomous" / "autonomous_bot.py"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

#: Real entries, with ATR and spot rebuilt from the tape at that instant
#: rather than read off a report. The first draft of this file used the
#: printed `atr 1` for the gas row - it is 1.414286 - and the expected target
#: then missed by five points of premium. A fixture copied from a display
#: format is not the number the system saw.
#: GOLDM26DEC129000PE, 2026-12-07 17:31.
GOLDM = dict(premium=4026.0, atr=329.071429, spot=128_650.0,
             sid="strat-sessionshift-mcx-v1", under="GOLDM")
#: NATURALGAS26NOV315CE, 2026-11-13 11:46 - the widest gap in the ledger.
GAS = dict(premium=13.0, atr=1.414286, spot=311.90,
           sid="strat-rangefade-mcx-v1", under="NATURALGAS")
#: NATURALGAS 280 CE, 2026-11-06 10:31 - the only MCX target that ever fired
#: at a level the adaptive term set. From the log, via
#: test_the_announced_target_is_the_real_one.
FIRED = dict(premium=14.55, atr=1.307142857142862, spot=279.40,
             sid="strat-rangefade-mcx-v1", under="NATURALGAS")


def _bot():
    from bots.autonomous.autonomous_bot import AutonomousTradingBot

    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    bot._now_ist = lambda: dt.datetime.now(IST)
    return bot


def _target(bot, cell, when, is_mcx=True):
    return bot._adaptive_premium_target(
        entry_premium=cell["premium"], entry_und_price=cell["spot"],
        entry_und_atr=cell["atr"], strategy_id=cell["sid"],
        underlying=cell["under"], is_mcx=is_mcx, now_ist=when)


def _with_bar_minutes(bot, cell, when, minutes, is_mcx=True):
    """The same formula at a different bar length, spelled out so the
    comparisons below read against something visible rather than git history.
    Floor and cap come from production's own constants."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

    close_h, close_m = bot._square_off_time(is_mcx, when.date())
    left = (close_h - when.hour) * 60 + (close_m - when.minute)
    raw = cell["premium"] + (Bot._OPTION_TARGET_MOVE_FRACTION
                             * Bot._OPTION_TARGET_ATM_DELTA
                             * cell["atr"] * math.sqrt(max(0.0, left / minutes)))
    min_pct = bot._risk_pct_for(
        cell["premium"], cell["spot"], cell["atr"], cell["sid"], cell["under"]
    ) * Bot._OPTION_MIN_REWARD_RISK
    return min(max(raw, cell["premium"] * (1.0 + min_pct)),
               cell["premium"] * (1.0 + max(Bot._OPTION_TARGET_MAX_PCT,
                                            min_pct)))


# ================================================= the defect, pinned on purpose
def test_one_bar_is_fifteen_minutes_on_both_venues():
    """The correction itself. Both venues are read on fifteen-minute candles,
    so both count the runway in fifteen-minute bars."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

    bot = _bot()
    assert bot._target_bar_minutes(True) == 15
    assert bot._target_bar_minutes(False) == 15
    assert bot._target_bar_minutes(True) == Bot._CANDLE_INTERVAL_MINUTES


def test_the_bar_length_does_not_branch_on_the_venue():
    """It did, and that was the whole bug. AST, so the docstring's own
    `5 if is_mcx else 15` cannot satisfy or trip this."""
    tree = ast.parse(BOT.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
              and n.name == "_target_bar_minutes")
    assert not [n for n in ast.walk(fn) if isinstance(n, ast.If)], \
        "the bar length branches again"
    assert not [n for n in ast.walk(fn) if isinstance(n, ast.Constant)
                and n.value == 5], "the five is back"


def test_the_mcx_runway_is_a_third_of_what_it_was():
    """The consequence as arithmetic rather than as a target: GOLDM filled at
    17:15 against a 23:40 square-off has 385 minutes left, which is 77 bars at
    five minutes and 25.67 at fifteen."""
    bot = _bot()
    left = 385
    assert left / bot._target_bar_minutes(True) < left / 5.0
    assert abs(left / bot._target_bar_minutes(True) - 25.666666) < 1e-5


def test_the_target_reads_the_bar_size_from_that_one_method():
    """Single-sited, so the fix is one line. AST, so the docstring's own
    `5 if is_mcx else 15` cannot satisfy this - the comment rail that fired on
    the comment explaining the trap it guarded, four times on 2026-11-09."""
    tree = ast.parse(BOT.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
              and n.name == "_adaptive_premium_target")
    assigns = [n for n in ast.walk(fn) if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "bar_minutes"
                       for t in n.targets)]
    assert len(assigns) == 1, assigns
    called = {n.func.attr for n in ast.walk(assigns[0].value)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "_target_bar_minutes" in called, ast.dump(assigns[0].value)


def test_the_measurement_lives_with_the_method():
    """A number in a commit message is a number nobody reads twice. The figures
    that decided this must be in the docstring of the method that changed, so
    the next reader sees the price that was paid."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

    doc = Bot._target_bar_minutes.__doc__ or ""
    assert "20 of 35" in doc
    assert "0 of 14 GOLDM" in doc
    assert "1,025" in doc
    assert "_CANDLE_INTERVAL_MINUTES" in doc
    assert "UNMEASURED" in doc, "the open question must stay stated"


# ================================================= what the constant is for
def test_the_candle_length_matches_every_intraday_fetch():
    """THE LOOP-CLOSER. `_CANDLE_INTERVAL_MINUTES` is only true because every
    intraday fetch asks for fifteen-minute candles. If one is ever switched,
    this fails rather than letting the ATR and the runway drift apart again."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

    tree = ast.parse(BOT.read_text(encoding="utf-8"))
    intervals = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "interval" \
                and isinstance(node.value, ast.Attribute):
            intervals.add(node.value.attr)
    assert intervals, "no interval= keyword found; did the fetches move?"
    assert {i for i in intervals if i != "ONE_DAY"} == {"FIFTEEN_MINUTES"}, \
        sorted(intervals)
    assert Bot._CANDLE_INTERVAL_MINUTES == 15


# ================================================= what correcting it would do
def test_no_gold_target_moved():
    """0 of 14 in the ledger, and here the mechanism: the floor binds across
    the whole evening, so gold never reaches the adaptive term at all. This is
    why the correction is inert on the live book."""
    bot = _bot()
    for hour in (17, 18, 19, 20, 22, 23):
        when = dt.datetime(2026, 12, 7, hour, 31, tzinfo=IST)
        assert abs(_target(bot, GOLDM, when)
                   - _with_bar_minutes(bot, GOLDM, when, 5)) < 1e-9, hour


def test_the_gold_target_is_the_floor_not_the_adaptive_term():
    """The reason for the test above, as the mechanism rather than the result,
    so a change that made them agree for some other reason still shows up."""
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

    bot = _bot()
    when = dt.datetime(2026, 12, 7, 17, 31, tzinfo=IST)
    floor = bot._risk_pct_for(
        GOLDM["premium"], GOLDM["spot"], GOLDM["atr"], GOLDM["sid"],
        GOLDM["under"]) * Bot._OPTION_MIN_REWARD_RISK
    got = _target(bot, GOLDM, when) / GOLDM["premium"] - 1.0
    assert abs(got - floor) < 1e-9, (got, floor)
    assert 0.16 < got < 0.17, got            # +16.5%, as the ledger recorded


def test_the_gas_target_moved_nearer():
    """The widest row in the replay: +17.4% under five-minute bars, +10.0%
    now. Both pinned, so a revert is visible from this file alone."""
    bot = _bot()
    when = dt.datetime(2026, 11, 13, 11, 46, tzinfo=IST)
    now = _target(bot, GAS, when) / GAS["premium"] - 1.0
    before = _with_bar_minutes(bot, GAS, when, 5) / GAS["premium"] - 1.0
    assert 0.09 < now < 0.11, now
    assert 0.16 < before < 0.19, before


def test_the_price_of_the_correction_stays_on_the_record():
    """WHAT HE AGREED TO. 1250 units of gas, sold at 16.65 for +2,625; the
    corrected target sits below that and below the dead 10% number, so the same
    trade would have fired earlier and for about 1,025 less.

    This is the one MCX trade in the ledger whose target fired at a level the
    adaptive term set rather than the floor, so it is the only direct evidence
    either way - and it points against the correction. Kept as a test so the
    figure is not something anyone has to rediscover."""
    bot = _bot()
    when = dt.datetime(2026, 11, 6, 10, 31, 43, tzinfo=IST)
    now = _target(bot, FIRED, when)
    before = _with_bar_minutes(bot, FIRED, when, 5)
    assert before > 16.65 > now, (before, now)
    assert now < FIRED["premium"] * 1.10, now
    lost = 2625 - (now - FIRED["premium"]) * 1250
    assert 900 < lost < 1150, lost


def test_the_correction_never_pushed_a_target_further_out():
    """The direction, across the whole MCX session rather than at one
    convenient hour: nearer or equal, never further. A target that moved OUT
    would mean the arithmetic went the wrong way."""
    bot = _bot()
    for cell in (GOLDM, GAS, FIRED):
        for hour in range(9, 24):
            when = dt.datetime(2026, 12, 9, hour, 15, tzinfo=IST)
            assert _target(bot, cell, when) \
                <= _with_bar_minutes(bot, cell, when, 5) + 1e-9, \
                (cell["under"], hour)


# ================================================= the lab has no second copy
def test_the_sweep_lab_asks_production_for_the_bar_size():
    import sweep_lab

    src = (ROOT / "tools" / "research" / "sweep_lab.py").read_text(
        encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_bars_left")
    called = {n.func.attr for n in ast.walk(fn)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "_target_bar_minutes" in called, sorted(called)
    nums = {n.value for n in ast.walk(fn)
            if isinstance(n, ast.Constant) and isinstance(n.value, int)}
    assert 5 not in nums and 15 not in nums, nums


def test_the_lab_and_the_engine_agree_on_the_runway():
    """The point of asking rather than copying: these cannot drift."""
    import sweep_lab
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

    bot = _bot()
    for symbol, is_mcx, when in (
            ("GOLDM", True, dt.datetime(2026, 12, 9, 17, 15)),
            ("NIFTY", False, dt.datetime(2026, 12, 9, 13, 15))):
        close_h, close_m = Bot._square_off_time(Bot, is_mcx, when.date())
        left = (close_h - when.hour) * 60 + (close_m - when.minute)
        want = left / bot._target_bar_minutes(is_mcx)
        assert abs(sweep_lab._bars_left(when, symbol) - want) < 1e-9, symbol


# ================================================= nothing else moved
def test_no_geometry_constant_moved():
    from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot

    assert Bot._OPTION_TARGET_MOVE_FRACTION == 0.30
    assert Bot._OPTION_TARGET_ATM_DELTA == 0.45
    assert Bot._OPTION_MIN_REWARD_RISK == 1.5
    assert Bot._OPTION_TARGET_MAX_PCT == 0.60
    assert Bot._OPTION_THESIS_ATR_MULT == 1.25


def test_the_gold_stop_is_still_three_atr():
    bot = _bot()
    assert bot._thesis_atr_mult_for("strat-sessionshift-mcx-v1", "GOLDM") == 3.0
