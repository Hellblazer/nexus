# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 step 7, batch 3 (nexus-2jomg.2, Sam 2026-12-12 and 2026-12-13, bead comments 22:32 and 12:28).

Five modules are class-A checks in report mode as a whole: the collection-name parse census, the host-harness scratch-scope
lint, the mode-string site census, the nexus_config_dir setattr lint and the vw594 fence coverage gate. Two mixed modules
mark only their check tests: the real-tree test of ``test_rdr_dependency_edges`` and the two call-site scans of
``test_llm_backend``; their other tests stay unmarked product tests. ``test_service_jooq_codegen_skip_behaviour`` and
``test_bc7ps_routing_uses_live_listing`` are class U (Sam: keep them blocking). Each demoted check has its ``--require``
floor in both reporter calls, and a floor never exceeds what ``-m class_a`` collects.
``test_class_a_layout.py`` holds what every check shares; ``test_class_a_batch2.py`` is the second batch.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.scripts.test_class_a_layout import _flag_values, _nightly_step, _reporter_call

REPO = Path(__file__).resolve().parents[2]
CI_YML = REPO / ".github" / "workflows" / "ci.yml"

#: file -> the floor the reporter calls carry for its whole module. The reporter counts collected node ids, so a module with
#: a parametrized test (vw594: 24 functions, 58 node ids) takes the node-id count.
WHOLE_MODULES: dict[str, tuple[str, int]] = {
    "tests/test_collection_name_parse_census.py": ("tests/test_collection_name_parse_census", 19),
    "tests/test_host_harness_scratch_scope_lint.py": ("tests/test_host_harness_scratch_scope_lint", 11),
    "tests/test_mode_string_site_census.py": ("tests/test_mode_string_site_census", 2),
    "tests/test_nexus_config_dir_setattr_lint.py": ("tests/test_nexus_config_dir_setattr_lint", 24),
    "tests/test_vw594_fence_coverage_gate.py": ("tests/test_vw594_fence_coverage_gate", 58),
}

#: file -> the checks' own tests as ``Class::test``; each carries a floor of 1.
MIXED_MODULES: dict[str, list[str]] = {
    "tests/catalog/test_rdr_dependency_edges.py": [
        "TestRealRepoNonVacuityFloor::test_real_tree_produces_the_exact_known_supersedes_edges_and_a_relates_floor",
    ],
    "tests/test_llm_backend.py": [
        "TestProbeSites::test_all_five_call_sites_exist",
        "TestProbeSites::test_doctor_and_index_use_the_delegating_probes",
    ],
}


def _marks(nodes: list[ast.expr]) -> set[str]:
    return {
        d.attr for dec in nodes for d in ast.walk(dec)
        if isinstance(d, ast.Attribute) and isinstance(d.value, ast.Attribute) and d.value.attr == "mark"
    }


def _module_marks(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            found |= _marks([node.value])
    return found


def _tests(path: str) -> tuple[set[str], dict[str, set[str]]]:
    """(the module's pytestmark names, ``test`` or ``Class::test`` -> the marks of its own decorators and its class's)."""
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    found: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            found[node.name] = _marks(node.decorator_list)
        elif isinstance(node, ast.ClassDef):
            inherited = _marks(node.decorator_list)
            for sub in node.body:
                if isinstance(sub, ast.FunctionDef) and sub.name.startswith("test_"):
                    found[f"{node.name}::{sub.name}"] = inherited | _marks(sub.decorator_list)
    return _module_marks(tree), found


def _header_class(path: str) -> str:
    return next(line.split(":", 1)[1].strip() for line in (REPO / path).read_text(encoding="utf-8").splitlines() if line.startswith("# class:"))


@pytest.mark.parametrize("path", sorted(WHOLE_MODULES))
def test_a_whole_module_check_is_lint_and_class_a_and_no_longer_a_census(path: str) -> None:
    module, _ = _tests(path)
    assert {"lint", "class_a"} <= module, module
    assert "census" not in module, "a census mark keeps the module in the default loop and in the push-time meta-test run"


@pytest.mark.parametrize("path", sorted(MIXED_MODULES))
def test_a_mixed_module_marks_only_its_check_tests_and_the_rest_stay_unmarked(path: str) -> None:
    module, tests = _tests(path)
    assert not module & {"lint", "class_a", "census"}, "a module-level mark would cover the product tests"
    named = set(MIXED_MODULES[path])
    assert named <= set(tests), named - set(tests)
    for name in named:
        assert {"lint", "class_a"} <= tests[name], (name, tests[name])
    others = {n: m for n, m in tests.items() if n not in named}
    assert others, f"{path} has no product test left"
    assert not {n for n, m in others.items() if m & {"lint", "class_a", "census"}}, others


def test_both_reporter_calls_carry_each_checks_own_floor() -> None:
    ci_step = next(s for s in yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]["test-class-a-report"]["steps"]
                   if "class_a_report.py" in s.get("run", ""))
    wanted = [f"{prefix}={n}" for prefix, n in WHOLE_MODULES.values()] + [
        f"{path.removesuffix('.py')}::{name}=1" for path, names in MIXED_MODULES.items() for name in names]
    for argv in (_reporter_call(ci_step["run"]), _reporter_call(_nightly_step()["run"])):
        requires = _flag_values(argv, "--require")
        for floor in wanted:
            assert floor in requires, floor


def test_a_floor_never_exceeds_what_class_a_collects_and_the_module_floors_are_met_exactly() -> None:
    """The reporter counts node ids under the prefix. A whole-module floor equals the collected count today, so a test added
    to the module or a parametrization that shrinks is seen as a decision, not drift."""
    files = [*WHOLE_MODULES, *MIXED_MODULES]
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-o", "addopts=", "-m", "class_a", *files],
                          cwd=REPO, capture_output=True, text=True, timeout=300, env={**os.environ, "NX_TEST_T2_SUBSTRATE": "none"}, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    ids = [line.replace(".py::", "::", 1) for line in done.stdout.splitlines() if ".py::" in line]
    for prefix, n in WHOLE_MODULES.values():
        assert sum(1 for i in ids if i.startswith(prefix)) == n, prefix
    for path, names in MIXED_MODULES.items():
        for name in names:
            assert sum(1 for i in ids if i.startswith(f"{path.removesuffix('.py')}::{name}")) >= 1, name


@pytest.mark.parametrize("path", ["tests/test_service_jooq_codegen_skip_behaviour.py", "tests/test_bc7ps_routing_uses_live_listing.py"])
def test_the_two_checks_sam_kept_blocking_are_class_u_and_unmarked(path: str) -> None:
    assert _header_class(path) == "U"
    module, tests = _tests(path)
    assert "class_a" not in module and not any("class_a" in m for m in tests.values())
