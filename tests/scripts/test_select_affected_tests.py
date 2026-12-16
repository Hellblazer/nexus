# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-bocft; scripts/select_affected_tests.py
# class: A
"""RDR-258 test selection: ``scripts/select_affected_tests.py`` picks the test files a change can reach.

Each test builds a tiny repo tree, so the selection rules are pinned independent of today's corpus.
The last class runs the selector against this checkout, so the composition with
``scripts/meta_tests.py`` and ``scripts/select_docs_reader_tests.py`` is exercised once for real.
"""
from __future__ import annotations

import ast
import json
import pathlib
import subprocess
import sys

import pytest

import select_affected_tests as sat

#: Roots this file's subprocess reads, which scripts/meta_tests.py's trace cannot see.
META_SCANS = ("scripts/select_affected_tests.py", "scripts/meta_tests.py")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "select_affected_tests.py"


def _write(root: pathlib.Path, rel: str, text: str = "") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture()
def tree(tmp_path: pathlib.Path) -> pathlib.Path:
    """src: a -> b -> c (a chain), d standalone; tests reach them at different depths."""
    _write(tmp_path, "src/nexus/__init__.py")
    _write(tmp_path, "src/nexus/c.py", "C = 1\n")
    _write(tmp_path, "src/nexus/b.py", "from nexus import c\n")
    _write(tmp_path, "src/nexus/a.py", "from nexus.b import C\n")
    _write(tmp_path, "src/nexus/d.py", "D = 1\n")
    _write(tmp_path, "src/nexus/pkg/__init__.py", "from .inner import X\n")
    _write(tmp_path, "src/nexus/pkg/inner.py", "X = 1\n")
    _write(tmp_path, "src/nexus/pkg/sibling.py", "from . import inner\n")
    _write(tmp_path, "src/nexus/lazy.py", "def f():\n    import nexus.d\n")
    _write(tmp_path, "tests/__init__.py")
    _write(tmp_path, "tests/conftest.py", "pytest_plugins = ['tests._plug']\n")
    _write(tmp_path, "tests/_plug.py", "X = 1\n")
    _write(tmp_path, "tests/_helper.py", "H = 1\n")
    _write(tmp_path, "tests/test_direct.py", "import nexus.a\n")
    _write(tmp_path, "tests/test_deep.py", "from nexus import a\n")
    _write(tmp_path, "tests/test_none.py", "import json\n")
    _write(tmp_path, "tests/test_pkg.py", "from nexus.pkg.sibling import inner\n")
    _write(tmp_path, "tests/test_lazy.py", "from nexus.lazy import f\n")
    _write(tmp_path, "tests/test_patchstr.py", "def test_x(monkeypatch):\n    monkeypatch.setattr('nexus.d.D', 2)\n")
    _write(tmp_path, "tests/test_uses_helper.py", "from tests._helper import H\n")
    _write(tmp_path, "tests/sub/__init__.py")
    _write(tmp_path, "tests/sub/conftest.py", "import nexus.d\n")
    _write(tmp_path, "tests/sub/test_in_sub.py", "def test_x():\n    pass\n")
    _write(tmp_path, "tests/test_outside_sub.py", "def test_x():\n    pass\n")
    return tmp_path


def _sel(repo: pathlib.Path, changed: list[str], **kw: object) -> sat.Selection:
    return sat.select(repo, changed, base=None, use_meta=False, use_docs=False, **kw)


class TestImportGraph:
    def test_direct_import_selects_the_test(self, tree: pathlib.Path) -> None:
        assert "tests/test_direct.py" in _sel(tree, ["src/nexus/a.py"]).files

    def test_unrelated_module_selects_nothing_from_that_test(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["src/nexus/d.py"]).files
        assert "tests/test_direct.py" not in got
        assert "tests/test_none.py" not in got

    def test_relative_and_from_package_imports_resolve(self, tree: pathlib.Path) -> None:
        # test_pkg imports nexus.pkg.sibling, which does `from . import inner`
        assert "tests/test_pkg.py" in _sel(tree, ["src/nexus/pkg/inner.py"]).files

    def test_function_local_import_counts(self, tree: pathlib.Path) -> None:
        assert "tests/test_lazy.py" in _sel(tree, ["src/nexus/d.py"]).files

    def test_dotted_string_naming_a_module_counts(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["src/nexus/d.py"])
        assert "tests/test_patchstr.py" in got.files

    def test_parent_package_init_is_an_edge(self, tree: pathlib.Path) -> None:
        # importing nexus.pkg.sibling executes nexus/pkg/__init__.py
        assert "tests/test_pkg.py" in _sel(tree, ["src/nexus/pkg/__init__.py"]).files


class TestDynamicImportByLiteralName:
    """A test that loads a module through importlib or ``__import__`` with a name the source spells out is an importer."""

    @pytest.mark.parametrize(
        "body",
        [
            "import importlib\nm = importlib.import_module('nexus.d')\n",
            "from importlib import import_module\nm = import_module('nexus.d')\n",
            "m = __import__('nexus.d')\n",
            "import importlib\nm = importlib.import_module('nexus.' + 'd')\n",
            "import importlib\nm = importlib.import_module('ne' + 'xus.' + 'd')\n",
            "import importlib\nm = importlib.import_module(f'nexus.d')\n",
            "import importlib\nm = importlib.import_module(name='nexus.d')\n",
        ],
        ids=["literal", "from-import", "dunder", "concat", "concat3", "fstring", "keyword"],
    )
    def test_a_literal_name_is_an_import(self, tree: pathlib.Path, body: str) -> None:
        _write(tree, "tests/test_dyn.py", body)
        assert "nexus.d" in sat.extract_facts(body, "tests/test_dyn.py")["imports"]
        assert "tests/test_dyn.py" in _sel(tree, ["src/nexus/d.py"]).files

    def test_a_computed_name_adds_no_import_and_does_not_crash(self, tree: pathlib.Path) -> None:
        body = (
            "import importlib\n"
            "def f(name, n):\n"
            "    importlib.import_module(name)\n"
            "    importlib.import_module('nexus.' + name)\n"
            "    importlib.import_module(f'nexus.{n}')\n"
            "    importlib.import_module()\n"
            "    __import__(*n)\n"
        )
        _write(tree, "tests/test_dyn.py", body)
        assert not any(i.startswith("nexus") for i in sat.extract_facts(body, "tests/test_dyn.py")["imports"])
        assert "tests/test_dyn.py" not in _sel(tree, ["src/nexus/d.py"]).files

    def test_a_relative_name_is_left_alone(self, tree: pathlib.Path) -> None:
        plain = "import importlib\n"
        body = plain + "m = importlib.import_module('.d', package='nexus')\nn = importlib.import_module('..d')\n"
        want = sat.extract_facts(plain, "tests/test_dyn.py")["imports"]
        assert sat.extract_facts(body, "tests/test_dyn.py")["imports"] == want
        _write(tree, "tests/test_dyn.py", body)
        assert "tests/test_dyn.py" not in _sel(tree, ["src/nexus/d.py"]).files

    @pytest.mark.parametrize(
        "body",
        ["import importlib\nm = importlib.import_module('helper_mod')\n", "m = __import__('helper_mod')\n"],
        ids=["import_module", "dunder"],
    )
    def test_a_bare_one_segment_name_is_an_import(self, tree: pathlib.Path, body: str) -> None:
        _write(tree, "tests/e2e/helper_mod.py", "H = 1\n")
        _write(tree, "tests/test_dyn.py", body)
        assert "helper_mod" in sat.extract_facts(body, "tests/test_dyn.py")["imports"]
        assert "tests/test_dyn.py" in _sel(tree, ["tests/e2e/helper_mod.py"]).files

    @pytest.mark.parametrize(
        "call",
        ["__import__('nexus.d', fromlist=['x'])", "__import__('nexus.d', None, None, ('x',))", "__import__('nexus.d', fromlist=['x', 'y'])"],
        ids=["keyword-list", "positional-tuple", "two-names"],
    )
    def test_a_literal_fromlist_adds_the_submodules(self, tree: pathlib.Path, call: str) -> None:
        _write(tree, "src/nexus/d/__init__.py")
        _write(tree, "src/nexus/d/x.py", "X = 1\n")
        body = f"m = {call}\n"
        assert "nexus.d.x" in sat.extract_facts(body, "tests/test_dyn.py")["imports"]
        _write(tree, "tests/test_dyn.py", body)
        assert "tests/test_dyn.py" in _sel(tree, ["src/nexus/d/x.py"]).files

    def test_a_computed_fromlist_adds_nothing_and_does_not_crash(self) -> None:
        body = "def f(names):\n    __import__('nexus.d', fromlist=names)\n    __import__('nexus.d', fromlist=[names[0], 3])\n"
        got = sat.extract_facts(body, "tests/test_dyn.py")["imports"]
        assert got == ["nexus.d"]


