# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the 17 to 19 job says and keeps when a check of the copy fails, or passes over an index that PostgreSQL 17
already answered poorly (nexus-3rc7t.20).

The record, the locks, the quiesce and the cutover are the real ones; the programs and servers are
:class:`tests.db._pg_major_job_fakes.FakeSteps`.
"""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

from nexus.daemon.storage_service_daemon import StorageServiceStartError
from nexus.db.pg_upgrade import engine_smoke, job, prechecks, start_fence, state, validate
from nexus.db.pg_upgrade.local_steps import LocalSteps
from tests.db._pg_major_job_fakes import FakeSteps, upgrade
from tests.db.test_pg_major_job import (  # noqa: F401 - root and steps are fixtures
    archive,
    assert_back_on_17,
    fail,
    record,
    root,
    steps,
)

STAY = "answer n when `nx upgrade` offers the upgrade"


def low_recall(subject: str = "nexus.ix") -> validate.Failure:
    return validate.Failure("hnsw_recall", "nexus", subject, "recall@10 0.5000 over 20 queries", low_recall=True)


def unmeasured(subject: str, detail: str, check: str = "hnsw_recall") -> validate.Failure:
    return validate.Failure(check, "nexus", subject, detail)


def verdict(*failures: validate.Failure, probes: tuple = ()) -> SimpleNamespace:
    return SimpleNamespace(ok=not failures, failures=failures, repaired=(), probes=probes)


def probe(index: str, baseline: float | None, recall: float) -> validate.Probe:
    return validate.Probe("nexus", index, index, rows=100, queries=10, recall=recall, baseline=baseline)


def test_a_measured_low_recall_names_the_rebuild_and_the_way_out(root, steps):
    steps.verdict = verdict(low_recall())

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase, result.check_failed) == (False, "rolled_back", True), result.message
    for text in ("PostgreSQL 17 stays in use as before.", "REINDEX INDEX CONCURRENTLY", "If it fails again", STAY,
                 "report the failure"):
        assert text in result.message
    assert_back_on_17(root, steps)


@pytest.mark.parametrize("failures", [
    (unmeasured("nexus.ix", "cannot be probed (column None, operator class x)"),),
    (unmeasured("nexus.ix", "no query could be measured over 12 rows"),),
    (unmeasured("nexus.ix", "unmeasured: the plan takes y, and does not use this index with y dropped either"),),
    (unmeasured("non-vacuity", "there are vectors and no HNSW index was examined"),),
    (unmeasured("nexus", "server closed the connection"),),
    (unmeasured("nexus.ix", "the search plan uses no HNSW index", check="explain"),),
    (unmeasured("nexus.chunks", "3 != 2", check="counts"),),
    (low_recall(), unmeasured("nexus.chunks", "3 != 2", check="counts")),
], ids=["cannot-be-probed", "no-query", "not-used", "non-vacuity", "sql-error", "explain", "counts", "mixed"])
def test_any_other_failed_check_says_stay_and_report_and_names_no_rebuild(root, steps, failures):
    steps.verdict = verdict(*failures)

    result = upgrade(root, steps).run()

    assert (result.ok, result.check_failed) == (False, True), result.message
    assert "Stay on 17" in result.message and STAY in result.message and "report the failure" in result.message
    assert "REINDEX" not in result.message


def test_a_failed_engine_check_is_named_and_says_stay_and_report(root, steps):
    steps.hooks["smoke"] = fail("smoke broke")

    result = upgrade(root, steps).run()

    assert (result.ok, result.check_failed) == (False, True), result.message
    assert "the engine check on the PostgreSQL 19 copy failed: smoke broke" in result.message
    assert "Stay on 17" in result.message and "REINDEX" not in result.message


@pytest.mark.parametrize("error", [engine_smoke.SmokeSetupError, StorageServiceStartError])
def test_an_engine_check_that_says_how_to_fix_itself_gets_no_stay_and_report(root, steps, error):
    steps.hooks["smoke"] = fail("no embedder: run `nx init --service`", error)

    result = upgrade(root, steps).run()

    assert (result.ok, result.check_failed) == (False, False), result.message  # another run can pass
    assert "run `nx init --service`" in result.message
    assert "tay on 17" not in result.message and "report the failure" not in result.message
    assert "run `nx init --service`" in record(root).check_failure  # the next offer still says why


def test_a_failure_that_is_no_check_names_no_way_on(root, steps):
    steps.hooks["copy"] = fail("copy broke")

    result = upgrade(root, steps).run()

    assert (result.ok, result.check_failed) == (False, False), result.message
    assert STAY not in result.message and "REINDEX" not in result.message
    assert record(root).check_failure is None


def test_a_failed_check_whose_stop_did_not_take_names_no_way_on(root, steps, monkeypatch):
    """The run is not rolled back yet: what to do is to stop the server and run again, not to stay or rebuild."""
    def keeps_running() -> None:
        monkeypatch.setattr(start_fence, "live_server", lambda data: 4242 if data == root / "postgres" else None)

    steps.hooks["validate"] = keeps_running
    steps.verdict = verdict(low_recall())
    steps.running.clear()
    steps.service = False

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase, result.check_failed) == (False, "copied", False), result.message
    assert "stop it by hand" in result.message
    assert "stays in use" not in result.message and "REINDEX" not in result.message and STAY not in result.message
    assert record(root).check_failure is None


def test_a_service_that_stayed_down_is_said_before_the_way_on(root, steps):
    steps.hooks["start_service"] = fail("the engine would not start")
    steps.verdict = verdict(low_recall())

    result = upgrade(root, steps).run()

    assert (result.ok, result.phase) == (False, "rolled_back"), result.message
    assert result.message.index("The storage service stayed down") < result.message.index("REINDEX INDEX")
    assert "stays in use as before" not in result.message


def test_the_failed_check_is_kept_for_the_next_offer_and_a_new_run_drops_it(root, steps):
    steps.verdict = verdict(low_recall())
    upgrade(root, steps).run()

    kept = upgrade(root, steps).plan().last_check_failure

    assert kept is not None and "nexus.ix" in kept and "REINDEX INDEX CONCURRENTLY" in kept
    steps.verdict = verdict()
    assert upgrade(root, steps).run().ok
    assert record(root).check_failure is None and upgrade(root, steps).plan().last_check_failure is None


def test_an_index_17_already_answered_poorly_is_named_and_logged(root, steps):
    """The recall check compares 19 with 17, so damage that was there before passes it. 0.95 itself is not poor."""
    steps.verdict = verdict(probes=(
        probe("nexus.damaged", baseline=0.61, recall=0.60),
        probe("nexus.just_under", baseline=0.9499, recall=0.94),
        probe("nexus.at_the_bar", baseline=0.95, recall=0.95),
        probe("nexus.sound", baseline=0.99, recall=0.98),
        probe("nexus.unmeasured", baseline=None, recall=0.97),
    ))

    with capture_logs() as logs:
        result = upgrade(root, steps).run()

    assert result.ok, result.message
    said = [line for line in steps.said if line.startswith("HNSW index")]
    assert [line.split()[2] for line in said] == ["nexus.damaged", "nexus.just_under"]
    assert "0.6100" in said[0] and "REINDEX INDEX CONCURRENTLY" in said[0]
    warned = [e for e in logs if e["event"] == "pg_major_hnsw_low_on_source"]
    assert [(e["log_level"], e["index"]) for e in warned] == [
        ("warning", "nexus.damaged"), ("warning", "nexus.just_under"),
    ]
    # The success message is read back from the record on disk, so it is there after a resume too.
    assert "nexus.damaged in nexus (0.6100), nexus.just_under in nexus (0.9499)" in result.message
    assert "nexus.at_the_bar" not in result.message and "nexus.sound" not in result.message


def test_a_failed_verdict_folds_the_poor_indexes_into_the_failure_and_says_nothing_was_kept(root, steps):
    steps.verdict = verdict(
        unmeasured("nexus.chunks", "3 != 2", check="counts"),
        probes=(probe("nexus.damaged", baseline=0.61, recall=0.60),),
    )

    result = upgrade(root, steps).run()

    assert not result.ok
    assert "already under 0.95 on PostgreSQL 17: nexus.damaged in nexus (0.6100)" in result.message
    assert not [line for line in steps.said if line.startswith("HNSW index") or "keeps it as it was" in line]


def test_every_index_with_a_low_recall_is_named_for_the_rebuild(root, steps):
    steps.verdict = verdict(*(low_recall(f"nexus.ix{i}") for i in range(12)))

    result = upgrade(root, steps).run()

    assert all(f"nexus.ix{i}:" in result.message for i in range(12)), result.message
    assert "REINDEX" in result.message and " more, all listed in " not in result.message


def test_other_failures_past_five_are_counted_and_the_full_list_is_named(root, steps):
    counts = [unmeasured(f"nexus.t{i}", "3 != 2", check="counts") for i in range(8)]
    steps.verdict = verdict(*counts, low_recall("nexus.ix"))

    result = upgrade(root, steps).run()

    assert [i for i in range(8) if f"nexus.t{i}:" in result.message] == [0, 1, 2, 3, 4], result.message
    assert "nexus.ix:" in result.message  # a low recall is named however far down it is
    assert f"and 3 more, all listed in {steps.job_dir / 'validation.json'}" in result.message


def test_a_forced_failure_names_no_rebuild(root, steps, monkeypatch):
    """The drill's variable failed the run, not the indexes: a rebuild would change nothing."""
    monkeypatch.setenv(job.FAIL_VALIDATION_ENV, "1")
    steps.verdict = verdict(low_recall())

    result = upgrade(root, steps).run()

    assert (result.ok, result.check_failed) == (False, True), result.message
    assert "Stay on 17" in result.message and "REINDEX" not in result.message


