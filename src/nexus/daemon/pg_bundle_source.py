# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which PostgreSQL bundle asset an install takes from a release, and its download (nexus-lyfv5).

One release, engine-service-v1.0.2, carries a PostgreSQL 19 default beside a PostgreSQL 17 variant, and later ordinary
tags publish only the PostgreSQL 19 default (engine-service-v1.0.0 and v1.0.1 failed qualification and are never
published). A bundle swap never changes the major version (:mod:`nexus.db.pg_bundle`), so once the asked tag is 1.0.0
or later, an install whose data directory is PostgreSQL 17 takes that one release's variant, whatever the pin has moved
to. So does one whose data directory is older: ``nx daemon service pg-upgrade`` takes it to the bundle's PostgreSQL 17.
Every other install takes the asked tag's default.

The archive is always stored under the default name. In the sidecar ``asset`` is that local name, which the lost-tree
recovery check reads, and ``source_url`` names the release asset the bytes came from.
"""
from __future__ import annotations

import re
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from nexus.daemon.binary_install import _SignatureChecker

_log = structlog.get_logger(__name__)

#: The one release with a PostgreSQL 17 bundle beside its PostgreSQL 19 default. Fixed, never derived from the pin:
#: ordinary tags after it build only the default.
PG17_SOURCE_TAG: str = "engine-service-v1.0.2"

#: The pgvector of that release's PostgreSQL 17 variant (``scripts/pg_candidate_manifest.py`` names the assets).
PG17_VARIANT_VECTOR: str = "0.8.7"

_FIRST_PG19_DEFAULT = (1, 0, 0)
_TAG_RE = re.compile(r"engine-service-v(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class BundleSource:
    """The release asset an install takes: *asset* of *tag*, holding PostgreSQL *pg_major*. *vector* is its pgvector
    version where the asset's name states it (the PostgreSQL 17 variant), else ``None``."""

    tag: str
    asset: str
    pg_major: int
    vector: str | None = None


def bundle_source(
    config_dir: Path, tag: str, platform_tag: str | None = None, *, target_major: int | None = None,
) -> BundleSource:
    """What the install under *config_dir* takes when *tag*'s bundle is asked for. Reads ``PG_VERSION`` only for a
    tag whose default is PostgreSQL 19; raises ``PgBundleSwapRefused`` when that file cannot be read.

    *target_major* 19 is the major-version migration's question: *tag*'s default asset whatever the data directory is,
    so nothing is read from it. A tag with no PostgreSQL 19 default raises ``PgBundleSwapRefused``. The answer is for
    :mod:`nexus.daemon.pg_bundle_next` to stage beside the live tree, never for a bundle swap."""
    from nexus.daemon.binary_install import pg_bundle_asset_name  # noqa: PLC0415 - binary_install re-exports from here
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    if target_major not in (None, 19):
        raise ValueError(f"the only migration target is PostgreSQL 19, not {target_major}")
    default = pg_bundle_asset_name(platform_tag)
    match = _TAG_RE.fullmatch(tag)
    pg19_default = match is not None and tuple(int(p) for p in match.groups()) >= _FIRST_PG19_DEFAULT
    if target_major == 19:
        if not pg19_default:
            raise pg_bundle.PgBundleSwapRefused(f"{tag} publishes no PostgreSQL 19 bundle")
        return BundleSource(tag, default, 19)
    if not pg19_default:
        return BundleSource(tag, default, 17)
    cluster = pg_bundle.cluster_major(config_dir)
    if cluster is None or cluster > 17:
        return BundleSource(tag, default, 19)
    variant = f"{default.removesuffix('.txz')}-pg17.12-vector{PG17_VARIANT_VECTOR}-pgbg2.0.5.txz"
    return BundleSource(PG17_SOURCE_TAG, variant, 17, PG17_VARIANT_VECTOR)


def sidecar_is_from(meta: dict, source: BundleSource) -> bool:
    """True when the sidecar *meta* records *source*'s tag and release asset. The tag alone does not say which: the
    PostgreSQL 17 source release has two assets an install can hold under the one local name."""
    recorded = str(meta.get("source_url") or meta.get("asset") or "").rsplit("/", 1)[-1]
    return meta.get("tag") == source.tag and recorded == source.asset


def _release_identity(tag: str) -> str:
    """The signing identity of *tag*'s own release run, and no other tag's."""
    from nexus.daemon.binary_install import CERT_IDENTITY_REGEXP  # noqa: PLC0415 - binary_install re-exports from here

    workflow, _any_tag = CERT_IDENTITY_REGEXP.rsplit("engine-service-v", 1)
    return workflow + re.escape(tag)


def pg_upgrade_command(major: int | str, config_dir: Path | None) -> str:
    """The dry-run command for the data directory under *config_dir*, of PostgreSQL *major*. ``None`` names no
    directory, so the command takes its default."""
    named = "" if config_dir is None else f" --config-dir {shlex.quote(str(config_dir))}"
    if str(major) == "17":
        return f"nx daemon service pg-upgrade{named}"
    return f"nx daemon service pg-upgrade --old-bin <bin dir of PostgreSQL {major}>{named}"


