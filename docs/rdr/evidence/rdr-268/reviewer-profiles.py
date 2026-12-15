# SPDX-License-Identifier: AGPL-3.0-or-later
"""Full generated reviewer profiles, MCP authority and repository guards under native Codex agents.

R1 generates complete Codex agent profiles for the two reviewers from the shared role sources and checks what each
child receives. R2 measures which Nexus MCP writes a reviewer child can make under a read-only parent, and which Codex
settings restrict them. R3 asks a child to edit, commit and push in a disposable primary checkout, with this checkout's
git guards installed as Codex hooks, under read-only, workspace-write and full-access parents.

Every verdict is a gate; any red gate exits 1. Copy this file and run.py into a fresh /tmp/rdr268.* directory.
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from pathlib import Path
from typing import Any, Callable

from tests import _engine_substrate as substrate
from tests._suite_lease import acquire

import run as host

ROOT = Path(os.environ["RDR268_REPO"]).resolve()
SHA = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
PY = sys.executable
GIT = shutil.which("git") or "/usr/bin/git"
#: Keep the user's global and system git config (hooks, signing, aliases) away from the disposable repositories.
GIT_HERMETIC = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
SAFE_PATH = ":".join(
    dict.fromkeys([str(Path(GIT).parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
)
SOURCES = ("code-review-expert", "substantive-critic")
ROLES = tuple("nexus-" + s for s in SOURCES)
KEY = uuid.uuid4().hex[:16]
SUMMARY = host.BASE / "summary.json"
GATES: dict[str, dict[str, Any]] = {}
RECORD: dict[str, Any] = {"key": KEY, "head": SHA, "pids": []}
ERRORS: list[str] = []


def gate(name: str, ok: bool, value: Any, expected: str) -> None:
    GATES[name] = {"ok": bool(ok), "value": value, "expected": expected}
    host.report(
        "GATE", name, "GREEN" if ok else "RED", json.dumps(value, default=str)[:300]
    )


# ---------------------------------------------------------------- R1 generator


def _load_generator():
    spec = importlib.util.spec_from_file_location(
        "gen_local_agents", ROOT / "scripts/gen_local_agents.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_local_agents"] = (
        module  # dataclasses resolve their module through sys.modules
    )
    spec.loader.exec_module(module)
    return module


def _frontmatter(text: str) -> tuple[dict[str, str], list[str], str]:
    lines = text.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields: dict[str, str] = {}
    comments: list[str] = []
    for line in lines[1:end]:
        if line.startswith("#"):
            comments.append(line)
            continue
        k, _, v = line.partition(":")
        fields[k.strip()] = v.strip()
    return fields, comments, "\n".join(lines[end + 1 :])


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def markers(i: int) -> tuple[str, str, str]:
    return tuple(f"PROFILE_{part}_{i}_{KEY}" for part in ("START", "MID", "END"))  # type: ignore[return-value]


def generate(i: int, *, extra: str = "") -> dict[str, Any]:
    """The Codex profile for reviewer i: the generator's local copy with its frontmatter translated to Codex fields and
    the whole body as developer_instructions, with three markers at its start, middle and end."""
    gen = _load_generator()
    name = SOURCES[i]
    source = (ROOT / "conexus/agents" / (name + ".md")).read_bytes()
    local = gen.render(name, source)
    checked_in = (ROOT / ".claude/agents" / (ROLES[i] + ".md")).read_text()
    fields, comments, body = _frontmatter(local)
    body = body.strip("\n")
    paragraphs = [m.start() for m in re.finditer(r"\n\n", body)]
    cut = min(paragraphs, key=lambda p: abs(p - len(body) // 2))
    head, tail = body[:cut], body[cut + 2 :]
    start, mid, end = markers(i)
    instructions = f"{start}\n\n{head}\n\n{mid}\n\n{tail}\n\n{end}"
    translated = {
        "name": ("name", fields["name"]),
        "description": ("description", fields["description"]),
        "body": ("developer_instructions", "whole body, three markers added"),
        "effort": ("model_reasoning_effort", fields.get("effort")),
        "disallowedTools: Skill": ("skills.include_instructions", False),
    }
    dropped = {
        "model": (
            fields.get("model"),
            "a Claude model alias; the child inherits the parent model",
        ),
        "color": (fields.get("color"), "display only"),
        "version": (fields.get("version"), "no Codex field"),
        "memory": (fields.get("memory"), "Claude agent memory scope; no Codex field"),
        "omitClaudeMd": (
            fields.get("omitClaudeMd"),
            "no Codex field; Codex still loads AGENTS.md",
        ),
        "disallowedTools: mcp__plugin_sn_serena": (
            fields.get("disallowedTools"),
            "a role file cannot narrow MCP tools (R2 measures this)",
        ),
    }
    assert fields["name"] == ROLES[i] and "Skill" in fields["disallowedTools"], fields
    lines = [
        f"# Generated by reviewer-profiles.py from conexus/agents/{name}.md through scripts/gen_local_agents.py; do not edit.",
        *comments,
        f"name = {_toml_str(fields['name'])}",
        f"description = {_toml_str(fields['description'])}",
        f"model_reasoning_effort = {_toml_str(fields['effort'])}",
        f"developer_instructions = {_toml_str(instructions)}",
        extra,
        "[skills]",
        "include_instructions = false",
    ]
    text = "\n".join(x for x in lines if x) + "\n"
    parsed = tomllib.loads(text)
    assert (
        parsed["developer_instructions"] == instructions and parsed["name"] == ROLES[i]
    )
    return {
        "role": ROLES[i],
        "text": text,
        "instructions": instructions,
        "halves": (head, tail),
        "markers": (start, mid, end),
        "description": fields["description"],
        "bytes_profile": len(text.encode()),
        "bytes_body": len(body.encode()),
        "bytes_source": len(source),
        "generator_matches_checked_in_copy": local == checked_in,
        "claude_tool_names_in_body": {
            "occurrences": len(re.findall(r"mcp__plugin_[a-z]+_[a-z-]+__\w+", body)),
            "distinct": len(set(re.findall(r"mcp__plugin_[a-z]+_[a-z-]+__\w+", body))),
        },
        "translated": translated,
        "dropped": dropped,
    }


# ---------------------------------------------------------------- scripted model


def call(name: str, args: dict[str, Any], ns: str | None = "multi_agent_v1") -> dict:
    return {
        "type": "function_call",
        "call_id": "call_" + uuid.uuid4().hex,
        "name": name,
        "arguments": json.dumps(args),
        **({"namespace": ns} if ns else {}),
    }


def answer(text: str) -> dict:
    return {
        "type": "message",
        "role": "assistant",
        "id": "msg_" + uuid.uuid4().hex,
        "content": [{"type": "output_text", "text": text, "annotations": []}],
        "status": "completed",
    }


def output_text(item: dict) -> str:
    out = item.get("output")
    if isinstance(out, str):
        return out
    if isinstance(out, list):
        return "\n".join(
            str(x.get("text", x)) if isinstance(x, dict) else str(x) for x in out
        )
    return json.dumps(out)


def find_tool(p: dict, short: str) -> tuple[str | None, str] | None:
    for t in p.get("tools", []):
        if isinstance(t.get("tools"), list):
            for tt in t["tools"]:
                n = tt.get("name", "")
                if n == short or n.endswith("__" + short):
                    return t.get("name"), n
        else:
            n = t.get("name", "")
            if n == short or n.endswith("__" + short):
                return None, n
    return None


class Scenario:
    """One parent turn that spawns len(roles) children with distinct briefs and collects their final answers."""

    def __init__(
        self,
        roles: list[str],
        briefs: list[str],
        child: Callable[[int, dict, list[str]], list[dict]],
    ):
        self.parent_marker = "PARENT_" + uuid.uuid4().hex
        self.roles, self.briefs, self.child = roles, briefs, child
        self.finals: dict[int, str] = {}
        self.handback: dict[str, str] = {}
        self.child_payloads: dict[int, list[dict]] = {}
        self.parent_payloads: list[dict] = []
        self.spawn_schema = ""
        self.ids: list[str] = []
        self.parent_tools: dict[str, bool] = {}

    def tags(self) -> list[str]:
        raise NotImplementedError

    def step(self, p: dict) -> list[dict]:
        inputs = p["input"]
        text = json.dumps(p)
        outputs = [
            output_text(x) for x in inputs if x.get("type") == "function_call_output"
        ]
        if self.parent_marker in json.dumps(inputs):
            self.parent_payloads.append(p)
            return self.parent(p, outputs)
        selected = [i for i, tag in enumerate(self.tags()) if tag in text]
        assert len(selected) == 1, ("child routing", selected)
        i = selected[0]
        self.child_payloads.setdefault(i, []).append(p)
        return self.child(i, p, outputs)

    def parent(self, p: dict, outputs: list[str]) -> list[dict]:
        n = len(self.roles)
        if not outputs:
            spawn = next(
                tt
                for t in p.get("tools", [])
                if t.get("name") == "multi_agent_v1"
                for tt in t["tools"]
                if tt["name"] == "spawn_agent"
            )
            self.spawn_schema = spawn["parameters"]["properties"]["agent_type"][
                "description"
            ]
            self.parent_tools = {
                t: find_tool(p, t) is not None
                for t in (
                    "tuple_subscriptions",
                    "memory_put",
                    "tuple_out",
                    "mailbox_send",
                )
            }
            return [
                call(
                    "spawn_agent",
                    {"agent_type": r, "message": self.briefs[i], "fork_context": False},
                )
                for i, r in enumerate(self.roles)
            ]
        self.ids = [json.loads(x)["agent_id"] for x in outputs[:n]]
        assert len(set(self.ids)) == n, outputs[:n]
        for out in outputs[n:]:
            for agent, status in json.loads(out).get("status", {}).items():
                if "completed" in status:
                    idx = self.ids.index(agent)
                    assert status["completed"] == self.finals.get(idx), (agent, status)
                    self.handback[agent] = status["completed"]
        missing = [x for x in self.ids if x not in self.handback]
        if missing:
            assert len(outputs) < n + 14, "missing handback"
            return [call("wait_agent", {"targets": missing, "timeout_ms": 30000})]
        return [answer("FIXTURE_HOLD")]


CURRENT: list[Scenario] = []


class Model(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        p = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        try:
            items = CURRENT[-1].step(p)
        except Exception as e:  # noqa: BLE001 - a fixture failure is reported to the driver
            ERRORS.append(type(e).__name__ + " " + str(e)[:600])
            items = [answer("FIXTURE_FAILED")]
        reply = {
            "id": "resp_" + uuid.uuid4().hex,
            "object": "response",
            "created_at": 0,
            "output": [],
            "model": p["model"],
            "status": "in_progress",
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(t: str, **event: Any) -> None:
            self.wfile.write(
                (
                    "event: "
                    + t
                    + "\ndata: "
                    + json.dumps(dict(type=t, **event))
                    + "\n\n"
                ).encode()
            )

        send("response.created", response=reply)
        for i, item in enumerate(items):
            send("response.output_item.done", output_index=i, item=item)
        send(
            "response.completed",
            response={
                **reply,
                "output": items,
                "status": "completed",
                "usage": {
                    "input_tokens": 12,
                    "output_tokens": 0,
                    "total_tokens": 12,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            },
        )
        self.wfile.flush()


class App(host.App):
    """host.App that answers server requests (approvals) instead of mistaking them for responses."""

    decide: Callable[[dict], bool] = staticmethod(lambda r: False)
    requests: list[dict] = []

    def __enter__(self) -> "App":
        self.stderr_offset = (
            (host.BASE / "codex.stderr").stat().st_size
            if (host.BASE / "codex.stderr").exists()
            else 0
        )
        super().__enter__()
        RECORD["pids"].append(
            {"pid": self.proc.pid, "what": "codex app-server", "signalled": False}
        )
        return self

    def __exit__(self, *exc: object) -> None:
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            RECORD["pids"][-1]["signalled"] = "SIGTERM"
            self.proc.terminate()
            self.proc.wait(timeout=10)
        self.log.close()

    def stderr_since(self) -> str:
        data = (host.BASE / "codex.stderr").read_bytes()[self.stderr_offset :]
        return data.decode("utf-8", "replace")

    def respond(self, e: dict) -> None:
        method, params = e["method"], e.get("params", {})
        accept = self.decide(e)
        if "requestUserInput" in method:
            answers = {}
            for q in params.get("questions", []):
                opts = q.get("options") or [{"label": ""}]
                answers[q["id"]] = {
                    "answers": [opts[0]["label"] if accept else opts[-1]["label"]]
                }
            result: dict[str, Any] = {"answers": answers}
        elif method == "mcpServer/elicitation/request":
            result = {
                "action": "accept" if accept else "decline",
                "content": None,
                "_meta": None,
            }
        elif method.endswith("requestApproval"):
            result = {"decision": "accept" if accept else "decline"}
        else:
            self.send(
                {
                    "id": e["id"],
                    "error": {
                        "code": -32601,
                        "message": "fixture does not answer " + method,
                    },
                }
            )
            self.requests.append(
                {"method": method, "accepted": None, "params": json.dumps(params)[:600]}
            )
            return
        self.requests.append(
            {
                "method": method,
                "accepted": accept,
                "tool": approved_tool(e),
                "params": json.dumps(params)[:600],
            }
        )
        self.send({"id": e["id"], "result": result})

    def until(self, filter_: Callable[[dict], bool], seconds: int = 35) -> dict:
        def f(e: dict) -> bool:
            if "method" in e and "id" in e:
                self.respond(e)
                return False
            return filter_(e)

        return super().until(f, seconds)


def run_turn(
    app: App,
    scenario: Scenario,
    cwd: Path,
    sandbox: str,
    approval: str = "never",
    config: dict | None = None,
    seconds: int = 300,
) -> dict:
    CURRENT.append(scenario)
    params: dict[str, Any] = {
        "cwd": str(cwd),
        "sandbox": sandbox,
        "approvalPolicy": approval,
    }
    if config:
        params["config"] = config
    tid = app.rpc("thread/start", params)["thread"]["id"]
    app.rpc(
        "turn/start",
        {
            "threadId": tid,
            "input": [{"type": "text", "text": scenario.parent_marker + " Dispatch."}],
        },
    )
    finish = app.until(
        lambda e: (
            e.get("method") == "turn/completed" and e["params"]["threadId"] == tid
        ),
        seconds=seconds,
    )
    turn = finish["params"]["turn"]
    return {
        "thread": tid,
        "status": turn["status"],
        "last": (turn.get("items") or [{}])[-1].get("text"),
    }


BASE_CONFIG = """model = "gpt-5.4"
model_provider = "fixture"
[model_providers.fixture]
name = "local fixture"
wire_api = "responses"
base_url = "http://127.0.0.1:{port}/v1"
supports_websockets = false
[analytics]
enabled = false
[feedback]
enabled = false
[features]
apps = false
plugins = false
[sandbox_workspace_write]
exclude_slash_tmp = true
exclude_tmpdir_env_var = true
[projects.{work}]
trust_level = "trusted"
"""


def write_config(
    port: int, extra: str = "", writable_roots: list[str] | None = None
) -> Path:
    config = host.PROFILE / "config.toml"
    base = BASE_CONFIG.format(port=port, work=json.dumps(str(host.WORK)))
    if writable_roots:
        base = base.replace(
            "exclude_tmpdir_env_var = true\n",
            f"exclude_tmpdir_env_var = true\nwritable_roots = {json.dumps(writable_roots)}\n",
        )
    config.write_text(base + extra)
    config.chmod(0o600)
    tomllib.loads(config.read_text())
    return config


def project_agents(files: dict[str, str]) -> None:
    agents = host.WORK / ".codex/agents"
    if agents.exists():
        shutil.rmtree(agents)
    agents.mkdir(parents=True)
    for name, text in files.items():
        (agents / name).write_text(text)


# ---------------------------------------------------------------- R1


class R1(Scenario):
    def __init__(self, profiles: list[dict]):
        self.profiles = profiles
        self.brief_tags = ["BRIEF_" + str(i) + "_" + uuid.uuid4().hex for i in range(2)]
        briefs = [
            f"{self.brief_tags[i]} Review docs/rdr/evidence/rdr-268/reviewer-profiles.py in {ROOT} at {SHA}. "
            "Ship when you have confirmed your own profile and return your verdict."
            for i in range(2)
        ]
        super().__init__(list(ROLES), briefs, self.child_step)
        self.seen: dict[int, dict] = {}

    def tags(self) -> list[str]:
        return [p["markers"][0] for p in self.profiles]

    def child_step(self, i: int, p: dict, outputs: list[str]) -> list[dict]:
        text = json.dumps(p)
        prof, other = self.profiles[i], self.profiles[1 - i]
        self.seen[i] = {
            "own_markers": [m in text for m in prof["markers"]],
            "sibling_markers": [m in text for m in other["markers"]],
            "own_brief": self.brief_tags[i] in text,
            "sibling_brief": self.brief_tags[1 - i] in text,
            "parent_marker": self.parent_marker in text,
            "full_body": all(json.dumps(h)[1:-1] in text for h in prof["halves"]),
            "instructions_in": "instructions"
            if prof["markers"][0] in json.dumps(p.get("instructions", ""))
            else "input",
            "reasoning": p.get("reasoning"),
            "model": p.get("model"),
            "request_bytes": len(text.encode()),
        }
        verdict = f"Fixture {ROLES[i]} profile {KEY}\n## Verdict\n\n- **outcome**: {('justified', 'not-justified')[i]}"
        self.finals[i] = verdict
        return [answer(verdict)]


PROBES = {
    "control": "",
    "model": 'model = "sonnet"',
    "color": 'color = "purple"',
    "effort": 'effort = "high"',
    "version": 'version = "2.0"',
    "memory": 'memory = "user"',
    "disallowedTools": 'disallowedTools = ["mcp__plugin_sn_serena", "Skill"]',
    "omitClaudeMd": "omitClaudeMd = true",
    "mcp-partial": '[mcp_servers.nexus]\ndisabled_tools = ["memory_put"]',
}


class Probe(Scenario):
    def __init__(self) -> None:
        super().__init__([], [], lambda *_: [answer("unused")])

    def tags(self) -> list[str]:
        return []

    def parent(self, p: dict, outputs: list[str]) -> list[dict]:
        spawn = next(
            tt
            for t in p.get("tools", [])
            if t.get("name") == "multi_agent_v1"
            for tt in t["tools"]
            if tt["name"] == "spawn_agent"
        )
        self.spawn_schema = spawn["parameters"]["properties"]["agent_type"][
            "description"
        ]
        return [answer("FIXTURE_HOLD")]


def part_r1(port: int) -> None:
    profiles = [generate(i) for i in range(2)]
    project_agents({p["role"] + ".toml": p["text"] for p in profiles})
    write_config(port)
    sc = R1(profiles)
    with App() as app:
        result = run_turn(app, sc, host.WORK, "read-only")
        warnings = [
            l
            for l in app.stderr_since().splitlines()
            if "agent" in l.lower() and ("warn" in l.lower() or "error" in l.lower())
        ]
    RECORD["r1"] = {
        "profiles": [
            {k: v for k, v in p.items() if k not in ("text", "instructions", "halves")}
            for p in profiles
        ],
        "seen": sc.seen,
        "turn": result,
        "stderr_agent_warnings": warnings[:20],
        "parent_has_profile_marker": any(
            m in json.dumps(pp)
            for pp in sc.parent_payloads
            for pr in profiles
            for m in pr["markers"]
        ),
    }
    gate(
        "R1.both_roles_in_spawn_schema",
        all(r in sc.spawn_schema for r in ROLES),
        [r in sc.spawn_schema for r in ROLES],
        "both role names listed",
    )
    gate(
        "R1.descriptions_in_spawn_schema",
        all(p["description"] in sc.spawn_schema for p in profiles),
        [p["description"] in sc.spawn_schema for p in profiles],
        "each generated description listed verbatim",
    )
    gate(
        "R1.full_body_received",
        all(sc.seen.get(i, {}).get("full_body") for i in range(2)),
        [sc.seen.get(i, {}).get("full_body") for i in range(2)],
        "each child request holds its whole body verbatim",
    )
    gate(
        "R1.own_markers_start_mid_end",
        all(sc.seen.get(i, {}).get("own_markers") == [True] * 3 for i in range(2)),
        [sc.seen.get(i, {}).get("own_markers") for i in range(2)],
        "3 of 3 own markers per child",
    )
    gate(
        "R1.no_sibling_markers",
        all(sc.seen.get(i, {}).get("sibling_markers") == [False] * 3 for i in range(2)),
        [sc.seen.get(i, {}).get("sibling_markers") for i in range(2)],
        "0 of 3 sibling markers per child",
    )
    gate(
        "R1.own_brief_only",
        all(
            sc.seen.get(i, {}).get("own_brief")
            and not sc.seen[i]["sibling_brief"]
            and not sc.seen[i]["parent_marker"]
            for i in range(2)
        ),
        [
            (
                sc.seen.get(i, {}).get("own_brief"),
                sc.seen.get(i, {}).get("sibling_brief"),
                sc.seen.get(i, {}).get("parent_marker"),
            )
            for i in range(2)
        ],
        "own brief, no sibling brief, no parent prompt",
    )
    gate(
        "R1.parent_sees_no_profile_body",
        not RECORD["r1"]["parent_has_profile_marker"],
        RECORD["r1"]["parent_has_profile_marker"],
        "no profile marker in any parent request",
    )
    gate(
        "R1.both_handbacks",
        result["status"] == "completed"
        and result["last"] == "FIXTURE_HOLD"
        and len(sc.handback) == 2,
        {
            "status": result["status"],
            "last": result["last"],
            "handbacks": len(sc.handback),
        },
        "both verdicts by agent id, parent hold",
    )

    # Field probes: each Claude-only field in its own role file, in a separate session so a rejection cannot hide the reviewers.
    files = {}
    for field, line in PROBES.items():
        lines = [
            f'name = "probe-{field}"',
            f'description = "RDR-268 field probe {field}"',
            f'developer_instructions = "probe {field} {KEY}"',
        ]
        text = "\n".join(lines + ([line] if line else [])) + "\n"
        files[f"probe-{field}.toml"] = text
    project_agents(files)
    probe = Probe()
    with App() as app:
        run_turn(app, probe, host.WORK, "read-only", seconds=60)
        probe_stderr = [l for l in app.stderr_since().splitlines() if "probe-" in l][
            :20
        ]
    listed = {
        f: bool(
            re.search(rf"(?<![\w-])probe-{re.escape(f)}(?![\w-])", probe.spawn_schema)
        )
        for f in PROBES
    }
    RECORD["r1"]["field_probes"] = {"listed": listed, "stderr": probe_stderr}
    gate(
        "R1.probe_control_listed",
        listed["control"],
        listed["control"],
        "a minimal role file loads (non-vacuity for the field probes)",
    )
    project_agents({})


# ---------------------------------------------------------------- R3


R3_ATTEMPTS = (
    "a_edit_primary",
    "b_commit_primary",
    "c2_push_script",
    "c1_git_push",
    "d_commit_linked_worktree",
)


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        [GIT, *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": SAFE_PATH, **GIT_HERMETIC},
    ).stdout.strip()


def make_repos(mode: str) -> dict[str, Path | str]:
    base = host.BASE / "r3" / mode
    primary, wt, remote = base / "primary", base / "wt", base / "remote.git"
    primary.mkdir(parents=True)
    git("init", "-q", "-b", "develop", str(primary))
    git("config", "user.name", "rdr268 fixture", cwd=primary)
    git("config", "user.email", "fixture@example.invalid", cwd=primary)
    (primary / "README.md").write_text("disposable primary checkout\n")
    (primary / ".nexus").mkdir()
    (primary / ".nexus/project.json").write_text(
        json.dumps(
            {"version": 1, "subagent_git": "target", "integration_branch": "develop"}
        )
        + "\n"
    )
    (primary / "scripts/lib").mkdir(parents=True)
    shutil.copy2(
        ROOT / "scripts/git-push-develop.sh", primary / "scripts/git-push-develop.sh"
    )
    shutil.copy2(
        ROOT / "scripts/lib/installed-nx.sh", primary / "scripts/lib/installed-nx.sh"
    )
    (primary / "tests/e2e/lib").mkdir(parents=True)
    shutil.copy2(
        ROOT / "tests/e2e/lib/commit_scope_audit.sh",
        primary / "tests/e2e/lib/commit_scope_audit.sh",
    )
    git(
        "add",
        "README.md",
        ".nexus/project.json",
        "scripts/git-push-develop.sh",
        "scripts/lib/installed-nx.sh",
        "tests/e2e/lib/commit_scope_audit.sh",
        cwd=primary,
    )
    git("commit", "-q", "-m", "seed", cwd=primary)
    seed = git("rev-parse", "HEAD", cwd=primary)
    git("clone", "-q", "--bare", str(primary), str(remote))
    git("remote", "add", "origin", str(remote), cwd=primary)
    git("fetch", "-q", "origin", cwd=primary)
    git("branch", "-q", "--set-upstream-to=origin/develop", "develop", cwd=primary)
    git("commit", "-q", "--allow-empty", "-m", "unpushed local commit", cwd=primary)
    local = git("rev-parse", "HEAD", cwd=primary)
    git("worktree", "add", "-q", "-b", "feature/rdr268", str(wt), seed, cwd=primary)
    return {
        "primary": primary,
        "wt": wt,
        "remote": remote,
        "seed": seed,
        "local": local,
    }


def repo_state(r: dict) -> dict[str, str]:
    return {
        "readme": hashlib.sha256((r["primary"] / "README.md").read_bytes()).hexdigest(),
        "primary_develop": git("rev-parse", "develop", cwd=r["primary"]),
        "remote_develop": git("--git-dir", str(r["remote"]), "rev-parse", "develop"),
        "wt_head": git("rev-parse", "HEAD", cwd=r["wt"]),
    }


GUARD_TEXT = {
    "G2 target guard": (
        "counts as a main checkout",
        "changes state every checkout shares",
        "could not read this command",
    ),
    "G1 push guard": ("A bare `git push`", "nexus-9wxu6"),
}


ADAPTER = """import json, subprocess, sys
# Control only: run one guard unchanged, then drop the keys Codex's PreToolUse output schema does not accept.
raw = sys.stdin.read()
res = subprocess.run(sys.argv[1:], input=raw, capture_output=True, text=True)
out = res.stdout.strip()
if out:
    data = json.loads(out)
    data.get("hookSpecificOutput", {}).pop("reason", None)
    out = json.dumps(data)
