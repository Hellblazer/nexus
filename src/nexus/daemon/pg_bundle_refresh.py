# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install the pinned PostgreSQL bundle and swap it in; the convergence leg that does it.

An install keeps the PG bundle it was first set up with: ``nx upgrade`` installed the engine
binary and never touched ``<config>/pg-bundle``. pg_background first shipped in the bundle at
engine-service-v0.1.190, so an install first set up before that reached a newer engine with a
bundle that lacks it, and every RDR-246 data move stayed blocked (nexus-f3yqd.2.23).

Two things live here:

* :func:`install_and_extract_pg_bundle`: download the bundle of a tag, verify and place the
  archive, then extract it under a stop of the stack. ``nx daemon service install-binary`` calls
  it; convergence calls its two halves (:func:`fetch_pg_bundle`, :func:`swap_in_pg_bundle`) so the
  download and the staging extraction finish before anything stops.
* the convergence leg, which runs when the box is local, runs an extracted bundle and either the
  engine changes (:func:`refresh_bundle_alongside_engine`) or the engine is already the pinned one and
  the bundle is behind (:func:`refresh_outdated_bundle`: it lacks pg_background, or a PostgreSQL 17
  install does not hold the bundle it takes). A failure leaves the old bundle in place and is
  reported, never raised.

Which release asset is taken is :func:`nexus.daemon.pg_bundle_source.bundle_source`'s answer, not always the asked
tag's default: for a tag of 1.0.0 or later a data directory of PostgreSQL 17 or older takes the PostgreSQL 17 variant
of ``PG17_SOURCE_TAG``. A PostgreSQL 17 install takes it with or without pg_background, unless :func:`kept_pg17` keeps
its tree (an override holds it, or its pgvector is on a newer line than the variant's). Below 1.0.0 a PostgreSQL 17 tree
with pg_background is kept. An older data directory takes the variant only while nothing is extracted: a 17 tree beside
it is kept for ``nx daemon service pg-upgrade``. On PostgreSQL 17 the swap keeps pgvector on its installed release line
(the same major.minor, no older patch).

The recovery pair (the archive and its sidecar under ``<config>/service/``) changes only once the tree on disk is the
new archive: until then the download waits in ``service/pg-pending/``, so a refresh that fails or is never applied
leaves the running package with its own receipt.

This is a binary swap. No user data is rewritten: a data directory made by PostgreSQL 17 starts
under any other 17 bundle, and :func:`nexus.db.pg_bundle.extract_bundle` refuses a swap across a
major version, or one that would drop pg_background, before anything is stopped.
"""
from __future__ import annotations

import errno
import json
import os
import shutil
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from nexus.daemon.pg_bundle_source import bundle_source, pg_upgrade_text, replacement_outlook, sidecar_is_from

if TYPE_CHECKING:
    from nexus.daemon.replace_quiesce import RestartAfterReplaceError

_log = structlog.get_logger(__name__)

#: ``(config_dir, tag)`` -> ``(why, refused)`` for the rest of this process. The finish pass can call
#: engine convergence twice in one invocation; a failed download or a refused swap is not repeated
#: (the same rule as ``upgrade_finish._ENGINE_INSTALL_FAILURES``). The next ``nx`` run retries a failure
#: (``refused`` False); a refusal is deterministic for the archive's bytes, and the archive stays placed, so the
#: next run re-checks it without a download (:func:`_placed_archive`).
_REFRESH_FAILURES: dict[tuple[str, str], tuple[str, bool]] = {}


def bundle_has_pg_background(extract_root: Path) -> bool:
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    return pg_bundle.bundle_has_pg_background(extract_root)


def install_and_extract_pg_bundle(
    tag: str,
    config_dir: Path,
    *,
    installed_by: str,
    quiesce: AbstractContextManager[object] | None,
    on_installed: Callable[[Path, dict], None] | None = None,
    notes: list[str] | None = None,
) -> tuple[Path, dict, Path]:
    """Download, verify and place *tag*'s PG bundle archive, then extract it.

    Returns ``(archive, provenance, bin_dir)``. ``binary_install.BinaryVerificationError``
    is the download or verification failing, before anything is stopped; the extraction's
    own errors (``ReplaceBlockedError``, ``RuntimeError``, ``OSError``, ``tarfile.TarError``,
    ``lzma.LZMAError``, :class:`~nexus.db.pg_bundle.PgBundleSwapRefused`) propagate as they
    are. *quiesce* is the stop that guards the swap: a
    :class:`~nexus.daemon.replace_quiesce.SharedQuiesce` guard, so a caller that also
    replaces the engine stops and starts the stack once. A bundle with the bytes already
    extracted enters nothing and stops nothing. *on_installed* runs between the two steps, and
    *notes* gets what the swap has to say (:func:`swap_in_pg_bundle`).
    """
    save_unsaved_pair(config_dir, notes)  # a pair an earlier run could not save, before a newer download
    archive, provenance = fetch_pg_bundle(
        tag, config_dir, installed_by=installed_by, on_installed=on_installed, notes=notes,
    )
    return archive, provenance, swap_in_pg_bundle(archive, config_dir, quiesce, notes)


def fetch_pg_bundle(
    tag: str,
    config_dir: Path,
    *,
    installed_by: str,
    on_installed: Callable[[Path, dict], None] | None = None,
    notes: list[str] | None = None,
) -> tuple[Path, dict]:
    """The download half: fetch, verify and place the archive. Stops nothing. *notes* gets what placing it kept of
    the pair it wrote over."""
    # Module attribute, read at call time: the callers' tests replace this seam.
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost

    archive, provenance = binary_install.install_pg_bundle(tag, config_dir, installed_by=installed_by, notes=notes)
    if on_installed is not None:
        on_installed(archive, provenance)
    return archive, provenance


def swap_in_pg_bundle(
    archive: Path, config_dir: Path, quiesce: AbstractContextManager[object] | None,
    notes: list[str] | None = None,
) -> Path:
    """The extraction half: extract *archive* (a staged tree from ``pg_bundle.prestage_bundle`` is
    reused) and swap it in under *quiesce*. Returns the ``bin/`` directory. A pending archive
    becomes the recovery pair once its tree is the one to keep: after a swap, when PostgreSQL has
    started on it. *notes* gets, by then, how to go back to the pair it replaced, that none was
    kept, or why the new pair could not be saved."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    return pg_bundle.extract_bundle(
        archive, pg_bundle.bundle_extract_root(config_dir), quiesce=quiesce,
        on_in_place=lambda: _promote_pending(archive, config_dir, notes),
    )


def settle_interrupted_swap(
    config_dir: Path, quiesce: AbstractContextManager[object] | None, notes: list[str] | None = None,
) -> None:
    """Prove a swapped-in tree that nothing has started on, or put the previous one back
    (``pg_bundle.settle_unproven_swap``); the download in ``pg-pending`` that the tree was made from is then saved."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    pg_bundle.settle_unproven_swap(
        pg_bundle.bundle_extract_root(config_dir), quiesce=quiesce,
        on_in_place=lambda: _save_waiting_pair(config_dir, notes),
    )


def save_unsaved_pair(config_dir: Path, notes: list[str] | None) -> None:
    """:func:`_save_waiting_pair` before a newer download is looked for: a pair an earlier run could not save may wait
    under its digest, where nothing else looks. Under the upgrade fence, because it writes the recovery pair: while an
    upgrade forbids that, the pair is left as it is and the caller's own checks say why. Never raises."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.daemon.service_registry import StartFencedError  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    if not (binary_install.pg_bundle_dest(config_dir).parent / _PENDING_DIR).is_dir():
        return
    try:
        with _start_fence(config_dir, None):
            _save_waiting_pair(config_dir, notes)
    except (OSError, StartFencedError, pg_bundle.PgBundleSwapRefused) as exc:
        _log.info("pg_bundle_unsaved_pair_left", config_dir=str(config_dir), reason=str(exc))


