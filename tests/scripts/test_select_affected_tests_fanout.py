# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-bocft; scripts/select_affected_tests.py
# class: A
"""Fan-out of ``scripts/select_affected_tests.py``: which test files a diff stops selecting.

Beside tests/scripts/test_select_affected_tests.py (which is at its size cap). Every test builds a tiny repo tree,
so each rule is pinned apart from today's corpus; a few read this checkout where the rule is about a real file.
"""
from __future__ import annotations

import argparse
import functools
import json
import pathlib
import shlex
import subprocess
import sys

import pytest
import yaml

import select_affected_tests as sat
from tests import _audience_manifest as am

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _write(root: pathlib.Path, rel: str, text: str = "") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _sel(repo: pathlib.Path, changed: list[str], **kw: object) -> sat.Selection:
    return sat.select(repo, changed, base=None, use_meta=False, use_docs=False, **kw)


def _scan_tokens(body: str, rel: str = "tests/test_x.py") -> list[str]:
    return [t for t in sat.extract_facts(body, rel)["tokens"] if "*" in t]


def _meta_tree(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repo whose ``meta_tests.py`` stub picks test_lint_only (only it), test_direct (also an importer) and test_always."""
    _write(tmp_path, "src/nexus/__init__.py")
    _write(tmp_path, "src/nexus/a.py", "A = 1\n")
    _write(tmp_path, "scripts/meta_tests.py", TestMetaOnlyFiles.STUB)
    _write(tmp_path, "tests/meta_surfaces.json.gz")
    _write(tmp_path, "tests/__init__.py")
    for name in ("test_lint_only", "test_always", "test_other_1", "test_other_2", "test_other_3"):
        _write(tmp_path, f"tests/{name}.py", "def test_x():\n    pass\n")
    _write(tmp_path, "tests/test_direct.py", "import nexus.a\n")
    return tmp_path


#: The committed manifest as it stands, with every entry made current or out of date (see ``_real_manifest``).
MANIFEST_STATES = ["as-is", "fresh", "stale"]


@functools.cache
def _real_manifest(state: str) -> dict:
    """This checkout's ``tests/meta_surfaces.json.gz`` in one of three states. The committed file goes stale between rebuilds
    (any edit to a test, a conftest or a helper a meta-test imports moves its hash; the staleness alarm is report mode), so a
    test that selects over it cannot assume either. ``fresh`` re-hashes every entry whose file exists on this tree and
    restamps the recipe, so each recorded read is trusted; ``stale`` gives every entry a hash this tree cannot match."""
    mt = sat._load_sibling(REPO_ROOT, "meta_tests")
    man = mt.load_manifest(REPO_ROOT / mt.MANIFEST)
    if state == "as-is":
        return man
    if state == "stale":
        return {**man, "tests": {t: {**e, "sha256": "0" * 64} for t, e in man["tests"].items()}}
    memo: dict = {}
    return {**man, "trace_version": mt.trace_version(REPO_ROOT),
            "tests": {t: {**e, "sha256": mt.surface_hash(REPO_ROOT, t, memo)} for t, e in man["tests"].items() if (REPO_ROOT / t).is_file()}}


def _pin_manifest(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """Make every ``meta_tests.select`` the selector (and ``meta_tests.py run``) makes read *state*'s manifest, not the file on disk."""
    manifest = _real_manifest(state)
    load = sat._load_sibling

    def pinned(repo: pathlib.Path, name: str):  # noqa: ANN202
        mod = load(repo, name)
        if name == "meta_tests":
            real = mod.select
            mod.select = lambda r, changed, base, **kw: real(r, changed, base, manifest=manifest, **kw)
        return mod

    monkeypatch.setattr(sat, "_load_sibling", pinned)


# ── step 2: a whole-tree extension scan belongs to the directory it scans ────────


class TestScanRoots:
    """``SRC.rglob("*.py")`` lints the files under SRC, not every ``.py`` file in the repository."""

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("from pathlib import Path\nSRC = Path(__file__).resolve().parents[1] / 'src' / 'nexus'\nlist(SRC.rglob('*.py'))\n",
             ["src/nexus/*.py"]),
            ("from pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\nSRC = ROOT / 'src' / 'nexus'\nlist(SRC.rglob('*.py'))\n",
             ["src/nexus/*.py"]),
            ("from pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\nlist((ROOT / 'src' / 'nexus').rglob('*.py'))\n",
             ["src/nexus/*.py"]),
            ("from pathlib import Path\nROOT = Path(__file__).parent.parent\nlist(ROOT.joinpath('scripts').rglob('*.py'))\n",
             ["scripts/*.py"]),
            ("from pathlib import Path\nHERE = Path(__file__).resolve().parent\nlist(HERE.rglob('*.py'))\n",
             ["tests/*.py"]),
            ("from pathlib import Path\nREL = 'src/nexus'\nROOT = Path(__file__).resolve().parents[1]\nlist((ROOT / REL).rglob('*.py'))\n",
             ["src/nexus/*.py"]),
            ("from pathlib import Path\nlist(Path('src').rglob('*.md'))\n", ["src/*.md"]),
            ("from pathlib import Path\nSRC = Path('src') / 'nexus'\nlist(SRC.glob('**/*.py'))\n", ["src/nexus/*.py"]),
            ("from pathlib import Path\ndef scan():\n    root = Path(__file__).resolve().parents[1] / 'src' / 'nexus'\n    return list(root.rglob('*.py'))\n",
             ["src/nexus/*.py"]),
            # one name assigned twice is each of its values
            ("from pathlib import Path\nR = Path('src')\nR = Path('scripts')\nlist(R.rglob('*.py'))\n",
             ["scripts/*.py", "src/*.py"]),
        ],
        ids=["constant", "two-constants", "inline", "joinpath", "own-directory", "string-constant", "flat-root", "recursive-glob",
             "function-local", "assigned-twice"],
    )
    def test_a_root_the_source_spells_out_scopes_the_pattern(self, body: str, expected: list[str]) -> None:
        assert _scan_tokens(body) == expected

    @pytest.mark.parametrize(
        "body",
        [
            "def scan(root):\n    return list(root.rglob('*.py'))\n",
            "from tests.helpers import SRC\nlist(SRC.rglob('*.py'))\n",
            "from pathlib import Path\nfor root in (Path('src'), Path('scripts')):\n    list(root.rglob('*.py'))\n",
            "from pathlib import Path\nR = Path('src')\nR = unknown()\nlist(R.rglob('*.py'))\n",
            "from pathlib import Path\nlist(Path('.').rglob('*.py'))\n",
            "from pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\nlist(ROOT.rglob('*.py'))\n",
            "from pathlib import Path\nlist(Path(__file__).resolve().parents[9].rglob('*.py'))\n",
            "import glob\nlist(glob.glob('**/*.py', recursive=True))\n",
            # a part the source does not spell out could be ``..``: the whole path is unknown (review blocker B3)
            "from pathlib import Path\nROOT = Path('src')\ndef scan(rel):\n    return list((ROOT / rel).rglob('*.py'))\n",
            "from pathlib import Path\nlist((Path('src') / '..').rglob('*.py'))\n",
            "from pathlib import Path\nlist(Path('src').joinpath('nexus', '..', '..', 'tests').rglob('*.py'))\n",
            "from pathlib import Path\nlist(Path('src/../tests').rglob('*.py'))\n",
            "from pathlib import Path\nlist((Path('src') / '../scripts').rglob('*.py'))\n",
            "from pathlib import Path\nlist(Path('/abs/src').rglob('*.py'))\n",
            # names bound where an Assign is not: an ``except ... as``, a match capture, a def, a class
            "from pathlib import Path\nR = Path('src')\ntry:\n    pass\nexcept OSError as R:\n    pass\nlist(R.rglob('*.py'))\n",
            "from pathlib import Path\nR = Path('src')\nmatch 1:\n    case [R]:\n        pass\nlist(R.rglob('*.py'))\n",
            "from pathlib import Path\nR = Path('src')\nmatch 1:\n    case {'k': 1, **R}:\n        pass\nlist(R.rglob('*.py'))\n",
            "from pathlib import Path\nR = Path('src')\nmatch 1:\n    case [1, *R]:\n        pass\nlist(R.rglob('*.py'))\n",
            "from pathlib import Path\nR = Path('src')\ndef R():\n    pass\nlist(R.rglob('*.py'))\n",
            "from pathlib import Path\nR = Path('src')\nclass R:\n    pass\nlist(R.rglob('*.py'))\n",
        ],
        ids=["parameter", "imported", "loop-variable", "one-value-unknown", "dot", "repo-root", "above-the-repo", "module-glob",
             "unknown-part", "dotdot-div", "dotdot-joinpath", "dotdot-in-string", "dotdot-in-div-string", "absolute",
             "except-as", "match-capture", "match-rest", "match-star", "def", "class"],
    )
    def test_a_root_the_source_does_not_spell_out_stays_repo_wide(self, body: str) -> None:
        assert _scan_tokens(body) in (["*.py"], ["**/*.py"])

    MIXED = (
        "from pathlib import Path\nREPO = Path(__file__).resolve().parents[1]\nCOMMANDS = REPO / 'src' / 'nexus' / 'commands'\n"
        "SCOPES = ('src', 'scripts')\nSUFFIXES = ('.py', '.sh')\n"
        "def commands():\n    return sorted(COMMANDS.rglob('*.py'))\n"
        "def callers():\n    out = []\n    for scope in SCOPES:\n        root = REPO / scope\n"
        "        out.extend(p for p in root.rglob('*') if p.suffix in SUFFIXES)\n    return out\n"
    )

    def test_a_file_with_a_walk_it_cannot_scope_keeps_its_py_scan_repo_wide(self) -> None:
        """tests/test_retired_command_callers_lint.py has one scoped walk (``COMMANDS.rglob('*.py')``) and one it cannot scope
        (``root.rglob('*')`` with a suffix filter over a loop variable): the second reads ``.py`` files anywhere, so the first
        must not narrow the file to ``src/nexus/commands``."""
        assert "*.py" in _scan_tokens(self.MIXED)
        assert "src/nexus/commands/*.py" not in _scan_tokens(self.MIXED)

    def test_the_same_scoped_walk_without_the_unscoped_one_is_still_scoped(self) -> None:
        only = self.MIXED.split("def callers")[0]
        assert _scan_tokens(only) == ["src/nexus/commands/*.py"]

    @pytest.mark.parametrize("walk", [
        "for p in os.walk(somewhere):\n    pass\n",
        "for p in somewhere.rglob('**/*'):\n    pass\n",
        "for p in Path.cwd().rglob('*'):\n    pass\n",
        "for p in somewhere.rglob(pattern):\n    pass\n",
    ])
    def test_any_walk_it_cannot_scope_unscopes_the_files_py_scans(self, walk: str) -> None:
        body = ("import os\nfrom pathlib import Path\nSRC = Path(__file__).resolve().parents[1] / 'src' / 'nexus'\n"
                "def f(somewhere, pattern):\n    return list(SRC.rglob('*.py'))\n"
                "def g(somewhere, pattern):\n    " + walk.replace("\n", "\n    ").rstrip(" ") + "\n")
        assert "*.py" in _scan_tokens(body) and "src/nexus/*.py" not in _scan_tokens(body)

    def test_an_ast_walk_is_not_a_tree_walk(self) -> None:
        """tests/daemon/test_lifecycle_gate.py scans ``SRC_ROOT.rglob('*.py')`` and walks syntax trees with ``ast.walk``."""
        body = ("import ast\nfrom pathlib import Path\nSRC = Path(__file__).resolve().parents[1] / 'src' / 'nexus'\n"
                "def f(tree):\n    return list(SRC.rglob('*.py')), [n for n in ast.walk(tree)]\n")
        assert "src/nexus/*.py" in _scan_tokens(body)

    def test_the_real_lifecycle_gate_stays_scoped_to_src_nexus(self) -> None:
        facts = sat.extract_facts((REPO_ROOT / "tests/daemon/test_lifecycle_gate.py").read_text(), "tests/daemon/test_lifecycle_gate.py")
        assert "src/nexus/*.py" in facts["tokens"] and "*.py" not in facts["tokens"]

    def test_a_walk_of_a_known_directory_for_another_extension_does_not_unscope_the_py_scan(self) -> None:
        body = ("from pathlib import Path\nSRC = Path(__file__).resolve().parents[1] / 'src' / 'nexus'\nDOCS = Path('docs')\n"
                "def f():\n    return list(SRC.rglob('*.py')), list(DOCS.rglob('*.md'))\n")
        assert "src/nexus/*.py" in _scan_tokens(body)

    def test_the_real_retired_command_callers_lint_is_selected_by_a_py_change_anywhere(self) -> None:
        """develop selected it for any changed ``.py`` file; the scoped walk alone had narrowed it to src/nexus/commands."""
        lint = "tests/test_retired_command_callers_lint.py"
        for changed in ("scripts/select_affected_tests.py", "conexus/hooks/scripts/routing/_git_target.py", "tests/e2e/lib/x.py"):
            got = sat.select(REPO_ROOT, [changed], base="HEAD", use_meta=False, use_docs=False, cap_pct=None).files
            assert lint in got, (changed, sorted(got)[:5])

    def test_a_scan_that_cannot_be_read_does_not_break_the_facts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An error while reading roots (a deep expression, any bug) leaves the scan repo-wide, never the facts unread."""
        def boom(tree: object, rel: str) -> dict[int, list[str]]:
            raise RecursionError

        monkeypatch.setattr(sat.select_scan_roots, "scan_globs", boom)
        body = "from pathlib import Path\nlist(Path('src').rglob('*.py'))\nX = 'docs/a.md'\n"
        facts = sat.extract_facts(body, "tests/test_x.py")
        assert "*.py" in facts["tokens"] and "docs/a.md" in facts["tokens"]

    def test_a_scoped_scan_token_survives_the_token_cap(self) -> None:
        """``tokens`` keeps the first 600 sorted: a file with more path literals than that must not drop its scan root."""
        lits = "\n".join(f"L{i} = 'a{i:04d}/b.md'" for i in range(700))
        body = f"from pathlib import Path\nlist(Path('zz').rglob('*.py'))\n{lits}\n"
        facts = sat.extract_facts(body, "tests/test_x.py")
        assert "zz/*.py" in facts["tokens"]
        assert len(facts["tokens"]) <= 601

    def test_a_flat_glob_is_not_a_tree_scan(self) -> None:
        body = "from pathlib import Path\nlist(Path('src').glob('*.py'))\nx = list(Path('src').rglob('*.py'))\n"
        assert _scan_tokens(body) == ["*.py", "src/*.py"]

    def test_a_pattern_constant_used_for_two_scans_is_scoped_per_call(self) -> None:
        body = (
            "from pathlib import Path\n"
            "list(Path('src').rglob('*.py'))\n"
            "def other(root):\n    return list(root.rglob('*.py'))\n"
        )
        assert _scan_tokens(body) == ["*.py", "src/*.py"]

    @pytest.fixture()
    def tree(self, tmp_path: pathlib.Path) -> pathlib.Path:
        _write(tmp_path, "src/nexus/__init__.py")
        _write(tmp_path, "src/nexus/a.py", "A = 1\n")
        _write(tmp_path, "scripts/tool.py", "T = 1\n")
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, "tests/test_scans_src.py",
               "from pathlib import Path\nSRC = Path(__file__).resolve().parents[1] / 'src' / 'nexus'\n"
               "def test_x():\n    assert list(SRC.rglob('*.py'))\n")
        _write(tmp_path, "tests/test_scans_anywhere.py",
               "def test_x(tmp_path):\n    assert list(tmp_path.rglob('*.py')) is not None\n")
        return tmp_path

    def test_a_change_outside_the_scanned_directory_does_not_select_the_scan(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["scripts/tool.py"]).files
        assert "tests/test_scans_src.py" not in got
        assert "tests/test_scans_anywhere.py" in got  # no root to read: it stays repo-wide

    def test_a_change_under_the_scanned_directory_selects_it(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["src/nexus/a.py"]).files
        assert {"tests/test_scans_src.py", "tests/test_scans_anywhere.py"} <= set(got)

    def test_a_new_file_under_a_nested_directory_selects_it(self, tree: pathlib.Path) -> None:
        _write(tree, "src/nexus/pkg/deep/b.py", "B = 1\n")
        assert "tests/test_scans_src.py" in _sel(tree, ["src/nexus/pkg/deep/b.py"]).files

    def test_a_scan_of_tests_is_selected_by_a_change_there_not_in_scripts(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_scans_tests.py",
               "from pathlib import Path\nHERE = Path(__file__).resolve().parent\n"
               "def test_x():\n    assert list(HERE.rglob('*.py'))\n")
        _write(tree, "tests/helpers.py", "H = 1\n")
        assert "tests/test_scans_tests.py" in _sel(tree, ["tests/helpers.py"]).files
        assert "tests/test_scans_tests.py" not in _sel(tree, ["scripts/tool.py"]).files

    def test_the_index_cache_is_not_shared_with_the_repo_wide_reading(self, tree: pathlib.Path) -> None:
        sat.build_index(tree)
        assert sat.CACHE_VERSION >= 19
        assert "src/nexus/*.py" in sat.build_index(tree).files["tests/test_scans_src.py"]["tokens"]

    def test_the_real_tree_scopes_most_of_the_scans(self) -> None:
        """Measured on this checkout: the repo-wide readings are the minority once the roots are read."""
        idx = sat.build_index(REPO_ROOT, use_cache=False)
        scoped = {f for f, facts in idx.files.items() if facts.get("scan_globs")}
        bare = {f for f, facts in idx.files.items() if f.startswith("tests/") and any(t in ("*.py", "**/*.py") for t in facts["tokens"])}
        # 35 scoped and 104 repo-wide at the last count: a file with a walk it cannot scope stays repo-wide
        assert len(scoped) >= 30, sorted(scoped)
        assert len(bare) < len(scoped) + 80, (len(bare), len(scoped))


# ── step 3: a file selected only by the meta-tests rule leaves the pytest list ───


class TestMetaOnlyFiles:
    """A lint or census file that only ``scripts/meta_tests.py`` picked is run by ``meta_tests.py run``, and by develop CI;
    it is not in the list a hand ``pytest`` run takes (a lint-marked test is deselected there anyway)."""

    STUB = (
        "class _Sel:\n"
        "    def __init__(self, selected, always):\n"
        "        self.selected, self.always, self.java = selected, always, {}\n"
        "def select(repo, changed, base):\n"
        "    return _Sel({'tests/test_lint_only.py': 'scans src/nexus', 'tests/test_direct.py': 'scans src/nexus'},\n"
        "                {'tests/test_always.py': 'incomplete trace'})\n"
        "def java_command(ms):\n    return None\n"
    )

    @pytest.fixture()
    def tree(self, tmp_path: pathlib.Path) -> pathlib.Path:
        return _meta_tree(tmp_path)

    @staticmethod
    def _sel(repo: pathlib.Path, **kw: object) -> sat.Selection:
        return sat.select(repo, ["src/nexus/a.py"], base="origin/develop", use_docs=False, **kw)

    def test_a_file_only_the_meta_rule_picked_is_not_in_the_list(self, tree: pathlib.Path) -> None:
        got = self._sel(tree)
        assert "tests/test_lint_only.py" not in got.files
        assert "tests/test_lint_only.py" in got.meta_run

    def test_a_file_another_rule_also_picked_stays(self, tree: pathlib.Path) -> None:
        got = self._sel(tree)
        assert "tests/test_direct.py" in got.files
        assert "tests/test_direct.py" not in got.meta_run
        assert any(w.startswith("meta-test:") for w in got.files["tests/test_direct.py"])

    def test_the_files_that_run_whatever_the_diff_are_not_listed_either(self, tree: pathlib.Path) -> None:
        got = self._sel(tree)
        assert "tests/test_always.py" not in got.files
        assert "tests/test_always.py" in got.meta_always

    def test_the_note_names_the_command_that_runs_them(self, tree: pathlib.Path) -> None:
        notes = "\n".join(self._sel(tree).notes)
        assert "scripts/meta_tests.py run --base origin/develop" in notes
        assert "1 meta-test file(s) selected only by the lint/census rule" in notes

    def test_the_flag_lists_them_again(self, tree: pathlib.Path) -> None:
        got = self._sel(tree, include_always=True)
        assert {"tests/test_lint_only.py", "tests/test_always.py"} <= set(got.files)
        assert not got.meta_run

    def test_the_cap_still_judges_the_size_with_them_in(self, tree: pathlib.Path) -> None:
        """Leaving them out of the list must not move a selection under the cap: 2 of 6 test files is 33% with the meta-only
        file counted and 1 of 6 (17%) without it."""
        got = self._sel(tree, cap_pct=30)
        assert got.capped, got.files
        assert "tests/test_lint_only.py" not in got.files

    @pytest.mark.parametrize("state", MANIFEST_STATES)
    def test_meta_tests_run_runs_every_file_the_list_dropped(self, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
        """The pin: dropping a file from the hand run must not drop it everywhere. Drive ``meta_tests.py run`` itself
        (its pytest runner stubbed) over the same diff and read the files it hands to pytest. Over a fresh manifest the
        list drops the files only the meta rule picked; over a stale one it drops nothing of that kind, because every stale
        entry falls to run-all and is reported. Either way each file the list left out is in ``meta_tests.py run``'s argv."""
        _pin_manifest(monkeypatch, state)
        mt = sat._load_sibling(REPO_ROOT, "meta_tests")
        changed = ["src/nexus/catalog/tumbler.py"]
        got = sat.select(REPO_ROOT, changed, base="HEAD", use_docs=False)
        left_out = {**got.meta_run, **got.meta_always}
        assert left_out, "the diff leaves no meta-test file to meta_tests.py run: the rule is not exercised"
        if state == "fresh":
            assert got.meta_run, "a fresh manifest picks no meta-only file for a src change: the rule is not exercised"
        if state == "stale":
            assert not got.meta_run
            assert set(mt.python_meta_tests(REPO_ROOT)) <= set(got.meta_always), "a stale entry must fall to run-all"
        ran: list[list[str]] = []
        monkeypatch.setattr(mt, "changed_paths", lambda repo, base: changed)
        monkeypatch.setattr(mt, "_run_streaming", lambda argv, repo, env: (ran.append(argv), (0, set()))[1])
        assert mt.cmd_run(argparse.Namespace(repo=str(REPO_ROOT), base="HEAD", pytest_args=[])) == 0
        assert len(ran) == 1
        argv = ran[0]
        assert "(lint or census) and not class_a" in " ".join(argv), argv
        assert set(left_out) <= set(argv), sorted(set(left_out) - set(argv))

    @staticmethod
    def _lint_job() -> tuple[dict, list[str]]:
        doc = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
        job = doc["jobs"]["test-lint"]
        step = next(st for st in job["steps"] if 'pytest -m "lint' in st.get("run", ""))
        joined = step["run"].replace("\\\n", " ").replace("${{ matrix.group }}", "1")  # a backslash-continued command is one command
        line = next(ln for ln in joined.splitlines() if "pytest" in ln and '-m "lint' in ln)
        return job, shlex.split(line.split("|", 1)[0])

    def test_the_lint_job_runs_every_lint_test_with_no_path_or_filter(self) -> None:
        """Where a dropped lint file still runs on develop. The command is read whole (its continuation lines joined) and
        every argument is an option the job is known to use: a path, ``-k``, ``--deselect`` or ``--ignore`` fails it."""
        _, argv = self._lint_job()
        value_options = {"-m", "-n", "--splits", "--group", "--splitting-algorithm"}
        flags = {"-q", "--durations=20"}
        i = argv.index("pytest") + 1
        marks = None
        while i < len(argv):
            tok = argv[i]
            if tok in value_options:
                if tok == "-m":
                    marks = argv[i + 1]
                i += 2
            elif tok in flags:
                i += 1
            else:
                pytest.fail(f"the lint job's pytest takes an argument this pin does not know: {tok!r} in {argv}")
        assert marks == "lint and not class_a", argv

    def test_the_lint_job_and_the_shards_skip_a_code_false_push(self) -> None:
        """Why a docs-only diff keeps its meta-only files in the list: both jobs wait on ``changes.outputs.code``."""
        doc = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
        for name in ("test-lint", "test"):
            assert "needs.changes.outputs.code == 'true'" in str(doc["jobs"][name].get("if", "")), name

    def test_census_tests_ride_the_default_loop_and_lint_tests_do_not(self) -> None:
        addopts = next(ln for ln in (REPO_ROOT / "pyproject.toml").read_text().splitlines() if ln.startswith("addopts"))
        assert "not lint" in addopts and "census" not in addopts, addopts


