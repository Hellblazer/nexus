# SPDX-License-Identifier: AGPL-3.0-or-later
"""Both PG bundle builders name a missing ``pg_upgrade``, ``vacuumdb`` or ``pg_controldata``
(nexus-3rc7t.6), in report mode: a warning, never a build failure.

The 17 -> 19 migration job runs all three out of the bundle, and neither builder's verify list
required them (design of record, section 1). The job itself refuses before its fence when the staged
tree lacks one, so report mode puts no user at risk. The owner (the nexus-3rc7t epic's assignee)
moves the three into the required lists at the next engine tag.

The shell check runs for real against a staged tree, as in ``tests/test_pg_bundle_contrib_set.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import build_pg_bundle_windows as bw
from tests.test_pg_bundle_contrib_set import _needs_bash, _stage, _verify
from tests.test_pg_bundle_windows import stage_bundle

#: Written out here, not read from the builder: a name dropped from either builder must go red.
UPGRADE_BINARIES = ("pg_upgrade", "vacuumdb", "pg_controldata")
MARKER = "pg-bundle-upgrade-binaries"


def _warnings(text: str) -> list[str]:
    return [line for line in text.splitlines() if MARKER in line]


@pytest.mark.parametrize("binary", UPGRADE_BINARIES)
def test_the_windows_builder_names_a_missing_binary_and_does_not_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], binary: str
) -> None:
    bundle = stage_bundle(tmp_path / "bundle")
    (bundle / "bin" / f"{binary}.exe").unlink()

    assert bw.main(["verify", "--prefix", str(bundle)], env={}) == 0

    [line] = _warnings(capsys.readouterr().err)
    assert line.startswith("::warning::"), line
    assert f"bin/{binary}.exe" in line and "report mode" in line, line


def test_the_windows_builder_still_packages_a_bundle_missing_all_three(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = stage_bundle(tmp_path / "bundle")
    for binary in UPGRADE_BINARIES:
        (bundle / "bin" / f"{binary}.exe").unlink()

    assert bw.package(bundle, tmp_path / "dist").is_file()

    lines = _warnings(capsys.readouterr().err)
    assert len(lines) == 3, lines
    for binary, line in zip(UPGRADE_BINARIES, lines, strict=True):
        assert f"bin/{binary}.exe" in line, lines


def test_the_windows_builder_says_nothing_about_a_complete_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = stage_bundle(tmp_path / "bundle")
    for binary in UPGRADE_BINARIES:
        assert (bundle / "bin" / f"{binary}.exe").is_file(), "non-vacuity: the complete tree holds it"

    assert bw.verify_layout(bundle) == []

    assert _warnings(capsys.readouterr().err) == []


@_needs_bash
@pytest.mark.parametrize("binary", UPGRADE_BINARIES)
def test_the_shell_builder_names_a_missing_binary_and_does_not_fail(tmp_path: Path, binary: str) -> None:
    root = _stage(tmp_path / "bundle")
    (root / "bin" / binary).unlink()

    proc = _verify(root)

    assert proc.returncode == 0, proc.stderr + proc.stdout
    [line] = _warnings(proc.stdout + proc.stderr)
    assert line.startswith("::warning::"), line
    assert f"{root}/bin/{binary} " in line and "report mode" in line, line


@_needs_bash
def test_the_shell_builder_says_nothing_about_a_complete_tree(tmp_path: Path) -> None:
    root = _stage(tmp_path / "bundle")
    for binary in UPGRADE_BINARIES:
        assert (root / "bin" / binary).is_file(), "non-vacuity: the complete tree holds it"

    proc = _verify(root)

    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert _warnings(proc.stdout + proc.stderr) == []
