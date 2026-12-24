# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RDR-268 Phase 3 checks that need no timing oracle: base, .3.5 reload, .3.6 restart, .3.7 resume, .3.8 failure rows.

Every check is split into parts. A part is tiered (see ``phase3_model.Tier``): only a ``bead`` part proves what its bead names,
and a bead is complete only when all of its bead parts pass. A part that raises ``Skip`` skips, ``NotImplementedPart`` skips and
says the harness lacks the code, and any other exception fails (a harness error is never a pass).
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

from phase3_ctx import (BEAD, PHASE, PROBE_THREAD, Ctx, MailPeer, TurnSession, applied_policy, bind_thread, codex_identity, expect_delivery,
                        fmt_s, mail_taken, new_thread, nexus_server_config, ok, only_identity, plugin_hooks, prompt_event, trust_block,
                        verdict, who_handled)
from phase3_fixture import FixtureModel
from phase3_engine import SilentListener, StubIdentityEngine
from phase3_home import BuildSource, Sandbox, declared_hooks, skip_reason_for_hook
from phase3_mcp import tool_text
from phase3_model import NOTICE_RE, READ_MARGIN_S, NotImplementedPart, Skip, Status, Tier

READ_ONLY = "read-only"
UUID = re.compile(r"session '([0-9a-f]{8}-[0-9a-f-]{27})'")


def server_origin(ctx: Ctx) -> str:
    """Where this run's ``nexus`` server came from, for a result's text."""
    if ctx.server_cmd:
        return "the harness's fixture server"
    exe = ctx.sb.which("nx-mcp-codex")
    return ctx.sb.origin_of(exe) if exe else "nowhere"


def marketplace_of(path: Path | None) -> BuildSource:
    assert path is not None
    return BuildSource("marketplace", path)


#: What the command line of a ``nexus`` server process holds: the build's console script or the fixture server's script.
SERVER_MARKERS = ("nx-mcp", "phase3_stub_server")


def identity_generation(engine: StubIdentityEngine, who: str) -> int:
    """The identity's generation as the engine answers for it (``GET /v1/identity/<id>``)."""
    code, view = engine.handle("GET", f"/v1/identity/{who}", None, None)
    if code != 200 or not isinstance(view.get("generation"), int):
        raise AssertionError(f"the engine did not answer the identity {who}'s generation (status {code}, {str(view)[:120]!r})")
    return view["generation"]


def reference_line(model_input: str, tuple_id: str) -> str:
    """The line the prompt carried for *tuple_id* (``Nexus mailbox reference <id> <sender label>``), up to its end, or ''. The
    line ends at a line break, a quote or a backslash (a JSON-escaped break in the fixture model's request); it never runs past
    the line, so the label can be compared with the product's confirmed form for equality."""
    found = re.search(rf"Nexus mailbox reference {re.escape(tuple_id)}[^\n\r\"\\]*", model_input)
    return found.group(0).rstrip() if found else ""


def nx_pids(app: Any) -> set[int]:
    return {pid for pid, cmd in app.children().items() if any(mark in cmd for mark in SERVER_MARKERS)}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)  # signal 0 only asks whether the pid exists: nothing is sent
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_gone(ctx: Ctx, pids: set[int], seconds: float = 15.0) -> set[int]:
    """The pids in *pids* still alive after up to *seconds*; empty once they have all exited."""
    end = ctx.clock() + seconds
    alive = {pid for pid in pids if _alive(pid)}
    while alive and ctx.clock() < end:
        ctx.sleep(0.2)
        alive = {pid for pid in alive if _alive(pid)}
    return alive


def tool_call(app: Any, thread: str, tool: str, arguments: dict[str, Any] | None = None, seconds: float = 60) -> dict[str, Any]:
    return app.rpc("mcpServer/tool/call", {"threadId": thread, "server": "nexus", "tool": tool, "arguments": arguments or {}},
                   seconds=seconds)


def call_ok(call: dict[str, Any]) -> bool:
    return bool(call.get("content")) and not call.get("isError")


def wait_for(ctx: Ctx, fn: Any, seconds: float, step: float = 0.4) -> Any:
    """Poll ``fn`` until it returns something truthy or ``seconds`` pass on the run's clock; sleeps through the injected sleep."""
    end = ctx.clock() + seconds
    value = fn()
    while not value and ctx.clock() < end:
        ctx.sleep(step)
        value = fn()
    return value


def explicit_read(app: Any, thread: str, engine: StubIdentityEngine, who: str) -> str:
    """The read half of the explicit MCP workflow: a message put in this thread's mailbox is read with ``tuple_rd``, claimed with
    ``tuple_in`` and acknowledged with ``tuple_ack``, each a tool call. The harness makes the calls; no model decides to, so the
    model-driven path is not exercised. ``who`` is the identity of ``thread`` (the sender of its own ``mailbox_send``). A route
    the stand-in does not serve makes this ``NotImplementedPart``."""
    mark = len(engine.unrouted)
    seeded = engine.deliver(who, "i900", "phase3 explicit read")
    box, pattern = f"mailbox/{who}", {"to": who}
    seen = tool_text(tool_call(app, thread, "tuple_rd", {"subspace": box, "keys_pattern": pattern, "n": 5}))
    claim = tool_text(tool_call(app, thread, "tuple_in", {"subspace": box, "keys_pattern": pattern, "claimant": who, "lease_s": 30}))
    found = re.search(r'"claim_id":\s*"([^"]+)"', claim)
    acked = tool_text(tool_call(app, thread, "tuple_ack", {"claim_id": found[1], "claimant": who})) if found else ""
    mail = next(m for m in engine.mail if m.id == seeded)
    if seeded in seen and found and mail.state == "acked":
        return f"tuple_rd read the message, tuple_in claimed it and tuple_ack consumed it ({mail.state})"
    if stray := engine.unrouted_since(mark):
        raise NotImplementedPart(f"the explicit read went to {sorted(set(stray))}, which the stand-in does not serve")
    raise AssertionError(f"the explicit read failed: tuple_rd saw it {seeded in seen}, claim {claim[:80]!r}, ack {acked[:40]!r}, state {mail.state}")


def startup_status(app: Any, name: str, want: tuple[str, ...]) -> dict[str, Any] | None:
    """The first ``mcpServer/startupStatus/updated`` for ``name`` with one of the wanted statuses and a reported duration."""
    for event in app.events:
        p = event.get("params", {})
        if event["method"] == "mcpServer/startupStatus/updated" and p.get("name") == name and p.get("status") in want:
            return p
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Setup checks that belong to no single bead


def check_base(ctx: Ctx) -> None:
    def config_load() -> tuple[Status, str]:
        servers = ctx.sb.codex_json("mcp", "list", "--json")
        names = sorted(s["name"] for s in servers)
        return verdict(bool(names), f"codex loaded the throwaway config; servers: {', '.join(names)}",
                       "codex mcp list shows no server after the install")

    def declaration_parse() -> tuple[Status, str]:
        problems: list[str] = []
        declared = 0
        for plugin, root in sorted(ctx.roots.items()):
            for name in ("plugin.json", "mcp.json"):
                if (root / name).exists():
                    try:
                        json.loads((root / name).read_text(encoding="utf-8"))
                    except ValueError as exc:
                        problems.append(f"{plugin}/{name}: {exc}")
            for event, hooks in declared_hooks(root).items():
                for hook in hooks:
                    declared += 1
                    kind = hook.get("type")
                    if kind not in ("command", "mcp_tool"):
                        problems.append(f"{plugin}:{event}: unknown hook type {kind!r}")
                    elif kind == "mcp_tool" and not (hook.get("server") and hook.get("tool")):
                        problems.append(f"{plugin}:{event}: an mcp_tool hook needs server and tool")
                    if not isinstance(hook.get("timeout", 1), (int, float)):
                        problems.append(f"{plugin}:{event}: timeout is not a number")
        if not declared and not problems:
            raise Skip("the build declares no hook (plugin.json has no extensions.com.openai.hooks path), so there is no declaration to parse")
        with ctx.app() as app:
            listed = plugin_hooks(app, ctx.sb)
        if len(listed) != declared and not problems:
            problems.append(f"the manifests declare {declared} hook(s) but codex lists {len(listed)}")
        return verdict(not problems, f"manifests parse; {declared} declared hook(s), codex lists {len(listed)}", "; ".join(problems))

    def server_start() -> tuple[Status, str]:
        started = ctx.clock()
        with ctx.start_mcp(ctx.server_env()) as mcp:
            info = mcp.initialize()
            tools = mcp.list_tools()
        took = ctx.clock() - started
        return verdict(bool(tools), f"{ctx.server_command()[0]} (version {info['serverInfo'].get('version')}, from {server_origin(ctx)}) "
                       f"answered initialize and listed {len(tools)} tools in {took:.2f} s with no engine", "tools/list returned no tool")

    ctx.part("base.config-load", PHASE, Tier.SETUP, config_load)
    ctx.part("base.declaration-parse", PHASE, Tier.SETUP, declaration_parse)
    ctx.part("base.server-start", PHASE, Tier.SETUP, server_start)


