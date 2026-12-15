#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install gate for the native Codex package, run against a real Codex CLI (RDR-268, nexus-hxa24).

The gate builds this tree's wheel into a throwaway tool environment, renders the Codex packages into a throwaway
marketplace, installs them into a throwaway ``CODEX_HOME`` with the Codex CLI, and checks what Codex then shows the
model and starts. It calls no model. Every Codex process gets a fresh ``CODEX_HOME`` and ``HOME`` under the work
directory and a minimal environment built from scratch, so the user's own Codex config, skills and credentials are
never read or written.

Steps (each reports its checks):

1. wheel   ``uv build`` this tree, ``uv tool install`` it into a temp UV_TOOL_DIR / UV_TOOL_BIN_DIR; the installed
           ``nexus`` files must equal this tree's, so ``nx-mcp-codex`` and ``nx-mcp-catalog`` come from here.
2. install ``build_codex_plugins.py --local``, ``codex plugin marketplace add``, ``codex plugin add`` for every plugin.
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
           run changes nothing, and ``--remove`` brings the plugin's entries back.

What it cannot check: anything that needs a model (that the model calls a tool, that a skill is followed), a running
engine (``tools/call``), and a server that needs the network to start (context7 is HTTP; serena starts only when uv
has it cached, and the gate runs uv offline).

Exit status: 0 passed, 1 failed, 3 no Codex CLI (1 instead when ``--require`` or ``NX_CODEX_GATE_REQUIRED=1``).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CODEX_BIN_ENV = "NX_CODEX_BIN"
REQUIRED_ENV = "NX_CODEX_GATE_REQUIRED"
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


class Gate:
    def __init__(self, workdir: Path, codex: Path, report: Report, *, root: Path = ROOT) -> None:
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
        for path in (self.home, self.fake_home, self.config_dir, self.tool_dir, self.bin_dir, self.market, self.project):
            path.mkdir(parents=True, exist_ok=True)

    # -- environments --------------------------------------------------------------------------------------------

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
               "UV_NO_CONFIG": "1"}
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
            r.add("install", f"codex plugin add {plugin}", done.get("pluginId") == f"{plugin}@{MARKETPLACE}"
                  and (path / "plugin.json").is_file() and path.resolve().is_relative_to(self.home.resolve()),
                  f"{done.get('pluginId')} {done.get('version')} at {path}")
            r.count("plugins installed", 1)
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        r.add("install", "config.toml enables all three plugins",
              all(f'[plugins."{p}@{MARKETPLACE}"]' in text for p in PLUGINS) and text.count("enabled = true") == 3)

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
        again = self._run([nx, "codex", "install-servers", "--home", str(self.home)], env=self.env(), cwd=self.project, check=False)
        r.add("user", "a second install-servers changes nothing", again.returncode == 0 and "Already up to date" in again.stdout,
              again.stdout.strip()[:120])
        removed = self._run([nx, "codex", "install-servers", "--home", str(self.home), "--remove"], env=self.env(),
                            cwd=self.project, check=False)
        back = self.mcp_entries()
        r.add("user", "--remove brings the plugin's entries back", removed.returncode == 0
              and all("PLUGIN_ROOT" in (back.get(n, {}).get("transport", {}).get("env") or {}) for n in CORE_SERVERS),
              removed.stdout.strip()[:120])

    # -- the run -------------------------------------------------------------------------------------------------

    def run(self) -> Report:
        r = self.report
        try:
            r.codex_version = self.run_codex("--version").stdout.strip()
            r.add("setup", "the Codex CLI answers --version", bool(r.codex_version), r.codex_version)
            r.add("setup", "uv is on PATH", shutil.which("uv") is not None)
            for step in (self.step_wheel, self.step_install, self.step_prompt, self.step_servers, self.step_user_level):
                step()
        except GateAbort as exc:
            r.add("abort", "the gate could not go on", False, str(exc))
        except subprocess.TimeoutExpired as exc:
            r.add("abort", "a command timed out", False, str(exc)[:300])
        return r


def run_gate(workdir: Path, codex: Path, *, root: Path = ROOT) -> Report:
    """Run every step in *workdir* (created empty by the caller) with *codex*; the report says what passed."""
    return Gate(workdir, codex, Report(), root=root).run()


def main(argv: list[str] | None = None, *, stdout: Callable[[str], Any] = print) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work-dir", type=Path, default=None,
                        help="work directory (default: .codex-gate/run-<pid> under the repository, which is gitignored)")
    parser.add_argument("--keep", action="store_true", help="keep the work directory after a pass")
    parser.add_argument("--require", action="store_true", help=f"fail, not skip, when no Codex CLI is found ({REQUIRED_ENV}=1 does too)")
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
    report = run_gate(work, codex)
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
