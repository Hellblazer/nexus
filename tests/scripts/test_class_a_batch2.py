# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 step 7, batch 2 (nexus-2jomg.2, Sam 2026-12-11, T2 nexus/sam-ruling-rdr258-review-1-2026-12-11 ruling 2).

Five repository-state checks are class-A checks in report mode: the release-artifact verb-rot sweep, the Docling residual
sweep, the ownerless-route literal sweep, the workflow pipefail sweep and the closed-RDR post-mortem tripwire. Each carries
``lint`` plus ``class_a`` ON THE TEST, so it runs in the advisory ``test-class-a-report`` job and its nightly twin under its
own ``--require`` floor. The other tests of those files (the sweeps' non-vacuity and self-tests, the behaviour tests) keep
their own blocking marks. The post-mortem tripwire reads ``docs/rdr`` and its other four tests are blocking docs readers, so
the docs-readers lanes keep the file and deselect the class-A test by marker.
``test_class_a_layout.py`` holds what every check shares; ``test_class_a_batch1.py`` is the first batch.
"""
from __future__ import annotations

import ast
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.scripts.test_class_a_layout import _flag_values, _nightly_step, _reporter_call

REPO = Path(__file__).resolve().parents[2]
CI_YML = REPO / ".github" / "workflows" / "ci.yml"

#: (file, test) -> the floor prefix the reporter calls carry for it.
CHECKS: dict[tuple[str, str], str] = {
    ("tests/test_release_artifact_verb_rot.py", "test_no_release_artifact_names_a_dead_verb"):
        "tests/test_release_artifact_verb_rot::test_no_release_artifact_names_a_dead_verb=1",
    ("tests/test_docling_residual_lint.py", "test_docling_is_named_only_where_the_allow_list_says"):
        "tests/test_docling_residual_lint::test_docling_is_named_only_where_the_allow_list_says=1",
    ("tests/test_rdr223_ownerless_route_literals_lint.py", "test_every_reference_to_an_ownerless_route_is_allowlisted_with_a_reason"):
        "tests/test_rdr223_ownerless_route_literals_lint::"
        "test_every_reference_to_an_ownerless_route_is_allowlisted_with_a_reason=1",
    ("tests/test_workflow_run_pipefail_lint.py", "test_every_piping_run_block_sets_pipefail"):
        "tests/test_workflow_run_pipefail_lint::test_every_piping_run_block_sets_pipefail=1",
    ("tests/test_rdr_close_tripwire.py", "test_closed_rdrs_have_post_mortems"):
        "tests/test_rdr_close_tripwire::test_closed_rdrs_have_post_mortems=1",
}


def _marks_of(nodes: list[ast.expr]) -> set[str]:
    return {
        d.attr for dec in nodes for d in ast.walk(dec)
        if isinstance(d, ast.Attribute) and isinstance(d.value, ast.Attribute) and d.value.attr == "mark"
    }


def _module_marks(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            found |= _marks_of([node.value])
    return found


def _tests(path: str) -> tuple[set[str], dict[str, set[str]]]:
    """(the module's pytestmark names, test name -> the marks on its own decorators)."""
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    return _module_marks(tree), {
        n.name: _marks_of(n.decorator_list) for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
    }


@pytest.mark.parametrize("path, name", sorted(CHECKS), ids=[k[1] for k in sorted(CHECKS)])
def test_each_batch_check_is_lint_and_class_a_and_no_longer_a_census(path: str, name: str) -> None:
    module, tests = _tests(path)
    own = tests[name]
    assert "class_a" in own and ("lint" in own or "lint" in module), (own, module)
    assert "census" not in own | module, "a census mark keeps the test in the default loop and in the push-time meta-test run"


def test_the_marker_covers_only_the_named_tests() -> None:
    """The other tests of these five files keep their blocking marks, so the marker never covers a whole file."""
    for path in sorted({k[0] for k in CHECKS}):
        named = {n for (p, n) in CHECKS if p == path}
        _, tests = _tests(path)
        assert {n for n, marks in tests.items() if "class_a" in marks} == named, path
        assert {n for n, marks in tests.items() if "class_a" not in marks}, f"{path} has no blocking test left"


def test_the_pipefail_files_other_tests_stay_census_so_the_default_loop_and_meta_tests_still_run_them() -> None:
    module, tests = _tests("tests/test_workflow_run_pipefail_lint.py")
    assert module == set(), "a module-level census mark would sit beside the sweep's lint mark"
    for name, marks in tests.items():
        if name != "test_every_piping_run_block_sets_pipefail":
            assert marks == {"census"}, (name, marks)


def test_both_reporter_calls_carry_each_checks_own_floor() -> None:
    ci_step = next(s for s in yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]["test-class-a-report"]["steps"]
                   if "class_a_report.py" in s.get("run", ""))
    for argv in (_reporter_call(ci_step["run"]), _reporter_call(_nightly_step()["run"])):
        requires = _flag_values(argv, "--require")
        for floor in CHECKS.values():
            assert floor in requires, floor


def _selector():
    spec = importlib.util.spec_from_file_location("select_docs_reader_tests_batch2", REPO / "scripts" / "select_docs_reader_tests.py")
    selector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selector)
    return selector


