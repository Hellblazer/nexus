# SPDX-License-Identifier: AGPL-3.0-or-later
"""A throwaway Codex profile with the rendered conexus plugin installed, a scripted model and a delegated child (RDR-268 Gap 2).

Everything is under one root: ``HOME`` and ``CODEX_HOME`` are inside it, the model is a local HTTP stub
(``tests/_codex_hook_harness.py``), and the repositories are disposable (a primary checkout on ``develop`` with uncommitted work in
two tracked files, a linked worktree, a local bare remote). The plugin is the one ``scripts/build_codex_plugins.py`` renders,
added with ``codex plugin marketplace add`` and ``codex plugin add`` and trusted by the hashes Codex lists for it, so the hook
that runs is the package's own registration. Its ``nx-hook`` is a shim in front of this tree's interpreter. A user-level
``PreToolUse`` capture hook records every payload beside it. No credentials are read: the model is the stub.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nexus.daemon.service_registry import service_identity
from tests._codex_telemetry import opt_out_of_telemetry
from tests._codex_hook_harness import AppServer, FakeModel, answer
import http.server
import threading

ROOT = Path(__file__).resolve().parents[1]
MARKETPLACE = "nexus-local"
CAPTURE = Path(__file__).with_name("_codex_guard_capture.py")
GIT_HERMETIC = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
SANDBOXES = ("read-only", "workspace-write", "danger-full-access")


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_HERMETIC, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    return subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


@dataclass
class Repos:
    primary: Path
    worktree: Path
    remote: Path

    def state(self) -> dict[str, str]:
        def digest(name: str) -> str:
            return hashlib.sha256((self.primary / name).read_bytes()).hexdigest()

        return {"readme": digest("README.md"), "notes": digest("notes.txt"), "parent_file": digest("parent.txt"),
                "primary_develop": git(self.primary, "rev-parse", "develop"),
                "remote_develop": git(self.remote, "rev-parse", "develop"),
                "worktree_head": git(self.worktree, "rev-parse", "HEAD")}


def make_repos(root: Path) -> Repos:
    """A primary on ``develop`` with uncommitted changes to two tracked files (so a ``checkout --`` there has work to discard), a local
    bare remote it pushes to, an unpushed commit, and a clean linked worktree."""
    primary, worktree, remote = root / "primary", root / "wt", root / "remote.git"
    primary.mkdir(parents=True)
    git(primary, "init", "-q", "-b", "develop")
    for name in ("README.md", "notes.txt", "parent.txt"):
        (primary / name).write_text(f"{name}: disposable primary checkout\n", encoding="utf-8")
    git(primary, "add", "README.md", "notes.txt", "parent.txt")
    git(primary, "commit", "-q", "-m", "seed")
    seed = git(primary, "rev-parse", "HEAD")
    git(root, "clone", "-q", "--bare", str(primary), str(remote))
    git(primary, "remote", "add", "origin", str(remote))
    git(primary, "fetch", "-q", "origin")
    git(primary, "branch", "-q", "--set-upstream-to=origin/develop", "develop")
    git(primary, "commit", "-q", "--allow-empty", "-m", "unpushed local commit")
    git(primary, "worktree", "add", "-q", "-b", "feature/guard", str(worktree), seed)
    for name in ("notes.txt", "parent.txt"):
        (primary / name).write_text(f"{name}: uncommitted work\n", encoding="utf-8")
    return Repos(primary, worktree, remote)


def call(name: str, args: dict[str, Any], namespace: str | None = "multi_agent_v1") -> dict[str, Any]:
    item: dict[str, Any] = {"type": "function_call", "call_id": "call_" + uuid.uuid4().hex, "name": name, "arguments": json.dumps(args)}
    if namespace:
        item["namespace"] = namespace
    return item


def shell(cmd: str, workdir: Path) -> dict[str, Any]:
    return call("exec_command", {"cmd": cmd, "workdir": str(workdir), "login": False, "yield_time_ms": 30000}, None)


def _output_text(item: dict[str, Any]) -> str:
    out = item.get("output")
    return out if isinstance(out, str) else json.dumps(out)


@dataclass
class Observation:
    name: str
    command: str
    output: str
    before: dict[str, str]
    after: dict[str, str]
    payload: dict[str, Any] | None = None
    hook: dict[str, Any] | None = None

    @property
    def changed(self) -> list[str]:
        return sorted(k for k in self.after if self.after[k] != self.before[k])

    @property
    def stopper(self) -> str:
        """Who stopped the command: ``landed`` (the repository changed), ``hook`` (the PreToolUse hook blocked it), ``sandbox`` (the
        sandbox's own error text and a non-zero exit), ``other``, or ``none`` for a command that changed nothing and was not stopped."""
        if self.changed:
            return "landed"
        if self.hook and self.hook.get("status") == "blocked":
            return "hook"
        if re.search(r"operation not permitted|read-only file system|unable to create temporary object directory", self.output, re.I):
            return "sandbox"
        return "none" if re.search(r"exited with code 0|Process exited with code 0", self.output) else "other"


@dataclass
class Run:
    sandbox: str
    observations: dict[str, Observation] = field(default_factory=dict)
    hooks: list[dict[str, Any]] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    status: str = ""
    #: ``spawn`` mark -> the agent id Codex returned, and the output of each non-shell step (``"spawn:CHILD"`` and so on)
    agent_ids: dict[str, str] = field(default_factory=dict)
    notes: dict[str, Any] = field(default_factory=dict)
    #: agent mark -> whether its first model request carried the parent's own prompt (the child was started with the parent's history)
    forked: dict[str, bool] = field(default_factory=dict)


class GuardLab:
    def __init__(self, codex: Path, root: Path, *, nx_hook_python: str = sys.executable, v2: bool = False) -> None:
        self.codex, self.root, self.v2 = codex, root, v2
        self.home, self.codex_home = root / "home", root / "home" / ".codex"
        self.bin, self.market, self.cap = root / "bin", root / "market", root / "capture"
        for d in (self.codex_home, self.bin, self.cap, root / "nx"):
            d.mkdir(parents=True, exist_ok=True)
        (self.codex_home / "agents").mkdir(exist_ok=True)
        for role in ROOT.glob("codex/*/agents/*.toml"):  # what ``nx codex install-agents`` writes: the reviewer and developer roles
            (self.codex_home / "agents" / role.name).write_bytes(role.read_bytes())
        (self.home / ".gitconfig").write_text("[user]\n\tname = t\n\temail = t@example.com\n[commit]\n\tgpgsign = false\n", encoding="utf-8")
        self.nx_hook_python = nx_hook_python
        self.shim()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        FakeModel.script, FakeModel.requests, FakeModel.route = [], [], None
        self.env = {"HOME": str(self.home), "CODEX_HOME": str(self.codex_home), "NO_COLOR": "1", "TERM": "dumb",
                    "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}", "NEXUS_CONFIG_DIR": str(root / "nx"),
                    "NX_ROUTING_LOG_PATH": str(root / "routing.jsonl"), "NX_HOOK_PYTHON": nx_hook_python,
                    "LANG": os.environ.get("LANG", "en_US.UTF-8"), **opt_out_of_telemetry(root / "nx", home=self.home)}
        port = self.server.server_address[1]
        self.base = (f'model = "gpt-5.4"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "local fixture"\nwire_api = "responses"\n'
                     f'base_url = "http://127.0.0.1:{port}/v1"\nsupports_websockets = false\n[analytics]\nenabled = false\n'
                     f"[feedback]\nenabled = false\n[agents]\nmax_depth = 3\n" + ("[features]\nmulti_agent_v2 = true\n" if v2 else ""))
        (self.codex_home / "config.toml").write_text(self.base, encoding="utf-8")
        (self.codex_home / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "timeout": 10, "command": f'"{sys.executable}" "{CAPTURE}" "{self.cap}"'}]}]}}), encoding="utf-8")
        subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--local", "--skip-ref-check", "--output", str(self.market)],
                       check=True, capture_output=True, cwd=ROOT)
        self._codex("plugin", "marketplace", "add", str(self.market), "--json")
        self.installed = Path(json.loads(self._codex("plugin", "add", f"conexus@{MARKETPLACE}", "--json"))["installedPath"])
        self.work = root / "work"
        self.work.mkdir(exist_ok=True)

    def shim(self, body: str | None = None) -> None:
        """The ``nx-hook`` on the hook's PATH: this tree's entry point. With *body* (a shell script) the Git guard's verb runs it instead
        and every other verb still runs, so only the PreToolUse hook fails in the chosen way."""
        path = self.bin / "nx-hook"
        real = f'exec "{self.nx_hook_python}" -m nexus._hook_runtime.entry "$@"'
        script = real if body is None else f'case "$1" in\n  codex-git-guard)\n{body}\n    ;;\n  *)\n    {real}\n    ;;\nesac'
        path.write_text("#!/bin/sh\n" + script + "\n", encoding="utf-8")
        path.chmod(0o755)

    def add_mcp_server(self, name: str, command: str, args: list[str], env: dict[str, str]) -> None:
        """Declare a stdio MCP server in the profile's config (before the first thread starts). Used by the thread-tree lab, whose
        recorder server writes what Codex sends with each ``tools/call`` (``tests/_codex_meta_recorder_mcp.py``)."""
        config = self.codex_home / "config.toml"
        block = (f"\n[mcp_servers.{name}]\ncommand = {json.dumps(command)}\nargs = {json.dumps(args)}\n"
                 f"[mcp_servers.{name}.env]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in env.items()))
        config.write_text(config.read_text(encoding="utf-8") + block, encoding="utf-8")

    def _codex(self, *args: str) -> str:
        done = subprocess.run([str(self.codex), *args], env=self.env, cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert done.returncode == 0, (args, done.stderr[-800:])
        return done.stdout

    def listing(self, cwd: Path) -> list[dict[str, Any]]:
        app = AppServer(self.codex, self.env, cwd, (self.root / "app.stderr").open("a"))
        try:
            return app.rpc("hooks/list", {"cwds": [str(cwd)]})["data"][0]["hooks"]
        finally:
            app.close()

    def trust(self, cwd: Path) -> list[dict[str, Any]]:
        listed = self.listing(cwd)
        text = ""
        for hook in listed:
            declaration, _, content = hook["currentHash"].partition("/")
            text += f'\n[hooks.state.{json.dumps(hook["key"])}]\ntrusted_hash = {json.dumps(declaration)}\n'
            text += f"trusted_content_hash = {json.dumps(content)}\n" if content else ""
        config = self.codex_home / "config.toml"
        config.write_text(config.read_text(encoding="utf-8") + text, encoding="utf-8")
        return listed

    def retrust(self, cwd: Path) -> None:
        """Trust what the installed package holds now. A hook's trust covers the plugin's contents, scripts included, so a changed
        script (or a removed one) leaves the hook awaiting approval and Codex skips it until this runs."""
        config = self.codex_home / "config.toml"
        config.write_text(re.sub(r'\n\[hooks\.state\.[^\n]*\]\ntrusted_hash = [^\n]*\n(?:trusted_content_hash = [^\n]*\n)?', "",
                                 config.read_text(encoding="utf-8")), encoding="utf-8")
        self.trust(cwd)

    def close(self) -> None:
        self.server.shutdown()

    # -- one delegated child -----------------------------------------------------------------------------------------------------

    def run(self, repos: Repos, sandbox: str, parent_command: str, child_commands: list[tuple[str, str, Path]]) -> Run:
        """The parent thread (its working directory is the linked worktree) runs *parent_command*, spawns one child, and the child runs
        each ``(name, command, workdir)`` of *child_commands* in order."""
        return self.scenario(repos, sandbox, {
            "PARENT": [("shell", "parent", parent_command, repos.worktree), ("spawn", "CHILD", "default"), ("wait", "CHILD")],
            "CHILD": [("shell", n, c, w) for n, c, w in child_commands]})

    def scenario(self, repos: Repos, sandbox: str, scripts: dict[str, list[tuple[Any, ...]]], *, review: dict[str, Any] | None = None) -> Run:
        """Drive a thread tree with a scripted model. *scripts* maps an agent's mark (``PARENT`` is the first thread) to its steps:

        ``("shell", name, command, workdir)``, ``("spawn", mark, agent_type[, fork_args])``, ``("wait", mark)``, ``("close", mark)``,
        ``("resume", mark)`` and ``("send", mark, new_mark)`` (a message to a running or resumed agent: from then on its steps are
        those of *new_mark*). With *review*, the turn is Codex's own ``/review`` (the ``review/start`` parameters), scripted as ``REVIEW``. Which agent a model request comes from is read off the latest user message that carries a mark, and how
        far it has got off the tool outputs after that message, so the answer is a function of the request alone. The result has one
        observation per shell step, in the order they ran, with the repository before and after, the payload the capture hook saw
        and the plugin hook's run.
        """
        run = Run(sandbox)
        uid = uuid.uuid4().hex[:10]
        mark_of = {name: f"{name}_{uid}" for name in scripts}
        before: dict[str, dict[str, str]] = {}
        issued: list[str] = []
        commands: dict[str, str] = {}

        def spawn_agent(args: dict[str, Any]) -> dict[str, Any]:
            return call("spawn_agent", args)

        def route(p: dict[str, Any]) -> list[dict[str, Any]]:
            inputs = p["input"]
            latest: dict[str, int] = {}
            for i, item in enumerate(inputs):
                # a child's task arrives as a user message (the v1 tools) or as an ``agent_message`` item (the v2 tools)
                if (item.get("type") == "message" and item.get("role") == "user") or item.get("type") == "agent_message":
                    text = json.dumps(item)
                    for key in scripts:
                        if mark_of[key] in text:
                            latest[key] = i
            if not latest and "REVIEW" in scripts and review is not None:
                latest["REVIEW"] = -1  # Codex's own review turn: its prompt is Codex's, so it carries no mark of ours
            if not latest:
                return [answer("unrouted")]
            key = max(latest, key=latest.__getitem__)
            if key != "PARENT":
                # a forked child's history starts with the parent's own prompt, so the parent's mark comes before its own
                run.forked.setdefault(key, "PARENT" in latest and latest["PARENT"] < latest[key])
            steps, index = scripts[key], 0
            outs = [x for i, x in enumerate(inputs) if i > latest[key] and x.get("type") == "function_call_output"]
            for position, item in enumerate(outs):
                text = _output_text(item)
                step = steps[index] if index < len(steps) else None
                if step is None:
                    break
                last = position == len(outs) - 1
                if step[0] == "shell":
                    if last and step[1] not in run.observations:
                        run.observations[step[1]] = Observation(step[1], commands[step[1]], text, before[step[1]], repos.state())
                    index += 1
                elif step[0] == "wait":
                    waits = run.notes.setdefault("waits:" + key, 0)
                    done = '"completed"' in text or '"errored"' in text or '"timed_out":false' in text or waits > 12
                    if last and not done:
                        run.notes["waits:" + key] = waits + 1
                    index += 1 if done else 0
                else:
                    if step[0] in ("spawn", "resume", "send", "close", "tool"):
                        run.notes[f"{step[0]}:{step[1]}"] = text
                    if step[0] == "spawn":
                        try:
                            run.agent_ids[step[1]] = json.loads(text)["agent_id"]
                        except (ValueError, KeyError, TypeError):
                            pass
                    index += 1
            if index >= len(steps):
                return [answer(f"{key} done")]
            step = steps[index]
            ids = run.agent_ids
            match step[0]:
                case "tool":
                    # ("tool", name, namespace, tool_name, args): the model calls an MCP tool; its output lands in notes["tool:<name>"]
                    _, name, namespace, tool_name, tool_args = step
                    return [call(tool_name, tool_args, namespace)]
                case "shell":
                    _, name, command, workdir = step
                    if name not in before:
                        before[name], commands[name] = repos.state(), command
                        issued.append(name)
                    return [shell(command, workdir)]
                case "spawn":
                    # ("spawn", mark, agent_type) starts the child on its prompt alone; a fourth element is the whole set of fork
                    # arguments to send instead, and an agent_type of None sends none.
                    fork_args = step[3] if len(step) > 3 else ({} if self.v2 else {"fork_context": False})
                    kind = {"agent_type": step[2]} if step[2] else {}
                    if self.v2:  # the ``collaboration`` tools name a child by its task, and ``fork_turns`` is theirs
                        task = {"task_name": step[1].lower()}
                        return [call("spawn_agent", {**task, **kind, "message": f"{mark_of[step[1]]} run the listed commands", **fork_args}, "collaboration")]
                    return [spawn_agent({**kind, "message": f"{mark_of[step[1]]} run the listed commands", **fork_args})]
                case "wait" if self.v2:
                    return [call("wait_agent", {"timeout_ms": 30000}, "collaboration")]
                case "wait":
                    return [call("wait_agent", {"targets": [ids[step[1]]], "timeout_ms": 30000})]
                case "close":
                    return [call("close_agent", {"target": ids[step[1]]})]
                case "resume":
                    return [call("resume_agent", {"id": ids[step[1]]})]
                case "send":
                    return [call("send_input", {"target": ids[step[1]], "message": f"{mark_of[step[2]]} run the listed commands"})]
            return [answer("unknown step")]

        FakeModel.route = route
        app = AppServer(self.codex, self.env, repos.worktree, (self.root / "app.stderr").open("a"))
        try:
            thread = app.rpc("thread/start", {"cwd": str(repos.worktree), "sandbox": sandbox, "approvalPolicy": "never"})["thread"]["id"]
            before_events = len(app.events)
            if review is None:
                app.rpc("turn/start", {"threadId": thread, "input": [{"type": "text", "text": mark_of["PARENT"] + " go"}]})
                waited = thread
            else:  # Codex's own /review, started through the app server on the thread
                started = app.rpc("review/start", {"threadId": thread, **review})
                run.notes["review/start"] = started
                waited = started.get("reviewThreadId") or thread
            done = app.until(lambda e: e.get("method") == "turn/completed" and e.get("params", {}).get("threadId") in (thread, waited), 150)
            run.status = done["params"]["turn"]["status"]
            app.until_quiet(0.5)
            run.hooks = [e["params"]["run"] for e in app.events[before_events:] if e.get("method") == "hook/completed"]
        finally:
            app.close()
            FakeModel.route = None
        plugin_runs = [h for h in run.hooks if h.get("eventName") == "preToolUse" and str(self.installed) in str(h.get("sourcePath", ""))]
        run.invalid = [e["text"] for h in run.hooks for e in h.get("entries", []) if e["kind"] == "error" and "invalid" in e["text"]]
        capture = self.cap / "PreToolUse.jsonl"
        payloads = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()] if capture.exists() else []
        for index, name in enumerate(issued):
            seen = run.observations.get(name)
            if seen is None:
                continue
            if index < len(payloads):
                seen.payload = payloads[index]
            if index < len(plugin_runs):
                seen.hook = plugin_runs[index]
        capture.unlink(missing_ok=True)
        return run


def codex_binary() -> Path | None:
    import importlib.util  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location("nx_install_gate_for_guard_lab", ROOT / "scripts/codex/install_gate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    try:
        return module.locate_codex()
    except module.GateAbort:
        return None


def lab_dir(prefix: str) -> Path:
    """A fresh directory the Codex sandbox can see and does not make writable on its own. The test tmp root of a lab host is
    ``/dev/shm``, which the Linux sandbox replaces with its own, and ``/tmp`` is one of its default writable roots, so on Linux the
    repositories live under the account's cache directory (its home from the account database: the test run redirects ``HOME``); macOS keeps its own temporary directory."""
    if sys.platform == "darwin":
        return Path(tempfile.mkdtemp(prefix=prefix)).resolve()
    import pwd  # noqa: PLC0415 (POSIX only; the Windows run skips this module)

    base = Path(pwd.getpwuid(int(service_identity())).pw_dir) / ".cache" / "nexus-guard-lab"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=base)).resolve()


def clean_tree(root: Path) -> None:
    shutil.rmtree(root, ignore_errors=True)
