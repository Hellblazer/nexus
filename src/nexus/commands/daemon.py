# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx daemon`` command group — manage the storage daemons.

Sub-groups: ``service``
(engine-service binary + local Postgres; serves T2 + T3), and
``aspect-worker``. RDR-155 P4b: the ``t3`` sub-group (managed
``chroma run`` subprocess) is retired — the Java storage service serves
T3 in every mode.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess

# TEST SEAM (nexus-9p6sv): patch THIS, never the stdlib module's Popen --
# a process-global Popen mock breaks concurrent subprocess.run callers in
# the same worker (service_registry.process_state's `ps` probe). Same seam
# idiom as storage_service_daemon._popen.
_popen = subprocess.Popen
import sys
import threading
import time
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape as _xml_escape

import click
import structlog

from nexus.commands._help_links import MIGRATION_RUNBOOK_EPILOG
from nexus import config as _config
from nexus.bounded_subprocess import run_bounded
from nexus.util.nx_argv import nx_argv

if TYPE_CHECKING:
    from nexus.daemon.replace_quiesce import SharedQuiesce
    from nexus.daemon.service_registry import LeaseRecord, ServiceRegistry

_log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Top-level group
# ---------------------------------------------------------------------------


@click.group("daemon")
def daemon_group() -> None:
    """Manage storage daemons (service, aspect-worker)."""


# ---------------------------------------------------------------------------
# Autostart helpers (shared with future T2 install/uninstall)
# ---------------------------------------------------------------------------


# RDR-174 P2.1 (nexus-y2yj6): the storage SERVICE tier (engine-service binary +
# local Postgres; serves T2 + T3). Mirrors the T2/T3 autostart-unit identity.
_SERVICE_PLIST_NAME = "com.nexus.service.plist"
_SERVICE_SERVICE_NAME = "nexus-service.service"
# T2 autostart-unit IDENTITY. The T2 DAEMON is gone (nexus-i711w Stage 2
# sub-stage B), but these OUTLIVE it deliberately: an install upgraded from a
# version that ran `nx daemon t2 install --autostart` still has a launchd/
# systemd unit on disk, and upgrade_finish's stray-unit leg needs this identity
# to FIND and REMOVE it. Delete these only once no supported upgrade path can
# still be carrying such a unit — otherwise the stale unit lingers forever,
# firing a `nx daemon t2 start` that no longer exists on every boot.
_T2_PLIST_NAME = "com.nexus.t2.plist"
_T2_SERVICE_NAME = "nexus-t2.service"
_T2_LAUNCHD_LABEL = "com.nexus.t2"


_SERVICE_LAUNCHD_LABEL = "com.nexus.service"


def _autostart_platform() -> str:
    """Indirection point so tests can stub the platform."""
    return sys.platform


def _autostart_install_dir() -> Path:
    platform = _autostart_platform()
    if platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents"
    if platform.startswith("linux"):
        return Path.home() / ".config" / "systemd" / "user"
    if platform == "win32":
        # RDR-224 (nexus-f9bgu.23): the kept copy of the Task Scheduler task
        # definition. Home-relative, like the other two, so the test HOME fence
        # redirects it.
        return Path.home() / "AppData" / "Local" / "nexus" / "autostart"
    raise click.ClickException(
        f"Autostart is not supported on platform {platform!r}; supported "
        "platforms are macOS (launchd), Linux (systemd user units) and "
        "Windows (a Task Scheduler logon task)."
    )


def _autostart_log_dir() -> Path:
    platform = _autostart_platform()
    if platform == "darwin":
        return Path.home() / "Library" / "Logs"
    if platform == "win32":
        return Path.home() / "AppData" / "Local" / "nexus" / "logs"
    return Path.home() / ".local" / "state" / "nexus"


def _read_template(name: str) -> str:
    from importlib.resources import as_file, files  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    resource = files("nexus") / "_resources" / "daemon" / name
    with as_file(resource) as resolved:
        return Path(resolved).read_text(encoding="utf-8")


_PLIST_NX_BIN_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)<string>__NX_BIN__</string>\s*$"
)
_PLIST_CONFIG_DIR_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)<string>__CONFIG_DIR_ARGV__</string>\s*$"
)


def _substitute_plist_multi_token(
    body: str, pattern: re.Pattern[str], tokens: list[str]
) -> str:
    """Expand a single ``<string>PLACEHOLDER</string>`` line into one
    ``<string>`` element per token in *tokens*. The plist's argv arrays
    (ProgramArguments) give launchd one ``<string>`` per element; ANY
    multi-token substitution (the nx-bin fallback ``[python, "-m",
    "nexus.cli"]``, or ``--config-dir <path>`` as two tokens) must render
    as multiple siblings, never a single joined string, or posix_spawn
    fails with ENOENT / mis-parses the argument boundary."""
    out_lines: list[str] = []
    for line in body.splitlines(keepends=True):
        match = pattern.match(line.rstrip("\n"))
        if match is None:
            out_lines.append(line)
            continue
        indent = match.group("indent")
        trailing_nl = "\n" if line.endswith("\n") else ""
        for token in tokens:
            out_lines.append(
                f"{indent}<string>{_xml_escape(token)}</string>{trailing_nl}"
            )
    return "".join(out_lines)


def _render_template(
    name: str,
    *,
    nx_bin: list[str],
    log_dir: str,
    path_env: str,
    config_dir: str,
) -> str:
    """Substitute placeholders in a shipped autostart template.

    The plist substitutes ``<string>__NX_BIN__</string>`` into one
    ``<string>`` per argv token; the systemd unit's
    ``ExecStart=__NX_BIN__ ...`` line uses ``shlex.join`` so multi-token
    argvs survive systemd's whitespace-split parser.

    ``config_dir`` (nexus-cd1k0.19 review round 2, finding 4) is the
    RESOLVED ABSOLUTE config dir this install used, baked into the
    generated unit's argv as an explicit ``--config-dir <path>`` — on the
    plist side as TWO separate ``<string>`` elements (never a single
    joined string, so a directory containing a space survives launchd's
    argv array intact, mirroring ``storage_service_stack_matcher``'s own
    space-safety discipline on the matching side); on the systemd side
    via ``shlex.quote`` so the same holds through ``ExecStart``'s
    whitespace-split parser. A flagless supervisor names no directory in its
    command line, so the stack matcher can only offer it to the environment
    check (see that function's docstring) — a unit generated from this point
    on is argv-explicit, never flagless.
    """
    body = _read_template(name)
    if name.endswith(".plist"):
        body = _substitute_plist_multi_token(body, _PLIST_NX_BIN_LINE_RE, nx_bin)
        body = _substitute_plist_multi_token(
            body,
            _PLIST_CONFIG_DIR_LINE_RE,
            ["--config-dir", config_dir],
        )
    else:
        body = body.replace("__NX_BIN__", shlex.join(nx_bin))
        body = body.replace(
            "__CONFIG_DIR_ARGV__",
            shlex.join(["--config-dir", config_dir]),
        )
    return body.replace("__LOG_DIR__", log_dir).replace("__PATH_ENV__", path_env)


def _resolve_nx_bin() -> list[str]:
    """Resolve the argv prefix for invoking ``nx``.

    Returns a single-element list when ``nx`` is on ``$PATH``; falls
    back to ``[python, "-m", "nexus.cli"]`` when ``shutil.which("nx")``
    returns None. Callers must respect the token boundaries when
    rendering into platform autostart formats.

    On Windows it is always ``[python, "-m", "nexus.cli"]`` with this
    process's own interpreter (RDR-224, nexus-f9bgu.33): ``shutil.which``
    there searches the current directory first, so an ``nx.exe`` left in the
    working directory would be spawned as the supervisor. The argv is the same
    program the ``nx`` console script runs.

    On POSIX with ``nx`` off ``PATH`` (a fresh macOS login has no
    ``~/.local/bin`` on it), the ``nx`` shim ``nx self install`` writes into
    :func:`nexus.install_layout.bin_dir` comes before the interpreter form
    (nexus-wkkeq). The interpreter is the current generation's venv when the
    caller ran through that shim, and a unit that bakes it breaks once a later
    self install flips ``current`` and the gc reaps that generation; the shim
    follows ``current`` instead, as the launchd and systemd units expect.
    """
    if _autostart_platform() == "win32":
        return nx_argv()
    found = shutil.which("nx")
    if found:
        # Absolute, because the spawned daemon starts in "/" (stable_cwd): a
        # relative PATH entry would resolve against the wrong directory there.
        # Only a relative result is touched; abspath on Windows would put a
        # drive on a rooted path.
        if os.path.isabs(found) or found.startswith(("/", "\\")):
            return [found]
        try:
            return [os.path.abspath(found)]
        except OSError:
            pass
    from nexus import install_layout  # noqa: PLC0415 — deferred import — only the off-PATH fallback needs it

    try:
        shim = install_layout.bin_dir() / "nx"
        if shim.is_file() and os.access(shim, os.X_OK):
            return [str(shim)]
    except (OSError, install_layout.LayoutError):
        pass
    return [sys.executable, "-m", "nexus.cli"]


def _autostart_filename_service() -> str:
    platform = _autostart_platform()
    if platform == "darwin":
        return _SERVICE_PLIST_NAME
    if platform == "win32":
        from nexus.daemon.windows_autostart import TASK_FILENAME  # noqa: PLC0415 — deferred import — Windows-only path

        return TASK_FILENAME
    return _SERVICE_SERVICE_NAME


def _autostart_filename_t2() -> str:
    """Unit filename for the RETIRED T2 daemon — kept for stale-unit REMOVAL.

    See the _T2_* constants above: this is the identity upgrade_finish needs to
    detect and bootout a unit left behind by a pre-retirement install.
    """
    return _T2_PLIST_NAME if _autostart_platform() == "darwin" else _T2_SERVICE_NAME


def _autostart_unit_installed() -> Path | None:
    """Return the unit-file Path if the T2 autostart unit is installed, else None.

    Reuses the existing _autostart_install_dir() / _autostart_filename_t2()
    helpers as an indirection point so tests can stub them independently.
    Platform-guarded: returns None on unsupported platforms without raising.
    """
    try:
        unit_path = _autostart_install_dir() / _autostart_filename_t2()
    except click.ClickException:
        return None
    return unit_path if unit_path.exists() else None


def _service_autostart_unit_installed() -> Path | None:
    """Return the unit-file Path if the storage-SERVICE autostart unit is
    installed, else None. The service-tier sibling of
    :func:`_autostart_unit_installed` (nexus-6bmph); same stubbing seams.
    Platform-guarded: returns None on unsupported platforms without raising.
    """
    try:
        unit_path = _autostart_install_dir() / _autostart_filename_service()
    except click.ClickException:
        return None
    return unit_path if unit_path.exists() else None


def _resolved_dirs_equal(wanted: Path, baked: Path, *, windows: bool) -> bool:
    """Whether two RESOLVED config dirs name the same directory; Windows
    compares case-insensitively. The one comparison the unit-start path and the
    login-race message (nexus-iedjp) share."""
    if windows:
        return str(wanted).casefold() == str(baked).casefold()
    return wanted == baked


def _service_autostart_unit_serves(config_dir: Path) -> bool:
    """True when the storage-service autostart unit is installed AND bakes
    *config_dir* as its ``--config-dir`` (nexus-iedjp). Reads the unit file
    only, never launchctl/systemctl, and never raises: an unreadable or
    unresolvable unit is not this directory's supervisor."""
    from nexus.daemon import installer  # noqa: PLC0415 — deferred import — CLI startup cost

    try:
        unit_path = _service_autostart_unit_installed()
        if unit_path is None:
            return False
        baked = installer.autostart_unit_config_dir(unit_path).resolve()
        return _resolved_dirs_equal(
            Path(config_dir).resolve(), baked, windows=_autostart_platform() == "win32"
        )
    except (ValueError, OSError, RuntimeError):
        return False


#: Hard ceiling on each launchctl/systemctl invocation. A hung supervisor
#: command would otherwise block ensure-running forever and the Popen
#: fallback could never fire (RF-4: never trade a working spawn path for
#: zero daemons). TimeoutExpired is caught by the except below → False →
#: fallback.
_SUPERVISOR_CMD_TIMEOUT: float = 10.0


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------


def _discovery_record_pid(data: dict) -> int | None:
    """Extract the owner pid from a T2 discovery record.

    RDR-149 P2: a lease record carries the pid under ``endpoint``; a
    legacy payload carries it at the top level. Read both so ``stop`` /
    ``status`` keep working across an in-flight upgrade window.
    """
    pid = data.get("pid")
    if isinstance(pid, int):
        return pid
    endpoint = data.get("endpoint")
    if isinstance(endpoint, dict):
        ep_pid = endpoint.get("pid")
        if isinstance(ep_pid, int):
            return ep_pid
    return None


