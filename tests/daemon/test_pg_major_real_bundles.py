# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-272 real bundles: published PostgreSQL 17 and 19 bundles, the released engine, crashes and recovery.

Run with ``-m integration``. The bundles and the engine are fetched into the test substrate cache; the local bge
model has to be installed already.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nexus.daemon import service_registry
from nexus.daemon.service_registry import pid_running
from nexus.util.process_group import safe_killpg_group
from nexus.db.pg_upgrade.source_check import target_identifier
from tests._child_process import group_alive
from tests._chunk_seed import seed_file_include
from tests._settle import settle
from tests.daemon._major_assets import assets
from tests.daemon._major_cluster import cluster
from tests.daemon._major_fault import crash_at
from tests.daemon._major_seed import digest, seed

pytestmark = pytest.mark.integration
_UPGRADE: tuple[str, ...] = ("service", "pg-upgrade")
_IDENT: str = "SELECT system_identifier FROM pg_control_system()"


def _cli(db: Any, *args: str, refusal: str | None = None, fault: bool = False) -> None:
    env = db.env.copy()
    if fault:
        env["NX_TEST_PG_MAJOR_FAIL_VALIDATION"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "nexus.cli", "daemon", *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=900, encoding="utf-8"
    )
    text = result.stdout + result.stderr
    if refusal:
        assert result.returncode > 0 and refusal in text, text[-1500:]
    else:
        assert result.returncode == 0, text[-1500:]


def _state(db: Any) -> dict:
    return json.loads((db.config / "service/pg-major-migration.json").read_text(encoding="utf-8"))


def _check(
    db: Any, major: int, original: str, catalog: str, checksums: bool, fingerprint: str
) -> None:
    assert db.sql("SHOW server_version_num") == {17: "170012", 19: "190000"}[major]
    assert db.sql("SHOW data_checksums") == ("on" if checksums else "off")
    assert db.sql("SELECT extversion FROM pg_extension WHERE extname='vector'") == (
        catalog if major == 17 else "1.0.0"
    )
    identity = db.sql(_IDENT)
    assert identity.isdigit() and (identity == original) == (major == 17)
    assert digest(db.sql) == fingerprint


def _job_processes(db: Any) -> list[int]:
    return [row["pid"] for row in json.loads((db.config / "service/pg-major-job-processes.json").read_text(encoding="utf-8"))]


def _check_exited(handles: dict[int, int], timeout_s: float = 0) -> None:
    def pending() -> list[int]:
        live = []
        for pid, handle in handles.items():
            status = service_registry._ctypes_win_process_api().wait_zero(handle)
            if status == service_registry.WAIT_TIMEOUT:
                live.append(pid)
            else:
                assert status == service_registry.WAIT_OBJECT_0, f"copy process {pid}: wait={status:#x}"
        return live

    settle(pending, deadline=timeout_s, interval=0.05, what="Windows copy processes")


