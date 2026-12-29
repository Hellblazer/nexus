# SPDX-License-Identifier: AGPL-3.0-or-later
"""The published bundles and engine the PostgreSQL 17-to-19 real-bundle gate runs with.

Layout: ``<root>/<tag>/service/`` holds each default bundle archive with the installer's receipt, and
``<root>/<tag>-pg17.12-pair/service/`` the PostgreSQL 17 variant. A pair missing from the test substrate cache is fetched through the product's download, which verifies the release SHA-256 and the
Sigstore signature before it writes the receipt. Every run reads the receipt and rehashes the archive. Set
NX_TEST_MAJOR_PG_BUNDLE_CACHE to read an isolated, already filled cache instead: nothing is fetched into it.

The engine is the released native binary of the target tag, the one develop's live job test runs
(``tests/db/test_pg_major_job_live.py``). The client's engine pin is not moved for it.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from nexus._locking import lock_file, unlock_file
from nexus.daemon import binary_install
from nexus.db.pg_bundle import current_platform_tag
from tests.db._service_fixture import _install_pg_bundle_with_tuf_retry, substrate_cache_root
from tests.db.test_pg_major_job_live import ENGINE_TAG, _released

_CACHE_ENV: str = "NX_TEST_MAJOR_PG_BUNDLE_CACHE"
_OLD_TAG: str = "engine-service-v0.1.156"  # PostgreSQL 17.5, pgvector 0.8.2
_SOURCE_TAG: str = "engine-service-v1.0.2"  # Its 17.12 / 0.8.7 variant
_TARGET_TAG: str = ENGINE_TAG  # PostgreSQL 19.0, pgvector 1.0.0, and the engine the gate runs
#: The variant's own slot: ``<root>/<tag>`` is where the substrate keeps that tag's default (PostgreSQL 19) bundle.
_SOURCE_SLOT: str = f"{_SOURCE_TAG}-pg17.12-pair"


@dataclass(frozen=True)
class MajorAssets:
    """Verified bundle archives for the initial, source and target installs."""

    old: Path
    source: Path
    target: Path


def _verified_archive(root: Path, tag: str, local_name: str, release_name: str, *, slot: str | None = None) -> Path:
    archive = root / (slot or tag) / "service" / local_name
    receipt = archive.parent / binary_install._PG_SIDECAR_NAME  # noqa: SLF001 - installer's cache format
    source_url = binary_install.release_asset_url(tag, release_name)
    prepare = (
        f"Warm the release cache for {source_url} and set {_CACHE_ENV} to its root."
    )
    try:
        meta = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"Cannot read bundle receipt {receipt}. {prepare} ({exc})"
        ) from exc

    identity = {"tag": tag, "asset": local_name, "source_url": source_url}
    if not isinstance(meta, dict) or any(
        meta.get(key) != value for key, value in identity.items()
    ):
        raise RuntimeError(
            f"Wrong release asset in bundle receipt {receipt}. {prepare}"
        )

    try:
        digest = binary_install.compute_sha256(archive)
    except OSError as exc:
        raise RuntimeError(
            f"Cannot read bundle archive {archive}. {prepare} ({exc})"
        ) from exc
    if digest != meta.get("sha256"):
        raise RuntimeError(
            f"SHA-256 mismatch between bundle archive {archive} and receipt {receipt}. {prepare}"
        )
    return archive


def _provision(root: Path, tag: str, *, variant17: bool = False) -> None:
    """Fetch *tag*'s bundle pair into its slot through the product, unless its receipt is already there."""
    name = _SOURCE_SLOT if variant17 else tag
    slot = root / name
    root.mkdir(parents=True, exist_ok=True)
    with (root / f"{name}.provision.lock").open("a+", encoding="utf-8") as handle:  # for a default bundle, the substrate's own lock
        lock_file(handle, blocking=True)
        try:
            if (slot / "service" / binary_install._PG_SIDECAR_NAME).is_file():  # noqa: SLF001
                return
            (slot / "service").mkdir(parents=True, exist_ok=True)
            marker = slot / "postgres" / "PG_VERSION"
            if variant17:
                # The product takes the 17.12 variant beside a data directory older than 17. Saying 17 here would
                # make it ask for the recovery pair of an install that has none.
                marker.parent.mkdir(exist_ok=True)
                marker.write_text("16\n", encoding="ascii")
            try:
                _install_pg_bundle_with_tuf_retry(tag, slot)
            finally:
                if variant17:
                    marker.unlink()
        finally:
            unlock_file(handle)


def released_engine() -> Path:
    """A directory laid out as an install holds it, with the target release's native engine and its receipt."""
    return _released()


def assets() -> MajorAssets:
    """The three exact verified release pairs for this host, fetched into the substrate cache if absent."""
    platform = current_platform_tag()
    if platform not in {"mac-arm64", "linux-amd64", "linux-arm64", "windows-x64"}:
        raise RuntimeError(
            f"The PostgreSQL major-upgrade rehearsal has no bundle target for {platform}."
        )
    override = os.environ.get(_CACHE_ENV, "").strip()
    root = (Path(override) if override else substrate_cache_root()).absolute()
    if not override:
        _provision(root, _OLD_TAG)
        _provision(root, _SOURCE_TAG, variant17=True)
        _provision(root, _TARGET_TAG)
    name = binary_install.pg_bundle_asset_name(platform)
    variant = f"{name.removesuffix('.txz')}-pg17.12-vector0.8.7-pgbg2.0.5.txz"
    return MajorAssets(
        old=_verified_archive(root, _OLD_TAG, name, name),
        source=_verified_archive(root, _SOURCE_TAG, name, variant, slot=_SOURCE_SLOT),
        target=_verified_archive(root, _TARGET_TAG, name, name),
    )
