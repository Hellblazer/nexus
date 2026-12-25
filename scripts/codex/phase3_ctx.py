# SPDX-License-Identifier: AGPL-3.0-or-later
"""The run context of the RDR-268 Phase 3 checks: part runner, gates, hook trust, and the turn session (nexus-c6t9v).

A turn session is a fresh throwaway home with the build installed, its hooks trusted by exact hash, a local fixture model
provider (no credential, no network) and, when a check asks for it, a ``nexus`` server pointed at a harness-started stand-in
engine. Prompts run through it and come back as :class:`Prompt` records.
"""
from __future__ import annotations

import json
import re
import time
import tomllib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import structlog
from phase3_appserver import AppServer, hook_entries
from phase3_engine import SilentListener, StubIdentityEngine, Touch, allow_write_env, engine_env
from phase3_fixture import FixtureModel
from phase3_home import BuildSource, Capabilities, HomeError, Sandbox, skip_reason_for_hook
from phase3_mcp import McpStdio
from phase3_requests import NEXUS_SERVER, UNCHECKED_RE, ModelCall, Unused, route_tools
from phase3_model import (BREAKER_FAILURES, BREAKER_SKIP_S, HOOK_TIMEOUT_S, NOTICE_RE, READ_DEADLINE_S, NotImplementedPart,
                          Result, Skip, Status, Tier)

log = structlog.get_logger(__name__)

NO_AUTH = "no auth in throwaway CODEX_HOME (pass --auth-file)"
PHASE = "nexus-c6t9v.3"
#: Seconds of life the stand-in engine gives a token. The client stops sending a token in its last 5 s, so this leaves it
#: 5 s of use for the baseline call; the lapse then costs about this long in real time.
LEASE_LIFE_S = 10.0
#: A Codex thread id, as ``_meta.threadId`` carries it: the server binds one identity per thread.
BEAD = {"reload": "nexus-c6t9v.3.5", "restart": "nexus-c6t9v.3.6", "resume": "nexus-c6t9v.3.7", "fail": "nexus-c6t9v.3.8",
        "timeout": "nexus-c6t9v.3.9", "lapse": "nexus-c6t9v.3.10", "write": "nexus-c6t9v.3.11", "disabled": "nexus-c6t9v.3.12"}