#: nexus-c0vby (GH #1405 defect 2): the honest, non-error-shaped message a
#: service-mode box sees instead of "No T2 daemon discovery file found" --
#: that message implies something is WRONG, but in service mode the T2
#: daemon never starts by design (t2_daemon.py's own
#: t2_daemon_not_started_service_mode early-return). Module-level so the
#: doctor/finish-pass action lines and this CLI message stay wordable
#: identically without copy-paste drift.
_T2_SERVICE_MODE_STATUS_MESSAGE = (
    "service mode — T2 daemon intentionally not running (storage is the engine service)"
)


# RDR-140 P4.2 (nexus-hrrpz) Gap 5: bounded crash-loop guard. Cold respawns are
# one-shot (``t2 start`` per ``ensure-running`` / launchd KeepAlive), so the
# guard is a persistent counter in a sentinel file beside the discovery file:
# restart timestamps within a rolling window. After _CRASHLOOP_MAX_RESTARTS in
# the window, ``ensure-running`` stops respawning and logs ONCE at error
# (instead of an endless crash-loop with a traceback per attempt). A daemon
# that converges (becomes reachable) clears the counter. This is suppression of
# respawn attempts, NOT a writer-lock change — RDR-128/129 single-writer is
# untouched. Module constants so tests can shrink the window/cap.
_CRASHLOOP_WINDOW_S: float = 300.0
_CRASHLOOP_MAX_RESTARTS: int = 5


def _crashloop_sentinel_path(config_dir: Path) -> Path:
    """Sentinel file path for the crash-loop guard, a sibling of the discovery
    file under *config_dir*."""
    return config_dir / "t2_crashloop.json"


def _read_crashloop(config_dir: Path) -> dict:
    try:
        data = json.loads(_crashloop_sentinel_path(config_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"timestamps": [], "tripped_logged": False}
    if not isinstance(data, dict):
        return {"timestamps": [], "tripped_logged": False}
    ts = data.get("timestamps")
    data["timestamps"] = (
        [t for t in ts if isinstance(t, (int, float))] if isinstance(ts, list) else []
    )
    data["tripped_logged"] = bool(data.get("tripped_logged"))
    return data


def _write_crashloop_atomic(config_dir: Path, data: dict) -> None:
    """Atomic 0o600 write (mirrors ``_write_discovery_atomic``) so a concurrent
    reader never sees a partial sentinel."""
    path = _crashloop_sentinel_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    body = json.dumps(data).encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, body)
    finally:
        os.close(fd)
    os.replace(str(tmp), str(path))


def _restart_count(config_dir: Path, *, now: float) -> int:
    """Restarts recorded within the window ending at *now* (read-only)."""
    cutoff = now - _CRASHLOOP_WINDOW_S
    data = _read_crashloop(config_dir)
    return sum(1 for t in data["timestamps"] if t >= cutoff)


def _record_restart(config_dir: Path, *, now: float) -> int:
    """Append a restart at *now*, prune entries older than the window, persist,
    and return the in-window count."""
    cutoff = now - _CRASHLOOP_WINDOW_S
    data = _read_crashloop(config_dir)
    kept = [t for t in data["timestamps"] if t >= cutoff]
    if not kept:
        # Fresh window (all prior restarts aged out): re-arm the one-shot
        # error log so a NEW crash loop is reported, not silently swallowed
        # by a stale tripped_logged flag from a previous window (code-review
        # HIGH-1).
        data["tripped_logged"] = False
    kept.append(now)
    data["timestamps"] = kept
    _write_crashloop_atomic(config_dir, data)
    return len(kept)


def _crashloop_tripped(config_dir: Path, *, now: float) -> bool:
    """True when the in-window restart count has reached the cap."""
    return _restart_count(config_dir, now=now) >= _CRASHLOOP_MAX_RESTARTS


def _reset_crashloop(config_dir: Path) -> None:
    """Clear the guard on healthy convergence (best-effort; never raises)."""
    try:
        _crashloop_sentinel_path(config_dir).unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# service sub-group (RDR-152 P5.1, nexus-gmiaf.30)
# ---------------------------------------------------------------------------


@daemon_group.group("service")
def service_group() -> None:
    """Storage-service daemon: managed native service binary + local Postgres."""


from nexus.commands.service_pg_upgrade import pg_upgrade_cmd as _pg_upgrade_cmd  # noqa: E402 — needs service_group above

service_group.add_command(_pg_upgrade_cmd, "pg-upgrade")

from nexus.commands.service_note_uri_pairs import note_uri_pairs_cmd as _note_uri_pairs_cmd  # noqa: E402 — needs service_group above

service_group.add_command(_note_uri_pairs_cmd, "note-uri-pairs")


@service_group.command("install")
@click.option(
    "--autostart",
    is_flag=True,
    required=True,
    help=(
        "Install OS autostart entry (launchd on macOS, systemd user unit on "
        "Linux) so the storage service starts at login / boot."
    ),
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Overwrite an existing plist/unit file even when its content "
    "differs from the freshly rendered template.",
)
def service_install_cmd(autostart: bool, force: bool) -> None:
    """Install the storage-service autostart entry for the current user.

    The service that serves every tier (engine
    binary + local Postgres) previously had no reboot-persistence. Thin wrapper
    over :func:`nexus.daemon.installer.install_autostart` with ``tier="service"``
    (the same structured-result translation the retired T2 daemon installer used).
    The installed unit execs ``nx daemon service start --foreground``.
    """
    if not autostart:  # pragma: no cover — click enforces required=True
        raise click.UsageError("--autostart is required")

    from nexus.daemon import installer  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    try:
        result = installer.install_autostart(tier="service", force=force)
    except installer.SymlinkRefusedError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    except installer.ContentDiffersError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)
    except installer.ActivationError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    if result.status is installer.InstallStatus.ALREADY_PRESENT:
        click.echo(result.detail)
        return

    click.echo(f"Wrote {result.dest}")
    for warning in result.warnings:
        click.echo(f"Warning: {warning}", err=True)
    if result.activated_cmd is not None:
        click.echo(f"Activated via: {' '.join(result.activated_cmd)}")


@service_group.command("uninstall")
@click.option(
    "--autostart",
    is_flag=True,
    required=True,
    help="Remove the OS autostart entry installed by ``install --autostart``.",
)
def service_uninstall_cmd(autostart: bool) -> None:
    """Remove the storage-service autostart entry for the current user.

    Completes the install/uninstall pair so the unit a user
    installs can be cleanly removed via ``nx`` (not stranded). Thin wrapper over
    :func:`nexus.daemon.installer.uninstall_autostart` with ``tier="service"``,
    as the retired T2 daemon uninstaller did.
    """
    if not autostart:  # pragma: no cover — click enforces required=True
        raise click.UsageError("--autostart is required")

    from nexus.daemon import installer  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    result = installer.uninstall_autostart(tier="service")
    if result.status is installer.UninstallStatus.NOT_INSTALLED:
        click.echo(f"Autostart not installed (nothing at {result.dest}).")
        return
    for warning in result.warnings:
        click.echo(f"Warning: {warning}", err=True)
    click.echo(f"Removed {result.dest}")
    # nexus-dmgvx (GH #1419 Issue 2): removing the unit stops it coming BACK,
    # not what is running NOW. Printing a bare "Removed <path>" over a live
    # supervisor and a live Postgres is what sent Steve Harris hunting a
    # postgres process by hand. Exit stays 0 — the uninstall did succeed at
    # what it claims to do; the defect was silence, not the outcome.
    for survivor in result.survivors:
        click.echo(f"Still running: {survivor}", err=True)


def _supervisor_popen_kwargs(platform: str | None = None) -> dict[str, object]:
    """``Popen`` kwargs for the detached supervisor spawn.

    POSIX: ``start_new_session=True``, as before. Both platforms also carry
    ``cwd`` (and ``env`` only when ``NEXUS_CONFIG_DIR`` is relative) from
    ``service_registry.detached_spawn_kwargs`` (nexus-x3m8e). Windows (RDR-224,
    nexus-f9bgu.17): ``CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW``. The new
    group gives ``nx daemon service stop`` a group to send ``CTRL_BREAK`` to
    without reaching anything else; the hidden console is what the stopper
    attaches to. NEVER ``DETACHED_PROCESS``: that leaves the supervisor with no
    console, ``AttachConsole`` fails with ``ERROR_INVALID_HANDLE`` and
    ``CTRL_BREAK`` cannot reach it (T2 ``nexus_rdr/224-research-20``). The
    logon-task launcher (``nexus.daemon.windows_autostart``, nexus-f9bgu.23)
    spawns its supervisor through this same function.
    """
    # nexus-x3m8e: every detached daemon starts in a stable cwd, never the
    # caller's (a session worktree that is later deleted took a MinerU server
    # down this way). The helper lives in the shared primitive; the supervisor,
    # the aspect worker and the Windows launcher all spawn through this function.
    from nexus.daemon.service_registry import detached_spawn_kwargs  # noqa: PLC0415 — deferred: keeps the CLI import path light

    stable = detached_spawn_kwargs()
    if (platform if platform is not None else sys.platform) == "win32":
        from nexus.util import win_job  # noqa: PLC0415 — deferred import — Windows spawn path only

        return {
            "creationflags": win_job.CREATE_NEW_PROCESS_GROUP | win_job.CREATE_NO_WINDOW,
            **stable,
        }
    return {"start_new_session": True, **stable}


def _supervisor_argv(config_dir: Path, *, nx_bin: list[str] | None = None) -> list[str]:
    """argv of the foreground supervisor for *config_dir*.

    The config dir is always RESOLVED to an absolute path and always passed as
    ``--config-dir``: ``storage_service_stack_matcher`` matches it token-exact.
    *nx_bin* overrides :func:`_resolve_nx_bin` for the Windows logon-task
    launcher (nexus-f9bgu.23), which bakes its own interpreter.
    """
    return [
        *(nx_bin if nx_bin is not None else _resolve_nx_bin()),
        "daemon",
        "service",
        "start",
        "--foreground",
        "--config-dir",
        str(Path(config_dir).resolve()),
    ]


def _migration_halt_cause(supervisor_error: str | None, engine_marks: dict[Path, int]) -> str:
    """The engine's own root cause, as one ``The engine reported: ...`` line, when the
    supervisor's error is a schema-migration failure; else ``""``.

    nexus-bivz3.25: the supervisor's line for that failure names only what the engine
    logged at ERROR (``Liquibase migration failed``). The message that says what to do
    (a changeset's ``RAISE``, as the RDR-231 note-URI backfill raises, with its runbook
    URL) sits at the end of the exception chain in the engine's own log, which the
    caller already marked before it spawned. Any other supervisor error already says why.
    """
    from nexus.daemon import storage_service_daemon as _ssd  # noqa: PLC0415 — deferred import — CLI startup cost, only needed on the failure path

    if supervisor_error is None or not supervisor_error.startswith("Schema migration failed"):
        return ""
    found = _ssd.engine_root_cause(engine_marks)
    return "" if found is None else f"The engine reported: {found[1]}\n"


def _refuse_cluster_below_floor_before_start(config_dir: Path) -> None:
    """Raise StorageServiceStartError when the stopped bundled cluster's PG_VERSION is below the floor (nexus-3qhls).

    The same rule as the supervisor's own refusal: a cluster already accepting on its port is left
    to the engine. Missing or unreadable credentials, and a config with no PG_DATA (managed
    PostgreSQL), are left to the supervisor, which reports them itself.
    """
    from nexus.daemon import storage_service_daemon as _ssd  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.db.pg_provision import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        CREDENTIALS_FILENAME,
        PgClusterBelowFloorError,
        refuse_cluster_below_floor,
    )

    try:
        creds = _ssd._read_pg_credentials(config_dir / CREDENTIALS_FILENAME)
    except (OSError, ValueError):
        return
    pg_data = creds.get("PG_DATA", "")
    if not pg_data:
        return
    port = creds.get("PG_PORT", "")
    if port.isdigit() and _ssd._port_accepting(_ssd._SERVICE_HOST, int(port)):
        return  # a running cluster is the engine's to refuse, as in the supervisor (nexus-hck2c)
    try:
        refuse_cluster_below_floor(Path(pg_data), config_dir)
    except PgClusterBelowFloorError as exc:
        raise _ssd.StorageServiceStartError(str(exc)) from exc


def still_migrating_message(waited_s: float, config_dir: Path) -> str:
    """The error of a lease wait that gave up while the engine was migrating (nexus-mjmjl)."""
    return (
        f"The storage service is still migrating its database after {waited_s:g}s; the migration keeps "
        "going in the background. Run this command again once it finishes (`nx doctor` says whether it "
        f"is still running). Progress is in {config_dir / 'logs' / 'storage_service.log'}."
    )


def _legacy_chash_refusal(config_dir: Path):
    """A pending legacy-chash refusal as a start error (exit 75), or None (nexus-f3yqd)."""
    from nexus.daemon.legacy_chash_cli import legacy_chash_refusal  # noqa: PLC0415 — deferred import

    return legacy_chash_refusal(config_dir)


