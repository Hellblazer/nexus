# SPDX-License-Identifier: AGPL-3.0-or-later
"""GH #1686: an identity-fence refusal of a memory write names the entry and its holder, never "check the storage service".

The engine fences the ``threads`` board entries: a write by a token that is not the entry's owner is a 403 with the body
``IdentityFence.refuse`` builds (``error``, ``message``, ``identity`` = the owner, ``token_identity`` = the caller). The
CLI used to print "T2 storage service error: ... HTTP 403: not_owner. Check the storage service: nx doctor", which sends
the reader to a healthy service, and the MCP ``memory_put`` printed the bare ``HTTP 403: not_owner``.

These tests are tenant-free (no engine boots): a real ``HttpMemoryStore`` talks over real HTTP to a local server that
answers with the engine's refusal body, and the surface is the real ``nx memory put`` and the real MCP ``memory_put``, so
the refusal travels the production path (``_raise_for_status`` into ``t2_handle`` or ``_mcp_tool_error``).

``not_owner`` does not say which check failed (the new title, its content's ``identity:`` line, or the row a put replaces),
so the message names every entry the request carried and says "fenced to", true in each case.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

import nexus.mcp.core as core
from nexus.cli import main
from nexus.commands import tuple_cmd
from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.identity import token_header
from nexus.identity.refusal import identity_refusal

#: What ``IdentityFence.refuse`` writes for ``IdentityException(403, "not_owner", ..., {identity, token_identity})``.
ENGINE_403: dict[str, Any] = {
    "error": "not_owner",
    "message": "the identity token names i5, not the owner i12",
    "identity": "i12",
    "token_identity": "i5",
}


@pytest.fixture(autouse=True)
def claude_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The caller runs under a Claude process, where renew can help; not a delegated child."""
    monkeypatch.delenv("NX_IDENTITY_TOKEN", raising=False)
    monkeypatch.delenv("NX_MCP_HOST", raising=False)
    monkeypatch.setattr(token_header, "_ancestor", lambda: (5, tmp_path))   # no token file there, so none is sent


