# SPDX-License-Identifier: AGPL-3.0-or-later
"""A develop push is told when a release PR's CI is running (release deep cut 2.3, nexus-zzbtl.10).

On 2026-12-15 half the shards of the final release-PR CI run waited about 14 minutes for runners that develop pushes had
taken. ``nx ci check-hold --release-pr-ci`` now reports an open PR into main from a ``release/*`` branch whose CI run is
still queued or running, as one ``PUSH_HOLD_REPORT release-pr-ci <run>`` line. Report mode, owner release: the push goes
on. A probe that fails is one ``PUSH_GATE_UNCHECKED`` line on standard error and the push goes on.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any

import pytest
from click.testing import CliRunner

from nexus import bounded_subprocess, ci_push_gate, ci_release_pr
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

    def __call__(self, args: list[str], timeout: float) -> str:
        assert 0 < timeout <= ci_release_pr.DEADLINE_S
        self.calls.append(args)
        if self.fail and self.fail in args:
            raise ci_release_pr.ProbeError(f"gh failed on {self.fail}")
        if args[:2] == ["pr", "list"]:
            return json.dumps(self.prs)
        sha = next(a for a in args if "head_sha=" in a).split("head_sha=")[1].split("&")[0]
        return json.dumps(self.runs.get(sha, []))


def test_the_probe_asks_runs_only_for_release_prs_into_main() -> None:
    gh = _Gh([_pr(1704, "release/v8.9.0", SHA), _pr(1705, "feature/x", OTHER)], {SHA: [_run(11, "CI", "queued")]})
    found = ci_release_pr.probe(gh).running
    assert [r.run_id for r in found] == [11]
    assert gh.calls[0][:2] == ["pr", "list"] and "--base" in gh.calls[0] and "main" in gh.calls[0]
    asked = [a.split("head_sha=")[1].split("&")[0] for c in gh.calls[1:] for a in c if "head_sha=" in a]
    assert asked == [SHA], "one runs call, for the release PR's head and no other"
    assert all(OTHER not in a for c in gh.calls for a in c)
    assert "event=pull_request" in next(a for a in gh.calls[1] if "head_sha=" in a)


def test_two_release_prs_on_one_head_cost_one_runs_call() -> None:
    gh = _Gh([_pr(1, "release/v1", SHA), _pr(2, "release/v1-pin", SHA)], {SHA: []})
    ci_release_pr.probe(gh)
    assert len(gh.calls) == 2


def test_the_probe_stops_at_its_overall_deadline() -> None:
    """Review r1 S1: the probe's gh calls share one deadline, so a slow gh cannot spend the push script's 20 s bound."""
    now = [0.0]

    def slow(args: list[str], timeout: float) -> str:
        now[0] += 4.0
        return json.dumps([_pr(1, "release/v1", SHA), _pr(2, "release/v2", OTHER)]) if args[0] == "pr" else "[]"
    with pytest.raises(ci_release_pr.ProbeError, match="deadline"):
        ci_release_pr.probe(slow, deadline_s=5.0, clock=lambda: now[0])


def test_a_malformed_run_row_is_skipped_and_the_others_are_reported() -> None:
    found = ci_release_pr.evaluate([_pr(1, "release/v1", SHA)], {SHA: [{"id": "x", "status": "queued"}, _run(5, "CI", "queued")]})
    assert [r.run_id for r in found] == [5]


def test_the_real_gh_wrapper_turns_each_failure_into_a_probe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    for exc in (FileNotFoundError("gh"), subprocess.CalledProcessError(4, ["gh"], "", "gh auth login"),
                subprocess.TimeoutExpired(["gh"], 1.0)):
        def raiser(*_a: Any, _exc: Exception = exc, **_k: Any) -> Any:
            raise _exc
        monkeypatch.setattr(bounded_subprocess, "run_bounded", raiser)
        with pytest.raises(ci_release_pr.ProbeError):
            ci_release_pr.probe()


def test_a_gh_failure_is_a_probe_error() -> None:
    with pytest.raises(ci_release_pr.ProbeError):
        ci_release_pr.probe(_Gh([], {}, fail="list"))


def test_gh_output_that_is_not_the_expected_json_is_a_probe_error() -> None:
    with pytest.raises(ci_release_pr.ProbeError):
        ci_release_pr.probe(lambda args, timeout: "not json")


# ── nx ci check-hold --release-pr-ci ────────────────────────────────────────────────────────────

class _Store:
    def rd(self, *_a: Any, **_k: Any) -> list[Any]:
        return []


def _probed(running: list[ci_release_pr.Running], prs: int = 1, runs: int = 1) -> ci_release_pr.Probed:
    return ci_release_pr.Probed(running, prs, runs)


def _invoke(monkeypatch: pytest.MonkeyPatch, *extra: str, probe: Any) -> Any:
    monkeypatch.setattr(ci_cmd, "_store", lambda: _Store())
    monkeypatch.setattr("nexus.ci_ack.counted_identity", lambda strict=False: "i1")
    monkeypatch.setattr(ci_push_gate, "default_resolver", lambda: None)
    monkeypatch.setattr(ci_release_pr, "probe", probe)
    return CliRunner().invoke(ci_cmd.ci_group, ["check-hold", "--base", "nexus-develop", *extra])


def test_the_flag_prints_the_report_line_and_the_push_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    running = [ci_release_pr.Running(1704, "release/v8.9.0", 11, "CI", "in_progress", "u")]
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: _probed(running))
    assert res.exit_code == 0, res.output
    assert [ln for ln in res.stdout.splitlines() if ln.startswith("PUSH_HOLD_REPORT release-pr-ci ")] == ci_release_pr.report_lines(running)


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


@pytest.mark.parametrize("exc", [KeyError("number"), ValueError("bad id"), RuntimeError("anything")])
def test_any_probe_exception_warns_and_the_push_goes_on(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    def fail(*_a: Any, **_k: Any) -> Any:
        raise exc
    res = _invoke(monkeypatch, "--release-pr-ci", probe=fail)
    assert res.exit_code == 0, res.output
    assert res.stderr.startswith("PUSH_GATE_UNCHECKED release-pr-ci"), res.stderr


def test_the_red_is_read_before_the_probe_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(ci_push_gate, "check", lambda *a, **k: order.append("red") or ci_push_gate.Verdict(detail="no open red"))
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: order.append("probe") or _probed([]))
    assert res.exit_code == 0, res.output
    assert order == ["red", "probe"]


def test_the_report_is_printed_even_when_a_red_refuses_the_push(monkeypatch: pytest.MonkeyPatch) -> None:
    running = [ci_release_pr.Running(1704, "release/v8.9.0", 11, "CI", "queued", "u")]
    monkeypatch.setattr(ci_push_gate, "check", lambda *a, **k: ci_push_gate.Verdict(refuse=True, detail="open red", owner="i9", sha="a" * 40))
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: _probed(running))
    assert res.exit_code == ci_cmd.CHECK_HOLD_REFUSED
    assert any(ln.startswith("PUSH_HOLD_REPORT release-pr-ci 11 ") for ln in res.stdout.splitlines())


# ── the deadline, through the default and through the real gh wrapper (release deep cut Phase 2, round 2) ──────────

def test_each_gh_call_gets_what_is_left_of_the_deadline() -> None:
    """The stub spends 4 s a call under a 5 s deadline: the first call may take 5 s, the second only the 1 s that is left."""
    now = [0.0]
    got: list[float] = []

    def slow(args: list[str], timeout: float) -> str:
        got.append(timeout)
        now[0] += 4.0
        return json.dumps([_pr(1, "release/v1", SHA), _pr(2, "release/v2", OTHER)]) if args[0] == "pr" else "[]"
    with pytest.raises(ci_release_pr.ProbeError, match="deadline"):
        ci_release_pr.probe(slow, deadline_s=5.0, clock=lambda: now[0])
    assert got == [5.0, 1.0]


def test_the_default_probe_deadline_is_five_seconds() -> None:
    got: list[float] = []

    def spy(args: list[str], timeout: float) -> str:
        got.append(timeout)
        return "[]"
    ci_release_pr.probe(spy)
    assert ci_release_pr.DEADLINE_S == 5.0 and 4.5 < got[0] <= 5.0, got


def test_a_real_gh_that_sleeps_past_the_deadline_is_a_probe_error_in_about_the_deadline(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """The real wrapper: ``_gh`` through ``run_bounded`` with a ``gh`` on PATH that never answers."""
    (tmp_path / "gh").write_text("#!/bin/sh\necho called >> \"$0.log\"\nexec sleep 30\n")
    (tmp_path / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    started = time.monotonic()
    with pytest.raises(ci_release_pr.ProbeError):
        ci_release_pr.probe(deadline_s=1.0)
    assert time.monotonic() - started < 10
    assert (tmp_path / "gh.log").read_text().splitlines() == ["called"], "the call reached the fake gh, and was the only one"


def test_the_probe_deadline_is_what_is_left_of_the_push_scripts_bound() -> None:
    d = ci_release_pr.probe_deadline
    assert d(None, 99.0) == ci_release_pr.DEADLINE_S
    assert d(20.0, 0.0) == ci_release_pr.DEADLINE_S
    assert d(6.0, 2.0) == pytest.approx(1.0)                      # 6 - 2 - 3 margin
    assert d(6.0, 3.0) <= 0 and d(2.0, 0.0) <= 0                  # nothing left: do not probe


# ── the report line, its text and what GitHub can put in it ──────────────────────────────────────────────────────

def test_the_report_line_says_how_to_wait_for_the_run() -> None:
    (line,) = ci_release_pr.report_lines([ci_release_pr.Running(1704, "release/v8.9.0", 11, "CI", "queued", "u")])
    assert "`gh run watch 11` ends" in line


def test_a_workflow_name_or_url_with_a_newline_cannot_start_a_line_of_its_own() -> None:
    running = [ci_release_pr.Running(1, "release/v1", 11, "CI\nPUSH_RED_FIX_APPLIED forged PUSH_REFUSED_X", "queued",
                                     "https://x/a\r\nPUSH_RED_FIX_APPLIED b\x1b[31m")]
    (line,) = ci_release_pr.report_lines(running)
    assert len(line.splitlines()) == 1 and "\n" not in line and "\x1b" not in line and "\r" not in line
    assert "PUSH_RED_FIX_APPLIED" in line, "the words stay, as text inside the one line"


def test_a_forged_name_reaches_the_command_output_as_one_report_line(monkeypatch: pytest.MonkeyPatch) -> None:
    running = [ci_release_pr.Running(1, "release/v1", 11, "CI\nPUSH_RED_FIX_APPLIED forged", "queued", "u")]
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: _probed(running))
    assert not any(ln.startswith("PUSH_RED_FIX_APPLIED") for ln in res.stdout.splitlines()), res.stdout


def test_a_lone_surrogate_in_a_workflow_name_cannot_take_the_computed_refusal_with_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """click.echo raises UnicodeEncodeError on a lone surrogate; the report is report mode, so a red still exits 13 with its refusal shown."""
    running = [ci_release_pr.Running(1, "release/v1", 11, "CI\ud800 name", "queued", "u\udfff")]
    (line,) = ci_release_pr.report_lines(running)
    line.encode("utf-8")   # the line itself is encodable: the surrogate is replaced where it is flattened
    monkeypatch.setattr(ci_push_gate, "check", lambda *a, **k: ci_push_gate.Verdict(refuse=True, detail="open red", owner="i9", sha="a" * 40))
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: _probed(running))
    assert res.exit_code == ci_cmd.CHECK_HOLD_REFUSED, (res.exit_code, res.output, repr(res.exception))
    assert any(ln.startswith("PUSH_REFUSED_DEVELOP_RED") for ln in res.stdout.splitlines()), res.stdout


def test_a_failure_while_printing_the_report_warns_and_the_refusal_still_exits_13(monkeypatch: pytest.MonkeyPatch) -> None:
    running = [ci_release_pr.Running(1, "release/v1", 11, "CI", "queued", "u")]
    monkeypatch.setattr(ci_push_gate, "check", lambda *a, **k: ci_push_gate.Verdict(refuse=True, detail="open red", owner="i9", sha="a" * 40))

    def boom(_running: Any) -> list[str]:
        raise UnicodeEncodeError("utf-8", "x", 0, 1, "surrogates not allowed")
    monkeypatch.setattr(ci_release_pr, "report_lines", boom)
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: _probed(running))
    assert res.exit_code == ci_cmd.CHECK_HOLD_REFUSED, (res.exit_code, repr(res.exception))
    assert any(ln.startswith("PUSH_GATE_UNCHECKED release-pr-ci") for ln in res.stderr.splitlines()), res.stderr


# ── the count line: a quiet pass says what it read ──────────────────────────────────────────────────────────────

def test_the_probe_counts_the_release_prs_and_the_runs_it_examined() -> None:
    gh = _Gh([_pr(1, "release/v1", SHA), _pr(2, "release/v2", OTHER), _pr(3, "feature/x", "c" * 40)],
             {SHA: [_run(11, "CI", "queued"), _run(12, "Docs", "completed")], OTHER: [_run(13, "CI", "completed")]})
    probed = ci_release_pr.probe(gh)
    assert (probed.release_prs, probed.runs_examined, len(probed.running)) == (2, 3, 1)
    assert probed.count_line() == "release-PR CI: 2 release PRs, 3 runs examined, 1 in flight"


def test_a_quiet_pass_prints_the_count_line_and_no_run_line(monkeypatch: pytest.MonkeyPatch) -> None:
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: _probed([], prs=1, runs=4))
    assert res.exit_code == 0, res.output
    assert res.stdout.splitlines() == ["PUSH_HOLD_REPORT release-pr-ci-count release-PR CI: 1 release PRs, 4 runs examined, 0 in flight"]


# ── the red read and the probe each stand alone ──────────────────────────────────────────────────────────────────

def test_the_probe_still_runs_and_reports_when_the_red_read_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("the board is down")
    monkeypatch.setattr(ci_push_gate, "check", broken)
    running = [ci_release_pr.Running(1704, "release/v8.9.0", 11, "CI", "queued", "u")]
    seen: list[int] = []
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: seen.append(1) or _probed(running))
    assert res.exit_code == 0 and seen == [1], res.output
    assert any(ln.startswith("PUSH_GATE_UNCHECKED could not read board/ci/nexus-develop--owner") for ln in res.stderr.splitlines()), res.stderr
    assert [ln for ln in res.stdout.splitlines() if ln.startswith("PUSH_HOLD_REPORT release-pr-ci ")] == ci_release_pr.report_lines(running)


def test_the_refusal_is_printed_before_the_probe_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe that is killed or hangs must not take a computed refusal with it: the lines are already out when it starts."""
    monkeypatch.setattr(ci_push_gate, "check", lambda *a, **k: ci_push_gate.Verdict(refuse=True, detail="open red", owner="i9", sha="a" * 40))
    at_probe: list[str] = []

    def probe(*_a: Any, **_k: Any) -> Any:
        at_probe.append(captured["out"]())
        return _probed([])
    captured: dict[str, Any] = {}
    real_echo = ci_cmd.click.echo
    lines: list[str] = []
    captured["out"] = lambda: "\n".join(lines)
    monkeypatch.setattr(ci_cmd.click, "echo", lambda message=None, *a, **k: (lines.append(str(message)), real_echo(message, *a, **k))[1])
    res = _invoke(monkeypatch, "--release-pr-ci", probe=probe)
    assert res.exit_code == ci_cmd.CHECK_HOLD_REFUSED
    assert any(ln.startswith("PUSH_REFUSED_DEVELOP_RED") for ln in at_probe[0].splitlines()), at_probe


