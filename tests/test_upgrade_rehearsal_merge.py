# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests of the parallel form of the 6e gate (nexus-6e-parallel).

The ruling (Sam, 2026-12-14): the upgrade rehearsal may be per-start runs on different hosts whose
verdicts a merge step combines, under the same requirements as the serial run. A part is a normal
``--from-version`` run that records where it ran (tree, candidate, options); ``merge`` is the gate.

* every start the serial run would run for this candidate is present exactly once,
* every part has the same tree sha and the same candidate wheel version,
* no part used a non-default option (``--from-version`` itself is the split, not a relaxation),
* every start PASSED.

Anything else is FAILED or NOT RUN with the reason named, and only all four give PASSED, exit 0.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REPO = SCRIPTS.parent


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ur = _load("_ur_for_merge_tests", "upgrade_rehearsal.py")
mg = _load("_urm_for_merge_tests", "upgrade_rehearsal_merge.py")

STARTS = ["8.7.1", "7.99.0", "7.76.0", "8.2.0", "8.2.0+engine-first"]
SHA = "a" * 40
GATE = "UPGRADE REHEARSAL GATE:"


def _run(version: str, state: str = "PASSED", target: str = "wheel conexus-8.8.0-py3-none-any.whl") -> dict:
    ok = state == "PASSED"
    steps = [
        ur.StepResult(name=n, status="ok", exit_code=0, wall_s=1.0)
        for n in ur.JUDGED_STEPS
    ]
    if not ok:
        steps[1] = ur.StepResult(
            name="upgrade", status="ceiling", exit_code=None, wall_s=700.0,
            reason="ran past its 600 s ceiling",
        )
    return ur.build_verdict(
        from_version=version,
        target=target,
        steps=steps,
        findings=[],
        prepare={"verdict": "prepared", "collections": {"a": 60_000}},
        floor=1,
    )


def _part(
    starts: list[str],
    *,
    states: dict[str, str] | None = None,
    tree: str | None = SHA,
    diff: str = "",
    candidate: str | None = "8.8.0",
    flags: tuple[str, ...] = ("--from-version",),
    expected: list[str] | None = None,
    engine: str | None = "0.1.211",
    host: str = "chas",
    kind: str = "wheel",
) -> dict:
    states = states or {}
    return {
        "passed": False,
        "result": "NOT THE RELEASE GATE",
        "exit_code": 2,
        "non_default_flags": list(flags),
        "runs": [_run(v, states.get(v, "PASSED")) for v in starts],
        "part": {
            "tree_sha": tree,
            "tree_diff": diff,
            "candidate": candidate,
            "target_kind": kind,
            "engine_pin": engine,
            "expected_starts": STARTS if expected is None else expected,
            "starts": starts,
            "host": host,
        },
    }


def _write(tmp_path: Path, name: str, data: dict) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data))
    return path


def _two(tmp_path: Path, a: dict, b: dict) -> list[Path]:
    return [_write(tmp_path, "part-1.json", a), _write(tmp_path, "part-2.json", b)]


def _split() -> tuple[dict, dict]:
    return _part(["7.76.0", "8.7.1"]), _part(["7.99.0", "8.2.0", "8.2.0+engine-first"], host="qwent")


def _last(text: str) -> str:
    return text.strip().splitlines()[-1]


def test_all_starts_present_once_and_passed_is_the_gate_passed(tmp_path: Path) -> None:
    a, b = _split()
    res = mg.merge(_two(tmp_path, a, b))
    assert res.code == 0 and res.word == "PASSED"
    last = _last(res.text)
    assert last.startswith(f"{GATE} PASSED: from ")
    for v in STARTS:
        assert v in last
    # the combined step table of every start is printed, ahead of the gate line
    assert res.text.count("upgrade rehearsal: from ") == 5
    # the same line the serial run prints for the same five verdicts, in the serial order
    serial = ur.gate_result([_run(v) for v in STARTS], [])[1]
    assert last == serial
    assert sum(1 for ln in res.text.splitlines() if ln.startswith(GATE)) == 1


