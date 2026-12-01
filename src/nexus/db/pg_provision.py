# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local Postgres cluster provisioner for the RDR-152 Java service backend.

RDR-152 Phase 5 / bead nexus-gmiaf.31: provision an nx-managed local Postgres
cluster at ``nx init`` so Postgres is NOT a user prerequisite (mirrors how nx
manages the local ``chroma run`` child).

TWO-ROLE CONTRACT (net63):
  nexus_admin — NOSUPERUSER NOCREATEDB NOCREATEROLE LOGIN.
                Schema owner; has CREATE on the nexus DB so Liquibase DDL runs.
                Mapped to NX_DB_ADMIN_URL / NX_DB_ADMIN_USER / NX_DB_ADMIN_PASS.

  nexus_svc   — NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT LOGIN.
                DML-only (SELECT/INSERT/UPDATE/DELETE); FORCE RLS applies.
                NOINHERIT (nexus-v80f2, 2026-08-15): matches the cloud posture
                (measured rolinherit=FALSE, conexus relay [22485]) and the
                role-001-nexus-svc.xml fallback bootstrap, which has always
                created it NOINHERIT. Granted-role privileges (pg_monitor via
                grants-004) are NOT ambient on a plain nexus_svc session —
                callers must SET ROLE first; see src/nexus/db/svc_monitor.py.
                Mapped to NX_DB_URL / NX_DB_USER / NX_DB_PASS.

  nexus_diag  — NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS LOGIN
                (RDR-182 P2.1). SELECT-only diagnostic role; BYPASSRLS so
                integrity probes see what Liquibase VALIDATE sees on the
                FORCE-RLS tenant tables (nexus-vounk false-clean class).
                Mapped to NX_DB_DIAG_USER / NX_DB_DIAG_PASS (OPTIONAL keys —
                absent on pre-P2.1 credential files).

nexus_admin and nexus_svc must be created BEFORE the first service start so
the grants-nexus-svc.xml changeset (runAlways=true) does NOT fail loud;
nexus_diag's engine-side grants changeset is conditional (clean skip when the
role is absent, self-heals on the next boot).

IDEMPOTENCY:
  Re-running ``nx init`` on an already-provisioned cluster is a no-op:
    - initdb is skipped when the cluster data directory already contains
      PG_VERSION.
    - createdb is skipped when the nexus database already exists.
    - CREATE ROLE is skipped when the roles already exist.
    - pg_ctl start is skipped when the cluster is already accepting
      connections on the provisioned port.
    - Credentials are NOT regenerated — the existing pg_credentials file
      is reused verbatim, preserving passwords already baked into the
      service's env configuration.