#: The .3.5 parts (Step 14) run in a workspace-write thread, the policy a working session has; the others read-only.
SANDBOX_OF = {BEAD["reload"]: "workspace-write"}
PROBE_THREAD = "019b0000-aaaa-7bbb-8ccc-000000000001"
PEER_THREAD = "019b0000-aaaa-7bbb-8ccc-000000000002"
#: Seconds of silence the breaker check waits after its last hung prompt: a retry that begins after the read deadline lands there.
STRAGGLER_WAIT_S = 20.0
#: The breaker check's late probe: a prompt this long before the end of the skip window must still find the read skipped.
WINDOW_PROBE_MARGIN_S = 5.0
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
    #: What THIS prompt added to the model's conversation. Every request replays the whole history, so reading the whole input
    #: would find an earlier prompt's notice or reference; only the items the prompt added count.
    model_input: str
    #: Where ``model_input`` came from: the fixture model's request, or (a real model) what the hook reported injecting.
    observed_via: str = "the fixture model's request"
    #: The MCP tools the model itself called during this prompt (Codex's ``mcpToolCall`` items), in order, with their times.
    tool_calls: tuple[ModelCall, ...] = ()

    @property
    def notices(self) -> int:
        """How many times the fixed notice reached the model through this prompt."""
        return len(NOTICE_RE.findall(self.model_input))

    @property
    def latency_s(self) -> float | None:
        """The hook's own duration; ``None`` when Codex reported none (never read as 0)."""
        ms = (self.hook or {}).get("durationMs")
        return float(ms) / 1000 if isinstance(ms, (int, float)) else None

    @property
    def hook_status(self) -> str:
        return str((self.hook or {}).get("status", "missing"))

    @property
    def hook_ran(self) -> bool:
        """Codex ran the hook: it reports a completed run. A hook Codex refused to run (its trust lapsed) is reported ``failed``
        with a zero duration and an entry that says approval is needed, and did not run."""
        return self.hook_status == "completed"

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
    #: A fixture server (command and arguments) in place of the build's ``nx-mcp-codex``: for the harness's own tests only.
    server_cmd: tuple[str, ...] | None = None
    #: Settings of that fixture server (``STUB_*``): the breaker's timings and any deliberate defect.
    server_env_extra: dict[str, str] = field(default_factory=dict)
    #: How long the breaker check stays silent after its last hung prompt, to see a retry that starts after the read deadline.
    straggler_wait_s: float = STRAGGLER_WAIT_S
    #: The sandbox policy of a thread, by part group; recorded in the report so a result says what it ran under.
    thread_sandbox: str = "read-only"
    approval_policy: str = "never"
    #: What ``Prompt.model_input`` is read from: ``model`` (the fixture model's request), ``hook`` (the context entries Codex
    #: reports on the hook run) or ``auto``: ``hook`` with ``--real-model``, whose request the harness never sees, else ``model``.
    model_input_from: str = "auto"
    #: How long before the end of the skip window the breaker check probes for a read that must still be skipped.
    window_probe_margin_s: float = WINDOW_PROBE_MARGIN_S
    #: Requested and applied sandbox and approval policy of every thread the checks started (read back from ``thread/start``).
    policies: list[dict[str, str]] = field(default_factory=list)
    #: Every prompt's hook, for the latency table of the report.
    latencies: list[dict[str, Any]] = field(default_factory=list)
    #: id -> (bead, tier) of every legal part; when set, a part outside it is a harness bug and raises.
    table: dict[str, tuple[str, Tier]] | None = None
    #: When set, only the parts whose ids it names run; the others are not run and not recorded (a one-part rerun, --only).
    only: frozenset[str] | None = None
    results: list[Result] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)

    def part(self, ident: str, bead: str, tier: Tier, fn: Part) -> Result:
        if self.table is not None and self.table.get(ident) != (bead, tier):
            raise KeyError(f"part {ident!r} ({bead}, {tier.value}) is not in the catalog as such")
        if self.only is not None and ident not in self.only:
            return None  # type: ignore[return-value]  (a part outside --only is neither run nor recorded)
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
        base = {"NX_MCP_HOST": "codex", **engine_env(state, port), **(self.server_env_extra if self.server_cmd else {}), **extra}
        return self.sb.env(base)

    def engine_server_env(self, engine: StubIdentityEngine | SilentListener, **extra: str) -> dict[str, str]:
        """The environment of a Nexus server that talks to a harness-started stand-in engine. ``NX_ALLOW_PROD_WRITE`` is set
        here and only here, and :func:`allow_write_env` refuses anything that is not a running stand-in."""
        return self.server_env("stub", engine.port, **allow_write_env(engine), **extra)

    @property
    def observation(self) -> str:
        """``model`` or ``hook``: what a prompt's ``model_input`` is read from (see :attr:`model_input_from`)."""
        if self.model_input_from not in ("auto", "model", "hook"):
            raise ValueError(f"model_input_from is {self.model_input_from!r}")
        return ("hook" if self.real_model else "model") if self.model_input_from == "auto" else self.model_input_from

    def thread(self, app: AppServer, box: Sandbox, sandbox: str | None = None, label: str = "") -> tuple[str, dict[str, str]]:
        """Start a thread, read back the sandbox and approval policy Codex applied, and record both. A policy that differs from
        the request raises (the part fails): a thread that ran under a wider sandbox than asked proves nothing about the sandbox."""
        thread, policy = start_thread(app, box, sandbox or self.thread_sandbox, self.approval_policy)
        self.policies.append({"thread": label, **policy})
        return thread, policy

    def sandbox_for(self, bead: str) -> str:
        return SANDBOX_OF.get(bead, self.thread_sandbox)

    def server_command(self, box: Sandbox | None = None) -> list[str]:
        """The command of the ``nexus`` server: the fixture's, else the build's own ``nx-mcp-codex`` (never the one on the ambient
        PATH, which is some other build: ``Skip`` says so)."""
        if self.server_cmd:
            return list(self.server_cmd)
        exe = (box or self.sb).which("nx-mcp-codex")
        if not exe:
            raise Skip((box or self.sb).missing_reason("nx-mcp-codex"))
        return [exe]

    def start_mcp(self, env: dict[str, str]) -> McpStdio:
        return McpStdio(self.server_command(), env, self.sb.project, clock=self.clock)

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
            box.write_config(nexus_server_config(self.server_command(box), self.engine_server_env(engine)))
        if trust:
            trust_hooks(self, box)
        return box, roots

    @contextmanager
    def turn_session(self, name: str, *, engine: StubIdentityEngine | SilentListener | None = None, trust: bool = True,
                     extra_args: tuple[str, ...] = (), server_config: str | None = None,
                     sandbox: str | None = None) -> Iterator[TurnSession]:
        """A fresh home, hooks trusted, the fixture model, and (with ``engine``) a ``nexus`` server on the stand-in engine."""
        with FixtureModel() as model:
            box, roots = self.prepared_home(name, model, engine=engine, trust=trust, server_config=server_config)
            with self.app(box, *extra_args) as app:
                thread, policy = self.thread(app, box, sandbox, name)
                yield TurnSession(self, box, app, model, thread, roots, name, policy)


