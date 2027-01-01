# SPDX-License-Identifier: AGPL-3.0-or-later
"""The linux reader's own calls into the shared claims, and what the checker reads once (nexus-qouqu.1.24).

A predicate can be pinned while the call to it is not: the code review of 2cc1df90b7 removed five linux calls
with every test green. Each case here edits a linux record so that only one call refuses it.
"""
from __future__ import annotations

import json
import re
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest

import engine_qualification_claims as claims
import engine_qualification_evidence as contents
import engine_qualification_windows as windows
from tests._module_seam import setattr_in
from tests.scripts._q4_native_tree import WINDOWS, NativeTree
from tests.scripts._q4_tree import Tree


def refused(tree: Tree, message: str) -> None:
    with pytest.raises(SystemExit, match=re.escape(message)):
        contents.verify(tree.manifest, tree.root)


def rewrite(tree: Tree, relative: str, change: Callable[[str], str]) -> None:
    path = tree.root / relative
    before = path.read_text()
    after = change(before)
    assert after != before, relative
    path.write_text(after)
    tree.pin()


def case_line(field: int, value: str) -> Callable[[str], str]:
    """Replace one field of the first ``initial`` case of ``cases.log``."""
    def change(text: str) -> str:
        line = re.search(r"^initial -1 12 \[[^]]*\] 1\.0 \d+$", text, re.M)[0]
        head, times, tail = re.fullmatch(r"(initial -1 12) (\[[^]]*\]) (.*)", line).groups()
        fields = [*head.split(), times, *tail.split()]
        fields[field] = value
        return text.replace(line, " ".join(fields), 1)
    return change


def slow_cohort(text: str) -> str:
    return "".join(" ".join([*parts[:2], "60000.0", *parts[3:]]) + "\n" if parts[1] == "-1" else " ".join(parts) + "\n"
                   for parts in (line.split(" ", 5) for line in text.splitlines()))


LINUX_CALLS = [
    ("inventory", "align.log", lambda text: text.replace("8485|signed_audit_check2", "8478|signed_audit_check2"),
     "lacks the two trials of the worker"),
    ("main", "cases.log", case_line(2, "11"), "ran 11 queries, not 12"),
    ("main", "cases.log", case_line(3, "[1.0, 1.0, 60000.0]"), "is over the latency budget"),
    ("main", "cases.log", case_line(5, "700000"), "over the memory budget"),
    ("main", "initial.timings", slow_cohort, "is over the latency budget"),
    ("baseline", "database.log", lambda text: text + "off\n", "reports a setting off"),
    ("baseline", "database.log", lambda text: text.replace("nexus|C|C|UTF8|c|", "nexus|C|C|SQL_ASCII|c|", 1),
     "SQL_ASCII"),
]


@pytest.mark.parametrize(("stage", "name", "change", "said"), LINUX_CALLS,
                         ids=["two-backends", "case-queries", "case-latency", "case-peak", "timing-latency",
                              "database-off", "database-row"])
def test_the_linux_reader_calls_the_shared_claim(tmp_path: Path, stage: str, name: str,
                                                 change: Callable[[str], str], said: str) -> None:
    tree = Tree(tmp_path)
    rewrite(tree, tree.rel("17/0.8.7", stage, name), change)

    refused(tree, said)


def name_engine_peaks(tree: Tree) -> None:
    """The 1.0.4 excerpts name no source for the engine's peak; a later release's serving run does."""
    for pair in tree.doc["linux-arm64"]:
        path = tree.root / tree.rel(pair, "main", "http.log")
        path.write_text(json.dumps({**json.loads(path.read_text()), "engine_rss_source": "VmHWM"}) + "\n")
    tree.pin()


