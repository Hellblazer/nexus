# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline checks for the 6e PostgreSQL major migration legs."""

from __future__ import annotations

import json
import os
import sys
import zipfile
from types import SimpleNamespace
from pathlib import Path

import pytest

from scripts import upgrade_rehearsal as driver

pg = driver._load_sibling("upgrade_rehearsal_pg_major")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX rehearsal")
@pytest.mark.parametrize("fault", [True, False])
def test_consent_only_at_migration_prompt(tmp_path: Path, fault: bool) -> None:
    child = """
import os, sys
assert sys.stdin.isatty() and sys.stdout.isatty()
print('Upgrade PostgreSQL 17 to 19? [y/N]: ', end='', flush=True)
assert input() == 'y'
if os.getenv('NX_TEST_PG_MAJOR_FAIL_VALIDATION') == '1':
    print('NX_TEST_PG_MAJOR_VALIDATION_FAILED')
    sys.exit(1)
"""
    elapsed = pg.attend(
        [sys.executable, "-c", child],
        dict(os.environ),
        tmp_path,
        pg.Options(fault),
        timeout=5,
    )
    assert elapsed >= 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX rehearsal")
@pytest.mark.parametrize(
    ("question", "rc", "fault"),
    [
        ("Remove data? [y/N]", 0, False),
        ("Upgrade PostgreSQL 17 to 19? [y/N]", 1, True),
        ("Upgrade PostgreSQL 17 to 19? [y/N]", 0, True),
    ],
)
def test_wrong_prompt_or_unrelated_failure_never_passes(
    tmp_path: Path, question: str, rc: int, fault: bool
) -> None:
    child = f"print({question!r}, flush=True); raise SystemExit({rc})"
    with pytest.raises(RuntimeError):
        pg.attend(
            [sys.executable, "-c", child],
            dict(os.environ),
            tmp_path,
            pg.Options(fault),
            timeout=5,
        )


@pytest.mark.parametrize(("seconds", "expected"), [(150, 0), (150.01, 1), (0, 1), (None, 1), (float("nan"), 1)])
def test_both_starts_are_required_and_isolated(tmp_path: Path, seconds: float | None, expected: int) -> None:

    calls = []

    def rehearse(version, cfg):
        calls.append((version, cfg.work, cfg.pg_major.fault))
        return {
            "pg_major": True,
            "job_seconds": None if cfg.pg_major.fault else seconds,
            "major": 17 if cfg.pg_major.fault else 19,
        }

    cfg = driver.Config(
        tmp_path,
        tmp_path,
        "candidate",
        "label",
        "9.0.0",
        driver.REAL_PREPARE_CMD,
        50000,
        "query",
        "sentinel",
        10,
        {},
    )
    out = tmp_path / "result.json"
    code = pg.run_pair(
        SimpleNamespace(
            rehearse=rehearse, write_verdict=driver.write_verdict, say=print
        ),
        cfg,
        out,
        pg.Options(False),
    )
    assert [c[0] for c in calls] == ["8.10.11", "8.10.11"]
    assert [c[1].name for c in calls] == ["from-8.11.0-forward", "from-8.11.0-rollback"]
    assert [c[2] for c in calls] == [False, True]
    evidence = json.loads(out.read_text())
    assert code == expected
    assert evidence["ceiling_s"] == 150
    assert evidence["complete"] and evidence["passed"] == (expected == 0)
    assert evidence["runs"][1]["major"] == 17
    if seconds == 150.01:
        assert evidence["runs"][0]["job_seconds"] == seconds
        assert "150" in evidence["runs"][0]["error"]


@pytest.mark.parametrize("failed_leg", ["forward", "rollback", None])
def test_driver_dispatches_measured_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failed_leg: str | None
) -> None:

    wheel = tmp_path / "conexus-8.12.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            "nexus/engine_version.py", "REQUIRED_ENGINE_VERSION = (1, 0, 3)\n"
        )
    monkeypatch.setattr(driver, "install_exit_handlers", lambda: None)
    monkeypatch.delenv("NEXUS_SERVICE_JAR", raising=False)
    monkeypatch.delenv("NX_ENGINE_FROM_DRAFT", raising=False)

    monkeypatch.setattr(driver, "fetch_published_versions", lambda: ["8.10.11", "8.11.0"])

    def fake(version, cfg):
        assert version == "8.10.11"
        assert cfg.expected_engine == "1.0.3"
        leg = "rollback" if cfg.pg_major.fault else "forward"
        if failed_leg == leg:
            raise RuntimeError(f"failed {leg}")
        if cfg.pg_major.fault:
            return {"major": 17, "pg_major": True}
        return {"major": 19, "pg_major": True, "job_seconds": 2.5}

    monkeypatch.setattr(driver, "rehearse", fake)
    assert (
        driver.main(
            [
                "--work",
                str(tmp_path),
                "--target-wheel",
                str(wheel),
                "--pg-major",
            ]
        )
        == int(failed_leg is not None)
    )
    evidence = json.loads((tmp_path / "verdict.json").read_text())
    assert [row["leg"] for row in evidence["runs"]] == ["forward", "rollback"]
    assert evidence["passed"] == (failed_leg is None)
    assert evidence["source"]["wheel_content_sha256"]
    assert evidence["ceiling_s"] == 150
    if failed_leg:
        assert [r["error"] for r in evidence["runs"] if "error" in r] == [f"failed {failed_leg}"]
    word = "FAILED" if failed_leg else "PASSED"
    assert capsys.readouterr().out.splitlines()[-1].startswith(f"UPGRADE REHEARSAL GATE: {word}: PG major supplement")