BINARY DISCOVERY:
  **In LOCAL-service mode nexus ALWAYS installs its own signed PostgreSQL
  bundle (17.x) and never adopts a host PostgreSQL.** Bring-your-own PG is not
  a supported mode: environment-dependent provisioning creates support
  dead-ends and untestable behaviour matrices, so the deterministic install
  wins over detection (policy locked 2026-07-07, GH #1381 arc).

  "Always install" means always OUR PostgreSQL — it does NOT mean re-download
  or re-extract on every run. Acquisition and extraction are both idempotent:
  an already-downloaded archive is reused, and a complete prior extraction is
  a cheap no-op (``is_bundle_extracted``). A given install fetches the bundle
  once and keeps it.

  In MANAGED/cloud mode no PostgreSQL is provisioned here at all — the engine
  runs against a provider-managed server, so nothing in this module applies.

  The search order below therefore describes where an ALREADY-PROVISIONED
  bundle is found — plus two explicit operator carve-outs, which are
  deliberate overrides rather than a fallback chain:
    1. ``NEXUS_PG_BIN`` env var override (tests + operator override).
    2. The extracted ship-alongside bundle under the config dir.
    3..n. Fixed system paths, retained ONLY so an operator who has taken
       carve-out 1 or 2 lands somewhere legible; not a supported install mode.

  Fails loudly with a platform-appropriate hint when no binaries are found —
  never a silent fallback.

  NOTE: this docstring previously described host-PG discovery as the norm and
  called bundling "a future option". That predated RDR-157, which shipped the
  bundle; the stale text misled a reader into designing for a BYO substrate
  that does not exist (2026-07-20).

OUTPUT FILES (all under ``nexus_config_dir()``):
  postgres/          — initdb cluster data directory.
  pg_credentials     — 0600 shell-env-file with all connection vars.

The pg_credentials file contains NX_DB_ADMIN_* and NX_DB_* variables that
the service daemon (bead .30) sources before starting the JVM.  It also
contains PG_DATA and PG_PORT for daemon lifecycle use, and PG_SUPERUSER_PASS,
the bootstrap superuser's password (provisioner-only; never handed to the JVM).

AUTHENTICATION (nexus-ja4pq):
  Every cluster nx creates uses ``scram-sha-256`` on every ``pg_hba.conf`` line;
  it used to be ``trust``, which let any OS account on the box connect to the
  loopback port as the superuser. The superuser's password goes to ``initdb`` by
  ``--pwfile`` and to every later client by ``PGPASSWORD`` in the child's
  environment, never on a command line. :func:`harden_cluster_auth` converts an
  existing trust cluster in place and rolls back on any failure.
"""
from __future__ import annotations

import contextlib
import contextvars
import glob
import hashlib
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple

import structlog

from nexus._smart_app_control import BLOCKED_WINERROR as _SAC_BLOCKED_WINERROR
from nexus._smart_app_control import ON as _SAC_ON
from nexus._smart_app_control import execution_blocked as _sac_execution_blocked
from nexus._smart_app_control import state as smart_app_control_state
from nexus._winsec import grant_user_tree_access, restrict_to_owner
from nexus.bounded_subprocess import run_bounded
from nexus.daemon.replace_guard import replace_with_retry
from nexus.db.pg_auth import (
    SCRAM,
    cluster_auth_state,
    harden_hba_text,
    hba_has_trust,
    hba_path,
)
from nexus.redact import redact_credentials

_log = structlog.get_logger(__name__)

# ── Cluster constants ──────────────────────────────────────────────────────────

#: Database name created during provisioning.
NEXUS_DB_NAME: str = "nexus"

#: Marker file written by initdb; used to detect an existing cluster.
_PG_VERSION_MARKER: str = "PG_VERSION"

#: Name of the credentials env-file written under the config directory.
CREDENTIALS_FILENAME: str = "pg_credentials"

#: Credentials-file key holding the bootstrap superuser's password
#: (nexus-ja4pq). A ``PG_*`` lifecycle key beside ``PG_DATA`` / ``PG_PORT``, NOT
#: an ``NX_DB_*`` one: the service supervisor hands the JVM an explicit
#: allow-list of ``NX_DB_*`` keys, and the engine never connects as the
#: superuser, so this secret stays with the provisioner and never reaches it.
SUPERUSER_PASS_KEY: str = "PG_SUPERUSER_PASS"

#: The password this thread's psql/createdb calls authenticate as the bootstrap
#: superuser with (nexus-ja4pq). A ContextVar so the ~15 repair helpers that take
#: ``(bins, port, os_user)`` need no new parameter, and so it never outlives the
#: scope that set it. :func:`provision` sets it for its own run;
#: :func:`superuser_auth` is the explicit scope for any other caller. Unset means
#: "no password", which a ``scram-sha-256`` cluster refuses and a legacy ``trust``
#: cluster ignores.
_SUPERUSER_PASSWORD: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "nexus_pg_superuser_password", default=None
)


@contextlib.contextmanager
def superuser_auth(password: str | None) -> Iterator[None]:
    """Authenticate this thread's superuser psql/createdb calls with *password*
    for the duration of the block (nexus-ja4pq)."""
    token = _SUPERUSER_PASSWORD.set(password or None)
    try:
        yield
    finally:
        _SUPERUSER_PASSWORD.reset(token)


class PgAuthLockedError(RuntimeError):
    """The cluster demands a password and no superuser password is on record.

    Reachable only when ``pg_credentials`` lost :data:`SUPERUSER_PASS_KEY` while
    the cluster already enforces ``scram-sha-256``, or when a crash left a
    scram cluster behind with no credentials file. nx will not weaken
    ``pg_hba.conf`` to get around it: that is the very hole this closes.
    """

# ── Binary discovery ───────────────────────────────────────────────────────────


class PgVectorNotInstalledError(RuntimeError):
    """The pgvector extension is not installed for the discovered PostgreSQL
    (nexus-pebfx.5 pre-flight). Raised BEFORE any cluster work so the user
    gets the remedy instead of a mid-provision Liquibase failure."""


class PgBinaryNotFoundError(RuntimeError):
    """Raised when no Postgres binaries are found on the system."""


class PgRootUserError(RuntimeError):
    """Raised when local provisioning is attempted as root (nexus-ov1oq).

    ``initdb`` refuses to run as root — PostgreSQL's own rule, since the
    server process needs an unprivileged owner — so an nx-managed cluster
    cannot be created or run by root at all. Raised BEFORE the bundle fetch,
    so the user gets the remedy instead of a ~100MB download followed by a
    bare ``CalledProcessError`` that does not name the cause.

    This project's answer is already 'run as an unprivileged user': every
    containerized gate does ``useradd -m -s /bin/bash nexus`` + ``USER
    nexus``, which is exactly why no gate exercised the root path until a
    root-default WSL2 distro hit it.
    """


def root_user_remedy() -> str:
    """The message :class:`PgRootUserError` carries."""
    return (
        "Local PostgreSQL cannot be provisioned as root.\n"
        "\n"
        "initdb refuses to run as root ('initdb: error: cannot be run as "
        "root'), so the nx-managed cluster has no unprivileged owner to run "
        "the server process under. This is PostgreSQL's rule, not an nx "
        "restriction; there is no root-capable variant of it.\n"
        "\n"
        "Remedy: run nx as an unprivileged user, which is what every "
        "containerized nexus gate does:\n"
        "\n"
        "    useradd -m -s /bin/bash nexus\n"
        "    # then install and run nx as that user\n"
        "\n"
        "On a WSL2 distro whose default user is root, create the user as "
        "above and reach it with `wsl -d <distro> -u nexus`, or make it the "
        "distro default with a [user] default=nexus stanza in /etc/wsl.conf "
        "followed by `wsl --terminate <distro>`."
    )


class PgSmartAppControlError(RuntimeError):
    """Raised when local provisioning is attempted with Windows Smart App
    Control on (nexus-f9bgu.57).

    Smart App Control blocks the unsigned PostgreSQL bundle and the unsigned
    Python that uv installs, so the cluster cannot be created or started. Raised
    BEFORE the bundle fetch, so the user gets the reason instead of a download
    followed by ``[WinError 4551]``.
    """


def smart_app_control_remedy() -> str:
    """The message :class:`PgSmartAppControlError` carries."""
    return (
        "Local PostgreSQL cannot be set up while Windows Smart App Control is on.\n"
        "\n"
        "Smart App Control blocks programs and libraries that carry no trusted "
        "signature. The PostgreSQL bundle nexus uses and the Python that uv "
        "installs are unsigned, so Windows refuses them ('An Application Control "
        "policy has blocked this file').\n"
        "\n"
        "Smart App Control on is not a supported configuration for a local "
        "nexus install. See "
        "https://github.com/Hellblazer/nexus/blob/main/docs/windows-install.md#smart-app-control"
    )


def refuse_smart_app_control(
    read_state: Callable[[], str] | None = None,
    probe: Callable[[], bool | None] | None = None,
) -> None:
    """Refuse local provisioning when Smart App Control is on (nexus-f9bgu.57).

    Only the ``on`` state refuses, and only if an unsigned stand-in executable
    is not seen to run (it has never been seen blocked, see the probe): the registry value alone said "on" on guests where Windows
    blocked nothing (nexus-vv068). A blocked or inconclusive probe refuses.
    Evaluation mode is not refused, though Windows can switch it on later, and
    an unreadable state is not grounds to refuse; ``nx doctor`` warns about
    both. *read_state* and *probe* are the test seams.
    """
    current = (read_state or smart_app_control_state)()
    if current != _SAC_ON:
        return
    if (probe or _sac_execution_blocked)() is False:
        _log.warning("pg_provision_smart_app_control_on_but_not_enforcing")
        return
    _log.error("pg_provision_refused_smart_app_control")
    raise PgSmartAppControlError(smart_app_control_remedy())


def refuse_root() -> None:
    """Refuse local provisioning when the process euid is 0 (nexus-ov1oq).

    ``os.geteuid`` is POSIX-only; on Windows the attribute is absent, so a
    missing ``geteuid`` means 'not root': Windows has no euid, and an elevated
    Administrator is NOT refused here. Native Windows is a supported client
    (RDR-224); what protects an elevated install is the ACL work instead:
    ``nexus._winsec.grant_user_tree_access`` gives the user's own SID an
    explicit, inheritable ACE on the bundle tree and the data directory, which
    PostgreSQL's restricted token needs (nexus-f9bgu.18).
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() != 0:
        return
    _log.error("pg_provision_refused_root")
    raise PgRootUserError(root_user_remedy())


def _on_windows(platform: str | None = None) -> bool:
    """True on native Windows. *platform* (``"win32"`` or anything else) is the
    seam that lets both branches of every Windows-aware function here run on any
    host; production callers pass nothing."""
    return (platform == "win32") if platform is not None else (os.name == "nt")


@dataclass(frozen=True)
class PgBinaries:
    """Resolved paths to the four required Postgres binaries."""

    bin_dir: Path
    initdb: Path
    pg_ctl: Path
    psql: Path
    createdb: Path

    @classmethod
    def from_dir(cls, d: Path, *, platform: str | None = None) -> "PgBinaries":
        """Paths for the four binaries under *d*. Windows executables carry
        ``.exe`` (the Windows PG bundle ships ``initdb.exe`` and friends,
        RDR-224 / nexus-f9bgu.18); everything else is the bare name."""
        suffix = ".exe" if _on_windows(platform) else ""
        return cls(
            bin_dir=d,
            initdb=d / f"initdb{suffix}",
            pg_ctl=d / f"pg_ctl{suffix}",
            psql=d / f"psql{suffix}",
            createdb=d / f"createdb{suffix}",
        )

    def all_present(self) -> bool:
        return all(
            p.is_file() for p in [self.initdb, self.pg_ctl, self.psql, self.createdb]
        )

    def missing_names(self) -> list[str]:
        """Names of the required binaries that are not present on disk."""
        return [
            name
            for name, p in (
                ("initdb", self.initdb),
                ("pg_ctl", self.pg_ctl),
                ("psql", self.psql),
                ("createdb", self.createdb),
            )
            if not p.is_file()
        ]


def _install_hint() -> str:
    """How to obtain the bundle. Deliberately platform-independent.

    This used to print ``brew install postgresql@17`` (and apt/dnf on Linux),
    which is the one thing this project never does — and it was the message
    users and tests actually saw whenever discovery failed. Acquiring a HOST
    PostgreSQL cannot fix a missing nexus bundle: the shipped bundle is a
    specific PG17 built by ``scripts/build_pg_bundle.sh`` carrying pgvector,
    and a Homebrew or distro install is a different PostgreSQL with a different
    contrib set.
    """
    return (
        "nexus ships its own PostgreSQL; it never uses a host install.\n"
        "  nx init                  # downloads + verifies the signed PG bundle\n"
        "Or point NEXUS_PG_BIN at an already-extracted bundle's bin/ directory."
    )


#: nexus is aligned on PG17 (matches the deployed conexus stack; nexus-41bso).
#:
#: THERE ARE NO HOST-PG FALLBACK LEGS, and re-adding one is a policy violation
#: rather than a convenience (Hal, 2026-07-07 and 2026-07-27). ``discover_pg_binaries``
#: previously probed, in order, ``/opt/homebrew/opt/postgresql@{17,16,15}/bin``
#: and ``/usr/lib/postgresql/{17,16,15}/bin``, then ``initdb`` on PATH.
#:
#: Why they had to go, beyond policy tidiness: those legs silently substitute a
#: DIFFERENT PostgreSQL for the one nexus builds. The shipped bundle carries
#: exactly ``pg_trgm``, ``plpgsql``, ``vector`` and ``pg_background``; a host install
#: carries the full distro contrib set and may carry no pgvector at all. Resolving to it
#: turns a missing-bundle error into a late, confusing failure at
#: ``CREATE EXTENSION vector`` or a green test run against a substrate no user
#: has. It also made every skip gate in the test suite answer "does this BOX
#: have a PostgreSQL?" instead of "can we obtain OUR substrate?", which silently
#: disabled 58 integration tests on any box without a host install (2026-07-27).
#:
#: The two carve-outs are exactly the two legs that remain: the ``NEXUS_PG_BIN``
#: operator override, and the extracted bundle under the config dir. Enforced by
#: tests/db/test_no_host_pg_fallback.py.
_NO_HOST_FALLBACK = True


def discover_pg_binaries(config_dir: Path | None = None) -> PgBinaries:
    """Locate the PostgreSQL binaries nexus provides. NEVER a host install.

    Search order, and it is exhaustive:

    1. ``NEXUS_PG_BIN`` env var override (carve-out #1).
    2. The extracted ship-alongside PG bundle under the config dir: *config_dir* when given (a command
       acting on a cluster in an explicit ``--config-dir``), else the process's own
       (:func:`nexus.config.nexus_config_dir`).

    There is no third leg. Host PostgreSQL is never used, never probed, and
    never falls through — see :data:`_NO_HOST_FALLBACK`.

    Raises :class:`PgBinaryNotFoundError` naming how to obtain the bundle when
    neither leg resolves.
    """
    # 1. Explicit override — highest priority (tests + custom installs).
    #    If the env var is set but the directory does not contain the required
    #    binaries, fail loudly instead of silently falling back to system paths.
    #    A misconfigured NEXUS_PG_BIN is always a user error; using a different
    #    PG install silently would be more surprising than an explicit error.
    env_override = os.environ.get("NEXUS_PG_BIN", "").strip()
    if env_override:
        d = Path(env_override)
        bins = PgBinaries.from_dir(d)
        if bins.all_present():
            _log.debug("pg_binaries_from_env", bin_dir=str(d))
            return bins
        missing = [str(p) for p in [bins.initdb, bins.pg_ctl, bins.psql, bins.createdb] if not p.is_file()]
        raise PgBinaryNotFoundError(
            f"NEXUS_PG_BIN is set to '{env_override}' but the following required "
            f"binaries are missing: {', '.join(missing)}\n"
            "Fix NEXUS_PG_BIN or unset it to use the bundle.\n"
            + _install_hint()
        )

    # 1.5. Already-extracted ship-alongside PG bundle under the config dir
    #      (RDR-157 P3.4, bead nexus-vwvv5.13). This makes EVERY caller —
    #      not just the one-shot `nx init` process that extracted it — discover
    #      the bundle on a local-distribution machine, in particular the
    #      storage-service daemon's PG-restart path (`_ensure_pg_running`).
    #      Lazy import avoids a pg_bundle <-> pg_provision import cycle.
    from nexus.config import nexus_config_dir  # local import to avoid circular  # noqa: PLC0415 — deferred import — heavy/optional dep loaded only when provisioning runs
    from nexus.db.pg_bundle import extracted_bin_dir  # noqa: PLC0415 — deferred import — heavy/optional dep loaded only when provisioning runs

    bundle_bin = extracted_bin_dir(config_dir if config_dir is not None else nexus_config_dir())
    if bundle_bin is not None:
        bins = PgBinaries.from_dir(bundle_bin)
        if bins.all_present():
            _log.debug("pg_binaries_from_bundle", bin_dir=str(bundle_bin))
            return bins
        # The bundle cache directory exists with a valid completion marker but
        # its binaries are gone (manually deleted / partial corruption). There
        # is nothing to fall through TO, which is the point — a partial bundle
        # raises below rather than quietly becoming some other PostgreSQL.
        _log.warning(
            "pg_bundle_incomplete_cache",
            bin_dir=str(bundle_bin),
            missing=bins.missing_names(),
        )

    # NO THIRD LEG. See _NO_HOST_FALLBACK.
    raise PgBinaryNotFoundError(
        "No nexus PostgreSQL bundle found.\n" + _install_hint()
    )


# ── Port helpers ───────────────────────────────────────────────────────────────


def _pg_config_value(pg_config: Path, flag: str) -> str | None:
    """Return a ``pg_config <flag>`` value, or None when indeterminate."""
    cmd = [str(pg_config), flag]
    try:
        # env is now an os.environ SNAPSHOT (was: inherited live by reference).
        # run_bounded is synchronous and os.environ is not mutated mid-call,
        # so this is equivalent in practice — the snapshot is to thread the
        # bundle lib path (code-review H2).
        result = run_bounded(
            cmd,
            timeout=10,
            env=_bundle_lib_env(cmd, None),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _log.warning("pgvector_preflight_indeterminate", error=str(exc), flag=flag)
        return None
    value = result.stdout.strip()
    if result.returncode != 0 or not value:
        _log.warning("pgvector_preflight_indeterminate", returncode=result.returncode, flag=flag)
        return None
    return value


def _candidate_sharedirs(pg_config: Path, bin_dir: Path, sharedir: str) -> list[Path]:
    """Sharedir locations to probe for ``extension/vector.control``.

    ``pg_config`` reports the **build-time absolute** sharedir. For a relocatable
    bundle extracted to a new prefix (RDR-157 local distribution) that path does
    not exist on the target — so we ALSO re-anchor the sharedir on the actual
    ``bin_dir`` using its offset from ``pg_config``'s reported ``--bindir``
    (PostgreSQL keeps the internal tree layout stable across relocation, which is
    how the server itself resolves paths via ``find_my_exec``). Both the reported
    and the re-anchored paths are probed; non-relocated installs collapse to one.
    """
    candidates = [Path(sharedir)]
    bindir = _pg_config_value(pg_config, "--bindir")
    if bindir:
        try:
            rel = os.path.relpath(sharedir, bindir)
            reanchored = (bin_dir / rel).resolve()
            if reanchored not in candidates:
                candidates.append(reanchored)
        except ValueError:
            pass  # e.g. different drives on Windows — skip re-anchoring
    return candidates


def check_pgvector_available(bins: PgBinaries, *, platform: str | None = None) -> None:
    """Fail loud when pgvector is not installed for THIS PostgreSQL.

    Checks for ``<sharedir>/extension/vector.control``. ``pg_config`` reports the
    build-time sharedir, which is wrong for a relocated bundle, so we also probe
    the binary-relative (re-anchored) sharedir — see :func:`_candidate_sharedirs`.
    Indeterminate (pg_config missing/failing) does NOT block — provisioning
    will fail loud at CREATE EXTENSION anyway; this gate exists to move the
    common failure earlier, not to add a new way to be wrong.

    ``pg_config.exe`` on Windows (nexus-ja4pq, also found by nexus-f9bgu's guide
    walk): the bare name never exists in
    the Windows bundle, which made this whole preflight a silent no-op there.
    *platform* is the :func:`_on_windows` seam.
    """
    pg_config = bins.bin_dir / ("pg_config.exe" if _on_windows(platform) else "pg_config")
    if not pg_config.is_file():
        _log.warning("pgvector_preflight_no_pg_config", bin_dir=str(bins.bin_dir))
        return
    sharedir = _pg_config_value(pg_config, "--sharedir")
    if sharedir is None:
        return
    candidates = _candidate_sharedirs(pg_config, bins.bin_dir, sharedir)
    if any((c / "extension" / "vector.control").is_file() for c in candidates):
        return
    # Report EVERY probed location, not just candidates[0] — for a relocated
    # bundle candidates[0] is pg_config's build-time absolute sharedir, a path
    # that does not exist on the target machine and so misleads the user.
    probed = ", ".join(str(c / "extension" / "vector.control") for c in candidates)
    # Reachable only via the two sanctioned legs now that host-PG discovery is
    # gone (see _NO_HOST_FALLBACK), so the remedy is about THOSE, not about
    # building pgvector against some Homebrew major. The shipped bundle always
    # carries pgvector; if this fires for the bundle, the bundle is damaged.
    raise PgVectorNotInstalledError(
        f"The pgvector extension is not installed for the PostgreSQL at "
        f"{bins.bin_dir} (no vector.control under any of: {probed}).\n"
        "nexus ships a PostgreSQL with pgvector built in, so this means either:\n"
        "  - NEXUS_PG_BIN points at a PostgreSQL that lacks pgvector. Unset it "
        "to use the bundle, or point it at a bundle's bin/ directory.\n"
        "  - the extracted bundle is damaged. Re-acquire it:\n"
        "      nx init"
    )


def _find_free_port() -> int:
    """Return an ephemeral TCP port not currently bound on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_accepting(host: str, port: int) -> bool:
    """Return True when *host*:*port* accepts TCP connections."""
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


# ── Provisioning result ────────────────────────────────────────────────────────


@dataclass
class ProvisionResult:
    """Outcome of a :func:`provision` call."""

    #: True when a fresh cluster was initialised (first run).
    cluster_created: bool = False
    #: True when the nexus database was created (first run).
    db_created: bool = False
    #: True when nexus_admin was created (first run).
    admin_role_created: bool = False
    #: True when nexus_svc was created (first run).
    svc_role_created: bool = False
    #: True when the pgvector ``vector`` extension was created (first run).
    vector_extension_created: bool = False
    #: True when the cluster was already running and no work was needed.
    already_provisioned: bool = False
    #: True when an existing ``trust`` cluster was converted to
    #: ``scram-sha-256`` by this run (nexus-ja4pq).
    auth_migrated: bool = False
    #: Port the cluster is listening on.
    port: int = 0
    #: Path to the credentials file (0600).
    credentials_path: Path = field(default_factory=Path)


# ── Low-level helpers ──────────────────────────────────────────────────────────


def _bundle_lib_env(
    cmd: list[str], env: dict | None, *, platform: str | None = None
) -> dict:
    """Build a subprocess env that lets a relocatable PG binary find its own libs.

    The RDR-161 relocatable PG bundle ships its libraries in ``<bundle>/lib`` but
    its ``bin/`` binaries carry NO RPATH/RUNPATH (nexus-4mm24: caught on a minimal
    ``debian:trixie-slim`` where ``libpq.so.5`` is absent system-wide — ``initdb``
    exited 127). Point the dynamic loader at the binary's sibling ``lib/`` so
    ``initdb`` / ``pg_ctl`` / the started ``postgres`` (which inherits this env)
    resolve their bundled libs.

    SCOPE (reviewed, not bundle-gated): this fires for ANY ``cmd[0]`` with a
    sibling ``../lib`` dir, which also includes Homebrew PG on macOS. It is safe
    in every supported layout because the prepend only exposes the binary's OWN
    co-located libs earlier on the search path, never a foreign one:
      * nexus bundle ``<root>/bin/initdb`` → ``<root>/lib`` (the intended fix);
      * Debian/PGDG ``/usr/bin/initdb`` → resolves (symlink) to
        ``/usr/lib/postgresql/N/bin`` whose ``../lib`` does NOT exist (libs live
        in ``/usr/lib/<triplet>/``) → ``is_dir()`` False → no-op;
      * macOS (Homebrew or system) → ``dyld`` ignores ``LD_LIBRARY_PATH`` → no
        effect regardless.
    A non-symlink ``/usr/bin/initdb`` on Linux would prepend ``/usr/lib`` (already
    the default path) — a benign, persistent env on the started ``postgres``. The
    durable fix is an RPATH in the bundle build (nexus-iytd3); this consumer-side
    guard makes the already-published bundle work for nx-managed provisioning.
    """
    base = dict(os.environ if env is None else env)
    if _on_windows(platform):
        # Windows loads a DLL from the executable's own directory, and the
        # Windows bundle keeps its DLLs beside the .exe files (RDR-224). There
        # is no loader search variable to set, and PATH is left alone.
        return base
    try:
        lib_dir = Path(cmd[0]).resolve().parent.parent / "lib"
    except (IndexError, OSError):
        return base
    if lib_dir.is_dir():
        existing = base.get("LD_LIBRARY_PATH", "")
        base["LD_LIBRARY_PATH"] = (
            f"{lib_dir}{os.pathsep}{existing}" if existing else str(lib_dir)
        )
    return base


#: Wall-clock backstops for the PostgreSQL subprocesses this module spawns
#: (nexus-9dkxu). These are NOT performance targets and must not be tuned
#: down to fit a measurement. Their whole job is to turn "hangs forever"
#: into "fails in finite time", so each is deliberately far above anything
#: a working box produces; a bound tight enough to fire on a slow box is a
#: NEW failure mode on the install path, which is strictly worse than the
#: hang it replaces.
#:
#: Measured 2026-09-23 by driving real ``provision()`` runs on an M-series
#: Mac with NVMe (16 cores, 128 GB), worst observed per command:
#:
#:     initdb          2.86 s   (idle 1.44 s; 0.82 s on the internal volume)
#:     createdb        0.21 s   (idle 0.09 s)
#:     pg_ctl start    0.14 s
#:     psql, any verb  0.10 s
#:     pg_ctl status   0.01 s
#:
#: The loaded column is 24 CPU burners against 16 cores, which doubled
#: initdb and createdb and left the rest flat -- so CPU is not the tail.
#:
#: THE MULTIPLIERS ARE A JUDGEMENT, NOT A DERIVATION, and the first
#: version of this comment blurred that. The measurement says what a fast
#: box does; it does not calibrate a slow one. The only filesystem effect
#: actually measured here is 1.65x (0.82 s internal vs 1.35 s external
#: NVMe), and nothing was measured on WSL2, a CI runner, an encrypted
#: volume or a network mount -- the cases the headroom is FOR. So read
#: 180 s for initdb as "far above anything we have seen, chosen because
#: the cost of being too generous is a longer wait on a box that is
#: already broken, while the cost of being too tight is breaking
#: provisioning on a slow box that works". A standing critic flagged the
#: original wording for presenting 63x as measurement-derived.
_INITDB_TIMEOUT_S: float = 180.0
_CREATEDB_TIMEOUT_S: float = 60.0
_PSQL_TIMEOUT_S: float = 60.0
_PG_CTL_STATUS_TIMEOUT_S: float = 30.0

#: pg_ctl start/stop with ``-w`` runs its OWN wait, whose default is 60 s
#: (PostgreSQL's ``PGCTLTIMEOUT``). This outer bound must stay ABOVE that,
#: or we would SIGKILL pg_ctl before it can report its own failure, which
#: is better worded than ours and names the log file to read.
_PG_CTL_WAIT_TIMEOUT_S: float = 120.0


def _redacted(cmd: list[str]) -> list[str]:
    """*cmd* with any credential literal scrubbed, for logs and errors.

    ``_psql`` passes SQL through ``psql -c``, and several of those
    statements are ``CREATE ROLE ... PASSWORD '<generated>'`` or
    ``ALTER ROLE ... PASSWORD '<generated>'``. argv therefore carries live
    credentials, and argv is what ``subprocess`` puts inside both
    ``CalledProcessError`` and ``TimeoutExpired``: their ``str()`` embeds
    the full command. ``commands/init.py`` echoes that text straight to the
    terminal at default verbosity on a provisioning failure and logs it,
    so a failed ALTER ROLE printed the cluster's passwords to the user's
    screen and into ``~/.config/nexus/logs/``.

    (nexus-ja4pq: the role-password statements no longer take this route. They
    go through :func:`_psql_secret`, a private temp file read by ``psql -f``, so
    those secrets are not in argv at all. This scrub stays for any other
    credential-bearing command.)

    That was live before nexus-9dkxu and is not introduced by it. It is
    fixed here rather than separately because adding ``timeout=`` adds a
    THIRD exception type carrying the same payload through these same
    lines; shipping that without the scrub would knowingly widen it.

    THE ROOT FIX IS DIFFERENT AND DELIBERATELY NOT TAKEN HERE. Passing the
    SQL on stdin instead of ``-c`` would keep secrets out of argv
    altogether, which also hides them from ``ps``. It is not equivalent:
    ``psql -c "a; b"`` sends both statements as ONE query in one implicit
    transaction, where stdin is read as a script and each statement
    auto-commits. Two call sites in this module genuinely pass
    multi-statement SQL that depends on the first shape. Converting them
    needs its own change and its own tests.

    (An earlier wording also cited DO blocks as an example. That was
    imprecise and a standing critic caught it: a DO block is a SINGLE
    statement to the parser however it is delivered, so it is unaffected
    either way. The multi-statement sites are the real constraint.)
    """
    return [redact_credentials(str(part)) for part in cmd]


def _run(
    cmd: list[str],
    *,
    check: bool = True,
    capture: bool = True,
    env: dict | None = None,
    cwd: str | os.PathLike[str] | None = None,
    timeout: float,
    kill_on_interrupt: bool = False,
) -> subprocess.CompletedProcess:
    """Run a subprocess, raising on non-zero exit when *check* is True.

    *kill_on_interrupt* reaches ``run_bounded`` only when True: an interrupt then kills
    and reaps the child's group before it propagates (the pg-upgrade command, nexus-j738q).

    *cwd* is for the pg_upgrade command (``nx daemon service pg-upgrade``),
    which writes its follow-up scripts into the directory it runs from.

    THE CHOKE POINT for the root refusal. Every PostgreSQL subprocess this
    module spawns -- initdb, pg_ctl, psql, createdb -- routes through here,
    so this is the one place a new caller cannot bypass. The two earlier
    guards stay because each buys something this one cannot:
    ``_provision_postgres_step`` refuses before the ~100MB bundle DOWNLOAD,
    which is not a subprocess and never reaches here, and ``provision``
    refuses at the public API boundary rather than from inside a helper
    several frames down.

    Guarding here is what closes the CLASS rather than one instance
    (nexus-ov1oq). ``storage_service_daemon._ensure_pg_running`` imports
    ``_start_cluster`` directly and never calls ``provision``, so a
    root-launched ``nx daemon service start`` -- or an automatic PG respawn
    under root -- bypassed both earlier guards and surfaced initdb's bare
    exit status wrapped in a StorageServiceStartError. Both standing
    reviewers found that path independently while reviewing the guard that
    did not cover it. It refuses here now, and the daemon's own handler
    interpolates the exception text, so the remedy travels with it.

    ``timeout`` is a BACKSTOP, not a budget -- see the module constants
    above for the measurements behind each value and why they are loose.

    It is REQUIRED and has no default, for the reason
    :func:`~nexus.bounded_subprocess.run_bounded` gives for its own:
    "a default would let a new site inherit someone else's number". This
    function shipped with ``timeout: float = _PSQL_TIMEOUT_S`` for a few
    hours and the standing critic pointed out that it reproduced exactly
    the anti-pattern the helper was designed against -- roughly twenty
    call sites reached it through ``_psql``/``_psql_tuples``, which
    exposed no timeout parameter at all, and silently inherited 60 s with
    no way to override. The psql default now lives on those two helpers,
    where psql IS the verb and the number is therefore about something.
    Raises ``subprocess.TimeoutExpired`` when it fires. Every known caller
    of ``provision`` and ``_start_cluster`` already catches broadly
    (``commands/init.py``, ``storage_service_daemon`` in two places), so
    this does not escape as a new unhandled type -- checked, not assumed.

    Routed through :func:`~nexus.bounded_subprocess.run_bounded` so a
    timed-out spawn's whole process group dies. That matters more here
    than at most sites: pg_ctl spawns the postmaster, which spawns its own
    children, so reaping only the direct child leaves a cluster running
    that nothing is tracking.
    """
    refuse_root()
    _log.debug("pg_provision_run", cmd=_redacted(cmd))
    try:
        if kill_on_interrupt:  # passed only when asked, so existing callers' fakes never see the keyword
            return run_bounded(
                cmd,
                timeout=timeout,
                check=check,
                cwd=cwd,
                env=_bundle_lib_env(cmd, env),
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
                kill_on_interrupt=True,
            )
        return run_bounded(
            cmd,
            timeout=timeout,
            check=check,
            cwd=cwd,
            env=_bundle_lib_env(cmd, env),
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
        )
    except subprocess.TimeoutExpired as exc:
        # Rebuild rather than mutate: TimeoutExpired.cmd is what str() reads.
        raise subprocess.TimeoutExpired(
            _redacted(cmd), exc.timeout, output=exc.output, stderr=exc.stderr
        ) from None
    except subprocess.CalledProcessError as exc:
        raise subprocess.CalledProcessError(
            exc.returncode, _redacted(cmd), output=exc.output, stderr=exc.stderr
        ) from None
    except OSError as exc:
        # nexus-cntvz: the up-front probe can say "ran" while Windows blocks
        # the real bundle (a signed interpreter makes its stand-in pass). The
        # first bundle binary then fails here; name the cause, not the raw code.
        if getattr(exc, "winerror", None) == _SAC_BLOCKED_WINERROR:
            _log.error("pg_provision_blocked_by_application_control", cmd=_redacted(cmd)[:1])
            raise PgSmartAppControlError(smart_app_control_remedy()) from None
        raise


def _superuser_password(port: int) -> str | None:
    """The bootstrap superuser's password for the cluster on *port*, or None.

    The scoped value (:func:`superuser_auth`, :func:`provision`) wins. Failing
    that, the live ``pg_credentials`` is consulted, but only when it names this
    port, so a caller that reads the live credentials for its own port
    (``upgrade_finish``'s two repair legs, the best-effort backfills below)
    authenticates without being edited, and one pointed at a different
    cluster never borrows this one's password.
    """
    scoped = _SUPERUSER_PASSWORD.get()
    if scoped:
        return scoped
    try:
        import nexus.config as _config  # noqa: PLC0415 — deferred, circular-dep avoidance

        creds = _read_credentials(_config.nexus_config_dir() / CREDENTIALS_FILENAME)
    except Exception:  # noqa: BLE001 — no readable live credentials means no ambient password
        return None
    if creds.get("PG_PORT") != str(port):
        return None
    return creds.get(SUPERUSER_PASS_KEY) or None


def _client_env(port: int) -> dict[str, str] | None:
    """The environment for a superuser client process, or None for "inherit".

    The password travels as ``PGPASSWORD`` in the CHILD's environment only. It
    never appears in argv, which any local account can read from ``ps``.
    """
    password = _superuser_password(port)
    if password is None:
        return None
    return {**os.environ, "PGPASSWORD": password}


def _psql(
    bins: PgBinaries, port: int, db: str, user: str, sql: str,
    *, timeout: float = _PSQL_TIMEOUT_S,
) -> subprocess.CompletedProcess:
    """Execute *sql* via psql against the local cluster."""
    extra = {} if (env := _client_env(port)) is None else {"env": env}
    return _run(
        [str(bins.psql), "-w", "-h", "127.0.0.1", "-p", str(port),
         "-U", user, "-d", db, "-c", sql],
        timeout=timeout,
        **extra,
    )


def _sql_literal(value: str) -> str:
    """*value* as a single-quoted SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def _sql_ident(name: str) -> str:
    """*name* as a double-quoted SQL identifier."""
    return '"' + name.replace('"', '""') + '"'


def _psql_secret(
    bins: PgBinaries, port: int, db: str, user: str, sql: str,
    *, timeout: float = _PSQL_TIMEOUT_S,
) -> subprocess.CompletedProcess:
    """Run *sql*, which carries a secret, without putting it on a command line.

    ``psql -c`` would put ``CREATE ROLE ... PASSWORD '<secret>'`` in argv for any
    local account to read from ``ps`` (and into a ``CalledProcessError``, which
    :func:`_redacted` scrubs but which should not carry it at all). The text goes
    to a private temp file, ``psql -f`` reads it, and the file is deleted whether
    or not psql succeeds.

    Statements in the file run one at a time in a single session with
    ``ON_ERROR_STOP``, so a ``SET`` ahead of an ``ALTER ROLE`` applies to it.
    That is not the single implicit transaction ``-c "a; b"`` gives, so a caller
    whose statements must be atomic uses ``BEGIN`` / ``COMMIT`` in the text.
    """
    fd, sql_path = tempfile.mkstemp(prefix=".pg_sql_", suffix=".sql")
    try:
        try:
            restrict_to_owner(sql_path)  # before any secret byte is written
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(sql if sql.endswith("\n") else sql + "\n")
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        extra = {} if (env := _client_env(port)) is None else {"env": env}
        return _run(
            [str(bins.psql), "-X", "-w", "-h", "127.0.0.1", "-p", str(port),
             "-U", user, "-d", db, "-v", "ON_ERROR_STOP=1", "-f", sql_path],
            timeout=timeout,
            **extra,
        )
    finally:
        with contextlib.suppress(OSError):
            os.unlink(sql_path)


def _db_exists(bins: PgBinaries, port: int, superuser: str, dbname: str) -> bool:
    res = _psql(
        bins, port, "postgres", superuser,
        f"SELECT 1 FROM pg_database WHERE datname = '{dbname}'"
    )
    return "1 row" in res.stdout


def _role_exists(bins: PgBinaries, port: int, superuser: str, rolename: str) -> bool:
    res = _psql(
        bins, port, "postgres", superuser,
        f"SELECT 1 FROM pg_roles WHERE rolname = '{rolename}'"
    )
    return "1 row" in res.stdout


def windows_superuser_name(identity: str) -> str:
    """The cluster superuser's role name for a Windows service identity (the
    user SID from :func:`nexus.daemon.service_registry.service_identity`).

    ``nx_`` plus the first 16 hex digits of the SID's SHA-256, for four reasons:

    * STABLE. The SID survives renaming the account and is not settable through
      ``USERNAME`` the way the login name is, so the name written by ``initdb``
      today is the name every later start and repair derives.
    * LEGAL UNQUOTED. Lowercase letters, digits and underscore, starting with a
      letter. A SID is not (``S-1-5-21-...`` has hyphens and an upper-case
      letter), and a login name can carry spaces, upper case or non-ASCII
      characters; several call sites in this module interpolate the name into
      SQL without quoting it.
    * BOUNDED. PostgreSQL role names stop at 63 bytes and a SID with fifteen
      sub-authorities is longer than that; a digest is always 19 characters.
    * NEVER RESERVED. ``pg_`` is a reserved role prefix; ``nx_`` is not.

    The name carries no information a reader needs: it is an internal handle,
    not an identity anyone types, and not a secret either (a SID is readable by
    other accounts), which is why the cluster authenticates the role with a
    password (nexus-ja4pq) rather than relying on the name.
    """
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return f"nx_{digest}"


def bootstrap_superuser(
    *, platform: str | None = None, identity: Callable[[], str] | None = None
) -> str:
    """The OS identity that owns this box's local cluster's superuser role.

    initdb is run with ``--username <this>`` (see :func:`_init_cluster`), and
    the cluster's ``pg_hba.conf`` is ``scram-sha-256`` for local TCP, so a caller
    opens a superuser session as this identity only with the password recorded
    as :data:`SUPERUSER_PASS_KEY` in ``pg_credentials`` (nexus-ja4pq; it was
    ``--auth=trust``, open to every OS account on the box). A single source of truth so
    :func:`provision` and any later repair path that needs a superuser
    session on an ALREADY-RUNNING cluster (e.g.
    :func:`heal_diag_view_grants_and_ownership`, nexus-cfgo9) resolve the
    SAME identity — a second, independently re-derived copy of this
    expression is exactly the drift class this module's docstring warns
    about elsewhere (nexus-b6qlf).

    POSIX: the ``USER`` / ``LOGNAME`` login name, as before. Windows
    (nexus-f9bgu.18): :func:`windows_superuser_name` of the service identity
    (the user SID), never ``USER`` or ``LOGNAME``, which Windows does not set.
    *platform* and *identity* are test seams.
    """
    if _on_windows(platform):
        if identity is None:
            from nexus.daemon.service_registry import service_identity  # noqa: PLC0415 — deferred: the daemon package imports this module's callers

            def identity() -> str:
                return service_identity(platform=platform)

        return windows_superuser_name(identity())
    return os.environ.get("USER") or os.environ.get("LOGNAME") or "postgres"


def _psql_tuples(
    bins: PgBinaries, port: int, db: str, user: str, sql: str,
    *, timeout: float = _PSQL_TIMEOUT_S,
) -> str:
    """Execute *sql* via psql in tuple-only, unaligned mode (``-t -A``).

    Unlike :func:`_psql` (human ``-c`` output, used for existence probes via
    ``"1 row" in stdout``), this returns bare, parseable values — a scalar or
    ``|``-separated row — the same convention ``tests/db/test_pg_provision.py``'s
    ``_query`` helper already uses.
    """
    extra = {} if (env := _client_env(port)) is None else {"env": env}
    res = _run(
        [str(bins.psql), "-w", "-h", "127.0.0.1", "-p", str(port),
         "-U", user, "-d", db, "-t", "-A", "-c", sql],
        timeout=timeout,
        **extra,
    )
    return res.stdout.strip()


def heal_diag_view_grants_and_ownership(
    bins: PgBinaries, port: int, os_user: str,
) -> list[str]:
    """Repair ``nexus.diag_chash_conformance`` grants/ownership on an
    EXISTING cluster (nexus-cfgo9, GH #1402's second symptom).

    Two independent, idempotent repairs, both run as the cluster superuser
    (*os_user*, see :func:`bootstrap_superuser`) — GRANT and ALTER OWNER
    only, NO DDL that creates or alters the view's definition (view
    CREATION remains provisioning's job,
    :func:`_provision_diag_conformance_view` — ALL DDL belongs to Liquibase
    or that one provisioning path, never duplicated here):

    1. **Missing-grant class**: ``nexus_diag`` lacks SELECT on the view —
       re-issue the GRANT (a repeat grant is a Postgres no-op).
    2. **Ownership-fragmentation class (nexus-vounk)**: the view is owned by
       a role that is neither superuser nor BYPASSRLS — e.g. ``nexus_admin``,
       from the documented bring-your-own-Postgres workaround
       (``docs/configuration.md`` §3) run without genuine superuser access.
       Under FORCE RLS a view counts cross-tenant rows ONLY when its owner is
       RLS-exempt (the nexus-vounk lesson); a non-exempt owner silently
       degrades every future probe toward the legacy-statement fallback (or
       a false-clean 0-vs-N gap on the direct fallback route). Repaired via
       ``ALTER VIEW ... OWNER TO`` back to *os_user* — BUT ONLY for the
       LEGACY generation; see the generation guard below.

    GENERATION GUARD (RDR-194 P3c companion fix, nexus-v5lk3, 2026-08-17):
    this repair PREDATES ``taxonomy-011-8`` (RDR-194 P3c), which made the
    view Liquibase-owned — created by ``nexus_admin`` (NOSUPERUSER, no
    BYPASSRLS) with ``WITH (security_invoker = true)``, the PG15+ option
    that evaluates row-level security against the INVOKING role rather than
    the view's OWNER. For that generation, RLS-exemption of the OWNER is no
    longer what makes the view see cross-tenant rows — ``nexus_diag``'s own
    BYPASSRLS does, regardless of who owns the view. Left unguarded, this
    function would keep reassigning a correctly-functioning
    ``nexus_admin``-owned view back to the superuser on every finish pass
    FOREVER (``nexus_admin`` structurally can never satisfy
    ``rolsuper OR rolbypassrls``), permanently defeating changeset 8's own
    "closes the reprovisioning gap permanently" claim and forcing its
    ``runAlways`` ``CREATE OR REPLACE`` to perpetually
    ``insufficient_privilege``-skip against a view it no longer owns. The
    guard below detects the ``security_invoker`` reloption and skips the
    ownership-fragmentation repair entirely for that generation — the grant
    repair (item 1) is UNCHANGED and still runs for both generations, since
    a missing ``nexus_diag`` grant is a real gap regardless of which
    generation owns the view.

    Returns human-readable action lines — empty when the view does not exist
    (nothing to heal; view creation is provisioning's job, not this
    function's) or when nothing needs repair (the common case, including the
    new generation once it is functioning correctly).
    Best-effort at the CALL SITE (:func:`nexus.upgrade_finish.heal_diag_view`)
    — this function itself raises on a genuine psql failure so the caller's
    degrade-cleanly wrapper can log it, matching every other repair helper
    in this module.
    """
    from nexus.db.chash_tables import DIAG_CONFORMANCE_VIEW  # noqa: PLC0415 — deferred, keeps provision import-light

    schema, relname = DIAG_CONFORMANCE_VIEW.split(".", 1)
    actions: list[str] = []

    exists = _psql_tuples(
        bins, port, NEXUS_DB_NAME, os_user,
        "SELECT 1 FROM pg_class c JOIN pg_namespace n "
        "ON n.oid = c.relnamespace "
        f"WHERE n.nspname = '{schema}' AND c.relname = '{relname}'",
    )
    if exists != "1":
        return actions

    if not _role_exists(bins, port, os_user, "nexus_diag"):
        # No diag role to grant to at all (pre-P2.1 install); role creation
        # is _backfill_diag_role's job, not this function's narrower scope.
        return actions

    # GENERATION GUARD (nexus-v5lk3): security_invoker=true means RLS
    # evaluates against the INVOKING role, not the owner — RLS-exemption of
    # the owner is no longer load-bearing for this view, so the
    # ownership-fragmentation repair below must not fire regardless of who
    # owns it. Checked via the reloption directly (not merely "is the owner
    # nexus_admin"), so a future non-nexus_admin creator of a
    # security_invoker view is equally exempted — the invariant that
    # matters is the view's OWN declared semantics, not a specific role name.
    is_new_generation = _psql_tuples(
        bins, port, NEXUS_DB_NAME, os_user,
        "SELECT EXISTS (SELECT 1 FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace, "
        "unnest(coalesce(c.reloptions, '{}'::text[])) o "
        f"WHERE n.nspname = '{schema}' AND c.relname = '{relname}' "
        "AND o = 'security_invoker=true')",
    ) == "t"

    # Ownership-fragmentation repair first: GRANT below is meaningless if the
    # owner itself cannot see cross-tenant rows to begin with — order this
    # side so the log/action narrative reads cause-then-effect.
    owner_row = "" if is_new_generation else _psql_tuples(
        bins, port, NEXUS_DB_NAME, os_user,
        "SELECT r.rolname, (r.rolsuper OR r.rolbypassrls) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_roles r ON r.oid = c.relowner "
        f"WHERE n.nspname = '{schema}' AND c.relname = '{relname}'",
    )
    parts = owner_row.split("|")
    if len(parts) == 2:
        owner_name, exempt_flag = parts[0], parts[1]
        if exempt_flag != "t":
            # os_user is a real OS account name (e.g. "hal.hildebrand") and
            # is NOT a valid unquoted Postgres identifier -- double-quote it
            # (bootstrap_superuser's docstring: same identity used to -U
            # connect, where libpq's startup packet has no such restriction,
            # so this is the one place in this module that must quote it).
            # Belt-and-suspenders (code-review LOW): escape an embedded
            # double-quote by doubling it, the standard Postgres quoted-
            # identifier escape -- os_user is OS-controlled, not attacker
            # input, so this is defense-in-depth, not a real vulnerability
            # under the threat model.
            quoted_os_user = os_user.replace('"', '""')
            _psql(
                bins, port, NEXUS_DB_NAME, os_user,
                f'ALTER VIEW {DIAG_CONFORMANCE_VIEW} OWNER TO "{quoted_os_user}"',
            )
            actions.append(
                f"healed: {DIAG_CONFORMANCE_VIEW} was owned by non-RLS-exempt "
                f"role {owner_name!r} (ownership fragmentation, GH #1402) — "
                f"reassigned to the superuser bootstrap role {os_user!r}"
            )

    has_grant = _psql_tuples(
        bins, port, NEXUS_DB_NAME, os_user,
        f"SELECT has_table_privilege('nexus_diag', '{DIAG_CONFORMANCE_VIEW}', "
        "'SELECT')",
    )
    if has_grant != "t":
        _psql(
            bins, port, NEXUS_DB_NAME, os_user,
            f"GRANT SELECT ON {DIAG_CONFORMANCE_VIEW} TO nexus_diag",
        )
        actions.append(
            f"healed: nexus_diag lacked SELECT on {DIAG_CONFORMANCE_VIEW} "
            "(missing-grant class, GH #1402) — granted"
        )

    return actions


def reassign_diag_view_owner_before_restart(
    bins: PgBinaries, port: int, os_user: str,
) -> list[str]:
    """RDR-194 P3c companion fix (nexus-v5lk3, 2026-08-17): proactively
    transfer ``nexus.diag_chash_conformance``'s ownership to ``nexus_admin``,
    AS THE SUPERUSER, immediately before restarting the storage service into
    a converged engine binary.

    THE CRASH-LOOP THIS CLOSES. On essentially every EXISTING local install
    (round-2 final verification, T2 nexus/rdr194-p3c-round2-final-
    verification-2026-08-17 [22764]), ``nexus.diag_chash_conformance`` is
    superuser-owned RIGHT NOW: nothing ``nexus_admin``-owned has EVER
    created this view before ``taxonomy-011-8`` (brand new, RDR-194 P3c),
    and both ``_provision_diag_conformance_view`` (superuser-run, every
    ``nx daemon service start``) and, until this same fix round,
    ``heal_diag_view_grants_and_ownership`` (actively reassigning drift back
    to the superuser) have kept it that way continuously. The first time
    such an install's on-disk engine binary is swapped to a version
    carrying ``taxonomy-011-1``, that changeset's own ownership-guarded
    ``DROP VIEW`` raises ``insufficient_privilege`` (``nexus_admin`` does
    not own a superuser-owned view) and RAISE EXCEPTIONs with a NAMED
    remedy (RDR-194 critical fix round 2, bead nexus-7ec4i) — correctly, by
    design, since PostgreSQL structurally refuses ``ALTER COLUMN TYPE``
    while ANY view depends on the column regardless of ownership (verified
    empirically that same round). Correct as a FAILURE MODE does not make
    it an acceptable STEADY STATE: with nothing in the local upgrade path
    ever transferring ownership proactively, this fires on literally every
    existing local install's first restart into the new engine — a mass
    wedge, not a rare edge case. This function is the missing proactive
    transfer.

    WHY REASSIGN, NOT DROP: ``ALTER VIEW ... OWNER TO nexus_admin`` makes
    ``nexus_admin`` (Liquibase's migration role) the owner of WHATEVER view
    currently exists, regardless of its definition or prior owner — so
    ``taxonomy-011-1``'s own guarded ``DROP VIEW IF EXISTS`` then succeeds
    cleanly (the migration role owns what it is dropping) and
    ``taxonomy-011-8`` recreates the view fresh and correctly from the
    current generator. No window where the view is absent; no dependency
    on the view's possibly-stale definition being compatible with anything
    — this function never touches the view's DEFINITION, only its OWNER.

    TWO CALLERS, ONE PRIMARY (RDR-194 critical fix round 4, nexus-rkn3i,
    2026-08-17 — round 3's original wiring below was found INCOMPLETE, not
    wrong):

    1. **PRIMARY, universal**: :func:`provision`'s own fast idempotency
       path (the "already provisioned" branch, alongside its sibling
       backfills ``_backfill_diag_role`` / ``_backfill_pg_monitor_admin_option``
       / ``_backfill_svc_noinherit``). That path is reached by
       ``nexus.daemon.storage_service_daemon._backfill_provision_grants``,
       called from ``_ensure_pg_running`` at Step 1 of EVERY
       ``_start_locked`` — i.e. EVERY service start, full stop, regardless
       of trigger: ``nx daemon service start`` itself, the printed remedy
       after ``nx daemon service install-binary <tag>``, OS-level
       launchd/systemd autostart units, and
       :func:`nexus.upgrade_finish.converge_engine`'s own restart. Round 3
       wired this function ONLY into ``converge_engine``'s two
       restart-triggering call sites, which substantive-critic's round-3
       verification (T2 nexus/rdr194-p3c-round3-final-verification-
       2026-08-17 [22766]) proved does NOT cover ``install-binary``'s own
       documented restart path (the exact escape hatch
       ``converge_engine``'s own NEEDS-HUMAN/DEFERRED messages point
       operators at), and — worse — leaves a box that wedges via ANY
       unwired path with NO automated recovery: ``converge_engine``'s own
       decision tree treats "service not up" as an ordinary silent state,
       so a crash-looped box just stays wedged. Wiring at the fast-path
       choke point closes BOTH gaps: every current and FUTURE restart path
       inherits the fix with no per-path patching (the same posture every
       other backfill in that block already has), and recovery becomes
       AUTOMATIC — a previously-wedged install's very next
       ``nx daemon service start`` reassigns ownership here, at Step 1,
       BEFORE the service binary is even spawned at Step 2, so the walk
       that follows sees a ``nexus_admin``-owned view and completes.
    2. **Secondary, redundant-but-harmless**: :func:`nexus.upgrade_finish.
       converge_engine`'s own two restart-triggering call sites (KEPT, not
       removed, per Hal's explicit "belt-and-braces" instruction). On the
       ``converge_engine`` path specifically, this call now runs TWICE in
       quick succession for the same restart — once here (via
       ``converge_engine`` itself, before its own ``_restart_and_verify``)
       and once more moments later (via the service-start subprocess that
       ``_restart_and_verify`` spawns, which reaches the PRIMARY caller
       above through the normal boot sequence). The second call is always
       a no-op (the first already made the view ``nexus_admin``-owned).
       Kept because it costs one extra idempotent psql round-trip on a path
       that already budgets far more than that for the restart itself, and
       because removing it would re-introduce exactly the kind of
       single-point-of-failure reasoning that made round 3's coverage gap
       possible in the first place — two independent code paths reaching
       the same safe state is a strictly stronger guarantee than one.

    WHY THIS IS SAFE TO WIRE UNCONDITIONALLY, NOT GATED ON A HARDCODED
    ENGINE-VERSION NUMBER: this function is QUERY-DRIVEN (it checks the
    view's CURRENT owner, not any version string) — a no-op when the view
    is absent or already ``nexus_admin``-owned. Running it on EVERY service
    start, including on engines below the taxonomy-011 floor, is harmless:
    a pre-P3c view has no ownership-dependent DDL of its own to violate, so
    an early ownership transfer there changes nothing observable until
    ``taxonomy-011-1`` eventually runs. No separate floor-version constant
    to introduce, track, or let drift.

    No-op, loudly reported as such via an empty action list, when: the view
    does not exist yet (nothing to transfer — provisioning or a later
    Liquibase pass creates it fresh, already ``nexus_admin``-owned via
    ``taxonomy-011-8`` if that engine is what boots next), or is ALREADY
    ``nexus_admin``-owned (the steady state after a successful
    ``taxonomy-011`` walk — reassigning to the same owner would be a
    Postgres no-op anyway, but is skipped here for a clean action-line log
    instead of reporting a healed-nothing "fix").

    Best-effort at BOTH call sites, matching :func:`heal_diag_view_grants_and_ownership`'s
    own posture: this function itself raises on a genuine psql failure, and
    each caller wraps it in its own independent try/except that degrades to
    a warning log — a probe/repair that cannot run must never abort the
    restart or service start it exists to protect. See the PRIMARY caller
    in :func:`provision`'s fast idempotency path, and the SECONDARY caller
    in :func:`nexus.upgrade_finish.converge_engine` (via that module's own
    ``_reassign_diag_view_before_restart`` wrapper).
    """
    from nexus.db.chash_tables import DIAG_CONFORMANCE_VIEW  # noqa: PLC0415 — deferred, keeps provision import-light

    schema, relname = DIAG_CONFORMANCE_VIEW.split(".", 1)
    actions: list[str] = []

    owner = _psql_tuples(
        bins, port, NEXUS_DB_NAME, os_user,
        "SELECT r.rolname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_roles r ON r.oid = c.relowner "
        f"WHERE n.nspname = '{schema}' AND c.relname = '{relname}'",
    )
    if not owner:
        return actions  # view absent — nothing to transfer
    if owner == "nexus_admin":
        return actions  # already the Liquibase-owned generation

    _psql(
        bins, port, NEXUS_DB_NAME, os_user,
        f"ALTER VIEW {DIAG_CONFORMANCE_VIEW} OWNER TO nexus_admin",
    )
    actions.append(
        f"transferred {DIAG_CONFORMANCE_VIEW} ownership from {owner!r} to "
        "'nexus_admin' before restarting the storage service (nexus-v5lk3) "
        "— RDR-194 P3c's taxonomy-011-1 changeset guards its own DROP VIEW "
        "against foreign ownership and fails the whole migration rather "
        "than silently tolerate it; this pre-transfer is what lets that "
        "guard's happy path succeed on an existing install"
    )
    return actions


# ── Core provisioning steps ────────────────────────────────────────────────────


def _initdb_argv(
    bins: PgBinaries,
    pgdata: Path,
    os_user: str,
    *,
    auth: str,
    pwfile: str | None = None,
) -> list[str]:
    """The ``initdb`` command line for a cluster nx creates: the one place its options live.

    :func:`_init_cluster` builds its command here, and so does the pg_upgrade
    command (``nx daemon service pg-upgrade``), which needs the same encoding,
    locale and superuser name with ``--auth=trust`` and no password file, so the
    cluster it creates is the one ``pg_upgrade`` can fill (nexus-j738q).
    """
    argv = [
        str(bins.initdb),
        "-D", str(pgdata),
        "--no-locale", "-E", "UTF8",
        f"--auth={auth}",
    ]
    if pwfile is not None:
        argv.append(f"--pwfile={pwfile}")
    argv += ["--username", os_user]
    return argv


def _init_cluster(
    bins: PgBinaries,
    pgdata: Path,
    os_user: str,
    *,
    superuser_password: str,
    platform: str | None = None,
) -> bool:
    """Run initdb to create a new cluster that authenticates with a password.

    Returns True when initdb ran (new cluster), False when the cluster
    already exists (PG_VERSION marker present — idempotent skip).

    ``--auth=scram-sha-256`` writes every ``pg_hba.conf`` line with that method
    (nexus-ja4pq; it was ``trust``, which let any local OS account in as the
    superuser). ``--pwfile`` gives the bootstrap superuser its password at
    creation, so no window exists in which the cluster takes connections without
    one. The password goes through a private temp file because it must not sit
    on a command line; the file is created owner-only before the secret is
    written and deleted whether or not initdb succeeds.
    """
    if (pgdata / _PG_VERSION_MARKER).exists():
        _log.info("pg_cluster_exists_skip_initdb", pgdata=str(pgdata))
        return False

    pgdata.mkdir(parents=True, exist_ok=True)
    # Windows: an explicit user ACE on the data directory BEFORE initdb fills
    # it, or an elevated session under a 0o700 config dir dies 0xC0000135
    # (see grant_user_tree_access). A no-op on POSIX.
    grant_user_tree_access(pgdata, platform=platform)
    # Beside the data directory, not inside it: initdb refuses a non-empty target.
    fd, pwfile = tempfile.mkstemp(dir=pgdata.parent, prefix=".pg_pwfile_")
    try:
        try:
            restrict_to_owner(pwfile)  # before any secret byte is written
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(superuser_password + "\n")
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        _run(
            _initdb_argv(bins, pgdata, os_user, auth=SCRAM, pwfile=pwfile),
            timeout=_INITDB_TIMEOUT_S,
        )
    finally:
        with contextlib.suppress(OSError):
            os.unlink(pwfile)
    _log.info("pg_cluster_initialised", pgdata=str(pgdata), auth=SCRAM)
    return True


#: ``max_locks_per_transaction`` the managed block sets (nexus-o26hs). The engine's
#: RDR-225 walk creates models x tenants x 2 leaf partitions in one transaction, and
#: its boot preflight (WalkLockPreflight) refuses when their locks would not fit the
#: lock table: at PostgreSQL's default of 64 that is about 48 tenants at four models,
#: at 128 about 99. Each step of 64 costs the cluster about 1.5 MB of shared memory.
#: Takes effect at the next PostgreSQL start: every path that starts the cluster
#: (provision, the supervisor's ``_ensure_pg_running``, the replace quiesce)
#: rewrites the managed block first, so ``nx daemon service stop --with-pg`` then
#: ``nx daemon service start`` applies it to an existing install.
MANAGED_MAX_LOCKS_PER_TRANSACTION: int = 128

#: An active (uncommented) ``max_locks_per_transaction`` directive, ``=`` optional,
#: any case, as PostgreSQL's conf parser accepts it.
_MAX_LOCKS_DIRECTIVE = re.compile(r"^\s*max_locks_per_transaction(\s*=|\s)", re.IGNORECASE)
_MAX_LOCKS_VALUE = re.compile(r"^\s*max_locks_per_transaction\s*=?\s*'?(\d+)'?\s*(#.*)?$", re.IGNORECASE)


def _configure_cluster(pgdata: Path, port: int) -> None:
    """Append port, listen_addresses, (empty) unix_socket_directories and
    max_locks_per_transaction.

    We run TCP-only (``listen_addresses = '127.0.0.1'``; all clients connect via
    ``-h 127.0.0.1``). Omitting ``-k`` from pg_ctl does NOT suppress the Unix
    socket — Postgres still opens one in the config-default
    ``unix_socket_directories``, which on Debian/PGDG is the postgres-owned
    ``/var/run/postgresql``. A non-``postgres`` OS user then fails at startup
    (``could not create lock file …/.s.PGSQL.<port>.lock: Permission denied``).
    Setting it empty disables the socket entirely, which also sidesteps the
    macOS 104-char socket-path limit that motivated dropping ``-k``. (nexus-6laob)

    ``max_locks_per_transaction`` (:data:`MANAGED_MAX_LOCKS_PER_TRANSACTION`) is
    written only when the conf outside the block does not already set it: the block
    comes last and PostgreSQL takes the last value, so ours would override, and
    could lower, the user's own (nexus-o26hs). Only this file is read: a value set
    in an ``include``d file is not seen, and the block would override it. A value
    raised by hand on the managed line is kept when it is above the default.
    """
    conf_path = pgdata / "postgresql.conf"
    conf_text = conf_path.read_text(encoding="utf-8") if conf_path.exists() else ""
    # Drop the entire prior nexus-managed block so re-running is idempotent.
    # The block is delimited by BEGIN/END sentinels — filtering only the comment
    # lines (the old behaviour) left the value lines to accumulate on every
    # re-run, duplicating directives (nexus-6laob).
    begin, end = "# nexus-managed: BEGIN", "# nexus-managed: END"
    lines: list[str] = []
    skipping = False
    # A value raised by hand on the managed line itself (where the engine's refusal
    # sends a reader of postgresql.conf) is kept rather than reset (nexus-o26hs).
    managed_max_locks = MANAGED_MAX_LOCKS_PER_TRANSACTION
    for l in conf_text.splitlines():
        if l == begin:
            skipping = True
            continue
        if l == end:
            skipping = False
            continue
        if skipping:
            if m := _MAX_LOCKS_VALUE.match(l):
                managed_max_locks = max(managed_max_locks, int(m.group(1)))
            continue
        # Drop stale pre-sentinel managed comment lines (e.g. "# nexus-managed:
        # port") left by an older nexus. Their value lines (port =, listen_
        # addresses =) are left untouched — PG last-wins makes the new block
        # authoritative, and we must not clobber a user's own directive.
        if l.startswith("# nexus-managed:"):
            continue
        lines.append(l)
    if skipping:
        # An earlier write was truncated mid-block (BEGIN without END). Don't
        # silently swallow everything after it — surface the anomaly.
        _log.warning("pg_conf_unterminated_managed_block", path=str(conf_path))
    lines += [
        begin,
        f"port = {port}",
        f"listen_addresses = '127.0.0.1'",
        # Omitting -k does NOT disable the Unix socket; empty disables it (see
        # docstring). Required for non-postgres OS users on Debian/Ubuntu.
        f"unix_socket_directories = ''",
    ]
    if not any(_MAX_LOCKS_DIRECTIVE.match(l) for l in lines):
        lines.append(f"max_locks_per_transaction = {managed_max_locks}")
    lines.append(end)
    _replace_conf(conf_path, "\n".join(lines) + "\n")


#: Age past which a staged conf file is taken to be a killed writer's (nexus-bt46b).
_STALE_STAGING_S: float = 600.0

#: Windows: ``os.replace`` needs delete access to its target, so a handle another
#: process holds without delete sharing (an indexer, antivirus scanning the file
#: just written, WinError 5 or 32) fails it for a moment. Five attempts over about
#: a second, then the original error; POSIX is one bare call.
_REPLACE_DELAYS_S: tuple[float, ...] = (0.1, 0.2, 0.3, 0.4)


def _replace_retrying(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
    """``os.replace`` for every atomic temp-then-replace write in this module,
    retried briefly on Windows (Windows flake run 46740296752)."""
    replace_with_retry(
        src, dst, sleep=time.sleep, replace=os.replace,
        delays=_REPLACE_DELAYS_S, raise_original=True,
    )


def _replace_conf(conf_path: Path, text: str) -> None:
    """Write *text* to *conf_path* whole or not at all (nexus-bt46b).

    Staged in a uniquely named file beside the conf and swapped in with
    ``os.replace``, so a crash, a full disk, a concurrent reader or a second
    writer never meets a truncated conf, which PostgreSQL would start on with
    its defaults; two writers each publish a whole file and the last one wins.
    A symlinked conf is written through to its target, as a plain write would
    be. The staged file takes the conf's mode, and its owner when run as root.
    A conf this process may not write is refused as a plain write would be: a
    rename would replace a file its owner made read-only.
    """
    target = Path(os.path.realpath(conf_path))
    if target.exists() and not os.access(target, os.W_OK):
        raise PermissionError(f"{target} is not writable")
    prefix = f".{target.name}."
    # A staged file a killed writer left behind; a live writer's is seconds old.
    cutoff = time.time() - _STALE_STAGING_S
    for stale in target.parent.glob(f"{glob.escape(prefix)}*"):
        with contextlib.suppress(OSError):
            if stale.is_file() and stale.stat().st_mtime < cutoff:
                stale.unlink()
    fd, staged = tempfile.mkstemp(dir=target.parent, prefix=prefix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if target.exists():
            shutil.copymode(target, staged)
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                st = os.stat(target)
                os.chown(staged, st.st_uid, st.st_gid)
        _replace_retrying(staged, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(staged)
        raise


def apply_managed_conf_before_start(pgdata: Path, port: int) -> bool:
    """Rewrite the managed postgresql.conf block before a cold start of an
    existing cluster (nexus-o26hs); True when it was written.

    For the start paths outside :func:`provision` (the supervisor, the replace
    quiesce). The block only carries settings PostgreSQL also runs without, so a
    conf that cannot be read or written is logged and the start goes on, as it
    did before these paths rewrote it. A data directory with no conf is left for
    :func:`_start_cluster` to report.
    """
    if not (pgdata / "postgresql.conf").is_file():
        return False
    try:
        _configure_cluster(pgdata, port)
    except (OSError, UnicodeDecodeError) as exc:
        _log.warning("pg_conf_managed_block_not_applied", pgdata=str(pgdata), error=repr(exc))
        return False
    return True


class PgStartError(RuntimeError):
    """``pg_ctl start`` failed or the postmaster never accepted connections.

    The message names the PostgreSQL log (``pg_ctl -l``) and pg_ctl's own output
    file and carries the tail of both, so the failure reads at the point it is
    raised instead of sending the user to find a file (RDR-224, nexus-f9bgu.18).
    """


class PgClusterBelowFloorError(RuntimeError):
    """The data directory was created by a PostgreSQL major below the engine's floor (nexus-hck2c).

    Raised by :func:`_start_cluster` before ``pg_ctl start``, so the user reads the version, the floor and
    the upgrade instead of pg_ctl's "database files are incompatible with server".
    """


def refuse_cluster_below_floor(pgdata: Path) -> None:
    """Raise :class:`PgClusterBelowFloorError` when ``pgdata/PG_VERSION`` names a major below the floor.

    A missing or unreadable marker is not refused here: initdb has not run, or pg_ctl will report what is
    wrong itself. The floor is the doctor's ``PG_VERSION_FLOOR`` (one constant, pinned to the engine's).
    """
    from nexus.health import PG_VERSION_FLOOR  # noqa: PLC0415 — deferred, heavy module; cold-start path only

    try:
        text = (pgdata / _PG_VERSION_MARKER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return
    head = text.split(".", 1)[0]
    if not (head.isascii() and head.isdigit()) or int(head) >= PG_VERSION_FLOOR:
        return
    # The remedy comes before the path: the supervisor's last-error line is cut at 600 characters.
    raise PgClusterBelowFloorError(
        f"the local PostgreSQL cluster was created by PostgreSQL {text} and nexus needs {PG_VERSION_FLOOR} or "
        f"newer, so it was not started. Upgrade it with 'nx daemon service pg-upgrade --old-bin <bin dir>' "
        "(pg_upgrade), or move it aside and re-run nx init if you "
        "do not need its data: see 'A local cluster older than PostgreSQL 17' in "
        "https://github.com/Hellblazer/nexus/blob/main/docs/migration-runbook.md . "
        f"Data directory: {pgdata}"
    )


class StartInterruptedError(Exception):
    """A caller's stop request ended :func:`_start_cluster`'s wait early.

    NOT a failure and not a :class:`PgStartError`: nothing went wrong with the
    cluster. ``pg_ctl`` is left running, so a postmaster it is bringing up
    carries on. PostgreSQL is left running by design, and killing ``pg_ctl``
    could strand a half-started cluster (RDR-224, nexus-f9bgu.17).
    """


#: How long :func:`_start_cluster` waits for the port after ``pg_ctl start -w``
#: returned. A constant so a test can shorten it.
_PG_ACCEPT_TIMEOUT_S: float = 30.0

#: The wait on ``pg_ctl start -w`` on Windows is a loop of waits this long.
#: A CPython ``SIGBREAK`` handler does not run while the main thread sits in
#: one long wait (T2 ``nexus_rdr/224-research-22``: 120 s of sleep, a stdin
#: read and ``Event.wait`` all ignored it; a 1.0 s sleep loop ran it within
#: 0.5 s), so a stop request sent to the supervisor during a PostgreSQL start
#: would not even be SEEN until the start returned. Matches the supervisor's
#: tick, ``service_registry.DEFAULT_HEARTBEAT_INTERVAL``.
_PG_CTL_WAIT_TICK_S: float = 1.0

#: Lines of each log file :func:`_log_tail` puts in an error message.
_LOG_TAIL_LINES: int = 40

#: ``creationflags`` of the detached ``pg_ctl start`` on Windows
#: (:func:`_pg_ctl_start_detached`, nexus-f9bgu.54): ``CREATE_NEW_PROCESS_GROUP``
#: and ``CREATE_NO_WINDOW``, so PostgreSQL gets a console of its own that no
#: console-wide CTRL_BREAK sent to the supervisor's console can reach. A named
#: constant so the real-Windows test spawns its probe children with exactly what
#: production spawns pg_ctl with. ``subprocess`` has the two names only on
#: Windows; the fallbacks are the Win32 values (``winbase.h``) so this module
#: still imports on POSIX, where the value is never used.
PG_CTL_START_CREATIONFLAGS: int = (
    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
)


def _log_tail(path: Path, *, lines: int = _LOG_TAIL_LINES) -> str:
    """The last *lines* lines of *path*, credential-scrubbed, or a marker.

    The PostgreSQL log can carry the statement text of a failed
    ``CREATE ROLE ... PASSWORD`` (the same payload :func:`_redacted` guards in
    argv), so the tail goes through ``redact_credentials`` before it reaches an
    exception message.
    """
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 16384))
            data = fh.read()
    except OSError as exc:
        return f"(cannot read {path}: {exc})"
    text = data.decode("utf-8", errors="replace")
    tail = "\n".join(text.splitlines()[-lines:])
    return redact_credentials(tail) if tail else "(empty)"


def _start_failure_message(headline: str, pgdata: Path, pglog: Path, ctl_out: Path | None) -> str:
    parts = [headline, f"PostgreSQL log: {pglog}"]
    if ctl_out is not None:
        parts.append(f"pg_ctl output: {ctl_out}")
    parts.append(f"--- tail of {pglog.name} ---\n{_log_tail(pglog)}")
    if ctl_out is not None:
        parts.append(f"--- tail of {ctl_out.name} ---\n{_log_tail(ctl_out)}")
    return "\n".join(parts)


def _pg_ctl_start_detached(
    bins: PgBinaries,
    pgdata: Path,
    port: int,
    *,
    platform: str | None = None,
    popen: Callable[..., "subprocess.Popen[bytes]"] = subprocess.Popen,
    stop_check: Callable[[], bool] | None = None,
) -> None:
    """Start the cluster with ``pg_ctl start -w`` the way Windows needs it
    (RDR-224, nexus-f9bgu.18). Not a path for POSIX, which keeps :func:`_run`.

    Three things differ from :func:`_run`, each for a measured reason:

    * pg_ctl's own stdout and stderr go to a FILE. pg_ctl hands its standard
      handles to the postmaster it starts, so a pipe stays open for the life of
      the cluster and a reader of that pipe waits forever (the spike hung on
      exactly this).
    * The postmaster must outlive this call, so pg_ctl is NOT run under
      :func:`run_bounded`: that helper assigns the child to a Windows Job Object
      with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` and closes it when the call
      returns, which terminates every descendant, the postmaster included.
      Spawning with :class:`subprocess.Popen` directly and never calling
      ``contain`` keeps pg_ctl, and the postmaster that inherits its group, out
      of any job this module owns.
    * pg_ctl is spawned with ``CREATE_NEW_PROCESS_GROUP``. The postmaster joins
      pg_ctl's console process group, and PostgreSQL on Windows treats
      CTRL_BREAK as SIGINT, a fast shutdown. Left in the supervisor's group, a
      CTRL_BREAK sent to the supervisor for a plain ``nx daemon service stop``
      would take PostgreSQL down with it (nexus-f9bgu.24 carries the proof).
    * pg_ctl is also spawned with ``CREATE_NO_WINDOW``: a hidden console of its
      own, which the postmaster inherits. The group alone is not enough. The
      stop's break is addressed to the lease's ``supervisor_pid``, and behind
      the venv trampoline that pid is not a group root; Windows then delivers
      the break to every process on the supervisor's console, whatever group
      each is in. On published 7.77.1 a plain stop shut down a PostgreSQL the
      supervisor had started (Phase 5 gate assertion 4, nexus-f9bgu.54). Off
      the supervisor's console, no event sent there can reach it. ``pg_ctl
      stop`` does not use console events, so ``--with-pg`` is unaffected.

    The root refusal that :func:`_run` gives every PostgreSQL subprocess is
    repeated here, since leaving :func:`run_bounded` would otherwise drop it.
    pg_ctl is named by absolute path: ``CreateProcess`` resolves a bare name
    against the PARENT's ``PATH``, not the child's environment.

    The wait for pg_ctl is a loop of waits no longer than
    :data:`_PG_CTL_WAIT_TICK_S` (nexus-f9bgu.17), so the supervisor's
    ``SIGBREAK`` handler can run between them. *stop_check*, when given, is
    polled after each tick; True raises :class:`StartInterruptedError`
    without killing pg_ctl.
    """
    refuse_root()
    pg_ctl = os.path.abspath(str(bins.pg_ctl))
    pglog = pgdata / "pg.log"
    ctl_out = pgdata / "pg_ctl.out"
    cmd = [pg_ctl, "-D", str(pgdata), "-l", str(pglog), "-o", f"-p {port}", "start", "-w"]
    _log.debug("pg_provision_run", cmd=_redacted(cmd), detached=True)
    env = _bundle_lib_env(cmd, None, platform=platform)
    with ctl_out.open("ab") as out:
        proc = popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=PG_CTL_START_CREATIONFLAGS,
        )
        deadline = time.monotonic() + _PG_CTL_WAIT_TIMEOUT_S
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, _PG_CTL_WAIT_TIMEOUT_S)
                returncode = proc.wait(timeout=min(_PG_CTL_WAIT_TICK_S, remaining))
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    # pg_ctl only: a postmaster it already started is what we wanted.
                    proc.kill()
                    proc.wait()
                    raise
                if stop_check is not None and stop_check():
                    raise StartInterruptedError(
                        "a stop was requested while pg_ctl was starting the cluster"
                    ) from None
    if returncode != 0:
        raise PgStartError(
            _start_failure_message(
                f"pg_ctl start exited {returncode} for the cluster at {pgdata}.",
                pgdata, pglog, ctl_out,
            )
        )


def _start_cluster(
    bins: PgBinaries,
    pgdata: Path,
    port: int,
    *,
    platform: str | None = None,
    popen: Callable[..., "subprocess.Popen[bytes]"] = subprocess.Popen,
    stop_check: Callable[[], bool] | None = None,
) -> None:
    """Start the cluster if not already running.

    Uses pg_ctl status to detect a running cluster, then pg_ctl start -w
    (wait) to bring it up.  The pg log goes to pgdata/pg.log.

    UNIX SOCKET NOTE: macOS enforces a 104-character limit on UNIX domain
    socket paths.  When pgdata is deep inside a user's home or a pytest
    tmpdir (e.g. ``/private/var/folders/.../nexus_provision_test0/postgres``)
    the path easily exceeds the limit.  We therefore omit ``-k <pgdata>``
    from the pg_ctl startup options and rely entirely on TCP
    (``listen_addresses = '127.0.0.1'``, configured in postgresql.conf during
    cluster setup).  All client connections use ``-h 127.0.0.1``, so no
    UNIX socket is needed.

    Windows takes :func:`_pg_ctl_start_detached` for the start itself;
    *platform* and *popen* are test seams for that branch.

    *stop_check* (Windows only; nexus-f9bgu.17) is polled between the short
    waits of the start and of the port wait, and a True raises
    :class:`StartInterruptedError`. POSIX never polls it, so the POSIX start
    is unchanged.
    """
    status = _run(
        [str(bins.pg_ctl), "-D", str(pgdata), "status"],
        check=False,
        timeout=_PG_CTL_STATUS_TIMEOUT_S,
    )
    if status.returncode == 0:
        _log.info("pg_cluster_already_running", pgdata=str(pgdata))
        return

    refuse_cluster_below_floor(pgdata)
    pglog = str(pgdata / "pg.log")
    if _on_windows(platform):
        _pg_ctl_start_detached(
            bins, pgdata, port, platform=platform, popen=popen, stop_check=stop_check,
        )
    else:
        # No "-k <pgdata>" — avoids UNIX socket path length issues on macOS.
        # TCP-only: listen_addresses='127.0.0.1' is written to postgresql.conf.
        _run([
            str(bins.pg_ctl), "-D", str(pgdata),
            "-l", pglog,
            "-o", f"-p {port}",
            "start", "-w",
        ], timeout=_PG_CTL_WAIT_TIMEOUT_S)
    # Confirm the port is accepting connections (belt-and-suspenders).
    deadline = time.monotonic() + _PG_ACCEPT_TIMEOUT_S
    while time.monotonic() < deadline:
        if _port_accepting("127.0.0.1", port):
            break
        if stop_check is not None and _on_windows(platform) and stop_check():
            raise StartInterruptedError(
                "a stop was requested while waiting for PostgreSQL to accept connections"
            )
        time.sleep(0.2)
    else:
        raise PgStartError(
            _start_failure_message(
                f"Postgres did not accept connections on 127.0.0.1:{port} within "
                f"{_PG_ACCEPT_TIMEOUT_S:g} s.",
                pgdata, Path(pglog),
                (pgdata / "pg_ctl.out") if _on_windows(platform) else None,
            )
        )
    _log.info("pg_cluster_started", port=port, pgdata=str(pgdata))


def _create_db(bins: PgBinaries, port: int, os_user: str) -> bool:
    """Create the nexus database if it does not exist.

    Returns True when the database was created, False on idempotent skip.
    """
    if _db_exists(bins, port, os_user, NEXUS_DB_NAME):
        _log.info("pg_db_exists_skip_createdb", dbname=NEXUS_DB_NAME)
        return False

    extra = {} if (env := _client_env(port)) is None else {"env": env}
    _run([
        str(bins.createdb), "-w",
        "-h", "127.0.0.1", "-p", str(port),
        "-U", os_user,
        NEXUS_DB_NAME,
    ], timeout=_CREATEDB_TIMEOUT_S, **extra)
    _log.info("pg_db_created", dbname=NEXUS_DB_NAME)
    return True


def _extension_exists(bins: PgBinaries, port: int, superuser: str, extname: str) -> bool:
    # ``extname`` must be a trusted literal — _psql shells out and does not
    # support parameterized queries, so the value is interpolated directly.
    # All callers pass the constant "vector".
    res = _psql(
        bins, port, NEXUS_DB_NAME, superuser,
        f"SELECT 1 FROM pg_extension WHERE extname = '{extname}'"
    )
    return "1 row" in res.stdout


def _create_vector_extension(bins: PgBinaries, port: int, os_user: str) -> bool:
    """Create the pgvector-family extensions (``vector``, ``pg_trgm``) in the
    nexus database, directly as ``os_user`` (the cluster superuser).

    CREATE EXTENSION requires superuser for ``vector`` (not a TRUSTED
    extension); provisioning owns the only superuser context (``os_user`` is
    the cluster's initdb owner). nexus_admin is NOSUPERUSER, so the Java
    service's Liquibase ``vectors-001`` changeset cannot create ``vector``
    itself — it fails with 'permission denied to create extension'. Creating
    it here, at provision time, closes that gap (nexus-jdpn9 item 3, hit on
    the 2026-06-10 production migration run).

    ``pg_trgm`` is included here too, even though it is a TRUSTED extension
    nexus_admin could create unassisted: creating both under the SAME role
    keeps a single, uniform relocation step
    (:func:`relocate_vector_extensions_to_nexus_schema`) responsible for
    getting both into the nexus schema afterward, rather than splitting
    "who creates it" across two different roles for no benefit.

    ``check_pgvector_available`` has already verified ``vector.control`` is
    installed for these binaries, so CREATE EXTENSION will not fail for a
    missing control file. Idempotent: ``IF NOT EXISTS`` is a no-op when the
    extension is already present.

    REDESIGNED for nexus-cbo4a batch 9 item 0 (Sam's directive, 2026-09-05;
    T2 nexus/critique-nexus-cbo4a-batch-9-search-path, ship-blocker fix). A
    first draft created both extensions under a fresh, throwaway superuser
    role and later REASSIGNed ownership to nexus_admin, on the theory that
    ``ALTER EXTENSION ... SET SCHEMA`` needs ownership. WRONG in a way that
    bricked every install that predated the change: a superuser can run
    ``ALTER EXTENSION ... SET SCHEMA`` regardless of who owns the extension —
    ownership was never the actual requirement, superuser status is
    sufficient on its own — and Postgres has no ``ALTER EXTENSION ... OWNER
    TO`` grammar to hand ownership to a NOSUPERUSER role like nexus_admin in
    the first place, so a throwaway-role dance was solving a problem that did
    not need solving while leaving every pre-existing, directly-superuser-
    owned install with no path forward at all (REASSIGN OWNED BY
    unconditionally refuses to touch anything owned by the cluster's
    bootstrap superuser, by Postgres design). The fix: create directly as
    ``os_user`` (superuser); relocation into the ``nexus`` schema happens
    later, exactly once, via Liquibase's own search-path-001 guard
    changeset — see :func:`relocate_vector_extensions_to_nexus_schema` for
    the machinery that changeset relies on.

    Returns True when either extension was freshly created, False on
    idempotent skip (both already present).
    """
    vector_exists = _extension_exists(bins, port, os_user, "vector")
    trgm_exists = _extension_exists(bins, port, os_user, "pg_trgm")
    if vector_exists and trgm_exists:
        _log.info("pg_vector_extension_exists_skip")
        return False

    vector_clause = "" if vector_exists else "CREATE EXTENSION IF NOT EXISTS vector; "
    trgm_clause = "" if trgm_exists else "CREATE EXTENSION IF NOT EXISTS pg_trgm; "
    _psql(
        bins, port, NEXUS_DB_NAME, os_user,
        f"{vector_clause}{trgm_clause}".strip(),
    )
    _log.info("pg_vector_extension_created", db=NEXUS_DB_NAME)
    return True


#: Fully-qualified name of the SECURITY DEFINER relocation helper — see
#: :func:`relocate_vector_extensions_to_nexus_schema`'s own docstring for why
#: it exists. Referenced by name (not by introspection) from
#: search-path-001-relocate-vector-extensions.xml's own guard changeset —
#: keep the two in sync if this ever moves.
RELOCATE_FUNCTION_QUALNAME = "nexus.ensure_vector_extensions_relocated"

#: Fully-qualified name of the companion SECURITY DEFINER function that
#: undoes the above (moves both extensions back to ``public``) — see
#: :func:`relocate_vector_extensions_to_nexus_schema`'s "ROLLBACK SYMMETRY"
#: section. Referenced by name from search-path-001's own ``<rollback>``
#: block — keep the two in sync if this ever moves.
UNRELOCATE_FUNCTION_QUALNAME = "nexus.ensure_vector_extensions_unrelocated"


def relocate_vector_extensions_to_nexus_schema(
    bins: PgBinaries, port: int, os_user: str,
) -> None:
    """Idempotently ensure the ``nexus`` schema and the SECURITY DEFINER
    relocation-function pair exist, as the cluster superuser (``os_user``).
    This function never relocates ``vector``/``pg_trgm`` itself — see WHY
    below — it only ensures the machinery search-path-001's own Liquibase
    guard changeset needs to do that relocation exactly once, mid-walk.

    REPLACES the throwaway-role/``REASSIGN OWNED BY`` mechanism entirely
    (nexus-cbo4a batch 9 item 0 redesign, T2 nexus/critique-nexus-cbo4a-
    batch-9-search-path — a ship-blocker: the deleted mechanism only ever
    acted on extensions it had itself created under the throwaway role, so
    every install that predated this batch — which created both extensions
    directly as ``os_user``, no relocator role ever existing — was left with
    NO automated remedy, and the engine's own Liquibase walk
    (``search-path-001``) would fail as NOSUPERUSER nexus_admin on its very
    first run past this batch, on every one of those installs, forever).

    THE ACTUAL RELOCATION MECHANISM: search-path-001-relocate-vector-
    extensions.xml's own three-tier guard changeset, run mid-walk by
    Liquibase — tier 1 attempts ``ALTER EXTENSION ... SET SCHEMA`` directly
    (succeeds whenever the migrating role is or can act as a superuser,
    e.g. this codebase's own test harnesses); tier 2, on
    ``insufficient_privilege``, calls :data:`RELOCATE_FUNCTION_QUALNAME` —
    the NOSUPERUSER nexus_admin case, which is every real install, since a
    superuser can run ``ALTER EXTENSION ... SET SCHEMA`` regardless of who
    owns the extension, but nexus_admin itself cannot; tier 3 (both absent)
    ``RAISE EXCEPTION`` naming the exact remedy for an unmanaged cluster.
    This function's job is solely to make sure that function exists before
    the walk reaches it — installed here, called there.

    WHY THIS FUNCTION NEVER RELOCATES DIRECTLY (batch-9 gate-pass finding,
    T2 nexus/critique-nexus-cbo4a-batch-9-gated SIGNIFICANT 1 — corrects an
    earlier revision of this function and its docstring): an earlier
    revision of this function DID relocate directly on every daemon start,
    gated behind a "has this cluster's Liquibase walk already run past the
    bare vector(N) references" heuristic (a probe for the per-dim chunk
    tables vectors-001 created). That heuristic is permanently false on
    every real cluster:
    ``vectors-004-unify-chunks.xml`` unconditionally drops all three
    ``chunks_<dim>`` tables in favour of the unified ``nexus.chunks`` table,
    and every cluster that has completed one full walk — which is every
    cluster old enough to ever reach search-path-001 at all — has already
    run that changeset. So the eager, "runs on every daemon start" path
    silently downgraded to a no-op on every real installation and never
    actually relocated anything; the ONLY mechanism that has ever performed
    a real relocation is search-path-001's own guard changeset (confirmed
    by the ``--candidate-migration`` gate's own walk log, which shows
    search-path-001-1 and search-path-002-1..33 each "ran successfully"
    over a populated store). Rather than repair the heuristic against a
    moving changelog target, the eager path is deleted outright: this
    function now does only what is actually needed — ensure the schema and
    the function pair exist — on every provision and every daemon start,
    same as before, with no relocation decision left to get wrong.

    Called unconditionally from both :func:`provision`'s fresh-install path
    and its fast idempotency path (the "already provisioned" branch),
    reached by ``storage_service_daemon._backfill_provision_grants``,
    called from ``_ensure_pg_running`` at Step 1 of EVERY ``_start_locked``
    — i.e. every ``nx daemon service start``, OS-level launchd/systemd
    autostart, and ``converge_engine``'s own restart — strictly BEFORE
    Step 2 spawns the service binary that runs Liquibase. Same "idempotent
    backfill on every service start" posture as its siblings in this fast
    path (:func:`reassign_diag_view_owner_before_restart`,
    :func:`_backfill_pg_monitor_admin_option`, etc). Safe to call before a
    fresh install's very first walk too: ``vectors-001-baseline.xml``'s
    vectors-001-2/-3/-4 changesets reference the extension BARE
    (``vector(384)`` column types, ``vector_cosine_ops`` HNSW opclasses)
    and need it to still resolve via nexus_admin's default (public-only)
    search_path — since this function never relocates, that reference keeps
    resolving correctly regardless of when in the walk this function was
    called relative to those changesets.

    So this function skips the immediate ALTER and instead ensures a narrow
    SECURITY DEFINER helper function exists
    (:data:`RELOCATE_FUNCTION_QUALNAME`, owned by ``os_user``): nexus_admin
    (NOSUPERUSER) cannot relocate the extension itself mid-walk, but it CAN
    call a SECURITY DEFINER function that does, since such a function
    executes its body with the OWNER's privileges, not the caller's — the
    elevation nexus_admin needs, granted for exactly one narrow operation
    rather than via ownership or superuser status. search-path-001's own
    guard changeset calls this function, by its fully-qualified name (no
    search_path needed to resolve a qualified call), at exactly the right
    point in the walk — late, after vectors-001-2/-3/-4 already ran with the
    extension still resolvable in ``public``. The function is itself
    idempotent (checks current schema before acting), so repeat calls
    across daemon restarts are harmless no-ops once relocation has
    happened.

    ``SET search_path = pg_catalog`` on the function definition is standard
    SECURITY DEFINER hardening (prevents a malicious caller search_path from
    redirecting an unqualified identifier inside the function body to an
    attacker-controlled object) — unrelated to, and does not reintroduce,
    session search_path reliance for ordinary schema-object references: the
    function body only touches ``pg_extension`` and issues schema-qualified
    ``ALTER EXTENSION ... SET SCHEMA nexus`` statements. It is PL/pgSQL,
    never inlined by the planner regardless of any SET clause, so it carries
    none of the inlining cost that ruled out the same clause for the 33
    vector/pg_trgm SQL functions in search-path-002.

    MINIMAL GRANTS (worktree-agent-ae864db44cc9fe82c review, batch-9 gate
    pass — the search_path pin alone is not the whole hardening story for a
    SECURITY DEFINER function): PostgreSQL grants EXECUTE on a newly created
    function to PUBLIC by default, regardless of ``SECURITY DEFINER`` status
    — the one PostgreSQL default this codebase's own combined-query
    functions rely on deliberately (see e.g. catalog-006's "EXECUTE defaults
    to PUBLIC for functions" comment), because those are ``SECURITY
    INVOKER`` and RLS bounds what a caller can do with them regardless of
    who is allowed to call. A ``SECURITY DEFINER`` function is the opposite
    case: it runs with the OWNER's (superuser) privileges no matter who
    calls it, so leaving the PUBLIC default in place would let ANY role
    with CONNECT on this database — ``nexus_svc``, ``nexus_diag``, any
    future low-privilege role — invoke ``ALTER EXTENSION ... SET SCHEMA``
    at will (in the unrelocate direction, a self-inflicted denial of
    service: moving ``vector`` back to ``public`` breaks every
    ``nexus.vector``-qualified reference in search-path-002's 33
    functions). Both functions therefore ``REVOKE EXECUTE ... FROM PUBLIC``
    before the explicit ``GRANT ... TO nexus_admin`` — CREATE OR REPLACE
    does not reset an existing grant, so this only has visible effect on
    the function's first creation, but it costs nothing to state
    unconditionally on every call, matching every other statement in this
    function's body.

    Ensures ``CREATE SCHEMA IF NOT EXISTS nexus AUTHORIZATION nexus_admin``
    first — agreeing with how Liquibase itself creates the schema
    (``memory-001-baseline.xml``'s ``memory-001-1``: ``CREATE SCHEMA IF NOT
    EXISTS nexus``, run as nexus_admin, which makes nexus_admin the owner
    of whatever it creates). Both forms use ``IF NOT EXISTS``, so whichever
    creates the schema first, the other is a clean no-op, and ``IF NOT
    EXISTS`` never touches the owner of an already-existing schema, so
    there is no ownership conflict either way regardless of ordering.

    ROLLBACK SYMMETRY: search-path-001's own Liquibase ``<rollback>`` moves
    both extensions back to ``public`` (the forward direction's mirror
    image) using the identical three-tier logic — direct ALTER first, falling
    back on ``insufficient_privilege`` to a companion SECURITY DEFINER
    function, :data:`UNRELOCATE_FUNCTION_QUALNAME`, installed here alongside
    the forward one for the identical reason: every changeset OLDER than
    search-path-001 was written assuming ``vector`` resolves bare via
    ``public``, so a rollback walking past search-path-001 (rollback-to-zero,
    a test-only path — production never rolls back past its own installed
    version) needs the extension back in ``public`` immediately, before any
    of those older rollbacks run, for the identical sequencing reason the
    forward direction needs it relocated late rather than early.

    Best-effort at the call site (matches every other backfill in this
    module): a failure here degrades to the pre-existing, self-explanatory
    Liquibase halt at ``search-path-001`` (which names the exact same two
    ALTER EXTENSION statements as its own remedy) — never worse than before
    this function existed.

    Returns ``None`` — there is no relocation outcome to report; the schema
    and the two functions either already existed (steady-state, the common
    case) or were just created, and either way the caller has nothing
    actionable to do with the result.
    """
    _psql(
        bins, port, NEXUS_DB_NAME, os_user,
        "CREATE SCHEMA IF NOT EXISTS nexus AUTHORIZATION nexus_admin; "
        f"CREATE OR REPLACE FUNCTION {RELOCATE_FUNCTION_QUALNAME}() "
        "RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $relofunc$ "
        "BEGIN "
        "  IF (SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'vector') <> 'nexus' THEN "
        "    EXECUTE 'ALTER EXTENSION vector SET SCHEMA nexus'; "
        "  END IF; "
        "  IF (SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'pg_trgm') <> 'nexus' THEN "
        "    EXECUTE 'ALTER EXTENSION pg_trgm SET SCHEMA nexus'; "
        "  END IF; "
        "END; "
        "$relofunc$; "
        f"REVOKE EXECUTE ON FUNCTION {RELOCATE_FUNCTION_QUALNAME}() FROM PUBLIC; "
        f"GRANT EXECUTE ON FUNCTION {RELOCATE_FUNCTION_QUALNAME}() TO nexus_admin; "
        f"CREATE OR REPLACE FUNCTION {UNRELOCATE_FUNCTION_QUALNAME}() "
        "RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $unrelofunc$ "
        "BEGIN "
        "  IF (SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'vector') <> 'public' THEN "
        "    EXECUTE 'ALTER EXTENSION vector SET SCHEMA public'; "
        "  END IF; "
        "  IF (SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'pg_trgm') <> 'public' THEN "
        "    EXECUTE 'ALTER EXTENSION pg_trgm SET SCHEMA public'; "
        "  END IF; "
        "END; "
        "$unrelofunc$; "
        f"REVOKE EXECUTE ON FUNCTION {UNRELOCATE_FUNCTION_QUALNAME}() FROM PUBLIC; "
        f"GRANT EXECUTE ON FUNCTION {UNRELOCATE_FUNCTION_QUALNAME}() TO nexus_admin;",
    )


class RolesCreated(NamedTuple):
    """Which roles :func:`_create_roles` newly created on this run."""

    admin_created: bool
    svc_created: bool
    diag_created: bool


#: The column grants the engine's ``grants-nexus-diag-4`` and ``-5`` give
#: nexus_diag on tables with a content column it must not read (nexus-edchb):
#: every gc_audit column but ``details`` (the reaper's sample of titles and
#: paths) and the nexus.tuples columns nx doctor's lock check reads (no keys,
#: dims or body). Pinned to the changelog's lists by test.
DIAG_COLUMN_GRANTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("nexus.gc_audit", ("id", "tenant_id", "operation", "collection", "actor", "dry_run",
                        "chash_count", "chashes", "created_at")),
    ("nexus.tuples", ("id", "tenant_id", "subspace", "claimant", "claim_id", "claim_state",
                      "consumed_at", "lease_until")),
)

#: The tables ``grants-nexus-diag-5`` grants nexus_diag whole, none with a
#: payload column. nx doctor's lock check joins tuple_claim_log, so a role
#: created after the engine's last boot needs it as well as the tuples columns.
DIAG_TABLE_GRANTS: tuple[str, ...] = ("nexus.tuple_claim_log", "nexus.tuple_tenants")


def _diag_best_effort_grants_sql() -> str:
    """nexus_diag's best-effort grants on an EXISTING install, run by both
    ``_create_roles`` and ``_backfill_diag_role`` so the role is usable before
    the engine's next boot. Schema USAGE always. In the LEGACY era (no counts
    view yet, the same era guard as the engine's ``grants-nexus-diag-1``) the
    bulk table SELECT. In the view era what the engine's ``grants-nexus-diag-3``
    grants (nexus-edchb): SELECT on only the column of each table the
    security_invoker view reads, plus SELECT on the view itself, so the role
    reads the view at once and never a content column. A bulk grant there would hand this BYPASSRLS role every
    tenant's chunk_text until the engine's next boot revoked it. Also in the view era, the
    :data:`DIAG_COLUMN_GRANTS` and :data:`DIAG_TABLE_GRANTS` of ``-4`` and ``-5``, so a role created
    after the engine's last boot can run nx doctor's lock check (it joins nexus.tuples and
    nexus.tuple_claim_log) at once. Each table is guarded on its own, so a table or column an older
    engine lacks skips that grant and keeps the rest."""
    from nexus.db.chash_tables import CHASH_BEARING_TABLES  # noqa: PLC0415 — deferred, keeps provision import-light

    view_inputs = "".join(
        f"IF to_regclass('{t.table}') IS NOT NULL THEN GRANT SELECT ({t.column}) ON {t.table} TO nexus_diag; END IF; "
        for t in CHASH_BEARING_TABLES
    )
    column_grants = "".join(
        f"IF to_regclass('{table}') IS NOT NULL THEN BEGIN "
        f"GRANT SELECT ({', '.join(cols)}) ON {table} TO nexus_diag; "
        "EXCEPTION WHEN undefined_column OR undefined_table THEN NULL; END; END IF; "
        for table, cols in DIAG_COLUMN_GRANTS
    ) + "".join(
        f"IF to_regclass('{table}') IS NOT NULL THEN BEGIN "
        f"GRANT SELECT ON {table} TO nexus_diag; "
        "EXCEPTION WHEN undefined_table THEN NULL; END; END IF; "
        for table in DIAG_TABLE_GRANTS
    )
    return (
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'nexus' AND c.relname = 'diag_chash_conformance') THEN "
        "GRANT USAGE ON SCHEMA nexus TO nexus_diag; "
        "BEGIN GRANT SELECT ON nexus.diag_chash_conformance TO nexus_diag; "
        "EXCEPTION WHEN insufficient_privilege THEN NULL; END; "
        f"{view_inputs}"
        f"{column_grants}"
        "IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 't1') THEN "
        "GRANT USAGE ON SCHEMA t1 TO nexus_diag; "
        "END IF; "
        "RETURN; "
        "END IF; "
        "IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'nexus') THEN "
        "GRANT USAGE ON SCHEMA nexus TO nexus_diag; "
        "GRANT SELECT ON ALL TABLES IN SCHEMA nexus TO nexus_diag; "
        "END IF; "
        "IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 't1') THEN "
        "GRANT USAGE ON SCHEMA t1 TO nexus_diag; "
        "GRANT SELECT ON ALL TABLES IN SCHEMA t1 TO nexus_diag; "
        "END IF; "
        "END $$;"
    )


def _provision_diag_conformance_view(bins: PgBinaries, port: int, os_user: str) -> None:
    """RDR-182 Amendment A6 (nexus-9bufb): the structural content boundary —
    a SUPERUSER-owned counts view. Under FORCE RLS, a view counts
    cross-tenant rows only when its owner is RLS-exempt; this runs in the
    superuser provisioning context, so the view is exactly that. Once it
    exists, the engine's runAlways grants changeset REVOKES nexus_diag's
    direct table SELECT (per-relation, owner-restricted — nexus-46yy3) —
    count-by-construction replaces lint-only enforcement of the content
    boundary. Conditional on the chash tables existing (fresh provisions
    create the schema on first engine boot; the next re-provision or the
    changeset era completes the swap). Best-effort: absent view = probe
    falls back to legacy statements. ONE definition, called from both
    _create_roles and the backfill path (review 47dcb65e: the block was
    previously duplicated verbatim).

    STILL THE ONLY CREATOR FOR ONE WINDOW (RDR-194 P3c critical fix round,
    2026-08-17, nexus-i3k3e/Sig-2): since ``taxonomy-011-doc-id-bytea.xml``
    landed a Liquibase-owned ``CREATE OR REPLACE VIEW`` (changeset
    ``taxonomy-011-8``, runAlways, security_invoker'd so a non-superuser
    owner is safe — see :func:`nexus.db.chash_tables.diag_conformance_view_ddl`'s
    docstring), this function is REDUNDANT for any engine that has run
    ``taxonomy-011`` or later: the Liquibase changeset self-heals the view
    on every boot regardless of what this function does. It remains the
    ONLY creator for an engine BELOW that changeset (a pre-P3c engine
    upgrading, or the window before ANY engine has run Liquibase at all —
    this function's own precondition, "chash tables existing," is never
    true at fresh-cluster role-creation time either way). Calling both is
    harmless-for-OWNERSHIP: verified empirically this round (nexus-v5lk3,
    2026-08-17) that a superuser's ``CREATE OR REPLACE VIEW`` over an
    already-``nexus_admin``-owned view does NOT change the owner —
    Postgres only requires the replacer to own the existing view OR be
    superuser, and does not reassign ownership to the replacer either way.
    This function is NOT deleted — deleting the only pre-P3c creation path
    would strand every engine below the P3c floor with an
    unrecoverable-by-this-function gap.

    DEFERS TO AN EXISTING VIEW (RDR-194 P3c companion fix, nexus-v5lk3,
    2026-08-17): CORRECTED from the prior revision of this docstring, which
    stopped at "harmless for ownership" and concluded re-running ``CREATE
    OR REPLACE VIEW`` unconditionally was therefore fine. That missed a
    SEPARATE problem: an unconditional re-CREATE here is still a SECOND,
    INDEPENDENT writer of the same object as changeset 8, and any future
    divergence between this generator call and ``taxonomy-011-8``'s
    embedded copy (RDR-194 D0.2 layering — a schema change to
    ``CHASH_BEARING_TABLES`` that regenerates one copy but not the other
    before a release) would make whichever writer runs LAST on a given
    boot silently win, never a hard error, just quiet drift. This function
    now checks the view's EXISTENCE first and skips the DDL entirely when
    it is already present, regardless of generation or definition —
    creating ONLY when genuinely absent (a pre-P3c engine that predates
    ``taxonomy-011-8``, or the fresh-init window before ANY engine has run
    Liquibase at all). Once ``taxonomy-011-8`` has created the view even
    once, this function becomes a permanent no-op for it — Liquibase, not
    this provisioning path, is the sole subsequent writer, matching
    changeset 8's own "closes the reprovisioning gap permanently" claim
    for real. See :func:`reassign_diag_view_owner_before_restart` for the
    companion piece that gets a LEGACY (superuser-owned) view's ownership
    out of Liquibase's way in the first place, so this deferral does not
    strand an existing install on a foreign-owned view forever.

    ACCEPTED RESIDUAL (code-review-expert round 4, nexus-rkn3i, 2026-08-17):
    this deferral also means a stale-but-present view on an engine still
    BELOW the taxonomy-011 floor no longer self-widens when a future
    release adds a new entry to ``CHASH_BEARING_TABLES`` — before this fix,
    every fast-path call re-ran the DDL unconditionally, so a new leg
    reached an already-provisioned box the next time all chash tables
    existed; now that box's view stays on whatever generator shape was
    live the LAST time this function actually created it, until it either
    crosses the taxonomy-011 floor (Liquibase takes over) or something
    else explicitly drops the view first. Accepted, not fixed: the
    alternative (re-diffing an existing view's definition against the
    current generator before deciding whether to replace it) reintroduces
    the exact "which of two independent writers wins" question this fix
    exists to close, for a residual window (pre-P3c installs, mid-release)
    materially narrower than the crash-loop it replaces.

    WHAT THIS DOES **NOT** FIX (nexus-7shei, OPEN, unaffected by the above):
    nexus-7shei's actual complaint is the FRESH-INIT chicken-egg window —
    PG provisioning (this function, called from ``_create_roles``) runs
    BEFORE the engine's first-ever Liquibase boot, so on a genuinely fresh
    install this function's own "chash tables existing" precondition is
    never true the first time it is called, and ``nx doctor``'s
    chash-poison diagnostic has no working view until SOME LATER
    re-provision or backfill path re-invokes this function. The P3c fix
    above does not touch that timing at all — it only guarantees that
    ONCE Liquibase reaches ``taxonomy-011`` on any given boot (which by
    construction happens only AFTER every chash table this view
    references already exists), the view exists and stays self-healing
    from then on, closing the narrower "P3c's own DROP VIEW has no working
    cloud reprovision path" gap the critic actually flagged. The broader
    fresh-init synchronization nexus-7shei describes remains a separate,
    open piece of work.
    """
    try:
        from nexus.db.chash_tables import (  # noqa: PLC0415 — deferred, keeps provision import-light
            CHASH_BEARING_TABLES,
            DIAG_CONFORMANCE_VIEW,
            diag_conformance_view_ddl,
        )

        schema, relname = DIAG_CONFORMANCE_VIEW.split(".", 1)

        # RDR-194 P3c companion fix (nexus-v5lk3, 2026-08-17): DEFER to an
        # existing view — check existence FIRST, and skip the DDL entirely
        # (both the CREATE and the GRANT) when the view is already present.
        # See this function's own docstring, "DEFERS TO AN EXISTING VIEW",
        # for why this replaces the prior "unconditional re-CREATE is
        # harmless" reasoning (true for ownership specifically, not
        # sufficient — a second independent writer of the same object is
        # still a drift risk this avoids outright).
        already_exists = _psql_tuples(
            bins, port, NEXUS_DB_NAME, os_user,
            "SELECT 1 FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace "
            f"WHERE n.nspname = '{schema}' AND c.relname = '{relname}'",
        ) == "1"

        if not already_exists:
            # Existence guard derived from the CONSTANT (review 47dcb65e: a
            # hand-typed sentinel here could drift from the table set). The
            # view references EVERY chash table, so require all of them.
            rel_list = ", ".join(
                f"'{t.table.split('.', 1)[1]}'" for t in CHASH_BEARING_TABLES
            )
            _psql(
                bins, port, NEXUS_DB_NAME, os_user,
                "DO $do$ BEGIN "
                "IF (SELECT count(*) FROM pg_class c JOIN pg_namespace n "
                "ON n.oid = c.relnamespace WHERE n.nspname = 'nexus' "
                f"AND c.relname IN ({rel_list})) = {len(CHASH_BEARING_TABLES)} THEN "
                + diag_conformance_view_ddl().replace("\n", " ")
                + "; "
                "GRANT SELECT ON nexus.diag_chash_conformance TO nexus_diag; "
                "END IF; "
                "END $do$;",
            )
        # nexus-o8dil.15 non-vacuity fix (RDR-191 repoint batch, risk R4):
        # the DO block above is a fire-and-forget anonymous block — Postgres
        # gives psql no signal whether its IF branch actually ran. The prior
        # version logged the SAME "pg_diag_conformance_view_provision_
        # attempted" line unconditionally, on both a genuine creation AND a
        # total no-op (the NORMAL state on a fresh provision, before
        # Liquibase has created the chash-bearing tables) — "attempted" is
        # not "succeeded", and a caller/log-scan could not tell which had
        # happened. That is the exact "reports success while converging
        # nothing" shape RDR-182 forbids for the conformance diagnostics
        # elsewhere in this module; a DO block that can no-op has no
        # business sharing ONE log line with the case where it did the work.
        # Query the view's ACTUAL post-call existence and log the three
        # outcomes (already-present-deferred / freshly-created /
        # tables-not-ready-yet) under DIFFERENT, greppable event names so
        # this can never collapse back into a single silently-ambiguous line.
        if already_exists:
            _log.info(
                "pg_diag_conformance_view_already_present_deferred",
                view=DIAG_CONFORMANCE_VIEW,
                note="the view already existed — this provisioning path did "
                     "NOT touch its definition or ownership (nexus-v5lk3: "
                     "avoiding a second independent writer of the same "
                     "object as taxonomy-011-8). See "
                     "reassign_diag_view_owner_before_restart for the "
                     "companion piece that gets a legacy-owned view out of "
                     "Liquibase's way, separately from this deferral.",
            )
        elif _psql_tuples(
            bins, port, NEXUS_DB_NAME, os_user,
            "SELECT 1 FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace "
            f"WHERE n.nspname = '{schema}' AND c.relname = '{relname}'",
        ) == "1":
            _log.info(
                "pg_diag_conformance_view_provisioned",
                view=DIAG_CONFORMANCE_VIEW,
                note="the view was freshly created by this call (it did not "
                     "exist before — an already-present view is logged "
                     "separately as pg_diag_conformance_view_already_"
                     "present_deferred, nexus-v5lk3)",
            )
        else:
            _log.info(
                "pg_diag_conformance_view_provision_skipped_tables_absent",
                view=DIAG_CONFORMANCE_VIEW,
                relations_required=len(CHASH_BEARING_TABLES),
                note="not all chash-bearing tables exist yet — the DO "
                     "block's IF branch did not fire. Normal on a fresh "
                     "provision (Liquibase creates the tables at first "
                     "engine boot); the conformance probe falls back to "
                     "legacy direct-table counts until a later "
                     "re-provision creates the view.",
            )
    except Exception as exc:  # noqa: BLE001 — best-effort; absent view = probe falls back to legacy statements
        _log.warning("pg_diag_view_best_effort_failed", error=str(exc))


def reprovision_diag_view_best_effort() -> None:
    """RDR-180 (nexus-jxizy.6): recreate ``nexus.diag_chash_conformance``
    after the rekey — the rdr180-001 changeset DROPPED it (it held a column
    dependency on the converted chash columns), and the generator's
    era-safe predicate makes the recreation correct on the bytea store.
    Local-bundle only; managed/BYO deployments re-run the docs DDL
    (docs/configuration.md §3). Best-effort by design: an absent view only
    degrades the probe to legacy statements, never correctness."""
    try:
        from nexus.config import is_local_mode, nexus_config_dir  # noqa: PLC0415 — deferred, circular-dep avoidance

        if not is_local_mode():
            return
        creds_path = nexus_config_dir() / CREDENTIALS_FILENAME
        if not creds_path.exists():
            return
        creds = _read_credentials(creds_path)
        port = int(creds.get("PG_PORT", 0) or 0)
        if port <= 0:
            return
        bins = discover_pg_binaries()
        os_user = bootstrap_superuser()
        with superuser_auth(creds.get(SUPERUSER_PASS_KEY)):
            _provision_diag_conformance_view(bins, port, os_user)
    except Exception as exc:  # noqa: BLE001 — best-effort; probe falls back to legacy statements
        _log.warning("pg_diag_view_reprovision_failed", error=str(exc))


def backfill_diag_role_best_effort() -> bool:
    """Idempotent ``nexus_diag`` backfill for the UNATTENDED path (GH #1414
    era-hop regression, 2026-07-21).

    A pre-P2.1 install has no diag credentials, so the tri-state
    chash-poison probe reads UNKNOWN and engine convergence defers — with
    ``nx doctor`` (the advertised re-attempt) failing identically, because
    no step of the unattended ``nx upgrade`` walk ever ran the P2.1
    backfill (it lived only in ``nx init --service``). This wrapper makes
    :func:`_backfill_diag_role` reachable from the probe itself.

    Resolution-first guards (the f2c07c58 lesson — gate on what actually
    resolves, never a mode guess): a LIVE ``pg_credentials`` with a
    positive ``PG_PORT`` is the signature of the locally-provisioned
    bundled cluster (migrated-away boxes park the file), and those are the
    only clusters the bootstrap superuser can reach. Returns True when the
    backfill ran to completion; False on any guard miss or failure —
    best-effort by design, the caller's probe then classifies UNKNOWN
    exactly as before (defer semantics untouched).
    """
    try:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred, circular-dep avoidance

        creds_path = nexus_config_dir() / CREDENTIALS_FILENAME
        if not creds_path.exists():
            return False
        creds = _read_credentials(creds_path)
        port = int(creds.get("PG_PORT", 0) or 0)
        if port <= 0:
            return False
        bins = discover_pg_binaries()
        os_user = bootstrap_superuser()
        with superuser_auth(creds.get(SUPERUSER_PASS_KEY)):
            _backfill_diag_role(bins, port, os_user, creds_path)
        _log.info("pg_diag_role_backfilled", via="poison_probe_self_heal")
        return True
    except Exception as exc:  # noqa: BLE001 — best-effort; the probe classifies UNKNOWN as before
        _log.warning("pg_diag_role_backfill_best_effort_failed", error=str(exc))
        return False


def _create_roles(
    bins: PgBinaries,
    port: int,
    os_user: str,
    admin_pass: str,
    svc_pass: str,
    diag_pass: str,
) -> RolesCreated:
    """Create nexus_admin, nexus_svc, and nexus_diag; synchronise passwords.

    nexus_admin — NOSUPERUSER NOCREATEDB NOCREATEROLE LOGIN.
                  Has CREATE ON DATABASE nexus (allows creating new schemas).
                  Has CREATE ON SCHEMA public (required for Liquibase: its
                  DATABASECHANGELOG / DATABASECHANGELOGLOCK tables land in
                  the public schema (the engine pins them there:
                  SchemaMigrator.migrate, nexus-q81g7; before that they
                  followed the role's search_path and only landed in public
                  because no schema is named nexus_admin); on PG 15/16 the PUBLIC role
                  no longer holds CREATE on public, so nexus_admin needs it
                  explicitly — as validated by SchemaMigratorIntegrationTest).
                  Also holds pg_monitor WITH ADMIN OPTION (nexus-hzhgl,
                  RDR-191 Phase 3/4 pre-flight) — a bootstrap-only,
                  superuser-conferred prerequisite so the runAlways
                  grants-004-monitor-wal-visibility changeset can grant
                  pg_monitor onward to nexus_svc; see that changeset's
                  comment for the full ADMIN OPTION mechanics. This function
                  covers FROM-SCRATCH provisioning only — an EXISTING
                  install is backfilled separately by
                  _backfill_pg_monitor_admin_option from provision()'s fast
                  idempotency path (this function is never reached there).

    nexus_svc   — NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS LOGIN.
                  DML-only; FORCE RLS subjects it to all row-level policies.

    nexus_diag  — NOSUPERUSER NOCREATEDB NOCREATEROLE **BYPASSRLS** LOGIN
                  (RDR-182 P2.1, nexus-ykzbj.8). The diagnostic role: SELECT
                  privileges only (granted by the engine's runAlways
                  grants-nexus-diag changeset, plus a best-effort grant here
                  when the schema already exists — re-provision of an
                  existing install). The role DB-enforces the MUTATION
                  boundary only; the CONTENT boundary (count rows, never read
                  content) is enforced at the single product choke point,
                  nexus.db.diag_connection.run_diagnostic_sql (statement lint
                  before DB contact + SET TRANSACTION READ ONLY) — never open
                  a nexus_diag session any other way. BYPASSRLS is
                  LOAD-BEARING, not a convenience: every nexus.* tenant table
                  is FORCE RLS with the fail-closed tenant policy, so a
                  policy-subject role counts ZERO rows without the tenant GUC
                  — the nexus-vounk false-clean (integrity probes must see
                  what Liquibase VALIDATE sees, cross-tenant). BYPASSRLS
                  grants visibility, never writes; CREATE ROLE ... BYPASSRLS
                  requires superuser, which is exactly why creation lives
                  HERE (the bundle's OS superuser) and not in the Liquibase
                  changelog (which runs as NOCREATEROLE nexus_admin).

    Passwords are synchronised UNCONDITIONALLY after create/skip so that the
    credentials file always matches the DB state, even if a previous run
    created roles but crashed before writing credentials.
    """
    admin_created = False
    svc_created = False
    diag_created = False

    if not _role_exists(bins, port, os_user, "nexus_admin"):
        _psql_secret(
            bins, port, NEXUS_DB_NAME, os_user,
            f"CREATE ROLE nexus_admin "
            f"NOSUPERUSER NOCREATEDB NOCREATEROLE LOGIN "
            f"PASSWORD '{admin_pass}'",
        )
        # Grant CREATE on the nexus database (allows creating new schemas).
        _psql(
            bins, port, NEXUS_DB_NAME, os_user,
            "GRANT CREATE ON DATABASE nexus TO nexus_admin",
        )
        # Grant CREATE on the public schema so Liquibase's tracking tables
        # (DATABASECHANGELOG, DATABASECHANGELOGLOCK) can be created there.
        # On PG 15/16 the PUBLIC role lost this privilege; nexus_admin is
        # NOSUPERUSER and not the DB owner, so it needs an explicit grant.
        # Evidence: SchemaMigratorIntegrationTest.java:120 issues this grant
        # in its bootstrap — the requirement is known and documented in the
        # net63 integration test.
        _psql(
            bins, port, NEXUS_DB_NAME, os_user,
            "GRANT CREATE ON SCHEMA public TO nexus_admin",
        )
        _log.info("pg_role_created", role="nexus_admin")
        admin_created = True
    else:
        _log.info("pg_role_exists_skip", role="nexus_admin")

    # nexus-hzhgl (RDR-191 Phase 3/4 pre-flight, conexus relay [22411] ASK B):
    # nexus_admin needs pg_monitor WITH ADMIN OPTION so the Liquibase
    # changelog (grants-004-monitor-wal-visibility in grants-nexus-svc.xml,
    # run by NOCREATEROLE nexus_admin) can in turn grant pg_monitor to
    # nexus_svc. PostgreSQL requires the GRANTING role to already hold the
    # target role WITH ADMIN OPTION (or be superuser) before it can grant
    # that role's membership onward -- nexus_admin is neither by default, so
    # this bootstrap-only step must live here, the same shape as nexus_diag's
    # BYPASSRLS above: an attribute/privilege only a superuser can confer,
    # unreachable from inside the changelog. GRANT of role membership is
    # naturally idempotent in PostgreSQL.
    #
    # CORRECTED (round 2, code-review-expert Critical, 2026-08-13): THIS
    # SITE ALONE DOES NOT self-heal an existing install. provision()'s fast
    # idempotency path returns BEFORE reaching this function at all -- that
    # path is the STEADY STATE for every already-provisioned install (the
    # same gap class RDR-182 P2.1's nexus_diag hit). The self-heal for an
    # existing install is _backfill_pg_monitor_admin_option, called
    # separately from provision()'s fast path, mirroring _backfill_diag_role.
    # This site only covers a FROM-SCRATCH provision.
    _psql(
        bins, port, NEXUS_DB_NAME, os_user,
        "GRANT pg_monitor TO nexus_admin WITH ADMIN OPTION",
    )

    if not _role_exists(bins, port, os_user, "nexus_svc"):
        _psql_secret(
            bins, port, NEXUS_DB_NAME, os_user,
            f"CREATE ROLE nexus_svc "
            f"NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT LOGIN "
            f"PASSWORD '{svc_pass}'",
        )
        _log.info("pg_role_created", role="nexus_svc")
        svc_created = True
    else:
        _log.info("pg_role_exists_skip", role="nexus_svc")

    if not _role_exists(bins, port, os_user, "nexus_diag"):
        _psql_secret(
            bins, port, NEXUS_DB_NAME, os_user,
            f"CREATE ROLE nexus_diag "
            f"NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS LOGIN "
            f"PASSWORD '{diag_pass}'",
        )
        _log.info("pg_role_created", role="nexus_diag")
        diag_created = True
    else:
        _log.info("pg_role_exists_skip", role="nexus_diag")

    # Best-effort SELECT grants for nexus_diag on an EXISTING install (the
    # nexus schema only exists after the service's first Liquibase boot; on a
    # fresh provision this is a clean no-op). The engine's runAlways
    # grants-nexus-diag changeset is the durable, self-healing grant path —
    # this just makes the role usable immediately on re-provision without
    # waiting for an engine restart. Failure here must never abort
    # provisioning (the changeset will cover it).
    # The view first (nexus-edchb): the grants below read whether it exists, so
    # a pass that creates it grants the view's input columns, not whole tables.
    _provision_diag_conformance_view(bins, port, os_user)

    try:
        _psql(
            bins, port, NEXUS_DB_NAME, os_user,
            _diag_best_effort_grants_sql(),
        )
    except Exception as exc:  # noqa: BLE001 — best-effort; the runAlways changeset is authoritative
        _log.warning("pg_diag_grants_best_effort_failed", error=str(exc))

    # Unconditional password sync: even if roles were created on a previous
    # run that crashed before writing credentials, this ensures DB state
    # matches the passwords we are about to persist.  ALTER ROLE … PASSWORD
    # is idempotent (updating to the current value is a no-op in PG).
    _psql_secret(
        bins, port, NEXUS_DB_NAME, os_user,
        f"ALTER ROLE nexus_admin PASSWORD '{admin_pass}'",
    )
    _psql_secret(
        bins, port, NEXUS_DB_NAME, os_user,
        f"ALTER ROLE nexus_svc PASSWORD '{svc_pass}'",
    )
    _psql_secret(
        bins, port, NEXUS_DB_NAME, os_user,
        f"ALTER ROLE nexus_diag PASSWORD '{diag_pass}'",
    )
    _log.debug("pg_role_passwords_synced")

    return RolesCreated(admin_created, svc_created, diag_created)


def _write_credentials(
    creds_path: Path,
    pgdata: Path,
    port: int,
    admin_pass: str,
    svc_pass: str,
    service_token: str,
    diag_pass: str,
    *,
    superuser_pass: str = "",
) -> None:
    """Write the credentials env-file at 0600.

    The file is consumed by the service daemon (bead .30) which sources it
    before starting the JVM.  It uses the NX_DB_ADMIN_* and NX_DB_* names
    that Main.java reads directly.

    PG_DATA and PG_PORT are written for the daemon's lifecycle operations
    (pg_ctl start/stop/status in bead .30).

    NX_SERVICE_TOKEN (gmiaf.32.5) is the persistent random root bearer token.
    It is generated once at provisioning time and is deliberately INDEPENDENT
    of the DB passwords: rotating ``NX_DB_PASS`` / ``NX_DB_ADMIN_PASS`` does not
    change the bearer token (retires the gmiaf.30 ``_derive_stable_token``
    coupling). The supervisor publishes it in the lease; Main.java seeds it as
    a bound ``default``-tenant row.
    """
    db_url = f"jdbc:postgresql://127.0.0.1:{port}/{NEXUS_DB_NAME}"
    content = (
        f"# nexus-managed Postgres credentials — DO NOT EDIT MANUALLY\n"
        f"# Re-run 'nx init' to regenerate.\n"
        f"PG_DATA={pgdata}\n"
        f"PG_PORT={port}\n"
        # nexus-ja4pq: the bootstrap superuser's password. Provisioner-only; the
        # supervisor's JVM env allow-list does not carry it.
        + (f"{SUPERUSER_PASS_KEY}={superuser_pass}\n" if superuser_pass else "")
        + f"NX_DB_ADMIN_URL={db_url}\n"
        f"NX_DB_ADMIN_USER=nexus_admin\n"
        f"NX_DB_ADMIN_PASS={admin_pass}\n"
        f"NX_DB_URL={db_url}\n"
        f"NX_DB_USER=nexus_svc\n"
        f"NX_DB_PASS={svc_pass}\n"
        f"NX_SERVICE_TOKEN={service_token}\n"
        # nexus_diag (RDR-182 P2.1): the SELECT-only + BYPASSRLS diagnostic
        # role. OPTIONAL for consumers — pre-P2.1 credential files lack these
        # keys until the next provision() run (the fast idempotency path
        # backfills role + keys on already-running clusters), so diagnostic
        # tooling must degrade cleanly when absent.
        f"NX_DB_DIAG_USER=nexus_diag\n"
        f"NX_DB_DIAG_PASS={diag_pass}\n"
    )
    creds_path.parent.mkdir(parents=True, exist_ok=True)
    # Write to a temp file then replace atomically so the file is never
    # left in a half-written state.
    tmp_fd, tmp_path = tempfile.mkstemp(dir=creds_path.parent, prefix=".pg_creds_")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            restrict_to_owner(tmp_path)  # before any secret byte is written; os.fchmod does not exist on Windows
            fh.write(content)
        _replace_retrying(tmp_path, creds_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    _log.info("pg_credentials_written", path=str(creds_path))


def _persist_service_token(creds_path: Path, service_token: str) -> None:
    """Append ``NX_SERVICE_TOKEN`` to an existing 0600 credentials file.

    Used to backfill the persistent root token (gmiaf.32.5) for clusters
    provisioned before this field existed, without rewriting the whole file
    (which would require reconstructing every line). Atomic: writes a temp
    file then ``os.replace``.

    Idempotent: a no-op if ``NX_SERVICE_TOKEN`` is already present, so a double
    call (or a race between two ``provision`` runs) cannot append a second,
    conflicting token line that ``_read_credentials`` would silently shadow.
    """
    if "NX_SERVICE_TOKEN" in _read_credentials(creds_path):
        _log.info("pg_service_token_backfill_noop", path=str(creds_path))
        return
    existing = creds_path.read_text(encoding="utf-8")
    if not existing.endswith("\n"):
        existing += "\n"
    content = existing + f"NX_SERVICE_TOKEN={service_token}\n"
    tmp_fd, tmp_path = tempfile.mkstemp(dir=creds_path.parent, prefix=".pg_creds_")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            restrict_to_owner(tmp_path)  # before any secret byte is written; os.fchmod does not exist on Windows
            fh.write(content)
        _replace_retrying(tmp_path, creds_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    _log.info("pg_service_token_backfilled", path=str(creds_path))


def _persist_diag_credentials(creds_path: Path, diag_pass: str) -> None:
    """Append ``NX_DB_DIAG_USER``/``NX_DB_DIAG_PASS`` to an existing 0600
    credentials file (RDR-182 P2.1 fast-path backfill).

    Mirrors :func:`_persist_service_token`: atomic temp-file + replace,
    idempotent no-op when the keys are already present, never rewrites the
    other lines.
    """
    if "NX_DB_DIAG_PASS" in _read_credentials(creds_path):
        _log.info("pg_diag_credentials_backfill_noop", path=str(creds_path))
        return
    existing = creds_path.read_text(encoding="utf-8")
    if not existing.endswith("\n"):
        existing += "\n"
    content = (
        existing
        + f"NX_DB_DIAG_USER=nexus_diag\nNX_DB_DIAG_PASS={diag_pass}\n"
    )
    tmp_fd, tmp_path = tempfile.mkstemp(dir=creds_path.parent, prefix=".pg_creds_")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            restrict_to_owner(tmp_path)  # before any secret byte is written; os.fchmod does not exist on Windows
            fh.write(content)
        _replace_retrying(tmp_path, creds_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    _log.info("pg_diag_credentials_backfilled", path=str(creds_path))


def _write_secret_file(path: Path, content: str) -> None:
    """Atomically replace *path* with *content*, owner-only from the first byte.

    The temp file sits in the same directory so ``os.replace`` stays on one
    filesystem, and is restricted before any secret is written to it.
    """
    tmp_fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".pg_creds_")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            restrict_to_owner(tmp_path)
            fh.write(content)
        _replace_retrying(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def _persist_superuser_password(creds_path: Path, password: str) -> None:
    """Add :data:`SUPERUSER_PASS_KEY` to an existing credentials file, or create
    the file holding only it. A no-op when the key is already present, so two
    racing runs cannot append a second, conflicting value that
    :func:`_read_credentials` would silently shadow (the same guarantee
    :func:`_persist_service_token` gives).
    """
    if creds_path.exists():
        if _read_credentials(creds_path).get(SUPERUSER_PASS_KEY):
            return
        existing = creds_path.read_text(encoding="utf-8")
        if existing and not existing.endswith("\n"):
            existing += "\n"
    else:
        creds_path.parent.mkdir(parents=True, exist_ok=True)
        existing = "# nexus-managed Postgres credentials — DO NOT EDIT MANUALLY\n"
    _write_secret_file(creds_path, existing + f"{SUPERUSER_PASS_KEY}={password}\n")
    _log.info("pg_superuser_password_persisted", path=str(creds_path))


def _write_pending_credentials(
    creds_path: Path,
    *,
    admin_pass: str,
    svc_pass: str,
    diag_pass: str,
    service_token: str,
    superuser_pass: str,
    port: int,
) -> None:
    """Record a fresh cluster's passwords BEFORE ``initdb`` runs (nexus-ja4pq).

    ``initdb`` now bakes the superuser's password into the cluster, and the real
    credentials file is written last (after the roles exist), so a crash in
    between would strand a password-protected cluster whose password nothing
    recorded. This file closes that window. It deliberately carries no
    ``PG_PORT``: the fast idempotency path in :func:`provision` requires one, so
    a half-built cluster is never mistaken for a finished one, while the full
    path reads these values back (it already reuses whatever the file holds) and
    finishes the job. :func:`_write_credentials` replaces it at the end.

    The chosen port is recorded as ``PG_PORT_PENDING`` for the same reason: a
    crash leaves the postmaster running on it, and a retry that picked a fresh
    port would configure one the running server is not on.
    """
    creds_path.parent.mkdir(parents=True, exist_ok=True)
    _write_secret_file(
        creds_path,
        "# nexus-managed Postgres credentials (provisioning in progress)\n"
        f"{SUPERUSER_PASS_KEY}={superuser_pass}\n"
        f"NX_DB_ADMIN_PASS={admin_pass}\n"
        f"NX_DB_PASS={svc_pass}\n"
        f"NX_SERVICE_TOKEN={service_token}\n"
        f"NX_DB_DIAG_PASS={diag_pass}\n"
        f"PG_PORT_PENDING={port}\n",
    )
    _log.info("pg_pending_credentials_written", path=str(creds_path))


#: Outcomes of :func:`harden_cluster_auth`.
AUTH_ALREADY_SCRAM: str = "already_scram"
AUTH_MIGRATED: str = "migrated"
AUTH_FAILED: str = "failed"

#: How long to wait for a reloaded ``pg_hba.conf`` to take effect. A backstop, in
#: the sense the module's other timeouts are: ``pg_ctl reload`` returns when the
#: signal is sent, not when the postmaster has re-read the file, and the wait ends
#: the moment a password-less connection is refused, which on a working box is
#: milliseconds.
_AUTH_RELOAD_CONFIRM_TIMEOUT_S: float = 15.0

#: Roles :func:`harden_cluster_auth` gives passwords to, with the credentials-file
#: key each password lives under.
_ROLE_PASSWORD_KEYS: tuple[tuple[str, str], ...] = (
    ("nexus_admin", "NX_DB_ADMIN_PASS"),
    ("nexus_svc", "NX_DB_PASS"),
    ("nexus_diag", "NX_DB_DIAG_PASS"),
)


def _pg_reload(bins: PgBinaries, pgdata: Path) -> None:
    """Ask the running postmaster to re-read ``pg_hba.conf``."""
    _run(
        [str(bins.pg_ctl), "-D", str(pgdata), "reload"],
        timeout=_PG_CTL_STATUS_TIMEOUT_S,
    )


def _replace_hba(hba: Path, data: bytes) -> None:
    """Atomically replace ``pg_hba.conf``, keeping the old file's permissions."""
    tmp_fd, tmp_path = tempfile.mkstemp(dir=hba.parent, prefix=".pg_hba_")
    try:
        with os.fdopen(tmp_fd, "wb") as fh:
            fh.write(data)
        with contextlib.suppress(OSError):
            shutil.copymode(hba, tmp_path)
        _replace_retrying(tmp_path, hba)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def _login_works(
    bins: PgBinaries, port: int, user: str, password: str | None,
) -> bool:
    """True when *user* can open a session on the cluster, with *password* or,
    when None, with none at all. Never prompts and never reads ``~/.pgpass``."""
    env = {k: v for k, v in os.environ.items() if k != "PGPASSWORD"}
    env["PGPASSFILE"] = os.devnull
    if password is not None:
        env["PGPASSWORD"] = password
    res = _run(
        [str(bins.psql), "-X", "-w", "-h", "127.0.0.1", "-p", str(port),
         "-U", user, "-d", "postgres", "-t", "-A", "-c", "SELECT 1"],
        check=False,
        env=env,
        timeout=_PSQL_TIMEOUT_S,
    )
    return res.returncode == 0


def _confirm_scram(
    bins: PgBinaries,
    port: int,
    logins: list[tuple[str, str]],
    *,
    sleep: Callable[[float], None] = time.sleep,
    timeout_s: float = _AUTH_RELOAD_CONFIRM_TIMEOUT_S,
) -> str | None:
    """None when the cluster enforces passwords and every login in *logins*
    works with its own, else the reason it does not.

    Both halves matter and neither implies the other. Under ``trust`` a wrong or
    missing password still connects, so only a refused password-less attempt
    proves the new file is live; and only a successful authenticated attempt
    proves the password written is the one on record.
    """
    user0 = logins[0][0]
    deadline = time.monotonic() + timeout_s
    while _login_works(bins, port, user0, None):
        if time.monotonic() >= deadline:
            return "a password-less connection is still accepted after the reload"
        sleep(0.25)
    for user, password in logins:
        if not _login_works(bins, port, user, password):
            return f"role {user} cannot authenticate with its recorded password"
    return None


def harden_cluster_auth(
    bins: PgBinaries,
    pgdata: Path,
    port: int,
    os_user: str,
    creds_path: Path,
    *,
    role_passwords: dict[str, str] | None = None,
    superuser_password: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Convert a RUNNING ``trust`` cluster to ``scram-sha-256`` in place
    (nexus-ja4pq). Returns :data:`AUTH_ALREADY_SCRAM`, :data:`AUTH_MIGRATED` or
    :data:`AUTH_FAILED`. Never raises: on a failure the cluster is left on
    ``trust``, exactly as it was, and the reason is logged at warning level under
    ``pg_auth_migration_failed`` (``nx doctor`` reports the trust state itself).

    Idempotent. A ``pg_hba.conf`` with no active ``trust`` line is left alone.

    The order is what makes it safe to run on a box in use, and each step is
    chosen so a crash or failure at any point leaves a state the next run can
    finish:

    1. Persist the superuser password to the credentials file, if it is new.
       Nothing yet depends on it, and doing this first means a later crash cannot
       leave a database password that nothing recorded.
    2. ``ALTER ROLE ... PASSWORD`` for the superuser and every nexus role, in one
       session with ``password_encryption = scram-sha-256``. Trust still admits
       us, and a role keeps working with a password it does not yet have to
       present. The values written are the ones in the credentials file the
       engine already reads, so a role's password is brought into line with the
       file, never the other way round.
    3. Rewrite ``pg_hba.conf`` (the only step that changes who may connect), then
       reload.
    4. Confirm: a password-less connection is now refused, and the superuser and
       every role authenticates with its recorded password.
    5. If any step from 3 on fails, restore the original ``pg_hba.conf`` bytes and
       reload, so a failure never leaves users locked out.

    The engine's pooled connections were authenticated before the reload and
    stay up; its new ones present the password it already carries.
    """
    hba = hba_path(pgdata)
    try:
        original = hba.read_bytes()
    except OSError as exc:
        _log.warning("pg_auth_migration_failed", step="read_hba", error=str(exc))
        return AUTH_FAILED
    text = original.decode("utf-8", errors="replace")
    if not hba_has_trust(text):
        return AUTH_ALREADY_SCRAM

    wrote_hba = False
    step = "prepare"
    try:
        creds: dict[str, str] = {}
        if creds_path.exists():
            creds = _read_credentials(creds_path)
        super_pass = (
            superuser_password or creds.get(SUPERUSER_PASS_KEY) or secrets.token_hex(16)
        )
        passwords = dict(role_passwords or {})
        for role, key in _ROLE_PASSWORD_KEYS:
            if not passwords.get(role) and creds.get(key):
                passwords[role] = creds[key]

        step = "persist_password"
        _persist_superuser_password(creds_path, super_pass)

        step = "alter_roles"
        targets = [(os_user, super_pass)]
        for role, _key in _ROLE_PASSWORD_KEYS:
            if passwords.get(role) and _role_exists(bins, port, os_user, role):
                targets.append((role, passwords[role]))
        _psql_secret(
            bins, port, "postgres", os_user,
            "SET password_encryption = 'scram-sha-256';\n"
            + "\n".join(
                f"ALTER ROLE {_sql_ident(role)} PASSWORD {_sql_literal(pw)};"
                for role, pw in targets
            ),
        )

        step = "rewrite_hba"
        _replace_hba(hba, harden_hba_text(text).encode("utf-8"))
        wrote_hba = True
        step = "reload"
        _pg_reload(bins, pgdata)

        step = "confirm"
        failure = _confirm_scram(bins, port, targets, sleep=sleep)
        if failure is not None:
            raise RuntimeError(failure)
    except Exception as exc:  # noqa: BLE001 — never raises; the cluster is restored below
        restored = True
        if wrote_hba:
            try:
                _replace_hba(hba, original)
                _pg_reload(bins, pgdata)
            except Exception as undo_exc:  # noqa: BLE001 — reported, not raised
                restored = False
                _log.error(
                    "pg_auth_migration_rollback_failed",
                    pgdata=str(pgdata),
                    error=str(undo_exc),
                )
        _log.warning(
            "pg_auth_migration_failed",
            step=step,
            error=redact_credentials(str(exc)),
            trust_restored=restored,
        )
        return AUTH_FAILED
    _log.info("pg_auth_migrated", pgdata=str(pgdata), method=SCRAM)
    return AUTH_MIGRATED


def _backfill_diag_role(
    bins: PgBinaries, port: int, os_user: str, creds_path: Path
) -> None:
    """Create ``nexus_diag`` (+ grants + credentials) on an ALREADY-RUNNING
    cluster (RDR-182 P2.1; review-foundations High, 2026-07-12).

    The fast idempotency path returns before ``_create_roles``, which is the
    STEADY STATE for every existing install — the population the (now-deleted)
    ``nx guided-upgrade`` used to target, and that the upgrade ladder's
    provisioning precondition converges today. Without this backfill the role
    never exists there, the runAlways grants changeset skips forever, and the
    diagnostic path is inert everywhere except a from-scratch provision.
    Same repair philosophy as the pgvector-extension backfill above it:
    a re-run of ``nx init --service`` is a reliable repair.

    Password: reuse the persisted ``NX_DB_DIAG_PASS`` when present, else mint
    + persist. ALTER ROLE syncs the DB to the file unconditionally (crash
    between create and persist heals on the next run).
    """
    creds = _read_credentials(creds_path)
    diag_pass = creds.get("NX_DB_DIAG_PASS") or secrets.token_hex(16)
    if not _role_exists(bins, port, os_user, "nexus_diag"):
        _psql(
            bins, port, NEXUS_DB_NAME, os_user,
            f"CREATE ROLE nexus_diag "
            f"NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS LOGIN "
            f"PASSWORD '{diag_pass}'",
        )
        _log.info("pg_role_created", role="nexus_diag", via="fast_path_backfill")
    _psql_secret(
        bins, port, NEXUS_DB_NAME, os_user,
        f"ALTER ROLE nexus_diag PASSWORD '{diag_pass}'",
    )
    # The view first (nexus-edchb): the grants below read whether it exists, so
    # a pass that creates it grants the view's input columns, not whole tables.
    _provision_diag_conformance_view(bins, port, os_user)

    try:
        _psql(
            bins, port, NEXUS_DB_NAME, os_user,
            _diag_best_effort_grants_sql(),
        )
    except Exception as exc:  # noqa: BLE001 — best-effort; the runAlways changeset is authoritative
        _log.warning("pg_diag_grants_best_effort_failed", error=str(exc))
    _persist_diag_credentials(creds_path, diag_pass)


def _backfill_pg_monitor_admin_option(bins: PgBinaries, port: int, os_user: str) -> None:
    """Grant ``nexus_admin`` ADMIN OPTION on ``pg_monitor`` on an ALREADY-RUNNING
    cluster (nexus-hzhgl round 2; code-review-expert Critical, 2026-08-13).

    Same gap class ``_backfill_diag_role`` above closes for ``nexus_diag``: the
    fast idempotency path in :func:`provision` returns BEFORE ``_create_roles``,
    which is the STEADY STATE for every existing install. ``_create_roles`` is
    where the original nexus-hzhgl fix put ``GRANT pg_monitor TO nexus_admin
    WITH ADMIN OPTION`` — reachable only on a from-scratch provision. Without
    this backfill, an install that provisioned ``nexus_admin`` before this
    feature shipped never gets ADMIN OPTION, and the runAlways
    ``grants-004-monitor-wal-visibility`` changeset (grants ``pg_monitor``
    onward to ``nexus_svc``) then fails PERMANENTLY at every subsequent
    engine-service boot (``Main.java`` calls ``System.exit(1)`` on any
    ``MigrationException``) — a total local-engine outage on upgrade, not a
    degraded WAL-visibility feature.

    GRANT of role membership is naturally idempotent in PostgreSQL — this is
    unconditional, no existence check needed (unlike ``_backfill_diag_role``'s
    ``CREATE ROLE``, this never creates anything; it only extends a grant on a
    role, ``nexus_admin``, that must already exist for the fast path to have
    been reached at all).

    Best-effort at the CALL SITE (matches ``_backfill_diag_role``'s posture,
    not a fail-loud one): the fast idempotency path is the COMMON case hit at
    every ``nx init --service`` re-run and every ``nx doctor`` self-heal pass,
    so a raised exception here would crash-loop the very idempotent re-run
    this function exists to repair — the identical failure mode as leaving the
    gap unfixed, just moved earlier. The actual fail-loud enforcement point is
    the Liquibase changeset itself at engine boot, which now raises a
    self-explanatory, named-remedy error (not a bare permission-denied trace)
    when this backfill has not run — see grants-004-monitor-wal-visibility's
    changeset comment.
    """
    _psql(
        bins, port, NEXUS_DB_NAME, os_user,
        "GRANT pg_monitor TO nexus_admin WITH ADMIN OPTION",
    )


def _backfill_svc_noinherit(bins: PgBinaries, port: int, os_user: str) -> None:
    """Converge ``nexus_svc`` to NOINHERIT on an ALREADY-RUNNING cluster
    (nexus-v80f2, 2026-08-15).

    Same gap class ``_backfill_diag_role`` / ``_backfill_pg_monitor_admin_option``
    close above: the fast idempotency path in :func:`provision` returns BEFORE
    ``_create_roles``, which is the STEADY STATE for every existing install.
    ``_create_roles`` now issues ``NOINHERIT`` on a from-scratch provision, but a
    cluster provisioned before this fix keeps whatever attribute it was created
    with (PostgreSQL's INHERIT default) forever unless something converges it —
    exactly the divergence nexus-v80f2 found: cloud measured ``rolinherit=FALSE``
    (conexus relay [22485]) while every pre-fix local install stayed INHERIT, so
    granted-role privileges (``pg_monitor`` via grants-004) were ambient on a
    local ``nexus_svc`` session but require ``SET ROLE`` on cloud — a security-
    posture and observable-behavior divergence by install mode.

    ``ALTER ROLE ... NOINHERIT`` is naturally idempotent in PostgreSQL (setting
    an attribute to its current value is a no-op), so this always runs
    unconditionally; the current value is queried first purely so the flip is
    logged when it actually happens, not on every already-converged re-run —
    matches ``_backfill_pg_monitor_admin_option``'s best-effort posture at the
    call site (the fast path is the COMMON case hit at every ``nx init
    --service`` re-run and every ``nx doctor`` self-heal pass, so a raised
    exception here must never crash-loop the idempotent re-run this function
    exists to repair).
    """
    current = _psql_tuples(
        bins, port, NEXUS_DB_NAME, os_user,
        "SELECT rolinherit FROM pg_roles WHERE rolname = 'nexus_svc'",
    )
    if current == "t":
        _log.info(
            "pg_svc_role_noinherit_converge",
            role="nexus_svc",
            previous="inherit",
            new="noinherit",
        )
    _psql(
        bins, port, NEXUS_DB_NAME, os_user,
        "ALTER ROLE nexus_svc NOINHERIT",
    )


def _read_credentials(creds_path: Path) -> dict[str, str]:
    """Parse an existing credentials file into a {key: value} dict."""
    result: dict[str, str] = {}
    for line in creds_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            result[k.strip()] = v.strip()
    return result


# ── Public API ─────────────────────────────────────────────────────────────────


def existing_cluster_present(config_dir: Path) -> bool:
    """True when an nx-managed cluster data directory already exists — serving
    OR stopped (``initdb``'s ``PG_VERSION`` marker under ``<config>/postgres``).

    Used by ``nx init``'s bundle-acquisition step (GH #1381): an established
    cluster keeps whatever PostgreSQL created it, so the always-install policy
    applies only to machines with no cluster yet. Gating on "serving" alone
    would download a (possibly different-major) bundle for a merely STOPPED
    cluster and then ``pg_ctl start`` the existing pgdata with it — the
    "database files are incompatible with server" trap (code-review High,
    2026-07-07).
    """
    return (config_dir / "postgres" / _PG_VERSION_MARKER).exists()


def _locked_message(pgdata: Path) -> str:
    return (
        f"The PostgreSQL cluster at {pgdata} requires a password, and "
        f"pg_credentials holds no {SUPERUSER_PASS_KEY}. nx will not loosen "
        "pg_hba.conf to get around that. Restore the key from a backup of "
        "pg_credentials, or stop the cluster and reset the superuser's password "
        f"in single-user mode (postgres --single -D {pgdata} postgres, then "
        "ALTER ROLE <superuser> PASSWORD '<new>';) and record it as "
        f"{SUPERUSER_PASS_KEY}=<new> in pg_credentials."
    )


def _converge_auth(
    bins: PgBinaries,
    pgdata: Path,
    port: int,
    os_user: str,
    creds_path: Path,
    result: ProvisionResult,
) -> None:
    """Fast-path step (nexus-ja4pq): convert a legacy trust cluster, then put
    the superuser password into this run's scope so every call after it
    authenticates.

    Raises :class:`PgAuthLockedError` when the cluster enforces passwords and
    none is on record; every superuser step after this would fail anyway, with a
    worse message.
    """
    result.auth_migrated = (
        harden_cluster_auth(bins, pgdata, port, os_user, creds_path) == AUTH_MIGRATED
    )
    password = ""
    if creds_path.exists():
        password = _read_credentials(creds_path).get(SUPERUSER_PASS_KEY, "")
    if password:
        _SUPERUSER_PASSWORD.set(password)
    elif cluster_auth_state(pgdata) == "scram":
        raise PgAuthLockedError(_locked_message(pgdata))


def provision(
    config_dir: Path | None = None,
    *,
    force_new_port: bool = False,
) -> ProvisionResult:
    """Provision (or verify) the nx-managed local Postgres cluster.

    See :func:`_provision_impl` for the full contract. This wrapper only gives
    the run its own superuser-password scope (nexus-ja4pq), so the password a run
    mints or reads never outlives it in the calling thread's context.
    """
    with superuser_auth(None):
        return _provision_impl(config_dir, force_new_port=force_new_port)


def _provision_impl(
    config_dir: Path | None = None,
    *,
    force_new_port: bool = False,
) -> ProvisionResult:
    """Provision (or verify) the nx-managed local Postgres cluster.

    Idempotent: safe to call on every ``nx init --service`` run.

    Parameters
    ----------
    config_dir:
        Root of the nexus config directory.  Defaults to
        :func:`nexus.config.nexus_config_dir`.
    force_new_port:
        When True, pick a new free port even if a credentials file already
        exists.  Useful in tests that need a fresh cluster.

    Returns
    -------
    ProvisionResult
        Describes what was created / already existed.

    Raises
    ------
    PgBinaryNotFoundError
        When no PostgreSQL installation is found.
    RuntimeError
        When the cluster fails to start within the timeout.
    PgRootUserError
        When the calling process is root. initdb refuses to run as root, so
        no part of this function can succeed; refusing here keeps the user
        from paying for the bundle download first (nexus-ov1oq).
    PgAuthLockedError
        When the cluster enforces passwords and ``pg_credentials`` holds no
        ``PG_SUPERUSER_PASS`` (nexus-ja4pq). nx never loosens ``pg_hba.conf``
        to recover; the message names the single-user remedy.
    subprocess.CalledProcessError
        When any provisioning subprocess exits non-zero.
    """
    refuse_root()
    refuse_smart_app_control()

    if config_dir is None:
        from nexus.config import nexus_config_dir  # local import to avoid circular  # noqa: PLC0415 — deferred import — heavy/optional dep loaded only when provisioning runs
        config_dir = nexus_config_dir()

    pgdata = config_dir / "postgres"
    creds_path = config_dir / CREDENTIALS_FILENAME
    os_user = bootstrap_superuser()

    result = ProvisionResult(credentials_path=creds_path)

    # ── Fast idempotency path ──────────────────────────────────────────────────
    # If the credentials file exists, cluster is initialised, and the port is
    # accepting connections → nothing to do.
    if creds_path.exists() and not force_new_port:
        creds = _read_credentials(creds_path)
        port_str = creds.get("PG_PORT", "")
        if port_str.isdigit():
            stored_port = int(port_str)
            if (pgdata / _PG_VERSION_MARKER).exists() and _port_accepting("127.0.0.1", stored_port):
                # Backfill the persistent root token (gmiaf.32.5) for clusters
                # provisioned before NX_SERVICE_TOKEN existed in the file.
                if not creds.get("NX_SERVICE_TOKEN"):
                    _persist_service_token(creds_path, secrets.token_hex(32))
                # Backfill the pgvector extension for clusters provisioned
                # before this step existed (nexus-jdpn9 item 3). This makes a
                # re-run of `nx init --service` a reliable repair for the
                # original failure mode: cluster already up, Liquibase blocked
                # on a missing 'vector' extension. Discover binaries lazily so
                # the common already-extension-present case stays cheap.
                _bins = None
                try:
                    _bins = discover_pg_binaries()
                    # nexus-ja4pq: password authentication FIRST. Every
                    # superuser call below (and in the backfills after this
                    # try) needs it on a hardened cluster, and a legacy trust
                    # cluster is converted here, on the same every-service-start
                    # path the grant backfills ride.
                    _converge_auth(
                        _bins, pgdata, stored_port, os_user, creds_path, result
                    )
                    check_pgvector_available(_bins)
                    result.vector_extension_created = _create_vector_extension(
                        _bins, stored_port, os_user
                    )
                except PgBinaryNotFoundError:
                    # No binaries to repair with; the running cluster is serving
                    # via some other install. Leave the extension untouched.
                    _log.warning("pg_vector_extension_backfill_no_binaries")
                except PgVectorNotInstalledError:
                    # Binaries found but pgvector is not installed for them
                    # (e.g. postgresql@16 without the versioned pgvector
                    # formula). Cannot repair; warn loud with the install hint
                    # rather than crashing the idempotent re-run — this is the
                    # exact installed-user repair path (nexus-jdpn9).
                    _log.warning(
                        "pg_vector_extension_backfill_no_pgvector",
                        bin_dir=str(_bins.bin_dir),
                    )
                # Backfill nexus_diag for clusters provisioned before RDR-182
                # P2.1 (review-foundations High): the fast path is the steady
                # state for every EXISTING install — without this, the
                # diagnostic role only ever exists on from-scratch provisions
                # and the runAlways grants changeset skips forever.
                # Deliberately OUTSIDE the pgvector try (review-foundations
                # round-2 note): role creation has nothing to do with
                # pgvector, so a pgvector-less host still gets the role. Its
                # own failure warns and never breaks the idempotent re-run.
                if _bins is not None:
                    try:
                        _backfill_diag_role(
                            _bins, stored_port, os_user, creds_path
                        )
                    except Exception as exc:  # noqa: BLE001 — repair path must never break the no-op re-run
                        _log.warning(
                            "pg_diag_role_backfill_failed", error=str(exc)
                        )
                    # nexus-hzhgl round 2 (code-review-expert Critical,
                    # 2026-08-13): independent try/except from the diag
                    # backfill above — one failing must not prevent the other
                    # from being attempted. See
                    # _backfill_pg_monitor_admin_option's docstring for why
                    # this is best-effort here and fail-loud only at the
                    # Liquibase changeset.
                    try:
                        _backfill_pg_monitor_admin_option(
                            _bins, stored_port, os_user
                        )
                    except Exception as exc:  # noqa: BLE001 — repair path must never break the no-op re-run
                        _log.warning(
                            "pg_monitor_admin_option_backfill_failed", error=str(exc)
                        )
                    # nexus-v80f2 (2026-08-15): independent try/except, same
                    # shape as the two backfills above — one failing must not
                    # prevent the others from being attempted. Converges an
                    # existing local nexus_svc onto the NOINHERIT posture
                    # _create_roles now creates fresh installs with.
                    try:
                        _backfill_svc_noinherit(
                            _bins, stored_port, os_user
                        )
                    except Exception as exc:  # noqa: BLE001 — repair path must never break the no-op re-run
                        _log.warning(
                            "pg_svc_role_noinherit_backfill_failed", error=str(exc)
                        )
                    # nexus-rkn3i (RDR-194 P3c critical-fix round 4,
                    # 2026-08-17): independent try/except, same shape as the
                    # three backfills above — one failing must not prevent
                    # the others from being attempted. THE PRIMARY, UNIVERSAL
                    # fix for the diag-view ownership crash-loop (see
                    # reassign_diag_view_owner_before_restart's own
                    # docstring for the full derivation): this fast path is
                    # reached by `storage_service_daemon._backfill_provision_
                    # grants`, called from `_ensure_pg_running` at Step 1 of
                    # EVERY `_start_locked` — i.e. EVERY service start,
                    # regardless of trigger (`nx daemon service start`
                    # itself, the printed remedy after `nx daemon service
                    # install-binary <tag>`, OS-level launchd/systemd
                    # autostart units, and `converge_engine`'s own restart).
                    # Round 3 wired this ONLY into `converge_engine`'s two
                    # restart-triggering call sites (upgrade_finish.py),
                    # which substantive-critic's round-3-final verification
                    # (T2 nexus/rdr194-p3c-round3-final-verification-
                    # 2026-08-17 [22766]) proved does NOT cover
                    # install-binary's own documented restart path, and
                    # gives a box that crosses the taxonomy-011 floor via
                    # ANY unwired path (or a transient predrop failure) NO
                    # automated recovery — `converge_engine`'s own decision
                    # tree treats "service not up" as an ordinary silent
                    # state, so a wedged box just stays wedged forever.
                    # Placing the call HERE closes both gaps at once: every
                    # future restart path automatically inherits the fix (no
                    # per-path patching, matching every other backfill in
                    # this same fast-path block), AND recovery becomes
                    # automatic — a previously-wedged install's very next
                    # `nx daemon service start` reassigns ownership here
                    # (Step 1) BEFORE the service binary is even spawned
                    # (Step 2), so the walk that follows sees a
                    # nexus_admin-owned view and completes cleanly. Same
                    # no-hardcoded-version-gate reasoning as
                    # `converge_engine`'s own wiring: this call is
                    # query-driven (checks the view's CURRENT owner) and a
                    # no-op when the view is absent or already
                    # nexus_admin-owned, so running it unconditionally on
                    # EVERY service start — including on engines below the
                    # taxonomy-011 floor, where it is a harmless early
                    # ownership transfer with no dependent DDL to block — is
                    # safe. `converge_engine`'s own two call sites are KEPT
                    # (not removed) as belt-and-braces: see that wiring's
                    # own comment for how the two relate now that this is
                    # the primary mechanism.
                    try:
                        reassign_diag_view_owner_before_restart(
                            _bins, stored_port, os_user
                        )
                    except Exception as exc:  # noqa: BLE001 — repair path must never break the no-op re-run
                        _log.warning(
                            "pg_diag_view_reassign_backfill_failed", error=str(exc)
                        )
                    # nexus-cbo4a batch 9 item 0 (Sam's directive, 2026-09-05;
                    # REDESIGNED per T2 nexus/critique-nexus-cbo4a-batch-9-search-path
                    # and T2 nexus/critique-nexus-cbo4a-batch-9-gated SIGNIFICANT 1).
                    # This backfill only ensures the nexus schema and the two SECURITY
                    # DEFINER functions exist — it never relocates vector/pg_trgm
                    # itself; the actual relocation is search-path-001's own Liquibase
                    # guard changeset, run exactly once, mid-walk. Runs on EVERY
                    # service start regardless (idempotent no-op once the schema and
                    # functions already exist), same posture as the other backfills
                    # in this block. Independent try/except, same shape as the
                    # backfills above — one failing must not prevent the others.
                    try:
                        relocate_vector_extensions_to_nexus_schema(
                            _bins, stored_port, os_user
                        )
                    except Exception as exc:  # noqa: BLE001 — repair path must never break the no-op re-run
                        _log.warning(
                            "pg_extension_relocation_backfill_failed", error=str(exc)
                        )
                    # RDR-246 Phase 1 Step 4: pg_background, the dml_utils roles,
                    # their grants and the liquibase schema, for an install that
                    # predates them. Best-effort inside: a bundle without the
                    # library or any failure is logged and leaves moves blocked.
                    from nexus.db.pg_bootstrap.dml_utils import (  # noqa: PLC0415 — deferred: that module imports this one
                        bootstrap_dml_utils_best_effort,
                    )

                    bootstrap_dml_utils_best_effort(
                        _bins, stored_port, os_user, via="fast_path_backfill"
                    )
                _log.info(
                    "pg_provision_no_op",
                    port=stored_port,
                    pgdata=str(pgdata),
                )
                result.already_provisioned = True
                result.port = stored_port
                return result

    # ── Refuse a data directory below the PostgreSQL floor (nexus-hck2c) ──────
    # Before binary discovery and the conf rewrite: an old cluster is left as it
    # was, and an install with no extracted bundle reads this, not "binaries not
    # found". _start_cluster checks again for its other callers.
    refuse_cluster_below_floor(pgdata)

    # ── Discover binaries ──────────────────────────────────────────────────────
    bins = discover_pg_binaries()

    # ── pgvector pre-flight (nexus-pebfx.5) ────────────────────────────────────
    # CREATE EXTENSION vector otherwise fails much later (manually 2026-06-08;
    # rediscovered via a mid-provision Liquibase failure 2026-06-10): the
    # Homebrew pgvector formula targets the DEFAULT postgresql major, so with
    # postgresql@16 the control file lands in a different sharedir. Fail here,
    # before any cluster work, with the exact remedy.
    check_pgvector_available(bins)

    # ── Determine port ─────────────────────────────────────────────────────────
    # Reuse the port from an existing credentials file when possible so
    # subsequent service starts use the same address.
    port: int = 0
    if creds_path.exists() and not force_new_port:
        creds = _read_credentials(creds_path)
        # PG_PORT_PENDING: a crashed first run's port (see _write_pending_credentials).
        port_str = creds.get("PG_PORT", "") or creds.get("PG_PORT_PENDING", "")
        if port_str.isdigit():
            port = int(port_str)
    if not port:
        port = _find_free_port()

    # ── Generate passwords (only when credentials file is absent) ──────────────
    if creds_path.exists() and not force_new_port:
        creds = _read_credentials(creds_path)
        admin_pass = creds.get("NX_DB_ADMIN_PASS") or secrets.token_hex(16)
        svc_pass = creds.get("NX_DB_PASS") or secrets.token_hex(16)
        # Reuse the persisted root token when present so the bearer survives a
        # re-provision; mint a fresh one otherwise (gmiaf.32.5).
        service_token = creds.get("NX_SERVICE_TOKEN") or secrets.token_hex(32)
        # Pre-P2.1 credential files lack the diag key; mint on first re-provision.
        diag_pass = creds.get("NX_DB_DIAG_PASS") or secrets.token_hex(16)
    else:
        admin_pass = secrets.token_hex(16)
        svc_pass = secrets.token_hex(16)
        service_token = secrets.token_hex(32)
        diag_pass = secrets.token_hex(16)

    # ── Superuser password (nexus-ja4pq) ───────────────────────────────────────
    # Reused from the credentials file whenever it holds one, even under
    # force_new_port: an existing cluster already enforces whatever it was set to.
    existing_super = ""
    if creds_path.exists():
        existing_super = _read_credentials(creds_path).get(SUPERUSER_PASS_KEY, "")
    super_pass = existing_super or secrets.token_hex(16)
    cluster_existed = (pgdata / _PG_VERSION_MARKER).exists()
    if cluster_existed and not existing_super and cluster_auth_state(pgdata) == "scram":
        raise PgAuthLockedError(_locked_message(pgdata))
    if not cluster_existed:
        # Before initdb bakes the password in, so a crash cannot strand a cluster
        # whose password nothing recorded.
        _write_pending_credentials(
            creds_path,
            admin_pass=admin_pass,
            svc_pass=svc_pass,
            diag_pass=diag_pass,
            service_token=service_token,
            superuser_pass=super_pass,
            port=port,
        )

    # ── initdb ─────────────────────────────────────────────────────────────────
    result.cluster_created = _init_cluster(
        bins, pgdata, os_user, superuser_password=super_pass
    )

    # ── Configure conf (port, TCP-only, socket-disabled) ──────────────────────
    # Unconditional (idempotent via the BEGIN/END sentinel block): re-provisioning
    # an EXISTING but stopped cluster must repair a conf written by an older nexus
    # that lacks unix_socket_directories='' — otherwise the start below fails on
    # Debian/Ubuntu for a non-postgres OS user (nexus-6laob). The fast path above
    # returns before here for an already-running cluster (its conf already works).
    _configure_cluster(pgdata, port)

    # ── Start cluster ──────────────────────────────────────────────────────────
    _start_cluster(bins, pgdata, port)
    result.port = port

    # ── Password authentication (nexus-ja4pq) ──────────────────────────────────
    # A cluster this run just created is already scram. An existing legacy
    # trust cluster (stopped when the fast path ran, so it landed here) is
    # converted now; a failure leaves it on trust and provisioning continues.
    _SUPERUSER_PASSWORD.set(super_pass)
    if cluster_existed:
        outcome = harden_cluster_auth(
            bins, pgdata, port, os_user, creds_path,
            role_passwords={
                "nexus_admin": admin_pass,
                "nexus_svc": svc_pass,
                "nexus_diag": diag_pass,
            },
            superuser_password=super_pass,
        )
        result.auth_migrated = outcome == AUTH_MIGRATED

    # ── Create database ────────────────────────────────────────────────────────
    result.db_created = _create_db(bins, port, os_user)

    # ── Create pgvector extension ──────────────────────────────────────────────
    # Must run as the cluster superuser (os_user); nexus_admin is NOSUPERUSER and
    # the service's Liquibase migration cannot create it (nexus-jdpn9 item 3).
    result.vector_extension_created = _create_vector_extension(bins, port, os_user)

    # ── Create roles ───────────────────────────────────────────────────────────
    roles = _create_roles(
        bins, port, os_user, admin_pass, svc_pass, diag_pass
    )
    result.admin_role_created = roles.admin_created
    result.svc_role_created = roles.svc_created

    # ── Ensure the nexus schema + relocation function pair ─────────────────────
    # nexus-cbo4a batch 9 item 0 (Sam's directive, 2026-09-05; REDESIGNED per T2
    # nexus/critique-nexus-cbo4a-batch-9-search-path and T2 nexus/critique-
    # nexus-cbo4a-batch-9-gated SIGNIFICANT 1). A from-scratch provision is
    # about to run the ENTIRE changelog in ONE continuous walk (Main.java,
    # right after this function returns), and vectors-001-baseline.xml's
    # vectors-001-2/-3/-4 need the extension to still resolve BARE via
    # nexus_admin's default (public-only) search_path — this call never
    # relocates, so that reference keeps resolving regardless. It only ensures
    # the nexus schema (nexus_admin-owned, agreeing with how Liquibase's own
    # memory-001-1 creates it) and the SECURITY DEFINER relocation function
    # search-path-001's own guard calls, mid-walk, at the correct sequencing
    # point. See relocate_vector_extensions_to_nexus_schema's own docstring for
    # the full derivation.
    relocate_vector_extensions_to_nexus_schema(bins, port, os_user)

    # ── dml_utils prerequisites (RDR-246 Phase 1 Step 4) ───────────────────────
    # After _create_roles: the grants to nexus_admin need it. Best-effort.
    from nexus.db.pg_bootstrap.dml_utils import (  # noqa: PLC0415 — deferred: that module imports this one
        bootstrap_dml_utils_best_effort,
    )

    bootstrap_dml_utils_best_effort(bins, port, os_user, via="fresh_provision")

    # ── Write credentials ──────────────────────────────────────────────────────
    _write_credentials(
        creds_path, pgdata, port, admin_pass, svc_pass, service_token, diag_pass,
        superuser_pass=super_pass,
    )

    _log.info(
        "pg_provision_complete",
        port=port,
        cluster_created=result.cluster_created,
        db_created=result.db_created,
        admin_role_created=result.admin_role_created,
        svc_role_created=result.svc_role_created,
        vector_extension_created=result.vector_extension_created,
    )
    return result


def local_service_files_present(config_dir: Path | None = None) -> bool:
    """Whether ``nx init`` left a local service under *config_dir*: the credentials
    file, ``postgres/PG_VERSION`` and the service binary, all three (RDR-228's
    "provisioned", the same test as the plugin's ``nx_setup.provisioned``). Files
    only: it never probes a port, so a service that is down still counts."""
    from nexus.daemon.binary_lifecycle import well_known_binary_path  # noqa: PLC0415 — deferred, keeps this module's import light

    if config_dir is None:
        from nexus import config as _config  # noqa: PLC0415 — deferred, as in is_provisioned

        config_dir = _config.nexus_config_dir()
    return (
        (config_dir / CREDENTIALS_FILENAME).is_file()
        and (config_dir / "postgres" / _PG_VERSION_MARKER).is_file()
        and well_known_binary_path(config_dir).is_file()
    )


def is_provisioned(config_dir: Path | None = None) -> bool:
    """Return True when the local cluster appears to be provisioned and running.

    Does NOT start the cluster — purely a state check.
    """
    if config_dir is None:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred import — heavy/optional dep loaded only when provisioning runs
        config_dir = nexus_config_dir()

    pgdata = config_dir / "postgres"
    creds_path = config_dir / CREDENTIALS_FILENAME
    if not creds_path.exists():
        return False
    if not (pgdata / _PG_VERSION_MARKER).exists():
        return False
    creds = _read_credentials(creds_path)
    port_str = creds.get("PG_PORT", "")
    if not port_str.isdigit():
        return False
    return _port_accepting("127.0.0.1", int(port_str))
