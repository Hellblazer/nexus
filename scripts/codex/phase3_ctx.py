# SPDX-License-Identifier: AGPL-3.0-or-later
"""The run context of the RDR-268 Phase 3 checks: part runner, gates, hook trust, and the turn session (nexus-c6t9v).

A turn session is a fresh throwaway home with the build installed, its hooks trusted by exact hash, a local fixture model
provider (no credential, no network) and, when a check asks for it, a ``nexus`` server pointed at a harness-started stand-in
engine. Prompts run through it and come back as :class:`Prompt` records.
"""
from __future__ import annotations

import tomllib
import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from phase3_appserver import AppServer, hook_entries
from phase3_engine import SilentListener, StubIdentityEngine, allow_write_env, engine_env
from phase3_fixture import FixtureModel
from phase3_home import BuildSource, Capabilities, HomeError, Sandbox, skip_reason_for_hook
from phase3_mcp import McpStdio
from phase3_model import (BREAKER_FAILURES, BREAKER_SKIP_S, HOOK_TIMEOUT_S, READ_DEADLINE_S, NotImplementedPart, Result, Skip,
                          Status, Tier)

log = structlog.get_logger(__name__)

NO_AUTH = "no auth in throwaway CODEX_HOME (pass --auth-file)"
PHASE = "nexus-c6t9v.3"
#: Seconds of life the stand-in engine gives a token. The client stops sending a token in its last 5 s, so this leaves it
#: 5 s of use for the baseline call; the lapse then costs about this long in real time.
LEASE_LIFE_S = 10.0
#: A Codex thread id, as ``_meta.threadId`` carries it: the server binds one identity per thread.
BEAD = {"reload": "nexus-c6t9v.3.5", "restart": "nexus-c6t9v.3.6", "resume": "nexus-c6t9v.3.7", "fail": "nexus-c6t9v.3.8",
        "timeout": "nexus-c6t9v.3.9", "lapse": "nexus-c6t9v.3.10", "write": "nexus-c6t9v.3.11", "disabled": "nexus-c6t9v.3.12"}
PROBE_THREAD = "019b0000-aaaa-7bbb-8ccc-000000000001"
PEER_THREAD = "019b0000-aaaa-7bbb-8ccc-000000000002"
Part = Callable[[], tuple[Status, str]]


def ok(reason: str) -> tuple[Status, str]:
    return Status.PASS, reason


def verdict(condition: bool, good: str, bad: str) -> tuple[Status, str]:
    return (Status.PASS, good) if condition else (Status.FAIL, bad)


class TurnFailed(Exception):
    """A turn did not complete: the prompt did not stay usable."""


@dataclass
class Prompt:
    """One prompt: when it was sent, how its hook ended, and what reached the (fixture) model."""

    text: str
    at_s: float
    turn_status: str
    hook: dict[str, Any] | None
    hook_started_s: float | None
    hook_completed_s: float | None
    model_input: str

    @property
    def latency_s(self) -> float | None:
        """The hook's own duration; ``None`` when Codex reported none (never read as 0)."""
        ms = (self.hook or {}).get("durationMs")
        return float(ms) / 1000 if isinstance(ms, (int, float)) else None

    @property
    def hook_status(self) -> str:
        return str((self.hook or {}).get("status", "missing"))

    @property
    def window(self) -> tuple[float, float]:
        """When the hook ran, on the harness clock: its start (from its duration when Codex sent no start event) and its end."""
        end = self.hook_completed_s if self.hook_completed_s is not None else self.at_s
        start = self.hook_started_s if self.hook_started_s is not None else end - (self.latency_s or 0.0)
        return start, end