TRIPWIRE = "tests/test_rdr_close_tripwire.py"
#: The tripwire file's blocking docs readers (README and front-matter drift on a docs-only RDR close).
TRIPWIRE_SIBLINGS = ("test_post_mortem_dir_exists", "test_readme_status_matches_frontmatter",
                     "test_readme_status_words_match_table_domain_exactly", "test_grandfather_list_does_not_mask_existing_post_mortems")


def _ci_docs_readers_marker() -> str:
    jobs = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]
    (run,) = [s["run"] for s in jobs["test-docs-readers"]["steps"] if "select_docs_reader_tests.py" in s.get("run", "")]
    (marker,) = re.findall(r'-m "([^"]+)"', run)
    return marker


def test_the_tripwire_file_stays_in_the_docs_readers_and_only_its_class_a_test_is_deselected() -> None:
    """The file is selected (its four siblings are blocking docs readers); the marker drops the one class-A test. Real selector,
    real ci.yml marker, real pytest collection."""
    selector = _selector()
    assert TRIPWIRE not in selector.EXCLUDED and TRIPWIRE in selector.select(REPO)
    assert "tests/test_docs_reference_rot.py" in selector.EXCLUDED, "the citation check stays file-excluded"
    marker = _ci_docs_readers_marker()
    assert "not class_a" in marker
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-o", "addopts=", "-m", marker, TRIPWIRE],
                          cwd=REPO, capture_output=True, text=True, timeout=300, env={**os.environ, "NX_TEST_T2_SUBSTRATE": "none"}, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    collected = {line.partition("::")[2].partition("[")[0] for line in done.stdout.splitlines() if line.startswith(TRIPWIRE + "::")}
    assert set(TRIPWIRE_SIBLINGS) <= collected, collected
    assert "test_closed_rdrs_have_post_mortems" not in collected, "the class-A test runs in test-class-a-report, not the blocking lane"


def test_ci_the_push_gate_and_the_preflight_run_the_docs_readers_under_one_marker() -> None:
    from scripts import push_check_gate as gate

    marker = _ci_docs_readers_marker()
    assert gate.DOCS_READERS_MARKERS == marker
    lua = (REPO / ".nexus" / "procedures" / "preflight.lua").read_text(encoding="utf-8")
    assert f"local CHANGED_MARKS = \"-m '{marker}'\"" in lua
    assert "CHANGED_MARKS" in lua[lua.index("select_docs_reader_tests.py"):][:600]


def test_no_file_of_the_batch_is_excluded_whole_from_the_docs_readers() -> None:
    selector = _selector()
    batch_files = {k[0] for k in CHECKS}
    assert not batch_files & set(selector.EXCLUDED), "a class-A test is deselected by marker, never by dropping its file"
