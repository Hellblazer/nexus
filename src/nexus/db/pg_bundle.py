# SPDX-License-Identifier: AGPL-3.0-or-later
"""First-run extraction of the ship-alongside PostgreSQL bundle (RDR-157 P3.4).

The local distribution ships a ``nexus-pg-<platform>.txz`` next to the native
binary (CA-2 verdict, bead nexus-vwvv5.11: ship-alongside, not embed). On first
run nexus locates that archive, extracts it once to a stable cache dir under the
config directory, and returns the bundle's ``bin/`` directory. The caller exports
that as ``NEXUS_PG_BIN`` so the existing
:func:`nexus.db.pg_provision.discover_pg_binaries` /
:func:`~nexus.db.pg_provision.provision` flow runs unchanged — the bundle is just
another binary location, selected ahead of host-PG discovery.

Relocation is safe: PostgreSQL resolves ``share``/``lib`` relative to the
executable via ``find_my_exec``, so the extracted tree works at any prefix (proven
end to end by ``tests/db/test_pg_bundle_relocation.py``). This module owns only the
LOCATE + idempotent EXTRACT + SELECT orchestration.

Artifact contract (RDR-157 P3.1, bead nexus-vwvv5.10): the ``.txz`` extracts to a
``bundle/`` tree containing ``bin/ lib/ share/`` (``include/`` too in bundles built
before the build scripts pruned build-only files); the CI artifact is named
``nexus-pg-<target>`` for targets ``mac-arm64`` / ``linux-amd64`` / ``linux-arm64`` /
``windows-x64``.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import structlog

from nexus._winsec import grant_user_tree_access
from nexus.daemon.replace_guard import replace_with_retry
from nexus.db.pg_provision import PgBinaries

_log = structlog.get_logger(__name__)

#: Env override pointing at an explicit ``.txz`` (set by the distribution launcher
#: or by tests). Highest priority in :func:`locate_bundle_archive`.
BUNDLE_ENV = "NEXUS_PG_BUNDLE"

#: Marker dropped at the extract root once a complete bundle is materialised, so a
#: re-run is a cheap no-op rather than a re-extract.
_EXTRACT_MARKER = ".nx_bundle_extracted"
#: In a swapped-in tree until a server or a trial cluster has started on it (nexus-lyfv5). The extraction marker is
#: there from the swap on (the start finds the binaries through it), so this file is what says "not proven yet".
_UNPROVEN_FLAG = ".nx_bundle_unproven"

#: Relocation provenance marker the build (``scripts/build_pg_bundle.sh``) places
#: at ``bundle/.build_prefix``. Its presence proves the archive is a genuine
#: relocatable nexus PG bundle rather than an arbitrary tarball.
_BUILD_PREFIX_MARKER = ".build_prefix"

#: Sub-directory of the config dir the bundle is extracted into.
_CACHE_SUBDIR = "pg-bundle"


class PgBundleSwapRefused(RuntimeError):
    """A bundle swap that is refused before anything is stopped or replaced.

    Retrying does not change the answer: the message says what to do instead."""


class PgBundleMajorChangeError(PgBundleSwapRefused):
    """A bundle swap would change the PostgreSQL major version.

    A data directory made by PostgreSQL N cannot be started by N+1 binaries, and a bundle
    swap moves no data. A real major bump needs pg_upgrade or a dump and restore."""


class PgBundleFrozenError(PgBundleSwapRefused):
    """A major-version upgrade is admitted and not finalized: its tree and recovery pair stay as they are."""


class PgBundleDowngradeError(PgBundleSwapRefused):
    """A bundle swap would drop pg_background from a bundle that has it."""


def current_platform_tag(*, system: str | None = None, machine: str | None = None) -> str:
    """Return the artifact platform tag for this host (matches ``nexus-pg-<tag>``).

    Targets: ``mac-arm64`` (darwin; mac-x64 is out of scope, owner call),
    ``linux-amd64`` (x86_64), ``linux-arm64`` (aarch64), ``windows-x64``
    (RDR-224). Windows on ARM and 32-bit Windows have no engine or bundle and
    refuse.

    *system* and *machine* default to the running host's ``platform`` values;
    callers and tests inject them so every branch runs on every host.
    """
    system = (platform.system() if system is None else system).lower()
    machine = (platform.machine() if machine is None else machine).lower()
    if system == "darwin":
        # mac-x64 is out of scope for the bundle (owner call); return its true tag
        # anyway so locate simply finds no artifact and the caller fails loudly,
        # rather than mislabelling an Intel Mac as mac-arm64 and extracting
        # binaries that cannot run.
        return "mac-arm64" if machine in {"arm64", "aarch64"} else "mac-x64"
    if system == "linux":
        return "linux-arm64" if machine in {"aarch64", "arm64"} else "linux-amd64"
    if system == "windows":
        if machine in {"amd64", "x86_64", "x64"}:
            return "windows-x64"
        raise RuntimeError(
            f"No engine or PostgreSQL bundle target for Windows/{machine!r}: "
            "only Windows x64 is supported (there is no GraalVM native-image "
            "target and no onnxruntime library for Windows on ARM)."
        )
    raise RuntimeError(
        f"No PostgreSQL bundle target for platform {system!r}/{machine!r}."
    )


def bundle_bin_dir(extract_root: Path) -> Path:
    """The ``bin/`` directory inside an extracted bundle tree."""
    return extract_root / "bundle" / "bin"


def _build_prefix_marker(extract_root: Path) -> Path:
    """The ``bundle/.build_prefix`` relocation-provenance marker."""
    return extract_root / "bundle" / _BUILD_PREFIX_MARKER


def is_bundle_extracted(extract_root: Path) -> bool:
    """True when *extract_root* holds a COMPLETE, marked bundle.

    Requires both the extraction marker AND all four required binaries, so a
    half-written tree (interrupted extract) is treated as not-extracted and is
    re-extracted rather than silently used.
    """
    marker = extract_root / _EXTRACT_MARKER
    return (
        marker.is_file()
        and PgBinaries.from_dir(bundle_bin_dir(extract_root)).all_present()
    )


_PG_VERSION_RE = re.compile(r"\)\s*(\d+)")
_VECTOR_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_PG_TOOL_VERSION_TIMEOUT_S = 15.0


def pg_background_control_files(extract_root: Path) -> tuple[Path, ...]:
    """Where the pg_background control file sits in an extracted bundle.

    The real layout puts it beside ``vector.control`` at ``bundle/share/postgresql/extension/``
    (PostgreSQL adds ``postgresql`` to the share directory when the prefix does not name it). A
    build that does not add it is covered by the second entry."""
    share = extract_root / "bundle" / "share"
    return (
        share / "postgresql" / "extension" / "pg_background.control",
        share / "extension" / "pg_background.control",
    )


def bundle_has_pg_background(extract_root: Path) -> bool:
    return any(p.is_file() for p in pg_background_control_files(extract_root))


def bundle_major(bin_dir: Path, *, platform: str | None = None) -> int | None:
    """The PostgreSQL major version the bundle at *bin_dir* reports
    (``pg_ctl --version``: ``pg_ctl (PostgreSQL) 17.5`` is 17), or ``None`` when it cannot
    be run or says nothing a version can be read from.

    The published bundles carry no RPATH, so the child gets the tree's own ``lib/`` on the
    loader path (:func:`~nexus.db.pg_provision._bundle_lib_env`); a bare call exits 127 on a
    minimal Linux base."""
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 - deferred, keeps this module's import light
    from nexus.db.pg_provision import _bundle_lib_env  # noqa: PLC0415 - deferred, as above

    pg_ctl = PgBinaries.from_dir(bin_dir, platform=platform).pg_ctl
    try:
        done = run_bounded(
            [str(pg_ctl), "--version"], timeout=_PG_TOOL_VERSION_TIMEOUT_S,
            env=_bundle_lib_env([str(pg_ctl)], None, platform=platform),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    match = _PG_VERSION_RE.search(done.stdout or "")
    return int(match.group(1)) if match else None


def cluster_major(config_dir: Path) -> int | None:
    """The PostgreSQL major version of the data directory under *config_dir*, from its
    ``PG_VERSION`` file, or ``None`` when there is no cluster. Authoritative and needs no
    binary: it is what the data directory was made by."""
    return _data_major(_cluster_data_dir(config_dir))


def _cluster_data_dir(config_dir: Path) -> Path:
    from nexus.db.pg_provision import CREDENTIALS_FILENAME, _read_credentials  # noqa: PLC0415 - deferred, as above

    pgdata = config_dir / "postgres"
    try:
        recorded = _read_credentials(config_dir / CREDENTIALS_FILENAME).get("PG_DATA", "")
        if recorded:
            pgdata = Path(recorded)
    except FileNotFoundError:
        pass
    except (OSError, UnicodeDecodeError) as exc:
        raise PgBundleSwapRefused(f"Cannot locate PG_DATA from {config_dir / CREDENTIALS_FILENAME}: {exc}") from exc
    return pgdata


def _data_major(pgdata: Path) -> int | None:
    marker = pgdata / "PG_VERSION"
    try:
        text = marker.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        if not marker.is_symlink() and not (pgdata / "global" / "pg_control").exists():
            return None
        raise PgBundleSwapRefused(f"Missing cluster marker {marker}.") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise PgBundleSwapRefused(f"Unreadable cluster marker {marker}: {exc}") from exc
    if not re.fullmatch(r"[1-9][0-9]{0,2}(?:\.[0-9]+)?", text):
        raise PgBundleSwapRefused(f"Invalid PostgreSQL version in {marker}.")
    return int(text.split(".", 1)[0])


def _check_archive_override(config_dir: Path) -> None:
    """An explicit archive may name the active package, never silently select another."""
    override = os.environ.get(BUNDLE_ENV, "").strip()
    if not override:
        return
    marker = bundle_extract_root(config_dir) / _EXTRACT_MARKER
    archive = Path(override)
    try:
        recorded = marker.read_text(encoding="utf-8")
        if recorded == _archive_identity(archive) or recorded == _legacy_archive_identity(archive):
            return
    except (OSError, UnicodeDecodeError) as exc:
        raise PgBundleSwapRefused(f"Cannot verify {BUNDLE_ENV} against the retained PostgreSQL 17: {exc}") from exc
    raise PgBundleSwapRefused(f"{BUNDLE_ENV} conflicts with the retained PostgreSQL 17 package. Fix or unset it.")


def check_pg17_override(config_dir: Path, pgdata: Path | None = None) -> None:
    """A managed cluster is pinned to its own tree, including the pgvector package.

    An external-only installation has no managed artifacts and can still use
    NEXUS_PG_BIN. A symlink to the selected directory also names the same tree.
    """
    override = os.environ.get("NEXUS_PG_BIN", "").strip()
    if not override:
        return
    if pgdata is None:
        pgdata = _cluster_data_dir(config_dir)
    if _data_major(pgdata) != 17:
        return
    from nexus.daemon.binary_install import _PG_SIDECAR_NAME, pg_bundle_dest  # noqa: PLC0415 - deferred import

    root = bundle_extract_root(config_dir)
    archive = pg_bundle_dest(config_dir)
    if not (root.exists() or archive.exists() or (archive.parent / _PG_SIDECAR_NAME).exists()):
        # Missing managed files alone cannot establish an external installation.
        # PostgreSQL writes the executable before its double-quoted arguments.
        opts = pgdata / "postmaster.opts"
        try:
            executable = opts.read_text(encoding="utf-8").strip().partition(' "')[0]
            prior = Path(executable.removeprefix('"').removesuffix('"'))
            if (prior.is_absolute() and prior.name.lower() in {"postgres", "postgres.exe"}
                    and prior.parent.resolve() == Path(override).resolve()
                    and not prior.parent.resolve().is_relative_to(root.resolve())):
                return
        except (OSError, UnicodeError, ValueError):
            pass
        raise PgBundleSwapRefused(
            f"Cannot confirm NEXUS_PG_BIN as the previous PostgreSQL 17 server from {opts}. "
            "Restore the original PostgreSQL and pgvector package before starting."
        )
    if is_bundle_extracted(root) and Path(override).resolve() == bundle_bin_dir(root).resolve():
        return
    raise PgBundleSwapRefused(
        f"NEXUS_PG_BIN conflicts with the retained PostgreSQL 17 and pgvector package at {root}. "
        "Unset it or restore the original managed bundle."
    )


def retained_pg17(config_dir: Path) -> Path | None:
    """The existing PG17 pair that ``nx init`` (:func:`ensure_pg_bundle`) keeps instead of extracting an archive.

    A tree without pg_background is not kept: it takes the archive found, under the swap guard. The refresh paths
    (``nx upgrade``, ``install-binary``) keep the same pair unless a newer PostgreSQL 17 bundle replaces it
    (``nexus.daemon.pg_bundle_refresh.kept_pg17``).
    """
    if cluster_major(config_dir) != 17:
        return None
    override = os.environ.get("NEXUS_PG_BIN", "").strip()
    if override:
        check_pg17_override(config_dir)
        bins = Path(override)
    else:
        bins = extracted_bin_dir(config_dir)
        if bins is None or not bundle_has_pg_background(bundle_extract_root(config_dir)):
            return None
    if not PgBinaries.from_dir(bins).all_present() or bundle_major(bins) != 17:
        return None
    _check_archive_override(config_dir)
    return bins


def upgrade_source_pg17(config_dir: Path) -> Path | None:
    """The binaries of a complete PostgreSQL 17 tree extracted beside an older data directory, else ``None``.

    ``nx daemon service pg-upgrade`` moves the data directory with them, and no swap may replace the tree (a swap moves
    no data), so nothing is downloaded for it, with or without pg_background."""
    major = cluster_major(config_dir)
    root = bundle_extract_root(config_dir)
    if major is None or major >= 17 or not is_bundle_extracted(root):
        return None
    bins = bundle_bin_dir(root)
    return bins if bundle_major(bins) == 17 else None


def override_held_pg17(config_dir: Path) -> Path | None:
    """The PostgreSQL 17 binaries an operator's override holds, which a refresh leaves alone; ``None`` when the refresh
    may replace the managed tree (nexus-lyfv5). Raises ``PgBundleSwapRefused`` on a conflicting override.

    ``NEXUS_PG_BUNDLE`` naming the extracted tree's archive holds it: replacing the tree would make that override
    conflict at the next start. With no extracted tree it is the recovery input, and the swap guard judges it. A
    ``NEXUS_PG_BIN`` outside the managed tree that :func:`check_pg17_override` accepts holds it too."""
    if cluster_major(config_dir) != 17:
        return None
    managed = bundle_bin_dir(bundle_extract_root(config_dir))
    bin_override = os.environ.get("NEXUS_PG_BIN", "").strip()
    if bin_override:
        check_pg17_override(config_dir)
    if os.environ.get(BUNDLE_ENV, "").strip() and is_bundle_extracted(bundle_extract_root(config_dir)):
        _check_archive_override(config_dir)
        return Path(bin_override) if bin_override else managed
    if bin_override and Path(bin_override).resolve() != managed.resolve():
        return Path(bin_override)
    return None


def binaries_for_start(config_dir: Path, pgdata: Path) -> PgBinaries:
    """Validate the selected binaries against the actual data path before changing its config."""
    from nexus.db.pg_provision import discover_pg_binaries, refuse_cluster_below_floor  # noqa: PLC0415 - deferred import

    refuse_cluster_below_floor(pgdata, config_dir)
    version = _data_major(pgdata)
    if version is None:
        return discover_pg_binaries()
    if version == 17 and is_bundle_extracted(bundle_extract_root(config_dir)):
        _check_archive_override(config_dir)
    bins = discover_pg_binaries(config_dir)
    major = bundle_major(bins.bin_dir)
    if major is None or version != major:
        raise PgBundleMajorChangeError(
            f"The data directory {pgdata} is PostgreSQL {version}, but {bins.bin_dir} "
            f"{'reports no version' if major is None else 'is PostgreSQL ' + str(major)}. "
            "Restore matching PostgreSQL binaries or correct NEXUS_PG_BIN before starting."
        )
    check_pg17_override(config_dir, pgdata)
    return bins


def _vector_default(root: Path) -> str | None:
    """Read the package version without starting a backend or changing the extension."""
    for background in pg_background_control_files(root):
        control = background.with_name("vector.control")
        if control.is_file():
            try:
                text = control.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise PgBundleSwapRefused(f"Cannot read {control}: {exc}") from exc
            match = re.search(r"(?m)^\s*default_version\s*=\s*'([^']+)'", text)
            return match.group(1) if match else None
    return None


def _keeps_vector_line(installed: str | None, incoming: str | None) -> bool:
    """True when *incoming* is the installed pgvector version, or a newer patch of its major.minor.

    A newer patch is the ordinary forward refresh (0.8.2 to 0.8.7, nexus-lyfv5). Another line (0.8 to 1.0 is
    RDR-272's separate, fenced extension upgrade), an older patch or a version that cannot be read is not.

    A newer patch is safe because pgvector's 0.8.x upgrade scripts (``vector--0.8.x--0.8.y.sql``) add no SQL objects,
    only COMMENTs, so a catalog left at the older version declares the same objects as the newer one. That is a fact
    about the 0.8 line: admitting a change of line later needs its own check of that line's scripts."""
    if installed is None or incoming is None:
        return False
    if installed == incoming:
        return True
    old, new = (_VECTOR_VERSION_RE.fullmatch(v) for v in (installed, incoming))
    return bool(old and new) and old.group(1, 2) == new.group(1, 2) and int(new.group(3)) > int(old.group(3))


def _require_recovery_identity(root: Path, identity: str) -> None:
    """Require surviving recovery evidence and agreement with every available digest."""
    from nexus.daemon.binary_install import _PG_SIDECAR_NAME, pg_bundle_dest  # noqa: PLC0415 - deferred import

    archive = pg_bundle_dest(root.parent)
    receipt = archive.parent / _PG_SIDECAR_NAME
    marker = root / _EXTRACT_MARKER
    evidence: set[str] = set()
    problem = "Restore the original PostgreSQL 17 and pgvector package with matching recovery evidence."
    try:
        if archive.is_file():
            evidence.add(_archive_identity(archive))
        if receipt.is_file():
            meta = json.loads(receipt.read_text(encoding="utf-8"))
            if meta.get("asset") != archive.name:
                raise PgBundleSwapRefused(problem)
            evidence.add(f"sha256={meta.get('sha256')}\n")
        if marker.is_file():
            recorded = marker.read_text(encoding="utf-8")
            if recorded.startswith("sha256="):
                evidence.add(recorded)
    except (OSError, ValueError, AttributeError) as exc:
        raise PgBundleSwapRefused(problem) from exc
    if evidence != {identity}:
        raise PgBundleSwapRefused(problem)


def _refuse_unsafe_swap(old_root: Path, new_root: Path, identity: str) -> None:
    """Raise a :class:`PgBundleSwapRefused` when swapping the tree at *old_root* for the staged
    *new_root* could strand the install.

    Major version: the reference is the data directory's ``PG_VERSION`` (authoritative, needs no
    binary); without a cluster, the tree in service. The staged tree's major is read with its own
    libraries. A staged major that cannot be read while a reference exists is refused: it is not
    provably the same major. With no reference at all there is nothing to strand. The one change of major let through is
    a PostgreSQL 17 tree beside an older data directory with no extracted tree: nothing can serve that directory (the
    engine refuses it), and ``nx daemon service pg-upgrade`` needs these binaries to move it.

    pgvector: on PostgreSQL 17 an extracted tree takes the same version or a newer patch of its line
    (:func:`_keeps_vector_line`); a lost tree takes only the exact recorded archive.

    Downgrade: a bundle that has pg_background is never swapped for one that lacks it."""
    reference = cluster_major(old_root.parent)
    source = "the data directory"
    if reference is None:
        reference, source = bundle_major(bundle_bin_dir(old_root)), "the bundle in service"
    if reference is not None:
        new = bundle_major(bundle_bin_dir(new_root))
        for_pg_upgrade = reference < 17 and new == 17 and not is_bundle_extracted(old_root)
        if new != reference and not for_pg_upgrade:
            _log.warning(
                "pg_bundle_major_change_refused", extract_root=str(old_root), reference=reference, incoming=new,
            )
            raise PgBundleMajorChangeError(
                f"{source} is PostgreSQL {reference} and the incoming PostgreSQL bundle "
                f"{'reports no version' if new is None else 'is PostgreSQL ' + str(new)}: not swapped. "
                "A data directory belongs to the major version that made it, and a bundle swap moves no "
                "data, so a major change needs pg_upgrade or a dump and restore first."
            )
    if reference == 17 and not is_bundle_extracted(old_root):
        _require_recovery_identity(old_root, identity)
    if reference == 17 and is_bundle_extracted(old_root):
        existing, incoming = _vector_default(old_root), _vector_default(new_root)
        if not _keeps_vector_line(existing, incoming):
            raise PgBundleSwapRefused(
                "A PostgreSQL 17 bundle swap keeps pgvector on its installed release line (same major.minor, no older "
                f"patch): installed {existing or 'unreadable'}, incoming {incoming or 'unreadable'}. "
                "Restore the matching package before applying a separate extension upgrade."
            )
    if bundle_has_pg_background(old_root) and not bundle_has_pg_background(new_root):
        _log.warning("pg_bundle_downgrade_refused", extract_root=str(old_root))
        raise PgBundleDowngradeError(
            "the PostgreSQL bundle in service has pg_background and the incoming one does not: not swapped. "
            "Data moves need it, so the incoming bundle is older than the one installed."
        )


def _default_search_dirs() -> list[Path]:
    """Conventional locations for the ship-alongside ``.txz`` (best-effort).

    The distribution launcher should set ``NEXUS_PG_BUNDLE`` explicitly; this is
    the fallback for an archive sitting next to the running executable.
    """
    return [Path(sys.executable).resolve().parent]


def locate_bundle_archive(*, search_dirs: list[Path] | None = None) -> Path | None:
    """Find the PG bundle ``.txz`` for this platform.

    Resolution order:

    1. ``NEXUS_PG_BUNDLE`` — an explicit archive path. Set-but-missing is a loud
       error (a misconfigured override must never silently fall through to a
       different bundle).
    2. ``nexus-pg-<platform-tag>.txz`` in *search_dirs* (default: the directory of
       the running executable).

    Returns ``None`` when no bundle is found. THE CALLER DOES NOT FALL BACK TO
    A HOST POSTGRESQL — there is no such leg anywhere in nexus. This docstring
    said there was until 2026-09-22, describing behaviour deleted at GH #1381 /
    nexus-yv5m4; see :func:`nexus.db.pg_provision.discover_pg_binaries`, whose
    search order is exhaustive at two entries and whose :data:`_NO_HOST_FALLBACK`
    is pinned by ``tests/db/test_no_host_pg_fallback.py``.

    What a ``None`` actually reaches depends on the caller. ``nx init``
    (:mod:`nexus.commands.init`) passes its OWN ``search_dirs`` of
    ``<config_dir>/service/`` and, on a miss, DOWNLOADS the signed bundle from
    the pinned engine tag. :func:`nexus.db.pg_provision.discover_pg_binaries`
    raises :class:`~nexus.db.pg_provision.PgBinaryNotFoundError` naming how to
    obtain the bundle. Neither silently substitutes anything.

    The correction is spelled out rather than deleted because the deleted text
    was ACTIONABLE, not merely wrong: it manufactured a hazard that does not
    exist and implied a remedy for it. A WSL2 appliance (RDR-218, nexus-ijue9.1)
    was designed around that phantom fallback and a bead was nearly filed for
    it. Wrong-and-inert text blocks a reader until they test the premise;
    wrong-and-actionable text does not block them at all — they build what it
    told them to, and it surfaces when that ships.
    """
    env = os.environ.get(BUNDLE_ENV, "").strip()
    if env:
        archive = Path(env)
        if not archive.is_file():
            raise FileNotFoundError(
                f"{BUNDLE_ENV} is set to '{env}' but no such file exists. "
                f"Fix or unset {BUNDLE_ENV}."
            )
        return archive

    name = f"nexus-pg-{current_platform_tag()}.txz"
    for d in search_dirs if search_dirs is not None else _default_search_dirs():
        candidate = Path(d) / name
        if candidate.is_file():
            return candidate
    return None


def _archive_identity(archive: Path) -> str:
    """Identity of *archive* for the extraction marker: its content, not its file.

    ``sha256=<hex>`` of the archive's bytes (nexus-86aaz). The marker used to
    record name, size and mtime (nexus-xzop6), which says "the file was touched",
    not "the bytes changed": ``install-binary`` places the archive by a fresh
    copy, so an identical bundle read as a different one and was swapped in, with
    the stack stopped, on every run. A digest of the file itself answers the
    question the marker exists for and costs one pass over the file (SHA-256 runs
    at memory speed, a fraction of a second for a bundle), the same bytes
    ``binary_install`` verified against the published ``.sha256`` at download time
    and records in ``nexus-pg.meta.json``.
    """
    sha = hashlib.sha256()
    with archive.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            sha.update(block)
    return f"sha256={sha.hexdigest()}\n"


def _legacy_archive_identity(archive: Path) -> str:
    """The marker text releases through nexus-xzop6 wrote for *archive*: source
    path, name, size and mtime. Used only to recognise such a marker (see
    :func:`extract_bundle`), never written."""
    stat = archive.stat()
    return f"source={archive}\nname={archive.name}\nsize={stat.st_size}\nmtime_ns={stat.st_mtime_ns}\n"


def extract_bundle(
    archive: Path,
    extract_root: Path,
    *,
    quiesce: AbstractContextManager[object] | None = None,
    platform: str | None = None,
    on_in_place: Callable[[], object] | None = None,
) -> Path:
    """Idempotently extract *archive* to *extract_root*; return the ``bin/`` dir.

    *on_in_place* is called once the tree made from *archive* is the one to keep: at once
    when nothing is swapped, and after a swap only when PostgreSQL has started on the new
    tree (nexus-lyfv5). Until then the displaced tree stays at ``<root>.replaced``, and a
    server that does not start gets it back
    (:class:`~nexus.daemon.replace_quiesce.PgSwap`). A run that ended before that
    (:func:`swap_is_unproven`) is proven now, by this call, not taken as in place.

    A complete prior extraction of THE SAME archive is a no-op — the existing
    tree is preserved, so a user-modified or already-provisioned bundle is never
    clobbered on re-run. "The same" is the same bytes (a SHA-256 of the archive
    recorded in the marker), not the same file: a copy of an identical archive made
    later is a repeat, and swaps nothing. A marker an earlier release wrote (name,
    size, mtime) is adopted in place when the archive on disk still matches it, and
    otherwise counts as a different archive once. A bad archive (incomplete tree) raises ``RuntimeError``
    and leaves no marker.

    Being handed a DIFFERENT archive re-extracts (nexus-xzop6). The marker
    used to record ``source=`` and nothing ever read it, so any complete prior
    tree satisfied the check and a new bundle was silently ignored — the old
    binaries stayed and ``pg_bundle_already_extracted`` was logged. That was
    latent only because ``PG_VERSION`` has been 17.5 for the whole shipped
    history; the first bump would have left every existing install running the
    old PostgreSQL with no signal.

    NOTE the half this does NOT solve: a data directory initialised by PG N
    cannot be started by PG N+1 binaries. Swapping the binaries under an
    existing cluster surfaces as a loud PostgreSQL startup refusal, not
    silent corruption, but a real major bump additionally needs pg_upgrade or
    dump/restore. That is RDR-scale and deliberately out of scope here, so a swap
    across a major version is refused before anything is stopped
    (:class:`PgBundleMajorChangeError`, nexus-f3yqd.2.23).

    Every platform (RDR-224, nexus-f9bgu.20 for Windows, where a running
    ``postgres.exe`` keeps its bundle directory from being renamed; macOS and
    Linux nexus-86aaz, where the running postmaster would go on serving the old
    binaries): the swap below runs inside
    :func:`nexus.daemon.replace_quiesce.quiesced` with ``replacing="pg_bundle"``:
    the storage service and the PostgreSQL cluster are stopped, the two renames
    run (each retried when a scan holds the tree), the marker is written, and
    PostgreSQL and the service are started again. Only a swap that happens
    stops anything: the extraction into the staging tree, which is the slow
    part, runs before the stop, and a first extraction or a repeat of the
    extracted archive stops nothing. *quiesce* replaces that context manager (a
    caller that makes other replacements in the same run passes the guard of a
    :class:`~nexus.daemon.replace_quiesce.SharedQuiesce`, so the stack is stopped
    and started once for all of them) and *platform* (default ``sys.platform``)
    decides the retry; both are test seams.

    Refused while a major-version upgrade is unfinished (:func:`_start_fence`), and the
    tree changes hands only under the fence. An upgrade that is admitted and not finalized
    takes only the archive it admitted (:class:`PgBundleFrozenError`).
    """
    _refuse_if_fenced(extract_root)  # before anything is touched, also when nothing would change
    bin_dir = bundle_bin_dir(extract_root)
    marker = extract_root / _EXTRACT_MARKER
    identity = _archive_identity(archive)
    in_place = on_in_place if on_in_place is not None else (lambda: None)
    if is_bundle_extracted(extract_root):
        recorded = marker.read_text(encoding="utf-8") if marker.is_file() else ""
        if recorded == identity:
            if swap_is_unproven(extract_root):
                settle_unproven_swap(extract_root, quiesce=quiesce, platform=platform, on_in_place=in_place)
                return bin_dir
            _log.debug("pg_bundle_already_extracted", extract_root=str(extract_root))
            in_place()
            return bin_dir
        if recorded and recorded == _legacy_archive_identity(archive):
            # A marker from before this change names the file by name, size and
            # mtime. The file on disk is still exactly the one that produced the
            # tree (nothing has touched it since), so its content is the extracted
            # content: adopt the new marker format in place. No swap, nothing is
            # stopped, so an unchanged archive on an existing install costs
            # nothing the first time it is seen either.
            _write_marker(extract_root, identity)
            _log.info("pg_bundle_marker_adopted", extract_root=str(extract_root))
            in_place()
            return bin_dir
        # A pre-xzop6 marker carries only "source=..." and cannot be compared, and
        # a legacy marker whose file has since been rewritten (same name, new mtime)
        # no longer proves anything; treat both as a mismatch and re-extract once
        # to adopt the new format.
        _refuse_bundle_change(extract_root, archive)  # before anything is staged
        _log.warning(
            "pg_bundle_archive_changed_reextracting",
            extract_root=str(extract_root),
            archive=str(archive),
            had_identity=bool(recorded and ("size=" in recorded or "sha256=" in recorded)),
            note=(
                "extracting a different PG bundle over an existing tree; if this "
                "is a major-version change, an existing data directory will need "
                "pg_upgrade or dump/restore before the new binaries can start it"
            ),
        )
        # NOT rmtree(extract_root) here. The existing tree is KNOWN-GOOD and
        # the replacement is not proven yet; deleting first means any failure
        # below (truncated archive, disk full, permission error) leaves the
        # install with NO PostgreSQL at all. That is not a rare edge either —
        # every pre-xzop6 install carries the old marker format, so the whole
        # existing fleet takes this branch once on first upgrade, with a
        # byte-identical archive. Extract to a staging tree, prove it, then
        # swap.
        staging = _stage(archive, extract_root, identity)

        # Swap: move the old tree aside (fast rename) and move the proven tree
        # into place. The old one is dropped only when a server has started on
        # the new one (nexus-lyfv5). If the second rename fails the
        # backup is restored, so the window where neither exists is a single
        # rename wide and is recoverable. The tree is first freed
        # of the running PostgreSQL. The marker is already in the staged tree
        # (written last, after the tree was proven), so the swap carries it and
        # a failure writing one can never leave a tree without it; the start
        # finds the binaries through the marker.
        backup = _replaced_dir(extract_root)
        # A tree nothing has proven is thrown away, not kept: the one it displaced is still the one to fall back on.
        superseded = swap_is_unproven(extract_root) and backup.is_dir()
        aside = _failed_dir(extract_root) if superseded else backup
        shutil.rmtree(aside, ignore_errors=True)
        guard = quiesce if quiesce is not None else _bundle_quiesce(
            extract_root.parent, platform=platform,
        )
        # Only an existing cluster can show that the new tree starts.
        cluster = cluster_major(extract_root.parent) is not None
        try:
            # The fence is let go before the guard's exit starts the service, which needs the lock.
            with guard as state, _start_fence(extract_root, archive):
                (staging / _UNPROVEN_FLAG).write_text("", encoding="utf-8")  # travels with the rename
                replace_with_retry(extract_root, aside, platform=platform)
                try:
                    replace_with_retry(staging, extract_root, platform=platform)
                except Exception:
                    replace_with_retry(aside, extract_root, platform=platform)
                    raise
                if superseded:
                    shutil.rmtree(aside, ignore_errors=True)
                _hand_over_swap(state if cluster else None, extract_root, backup, in_place, platform)
        except BaseException:
            # Refused before the swap, or failed in it with the old tree put
            # back: the staged tree is hundreds of megabytes nobody will use,
            # and the next call stages afresh anyway.
            shutil.rmtree(staging, ignore_errors=True)
            raise
    elif cluster_major(extract_root.parent) is not None:
        # A lost extraction cache does not make the cluster a fresh install.
        _refuse_bundle_change(extract_root, archive)
        staging = _stage(archive, extract_root, identity)
        try:
            with _start_fence(extract_root, archive):
                if extract_root.exists():
                    shutil.rmtree(extract_root)
                replace_with_retry(staging, extract_root, platform=platform)
                in_place()
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)  # refused at the lock, as on the swap path
            raise
    else:
        # Nothing usable is present, so extracting in place risks nothing.
        with _start_fence(extract_root, archive):
            _extract_and_validate(archive, extract_root)
            _write_marker(extract_root, identity)
            in_place()

    _log.info("pg_bundle_extracted", bin_dir=str(bin_dir))
    return bin_dir


