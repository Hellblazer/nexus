# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stage the pinned PostgreSQL 19 bundle beside the live 17 tree, as ``pg-bundle.next`` (nexus-3rc7t.7).

The major-version migration runs ``pg_upgrade`` from the extracted tree to this one, so both exist at once. Nothing
here swaps, stops or starts the install, and nothing writes to the live tree, the data directory or the 17 recovery
pair (``service/nexus-pg-<arch>.txz`` and its sidecar): the download waits in ``service/pg19-pending/``.

``pg_bundle.prestage_bundle`` cannot do this: its swap guard refuses a 19 tree beside a 17 data directory, and that
guard stays for every bundle swap. The tree here gets the same extraction checks and its own: the tools and extensions
the migration needs, PostgreSQL 19, and a trial start. The extraction marker is written last, so a tree without one is
partial and is thrown away. A sound tree of other bytes is moved aside, to ``pg-bundle.next.replaced``, while the new
one is made: the caller puts it back (:func:`restore_replaced`) when it refuses its run, and removes it
(:func:`drop_replaced`) when nothing is left to refuse.

One caller at a time: the migration job holds the spawn lock while it stages.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from nexus.daemon.replace_guard import replace_with_retry
from nexus.db import pg_bundle

if TYPE_CHECKING:
    from nexus.daemon.binary_install import _SignatureChecker
    from nexus.daemon.pg_bundle_source import BundleSource

_log = structlog.get_logger(__name__)

TARGET_MAJOR: int = 19

_NEXT_DIR = "pg-bundle.next"
_REPLACED_DIR = "pg-bundle.next.replaced"
#: Under ``<config>/service/``: the verified 19 download. Not ``pg-pending/``, which a bundle swap owns.
_PENDING_DIR = "pg19-pending"
#: A download directory there is ``nx_stage_pg19_<pid of its process>-<random>``: the owner is named from the moment
#: the directory exists.
_STAGE_PREFIX = "nx_stage_pg19_"
_STAGE_OWNER_RE = re.compile(rf"{_STAGE_PREFIX}(\d+)-")
#: What the migration runs from the new tree beyond the four binaries every bundle is checked for.
_TOOLS = ("pg_upgrade", "vacuumdb", "pg_controldata")


@dataclass(frozen=True)
class StagedBundle:
    """A verified PostgreSQL 19 tree at *root*, made from *archive* (digest *sha256*, release *tag*). *reused* is
    true when the tree was already there for these bytes."""

    root: Path
    bin_dir: Path
    archive: Path
    tag: str
    sha256: str
    reused: bool


def next_bundle_root(config_dir: Path) -> Path:
    """Where the PostgreSQL 19 tree is staged, beside ``pg-bundle``."""
    return config_dir / _NEXT_DIR


def replaced_bundle_root(config_dir: Path) -> Path:
    """Where :func:`stage_next` moves a sound tree of other bytes while it makes another."""
    return config_dir / _REPLACED_DIR


def _check_staging_paths(config_dir: Path) -> None:
    """Staging precedes the job's prechecks. Check each parent before looking through it.

    An alias at pg19-pending can overwrite the 17 recovery pair. Either tree slot can send
    _discard's marker unlink into the live bundle, including during a later recovery.
    """
    service = config_dir / "service"
    for path in (config_dir, service, service / _PENDING_DIR, next_bundle_root(config_dir), replaced_bundle_root(config_dir)):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(mode) or path.is_junction():
            raise pg_bundle.PgBundleSwapRefused(
                f"PostgreSQL staging requires a directory at {path} and cannot follow a symlink or junction."
            )


