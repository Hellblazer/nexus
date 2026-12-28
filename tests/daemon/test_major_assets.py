# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real major-upgrade gate reads only release-matched cached bundle pairs."""

import hashlib
import json
from pathlib import Path

import pytest

from tests.daemon import _major_assets

_OLD = "engine-service-v0.1.156"
_SOURCE = "engine-service-v1.0.2"
_TARGET = "engine-service-v1.0.4"
_SOURCE_SLOT = f"{_SOURCE}-pg17.12-pair"
_RELEASES = "https://github.com/Hellblazer/nexus/releases/download"
_NAME = "nexus-pg-linux-amd64.txz"
_VARIANT = "nexus-pg-linux-amd64-pg17.12-vector0.8.7-pgbg2.0.5.txz"


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(_major_assets, "current_platform_tag", lambda: "linux-amd64")
    monkeypatch.setenv("NX_TEST_SUBSTRATE_CACHE", str(tmp_path))
    monkeypatch.delenv("NX_TEST_MAJOR_PG_BUNDLE_CACHE", raising=False)

    def no_fetch(tag: str, slot: Path) -> None:
        raise AssertionError(f"a filled cache must not be fetched into: {tag}")

    monkeypatch.setattr(_major_assets, "_install_pg_bundle_with_tuf_retry", no_fetch)
    for tag, release_name in ((_OLD, _NAME), (_SOURCE, _VARIANT), (_TARGET, _NAME)):
        service = tmp_path / (_SOURCE_SLOT if tag == _SOURCE else tag) / "service"
        service.mkdir(parents=True)
        content = f"test asset {release_name} from {tag}".encode()
        (service / _NAME).write_bytes(content)
        (service / "nexus-pg.meta.json").write_text(
            json.dumps(
                {
                    "tag": tag,
                    "asset": _NAME,
                    "source_url": f"{_RELEASES}/{tag}/{release_name}",
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            ),
            encoding="utf-8",
        )
    return tmp_path


def test_reads_all_three_cached_release_pairs(cache: Path) -> None:
    result = _major_assets.assets()
    assert (result.old, result.source, result.target) == tuple(
        cache / slot / "service" / _NAME for slot in (_OLD, _SOURCE_SLOT, _TARGET)
    )


def test_explicit_lab_cache_does_not_fall_back(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NX_TEST_MAJOR_PG_BUNDLE_CACHE", str(cache / "missing"))
    with pytest.raises(RuntimeError, match=r"missing.*engine-service-v0\.1\.156"):
        _major_assets.assets()


def test_same_tag_default_cannot_stand_in_for_pg17_variant(cache: Path) -> None:
    receipt = cache / _SOURCE_SLOT / "service" / "nexus-pg.meta.json"
    meta = json.loads(receipt.read_text(encoding="utf-8"))
    meta["source_url"] = f"{_RELEASES}/{_SOURCE}/{meta['asset']}"
    receipt.write_text(json.dumps(meta), encoding="utf-8")

    with pytest.raises(RuntimeError, match=r"pg17\.12-vector0\.8\.7-pgbg2\.0\.5"):
        _major_assets.assets()


def test_bundle_bytes_must_match_installer_receipt(cache: Path) -> None:
    archive = cache / _TARGET / "service" / _NAME
    archive.write_bytes(b"changed after verification")

    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        _major_assets.assets()


def test_a_pair_missing_from_the_substrate_cache_is_fetched(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 17.12 variant is asked for beside a data directory older than 17, which is how the product picks it,
    and it does not share the slot of the same tag's default bundle."""
    default = cache / _SOURCE / "service"
    default.mkdir(parents=True)
    (default / "nexus-pg.meta.json").write_text("{}", encoding="utf-8")
    service = cache / _SOURCE_SLOT / "service"
    content = (service / _NAME).read_bytes()
    meta = (service / "nexus-pg.meta.json").read_text(encoding="utf-8")
    (service / _NAME).unlink()
    (service / "nexus-pg.meta.json").unlink()
    asked = []

    def fetch(tag: str, slot: Path) -> None:
        marker = slot / "postgres" / "PG_VERSION"
        asked.append((tag, marker.read_text(encoding="ascii") if marker.is_file() else None))
        (slot / "service" / _NAME).write_bytes(content)
        (slot / "service" / "nexus-pg.meta.json").write_text(meta, encoding="utf-8")

    monkeypatch.setattr(_major_assets, "_install_pg_bundle_with_tuf_retry", fetch)

    assert _major_assets.assets().source == service / _NAME
    assert asked == [(_SOURCE, "16\n")]
    assert not (cache / _SOURCE_SLOT / "postgres" / "PG_VERSION").exists()


def test_windows_release_pairs(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_major_assets, "current_platform_tag", lambda: "windows-x64")
    name = "nexus-pg-windows-x64.txz"
    for slot in (_OLD, _SOURCE_SLOT, _TARGET):
        service = cache / slot / "service"
        (service / _NAME).rename(service / name)
        receipt = service / "nexus-pg.meta.json"
        receipt.write_text(receipt.read_text(encoding="utf-8").replace("linux-amd64", "windows-x64"), encoding="utf-8")
    result = _major_assets.assets()
    assert (result.old, result.source, result.target) == tuple(
        cache / slot / "service" / name for slot in (_OLD, _SOURCE_SLOT, _TARGET)
    )