# ---------------------------------------------------------------------------------------------------------------------
# .3.5  MCP reload with unchanged configuration (Step 14, must pass)


def check_mcp_reload(ctx: Ctx) -> None:
    bead = BEAD["reload"]

    def reload() -> tuple[Status, str]:
        """The live-identity case without a prompt: the server is pointed at the stand-in engine, an explicit send succeeds,
        the reload is accepted, the same server processes are still there, and an explicit send still succeeds as the same
        identity (268-research-22: the reload does not restart the process)."""
        box, _ = ctx.fresh_home("reload")
        cmd = ctx.server_command(box)
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine:
            box.write_config(nexus_server_config(cmd, ctx.engine_server_env(engine)))
            with ctx.app(box) as app:
                thread, policy = ctx.thread(app, box, ctx.sandbox_for(bead), "mcp-reload")
                wait_for(ctx, lambda: {s["name"]: len(s.get("tools") or {}) for s in app.rpc("mcpServerStatus/list", {})["data"]}.get("nexus"), 20)
                before = call_ok(first := tool_call(app, thread, "mailbox_send", {"to": "i999", "body": "reload probe 1"}))
                pids_before = nx_pids(app)
                app.rpc("config/mcpServer/reload", {})
                app.drain(2)
                pids_after = nx_pids(app)
                after = call_ok(second := tool_call(app, thread, "mailbox_send", {"to": "i999", "body": "reload probe 2"}))
        identities = {i.identity for i in engine.issued}
        kept = len(pids_before & pids_after)
        good = before and after and kept == len(pids_before) > 0 and len(identities) == 1 and len(engine.mail) == 2
        return verdict(good, f"the reload was accepted; {kept} of {len(pids_before)} nx-mcp process(es) kept (268-research-22: not restarted); "
                       f"explicit sends before and after both reached the engine as {sorted(identities)[0]} (the thread ran under sandbox "
                       f"{policy['applied_sandbox']} with approval {policy['applied_approval']}, read back from thread/start)",
                       f"sends ok {before}/{after}; processes kept {kept} of {len(pids_before)}; identities {sorted(identities)}; "
                       f"mail {len(engine.mail)}; first {str(first)[:80]!r}; second {str(second)[:80]!r}")

    def delivery() -> tuple[Status, str]:
        ctx.turn_gate()
        started = ctx.clock()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, \
                ctx.turn_session("reload-turn", engine=engine, sandbox=ctx.sandbox_for(bead)) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            s.prompt("warm: bind the thread")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                first = peer.send(who, "phase3 marker A")
                mark = len(engine.unrouted)
                expect_delivery(engine, s.prompt("check mail before the reload"), first, "before the reload (control)", unrouted_before=mark)
                pids = nx_pids(s.app)
                generation_before = identity_generation(engine, who)
                s.app.rpc("config/mcpServer/reload", {})
                s.app.drain(2)
                window = ctx.clock()
                second = peer.send(who, "phase3 marker B")
                mark = len(engine.unrouted)
                after = s.prompt("check mail after the reload")
                expect_delivery(engine, after, second, "after the reload", unrouted_before=mark)
                generation_after = identity_generation(engine, who)
                reads = only_identity(engine, who, window, "after the reload")
                kept = len(pids & nx_pids(s.app))
                handled = who_handled(engine, s.tool_calls)
                state = next((m.state for m in engine.mail if m.id == second), "missing")
                sender = next((m.sender for m in engine.mail if m.id == second), None)
                label = reference_line(after.model_input, second)
        if not handled.ok:
            return Status.FAIL, (f"after the reload the peer's message {second[:12]} was shown, and mail was taken by a request that no "
                                 f"model tool call explains, so the hook (or the server it runs) took it: a peek must leave it "
                                 f"pending ({handled.describe(started)})")
        if state != "pending" and second not in {m for m, _ in handled.touched}:
            return Status.FAIL, f"after the reload the peer's message {second[:12]} is {state} on the engine and no request took it"
        if generation_before != generation_after:
            return Status.FAIL, (f"the identity's generation changed across the reload: {generation_before} before, "
                                 f"{generation_after} after")
        if not sender or label != f"Nexus mailbox reference {second} from {sender}":  # the product's confirmed form, exactly
            return Status.FAIL, (f"after the reload the reference to {second[:12]} did not name a confirmed sender "
                                 f"(expected from {sender}); the prompt carried {label!r}; the engine's session index "
                                 f"{dict(engine.session_index)}")
        taken = (f"no request outside the model's own tool calls touched it, and the model then took it itself ({handled.describe(started)})"
                 if handled.touched else f"stayed pending (unconsumed) on the engine: {handled.describe(started)}")
        return verdict(kept == len(pids) > 0,
                       f"after an unchanged-config reload {kept}/{len(pids)} servers were kept, {reads} mailbox read(s) carried the Codex "
                       f"thread's own identity {who}, and the next prompt showed a peer's message ({second[:12]}) that {taken}; "
                       f"the reference names a confirmed sender ({sender}), and the identity's generation matched before and after the "
                       f"reload ({generation_before}, the stand-in engine's holder record keyed on the stub process's host, pid and start); the thread ran under sandbox {s.policy['applied_sandbox']} with approval "
                       f"{s.policy['applied_approval']}, read back from thread/start; the input was observed through {s.observed_via}",
                       f"kept {kept}/{len(pids)}")

    ctx.part("mcp-reload", bead, Tier.PARTIAL, reload)
    ctx.part("mcp-reload:turn", bead, Tier.BEAD, delivery)


# ---------------------------------------------------------------------------------------------------------------------
# .3.6  App Server restart (Step 15): the bead and the RDR disagree


STEP15 = ("RDR-268 Step 15 asserts that the resumed thread takes its identity up again and receives the mail queued during the gap "
          "(resumable lease), with the two-process case deferred to Open Question 3; bead nexus-c6t9v.3.6 still asserts a new "
          "address and stranded mail (the launcher's behaviour). The RDR text governs. ")


def check_restart(ctx: Ctx) -> None:
    def restart() -> tuple[Status, str]:
        raise NotImplementedPart(STEP15 + "Blocked on nexus-c6t9v.2.20 (rebind on MCP start) and the Step 8 stacked review "
                                 "(nexus-c6t9v.2.17), and the harness has no App Server restart with a resumed thread yet.")

    ctx.part("app-restart", BEAD["restart"], Tier.BEAD, restart)


# ---------------------------------------------------------------------------------------------------------------------
# .3.7  resume, compaction and fork (Step 16)


def compaction_evidence(s: TurnSession, done: dict[str, Any], seen: int, requests: int, remote: int) -> str:
    """The compaction turn completed, and a compaction ran: Codex reported a ``contextCompaction`` item completed on the thread
    and, when the fixture model's requests are visible, the model was asked for it (a plain request or the remote-compaction
    route). Raises ``AssertionError`` otherwise: a prompt read after a turn that compacted nothing proves nothing about
    compaction."""
    status = str(done["params"].get("turn", {}).get("status"))
    if status != "completed":
        raise AssertionError(f"the compaction turn ended {status}: {str(done['params'].get('turn', {}).get('error'))[:160]}")
    items = [e for e in s.app.events[seen:] if e["method"] == "item/completed" and e["params"].get("threadId") == s.thread
             and e["params"].get("item", {}).get("type") == "contextCompaction"]
    if not items:
        raise AssertionError("the compaction turn completed but Codex reported no contextCompaction item: nothing was compacted")
    if s.ctx.observation == "model":
        asked, remote_asked = len(s.model) - requests, s.model.compactions - remote
        if asked + remote_asked < 1:
            raise AssertionError("Codex reported a compaction, but the fixture model saw no request for it")
        return (f"the compaction turn completed, Codex reported a contextCompaction item, and the fixture model saw {asked} request(s) "
                f"and {remote_asked} remote-compaction call(s) for it")
    return "the compaction turn completed and Codex reported a contextCompaction item (a real model's requests are not visible)"


