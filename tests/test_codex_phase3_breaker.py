# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hook-timeout:breaker check's session: its model may call only the hook's tool, and a read nothing explains still fails."""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

if os.name == "nt":  # the harness drives POSIX Codex homes
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_engine as engine_mod  # noqa: E402
import phase3_model as model  # noqa: E402
import phase3_runs_hook as hook  # noqa: E402
from phase3_ctx import Prompt, nexus_server_config  # noqa: E402
from phase3_model import READ_DEADLINE_S, PromptObservation  # noqa: E402
from phase3_requests import ModelCall  # noqa: E402


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_breaker_session_config_enables_only_the_hook_tool_and_the_read_that_binds() -> None:
    config = tomllib.loads(hook.breaker_server_config(["nx-mcp-codex"], {"NX_MCP_HOST": "127.0.0.1"}))
    server = config["mcp_servers"]["nexus"]
    assert server["enabled_tools"] == ["mailbox_peek", "tuple_rd"] == list(hook.BREAKER_ENABLED_TOOLS), "no tool that claims or sends"
    assert server["env"] == {"NX_MCP_HOST": "127.0.0.1"} and server["command"] == "nx-mcp-codex"


def test_a_server_config_without_a_restriction_enables_every_tool() -> None:
    server = tomllib.loads(nexus_server_config(["nx-mcp-codex"], {}))["mcp_servers"]["nexus"]
    assert "enabled_tools" not in server


def test_an_unexplained_read_in_the_restricted_breaker_session_is_still_counted() -> None:
    """No model tool call explains it, so it is the hook's: the restriction excuses nothing, and the check counts it as a late attempt."""
    clock = _Clock()
    with engine_mod.StubIdentityEngine(life_s=3600, clock=clock) as engine:
        clock.now = 1.0
        engine.handle("POST", "/v1/tuples/rd", None, {})  # a read with no model call behind it
        assert hook.stray_after(engine, 0.5, 2.0, ()) == 1
        assert hook.stray_after(engine, 0.5, 2.0, ()) == len(hook.stray_split(engine, 0.5, 2.0, ()).hook)


# -- the breaker oracle: the model's own reads share the server's breaker -------------------------------------------------------


def _hung(at: float, *, late: int = 0, model_reached: int = 0) -> PromptObservation:
    """A prompt whose hook read a hung engine: it ran to the read deadline with the notice and one connection."""
    return PromptObservation(at_s=at, latency_s=READ_DEADLINE_S, hook_status="completed", engine="hang", attempts=1,
                             late_attempts=late, notice=True, model_reached=model_reached)


def _skipped(at: float, *, model_reached: int = 0) -> PromptObservation:
    """A prompt the open breaker skipped: no connection, a fast hook, the notice."""
    return PromptObservation(at_s=at, latency_s=0.05, hook_status="completed", engine="hang", attempts=0, notice=True,
                             model_reached=model_reached)


def _healthy(at: float) -> PromptObservation:
    return PromptObservation(at_s=at, latency_s=0.1, hook_status="completed", engine="ok", attempts=1, notice=False)


def test_the_model_reads_trip_the_breaker_and_the_oracle_predicts_the_skip_that_follows() -> None:
    """The hook fails twice; the model's own peek is the third failure and opens the breaker. The next prompt is skipped, and a
    prompt after the window reads again. The oracle, counting the model's read, accepts that trace."""
    trace = [_hung(1.0), _hung(2.0, model_reached=1), _skipped(3.0), _healthy(2.0 + model.BREAKER_SKIP_S + 1.0)]
    ok, why = model.verify_breaker_trace(trace)
    assert ok, why


def test_without_the_model_read_the_same_prompts_leave_the_breaker_closed_and_the_skip_is_a_failure() -> None:
    """The negative of the same trace: two hook failures open nothing, so the skipped prompt must have read and did not."""
    trace = [_hung(1.0), _hung(2.0), _skipped(3.0), _healthy(2.0 + model.BREAKER_SKIP_S + 1.0)]
    ok, why = model.verify_breaker_trace(trace)
    assert not ok and "the breaker is closed, so the hook must read" in why, why


def test_a_model_read_that_reaches_an_open_breaker_fails_the_oracle() -> None:
    """An open breaker skips every read, the model's included. A model read that still reached the engine is a finding."""
    trace = [_hung(1.0), _hung(2.0, model_reached=1), _skipped(3.0, model_reached=1), _healthy(70.0)]
    ok, why = model.verify_breaker_trace(trace)
    assert not ok and "the model's own mailbox_peek reached the engine" in why, why