class _Engine:
    """A local server that refuses every POST with ``status`` and ``body``, and records the paths and bodies it got."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.paths: list[str] = []
        self.bodies: list[dict[str, Any]] = []
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 — http.server's name
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                engine.paths.append(self.path)
                engine.bodies.append(json.loads(raw or b"{}"))
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_a: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)       # port 0: never a hardcoded test port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> "_Engine":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def store(self) -> HttpMemoryStore:
        return HttpMemoryStore(base_url=self.url, _token="stub-token")


@pytest.fixture()
def refusing() -> Iterator[Callable[[int, dict[str, Any]], _Engine]]:
    """``refusing(status, body)`` starts an engine that answers every POST so; all are stopped at teardown."""
    started: list[_Engine] = []

    def start(status: int = 403, body: dict[str, Any] = ENGINE_403) -> _Engine:
        engine = _Engine(status, body).__enter__()
        started.append(engine)
        return engine

    try:
        yield start
    finally:
        for engine in started:
            engine.__exit__(None, None, None)


class _T2:
    def __init__(self, engine: _Engine) -> None:
        self.memory = engine.store()

    def close(self) -> None:
        self.memory.close()


def _nx_put(engine: _Engine, *args: str):
    with patch("nexus.db.t2.T2Database", lambda *a, **k: _T2(engine)):
        return CliRunner().invoke(main, ["memory", "put", "body", "-p", "threads", "-t", "nx-shake857 (i12)", *args])


def test_put_refused_as_not_owner_names_the_entry_and_its_holder_not_the_storage_service(refusing) -> None:
    engine = refusing()
    result = _nx_put(engine)
    assert result.exit_code != 0, result.output
    assert "Check the storage service" not in result.output, result.output
    assert "nx doctor" not in result.output, result.output
    assert "refused: threads/nx-shake857 (i12) is fenced to identity i12" in result.output, result.output
    assert "only its holder can write it" in result.output, result.output
    assert "(this session is i5)" in result.output, result.output
    assert engine.paths == ["/v1/memory/put"], engine.paths


def test_put_with_merge_takes_the_same_path_through_its_own_route(refusing) -> None:
    engine = refusing()
    result = _nx_put(engine, "--merge")
    assert engine.paths == ["/v1/memory/put_or_merge"], f"--merge must reach the put_or_merge route: {engine.paths}"
    assert "Check the storage service" not in result.output, result.output
    assert "threads/nx-shake857 (i12) is fenced to identity i12; only its holder can write it" in result.output, result.output


def test_a_put_that_replaces_names_both_entries_because_the_engine_does_not_say_which_one_failed(refusing) -> None:
    """The engine checks the new title, then the replaced row, and answers the same 403 for either."""
    engine = refusing()
    with pytest.raises(httpx.HTTPStatusError) as caught:
        engine.store().put_replacing("threads", "wren", "body", replaces="ephemeral (i12)")
    assert engine.bodies[0]["replaces"] == "ephemeral (i12)", engine.bodies
    said = identity_refusal(caught.value)
    assert said == (
        "refused: threads/wren or the entry it replaces (ephemeral (i12)) is fenced to identity i12; "
        "only its holder can write it (this session is i5)"
    )


def _refusal(
    body: dict[str, Any],
    *,
    status: int = 403,
    json_body: dict[str, Any] | None = None,
    url: str = "http://e/v1/memory/put",
) -> str | None:
    request = httpx.Request("POST" if json_body is not None else "DELETE", url, json=json_body)
    response = httpx.Response(status, json=body, request=request)
    return identity_refusal(httpx.HTTPStatusError("refused", request=request, response=response))


def test_the_message_says_another_identity_when_the_response_names_no_owner() -> None:
    said = _refusal({"error": "not_owner"}, json_body={"project": "threads", "title": "t"})
    assert said == "refused: threads/t is fenced to another identity; only its holder can write it"


def test_a_delete_names_the_entry_from_the_query_string() -> None:
    said = _refusal(ENGINE_403, url="http://e/v1/memory/delete?project=threads&title=x%20(i12)")
    assert said is not None and "threads/x (i12)" in said and "identity i12" in said


def test_a_route_that_names_no_entry_says_so_without_inventing_one() -> None:
    said = _refusal(ENGINE_403, url="http://e/v1/memory/merge", json_body={"keep_id": 3, "merge_ids": [4]})
    assert said is not None and said.startswith("refused: this entry is fenced to identity i12")
    assert "only its holder can write it" in said and "None" not in said


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (403, {"error": "identity_token_required", "message": "a write to the state of i12 needs an identity token"},
         "a write to the state of i12 needs an identity token (run `! nx identity renew` in the session to get a fresh token)"),
        (403, {"error": "identity_line_immutable", "message": "an entry that names [i12] may not drop or change its identity: line"},
         "an entry that names [i12] may not drop or change its identity: line"),
        (409, {"error": "generation_superseded", "message": "i12 is at generation 3; this token is for 2"},
         "i12 is at generation 3; this token is for 2"),
        (409, {"error": "identity_not_held", "message": "i12 is ended: no process holds it, so this token fences nothing"},
         "i12 is ended: no process holds it, so this token fences nothing"),
    ],
)
def test_the_other_identity_refusals_each_give_the_engines_reason_not_a_doctor_hint(
    status: int, body: dict[str, Any], reason: str
) -> None:
    said = _refusal(body, status=status, json_body={"project": "threads", "title": "t"})
    assert said == f"refused: threads/t: {reason}"


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (403, {"error": "forbidden"}),                    # some other 403: not the identity fence
        (403, {}),                                        # no code at all
        (404, {"error": "not_owner"}),                    # a fence code on a status the fence never uses
        (503, {"error": "unavailable"}),                  # a real service fault keeps the doctor hint
    ],
)
def test_anything_the_fence_did_not_say_is_left_to_the_generic_handler(status: int, body: dict[str, Any]) -> None:
    assert _refusal(body, status=status, json_body={"project": "p", "title": "t"}) is None


def test_the_cli_keeps_the_doctor_hint_for_a_real_service_fault(refusing) -> None:
    engine = refusing(500, {"error": "internal server error"})
    result = _nx_put(engine)
    assert result.exit_code != 0 and "nx doctor" in result.output, result.output


# ── the MCP memory_put: the same helper, through _mcp_tool_error ───────────────────────────────────────────────────────


@pytest.fixture()
def mcp_memory(monkeypatch: pytest.MonkeyPatch) -> Callable[[_Engine], None]:
    monkeypatch.setattr(core, "_record_tier_write", lambda **kw: None)

    def use(engine: _Engine) -> None:
        store = engine.store()

        @contextmanager
        def _ctx():
            yield store

        monkeypatch.setattr(core, "_t2_ctx", _ctx)

    return use


def test_mcp_memory_put_names_the_entry_and_its_holder(refusing, mcp_memory) -> None:
    engine = refusing()
    mcp_memory(engine)
    out = core.memory_put(content="body", project="threads", title="nx-shake857 (i12)")
    assert out.startswith("Error: refused: threads/nx-shake857 (i12) is fenced to identity i12"), out
    assert "only its holder can write it" in out and "HTTP 403" not in out, out


def test_mcp_memory_put_with_replaces_names_both_entries(refusing, mcp_memory) -> None:
    engine = refusing()
    mcp_memory(engine)
    out = core.memory_put(content="body", project="threads", title="wren", replaces="ephemeral (i12)")
    assert "threads/wren or the entry it replaces (ephemeral (i12)) is fenced to identity i12" in out, out
    assert "Replaced (quarantined" not in out, "a refused replace quarantined nothing"


# ── a lapsed token on a mailbox claim (nexus-m1e8q) ─────────────────────────

#: What the engine's fence answers a claim on the caller's own mailbox that carries no live token.
TOKEN_403: dict[str, Any] = {"error": "identity_token_required",
                             "message": "a write to the state of i5 needs an identity token", "identity": "i5"}


def test_a_mailbox_claim_by_the_tuple_in_tool_names_renew(refusing, monkeypatch) -> None:
    store = HttpTupleStore(base_url=refusing(403, TOKEN_403).url, _token="stub-token")
    monkeypatch.setattr(core, "_t2_index_write", lambda fn, *, op="": fn(SimpleNamespace(tuples=store)))
    said = core.tuple_in("mailbox/i5", {"to": "i5"}, claimant="i5", lease_s=30)
    assert "needs an identity token" in str(said) and "`! nx identity renew`" in str(said), said
    assert "refused: mailbox/i5: " in str(said), said


def _nx_tuple(engine: _Engine, monkeypatch: pytest.MonkeyPatch, *args: str):
    monkeypatch.setattr(tuple_cmd, "_store", lambda: HttpTupleStore(base_url=engine.url, _token="stub-token"))
    return CliRunner().invoke(main, ["tuple", *args])


CLAIM = ("in", "mailbox/i5", "--pattern", "to=i5", "--claimant", "i5", "--lease-s", "30")


def test_a_mailbox_claim_by_nx_tuple_in_names_renew(refusing, monkeypatch) -> None:
    engine = refusing(403, TOKEN_403)
    result = _nx_tuple(engine, monkeypatch, *CLAIM)
    assert engine.paths == ["/v1/tuples/in"], engine.paths
    assert result.exit_code == 1 and "`! nx identity renew`" in result.output, result.output
    assert "refused: mailbox/i5: " in result.output, result.output
    assert "HTTPStatusError" not in result.output, result.output


def test_a_refused_ack_says_this_claim_not_this_entry(refusing, monkeypatch) -> None:
    """An ack carries a claim id and no subspace."""
    engine = refusing(403, TOKEN_403)
    result = _nx_tuple(engine, monkeypatch, "ack", "c-1", "--claimant", "i5")
    assert engine.paths == ["/v1/tuples/ack"], engine.paths
    assert "refused: this claim: " in result.output and "this entry" not in result.output, result.output


def test_a_shell_with_no_claude_process_is_not_told_to_renew(refusing, monkeypatch) -> None:
    """A Codex shell or a plain shell: ``nx identity renew`` refuses there."""
    monkeypatch.setattr(token_header, "_ancestor", lambda: None)
    result = _nx_tuple(refusing(403, TOKEN_403), monkeypatch, *CLAIM)
    assert result.exit_code == 1 and "needs an identity token" in result.output, result.output
    assert "renew" not in result.output, result.output
