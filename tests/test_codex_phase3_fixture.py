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
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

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
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", None, {})[1] == {"messages": []}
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

    def test_a_claim_and_an_ack_consume_a_message_and_a_read_does_not(self) -> None:
        engine = _engine()
        a, b = _mint(engine), _mint(engine)
        msg = _send(engine, b, "i101")
        pattern = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}}
        engine.handle("POST", "/v1/tuples/rd", a["identity_token"], {**pattern, "n": 3})
        assert engine.pending("i101")
        _, claim = engine.handle("POST", "/v1/tuples/in", a["identity_token"], {**pattern, "claimant": "i101", "lease_s": 30})
        assert claim["row"]["id"] == msg and engine.mail[0].state == "claimed" and not engine.pending("i101")
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", a["identity_token"], {})[1] == {"messages": []}
        engine.handle("POST", "/v1/tuples/ack", a["identity_token"], {"claim_id": claim["claim_id"], "claimant": "i101"})
        assert engine.mail[0].state == "acked" and engine.mail[0].consumed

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
            time.sleep(0.7)
            _peek(server)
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
                time.sleep(1.5)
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
        engine.handle("POST", "/v1/old/route", None, {})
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
        assert runs.hook_script(root) == root / "hooks/probe.sh"
        runs.edit_either(root)
        assert "edited" in (root / "hooks/probe.sh").read_text() and (root / "a-unrelated.sh").read_text() == "#!/bin/sh\n"

    def test_an_mcp_tool_hook_has_no_script_so_its_definition_is_edited(self, tmp_path: Path) -> None:
        root = fixture.write_peek_marketplace(tmp_path / "pk", STUB) / "probe"
        assert runs.hook_script(root) is None
        before = (root / "hooks/hooks.json").read_text()
        assert "hooks.json" in runs.edit_either(root) and (root / "hooks/hooks.json").read_text() != before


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


def run_checks(base: Path, market: Path, checks: tuple[Any, ...], **env: str) -> dict[str, Any]:
    """Install the fixture plugin in a throwaway home, probe it like the CLI does, and run ``checks`` against the fixture server."""
    sb = home.Sandbox.create(_codex(), base=base)
    try:
        source = home.BuildSource("marketplace", market)
        roots = sb.install(source, plugins=["probe"])
        settings = {"STUB_SKIP_S": "8", **env}

        def make() -> ctxm.Ctx:
            return ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots=roots, source=source, server_cmd=(sys.executable, str(STUB)),
                            server_env_extra=settings, breaker_skip_s=8.0, straggler_wait_s=2.5, repo_root=ROOT, table=catalog.PART_TABLE)

        ctx = make()
        ctx.caps = cli.probe(sb, roots, make)
        assert ctx.caps.hooks.get("UserPromptSubmit") and "mailbox_peek" in ctx.caps.tools, "the fixture build must declare the hook and the tool"
        for check in checks:
            check(ctx)
        return {"results": {r.id: r for r in ctx.results}, "latency": ctxm.latency_table(ctx.latencies)}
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
        ({"STUB_REMINT_AFTER": "2"}, "mcp-reload:turn", "after the reload"),  # the warm and the control peek are fine; the server then loses its identity
    ])
    def test_a_deliberately_broken_fixture_fails(self, tmp_path: Path, peek_market: Path, env: dict[str, str], part: str, why: str) -> None:
        checks = {"hook-timeout:breaker": (hook_runs.check_hook_timeout,), "mcp-reload:turn": (runs.check_mcp_reload,)}[part]
        result = run_checks(tmp_path, peek_market, checks, **env)["results"][part]
        assert result.status == Status.FAIL and why in result.reason, f"{part}: {result.status.value}: {result.reason}"

    def test_a_hook_that_still_runs_after_the_edit_fails_the_modified_hook_part(self, tmp_path: Path, peek_market: Path,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runs, "edit_either", lambda root: "an edit that changed nothing")  # Codex keeps trusting the hook
        result = run_checks(tmp_path, peek_market, (runs.check_modified_hook,))["results"]["modified-hook:turn"]
        assert result.status == Status.FAIL and "hook completed" in result.reason, result.reason
