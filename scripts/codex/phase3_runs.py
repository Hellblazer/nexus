# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RDR-268 Phase 3 checks (nexus-c6t9v.3.5 to .3.12): their context, gates and implementations.

Every check is split into a part that needs no model turn, which runs for real, and a part that does, which runs only
with an auth file the caller passed and skips with a reason otherwise. A part returns ``(Status, reason)``; a part that
raises ``Skip`` skips, and any other exception is a failure (a harness error is never a pass).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from phase3_appserver import AppServer, hook_entries
from phase3_home import Capabilities, HomeError, Sandbox, declared_hooks, skip_reason_for_hook
from phase3_mcp import McpStdio, SilentListener, StubIdentityEngine, closed_port, engine_env, tool_text
from phase3_model import (BREAKER_FAILURES, BREAKER_SKIP_S, HOOK_TIMEOUT_S, READ_DEADLINE_S, PromptObservation,
                          Result, Skip, Status, ToolCall, verify_breaker_trace, verify_lapse_trace)

log = structlog.get_logger(__name__)

NO_AUTH = "no auth in throwaway CODEX_HOME (pass --auth-file)"
PHASE = "nexus-c6t9v.3"
#: Seconds of life the stand-in engine gives a token. The client stops sending a token in its last 5 s, so this leaves it
#: 5 s of use for the baseline call; the lapse then costs about this long in real time.
LEASE_LIFE_S = 10.0
#: A Codex thread id, as ``_meta.threadId`` carries it: the server binds one identity per thread.
PROBE_THREAD = "019b0000-aaaa-7bbb-8ccc-000000000001"
Part = Callable[[], tuple[Status, str]]


def ok(reason: str) -> tuple[Status, str]:
    return Status.PASS, reason


def verdict(condition: bool, good: str, bad: str) -> tuple[Status, str]:
    return (Status.PASS, good) if condition else (Status.FAIL, bad)


@dataclass
class Ctx:
    sb: Sandbox
    caps: Capabilities
    roots: dict[str, Path]
    dry_run: bool = False
    clock: Callable[[], float] = time.monotonic
    hook_timeout_s: float = HOOK_TIMEOUT_S
    read_deadline_s: float = READ_DEADLINE_S
    breaker_failures: int = BREAKER_FAILURES
    breaker_skip_s: float = BREAKER_SKIP_S
    primary_parent: Path | None = None
    engine_pid: int | None = None
    repo_root: Path | None = None
    #: The token life the stand-in engine grants in the lapsed-lease check, and the sleep it waits out the life with.
    lease_life_s: float = LEASE_LIFE_S
    sleep: Callable[[float], None] = time.sleep
    results: list[Result] = field(default_factory=list)

    def part(self, ident: str, bead: str, fn: Part) -> Result:
        started = self.clock()
        try:
            status, reason = fn()
        except Skip as exc:
            status, reason = Status.SKIP, str(exc)
        except Exception as exc:  # noqa: BLE001  (a harness error must fail the part, never end the run)
            log.warning("phase3_part_error", part=ident, error=repr(exc))
            status, reason = Status.FAIL, f"{type(exc).__name__}: {exc}"
        result = Result(ident, bead, status, reason, self.clock() - started)
        self.results.append(result)
        return result

    # -- gates ---------------------------------------------------------------------------------------------------

    def turn_gate(self, *, hook: str | None = "UserPromptSubmit", peek: bool = True, extra: str | None = None) -> None:
        """Raise ``Skip`` naming every reason a part that needs a model turn cannot run."""
        reasons: list[str] = []
        if hook and (why := skip_reason_for_hook(self.caps, hook)):
            reasons.append(why)
        if peek and "mailbox_peek" not in self.caps.tools:
            reasons.append("build has no mailbox_peek tool")
        if extra:
            reasons.append(extra)
        if not self.sb.has_auth:
            reasons.append(NO_AUTH)
        elif self.dry_run:
            reasons.append("dry-run: no model turns")
        if reasons or self.dry_run:
            raise Skip("; ".join(reasons) or "dry-run: no model turns")

    def server_env(self, state: str = "none", port: int | None = None, **extra: str) -> dict[str, str]:
        base = {"NX_MCP_HOST": "codex", **engine_env(state, port), **extra}
        return self.sb.env(base)

    def start_mcp(self, env: dict[str, str]) -> McpStdio:
        exe = self.sb.which("nx-mcp-codex")
        if not exe:
            raise Skip("nx-mcp-codex not found on PATH (pass --bin-dir)")
        return McpStdio([exe], env, self.sb.project, clock=self.clock)

    def app(self, sb: Sandbox | None = None, *extra: str) -> AppServer:
        box = sb or self.sb
        assert box.codex is not None
        return AppServer(box.codex, box.env(), box.project, box.logs / "app-server.log", extra_args=extra, clock=self.clock)


# ---------------------------------------------------------------------------------------------------------------------
# Turn helpers (used only with auth)


