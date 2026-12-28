# SPDX-License-Identifier: AGPL-3.0-or-later
"""The manifest ``nx backup`` writes beside a local dump, and ``verify_backup``, the restore verifier (nexus-3rc7t.38).

PG19 ``--finalize`` deletes the PostgreSQL 17 copy only on a backup this verifier passes, so every test of a failure
asserts the failure is NAMED, not merely that something was not ok. The refusals before any cluster is made need no
PostgreSQL; everything else dumps a real database of the session engine's cluster with the real bundled ``pg_dump``
and restores it into the verifier's own scratch cluster. Nothing here skips when PostgreSQL is absent.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner
from structlog.testing import capture_logs

from nexus.backup import pg_backup
from nexus.backup.manifest import BackupManifest, ManifestError, manifest_path, read_manifest, sha256_file
from nexus.backup.pg_backup import BackupRefused, BackupTarget, run_dump
from nexus.backup.verify import BackupVerificationError, VerifiedBackup, verify_backup
from nexus.cli import main
from nexus.commands import backup_cmd
from nexus.config import nexus_config_dir
from nexus.daemon.service_registry import pid_running, process_command

posix_mode = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")


# -- helpers -----------------------------------------------------------------


def _manifest(archive: Path, **changes: object) -> BackupManifest:
    base = BackupManifest(
        archive=archive.name,
        archive_sha256=sha256_file(archive),
        archive_bytes=archive.stat().st_size,
        created_at=datetime(2026, 12, 25, 12, 0, tzinfo=UTC).isoformat(),
        system_identifier="7450000000000000001",
        pg_major=17,
        engine_version="1.0.2",
        database="nexus",
        roles=("nexus_svc",),
        superusers=(),
        tables={"public.t": 3},
    )
    return dataclasses.replace(base, **changes)


def _write_manifest(archive: Path, manifest: BackupManifest) -> None:
    manifest_path(archive).write_text(manifest.to_json(), encoding="utf-8")


def _refused(archive: Path, **kw: Path) -> BackupVerificationError:
    with pytest.raises(BackupVerificationError) as caught:
        verify_backup(archive, **kw)
    return caught.value


def _codes(error: BackupVerificationError) -> list[str]:
    return [f.code for f in error.failures]


def _fake_archive(tmp_path: Path) -> Path:
    archive = tmp_path / "x.dump"
    archive.write_bytes(b"PGDMP not really a dump")
    return archive


def _scratch_leftovers() -> list[Path]:
    return sorted(nexus_config_dir().glob("backup-verify-*"))


# -- the manifest file -------------------------------------------------------


def test_the_manifest_sits_beside_the_archive_and_reads_back_as_written(tmp_path: Path) -> None:
    archive = _fake_archive(tmp_path)
    assert manifest_path(archive) == tmp_path / "x.dump.manifest.json"
    written = _manifest(archive, engine_version=None, tables={"public.t": 0, 'nexus."Odd.Name"': 12})
    _write_manifest(archive, written)
    assert read_manifest(archive) == written


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda d: d.pop("tables"), id="a-missing-field"),
        pytest.param(lambda d: d.update(manifest_version=99), id="a-version-we-do-not-know"),
        pytest.param(lambda d: d.update(tables={"public.t": "3"}), id="a-count-that-is-a-string"),
        pytest.param(lambda d: d.update(tables={"public.t": -1}), id="a-negative-count"),
        pytest.param(lambda d: d.update(tables=[["public.t", 3]]), id="tables-not-a-map"),
        pytest.param(lambda d: d.update(archive_sha256="abc"), id="a-short-sha"),
        pytest.param(lambda d: d.update(pg_major="17"), id="a-major-that-is-a-string"),
        pytest.param(lambda d: d.update(roles="nexus_svc"), id="roles-not-a-list"),
        pytest.param(lambda d: d.update(superusers=[1]), id="a-superuser-that-is-not-a-name"),
        pytest.param(lambda d: d.update(created_at="2026-12-25T12:00:00"), id="a-time-with-no-offset"),
        pytest.param(lambda d: d.update(created_at="yesterday"), id="a-time-that-is-not-one"),
    ],
)
def test_a_damaged_manifest_is_refused_not_read_as_far_as_it_goes(tmp_path: Path, edit) -> None:  # noqa: ANN001
    archive = _fake_archive(tmp_path)
    data = json.loads(_manifest(archive).to_json())
    edit(data)
    manifest_path(archive).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ManifestError):
        read_manifest(archive)
    error = _refused(archive)
    assert _codes(error) == ["manifest_unreadable"], error.failures


# -- refusals that need no PostgreSQL ------------------------------------------


def test_an_absent_archive_is_named(tmp_path: Path) -> None:
    error = _refused(tmp_path / "nothing.dump")
    assert _codes(error) == ["archive_missing"]
    assert "archive_missing" in str(error) and "nothing.dump" in str(error)


def test_an_archive_without_a_manifest_is_named(tmp_path: Path) -> None:
    error = _refused(_fake_archive(tmp_path))
    assert _codes(error) == ["manifest_missing"]
    assert "x.dump.manifest.json" in error.failures[0].detail


def test_a_changed_byte_is_a_sha256_mismatch_and_nothing_is_restored(tmp_path: Path) -> None:
    archive = _fake_archive(tmp_path)
    _write_manifest(archive, _manifest(archive))
    archive.write_bytes(b"PGDMP not really a dumq")
    assert _codes(_refused(archive)) == ["sha256_mismatch"]
    assert not _scratch_leftovers()


def test_a_manifest_that_lists_no_table_verifies_nothing_so_it_fails(tmp_path: Path) -> None:
    archive = _fake_archive(tmp_path)
    _write_manifest(archive, _manifest(archive, tables={}))
    assert _codes(_refused(archive)) == ["nothing_to_verify"]


def test_no_postgres_bundle_is_a_named_failure_not_a_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "no-bins"
    empty.mkdir()
    monkeypatch.setenv("NEXUS_PG_BIN", str(empty))
    archive = _fake_archive(tmp_path)
    _write_manifest(archive, _manifest(archive))
    error = _refused(archive)
    assert _codes(error) == ["pg_tools_unavailable"], error.failures


def test_an_unforeseen_error_is_a_named_failure_not_a_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(path: Path) -> str:
        raise MemoryError("no memory")

    archive = _fake_archive(tmp_path)
    _write_manifest(archive, _manifest(archive))
    monkeypatch.setattr("nexus.backup.verify.sha256_file", boom)
    error = _refused(archive)
    assert _codes(error) == ["verify_error"] and "MemoryError" in error.failures[0].detail


# -- a real database of the session engine's cluster --------------------------


def _sql(target: BackupTarget, db: str, sql: str) -> str:
    proc = subprocess.run(  # noqa: S603 - the bundled psql at the test cluster
        [str(target.psql), "-X", "-q", "-w", "-h", target.host, "-p", str(target.port), "-U", target.user,
         "-d", db, "-t", "-A", "-v", "ON_ERROR_STOP=1", "-f", "-"],
        input=sql, capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


@pytest.fixture
def engine_target(monkeypatch: pytest.MonkeyPatch) -> BackupTarget:
    from tests._engine_substrate import ensure_engine  # noqa: PLC0415 - boots the session engine only when asked

    state = ensure_engine()
    # verify_backup finds its own tools the way the product does
    monkeypatch.setenv("NEXUS_PG_BIN", str(state["pg_bin"]))
    return BackupTarget.from_bin_dir(
        Path(state["pg_bin"]), host="127.0.0.1", port=int(state["pg_port"]), user=state["pg_user"],
        dbname=state["pg_dbname"],
    )


#: A schema with what makes a restore fail for real: a role that owns a table and is named by a policy, the
#: vector extension with an HNSW index, a partitioned table, a foreign key, names that need quoting, and an event
#: trigger, which only a superuser can own.
_SEED = """
CREATE EXTENSION vector;
CREATE SCHEMA "Odd Schema";
CREATE TABLE "Odd Schema"."Odd.Name" (id int PRIMARY KEY);
INSERT INTO "Odd Schema"."Odd.Name" SELECT generate_series(1, 4);
CREATE TABLE public.parent (tenant text NOT NULL, id int NOT NULL, PRIMARY KEY (tenant, id)) PARTITION BY LIST (tenant);
CREATE TABLE public.parent_a PARTITION OF public.parent FOR VALUES IN ('a');
CREATE TABLE public.parent_b PARTITION OF public.parent FOR VALUES IN ('b');
INSERT INTO public.parent VALUES ('a', 1), ('a', 2), ('b', 1);
CREATE TABLE public.child (tenant text, parent_id int, FOREIGN KEY (tenant, parent_id) REFERENCES public.parent);
INSERT INTO public.child VALUES ('a', 1), ('b', 1);
CREATE TABLE public.vec (id int PRIMARY KEY, v vector(3));
INSERT INTO public.vec SELECT i, ARRAY[i, i + 1, i + 2]::real[]::vector FROM generate_series(1, 20) i;
CREATE INDEX ON public.vec USING hnsw (v vector_cosine_ops);
CREATE TABLE public.empty_one (id int);
ALTER TABLE public.vec OWNER TO {role};
ALTER TABLE public.child ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.child FORCE ROW LEVEL SECURITY;
CREATE POLICY only_a ON public.child TO {role} USING (tenant = 'a');
GRANT SELECT ON public.parent TO {role};
CREATE FUNCTION public.noop_ddl() RETURNS event_trigger LANGUAGE plpgsql AS $$ BEGIN END $$;
CREATE EVENT TRIGGER nxbv_noop ON ddl_command_end EXECUTE FUNCTION public.noop_ddl();
"""
_SEEDED = {
    '"Odd Schema"."Odd.Name"': 4, "public.parent_a": 2, "public.parent_b": 1, "public.child": 2,
    "public.vec": 20, "public.empty_one": 0,
}


@pytest.fixture
def source(engine_target: BackupTarget) -> Iterator[tuple[BackupTarget, str]]:
    """A scratch database of the session cluster holding :data:`_SEED`, and the role it uses."""
    suffix = uuid.uuid4().hex[:8]
    db, role = f"nxbv_src_{suffix}", f"nxbv_role_{suffix}"
    _sql(engine_target, "postgres", f"CREATE ROLE {role} NOLOGIN")
    _sql(engine_target, "postgres", f"CREATE DATABASE {db}")
    try:
        _sql(engine_target, db, _SEED.format(role=role))
        yield dataclasses.replace(engine_target, dbname=db), role
    finally:
        _sql(engine_target, "postgres", f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        _sql(engine_target, "postgres", f"DROP ROLE IF EXISTS {role}")


def _backup(monkeypatch: pytest.MonkeyPatch, target: BackupTarget, dest: Path) -> str:
    monkeypatch.setattr(backup_cmd, "resolve_target", lambda: target)
    result = CliRunner().invoke(main, ["backup", "--to", str(dest)])
    assert result.exit_code == 0, result.output
    return result.output


def test_a_backup_carries_a_manifest_that_verifies_by_restoring(
    source: tuple[BackupTarget, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target, role = source
    dest = tmp_path / "out" / "x.dump"
    before = datetime.now(UTC)
    output = _backup(monkeypatch, target, dest)

    assert {p.name for p in dest.parent.iterdir()} == {"x.dump", "x.dump.manifest.json"}
    assert str(manifest_path(dest)) in output
    manifest = read_manifest(dest)
    assert manifest.tables == _SEEDED
    assert manifest.archive == "x.dump"
    assert manifest.archive_sha256 == hashlib.sha256(dest.read_bytes()).hexdigest()
    assert manifest.archive_bytes == dest.stat().st_size
    assert manifest.system_identifier == _sql(target, "postgres", "SELECT system_identifier FROM pg_control_system()")
    assert manifest.pg_major == int(_sql(target, "postgres", "SHOW server_version_num")) // 10000
    assert manifest.database == target.dbname
    assert role in manifest.roles and target.user in manifest.roles
    assert target.user in manifest.superusers and role not in manifest.superusers
    assert before <= datetime.fromisoformat(manifest.created_at) <= datetime.now(UTC)
    if os.name != "nt":
        assert stat.S_IMODE(manifest_path(dest).stat().st_mode) == 0o600

    assert verify_backup(dest) == VerifiedBackup(
        major=manifest.pg_major, system_identifier=manifest.system_identifier,
        created_at=datetime.fromisoformat(manifest.created_at).timestamp(),
        tables_checked=len(_SEEDED), rows_checked=sum(_SEEDED.values()),
    )
    assert not _scratch_leftovers(), "the scratch cluster was left behind"


def test_rows_written_after_the_snapshot_are_in_neither_the_dump_nor_the_counts(
    source: tuple[BackupTarget, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The engine keeps serving during a backup. A write between the snapshot and pg_dump must not make the counts
    disagree with the dump."""
    target, _role = source
    real = pg_backup.dump_snapshot

    @contextlib.contextmanager
    def write_after_the_snapshot(t: BackupTarget):  # noqa: ANN202
        with real(t) as snapshot:
            _sql(t, t.dbname, "INSERT INTO public.empty_one VALUES (1); DELETE FROM public.child WHERE tenant = 'b'")
            yield snapshot

    monkeypatch.setattr(pg_backup, "dump_snapshot", write_after_the_snapshot)
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)

    assert read_manifest(dest).tables == _SEEDED
    assert verify_backup(dest).rows_checked == sum(_SEEDED.values())


