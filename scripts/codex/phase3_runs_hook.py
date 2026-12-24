# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Phase 3 checks that run a hung or lapsed engine: .3.9 (hook timeout and breaker) and .3.10 (lapsed lease)."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from phase3_ctx import (BEAD, PROBE_THREAD, Ctx, MailPeer, Prompt, bind_thread, codex_identity, nexus_server_config, verdict,
                        who_handled)
from phase3_engine import StubIdentityEngine
from phase3_lapse import ToolCall, verify_lapse_trace
from phase3_mcp import McpStdio, tool_text
from phase3_model import (NOTICE_RE, READ_MARGIN_S, NotImplementedPart, PromptObservation, Skip, Status, Tier,
                          verify_breaker_trace)
from phase3_requests import PEEK_TOOL, ModelCall, Split, hook_route, split_after_hook

#: Past the end of the third failing prompt's hook (when the breaker opened), plus the skip window, wait this long before the
#: prompt that must find the window over: Codex's scheduling and the harness clock are not exact.
WINDOW_SLACK_S = 3.0


def observe(ctx: Ctx, engine: StubIdentityEngine, session: Any, text: str, origin: float, *, pending: str | None = None) -> tuple[PromptObservation, Prompt]:
    """One prompt against the engine in its current mode, as the oracle's observation: what Codex reported for the hook, the
    engine connections made during it (renewals are the lease's own and not the read's), and what reached the model."""
    mode = engine.mode
    prompt = session.prompt(text)
    start, end = prompt.window
    # the edge around the window catches the hook's last request; a request after the hook's end that a model call explains is the model's
    attempts = split_after_hook([r for r in engine.attempts_since(start - 0.05, end + 0.05) if not is_renewal(r)], prompt.tool_calls).hook
    late = [r for r in attempts if r.at_s > start + ctx.read_deadline_s + READ_MARGIN_S]  # the model has not run yet: all the hook's
    return PromptObservation(
        at_s=prompt.at_s - origin, latency_s=prompt.latency_s, hook_status=prompt.hook_status, engine=mode,
        ran=prompt.hook is not None, attempts=len(attempts), late_attempts=len(late),
        notice=hook_warned(prompt.hook), mail_pending=pending is not None,
        delivered=pending is not None and pending in prompt.model_input,
        late_what=f"in the hook's window: {Split(late, []).describe(start)}" if late else "",
        model_reached=model_peek_reads(engine, prompt, start, end)), prompt


def model_peek_reads(engine: Any, prompt: Prompt, start: float, end: float) -> int:
    """How many of the model's own ``mailbox_peek`` calls the server actually read for: an attributed ``read`` request on the engine,
    explained by that call's span. A call whose span shows no engine request (a fast notice, or a span alone) reached nothing, and
    the server's breaker never saw it."""
    until = max([end] + [c.completed_s for c in prompt.tool_calls]) + 0.05
    split = split_after_hook([r for r in engine.attempts_since(start - 0.05, until) if not is_renewal(r)], prompt.tool_calls)
    return sum(1 for _request, tool in split.model if tool == PEEK_TOOL and hook_route(_request.path) == "read")


def hook_warned(run: Mapping[str, Any] | None) -> bool:
    """Whether this prompt's own hook output carries the notice: its ``context`` entries, not the model's history (an earlier
    prompt's notice stays in the model's input, so counting that would credit a prompt the hook did not warn)."""
    return any(NOTICE_RE.search(str(e.get("text", ""))) for e in ((run or {}).get("entries") or []) if e.get("kind") == "context")


def is_renewal(request: Any) -> bool:
    """A lease renewal is the server's own upkeep, never a mailbox read."""
    return request.path.split("?")[0].endswith("/renew")


#: The only ``nexus`` tools the breaker check's session enables: the hook's read, and ``tuple_rd`` for the harness's one call that
#: binds the thread before the first prompt (a thread binds on a tool call, never on the hook). The model is told to call none: a
#: tuple call of its own would reach the engine outside any hook window, and one that claims or sends is not enabled at all.
BREAKER_ENABLED_TOOLS = ("mailbox_peek", "tuple_rd")
#: Prepended to every breaker prompt: the model answers in fixed words and makes no tool call, so its peeks are few.
BREAKER_INSTRUCTION = "Answer with exactly the word ok and make no tool calls. "