class TestDocsOnlyDiff:
    """A diff develop CI reads as docs-only (``code=false``) runs neither the lint job nor the shards, so the meta-only files
    stay in the list there (review blocker B2)."""

    PATHS = [
        ["docs/rdr/AGENTS.md"], ["docs/a.md", "README.md"], ["README.md"], ["CHANGELOG.md"], ["LICENSE"], ["LICENSING.md"],
        ["web/index.html"], ["web/install.sh"], ["web/install.ps1"], ["conexus/CHANGELOG.md"], ["changelog/unreleased/x.md"],
        ["changelog/unreleased/sub/x.md"], ["changelog/unreleased/x.txt"], ["CHANGELOG.d/evil.py"], ["LICENSE-vendor/x.py"],
        ["src/nexus/a.py"], ["docs/a.md", "src/nexus/a.py"], ["foo.txt"], ["scripts/x.sh"], ["docs/x/y/z.md"],
    ]

    @staticmethod
    def _shell_arms() -> str:
        doc = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
        step = next(st for st in doc["jobs"]["changes"]["steps"] if st.get("name", "").startswith("Compute the doc-only predicate"))
        run = step["run"]
        return run[run.index("docs_only=true\n"):run.index('done <<< "$CHANGED_FILES"') + len('done <<< "$CHANGED_FILES"')]

    @pytest.mark.parametrize("changed", PATHS, ids=["+".join(p) for p in PATHS])
    def test_the_python_reading_agrees_with_the_ci_step(self, changed: list[str]) -> None:
        out = subprocess.run(["bash", "-c", self._shell_arms() + '\necho "$docs_only"'], capture_output=True, text=True, check=True,
                             env={"CHANGED_FILES": "\n".join(changed), "PATH": "/usr/bin:/bin"})
        assert (out.stdout.strip() == "true") is sat.ci_docs_only(changed), changed

    def test_an_empty_diff_is_not_docs_only(self) -> None:
        assert sat.ci_docs_only([]) is False

    @pytest.fixture()
    def tree(self, tmp_path: pathlib.Path) -> pathlib.Path:
        return _meta_tree(tmp_path)

    def test_a_docs_only_diff_keeps_the_meta_only_files_in_the_list(self, tree: pathlib.Path) -> None:
        got = sat.select(tree, ["docs/a.md"], base="origin/develop", use_docs=False)
        assert "tests/test_lint_only.py" in got.files
        assert not got.meta_run
        note = "\n".join(got.notes)
        assert "docs-only diff" in note and "scripts/meta_tests.py run --base origin/develop" in note

    def test_a_diff_with_code_in_it_still_drops_them(self, tree: pathlib.Path) -> None:
        got = sat.select(tree, ["docs/a.md", "src/nexus/a.py"], base="origin/develop", use_docs=False)
        assert "tests/test_lint_only.py" not in got.files and "tests/test_lint_only.py" in got.meta_run

    @pytest.mark.parametrize("state", MANIFEST_STATES)
    def test_the_real_tree_keeps_what_a_docs_diff_would_have_lost(self, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
        """docs/rdr/AGENTS.md: nothing meta-only is dropped, whatever the manifest's age. Over a fresh manifest the census tests
        that read the file are in the list; over a stale one they fall to run-all and are reported, and none is in the list."""
        _pin_manifest(monkeypatch, state)
        got = sat.select(REPO_ROOT, ["docs/rdr/AGENTS.md"], base="HEAD", use_docs=False)
        assert not got.meta_run
        only = [f for f, why in got.files.items() if all(w.startswith("meta-test: ") for w in why)]
        if state == "fresh":
            assert only, "a fresh manifest picks no meta-only file for the diff: the rule is not exercised"
        if state == "stale":
            assert not only
        assert only or got.meta_always, "the meta rule neither listed a file nor reported one that runs whatever the diff"


# ── step 4: the docs readers wake for docs/, not for a changelog fragment ────────


class TestDocsTriggers:
    """The docs-reader selector lists the tests that read ``docs/``. A changelog fragment is not under ``docs/``: the tests
    that read ``changelog/`` are found by the file-read rule, like any other reader of a changed path."""

    FRAGMENT = "changelog/unreleased/select-fanout.md"

    def test_the_docs_trigger_is_the_docs_tree_only(self) -> None:
        assert sat.DOCS_TRIGGERS == ("docs/",)
        assert "README.md" in sat.DOCS_FILES and "CHANGELOG.md" in sat.DOCS_FILES

    def test_a_fragment_alone_selects_no_docs_reader(self) -> None:
        got = sat.select(REPO_ROOT, [self.FRAGMENT], base="HEAD", use_meta=False)
        assert not [f for f, why in got.files.items() if any("docs reader" in w for w in why)], sorted(got.files)

    def test_a_docs_path_still_selects_them(self) -> None:
        got = sat.select(REPO_ROOT, ["docs/rdr/AGENTS.md"], base="HEAD", use_meta=False)
        assert len([f for f, why in got.files.items() if any("docs reader" in w for w in why)]) >= 20

    def test_the_root_changelog_still_selects_them(self) -> None:
        got = sat.select(REPO_ROOT, ["CHANGELOG.md"], base="HEAD", use_meta=False)
        assert any("docs reader" in w for why in got.files.values() for w in why)

    def test_a_real_changelog_reader_is_still_selected_through_the_file_read_rule(self) -> None:
        """tests/scripts/test_changelog_fold.py checks the fragments under changelog/unreleased/ by path."""
        got = sat.select(REPO_ROOT, [self.FRAGMENT], base="HEAD", use_meta=False, cap_pct=None)
        reader = "tests/scripts/test_changelog_fold.py"
        assert reader in got.files, sorted(got.files)
        assert any(w.startswith('names "changelog/unreleased/"') for w in got.files[reader]), got.files[reader]

    @pytest.mark.parametrize("cap", [None, 1.0], ids=["full", "capped"])
    def test_the_importers_of_the_helper_that_reads_every_fragment_are_selected(self, cap: float | None) -> None:
        """tests/_changelog.py reads changelog/unreleased/*.md; the doc-pin tests that import it assert on a fragment's
        text, and only the changelog docs trigger found them before step 4 (review blocker B1)."""
        got = sat.select(REPO_ROOT, [self.FRAGMENT], base="HEAD", use_meta=False, cap_pct=cap)
        for reader in ("tests/test_rdr232_question_source_review.py", "tests/test_rdr232_request_coverage.py"):
            assert reader in got.files, (reader, sorted(got.files)[:20])
            assert any("tests/_changelog.py" in w or "changelog/unreleased" in w for w in got.files[reader]), got.files[reader]

    def test_a_helper_that_reads_a_fragment_directory_seeds_its_importers_but_one_that_scans_docs_does_not(self, tmp_path: pathlib.Path) -> None:
        _write(tmp_path, "changelog/unreleased/x.md", "### Fixed\n")
        _write(tmp_path, "docs/a.md", "a\n")
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, "tests/_frags.py",
               "from pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\nFRAG = ROOT / 'changelog' / 'unreleased'\n")
        _write(tmp_path, "tests/_docs_helper.py",
               "from pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\nD = ROOT / 'docs' / 'rdr'\n")
        _write(tmp_path, "tests/test_uses_frags.py", "from tests._frags import FRAG\n")
        _write(tmp_path, "tests/test_uses_docs_helper.py", "from tests._docs_helper import D\n")
        assert "tests/test_uses_frags.py" in _sel(tmp_path, ["changelog/unreleased/x.md"]).files
        assert "tests/test_uses_docs_helper.py" not in _sel(tmp_path, ["docs/rdr/a.md"]).files

    def test_a_scripts_module_that_names_the_fragment_directory_does_not_seed_its_fan_in(self, tmp_path: pathlib.Path) -> None:
        """A fragment change went from 79 to 725 files when ``scripts/push_check_gate.py`` (which names the directory) seeded the
        importers of a module half the suite imports; only a ``tests/`` helper reads fragments for its tests."""
        _write(tmp_path, "changelog/unreleased/x.md", "### Fixed\n")
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, "scripts/gate.py", "PATHS = ('changelog/unreleased/',)\n")
        _write(tmp_path, "tests/test_uses_gate.py", "import gate\n")
        _write(tmp_path, "tests/test_other.py", "def test_x():\n    pass\n")
        got = _sel(tmp_path, ["changelog/unreleased/x.md"])
        assert "tests/test_uses_gate.py" not in got.files, sorted(got.files)

    def test_a_fixture_reader_of_the_fragment_directory_is_selected_the_same_way(self, tmp_path: pathlib.Path) -> None:
        _write(tmp_path, "changelog/unreleased/x.md", "### Fixed\n")
        _write(tmp_path, "tests/test_reads_fragments.py",
               "from pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\n"
               "def test_x():\n    assert list((ROOT / 'changelog' / 'unreleased').iterdir())\n")
        assert "tests/test_reads_fragments.py" in _sel(tmp_path, ["changelog/unreleased/x.md"]).files