_PG_KNOWLEDGE = (
    '{"c1": [27000, 1, "c1-hash"], "c3": [27000, 1, "c3-hash"], '
    '"c5": [27000, 1, "c5-hash"], "c7": [5000, 1, "c7-hash"]}'
)
_PG_REPO = '{"code": [12, "code-hash"], "docs": [12, "docs-hash"]}'
_PG_PCI = (
    '{"c1": ["pci_111111111111111111111111", {"rows": 27001}], '
    '"c3": ["pci_333333333333333333333333", {"rows": 27001}], '
    '"c5": ["pci_555555555555555555555555", {"rows": 27001}]}'
)


def _pg_reply(major: int, **overrides: str):
    replies = {
        "server_version_num": {17: "170012", 19: "190000"}[major],
        "vector_version": "1.0.0",
        "knowledge": _PG_KNOWLEDGE,
        "repo": _PG_REPO,
        "pci_anchors": _PG_PCI,
        "pci_scope": (
            "tenant_id = 'fixture' AND embedding_model = 'bge-768' AND collection_id = '1'"
        ),
        "pci_plan": (
            "Limit (actual rows=1 loops=1)\n"
            "  ->  Index Scan using pci_111111111111111111111111 on chunks_leaf "
            "(actual rows=1 loops=1)"
        ),
        "gin": "gin_index_check passed: nexus.chunks_leaf_chunk_tsv_idx",
        **overrides,
    }

    def sql(query: str) -> str:
        key = query.split("/* prospero:", 1)[1].split(" */", 1)[0]
        if major == 17:
            assert key not in {"vector_version", "pci_scope", "pci_plan", "gin"}
        return replies[key]

    return sql


def test_capture_pg_returns_comparable_knowledge_repo_and_pci_evidence() -> None:
    old = pg.capture_pg(_pg_reply(17), 17)
    new = pg.capture_pg(_pg_reply(19), 19)
    assert (
        old
        == new
        == {
            "knowledge": _PG_KNOWLEDGE,
            "repo": _PG_REPO,
            "pci_anchors": _PG_PCI,
        }
    )


@pytest.mark.parametrize(
    ("major", "probe", "result", "error"),
    [
        (17, "server_version_num", "170011", r"17\.12"),
        (19, "server_version_num", "170012", r"19\.0"),
        (19, "vector_version", "0.8.7", r"vector"),
        (19, "knowledge", _PG_KNOWLEDGE.replace("27000", "26999", 1), r"knowledge"),
        (
            19,
            "knowledge",
            _PG_KNOWLEDGE.replace("27000, 1", "27000, 0", 1),
            r"sentinel",
        ),
        (19, "repo", "{}", r"repo"),
        (19, "pci_anchors", "{}", r"PCI anchor"),
        (
            19,
            "pci_plan",
            "  ->  Index Scan using chunks_leaf_embedding_idx on chunks_leaf",
            r"PCI plan",
        ),
        (
            19,
            "pci_plan",
            "  ->  Index Scan using pci_111111111111111111111111 on chunks_leaf (never executed)",
            r"PCI plan",
        ),
        (19, "gin", "", r"gin_index_check"),
    ],
)
def test_capture_pg_rejects_incomplete_evidence(
    major: int, probe: str, result: str, error: str
) -> None:
    with pytest.raises(RuntimeError, match=error):
        pg.capture_pg(_pg_reply(major, **{probe: result}), major)


def test_capture_pg_reports_failed_gin_probe() -> None:
    good_sql = _pg_reply(19)

    def sql(query: str) -> str:
        if "/* prospero:gin */" in query:
            raise ValueError("function gin_index_check(regclass) does not exist")
        return good_sql(query)

    with pytest.raises(RuntimeError, match="gin_index_check failed"):
        pg.capture_pg(sql, 19)


def test_retention_requires_binaries_and_durable_phase(tmp_path: Path) -> None:
    data = tmp_path / "postgres.pg17"
    data.mkdir()
    (data / "PG_VERSION").write_text("17")
    with pytest.raises(RuntimeError, match="binaries"):
        pg.check_files(tmp_path, pg.Options(False))
    binary = tmp_path / "pg-bundle.pg17/bundle/bin/postgres"
    binary.parent.mkdir(parents=True)
    binary.touch()
    state = tmp_path / "service/pg-major-migration.json"
    state.parent.mkdir()
    state.write_text('{"phase":"swapped"}')
    with pytest.raises(RuntimeError, match="retained"):
        pg.check_files(tmp_path, pg.Options(False))
    state.write_text('{"phase":"retained"}')
    pg.check_files(tmp_path, pg.Options(False))