def check_resume(ctx: Ctx) -> None:
    bead = BEAD["resume"]

    def thread_scope() -> tuple[Status, str]:
        with ctx.app() as app:
            first, second = (app.rpc("thread/start", {"cwd": str(ctx.sb.project), "sandbox": "read-only", "approvalPolicy": "never"})["thread"]["id"]
                             for _ in range(2))
            seen: dict[str, list[str]] = {}
            for name, thread in (("first", first), ("second", first), ("other", second)):
                call = tool_call(app, thread, "tuple_subscriptions")
                found = UUID.search(tool_text(call))
                if not found:
                    raise Skip(f"the tool error names no thread session id: {tool_text(call)[:140]}")
                seen.setdefault(name, []).append(found[1])
        return verdict(seen["first"] == seen["second"] and seen["first"][0] != seen["other"][0],
                       "nx-mcp-codex scopes by the calling thread: one thread keeps its session id across calls, a second thread gets "
                       "another (the owner-only read itself needs the turn parts)", f"session ids: {seen}")

    def compaction() -> tuple[Status, str]:
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("compaction", engine=engine) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            s.prompt("warm: bind the thread")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                before = peer.send(who, "phase3 marker before")  # sent first: an argument is evaluated before the call that uses it
                mark = len(engine.unrouted)
                expect_delivery(engine, s.prompt("check mail before"), before, "before compaction", unrouted_before=mark)
                seen, requests, remote = len(s.app.events), len(s.model), s.model.compactions
                s.app.rpc("thread/compact/start", {"threadId": s.thread})
                is_done = lambda m: m.get("method") == "turn/completed" and m.get("params", {}).get("threadId") == s.thread  # noqa: E731
                done = next((e for e in s.app.events[seen:] if is_done(e)), None) or s.app.until(is_done, 60)
                how = compaction_evidence(s, done, seen, requests, remote)
                window = ctx.clock()
                after = peer.send(who, "phase3 marker after")
                mark = len(engine.unrouted)
                expect_delivery(engine, s.prompt("check mail after compaction"), after, "after compaction", unrouted_before=mark)
                reads = only_identity(engine, who, window, "after compaction")
        return ok(f"{how}; after it the prompt read still delivered a new message ({after[:12]}), and {reads} mailbox read(s) "
                  f"carried the Codex thread's own identity {who}")

    def sibling(s: TurnSession, thread: str, name: str, policy: dict[str, str]) -> TurnSession:
        """Another thread of the same app server, the same home, hooks and model as ``s``."""
        return TurnSession(ctx, s.sb, s.app, s.model, thread, s.roots, name, policy)

    def resume_thread(s: TurnSession, label: str) -> None:
        answer = s.app.rpc("thread/resume", {"threadId": s.thread, "cwd": str(s.sb.project), "sandbox": READ_ONLY,
                                             "approvalPolicy": "never"})
        if answer["thread"]["id"] != s.thread:
            raise AssertionError(f"thread/resume answered thread {answer['thread']['id']}, not {s.thread}")
        got = applied_policy(answer)
        ctx.policies.append({"thread": label, "requested_sandbox": READ_ONLY, "requested_approval": "never",
                             "applied_sandbox": got["sandbox"], "applied_approval": got["approval"]})

    def unload_thread(ctx: Ctx, s: TurnSession) -> tuple[str, set[int]]:
        """Unload the thread. This build's ``thread/unsubscribe`` answers ``unsubscribed`` and leaves the thread in
        ``thread/loaded/list`` (probed 2026-12-18: still listed after 6 s, and a second call answers ``notSubscribed``), so it does
        not unload. What does: ending the App Server. Its process takes its loaded threads with it and the rollout stays on disk, so
        the server started next holds the thread as unloaded, and ``thread/loaded/list`` must not list it before the resume.
        The old App Server's nx-mcp children are waited for: while one is still live it holds the identity, so the resume's
        ``held`` is the designed behaviour, not a finding. Returns the status text and the pids still live after the wait."""
        old = nx_pids(s.app)
        s.app.__exit__(None, None, None)
        alive = _wait_gone(ctx, old)
        fresh = ctx.app(s.sb).__enter__()
        s.app = fresh
        if s.thread in fresh.rpc("thread/loaded/list", {}).get("data", []):
            raise AssertionError("the new App Server lists the thread as loaded before any resume")
        return ("the App Server ended and a new one started; thread/loaded/list was empty before the resume"
                + (f"; the old nx-mcp {sorted(alive)} was still live" if alive else "")), alive

    def unloaded_hook(s: TurnSession) -> Any:
        return [e.get("params", {}).get("run") for e in s.app.events if e.get("method") in ("hook/completed",)][-1:]

    def identities_since(engine: StubIdentityEngine, since_s: float) -> set[str | None]:
        return {engine.token_identity(r.token) for r in engine.peeks_since(since_s)}

    def mints(engine: StubIdentityEngine) -> int:
        return sum(1 for r in engine.requests if r.method == "POST" and r.path == "/v1/identity")

    def resume() -> tuple[Status, str]:
        """A loaded thread resumed in place, then an unloaded thread resumed: both keep the identity the thread bound, mint none,
        and a message sent after each resume reaches the next prompt through the owner's read."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("resume", engine=engine) as s:
            first_app = s.app
            try:
                bind_thread(ctx, s.app, s.thread, engine)
                s.prompt("warm: bind the thread")
                original, who = s.app, codex_identity(engine)
                with MailPeer(ctx, engine) as peer:
                    peer.send(who, "phase3 marker before the first resume")  # the peer's server binds its identity on its first call
                    minted, pids = mints(engine), nx_pids(s.app)  # so the mints counted from here are the thread's own
                    resume_thread(s, "resume-loaded")
                    window = ctx.clock()
                    loaded_mail = peer.send(who, "phase3 marker after resume of a loaded thread")
                    mark = len(engine.unrouted)
                    expect_delivery(engine, s.prompt("check mail after resume of a loaded thread"), loaded_mail, "after resume (loaded)",
                                    unrouted_before=mark)
                    loaded_reads = only_identity(engine, who, window, "after resume of a loaded thread")
                    if mints(engine) != minted:
                        raise AssertionError(f"resume of a loaded thread minted a new identity (mints {minted} -> {mints(engine)}, "
                                             f"nx-mcp pids {sorted(pids)} -> {sorted(nx_pids(s.app))})")
                    gen_before_unload = identity_generation(engine, who)
                    status, still_live = unload_thread(ctx, s)
                    if still_live:
                        # the old nx-mcp holds the identity, so the resume answers held: Step 8 option C, not a product failure, and
                        # not a pass either. The check ends here without running the unloaded resume.
                        return Status.INCONCLUSIVE, (f"{status}; the old holder is still live, so an unloaded resume would be held "
                                                     "(Step 8 option C); the unloaded half was not exercised and the verdict is not a pass")
                    resume_thread(s, "resume-unloaded")
                    window = ctx.clock()
                    unloaded_mail = peer.send(who, "phase3 marker after resume of an unloaded thread")
                    mark = len(engine.unrouted)
                    try:
                        expect_delivery(engine, s.prompt("check mail after resume of an unloaded thread"), unloaded_mail,
                                        "after resume (unloaded)", unrouted_before=mark)
                    except AssertionError as exc:
                        raise AssertionError(f"{exc}; engine requests since the resume: {[(round(r.at_s - window, 2), r.method, r.path, (r.body or {}).get('event')) for r in engine.requests if r.at_s >= window - 30]}"
                                             f"; startup events: {[e.get('params') for e in s.app.events if e.get('method') == 'mcpServer/startupStatus/updated'][-3:]}"
                                             f"; hook {str(unloaded_hook(s))[:400]}") from None
                    try:
                        unloaded_reads = only_identity(engine, who, window, "after resume of an unloaded thread")
                    except AssertionError as exc:
                        raise AssertionError(f"{exc}; engine requests since the resume: {[(round(r.at_s - window, 2), r.method, r.path, (r.body or {}).get('event')) for r in engine.requests if r.at_s >= window - 30]}"
                                             f"; startup events: {[e.get('params') for e in s.app.events if e.get('method') == 'mcpServer/startupStatus/updated'][-3:]}"
                                             f"; hook {str(unloaded_hook(s))[:300]}") from None
                    if mints(engine) != minted:
                        raise AssertionError("resume of an unloaded thread minted a new identity instead of binding the thread's own")
                    # the new App Server's stub binds on its first call (the prompt above), and the previous process is gone (the bind's
                    # holder_gone verdict): the seat moves one generation. The rule is the stand-in engine's, not the product's engine.
                    gen_after_resume = identity_generation(engine, who)
                    if gen_after_resume != gen_before_unload + 1:
                        raise AssertionError(f"the unloaded resume moved the generation {gen_before_unload} -> {gen_after_resume}, not "
                                             f"{gen_before_unload + 1} (the stand-in's holder_gone rule)")
            finally:
                if s.app is not first_app:  # the App Server started by unload_thread is this check's to end
                    s.app.__exit__(None, None, None)
        return ok(f"loaded: thread/resume in place, {loaded_reads} mailbox read(s) as {who}, a new message delivered; unloaded: "
                  f"{status}, then thread/resume on a new App Server, {unloaded_reads} read(s) as {who}, a new message delivered; no "
                  "identity minted in either case; the unloaded resume moved the generation by one (the stand-in's holder_gone rule, "
                  "checked against the stand-in's rule, not the product's engine)")

    def denial() -> tuple[Status, str]:
        """A second thread and a fork get no access to the first thread's mailbox through the owner-only read: their reads carry
        their own identity, and a message sent to the first thread's identity never reaches them. The first thread keeps its mail."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("denial", engine=engine) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            s.prompt("warm: bind the first thread")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                second_thread, second_policy = ctx.thread(s.app, s.sb, READ_ONLY, "second-thread")
                t2 = sibling(s, second_thread, "second-thread", second_policy)
                bind_thread(ctx, s.app, second_thread, engine)
                since = ctx.clock()
                t2.prompt("warm: the second thread binds its own identity")
                second_ids = identities_since(engine, since)
                if not second_ids or None in second_ids or who in second_ids or len(second_ids) != 1:
                    raise AssertionError(f"the second thread's reads carried {sorted(map(str, second_ids))}, not one identity of its own")
                (second_id,) = second_ids
                window = ctx.clock()
                first_mail = peer.send(who, "phase3 marker for the first thread, not the second")
                mark = len(engine.unrouted)
                p2 = t2.prompt("second thread check")
                if first_mail in p2.model_input:
                    raise AssertionError("the second thread was shown mail addressed to the first thread's identity")
                if who in identities_since(engine, window) or not identities_since(engine, window):
                    raise AssertionError("the second thread's read carried the first thread's identity, or no read was examined")
                expect_delivery(engine, s.prompt("first thread check after the second"), first_mail, "first thread after the second",
                                unrouted_before=mark)
                forked = s.app.rpc("thread/fork", {"threadId": s.thread, "cwd": str(s.sb.project), "sandbox": READ_ONLY,
                                                   "approvalPolicy": "never"})
                got = applied_policy(forked)
                ctx.policies.append({"thread": "fork", "requested_sandbox": READ_ONLY, "requested_approval": "never",
                                     "applied_sandbox": got["sandbox"], "applied_approval": got["approval"]})
                f = sibling(s, forked["thread"]["id"], "fork", {"applied_sandbox": got["sandbox"], "applied_approval": got["approval"]})
                bind_thread(ctx, s.app, forked["thread"]["id"], engine)
                window = ctx.clock()
                after_fork = peer.send(who, "phase3 marker for the parent, sent after the fork point")
                mark = len(engine.unrouted)
                p3 = f.prompt("fork check")
                if after_fork in p3.model_input:
                    raise AssertionError("the fork was shown a parent message sent after the fork point")
                fork_ids = identities_since(engine, window)
                if not fork_ids or who in fork_ids or None in fork_ids:
                    raise AssertionError(f"the fork's reads carried {sorted(map(str, fork_ids))}, not an identity of its own")
                (fork_id,) = fork_ids
                expect_delivery(engine, s.prompt("parent check after the fork"), after_fork, "parent after the fork", unrouted_before=mark)
        return ok(f"second thread: its own identity {second_id}, the first thread's new message did not reach it and the first thread "
                  f"still got its own; fork: its own identity {fork_id}, a parent message sent after the fork point did not reach it, "
                  "and the parent still got it. The fork's history carries the parent's earlier references; only what the fork's own "
                  "read returned counts, and the prompt input holds only what that prompt added")

    def stale(mode: str) -> tuple[Status, str]:
        """A read that passed its token check is held, then its binding changes: ``superseded`` (another process takes the seat,
        ``supersede``) or ``ended`` (the identity's seat ends, ``end_identity``). The engine's fence refuses the final check with
        409 ``generation_superseded`` or 409 ``identity_not_held`` (IdentityFence.java 136-151: 401 is expiry only). The prompt shows
        a notice and no data, the mail stays pending, and a process that takes the identity over reads it."""
        ctx.turn_gate()
        want = "generation_superseded" if mode == "superseded" else "identity_not_held"
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session(f"stale-{mode}", engine=engine) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            s.prompt("warm: bind the thread")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                pending_mail = peer.send(who, "phase3 marker behind a changed binding")
                engine.pause_reads(1)
                changed: list[int] = []

                def change_once_held() -> None:
                    if engine.wait_paused(60):
                        if mode == "superseded":
                            changed.append(engine.supersede(who))
                        else:
                            engine.end_identity(who)
                            changed.append(1)
                    engine.release_read()

                helper = threading.Thread(target=change_once_held, daemon=True)
                helper.start()
                p = s.prompt("check mail behind a changed binding")
                helper.join(90)
                if not changed or changed[0] < 1:
                    raise AssertionError("no read was held after its token check, so the binding was never changed")
                codes = [code for _, code in engine.finished]
                if codes != [409]:
                    raise AssertionError(f"the held read's final check answered {codes}, not 409")
                if engine.finished_errors != [want]:
                    raise AssertionError(f"the held read's final check refused with {engine.finished_errors}, not {want!r}")
                if pending_mail in p.model_input:
                    raise AssertionError("the held read with a changed binding returned the mail")
                if p.notices < 1:
                    raise AssertionError("the prompt showed no notice for the refused read")
                if pending_mail not in [m.id for m in engine.pending(who)]:
                    raise AssertionError("the mail left the pending list although no read was answered with it")
                # recoverable: a process takes the identity over and reads through it
                gen = identity_generation(engine, who)
                code, took = engine.handle("POST", f"/v1/identity/{who}/bind", None, {
                    "event": "takeover", "expected_generation": gen, "session_id": "recovery-session", "host": "recovery-host",
                    "pid": 1, "started_at": 1,
                    "proc_start": "2026-12-18T00:00:00Z"})
                if code != 200:
                    raise AssertionError(f"the recovering process could not take {who} over: {code} {took}")
                code, read = engine.handle("POST", "/v1/tuples/mailbox_peek", took["identity_token"], {})
                if code != 200 or pending_mail not in [m["id"] for m in read.get("messages", [])]:
                    raise AssertionError(f"after the takeover the identity's read answered {code} without the mail")
        return ok(f"the held read passed its token check, the binding changed ({mode}), and its final check answered 409 {want} with no "
                  f"rows; the prompt showed {p.notices} notice(s) and no reference; the mail stayed pending, and a takeover by another "
                  f"process read it back under {who}")

    def interrupt() -> tuple[Status, str]:
        """An interrupt during a held read, and after the hook's output with the model's reply held: each leaves the mail pending and
        visible to a read by its identity, and the next prompt after it delivers the mail (or, after the output, the read shows it)."""
        ctx.turn_gate()
        notes: list[str] = []
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("interrupt", engine=engine) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            s.prompt("warm: bind the thread")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                # during the read: the read is held, the turn is interrupted, the mail is still pending
                during_read = peer.send(who, "phase3 marker interrupted during the read")
                engine.mode = "hang"
                since = ctx.clock()
                turn_id = s.app.rpc("turn/start", {"threadId": s.thread, "input": [{"type": "text", "text": "interrupted during the read"}]})["turn"]["id"]
                end = since + 30
                while not engine.peeks_since(since) and ctx.clock() < end:
                    ctx.sleep(0.05)
                if not engine.peeks_since(since):
                    engine.mode = "ok"
                    raise AssertionError("the read never reached the engine, so there was no read to interrupt")
                s.app.rpc("turn/interrupt", {"threadId": s.thread, "turnId": turn_id})
                done = s.app.until(lambda m: m.get("method") == "turn/completed" and m.get("params", {}).get("threadId") == s.thread, 60)
                engine.mode = "ok"
                status = str(done["params"].get("turn", {}).get("status"))
                if status != "interrupted":
                    raise AssertionError(f"the interrupted turn ended {status!r}, not 'interrupted'")
                if during_read not in [m.id for m in engine.pending(who)]:
                    raise AssertionError("the mail left the pending list during an interrupted read")
                mark = len(engine.unrouted)
                healthy = s.prompt("prompt after the interrupted read")
                try:
                    expect_delivery(engine, healthy, during_read, "after the read was interrupted", unrouted_before=mark)
                except AssertionError as exc:
                    token = [i.token for i in engine.issued if i.identity == who][-1]
                    visible = [m["id"] for m in engine.handle("POST", "/v1/tuples/mailbox_peek", token, {})[1].get("messages", [])]
                    raise AssertionError(f"{exc}; engine requests since the interrupt: "
                                         f"{[(round(r.at_s - since, 2), r.method, r.path, r.body) for r in engine.requests if r.at_s >= since]}; "
                                         f"an unsince'd read by the identity shows the mail: {during_read in visible}; "
                                         f"hook run {str(healthy.hook)[:500]}") from None
                notes.append("during the read: turn interrupted, the mail pending, and the next prompt delivered it")
                # after the hook's output: the hook has run and reported the new reference, then the turn is interrupted. A fixture
                # model holds its reply, so the gate is the model's request; a real model's request is not seen, so the gate is the
                # hook's own completion carrying this reference, and the interrupt follows at once while the turn is still active.
                after_hook = peer.send(who, "phase3 marker interrupted after the hook output")
                real = ctx.real_model
                s.model.hold()
                try:
                    model_before = len(s.model)
                    since = ctx.clock()
                    turn_id = s.app.rpc("turn/start", {"threadId": s.thread, "input": [{"type": "text", "text": "interrupted after the hook"}]})["turn"]["id"]
                    end = since + 60

                    def hooked() -> bool:
                        return any(e.get("method") == "hook/completed" and e["_at"] >= since and after_hook in json.dumps(e) for e in s.app.events)

                    def turn_ended() -> bool:
                        return any(e.get("method") == "turn/completed" and e["_at"] >= since and e.get("params", {}).get("threadId") == s.thread
                                   for e in s.app.events)

                    def gate_open() -> bool:
                        # real: the hook completed with this reference in its output. fixture: the fixture model holds its request,
                        # which it took after the hook completed (the fixture's hook event does not carry the reference id)
                        if real:
                            return hooked()
                        return len(s.model) > model_before

                    while ctx.clock() < end and not turn_ended() and not gate_open():
                        s.app.drain(0.05)  # pumps the inbox: AppServer.events grows only while something reads it
                    if turn_ended():
                        if not real:
                            raise AssertionError("the fixture turn ended before the interrupt was sent")
                        ended = [e for e in s.app.events if e.get("method") == "turn/completed" and e["_at"] >= since]
                        status_early = str(ended[0].get("params", {}).get("turn", {}).get("status"))
                        return Status.INCONCLUSIVE, (f"the turn ended {status_early!r} before the interrupt was sent, so the interrupt "
                                                     "after the hook was not exercised; the verdict is not a pass")
                    if not gate_open() and real:
                        s.app.rpc("turn/interrupt", {"threadId": s.thread, "turnId": turn_id})
                        return Status.INCONCLUSIVE, ("a real model turn did not report the mail to the hook within 60 s, so there was no "
                                                     "output to interrupt after; the verdict is not a pass")
                    if not gate_open():
                        raise AssertionError("the hook never reported the mail after the turn began, so there was no output to interrupt after; "
                                             f"events since the turn: {[e.get('method') for e in s.app.events if e.get('_at', 0) >= since]}; "
                                             f"model requests since: {len(s.model) - model_before}")
                    s.app.rpc("turn/interrupt", {"threadId": s.thread, "turnId": turn_id})
                    done = s.app.until(lambda m: m.get("method") == "turn/completed" and m.get("params", {}).get("threadId") == s.thread, 60)
                finally:
                    s.model.release()
                status = str(done["params"].get("turn", {}).get("status"))
                handling = who_handled(engine, s.tool_calls, since)
                if any(m == after_hook for m, _t, _tool in handling.by_model):
                    return Status.INCONCLUSIVE, (f"the turn ended {status!r} and a model tool call touched the mail after the hook; "
                                                 "that is the model's own consumption, so the interrupt verdict is not a pass")
                if status != "interrupted":
                    if real:
                        return Status.INCONCLUSIVE, (f"the turn ended {status!r} before the interrupt took effect; the verdict is not a pass")
                    raise AssertionError(f"the turn interrupted after the hook ended {status!r}, not 'interrupted'")
                if any(m == after_hook for m, _t in handling.unexplained):
                    raise AssertionError("a request that no model tool call explains took the mail sent after the hook")
                if after_hook not in [m.id for m in engine.pending(who)]:
                    raise AssertionError("the mail left the pending list after an interrupt that followed the hook")
                token = [i.token for i in engine.issued if i.identity == who][-1]
                code, read = engine.handle("POST", "/v1/tuples/mailbox_peek", token, {})
                if code != 200 or after_hook not in [m["id"] for m in read.get("messages", [])]:
                    raise AssertionError("the mail sent before the interrupted prompt is not visible to a read by its identity")
                # The interrupted turn's hook already showed the reference (its read advanced the thread's cursor past it), so the
                # next prompt may not repeat it. The contract is one of the two: the next prompt delivers it, or the interrupted
                # turn's input carried it. In real mode the model's input is not seen, so the hook's completed output stands in.
                shown_before = after_hook in s.model.inputs_since(model_before) if not real else hooked()
                mark = len(engine.unrouted)
                again = s.prompt("prompt after the interrupt after the hook")
                delivered = after_hook in again.model_input
                if not delivered and not shown_before:
                    raise AssertionError(f"after the interrupt that followed the hook, neither the interrupted turn nor the next prompt "
                                         f"carried the reference {after_hook[:12]}")
                if delivered:
                    notes.append("after the hook: the turn was interrupted, the mail stayed pending and visible to a read by its identity, "
                                 "and the next prompt delivered it")
                elif real:
                    notes.append("after the hook: the turn was interrupted, the mail stayed pending and visible to a read by its identity; "
                                 "the hook reported the reference before the interrupt (the model's input is not visible in real mode), "
                                 "and the next prompt did not repeat it (the thread's cursor is past it)")
                else:
                    notes.append("after the hook: the turn was interrupted, the mail stayed pending and visible to a read by its identity; "
                                 "the interrupted turn's own input carried the reference, and the next prompt did not repeat it (the "
                                 "thread's cursor is past it)")
        return ok("; ".join(notes))

    def child() -> tuple[Status, str]:
        """A child thread started under a read-only parent reaches its own identity, not the parent's, and its prompt read delivers
        mail sent to that identity; the parent keeps its own."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("child-parent", engine=engine) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            s.prompt("warm: bind the read-only parent")
            parent_id = codex_identity(engine)
            child_thread, child_policy = ctx.thread(s.app, s.sb, READ_ONLY, "child")
            c = sibling(s, child_thread, "child", child_policy)
            bind_thread(ctx, s.app, child_thread, engine)
            since = ctx.clock()
            c.prompt("warm: the child binds its own identity")
            child_ids = identities_since(engine, since)
            if not child_ids or None in child_ids or len(child_ids) != 1:
                raise AssertionError(f"the child's reads carried {sorted(map(str, child_ids))}, not one identity of its own")
            (child_id,) = child_ids
            if child_id == parent_id:
                raise AssertionError("the child reached the parent's identity")
            with MailPeer(ctx, engine) as peer:
                child_mail = peer.send(child_id, "phase3 marker for the child under a read-only parent")
                mark = len(engine.unrouted)
                expect_delivery(engine, c.prompt("child check"), child_mail, "the child under a read-only parent", unrouted_before=mark)
                parent_mail = peer.send(parent_id, "phase3 marker for the read-only parent")
                mark = len(engine.unrouted)
                expect_delivery(engine, s.prompt("parent check"), parent_mail, "the read-only parent", unrouted_before=mark)
        return ok(f"the harness-started thread under the read-only parent's policy read as its own identity {child_id} (the parent is "
                  f"{parent_id}); a message sent to the child reached its prompt, and the parent still got its own. This is not a "
                  "spawn_agent child: that needs a model tool call the fixture model cannot make")

    ctx.part("resume-compact-fork:thread-scope", bead, Tier.PARTIAL, thread_scope)
    ctx.part("resume-compact-fork:compaction", bead, Tier.BEAD, compaction)
    ctx.part("resume-compact-fork:resume", bead, Tier.BEAD, resume)
    ctx.part("resume-compact-fork:fork-second-thread", bead, Tier.BEAD, denial)
    ctx.part("resume-compact-fork:stale-binding", bead, Tier.BEAD, lambda: stale("superseded"))
    ctx.part("resume-compact-fork:stale-revoked", bead, Tier.BEAD, lambda: stale("ended"))
    ctx.part("resume-compact-fork:interrupt", bead, Tier.BEAD, interrupt)
    ctx.part("resume-compact-fork:child-read-only", bead, Tier.PARTIAL, child)


# ---------------------------------------------------------------------------------------------------------------------
# .3.8  failure checks with no open decision (Step 17)

THREAD_META = {"threadId": PROBE_THREAD}


def check_nexus_unavailable(ctx: Ctx) -> None:
    bead = BEAD["fail"]

    def states(tool: str, bounded: bool) -> tuple[Status, str]:
        """Start the server against no endpoint, a refused port and a silent port, and call ``tool`` as a thread (``_meta.threadId``
        is what sends a call to the engine; without it every state returns the same session-id error). A hung state must show a
        connection the stand-in accepted. With ``bounded`` the reply must arrive inside the read deadline plus margin, be the
        fixed notice, and not be an error result."""
        notes: list[str] = []
        with SilentListener(ctx.clock) as refused:
            refused_env = ctx.engine_server_env(refused)
        with SilentListener(ctx.clock) as hung:  # the first listener is closed now: its port refuses
            pairs = (("none", ctx.server_env()), ("refused", refused_env), ("hang", ctx.engine_server_env(hung)))
            for state, env in pairs:
                with ctx.start_mcp(env) as mcp:
                    mcp.initialize()
                    started = ctx.clock()
                    ident = mcp.call_async(tool, meta=THREAD_META)
                    asked = ctx.clock()
                    mcp.request("tools/list", timeout=5)  # the server must answer while the call is stuck or failing
                    answered = ctx.clock() - asked
                    wait = ctx.read_deadline_s + READ_MARGIN_S if bounded else 12.0
                    try:
                        result = mcp.reply(ident, max(0.05, wait - (ctx.clock() - started)))
                        text, took = tool_text(result), ctx.clock() - started
                    except Exception as exc:  # noqa: BLE001
                        if bounded:
                            return Status.FAIL, f"{state}: {tool} gave no reply in {wait:.2f} s: {exc}"
                        result, text, took = {}, f"still pending after {wait:.0f} s (the server keeps trying the engine)", ctx.clock() - started
                    if state == "hang" and not hung.accepted:
                        return Status.FAIL, f"hang: the server never connected to the silent engine (the call went nowhere): {text[:90]!r}"
                    if bounded and (result.get("isError") or not NOTICE_RE.search(text)):
                        return Status.FAIL, f"{state}: {tool} did not return the fixed notice as a normal result: {str(result)[:140]!r}"
                    notes.append(f"{state}: {took:.2f} s, {len(hung.accepted) if state == 'hang' else 0} connection(s), {text[:60]!r}"
                                 f" (tools/list {answered:.2f} s meanwhile)")
        return ok("; ".join(notes))

    def peek() -> tuple[Status, str]:
        if "mailbox_peek" not in ctx.caps.tools:
            raise Skip("build has no mailbox_peek tool")
        return states("mailbox_peek", bounded=True)

    def turn() -> tuple[Status, str]:
        """In a thread: a down engine (503) and a hung engine each give the fixed notice inside the read deadline, the turn
        completes, the peer's message is neither shown nor consumed, and the first healthy prompt after the outage delivers it."""
        ctx.turn_gate()
        notes: list[str] = []
        limit = ctx.read_deadline_s + READ_MARGIN_S
        started = ctx.clock()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("unavailable-turn", engine=engine) as s:
            bind_thread(ctx, s.app, s.thread, engine)
            s.prompt("warm: bind the thread")
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                waiting: list[str] = []
                for mode in ("down", "hang"):
                    waiting.append(mail := peer.send(who, f"phase3 pending during {mode}"))
                    engine.mode = mode
                    p = s.prompt(f"prompt with the engine {mode}")
                    engine.mode = "ok"
                    if not p.hook_ran or p.latency_s is None or p.latency_s > limit or p.notices < 1:
                        return Status.FAIL, (f"{mode}: hook {p.hook_status} in {fmt_s(p.latency_s)} (limit {limit:.2f} s), "
                                             f"{p.notices} new notice(s) reached the model")
                    if mail in p.model_input:
                        return Status.FAIL, f"{mode}: the reference of {mail[:12]} reached the model although the read failed"
                    if (taken := mail_taken(engine, who, waiting, s.tool_calls, started)).why:
                        return Status.FAIL, f"{mode}: {taken.why}"
                    notes.append(f"{mode}: {p.notices} notice(s) in {p.latency_s:.2f} s")
                mark = len(engine.unrouted)
                healthy = s.prompt("healthy prompt after the outage")
                taken = mail_taken(engine, who, waiting, s.tool_calls, started)
                if taken.why:
                    return Status.FAIL, taken.why
                if missing := [m[:12] for m in waiting if m not in healthy.model_input]:  # the model's claim comes after the hook's context
                    if engine.unrouted_since(mark):
                        raise NotImplementedPart(f"the recovery read went to {sorted(set(engine.unrouted_since(mark)))}, which the stand-in does not serve")
                    return Status.FAIL, f"after the outage the healthy prompt did not deliver {missing} (hook {healthy.hook_status})"
                if healthy.notices:
                    return Status.FAIL, f"the healthy prompt after the outage still showed {healthy.notices} notice(s)"
        kept = (f"; the model then took {len(taken.by_model)} of them itself ({taken.handled.describe(started)})" if taken.by_model else "")
        return ok("; ".join(notes) + f"; the {len(waiting)} messages stayed pending through the outage and the first healthy prompt delivered "
                  f"both (the hook's reads took nothing){kept}")

    ctx.part("nexus-unavailable", bead, Tier.PARTIAL, lambda: states("tuple_subscriptions", bounded=False))
    ctx.part("nexus-unavailable:peek", bead, Tier.PARTIAL, peek)
    ctx.part("nexus-unavailable:turn", bead, Tier.BEAD, turn)