@dataclass
class Ctx:
    sb: Sandbox
    caps: Capabilities
    roots: dict[str, Path]
    source: BuildSource | None = None
    dry_run: bool = False
    real_model: bool = False
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    hook_timeout_s: float = HOOK_TIMEOUT_S
    read_deadline_s: float = READ_DEADLINE_S
    breaker_failures: int = BREAKER_FAILURES
    breaker_skip_s: float = BREAKER_SKIP_S
    primary_parent: Path | None = None
    repo_root: Path | None = None
    #: The token life the stand-in engine grants in the lapsed-lease check.
    lease_life_s: float = LEASE_LIFE_S
    #: id -> (bead, tier) of every legal part; when set, a part outside it is a harness bug and raises.
    table: dict[str, tuple[str, Tier]] | None = None
    results: list[Result] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)

    def part(self, ident: str, bead: str, tier: Tier, fn: Part) -> Result:
        if self.table is not None and self.table.get(ident) != (bead, tier):
            raise KeyError(f"part {ident!r} ({bead}, {tier.value}) is not in the catalog as such")
        started = self.clock()
        implemented = True
        try:
            status, reason = fn()
        except Skip as exc:
            status, reason, implemented = Status.SKIP, str(exc), exc.implemented
        except Exception as exc:  # noqa: BLE001  (a harness error must fail the part, never end the run)
            log.warning("phase3_part_error", part=ident, error=repr(exc))
            status, reason = Status.FAIL, f"{type(exc).__name__}: {exc}"
        result = Result(ident, bead, status, reason, self.clock() - started, tier, implemented)
        self.results.append(result)
        return result

    # -- gates ---------------------------------------------------------------------------------------------------

    def turn_gate(self, *, hook: str | None = "UserPromptSubmit", peek: bool = True, extra: str | None = None) -> None:
        """Raise ``Skip`` naming every reason a part that runs a model turn cannot run. A turn goes to the local fixture model
        and needs no credential; only ``--real-model`` needs the auth file."""
        reasons: list[str] = []
        if self.dry_run:
            reasons.append("dry-run: no model turns")
        if self.sb.codex is None:
            reasons.append("no codex binary")
        if hook and (why := skip_reason_for_hook(self.caps, hook)):
            reasons.append(why)
        if peek and "mailbox_peek" not in self.caps.tools:
            reasons.append("build has no mailbox_peek tool")
        if extra:
            reasons.append(extra)
        if self.real_model and not self.sb.has_auth:
            reasons.append(NO_AUTH)
        if reasons:
            raise Skip("; ".join(reasons))

    def server_env(self, state: str = "none", port: int | None = None, **extra: str) -> dict[str, str]:
        base = {"NX_MCP_HOST": "codex", **engine_env(state, port), **extra}
        return self.sb.env(base)

    def engine_server_env(self, engine: StubIdentityEngine | SilentListener, **extra: str) -> dict[str, str]:
        """The environment of a Nexus server that talks to a harness-started stand-in engine. ``NX_ALLOW_PROD_WRITE`` is set
        here and only here, and :func:`allow_write_env` refuses anything that is not a running stand-in."""
        return self.server_env("stub", engine.port, **allow_write_env(engine), **extra)

    def start_mcp(self, env: dict[str, str]) -> McpStdio:
        exe = self.sb.which("nx-mcp-codex")
        if not exe:
            raise Skip("nx-mcp-codex not found on PATH (pass --bin-dir)")
        return McpStdio([exe], env, self.sb.project, clock=self.clock)

    def app(self, sb: Sandbox | None = None, *extra: str) -> AppServer:
        box = sb or self.sb
        assert box.codex is not None
        return AppServer(box.codex, box.env(), box.project, box.logs / "app-server.log", extra_args=extra, clock=self.clock)

    def fresh_home(self, name: str) -> tuple[Sandbox, dict[str, Path]]:
        """A new empty throwaway home with the build installed. A variant copied from the main home would point its plugin
        paths at the main home, and its hook keys would not match."""
        if self.source is None:
            raise Skip("no build source to install into a fresh home")
        box = self.sb.variant(name, empty=True)
        return box, box.install(self.source, plugins=list(self.roots) or None)

    def prepared_home(self, name: str, model: FixtureModel, *, engine: StubIdentityEngine | SilentListener | None = None,
                      trust: bool = True, server_config: str | None = None) -> tuple[Sandbox, dict[str, Path]]:
        """A fresh home for turns: the build installed, the fixture model configured, optionally a ``nexus`` server on the
        stand-in engine, and the build's hooks trusted by exact hash."""
        box, roots = self.fresh_home(name)
        if not self.real_model:
            box.write_config(model.config())
        # before any server or turn starts: Codex must read the fixture provider at the top level, never a real provider
        parsed = tomllib.loads((box.codex_home / "config.toml").read_text(encoding="utf-8")) if not self.real_model else {}
        if not self.real_model and (parsed.get("model_provider") != "fixture" or not str(
                parsed.get("model_providers", {}).get("fixture", {}).get("base_url", "")).startswith("http://127.0.0.1:")):
            raise HomeError("the throwaway config does not select the loopback fixture model: a turn would reach a real provider")
        if server_config is not None:
            box.write_config(server_config)
        elif engine is not None:
            exe = box.which("nx-mcp-codex")
            if not exe:
                raise Skip("nx-mcp-codex not found on PATH (pass --bin-dir)")
            box.write_config(nexus_server_config(exe, self.engine_server_env(engine)))
        if trust:
            trust_hooks(self, box)
        return box, roots

    @contextmanager
    def turn_session(self, name: str, *, engine: StubIdentityEngine | SilentListener | None = None, trust: bool = True,
                     extra_args: tuple[str, ...] = (), server_config: str | None = None) -> Iterator[TurnSession]:
        """A fresh home, hooks trusted, the fixture model, and (with ``engine``) a ``nexus`` server on the stand-in engine."""
        with FixtureModel() as model:
            box, roots = self.prepared_home(name, model, engine=engine, trust=trust, server_config=server_config)
            with self.app(box, *extra_args) as app:
                yield TurnSession(self, box, app, model, new_thread(app, box), roots)