def test_the_plan_names_the_restore_space_only_while_a_restore_is_ahead(root, steps):
    need = lambda: upgrade(root, steps).plan().sizes.finalize_bytes  # noqa: E731
    assert need() == prechecks.copy_space_needed(prechecks.tree_bytes(root / "postgres"))

    assert upgrade(root, steps).run().phase == "retained"
    assert need() == prechecks.copy_space_needed(prechecks.tree_bytes(root / "postgres"))
    interrupted = state.state_path(root).read_bytes()
    state.begin_finalize(root)  # the removal started: what is left of --finalize restores nothing
    assert need() == 0
    state.state_path(root).write_bytes(interrupted)

    archive(steps, "good.dump", made=record(root).admitted_at + 1)
    assert upgrade(root, steps).finalize().phase == "finalized"
    assert need() == 0


def test_a_cluster_that_was_never_17_names_no_restore_space(root, steps):
    (root / "postgres/PG_VERSION").write_text("19")

    assert upgrade(root, steps).plan().sizes.finalize_bytes == 0


def test_a_later_attempt_that_a_precheck_refuses_keeps_the_earlier_check_failure(root, steps):
    """Nothing about the data changed, so the next attempt will likely fail the same check: the offer still warns."""
    steps.verdict = verdict(low_recall())
    assert upgrade(root, steps).run().check_failed
    steps.refusals = (prechecks.Refusal("disk", "no space", "free some"),)

    with pytest.raises(job.PgUpgradeRefused, match="no space"):
        upgrade(root, steps).run()

    assert "nexus.ix:" in upgrade(root, steps).plan().last_check_failure
    assert record(root).phase.value == "rolled_back"