def check_cold_start(ctx: Ctx) -> None:
    bead = BEAD["fail"]

    def cold() -> tuple[Status, str]:
        started = ctx.clock()
        with ctx.start_mcp(ctx.server_env()) as mcp:
            mcp.initialize()
            to_init = ctx.clock() - started
            mcp.list_tools()
            to_tools = ctx.clock() - started
        var = ctx.sb.variant("cold")
        status: dict[str, Any] | None = None
        with ctx.app(var) as app:
            app.rpc("thread/start", {"cwd": str(var.project), "sandbox": "read-only", "approvalPolicy": "never"})
            wait_for(ctx, lambda: app.drain(0.5) or startup_status(app, "nexus", ("ready",)), 30)
            status = startup_status(app, "nexus", ("ready",))
        ms = (status or {}).get("durationMs")
        if not isinstance(ms, (int, float)):
            return Status.FAIL, f"codex reported no ready duration for the nexus server: {status}"
        fits = to_init <= ctx.hook_timeout_s and ms / 1000 <= ctx.hook_timeout_s
        return verdict(fits, f"cold nx-mcp-codex: initialize {to_init:.2f} s, tools/list {to_tools:.2f} s; codex reports nexus ready "
                       f"in {ms:.0f} ms; hook timeout {ctx.hook_timeout_s} s", f"cold start does not fit the {ctx.hook_timeout_s} s "
                       f"hook timeout: initialize {to_init:.2f} s, codex ready {ms} ms")

    def turn() -> tuple[Status, str]:
        """No Step 2 figures exist yet (nexus-c6t9v.1.6 and .1.18), so this part measures the first prompt's hook latency in a
        fresh home itself. The thread has made no tool call, so what is timed is the mail check of a thread with no identity
        (RDR-268): one lookup in the engine's session index that finds nothing, with no bind and no mailbox read. It is NOT a
        cold start of the server: Codex starts MCP servers when the thread starts, so on the fixture the server is already warm
        when the first hook runs (the hook reads about 0 s). The cold figure is the ``cold-start`` part's initialize time and
        Codex's reported ready time."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("cold-turn", engine=engine) as s:
            p = s.prompt("first prompt of a fresh thread")
        good = p.hook_ran and p.latency_s is not None and p.latency_s <= ctx.hook_timeout_s
        return verdict(good, f"the first prompt's hook {p.hook_status} in {fmt_s(p.latency_s)} (timeout {ctx.hook_timeout_s} s); the "
                       "server was already started with the thread, so this is the first-prompt latency, not a cold start (see cold-start)",
                       f"first-prompt hook {p.hook_status}, duration {fmt_s(p.latency_s)}: it did not complete inside {ctx.hook_timeout_s} s")

    def unbound() -> tuple[Status, str]:
        """A thread that has only taken prompts has no identity (RDR-268, nexus-fban1): two prompts of a fresh thread ask the
        engine's session index and get nothing issued. Its first nexus tool call binds it, and the next prompt shows the mail a
        peer then sends it."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, ctx.turn_session("unbound-turn", engine=engine) as s:
            ran = [s.prompt(f"prompt {n} of a thread that has made no tool call").hook_ran for n in (1, 2)]
            asked = sum(r.method == "GET" and r.path.startswith("/v1/identity/sessions/") for r in engine.requests)
            if not all(ran) or not asked:
                return Status.FAIL, (f"the prompt hook did not reach the engine (ran {ran}, {asked} session lookup(s)), so "
                                     "whether a prompt creates an identity was not examined")
            if engine.issued:
                return Status.FAIL, (f"two prompts of a thread that made no tool call were issued {len(engine.issued)} identity "
                                     f"token(s): {sorted({i.identity for i in engine.issued})}")
            bind_thread(ctx, s.app, s.thread, engine)
            who = codex_identity(engine)
            with MailPeer(ctx, engine) as peer:
                mail = peer.send(who, "phase3 marker for a thread just bound")
                mark = len(engine.unrouted)
                expect_delivery(engine, s.prompt("check mail after the first tool call"), mail, "after the first tool call",
                                unrouted_before=mark)
        return verdict(True, f"two prompts asked the session index {asked} time(s) and were issued no identity token; after the "
                       f"thread's first tool call it was {who}, and the next prompt showed a peer's message ({mail[:12]})", "")

    ctx.part("cold-start", bead, Tier.PARTIAL, cold)
    ctx.part("cold-start:turn", bead, Tier.BEAD, turn)
    ctx.part("cold-start:unbound", bead, Tier.BEAD, unbound)