def test_a_part_alone_is_not_the_gate(tmp_path: Path) -> None:
    res = mg.merge([_write(tmp_path, "p.json", _part(["7.76.0"]))])
    assert res.code == 2 and res.word == "NOT RUN"
    assert "8.7.1" in res.text and "missing" in res.text


def test_a_missing_start_is_not_run_and_named(tmp_path: Path) -> None:
    a, b = _split()
    b["runs"] = [r for r in b["runs"] if r["from_version"] != "8.2.0+engine-first"]
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN")
    assert "missing" in last and "8.2.0+engine-first" in last


def test_a_part_file_that_never_arrived_is_not_run(tmp_path: Path) -> None:
    a, _ = _split()
    res = mg.merge([_write(tmp_path, "part-1.json", a), tmp_path / "part-2.json"])
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN")
    assert "part-2.json" in last


def test_a_duplicated_start_is_not_run_and_named(tmp_path: Path) -> None:
    a, b = _split()
    b["runs"].append(_run("7.76.0"))
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN")
    assert "twice" in last and "7.76.0" in last


def test_a_start_the_candidate_would_not_run_is_not_run_and_named(tmp_path: Path) -> None:
    a, b = _split()
    b["runs"].append(_run("8.0.0"))
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 2 and "8.0.0" in last and "not a start" in last


