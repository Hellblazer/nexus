# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-o5x5r: a push from a Codex tool shell names no pusher, and the thread id cannot be used to claim one. No engine: the
store's stamp hints are HttpTupleStore's own and the identity lookup is token_header's own; only ``out`` is replaced."""
from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner

from nexus.commands import ci_cmd
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.identity import thread_session, token_header

THREAD = "019b2c4e-0000-7000-8000-00000000abcd"


def _store(calls: list[dict[str, Any]]) -> HttpTupleStore:
    store = HttpTupleStore.__new__(HttpTupleStore)
    store._base_url, store._token = "http://127.0.0.1:0", "data-token"

    def out(subspace: str, keys: dict, dims: dict, body: str | None = None, *, nonce: str | None = None) -> str:
        calls.append({"dims": dict(dims), "identity": token_header.fenced_identity_headers("POST", "/v1/tuples/out")})
        return "t" * 64

    store.out = out  # type: ignore[method-assign]
    return store


@pytest.fixture
def codex_shell(monkeypatch: pytest.MonkeyPatch):
    for name in ("NX_T1_SESSION", "NX_T1_SESSION_ID", "NX_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_MCP_HOST", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", THREAD)
    token_header.reset_for_tests()
    monkeypatch.setattr(token_header, "_ancestor", lambda: None)  # a Codex tool shell: no claude* ancestor
    yield
    token_header.reset_for_tests()


def _push(monkeypatch: pytest.MonkeyPatch, calls: list[dict[str, Any]]) -> Any:
    monkeypatch.setattr(ci_cmd, "_store", lambda: _store(calls))
    return CliRunner().invoke(ci_cmd.ci_group, ["record-push", "--base", "nexus-develop", "--from-sha", "a" * 40, "--to-sha", "b" * 40])


def test_an_unbound_codex_shell_writes_an_unstamped_record_that_names_no_one(monkeypatch, codex_shell) -> None:
    calls: list[dict[str, Any]] = []
    result = _push(monkeypatch, calls)
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("PUSH_RECORD_UNSTAMPED ") and "no session token or identity token" in result.stdout
    assert calls[0]["dims"]["from"] == "unknown" and calls[0]["identity"] == {}


def test_a_thread_id_or_its_derived_session_id_in_the_env_stamps_nothing(monkeypatch, codex_shell) -> None:
    monkeypatch.setenv("NX_SESSION_ID", thread_session.thread_session_id(THREAD))  # public derivation: a claim, not a credential
    calls: list[dict[str, Any]] = []
    result = _push(monkeypatch, calls)
    assert result.stdout.startswith("PUSH_RECORD_UNSTAMPED ") and calls[0]["dims"]["from"] == "unknown"

