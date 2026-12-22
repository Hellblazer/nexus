# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-o5x5r; scripts/git-push-develop.sh, src/nexus/mcp/ci_push_claim.py
"""The parts of ``tests/test_codex_push_claim_live.py`` that are not a scenario: the evidence file, the redaction, a throwaway repository
and shell kit, the Codex profile text, and a scripted model that answers each request from the thread's own earlier tool outputs.

Nothing here reaches the network, the user's Codex home, the user's Nexus service or any real remote. The Codex process gets only the
environment :class:`tests._codex_guard_lab.GuardLab` builds (``HOME`` and ``CODEX_HOME`` inside the lab's root) plus the variables that
point its shell and its Nexus MCP server at the throwaway engine. ``gh`` is a stub that fails and logs, so ``nx ci wait`` cannot reach
GitHub.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests._codex_guard_lab import call, git
from tests._codex_telemetry import opt_out_of_telemetry
from tests._codex_hook_harness import AppServer, FakeModel, answer

ROOT = Path(__file__).resolve().parents[1]
PUSH_SCRIPT = ROOT / "scripts" / "git-push-develop.sh"
#: What the lab's thread names a subspace of; the push script writes ``nexus-develop`` for the ``develop`` branch.
TOPIC = "nexus-develop"
NAMESPACE = "mcp__nexus"
_TEXT_LIMIT = 6000
_SCAN_LIMIT = 256 * 1024 * 1024


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# -- redaction and the evidence file -------------------------------------------------------------------------------------------------------


class Redactor:
    """Replaces every registered credential value in any text or JSON the evidence file would carry."""

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}
        self.codes: dict[str, str] = {}

    def secret(self, value: str | None, label: str) -> None:
        if value and len(value) >= 8:
            self._secrets[value] = f"<{label}>"

    def code(self, value: str, label: str) -> str:
        """A one-time claim code: kept out of every line, named by its sha256."""
        digest = sha256(value)
        self._secrets[value] = f"<code {label} sha256:{digest[:16]}>"
        self.codes[label] = digest
        return digest

    def scrub(self, text: str) -> str:
        for value in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(value, self._secrets[value])
        return text

    def scrub_json(self, data: Any) -> Any:
        return json.loads(self.scrub(json.dumps(data)))


def clip(text: str, limit: int = _TEXT_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit // 2] + f"\n...[{len(text) - limit} characters cut]...\n" + text[-limit // 2:]


def rows_view(rows: list[Any]) -> list[dict[str, Any]]:
    """Board rows as the evidence shows them: no ids beyond a prefix, whether a stamp is there, the body as written."""
    return [{"id": str(getattr(r, "id", ""))[:12], "created_at": getattr(r, "created_at", None), "dims": dict(r.dims or {}),
             "stamped": getattr(r, "sender_session", None) is not None, "claim_state": getattr(r, "claim_state", None),
             "body": clip(r.body or "", 1500)} for r in rows]


class Evidence:
    """One JSON line a step: scenario, step, verdict (``pass``, ``fail`` or ``finding``), the command, what was printed, board rows."""

    def __init__(self, path: Path, redactor: Redactor) -> None:
        self.path, self.redactor = path, redactor
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")
        self.failed: list[str] = []
        self.steps: list[tuple[str, str, str]] = []

    def record(self, scenario: str, step: str, verdict: str, *, expect: str = "", command: str | None = None, printed: str | None = None,
               rows: list[Any] | None = None, **extra: Any) -> None:
        line: dict[str, Any] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "scenario": scenario, "step": step, "verdict": verdict}
        if expect:
            line["expect"] = expect
        if command is not None:
            line["command"] = command
        if printed is not None:
            line["printed"] = clip(printed)
        if rows is not None:
            line["rows"] = rows_view(rows)
        line.update(extra)
        text = self.redactor.scrub(json.dumps(line, sort_keys=True, default=str))
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n")
        self.steps.append((scenario, step, verdict))
        if verdict == "fail":
            self.failed.append(f"{scenario}/{step}: {expect}")

    def check(self, scenario: str, step: str, ok: bool, expect: str, **kw: Any) -> None:
        """Write the step with its verdict, then stop the scenario if it failed (the line is on disk first)."""
        self.record(scenario, step, "pass" if ok else "fail", expect=expect, **kw)
        assert ok, f"{scenario}/{step}: {expect}"

    def finding(self, scenario: str, step: str, text: str, **kw: Any) -> None:
        """Something Codex could not be seen doing, or did that the design did not expect. Never a pass."""
        self.record(scenario, step, "finding", expect=text, **kw)


def scan_for(needle: str, *, roots: dict[str, Path], texts: dict[str, str]) -> list[str]:
    """Which of the named places hold *needle* (a text or any file under a root); a place too large to read is named as not scanned."""
    found = [label for label, text in texts.items() if needle in text]
    data = needle.encode("utf-8")
    for label, root in roots.items():
        paths = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
        for path in paths:
            try:
                if path.stat().st_size > _SCAN_LIMIT:
                    found.append(f"{label}:{path.name} (not scanned: over {_SCAN_LIMIT >> 20} MiB)")
                elif data in path.read_bytes():
                    found.append(f"{label}:{path.relative_to(root) if root.is_dir() else path.name}")
            except OSError:
                continue
    return found


# -- the throwaway repository and the shell's tools --------------------------------------------------------------------------------------------


@dataclass
class Repo:
    """A bare origin whose path ends ``acme/nexus.git`` (so ``nx ci wait`` reads the board ``nexus-develop``) and a clone on ``develop``."""

    origin: Path
    work: Path
    n: int = 0

    def commit(self, name: str) -> str:
        (self.work / f"{name}.txt").write_text(name + "\n", encoding="utf-8")
        git(self.work, "add", f"{name}.txt")
        git(self.work, "commit", "-q", "-m", name)
        return git(self.work, "rev-parse", "HEAD")

    def origin_tip(self) -> str:
        return git(self.origin, "rev-parse", "refs/heads/develop")


def make_repo(root: Path) -> tuple[Repo, str]:
    origin, work = root / "acme" / "nexus.git", root / "work"
    origin.mkdir(parents=True)
    work.mkdir(parents=True)
    git(origin, "init", "-q", "--bare", "--initial-branch=develop")
    git(work, "init", "-q", "--initial-branch=develop")
    git(work, "remote", "add", "origin", str(origin))
    repo = Repo(origin, work)
    base = repo.commit("base")
    git(work, "push", "-q", "-u", "origin", "develop")
    return repo, base


def push_command(*shas: str, red_fix: str | None = None) -> str:
    """The push the thread runs: this checkout's script, the scope audit named as skipped, no batching wait, the superseded-red
    read off (it asks GitHub's board), the vouched shas."""
    fix = f" --red-fix {json.dumps(red_fix)}" if red_fix else ""
    return (f"NX_PUSH_SUPERSEDED_CHECK=0 {PUSH_SCRIPT} --skip-scope-audit 'acceptance lab: scope not under test' --batch-minutes 0"
            f"{fix} {' '.join(shas)}")


@dataclass
class Kit:
    """The directory first on the shell's ``PATH``: an ``nx`` that runs this checkout's (so the script's installed-nx walk accepts it) and a
    ``gh`` that fails and logs each call."""

    bin: Path
    gh_log: Path
    env: dict[str, str]

    def gh_calls(self) -> list[str]:
        return self.gh_log.read_text(encoding="utf-8").splitlines() if self.gh_log.exists() else []


def make_kit(root: Path, *, base_url: str, token: str, config_dir: Path, path_tail: str) -> Kit:
    bin_dir = root / "kit-bin"
    bin_dir.mkdir()
    gh_log = root / "gh-calls.log"
    nx = Path(sys.executable).parent / "nx"
    for name, body in (("nx", f'#!/bin/sh\nexec "{nx}" "$@"\n'),
                       ("gh", f'#!/bin/sh\necho "$*" >> "{gh_log}"\necho "gh: the acceptance lab has no GitHub access" >&2\nexit 1\n')):
        path = bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    # PATH: the kit, then the machine's own directories except any checkout's virtualenv (the script refuses an nx found there)
    tail = os.pathsep.join(p for p in path_tail.split(os.pathsep) if p and "/.venv/" not in p + "/")
    env = {"PATH": f"{bin_dir}{os.pathsep}{tail}", "NX_SERVICE_URL": base_url, "NX_SERVICE_TOKEN": token, "NEXUS_CONFIG_DIR": str(config_dir),
           **opt_out_of_telemetry(config_dir), "NX_ALLOW_PROD_WRITE": "push-claim acceptance lab: a throwaway engine only, never a real install"}
    return Kit(bin_dir, gh_log, env)


def profile_text(kit: Kit, home: Path) -> str:
    """The lines added to the lab's ``config.toml``: the shell gets the kit's environment, and the ``nexus`` server is the Codex entry point
    (as ``nx codex install-servers`` writes it) with the same variables. A same-named entry replaces the plugin's own."""
    def table(env: dict[str, str]) -> str:
        return "{ " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in env.items()) + " }"

    mcp_env = {**kit.env, "HOME": str(home), **opt_out_of_telemetry(home=home)}  # the server's own HOME is where it reads config.yml
    return ("\n[shell_environment_policy]\ninherit = \"all\"\n" f"set = {table(kit.env)}\n"
            "\n[mcp_servers.nexus]\n" f"command = {json.dumps(sys.executable)}\n"
            'args = ["-c", "from nexus.codex_mcp import main; main()"]\nstartup_timeout_sec = 120\ntool_timeout_sec = 120\n'
            f"env = {table(mcp_env)}\n")


