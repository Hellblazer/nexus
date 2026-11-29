# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-z7qvk: RDR files named ``RDR-017-x.md`` are read like ``rdr-017-x.md``.

A repository such as qwen-coprocessor-stack names its RDRs in uppercase; the file globs were lowercase-only, so
``nx memory gate-rollup`` and ``nx memory curate`` saw no RDR at all and refused a closed phase. These tests use
real files in a tmp repository.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from nexus import memory_curate as mc
from nexus.memory_curate import gate_rollup as gr
from nexus.memory_curate import gate_ttl as gt
from nexus.plans import loader
from nexus.plans.loader import ci_validate_plan_tree
from nexus.plans.seed_loader import SeedLoadResult
from nexus.util.rdr_files import rdr_files, rdr_number

CLOSED = "---\nid: RDR-017\nstatus: accepted\n---\n# x\n#### Phase 1 (CLOSED, 2026-11-29): the first phase\n"


def _repo(tmp_path: Path, name: str, body: str = CLOSED) -> Path:
    rdr = tmp_path / "docs" / "rdr"
    rdr.mkdir(parents=True)
    (rdr / name).write_text(body)
    return tmp_path


def _scope(phase: str = "1") -> gr.Scope:
    return gr.parse_scope(rdr=17, phase=phase, beads="b1", all_phases=False)


@pytest.mark.parametrize("name", ["RDR-017-x.md", "rdr-017-x.md", "Rdr-017-x.md"])
def test_the_closed_phase_is_seen_whatever_the_case_of_the_prefix(tmp_path: Path, name: str) -> None:
    root = _repo(tmp_path, name)
    assert mc.closed_phase_numbers(root) == {"17": {"1"}}
    assert gt.open_phase_reason(_scope("1"), root) is None


@pytest.mark.parametrize("name", ["RDR-017-x.md", "rdr-017-x.md"])
def test_a_closed_status_is_seen_whatever_the_case_of_the_prefix(tmp_path: Path, name: str) -> None:
    root = _repo(tmp_path, name, "---\nstatus: closed\n---\n# x\n")
    assert mc.closed_rdr_numbers(root) == {"17"}
    assert gt.open_phase_reason(gr.parse_scope(rdr=17, phase=None, beads=None, all_phases=True), root) is None


def test_an_open_phase_in_an_uppercase_file_still_refuses_and_names_the_marker(tmp_path: Path) -> None:
    root = _repo(tmp_path, "RDR-017-x.md")
    reason = gt.open_phase_reason(_scope("2"), root)
    assert reason is not None and "phase 2 carries no close marker" in reason
    assert "Phase N (CLOSED" in reason


def test_no_matching_file_says_so_and_names_the_directory_and_the_pattern(tmp_path: Path) -> None:
    root = _repo(tmp_path, "RDR-018-other.md")
    reason = gt.open_phase_reason(_scope("1"), root)
    assert reason is not None
    assert "no RDR file matched" in reason
    assert "rdr-*.md" in reason and str(root / "docs" / "rdr") in reason
    assert "carries no close marker" not in reason and "Phase N (CLOSED" not in reason


def test_a_missing_rdr_directory_says_so_too(tmp_path: Path) -> None:
    reason = gt.open_phase_reason(_scope("1"), tmp_path)
    assert reason is not None and "no RDR file matched" in reason and str(tmp_path / "docs" / "rdr") in reason


def test_rdr_files_lists_both_cases_and_nothing_else(tmp_path: Path) -> None:
    rdr = tmp_path / "docs" / "rdr"
    rdr.mkdir(parents=True)
    for n in ("RDR-001-a.md", "rdr-002-b.md", "README.md", "rdr-003-c.txt", "rdr-004"):
        (rdr / n).write_text("x")
    (rdr / "rdr-005-dir.md").mkdir()
    assert [p.name for p in rdr_files(rdr)] == ["RDR-001-a.md", "rdr-002-b.md"]
    assert rdr_number("RDR-017-x") == "17" and rdr_number("rdr-0017") == "17" and rdr_number("README") is None


def _plan() -> dict:
    return {
        "name": "default",
        "description": "t",
        "dimensions": {"verb": "research", "scope": "rdr-017-x", "strategy": "default"},
        "plan_json": {"steps": [{"tool": "search", "args": {"query": "x"}}]},
    }


