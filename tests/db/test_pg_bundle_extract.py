# SPDX-License-Identifier: AGPL-3.0-or-later
"""P3.4 local-distribution first-run bundle extraction (RDR-157, bead nexus-vwvv5.13).

The local distribution ships, ship-alongside (CA-2 verdict, bead nexus-vwvv5.11),
a ``nexus-pg-<platform>.txz`` next to the native binary. On first run nexus must:

  1. LOCATE that archive (explicit ``NEXUS_PG_BUNDLE`` override, else a
     conventional ``nexus-pg-<tag>.txz`` in known search dirs),
  2. EXTRACT it to a stable cache dir under the config dir (idempotently — a
     re-run must NOT re-extract), and
  3. SELECT it for provisioning by handing back the bundle's ``bin/`` dir, which
     the caller exports as ``NEXUS_PG_BIN`` so the existing
     :func:`nexus.db.pg_provision.discover_pg_binaries` /
     :func:`~nexus.db.pg_provision.provision` flow runs unchanged.

These are pure filesystem-orchestration tests over a SYNTHETIC bundle (four stub
binaries under ``bundle/bin`` + the ``.build_prefix`` marker, built by the
``make_pg_bundle_txz`` fixture in ``tests/conftest.py``); they do not run
PostgreSQL. The real extract→initdb→provision→``CREATE EXTENSION vector``
round-trip is proven against a genuine artifact by
``tests/db/test_pg_bundle_relocation.py``.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import platform
import tarfile
from pathlib import Path

import pytest

from nexus.db import pg_bundle
from nexus.db.pg_provision import PgBinaries


class _CountingQuiesce:
    """A quiesce that records how often a swap entered it, and stops nothing: the
    tests below are about the extraction, not the stop (see
    tests/daemon/test_posix_upgrade_replace.py), and this keeps them off the real
    process table."""

    def __init__(self) -> None:
        self.entered = 0

    def __enter__(self) -> None:
        self.entered += 1

    def __exit__(self, *_exc: object) -> None:
        return None


# ── platform tag ────────────────────────────────────────────────────────────────


def test_current_platform_tag_matches_ci_artifact_naming() -> None:
    """The tag must match the CI artifact names (nexus-pg-<tag>.txz)."""
    tag = pg_bundle.current_platform_tag()
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "darwin":
        assert tag == ("mac-arm64" if machine in {"arm64", "aarch64"} else "mac-x64")
    elif sys_name == "linux":
        assert tag == ("linux-arm64" if machine in {"aarch64", "arm64"} else "linux-amd64")
    elif sys_name == "windows":
        assert tag == "windows-x64"
    # Targets with a real artifact (windows-x64 from RDR-224).
    assert tag in {"mac-arm64", "mac-x64", "linux-amd64", "linux-arm64", "windows-x64"}


# ── locate_bundle_archive ───────────────────────────────────────────────────────


def test_locate_via_explicit_env_override(tmp_path, monkeypatch, make_pg_bundle_txz) -> None:
    archive = make_pg_bundle_txz(tmp_path, "nexus-pg-mac-arm64.txz")
    monkeypatch.setenv(pg_bundle.BUNDLE_ENV, str(archive))
    assert pg_bundle.locate_bundle_archive() == archive


def test_locate_env_override_missing_fails_loud(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(pg_bundle.BUNDLE_ENV, str(tmp_path / "nope.txz"))
    with pytest.raises(FileNotFoundError, match=pg_bundle.BUNDLE_ENV):
        pg_bundle.locate_bundle_archive()


def test_locate_via_conventional_name_in_search_dir(tmp_path, monkeypatch, make_pg_bundle_txz) -> None:
    monkeypatch.delenv(pg_bundle.BUNDLE_ENV, raising=False)
    tag = pg_bundle.current_platform_tag()
    archive = make_pg_bundle_txz(tmp_path, f"nexus-pg-{tag}.txz")
    assert pg_bundle.locate_bundle_archive(search_dirs=[tmp_path]) == archive


def test_locate_returns_none_when_absent(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(pg_bundle.BUNDLE_ENV, raising=False)
    assert pg_bundle.locate_bundle_archive(search_dirs=[tmp_path]) is None


def test_locate_ignores_wrong_platform_archive(tmp_path, monkeypatch, make_pg_bundle_txz) -> None:
    """A bundle for a different platform must not be picked up by convention."""
    monkeypatch.delenv(pg_bundle.BUNDLE_ENV, raising=False)
    tag = pg_bundle.current_platform_tag()
    other = "linux-amd64" if tag != "linux-amd64" else "mac-arm64"
    make_pg_bundle_txz(tmp_path, f"nexus-pg-{other}.txz")
    assert pg_bundle.locate_bundle_archive(search_dirs=[tmp_path]) is None


# ── extract_bundle ──────────────────────────────────────────────────────────────


def test_extract_bundle_returns_bin_dir_with_all_binaries(tmp_path, make_pg_bundle_txz) -> None:
    archive = make_pg_bundle_txz(tmp_path)
    extract_root = tmp_path / "cache"
    bin_dir = pg_bundle.extract_bundle(archive, extract_root)
    assert bin_dir == pg_bundle.bundle_bin_dir(extract_root)
    assert PgBinaries.from_dir(bin_dir).all_present()
    assert (extract_root / "bundle" / ".build_prefix").is_file()


def test_extract_bundle_is_idempotent_no_reextract(tmp_path, make_pg_bundle_txz) -> None:
    archive = make_pg_bundle_txz(tmp_path)
    extract_root = tmp_path / "cache"
    bin_dir = pg_bundle.extract_bundle(archive, extract_root)
    # Stamp a sentinel inside the extracted tree; a re-extract would wipe it.
    sentinel = PgBinaries.from_dir(bin_dir).initdb  # initdb.exe on Windows
    sentinel.write_text("MUTATED-BY-TEST\n")
    again = pg_bundle.extract_bundle(archive, extract_root)
    assert again == bin_dir
    assert sentinel.read_text() == "MUTATED-BY-TEST\n", "re-extract clobbered an existing tree"


def test_extract_bundle_reextracts_when_handed_a_DIFFERENT_archive(
    tmp_path, make_pg_bundle_txz
) -> None:
    """nexus-b878d sibling nexus-xzop6: the marker must carry archive identity.

    It previously recorded only ``source=<path>`` and nothing ever read it, so
    ``is_bundle_extracted`` returned True for any complete prior tree and a
    NEW archive was silently ignored — the old binaries stayed in place and
    'pg_bundle_already_extracted' was logged. Latent only because PG_VERSION
    has been 17.5 for the whole shipped history; the first bundle bump would
    have left every existing install on the old PostgreSQL.
    """
    extract_root = tmp_path / "cache"
    first = make_pg_bundle_txz(tmp_path, "nexus-pg-first.txz")
    bin_dir = pg_bundle.extract_bundle(first, extract_root)
    initdb = PgBinaries.from_dir(bin_dir).initdb  # initdb.exe on Windows
    initdb.write_text("FROM-FIRST-ARCHIVE\n")

    # A genuinely different archive: distinct file, distinct content.
    second = make_pg_bundle_txz(tmp_path / "second", "nexus-pg-second.txz", variant="second")
    again = pg_bundle.extract_bundle(second, extract_root, quiesce=contextlib.nullcontext())

    assert again == bin_dir
    assert initdb.read_text() != "FROM-FIRST-ARCHIVE\n", (
        "a different archive must re-extract, not return the old binaries"
    )


def test_extract_bundle_records_archive_identity_in_the_marker(
    tmp_path, make_pg_bundle_txz
) -> None:
    """The marker is the thing that makes the re-extract decision possible."""
    archive = make_pg_bundle_txz(tmp_path)
    extract_root = tmp_path / "cache"
    pg_bundle.extract_bundle(archive, extract_root)
    marker = (extract_root / pg_bundle._EXTRACT_MARKER).read_text()
    assert marker == f"sha256={hashlib.sha256(archive.read_bytes()).hexdigest()}\n"


def test_a_failed_reextract_leaves_the_WORKING_bundle_intact(
    tmp_path, make_pg_bundle_txz
) -> None:
    """The highest-traffic path in the whole change, and the dangerous one.

    Every pre-xzop6 install carries the old marker format (source=<path> with
    no size=), which cannot be compared and so counts as a mismatch — meaning
    the ENTIRE existing fleet takes the re-extract branch once, on first
    upgrade, with a byte-identical archive. If that branch deleted the
    known-good tree before proving the replacement, any failure (truncated
    archive, disk full, permissions) would leave the install with no
    PostgreSQL at all.
    """
    extract_root = tmp_path / "cache"
    good = make_pg_bundle_txz(tmp_path, "nexus-pg-good.txz")
    bin_dir = pg_bundle.extract_bundle(good, extract_root)
    PgBinaries.from_dir(bin_dir).initdb.write_text("THE-WORKING-BUNDLE\n")

    # Simulate a pre-xzop6 install: marker with no comparable identity.
    (extract_root / pg_bundle._EXTRACT_MARKER).write_text(f"source={good}\n")

    # A corrupt archive: extraction must fail...
    corrupt = tmp_path / "nexus-pg-corrupt.txz"
    corrupt.write_bytes(b"not a tarball at all")
    with pytest.raises(Exception):
        pg_bundle.extract_bundle(corrupt, extract_root, quiesce=contextlib.nullcontext())

    # ...and the bundle that was working before the call must still be there.
    assert pg_bundle.is_bundle_extracted(extract_root), (
        "a failed re-extract destroyed the working bundle"
    )
    assert PgBinaries.from_dir(bin_dir).initdb.read_text() == "THE-WORKING-BUNDLE\n"


def test_an_incomplete_replacement_archive_also_leaves_the_bundle_intact(
    tmp_path, make_pg_bundle_txz
) -> None:
    """Same guarantee for a well-formed tarball that is not a real bundle."""
    extract_root = tmp_path / "cache"
    good = make_pg_bundle_txz(tmp_path, "nexus-pg-good2.txz")
    bin_dir = pg_bundle.extract_bundle(good, extract_root)
    PgBinaries.from_dir(bin_dir).initdb.write_text("THE-WORKING-BUNDLE\n")
    (extract_root / pg_bundle._EXTRACT_MARKER).write_text(f"source={good}\n")

    no_prefix = make_pg_bundle_txz(
        tmp_path / "noprefix", "nexus-pg-noprefix2.txz", with_build_prefix=False
    )
    with pytest.raises(RuntimeError, match="build_prefix|relocation"):
        pg_bundle.extract_bundle(no_prefix, extract_root, quiesce=contextlib.nullcontext())

    assert pg_bundle.is_bundle_extracted(extract_root)
    assert PgBinaries.from_dir(bin_dir).initdb.read_text() == "THE-WORKING-BUNDLE\n"


def test_a_lost_tree_restore_refused_at_the_lock_leaves_no_staged_tree(
    tmp_path, make_pg_bundle_txz, monkeypatch
) -> None:
    """nexus-3rc7t.15: the fence can refuse after the tree is staged; the swap path removes ``.incoming`` then,
    and so must the restore of a tree the cache lost."""
    from nexus.daemon.binary_install import pg_bundle_dest

    archive = pg_bundle_dest(tmp_path)  # the recovery copy a lost tree is restored from
    archive.parent.mkdir(parents=True)
    archive.write_bytes(make_pg_bundle_txz(tmp_path / "archives").read_bytes())
    extract_root = tmp_path / "pg-bundle"
    (tmp_path / "postgres").mkdir()
    (tmp_path / "postgres/PG_VERSION").write_text("17\n")
    incoming = extract_root.with_name("pg-bundle.incoming")
    staged = []

    def refuse(*_args, **_kwargs):
        staged.append(incoming.is_dir())
        raise pg_bundle.PgBundleFrozenError("an upgrade started")

    monkeypatch.setattr(pg_bundle, "_start_fence", refuse)
    monkeypatch.setattr(pg_bundle, "bundle_major", lambda _bin_dir: 17)  # the stub programs report no version

    with pytest.raises(pg_bundle.PgBundleFrozenError):
        pg_bundle.extract_bundle(archive, extract_root)

    assert staged == [True], "the refusal must come after the tree was staged"
    assert not incoming.exists() and not extract_root.exists()


def test_a_pre_xzop6_marker_upgrades_in_place_without_losing_the_bundle(
    tmp_path, make_pg_bundle_txz
) -> None:
    """The benign fleet-wide case: same archive, old marker → adopt the new
    format, keep serving."""
    extract_root = tmp_path / "cache"
    archive = make_pg_bundle_txz(tmp_path)
    pg_bundle.extract_bundle(archive, extract_root)
    (extract_root / pg_bundle._EXTRACT_MARKER).write_text(f"source={archive}\n")

    bin_dir = pg_bundle.extract_bundle(archive, extract_root, quiesce=contextlib.nullcontext())

    assert PgBinaries.from_dir(bin_dir).all_present()
    marker = (extract_root / pg_bundle._EXTRACT_MARKER).read_text()
    assert marker.startswith("sha256="), "marker upgraded to the new format"
    # No staging or backup residue left behind.
    assert not (extract_root.parent / (extract_root.name + ".incoming")).exists()
    assert not (extract_root.parent / (extract_root.name + ".replaced")).exists()


def test_a_copy_of_the_same_bytes_with_a_new_mtime_is_the_same_archive(
    tmp_path, make_pg_bundle_txz
) -> None:
    """nexus-86aaz: identity is the archive's content. ``install-binary`` places the
    archive by a fresh copy, so an identical bundle arrived with a new mtime and was
    swapped in (with the stack stopped) on every run."""
    extract_root = tmp_path / "cache"
    archive = make_pg_bundle_txz(tmp_path)
    bin_dir = pg_bundle.extract_bundle(archive, extract_root)
    PgBinaries.from_dir(bin_dir).initdb.write_text("MUTATED-BY-TEST\n")

    copy = tmp_path / "placed" / "nexus-pg-copy.txz"
    copy.parent.mkdir()
    copy.write_bytes(archive.read_bytes())
    os.utime(copy, ns=(archive.stat().st_atime_ns, archive.stat().st_mtime_ns + 5_000_000_000))
    swaps = _CountingQuiesce()
    pg_bundle.extract_bundle(copy, extract_root, quiesce=swaps)

    assert swaps.entered == 0, "same bytes: nothing is swapped, so nothing is stopped"
    assert PgBinaries.from_dir(bin_dir).initdb.read_text() == "MUTATED-BY-TEST\n"


def test_a_different_archive_swaps_once(tmp_path, make_pg_bundle_txz) -> None:
    extract_root = tmp_path / "cache"
    first = make_pg_bundle_txz(tmp_path, "nexus-pg-first.txz")
    second = make_pg_bundle_txz(tmp_path / "second", "nexus-pg-second.txz", variant="second")
    assert first.read_bytes() != second.read_bytes(), "non-vacuity: the two differ in bytes"
    pg_bundle.extract_bundle(first, extract_root)
    swaps = _CountingQuiesce()
    pg_bundle.extract_bundle(second, extract_root, quiesce=swaps)
    assert swaps.entered == 1


def _legacy_marker(archive: Path) -> str:
    """The marker text the releases through nexus-xzop6 wrote (name, size, mtime)."""
    st = archive.stat()
    return f"source={archive}\nname={archive.name}\nsize={st.st_size}\nmtime_ns={st.st_mtime_ns}\n"


def test_a_name_size_mtime_marker_over_an_untouched_archive_is_adopted_without_a_swap(
    tmp_path, make_pg_bundle_txz
) -> None:
    """Migration (nexus-86aaz): an existing install carries the old marker. When the
    archive on disk is still exactly the file that marker names (nothing has touched
    it since the last extraction), its content is the extracted content: the marker is
    rewritten in the new format and nothing is swapped or stopped."""
    extract_root = tmp_path / "cache"
    archive = make_pg_bundle_txz(tmp_path)
    bin_dir = pg_bundle.extract_bundle(archive, extract_root)
    PgBinaries.from_dir(bin_dir).initdb.write_text("MUTATED-BY-TEST\n")
    (extract_root / pg_bundle._EXTRACT_MARKER).write_text(_legacy_marker(archive))

    swaps = _CountingQuiesce()
    pg_bundle.extract_bundle(archive, extract_root, quiesce=swaps)

    assert swaps.entered == 0
    assert PgBinaries.from_dir(bin_dir).initdb.read_text() == "MUTATED-BY-TEST\n"
    assert (extract_root / pg_bundle._EXTRACT_MARKER).read_text() == pg_bundle._archive_identity(archive)
    # and the next call is the ordinary content comparison
    pg_bundle.extract_bundle(archive, extract_root, quiesce=swaps)
    assert swaps.entered == 0


def test_a_name_size_mtime_marker_over_a_touched_archive_swaps_once_and_migrates(
    tmp_path, make_pg_bundle_txz
) -> None:
    """The legacy marker proves nothing once the file's mtime moved: the old rule's
    behaviour (one swap) stands, and the marker comes out in the new format, so the
    swap is the last one for these bytes."""
    extract_root = tmp_path / "cache"
    archive = make_pg_bundle_txz(tmp_path)
    pg_bundle.extract_bundle(archive, extract_root)
    (extract_root / pg_bundle._EXTRACT_MARKER).write_text(_legacy_marker(archive))
    os.utime(archive, ns=(archive.stat().st_atime_ns, archive.stat().st_mtime_ns + 5_000_000_000))

    swaps = _CountingQuiesce()
    pg_bundle.extract_bundle(archive, extract_root, quiesce=swaps)
    assert swaps.entered == 1
    assert (extract_root / pg_bundle._EXTRACT_MARKER).read_text() == pg_bundle._archive_identity(archive)
    pg_bundle.extract_bundle(archive, extract_root, quiesce=swaps)
    assert swaps.entered == 1


def test_extract_bundle_incomplete_tree_fails_loud(tmp_path) -> None:
    """A .txz missing required binaries must raise, not return a broken bin dir."""
    staging = tmp_path / "_bad"
    (staging / "bundle" / "bin").mkdir(parents=True)
    (staging / "bundle" / "bin" / "initdb").write_text("only one\n")  # missing 3
    (staging / "bundle" / ".build_prefix").write_text("/x\n")
    archive = tmp_path / "nexus-pg-bad.txz"
    with tarfile.open(archive, "w:xz") as tf:
        tf.add(staging / "bundle", arcname="bundle")
    extract_root = tmp_path / "cache"
    with pytest.raises(RuntimeError, match="incomplete|missing"):
        pg_bundle.extract_bundle(archive, extract_root)
    # Partial tree removed so a retry starts clean.
    assert not extract_root.exists()


def test_extract_bundle_missing_build_prefix_fails_loud(tmp_path, make_pg_bundle_txz) -> None:
    """A tarball without the .build_prefix relocation marker is rejected."""
    archive = make_pg_bundle_txz(tmp_path, "nexus-pg-noprefix.txz", with_build_prefix=False)
    with pytest.raises(RuntimeError, match="build_prefix|relocation"):
        pg_bundle.extract_bundle(archive, tmp_path / "cache")


def test_is_bundle_extracted_reflects_state(tmp_path, make_pg_bundle_txz) -> None:
    archive = make_pg_bundle_txz(tmp_path)
    extract_root = tmp_path / "cache"
    assert pg_bundle.is_bundle_extracted(extract_root) is False
    pg_bundle.extract_bundle(archive, extract_root)
    assert pg_bundle.is_bundle_extracted(extract_root) is True


# ── ensure_pg_bundle orchestration ──────────────────────────────────────────────


def test_ensure_returns_none_without_bundle(tmp_path, monkeypatch) -> None:
    """No bundle locatable → None (host-PG / dev mode, provision discovers normally)."""
    monkeypatch.delenv(pg_bundle.BUNDLE_ENV, raising=False)
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    assert pg_bundle.ensure_pg_bundle(config_dir, search_dirs=[tmp_path / "empty"]) is None


def test_ensure_extracts_under_config_dir_and_returns_bin(tmp_path, monkeypatch, make_pg_bundle_txz) -> None:
    archive = make_pg_bundle_txz(tmp_path, "nexus-pg-mac-arm64.txz")
    monkeypatch.setenv(pg_bundle.BUNDLE_ENV, str(archive))
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    bin_dir = pg_bundle.ensure_pg_bundle(config_dir)
    assert bin_dir is not None
    # Extracted under the config dir, not next to the archive.
    assert str(bin_dir).startswith(str(config_dir))
    assert PgBinaries.from_dir(bin_dir).all_present()


def test_ensure_is_idempotent(tmp_path, monkeypatch, make_pg_bundle_txz) -> None:
    archive = make_pg_bundle_txz(tmp_path, "nexus-pg-mac-arm64.txz")
    monkeypatch.setenv(pg_bundle.BUNDLE_ENV, str(archive))
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    first = pg_bundle.ensure_pg_bundle(config_dir)
    assert first is not None
    sentinel = PgBinaries.from_dir(first).psql
    sentinel.write_text("KEEP\n")
    second = pg_bundle.ensure_pg_bundle(config_dir)
    assert second == first
    assert sentinel.read_text() == "KEEP\n"


def test_extracted_bin_dir_finds_already_extracted(tmp_path, monkeypatch, make_pg_bundle_txz) -> None:
    """The archive-free discovery helper used by discover_pg_binaries."""
    archive = make_pg_bundle_txz(tmp_path, "nexus-pg-mac-arm64.txz")
    monkeypatch.setenv(pg_bundle.BUNDLE_ENV, str(archive))
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    assert pg_bundle.extracted_bin_dir(config_dir) is None  # not yet extracted
    bin_dir = pg_bundle.ensure_pg_bundle(config_dir)
    assert pg_bundle.extracted_bin_dir(config_dir) == bin_dir  # found, no archive needed


def test_discover_pg_binaries_finds_bundle_without_env(tmp_path, monkeypatch, make_pg_bundle_txz) -> None:
    """Critical (substantive-critic, P3.4): the daemon's PG-restart path calls
    discover_pg_binaries() in a SEPARATE process from `nx init`, so it cannot rely
    on the transient NEXUS_PG_BIN set during extraction. discover_pg_binaries must
    find the already-extracted bundle via the config dir with NO env set.
    """
    import nexus.db.pg_provision as pgp

    archive = make_pg_bundle_txz(tmp_path, "nexus-pg-mac-arm64.txz")
    monkeypatch.setenv(pg_bundle.BUNDLE_ENV, str(archive))
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    bin_dir = pg_bundle.ensure_pg_bundle(config_dir)
    assert bin_dir is not None

    # Simulate the daemon process: no NEXUS_PG_BIN, config dir points at the
    # extracted bundle, and NO host PG on the candidate dirs/PATH would match
    # these stub binaries anyway.
    monkeypatch.delenv("NEXUS_PG_BIN", raising=False)
    monkeypatch.delenv(pg_bundle.BUNDLE_ENV, raising=False)
    # discover_pg_binaries does a local `from nexus.config import nexus_config_dir`,
    # so patch it at the source module.
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config_dir))

    bins = pgp.discover_pg_binaries()
    assert bins.bin_dir == bin_dir


# ── Integration: real artifact (gated on NEXUS_PG_BUNDLE pointing at a .txz) ─────


@pytest.mark.integration
@pytest.mark.no_service_jar  # drives the PG bundle only; the CA-3 job builds no service jar
def test_ensure_real_bundle_discovers_and_has_pgvector(tmp_path, monkeypatch) -> None:
    """First-run orchestration end to end on a GENUINE artifact.

    Gated on ``NEXUS_PG_BUNDLE`` pointing at a real ``nexus-pg-<plat>.txz`` (the
    P3.1 CI artifact). Proves the NEW locate→extract→select path: the extracted
    bundle's binaries are discoverable via ``NEXUS_PG_BIN`` and pgvector's
    ``vector.control`` resolves (re-anchored on the relocated bin dir). The full
    extract→initdb→provision→``CREATE EXTENSION`` round-trip is covered by
    ``test_pg_bundle_relocation.py``.
    """
    from nexus.db.pg_provision import (
        check_pgvector_available,
        discover_pg_binaries,
    )

    archive = os.environ.get("NEXUS_PG_BUNDLE", "").strip()
    if not archive or not Path(archive).is_file():
        pytest.skip("no NEXUS_PG_BUNDLE .txz artifact (provided by the CA-3 bundle job)")

    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    monkeypatch.delenv("NEXUS_PG_BIN", raising=False)

    bin_dir = pg_bundle.ensure_pg_bundle(config_dir)
    assert bin_dir is not None
    assert PgBinaries.from_dir(bin_dir).all_present()
    assert (bin_dir.parent / ".build_prefix").is_file()

    monkeypatch.setenv("NEXUS_PG_BIN", str(bin_dir))
    bins = discover_pg_binaries()
    assert bins.bin_dir == bin_dir
    check_pgvector_available(bins)  # raises if pgvector is not loadable from the bundle
