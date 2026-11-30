# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for ``nexus._hook_runtime._io`` — the shared payload reader, decision
envelope writers, and never-fail boundary (RDR-215 Phase 1, bead nexus-q02nx.1).

The envelope assertions are byte-for-byte against the shapes the bash layer
emits today, as inventoried in T2 ``nexus_rdr/215-hook-contract-map``. The port
reproduces those bytes; a reformatted-but-equivalent JSON object is a contract
break, because Claude Code is not the only reader — several tests and the
routing framework match on the rendered text.
"""
from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest import mock

import pytest
from structlog.testing import capture_logs

import nexus.logging_setup as logging_setup

from nexus._hook_runtime import _io
from tests._child_encoding import PYTHON_CHILD_ENCODING


class _TTYStream(io.StringIO):
    """A StringIO that claims to be a terminal, to exercise the TTY branch."""

    def isatty(self) -> bool:
        return True


class _ExplodingStream(io.StringIO):
    def isatty(self) -> bool:
        return False

    def read(self, *args, **kwargs):  # noqa: ANN002, ANN003
        raise OSError("stream is gone")


# -- read_payload -------------------------------------------------------------

def test_read_payload_returns_the_parsed_dict():
    assert _io.read_payload(io.StringIO('{"session_id": "s1", "source": "fork"}')) == {
        "session_id": "s1",
        "source": "fork",
    }


def test_read_payload_on_a_tty_returns_none_without_reading():
    """A TTY read would block until EOF; the helper must not call read() at all."""
    stream = _TTYStream("this would be returned if read() were called")
    assert _io.read_payload(stream) is None
    # Nothing consumed: the cursor never moved.
    assert stream.tell() == 0


@pytest.mark.parametrize(
    "raw",
    ["", "   not json   ", "[1, 2, 3]", '"a bare string"', "null"],
    ids=["empty", "malformed", "list-not-dict", "str-not-dict", "null"],
)
def test_read_payload_swallows_unusable_input(raw):
    assert _io.read_payload(io.StringIO(raw)) is None


def test_read_payload_swallows_a_raising_stream():
    assert _io.read_payload(_ExplodingStream()) is None


# -- permission_decision (the hookSpecificOutput/permissionDecision form) ------

def test_permission_decision_bare_allow():
    assert _io.permission_decision("PreToolUse", "allow") == (
        '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}'
    )


def test_permission_decision_allow_with_additional_context():
    """divergence-language-guard.sh:13 and pre_close_verification_hook.sh:21."""
    assert _io.permission_decision("PostToolUse", "allow", additional_context="note") == (
        '{"hookSpecificOutput": {"hookEventName": "PostToolUse", '
        '"permissionDecision": "allow", "additionalContext": "note"}}'
    )


def test_permission_decision_deny_carries_every_field_in_the_bash_key_order():
    """pre_close_verification_hook.sh:38 — the shared deny() helper's full shape."""
    assert _io.permission_decision(
        "PreToolUse",
        "deny",
        permission_decision_reason="blocked",
        reason="blocked",
        system_message="see the remedy",
    ) == (
        '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", '
        '"permissionDecisionReason": "blocked", "reason": "blocked"}, '
        '"systemMessage": "see the remedy"}'
    )


def test_permission_decision_escapes_embedded_quotes_and_newlines():
    rendered = _io.permission_decision("PreToolUse", "deny", reason='he said "no"\nthen left')
    assert json.loads(rendered)["hookSpecificOutput"]["reason"] == 'he said "no"\nthen left'
    assert "\n" not in rendered  # one line, always


# -- additional_context (the SubagentStart form, no permissionDecision) --------

def test_additional_context_envelope():
    """The EXIT-trap envelope both SubagentStart hooks used before RDR-215
    ported them to Python (subagent-start.sh:32, sn/mcp-inject.sh)."""
    assert _io.additional_context("SubagentStart", "body text") == (
        '{"hookSpecificOutput": {"hookEventName": "SubagentStart", '
        '"additionalContext": "body text"}}'
    )


