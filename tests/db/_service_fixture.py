# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared fixture helpers for integration tests that boot the Java service.

RDR-152 bead nexus-net63: the Java service now runs Liquibase at startup
(SchemaMigrator.migrate) before binding the HTTP port.  The changelog's
grants-nexus-svc.xml changeset runs with runAlways=true and issues:

    GRANT ... TO nexus_svc;

This GRANT fails if `nexus_svc` does not exist at migration time, causing
System.exit(1) before the HTTP port opens.

All integration test fixtures that boot the JAR must create `nexus_svc`
as a superuser step BEFORE starting the process.  This module centralises
that contract so it lives in ONE place.

Usage (in a pytest fixture):
    from tests.db._service_fixture import provision_service_roles, SERVICE_ROLES_SQL

    # In pg_instance fixture, after createdb, before yielding:
    _psql(pg, SERVICE_ROLES_SQL)

CONTRACT:
    NX_DB_USER should be set to the OS superuser (trust auth) so that both
    Liquibase (schema DDL) and the HTTP service (DML under FORCE RLS) work
    without an RLS-subject application role.  Tests that need RLS verification
    should use an explicit NOSUPERUSER role and NX_DB_ADMIN_* for migration.

    For MOST integration tests, the simplest setup is:
        NX_DB_USER  = pg_user  (OS superuser, trust auth, no password needed)
        NX_DB_PASS  = ""
    The superuser bypasses FORCE RLS — this is acceptable for tests that are
    NOT specifically testing RLS (scoring, repos, catalog API correctness).
    RLS-specific tests (cross-tenant) must use a NOSUPERUSER role.
