# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v; scripts/codex/phase3_stub_server.py
# class: U
"""The Phase 3 turn parts run end to end against a fixture ``nexus`` server and real Codex (RDR-268, nexus-c6t9v).

The build has no ``mailbox_peek`` yet, so no :turn part ever executed its assertions against anything. These tests install a
fixture plugin (a ``UserPromptSubmit`` ``mcp_tool`` hook that calls ``mailbox_peek`` on the MCP server ``nexus``) with a user
``[mcp_servers.nexus]`` override that runs ``scripts/codex/phase3_stub_server.py``, and run every turn part against it with a
fixture model. The unit classes cover the stand-in engine's mail contract (``mail_peek.py``), the fixture server over stdio, and
the helpers the fixes added. ``-m slow`` runs the real Codex: every turn part must pass on the correct fixture, and the
breaker, the modified hook, the reload and the straggler check must FAIL on a deliberately broken one.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from tests._settle import settle

if os.name == "nt":  # the harness drives POSIX Codex homes (pwd, process groups, ps)
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_catalog as catalog  # noqa: E402
import phase3_checks as cli  # noqa: E402
import phase3_ctx as ctxm  # noqa: E402
import phase3_engine as engine_mod  # noqa: E402
import phase3_fixture as fixture  # noqa: E402
import phase3_home as home  # noqa: E402
import phase3_mcp as mcp_mod  # noqa: E402
import phase3_runs as runs  # noqa: E402
import phase3_runs_hook as hook_runs  # noqa: E402
import phase3_runs_write as write_runs  # noqa: E402
from phase3_model import NotImplementedPart, Status  # noqa: E402
from phase3_requests import ModelCall  # noqa: E402

STUB = ROOT / "scripts" / "codex" / "phase3_stub_server.py"
LIFE = 3600.0
HEX64 = re.compile(r"[a-f0-9]{64}")
CREATED_AT = re.compile(r"[0-9T:.+\-Z]{10,40}")


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def step(self, seconds: float) -> None:
        self.now += seconds


def _engine() -> engine_mod.StubIdentityEngine:
    return engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())


def _mint(engine: engine_mod.StubIdentityEngine) -> dict[str, Any]:
    return engine.handle("POST", "/v1/identity", None, {})[1]


def _send(engine: engine_mod.StubIdentityEngine, sender: dict[str, Any], to: str, body: str = "x") -> str:
    return engine.handle("POST", "/v1/tuples/out", sender["identity_token"],
                         {"subspace": f"mailbox/{to}", "keys": {"to": to}, "body": body})[1]["id"]


# -- the stand-in engine's mailbox contract (src/nexus/mcp/mail_peek.py) --------------------------------------------------


class TestMailboxContract:
    def test_the_read_route_matches_exactly_the_peek_route(self) -> None:
        assert engine_mod.READ_ROUTE.fullmatch("/v1/tuples/mailbox_peek")
        for other in ("/v1/mailbox/peek", "/v1/tuples/mailbox_peeks", "/v1/tuples/mailbox", "/peek"):
            assert not engine_mod.READ_ROUTE.fullmatch(other)

    def test_the_answer_is_exactly_messages_with_four_keys_and_64_hex_ids(self) -> None:
        engine = _engine()
        a, b = _mint(engine), _mint(engine)
        sent = [_send(engine, b, "i101", f"m{n}") for n in range(3)]
        status, answer = engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {})
        assert status == 200 and set(answer) == {"messages"}
        assert [m["id"] for m in answer["messages"]] == sent
        for ref in answer["messages"]:
            assert set(ref) == {"id", "created_at", "from", "sender_session"} and HEX64.fullmatch(ref["id"])
            assert CREATED_AT.fullmatch(ref["created_at"]) and ref["from"] == "i102"
        assert [m["created_at"] for m in answer["messages"]] == sorted(m["created_at"] for m in answer["messages"])

    def test_a_window_is_eight_and_the_since_cursor_resumes_after_the_last_row(self) -> None:
        engine = _engine()
        a, b = _mint(engine), _mint(engine)
        sent = [_send(engine, b, "i101", f"m{n}") for n in range(10)]
        first = engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {})[1]["messages"]
        assert [m["id"] for m in first] == sent[:8]
        cursor = {"created_at": first[-1]["created_at"], "id": first[-1]["id"]}
        rest = engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {"since": cursor})[1]["messages"]
        assert [m["id"] for m in rest] == sent[8:]
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {"since": {
            "created_at": rest[-1]["created_at"], "id": rest[-1]["id"]}})[1] == {"messages": []}

    def test_only_the_tokens_own_mail_is_served_and_no_token_gets_none(self) -> None:
        engine = _engine()
        a, b = _mint(engine), _mint(engine)
        _send(engine, a, "i102")
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {})[1] == {"messages": []}
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", None, {})[0] == 403  # IdentityFence.requireMailboxReader: a token or nothing
        assert len(engine.handle("POST", "/v1/tuples/mailbox_peek", b["identity_token"], {})[1]["messages"]) == 1

    def test_version_says_whether_the_engine_has_the_route_and_can_say_it_does_not(self) -> None:
        engine = _engine()
        assert engine.handle("GET", "/version", None)[1]["mailbox_peek_supported"] is True
        engine.peek_supported = False
        assert engine.handle("GET", "/version", None)[1]["mailbox_peek_supported"] is False

    def test_down_answers_503_on_the_read_route_and_on_version(self) -> None:
        engine = _engine()
        a = _mint(engine)
        engine.mode = "down"
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {})[0] == 503
        assert engine.handle("GET", "/version", None)[0] == 503

    def test_slow502_holds_the_request_then_answers_502_over_a_socket(self) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE, slow_s=0.4) as engine:
            engine.mode = "slow502"
            request = urllib.request.Request(f"http://127.0.0.1:{engine.port}/v1/tuples/mailbox_peek", data=b"{}", method="POST")
            started = time.monotonic()
            with pytest.raises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            assert caught.value.code == 502 and time.monotonic() - started >= 0.35
            assert engine.requests  # the attempt was recorded

    def test_an_ack_consumes_a_message_and_a_read_or_a_claim_does_not(self) -> None:
        engine = _engine()
        a, b = _mint(engine), _mint(engine)
        msg = _send(engine, b, "i101")
        pattern = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}}
        engine.handle("POST", "/v1/tuples/rd", a["identity_token"], {**pattern, "n": 3})
        assert engine.pending("i101")
        _, claim = engine.handle("POST", "/v1/tuples/in", a["identity_token"], {**pattern, "claimant": "i101", "lease_s": 30})
        assert claim["tuple"]["id"] == msg and engine.mail[0].state == "claimed" and not engine.pending("i101")
        # the engine's read condition is consumed_at IS NULL: the claimed message is still there for a read and a peek
        assert [m["id"] for m in engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {})[1]["messages"]] == [msg]
        engine.handle("POST", "/v1/tuples/ack", a["identity_token"], {"claim_id": claim["claim_id"], "claimant": "i101"})
        assert engine.mail[0].state == "acked" and engine.mail[0].consumed
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {})[1] == {"messages": []}

    def test_a_route_the_stand_in_does_not_serve_in_a_window_is_listed_for_that_window_only(self) -> None:
        engine = _engine()
        engine.handle("POST", "/v1/old/route", None, {})
        mark = len(engine.unrouted)
        engine.handle("POST", "/v1/new/route", None, {})
        assert engine.unrouted_since(mark) == ["POST /v1/new/route"] and len(engine.unrouted) == 2


# -- the fixture server over stdio ---------------------------------------------------------------------------------------


THREAD = "019b0000-aaaa-7bbb-8ccc-0000000000aa"


def _server(engine: engine_mod.StubIdentityEngine, tmp_path: Path, **env: str) -> mcp_mod.McpStdio:
    base = {"PATH": os.environ.get("PATH", ""), "NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(engine.port),
            "STUB_READ_DEADLINE": "0.4", **env}
    server = mcp_mod.McpStdio([sys.executable, str(STUB)], base, tmp_path)
    server.initialize()
    return server


def _peek(server: mcp_mod.McpStdio, thread: str | None = THREAD) -> str:
    meta = {"threadId": thread} if thread else None
    return mcp_mod.tool_text(server.reply(server.call_async("mailbox_peek", meta=meta), 10))


def _context(text: str) -> str:
    return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""


class TestFixtureServer:
    def test_a_thread_is_bound_on_its_first_call_and_a_reference_is_shown_once(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path) as server:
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
            assert "cannot list mailbox references" in _context(_peek(server))
            assert _peek(server) == ""
            assert not [r for r in engine.requests if r.path.endswith("mailbox_peek")]

    def test_three_failures_open_the_breaker_and_it_stops_asking_the_engine(self, tmp_path: Path) -> None:
        with _engine_socket() as engine, _server(engine, tmp_path, STUB_SKIP_S="0.6") as server:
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
            _peek(server)
            _peek(server)
            assert len({i.identity for i in engine.issued}) == 1  # the first two peeks keep the thread's identity
            _peek(server)
            assert len({i.identity for i in engine.issued}) == 2

    def test_a_broken_server_retries_after_its_read_deadline_and_a_correct_one_does_not(self, tmp_path: Path) -> None:
        def requests_after_a_hung_peek(**env: str) -> int:
            with _engine_socket() as engine, _server(engine, tmp_path, **env) as server:
                _peek(server)  # binds and learns the capability while the engine is healthy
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
            call = lambda name, **a: mcp_mod.tool_text(server.reply(server.call_async(name, a, meta={"threadId": THREAD}), 10))  # noqa: E731
            sent = json.loads(call("mailbox_send", to="i555", body="hello"))
            me = sent["from"]
            seeded = engine.deliver(me, "i900", "to me")
            assert seeded in call("tuple_rd", subspace=f"mailbox/{me}", keys_pattern={"to": me}, n=3)
            claim = json.loads(call("tuple_in", subspace=f"mailbox/{me}", keys_pattern={"to": me}, claimant=me, lease_s=30))
            assert claim["tuple"]["id"] == seeded
            call("tuple_ack", claim_id=claim["claim_id"], claimant=me)
            assert next(m for m in engine.mail if m.id == seeded).state == "acked"


def _engine_socket() -> engine_mod.StubIdentityEngine:
    return engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0)


# -- the helpers the fixes added -----------------------------------------------------------------------------------------


class TestIdentityWindow:
    def test_two_identities_in_the_engine_pass_when_every_read_is_the_codex_threads(self) -> None:
        engine = _engine()
        codex, peer = _mint(engine), _mint(engine)  # the peer's identity is in engine.issued too
        _send(engine, peer, "i101")
        engine.handle("POST", "/v1/tuples/mailbox_peek", codex["identity_token"], {})
        assert ctxm.only_identity(engine, "i101", 0.0, "x") == 1

    def test_a_read_under_another_identity_fails(self) -> None:
        engine = _engine()
        codex, other = _mint(engine), _mint(engine)
        engine.handle("POST", "/v1/tuples/mailbox_peek", codex["identity_token"], {})
        engine.handle("POST", "/v1/tuples/mailbox_peek", other["identity_token"], {})
        with pytest.raises(AssertionError, match="i102"):
            ctxm.only_identity(engine, "i101", 0.0, "after the reload")

    def test_a_read_with_no_token_fails_and_no_read_at_all_fails(self) -> None:
        engine = _engine()
        _mint(engine)
        with pytest.raises(AssertionError, match="no mailbox read"):
            ctxm.only_identity(engine, "i101", 0.0, "x")
        engine.handle("POST", "/v1/tuples/mailbox_peek", None, {})
        with pytest.raises(AssertionError, match="None"):
            ctxm.only_identity(engine, "i101", 0.0, "x")

    def test_only_the_window_counts(self) -> None:
        clock = FakeClock()
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
        codex, other = _mint(engine), _mint(engine)
        engine.handle("POST", "/v1/tuples/mailbox_peek", other["identity_token"], {})  # before the window
        clock.step(10)
        engine.handle("POST", "/v1/tuples/mailbox_peek", codex["identity_token"], {})
        assert ctxm.only_identity(engine, "i101", 5.0, "x") == 1

    def test_a_stray_unrouted_request_from_an_earlier_window_does_not_excuse_a_missing_reference(self) -> None:
        engine = _engine()
        engine.handle("POST", "/v1/tuples/old-route", None, {})
        prompt = ctxm.Prompt("t", 0.0, "completed", {"status": "completed", "durationMs": 5}, None, 0.0, "nothing")
        with pytest.raises(AssertionError, match="never reached the model"):
            ctxm.expect_delivery(engine, prompt, "a" * 64, "x", unrouted_before=len(engine.unrouted))
        with pytest.raises(NotImplementedPart):
            ctxm.expect_delivery(engine, prompt, "a" * 64, "x", unrouted_before=0)

    def test_stray_requests_after_a_hung_prompt_count_and_renewals_do_not(self) -> None:
        clock = FakeClock()
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
        engine.mode = "hang"
        clock.now = 5.0
        engine.handle("POST", "/v1/identity/i101/renew", "t", {})
        assert hook_runs.stray_after(engine, 2.0, 10.0) == 0
        clock.now = 6.0
        engine.handle("POST", "/v1/tuples/mailbox_peek", "t", {})
        assert hook_runs.stray_after(engine, 2.0, 10.0) == 1 and hook_runs.stray_after(engine, 6.5, 10.0) == 0


class TestModelAndPrompt:
    NOTICE = '{"n": "Nexus: mail could not be checked."}'
    #: What each request carried: the whole conversation so far, as Codex replays it.
    HISTORY = [['{"a": 1}'], ['{"a": 1}', NOTICE], ['{"a": 1}', NOTICE, '{"b": 2}'], ['{"a": 1}', NOTICE, '{"b": 2}', NOTICE]]

    def _model(self, requests: int) -> fixture.FixtureModel:
        model = fixture.FixtureModel()
        model.items, model.captured = [list(r) for r in self.HISTORY[:requests]], ["x"] * requests
        return model

    def test_a_prompt_sees_only_what_it_added_to_the_conversation(self) -> None:
        assert "could not be checked" in self._model(2).new_since(1)  # prompt 2 made request 2: it added the notice
        later = self._model(3).new_since(2)  # prompt 3 made request 3: the notice is history now, only {"b": 2} is new
        assert "could not be checked" not in later and later == '{"b": 2}'
        assert self._model(4).new_since(4) == ""

    def test_a_notice_that_repeats_on_a_later_prompt_counts_again(self) -> None:
        assert ctxm.Prompt("t", 0, "completed", None, None, None, self._model(4).new_since(3)).notices == 1

    def test_notices_are_counted_per_occurrence(self) -> None:
        prompt = ctxm.Prompt("t", 0, "completed", None, None, None, "mail could not be checked. mail could not be checked.")
        assert prompt.notices == 2 and not ctxm.Prompt("t", 0, "completed", None, None, None, "ok").notices

    def test_a_hook_that_failed_with_zero_duration_did_not_run(self) -> None:
        refused = {"status": "failed", "durationMs": 0, "entries": [{"kind": "error", "text": "plugin contents changed; hook approval required"}]}
        prompt = ctxm.Prompt("t", 0, "completed", refused, None, 0.0, "")
        assert not prompt.hook_ran and prompt.hook_status == "failed"
        assert ctxm.Prompt("t", 0, "completed", {"status": "completed", "durationMs": 3}, None, 0.0, "").hook_ran

    def test_the_prompt_reads_the_peek_hook_by_key_not_the_first_hook(self, tmp_path: Path) -> None:
        class FakeApp:
            def __init__(self) -> None:
                self.events: list[dict[str, Any]] = []
                self.done = {"method": "turn/completed", "params": {"threadId": "T", "turn": {"status": "completed"}}}

            def rpc(self, method: str, params: dict[str, Any] | None = None, **_: Any) -> Any:
                if method == "hooks/list":
                    return {"data": [{"hooks": [
                        {"source": "plugin", "eventName": "userPromptSubmit", "tool": "other", "sourcePath": "/p/one", "displayOrder": 0},
                        {"source": "plugin", "eventName": "userPromptSubmit", "tool": "mailbox_peek", "sourcePath": "/p/two", "displayOrder": 1}]}]}
                for order, path, status in ((0, "/p/one", "failed"), (1, "/p/two", "completed")):
                    self.events.append({"method": "hook/completed", "_at": 1.0, "params": {"run": {
                        "eventName": "userPromptSubmit", "sourcePath": path, "displayOrder": order, "status": status, "durationMs": 7}}})
                return {}

            def until(self, match: Any, seconds: float | None = None) -> dict[str, Any]:
                return self.done

        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={})
        prompt = ctxm.TurnSession(ctx, sb, FakeApp(), fixture.FixtureModel(), "T", {}, "n").prompt("hi")  # type: ignore[arg-type]
        assert prompt.hook_status == "completed" and prompt.latency_s == 0.007
        assert ctx.latencies == [{"session": "n", "prompt": "hi", "hook": "completed", "latency_s": 0.007}]

    def test_the_prompt_floors_every_call_at_the_hooks_end_and_records_the_calls_it_saw(self, tmp_path: Path) -> None:
        """No call of the model began before the prompt's hook ended: ``prompt()`` floors each call there, so a request inside the span of
        a call that Codex reported started before the hook's end is still the hook's."""
        def item(method: str, ident: str, at: float, tool: str = "tuple_in", **extra: Any) -> dict[str, Any]:
            return {"method": method, "_at": at, "params": {"threadId": "T", "item": {
                "id": ident, "type": "mcpToolCall", "server": "nexus", "tool": tool, "status": "completed", "arguments": {}, **extra}}}

        class FakeApp:
            def __init__(self) -> None:
                self.events: list[dict[str, Any]] = []
                self.done = {"method": "turn/completed", "params": {"threadId": "T", "turn": {"status": "completed"}}}

            def rpc(self, method: str, params: dict[str, Any] | None = None, **_: Any) -> Any:
                if method == "turn/start":
                    self.events += [item("item/started", "early", 9.0), item("item/completed", "early", 9.5),
                                    {"method": "hook/completed", "_at": 10.0, "params": {"run": {
                                        "eventName": "userPromptSubmit", "sourcePath": "/p", "displayOrder": 0, "status": "completed",
                                        "durationMs": 5}}},
                                    item("item/started", "late", 11.0, "tuple_rd"), item("item/completed", "late", 12.0, "tuple_rd", status="failed")]
                return {"data": []} if method == "hooks/list" else {}

            def until(self, match: Any, seconds: float | None = None) -> dict[str, Any]:
                return self.done

        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={}, clock=lambda: 8.0)
        session = ctxm.TurnSession(ctx, sb, FakeApp(), fixture.FixtureModel(), "T", {}, "n")  # type: ignore[arg-type]
        prompt = session.prompt("hi")
        assert [(c.id, c.floor_s, c.failed) for c in prompt.tool_calls] == [("early", 10.0, False), ("late", 10.0, True)]
        assert session.tool_calls == list(prompt.tool_calls)
        assert not prompt.tool_calls[0].covers(9.4) and prompt.tool_calls[1].covers(11.5)
        assert ctx.latencies[0]["model_calls"] == [
            {"tool": "tuple_in", "failed": False, "unchecked": False, "from_s": 1.0, "to_s": 1.5, "arguments": []},
            {"tool": "tuple_rd", "failed": True, "unchecked": False, "from_s": 3.0, "to_s": 4.0, "arguments": []}]

    def test_the_latency_table_has_min_median_max_and_never_reads_a_missing_duration_as_zero(self) -> None:
        table = ctxm.latency_table([{"latency_s": 0.2}, {"latency_s": 1.5}, {"latency_s": None}, {"latency_s": 0.4}])
        assert (table["min_s"], table["p50_s"], table["median_s"], table["max_s"]) == (0.2, 0.4, 0.4, 1.5)
        assert table["unmeasured"] == 1 and table["n"] == 4
        assert ctxm.latency_table([])["p50_s"] is None and ctxm.fmt_s(None) == "no duration"

    def test_the_server_config_carries_the_command_arguments_and_the_stub_settings(self) -> None:
        import tomllib  # noqa: PLC0415
        cfg = ctxm.nexus_server_config(["/py", "/stub.py"], {"NX_SERVICE_PORT": "1", "STUB_SKIP_S": "8", "AWS_SECRET": "no"})
        parsed = tomllib.loads(cfg)["mcp_servers"]["nexus"]
        assert parsed["command"] == "/py" and parsed["args"] == ["/stub.py"]
        assert parsed["env"] == {"NX_SERVICE_PORT": "1", "STUB_SKIP_S": "8"}


class TestServerProvenance:
    def _exe(self, directory: Path) -> Path:
        directory.mkdir(parents=True)
        exe = directory / "nx-mcp-codex"
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
        return exe

    def test_a_server_found_only_on_the_ambient_path_is_not_the_builds(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ambient = self._exe(tmp_path / "uvbin")
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        monkeypatch.setattr(sb, "path", lambda: str(ambient.parent))
        assert sb.which("nx-mcp-codex") is None and sb.ambient("nx-mcp-codex") == str(ambient)
        assert "not this build's server" in sb.missing_reason("nx-mcp-codex")
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={})
        with pytest.raises(Exception, match="not this build's server"):
            ctx.server_command()

    def test_a_server_from_bin_dir_or_the_build_is_accepted_and_its_origin_named(self, tmp_path: Path) -> None:
        named, built = self._exe(tmp_path / "named"), self._exe(tmp_path / "built")
        sb = home.Sandbox(work=tmp_path / "work", codex=None, bin_dirs=[named.parent, built.parent], build_bins=[built.parent])
        assert sb.origin_of(str(named)) == "--bin-dir" and sb.origin_of(str(built)) == "build"
        assert sb.which("nx-mcp-codex") == str(named)

    def test_the_report_warns_for_a_server_from_bin_dir_and_for_another_codex(self) -> None:
        caps = home.Capabilities(codex_version="codex-cli 0.178.0-alpha.5", nx_mcp="/x/nx-mcp-codex", nx_mcp_version="8.9.0",
                                 nx_mcp_origin="--bin-dir")
        warnings = cli.run_warnings(caps)
        assert any("0.177.4" in w for w in warnings) and any("8.9.0" in w and "--bin-dir" in w for w in warnings)
        assert not cli.run_warnings(home.Capabilities(codex_version="codex-cli 0.177.4", nx_mcp_origin="build"))


class TestRunGuards:
    def test_an_auth_file_without_the_real_model_is_rejected_at_parse_time_and_by_run(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        auth = tmp_path / "auth.json"
        auth.write_text("{}")
        with pytest.raises(SystemExit):
            cli.parse_args(["--build", str(tmp_path), "--auth-file", str(auth)])
        assert "--real-model" in capsys.readouterr().err
        args = cli.parse_args(["--build", str(tmp_path), "--auth-file", str(auth), "--real-model"])
        args.real_model = False
        with pytest.raises(home.HomeError, match="--real-model"):
            cli.run(args)

    def test_an_error_report_carries_the_ledger_read_before_cleanup(self, tmp_path: Path) -> None:
        args = cli.parse_args(["--build", str(tmp_path)])
        exc = RuntimeError("boom")
        exc.phase3_auth = {"auth": {"used": True, "refreshed": True}, "auth_refreshed": True, "warnings": ["refreshed"]}  # type: ignore[attr-defined]
        out = cli.error_report(exc, args)
        assert out["auth_refreshed"] is True and out["warnings"] == ["refreshed"]

    def test_an_error_report_never_claims_no_refresh_for_a_credential_it_did_not_read(self, tmp_path: Path) -> None:
        args = cli.parse_args(["--build", str(tmp_path), "--auth-file", str(tmp_path / "a"), "--real-model"])
        out = cli.error_report(RuntimeError("boom"), args)
        assert out["auth_refreshed"] is None and out["warnings"]
        assert cli.error_report(RuntimeError("boom"), cli.parse_args(["--build", str(tmp_path)]))["auth_refreshed"] is False

    def test_a_failed_run_attaches_the_ledger_it_read_before_cleanup(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        market = fixture.write_peek_marketplace(tmp_path / "mk", STUB)
        auth = tmp_path / "auth.json"
        auth.write_bytes(b"token")
        args = cli.parse_args(["--build", str(market), "--auth-file", str(auth), "--real-model", "--work-dir", str(tmp_path),
                               "--codex-bin", str(tmp_path / "codex")])
        (tmp_path / "codex").write_text("#!/bin/sh\nexit 1\n")
        (tmp_path / "codex").chmod(0o755)
        with pytest.raises(Exception) as caught:  # noqa: PT011  (the fake codex fails the install; the type is not the point)
            cli.run(args)
        report = cli.error_report(caught.value, args)
        assert report["auth"]["used"] is True and report["auth_refreshed"] is False  # read from the ledger, not assumed

    def _credential_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy_error: BaseException,
                        ledger: Any) -> tuple[Any, list[bool]]:
        """A run whose sandbox copies the credential, then fails with ``copy_error``: the ledger is what ``ledger`` answers."""
        codex = tmp_path / "codex"
        codex.write_text("#!/bin/sh\n")
        codex.chmod(0o755)
        cleaned: list[bool] = []

        class Ledger:
            def report(self) -> dict[str, Any]:
                if isinstance(ledger, BaseException):
                    raise ledger
                return ledger

        class Box:
            def __init__(self) -> None:
                self.ledger = Ledger()

            def copy_auth(self, path: Path) -> None:
                raise copy_error

            def cleanup(self) -> None:
                cleaned.append(True)
        monkeypatch.setattr(cli.Sandbox, "create", staticmethod(lambda *a, **k: Box()))
        monkeypatch.setattr(cli, "detect_source", lambda path: home.BuildSource("marketplace", tmp_path))
        auth = tmp_path / "auth.json"
        auth.write_text("{}")
        return cli.parse_args(["--build", str(tmp_path), "--codex-bin", str(codex), "--auth-file", str(auth), "--real-model"]), cleaned

    def test_an_interrupt_reads_the_ledger_before_the_copies_are_removed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        args, cleaned = self._credential_run(tmp_path, monkeypatch, KeyboardInterrupt(), {"refreshed": True, "origin_changed": False})
        with pytest.raises(KeyboardInterrupt) as caught:
            cli.run(args)
        assert caught.value.phase3_auth["auth_refreshed"] is True and cleaned == [True]  # type: ignore[attr-defined]
        assert cli.error_report(caught.value, args)["auth_refreshed"] is True

    def test_main_leaves_a_json_record_and_exits_130_on_an_interrupt(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def interrupted(args: Any) -> Any:
            raise KeyboardInterrupt

        monkeypatch.setattr(cli, "run", interrupted)
        target = tmp_path / "out" / "r.json"
        assert cli.main(["--build", str(tmp_path), "--json", str(target)]) == 130
        record = json.loads(target.read_text())
        assert record["error"]["type"] == "KeyboardInterrupt" and record["summary"]["overall"] == "fail"

    def test_an_unreadable_ledger_does_not_replace_the_error_that_ended_the_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        args, cleaned = self._credential_run(tmp_path, monkeypatch, RuntimeError("the install failed"), OSError("copy unreadable"))
        with pytest.raises(RuntimeError, match="the install failed") as caught:
            cli.run(args)
        report = cli.error_report(caught.value, args)
        assert report["error"]["message"] == "the install failed" and report["auth_refreshed"] is None and cleaned == [True]
        assert "could not be read" in report["warnings"][0] and "OSError" in report["warnings"][0]

    def test_a_run_rejected_before_any_copy_says_no_copy_was_made(self, tmp_path: Path) -> None:
        auth = tmp_path / "auth.json"
        auth.write_text("{}")
        args = cli.parse_args(["--build", str(tmp_path), "--auth-file", str(auth), "--real-model"])
        args.real_model = False
        with pytest.raises(home.HomeError) as caught:
            cli.run(args)
        report = cli.error_report(caught.value, args)
        assert report["auth"]["used"] is False and report["auth"]["copies"] == 0 and report["auth_refreshed"] is False
        assert "no credential was copied" in report["warnings"][0] and "unknown" not in report["warnings"][0]

    def test_a_dry_run_makes_no_primary_directory_and_the_part_skips_with_the_reason(self, tmp_path: Path) -> None:
        parent = tmp_path / "output"
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={}, dry_run=True, primary_parent=parent)
        write_runs.check_rejected_write(ctx)
        result = next(r for r in ctx.results if r.id == "rejected-write:sandbox")
        assert result.status == Status.SKIP and "dry-run" in result.reason and not parent.exists()

    def test_a_primary_under_the_users_codex_home_is_refused_before_anything_is_made(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(home, "user_codex_homes", lambda real_home=None: [tmp_path / "dot-codex"])
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={}, primary_parent=tmp_path / "dot-codex" / "primaries")
        write_runs.check_rejected_write(ctx)
        result = next(r for r in ctx.results if r.id == "rejected-write:sandbox")
        assert result.status == Status.SKIP and not (tmp_path / "dot-codex").exists()

    def test_the_hook_edit_changes_the_hooks_own_script_not_an_unrelated_one(self, tmp_path: Path) -> None:
        root = runs.write_fixture_marketplace(tmp_path / "fx") / "probe"
        (root / "a-unrelated.sh").write_text("#!/bin/sh\n")
        entry = _entry(root, "user_prompt_submit", 0, 0, command=f'sh "{root}/hooks/probe.sh"')
        runs.edit_prompt_hook(entry)
        assert "edited" in (root / "hooks/probe.sh").read_text() and (root / "a-unrelated.sh").read_text() == "#!/bin/sh\n"

    def test_an_mcp_tool_hook_has_no_script_so_its_own_timeout_is_edited(self, tmp_path: Path) -> None:
        root = fixture.write_peek_marketplace(tmp_path / "pk", STUB) / "probe"
        before = json.loads((root / "hooks/hooks.json").read_text())
        what = runs.edit_prompt_hook(_entry(root, "user_prompt_submit", 0, 0, tool="mailbox_peek"))
        after = json.loads((root / "hooks/hooks.json").read_text())
        assert "timeout" in what and after != before
        assert after["hooks"]["UserPromptSubmit"][0]["hooks"][0]["timeout"] == before["hooks"]["UserPromptSubmit"][0]["hooks"][0]["timeout"] + 1


def _entry(root: Path, event: str, group: int, position: int, *, tool: str | None = None, command: str | None = None) -> dict[str, Any]:
    """A ``hooks/list`` entry as Codex 0.178 writes it: the key carries the event, the group and the position in ``hooks.json``."""
    return {"key": f"probe@p3-peek:hooks/hooks.json:{event}:{group}:{position}", "eventName": "".join(
        w.capitalize() if i else w for i, w in enumerate(event.split("_"))), "handlerType": "mcpTool" if tool else "command", "tool": tool,
        "command": command, "sourcePath": str(root / "hooks/hooks.json"), "source": "plugin", "displayOrder": group + position}


class TestMultiHookBuild:
    """A build with more than one hook (RDR-268 Steps 7 and 11 add SessionStart and PreToolUse hooks): the edit and the trust
    assertion belong to the ``mailbox_peek`` prompt hook, not to whichever hook comes first."""

    def _plugin(self, tmp_path: Path) -> Path:
        return fixture.write_peek_marketplace(tmp_path / "mk", STUB, extra_hooks=True) / "probe"

    def _listed(self, root: Path) -> list[dict[str, Any]]:
        script = f'sh "{root}/hooks/other.sh"'
        return [_entry(root, "session_start", 0, 0, command=script), _entry(root, "user_prompt_submit", 0, 0, command=script),
                _entry(root, "user_prompt_submit", 0, 1, tool="mailbox_peek")]

    def test_the_prompt_hook_is_the_one_that_calls_mailbox_peek_not_the_first_prompt_hook(self, tmp_path: Path) -> None:
        listed = self._listed(self._plugin(tmp_path))
        assert runs.prompt_hook_entry(listed)["tool"] == "mailbox_peek"
        assert runs.prompt_hook_entry([listed[0], listed[1]])["key"].endswith("user_prompt_submit:0:0")  # one prompt hook: that one

    def test_two_prompt_hooks_and_none_calls_mailbox_peek_is_ambiguous_not_a_guess(self, tmp_path: Path) -> None:
        root = self._plugin(tmp_path)
        other = _entry(root, "user_prompt_submit", 0, 1, command="sh x")
        with pytest.raises(AssertionError, match="ambiguous"):
            runs.prompt_hook_entry([self._listed(root)[1], other])

    def test_the_edit_changes_the_peek_hooks_own_definition_and_no_other_hook_or_script(self, tmp_path: Path) -> None:
        root = self._plugin(tmp_path)
        before = json.loads((root / "hooks/hooks.json").read_text())
        script = (root / "hooks/other.sh").read_text()
        runs.edit_prompt_hook(runs.prompt_hook_entry(self._listed(root)))
        after = json.loads((root / "hooks/hooks.json").read_text())
        assert after["hooks"]["UserPromptSubmit"][0]["hooks"][1]["timeout"] == before["hooks"]["UserPromptSubmit"][0]["hooks"][1]["timeout"] + 1
        assert after["hooks"]["UserPromptSubmit"][0]["hooks"][0] == before["hooks"]["UserPromptSubmit"][0]["hooks"][0]
        assert after["hooks"]["SessionStart"] == before["hooks"]["SessionStart"] and (root / "hooks/other.sh").read_text() == script

    def test_an_edit_of_an_earlier_command_hook_edits_that_hooks_script_only(self, tmp_path: Path) -> None:
        root = self._plugin(tmp_path)
        before = (root / "hooks/hooks.json").read_text()
        runs.edit_prompt_hook(self._listed(root)[1])
        assert "edited" in (root / "hooks/other.sh").read_text() and (root / "hooks/hooks.json").read_text() == before

    def test_a_key_that_points_at_another_kind_of_hook_is_refused(self, tmp_path: Path) -> None:
        root = self._plugin(tmp_path)
        wrong = _entry(root, "user_prompt_submit", 0, 0, tool="mailbox_peek")  # position 0 is the command hook
        with pytest.raises(AssertionError, match="is not the hook"):
            runs.edit_prompt_hook(wrong)

    def test_the_hook_is_found_again_by_key_and_by_file_and_order(self, tmp_path: Path) -> None:
        listed = self._listed(self._plugin(tmp_path))
        target = listed[2]
        assert runs.same_hook(listed, target) is listed[2]
        moved = [{**h, "key": "renamed:" + h["key"]} for h in listed]
        assert runs.same_hook(moved, target) is moved[2]
        with pytest.raises(AssertionError, match="no longer listed"):
            runs.same_hook([], target)


class TestObservation:
    """What ``--real-model`` observes: the real model's request body is not visible to the harness, so a prompt's input is what
    Codex reports each prompt hook injected (the ``context`` entries of ``hook/completed``)."""

    @staticmethod
    def _completed(entries: list[dict[str, Any]], event: str = "userPromptSubmit", status: str = "completed") -> dict[str, Any]:
        return {"method": "hook/completed", "_at": 1.0, "params": {"run": {"eventName": event, "status": status, "durationMs": 3, "entries": entries}}}

    def test_context_entries_of_prompt_hooks_are_the_input_and_errors_and_other_events_are_not(self) -> None:
        seen = ctxm.hook_context([
            self._completed([{"kind": "context", "text": "Nexus: mail could not be checked."}]),
            self._completed([{"kind": "error", "text": "plugin contents changed; hook approval required"}], status="failed"),
            self._completed([{"kind": "context", "text": "from a session hook"}], event="sessionStart"),
            self._completed([{"kind": "context", "text": "second prompt hook"}]), {"method": "turn/completed", "params": {}}])
        assert ctxm.Prompt("t", 0, "completed", None, None, None, seen).notices == 1
        assert "second prompt hook" in seen and "approval required" not in seen and "session hook" not in seen
        assert ctxm.hook_context([self._completed([])]) == ""

    def _session(self, tmp_path: Path, ctx_kw: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[ctxm.TurnSession, fixture.FixtureModel]:
        class FakeApp:
            def __init__(self) -> None:
                self.events: list[dict[str, Any]] = []

            def rpc(self, method: str, params: dict[str, Any] | None = None, **_: Any) -> Any:
                if method == "hooks/list":
                    return {"data": []}
                self.events.append(TestObservation._completed(entries))
                return {}

            def until(self, match: Any, seconds: float | None = None) -> dict[str, Any]:
                return {"method": "turn/completed", "params": {"threadId": "T", "turn": {"status": "completed"}}}

        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        model = fixture.FixtureModel()
        model.items, model.captured = [['{"fixture": "request"}']], ["x"]
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={}, **ctx_kw)
        return ctxm.TurnSession(ctx, sb, FakeApp(), model, "T", {}, "n"), model  # type: ignore[arg-type]

    def test_a_real_model_run_reads_the_hook_reports_and_ignores_the_fixture_requests_it_never_made(self, tmp_path: Path) -> None:
        session, model = self._session(tmp_path, {"real_model": True}, [{"kind": "context", "text": "Nexus mailbox reference " + "a" * 64}])
        prompt = session.prompt("hi")
        assert "a" * 64 in prompt.model_input and "fixture" not in prompt.model_input
        assert "Codex reported" in prompt.observed_via and "not visible" in session.observed_via

    def test_the_fixture_model_run_reads_the_model_request_and_not_the_hook_report(self, tmp_path: Path) -> None:
        session, _ = self._session(tmp_path, {}, [{"kind": "context", "text": "only the hook says this"}])
        prompt = session.prompt("hi")
        assert "only the hook says this" not in prompt.model_input and prompt.observed_via == "the fixture model's request"

    def test_the_source_can_be_forced_and_a_bad_setting_is_an_error(self, tmp_path: Path) -> None:
        session, _ = self._session(tmp_path, {"model_input_from": "hook"}, [{"kind": "context", "text": "forced"}])
        assert "forced" in session.prompt("hi").model_input and session.ctx.observation == "hook"
        with pytest.raises(ValueError, match="model_input_from"):
            ctxm.Ctx(sb=session.sb, caps=home.Capabilities(), roots={}, model_input_from="both").observation  # noqa: B018

    def test_the_report_says_what_a_real_model_run_observes(self, tmp_path: Path) -> None:
        market = tmp_path / "m"
        real = cli.parameters(cli.parse_args(["--build", str(market), "--real-model"]))["model_input_observed_from"]
        fix = cli.parameters(cli.parse_args(["--build", str(market)]))["model_input_observed_from"]
        assert "hook/completed" in real and "not visible" in real and "request log" in fix


class TestThreadPolicy:
    class App:
        def __init__(self, answer: dict[str, Any]) -> None:
            self.answer, self.sent = answer, []

        def rpc(self, method: str, params: dict[str, Any] | None = None, **_: Any) -> Any:
            self.sent.append((method, params))
            return self.answer

    SB = type("SB", (), {"project": Path("/p")})()

    def test_the_applied_policy_is_read_back_and_a_matching_request_returns_the_thread(self) -> None:
        app = self.App({"thread": {"id": "T1"}, "sandbox": {"type": "workspaceWrite", "networkAccess": False}, "approvalPolicy": "never"})
        thread, policy = ctxm.start_thread(app, self.SB, "workspace-write", "never")  # type: ignore[arg-type]
        assert thread == "T1" and policy == {"requested_sandbox": "workspace-write", "requested_approval": "never",
                                              "applied_sandbox": "workspaceWrite", "applied_approval": "never"}
        assert app.sent[0][1]["sandbox"] == "workspace-write"

    def test_a_wider_sandbox_than_requested_fails_the_part(self) -> None:
        app = self.App({"thread": {"id": "T1"}, "sandbox": {"type": "workspaceWrite"}, "approvalPolicy": "never"})
        with pytest.raises(AssertionError, match="asked for sandbox read-only .* applied sandbox workspaceWrite"):
            ctxm.start_thread(app, self.SB, "read-only", "never")  # type: ignore[arg-type]

    def test_a_different_approval_policy_fails_too(self) -> None:
        app = self.App({"thread": {"id": "T1"}, "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request"})
        with pytest.raises(AssertionError, match="approval on-request"):
            ctxm.start_thread(app, self.SB, "read-only", "never")  # type: ignore[arg-type]

    def test_an_answer_that_reports_no_policy_is_an_error_and_not_a_pass(self) -> None:
        with pytest.raises(AssertionError, match="did not report the policy"):
            ctxm.start_thread(self.App({"thread": {"id": "T1"}}), self.SB, "read-only", "never")  # type: ignore[arg-type]

    def test_the_context_records_every_thread_it_started(self, tmp_path: Path) -> None:
        sb = home.Sandbox(work=tmp_path / "w", codex=None)
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={})
        ctx.thread(self.App({"thread": {"id": "T1"}, "sandbox": {"type": "readOnly"}, "approvalPolicy": "never"}), sb, None, "x")  # type: ignore[arg-type]
        assert ctx.policies == [{"thread": "x", "requested_sandbox": "read-only", "requested_approval": "never",
                                 "applied_sandbox": "readOnly", "applied_approval": "never"}]


class TestCompactionEvidence:
    class Model:
        def __init__(self, requests: int, remote: int) -> None:
            self.requests, self.compactions = requests, remote

        def __len__(self) -> int:
            return self.requests

    def _session(self, observation: str, events: list[dict[str, Any]], requests: int = 1, remote: int = 0) -> Any:
        import types  # noqa: PLC0415
        return types.SimpleNamespace(app=types.SimpleNamespace(events=events), thread="T", model=self.Model(requests, remote),
                                     ctx=types.SimpleNamespace(observation=observation))

    DONE = {"params": {"turn": {"status": "completed"}}}
    ITEM = {"method": "item/completed", "params": {"threadId": "T", "item": {"type": "contextCompaction"}}}

    def test_a_completed_turn_with_a_compaction_item_and_a_model_request_is_evidence(self) -> None:
        text = runs.compaction_evidence(self._session("model", [self.ITEM], requests=2), self.DONE, 0, 1, 0)
        assert "contextCompaction" in text and "1 request(s)" in text

    def test_a_remote_compaction_call_counts_as_the_model_being_asked(self) -> None:
        assert "1 remote-compaction" in runs.compaction_evidence(self._session("model", [self.ITEM], requests=1, remote=1), self.DONE, 0, 1, 0)

    def test_a_turn_that_did_not_complete_is_a_failure(self) -> None:
        with pytest.raises(AssertionError, match="ended failed"):
            runs.compaction_evidence(self._session("model", [self.ITEM]), {"params": {"turn": {"status": "failed", "error": "x"}}}, 0, 0, 0)

    def test_a_completed_turn_that_compacted_nothing_is_a_failure(self) -> None:
        with pytest.raises(AssertionError, match="no contextCompaction item"):
            runs.compaction_evidence(self._session("model", [], requests=2), self.DONE, 0, 1, 0)
        late = [self.ITEM]
        with pytest.raises(AssertionError, match="no contextCompaction item"):  # an item from before the compaction began does not count
            runs.compaction_evidence(self._session("model", late), self.DONE, 1, 0, 0)

    def test_a_reported_compaction_the_model_was_never_asked_for_is_a_failure(self) -> None:
        with pytest.raises(AssertionError, match="saw no request"):
            runs.compaction_evidence(self._session("model", [self.ITEM], requests=1), self.DONE, 0, 1, 0)

    def test_a_real_model_run_rests_on_the_item_alone_and_says_so(self) -> None:
        assert "not visible" in runs.compaction_evidence(self._session("hook", [self.ITEM]), self.DONE, 0, 0, 0)


class TestStubServerState:
    def test_a_created_at_that_is_not_the_wire_shape_is_refused_like_mail_peek_does(self) -> None:
        import phase3_stub_server as stub  # noqa: PLC0415
        good = {"id": "a" * 64, "created_at": "2026-12-15T12:00:01.000000+00:00", "from": "i102", "sender_session": None}
        assert stub.valid({"messages": [good]}) == [good]
        for bad in ("", "yesterday", "x" * 41, 7, None):
            with pytest.raises(ValueError, match="reference shape"):
                stub.valid({"messages": [{**good, "created_at": bad}]})

    def test_counters_survive_concurrent_tool_calls(self) -> None:
        import threading  # noqa: PLC0415

        import phase3_stub_server as stub  # noqa: PLC0415
        server = stub.Server({"STUB_BREAKER_FAILURES": "10000"})

        def hammer() -> None:
            for _ in range(300):
                server.peek(None)
                server.failed(RuntimeError("x"))
        threads = [threading.Thread(target=hammer) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert server.peeks == 2400 and server.failures == 2400


# -- real Codex against the fixture server ------------------------------------------------------------------------------


TURN_PARTS = ("mcp-reload:turn", "resume-compact-fork:compaction", "cold-start:turn", "never-ready:turn", "modified-hook:turn",
              "hooks-disabled:turn", "nexus-unavailable:turn", "hook-timeout:breaker")
CHECKS = (runs.check_mcp_reload, runs.check_resume, runs.check_nexus_unavailable, runs.check_cold_start, runs.check_never_ready,
          runs.check_modified_hook, hook_runs.check_hook_timeout, write_runs.check_hooks_disabled)


def _codex() -> Path | None:
    try:
        return home.locate_codex(None)
    except home.HomeError:
        return None


def run_checks(base: Path, market: Path, checks: tuple[Any, ...], ctx_kw: dict[str, Any] | None = None, **env: str) -> dict[str, Any]:
    """Install the fixture plugin in a throwaway home, probe it like the CLI does, and run ``checks`` against the fixture server.
    ``ctx_kw`` sets context fields (``model_input_from``); ``env`` the fixture server's ``STUB_*`` settings."""
    sb = home.Sandbox.create(_codex(), base=base)
    try:
        source = home.BuildSource("marketplace", market)
        roots = sb.install(source, plugins=["probe"])
        settings = {"STUB_SKIP_S": "8", **env}

        def make() -> ctxm.Ctx:
            return ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots=roots, source=source, server_cmd=(sys.executable, str(STUB)),
                            server_env_extra=settings, breaker_skip_s=8.0, straggler_wait_s=2.5, window_probe_margin_s=2.0, repo_root=ROOT,
                            table=catalog.PART_TABLE, **(ctx_kw or {}))

        ctx = make()
        ctx.caps = cli.probe(sb, roots, make)
        assert ctx.caps.hooks.get("UserPromptSubmit") and "mailbox_peek" in ctx.caps.tools, "the fixture build must declare the hook and the tool"
        for check in checks:
            check(ctx)
        return {"results": {r.id: r for r in ctx.results}, "latency": ctxm.latency_table(ctx.latencies), "policies": ctx.policies}
    finally:
        sb.cleanup()