def _clear_legacy_chash_refusal(config_dir: Path, legacy_backup: Path | None) -> None:
    """The user's next start clears a pending legacy-chash refusal with a verified backup of this cluster, or is
    refused again with exit 75 (nexus-f3yqd; wren: explicit, never a file merely appearing)."""
    from nexus.daemon.legacy_chash_cli import clear_legacy_chash_refusal  # noqa: PLC0415 — deferred import

    clear_legacy_chash_refusal(config_dir, legacy_backup)


def _legacy_chash_waiting_note(config_dir: Path) -> str:
    """Why the supervisor is waiting (it could not ask Postgres), as text to add to a timeout error, or ''."""
    from nexus.daemon.legacy_chash_cli import waiting_note  # noqa: PLC0415 — deferred import

    return waiting_note(config_dir)


def ensure_storage_supervisor(config_dir: Path, *, platform: str | None = None, legacy_backup: Path | None = None):
    """Ensure a persistent (heartbeated) storage-service supervisor owns the lease.

    Returns the live :class:`LeaseRecord`. If a FRESH lease already exists this
    is a no-op (idempotent — re-running ``nx init --service`` / ``nx daemon
    service start`` is safe). Otherwise, when the storage-service autostart
    unit is installed for this config dir and the OS manager reports it
    enabled, it starts the unit through the manager and waits for its lease
    (:func:`_start_via_autostart_unit`, nexus-crwqm). In every other case it
    detached-spawns the ``--foreground``
    supervisor (``start_new_session=True``; on Windows its own process group and
    a hidden console, see :func:`_supervisor_popen_kwargs`) and waits up to 60s
    for it to publish a lease. *platform* is a test seam for that choice.

    Liveness is TTL-FRESHNESS, not BARE process-aliveness: the short-circuit
    returns any lease whose heartbeat is within the ServiceRegistry TTL (a
    supervisor that crashed within the last TTL window still passes the
    freshness check and its lease expires shortly after). REVISED
    nexus-wo6sc (2026-09-24): for ``storage_service`` specifically, "within
    the TTL" now also admits a TTL-EXPIRED lease that reader-side grace
    (``ServiceRegistry._stale_lease_still_live`` — see
    ``docs/rdr/rdr-149-unified-service-registry-substrate.md``'s Revision
    History and ``src/nexus/daemon/AGENTS.md``'s "Third documented
    exception") independently confirmed: the recorded ``supervisor_pid``
    alive AND the recorded port answering ``/health`` as the expected
    service. This still does not distinguish a supervised lease
    (``payload.supervisor_pid`` set) from a legacy transient one on its
    own, and it also does not, by itself, distinguish a genuinely dead
    supervisor from a live one for the CALLER below — but it never needs
    to: the ``reclaim_lease_if_dead_owner`` call immediately below
    independently re-checks ``pid_running(supervisor_pid)`` at USE time
    before this function trusts the record as the live owner, the same
    "re-check at the point of trust" pattern ``stop_storage_service``
    applies before signalling. In the current code paths this stays sound
    because BOTH ``nx init --service`` and ``nx daemon service start``
    route through here and the old transient ``start_storage_service``
    init path is retired — so an accepted lease (fresh OR grace-accepted)
    is a supervised one. A caller needing process-level liveness should
    poll the service ``/health`` endpoint directly (or ``nx service
    probe``).

    This is the SINGLE persistent-start path (nexus-qke1e): routing both surfaces
    through it means neither leaves a transient unsupervised lease that ages out
    by TTL because nothing heartbeats it. The bug it closes: ``start_storage_service``
    (the old init path) published a lease without a heartbeating supervisor, so
    the service looked 'serving' at init time but the lease aged out before the
    next client (e.g. ``nx migrate-to-service``) could discover it.

    Raises :class:`StorageServiceStartError` on a spawn, or a unit start, that
    never becomes ready.
    """
    from nexus.daemon.service_registry import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        ServiceRegistry,
        clear_stop_marker,
        popen_outliving_host_job,
        reclaim_lease_if_dead_owner,
        service_identity,
    )
    from nexus.daemon import storage_service_daemon as _ssd  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.db import service_endpoint as _service_endpoint  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    StorageServiceStartError = _ssd.StorageServiceStartError

    registry = ServiceRegistry(dir=config_dir, tier="storage_service")
    scope = service_identity()
    # nexus-3qhls: a stopped cluster below the PostgreSQL floor is refused here,
    # before anything starts and before the stop marker below is cleared (a
    # refused start must not undo a stop). A supervisor that meets the refusal
    # itself stays up and waits for an upgrade, which is right for the unit's
    # own supervisor (the OS would otherwise respawn it every 30 s); one started
    # from here would linger, and this caller would wait out the lease timeout
    # instead of saying why.
    _refuse_cluster_below_floor_before_start(config_dir)
    _clear_legacy_chash_refusal(config_dir, legacy_backup)
    # A start is the user's "run again": it ends any earlier stop request, whether
    # or not a supervisor turns out to be running already (RDR-224, nexus-f9bgu.33).
    clear_stop_marker(config_dir, "storage_service", scope)
    existing = _service_endpoint.discover_storage_service_lease(registry, scope)
    if existing is not None:
        # RDR-175 heal-on-next-use hardening, generalized into the shared
        # primitive at nexus-cd1k0.17 (was a copy of this exact check
        # duplicated in _start_locked; now the ONE place both callers
        # share): a fresh (TTL-live) lease whose ``supervisor_pid`` points
        # at a DEAD process is a hard-crashed supervisor (OOM-kill /
        # SIGKILL with no relinquish). Without the OS watchdog
        # (no-autostart mode) nothing restarts it, and the lease would
        # otherwise be returned as a live endpoint for up to the TTL
        # window. reclaim_lease_if_dead_owner relinquishes it and returns
        # True so this falls through to re-spawn. An ABSENT
        # ``supervisor_pid`` (legacy / non-supervised lease) is left to
        # the existing TTL-freshness short-circuit below, never
        # re-spawned spuriously. (RDR-149-gate-safe: this IS the shared
        # primitive now, not a storage-specific copy.)
        if not reclaim_lease_if_dead_owner(
            registry,
            existing,
            log=_log,
            event="storage_service_dead_lease_reclaim",
        ):
            # nexus-4e96a: THE load-bearing short-circuit (this is the branch
            # that returns without ever spawning a subprocess, let alone
            # reaching _start_locked's own copy of this check). Raises loud
            # when this process explicitly requested a launch artifact
            # (NEXUS_SERVICE_JAR / NEXUS_SERVICE_BIN) that differs from the
            # one the live lease is actually serving; allows + warns when the
            # lease predates artifact-identity tracking; no-ops otherwise
            # (ambient well-known-path flows set neither var).
            _ssd._raise_or_warn_on_artifact_mismatch(config_dir, existing.endpoint)
            # nexus-jw44t: the evidence-gate mark now happens inside
            # discover_storage_service_lease() above, on every hit — no
            # per-site call needed here any more (see that function's
            # docstring in db/service_endpoint.py).
            return existing

    # nexus-crwqm: an installed, enabled autostart unit starts the supervisor,
    # so the OS manager supervises and restarts it. A detached spawn beside the
    # unit would leave it inactive. Every caller of this function gets this
    # (``nx daemon service start``, ``nx init --service``, the replace-quiesce
    # restart). The unit's own ``--foreground`` supervisor never comes through
    # here: it runs ``run_storage_supervisor`` directly.
    via_unit = _start_via_autostart_unit(config_dir, registry, scope)
    if via_unit is not None:
        return via_unit

    # nexus-cd1k0.19 review round 2, finding 4: always RESOLVE to an
    # absolute path before it goes into argv, however config_dir itself
    # was derived (an explicit --config-dir flag, NEXUS_CONFIG_DIR, or the
    # bare default) -- a relative path in argv would not match the same
    # string another caller's own (independently resolved) matcher target
    # compares against, defeating the token-exact discipline
    # storage_service_stack_matcher relies on.
    argv = _supervisor_argv(config_dir)
    # nexus-ovbr7: route the child's streams to a crash-channel file so a failure
    # BEFORE run_storage_supervisor's configure_logging runs (import error, bad
    # argv) and interpreter-fatal tracebacks are captured. Post-configure, the
    # daemon drops its stderr handler (non-tty), so this file stays quiet healthy.
    from nexus.logging_setup import open_child_log_or_devnull  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    spawn_log = open_child_log_or_devnull("storage_service.crash", config_dir)
    # nexus-qk6p6: where each engine log ends before the spawn, so a failed
    # start reports this boot's reason and not an earlier one's.
    engine_marks = _ssd.engine_log_marks(config_dir)
    # The supervisor's stderr goes to the crash-channel log, so its own
    # "Error: ..." line lands there. Marked after the open above, which rotates.
    crash_log = config_dir / "logs" / "storage_service.crash.log"
    try:
        crash_mark = crash_log.stat().st_size
    except OSError:
        crash_mark = 0
    try:
        # nexus-6y4e0 surveyed this site and left it without a Job Object:
        # the supervisor this spawns is stopped by a LATER, separate CLI
        # invocation (``nx daemon service stop``) reading its pid from the
        # lease registry, not by this process, so a job handle held only in
        # THIS process's memory cannot reach it. The Windows stop channel
        # (RDR-224, nexus-f9bgu.17) is the spawn flags below plus a console
        # CTRL_BREAK from the stopper; the Job Object lives one level down,
        # around the ENGINE, in the supervisor.
        # nexus-9pc2f: the supervisor must also outlive a CALLER'S job. A caller
        # that sits in a kill-on-close job (a contained run_bounded, the desktop
        # extension's bootstrap) would otherwise take the supervisor and engine
        # with it when the job closed. Ask to break away; a job that refuses is
        # retried without the flag (shared rule: service_registry).
        supervisor = popen_outliving_host_job(
            _popen,
            argv,
            stdin=subprocess.DEVNULL,  # detached daemon: never inherit a TTY stdin (avoids read-block / dangling fd)
            stdout=spawn_log,
            stderr=spawn_log,
            **_supervisor_popen_kwargs(platform),
        )
    finally:
        if not isinstance(spawn_log, int):
            spawn_log.close()
    logs_dir = config_dir / "logs"
    supervisor_log = logs_dir / "storage_service.log"
    deadline = time.monotonic() + 60.0
    # nexus-mjmjl: a first boot after an upgrade can migrate for 20 minutes
    # with nothing answering; say so while waiting, on stderr.
    from nexus.progress.boot_work import Announcer, local_entries  # noqa: PLC0415 — stdlib-only, deferred

    announcer = Announcer(lambda line: click.echo(line, err=True), lambda: local_entries(config_dir))
    while time.monotonic() < deadline:
        existing = _service_endpoint.discover_storage_service_lease(registry, scope)
        if existing is not None:
            return existing
        if (refused := _legacy_chash_refusal(config_dir)) is not None:
            raise refused  # the supervisor stays up with Postgres running, for nx backup
        announcer.poll()
        # nexus-qk6p6: a supervisor that has exited will never publish. An
        # engine that refuses to start takes it down within a second, and
        # polling for a lease alone waited out the full minute before saying
        # so. One more lookup first: a supervisor that found a healthy owner
        # already holding the lease exits 0 (GH #1369), and that lease is the
        # answer.
        returncode = supervisor.poll()
        if returncode is not None:
            existing = _service_endpoint.discover_storage_service_lease(registry, scope)
            if existing is not None:
                return existing
            # The supervisor's own error first: it covers a failure with no
            # engine output (PG did not start, no binary) and already carries
            # the engine's line when the engine was the cause. The engine log
            # is the fallback for a supervisor killed before it could report.
            supervisor_error = _ssd.last_supervisor_error_line(crash_log, crash_mark)
            if supervisor_error is not None:
                detail = f"{supervisor_error}\n" + _migration_halt_cause(supervisor_error, engine_marks)
            elif (found := _ssd.engine_exit_reason(engine_marks)) is not None:
                engine_log, reason = found
                detail = f"The engine reported: {reason}\nEngine log: {engine_log}\n"
            else:
                detail = "Neither the supervisor nor the engine left a reason.\n"
            raise StorageServiceStartError(
                f"Storage service supervisor exited with code {returncode} "
                f"before the service became ready.\n{detail}"
                f"Supervisor log: {supervisor_log}\n"
                f"Supervisor stderr: {crash_log}"
            )
        time.sleep(0.5)
    engine_logs = [path for path in engine_marks if path.exists()] or [
        next(iter(engine_marks))
    ]
    if local_entries(config_dir):
        raise StorageServiceStartError(still_migrating_message(60.0, config_dir), still_starting=True)
    raise StorageServiceStartError(
        f"Storage service supervisor did not become ready within 60s.{_legacy_chash_waiting_note(config_dir)} "
        f"Check {supervisor_log} (supervisor) and "
        f"{', '.join(str(path) for path in engine_logs)} (engine), "
        "or run 'nx daemon service start --foreground' to see the error.",
        still_starting=True,
    )


#: How long ``nx daemon service start`` waits for the supervisor a unit started
#: to publish its lease (the same bound the detached spawn uses).
_UNIT_START_WAIT_S: float = 60.0


