#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install gate for the native Codex package, run against a real Codex CLI (RDR-268, nexus-hxa24).

The gate builds this tree's wheel into a throwaway tool environment, renders the Codex packages into a throwaway
marketplace, installs them into a throwaway ``CODEX_HOME`` with the Codex CLI, and checks what Codex then shows the
model and starts. It calls no model unless step 6 is asked for. Every Codex process gets a fresh ``CODEX_HOME`` and ``HOME``
under the work directory and a minimal environment built from scratch, so the user's own Codex config and skills are
never read or written, and the user's credentials only in step 6, where they are linked and not copied.

Steps (each reports its checks):

1. wheel   ``uv build`` this tree, ``uv tool install`` it into a temp UV_TOOL_DIR / UV_TOOL_BIN_DIR; the installed
           ``nexus`` files must equal this tree's, so ``nx-mcp-codex`` and ``nx-mcp-catalog`` come from here.
2. install ``build_codex_plugins.py --local``, ``codex plugin marketplace add``, ``codex plugin add`` for every plugin.
   hooks   the rendered manifest declares ``extensions["com.openai"].hooks``; Codex's own ``hooks/list`` (``codex app-server``) shows
           the six conexus hooks loaded from the installed plugin, all untrusted in a fresh home and all trusted once each listed
           hash is written to ``config.toml``; each command hook is run as Codex would (installed ``nx-hook`` on PATH, ``PLUGIN_ROOT``
           set) on a sample input and its output held to the generated output schema of its event.
3. prompt  ``codex debug prompt-input``: the conexus skills appear namespaced, the user-only skills do not, and no
           Claude-only construct shows.
