"""Notice when Hokage stops trading. From OUTSIDE Hokage.

2026-08-27, 07:44. Hokage had been dead since 04:14 — three hours and thirty-nine
minutes — and the last thing he ever said was:

    04:14:36 [INFO] Watchdog: Overall Health Score: 100.0/100.

No traceback, no shutdown line, no alert. His own watchdog cannot report that he
is gone, for the obvious reason: it dies with him. And on the same morning the
Zerodha token had expired, so even a living Hokage would have been scanning a
market he could not see.

THIS IS THE THIRD TIME THIS CLASS OF FAILURE HAS COST A SESSION:
    July      nine days scanning against a dead token, zero trades, zero alerts
    2026-08-2x a critical-battery sleep suspended him 7.5h with a position open
    2026-08-27 dead process, 3h39m, health score 100/100 to the last line

Every one was invisible while it happened and obvious afterwards. Today is a
Thursday, which for natural gas means the week's only scheduled event lands at
20:00 IST — a silent death at 19:00 would cost the whole week and nothing would
say so.

TWO WAYS TO BE NOT-TRADING, and this checks both:
    the process is gone          -> the dashboard does not answer
    the process is blind         -> the broker session is expired

A living process with a dead token is the more dangerous of the two, because
every dashboard is green and every log line says INFO.

WHY IT ALARMS THE WAY IT DOES
  * THREE consecutive bad checks, never one. A single missed poll during a
    restart is normal; alarming on it produced a false "Hokage is dead" report
    on 2026-08-24 that cost real trust in the alert.
  * ONLY during MCX hours. An alarm at 03:00 for a bot that is supposed to be
    off is noise, and noise is how a real alarm gets ignored — the same
    reasoning that put CRUDEOIL in PARKED_ASSETS instead of letting the orphan
    audit scream every boot.
  * ONCE PER OUTAGE. It re-arms only after a recovery, so a four-hour outage is
    one message, not sixteen.
  * IT NEVER RESTARTS HIM. Reviving a bot that is crash-looping would turn one
    outage into a hundred, and a bot the commander stopped on purpose must stay
    stopped. This reports; the human decides.

The decision is a pure function of (clock, reachability, session state, previous
state) so it can be tested without a market, a broker, or a dead Hokage.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]


sys.path.insert(0, str(ROOT / "src"))

try:
    # The ONE answer to "where is the brain". It reads HOKAGE_BRAIN_ROOT from
    # the environment and, failing that, from `.env` — which matters here
    # because this probe is launched by PowerShell and cron, never through
    # the bot's entry point, so nothing has loaded `.env` for it.
    #
    # An earlier version of this file duplicated the lookup in three lines to
    # stay independent of the package. It read the environment only, so on
    # 2026-10-09 — minutes after the brain moved to C:/Hokage — it reported a
    # deliberate stop from the stale marker still sitting in OneDrive, and
    # deleting the real marker changed nothing.
    from hokage.memory.resolver import brain_root as _brain_root
except Exception:  # pragma: no cover - degraded, but still a watchdog
    # A watchdog that cannot start because the code it watches fails to import
    # is worse than no watchdog. This fallback is wrong whenever the brain has
    # been relocated, so it is the last resort, not the design.
    def _brain_root() -> Path:
        configured = (os.environ.get("HOKAGE_BRAIN_ROOT") or "").strip()
        return Path(configured).resolve() if configured else ROOT / "hokage_brain"


BRAIN = _brain_root()

STATE_PATH = BRAIN / "state" / "liveness.json"
DASHBOARD = "http://127.0.0.1:5000/"

#: Written when Hokage is stopped ON PURPOSE, so this probe stays quiet.
#:
#: 2026-08-28 21:22: the commander said "stop hokage for today". Three checks
#: later — 22:00 — this probe would have Telegrammed him "HOKAGE IS NOT
#: TRADING" about a stop he had just ordered. That is precisely the alarm
#: fatigue everything else here is built to avoid: the docstring already said
#: "a bot the commander stopped on purpose must stay stopped", and the probe had
#: no way to know which kind of silence it was looking at.
#:
#: SELF-HEALING BY DESIGN. The marker is cleared the moment Hokage is seen UP
#: again, so a deliberate stop cannot leave the alarm permanently deaf — which
#: would be a far worse failure than the false alarm it prevents.
STOP_MARKER = BRAIN / "state" / "stopped_deliberately.json"

#: MCX runs 09:00-23:30 IST. Outside it, silence is correct behaviour.
MARKET_OPEN = time(9, 0)
MARKET_CLOSE = time(23, 30)

#: THE PRE-OPEN WINDOW, added 2026-11-14, and it watches ONE of the two
#: failures rather than both.
#:
#: WHY IT EXISTS. On 2026-11-14 the access token expired at 05:05 and nothing
#: said so until the next boot at 07:01. Work out what this probe would have
#: done about it even working perfectly: first check 09:00, three strikes at
#: fifteen minutes, so the earliest possible message was 09:30 - with MCX
#: open since 09:00 and NSE since 09:15. A dead token at the open cost at
#: least half an hour of blind market before the commander could hear about
#: it, every time, by construction.
#:
#: Zerodha expires an access token daily, so a session that is dead at 07:30
#: is the NORMAL morning state and not an outage. That is exactly why it is
#: worth saying: he has to log in before the open on every trading day, and
#: 07:30 leaves ninety minutes to do it. `assess` still speaks once per
#: outage and re-arms on recovery, so this is ONE message a morning, cleared
#: the moment he logs in - not a repeating nag.
#:
#: IT WATCHES THE SESSION AND NOT THE PROCESS. Before 08:45 the Morning Start
#: task has not run yet, so a dashboard that does not answer is a bot that is
#: SUPPOSED to be starting shortly, and an overnight death self-heals at 08:45
#: without anyone being woken. Alarming on that would be the 2026-08-24 false
#: "Hokage is dead" again, and this time every single morning.
PRE_OPEN = time(7, 0)

#: The scheduler's window, as the probe understands it. The task's own trigger
#: is built from these by tools/ops/Register-LivenessWatch.ps1 - a rail below
#: holds the two together, because the trigger was registered BY HAND until
#: 2026-11-14 and nothing in the repository knew what window it covered.
WATCH_START = PRE_OPEN
WATCH_END = time(23, 45)

#: Consecutive bad checks before anything is said.
STRIKES = 3

#: Written into Telegram messages. A literal newline rather than an escape so
#: that a source rail reading this file cannot mistake the text for code.
NL = chr(10)

#: Seconds to wait for the dashboard. Generous: a busy scan can block the
#: Flask thread briefly, and calling that "dead" is the false alarm again.
TIMEOUT = 12


@dataclass
class State:
    strikes: int = 0
    alerted: bool = False
    #: TWO WINDOWS, TWO LATCHES. `in_pre_open` says in its own docstring that
    #: the two windows "alarm about different things" — and then both of them
    #: latched the SAME `alerted` flag, so speaking once before the open
    #: silenced the market-hours alarm for the rest of the day.
    #:
    #: MEASURED 2026-12-03 on the 12-02 session, which the commander did not
    #: log in for. The probe said "log in before the open" at 07:30, latched,
    #: and never spoke again. Hokage then scanned a market he could not see
    #: from 09:15 to 15:30 — 48 blind scans — and "HOKAGE IS NOT TRADING"
    #: never fired, because the 07:30 nudge had already used up the flag.
    #:
    #: A 07:30 reminder and "you have been blind since the bell" are different
    #: requests of the commander, exactly as that docstring says. This costs
    #: one extra message on a day he has actually missed the login, and none
    #: on a normal day, because logging in clears both.
    pre_open_alerted: bool = False
    last_reason: str = ""
    history: list = field(default_factory=list)

    @classmethod
    def load(cls, path: Path = STATE_PATH) -> "State":
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return cls()
        return cls(strikes=int(raw.get("strikes", 0)),
                   alerted=bool(raw.get("alerted", False)),
                   pre_open_alerted=bool(raw.get("pre_open_alerted", False)),
                   last_reason=str(raw.get("last_reason", "")),
                   history=list(raw.get("history", []))[-50:])

    def save(self, path: Path = STATE_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "strikes": self.strikes, "alerted": self.alerted,
            "pre_open_alerted": self.pre_open_alerted,
            "last_reason": self.last_reason, "history": self.history[-50:],
        }, indent=2), encoding="utf-8")

    def clear_alarms(self) -> bool:
        """Re-arm both latches. True if either had spoken."""
        spoke = self.alerted or self.pre_open_alerted
        self.alerted = False
        self.pre_open_alerted = False
        return spoke


def shut_all_day(now: datetime) -> bool:
    """Does the calendar POSITIVELY say every segment is shut today?

    The weekday test below catches Saturdays and Sundays and always did. It
    does not catch Diwali, and a false "HOKAGE IS NOT TRADING" on a holiday is
    the same noise that the whole file is built to avoid - the more so now
    that the pre-open window would ask him to log in for a market that is not
    going to open.

    `nothing_trades` is the one place that comparison is allowed to live, and
    it answers True ONLY for a day the calendar positively knows is shut.
    Outside the data it answers False and every alarm keeps firing, which is
    the only safe direction for a watchdog: an unmaintained calendar must go
    back to being noisy, never to being quiet. The import is guarded for the
    same reason the resolver's is - a watchdog that cannot start because the
    code it watches fails to import is worse than no watchdog - and a failure
    here leaves the alarm ON.
    """
    try:
        from hokage.memory import trading_calendar
    except Exception:  # pragma: no cover - degraded, but still a watchdog
        return False
    try:
        return bool(trading_calendar.nothing_trades(now.date()))
    except Exception:  # pragma: no cover
        return False


def in_market_hours(now: datetime) -> bool:
    """MCX trades Monday to Friday. A weekend silence is not an outage."""
    if now.weekday() >= 5:
        return False
    if shut_all_day(now):
        return False
    return MARKET_OPEN <= now.time() < MARKET_CLOSE


def in_pre_open(now: datetime) -> bool:
    """The 07:00-09:00 run-up, on a day something is going to trade.

    Deliberately NOT part of `in_market_hours`: the two windows alarm about
    different things, and merging them would either wake him for a process
    that is supposed to be down or stay quiet about the token.
    """
    if now.weekday() >= 5:
        return False
    if shut_all_day(now):
        return False
    return PRE_OPEN <= now.time() < MARKET_OPEN


#: Session verdicts that a login actually fixes. Everything else gets a
#: different headline, and that distinction is the whole of the lesson from
#: 2026-11-13: a dropped hotspot shouted "TOKEN EXPIRED, log in again" for
#: forty minutes while the token was perfectly good. An alarm that demands the
#: wrong remedy is worse than one that admits it does not know, because he acts
#: on it - and the first thing a wrong login demand costs is trust in the next
#: real one.
_LOGIN_FIXES = ("EXPIRED", "NO_CREDENTIALS")


def pre_open_message(now: datetime, session: str) -> str:
    """What to say in the run-up, and the remedy has to match the fault.

    Three different faults arrive here wearing one shape:
        EXPIRED        the daily token death          -> he logs in
        NO_CREDENTIALS nothing configured at all      -> he logs in
        UNREACHABLE    the line to Zerodha is down    -> no login helps
        UNKNOWN        the check itself did not run   -> neither is known
    """
    if session == "EXPIRED":
        detail = "the Zerodha session has EXPIRED"
    elif session == "NO_CREDENTIALS":
        detail = "no broker credentials are configured"
    elif session == "UNREACHABLE":
        detail = "the line to Zerodha is DOWN - the session itself may be fine"
    else:
        detail = f"the broker session check could not run ({session})"

    stakes = (f"MCX opens at {MARKET_OPEN:%H:%M} and NSE at 09:15. Hokage is "
              f"running and will scan a market he cannot see until this is "
              f"fixed.")

    if session in _LOGIN_FIXES:
        return (f"LOG IN BEFORE THE OPEN.{NL}{NL}{detail}.{NL}{NL}{stakes}"
                f"{NL}{NL}Dashboard: http://127.0.0.1:5000 -> "
                f"'Login to Zerodha'.")
    return (f"CHECK THE CONNECTION BEFORE THE OPEN.{NL}{NL}{detail}.{NL}{NL}"
            f"{stakes}{NL}{NL}Do NOT start by logging in - check the network "
            f"first, then ask: python tools/check_broker_session.py")


def mark_stopped(reason: str = "stopped on purpose", path: Path | None = None) -> None:
    path = path or STOP_MARKER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "at": datetime.now().isoformat(timespec="seconds"), "reason": reason,
    }, indent=2), encoding="utf-8")


def deliberate_stop(path: Path | None = None) -> str | None:
    """The recorded reason, or None. A corrupt marker counts as absent — a
    monitor that crashes on its own state file is worse than no monitor.

    `path` is resolved at CALL time, not captured as a default argument. As a
    default it froze the module global at import, so the reader here and the
    `STOP_MARKER.unlink()` in main() could target DIFFERENT files the moment
    anything reassigned it — the reader reporting "stopped on purpose" from a
    stale path forever while the deleter cleared an empty one.
    """
    path = path or STOP_MARKER
    try:
        return str(json.loads(path.read_text(encoding="utf-8-sig")).get("reason") or "")
    except Exception:
        return None


def assess(now: datetime, reachable: bool, session: str, state: State,
           stopped_on_purpose: str | None = None) -> tuple[str, State]:
    """(message to send, new state). Empty message means stay quiet.

    `session` is check_broker_session's verdict: LIVE..., EXPIRED,
    NO_CREDENTIALS, or UNKNOWN when the check itself could not run.
    `stopped_on_purpose` is the reason from the stop marker, or None.
    """
    healthy = reachable and session.startswith("LIVE")

    # A stop the commander ordered is not an outage. Strikes are reset rather
    # than merely un-reported, so the first check after a restart starts clean
    # instead of alarming on a bot that is still booting.
    if stopped_on_purpose is not None and not reachable:
        state.strikes = 0
        state.clear_alarms()
        state.last_reason = f"stopped on purpose: {stopped_on_purpose}"
        return "", state

    if healthy:
        # Recovery clears BOTH latches and is announced if either had spoken:
        # the login he was asked for at 07:30 is the same good news as a
        # process coming back.
        state.strikes = 0
        recovered = state.clear_alarms()
        state.last_reason = ""
        if recovered:
            state.history.append({"at": now.isoformat(), "event": "recovered"})
            return ("Hokage is back. Dashboard answering and the broker session "
                    "is live."), state
        return "", state

    # THE PRE-OPEN WINDOW. Session only, and a separate message, because
    # "log in before the open" and "Hokage is dead" are different requests of
    # the commander and the second one is not true at 07:30.
    if in_pre_open(now):
        if not reachable:
            # He boots at 08:45. Being down at 07:30 is not yet a fault, and
            # strikes are reset so that 09:00 starts clean on a bot that is
            # merely still starting.
            state.strikes = 0
            return "", state

        state.strikes += 1
        state.last_reason = f"pre-open: broker session is {session}"
        if state.strikes < STRIKES or state.pre_open_alerted:
            return "", state

        # ITS OWN LATCH. Setting `alerted` here muted the market-hours alarm
        # for the whole session; see State.pre_open_alerted.
        state.pre_open_alerted = True
        state.history.append({"at": now.isoformat(), "event": "pre_open_session",
                              "reason": state.last_reason})
        return pre_open_message(now, session), state

    if not in_market_hours(now):
        # Do not accumulate strikes overnight; the first in-hours check should
        # start from zero rather than alarming instantly at 09:00.
        state.strikes = 0
        return "", state

    if not reachable:
        reason = "the dashboard is not answering on port 5000 — the process is gone"
    elif session == "EXPIRED":
        reason = ("the process is UP but the Zerodha session has EXPIRED — he is "
                  "scanning a market he cannot see")
    elif session == "NO_CREDENTIALS":
        reason = "the process is up but no broker credentials are configured"
    else:
        reason = f"the broker session check could not run ({session})"

    state.strikes += 1
    state.last_reason = reason
    if state.strikes < STRIKES or state.alerted:
        return "", state

    state.alerted = True
    state.history.append({"at": now.isoformat(), "event": "outage", "reason": reason})
    return (
        f"HOKAGE IS NOT TRADING.\n\n{reason}.\n\n"
        f"Checked {STRIKES} times running from {now.strftime('%H:%M')} back. "
        f"He will not trade, and he will not tell you himself — his own watchdog "
        f"dies with him.\n\n"
        f"Restart:  powershell -File \"{ROOT}\\Start-Hokage.ps1\""
    ), state


# ------------------------------------------------------------------- probes
def dashboard_answers(url: str = DASHBOARD, timeout: int = TIMEOUT) -> bool:
    try:
        with urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except URLError:
        return False
    except Exception:
        return False


def broker_session() -> str:
    """LIVE.../EXPIRED/NO_CREDENTIALS, or UNKNOWN if the check cannot run.

    Delegates to tools/check_broker_session.py, which does a real profile()
    round trip and never prints a token or any other credential.
    """
    try:
        out = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "check_broker_session.py")],
            capture_output=True, text=True, timeout=60,
        )
        verdict = (out.stdout or "").strip().splitlines()
        return verdict[-1].strip() if verdict else "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def send(message: str) -> bool:
    try:
        sys.path.insert(0, str(ROOT / "src"))
        from integrations.notifications.telegram_bot import TelegramBotUplink

        bot = TelegramBotUplink()
        if not bot.enabled:
            return False
        bot.send_message(message)
        return True
    except Exception as exc:
        print(f"telegram failed: {exc}")
        return False


def main() -> int:
    # Asked by Start-Hokage.ps1, so that PowerShell never has to know where the
    # brain lives. It used to build the marker path itself from a hardcoded
    # $Root\hokage_brain — which meant moving the brain would have left the
    # launcher checking a directory Stop-Hokage.ps1 no longer wrote to, and the
    # "a deliberate stop means stopped" guard would have silently stopped
    # guarding anything. One owner of the path, asked over a process boundary.
    #
    # Exit 0 and print the reason when a deliberate stop is in force, exit 1
    # when none is: the caller can branch on either.
    if "--check-stopped" in sys.argv:
        reason = deliberate_stop()
        if reason is None:
            return 1
        print(reason or "stopped on purpose")
        return 0

    if "--stopped-on-purpose" in sys.argv:
        reason = next((a for a in sys.argv[1:] if not a.startswith("--")),
                      "stopped on purpose")
        mark_stopped(reason)
        print(f"marked: {reason}. This probe will stay quiet until Hokage is "
              f"seen up again, which clears the marker automatically.")
        return 0

    now = datetime.now()
    state = State.load()
    reachable = dashboard_answers()
    session = broker_session() if reachable else "UNKNOWN"
    stopped = deliberate_stop(STOP_MARKER)

    # Seeing him UP is what ends a deliberate stop. Clearing it here rather than
    # at boot means the alarm re-arms itself even if he is started by hand, by
    # the scheduler, or from the desktop shortcut — no start path can forget.
    if reachable and stopped is not None:
        STOP_MARKER.unlink(missing_ok=True)
        stopped = None

    message, state = assess(now, reachable, session, state, stopped)
    state.save()

    status = "OK" if (reachable and session.startswith("LIVE")) else (
        "STOPPED ON PURPOSE" if stopped is not None else "BAD")
    print(f"{now:%Y-%m-%d %H:%M:%S}  dashboard={'up' if reachable else 'down'}  "
          f"session={session}  strikes={state.strikes}  -> {status}")

    if message:
        print(message)
        print("telegram: sent" if send(message) else "telegram: NOT sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
