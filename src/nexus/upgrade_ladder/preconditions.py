# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-185 P3.1 + P4.0b: the non-data axes as STATELESS preconditions.

Package/engine ACQUISITION, service-stack PROVISIONING (P4.0b,
nexus-6nmrc — the guided-upgrade stage-2 job: a legacy footprint needs a
target to migrate INTO), and process freshness are NOT ladder rungs
(RDR-185 Decision): they are converged by the same trigger
BEFORE the ladder walks, and their freshness is re-derived LIVE at every
invocation as an installed-vs-running/required comparison — never
recorded as independent version state (Gap-4: the second and FINAL
answer mechanism; data rungs' derived ladder position is the first).

Sourcing is ON-DISK ONLY (the Constraints contract): the engine verdict
reads the install-time provenance sidecar (``detect_engine_convergence``
— crash-loop-safe: the incident it fixes is an engine that never answers
``/version``), the process verdict reads the supervisor LEASE FILE
(version field as a comparison INPUT, not an authority), and the package
verdict reads installed package metadata. No network, no IPC.

Coalescing (the f0pmd duplicate-cycle class): converge order is package →
engine → provisioning → process, and the process verdict is RE-DERIVED
after the engine step — ``converge_engine``'s own install/restart brings up a current
supervisor whose fresh lease already compares equal, so the process step
skips its cycle naturally. One stop/start pair per invocation.

Keyword-only ``_*_fn`` parameters are injectable seams (the
``_cycle_storage_service_to_current`` test convention); defaults
reproduce production behavior.
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class PreconditionReport:
    """One axis's live verdict. NEVER persisted — that is the point."""

    name: str
    applicable: bool
    current: bool
    detail: str = ""
    actions: tuple[str, ...] = ()
    #: The user's sentence when this axis's converge action failed (the process axis's
    #: restart); the command reports it and fails an interactive run (nexus-mjmjl item 14).
    failure: str | None = None


def _default_plugin_version() -> str | None:
    """Installed conexus plugin version — the identity a session's
    ``CLAUDE_PLUGIN_ROOT`` ultimately resolves to. ``None`` when no conexus
    plugin install is detectable (no Claude Code on this box, or the plugin
    is not installed). On-disk only, per the module contract.

    Delegates to :func:`nexus.health._installed_conexus_plugin_versions`
    (reviewer Medium, nexus-2a5ij fold): that reader already tolerates both
    ``installed_plugins.json`` schema variants and multi-entry plugins — a
    third reimplementation here is the nexus-1si7z "held together by
    cross-referencing" drift class. Multiple installed versions resolve to
    the highest (best-effort numeric ordering)."""
    from nexus.health import _installed_conexus_plugin_versions  # noqa: PLC0415 — deferred to avoid import cycle

    versions = _installed_conexus_plugin_versions()
    if not versions:
        return None

    def _key(v: str) -> tuple:
        try:
            return tuple(int(p) for p in v.split("."))
        except ValueError:
            return (-1,)

    return max(versions, key=_key)


def _default_lockstep_marker() -> str | None:
    """Last CLI version the RDR-143 lockstep action CONFIRMED, read from the
    SAME marker file the SessionStart hook reads
    (``<nexus_config_dir()>/cli_lockstep_marker``; ``NX_LOCKSTEP_MARKER``
    overrides for tests, mirroring the hook). ``None`` = never confirmed or
    unreadable — a comparison INPUT, never an authority."""
    from nexus.lockstep_marker import read_marker  # noqa: PLC0415 — deferred to avoid import cycle

    return read_marker()


def _lockstep_report(
    plugin_version: str | None, marker_version: str | None
) -> PreconditionReport:
    """RDR-185 P3.0 / nexus-2a5ij: hooks/plugin lockstep freshness as a named
    STATELESS precondition — the comparison INPUTS are the installed plugin
    version and the RDR-143 lockstep marker, the same on-disk pair the
    SessionStart hook reads. Report-only by design: NO new mechanism, no
    converge action ever — acquisition is the lockstep hook/action's job,
    fired at the next SessionStart."""
    name = "plugin-lockstep"
    if plugin_version is None:
        return PreconditionReport(
            name=name, applicable=False, current=True,
            detail="no conexus plugin install detected (Claude Code absent "
                   "or plugin not installed)",
        )
    if marker_version is None:
        return PreconditionReport(
            name=name, applicable=True, current=False,
            detail=(
                f"plugin {plugin_version} installed but no lockstep marker — "
                "CLI lockstep unconfirmed (the SessionStart hook confirms it "
                "on the next Claude session)"
            ),
        )
    from nexus.lockstep_marker import UPGRADE_RETRY_MARKER  # noqa: PLC0415 — deferred to avoid import cycle

    if marker_version == UPGRADE_RETRY_MARKER:
        return PreconditionReport(
            name=name, applicable=True, current=False,
            detail=(
                f"plugin {plugin_version}: an unattended `nx upgrade` has not finished and "
                "its work is owed (it was started and did not complete, or lost the upgrade lock) — the next Claude "
                "session starts it again, or run `nx upgrade`"
            ),
        )
    if marker_version != plugin_version:
        return PreconditionReport(
            name=name, applicable=True, current=False,
            detail=(
                f"plugin {plugin_version} vs last-confirmed CLI "
                f"{marker_version} — upgrade in flight (the RDR-143 lockstep "
                "action converges it at the next Claude session)"
            ),
        )
    return PreconditionReport(
        name=name, applicable=True, current=True,
        detail=f"plugin and CLI lockstep confirmed at {plugin_version}",
    )


def _default_installed_version() -> str:
    from importlib.metadata import version  # noqa: PLC0415 — deferred; only needed on this path

    try:
        return version("conexus")
    except Exception:  # noqa: BLE001 — an unreadable install must yield a LOUD not-current verdict, not a crash
        return ""


def _default_lease(config_dir: Path) -> Any | None:
    from nexus.daemon.service_registry import ServiceRegistry, service_identity  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
    from nexus.db import service_endpoint as _service_endpoint  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost

    registry = ServiceRegistry(dir=config_dir, tier="storage_service")
    # nexus-jw44t: route through the shared discover-and-mark seam — this
    # feeds the upgrade ladder's process-currency read, and a bare
    # registry.discover() here left the evidence-gate flag unmarked
    # (review of b70990c54, Q1).
    return _service_endpoint.discover_storage_service_lease(registry, service_identity())


def _default_provisioned(config_dir: Path) -> bool:
    """ON-DISK evidence that a service stack exists for this install: the
    pg_credentials provisioning artifact (written once by nx init /
    guided-upgrade) or a configured service_url credential. File-level
    only — never a probe of a possibly-down service."""
    from nexus.config import get_credential  # noqa: PLC0415 — deferred to avoid import cycle
    from nexus.db.pg_provision import CREDENTIALS_FILENAME  # noqa: PLC0415 — deferred, circular-dep avoidance

    if (get_credential("service_url") or "").strip():
        return True
    return (config_dir / CREDENTIALS_FILENAME).exists()


def _provisioning_report(provisioned: bool) -> PreconditionReport:
    """The provisioning verdict for the service stack.

    RDR-155 P4b: the legacy-footprint census gate is gone with the
    migration machinery — the upgrade path NEVER provisions (nx init owns
    acquisition).
    Current when the on-disk provisioning artifact already exists;
    otherwise N/A, never an action.
    """
    if provisioned:
        return PreconditionReport(
            name="provisioning",
            applicable=True,
            current=True,
            detail="service stack provisioned",
        )
    return PreconditionReport(
        name="provisioning",
        applicable=False,
        current=True,
        detail="nothing to provision — acquisition is nx init's job "
               "(the upgrade path never provisions)",
    )


def _package_report(installed: str) -> PreconditionReport:
    if installed:
        return PreconditionReport(
            name="package",
            applicable=True,
            current=True,
            detail=f"conexus {installed} installed",
        )
    return PreconditionReport(
        name="package",
        applicable=True,
        current=False,
        detail=(
            "installed conexus version unreadable (package metadata probe "
            "failed) — acquisition is the lockstep action's / installer's job"
        ),
    )


def _engine_report(status: Any, *, actions: tuple[str, ...] = ()) -> PreconditionReport:
    current = (not status.applicable) or bool(status.converged)
    return PreconditionReport(
        name="engine",
        applicable=bool(status.applicable),
        current=current,
        detail=getattr(status, "reason", None) or "engine converged",
        actions=actions,
    )


def _bundle_gap(config_dir: Path) -> bool:
    """The extracted PG bundle is behind: it lacks pg_background (a local install first set up before engine 0.1.190),
    or it is a PostgreSQL 17 bundle older than the one the pinned release gives this install."""
    from nexus.daemon.binary_install import PINNED_SERVICE_TAG  # noqa: PLC0415 — deferred, as below
    from nexus.daemon.pg_bundle_refresh import bundle_outdated  # noqa: PLC0415 — deferred, keeps the cold start light

    try:
        return bundle_outdated(config_dir, PINNED_SERVICE_TAG or "")
    except Exception:  # noqa: BLE001 — a probe that cannot run is no axis
        _log.warning("pg_bundle_probe_failed", exc_info=True)
        return False


def _bundle_held_note(config_dir: Path) -> str | None:
    """Why an override-held PostgreSQL 17 bundle was left alone, or ``None``."""
    from nexus.daemon.binary_install import PINNED_SERVICE_TAG  # noqa: PLC0415 — deferred, as below
    from nexus.daemon.pg_bundle_refresh import override_held_note  # noqa: PLC0415 — deferred, keeps the cold start light

    try:
        return override_held_note(config_dir, PINNED_SERVICE_TAG or "")
    except Exception:  # noqa: BLE001 — a note that cannot be worked out is no note
        _log.warning("pg_bundle_probe_failed", exc_info=True)
        return None


def _bundle_report(config_dir: Path, *, actions: tuple[str, ...] = ()) -> PreconditionReport:
    from nexus.daemon.pg_bundle_refresh import (  # noqa: PLC0415 — deferred, keeps the cold start light
        UNPROVEN_TEXT, bundle_lacks_pg_background, refresh_applicable, swap_unproven,
    )

    gap = _bundle_gap(config_dir)
    if gap and swap_unproven(config_dir):
        behind = UNPROVEN_TEXT
    elif gap and bundle_lacks_pg_background(config_dir):
        behind = "the extracted PostgreSQL bundle lacks pg_background, so data moves stay blocked"
    else:
        behind = "the extracted PostgreSQL 17 bundle is behind the one this release takes"
    if note := _bundle_held_note(config_dir):
        actions = (*actions, note)
    return PreconditionReport(
        name="pg-bundle",
        applicable=refresh_applicable(config_dir),
        current=not gap,
        detail=behind if gap else "the PostgreSQL bundle has pg_background (or is not nexus's own)",
        actions=actions,
    )


def _pg_major_report(config_dir: Path) -> PreconditionReport:
    """Offer only a new local 17 migration. Leave recovery to the explicit command."""
    from nexus.daemon.pg_bundle_source import pg_upgrade_command  # noqa: PLC0415
    from nexus.db.pg_bundle import PgBundleSwapRefused, cluster_major  # noqa: PLC0415
    from nexus.db.pg_upgrade import state  # noqa: PLC0415

    command = pg_upgrade_command(17, config_dir)
    try:
        record, action = state.resume(config_dir)
        if action.action in (state.Action.AWAIT_FINALIZE, state.Action.FINISH_FINALIZE):
            # Upgraded. The kept copy is the user's to remove, not something `nx upgrade` still has to do.
            assert record is not None
            if action.action is state.Action.FINISH_FINALIZE:
                left = f"Removing the PostgreSQL 17 copy was interrupted: `{command} --finalize` finishes it."
            elif action.reason:
                left = (
                    "The kept PostgreSQL 17 copy is incomplete: `--rollback` cannot use it and `--finalize` refuses "
                    f"it, so the PostgreSQL bundle stays as it is. If you moved {record.data_retained_path} or "
                    f"{record.tree_retained_path}, put it back."
                )
            else:
                left = f"The PostgreSQL 17 copy is kept: after `nx backup`, `{command} --finalize` removes it."
            return PreconditionReport("pg-major", False, True, f"PostgreSQL 19 upgrade is done. {left}")
        if action.reason or (record and record.phase not in (state.Phase.ROLLED_BACK, state.Phase.FINALIZED)):
            phase = record.phase.value if record else "unknown"
            return PreconditionReport("pg-major", False, False, f"Recorded phase {phase}. Check {command} --status.")
        if cluster_major(config_dir) != 17:
            return PreconditionReport("pg-major", False, True)
    except (OSError, ValueError, PgBundleSwapRefused, state.MigrationStateError) as exc:
        return PreconditionReport("pg-major", False, False, f"{exc}. Check {command} --status.")
    if sys.platform == "win32":
        return PreconditionReport("pg-major", False, False, "Keep using PostgreSQL 17 until Windows support arrives.")
    return PreconditionReport("pg-major", True, False, f"PostgreSQL 17 to 19. Preview with {command}.")


def _version_key(version: str) -> tuple[int, ...] | None:
    """The leading dotted integers of *version* ("8.0.1.dev3" -> (8, 0, 1)), or None."""
    parts: list[int] = []
    for piece in version.strip().lstrip("v").split("."):
        digits = ""
        for ch in piece:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        parts.append(int(digits))
        if digits != piece:
            break
    return tuple(parts) if parts else None


def lease_is_newer(lease_version: str, installed: str) -> bool:
    """True when the service's lease names a NEWER client than this one (P0, nexus-f3yqd).

    With two clients on one box the lease is written by whichever started the service; to the
    older client a newer lease reads as a mismatch, and cycling it downgrades the service and
    flip-flops between the two. A newer lease is reported, never cycled. Unparseable versions
    are not newer (the caller keeps its mismatch rule)."""
    lease_key, installed_key = _version_key(lease_version), _version_key(installed)
    return lease_key is not None and installed_key is not None and lease_key > installed_key


def _process_report(lease: Any | None, installed: str) -> PreconditionReport:
    if lease is None:
        return PreconditionReport(
            name="process",
            applicable=True,
            current=True,
            detail="no supervised service running (nothing to cycle; upgrade never auto-spawns)",
        )
    lease_version = str(getattr(lease, "version", "") or "")
    if lease_version and installed and lease_version == installed:
        return PreconditionReport(
            name="process",
            applicable=True,
            current=True,
            detail=f"supervisor runs installed {installed}",
        )
    if lease_version and installed and lease_is_newer(lease_version, installed):
        return PreconditionReport(
            name="process",
            applicable=True,
            current=True,
            detail=(
                f"the supervisor runs {lease_version}, newer than this client's {installed}"
                " (another installed client started it); not downgrading it"
            ),
        )
    # f0pmd divergence preserved: an empty/legacy lease version cannot prove
    # currency — fail TOWARD stale (a bounded cycle beats a stale supervisor).
    return PreconditionReport(
        name="process",
        applicable=True,
        current=False,
        detail=(
            f"supervisor lease version {lease_version or 'unknown'!s} != "
            f"installed {installed or 'unknown'} — stale process"
        ),
    )


def check_preconditions(
    *,
    config_dir: Path,
    _engine_detect_fn: Callable[[], Any] | None = None,
    _lease_fn: Callable[[], Any | None] | None = None,
    _installed_version_fn: Callable[[], str] | None = None,
    _provisioned_fn: Callable[[], bool] | None = None,
    _plugin_version_fn: Callable[[], str | None] | None = None,
    _lockstep_marker_fn: Callable[[], str | None] | None = None,
    _plan_library_fn: Callable[[], tuple[int, int]] | None = None,
) -> list[PreconditionReport]:
    """READ-ONLY live verdicts for every precondition axis.

    Stateless by construction: every call re-reads the sidecar, the lease
    file, and package metadata. Never probes a process.

    NOT YET WIRED to a production surface (P3 validator gap 4 — the
    docstring used to overclaim "the doctor/dry-run shape"): the
    doctor-visible precondition line is the .22 follow-on bead's scope.
    ``converge_preconditions`` is what the trigger calls today.
    """
    from nexus.upgrade_finish import detect_engine_convergence  # noqa: PLC0415 — deferred to avoid import cost

    engine_detect = (
        _engine_detect_fn
        if _engine_detect_fn is not None
        else (lambda: detect_engine_convergence(config_dir))
    )
    lease_fn = _lease_fn if _lease_fn is not None else (lambda: _default_lease(config_dir))
    installed_fn = (
        _installed_version_fn if _installed_version_fn is not None else _default_installed_version
    )

    provisioned_fn = (
        _provisioned_fn if _provisioned_fn is not None else (lambda: _default_provisioned(config_dir))
    )

    plugin_fn = (
        _plugin_version_fn if _plugin_version_fn is not None else _default_plugin_version
    )
    marker_fn = (
        _lockstep_marker_fn if _lockstep_marker_fn is not None else _default_lockstep_marker
    )

    installed = installed_fn() or ""
    return [
        _package_report(installed),
        _engine_report(engine_detect()),
        _provisioning_report(provisioned_fn()),
        _process_report(lease_fn(), installed),
        _lockstep_report(plugin_fn(), marker_fn()),
    ]


def _plan_library_report(
    converge_fn: Callable[[], tuple[int, int]] | None = None,
) -> PreconditionReport:
    """Converge the plan library against the templates this build ships.

    A STATELESS axis, which is why it belongs here and not on the ladder:
    the ladder records a rung complete forever, but plan-library drift
    RECURS — every release that edits a template re-opens it. Re-deriving
    each upgrade is exactly right.

    This exists because the drift was invisible and the remedy was opt-in.
    The seed loader was insert-only, so an install that had ever been
    seeded could never receive a corrected template; on this project's own
    box that meant two templates missing and nine rows drifted since April
    2026, with nx_answer's single-query fast path unreachable in production
    the whole time (nexus-f1mbo). Making the user run a command to get a
    correct library only helps users who already know theirs is wrong.

    Failure is non-fatal and reported: a stale plan library degrades
    retrieval, it does not break the install, and an upgrade must not be
    blocked by it.
    """
    if converge_fn is None:
        def converge_fn() -> tuple[int, int]:  # noqa: WPS440 — local default
            from nexus.commands.catalog import seed_plan_templates  # noqa: PLC0415 — deferred to avoid import cost

            summary = seed_plan_templates(reconcile=True)
            return summary.inserted, summary.updated

    try:
        inserted, updated = converge_fn()
    except Exception as exc:  # noqa: BLE001 — non-fatal axis; reported, never blocks the upgrade
        _log.warning("precondition_plan_library_failed", error=str(exc))
        return PreconditionReport(
            name="plan-library",
            applicable=True,
            current=False,
            detail=f"could not reconcile ({exc}); run `nx answer-plan reseed`",
        )

    if not inserted and not updated:
        return PreconditionReport(
            name="plan-library",
            applicable=True,
            current=True,
            detail="templates match the shipped set",
        )
    return PreconditionReport(
        name="plan-library",
        applicable=True,
        current=True,
        detail=f"reconciled ({inserted} inserted, {updated} rewritten)",
        actions=(f"reconciled plan library: {inserted} inserted, {updated} rewritten",),
    )


def converge_preconditions(
    *,
    config_dir: Path,
    allow_engine_install: bool = True,
    allow_process_cycle: bool = True,
    auto_mode: bool = True,
    _engine_detect_fn: Callable[[], Any] | None = None,
    _engine_converge_fn: Callable[[], list[str]] | None = None,
    _lease_fn: Callable[[], Any | None] | None = None,
    _installed_version_fn: Callable[[], str] | None = None,
    _cycle_fn: Callable[[], str | None] | None = None,
    _provisioned_fn: Callable[[], bool] | None = None,
    _plugin_version_fn: Callable[[], str | None] | None = None,
    _lockstep_marker_fn: Callable[[], str | None] | None = None,
    _plan_library_fn: Callable[[], tuple[int, int]] | None = None,
) -> list[PreconditionReport]:
    """Converge stale axes in order: package (report-only) → engine →
    process (re-derived AFTER the engine step; see module docstring for
    the coalescing argument).

    ``allow_engine_install=False`` (the ``--auto`` form) installs nothing here.
    Since P0 (nexus-f3yqd) the root-level finisher (``check_version_transition``,
    which fires before this stage) only REPORTS a stale engine under ``--auto``
    too, so neither trigger installs or restarts it in the hook's run: a stale
    engine waits for a person's ``nx upgrade``, and ``nx doctor`` names it.
    ``allow_process_cycle=False`` (``--auto``, the lockstep hook's unattended
    run, ``--skip-t3``) reports a stale process and restarts nothing.

    Coalescing is the HAPPY-PATH property: a failed engine restart (or a
    start that returns a stale still-alive lease) leaves the process
    verdict stale and the process step fires its own BOUNDED second cycle
    — idempotent, never a loop (every step re-derives; nothing retries
    in-invocation).
    """
    from nexus.upgrade_finish import converge_engine, detect_engine_convergence  # noqa: PLC0415 — deferred to avoid import cost
    from nexus.upgrade_ladder.unattended import env_unattended as _env_unattended  # noqa: PLC0415 — deferred, keeps the cold start light

    engine_detect = (
        _engine_detect_fn
        if _engine_detect_fn is not None
        else (lambda: detect_engine_convergence(config_dir))
    )
    engine_converge = (
        _engine_converge_fn
        if _engine_converge_fn is not None
        else (lambda: converge_engine(config_dir, unattended=_env_unattended()))
    )
    lease_fn = _lease_fn if _lease_fn is not None else (lambda: _default_lease(config_dir))
    installed_fn = (
        _installed_version_fn if _installed_version_fn is not None else _default_installed_version
    )

    def _default_cycle() -> str | None:
        from nexus.commands.upgrade import _cycle_storage_service_to_current  # noqa: PLC0415 — deferred to avoid import cycle

        # The command's own mode: an interactive upgrade says what the restart is doing and
        # gets its failure back, so a start that fails here is not silent (nexus-mjmjl).
        return _cycle_storage_service_to_current(auto_mode=auto_mode)

    cycle_fn = _cycle_fn if _cycle_fn is not None else _default_cycle

    provisioned_fn = (
        _provisioned_fn if _provisioned_fn is not None else (lambda: _default_provisioned(config_dir))
    )

    installed = installed_fn() or ""
    reports = [_package_report(installed)]

    engine_status = engine_detect()
    engine_actions: tuple[str, ...] = ()
    # nexus-f3yqd.2.23: an install whose extracted PG bundle lacks pg_background is its own axis. A
    # converged engine does not make it current, so the engine step runs for it too (converge_engine
    # replaces the bundle on a pinned engine), and `nx upgrade` reaches it after the --auto pass has
    # consumed the version stamp.
    bundle_gap = _bundle_gap(config_dir)
    if engine_status.applicable and (not engine_status.converged or bundle_gap) and allow_engine_install:
        engine_actions = tuple(engine_converge())
        for line in engine_actions:
            _log.info("precondition_engine_action", action=line)
    reports.append(_engine_report(engine_status, actions=() if engine_status.converged else engine_actions))
    reports.append(_bundle_report(config_dir, actions=engine_actions if engine_status.converged else ()))

    # Provisioning: REPORT-ONLY post-P4b — nx init owns acquisition; the
    # upgrade path never provisions (the legacy-footprint acquisition leg
    # died with the migration machinery).
    reports.append(_provisioning_report(provisioned_fn()))

    # Process: RE-DERIVE after the engine step — a fresh lease read sees the
    # supervisor converge_engine just restarted, coalescing the cycles.
    # allow_process_cycle=False (--skip-t3): verdicts still computed and
    # reported; the cycle action is suppressed per the flag's fast-T2-only
    # contract (P3 review Medium).
    process = _process_report(lease_fn(), installed)
    if not process.current and allow_process_cycle:
        failure = cycle_fn()
        process = _process_report(lease_fn(), installed)  # re-derive post-cycle
        process = PreconditionReport(
            name=process.name,
            applicable=process.applicable,
            # A failed restart can leave no lease, which reads as "nothing to cycle":
            # the cycle's own verdict decides, not the absence of a stale lease.
            current=process.current and failure is None,
            detail=process.detail if failure is None else "the restart failed (reported at the end)",
            actions=() if failure else ("cycled supervised service to the installed version",),
            failure=failure,
        )
    reports.append(process)

    # Plugin/CLI lockstep (nexus-2a5ij): REPORT-ONLY, deliberately last and
    # never converged here — the RDR-143 SessionStart hook/action owns
    # acquisition; this surface only makes the skew visible alongside the
    # other axes instead of leaving it a hook-log-only fact.
    plugin_fn = (
        _plugin_version_fn if _plugin_version_fn is not None else _default_plugin_version
    )
    marker_fn = (
        _lockstep_marker_fn if _lockstep_marker_fn is not None else _default_lockstep_marker
    )
    reports.append(_lockstep_report(plugin_fn(), marker_fn()))

    # Plan library: converged LAST, after the engine and process axes, since
    # reconciling needs a live service to talk to.
    reports.append(_plan_library_report(_plan_library_fn))
    return reports


# ── waiting for a restarting engine (nexus-f3yqd.5) ─────────────────────────────────────────────────────

#: The longest wait for a local engine to come back, in seconds: a restart from another shell was back in
#: 4 s in marlowe's rehearsal; a respawn by the supervisor can take tens of seconds.
LOCAL_ENGINE_WAIT_S: float = 120.0
#: A managed service has no lease to watch: the wait is a pause, then a retry.
MANAGED_ENGINE_PAUSE_S: float = 15.0


def engine_may_return() -> bool:
    """Whether an engine-away error is worth a wait: a managed service is always expected back, and a local
    engine only when this process has reached it before (a lease resolved). An engine that was never
    there is not waited for."""
    from nexus.config import is_local_mode  # noqa: PLC0415 — deferred, keeps the registry import cheap
    from nexus.db.service_endpoint import has_ever_resolved_lease  # noqa: PLC0415 — deferred

    return not is_local_mode() or has_ever_resolved_lease()


def engine_wait_budget() -> float:
    """How long one wait lasts on this install."""
    from nexus.config import is_local_mode  # noqa: PLC0415 — deferred

    return LOCAL_ENGINE_WAIT_S if is_local_mode() else MANAGED_ENGINE_PAUSE_S


def _engine_healthy(base_url: str, *, timeout_s: float = 2.0) -> bool:
    """The supervisor's own identity probe on the lease's endpoint: ``/health`` answers 200 with the
    storage service's body, not merely something on the port."""
    from urllib.parse import urlsplit  # noqa: PLC0415 — stdlib

    from nexus.daemon.service_registry import _probe_health_identity  # noqa: PLC0415 — the one health probe

    parts = urlsplit(base_url)
    if not parts.hostname or not parts.port:
        return False
    return _probe_health_identity(parts.hostname, parts.port, timeout=timeout_s)


def wait_for_engine(
    budget_s: float, *, clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None,
    lease: Callable[[], tuple[str | None, str | None]] | None = None,
    healthy: Callable[[str], bool] = _engine_healthy,
) -> bool:
    """Wait up to *budget_s* until the engine serves again; True when it does. A local engine serves when the
    lease names it AND it answers ``/health``: a dead engine's lease stays fresh for a few seconds after a
    crash, so a lease alone is not proof. A managed service is paused for, then retried."""
    import time  # noqa: PLC0415 — stdlib

    from nexus.config import is_local_mode  # noqa: PLC0415 — deferred
    from nexus.db.service_endpoint import discover_lease  # noqa: PLC0415 — deferred

    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    if not is_local_mode():
        sleep(budget_s)
        return True
    lease = lease or discover_lease
    deadline = clock() + budget_s
    while True:
        url, _token = lease()
        if url and healthy(url):
            return True
        if clock() >= deadline:
            return False
        sleep(min(1.0, max(0.0, deadline - clock())))
