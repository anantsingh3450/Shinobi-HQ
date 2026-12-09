"""The nightly Telegram note: what each contract did AFTER he sold it.

Commander-asked 2026-12-09, in his words: "at day end hokage should info me
through telegram about the post exit results - exit cost us / exit saved us /
no difference - for each trade differently - total money and in percentage
too".

The measurement already existed and he had never seen it: `post_exit_lab` is
a command line tool nobody runs. That is the same failure as the mirror
experiment, which ran correctly for eleven days and told him nothing because
no one ever read the archive.

WHAT THESE TESTS PIN:

  1. ONE DEFINITION OF THE VERDICT. "EXIT COST US" is decided in
     `hokage.memory.exit_verdict` and nowhere else. A copy inside a report
     is free to drift from the one the research is built on - four files
     each holding their own MCX close is how the square-off disagreed with
     the real bell for a week.
  2. THE HOUR IS ASKED FOR. The send fires after the last square-off of the
     day, taken from `_square_off_time`. A written-down 23:50 is wrong on
     every special session.
  3. IT NAMES WHAT IT CANNOT SEE. An exit with no quotes, an exit whose
     window is still open, and an exit missing from the corpus are three
     different silences, each of which reads as "the exits were fine".
  4. THE PERCENTAGE HAS A DENOMINATOR, printed. A total percent against
     nothing is a number he cannot check.
  5. IT NAMES THE INSTRUMENT PROPERLY. This report's older sibling called
     GOLDM "Goldm" on nearly every trade it ever described.
"""
from __future__ import annotations

import ast
import datetime as dt
import inspect
import pathlib

import pytest

from bots.autonomous.autonomous_bot import AutonomousTradingBot as Bot
from bots.autonomous.plain_report import build_post_exit_report
from hokage.memory import exit_verdict


def _row(contract="GOLDM26DEC126000PE", exit_price=3952.0, qty=10.0,
         marks=(), target=None, stop=None, reason="TRAIL_LOCK",
         follow_until="2026-12-09T12:00:00+00:00"):
    return {
        "position_id": f"dec-{contract}", "contract": contract,
        "underlying": "GOLDM", "strategy_id": "strat-sessionshift-mcx-v1",
        "quantity": qty, "entry_price": exit_price, "exit_price": exit_price,
        "exit_reason": reason, "target_price": target, "stop_price": stop,
        "peak_price": None, "gross_pnl": None, "charges": None,
        "exited_at": "2026-12-09T10:00:00+00:00",
        "follow_until": follow_until,
        "observations": [{"captured_at": f"t{i}", "last_price": p,
                          "bid": None, "ask": None}
                         for i, p in enumerate(marks)],
    }


# ============================================ one definition of the verdict
def test_the_report_does_not_decide_the_verdict_itself():
    """GUARD 1. It asks `exit_verdict`; it does not re-implement it."""
    src = inspect.getsource(build_post_exit_report)
    assert "from hokage.memory.exit_verdict import" in src
    for own in ("MATERIAL_PCT =", "high >= float(target)", "max(prices)"):
        assert own not in src, f"the report is re-deriving the verdict: {own}"


def test_the_research_lab_and_the_report_share_one_definition():
    """A second "EXIT COST US" would be free to drift from the measurements."""
    root = next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    lab = (root / "tools" / "research"
           / "post_exit_lab.py").read_text(encoding="utf-8")
    assert "judge = exit_verdict.judge" in lab
    assert "def judge(row: dict)" not in lab, "the lab kept its own copy"


# ================================================ the three verdicts, each
def test_each_trade_gets_its_own_verdict_line():
    """His words: "for each trade differently"."""
    rows = [
        _row("GOLDM26DEC126000PE", 100.0, 10.0, marks=(120.0,)),
        _row("NATURALGAS26DEC310CE", 100.0, 1250.0, marks=(70.0,)),
        _row("SENSEX26D0384500CE", 100.0, 20.0, marks=(100.1,)),
    ]
    text = build_post_exit_report(rows, "Wed, 09 Dec 2026")
    assert text.count("EXIT COST US") >= 2      # the tally line and the trade
    assert "EXIT SAVED US" in text
    assert "NO DIFFERENCE" in text
    assert "1. " in text and "2. " in text and "3. " in text