def _save_waiting_pair(config_dir: Path, notes: list[str] | None) -> bool:
    """Save as the recovery pair the ``pg-pending`` download that the proven tree was made from. True when nothing is
    left to save (there is no such download, or the tree is unproven and its proof will save it). Never raises."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    root = pg_bundle.bundle_extract_root(config_dir)
    if not pg_bundle.is_bundle_extracted(root) or pg_bundle.swap_is_unproven(root):
        return True
    try:
        waiting = _waiting_download_of(root, binary_install.pg_bundle_dest(config_dir))
    except OSError as exc:
        _pair_not_saved(config_dir, exc, notes)
        return False
    return waiting is None or _promote_pending(waiting, config_dir, notes)


def _waiting_download_of(root: Path, dest: Path) -> Path | None:
    """The archive in ``pg-pending`` (beside the recovery archive *dest*) that the tree at *root* was made from: the
    waiting download, or one that moved beside it under its digest when a later one arrived. ``None`` when there is
    none. Raises ``OSError``."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    made_from = pg_bundle._recorded_identity(root)  # noqa: SLF001
    for waiting in sorted((dest.parent / _PENDING_DIR).glob(f"{dest.stem}*{dest.suffix}")):
        if made_from == f"sha256={binary_install.compute_sha256(waiting)}\n":
            return waiting
    return None


def _pair_not_saved(config_dir: Path, exc: Exception, notes: list[str] | None) -> None:
    """Say that the recovery files of the bundle now in service could not be saved, and what tries again. It takes the
    place of an earlier such note. Never raises."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    _log.warning("pg_bundle_pending_promotion_failed", config_dir=str(config_dir), error=str(exc))
    if notes is None:
        return
    _drop_not_saved(notes)
    held = ""
    replaced = pg_bundle._replaced_dir(pg_bundle.bundle_extract_root(config_dir))  # noqa: SLF001
    full = (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
    if isinstance(exc, OSError) and exc.errno in full and replaced.is_dir():
        held = (
            f". Free disk space first: the replaced bundle tree stays in {replaced.name}/ under the config directory "
            "until they are saved or a later swap puts the tree it replaced there, and takes space"
        )
    notes.append(
        f"{_NOT_SAVED} ({exc}); `nx daemon service install-binary {binary_install.PINNED_SERVICE_TAG or '<tag>'}` or "
        f"the next PostgreSQL bundle refresh tries again{held}"
    )


def _drop_not_saved(notes: list[str]) -> None:
    """A note of a failed save no longer holds once a later one goes through."""
    notes[:] = [note for note in notes if not note.startswith(_NOT_SAVED)]


def _say_kept(said: list[str], notes: list[str] | None) -> None:
    """Add to *notes* what :func:`_keep_previous` kept, each note once."""
    if notes is not None:
        notes.extend([note for note in said if note not in notes])


def _receipt_of(waiting: Path, dest: Path) -> Path:
    """The receipt of the ``pg-pending`` archive *waiting*; one moved aside carries its digest in both names."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost

    receipt = Path(binary_install._PG_SIDECAR_NAME)  # noqa: SLF001
    return waiting.parent / f"{receipt.stem}{waiting.stem.removeprefix(dest.stem)}{receipt.suffix}"


#: Under ``<config>/service/``: a verified download waiting for its swap.
_PENDING_DIR = "pg-pending"
#: Under ``<config>/service/``: the recovery pair the last swap replaced, to restore by hand. Nothing reads it.
_PREVIOUS_DIR = "pg-previous"
#: Under ``<config>/service/``: a pair written over that the replaced tree's marker does not name, so it is not offered
#: as the previous one. The next such pair replaces it. Nothing reads it.
_UNVERIFIED_DIR = "pg-unverified"
UNPROVEN_TEXT = "a PostgreSQL bundle swap was interrupted before PostgreSQL had started on the new bundle"
_PREVIOUS_KEPT = (
    "the previous PostgreSQL bundle archive is kept in service/pg-previous under the config directory until the next "
    "swap. "
)
_RESTORE_STEPS = (
    "`nx daemon service stop --with-pg`, copy service/pg-previous/* over service/, remove pg-bundle/, then `nx init`"
)
_RESTORE_PREVIOUS = f"{_PREVIOUS_KEPT}To go back to it: {_RESTORE_STEPS}; a later `nx upgrade` replaces it again"
#: With an override set, `nx init` may not extract from ``service/`` and `nx upgrade` leaves the package as it is.
_RESTORE_PREVIOUS_OVERRIDDEN = (
    f"{_PREVIOUS_KEPT}NEXUS_PG_BUNDLE or NEXUS_PG_BIN is set and holds the PostgreSQL package here. To go back to "
    f"that archive, unset the variable first, then: {_RESTORE_STEPS}"
)
_KEPT_UNVERIFIED = (
    "the PostgreSQL bundle archive that was in service/ under the config directory cannot be shown to be the one the "
    "replaced bundle was made from, so it was not saved to service/pg-previous; a copy of it is in "
    "service/pg-unverified until another such archive replaces it"
)
_NOT_SAVED = "the new bundle is in service but its recovery files could not be saved"


def _keep_previous(dest: Path, incoming_sha: object, replaced: Path | None) -> list[str]:
    """Keep a copy of the recovery pair about to be written over; returns what to say about it.

    The pair goes to ``pg-previous`` when the marker of *replaced*, the tree being replaced, names it (by digest or by
    the older name, size and mtime), or when there is no marker to ask: *replaced* is ``None`` (a lost extraction),
    absent (released code removed the tree before it saved) or unreadable. A marker that names something else cannot
    show the pair was ever in use (it may be of a bundle that never started): the pair goes to ``pg-unverified``, and
    ``pg-previous`` gets the replaced tree's own download when one still waits in ``pg-pending`` (the save failed
    across two swaps). That download is copied first: while ``pg-previous`` cannot be written, ``pg-unverified`` is
    not written either, so a repeated save does not put a second copy of a pair over an older one. Nothing is kept, and both places stay as they are, when there is no whole pair (a half missing,
    disagreeing with itself, or the incoming one). Raises ``OSError`` when a copy fails, so the pair is not written
    over without it."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    receipt = dest.parent / binary_install._PG_SIDECAR_NAME  # noqa: SLF001
    try:
        sha = json.loads(receipt.read_text(encoding="utf-8")).get("sha256")
        if sha == incoming_sha or binary_install.compute_sha256(dest) != sha:
            return []
    except (FileNotFoundError, ValueError, AttributeError):
        return []
    previous = dest.parent / _PREVIOUS_DIR
    restore = _restore_previous_note(dest.parent.parent)
    marker = pg_bundle._recorded_identity(replaced) if replaced is not None else None  # noqa: SLF001
    if marker is None or marker in (f"sha256={sha}\n", pg_bundle._legacy_archive_identity(dest)):  # noqa: SLF001
        _copy_pair(dest, receipt, previous, dest.name)
        return [restore]
    _log.info("pg_bundle_previous_archive_unverified", archive=str(dest), replaced=str(replaced))
    own = _own_download(replaced, dest, marker)
    if own is not None:
        _copy_pair(*own, previous, dest.name)
    _copy_pair(dest, receipt, dest.parent / _UNVERIFIED_DIR, dest.name)
    return [_KEPT_UNVERIFIED] if own is None else [_KEPT_UNVERIFIED, restore]


def _own_download(replaced: Path, dest: Path, marker: str) -> tuple[Path, Path] | None:
    """The ``pg-pending`` download the tree at *replaced* was made from and its receipt, when the receipt names
    *marker* too; else ``None``. Raises ``OSError``."""
    own = _waiting_download_of(replaced, dest)
    if own is None:
        return None
    receipt = _receipt_of(own, dest)
    try:
        sha = json.loads(receipt.read_text(encoding="utf-8")).get("sha256")
    except (FileNotFoundError, ValueError, AttributeError):
        return None
    return (own, receipt) if f"sha256={sha}\n" == marker else None


def _restore_previous_note(config_dir: Path) -> str:
    """How to go back to the pair in ``pg-previous``; with an override set, that it has to be unset first."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    managed = pg_bundle.bundle_bin_dir(pg_bundle.bundle_extract_root(config_dir))
    bins = os.environ.get("NEXUS_PG_BIN", "").strip()  # `nx init` sets this to the managed tree itself
    held = os.environ.get(pg_bundle.BUNDLE_ENV, "").strip() or (bins and Path(bins).resolve() != managed.resolve())
    return _RESTORE_PREVIOUS_OVERRIDDEN if held else _RESTORE_PREVIOUS


