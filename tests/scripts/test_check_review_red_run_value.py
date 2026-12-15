# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/check_review.py`` never takes a red run's storage-touch count for the run's value (nexus-2jomg.2).

check_review reads the job log of every pytest-gate run that ran, red ones included (``LOG_CONCLUSIONS``), and keys each
``<name> value=`` line by its name. The red-run step of ``tests/_storage_touch_fan_in.py`` prints its count under
``storage_touch_red`` or ``storage_touch_partial``, so the ``storage_touch`` series stays the gate's own. The test drives
check_review's own log fetch and snapshot loader over the fan-in's real output, not a copy of its regex.
"""
from __future__ import annotations

import json
from pathlib import Path

from _check_review_fixture import UNTIL, commit, git, load

from tests import _storage_touch_fan_in as fan_in_module

cr = load()
SHA = "1" * 40


def _reports(root: Path, provisioned: list[int]) -> None:
    for i, n in enumerate(provisioned, 1):
        path = root / f"ddl-report-shard-{i}" / fan_in_module.REPORT_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"counts": {"tests": 1000, "provisioned": n}, "run_id": f"run-{i}", "sweep": True}))


def _fan_in_log(tmp_path: Path, capsys, provisioned: list[int], *flags: str) -> str:
    ceiling = tmp_path / "ceiling.toml"
    ceiling.write_text("[python_unit]\nprovisioned_tests = 5000\ntolerance_tests = 0\nalarm_line_tests = 5400\n")
    _reports(tmp_path / "reports", provisioned)
    capsys.readouterr()
    fan_in_module.main([str(tmp_path / "reports"), "--suite", "python_unit", "--shards", "6",
                        "--ceiling-file", str(ceiling), "--label", "x", *flags])
    return capsys.readouterr().out


def _values_check_review_reads(tmp_path: Path, log: str, conclusion: str) -> dict[str, tuple[float, float]]:
    """The value lines check_review keeps from a pytest-gate job log, as ``load_snapshots`` reads them back."""
    jobs = [{"id": 9, "name": "pytest-gate", "conclusion": conclusion}]

    def gh(endpoint: str, binary: bool = False):
        if "/workflows/ci.yml/runs" in endpoint:
            return {"workflow_runs": [{"id": 11, "head_sha": SHA, "created_at": "2026-11-20T10:00:00Z"}], "total_count": 1}
        if endpoint.endswith("/artifacts?per_page=100"):
            return {"artifacts": []}
        if endpoint.endswith("/jobs?per_page=100"):
            return {"jobs": jobs}
        return log.encode()

    fetched = tmp_path / "fetched"
    cr.fetch_artifacts("o/r", UNTIL.replace(month=11, day=1), UNTIL, fetched, gh=gh)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    head = commit(repo, {"f": "x"}, 5, "c")
    art = tmp_path / "art"
    (art / head).mkdir(parents=True)
    for f in (fetched / SHA).glob("*.log"):
        (art / head / f.name).write_text(f.read_text())
    snaps, _ = cr.load_snapshots(repo, art, "HEAD", UNTIL)
    return snaps[0].values if snaps else {}


def test_the_gates_own_value_line_is_read_as_storage_touch(tmp_path, capsys) -> None:
    """The control: the reader does pick up the gate's line, so the absences below are not a reader that reads nothing."""
    log = _fan_in_log(tmp_path, capsys, [850] * 6)
    assert _values_check_review_reads(tmp_path, log, "success")["storage_touch"][0] == 5100


def test_a_red_run_with_every_report_is_not_read_as_the_storage_touch_value(tmp_path, capsys) -> None:
    log = _fan_in_log(tmp_path, capsys, [850] * 6, "--red-run")
    values = _values_check_review_reads(tmp_path, log, "failure")
    assert "storage_touch" not in values and values["storage_touch_red"][0] == 5100


def test_a_red_run_with_a_missing_report_is_not_read_as_the_storage_touch_value(tmp_path, capsys) -> None:
    log = _fan_in_log(tmp_path, capsys, [850] * 5, "--red-run")
    values = _values_check_review_reads(tmp_path, log, "failure")
    assert "storage_touch" not in values and values["storage_touch_partial"][0] == 4250
