# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""scripts/check_release_holds.py (nexus-3wh8d.28): an engine tag whose tree carries a held changeset is refused."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check_release_holds.py"

_spec = importlib.util.spec_from_file_location("check_release_holds", SCRIPT)
assert _spec and _spec.loader
crh = importlib.util.module_from_spec(_spec)
sys.modules["check_release_holds"] = crh
_spec.loader.exec_module(crh)


def _tree(tmp_path: Path, holds: str, changelogs: dict[str, str]) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "release-holds.txt").write_text(holds)
    d = tmp_path / "service" / "src" / "main" / "resources" / "db" / "changelog"
    d.mkdir(parents=True)
    for name, body in changelogs.items():
        (d / name).write_text(body)
    return tmp_path


_CL = '<databaseChangeLog>\n  <changeSet author="x" id="{id}">\n  </changeSet>\n</databaseChangeLog>\n'


def test_a_held_changeset_in_the_tree_is_reported(tmp_path: Path) -> None:
    root = _tree(tmp_path, "# comment\nvectors-030-1 nexus-3wh8d.28 one-way walk\n",
                 {"vectors-030.xml": _CL.format(id="vectors-030-1"), "a.xml": _CL.format(id="other-1")})
    held = crh.check(root)
    assert [(h.changeset, h.bead) for h in held] == [("vectors-030-1", "nexus-3wh8d.28")]
    assert held[0].reason == "one-way walk"
    assert held[0].file.endswith("vectors-030.xml")


def test_no_holds_or_an_empty_file_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, "# nothing held\n\n", {"a.xml": _CL.format(id="vectors-030-1")})
    assert crh.check(root) == []


def test_a_hold_naming_no_changeset_is_an_error_not_a_pass(tmp_path: Path) -> None:
    # A typo in the holds file must not silently release the changeset it meant to hold.
    root = _tree(tmp_path, "vectors-03O-1 nexus-3wh8d.28 typo\n", {"a.xml": _CL.format(id="vectors-030-1")})
    with pytest.raises(crh.HoldsError, match="vectors-03O-1"):
        crh.check(root)


def test_a_malformed_line_is_an_error(tmp_path: Path) -> None:
    root = _tree(tmp_path, "vectors-030-1\n", {"a.xml": _CL.format(id="vectors-030-1")})
    with pytest.raises(crh.HoldsError, match="line 1"):
        crh.check(root)


def test_a_missing_holds_file_is_an_error(tmp_path: Path) -> None:
    root = _tree(tmp_path, "", {})
    (root / "scripts" / "release-holds.txt").unlink()
    with pytest.raises(crh.HoldsError, match="release-holds.txt"):
        crh.check(root)


def test_the_id_is_matched_whatever_the_attribute_order(tmp_path: Path) -> None:
    root = _tree(tmp_path, "c-1 b-1 r\n", {"a.xml": '<changeSet id="c-1" author="a" runAlways="true">'})
    assert [h.changeset for h in crh.check(root)] == ["c-1"]


def test_cli_exits_1_naming_the_hold_and_0_when_clear(tmp_path: Path) -> None:
    (tmp_path / "h").mkdir()
    held = _tree(tmp_path / "h", "c-1 nexus-x.1 why\n", {"a.xml": _CL.format(id="c-1")})
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(held)], capture_output=True, text=True)
    assert r.returncode == 1
    assert "RELEASE_HOLD c-1" in r.stdout and "nexus-x.1" in r.stdout
    (tmp_path / "c").mkdir()
    clear = _tree(tmp_path / "c", "", {"a.xml": _CL.format(id="c-1")})
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(clear)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


_STEP4_TABLES = ("taxonomy_centroids", "document_aspects", "topics", "taxonomy_meta", "document_highlights", "canary_query_ring",
                 "aspect_extraction_queue", "catalog_documents", "chash_remap", "pdf_pipeline", "reembed_jobs")