def _start_via_autostart_unit(
    config_dir: Path, registry: ServiceRegistry, scope: str
) -> LeaseRecord | None:
    """Start the service through its installed, enabled autostart unit (nexus-crwqm).

    Called by :func:`ensure_storage_supervisor` at the point it would spawn,
    that is, after it found no live lease and cleared any stop request. Returns
    the live :class:`LeaseRecord`, or ``None`` when the unit was not used and
    the caller spawns the detached supervisor as before. A detached spawn
    beside an enabled unit leaves the unit inactive, so the OS manager neither
    supervises nor restarts the service the user asked to autostart.

    Not used (``None``): no unit file (silent). One stderr line each says why
    for the rest: this process requested a launch artifact explicitly
    (``NEXUS_SERVICE_BIN`` / ``NEXUS_SERVICE_JAR``), which the unit's
    supervisor would not inherit since it runs with the unit's environment;
    the unit is baked for a different config dir than *config_dir*, or cannot
    be read; the manager does not report the unit ACTIVE; its start command
    fails.

    Used: have the manager start the unit, then POLL the registry for the
    endpoint. This path never spawns a supervisor itself: the supervisor's own
    single-writer election decides the lease holder, and a start verb on an
    already-running unit is a no-op (``systemctl start``, ``launchctl kickstart``
    without ``-k``), so a caller that has just enabled the unit finds its
    endpoint here. No artifact check runs on the lease found: a caller that
    requested an artifact explicitly never reaches this path. A poll that times
    out raises :class:`StorageServiceStartError` naming the unit's own log,
    rather than falling back to a spawn, which would race the unit's
    still-starting supervisor. The fallback cases above do spawn, and can race
    a unit that is itself mid-start.
    """
    from nexus.daemon import installer  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.daemon import storage_service_daemon as _ssd  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.db import service_endpoint as _service_endpoint  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    unit_path = _service_autostart_unit_installed()
    if unit_path is None:
        return None

    def _not_used(reason: str) -> None:
        click.echo(
            f"Not starting through the autostart unit {unit_path} ({reason}); "
            "starting the supervisor directly.",
            err=True,
        )

    try:
        explicit = _ssd.requested_launch_artifact_if_explicit(config_dir) is not None
    except _ssd.StorageServiceStartError:
        # Set but unresolvable: the direct spawn reports the same error loudly.
        explicit = True
    if explicit:
        _not_used(
            "NEXUS_SERVICE_BIN or NEXUS_SERVICE_JAR is set in this process, and the "
            "unit's supervisor runs with the unit's environment, not this one"
        )
        return None

    windows = _autostart_platform() == "win32"
    try:
        unit_dir = installer.autostart_unit_config_dir(unit_path)
    except ValueError as exc:
        _not_used(f"its --config-dir could not be read: {exc}")
        return None
    try:
        wanted, baked = Path(config_dir).resolve(), unit_dir.resolve()
    except (OSError, RuntimeError) as exc:
        # An unresolvable path (a symlink loop, a permission error): the same
        # one-line fallback as an unreadable unit, never a traceback.
        _not_used(f"its --config-dir could not be resolved: {exc}")
        return None
    if not _resolved_dirs_equal(wanted, baked, windows=windows):
        _not_used(f"it runs the service for {baked}, not {wanted}")
        return None

    probe = installer.autostart_activation_state(unit_path, tier="service")
    if probe.state is not installer.ActivationState.ACTIVE:
        _not_used(
            f"{probe.state.value}: {probe.detail or 'the manager did not report it enabled'}"
        )
        return None

    # The unit's supervisor writes its stderr (its "Error: ..." line) to the
    # unit's own log, never to the detached spawn's crash log. On Windows the
    # task's launcher points the supervisor at storage_service.crash.log and
    # keeps its own windows_autostart.crash.log beside it.
    if windows:
        from nexus.daemon.windows_autostart import TASK_NAME  # noqa: PLC0415 — deferred import — Windows-only path

        unit_name = f"task {TASK_NAME}"
        error_log = config_dir / "logs" / "storage_service.crash.log"
        unit_logs = [error_log, config_dir / "logs" / "windows_autostart.crash.log"]
        retrying = "Task Scheduler restarts the task when it fails"
    else:
        unit_name = unit_path.name
        error_log = _autostart_log_dir() / "nexus-service.err"
        unit_logs = [error_log, _autostart_log_dir() / "nexus-service.log"]
        retrying = "the service manager keeps restarting the unit"
    try:
        error_mark = error_log.stat().st_size
    except OSError:
        error_mark = 0
    engine_marks = _ssd.engine_log_marks(config_dir)

    failure = installer.start_autostart_unit(unit_path, tier="service")
    if failure is not None:
        _not_used(failure)
        return None

    deadline = time.monotonic() + _UNIT_START_WAIT_S
    # nexus-mjmjl: as in the detached spawn's wait, say so while the engine migrates.
    from nexus.progress.boot_work import Announcer, local_entries  # noqa: PLC0415 — stdlib-only, deferred

    announcer = Announcer(lambda line: click.echo(line, err=True), lambda: local_entries(config_dir))
    while True:
        lease = _service_endpoint.discover_storage_service_lease(registry, scope)
        if lease is not None:
            return lease
        if (refused := _legacy_chash_refusal(config_dir)) is not None:
            raise refused
        if time.monotonic() >= deadline:
            break
        announcer.poll()
        time.sleep(0.5)
    if local_entries(config_dir):
        raise _ssd.StorageServiceStartError(still_migrating_message(_UNIT_START_WAIT_S, config_dir), still_starting=True)
    last_error = _ssd.last_supervisor_error_line(error_log, error_mark)
    detail = (
        f"The supervisor reported: {last_error}\n" + _migration_halt_cause(last_error, engine_marks)
        if last_error else (_legacy_chash_waiting_note(config_dir).lstrip() + "\n").lstrip()
    )
    raise _ssd.StorageServiceStartError(
        f"The autostart unit {unit_name} was started but the storage service "
        f"did not become ready within {_UNIT_START_WAIT_S:g}s; {retrying}.\n"
        f"{detail}"
        f"Check {' and '.join(str(path) for path in unit_logs)}, "
        f"{config_dir / 'logs' / 'storage_service.log'} (supervisor), "
        "or stop the unit and run 'nx daemon service start --foreground' to see the error.",
        # A unit whose supervisor reported an error (a crash loop, a halted migration) is a
        # failure; one that reported nothing may still be migrating.
        still_starting=not last_error,
    )


@service_group.command("start")
@click.option(
    "--config-dir",
    "config_dir_str",
    default=None,
    help="Config directory override (default: ~/.config/nexus/).",
)
@click.option(
    "--foreground",
    is_flag=True,
    default=False,
    help=(
        "Block until SIGTERM/SIGINT or the service exits. Required when "
        "launched under a supervisor (launchd, systemd)."
    ),
)
@click.option(
    "--announce-stdout",
    "announce_stdout",
    is_flag=True,
    default=False,
    help="Emit the discovery JSON on stdout at startup.",
)
@click.option(
    "--legacy-backup",
    "legacy_backup",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help=(
        "A dump written by `nx backup --to PATH` after a legacy-chash refusal, when it is not in ~/nexus-backups/. "
        "It must be newer than the refusal, hold the marker schema the refusal created and the chunk and manifest "
        "data, and read back to its end."
    ),
)
def service_start_cmd(
    config_dir_str: str | None,
    foreground: bool,
    announce_stdout: bool,
    legacy_backup: Path | None = None,
) -> None:
    """Start the native storage-service + Postgres supervisor.

    Reads pg_credentials from the config directory (written by 'nx init
    --service'), starts the nx-managed Postgres cluster if it is not
    running, spawns the native nexus-service binary (the sole launch
    artifact; acquire it via 'nx daemon service install-binary'), waits for
    /health to return 200, then publishes the service endpoint to the
    ServiceRegistry under the 'storage_service' scope key.

    Without ``--foreground`` the command ensures the supervisor is running
    (spawning one in the background if needed) and exits. With
    ``--foreground`` the supervisor blocks until SIGTERM/SIGINT.

    A service/PG outage is always fatal — there is no direct-mode
    fallback.
    """
    from nexus.daemon.storage_service_daemon import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        StorageServiceStartError,
        run_storage_supervisor,
    )

    config_dir = Path(config_dir_str) if config_dir_str else _config.nexus_config_dir()

    if foreground:
        # nexus-sv2wx.24: the autostart unit runs this with --config-dir and no
        # NEXUS_CONFIG_DIR, under the account's real home. Export the flag so every
        # config read below (local.embed_model, the Voyage key handed to the engine)
        # and the engine itself use this dir, not ~/.config/nexus.
        if config_dir_str:
            os.environ["NEXUS_CONFIG_DIR"] = str(config_dir.resolve())
        # nexus-x3m8e: detach from the launch directory (a deleted worktree
        # would otherwise break every lazy import the supervisor makes).
        from nexus.daemon.service_registry import enter_stable_daemon_cwd  # noqa: PLC0415 — deferred import — foreground path only

        config_dir = config_dir.absolute()  # a relative path must not be re-read from the new cwd
        enter_stable_daemon_cwd()
        try:
            if legacy_backup is not None:  # nexus-f3yqd: --legacy-backup counts here too, not only on a detached start
                _clear_legacy_chash_refusal(config_dir, legacy_backup)
            code = run_storage_supervisor(config_dir=config_dir)
        except StorageServiceStartError as exc:
            click.echo(f"Error: {exc}", err=True)
            sys.exit(getattr(exc, "exit_code", 2))
        sys.exit(code)

    # Non-foreground: ensure a persistent (heartbeated) supervisor owns the lease.
    # ensure_storage_supervisor starts an installed, enabled autostart unit
    # through the OS manager and spawns the detached supervisor only otherwise.
    try:
        existing = ensure_storage_supervisor(config_dir, legacy_backup=legacy_backup)
    except StorageServiceStartError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(getattr(exc, "exit_code", 2))

    ep = existing.endpoint
    if announce_stdout:
        import json as _json  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

        click.echo(
            _json.dumps(
                {
                    "host": ep.get("host"),
                    "port": ep.get("port"),
                    "pid": ep.get("pid"),
                    "generation": existing.generation,
                }
            )
        )
        # RDR-210 Phase 6 Step 3: stdout stays the one JSON object above, so the hint goes to stderr.
        _echo_reembed_hint(err=True)
    else:
        click.echo(
            f"Storage service running on {ep.get('host')}:{ep.get('port')} "
            f"(pid={ep.get('pid')}, generation={existing.generation})."
        )
        _echo_reembed_hint(err=False)


def _echo_reembed_hint(*, err: bool) -> None:
    """Name ``nx collection re-embed --all`` when a live collection is off the engine's profile.

    The doctor's off-profile rule, read once from the catalog now that the engine is up; any failure or a slow
    engine is no hint (``nexus.reembed_job.off_profile_hint`` bounds the read). Printed after the running line.
    """
    from nexus.reembed_job import off_profile_hint  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    hint = off_profile_hint()
    if hint:
        click.echo(hint, err=err)


# The recovery-playbook URL lives in
# nexus.upgrade_finish.MIGRATION_RUNBOOK_URL (relocated there at
# nexus-lgdel when the RDR-182 Playbook DSL was deleted — the chash-rekey
# rung it steered operators toward no longer exists;
# ``_ChashPoisonGuidance`` renders this gate's guidance text now).


def _emit_chash_poison_gate(config_dir: Path, *, force: bool) -> None:
    """nexus-pnwu0 / GH #1414 upgrade gate (see call site).

    Classifies the store via the shared tri-state probe
    (:func:`nexus.upgrade_finish._poison_probe`, the same classification
    ``converge_engine``'s gate uses — nexus-pgdcv round-2 HIGH-1: the two
    gates must not diverge on the unknown state):

    - POISONED: refuse the install unless *force*. Emits the full clickable
      runbook URL AND a ready-to-paste prompt the operator can hand to
      their own Claude — the agent-runnable remediation pattern.
    - UNKNOWN (probe could not verify — PG down, missing nexus_diag creds):
      proceed WITH A LOUD WARNING, never silently. install-binary is the
      designated recovery tool for the will-not-boot class where the store
      is by definition unreachable, so unknown must not hard-block (the
      load-bearing never-brick rule) — but the old silent fail-open was
      the same bug class converge_engine's gate had.
    - CLEAN: proceed quietly.
    """
    from nexus.upgrade_finish import _poison_probe  # noqa: PLC0415 — deferred, CLI startup cost

    probe = _poison_probe(config_dir)
    if probe.unknown_reason is not None:
        click.echo(
            "WARNING: the chash-conformance pre-check could not verify this "
            f"store ({probe.unknown_reason}) — proceeding, because "
            "install-binary is the designated recovery path when the "
            "service cannot boot. The store's conformance is UNVERIFIED: "
            "run `nx doctor` after the service is up.",
            err=True,
        )
        return
    if probe.playbook is None:
        return

    # Guidance text lives in nexus.upgrade_finish._ChashPoisonGuidance
    # (nexus-lgdel: the RDR-182 Playbook emitter it used to share with the
    # now-deleted MCP forensics/remediate tools is gone); this function
    # keeps only the probe + flow control (force branch, exit code).
    playbook = probe.playbook
    if force:
        click.echo(playbook.force_override_warning(), err=True)
        return

    click.echo(playbook.terminal_block(), err=True)
    sys.exit(3)


