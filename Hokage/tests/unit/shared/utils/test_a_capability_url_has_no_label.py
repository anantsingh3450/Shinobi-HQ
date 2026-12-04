"""The dead-man ping URL went to disk, beside a line masking its host.

2026-12-01 11:48 IST. The wifi dropped, `requests` raised, and
`DeadMansSwitch._note_failure` logged the exception text:

    Dead man's switch: heartbeat to hc-ping.com failed:
    HTTPSConnectionPool(host='hc-ping.com', port=443): Max retries exceeded
    with url: /<THE WHOLE CAPABILITY TOKEN>

28 such lines across two log files. The ping URL is a capability token:
anyone holding it can forge a heartbeat, which is precisely how this watch
gets switched off with nobody noticing — the failure mode the switch exists
to cover.

WHY TWO CAREFUL FIXES BOTH MISSED IT.

`deadman.py` is scrupulous. `safe_host()` exists for exactly this, its
docstring says "the PATH is the secret, so it never appears anywhere", and
every line the module composes uses it. It masked the host on the same line
that carried the path, because the path arrived inside a string `requests`
wrote, not one this codebase wrote.

`log_redaction.py` is the handler-level answer to "a call-site scrub cannot
cover a logger you do not call", and it was installed and running. But every
pattern in it keys on a LABEL — `request_token=`, `Authorization:`,
`/bot<token>` — and a capability URL has no label. `hc-ping.com/<uuid>` IS
the secret. There was nothing for a label pattern to see.

So the lesson is narrower than "redact at the handler", which was already
done: a credential that is a URL PATH is found by its HOST, not by a label
and not by the shape of its value. healthchecks.io serves UUID paths AND
ping-key-plus-slug paths, so a UUID-shaped pattern would have missed half of
one service's own URLs.

NO VALUE FROM THE REAL LOGS IS IN THIS FILE. Every token below is invented —
`deadman.py`'s own test uses `hc-ping.example` for the same reason. A test
fixture must never be built out of the secret it tests for, not even a
fragment of one: this file goes to a git remote, the log file does not.
"""
from __future__ import annotations

import logging

import pytest

from shared.utils.log_redaction import (
    CAPABILITY_HOSTS,
    RedactingFormatter,
    names_capability_host,
    redact,
)
from shared.watchdog.deadman import DeadMansSwitch, scrub_url

#: Invented. Right shape, derived from nothing.
FAKE_UUID = "11111111-2222-3333-4444-555555555555"
FAKE_URL = f"https://hc-ping.com/{FAKE_UUID}"

#: The real urllib3 shape, with the invented token in it. This is the string
#: that reached disk 28 times.
LEAKED_LINE = (
    "Dead man's switch: heartbeat to hc-ping.com failed: "
    "HTTPSConnectionPool(host='hc-ping.com', port=443): Max retries exceeded "
    f"with url: /{FAKE_UUID} (caused by NameResolutionError("
    "'<urllib3.connection.HTTPSConnection object at 0x000001>: Failed to "
    "resolve hc-ping.com'))"
)


# ------------------------------------------------- the handler-level backstop
def test_the_line_that_reached_disk_is_redacted():
    assert FAKE_UUID not in redact(LEAKED_LINE)


def test_the_host_survives_so_the_line_still_names_the_service():
    """A redacted line must still say WHAT failed.

    The whole point of the warning is "your dead-man switch cannot reach its
    service". Replacing the host too would leave a line nobody can act on.
    """
    out = redact(LEAKED_LINE)
    assert "hc-ping.com" in out
    assert "Max retries exceeded" in out
    assert "NameResolutionError" in out


def test_the_label_is_kept_so_the_leak_can_be_audited():
    assert "with url: /<REDACTED>" in redact(LEAKED_LINE)


def test_the_whole_url_in_one_string_is_redacted():
    out = redact(f"Dead man's switch: pinging {FAKE_URL} now")
    assert FAKE_UUID not in out
    assert "https://hc-ping.com/<REDACTED>" in out


def test_a_ping_key_plus_slug_url_is_redacted_too():
    """NOT every ping URL is a UUID.

    healthchecks.io also serves `<ping-key>/<slug>`. A pattern that insisted
    on a UUID would have protected half of one service's URLs and reported
    success — the same mistake `deadman.url_problem` refuses to make.
    """
    out = redact("posting to https://hc-ping.com/mypingkey/hokage-laptop")
    assert "mypingkey" not in out
    assert "hokage-laptop" not in out
    assert "https://hc-ping.com/<REDACTED>" in out


def test_the_dashboard_host_is_covered_not_only_the_ping_host():
    out = redact(f"https://healthchecks.io/checks/{FAKE_UUID}/details/")
    assert FAKE_UUID not in out


@pytest.mark.parametrize("host", CAPABILITY_HOSTS)
def test_every_declared_capability_host_is_actually_redacted(host):
    """The list and the behaviour cannot drift apart.

    Adding a host to the tuple without the pattern picking it up would be a
    redaction that exists only in a comment.
    """
    out = redact(f"GET https://{host}/{FAKE_UUID} failed")
    assert FAKE_UUID not in out


def test_the_env_var_label_is_redacted():
    """In case the environment is ever dumped.

    Nothing does this today. It cost one word in a pattern that already
    existed, and `HOKAGE_DEADMAN_URL` is the name under which this value is
    handled everywhere else.
    """
    assert FAKE_UUID not in redact(f"HOKAGE_DEADMAN_URL={FAKE_URL}")