_STEP4_IDS = tuple(f"rdr229-p41-step4-{t}" for t in _STEP4_TABLES)
_STEP4_FILE = "vectors-094-rdr229-p41-step4-continue.xml"
_STEP5_ID = "rdr229-p41-step5-catalog_collections"   # Phase F (nexus-p2m1x.35): the registry changeset, held with the step-4 ids
_STEP5_FILE = "vectors-095-rdr229-p41-step5-registry.xml"
_STEP5_FN_ID = "rdr229-p41-step5-name-lookup-functions"   # Phase F: the registry-by-label functions rewrite, held with step 5 (which requires it)
_STEP5_FN_FILE = "vectors-095-rdr229-p41-step5-name-lookup-functions.xml"


def test_this_repos_holds_file_parses_and_holds_only_what_it_names() -> None:
    # vectors-030-1 was released for the RDR-225 engine cut (nexus-3wh8d.20: .19 closed, PITR-fork rehearsal
    # recorded in T2 nexus_rdr/225-rehearsal-2026-10-07, Sam's go). A new hold adds its line and updates this list.
    # catalog-054-1 (RDR-229 P4.2, nexus-p2m1x.36) was released on Sam's ruling (T2 nexus [53832]) after the production
    # read showed every Phase 3 move complete on both tenants (T2 conexus [53828]).
    # vectors-093-1 (RDR-229 P4.1 arming table, nexus-p2m1x.35) was released for engine 0.1.208 as inert on Sam's ruling (T2 nexus
    # sam-ruling-p41-hold-093-for-0208-2026-12-06): with NamePathRetired.PRESENT false the drop never registers. Its line became a hold on that constant.
    # The eleven step-4 changesets (RDR-229 P4.1 Phase E, nexus-p2m1x.35) were released for engine 0.1.209 on Sam's ruling (T2 nexus
    # sam-ruling-p41-step4-holds-0209-2026-12-08, ask p41-step4-holds-0209, option 1): each waits on rdr229-p41-drop, which cannot
    # complete while PRESENT is false, and aspect_extraction_queue records as a no-op where the retired queue is absent.
    held = crh.check(REPO)
    assert sorted(h.changeset for h in held) == sorted((_STEP5_FN_ID, _STEP5_ID)), held
    assert {h.bead for h in held} == {"nexus-p2m1x.35"}
    assert {Path(h.file).name for h in held} == {_STEP5_FN_FILE, _STEP5_FILE}, held
    assert all(h.reason.strip() for h in held)
    assert {Path(h.file).name for h in held if h.changeset == _STEP5_ID} == {_STEP5_FILE}
    assert any(h[0] == f"const:{_PRESENT_FILE}:PRESENT=true" for h in crh._read_holds(REPO)), "the PRESENT hold line must stay until Sam lifts it"


@pytest.mark.parametrize("cid,file", [(_STEP5_FN_ID, _STEP5_FN_FILE), (_STEP5_ID, _STEP5_FILE)])
def test_a_tree_carrying_a_step5_changeset_is_refused_by_its_own_line(tmp_path: Path, cid: str, file: str) -> None:
    real = (REPO / "service" / "src" / "main" / "resources" / "db" / "changelog" / file).read_text()
    assert f'id="{cid}"' in real, f"{cid} is defined in {file}"
    line = next(ln for ln in (REPO / "scripts" / "release-holds.txt").read_text().splitlines() if ln.startswith(cid + " "))
    (tmp_path / "held").mkdir()
    held = _tree(tmp_path / "held", line + "\n", {file: real})
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(held)], capture_output=True, text=True)
    assert r.returncode == 1, r.stdout + r.stderr
    assert f"RELEASE_HOLD {cid} " in r.stdout and "nexus-p2m1x.35" in r.stdout
    (tmp_path / "clear").mkdir()
    clear = _tree(tmp_path / "clear", "# its line deleted\n", {file: real})
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(clear)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_step4_changesets_are_defined_and_no_longer_held() -> None:
    real = (REPO / "service" / "src" / "main" / "resources" / "db" / "changelog" / _STEP4_FILE).read_text()
    holds = (REPO / "scripts" / "release-holds.txt").read_text()
    for cid in _STEP4_IDS:
        assert f'id="{cid}"' in real, f"{cid} is defined in {_STEP4_FILE}"
        assert not any(ln.startswith(cid + " ") for ln in holds.splitlines()), f"{cid} was released (Sam 2026-12-08)"


