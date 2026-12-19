# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate-only: install the engine from the assets of a DRAFT engine release.

A draft release has no public download URL, so the legs of an emergency patch
release that need the new engine before ``promote-release`` publishes it (the
package-upgrade, fresh-install MVV and 6e upgrade-rehearsal legs) cannot reach
it through :func:`nexus.daemon.binary_install._download`. The operator fetches
the draft's assets once, with their own authenticated ``gh``
(the fetch step of the release skill's emergency-legs paragraph), into a directory; this module serves the
product's download of that one tag from the directory instead of the network.

Nothing else changes. The bytes still go through the same two fail-closed
gates (sha256 sidecar, then the sigstore signature pinned to the engine
release workflow) in the callers, so a directory entry that was altered fails
exactly as a corrupt download does. The token never enters the container, the
throwaway HOME or a remote host: only the fetched files travel.

The opt-in is two environment variables, set by a gate leg and by nothing in
the product: ``NX_ENGINE_FROM_DRAFT=<engine tag>`` and ``NX_ENGINE_DRAFT_DIR``.
It names one tag, so any other release (the previous engine of an upgrade
leg, the model files) still comes from the published path. The first use in a
process says so on stderr and in the log. The ``--acquire`` gate on the
PUBLISHED bytes stays required before the client tag (release skill, step 5 of
the engine-release skill).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import click
import structlog

from nexus.daemon.binary_install import (
    BinaryDownloadError,
    _split_release_url,
    archive_asset_name,
    pg_bundle_asset_name,
)

_log = structlog.get_logger(__name__)

ENGINE_FROM_DRAFT_ENV = "NX_ENGINE_FROM_DRAFT"
ENGINE_DRAFT_DIR_ENV = "NX_ENGINE_DRAFT_DIR"
#: File in the fetched directory naming the tag it was fetched for. A directory
#: fetched for another release is refused, so a stale one cannot stand in.
DRAFT_MARKER = "DRAFT-RELEASE"
_SIDECARS = (".sha256", ".sigstore.json")

_announced: set[str] = set()


class DraftEngineError(BinaryDownloadError):
    """The draft opt-in is set and the engine asset cannot be served from it.

    A :class:`BinaryDownloadError`, so every caller stays fail-closed. Not a
    ``BinaryAssetAbsentError``: ``install_binary`` reads that one as "a release
    from before the POSIX archives" and would fall back to the single file,
    which a draft that is still filling would then fail on with a worse message.
    """


def draft_tag() -> str | None:
    """The engine tag to take from a draft, or None (the default: published only)."""
    return os.environ.get(ENGINE_FROM_DRAFT_ENV, "").strip() or None


def draft_dir() -> Path | None:
    raw = os.environ.get(ENGINE_DRAFT_DIR_ENV, "").strip()
    return Path(raw) if raw else None


def required_assets(platform_tag: str | None = None) -> tuple[str, ...]:
    """The files one platform's install reads from the release: the engine archive
    and the PostgreSQL bundle, each with its sha256 and sigstore sidecars."""
    return tuple(
        f"{base}{suffix}"
        for base in (archive_asset_name(platform_tag), pg_bundle_asset_name(platform_tag))
        for suffix in ("", *_SIDECARS)
    )


def missing_assets(directory: Path, platform_tag: str | None = None) -> list[str]:
    return [n for n in required_assets(platform_tag) if not (directory / n).is_file()]


def _announce(tag: str, directory: Path) -> None:
    if tag in _announced:
        return
    _announced.add(tag)
    _log.warning("engine_from_draft_release", tag=tag, directory=str(directory))
    click.echo(
        f"ENGINE FROM DRAFT RELEASE {tag}: gate-only. These bytes come from {directory}, not a published "
        "release; they pass the same sha256 and signature checks. Never an end-user install. The "
        "published bytes must still pass the `--acquire` gate before the client tag.",
        err=True,
    )


def stage_asset(url: str, dest: Path) -> bool:
    """Copy the asset *url* names to *dest* when it belongs to the drafted tag.

    True when served from the directory; False when the opt-in is off or *url* is
    another release's (the caller downloads as before). Raises
    :class:`DraftEngineError` when the opt-in is on for this tag and the asset
    cannot be served, naming it and what the directory holds.
    """
    tag = draft_tag()
    if tag is None:
        return False
    parsed = _split_release_url(url)
    if parsed is None or parsed[0] != tag:
        return False
    name = parsed[1]
    directory = draft_dir()
    if directory is None:
        raise DraftEngineError(
            f"{ENGINE_FROM_DRAFT_ENV}={tag} is set but {ENGINE_DRAFT_DIR_ENV} is not: "
            f"fetch the draft (the release skill's emergency-legs paragraph) and point {ENGINE_DRAFT_DIR_ENV} at the directory."
        )
    marker = directory / DRAFT_MARKER
    held = marker.read_text(encoding="utf-8").strip() if marker.is_file() else None
    if held != tag:
        raise DraftEngineError(
            f"{directory} is not a fetched copy of the draft {tag} "
            f"({DRAFT_MARKER}: {held or 'absent'}): fetch the draft again."
        )
    src = directory / name
    if not src.is_file():
        present = sorted(p.name for p in directory.iterdir() if p.is_file() and p.name != DRAFT_MARKER)
        raise DraftEngineError(
            f"draft release {tag} has no {name} in {directory}: the draft has not got it attached yet, "
            f"or the directory was fetched before it was. Present: {', '.join(present) or 'nothing'}. "
            "If those are another platform's files, fetch the platform this host runs (the fetch step takes "
            "--platform more than once); if the draft has not got it attached yet, fetch again once the engine "
            "release workflow's job that uploads it has finished."
        )
    _announce(tag, directory)
    try:
        shutil.copyfile(src, dest)
    except OSError as exc:
        raise DraftEngineError(f"cannot read {src} (a container's user needs a world-readable mount): {exc}") from exc
    return True