def test_additional_context_utf8_is_the_same_envelope_with_non_ascii_written_as_itself():
    """RDR-261 Phase 1: the cap on a SubagentStart string is measured on the emitted JSON, whose unit is unknown, and a character
    outside ASCII is six characters as an escape (twelve beyond the BMP). The two forms decode to the same object."""
    text = "caf\u00e9 \u2014 \u2192 \U0001F600 \"quoted\"\nline"
    plain, raw = _io.additional_context("SubagentStart", text), _io.additional_context_utf8("SubagentStart", text)
    assert json.loads(plain) == json.loads(raw)
    assert json.loads(raw)["hookSpecificOutput"]["additionalContext"] == text
    assert "\u00e9" in raw and "\\u00e9" not in raw and "\\u00e9" in plain
    assert len(plain) - len(raw) == 5 + 5 + 5 + 11, "each escape costs five more characters, the astral one eleven"
    assert _io.additional_context_utf8("SubagentStart", "ascii only") == _io.additional_context("SubagentStart", "ascii only")


def test_additional_context_utf8_falls_back_to_the_escaped_form_for_text_that_cannot_be_encoded():
    """A lone surrogate (a file name that was not UTF-8) cannot be written as UTF-8; the escaped form can carry it."""
    text = "name \udcff end"
    out = _io.additional_context_utf8("SubagentStart", text)
    assert out == _io.additional_context("SubagentStart", text)
    out.encode("utf-8")  # the fallback is encodable


# -- permission_request (the PermissionRequest behavior form) -----------------

def test_permission_request_allow():
    """auto-approve-nx-mcp.sh:89-96."""
    assert _io.permission_request("allow") == (
        '{"hookSpecificOutput": {"hookEventName": "PermissionRequest", '
        '"decision": {"behavior": "allow"}}}'
    )


# -- HookResult ---------------------------------------------------------------

def test_hook_result_defaults_to_silent_and_not_crashed():
    """Most hooks emit nothing; that must be the cheapest thing to say."""
    result = _io.HookResult()
    assert result.stdout is None
    assert result.crashed is False


def test_hook_result_carries_stdout():
    result = _io.HookResult(stdout='{"decision": "approve"}')
    assert result.stdout == '{"decision": "approve"}'


# -- the never-fail boundary --------------------------------------------------

def test_never_fail_returns_the_wrapped_result_untouched():
    assert _io.never_fail(lambda: _io.HookResult(stdout="x"), "demo") == _io.HookResult(
        stdout="x"
    )


def test_never_fail_swallows_an_exception_into_a_silent_result():
    """The bash layer sets no ``set -e`` by design; Python needs this explicitly.

    A crashing hook must look exactly like a hook that decided to say
    nothing — ON THE WIRE. stdout is None, which is the whole fail-open
    contract.

    It is not indistinguishable IN THE VALUE: ``crashed`` marks the swallow
    so a caller can tell a crash from a clean verdict (bead nexus-q02nx.9,
    Sam's ruling 2026-09-19).
    """

    def boom() -> _io.HookResult:
        raise RuntimeError("hook logic exploded")

    result = _io.never_fail(boom, "demo")
    assert result.stdout is None, "the decision channel stays silent"
    assert result.crashed is True, "but the swallow is now marked"