def breaker_server_config(cmd: list[str] | str, env: dict[str, str]) -> str:
    """The breaker session's ``[mcp_servers.nexus]``: the stand-in engine's server with only :data:`BREAKER_ENABLED_TOOLS` enabled."""
    return nexus_server_config(cmd, env, enabled_tools=BREAKER_ENABLED_TOOLS)


def stray_split(engine: StubIdentityEngine, since_s: float, until_s: float, tool_calls: Sequence[ModelCall] = ()) -> Split:
    """The engine requests that arrived between a hung prompt's hook ending and the next prompt, told apart: the ones a tool call the
    model made in that prompt explains (the model acts after the hook, and its tools reach the same engine) and the ones nothing
    explains, which are the hook's. Renewals are the lease's own upkeep and belong to neither."""
    return split_after_hook([r for r in engine.attempts_since(since_s, until_s) if not is_renewal(r)], tool_calls)


def stray_after(engine: StubIdentityEngine, since_s: float, until_s: float, tool_calls: Sequence[ModelCall] = ()) -> int:
    """How many requests between a hung prompt's hook ending and the next prompt no model tool call explains: nothing may read after
    the deadline."""
    return len(stray_split(engine, since_s, until_s, tool_calls).hook)


def check_hook_timeout(ctx: Ctx) -> None:
    bead = BEAD["timeout"]

    def declared() -> tuple[Status, str]:
        hook = ctx.caps.peek_hook()
        if hook is None:
            raise Skip("build's UserPromptSubmit hook does not call mailbox_peek (or the build declares no such hook)")
        timeout = hook.get("timeout")
        return verdict(isinstance(timeout, (int, float)) and float(timeout) == ctx.hook_timeout_s,
                       f"the declared hook timeout is {timeout} s: the 2.5 s design budget of nexus-c6t9v.1.2 declared as the whole "
                       "second Codex takes (Sam, board ask codex-hook-timeout-3s)",
                       f"the declared hook timeout is {timeout}, expected {ctx.hook_timeout_s}")

    def breaker() -> tuple[Status, str]:
        """The decided rule against a hung engine the hook's server really talks to. The harness starts the stand-in engine,
        points the thread's ``nexus`` server at it, and walks one thread through: a healthy warm prompt, three hung prompts
        (each must end at the read deadline with the notice, and the engine must see no request from the end of its window to
        the next prompt; after the last hung prompt of each series the check stays silent ``ctx.straggler_wait_s`` to catch a
        retry that starts after the deadline), skipped prompts with the engine hung and then healthy (mail stays pending), a
        prompt after the window with the engine hung, a probe for what the window's end does to the count, and a healthy prompt
        that delivers the mail (one success resets). The wait for the window's end is anchored to the end of the failing hook. A
        prompt ``ctx.window_probe_margin_s`` before the decided end must still be skipped, so a window shorter than the decided one
        fails; a hook that waits longer than the read deadline plus ``READ_MARGIN_S`` for a hung engine fails too."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock, hold_s=ctx.read_deadline_s * 40) as engine, \
                ctx.turn_session("breaker", engine=engine,
                                 server_config=breaker_server_config(ctx.server_command(), ctx.engine_server_env(engine))) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            origin = ctx.clock()
            trace: list[PromptObservation] = []
            ends: list[float] = []  # when each prompt's hook ended, on the run's clock
            calls: list[tuple[ModelCall, ...]] = []  # the MCP tool calls the model made in each prompt
            by_model: list[str] = []  # the requests after a hook's window that the model's own tool calls explain, in words

            def settle() -> None:
                """After a hung prompt, an engine request that came once its window was over and before the next prompt is a retry
                that began after the read deadline (a straggler): it counts against that prompt."""
                if trace and trace[-1].engine == "hang":
                    split = stray_split(engine, ends[-1] + 0.05, ctx.clock(), calls[-1])
                    if split.model:
                        by_model.append(Split([], split.model).describe(origin))
                    if split.hook:
                        said = f"after the hook ended: {split.describe(ends[-1])}"
                        trace[-1] = replace(trace[-1], late_attempts=trace[-1].late_attempts + len(split.hook),
                                            late_what="; ".join(w for w in (trace[-1].late_what, said) if w))

            def step(text: str, mode: str, pending: str | None = None) -> Prompt:
                settle()
                engine.mode = mode
                # The model answers in fixed words and calls no tool: its own peeks would reach the breaker too. The oracle still counts
                # any that do (attributed), and an unattributed or late read fails whatever the model does.
                obs, prompt = observe(ctx, engine, s, BREAKER_INSTRUCTION + text, origin, pending=pending)
                trace.append(obs)
                ends.append(prompt.window[1])
                calls.append(prompt.tool_calls)
                return prompt

            def window_over_at(prompt_index: int) -> float:
                """When the breaker that opened at the end of that prompt's hook has closed again, with the slack."""
                return ends[prompt_index] - origin + ctx.breaker_skip_s + WINDOW_SLACK_S

            def late_in_window_at(prompt_index: int) -> float:
                """When, ``ctx.window_probe_margin_s`` before the decided end of that breaker's window, a prompt must still find the
                read skipped: a window shorter than the decided one would have closed by then."""
                return ends[prompt_index] - origin + ctx.breaker_skip_s - ctx.window_probe_margin_s

            step("warm: bind the thread and start the server", "ok")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                mail = peer.send(who, "phase3 breaker marker")
            for i in range(ctx.breaker_failures):
                step(f"hung read {i + 1}", "hang")
            ctx.sleep(ctx.straggler_wait_s)  # the engine stays hung: a retry that starts after the deadline lands here
            opened = len(trace) - 1
            step("inside the window, engine still hung", "hang", pending=mail)
            if mail not in {m.id for m in engine.pending(who)}:
                return Status.FAIL, f"the peer's message {mail} was consumed while the engine was hung"
            step("inside the window, engine back", "ok", pending=mail)
            ctx.sleep(max(0.0, late_in_window_at(opened) - (ctx.clock() - origin)))
            step("late in the window, engine back", "ok", pending=mail)
            ctx.sleep(max(0.0, window_over_at(opened) - (ctx.clock() - origin)))
            step("first prompt after the window, engine hung", "hang")
            step("second prompt after the window, engine hung", "hang")
            skipped = trace[-1].attempts == 0
            ctx.sleep(ctx.straggler_wait_s)
            if skipped:  # a failure after the window reopened it: wait out the second window before the healthy read
                ctx.sleep(max(0.0, window_over_at(len(trace) - 2) - (ctx.clock() - origin)))
            engine.mode = "ok"  # the peer's send must reach the engine; the healthy prompt sets it again
            # a message the model's calls in the earlier prompts cannot have taken, put in by the harness itself: a second server's
            # probe, bind and send would land in the next settle()'s stray window as requests nothing explains
            fresh = engine.deliver(who, "i900", "phase3 breaker final marker")
            mark = len(engine.unrouted)
            final = step("healthy prompt after the window", "ok", pending=fresh)
            if fresh not in final.model_input and (stray := engine.unrouted_since(mark)):
                raise NotImplementedPart(f"a request in the final prompt's window went to {sorted(set(stray))}, which the stand-in does "
                                         "not serve (the hook's read, or a tool the model called)")
            handled = who_handled(engine, s.tool_calls)
            if not handled.ok:
                return Status.FAIL, (f"the peer's messages were taken by a request that no model tool call explains, so the hook (or "
                                     f"the server it runs) consumed one: a peek must not ({handled.describe(origin)})")
            if fresh not in {m.id for m in engine.pending(who)} and fresh not in {m for m, _ in handled.touched}:
                return Status.FAIL, f"the peer's message {fresh} is not pending on the engine after delivery (a peek must not consume)"
        good, why = verify_breaker_trace(trace, read_deadline_s=ctx.read_deadline_s, failures=ctx.breaker_failures,
                                         skip_s=ctx.breaker_skip_s, pin_within_s=ctx.window_probe_margin_s + 1.0)
        notes = ""
        if by_model:
            notes += (f"; {len(by_model)} stretch(es) after a hook's window held requests the model's own tool calls explain, not counted "
                      f"as the hook's ({'; '.join(by_model)})")
        if (own := sum(c.tool == PEEK_TOOL for c in s.tool_calls)) and not good:
            notes += (f"; the model called {PEEK_TOOL} itself {own} time(s) in this run, and its failed reads count toward the server's "
                      "breaker like the hook's")
        if handled.touched:
            notes += f"; the model took {len({m for m, _ in handled.touched})} message(s) itself ({handled.describe(origin)})"
        return verdict(good, f"{why}; a prompt {ctx.window_probe_margin_s:g} s before the window's end was still skipped (so the window is at "
                       "least that long); the first message stayed pending while the engine hung, and a message sent just before the "
                       "healthy prompt was delivered by it" + notes, why + notes)

    ctx.part("hook-timeout", bead, Tier.PARTIAL, declared)
    ctx.part("hook-timeout:breaker", bead, Tier.BEAD, breaker)