@dataclass
class TurnSession:
    ctx: Ctx
    sb: Sandbox
    app: AppServer
    model: FixtureModel
    thread: str
    roots: dict[str, Path]
    name: str = ""
    #: The sandbox and approval policy Codex reported applying to this thread.
    policy: dict[str, str] = field(default_factory=dict)
    #: Every MCP tool the model called in this session's prompts, in order, each with the time span it ran in (see :func:`who_handled`).
    tool_calls: list[ModelCall] = field(default_factory=list)

    @property
    def observed_via(self) -> str:
        """What this session's ``model_input`` is read from, in words for a result's text."""
        return ("the context entries Codex reported on the hook runs (the real model's request is not visible)"
                if self.ctx.observation == "hook" else "the fixture model's request")

    def hook_keys(self) -> set[tuple[str, int]]:
        """``(source path, display order)`` of the build's prompt hook: the one whose run a prompt reports. ``mailbox_peek``'s hook
        when the build has one, else every plugin prompt hook. Empty when none is listed (hooks disabled), and then any prompt hook
        run that appears counts as a run."""
        listed = [h for h in plugin_hooks(self.app, self.sb) if str(h.get("eventName", "")).lower() == "userpromptsubmit"]
        peek = [h for h in listed if h.get("tool") == "mailbox_peek"]
        return {(str(h.get("sourcePath")), int(h.get("displayOrder", 0))) for h in (peek or listed)}

    def prompt(self, text: str, *, timeout: float = 120.0) -> Prompt:
        """One prompt in this thread. The turn must complete, or the prompt did not stay usable (``TurnFailed``)."""
        app, clock = self.app, self.ctx.clock
        keys = self.hook_keys()
        seen, inputs, at = len(app.events), len(self.model), clock()
        app.rpc("turn/start", {"threadId": self.thread, "input": [{"type": "text", "text": text}]})
        done = app.until(lambda m: m.get("method") == "turn/completed" and m.get("params", {}).get("threadId") == self.thread,
                         timeout)
        status = str(done["params"].get("turn", {}).get("status"))
        if status != "completed":
            raise TurnFailed(f"the turn ended {status}: {str(done['params'].get('turn', {}).get('error'))[:200]}")
        fresh = app.events[seen:]
        def ours(event: dict[str, Any]) -> bool:
            run = event["params"].get("run", {})
            return prompt_event(run) and (not keys or (str(run.get("sourcePath")), int(run.get("displayOrder", 0))) in keys)

        hooks = [e for e in fresh if e["method"] == "hook/completed" and ours(e)]
        starts = [e for e in fresh if e["method"] == "hook/started" and ours(e)]
        seen = hook_context(fresh) if self.ctx.observation == "hook" else self.model.new_since(inputs)
        via = self.observed_via
        floor = hooks[0]["_at"] if hooks else at  # the model runs after the hook: no call of it began before the hook ended
        calls = [replace(c, floor_s=floor) for c in model_tool_calls(fresh, self.thread)]
        self.tool_calls.extend(calls)
        out = Prompt(text, at, status, hooks[0]["params"]["run"] if hooks else None,
                     starts[0]["_at"] if starts else None, hooks[0]["_at"] if hooks else None, seen, via, tuple(calls))
        row = {"session": self.name, "prompt": text[:48], "hook": out.hook_status, "latency_s": out.latency_s}
        if calls:  # what the model did after the hook, in seconds after the prompt began: the evidence an attribution rests on
            row["model_calls"] = [{"tool": c.tool, "failed": c.failed, "unchecked": c.unchecked, "from_s": round(c.started_s - at, 3),
                                   "to_s": round(c.completed_s - at, 3), "arguments": sorted(c.arguments)} for c in calls]
        self.ctx.latencies.append(row)
        return out