@service_group.command("install-binary", epilog=MIGRATION_RUNBOOK_EPILOG)
@click.argument("tag", required=True)
@click.option(
    "--config-dir",
    "config_dir_str",
    default=None,
    help="Config directory override.",
)
@click.option(
    "--pg-bundle/--no-pg-bundle",
    "want_pg_bundle",
    default=True,
    help="Also acquire+verify the relocatable PostgreSQL bundle from the same "
    "release (default). --no-pg-bundle installs only the service binary "
    "(e.g. cloud habitat with a managed Postgres).",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Override the chash-poison pre-check (GH #1414). Use "
    "ONLY after the operator or maintainer has decided how the rows are handled "
    "(the runbook linked at the end of this help covers a service that will not "
    "start, not these rows). No command repairs them. The rows stay as they "
    "are if you force past them; a "
    "pre-v0.1.48 char-era engine can still crash-loop on boot.",
)
def service_install_binary_cmd(
    tag: str,
    config_dir_str: str | None,
    want_pg_bundle: bool,
    force: bool,
) -> None:
    """Download, verify, and install the signed native nexus-service binary
    (and, by default, the PostgreSQL bundle) from a release.

    TAG is an EXPLICIT engine-service-v* release tag (e.g. engine-service-v0.1.3);
    there is no "latest" resolution. Each per-platform asset, its .sha256, and its
    .sigstore.json bundle are fetched from the GitHub release, verified
    (sha256 + keyless Sigstore signature, pinned to this repo's release workflow
    identity), then placed under <config-dir>/service/. Verification fails closed:
    nothing is installed unless BOTH gates pass. One verified seam covers the
    binary and the PG bundle.
    """
    from importlib.metadata import PackageNotFoundError, version as _pkg_version  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    from nexus.daemon.replace_quiesce import RestartAfterReplaceError, SharedQuiesce  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    try:
        _nx_version = _pkg_version("conexus")
    except PackageNotFoundError:
        _nx_version = "unknown"

    config_dir = Path(config_dir_str) if config_dir_str else _config.nexus_config_dir()
    installed_by = f"conexus {_nx_version}"

    from nexus.daemon.service_registry import StartFencedError  # noqa: PLC0415 — deferred, as above
    from nexus.db.pg_upgrade.start_fence import refuse_if_fenced  # noqa: PLC0415 — deferred, as above

    try:
        refuse_if_fenced(config_dir)  # nexus-3rc7t.9: before anything is downloaded, stopped or replaced
    except StartFencedError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)

    # nexus-pnwu0 / GH #1414 upgrade gate: refuse to install a new engine onto a
    # store whose pgvector target holds width-non-conformant chash rows. The
    # rows are not expected after the engine's boot migrations (they delete
    # them; the NOT VALID CHECK refuses new ones), so they mean the CHECK was
    # bypassed; no command repairs them, and the operator or maintainer
    # decides first (the VALIDATE job and the doctor detail say which rows and
    # whose). The chash-rekey upgrade rung this used to steer operators toward
    # is deleted (nexus-lgdel). Note the original
    # crash-loop premise was
    # narrowed by nexus-joima (2026-07-21): v0.1.48+ engines tolerate the rows
    # at boot (octet checks NOT VALID until the rekey rung); only a pre-v0.1.48
    # char-era engine can still crash-loop on catalog-013-3's first VALIDATE
    # (no guard against present-but-violating constraints, and the changelog
    # cannot cleanly add one — the count query runs under FORCE RLS as the
    # NOBYPASSRLS migration role and sees zero of the very rows VALIDATE then
    # trips on). This is the actual gate the passive `nx doctor` probe could
    # not enforce. The probe reuses _check_migration_state's chash query so there
    # is one source of truth; a probe failure never blocks a legitimate install.
    _emit_chash_poison_gate(config_dir, force=force)

    # nexus-86aaz: the engine and the PostgreSQL bundle are replaced under ONE stop.
    # The first replacement that actually happens stops the service (and PostgreSQL
    # when the bundle is swapped), and the service is started once when the run ends;
    # an engine already at this release, or a bundle already extracted from these
    # bytes, replaces nothing and stops nothing.
    shared = SharedQuiesce(config_dir)
    notes: list[str] = []  # what the bundle swap says, filled when the stack has started again
    try:
        try:
            with shared:
                _install_binary_steps(tag, config_dir, installed_by, want_pg_bundle, shared, notes)
        except RestartAfterReplaceError as exc:
            # The files are in; what failed is starting the stack again. Slow is not
            # failed: a supervisor that is alive while the new engine migrates has not
            # answered within the start's 60 s, which says nothing about whether it will.
            if not exc.slow_start or exc.bundle_not_started:
                click.echo(f"Error: {exc}", err=True)
                sys.exit(2)
            click.echo(
                f"\nWarning: the files are replaced and the storage service was started "
                f"again, but it has not answered yet ({exc}). It may still be migrating "
                "the database to the new engine, which can take many minutes. Check "
                "`nx daemon service status`, `nx doctor` and the engine log "
                "(logs/storage_service_native.log under the config directory).",
                err=True,
            )
            return
    finally:
        for note in notes:
            click.echo(f"Note: {note}.")
        # What the stop could not verify, whether the run ended well or not.
        if shared.state is not None:
            for warning in shared.state.warnings:
                click.echo(f"Warning: {warning}", err=True)

    state = shared.state
    if state is None:
        click.echo("\nNothing was replaced, so the storage service was not stopped.")
    elif "service" in state.restarted:
        click.echo(
            "\nThe storage service was stopped for the swap and started again on the "
            "new files."
        )
    else:
        click.echo(
            "\nThe storage service was not running, so it was not started. Start it: "
            "nx daemon service start"
        )


def _install_binary_steps(
    tag: str,
    config_dir: Path,
    installed_by: str,
    want_pg_bundle: bool,
    shared: SharedQuiesce,
    notes: list[str],
) -> None:
    """The body of ``install-binary`` that replaces files: engine, then bundle.

    Every ``sys.exit(2)`` here leaves ``with shared:`` first, which starts again
    whatever this run stopped."""
    from nexus.daemon.binary_install import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        BinaryVerificationError,
        asset_name,
        install_binary,
    )
    from nexus.daemon.pg_bundle_source import bundle_source  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.daemon.pg_bundle_refresh import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        install_and_extract_pg_bundle, kept_pg17, kept_text, save_unsaved_pair,
    )
    from nexus.db.pg_bundle import PgBundleSwapRefused  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.daemon.replace_guard import ReplaceBlockedError  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    import lzma  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    import tarfile  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    click.echo(f"Resolving {asset_name()} from release {tag}…")
    try:
        retained = kept_pg17(config_dir, tag)
        dest, prov = install_binary(
            tag, config_dir, installed_by=installed_by,
            quiesce=shared.guard("engine"), skip_if_current=True,
        )
    except (BinaryVerificationError, ReplaceBlockedError, PgBundleSwapRefused) as exc:
        # The stop that frees the engine files (RDR-224, nexus-f9bgu.20) can refuse;
        # its message is meant to be printed as it stands, naming the session or the
        # file and the remedy.
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)

    if prov.get("unchanged"):
        click.echo(f"Already installed {prov['asset']} ({tag}); nothing replaced")
    else:
        click.echo(f"Installed {prov['asset']} ({tag})")
    click.echo(f"  -> {dest}")
    click.echo(f"  version: {prov['version']}")
    click.echo(f"  sha256:  {prov['sha256'][:16]}…")
    click.echo(f"  signature: verified (keyless Sigstore, {prov['source_url']})")

    if want_pg_bundle and retained:
        save_unsaved_pair(config_dir, notes)  # a kept tree can still have a pair an earlier run could not save
        click.echo(kept_text(config_dir, retained))
        return
    if want_pg_bundle:
        source = bundle_source(config_dir, tag)  # from 1.0.0 a cluster of 17 or older takes another asset (nexus-lyfv5)
        click.echo(f"\nResolving {source.asset} from release {source.tag}…")

        downloaded: list[Path] = []  # the download stage's OSError is not an extraction failure

        def _echo_installed(pg_dest: Path, pg_prov: dict) -> None:
            downloaded.append(pg_dest)
            click.echo(f"Installed {pg_prov['asset']} ({source.tag})")
            if pg_dest.parent.name != "pg-pending":  # a waiting download moves once PostgreSQL starts on it
                click.echo(f"  -> {pg_dest}")
            click.echo(f"  sha256:  {pg_prov['sha256'][:16]}…")
            click.echo("  signature: verified (keyless Sigstore)")

        # The daemon uses only the extracted tree. Stage a different archive
        # before replacement and share the engine stop with the bundle swap.
        try:
            _pg_archive, _pg_prov, pg_bin = install_and_extract_pg_bundle(
                tag, config_dir, installed_by=installed_by,
                quiesce=shared.guard("pg_bundle"), on_installed=_echo_installed, notes=notes,
            )
        except BinaryVerificationError as exc:
            # The binary already installed and verified; only the PG bundle
            # failed. Say so, and don't print the "restart the service" hint
            # below (the service can't start without the bundle in local mode).
            click.echo(
                f"Error: the native binary installed OK, but the PostgreSQL "
                f"bundle failed: {exc}\n"
                "Re-run `nx daemon service install-binary <tag>` to retry the "
                "bundle (the binary step is idempotent), or pass --no-pg-bundle "
                "if you run against a managed Postgres.",
                err=True,
            )
            sys.exit(2)
        except ReplaceBlockedError as exc:
            click.echo(f"Error: {exc}", err=True)
            sys.exit(2)
        except PgBundleSwapRefused as exc:
            # Refused for what the bundles are, not for a failure: repeating the command gives the same answer.
            click.echo(f"Error: {exc}", err=True)
            sys.exit(2)
        except (RuntimeError, OSError, tarfile.TarError, lzma.LZMAError) as exc:
            if not downloaded:
                raise  # the download stage, as before: not an extraction failure
            click.echo(
                f"Error: the PostgreSQL bundle archive was downloaded ({downloaded[0]}), but "
                f"extracting it failed: {exc}\nRe-run `nx daemon service "
                "install-binary <tag>` to retry; the installed PostgreSQL in use "
                "is unchanged.",
                err=True,
            )
            sys.exit(2)
        click.echo(f"  extracted -> {pg_bin.parent.parent}")


def _refused_stop_lines(refusals: object) -> list[str]:
    """The lines ``nx daemon service stop`` prints when the service runs in
    another Windows session, so the console stop could not be sent.

    Names the pid, the session that owns it and the session this shell is in,
    says that nothing was signalled or killed, and says where to run the stop.
    When the session ids are unknown or equal the denial has another cause (a
    different user, an elevated process) and the message says so instead of
    inventing a session."""
    lines: list[str] = []
    remedies: list[str] = []
    for r in refusals:  # type: ignore[attr-defined]
        if (
            r.target_session is not None
            and r.own_session is not None
            and r.target_session != r.own_session
        ):
            lines.append(
                f"nx daemon service stop: REFUSED. The storage service (pid {r.pid}) "
                f"runs in Windows session {r.target_session}; this shell is in "
                f"session {r.own_session}. A console stop cannot cross Windows "
                "sessions."
            )
            remedy = (
                f"Run 'nx daemon service stop' from session {r.target_session}: "
                "sign in to that session, or use a terminal on that desktop."
            )
        elif getattr(r, "stage", None) == "helper":
            lines.append(
                f"nx daemon service stop: REFUSED. The storage service (pid {r.pid}) "
                "could not be reached: the console helper did not answer, and the "
                "service is not known to be in this Windows session."
            )
            remedy = (
                "Run 'nx daemon service stop' again from the session that started "
                "the service."
            )
        else:
            lines.append(
                f"nx daemon service stop: REFUSED. The storage service (pid {r.pid}) "
                "could not be reached: access was denied when attaching to its "
                "console."
            )
            remedy = (
                "Run 'nx daemon service stop' as the account, and with the "
                "elevation, that started the service."
            )
        if remedy not in remedies:
            remedies.append(remedy)
    lines.extend(remedies)
    lines.append("Nothing was signalled or killed.")
    return lines