def _start_fence(extract_root: Path, archive: Path | None = None) -> AbstractContextManager[None]:
    """The upgrade fence around a change of the tree at *extract_root*, to the one made from *archive*
    (nexus-3rc7t.9)."""
    from nexus.db.pg_upgrade.start_fence import pg_bundle_change  # noqa: PLC0415 - deferred: it imports this module

    return pg_bundle_change(extract_root.parent, archive=archive)


def _refuse_bundle_change(extract_root: Path, archive: Path | None = None) -> None:
    from nexus.db.pg_upgrade.start_fence import refuse_bundle_change  # noqa: PLC0415 - deferred, as above

    refuse_bundle_change(extract_root.parent, archive)


def _refuse_if_fenced(extract_root: Path) -> None:
    from nexus.db.pg_upgrade.start_fence import refuse_if_fenced  # noqa: PLC0415 - deferred, as above

    refuse_if_fenced(extract_root.parent)


def _replaced_dir(extract_root: Path) -> Path:
    return extract_root.parent / (extract_root.name + ".replaced")


def _failed_dir(extract_root: Path) -> Path:
    return extract_root.parent / (extract_root.name + ".failed")


def _recorded_identity(tree: Path) -> str | None:
    """The extraction marker of *tree*, or ``None`` when it cannot be read."""
    try:
        return (tree / _EXTRACT_MARKER).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def swap_is_unproven(extract_root: Path) -> bool:
    """True while the tree at *extract_root* was swapped in and nothing has started on it: the run ended between the
    two, or the old tree could not be put back."""
    return (extract_root / _UNPROVEN_FLAG).is_file()