# -- a scripted model that reads the thread's own tool outputs ---------------------------------------------------------------------------------


@dataclass
class Step:
    name: str
    kind: str                                   # shell | tool | poll | spawn | wait | do | say
    make: Callable[[dict[str, Any]], Any] | None = None
    of: str = ""
    ms: int = 60000
    limit: int = 10
    fork: bool = False


def sh(name: str, cmd: str | Callable[[dict[str, Any]], str], workdir: Path, ms: int = 60000) -> Step:
    return Step(name, "shell", (lambda c: (cmd(c) if callable(cmd) else cmd, str(workdir))), ms=ms)


def poll(name: str, of: str, ms: int = 30000, limit: int = 10) -> Step:
    """Reads more of the shell step *of* until it exits (skipped when it already has): the thread polling a command with ``write_stdin``."""
    return Step(name, "poll", of=of, ms=ms, limit=limit)


def tool(name: str, tool_name: str, args: dict[str, Any] | Callable[[dict[str, Any]], dict[str, Any]]) -> Step:
    return Step(name, "tool", (lambda c: (tool_name, args(c) if callable(args) else args)))


def do(name: str, fn: Callable[[dict[str, Any]], Any]) -> Step:
    """The harness acts while the thread is mid-turn (the CI adapter posting a verdict); runs once, when the thread's script reaches it."""
    return Step(name, "do", fn)