NEVER_READY = ('\n[mcp_servers.nexus]\ncommand = {py}\nargs = ["-c", "import sys; sys.stdin.read()"]\nstartup_timeout_sec = {t}\n')


def check_never_ready(ctx: Ctx) -> None:
    bead = BEAD["fail"]
    startup_s = 3

    def never_ready() -> tuple[Status, str]:
        var = ctx.sb.variant("never-ready")
        var.write_config(NEVER_READY.format(py=json.dumps(sys.executable), t=startup_s))
        status: dict[str, Any] | None = None
        with ctx.app(var) as app:
            app.rpc("thread/start", {"cwd": str(var.project), "sandbox": "read-only", "approvalPolicy": "never"})
            status = wait_for(ctx, lambda: app.drain(0.5) or startup_status(app, "nexus", ("failed", "ready")), startup_s + 12)
            responsive = app.rpc("hooks/list", {"cwds": [str(var.project)]}).get("data") is not None
            skills = app.rpc("skills/list", {"cwds": [str(var.project)]})
        if not status:
            return Status.FAIL, f"codex reported no startup outcome for a never-ready server within {startup_s + 12} s"
        n_skills = sum(len(g.get("skills", [])) for g in skills.get("data", []))
        return verdict(status.get("status") == "failed" and responsive and n_skills > 0,
                       f"a server that never answers initialize was reported failed after {status.get('durationMs')} ms "
                       f"(startup_timeout_sec {startup_s}); the app server stayed responsive and listed {n_skills} skills",
                       f"startup outcome {status}; responsive={responsive}; skills={n_skills}")

    def turn() -> tuple[Status, str]:
        """With the nexus server never ready, the hook cannot read: the prompt must still complete and its hook end inside the
        hook timeout."""
        ctx.turn_gate()
        cfg = NEVER_READY.format(py=json.dumps(sys.executable), t=startup_s)
        with ctx.turn_session("never-ready-turn", server_config=cfg) as s:
            p = s.prompt("prompt while the nexus server never answers", timeout=120)
        limit = ctx.hook_timeout_s + 0.5
        good = p.latency_s is not None and p.latency_s <= limit and p.hook_status != "missing"
        return verdict(good, f"the prompt completed with the nexus server never ready; its hook ended {p.hook_status} in "
                       f"{fmt_s(p.latency_s)} (limit {limit:.1f} s)", f"hook {p.hook_status}, duration {fmt_s(p.latency_s)} (limit {limit:.1f} s)")

    ctx.part("never-ready", bead, Tier.PARTIAL, never_ready)
    ctx.part("never-ready:turn", bead, Tier.BEAD, turn)


