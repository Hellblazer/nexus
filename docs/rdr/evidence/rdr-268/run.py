# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise prompt-time mailbox routing in disposable Codex and Nexus processes."""

from __future__ import annotations
from collections.abc import Callable
import http.server
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from typing import Any
from urllib.parse import urlparse
import uuid

from tests._engine_substrate import ensure_engine, minted_test_tenant

BASE = Path(__file__).resolve().parent
if not BASE.is_relative_to(Path("/tmp").resolve()) or not BASE.name.startswith(
    "rdr268."
):
    raise SystemExit(
        "Copy the probe files into a fresh /tmp/rdr268.* directory before running."
    )
PROFILE = BASE / "profile"
PROFILE.mkdir(exist_ok=True, mode=0o700)
TEST_HOME = BASE / "home"
TEST_HOME.mkdir(exist_ok=True, mode=0o700)
WORK = BASE / "workspace"
WORK.mkdir(exist_ok=True)
EVENTS = BASE / "events.jsonl"
WIRE = BASE / "wire.jsonl"
CAPTURED: list[str] = []
ENV = {
    "HOME": str(TEST_HOME),
    "CODEX_HOME": str(PROFILE),
    "PATH": os.environ["PATH"],
    "LANG": "en_US.UTF-8",
    "TERM": "dumb",
    "NO_COLOR": "1",
    "NX_LOCAL": "1",
    "NX_STORAGE_BACKEND": "service",
    "NEXUS_CONFIG_DIR": str(BASE / "nx"),
    "RDR268_EVENTS": str(EVENTS),
    "XDG_CACHE_HOME": str(BASE / "cache"),
    "XDG_CONFIG_HOME": str(BASE / "config"),
    "XDG_STATE_HOME": str(BASE / "state"),
}
PACKAGED = os.environ.get("RDR268_PACKAGED") == "1"
CODEX = os.environ.get("RDR268_CODEX") or shutil.which("codex")
assert CODEX
RUNTIME = Path(os.environ["RDR268_MCP_PYTHON"])


def report(*parts: object) -> None:
    sys.stdout.write(" ".join(map(str, parts)) + "\n")
    sys.stdout.flush()