class TestDynamicImportAgainstThisCheckout:
    def test_the_red_run_report_test_is_selected_by_the_scan_module_it_loads(self) -> None:
        # it loads the route scan by a split name so the file does not name the route; this test splits it too
        scan = "tests/test_catalog_ttl_" + "check_no_trigger.py"
        got = sat.select(REPO_ROOT, [scan], base="HEAD", use_meta=False, use_docs=False)
        assert "tests/test_red_run_report_mvv.py" in got.files, sorted(got.files)


class TestTransitive:
    def test_two_hops_reach_the_test(self, tree: pathlib.Path) -> None:
        # test_direct -> a -> b -> c
        got = _sel(tree, ["src/nexus/c.py"])
        assert "tests/test_direct.py" in got.files
        assert "tests/test_deep.py" in got.files

    def test_the_reason_names_the_chain(self, tree: pathlib.Path) -> None:
        why = " ".join(_sel(tree, ["src/nexus/c.py"]).files["tests/test_direct.py"])
        assert "nexus.c" in why and "nexus.a" in why

    def test_max_depth_bounds_the_closure(self, tree: pathlib.Path) -> None:
        # test_direct -> a -> b -> c: two hops from c
        assert "tests/test_direct.py" not in _sel(tree, ["src/nexus/c.py"], max_depth=1).files
        assert "tests/test_direct.py" in _sel(tree, ["src/nexus/c.py"], max_depth=3).files

    def test_a_cli_registrar_does_not_drag_in_every_test_that_imports_it(self, tree: pathlib.Path) -> None:
        adds = "".join(f"main.add_command(c{i})\n" for i in range(10))
        imports = "".join(f"from nexus.commands.m{i} import c{i}\n" for i in range(10))
        _write(tree, "src/nexus/commands/__init__.py")
        for i in range(10):
            _write(tree, f"src/nexus/commands/m{i}.py", f"c{i} = 1\n")
        _write(tree, "src/nexus/cli.py", imports + "main = object()\n" + adds)
        _write(tree, "tests/test_cli_search.py", "from nexus.cli import main\nARGS = ['m3', 'x']\n")
        _write(tree, "tests/test_cli_other.py", "from nexus.cli import main\nARGS = ['zzz']\n")
        got = _sel(tree, ["src/nexus/commands/m3.py"]).files
        assert "tests/test_cli_search.py" in got
        assert "tests/test_cli_other.py" not in got
        # the registrar's own change reaches every importer
        assert "tests/test_cli_other.py" in _sel(tree, ["src/nexus/cli.py"]).files

    def test_a_test_helper_reaches_its_importers(self, tree: pathlib.Path) -> None:
        # not imported by any conftest, so the import closure decides: no run-everything
        got = _sel(tree, ["tests/_helper.py"])
        assert got.everything is None
        assert "tests/test_uses_helper.py" in got.files
        assert "tests/test_none.py" not in got.files

    def test_a_changed_test_file_selects_itself(self, tree: pathlib.Path) -> None:
        assert "tests/test_none.py" in _sel(tree, ["tests/test_none.py"]).files

    def test_a_deleted_module_still_selects_its_importers(self, tree: pathlib.Path) -> None:
        (tree / "src/nexus/d.py").unlink()
        assert "tests/test_lazy.py" in _sel(tree, ["src/nexus/d.py"]).files