def test_never_fail_logs_the_swallowed_exception_to_stderr_when_unconfigured():
    """Swallowed is not invisible.

    The crash still has to be diagnosable, and with no configured sink the only
    safe channel is stderr — stdout belongs to the decision. Paired with
    `test_a_swallowed_crash_writes_nothing_to_stdout_when_logging_is_unconfigured`:
    together they pin that the diagnostic went somewhere, and that somewhere is
    not the decision channel.
    """

    program = textwrap.dedent(
        """
        from nexus._hook_runtime import _io

        def boom():
            raise RuntimeError("hook logic exploded")

        _io.never_fail(boom, "demo_hook")
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING, check=False
    )
    assert proc.returncode == 0, proc.stderr
    assert "demo_hook" in proc.stderr, proc.stderr
    assert "hook logic exploded" in proc.stderr, proc.stderr


def test_never_fail_logs_the_swallowed_exception_through_structlog_when_configured():
    """With a sink configured, the diagnostic takes the normal structured path
    rather than the stderr fallback, so the tool tier keeps its log file."""
    def boom() -> _io.HookResult:
        raise RuntimeError("hook logic exploded")

    with (
        mock.patch.object(logging_setup, "active_log_file", return_value=Path("/tmp/x.log")),
        capture_logs() as cap,
    ):
        _io.never_fail(boom, "demo_hook")

    assert any(
        entry.get("hook") == "demo_hook" and "hook logic exploded" in str(entry.get("error", ""))
        for entry in cap
    ), cap


def test_never_fail_swallows_an_error_raised_outside_the_normal_hierarchy():
    """Not every hook crash is a tidy ValueError; a recursion blowout in the
    logic must look the same to the harness as a quiet decision."""

    def boom() -> _io.HookResult:
        raise RecursionError("too deep")

    assert _io.never_fail(boom, "demo").stdout is None


@pytest.mark.parametrize(
    "exc",
    [KeyboardInterrupt, SystemExit, GeneratorExit, asyncio.CancelledError],
    ids=["sigint", "sysexit", "generatorexit", "cancelled"],
)
def test_never_fail_lets_shutdown_and_cancellation_through(exc):
    """The harness kills hooks; swallowing that would turn a SIGTERM into a hang.

    Cancellation is here for a different reason: ``asyncio.CancelledError`` is a
    ``BaseException``, so a boundary that catches ``BaseException`` swallows it
    by default. The tool tier calls ``run()`` from async handlers, so swallowing
    it would break the *caller's* timeout while the hook reported success.
    """

    def boom() -> _io.HookResult:
        raise exc()

    with pytest.raises(exc):
        _io.never_fail(boom, "demo")


# -- stdout is the decision channel ------------------------------------------

def test_a_swallowed_crash_writes_nothing_to_stdout_when_logging_is_unconfigured():
    """The defect this guards is a corrupted decision envelope.

    Claude Code parses the hook's stdout as JSON. Structlog's unconfigured
    default writes there, with no level filtering, so before this fix a
    swallowed exception printed a log line onto the decision channel. Measured
    live on 4930cb597 before the fix: `[warning ] hook_boundary_swallowed_
    exception ...` on stdout, from a process that had imported nothing but
    `nexus._hook_runtime._io`.

    This runs in a subprocess because the assertion is about the real file
    descriptor in a process where nothing has called `configure_logging`, which
    is exactly the condition `capsys` cannot reproduce inside a configured
    pytest run.
    """

    program = textwrap.dedent(
        """
        from nexus._hook_runtime import _io

        def boom():
            raise RuntimeError("crash inside hook logic")

        result = _io.never_fail(boom, "stdout_guard")
        assert result == _io.HookResult(crashed=True), result
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING, check=False
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "", f"hook logging leaked onto the decision channel: {proc.stdout!r}"


def test_a_malformed_payload_writes_nothing_to_stdout_when_logging_is_unconfigured():
    """Same channel, the other two log sites: read_payload's debug lines."""

    program = textwrap.dedent(
        """
        import io
        from nexus._hook_runtime import _io

        assert _io.read_payload(io.StringIO("{not json")) is None
        assert _io.read_payload(io.StringIO("")) is None
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING, check=False
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "", f"hook logging leaked onto the decision channel: {proc.stdout!r}"


class TestWrappedCancellationPassesThrough:
    """A cancellation must propagate even when it arrives inside a group.

    52919bb20 made a bare ``asyncio.CancelledError`` pass through
    ``never_fail``, because swallowing one breaks the caller's own timeout
    rather than the hook's. ``asyncio.TaskGroup`` (3.11+) raises a
    ``BaseExceptionGroup`` instead, and ``isinstance(group, CancelledError)``
    is False however many cancellations the group carries — so the bare check
    alone swallowed exactly the signal it existed to let through. The tool
    tier calls ``run()`` from async handlers and Phase 2 ports two async
    projectors, so a group is a real shape here.
    """

    def test_a_group_carrying_a_cancellation_is_re_raised(self):
        group = BaseExceptionGroup("tg", [asyncio.CancelledError()])

        def _body():
            raise group

        with pytest.raises(BaseExceptionGroup):
            _io.never_fail(_body, "probe")

    def test_a_group_carrying_no_cancellation_is_still_swallowed(self):
        """The widening must not turn every group into an escape hatch: a
        group of ordinary errors is still a crash the hook swallows."""
        group = BaseExceptionGroup("tg", [ValueError("boom"), KeyError("k")])

        def _body():
            raise group

        assert _io.never_fail(_body, "probe") == _io.HookResult(crashed=True)

    def test_a_nested_group_carrying_a_cancellation_is_re_raised(self):
        """TaskGroups nest, so the check has to look through the tree rather
        than only at the top level — which is what subgroup() does and a
        plain any(isinstance(...)) over .exceptions would not."""
        inner = BaseExceptionGroup("inner", [asyncio.CancelledError()])
        outer = BaseExceptionGroup("outer", [inner])

        def _body():
            raise outer

        with pytest.raises(BaseExceptionGroup):
            _io.never_fail(_body, "probe")