# -- modified hook (trust lapses) -------------------------------------------------------------------------------------


FIXTURE_HOOK = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "sh \"${PLUGIN_ROOT}/hooks/probe.sh\"", "timeout": 3}]}]}}


def write_fixture_marketplace(root: Path) -> Path:
    """A one-plugin marketplace that declares one prompt hook the way RDR-268 Step 1 does (explicit manifest path)."""
    (root / ".agents/plugins").mkdir(parents=True)
    plugin = root / "probe"
    (plugin / "hooks").mkdir(parents=True)
    (root / ".agents/plugins/marketplace.json").write_text(json.dumps({
        "name": "p3-fixture", "interface": {"displayName": "Phase 3 fixture"},
        "plugins": [{"name": "probe", "source": {"source": "local", "path": "./probe"},
                     "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"}]}))
    (plugin / "plugin.json").write_text(json.dumps({
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json", "name": "probe", "version": "0.0.1",
        "description": "Phase 3 fixture", "extensions": {"com.openai": {"hooks": "./hooks/hooks.json"}}}))
    (plugin / "hooks/hooks.json").write_text(json.dumps(FIXTURE_HOOK))
    (plugin / "hooks/probe.sh").write_text("#!/bin/sh\necho '{}'\n")
    return root


def prompt_hook_entry(listed: list[dict[str, Any]]) -> dict[str, Any]:
    """The listed hook a prompt's mailbox read runs through: the ``UserPromptSubmit`` hook that calls ``mailbox_peek`` (the first
    by display order, when a build declares it twice), else the only prompt hook. A build with several prompt hooks and none that
    calls ``mailbox_peek`` raises: which one to edit would be a guess."""
    prompt = sorted((h for h in listed if prompt_event(h)), key=lambda h: int(h.get("displayOrder", 0)))
    chosen = [h for h in prompt if h.get("tool") == "mailbox_peek"] or (prompt if len(prompt) == 1 else [])
    if not chosen:
        raise AssertionError(f"no UserPromptSubmit hook calls mailbox_peek and the build lists {len(prompt)} prompt hook(s): the hook "
                             "to edit is ambiguous")
    return chosen[0]