def _copy_pair(archive: Path, receipt: Path, into: Path, name: str) -> None:
    """Copy a recovery pair into *into*, the archive as *name* and the receipt under its usual name."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost

    into.mkdir(parents=True, exist_ok=True)
    binary_install._atomic_copy(archive, into / name, executable=False)  # noqa: SLF001
    binary_install._atomic_copy(receipt, into / binary_install._PG_SIDECAR_NAME, executable=False)  # noqa: SLF001


def _keep_waiting_download(pending: Path, incoming_sha: str) -> None:
    """Before the archive of digest *incoming_sha* is written at *pending*: a different one waiting there moves beside
    it, its receipt with it, under its own digest. Raises ``OSError``."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost

    if not pending.is_file() or (sha := binary_install.compute_sha256(pending)) == incoming_sha:
        return
    for waiting in (pending, pending.parent / binary_install._PG_SIDECAR_NAME):  # noqa: SLF001
        if waiting.is_file():
            os.replace(waiting, waiting.with_name(f"{waiting.stem}.{sha[:12]}{waiting.suffix}"))


def set_aside_unproven_pair(config_dir: Path, rejected: str | None, fallback: str | None) -> None:
    """Move to ``pg-pending`` a pair in the recovery place that the tree marked *rejected* was made from, when
    PostgreSQL never started on that tree and the tree it falls back to (marker *fallback*) is provably made from other
    bytes. A download goes to the recovery place only when there was no pair to protect; it is then a candidate like any
    other, never a recovery pair or a previous one. A *fallback* marker that cannot say what it was made from leaves the
    pair where it is: it may be the only copy that tree has. Never raises."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost

    if fallback is None or not fallback.startswith("sha256=") or fallback == rejected:
        return
    dest = binary_install.pg_bundle_dest(config_dir)
    try:
        if not dest.is_file() or f"sha256={(sha := binary_install.compute_sha256(dest))}\n" != rejected:
            return
        pending = dest.parent / _PENDING_DIR
        pending.mkdir(parents=True, exist_ok=True)
        _keep_waiting_download(pending / dest.name, sha)
        os.replace(dest, pending / dest.name)
        receipt = dest.parent / binary_install._PG_SIDECAR_NAME  # noqa: SLF001
        if receipt.is_file():
            os.replace(receipt, pending / receipt.name)
    except OSError as exc:
        _log.warning("pg_bundle_unproven_pair_not_set_aside", archive=str(dest), error=str(exc))


def _discard_pending(archive: Path, dest: Path) -> None:
    """Delete a pending pair whose bytes are now the recovery pair. Never raises."""
    for spent in (archive, _receipt_of(archive, dest)):
        try:
            spent.unlink(missing_ok=True)
        except OSError as exc:
            _log.warning("pg_bundle_pending_delete_failed", path=str(spent), error=str(exc))


def _promote_pending(archive: Path, config_dir: Path, notes: list[str] | None = None) -> bool:
    """Make the pending pair the recovery pair when the extracted tree was made from it; the pair it replaces is kept
    (:func:`_keep_previous`). Never raises: a failure leaves the old pair and is put in *notes*; the next refresh finds
    the pending archive and saves it. False on such a failure, so the replaced tree stays to be asked then."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    dest = binary_install.pg_bundle_dest(config_dir)
    if archive.parent.name != _PENDING_DIR:
        if archive == dest and notes is not None:  # the tree's pair is in the recovery place
            _drop_not_saved(notes)
        return True
    try:
        meta = json.loads(_receipt_of(archive, dest).read_text(encoding="utf-8"))
        root = pg_bundle.bundle_extract_root(config_dir)
        marker = root / pg_bundle._EXTRACT_MARKER  # noqa: SLF001
        if marker.read_text(encoding="utf-8") != f"sha256={meta.get('sha256')}\n":
            return True
        said = _keep_previous(dest, meta.get("sha256"), pg_bundle._replaced_dir(root))  # noqa: SLF001
        binary_install._atomic_copy(archive, dest, executable=False)  # noqa: SLF001
        binary_install._atomic_write_json(dest.parent / binary_install._PG_SIDECAR_NAME, meta)  # noqa: SLF001
    except (OSError, ValueError, AttributeError) as exc:
        _pair_not_saved(config_dir, exc, notes)
        return False
    _discard_pending(archive, dest)
    if not pg_bundle.swap_is_unproven(root):  # the pair is saved: nothing asks about the replaced tree again
        shutil.rmtree(pg_bundle._replaced_dir(root), ignore_errors=True)  # noqa: SLF001
    if (restore := _restore_previous_note(config_dir)) in said:
        _log.info("pg_bundle_previous_archive_kept", config_dir=str(config_dir), note=restore)
    if notes is not None:
        _drop_not_saved(notes)
    _say_kept(said, notes)
    return True


@dataclass(frozen=True)
class BundleRefresh:
    """What a bundle refresh did: ``refreshed`` when a different bundle was swapped in, ``problem``
    the reason when it could not be, and ``next_step`` what an operator can do about it (empty when
    nothing a person does changes the answer). ``settled`` when an earlier run's swap was finished: nothing new was
    downloaded or swapped in."""

    refreshed: bool = False
    settled: bool = False
    problem: str | None = None
    next_step: str = ""
    #: What the swap has to say about the recovery files. Filled when the stack has started again, so read late.
    notes: list[str] = field(default_factory=list)
    #: Nothing a later run does by itself: said as it stands.
    needs_human: str = ""
    #: The tree a swap or a settle was about. Looked at when the result is said, after the stack has settled it.
    tree: Path | None = None

    def lines(self) -> list[str]:
        from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

        said = [f"NOTE: {note}." for note in self.notes]
        if self.needs_human:
            return [f"NEEDS HUMAN: {self.needs_human}", *said]
        if (self.refreshed or self.settled) and self.tree is not None and pg_bundle.swap_is_unproven(self.tree):
            return [
                "NOTE: the new PostgreSQL bundle is in place but could not be marked as proven: the previous one is "
                "kept, and the next `nx upgrade` checks it again.",
                *said,
            ]
        if self.settled:
            return ["finished the interrupted PostgreSQL bundle swap (the new bundle is kept)", *said]
        if self.refreshed:
            return ["refreshed the PostgreSQL bundle (a different bundle was extracted and swapped in)", *said]
        if self.problem:
            tail = f" {self.next_step}" if self.next_step else ""
            return [
                f"NOTE: the PostgreSQL bundle was not refreshed: {self.problem.rstrip('. ')}. The bundle in place is "
                f"unchanged and the stack keeps running on it.{tail}",
                *said,
            ]
        return said