def _crash(db: Any, point: str, marker: Path, stack: ExitStack, handles: dict[int, int]) -> list[int]:
    """Kill the command at *point*. Returns the programs the job had recorded as running."""
    running: list[int] = []

    def checkpoint() -> None:
        expected = {
            "copy": "staged",
            "copy_alive": "staged",
            "reverse": "rolling_back",
            "private": "validated",
            "omitted": "admitted",
            "between": "swapping",
            "last": "swapping",
            "swapped": "swapped",
            "admitted": "admitted",
        }
        assert _state(db)["phase"] == expected[point]
        if point in {"copy", "copy_alive"}:
            # The recorded leader names a POSIX group or the Windows launcher.
            running.extend(_job_processes(db))
            assert len(running) == 1
            if sys.platform == "win32":
                workers = json.loads(marker.with_suffix(".worker").read_text(encoding="ascii"))
                assert workers and all(pid != running[0] and pid_running(pid) for pid in workers)
                assert pid_running(running[0]) == (point == "copy_alive")
                running.extend(workers)
                # The restart launches many processes. A later numeric PID lookup can identify
                # a different process. Retain each live process object through both exit checks.
                api = service_registry._ctypes_win_process_api()
                for pid in running if point == "copy_alive" else workers:
                    handle, error = api.open_process(pid)
                    assert handle is not None, (pid, error)
                    stack.callback(api.close, handle)
                    assert api.wait_zero(handle) == service_registry.WAIT_TIMEOUT, pid
                    handles[pid] = handle
                assert handles
                return
        if point == "copy":
            # A frozen worker is left for the recovery: without this the group check after it could pass idle.
            assert not pid_running(running[0]) and group_alive(running[0])
        if point == "copy_alive":
            assert pid_running(running[0]) and group_alive(running[0])
        if point == "reverse":
            # The 19 data and tree are out, the 17 data is not back yet.
            assert not (db.config / "postgres").exists()
            assert (db.config / "postgres.pg17/PG_VERSION").read_text(encoding="utf-8").strip() == "17"
            assert (db.config / "postgres.next/PG_VERSION").read_text(encoding="utf-8").strip() == "19"
        if point == "omitted":
            assert _state(db)["smoke_omitted_groups"] == ["voyage-context-3"]
        if point == "admitted":
            assert db.sql("SHOW server_version_num") == "190000"
            db.sql("CREATE TABLE public.after_admission AS SELECT 19 AS committed")
            assert db.sql("SELECT committed FROM public.after_admission") == "19"
        if point == "between":
            assert not (db.config / "postgres").exists()
            assert (db.config / "postgres.pg17/PG_VERSION").read_text(encoding="utf-8").strip() == "17"
        if point == "last":
            assert (db.config / "postgres/PG_VERSION").read_text(encoding="utf-8").strip() == "19"
            assert (db.config / "pg-bundle.pg17").is_dir()

    crash_at(
        [sys.executable, "-m", "tests.daemon._major_fault", point, str(marker)],
        db.env,
        marker,
        checkpoint,
    )
    if sys.platform == "win32" and running:
        # Windows kills the job on CLI death, before recovery can run.
        _check_exited(handles, timeout_s=15)
    return running


