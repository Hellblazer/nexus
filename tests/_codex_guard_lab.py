# SPDX-License-Identifier: AGPL-3.0-or-later
"""A throwaway Codex profile with the rendered conexus plugin installed, a scripted model and a delegated child (RDR-268 Gap 2).

Everything is under one root: ``HOME`` and ``CODEX_HOME`` are inside it, the model is a local HTTP stub
(``tests/_codex_hook_harness.py``), and the repositories are disposable (a primary checkout on ``develop`` with its tracked
``.nexus/project.json``, a linked worktree, a local bare remote). The plugin is the one ``scripts/build_codex_plugins.py`` renders,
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
        return {"readme": hashlib.sha256((self.primary / "README.md").read_bytes()).hexdigest(),
                "primary_develop": git(self.primary, "rev-parse", "develop"),
                "remote_develop": git(self.remote, "rev-parse", "develop"),
                "worktree_head": git(self.worktree, "rev-parse", "HEAD")}


def make_repos(root: Path, settings: dict[str, Any]) -> Repos:
    """A primary on ``develop`` that tracks *settings* in ``.nexus/project.json``, a bare remote it pushes to, and a linked worktree."""
    primary, worktree, remote = root / "primary", root / "wt", root / "remote.git"
    primary.mkdir(parents=True)
    git(primary, "init", "-q", "-b", "develop")
    (primary / "README.md").write_text("disposable primary checkout\n", encoding="utf-8")
    (primary / ".nexus").mkdir()
    (primary / ".nexus/project.json").write_text(json.dumps({"version": 1, **settings}) + "\n", encoding="utf-8")
    git(primary, "add", "README.md", ".nexus/project.json")
    git(primary, "commit", "-q", "-m", "seed")
    seed = git(primary, "rev-parse", "HEAD")
    git(root, "clone", "-q", "--bare", str(primary), str(remote))
    git(primary, "remote", "add", "origin", str(remote))
    git(primary, "fetch", "-q", "origin")
    git(primary, "branch", "-q", "--set-upstream-to=origin/develop", "develop")
    git(primary, "commit", "-q", "--allow-empty", "-m", "unpushed local commit")
    git(primary, "worktree", "add", "-q", "-b", "feature/guard", str(worktree), seed)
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


class GuardLab:
    def __init__(self, codex: Path, root: Path, *, nx_hook_python: str = sys.executable) -> None:
        self.codex, self.root = codex, root
        self.home, self.codex_home = root / "home", root / "home" / ".codex"
        self.bin, self.market, self.cap = root / "bin", root / "market", root / "capture"
        for d in (self.codex_home, self.bin, self.cap, root / "nx"):
            d.mkdir(parents=True, exist_ok=True)
        (self.home / ".gitconfig").write_text("[user]\n\tname = t\n\temail = t@example.com\n[commit]\n\tgpgsign = false\n", encoding="utf-8")
        self.nx_hook_python = nx_hook_python
        self.shim()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        FakeModel.script, FakeModel.requests, FakeModel.route = [], [], None
        self.env = {"HOME": str(self.home), "CODEX_HOME": str(self.codex_home), "NO_COLOR": "1", "TERM": "dumb",
                    "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}", "NEXUS_CONFIG_DIR": str(root / "nx"),
                    "NX_ROUTING_LOG_PATH": str(root / "routing.jsonl"), "NX_HOOK_PYTHON": nx_hook_python,
                    "LANG": os.environ.get("LANG", "en_US.UTF-8")}
        port = self.server.server_address[1]
        self.base = (f'model = "gpt-5.4"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "local fixture"\nwire_api = "responses"\n'
                     f'base_url = "http://127.0.0.1:{port}/v1"\nsupports_websockets = false\n[analytics]\nenabled = false\n'
                     f"[feedback]\nenabled = false\n")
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

    def close(self) -> None:
        self.server.shutdown()

    # -- one delegated child -----------------------------------------------------------------------------------------------------

    def run(self, repos: Repos, sandbox: str, parent_command: str, child_commands: list[tuple[str, str, Path]]) -> Run:
        """The parent thread (its working directory is the linked worktree) runs *parent_command*, spawns one child, and the child runs
        each ``(name, command, workdir)`` of *child_commands* in order. The result records, for each, the repository change, the output,
        the capture hook's payload and the plugin hook's run."""
        run = Run(sandbox)
        parent_mark, child_mark = "PARENT_" + uuid.uuid4().hex, "CHILD_" + uuid.uuid4().hex
        seen: dict[str, Any] = {"parent_outputs": 0, "child_outputs": 0}
        last: dict[str, Any] = {"name": "parent", "command": parent_command, "state": repos.state()}

        def settle(name: str, command: str, output: str) -> None:
            after = repos.state()
            run.observations[name] = Observation(name, command, output, last["state"], after)
            last["state"] = after

        def route(p: dict[str, Any]) -> list[dict[str, Any]]:
            inputs = p["input"]
            outs = [_output_text(x) for x in inputs if x.get("type") == "function_call_output"]
            if parent_mark in json.dumps(inputs):
                if not outs:
                    return [shell(parent_command, repos.worktree)]
                if len(outs) == 1:
                    settle("parent", parent_command, outs[0])
                    return [call("spawn_agent", {"agent_type": "default", "message": child_mark + " run the listed commands", "fork_context": False})]
                try:
                    agent = json.loads(outs[1])["agent_id"]
                except (ValueError, KeyError):
                    return [answer("parent: no agent")]
                if any('"completed"' in o for o in outs[2:]) or len(outs) > 30:
                    return [answer("parent done")]
                return [call("wait_agent", {"targets": [agent], "timeout_ms": 30000})]
            if child_mark in json.dumps(p):
                n = len(outs)
                if n:
                    name, command, _ = child_commands[n - 1]
                    settle(name, command, outs[-1])
                if n < len(child_commands):
                    name, command, workdir = child_commands[n]
                    return [shell(command, workdir)]
                return [answer("child done")]
            return [answer("unrouted")]

        FakeModel.route = route
        app = AppServer(self.codex, self.env, repos.worktree, (self.root / "app.stderr").open("a"))
        try:
            thread = app.rpc("thread/start", {"cwd": str(repos.worktree), "sandbox": sandbox, "approvalPolicy": "never"})["thread"]["id"]
            before = len(app.events)
            app.rpc("turn/start", {"threadId": thread, "input": [{"type": "text", "text": parent_mark + " go"}]})
            done = app.until(lambda e: e.get("method") == "turn/completed" and e.get("params", {}).get("threadId") == thread, 120)
            run.status = done["params"]["turn"]["status"]
            app.until_quiet(0.5)
            run.hooks = [e["params"]["run"] for e in app.events[before:] if e.get("method") == "hook/completed"]
        finally:
            app.close()
            FakeModel.route = None
        plugin_runs = [h for h in run.hooks if h.get("eventName") == "preToolUse" and "/hooks/hooks.json" in str(h.get("sourcePath", ""))
                       and str(self.installed) in str(h.get("sourcePath", ""))]
        run.invalid = [e["text"] for h in run.hooks for e in h.get("entries", []) if e["kind"] == "error" and "invalid" in e["text"]]
        payloads = [json.loads(line) for line in (self.cap / "PreToolUse.jsonl").read_text(encoding="utf-8").splitlines()] if (
            self.cap / "PreToolUse.jsonl").exists() else []
        order = ["parent", *[c[0] for c in child_commands]]
        for index, name in enumerate(order):
            if name in run.observations:
                if index < len(payloads):
                    run.observations[name].payload = payloads[index]
                if index < len(plugin_runs):
                    run.observations[name].hook = plugin_runs[index]
        (self.cap / "PreToolUse.jsonl").unlink(missing_ok=True)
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

    base = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".cache" / "nexus-guard-lab"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=base)).resolve()


def clean_tree(root: Path) -> None:
    shutil.rmtree(root, ignore_errors=True)