class TestFileReferences:
    def test_basename_in_a_test_source_selects_it(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_reads_ledger.py", "def test_x():\n    open('ledger.toml')\n")
        _write(tree, "tests/ledger.toml", "x = 1\n")
        got = _sel(tree, ["tests/ledger.toml"])
        assert "tests/test_reads_ledger.py" in got.files
        assert "tests/test_none.py" not in got.files

    def test_a_pathlib_chain_is_joined(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_chain.py", "import pathlib\nR = pathlib.Path('.')\nP = R / 'conexus' / 'skills' / 'x.md'\n")
        assert "tests/test_chain.py" in _sel(tree, ["conexus/skills/x.md"]).files

    def test_a_directory_literal_selects_for_a_file_under_it(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_dir.py", "import pathlib\nP = pathlib.Path('.') / '.github' / 'workflows'\n")
        assert "tests/test_dir.py" in _sel(tree, [".github/workflows/ci.yml"]).files

    def test_a_glob_selects_for_a_matching_file(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_glob.py", "import pathlib\nL = list(pathlib.Path('.').glob('rdr-*.md'))\n")
        assert "tests/test_glob.py" in _sel(tree, ["docs/rdr/rdr-258.md"]).files

    def test_an_unreferenced_file_selects_nothing(self, tree: pathlib.Path) -> None:
        assert _sel(tree, ["docs/unrelated-notes.md"]).files == {}

    def test_a_referenced_source_data_file_selects_through_its_module(self, tree: pathlib.Path) -> None:
        _write(tree, "src/nexus/reader.py", "NAME = 'schema.sql'\n")
        _write(tree, "tests/test_reader.py", "import nexus.reader\n")
        _write(tree, "src/nexus/schema.sql", "select 1;\n")
        got = _sel(tree, ["src/nexus/schema.sql"])
        assert "tests/test_reader.py" in got.files

    def test_package_data_selects_the_modules_beside_it(self, tree: pathlib.Path) -> None:
        # a loader that scans its directory never names the file it loads
        _write(tree, "src/nexus/tables/__init__.py")
        _write(tree, "src/nexus/tables/load.py", "import pathlib\nROWS = sorted(pathlib.Path(__file__).parent.glob('*.toml'))\n")
        _write(tree, "src/nexus/tables/sites.toml", "x = 1\n")
        _write(tree, "tests/test_tables.py", "from nexus.tables import load\n")
        assert "tests/test_tables.py" in _sel(tree, ["src/nexus/tables/sites.toml"]).files

    def test_a_directory_scan_in_a_source_module_does_not_seed_its_closure(self, tree: pathlib.Path) -> None:
        # a bare README.md named by a src module must not pull in everything that imports the module
        _write(tree, "src/nexus/idx.py", "NAME = 'README.md'\n")
        _write(tree, "tests/test_idx.py", "import nexus.idx\n")
        assert "tests/test_idx.py" not in _sel(tree, ["docs/README.md"]).files

    def test_a_script_run_by_basename_is_selected(self, tree: pathlib.Path) -> None:
        _write(tree, "scripts/tool.py", "print('x')\n")
        _write(tree, "tests/test_tool.py", "import subprocess\nsubprocess.run(['python', 'scripts/tool.py'])\n")
        assert "tests/test_tool.py" in _sel(tree, ["scripts/tool.py"]).files

    def test_a_script_imported_bare_is_selected(self, tree: pathlib.Path) -> None:
        _write(tree, "scripts/tool2.py", "X = 1\n")
        _write(tree, "tests/test_tool2.py", "import tool2\n")
        assert "tests/test_tool2.py" in _sel(tree, ["scripts/tool2.py"]).files

    def test_a_comment_or_docstring_naming_a_file_is_not_a_reference(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_comment.py",
               '"""See docs/notes.md for why."""\n# docs/notes.md explains this\nimport json\n')
        assert "tests/test_comment.py" not in _sel(tree, ["docs/notes.md"]).files

    def test_a_test_file_naming_a_file_in_a_message_selects_itself(self, tree: pathlib.Path) -> None:
        # over-selecting the referencing test is cheap; only its importers are the cost
        _write(tree, "tests/test_msg.py", "MSG = 'update the table in docs/notes.md before retrying'\n")
        assert "tests/test_msg.py" in _sel(tree, ["docs/notes.md"]).files

    def test_a_helper_mentioning_a_file_in_a_message_does_not_reach_its_importers(self, tree: pathlib.Path) -> None:
        # tests/_signal_fence.py names tests/AGENTS.md in an error message and reads nothing
        _write(tree, "tests/_msg.py", "MSG = 'name the target as the session (docs/notes.md) and retry'\n")
        _write(tree, "tests/test_uses_msg.py", "from tests._msg import MSG\n")
        got = _sel(tree, ["docs/notes.md"])
        assert "tests/test_uses_msg.py" not in got.files
        assert got.files == {}

    def test_a_helper_mentioning_a_file_does_not_select_everything_through_a_conftest(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/_plug.py", "MSG = 'see the notes (docs/notes.md) for the rule'\n")
        got = _sel(tree, ["docs/notes.md"])
        assert got.everything is None

    def test_a_helper_that_reads_a_file_by_a_pathlib_chain_reaches_its_importers(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/_reader.py", "import pathlib\nROOT = pathlib.Path('.')\nTEXT = (ROOT / 'docs' / 'notes.md').read_text()\n")
        _write(tree, "tests/test_uses_reader.py", "from tests._reader import TEXT\n")
        assert "tests/test_uses_reader.py" in _sel(tree, ["docs/notes.md"]).files

    def test_a_helper_that_opens_a_file_by_a_path_literal_reaches_its_importers(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/_opener.py", "TEXT = open('docs/notes.md').read()\n")
        _write(tree, "tests/test_uses_opener.py", "from tests._opener import TEXT\n")
        assert "tests/test_uses_opener.py" in _sel(tree, ["docs/notes.md"]).files

    @pytest.mark.parametrize("pattern", ["*.py", "*.md"])
    def test_a_bare_extension_glob_names_no_particular_file(self, tree: pathlib.Path, pattern: str) -> None:
        _write(tree, "tests/test_globby.py", f"import pathlib\nL = list(pathlib.Path('.').glob('{pattern}'))\n")
        got = _sel(tree, ["scripts/tool.py", "docs/notes.md", "src/nexus/d.py"])
        assert "tests/test_globby.py" not in got.files

    @pytest.mark.parametrize("call", ["rglob('*.py')", "glob('**/*.py')"])
    def test_a_tree_walk_for_an_extension_is_a_lint_over_every_such_file(self, tree: pathlib.Path, call: str) -> None:
        _write(tree, "tests/test_walker.py", f"import pathlib\nL = list(pathlib.Path('src').{call})\n")
        assert "tests/test_walker.py" in _sel(tree, ["src/nexus/d.py"]).files
        assert "tests/test_walker.py" not in _sel(tree, ["docs/notes.md"]).files

    def test_a_regex_in_a_string_is_not_a_glob(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_rx.py", "import re\nR = re.compile('[a-z_][a-z0-9_]*')\n")
        assert "tests/test_rx.py" not in _sel(tree, ["scripts/tool.py", "src/nexus/d.py", "docs/notes.md"]).files

    def test_a_route_in_a_helper_is_a_read_even_when_a_message_repeats_it(self, tree: pathlib.Path) -> None:
        _write(tree, "service/src/main/java/dev/nexus/service/Who.java", 'class Who { static final String R = "/v1/whoami"; }\n')
        _write(tree, "tests/_probe.py", "URL = base + '/v1/whoami'\nERR = 'engine does not answer GET /v1/whoami'\n")
        _write(tree, "tests/test_uses_probe.py", "from tests._probe import URL\n")
        got = _sel(tree, ["service/src/main/java/dev/nexus/service/Who.java"])
        assert "tests/test_uses_probe.py" in got.files

    def test_a_path_to_one_file_does_not_name_its_whole_directory(self, tree: pathlib.Path) -> None:
        # ROOT / "scripts" / "one.py" reads one.py; a change to another script is not a reason to run it
        _write(tree, "tests/test_one.py", "import pathlib\nP = pathlib.Path('.') / 'scripts' / 'one.py'\n")
        got = _sel(tree, ["scripts/two.py"])
        assert "tests/test_one.py" not in got.files
        assert "tests/test_one.py" in _sel(tree, ["scripts/one.py"]).files

    def test_a_bare_directory_literal_still_names_the_directory(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_scan.py", "import pathlib\nL = sorted(pathlib.Path('.').joinpath('scripts').rglob('x'))\nN = 'scripts'\n")
        assert "tests/test_scan.py" in _sel(tree, ["scripts/two.py"]).files

    def test_a_glob_with_a_directory_part_still_selects(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_dirglob.py", "import pathlib\nL = list(pathlib.Path('.').glob('docs/rdr/*.md'))\n")
        assert "tests/test_dirglob.py" in _sel(tree, ["docs/rdr/rdr-258.md"]).files


class TestSelectsEverything:
    @pytest.mark.parametrize("changed", ["tests/conftest.py", "pyproject.toml", "uv.lock"])
    def test_these_select_everything(self, tree: pathlib.Path, changed: str) -> None:
        got = _sel(tree, [changed])
        assert got.everything
        assert changed in got.everything

    def test_a_helper_a_conftest_pulls_in_selects_everything(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["tests/_plug.py"])
        assert got.everything and "tests/_plug.py" in got.everything

    def test_a_nested_conftest_selects_its_directory_only(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["tests/sub/conftest.py"])
        assert got.everything is None
        assert "tests/sub/test_in_sub.py" in got.files
        assert "tests/test_outside_sub.py" not in got.files

    def test_the_cli_prints_the_tests_dir_and_says_why(self, tree: pathlib.Path) -> None:
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(tree), "--no-meta", "--no-docs", "--full-closure", "tests/conftest.py"],
            capture_output=True, text=True, check=True,
        )
        assert out.stdout.split() == ["tests"]
        assert "everything" in out.stderr.lower()


class TestCap:
    """A closure over the cap prints the direct tier: the changed tests, the tests that import a changed
    module themselves, and the file, docs and route hits; the rest is develop CI's."""

    def test_under_the_cap_nothing_changes(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["src/nexus/b.py"], cap_pct=100)
        assert got.capped is None
        assert "tests/test_direct.py" in got.files

    def test_over_the_cap_prints_the_direct_tier(self, tree: pathlib.Path) -> None:
        # b.py -> a.py -> tests/test_direct.py: the test is two hops away
        got = _sel(tree, ["src/nexus/b.py"], cap_pct=5)
        assert got.capped and "develop CI" in got.capped and "%" in got.capped
        assert "tests/test_direct.py" not in got.files

    def test_the_direct_tier_keeps_the_direct_importers(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["src/nexus/a.py"], cap_pct=5)
        assert got.capped
        assert "tests/test_direct.py" in got.files

    def test_the_direct_tier_keeps_a_changed_test_and_a_file_reader(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_reads.py", "import pathlib\nP = pathlib.Path('conf/x.toml')\n")
        got = _sel(tree, ["src/nexus/b.py", "tests/test_none.py", "conf/x.toml"], cap_pct=5)
        assert got.capped
        assert {"tests/test_none.py", "tests/test_reads.py"} <= set(got.files)

    def test_the_direct_tier_drops_a_test_that_names_the_file_only_by_a_glob(self, tree: pathlib.Path) -> None:
        # a lint that globs a directory is every file's reader: the full selection keeps it, the direct tier does not
        _write(tree, "tests/test_globs.py", "import pathlib\nL = list(pathlib.Path('.').glob('conf/*.toml'))\n")
        _write(tree, "tests/test_names.py", "import pathlib\nP = pathlib.Path('conf/x.toml')\n")
        changed = ["src/nexus/b.py", "conf/x.toml"]
        assert "tests/test_globs.py" in _sel(tree, changed, cap_pct=100).files
        got = _sel(tree, changed, cap_pct=5)
        assert got.capped
        assert "tests/test_globs.py" not in got.files
        assert "tests/test_names.py" in got.files

    def test_the_direct_tier_leaves_the_engine_booting_set_to_develop_ci(self, tree: pathlib.Path) -> None:
        # a service/ main change selects every engine-booting test in the full closure (hundreds of files);
        # the direct tier keeps the wire-route readers and drops that set
        _write(tree, "service/src/main/java/dev/nexus/service/http/WidgetHandler.java",
               'class WidgetHandler { static final String R = "/v1/widgets/{id}"; }\n')
        _write(tree, "tests/test_boots_engine.py", "import pytest\npytestmark = pytest.mark.t2_tenant\n")
        _write(tree, "tests/test_widget_wire.py", "def test_x():\n    assert '/v1/widgets/abc'\n")
        _write(tree, "src/nexus/widget_client.py", "URL = '/v1/widgets'\n")
        _write(tree, "tests/test_widget_client.py", "import nexus.widget_client\n")
        changed = ["service/src/main/java/dev/nexus/service/http/WidgetHandler.java"]
        assert "tests/test_boots_engine.py" in _sel(tree, changed, service_substrate=True, cap_pct=100).files
        assert "tests/test_widget_client.py" in _sel(tree, changed, cap_pct=100).files
        got = _sel(tree, changed, service_substrate=True, cap_pct=5)
        assert got.capped
        assert "tests/test_boots_engine.py" not in got.files
        assert "tests/test_widget_wire.py" in got.files
        # a module that names the route is not a changed module: its importers wait for develop CI
        assert "tests/test_widget_client.py" not in got.files

    def test_a_nested_conftest_reached_by_the_change_selects_nothing_in_the_direct_tier(self, tree: pathlib.Path) -> None:
        # tests/sub/conftest.py imports nexus.d: the old rule runs every test below tests/sub/
        assert "tests/sub/test_in_sub.py" in _sel(tree, ["src/nexus/d.py"]).files
        got = _sel(tree, ["src/nexus/d.py"], cap_pct=5)
        assert got.capped
        assert "tests/sub/test_in_sub.py" not in got.files

    @pytest.mark.parametrize("changed", ["tests/conftest.py", "pyproject.toml", "tests/_plug.py"])
    def test_run_everything_is_capped_too(self, tree: pathlib.Path, changed: str) -> None:
        got = _sel(tree, [changed], cap_pct=25)
        assert got.everything is None
        assert got.capped

    def test_no_cap_leaves_run_everything(self, tree: pathlib.Path) -> None:
        assert _sel(tree, ["tests/conftest.py"], cap_pct=None).everything


class TestCapAtTheCommandLine:
    def _run(self, tree: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(tree), "--no-meta", "--no-docs", "--no-cache", *args],
            capture_output=True, text=True, check=True,
        )

    def test_the_cap_is_on_by_default_and_says_so(self, tree: pathlib.Path) -> None:
        out = self._run(tree, "tests/conftest.py")
        assert out.stdout.split() != ["tests"]
        assert "direct tier" in out.stderr and "develop CI runs the full suite" in out.stderr

    def test_full_closure_restores_the_old_output(self, tree: pathlib.Path) -> None:
        out = self._run(tree, "--full-closure", "tests/conftest.py")
        assert out.stdout.split() == ["tests"]
        assert "direct tier" not in out.stderr

    def test_full_closure_prints_a_closure_over_the_cap(self, tree: pathlib.Path) -> None:
        capped = self._run(tree, "--cap-pct", "5", "src/nexus/b.py")
        full = self._run(tree, "--cap-pct", "5", "--full-closure", "src/nexus/b.py")
        assert "tests/test_direct.py" not in capped.stdout.split()
        assert "tests/test_direct.py" in full.stdout.split()

    def test_explain_marks_a_capped_selection(self, tree: pathlib.Path) -> None:
        assert "CAPPED:" in self._run(tree, "--explain", "tests/conftest.py").stdout

    def test_the_estimate_names_the_workers_and_the_command_uses_n_auto(self, tree: pathlib.Path) -> None:
        durations = {"tests/test_direct.py::test_x": 8.0}
        (tree / ".test_durations.json").write_text(json.dumps(durations))
        out = self._run(tree, "--workers", "4", "src/nexus/a.py")
        assert "at 4 workers" in out.stderr
        assert "pytest -n auto" in out.stderr


class TestServiceChange:
    def test_a_service_change_prints_the_mvnw_line_and_selects_route_readers(self, tree: pathlib.Path) -> None:
        _write(tree, "service/src/main/java/dev/nexus/service/http/WidgetHandler.java",
               'class WidgetHandler { static final String R = "/v1/widgets/{id}"; }\n')
        _write(tree, "service/src/test/java/dev/nexus/service/http/WidgetHandlerTest.java", "class WidgetHandlerTest {}\n")
        _write(tree, "src/nexus/widget_client.py", "URL = '/v1/widgets'\n")
        _write(tree, "tests/test_widget_client.py", "import nexus.widget_client\n")
        _write(tree, "tests/test_widget_wire.py", "def test_x():\n    assert '/v1/widgets/abc'\n")
        got = _sel(tree, ["service/src/main/java/dev/nexus/service/http/WidgetHandler.java"])
        assert "tests/test_widget_client.py" in got.files
        assert "tests/test_widget_wire.py" in got.files
        assert any("mvnw-leased" in n and "WidgetHandlerTest" in n for n in got.notes)

    def test_a_shared_test_resource_selects_the_java_classes_and_python_tests_that_read_it(self, tree: pathlib.Path) -> None:
        """A case table both halves read (catalog-source-format-cases.json, nexus-2jomg.7): the change names no Java
        file, so the class is found by the resource's name in the Java test sources."""
        res = "service/src/test/resources/widget-cases.json"
        _write(tree, res, '{"cases": []}\n')
        _write(tree, "service/src/test/java/dev/nexus/service/http/WidgetParityTest.java",
               'class WidgetParityTest { static final String R = "/widget-cases.json"; }\n')
        _write(tree, "service/src/test/java/dev/nexus/service/http/OtherTest.java", "class OtherTest {}\n")
        _write(tree, "tests/test_widget_cases.py", 'P = "service" / "src" / "test" / "resources" / "widget-cases.json"\n')
        got = _sel(tree, [res])
        assert "tests/test_widget_cases.py" in got.files
        assert any("mvnw-leased" in n and "WidgetParityTest" in n and "OtherTest" not in n for n in got.notes)

    def test_the_real_source_format_table_selects_both_of_its_readers(self) -> None:
        got = sat.select(REPO_ROOT, ["service/src/test/resources/catalog-source-format-cases.json"], base="HEAD",
                         use_meta=False, use_docs=False)
        assert "tests/test_6pfgb8_23_indexed_meta.py" in got.files
        assert any("mvnw-leased" in n and "CatalogSourceFormatParityTest" in n for n in got.notes), got.notes

    def test_service_substrate_flag_selects_the_engine_tests(self, tree: pathlib.Path) -> None:
        _write(tree, "service/src/main/java/dev/nexus/service/Util.java", "class Util {}\n")
        _write(tree, "tests/test_boots_engine.py", "import pytest\npytestmark = pytest.mark.t2_tenant\n")
        changed = ["service/src/main/java/dev/nexus/service/Util.java"]
        assert "tests/test_boots_engine.py" not in _sel(tree, changed).files
        got = _sel(tree, changed, service_substrate=True)
        assert "tests/test_boots_engine.py" in got.files

    def test_the_cli_selects_the_engine_tests_by_default(self, tree: pathlib.Path) -> None:
        """The flag defaults on at the command line: the replay's one diff-caused miss was missed only without it."""
        _write(tree, "service/src/main/java/dev/nexus/service/Util.java", "class Util {}\n")
        _write(tree, "tests/test_boots_engine.py", "import pytest\npytestmark = pytest.mark.t2_tenant\n")
        base = [sys.executable, str(SCRIPT), "--repo", str(tree), "--no-meta", "--no-docs", "--no-cache"]
        path = "service/src/main/java/dev/nexus/service/Util.java"
        on = subprocess.run([*base, path], capture_output=True, text=True, check=True).stdout
        off = subprocess.run([*base, "--no-service-substrate", path], capture_output=True, text=True, check=True).stdout
        assert "tests/test_boots_engine.py" in on.split()
        assert "tests/test_boots_engine.py" not in off.split()

    def test_a_service_change_with_no_route_says_so(self, tree: pathlib.Path) -> None:
        _write(tree, "service/src/main/java/dev/nexus/service/Util.java", "class Util {}\n")
        got = _sel(tree, ["service/src/main/java/dev/nexus/service/Util.java"])
        assert any("no wire route" in n for n in got.notes)


class TestServiceTableReaders:
    """A repository-layer Java file names a table, not a route (1513c49b46: an AspectRepository change broke
    tests/test_collection_rename.py, which reaches the table through ``T2Database(...).document_aspects`` and
    names no ``/v1`` route). The tests that name a table the changed file reads or writes are selected."""

    REPO = "service/src/main/java/dev/nexus/service/db/WidgetRepository.java"

    @pytest.fixture()
    def table_tree(self, tree: pathlib.Path) -> pathlib.Path:
        _write(tree, "service/src/main/resources/db/changelog/widgets-001.xml",
               "<sql>CREATE TABLE IF NOT EXISTS nexus.widget_rows (id text);\nCREATE TABLE nexus.gadgets (id text);\nCREATE TABLE nexus.gadget_log (id text);</sql>\n")
        _write(tree, self.REPO,
               "class WidgetRepository {\n"
               "  // the old gadget_log notes are not read here\n"
               "  void rename() { dsl.update(WIDGET_ROWS).set(WIDGET_ROWS.COLLECTION, x); }\n"
               "  void gadgets() { dsl.fetch(GADGETS); }\n"
               "}\n")
        # reaches the table through an attribute and names no route
        _write(tree, "tests/test_widget_store.py", "def test_x(db):\n    assert db.widget_rows.rename('a', 'b')\n")
        # reaches it through SQL text
        _write(tree, "tests/test_widget_sql.py", "def test_x(cur):\n    cur.execute('SELECT * FROM nexus.widget_rows')\n")
        # a docstring is prose, not a reach
        _write(tree, "tests/test_widget_prose.py", '"""widget_rows are renamed."""\n\ndef test_x():\n    pass\n')
        _write(tree, "tests/test_gadget_log.py", "def test_x(db):\n    assert db.gadget_log\n")
        # a one-word table name is too common to be a link
        _write(tree, "tests/test_gadgets.py", "def test_x(db):\n    assert db.gadgets\n")
        return tree

    def test_a_repository_only_change_selects_the_tests_that_name_its_table(self, table_tree: pathlib.Path) -> None:
        got = _sel(table_tree, [self.REPO]).files
        assert "tests/test_widget_store.py" in got
        assert "tests/test_widget_sql.py" in got
        assert any("widget_rows" in w for w in got["tests/test_widget_store.py"])

    def test_a_table_only_named_in_prose_selects_nothing(self, table_tree: pathlib.Path) -> None:
        got = _sel(table_tree, [self.REPO]).files
        assert "tests/test_widget_prose.py" not in got
        assert "tests/test_gadget_log.py" not in got  # the Java file names it in a comment only
        assert "tests/test_gadgets.py" not in got
        assert "tests/test_direct.py" not in got

    def test_the_table_rule_survives_the_cap(self, table_tree: pathlib.Path) -> None:
        got = _sel(table_tree, [self.REPO, "src/nexus/c.py"], cap_pct=1.0)  # c.py's closure is what goes over the cap
        assert got.capped
        assert "tests/test_widget_store.py" in got.files

    def test_a_table_named_by_too_many_tests_is_skipped_and_says_so(
        self, table_tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sat, "TABLE_READERS_MAX", 1)
        got = _sel(table_tree, [self.REPO])
        assert "tests/test_widget_store.py" not in got.files
        assert any("widget_rows" in n and "too many" in n for n in got.notes)

    def test_a_service_change_that_reads_no_table_says_so(self, table_tree: pathlib.Path) -> None:
        _write(table_tree, "service/src/main/java/dev/nexus/service/Util.java", "class Util {}\n")
        got = _sel(table_tree, ["service/src/main/java/dev/nexus/service/Util.java"])
        assert any("no table" in n for n in got.notes)

    def test_the_real_tree_reaches_the_rename_collision_test_from_aspect_repository(self) -> None:
        """The incident, on this checkout: an AspectRepository change names the red test by its table, in the
        direct tier too (the engine-booting set that held it in a small selection is dropped there)."""
        path = "service/src/main/java/dev/nexus/service/db/AspectRepository.java"
        got = sat.select(REPO_ROOT, [path], base="HEAD", use_meta=False, use_docs=False, cap_pct=1.0)
        assert got.capped
        assert any("document_aspects" in w for w in got.files["tests/test_collection_rename.py"]), got.files.get("tests/test_collection_rename.py")
        by_table = [f for f, whys in got.files.items() if any(w.startswith("names table") for w in whys)]
        # A lower bound only: the count moves with every test that names the table. A failure here is a drift
        # signal (the table's readers were renamed or the rule stopped reading them), not a bound to raise.
        assert len(by_table) > 10, len(by_table)

    def test_table_readers_do_not_count_toward_the_cutoff(self, table_tree: pathlib.Path) -> None:
        """Readers of a table are kept in both tiers but are not part of the size the 30% cutoff judges: with the
        engine-booting set near the cutoff, a few readers must not tip it over and drop that whole set."""
        _write(table_tree, "tests/test_boots_engine.py", "import pytest\npytestmark = pytest.mark.t2_tenant\n")
        total = sum(1 for f in sat.build_index(table_tree, use_cache=False).files if sat.is_test_file(f))
        cap = 150.0 / total  # 1.5 files: the engine-booting test fits, with the table readers (2 more) it would not
        got = _sel(table_tree, [self.REPO], service_substrate=True, cap_pct=cap)
        assert not got.capped, got.capped
        assert "tests/test_boots_engine.py" in got.files
        assert "tests/test_widget_store.py" in got.files
        # and past the cutoff the readers stay while the substrate set goes
        small = _sel(table_tree, [self.REPO], service_substrate=True, cap_pct=1.0)
        assert small.capped
        assert "tests/test_boots_engine.py" not in small.files
        assert "tests/test_widget_store.py" in small.files

    def test_a_long_string_and_upper_case_sql_name_the_table(self, table_tree: pathlib.Path) -> None:
        _write(table_tree, "tests/test_widget_long.py",
               "SQL = '" + "-- padding " * 40 + "\\nselect 1 from nexus.widget_rows'\n\ndef test_x():\n    assert SQL\n")
        _write(table_tree, "tests/test_widget_upper.py", "def test_x(cur):\n    cur.execute('SELECT * FROM NEXUS.WIDGET_ROWS')\n")
        got = _sel(table_tree, [self.REPO]).files
        assert "tests/test_widget_long.py" in got
        assert "tests/test_widget_upper.py" in got

    def test_a_changed_changeset_names_its_tables(self, table_tree: pathlib.Path) -> None:
        """An aspects-006-style change: an index on an existing table, no Java."""
        path = "service/src/main/resources/db/changelog/widgets-002-index.xml"
        _write(table_tree, path, "<!-- gadget_log is not touched -->\n<sql>CREATE UNIQUE INDEX widget_uq ON nexus.widget_rows (id);</sql>\n")
        got = _sel(table_tree, [path], cap_pct=1.0)
        assert "tests/test_widget_store.py" in got.files
        assert any("widgets-002-index.xml" in w for w in got.files["tests/test_widget_store.py"])
        assert "tests/test_gadget_log.py" not in got.files

    def test_a_service_change_with_nothing_for_the_rule_to_read_says_so(self, table_tree: pathlib.Path) -> None:
        _write(table_tree, "service/pom.xml", "<project/>\n")
        got = _sel(table_tree, ["service/pom.xml"])
        assert any("table" in n and "nothing" in n for n in got.notes), got.notes
        path = "service/src/main/resources/db/changelog/widgets-003.xml"
        _write(table_tree, path, "<sql>SELECT 1;</sql>\n")
        assert any("no table" in n for n in _sel(table_tree, [path]).notes)

    def test_the_tests_that_import_a_module_named_for_the_table_are_readers(self, table_tree: pathlib.Path) -> None:
        """tests/test_collection_rename.py imports nexus.db.t2 and names the table by attribute, but a test that
        imports ``http_document_aspects_store`` directly names neither: the module's file name carries the table."""
        _write(table_tree, "src/nexus/db/__init__.py")
        _write(table_tree, "src/nexus/db/http_widget_rows_store.py", "X = 1\n")
        _write(table_tree, "tests/test_store_import.py", "from nexus.db import http_widget_rows_store\n\ndef test_x():\n    assert http_widget_rows_store.X\n")
        got = _sel(table_tree, [self.REPO, "src/nexus/c.py"], cap_pct=1.0)
        assert got.capped
        assert "tests/test_store_import.py" in got.files
        assert any("http_widget_rows_store" in w for w in got.files["tests/test_store_import.py"])


class TestCensusTests:
    """The RDR-229 censuses scan the engine tree from a subprocess, so no import or path literal in the test
    reaches what they scan (nexus-bocft: an AspectRepository.java change failed two of them on develop)."""

    JAVA_READER = "tests/test_rdr229_p35c_java_reader_census.py"
    WRITER = "tests/test_rdr229_p31_writer_census.py"
    RES_READER = "tests/test_rdr229_p35b_reader_census.py"
    I8 = "tests/test_rdr229_p35c_i8_census.py"

    @pytest.fixture()
    def census_tree(self, tree: pathlib.Path) -> pathlib.Path:
        for rel in sat.CENSUS_TESTS:
            _write(tree, rel, "def test_the_committed_census_is_a_fresh_run():\n    pass\n")
        return tree

    def test_a_java_main_change_selects_the_java_reader_and_writer_censuses(self, census_tree: pathlib.Path) -> None:
        path = "service/src/main/java/dev/nexus/service/db/AspectRepository.java"
        _write(census_tree, path, "class AspectRepository {}\n")
        got = _sel(census_tree, [path]).files
        assert self.JAVA_READER in got
        assert self.WRITER in got
        assert any("census" in w for w in got[self.JAVA_READER])

    def test_a_resource_change_selects_the_writer_and_resource_reader_censuses(self, census_tree: pathlib.Path) -> None:
        got = _sel(census_tree, ["service/src/main/resources/db/changelog/changes/x-001.xml"]).files
        assert self.WRITER in got
        assert self.RES_READER in got

    def test_a_script_or_committed_census_change_selects_its_census_test(self, census_tree: pathlib.Path) -> None:
        got = _sel(census_tree, ["scripts/rdr229_p35c_java_reader_census.py"]).files
        assert self.JAVA_READER in got
        got = _sel(census_tree, ["service/src/test/resources/rdr229/p35b-reader-census.tsv"]).files
        assert self.RES_READER in got

    def test_the_i8_census_follows_the_writer_census_it_is_derived_from(self, census_tree: pathlib.Path) -> None:
        """392ea5e528: a regenerated writer census failed the I8 census, which reads only that .tsv."""
        got = _sel(census_tree, ["service/src/test/resources/rdr229/p31-writer-census.tsv"]).files
        assert self.I8 in got and self.WRITER in got
        path = "service/src/main/java/dev/nexus/service/db/AspectRepository.java"
        _write(census_tree, path, "class AspectRepository {}\n")
        assert self.I8 in _sel(census_tree, [path]).files

    def test_an_unrelated_change_selects_none_of_them(self, census_tree: pathlib.Path) -> None:
        for path in ("docs/architecture.md", "src/nexus/d.py"):
            got = _sel(census_tree, [path]).files
            assert not set(got) & set(sat.CENSUS_TESTS), (path, sorted(got))

    def test_the_census_rule_survives_the_cap(self, census_tree: pathlib.Path) -> None:
        path = "service/src/main/java/dev/nexus/service/db/AspectRepository.java"
        _write(census_tree, path, "class AspectRepository {}\n")
        got = _sel(census_tree, [path], cap_pct=1.0)
        assert got.capped
        assert self.JAVA_READER in got.files

    # A new accounting check, so report mode (RDR-258 rule (h)): the advisory test-class-a-report job lists it, with a
    # --require floor there and in the nightly; the behaviour tests above keep blocking.
    @pytest.mark.lint
    @pytest.mark.class_a
    def test_every_census_script_names_only_paths_the_map_covers(self) -> None:
        """The scripts are not importable (argv at import), so read their source: every ``service/...`` literal
        and every sibling script they import must fall under a CENSUS_TESTS pattern for their test."""
        for test, patterns in sat.CENSUS_TESTS.items():
            script = REPO_ROOT / "scripts" / test.removeprefix("tests/test_").removesuffix(".py")
            script = script.with_suffix(".py")
            assert script.is_file(), script
            tree = ast.parse(script.read_text())
            literals = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                        and n.value.startswith("service/") and "\n" not in n.value and " " not in n.value}
            siblings = {f"scripts/{a.name}.py" for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
                        if (REPO_ROOT / "scripts" / f"{a.name}.py").is_file()}
            assert literals, f"{script} names no service/ path: the check read nothing"
            for lit in sorted(literals | siblings):
                covered = sat.census_covers(patterns, lit) or sat.census_covers(patterns, lit + "/")  # a directory literal
                assert covered, f"{lit} is read by {script.name} but no pattern for {test} covers it"

    def test_the_real_tree_selects_the_java_censuses_for_aspect_repository(self) -> None:
        path = "service/src/main/java/dev/nexus/service/db/AspectRepository.java"
        got = sat.select(REPO_ROOT, [path], base="HEAD", use_meta=False, use_docs=False)
        assert self.JAVA_READER in got.files
        assert self.WRITER in got.files
        assert self.I8 in got.files


class TestNamingScans:
    """A test that walks every tracked file and holds an allowed set of engine files (the no-trigger scans) is read
    by no import, path literal or route in a diff that adds a file naming what it forbids, so it never ran before the
    push (nexus-kp0xx: develop red on 78a8b679c5, BoardReadTokenScopeTest named the manifest-check routes). The scans
    read every tracked non-``.md`` file outside their own SKIP_DIRS, so any such changed path selects them."""

    SCAN = "tests/test_widget_no_trigger.py"
    ALLOWED = (
        "service/src/main/java/dev/nexus/service/WidgetCheck.java",
        "service/src/main/java/dev/nexus/service/NexusService.java",
        "service/src/test/java/dev/nexus/service/WidgetCheckTest.java",
    )
    LS_FILES = "subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], capture_output=True).stdout"
    SKIP = '{"docs", "web", "vendor", ".git"}'

    @staticmethod
    def _scan_text(allowed: str, walk: str, skip: str = "") -> str:
        return f"import os\nimport subprocess\nfrom pathlib import Path\n{skip}\nNAMING_ALLOWED = {allowed}\ndef _files(root):\n    return {walk}\n"

    def _allowed(self) -> str:
        return "{\n    " + ",\n    ".join(f'"{a}"' for a in self.ALLOWED) + ",\n}"

    @pytest.fixture()
    def scan_tree(self, tree: pathlib.Path) -> pathlib.Path:
        _write(tree, self.SCAN, self._scan_text(self._allowed(), self.LS_FILES, f"SKIP_DIRS = {self.SKIP}"))
        # a walk of the tree with no allowed set of engine files: a shell lint, which a Java diff cannot turn red
        _write(tree, "tests/test_shell_lint.py",
               "import subprocess\n"
               "def _files(root):\n"
               "    return subprocess.run(['git', '-C', str(root), 'ls-files', '*.sh'], capture_output=True).stdout\n")
        # engine paths as dict keys (test data a script is run against) beside a git listing: not an allowed set
        _write(tree, "tests/test_fixture_repo.py",
               "FILES = {\n"
               + "".join(f'    "{a}": "class X {{}}",\n' for a in self.ALLOWED)
               + "}\n"
               "def _git(*a):\n    return ['git', 'ls-files', *a]\n")
        # an allowed set of engine files with no walk of the tree: it reads one file, so a new file cannot reach it
        _write(tree, "tests/test_pinned_files.py", f"PINNED = {self.ALLOWED!r}\n")
        # one engine path short of an allowed set, beside a walk
        _write(tree, "tests/test_two_paths.py", self._scan_text(repr(self.ALLOWED[:2]), self.LS_FILES))
        return tree

    @pytest.mark.parametrize("path", [
        "service/src/test/java/dev/nexus/service/BoardReadTokenScopeTest.java",
        "service/src/main/java/dev/nexus/service/http/NewHandler.java",
        "service/src/main/resources/db/changelog/changes/x-001.xml",
        "service/pom.xml",
        "src/nexus/commands/newverb.py",
        "tests/test_brand_new.py",
        "deploy/x.yaml",
        "scripts/x.sh",
        ".github/workflows/x.yml",
    ])
    def test_a_changed_file_the_scan_reads_selects_it(self, scan_tree: pathlib.Path, path: str) -> None:
        _write(scan_tree, path, "X = 1\n")
        got = _sel(scan_tree, [path]).files
        assert self.SCAN in got
        assert any("walks every tracked file" in w and path in w for w in got[self.SCAN])

    def test_only_a_walk_with_an_allowed_set_of_engine_files_counts(self, scan_tree: pathlib.Path) -> None:
        got = _sel(scan_tree, [self.JAVA]).files
        for other in ("tests/test_shell_lint.py", "tests/test_fixture_repo.py", "tests/test_pinned_files.py"):
            assert other not in got, other

    def test_two_engine_paths_beside_a_walk_are_not_an_allowed_set(self, scan_tree: pathlib.Path) -> None:
        """ALLOWED_SET_MIN is 3: the boundary below it."""
        assert sat.ALLOWED_SET_MIN == 3
        assert "tests/test_two_paths.py" not in _sel(scan_tree, [self.JAVA]).files

    @pytest.mark.parametrize("path", [
        "docs/architecture.md", "README.md", "src/nexus/NOTES.md",
        "docs/x.py", "web/page.html", "vendor/lib.py",
    ])
    def test_a_change_the_scan_skips_does_not_select_it(self, scan_tree: pathlib.Path, path: str) -> None:
        """Prose (``.md``) and the scan's own SKIP_DIRS, read from the scan itself, not copied here."""
        _write(scan_tree, path, "X = 1\n")
        assert self.SCAN not in _sel(scan_tree, [path]).files

    def test_a_scan_with_no_readable_skip_set_is_selected_for_every_non_prose_change(self, scan_tree: pathlib.Path) -> None:
        _write(scan_tree, "tests/test_bare_scan.py", self._scan_text(self._allowed(), self.LS_FILES))
        got = _sel(scan_tree, ["web/page.html"]).files
        assert "tests/test_bare_scan.py" in got
        assert self.SCAN not in got

    JAVA = "service/src/test/java/dev/nexus/service/BoardReadTokenScopeTest.java"

    @pytest.mark.parametrize("walk", [
        "subprocess.run(['git', '-C', str(root), 'ls-files'], capture_output=True)",
        "subprocess.run('git ls-files -z', shell=True, capture_output=True)",
        "subprocess.run(['git', 'grep', '-l', 'x'], capture_output=True)",
        "subprocess.run('git grep -l x', shell=True, capture_output=True)",
        "list(os.walk(root))",
        "list(root.rglob('*'))",
        "list(root.glob('**/*'))",
        "list(Path(root).walk())",
    ])
    def test_every_way_to_walk_the_tree_counts(self, scan_tree: pathlib.Path, walk: str) -> None:
        _write(scan_tree, "tests/test_variant_scan.py", self._scan_text(self._allowed(), walk))
        assert "tests/test_variant_scan.py" in _sel(scan_tree, [self.JAVA]).files

    @pytest.mark.parametrize("walk", [
        "[n for n in ast.walk(ast.parse('x'))]",
        "sorted(root.glob('test_*_no_trigger.py'))",
        "list(root.iglob('*.py'))",
    ])
    def test_a_tree_walk_that_is_not_a_walk_of_the_repository_does_not_count(self, scan_tree: pathlib.Path, walk: str) -> None:
        """``ast.walk`` visits syntax nodes, and a flat glob lists one directory: this very test file holds an
        allowed set of three engine paths beside both, and is no scan (confirmation pass on 1b7756dd9a)."""
        _write(scan_tree, "tests/test_not_a_scan.py", "import ast\n" + self._scan_text(self._allowed(), walk))
        assert "tests/test_not_a_scan.py" not in _sel(scan_tree, [self.JAVA]).files

    def test_a_bare_walk_counts_only_when_it_comes_from_os(self, scan_tree: pathlib.Path) -> None:
        _write(scan_tree, "tests/test_from_os.py", "from os import walk\n" + self._scan_text(self._allowed(), "list(walk(root))"))
        _write(scan_tree, "tests/test_own_walk.py", "def walk(root):\n    return []\n" + self._scan_text(self._allowed(), "walk(root)"))
        _write(scan_tree, "tests/test_bare_glob.py", "from glob import glob\n" + self._scan_text(self._allowed(), "glob('**/*', recursive=True)"))
        _write(scan_tree, "tests/test_flat_glob.py", "from glob import glob\n" + self._scan_text(self._allowed(), "glob('x_*.py')"))
        got = _sel(scan_tree, [self.JAVA]).files
        assert "tests/test_from_os.py" in got
        assert "tests/test_own_walk.py" not in got
        assert "tests/test_bare_glob.py" in got
        assert "tests/test_flat_glob.py" not in got

    @pytest.mark.parametrize("allowed", [
        '{"service/src/main/java/dev/nexus/service/" + "A.java", "service/src/main/java/dev/nexus/service/" + "B.java", "service/src/test/java/C.java"}',
        '("service/src/main/java/" "A.java", "service/src/main/java/" "B.java", "service/src/main/java/" "C.java")',
        'frozenset({"service/src/main/java/A.java", "service/src/main/java/B.java", "service/src/main/java/C.java"})',
        '[f"service/src/main/java/{PKG}/A.java", f"service/src/main/java/{PKG}/B.java", f"service/src/main/java/{PKG}/C.java"]',
        '[PREFIX + "A.java", PREFIX + "B.java", "service/src/main/java/C.java"]',
    ])
    def test_an_allowed_set_built_by_concatenation_or_an_f_string_counts(self, scan_tree: pathlib.Path, allowed: str) -> None:
        _write(scan_tree, "tests/test_built_scan.py", "PKG = 'x'\nPREFIX = 'service/src/main/java/'\n" + self._scan_text(allowed, self.LS_FILES))
        assert "tests/test_built_scan.py" in _sel(scan_tree, [self.JAVA]).files

    def test_a_set_of_non_engine_paths_built_the_same_way_does_not(self, scan_tree: pathlib.Path) -> None:
        other = '[f"scripts/{n}.py" for n in "abc"] + ["src/a.java", "src/b.java", "src/c.java", PREFIX + "x.txt"]'
        _write(scan_tree, "tests/test_other_scan.py", "PREFIX = 'other/'\n" + self._scan_text(other, self.LS_FILES))
        assert "tests/test_other_scan.py" not in _sel(scan_tree, [self.JAVA]).files

    def test_the_rule_survives_the_cap_and_stays_out_of_its_size(self, scan_tree: pathlib.Path) -> None:
        """The scans are kept in the direct tier, and do not count toward the size the cutoff judges: with them
        alone selected the cap is not reached, with a changed module that reaches tests it is, and they stay."""
        path = "service/src/test/java/dev/nexus/service/BoardReadTokenScopeTest.java"
        _write(scan_tree, path, "class X {}\n")
        assert not _sel(scan_tree, [path], cap_pct=1.0).capped
        got = _sel(scan_tree, [path, "src/nexus/c.py"], cap_pct=1.0)
        assert got.capped
        assert self.SCAN in got.files

    def test_a_java_change_does_not_select_the_suite(self, scan_tree: pathlib.Path) -> None:
        path = "service/src/main/java/dev/nexus/service/http/NewHandler.java"
        _write(scan_tree, path, "class X {}\n")
        got = _sel(scan_tree, [path])
        assert got.everything is None
        assert "tests/test_direct.py" not in got.files and "tests/test_none.py" not in got.files

    @staticmethod
    def _real_scans() -> set[str]:
        # found by glob, never spelled: a scan's file name carries the very token it forbids, so a test that wrote the
        # names out would fail the scans it is testing
        scans = {f.relative_to(REPO_ROOT).as_posix() for f in (REPO_ROOT / "tests").glob("test_*_no_trigger.py")}
        assert len(scans) >= 3, sorted(scans)
        return scans

    def test_the_real_tree_selects_every_no_trigger_scan_for_a_java_file_none_of_them_names(self) -> None:
        """78a8b679c5: a new engine test class named the manifest-check routes; the scan failed in CI shard 3/6.
        A path no scan names, and a cap that forces the direct tier, so only the rule itself can select them."""
        scans = self._real_scans()
        path = "service/src/main/java/dev/nexus/service/http/NewHandler.java"
        got = sat.select(REPO_ROOT, [path], base="HEAD", use_meta=False, use_docs=False, cap_pct=1.0)
        assert got.capped
        assert scans <= set(got.files), sorted(scans - set(got.files))
        found = {f for f, facts in sat.build_index(REPO_ROOT).files.items() if facts.get("walks_engine_sources")}
        # equal, not a floor: a fourth file with the shape (this test file was one, via ast.walk) is selected for
        # every non-prose change, so it must be a scan or the fingerprint is wrong
        assert found == scans, (sorted(found - scans), sorted(scans - found))

    @pytest.mark.parametrize("path", ["src/nexus/commands/newverb.py", "tests/test_brand_new_thing.py", "deploy/newthing.yaml"])
    def test_the_real_tree_selects_every_no_trigger_scan_for_a_non_java_file_too(self, path: str) -> None:
        got = sat.select(REPO_ROOT, [path], base="HEAD", use_meta=False, use_docs=False, cap_pct=1.0)
        scans = self._real_scans()
        assert scans <= set(got.files), sorted(scans - set(got.files))

    def test_the_real_tree_does_not_select_them_for_prose(self) -> None:
        got = sat.select(REPO_ROOT, ["docs/architecture.md"], base="HEAD", use_meta=False, use_docs=False).files
        assert not {f for f in got if f.endswith("_no_trigger.py")}, sorted(got)


class TestIndexCache:
    def test_a_second_build_reuses_unchanged_files(self, tree: pathlib.Path) -> None:
        sat.build_index(tree)
        stats = sat.build_index(tree).stats
        assert stats["parsed"] == 0 and stats["cached"] > 0

    def test_an_edited_file_is_reparsed(self, tree: pathlib.Path) -> None:
        sat.build_index(tree)
        _write(tree, "src/nexus/d.py", "D = 2  # edited, longer\n")
        assert sat.build_index(tree).stats["parsed"] == 1


class TestExplainAndRange:
    def test_explain_prints_the_reason_per_file(self, tree: pathlib.Path) -> None:
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(tree), "--no-meta", "--no-docs", "--explain", "src/nexus/c.py"],
            capture_output=True, text=True, check=True,
        )
        assert "tests/test_direct.py" in out.stdout
        assert "nexus.c" in out.stdout

    def test_files_from_stdin(self, tree: pathlib.Path) -> None:
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(tree), "--no-meta", "--no-docs", "--full-closure", "--files-from", "-"],
            input="src/nexus/d.py\n", capture_output=True, text=True, check=True,
        )
        assert "tests/test_lazy.py" in out.stdout.split()

    def test_a_git_range_names_the_changed_files(self, tree: pathlib.Path) -> None:
        def git(*a: str) -> None:
            subprocess.run(["git", "-C", str(tree), *a], check=True, capture_output=True)

        git("init", "-q")
        git("-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        _write(tree, "src/nexus/d.py", "D = 3\n")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "change")
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(tree), "--no-meta", "--no-docs", "--full-closure", "--range", "HEAD~1..HEAD"],
            capture_output=True, text=True, check=True,
        )
        assert "tests/test_lazy.py" in out.stdout.split()


class TestAgainstThisCheckout:
    """Composition with meta_tests.py and select_docs_reader_tests.py, on the real tree."""

    def test_a_script_change_selects_its_own_test(self) -> None:
        got = sat.select(REPO_ROOT, ["scripts/file_size_ratchet.py"], base="HEAD")
        assert any("file_size_ratchet" in f for f in got.files), sorted(got.files)

    def test_a_docs_change_selects_the_docs_readers(self) -> None:
        got = sat.select(REPO_ROOT, ["docs/rdr/AGENTS.md"], base="HEAD", use_meta=False)
        docs = {r for r, why in got.files.items() if any("docs reader" in w for w in why)}
        assert len(docs) >= 20, sorted(got.files)

    def test_a_src_change_reaches_a_test_by_import(self) -> None:
        got = sat.select(REPO_ROOT, ["src/nexus/catalog/tumbler.py"], base="HEAD", use_meta=False, use_docs=False)
        assert got.files and got.everything is None


class TestRenderTests:
    """``codex/`` is rendered from the plugin trees by scripts/build_codex_plugins.py; the two tests that compare the
    render to the committed tree name the builder and ``codex/``, never what it reads (nexus-47zbg: a
    conexus/resources/agent-shared/ edit left codex/ stale and develop went red on 9e6ebf8c2e)."""

    RESIDUE = "tests/test_codex_residue.py"
    DISTRIBUTION = "tests/test_codex_distribution.py"

    @pytest.fixture()
    def render_tree(self, tree: pathlib.Path) -> pathlib.Path:
        for rel in sat.RENDER_TESTS:
            _write(tree, rel, "def test_the_render_matches_the_committed_tree():\n    pass\n")
        return tree

    def test_a_shared_resource_change_selects_both_codex_tests(self, render_tree: pathlib.Path) -> None:
        path = "conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        _write(render_tree, path, "# protocol\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE in got and self.DISTRIBUTION in got
        assert any("codex" in w for w in got[self.RESIDUE])

    def test_a_change_to_the_rendered_output_selects_both_codex_tests(self, render_tree: pathlib.Path) -> None:
        path = "codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        _write(render_tree, path, "# protocol\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE in got and self.DISTRIBUTION in got

    @pytest.mark.parametrize("path", [
        "conexus/skills/rdr-gate/SKILL.md", "conexus/agents/developer.md", "prose-edit/skills/prose-edit/SKILL.md",
        "sn/.mcp.json", "scripts/codex/hooks.json", ".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json",
    ])
    def test_every_source_the_builder_reads_selects_them(self, render_tree: pathlib.Path, path: str) -> None:
        _write(render_tree, path, "x\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE in got and self.DISTRIBUTION in got, path

    @pytest.mark.parametrize("path", [
        "docs/architecture.md", "src/nexus/d.py", "conexus/hooks/hooks.json", "tool-spill/README.md", "conexus/CHANGELOG.md",
    ])
    def test_a_file_the_builder_does_not_read_selects_neither(self, render_tree: pathlib.Path, path: str) -> None:
        _write(render_tree, path, "x\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE not in got and self.DISTRIBUTION not in got, path

    def test_the_render_rule_survives_the_cap(self, render_tree: pathlib.Path) -> None:
        path = "conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        _write(render_tree, path, "# protocol\n")
        got = _sel(render_tree, [path], cap_pct=1.0)
        assert got.capped
        assert self.RESIDUE in got.files and self.DISTRIBUTION in got.files

    def test_the_real_tree_selects_both_for_a_shared_resource(self) -> None:
        path = "conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        got = sat.select(REPO_ROOT, [path], base="HEAD", use_meta=False, use_docs=False)
        assert self.RESIDUE in got.files and self.DISTRIBUTION in got.files

    @pytest.mark.lint
    def test_the_render_map_names_real_tests_and_real_paths(self) -> None:
        """Every key is a test file, and every pattern that is not a per-plugin source slot (a plugin may lack a
        ``commands/`` or a ``registry.yaml``, and the builder lists whatever is tracked) names something in the tree:
        a typo would select nothing, silently."""
        slots = {f"{plugin}/{sub}" for plugin in ("conexus", "prose-edit") for sub in sat._CODEX_PLUGIN_SOURCES}
        slots.add("prose-edit/registry.yaml")
        checked = 0
        for test, patterns in sat.RENDER_TESTS.items():
            assert (REPO_ROOT / test).is_file(), test
            for p in patterns:
                if p in slots and not (REPO_ROOT / p).exists():
                    continue
                target = REPO_ROOT / p
                assert (target.is_dir() if p.endswith("/") else target.is_file()), p
                checked += 1
        assert checked >= 2 * 10, f"the check read only {checked} paths"
