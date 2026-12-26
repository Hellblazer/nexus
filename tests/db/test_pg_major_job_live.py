# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PostgreSQL 17 to 19 job against a real install (nexus-3rc7t.15).

One journey on one install: a PostgreSQL 17.12 cluster provisioned by the product from the 17.12 variant of the
bundle, served by the released native engine, with notes stored through ``nx``. The job checks it, upgrades it, is
stopped between the swap and admission and rolled back, upgrades again, is rolled back after admission with
``--discard-writes-since-upgrade``, upgrades a third time and finalizes against a real ``nx backup``. Search must
answer the same after every step. The engine and both bundles are release assets, fetched through the product's
verification into the test substrate cache; a box that cannot fetch them fails, it does not skip.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from nexus._locking import lock_file, unlock_file
from nexus.daemon import binary_install
from nexus.daemon.binary_lifecycle import well_known_binary_path
from nexus.daemon.pg_bundle_source import PG17_SOURCE_TAG, bundle_source
from nexus.daemon.storage_service_daemon import stop_storage_service
from nexus.db import pg_bundle, pg_provision
from nexus.db.pg_upgrade import cutover, job, state
from tests._child_process import apply_reloadable_throwaway_conf, pg_data_tempdir, stop_and_remove_cluster
from tests.db._service_fixture import _install_pg_bundle_with_tuf_retry, substrate_cache_root
from tests.db.test_pg_major_validate_live import _pg17_bin_dir

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="the PostgreSQL major-version job is POSIX only"),
]

#: The release the job runs with: its native engine and its PostgreSQL 19 bundle.
ENGINE_TAG = "engine-service-v1.0.4"

_NOTES = {
    "raft": "Raft elects a leader and replicates a log of commands to a majority of the servers.",
    "paxos": "Paxos reaches consensus on one value with proposers, acceptors and learners.",
    "hnsw": "An HNSW index searches a layered proximity graph for approximate nearest neighbours.",
    "vacuum": "PostgreSQL vacuum reclaims dead tuples and keeps the visibility map current.",
    "tumbler": "A tumbler is a hierarchical address that names a document in the catalog.",
    "sourdough": "A sourdough starter is flour and water kept warm until wild yeast leavens bread.",
}
_QUERIES = ("how is consensus reached between servers", "finding similar vectors quickly", "baking bread")


class _Died(BaseException):
    """The job's process going away at a chosen point."""


class Install:
    """One config directory as ``nx init --service`` leaves it on the last PostgreSQL 17 release."""

    def __init__(self, cfg: Path, trees: dict[str, Path]) -> None:
        self.cfg, self.trees = cfg, trees
        self.data = cfg / "postgres"
        self.said: list[str] = []

    def say(self, line: str) -> None:
        self.said.append(line)
        sys.stdout.write(f"{line}\n")

    def nx(self, *args: str, stdin: str | None = None) -> str:
        env = {k: v for k, v in os.environ.items() if k not in ("NX_SERVICE_URL", "NX_SERVICE_TOKEN")}
        # The write guard takes every write from a dev checkout for the operator's store; this one is a temp install.
        env["NX_ALLOW_PROD_WRITE"] = f"nexus-3rc7t.15 live test: a throwaway install under {self.cfg}"
        done = subprocess.run(
            [sys.executable, "-m", "nexus.cli", *args], input=stdin, capture_output=True, text=True,
            timeout=600, env=env, check=False,
        )
        assert done.returncode == 0, f"nx {' '.join(args)}: {done.stdout}\n{done.stderr}"
        return done.stdout

    def store(self, title: str, text: str) -> None:
        self.nx("store", "put", "-", "--title", title, "--collection", "job-live", stdin=text)

    def search(self) -> list[list[tuple[str, str, float]]]:
        """Every query's hits, in order: chunk id, text and distance."""
        answers = []
        for query in _QUERIES:
            out = self.nx("search", query, "--corpus", "knowledge", "--json", "--no-rerank", "-m", "4")
            hits = json.loads(out[out.index("["):])
            assert hits, query
            answers.append([(h["id"], h["content"], round(float(h["distance"]), 4)) for h in hits])
        return answers

    def major(self) -> str:
        return (self.data / "PG_VERSION").read_text(encoding="ascii").strip()

    def system_identifier(self) -> str:
        bins = pg_provision.PgBinaries.from_dir(self.trees[self.major()] / "bundle" / "bin")
        argv = [str(bins.bin_dir / "pg_controldata"), str(self.data)]
        out = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, check=True,
            env={**pg_provision._bundle_lib_env(argv, dict(os.environ)), "LC_ALL": "C"},  # noqa: SLF001
        ).stdout
        return next(line.split(":", 1)[1].strip() for line in out.splitlines() if line.startswith("Database system"))

    def phase(self) -> str | None:
        return job.status(self.cfg).phase

    def pg_ctl(self, data: Path) -> Path:
        """The ``pg_ctl`` of the major *data* was made by; 17's when it holds no cluster."""
        version = data / "PG_VERSION"
        major = version.read_text(encoding="ascii").strip() if version.is_file() else "17"
        return self.trees[major] / "bundle" / "bin" / "pg_ctl"