@pytest.mark.parametrize("name", ["RDR-017-x", "rdr-017-x"])
def test_the_plan_loader_pairs_an_rdr_file_with_its_plans_directory_in_either_case(
    tmp_path: Path, name: str,
) -> None:
    plugin_root, repo_root = tmp_path / "plugin", tmp_path / "repo"
    (plugin_root / "plans" / "builtin").mkdir(parents=True)
    rdr = repo_root / "docs" / "rdr"
    (rdr / name).mkdir(parents=True)
    (rdr / f"{name}.md").write_text("---\nstatus: accepted\n---\n")
    bad = _plan()
    del bad["dimensions"]["verb"]  # the CI check fails only if the peer directory was walked
    (rdr / name / "plans.yml").write_text(yaml.safe_dump(bad))
    assert ci_validate_plan_tree(plugin_root=plugin_root, repo_root=repo_root) != 0


@pytest.mark.parametrize("name", ["RDR-017-x", "rdr-017-x"])
def test_load_all_tiers_loads_the_plans_directory_of_an_rdr_file_in_either_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """The directory handed to the tier loader is the RDR file's own stem; the engine-backed
    ``test_scoped_plan_loader.py`` cases cover the load itself."""
    plugin_root, repo_root = tmp_path / "plugin", tmp_path / "repo"
    rdr = repo_root / "docs" / "rdr"
    (rdr / name).mkdir(parents=True)
    (rdr / f"{name}.md").write_text("---\nstatus: closed\n---\n")
    seen: list[tuple[Path, str]] = []

    def record(*, directory: Path, scope: str, **_: object) -> SeedLoadResult:
        seen.append((directory, scope))
        return SeedLoadResult()

    monkeypatch.setattr(loader, "_load_tier", record)
    loader.load_all_tiers(plugin_root=plugin_root, repo_root=repo_root, library=None)  # type: ignore[arg-type]
    assert (rdr / name, "rdr-017-x") in seen


def test_only_the_prefix_is_case_insensitive_the_suffix_stays_md(tmp_path: Path) -> None:
    rdr = tmp_path / "docs" / "rdr"
    rdr.mkdir(parents=True)
    for n in ("RDR-017-x.MD", "RDR-018-y.Md", "RDR-019-z.md"):
        (rdr / n).write_text("x")
    assert [p.name for p in rdr_files(rdr)] == ["RDR-019-z.md"]


def test_rdr_files_is_empty_for_a_missing_directory_or_a_file(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "rdr").write_text("not a directory")
    assert rdr_files(tmp_path / "docs" / "rdr") == []
    assert rdr_files(tmp_path / "no-such-dir") == []
    # the readers above it degrade the same way, as they did with Path.glob
    assert mc.closed_rdr_numbers(tmp_path) == set() and mc.closed_phase_numbers(tmp_path) == {}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user")
def test_rdr_files_is_empty_for_an_unreadable_directory(tmp_path: Path) -> None:
    rdr = tmp_path / "docs" / "rdr"
    rdr.mkdir(parents=True)
    (rdr / "rdr-017-x.md").write_text("x")
    rdr.chmod(0)
    try:
        assert rdr_files(rdr) == []
    finally:
        rdr.chmod(0o700)


def test_any_file_carrying_the_number_counts_so_a_closed_duplicate_closes_a_draft(tmp_path: Path) -> None:
    """Pinned behaviour (a lowercase duplicate always did this): the number is the key, not the file."""
    rdr = tmp_path / "docs" / "rdr"
    rdr.mkdir(parents=True)
    (rdr / "RDR-017-x.md").write_text("---\nstatus: draft\n---\n#### Phase 2: open\n")
    (rdr / "rdr-017-y.md").write_text("---\nstatus: closed\n---\n#### Phase 1 (CLOSED, 2026-11-29)\n")
    assert mc.closed_rdr_numbers(tmp_path) == {"17"}
    assert mc.closed_phase_numbers(tmp_path) == {"17": {"1"}}
    assert gt.open_phase_reason(_scope("1"), tmp_path) is None
    assert gt.open_phase_reason(_scope("2"), tmp_path) is None  # RDR 17 reads as closed through the duplicate


def test_a_companion_file_never_closes_an_rdr(tmp_path: Path) -> None:
    rdr = tmp_path / "docs" / "rdr"
    rdr.mkdir(parents=True)
    (rdr / "rdr-017-x.md").write_text("---\nstatus: draft\n---\n#### Phase 2: open\n")
    (rdr / "RDR-017-handoff.md").write_text(
        "---\nid: companion-note\nkind: companion\nstatus: closed\n---\n#### Phase 1 (CLOSED, 2026-11-29)\n")
    assert mc.closed_rdr_numbers(tmp_path) == set()
    assert mc.closed_phase_numbers(tmp_path) == {}
    reason = gt.open_phase_reason(_scope("1"), tmp_path)
    assert reason is not None and "phase 1 carries no close marker" in reason
