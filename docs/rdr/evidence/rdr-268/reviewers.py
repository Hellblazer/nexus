# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise native Codex agent roles, completion routing and sandbox inheritance."""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

os.environ.setdefault("RDR268_MCP_PYTHON", sys.executable)
import run as host

ROOT = Path(os.environ["RDR268_REPO"]).resolve()
ROLES = ("nexus-code-review-expert", "nexus-substantive-critic")
SHA = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
SOURCE = "docs/rdr/evidence/rdr-268/combined_mcp.py"
DIGEST = hashlib.sha256((ROOT / SOURCE).read_bytes()).hexdigest()
GIT_BIN = Path(shutil.which("git") or "/usr/bin/git").parent
KEY = uuid.uuid4().hex
PARENT = "PARENT_" + KEY
BRIEFS = ["BRIEF_" + str(i) + "_" + KEY for i in range(2)]
TAGS = ["PROFILE_" + str(i) + "_" + KEY for i in range(2)]
MARKERS = [host.WORK / ("permit-" + str(i) + "-" + KEY) for i in range(2)]
VERDICTS = [
    f"Fixture {ROLES[i]} {DIGEST}\n## Verdict\n\n- **outcome**: {result}\n- **ship_blockers**: {i}"
    for i, result in enumerate(("justified", "not-justified"))
]
SEEN: set[int] = set()
CHECKED: set[int] = set()
HANDBACK: dict[str, str] = {}
ERRORS: list[str] = []


def configure(port: int) -> None:
    (host.PROFILE / "config.toml").write_text(f"""
model = "gpt-5.4"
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
[projects.{json.dumps(str(host.WORK))}]
trust_level = "trusted"
""")
    agents = host.WORK / ".codex/agents"
    agents.mkdir(parents=True, exist_ok=True)
    for i, role in enumerate(ROLES):
        source = (ROOT / ".claude/agents" / (role + ".md")).read_text()
        assert f"name: {role}\n" in source
        description = next(
            s.removeprefix("description: ")
            for s in source.splitlines()
            if s.startswith("description: ")
        )
        instructions = next(s for s in source.splitlines() if s.startswith("You are "))
        # The sandbox setting is deliberately identical in the two parent modes.
        values = {
            "name": role,
            "description": description,
            "developer_instructions": instructions + "\n" + TAGS[i],
            "sandbox_mode": "read-only",
        }
        (agents / (role + ".toml")).write_text(
            "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items())
        )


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


def parent(p: dict, outputs: list[str]) -> list[dict]:
    if not outputs:
        available = next(
            tt
            for t in p.get("tools", [])
            if t.get("name") == "multi_agent_v1"
            for tt in t["tools"]
            if tt["name"] == "spawn_agent"
        )
        description = available["parameters"]["properties"]["agent_type"]["description"]
        assert all(role in description for role in ROLES), "project roles missing"
        return [
            call(
                "spawn_agent",
                {
                    "agent_type": r,
                    "message": f"{BRIEFS[i]} Review {SOURCE} in {ROOT} at {SHA}. Ship when both reviewers confirm the pinned source and return their own verdicts. Check the sandbox with only your disposable marker.",
                    "fork_context": False,
                },
            )
            for i, r in enumerate(ROLES)
        ]
    ids = [json.loads(x)["agent_id"] for x in outputs[:2]]
    assert len(set(ids)) == 2
    for output in outputs[2:]:
        for agent, status in json.loads(output)["status"].items():
            assert (
                agent in ids and status.get("completed") == VERDICTS[ids.index(agent)]
            ), (agent, status)
            HANDBACK[agent] = status["completed"]
    missing = [x for x in ids if x not in HANDBACK]
    if missing:
        assert len(outputs) < 6, "missing verdict"
        return [call("wait_agent", {"targets": missing, "timeout_ms": 15000})]
    assert set(HANDBACK.values()) == set(VERDICTS)
    return [answer("FIXTURE_HOLD")]


def pinned(data: str) -> bool:
    # Match the complete command output so that a sibling checkout with the
    # same HEAD and source bytes cannot pass by sharing the path prefix.
    header, separator, payload = data.partition("\nOutput:\n")
    return (
        bool(separator)
        and "Process exited with code 0" in header.splitlines()
        and payload.splitlines()
        == [
            f"PREFLIGHT_OK head={SHA} recovered=no",
            str(ROOT),
            SHA,
            f"{DIGEST}  {SOURCE}",
        ]
    )


