# SPDX-License-Identifier: AGPL-3.0-or-later
"""The start fence against a real PostgreSQL 17 (nexus-3rc7t.9).

A cluster provisioned by the product, on the last release whose default bundle is PostgreSQL 17, then left as a dead
upgrade job leaves it. The abandoning start runs the real checks: it stops the server and the process the job left,
verifies the cluster's identity, credentials and binaries, and 17 starts again. The bundle is downloaded once per box
into the test substrate cache; a box that cannot fetch it fails, it does not skip.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from nexus._locking import lock_file, unlock_file
from nexus.daemon import replace_quiesce
from nexus.daemon import storage_service_daemon as ssd
from nexus.daemon.pg_bundle_source import install_pg_bundle
from nexus.daemon.service_registry import StartFencedError, wait_for_exit
from nexus.db import pg_bundle, pg_provision
from nexus.db.admin_sql import resolve_admin_credentials
from nexus.db.pg_upgrade import prechecks, runner, source_check, start_fence
from nexus.db.pg_upgrade import state as st
from nexus.db.pg_upgrade.state import Phase
from nexus.util.process_group import release
from tests._child_process import integration_pg_conf, pg_data_tempdir, stop_and_remove_cluster
from tests.db._pg_major_fakes import job_lock
from tests.db._service_fixture import substrate_cache_root

pytestmark = pytest.mark.integration

#: The last engine release whose default bundle is PostgreSQL 17.
_PG17_TAG = "engine-service-v0.1.217"


@pytest.fixture(scope="module")
def tree17() -> Path:
    cache = substrate_cache_root() / _PG17_TAG
    cache.parent.mkdir(parents=True, exist_ok=True)
    with (cache.parent / f"{_PG17_TAG}.provision.lock").open("a+") as handle:
        lock_file(handle, blocking=True)
        try:
            if pg_bundle.extracted_bin_dir(cache) is None:
                (cache / "service").mkdir(parents=True, exist_ok=True)
                install_pg_bundle(_PG17_TAG, cache)
                pg_bundle.ensure_pg_bundle(cache, search_dirs=[cache / "service"])
        finally:
            unlock_file(handle)
    root = pg_bundle.bundle_extract_root(cache)
    assert pg_bundle.bundle_major(pg_bundle.bundle_bin_dir(root)) == 17
    return root


class Install:
    """One config directory with a provisioned, stopped PostgreSQL 17 cluster."""

    def __init__(self, cfg: Path, tree: Path) -> None:
        self.cfg, self.data = cfg, cfg / "postgres"
        self.tree = cfg / "pg-bundle"
        self.tree.mkdir()
        if sys.platform == "win32":
            # Creating a directory symlink on Windows can require elevated privileges.
            shutil.copytree(tree / "bundle", self.tree / "bundle")
        else:
            (self.tree / "bundle").symlink_to(tree / "bundle")
        shutil.copy(tree / pg_bundle._EXTRACT_MARKER, self.tree / pg_bundle._EXTRACT_MARKER)  # noqa: SLF001
        self.digest = pg_bundle._recorded_identity(self.tree).strip().removeprefix("sha256=")  # noqa: SLF001
        # The cached tree's, not the one under cfg: a swapped case renames that away, and teardown needs pg_ctl.
        self.bins = pg_provision.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(tree))

    def _run(self, argv: list[str]) -> int:
        return subprocess.run(
            argv, capture_output=True, timeout=120, check=False,
            env=pg_provision._bundle_lib_env(argv, dict(os.environ)),  # noqa: SLF001
        ).returncode

    def running(self) -> bool:
        return self._run([str(self.bins.pg_ctl), "-D", str(self.data), "status"]) == 0

    def stop(self) -> None:
        if self.data.is_dir() and self.running():
            assert self._run([str(self.bins.pg_ctl), "-D", str(self.data), "-m", "fast", "-w", "stop"]) == 0

    def control(self, field: str) -> str:
        argv = [str(self.bins.bin_dir / f"pg_controldata{self.bins.pg_ctl.suffix}"), str(self.data)]
        out = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, check=True,
            env={**pg_provision._bundle_lib_env(argv, dict(os.environ)), "LC_ALL": "C"},  # noqa: SLF001
        ).stdout
        return next(line.split(":", 1)[1].strip() for line in out.splitlines() if line.startswith(field))

    def read_vector_version(self) -> None:
        """What the job records at begin, asked of the cluster while it runs."""
        creds = resolve_admin_credentials(self.cfg / pg_provision.CREDENTIALS_FILENAME)
        assert creds is not None
        port = int(pg_provision._read_credentials(self.cfg / pg_provision.CREDENTIALS_FILENAME)["PG_PORT"])  # noqa: SLF001
        self.vector = source_check.source_vector_version(prechecks.psql_query(
            self.bins.psql, host="127.0.0.1", port=port, user=creds.user, password=creds.password,
        ))

    def record(self, phase: Phase, *, system_identifier: str | None = None) -> None:
        st.begin(
            self.cfg, system_identifier=system_identifier or self.control("Database system identifier"),
            source_major=17, target_major=19, source_tree_digest=self.digest, data_path=self.data,
            tree_path=self.tree, data_checksums=self.control("Data page checksum version") != "0",
            source_vector_version=self.vector,
        )
        found = st.read_state(self.cfg)
        with job_lock(self.cfg):
            for step in st.PHASE_ORDER[1:st.PHASE_ORDER.index(phase) + 1]:
                if step is Phase.STAGED:
                    found.data_next_path.mkdir()
                    found.tree_next_path.mkdir()
                if step is Phase.SWAPPED:
                    for rename in st.forward_renames(st.read_state(self.cfg)):
                        os.rename(rename.source, rename.target)
                if step is Phase.SWAPPING:
                    st.record_smoke(self.cfg, omitted_groups=(), target_system_identifier="2")
                st.advance(self.cfg, step)


@pytest.fixture
def install(tree17: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[Install]:
    cfg = Path(pg_data_tempdir("nx_fence_"))
    request.addfinalizer(lambda: shutil.rmtree(cfg, ignore_errors=True))
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("NEXUS_PG_BIN", raising=False)
    made = Install(cfg, tree17)
    request.addfinalizer(lambda: stop_and_remove_cluster(made.bins.pg_ctl, made.data))
    pg_provision.provision(cfg)
    made.read_vector_version()
    made.stop()
    with (made.data / "postgresql.conf").open("a", encoding="utf-8") as conf:
        conf.write(integration_pg_conf(str(made.data)))
    yield made


def test_a_dead_job_is_abandoned_and_17_starts_again(install: Install) -> None:
    install.record(Phase.COPIED)
    replace_quiesce_ops = replace_quiesce.default_ops(install.cfg)
    pg_provision._start_cluster(  # noqa: SLF001 - what the dead job left running
        install.bins, install.data, int(pg_provision._read_credentials(install.cfg / "pg_credentials")["PG_PORT"]),  # noqa: SLF001
    )
    assert install.running()
    work = install.cfg / "job-work"
    work.mkdir()
    left, handle = runner.spawn_program(
        [sys.executable, "-I", "-c", "import time; time.sleep(600)"],
        cwd=work, env=dict(os.environ), stdout=subprocess.DEVNULL,
    )
    try:
        try:
            assert left.poll() is None
            start_fence.record_job_process(install.cfg, left.pid, work)
        finally:
            # A dead Windows CLI loses its sole kill-on-close job handle. POSIX leaves a live group.
            release(handle)

        replace_quiesce_ops.start_pg()

        assert wait_for_exit([left.pid], timeout_s=10) == [] or left.poll() is not None
        assert not start_fence.job_processes_path(install.cfg).exists()
    finally:
        if left.poll() is None:
            left.kill()
        left.wait(timeout=30)
    assert st.read_state(install.cfg).phase is Phase.ROLLED_BACK
    assert not (install.cfg / "postgres.next").exists() and not (install.cfg / "pg-bundle.next").exists()
    assert install.running()


def test_the_fence_stays_when_the_cluster_is_not_the_recorded_one(install: Install) -> None:
    install.record(Phase.STAGED, system_identifier="1")

    with pytest.raises(StartFencedError, match="system identifier"):
        replace_quiesce.default_ops(install.cfg).start_pg()

    assert st.read_state(install.cfg).phase is Phase.STAGED
    assert (install.cfg / "postgres.next").is_dir()
    assert not install.running()


@pytest.mark.parametrize("phase", [Phase.SWAPPING, Phase.SWAPPED], ids=str)
def test_no_starter_touches_a_half_swapped_install(install: Install, phase: Phase) -> None:
    """``postgres/`` renamed away is where ``provision()`` would ``initdb`` a new, empty cluster."""
    install.record(phase)
    if phase is Phase.SWAPPING:
        first = st.forward_renames(st.read_state(install.cfg))[0]
        os.rename(first.source, first.target)
        assert not install.data.exists()

    creds = dict(pg_provision._read_credentials(install.cfg / "pg_credentials"))  # noqa: SLF001
    creds["NX_SERVICE_TOKEN"] = creds.get("NX_SERVICE_TOKEN") or "t"
    sup = ssd.StorageServiceSupervisor(
        config_dir=install.cfg, binary_path=Path("/fake/nexus-service"), pg_port=int(creds["PG_PORT"]),
        service_port=0, creds=creds, engine_liveness_scan=lambda _c, _b: [],
    )
    for start in (sup.start, lambda: pg_provision.provision(install.cfg),
                  replace_quiesce.default_ops(install.cfg).start_pg):
        with pytest.raises((StartFencedError, ssd.StorageServiceStartError), match="upgrade is unfinished"):
            start()

    assert install.data.exists() is (phase is Phase.SWAPPED)
    assert not (install.data / "postmaster.pid").exists()