"""
from __future__ import annotations

import json as _json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import zipfile
import urllib.request
import zipfile
from pathlib import Path

from tests._child_process import group_alive, kill_group, pid_alive, popen_in_group

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SERVICE_JAR = _REPO_ROOT / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"
# Source trees whose mtime must predate the jar; a newer file means the jar is
# stale and the integration test would run against pre-change routes/handlers.
# Deliberately scoped to the trees that affect RUNTIME behaviour (Java handlers
# /routes + Liquibase changelog schema) — NOT all of resources/. In particular
# service/src/main/resources/META-INF/native-image/traced/reachability-metadata.json
# is refreshed by native-image profiling runs (not by source edits) and is
# committed; including it would fire chronic false stale-skips after any native
# build (it bit this session). Schema-affecting db/changelog is included.
_SERVICE_SRC_DIRS = (
    _REPO_ROOT / "service" / "src" / "main" / "java",
    _REPO_ROOT / "service" / "src" / "main" / "resources" / "db" / "changelog",
    # nexus-f3yqd.2.11: the vendored ddl_utils/dml_utils changelogs the engine applies at boot; a re-pin changes
    # what a booted engine installs, so it must mark the jar stale.
    _REPO_ROOT / "service" / "src" / "main" / "resources" / "db" / "vendor",
    # nexus-aca0q.3: the jOOQ codegen runner and its generator config; an edit there regenerates the jar's
    # generated classes.
    _REPO_ROOT / "service" / "src" / "build",
)


def _rel(p: Path) -> str:
    """Repo-relative path for messages, falling back to the full path when p
    is outside the repo (only happens in unit tests passing a synthetic jar)."""
    try:
        return str(p.relative_to(_REPO_ROOT))
    except ValueError:
        return str(p)


def pg_bin_dir() -> Path:
    """PostgreSQL bin dir for the self-provisioning integration fixtures.

    nexus-f4wcg: ~20 tests/db fixtures hardcoded the macOS Homebrew PG16
    path (``/opt/homebrew/opt/postgresql@16/bin``), so on any other
    platform — the nightly linux gate in particular — the whole family
    silently skipped. Resolve through the product's own discovery instead:
    ``NEXUS_PG_BIN`` override first (the nightly gate points this at the
    CA-3 PG+pgvector bundle), then config-dir bundle / Homebrew / system
    dirs / PATH, exactly as ``nx init`` would. Called at module import
    (collection) time, so the bundle leg resolves against the AMBIENT
    config dir, not a per-test isolated one — fine: these are stateless
    CLI binaries, same class of fixed non-isolated location as the old
    hardcoded Homebrew path.

    SELF-PROVISIONING LEG (RDR-155 P4b P0a'; Hal directive: we BUILD our
    PG — tests never depend on a pre-existing host install): when
    discovery misses, download the sigstore-verified ``nexus-pg-<target>``
    bundle for :data:`~nexus.daemon.binary_install.PINNED_SERVICE_TAG`
    through the product's OWN install seam (``install_pg_bundle`` +
    ``ensure_pg_bundle``) into a dedicated per-tag test cache
    (``<substrate_cache_root()>/<tag>/``, ``~/.cache/nexus-test-substrate``
    by default — NEVER the live config
    dir). Keyed on the immutable tag: warm cache = extract-marker no-op;
    a floor bump re-provisions exactly once. This is what retired the
    silent mass-skip on boxes with no host PG (2026-07-23: EVERY
    tests/db module had been skipping on the dev box).

    Returns a nonexistent sentinel path only when self-provisioning
    ITSELF fails (offline box, no cached bundle) so the per-module
    ``.exists()`` prereq checks skip cleanly. A SET-but-broken
    ``NEXUS_PG_BIN`` re-raises at import/collection time (product
    policy: a misconfigured explicit override is a user error — fail
    loud, never mass-skip).

    USABILITY, NOT MERE PRESENCE (nexus-eqxxh, PR #1426). Discovery is not
    trusted on its own: a discovered PG that cannot load pgvector is rejected
    and the self-provisioning leg runs instead. The paragraph above used to be
    the whole story, and it made the self-provisioning leg conditional on
    discovery FAILING — which is a property of the box, not of the substrate's
    needs. On a dev box with no host PG that reads as correct; on a GitHub
    runner, which ships PostgreSQL, discovery succeeded and handed back a
    pgvector-less system PG, so every engine-substrate test died at boot and
    the pinned bundle was never downloaded. See :func:`_has_pgvector`.
    """
    from nexus.db.pg_provision import PgBinaryNotFoundError, discover_pg_binaries  # noqa: PLC0415 — deferred import, function-local by this file's convention

    # An EXPLICIT override is a user statement and is honoured verbatim, before
    # any usability opinion is applied. The pgvector guard below deliberately
    # does NOT gate it: callers point NEXUS_PG_BIN at synthetic trees that never
    # launch PG (path-resolution tests do exactly this), and silently
    # substituting the bundle would hand a developer debugging one PG the
    # results of a different one. Making the guard raise here instead broke
    # test_pg_bin_dir_honors_nexus_pg_bin_override and 5 sibling fixtures on the
    # first attempt (PR #1426 run 2) — the override contract predates the guard
    # and outranks it.
    explicit = os.environ.get("NEXUS_PG_BIN", "").strip()

    try:
        discovered = discover_pg_binaries().initdb.parent
    except PgBinaryNotFoundError:
        if explicit:
            raise
        discovered = None

    # nexus-eqxxh: an AMBIENT PG is only usable if it can load pgvector.
    # Discovery answering first is what made this a CI-only defect: on a dev box
    # with no host PG it raises and the self-provision leg runs, but GitHub
    # runners ship PostgreSQL, so discovery succeeded, returned a pgvector-less
    # system PG, and every engine-substrate test died at boot with
    # `CREATE EXTENSION IF NOT EXISTS vector` -> "extension vector is not
    # available" (PR #1426 run 1: 73 errors on BOTH python jobs, 0 test-logic
    # failures). The pinned bundle was never even downloaded.
    #
    # Finding a PG is therefore not the question — finding one that can SERVE is.
    # An engine substrate without pgvector cannot run at all, so an ambient PG
    # missing it is not a usable answer and we fall through to our own bundle.
    # This is the standing rule that functional gates are self-provisioning
    # scripts, never ambient machine state; discovery-first quietly inverted it.
    if explicit:
        return discovered
    if discovered is not None and _has_pgvector(discovered):
        return discovered

    provisioned = _self_provision_pg_bundle()
    if provisioned is not None:
        return provisioned
    return Path("/nexus-pg-binaries-not-found")


def _has_pgvector(bin_dir: Path) -> bool:
    """Can the PG at *bin_dir* load the ``vector`` extension?

    nexus-eqxxh. Presence of ``vector.control`` in the sharedir is the same
    check ``scripts/build_pg_bundle.sh`` asserts after building the bundle, and
    the same one that showed the shipped bundles carry exactly
    ``pg_trgm``/``plpgsql``/``vector`` — so the two agree by construction on
    what "has the extension" means.

    Resolved via ``pg_config --sharedir`` when that binary exists, because
    PostgreSQL reports paths relative to the executable and a RELOCATED bundle's
    compiled-in sharedir is wrong. Falls back to the conventional
    ``<prefix>/share/postgresql`` and ``<prefix>/share`` layouts for trees whose
    ``pg_config`` was stripped (the zonky-style reduced builds RDR-157 rejected
    for exactly this reason).

    Returns False rather than raising on any probe failure: an unusable answer
    and an unreadable one lead to the same decision — fall through to the
    bundle.
    """
    candidates: list[Path] = []
    from nexus._install.layout_core import exe_name  # noqa: PLC0415 — deferred import, function-local by this file's convention

    # pg_config.exe on Windows: a bare name never exists there (nexus-ja4pq).
    pg_config = bin_dir / exe_name("pg_config")
    if pg_config.exists():
        try:
            out = subprocess.run(
                [str(pg_config), "--sharedir"],
                capture_output=True, text=True, timeout=10, check=False,
            )
            if out.returncode == 0 and out.stdout.strip():
                candidates.append(Path(out.stdout.strip()))
        except (OSError, subprocess.SubprocessError):
            pass
    prefix = bin_dir.parent
    candidates += [prefix / "share" / "postgresql", prefix / "share"]

    return any((c / "extension" / "vector.control").exists() for c in candidates)


#: sigstore's TUF trust-root refresh is a network round-trip that fails
#: transiently (and reliably under the contention nexus-9rnfr removed);
#: the retry is cheap and the failure text is the only handle it offers.
_TUF_RETRY_ATTEMPTS = 3
_TUF_RETRY_BACKOFF_S = 2.0


def _install_pg_bundle_with_tuf_retry(tag: str, cache_dir: Path) -> None:
    """``install_pg_bundle`` with a bounded retry on a TUF-refresh failure.

    Only that failure is retried: a real signature, identity or digest
    mismatch is a verdict and re-raises on the first attempt exactly as
    before (the caller's own re-raise arm handles it).
    """
    import time  # noqa: PLC0415 — deferred import, function-local by this file's convention

    from nexus.daemon.binary_install import BinaryDownloadError, BinaryVerificationError, install_pg_bundle  # noqa: PLC0415 — deferred import, function-local by this file's convention

    for attempt in range(1, _TUF_RETRY_ATTEMPTS + 1):
        try:
            install_pg_bundle(tag, cache_dir)
            return
        except BinaryVerificationError as exc:
            transient = "TUF" in str(exc) and not isinstance(exc, BinaryDownloadError)
            if not transient or attempt == _TUF_RETRY_ATTEMPTS:
                raise
            time.sleep(_TUF_RETRY_BACKOFF_S * attempt)


#: The last self-provisioning failure in this process, as text, or ``None``.
#: The failure itself only warns (the documented skip-sentinel path), and a
#: warning is lost among thousands of setup errors, so the engine substrate
#: reads this back into its own error (nexus-wvyvn).
_last_provision_failure: str | None = None


def last_provision_failure() -> str | None:
    """Why the most recent PG-bundle self-provisioning in this process failed,
    or ``None`` when it has not failed."""
    return _last_provision_failure


def substrate_cache_root() -> Path:
    """Root of the per-tag test-substrate caches: ``$NX_TEST_SUBSTRATE_CACHE``
    when set and non-blank, else ``$XDG_CACHE_HOME``/``~/.cache`` plus
    ``nexus-test-substrate``.

    ``NX_TEST_SUBSTRATE_CACHE`` (nexus-ld3aa review) is how the suite's HOME
    fence shares the real cache: the fenced home is empty, so the HOME rung would
    resolve to a cold directory and re-fetch and sigstore-verify the PG bundle
    every session. ``XDG_CACHE_HOME`` would also work but re-exposes all of
    ``.cache``, so the fence pins this one key (tests/_fence_home.py
    ``fence_cache_env``).

    nexus-wvyvn: this was ``~/.cache`` unconditionally, so a host that moves
    its caches with ``XDG_CACHE_HOME`` still grew a second cache under HOME.
    No Java side reads this path, so the rung cannot diverge the way the
    onnx_models root would (see ``nexus.db.onnx_model_root``).

    HOME is read first, then ``Path.home()``, the order the product's engine
    model root uses (``nexus.db.onnx_model_root``). On POSIX that is what
    ``Path.home()`` already does; on Windows ``Path.home()`` reads USERPROFILE,
    so a test that redirects HOME would otherwise still land in the real
    profile's cache.
    """
    pinned = os.environ.get("NX_TEST_SUBSTRATE_CACHE", "").strip()
    if pinned:
        return Path(pinned)
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return Path(xdg) / "nexus-test-substrate"
    home = os.environ.get("HOME", "").strip()
    return (Path(home) if home else Path.home()) / ".cache" / "nexus-test-substrate"


def _self_provision_pg_bundle() -> Path | None:
    """Fetch + extract OUR pinned PG bundle into the per-tag test cache.

    Product seams only: ``install_pg_bundle`` (sigstore-verified release
    download) and ``ensure_pg_bundle`` (idempotent extract). Returns the
    bundle ``bin/`` dir, or ``None`` when provisioning is impossible
    (no pinned tag, offline) — the caller then falls back to the
    skip-sentinel. Never touches the live config dir.
    """
    from nexus._locking import lock_file, unlock_file  # noqa: PLC0415 — deferred import, function-local by this file's convention
    from nexus.daemon.binary_install import PINNED_SERVICE_TAG  # noqa: PLC0415 — deferred import, function-local by this file's convention
    from nexus.db.pg_bundle import ensure_pg_bundle, extracted_bin_dir  # noqa: PLC0415 — deferred import, function-local by this file's convention

    if not PINNED_SERVICE_TAG:
        return None
    cache_dir = substrate_cache_root() / PINNED_SERVICE_TAG
    cached = extracted_bin_dir(cache_dir)
    if cached is not None:
        return cached
    try:
        # nexus-9rnfr: ONE provisioner per box. The first -n auto run after
        # a floor bump used to race every xdist worker into the same cold
        # per-tag cache: concurrent downloads and extractions into one
        # `.incoming` dir, and sigstore's TUF refresh failing under
        # contention, read as BinaryVerificationError in several workers
        # and as an incomplete tree in the rest. A blocking exclusive lock
        # beside the cache dir serialises the leg; a waiter re-checks the
        # extract marker under the lock and takes the holder's result.
        cache_dir.parent.mkdir(parents=True, exist_ok=True)
        lock_path = cache_dir.parent / f"{PINNED_SERVICE_TAG}.provision.lock"
        with lock_path.open("a+") as lock_fh:
            lock_file(lock_fh, blocking=True)
            try:
                cached = extracted_bin_dir(cache_dir)
                if cached is not None:
                    return cached
                cache_dir.mkdir(parents=True, exist_ok=True)
                (cache_dir / "service").mkdir(exist_ok=True)
                _install_pg_bundle_with_tuf_retry(PINNED_SERVICE_TAG, cache_dir)
                return ensure_pg_bundle(
                    cache_dir, search_dirs=[cache_dir / "service"]
                )
            finally:
                unlock_file(lock_fh)
    except Exception as exc:  # noqa: BLE001 — connectivity-class miss degrades to the documented skip-sentinel; verification failures re-raise below
        # Review finding (P0 remainder, Important 2): a signature/digest
        # verification failure is a security signal, categorically NOT a
        # benign offline-box condition — fail loud, never skip past it.
        #
        # nexus-v460j: BinaryDownloadError is the carve-out. binary_install
        # raises it for could-not-FETCH (connection reset, 404, timeout) —
        # transport, never a tamper signal — but it SUBCLASSES
        # BinaryVerificationError for the product's fail-closed callers, so
        # the name check below used to re-raise it and one reset connection
        # aborted pytest collection with zero tests run (PR #1474).
        from nexus.daemon.binary_install import BinaryDownloadError  # noqa: PLC0415 — deferred import, function-local by this file's convention

        name = type(exc).__name__
        if not isinstance(exc, BinaryDownloadError) and (
            "Verification" in name or "sha256" in str(exc).lower()
        ):
            raise
        import warnings  # noqa: PLC0415 — deferred import, function-local by this file's convention

        global _last_provision_failure
        _last_provision_failure = f"{type(exc).__name__}: {exc}"
        warnings.warn(
            f"PG-bundle self-provisioning failed ({exc}); PG-dependent "
            "tests will skip. Fix connectivity or set NEXUS_PG_BIN.",
            stacklevel=2,
        )
        return None


def unstamped_jar_skip_reason(jar: Path = _SERVICE_JAR) -> str | None:
    """Return a skip reason if the shaded jar reports no ``release_version``,
    else ``None``.

    nexus-ao29z. ``release.properties`` ships ``release_version`` BLANK — it is
    stamped only at native-release time from an ``engine-service-vX.Y.Z`` tag —
    so a plain ``mvn package`` yields a jar that reports ``release_version=null``
    on ``/version``. Since the fail-loud cloud probe landed (3cb14f96,
    2026-07-09) the ``HttpVectorClient`` connection path fail-closes on exactly
    that, so every gate booting a locally built jar AND driving the vector client
    died at SETUP with an error about the "managed nexus service" — a message
    that sends the reader looking at the hosted service rather than at their own
    build.

    CI's seam job hit this the same day and fixed it by STAMPING the gate jar
    (ci.yml, "Stamp release_version into the gate JAR"), explicitly not by
    bypassing the probe: the gate then exercises a CONFORMANT engine and the
    hardening stays intact. ``scripts/build-gate-jar.sh`` is that step for a
    developer's machine. This turns the confusing probe error into that remedy.

    Applies only to tests marked ``needs_stamped_jar`` — the catalog-only
    integration suites never construct a vector client and must not be gated on
    a stamp they do not need.
    """
    if not jar.exists():
        return None  # the freshness gate already reports a missing jar
    try:
        with zipfile.ZipFile(jar) as zf:
            raw = zf.read("META-INF/nexus/release.properties").decode("utf-8")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        return (
            f"could not read release.properties from {_rel(jar)}: {exc} "
            "(rebuild with: scripts/build-gate-jar.sh)"
        )
    for line in raw.splitlines():
        if line.startswith("release_version="):
            value = line.split("=", 1)[1].strip()
            # VersionHandler.normalizeReleaseVersion maps blank/SNAPSHOT/dev to
            # null, so mirror that here rather than only checking for empty.
            if value and "snapshot" not in value.lower() and "dev" not in value.lower():
                return None
    return (
        f"service jar is UNSTAMPED ({_rel(jar)} reports no release_version), so "
        "the client's cloud version probe fail-closes on it and this gate cannot "
        "construct a vector client. Rebuild with:\n"
        "    scripts/build-gate-jar.sh\n"
        "which stamps release_version from REQUIRED_ENGINE_VERSION the same way "
        "CI's seam job does, and restores the working tree afterwards "
        "(nexus-ao29z)."
    )


#: Where scripts/lib/build-lease.sh puts its leases. A SIBLING of
#: service/target, deliberately: `mvn clean` deletes target/ wholesale and
#: would destroy a lease out from under its own holder (see that script's
#: header). Readers must look here, not under target/.
def _build_lease_root() -> Path:
    """Resolve the build-lease root the way scripts/lib/build-lease.sh does
    (nexus-g6xpa): ``NX_BUILD_LEASE_ROOT`` if set, else
    ``<git common dir>/nexus-build-lease`` (one lease shared by every
    worktree of this repo), else ``<repo>/service/.build-lease``. Keep the
    two resolutions in step; a reader looking at a different path than the
    writer is exactly the asymmetry nexus-06fu4 closed.
    """
    override = os.environ.get("NX_BUILD_LEASE_ROOT")
    if override:
        return Path(override)
    try:
        common = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        common = ""
    if common:
        return Path(common) / "nexus-build-lease"
    return _REPO_ROOT / "service" / ".build-lease"



def _pid_alive(pid: int) -> bool:
    return pid_alive(pid)  # alive, or owned by another user — still a live build


def _group_alive(pgid: int) -> bool:
    """Any member of process group *pgid* alive? Mirrors the shell lib's
    ``kill -0 -- -PGID``: EPERM counts as alive (the failure direction is
    always "still held"). See ``tests._child_process.group_alive``."""
    return group_alive(pgid)


def build_in_progress_reason(
    lease_root: Path | None = None, *, repo_root: Path | None = None,
) -> str | None:
    """Return a reason if a service BUILD IS RUNNING in this checkout, else ``None``.

    nexus-06fu4. Writers of the shaded jar take a lease
    (scripts/lib/build-lease.sh, resource "service"); readers never did.
    That asymmetry is the whole defect: a reader had no way to learn a
    build was in flight, so it launched a jar that was being rewritten
    underneath it.

    THIS IS THE STRONGEST OF THE THREE SIGNALS, and both sessions that
    worked the bead initially ranked it WEAKEST. Measured 2026-09-02: a
    concurrent native build rewrote the jar across a full suite and
    produced 4178 passed / 12494 errors, every one an unattributable
    "no main manifest attribute". The build held the lease for the entire
    window. A freshness check cannot cover that case -- ``_boot()`` checks
    and THEN launches the JVM, so a build starting after the check clobbers
    the jar while the JVM is still reading it. mtime and completeness are
    both POINT-IN-TIME samples of a resource that changes after the sample;
    a lease is the only one of the three that describes an INTERVAL.

    "Advisory" costs much less than it sounds: a two-minute build is not a
    millisecond race, so a boot-time consult catches essentially the whole
    population, and it fails LOUD and ATTRIBUTABLE.

    REPORTS ONLY -- never reclaims. A stale lease from a dead builder must
    not wedge every future run, but reclaiming from a reader would race the
    real acquire path in build-lease.sh, so a dead holder is simply treated
    as no lease.

    Never raises: a malformed or half-written lease returns ``None`` rather
    than blocking the suite on the lease reader's own bug.

    SCOPED TO THIS CHECKOUT (nexus-qt6q7). The lease is shared by every
    worktree of the repo so that builds serialize box-wide (nexus-g6xpa), but
    a build rewrites only the ``service/target`` of the checkout whose
    scripts took the lease. A jar shared between worktrees is a read-only
    gate-jar-cache link, which build-gate-jar.sh and mvnw-leased.sh unlink
    before a package goal (and which a writer that does not would fail on,
    not write through), and the cache publishes by rename. So a lease whose ``worktree`` file names another
    checkout than *repo_root* (default: this one) is not a reason; before
    this, a scoped mvnw-leased run in one worktree turned a full suite in
    another into 197 setup errors. A lease without that file (an older
    lib, or one still being populated) still counts: when unsure, refuse.
    """
    # Resolved per call, not at import: NX_BUILD_LEASE_ROOT set by a test
    # (or a box) after this module loaded must still win (nexus-pv93h —
    # the freshness tests read the box's live lease and failed whenever any
    # Maven run held it).
    try:
        lease = (lease_root or _build_lease_root()) / "service"
        if not lease.is_dir():
            return None
        # Read as build_lease_acquire reads it (nexus-m5vb3): the lib creates
        # pid and pgid empty (set -C) before writing them, and pid after the
        # mkdir, so an empty file is the same as a missing one.
        raw_pid = _lease_field(lease / "pid", "")
        raw_pgid = _lease_field(lease / "pgid", "")
        # The lease lib records the real build's process GROUP (`pgid`,
        # build_lease_track_pid) once the ./mvnw child exists; it outlives
        # a wrapper killed directly, so it wins over the wrapper's pid
        # exactly as in _build_lease_group_alive (nexus-pv93h).
        # Digits only, as the lib's ^[0-9]+$: int() also takes "-1", "+5" and
        # "1_0", and a signal to -1 always reports alive. ("0" passes, as it does there.)
        if raw_pgid:
            if not (raw_pgid.isascii() and raw_pgid.isdigit() and _group_alive(int(raw_pgid))):
                return None
        elif raw_pid:
            if not (raw_pid.isascii() and raw_pid.isdigit() and _pid_alive(int(raw_pid))):
                return None  # holder is gone; the lease lib will reclaim it
        elif time.time() - lease.stat().st_mtime >= _build_lease_populate_grace_s():
            return None  # the claimer died before writing its pid; the lib reclaims that too
        pid = raw_pid or "<being populated>"
        builder = _lease_field(lease / "worktree", "")
        if builder and _is_another_checkout(builder, repo_root or _REPO_ROOT):
            return None  # another worktree's build: it never rewrites this jar
        # The holder is live: a missing descriptive file is the populate
        # window (scripts/lib/build-lease.sh writes worktree, ts, label,
        # command after the pid), not a reason to proceed (nexus-qt6q7).
        holder = _lease_field(lease / "label", "unknown")
        command = _lease_field(lease / "command", "unknown command")
        since = _lease_field(lease / "ts", "unknown time")
    except (OSError, ValueError):
        return None
    return (
        f"a service BUILD IS IN PROGRESS (lease held by pid {pid}, "
        f"{holder}, since {since}): {command}. The shaded jar is being "
        "rewritten, so launching the engine now would read a partial or "
        "half-replaced artifact. Wait for that build to finish and rerun."
    )


def _lease_field(path: Path, default: str) -> str:
    try:
        return path.read_text(errors="replace").strip() or default
    except OSError:
        return default


def _build_lease_populate_grace_s() -> float:
    """scripts/lib/build-lease.sh's _BUILD_LEASE_POPULATE_GRACE_S: how long a
    lease with no pid yet counts as a claim in progress rather than a dead one."""
    try:
        return float(os.environ.get("_BUILD_LEASE_POPULATE_GRACE_S", "10"))
    except ValueError:
        return 10.0


def _is_another_checkout(builder: str, here: Path) -> bool:
    """True only when *builder* is provably a different directory from *here*.

    Identity by inode (``os.path.samefile``), not by spelling: a bind mount, an
    alias or an MSYS ``/c/...`` path names the same checkout under another
    string, and treating that as foreign would ignore this checkout's own build
    (the 2026-09-02 rewritten-jar case). A builder path that cannot be read
    from here (absent, unmountable, a symlink loop) is not proof of anything,
    so it counts as this checkout and the reader refuses.
    """
    try:
        return not os.path.samefile(builder, here)
    except (OSError, ValueError, RuntimeError):
        return False


#: Seconds between lease polls while waiting (matches build_lease_acquire_wait).
_BUILD_LEASE_POLL_S = 5


def build_lease_wait_seconds() -> int:
    """``NX_BUILD_LEASE_WAIT`` as an int, 0 when unset or unparsable.

    The same variable bounds every shell producer's wait
    (``build_lease_acquire_wait``); here it is OPT-IN, because a developer
    who types ``pytest`` should be told the box is building, not left to
    wonder why nothing has started for an hour. Unset means refuse at
    once with the holder named.
    """
    raw = os.environ.get("NX_BUILD_LEASE_WAIT", "").strip()
    return int(raw) if raw.isdigit() else 0


def wait_for_build_lease(
    max_seconds: int,
    *,
    reason_fn=None,
    sleep=time.sleep,
    announce=None,
) -> str | None:
    """Wait up to *max_seconds* for the service build lease to clear.

    nexus-pv93h. Returns ``None`` once no live build holds the lease, or
    the last in-progress reason if it is still held when the bound runs
    out (``max_seconds`` 0 is a single look). Polls every
    ``_BUILD_LEASE_POLL_S`` and keys on the HOLDER's liveness through
    ``build_in_progress_reason`` — the lease directory in the git common
    dir never disappears on its own, so a waiter that watched the path
    would wait forever behind a dead holder. Announces once at the first
    refusal and once a minute after, the same cadence as the shell lib.
    """
    reason_fn = reason_fn or build_in_progress_reason
    announce = announce or (lambda msg: sys.stderr.write(msg + "\n"))
    waited = 0
    announced = False
    while True:
        reason = reason_fn()
        if reason is None:
            if announced:
                announce(f"build lease: clear after {waited}s, starting.")
            return None
        if waited >= max_seconds:
            return reason
        if not announced or waited % 60 == 0:
            announce(f"build lease: held — waiting ({waited}s of {max_seconds}s). {reason}")
            announced = True
        sleep(_BUILD_LEASE_POLL_S)
        waited += _BUILD_LEASE_POLL_S


#: Written beside the jar by scripts/lib/gate-jar-cache.sh on every gate-jar
#: cache install and store (nexus-k6zxp). Its content is the cache key.
_GATE_JAR_MARKER = ".gate-jar-key"


def _jar_freshness_mtime(jar: Path) -> float:
    """The time to hold against the sources: ``max(jar mtime, marker mtime)``.

    nexus-k6zxp: a gate-jar cache hit hard-links the cached jar into
    ``service/target``, so every worktree on that key shares one inode and
    therefore ONE mtime, which is the time the jar was built, not the time THIS
    worktree last verified it. The install never touches that inode (another
    worktree's hit would otherwise make this worktree's stale jar look newer than
    its edited sources). The per-worktree signal is the private marker
    ``.gate-jar-key`` the install writes beside the jar: "at this time the jar
    was verified to be the one for this tree's build inputs". A source edited
    after it reads STALE however many other worktrees hit the same entry since.
    The jar's own mtime still wins when something rewrote the jar after the
    marker (a bare ``mvnw package``), and with no marker (a plain build, the CI
    stamp step) this is the jar mtime alone, as before.
    """
    jar_mtime = jar.stat().st_mtime
    try:
        return max(jar_mtime, (jar.parent / _GATE_JAR_MARKER).stat().st_mtime)
    except OSError:
        return jar_mtime


def jar_checkout(jar: Path) -> Path:
    """The checkout whose ``service/target`` holds *jar*, so the build lease is
    scoped to the jar's own checkout (nexus-m5vb3); this checkout for a jar laid
    out any other way. Not resolved: a gate-jar-cache link points into the cache."""
    target = jar.absolute().parent
    if target.name == "target" and target.parent.name == "service":
        return target.parent.parent
    return _REPO_ROOT


def jar_freshness_skip_reason(jar: Path = _SERVICE_JAR) -> str | None:
    """Return a skip reason if the shaded service jar is missing, INCOMPLETE
    or STALE, else ``None`` (jar is current and safe to launch).

    nexus-todyv: the ``-m integration`` fixtures launch the prebuilt jar but do
    NOT rebuild it. A jar built before a handler/route change yields false 404s
    (or false passes if a route was removed) — my own nexus-gmiaf.14
    verification hit a false 404 from a stale jar. This compares the jar mtime
    against the newest ``service/src/{main/java,main/resources}`` file so a
    forgotten ``mvn -f service/pom.xml package -DskipTests`` skips loudly
    instead of testing pre-change sources.
    """
    # BEFORE anything else: if a build holds the lease, nothing about this
    # jar's current bytes is meaningful -- it is mid-replacement. Reporting
    # that is strictly more useful than reporting whatever the partial file
    # happens to look like right now (nexus-06fu4).
    building = build_in_progress_reason(repo_root=jar_checkout(jar))
    if building:
        return building
    if not jar.exists():
        return (
            f"service jar not built: {_rel(jar)} "
            "(run: scripts/build-gate-jar.sh)"
        )
    jar_mtime = _jar_freshness_mtime(jar)
    newest_src = 0.0
    newest_src_path: Path | None = None
    found_any_src = False
    for src_dir in _SERVICE_SRC_DIRS:
        if not src_dir.exists():
            continue
        for f in src_dir.rglob("*"):
            if f.is_file():
                found_any_src = True
                m = f.stat().st_mtime
                if m > newest_src:
                    newest_src, newest_src_path = m, f
    if not found_any_src:
        # No source files to compare against (e.g. a checkout without the Java
        # service tree). Freshness is unverifiable — skip rather than claim fresh.
        return (
            "service source tree not found under "
            f"{[ _rel(d) for d in _SERVICE_SRC_DIRS ]} — cannot verify jar "
            "freshness (is the service module checked out?)"
        )
    if newest_src > jar_mtime:
        rel = _rel(newest_src_path) if newest_src_path else "?"
        return (
            f"service jar is STALE: {_rel(jar)} predates "
            f"{rel} — rebuild before integration run "
            "(run: scripts/build-gate-jar.sh)"
        )
    # COMPLETENESS, checked AFTER staleness (nexus-06fu4). Being-written is a
    # third state the mtime comparison above cannot represent: a jar mid-write
    # has an mtime NEWER than every source, i.e. exactly the "safe to launch"
    # branch. Measured 2026-09-02 -- a concurrent container native build
    # rewrote this path while a pytest run was starting, and every
    # engine-substrate test errored at setup with "no main manifest attribute"
    # while this function returned None.
    #
    # A jar IS a zip, and a zip's end-of-central-directory record sits at the
    # END of the file, so a truncated one cannot be opened. That makes this a
    # DETERMINISTIC completeness test rather than an advisory one: it needs no
    # cooperation from any writer, which matters because there are at least
    # two (scripts/build-gate-jar.sh and any `mvn package`, native or plain,
    # via maven-shade writing this filename in place) and a fix confined to
    # one leaves the other exposed. It also cannot be raced the way a
    # lease-file check can, because it inspects the artifact itself.
    #
    # It does NOT close the window entirely -- a writer can truncate the jar
    # one millisecond after this returns. Only atomic publication (build to a
    # staging path, rename into place) would do that, and it is recorded on
    # the bead as the remaining gap rather than silently implied here.
    try:
        with zipfile.ZipFile(jar) as zf:
            zf.read("META-INF/MANIFEST.MF")
    except (zipfile.BadZipFile, KeyError, OSError, EOFError) as exc:
        return (
            f"service jar is INCOMPLETE or CORRUPT: {_rel(jar)} could not be "
            f"opened as a jar ({type(exc).__name__}). Its mtime is current, so "
            "this is most likely a concurrent `mvn package` rewriting it right "
            "now rather than a stale build — wait for that build to finish and "
            "rerun. If no build is running, rebuild: "
            "scripts/build-gate-jar.sh"
        )
    return None


# SQL to create nexus_svc (NOSUPERUSER NOBYPASSRLS LOGIN).
# Applied by the test pg_instance fixture as superuser BEFORE the JAR starts.
# Idempotent: DO-block guards against re-creation.
SERVICE_ROLES_SQL = """\
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nexus_svc') THEN
    CREATE ROLE nexus_svc LOGIN PASSWORD 'nexus_svc_pass'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
END $$;
"""


# ── Phase-E token provisioning helpers (RDR-152 nexus-gmiaf.32.5) ──────────────
#
# Post-Phase-E the service binds every bearer to exactly ONE tenant and IGNORES
# the X-Nexus-Tenant header (AuthFilter Decision 1). The bootstrap token
# (NX_SERVICE_TOKEN) is bound to the `default` tenant only. Integration fixtures
# that exercise cross-tenant RLS therefore need a SECOND, genuinely
# other-tenant-bound bearer — minted over HTTP exactly as `nx tenant create`
# does, not faked with the default bearer + a tenant header (which silently
# resolves back to `default`).
#
# T1 scratch additionally requires a MINTED session token: the AuthFilter
# require-minted gate 401s any X-Nexus-T1-Session header that does not resolve
# to a live session_tokens row. Production mints via the MCP lifespan; tests
# mint via /v1/sessions/start exactly the same way.


def _post_json(base_url: str, path: str, bearer: str, body: dict) -> dict:
    """POST *body* as JSON to *base_url+path* with a bearer; return parsed JSON.

    Raises RuntimeError with the status + response text on any non-2xx, so a
    provisioning failure surfaces loudly in the fixture rather than as a later
    opaque 401 in the test body.
    """
    data = _json.dumps(body).encode()
    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return _json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:  # pragma: no cover - fixture failure path
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(
            f"provisioning POST {path} -> HTTP {exc.code}: {detail}"
        ) from exc


def create_tenant_token(base_url: str, root_token: str, tenant: str) -> str:
    """Create *tenant* and return a bearer bound to it (POST /v1/tenants/create).

    Mirrors ``nx tenant create``: the bootstrap root token is the admin
    credential (Phase C authorization note), and the raw token is returned ONCE.
    Idempotent enough for tests — a second call mints another live token for the
    same tenant, which is harmless (service_tokens permits multiple live rows).
    """
    resp = _post_json(base_url, "/v1/tenants/create", root_token, {"name": tenant})
    token = resp.get("token")
    if not token:
        raise RuntimeError(f"/v1/tenants/create returned no token: {resp}")
    return token


def register_collections(base_url: str, token: str, *names: str) -> None:
    """Register *names* in the registry of the service at *base_url*, under *token*'s tenant (the engine registers nothing on a write).

    ``NX_LOCAL=1`` is pinned for the derivation window so the attributes are the local ONNX engine's bge-768 profile."""
    saved = {k: os.environ.get(k) for k in ("NX_LOCAL", "NX_SERVICE_URL", "NX_SERVICE_TOKEN")}
    os.environ.update(NX_LOCAL="1", NX_SERVICE_URL=base_url, NX_SERVICE_TOKEN=token)
    try:
        from nexus.corpus import ensure_collection_registered  # noqa: PLC0415 — deferred: heavy import

        for name in names:
            ensure_collection_registered(name)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def rename_in_registry(base_url: str, token: str, old: str, new: str, tenant: str = "default") -> dict[str, int]:
    """Rename *old* to *new* in the registry (RDR-229 P3.7 / P4.0: a fresh service has latched gate 3, so the registry's one-row
    rename is where a rename starts, and a T2 store's own ``rename_collection`` after it is the no-op that checks the label moved)."""
    from nexus.catalog.http_catalog_client import HttpCatalogClient  # noqa: PLC0415 — deferred: heavy import

    with HttpCatalogClient(base_url=base_url, tenant=tenant, _token=token) as cat:
        return cat.rename_collection_cascade(old, new)


def mint_session(base_url: str, bearer: str, session_id: str,
                 ttl_seconds: int | None = None) -> str:
    """Mint a session token for *session_id* (POST /v1/sessions/start).

    The session is bound to *bearer*'s tenant (the body carries only the
    session_id). Returns the raw session_token to send as X-Nexus-T1-Session.
    Re-minting the same (tenant, session_id) is safe — session_tokens has
    UNIQUE(tenant_id, session_id) with ON CONFLICT DO UPDATE, so a second mint
    replaces the row rather than erroring.
    """
    body: dict = {"session_id": session_id}
    if ttl_seconds is not None:
        body["ttl_seconds"] = ttl_seconds
    resp = _post_json(base_url, "/v1/sessions/start", bearer, body)
    token = resp.get("session_token")
    if not token:
        raise RuntimeError(f"/v1/sessions/start returned no session_token: {resp}")
    return token


# ── service spawn: FILE-backed output, never a PIPE (nexus-lom9g / j0nec) ────


ENGINE_ADMIN_DB_ENV_KEYS: tuple[str, ...] = (
    "NX_DB_ADMIN_URL", "NX_DB_ADMIN_USER", "NX_DB_ADMIN_PASS",
)
"""The engine's migration-pool credentials (``Main.buildMigrationDataSource``).

When set, the engine migrates through them instead of ``NX_DB_*``. A fixture
that builds its env as ``{**os.environ, "NX_DB_URL": ...}`` without also
setting these inherits whatever the process or the developer's shell holds,
and the engine then migrates against some other database or exits on
HikariPool fail-fast. Such a fixture pops every key here
(tests-db-isolation, 2026-09-23: a leaked ``127.0.0.1:15999`` failed all 35
tests in ``test_xnz0o_commands_integration.py``)."""


#: The environment names ``tests/_tmp_root.py`` (nexus-kyujr) sets when it moves ``TMPDIR``
#: onto a per-run tmpfs directory. They are spelled out here because that module imports
#: ``tests/_engine_substrate.py``, which imports this one; ``tests/test_tmp_root.py`` pins
#: that the spellings match.
TMP_ORIG_ENV = "NX_TEST_TMP_ORIG"
TMP_SESSION_ENV = "NX_TEST_TMP_SESSION"


def original_tempdir() -> Path:
    """The tempdir the run started with: ``TMPDIR`` is the per-run tmpfs directory
    inside a lab-run grant and that directory is deleted when the run ends, so
    anything meant to outlive it (a crash report, a cluster on disk) goes here."""
    return Path(os.environ.get(TMP_ORIG_ENV) or tempfile.gettempdir())


def jvm_error_file_arg() -> str:
    """``-XX:ErrorFile=<original tempdir>/hs_err_%p.log``: where a crashing engine JVM
    writes its hs_err report (nexus-o5xyx.2).

    Without it the JVM drops ``hs_err_pid<N>.log`` into its cwd, which for a test
    launched from the repo is the repo. ``%p`` is expanded by the JVM to its own
    pid, so concurrent engines do not overwrite each other. The ORIGINAL tempdir
    (:func:`original_tempdir`), not ``tempfile.gettempdir()``: a report is evidence
    of a crash, and the run's tmpfs ``TMPDIR`` is deleted at the end of the run
    (nexus-kyujr). The JVM writes the file only when it crashes, so a green run
    leaves nothing there.

    JVM launches ONLY. A GraalVM native image is not a JVM and has no hs_err
    machinery, so this flag does not apply to it and is deliberately not passed to
    a native launch (a fatal error there writes Substrate VM's own crash file, not
    an hs_err). ``tests/test_jvm_jar_launch_error_file_lint.py`` fails any
    ``-jar`` launch in tests/ or src/ that omits it.
    """
    return f"-XX:ErrorFile={original_tempdir() / 'hs_err_%p.log'}"


def jar_argv(java: str | Path, jar: str | Path) -> list[str]:
    """argv for ``java -jar <jar>`` with the hs_err redirect. Pass it to
    :func:`spawn_service` instead of spelling ``"-jar"`` out."""
    return [str(java), jvm_error_file_arg(), "-jar", str(jar)]


def with_error_file(cmd: list[str]) -> list[str]:
    """Insert the hs_err redirect just before ``-jar`` when *cmd* is a JVM launch
    that has none (nexus-o5xyx.2). A command without ``-jar`` (a native binary) or
    with its own ``-XX:ErrorFile=`` comes back unchanged. The flag must precede
    ``-jar``: after it, the JVM hands it to the program as an argument."""
    if "-jar" not in cmd or any(str(a).startswith("-XX:ErrorFile=") for a in cmd):
        return list(cmd)
    i = cmd.index("-jar")
    return [*cmd[:i], jvm_error_file_arg(), *cmd[i:]]


#: Heap and CPU budget for every test-launched engine JVM (nexus-0yym1). Without
#: them a JVM sizes its heap to a quarter of the memory it can see and its thread
#: pools to the CPUs it can see; inside a lab-run grant that is the grant's (a
#: lab-l grant: 48 GiB, 16 CPUs), so each engine could claim ~12 GiB. Passed on
#: the command line, never via JAVA_TOOL_OPTIONS, whose "Picked up" stderr line
#: would reach tests that read engine stderr.
SUBSTRATE_ENGINE_HEAP: str = "2g"
SUBSTRATE_ENGINE_CPUS: int = 2


def run_tmpdir_arg() -> str | None:
    """``-Djava.io.tmpdir=<TMPDIR>`` while ``tests/_tmp_root.py`` has put ``TMPDIR`` on
    the run's tmpfs directory (nexus-kyujr), else None. The JDK ignores ``TMPDIR`` on
    Linux and uses ``/tmp``, where netty and JNA extract native libraries on every engine
    boot: on the disk this run was moved off. Safe for the two things that care. The
    engine's uid probe (``OrtNativeDir.processUid``) reads ``/proc/self/status`` first
    and only on a platform without it creates one file in that directory, which is ours
    and 0700. The hs_err report has its own explicit ``-XX:ErrorFile=`` on the original
    tempdir."""
    if not os.environ.get(TMP_SESSION_ENV, "").startswith(("tmpfs=", "forced=")):
        return None
    return f"-Djava.io.tmpdir={tempfile.gettempdir()}"


def with_substrate_sizing(cmd: list[str]) -> list[str]:
    """Insert ``-Xmx`` and ``-XX:ActiveProcessorCount`` (and, while the run's ``TMPDIR``
    is on tmpfs, ``-Djava.io.tmpdir``; :func:`run_tmpdir_arg`) just before ``-jar`` when
    *cmd* is a JVM launch that does not set them. A caller's own value wins; a
    command without ``-jar`` (a native binary) comes back unchanged."""
    if "-jar" not in cmd:
        return list(cmd)
    flags = []
    if not any(str(a).startswith("-Xmx") for a in cmd):
        flags.append(f"-Xmx{SUBSTRATE_ENGINE_HEAP}")
    if not any(str(a).startswith("-XX:ActiveProcessorCount=") for a in cmd):
        flags.append(f"-XX:ActiveProcessorCount={SUBSTRATE_ENGINE_CPUS}")
    tmp_arg = run_tmpdir_arg()
    if tmp_arg is not None and not any(str(a).startswith("-Djava.io.tmpdir=") for a in cmd):
        flags.append(tmp_arg)
    i = cmd.index("-jar")
    return [*cmd[:i], *flags, *cmd[i:]]


def spawn_service(
    cmd: list[str],
    env: dict[str, str],
    *,
    log_dir: str | Path | None = None,
) -> tuple[subprocess.Popen, Path]:
    """Spawn the engine with its output going to a FILE, and return the log path.

    THE PIPE IS THE BUG. ``stdout=subprocess.PIPE`` without a reader deadlocks
    the service: the 64KB pipe buffer fills with Logback console output,
    ``write(2)`` blocks while holding the PrintStream monitor, and every
    logging thread pins behind it — the process wedges before it ever binds
    its port, so the caller sees only a timeout. This is nexus-j0nec, already
    diagnosed by jstack (pin in ``FileOutputStream.writeBytes`` from
    ``TokenStore.issueToken``'s log.info; draining exactly the 65,702 buffered
    bytes instantly unwedged it) and already fixed in
    ``tests/_engine_substrate.py`` — but that fix landed in ONE copy while 22
    per-file fixtures under tests/db/ kept the un-fixed form. Hoisted here so
    there is a single owner, per the standing rule that lifecycle fixes live
    in the shared primitive rather than one tier's copy.

    No timeout value fixes a wedge, which is why raising the per-file 40s
    waits would not have helped.

    Returns ``(proc, log_path)``. Pair with :func:`wait_for_service`, which
    surfaces the tail of *log_path* when the port never opens — the diagnostic
    the PIPE form threw away.

    A JVM launch (``-jar`` in *cmd*) gets ``-XX:ErrorFile=`` injected by
    :func:`with_error_file`, so no caller can drop hs_err into the cwd, and its
    heap and CPU budget by :func:`with_substrate_sizing`.
    """
    cmd = with_substrate_sizing(with_error_file(cmd))
    d = Path(log_dir) if log_dir is not None else Path(tempfile.mkdtemp(prefix="nexus-svc-log-"))
    d.mkdir(parents=True, exist_ok=True)
    log_path = d / "engine.log"
    # Deliberately not a context manager: the handle's lifetime is the
    # service process's, and the caller owns termination.
    fh = open(log_path, "wb")  # noqa: SIM115 — lifetime spans the spawned process
    proc = popen_in_group(
        cmd,
        popen=subprocess.Popen,
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    # popen_in_group recorded the engine for the crash sweep (nexus-942h9, nexus-qsqc6).
    return proc, log_path


def wait_for_service(
    host: str,
    port: int,
    *,
    proc: subprocess.Popen | None = None,
    log_path: str | Path | None = None,
    timeout: float = 60.0,
) -> None:
    """Block until *port* accepts a connection, or raise WITH the engine log.

    The per-file ``_wait_tcp`` helpers this replaces raised a bare
    ``TimeoutError: port N on H not reachable after 40.0s`` and discarded
    everything the service had said — which is why nexus-lom9g sat for a day
    with a guessed mechanism instead of a known one. On timeout this kills the
    process group and includes the log tail, matching what
    ``tests/_engine_substrate.py`` already does.

    Default is 60s, the same budget the shared session engine uses; the copies
    used 40s.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.1)

    detail = ""
    if proc is not None:
        rc = proc.poll()
        detail += f"\nprocess exit code: {rc if rc is not None else 'still running (wedged?)'}"
        kill_group(proc)
    if log_path is not None:
        try:
            with open(log_path, encoding="utf-8", errors="replace") as fh:
                tail = fh.read()[-2000:]
            detail += f"\nTail of engine log ({log_path}):\n{tail}"
        except OSError as exc:
            detail += f"\n(engine log unreadable: {exc})"
    raise TimeoutError(
        f"port {port} on {host} not reachable after {timeout}s{detail}"
    )


def seed_chunks_sql(
    pg: dict,
    tenant: str,
    collection: str,
    ids: list[str],
    texts: list[str],
    metas: list[dict],
    embeddings: list[list[float]],
) -> None:
    """INSERT ownerless ``nexus.chunks`` rows into a HERMETIC Postgres (RDR-223 P3.1).

    For the suites in this directory that run their own ``initdb`` cluster and engine, where
    ``tests/_chunk_seed.seed_chunks_direct`` (which targets the shared per-process substrate)
    does not reach. Runs ``chunks_insert_sql`` as the cluster's superuser, which bypasses RLS,
    so *tenant* names the row's tenant and must be the tenant the engine will read it as. The
    collection must already be registered through the engine (the ``chunks_collection_fk``
    refuses one that is not). *pg* is the fixture's ``{"port", "dbname", "user"}`` dict.
    """
    from tests._chunk_seed import chunks_insert_sql

    proc = subprocess.run(
        [str(pg_bin_dir() / "psql"), "-h", "127.0.0.1", "-p", str(pg["port"]),
         "-U", pg["user"], "-d", pg["dbname"], "-v", "ON_ERROR_STOP=1", "-q", "-f", "-"],
        input=chunks_insert_sql(tenant, collection, ids, texts, metas, embeddings),
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"seed_chunks_sql failed ({proc.returncode}): {proc.stderr[:400]}")