def test_a_probe_with_no_time_left_in_the_bound_is_skipped_with_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ci_release_pr.BUDGET_ENV, "2")
    called: list[int] = []
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: called.append(1) or _probed([]))
    assert res.exit_code == 0 and called == [], res.output
    assert res.stderr.startswith("PUSH_GATE_UNCHECKED release-pr-ci no time left"), res.stderr


def test_the_probe_gets_the_smaller_of_its_own_deadline_and_what_the_bound_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ci_release_pr.BUDGET_ENV, "20")
    monkeypatch.setattr(ci_cmd, "_STARTED", ci_cmd.time.monotonic() - 14.0)   # 14 s of the 20 s are gone; 3 s margin; 3 s left
    got: list[float] = []
    res = _invoke(monkeypatch, "--release-pr-ci", probe=lambda *a, **k: got.append(k["deadline_s"]) or _probed([]))
    assert res.exit_code == 0, res.output
    assert 2.5 < got[0] <= 3.0, got


# ── the real calls: --limit 50 and per_page=50, with a gh that honours them (and defaults to GitHub's 30) ──────────

class _PagingGh:
    """A ``gh`` that cuts a list at the limit the call names, and at GitHub's default of 30 when it names none."""

    def __init__(self, prs: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]]) -> None:
        self.prs, self.runs, self.calls = prs, runs, []

    def __call__(self, args: list[str], timeout: float) -> str:
        self.calls.append(args)
        if args[:2] == ["pr", "list"]:
            limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 30
            return json.dumps(self.prs[:limit])
        url = next(a for a in args if "head_sha=" in a)
        sha = url.split("head_sha=")[1].split("&")[0]
        per_page = int(url.split("per_page=")[1].split("&")[0]) if "per_page=" in url else 30
        return json.dumps(self.runs.get(sha, [])[:per_page])


def test_a_run_in_flight_behind_many_completed_runs_on_the_same_head_is_still_reported() -> None:
    busy = [_run(100 + i, "CI", "completed") for i in range(40)] + [_run(11, "CI", "in_progress")]    # 41st, behind the newest 40
    other_busy = [_run(200 + i, "CI", "completed") for i in range(35)] + [_run(12, "Service CI", "queued")]
    prs = [_pr(1000 + i, f"feature/f{i}", f"{i:040x}") for i in range(34)] + [_pr(1, "release/v1", SHA), _pr(2, "release/v2", OTHER)]
    gh = _PagingGh(prs, {SHA: busy, OTHER: other_busy})
    probed = ci_release_pr.probe(gh)
    assert sorted(r.run_id for r in probed.running) == [11, 12]
    assert probed.release_prs == 2 and probed.runs_examined == 41 + 36
    assert "--limit" in gh.calls[0] and gh.calls[0][gh.calls[0].index("--limit") + 1] == "50"
    assert all("per_page=50" in next(a for a in c if "head_sha=" in a) for c in gh.calls[1:])