def test_a_cost_line_carries_the_money_and_the_percentage():
    """Sold 10 at 100, it ran to 120: 200 rupees left behind, +20%."""
    text = build_post_exit_report([_row(exit_price=100.0, qty=10.0,
                                        marks=(120.0,))], "day")
    assert "left on the table" in text
    assert "200" in text
    assert "+20.0%" in text


def test_a_saved_line_carries_the_money_and_the_percentage():
    text = build_post_exit_report([_row(exit_price=100.0, qty=10.0,
                                        marks=(70.0,))], "day")
    assert "of further loss was avoided" in text
    assert "300" in text
    assert "-30.0%" in text


def test_both_sides_of_the_range_are_printed():
    """A SAVED verdict that also reached the abandoned target reads as a
    contradiction unless the range is stated once."""
    text = build_post_exit_report(
        [_row(exit_price=100.0, qty=10.0, marks=(70.0, 130.0), target=120.0)],
        "day")
    assert "Range after the exit" in text
    # THE LEVEL, NOT THE GEOMETRY. "the stop we got out above" was false on
    # the very first sample sent to him: an underlying thesis stop had closed
    # a contract at 12.25 with the premium stop at 12.49, so the exit was
    # already below it. A printed level is checkable.
    assert "It DID go on to reach the profit target we gave up on" in text
    assert "120" in text, "the target level itself must be printed"


# =========================================== totals, with a real denominator
def test_the_totals_carry_money_and_percentage():
    """His words: "total money and in percentage too"."""
    rows = [_row("A26DEC1CE", 100.0, 10.0, marks=(120.0,)),
            _row("B26DEC1CE", 100.0, 10.0, marks=(70.0,))]
    text = build_post_exit_report(rows, "day")
    assert "left on the table      " in text
    assert "further loss avoided   " in text
    assert "net                    " in text
    # 200 given up, 300 avoided, on 2,000 of premium sold
    assert "premium sold" in text
    assert "10.0%" in text and "15.0%" in text


def test_the_total_percentage_states_what_it_is_a_percentage_of():
    """GUARD 4. A percent against nothing is a number he cannot check."""
    text = build_post_exit_report(
        [_row(exit_price=100.0, qty=10.0, marks=(120.0,))], "day")
    assert "of the" in text and "premium sold" in text


def test_a_magnitude_is_not_printed_with_a_plus_sign():
    """"left on the table +4.2%" reads as a gain."""
    text = build_post_exit_report(
        [_row(exit_price=100.0, qty=10.0, marks=(120.0,))], "day")
    line = next(l for l in text.splitlines() if "left on the table  " in l)
    assert "+" not in line


def test_an_exit_with_no_quantity_is_counted_but_not_totalled():
    """An unknown is not a zero, and the gap has to be said."""
    rows = [_row(exit_price=100.0, qty=None, marks=(120.0,))]
    text = build_post_exit_report(rows, "day")
    assert "EXIT COST US" in text
    assert "stored no quantity" in text


# ================================================= it names what it cannot see
def test_an_unwatched_exit_is_named_not_dropped():
    """GUARD 3. No quotes back is a gap in the measurement, not a good exit."""
    text = build_post_exit_report([_row(marks=())], "day",
                                  now_iso="2026-12-09T23:00:00+00:00")
    assert "NOT WATCHED" in text
    assert "not a good exit" in text
    assert "not watched         1" in text


def test_a_window_still_open_says_so_instead_of_unwatched():
    text = build_post_exit_report(
        [_row(marks=(), follow_until="2026-12-09T23:59:00+00:00")], "day",
        now_iso="2026-12-09T11:00:00+00:00")
    assert "still open" in text


def test_an_exit_missing_from_the_corpus_is_flagged():
    """The defect this feature was built next to: for 26 days a dropped exit
    counted as perfect coverage."""
    text = build_post_exit_report(
        [_row(exit_price=100.0, qty=10.0, marks=(120.0,))], "day",
        unrecorded=2)
    assert "never recorded      2" in text


def test_a_day_with_no_exits_still_says_something():
    """Silence reads as "nothing went wrong"."""
    text = build_post_exit_report([], "Wed, 09 Dec 2026")
    assert "nothing to judge" in text
    assert "Wed, 09 Dec 2026" in text


def test_a_day_with_no_exits_but_a_missing_record_still_warns():
    text = build_post_exit_report([], "day", unrecorded=1)
    assert "WARNING" in text
    assert "never recorded" in text


