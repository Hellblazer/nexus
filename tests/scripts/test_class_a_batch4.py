# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 step 7, batch 4 (nexus-2jomg.2, Sam 2026-12-19, board ask marginalia/rdr258-batch4, option 1).

Ten modules are class-A checks in report mode as a whole: the engine-test HTTP timeout lint, the skip-bound lint, the stale
dim-table reference lint, the child-pytest lease isolation lint, the ``ci_pyc_shm`` wiring pin, the Java counter-tests assume
lint, the pipefail early-exit-consumer lint, the structlog event-name lint, the thread-target patch lint and the web install
size rows. The batch also moved the bounded-subprocess lint; at review 2 (2026-12-27) Sam reclassed it from A to U (blocking). Three mixed modules mark only their one check test: the note-writer landing scan, the catalog
handler route census and the factory-seam audit; their other tests stay unmarked product tests. ``hooks`` and the shard split check
are not in the batch. The numeric checks keep their alarm lines (their own ``*_report_mode`` tests hold those).
``test_class_a_layout.py`` holds what every check shares; ``test_class_a_batch3.py`` is the third batch and its helpers are used here.
"""
from __future__ import annotations

import functools
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.scripts.test_class_a_batch3 import _header_class, _tests
from tests.scripts.test_class_a_layout import _flag_values, _nightly_step, _reporter_call

REPO = Path(__file__).resolve().parents[2]
CI_YML = REPO / ".github" / "workflows" / "ci.yml"

#: file -> (the floor prefix, the floor). The reporter counts collected node ids, so a parametrized module takes the
#: ``pytest --collect-only -q -m class_a`` count of the module (ci_pyc_shm: 28, structlog: 24, thread_target: 45), not its function count.
WHOLE_MODULES: dict[str, tuple[str, int]] = {
    "tests/test_engine_test_http_timeout_lint.py": ("tests/test_engine_test_http_timeout_lint", 4),
    "tests/test_skip_bound_lint.py": ("tests/test_skip_bound_lint", 11),
    "tests/test_stale_dim_table_reference_lint.py": ("tests/test_stale_dim_table_reference_lint", 6),
    "tests/test_child_pytest_lease_isolation_lint.py": ("tests/test_child_pytest_lease_isolation_lint", 1),
    "tests/scripts/test_ci_pyc_shm_lint.py": ("tests/scripts/test_ci_pyc_shm_lint", 28),
    "tests/test_java_counter_tests_assume_lint.py": ("tests/test_java_counter_tests_assume_lint", 2),
    "tests/test_pipefail_early_exit_consumer_lint.py": ("tests/test_pipefail_early_exit_consumer_lint", 26),
    "tests/test_structlog_event_names.py": ("tests/test_structlog_event_names", 24),
    "tests/test_thread_target_patch_lint.py": ("tests/test_thread_target_patch_lint", 45),
    "tests/test_web_install_size_rows.py": ("tests/test_web_install_size_rows", 5),
}

#: file -> the checks' own tests as ``Class::test`` or ``test``; each carries a floor of 1.
MIXED_MODULES: dict[str, list[str]] = {
    "tests/test_z0o2p_note_writer_landing.py": ["TestEveryProducerUsesTheSharedHelpers::test_no_other_source_function_calls_put_note"],
    "tests/catalog/test_fake_catalog_handler_route_census.py": ["test_every_catalog_handler_route_is_faked_or_excluded"],
    "tests/catalog/test_http_catalog_client.py": ["TestFactorySeam::test_no_production_bypass_of_factory"],
}

FILES = [*WHOLE_MODULES, *MIXED_MODULES]
#: Sam, 2026-12-27 (RDR-258 Phase 1 review 2): reclassed from A to U, blocking again.
BOUNDED = "tests/test_bounded_subprocess_lint.py"


def _collect(*pytest_args: str, files: list[str] = FILES) -> list[str]:
    """Node ids (``.py`` dropped, the reporter's form) that pytest collects from *files* under *pytest_args*."""
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *pytest_args, *files],
                          cwd=REPO, capture_output=True, text=True, timeout=600, env={**os.environ, "NX_TEST_T2_SUBSTRATE": "none"}, check=False)
    assert done.returncode in (0, 5), done.stdout + done.stderr  # 5: nothing selected, which is the answer for `lint and not class_a`
    return [line.replace(".py::", "::", 1) for line in done.stdout.splitlines() if ".py::" in line]