@dataclass
class TurnSession:
    ctx: Ctx
    sb: Sandbox
    app: AppServer
    model: FixtureModel
    thread: str
    roots: dict[str, Path]

    def prompt(self, text: str, *, timeout: float = 120.0) -> Prompt:
        """One prompt in this thread. The turn must complete, or the prompt did not stay usable (``TurnFailed``)."""
        app, clock = self.app, self.ctx.clock
        seen, inputs, at = len(app.events), len(self.model), clock()
        app.rpc("turn/start", {"threadId": self.thread, "input": [{"type": "text", "text": text}]})
        done = app.until(lambda m: m.get("method") == "turn/completed" and m.get("params", {}).get("threadId") == self.thread,
                         timeout)
        status = str(done["params"].get("turn", {}).get("status"))
        if status != "completed":
            raise TurnFailed(f"the turn ended {status}: {str(done['params'].get('turn', {}).get('error'))[:200]}")
        fresh = app.events[seen:]
        hooks = [e for e in fresh if e["method"] == "hook/completed" and prompt_event(e["params"].get("run", {}))]
        starts = [e for e in fresh if e["method"] == "hook/started" and prompt_event(e["params"].get("run", {}))]
        return Prompt(text, at, status, hooks[0]["params"]["run"] if hooks else None,
                      starts[0]["_at"] if starts else None, hooks[0]["_at"] if hooks else None, self.model.inputs_since(inputs))


def prompt_event(run: dict[str, Any]) -> bool:
    return str(run.get("eventName", "")).lower() == "userpromptsubmit"


def new_thread(app: AppServer, sb: Sandbox, sandbox: str = "read-only") -> str:
    return app.rpc("thread/start", {"cwd": str(sb.project), "sandbox": sandbox, "approvalPolicy": "never"})["thread"]["id"]


def nexus_server_config(exe: str, env: dict[str, str]) -> str:
    """A ``[mcp_servers.nexus]`` that replaces the plugin's: the same ``nx-mcp-codex``, with the stand-in engine's environment
    (the throwaway home's own ``env`` plus only the keys that point at the engine)."""
    keys = ("NX_MCP_HOST", "NX_SERVICE_HOST", "NX_SERVICE_PORT", "NX_SERVICE_TOKEN", "NX_STORAGE_BACKEND", "NX_ALLOW_PROD_WRITE",
            "NEXUS_CONFIG_DIR", "HOME", "TMPDIR")
    lines = "".join(f"{k} = {json.dumps(env[k])}\n" for k in keys if k in env)
    return f"\n[mcp_servers.nexus]\ncommand = {json.dumps(exe)}\nargs = []\nstartup_timeout_sec = 24\n[mcp_servers.nexus.env]\n{lines}"


# ---------------------------------------------------------------------------------------------------------------------
# Hook trust (RDR-268 research-2: an untrusted or modified hook does not run; trust is by exact hash)


def plugin_hooks(app: AppServer, sb: Sandbox) -> list[dict[str, Any]]:
    return [h for h in hook_entries(app.rpc("hooks/list", {"cwds": [str(sb.project)]})) if h.get("source") == "plugin"]


