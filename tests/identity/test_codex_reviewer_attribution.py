# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.18; src/nexus/mcp/thread_identity.py, scripts/build_codex_plugins.py reviewer rule
"""A reviewer's stray Nexus write is attributable to the reviewer's own identity (RDR-268 Step 12, Open Question 6).

Codex 0.177.4 has no per-role restriction on a child's MCP tools (268-research-19: ``disabled_tools`` in a role file is
ignored, and in a profile or ``thread/start`` config it removes the tools from the parent too), so the chosen route is an
advisory rule in the reviewer's profile. That route is only worth having if a write that breaks the rule can be told from
the parent's own. Under Codex each thread has its own identity lease (``thread_identity``): a ``tools/call`` carries
``_meta.threadId`` of the calling thread, the identity token header of that call is the thread's, and the child's thread
shares its parent's T1 (``sessionId``) but never its identity. These tests drive that path with a probe tool that returns
the identity header a Nexus write sends.
"""
from __future__ import annotations

import json
import re
import tomllib
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver import MCPServer

from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.identity import token_contract, token_header
from nexus.mcp import core, thread_identity
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, THREAD_B, THREAD_C, Machine, release

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def machine(tmp_path: Path):
    machine = Machine(tmp_path)
    yield machine
    release(machine)


def _stray_write_server(machine: Machine) -> MCPServer:
    """The Codex probe server with one more tool: a write's identity stamp, which is what the engine attributes it to."""
    server = machine.process()

    @server.tool()
    def stray_write() -> str:
        record = token_header.current()
        return json.dumps({"identity": record.identity if record else None,
                           "headers": token_contract.headers(record.token if record else None)})

    return server


def _write(server: MCPServer, thread: str, session: str) -> dict:
    result = call_tool(server, "stray_write", meta={"threadId": thread, "sessionId": session})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def test_a_child_write_carries_the_childs_own_identity_not_its_parents(machine: Machine) -> None:
    server = _stray_write_server(machine)
    parent = _write(server, THREAD_A, THREAD_A)
    child = _write(server, THREAD_C, THREAD_A)
    assert parent["identity"] and child["identity"] and parent["identity"] != child["identity"]
    parent_token = next(iter(parent["headers"].values()))
    child_token = next(iter(child["headers"].values()))
    assert parent_token != child_token and child["identity"] in child_token and parent["identity"] in parent_token


def test_the_engine_holds_the_childs_identity_under_the_childs_thread_session(machine: Machine) -> None:
    """The attribution reaches the engine's record: the identity a stray write names is held by the reviewer's own thread."""
    server = _stray_write_server(machine)
    parent, child = _write(server, THREAD_A, THREAD_A), _write(server, THREAD_C, THREAD_A)
    held = {identity: record["holder"]["session_id"] for identity, record in machine.engine.records.items() if record["holder"]}
    assert held[child["identity"]] == thread_identity.thread_session_id(THREAD_C)
    assert held[parent["identity"]] == thread_identity.thread_session_id(THREAD_A)


def test_a_write_by_the_child_leaves_the_parents_own_writes_under_the_parents_identity(machine: Machine) -> None:
    """The advisory route restricts nothing, so the parent's write must still be its own after a child's stray one."""
    server = _stray_write_server(machine)
    before = _write(server, THREAD_A, THREAD_A)["identity"]
    stray = _write(server, THREAD_C, THREAD_A)["identity"]
    after = _write(server, THREAD_A, THREAD_A)["identity"]
    assert before == after != stray


def test_two_reviewer_children_of_one_parent_are_told_apart(machine: Machine) -> None:
    server = _stray_write_server(machine)
    other_child = "019e0000-dddd-7000-8000-000000000004"
    ids = {name: _write(server, thread, THREAD_A)["identity"]
           for name, thread in (("parent", THREAD_A), ("critic", THREAD_C), ("reviewer", other_child))}
    assert len(set(ids.values())) == 3, ids


def test_a_child_that_writes_before_its_parent_has_still_an_identity_of_its_own(machine: Machine) -> None:
    server = _stray_write_server(machine)
    child = _write(server, THREAD_C, THREAD_A)["identity"]
    parent = _write(server, THREAD_A, THREAD_A)["identity"]
    assert child and parent and child != parent


def test_a_write_of_another_root_thread_is_not_attributed_to_this_trees_reviewer(machine: Machine) -> None:
    server = _stray_write_server(machine)
    child = _write(server, THREAD_C, THREAD_A)["identity"]
    unrelated = _write(server, THREAD_B, THREAD_B)["identity"]
    assert child != unrelated


# --- a real write tool, called from a child thread --------------------------------------------------------------------