4. servers ``codex mcp list --json`` resolves the plugin servers; each is started with the entry's command, args, env
           and cwd and driven through initialize and tools/list. Tool specs are measured the way Codex 0.177.4 does
           (``mcp_tool_exposure.rs``, ``tools/src/mcp_tool.rs``, ``responses_api.rs``): a tool is counted as the spec the
           model gets, the function declaration inside a namespace named for the server whose description is the server's
           instructions (Codex's ``model_spec_bytes``), and that wrapped spec may be at most 8,000 bytes; every
           agent-plugin tool together may be under 64,000. A declaration that alone passes 8,000 bytes loses its
           parameters in Codex, so the gate also fails it as collapsed.
5. user    ``nx codex install-servers --home <CODEX_HOME>``; ``codex mcp list --json`` then shows the user-level
           entries in place of the plugin's (``tool_timeout_sec`` 600 on nexus), the servers start from them, a second
           run changes nothing, and ``--remove`` brings the plugin's entries back. The same command copies the
           plugin's agent profiles into ``CODEX_HOME/agents`` and ``--remove`` takes them out.

6. mail    only with ``--live-mail`` (or ``NX_CODEX_GATE_LIVE_MAIL=1``), because it spends two model turns. A second throwaway
           home holds the installed conexus plugin with only its ``UserPromptSubmit`` hook trusted (the ``mcp_tool`` hook that
           calls ``mailbox_peek``), a user-level ``nexus`` server that is the real ``nx-mcp-codex`` with the engine side of ``mail_peek`` (identity
           token, capability flag, mailbox read and sender lookup) replaced by a file of synthetic references
           (``mail_hook_launcher.py``), and the signed-in credentials *linked* in just before the turns, never copied, with
           ``cli_auth_credentials_store = "file"`` pinned. Turn one has an empty mailbox and the turn must carry no mail
           message; turn two has one synthetic reference and the model must be shown its line. The step records the real
           file's digest and mtime first and fails unless the digest is unchanged and the link is still a link to it; a
           link Codex replaced with a file is never deleted (its bytes are moved over the real file when that is unchanged,
           or kept beside it), and the link is removed. The step does not run when an earlier check has failed.

What it cannot check: a running engine (``tools/call``) and the engine's own mailbox route (the identity tests cover it),
that a skill is followed, and a server that needs the network to start (context7 is HTTP; serena starts only when uv has it
cached, and the gate runs uv offline). It calls no model unless ``--live-mail`` asks for the two turns of step 6.

Exit status: 0 passed, 1 failed, 3 no Codex CLI (1 instead when ``--require`` or ``NX_CODEX_GATE_REQUIRED=1``).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import pwd
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

if str(Path(__file__).resolve().parent) not in sys.path:  # loaded by path from a test or another script: its sibling modules must resolve
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from phase3_appserver import opt_out_of_telemetry  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CODEX_BIN_ENV = "NX_CODEX_BIN"
REQUIRED_ENV = "NX_CODEX_GATE_REQUIRED"
LIVE_MAIL_ENV = "NX_CODEX_GATE_LIVE_MAIL"
LIVE_MODEL_ENV = "NX_CODEX_GATE_MODEL"
#: Fast and cheap; the reviewer live test uses the same default.
LIVE_MODEL = "gpt-6-luna"
LAUNCHER = Path(__file__).with_name("mail_hook_launcher.py")
#: One synthetic reference, in the shape of the engine's ``mailbox_peek`` answer; the sender is not a real session.
SYNTHETIC_REF = "ab" * 32
SYNTHETIC_MAIL = {"messages": [{"id": SYNTHETIC_REF, "created_at": "2026-12-15T00:00:00Z", "from": "a0123456789abcdef", "sender_session": None}]}
NO_MAIL = {"messages": []}
#: Where the ChatGPT app keeps the Codex CLI on macOS; used only when ``NX_CODEX_BIN`` is unset and PATH has no codex.
MAC_APP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
EXIT_NO_CODEX = 3

# Codex 0.177.4 limits (codex-rs/core/src/mcp_tool_exposure.rs, tools/src/mcp_tool.rs, tools/src/responses_api.rs,
# core/src/tools/handlers/mcp.rs at tag rust-v0.177.4).
MAX_SPEC_BYTES = 8_000
MAX_TOTAL_BYTES = 64_000
MAX_TOOL_DESCRIPTION_BYTES = 1_000
MAX_NAMESPACE_DESCRIPTION_BYTES = 1_000
#: The `JsonSchema` struct Codex deserialises a tool's input schema into keeps these keys and drops the rest.
_SCHEMA_KEYS = ("$ref", "type", "description", "encrypted", "enum", "items", "minItems", "properties", "required",
                "additionalProperties", "anyOf", "oneOf", "allOf", "$defs", "definitions")
_EMPTY_PARAMETERS = {"type": "object", "properties": {}, "additionalProperties": True}

PLUGINS = ("conexus", "sn", "conexus-prose-edit")
MARKETPLACE = "nexus-local"
#: The plugin servers the gate must see start (sn's serena and context7 are measured when they can start).
CORE_SERVERS = ("nexus", "nexus-catalog", "sequential-thinking")
#: The two review profiles install-servers copies into CODEX_HOME/agents; the build renders one profile per shared role.
AGENT_ROLES = {"nexus-code-review-expert", "nexus-substantive-critic"}
#: What install-servers writes for the conexus plugin; sequential-thinking stays the plugin's (its cached path carries the version).
USER_SERVERS = ("nexus", "nexus-catalog")


@dataclass
class Check:
    step: str
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    sizes: dict[str, Any] = field(default_factory=dict)
    codex_version: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)

    def add(self, step: str, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append(Check(step, name, bool(ok), detail))
        return bool(ok)

    def count(self, name: str, n: int) -> None:
        self.counts[name] = self.counts.get(name, 0) + n

    def render(self) -> str:
        lines = [f"codex install gate: {self.codex_version or 'no codex'}"]
        for check in self.checks:
            lines.append(f"  [{'ok' if check.ok else 'FAIL'}] {check.step}: {check.name}" +
                         (f" -- {check.detail}" if check.detail else ""))
        lines.append("examined: " + ", ".join(f"{k}={v}" for k, v in sorted(self.counts.items())))
        lines.append("skipped: " + ("; ".join(self.skipped) if self.skipped else "none"))
        failed = [c for c in self.checks if not c.ok]
        lines.append(f"{len(self.checks)} checks, {len(failed)} failed: {'PASS' if self.ok else 'FAIL'}")
        return "\n".join(lines)



def hooks_listing(codex: Path, cwd: Path, timeout: float, env: Mapping[str, str]) -> dict[str, Any] | None:
    """The ``hooks/list`` answer of a short-lived ``codex app-server`` for *cwd*, or None when it did not come in time. It starts
    app-server, which syncs plugins and creates databases in ``CODEX_HOME``: *env* must name a throwaway home. The shipped doctor
    never does this; the gate uses it as the reference the doctor's own trust computation is checked against."""
    proc = subprocess.Popen([str(codex), "app-server", "--listen", "stdio://"], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1, env=dict(env))
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    try:
        assert proc.stdin is not None
        for message in ({"id": 1, "method": "initialize",
                         "params": {"clientInfo": {"name": "nx-gate", "version": "1"}, "capabilities": {"experimentalApi": True}}},
                        {"method": "initialized"},
                        {"id": 2, "method": "hooks/list", "params": {"cwds": [str(cwd)]}}):
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
        end = time.monotonic() + timeout
        while True:
            try:
                line = lines.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty:
                return None
            if line is None:
                return None
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if isinstance(reply, dict) and reply.get("id") == 2:
                result = reply.get("result")
                return result if isinstance(result, dict) else None
    finally:
        try:
            proc.stdin.close()  # type: ignore[union-attr]
            proc.wait(timeout=3)
        except (OSError, subprocess.SubprocessError):
            proc.kill()


class GateAbort(Exception):
    """A step cannot go on (a command failed, a file is missing); the later steps are skipped."""


# ---------------------------------------------------------------------------------------------------------------------
# Finding Codex


def locate_codex(env: Mapping[str, str] | None = None) -> Path | None:
    """The Codex CLI to use: ``NX_CODEX_BIN`` (which must exist), else ``codex`` on PATH, else the macOS app's copy."""
    env = os.environ if env is None else env
    named = env.get(CODEX_BIN_ENV, "").strip()
    if named:
        path = Path(named).expanduser()
        if not path.is_file():
            raise GateAbort(f"{CODEX_BIN_ENV}={named} is not a file")
        return path
    found = shutil.which("codex", path=env.get("PATH"))
    if found:
        return Path(found)
    return MAC_APP_CODEX if MAC_APP_CODEX.is_file() else None


# ---------------------------------------------------------------------------------------------------------------------
# Measuring tool specs the way Codex 0.177.4 does


def _truncate(text: str, limit: int) -> str:
    """``take_bytes_at_char_boundary``: at most *limit* bytes, cut on a character boundary."""
    data = text.encode("utf-8")
    return text if len(data) <= limit else data[:limit].decode("utf-8", errors="ignore")


def project_schema(node: Any) -> Any:
    """What Codex's ``JsonSchema`` keeps of an MCP input schema: the keys it models, ``properties`` sorted by name.

    ``prepare_tool_input_schema`` also infers missing types and ``compact_large_tool_schema`` shrinks a schema over
    5,000 bytes; neither is reproduced, so a measurement is exact for a schema that needs neither and a safe over-count
    for one that Codex compacts.
    """
    if isinstance(node, list):
        return [project_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key in _SCHEMA_KEYS:
        if key not in node:
            continue
        value = node[key]
        if key in ("properties", "$defs", "definitions") and isinstance(value, dict):
            out[key] = {name: project_schema(value[name]) for name in sorted(value)}
        elif key in ("items", "additionalProperties", "anyOf", "oneOf", "allOf"):
            out[key] = project_schema(value)
        else:
            out[key] = value
    return out


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class ToolSize:
    name: str
    declaration_bytes: int  # the function declaration alone; over 8,000 it collapses (below)
    spec_bytes: int  # the namespace-wrapped spec: the number the 8,000-byte per-tool cap and the 64,000-byte total are tested on
    collapsed: bool  # over 8,000: Codex replaces the parameters with an empty object schema


def tool_size(server: str, instructions: str, tool: Mapping[str, Any]) -> ToolSize:
    """The size of one tool as Codex counts it for an agent plugin (``model_spec_bytes``)."""
    schema = dict(tool.get("inputSchema") or {})
    if schema.get("properties") is None:
        schema["properties"] = {}
    declaration = {"name": tool["name"], "description": _truncate(tool.get("description") or "", MAX_TOOL_DESCRIPTION_BYTES),
                   "strict": False, "parameters": project_schema(schema)}
    declared = len(_compact(declaration).encode("utf-8"))
    collapsed = declared > MAX_SPEC_BYTES
    if collapsed:
        declaration["parameters"] = _EMPTY_PARAMETERS
    spec = {"type": "namespace", "name": f"mcp__{server.replace('-', '_')}__",
            "description": _truncate(instructions or "", MAX_NAMESPACE_DESCRIPTION_BYTES),
            "tools": [{"type": "function", **declaration}]}
    return ToolSize(tool["name"], declared, len(_compact(spec).encode("utf-8")), collapsed)


def budget_verdict(sizes: Mapping[str, list[ToolSize]]) -> tuple[bool, str]:
    """Whether every tool fits the per-tool and the shared limit; the detail names the totals and the worst tool."""
    all_tools = [t for tools in sizes.values() for t in tools]
    total = sum(t.spec_bytes for t in all_tools)
    worst = max(all_tools, key=lambda t: t.spec_bytes, default=None)
    over = [t.name for t in all_tools if t.spec_bytes > MAX_SPEC_BYTES]
    collapsed = [t.name for t in all_tools if t.collapsed]
    per_server = ", ".join(f"{s}={sum(t.spec_bytes for t in tools):,}B/{len(tools)}" for s, tools in sizes.items())
    ok = bool(all_tools) and total < MAX_TOTAL_BYTES and not over and not collapsed  # no tools measured is not a pass
    detail = (f"{total:,} B of {MAX_TOTAL_BYTES:,} over {len(all_tools)} tools ({per_server}); largest "
              f"{worst.name if worst else '-'} {worst.spec_bytes if worst else 0:,} B of {MAX_SPEC_BYTES:,}")
    if over or collapsed:
        detail += f"; over the per-tool limit: {over}; parameters collapsed: {collapsed}"
    return ok, detail


# ---------------------------------------------------------------------------------------------------------------------
# A stdio MCP client (newline-delimited JSON-RPC, as Codex speaks it)


#: How long the client waits for the stderr reader to drain after the server's stdout
#: ends, and at close. Bounded because a grandchild can keep the stderr pipe open.
STDERR_DRAIN_S: float = 2.0


class StdioServer:
    def __init__(self, command: list[str], env: Mapping[str, str], cwd: str | None, *, timeout: float = 90.0) -> None:
        self.timeout = timeout
        self.proc = subprocess.Popen(command, env=dict(env), cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True)
        self._out: queue.Queue[str | None] = queue.Queue()
        self._err: list[str] = []
        threading.Thread(target=self._pump_out, daemon=True).start()
        self._err_thread = threading.Thread(target=self._pump_err, daemon=True)
        self._err_thread.start()
        self._next = 0

    def _pump_out(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            self._out.put(line)
        self._out.put(None)

    def _pump_err(self) -> None:
        assert self.proc.stderr
        for line in self.proc.stderr:
            self._err.append(line)
            del self._err[:-60]

    @property
    def stderr_tail(self) -> str:
        return "".join(self._err)[-1500:]

    def _exited(self, method: str) -> GateAbort:
        # The server is gone, but the stderr reader may not have drained its last words
        # yet. Wait for it, bounded: a grandchild that inherited stderr can hold the pipe
        # open after the server has exited.
        self._err_thread.join(timeout=STDERR_DRAIN_S)
        return GateAbort(f"the server exited before it answered {method}; stderr: {self.stderr_tail}")

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin
        try:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            # A server that exited before reading its stdin closes the pipe under us
            # (ValueError: a write on a pipe already closed by a previous failure).
            raise self._exited(str(message.get("method"))) from None

    def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self._next += 1
        ident = self._next
        self._send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                line = self._out.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise GateAbort(f"no answer to {method} in {self.timeout:.0f} s; stderr: {self.stderr_tail}") from None
            if line is None:
                raise self._exited(method)
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue  # a stray line on stdout is not a response
            if message.get("id") != ident:
                continue
            if "error" in message:
                raise GateAbort(f"{method} returned {message['error']}")
            return message["result"]

    def notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    def list_tools(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        init = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "codex-install-gate", "version": "0"}})
        self.notify("notifications/initialized")
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools += page["tools"]
            cursor = page.get("nextCursor")
            if not cursor:
                return init, tools

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._err_thread.join(timeout=STDERR_DRAIN_S)


# ---------------------------------------------------------------------------------------------------------------------
# The gate


# ---------------------------------------------------------------------------------------------------------------------
# Hooks (RDR-268 Steps 4 and 7)

#: What the conexus hooks file declares: the event names of ``hooks/list`` and how many handlers each has.
HOOK_EVENTS: dict[str, int] = {"sessionStart": 1, "userPromptSubmit": 1, "preToolUse": 1, "preCompact": 1, "stop": 1, "sessionEnd": 1}
#: An input for each hook event, with the fields of the generated input schemas (codex-rs/hooks/schema/generated).
HOOK_SAMPLES: dict[str, dict[str, Any]] = {
    "SessionStart": {"hook_event_name": "SessionStart", "source": "startup", "model": "m", "permission_mode": "default"},
    # A delegated child's shell call (agent_id) that the guard denies in any project mode: a force push is in the seatbelt's text rules.
    "PreToolUse": {"hook_event_name": "PreToolUse", "turn_id": "t", "tool_use_id": "u", "model": "m", "permission_mode": "default",
                   "tool_name": "Bash", "tool_input": {"command": "git push --force origin develop"}, "agent_id": "a1", "agent_type": "default"},
    "PreCompact": {"hook_event_name": "PreCompact", "trigger": "manual", "turn_id": "t", "model": "m"},
    "Stop": {"hook_event_name": "Stop", "turn_id": "t", "stop_hook_active": False, "last_assistant_message": "done", "model": "m",
             "permission_mode": "default"},
    "SessionEnd": {"hook_event_name": "SessionEnd", "reason": "other"},
}
SAMPLE_THREAD = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"
SAMPLE_TURN = "019b7c2e-5000-7c11-8d3e-000000000001"
#: A turn that edited a file and dispatched no review: the one input on which the Stop hook, with ``NX_CODEX_REQUIRE_REVIEWS=1``,
#: prints something. Without both the sample's output check would be an empty string passing a schema it never met.
SAMPLE_ROLLOUT_LINE = {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "call_id": "c",
                                                           "input": "*** Begin Patch\n*** End Patch\n",
                                                           "internal_chat_message_metadata_passthrough": {"turn_id": SAMPLE_TURN}}}
