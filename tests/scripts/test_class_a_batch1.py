# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 step 7, batch 1 (nexus-2jomg.2, Sam 2026-11-29): three bookkeeping checks are class-A checks in report mode.

The CliRunner output invariant, the TMPDIR-override scan and the client-version-header call-site census carry ``lint`` plus
``class_a`` ON THE TEST, so they run in the advisory ``test-class-a-report`` job and its nightly twin, each under its own
``--require`` floor. The tests that pin the scans' own code, and the client-version wire-driver behaviour tests, keep
blocking, so the marker never covers a file's other tests. ``test_class_a_layout.py`` holds what every check shares.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from tests.scripts.test_class_a_layout import _flag_values, _nightly_step, _reporter_call

REPO = Path(__file__).resolve().parents[2]
CI_YML = REPO / ".github" / "workflows" / "ci.yml"

#: (file, class or "", test) -> the floor prefix the reporter calls carry for it.
CHECKS: dict[tuple[str, str, str], str] = {
    ("tests/test_cli_runner_output_invariant.py", "", "test_no_json_loads_on_result_output"):
        "tests/test_cli_runner_output_invariant::test_no_json_loads_on_result_output=1",
    ("tests/test_tmp_root.py", "TestChildEnvWithTmpdir",
     "test_every_tmpdir_override_in_the_tests_goes_through_the_helper_or_is_exempt_with_a_reason"):
        "tests/test_tmp_root::TestChildEnvWithTmpdir::"
        "test_every_tmpdir_override_in_the_tests_goes_through_the_helper_or_is_exempt_with_a_reason=1",
    ("tests/test_z0o2p24_client_version_header.py", "", "test_every_http_call_site_is_a_sender_or_a_named_non_sender"):
        "tests/test_z0o2p24_client_version_header::test_every_http_call_site_is_a_sender_or_a_named_non_sender=1",
}


def _own_marks(node: ast.AST) -> set[str]:
    return {
        d.attr for dec in getattr(node, "decorator_list", []) for d in ast.walk(dec)
        if isinstance(d, ast.Attribute) and isinstance(d.value, ast.Attribute) and d.value.attr == "mark"
    }


def _functions(path: str) -> dict[tuple[str, str], set[str]]:
    """(class or "", test name) -> the marks on that test's own decorators."""
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    found: dict[tuple[str, str], set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            found[("", node.name)] = _own_marks(node)
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, ast.FunctionDef):
                    found[(node.name, sub.name)] = _own_marks(sub)
    return found


@pytest.mark.parametrize("path, cls, name", sorted(CHECKS), ids=[k[2] for k in sorted(CHECKS)])
def test_each_batch_check_is_lint_and_class_a_and_no_longer_a_census(path: str, cls: str, name: str) -> None:
    marks = _functions(path)[(cls, name)]
    module_lint = "pytestmark = pytest.mark.lint\n" in (REPO / path).read_text(encoding="utf-8")
    assert "class_a" in marks and ("lint" in marks or module_lint), marks
    assert "census" not in marks, "a census mark keeps the test in the default loop and in the push-time meta-test run"


def test_the_marker_covers_only_the_named_tests() -> None:
    """The other tests of these three files keep their blocking marks: the scans' self-tests and the wire drivers."""
    for path in sorted({k[0] for k in CHECKS}):
        named = {(c, n) for (p, c, n) in CHECKS if p == path}
        marked = {k for k, marks in _functions(path).items() if "class_a" in marks}
        assert marked == named, (path, sorted(marked ^ named))
    # The CliRunner file is lint at module scope; its scan self-tests stay in `test-lint`.
    text = (REPO / "tests/test_cli_runner_output_invariant.py").read_text(encoding="utf-8")
    assert "pytestmark = pytest.mark.lint\n" in text and "pytestmark = [" not in text


def test_both_reporter_calls_carry_each_checks_own_floor() -> None:
    ci_step = next(s for s in yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]["test-class-a-report"]["steps"]
                   if "class_a_report.py" in s.get("run", ""))
    for argv in (_reporter_call(ci_step["run"]), _reporter_call(_nightly_step()["run"])):
        requires = _flag_values(argv, "--require")
        for floor in CHECKS.values():
            assert floor in requires, floor