def pg_upgrade_text(major: int, config_dir: Path) -> str:
    """Describe the supported next upgrade for this cluster."""
    if major == 17:
        return f"PostgreSQL 17 to 19: run `{pg_upgrade_command(major, config_dir)}` for a dry run, then add --apply."
    return (
        f"the data directory is PostgreSQL {major}, which the engine does not run on: "
        f"`{pg_upgrade_command(major, config_dir)}` (a dry run; --apply upgrades) moves it to PostgreSQL 17"
    )


def replacement_outlook(config_dir: Path, tag: str) -> tuple[bool, str]:
    """Whether replacing the extracted bundle from *tag* can work, read before any download, so no text promises a
    swap that will not happen. ``(True, words)``: *words* names the PostgreSQL 17 variant when it is the route.
    ``(False, why)``: an override holds or refuses it, the major versions differ, or the variant's pgvector is not on
    the installed release line."""
    from nexus.db import pg_bundle  # noqa: PLC0415 - deferred, CLI startup cost

    try:
        source = bundle_source(config_dir, tag)
        major = pg_bundle.cluster_major(config_dir)
        held = pg_bundle.override_held_pg17(config_dir)
    except pg_bundle.PgBundleSwapRefused as exc:
        return False, str(exc)
    if held is not None:
        return False, f"NEXUS_PG_BIN or NEXUS_PG_BUNDLE holds the PostgreSQL 17 package at {held}; unset it first"
    if major is not None and major < 17:
        return False, f"{pg_upgrade_text(major, config_dir)}, and a bundle swap moves no data"
    if major is not None and major != source.pg_major:
        return False, (
            f"the data directory is PostgreSQL {major} and the bundle of {source.tag} is PostgreSQL "
            f"{source.pg_major}, and a bundle swap moves no data"
        )
    if source.vector is None:
        return True, ""
    try:
        installed = pg_bundle._vector_default(pg_bundle.bundle_extract_root(config_dir))  # noqa: SLF001 - the guard's own reading
    except pg_bundle.PgBundleSwapRefused as exc:
        return False, str(exc)
    if not pg_bundle._keeps_vector_line(installed, source.vector):  # noqa: SLF001 - the guard's own rule
        return False, (
            f"the PostgreSQL 17 bundle of {source.tag} has pgvector {source.vector}, the installed one is "
            f"{installed or 'unreadable'}, and that change is refused"
        )
    return True, f" with the PostgreSQL 17 bundle of {source.tag}"


def install_pg_bundle(
    tag: str,
    config_dir: Path,
    *,
    installed_by: str = "",
    checker: _SignatureChecker | None = None,
    download_dir: Path | None = None,
    platform_tag: str | None = None,
    notes: list[str] | None = None,
) -> tuple[Path, dict]:
    """Download, verify, and atomically place the PG bundle for *tag* (:func:`bundle_source` says which asset).

    Same two fail-closed gates and sigstore pin as ``install_binary``
    (one verified seam, RDR-161 Open Question 2). Places
    ``nexus-pg-<platform>.txz`` with a provenance sidecar at
    ``<config_dir>/service/``, or beside it while an extracted tree still needs
    the current pair (``pg_bundle_refresh.place_verified_archive``). Returns
    ``(placed_path, provenance)``; the provenance ``tag`` is the release the
    bytes came from, which is not *tag* for the PostgreSQL 17 variant.

    An archive already in place with the same bytes is left alone (nexus-86aaz):
    a fresh copy of identical bytes would carry a new mtime for no reason. The
    sidecar is written either way. *notes* gets what was kept of a pair written over.
    """
    # Module attributes, read at call time: tests replace these seams on binary_install.
    from nexus.daemon import binary_install  # noqa: PLC0415 - binary_install re-exports from here
    from nexus.daemon.pg_bundle_refresh import place_verified_archive  # noqa: PLC0415 - deferred import

    binary_install._validate_tag(tag)  # noqa: SLF001
    source = bundle_source(config_dir, tag, platform_tag)
    # The PostgreSQL 17 variant comes from one fixed release: only that release's signature is accepted for it.
    pinned = {"identity_regexp": _release_identity(source.tag)} if source.vector else {}
    with tempfile.TemporaryDirectory(
        dir=str(download_dir) if download_dir else None, prefix="nx_install_pgbundle_"
    ) as td:
        asset, digest, asset_url = binary_install._fetch_verified(source.tag, source.asset, Path(td), checker, **pinned)  # noqa: SLF001
        dest = binary_install.pg_bundle_dest(config_dir, platform_tag=platform_tag)
        provenance = binary_install._provenance(source.tag, dest.name, digest, asset_url, installed_by)  # noqa: SLF001
        placed = place_verified_archive(config_dir, asset, dest, provenance, notes)

    _log.info(
        "service_pg_bundle_installed",
        dest=str(placed),
        tag=source.tag,
        asset=source.asset,
        sha256=digest[:12],
    )
    return placed, provenance