OUTPUT_SCHEMAS = ROOT / "tests" / "fixtures" / "codex_hooks"
_EVENT_SLUG = {"SessionStart": "session-start", "PreToolUse": "pre-tool-use", "PreCompact": "pre-compact", "Stop": "stop", "UserPromptSubmit": "user-prompt-submit"}


def hook_problems(manifest: Mapping[str, Any], hooks_file: Mapping[str, Any], listed: list[dict[str, Any]], installed: Path) -> list[str]:
    """What is wrong between the plugin manifest, its hooks file and what Codex listed for it; empty when nothing is."""
    problems: list[str] = []
    declared = ((manifest.get("extensions") or {}).get("com.openai") or {}).get("hooks")
    if declared != "./hooks/hooks.json":
        problems.append(f"the manifest declares hooks {declared!r}, not './hooks/hooks.json'")
    elif not (installed / declared).is_file():
        problems.append(f"the declared hooks file {declared} is not in the installed plugin")
    file_events = {event for event, groups in (hooks_file.get("hooks") or {}).items() for group in groups for _ in group.get("hooks", [])}
    if len(file_events) != len(HOOK_EVENTS):
        problems.append(f"the hooks file names {len(file_events)} events, expected {len(HOOK_EVENTS)}")
    counts = Counter(h.get("eventName") for h in listed)
    if dict(counts) != HOOK_EVENTS:
        problems.append(f"Codex lists {dict(counts)}, expected {HOOK_EVENTS}")
    for hook in listed:
        if hook.get("source") != "plugin" or not str(hook.get("pluginId", "")).startswith("conexus@"):
            problems.append(f"{hook.get('key')}: not a conexus plugin hook")
        source = Path(str(hook.get("sourcePath", "")))
        if not source.resolve().is_relative_to(installed.resolve()):
            problems.append(f"{hook.get('key')}: loaded from {source}, outside the installed plugin")
    return problems


def hook_output_problems(event: str, stdout: str) -> list[str]:
    """Whether *stdout* is a response Codex accepts for *event*: nothing, or a JSON object that matches the event's output schema."""
    if not stdout.strip():
        return []
    slug = _EVENT_SLUG.get(event)
    if slug is None:
        return [f"{event} takes no output, got {stdout[:80]!r}"]
    try:
        body = json.loads(stdout)
    except json.JSONDecodeError:
        return [f"{event}: output is not JSON: {stdout[:80]!r}"]
    import jsonschema  # noqa: PLC0415 -- only a hooks check needs it

    schema = json.loads((OUTPUT_SCHEMAS / f"{slug}.command.output.schema.json").read_text(encoding="utf-8"))
    return [f"{event}: {e.message}" for e in jsonschema.Draft7Validator(schema).iter_errors(body)]


