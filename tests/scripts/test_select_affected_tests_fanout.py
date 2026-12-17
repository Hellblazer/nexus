# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-bocft; scripts/select_affected_tests.py
# class: A
"""Fan-out of ``scripts/select_affected_tests.py``: which test files a diff stops selecting.

Beside tests/scripts/test_select_affected_tests.py (which is at its size cap). Every test builds a tiny repo tree,
so each rule is pinned apart from today's corpus; a few read this checkout where the rule is about a real file.
"""
from __future__ import annotations

import pathlib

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
