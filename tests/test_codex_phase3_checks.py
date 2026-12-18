# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v; scripts/codex/phase3_checks.py
# class: U
"""The RDR-268 Phase 3 failure-check harness: its logic as unit tests, with no model, no network and no engine.

The harness itself (``scripts/codex/phase3_checks.py``) runs real Codex in a throwaway home; these tests cover the parts
that decide what a run means: how results aggregate (a bead is proven only by bead-tier parts, all skipped is a failure),
the guard on ``~/.codex``, the copied credential and its digest, how a build is recognised, which hooks a plugin declares,
and the shape of the JSON. The stand-in engines, the breaker and lapse oracles and the check parts are in
``test_codex_phase3_runs.py``.
"""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest
from tests._module_seam import setattr_in

if os.name == "nt":  # the harness drives POSIX Codex homes (pwd, process groups, ps)
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_catalog as catalog  # noqa: E402
import phase3_checks as cli  # noqa: E402
import phase3_ctx as ctxm  # noqa: E402
import phase3_home as home  # noqa: E402
import phase3_model as model  # noqa: E402
import phase3_runs as runs  # noqa: E402
from phase3_model import NotImplementedPart, Result, Skip, Status, Tier  # noqa: E402

BEAD = "nexus-c6t9v.3.5"


def _result(status: Status, ident: str = "x", tier: Tier = Tier.BEAD, bead: str = BEAD, implemented: bool = True) -> Result:
    return Result(ident, bead, status, "r", 0.0, tier, implemented)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def step(self, seconds: float) -> None:
        self.now += seconds


# -- aggregation -------------------------------------------------------------------------------------------------------


class TestAggregation:
    def test_a_bead_is_proven_only_by_passing_bead_tier_parts(self) -> None:
        summary = model.summarize([_result(Status.PASS, "a"), _result(Status.PASS, "b", Tier.SETUP)], [BEAD])
        assert summary["overall"] == "pass" and model.exit_code(summary) == 0
        assert summary["per_bead"][BEAD]["verdict"] == "pass" and summary["per_bead"][BEAD]["bead_tier_pass"] == 1

    def test_setup_control_and_partial_passes_do_not_prove_a_bead(self) -> None:
        results = [_result(Status.PASS, "a", Tier.SETUP), _result(Status.PASS, "b", Tier.CONTROL), _result(Status.PASS, "c", Tier.PARTIAL)]
        summary = model.summarize(results, [BEAD])
        assert summary["overall"] == "incomplete" and model.exit_code(summary) == model.EXIT_INCOMPLETE != 0
        assert summary["per_bead"][BEAD]["verdict"] == "incomplete" and "no bead-tier check ran" in json.dumps(summary["per_bead"])

    def test_one_skipped_bead_part_leaves_the_bead_incomplete_even_with_another_passing(self) -> None:
        results = [_result(Status.PASS, "a"), Result("b", BEAD, Status.SKIP, "needs a hook", 0.0, Tier.BEAD)]
        summary = model.summarize(results, [BEAD])
        assert summary["overall"] == "incomplete" and summary["per_bead"][BEAD]["open"][0]["id"] == "b"

    def test_a_not_implemented_part_is_counted_and_named(self) -> None:
        results = [_result(Status.PASS, "a"), _result(Status.SKIP, "b", implemented=False)]
        summary = model.summarize(results, [BEAD])
        assert summary["not_implemented"] == 1 and summary["per_bead"][BEAD]["open"] == [{"id": "b", "implemented": False, "reason": "r"}]

    def test_a_bead_with_no_results_at_all_is_incomplete(self) -> None:
        summary = model.summarize([_result(Status.PASS)], [BEAD, "nexus-c6t9v.3.6"])
        assert summary["per_bead"]["nexus-c6t9v.3.6"]["verdict"] == "incomplete" and summary["overall"] == "incomplete"

    def test_any_failure_fails_the_run(self) -> None:
        summary = model.summarize([_result(Status.PASS), _result(Status.FAIL, "b", Tier.PARTIAL)], [BEAD])
        assert summary["overall"] == "fail" and model.exit_code(summary) == 1 and summary["per_bead"][BEAD]["verdict"] == "fail"

    def test_every_check_skipped_is_a_failure(self) -> None:
        summary = model.summarize([_result(Status.SKIP), _result(Status.SKIP)])
        assert summary["overall"] == "fail" and "every check skipped" in summary["why"] and model.exit_code(summary) == 1

    def test_no_check_at_all_is_a_failure(self) -> None:
        assert model.summarize([])["overall"] == "fail"

    def test_the_summary_counts_by_tier(self) -> None:
        summary = model.summarize([_result(Status.PASS, "a", Tier.SETUP), _result(Status.SKIP, "b")], [BEAD])
        assert summary["by_tier"]["setup"] == {"pass": 1, "fail": 0, "skip": 0, "inconclusive": 0} and summary["by_tier"]["bead"]["skip"] == 1