def settle_unproven_swap(
    extract_root: Path,
    *,
    quiesce: AbstractContextManager[object] | None = None,
    platform: str | None = None,
    on_in_place: Callable[[], object] | None = None,
) -> None:
    """Stop the stack and give an unproven tree (:func:`swap_is_unproven`) the proof its swap owed it: it is kept when
    PostgreSQL starts on it, and the displaced one is put back when it does not."""
    _refuse_bundle_change(extract_root)  # before anything is stopped
    guard = quiesce if quiesce is not None else _bundle_quiesce(extract_root.parent, platform=platform)
    cluster = cluster_major(extract_root.parent) is not None
    _log.info("pg_bundle_unproven_swap_settling", extract_root=str(extract_root))
    with guard as state, _start_fence(extract_root):
        _hand_over_swap(
            state if cluster else None, extract_root, _replaced_dir(extract_root),
            on_in_place if on_in_place is not None else (lambda: None), platform,
        )


def _hand_over_swap(
    state: object, extract_root: Path, backup: Path, in_place: Callable[[], object], platform: str | None,
) -> None:
    """Give the quiesce that made room for a swap the two ways to end it. With no quiesce that restarts a server
    (*state* is not a ``QuiesceState``) the swap is kept at once."""
    from nexus.daemon.pg_bundle_refresh import set_aside_unproven_pair  # noqa: PLC0415 - deferred, as below
    from nexus.daemon.replace_quiesce import PgSwap, QuiesceState  # noqa: PLC0415 - deferred: the daemon package imports this module

    def keep() -> None:
        try:
            (extract_root / _UNPROVEN_FLAG).unlink(missing_ok=True)
        except OSError as exc:
            # It stays unproven, so the next run proves it again: that run needs the previous tree to put back, and
            # the recovery pair still to be the previous one.
            _log.warning("pg_bundle_unproven_flag_kept", extract_root=str(extract_root), error=str(exc))
            return
        # False: what belongs to the new tree could not be saved. The previous tree then stays, so the run that does
        # save it can still ask which archive that tree was made from (nexus-lyfv5).
        if in_place() is not False:
            shutil.rmtree(backup, ignore_errors=True)

    def restore() -> None:
        if not backup.is_dir():  # before the tree in place is moved: with no previous one it is all there is
            raise RuntimeError(f"there is no previous bundle at {backup}")
        rejected, fallback = _recorded_identity(extract_root), _recorded_identity(backup)  # both before they move
        failed = _failed_dir(extract_root)
        shutil.rmtree(failed, ignore_errors=True)
        replace_with_retry(extract_root, failed, platform=platform)
        replace_with_retry(backup, extract_root, platform=platform)
        shutil.rmtree(failed, ignore_errors=True)
        set_aside_unproven_pair(extract_root.parent, rejected, fallback)

    def previous_archive_in_service() -> bool | None:
        """Whether the recovery archive in ``service/`` is the one the previous tree was made from. ``None`` when its
        marker cannot tell: a legacy marker names a file's size and time, not its bytes."""
        from nexus.daemon.binary_install import pg_bundle_dest  # noqa: PLC0415 - deferred import

        recorded = _recorded_identity(backup)
        archive = pg_bundle_dest(extract_root.parent)
        try:
            if recorded in (_archive_identity(archive), _legacy_archive_identity(archive)):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return None
        return False if recorded is not None and recorded.startswith("sha256=") else None

    if isinstance(state, QuiesceState):
        state.pg_swap = PgSwap(keep, restore, previous_archive_in_service)
    else:
        keep()


