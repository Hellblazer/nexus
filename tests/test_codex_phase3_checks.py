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
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_checks as cli  # noqa: E402
import phase3_home as home  # noqa: E402
import phase3_model as model  # noqa: E402
import phase3_runs as runs  # noqa: E402
from phase3_model import PromptObservation, Result, Skip, Status  # noqa: E402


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


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell script as the fake codex")
def test_locate_prefers_the_app_copy_over_a_codex_on_path(tmp_path: Path) -> None:
    app = tmp_path / "ChatGPT-codex"
    app.write_text("#!/bin/sh\n")
    assert home.locate_codex(None, path_env=os.environ.get("PATH", ""), app=app) == app
