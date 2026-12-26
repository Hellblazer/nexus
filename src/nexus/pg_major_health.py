# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only local PostgreSQL migration guidance for nx doctor."""
from __future__ import annotations

import shlex
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from nexus import config as _config
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import state

if TYPE_CHECKING:
    from nexus.health import HealthResult

_COMMAND: str = "nx daemon service pg-upgrade"


def _retained_size(root: Path, record: state.MigrationState) -> str:
    """Count the same three directories finalize removes. A retry may find only some left."""
    from nexus.db.pg_upgrade.prechecks import tree_bytes  # noqa: PLC0415 — defer disk accounting
    from nexus.health import _human_bytes  # noqa: PLC0415 — health registers this check

    total = 0
    for path in (record.data_retained_path, record.tree_retained_path, root / "service/pg17-retained"):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if record.finalize_started_at is not None:
                continue
            raise
        if not stat.S_ISDIR(mode) or path.is_mount():
            raise state.MigrationStateError(f"Cannot measure the retained copy safely at {path}")
        total += tree_bytes(path)
    return _human_bytes(total)


def _earlier_copy(root: Path) -> str:
    """A sentence on the PostgreSQL 19 copy a rollback or a dead run left, or nothing. The job's own count."""
    from nexus.db.pg_upgrade import job  # noqa: PLC0415 — defer the job's imports
    from nexus.health import _human_bytes  # noqa: PLC0415 — health registers this check

    if not (size := job.status(root).reclaimable_bytes):
        return ""
    return (f" A PostgreSQL 19 copy from an earlier run holds {_human_bytes(size)} of disk; the next `--apply` "
            "removes it just before it copies.")


def check_pg_major(config_dir: Path | None = None) -> list[HealthResult]:
    """Use the resume table first. Between swap renames PG_VERSION can be absent or already 19."""
    from nexus.daemon.pg_bundle_source import pg_upgrade_command  # noqa: PLC0415 — defer CLI imports
    from nexus.health import HealthResult  # noqa: PLC0415 — health registers this check

    root = (config_dir if config_dir is not None else _config.nexus_config_dir()).absolute()
    named = f"--config-dir {shlex.quote(str(root))}"
    status = f"Check `{_COMMAND} --status {named}`."

    def warn(detail: str, fix: str) -> list[HealthResult]:
        return [HealthResult(label="PostgreSQL major upgrade", ok=False, warn=True,
                             detail=detail, fix_suggestions=[fix])]

    try:
        record, plan = state.resume(root)
        if plan.reason:
            return warn(plan.reason, status)
        if record is None or record.phase in (state.Phase.ROLLED_BACK, state.Phase.FINALIZED):
            if pg_bundle.cluster_major(root) != 17:
                return []
            if sys.platform == "win32":
                return warn("PostgreSQL 19 migration is not available on Windows yet.",
                            "Keep using PostgreSQL 17 until Windows support arrives.")
            return warn(f"The local cluster still uses PostgreSQL 17. PostgreSQL 19 is available.{_earlier_copy(root)}",
                        f"Run `nx upgrade` when the engine is idle or preview the plan with `{pg_upgrade_command(17, root)}`.")

        if plan.action in (state.Action.AWAIT_FINALIZE, state.Action.FINISH_FINALIZE):
            size = _retained_size(root, record)
            finish = f"`{_COMMAND} --finalize {named}`"
            if plan.action is state.Action.FINISH_FINALIZE:
                fix = f"{status} If interrupted, finish removing the old copy with {finish}."
            else:
                fix = (f"After a successful `nx backup` on PostgreSQL 19, {finish} verifies the backup "
                       "and removes the old copy. Add --backup PATH to select the archive.")
            return warn(f"The retained PostgreSQL 17 copy holds {size} on disk.", fix)

        command = "--rollback" if plan.action is state.Action.ROLL_BACK else "--apply"
        return warn(f"The PostgreSQL upgrade recorded phase {record.phase.value}.{_earlier_copy(root)}",
                    f"{status} If the job stopped, resume with `{_COMMAND} {command} {named}`.")
    except (state.MigrationStateError, pg_bundle.PgBundleSwapRefused, OSError, ValueError) as exc:
        return warn(f"Cannot verify the PostgreSQL upgrade ({exc}).", status)