def staging_dir(extract_root: Path) -> Path:
    """Where a different archive is staged before it replaces *extract_root*."""
    return extract_root.parent / (extract_root.name + ".incoming")


def _stage(archive: Path, extract_root: Path, identity: str) -> Path:
    """The staged tree for *archive*, proven and marked: extracted and validated unless a
    complete one for the same bytes is already there (:func:`prestage_bundle`), then checked
    against the swap guards. A refused or failed stage leaves no staging tree behind."""
    staging = staging_dir(extract_root)
    marker = staging / _EXTRACT_MARKER
    try:
        if not (marker.is_file() and marker.read_text(encoding="utf-8") == identity):
            shutil.rmtree(staging, ignore_errors=True)
            _extract_and_validate(archive, staging)
        _refuse_unsafe_swap(extract_root, staging, identity)  # before anything is stopped
        _write_marker(staging, identity)  # last: the marker says the tree was proven
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return staging


def prestage_bundle(archive: Path, extract_root: Path) -> bool:
    """Do the slow part of a swap now, with nothing stopped: extract, validate, guard and mark
    the staged tree. True when :func:`extract_bundle` of *archive* would swap (a complete tree
    of different bytes is in place) and its staged tree is ready; False when it would not
    (nothing extracted yet, or the same bytes). Raises what the swap guards raise
    (:class:`PgBundleSwapRefused`) and what extraction raises."""
    if not is_bundle_extracted(extract_root):
        if cluster_major(extract_root.parent) is not None:
            _stage(archive, extract_root, _archive_identity(archive))
        return False
    marker = extract_root / _EXTRACT_MARKER
    recorded = marker.read_text(encoding="utf-8") if marker.is_file() else ""
    if recorded == _archive_identity(archive) or (recorded and recorded == _legacy_archive_identity(archive)):
        return False
    _stage(archive, extract_root, _archive_identity(archive))
    return True