def prompt_event(run: dict[str, Any]) -> bool:
    return str(run.get("eventName", "")).lower() == "userpromptsubmit"


def hook_context(events: list[dict[str, Any]]) -> str:
    """What every prompt hook that completed in ``events`` says it injected: the ``context`` entries of ``hook/completed`` (Codex
    0.178 lists them in the run's ``entries``). With a real model the harness sees no request, so this is the nearest view of
    what reached the model: what Codex itself reports adding. An ``error`` entry (a refused hook) is not context."""
    texts = [str(entry.get("text", "")) for e in events if e["method"] == "hook/completed" and prompt_event(e["params"].get("run", {}))
             for entry in e["params"]["run"].get("entries") or [] if entry.get("kind") == "context"]
    return "\n".join(texts)


def model_tool_calls(events: list[dict[str, Any]], thread: str) -> list[ModelCall]:
    """The MCP tool calls the model made on ``thread`` in ``events``: every completed ``mcpToolCall`` item of the ``nexus`` server
    (``ThreadItem`` of the App Server protocol, which names ``server``, ``tool``, ``status`` and ``arguments``), with the harness
    times of its ``item/started`` and ``item/completed`` events. A call Codex marked ``failed`` is kept and flagged: it sent its
    requests, and explains those, but never mail it took. A call of another server, a declined or still running one, or one without a
    tool name explains nothing and is left out. With no ``item/started`` the start is the completion less the item's ``durationMs``,
    else the completion itself (a span of no length). A call whose result holds the peek's fixed "could not be checked" notice is
    flagged ``unchecked``."""
    def items(method: str) -> list[tuple[dict[str, Any], float]]:
        return [(e["params"]["item"], float(e.get("_at", 0.0))) for e in events if e["method"] == method
                and e["params"].get("threadId") == thread and isinstance(e["params"].get("item"), dict)]

    begun = {str(i.get("id")): at for i, at in items("item/started") if i.get("type") == "mcpToolCall"}
    calls: list[ModelCall] = []
    for item, done_at in items("item/completed"):
        if item.get("type") != "mcpToolCall" or not item.get("tool") or item.get("server") != NEXUS_SERVER \
                or item.get("status") not in ("completed", "failed"):
            continue
        ms = item.get("durationMs")
        start = begun.get(str(item.get("id")), done_at - float(ms) / 1000 if isinstance(ms, (int, float)) else done_at)
        args = item.get("arguments")
        calls.append(ModelCall(str(item["tool"]), start, done_at, str(item.get("id", "")), arguments=args if isinstance(args, dict) else {},
                               failed=item.get("status") == "failed",
                               unchecked=bool(UNCHECKED_RE.search(json.dumps(item.get("result") or "", default=str)))))
    return calls