@pytest.fixture(scope="module")
def peek_market(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return fixture.write_peek_marketplace(tmp_path_factory.mktemp("peek-market") / "market", STUB)


@pytest.fixture(scope="module")
def fixture_run(tmp_path_factory: pytest.TempPathFactory, peek_market: Path) -> dict[str, Any]:
    return run_checks(tmp_path_factory.mktemp("fixture-run"), peek_market, CHECKS)


@pytest.mark.slow
@pytest.mark.skipif(_codex() is None, reason="needs a codex binary")
class TestTurnPartsAgainstTheFixture:
    @pytest.mark.parametrize("part", TURN_PARTS)
    def test_every_turn_part_passes_on_a_correct_fixture(self, fixture_run: dict[str, Any], part: str) -> None:
        result = fixture_run["results"][part]
        assert result.status == Status.PASS, f"{part}: {result.status.value}: {result.reason}"

    def test_the_run_examined_something_and_records_a_latency_table(self, fixture_run: dict[str, Any]) -> None:
        passed = [i for i, r in fixture_run["results"].items() if r.status == Status.PASS]
        table = fixture_run["latency"]
        assert len(passed) >= len(TURN_PARTS) and table["measured"] >= 10, (
            f"{len(passed)} of {len(fixture_run['results'])} parts passed; {table['measured']} measured prompts")

    @pytest.mark.parametrize("env, part, why", [
        ({"STUB_BREAKER": "never"}, "hook-timeout:breaker", "breaker is open, yet the engine saw"),
        ({"STUB_STRAGGLER": "1"}, "hook-timeout:breaker", "began after the 1.5 s read deadline"),
        ({"STUB_SKIP_S": "4"}, "hook-timeout:breaker", "breaker is open, yet the engine saw"),  # a 4 s window against the decided 8 s
        ({"STUB_READ_DEADLINE": "2.2"}, "hook-timeout:breaker", "against a 1.5 s read deadline"),
        ({"STUB_REMINT_AFTER": "2"}, "mcp-reload:turn", "after the reload"),  # the warm and the control peek are fine; the server then loses its identity
        ({"STUB_PEEK_CLAIMS": "1"}, "mcp-reload:turn", "no model tool call explains"),  # a hook that consumes the mail it shows
        ({"STUB_PEEK_CLAIMS": "1"}, "nexus-unavailable:turn", "no model tool call explains"),
    ])
    def test_a_deliberately_broken_fixture_fails(self, tmp_path: Path, peek_market: Path, env: dict[str, str], part: str, why: str) -> None:
        checks = {"hook-timeout:breaker": (hook_runs.check_hook_timeout,), "mcp-reload:turn": (runs.check_mcp_reload,),
                  "nexus-unavailable:turn": (runs.check_nexus_unavailable,)}[part]
        result = run_checks(tmp_path, peek_market, checks, **env)["results"][part]
        assert result.status == Status.FAIL and why in result.reason, f"{part}: {result.status.value}: {result.reason}"

    def test_mail_the_model_itself_claims_after_the_hook_showed_it_is_no_failure_and_is_reported(self, tmp_path: Path, peek_market: Path,
                                                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
        """A model that follows the mailbox skill claims the message with ``tuple_in`` once the hook has shown it. The fixture model
        offers no tools to Codex, so the test plays the model: after the prompt it sends the claim as the thread's identity and
        records the tool call Codex would report. The hook's peek left the message pending for that claim, so the part passes, and it
        says which request took the message and that the model made it."""
        engines: list[Any] = []

        class Recording(engine_mod.StubIdentityEngine):
            def __init__(self, **kw: Any) -> None:
                super().__init__(**kw)
                engines.append(self)

        real_prompt = ctxm.TurnSession.prompt

        def prompt(self: Any, text: str, **kw: Any) -> Any:
            out = real_prompt(self, text, **kw)
            if text == "check mail after the reload":
                engine = engines[-1]
                began = time.monotonic()
                engine.handle("POST", "/v1/tuples/in", engine.issued[0].token, {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"},
                                                               "claimant": "i101", "lease_s": 30})
                self.tool_calls.append(ModelCall("tuple_in", began, time.monotonic(), "call_x", floor_s=began))
            return out

        monkeypatch.setattr(runs, "StubIdentityEngine", Recording)
        monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,))["results"]["mcp-reload:turn"]
        assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
        assert "took it itself" in result.reason and "through its tool tuple_in" in result.reason

    def test_a_hook_that_still_runs_after_the_edit_fails_the_modified_hook_part(self, tmp_path: Path, peek_market: Path,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runs, "edit_prompt_hook", lambda entry: "an edit that changed nothing")  # Codex keeps trusting the hook
        result = run_checks(tmp_path, peek_market, (runs.check_modified_hook,))["results"]["modified-hook:turn"]
        assert result.status == Status.FAIL and "hook completed" in result.reason, result.reason


    def test_the_turn_parts_that_read_the_models_input_pass_when_it_is_read_from_the_hook_reports(self, tmp_path: Path, peek_market: Path) -> None:
        """What ``--real-model`` observes, run against the fixture model: the input is read from the hook's own ``context`` entries
        and the fixture model's request log is ignored. Every delivery, notice and not-delivered assertion must still hold."""
        checks = (runs.check_mcp_reload, runs.check_resume, runs.check_nexus_unavailable, runs.check_modified_hook, hook_runs.check_hook_timeout)
        out = run_checks(tmp_path, peek_market, checks, ctx_kw={"model_input_from": "hook"})["results"]
        for part in ("mcp-reload:turn", "resume-compact-fork:compaction", "nexus-unavailable:turn", "modified-hook:turn", "hook-timeout:breaker"):
            assert out[part].status == Status.PASS, f"{part}: {out[part].status.value}: {out[part].reason}"
        assert "context entries Codex reported" in out["mcp-reload:turn"].reason
        assert "not visible" in out["resume-compact-fork:compaction"].reason  # the compaction rests on Codex's item alone

    def test_a_build_with_several_hooks_edits_and_reads_the_peek_hook(self, tmp_path: Path) -> None:
        market = fixture.write_peek_marketplace(tmp_path / "multi" / "market", STUB, extra_hooks=True)
        (tmp_path / "run").mkdir()
        out = run_checks(tmp_path / "run", market, (runs.check_modified_hook,))["results"]
        for part in ("modified-hook:codex-control", "modified-hook", "modified-hook:turn"):
            assert out[part].status == Status.PASS, f"{part}: {out[part].status.value}: {out[part].reason}"
        assert "user_prompt_submit:0:1" in out["modified-hook"].reason and "2 other hook(s)" in out["modified-hook"].reason
        assert "user_prompt_submit:0:1" in out["modified-hook:turn"].reason and "did not run" in out["modified-hook:turn"].reason

    def test_the_applied_sandbox_is_read_back_and_the_reload_runs_workspace_write(self, fixture_run: dict[str, Any]) -> None:
        by_thread = {p["thread"]: p for p in fixture_run["policies"]}
        assert by_thread["mcp-reload"]["requested_sandbox"] == "workspace-write"
        assert by_thread["mcp-reload"]["applied_sandbox"] == "workspaceWrite" and by_thread["mcp-reload"]["applied_approval"] == "never"
        assert by_thread["reload-turn"]["applied_sandbox"] == "workspaceWrite" and by_thread["breaker"]["applied_sandbox"] == "readOnly"
        assert "workspaceWrite" in fixture_run["results"]["mcp-reload"].reason and "workspaceWrite" in fixture_run["results"]["mcp-reload:turn"].reason
        turn = fixture_run["results"]["mcp-reload:turn"].reason
        assert "stayed pending" in turn and "confirmed sender" in turn and "generation matched before and after the reload" in turn