def say(text: str | Callable[[dict[str, Any]], str]) -> Step:
    return Step("say", "say", (lambda c: text(c) if callable(text) else text))


def spawn(name: str, child_mark: str, fork: bool = False) -> Step:
    """Starts a delegated agent (a forked one, carrying this thread's context, with *fork*)."""
    return Step(name, "spawn", (lambda c: child_mark), fork=fork)


def wait_for(name: str, of: str) -> Step:
    return Step(name, "wait", of=of)


def output_text(item: dict[str, Any]) -> str:
    out = item.get("output")
    if isinstance(out, str):
        return out
    if isinstance(out, list) and all(isinstance(x, dict) and "text" in x for x in out):
        return "\n".join(str(x["text"]) for x in out)
    return json.dumps(out)


class Router:
    """Answers each model request from the agent it belongs to (read off the latest user message that carries one of its marks) and how far that
    agent has got (read off the tool outputs after that message). ``ctx`` holds each step's output text under its name, and the command a
    shell step ran under ``cmd:<name>``; a later step's arguments are built from it."""

    def __init__(self, scripts: dict[str, list[Step]], marks: dict[str, str]) -> None:
        self.scripts, self.marks = scripts, marks
        self.ctx: dict[str, Any] = {}
        self.errors: list[str] = []
        self.log: list[str] = []
        self._done: set[tuple[str, int]] = set()

    def _agent(self, inputs: list[dict[str, Any]]) -> tuple[str, int] | None:
        latest: dict[str, int] = {}
        for i, item in enumerate(inputs):
            if (item.get("type") == "message" and item.get("role") == "user") or item.get("type") == "agent_message":
                text = json.dumps(item)
                for key, mark in self.marks.items():
                    if key in self.scripts and mark in text:
                        latest[key] = i
        if not latest:
            return None
        key = max(latest, key=latest.__getitem__)
        return key, latest[key]

    def _skip(self, key: str, steps: list[Step], idx: int) -> int:
        """Past the steps that make no request: a harness action (run once) and a poll of a command that has already exited."""
        while idx < len(steps):
            step = steps[idx]
            if step.kind == "do":
                if (key, idx) not in self._done:
                    self._done.add((key, idx))
                    self.log.append(f"{time.strftime('%H:%M:%S')} harness action {step.name}")
                    try:
                        step.make(self.ctx)  # type: ignore[misc]
                        self.log.append(f"{time.strftime('%H:%M:%S')} harness action {step.name} returned")
                    except Exception as exc:  # noqa: BLE001 -- recorded; the thread's turn ends and the test reports it
                        self.errors.append(f"{step.name}: {type(exc).__name__}: {exc}")
                idx += 1
            elif step.kind == "poll" and "Process running" not in str(self.ctx.get(f"{step.of}#first", "Process running")):
                idx += 1
            else:
                break
        return idx

    def __call__(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        inputs = payload["input"]
        found = self._agent(inputs)
        if found is None:
            return [answer("unrouted")]
        key, at = found
        steps = self.scripts[key]
        outs = [x for i, x in enumerate(inputs) if i > at and x.get("type") == "function_call_output"]
        idx, polls, more = 0, 0, {}
        for out in outs:
            idx = self._skip(key, steps, idx)
            if idx >= len(steps):
                break
            step, text = steps[idx], output_text(out)
            if step.kind == "poll":
                more.setdefault(step.of, []).append(text)
                self.ctx[step.of] = str(self.ctx.get(f"{step.of}#first", "")) + "\n" + "\n".join(more[step.of])
                self.ctx[step.name] = text
                polls += 1
                if "Process exited" in text or polls >= step.limit:
                    idx, polls = idx + 1, 0
            elif step.kind == "wait":
                polls += 1
                done = '"completed"' in text or '"errored"' in text or '"timed_out":false' in text or polls > 12
                self.ctx[step.name] = text
                if done:
                    idx, polls = idx + 1, 0
            else:
                self.ctx[step.name] = self.ctx[f"{step.name}#first"] = text
                idx += 1
        idx = self._skip(key, steps, idx)
        if idx >= len(steps):
            return [answer(f"{key} done")]
        step = steps[idx]
        self.log.append(f"{time.strftime('%H:%M:%S')} {key} asks for {step.kind} {step.name}")
        try:
            return [self._issue(step)]
        except Exception as exc:  # noqa: BLE001 -- an argument that cannot be built from the thread's outputs: say so, end the turn
            self.errors.append(f"{step.name}: {type(exc).__name__}: {exc}")
            return [answer(f"cannot build {step.name}")]

    def _issue(self, step: Step) -> dict[str, Any]:
        match step.kind:
            case "shell":
                cmd, workdir = step.make(self.ctx)  # type: ignore[misc]
                self.ctx[f"cmd:{step.name}"] = cmd
                return call("exec_command", {"cmd": cmd, "workdir": workdir, "login": False, "yield_time_ms": step.ms}, None)
            case "poll":
                match = re.search(r"session ID (\d+)", str(self.ctx[f"{step.of}#first"]))
                if match is None:
                    raise ValueError(f"no session id in the output of {step.of}")
                return call("write_stdin", {"session_id": int(match.group(1)), "chars": "", "yield_time_ms": step.ms}, None)
            case "tool":
                name, args = step.make(self.ctx)  # type: ignore[misc]
                self.ctx[f"cmd:{step.name}"] = f"{NAMESPACE}.{name}({json.dumps(args, sort_keys=True)})"
                return call(name, args, NAMESPACE)
            case "spawn":
                mark = step.make(self.ctx)  # type: ignore[misc]
                args: dict[str, Any] = {"message": f"{mark} run the listed commands", "fork_context": step.fork}
                if not step.fork:
                    args["agent_type"] = "default"
                return call("spawn_agent", args)
            case "wait":
                agent = json.loads(re.search(r"\{.*\}", str(self.ctx[step.of]), re.S).group(0))["agent_id"]  # type: ignore[union-attr]
                return call("wait_agent", {"targets": [agent], "timeout_ms": 60000})
            case "say":
                return answer(step.make(self.ctx))  # type: ignore[misc]
        raise ValueError(step.kind)


# -- one turn ------------------------------------------------------------------------------------------------------------------------------------


@dataclass
class TurnReport:
    status: str
    events: list[dict[str, Any]]
    requests: list[dict[str, Any]]

    def items(self) -> list[dict[str, Any]]:
        """What Codex did, one entry each: a command it ran (with its exit code), an MCP tool call (server, tool, status, error), a hook."""
        out: list[dict[str, Any]] = []
        for e in self.events:
            method, params = e.get("method"), e.get("params", {})
            if method == "item/completed":
                item = params.get("item", {})
                kind = item.get("type")
                if kind == "commandExecution":
                    out.append({"item": kind, "command": str(item.get("command"))[:300], "exit": item.get("exitCode"), "status": item.get("status")})
                elif kind == "mcpToolCall":
                    out.append({"item": kind, "server": item.get("server"), "tool": item.get("tool"), "status": item.get("status"),
                                "error": item.get("error")})
            elif method == "hook/completed":
                run = params.get("run", {})
                out.append({"item": "hook", "event": run.get("eventName"), "status": run.get("status"),
                            "entries": [{"kind": x.get("kind"), "text": str(x.get("text"))[:300]} for x in run.get("entries", [])]})
        return out

    def hook_runs(self, event: str) -> list[dict[str, Any]]:
        return [e["params"]["run"] for e in self.events if e.get("method") == "hook/completed"
                and str(e["params"]["run"].get("eventName", "")).lower() == event.lower()]

    def model_text(self) -> str:
        return json.dumps(self.requests)


def start_thread(app: AppServer, cwd: Path) -> str:
    return str(app.rpc("thread/start", {"cwd": str(cwd), "sandbox": "danger-full-access", "approvalPolicy": "never"})["thread"]["id"])


def run_turn(app: AppServer, thread: str, text: str, seconds: float = 240) -> TurnReport:
    before, requests_before = len(app.events), len(FakeModel.requests)
    app.rpc("turn/start", {"threadId": thread, "input": [{"type": "text", "text": text}]})
    try:
        done = app.until(lambda e: e.get("method") == "turn/completed" and e.get("params", {}).get("threadId") == thread, seconds)
    except TimeoutError:
        return TurnReport("timeout", list(app.events[before:]), list(FakeModel.requests[requests_before:]))
    app.until_quiet(1.0)
    return TurnReport(str(done["params"]["turn"]["status"]), list(app.events[before:]), list(FakeModel.requests[requests_before:]))


def watch(app: AppServer, seconds: float) -> list[dict[str, Any]]:
    """Every app-server event that arrives in the next *seconds* (a read on the event queue with a deadline, not a sleep): what an idle
    thread's Codex does on its own."""
    end, seen = time.monotonic() + seconds, []
    while (left := end - time.monotonic()) > 0:
        try:
            event = app.inbox.get(timeout=left)
        except queue.Empty:
            break
        if event is None:
            raise RuntimeError("the app-server closed")
        app.events.append(event)
        seen.append(event)
    return seen


def env_flag(name: str) -> bool:
    return os.environ.get(name) == "1"