def test_a_later_attempt_that_fails_a_check_of_its_own_replaces_the_earlier_one(root, steps):
    steps.verdict = verdict(low_recall("nexus.first"))
    assert upgrade(root, steps).run().check_failed
    steps.verdict = verdict(low_recall("nexus.second"))

    assert upgrade(root, steps).run().check_failed

    shown = upgrade(root, steps).plan().last_check_failure
    assert "nexus.second:" in shown and "nexus.first" not in shown


def test_check_only_leaves_the_earlier_check_failure(root, steps):
    """It attempts no upgrade."""
    steps.verdict = verdict(low_recall())
    assert upgrade(root, steps).run().check_failed

    assert upgrade(root, steps).run(check_only=True).ok

    assert "nexus.ix" in upgrade(root, steps).plan().last_check_failure


def test_failed_check_stop_keeps_the_matching_tools_until_retry(root, steps, monkeypatch):
    def start(target):
        target.mkdir()
        steps.running.add(target)

    monkeypatch.setattr(steps, "live_check", lambda: LocalSteps.live_check(steps))
    monkeypatch.setattr(steps, "_work_dir", lambda: steps.job_dir, raising=False)
    monkeypatch.setattr(steps, "init_target", start)
    monkeypatch.setattr(steps, "_pg_upgrade", lambda *a, **kw: "compatible", raising=False)
    monkeypatch.setattr(steps, "port", lambda: 5432, raising=False)
    monkeypatch.setattr("nexus.db.pg_upgrade.local_steps.unix_socket_to_tcp", lambda *a: nullcontext())
    monkeypatch.setattr(steps, "sweep_leftovers", lambda: LocalSteps.sweep_leftovers(steps))
    steps.job_dir.mkdir(parents=True, exist_ok=True)
    with monkeypatch.context() as m:
        def failed_stop(data, tree):
            raise OSError("still running")

        m.setattr(steps, "stop_server", failed_stop)
        result = upgrade(root, steps).run(check_only=True)
    target, = steps.job_dir.glob("check-*/data")
    assert target in steps.running and (steps.next_tree() / "binary").is_file()
    assert not result.ok and str(target) in result.message and str(steps.next_tree()) in result.message
    monkeypatch.setattr(steps, "live_check", lambda: "compatible")
    assert upgrade(root, steps).run(check_only=True).ok
    assert target not in steps.running and not target.exists()


@pytest.mark.parametrize("check_only", [True, False])
def test_refused_stage_does_not_touch_unowned_tree(root, steps, check_only):
    steps.hooks["stage"] = fail("unsafe staging path")
    with pytest.raises(job.PgUpgradeRefused, match="unsafe staging path"):
        upgrade(root, steps).run(check_only=check_only)
    assert "discard_staged" not in steps.names()