def test_an_unattributed_late_read_still_fails_even_when_the_model_also_reads() -> None:
    """A late engine attempt no model call explains is the hook's, and it fails, whatever the model's reads did."""
    trace = [_hung(1.0, late=1, model_reached=1)]
    ok, why = model.verify_breaker_trace(trace)
    assert not ok and "began after the" in why, why


def test_observe_counts_only_the_model_peeks_whose_engine_read_the_server_sent() -> None:
    """A model peek counts toward the breaker only when the engine saw its read. The same span with no engine request (a call the
    harness fakes, or one that returned the fast notice) reached nothing."""
    clock = _Clock()
    engine = engine_mod.StubIdentityEngine(life_s=3600, clock=clock)
    asked = ModelCall(tool="mailbox_peek", started_s=1.3, completed_s=3.2, id="asked", floor_s=1.2, arguments={}, failed=False,
                      unchecked=False)
    skipped = ModelCall(tool="mailbox_peek", started_s=3.3, completed_s=3.4, id="skipped", floor_s=1.2, arguments={}, failed=False,
                        unchecked=True)

    def prompt_with(*calls: ModelCall) -> Prompt:
        return Prompt(text="p", at_s=3.5, turn_status="completed", hook={"x": 1}, hook_started_s=1.0, hook_completed_s=1.2,
                      model_input="", tool_calls=calls)

    def observed(p: Prompt) -> int:
        session = SimpleNamespace(prompt=lambda _text: p)
        obs, _ = hook.observe(SimpleNamespace(read_deadline_s=READ_DEADLINE_S), engine, session, "p", 0.0)
        return obs.model_reached

    assert observed(prompt_with(asked, skipped)) == 0  # no engine request at all: nothing reached the server
    clock.now = 2.0
    engine.handle("POST", "/v1/tuples/mailbox_peek", None, {})  # the asked peek's read, inside its span
    assert observed(prompt_with(asked, skipped)) == 1


def test_one_failed_hook_and_one_model_failure_is_two_failures_and_the_next_hook_reads() -> None:
    """Astra, real Desktop binary, threshold 3: one failed hook and one attributed model failure leave the breaker closed, so the
    next hook makes one read and shows no warning. The oracle reproduces that and goes on to open at a later third failure."""
    trace = [_hung(1.0, model_reached=1), _healthy(2.0), _hung(3.0), _hung(4.0), _hung(5.0), _skipped(6.0),
             _healthy(5.0 + model.BREAKER_SKIP_S + 1.0)]
    ok, why = model.verify_breaker_trace(trace)
    assert ok, why


def test_one_failed_hook_and_two_model_failures_open_it_and_the_next_hook_makes_no_read() -> None:
    """Astra: one failed hook and two attributed model failures are three, so the next hook makes zero reads and shows the warning
    fresh. A next hook that reads is the failure the oracle reports."""
    trace = [_hung(1.0, model_reached=2), _skipped(2.0), _healthy(2.0 + model.BREAKER_SKIP_S + 1.0)]
    ok, why = model.verify_breaker_trace(trace)
    assert ok, why
    ok, why = model.verify_breaker_trace([_hung(1.0, model_reached=2), _healthy(2.0), _skipped(3.0), _healthy(63.0)])
    assert not ok and "breaker is open, yet the engine saw" in why, why


def test_the_notice_is_read_from_the_prompts_own_hook_output_not_the_model_input() -> None:
    """A prompt's verdict is its fresh hook context: an earlier prompt's notice in the model's history does not warn this one."""
    engine = engine_mod.StubIdentityEngine(life_s=3600, clock=_Clock())
    notice_run = {"sourcePath": "x", "entries": [{"kind": "context", "text": "Nexus: mail could not be checked."}]}
    quiet_run = {"sourcePath": "x", "entries": [{"kind": "context", "text": "Nexus mailbox reference m1 from a"}]}
    old_notice = "Nexus: mail could not be checked."
    for run, want in ((quiet_run, False), (notice_run, True)):
        prompt = Prompt(text="p", at_s=1.0, turn_status="completed", hook={"sourcePath": "x", "entries": run["entries"]},
                        hook_started_s=0.5, hook_completed_s=0.6, model_input=old_notice, tool_calls=())
        obs, _ = hook.observe(SimpleNamespace(read_deadline_s=READ_DEADLINE_S), engine, SimpleNamespace(prompt=lambda _t, p=prompt: p), "p", 0.0)
        assert obs.notice is want, (run, obs.notice)
