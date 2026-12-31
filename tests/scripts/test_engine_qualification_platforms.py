# SPDX-License-Identifier: AGPL-3.0-or-later
"""HNSW matrix cells for a record of more than one platform (RDR-272, nexus-qouqu.1.21).

``cell.json`` names one platform's engine bytes, so two platforms cannot share a cell path. A record of
several platforms keeps them under ``hnsw-matrix/results/<arch>/``; a record of one keeps the flat path the
v1.0.4 record used.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import engine_qualification_evidence as contents
from tests.scripts._q4_tree import ARCH, OTHER_ARCH, Tree

BOTH = (ARCH, OTHER_ARCH)
ARCHES = pytest.mark.parametrize("arch", BOTH)
FLAT = "hnsw-matrix/results"
CELL = "cell-17.12-0.8.7"
EXTRA = "cell-1024-17.12-0.8.7"


def _extra_name(arch: str) -> str:
    return "cell_1024_17.12-0.8.7" + ("" if arch == ARCH else f"@{arch}")


def _other(arch: str) -> str:
    return next(a for a in BOTH if a != arch)


def _refused(tree: Tree, message: str) -> None:
    with pytest.raises(SystemExit, match=message):
        contents.verify(tree.manifest, tree.root)


@pytest.fixture
def two(tmp_path: Path) -> Tree:
    return Tree(tmp_path / "evidence", platforms=BOTH)


def _move_row_cell(tree: Tree, arch: str, target: str) -> None:
    """Point a row's search references at its cell, moved to ``target``."""
    source = f"{FLAT}/{arch}/{CELL}"
    shutil.move(tree.root / source, tree.root / target)
    row = tree.doc[arch]["17/0.8.7"]["evidence"]
    assert source + "/cell.json" in row["search"]
    row["search"] = row["search"].replace(source + "/", target + "/")
    tree.pin(refs=False)


def _move_extra(tree: Tree, arch: str, target: str) -> None:
    """Copy a ``matrix_extra`` cell to ``target`` and point the entry at the copy."""
    shutil.copytree(tree.root / f"{FLAT}/{arch}/{EXTRA}", tree.root / target)
    refs = tree.doc["matrix_extra"][_extra_name(arch)]["refs"]
    for ref in refs:
        ref["path"] = f"{target}/{Path(ref['path']).name}"
    tree.pin()


def test_each_platforms_cells_are_read_from_its_own_path(two: Tree) -> None:
    summary = contents.verify(two.manifest, two.root)
    assert summary["platforms"] == [OTHER_ARCH, ARCH]
    assert summary["pairs"] == 6 and summary["cells"] == 10
    for arch in BOTH:
        assert f"{FLAT}/{arch}/{CELL}/cell.json" in two.doc[arch]["17/0.8.7"]["evidence"]["search"]
    assert not (two.root / FLAT / CELL).exists()


@ARCHES
def test_a_row_referencing_the_other_platforms_cell_is_refused(two: Tree, arch: str) -> None:
    row = two.doc[arch]["17/0.8.7"]["evidence"]
    row["search"] = row["search"].replace(f"{FLAT}/{arch}/", f"{FLAT}/{_other(arch)}/")
    two.save()
    _refused(two, "is not search evidence for this pair")


@ARCHES
def test_the_other_platforms_cell_at_this_platforms_path_is_refused(two: Tree, arch: str) -> None:
    shutil.copyfile(two.root / f"{FLAT}/{_other(arch)}/{CELL}/cell.json", two.root / f"{FLAT}/{arch}/{CELL}/cell.json")
    two.pin()
    _refused(two, "ran a different engine")


@ARCHES
def test_a_row_cell_at_the_flat_path_of_a_two_platform_record_is_refused(two: Tree, arch: str) -> None:
    _move_row_cell(two, arch, f"{FLAT}/{CELL}")
    _refused(two, "is not search evidence for this pair")


@ARCHES
@pytest.mark.parametrize("target", [f"{FLAT}/cell-misfiled", f"{FLAT}/{{other}}/cell-misfiled"],
                         ids=["flat", "other-platform"])
def test_an_extra_cell_outside_its_platforms_path_is_refused(two: Tree, arch: str, target: str) -> None:
    _move_extra(two, arch, target.format(other=_other(arch)))
    _refused(two, f"is not under {FLAT}/{arch}/")


def test_an_extra_cell_on_the_other_platforms_engine_is_refused(two: Tree) -> None:
    path = f"{FLAT}/{ARCH}/{EXTRA}/cell.json"
    two.edit(path, '"live_sha256": "sha256:6', '"live_sha256": "sha256:a')
    _refused(two, "different engine")


def test_a_one_platform_record_keeps_the_flat_path(tmp_path: Path) -> None:
    one = Tree(tmp_path / "evidence")
    assert f"file {FLAT}/{CELL}/cell.json " in one.doc[ARCH]["17/0.8.7"]["evidence"]["search"]
    summary = contents.verify(one.manifest, one.root)
    assert summary["platforms"] == [ARCH]
    assert summary["pairs"] == 3 and summary["cells"] == 5