# -- the matrix cells a release carries --------------------------------------------------------------------
@pytest.fixture
def from_this_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the linux 1.0.4 excerpts to the full set, as a record from 1.0.5 on is."""
    monkeypatch.setattr(claims, "FULL_SET_FROM", (1, 0, 4), raising=False)


@pytest.mark.usefixtures("from_this_release")
def test_a_later_linux_release_names_the_engine_peak_source(tmp_path: Path) -> None:
    refused(Tree(tmp_path), "the engine memory is None, not the peak VmHWM")


@pytest.mark.usefixtures("from_this_release")
def test_a_later_release_declares_linux_scopes_in_every_arm(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    name_engine_peaks(tree)

    refused(tree, "not linux's scopes")


@pytest.mark.usefixtures("from_this_release")
def test_a_later_release_carries_the_extra_cells(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claims, "SCOPES", frozenset({"u_L1", "f1_L1"}), raising=False)  # the excerpt cell's two

    tree = Tree(tmp_path)
    name_engine_peaks(tree)

    refused(tree, "linux-arm64 lacks the matrix_extra cells: 1024-d, 1024-d activation")


def test_the_release_before_the_full_set_is_not_held_to_it(tmp_path: Path) -> None:
    summary = contents.verify(Tree(tmp_path).manifest, tmp_path)

    assert contents.EXTRA_NOT_CHECKED in summary["not_checked"]


@pytest.mark.parametrize("entry", ["cell_1024_17.12-0.8.7@windows-x64",
                                   "activation_1024_17.12-0.8.7-to-1.0.0@windows-x64",
                                   "activation_768_17.12-0.8.7-to-1.0.0@windows-x64"])
def test_a_native_platform_without_one_of_the_extra_cells_is_refused(tmp_path: Path, entry: str) -> None:
    tree = NativeTree(tmp_path, WINDOWS)
    name = entry.removesuffix(f"@{WINDOWS}")
    del tree.doc["matrix_extra"][name]
    tree.save()
    kind = {"cell_1024": "1024-d", "activation_1024": "1024-d activation",
            "activation_768": "768-d activation"}[name.rsplit("_", 1)[0]]

    refused(tree, f"{WINDOWS} lacks the matrix_extra cells: {kind}")


def test_a_superseding_entry_has_to_be_a_judged_one(tmp_path: Path) -> None:
    tree = NativeTree(tmp_path, WINDOWS)
    tree.doc["matrix_extra"]["cell_1024_17.12-0.8.7"]["superseded_by"] = "no_such_run"
    tree.save()

    refused(tree, "is superseded by 'no_such_run', which names no judged matrix_extra entry")


def test_the_record_names_what_is_still_not_checked(tmp_path: Path) -> None:
    tree = NativeTree(tmp_path, WINDOWS)
    said = "\n".join(contents.verify(tree.manifest, tree.root)["not_checked"])

    for gap in ("forced startup races", "generated schema", "requalification assertion cells", "cohort runs",
                "matrix_extra entries beyond the required cells"):
        assert gap in said


def test_the_forced_arm_of_a_native_extra_cell_declares_linux_scopes_too(tmp_path: Path) -> None:
    tree = NativeTree(tmp_path, WINDOWS)
    path = tree.root / "hnsw-matrix/results/cell-1024-17.12-0.8.7/cell.json"
    cell = json.loads(path.read_text())
    del cell["forced"]["scopes"]["u_L2"]
    path.write_text(json.dumps(cell))
    tree.pin()

    refused(tree, "forced: not linux's scopes")


@pytest.mark.parametrize("how", ["altered", "absent"])
def test_a_shipped_library_is_checked_against_the_released_archive_only(tmp_path: Path, how: str) -> None:
    """A library outside lib/postgresql is looked up in an archive, which has to be the release's own."""
    tree = NativeTree(tmp_path, WINDOWS)
    name = f"nexus-pg-{WINDOWS}-pg19.0-vector1.0.0-pgbg2.0.5.txz"
    archive = tree.root / WINDOWS / "assets" / name
    if how == "altered":
        archive.write_bytes(archive.read_bytes() + b"x")
    else:
        archive.unlink()
        del tree.doc["assets"][name]
        release = next(tree.root.glob("release-*.json"))
        record = json.loads(release.read_text())
        del record["assets"][name]
        release.write_text(json.dumps(record))
        tree.pin()

    refused(tree, f"the PostgreSQL archive {name} is missing or not the release's")


# -- the engine asset is decompressed once -----------------------------------------------------------------
def test_the_windows_engine_is_read_from_its_archive_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = NativeTree(tmp_path, WINDOWS)
    opened: list[str] = []
    real = tarfile.open

    def counting(name=None, *args, **kwargs):
        if str(name).endswith(f"nexus-service-{WINDOWS}.txz"):
            opened.append(str(name))
        return real(name, *args, **kwargs)

    setattr_in(monkeypatch, windows, "tarfile.open", counting)  # the reader's tarfile, not the process's

    contents.verify(tree.manifest, tree.root)

    assert len(opened) == 1, f"{len(opened)} reads of the engine archive"