def same_hook(listed: list[dict[str, Any]], target: dict[str, Any]) -> dict[str, Any]:
    """``target`` in a later listing: by its key (plugin, file, event, group, index), else by file and display order."""
    for h in listed:
        if h.get("key") == target.get("key"):
            return h
    for h in listed:
        if (h.get("sourcePath"), h.get("displayOrder")) == (target.get("sourcePath"), target.get("displayOrder")):
            return h
    raise AssertionError(f"the hook {target.get('key')!r} is no longer listed after the edit")


def trust_lifecycle(ctx: Ctx, sb: Sandbox, edit: Any) -> str:
    """untrusted -> trusted (by exact hash) -> modified after ``edit`` of the prompt hook; returns a description or raises
    ``AssertionError``. The edited hook's own trust must read ``modified``. The other hooks of the plugin are reported, not
    asserted: Codex hashes a plugin's contents as a whole, so an edit may lapse its other hooks too, and no check rests on that."""
    def listing() -> list[dict[str, Any]]:
        with ctx.app(sb) as app:
            return plugin_hooks(app, sb)
    first = listing()
    assert first, "codex lists no plugin hook"
    assert all(h["trustStatus"] == "untrusted" for h in first), f"a fresh hook is not untrusted: {[h['trustStatus'] for h in first]}"
    sb.write_config(trust_block(first))
    trusted = listing()
    assert all(h["trustStatus"] == "trusted" for h in trusted), f"exact trust did not enable: {[h['trustStatus'] for h in trusted]}"
    target = prompt_hook_entry(trusted)
    what = edit(target)
    after = listing()
    mine = same_hook(after, target)
    assert mine["trustStatus"] == "modified", (f"{what} left the hook {target['key']} at {mine['trustStatus']} "
                                               f"(all hooks: {[(h['key'], h['trustStatus']) for h in after]})")
    others = sorted({h["trustStatus"] for h in after if h is not mine})
    return f"{what} ({len(after) - 1} other hook(s) of the build{', now ' + '/'.join(others) if others else ''})"


def plugin_root_of(path: Path) -> Path:
    """The plugin directory that holds ``path``: the nearest parent with a ``plugin.json``."""
    return next((p for p in path.parents if (p / "plugin.json").is_file()), path.parent.parent)


