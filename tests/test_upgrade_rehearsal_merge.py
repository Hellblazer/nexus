# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline tests of the parallel form of the 6e gate (nexus-6e-parallel).

The ruling (Sam, 2026-12-14): the upgrade rehearsal may be per-start runs on different hosts whose
verdicts a merge step combines, under the same requirements as the serial run. A part is a normal
``--from-version`` run that records where it ran (tree, candidate, options); ``merge`` is the gate.

* every start the serial run would run for this candidate is present exactly once,
* every part has the same tree sha, candidate wheel version, wheel contents, engine pin and run id,
* no part used a non-default option (``--from-version`` itself is the split, not a relaxation),
* every start PASSED, and every part ended with the wrapper's exit 2 and a NOT THE RELEASE GATE line.

Anything else is FAILED or NOT RUN with the reason named, and only all of them give PASSED, exit 0.
"""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tests._rehearsal_parts import (  # noqa: E402
    CLEAN_LINE,
    DEFAULT_STARTS,
    GATE,
    PLAN_PUBLISHED,
    REPO,
    SCRIPTS,
    SHA,
    STARTS,
    _part,
    _run,
    _split,
    _two,
    _write,
    mg,
    ur,
)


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


PUBLISHED = "7.76.0,7.99.0,8.0.0,8.2.0"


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
         "--json-out", str(out), "--run-id", "RUN1", *extra]
    )
    out.with_suffix(".rc").write_text(f"{rc}\n")  # what the parallel script leaves beside a part
    out.with_suffix(".out").write_text(CLEAN_LINE + "\n" if rc == 2 else "")
    return rc, out


def test_a_part_run_is_not_the_gate_and_records_its_provenance(driver, tmp_path: Path) -> None:
    rc, out = _part_run(driver, tmp_path, "p1", "8.2.0,7.76.0")
    data = json.loads(out.read_text())
    assert rc == 2 and data["result"] == "NOT THE RELEASE GATE"
    assert [r["from_version"] for r in data["runs"]] == ["8.2.0", "7.76.0"], "a hand part may still name 7.76.0"
    part = data["part"]
    assert part["candidate"] == "9.9.9" and part["target_kind"] == "release" and part["run_id"] == "RUN1"
    assert part["wheel_content_sha256"] is None
    assert part["starts"] == ["8.2.0", "7.76.0"]
    assert part["expected_starts"] == ["8.2.0", "8.2.0+engine-first"], "neither 7.76.0 nor the last 7.x is in the default set (nexus-uy54u)"
    head = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    assert part["tree_sha"] == (head.stdout.strip() if head.returncode == 0 else None)
    assert isinstance(part["host"], str) and part["host"]


def test_two_parts_of_a_real_driver_merge_to_the_release_gate(driver, tmp_path: Path) -> None:
    _, a = _part_run(driver, tmp_path, "p1", "8.2.0")
    _, b = _part_run(driver, tmp_path, "p2", "8.2.0+engine-first")
    res = mg.merge([a, b])
    assert res.code == 0, res.text
    assert _last(res.text) == f"{GATE} PASSED: from 8.2.0, 8.2.0+engine-first to conexus 9.9.9"


def test_a_part_that_used_another_option_stays_non_default_in_the_merge(driver, tmp_path: Path) -> None:
    _, a = _part_run(driver, tmp_path, "p1", "8.2.0", "--silence-limit", "99")
    _, b = _part_run(driver, tmp_path, "p2", "8.2.0+engine-first")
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
         "--candidate", "8.8.0", "--published-versions", ",".join(PLAN_PUBLISHED)],
        capture_output=True, text=True, check=False,
    )
    assert cp.returncode == 0, cp.stderr
    lines = cp.stdout.strip().splitlines()
    assert len(lines) == 2
    assert sorted(",".join(lines).split(",")) == sorted(DEFAULT_STARTS), "the plan's starts are the default set, which has no 7.76.0"


def test_assign_fills_the_preferred_hosts_slots_longest_start_first() -> None:
    """One part per start: 7.76.0, 7.99.0 and 8.2.0 on the first host, 8.2.0+engine-first on the second, the lightest start on the third."""
    got = mg.assign(STARTS, [3, 1, 1])
    assert dict(zip(STARTS, got, strict=True)) == {
        "8.7.1": 2, "7.99.0": 0, "7.76.0": 0, "8.2.0": 0, "8.2.0+engine-first": 1,
    }


def test_the_weights_are_the_measured_seconds_in_order() -> None:
    w = {s: mg.plan_weight(s) for s in STARTS}
    assert w == {"7.76.0": 930, "7.99.0": 820, "8.2.0": 540, "8.2.0+engine-first": 485, "8.7.1": 100}


def test_assign_with_one_slot_each_takes_the_hosts_in_order() -> None:
    assert mg.assign(["8.7.1", "7.99.0"], [1, 1, 1]) == [1, 0], "the heavier start takes the first host"
    assert mg.assign(["8.2.0", "7.99.0"], [1, 1, 1]) == [1, 0], "7.99.0 is the longer start"
    assert mg.assign(["8.2.0", "8.2.0+engine-first"], [1, 1, 1]) == [0, 1], "the plain 8.2.0 start is the longer"
    assert mg.assign(STARTS, [5]) == [0] * len(STARTS)
    assert mg.assign(["8.7.1"], [1, 1, 1]) == [0], "the later hosts stay empty"


def test_assign_starts_a_second_round_when_the_starts_outnumber_the_slots() -> None:
    got = mg.assign(STARTS, [1, 1])
    by_host = {h: [s for s, g in zip(STARTS, got, strict=True) if g == h] for h in (0, 1)}
    assert by_host == {0: ["8.7.1", "7.76.0", "8.2.0"], 1: ["7.99.0", "8.2.0+engine-first"]}, "7.76.0, 8.2.0, then the lightest start in round 2"
    assert mg.rounds(5, [1, 1]) == 3 and mg.rounds(5, [3, 1, 1]) == 1 and mg.rounds(6, [3, 1, 1]) == 2


def test_assign_refuses_a_host_with_no_slot() -> None:
    with pytest.raises(ValueError, match="at least one slot"):
        mg.assign(STARTS, [2, 0])


def _plan_per_start(*extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "upgrade_rehearsal_merge.py"), "plan", "--per-start", *extra,
         "--candidate", "8.8.0", "--published-versions", ",".join(PLAN_PUBLISHED)],
        capture_output=True, text=True, check=False,
    )


def test_plan_per_start_prints_a_host_index_a_start_and_its_weight_per_line_in_serial_order() -> None:
    cp = _plan_per_start("--hosts", "3", "--slots", "3,1,1")
    assert cp.returncode == 0, cp.stderr
    rows = [ln.split(" ") for ln in cp.stdout.strip().splitlines()]
    assert [r[1] for r in rows] == DEFAULT_STARTS and not any(ln.startswith("#") for ln in cp.stdout.splitlines())
    assert [int(r[0]) for r in rows] == mg.assign(DEFAULT_STARTS, [3, 1, 1])
    assert [int(r[2]) for r in rows] == [mg.plan_weight(s) for s in DEFAULT_STARTS]


def test_plan_per_start_says_so_on_one_comment_line_when_it_needs_a_second_round() -> None:
    cp = _plan_per_start("--hosts", "2", "--slots", "1,1")
    notes = [ln for ln in cp.stdout.splitlines() if ln.startswith("#")]
    assert cp.returncode == 0 and len(notes) == 1 and "3 starts over 2 slots" in notes[0] and "second round" in notes[0]
    assert "one after another" not in notes[0] and "wait" not in notes[0], "slots are placement only"
    assert [int(ln.split(" ")[0]) for ln in cp.stdout.splitlines() if not ln.startswith("#")] == mg.assign(DEFAULT_STARTS, [1, 1])


def test_plan_per_start_gives_each_host_one_slot_without_slots() -> None:
    cp = _plan_per_start("--hosts", "3")
    assert [int(ln.split(" ")[0]) for ln in cp.stdout.splitlines() if not ln.startswith("#")] == mg.assign(DEFAULT_STARTS, [1, 1, 1])


@pytest.mark.parametrize("extra", [[], ["--hosts", "3", "--slots", "2,2"], ["--hosts", "3", "--slots", "2,x,1"], ["--hosts", "3", "--slots", "2,0,1"]])
def test_plan_per_start_needs_hosts_and_slots_that_fit_them(extra: list[str]) -> None:
    cp = _plan_per_start(*extra)
    assert cp.returncode == 2 and ("--hosts" in cp.stderr or "--slots" in cp.stderr)


# --- the wrapper's own outcome for each part (review round 1) ------------------------------------


WORD_CODE = {"PASSED": 0, "FAILED": 1, "NOT RUN": 2, "NOT THE RELEASE GATE": 2}


def _merged_with(tmp_path: Path, a: dict, b: dict, *, rc1: int | None = 2, line1: str | None = CLEAN_LINE,
                 rc2: int | None = 2, line2: str | None = CLEAN_LINE, **kw):
    files = [
        _write(tmp_path, "part-1.json", a, rc=rc1, line=line1),
        _write(tmp_path, "part-2.json", b, rc=rc2, line=line2),
    ]
    return mg.merge(files, **kw)


def test_exit_1_fails_the_gate_over_a_passed_verdict_file(tmp_path: Path) -> None:
    a, b = _split()
    survived = f"{GATE} FAILED: postmaster 4242 from x survived the run (was: {CLEAN_LINE})"
    res = _merged_with(tmp_path, a, b, rc1=1, line1=survived)
    last = _last(res.text)
    assert res.code == 1 and last.startswith(f"{GATE} FAILED")
    assert "part-1.json" in last and "postmaster 4242" in last
    assert all(r["state"] == "PASSED" for r in a["runs"]), "the verdict file said PASSED"


def test_exit_1_with_no_verdict_is_failed_not_not_run(tmp_path: Path) -> None:
    a, b = _split()
    files = _two(tmp_path, a, b)
    files[0].unlink()
    files[0].with_suffix(".rc").write_text("1\n")
    files[0].with_suffix(".out").write_text(f"{GATE} FAILED: wheel build failed (see x)\n")
    res = mg.merge(files)
    assert res.code == 1 and _last(res.text).startswith(f"{GATE} FAILED")
    assert "wheel build failed" in _last(res.text)


def test_a_failed_gate_line_fails_the_part_whatever_the_exit_code(tmp_path: Path) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b, rc2=2, line2=f"{GATE} FAILED: the driver ended without a verdict line")
    assert res.code == 1 and _last(res.text).startswith(f"{GATE} FAILED")


@pytest.mark.parametrize("rc", [98, 137, 255, 130, 75])
def test_an_infrastructure_exit_is_not_run_and_says_rerun(tmp_path: Path, rc: int) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b, rc2=rc, line2=None)
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN")
    assert f"exit {rc}" in last and "rerun the part" in last


def test_a_clean_part_whose_fetch_failed_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    files = _two(tmp_path, a, b)
    files[1].unlink()  # the wrapper ended well; the verdict never came back
    res = mg.merge(files)
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN") and "fetch failed" in last


def test_no_exit_code_recorded_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b, rc1=None)
    last = _last(res.text)
    assert res.code == 2 and "no exit code recorded" in last


def test_a_part_that_exits_0_with_passed_is_not_a_clean_part(tmp_path: Path) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b, rc1=0, line1=f"{GATE} PASSED: from 7.76.0 to x")
    assert res.code == 2 and _last(res.text).startswith(f"{GATE} NOT RUN")


def test_exit_2_with_a_not_run_line_is_not_a_clean_part(tmp_path: Path) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b, line1=f"{GATE} NOT RUN: no usable Python for the harness")
    assert res.code == 2 and _last(res.text).startswith(f"{GATE} NOT RUN")
    assert "no usable Python" in _last(res.text)


def test_a_failed_copy_of_a_duplicated_start_is_never_printed_as_passed(tmp_path: Path) -> None:
    a, b = _split()
    b["runs"].append(_run("7.76.0", "FAILED"))  # the failed copy is not the first one
    res = _merged_with(tmp_path, a, b)
    last = _last(res.text)
    assert res.code == 1 and last.startswith(f"{GATE} FAILED"), last
    assert "twice" in last and "7.76.0" in last


def test_a_start_with_an_unknown_state_is_not_run_not_passed(tmp_path: Path) -> None:
    a, b = _split()
    b["runs"][0] = _run("7.99.0", "SKIPPED")
    res = _merged_with(tmp_path, a, b)
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN") and "SKIPPED" in last
    assert "PASSED:" not in last


def test_an_unknown_state_beside_a_failed_start_is_failed(tmp_path: Path) -> None:
    a, b = _split()
    a["runs"][0] = _run("7.76.0", "FAILED")
    b["runs"][0] = _run("7.99.0", "SKIPPED")
    res = _merged_with(tmp_path, a, b)
    assert res.code == 1 and _last(res.text).startswith(f"{GATE} FAILED")


def test_a_pending_ceiling_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    b["runs"][0] = _run("7.99.0", "PENDING")
    res = _merged_with(tmp_path, a, b)
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN") and "7.99.0" in last


def test_the_last_line_and_the_exit_code_always_name_the_same_word(tmp_path: Path) -> None:
    def dup_failed(a: dict, b: dict) -> None:
        b["runs"].append(_run("7.76.0", "FAILED"))

    def dup_passed(a: dict, b: dict) -> None:
        b["runs"].append(_run("7.76.0"))

    def failed_second(a: dict, b: dict) -> None:
        b["runs"][1] = _run("8.2.0", "FAILED")

    def unknown(a: dict, b: dict) -> None:
        a["runs"][0] = _run("7.76.0", "SKIPPED")

    def pending(a: dict, b: dict) -> None:
        a["runs"][0] = _run("7.76.0", "PENDING")

    def missing(a: dict, b: dict) -> None:
        b["runs"].pop()

    def flagged(a: dict, b: dict) -> None:
        a["non_default_flags"] = ["--from-version", "--standin"]

    def other_tree(a: dict, b: dict) -> None:
        b["part"]["tree_sha"] = "c" * 40

    seen: set[str] = set()
    for mutate in (lambda a, b: None, dup_failed, dup_passed, failed_second, unknown, pending, missing,
                   flagged, other_tree):
        a, b = _split()
        mutate(a, b)
        res = _merged_with(tmp_path, a, b)
        last = _last(res.text)
        word = next(w for w in sorted(WORD_CODE, key=len, reverse=True) if last.startswith(f"{GATE} {w}"))
        assert word == res.word and res.code == WORD_CODE[word], (mutate, last)
        assert res.combined["exit_code"] == res.code and res.combined["result"] == res.word
        seen.add(word)
    assert seen == set(WORD_CODE), seen


# --- what the parts must agree on (run id, wheel, engine, planned starts) ------------------------


def test_a_part_of_another_run_is_a_stale_file(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["run_id"] = "RUN0"
    res = _merged_with(tmp_path, a, b, run_id="RUN1")
    last = _last(res.text)
    assert res.code == 2 and "stale file" in last and "part-2.json" in last


def test_parts_of_two_runs_do_not_merge_even_without_a_run_id_given(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["run_id"] = "RUN0"
    res = _merged_with(tmp_path, a, b)
    assert res.code == 2 and "run id" in _last(res.text)


def test_a_part_with_no_run_id_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    a["part"]["run_id"] = b["part"]["run_id"] = None
    res = _merged_with(tmp_path, a, b)
    assert res.code == 2 and "no run id recorded" in _last(res.text)


def test_parts_that_disagree_on_the_starts_the_serial_run_would_run_are_not_run(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["expected_starts"] = STARTS[:-1]
    res = _merged_with(tmp_path, a, b)
    assert res.code == 2 and "list of starts" in _last(res.text)


def test_the_starts_the_caller_planned_must_be_the_starts_the_parts_name(tmp_path: Path) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b, expect_starts=STARTS)
    assert res.code == 0, res.text
    short = [s for s in STARTS if s != "8.2.0"]
    for part in (a, b):
        part["part"]["expected_starts"] = short
    b["runs"] = [r for r in b["runs"] if r["from_version"] != "8.2.0"]
    res = _merged_with(tmp_path, a, b, expect_starts=STARTS)
    last = _last(res.text)
    assert res.code == 2 and "planned" in last and "8.2.0" in last


def test_a_built_wheel_with_no_engine_pin_is_not_run_but_a_published_release_may_have_none(tmp_path: Path) -> None:
    a, b = _split()
    a["part"]["engine_pin"] = b["part"]["engine_pin"] = None
    res = _merged_with(tmp_path, a, b)
    assert res.code == 2 and "no engine pin recorded" in _last(res.text)
    a, b = _split()
    for part in (a, b):
        part["part"].update(engine_pin=None, wheel_content_sha256=None, target_kind="release")
    assert _merged_with(tmp_path, a, b).code == 0


def test_parts_built_from_different_wheels_are_not_run(tmp_path: Path) -> None:
    a, b = _split()
    b["part"]["wheel_content_sha256"] = "x" * 64
    res = _merged_with(tmp_path, a, b)
    assert res.code == 2 and "wheel contents" in _last(res.text)


def test_a_built_wheel_with_no_digest_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    a["part"]["wheel_content_sha256"] = b["part"]["wheel_content_sha256"] = None
    res = _merged_with(tmp_path, a, b)
    assert res.code == 2 and "no wheel contents" in _last(res.text)


def test_the_merged_json_records_host_starts_exit_and_wheel_per_part(tmp_path: Path) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b)
    rows = res.combined["parallel"]["parts"]
    assert [r["part"] for r in rows] == ["part-1.json", "part-2.json"]
    assert [r["host"] for r in rows] == ["chas", "qwent"]
    assert [r["starts"] for r in rows] == [["7.76.0", "8.7.1"], ["7.99.0", "8.2.0", "8.2.0+engine-first"]]
    assert [r["rc"] for r in rows] == [2, 2] and all(r["outcome"] == "clean" for r in rows)
    assert all(r["wheel_content_sha256"] == "w" * 64 for r in rows)
    assert res.combined["parallel"]["run_id"] == "RUN1"
    assert f"part part-1.json: host chas, tree {SHA[:12]}, lab-remote exit 2 (clean)" in res.text


def test_the_wheel_digest_ignores_zip_timestamps_and_compression_but_not_contents(tmp_path: Path) -> None:
    def build(path: Path, body: bytes, compression: int, stamp: tuple) -> Path:
        with zipfile.ZipFile(path, "w", compression) as z:
            for name, data in (("nexus/a.py", body), ("conexus-8.8.0.dist-info/METADATA", b"Name: conexus\n")):
                z.writestr(zipfile.ZipInfo(name, stamp), data)
        return path

    one = build(tmp_path / "one.whl", b"print(1)\n", zipfile.ZIP_STORED, (2020, 2, 2, 0, 0, 0))
    two = build(tmp_path / "two.whl", b"print(1)\n", zipfile.ZIP_DEFLATED, (2026, 12, 14, 9, 8, 6))
    three = build(tmp_path / "three.whl", b"print(2)\n", zipfile.ZIP_DEFLATED, (2020, 2, 2, 0, 0, 0))
    assert one.read_bytes() != two.read_bytes()
    assert mg.wheel_content_sha256(one) == mg.wheel_content_sha256(two)
    assert mg.wheel_content_sha256(one) != mg.wheel_content_sha256(three)
    assert mg.wheel_content_sha256(tmp_path / "missing.whl") is None

    def named(path: Path, name: str, mode: int = 0o644) -> Path:
        info = zipfile.ZipInfo(name, (2020, 2, 2, 0, 0, 0))
        info.external_attr = mode << 16
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(info, b"print(1)\n")
        return path

    base = mg.wheel_content_sha256(named(tmp_path / "n1.whl", "nexus/a.py"))
    assert base == mg.wheel_content_sha256(named(tmp_path / "n2.whl", "nexus/a.py"))
    assert base != mg.wheel_content_sha256(named(tmp_path / "n3.whl", "nexus/b.py")), "the same content under another name"
    assert base != mg.wheel_content_sha256(named(tmp_path / "n4.whl", "nexus/a.py", 0o755)), "the same file with another mode"


def test_a_driver_run_on_a_wheel_records_the_wheel_digest_and_the_engine_pin(driver, tmp_path: Path) -> None:
    wheel = tmp_path / "conexus-9.9.9-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("nexus/engine_version.py", "REQUIRED_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 211)\n")
    out = tmp_path / "p.json"
    rc = driver.main(
        ["--work", str(tmp_path / "w"), "--target-wheel", str(wheel), "--from-version", "7.99.0",
         "--json-out", str(out), "--run-id", "RUN7"]
    )
    part = json.loads(out.read_text())["part"]
    assert rc == 2 and part["target_kind"] == "wheel" and part["engine_pin"] == "0.1.211"
    assert part["wheel_content_sha256"] == mg.wheel_content_sha256(wheel) and part["run_id"] == "RUN7"


# --- the tree the parts ran must still be the worktree's (the void rule, checkable) -----------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True,
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    repo = tmp_path / "wt"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("one\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "one")
    return repo


def _ran(repo: Path) -> tuple[dict, dict]:
    sha, diff = mg.git_identity(repo)
    a, b = _split()
    for part in (a, b):
        part["part"].update(tree_sha=sha, tree_diff=diff)
    return a, b


def test_the_worktree_the_parts_ran_is_accepted_and_the_tree_is_printed(tmp_path: Path, tree: Path) -> None:
    a, b = _ran(tree)
    res = _merged_with(tmp_path, a, b, worktree=tree)
    sha, _ = mg.git_identity(tree)
    assert res.code == 0, res.text
    assert f"tree {sha[:12]}" in res.text and "no uncommitted changes" in res.text
    assert all(f"tree {sha[:12]}" in ln for ln in res.text.splitlines() if ln.startswith("part part-"))


def test_a_commit_after_the_run_voids_it(tmp_path: Path, tree: Path) -> None:
    a, b = _ran(tree)
    (tree / "a.txt").write_text("two\n")
    _git(tree, "commit", "-q", "-am", "two")
    res = _merged_with(tmp_path, a, b, worktree=tree)
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN") and "voids it" in last


def test_an_edit_after_the_run_voids_it_even_when_never_committed(tmp_path: Path, tree: Path) -> None:
    a, b = _ran(tree)
    (tree / "a.txt").write_text("edited\n")
    res = _merged_with(tmp_path, a, b, worktree=tree)
    last = _last(res.text)
    assert res.code == 2 and "voids it" in last and "uncommitted changes" in last


def test_an_uncommitted_bump_that_has_not_moved_since_the_run_is_the_same_tree(tmp_path: Path, tree: Path) -> None:
    (tree / "a.txt").write_text("bumped\n")  # Step 3's version bump is uncommitted when 6e runs
    a, b = _ran(tree)
    assert a["part"]["tree_diff"] != ""
    assert _merged_with(tmp_path, a, b, worktree=tree).code == 0
    (tree / "a.txt").write_text("bumped again\n")
    assert _merged_with(tmp_path, a, b, worktree=tree).code == 2


def test_a_worktree_git_cannot_read_is_not_run(tmp_path: Path) -> None:
    a, b = _split()
    res = _merged_with(tmp_path, a, b, worktree=tmp_path / "no-such-worktree")
    assert res.code == 2 and "cannot read the tree" in _last(res.text)


# --- a verdict the merge cannot read, a part that is not a part, and the combined file (round 4) ------------


def _cli(tmp_path: Path, a: dict, b: dict, *extra: str) -> subprocess.CompletedProcess[str]:
    files = [str(p) for p in _two(tmp_path, a, b)]
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "upgrade_rehearsal_merge.py"), "merge", *extra, *files],
        capture_output=True, text=True, check=False,
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda a: a["runs"].append("not a dict"),
        lambda a: a["runs"][0].pop("from_version"),
        lambda a: a["runs"][0].update(from_version=7),
        lambda a: a["runs"][0].pop("state"),
        lambda a: a["runs"][0].pop("steps"),
        lambda a: a["part"].update(expected_starts=["8.7.1", 7, None]),
        lambda a: a["part"].update(starts="7.76.0"),
        lambda a: a.update(non_default_flags="--from-version"),
        lambda a: a.update(non_default_flags=["--from-version", 3]),
    ],
)
def test_a_malformed_verdict_is_a_not_run_line_never_a_traceback(tmp_path: Path, mutate) -> None:
    a, b = _split()
    mutate(a)
    cp = _cli(tmp_path, a, b)
    assert cp.returncode == 2 and "Traceback" not in cp.stdout + cp.stderr, cp.stdout + cp.stderr
    assert _last(cp.stdout).startswith(f"{GATE} NOT RUN: malformed part part-1.json: ")


def test_an_error_the_merge_did_not_foresee_is_still_a_not_run_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*args, **kwargs):
        raise KeyError("surprise")

    monkeypatch.setattr(mg, "merge", boom)
    a, b = _split()
    rc = mg.main(["merge", *[str(p) for p in _two(tmp_path, a, b)]])
    out = capsys.readouterr().out
    assert rc == 2 and _last(out).startswith(f"{GATE} NOT RUN: malformed part: KeyError")


@pytest.mark.parametrize("flags", [None, [], ["--standin"]])
def test_a_part_whose_flags_lack_from_version_is_not_a_part(tmp_path: Path, flags) -> None:
    a, b = _split()
    a["non_default_flags"] = flags
    res = _merged_with(tmp_path, a, b)
    last = _last(res.text)
    assert res.code == 2 and last.startswith(f"{GATE} NOT RUN") and "lack --from-version" in last
    assert "part-1.json" in last


def test_the_combined_verdict_is_written_before_the_gate_line_is_printed(tmp_path: Path) -> None:
    a, b = _split()
    out = tmp_path / "sub" / "merged.json"
    cp = _cli(tmp_path, a, b, "--json-out", str(out))
    assert cp.returncode == 0 and _last(cp.stdout).startswith(f"{GATE} PASSED")
    assert json.loads(out.read_text())["result"] == "PASSED"


def test_a_combined_verdict_that_cannot_be_written_is_not_a_pass(tmp_path: Path) -> None:
    a, b = _split()
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be")
    cp = _cli(tmp_path, a, b, "--json-out", str(blocker / "merged.json"))
    last = _last(cp.stdout)
    assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN") and "could not write" in last
    assert "PASSED" not in last


def test_a_failure_stays_failed_when_the_combined_verdict_cannot_be_written(tmp_path: Path) -> None:
    a, b = _split()
    a["runs"][0] = _run("7.76.0", "FAILED")
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    cp = _cli(tmp_path, a, b, "--json-out", str(blocker / "merged.json"))
    last = _last(cp.stdout)
    assert cp.returncode == 1 and last.startswith(f"{GATE} FAILED") and "could not write" in last
