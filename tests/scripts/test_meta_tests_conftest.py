# SPDX-License-Identifier: AGPL-3.0-only
"""scripts/meta_tests.py: a conftest is a per-diff dependency of the meta-tests below it, not part of their hash.

The incident (nexus-zzbtl): the surface hash covered every conftest from tests/ down to the test, so 74996a32de's
edit to tests/conftest.py staled all 269 meta-tests against the manifest's build time until someone rebuilt it, and
the ``pytest_plugins`` modules the same conftest loads were neither hashed nor dependencies at all. Now a diff that
names a conftest, or a module it imports or lists in ``pytest_plugins``, selects every meta-test below it, and a
conftest changed earlier leaves nothing stale.
"""
from __future__ import annotations

import gzip
import json
import subprocess
from pathlib import Path

import pytest

import meta_tests as mt

REPO_ROOT = Path(__file__).resolve().parents[2]
LINT = "import pytest\npytestmark = pytest.mark.lint\n\ndef test_it():\n    pass\n"
READS = {"opened": ["docs/a.md"]}
PLUGIN_CONFTEST = 'pytest_plugins = ["pytester", "tests._plug"]\n'
TESTS = ("tests/test_top.py", "tests/other/test_b.py", "tests/scripts/test_a.py")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Three meta-tests: tests/test_top.py and tests/other/test_b.py sit under tests/conftest.py only;
    tests/scripts/test_a.py sits under it and tests/scripts/conftest.py."""
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    _write(r, {
        "tests/conftest.py": PLUGIN_CONFTEST,
        "tests/_plug.py": "PLUG = 1\n",
        "tests/scripts/conftest.py": "# scripts conftest\n",
        "tests/test_top.py": LINT,
        "tests/other/test_b.py": LINT,
        "tests/scripts/test_a.py": LINT,
        "docs/a.md": "a\n",
        "docs/b.md": "b\n",
    })
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    _git(r, "tag", "base")
    return r


def _manifest(repo: Path) -> dict:
    tests = {t: {"sha256": mt.surface_hash(repo, t), "opened": [], "statted": [], "listed": [], "prefixes": [],
                 "opaque": [], **READS} for t in mt.python_meta_tests(repo)}
    return {"trace_version": mt.trace_version(repo), "tests": tests}


def test_a_diff_naming_the_root_conftest_selects_every_meta_test_below_it(repo: Path) -> None:
    sel = mt.select(repo, ["tests/conftest.py"], "base", _manifest(repo))
    assert set(sel.selected) == set(TESTS)
    assert all(why == "a conftest above it changed: tests/conftest.py" for why in sel.selected.values())
    assert not sel.always


def test_a_diff_naming_a_nested_conftest_selects_only_the_tests_below_it(repo: Path) -> None:
    sel = mt.select(repo, ["tests/scripts/conftest.py"], "base", _manifest(repo))
    assert sel.selected == {"tests/scripts/test_a.py": "a conftest above it changed: tests/scripts/conftest.py"}
    assert not sel.always


def test_a_diff_naming_a_pytest_plugins_module_selects_every_test_below_the_conftest_that_lists_it(repo: Path) -> None:
    sel = mt.select(repo, ["tests/_plug.py"], "base", _manifest(repo))
    assert set(sel.selected) == set(TESTS)
    assert all(why == "imports tests/_plug.py" for why in sel.selected.values())


def test_a_plugin_added_by_insert_or_append_is_resolved_like_one_in_the_list(repo: Path) -> None:
    _write(repo, {
        "tests/conftest.py": 'import sys\npytest_plugins = []\nif sys.platform != "win32":\n'
                             '    pytest_plugins.insert(0, "tests._plug")\npytest_plugins.append("tests._plug2")\n',
        "tests/_plug2.py": "P = 2\n",
    })
    assert {"tests/_plug.py", "tests/_plug2.py"} <= mt.module_files(repo, "tests/conftest.py")
    assert {"tests/_plug.py", "tests/_plug2.py"}.isdisjoint(mt.module_files(repo, "tests/test_top.py"))
    sel = mt.select(repo, ["tests/_plug2.py"], "base", _manifest(repo))
    assert set(sel.selected) == set(TESTS)


def test_the_real_root_conftest_lists_its_plugin_modules_as_dependencies() -> None:
    deps = mt.module_files(REPO_ROOT, "tests/conftest.py")
    # The list at the top, an `insert` after it, and a plugin that is not first in the list.
    assert {"tests/_env_restore.py", "tests/_quarantine.py", "tests/_posix_spawn.py", "tests/_malloc_trim.py"} <= deps


def test_a_conftest_changed_on_the_base_but_absent_from_the_diff_leaves_the_test_out_of_always_and_stale(repo: Path) -> None:
    manifest = _manifest(repo)
    (repo / "tests/conftest.py").write_text(PLUGIN_CONFTEST + "# edited after the build\n")
    (repo / "tests/scripts/conftest.py").write_text("# edited after the build\n")
    _git(repo, "commit", "-qam", "edit the conftests")
    _git(repo, "tag", "-f", "base")   # the push base already holds the edits
    sel = mt.select(repo, ["docs/b.md"], "base", manifest)
    assert not sel.always and not sel.stale
    assert not sel.selected
    # The same tree with the conftest in the diff selects, so the empty result above is the rule, not a blind spot.
    assert set(mt.select(repo, ["tests/conftest.py"], "base", manifest).selected) == set(TESTS)


def test_a_test_already_in_always_stays_there_when_its_conftest_also_changed(repo: Path) -> None:
    manifest = _manifest(repo)
    (repo / "tests/test_top.py").write_text(LINT + "# edited\n")
    sel = mt.select(repo, ["tests/conftest.py"], "base", manifest)
    assert "tests/test_top.py" in sel.always and "tests/test_top.py" not in sel.selected
    assert set(sel.selected) == {"tests/other/test_b.py", "tests/scripts/test_a.py"}


def test_a_helper_edited_since_the_build_still_stales_the_hash(repo: Path) -> None:
    """The hash keeps the test file and the tests/ modules it imports; only the conftests left it."""
    _write(repo, {"tests/_helper.py": "H = 1\n", "tests/test_top.py": LINT + "from tests._helper import H\n"})
    before = mt.surface_hash(repo, "tests/test_top.py")
    (repo / "tests/conftest.py").write_text(PLUGIN_CONFTEST + "# edited\n")
    assert mt.surface_hash(repo, "tests/test_top.py") == before
    (repo / "tests/_helper.py").write_text("H = 2\n")
    assert mt.surface_hash(repo, "tests/test_top.py") != before


# ── replay: no push selects less than the old hash rule did ─────────────────

#: Every commit since 2026-11-17 that touched a conftest.py (54, 38 of them tests/conftest.py), as the files it changed,
#: added and deleted. Rebuilt with `git log --since=2026-11-17 -- '**/conftest.py'` and `git diff-tree --name-status`.
REPLAYS = json.loads(gzip.decompress((Path(__file__).parent / "meta_tests_conftest_replays.json.gz").read_bytes()))


@pytest.fixture(scope="module")
def checkout_imports() -> mt.ImportsMemo:
    return {}


def _tree_of(replay: dict) -> mt.BaseTree:
    now = set(mt.git(REPO_ROOT, "ls-files").split("\n")) - {""}
    added, deleted = set(replay["added"]), set(replay["deleted"])
    files = (now - added) | deleted
    return mt.BaseTree(dirs={""} | {d for f in files for d in mt._ancestors(f)}, files=files, now=(now | added) - deleted)


def _old_rule_always(known: dict, tree: mt.BaseTree, changed: list[str]) -> set[str]:
    """What the hash rule put in ``always`` for a push: a test with a conftest in its hash that the push edited. Written out
    from the old loop (a conftest.py in each directory from tests/ down to the test's), not from ``conftests_above``."""
    out = set()
    for test in known:
        parts = test.split("/")[:-1]
        chain = {"/".join([*parts[:i], "conftest.py"]) for i in range(1, len(parts) + 1)}
        if any(c in changed and c in (tree.now or set()) for c in chain):
            out.add(test)
    return out


# slow (about a second a commit, a minute in all, against a fixed history): the default loop skips it, the nightly
# local-service gate runs it, and `pytest -m slow tests/scripts/test_meta_tests_conftest.py` runs it by hand.
@pytest.mark.slow
@pytest.mark.parametrize("replay", REPLAYS, ids=[r["commit"] for r in REPLAYS])
def test_a_past_conftest_push_selects_every_test_the_old_hash_rule_ran(replay: dict, checkout_imports: mt.ImportsMemo) -> None:
    tree = _tree_of(replay)
    sel = mt.select(REPO_ROOT, replay["changed"], "HEAD", tree=tree, imports_memo=checkout_imports)
    old = _old_rule_always(sel.known, tree, replay["changed"])
    missing = old - set(sel.selected) - set(sel.always)
    assert not missing, f"{replay['commit']} ({replay['subject']}): {len(missing)} tests the old rule ran are not selected"


def test_the_replays_are_not_vacuous() -> None:
    """Most replay commits edit tests/conftest.py, which the old rule applied to every meta-test: a replay set where
    the old rule picked nothing would pass the check above for any selection."""
    known = mt.python_meta_tests(REPO_ROOT)
    sizes = [len(_old_rule_always(known, _tree_of(r), r["changed"])) for r in REPLAYS]
    assert len(REPLAYS) >= 50
    assert sum(s == len(known) for s in sizes) >= 35, sizes
    assert sum(s > 0 for s in sizes) >= 45, sizes