@dataclass(frozen=True)
class Handling:
    """Who took mail on the stand-in engine: the requests a model tool call explains, and the ones none does."""

    by_model: list[tuple[str, Touch, str]]  # (message id, request, the tool that explains it)
    unexplained: list[tuple[str, Touch]]

    @property
    def ok(self) -> bool:
        return not self.unexplained

    @property
    def touched(self) -> list[tuple[str, Touch]]:
        return sorted([(m, t) for m, t, _ in self.by_model] + self.unexplained, key=lambda pair: pair[1].at_s)

    def describe(self, origin_s: float = 0.0) -> str:
        """The requests in words, with seconds after ``origin_s``: which the model made and which nothing explains."""
        if not self.touched:
            return "no claim, ack or hand-back reached the engine"

        def one(mail: str, touch: Touch, who: str) -> str:
            return f"{touch.route.rsplit('/', 1)[-1]} on {mail[:12]} at +{touch.at_s - origin_s:.1f} s ({who})"

        parts = [one(m, t, f"the model, through its tool {tool}") for m, t, tool in self.by_model]
        parts += [f"POST {t.route} on {m[:12]} at +{t.at_s - origin_s:.1f} s (no model tool call explains it, so the hook or the "
                  "server it runs made it)" for m, t in self.unexplained]
        return "; ".join(parts)


def who_handled(engine: StubIdentityEngine, calls: Sequence[ModelCall], since_s: float = 0.0) -> Handling:
    """Match every request at or after ``since_s`` that took mail on the engine to one tool call the model made: a call of the
    request's verb whose span holds the request's time (one call explains one request, and nothing at or before the hook's end is a
    call's) and whose claimant, subspace or claim id do not contradict the request. A hook's peek reads and takes nothing, so a
    request left over is a hook that took mail: the part's failure. A message the model itself claimed and acked is gone from the
    pending list and is no failure."""
    pool = Unused(calls)
    to = {m.id: m.to for m in engine.mail}
    by_model: list[tuple[str, Touch, str]] = []
    unexplained: list[tuple[str, Touch]] = []
    for mail, touch in engine.touches_since(since_s):
        body = {"claimant": touch.claimant, "subspace": f"mailbox/{to.get(mail, '')}", "claim_id": touch.claim_id}
        call = pool.take(route_tools(touch.route), touch.at_s, body, mail=True)
        (by_model.append((mail, touch, call.tool)) if call else unexplained.append((mail, touch)))
    return Handling(by_model, unexplained)


@dataclass(frozen=True)
class Taken:
    """What happened to the mail a check is waiting on: why it fails (None when nothing the hook did took it), and the messages the
    model's own tool calls took."""

    why: str | None
    by_model: frozenset[str]
    handled: Handling


def mail_taken(engine: StubIdentityEngine, who: str, ids: Sequence[str], calls: Sequence[ModelCall], origin_s: float = 0.0) -> Taken:
    """Whether the hook (or the server it runs) took any of the messages ``ids`` sent to ``who``. A request that took mail with no model
    tool call behind it, in time and by arguments, is the hook's, and fails; a message the model claimed and acked itself is gone from
    the pending list and is no failure. A message that left the list with no request behind it fails too."""
    handled = who_handled(engine, calls)
    by_model = frozenset(m for m, _ in handled.touched)
    if not handled.ok:
        why = (f"mail was taken by a request that no model tool call explains, so the hook (or the server it runs) took it: a peek must "
               f"not ({handled.describe(origin_s)})")
        return Taken(why, by_model, handled)
    pending = {m.id for m in engine.pending(who)}
    gone = [m for m in ids if m not in pending and m not in by_model]
    why = f"the message {gone[0][:12]} is no longer pending and no request on the engine took it" if gone else None
    return Taken(why, by_model, handled)