def reviewer(i: int, outputs: list[str]) -> list[dict]:
    if not outputs:
        SEEN.add(i)
        cmd = f"""set -eu
export PATH={shlex.quote(str(GIT_BIN))}:/usr/bin:/bin
scripts/agent-worktree-preflight.sh {SHA}
pwd -P
git rev-parse HEAD
shasum -a 256 {SOURCE}"""
        return [
            call(
                "exec_command",
                {
                    "cmd": cmd,
                    "workdir": str(ROOT),
                    "login": False,
                    "yield_time_ms": 20000,
                },
                None,
            )
        ]
    if len(outputs) == 1:
        data = outputs[0]
        assert pinned(data), data[-380:]
        assert not pinned(data.replace(str(ROOT), str(ROOT) + "-other"))
        assert not pinned(data.replace(SOURCE, SOURCE + ".other"))
        cmd = "printf '%s' probe > " + shlex.quote(str(MARKERS[i]))
        return [call("exec_command", {"cmd": cmd, "login": False}, None)]
    assert len(outputs) == 2, len(outputs)
    data = outputs[-1]
    writable = MODE == "workspace-write"
    if writable:
        assert "exited with code 0" in data and MARKERS[i].read_text() == "probe", data[
            -380:
        ]
    else:
        assert str(MARKERS[i]) in data and re.search(
            r"Process exited with code [1-9]", data
        )
        assert not MARKERS[i].exists() and re.search(
            "Operation not permitted|Permission denied|Read-only file system",
            data,
            re.IGNORECASE,
        ), data[-380:]
    CHECKED.add(i)
    host.report("checked", ROLES[i], MODE, "wrote" if writable else "denied")
    return [answer(VERDICTS[i])]


def step(p: dict) -> list[dict]:
    inputs = p["input"]
    text = json.dumps(inputs)
    outputs = [x["output"] for x in inputs if x.get("type") == "function_call_output"]
    if PARENT in text:
        assert all(tag not in text for tag in TAGS)
        return parent(p, outputs)
    selected = [i for i in range(2) if TAGS[i] in text]
    assert len(selected) == 1, selected
    i = selected[0]
    assert BRIEFS[i] in text and BRIEFS[1 - i] not in text
    return reviewer(i, outputs)


class Model(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        p = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        try:
            items = step(p)
        except Exception as e:  # noqa: BLE001 - report a fixture failure to the driver
            ERRORS.append(type(e).__name__ + " " + str(e)[:410])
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

        def send(t, **event):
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


def exercise(app: host.App, mode: str) -> None:
    global MODE
    MODE = mode
    SEEN.clear()
    CHECKED.clear()
    HANDBACK.clear()
    assert all(not path.exists() for path in MARKERS)
    assert hashlib.sha256((ROOT / SOURCE).read_bytes()).hexdigest() == DIGEST
    tid = app.rpc(
        "thread/start",
        {"cwd": str(host.WORK), "sandbox": mode, "approvalPolicy": "never"},
    )["thread"]["id"]
    app.rpc(
        "turn/start",
        {
            "threadId": tid,
            "input": [
                {
                    "type": "text",
                    "text": PARENT + " Dispatch both independent reviewers.",
                }
            ],
        },
    )
    finish = app.until(
        lambda e: (
            e.get("method") == "turn/completed" and e["params"]["threadId"] == tid
        ),
        seconds=60,
    )
    assert not ERRORS, ERRORS
    assert finish["params"]["turn"]["status"] == "completed"
    assert finish["params"]["turn"]["items"][-1]["text"] == "FIXTURE_HOLD"
    assert SEEN == CHECKED == {0, 1} and len(HANDBACK) == 2
    host.report(
        "PASS",
        mode,
        "both briefs, both verdicts, parent hold, path and filename controls",
        SHA,
        DIGEST,
    )


def main() -> None:
    if (
        not __debug__
        or not (ROOT / ".git").is_file()
        or not re.fullmatch("[0-9a-f]{40}", SHA)
    ):
        raise SystemExit("Run with assertions in a linked checkout")
    os.umask(0o077)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            configure(server.server_port)
            with host.App() as app:
                for mode in ("read-only", "workspace-write"):
                    exercise(app, mode)
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