def trust_block(hooks: list[dict[str, Any]]) -> str:
    block = ""
    for h in hooks:
        decl, _, content = h["currentHash"].partition("/")
        block += f'\n[hooks.state.{json.dumps(h["key"])}]\ntrusted_hash = {json.dumps(decl)}\ntrusted_content_hash = {json.dumps(content)}\n'
    return block


def trust_hooks(ctx: Ctx, sb: Sandbox) -> list[dict[str, Any]]:
    """Trust every plugin hook the build declares, by its exact current hash, and return the listing. Every hook must then
    list ``trustStatus == "trusted"``: a hook that stays untrusted does not run, and every turn check would pass or fail for
    that reason. A build that lists no hook raises ``Skip`` (nothing to trust, nothing to examine)."""
    with ctx.app(sb) as app:
        listed = plugin_hooks(app, sb)
    if not listed:
        raise Skip("the installed build lists no plugin hook, so there is nothing to trust and no hook to run")
    sb.write_config(trust_block(listed))
    with ctx.app(sb) as app:
        after = plugin_hooks(app, sb)
    bad = [(h.get("eventName"), h.get("trustStatus")) for h in after if h.get("trustStatus") != "trusted"]
    if bad or len(after) != len(listed):
        raise HomeError(f"exact trust did not enable the build's hooks: {bad or 'a hook disappeared'}; no hook would run")
    return after


# ---------------------------------------------------------------------------------------------------------------------
# The peer: a second Nexus server that writes mail to the stand-in engine


class MailPeer:
    """A second ``nx-mcp-codex`` process with a thread of its own, writing to the stand-in engine with ``mailbox_send``: the
    Claude peer's side of the mail checks. (Its protocol is the same tool the real peer calls.)"""

    def __init__(self, ctx: Ctx, engine: StubIdentityEngine) -> None:
        self.ctx, self.engine = ctx, engine
        self.mcp = ctx.start_mcp(ctx.engine_server_env(engine))

    def __enter__(self) -> MailPeer:
        self.mcp.initialize()
        return self

    def __exit__(self, *exc: object) -> None:
        self.mcp.close()

    def send(self, to: str, body: str) -> str:
        """Send ``body`` to identity ``to``; return the tuple id the engine stored. A stand-in that cannot tell who the message
        is for (the tuple body names its recipient under a key it does not know) cannot show delivery, so that is not a pass."""
        result = self.mcp.reply(self.mcp.call_async("mailbox_send", {"to": to, "body": body}, meta={"threadId": PEER_THREAD}), 30)
        if result.get("isError"):
            raise TurnFailed(f"the peer's mailbox_send failed: {str(result)[:160]}")
        mail = self.engine.mail[-1] if self.engine.mail else None
        if mail is None or mail.to != to:
            keys = sorted(mail.body) if mail and isinstance(mail.body, dict) else None
            raise NotImplementedPart(f"the stand-in cannot read the recipient of a tuples/out body (keys {keys}); "
                                     "its recipient keys are provisional (phase3_engine.RECIPIENT_KEYS)")
        return mail.id


def codex_identity(engine: StubIdentityEngine) -> str:
    """The identity the Codex thread's server bound: the first the stand-in minted (the thread's prompt runs before the peer)."""
    if not engine.issued:
        raise NotImplementedPart("the Codex thread's server never reached the stand-in engine, so there is no identity to mail")
    return engine.issued[0].identity


def expect_delivery(engine: StubIdentityEngine, prompt: Prompt, tuple_id: str, what: str) -> None:
    """The reference of ``tuple_id`` must be in what reached the model. When it is not and the hook's read went to a route
    the stand-in does not serve, that is the stand-in's gap (not implemented), not the build's failure."""
    if tuple_id in prompt.model_input:
        return
    if engine.unrouted:
        raise NotImplementedPart(f"{what}: the hook's read went to {sorted(set(engine.unrouted))}, which the stand-in does not "
                                 "serve (its mailbox read route is provisional, phase3_engine.READ_ROUTE)")
    raise AssertionError(f"{what}: the reference {tuple_id} never reached the model (hook {prompt.hook_status}, "
                         f"{prompt.latency_s} s); the model saw {prompt.model_input[:120]!r}")