# ── step 5: a scan of src/nexus is in the capped tier too ────────────────────────


class TestSrcScansInTheCappedTier:
    """A src change blows the closure past the cap and prints the direct tier, which dropped every lint that globs a
    directory. The scans rooted in ``src/`` are what such a change breaks (a new ``lock_fd`` the flock allowlist does not
    know), so they stay in the direct tier."""

    GATE = "tests/daemon/test_lifecycle_gate.py"

    @pytest.fixture()
    def repo(self, tmp_path: pathlib.Path) -> pathlib.Path:
        return self.make_repo(tmp_path)

    @staticmethod
    def make_repo(tmp_path: pathlib.Path) -> pathlib.Path:
        def git(*a: str) -> None:
            subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)

        _write(tmp_path, "src/nexus/__init__.py")
        _write(tmp_path, "src/nexus/codex_wake.py", "def wake():\n    pass\n")
        _write(tmp_path, "src/nexus/other.py", "X = 1\n")
        _write(tmp_path, "scripts/tool.py", "T = 1\n")
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, "tests/daemon/__init__.py")
        _write(tmp_path, TestSrcScansInTheCappedTier.GATE,
               "from pathlib import Path\nSRC_ROOT = Path(__file__).resolve().parents[2] / 'src' / 'nexus'\n"
               "def test_flock_users_are_allowed():\n    assert all('lock_fd' not in p.read_text() for p in SRC_ROOT.rglob('*.py'))\n")
        _write(tmp_path, "tests/test_scans_scripts.py",
               "from pathlib import Path\nS = Path(__file__).resolve().parents[1] / 'scripts'\n"
               "def test_x():\n    assert list(S.rglob('*.py'))\n")
        _write(tmp_path, "tests/test_scans_anywhere.py", "def test_x(tmp_path):\n    assert list(tmp_path.rglob('*.py')) is not None\n")
        _write(tmp_path, "tests/test_imports_wake.py", "import nexus.codex_wake\n")
        for i in range(6):
            _write(tmp_path, f"tests/test_filler_{i}.py", "def test_x():\n    pass\n")
        git("init", "-q")
        git("add", "-A")
        git("commit", "-qm", "base")
        _write(tmp_path, "src/nexus/codex_wake.py", "import fcntl\n\ndef wake(fd):\n    fcntl.flock(fd, 1)\n    lock_fd = fd\n")
        git("commit", "-qam", "adds lock_fd")
        return tmp_path

    def test_the_flock_diff_selects_the_gate_in_the_capped_tier(self, repo: pathlib.Path) -> None:
        changed = sat.changed_from_range(repo, "HEAD~1..HEAD")
        assert changed == ["src/nexus/codex_wake.py"]
        got = sat.select(repo, changed, base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert got.capped
        assert self.GATE in got.files, sorted(got.files)
        assert any('"src/nexus/*.py"' in w for w in got.files[self.GATE]), got.files[self.GATE]

    def test_a_change_outside_src_does_not_bring_the_scan_into_the_direct_tier(self, repo: pathlib.Path) -> None:
        got = sat.select(repo, ["src/nexus/codex_wake.py", "scripts/tool.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert self.GATE in got.files  # src/nexus/codex_wake.py is still in the diff
        only = sat.select(repo, ["scripts/tool.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert self.GATE not in only.files

class TestStep5LeavesTheCappedTierNarrow:
    """Guards, not drivers: these held before step 5 and must hold after it. Step 5 added the src-rooted scans to the capped
    tier; these pin what it must not add with them (repo-wide scans, scans rooted outside ``src/``, hand-written globs) and
    that the uncapped selection is as it was."""

    GATE = TestSrcScansInTheCappedTier.GATE

    @pytest.fixture()
    def repo(self, tmp_path: pathlib.Path) -> pathlib.Path:
        return TestSrcScansInTheCappedTier.make_repo(tmp_path)

    def test_the_other_wide_readers_stay_out_of_the_capped_tier(self, repo: pathlib.Path) -> None:
        got = sat.select(repo, ["src/nexus/codex_wake.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert got.capped
        assert "tests/test_scans_anywhere.py" not in got.files  # repo-wide: no root to read
        assert "tests/test_scans_scripts.py" not in got.files  # rooted outside src/
        assert "tests/test_imports_wake.py" in got.files  # the direct importer, as before

    def test_the_uncapped_selection_is_unchanged(self, repo: pathlib.Path) -> None:
        got = sat.select(repo, ["src/nexus/codex_wake.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=None)
        assert {self.GATE, "tests/test_scans_anywhere.py", "tests/test_imports_wake.py"} <= set(got.files)
        assert "tests/test_scans_scripts.py" not in got.files

    def test_a_hand_written_src_glob_is_not_a_scan_of_the_tree(self, repo: pathlib.Path) -> None:
        """Only a pattern read from an rglob root counts: a literal glob names its files, and is a wide read as before."""
        _write(repo, "tests/test_names_glob.py", "from pathlib import Path\nL = list(Path('.').glob('src/nexus/*.py'))\n")
        got = sat.select(repo, ["src/nexus/codex_wake.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert "tests/test_names_glob.py" not in got.files

# ── step 6: the estimate counts tests with no recorded time, and reads wall time from CI's fit ─────


class TestEstimate:
    """``estimate`` gave recorded seconds over the tests that have a recorded time, divided by 8. A test missing from
    ``.test_durations.json`` counted zero, and eight workers is not what a run gets."""

    @pytest.fixture()
    def tree(self, tmp_path: pathlib.Path) -> pathlib.Path:
        _write(tmp_path, "tests/__init__.py")
        # test_a: one recorded test, one missing, one method missing in a class
        _write(tmp_path, "tests/test_a.py",
               "def test_one():\n    pass\n\ndef test_two():\n    pass\n\ndef helper():\n    pass\n\n"
               "class TestC:\n    def test_m(self):\n        pass\n\n    def test_n(self):\n        pass\n")
        # test_new: not in the durations file at all
        _write(tmp_path, "tests/test_new.py", "import pytest\n\n@pytest.mark.parametrize('x', [1, 2, 3])\ndef test_p(x):\n    pass\n\n"
               "async def test_q():\n    pass\n")
        _write(tmp_path, "tests/test_b.py", "def test_x():\n    pass\n")
        durations = {
            "tests/test_a.py::test_one": 4.0,
            "tests/test_a.py::TestC::test_m[a-b]": 2.0,
            "tests/test_b.py::test_x": 6.0,
        }
        _write(tmp_path, ".test_durations.json", json.dumps(durations))
        return tmp_path

    def test_a_test_with_no_recorded_time_counts_at_the_suite_mean(self, tree: pathlib.Path) -> None:
        est = sat.estimate(tree, ["tests/test_a.py"], everything=False)
        assert est["tests"] == 2  # recorded: test_one and TestC::test_m[a-b]
        assert est["serial_s"] == 6.0
        assert est["missing"] == 2  # test_two and TestC::test_n; ``helper`` is not a test
        assert est["mean_s"] == 4.0  # (4 + 2 + 6) / 3 recorded tests
        assert est["total_s"] == 6.0 + 2 * 4.0

    def test_a_file_absent_from_the_durations_file_counts_its_test_functions_once_each(self, tree: pathlib.Path) -> None:
        est = sat.estimate(tree, ["tests/test_new.py"], everything=False)
        assert est["tests"] == 0 and est["serial_s"] == 0.0
        assert est["missing"] == 2  # test_p once, a parametrized test's expansion is unknown; test_q
        assert est["total_s"] == 2 * 4.0

    @pytest.mark.parametrize(
        "body",
        [
            "import pytest\n\n@pytest.mark.integration\ndef test_a():\n    pass\n",
            "import pytest\n\n@pytest.mark.lint\ndef test_a():\n    pass\n",
            "import pytest\n\n@pytest.mark.slow\nclass TestC:\n    def test_a(self):\n        pass\n",
            "import pytest\n\npytestmark = pytest.mark.lint\n\ndef test_a():\n    pass\n",
            "import pytest\n\npytestmark = [pytest.mark.integration, pytest.mark.slow]\n\ndef test_a():\n    pass\n",
        ],
        ids=["integration", "lint", "slow-class", "module-lint", "module-list"],
    )
    def test_a_test_pytest_deselects_by_default_is_not_counted(self, tree: pathlib.Path, body: str) -> None:
        """Their times are never recorded (CI's shards deselect them) and the printed command does not run them."""
        _write(tree, "tests/test_marked.py", body)
        assert sat.estimate(tree, ["tests/test_marked.py"], everything=False)["missing"] == 0

    def test_a_mark_that_is_not_deselected_still_counts(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_marked.py", "import pytest\n\n@pytest.mark.census\ndef test_a():\n    pass\n")
        assert sat.estimate(tree, ["tests/test_marked.py"], everything=False)["missing"] == 1

    def test_a_parameter_id_is_not_a_missing_test(self, tree: pathlib.Path) -> None:
        # TestC::test_m is recorded as TestC::test_m[a-b]: the function is known, so it is not missing
        est = sat.estimate(tree, ["tests/test_a.py"], everything=False)
        assert est["missing"] == 2

    def test_wall_time_is_between_serial_over_eight_and_serial(self, tmp_path: pathlib.Path) -> None:
        """Behaviour of the fit, not its constants: a fixed start-up cost plus a share of the serial time, so a big selection
        is far under its serial time and well over the old serial-over-eight, and doubling it less than doubles the wall."""
        def wall(n: int) -> tuple[float, float]:
            root = tmp_path / f"n{n}"
            _write(root, ".test_durations.json", json.dumps({f"tests/test_big.py::test_{i}": 2.0 for i in range(n)}))
            _write(root, "tests/test_big.py", "\n".join(f"def test_{i}():\n    pass\n" for i in range(n)))
            est = sat.estimate(root, ["tests/test_big.py"], everything=False)
            return est["wall_min"], est["serial_s"] / 60

        small_wall, small_serial = wall(300)  # 10 min serial
        big_wall, big_serial = wall(600)  # 20 min serial
        assert big_serial / 8 < big_wall < big_serial
        assert small_wall < big_wall < 2 * small_wall

    def test_everything_reads_the_whole_recorded_suite(self, tree: pathlib.Path) -> None:
        est = sat.estimate(tree, ["tests"], everything=True)
        assert est["tests"] == 3 and est["serial_s"] == 12.0 and est["missing"] == 0

    def test_no_durations_file_gives_no_estimate(self, tmp_path: pathlib.Path) -> None:
        assert sat.estimate(tmp_path, ["tests/test_a.py"], everything=False) == {}

    def test_the_command_line_prints_the_missing_tests_and_the_ci_wall_time(self, tree: pathlib.Path) -> None:
        out = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/select_affected_tests.py"), "--repo", str(tree), "--no-meta", "--no-docs",
             "--no-cache", "--full-closure", "tests/test_a.py"],
            capture_output=True, text=True, check=True,
        )
        line = next(ln for ln in out.stderr.splitlines() if "recorded" in ln and "test(s)" in ln)
        assert "2 recorded" in line and "2 with no recorded time" in line and "CI" in line and "workers" not in line, line
        # a lower bound, with the measured multiplier and who measured it (pyrrho's two lab-remote runs, not the replay)
        assert "lower bound" in line and "3 measured lab runs (n=3) took 2.1-4.2x this" in line, line

    def test_the_worker_flag_is_still_accepted(self, tree: pathlib.Path) -> None:
        out = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/select_affected_tests.py"), "--repo", str(tree), "--no-meta", "--no-docs",
             "--no-cache", "--workers", "4", "tests/test_a.py"],
            capture_output=True, text=True, check=True,
        )
        assert "workers" not in out.stderr


# ── a manifest read by a checker: a change to a path the manifest names selects the checker's tests ──────


class TestManifestReaders:
    """``tests/test_plugin_audience_lint.py`` loads ``tests/plugin-audience.yaml`` and reads every module file and constant it
    names through ``tests/_audience_manifest.py``: no import and no path literal in the test reaches a hook module, so a change to
    ``conexus/hooks/scripts/routing/_git_target.py`` went red at 3ce55ad157 with nothing selecting it."""

    MANIFEST = "tests/plugin-audience.yaml"

    @pytest.fixture()
    def tree(self, tmp_path: pathlib.Path) -> pathlib.Path:
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, self.MANIFEST,
               "modules:\n  hooks/scripts/a.py:\n    wrapper: none\n  nexus.hooks.b:\n    wrapper: none\n"
               "constants:\n- id: hooks/scripts/routing/c.py:TEXT\n")
        _write(tmp_path, "tests/_audience_manifest.py", "def load():\n    return 1\n")
        _write(tmp_path, "tests/test_audit.py", "from tests import _audience_manifest as am\n\ndef test_x():\n    assert am.load()\n")
        _write(tmp_path, "tests/test_unrelated.py", "def test_x():\n    pass\n")
        _write(tmp_path, "conexus/hooks/scripts/a.py", "A = 'text'\n")
        _write(tmp_path, "conexus/hooks/scripts/routing/c.py", "TEXT = 'x'\n")
        _write(tmp_path, "conexus/hooks/scripts/z.py", "Z = 1\n")
        _write(tmp_path, "src/nexus/hooks/b.py", "B = 1\n")
        _write(tmp_path, "conexus/hooks/hooks.json", "{}\n")
        return tmp_path

    @pytest.mark.parametrize("changed", [
        "conexus/hooks/scripts/a.py", "conexus/hooks/scripts/routing/c.py", "src/nexus/hooks/b.py", "conexus/hooks/hooks.json",
    ])
    @pytest.mark.parametrize("cap", [None, 1.0], ids=["full", "capped"])
    def test_a_path_the_manifest_names_selects_the_checker_in_both_tiers(self, tree: pathlib.Path, changed: str, cap: float | None) -> None:
        got = _sel(tree, [changed], cap_pct=cap)
        assert "tests/test_audit.py" in got.files, sorted(got.files)
        assert "tests/test_unrelated.py" not in got.files

    @pytest.mark.parametrize("changed", [
        "conexus/hooks/scripts/z.py", "conexus/hooks/scripts/routing/_new_module.py", "src/nexus/hooks/new_hook.py",
        "conexus/hooks/scripts/routing/rows.yaml", "src/nexus/session_start_guidance.py", "src/nexus/codex_doctor.py",
    ])
    @pytest.mark.parametrize("cap", [None, 1.0], ids=["full", "capped"])
    def test_a_new_file_or_constant_under_what_the_checker_scans_selects_it_before_the_manifest_lists_it(
        self, tree: pathlib.Path, changed: str, cap: float | None
    ) -> None:
        """a378f091fa: a constant added to a hook module the manifest did not classify yet went red on develop."""
        _write(tree, changed, "NEW_CONSTANT = 'text'\n")
        assert "tests/test_audit.py" in _sel(tree, [changed], cap_pct=cap).files

    @pytest.mark.parametrize("changed", ["scripts/x.py", "src/nexus/other.py", "conexus/skills/s.md", "tests/test_unrelated.py"])
    def test_a_path_the_checker_does_not_scan_selects_nothing_through_it(self, tree: pathlib.Path, changed: str) -> None:
        _write(tree, changed, "X = 1\n")
        assert "tests/test_audit.py" not in _sel(tree, [changed]).files

    def test_the_scanned_set_covers_what_the_checker_scans(self) -> None:
        """MANIFEST_READERS copies the checker's scan set by hand: a directory or module added to ``HOOK_DIRS`` or ``EXTRA_MODULES``
        without a matching entry would leave a hook file the lint walks unable to select it."""
        (manifest, checker, scanned), = sat.MANIFEST_READERS
        assert manifest == "tests/plugin-audience.yaml" and checker == "tests._audience_manifest"
        for d in am.HOOK_DIRS:
            assert sat.census_covers(scanned, d + "/new_module.py"), d
        for m in am.EXTRA_MODULES:
            assert sat.census_covers(scanned, m), m
        assert sat.census_covers(scanned, "conexus/hooks/hooks.json")  # tests/_audience_rules.py walks conexus/hooks whole

    def test_the_real_tree_selects_the_audience_lint_for_the_3ce55ad157_diff(self) -> None:
        changed = ["conexus/hooks/scripts/routing/_git_target.py", "conexus/hooks/scripts/routing/_git_target_tables.py"]
        for cap in (None, 1.0):
            got = sat.select(REPO_ROOT, changed, base="HEAD", use_meta=False, use_docs=False, cap_pct=cap)
            assert "tests/test_plugin_audience_lint.py" in got.files, (cap, sorted(got.files)[:10])

    def test_the_real_tree_selects_the_audience_lint_for_an_unclassified_constant_in_a_hook_module(self) -> None:
        """a378f091fa^..a378f091fa went red on test_plugin_audience_lint: the hook module gained a constant the manifest did not
        list, and the manifest was not among the changed paths. A path under the scanned hook directory must select it alone."""
        for cap in (None, 1.0):
            got = sat.select(REPO_ROOT, ["conexus/hooks/scripts/routing/_git_target_tables.py"], base="HEAD", use_meta=False,
                             use_docs=False, cap_pct=cap)
            assert "tests/test_plugin_audience_lint.py" in got.files, cap


# ── step 7: the wide readers are left to develop CI under the cap too ────────────


class TestWideReadersUnderTheCap:
    """A test that names a changed path only by a directory or a glob (a lint over the tree) was kept when the closure was under
    the cap and dropped over it, so a small docs or scripts diff selected more than a src diff did (5264eb0f1e: 292 to 898
    files). The direct tier's rule now holds under the cap too; ``--full-closure`` (no cap) still prints them."""

    @pytest.fixture()
    def tree(self, tmp_path: pathlib.Path) -> pathlib.Path:
        _write(tmp_path, "src/nexus/__init__.py")
        _write(tmp_path, "src/nexus/a.py", "A = 1\n")
        _write(tmp_path, "conf/x.toml", "x = 1\n")
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, "tests/test_globs.py", "import pathlib\nL = list(pathlib.Path('.').glob('conf/*.toml'))\n")
        _write(tmp_path, "tests/test_dir.py", "import pathlib\nL = list(pathlib.Path('.').joinpath('scripts').rglob('x'))\nN = 'conf/'\n")
        _write(tmp_path, "tests/test_names.py", "import pathlib\nP = pathlib.Path('conf/x.toml')\n")
        _write(tmp_path, "tests/test_direct.py", "import nexus.a\n")
        for i in range(6):
            _write(tmp_path, f"tests/test_filler_{i}.py", "def test_x():\n    pass\n")
        return tmp_path

    def test_under_the_cap_a_glob_reader_is_left_to_ci_and_a_named_reader_stays(self, tree: pathlib.Path) -> None:
        got = _sel(tree, ["conf/x.toml"], cap_pct=100)
        assert got.capped is None
        assert "tests/test_names.py" in got.files
        assert "tests/test_globs.py" not in got.files
        assert any("left to develop CI" in n for n in got.notes), got.notes

    def test_the_cutoff_still_counts_them_so_a_selection_never_grows_into_a_bigger_one(self, tree: pathlib.Path) -> None:
        """xmqr2 (a service/ change) went from 102 to 711 files when the glob readers left the size the cutoff judges: the
        closure fell under 30% and the whole engine-booting set printed. The cap decision is the old one; only the list shrinks."""
        for i in range(12):
            _write(tree, f"tests/test_many_globs_{i}.py", "import pathlib\nL = list(pathlib.Path('.').glob('conf/*.toml'))\n")
        got = _sel(tree, ["conf/x.toml"], cap_pct=40)
        assert got.capped, "the glob readers count toward the size, as before"
        assert "tests/test_names.py" in got.files and "tests/test_many_globs_0.py" not in got.files

    def test_the_full_closure_still_prints_them(self, tree: pathlib.Path) -> None:
        assert "tests/test_globs.py" in _sel(tree, ["conf/x.toml"], cap_pct=None).files

    def test_a_small_non_src_diff_selects_no_more_than_the_same_diff_over_the_cap(self, tree: pathlib.Path) -> None:
        under = set(_sel(tree, ["conf/x.toml"], cap_pct=100).files)
        over = set(_sel(tree, ["conf/x.toml"], cap_pct=1).files)
        assert under == over

    def test_the_importers_still_come_through_the_closure_under_the_cap(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_deep.py", "import tests.test_direct\n")
        got = _sel(tree, ["src/nexus/a.py"], cap_pct=100)
        assert got.capped is None
        assert "tests/test_direct.py" in got.files

    def test_the_src_scans_and_the_manifest_readers_stay_under_the_cap(self, tree: pathlib.Path) -> None:
        _write(tree, "tests/test_scan_src.py",
               "from pathlib import Path\nSRC = Path(__file__).resolve().parents[1] / 'src' / 'nexus'\n"
               "def test_x():\n    assert list(SRC.rglob('*.py'))\n")
        _write(tree, "tests/plugin-audience.yaml", "modules:\n  hooks/scripts/a.py:\n    wrapper: none\n")
        _write(tree, "tests/_audience_manifest.py", "X = 1\n")
        _write(tree, "tests/test_audit.py", "from tests import _audience_manifest as am\n")
        _write(tree, "conexus/hooks/scripts/a.py", "A = 1\n")
        assert "tests/test_scan_src.py" in _sel(tree, ["src/nexus/a.py"], cap_pct=100).files
        assert "tests/test_audit.py" in _sel(tree, ["conexus/hooks/scripts/a.py"], cap_pct=100).files

    def test_the_engine_booting_set_and_the_route_readers_are_as_before_under_the_cap(self, tree: pathlib.Path) -> None:
        """Step 7 touches the directory and glob readers only: the engine-booting set still rides a small selection."""
        _write(tree, "service/src/main/java/dev/nexus/service/http/WidgetHandler.java",
               'class WidgetHandler { static final String R = "/v1/widgets/{id}"; }\n')
        _write(tree, "tests/test_boots_engine.py", "import pytest\npytestmark = pytest.mark.t2_tenant\n")
        _write(tree, "tests/test_widget_wire.py", "def test_x():\n    assert '/v1/widgets/abc'\n")
        changed = ["service/src/main/java/dev/nexus/service/http/WidgetHandler.java"]
        got = _sel(tree, changed, service_substrate=True, cap_pct=100)
        assert got.capped is None
        assert "tests/test_boots_engine.py" in got.files and "tests/test_widget_wire.py" in got.files


# ── step 1: "scripts" and "conexus" are not directory reads; the console-script test has its own rule ──────


class TestSingleSegmentDirs:
    """``pyproject["project"]["scripts"]`` and a ``"conexus"`` plugin name are words, not reads of ``scripts/`` or ``conexus/``."""

    @pytest.fixture()
    def tree(self, tmp_path: pathlib.Path) -> pathlib.Path:
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, "src/nexus/__init__.py")
        _write(tmp_path, "src/nexus/codex_mcp.py", "def main():\n    pass\n")
        _write(tmp_path, "scripts/tool.py", "X = 1\n")
        _write(tmp_path, "conexus/resources/a.md", "a\n")
        _write(tmp_path, "pyproject.toml", '[project]\nname = "x"\n[project.scripts]\nnx-mcp-codex = "nexus.codex_mcp:main"\n')
        _write(tmp_path, "tests/test_stranded_install.py", "import tomllib\nS = tomllib.loads('')['project']['scripts']\n")
        _write(tmp_path, "tests/test_names_the_word.py", "S = {'scripts': 1, 'conexus': 2}\n")
        _write(tmp_path, "tests/test_other.py", "def test_x():\n    pass\n")
        return tmp_path

    @pytest.mark.parametrize("changed", ["scripts/tool.py", "conexus/resources/a.md"])
    def test_a_test_that_spells_the_word_is_not_selected_by_a_change_under_the_directory(self, tree: pathlib.Path, changed: str) -> None:
        got = _sel(tree, [changed], cap_pct=None).files
        assert "tests/test_names_the_word.py" not in got, got

    def test_service_is_still_a_directory_name(self, tree: pathlib.Path) -> None:
        _write(tree, "service/x.yaml", "a: 1\n")
        _write(tree, "tests/test_names_service.py", "S = 'service'\n")
        assert "tests/test_names_service.py" in _sel(tree, ["service/x.yaml"], cap_pct=None).files

    @pytest.mark.parametrize("changed", ["pyproject.toml", "src/nexus/codex_mcp.py"])
    @pytest.mark.parametrize("cap", [None, 1.0], ids=["full", "capped"])
    def test_a_console_script_change_selects_the_test_that_starts_each_entry(self, tree: pathlib.Path, changed: str, cap: float | None) -> None:
        got = _sel(tree, [changed], cap_pct=cap).files
        assert "tests/test_stranded_install.py" in got and any("console scripts" in w for w in got["tests/test_stranded_install.py"])

    def test_a_change_to_a_file_that_is_no_console_script_does_not(self, tree: pathlib.Path) -> None:
        assert "tests/test_stranded_install.py" not in _sel(tree, ["scripts/tool.py"], cap_pct=None).files

    def test_the_real_tree_reads_its_console_script_modules(self) -> None:
        assert "src/nexus/codex_mcp.py" in sat._console_script_files(REPO_ROOT)

    @pytest.mark.parametrize("rng", ["0a747feb26..9e6ebf8c2e"])
    def test_the_codex_render_diff_selects_the_render_tests_in_the_capped_tier(self, rng: str) -> None:
        """9e6ebf8c2e (a ``conexus/resources/agent-shared/`` edit that left ``codex/`` stale) must still select both codex tests
        once ``conexus`` no longer carries a directory token; the capped tier is where it went missing."""
        if subprocess.run(["git", "-C", str(REPO_ROOT), "cat-file", "-e", rng.split("..")[1]], capture_output=True).returncode:
            pytest.skip("the commit is not in this clone")
        changed = sat.changed_from_range(REPO_ROOT, rng)
        got = sat.select(REPO_ROOT, changed, base=rng.split("..")[0], use_meta=False, use_docs=False, cap_pct=1.0)
        assert got.capped
        assert "tests/test_codex_residue.py" in got.files and "tests/test_codex_distribution.py" in got.files

    def test_an_engine_booting_test_that_imports_a_changed_module_is_kept_in_the_capped_tier(self, tree: pathlib.Path) -> None:
        """The capped tier drops the engine-booting set, not a test that also imports a changed module."""
        _write(tree, "service/src/main/java/dev/nexus/service/http/WidgetHandler.java", "class WidgetHandler {}\n")
        _write(tree, "tests/test_boots_and_imports.py", "import nexus.a\nimport pytest\npytestmark = pytest.mark.t2_tenant\n")
        _write(tree, "tests/test_boots_only.py", "import pytest\npytestmark = pytest.mark.t2_tenant\n")
        changed = ["service/src/main/java/dev/nexus/service/http/WidgetHandler.java", "src/nexus/a.py"]
        got = _sel(tree, changed, service_substrate=True, cap_pct=1).files
        assert "tests/test_boots_and_imports.py" in got, sorted(got)
        assert "tests/test_boots_only.py" not in got, sorted(got)