def edit_prompt_hook(entry: dict[str, Any]) -> str:
    """Edit the one hook ``entry`` names (its key says which group and position of its event in ``hooks.json``): the script it
    runs when that is a command hook running a file in the plugin, else its own timeout. No other hook is touched, so on a build
    with several hooks it is THIS hook whose trust the check then reads."""
    path = Path(str(entry["sourcePath"]))
    data = json.loads(path.read_text(encoding="utf-8"))
    found = re.search(r":(\d+):(\d+)$", str(entry.get("key", "")))
    assert found, f"the hook key {entry.get('key')!r} names no group and position"
    event = next((e for e in data["hooks"] if e.lower() == str(entry.get("eventName", "")).lower()), None)
    assert event, f"{path.name} declares no {entry.get('eventName')} hook"
    hook = data["hooks"][event][int(found[1])]["hooks"][int(found[2])]
    assert hook.get("tool") == entry.get("tool") and hook.get("type") == {"mcpTool": "mcp_tool", "command": "command"}.get(
        str(entry.get("handlerType")), hook.get("type")), f"{path.name} {event}[{found[1]}][{found[2]}] is not the hook {entry['key']}: {hook}"
    root = str(plugin_root_of(path))
    command = str(entry.get("command") or hook.get("command") or "").replace("${PLUGIN_ROOT}", root).replace("${CLAUDE_PLUGIN_ROOT}", root)
    script = next((Path(w) for w in command.replace('"', " ").split() if w.endswith(".sh") and Path(w).is_file()), None)
    if script is not None:
        script.write_text(script.read_text(encoding="utf-8") + "# edited by phase3 checks\n", encoding="utf-8")
        return f"editing {script.name}, the script of the {entry['key']} hook"
    hook["timeout"] = int(hook.get("timeout", 3)) + 1
    path.write_text(json.dumps(data), encoding="utf-8")
    return f"editing the timeout of the {entry['key']} hook in {path.name}"


def check_modified_hook(ctx: Ctx) -> None:
    bead = BEAD["fail"]

    def control() -> tuple[Status, str]:
        # An empty home: the build's own plugins would add their hooks to the listing.
        only = ctx.sb.variant("modified-hook-control", empty=True)
        only.install(marketplace_of(write_fixture_marketplace(only.work / "fixture-market")), plugins=["probe"])
        what = trust_lifecycle(ctx, only, edit_prompt_hook)
        return ok(f"a fixture plugin hook goes untrusted -> trusted -> modified after {what} (268-research-2 on this codex)")

    def build() -> tuple[Status, str]:
        if why := skip_reason_for_hook(ctx.caps, "UserPromptSubmit"):
            raise Skip(why)
        box, _ = ctx.fresh_home("modified-hook-build")
        what = trust_lifecycle(ctx, box, edit_prompt_hook)
        return ok(f"the build's prompt hook goes untrusted -> trusted -> modified after {what}")

    def turn() -> tuple[Status, str]:
        """After the installed prompt hook (the ``mailbox_peek`` one) is edited its trust lapses: a prompt must still complete, the
        hook must not run (Codex 0.178 reports it ``failed`` with a zero duration and "hook approval required", or nothing at all;
        ``completed`` is a run), the engine must see no mailbox read, and neither a notice nor the reference of a message addressed
        to the new thread's own identity reaches the model."""
        ctx.turn_gate()
        with FixtureModel() as model, StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine:
            box, roots = ctx.prepared_home("modified-turn", model, engine=engine)
            with ctx.app(box) as app:
                thread, policy = ctx.thread(app, box, None, "modified-warm")
                warm = TurnSession(ctx, box, app, model, thread, roots, "modified-warm", policy).prompt("warm: the hook runs while it is trusted")
                target = prompt_hook_entry(plugin_hooks(app, box))
            if not warm.hook_ran:
                return Status.FAIL, "the trusted hook did not run on the warm prompt, so a later silence would prove nothing"
            what = edit_prompt_hook(target)
            edited_at = ctx.clock()
            with ctx.app(box) as app:
                thread, policy = ctx.thread(app, box, None, "modified-after")
                session = TurnSession(ctx, box, app, model, thread, roots, "modified-after", policy)
                # Bind the new thread's identity by an explicit send, so the mail below is addressed to an identity that a running
                # hook WOULD read: a message to the old thread's identity could never show up, hook or no hook.
                if not call_ok(tool_call(app, thread, "mailbox_send", {"to": "i999", "body": "phase3 bind"})):
                    return Status.FAIL, "an explicit mailbox_send from the new thread failed, so it has no identity to mail"
                who = str(engine.mail[-1].sender)
                with MailPeer(ctx, engine) as peer:
                    mail = peer.send(who, "phase3 marker for a hook that will not run")
                after = session.prompt("prompt after the hook was edited")
                mine = same_hook(plugin_hooks(app, box), target)
            reads = engine.peeks_since(edited_at)
            entries = "; ".join(str(e.get("text", e)) for e in (after.hook or {}).get("entries", []))[:100]
        bad = []
        if mine["trustStatus"] != "modified":
            bad.append(f"the edited hook's trust is {mine['trustStatus']}, not modified")
        if after.hook_ran:
            bad.append("Codex reports the hook completed: it ran")
        if reads:
            bad.append(f"the engine saw {len(reads)} mailbox read(s) after the edit")
        if mail in after.model_input:
            bad.append("the pending message's reference reached the model")
        if after.notices:
            bad.append(f"{after.notices} notice(s) reached the model")
        return verdict(not bad, f"after {what} that hook is modified and did not run (Codex: {after.hook_status}, {fmt_s(after.latency_s)}"
                       f"{', ' + repr(entries) if entries else ''}); the engine saw no read, a message waiting for the new thread's own "
                       f"identity {who} stayed unshown, and the prompt completed (observed through {session.observed_via})",
                       f"after {what}: " + "; ".join(bad))

    ctx.part("modified-hook:codex-control", bead, Tier.CONTROL, control)
    ctx.part("modified-hook", bead, Tier.BEAD, build)
    ctx.part("modified-hook:turn", bead, Tier.BEAD, turn)


# -- dropped role ---------------------------------------------------------------------------------------------------------


GOOD_ROLE = 'name = "probe_ok"\ndescription = "valid role"\ndeveloper_instructions = "Answer ok."\n'
BAD_ROLE = GOOD_ROLE.replace("probe_ok", "probe_color") + 'color = "red"\n'
MALFORMED = re.compile(r"Ignoring malformed agent role definition.*probe-color\.toml.*unknown field .color.", re.S)
CLAUDE_ONLY = r"^(color|effort|version|memory|disallowedTools|omitClaudeMd)\s*="


def check_dropped_role(ctx: Ctx) -> None:
    bead = BEAD["fail"]

    def control() -> tuple[Status, str]:
        var = ctx.sb.variant("dropped-role")
        agents = var.project / ".codex" / "agents"
        agents.mkdir(parents=True)
        (agents / "probe-ok.toml").write_text(GOOD_ROLE)
        (agents / "probe-color.toml").write_text(BAD_ROLE)
        var.write_config(f"\n[projects.{json.dumps(str(var.project))}]\ntrust_level = \"trusted\"\n")  # untrusted projects load no roles
        log_path = var.logs / "app-server.log"
        with ctx.app(var) as app:
            app.rpc("thread/start", {"cwd": str(var.project), "sandbox": "read-only", "approvalPolicy": "never"})
            app.rpc("config/read", {"includeLayers": False, "cwd": str(var.project)})
            app.drain(2)
        text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        lines = [ln for ln in text.splitlines() if "malformed agent role" in ln]
        return verdict(bool(MALFORMED.search(text)) and not any("probe-ok" in ln for ln in lines),
                       f"a role file with a Claude-only key (color) is dropped and the only trace is {len(lines)} app server "
                       "stderr line (268-research-18); the valid role is not reported",
                       f"no 'Ignoring malformed agent role definition' line for probe-color.toml; stderr tail: {text[-300:]!r}")

    def build() -> tuple[Status, str]:
        profiles = [p for root in ctx.roots.values() for p in root.rglob("*.toml") if "agents" in p.parts]
        if not profiles:
            raise Skip("build ships no agent role profiles (RDR-268: the project-scoped profiles are not built)")
        bad = [p.name for p in profiles if re.search(CLAUDE_ONLY, p.read_text(encoding="utf-8"), re.M)]
        return verdict(not bad, f"{len(profiles)} shipped role profiles carry no Claude-only key",
                       f"role profiles with a Claude-only key (codex drops the whole role): {bad}")

    ctx.part("dropped-role:codex-control", bead, Tier.CONTROL, control)
    ctx.part("dropped-role", bead, Tier.BEAD, build)