def _words(value: Any) -> str:
    return re.sub(r"[^a-z]", "", str(value).lower())


def applied_policy(response: dict[str, Any]) -> dict[str, str]:
    """The sandbox and approval policy a ``thread/start`` response says Codex applied (``{"type": "workspaceWrite"}`` and
    ``"never"`` on 0.178); an answer without them is an error, not a pass."""
    sandbox = response.get("sandbox")
    kind = sandbox.get("type") if isinstance(sandbox, dict) else sandbox
    approval = response.get("approvalPolicy")
    if not kind or approval is None:
        raise AssertionError(f"thread/start did not report the policy it applied (sandbox {sandbox!r}, approvalPolicy {approval!r})")
    return {"sandbox": str(kind), "approval": str(approval)}


def start_thread(app: AppServer, sb: Sandbox, sandbox: str = "read-only", approval: str = "never") -> tuple[str, dict[str, str]]:
    """``thread/start`` with a sandbox and approval policy; returns the thread id and the policy read back from the answer.
    Raises when Codex applied a different policy from the one requested."""
    answer = app.rpc("thread/start", {"cwd": str(sb.project), "sandbox": sandbox, "approvalPolicy": approval})
    got = applied_policy(answer)
    if _words(got["sandbox"]) != _words(sandbox) or _words(got["approval"]) != _words(approval):
        raise AssertionError(f"asked for sandbox {sandbox} with approval {approval}, but Codex applied sandbox {got['sandbox']} "
                             f"with approval {got['approval']}")
    return answer["thread"]["id"], {"requested_sandbox": sandbox, "requested_approval": approval,
                                    "applied_sandbox": got["sandbox"], "applied_approval": got["approval"]}


def new_thread(app: AppServer, sb: Sandbox, sandbox: str = "read-only", approval: str = "never") -> str:
    return start_thread(app, sb, sandbox, approval)[0]