@service_group.command("stop")
@click.option(
    "--config-dir",
    "config_dir_str",
    default=None,
    help="Config directory override.",
)
@click.option(
    "--with-pg",
    "with_pg",
    is_flag=True,
    default=False,
    help="Full-stack stop: also stop the nx-managed Postgres cluster via "
    "pg_ctl -m fast (terminates open connections immediately; left running "
    "by default), and the MinerU server nexus started (named by mineru.pid; "
    "a server you started yourself is left alone).",
)
def service_stop_cmd(config_dir_str: str | None, with_pg: bool) -> None:
    """Stop the running storage-service supervisor (SIGTERM -> SIGKILL).

    Postgres is INTENTIONALLY left running (it is independently managed and
    may serve other clients) — makes that visible instead of
    surprising: the command says so and offers --with-pg.

    ``--with-pg`` makes this the full-stack stop: it also ends the MinerU
    server that indexing auto-starts (about 420 MB resident), found from
    ``mineru.pid`` the way ``nx mineru stop`` and ``nx uninstall`` find it.

    The aspect-worker daemon is likewise left running, on every platform: it
    belongs to the store path, not to the service, and idles with
    the stack down. ``nx daemon restart-stale`` cycles it; ``nx uninstall`` stops it.
    """
    from nexus.daemon.storage_service_daemon import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        stop_storage_service,
    )

    config_dir = Path(config_dir_str) if config_dir_str else _config.nexus_config_dir()
    outcome = stop_storage_service(config_dir=config_dir)
    # A pid the stop identified but could not signal was not stopped, though the lease path counts the
    # supervisor in ``pids`` (nexus-f3yqd.2.22): it is reported once, below, and never as "stopped".
    unsignalled = set(outcome.unsignalled)
    stopped = [p for p in outcome.pids if p not in unsignalled]
    pid = stopped[0] if stopped else None
    pids_str = ", ".join(str(p) for p in stopped)
    refused_pids = {r.pid for r in outcome.refused}

    # Honest-output contract (nexus-oyo2g): a lease MISS is never proof
    # nothing is running, so "already stopped" is said ONLY when the
    # process table also confirms no matching process — never inferred
    # from lease absence alone. ``lease_seen`` further distinguishes "no
    # lease found at all" from "a lease WAS found but had no usable pid"
    # (review finding 2) — the two are different facts and the message
    # must not conflate them. Every pid this call actually signalled is
    # printed, never just the first (review finding 1) — a partial pid
    # list is a partial truth for a command whose entire point here is
    # honest reporting.
    if (outcome.refused or outcome.invisible or outcome.unsignalled) and not stopped:
        # Printed below, with the refusal, the invisible-supervisor warning or the unsignalled-member
        # failure; "stopped" or "already stopped" would both be false here.
        pass
    elif outcome.source == "none" and outcome.unreadable:
        # nexus-oacd3: a flagless start whose directory could not be read is
        # left alone, so "already stopped" would be a claim the sweep never
        # earned. The unreadable-pid warning below names it.
        click.echo(
            "No process was identified as this config directory's service, "
            "but the stop could not be verified."
        )
    elif outcome.source == "none":
        if outcome.lease_seen:
            click.echo(
                "A storage service lease was found but had no usable "
                "process info, and no matching processes were found — "
                "already stopped."
            )
        else:
            click.echo(
                "No storage service lease found and no matching processes "
                "— already stopped."
            )
    elif outcome.source == "process_table_unavailable" and outcome.unreadable:
        # nexus-dyfsw follow-up: the lease named a pid that could not be identified, so
        # "assuming already stopped" would be false; the warning below names it.
        click.echo(
            "The process table could not be checked (no 'ps' and no /proc), "
            "and the stop could not be verified."
        )
    elif outcome.source == "process_table_unavailable":
        lease_clause = (
            "a storage service lease was found but had no usable process info"
            if outcome.lease_seen
            else "no storage service lease was found"
        )
        click.echo(
            f"{lease_clause.capitalize()}, and the process table could "
            "not be checked (no 'ps' and no /proc) — assuming already "
            "stopped, but this could not be verified."
        )
    elif outcome.source == "process_table":
        lease_clause = (
            "A storage service lease was found but had no usable process info"
            if outcome.lease_seen
            else "No storage service lease was found"
        )
        click.echo(
            f"{lease_clause}, but {len(stopped)} live process(es) "
            f"were found on the system — signalled pid(s) {pids_str}."
        )
    else:
        click.echo(f"Storage service stopped (pid(s)={pids_str}).")
    # Review round 2 Significant finding 2: the tree-completion sweep is
    # documented as "not optional even on the lease-found path" — when it
    # could not run at all (no 'ps' and no /proc) but the lease branch
    # already signalled something, `source` stays "lease" and the message
    # above reads as a clean stop. Say so explicitly rather than silently
    # dropping that caveat. Skipped when source is already
    # "process_table_unavailable" — that branch's own message already
    # covers this.
    if outcome.invisible:
        click.echo(
            f"Warning: the storage-service lease is still heartbeating, but its supervisor "
            f"(pid {', '.join(str(p) for p in outcome.invisible)}) is not visible from here: "
            "it runs in another PID namespace that shares this config directory (a container, "
            "or a namespaced CI job). Nothing was signalled and the lease was kept; stop it from "
            "where it runs.",
            err=True,
        )
    if outcome.unreadable:
        click.echo(
            f"Warning: pid(s) {', '.join(str(p) for p in outcome.unreadable)} "
            "could not be identified: a bare 'nx daemon service start' or an "
            "engine whose environment could not be read, or the service lease's "
            "pid whose command line could not be read. It is unknown whether "
            "they serve this config directory. They were NOT signalled and may "
            "still be running; stop them by hand if they are this "
            "directory's service.",
            err=True,
        )
    if (
        not outcome.sweep_verified
        and not outcome.unreadable
        and outcome.source != "process_table_unavailable"
        and not outcome.refused
    ):
        click.echo(
            "Note: the process table could not be checked (no 'ps' and no "
            "/proc), so a lingering engine child surviving the supervisor "
            "signal above could not be ruled out.",
            err=True,
        )
    # A refused pid is in ``stubborn`` by design (it is still running), but it
    # was never signalled: "survived SIGKILL" would be false for it, and the
    # refusal block below already says what happened (nexus-f9bgu.17 round 2,
    # measured on Windows 11).
    killed_survivors = [p for p in outcome.stubborn if p not in refused_pids and p not in unsignalled]
    if killed_survivors:
        click.echo(
            f"Warning: pid(s) {', '.join(str(p) for p in killed_survivors)} "
            "survived SIGKILL, or could not be signalled at all because "
            "another user owns them (EPERM), and may still be running.",
            err=True,
        )

    # CRITICAL (nexus-oyo2g review round 3): exit code is the ONLY
    # machine-parseable signal this command has (no --json output). The
    # bead's own documented remedy is `nx daemon service stop && nx
    # daemon service start` — a stubborn survivor (repro c: a frozen/
    # SIGSTOPped supervisor that outlives even the SIGKILL escalation)
    # means the stop was NOT verified clean, and `start`'s lease-only
    # short-circuit (_start_locked, unchanged by this fix) would happily
    # proceed onto the old process if the shell `&&` sees exit 0 here.
    # A stack member that is still running (a survivor, a refusal, an
    # invisible supervisor, or one another user owns and no signal could
    # reach) must break that chain. Exiting here (before any --with-pg
    # Postgres teardown) is deliberate: touching Postgres under a service
    # that is still running is unsafe, not just unhelpful. A pid the stop
    # could not IDENTIFY (``unreadable``) is not known to be a member: it
    # warns above and the stop goes on.
    if outcome.refused:
        # RDR-224 (nexus-f9bgu.17), Sam DECIDED 2026-10-05: a stop from
        # another Windows session cannot attach to the service's console and
        # is NOT turned into a hard kill. Say who owns it and where to stop
        # it from; exit non-zero so a `stop && start` chain breaks.
        for line in _refused_stop_lines(outcome.refused):
            click.echo(line, err=True)
    stubborn_only = [p for p in outcome.stubborn if p not in refused_pids and p not in unsignalled]
    if outcome.unsignalled:
        click.echo(
            f"nx daemon service stop: FAILED — pid(s) "
            f"{', '.join(str(p) for p in outcome.unsignalled)} were identified as this config "
            "directory's service but could not be signalled (another user owns them, EPERM), "
            "and may still be running. Stop them as their owner. Do not run "
            "'nx daemon service start' until this is resolved.",
            err=True,
        )
    if stubborn_only:
        click.echo(
            f"nx daemon service stop: FAILED — pid(s) "
            f"{', '.join(str(p) for p in stubborn_only)} survived the "
            "stop escalation and may still be running. Do not run "
            "'nx daemon service start' until this is resolved manually.",
            err=True,
        )
    if stubborn_only or outcome.refused or outcome.invisible or outcome.unsignalled:
        sys.exit(1)
    if outcome.source == "process_table_unavailable" and not outcome.pids:
        click.echo(
            "nx daemon service stop: could not verify — no lease was "
            "found, but the process table could not be checked either "
            "(no 'ps' and no /proc), so 'already stopped' could not be "
            "confirmed. Do not chain 'nx daemon service start' on this "
            "result without checking manually.",
            err=True,
        )
        sys.exit(1)

    # MinerU is stopped AFTER Postgres, on every path out of the Postgres
    # branches (early returns when PG is absent, and the exit(2) failure):
    # uninstall runs this under a 30 s bound, and a slow MinerU drain (up to
    # 10 s) ahead of ``pg_ctl -m fast stop`` could get nx killed before
    # Postgres is stopped, which makes uninstall refuse remove_data.
    try:
        _service_stop_postgres(config_dir, with_pg=with_pg, pid=pid)
    finally:
        if with_pg:
            _stop_mineru_with_stack(config_dir)


def _service_stop_postgres(config_dir: Path, *, with_pg: bool, pid: int | None) -> None:
    """The Postgres half of ``nx daemon service stop`` (reports; stops it only with --with-pg)."""
    from nexus.daemon.storage_service_daemon import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        _port_accepting,
        _read_pg_credentials,
    )

    creds_path = config_dir / "pg_credentials"
    if not creds_path.exists():
        return
    try:
        creds = _read_pg_credentials(creds_path)
    except OSError:
        return
    port_str = creds.get("PG_PORT", "")
    if not port_str.isdigit() or not _port_accepting("127.0.0.1", int(port_str)):
        return

    if not with_pg:
        if pid is None:
            # Nothing was stopped — phrase as a state report, not an effect
            # of this command (critic S4: the causal phrasing misled when
            # the supervisor was already gone).
            click.echo(
                f"Postgres is still running on 127.0.0.1:{port_str} — use "
                "'nx daemon service stop --with-pg' to stop it."
            )
        else:
            click.echo(
                f"Postgres left running on 127.0.0.1:{port_str} (by design — "
                "it is independently managed; use 'nx daemon service stop "
                "--with-pg' to stop it too)."
            )
        return

    pg_data = creds.get("PG_DATA", "")
    if not pg_data:
        click.echo(
            "--with-pg: PG_DATA missing from pg_credentials — cannot stop "
            "Postgres. Stop it manually with pg_ctl.",
            err=True,
        )
        sys.exit(2)
    import subprocess  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    from nexus.db.pg_provision import discover_pg_binaries  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    try:
        bins = discover_pg_binaries()
        run_bounded(
            [str(bins.pg_ctl), "-D", pg_data, "-m", "fast", "stop"],
            check=True,
            timeout=30,
        )
    except Exception as exc:  # noqa: BLE001 — boundary catch around PG stop; surfaced via click.echo + exit(2)
        click.echo(f"--with-pg: failed to stop Postgres: {exc}", err=True)
        sys.exit(2)
    click.echo(f"Postgres stopped (port {port_str}).")


def _stop_mineru_with_stack(config_dir: Path) -> None:
    """Stop the MinerU server nexus started, as part of a full-stack stop.

    "Nexus started it" means ``mineru.pid`` names it: that file is written by
    ``nx mineru start`` and by the on-demand spawn alike, and it is what
    ``nx uninstall`` already keys on. A ``mineru-api`` with no pid file is the
    user's own and is never matched by name. The verb itself re-checks the live
    command before it signals, so a pid file left behind by an unclean death
    that names a reused pid signals nothing.

    MinerU state is not config-dir-parameterised (it reads the default config
    dir), so a sandbox ``--config-dir`` must not reach the real user's server:
    when *config_dir* is not the default, say so and leave it. Best-effort: a
    failure here is a warning, the stack stop has already happened.
    """
    from nexus._mineru_pid import read_pid_file  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.commands.mineru import stop as _mineru_stop  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    default_dir = _config.nexus_config_dir()
    if config_dir.resolve() != default_dir.resolve():
        if (default_dir / "mineru.pid").exists():
            click.echo(
                f"MinerU not stopped: {config_dir} is not the default config dir "
                f"({default_dir}), which holds the MinerU pid file. "
                "Run 'nx mineru stop' to stop it."
            )
        return
    if read_pid_file() is None:
        return
    try:
        click.get_current_context().invoke(_mineru_stop)
    except Exception as exc:  # noqa: BLE001 — best-effort; the service stop above already succeeded
        click.echo(f"--with-pg: failed to stop MinerU: {exc}", err=True)