def test_the_repo_itself_is_refused_naming_only_the_two_step5_changesets() -> None:
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(REPO)], capture_output=True, text=True)
    assert r.returncode == 1, r.stdout + r.stderr
    assert sorted(ln.split()[1] for ln in r.stdout.splitlines() if ln.startswith("RELEASE_HOLD ")) == sorted((_STEP5_FN_ID, _STEP5_ID))


def test_a_changeset_mentioned_only_in_an_xml_comment_is_not_defined(tmp_path: Path) -> None:
    # nexus-3wh8d.17 M6: the scan reads raw XML, so a header that quotes `<changeSet id="x">` must not count as a
    # definition. A hold on an id that exists only in a comment is the typo case, an error and not a pass.
    commented = '<databaseChangeLog>\n  <!-- was <changeSet author="x" id="vectors-030-1"> -->\n</databaseChangeLog>\n'
    root = _tree(tmp_path, "vectors-030-1 nexus-3wh8d.28 one-way walk\n", {"a.xml": commented})
    with pytest.raises(crh.HoldsError, match="vectors-030-1"):
        crh.check(root)


_ARMING = "vectors-093-1"


def test_deleting_the_arming_hold_line_releases_the_changeset(tmp_path: Path) -> None:
    # nexus-p2m1x.35 (fix round 1, item 1): the documented lift is "delete the line in a reviewed commit". A tree that defines the
    # arming changeset and carries no hold line for it is released: nothing held, exit 0. (A MUST_BE_HELD list made this exit 2 forever.)
    root = _tree(tmp_path, "# nothing held\n", {"a.xml": _CL.format(id="other-1"), "b.xml": _CL.format(id=_ARMING)})
    assert crh.check(root) == []
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RELEASE_HOLDS_CLEAR" in r.stdout


def test_the_arming_changeset_with_its_hold_line_is_held(tmp_path: Path) -> None:
    root = _tree(tmp_path, f"{_ARMING} nexus-p2m1x.35 lift when the deploy has the setting on\n", {"b.xml": _CL.format(id=_ARMING)})
    assert [h.changeset for h in crh.check(root)] == [_ARMING]


# ---- a hold on a constant (nexus-p2m1x.35, Sam's ruling sam-ruling-p41-hold-093-for-0208-2026-12-06) ----

_PRESENT_FILE = "service/src/main/java/dev/nexus/service/datamove/NamePathRetired.java"
_PRESENT_HOLD = f"const:{_PRESENT_FILE}:PRESENT=true nexus-p2m1x.35 lift when the cloud setting is on\n"


def _const_tree(tmp_path: Path, holds: str, java: str | None) -> Path:
    root = _tree(tmp_path, holds, {})
    if java is not None:
        f = root / _PRESENT_FILE
        f.parent.mkdir(parents=True)
        f.write_text(java)
    return root


def _java(decl: str) -> str:
    return f"public final class NamePathRetired {{\n    {decl}\n    public static final boolean B3_PRESENT = true;\n}}\n"


def test_a_constant_at_its_held_value_is_reported(tmp_path: Path) -> None:
    root = _const_tree(tmp_path, _PRESENT_HOLD, _java("public static final boolean PRESENT = true;"))
    held = crh.check(root)
    assert [(h.changeset, h.bead, h.file) for h in held] == [(f"const:{_PRESENT_FILE}:PRESENT=true", "nexus-p2m1x.35", _PRESENT_FILE)]