# -- RDR-268 Step 16 (nexus-c6t9v.3.7): resume, second thread, fork, stale binding, interrupt, child under a read-only parent ------


STEP16_PARTS = ("resume-compact-fork:resume", "resume-compact-fork:fork-second-thread", "resume-compact-fork:stale-binding",
                "resume-compact-fork:interrupt", "resume-compact-fork:child-read-only")


@pytest.fixture(scope="module")
def step16_run(tmp_path_factory: pytest.TempPathFactory, peek_market: Path) -> dict[str, Any]:
    return run_checks(tmp_path_factory.mktemp("step16-run"), peek_market, (runs.check_resume,))


@pytest.mark.slow
@pytest.mark.skipif(_codex() is None, reason="needs a codex binary")
class TestStep16AgainstTheFixture:
    @pytest.mark.parametrize("part", STEP16_PARTS)
    def test_every_step16_part_passes_on_a_correct_fixture(self, step16_run: dict[str, Any], part: str) -> None:
        result = step16_run["results"][part]
        assert result.status == Status.PASS, f"{part}: {result.status.value}: {result.reason}"

    def test_the_resume_part_says_it_checked_a_loaded_and_an_unloaded_thread(self, step16_run: dict[str, Any]) -> None:
        reason = step16_run["results"]["resume-compact-fork:resume"].reason
        assert "loaded: thread/resume in place" in reason and "unloaded:" in reason and "new App Server" in reason

    def test_the_child_under_a_read_only_parent_is_read_only_and_reads_its_own_identity(self, step16_run: dict[str, Any]) -> None:
        by_thread = {p["thread"]: p for p in step16_run["policies"]}
        assert by_thread["child"]["applied_sandbox"] == "readOnly" and by_thread["child-parent"]["applied_sandbox"] == "readOnly"

    def test_a_second_thread_that_reads_the_owners_mailbox_fails_the_denial(self, tmp_path: Path, peek_market: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
        def window_for_anyone(self: Any, owner: str | None, body: Any) -> list[dict[str, Any]]:
            return [{"id": m.id, "created_at": m.created_at, "from": m.sender, "sender_session": None}
                    for m in self.mail if not m.consumed and m.state == "pending"][:engine_mod.MAX_REFERENCES]

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "_window", window_for_anyone)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:fork-second-thread"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"

    def test_a_stale_binding_whose_final_check_still_serves_rows_fails(self, tmp_path: Path, peek_market: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
        def finish_ignoring_supersession(self: Any, token: str, body: Any) -> tuple[int, dict[str, Any]]:
            return 200, {"messages": self._window(self.token_identity(token), body)}

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "finish_read", finish_ignoring_supersession)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:stale-binding"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"

    def test_an_interrupt_whose_read_consumes_the_mail_fails(self, tmp_path: Path, peek_market: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
        real_window = engine_mod.StubIdentityEngine._window

        def window_and_consume(self: Any, owner: str | None, body: Any) -> list[dict[str, Any]]:
            rows = real_window(self, owner, body)
            for m in self.mail:
                if m.id in {r["id"] for r in rows}:
                    m.state, m.claimant = "claimed", "phase3-broken"
            return rows

        monkeypatch.setattr(engine_mod.StubIdentityEngine, "_window", window_and_consume)
        result = run_checks(tmp_path, peek_market, (runs.check_resume,))["results"]["resume-compact-fork:interrupt"]
        assert result.status == Status.FAIL, f"{result.status.value}: {result.reason}"


class TestFixtureModelHold:
    def test_a_held_reply_is_recorded_on_arrival_and_answered_only_after_release(self) -> None:
        with fixture.FixtureModel() as model:
            model.hold()
            got: list[int] = []

            def call() -> None:
                req = urllib.request.Request(f"http://127.0.0.1:{model.port}/v1/responses", data=b'{"model": "x", "input": []}',
                                             headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=20) as resp:
                    got.append(resp.status)

            thread = threading.Thread(target=call)
            thread.start()
            end = time.monotonic() + 10
            while len(model) == 0 and time.monotonic() < end:
                time.sleep(0.02)
            time.sleep(0.2)
            assert len(model) == 1 and not got, "the request is recorded when it arrives and not answered while held"
            model.release()
            thread.join(10)
            assert got == [200]


class TestReloadSenderAndGeneration:
    """RDR-268 Step 14 (nexus-c6t9v.3.5): the reference that reaches the prompt after an unchanged-config reload names a confirmed
    sender (no ``unverified`` or ``unattested`` suffix), and the identity's generation is the same before and after the reload."""

    def test_the_reload_part_reports_a_confirmed_sender_and_the_same_generation(self, tmp_path: Path, peek_market: Path) -> None:
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,))["results"]["mcp-reload:turn"]
        assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
        assert "confirmed sender" in result.reason and "generation matched before and after the reload" in result.reason, result.reason

    def test_an_unverified_sender_after_the_reload_fails_the_part(self, tmp_path: Path, peek_market: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
        """The reference's writer stamp names a session the engine has no record of (a UUID no identity ever bound), so the
        sender cannot be confirmed: the label is unverified, and the part must fail rather than call the reference delivered."""
        monkeypatch.setattr(engine_mod.StubIdentityEngine, "_session_of", lambda self, identity: "00000000-0000-5000-8000-00000000dead")
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,))["results"]["mcp-reload:turn"]
        assert result.status == Status.FAIL and "confirmed sender" in result.reason, f"{result.status.value}: {result.reason}"

    def test_a_forced_re_mint_after_the_reload_fails_the_unchanged_generation_assert(self, tmp_path: Path, peek_market: Path,
                                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
        """A re-mint of the thread's identity after the reload (another holder takes it over, so the stand-in moves it to a new
        generation) must fail the unchanged-generation assert: the generation read after the prompt is the one the engine now holds."""
        engines: list[Any] = []

        class Recording(engine_mod.StubIdentityEngine):
            def __init__(self, **kw: Any) -> None:
                super().__init__(**kw)
                engines.append(self)

        real_generation = runs.identity_generation
        reads: list[int] = []

        def forced(engine: Any, who: str) -> int:
            reads.append(1)
            if len(reads) == 2:  # the read after the reload: the identity has been re-minted under another holder
                engine.supersede(who)
            return real_generation(engine, who)

        monkeypatch.setattr(runs, "StubIdentityEngine", Recording)
        monkeypatch.setattr(runs, "identity_generation", forced)
        result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,))["results"]["mcp-reload:turn"]
        assert result.status == Status.FAIL and "generation changed across the reload" in result.reason and "1 before" in result.reason, (
            f"{result.status.value}: {result.reason[:300]}")