def _recovery_pair(directory: Path, cache: Path, tag: str) -> str:
    """The archive and receipt an install keeps of its bundle, copied from the substrate cache. Returns the digest."""
    archive = binary_install.pg_bundle_dest(cache)
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(archive, directory / archive.name)
    digest = binary_install.compute_sha256(archive)
    if tag == PG17_SOURCE_TAG:  # the 17.12 variant: the asset name says so, the local name does not
        asks = cache / "asks-as-17"
        asset = bundle_source(asks, tag).asset
    else:
        asset = archive.name
    url = binary_install.release_asset_url(tag, asset)
    binary_install._atomic_write_json(  # noqa: SLF001
        directory / binary_install._PG_SIDECAR_NAME,  # noqa: SLF001
        binary_install._provenance(tag, archive.name, digest, url, "test"),  # noqa: SLF001
    )
    return digest


def _released() -> Path:
    """:data:`ENGINE_TAG`'s PostgreSQL 19 bundle and native engine, laid out as an install holds them."""
    cache = substrate_cache_root() / f"{ENGINE_TAG}-released"
    cache.parent.mkdir(parents=True, exist_ok=True)
    with (cache.parent / f"{cache.name}.provision.lock").open("a+") as handle:
        lock_file(handle, blocking=True)
        try:
            if pg_bundle.extracted_bin_dir(cache) is None:
                (cache / "service").mkdir(parents=True, exist_ok=True)
                _install_pg_bundle_with_tuf_retry(ENGINE_TAG, cache)
                pg_bundle.ensure_pg_bundle(cache, search_dirs=[cache / "service"])
            if not binary_install.verify_installed_binary(cache).ok:
                binary_install.install_binary(
                    ENGINE_TAG, cache, installed_by="test", quiesce=contextlib.nullcontext(), restart_after=False,
                )
        finally:
            unlock_file(handle)
    return cache


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Iterator[Install]:
    _pg17_bin_dir()
    cache17 = substrate_cache_root() / f"{PG17_SOURCE_TAG}-pg17.12"
    released = _released()
    cfg = Path(pg_data_tempdir("nx_pg19_live_"))
    for name in ("NX_SERVICE_URL", "NX_SERVICE_TOKEN", "NEXUS_SERVICE_BIN", "NEXUS_SERVICE_JAR", "NEXUS_PG_BIN",
                 "NX_VOYAGE_API_KEY", "VOYAGE_API_KEY", "NX_TEST_PG_MAJOR_FAIL_VALIDATION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("NX_LOCAL", "1")
    monkeypatch.setenv("NEXUS_SERVICE_TAG", ENGINE_TAG)

    shutil.copytree(pg_bundle.bundle_extract_root(cache17), pg_bundle.bundle_extract_root(cfg), symlinks=True)
    _recovery_pair(cfg / "service", cache17, PG17_SOURCE_TAG)
    # Where the run stages the 19 bundle from; it reuses a verified archive already here.
    _recovery_pair(cfg / "service" / "pg19-pending", released, ENGINE_TAG)
    # The engine as ``install-binary`` leaves it: the binary and its receipt.
    shutil.copy2(well_known_binary_path(released), well_known_binary_path(cfg))
    shutil.copyfile(binary_install.binary_sidecar_path(released), binary_install.binary_sidecar_path(cfg))
    made = Install(cfg, {"17": pg_bundle.bundle_extract_root(cache17),
                         "19": pg_bundle.bundle_extract_root(released)})
    bins = pg_provision.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(made.trees["17"]))
    config_dir = cfg
    try:
        pg_provision.provision(config_dir)
        apply_reloadable_throwaway_conf(bins.pg_ctl, config_dir)
        from nexus.commands.daemon import ensure_storage_supervisor  # noqa: PLC0415 - CLI import, heavy

        ensure_storage_supervisor(cfg)
        yield made
    finally:
        try:
            stop_storage_service(config_dir=cfg)
        finally:
            for data in (cfg / "postgres.next", cfg / "postgres.pg17"):
                if data.is_dir():
                    stop_and_remove_cluster(made.pg_ctl(data), data, remove_dir=data)
            stop_and_remove_cluster(made.pg_ctl(made.data), made.data, remove_dir=cfg)