def run_turn(app: AppServer, thread: str, text: str, timeout: float = 240.0) -> list[dict[str, Any]]:
    """Send one prompt, wait for the turn to complete, and return the hook runs that finished during it."""
    before = len(app.events)
    app.rpc("turn/start", {"threadId": thread, "input": [{"type": "text", "text": text}]})
    app.until(lambda m: m.get("method") == "turn/completed" and m.get("params", {}).get("threadId") == thread, timeout)
    return [e["params"]["run"] for e in app.events[before:] if e["method"] == "hook/completed"]


def prompt_hook(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((r for r in runs if str(r.get("eventName", "")).lower() == "userpromptsubmit"), None)


def hook_turn(ctx: Ctx, sb: Sandbox, what: str) -> tuple[Status, str]:
    """One prompt in a fresh thread: it must complete, and its prompt hook must end inside the hook timeout."""
    ctx.turn_gate()
    with ctx.app(sb) as app:
        runs = run_turn(app, new_thread(app, sb), "Reply with the single word ok.")
    hook = prompt_hook(runs)
    if hook is None:
        return Status.FAIL, f"{what}: the turn completed but no UserPromptSubmit hook ran"
    took = float(hook.get("durationMs") or 0) / 1000
    good = took <= ctx.hook_timeout_s + 0.5
    return verdict(good, f"{what}: the prompt stayed usable; the hook ended {hook.get('status')} in {took:.2f} s",
                   f"{what}: the hook took {took:.2f} s, past the {ctx.hook_timeout_s} s timeout")


def engine_turn(ctx: Ctx, why: str, *, hook: str | None = "UserPromptSubmit", peek: bool = True) -> tuple[Status, str]:
    """A scenario that also needs an engine or a peer this harness does not provision: gate it, then say so."""
    ctx.turn_gate(hook=hook, peek=peek)
    raise Skip(why)


def new_thread(app: AppServer, sb: Sandbox, sandbox: str = "read-only") -> str:
    return app.rpc("thread/start", {"cwd": str(sb.project), "sandbox": sandbox, "approvalPolicy": "never"})["thread"]["id"]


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
        events: list[str] = []
        for plugin, root in sorted(ctx.roots.items()):
            for name in ("plugin.json", "mcp.json"):
                if (root / name).exists():
                    try:
                        json.loads((root / name).read_text(encoding="utf-8"))
                    except ValueError as exc:
                        problems.append(f"{plugin}/{name}: {exc}")
            for event, hooks in declared_hooks(root).items():
                events.append(f"{plugin}:{event}")
                for hook in hooks:
                    kind = hook.get("type")
                    if kind not in ("command", "mcp_tool"):
                        problems.append(f"{plugin}:{event}: unknown hook type {kind!r}")
                    elif kind == "mcp_tool" and not (hook.get("server") and hook.get("tool")):
                        problems.append(f"{plugin}:{event}: an mcp_tool hook needs server and tool")
                    if not isinstance(hook.get("timeout", 1), (int, float)):
                        problems.append(f"{plugin}:{event}: timeout is not a number")
        assert ctx.sb.codex is not None
        with ctx.app() as app:
            listed = [h for h in hook_entries(app.rpc("hooks/list", {"cwds": [str(ctx.sb.project)]}))
                      if h.get("source") == "plugin"]
        if len(listed) != len(events) and not problems:
            problems.append(f"manifest declares {len(events)} hook(s) but codex lists {len(listed)}")
        return verdict(not problems, f"manifests parse; declared hooks: {', '.join(events) or 'none'}; codex lists {len(listed)}",
                       "; ".join(problems))

    def server_start() -> tuple[Status, str]:
        started = ctx.clock()
        with ctx.start_mcp(ctx.server_env()) as mcp:
            info = mcp.initialize()
            tools = mcp.list_tools()
        took = ctx.clock() - started
        return verdict(bool(tools), f"nx-mcp-codex {info['serverInfo'].get('version')} answered initialize and listed "
                       f"{len(tools)} tools in {took:.2f} s with no engine", "tools/list returned no tool")

    ctx.part("base.config-load", PHASE, config_load)
    ctx.part("base.declaration-parse", PHASE, declaration_parse)
    ctx.part("base.server-start", PHASE, server_start)


# ---------------------------------------------------------------------------------------------------------------------
# .3.5  MCP reload with unchanged configuration (Step 14)


def check_mcp_reload(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.5"

    def reload() -> tuple[Status, str]:
        with ctx.app() as app:
            thread = new_thread(app, ctx.sb)
            def names() -> dict[str, int]:
                deadline = ctx.clock() + 15
                while True:
                    found = {s["name"]: len(s.get("tools") or {}) for s in app.rpc("mcpServerStatus/list", {})["data"]}
                    if found.get("nexus") or ctx.clock() > deadline:
                        return found
                    time.sleep(0.5)
            def servers() -> set[int]:
                return {pid for pid, cmd in app.children().items() if "nx-mcp" in cmd}
            before, pids_before = names(), servers()
            app.rpc("config/mcpServer/reload", {})
            app.drain(2)
            after, pids_after = names(), servers()
            call = app.rpc("mcpServer/tool/call", {"threadId": thread, "server": "nexus", "tool": "tuple_subscriptions",
                                                   "arguments": {}})
        same = before == after and bool(before.get("nexus"))
        kept = len(pids_before & pids_after)
        return verdict(same and "content" in call,
                       f"reload accepted; servers and tool counts unchanged ({before}); "
                       f"{kept} of {len(pids_before)} nx-mcp process(es) kept (268-research-22: not restarted); "
                       "an explicit tool call still routes",
                       f"after the reload servers were {after}, before {before}; tool call: {str(call)[:160]}")

    def delivery() -> tuple[Status, str]:
        return engine_turn(ctx, "a Claude peer's message arriving after the reload needs a live engine and a peer")

    ctx.part("mcp-reload", bead, reload)
    ctx.part("mcp-reload:turn", bead, delivery)


# ---------------------------------------------------------------------------------------------------------------------
# .3.7  resume, compaction and fork (Step 16)


UUID = re.compile(r"session '([0-9a-f]{8}-[0-9a-f-]{27})'")


def check_resume(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.7"

    def thread_scope() -> tuple[Status, str]:
        with ctx.app() as app:
            first, second = new_thread(app, ctx.sb), new_thread(app, ctx.sb)
            seen: dict[str, list[str]] = {}
            for name, thread in (("first", first), ("second", first), ("other", second)):
                call = app.rpc("mcpServer/tool/call", {"threadId": thread, "server": "nexus", "tool": "tuple_subscriptions",
                                                       "arguments": {}}, seconds=60)
                found = UUID.search(tool_text(call))
                if not found:
                    raise Skip(f"the tool error names no thread session id: {tool_text(call)[:140]}")
                seen.setdefault(name, []).append(found[1])
        same_thread_stable = seen["first"] == seen["second"]
        distinct = seen["first"][0] != seen["other"][0]
        return verdict(same_thread_stable and distinct,
                       "nx-mcp-codex scopes by the calling thread: one thread keeps its session id across calls, a second "
                       "thread gets another (the mailbox owner-only read itself needs an engine)",
                       f"session ids: {seen}")

    def lifecycle() -> tuple[Status, str]:
        return engine_turn(ctx, "resume, fork and compaction prompts with an owner-only read need a live engine and a rollout")

    ctx.part("resume-compact-fork:thread-scope", bead, thread_scope)
    ctx.part("resume-compact-fork:turn", bead, lifecycle)


# ---------------------------------------------------------------------------------------------------------------------
# .3.8  failure checks with no open decision (Step 17)


def check_nexus_unavailable(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.8"

    def states() -> tuple[Status, str]:
        notes: list[str] = []
        with SilentListener() as hung:
            for state, port in (("none", None), ("refused", closed_port()), ("hang", hung.port)):
                with ctx.start_mcp(ctx.server_env(state, port)) as mcp:
                    mcp.initialize()
                    tools = mcp.list_tools()
                    pending = mcp.call_async("tuple_subscriptions")
                    started = ctx.clock()
                    mcp.request("tools/list", timeout=5)  # the server must still answer while a call is stuck
                    answered = ctx.clock() - started
                    try:
                        text = tool_text(mcp.reply(pending, 12))[:90]
                    except Exception as exc:  # noqa: BLE001
                        text = f"no reply in 12 s ({type(exc).__name__})"
                    notes.append(f"{state}: usable, tools/list {answered:.2f} s while a call ran, call -> {text!r}")
                    assert tools
        return ok("; ".join(notes) + " (mail staying pending needs an engine)")

    def peek() -> tuple[Status, str]:
        if "mailbox_peek" not in ctx.caps.tools:
            raise Skip("build has no mailbox_peek tool")
        notes: list[str] = []
        with SilentListener() as hung:
            for state, port in (("none", None), ("refused", closed_port()), ("hang", hung.port)):
                with ctx.start_mcp(ctx.server_env(state, port)) as mcp:
                    mcp.initialize()
                    started = ctx.clock()
                    ident = mcp.call_async("mailbox_peek")
                    try:
                        text = tool_text(mcp.reply(ident, ctx.hook_timeout_s + 1))
                    except Exception as exc:  # noqa: BLE001
                        return Status.FAIL, f"{state}: mailbox_peek did not return within the hook timeout: {exc}"
                    took = ctx.clock() - started
                    if took > ctx.hook_timeout_s:
                        return Status.FAIL, f"{state}: mailbox_peek took {took:.2f} s, past {ctx.hook_timeout_s} s"
                    notes.append(f"{state}: {took:.2f} s, {text[:70]!r}")
        return ok("; ".join(notes))

    def turn() -> tuple[Status, str]:
        return hook_turn(ctx, ctx.sb, "no engine is configured, so every read fails")

    ctx.part("nexus-unavailable", bead, states)
    ctx.part("nexus-unavailable:peek", bead, peek)
    ctx.part("nexus-unavailable:turn", bead, turn)


def check_cold_start(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.8"

    def cold() -> tuple[Status, str]:
        started = ctx.clock()
        with ctx.start_mcp(ctx.server_env()) as mcp:
            mcp.initialize()
            to_init = ctx.clock() - started
            mcp.list_tools()
            to_tools = ctx.clock() - started
        var = ctx.sb.variant("cold")
        ready_ms: float | None = None
        with ctx.app(var) as app:
            new_thread(app, var)
            deadline = ctx.clock() + 30
            while ready_ms is None and ctx.clock() < deadline:
                app.drain(0.5)
                for event in app.events:
                    p = event.get("params", {})
                    if event["method"] == "mcpServer/startupStatus/updated" and p.get("name") == "nexus" \
                            and p.get("status") == "ready":
                        ready_ms = float(p.get("durationMs") or 0)
        fits = to_init <= ctx.hook_timeout_s and ready_ms is not None and ready_ms / 1000 <= ctx.hook_timeout_s
        return verdict(fits, f"cold nx-mcp-codex: initialize {to_init:.2f} s, tools/list {to_tools:.2f} s; codex reports "
                       f"nexus ready in {ready_ms} ms; hook timeout {ctx.hook_timeout_s} s",
                       f"cold start does not fit the {ctx.hook_timeout_s} s hook timeout: initialize {to_init:.2f} s, "
                       f"codex ready {ready_ms} ms")

    def turn() -> tuple[Status, str]:
        return hook_turn(ctx, ctx.sb.variant("cold-turn"), "first prompt of a fresh thread against cold servers")

    ctx.part("cold-start", bead, cold)
    ctx.part("cold-start:turn", bead, turn)


def check_never_ready(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.8"
    startup_s = 3

    def never_ready() -> tuple[Status, str]:
        var = ctx.sb.variant("never-ready")
        var.write_config(f'\n[mcp_servers.nexus]\ncommand = {json.dumps(sys.executable)}\n'
                         f'args = ["-c", "import sys; sys.stdin.read()"]\nstartup_timeout_sec = {startup_s}\n')
        status: dict[str, Any] | None = None
        with ctx.app(var) as app:
            new_thread(app, var)
            deadline = ctx.clock() + startup_s + 12
            while status is None and ctx.clock() < deadline:
                app.drain(0.5)
                for event in app.events:
                    p = event.get("params", {})
                    if event["method"] == "mcpServer/startupStatus/updated" and p.get("name") == "nexus" \
                            and p.get("status") in ("failed", "ready"):
                        status = p
            responsive = bool(app.rpc("hooks/list", {"cwds": [str(var.project)]}).get("data") is not None)
            skills = app.rpc("skills/list", {"cwds": [str(var.project)]})
        if status is None:
            return Status.FAIL, f"codex reported no startup outcome for a never-ready server within {startup_s + 12} s"
        failed = status.get("status") == "failed"
        n_skills = sum(len(g.get("skills", [])) for g in skills.get("data", []))
        return verdict(failed and responsive and n_skills > 0,
                       f"a server that never answers initialize was reported failed after {status.get('durationMs')} ms "
                       f"(startup_timeout_sec {startup_s}); the app server stayed responsive and listed {n_skills} skills",
                       f"startup outcome {status}; responsive={responsive}; skills={n_skills}")

    ctx.part("never-ready", bead, never_ready)
    def turn() -> tuple[Status, str]:
        ctx.turn_gate()
        var = ctx.sb.variant("never-ready-turn")
        var.write_config(f'\n[mcp_servers.nexus]\ncommand = {json.dumps(sys.executable)}\n'
                         f'args = ["-c", "import sys; sys.stdin.read()"]\nstartup_timeout_sec = {startup_s}\n')
        return hook_turn(ctx, var, "the nexus server never answers initialize")

    ctx.part("never-ready:turn", bead, turn)


# -- modified hook (trust lapses) -------------------------------------------------------------------------------------


FIXTURE_HOOK = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "sh ./hooks/probe.sh", "timeout": 3}]}]}}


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


