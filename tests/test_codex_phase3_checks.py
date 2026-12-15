# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v; scripts/codex/phase3_checks.py
# class: U
"""The RDR-268 Phase 3 failure-check harness: its logic as unit tests, with no Codex, no network and no engine.

The harness itself (``scripts/codex/phase3_checks.py``) runs real Codex in a throwaway home; these tests cover the parts
that decide what a run means: how results aggregate (all skipped is a failure), the guard on ``~/.codex``, how a build is
recognised, which hooks a plugin declares, the breaker rule with a fake clock, and the shape of the JSON.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_checks as cli  # noqa: E402
import phase3_home as home  # noqa: E402
import phase3_mcp as mcp  # noqa: E402
import phase3_model as model  # noqa: E402
import phase3_runs as runs  # noqa: E402
from phase3_model import PromptObservation, Result, Skip, Status, ToolCall  # noqa: E402


def _result(status: Status, ident: str = "x") -> Result:
    return Result(ident, "nexus-c6t9v.3.5", status, "r", 0.0)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def step(self, seconds: float) -> None:
        self.now += seconds


# -- aggregation -------------------------------------------------------------------------------------------------------


class TestAggregation:
    def test_pass_with_skips_is_a_pass(self) -> None:
        summary = model.summarize([_result(Status.PASS), _result(Status.SKIP), _result(Status.SKIP)])
        assert summary["overall"] == "pass" and (summary["pass"], summary["skip"], summary["fail"]) == (1, 2, 0)
        assert model.exit_code(summary) == 0

    def test_any_failure_fails_the_run(self) -> None:
        summary = model.summarize([_result(Status.PASS), _result(Status.FAIL)])
        assert summary["overall"] == "fail" and model.exit_code(summary) == 1

    def test_every_check_skipped_is_a_failure(self) -> None:
        summary = model.summarize([_result(Status.SKIP), _result(Status.SKIP)])
        assert summary["overall"] == "fail" and "every check skipped" in summary["why"]
        assert model.exit_code(summary) == 1

    def test_no_check_at_all_is_a_failure(self) -> None:
        assert model.summarize([])["overall"] == "fail"

    def test_beads_are_listed_once_each(self) -> None:
        summary = model.summarize([_result(Status.PASS, "a"), _result(Status.SKIP, "b")])
        assert summary["beads"] == ["nexus-c6t9v.3.5"]


# -- the part runner -----------------------------------------------------------------------------------------------------


def _ctx(tmp_path: Path, **kwargs: object) -> runs.Ctx:
    sb = home.Sandbox(work=tmp_path / "work", codex=None)
    clock = FakeClock()
    return runs.Ctx(sb=sb, caps=home.Capabilities(), roots={}, clock=clock, **kwargs)  # type: ignore[arg-type]


class TestPartRunner:
    def test_skip_exception_skips_with_its_reason(self, tmp_path: Path) -> None:
        def part() -> tuple[Status, str]:
            raise Skip("build has no SessionStart hook")
        result = _ctx(tmp_path).part("a", "b", part)
        assert (result.status, result.reason) == (Status.SKIP, "build has no SessionStart hook")

    def test_any_other_exception_is_a_failure_not_a_pass(self, tmp_path: Path) -> None:
        def part() -> tuple[Status, str]:
            raise KeyError("servers")
        result = _ctx(tmp_path).part("a", "b", part)
        assert result.status == Status.FAIL and "KeyError" in result.reason

    def test_duration_comes_from_the_injected_clock(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path)

        def part() -> tuple[Status, str]:
            ctx.clock.step(2.5)  # type: ignore[attr-defined]
            return runs.ok("fine")
        assert ctx.part("a", "b", part).duration_s == 2.5

    def test_turn_gate_names_the_missing_hook_and_the_missing_auth(self, tmp_path: Path) -> None:
        with pytest.raises(Skip) as info:
            _ctx(tmp_path).turn_gate()
        text = str(info.value)
        assert "build has no UserPromptSubmit hook" in text and runs.NO_AUTH in text
        assert runs.NO_AUTH == "no auth in throwaway CODEX_HOME (pass --auth-file)"

    def test_turn_gate_in_a_dry_run_with_auth_still_refuses_a_turn(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, dry_run=True)
        (ctx.sb.codex_home / "auth.json").write_text("{}")
        ctx.caps.hooks = {"UserPromptSubmit": [{"type": "mcp_tool", "server": "nexus", "tool": "mailbox_peek"}]}
        ctx.caps.tools = {"mailbox_peek"}
        with pytest.raises(Skip, match="dry-run: no model turns"):
            ctx.turn_gate()


# -- the CODEX_HOME guard ------------------------------------------------------------------------------------------------


class TestHomeGuard:
    def test_the_users_codex_dir_and_everything_under_it_is_refused(self, tmp_path: Path) -> None:
        user = tmp_path / "user"
        (user / ".codex" / "sub").mkdir(parents=True)
        for bad in (user / ".codex", user / ".codex" / "sub", user / ".codex" / "not-yet"):
            with pytest.raises(home.HomeError, match="never touches"):
                home.assert_throwaway_home(bad, real_home=user)

    def test_a_symlink_into_the_users_codex_dir_is_refused(self, tmp_path: Path) -> None:
        user = tmp_path / "user"
        (user / ".codex").mkdir(parents=True)
        link = tmp_path / "innocent"
        link.symlink_to(user / ".codex")
        with pytest.raises(home.HomeError):
            home.assert_throwaway_home(link, real_home=user)

    def test_a_dir_beside_it_is_fine(self, tmp_path: Path) -> None:
        user = tmp_path / "user"
        (user / ".codex").mkdir(parents=True)
        other = user / ".codex-other"
        assert home.assert_throwaway_home(other, real_home=user) == other.resolve()

    def test_a_sandbox_inside_the_users_codex_dir_cannot_be_made(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        user = tmp_path / "user"
        (user / ".codex").mkdir(parents=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
        with pytest.raises(home.HomeError):
            home.Sandbox.create(None, base=user / ".codex")

    def test_the_environment_never_inherits_codex_home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "elsewhere"))
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        assert sb.env()["CODEX_HOME"] == str(sb.codex_home)
        assert sb.env()["HOME"] == str(sb.home) and str(tmp_path / "elsewhere") not in json.dumps(sb.env())


class TestAuth:
    def test_no_auth_unless_a_file_is_passed(self, tmp_path: Path) -> None:
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        assert not sb.has_auth and not (sb.codex_home / "auth.json").exists()

    def test_the_named_auth_file_is_copied_private_and_unread(self, tmp_path: Path) -> None:
        source = tmp_path / "somewhere" / "auth.json"
        source.parent.mkdir()
        source.write_bytes(b"\xff not json at all")  # a reader that parsed it would raise
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        sb.copy_auth(source)
        copied = sb.codex_home / "auth.json"
        assert copied.read_bytes() == source.read_bytes() and sb.has_auth
        assert stat.S_IMODE(copied.stat().st_mode) == 0o600

    def test_a_missing_auth_file_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(home.HomeError):
            home.Sandbox(work=tmp_path / "work", codex=None).copy_auth(tmp_path / "nope.json")

    def test_a_variant_inherits_the_auth_only_when_the_run_has_it(self, tmp_path: Path) -> None:
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        assert not sb.variant("a").has_auth
        (sb.codex_home / "auth.json").write_text("{}")
        assert sb.variant("b", empty=True).has_auth


# -- build detection -----------------------------------------------------------------------------------------------------


class TestSourceDetection:
    def test_a_marketplace_directory(self, tmp_path: Path) -> None:
        (tmp_path / "m" / ".agents/plugins").mkdir(parents=True)
        (tmp_path / "m" / ".agents/plugins/marketplace.json").write_text("{}")
        source = home.detect_source(tmp_path / "m")
        assert source.kind == "marketplace" and source.path == (tmp_path / "m").resolve()

    def test_a_wheel_file(self, tmp_path: Path) -> None:
        wheel = tmp_path / "conexus-8.8.0-py3-none-any.whl"
        wheel.write_bytes(b"PK")
        assert home.detect_source(wheel).kind == "wheel"

    @pytest.mark.parametrize("make", ["empty_dir", "other_file", "missing"])
    def test_anything_else_is_refused(self, tmp_path: Path, make: str) -> None:
        target = tmp_path / "thing"
        if make == "empty_dir":
            target.mkdir()
        elif make == "other_file":
            target = tmp_path / "x.tar.gz"
            target.write_bytes(b"x")
        with pytest.raises(home.HomeError, match="neither a wheel nor a marketplace"):
            home.detect_source(target)

    def test_marketplace_info_reads_name_and_plugins(self, tmp_path: Path) -> None:
        (tmp_path / ".agents/plugins").mkdir(parents=True)
        (tmp_path / ".agents/plugins/marketplace.json").write_text(
            json.dumps({"name": "nexus-local", "plugins": [{"name": "conexus"}, {"name": "sn"}]}))
        assert home.marketplace_info(tmp_path) == ("nexus-local", ["conexus", "sn"])


class TestLocateCodex:
    def test_an_explicit_binary_wins_and_must_exist(self, tmp_path: Path) -> None:
        binary = tmp_path / "codex"
        binary.write_text("#!/bin/sh\n")
        assert home.locate_codex(str(binary), app=tmp_path / "none") == binary
        with pytest.raises(home.HomeError):
            home.locate_codex(str(tmp_path / "absent"), app=tmp_path / "none")

    def test_the_app_copy_is_the_default_then_path(self, tmp_path: Path) -> None:
        app = tmp_path / "app-codex"
        app.write_text("#!/bin/sh\n")
        on_path = tmp_path / "bin" / "codex"
        on_path.parent.mkdir()
        on_path.write_text("#!/bin/sh\n")
        on_path.chmod(0o755)
        assert home.locate_codex(None, path_env=str(on_path.parent), app=app) == app
        assert home.locate_codex(None, path_env=str(on_path.parent), app=tmp_path / "none") == on_path
        assert home.locate_codex(None, path_env=str(tmp_path / "empty"), app=tmp_path / "none") is None


# -- hook capability detection -------------------------------------------------------------------------------------------


def _plugin(root: Path, manifest: dict, hooks: dict | None = None, hooks_path: str = "hooks/hooks.json") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text(json.dumps(manifest))
    if hooks is not None:
        (root / hooks_path).parent.mkdir(parents=True, exist_ok=True)
        (root / hooks_path).write_text(json.dumps(hooks))
    return root


PEEK = {"type": "mcp_tool", "server": "nexus", "tool": "mailbox_peek", "input": {}, "timeout": 2.5}


class TestHookDetection:
    def test_no_extension_declares_no_hooks(self, tmp_path: Path) -> None:
        root = _plugin(tmp_path / "p", {"name": "p"}, {"hooks": {"UserPromptSubmit": [{"hooks": [PEEK]}]}})
        assert home.declared_hooks(root) == {}  # default discovery found none in 268-research-2

    def test_the_explicit_openai_path_declares_them(self, tmp_path: Path) -> None:
        root = _plugin(tmp_path / "p", {"extensions": {"com.openai": {"hooks": "./hooks/hooks.json"}}},
                       {"hooks": {"UserPromptSubmit": [{"hooks": [PEEK]}], "SessionStart": [{"hooks": [{"type": "command"}]}]}})
        found = home.declared_hooks(root)
        assert sorted(found) == ["SessionStart", "UserPromptSubmit"] and found["UserPromptSubmit"] == [PEEK]

    def test_a_path_to_a_missing_or_broken_file_declares_none(self, tmp_path: Path) -> None:
        missing = _plugin(tmp_path / "a", {"extensions": {"com.openai": {"hooks": "./nope.json"}}})
        broken = _plugin(tmp_path / "b", {"extensions": {"com.openai": {"hooks": "./h.json"}}})
        (broken / "h.json").write_text("{not json")
        assert home.declared_hooks(missing) == {} and home.declared_hooks(broken) == {}

    def test_capabilities_answer_has_hook_and_the_peek_hook(self) -> None:
        caps = home.Capabilities(hooks={"UserPromptSubmit": [PEEK], "SessionStart": []})
        assert caps.has_hook("UserPromptSubmit") and not caps.has_hook("SessionStart") and not caps.has_hook("PreCompact")
        assert caps.peek_hook() == PEEK
        assert home.Capabilities(hooks={"UserPromptSubmit": [{"type": "command"}]}).peek_hook() is None

    @pytest.mark.parametrize("event", ["SessionStart", "PreCompact", "PostCompact", "SessionEnd", "UserPromptSubmit"])
    def test_a_missing_hook_skips_with_the_named_reason(self, event: str) -> None:
        assert home.skip_reason_for_hook(home.Capabilities(), event) == f"build has no {event} hook"
        assert home.skip_reason_for_hook(home.Capabilities(hooks={event: [{"type": "command"}]}), event) is None

    def test_the_json_view_lists_the_events_the_build_lacks(self) -> None:
        view = home.Capabilities(hooks={"UserPromptSubmit": [PEEK]}, tools={"mailbox_peek"}).as_json()
        assert view["hooks"] == {"UserPromptSubmit": 1} and "SessionStart" in view["hook_events_missing"]
        assert view["mailbox_peek_tool"] is True and "UserPromptSubmit" not in view["hook_events_missing"]

    def test_the_fixture_marketplace_declares_one_prompt_hook(self, tmp_path: Path) -> None:
        market = runs.write_fixture_marketplace(tmp_path / "m")
        name, plugins = home.marketplace_info(market)
        assert (name, plugins) == ("p3-fixture", ["probe"])
        assert list(home.declared_hooks(market / "probe")) == ["UserPromptSubmit"]


# -- the breaker, with a fake clock --------------------------------------------------------------------------------------


class TestBreaker:
    def test_three_failures_open_it_for_sixty_seconds(self) -> None:
        clock = FakeClock()
        breaker = model.Breaker(clock=clock)
        for _ in range(2):
            assert breaker.allow()
            breaker.record(False)
        assert breaker.allow()  # two failures: still closed
        breaker.record(False)
        assert not breaker.allow()
        clock.step(59.9)
        assert not breaker.allow()
        clock.step(0.2)
        assert breaker.allow()  # reads again after 60 s

    def test_one_success_resets_the_count(self) -> None:
        breaker = model.Breaker(clock=FakeClock())
        for ok_read in (False, False, True, False, False):
            breaker.record(ok_read)
        assert breaker.allow()  # 2 consecutive failures after the reset, not 4

    def test_timings_are_injectable(self) -> None:
        clock = FakeClock()
        breaker = model.Breaker(clock=clock, failures=1, skip_s=5.0)
        breaker.record(False)
        assert not breaker.allow()
        clock.step(5.0)
        assert breaker.allow()

    def test_after_the_window_a_failure_count_starts_again(self) -> None:
        clock = FakeClock()
        breaker = model.Breaker(clock=clock)
        for _ in range(3):
            breaker.record(False)
        clock.step(61)
        assert breaker.allow()
        breaker.record(False)
        assert breaker.allow()  # one failure after reopening is not three


def _trace(rows: list[tuple[float, float, str]]) -> list[PromptObservation]:
    return [PromptObservation(*row) for row in rows]


class TestBreakerTrace:
    def test_a_trace_that_follows_the_rule_passes(self) -> None:
        good = _trace([(0, 2.5, "failed"), (3, 2.5, "failed"), (6, 1.6, "completed"),  # 3 failures (the third at the deadline)
                       (9, 0.02, "completed"), (20, 0.03, "completed"),  # skipped
                       (70, 2.5, "failed")])  # window over: reads again
        ok, why = model.verify_breaker_trace(good)
        assert ok, why

    def test_a_slow_prompt_while_the_breaker_is_open_fails(self) -> None:
        bad = _trace([(0, 2.5, "failed"), (3, 2.5, "failed"), (6, 2.5, "failed"), (9, 2.4, "failed")])
        ok, why = model.verify_breaker_trace(bad)
        assert not ok and "breaker is open" in why

    def test_a_breaker_that_never_opens_fails(self) -> None:
        ok, why = model.verify_breaker_trace(_trace([(i * 3.0, 2.5, "failed") for i in range(6)]))
        assert not ok  # prompt 3 should have been skipped

    def test_a_hook_that_outlives_its_timeout_fails(self) -> None:
        ok, why = model.verify_breaker_trace(_trace([(0, 14.0, "failed")]))
        assert not ok and "past the 2.5 s hook timeout" in why

    def test_a_trace_where_it_never_opened_in_few_prompts_is_not_a_pass(self) -> None:
        ok, why = model.verify_breaker_trace(_trace([(0, 2.5, "failed"), (3, 2.5, "failed")]))
        assert not ok and "never opened" in why

    def test_a_healthy_read_in_the_first_prompts_of_a_hung_engine_fails(self) -> None:
        ok, why = model.verify_breaker_trace(_trace([(0, 0.02, "completed")]))
        assert not ok and "did not fail" in why

    def test_the_timings_are_parameters(self) -> None:
        trace = _trace([(0, 1.0, "failed"), (2, 0.01, "completed"), (4, 0.01, "completed"), (9, 1.0, "failed")])
        ok, why = model.verify_breaker_trace(trace, hook_timeout_s=1.0, failures=1, skip_s=5.0)
        assert ok, why


# -- the JSON ------------------------------------------------------------------------------------------------------------


class TestReportShape:
    def test_report_has_per_check_fields_and_a_summary(self) -> None:
        out = model.report([_result(Status.PASS, "a"), Result("b", "nexus-c6t9v.3.8", Status.SKIP, "build has no X hook", 0.12345)],
                           build={"codex_version": "codex-cli 0.177.4"}, catalog=runs.CATALOG, dry_run=True)
        assert json.loads(json.dumps(out)) == out  # serialisable as is
        assert set(out) == {"dry_run", "build", "summary", "catalog", "checks"}
        assert set(out["checks"][0]) == {"id", "bead", "status", "reason", "duration_s"}
        assert out["checks"][1] == {"id": "b", "bead": "nexus-c6t9v.3.8", "status": "skip", "reason": "build has no X hook",
                                    "duration_s": 0.123}
        assert out["summary"]["total"] == 2 and out["build"]["codex_version"] == "codex-cli 0.177.4"

    def test_the_catalog_covers_every_phase_3_bead_once_per_check(self) -> None:
        beads = {c["bead"] for c in runs.CATALOG}
        assert {"nexus-c6t9v.3.5", "nexus-c6t9v.3.7", "nexus-c6t9v.3.8", "nexus-c6t9v.3.9", "nexus-c6t9v.3.10",
                "nexus-c6t9v.3.11", "nexus-c6t9v.3.12"} <= beads
        assert len({c["id"] for c in runs.CATALOG}) == len(runs.CATALOG)
        assert {"would_do", "title"} <= set(runs.CATALOG[0])

    def test_without_codex_every_check_skips_and_the_run_fails(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(cli, "locate_codex", lambda explicit: None)
        args = cli.parse_args(["--build", str(tmp_path), "--dry-run"])
        out, code = cli.run(args)
        assert code == 1 and out["summary"]["overall"] == "fail" and "every check skipped" in out["summary"]["why"]
        assert {c["status"] for c in out["checks"]} == {"skip"}
        assert {c["reason"] for c in out["checks"]} == {"codex binary not found"}
        assert [c["id"] for c in out["checks"]] == [c["id"] for c in runs.CATALOG]

    def test_main_writes_the_json_file_and_returns_the_exit_code(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(cli, "locate_codex", lambda explicit: None)
        target = tmp_path / "out" / "r.json"
        code = cli.main(["--build", str(tmp_path), "--json", str(target)])
        assert code == 1 and json.loads(target.read_text())["summary"]["overall"] == "fail"


# -- the lapsed lease (nexus-c6t9v.3.10) -----------------------------------------------------------------------------------

LIFE = 10.0
LOG_LAPSED = "event='identity_token_lapsed' level='warning' identity='i101'\n"
LOG_RECOVERED = LOG_LAPSED + "event='identity_lapse_recovered' level='info' identity='i101'\n"
OK_CALL = ToolCall(True, '{"tuple_id": "t-1", "from": "i101"}')
TYPED_ERROR = ToolCall(False, '{"error": "No active MCP session identity. Check tuple_subscriptions"}')


def _bound(engine: mcp.StubIdentityEngine, clock: FakeClock) -> None:
    """What the server does on its thread's first call: look the session up, mint an identity, send under its token."""
    assert engine.handle("GET", "/v1/identity/sessions/s", None)[0] == 404
    code, view = engine.handle("POST", "/v1/identity", None, {"bind": {}})
    assert code == 200
    clock.step(0.5)
    assert engine.handle("POST", "/v1/tuples/out", view["identity_token"], {})[0] == 200