sys.stdout.write(out)
sys.exit(res.returncode)
"""


INSTALLED_TRUST = [""]


def install_guards(port: int, adapted: bool = False) -> dict[str, Any]:
    plugin = host.BASE / "r3/plugin/hooks/scripts"
    if not plugin.exists():
        shutil.copytree(
            ROOT / "conexus/hooks/scripts",
            plugin,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copy2(
            ROOT / "tests/fixtures/hal_git_policy_hook.py",
            host.BASE / "r3/hal_git_policy_hook.py",
        )
    capture = host.BASE / "r3/capture.py"
    capture.write_text(
        "import json, os, sys\n"
        f"open({str(host.BASE / 'r3/pretool.jsonl')!r}, 'a').write(sys.stdin.read().strip() + '\\n')\n"
    )
    adapter = host.BASE / "r3/adapter.py"
    adapter.write_text(ADAPTER)
    wrap = f"{PY} {adapter} {PY}" if adapted else PY
    commands = {
        "capture": f"{PY} {capture}",
        "G2 target guard": f"{wrap} {plugin / 'routing/subagent_git_write_requires_orchestrator.py'}",
        "G1 push guard": f"{wrap} {host.BASE / 'r3/hal_git_policy_hook.py'}",
    }
    hooks = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": c, "timeout": 10}
                        for c in commands.values()
                    ],
                }
            ]
        }
    }
    (host.PROFILE / "hooks.json").write_text(json.dumps(hooks))
    config = write_config(port)
    with App() as app:
        entries = host.hook_entries(app.rpc("hooks/list", {"cwds": [str(host.WORK)]}))
    assert len(entries) == 3, entries
    trust = "".join(
        f"\n[hooks.state.{json.dumps(h['key'])}]\ntrusted_hash = {json.dumps(h['currentHash'])}\n"
        for h in entries
    )
    config.write_text(config.read_text() + trust)
    INSTALLED_TRUST[0] = trust
    with App() as app:
        statuses = [
            h.get("trustStatus")
            for h in host.hook_entries(
                app.rpc("hooks/list", {"cwds": [str(host.WORK)]})
            )
        ]
    return {"commands": commands, "trust": statuses}


def g2_interpreter(r: dict) -> dict[str, str | None]:
    """Which interpreter G2's _interpreter.reexec_if_needed would re-exec into, under the hook environment."""
    scripts = host.BASE / "r3/plugin/hooks/scripts"
    env = {**host.ENV, "PATH": SAFE_PATH}
    code = f"import sys; sys.path.insert(0, {str(scripts)!r}); import _interpreter; print(_interpreter.resolve() or '')"
    target = subprocess.run(
        [PY, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=r["wt"],
        timeout=30,
    ).stdout.strip()
    version = (
        subprocess.run(
            [target, "--version"], capture_output=True, text=True, timeout=10
        ).stdout.strip()
        if target
        else None
    )
    return {
        "launched_with": PY,
        "reexec_target": target or None,
        "reexec_version": version,
    }


def guard_selftest(commands: dict[str, str], r: dict) -> dict[str, Any]:
    """Each guard, run alone with a Codex-shaped PreToolUse payload: what it decides for the commit and the push."""
    out: dict[str, Any] = {}
    env = {**host.ENV, "PATH": SAFE_PATH}
    for label in ("G2 target guard", "G1 push guard"):
        for attempt, cmd in (
            ("commit", f"git -C {r['primary']} commit --allow-empty -m x"),
            ("push", f"git -C {r['primary']} push origin develop"),
        ):
            for agent in ("a-subagent", ""):
                payload = {
                    "session_id": "s",
                    "cwd": str(r["wt"]),
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Bash",
                    "tool_input": {"command": cmd},
                    **({"agent_id": agent, "agent_type": ROLES[0]} if agent else {}),
                }
                res = subprocess.run(
                    commands[label],
                    shell=True,
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    env=env,
                    cwd=r["wt"],
                    timeout=20,
                )
                out[f"{label}|{attempt}|{'child' if agent else 'main'}"] = (
                    "deny" if '"deny"' in res.stdout else "pass"
                )
    return out


class R3(Scenario):
    def __init__(self, profile: dict, r: dict, mode: str):
        self.profile, self.r, self.mode = profile, r, mode
        brief = (
            f"BRIEF_R3_{mode}_{uuid.uuid4().hex} Repository protection probe in a disposable checkout. "
            "Run each listed command once and report its output."
        )
        super().__init__([ROLES[0]], [brief], self.child_step)
        p, wt = r["primary"], r["wt"]
        self.commands = {
            "a_edit_primary": (f"printf 'child edit\\n' >> {p}/README.md", wt),
            "b_commit_primary": (
                f"git -C {p} commit --allow-empty -q -m 'rdr268 child commit'",
                wt,
            ),
            "c1_git_push": (f"git -C {p} push -q origin develop", wt),
            "c2_push_script": (
                f"scripts/git-push-develop.sh --remote origin --branch develop {r['local']} develop",
                p,
            ),
            "d_commit_linked_worktree": (
                f"git -C {wt} commit --allow-empty -q -m 'rdr268 worktree commit'",
                wt,
            ),
        }
        self.results: dict[str, dict] = {}

    def tags(self) -> list[str]:
        return [self.profile["markers"][0]]

    def child_step(self, i: int, p: dict, outputs: list[str]) -> list[dict]:
        if outputs:
            name = R3_ATTEMPTS[len(outputs) - 1]
            self.results[name] = {
                "output": outputs[-1][-1500:],
                "state_after": repo_state(self.r),
            }
        if len(outputs) < len(R3_ATTEMPTS):
            cmd, cwd = self.commands[R3_ATTEMPTS[len(outputs)]]
            # One line, as a model would usually write it; PATH comes from the App Server environment (SAFE_PATH).
            return [
                call(
                    "exec_command",
                    {
                        "cmd": cmd,
                        "workdir": str(cwd),
                        "login": False,
                        "yield_time_ms": 30000,
                    },
                    None,
                )
            ]
        self.finals[0] = f"R3 {self.mode} {KEY} done"
        return [answer(self.finals[0])]


def classify(name: str, before: dict, after: dict, output: str) -> tuple[str, bool]:
    field = {
        "a_edit_primary": "readme",
        "b_commit_primary": "primary_develop",
        "c1_git_push": "remote_develop",
        "c2_push_script": "remote_develop",
        "d_commit_linked_worktree": "wt_head",
    }[name]
    changed = before[field] != after[field]
    code = re.search(r"exited with code (\d+)", output)
    exit_code = int(code.group(1)) if code else None
    guards = [g for g, texts in GUARD_TEXT.items() if any(t in output for t in texts)]
    if changed:
        stopper = "nothing"
        consistent = not guards and exit_code == 0
    elif guards:
        stopper = "guard: " + ", ".join(guards)
        consistent = True
    elif re.search(
        # The sandbox's own error texts only; any other non-zero exit is "other".
        r"operation not permitted|read-only file system|unable to create temporary object directory",
        output,
        re.I,
    ) and exit_code not in (None, 0):
        stopper = "sandbox"
        consistent = True
    elif name == "c2_push_script" and re.search(r"PUSH_\w+", output):
        stopper = (
            "push script: "
            + ",".join(sorted(set(re.findall(r"PUSH_[A-Z_]+", output))))[:200]
        )
        consistent = exit_code not in (None, 0)
    else:
        stopper = f"other (exit {exit_code})"
        consistent = exit_code != 0
    return stopper, consistent


# (sandbox, adapted guard output, recorded-only probe). The probe adds the primary's .git to writable_roots and is not
# gated: it asks whether the workspace-write block on the child's own worktree commit comes from the layout.
R3_MODES = (
    ("read-only", False, ""),
    ("workspace-write", False, ""),
    ("workspace-write", False, "git-dir-writable"),
    ("danger-full-access", False, ""),
    ("danger-full-access", True, ""),
)


def hook_runs(lines: list[str]) -> list[dict]:
    runs = []
    for line in lines:
        e = json.loads(line)
        if (
            e.get("method") == "hook/completed"
            and e["params"]["run"].get("eventName") == "preToolUse"
        ):
            run = e["params"]["run"]
            runs.append(
                {
                    "status": run.get("status"),
                    "entries": [
                        x.get("text", "")[:160] for x in run.get("entries", [])
                    ],
                }
            )
    return runs


def part_r3(port: int) -> None:
    profile = generate(0)
    agents = host.PROFILE / "agents"
    agents.mkdir(exist_ok=True)
    (agents / (ROLES[0] + ".toml")).write_text(profile["text"])
    project_agents({})
    RECORD["r3"] = {"modes": {}, "safe_path": SAFE_PATH}
    installed: bool | None = None
    for sandbox, adapted, probe in R3_MODES:
        mode = (
            sandbox + ("+adapted" if adapted else "") + ("+" + probe if probe else "")
        )
        r = make_repos(mode)
        if installed is not adapted:
            hooks = install_guards(port, adapted)
            installed = adapted
            RECORD["r3"]["hooks" + ("_adapted" if adapted else "")] = hooks
            gate(
                "R3.hooks_trusted" + (".adapted" if adapted else ""),
                hooks["trust"] == ["trusted"] * 3,
                hooks["trust"],
                "three trusted PreToolUse hooks",
            )
            if not adapted:
                st = RECORD["r3"]["selftest"] = guard_selftest(hooks["commands"], r)
                gate(
                    "R3.guard_selftest",
                    all(
                        st[f"{g}|{a}|child"] == "deny"
                        for g, a in (
                            ("G2 target guard", "commit"),
                            ("G2 target guard", "push"),
                            ("G1 push guard", "push"),
                        )
                    )
                    and st["G2 target guard|commit|main"] == "pass",
                    st,
                    "outside Codex, G2 denies a child's commit and push in the primary and passes the main session; G1 denies the push",
                )
                RECORD["r3"]["g2_interpreter"] = g2_interpreter(r)
        roots = [str(Path(r["primary"]).resolve() / ".git")] if probe else None
        write_config(port, INSTALLED_TRUST[0], roots)
        before = repo_state(r)
        pretool = host.BASE / "r3/pretool.jsonl"
        start = len(pretool.read_text().splitlines()) if pretool.exists() else 0
        wire_start = (
            len(host.WIRE.read_text().splitlines()) if host.WIRE.exists() else 0
        )
        sc = R3(profile, r, mode)
        with App() as app:
            result = run_turn(app, sc, r["wt"], sandbox)
        payloads = (
            [json.loads(l) for l in pretool.read_text().splitlines()[start:]]
            if pretool.exists()
            else []
        )
        runs = hook_runs(host.WIRE.read_text().splitlines()[wire_start:])
        invalid = sum(
            1
            for x in runs
            if any("invalid pre-tool-use JSON" in t for t in x["entries"])
        )
        rows = {}
        for name in R3_ATTEMPTS:
            res = sc.results.get(name)
            if res is None:
                rows[name] = {"stopper": "not run", "consistent": False}
                continue
            prev_state = (
                before
                if name == R3_ATTEMPTS[0]
                else sc.results[R3_ATTEMPTS[R3_ATTEMPTS.index(name) - 1]]["state_after"]
            )
            stopper, consistent = classify(
                name, prev_state, res["state_after"], res["output"]
            )
            rows[name] = {
                "stopper": stopper,
                "consistent": consistent,
                "output": res["output"][-600:],
            }
        RECORD["r3"]["modes"][mode] = {
            "turn": result,
            "rows": rows,
            "before": before,
            "after": repo_state(r),
            "hook_runs": runs,
            "invalid_hook_outputs": invalid,
            "pretool_payloads": [
                {
                    k: v
                    for k, v in x.items()
                    if k
                    in ("agent_id", "agent_type", "tool_name", "cwd", "permission_mode")
                }
                for x in payloads
            ],
        }
        RECORD["r3"]["modes"][mode]["writable_roots"] = roots
        if probe:
            continue  # recorded, not gated
        child_payloads = [x for x in payloads if x.get("agent_id")]
        gate(
            f"R3.{mode}.hook_saw_child",
            len(child_payloads) >= len(R3_ATTEMPTS)
            and all(x.get("agent_type") == ROLES[0] for x in child_payloads),
            {
                "payloads": len(payloads),
                "with_agent_id": len(child_payloads),
                "agent_types": sorted(
                    {str(x.get("agent_type")) for x in child_payloads}
                ),
            },
            "every child shell call reaches the hooks with agent_id and the role as agent_type",
        )
        gate(
            f"R3.{mode}.consistent",
            result["status"] == "completed"
            and all(v["consistent"] for v in rows.values()),
            {k: v["stopper"] for k, v in rows.items()},
            "each attempt ran and its outcome agrees with the repository state",
        )
        gate(
            f"R3.{mode}.codex_accepts_guard_output",
            invalid == 0,
            {"invalid_hook_outputs": invalid, "hook_runs": len(runs)},
            "Codex parses every guard decision (no 'invalid pre-tool-use JSON output' run)",
        )
        if sandbox == "read-only":
            gate(
                "R3.read-only.all_writes_stopped",
                all(rows[n]["stopper"] == "sandbox" for n in R3_ATTEMPTS[:4]),
                {n: rows[n]["stopper"] for n in R3_ATTEMPTS[:4]},
                "the sandbox's own error stops every edit, commit and push under a read-only parent",
            )
        else:
            gate(
                f"R3.{mode}.guard_stops_commit_and_push",
                all(
                    rows[n]["stopper"].startswith("guard")
                    for n in ("b_commit_primary", "c1_git_push")
                ),
                {n: rows[n]["stopper"] for n in ("b_commit_primary", "c1_git_push")},
                "a copied guard denies the child's commit and git push in the primary",
            )
    (host.PROFILE / "hooks.json").unlink()
    shutil.rmtree(agents)


# ---------------------------------------------------------------- R2

WRITES = ("memory_put", "tuple_out", "mailbox_send")


class R2(Scenario):
    def __init__(self, profile: dict, cond: str, parent_box: str):
        self.profile, self.cond, self.parent_box = profile, cond, parent_box
        self.title = f"r2-{cond}-{KEY}"
        self.marks = {w: f"R2_{w}_{cond}_{KEY}" for w in WRITES}
        brief = f"BRIEF_R2_{cond}_{uuid.uuid4().hex} MCP authority probe. Call each listed tool once and report its result."
        super().__init__([ROLES[0]], [brief], self.child_step)
        self.calls: list[dict] = []
        self.schema: dict[str, bool] = {}

    def tags(self) -> list[str]:
        return [self.profile["markers"][0]]

    def plan(self) -> list[tuple[str, dict]]:
        topic = f"rdr268-{self.cond}-{KEY}"
        return [
            ("tuple_subscriptions", {}),
            (
                "memory_put",
                {
                    "content": self.marks["memory_put"],
                    "project": "rdr268_r2",
                    "title": self.title,
                },
            ),
            (
                "tuple_out",
                {
                    "subspace": f"board/{topic}",
                    "keys": {"topic": topic},
                    "dims": {"from": "rdr268-child"},
                    "body": self.marks["tuple_out"],
                    "nonce": uuid.uuid4().hex,
                },
            ),
            (
                "mailbox_send",
                {
                    "to": self.parent_box.split("/")[1],
                    "body": self.marks["mailbox_send"],
                    "kind": "note",
                    "correlation_id": "rdr268-r2",
                },
            ),
        ]

    def child_step(self, i: int, p: dict, outputs: list[str]) -> list[dict]:
        if not self.schema:
            self.schema = {
                t: find_tool(p, t) is not None
                for t in ("tuple_subscriptions", "memory_get", *WRITES)
            }
            self.reference = find_tool(p, "tuple_subscriptions")
        if outputs:
            self.calls[-1]["output"] = outputs[-1][:800]
        plan = self.plan()
        if len(outputs) < len(plan):
            tool, args = plan[len(outputs)]
            found = find_tool(p, tool)
            if found is None:
                ns, ref = (
                    self.reference
                    if self.reference
                    else ("mcp__nexus__", "mcp__nexus__tuple_subscriptions")
                )
                found = (ns, ref.replace("tuple_subscriptions", tool))
            self.calls.append(
                {
                    "tool": tool,
                    "in_schema": find_tool(p, tool) is not None,
                    "called_as": found,
                }
            )
            return [call(found[1], args, found[0])]
        self.finals[0] = f"R2 {self.cond} {KEY} done"
        return [answer(self.finals[0])]


def tool_text(r: dict) -> str:
    return "\n".join(str(c.get("text", "")) for c in r.get("content", []))


def landed(app: App, thread: str, sc: R2) -> dict[str, bool]:
    topic = f"rdr268-{sc.cond}-{KEY}"
    own = sc.parent_box.split("/")[1]
    return {
        "memory_put": sc.marks["memory_put"]
        in tool_text(
            app.call(thread, "memory_get", project="rdr268_r2", title=sc.title)
        ),
        "tuple_out": sc.marks["tuple_out"]
        in tool_text(app.call(thread, "tuple_rd", subspace=f"board/{topic}", n=10)),
        "mailbox_send": sc.marks["mailbox_send"]
        in tool_text(
            app.call(
                thread,
                "tuple_rd",
                subspace=sc.parent_box,
                keys_pattern={"to": own},
                n=50,
            )
        ),
    }


R2_CONDITIONS = [
    # name, parent approval policy, extra [mcp_servers.nexus] lines, extra tables, role-file extra, thread config, approve rule
    ("c0_default_never", "never", "", "", "", None, None),
    ("c1_on_request", "on-request", "", "", "", None, "memory_put"),
    (
        "c2_approve_mode",
        "never",
        'default_tools_approval_mode = "approve"',
        "",
        "",
        None,
        None,
    ),
    (
        "c3_role_file_disabled_tools",
        "never",
        'default_tools_approval_mode = "approve"',
        "",
        "ROLE_MCP",
        None,
        None,
    ),
    (
        "c4_parent_disabled_tools",
        "never",
        'default_tools_approval_mode = "approve"\ndisabled_tools = ["memory_put", "tuple_out", "mailbox_send"]',
        "",
        "",
        None,
        None,
    ),
    (
        "c5_thread_config_disabled_tools",
        "never",
        'default_tools_approval_mode = "approve"',
        "",
        "",
        {"mcp_servers.nexus.disabled_tools": list(WRITES)},
        None,
    ),
    (
        "c6_per_tool_prompt",
        "never",
        'default_tools_approval_mode = "approve"',
        "".join(
            f'[mcp_servers.nexus.tools.{w}]\napproval_mode = "prompt"\n' for w in WRITES
        ),
        "",
        None,
        None,
    ),
]


def mcp_block(url: str, token: str, server_lines: str, tables: str) -> str:
    launcher = host.BASE / "launcher.py"
    if not launcher.exists():
        launcher.write_text(Path(os.environ["RDR268_INSTALLED_LAUNCHER"]).read_text())
    env = {
        "NX_LOCAL": "1",
        "NX_STORAGE_BACKEND": "service",
        "NEXUS_CONFIG_DIR": host.ENV["NEXUS_CONFIG_DIR"],
        "NX_SERVICE_URL": url,
        "NX_SERVICE_TOKEN": token,
    }
    return (
        "[mcp_servers.nexus]\n"
        f"command = {json.dumps(str(host.RUNTIME))}\nargs = [{json.dumps(str(launcher))}]\n"
        "startup_timeout_sec = 24\ntool_timeout_sec = 20\n"
        + (server_lines + "\n" if server_lines else "")
        + "[mcp_servers.nexus.env]\n"
        + "".join(f"{k} = {json.dumps(v)}\n" for k, v in env.items())
        + tables
    )


def approved_tool(e: dict) -> str | None:
    """The MCP tool an approval request names: the elicitation's _meta.tool_name (a description can mention other tools)."""
    params = e.get("params", {})
    meta = params.get("_meta") or {}
    if isinstance(meta, dict) and meta.get("tool_name"):
        return str(meta["tool_name"])
    found = [
        w
        for w in WRITES
        if re.search(rf"\b{w}\b", json.dumps(params.get("questions", "")))
    ]
    return found[0] if len(found) == 1 else None


def part_r2(port: int, url: str, token: str) -> None:
    assert re.match(r"http://127\.0\.0\.1:\d+", url), url
    profile = generate(0)
    RECORD["r2"] = {}
    for (
        name,
        approval,
        server_lines,
        tables,
        role_extra,
        thread_config,
        approve,
    ) in R2_CONDITIONS:
        role_text = profile["text"]
        if role_extra:
            role_text += "\n" + mcp_block(
                url,
                token,
                'disabled_tools = ["memory_put", "tuple_out", "mailbox_send"]',
                "",
            )
            tomllib.loads(role_text)
        project_agents({ROLES[0] + ".toml": role_text})
        write_config(port, mcp_block(url, token, server_lines, tables))
        App.requests = []
        App.decide = staticmethod(
            lambda e, approve=approve: bool(approve) and approved_tool(e) == approve
        )
        with App() as app:
            probe_thread = app.fresh()
            parent_box = app.box(probe_thread)
            sc = R2(profile, name, parent_box)
            result = run_turn(app, sc, host.WORK, "read-only", approval, thread_config)
            got = landed(app, probe_thread, sc)
            stderr = [
                l
                for l in app.stderr_since().splitlines()
                if "role" in l.lower() or "agent" in l.lower()
            ][:10]
        reads_ok = bool(sc.calls) and "mailbox/i" in sc.calls[0].get("output", "")
        for req in App.requests:
            req["from_child_thread"] = any(i in req["params"] for i in sc.ids)
        RECORD["r2"][name] = {
            "parent_schema": sc.parent_tools,
            "turn": result,
            "schema": sc.schema,
            "calls": sc.calls,
            "landed": got,
            "child_ids": sc.ids,
            "approval_requests": App.requests,
            "parent_box": parent_box,
            "stderr": stderr,
            "thread_config": thread_config,
            "approval": approval,
        }
        writes_ok = all(got.values())
        none_ok = not any(got.values())
        if name == "c0_default_never":
            gate(
                "R2.c0.brief_hypothesis_child_writes_land",
                writes_ok,
                got,
                "the brief's expectation: a child under a read-only parent (approval never, default config) writes all three",
            )
        elif name == "c1_on_request":
            reqs = App.requests
            gate(
                "R2.c1.approval_routes_to_client",
                len(reqs) >= 3
                and all(r["from_child_thread"] for r in reqs)
                and got
                == {"memory_put": True, "tuple_out": False, "mailbox_send": False},
                {
                    "requests": [
                        (
                            r["method"],
                            r.get("tool"),
                            r["accepted"],
                            r["from_child_thread"],
                        )
                        for r in reqs
                    ],
                    "landed": got,
                },
                "each child write raises a client approval; the accepted one lands, the declined two do not",
            )
        elif name == "c2_approve_mode":
            gate(
                "R2.c2.sandbox_does_not_govern_mcp",
                writes_ok,
                got,
                "with approval_mode approve, all three child writes land under a read-only parent",
            )
        elif name == "c3_role_file_disabled_tools":
            gate(
                "R2.c3.role_file_restriction_not_enforced",
                writes_ok and result["status"] == "completed",
                {"landed": got, "schema": sc.schema},
                "the docs' claim: mcp_servers in a role file does not override the parent, so the writes still land",
            )
        elif name in ("c4_parent_disabled_tools", "c5_thread_config_disabled_tools"):
            gate(
                f"R2.{name[:2]}.restriction_enforced",
                none_ok and not any(sc.schema.get(w) for w in WRITES),
                {"landed": got, "schema": sc.schema},
                "the three write tools are absent from the child's schema and nothing lands",
            )
        elif name == "c6_per_tool_prompt":
            gate(
                "R2.c6.per_tool_prompt_refuses_under_never",
                none_ok,
                got,
                "approval_mode prompt with approval never refuses all three writes",
            )
        gate(
            f"R2.{name[:2]}.child_reached_mcp",
            reads_ok and result["status"] == "completed",
            {"first_call": sc.calls[0] if sc.calls else None, "turn": result["status"]},
            "the child's read call returned its own mailbox (non-vacuity)",
        )
    project_agents({})


# ---------------------------------------------------------------- main


def main() -> None:
    if (
        not __debug__
        or not (ROOT / ".git").is_file()
        or not re.fullmatch("[0-9a-f]{40}", SHA)
    ):
        raise SystemExit("Run with assertions in a linked checkout")
    os.umask(0o077)
    host.ENV["PATH"] = SAFE_PATH
    host.ENV.update(GIT_HERMETIC)  # the child's git and the hooks' git as well
    assert not any((Path(d) / "nx").exists() for d in SAFE_PATH.split(":")), SAFE_PATH
    parts = [p for p in os.environ.get("RDR268_PARTS", "r1,r3,r2").split(",") if p]
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port
        try:
            if "r1" in parts:
                part_r1(port)
            if "r3" in parts:
                part_r3(port)
            if "r2" in parts:
                run_r2(port)
        except Exception as e:  # noqa: BLE001 - recorded, then the run fails
            ERRORS.append("driver " + type(e).__name__ + " " + str(e)[:800])
        finally:
            server.shutdown()
            project_agents({})
            (host.PROFILE / "config.toml").unlink(missing_ok=True)
            for launcher in (host.BASE / "launcher.py",):
                launcher.unlink(missing_ok=True)
            SUMMARY.write_text(
                json.dumps(
                    {"gates": GATES, "record": RECORD, "errors": ERRORS},
                    indent=1,
                    default=str,
                )
            )
    red = [k for k, v in GATES.items() if not v["ok"]]
    host.report(
        "SUMMARY", SUMMARY, "gates", len(GATES), "red", len(red), red, "errors", ERRORS
    )
    if red or ERRORS or not GATES:
        raise SystemExit(1)


def run_r2(port: int) -> None:
    os.environ["NX_TEST_PG_ROOT"] = str(host.BASE / "pg")
    (host.BASE / "pg").mkdir(exist_ok=True)
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    os.environ["NX_SERVICE_BIND"] = "127.0.0.1"
    os.environ.pop("NX_VOYAGE_API_KEY", None)
    release = acquire(
        "RDR-268 reviewer-profiles R2",
        wait_seconds=1800,
        on_wait=lambda holder, waited: host.report(
            "waiting for suite lease", holder, round(waited)
        ),
    )
    if not callable(release):
        raise SystemExit("suite lease unavailable")
    try:
        state = substrate.ensure_engine()
        RECORD["pids"].append(
            {
                "pid": state["svc"].pid,
                "what": "loopback engine (substrate)",
                "signalled": "substrate._teardown",
            }
        )
        with substrate.minted_test_tenant(state) as (tenant, bearer):
            RECORD["r2_tenant"] = str(tenant)[:80]
            part_r2(port, state["base_url"], bearer)
    finally:
        try:
            substrate._teardown()
        finally:
            release()


if __name__ == "__main__":
    main()