# ========================================================= plain English
def test_goldm_is_gold_mini():
    """GUARD 5. The report he actually reads called it "Goldm"."""
    text = build_post_exit_report(
        [_row("GOLDM26DEC126000PE", 100.0, 10.0, marks=(120.0,))], "day")
    assert "Gold Mini" in text
    assert "Goldm" not in text


def test_the_caveats_are_in_the_message_not_just_the_code():
    """The rupee figure assumes the whole lot sold at the single best print,
    and no theta is charged. He is the one acting on this."""
    text = build_post_exit_report(
        [_row(exit_price=100.0, qty=10.0, marks=(120.0,))], "day")
    assert "judges the EXIT, not the entry" in text
    assert "theta" in text
    assert "single best or worst print" in text
    assert "need your word" in text


# ====================================================== when it is sent
def test_the_send_hour_is_asked_for_not_written_down():
    """GUARD 2. MCX closed at 15:30 on Sunday 2026-11-08; a remembered 23:50
    would have fired before the index square-off and reported an empty day.

    IT CHECKS THE USE, NOT THE PRESENCE. The first version of this rail only
    asserted that `_square_off_time` was called somewhere in the region, and
    passed when the deadline was replaced by `23 * 60 + 50` with those calls
    left sitting above it unused. So the assignment itself is read: whatever
    `_due` is, it has to be built from the two square-off times.
    """
    tree = ast.parse(_loop_source())
    due = [n for n in ast.walk(tree)
           if isinstance(n, ast.Assign)
           and any(isinstance(t, ast.Name) and t.id == "_due"
                   for t in n.targets)]
    assert len(due) == 1, "expected exactly one post-exit deadline"
    names = {n.id for n in ast.walk(due[0].value) if isinstance(n, ast.Name)}
    assert {"_nse_h", "_nse_m", "_mcx_h", "_mcx_m"} <= names, \
        "the deadline is not derived from the square-off times"

    region = _post_exit_region(_loop_source())
    assert "_square_off_time(False, ist_now.date())" in region
    assert "_square_off_time(True, ist_now.date())" in region


def _loop_source() -> str:
    root = next(p for p in pathlib.Path(__file__).resolve().parents
                if (p / "pyproject.toml").is_file())
    return (root / "src" / "bots" / "autonomous"
            / "autonomous_bot.py").read_text(encoding="utf-8")


def _post_exit_region(src: str) -> str:
    start = src.index("_post_exit_report_sent_date != current_date_str")
    return src[start:start + 2000]


def test_it_is_sent_once_a_day_behind_its_own_guard():
    src = _loop_source()
    assert "self._post_exit_report_sent_date = None" in src, "no guard seeded"
    region = _post_exit_region(src)
    assert "self._post_exit_report_sent_date = current_date_str" in region


def test_it_is_skipped_only_when_BOTH_leagues_were_shut():
    """A holiday closes one league, not both - MCX has run a 5.5h evening on
    six days Hokage sat out, so an OR here would silence the report on every
    NSE holiday that MCX trades through.

    Asked of the AST, because the two calls sitting near each other in the
    text says nothing about how they are joined.
    """
    tree = ast.parse(_loop_source())
    joins = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.BoolOp):
            continue
        names = [v.func.attr for v in node.values
                 if isinstance(v, ast.Call)
                 and isinstance(v.func, ast.Attribute)]
        if names.count("_segment_shut_today") == 2:
            joins.append(node.op)
    assert joins, "the two shut checks are not combined in one expression"
    assert all(isinstance(op, ast.And) for op in joins),         "one shut league must not silence the report"


def test_a_send_failure_cannot_break_the_loop():
    region = _post_exit_region(_loop_source())
    assert "except Exception as exc:" in region
    assert "Failed to send the post-exit report" in region


def test_the_report_covers_both_books():
    """A post-exit note for one league is the "No trades today" sentence all
    over again - false on 31 of 41 trading days."""
    assert Bot._POST_EXIT_ACCOUNTS == ("paper", "paper_mcx")


def test_phantoms_are_excluded_by_the_tag_not_by_the_date():
    src = inspect.getsource(Bot.build_post_exit_report)
    assert '"PHANTOM"' in src, "the 292 July rows would read as exits"
    assert "realized_pnl" not in src, \
        "that filter leaves exactly the 84 phantoms carrying +26,770"
    assert "2026-07-15" not in src, "a date filter works until the next cascade"