def discard_staging(extract_root: Path) -> None:
    """Remove a staged tree nobody will swap in (a run that failed after staging)."""
    shutil.rmtree(staging_dir(extract_root), ignore_errors=True)


def _write_marker(extract_root: Path, identity: str) -> None:
    """Atomic marker: write to a temp file then rename, so a kill mid-write never
    leaves a truncated marker that a re-run would trust."""
    tmp = extract_root / (_EXTRACT_MARKER + ".tmp")
    tmp.write_text(identity, encoding="utf-8")
    tmp.replace(extract_root / _EXTRACT_MARKER)


def _bundle_quiesce(
    config_dir: Path, *, platform: str | None,
) -> AbstractContextManager[object]:
    """The default stop-replace-restart guard for the extracted bundle tree."""
    from nexus.daemon.replace_quiesce import quiesced  # noqa: PLC0415 - deferred: the daemon package imports this module

    return quiesced(config_dir, replacing="pg_bundle", platform=platform)


def _extract_and_validate(archive: Path, dest: Path) -> None:
    """Extract *archive* into *dest* and prove the tree is a genuine bundle.

    On ANY failure *dest* is removed and the error propagates, so a caller
    either gets a complete bundle at *dest* or nothing there at all — which is
    what lets the replace path above stage a candidate without risking the
    tree already in service.
    """
    dest.mkdir(parents=True, exist_ok=True)
    # Windows: an explicit, inheritable user ACE BEFORE the tree is written.
    # Under a 0o700 config dir an elevated extraction otherwise lands files
    # postgres cannot read under its restricted token (initdb dies 0xC0000135).
    # A no-op on POSIX. See grant_user_tree_access.
    grant_user_tree_access(dest)
    _log.info("pg_bundle_extracting", archive=str(archive), extract_root=str(dest))
    try:
        with tarfile.open(archive, "r:xz") as tf:
            # filter="data" (3.12+) blocks path traversal / unsafe members.
            tf.extractall(dest, filter="data")
    except Exception:
        # Corrupt archive / disk-full / permission error mid-extract leaves a
        # partial tree. Remove it so a retry starts clean and a half-written tree
        # is never mistaken for a usable bundle (no marker is written).
        shutil.rmtree(dest, ignore_errors=True)
        raise

    bin_dir = bundle_bin_dir(dest)
    if not PgBinaries.from_dir(bin_dir).all_present():
        present = [p.name for p in bin_dir.glob("*")] if bin_dir.is_dir() else []
        shutil.rmtree(dest, ignore_errors=True)
        raise RuntimeError(
            f"PG bundle '{archive}' extracted an incomplete tree: "
            f"missing one or more of initdb/pg_ctl/psql/createdb under "
            f"{bin_dir} (found: {present or 'none'})."
        )
    if not _build_prefix_marker(dest).is_file():
        shutil.rmtree(dest, ignore_errors=True)
        raise RuntimeError(
            f"PG bundle '{archive}' is missing its '{_BUILD_PREFIX_MARKER}' "
            "relocation marker — not a genuine nexus PG bundle "
            "(the bundle build stamps it at bundle/.build_prefix)."
        )