def _load_residue_denylist() -> dict[str, tuple[str, str]]:
    """The Claude-only constructs the package tests refuse, read from tests/test_codex_residue.py (one list, not two)."""
    path = ROOT / "tests" / "test_codex_residue.py"
    if not path.is_file():
        raise GateAbort(f"{path} is missing, so there is no residue denylist to scan with")
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("_codex_residue_denylist", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return dict(module.DENYLIST)


def residue_hits(text: str, denylist: Mapping[str, tuple[str, str]]) -> list[tuple[str, str]]:
    """(denylist name, matching line) for every line of *text* a Claude-only pattern matches."""
    hits = []
    for line in text.splitlines():
        for name, (pattern, _sample) in denylist.items():
            if re.search(pattern, line):
                hits.append((name, line.strip()[:160]))
    return hits


def skill_inventory(market: Path) -> tuple[dict[str, set[str]], set[str]]:
    """(visible skills by plugin, user-only ``plugin:skill`` names) of the rendered packages under *market*."""
    visible: dict[str, set[str]] = {}
    hidden: set[str] = set()
    for plugin in PLUGINS:
        visible[plugin] = set()
        for skill_md in sorted((market / "codex" / plugin / "skills").glob("*/SKILL.md")):
            front = yaml.safe_load(skill_md.read_text(encoding="utf-8").split("---\n", 2)[1])
            name = f"{plugin}:{front['name']}"
            policy = skill_md.parent / "agents" / "openai.yaml"
            user_only = policy.is_file() and (yaml.safe_load(policy.read_text(encoding="utf-8")) or {}).get(
                "policy", {}).get("allow_implicit_invocation") is False
            (hidden if user_only else visible[plugin]).add(name)
    return visible, hidden


def prompt_skills(prompt_input: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The skills block of the prompt Codex builds, and the skill names it lists."""
    for item in prompt_input:
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            text = part.get("text", "")
            if text.startswith("<skills_instructions>"):
                names = re.findall(r"^- ([^\s:][^:\s]*(?::[^\s:]+)?): ", text, re.M)
                return text, names
    raise GateAbort("the prompt input has no <skills_instructions> block")


@dataclass(frozen=True)
class AuthSnapshot:
    """What the gate records of the real credentials file before step 6: its bytes' digest, its mtime and its mode."""

    digest: str
    mtime_ns: int
    mode: int


def snapshot_auth(path: Path) -> AuthSnapshot:
    info = path.stat()
    return AuthSnapshot(hashlib.sha256(path.read_bytes()).hexdigest(), info.st_mtime_ns, info.st_mode & 0o777)


def _write_private(path: Path, data: bytes) -> None:
    """Create *path* (never over an existing file) with mode 600 and *data*, flushed to disk."""
    from nexus._winsec import open_private  # noqa: PLC0415 -- the repo's own helper, so the credential file is owner-only on every platform

    fd = open_private(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def _write_private_new(directory: Path, names: Callable[[int], str], data: bytes) -> Path:
    """Write *data* to the first of ``names(0)``, ``names(1)``... in *directory* that does not exist yet (a collision picks the next name)."""
    for n in range(1000):
        path = directory / names(n)
        try:
            _write_private(path, data)
        except FileExistsError:
            continue
        return path
    raise FileExistsError(f"no free name in {directory} after 1000 tries")


def _drop_link(link: Path) -> str:
    """Remove *link* if it is a symlink (a link only, never its target). The reason it could not be removed, else an empty string."""
    try:
        if link.is_symlink():
            link.unlink()
    except OSError as exc:
        return f"the link {link} could not be removed: {exc}"
    return ""


def settle_credentials(link: Path, real: Path, before: AuthSnapshot, *, linked: bool) -> tuple[bool, str]:
    """After step 6: whether the real credentials file came through untouched, and what was done when it did not.

    It never raises: it runs in a ``finally``, and an error here must not hide the turns' own result. It passes only when the
    real file's digest and mode are the recorded ones and, if the link was made, the link is still a link to the real file (the
    link is then removed, never its target; it is removed even when the real file is gone). The mtime is recorded in the report
    line and not compared. Codex may rotate a token while the home is linked. When it replaces the link with a regular file,
    that file is never deleted, since it may hold the only copy of the new token: if the real file still has the recorded
    digest the new file's bytes are moved over it (mode 600, atomically, in the real file's own directory) so the sign-in
    survives, otherwise they are written to a 600 file beside the real one. A write through the link changes the real file in
    place; that is reported and left as Codex wrote it. Each case fails the step."""
    notes: list[str] = []
    ok = True
    try:
        was_link = linked and link.is_symlink()
        if was_link and (target := os.readlink(link)) != str(real):
            ok = False
            notes.append(f"the link now points to {target}, not to {real}")
        if linked and (reason := _drop_link(link)):
            ok = False
            notes.append(reason)
        now = snapshot_auth(real) if real.is_file() else None
        if now is None:
            return False, "; ".join([f"the real credentials file {real} is gone", *notes])
        if linked and not was_link:
            if link.exists():
                ok = False
                data = link.read_bytes()
                if now.digest == before.digest:
                    scratch = _write_private_new(real.parent, lambda n: f".{real.name}.nx-gate-{os.getpid()}-{n}", data)
                    os.replace(scratch, real)
                    notes.append(f"Codex replaced the link with a regular file; its bytes were moved over {real} (mode 600) so the sign-in survives, "
                                 f"and the file is left in place at {link}")
                    now = snapshot_auth(real)
                else:
                    stamp = time.strftime("%Y%m%dT%H%M%S")
                    beside = _write_private_new(real.parent, lambda n: f"{real.name}.nx-gate-{stamp}" + (f"-{n}" if n else ""), data)
                    notes.append(f"Codex replaced the link with a regular file and the real file changed as well; the new bytes are in {beside} (mode 600) "
                                 f"and the file is left in place at {link}; nothing was moved over the real file")
            elif not any("could not be removed" in n for n in notes):
                ok = False
                notes.append(f"the link {link} is gone and nothing replaced it")
        moved = any("moved over" in n for n in notes)
        if now.digest != before.digest and not moved:
            ok = False
            notes.append(f"the real file's digest changed ({before.digest[:12]} to {now.digest[:12]}): Codex wrote through the link, so it holds "
                         "Codex's refreshed bytes and was not reverted")
        if now.mode != before.mode and not moved:
            ok = False
            notes.append(f"the real file's mode changed from {oct(before.mode)} to {oct(now.mode)}")
    except OSError as exc:
        ok = False
        notes.append(f"settling the credentials failed: {exc}")
    detail = (f"digest {before.digest[:12]}, mode {oct(before.mode)}, mtime {before.mtime_ns} (recorded, not compared)"
              + ("; " + "; ".join(notes) if notes else ""))
    return ok, detail


class Gate:
    def __init__(self, workdir: Path, codex: Path, report: Report, *, root: Path = ROOT, live_mail: bool = False,
                 auth: Path | None = None) -> None:
        self.live_mail = live_mail
        self.auth = auth
        self.work = workdir.resolve()
        self.codex = codex
        self.root = root
        self.report = report
        self.home = self.work / "codex-home"
        self.fake_home = self.work / "home"
        self.config_dir = self.work / "nexus-config"
        self.tool_dir = self.work / "uv-tools"
        self.bin_dir = self.work / "uv-bin"
        self.market = self.work / "marketplace"
        self.project = self.work / "project"
        self.real_path = os.environ.get("PATH", "")
        self._uv_dirs: dict[str, str] = {}
        self.installed: dict[str, Path] = {}
        for path in (self.home, self.fake_home, self.config_dir, self.tool_dir, self.bin_dir, self.market, self.project):
            path.mkdir(parents=True, exist_ok=True)
        self._telemetry_off = opt_out_of_telemetry(self.config_dir, home=self.fake_home)  # a throwaway home is a fresh install to the beacon

    # -- environments --------------------------------------------------------------------------------------------

    def mail_server_env(self, refs: Path, calls: Path) -> dict[str, str]:
        """The ``[mcp_servers.nexus.env]`` of the live mail test, written into its Codex config."""
        return {"NX_GATE_MAIL_REFS": str(refs), "NX_GATE_MAIL_CALLS": str(calls), "NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": "1",
                "NX_SERVICE_TOKEN": "install-gate-token", "NEXUS_CONFIG_DIR": str(self.config_dir), "HOME": str(self.fake_home),
                **self._telemetry_off}

    def _uv_dir(self, what: str) -> str:
        if what not in self._uv_dirs:
            done = subprocess.run(["uv", what, "dir"] if what == "cache" else ["uv", "python", "dir"],
                                  capture_output=True, text=True, check=False)
            self._uv_dirs[what] = done.stdout.strip() if done.returncode == 0 else ""
        return self._uv_dirs[what]

    def env(self) -> dict[str, str]:
        """A minimal environment: PATH with the throwaway tool bin first, fake HOME, no user credentials or config."""
        env = {"PATH": f"{self.bin_dir}{os.pathsep}{self.real_path}", "HOME": str(self.fake_home),
               "TMPDIR": str(self.work), "LANG": os.environ.get("LANG", "en_US.UTF-8"), "TERM": "dumb",
               "NEXUS_CONFIG_DIR": str(self.config_dir), "CODEX_HOME": str(self.home), "UV_OFFLINE": "1",
               "UV_NO_CONFIG": "1", **self._telemetry_off}
        if cache := self._uv_dir("cache"):
            env["UV_CACHE_DIR"] = cache
        if python := self._uv_dir("python"):
            env["UV_PYTHON_INSTALL_DIR"] = python
        return env

    def _run(self, command: list[str], *, env: Mapping[str, str], cwd: Path | None = None, timeout: float = 300,
             check: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(command, env=dict(env), cwd=cwd or self.work, capture_output=True, text=True,
                              encoding="utf-8", timeout=timeout, check=False)
        if check and done.returncode != 0:
            raise GateAbort(f"{' '.join(str(c) for c in command[:4])}... exited {done.returncode}: "
                            f"{(done.stderr or done.stdout)[-1500:]}")
        return done

    def run_codex(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        # The one place Codex starts; it never runs without a CODEX_HOME that sits inside the work directory.
        env = self.env()
        assert Path(env["CODEX_HOME"]).resolve().is_relative_to(self.work), "CODEX_HOME must sit under the work directory"
        return self._run([str(self.codex), *args], env=env, cwd=cwd or self.project, check=check)

    def codex_json(self, *args: str) -> Any:
        done = self.run_codex(*args)
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise GateAbort(f"codex {' '.join(args)} did not print JSON: {done.stdout[:300]!r}") from exc

    # -- step 1: the wheel ---------------------------------------------------------------------------------------

    def step_wheel(self) -> None:
        r = self.report
        env = {**os.environ, "UV_TOOL_DIR": str(self.tool_dir), "UV_TOOL_BIN_DIR": str(self.bin_dir)}
        wheels = self.work / "wheel"
        self._run(["uv", "build", "--wheel", "--no-config", "--out-dir", str(wheels), str(self.root)], env=env)
        built = sorted(wheels.glob("conexus-*.whl"))
        if not r.add("wheel", "uv build produced one conexus wheel", len(built) == 1, ", ".join(w.name for w in built)):
            raise GateAbort("no wheel")
        self._run(["uv", "tool", "install", "--force", "--no-config", str(built[0])], env=env, timeout=600)
        for exe in ("nx", "nx-mcp-codex", "nx-mcp-catalog"):
            r.add("wheel", f"{exe} is in the throwaway tool bin", (self.bin_dir / exe).is_file(), str(self.bin_dir / exe))
        python = self.tool_dir / "conexus" / "bin" / "python"
        done = self._run([str(python), "-c", "import nexus, pathlib; print(pathlib.Path(nexus.__file__).parent)"], env=env)
        installed = Path(done.stdout.strip())
        r.add("wheel", "nexus imports from the throwaway tool env", installed.resolve().is_relative_to(self.tool_dir.resolve()),
              str(installed))
        files = sorted((self.root / "src" / "nexus").glob("codex*.py")) + [self.root / "src/nexus/commands/codex_cmd.py",
                                                                           self.root / "src/nexus/mcp/codex_profile.py"]
        differ = [f.name for f in files if not (installed / f.relative_to(self.root / "src/nexus")).is_file()
                  or hashlib.sha256((installed / f.relative_to(self.root / "src/nexus")).read_bytes()).digest()
                  != hashlib.sha256(f.read_bytes()).digest()]
        r.add("wheel", "the installed Codex modules are this tree's files", not differ,
              f"{len(files)} files compared" + (f"; differ or missing: {differ}" if differ else ""))
        r.count("tree files compared", len(files))

    # -- step 2: render and install ------------------------------------------------------------------------------

    def step_install(self) -> None:
        r = self.report
        self._run([sys.executable, str(self.root / "scripts/build_codex_plugins.py"), "--local", "--output", str(self.market)],
                  env=os.environ, cwd=self.root)
        manifest = json.loads((self.market / ".agents/plugins/marketplace.json").read_text(encoding="utf-8"))
        r.add("install", f"the preview marketplace is {MARKETPLACE} and lists the three plugins",
              manifest["name"] == MARKETPLACE and sorted(p["name"] for p in manifest["plugins"]) == sorted(PLUGINS),
              f"{manifest['name']}: {[p['name'] for p in manifest['plugins']]}")
        added = self.codex_json("plugin", "marketplace", "add", str(self.market), "--json")
        r.add("install", "codex plugin marketplace add accepts the marketplace", added.get("marketplaceName") == MARKETPLACE,
              json.dumps(added))
        for plugin in PLUGINS:
            done = self.codex_json("plugin", "add", f"{plugin}@{MARKETPLACE}", "--json")
            path = Path(done.get("installedPath", ""))
            self.installed[plugin] = path
            r.add("install", f"codex plugin add {plugin}", done.get("pluginId") == f"{plugin}@{MARKETPLACE}"
                  and (path / "plugin.json").is_file() and path.resolve().is_relative_to(self.home.resolve()),
                  f"{done.get('pluginId')} {done.get('version')} at {path}")
            r.count("plugins installed", 1)
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        r.add("install", "config.toml enables all three plugins",
              all(f'[plugins."{p}@{MARKETPLACE}"]' in text for p in PLUGINS) and text.count("enabled = true") == 3)

    # -- step 2b: the hooks ----------------------------------------------------------------------------------------

    def step_hooks(self) -> None:
        r = self.report
        sys.path.insert(0, str(self.root / "src"))
        from nexus import codex_doctor  # noqa: PLC0415 -- the tree under test, for its trust computation

        installed = self.installed["conexus"]
        manifest = json.loads((installed / "plugin.json").read_text(encoding="utf-8"))
        hooks_file = json.loads((installed / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        answer = hooks_listing(self.codex, self.project, 30.0, self.env())
        if not r.add("hooks", "codex app-server answers hooks/list", answer is not None):
            raise GateAbort("no hooks/list answer")
        group = answer["data"][0]
        listed = [h for h in group["hooks"] if str(h.get("pluginId", "")).startswith("conexus@")]
        problems = hook_problems(manifest, hooks_file, listed, installed)
        r.add("hooks", "Codex loads exactly the hooks the manifest declares, from the installed plugin", not problems,
              f"{len(listed)} hooks listed" + (f"; {problems}" if problems else ""))
        r.add("hooks", "Codex reports no hook error or warning", not group.get("errors") and not group.get("warnings"),
              f"errors {group.get('errors')}, warnings {group.get('warnings')}")
        r.add("hooks", "a fresh home leaves every hook untrusted (Codex skips them until the user trusts)",
              {h["trustStatus"] for h in listed} == {"untrusted"}, f"{Counter(h['trustStatus'] for h in listed)}")
        r.count("hooks listed", len(listed))
        mail = [h for h in listed if h.get("eventName") == "userPromptSubmit"]
        r.add("hooks", "the prompt hook is an mcp_tool hook that calls the nexus server's mailbox_peek within 3 s",
              len(mail) == 1 and (mail[0].get("handlerType"), mail[0].get("server"), mail[0].get("tool"), mail[0].get("timeoutSec"))
              == ("mcpTool", "nexus", "mailbox_peek", 3), json.dumps([{k: h.get(k) for k in ("handlerType", "server", "tool", "timeoutSec")} for h in mail]))
        self._doctor_vs_codex(codex_doctor, installed, listed, "untrusted")
        self._trust(listed)
        trusted = hooks_listing(self.codex, self.project, 30.0, self.env())
        after = [h for h in (trusted or {"data": [{"hooks": []}]})["data"][0]["hooks"] if str(h.get("pluginId", "")).startswith("conexus@")]
        r.add("hooks", "trusting each listed hash makes every hook trusted", len(after) == len(listed) and
              {h["trustStatus"] for h in after} == {"trusted"}, f"{Counter(h['trustStatus'] for h in after)}")
        self._doctor_vs_codex(codex_doctor, installed, after, "trusted")
        rows = codex_doctor.check(codex=self.codex, home=self.home, run=lambda argv, t: self._run(argv, env=self.env(), check=False,
                                                                                               timeout=t).stdout)
        r.add("hooks", "the doctor row reads the same trust and the version floor", any("conexus hooks trusted" in x.text for x in rows)
              and rows[0].level == "ok", "; ".join(x.text for x in rows)[:200])
        guidance = installed / "hooks" / "guidance.md"
        original = guidance.read_text(encoding="utf-8")
        guidance.write_text(original + "\nchanged\n", encoding="utf-8")
        try:
            changed = hooks_listing(self.codex, self.project, 30.0, self.env())
            moved = [h for h in (changed or {"data": [{"hooks": []}]})["data"][0]["hooks"] if str(h.get("pluginId", "")).startswith("conexus@")]
            r.add("hooks", "a changed plugin file makes Codex call every trusted hook modified",
                  len(moved) == len(listed) and {h["trustStatus"] for h in moved} == {"modified"}, f"{Counter(h['trustStatus'] for h in moved)}")
            self._doctor_vs_codex(codex_doctor, installed, moved, "modified")
        finally:
            guidance.write_text(original, encoding="utf-8")
        self._run_hook_scripts(hooks_file, installed)

    def _doctor_vs_codex(self, codex_doctor: Any, installed: Path, listed: list[dict[str, Any]], expected: str) -> bool:
        """The doctor's own computation (reads ``config.toml`` and the installed plugin, starts no Codex) against the ``trustStatus`` of
        the real Codex listing, hook by hook: the one proof its re-implementation of Codex's two hashes is the same as Codex's."""
        r = self.report
        found = codex_doctor.hook_trust(self.home, time.monotonic() + 30.0)
        mine = sorted((t.event, t.status) for t in (found[1] if found else []))
        theirs = sorted((str(h["eventName"]), {"managed": "trusted"}.get(str(h["trustStatus"]), str(h["trustStatus"]))) for h in listed)
        # Codex names events in camel case in the listing, the doctor in the hooks file's own spelling.
        norm = lambda pairs: sorted((e[:1].lower() + e[1:], s) for e, s in pairs)  # noqa: E731
        same = norm(mine) == norm(theirs) and {s for _, s in mine} == {expected}
        r.add("hooks", f"the doctor's trust computation agrees with Codex's hooks/list ({expected})", same,
              f"doctor {Counter(s for _, s in mine)}; codex {Counter(s for _, s in theirs)}")
        r.count("doctor trust answers compared to codex", len(mine))
        return same

    def _trust(self, listed: list[dict[str, Any]], home: Path | None = None) -> None:
        """What the user does when they trust the hooks: one ``hooks.state`` table per hook with its hashes (plugin hooks carry
        a declaration hash and a content hash, joined by a slash in ``currentHash``)."""
        text = ""
        for hook in listed:
            declaration, _, content = hook["currentHash"].partition("/")
            text += f'\n[hooks.state.{json.dumps(hook["key"])}]\ntrusted_hash = {json.dumps(declaration)}\n'
            if content:
                text += f"trusted_content_hash = {json.dumps(content)}\n"
        config = (home or self.home) / "config.toml"
        config.write_text((config.read_text(encoding="utf-8") if config.exists() else "") + text, encoding="utf-8")

    def _run_hook_scripts(self, hooks_file: Mapping[str, Any], installed: Path) -> None:
        """Run each command hook of the file as Codex would (the first word from PATH, ``PLUGIN_ROOT`` set) on a sample input."""
        r = self.report
        env = {**self.env(), "PLUGIN_ROOT": str(installed), "CLAUDE_PLUGIN_ROOT": str(installed)}
        ran = 0
        for event, groups in hooks_file["hooks"].items():
            for group in groups:
                for handler in group["hooks"]:
                    if handler["type"] != "command":
                        continue
                    words = shlex.split(handler["command"])
                    exe = shutil.which(words[0], path=env["PATH"])
                    if not r.add("hooks", f"{event}: {words[0]} is on the hook's PATH", exe is not None and
                                 Path(exe).parent.resolve() == self.bin_dir.resolve(), str(exe)):
                        continue
                    payload = {"session_id": SAMPLE_THREAD, "transcript_path": None, "cwd": str(self.project), **HOOK_SAMPLES[event]}
                    hook_env = env
                    if event == "Stop":
                        rollout = self.work / "sample-rollout.jsonl"
                        rollout.write_text(json.dumps(SAMPLE_ROLLOUT_LINE) + "\n", encoding="utf-8")
                        payload.update(transcript_path=str(rollout), turn_id=SAMPLE_TURN)
                        hook_env = {**env, "NX_CODEX_REQUIRE_REVIEWS": "1"}
                    done = subprocess.run([exe, *words[1:]], input=json.dumps(payload), env=hook_env, cwd=self.project, capture_output=True,
                                          text=True, encoding="utf-8", timeout=float(handler["timeout"]) + 20, check=False)
                    problems = hook_output_problems(event, done.stdout)
                    if event == "Stop" and not problems:
                        problems += [] if (json.loads(done.stdout or "{}").get("decision") == "block") else [
                            "the Stop hook did not continue an edit turn that dispatched no review, so its output was never checked"]
                    if event == "PreToolUse" and not problems:
                        denied = (json.loads(done.stdout or "{}").get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"
                        problems += [] if denied else ["the Git guard did not deny a child's force push, so its output was never checked"]
                    if event == "SessionStart":
                        context = (json.loads(done.stdout).get("hookSpecificOutput") or {}).get("additionalContext", "") if not problems else ""
                        problems += [] if "Running this workflow in Codex" in context and "location of this" not in context else [
                            "the session context lacks the Codex guidance or still carries the SKILL.md sentence"]
                    r.add("hooks", f"{event}: `{handler['command']}` exits 0 and prints what Codex accepts",
                          done.returncode == 0 and not problems, f"exit {done.returncode}; {problems or 'output ok'}; {done.stderr.strip()[-200:]}")
                    ran += 1
        r.count("hook scripts run", ran)
        r.add("hooks", "every command hook of the file was run", ran == 5, f"{ran} of 5")

    # -- step 3: what the model sees -----------------------------------------------------------------------------

    def step_prompt(self) -> None:
        r = self.report
        visible, hidden = skill_inventory(self.market)
        done = self.run_codex("debug", "prompt-input", "hello")
        try:
            prompt = json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise GateAbort(f"codex debug prompt-input did not print JSON: {done.stdout[:300]!r}") from exc
        block, listed = prompt_skills(prompt)
        ours = {n for n in listed if n.split(":")[0] in PLUGINS}
        expected = {n for names in visible.values() for n in names}
        r.add("prompt", "the prompt lists exactly the model-invocable skills, namespaced", ours == expected,
              f"{len(ours)} listed, {len(expected)} expected" +
              (f"; missing {sorted(expected - ours)}; extra {sorted(ours - expected)}" if ours != expected else ""))
        shown = sorted(hidden & set(listed))
        r.add("prompt", "the user-only skills are absent", not shown and len(hidden) >= 10,
              f"{len(hidden)} user-only skills checked, {len(shown)} shown {shown}")
        r.count("skills listed", len(ours))
        r.count("user-only skills checked", len(hidden))
        hits = residue_hits(block, _load_residue_denylist())
        r.add("prompt", "no Claude-only construct in the skills block", not hits, f"{len(block.splitlines())} lines scanned" +
              (f"; hits {hits[:5]}" if hits else ""))
        r.count("prompt lines scanned", len(block.splitlines()))

    # -- steps 4 and 5: the servers ------------------------------------------------------------------------------

    def mcp_entries(self) -> dict[str, dict[str, Any]]:
        return {e["name"]: e for e in self.codex_json("mcp", "list", "--json")}

    def start(self, entry: Mapping[str, Any], *, configured: bool = True) -> tuple[dict[str, Any], list[dict[str, Any]], float, str]:
        """Start the stdio server *entry* as Codex would (command, args, entry env over the minimal env, cwd).

        *configured* gives the server a service address that nothing listens on, so it sees a configured machine and
        adds no first-run notice to its instructions; ``tools/list`` never contacts the service. Without it the
        server sees the machine of a user who has not run setup.
        """
        transport = entry["transport"]
        env = {**self.env(), **(transport.get("env") or {})}
        env.pop("CODEX_HOME", None)  # Codex does not hand its own home to a server
        if configured:
            env.update({"NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": "1", "NX_SERVICE_TOKEN": "install-gate-token"})
        command = shutil.which(transport["command"], path=env["PATH"])
        if not command:
            raise GateAbort(f"{transport['command']} is not on the gate's PATH")
        began = time.monotonic()
        server = StdioServer([command, *transport.get("args", [])], env, transport.get("cwd"))
        try:
            init, tools = server.list_tools()
            return init, tools, time.monotonic() - began, server.stderr_tail
        finally:
            server.close()

    def measure(self, entries: Mapping[str, Mapping[str, Any]], step: str, *, plugin_only: bool,
                configured: bool = True) -> dict[str, list[ToolSize]]:
        r = self.report
        denylist = _load_residue_denylist()
        sizes: dict[str, list[ToolSize]] = {}
        for name, entry in entries.items():
            transport = entry["transport"]
            if transport["type"] != "stdio":
                r.skipped.append(f"{name}: {transport['type']} server, not started (needs the network)")
                continue
            from_plugin = "PLUGIN_ROOT" in (transport.get("env") or {})
            if plugin_only and not from_plugin:
                continue
            try:
                init, tools, seconds, _ = self.start(entry, configured=configured)
            except GateAbort as exc:
                if name in CORE_SERVERS:
                    r.add(step, f"{name} starts and lists its tools", False, str(exc))
                else:
                    r.skipped.append(f"{name}: did not start offline ({str(exc)[:120]})")
                continue
            instructions = init.get("instructions") or ""
            sizes[name] = [tool_size(name, instructions, t) for t in tools]
            r.add(step, f"{name} starts and lists its tools", bool(tools),
                  f"{len(tools)} tools in {seconds:.1f} s, server {init.get('serverInfo', {}).get('name')}")
            r.count("servers started", 1)
            r.count("tools measured", len(tools))
            text = "\n".join([instructions, *[f"{t['name']}: {t.get('description') or ''}" for t in tools]])
            hits = residue_hits(text, denylist)
            r.add(step, f"{name}: no Claude-only construct in its instructions or tool descriptions", not hits,
                  f"{len(text.splitlines())} lines scanned" + (f"; hits {hits[:4]}" if hits else ""))
        return sizes

    def step_servers(self) -> None:
        r = self.report
        entries = self.mcp_entries()
        missing = [s for s in CORE_SERVERS if s not in entries]
        r.add("servers", "codex mcp list shows nexus, nexus-catalog and sequential-thinking from the plugin", not missing,
              f"{sorted(entries)}" + (f"; missing {missing}" if missing else ""))
        r.add("servers", "the plugin's nexus server is nx-mcp-codex", entries.get("nexus", {}).get("transport", {}).get("command")
              == "nx-mcp-codex")
        sizes = self.measure(entries, "servers", plugin_only=True)
        conexus = {name: tools for name, tools in sizes.items() if name in CORE_SERVERS}
        ok, detail = budget_verdict(conexus)
        r.add("servers", "the conexus plugin's tool specs fit 64,000 B in all and 8,000 B each", ok and set(conexus) == set(CORE_SERVERS), detail)
        r.sizes["plugin"] = {s: [t.spec_bytes for t in tools] for s, tools in sizes.items()}
        # The budget is shared by every enabled agent plugin. docs/mcp-hosts.md says serena does not fit beside the
        # conexus servers and that nx codex install-servers is the way out; this reports the sum so the page can be held to it.
        together, detail = budget_verdict(sizes)
        r.add("servers", "all agent-plugin servers together (informational: docs/mcp-hosts.md says sn needs install-servers)",
              True, ("fits: " if together else "does not fit: ") + detail)
        # The first state of every new user: no service yet. Codex repeats a server's instructions in the namespace
        # description of each of its tools and counts the copy, so a notice in the instructions is paid for per tool.
        fresh = self.measure({"nexus": entries["nexus"]}, "first-run", plugin_only=True, configured=False)
        if fresh:
            ok, detail = budget_verdict({**conexus, **fresh})
            r.add("first-run", "with no service configured the conexus plugin's tool specs still fit", ok, detail)
            r.sizes["first-run"] = {s: [t.spec_bytes for t in tools] for s, tools in fresh.items()}
        unmeasured = [n for n, e in entries.items() if "PLUGIN_ROOT" in (e["transport"].get("env") or {}) and n not in sizes]
        if unmeasured:
            r.skipped.append(f"the totals above leave out {unmeasured}, which also count against the shared limit")

    def step_user_level(self) -> None:
        r = self.report
        nx = str(self.bin_dir / "nx")
        before = self.mcp_entries()
        done = self._run([nx, "codex", "install-servers", "--home", str(self.home)], env=self.env(), cwd=self.project, check=False)
        if not r.add("user", "nx codex install-servers writes the block", done.returncode == 0,
                     (done.stdout or done.stderr).strip().splitlines()[0] if (done.stdout or done.stderr) else ""):
            raise GateAbort(done.stderr[-1000:])
        entries = self.mcp_entries()
        nexus = entries.get("nexus", {})
        transport = nexus.get("transport", {})
        r.add("user", "nexus is now the user-level entry (absolute nx-mcp-codex, NX_MCP_HOST=codex)",
              transport.get("command") == str(self.bin_dir / "nx-mcp-codex")
              and (transport.get("env") or {}).get("NX_MCP_HOST") == "codex" and "PLUGIN_ROOT" not in (transport.get("env") or {}),
              json.dumps({"command": transport.get("command"), "env": transport.get("env")}))
        r.add("user", "nexus has tool_timeout_sec 600", nexus.get("tool_timeout_sec") == 600, f"{nexus.get('tool_timeout_sec')}")
        for name in USER_SERVERS[1:]:
            t = entries.get(name, {}).get("transport", {})
            r.add("user", f"{name} is now a user-level entry", "PLUGIN_ROOT" not in (t.get("env") or {}) and t.get("command")
                  not in {before[name]["transport"]["command"]} | {None}, f"{t.get('command')} {t.get('args', [])[-1:]}")
        sequential = entries.get("sequential-thinking", {}).get("transport", {})
        r.add("user", "sequential-thinking stays the plugin's entry (a block entry would dangle after a plugin upgrade)",
              "PLUGIN_ROOT" in (sequential.get("env") or {}), f"{sequential.get('command')}")
        replaced = sorted(n for n, e in entries.items() if n in before and "PLUGIN_ROOT" not in (e["transport"].get("env") or {})
                          and "PLUGIN_ROOT" in (before[n]["transport"].get("env") or {}))
        r.add("user", "the user-level entries replace the plugin's (same names, no duplicates)",
              sorted(entries) == sorted(before) and set(USER_SERVERS) <= set(replaced) and "sequential-thinking" not in replaced,
              f"replaced {replaced}")
        sizes = self.measure({n: e for n, e in entries.items() if n in replaced}, "user", plugin_only=False)
        r.add("user", "the user-level servers start", set(USER_SERVERS) <= set(sizes), f"{sorted(sizes)}")
        r.sizes["user"] = {s: [t.spec_bytes for t in tools] for s, tools in sizes.items()}
        roles = sorted(path.stem for path in (self.home / "agents").glob("*.toml"))
        r.add("user", "install-servers copied the plugin's agent profiles into CODEX_HOME/agents (a plugin cannot ship agents)",
              AGENT_ROLES <= set(roles) and len(roles) >= 10, f"{len(roles)} profiles")
        again = self._run([nx, "codex", "install-servers", "--home", str(self.home)], env=self.env(), cwd=self.project, check=False)
        r.add("user", "a second install-servers changes nothing", again.returncode == 0 and "Already up to date" in again.stdout,
              again.stdout.strip()[:120])
        removed = self._run([nx, "codex", "install-servers", "--home", str(self.home), "--remove"], env=self.env(),
                            cwd=self.project, check=False)
        r.add("user", "--remove takes the managed agent profiles out", not list((self.home / "agents").glob("*.toml")),
              f"{len(list((self.home / 'agents').glob('*.toml')))} left")
        back = self.mcp_entries()
        r.add("user", "--remove brings the plugin's entries back", removed.returncode == 0
              and all("PLUGIN_ROOT" in (back.get(n, {}).get("transport", {}).get("env") or {}) for n in CORE_SERVERS),
              removed.stdout.strip()[:120])

    # -- step 6: the mail hook, with a model ---------------------------------------------------------------------

    def _model_turn(self, env: Mapping[str, str], prompt: str) -> tuple[subprocess.CompletedProcess[str], str, str]:
        """One ``codex exec`` turn with the model: the process, its thread id and its final answer. Stdin is closed, because
        Codex otherwise waits to read more of the prompt from it."""
        done = subprocess.run([str(self.codex), "exec", "--json", "--skip-git-repo-check", "-C", str(self.project), "-s", "read-only", prompt],
                              env=dict(env), cwd=self.project, capture_output=True, text=True, encoding="utf-8",
                              stdin=subprocess.DEVNULL, timeout=300, check=False)
        thread, answer = "", ""
        for line in done.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "thread.started":
                thread = str(event.get("thread_id", ""))
            elif event.get("type") == "item.completed" and (event.get("item") or {}).get("type") == "agent_message":
                answer = str((event["item"]).get("text", "")).strip()
        return done, thread, answer

    @staticmethod
    def _hook_messages(home: Path, thread: str) -> tuple[list[str], str]:
        """The messages Codex added to the thread from a hook (``hooks.additional_context``), and the model the thread ran."""
        rollouts = sorted((home / "sessions").rglob(f"rollout-*{thread}.jsonl")) if thread else []
        texts: list[str] = []
        model = ""
        for rollout in rollouts:
            for line in rollout.read_text(encoding="utf-8", errors="replace").splitlines():
                record = json.loads(line)
                payload = record.get("payload") or {}
                meta = payload.get("internal_chat_message_metadata_passthrough") or {}
                if "hooks.additional_context" in (meta.get("content_item_kinds") or []):
                    texts += [str(part.get("text", "")) for part in payload.get("content", [])]
                if record.get("type") == "turn_context":
                    model = str(payload.get("model", model))
        return texts, model

    def step_mail_hook(self) -> None:
        """Step 6: Codex's own ``mcp_tool`` hook, installed from the plugin and trusted alone, calls ``mailbox_peek`` on the real
        ``nx-mcp-codex`` (the engine side of ``mail_peek`` replaced by a file) before each prompt, and a model turn shows what that adds."""
        r = self.report
        if not self.live_mail:
            r.skipped.append(f"mail hook: two model turns not asked for (--live-mail or {LIVE_MAIL_ENV}=1)")
            return
        if failed := [c for c in r.checks if not c.ok]:
            r.skipped.append(f"mail hook: not run, {len(failed)} earlier check(s) failed, so no credentials were linked")
            return
        auth = self.auth or Path(pwd.getpwuid(os.getuid()).pw_dir) / ".codex" / "auth.json"
        if not r.add("mail", "the signed-in credentials exist, to be linked and never copied", auth.is_file(), str(auth)):
            return
        before = snapshot_auth(auth)
        model = os.environ.get(LIVE_MODEL_ENV) or LIVE_MODEL
        home = self.work / "live-home"
        home.mkdir()
        link = home / "auth.json"
        config = home / "config.toml"
        # Pinned before Codex runs in this home: where the key was read from is the binary's own config field and sample, not a live
        # keyring run. With "file", a sign-in is read from CODEX_HOME/auth.json (the link) and not from the OS keyring.
        config.write_text(f'cli_auth_credentials_store = "file"\nmodel = {json.dumps(model)}\nmodel_reasoning_effort = "low"\n', encoding="utf-8")
        env = {**self.env(), "CODEX_HOME": str(home)}
        refs, calls = self.work / "mail-refs.json", self.work / "mail-calls.log"
        linked = False
        try:
            self._run([str(self.codex), "plugin", "marketplace", "add", str(self.market), "--json"], env=env, cwd=self.project)
            self._run([str(self.codex), "plugin", "add", f"conexus@{MARKETPLACE}", "--json"], env=env, cwd=self.project)
            listing = hooks_listing(self.codex, self.project, 30.0, env)
            hooks = [h for h in ((listing or {"data": [{"hooks": []}]})["data"][0]["hooks"]) if str(h.get("pluginId", "")).startswith("conexus@")]
            mail = [h for h in hooks if h.get("eventName") == "userPromptSubmit"]
            if not r.add("mail", "the live home lists the conexus hooks, one of them the prompt hook", len(hooks) == len(HOOK_EVENTS) and len(mail) == 1,
                         f"{len(hooks)} hooks"):
                raise GateAbort("no mail hook in the live home")
            self._trust(mail, home)
            python = self.tool_dir / "conexus" / "bin" / "python"
            server_env = self.mail_server_env(refs, calls)
            config.write_text(
                config.read_text(encoding="utf-8")
                + f'\n[analytics]\nenabled = false\n[feedback]\nenabled = false\n[projects.{json.dumps(str(self.project))}]\ntrust_level = "trusted"\n'
                + f'[mcp_servers.nexus]\ncommand = {json.dumps(str(python))}\nargs = [{json.dumps(str(LAUNCHER))}]\n[mcp_servers.nexus.env]\n'
                + "".join(f"{k} = {json.dumps(v)}\n" for k, v in server_env.items()), encoding="utf-8")
            if not r.add("mail", 'the throwaway config pins cli_auth_credentials_store = "file", so the sign-in is the linked auth.json',
                         'cli_auth_credentials_store = "file"' in config.read_text(encoding="utf-8")):
                raise GateAbort("the throwaway config lost its credentials-store pin, so no credentials are linked and no turn runs")
            after = hooks_listing(self.codex, self.project, 30.0, env)
            status = {h["eventName"]: h["trustStatus"] for h in ((after or {"data": [{"hooks": []}]})["data"][0]["hooks"])
                      if str(h.get("pluginId", "")).startswith("conexus@")}
            r.add("mail", "only the prompt hook is trusted (the other four are skipped, so they add nothing to the turn)",
                  status.get("userPromptSubmit") == "trusted" and sorted(set(status.values())) == ["trusted", "untrusted"]
                  and sum(v == "trusted" for v in status.values()) == 1, f"{status}")
            nexus = self.codex_json_env(env, "mcp", "list", "--json")
            entry = next((e for e in nexus if e["name"] == "nexus"), {})
            r.add("mail", "the user-level nexus entry (the real nx-mcp-codex behind the launcher) replaces the plugin's",
                  (entry.get("transport") or {}).get("command") == str(python) and "PLUGIN_ROOT" not in ((entry.get("transport") or {}).get("env") or {}),
                  json.dumps((entry.get("transport") or {}).get("args")))
            ask = ("Answer in one line. This turn you may have been given a notice that says Nexus mailbox reference followed by a 64-character "
                   "hex id. If you were, reply with exactly that hex id and nothing else. If you were given no such notice, reply exactly NONE. "
                   "Do not use any tool.")
            link.symlink_to(auth)  # a link only, and only now that the model turns are next: the credentials are never copied
            linked = True
            for label, body in (("no mail", NO_MAIL), ("one reference", SYNTHETIC_MAIL)):
                refs.write_text(json.dumps(body), encoding="utf-8")
                calls.write_text("", encoding="utf-8")
                done, thread, answer = self._model_turn(env, ask)
                added, ran = self._hook_messages(home, thread)
                made = len([line for line in calls.read_text(encoding="utf-8").splitlines() if line.strip()])
                r.count("model turns", 1)
                r.count("mailbox_peek calls made by Codex's hook", made)
                r.add("mail", f"{label}: the turn completes on the model asked for", done.returncode == 0 and bool(thread) and ran == model,
                      f"exit {done.returncode}; thread {thread or 'none'}; model {ran or 'unknown'}" + (f"; {done.stderr.strip()[-300:]}" if done.returncode else ""))
                r.add("mail", f"{label}: Codex's hook called mailbox_peek on the server before the prompt (not a vacuous pass)", made >= 1, f"{made} call(s)")
                if body is NO_MAIL:
                    r.add("mail", "no mail: the turn gets no added message, and the model says it was given no notice",
                          added == [] and answer == "NONE", f"{len(added)} hook message(s); answer {answer!r}")
                else:
                    line = f"Nexus mailbox reference {SYNTHETIC_REF}"
                    r.add("mail", "one reference: Codex adds one hook message carrying the reference line, and the model reports its id",
                          len(added) == 1 and line in added[0] and answer == SYNTHETIC_REF, f"{len(added)} hook message(s); answer {answer!r}")
        finally:
            settled, detail = settle_credentials(link, auth, before, linked=linked)
            r.add("mail", "the real credentials file is unchanged and the link was still a link to it (a replaced or rewritten sign-in fails the step)",
                  settled, detail)
            r.add("mail", "no credentials symlink is left in the throwaway home", not link.is_symlink())

    def codex_json_env(self, env: Mapping[str, str], *args: str) -> Any:
        done = self._run([str(self.codex), *args], env=env, cwd=self.project)
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise GateAbort(f"codex {' '.join(args)} did not print JSON: {done.stdout[:300]!r}") from exc

    # -- the run -------------------------------------------------------------------------------------------------

    def run(self) -> Report:
        r = self.report
        try:
            r.codex_version = self.run_codex("--version").stdout.strip()
            r.add("setup", "the Codex CLI answers --version", bool(r.codex_version), r.codex_version)
            r.add("setup", "uv is on PATH", shutil.which("uv") is not None)
            for step in (self.step_wheel, self.step_install, self.step_hooks, self.step_prompt, self.step_servers, self.step_user_level,
                         self.step_mail_hook):
                step()
        except GateAbort as exc:
            r.add("abort", "the gate could not go on", False, str(exc))
        except subprocess.TimeoutExpired as exc:
            r.add("abort", "a command timed out", False, str(exc)[:300])
        return r


def run_gate(workdir: Path, codex: Path, *, root: Path = ROOT, live_mail: bool = False) -> Report:
    """Run every step in *workdir* (created empty by the caller) with *codex*; the report says what passed."""
    return Gate(workdir, codex, Report(), root=root, live_mail=live_mail).run()


def main(argv: list[str] | None = None, *, stdout: Callable[[str], Any] = print) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work-dir", type=Path, default=None,
                        help="work directory (default: .codex-gate/run-<pid> under the repository, which is gitignored)")
    parser.add_argument("--keep", action="store_true", help="keep the work directory after a pass")
    parser.add_argument("--require", action="store_true", help=f"fail, not skip, when no Codex CLI is found ({REQUIRED_ENV}=1 does too)")
    parser.add_argument("--live-mail", action="store_true",
                        help=f"also run step 6, two model turns with the signed-in credentials linked in ({LIVE_MAIL_ENV}=1 does too)")
    parser.add_argument("--json", type=Path, default=None, help="also write the report here as JSON")
    args = parser.parse_args(argv)
    required = args.require or os.environ.get(REQUIRED_ENV) == "1"
    try:
        codex = locate_codex()
    except GateAbort as exc:
        stdout(f"codex install gate: {exc}")
        return 1
    if codex is None:
        stdout(f"codex install gate: no Codex CLI (set {CODEX_BIN_ENV}, or put codex on PATH)" + ("; required, so this fails" if required else "; skipped"))
        return 1 if required else EXIT_NO_CODEX
    work = (args.work_dir or ROOT / ".codex-gate" / f"run-{os.getpid()}").resolve()
    if work.exists() and any(work.iterdir()):
        stdout(f"codex install gate: {work} is not empty")
        return 1
    report = run_gate(work, codex, live_mail=args.live_mail or os.environ.get(LIVE_MAIL_ENV) == "1")
    stdout(report.render())
    if args.json:
        args.json.write_text(json.dumps({"ok": report.ok, "version": report.codex_version, "counts": report.counts,
                                         "skipped": report.skipped, "sizes": report.sizes,
                                         "checks": [c.__dict__ for c in report.checks]}, indent=2), encoding="utf-8")
    if report.ok and not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    elif not report.ok:
        stdout(f"work directory kept at {work}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
