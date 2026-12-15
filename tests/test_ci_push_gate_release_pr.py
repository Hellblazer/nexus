# SPDX-License-Identifier: AGPL-3.0-or-later
"""A develop push is told when a release PR's CI is running (release deep cut 2.3, nexus-zzbtl.10).

On 2026-12-15 half the shards of the final release-PR CI run waited about 14 minutes for runners that develop pushes had
taken. ``nx ci check-hold --release-pr-ci`` now reports an open PR into main from a ``release/*`` branch whose CI run is
still queued or running, as one ``PUSH_HOLD_REPORT release-pr-ci <run>`` line. Report mode, owner release: the push goes
on. A probe that fails is one ``PUSH_GATE_UNCHECKED`` line on standard error and the push goes on.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from click.testing import CliRunner

from nexus import ci_push_gate, ci_release_pr
from nexus.commands import ci_cmd

SHA = "70c73ebde88fdccd4c1f60ed4a5087e52b54d3c2"
OTHER = "b0eeed8b05a727c8f4ed020d633012dd8b7feed2"


def _pr(number: int, head: str, sha: str, base: str = "main") -> dict[str, Any]:
    return {"number": number, "headRefName": head, "headRefOid": sha, "baseRefName": base}


def _run(run_id: int, name: str, status: str) -> dict[str, Any]:
    return {"id": run_id, "name": name, "status": status, "html_url": f"https://github.com/o/r/actions/runs/{run_id}"}


# ── the fixture rows of the acceptance criteria ─────────────────────────────────────────────────

def test_a_release_pr_whose_ci_is_in_progress_is_reported() -> None:
    found = ci_release_pr.evaluate([_pr(1704, "release/v8.9.0", SHA)], {SHA: [_run(11, "CI", "in_progress")]})
    assert [(r.pr, r.branch, r.run_id, r.workflow, r.status) for r in found] == [(1704, "release/v8.9.0", 11, "CI", "in_progress")]
    line = ci_release_pr.report_lines(found)[0]
    assert line.startswith("PUSH_HOLD_REPORT release-pr-ci 11 "), line
    assert "#1704" in line and "release/v8.9.0" in line and "owner release" in line


def test_a_release_pr_whose_ci_has_completed_is_not_reported() -> None:
    assert ci_release_pr.evaluate([_pr(1704, "release/v8.9.0", SHA)], {SHA: [_run(11, "CI", "completed")]}) == []


def test_a_pr_that_is_not_from_a_release_branch_is_not_reported() -> None:
    assert ci_release_pr.evaluate([_pr(1705, "feature/x", SHA)], {SHA: [_run(11, "CI", "in_progress")]}) == []


def test_a_release_branch_pr_into_another_base_is_not_reported() -> None:
    assert ci_release_pr.evaluate([_pr(1706, "release/v8.9.0", SHA, base="develop")], {SHA: [_run(11, "CI", "in_progress")]}) == []


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "requested", "pending"])
def test_every_status_that_holds_or_waits_for_a_runner_is_reported(status: str) -> None:
    assert len(ci_release_pr.evaluate([_pr(1, "release/v1", SHA)], {SHA: [_run(5, "Service CI", status)]})) == 1


def test_each_running_workflow_is_its_own_line_and_completed_ones_are_left_out() -> None:
    found = ci_release_pr.evaluate(
        [_pr(1, "release/v1", SHA), _pr(2, "release/v2", OTHER)],
        {SHA: [_run(5, "CI", "in_progress"), _run(6, "Service CI", "queued"), _run(7, "Docs", "completed")], OTHER: []})
    assert [r.run_id for r in found] == [5, 6]
    assert len(ci_release_pr.report_lines(found)) == 2


def test_no_running_release_ci_is_no_line() -> None:
    assert ci_release_pr.report_lines([]) == []


# ── the probe over gh ───────────────────────────────────────────────────────────────────────────

class _Gh:
    def __init__(self, prs: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], fail: str | None = None) -> None:
        self.prs, self.runs, self.fail, self.calls = prs, runs, fail, []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        if self.fail and self.fail in args:
            raise ci_release_pr.ProbeError(f"gh failed on {self.fail}")
        if args[:2] == ["pr", "list"]:
            return json.dumps(self.prs)
        sha = next(a for a in args if "head_sha=" in a).split("head_sha=")[1].split("&")[0]
        return json.dumps(self.runs.get(sha, []))


def test_the_probe_asks_runs_only_for_release_prs_into_main() -> None:
    gh = _Gh([_pr(1704, "release/v8.9.0", SHA), _pr(1705, "feature/x", OTHER)], {SHA: [_run(11, "CI", "queued")]})
    found = ci_release_pr.probe(gh)
    assert [r.run_id for r in found] == [11]
    assert gh.calls[0][:2] == ["pr", "list"] and "--base" in gh.calls[0] and "main" in gh.calls[0]
    assert [a for c in gh.calls[1:] for a in c if "head_sha=" in a] == [next(a for a in gh.calls[1] if "head_sha=" in a)]
    assert all(OTHER not in a for c in gh.calls for a in c)


def test_a_gh_failure_is_a_probe_error() -> None:
    with pytest.raises(ci_release_pr.ProbeError):
        ci_release_pr.probe(_Gh([], {}, fail="list"))


def test_gh_output_that_is_not_the_expected_json_is_a_probe_error() -> None:
    with pytest.raises(ci_release_pr.ProbeError):
        ci_release_pr.probe(lambda args: "not json")


# ── nx ci check-hold --release-pr-ci ────────────────────────────────────────────────────────────

class _Store:
    def rd(self, *_a: Any, **_k: Any) -> list[Any]:
        return []


def _invoke(monkeypatch: pytest.MonkeyPatch, *extra: str, probe: Any) -> Any:
    monkeypatch.setattr(ci_cmd, "_store", lambda: _Store())
    monkeypatch.setattr("nexus.ci_ack.counted_identity", lambda strict=False: "i1")
    monkeypatch.setattr(ci_push_gate, "default_resolver", lambda: None)
    monkeypatch.setattr(ci_release_pr, "probe", probe)
    return CliRunner().invoke(ci_cmd.ci_group, ["check-hold", "--base", "nexus-develop", *extra])


def test_the_flag_prints_the_report_line_and_the_push_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    running = [ci_release_pr.Running(1704, "release/v8.9.0", 11, "CI", "in_progress", "u")]
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: running)
    assert res.exit_code == 0, res.output
    assert [ln for ln in res.stdout.splitlines() if ln.startswith("PUSH_HOLD_REPORT")] == ci_release_pr.report_lines(running)


def test_without_the_flag_nothing_is_probed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("probed without --release-pr-ci")
    res = _invoke(monkeypatch, probe=boom)
    assert res.exit_code == 0, res.output
    assert "PUSH_HOLD_REPORT" not in res.output


def test_a_failed_probe_warns_on_stderr_and_the_push_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_a: Any, **_k: Any) -> Any:
        raise ci_release_pr.ProbeError("gh: not logged in")
    res = _invoke(monkeypatch, "--release-pr-ci", probe=fail)
    assert res.exit_code == 0, res.output
    assert "PUSH_HOLD_REPORT" not in res.stdout
    assert any(ln.startswith("PUSH_GATE_UNCHECKED release-pr-ci") and "not logged in" in ln for ln in res.stderr.splitlines()), res.stderr


def test_the_report_is_printed_even_when_a_red_refuses_the_push(monkeypatch: pytest.MonkeyPatch) -> None:
    running = [ci_release_pr.Running(1704, "release/v8.9.0", 11, "CI", "queued", "u")]
    monkeypatch.setattr(ci_push_gate, "check", lambda *a, **k: ci_push_gate.Verdict(refuse=True, detail="open red", owner="i9", sha="a" * 40))
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: running)
    assert res.exit_code == ci_cmd.CHECK_HOLD_REFUSED
    assert any(ln.startswith("PUSH_HOLD_REPORT release-pr-ci 11 ") for ln in res.stdout.splitlines())