class _RecordingEngine:
    """The engine's memory routes over ``httpx.MockTransport``: it keeps every request it is sent, and answers a put and the
    read-back that follows it."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.rows: dict[tuple[str, str], str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1/memory/put":
            body = json.loads(request.content)
            self.rows[body["project"], body["title"]] = body["content"]
            return httpx.Response(200, json={"id": 7})
        if request.url.path == "/v1/memory/resolve":
            key = request.url.params["project"], request.url.params["title"]
            return httpx.Response(200, json={"entry": {"id": 7, "content": self.rows[key]}, "candidates": []})
        return httpx.Response(404, json={"error": request.url.path})

    def puts(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == "/v1/memory/put"]


@pytest.fixture
def memory_write_server(machine: Machine, monkeypatch: pytest.MonkeyPatch):
    """The Codex probe server with the real ``memory_put`` registered on it, writing through a real ``HttpMemoryStore``
    whose transport is a recording engine; ``whoami`` is the identity each call carries."""
    engine = _RecordingEngine()
    store = HttpMemoryStore(base_url="http://engine.test", _token="data-token")
    store._client = httpx.Client(transport=httpx.MockTransport(engine))  # noqa: SLF001

    class _Db:
        memory = store

        def put(self, **kwargs):
            return store.put(**kwargs)

        def resolve_title(self, **kwargs):
            return store.resolve_title(**kwargs)

    @contextmanager
    def t2_ctx():
        yield _Db()

    monkeypatch.setattr(core, "_t2_ctx", t2_ctx)
    monkeypatch.setattr(core, "_record_tier_write", lambda **_: None)
    server = machine.process()
    server.tool()(core.memory_put)
    return server, engine


def _memory_put(server: MCPServer, thread: str, title: str) -> None:
    result = call_tool(server, "memory_put", {"content": "a record", "project": "p", "title": title},
                       meta={"threadId": thread, "sessionId": THREAD_A})
    assert not result.is_error and result.content[0].text.startswith("Stored:"), result.content


def _sent_token(request: httpx.Request) -> str | None:
    return request.headers.get(token_contract.IDENTITY_TOKEN_HEADER)


def test_a_memory_put_from_a_child_thread_reaches_the_engine_under_the_childs_token_and_the_parents_under_its_own(
        machine: Machine, memory_write_server) -> None:
    """The write tool itself, not a probe: the request ``memory_put`` sends carries the identity token of the thread that
    called it, which the engine stamps on the row. A reviewer's stray write is therefore the reviewer's, never its parent's."""
    server, engine = memory_write_server
    parent, child = _whoami(server, THREAD_A), _whoami(server, THREAD_C)
    assert parent["token"] and child["token"] and parent["token"] != child["token"]
    _memory_put(server, THREAD_C, "stray")
    _memory_put(server, THREAD_A, "parents")
    _memory_put(server, THREAD_C, "stray again")
    sent = [_sent_token(r) for r in engine.puts()]
    assert sent == [child["token"], parent["token"], child["token"]]
    assert child["identity"] in sent[0] and parent["identity"] in sent[1]


def _whoami(server: MCPServer, thread: str) -> dict:
    """The identity and token a call from *thread* carries, read by the probe's ``whoami`` on the same server."""
    result = call_tool(server, "whoami", meta={"threadId": thread, "sessionId": THREAD_A})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


# --- the route is the rule in the profile (Open Question 6: advisory, attributable) --------------------------------------

@pytest.mark.parametrize("role", ["code-review-expert", "substantive-critic"])
def test_the_reviewer_profile_states_the_advisory_rule_and_the_attribution(role: str) -> None:
    text = tomllib.loads((ROOT / f"codex/conexus/agents/nexus-{role}.toml").read_text(encoding="utf-8"))["developer_instructions"]
    rule = " ".join(text.split("## Codex role context", 1)[0].split())
    assert "advisory" in rule
    stamped, unstamped = rule.split("carry your thread's identity, never your parent's.", 1)
    # the routes the engine stamps with the calling thread's identity are named, and only those
    assert "`memory_put` row" in stamped and "`mailbox_send` or `tuple_out`" in stamped
    # every other route is said to be indistinguishable from the parent's, not attributed
    unstamped = unstamped.split("Check your target", 1)[0]
    for route in ("`store_put` row", "`scratch` write", "`nx`"):
        assert route in unstamped, route
    assert "none of those can be told from your parent's" in unstamped
    assert "`NX_AGENT` or `mcp`" in unstamped and 'default session scope lands in your parent\'s scratch (`scope="identity"` is your own)' in unstamped
    assert "recorded under your own identity" not in rule
    assert "Make no Nexus write" in rule and "Your parent stores every record" in rule
    for tool in ("memory_put", "store_put", "tuple_out", "mailbox_send", "scratch_manage"):
        assert re.search(rf"mcp__nexus__{tool}\b", rule), tool


def test_the_other_roles_carry_no_such_rule() -> None:
    for name in ("developer", "debugger", "test-validator"):
        text = tomllib.loads((ROOT / f"codex/conexus/agents/nexus-{name}.toml").read_text(encoding="utf-8"))["developer_instructions"]
        assert "Make no Nexus write" not in text
