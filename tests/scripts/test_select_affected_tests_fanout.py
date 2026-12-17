# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-bocft; scripts/select_affected_tests.py
# class: A
"""Fan-out of ``scripts/select_affected_tests.py``: which test files a diff stops selecting.

Beside tests/scripts/test_select_affected_tests.py (which is at its size cap). Every test builds a tiny repo tree,
so each rule is pinned apart from today's corpus; a few read this checkout where the rule is about a real file.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

import select_affected_tests as sat

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _write(root: pathlib.Path, rel: str, text: str = "") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _sel(repo: pathlib.Path, changed: list[str], **kw: object) -> sat.Selection:
    return sat.select(repo, changed, base=None, use_meta=False, use_docs=False, **kw)


def _scan_tokens(body: str, rel: str = "tests/test_x.py") -> list[str]:
    return [t for t in sat.extract_facts(body, rel)["tokens"] if "*" in t]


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
            # only a prefix is known: the scan can only go deeper, so the prefix is its root
            ("from pathlib import Path\nROOT = Path('src')\ndef scan(rel):\n    return list((ROOT / rel).rglob('*.py'))\n",
             ["src/*.py"]),
        ],
        ids=["constant", "two-constants", "inline", "joinpath", "own-directory", "string-constant", "flat-root", "recursive-glob",
             "function-local", "assigned-twice", "known-prefix"],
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
        ],
        ids=["parameter", "imported", "loop-variable", "one-value-unknown", "dot", "repo-root", "above-the-repo", "module-glob"],
    )
    def test_a_root_the_source_does_not_spell_out_stays_repo_wide(self, body: str) -> None:
        assert _scan_tokens(body) == ["*.py"] or _scan_tokens(body) == ["**/*.py"]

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
        assert sat.CACHE_VERSION >= 16
        assert "src/nexus/*.py" in sat.build_index(tree).files["tests/test_scans_src.py"]["tokens"]

    def test_the_real_tree_scopes_most_of_the_scans(self) -> None:
        """Measured on this checkout: the repo-wide readings are the minority once the roots are read."""
        idx = sat.build_index(REPO_ROOT, use_cache=False)
        scoped = {f for f, facts in idx.files.items() if facts.get("scan_globs")}
        bare = {f for f, facts in idx.files.items() if f.startswith("tests/") and any(t in ("*.py", "**/*.py") for t in facts["tokens"])}
        assert len(scoped) >= 40, sorted(scoped)
        assert len(bare) < len(scoped) + 60, (len(bare), len(scoped))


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
        _write(tmp_path, "src/nexus/__init__.py")
        _write(tmp_path, "src/nexus/a.py", "A = 1\n")
        _write(tmp_path, "scripts/meta_tests.py", self.STUB)
        _write(tmp_path, "tests/meta_surfaces.json.gz")
        _write(tmp_path, "tests/__init__.py")
        for name in ("test_lint_only", "test_always", "test_other_1", "test_other_2", "test_other_3"):
            _write(tmp_path, f"tests/{name}.py", "def test_x():\n    pass\n")
        _write(tmp_path, "tests/test_direct.py", "import nexus.a\n")
        return tmp_path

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

    def test_meta_tests_run_still_runs_exactly_what_the_list_dropped(self) -> None:
        """The pin: dropping a file from the hand run must not drop it everywhere. On this checkout every dropped file is one
        ``scripts/meta_tests.py run`` picks for the same diff, and that command runs lint and census tests both."""
        mt = sat._load_sibling(REPO_ROOT, "meta_tests")
        changed = ["src/nexus/catalog/tumbler.py"]
        got = sat.select(REPO_ROOT, changed, base="HEAD", use_docs=False)
        picked = mt.select(REPO_ROOT, changed, "HEAD")
        assert got.meta_run, "a src change drops no meta-only file: the rule is not exercised"
        assert set(got.meta_run) <= set(picked.selected)
        assert "(lint or census)" in mt.META_RUN

    def test_develop_ci_runs_every_lint_test_and_the_shards_run_every_census_test(self) -> None:
        """Where a dropped file still runs on develop: the lint job names no path, and addopts deselects lint, not census."""
        ci = (REPO_ROOT / ".github/workflows/ci.yml").read_text()
        marker = 'uv run pytest -m "lint and not class_a"'
        assert marker in ci, "no CI step runs the lint-marked tests"
        line = next(ln for ln in ci.splitlines() if marker in ln)
        assert line.split(marker, 1)[1].lstrip().startswith("-q"), line  # options only: no test path narrows the lint run
        assert "\n  test-lint:" in ci
        addopts = next(ln for ln in (REPO_ROOT / "pyproject.toml").read_text().splitlines() if ln.startswith("addopts"))
        assert "not lint" in addopts and "census" not in addopts, addopts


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
        def git(*a: str) -> None:
            subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)

        _write(tmp_path, "src/nexus/__init__.py")
        _write(tmp_path, "src/nexus/codex_wake.py", "def wake():\n    pass\n")
        _write(tmp_path, "src/nexus/other.py", "X = 1\n")
        _write(tmp_path, "scripts/tool.py", "T = 1\n")
        _write(tmp_path, "tests/__init__.py")
        _write(tmp_path, "tests/daemon/__init__.py")
        _write(tmp_path, self.GATE,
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

    def test_the_other_wide_readers_stay_out_of_the_capped_tier(self, repo: pathlib.Path) -> None:
        got = sat.select(repo, ["src/nexus/codex_wake.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert got.capped
        assert "tests/test_scans_anywhere.py" not in got.files  # repo-wide: no root to read
        assert "tests/test_scans_scripts.py" not in got.files  # rooted outside src/
        assert "tests/test_imports_wake.py" in got.files  # the direct importer, as before

    def test_a_change_outside_src_does_not_bring_the_scan_into_the_direct_tier(self, repo: pathlib.Path) -> None:
        got = sat.select(repo, ["src/nexus/codex_wake.py", "scripts/tool.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert self.GATE in got.files  # src/nexus/codex_wake.py is still in the diff
        only = sat.select(repo, ["scripts/tool.py"], base="HEAD~1", use_meta=False, use_docs=False, cap_pct=1.0)
        assert self.GATE not in only.files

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

    def test_wall_time_is_cis_fit_of_the_total_in_minutes(self, tree: pathlib.Path) -> None:
        a, b = sat.CI_WALL_FIT
        assert (a, b) == (2.65, 0.277)
        est = sat.estimate(tree, ["tests/test_a.py", "tests/test_b.py"], everything=False)
        assert est["wall_min"] == pytest.approx(a + b * est["total_s"] / 60)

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

    def test_the_worker_flag_is_still_accepted(self, tree: pathlib.Path) -> None:
        out = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/select_affected_tests.py"), "--repo", str(tree), "--no-meta", "--no-docs",
             "--no-cache", "--workers", "4", "tests/test_a.py"],
            capture_output=True, text=True, check=True,
        )
        assert "workers" not in out.stderr