def bundle_extract_root(config_dir: Path) -> Path:
    """Where the bundle is extracted under *config_dir* (``<config_dir>/pg-bundle``)."""
    return config_dir / _CACHE_SUBDIR


def extracted_bin_dir(config_dir: Path) -> Path | None:
    """Return the bundle ``bin/`` dir if a COMPLETE bundle is already extracted.

    Cheap, archive-free check of the stable cache location
    (``<config_dir>/pg-bundle``). Used by
    :func:`nexus.db.pg_provision.discover_pg_binaries` so EVERY consumer of PG
    binaries (init, the storage-service daemon's PG-restart path, ``_psql_bin``)
    finds the bundle on a local-distribution machine — not only the one-shot
    ``nx init`` process that performed the extraction. Returns ``None`` when no
    extracted bundle is present (host-PG / dev mode).
    """
    extract_root = config_dir / _CACHE_SUBDIR
    return bundle_bin_dir(extract_root) if is_bundle_extracted(extract_root) else None


def ensure_pg_bundle(
    config_dir: Path, *, search_dirs: list[Path] | None = None
) -> Path | None:
    """Locate + extract the ship-alongside PG bundle for first-run provisioning.

    Returns the extracted ``bin/`` directory (to be exported as ``NEXUS_PG_BIN``),
    or ``None`` when no bundle is present. A ``None`` does NOT mean host
    PostgreSQL is used — nexus never probes or adopts one (GH #1381 /
    nexus-yv5m4); see :func:`locate_bundle_archive` for what each caller does
    instead. Idempotent: a second call after a successful extract is a cheap
    no-op.
    """
    if retained := retained_pg17(config_dir):
        return retained
    archive = locate_bundle_archive(search_dirs=search_dirs)
    if archive is None:
        return None
    return extract_bundle(archive, config_dir / _CACHE_SUBDIR)
