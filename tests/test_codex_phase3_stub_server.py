# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v; nexus-fban1; scripts/codex/phase3_stub_server.py
# class: U
"""The Phase 3 fixture ``nexus`` server over stdio, against the stand-in engine (split from test_codex_phase3_fixture.py for
the file cap). It stands for the product, so it keeps the product's rule: a thread is bound by its first nexus tool call, and
the prompt hook's ``mailbox_peek`` never creates an identity (RDR-268, nexus-fban1)."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

if os.name == "nt":  # the harness drives POSIX Codex homes (pwd, process groups, ps)
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_engine as engine_mod  # noqa: E402
import phase3_mcp as mcp_mod  # noqa: E402
from tests._settle import settle  # noqa: E402
from tests.test_codex_phase3_fixture import LIFE, STUB, _mint, _send  # noqa: E402

THREAD = "019b0000-aaaa-7bbb-8ccc-0000000000aa"


def _server(engine: engine_mod.StubIdentityEngine, tmp_path: Path, **env: str) -> mcp_mod.McpStdio:
    base = {"PATH": os.environ.get("PATH", ""), "NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(engine.port),
            "STUB_READ_DEADLINE": "0.4", "HOME": str(tmp_path / "home"), "NEXUS_CONFIG_DIR": str(tmp_path / "nexus-config"), **env}
    server = mcp_mod.McpStdio([sys.executable, str(STUB)], base, tmp_path)
    server.initialize()
    return server


def _peek(server: mcp_mod.McpStdio, thread: str | None = THREAD) -> str:
    meta = {"threadId": thread} if thread else None
    return mcp_mod.tool_text(server.reply(server.call_async("mailbox_peek", meta=meta), 10))


def _context(text: str) -> str:
    return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


def _bind(server: mcp_mod.McpStdio) -> None:
    """The thread's first nexus tool call, which is what gives it an identity: the prompt's mail check never does (RDR-268)."""
    args = {"subspace": "mailbox/i999", "keys_pattern": {"to": "i999"}, "n": 1}
    answer = server.reply(server.call_async("tuple_rd", args, meta={"threadId": THREAD}), 10)
    assert not answer["isError"], answer


def _engine_socket() -> engine_mod.StubIdentityEngine:
    return engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0)


class TestFixtureServer:
    def test_a_look_at_a_thread_no_tool_call_has_bound_says_nothing_and_mints_nothing(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path) as server:
            assert [_peek(server), _peek(server)] == ["", ""]
            assert not engine.issued and not [r for r in engine.requests if r.method == "POST" and r.path == "/v1/identity"]
            engine.mode = "down"
            assert "could not be checked" in _context(_peek(server))  # the thread is not known to have no identity
            engine.mode = "ok"
            _bind(server)
            assert len(engine.issued) == 1
            msg = _send(engine, _mint(engine), engine.issued[0].identity, "x")
            assert msg in _context(_peek(server))

    def test_a_look_after_a_restart_takes_up_nothing_from_an_ended_identity(self, tmp_path: Path) -> None:
        with _engine_socket() as engine:
            with _server(engine, tmp_path) as server:
                _bind(server)
            old = engine.issued[0].identity
            engine.end_identity(old)
            with _server(engine, tmp_path) as server:
                assert _peek(server) == ""
                assert len(engine.issued) == 1, "no resume of the ended identity and no new one"
                _bind(server)
                assert engine.issued[-1].identity != old

    def test_a_look_after_a_restart_takes_a_released_identity_up(self, tmp_path: Path) -> None:
        with _engine_socket() as engine:
            with _server(engine, tmp_path) as server:
                _bind(server)
            old = engine.issued[0].identity
            engine.release_identity(old)
            with _server(engine, tmp_path) as server:
                msg = _send(engine, _mint(engine), old, "x")
                assert msg in _context(_peek(server))

    def test_a_bound_thread_is_shown_a_reference_once(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path) as server:
            _bind(server)
            assert _peek(server) == ""  # nothing pending: the answer is empty text, as the real tool's
            peer = _mint(engine)
            msg = _send(engine, peer, engine.issued[0].identity, "secret body")
            shown = _context(_peek(server))
            assert f"Nexus mailbox reference {msg} from i102" in shown and "secret body" not in shown
            assert _peek(server) == ""  # the cursor moved on: shown once
            assert engine.pending(engine.issued[0].identity)  # and a peek consumed nothing

    def test_a_call_with_no_thread_gets_the_notice_and_no_network_call(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path) as server:
            assert "could not be checked" in _context(_peek(server, None))
            assert not engine.requests

    def test_an_engine_that_cannot_list_references_is_said_once_and_then_silent(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path) as server:
            engine.peek_supported = False
            _bind(server)
            assert "cannot list mailbox references" in _context(_peek(server))
            assert _peek(server) == ""
            assert not [r for r in engine.requests if r.path.endswith("mailbox_peek")]

    def test_three_failures_open_the_breaker_and_it_stops_asking_the_engine(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path, STUB_SKIP_S="0.6") as server:
            _bind(server)
            _peek(server)
            engine.mode = "down"
            for _ in range(3):
                assert "could not be checked" in _context(_peek(server))
            asked = len(engine.requests)
            assert "could not be checked" in _context(_peek(server)) and len(engine.requests) == asked  # skipped
            def window_over() -> bool:
                _peek(server)  # a prompt that finds the window still open is skipped and asks the engine nothing
                return len(engine.requests) <= asked
            settle(window_over, 5.0, interval=0.1, what="the 0.6 s skip window")
            assert len(engine.requests) > asked  # the window is over

    def test_a_broken_breaker_that_never_opens_keeps_asking(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path, STUB_BREAKER="never") as server:
            _peek(server)
            engine.mode = "down"
            for _ in range(3):
                _peek(server)
            asked = len(engine.requests)
            _peek(server)
            assert len(engine.requests) > asked

    def test_a_broken_server_that_mints_a_new_identity_is_visible_in_the_engine(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path, STUB_REMINT="1") as server:
            _peek(server)
            _peek(server)
            assert len({i.identity for i in engine.issued}) == 2
        with _engine_socket() as engine, _server(engine, tmp_path, STUB_REMINT_AFTER="2") as server:
            _bind(server)
            _peek(server)
            _peek(server)
            assert len({i.identity for i in engine.issued}) == 1  # the first two peeks keep the thread's identity
            _peek(server)
            assert len({i.identity for i in engine.issued}) == 2

    def test_a_broken_server_retries_after_its_read_deadline_and_a_correct_one_does_not(self, tmp_path: Path) -> None:
        def requests_after_a_hung_peek(**env: str) -> int:
            with _engine_socket() as engine, _server(engine, tmp_path, **env) as server:
                _bind(server)
                _peek(server)  # learns the capability while the engine is healthy
                engine.mode = "hang"
                _peek(server)
                before = len(engine.requests)
                gone = threading.Event()  # nothing to wait on: the defect is a request that must NOT come, so wait out the window
                end = time.monotonic() + 1.5
                while len(engine.requests) == before and time.monotonic() < end:
                    gone.wait(0.02)  # a straggler ends the wait at once
                return len(engine.requests) - before

        assert requests_after_a_hung_peek() == 0
        assert requests_after_a_hung_peek(STUB_STRAGGLER="1") >= 1

    def test_the_explicit_tools_send_read_claim_and_ack_as_the_thread(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path) as server:
            engine.know("i555")  # a seat nobody holds: the engine refuses mail to an id it has no record of
            call = lambda name, **a: mcp_mod.tool_text(server.reply(server.call_async(name, a, meta={"threadId": THREAD}), 10))  # noqa: E731
            sent = json.loads(call("mailbox_send", to="i555", body="hello"))
            me = sent["from"]
            seeded = engine.deliver(me, "i900", "to me")
            assert seeded in call("tuple_rd", subspace=f"mailbox/{me}", keys_pattern={"to": me}, n=3)
            claim = json.loads(call("tuple_in", subspace=f"mailbox/{me}", keys_pattern={"to": me}, claimant=me, lease_s=30))
            assert claim["tuple"]["id"] == seeded
            call("tuple_ack", claim_id=claim["claim_id"], claimant=me)
            assert next(m for m in engine.mail if m.id == seeded).state == "acked"