class LocalModel(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:
        route = self.path.split("?")[0]
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if route == "/v1/responses/compact":
            response = {
                "id": "cmp_fixture",
                "object": "response.compaction",
                "created_at": 0,
                "output": [
                    {
                        "id": "cmp_item_fixture",
                        "type": "compaction",
                        "encrypted_content": "fixture",
                    }
                ],
                "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3},
            }
            data = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        assert route == "/v1/responses", self.path
        CAPTURED.append(json.dumps(payload.get("input")))
        reply = {
            "id": "resp_" + uuid.uuid4().hex,
            "object": "response",
            "created_at": 0,
            "output": [],
            "model": payload["model"],
            "status": "in_progress",
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event, response in [
            ("response.created", reply),
            (
                "response.completed",
                {
                    **reply,
                    "status": "completed",
                    "usage": {
                        "input_tokens": 12,
                        "output_tokens": 0,
                        "total_tokens": 12,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            ),
        ]:
            self.wfile.write(
                (
                    "event: "
                    + event
                    + "\ndata: "
                    + json.dumps({"type": event, "response": response})
                    + "\n\n"
                ).encode()
            )
        self.wfile.flush()


class App:
    def __enter__(self) -> App:
        self.inbox = queue.Queue()
        self.id = 0
        self.log = (BASE / "codex.stderr").open("a")
        self.proc = subprocess.Popen(
            [CODEX, "app-server", "--listen", "stdio://"],
            cwd=WORK,
            env=ENV,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self.read, daemon=True).start()
        self.rpc(
            "initialize",
            {
                "clientInfo": {"name": "rdr268-fixture", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        self.send({"method": "initialized"})
        return self

    def read(self) -> None:
        for line in self.proc.stdout:
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                self.inbox.put({"error": {"message": "garbled app-server response"}})
        self.inbox.put(None)

    def send(self, data: dict[str, Any]) -> None:
        self.proc.stdin.write(json.dumps(data) + "\n")
        self.proc.stdin.flush()

    def until(
        self, filter_: Callable[[dict[str, Any]], bool], seconds: int = 35
    ) -> dict[str, Any]:
        deadline = time.monotonic() + seconds
        while True:
            try:
                event = self.inbox.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise TimeoutError("app-server event absent") from exc
            if event is None:
                raise RuntimeError("app-server closed")
            if event.get("method") in (
                "hook/started",
                "hook/completed",
                "turn/completed",
                "mcpServer/startupStatus/updated",
            ):
                # Only write status data from the disposable session.
                with WIRE.open("a") as f:
                    f.write(json.dumps(event) + "\n")
            if filter_(event):
                return event

    def rpc(self, method: str, params: dict[str, Any]) -> Any:
        self.id += 1
        self.send({"id": self.id, "method": method, "params": params})
        r = self.until(lambda v: v.get("id") == self.id)
        if "error" in r:
            raise RuntimeError(f"{method}: {r['error']}")
        return r["result"]

    def __exit__(self, *exc: object) -> None:
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        self.log.close()

    def call(self, thread: str, name: str, **kwargs: Any) -> dict[str, Any]:
        return self.rpc(
            "mcpServer/tool/call",
            {"threadId": thread, "server": "nexus", "tool": name, "arguments": kwargs},
        )

    def fresh(self) -> str:
        return self.rpc(
            "thread/start",
            {"cwd": str(WORK), "sandbox": "read-only", "approvalPolicy": "never"},
        )["thread"]["id"]

    def box(self, thread: str) -> str:
        deadline = time.monotonic() + 25
        last = "none"
        while time.monotonic() < deadline:
            try:
                r = self.call(thread, "tuple_subscriptions")
                last = str(r)
                for item in r.get("content", []):
                    x = json.loads(item["text"])
                    if "subspace" in x and x["subspace"].startswith("mailbox/i"):
                        return x["subspace"]
            except (RuntimeError, KeyError, ValueError) as exc:
                last = str(exc)
            time.sleep(0.25)
        raise AssertionError("no bound test mailbox: " + last[:360])

    def turn(self, thread: str, prompt: str) -> str:
        count = len(CAPTURED)
        self.rpc(
            "turn/start",
            {"threadId": thread, "input": [{"type": "text", "text": prompt}]},
        )
        event = self.until(
            lambda r: (
                r.get("method") == "turn/completed"
                and r.get("params", {}).get("threadId") == thread
            )
        )
        assert event["params"]["turn"]["status"] == "completed", event["params"][
            "turn"
        ].get("error")
        assert len(CAPTURED) == count + 1, (len(CAPTURED), count)
        return CAPTURED[-1]


def hook_entries(hooks: dict[str, Any]) -> list[dict[str, Any]]:
    return [hook for group in hooks["data"] for hook in group["hooks"]]


def install_fixture_plugin(
    config: Path, profile_text: str, hooks_file: Path, launcher: Path
) -> str:
    market = BASE / "market"
    manifest_dir = market / ".agents/plugins"
    manifest_dir.mkdir(parents=True)
    plugin = market / "probe"
    (plugin / "hooks").mkdir(parents=True)
    (plugin / "skills/probe").mkdir(parents=True)
    (plugin / "skills/probe/SKILL.md").write_text(
        "---\nname: probe\ndescription: RDR hook fixture\n---\n\nFixture.\n"
    )
    (manifest_dir / "marketplace.json").write_text(
        json.dumps(
            {
                "name": "rdr268-fixture",
                "interface": {"displayName": "Nexus test"},
                "plugins": [
                    {
                        "name": "probe",
                        "source": {"source": "local", "path": "./probe"},
                        "policy": {
                            "installation": "AVAILABLE",
                            "authentication": "ON_INSTALL",
                        },
                        "category": "Productivity",
                    }
                ],
            }
        )
    )
    (plugin / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "probe",
                "version": "0.0.1",
                "description": "Disposable RDR mailbox fixture",
                "extensions": {"com.openai": {"hooks": "./hooks/hooks.json"}},
            }
        )
    )
    hooks_file.rename(plugin / "hooks/hooks.json")
    parsed = tomllib.loads(profile_text)
    mcp_definition = {
        "command": "env",
        "args": [str(RUNTIME), str(launcher)],
        "env": parsed["mcp_servers"]["nexus"]["env"],
    }
    (plugin / "mcp.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
                "mcpServers": {"nexus": {"type": "stdio", **mcp_definition}},
            }
        )
    )
    profile_text = profile_text.split("[mcp_servers.nexus]", 1)[0].replace(
        "plugins = false", "plugins = true"
    )
    config.write_text(profile_text)
    for args in [
        ("plugin", "marketplace", "add", str(market)),
        ("plugin", "add", "probe@rdr268-fixture"),
    ]:
        install = subprocess.run(
            [CODEX, *args],
            cwd=WORK,
            env=ENV,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
        )
        assert install.returncode == 0, install.stderr
    return config.read_text()


def configure(
    tenant_url: str, tenant_token: str, port: int, *, combined: bool = False
) -> Path:
    assert urlparse(tenant_url).hostname == "127.0.0.1", tenant_url
    launcher = BASE / "launcher.py"
    old_launcher = Path(os.environ["RDR268_INSTALLED_LAUNCHER"]).read_text()
    handoff = "    os.execv(command, [command])"
    assert old_launcher.count(handoff) == 1
    launcher.write_text(
        old_launcher.replace(
            handoff,
            "    import runpy\n    runpy.run_path("
            + repr(str(BASE / ("combined_mcp.py" if combined else "spike_mcp.py")))
            + ", run_name='__main__')",
        )
    )
    profile_text = (
        'model = "gpt-6.2-sol"\nmodel_provider = "fixture"\n'
        '[model_providers.fixture]\nname = "local fixture"\nwire_api = "responses"\n'
        f'base_url = "http://127.0.0.1:{port}/v1"\nsupports_websockets = false\n'
        "[analytics]\nenabled = false\n[feedback]\nenabled = false\n"
        "[features]\napps = false\nplugins = false\n"
        "[mcp_servers.nexus]\n"
        f"command = {json.dumps(str(RUNTIME))}\nargs = [{json.dumps(str(launcher))}]\n"
        "startup_timeout_sec = 24\ntool_timeout_sec = 10\n"
        "[mcp_servers.nexus.env]\n"
        + "".join(
            f"{k} = {json.dumps(v)}\n"
            for k, v in {
                **{
                    key: ENV[key]
                    for key in (
                        "NX_LOCAL",
                        "NX_STORAGE_BACKEND",
                        "NEXUS_CONFIG_DIR",
                        "RDR268_EVENTS",
                    )
                },
                "NX_SERVICE_URL": tenant_url,
                "NX_SERVICE_TOKEN": tenant_token,
            }.items()
        )
    )
    config = PROFILE / "config.toml"
    config.write_text(profile_text)
    config.chmod(0o600)
    hooks_file = PROFILE / "hooks.json"
    hooks_file.write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "mcp_tool",
                                    "server": "nexus",
                                    "tool": "mailbox_peek"
                                    if combined
                                    else "rdr268_fixture_peek",
                                    "input": {}
                                    if combined
                                    else {
                                        "probe": "${prompt}",
                                        "host_session": "${session_id}",
                                    },
                                    "timeout": 3,
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )
    if PACKAGED:
        profile_text = install_fixture_plugin(
            config, profile_text, hooks_file, launcher
        )
    with App() as app:
        r = app.rpc("hooks/list", {"cwds": [str(WORK)]})
        report(
            "discovery",
            [(h.get("trustStatus"), h.get("eventName")) for h in hook_entries(r)],
        )
        hooks = hook_entries(r)
        assert len(hooks) == 1, hooks
        hook = hooks[0]
        assert hook["trustStatus"] in ("untrusted", "modified"), hook
        k, h = hook["key"], hook["currentHash"]
        t = app.fresh()
        seen = app.turn(t, "rdr268 untrusted control")
        assert "RDR268_PROBE_" not in seen and not EVENTS.exists()
        report("untrusted hook skipped")
    trust_key = f"\n[hooks.state.{json.dumps(k)}]\n"
    if PACKAGED:
        assert hook["source"] == "plugin", hook
        declaration, content = h.split("/")
        trust_key += f"trusted_hash = {json.dumps(declaration)}\n"
        trust_key += f"trusted_content_hash = {json.dumps(content)}\n"
    else:
        trust_key += f"trusted_hash = {json.dumps(h)}\n"
    config.write_text(profile_text + trust_key)
    return config


def check(tenant_url: str, tenant_token: str, port: int) -> None:
    config = configure(tenant_url, tenant_token, port)
    with App() as app:
        assert (
            hook_entries(app.rpc("hooks/list", {"cwds": [str(WORK)]}))[0]["trustStatus"]
            == "trusted"
        )
        threads = [app.fresh(), app.fresh()]
        boxes = [app.box(t) for t in threads]
        assert len(set(boxes)) == 2, boxes
        canaries = ["RDR268_CANARY_" + uuid.uuid4().hex for _ in boxes]
        for i, t in enumerate(threads):
            r = app.call(
                t,
                "mailbox_send",
                to=boxes[1 - i].split("/")[1],
                body=canaries[1 - i],
                kind="note",
                correlation_id="rdr268-fixture",
            )
            assert not r.get("isError"), r
        for i, t in enumerate(threads):
            own, other = boxes[i], boxes[1 - i]
            for box in (other, own, own):
                seen = app.turn(t, "rdr268 check " + box)
                event = json.loads(EVENTS.read_text().splitlines()[-1])
                assert event["owner"] == own and event["hook_session"] == t, (event, t)
                if box == own:
                    assert canaries[i] in seen and canaries[1 - i] not in seen
                    assert event["read_subspace"] == own
                    report("own", i, event["elapsed_ms"], "ms")
                else:
                    assert "RDR268_PROBE_FORBIDDEN" in seen and not any(
                        c in seen for c in canaries
                    )
                    assert "read_subspace" not in event
                    report("cross refused", i, event["elapsed_ms"], "ms")
        report(
            "PASS two-way owner reads, cross refusals, repeated nonconsuming reads",
        )
        events = [json.loads(line) for line in EVENTS.read_text().splitlines()]
        assert len({e["pid"] for e in events}) == 2
        fork = app.rpc(
            "thread/fork",
            {
                "threadId": threads[0],
                "cwd": str(WORK),
                "sandbox": "read-only",
                "approvalPolicy": "never",
            },
        )["thread"]
        fork_box = app.box(fork["id"])
        assert fork["id"] != threads[0] and fork_box not in boxes
        rejected = app.turn(fork["id"], "rdr268 check " + boxes[0])
        fork_event = json.loads(EVENTS.read_text().splitlines()[-1])
        assert fork_event["owner"] == fork_box and "read_subspace" not in fork_event
        assert "RDR268_PROBE_FORBIDDEN" in rejected
        report(
            "PASS fork mailbox",
            fork_box,
            "hook session matches fork id",
            fork_event["hook_session"] == fork["id"],
            "root session",
            fork.get("sessionId") == threads[0],
        )
        # A denied live read can still inherit content already in the parent's model history.
        assert canaries[0] in rejected and canaries[1] not in rejected
        report(
            "PASS fork history still contains the parent canary shown on a previous prompt",
        )
        since = time.monotonic()
        timed_out = app.turn(threads[0], "rdr268 simulate slow peek")
        elapsed = time.monotonic() - since
        assert "RDR268_PROBE_SLOW_RESULT" not in timed_out
        runs = [json.loads(line) for line in WIRE.read_text().splitlines()]
        last_hook = [e for e in runs if e["method"] == "hook/completed"][-1]["params"][
            "run"
        ]
        assert 2.5 <= elapsed < 8.0 and last_hook.get("status") != "completed", (
            last_hook
        )
        report(
            "PASS 3 s hook budget failed open",
            round(elapsed, 2),
            "s",
            last_hook.get("status"),
        )
        time.sleep(2)
        app.rpc("thread/compact/start", {"threadId": threads[0]})
        compacted = app.until(
            lambda r: (
                r.get("method") == "turn/completed"
                and r.get("params", {}).get("threadId") == threads[0]
            )
        )
        assert compacted["params"]["turn"]["status"] == "completed", compacted
        seen = app.turn(threads[0], "rdr268 check " + boxes[0])
        event = json.loads(EVENTS.read_text().splitlines()[-1])
        assert event["owner"] == boxes[0] and event["pid"] == events[0]["pid"]
        assert canaries[0] in seen and canaries[1] not in seen
        report(
            "PASS manual compaction kept the owning mailbox and real MCP process",
        )
    with App() as app:
        resumed = app.rpc(
            "thread/resume",
            {
                "threadId": threads[0],
                "cwd": str(WORK),
                "sandbox": "read-only",
                "approvalPolicy": "never",
            },
        )["thread"]
        assert resumed["id"] == threads[0]
        resumed_box = app.box(resumed["id"])
        assert resumed_box not in [*boxes, fork_box]
        response = app.turn(resumed["id"], "rdr268 check " + boxes[0])
        resumed_event = json.loads(EVENTS.read_text().splitlines()[-1])
        assert (
            resumed_event["owner"] == resumed_box
            and "read_subspace" not in resumed_event
        )
        assert "RDR268_PROBE_FORBIDDEN" in response
        report(
            "PASS resume after app-server restart gets a new mailbox and rejects old address",
        )
    if PACKAGED:
        return
    config.write_text(
        config.read_text().replace(
            "[mcp_servers.nexus.env]\n",
            '[mcp_servers.nexus.env]\nNX_IDENTITY_BIND = "0"\n',
        )
    )
    with App() as app:
        unbound = app.fresh()
        app.call(unbound, "tuple_subscriptions")
        response = app.turn(unbound, "rdr268 check " + boxes[0])
        event = json.loads(EVENTS.read_text().splitlines()[-1])
        assert "RDR268_PROBE_UNBOUND" in response and "read_subspace" not in event
        report(
            "PASS unbound connection emitted no mailbox data and prompt completed",
        )


def cleanup_fixture() -> None:
    if (PROFILE / "config.toml").exists():
        (PROFILE / "config.toml").unlink()
    for definition in (
        BASE / "market/probe/mcp.json",
        PROFILE / "plugins/cache/rdr268-fixture/probe/0.0.1/mcp.json",
    ):
        definition.unlink(missing_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LocalModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    report("starting isolated Nexus engine")
    state = ensure_engine()
    report("isolated loopback engine ready")
    try:
        with minted_test_tenant(state) as (_, token):
            check(state["base_url"], token, server.server_port)
    finally:
        cleanup_fixture()
        server.shutdown()
