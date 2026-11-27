# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/check_headers.py: the reader of the owner, guards and class header of a check module (RDR-258 Phase 0 step 4).

The parser reports a missing or malformed header as a finding; nothing here (or anywhere) fails a build on one.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import check_headers as ch

_REPO = Path(__file__).resolve().parents[2]

_GOOD = """\
#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-abc12, RDR-258; scripts/foo.py, src/nexus/bar
# class: A
\"\"\"A check.\"\"\"
"""


def _fields(result: ch.HeaderResult) -> dict[str, str]:
    return {f.field: f.kind for f in result.findings}


def test_a_complete_header_parses():
    r = ch.parse_header("scripts/foo.py", _GOOD)
    assert r.ok
    assert r.header == ch.Header("ci", ("nexus-abc12", "RDR-258"), ("scripts/foo.py", "src/nexus/bar"), "A")


def test_class_u_and_a_shell_script_with_slash_comments():
    text = "#!/usr/bin/env bash\n# owner: release\n# guards: nexus-1; tests/e2e\n# class: U\nset -e\n"
    r = ch.parse_header("tests/e2e/x.sh", text)
    assert r.ok and r.header.klass == "U"
    js = ch.parse_header("x.java", "// owner: engine\n// guards: nexus-1; service/src\n// class: A\nclass X {}\n")
    assert js.ok


def test_a_module_with_no_header_has_three_missing_findings_naming_each_field():
    r = ch.parse_header("tests/test_x.py", '"""doc"""\nimport pytest\n')
    assert r.header is None and not r.ok
    assert _fields(r) == {"owner": "missing", "guards": "missing", "class": "missing"}
    assert all(f.path == "tests/test_x.py" for f in r.findings)


def test_one_missing_field_names_only_that_field():
    text = "# owner: client\n# class: U\n\"\"\"doc\"\"\"\n"
    assert _fields(ch.parse_header("p.py", text)) == {"guards": "missing"}


def test_malformed_class():
    text = _GOOD.replace("# class: A", "# class: X")
    r = ch.parse_header("p.py", text)
    assert _fields(r) == {"class": "malformed"}
    assert "'X'" in r.findings[0].detail
    assert _fields(ch.parse_header("p.py", _GOOD.replace("# class: A", "# class:"))) == {"class": "malformed"}
    assert _fields(ch.parse_header("p.py", _GOOD.replace("# class: A", "# class: u"))) == {"class": "malformed"}


def test_malformed_guards_each_shape():
    def guards(value: str) -> ch.HeaderResult:
        return ch.parse_header("p.py", _GOOD.replace("nexus-abc12, RDR-258; scripts/foo.py, src/nexus/bar", value))

    for bad in ("nexus-1", "nexus-1;", "; scripts/x", "nexus-1; a b", "two words; scripts/x", ""):
        assert _fields(guards(bad)) == {"guards": "malformed"}, bad
    assert guards("nexus-1; scripts/x").ok


def test_malformed_owner():
    for bad in ("", "two words"):
        r = ch.parse_header("p.py", _GOOD.replace("# owner: ci", f"# owner: {bad}"))
        assert _fields(r) == {"owner": "malformed"}, bad


def test_a_repeated_field_is_a_duplicate_finding_not_a_pick():
    text = _GOOD.replace("# class: A", "# class: A\n# class: U")
    r = ch.parse_header("p.py", text)
    assert _fields(r) == {"class": "duplicate"} and r.header is None


def test_header_lines_outside_the_leading_comment_block_do_not_count():
    in_docstring = '"""\n# owner: ci\n# guards: nexus-1; a\n# class: A\n"""\n'
    assert _fields(ch.parse_header("p.py", in_docstring)) == {"owner": "missing", "guards": "missing", "class": "missing"}
    after_code = "import os\n# owner: ci\n# guards: nexus-1; a\n# class: A\n"
    assert not ch.parse_header("p.py", after_code).ok


def test_historical_text_is_parsed_without_a_checkout(tmp_path: Path):
    """A report reads a past tree through ``git show <sha>:<path>``; the parser takes that text and touches no file."""
    repo = tmp_path / "r"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            check=True, capture_output=True, text=True,
        ).stdout

    git("init", "-q")
    (repo / "check.py").write_text('"""old, no header"""\n')
    git("add", "check.py")
    git("commit", "-q", "-m", "old")
    old = git("rev-parse", "HEAD").strip()
    (repo / "check.py").write_text(_GOOD)
    git("add", "check.py")
    git("commit", "-q", "-m", "new")
    new = git("rev-parse", "HEAD").strip()

    before, after = (ch.parse_header("check.py", git("show", f"{sha}:check.py")) for sha in (old, new))
    assert not before.ok and _fields(before) == {"owner": "missing", "guards": "missing", "class": "missing"}
    assert after.ok and after.header.owner == "ci"
    # the checked-out file is the new one, but the old text still reads as old
    assert (repo / "check.py").read_text() == _GOOD
    results = ch.read_header_texts({"b.py": _GOOD, "a.py": "x = 1\n"})
    assert [r.path for r in results] == ["a.py", "b.py"] and [r.ok for r in results] == [False, True]


def _make_tree(root: Path) -> None:
    def put(rel: str, text: str) -> None:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    put("tests/test_marked.py", "import pytest\npytestmark = pytest.mark.lint\n")
    put("tests/test_census.py", "import pytest\n\n@pytest.mark.census\ndef test_a():\n    pass\n")
    put("tests/test_plain.py", "def test_a():\n    pass\n")
    put("tests/test_string_only.py", 'X = "pytest.mark.lint"\n')
    put("tests/test_broken.py", "pytest.mark.lint(\n")
    put("tests/helper.py", "import pytest\npytestmark = pytest.mark.lint\n")
    put("scripts/gate.py", "print(1)\n")
    put("scripts/tool.py", "print(2)\n")
    put("scripts/headered.py", _GOOD)
    put("scripts/check-modules.txt", "# comment\nscripts/gate.py  # trailing\n\nscripts/missing.py\n")
    put("scripts/foo.py", "x = 1\n")  # the paths _GOOD guards, so scripts/headered.py reads clean
    put("src/nexus/bar/mod.py", "x = 1\n")