@functools.cache
def _class_a_ids() -> tuple[str, ...]:
    return tuple(_collect("-o", "addopts=", "-m", "class_a"))


def _mixed_prefix(path: str, name: str) -> str:
    return f"{path.removesuffix('.py')}::{name}"


@pytest.mark.parametrize("path", sorted(WHOLE_MODULES))
def test_a_whole_module_check_is_lint_and_class_a_and_no_longer_a_census(path: str) -> None:
    module, _ = _tests(path)
    assert {"lint", "class_a"} <= module, module
    assert "census" not in module, "a census mark keeps the module in the default loop and in the push-time meta-test run"


@pytest.mark.parametrize("path", sorted(MIXED_MODULES))
def test_a_mixed_module_marks_only_its_check_test_and_the_rest_stay_unmarked(path: str) -> None:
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
        f"{_mixed_prefix(path, name)}=1" for path, names in MIXED_MODULES.items() for name in names]
    for argv in (_reporter_call(ci_step["run"]), _reporter_call(_nightly_step()["run"])):
        requires = _flag_values(argv, "--require")
        for floor in wanted:
            assert floor in requires, floor


def test_each_floor_equals_what_class_a_collects_for_it() -> None:
    """A whole-module floor equals the collected node-id count today, so a test added to the module or a parametrization that
    shrinks is seen as a decision, not drift; a mixed module's check test is collected once or more."""
    ids = _class_a_ids()
    for prefix, n in WHOLE_MODULES.values():
        assert sum(1 for i in ids if i.startswith(prefix)) == n, prefix
    for path, names in MIXED_MODULES.items():
        for name in names:
            assert sum(1 for i in ids if i.startswith(_mixed_prefix(path, name))) >= 1, name
    assert all(any(i.startswith(p) for p, _ in WHOLE_MODULES.values()) or any(i.startswith(_mixed_prefix(p, n)) for p, ns in MIXED_MODULES.items() for n in ns)
               for i in ids), "-m class_a collects a test of these files that no floor names"


@pytest.mark.parametrize("selection", [
    pytest.param([], id="default-loop"),
    pytest.param(["-o", "addopts=", "-m", "lint and not class_a"], id="test-lint-job"),
])
def test_the_batch_leaves_the_default_loop_and_the_blocking_lint_job_and_no_product_test_leaves_with_it(selection: list[str]) -> None:
    """The default addopts deselect ``lint``; CI's test-lint job selects ``lint and not class_a``. A whole-module check is in
    neither; a mixed module's check test is in neither and its other tests are still in the default loop."""
    ids = _collect(*selection)
    for prefix, _ in WHOLE_MODULES.values():
        assert not [i for i in ids if i.startswith(prefix)], prefix
    for path, names in MIXED_MODULES.items():
        for name in names:
            assert not [i for i in ids if i.startswith(_mixed_prefix(path, name))], name
        if not selection:
            assert any(i.startswith(path.removesuffix(".py")) for i in ids), f"{path}: its product tests left the default loop"


def test_the_bounded_subprocess_lint_is_class_u_and_blocks_again() -> None:
    """The blocking lint job's selection collects its ratchet and planted-site control, and neither reporter call floors it."""
    assert _header_class(BOUNDED) == "U"
    module, tests = _tests(BOUNDED)
    assert "lint" in module and "class_a" not in module and not any("class_a" in m for m in tests.values())
    ids = _collect("-o", "addopts=", "-m", "lint and not class_a", files=[BOUNDED])
    prefix = BOUNDED.removesuffix(".py")
    for name in ("test_unconverted_subprocess_calls_match_the_ratchet", "test_a_planted_call_fails_the_ratchet"):
        assert f"{prefix}::{name}" in ids, ids
    ci_step = next(s for s in yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]["test-class-a-report"]["steps"]
                   if "class_a_report.py" in s.get("run", ""))
    for argv in (_reporter_call(ci_step["run"]), _reporter_call(_nightly_step()["run"])):
        assert not [r for r in _flag_values(argv, "--require") if r.startswith(prefix)]


def test_the_pipefail_count_keeps_its_alarm_line_of_6() -> None:
    from tests import _pipefail_or_true_report as report  # noqa: PLC0415
    from tests import test_pipefail_early_exit_consumer_lint as lint  # noqa: PLC0415

    assert report.ALARM_LINE == 6 and lint._PIPEFAIL_OR_TRUE_SITES_BASELINE <= report.ALARM_LINE