@dataclass
class PreparedBundle:
    """A refresh with its download and staging done and nothing stopped. ``done`` is set when
    there is nothing left to apply (not applicable, refused, failed, already current)."""

    tag: str = ""
    archive: Path | None = None
    done: BundleRefresh | None = None
    lacked: bool = False
    #: The tree in place was swapped in and nothing has started on it: there is nothing to download, only to prove.
    unproven: bool = False
    #: What saving a pair an earlier run could not save has to say.
    notes: list[str] = field(default_factory=list)


def refresh_applicable(config_dir: Path) -> bool:
    """True for a local install that runs a bundle extracted under *config_dir*.

    Cloud mode has no local PostgreSQL, and an install on its own PostgreSQL has no
    extracted bundle; neither is touched."""
    from nexus.config import is_local_mode  # noqa: PLC0415 - deferred for test patchability
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    return is_local_mode() and pg_bundle.is_bundle_extracted(pg_bundle.bundle_extract_root(config_dir))


def bundle_lacks_pg_background(config_dir: Path) -> bool:
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    return refresh_applicable(config_dir) and not pg_bundle.bundle_has_pg_background(
        pg_bundle.bundle_extract_root(config_dir)
    )


def swap_unproven(config_dir: Path) -> bool:
    """The extracted tree was swapped in and nothing has started on it (``pg_bundle.swap_is_unproven``)."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    return pg_bundle.swap_is_unproven(pg_bundle.bundle_extract_root(config_dir))


def _outlook(config_dir: Path, tag: str) -> tuple[bool, str]:
    """:func:`~nexus.daemon.pg_bundle_source.replacement_outlook`, except that an unproven tree is always settled."""
    return (True, "") if swap_unproven(config_dir) else replacement_outlook(config_dir, tag)


def _pinned_bundle_in_place(config_dir: Path, tag: str) -> bool:
    """The extracted tree was made from the bundle this install takes for *tag* (the sidecar of the installed archive
    names its release and asset, and the extraction marker names that archive's digest). Reads small files."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    try:
        meta = json.loads((config_dir / "service" / binary_install._PG_SIDECAR_NAME).read_text(encoding="utf-8"))  # noqa: SLF001
        marker = (pg_bundle.bundle_extract_root(config_dir) / pg_bundle._EXTRACT_MARKER).read_text(encoding="utf-8")  # noqa: SLF001
        source = bundle_source(config_dir, tag)
    except (OSError, ValueError, pg_bundle.PgBundleSwapRefused):
        return False
    return isinstance(meta, dict) and sidecar_is_from(meta, source) and marker == f"sha256={meta.get('sha256')}\n"


def kept_pg17(config_dir: Path, tag: str) -> Path | None:
    """The PostgreSQL 17 binaries a refresh for *tag* leaves as they are; ``None`` when it may replace the tree.
    Raises ``PgBundleSwapRefused`` on a conflicting override.

    An override holds its package. A complete PostgreSQL 17 tree beside an older data directory is kept for pg-upgrade
    (``pg_bundle.upgrade_source_pg17``). On PostgreSQL 17 a complete tree with pg_background is kept, unless *tag* gives
    it the PostgreSQL 17 variant (1.0.0 and later), it was not made from that variant, and the variant's pgvector is on
    its release line: then it moves to the variant. A newer pgvector (RDR-272's 1.0.0 on 17) stays."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    if held := pg_bundle.override_held_pg17(config_dir) or pg_bundle.upgrade_source_pg17(config_dir):
        return held
    bins = pg_bundle.retained_pg17(config_dir)
    if bins is None:
        return None
    source = bundle_source(config_dir, tag)
    if source.vector is None or _pinned_bundle_in_place(config_dir, tag):
        return bins
    installed = pg_bundle._vector_default(pg_bundle.bundle_extract_root(config_dir))  # noqa: SLF001 - the guard's own reading
    if installed is None:
        _log.warning(
            "pg_bundle_vector_version_unreadable", config_dir=str(config_dir),
            note="the installed PostgreSQL 17 bundle is kept: its vector.control names no version",
        )
    return None if pg_bundle._keeps_vector_line(installed, source.vector) else bins  # noqa: SLF001 - the guard's own rule


def kept_text(config_dir: Path, bins: Path) -> str:
    """What ``install-binary`` says about the tree :func:`kept_pg17` kept at *bins*."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    kept = f"Keeping PostgreSQL 17 at {bins} and its recovery files."
    major = pg_bundle.cluster_major(config_dir)
    return f"{kept}\nNOTE: {pg_upgrade_text(major, config_dir)}." if major is not None and major < 17 else kept


def _awaits_pg_upgrade(config_dir: Path) -> BundleRefresh | None:
    """The result for a 17 tree kept beside an older data directory, else ``None``: nothing a later run does by itself
    moves that data, and the engine does not run on it. An unproven tree is ``None``: it is settled first, and that
    restarts the stack, so it is held like any swap. An unreadable data directory is ``None`` too:
    :func:`prepare_refresh` reports it, and the engine change goes on."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    try:
        if not refresh_applicable(config_dir) or swap_unproven(config_dir):
            return None
        if pg_bundle.upgrade_source_pg17(config_dir) is None:
            return None
        major = pg_bundle.cluster_major(config_dir)
    except pg_bundle.PgBundleSwapRefused:
        return None
    assert major is not None  # upgrade_source_pg17 answers for a data directory only
    return BundleRefresh(
        needs_human=f"{pg_upgrade_text(major, config_dir)}. The PostgreSQL bundle was left as it is for that."
    )


def bundle_outdated(config_dir: Path, tag: str) -> bool:
    """A local install's extracted bundle is behind what *tag* gives it: it lacks pg_background, or it is a
    PostgreSQL 17 install that moves to the PostgreSQL 17 variant (:func:`kept_pg17`), or its last swap was never
    proven."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    if not refresh_applicable(config_dir):
        return False
    if swap_unproven(config_dir) or bundle_lacks_pg_background(config_dir):
        return True
    try:
        # The source first: below 1.0.0 it does not read the data directory, so an unreadable one is not behind. An
        # older data directory takes the variant too, but its tree is left alone: pg-upgrade runs it as it is.
        if bundle_source(config_dir, tag).vector is None or pg_bundle.cluster_major(config_dir) != 17:
            return False
        if _pinned_bundle_in_place(config_dir, tag):
            return False  # cheap, and first: kept_pg17 runs pg_ctl
        return kept_pg17(config_dir, tag) is None
    except pg_bundle.PgBundleSwapRefused:
        return True  # the refresh refuses it too, and says why


def override_held_note(config_dir: Path, tag: str) -> str | None:
    """One line for ``nx upgrade`` when an override keeps a PostgreSQL 17 install off the bundle *tag* gives it, else
    ``None``. A bundle that lacks pg_background is reported as behind instead."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    if not refresh_applicable(config_dir) or bundle_lacks_pg_background(config_dir):
        return None
    try:
        if bundle_source(config_dir, tag).vector is None or _pinned_bundle_in_place(config_dir, tag):
            return None
        held = pg_bundle.override_held_pg17(config_dir)
    except pg_bundle.PgBundleSwapRefused:
        return None  # a conflicting override is reported as a bundle that is behind
    if held is None:
        return None
    return (
        f"NOTE: NEXUS_PG_BIN or NEXUS_PG_BUNDLE holds the PostgreSQL 17 package at {held}, so the PostgreSQL bundle "
        "was left as it is."
    )


def place_verified_archive(
    config_dir: Path, archive: Path, dest: Path, provenance: dict, notes: list[str] | None = None,
) -> Path:
    """Check the staged candidate, then place it; returns where it now is.

    While nothing has started on the extracted tree, or it was made from other bytes and a recovery archive or its
    sidecar is in place, the candidate waits in ``pg-pending/`` (:func:`swap_in_pg_bundle` saves it once its tree is
    the one to keep). Otherwise it goes to *dest*.

    Keep at most one refused download beside the active archive, outside the
    installer's search path. A later refresh must run the guard again.

    Refused while a major-version upgrade is unfinished: admission moves this pair by its recorded digests. One that
    is admitted and not finalized takes only the archive it admitted.

    *notes* gets what was kept of a pair written over in the recovery place (:func:`_keep_previous`).
    """
    with _start_fence(config_dir, archive):
        return _place_archive(config_dir, archive, dest, provenance, notes)


def _start_fence(config_dir: Path, archive: Path | None) -> AbstractContextManager[None]:
    """The upgrade fence around placing *archive*, or with ``None`` saving a pair (nexus-3rc7t.9), deferred for CLI startup cost."""
    from nexus.db.pg_upgrade.start_fence import pg_bundle_change  # noqa: PLC0415 - deferred import

    return pg_bundle_change(config_dir, archive=archive)


def _refuse_if_fenced(config_dir: Path) -> None:
    from nexus.db.pg_upgrade.start_fence import refuse_if_fenced  # noqa: PLC0415 - deferred import

    refuse_if_fenced(config_dir)


def _frozen_reason(config_dir: Path) -> str | None:
    """Why an admitted upgrade that is not finalized keeps the bundle as it is, or ``None``."""
    from nexus.db.pg_upgrade.state import bundle_change_refusal  # noqa: PLC0415 - deferred import

    return bundle_change_refusal(Path(config_dir).absolute())


def _place_archive(
    config_dir: Path, archive: Path, dest: Path, provenance: dict, notes: list[str] | None = None,
) -> Path:
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred import
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred import

    try:
        pg_bundle.prestage_bundle(archive, pg_bundle.bundle_extract_root(config_dir))
    except pg_bundle.PgBundleSwapRefused:
        rejected = dest.parent / "pg-refused"
        if archive.parent == rejected:
            raise
        try:
            binary_install._atomic_copy(archive, rejected / dest.name, executable=False)
            binary_install._atomic_write_json(rejected / binary_install._PG_SIDECAR_NAME, provenance)
        except OSError as exc:
            _log.warning("pg_bundle_refusal_cache_failed", error=str(exc))
        raise
    if not (dest.is_file() and binary_install.compute_sha256(dest) == provenance["sha256"]):
        root = pg_bundle.bundle_extract_root(config_dir)
        marker = root / pg_bundle._EXTRACT_MARKER  # noqa: SLF001
        paired = dest.is_file() or (dest.parent / binary_install._PG_SIDECAR_NAME).is_file()
        extracted = pg_bundle.is_bundle_extracted(root)
        unproven = extracted and pg_bundle.swap_is_unproven(root)
        if unproven or (
            extracted and paired and marker.read_text(encoding="utf-8") != f"sha256={provenance['sha256']}\n"
        ):
            if unproven:  # a pair made for that tree, with no earlier one, was never proven either
                set_aside_unproven_pair(
                    config_dir, marker.read_text(encoding="utf-8"),
                    pg_bundle._recorded_identity(pg_bundle._replaced_dir(root)),  # noqa: SLF001
                )
            pending = dest.parent / _PENDING_DIR / dest.name
            _keep_waiting_download(pending, provenance["sha256"])
            binary_install._atomic_copy(archive, pending, executable=False)
            binary_install._atomic_write_json(pending.parent / binary_install._PG_SIDECAR_NAME, provenance)
            return pending
        said = _keep_previous(dest, provenance["sha256"], pg_bundle._replaced_dir(root) if extracted else None)  # noqa: SLF001
        binary_install._atomic_copy(archive, dest, executable=False)
        _say_kept(said, notes)
    try:
        binary_install._atomic_write_json(dest.parent / binary_install._PG_SIDECAR_NAME, provenance)
    except OSError as exc:
        _log.warning("service_pg_bundle_sidecar_write_failed", error=str(exc))
    else:
        if archive.parent.name == _PENDING_DIR:
            _discard_pending(archive, dest)
    return dest


def _placed_archive(config_dir: Path, tag: str, notes: list[str] | None = None) -> Path | None:
    """Reuse a verified download. A pending or previously refused candidate must qualify again."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - deferred, CLI startup cost

    dest = binary_install.pg_bundle_dest(config_dir)
    source = bundle_source(config_dir, tag)
    for parent in (dest.parent, dest.parent / _PENDING_DIR, dest.parent / "pg-refused"):
        try:
            meta = json.loads((parent / binary_install._PG_SIDECAR_NAME).read_text(encoding="utf-8"))
            archive = parent / dest.name
            if not sidecar_is_from(meta, source) or binary_install.compute_sha256(archive) != meta.get("sha256"):
                continue
        except (OSError, ValueError, AttributeError):
            continue
        if archive != dest:
            return place_verified_archive(config_dir, archive, dest, meta, notes)
        return dest
    return None


def _lacks_text(config_dir: Path, tag: str) -> str:
    tag = bundle_source(config_dir, tag).tag
    return (
        f"the PostgreSQL bundle of {tag} does not contain pg_background, so data moves stay blocked: the "
        "release's own bundle is missing it"
    )


def prepare_refresh(tag: str, config_dir: Path) -> PreparedBundle:
    """Download and stage *tag*'s bundle with the stack still running; never raises.

    The return carries what :func:`apply_refresh` still has to do, or ``done`` when nothing is
    left. A bundle that lacks pg_background and was already made from this tag is not downloaded
    again: the release's own bundle is what is missing it."""
    from nexus.daemon.service_registry import StartFencedError  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    prep = PreparedBundle(tag=tag)
    try:
        if not refresh_applicable(config_dir):
            prep.done = BundleRefresh()
            return prep
        _refuse_if_fenced(config_dir)  # before anything is downloaded or staged; caught below, never raises
        if frozen := _frozen_reason(config_dir):  # said only when the tag has another bundle than the one in place
            prep.done = BundleRefresh() if _pinned_bundle_in_place(config_dir, tag) else BundleRefresh(problem=frozen)
            return prep
        key = (str(config_dir), tag)
        if key in _REFRESH_FAILURES:
            why, refused = _REFRESH_FAILURES[key]
            tried = f"{why.rstrip('. ')} (already tried in this run)"
            if swap_unproven(config_dir):  # the failed swap is still in place: nothing here is unchanged
                prep.done = BundleRefresh(needs_human=tried)
            else:
                prep.done = BundleRefresh(problem=tried, next_step="" if refused else _retry_text(config_dir, tag))
            return prep
        if swap_unproven(config_dir):
            prep.unproven = True
            return prep
        if waiting := _awaits_pg_upgrade(config_dir):
            prep.done = waiting
            return prep
        save_unsaved_pair(config_dir, prep.notes)  # before a newer download is looked for
        if kept_pg17(config_dir, tag) is not None:
            # An install held without pg_background is told why; any other kept install is as it should be.
            lacks = bundle_lacks_pg_background(config_dir)
            prep.done = BundleRefresh(problem=replacement_outlook(config_dir, tag)[1]) if lacks else BundleRefresh()
            return prep
    except (pg_bundle.PgBundleSwapRefused, StartFencedError) as exc:
        prep.done = BundleRefresh(problem=str(exc))
        return prep
    root = pg_bundle.bundle_extract_root(config_dir)
    prep.lacked = not pg_bundle.bundle_has_pg_background(root)
    if prep.lacked and _pinned_bundle_in_place(config_dir, tag):
        prep.done = BundleRefresh(problem=_lacks_text(config_dir, tag))
        return prep
    try:
        archive = _placed_archive(config_dir, tag, prep.notes)
        if archive is None:
            archive, _prov = fetch_pg_bundle(
                tag, config_dir, installed_by="upgrade-finish engine convergence", notes=prep.notes,
            )
        swaps = pg_bundle.prestage_bundle(archive, root)
        if swaps and prep.lacked and not pg_bundle.bundle_has_pg_background(pg_bundle.staging_dir(root)):
            pg_bundle.discard_staging(root)  # lacking for lacking: a restart of PostgreSQL for nothing
            prep.done = BundleRefresh(problem=_lacks_text(config_dir, tag))
            return prep
    except pg_bundle.PgBundleSwapRefused as exc:
        _log.warning("pg_bundle_refresh_refused", tag=tag, error=str(exc))
        _REFRESH_FAILURES[key] = (str(exc), True)
        prep.done = BundleRefresh(problem=str(exc))
        return prep
    except Exception as exc:  # noqa: BLE001 - "never raises": every failure here leaves the old bundle
        _log.warning("pg_bundle_refresh_failed", tag=tag, stage="prepare", error=str(exc), exc_info=True)
        _REFRESH_FAILURES[key] = (str(exc), False)
        prep.done = BundleRefresh(problem=str(exc), next_step=_retry_text(config_dir, tag))
        return prep
    prep.archive = archive
    return prep


def _retry_text(config_dir: Path, tag: str) -> str:
    """The command that retries a failed refresh: `nx upgrade` while the bundle is behind
    (the convergence leg fires on that), else the explicit install."""
    if bundle_outdated(config_dir, tag):
        return "Run `nx upgrade` again to try again."
    return f"`nx daemon service install-binary {tag}` tries again."


def apply_refresh(
    prep: PreparedBundle, config_dir: Path, quiesce: AbstractContextManager[object] | None,
) -> BundleRefresh:
    """Swap the prepared bundle in under *quiesce*; never raises. A swap that fails leaves the old
    bundle in place. After it, pg_background is looked for: a bundle that still lacks it is reported."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    if prep.done is not None:
        return replace(prep.done, notes=[*prep.notes, *prep.done.notes]) if prep.notes else prep.done
    notes: list[str] = list(prep.notes)
    if prep.unproven:
        try:
            settle_interrupted_swap(config_dir, quiesce, notes)
        except Exception as exc:  # noqa: BLE001 - "never raises": the tree stays marked, and the next run tries again
            _log.warning("pg_bundle_refresh_failed", tag=prep.tag, stage="settle", error=str(exc), exc_info=True)
            return BundleRefresh(problem=str(exc), next_step="Run `nx upgrade` again to try again.")
        return BundleRefresh(settled=True, notes=notes, tree=pg_bundle.bundle_extract_root(config_dir))
    assert prep.archive is not None
    root = pg_bundle.bundle_extract_root(config_dir)
    marker = root / pg_bundle._EXTRACT_MARKER  # noqa: SLF001 - the module's own marker
    before = marker.read_text(encoding="utf-8") if marker.is_file() else ""
    try:
        swap_in_pg_bundle(prep.archive, config_dir, quiesce, notes)
    except pg_bundle.PgBundleSwapRefused as exc:
        _log.warning("pg_bundle_refresh_refused", tag=prep.tag, error=str(exc))
        _REFRESH_FAILURES[(str(config_dir), prep.tag)] = (str(exc), True)
        return BundleRefresh(problem=str(exc), notes=notes)
    except Exception as exc:  # noqa: BLE001 - "never raises": every failure here leaves the old bundle
        _log.warning("pg_bundle_refresh_failed", tag=prep.tag, stage="swap", error=str(exc), exc_info=True)
        _REFRESH_FAILURES[(str(config_dir), prep.tag)] = (str(exc), False)
        return BundleRefresh(problem=str(exc), next_step=_retry_text(config_dir, prep.tag), notes=notes)
    refreshed = (marker.read_text(encoding="utf-8") if marker.is_file() else "") != before
    if (prep.lacked or refreshed) and not pg_bundle.bundle_has_pg_background(root):
        return BundleRefresh(refreshed=False, problem=_lacks_text(config_dir, prep.tag), notes=notes)
    return BundleRefresh(refreshed=refreshed, notes=notes, tree=root)


def _new_bundle_did_not_start(
    config_dir: Path, tag: str, exc: RestartAfterReplaceError, notes: list[str],
) -> BundleRefresh:
    """What to say when PostgreSQL did not start on the swapped-in bundle, with the *notes* the run already has (a save
    before the download). Not tried again in this process: a second attempt stops the stack again for the same bytes."""
    _REFRESH_FAILURES[(str(config_dir), tag)] = (str(exc), False)
    if exc.recovered or exc.slow_start:
        log = "" if exc.trial else "The PostgreSQL log is postgres/pg.log under the config directory."
        return BundleRefresh(problem=str(exc), next_step=log, notes=notes)
    return BundleRefresh(needs_human=str(exc), notes=notes)


def refresh_bundle_alongside_engine(
    tag: str, config_dir: Path, install_engine: Callable[[AbstractContextManager[Any]], object],
    *, unattended: bool = False,
) -> BundleRefresh:
    """The engine-change path: the bundle is downloaded and staged first, with the stack still up;
    then ONE stop covers the engine swap (*install_engine*, handed its guard) and the bundle swap,
    and nothing starts until the caller's restart-and-verify does. An exception from
    *install_engine* propagates (the stack is started again, as before); the bundle's never does.

    A bundle swap stops PostgreSQL, which an engine replacement alone does not, and that kills an index
    build in flight. So an *unattended* run, or one that finds the engine busy (:func:`engine_busy_reason`),
    installs the engine as it always did and leaves the bundle alone: the swap is reported pending, and the
    doctor row and the next attended ``nx upgrade`` (the converged-engine leg) take it."""
    from nexus.daemon.replace_quiesce import RestartAfterReplaceError, SharedQuiesce  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    _refuse_if_fenced(config_dir)  # nexus-3rc7t.9: neither the engine nor the bundle is replaced
    pg_bundle.check_pg17_override(config_dir)
    hold = None if _awaits_pg_upgrade(config_dir) else _hold_reason(config_dir, unattended)  # nothing to hold back
    if hold is not None:
        prep = PreparedBundle(tag=tag, done=_pending(config_dir, tag, hold))
    else:
        prep = prepare_refresh(tag, config_dir)
    result: BundleRefresh | None = None
    try:
        with SharedQuiesce(config_dir, restart_after=False) as shared:
            install_engine(shared.guard("engine"))
            result = apply_refresh(prep, config_dir, shared.guard("pg_bundle"))
    except RestartAfterReplaceError as exc:
        if not exc.bundle_not_started:
            raise
        notes = result.notes if result is not None else prep.notes
        return _new_bundle_did_not_start(config_dir, tag, exc, notes)  # the engine is in; the caller starts the service
    finally:
        pg_bundle.discard_staging(pg_bundle.bundle_extract_root(config_dir))
    return result


def _hold_reason(config_dir: Path, unattended: bool) -> str | None:
    """Why a bundle swap must not run now, for a local install with an extracted bundle: an unattended run, or
    a busy engine. ``None`` when it may run (or there is no bundle to swap)."""
    if not refresh_applicable(config_dir):
        return None
    if unattended:
        return "this is an unattended run, and replacing the bundle restarts PostgreSQL"
    busy = engine_busy_reason(config_dir, moves_can_run=not bundle_lacks_pg_background(config_dir))
    return f"{busy}; replacing the bundle restarts PostgreSQL, which stops that work" if busy else None


def _pending(config_dir: Path, tag: str, why: str) -> BundleRefresh:
    """A bundle swap held back: said only when the bundle is behind."""
    if not bundle_outdated(config_dir, tag):
        return BundleRefresh()
    swaps, words = _outlook(config_dir, tag)
    if not swaps:
        return BundleRefresh(problem=words)  # no later run would swap it either
    if below := _below_17(config_dir):  # only an unproven tree can still be swapped there, and nothing runs on it
        return BundleRefresh(needs_human=_unsettled_below_17(config_dir, below, why))
    return BundleRefresh(
        problem=f"held back: {why}",
        next_step=(
            "Run `nx upgrade` when the engine is idle (or "
            f"`nx daemon service install-binary {tag}` to do it now); `nx doctor` has a PostgreSQL bundle row until then."
        ),
    )


def _below_17(config_dir: Path) -> int | None:
    """The data directory's major when it is below 17, else ``None``; an unreadable one is ``None``."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    try:
        major = pg_bundle.cluster_major(config_dir)
    except pg_bundle.PgBundleSwapRefused:
        return None
    return major if major is not None and major < 17 else None


def _unsettled_below_17(config_dir: Path, major: int, why: str) -> str:
    """What to say of an unproven tree beside a data directory of PostgreSQL *major*, below 17, held back for *why*."""
    return (
        f"the swapped-in PostgreSQL bundle is not proven yet, and settling it was held back: {why}. Only an "
        f"attended `nx upgrade` on an idle engine settles it; the data move comes after: "
        f"{pg_upgrade_text(major, config_dir)}."
    )


# -- the idle gate of the converged-engine leg ---------------------------------------------------------


def _engine_status() -> dict | None:
    from nexus.db.http_engine_status import fetch_engine_status  # noqa: PLC0415 - deferred, CLI startup cost

    return fetch_engine_status()


def _service_up(config_dir: Path) -> bool:
    from nexus.db.service_endpoint import discover_lease  # noqa: PLC0415 - deferred, CLI startup cost

    return discover_lease()[0] is not None


def _progress_rows(config_dir: Path) -> int | None:
    """Rows in ``pg_stat_progress_create_index`` and ``pg_stat_progress_vacuum`` (an index build or a
    vacuum in flight), or ``None`` when they cannot be read."""
    try:
        from nexus.db.pg_provision import CREDENTIALS_FILENAME, _read_credentials, discover_pg_binaries  # noqa: PLC0415 - deferred, heavy
        from nexus.health import _run_psql  # noqa: PLC0415 - deferred, heavy

        creds = _read_credentials(config_dir / CREDENTIALS_FILENAME)
        url = creds.get("NX_DB_ADMIN_URL", "")
        proc = _run_psql(
            discover_pg_binaries(config_dir).psql, "127.0.0.1", int(creds["PG_PORT"]),
            url.rstrip("/").rsplit("/", 1)[-1] if "/" in url else "nexus",
            creds.get("NX_DB_ADMIN_USER", "nexus_admin"), creds.get("NX_DB_ADMIN_PASS", ""),
            "SELECT (SELECT count(*) FROM pg_stat_progress_create_index) + "
            "(SELECT count(*) FROM pg_stat_progress_vacuum);",
            timeout=20.0,
        )
        return int(proc.stdout.strip()) if proc.returncode == 0 else None
    except Exception as exc:  # noqa: BLE001 - unreadable is reported as unknown, never as idle
        _log.debug("pg_bundle_refresh_progress_probe_failed", error=str(exc))
        return None


def _is_parked_move(entry: dict) -> bool:
    """A data-move entry whose state is ``blocked:``, ``failed:`` or ``paused:``: the engine reports every open move
    in ``boot_work``, and one of these is waiting, not working (a move blocked on a missing pg_background is exactly
    what the bundle swap fixes, so it must not defer the swap). ``working:``, ``queued:``, ``stalled:`` and every
    entry that is not a move (index builds, the worker's own) are work."""
    what = str(entry.get("what") or "")
    return _is_data_move(entry) and what.partition(":")[0].strip().lower() in ("blocked", "failed", "paused")


def _is_data_move(entry: dict) -> bool:
    return str(entry.get("id") or "").startswith("data-move:")


#: The engine's ``boot_work`` id of a standing P3.4 condition (``IdUniqueIndexPass.HELD_BOOT_WORK_ID``): a table found corrupt (two rows
#: share an id key) or an index of a pass's name that stands with another definition. Both stay visible (``nx doctor``, ``gate3_why``,
#: the engine log at ERROR) and are safe to stop, but nothing is running and neither a restart nor an upgrade clears them: counting
#: them would defer the bundle swap for good (linda 2026-11-23, nexus-p2m1x.22). The building entry (``id-unique-index-pass``) is work.
STANDING_CONDITION_ID = "id-unique-index-held"


def _is_standing_condition(entry: dict) -> bool:
    return str(entry.get("id") or "") == STANDING_CONDITION_ID


#: The engine's ``boot_work`` id of the RDR-229 restart notice (``CompletionBootWork.RESTART_ENTRY_ID``): the stamps are
#: complete and a P3.5b changeset waits for one engine restart. It stays visible (``nx doctor``, ``nx daemon service status``)
#: and is safe to stop, but it is not work: the bundle swap this gate guards IS a restart, and so is the engine replacement of
#: the same ``nx upgrade``, so counting it would defer the very restart that clears it (linda 2026-11-22, nexus-p2m1x.27).
RESTART_NOTICE_ID = "rdr229-restart"


def _is_restart_notice(entry: dict) -> bool:
    return str(entry.get("id") or "") == RESTART_NOTICE_ID


#: The engine's ``boot_work`` ids of the data-move library notes (nexus-azcro, ``LibraryUpgradeBootWork``): a deferred upgrade, which the
#: restart this gate guards is what installs, and retired schemas left for an operator to drop. Visible and safe to stop; not work.
LIBRARY_NOTE_IDS = ("data-move-library-upgrade", "data-move-library-retired")


def _is_library_note(entry: dict) -> bool:
    return str(entry.get("id") or "") in LIBRARY_NOTE_IDS


def engine_busy_reason(config_dir: Path, *, moves_can_run: bool = True) -> str | None:
    """Why the stack should not be bounced now, or ``None`` when it is idle.

    The idle rule of ``scripts/upgrade_boot_writes.py``: ``/v1/status`` ``boot_work`` empty and no
    index build or vacuum running. A service that is not running has nothing in flight. A running
    one whose state cannot be read is not idle: unknown is not idle.

    ``moves_can_run=False`` is for a bundle that lacks pg_background: no data move can run on it, so a
    ``queued:`` or ``working:`` move is waiting for the very swap this gate guards, and counting it as work
    would defer the swap for ever (F33: from 8.2.0 the registered moves were ``queued:`` at the attended
    ``nx upgrade`` and its bundle swap was deferred on them). Index builds and other entries still count; a standing P3.4 condition (:data:`STANDING_CONDITION_ID`) and the RDR-229 restart notice (:data:`RESTART_NOTICE_ID`) do not."""
    status = _engine_status()
    if status is None:
        if not _service_up(config_dir):
            return None
        return "the engine is running but its status cannot be read, so whether it is building indexes is unknown"
    work = [
        e for e in (status.get("boot_work") or [])
        if isinstance(e, dict) and not _is_parked_move(e) and not _is_standing_condition(e) and not _is_restart_notice(e)
        and not _is_library_note(e)
        and (moves_can_run or not _is_data_move(e))
    ]
    if work:
        names = ", ".join(sorted({str(e.get("what") or e.get("id") or "work")[:60] for e in work}))
        return f"the engine reports background work ({names or 'work in progress'})"
    rows = _progress_rows(config_dir)
    if rows is None:
        return "the engine is running but its index builds cannot be read, so whether one is in flight is unknown"
    if rows:
        return f"{rows} index build or vacuum is running"
    return None


def refresh_outdated_bundle(
    tag: str | None, config_dir: Path, *, dry_run: bool, acquire: bool, unattended: bool = False,
) -> list[str]:
    """The convergence leg for an engine that is already the pinned one: a bundle that is behind
    (:func:`bundle_outdated`) is replaced. ``[]`` when there is nothing to do.

    ``dry_run``, ``acquire=False`` (the report-only passes) and ``unattended`` say what is behind and
    change nothing: this leg stops PostgreSQL, which kills an index build in flight, so it never runs
    unprompted. It also defers while the engine reports boot work or an index build. Otherwise the
    stack is stopped once for the swap and started again; a restart that fails is reported, never raised.
    No text offers a swap that :func:`~nexus.daemon.pg_bundle_source.replacement_outlook` says will not happen."""
    if not bundle_outdated(config_dir, tag or ""):
        return []
    lacks = bundle_lacks_pg_background(config_dir)
    behind = (
        UNPROVEN_TEXT if swap_unproven(config_dir)
        else "the installed PostgreSQL bundle lacks pg_background" if lacks
        else "the installed PostgreSQL 17 bundle is behind the one this release takes"
    )
    swaps, words = _outlook(config_dir, tag or "")
    blocked = (
        f"NOTE: {behind} and `nx upgrade` cannot replace it: {words.rstrip('. ')}. "
        + ("Data moves stay blocked; nothing was changed." if lacks else "Nothing was changed.")
    )
    if dry_run:
        if not swaps:
            return [blocked]
        return [f"pending: {behind}; `nx upgrade` replaces it{words} (it stops and restarts PostgreSQL and the storage service)"]
    if not acquire or unattended:
        if not swaps:
            return [blocked]
        return [
            f"NOTE: {behind}{', so data moves stay blocked' if lacks else ''}. "
            "Nothing was changed. Run `nx upgrade` when you can spare a few minutes: it replaces the "
            f"bundle{words} and restarts PostgreSQL and the storage service."
        ]
    if not tag:
        return [f"NOTE: {behind} and no pinned service tag is configured."]
    busy = engine_busy_reason(config_dir, moves_can_run=not lacks)  # without pg_background no move can be running
    if busy:
        if not swaps:
            return [blocked]
        if below := _below_17(config_dir):  # an unproven tree: install-binary would not settle it
            return [f"NEEDS HUMAN: {_unsettled_below_17(config_dir, below, busy)}"]
        return [
            f"NOTE: {behind}; replacing it is deferred: {busy}. Replacing it "
            f"restarts PostgreSQL, which stops that work. Run `nx upgrade` again when the engine is idle, or "
            f"`nx daemon service install-binary {tag}` to do it now."
        ]
    from nexus.daemon.replace_quiesce import RestartAfterReplaceError, SharedQuiesce  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    prep = prepare_refresh(tag, config_dir)  # the download and the staging, with the stack still up
    shared = SharedQuiesce(config_dir)
    result: BundleRefresh | None = None
    try:
        with shared:
            result = apply_refresh(prep, config_dir, shared.guard("pg_bundle"))
    except RestartAfterReplaceError as exc:
        if exc.bundle_not_started:
            notes = result.notes if result is not None else prep.notes
            return _new_bundle_did_not_start(config_dir, tag, exc, notes).lines()
        done = result.lines() if result is not None else []
        swapped = "swapped in" if swap_unproven(config_dir) else "refreshed"
        if exc.slow_start:  # the supervisor is alive and the engine has not answered yet: it may be migrating
            return done + [
                f"NOTE: the PostgreSQL bundle was {swapped} and the stack is still starting: {exc} "
                "Check `nx daemon service status` and `nx doctor`."
            ]
        return done + [
            f"NEEDS HUMAN: the PostgreSQL bundle was {swapped} but the stack could not be started again: {exc}"
        ]
    except Exception as exc:  # noqa: BLE001 - "never raises"
        _log.warning("pg_bundle_refresh_stack_failed", error=str(exc), exc_info=True)
        return [f"NOTE: the PostgreSQL bundle was not refreshed: {exc}"]
    finally:
        pg_bundle.discard_staging(pg_bundle.bundle_extract_root(config_dir))
    return result.lines()


def check_pg_bundle(config_dir: Path | None = None) -> list[Any]:
    """``nx doctor``'s row for the extracted PostgreSQL bundle: a warning while a local install's bundle is behind
    (:func:`bundle_outdated`). Nothing for cloud mode, an install on its own PostgreSQL, or a bundle that is current
    or kept."""
    import nexus.config as _config  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.engine_version import REQUIRED_ENGINE_VERSION  # noqa: PLC0415 - deferred, CLI startup cost
    from nexus.health import HealthResult  # noqa: PLC0415 - deferred: that module is heavy

    config_dir = config_dir if config_dir is not None else _config.nexus_config_dir()
    tag = "engine-service-v" + ".".join(str(p) for p in REQUIRED_ENGINE_VERSION)
    if not bundle_outdated(config_dir, tag):
        return []

    def row(detail: str, fix: str) -> list[Any]:
        return [HealthResult(label="PostgreSQL bundle", ok=False, warn=True, detail=detail, fix_suggestions=[fix])]

    if swap_unproven(config_dir):
        return row(
            UNPROVEN_TEXT,
            "Run nx upgrade when the engine is idle: it starts PostgreSQL on the new bundle, and puts the previous "
            "one back if it does not start",
        )
    lacks = bundle_lacks_pg_background(config_dir)
    if lacks and _pinned_bundle_in_place(config_dir, tag):
        source = bundle_source(config_dir, tag).tag
        return row(
            "the extracted PostgreSQL bundle has no pg_background, and it is the one this release pins",
            f"The release's own bundle ({source}) is missing the extension: report it. Data moves stay blocked until a bundle has it",
        )
    swaps, words = replacement_outlook(config_dir, tag)
    if lacks:
        return row(
            "the extracted PostgreSQL bundle has no pg_background, so every registered data move stays blocked",
            f"nx upgrade replaces the bundle{words} (it restarts PostgreSQL and the storage service; `nx upgrade --dry-run` lists it)"
            if swaps else f"nx upgrade cannot replace it: {words.rstrip('. ')}. Data moves stay blocked",
        )
    return row(
        "the extracted PostgreSQL 17 bundle is behind the one this release takes, and has not been replaced yet",
        f"Run nx upgrade when the engine is idle: it replaces the bundle{words} and restarts PostgreSQL and the storage service"
        if swaps else f"nx upgrade cannot replace it: {words.rstrip('. ')}",
    )