def _probe_health(host: str, port: int, timeout: float = 3.0) -> str:
    """GET /health → "ok" | "db-down" | "unreachable" (nexus-pebfx.5)."""
    from nexus.db.t2.bearer_transport import probe_opener  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    url = f"http://{host}:{port}/health"
    try:
        # nexus-ec37o: the answer says whether the service is up, so no proxy from the environment
        with probe_opener(url).open(url, timeout=timeout) as resp:
            return "ok" if resp.status == 200 else f"http-{resp.status}"
    except Exception as exc:  # noqa: BLE001 — boundary catch of urllib/transport errors; mapped to db-down status
        import urllib.error  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

        if isinstance(exc, urllib.error.HTTPError) and exc.code == 503:
            return "db-down"
        return "unreachable"


def _probe_pg(creds_path: Path) -> dict:
    """PG cluster facts for the status surface (nexus-pebfx.5).

    Best-effort: every field degrades to a readable placeholder rather than
    failing the status command — status must work BEST when the stack is
    broken.
    """
    out: dict = {}
    if not creds_path.exists():
        out["pg"] = "not provisioned (run: nx init)"
        return out
    from nexus.daemon.storage_service_daemon import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        _port_accepting,
        _read_pg_credentials,
    )

    try:
        creds = _read_pg_credentials(creds_path)
    except OSError:
        out["pg"] = f"credentials unreadable: {creds_path}"
        return out
    port_str = creds.get("PG_PORT", "")
    out["pg_port"] = port_str or "(missing from pg_credentials)"
    out["pg_data"] = creds.get("PG_DATA", "(missing from pg_credentials)")
    pg_up = bool(port_str.isdigit()) and _port_accepting("127.0.0.1", int(port_str))
    out["pg"] = "up" if pg_up else "DOWN"
    if pg_up:
        out["pgvector"] = _pgvector_version(creds) or "(query failed)"
    return out


