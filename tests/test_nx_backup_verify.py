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
import stat
import subprocess
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus.backup import pg_backup
from nexus.backup.manifest import BackupManifest, ManifestError, manifest_path, read_manifest, sha256_file
from nexus.backup.pg_backup import BackupRefused, BackupTarget, run_dump
from nexus.backup.verify import BackupVerificationError, VerifiedBackup, verify_backup
from nexus.cli import main
from nexus.commands import backup_cmd
from nexus.config import nexus_config_dir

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
        return real_stop(self)

    monkeypatch.setattr(verify._ScratchCluster, "stop", record_then_stop)
    verify_backup(dest)
    assert seen["port"] != target.port and seen["alive_before"] is True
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