def test_an_ordinary_request_keeps_its_path():
    """THE SPLIT-URL RULE IS SCOPED, DELIBERATELY.

    `with url: /...` appears in every urllib3 error in the system. Redacting
    all of them would protect one value at the cost of every HTTP diagnosis
    Hokage can make — including the Kite outages that actually need reading.
    It fires only on a line that also names a capability host.
    """
    line = ("HTTPSConnectionPool(host='api.kite.trade', port=443): Max "
            "retries exceeded with url: /instruments/NFO")
    assert redact(line) == line


def test_a_quote_url_with_a_uuid_in_it_is_untouched():
    """A UUID is not a credential. Hokage logs them constantly.

    `decision_id`, `Trade ID` and `review_<uuid>` all appear in the same log
    files. A UUID-shaped redaction would have scrubbed the audit trail.
    """
    line = f"Recorded decision outcome for {FAKE_UUID}"
    assert redact(line) == line


def test_the_shapes_the_old_patterns_covered_still_work():
    """Regression: this change added to _REDACTIONS, it must not reorder it."""
    out = redact('"GET /callback?request_token=abc123def456&action=login"')
    assert "abc123def456" not in out
    assert "request_token=<REDACTED>" in out


def test_names_capability_host_is_case_insensitive():
    assert names_capability_host("HC-PING.COM")
    assert not names_capability_host("api.kite.trade")


def test_a_traceback_carrying_the_url_is_redacted_by_the_formatter():
    """The 2026-10-12 shape: the credential is in exc_info, not in msg.

    A filter that rewrites `record.msg` never sees this, because the
    traceback is rendered by the formatter.
    """
    try:
        raise RuntimeError(LEAKED_LINE)
    except RuntimeError:
        record = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "ping failed", (), True)
        import sys
        record.exc_info = sys.exc_info()
    out = RedactingFormatter(logging.Formatter("%(message)s")).format(record)
    assert FAKE_UUID not in out


# ------------------------------------------------------ the call-site backstop
def test_scrub_url_removes_the_full_url():
    assert FAKE_UUID not in scrub_url(f"pinging {FAKE_URL}", FAKE_URL)


def test_scrub_url_removes_the_bare_path_urllib3_prints_separately():
    """urllib3 SPLITS the URL, so there is no full URL to replace.

    `host='hc-ping.com'` in one place, `with url: /<secret>` in another. A
    fix that only replaced the whole URL string would have changed nothing
    about the 28 lines on disk.
    """
    assert FAKE_UUID not in scrub_url(LEAKED_LINE, FAKE_URL)


def test_scrub_url_works_on_a_host_the_handler_does_not_know():
    """It is an exact replacement, so it needs no host list.

    This is why both layers exist: if the commander's check ever moves to
    another service, the call site keeps working on the day the host list
    does not yet know about it.
    """
    url = "https://some-other-watchdog.example/abcdefghijklmnop"
    assert "abcdefghijklmnop" not in scrub_url(f"POST {url} failed", url)


def test_scrub_url_passes_text_through_when_there_is_no_url():
    assert scrub_url("no switch configured", None) == "no switch configured"


def test_scrub_url_does_not_rewrite_a_short_path():
    """Masking a one-character path would rewrite every slash in the line."""
    out = scrub_url("GET /x and /y and /z", "https://example.test/x")
    assert out == "GET /x and /y and /z"


# ------------------------------------------- the regression that caused it all
def test_a_failing_heartbeat_does_not_log_the_token(caplog):
    """End to end, through the real _note_failure.

    This is the test that would have failed on 2026-12-01.
    """
    boom = Exception(LEAKED_LINE)

    def transport(url, body, timeout):
        raise boom

    switch = DeadMansSwitch(url=FAKE_URL, transport=transport)
    with caplog.at_level(logging.DEBUG, logger="Hokage.DeadMansSwitch"):
        assert switch.ping() is False
    assert caplog.text, "the failure must still be reported"
    assert FAKE_UUID not in caplog.text


def test_the_failure_line_still_says_which_host_and_why(caplog):
    def transport(url, body, timeout):
        raise Exception(LEAKED_LINE)

    switch = DeadMansSwitch(url=FAKE_URL, transport=transport)
    with caplog.at_level(logging.WARNING, logger="Hokage.DeadMansSwitch"):
        switch.ping()
    assert "hc-ping.com" in caplog.text
    assert "grace period" in caplog.text


def test_the_scrub_runs_before_the_truncation(caplog):
    """A 120-character slice can cut the URL in half.

    Half a URL matches neither the full-URL form nor the bare path, so
    truncating first would leak a fragment on every long exception — and
    `requests` exceptions are long by nature.
    """
    padded = ("x" * 200) + " " + LEAKED_LINE

    def transport(url, body, timeout):
        raise Exception(padded)

    switch = DeadMansSwitch(url=FAKE_URL, transport=transport)
    with caplog.at_level(logging.DEBUG, logger="Hokage.DeadMansSwitch"):
        switch.ping()
    assert FAKE_UUID not in caplog.text
    # And no fragment of it either.
    assert FAKE_UUID[:8] not in caplog.text


def test_no_fragment_of_the_token_survives_either_layer():
    """Eight hex characters is a fragment of a live credential.

    The 2026-11-02 fix had to be redone for exactly this reason: its first
    fixture used the real token's first 20 characters.
    """
    for out in (redact(LEAKED_LINE), scrub_url(LEAKED_LINE, FAKE_URL)):
        assert FAKE_UUID[:8] not in out
        assert FAKE_UUID[-12:] not in out
