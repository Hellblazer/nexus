# SPDX-License-Identifier: AGPL-3.0-or-later
"""The linux reader's own calls into the shared claims, and what the checker reads once (nexus-qouqu.1.24).

A predicate can be pinned while the call to it is not: the code review of 2cc1df90b7 removed five linux calls
with every test green. Each case here edits a linux record so that only one call refuses it.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pg_candidate_manifest as pg
import pytest

import engine_qualification_claims as claims
import engine_qualification_evidence as contents
import engine_qualification_files as files
import engine_qualification_mac as mac
import engine_qualification_native as native
import engine_qualification_windows as windows
from tests._module_seam import setattr_in
from tests.scripts._q4_native_tree import MAC, WINDOWS, NativeTree, mixed_record
from tests.scripts._q4_tree import COMMIT, Tree
from tests.scripts.test_engine_qualification_ci_gate import _run as held_run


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
                "matrix_extra entries beyond the required cells", "no linux platform to compare"):
        assert gap in said
    assert "sampled" not in said  # windows keeps a peak


@pytest.mark.parametrize(("release", "platform", "rdr", "sampled"), [
    ("1.0.4", "linux-arm64", False, False), ("1.0.5", "linux-arm64", True, False),
    ("1.0.6", "linux-amd64", True, False), ("1.0.4", "windows-x64", True, False),
    ("1.0.5", "mac-arm64", True, True),
])
def test_what_is_not_checked_goes_by_release_and_platform(release: str, platform: str, rdr: bool, sampled: bool):
    """The RDR-272 gaps are every full-set platform's; linux v1.0.4's output stays as it was."""
    extra = {"judged": {}, "old_run": {"superseded_by": "judged"}}
    said = "\n".join(contents.unchecked(release, [platform], extra))
    native_only = not platform.startswith("linux-")

    for gap in ("forced startup races", "generated schema", "requalification assertion cells"):
        assert (gap in said) is rdr
    assert ("mac-arm64 engine memory is the largest of the sampled resident sizes" in said) is sampled
    assert ("a backend the drill ended is judged by its reading at engine boot" in said) is (platform == "windows-x64")
    assert ("native layouts:" in said) is native_only and ("no linux platform to compare" in said) is native_only
    assert "matrix_extra old_run: superseded_by judged" in said and "matrix_extra judged:" not in said
    assert "no linux platform" not in "\n".join(contents.unchecked(release, ["linux-arm64", platform], {}))


@pytest.mark.parametrize(("cell_dir", "arm"), [
    ("cell-1024-17.12-0.8.7", "forced"), ("cell-activate1024-17.12-0.8.7", "upgraded_forced"),
    ("cell-activate1024-17.12-0.8.7", "written_forced"),
])
def test_a_1024_d_cell_without_a_forced_arm_is_refused(tmp_path: Path, cell_dir: str, arm: str) -> None:
    tree = NativeTree(tmp_path, WINDOWS)
    path = tree.root / f"hnsw-matrix/results/{cell_dir}/cell.json"
    cell = json.loads(path.read_text())
    del cell[arm]
    path.write_text(json.dumps(cell))
    entry = next(e for e in tree.doc["matrix_extra"].values() if any(cell_dir in r["path"] for r in e["refs"]))
    entry["summary"] = contents.files.matrix_summary(cell)
    tree.pin()

    refused(tree, f"ran no {arm} arm")


def test_the_archive_is_the_one_the_signed_inventory_names(tmp_path: Path) -> None:
    tree = NativeTree(tmp_path, WINDOWS)
    row = tree.doc[WINDOWS]["17/0.8.7"]
    row["inventory"]["digest"] = "sha256:" + "0" * 64
    tree.write(f"{WINDOWS}/assets/{row['inventory']['asset']}.manifest.json", json.dumps(row["inventory"]))
    tree.pin()

    refused(tree, "is not the one the signed inventory names")


def test_a_native_platforms_ordered_results_are_compared_with_linux(tmp_path: Path) -> None:
    tree = mixed_record(tmp_path / "root", tmp_path / "scratch")
    assert contents.verify(tree.manifest, tree.root)["pairs"] == 6
    for pair in tree.doc[MAC]:
        rewrite_native(tree, pair, '"ordered": "e2', '"ordered": "f2')

    refused(tree, "mac-arm64: the ordered results differ from linux-arm64's")


def rewrite_native(tree: Tree, pair: str, old: str, new: str) -> None:
    """Edit a native pair's serving result in a mixed record, whose references that tree cannot re-derive."""
    version = next(v for v in pg.PAIRS if f"{v.split('.')[0]}/{v.split('/')[1]}" == pair)
    relative = f"{MAC}/evidence/{version.replace('/', '-')}/http-search.log"
    path = tree.root / relative
    text = path.read_text()
    assert old in text
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text(text.replace(old, new))
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    listing = tree.root / "evidence.sha256"
    listing.write_text(listing.read_text().replace(before, after))
    tree.doc["evidence_sha256"]["sha256"] = "sha256:" + hashlib.sha256(listing.read_bytes()).hexdigest()
    for row in tree.doc[MAC].values():
        row["evidence"] = {area: ref.replace(before, after) for area, ref in row["evidence"].items()}
    tree.save()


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