def test_parts_from_different_trees_are_not_run_and_say_so(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["tree_sha"] = "b" * 40
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN")
    assert "tree sha" in last and "a" * 12 in last and "b" * 12 in last


def test_parts_over_different_uncommitted_changes_do_not_match(tmp_path: Path) -> None:
    a, b = _split()
    a["part"]["tree_diff"] = "1" * 64
    b["part"]["tree_diff"] = "2" * 64
    res = mg.merge(_two(tmp_path, a, b))
    assert res.code == 2 and "uncommitted" in _last(res.text)


def test_a_part_with_no_tree_sha_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    a["part"]["tree_sha"] = None
    b["part"]["tree_sha"] = None
    res = mg.merge(_two(tmp_path, a, b))
    assert res.code == 2 and "tree sha" in _last(res.text)


def test_parts_for_different_candidate_versions_are_not_run(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["candidate"] = "8.8.1"
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN")
    assert "candidate" in last and "8.8.0" in last and "8.8.1" in last


def test_a_published_candidate_and_a_built_wheel_are_not_one_candidate(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["target_kind"] = "release"
    res = mg.merge(_two(tmp_path, a, b))
    assert res.code == 2 and "candidate" in _last(res.text)


def test_parts_that_pin_different_engines_are_not_run(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["engine_pin"] = "0.1.212"
    res = mg.merge(_two(tmp_path, a, b))
    assert res.code == 2 and "engine" in _last(res.text)


def test_a_non_default_option_is_not_the_release_gate(tmp_path: Path) -> None:
    a, b = _split()
    a["non_default_flags"] = ["--from-version", "--engine-jar"]
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT THE RELEASE GATE")
    assert "--engine-jar" in last
    assert "--from-version" not in last, "the split itself is not a relaxation"


def test_a_ceiling_flag_in_the_second_part_counts_too(tmp_path: Path) -> None:
    a, b = _split()
    b["non_default_flags"] = ["--from-version", "--upgrade-ceiling"]
    res = mg.merge(_two(tmp_path, a, b))
    assert res.code == 2 and "--upgrade-ceiling" in _last(res.text)


def test_one_failed_start_fails_the_gate_and_is_named(tmp_path: Path) -> None:
    a, b = _split()
    b = _part(["7.99.0", "8.2.0", "8.2.0+engine-first"], states={"8.2.0": "FAILED"}, host="qwent")
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 1 and last.startswith(f"{GATE} FAILED")
    assert "8.2.0 (at upgrade)" in last


def test_a_failed_start_outranks_a_missing_one(tmp_path: Path) -> None:
    a = _part(["7.76.0"], states={"7.76.0": "FAILED"})
    res = mg.merge([_write(tmp_path, "p.json", a)])
    last = _last(res.text)
    assert res.code == 1 and last.startswith(f"{GATE} FAILED")
    assert "7.76.0" in last and "missing" in last


def test_a_verdict_from_a_driver_without_the_part_record_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    del a["part"]
    res = mg.merge(_two(tmp_path, a, b))
    last = _last(res.text)
    assert res.code == 2 and "part-1.json" in last and "part record" in last


def test_a_full_serial_verdict_merges_to_the_same_pass(tmp_path: Path) -> None:
    serial = _part(STARTS, flags=())
    res = mg.merge([_write(tmp_path, "verdict.json", serial)])
    assert res.code == 0 and _last(res.text).startswith(f"{GATE} PASSED")


def test_merged_json_records_the_decision(tmp_path: Path) -> None:
    a, b = _split()
    res = mg.merge(_two(tmp_path, a, b))
    assert res.combined["result"] == "PASSED" and res.combined["exit_code"] == 0
    assert [r["from_version"] for r in res.combined["runs"]] == STARTS
    assert res.combined["parallel"]["tree_sha"] == SHA
    assert res.combined["parallel"]["problems"] == []


def test_the_cli_exit_code_and_last_line_are_the_gates(tmp_path: Path) -> None:
    a, b = _split()
    files = [str(p) for p in _two(tmp_path, a, b)]
    out = tmp_path / "merged.json"
    cp = subprocess.run(
        [sys.executable, str(SCRIPTS / "upgrade_rehearsal_merge.py"), "merge", "--json-out", str(out), *files],
        capture_output=True, text=True, check=False,
    )
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert _last(cp.stdout).startswith(f"{GATE} PASSED")
    assert json.loads(out.read_text())["result"] == "PASSED"
    b["runs"].pop()
    files = [str(p) for p in _two(tmp_path, a, b)]
    cp = subprocess.run(
        [sys.executable, str(SCRIPTS / "upgrade_rehearsal_merge.py"), "merge", *files],
        capture_output=True, text=True, check=False,
    )
    assert cp.returncode == 2 and _last(cp.stdout).startswith(f"{GATE} NOT RUN")


# --- the parts: the driver records what the merge checks ---------------------------------------


PUBLISHED = "7.76.0,7.99.0,8.0.0"


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("NEXUS_SERVICE_JAR", raising=False)
    monkeypatch.setattr(ur, "fetch_published_versions", lambda: PUBLISHED.split(","))

    def rehearse(version: str, cfg: object) -> dict:
        return _run(version, target="conexus 9.9.9")

    monkeypatch.setattr(ur, "rehearse", rehearse)
    yield ur
    ur._EXIT.__init__()


def _part_run(driver, tmp_path: Path, name: str, spec: str, *extra: str) -> tuple[int, Path]:
    out = tmp_path / f"{name}.json"
    rc = driver.main(
        ["--work", str(tmp_path / name), "--target-release", "9.9.9", "--from-version", spec,
         "--json-out", str(out), *extra]
    )
    return rc, out


def test_a_part_run_is_not_the_gate_and_records_its_provenance(driver, tmp_path: Path) -> None:
    rc, out = _part_run(driver, tmp_path, "p1", "8.0.0,7.76.0")
    data = json.loads(out.read_text())
    assert rc == 2 and data["result"] == "NOT THE RELEASE GATE"
    assert [r["from_version"] for r in data["runs"]] == ["8.0.0", "7.76.0"]
    part = data["part"]
    assert part["candidate"] == "9.9.9" and part["target_kind"] == "release"
    assert part["starts"] == ["8.0.0", "7.76.0"]
    assert part["expected_starts"] == ["8.0.0", "7.99.0", "7.76.0"]
    head = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    assert part["tree_sha"] == (head.stdout.strip() if head.returncode == 0 else None)
    assert isinstance(part["host"], str) and part["host"]


def test_two_parts_of_a_real_driver_merge_to_the_release_gate(driver, tmp_path: Path) -> None:
    _, a = _part_run(driver, tmp_path, "p1", "8.0.0,7.76.0")
    _, b = _part_run(driver, tmp_path, "p2", "7.99.0")
    res = mg.merge([a, b])
    assert res.code == 0, res.text
    assert _last(res.text) == f"{GATE} PASSED: from 8.0.0, 7.99.0, 7.76.0 to conexus 9.9.9"


def test_a_part_that_used_another_option_stays_non_default_in_the_merge(driver, tmp_path: Path) -> None:
    _, a = _part_run(driver, tmp_path, "p1", "8.0.0,7.76.0", "--silence-limit", "99")
    _, b = _part_run(driver, tmp_path, "p2", "7.99.0")
    res = mg.merge([a, b])
    assert res.code == 2 and "--silence-limit" in _last(res.text)


def test_from_version_takes_a_list_and_refuses_a_repeat_or_an_unknown_start() -> None:
    pub = PUBLISHED.split(",")
    assert ur.resolve_from_versions("7.99.0", pub, candidate="9.9.9") == ["7.99.0"]
    assert ur.resolve_from_versions("7.76.0,8.0.0", pub, candidate="9.9.9") == ["7.76.0", "8.0.0"]
    with pytest.raises(ur.RehearsalError, match="twice"):
        ur.resolve_from_versions("7.76.0,7.76.0", pub, candidate="9.9.9")
    with pytest.raises(ur.RehearsalError, match="not a published"):
        ur.resolve_from_versions("7.76.0,6.0.0", pub, candidate="9.9.9")


# --- the split: which start runs on which host --------------------------------------------------


@pytest.mark.parametrize("parts", [1, 2, 3, 5, 8])
def test_every_start_lands_in_exactly_one_part(parts: int) -> None:
    got = mg.partition(STARTS, parts)
    flat = [v for part in got for v in part]
    assert sorted(flat) == sorted(STARTS)
    assert len(got) == min(parts, len(STARTS)) and all(got)


def test_two_hosts_get_two_and_three_starts_with_the_longest_start_alone_with_one_other() -> None:
    a, b = mg.partition(STARTS, 2)
    assert sorted((len(a), len(b))) == [2, 3]
    heavy = a if "7.76.0" in a else b
    assert len(heavy) == 2, "7.76.0 is the longest start: it shares a host with one start, not two"


def test_plan_prints_one_from_version_list_per_part() -> None:
    cp = subprocess.run(
        [sys.executable, str(SCRIPTS / "upgrade_rehearsal_merge.py"), "plan", "--parts", "2",
         "--candidate", "8.8.0", "--published-versions", "7.76.0,7.99.0,8.2.0,8.7.1"],
        capture_output=True, text=True, check=False,
    )
    assert cp.returncode == 0, cp.stderr
    lines = cp.stdout.strip().splitlines()
    assert len(lines) == 2
    assert sorted(",".join(lines).split(",")) == sorted(STARTS)


# --- the driver script ----------------------------------------------------------------------------


def test_the_parallel_script_starts_one_lab_remote_run_per_host() -> None:
    cp = subprocess.run(
        ["bash", str(REPO / "tests/e2e/upgrade-rehearsal-parallel.sh"), "--dry-run",
         "--candidate", "8.8.0", "--published-versions", "7.76.0,7.99.0,8.2.0,8.7.1"],
        capture_output=True, text=True, check=False,
    )
    assert cp.returncode == 0, cp.stdout + cp.stderr
    runs = [ln for ln in cp.stdout.splitlines() if ln.startswith("DRY RUN: lab-remote")]
    assert len(runs) == 2
    hosts = [ln.split("--host ")[1].split()[0] for ln in runs]
    assert hosts == ["chas", "qwent"], "one part per host: a copy takes one run at a time"
    assert all("-c lab-m" in ln and "tests/e2e/upgrade-rehearsal.sh" in ln for ln in runs)
    outs = [ln.split("--json-out ")[1].split()[0] for ln in runs]
    assert len(set(outs)) == 2
    fetched = [ln.split("--fetch ")[1].split()[0] for ln in runs]
    assert fetched == outs
    starts = [ln.split("--from-version ")[1].split()[0] for ln in runs]
    assert sorted(",".join(starts).split(",")) == sorted(STARTS)
    assert "chas!" not in cp.stdout
    assert any(ln.startswith("DRY RUN: ") and "upgrade_rehearsal_merge.py merge" in ln for ln in cp.stdout.splitlines())