def _pgvector_version(creds: dict) -> str | None:
    """Installed pgvector extension version via psql (admin creds)."""
    import subprocess  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    from nexus.daemon.binary_lifecycle import _db_name_from_creds, _psql_bin  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    psql = _psql_bin()
    if psql is None:
        return None
    user = creds.get("NX_DB_ADMIN_USER", "") or creds.get("NX_DB_USER", "")
    password = (
        creds.get("NX_DB_ADMIN_PASS", "")
        if creds.get("NX_DB_ADMIN_USER", "")
        else creds.get("NX_DB_PASS", "")
    )
    if not user:
        return None
    import os as _os  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    env = dict(_os.environ)
    env["PGPASSWORD"] = password
    try:
        result = run_bounded(
            [
                psql,
                "-h",
                "127.0.0.1",
                "-p",
                str(creds.get("PG_PORT", "")),
                "-U",
                user,
                "-d",
                _db_name_from_creds(creds),
                "-t",
                "-A",
                "-X",
                "-c",
                "SELECT extversion FROM pg_extension WHERE extname='vector'",
            ],
            env=env,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    version = result.stdout.strip()
    return version or "NOT INSTALLED"


def _nx_major_gap_note(installed_by: str) -> str | None:
    """Note when the well-known binary was installed by an older nx MAJOR.

    ``installed_by`` is the sidecar's ``"conexus X.Y.Z"`` stamp. Returns
    ``None`` when versions are unparseable or majors match.
    """
    import re as _re  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from importlib.metadata import PackageNotFoundError, version as _pkg_version  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    m = _re.match(r"conexus (\d+)\.", installed_by or "")
    if not m:
        return None
    installed_major = int(m.group(1))
    try:
        current_major = int(_pkg_version("conexus").split(".")[0])
    except (PackageNotFoundError, ValueError):
        return None
    if installed_major < current_major:
        return (
            f"installed service binary was installed by {installed_by} but this "
            f"nx is major version {current_major} — reinstall it from a current "
            "build: nx daemon service install-binary <tag>"
        )
    return None


def _engine_status_at(host: str, port: int, token: str | None, *, timeout: float) -> dict | None:
    """``GET /v1/status`` on the engine a lease names, or None. Never raises."""
    from nexus.db.http_engine_status import fetch_engine_status_at  # noqa: PLC0415 — deferred import — only the status subcommand path

    return fetch_engine_status_at(f"http://{host}:{port}", token, timeout=timeout)


@service_group.command("status")
@click.option(
    "--config-dir",
    "config_dir_str",
    default=None,
    help="Config directory override.",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output raw JSON.")
def service_status_cmd(config_dir_str: str | None, as_json: bool) -> None:
    """Print the storage-service endpoint (host, port, pid, generation).

    Exits non-zero when no live lease is found.
    """
    import json as _json  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
    from nexus.daemon.service_registry import ServiceRegistry, service_identity  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    config_dir = Path(config_dir_str) if config_dir_str else _config.nexus_config_dir()
    registry = ServiceRegistry(dir=config_dir, tier="storage_service")
    scope = service_identity()
    record = registry.discover(scope)

    if record is None:
        # nexus-3qhls: a supervisor refused for an old cluster stays up without a lease; say why.
        refusal: str | None = None
        try:
            _refuse_cluster_below_floor_before_start(config_dir)
        except Exception as exc:  # noqa: BLE001 — status reports; it never fails on the reason lookup
            refusal = str(exc)
        if as_json:
            # nexus-sis0m.4: --json promises JSON on stdout; a script parsing
            # it got plain text (shakeout 7.64.1 Surface E F11). Still exit 1.
            click.echo(_json.dumps({
                "status": "no_lease",
                "running": False,
                "addr_file": str(config_dir / f"storage_service_addr.{scope}"),
                "detail": "No storage service lease found; this install either "
                          "runs against a managed endpoint or the local service "
                          "is not running (nx daemon service start).",
                **({"refused": refusal} if refusal else {}),
            }, indent=2))
            sys.exit(1)
        click.echo(
            "No storage service lease found — is the service running?",
            err=True,
        )
        if refusal:
            click.echo(refusal, err=True)
        sys.exit(1)

    ep = record.endpoint
    data = {
        "host": ep.get("host"),
        "port": ep.get("port"),
        "pid": ep.get("pid"),
        "generation": record.generation,
        "version": record.version,
        "heartbeat_epoch": record.heartbeat_epoch,
        "status": record.status,
    }

    # nexus-pebfx.5: one surface answering "is the stack healthy and how is
    # it configured" — supervisor, native service (/health + /version), PG cluster,
    # embedding mode, pgvector version, and the paths an operator would
    # otherwise assemble from ps aux + psql + curl + the addr file by hand.

    data["supervisor_pid"] = record.payload.get("supervisor_pid")
    data["addr_file"] = str(config_dir / f"storage_service_addr.{scope}")
    host = ep.get("host", "127.0.0.1")
    port = int(ep.get("port") or 0)
    data["health"] = _probe_health(host, port)

    creds_path = config_dir / "pg_credentials"
    data["pg_credentials"] = str(creds_path) if creds_path.exists() else "(absent)"
    pg_info = _probe_pg(creds_path)
    data.update(pg_info)

    # nexus-ovbr7: surface where the evidence lives. Every component of the
    # stack writes a log file; an operator triaging a death should not have
    # to know the layout by heart.
    data["supervisor_log"] = str(config_dir / "logs" / "storage_service.log")
    # nexus-gu3ma: the engine child log is named by the launch kind the lease records (a
    # NEXUS_SERVICE_JAR dev/test launch writes storage_service_jar.log); a lease that predates the key
    # reads as the production (native) artifact.
    from nexus.daemon.storage_service_daemon import engine_log_stem  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    data["service_log"] = str(config_dir / "logs" / f"{engine_log_stem(ep.get('launch_kind'))}.log")
    data["crash_log"] = str(config_dir / "logs" / "storage_service.crash.log")
    if pg_info.get("pg_data"):
        data["pg_log"] = str(Path(pg_info["pg_data"]) / "pg.log")

    # nexus-pebfx.4 version handshake: report the RUNNING service's app +
    # schema versions, and warn when they drift from the binary installed at
    # the well-known location (a stale service that needs a restart).
    from nexus.daemon.binary_lifecycle import (  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path
        fetch_service_version,
        read_installed_provenance,
    )

    # Probe-latency guard (pebfx.5 critic S1): both HTTP probes hit the same
    # host/port — when /health is unreachable, /version cannot succeed, and
    # status is invoked MOST when the stack is broken. Skip the second 3s
    # timeout.
    svc_version = (
        fetch_service_version(host, port) if data["health"] != "unreachable" else None
    )
    stale_warning: str | None = None
    if svc_version is not None:
        data["service_app_version"] = svc_version.get("app_version")
        # RDR-002: release_version is the release identity (app_version is now the
        # frozen dev coordinate 1.0-SNAPSHOT and can no longer be compared against
        # the installed binary's tag-derived version).
        data["service_release_version"] = svc_version.get("release_version")
        data["embedding_mode"] = svc_version.get("embedding_mode", "unknown")
        if svc_version.get("embedding_models"):
            # Kept as a list: --json consumers get the same array shape the
            # /version endpoint emits (CRE round-trip-fidelity finding).
            data["embedding_models"] = svc_version["embedding_models"]
        data["schema_latest_id"] = svc_version.get("schema_latest_id")
        data["schema_changeset_count"] = svc_version.get("schema_changeset_count")
        installed = read_installed_provenance(config_dir)
        # RDR-002: compare the installed binary's tag-derived version against the
        # running service's release_version (both are the e.g. "0.1.6" release
        # semver), NOT app_version (permanently "1.0-SNAPSHOT" by contract, which
        # would false-positive stale on every call). A dev/unstamped service
        # reports release_version=null → no comparison → no spurious warning.
        svc_release = svc_version.get("release_version")
        if (
            installed is not None
            and installed.get("version")
            and svc_release
            and installed["version"] != svc_release
        ):
            stale_warning = (
                f"running service is release_version={svc_release} "
                f"but the installed binary is {installed['version']} — restart to "
                "pick it up: nx daemon service stop, then nx daemon service start"
            )
            data["stale"] = True
        # Bead pebfx.4(b): warn when the installed binary predates the current
        # nx by a major version — the proactive "this binary was installed by a
        # much older nx" signal (binary and nx version schemes are otherwise
        # incomparable).
        if installed is not None and not stale_warning:
            note = _nx_major_gap_note(installed.get("installed_by", ""))
            if note:
                stale_warning = note
                data["installed_by_outdated"] = True

    # nexus-f3yqd.3: the heavy work the engine is doing (a PCI build, a migration), from its own /v1/status.
    from nexus.progress import boot_work as _boot_work  # noqa: PLC0415 — deferred import — only this subcommand path

    # The engine this lease names (nexus-f3yqd.3 review): with --config-dir the ambient resolver could name another.
    work = _boot_work.local_entries(config_dir) or (
        _boot_work.engine_entries(
            fetch=lambda **kw: _engine_status_at(host, port, ep.get("token"), timeout=kw.get("timeout", 2.0)),
        )
        if data.get("health") == "ok" else []  # an engine that did not answer /health is not asked again
    )
    if as_json:
        click.echo(_json.dumps({**data, "boot_work": work}, indent=2))
        return
    click.echo("Storage Service Status")
    click.echo("-" * 40)
    for key, value in data.items():
        # Lists (embedding_models) stay arrays in --json; join for humans.
        display = ", ".join(value) if isinstance(value, list) else value
        click.echo(f"  {key}: {display}")
    for line in _boot_work.render(work, now=time.time(), waiting=False):
        click.echo(line)
    if stale_warning:
        click.echo(f"warning: {stale_warning}", err=True)


# ── Aspect-worker daemon (RDR-173): leased, per-tenant host for aspect extraction ──


@daemon_group.group("aspect-worker")
def aspect_worker_group() -> None:
    """Aspect-worker daemon: a leased, per-tenant host for the aspect-extraction
    loop (claim → claude -p → upsert document_aspects → ack). One more leased
    tier on the substrate."""


def _engine_unreachable_exit_default() -> float:
    """The worker's own default (``_ENGINE_UNREACHABLE_EXIT_S``), read at call
    time so this module does not import the daemon module at CLI startup."""
    from nexus.daemon.aspect_worker_daemon import _ENGINE_UNREACHABLE_EXIT_S  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    return _ENGINE_UNREACHABLE_EXIT_S


@aspect_worker_group.command("start")
@click.option(
    "--config-dir",
    "config_dir_str",
    default=None,
    help="Config directory override (default: ~/.config/nexus/).",
)
@click.option(
    "--tenant",
    "tenant",
    default="default",
    help="Tenant scope for the lease (per-tenant; per-host needs BYPASSRLS, forbidden by the service design).",
)
@click.option(
    "--engine-unreachable-exit-seconds",
    "engine_unreachable_exit_seconds",
    type=click.FloatRange(min=0),
    default=_engine_unreachable_exit_default,
    show_default="3600",
    help="Exit when the engine has not answered for this long (the worker's claim round "
    "trips failing and none answered; the engine is gone for good); the next enqueue "
    "spawns a new worker. 0 disables the bound. The worker also exits as soon as its "
    "config directory is removed.",
)
def aspect_worker_start_cmd(
    config_dir_str: str | None,
    tenant: str,
    engine_unreachable_exit_seconds: float,
) -> None:
    """Start the aspect-worker daemon (foreground; runs until SIGTERM/SIGINT).

    CREDENTIAL MODEL: this MUST be spawned as a CHILD of a process
    that already has ``claude -p`` credentials so it inherits the ``claude``
    binary on ``PATH``, ``~/.claude``, and the Anthropic credential context.
    The enqueue-hook spawn (Phase 2) Popens this command from the storing
    process precisely so that inheritance happens; a credential-bare invocation
    will fail extraction. The daemon rides the registry's per-tenant lease, so a
    second start for the same tenant fences the predecessor (one owner survives).
    """
    from nexus.daemon.aspect_worker_daemon import run_aspect_worker_daemon  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    config_dir = Path(config_dir_str) if config_dir_str else _config.nexus_config_dir()
    click.echo(
        f"Aspect-worker daemon starting (config_dir={config_dir}, tenant={tenant})..."
    )
    run_aspect_worker_daemon(
        config_dir=config_dir,
        tenant=tenant,
        engine_unreachable_exit_seconds=engine_unreachable_exit_seconds,
    )


@aspect_worker_group.command("stop")
@click.option(
    "--config-dir",
    "config_dir_str",
    default=None,
    help="Config directory whose worker to stop (default: ~/.config/nexus/).",
)
def aspect_worker_stop_cmd(config_dir_str: str | None) -> None:
    """Stop the aspect-worker daemon(s) leased in a config directory.

    Found from the tier's own lease records, never by matching process names,
    and signalled only when its live command line is an aspect worker serving
    THIS directory, so a worker serving another config directory is untouched.
    Idempotent: nothing to stop exits 0. ``nx daemon service stop`` leaves the
    worker running by design (it belongs to the store path); a throwaway
    service's owner calls this before it stops the service so the worker does
    not outlive the scratch directory. Exits 1 when a worker survives the
    stop, or when a lease names a live process that is not this directory's
    worker (not signalled; its lease is kept).
    """
    from nexus.daemon.aspect_worker_daemon import stop_aspect_workers  # noqa: PLC0415 — deferred import — CLI startup cost, only needed in this subcommand path

    config_dir = Path(config_dir_str) if config_dir_str else _config.nexus_config_dir()
    result = stop_aspect_workers(config_dir)
    if result.stopped:
        click.echo(f"Aspect-worker stopped (pid {', '.join(str(p) for p in result.stopped)}).")
    elif not (result.survivors or result.unreadable or result.foreign or result.invisible):
        click.echo("No aspect-worker running.")
    failed = False
    if result.survivors or result.unreadable:
        pids = ", ".join(str(p) for p in (*result.survivors, *result.unreadable))
        click.echo(f"Aspect-worker pid {pids} was not stopped.", err=True)
        failed = True
    if result.foreign:
        pids = ", ".join(str(p) for p in result.foreign)
        click.echo(
            f"Pid {pids} is alive but is not an aspect worker serving {config_dir}; "
            "not signalled, and its lease is kept. If it is a stale lease whose pid was "
            "recycled, remove the aspect_worker_addr.* file in that directory.",
            err=True,
        )
        failed = True
    if result.invisible:
        pids = ", ".join(str(p) for p in result.invisible)
        click.echo(
            f"Pid {pids} is not visible from here, but its lease is still heartbeating, so a "
            "worker in another PID namespace (a container sharing this directory) may hold it; "
            "not signalled, and its lease is kept. Stop it from where it runs.",
            err=True,
        )
        failed = True
    if failed:
        raise SystemExit(1)


@daemon_group.command("restart-stale")
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Report what would be restarted without touching anything.",
)
def restart_stale_cmd(dry_run: bool) -> None:
    """Finish an upgrade: restart processes still running old code, converge
    the local engine to the release dependency, and heal diag-view drift.

    After ``uv tool upgrade conexus`` the disk is new but every long-lived
    process (MCP hosts, aspect-worker, MinerU) keeps executing the old
    code from memory. This verb restarts the classes that
    are safe to cycle and names the ones only you can close (MCP hosts
    belong to live Claude sessions). It also converges a service-mode
    install's engine binary to the release's required version (the ONE-engine model — a version mismatch is fixed here, not merely
    refused), and repairs ``nexus.diag_chash_conformance`` grant/ownership
    drift (GH #1402's second symptom — GRANT/ALTER OWNER only, no view
    DDL). It also removes a stray ``com.nexus.t2`` LaunchAgent on a
    service-mode box (GH #1405 defect 2 — a service-mode
    box's T2 daemon never starts, so a leftover agent's KeepAlive would
    otherwise respawn an immediately-exiting process forever), and
    converges a drifted local-mode service-tier autostart unit
    (e.g. a stale ``ProcessType=Background``: an installed launchd/systemd
    unit is a rendered copy that a package upgrade alone does not update;
    this re-renders and re-bootstraps it, bouncing the service). Runs
    automatically on the first ``nx`` invocation after a version change;
    this is the manual form (also the re-run path for convergence outside
    a version transition, e.g. after remediating a chash-poison block).
    """
    from nexus.upgrade_finish import (  # noqa: PLC0415 — deferred import
        converge_engine,
        converge_service_autostart_unit,
        detect_engine_convergence,
        detect_stale_processes,
        heal_diag_view,
        install_source,
        restart_stale,
        unload_stale_t2_launchagent,
    )
    from nexus.upgrade_finish import _running_engine  # noqa: PLC0415, PLC2701 — the live probe converge_engine verifies with

    # nexus-cfgo9: process-skew detection is independent of engine
    # convergence and the diag-view heal below — a `ps`-less environment
    # (e.g. a minimal container with no procps) must not prevent the other
    # two legs from running. Previously this was unguarded and a
    # FileNotFoundError here aborted the whole command before convergence
    # ever got a chance to fire.
    try:
        report = detect_stale_processes()
        click.echo(
            f"installed: conexus {report.installed_version}  "
            f"(source: {install_source()})"
        )
        if not report.stale:
            click.echo("no stale processes — the machine matches the disk.")
        else:
            for line in restart_stale(report, dry_run=dry_run):
                click.echo(f"  {line}")
    except Exception as exc:  # noqa: BLE001 — one leg's failure must not block the others
        click.echo(
            f"process-skew detection failed ({exc}) — skipping this leg.", err=True
        )

    config_dir = _config.nexus_config_dir()
    # nexus-n8gpr: the engine leg found the RUNNING service positively not converged (another version) or
    # up without a version (an engine halted at startup, nexus-bivz3.25). The verb still runs every leg,
    # then exits 1 if the service is in that state after them, so automation that reads exit codes does
    # not see green after a halted upgrade. A stopped service is an ordinary state and stays exit 0.
    engine_unconverged = False

    # nexus-cfgo9 code-review HIGH: converge_engine documents a "never
    # raises" contract, but that contract lives in one function's docstring
    # -- defense-in-depth wraps the call site too, the same independent-leg
    # pattern as the process-skew try/except above. Without this, a gap in
    # converge_engine's own exception handling (or a future regression of
    # it) would abort the command before the diag-view heal leg below ever
    # runs -- the identical asymmetry the process-skew fix closed.
    try:
        engine_actions = converge_engine(config_dir, dry_run=dry_run)
        if not engine_actions:
            # nexus-4yf4u (GH #1419 Issue 1): the predecessor printed one line
            # for an empty action list — "no convergence action needed
            # (already converged, or not on the local service stack)" —
            # conflating CONVERGED with NOT-APPLICABLE. On a box where
            # convergence was silently doing nothing, that line read as
            # reassurance. EngineConvergence already carries the distinction;
            # print it rather than the disjunction.
            status = detect_engine_convergence(config_dir)
            if not status.applicable:
                click.echo(
                    f"engine: not applicable — {status.reason or 'not on the local service stack'}"
                )
            else:
                # Review CRE-A finding 1 (High): this line must claim ONLY what
                # detect_engine_convergence actually knows — the ON-DISK fact.
                # It re-derives status from the provenance sidecar and never
                # probes the running service, so an earlier "on-disk and
                # running engine are vX" asserted an unobserved fact. Anything
                # true of the RUNNING engine arrives as an action line from
                # converge_engine, which is what does the live probe.
                req_s = ".".join(str(p) for p in status.required_version)
                # nexus-bivz3.25: the disk fact alone said "converged" while
                # the new engine had halted at a Liquibase changeset and
                # served nothing (RDR-231 rehearsal). converge_engine returns
                # [] for a service that is simply not running (a stopped
                # service is an ordinary state), so this branch reaches here
                # for a dead engine too. Ask the RUNNING engine, with the probe
                # upgrade_finish itself verifies with, and say only what it
                # answered.
                running = _running_engine(config_dir)
                if running.version == status.required_version:
                    click.echo(
                        f"engine: converged — installed engine is v{req_s} "
                        "(the release dependency) and the running service "
                        f"reports v{req_s}"
                    )
                elif running.version is not None:
                    engine_unconverged = True
                    got_run = ".".join(str(p) for p in running.version)
                    click.echo(
                        f"engine: not converged — installed engine is v{req_s} "
                        f"(the release dependency), but the running service "
                        f"reports v{got_run}. Check `nx doctor` and "
                        "`nx daemon service status`."
                    )
                elif running.up:
                    engine_unconverged = True
                    click.echo(
                        f"engine: installed engine is v{req_s} (the release "
                        "dependency); the running service did not report a "
                        f"version ({running.reason or 'no answer'}), so "
                        "convergence is unverified. Run `nx doctor` and "
                        "`nx daemon service status`."
                    )
                else:
                    click.echo(
                        f"engine: installed engine is v{req_s} (the release "
                        "dependency); the service is not running "
                        f"({running.reason or 'it did not answer'}). Start it "
                        "with `nx daemon service start` (its output names the "
                        "reason if the engine halts at startup)."
                    )
        else:
            for line in engine_actions:
                click.echo(f"  {line}")
    except Exception as exc:  # noqa: BLE001 — one leg's failure must not block the others
        click.echo(f"engine convergence failed ({exc}) — skipping this leg.", err=True)

    if dry_run:
        click.echo(
            "diag-view heal: skipped (--dry-run — GRANT/ALTER OWNER are not previewed)."
        )
    else:
        try:
            heal_actions = heal_diag_view(config_dir)
            if not heal_actions:
                click.echo(
                    "diag-view heal: no action needed (grants/ownership already "
                    "healthy, or not on the local service stack)."
                )
            else:
                for line in heal_actions:
                    click.echo(f"  {line}")
        except Exception as exc:  # noqa: BLE001 — one leg's failure must not block the others
            click.echo(f"diag-view heal failed ({exc}) — skipping this leg.", err=True)

    # nexus-c0vby: independent leg, same defense-in-depth pattern as the two
    # above — a gap in unload_stale_t2_launchagent's own handling must not
    # abort the command or hide the other legs' output.
    if dry_run:
        click.echo("T2 LaunchAgent unload: skipped (--dry-run).")
    else:
        try:
            unload_actions = unload_stale_t2_launchagent(config_dir)
            if not unload_actions:
                click.echo(
                    "T2 LaunchAgent: no action needed (not service mode, or "
                    "no stray agent installed)."
                )
            else:
                for line in unload_actions:
                    click.echo(f"  {line}")
        except Exception as exc:  # noqa: BLE001 — one leg's failure must not block the others
            click.echo(
                f"T2 LaunchAgent unload failed ({exc}) — skipping this leg.", err=True
            )

    # nexus-rlp0v: independent leg, same defense-in-depth pattern as the
    # legs above — converges a drifted local-mode service-tier autostart
    # unit (e.g. a stale ProcessType=Background) by stopping the service,
    # reinstalling the unit via the existing installer machinery, and
    # restarting. Bounces the service, so it does not run under --dry-run.
    try:
        autostart_actions = converge_service_autostart_unit(config_dir, dry_run=dry_run)
        if not autostart_actions:
            click.echo(
                "service autostart unit: no action needed (not local mode, "
                "no unit installed, or already up to date)."
            )
        else:
            for line in autostart_actions:
                click.echo(f"  {line}")
    except Exception as exc:  # noqa: BLE001 — one leg's failure must not block the others
        click.echo(
            f"service autostart convergence failed ({exc}) — skipping this leg.",
            err=True,
        )

    if engine_unconverged:
        # A later leg (the autostart unit convergence) may have cycled the service onto the right engine, so the
        # exit status is decided from what the running service reports now, with the same probe.
        try:
            required = detect_engine_convergence(config_dir).required_version
            now = _running_engine(config_dir)
            still = now.up and now.version != required
        except Exception:  # noqa: BLE001 — a probe failure is not evidence of convergence
            still = True
        if still:
            click.echo(
                "engine: the running service is not on the release's engine after every leg ran; "
                "exiting 1.",
                err=True,
            )
            sys.exit(1)