def test_the_summary_total_is_pass_plus_fail_plus_skip_plus_inconclusive() -> None:
    results = [_result(Status.PASS, "a"), _result(Status.FAIL, "b"), _result(Status.SKIP, "c"), _result(Status.INCONCLUSIVE, "d")]
    summary = model.summarize(results, [BEAD])
    assert summary["inconclusive"] == 1
    assert summary["total"] == summary["pass"] + summary["fail"] + summary["skip"] + summary["inconclusive"] == 4


def test_an_inconclusive_bead_check_is_not_a_pass() -> None:
    """A scenario a model turn ended before it could exercise is INCONCLUSIVE: the bead is open, never a pass."""
    summary = model.summarize([_result(Status.PASS, "a"), _result(Status.INCONCLUSIVE, "b")], [BEAD])
    assert summary["per_bead"][BEAD]["verdict"] == "incomplete", summary["per_bead"]


# -- the part runner -----------------------------------------------------------------------------------------------------


def _ctx(tmp_path: Path, **kwargs: object) -> ctxm.Ctx:
    sb = home.Sandbox(work=tmp_path / "work", codex=None)
    clock = FakeClock()
    return ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={}, clock=clock, sleep=clock.step, **kwargs)  # type: ignore[arg-type]


class TestPartRunner:
    def test_skip_exception_skips_with_its_reason(self, tmp_path: Path) -> None:
        def part() -> tuple[Status, str]:
            raise Skip("build has no SessionStart hook")
        result = _ctx(tmp_path).part("a", "b", Tier.BEAD, part)
        assert (result.status, result.reason, result.implemented, result.tier) == (Status.SKIP, "build has no SessionStart hook", True, Tier.BEAD)

    def test_not_implemented_skips_and_says_so(self, tmp_path: Path) -> None:
        def part() -> tuple[Status, str]:
            raise NotImplementedPart("no thread/resume script")
        result = _ctx(tmp_path).part("a", "b", Tier.BEAD, part)
        assert result.status == Status.SKIP and result.implemented is False

    def test_any_other_exception_is_a_failure_not_a_pass(self, tmp_path: Path) -> None:
        def part() -> tuple[Status, str]:
            raise KeyError("servers")
        result = _ctx(tmp_path).part("a", "b", Tier.PARTIAL, part)
        assert result.status == Status.FAIL and "KeyError" in result.reason

    def test_duration_comes_from_the_injected_clock(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path)

        def part() -> tuple[Status, str]:
            ctx.clock.step(2.5)  # type: ignore[attr-defined]
            return ctxm.ok("fine")
        assert ctx.part("a", "b", Tier.SETUP, part).duration_s == 2.5

    def test_a_part_outside_the_catalog_or_with_another_tier_is_a_harness_bug(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, table={"a": ("b", Tier.BEAD)})
        with pytest.raises(KeyError):
            ctx.part("a", "b", Tier.PARTIAL, lambda: ctxm.ok("x"))
        with pytest.raises(KeyError):
            ctx.part("unknown", "b", Tier.BEAD, lambda: ctxm.ok("x"))
        assert ctx.part("a", "b", Tier.BEAD, lambda: ctxm.ok("x")).status == Status.PASS

    def test_turn_gate_names_the_missing_hook_and_peek_tool_and_needs_no_auth(self, tmp_path: Path) -> None:
        with pytest.raises(Skip) as info:
            _ctx(tmp_path).turn_gate()
        text = str(info.value)
        assert "build has no UserPromptSubmit hook" in text and "build has no mailbox_peek tool" in text and ctxm.NO_AUTH not in text

    def test_turn_gate_asks_for_auth_only_with_the_real_model(self, tmp_path: Path) -> None:
        with pytest.raises(Skip, match="no auth in throwaway CODEX_HOME"):
            _ctx(tmp_path, real_model=True).turn_gate(hook=None, peek=False)

    def test_turn_gate_in_a_dry_run_always_refuses_a_turn(self, tmp_path: Path) -> None:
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

    def test_a_differently_cased_spelling_of_it_is_refused_on_a_case_insensitive_file_system(self, tmp_path: Path) -> None:
        user = tmp_path / "user"
        (user / ".codex").mkdir(parents=True)
        if not (user / ".CODEX").exists():
            pytest.skip("this file system is case sensitive, so .CODEX is a different directory")
        with pytest.raises(home.HomeError):
            home.assert_throwaway_home(user / ".CODEX" / "x", real_home=user)

    def test_the_password_database_home_counts_even_when_home_points_elsewhere(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        real = tmp_path / "real"
        (real / ".codex").mkdir(parents=True)
        monkeypatch.setattr(home.pwd, "getpwuid", lambda uid: type("P", (), {"pw_dir": str(real)})())
        monkeypatch.setenv("HOME", str(tmp_path / "decoy"))
        monkeypatch.delenv("CODEX_HOME", raising=False)
        with pytest.raises(home.HomeError):
            home.assert_throwaway_home(real / ".codex" / "run")

    def test_an_inherited_codex_home_is_refused_too(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(elsewhere))
        with pytest.raises(home.HomeError):
            home.assert_throwaway_home(elsewhere / "inside")

    def test_a_sandbox_inside_the_users_codex_dir_cannot_be_made_and_nothing_is_created(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        user = tmp_path / "user"
        (user / ".codex").mkdir(parents=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
        with pytest.raises(home.HomeError):
            home.Sandbox.create(None, base=user / ".codex")
        assert list((user / ".codex").iterdir()) == []  # the guard runs before mkdtemp

    def test_the_environment_never_inherits_codex_home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "elsewhere"))
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        assert sb.env()["CODEX_HOME"] == str(sb.codex_home)
        assert sb.env()["HOME"] == str(sb.home) and str(tmp_path / "elsewhere") not in json.dumps(sb.env())


class TestAuth:
    def test_no_auth_unless_a_file_is_passed(self, tmp_path: Path) -> None:
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        assert not sb.has_auth and not (sb.codex_home / "auth.json").exists()
        assert sb.ledger.report()["used"] is False and sb.ledger.report()["refreshed"] is False

    def test_the_named_auth_file_is_copied_private_from_the_first_byte_and_unparsed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        source = tmp_path / "somewhere" / "auth.json"
        source.parent.mkdir()
        source.write_bytes(b"\xff not json at all")  # a reader that parsed it would raise
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        opened: list[tuple[str, int, int]] = []
        real_open = os.open

        def spy(path: object, flags: int, mode: int = 0o777, **kw: object) -> int:
            opened.append((str(path), flags, mode))
            return real_open(path, flags, mode, **kw)  # type: ignore[arg-type]

        setattr_in(monkeypatch, home, "os.open", spy)  # the harness module's own os, not the process-wide one
        old = os.umask(0o000)  # a permissive umask: a copy-then-chmod would leave a window at 0666
        try:
            sb.copy_auth(source)
        finally:
            os.umask(old)
        copied = sb.codex_home / "auth.json"
        assert copied.read_bytes() == source.read_bytes() and sb.has_auth and not copied.is_symlink()
        assert stat.S_IMODE(copied.stat().st_mode) == 0o600
        ours = [o for o in opened if o[0] == str(copied)]
        assert len(ours) == 1 and ours[0][2] == 0o600, f"the copy was created with {ours}: private mode must be given at open"
        assert ours[0][1] & os.O_EXCL and ours[0][1] & os.O_CREAT

    def test_a_missing_auth_file_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(home.HomeError):
            home.Sandbox(work=tmp_path / "work", codex=None).copy_auth(tmp_path / "nope.json")

    def test_a_variant_inherits_the_auth_only_when_the_run_has_it_and_its_copy_is_private(self, tmp_path: Path) -> None:
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        assert not sb.variant("a").has_auth
        (sb.codex_home / "auth.json").write_text("{}")
        box = sb.variant("b", empty=True)
        assert box.has_auth and stat.S_IMODE((box.codex_home / "auth.json").stat().st_mode) == 0o600
        assert not (sb.variant("c").codex_home / "auth.json").is_symlink()

    def test_an_unchanged_copy_reports_no_refresh_and_records_the_digest_at_copy_time(self, tmp_path: Path) -> None:
        source = tmp_path / "auth.json"
        source.write_bytes(b"token-1")
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        sb.copy_auth(source)
        report = sb.ledger.report()
        assert report["used"] and not report["refreshed"] and report["origin_changed"] is False
        assert report["digest_at_copy"] == home.file_digest(source) and len(report["digest_at_copy"]) == 64

    def test_a_rewritten_copy_is_a_refresh_and_the_original_is_untouched(self, tmp_path: Path) -> None:
        source = tmp_path / "auth.json"
        source.write_bytes(b"token-1")
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        sb.copy_auth(source)
        (sb.codex_home / "auth.json").write_bytes(b"token-2")  # what a refresh does
        report = sb.ledger.report()
        assert report["refreshed"] is True and report["origin_changed"] is False and report["refreshed_copies"]

    def test_a_refresh_in_a_variants_copy_counts_and_a_changed_original_is_reported(self, tmp_path: Path) -> None:
        source = tmp_path / "auth.json"
        source.write_bytes(b"token-1")
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        sb.copy_auth(source)
        box = sb.variant("v")
        (box.codex_home / "auth.json").write_bytes(b"token-2")
        source.write_bytes(b"token-3")
        report = sb.ledger.report()
        assert report["refreshed"] and report["origin_changed"] is True and len(report["refreshed_copies"]) == 1

    def test_the_run_flags_a_refresh_at_the_top_level_with_a_warning(self, tmp_path: Path) -> None:
        source = tmp_path / "auth.json"
        source.write_bytes(b"SECRET-AAA")
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        sb.copy_auth(source)
        (sb.codex_home / "auth.json").write_bytes(b"SECRET-BBB")
        fields = cli.auth_fields(sb)
        assert fields["auth_refreshed"] is True and "fresh login" in fields["warnings"][0]
        assert "SECRET" not in json.dumps(fields)  # digests only, never contents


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




# -- the JSON ------------------------------------------------------------------------------------------------------------


class TestReportShape:
    def test_report_has_per_check_fields_tiers_and_a_per_bead_rollup(self) -> None:
        out = model.report([_result(Status.PASS, "a"), Result("b", "nexus-c6t9v.3.8", Status.SKIP, "build has no X hook", 0.12345, Tier.PARTIAL, False)],
                           build={"codex_version": "codex-cli 0.177.4"}, catalog=catalog.CATALOG, dry_run=True)
        assert json.loads(json.dumps(out)) == out  # serialisable as is
        assert {"dry_run", "build", "summary", "catalog", "checks"} <= set(out)
        assert set(out["checks"][0]) == {"id", "bead", "status", "reason", "duration_s", "tier", "implemented"}
        assert out["checks"][1]["tier"] == "partial" and out["checks"][1]["implemented"] is False and out["checks"][1]["duration_s"] == 0.123
        assert set(out["summary"]["per_bead"]) == {BEAD, "nexus-c6t9v.3.8"}

    def test_the_catalog_covers_all_eight_phase_3_beads_including_the_restart_step(self) -> None:
        beads = {c["bead"] for c in catalog.CATALOG}
        assert set(catalog.BEADS) == {f"nexus-c6t9v.3.{n}" for n in range(5, 13)} and set(catalog.BEADS) <= beads
        assert all(any(c["bead"] == b and c["tier"] == "bead" for c in catalog.CATALOG) for b in catalog.BEADS)

    def test_the_catalog_ids_are_unique_and_every_row_has_a_tier_and_a_title(self) -> None:
        assert len({c["id"] for c in catalog.CATALOG}) == len(catalog.CATALOG)
        assert all(c["tier"] in {t.value for t in Tier} and c["title"] and c["would_do"] for c in catalog.CATALOG)

    def test_running_every_check_produces_exactly_the_catalog_ids(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A context with no codex and no build still runs every check function: each part fails or skips for want of its
        input, and the ids it emits must be the catalog's, with the catalog's bead and tier (the context refuses any other)."""
        ctx = _ctx(tmp_path, table=catalog.PART_TABLE)
        monkeypatch.setattr(ctx.sb, "which", lambda name: None)  # not the nx-mcp-codex that may be on this machine's PATH
        for check in catalog.ALL_CHECKS:
            check(ctx)
        produced = [r.id for r in ctx.results]
        assert sorted(produced) == sorted(c["id"] for c in catalog.CATALOG) and len(produced) == len(set(produced))
        assert all(r.status in (Status.SKIP, Status.FAIL) for r in ctx.results if r.tier == Tier.BEAD)  # nothing passes by default

    def test_the_restart_step_has_a_row_that_flags_the_bead_and_rdr_disagreement(self) -> None:
        row = next(c for c in catalog.CATALOG if c["bead"] == "nexus-c6t9v.3.6")
        assert row["tier"] == "bead" and "disagree" in row["would_do"]
        assert "resumable lease" in runs.STEP15 and "RDR text governs" in runs.STEP15

    def test_without_codex_every_check_skips_and_the_run_fails(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(cli, "locate_codex", lambda explicit: None)
        args = cli.parse_args(["--build", str(tmp_path), "--dry-run"])
        out, code = cli.run(args)
        assert code == 1 and out["summary"]["overall"] == "fail" and "every check skipped" in out["summary"]["why"]
        assert {c["status"] for c in out["checks"]} == {"skip"} and {c["reason"] for c in out["checks"]} == {"codex binary not found"}
        assert [c["id"] for c in out["checks"]] == [c["id"] for c in catalog.CATALOG]
        assert out["parameters"]["hook_timeout_declared_s"] == 3.0 and out["parameters"]["read_deadline_s"] == 1.5
        assert out["auth_refreshed"] is False

    def test_main_writes_the_json_file_and_returns_the_exit_code(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(cli, "locate_codex", lambda explicit: None)
        target = tmp_path / "out" / "r.json"
        code = cli.main(["--build", str(tmp_path), "--json", str(target)])
        assert code == 1 and json.loads(target.read_text())["summary"]["overall"] == "fail"

    def test_an_unexpected_exception_still_emits_json_and_fails(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def boom(args: object, **kw: object) -> None:
            raise RuntimeError("the install blew up")
        monkeypatch.setattr(cli, "run", boom)
        target = tmp_path / "r.json"
        assert cli.main(["--build", str(tmp_path), "--json", str(target)]) == 1
        out = json.loads(target.read_text())
        assert out["error"]["type"] == "RuntimeError" and out["summary"]["overall"] == "fail" and "install blew up" in out["summary"]["why"]

    def test_a_home_error_exits_2_and_also_emits_json(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def refuse(args: object, **kw: object) -> None:
            raise home.HomeError("under ~/.codex")
        monkeypatch.setattr(cli, "run", refuse)
        target = tmp_path / "r.json"
        assert cli.main(["--build", str(tmp_path), "--json", str(target)]) == 2
        assert json.loads(target.read_text())["error"]["type"] == "HomeError"

    def test_source_is_an_alias_of_build_and_engine_pid_is_gone(self, tmp_path: Path) -> None:
        assert cli.parse_args(["--source", "x"]).build == Path("x") and cli.parse_args(["--build", "x"]).build == Path("x")
        with pytest.raises(SystemExit):
            cli.parse_args(["--build", "x", "--engine-pid", "1"])

    def test_keep_help_says_the_copied_auth_stays_on_disk(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit):
            cli.parse_args(["--help"])
        assert "auth.json stays on disk" in " ".join(capsys.readouterr().out.split())

    def test_the_decided_defaults_are_the_recorded_values(self) -> None:
        args = cli.parse_args(["--build", "x"])
        assert (args.hook_timeout, args.read_deadline, args.breaker_failures, args.breaker_skip_s) == (3.0, 1.5, 3, 60.0)
        assert model.DESIGN_BUDGET_S == 2.5 and args.lease_life == ctxm.LEASE_LIFE_S == 10.0


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell script as the fake codex")
def test_locate_prefers_the_app_copy_over_a_codex_on_path(tmp_path: Path) -> None:
    app = tmp_path / "ChatGPT-codex"
    app.write_text("#!/bin/sh\n")
    assert home.locate_codex(None, path_env=os.environ.get("PATH", ""), app=app) == app


class TestWriteConfig:
    def test_top_level_keys_land_before_the_first_table_so_codex_sees_them(self, tmp_path: Path) -> None:
        import tomllib  # noqa: PLC0415
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        (sb.codex_home / "config.toml").write_text('[plugins."a@b"]\nenabled = true\n')
        sb.write_config('model = "m"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "x"\n')
        parsed = tomllib.loads((sb.codex_home / "config.toml").read_text())
        assert parsed["model_provider"] == "fixture" and parsed["model"] == "m"  # top level, not inside plugins."a@b"
        assert parsed["plugins"]["a@b"] == {"enabled": True} and parsed["model_providers"]["fixture"]["name"] == "x"

    def test_a_config_that_does_not_parse_is_refused_and_leaves_the_file_alone(self, tmp_path: Path) -> None:
        sb = home.Sandbox(work=tmp_path / "work", codex=None)
        (sb.codex_home / "config.toml").write_text("a = 1\n")
        with pytest.raises(Exception):  # noqa: B017,PT011
            sb.write_config("[x\n")
        assert (sb.codex_home / "config.toml").read_text() == "a = 1\n"
