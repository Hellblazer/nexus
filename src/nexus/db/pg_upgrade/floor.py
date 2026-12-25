# SPDX-License-Identifier: AGPL-3.0-or-later
"""The oldest PostgreSQL the engine boots on, and what a local cluster made by an older one is told: the start
refusal (nexus-hck2c) and the ``nx doctor`` row (nexus-90flw). ``pg_provision`` and ``health`` re-export both."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from nexus.health import HealthResult

_log = structlog.get_logger(__name__)

#: The file in a data directory that names the PostgreSQL major that created it.
PG_VERSION_MARKER: str = "PG_VERSION"

#: The lowest PostgreSQL major the engine boots on: service PgVersionFloor.MIN_SERVER_VERSION_NUM is this
#: times 10000 (pinned equal by tests/test_doctor_local_pg_version.py).
PG_VERSION_FLOOR: int = 17


class PgClusterBelowFloorError(RuntimeError):
    """The data directory was created by a PostgreSQL major below the engine's floor (nexus-hck2c).

    Raised before ``pg_ctl start``, so the user reads the version, the floor and
    the upgrade instead of pg_ctl's "database files are incompatible with server".
    """


def refuse_cluster_below_floor(pgdata: Path, config_dir: Path | None = None) -> None:
    """Raise :class:`PgClusterBelowFloorError` when ``pgdata/PG_VERSION`` names a major below the floor.

    A missing or unreadable marker is not refused here: initdb has not run, or pg_ctl will report what is
    wrong itself. *config_dir* is named in the upgrade command; ``None`` leaves the command to its default.
    """
    try:
        text = (pgdata / PG_VERSION_MARKER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return
    head = text.split(".", 1)[0]
    if not (head.isascii() and head.isdigit()) or int(head) >= PG_VERSION_FLOOR:
        return
    from nexus.daemon.pg_bundle_source import pg_upgrade_command  # noqa: PLC0415 — db imports daemon late

    # The command comes first and the path last: the supervisor's last-error line is cut at 600 characters.
    raise PgClusterBelowFloorError(
        f"the local PostgreSQL cluster was created by PostgreSQL {text} and nexus needs {PG_VERSION_FLOOR} or "
        f"newer, so it was not started. Upgrade it with `{pg_upgrade_command(text, config_dir)}` "
        "(pg_upgrade), or move it aside and re-run nx init if you "
        "do not need its data: see 'A local cluster older than PostgreSQL 17' in "
        "https://github.com/Hellblazer/nexus/blob/main/docs/runbooks/local-cluster-older-than-pg17.md . "
        f"Data directory: {pgdata}"
    )


def check_local_pg_version(config_dir: Path | None = None) -> list[HealthResult]:
    """nexus-90flw: was the nx-managed local cluster created by a PostgreSQL the engine boots on?

    The engine refuses PostgreSQL below 17 (``event=pg_version_below_floor`` when an older server is already
    running), and an established cluster keeps whatever PostgreSQL created it; started cold from the bundle,
    ``nx`` refuses such a data directory before ``pg_ctl start`` (:func:`refuse_cluster_below_floor`).
    This row reads the data directory's ``PG_VERSION`` marker (no connection), names the version and the
    floor, and points at the upgrade.

    Not applicable (no row) where there is no bundled cluster: a virgin box, a managed Postgres (no
    ``PG_DATA``), or a data directory initdb has not filled. A marker that cannot be read gets a failing row,
    since "could not look" must not read as "fine".
    """
    from nexus.daemon.pg_bundle_source import pg_upgrade_command  # noqa: PLC0415 — db imports daemon late
    from nexus.health import HealthResult  # noqa: PLC0415 — health imports this module

    try:
        if config_dir is None:
            import nexus.config as _config  # noqa: PLC0415 — deferred to avoid circular import

            config_dir = _config.nexus_config_dir()
        from nexus.db.pg_provision import CREDENTIALS_FILENAME, _read_credentials  # noqa: PLC0415 — deferred, heavy module

        creds_path = config_dir / CREDENTIALS_FILENAME
        if not creds_path.is_file():
            return []
        pg_data = _read_credentials(creds_path).get("PG_DATA", "").strip()
        if not pg_data:
            return []
        marker = Path(pg_data) / PG_VERSION_MARKER
    except Exception as exc:  # noqa: BLE001 — best-effort: failure logged, must not crash `nx doctor`
        _log.debug("doctor_local_pg_version_check_failed", error=str(exc))
        return []
    label = "Local PostgreSQL version"
    try:
        # exists() too: a data directory that cannot be searched raises here, and that is "could not look".
        if not marker.exists():
            return []
        text = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        return [HealthResult(label=label, ok=False, detail=f"the cluster's PG_VERSION marker could not be read ({exc})")]
    head = text.split(".", 1)[0]
    if not head.isdigit():
        return [HealthResult(
            label=label, ok=False,
            detail=f"the cluster's PG_VERSION marker could not be read ({text[:40]!r}) at {marker}",
        )]
    if int(head) >= PG_VERSION_FLOOR:
        return [HealthResult(label=label, ok=True, detail=f"PostgreSQL {text} (the engine needs {PG_VERSION_FLOOR} or newer)")]
    return [HealthResult(
        label=label, ok=False,
        detail=(
            f"the bundled cluster at {pg_data} was created by PostgreSQL {text}, and a cluster keeps the version "
            f"that created it; the engine refuses below PostgreSQL {PG_VERSION_FLOOR} "
            "(event=pg_version_below_floor in the service log, or, started cold, a refusal before pg_ctl runs)"
        ),
        fix_suggestions=[
            f"upgrade the cluster to the bundle's PostgreSQL {PG_VERSION_FLOOR} (Linux and macOS): "
            f"`{pg_upgrade_command(text, config_dir)}` (a dry run; --apply upgrades), or by hand: "
            "https://github.com/Hellblazer/nexus/blob/main/docs/runbooks/local-cluster-older-than-pg17.md",
        ],
    )]