def test_check_modules_unions_the_marker_rule_the_list_and_existing_headers(tmp_path: Path):
    _make_tree(tmp_path)
    assert ch.check_modules(tmp_path) == [
        "scripts/gate.py",
        "scripts/headered.py",
        "tests/test_census.py",
        "tests/test_marked.py",
    ]


def test_read_headers_walks_a_root_and_lists_the_unheaded_as_findings(tmp_path: Path):
    _make_tree(tmp_path)
    by_path = {r.path: r for r in ch.read_headers(tmp_path)}
    assert by_path["scripts/headered.py"].ok
    assert not by_path["scripts/gate.py"].ok
    assert {f.field for f in by_path["tests/test_marked.py"].findings} == {"owner", "guards", "class"}
    only = ch.read_headers(tmp_path, ["scripts/gate.py", "scripts/does-not-exist.py"])
    assert [r.path for r in only] == ["scripts/gate.py", "scripts/does-not-exist.py"]
    assert "unreadable" in only[1].findings[0].detail


def test_listed_modules_strips_comments_and_blanks():
    assert ch.listed_modules("# a\nx.py # why\n\n  y.sh  \n") == ["x.py", "y.sh"]


def test_main_prints_findings_and_exits_zero(tmp_path: Path, capsys):
    _make_tree(tmp_path)
    assert ch.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "scripts/gate.py: owner missing" in out
    assert out.strip().endswith("4 check modules, 3 without a complete header, 0 with a finding")


def test_this_checkout_has_a_discoverable_inventory():
    """The rule finds the checks of the real tree (not a vacuous pass over an empty walk), and reading it never raises."""
    results = ch.read_headers(_REPO)
    assert len(results) > 200


def test_an_owner_outside_the_list_is_a_finding_that_keeps_the_header():
    r = ch.parse_header("p.py", _GOOD.replace("# owner: ci", "# owner: sam"))
    assert r.header is not None and r.header.owner == "sam" and not r.ok
    assert [(f.field, f.kind) for f in r.findings] == [("owner", "unknown_owner")]
    for owner in ch.OWNERS:
        assert ch.parse_header("p.py", _GOOD.replace("# owner: ci", f"# owner: {owner}")).ok


def test_a_guards_path_that_is_itself_a_ledger_file_is_a_finding_that_keeps_the_header():
    for bad in ("tests/ddl_ceiling.toml", "scripts/file-size-exceptions.txt", "docs/release-ledger.md", "x/scrub-allowlist.txt"):
        r = ch.parse_header("p.py", _GOOD.replace("scripts/foo.py", bad))
        assert r.header is not None, bad
        assert [(f.field, f.kind) for f in r.findings] == [("guards", "guard_path_names_ledger")], bad
    # code that happens to have ledger in its name is the guarded thing, not a ledger
    assert ch.parse_header("p.py", _GOOD.replace("scripts/foo.py", "scripts/plugin_ledger.py")).ok


def test_root_findings_flag_a_missing_guards_path_and_a_guards_directory_holding_the_modules_own_ledger(tmp_path: Path):
    def put(rel: str, text: str = "x\n") -> None:
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    put("src/code.py")
    put("src/own-ceiling.toml")
    put("src/other-checks-ceiling.toml")
    module = _GOOD.replace("nexus-abc12, RDR-258; scripts/foo.py, src/nexus/bar", "nexus-1; src,gone/dir") + "# reads own-ceiling.toml\n"
    put("scripts/check_x.py", module)
    by_kind = {f.kind: f for f in ch.read_headers(tmp_path, ["scripts/check_x.py"])[0].findings}
    assert set(by_kind) == {"guard_path_missing", "guard_path_contains_own_ledger"}
    assert "gone/dir" in by_kind["guard_path_missing"].detail
    assert "src/own-ceiling.toml" in by_kind["guard_path_contains_own_ledger"].detail  # another check's ceiling is not named, so not flagged
    # the module's own file is never its own ledger, and a clean directory is clean
    put("scripts/clean_ledger_reader.md")
    clean = _GOOD.replace("nexus-abc12, RDR-258; scripts/foo.py, src/nexus/bar", "nexus-1; scripts")
    put("scripts/check_y.py", clean + "# clean_ledger_reader.md\n")
    own = {f.kind for f in ch.read_headers(tmp_path, ["scripts/check_y.py"])[0].findings}
    assert own == {"guard_path_contains_own_ledger"}
    put("scripts/check_z.py", clean)
    assert ch.read_headers(tmp_path, ["scripts/check_z.py"])[0].ok


def test_root_findings_are_not_computed_for_text_parsed_without_a_root():
    """parse_header is pure: a path's existence is a question for read_headers, which has a checkout."""
    r = ch.parse_header("p.py", _GOOD.replace("scripts/foo.py", "no/such/path"))
    assert r.ok


def test_main_counts_a_non_structural_finding_as_a_finding_not_a_missing_header(tmp_path: Path, capsys):
    _make_tree(tmp_path)
    (tmp_path / "scripts" / "headered.py").write_text(_GOOD.replace("# owner: ci", "# owner: sam"))
    assert ch.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "scripts/headered.py: owner unknown_owner" in out
    assert out.strip().endswith("4 check modules, 3 without a complete header, 1 with a finding")