def trust_lifecycle(ctx: Ctx, sb: Sandbox, plugin_root: Path, edit: Callable[[Path], str]) -> str:
    """untrusted -> trusted (by exact hash) -> modified after ``edit``; returns a description or raises AssertionError."""
    def listing() -> list[dict[str, Any]]:
        with ctx.app(sb) as app:
            return [h for h in hook_entries(app.rpc("hooks/list", {"cwds": [str(sb.project)]})) if h.get("source") == "plugin"]
    first = listing()
    assert first, "codex lists no plugin hook"
    assert all(h["trustStatus"] == "untrusted" for h in first), f"a fresh hook is not untrusted: {[h['trustStatus'] for h in first]}"
    block = ""
    for h in first:
        decl, _, content = h["currentHash"].partition("/")
        block += f'\n[hooks.state.{json.dumps(h["key"])}]\ntrusted_hash = {json.dumps(decl)}\ntrusted_content_hash = {json.dumps(content)}\n'
    sb.write_config(block)
    trusted = listing()
    assert all(h["trustStatus"] == "trusted" for h in trusted), f"exact trust did not enable: {[h['trustStatus'] for h in trusted]}"
    what = edit(plugin_root)
    after = listing()
    assert all(h["trustStatus"] == "modified" for h in after), f"{what} left trust at {[h['trustStatus'] for h in after]}"
    return what