def test_a_constant_at_the_other_value_passes(tmp_path: Path) -> None:
    # B3_PRESENT is true in the tree and a different name: a hold on PRESENT must not read it
    root = _const_tree(tmp_path, _PRESENT_HOLD, _java("public static final boolean PRESENT = false;"))
    assert crh.check(root) == []


def test_a_missing_constant_file_or_declaration_is_an_error_not_a_pass(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    with pytest.raises(crh.HoldsError, match="does not exist"):
        crh.check(_const_tree(tmp_path / "a", _PRESENT_HOLD, None))
    (tmp_path / "b").mkdir()
    with pytest.raises(crh.HoldsError, match="0 declarations"):
        crh.check(_const_tree(tmp_path / "b", _PRESENT_HOLD, _java("")))
    (tmp_path / "c").mkdir()
    with pytest.raises(crh.HoldsError, match="2 declarations"):
        crh.check(_const_tree(tmp_path / "c", _PRESENT_HOLD, _java("public static final boolean PRESENT = false;\n    static final boolean PRESENT = true;")))


def test_a_declaration_that_is_not_a_literal_is_an_error(tmp_path: Path) -> None:
    root = _const_tree(tmp_path, _PRESENT_HOLD, _java("public static final boolean PRESENT = Boolean.parseBoolean(\"false\");"))
    with pytest.raises(crh.HoldsError, match="not a true or false literal"):
        crh.check(root)


def test_a_commented_declaration_is_not_a_declaration(tmp_path: Path) -> None:
    # a comment that quotes `PRESENT = true;` must neither trip the hold nor stand in for the real declaration
    java = _java("// static final boolean PRESENT = true;\n    /* static final boolean PRESENT = true; */\n    public static final boolean PRESENT = false;")
    assert crh.check(_const_tree(tmp_path, _PRESENT_HOLD, java)) == []
    (tmp_path / "x").mkdir()
    with pytest.raises(crh.HoldsError, match="0 declarations"):
        crh.check(_const_tree(tmp_path / "x", _PRESENT_HOLD, _java("// static final boolean PRESENT = true;")))


def test_a_malformed_or_escaping_constant_line_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(crh.HoldsError, match="not 'const:"):
        crh.check(_const_tree(tmp_path, "const:NamePathRetired.java:PRESENT nexus-x why\n", None))
    (tmp_path / "e").mkdir()
    with pytest.raises(crh.HoldsError, match="outside the tree"):
        crh.check(_const_tree(tmp_path / "e", "const:../elsewhere/X.java:PRESENT=true nexus-x why\n", None))


def test_cli_a_tripped_constant_exits_1_naming_the_line_and_a_missing_one_exits_2(tmp_path: Path) -> None:
    (tmp_path / "t").mkdir()
    tripped = _const_tree(tmp_path / "t", _PRESENT_HOLD, _java("public static final boolean PRESENT = true;"))
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tripped)], capture_output=True, text=True)
    assert r.returncode == 1
    assert f"RELEASE_HOLD const:{_PRESENT_FILE}:PRESENT=true ({_PRESENT_FILE}) held by nexus-p2m1x.35" in r.stdout
    (tmp_path / "m").mkdir()
    missing = _const_tree(tmp_path / "m", _PRESENT_HOLD, None)
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(missing)], capture_output=True, text=True)
    assert r.returncode == 2 and "RELEASE_HOLDS_INVALID" in r.stdout


def test_changeset_and_constant_holds_are_read_together(tmp_path: Path) -> None:
    root = _const_tree(tmp_path, "c-1 nexus-x.1 why\n" + _PRESENT_HOLD, _java("public static final boolean PRESENT = true;"))
    (root / "service" / "src" / "main" / "resources" / "db" / "changelog" / "a.xml").write_text(_CL.format(id="c-1"))
    assert [h.bead for h in crh.check(root)] == ["nexus-x.1", "nexus-p2m1x.35"]
