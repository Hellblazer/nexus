# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 3 (nexus-2jomg.4): ``scripts/check_review.py`` reviews the four ceilings that gained an alarm line.

``NUMERIC_MODULES`` lists the numeric report-mode checks the 2-week review reads; a module in it counts only while it carries an
alarm-line key, and ``has_alarm_line`` must see the keys Phase 3 wrote: ``alarm_line`` (sleep, DDL/WAL) and the two totals'
``@alarm_excess_lines`` and ``@alarm_total_bytes``. The DDL fan-in prints two value lines; the review follows the migration's DDL one.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from _check_review_fixture import UNTIL, check, commit, git, load

cr = load()
REPO = Path(__file__).resolve().parents[2]
PHASE3 = ("scripts/sleep_ratchet.py", "scripts/ddl_ratchet.py", "scripts/file_size_ratchet.py", "scripts/context_budgets.py")
#: RDR-258 Phase 0 step 5: the numeric checks that print their line in the lint legs' log, each with the name its line starts with
#: (the parse census, the host-harness lint, then lines 3 to 20 of Sam's 2026-12-04 ruling)
CENSUS = {
    "tests/_collection_name_census_report.py": "collection_name_parse_census",
    "tests/test_host_harness_scratch_scope_lint.py": "host_harness_scratch_scope_lint",
    "tests/test_mode_string_site_census.py": "mode_string_site_census",
    "tests/test_ddl_uncounted_clusters_lint.py": "ddl_uncounted_clusters_lint",
    "tests/test_nexus_config_dir_setattr_lint.py": "nexus_config_dir_by_value_imports",
    "tests/test_skip_bound_lint.py": "skip_bound_lint",
    "tests/test_engine_test_http_timeout_lint.py": "engine_test_http_timeout_bare_clients",
    "tests/test_structlog_event_names.py": "structlog_event_names",
    "tests/_pipefail_or_true_report.py": "pipefail_early_exit_consumer_lint",
    "tests/test_walk_site_ratchet.py": "walk_site_ratchet",
    "tests/_cc_validation_scenario_count.py": "cc_validation_plugin_install",
    "tests/test_private_handle_access_census.py": "private_handle_access_census",
    "tests/test_nx_init_autostart_collision_lint.py": "nx_init_autostart_collision_lint",
    "tests/test_release_artifact_log_event_rot.py": "release_artifact_log_event_rot",
    "tests/test_hook_drift_guard.py": "hook_drift_guard",
    "tests/test_no_new_sqlite.py": "no_new_sqlite",
    "tests/_taxonomy_write_site_report.py": "storage_boundary_lint",
    "tests/test_nx_required_option_callers_lint.py": "nx_required_option_callers_lint",
    "tests/test_beads_prime_md_lint.py": "beads_prime_md_lint",
    "tests/test_eval_corpus_lint.py": "eval_corpus_lint",
}


def test_the_four_phase_3_scripts_are_numeric_modules_beside_storage_touch():
    assert cr.NUMERIC_MODULES == ("tests/_storage_touch_fan_in.py", *PHASE3, *CENSUS)


@pytest.mark.parametrize("path", [*PHASE3, *CENSUS])
def test_each_real_script_is_seen_as_carrying_an_alarm_line(path):
    assert cr.has_alarm_line(path, (REPO / path).read_text(encoding="utf-8")), path


@pytest.mark.parametrize(("path", "name"), sorted(CENSUS.items()))
def test_each_lint_leg_check_is_read_under_the_name_its_line_prints(path, name):
    """The review finds a check's value line by this name: the module must print it (a quoted constant) and the review must key on it."""
    assert f'"{name}"' in (REPO / path).read_text(encoding="utf-8"), path
    assert name in Path(path).stem or cr.NUMERIC_VALUE_KEYS[path] == name, path


@pytest.mark.parametrize(("path", "text", "expect"), [
    ("scripts/x.py", 'KEY = "@alarm_excess_lines"\n', True),
    ("scripts/x.py", 'KEY = "@alarm_total_bytes"\n', True),
    ("scripts/x.py", 'def f(alarm_line=None):\n    pass\n', True),
    ("scripts/x.py", '"""the alarm_excess_lines key is described here"""\n', False),  # a docstring that names it does not count
    ("scripts/x.py", 'ALARM = "alarm line is Sam\'s"\n', False),
    ("scripts/x.py", 'alarm = 5\n', False),
    ("tests/x.toml", "[s]\nalarm_total_bytes = 5\n", True),
    ("tests/x.toml", "[s]\nother = 5\n", False),
])
def test_has_alarm_line_follows_the_keys_phase_3_wrote_and_nothing_vaguer(path, text, expect):
    assert cr.has_alarm_line(path, text) is expect


def test_a_numeric_script_without_its_alarm_key_is_not_a_report_mode_check(tmp_path):
    """Dropping the alarm key from a listed script takes it out of the review: the module is a check only in report mode."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    commit(repo, {"scripts/sleep_ratchet.py": "x = 1\n"}, 5, "no alarm key")
    assert cr.discover(repo, "HEAD", cr.NUMERIC_MODULES) == []
    commit(repo, {"scripts/sleep_ratchet.py": "alarm_line = 1\n"}, 4, "alarm key")
    assert [m.path for m in cr.discover(repo, "HEAD", cr.NUMERIC_MODULES)] == ["scripts/sleep_ratchet.py"]


def test_the_ddl_review_follows_the_migration_ddl_value_line(tmp_path):
    repo, art = tmp_path / "repo", tmp_path / "art"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    mod = "scripts/ddl_ratchet.py"
    head = "# owner: ci\n# guards: nexus-2; src/\n# class: A\n"
    commit(repo, {mod: head, "src/a.py": "a\n", "tests/quarantine.toml": ""}, 80, "born")
    commit(repo, {mod: head + "alarm_line_migration_ddl_per_worker = 3450\n"}, 70, "demote")
    for d in range(70, -1, -1):
        s = commit(repo, {"docs/a.md": f"{d}\n"}, d, f"run {d}")
        (art / s).mkdir(parents=True)
        (art / s / "pytest-gate.log").write_text(
            f"ddl.migration_wal_bytes_per_worker value=14000000 baseline=13411126 vs_baseline=+1 delta=+1 trend(10)=+1 over 2 runs alarm_line=15500000 verdict: report\n"
            f"ddl.migration_ddl_per_worker value={2961 + (70 - d) * 2} baseline=2961 vs_baseline=+1 delta=+2 trend(10)=+9 over 3 runs alarm_line=3450 verdict: report\n")
    rec = cr.build_record(repo, "HEAD", UNTIL - timedelta(days=79), UNTIL, art)
    c = check(rec, "ddl_ratchet")
    assert c["kind"] == "numeric", c
    (entry,) = rec["due_for_deletion"]
    assert c["values"][-1]["value"] == 2961 + 140 and c["values"][-1]["alarm_line"] == 3450, "the migration DDL line, not the WAL one"
    assert entry["headroom"] == 3450 - (2961 + 140)