def staged_is_from(config_dir: Path, tag: str | None) -> bool:
    """True when :func:`stage_next` for *tag* would keep the tree at :func:`next_bundle_root`: its marker records the
    digest of the download held for that release. Reads only; ``False`` when *tag* or anything cannot be read."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.daemon.pg_bundle_source import bundle_source, sidecar_is_from  # noqa: PLC0415 - deferred, as above

    if tag is None:
        return False
    try:
        _check_staging_paths(config_dir)
        source = bundle_source(config_dir, tag, target_major=TARGET_MAJOR)
        receipt = config_dir / "service" / _PENDING_DIR / binary_install._PG_SIDECAR_NAME  # noqa: SLF001
        meta = json.loads(receipt.read_text(encoding="utf-8"))
        identity = (next_bundle_root(config_dir) / pg_bundle._EXTRACT_MARKER).read_text(encoding="utf-8")  # noqa: SLF001
        return sidecar_is_from(meta, source) and identity == f"sha256={meta.get('sha256')}\n"
    except (OSError, ValueError, AttributeError, pg_bundle.PgBundleSwapRefused):
        return False


def restore_replaced(config_dir: Path) -> bool:
    """Put back the tree the last :func:`stage_next` moved aside, over the one it made. ``False`` when there is
    none: what a removal cut short left of one has lost its marker and is removed."""
    _check_staging_paths(config_dir)
    aside = replaced_bundle_root(config_dir)
    if not (aside / pg_bundle._EXTRACT_MARKER).is_file():  # noqa: SLF001
        _discard(aside)
        return False
    root = next_bundle_root(config_dir)
    _discard(root)
    replace_with_retry(aside, root, raise_original=True)
    return True


def drop_replaced(config_dir: Path) -> None:
    """Remove the tree the last :func:`stage_next` moved aside."""
    _check_staging_paths(config_dir)
    _discard(replaced_bundle_root(config_dir))


def stage_next(
    config_dir: Path,
    *,
    tag: str | None = None,
    installed_by: str = "",
    checker: _SignatureChecker | None = None,
    platform_tag: str | None = None,
) -> StagedBundle:
    """Leave a verified, trial-started PostgreSQL 19 tree of *tag* (default: the pinned tag) at
    :func:`next_bundle_root`.

    A second call for the same bytes changes nothing and downloads nothing. A partial tree, or one that no longer
    passes the checks, is discarded and made again. A sound tree of other bytes is moved aside while another is made.

    Raises ``PgBundleSwapRefused`` when an override is set, the tag has no PostgreSQL 19 bundle or the bundle is
    incomplete; ``BinaryVerificationError`` when the download fails the sha256 or signature gate; ``RuntimeError``
    when the trial start fails. A failure leaves the tree that was there, or none; a verified download is kept."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.daemon.pg_bundle_source import bundle_source  # noqa: PLC0415 - deferred, as above

    _refuse_overrides()
    _check_staging_paths(config_dir)
    tag = tag or binary_install.resolve_service_tag()
    if tag is None:
        raise pg_bundle.PgBundleSwapRefused(
            f"No engine release is pinned: name one with {binary_install.SERVICE_TAG_ENV}."
        )
    binary_install._validate_tag(tag)  # noqa: SLF001
    source = bundle_source(config_dir, tag, platform_tag, target_major=TARGET_MAJOR)
    archive, digest = _pending_archive(config_dir, source, checker=checker, installed_by=installed_by)
    identity = f"sha256={digest}\n"
    root = next_bundle_root(config_dir)
    staged = StagedBundle(root, pg_bundle.bundle_bin_dir(root), archive, tag, digest, reused=True)
    # A killed run can have left a tree aside: a proven tree in place wins over it, else it goes back.
    if pg_bundle.is_bundle_extracted(root):
        drop_replaced(config_dir)
    else:
        restore_replaced(config_dir)
    if _already_staged(root, identity):
        _log.debug("pg_bundle_next_already_staged", root=str(root), tag=tag)
        return staged

    if _sound(root):  # of other bytes: the same bytes were answered above
        replace_with_retry(root, replaced_bundle_root(config_dir), raise_original=True)
    else:
        _discard(root)
    try:
        pg_bundle._extract_and_validate(archive, root)  # noqa: SLF001 - the one extraction and genuineness check
        _require_complete(root, archive)
        _trial_start(config_dir, root)
        pg_bundle._write_marker(root, identity)  # noqa: SLF001 - last: the marker says the tree was proven
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        restore_replaced(config_dir)
        raise
    _log.info("pg_bundle_next_staged", root=str(root), tag=tag, sha256=digest[:12])
    return StagedBundle(root, staged.bin_dir, archive, tag, digest, reused=False)


def _refuse_overrides() -> None:
    """The migration moves the managed tree to the managed tree: an operator's binaries or archive is neither."""
    for name in ("NEXUS_PG_BIN", pg_bundle.BUNDLE_ENV):
        if os.environ.get(name, "").strip():
            raise pg_bundle.PgBundleSwapRefused(
                f"{name} is set. The PostgreSQL 19 migration uses only the installed and the pinned bundle: unset it."
            )