@pytest.mark.parametrize(
    ("catalog", "checksums", "point"),
    [
        (version, sums, "clean")
        for version in ("0.8.2", "0.8.7")
        for sums in (False, True)
    ]
    + [
        ("0.8.2", False, "copy"),
        ("0.8.7", False, "copy_alive"),
        ("0.8.2", True, "reverse"),
        ("0.8.7", True, "private"),
        ("0.8.7", False, "omitted"),
        ("0.8.7", True, "between"),
        ("0.8.2", True, "last"),
        ("0.8.7", False, "swapped"),
        ("0.8.2", False, "validation"),
        ("0.8.7", True, "admitted"),
    ],
)
def test_real_major_upgrade(
    tmp_path: Path, catalog: str, checksums: bool, point: str
) -> None:
    bundles = assets()
    with cluster(tmp_path, bundles, catalog, checksums) as db, ExitStack() as stack:
        pending = db.config / "service/pg19-pending"
        pending.mkdir(parents=True)
        for file in (bundles.target, bundles.target.with_name("nexus-pg.meta.json")):
            shutil.copyfile(file, pending / file.name)
        seed(db.sql)
        if point == "omitted":
            _seed_offline_group(db)
        original = db.sql(_IDENT)
        fingerprint = digest(db.sql)
        assert fingerprint
        _check(db, 17, original, catalog, checksums, fingerprint)
        db.stop()
        orphans: list[int] = []
        handles: dict[int, int] = {}
        if point == "validation":
            _cli(
                db,
                *_UPGRADE,
                "--apply",
                refusal="NX_TEST_PG_MAJOR_VALIDATION_FAILED",
                fault=True,
            )
            # The job cleans up after itself, before anything else runs: no copy, no staged tree, and the
            # PostgreSQL 17 it stopped (the fixture left it running) serves again.
            assert _state(db)["phase"] == "rolled_back"
            for slot in ("postgres.next", "pg-bundle.next"):
                assert not (db.config / slot).exists(), slot
            _check(db, 17, original, catalog, checksums, fingerprint)
        elif point != "clean":
            if point == "reverse":
                _cli(db, *_UPGRADE, "--apply")  # there is something to roll back
            orphans = _crash(db, point, tmp_path / point, stack, handles)
        if point == "private":
            _refuse_wrong_source(db, original)
        if point == "omitted":
            evidence = tmp_path / "live.json"
            subprocess.run(
                [sys.executable, "-m", "tests.daemon._major_fault", "resume", str(evidence)],
                env=db.env, stdin=subprocess.DEVNULL, check=True, timeout=900,
            )
            assert json.loads(evidence.read_text(encoding="utf-8")) == {
                "provided": ["voyage-context-3"], "omitted": ["voyage-context-3"]
            }
            assert _state(db)["phase"] == "retained"
            _check(db, 19, original, catalog, checksums, fingerprint)
            return
        if point in {"between", "last", "swapped", "reverse"}:
            _cli(db, "service", "start", refusal="pg-upgrade")
            assert not (db.config / "postgres/postmaster.pid").exists()
        if point == "admitted":
            _cli(db, *_UPGRADE, "--rollback", refusal="--discard-writes-since-upgrade")
            assert db.sql("SELECT committed FROM public.after_admission") == "19"
            _check(db, 19, original, catalog, checksums, fingerprint)
            _cli(db, *_UPGRADE, "--rollback", "--discard-writes-since-upgrade")
        if point in {"swapped", "validation", "admitted", "copy", "copy_alive", "private", "reverse"}:
            if point in {"swapped", "reverse"}:
                _cli(db, *_UPGRADE, "--rollback")  # for "reverse", the interrupted one finished
            try:
                if point == "copy_alive" and sys.platform != "win32":
                    assert pid_running(orphans[0]), "pg_upgrade did not outlive the killed job"
                _cli(db, "service", "start")
                if sys.platform == "win32":
                    _check_exited(handles)
                else:
                    assert not any(group_alive(pid) for pid in orphans), "the recovery left pg_upgrade or a worker running"
            finally:
                for pid in orphans:
                    if sys.platform != "win32" and group_alive(pid):
                        safe_killpg_group(pid)  # this test's own pg_upgrade group, left by a failed recovery
            assert _state(db)["phase"] == "rolled_back"
            if point in {"swapped", "admitted", "reverse"}:
                # Explicit rollback keeps the stopped target until the next upgrade.
                data = db.config / "postgres.next"
                assert (data / "PG_VERSION").read_text(encoding="utf-8").strip() == "19"
                assert not (data / "postmaster.pid").exists()
                kept = target_identifier(db.config / "pg-bundle.next", data)
                assert kept and kept == _state(db)["target_system_identifier"]
            else:
                for slot in ("postgres.next", "pg-bundle.next"):
                    assert not (db.config / slot).exists()
            _check(db, 17, original, catalog, checksums, fingerprint)
            assert db.sql("SELECT to_regclass('public.after_admission') IS NULL") == "t"
        _cli(db, *_UPGRADE, "--apply")
        assert _state(db)["phase"] == "retained"
        _check(db, 19, original, catalog, checksums, fingerprint)
        if (catalog, checksums, point) == ("0.8.7", True, "clean"):
            _finalize_newest(db)
            _check(db, 19, original, catalog, checksums, fingerprint)


def _refuse_wrong_source(db: Any, original: str) -> None:
    # The job died with the private postmaster alive. A mismatched source
    # must keep the fence and both slots even after the orphan is gone.
    pid = int((db.config / "postgres.next/postmaster.pid").read_text(encoding="utf-8").splitlines()[0])
    assert pid > 1 and pid_running(pid)
    path = db.config / "service/pg-major-migration.json"
    saved = path.read_bytes()
    state = json.loads(saved)
    assert state["system_identifier"] == original
    path.write_text(json.dumps(dict(state, system_identifier=str(int(original) + 1))), encoding="utf-8")
    try:
        _cli(db, "service", "start", refusal="pg-upgrade")
        assert not pid_running(pid)
        assert _state(db)["phase"] == "validated"
        assert not (db.config / "postgres/postmaster.pid").exists()
        for slot in ("postgres.next", "pg-bundle.next"):
            assert (db.config / slot).is_dir()
    finally:
        path.write_bytes(saved)