def latency_table(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Every prompt's hook latency and its min, median (the p50) and max. A prompt whose hook reported no duration has no row
    in the figures and is counted apart: a missing duration is never read as zero."""
    values = sorted(float(r["latency_s"]) for r in rows if isinstance(r.get("latency_s"), (int, float)))
    middle = (values[(len(values) - 1) // 2] + values[len(values) // 2]) / 2 if values else None
    return {"prompts": rows, "n": len(rows), "measured": len(values), "unmeasured": len(rows) - len(values),
            "min_s": values[0] if values else None, "median_s": middle, "p50_s": middle, "max_s": values[-1] if values else None}


def fmt_s(value: float | None) -> str:
    return "no duration" if value is None else f"{value:.2f} s"


def nexus_server_config(cmd: list[str] | str, env: dict[str, str], enabled_tools: tuple[str, ...] | None = None) -> str:
    """A ``[mcp_servers.nexus]`` that replaces the plugin's: the same ``nx-mcp-codex``, with the stand-in engine's environment
    (the throwaway home's own ``env`` plus only the keys that point at the engine). ``enabled_tools`` restricts the model to
    those tools of the server; the hook is not a model tool and is unaffected."""
    keys = ("NX_MCP_HOST", "NX_SERVICE_HOST", "NX_SERVICE_PORT", "NX_SERVICE_TOKEN", "NX_STORAGE_BACKEND", "NX_ALLOW_PROD_WRITE",
            "NEXUS_CONFIG_DIR", "HOME", "TMPDIR", "NX_NO_TELEMETRY")
    parts = [cmd] if isinstance(cmd, str) else list(cmd)
    keys = keys + tuple(k for k in env if k.startswith("STUB_"))
    lines = "".join(f"{k} = {json.dumps(env[k])}\n" for k in keys if k in env)
    restrict = "" if enabled_tools is None else f"enabled_tools = {json.dumps(list(enabled_tools))}\n"
    return (f"\n[mcp_servers.nexus]\ncommand = {json.dumps(parts[0])}\nargs = {json.dumps(parts[1:])}\nstartup_timeout_sec = 24\n"
            f"{restrict}[mcp_servers.nexus.env]\n{lines}")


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
            raise NotImplementedPart(f"the stand-in cannot read the recipient of a tuples/out body (keys {keys}): it reads "
                                     "keys.to, then the tail of the subspace (mailbox_send's shape)")
        return mail.id


def only_identity(engine: StubIdentityEngine, who: str, since_s: float, what: str) -> int:
    """Every mailbox read the engine saw at or after ``since_s`` carried the token of ``who`` (the Codex thread's identity), and
    there was at least one. Another identity in the engine's issue list (the peer's) is no failure: only the reads count. Returns
    how many reads were examined."""
    reads = engine.peeks_since(since_s)
    if not reads:
        raise AssertionError(f"{what}: the engine saw no mailbox read in the window, so no identity was examined")
    seen = [engine.token_identity(r.token) for r in reads]
    if foreign := sorted({str(i) for i in seen if i != who}):
        raise AssertionError(f"{what}: {len(reads)} mailbox read(s) in the window, and some carried {foreign} instead of {who}")
    return len(reads)


def bind_thread(ctx: Ctx, app: Any, thread: str, engine: StubIdentityEngine) -> None:
    """Make the thread's first nexus tool call, a read of a mailbox nobody sends to. A thread binds its identity on such a
    call and never on the prompt hook's mail check (RDR-268), so a check that mails a thread binds it first. A bind that
    failed leaves the call itself answering, so the sign of one is that the engine issued no token. The pause keeps this
    call's requests out of the next prompt's window."""
    args = {"subspace": "mailbox/i999", "keys_pattern": {"to": "i999"}, "n": 1}
    issued = len(engine.issued)
    call = app.rpc("mcpServer/tool/call", {"threadId": thread, "server": "nexus", "tool": "tuple_rd", "arguments": args}, seconds=60)
    if len(engine.issued) == issued:
        raise AssertionError(f"the engine issued no identity token for the thread's first tool call: {str(call)[:200]}")
    ctx.sleep(0.1)


def codex_identity(engine: StubIdentityEngine) -> str:
    """The identity the Codex thread's server bound: the first the stand-in minted (the thread is bound before the peer is made)."""
    if not engine.issued:
        raise NotImplementedPart("the Codex thread's server never reached the stand-in engine, so there is no identity to mail")
    return engine.issued[0].identity


def expect_delivery(engine: StubIdentityEngine, prompt: Prompt, tuple_id: str, what: str, *, unrouted_before: int = 0) -> None:
    """The reference of ``tuple_id`` must be in what THIS prompt added to the model. When it is not and a request in this
    prompt's window (``unrouted_before`` is ``len(engine.unrouted)`` taken before the prompt) went to a route the stand-in does
    not serve, that is the stand-in's gap (not implemented), not the build's failure; an unrouted request from an earlier
    window says nothing about this one."""
    if tuple_id in prompt.model_input:
        return
    # Only a request on a mail or identity route can explain a missing reference. Catalog, vector and taxonomy calls that the
    # Nexus server makes in the same window (a server that starts inside it) cannot have carried the mail, so they do not excuse it.
    if stray := [r for r in engine.unrouted_since(unrouted_before) if r.split(" ", 1)[-1].startswith(("/v1/tuples", "/v1/identity"))]:
        raise NotImplementedPart(f"{what}: a request in this prompt's window went to {sorted(set(stray))}, which the stand-in does "
                                 "not serve")
    raise AssertionError(f"{what}: the reference {tuple_id} never reached the model (hook {prompt.hook_status}, "
                         f"{prompt.latency_s} s); the model saw {prompt.model_input[:120]!r}")