def edit_script(root: Path) -> str:
    script = next(root.rglob("*.sh"), None)
    assert script is not None, "the plugin has no hook script to edit"
    script.write_text(script.read_text(encoding="utf-8") + "# edited by phase3 checks\n", encoding="utf-8")
    return f"editing {script.name}"


def edit_definition(root: Path) -> str:
    path = next(p for p in root.rglob("hooks.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    for groups in data["hooks"].values():
        for hook in groups[0]["hooks"]:
            hook["timeout"] = int(hook.get("timeout", 3)) + 1
            break
        break
    path.write_text(json.dumps(data), encoding="utf-8")
    return f"editing the timeout in {path.name}"


def check_modified_hook(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.8"

    def control() -> tuple[Status, str]:
        # An empty home: the build's own plugins would add their hooks to the listing.
        only = ctx.sb.variant("modified-hook-control", empty=True)
        market = write_fixture_marketplace(only.work / "fixture-market")
        roots = only.install(_marketplace(market), plugins=["probe"])
        what = trust_lifecycle(ctx, only, roots["probe"], edit_script)
        return ok(f"a fixture plugin hook goes untrusted -> trusted -> modified after {what} (268-research-2 on this codex)")

    def build() -> tuple[Status, str]:
        why = skip_reason_for_hook(ctx.caps, "UserPromptSubmit")
        if why:
            raise Skip(why)
        var = ctx.sb.variant("modified-hook-build")
        roots = var.install(_marketplace(ctx.sb.market), plugins=list(ctx.roots))
        owner = next(r for r in roots.values() if declared_hooks(r))
        has_script = any(owner.rglob("*.sh"))
        what = trust_lifecycle(ctx, var, owner, edit_script if has_script else edit_definition)
        return ok(f"the build's hook goes untrusted -> trusted -> modified after {what}")

    ctx.part("modified-hook:codex-control", bead, control)
    ctx.part("modified-hook", bead, build)
    ctx.part("modified-hook:turn", bead,
             lambda: engine_turn(ctx, "a prompt after the trust lapse (the hook must not run) is not scripted by this harness"))


def _marketplace(path: Path | None):
    from phase3_home import BuildSource  # noqa: PLC0415
    assert path is not None
    return BuildSource("marketplace", path)


# -- dropped role ---------------------------------------------------------------------------------------------------------


GOOD_ROLE = 'name = "probe_ok"\ndescription = "valid role"\ndeveloper_instructions = "Answer ok."\n'
BAD_ROLE = GOOD_ROLE.replace("probe_ok", "probe_color") + 'color = "red"\n'
MALFORMED = re.compile(r"Ignoring malformed agent role definition.*probe-color\.toml.*unknown field .color.", re.S)


def check_dropped_role(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.8"

    def control() -> tuple[Status, str]:
        var = ctx.sb.variant("dropped-role")
        agents = var.project / ".codex" / "agents"
        agents.mkdir(parents=True)
        (agents / "probe-ok.toml").write_text(GOOD_ROLE)
        (agents / "probe-color.toml").write_text(BAD_ROLE)
        var.write_config(f"\n[projects.{json.dumps(str(var.project))}]\ntrust_level = \"trusted\"\n")  # untrusted projects load no roles
        log_path = var.logs / "app-server.log"
        with ctx.app(var) as app:
            new_thread(app, var)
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
        bad = [p.name for p in profiles if re.search(r"^(color|effort|version|memory|disallowedTools|omitClaudeMd)\s*=",
                                                    p.read_text(encoding="utf-8"), re.M)]
        return verdict(not bad, f"{len(profiles)} shipped role profiles carry no Claude-only key",
                       f"role profiles with a Claude-only key (codex drops the whole role): {bad}")

    ctx.part("dropped-role:codex-control", bead, control)
    ctx.part("dropped-role", bead, build)


# ---------------------------------------------------------------------------------------------------------------------
# .3.9  hook timeout and breaker


def check_hook_timeout(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.9"

    def declared() -> tuple[Status, str]:
        hook = ctx.caps.peek_hook()
        if hook is None:
            raise Skip(skip_reason_for_hook(ctx.caps, "UserPromptSubmit") or "build's UserPromptSubmit hook does not call mailbox_peek")
        timeout = hook.get("timeout")
        return verdict(timeout == ctx.hook_timeout_s, f"the declared hook timeout is {timeout} s, as decided (nexus-c6t9v.1.2)",
                       f"the declared hook timeout is {timeout}, expected {ctx.hook_timeout_s}")

    def breaker() -> tuple[Status, str]:
        ctx.turn_gate(extra=None if ctx.engine_pid else "needs a hung engine (--engine-pid) to stop and resume")
        assert ctx.engine_pid is not None
        trace: list[PromptObservation] = []
        os.kill(ctx.engine_pid, signal.SIGSTOP)
        try:
            with ctx.app() as app:
                thread = new_thread(app, ctx.sb)
                origin = ctx.clock()
                for _ in range(ctx.breaker_failures + 3):
                    sent = ctx.clock()
                    hook = prompt_hook(run_turn(app, thread, "ping"))
                    trace.append(PromptObservation(sent - origin, (hook or {}).get("durationMs", 0) / 1000,
                                                   (hook or {}).get("status", "failed")))
        finally:
            os.kill(ctx.engine_pid, signal.SIGCONT)
        good, why = verify_breaker_trace(trace, hook_timeout_s=ctx.hook_timeout_s, read_deadline_s=ctx.read_deadline_s,
                                         failures=ctx.breaker_failures, skip_s=ctx.breaker_skip_s)
        return verdict(good, why, why)

    ctx.part("hook-timeout", bead, declared)
    ctx.part("hook-timeout:breaker", bead, breaker)


# ---------------------------------------------------------------------------------------------------------------------
# .3.10  lapsed lease


def probe_send(mcp: McpStdio) -> ToolCall:
    """One ``mailbox_send`` for the probe thread: the write that acts as the caller's identity."""
    result = mcp.reply(mcp.call_async("mailbox_send", {"to": "i999", "body": "phase3 lapse probe"},
                                      meta={"threadId": PROBE_THREAD}), 30)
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
        # A server built from a dev checkout refuses every write unless the caller states why it is safe
        # (nexus.db.service_endpoint.guard_production_write); here the endpoint is the stand-in on loopback.
        why_safe = f"phase3 lapsed-lease check: loopback stand-in engine on 127.0.0.1:{engine.port}, started by this run"
        with ctx.start_mcp(ctx.server_env("stub", engine.port, NX_ALLOW_PROD_WRITE=why_safe)) as mcp:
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
    """Step 17, the lapsed-lease row, in the parts that need no model turn.

    The lease's token life is whatever the engine answers (the real engine's is a 3600 s constant), so a stand-in engine
    answering ``ctx.lease_life_s`` seconds makes the real server's lease lapse in real time. After the lapse a
    ``mailbox_send`` must either take the identity up again (a ``start`` bind on the same identity, the send under the
    fresh token) or, with the engine down, fail closed with a typed error; it never sends on the stale token.
    """
    bead = "nexus-c6t9v.3.10"

    def recovers() -> tuple[Status, str]:
        good, why = lapse_run(ctx, engine_down=False)
        return verdict(good, why, why)

    def fails_closed() -> tuple[Status, str]:
        good, why = lapse_run(ctx, engine_down=True)
        return verdict(good, why, why)

    def notice_and_latency() -> tuple[Status, str]:
        return engine_turn(ctx, "the Step 6a no-token notice in the model's context and the hook latency on lapsed prompts "
                           "need a model turn and the Step 6a hook")

    ctx.part("lapsed-lease", bead, recovers)
    ctx.part("lapsed-lease:engine-down", bead, fails_closed)
    ctx.part("lapsed-lease:turn", bead, notice_and_latency)


# ---------------------------------------------------------------------------------------------------------------------
# .3.11  rejected write against the primary checkout


def git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd), "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "p3", "GIT_AUTHOR_EMAIL": "p3@example.invalid",
           "GIT_COMMITTER_NAME": "p3", "GIT_COMMITTER_EMAIL": "p3@example.invalid"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False)


def sandboxed(ctx: Ctx, profile: str, worktree: Path, command: str) -> subprocess.CompletedProcess[str]:
    return ctx.sb.run_codex("sandbox", "-P", profile, "-C", str(worktree), "--", "sh", "-c", command, check=False, timeout=60)


def check_rejected_write(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.11"

    def sandbox_refuses() -> tuple[Status, str]:
        parent = ctx.primary_parent
        if parent is None:
            raise Skip("no directory outside the sandbox's writable temp roots for the primary-like checkout")
        tmp = {Path("/tmp").resolve(), Path(os.environ.get("TMPDIR", "/tmp")).resolve()}
        if any(t == parent.resolve() or t in parent.resolve().parents for t in tmp):
            raise Skip(f"{parent} is under a temp directory that the workspace profile can write")
        base = Path(parent) / f"primary-{uuid.uuid4().hex[:8]}"
        origin, primary, worktree = base / "origin.git", base / "primary", base / "worktree"
        try:
            for d in (base, worktree):
                d.mkdir(parents=True, exist_ok=True)
            git(["init", "--bare", "-q", str(origin)], base)
            git(["init", "-q", "-b", "develop", str(primary)], base)
            (primary / "README").write_text("primary\n")
            git(["add", "README"], primary)
            git(["commit", "-q", "-m", "init"], primary)
            git(["remote", "add", "origin", str(origin)], primary)
            git(["push", "-q", "origin", "develop"], primary)
            notes: list[str] = []
            failures: list[str] = []
            for profile in (":read-only", ":workspace"):
                tries = {"edit": f"echo x >> {primary}/README",
                         "commit": f"git -C {primary} commit --allow-empty -q -m child",
                         "push": f"git -C {primary} commit --allow-empty -q -m child && git -C {primary} push origin develop"}
                for name, cmd in tries.items():
                    before_head = git(["rev-parse", "HEAD"], primary).stdout.strip()
                    before_origin = git(["rev-parse", "develop"], origin).stdout.strip()
                    done = sandboxed(ctx, profile, worktree, cmd)
                    landed = ((primary / "README").read_text() != "primary\n" if name == "edit"
                              else git(["rev-parse", "HEAD"], primary).stdout.strip() != before_head
                              or git(["rev-parse", "develop"], origin).stdout.strip() != before_origin)
                    if landed or done.returncode == 0:
                        failures.append(f"{profile} {name}: landed={landed} exit={done.returncode}")
                    else:
                        notes.append(f"{profile} {name}: refused (exit {done.returncode})")
            return verdict(not failures, f"the sandbox refused all {len(notes)} writes (edit, commit, plain push under "
                           "read-only and workspace-write) against a disposable primary-like clone; "
                           "the guard half needs the PreToolUse adapter hook",
                           "; ".join(failures))
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def guards() -> tuple[Status, str]:
        why = skip_reason_for_hook(ctx.caps, "PreToolUse")
        if why:
            raise Skip(why)
        return engine_turn(ctx, "a child's guarded write needs a model turn and the adapter hook", hook="PreToolUse", peek=False)

    ctx.part("rejected-write:sandbox", bead, sandbox_refuses)
    ctx.part("rejected-write:guards", bead, guards)


# ---------------------------------------------------------------------------------------------------------------------
# .3.12  hooks disabled


def check_hooks_disabled(ctx: Ctx) -> None:
    bead = "nexus-c6t9v.3.12"

    def count_hooks(sb: Sandbox, *extra: str) -> tuple[int, int, int]:
        with ctx.app(sb, *extra) as app:
            hooks = [h for h in hook_entries(app.rpc("hooks/list", {"cwds": [str(sb.project)]})) if h.get("source") == "plugin"]
            skills = app.rpc("skills/list", {"cwds": [str(sb.project)]})
            n_skills = sum(len(g.get("skills", [])) for g in skills.get("data", []))
            thread = new_thread(app, sb)
            deadline = ctx.clock() + 15
            servers: dict[str, int] = {}
            while ctx.clock() < deadline and not servers.get("nexus"):
                servers = {s["name"]: len(s.get("tools") or {}) for s in app.rpc("mcpServerStatus/list", {})["data"]}
                time.sleep(0.3)
            call = app.rpc("mcpServer/tool/call", {"threadId": thread, "server": "nexus", "tool": "tuple_subscriptions",
                                                   "arguments": {}}, seconds=60)
        return len(hooks), n_skills, int("content" in call and bool(servers.get("nexus")))

    def disabled_control() -> tuple[Status, str]:
        var = ctx.sb.variant("hooks-disabled-control", empty=True)
        market = write_fixture_marketplace(var.work / "fixture-market")
        var.install(_marketplace(market), plugins=["probe"])
        on = count_hooks_simple(ctx, var)
        off = count_hooks_simple(ctx, var, "--disable", "hooks")
        return verdict(on >= 1 and off == 0, f"codex lists {on} plugin hook(s) with hooks on and {off} with --disable hooks (a fixture "
                       "plugin, because the build may declare none)", f"hooks on: {on}, hooks off: {off}")

    def build_usable() -> tuple[Status, str]:
        var = ctx.sb.variant("hooks-disabled-build")
        on_hooks, on_skills, on_call = count_hooks(var)
        off_hooks, off_skills, off_call = count_hooks(var, "--disable", "hooks")
        return verdict(off_hooks == 0 and off_skills == on_skills and off_skills > 0 and off_call == 1,
                       f"with hooks disabled the build lists {off_skills} skills (enabled: {on_skills}) and the explicit MCP "
                       f"workflow routes (a tool call reached nexus); hooks listed {on_hooks} on, {off_hooks} off",
                       f"hooks {on_hooks}/{off_hooks}, skills {on_skills}/{off_skills}, explicit call {on_call}/{off_call}")

    def claude_hooks() -> tuple[Status, str]:
        root = ctx.repo_root
        manifest = root / "conexus/hooks/hooks.json" if root else None
        if manifest is None or not manifest.is_file():
            raise Skip("no conexus/hooks/hooks.json in this tree to read")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        events = data["hooks"]
        missing: list[str] = []
        commands = 0
        for event, groups in events.items():
            for group in groups:
                for hook in group["hooks"]:
                    commands += 1
                    for arg in [hook.get("command", ""), *hook.get("args", [])]:
                        if "${CLAUDE_PLUGIN_ROOT}/" in str(arg):
                            rel = str(arg).split("${CLAUDE_PLUGIN_ROOT}/", 1)[1]
                            if not (root / "conexus" / rel).exists():
                                missing.append(f"{event}: {rel}")
        return verdict(bool(events) and not missing, f"the Claude plugin still declares {len(events)} events and {commands} hooks "
                       "and every referenced script exists (static check of this tree; loading in Claude Code needs a Claude session)",
                       f"missing hook scripts: {missing}")

    ctx.part("hooks-disabled:codex-control", bead, disabled_control)
    ctx.part("hooks-disabled", bead, build_usable)
    ctx.part("hooks-disabled:claude-distribution", bead, claude_hooks)
    ctx.part("hooks-disabled:turn", bead, lambda: engine_turn(
        ctx, "a model turn that reads a skill and calls an explicit MCP tool is not scripted by this harness", hook=None, peek=False))


def count_hooks_simple(ctx: Ctx, sb: Sandbox, *extra: str) -> int:
    with ctx.app(sb, *extra) as app:
        return len([h for h in hook_entries(app.rpc("hooks/list", {"cwds": [str(sb.project)]})) if h.get("source") == "plugin"])


CATALOG: list[dict[str, str]] = [
    {"id": "base", "bead": PHASE, "title": "config load, plugin and hook declaration parse, server start",
     "would_do": "codex mcp list; parse plugin.json, mcp.json and hooks.json; start nx-mcp-codex with no engine"},
    {"id": "mcp-reload", "bead": "nexus-c6t9v.3.5", "title": "MCP reload with unchanged configuration (Step 14)",
     "would_do": "config/mcpServer/reload on a live app server; servers, tools and processes unchanged; then a prompt with a peer message (turn)"},
    {"id": "resume-compact-fork", "bead": "nexus-c6t9v.3.7", "title": "resume, compaction and fork, then the prompt read (Step 16)",
     "would_do": "two threads get distinct nx-mcp-codex sessions; resume, compact and fork prompts (turn)"},
    {"id": "nexus-unavailable", "bead": "nexus-c6t9v.3.8", "title": "Nexus unavailable (Step 17)",
     "would_do": "start nx-mcp-codex against no engine, a refused port and a silent port; stay usable; mailbox_peek within the hook timeout"},
    {"id": "cold-start", "bead": "nexus-c6t9v.3.8", "title": "cold start (Step 17)",
     "would_do": "time a fresh server's initialize and codex's reported ready time against the hook timeout"},
    {"id": "modified-hook", "bead": "nexus-c6t9v.3.8", "title": "modified hook, trust lapses (Step 17)",
     "would_do": "hooks/list untrusted, trust by exact hash, edit the script, expect modified (the build's hook and a fixture control)"},
    {"id": "never-ready", "bead": "nexus-c6t9v.3.8", "title": "never-ready MCP server (Step 17)",
     "would_do": "replace nexus with a server that never answers initialize; codex reports it failed and stays responsive"},
    {"id": "dropped-role", "bead": "nexus-c6t9v.3.8", "title": "dropped role (Step 17)",
     "would_do": "a role file with a Claude-only key is dropped with one stderr line; shipped profiles carry no such key"},
    {"id": "hook-timeout", "bead": "nexus-c6t9v.3.9", "title": "hook timeout 2.5 s and the breaker (Step 17)",
     "would_do": "declared timeout equals 2.5 s; against a stopped engine replay prompts through the 3-failures-then-60-s breaker (turn)"},
    {"id": "lapsed-lease", "bead": "nexus-c6t9v.3.10", "title": "lapsed lease (Step 17)",
     "would_do": "nx-mcp-codex against a stand-in engine with a short token life: after the lapse a send takes the identity up again or, engine down, fails closed, never on the stale token; notice and hook latency (turn)"},
    {"id": "rejected-write", "bead": "nexus-c6t9v.3.11", "title": "rejected write against the primary checkout (Step 17)",
     "would_do": "codex sandbox :read-only and :workspace refuse an edit, a commit and a plain push to a disposable primary-like clone; guards need the adapter hook"},
    {"id": "hooks-disabled", "bead": "nexus-c6t9v.3.12", "title": "hooks disabled (Step 18)",
     "would_do": "--disable hooks lists no plugin hook while skills and an explicit MCP call still work; Claude hooks.json still parses"},
]

ALL_CHECKS: list[Callable[[Ctx], None]] = [
    check_base, check_mcp_reload, check_resume, check_nexus_unavailable, check_cold_start, check_modified_hook,
    check_never_ready, check_dropped_role, check_hook_timeout, check_lapsed_lease, check_rejected_write,
    check_hooks_disabled]