# ---------------------------------------------------------------------------------------------------------------------
# .3.10  lapsed lease


def probe_send(mcp: McpStdio) -> ToolCall:
    """One ``mailbox_send`` for the probe thread: the write that acts as the caller's identity."""
    result = mcp.reply(mcp.call_async("mailbox_send", {"to": "i999", "body": "phase3 lapse probe"}, meta={"threadId": PROBE_THREAD}), 30)
    text = tool_text(result)
    try:
        failed = bool(json.loads(text).get("error"))
    except (ValueError, AttributeError):
        failed = False
    return ToolCall(not (result.get("isError") or failed), text)


def lapse_run(ctx: Ctx, *, engine_down: bool) -> tuple[bool, str]:
    """Run ``nx-mcp-codex`` against a stand-in engine whose tokens live ``ctx.lease_life_s``: send once, wait until every
    token it holds has expired (real time, no clock stepped), optionally take the engine down, send again, and judge the
    trace (:func:`verify_lapse_trace`). Fails, never skips, when the server cannot be started: a lapse check that examined
    no lease must not read as a pass."""
    try:
        ctx.server_command()
    except Skip as exc:
        raise RuntimeError(f"{exc}: the lapsed-lease check examined nothing") from exc
    with StubIdentityEngine(life_s=ctx.lease_life_s, clock=ctx.clock) as engine:
        with ctx.start_mcp(ctx.engine_server_env(engine)) as mcp:
            mcp.initialize()
            baseline = probe_send(mcp)
            deadline = ctx.clock() + ctx.lease_life_s + 30
            while ctx.clock() <= (engine.latest_expiry() or 0.0) + 0.5:
                if ctx.clock() > deadline:
                    raise RuntimeError("the stand-in engine's tokens did not expire in time")
                ctx.sleep(0.25)
            engine.down = engine_down
            call_at = ctx.clock()
            outcome = probe_send(mcp)
        log = mcp.stderr_text
    return verify_lapse_trace(engine.requests, engine.issued, call_at_s=call_at, baseline=baseline, outcome=outcome,
                              engine_down=engine_down, log=log)


