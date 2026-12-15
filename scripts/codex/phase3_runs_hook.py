# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Phase 3 checks that run a hung or lapsed engine: .3.9 (hook timeout and breaker) and .3.10 (lapsed lease)."""
from __future__ import annotations

import json
from typing import Any

from phase3_ctx import BEAD, PROBE_THREAD, Ctx, MailPeer, Prompt, codex_identity, verdict
from phase3_engine import StubIdentityEngine
from phase3_lapse import ToolCall, verify_lapse_trace
from phase3_mcp import McpStdio, tool_text
from phase3_model import (NOTICE_RE, READ_MARGIN_S, NotImplementedPart, PromptObservation, Skip, Status, Tier,
                          verify_breaker_trace)

#: The window ends at the later of the breaker's own open time and the prompt's start, so wait this long past the prompt.
WINDOW_SLACK_S = 2.0


def observe(ctx: Ctx, engine: StubIdentityEngine, session: Any, text: str, origin: float, *, pending: str | None = None) -> tuple[PromptObservation, Prompt]:
    """One prompt against the engine in its current mode, as the oracle's observation: what Codex reported for the hook, the
    engine connections made during it (renewals are the lease's own and not the read's), and what reached the model."""
    mode = engine.mode
    prompt = session.prompt(text)
    start, end = prompt.window
    attempts = [r for r in engine.attempts_since(start - 0.05, end + 0.05) if not r.path.split("?")[0].endswith("/renew")]
    late = [r for r in attempts if r.at_s > start + ctx.read_deadline_s + READ_MARGIN_S]
    return PromptObservation(
        at_s=prompt.at_s - origin, latency_s=prompt.latency_s, hook_status=prompt.hook_status, engine=mode,
        ran=prompt.hook is not None, attempts=len(attempts), late_attempts=len(late),
        notice=bool(NOTICE_RE.search(prompt.model_input)), mail_pending=pending is not None,
        delivered=pending is not None and pending in prompt.model_input), prompt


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
        (each must end at the read deadline with the notice and no attempt after it), skipped prompts with the engine hung and
        then healthy (mail stays pending), a prompt after the window with the engine hung, a probe for what the window's end
        does to the count, and a healthy prompt that delivers the mail (one success resets)."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock, hold_s=ctx.read_deadline_s * 40) as engine, \
                ctx.turn_session("breaker", engine=engine) as s:
            origin = ctx.clock()
            trace: list[PromptObservation] = []

            def step(text: str, mode: str, pending: str | None = None) -> Prompt:
                engine.mode = mode
                obs, prompt = observe(ctx, engine, s, text, origin, pending=pending)
                trace.append(obs)
                return prompt

            step("warm: bind the thread and start the server", "ok")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                mail = peer.send(who, "phase3 breaker marker")
            opened_at = 0.0
            for i in range(ctx.breaker_failures):
                step(f"hung read {i + 1}", "hang")
                opened_at = trace[-1].at_s
            step("inside the window, engine still hung", "hang", pending=mail)
            if mail not in {m.id for m in engine.pending(who)}:
                return Status.FAIL, f"the peer's message {mail} was consumed while the engine was hung"
            step("inside the window, engine back", "ok", pending=mail)
            ctx.sleep(max(0.0, opened_at + ctx.breaker_skip_s + WINDOW_SLACK_S - (ctx.clock() - origin)))
            step("first prompt after the window, engine hung", "hang")
            step("second prompt after the window, engine hung", "hang")
            skipped = trace[-1].attempts == 0
            if skipped:  # a failure after the window reopened it: wait out the second window before the healthy read
                ctx.sleep(max(0.0, trace[-2].at_s + ctx.breaker_skip_s + WINDOW_SLACK_S - (ctx.clock() - origin)))
            final = step("healthy prompt after the window", "ok", pending=mail)
            if mail not in final.model_input and engine.unrouted:
                raise NotImplementedPart(f"the hook's read went to {sorted(set(engine.unrouted))}, which the stand-in does not serve "
                                         "(its mailbox read route is provisional, phase3_engine.READ_ROUTE)")
            if mail not in {m.id for m in engine.pending(who)}:
                return Status.FAIL, f"the peer's message {mail} is not pending on the engine after delivery (a peek must not consume)"
        good, why = verify_breaker_trace(trace, read_deadline_s=ctx.read_deadline_s, failures=ctx.breaker_failures,
                                         skip_s=ctx.breaker_skip_s)
        return verdict(good, f"{why}; the message stayed pending through the outage and was delivered by the healthy prompt after it", why)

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
    if not ctx.sb.which("nx-mcp-codex"):
        raise RuntimeError("nx-mcp-codex not found on PATH (pass --bin-dir): the lapsed-lease check examined nothing")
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
        raise NotImplementedPart("the Step 6a no-token notice (nexus-c6t9v.1.14) is not in this tree, so there is no text to look "
                                 "for in the model's context; hook latency on lapsed prompts needs that hook")

    ctx.part("lapsed-lease", bead, Tier.PARTIAL, recovers)
    ctx.part("lapsed-lease:engine-down", bead, Tier.PARTIAL, fails_closed)
    ctx.part("lapsed-lease:turn", bead, Tier.BEAD, notice_and_latency)