def test_an_interrupted_backup_leaves_no_session_holding_the_snapshot(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    target, _role = source
    dest = tmp_path / "out" / "x.dump"

    def interrupt(_done: int) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_dump(target, dest, on_progress=interrupt, poll_s=0.05)
    assert list(dest.parent.iterdir()) == []
    sessions = f"SELECT count(*) FROM pg_stat_activity WHERE datname = '{target.dbname}'"
    deadline = time.monotonic() + 10
    while (open_sessions := _sql(target, "postgres", sessions)) != "0" and time.monotonic() < deadline:
        time.sleep(0.1)
    assert open_sessions == "0"


def test_counts_and_tables_that_disagree_with_the_restore_are_each_named(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    tables = dict(read_manifest(dest).tables)
    tables["public.vec"] += 1
    del tables["public.parent_b"]
    tables["public.gone"] = 5
    _write_manifest(dest, dataclasses.replace(read_manifest(dest), tables=tables))

    error = _refused(dest)
    named = {f.code: f.detail for f in error.failures}
    assert set(named) == {"row_count_mismatch", "table_missing", "table_unexpected"}, error.failures
    assert "public.vec" in named["row_count_mismatch"] and "21" in named["row_count_mismatch"]
    assert "public.gone" in named["table_missing"]
    assert "public.parent_b" in named["table_unexpected"]
    assert not _scratch_leftovers()


def test_an_archive_that_does_not_restore_is_named_even_with_a_matching_sha(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    manifest = read_manifest(dest)
    data = dest.read_bytes()
    dest.write_bytes(data[: len(data) * 3 // 4])
    _write_manifest(dest, dataclasses.replace(manifest, archive_sha256=sha256_file(dest)))

    error = _refused(dest)
    assert _codes(error) == ["restore_failed"], error.failures
    assert "pg_restore" in error.failures[0].detail
    assert not _scratch_leftovers()


def test_a_role_the_manifest_does_not_name_fails_the_restore(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    """The dump names roles it does not hold, so the manifest's list is what makes a restore elsewhere work."""
    target, role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    manifest = read_manifest(dest)
    _write_manifest(dest, dataclasses.replace(manifest, roles=tuple(r for r in manifest.roles if r != role)))

    error = _refused(dest)
    assert _codes(error) == ["restore_failed"] and role in error.failures[0].detail, error.failures


def test_tools_older_than_the_dumped_cluster_are_refused_by_name(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    _write_manifest(dest, dataclasses.replace(read_manifest(dest), pg_major=99))
    error = _refused(dest)
    assert _codes(error) == ["pg_tools_too_old"], error.failures
    assert not _scratch_leftovers()


def test_a_manifest_that_names_another_major_than_the_archive_is_refused(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    """``major`` is what a caller gates on, so it is read from the manifest only when the archive agrees."""
    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    manifest = read_manifest(dest)
    _write_manifest(dest, dataclasses.replace(manifest, pg_major=manifest.pg_major - 1))
    error = _refused(dest)
    assert _codes(error) == ["pg_major_mismatch"] and str(manifest.pg_major) in error.failures[0].detail


def test_a_scratch_cluster_that_cannot_be_made_is_named(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory", encoding="utf-8")
    error = _refused(dest, work_dir=blocker)
    assert _codes(error) == ["scratch_cluster_failed"], error.failures


def test_the_scratch_cluster_is_its_own_server_and_is_gone_afterwards(
    source: tuple[BackupTarget, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its own port and socket directory: never the source cluster's, and nothing listens there afterwards."""
    from nexus.backup import verify  # noqa: PLC0415 - one test reads its internals
    from nexus.db.pg_provision import _port_accepting  # noqa: PLC0415 - as above

    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    seen: dict[str, object] = {}
    real_stop = verify._ScratchCluster.stop

    def record_then_stop(self):  # noqa: ANN001, ANN202
        seen["port"], seen["socket_dir"], seen["pgdata"] = self.port, self.socket_dir, self.pgdata
        seen["alive_before"] = _port_accepting("127.0.0.1", self.port)
        seen["max_wal_size"] = self.psql("postgres", "SHOW max_wal_size;").strip()
        return real_stop(self)

    monkeypatch.setattr(verify._ScratchCluster, "stop", record_then_stop)
    verify_backup(dest)
    assert seen["port"] != target.port and seen["alive_before"] is True
    assert seen["max_wal_size"] == "128MB"  # the default 1GB of WAL sits beside the restored data
    assert not _port_accepting("127.0.0.1", seen["port"])
    assert not seen["pgdata"].exists()
    if os.name != "nt":
        assert seen["socket_dir"] is not None and not seen["socket_dir"].exists()


def test_the_engines_own_database_backs_up_and_verifies(
    engine_target: BackupTarget, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The schema a real install dumps: every role, extension, partition and policy the engine creates."""
    dest = tmp_path / "out" / "engine.dump"
    _backup(monkeypatch, engine_target, dest)
    manifest = read_manifest(dest)
    assert any(name.startswith("nexus.") for name in manifest.tables), sorted(manifest.tables)[:20]
    assert sum(manifest.tables.values()) > 0

    verified = verify_backup(dest)
    assert verified.tables_checked == len(manifest.tables) > 20
    assert verified.system_identifier == manifest.system_identifier


def test_a_scratch_cluster_that_will_not_stop_fails_the_verification(
    source: tuple[BackupTarget, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backup that matched is still refused, by name, when a copy of the data is left being served."""
    from nexus.backup import verify  # noqa: PLC0415 - one test reads its internals

    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    real_stop = verify._ScratchCluster.stop

    def stop_then_say_it_did_not(self):  # noqa: ANN001, ANN202
        assert real_stop(self) is None
        return "still running (simulated)"

    monkeypatch.setattr(verify._ScratchCluster, "stop", stop_then_say_it_did_not)
    error = _refused(dest)
    assert _codes(error) == ["scratch_cleanup_failed"], error.failures


def test_a_manifest_already_at_the_destination_is_refused_and_left_alone(
    source: tuple[BackupTarget, str], tmp_path: Path,
) -> None:
    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    dest.parent.mkdir()
    manifest_path(dest).write_text("someone's manifest", encoding="utf-8")
    with pytest.raises(BackupRefused, match="already exists"):
        run_dump(target, dest, poll_s=0.05)
    assert manifest_path(dest).read_text(encoding="utf-8") == "someone's manifest"
    assert {p.name for p in dest.parent.iterdir()} == {"x.dump.manifest.json"}


# -- a verifier that is stopped, or killed, leaves no server behind -------------

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX signals")

#: A real verifier in a process of its own, held at one phase. ``restore``: waits, to be signalled from outside, with
#: the scratch cluster up. ``start`` / ``stop``: signals itself just after the cluster started, or as the cleanup
#: begins. Once the cluster is up it writes its data directory and socket directory to the marker file.
_CHILD = """
import os, signal, sys, time
from pathlib import Path
from nexus.backup import verify

phase, archive, work, marker = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
real_start, real_stop = verify._ScratchCluster.start, verify._ScratchCluster.stop

def start(self):
    real_start(self)
    marker.with_suffix(".tmp").write_text(f"{self.pgdata}\\n{self.socket_dir}\\n")
    marker.with_suffix(".tmp").rename(marker)
    if phase == "start":
        os.kill(os.getpid(), signal.SIGTERM)

def stop(self):
    if phase == "stop":
        os.kill(os.getpid(), signal.SIGTERM)
    return real_stop(self)

def wait_to_be_signalled(cluster, *args):
    time.sleep(300)

verify._ScratchCluster.start, verify._ScratchCluster.stop = start, stop
if phase == "restore":
    verify._restore_and_count = wait_to_be_signalled
verify.verify_backup(archive, work_dir=work)
print("the verification returned")
"""


@pytest.fixture
def archive_of_source(source: tuple[BackupTarget, str], tmp_path: Path) -> Path:
    target, _role = source
    dest = tmp_path / "out" / "x.dump"
    run_dump(target, dest, poll_s=0.05)
    return dest


def _child(phase: str, archive: Path, work: Path, tmp_path: Path) -> tuple[subprocess.Popen[bytes], Path]:
    marker = tmp_path / "marker"
    with (tmp_path / "child.log").open("wb") as out:
        child = subprocess.Popen(  # noqa: S603 - this interpreter, a script from this file
            [sys.executable, "-c", _CHILD, phase, str(archive), str(work), str(marker)],
            stdout=out, stderr=subprocess.STDOUT,
        )
    return child, marker


def _child_log(tmp_path: Path) -> str:
    return (tmp_path / "child.log").read_text(encoding="utf-8", errors="replace")[-3000:]


def _wait_for_cluster(child: subprocess.Popen[bytes], marker: Path, tmp_path: Path) -> tuple[Path, Path, int]:
    """The child's scratch data directory, socket directory and postmaster pid."""
    deadline = time.monotonic() + 120
    while not marker.exists():
        assert child.poll() is None and time.monotonic() < deadline, f"no scratch cluster: {_child_log(tmp_path)}"
        time.sleep(0.05)
    pgdata, sockets = (Path(line) for line in marker.read_text().splitlines())
    return pgdata, sockets, int((pgdata / "postmaster.pid").read_text().splitlines()[0])


def _server_still_recorded(marker: Path) -> int | None:
    """The pid in the child's scratch ``postmaster.pid``, if the file is still there."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        return int((Path(marker.read_text().splitlines()[0]) / "postmaster.pid").read_text().splitlines()[0])
    return None


def _reap(child: subprocess.Popen[bytes], postmaster: int | None) -> None:
    """A red run must not leave its child or its server behind."""
    if child.poll() is None:
        child.kill()
        child.wait(30)
    if postmaster is not None and pid_running(postmaster):
        os.kill(postmaster, signal.SIGQUIT)


@posix_only
def test_a_sigterm_stops_the_scratch_postmaster_and_still_ends_the_verifier(
    archive_of_source: Path, tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    child, marker = _child("restore", archive_of_source, work, tmp_path)
    postmaster = None
    try:
        pgdata, sockets, postmaster = _wait_for_cluster(child, marker, tmp_path)
        assert pid_running(postmaster) and sockets.is_dir()
        child.send_signal(signal.SIGTERM)
        assert child.wait(60) == -signal.SIGTERM, f"the signal was not passed on: {_child_log(tmp_path)}"
        assert not pid_running(postmaster)
        assert not sockets.exists() and list(work.iterdir()) == []
    finally:
        _reap(child, postmaster)


@posix_only
@pytest.mark.parametrize("phase", ["start", "stop"])
def test_a_sigterm_during_the_start_or_the_cleanup_is_held_until_the_server_is_stopped(
    phase: str, archive_of_source: Path, tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    child, marker = _child(phase, archive_of_source, work, tmp_path)
    try:
        assert child.wait(120) == -signal.SIGTERM, _child_log(tmp_path)
        _pgdata, sockets = (Path(line) for line in marker.read_text().splitlines())
        assert not sockets.exists() and list(work.iterdir()) == []
        assert "the verification returned" not in _child_log(tmp_path)
    finally:
        _reap(child, _server_still_recorded(marker))


@posix_only
def test_the_next_verification_removes_what_a_killed_verifier_left_running(
    archive_of_source: Path, tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    child, marker = _child("restore", archive_of_source, work, tmp_path)
    postmaster = None
    try:
        pgdata, sockets, postmaster = _wait_for_cluster(child, marker, tmp_path)
        child.kill()
        child.wait(60)
        assert pid_running(postmaster), "the control: SIGKILL alone leaves the server running"
        assert pgdata.is_dir() and sockets.is_dir()

        verify_backup(archive_of_source, work_dir=work)

        assert not pid_running(postmaster)
        assert not sockets.exists() and list(work.iterdir()) == []
    finally:
        _reap(child, postmaster)


def _dead_pid() -> int:
    done = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603
    done.wait(60)
    return done.pid


def _leftover(work: Path, owner: int, server_pid: int, datadir: Path | None = None) -> Path:
    root = work / f"backup-verify-{owner}-abc123"
    (root / "data").mkdir(parents=True)
    (root / "data" / "postmaster.pid").write_text(f"{server_pid}\n{datadir or root / 'data'}\n")
    return root


@pytest.fixture
def bystander() -> Iterator[subprocess.Popen[bytes]]:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])  # noqa: S603
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait(30)


@posix_only
def test_a_leftover_pid_that_is_now_another_process_is_never_signalled(
    tmp_path: Path, bystander: subprocess.Popen[bytes],
) -> None:
    """``postmaster.pid`` outlives its server, and the pid can be given to anything."""
    root = _leftover(tmp_path / "work", _dead_pid(), bystander.pid)
    _refused(tmp_path / "nothing.dump", work_dir=tmp_path / "work")
    assert bystander.poll() is None
    assert not root.exists(), "a directory with no server of its own is removed"


@posix_only
def test_a_leftover_that_names_another_data_directory_is_left_alone(
    tmp_path: Path, bystander: subprocess.Popen[bytes],
) -> None:
    root = _leftover(tmp_path / "work", _dead_pid(), bystander.pid, datadir=tmp_path)
    _refused(tmp_path / "nothing.dump", work_dir=tmp_path / "work")
    assert bystander.poll() is None and root.is_dir()


@pytest.mark.parametrize(
    "content", ["", "\n", "4242\n", "4242", "words\n/tmp\n", "0\n/tmp\n", "99999999999999999999\n/tmp\n"],
    ids=["empty", "blank", "one-line", "one-line-unterminated", "words", "zero", "overflow"],
)
def test_a_leftover_whose_lock_file_names_no_server_to_check_is_kept(tmp_path: Path, content: str) -> None:
    """A half-written ``postmaster.pid`` does not say that no server is running."""
    root = _leftover(tmp_path / "work", _dead_pid(), 0)
    (root / "data" / "postmaster.pid").write_text(content, encoding="utf-8")

    _refused(tmp_path / "nothing.dump", work_dir=tmp_path / "work")

    assert (root / "data" / "postmaster.pid").read_text(encoding="utf-8") == content
    with capture_logs() as logged:
        _refused(tmp_path / "nothing.dump", work_dir=tmp_path / "work")
    (kept,) = [row["detail"] for row in logged if row["event"] == "backup_verify_leftover_kept"]
    assert kept.endswith(f"delete {root}")


@posix_only
def test_a_leftover_standalone_backend_is_stopped_before_its_directory_goes(tmp_path: Path) -> None:
    """A standalone backend writes its pid negated, and its command line is not a postmaster's."""
    root = _leftover(tmp_path / "work", _dead_pid(), 0)
    backend = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", "import time; time.sleep(120)", "--single", str(root / "data")],
    )
    try:
        # Popen returns before the child execs; until then its command line is this test's, which a pid reuse check
        # rightly reads as another process
        deadline = time.monotonic() + 30
        while "--single" not in process_command(backend.pid):
            assert time.monotonic() < deadline, f"the backend's command line never named --single: {process_command(backend.pid)!r}"
            time.sleep(0.01)
        (root / "data" / "postmaster.pid").write_text(f"-{backend.pid}\n{root / 'data'}\n", encoding="utf-8")

        _refused(tmp_path / "nothing.dump", work_dir=tmp_path / "work")

        backend.wait(30)
        assert not root.exists()
    finally:
        backend.kill()
        backend.wait(30)


def test_a_scratch_directory_whose_verifier_is_alive_is_left_alone(tmp_path: Path) -> None:
    live = _leftover(tmp_path / "work", os.getpid(), _dead_pid())  # its server is gone: only its owner keeps it
    dead = _leftover(tmp_path / "work", _dead_pid(), _dead_pid())
    other = tmp_path / "work" / "backup-verify-not-ours"
    other.mkdir()
    _refused(tmp_path / "nothing.dump", work_dir=tmp_path / "work")
    assert live.is_dir() and other.is_dir() and not dead.exists()
    shutil.rmtree(live)