def test_an_install_upgrades_rolls_back_and_finalizes_with_the_same_search_results(
    install: Install, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = install.cfg
    for title, text in _NOTES.items():
        install.store(title, text)
    install.nx("memory", "put", "kept across the upgrade", "--project", "job-live", "--title", "note")
    before = install.search()
    source_id = install.system_identifier()

    # --check: PostgreSQL 17 stays as it is, running, and nothing of the upgrade is left.
    checked = job.run(cfg, check_only=True, progress=install.say)
    assert (checked.ok, checked.phase) == (True, "checked"), checked.message
    assert (install.major(), install.system_identifier()) == ("17", source_id)
    assert install.phase() is None
    assert not (cfg / "postgres.next").exists() and not (cfg / "pg-bundle.next").exists()
    assert install.search() == before

    # Gone between the swap and admission, then rolled back.
    preflight = cutover.preflight_pair

    def die_at_admission(root: Path, record: state.MigrationState) -> None:
        if record.phase is state.Phase.SWAPPED:
            raise _Died
        preflight(root, record)

    with monkeypatch.context() as patched:
        patched.setattr(cutover, "preflight_pair", die_at_admission)
        with pytest.raises(_Died):
            job.run(cfg, check_only=False, progress=install.say)
    assert (install.phase(), install.major()) == ("swapped", "19")
    back = job.rollback(cfg)
    assert (back.ok, back.phase) == (True, "rolled_back"), back.message
    assert (install.major(), install.system_identifier()) == ("17", source_id)
    assert install.search() == before

    # The whole run.
    done = job.run(cfg, check_only=False, progress=install.say)
    assert (done.ok, done.phase) == (True, "retained"), done.message
    assert install.major() == "19" and install.system_identifier() != source_id
    assert (cfg / "postgres.pg17" / "PG_VERSION").read_text(encoding="ascii").strip() == "17"
    assert install.search() == before
    assert "kept across the upgrade" in install.nx("memory", "get", "--project", "job-live", "--title", "note")

    # Rolled back after admission: refused without the flag; with it the write made on 19 is gone.
    install.store("after", "Consensus between servers is reached by a quorum of the replicas, said after the upgrade.")
    assert install.search() != before
    with pytest.raises(job.PgUpgradeRefused) as refused:
        job.rollback(cfg)
    assert refused.value.code == "discard_writes_required"
    assert install.major() == "19"
    back = job.rollback(cfg, discard_writes=True)
    assert (back.ok, back.phase) == (True, "rolled_back"), back.message
    assert (install.major(), install.system_identifier()) == ("17", source_id)
    assert install.search() == before

    # Upgraded again from the rolled-back record, backed up, and finalized.
    done = job.run(cfg, check_only=False, progress=install.say)
    assert (done.ok, done.phase) == (True, "retained"), done.message
    assert job.status(cfg).finalize_ready is False  # no backup of this cluster yet
    install.nx("backup")
    assert job.status(cfg).finalize_ready, job.status(cfg).reason
    closed = job.finalize(cfg)
    assert (closed.ok, closed.phase) == (True, "finalized"), closed.message
    assert not (cfg / "postgres.pg17").exists() and not (cfg / "pg-bundle.pg17").exists()
    assert install.search() == before