def _lapse(engine: mcp.StubIdentityEngine, clock: FakeClock) -> float:
    """Let the first token expire (the engine's clock, no sleep); the instant of the call that follows."""
    clock.step(LIFE + 0.6)
    return clock()


def _lapse_trace(*, recover: bool = True, down: bool = False, stale: bool = False, token_less: bool = False, mint: bool = False,
           early: bool = False, log: str | None = None, baseline: ToolCall = OK_CALL, outcome: ToolCall | None = None,
           ) -> tuple[bool, str]:
    clock = FakeClock()
    engine = mcp.StubIdentityEngine(life_s=LIFE, clock=clock)
    _bound(engine, clock)
    old = engine.issued[0].token
    if early:
        clock.step(0.1)
    call_at = clock() if early else _lapse(engine, clock)
    engine.down = down
    if mint:
        engine.handle("POST", "/v1/identity", None, {"bind": {}})
    if recover and not down:
        _, view = engine.handle("POST", "/v1/identity/i101/bind", None, {"event": "start"})
        engine.handle("POST", "/v1/tuples/out", old if stale else None if token_less else view["identity_token"], {})
    elif down:
        if stale:
            engine.handle("POST", "/v1/tuples/out", old, {})
    return model.verify_lapse_trace(
        engine.requests, engine.issued, call_at_s=call_at, baseline=baseline, engine_down=down,
        outcome=outcome or (TYPED_ERROR if down else OK_CALL),
        log=log if log is not None else (LOG_LAPSED if down else LOG_RECOVERED))