def _seed_offline_group(db: Any) -> None:
    # The local BGE engine cannot embed this group. The live smoke needs
    # the private SQL evidence from before the crash to read its catalog.
    assert db.sql("BEGIN;\n" + seed_file_include() + """
    DO $seed$
    DECLARE
        hashes text[] := ARRAY[encode(sha256(convert_to('offline evidence', 'UTF8')), 'hex')];
    BEGIN
        PERFORM pg_temp.nx_seed_collection(
            'default', 'migration-offline', 'knowledge', 'migration-offline', 'voyage-context-3'
        );
        PERFORM pg_temp.nx_seed_chunks(
            'default', 'migration-offline', hashes,
            ARRAY['offline evidence'], ARRAY['[1' || repeat(',0', 1023) || ']']
        );
        PERFORM pg_temp.nx_seed_document('default', '1.1.987654', 'migration-offline', 'offline evidence');
        PERFORM pg_temp.nx_seed_manifest('default', '1.1.987654', 'migration-offline', hashes);
    END
    $seed$;
    SELECT chunk_count FROM nexus.collection_vector_stats
    WHERE tenant_id = 'default' AND collection = 'migration-offline';
    COMMIT;
    """) == "1"


def _finalize_newest(db: Any) -> None:
    home = Path(db.env["HOME"])
    retained = [db.config / slot for slot in ("postgres.pg17", "pg-bundle.pg17", "service/pg17-retained")]
    subprocess.run([sys.executable, "-m", "nexus.cli", "backup"], env=db.env,
                   stdin=subprocess.DEVNULL, timeout=900, check=True)
    archive, = (home / "nexus-backups").glob("*.dump")
    sidecar = archive.with_suffix(".dump.manifest.json")
    proof = json.loads(sidecar.read_text(encoding="utf-8"))
    live = db.sql(_IDENT)
    assert proof["system_identifier"] == live
    admitted = _state(db)["phase_times"]["admitted"]
    created = datetime.fromisoformat(proof["created_at"])
    assert created.timestamp() > admitted
    # Neither a newer foreign snapshot nor an old local one qualifies.
    foreign = archive.with_name("nexus-20990101T000000Z.dump")
    foreign.hardlink_to(archive)
    foreign.with_suffix(".dump.manifest.json").write_text(json.dumps(dict(
        proof, archive=foreign.name, system_identifier=str(int(live) + 1),
        created_at=(created + timedelta(seconds=1)).isoformat(),
    )), encoding="utf-8")
    sidecar.write_text(json.dumps(dict(proof, created_at=datetime.fromtimestamp(admitted - 1, UTC).isoformat())), encoding="utf-8")
    _cli(db, *_UPGRADE, "--finalize", refusal="nx backup")
    assert _state(db)["phase"] == "retained" and all(path.is_dir() for path in retained)
    # A second eligible but older dump fails verification. Only the newest
    # matching archive can succeed, despite misleading directory order.
    older = archive.with_name("nexus-20980101T000000Z.dump")
    older.hardlink_to(archive)
    midpoint = datetime.fromtimestamp((admitted + created.timestamp()) / 2, UTC)
    assert admitted < midpoint.timestamp() < created.timestamp()
    older.with_suffix(".dump.manifest.json").write_text(json.dumps(dict(
        proof, archive=older.name, created_at=midpoint.isoformat(), archive_sha256="0" * 64,
    )), encoding="utf-8")
    sidecar.write_text(json.dumps(proof), encoding="utf-8")
    _cli(db, *_UPGRADE, "--finalize")
    assert _state(db)["phase"] == "finalized"
    assert all(not path.exists() for path in retained)