def check_lapsed_lease(ctx: Ctx) -> None:
    """Step 17, the lapsed-lease row, in the parts that need no hook.

    The lease's token life is whatever the engine answers (the real engine's is a 3600 s constant), so a stand-in engine
    answering ``ctx.lease_life_s`` seconds makes the real server's lease lapse in real time. After the lapse a
    ``mailbox_send`` must either take the identity up again (a ``start`` bind on the same identity, the send under the
    fresh token) or, with the engine down, fail closed with a typed error; it never sends on the stale token.
    """
    bead = BEAD["lapse"]

    def recovers() -> tuple[Status, str]:
        good, why = lapse_run(ctx, engine_down=False)
        return verdict(good, why, why)

    def fails_closed() -> tuple[Status, str]:
        good, why = lapse_run(ctx, engine_down=True)
        return verdict(good, why, why)

    def notice_and_latency() -> tuple[Status, str]:
        raise NotImplementedPart("this row is covered by a recorded live run on nexus-c6t9v.3.10 (2026-12-18) and is not implemented "
                                 "in the harness")

    ctx.part("lapsed-lease", bead, Tier.PARTIAL, recovers)
    ctx.part("lapsed-lease:engine-down", bead, Tier.PARTIAL, fails_closed)
    ctx.part("lapsed-lease:turn", bead, Tier.BEAD, notice_and_latency)