# ============ the MCX recap had the same copied time (fixed 2026-12-09)
def test_the_mcx_recap_opens_after_its_square_off_not_before():
    """A side-effect of my own 2026-12-07 change, caught while building the
    report above.

    The MCX recap window was `23:35`, which was `23:15 plus twenty minutes`
    written down as a constant. When the square-off moved to 23:40 - because
    the seasonal MCX close turned out to be 23:55 - that window began FIVE
    MINUTES BEFORE the positions were flat, so the evening recap could
    describe a day with a trade still running and call it closed.
    """
    tree = ast.parse(_loop_source())
    due = [n for n in ast.walk(tree)
           if isinstance(n, ast.Assign)
           and any(isinstance(t, ast.Name) and t.id == "_mcx_due"
                   for t in n.targets)]
    assert len(due) == 1, "the MCX recap has no derived opening time"
    names = {n.id for n in ast.walk(due[0].value) if isinstance(n, ast.Name)}
    assert {"_mcx_so_h", "_mcx_so_m"} <= names, \
        "the recap window is not derived from today's square-off"


def test_neither_evening_report_can_be_squeezed_past_midnight():
    """A window that opens after 23:59:59 never matches, and the guard rolls
    with the IST date, so the report would simply never go out."""
    src = _loop_source()
    assert src.count("23 * 60 + 52") == 2, \
        "both evening windows need the same midnight bound"


@pytest.mark.parametrize("square_off,expected", [
    ((23, 40), (23, 45)),      # the ordinary MCX evening, after 2026-12-07
    ((23, 15), (23, 20)),      # the old base close
    ((15, 15), (15, 20)),      # a Sunday special session
    ((23, 50), (23, 52)),      # bounded, not pushed past midnight
])
def test_the_recap_opens_five_minutes_after_the_square_off(square_off,
                                                           expected):
    """The arithmetic the loop does, pinned on the days that matter. Five
    minutes is ample because the loop ticks every second."""
    minutes = min(square_off[0] * 60 + square_off[1] + 5, 23 * 60 + 52)
    assert divmod(minutes, 60) == expected


def test_a_negative_net_puts_the_minus_outside_the_rupee_sign():
    """The first sample printed "net ₹-432". Nobody writes it that way."""
    from bots.autonomous.plain_report import _fmt_rupees
    assert _fmt_rupees(-432) == "-₹432"
    assert _fmt_rupees(-4.32) == "-₹4.32"
    assert _fmt_rupees(432) == "₹432"


def test_a_thesis_stop_is_not_described_as_an_index_move():
    """Half this book is MCX. The sample said "the index moved the wrong way"
    about NATURALGAS."""
    from bots.autonomous.plain_report import explain_exit_reason
    said = explain_exit_reason(
        "Underlying Thesis Stop: NATURALGAS moved 1.90 against position")
    assert "underlying moved the wrong way" in said
    assert "index" not in said


def test_a_level_already_passed_at_the_exit_is_not_claimed_as_news():
    """`reached_stop` is low-after <= stop, which is TRIVIALLY true when the
    exit was already below it - and a TRAIL_LOCK or an underlying thesis stop
    often closes there. The first sample sent to him said "it DID fall to the
    stop we got out above" about a contract sold at 12.25 with the stop at
    12.49.

    The same trap the other way: a TARGET_HIT exit has reached its target by
    definition, so claiming it "went on to reach the target we gave up on" is
    nonsense about a target that was just banked.
    """
    below_its_stop = build_post_exit_report(
        [_row(exit_price=12.25, qty=1250.0, marks=(11.85, 12.80),
              stop=12.4925)], "day")
    assert "stop we got out above" not in below_its_stop
    assert "Range after the exit" in below_its_stop, "the range always prints"

    at_its_target = build_post_exit_report(
        [_row(exit_price=120.0, qty=10.0, marks=(125.0,), target=119.0,
              reason="TARGET_HIT")], "day")
    assert "target we gave up on" not in at_its_target


def test_a_level_crossed_only_after_the_exit_is_reported():
    """Sold at 100 above a stop of 85, then it fell to 80. That is the whole
    point of watching."""
    text = build_post_exit_report(
        [_row(exit_price=100.0, qty=10.0, marks=(80.0, 101.0), stop=85.0)],
        "day")
    assert "It DID go on to fall to the stop we got out above" in text
    assert "85" in text