def test_a_v1_0_6_record_is_held_and_read_like_a_v1_0_5_one(tmp_path: Path) -> None:
    """v1.0.6 is the engine fix Sam ruled for; its release run stops at the promote job like any held tag's."""
    tree = NativeTree(tmp_path, WINDOWS, release="1.0.6")
    assert set(tree.doc[WINDOWS]["17/0.8.7"]["loaded"]) >= {"plpgsql", "dict_snowball"}

    def record(**run: object) -> None:
        tree.write(f"{WINDOWS}/ci-checks.json",
                   json.dumps({"runs": [held_run(commit=COMMIT, branch=tree.tag, **run)]}))
        tree.pin()

    record()
    assert contents.verify(tree.manifest, tree.root)["pairs"] == 3
    record(promote="success")
    refused(tree, "release workflow")


def test_the_archives_files_carry_their_digests_links_included(tmp_path: Path) -> None:
    """The released bundles hold symbolic and hard links; a mapped link is the file it ends at."""
    path = tmp_path / "nexus-pg.txz"
    with tarfile.open(path, "w:xz") as archive:
        def add(name: str, kind: bytes = tarfile.REGTYPE, target: str = "", data: bytes = b"") -> None:
            member = tarfile.TarInfo(name)
            member.type, member.linkname, member.size = kind, target, len(data)
            archive.addfile(member, io.BytesIO(data) if data else None)

        add("./bundle/lib", tarfile.DIRTYPE)
        add("./bundle/lib/postgresql", tarfile.DIRTYPE)
        add("./bundle/lib/LibPQ.5.18.dylib", data=b"pq")
        add("./bundle/lib/libpq.5.dylib", tarfile.SYMTYPE, "LibPQ.5.18.dylib")
        add("./bundle/lib/libpq.dylib", tarfile.SYMTYPE, "libpq.5.dylib")
        add("./bundle/bin/pg_ctl", data=b"ctl")
        add("./bundle/bin/pg_ctl.same", tarfile.LNKTYPE, "./bundle/bin/pg_ctl")
        add("./bundle/lib/up", tarfile.SYMTYPE, "../bin/pg_ctl")
        add("./bundle/lib/loop", tarfile.SYMTYPE, "loop")
        add("./bundle/lib/gone", tarfile.SYMTYPE, "nothing")
        add("./bundle/share/timezone", data=b"tz")

    found = native._archive_files(path, "sha256:links")

    pq, ctl = "sha256:" + hashlib.sha256(b"pq").hexdigest(), "sha256:" + hashlib.sha256(b"ctl").hexdigest()
    assert found == {
        "bundle/lib": None, "bundle/lib/postgresql": None, "bundle/lib/libpq.5.18.dylib": pq, "bundle/lib/libpq.5.dylib": pq,
        "bundle/lib/libpq.dylib": pq, "bundle/bin/pg_ctl": ctl, "bundle/bin/pg_ctl.same": ctl,
        "bundle/lib/up": ctl, "bundle/lib/loop": None, "bundle/lib/gone": None, "bundle/share/timezone": None,
    }


def test_a_pair_without_a_signed_inventory_is_held_to_the_releases_archive(tmp_path: Path) -> None:
    """19/1.0.0 may be measured only: there is no inventory to name the archive, and the release record does."""
    name = f"nexus-pg-{MAC}-pg19.0-vector1.0.0-pgbg2.0.5.txz"
    path = tmp_path / MAC / "assets" / name
    path.parent.mkdir(parents=True)
    with tarfile.open(path, "w:xz"):
        pass
    row = files.Row("x", "19.0", "1.0.0", "sha256:e", "1.0.5", {}, frozenset(), MAC)
    pair = native.Pair(SimpleNamespace(root=tmp_path, listed={}), MAC, row, "", "", mac.LAYOUT,
                       assets={name: "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()})

    assert pair.signed is None and pair.archive() == {}


def test_a_pair_whose_serving_claim_failed_is_not_also_a_pair_that_ranked_differently(tmp_path: Path) -> None:
    tree = NativeTree(tmp_path, MAC)
    tree.edit(tree.pair_path("19/1.0.0", "http-search.log"), '"recall": 1.0', '"recall": 0.5')

    with pytest.raises(SystemExit) as caught:
        contents.verify(tree.manifest, tree.root)

    assert "lost recall" in str(caught.value) and "ordered results differ" not in str(caught.value)


def test_a_platform_none_of_whose_serving_claims_passed_has_no_ranking_to_compare(tmp_path: Path) -> None:
    tree = NativeTree(tmp_path, MAC)
    for version in ("17/0.8.7", "17/1.0.0", "19/1.0.0"):
        tree.edit(tree.pair_path(version, "http-search.log"), '"recall": 1.0', '"recall": 0.5')

    with pytest.raises(SystemExit) as caught:
        contents.verify(tree.manifest, tree.root)

    assert str(caught.value).count("lost recall") == 3 and "ordered results" not in str(caught.value)
