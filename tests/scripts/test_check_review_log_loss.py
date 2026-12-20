# SPDX-License-Identifier: AGPL-3.0-or-later
"""A review record never comes out with a numeric row silently empty, and says when log data was lost (nexus-2jomg.2, fix round 1).

The 2026-12-12 record lost every numeric row to a gh refusal and nothing in it said so. These tests cover the other ways the
same row goes empty: an ANSI colour code in front of a value line, a job the fetch never asked for (cancelled, timed out, past
page one of the job list, no gate job at all), a 404 for a run inside the window, a fetch summary that is not there, and a
record whose every log fetch failed.
"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest
from _check_review_fixture import NUMERIC_MODULE as MODULE
from _check_review_fixture import UNTIL, check, history, load, numeric_repo, record, VALUE

cr = load()
SHA = "1" * 40
INSIDE, OUTSIDE = "2026-11-20T10:00:00Z", "2026-08-01T10:00:00Z"
NOT_FOUND = "gh api repos/o/r/actions/jobs/9/logs: gh: Not Found (HTTP 404)"
GATE = {"id": 9, "name": "pytest-gate", "conclusion": "success"}


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("class-a-items.json", '{"items": []}')
    return buf.getvalue()


def _fake_gh(jobs: dict[int, list[dict]], logs: dict[int, object], *, stamps: dict[int, str] | None = None, artifacts: bool = True,
             calls: list[str] | None = None):
    """A gh stand-in: run ``n`` has head sha ``n`` x 40 and the jobs ``jobs[n]``; a log is text, None (404) or an exception."""
    def gh(endpoint: str, binary: bool = False):
        calls is not None and calls.append(endpoint)
        if "/workflows/ci.yml/runs" in endpoint:
            runs = [{"id": n, "head_sha": str(n) * 40, "created_at": (stamps or {}).get(n, INSIDE)} for n in jobs]
            return {"workflow_runs": runs, "total_count": len(runs)}
        if endpoint.endswith("/artifacts?per_page=100"):
            return {"artifacts": [{"id": 5, "name": "class-a-items", "expired": False}] if artifacts else []}
        if endpoint.endswith("/zip"):
            return _zip()
        if "/jobs?per_page=100" in endpoint:
            run, page = int(endpoint.split("/runs/")[1].split("/")[0]), int(endpoint.split("&page=")[1]) if "&page=" in endpoint else 1
            return {"jobs": jobs[run][(page - 1) * 100:page * 100]}
        text = logs[int(endpoint.split("/jobs/")[1].split("/")[0])]
        if text is None:
            raise cr.ReviewError(f"gh api {endpoint}: gh: Not Found (HTTP 404)")
        if isinstance(text, Exception):
            raise text
        return str(text).encode()
    return gh


def _fetch(tmp_path: Path, jobs, logs, **kw) -> dict:
    return cr.fetch_artifacts("o/r", date(2026, 11, 1), UNTIL, tmp_path / "out", gh=_fake_gh(jobs, logs, **kw))


# -- the ledger ------------------------------------------------------------------------------------------------------------


def test_the_fetch_ledger_counts_the_jobs_expected_attempted_read_and_with_value_lines(tmp_path) -> None:
    lint = [{"id": 20 + g, "name": f"pytest (lint markers, group {g}/2)", "conclusion": c} for g, c in ((1, "success"), (2, "skipped"))]
    info = _fetch(tmp_path, {1: [GATE, *lint]}, {9: VALUE + "\n", 21: "no value line\n"})
    assert {k: info["logs"][k] for k in ("expected", "attempted", "read", "with_values", "skipped")} == \
        {"expected": 3, "attempted": 2, "read": 2, "with_values": 1, "skipped": 1}
    assert info["logs"]["dropped"] == [] and info["logs"]["no_gate_job"] == []


def test_a_cancelled_or_timed_out_job_is_counted_as_dropped_and_names_its_run(tmp_path) -> None:
    jobs = {1: [{**GATE, "conclusion": "cancelled"}], 2: [{"id": 10, "name": "pytest-gate", "conclusion": "timed_out"}]}
    info = _fetch(tmp_path, jobs, {})
    assert [(d["head_sha"], d["job"], d["conclusion"]) for d in info["logs"]["dropped"]] == [("1" * 40, 9, "cancelled"), ("2" * 40, 10, "timed_out")]
    assert info["logs"]["attempted"] == 0 and info["logs"]["expected"] == 2
    assert json.loads((tmp_path / "out" / "_fetch.json").read_text())["logs"]["dropped"] == info["logs"]["dropped"]


def test_a_run_with_artifacts_and_no_gate_job_is_listed(tmp_path) -> None:
    info = _fetch(tmp_path, {1: [{"id": 5, "name": "other", "conclusion": "success"}]}, {})
    assert [r["head_sha"] for r in info["logs"]["no_gate_job"]] == ["1" * 40]
    assert _fetch(tmp_path / "b", {1: [GATE]}, {9: VALUE})["logs"]["no_gate_job"] == []


def test_the_job_list_is_paged_so_a_gate_job_past_page_one_is_read(tmp_path) -> None:
    fillers = [{"id": 1000 + i, "name": f"other {i}", "conclusion": "success"} for i in range(100)]
    calls: list[str] = []
    info = _fetch(tmp_path, {1: [*fillers, GATE]}, {9: VALUE + "\n"}, calls=calls)
    assert info["logs"]["read"] == 1 and info["logs"]["no_gate_job"] == []
    assert any(c.endswith("/jobs?per_page=100&page=2") for c in calls)
    assert "storage_touch value=5400" in (tmp_path / "out" / ("1" * 40) / "pytest-gate.log").read_text()


# -- the record says what was lost ------------------------------------------------------------------------------------------


def _write_fetch(art: Path, **parts) -> None:
    (art / "_fetch.json").write_text(json.dumps({"expired": [], "missing": [], "capped": False, "log_errors": [], **parts}))


def _rec(repo: Path, art: Path) -> dict:
    return cr.build_record(repo, "HEAD", UNTIL - timedelta(days=79), UNTIL, art)


def _lost(created_at: str, error: str = NOT_FOUND) -> dict:
    return {"id": 11, "head_sha": "a" * 40, "created_at": created_at, "job": 9, "name": "pytest-gate", "error": error}


def test_a_404_for_a_run_inside_the_window_is_a_finding_and_one_outside_it_is_not(tmp_path) -> None:
    repo, art, _ = history(tmp_path)
    _write_fetch(art, log_errors=[_lost(OUTSIDE)])
    assert not any("job log" in f["detail"] for f in record(cr, repo, art)["findings"])
    _write_fetch(art, log_errors=[_lost(INSIDE)])
    (found,) = [f for f in record(cr, repo, art)["findings"] if "job log" in f["detail"]]
    assert "aaaaaaaaaa" in found["detail"] and "1 job log(s)" in found["detail"], "the finding names the run"


def test_a_log_lost_in_the_window_is_on_every_numeric_row_not_only_a_global_finding(tmp_path) -> None:
    repo, art, _ = numeric_repo(tmp_path)
    _write_fetch(art, log_errors=[_lost(INSIDE)], logs={"expected": 3, "attempted": 3, "read": 2, "with_values": 2, "skipped": 0, "dropped": [], "no_gate_job": []})
    rec = _rec(repo, art)
    c = check(rec, "_storage_touch_fan_in")
    assert c["evidence_gap"] is True and c["due"] is False and "1 job log(s) lost" in c["due_reason"] and "aaaaaaaaaa" in c["due_reason"]
    assert c["lost_logs"]["count"] == 1 and c["lost_logs"]["runs"] == ["a" * 10]
    assert "1 job log(s) lost" in cr.render_markdown(rec).split("## Due for deletion")[0], "the md table's why column carries it"
    _write_fetch(art, log_errors=[_lost(OUTSIDE)])
    assert "lost_logs" not in check(_rec(repo, art), "_storage_touch_fan_in")


def test_a_dropped_job_of_a_run_with_artifacts_is_lost_and_of_a_run_without_them_is_not(tmp_path) -> None:
    repo, art, _ = numeric_repo(tmp_path)
    drop = {"id": 11, "head_sha": "b" * 40, "created_at": INSIDE, "job": 9, "name": "pytest-gate", "conclusion": "cancelled"}
    _write_fetch(art, logs={"expected": 1, "attempted": 0, "read": 0, "with_values": 0, "skipped": 0, "no_gate_job": [],
                            "dropped": [{**drop, "has_artifacts": False}]})
    assert "lost_logs" not in check(_rec(repo, art), "_storage_touch_fan_in"), "a superseded run that produced no artifact lost nothing"
    _write_fetch(art, logs={"expected": 1, "attempted": 0, "read": 0, "with_values": 0, "skipped": 0, "no_gate_job": [],
                            "dropped": [{**drop, "has_artifacts": True}]})
    assert check(_rec(repo, art), "_storage_touch_fan_in")["lost_logs"]["count"] == 1


def test_a_run_with_artifacts_and_no_gate_job_reaches_the_record_as_a_finding_when_inside_the_window(tmp_path) -> None:
    repo, art, _ = history(tmp_path)
    ledger = {"expected": 0, "attempted": 0, "read": 0, "with_values": 0, "skipped": 0, "dropped": []}
    _write_fetch(art, logs={**ledger, "no_gate_job": [{"id": 11, "head_sha": "c" * 40, "created_at": OUTSIDE}]})
    assert not any("job log" in f["detail"] for f in record(cr, repo, art)["findings"])
    _write_fetch(art, logs={**ledger, "no_gate_job": [{"id": 11, "head_sha": "c" * 40, "created_at": INSIDE}]})
    (found,) = [f for f in record(cr, repo, art)["findings"] if "job log" in f["detail"]]
    assert "cccccccccc" in found["detail"] and "no gate job" in found["detail"]


def test_a_fetch_that_listed_no_run_is_a_finding_in_the_record_not_only_on_stderr(tmp_path) -> None:
    info = _fetch(tmp_path / "f", {}, {})
    assert info["runs"] == 0
    repo, art, _ = history(tmp_path)
    (art / "_fetch.json").write_text((tmp_path / "f" / "out" / "_fetch.json").read_text())
    (found,) = [f for f in record(cr, repo, art)["findings"] if "fetched 0 run" in f["detail"]]
    assert UNTIL.isoformat() in found["detail"]


def test_a_job_list_past_the_page_limit_is_recorded_in_the_ledger_and_surfaces_as_a_finding(tmp_path) -> None:
    fillers = [{"id": 1000 + i, "name": f"other {i}", "conclusion": "success"} for i in range(1005)]
    info = _fetch(tmp_path / "f", {1: fillers}, {})
    assert [r["head_sha"] for r in info["logs"]["jobs_truncated"]] == ["1" * 40]
    assert info["logs"]["no_gate_job"] == [], "a run whose job list was cut off is truncated, not also a run with no gate job"
    repo, art, _ = history(tmp_path)
    (art / "_fetch.json").write_text((tmp_path / "f" / "out" / "_fetch.json").read_text())
    (found,) = [f for f in record(cr, repo, art)["findings"] if "job log" in f["detail"]]
    assert "1111111111" in found["detail"] and "truncated" in found["detail"]


def test_logs_read_but_no_snapshot_carrying_a_numeric_check_is_a_finding_naming_it(tmp_path) -> None:
    repo, art, _ = numeric_repo(tmp_path, "nothing in this log\n")
    _write_fetch(art, logs={"expected": 6, "attempted": 6, "read": 6, "with_values": 0, "skipped": 0, "dropped": [], "no_gate_job": []})
    found = [f for f in _rec(repo, art)["findings"] if f["module"] == MODULE]
    assert found and "6 job log(s) read" in found[0]["detail"] and "0 with value lines" in found[0]["detail"] and "storage_touch" in found[0]["detail"]


def test_a_record_over_artifacts_without_a_fetch_summary_says_loss_evidence_is_absent(tmp_path) -> None:
    repo, art, _ = history(tmp_path)
    assert not (art / "_fetch.json").exists()
    assert any("_fetch.json" in f["detail"] and "lost" in f["detail"] for f in record(cr, repo, art)["findings"])
    _write_fetch(art)
    assert not any("_fetch.json" in f["detail"] for f in record(cr, repo, art)["findings"])


def test_an_ansi_colour_code_before_a_value_line_in_an_older_artifact_dir_is_read_as_the_value(tmp_path) -> None:
    repo, art, _ = numeric_repo(tmp_path, "\x1b[36;1m" + VALUE + "\x1b[0m\n")
    snaps, _ = cr.load_snapshots(repo, art, "HEAD", UNTIL)
    assert snaps and all(s.values == {"storage_touch": (5400.0, 5544.0)} for s in snaps)


# -- the exit status ---------------------------------------------------------------------------------------------------------


def _main_with_fetch(monkeypatch, tmp_path: Path, logs: dict) -> tuple[int, str]:
    repo, _, _ = numeric_repo(tmp_path)
    info = {"runs": 3, "with_data": 3, "expired": [], "missing": [], "total_count": 3, "capped": False, "log_errors": [], "logs": logs}
    monkeypatch.setattr(cr, "fetch_artifacts", lambda *a, **k: info)
    monkeypatch.setattr(cr, "fetch_java_artifacts", lambda *a, **k: {"java_runs": 0, "java_with_data": 0})
    code = cr.main(["record", "--since", "2026-09-19", "--until", UNTIL.isoformat(), "--repo", str(repo), "--rev", "HEAD", "--format", "json"])
    return code, repo.name


def test_a_record_whose_every_log_fetch_failed_is_written_and_then_exits_nonzero(monkeypatch, tmp_path, capsys) -> None:
    code, _ = _main_with_fetch(monkeypatch, tmp_path, {"expected": 4, "attempted": 4, "read": 0, "with_values": 0, "skipped": 0, "dropped": [], "no_gate_job": []})
    out = capsys.readouterr()
    assert code == 3 and json.loads(out.out)["kind"] == "check-value-review", "the record is written first"
    assert "every job-log fetch failed (0 of 4 attempted)" in out.err


def test_a_record_with_some_logs_read_exits_zero(monkeypatch, tmp_path, capsys) -> None:
    code, _ = _main_with_fetch(monkeypatch, tmp_path, {"expected": 4, "attempted": 4, "read": 3, "with_values": 3, "skipped": 0, "dropped": [], "no_gate_job": []})
    assert code == 0 and "every job-log fetch failed" not in capsys.readouterr().err


@pytest.fixture(autouse=True)
def _probe_cache():
    yield
    sys.modules["_check_review_gh"].supports_escape_flag.cache_clear()