def _pending_archive(
    config_dir: Path, source: BundleSource, *, checker: _SignatureChecker | None, installed_by: str,
) -> tuple[Path, str]:
    """The verified archive of *source* under ``service/pg19-pending/`` and its digest. The one already there is used
    when its sidecar names *source* and its bytes still match; else it is fetched through the same two fail-closed
    gates and signing identity as ``install_pg_bundle``."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.daemon.pg_bundle_source import sidecar_is_from  # noqa: PLC0415 - deferred, as above

    pending = config_dir / "service" / _PENDING_DIR
    # The local name is this host's, whatever the release asset is called, as for the recovery pair.
    _sweep_stale_downloads(pending)
    dest = pending / source.asset
    receipt = pending / binary_install._PG_SIDECAR_NAME  # noqa: SLF001
    try:
        meta = json.loads(receipt.read_text(encoding="utf-8"))
        if sidecar_is_from(meta, source) and binary_install.compute_sha256(dest) == meta.get("sha256"):
            return dest, meta["sha256"]
    except (OSError, ValueError, AttributeError):
        pass  # missing or unreadable: fetch again

    pending.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=pending, prefix=f"{_STAGE_PREFIX}{os.getpid()}-") as td:
        asset, digest, url = binary_install._fetch_verified(source.tag, source.asset, Path(td), checker)  # noqa: SLF001
        replace_with_retry(asset, dest, raise_original=True)
    provenance = binary_install._provenance(source.tag, dest.name, digest, url, installed_by)  # noqa: SLF001
    binary_install._atomic_write_json(receipt, provenance)  # noqa: SLF001
    return dest, digest


def _sweep_stale_downloads(pending: Path) -> None:
    """Remove the download directories under *pending* that no running process owns: a killed run's own cleanup never
    ran. A pid since reused by another process keeps its directory until that one ends. A directory that cannot be
    removed is logged and left: it does not stop the staging."""
    from nexus.daemon.service_registry import pid_running  # noqa: PLC0415 - deferred, heavy import

    for left in pending.glob(f"{_STAGE_PREFIX}*"):
        owner = _STAGE_OWNER_RE.match(left.name)
        if owner is not None and pid_running(int(owner.group(1))):
            continue
        shutil.rmtree(left, ignore_errors=True)
        if left.exists():
            _log.warning("pg_bundle_next_stale_download_not_removed", path=str(left))
        else:
            _log.info("pg_bundle_next_stale_download_removed", path=str(left))


def _already_staged(root: Path, identity: str) -> bool:
    """True when *root* holds a proven tree of exactly these bytes that still has every part."""
    if not pg_bundle.is_bundle_extracted(root):
        return False
    try:
        if (root / pg_bundle._EXTRACT_MARKER).read_text(encoding="utf-8") != identity:  # noqa: SLF001
            return False
    except (OSError, UnicodeDecodeError):
        return False
    return _sound(root)


def _sound(root: Path) -> bool:
    """True when *root* holds a proven tree that still has every part and is PostgreSQL :data:`TARGET_MAJOR`."""
    return (
        pg_bundle.is_bundle_extracted(root)
        and not _missing_parts(root)
        and pg_bundle.bundle_major(pg_bundle.bundle_bin_dir(root)) == TARGET_MAJOR
    )


def _missing_parts(root: Path) -> list[str]:
    """What the tree at *root* lacks for the migration. pg_background is here because the swap guard that stops a
    bundle from dropping it does not run on this path; data moves need it."""
    bin_dir = pg_bundle.bundle_bin_dir(root)
    suffix = pg_bundle.PgBinaries.from_dir(bin_dir).pg_ctl.suffix
    missing = [name for name in _TOOLS if not (bin_dir / f"{name}{suffix}").is_file()]
    # The extension directory is the one the pg_background control file is looked for in.
    extension_dirs = [p.parent for p in pg_bundle.pg_background_control_files(root)]
    if not any((d / "amcheck.control").is_file() for d in extension_dirs):
        missing.append("amcheck")
    if not pg_bundle.bundle_has_pg_background(root):
        missing.append("pg_background")
    return missing


def _require_complete(root: Path, archive: Path) -> None:
    if missing := _missing_parts(root):
        raise pg_bundle.PgBundleSwapRefused(
            f"The PostgreSQL bundle {archive} lacks what the migration needs: {', '.join(missing)}."
        )
    major = pg_bundle.bundle_major(pg_bundle.bundle_bin_dir(root))
    if major != TARGET_MAJOR:
        raise pg_bundle.PgBundleSwapRefused(
            f"The bundle {archive} is not PostgreSQL {TARGET_MAJOR}: "
            f"{'it reports no version' if major is None else f'it is PostgreSQL {major}'}."
        )


def _trial_start(config_dir: Path, root: Path) -> None:
    """``initdb``, start and ``CREATE EXTENSION`` with the staged tree's own binaries on a throwaway cluster."""
    from nexus.daemon import pg_bundle_probe  # noqa: PLC0415 - deferred, heavy import

    pg_bundle_probe.probe_bundle(pg_bundle.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(root)), config_dir)


def _discard(root: Path) -> None:
    """Remove a staged tree. The marker goes first: a removal cut short must not leave a tree that reads as proven."""
    (root / pg_bundle._EXTRACT_MARKER).unlink(missing_ok=True)  # noqa: SLF001
    if root.exists():
        shutil.rmtree(root)
