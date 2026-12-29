# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx daemon service pg-upgrade``: upgrade a managed local cluster (nexus-j738q).

The explicit command and the attended upgrade share a plan and job interface.
Pre-17 clusters use the separate pg_cluster_upgrade path.
"""
from __future__ import annotations

import json
import os
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import click
import structlog
from yaml import YAMLError

from nexus import config as _config
from nexus.bounded_subprocess import run_bounded
from nexus.commands._help_links import link_epilog
from nexus.progress.step_report import heartbeat_paused

_log = structlog.get_logger(__name__)

_SERVICE_VERB_TIMEOUT_S: float = 600.0


def _nx_service(verb: str, config_dir: Path) -> int:
    """Run ``nx daemon service <verb> --config-dir <dir>``; return its exit code.

    The child gets no ``PGPASSWORD``: the service must not inherit one.
    """
    from nexus.commands.daemon import _resolve_nx_bin  # noqa: PLC0415 — deferred: daemon.py imports this module

    env = {k: v for k, v in os.environ.items() if k != "PGPASSWORD"}
    argv = [*_resolve_nx_bin(), "daemon", "service", verb, "--config-dir", str(config_dir)]
    return run_bounded(argv, timeout=_SERVICE_VERB_TIMEOUT_S, env=env, stdout=None, stderr=None).returncode


def _job() -> ModuleType:
    """Load the major job only when the selected mode needs it."""
    return import_module("nexus.db.pg_upgrade.job")


def _major(root: Path, *, status: bool, check_only: bool, apply: bool, rollback: bool,
           discard: bool, discard_kept: bool, finalize: bool, backup: Path | None) -> None:
    from nexus.daemon.pg_bundle_source import pg_upgrade_command  # noqa: PLC0415 — defer until invocation
    from nexus.db.pg_upgrade.status import read_status  # noqa: PLC0415 — defer until invocation

    job = _job()
    try:
        if status:
            snapshot = job.status(root)
            fields = ("phase", "started_at", "updated_at", "job_alive", "retained_until", "finalize_ready", "reason",
                      "reclaimable_bytes")
            click.echo(json.dumps({**read_status(root), "job": {k: getattr(snapshot, k) for k in fields}}, default=str))
            return
        if rollback:
            result = job.rollback(root, discard_writes=discard, progress=click.echo)
        elif discard_kept:
            from nexus.upgrade_ladder.unattended import env_unattended, is_unattended  # noqa: PLC0415

            if env_unattended() or is_unattended() or not _attended():
                raise click.ClickException("--discard-kept requires an interactive terminal and confirmation.")
            result = job.discard_kept(root, confirm=_confirm_discard_kept)
        elif finalize:
            result = job.finalize(root, backup=backup, progress=click.echo)
        elif apply or check_only:
            result = job.run(root, check_only=check_only, progress=click.echo)
        else:
            plan = job.plan(root)
            _show_plan(plan)
            if any(not ok for _, ok, _ in plan.prechecks):
                raise click.ClickException("Prechecks failed")
            # These two commands are for a start from 17. In any recorded phase "Next action" names what to run.
            if plan.current_major != plan.target_major and plan.state in (None, "rolled_back"):
                cmd = pg_upgrade_command(17, root)
                click.echo(f"{cmd} --check-only")
                click.echo(f"{cmd} --apply")
            return
    except job.PgUpgradeRefused as exc:
        raise click.ClickException(f"{exc.code}: {exc.message}") from None
    _show_result(result, job, root)


def _confirm_discard_kept(targets: tuple[tuple[Path, int], ...]) -> bool:
    click.echo("--discard-kept leaves PostgreSQL 17 in place after rollback. "
               "--finalize removes the retained PostgreSQL 17 copy after a move to 19.")
    for path, size in targets:
        click.echo(f"  {path}  ({size} bytes)")
    click.echo("You will permanently lose any writes stored only in the PostgreSQL 19 copy.")
    with heartbeat_paused():
        return click.confirm("Delete the listed files?", default=False)


def _show_plan(plan: Any) -> None:
    from nexus.health import _human_bytes  # noqa: PLC0415 — defer: health is heavy

    sizes = plan.sizes
    click.echo(f"PostgreSQL {plan.current_major} to {plan.target_major}, phase {plan.state or 'not started'}")
    click.echo(f"Disk: data {_human_bytes(sizes.data_bytes)}, free {_human_bytes(sizes.free_bytes)}, "
               f"peak {_human_bytes(sizes.copy_peak_bytes)}, reclaimable {_human_bytes(sizes.reclaimable_bytes)}")
    if sizes.finalize_bytes:
        click.echo(f"--finalize later needs about {_human_bytes(sizes.finalize_bytes)} free under the config "
                   "directory, to restore the backup into a scratch cluster.")
    # .15 spike 0 [66481], 918 MB in 2.5 to 3.9 s. Excludes validation and startup.
    scale = sizes.data_bytes / 918_000_000
    click.echo(f"Copy estimate {2.5 * scale:.1f}–{3.9 * scale:.1f} seconds at lab speed, excluding validation and startup.")
    for name, ok, detail in plan.prechecks:
        click.echo(f"{name} {'OK' if ok else 'FAILED'}: {detail}")
    click.echo(f"Next action: {plan.next_action}")
    if plan.last_check_failure:
        click.echo(f"An earlier attempt failed a check of the PostgreSQL 19 copy:\n{plan.last_check_failure}")


def _kept_copy_line(job: ModuleType, root: Path) -> str:
    """What the PostgreSQL 19 copy a rollback left costs, and what removes it; empty when there is none."""
    from nexus.health import _human_bytes  # noqa: PLC0415 — defer: health is heavy

    if not (size := job.status(root).reclaimable_bytes):
        return ""
    return (f"The PostgreSQL 19 copy holds {_human_bytes(size)} of disk. The next --apply removes it just before "
            "it copies. To stay on 17 and reclaim space, stop the service and both clusters before using --discard-kept.")


def _show_result(result: Any, job: ModuleType, root: Path) -> None:
    if result.smoke_omitted_groups:
        click.echo("Smoke checks omitted: " + ", ".join(result.smoke_omitted_groups))
    kept = _kept_copy_line(job, root) if result.phase == "rolled_back" else ""
    if not result.ok:
        error = click.ClickException("\n".join(filter(None, (f"{result.phase}: {result.message}", kept))))
        error.check_failed = result.check_failed  # for _name_apply_as_remedy
        raise error
    click.echo(f"{result.phase}: {result.message}")
    if kept:
        click.echo(kept)


def _attended() -> bool:
    return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())


def offer_pg_major(*, dry_run: bool, auto_mode: bool, skip_t3: bool, assume_yes: bool) -> None:
    """Run outside the best-effort precondition catch so migration failures stop the ladder."""
    from nexus.daemon.pg_bundle_refresh import engine_busy_reason  # noqa: PLC0415
    from nexus.upgrade_ladder.preconditions import _pg_major_report  # noqa: PLC0415
    from nexus.upgrade_ladder.unattended import env_unattended, is_unattended  # noqa: PLC0415

    def pending(detail: str) -> None:
        # Both detached hooks discard stdout and retain stderr in their logs.
        click.echo(f"Precondition [pg-major] pending: {detail}",
                   err=auto_mode or env_unattended() or is_unattended())

    try:
        if not _config.is_local_mode():
            return
        root = _config.nexus_config_dir()
    except (OSError, ValueError, YAMLError):
        _log.warning("pg_major_config_unavailable", exc_info=True)
        return
    report = _pg_major_report(root)
    if report.current:
        # A finished upgrade that still keeps the 17 copy says so to a person, never to the session hooks.
        if report.detail and not auto_mode:
            click.echo(f"Precondition [pg-major] done: {report.detail}")
        return
    if (not report.applicable or auto_mode or dry_run or skip_t3 or assume_yes
            or env_unattended() or is_unattended() or not _attended()):
        pending(report.detail)
        return
    if busy := engine_busy_reason(root):
        pending(f"{busy}. {report.detail}")
        return
    job = _job()
    try:
        plan = job.plan(root)
    except job.PgUpgradeRefused as exc:
        pending(f"{exc.code}: {exc.message}. {report.detail}")
        return
    if plan.current_major != 17 or plan.target_major != 19 or plan.state not in (None, "rolled_back"):
        pending("Cluster state changed. Check nx daemon service pg-upgrade --status.")
        return
    _show_plan(plan)
    if any(not ok for _, ok, _ in plan.prechecks):
        pending(report.detail)
        return
    click.echo("Search, indexing, memory, scratch and tuples stop during migration. "
               "The old cluster stays on disk until finalization.")
    with heartbeat_paused():  # the answer takes as long as it takes: nothing is redrawn over the prompt
        consented = click.confirm("Upgrade PostgreSQL 17 to 19?", default=False)
    if not consented:
        pending(report.detail)
        return
    try:
        try:
            result = job.run(root, progress=click.echo)
        except job.PgUpgradeRefused as exc:
            raise click.ClickException(f"{exc.code}: {exc.message}") from None
        _show_result(result, job, root)
    except BaseException as exc:
        _name_apply_as_remedy(exc, root)
        raise


def _name_apply_as_remedy(exc: BaseException, root: Path) -> None:
    """A run that leaves an upgrade recorded is finished by ``--apply``: ``nx upgrade`` offers only a fresh start,
    so the step reporter must not tell the user to run it again. A run whose check of the copy failed is offered
    again, and the same data fails the same check: the way to the other steps is to say no."""
    if getattr(exc, "check_failed", False):
        exc.remedy = (
            "To run the other upgrade steps, run `nx upgrade` again and answer n at the PostgreSQL prompt."
        )
        return
    from nexus.daemon.pg_bundle_source import pg_upgrade_command  # noqa: PLC0415 — defer until a failure
    from nexus.db.pg_upgrade import state  # noqa: PLC0415 — defer until a failure

    try:
        record = state.read_state(root)
    except state.MigrationStateError:
        return  # the failure itself names the unreadable record
    if record is not None and record.phase not in (state.Phase.ROLLED_BACK, state.Phase.FINALIZED):
        apply = f"`{pg_upgrade_command(17, root)} --apply`"
        exc.remedy = (
            f"Run {apply} to finish the rollback, and again after it to upgrade."
            if record.phase is state.Phase.ROLLING_BACK else f"Run {apply} to finish the PostgreSQL upgrade."
        )


@click.command(
    "pg-upgrade",
    epilog="\n\n".join((
        link_epilog("Upgrading PostgreSQL 17 to 19", "runbooks/local-pg17-to-19.md"),
        link_epilog("Upgrading a local cluster older than PostgreSQL 17", "runbooks/local-cluster-older-than-pg17.md"),
    )),
)
@click.option(
    "--old-bin",
    "old_bin",
    required=False,
    type=click.Path(path_type=Path, file_okay=False),
    help="The bin/ directory of the PostgreSQL that created the cluster (its pg_ctl --version must match the "
    "cluster's PG_VERSION). If that PostgreSQL is gone, install the same major version first.",
)
@click.option("--check-only", is_flag=True, help="Check readiness without cutover. Below 17, run pg_upgrade --check.")
@click.option("--apply", "do_apply", is_flag=True, help="Start or resume the upgrade. Below 17, stop the service first.")
@click.option("--status", is_flag=True, help="Read local upgrade status as JSON.")
@click.option("--rollback", is_flag=True, help="Restore the retained PostgreSQL 17 cluster.")
@click.option("--discard-writes-since-upgrade", "discard", is_flag=True,
              help="Allow rollback to discard writes made after PostgreSQL 19 admission.")
@click.option("--discard-kept", is_flag=True,
              help="After rollback to 17, permanently delete the kept PostgreSQL 19 files with confirmation. "
                   "Stop the service and both clusters first.")
@click.option("--finalize", is_flag=True, help="Verify a backup and remove the retained PostgreSQL 17 copy.")
@click.option("--backup", type=click.Path(path_type=Path, dir_okay=False), help="Archive to verify with --finalize.")
@click.option("--config-dir", "config_dir_str", default=None, help="Config directory override.")
def pg_upgrade_cmd(old_bin: Path | None, status: bool, check_only: bool, do_apply: bool, config_dir_str: str | None,
                   rollback: bool, discard: bool, discard_kept: bool, finalize: bool, backup: Path | None) -> None:
    """Upgrade PostgreSQL 17 to 19 on Linux, macOS or Windows x64. By default print a dry run.

    Below 17, supply --old-bin for the separate upgrade to 17. That path
    holds the storage service's spawn lock until service startup. It refuses
    while the storage service or the old PostgreSQL server is running and
    stops neither. Run once against a real pre-17 cluster on Linux, not yet
    with the service start; copy the data directory first.
    """
    if sum((status, check_only, do_apply, rollback, discard_kept, finalize)) > 1:
        raise click.UsageError("Choose one of --status, --check-only, --apply, --rollback, --discard-kept or --finalize")
    if discard and not rollback:
        raise click.UsageError("--discard-writes-since-upgrade requires --rollback")
    if backup is not None and not finalize:
        raise click.UsageError("--backup requires --finalize")
    if old_bin is not None and (status or rollback or discard_kept or finalize):
        raise click.UsageError("--old-bin is only for a pre-17 dry run, --check-only or --apply")

    from nexus.db.pg_bundle import PgBundleSwapRefused, cluster_major  # noqa: PLC0415 — defer until invocation
    from nexus.db.pg_upgrade.state import state_path  # noqa: PLC0415 — defer until invocation

    config_dir = Path(config_dir_str) if config_dir_str else _config.nexus_config_dir()
    recorded = os.path.lexists(state_path(config_dir))
    if old_bin is None:
        if not (recorded or rollback or discard_kept or finalize or status):
            try:
                major = cluster_major(config_dir)
            except PgBundleSwapRefused as exc:
                raise click.ClickException(str(exc)) from None
            if major is None or major < 17:
                raise click.UsageError("Missing option '--old-bin'.")
        _major(config_dir, status=status, check_only=check_only, apply=do_apply, rollback=rollback,
               discard=discard, discard_kept=discard_kept, finalize=finalize, backup=backup)
        return
    if recorded:
        raise click.ClickException("A major upgrade record exists. Inspect --status before using --old-bin.")
    from nexus.db.pg_cluster_upgrade import (  # noqa: PLC0415 — deferred: CLI startup cost, this command only
        ClusterUpgrade,
        PgUpgradeFailed,
        PgUpgradeRefused,
        build_plan,
    )

    try:
        plan = build_plan(config_dir, old_bin, require_no_old_dir=not check_only)
        upgrade = ClusterUpgrade(plan, say=click.echo, service=_nx_service)
        if do_apply:
            upgrade.apply()
        elif check_only:
            upgrade.check_only()
        else:
            upgrade.dry_run()
    except (PgUpgradeRefused, PgUpgradeFailed) as exc:
        raise click.ClickException(str(exc)) from None