class TestStubIdentityEngine:
    def test_a_bind_answers_a_token_with_the_set_life_and_the_same_identity(self) -> None:
        clock = FakeClock()
        engine = mcp.StubIdentityEngine(life_s=7.0, clock=clock)
        _, first = engine.handle("POST", "/v1/identity", None, {})
        _, again = engine.handle("POST", "/v1/identity/i101/bind", None, {"event": "start"})
        assert first["identity_token_expires_in_seconds"] == 7.0 and first["id"] == again["id"] == "i101"
        assert first["identity_token"] != again["identity_token"] and first["generation"] == again["generation"] == 1

    def test_the_engine_refuses_an_expired_token_once_the_clock_passes_its_life(self) -> None:
        clock = FakeClock()
        engine = mcp.StubIdentityEngine(life_s=LIFE, clock=clock)
        token = engine.handle("POST", "/v1/identity", None, {})[1]["identity_token"]
        clock.step(LIFE - 0.1)
        assert engine.handle("POST", "/v1/tuples/out", token, {})[0] == 200
        clock.step(0.1)
        assert engine.handle("POST", "/v1/tuples/out", token, {}) == (401, {"error": "identity_token_expired"})

    def test_an_unknown_token_is_refused_too(self) -> None:
        engine = mcp.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        assert engine.handle("POST", "/v1/tuples/out", "never-issued", {}) == (401, {"error": "identity_token_unknown"})

    def test_down_answers_503_on_the_identity_and_tuple_routes_and_still_records_the_request(self) -> None:
        engine = mcp.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        engine.down = True
        assert engine.handle("POST", "/v1/tuples/out", None, {})[0] == 503
        assert engine.handle("GET", "/v1/vectors/stats", None)[0] == 404
        assert [r.is_send for r in engine.requests] == [True, False]

    def test_requests_carry_the_bind_event_and_the_token(self) -> None:
        engine = mcp.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        engine.handle("POST", "/v1/identity/i101/bind", None, {"event": "start"})
        assert engine.requests[0].event == "start" and engine.requests[0].binds("i101") and not engine.requests[0].is_create

    def test_over_a_socket_the_header_reaches_the_engine_and_the_answer_is_json(self) -> None:
        with mcp.StubIdentityEngine(life_s=LIFE) as engine:
            req = urllib.request.Request(f"http://127.0.0.1:{engine.port}/v1/identity", data=b'{"bind": {}}', method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                token = json.load(resp)["identity_token"]
            send = urllib.request.Request(f"http://127.0.0.1:{engine.port}/v1/tuples/out", data=b"{}", method="POST",
                                          headers={model.IDENTITY_TOKEN_HEADER: token})
            with urllib.request.urlopen(send, timeout=5) as resp:
                assert resp.status == 200
        assert [r.token for r in engine.requests] == [None, token]


class TestLapseTrace:
    def test_a_server_that_takes_the_identity_up_again_passes(self) -> None:
        ok, why = _lapse_trace()
        assert ok, why
        assert "i101 taken up again" in why

    def test_a_send_on_the_lapsed_token_fails(self) -> None:
        ok, why = _lapse_trace(stale=True)
        assert not ok and "stale token" in why

    def test_a_send_with_no_token_after_the_lapse_fails(self) -> None:
        ok, why = _lapse_trace(token_less=True)
        assert not ok and "no token" in why

    def test_no_start_bind_fails(self) -> None:
        ok, why = _lapse_trace(recover=False)
        assert not ok and "did not take i101 up again" in why

    def test_a_second_identity_after_the_lapse_fails(self) -> None:
        ok, why = _lapse_trace(mint=True)
        assert not ok and "second identity" in why

    def test_a_call_before_the_lapse_proves_nothing_and_fails(self) -> None:
        ok, why = _lapse_trace(early=True)
        assert not ok and "nothing was lapsed" in why

    def test_a_failed_baseline_fails(self) -> None:
        ok, why = _lapse_trace(baseline=TYPED_ERROR)
        assert not ok and "before the lapse failed" in why

    def test_a_silent_lapse_fails(self) -> None:
        ok, why = _lapse_trace(log="event='mcp_tool_call'\n")
        assert not ok and model.LAPSED_EVENT in why

    def test_a_recovery_missing_from_the_log_fails(self) -> None:
        ok, why = _lapse_trace(log=LOG_LAPSED)
        assert not ok and model.RECOVERED_EVENT in why

    def test_a_failed_call_after_a_recovery_fails(self) -> None:
        ok, why = _lapse_trace(outcome=TYPED_ERROR)
        assert not ok and "the call failed" in why

    def test_no_identity_ever_bound_fails(self) -> None:
        ok, why = model.verify_lapse_trace([], [], call_at_s=20.0, baseline=OK_CALL, outcome=OK_CALL, engine_down=False, log="")
        assert not ok and "no lease to lapse" in why

    def test_a_request_with_a_token_the_engine_never_issued_fails(self) -> None:
        clock = FakeClock()
        engine = mcp.StubIdentityEngine(life_s=LIFE, clock=clock)
        _bound(engine, clock)
        call_at = _lapse(engine, clock)
        engine.handle("POST", "/v1/tuples/out", "forged", {})
        ok, why = model.verify_lapse_trace(engine.requests, engine.issued, call_at_s=call_at, baseline=OK_CALL,
                                           outcome=OK_CALL, engine_down=False, log=LOG_RECOVERED)
        assert not ok and "never issued" in why

    def test_engine_down_and_failed_closed_passes(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False)
        assert ok, why
        assert "failed closed" in why

    def test_engine_down_but_a_send_still_went_out_fails(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False, stale=True)
        assert not ok and ("stale" in why or "acted without a live identity" in why)

    def test_engine_down_and_the_call_succeeds_fails(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False, outcome=OK_CALL)
        assert not ok and "succeeded without a live identity" in why

    def test_engine_down_with_an_untyped_error_fails(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False, outcome=ToolCall(False, "boom"))
        assert not ok and "typed identity error" in why


class TestLapsedLeaseCheck:
    def test_without_nx_mcp_codex_the_check_fails_instead_of_skipping(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = _ctx(tmp_path)
        monkeypatch.setattr(ctx.sb, "which", lambda name: None)
        runs.check_lapsed_lease(ctx)
        by_id = {r.id: r for r in ctx.results}
        assert by_id["lapsed-lease"].status == Status.FAIL and "examined nothing" in by_id["lapsed-lease"].reason
        assert by_id["lapsed-lease:engine-down"].status == Status.FAIL
        assert by_id["lapsed-lease:turn"].status == Status.SKIP and runs.NO_AUTH in by_id["lapsed-lease:turn"].reason

    def test_the_catalog_names_the_lapsed_lease_check_with_its_bead(self) -> None:
        entry = next(c for c in runs.CATALOG if c["id"] == "lapsed-lease")
        assert entry["bead"] == "nexus-c6t9v.3.10" and "stand-in engine" in entry["would_do"]

    def test_the_lease_life_defaults_to_ten_seconds_and_the_cli_sets_it(self) -> None:
        assert cli.parse_args(["--build", "x"]).lease_life == runs.LEASE_LIFE_S == 10.0
        assert cli.parse_args(["--build", "x", "--lease-life", "7"]).lease_life == 7.0

    @pytest.mark.slow
    @pytest.mark.skipif(os.name == "nt", reason="uses the POSIX console script of the installed server")
    def test_the_real_server_lapses_and_recovers_and_fails_closed(self, tmp_path: Path) -> None:
        """The real ``nx-mcp-codex`` of this tree against the stand-in engine, in real time (about 8 s a run)."""
        exe = Path(sys.executable).parent / "nx-mcp-codex"
        assert exe.exists(), f"{exe} missing: the check would examine nothing (uv sync)"
        ctx = _ctx(tmp_path, lease_life_s=7.0)
        ctx.clock = time.monotonic  # type: ignore[assignment]
        ctx.sleep = time.sleep
        ctx.sb.bin_dirs.append(exe.parent)
        for down in (False, True):
            ok, why = runs.lapse_run(ctx, engine_down=down)
            assert ok, why


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell script as the fake codex")
def test_locate_prefers_the_app_copy_over_a_codex_on_path(tmp_path: Path) -> None:
    app = tmp_path / "ChatGPT-codex"
    app.write_text("#!/bin/sh\n")
    assert home.locate_codex(None, path_env=os.environ.get("PATH", ""), app=app) == app