@pytest.mark.parametrize("leftover", ["postgres.next", "pg-bundle.next", "postgres.pg17", "pg-bundle.pg17"])
def test_restart_after_failure_requires_clean_rollback(tmp_path: Path, leftover: str) -> None:
    state = tmp_path / "service/pg-major-migration.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"phase": "copied"}))
    with pytest.raises(RuntimeError, match="rolled_back"):
        pg.check_files(tmp_path, pg.Options(True))
    state.write_text(json.dumps({"phase": "rolled_back"}))
    pg.check_files(tmp_path, pg.Options(True))
    (tmp_path / leftover).mkdir()
    with pytest.raises(RuntimeError, match=leftover):
        pg.check_files(tmp_path, pg.Options(True))


@pytest.mark.parametrize(
    "question",
    [
        "Discard PostgreSQL 17 data for 19? [y/N]",
        "Upgrade PostgreSQL 17 to 19? [y/N]",
    ],
)
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX rehearsal")
def test_never_answer_destructive_or_repeat_prompt(
    tmp_path: Path, question: str
) -> None:
    child = """
import sys
question = sys.argv[1]
print(question, flush=True)
if input() == "y":
    print("Erase retained copy? [y/N]", flush=True)
    print("unexpected extra input", input())
"""
    with pytest.raises(RuntimeError, match="unexpected consent"):
        pg.attend(
            [sys.executable, "-c", child, question],
            dict(os.environ),
            tmp_path,
            pg.Options(False),
            timeout=3,
        )
    output = (tmp_path / "pg-major.log").read_text()
    assert ("Erase retained" in output) == question.startswith("Upgrade")


def test_measurement_uses_durable_job_phases(tmp_path: Path) -> None:
    path = tmp_path / "service/pg-major-migration.json"
    path.parent.mkdir()
    row = {
        "phase": "retained",
        "system_identifier": "413",
        "source_major": 17,
        "target_major": 19,
        "phase_times": {"planned": 10, "admitted": 34, "retained": 42.25},
    }
    path.write_text(json.dumps(row))
    assert pg.job_seconds(tmp_path, "413") == 32.25
    with pytest.raises(RuntimeError, match="source"):
        pg.job_seconds(tmp_path, "999")
    for invalid in [None, -1, float("nan"), 55, True]:
        row["phase_times"]["admitted"] = invalid
        path.write_text(json.dumps(row))
        with pytest.raises(RuntimeError, match="timing"):
            pg.job_seconds(tmp_path, "413")

@pytest.mark.parametrize("outcome", ["rollback_incomplete", "followup_failed", "missing_fault", "offline", "restored"])
def test_rollback_must_succeed_before_a_restart_can_repair_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    cfg = SimpleNamespace(pg_major=pg.Options(True), python="python", target_spec="wheel",
                          candidate="9.0.0", expected_engine=None, sentinel_query="query", sentinel_expect="found")
    (tmp_path / "service").mkdir()
    starts = []
    attempted = False
    version = ""

    def record(result: str) -> None:
        status = "restored" if result in {"offline", "missing_fault"} else result
        (tmp_path / "pg-upgrade-status.json").write_text(json.dumps(
            {"phase": status, "source_major": 17, "target_major": 19}))
        (tmp_path / "service/pg-major-migration.json").write_text(json.dumps({
            "phase": "copied" if result == "rollback_incomplete" else "rolled_back",
            "system_identifier": "77",
            "check_failure": None if result == "missing_fault" else f"forced by {pg.FAULT}",
        }))

    def attend(*args, **kwargs):
        nonlocal attempted
        attempted = True
        assert kwargs["log"] == tmp_path.parent / "logs/pg-major.log"
        record(outcome)
        return 1.0

    def command(args, **kwargs):
        nonlocal version
        if args[0] == "uv":
            version = "8.11.0" if args[-1] == "conexus==8.11.0" else "9.0.0"
        if args[-1] == "start":
            starts.append(args)
            record("restored")  # a start could hide a failed recovery
        text = f"nx {version}" if args[-1] == "--version" else "found"
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    def query(sql):
        if attempted and not starts and outcome == "offline":
            return None
        return [["77" if "pg_control_system" in sql else _pg_reply(17)(sql)]]

    monkeypatch.setattr(pg, "attend", attend)
    monkeypatch.setattr(pg, "subprocess", SimpleNamespace(run=command, DEVNULL=-3))
    args = (driver, cfg, {}, tmp_path, tmp_path, "nx", SimpleNamespace(sql=query))
    if outcome == "restored":
        assert pg.exercise(*args)["major"] == 17
        assert len(starts) == 1
    else:
        with pytest.raises(RuntimeError, match="rollback|unavailable|restored"):
            pg.exercise(*args)
        assert not starts
