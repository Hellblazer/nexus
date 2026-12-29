# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interrupt each rename. Only disk state survives into the next call."""
import hashlib
import json
import sys
import threading
from functools import partial
from types import SimpleNamespace

import pytest

from nexus.commands import daemon
from nexus.daemon.binary_install import pg_bundle_asset_name
from nexus.daemon.service_registry import (
    ServiceRegistry,
    SpawnLockBusyError,
    service_identity,
    spawn_lock_filename,
    spawn_lock_held_here,
)
from nexus.db import pg_bundle
from nexus.db import pg_provision as pp
from nexus.db.pg_upgrade import cutover as job
from nexus.db.pg_upgrade import engine_smoke, recovery_pair, source_check, start_fence, state
from nexus.db.pg_upgrade.state import IllegalTransition, Phase
from tests.db._pg_major_fakes import child, job_lock

_CONTROL = "pg_controldata.exe" if sys.platform == "win32" else "pg_controldata"
OK = SimpleNamespace(ok=True)


class Crash(BaseException):
    pass


class Job:
    """The job's hold of the service spawn lock: let go for the service start and taken again after it."""

    def __init__(self, root):
        self.root = root
        self.take()

    def take(self):
        self._hold = job_lock(self.root)

    def release(self):
        self._hold.release()

    def start(self, *, smoke):
        self.release()
        try:
            return job.start_and_verify(self.root, smoke=smoke)
        finally:
            self.take()


@pytest.fixture
def held(tmp_path):
    """A test that wants no job releases it."""
    hold = Job(tmp_path)
    yield hold
    hold.release()


@pytest.fixture
def site(tmp_path, monkeypatch, held):
    root = tmp_path
    for name in ("postgres", "pg-bundle"):
        for suffix, major in (("", "17"), (".next", "19")):
            directory = root / (name + suffix)
            directory.mkdir()
            (directory / ("PG_VERSION" if name == "postgres" else "binary")).write_text(major)
    (root / "pg_credentials").write_text(f"PG_DATA={root / 'postgres'}\n")
    service = root / "service"
    digests = []
    for dest, archive in ((service, b"old"), (service / "pg19-pending", b"new")):
        dest.mkdir()
        asset = pg_bundle_asset_name()
        (dest / asset).write_bytes(archive)
        digests.append(hashlib.sha256(archive).hexdigest())
        (dest / "nexus-pg.meta.json").write_text(json.dumps({"asset": asset, "sha256": digests[-1]}))
    state.begin(root, system_identifier="123", source_major=17, target_major=19,
                data_path=root / "postgres", tree_path=root / "pg-bundle",
                data_checksums=True, source_tree_digest=digests[0], source_vector_version="0.8.7")
    for phase in (Phase.FENCED, Phase.STAGED, Phase.COPIED, Phase.VALIDATED):
        state.advance(root, phase, target_archive_digest=digests[1])
    state.record_smoke(root, omitted_groups=("voyage-code-3",), target_system_identifier="456")
    monkeypatch.setattr(job, "verify_source", lambda root, record: None)
    def probe(argv, *, env, timeout, kill_on_interrupt):
        # The staged target before the swap, the promoted one after it, each with its own tree.
        assert argv in [[str(root / tree / "bundle/bin" / _CONTROL), str(root / data)]
                        for tree, data in (("pg-bundle", "postgres"), ("pg-bundle.next", "postgres.next"))]
        assert env["LC_ALL"] == "C" and 0 < timeout <= 60
        return SimpleNamespace(returncode=0, stderr="", stdout=control("456"))

    monkeypatch.setattr(source_check, "run_bounded", probe)
    return root


def live(root):
    return {name: {str(p.relative_to(root / name)): p.read_bytes() for p in (root / name).rglob("*")
                   if p.is_file()} for name in ("postgres", "pg-bundle")} | {
        "archive": (root / "service" / pg_bundle_asset_name()).read_bytes(),
        "receipt": (root / "service/nexus-pg.meta.json").read_bytes(),
        "credentials": (root / "pg_credentials").read_bytes(),
    }


def interrupt(root, patch, number, after, reverse=False):
    real = job.replace_with_retry
    calls = 0

    def rename(src, dst, **kwargs):
        nonlocal calls
        calls += 1
        record = state.read_state(root)
        assert record.phase is (Phase.ROLLING_BACK if reverse else Phase.SWAPPING)
        assert record.renames[-1].startswith("undo_") == reverse
        assert state.start_refusal(root)
        if calls == number and not after:
            raise Crash
        real(src, dst, **kwargs)
        if calls == number:
            raise Crash

    with patch.context() as m, pytest.raises(Crash):
        m.setattr(job, "replace_with_retry", rename)
        if reverse:
            job.rollback(root, discard_writes=True)
        else:
            job.cutover(root, OK)


@pytest.mark.parametrize("number", range(1, 5))
@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("direction", ["continue", "reverse", "resume_reverse"])
def test_interrupted_rename(site, monkeypatch, number, after, direction):
    original = live(site)
    if direction == "resume_reverse":
        job.cutover(site, OK)
        interrupt(site, monkeypatch, number, after, reverse=True)
        with pytest.raises(IllegalTransition):
            job.cutover(site)
    else:
        interrupt(site, monkeypatch, number, after)
    if direction == "continue":
        assert job.cutover(site).phase is Phase.ADMITTED
        assert live(site)["archive"] == b"new"
        assert live(site)["postgres"] == {"PG_VERSION": b"19"}
        assert live(site)["pg-bundle"] == {"binary": b"19"}
        assert live(site)["credentials"] == original["credentials"]
    else:
        assert job.rollback(site).phase is Phase.ROLLED_BACK
        assert live(site) == original
        assert (site / "postgres.next/PG_VERSION").read_text() == "19"


def test_no_swap_without_a_recorded_smoke(site):
    for phase in (Phase.FENCED, Phase.STAGED, Phase.COPIED, Phase.VALIDATED):  # a restart forgets the smoke
        state.advance(site, phase, target_archive_digest=hashlib.sha256(b"new").hexdigest())
    before = live(site)

    with pytest.raises(IllegalTransition, match="smoke"):
        job.cutover(site, OK)

    assert live(site) == before
    assert state.read_state(site).phase is Phase.ROLLED_BACK


def test_no_swap_of_a_staged_cluster_the_smoke_did_not_pass_on(site, monkeypatch):
    original = live(site)
    read = []

    def other(argv, **kwargs):
        read.append(argv)
        return SimpleNamespace(returncode=0, stderr="", stdout=control("789"))

    monkeypatch.setattr(source_check, "run_bounded", other)
    with pytest.raises(IllegalTransition, match="not the one the engine check passed on"):
        job.cutover(site, OK)

    assert read == [[str(site / "pg-bundle.next/bundle/bin" / _CONTROL), str(site / "postgres.next")]]
    assert live(site) == original
    assert (site / "postgres.next/PG_VERSION").read_text() == "19"
    assert state.read_state(site).phase is Phase.ROLLED_BACK
    assert state.read_state(site).renames == ()


def _identify_server(monkeypatch, data):
    # On Windows the process working directory is unavailable. Model only
    # the image and arguments of the real, running test child.
    if sys.platform == "win32":
        api = SimpleNamespace(
            open_process=lambda pid: (pid, 0), image_path=lambda h: "postgres.exe",
            command_line=lambda h: f'postgres -D "{data}"', close=lambda h: None,
        )
        monkeypatch.setattr(start_fence.winproc_core, "ctypes_win_info_api", lambda: api)


def real_live_smoke(site, monkeypatch):
    """``partial(smoke_live, config_dir=..., expected_version=...)`` over the promoted install, with only the
    engine's answers faked, and the list of what the engine was asked."""
    bin_dir = pg_bundle.bundle_bin_dir(site / "pg-bundle")
    bin_dir.mkdir(parents=True)
    for name in ("initdb", "pg_ctl", "psql", "createdb"):
        if sys.platform == "win32":
            name += ".exe"
        (bin_dir / name).write_text('#!/bin/sh\necho "pg_ctl (PostgreSQL) 19.0"\n')
        (bin_dir / name).chmod(0o700)
    if sys.platform == "win32":
        monkeypatch.setattr(pg_bundle, "bundle_major", lambda found: 19 if found == bin_dir else None)
    (site / "pg-bundle/.nx_bundle_extracted").write_text("size=1\n")
    (site / "pg_credentials").write_text(
        f"PG_DATA={site / 'postgres'}\nPG_PORT=5433\n{pp.SUPERUSER_PASS_KEY}=super\n")
    for name in ("NEXUS_PG_BIN", "NEXUS_SERVICE_BIN", "NEXUS_SERVICE_JAR", "NX_SERVICE_TOKEN", "NX_SERVICE_URL"):
        monkeypatch.delenv(name, raising=False)
    # Another install's lease in the process's own config directory: not the one to take a token from.
    ambient = site / "ambient"
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(ambient))
    for directory, token in ((ambient, "of-another-install"), (site, "of-this-install")):
        ServiceRegistry(dir=directory, tier="storage_service", ttl=600).publish(
            service_identity(), endpoint={"host": "127.0.0.1", "port": 55555, "token": token},
            version="1.0.3", owner_token=token)

    def never(*args, **kwargs):
        raise AssertionError("a live lease is published: nothing may be started")

    monkeypatch.setattr(daemon, "_start_via_autostart_unit", never)
    monkeypatch.setattr(daemon, "_supervisor_argv", never)
    asked = []

    def check_engine(port, *, expected_version, populated, token=None, sql_groups=frozenset()):
        asked.append((port, expected_version, token))
        if "voyage-code-3" not in sql_groups:
            raise RuntimeError("private engine cannot search model group voyage-code-3 and has no validated SQL evidence")

    monkeypatch.setattr(engine_smoke, "check_engine", check_engine)
    return partial(engine_smoke.smoke_live, config_dir=site, expected_version="1.0.3"), asked


@pytest.mark.parametrize("number", range(1, 5))
def test_the_smoke_record_reaches_the_live_check_after_a_crash(site, held, monkeypatch, number):
    """``smoke_live`` runs after the lock is released and takes the omitted groups from the record."""
    interrupt(site, monkeypatch, number, after=True)
    job.cutover(site)
    smoke, asked = real_live_smoke(site, monkeypatch)

    assert held.start(smoke=smoke).phase is Phase.RETAINED

    assert asked == [(55555, "1.0.3", "of-this-install")]
    assert state.read_state(site).target_system_identifier == "456"


def test_the_real_live_smoke_is_complete_as_the_job_passes_it(site, held, monkeypatch):
    """``partial(smoke_live, config_dir=..., expected_version=...)`` and nothing else: the omitted groups come from
    the record, the programs from this install's bundle and the token from this install's lease. Only the engine's
    answers are faked."""
    job.cutover(site, OK)
    smoke, asked = real_live_smoke(site, monkeypatch)

    assert held.start(smoke=smoke).phase is Phase.RETAINED

    assert asked == [(55555, "1.0.3", "of-this-install")]


@pytest.mark.parametrize("phase", [Phase.ADMITTED, Phase.ROLLED_BACK])
def test_the_service_start_refuses_while_the_job_still_holds_the_spawn_lock(site, held, phase):
    """The supervisor the smoke starts would wait on the thread that waits for it."""
    job.cutover(site, OK)
    if phase is Phase.ROLLED_BACK:
        job.rollback(site, discard_writes=True)
    record = state.read_state(site)
    started = []

    with pytest.raises(IllegalTransition, match="spawn lock"):
        job.start_and_verify(site, smoke=started.append)

    assert started == [] and state.read_state(site) == record
    assert held.start(smoke=started.append).phase is (Phase.RETAINED if phase is Phase.ADMITTED else phase)
    assert started == [19 if phase is Phase.ADMITTED else 17]


@pytest.mark.parametrize("phase", [Phase.SWAPPED, Phase.ADMITTED])
def test_admission_crash(site, monkeypatch, phase):
    write = state._write

    def crash(root, record):
        saved = write(root, record)
        if record.phase is phase:
            raise Crash
        return saved

    with monkeypatch.context() as m, pytest.raises(Crash):
        m.setattr(state, "_write", crash)
        job.cutover(site, OK)
    if phase is Phase.ADMITTED:
        with pytest.raises(IllegalTransition, match="every write"):
            job.rollback(site)
    job.cutover(site)
    assert live(site)["archive"] == b"new"
    assert (site / "service/pg17-retained" / pg_bundle_asset_name()).read_bytes() == b"old"


def retain(site, held):
    job.cutover(site, OK)

    def smoke(major):
        assert major == 19
        assert state.read_state(site).admitted_at is not None
        assert live(site)["archive"] == b"new"
        assert state.start_refusal(site) is None

    assert held.start(smoke=smoke).phase is Phase.RETAINED


def test_discard_requires_explicit_consent(site, held):
    old = live(site)
    retain(site, held)
    (site / "postgres/new").write_bytes(b"write")
    with pytest.raises(IllegalTransition, match="every write"):
        job.rollback(site)
    assert job.rollback(site, discard_writes=True).phase is Phase.ROLLED_BACK
    started = []
    held.start(smoke=started.append)
    assert started == [17]
    assert live(site) == old
    assert (site / "postgres.next/new").read_bytes() == b"write"


def test_failure_to_verify_source_keeps_fence(site, held, monkeypatch):
    retain(site, held)

    def failed(root, record):
        assert state.start_refusal(root)
        assert live(root)["archive"] == b"old"
        raise ValueError("identity")

    monkeypatch.setattr(job, "verify_source", failed)
    with pytest.raises(ValueError, match="identity"):
        job.rollback(site, discard_writes=True)
    assert state.start_refusal(site)


def test_reject_invalid_verdict(site):
    original = live(site)
    with pytest.raises(IllegalTransition):
        job.cutover(site, SimpleNamespace(ok=False))
    assert live(site) == original
    assert state.read_state(site).phase is Phase.ROLLED_BACK


def test_failed_smoke_never_authorizes_removal(site, held):
    job.cutover(site, OK)

    def fail(major):
        raise ValueError("smoke")

    with pytest.raises(ValueError):
        held.start(smoke=fail)
    with pytest.raises(IllegalTransition):
        job.finalize(site)
    assert state.read_state(site).phase is Phase.ADMITTED
    assert (site / "postgres.pg17").is_dir()


def control(identifier):
    return f"pg_control version number: 1905\nDatabase system identifier: {identifier}\n"


def finalize(root, *, caller=None, **changes):
    fields = dict(major=19, system_identifier="456", created_at=state.read_state(root).admitted_at + 1)
    fields.update(changes)
    return job.finalize(root, archive=root / "backup", target_system_identifier=caller,
                        verify_backup=lambda path: SimpleNamespace(**fields))


@pytest.mark.parametrize("bad", [None, {"major": 17}, {"system_identifier": "123"},
                                 {"created_at": 0}, {"created_at": float("nan")}])
def test_bad_backup_preserves_rollback(site, held, bad):
    retain(site, held)
    with pytest.raises(IllegalTransition):
        if bad is None:
            job.finalize(site)
        else:
            finalize(site, **bad)
    assert state.read_state(site).finalize_started_at is None
    job.rollback(site, discard_writes=True)


@pytest.mark.parametrize("number", [1, 2, 3])
def test_finalize_resumes_after_deletion(site, held, monkeypatch, number):
    retain(site, held)
    old = live(site)
    remove = job.rmtree
    calls = 0

    def delete(path):
        nonlocal calls
        assert state.read_state(site).finalize_started_at is not None
        remove(path)
        calls += 1
        if calls == number:
            raise Crash

    with monkeypatch.context() as m, pytest.raises(Crash):
        m.setattr(job, "rmtree", delete)
        finalize(site)
    with pytest.raises(IllegalTransition):
        job.rollback(site, discard_writes=True)
    with monkeypatch.context() as m, pytest.raises(IllegalTransition, match="live.*differs"):
        result = SimpleNamespace(returncode=0, stderr="", stdout=control("789"))
        m.setattr(source_check, "run_bounded", lambda *a, **kw: result)
        job.finalize(site)
    retained = ["postgres.pg17", "pg-bundle.pg17", "service/pg17-retained"]
    assert all((site / path).exists() for path in retained[number:])
    assert state.read_state(site).phase is Phase.RETAINED
    assert job.finalize(site).phase is Phase.FINALIZED
    assert live(site) == old
    for path in ("postgres.pg17", "pg-bundle.pg17", "service/pg17-retained"):
        assert not (site / path).exists()


def test_unexpected_data_path_refused(site, held):
    retain(site, held)
    (site / "pg_credentials").write_text(f"PG_DATA={site / 'other'}\n")
    with pytest.raises(state.MigrationStateError):
        finalize(site)
    assert (site / "postgres.pg17").exists()


def test_interrupted_recovery_pair_cannot_start(site, held, monkeypatch):
    with monkeypatch.context() as m, pytest.raises(Crash):
        def stop(*args, **kwargs):
            raise Crash
        m.setattr(job, "move_pair", stop)
        job.cutover(site, OK)
    with pytest.raises(state.MigrationStateError):
        held.start(smoke=lambda major: pytest.fail("pair incomplete"))
    job.cutover(site)
    held.start(smoke=lambda major: None)


def test_backup_in_retained_tree_cannot_authorize_its_own_removal(site, held):
    retain(site, held)
    archive = site / "postgres.pg17/backup"
    archive.write_bytes(b"dump")
    with pytest.raises(IllegalTransition):
        job.finalize(site, archive=archive, target_system_identifier="456",
                     verify_backup=lambda path: SimpleNamespace(major=19, system_identifier="456",
                                                               created_at=state.read_state(site).admitted_at + 1))
    assert archive.exists()
    assert state.read_state(site).finalize_started_at is None


def test_ordinary_failure_before_admission_reverses_automatically(site, monkeypatch):
    original = live(site)
    replace = job.replace_with_retry

    def fail(src, dst, **kwargs):
        if src == site / "pg-bundle.next":
            raise OSError("promotion failed")
        replace(src, dst, **kwargs)

    monkeypatch.setattr(job, "replace_with_retry", fail)
    with pytest.raises(OSError, match="promotion"):
        job.cutover(site, OK)
    assert state.read_state(site).phase is Phase.ROLLED_BACK
    assert live(site) == original


@pytest.mark.parametrize("where", ["the_admitted_write", "the_recovery_pair_move"])
def test_an_ordinary_error_after_admission_is_not_reversed(site, held, monkeypatch, where):
    """The write reached disk before it raised: the record says ``admitted``, so the resume table's answer is to
    finish admission. Nothing turns round without the user's flag."""
    original = live(site)

    def fail(*_args, **_kwargs):
        raise OSError(5, "io error after admission")

    with monkeypatch.context() as m, pytest.raises(OSError, match="after admission"):
        if where == "the_admitted_write":
            write = state._write

            def admitted_then_fail(root, record):
                saved = write(root, record)
                return fail() if record.phase is Phase.ADMITTED else saved

            m.setattr(state, "_write", admitted_then_fail)
        else:
            m.setattr(recovery_pair, "replace_with_retry", fail)
        job.cutover(site, OK)

    found = state.read_state(site)
    assert found.phase is Phase.ADMITTED
    assert not [name for name in found.renames if name.startswith("undo_")]
    assert (site / "postgres/PG_VERSION").read_text() == "19"
    assert (site / "postgres.pg17/PG_VERSION").read_text() == "17"
    assert state.start_refusal(site)  # the recovery pair has not moved
    with pytest.raises(IllegalTransition, match="every write"):
        job.rollback(site)

    assert job.cutover(site).phase is Phase.ADMITTED
    assert live(site)["archive"] == b"new"
    assert (site / "service/pg17-retained" / pg_bundle_asset_name()).read_bytes() == original["archive"]
    assert state.start_refusal(site) is None


@pytest.mark.parametrize("moved_back", [0, 1, 2, 3])
def test_a_rollback_restores_a_moved_pair_the_record_no_longer_vouches_for(site, monkeypatch, moved_back):
    """Straight from ``admitted`` the admission time is the record's only trace of it; the moved files are the other.
    A rollback that died *moved_back* files into restoring the pair leaves as few as one of the two set aside."""
    original = live(site)
    job.cutover(site, OK)
    real = recovery_pair.replace_with_retry
    with monkeypatch.context() as m, pytest.raises(Crash):
        renames = []

        def stop(src, dst):
            if len(renames) == moved_back:
                raise Crash
            renames.append(src)
            real(src, dst)

        m.setattr(recovery_pair, "replace_with_retry", stop)
        job.rollback(site, discard_writes=True)
    row = json.loads(state.state_path(site).read_text(encoding="utf-8"))
    del row["phase_times"]["admitted"]
    state.state_path(site).write_text(json.dumps(row), encoding="utf-8")

    assert job.rollback(site).phase is Phase.ROLLED_BACK

    assert live(site) == original
    assert not list((site / "service/pg17-retained").iterdir())


def test_a_backup_taken_at_the_admission_instant_is_not_after_it(site, held):
    retain(site, held)

    with pytest.raises(IllegalTransition, match="post-admission"):
        finalize(site, created_at=state.read_state(site).admitted_at)

    assert state.read_state(site).finalize_started_at is None
    assert (site / "postgres.pg17").is_dir()


# -- refusals of the job's own steps ------------------------------------------


@pytest.mark.parametrize("step", ["cutover", "rollback"])
def test_a_file_where_an_upgrade_directory_belongs_refuses(site, held, step):
    (site / "service/pg17-retained").write_text("not a directory")
    before, record = live(site), state.read_state(site)

    with pytest.raises(IllegalTransition, match="unsafe upgrade path"):
        getattr(job, step)(site)

    assert live(site) == before and state.read_state(site) == record


def test_a_data_directory_inside_the_bundle_tree_refuses(site, held):
    """The tree's renames would carry the data directory with them."""
    nested = site / "pg-bundle/postgres"
    (site / "postgres").rename(nested)
    (site / "postgres.next").rename(nested.with_name("postgres.next"))
    (site / "pg_credentials").write_text(f"PG_DATA={nested}\n")
    row = json.loads(state.state_path(site).read_text())
    row["data_path"] = str(nested)
    state.state_path(site).write_text(json.dumps(row))

    with pytest.raises(IllegalTransition, match="overlapping upgrade directories"):
        job.cutover(site, OK)

    assert (nested / "PG_VERSION").read_text() == "17"


def test_a_directory_that_appears_at_a_rename_target_is_not_replaced(site, held, monkeypatch):
    """POSIX renames over an empty directory, so only the check keeps it."""
    note = state.record_rename
    intruder = site / "postgres.pg17"

    def appears(root, step):
        saved = note(root, step)
        intruder.mkdir()
        return saved

    monkeypatch.setattr(state, "record_rename", appears)
    with pytest.raises(IllegalTransition) as refused:
        job.cutover(site, OK)

    assert "refusing to replace" in str(refused.value.__context__ or refused.value)
    assert list(intruder.iterdir()) == []
    assert (site / "postgres/PG_VERSION").read_text() == "17"


def test_cutover_from_validated_needs_a_verdict(site, held):
    before, record = live(site), state.read_state(site)

    with pytest.raises(IllegalTransition, match="fresh validation verdict"):
        job.cutover(site)

    assert live(site) == before and state.read_state(site) == record


def test_the_service_is_not_started_from_a_phase_that_has_not_admitted(site, held):
    held.release()

    with pytest.raises(IllegalTransition, match="cannot start the upgraded service from validated"):
        job.start_and_verify(site, smoke=lambda major: pytest.fail("not admitted"))


def test_mismatched_retained_major_refuses_deletion(site, held):
    retain(site, held)
    (site / "postgres.pg17/PG_VERSION").write_text("19")
    with pytest.raises(IllegalTransition):
        finalize(site)
    assert state.read_state(site).finalize_started_at is None


@pytest.mark.parametrize(("recorded", "current", "backup", "caller", "reason"), [
    (None, "456", "456", "456", "missing.*smoke"),
    ("789", "456", "456", "456", "smoke.*differs"),
    ("456", "789", "456", "456", "live.*differs"),
    ("456", "456", "789", "789", "backup.*differs"),
    ("456", "456", "456", "789", "caller.*differs"),
    ("456", "456", None, "456", "missing.*backup"),
])
def test_finalize_checks_each_identity(site, held, monkeypatch, recorded, current, backup, caller, reason):
    retain(site, held)
    path = state.state_path(site)
    row = json.loads(path.read_text())
    row["target_system_identifier"] = recorded
    path.write_text(json.dumps(row))
    result = SimpleNamespace(returncode=0, stderr="", stdout=control(current))
    monkeypatch.setattr(source_check, "run_bounded", lambda *a, **kw: result)
    with pytest.raises(IllegalTransition, match=reason):
        finalize(site, caller=caller, system_identifier=backup)
    assert state.read_state(site).finalize_started_at is None
    job.rollback(site, discard_writes=True)


@pytest.mark.parametrize(("out", "err", "code"), [
    (control("456"), "CRC warning: private", 0),
    (control("456"), "", 1),
    (control("456").replace("1905", "1700"), "", 0),
    (control("456") * 2, "", 0),
    (control(""), "", 0),
    (control("456x"), "", 0),
])
def test_finalize_refuses_untrustworthy_control_data(site, held, monkeypatch, out, err, code):
    retain(site, held)
    result = SimpleNamespace(returncode=code, stderr=err, stdout=out)
    monkeypatch.setattr(source_check, "run_bounded", lambda *a, **kw: result)
    with pytest.raises(IllegalTransition, match="control data") as exc:
        finalize(site, caller="456")
    assert "private" not in str(exc.value)
    assert state.read_state(site).finalize_started_at is None
    job.rollback(site, discard_writes=True)


def test_finalize_with_matching_identities_needs_no_caller_id(site, held):
    retain(site, held)
    assert finalize(site).phase is Phase.FINALIZED
    assert not (site / "postgres.pg17").exists()


# -- the job's preconditions ---------------------------------------------------


@pytest.mark.parametrize("admitted", [False, True], ids=["validated", "admitted"])
def test_cutover_and_rollback_need_the_spawn_lock(site, held, admitted):
    if admitted:
        job.cutover(site, OK)
    before, record = live(site), state.read_state(site)
    held.release()

    for call in (lambda: job.cutover(site, OK), lambda: job.rollback(site, discard_writes=True)):
        with pytest.raises(IllegalTransition, match="spawn lock"):
            call()

    assert live(site) == before and state.read_state(site) == record


_RUNNING = [("cutover", "postgres"), ("cutover", "postgres.next"), ("rollback", "postgres.next"),
            ("rollback_admitted", "postgres"), ("rollback_admitted", "postgres.pg17")]


@pytest.mark.parametrize(("step", "data"), _RUNNING, ids=["-".join(case) for case in _RUNNING])
def test_a_running_server_on_any_data_directory_stops_the_job(site, step, data, monkeypatch):
    """A rollback under a live 19 would record ``rolled_back`` while 19 went on serving from ``.next``."""
    if step == "rollback_admitted":
        job.cutover(site, OK)
    record = state.read_state(site)
    with child(site / data) as server:
        _identify_server(monkeypatch, site / data)
        (site / data / "postmaster.pid").write_text(f"{server.pid}\n{site / data}\n")
        before = live(site)
        with pytest.raises(IllegalTransition, match="still running"):
            if step == "cutover":
                job.cutover(site, OK)
            else:
                job.rollback(site, discard_writes=True)

        assert live(site) == before and state.read_state(site) == record


def test_a_stale_postmaster_pid_does_not_stop_the_job(site, tmp_path):
    """The pid a dead server left is another process's by now, working somewhere else."""
    with child(tmp_path) as stranger:
        (site / "postgres/postmaster.pid").write_text(f"{stranger.pid}\n")

        if sys.platform == "win32":
            before = live(site)
            with pytest.raises(state.MigrationStateError, match="cannot verify process"):
                job.cutover(site, OK)
            assert stranger.poll() is None and live(site) == before
        else:
            assert job.cutover(site, OK).phase is Phase.ADMITTED
            return
    assert job.cutover(site, OK).phase is Phase.ADMITTED


def test_finalize_reads_the_live_cluster_and_deletes_under_the_spawn_lock(site, held, monkeypatch):
    retain(site, held)
    held.release()
    path = site / spawn_lock_filename("storage_service")
    seen = []
    remove, probe = job.rmtree, source_check.run_bounded

    def delete(target):
        seen.append(("delete", spawn_lock_held_here(path)))
        remove(target)

    def identify(argv, **kwargs):
        seen.append(("identify", spawn_lock_held_here(path)))
        return probe(argv, **kwargs)

    monkeypatch.setattr(job, "rmtree", delete)
    monkeypatch.setattr(source_check, "run_bounded", identify)

    assert finalize(site).phase is Phase.FINALIZED

    assert seen == [("identify", True)] + [("delete", True)] * 3
    with job_lock(site):
        pass


def test_finalize_refuses_an_upgrade_that_moved_during_the_restore_check(site, held):
    """The restore check holds no lock. A cluster admitted again meanwhile is newer than the backup it verified."""
    retain(site, held)

    def verify(archive):
        admitted = state.read_state(site).admitted_at
        path = state.state_path(site)
        row = json.loads(path.read_text())
        row["phase_times"]["admitted"] = admitted + 2
        path.write_text(json.dumps(row))
        return SimpleNamespace(major=19, system_identifier="456", created_at=admitted + 1)

    with pytest.raises(IllegalTransition, match="changed during backup verification"):
        job.finalize(site, archive=site / "backup", verify_backup=verify)

    assert state.read_state(site).finalize_started_at is None
    assert (site / "postgres.pg17").is_dir()


@pytest.mark.parametrize("resumed", [False, True], ids=["first_run", "resumed"])
def test_finalize_refuses_to_delete_the_retained_data_under_a_running_server(site, held, monkeypatch, resumed):
    retain(site, held)
    if resumed:
        def stop(path):
            raise Crash

        with monkeypatch.context() as m, pytest.raises(Crash):
            m.setattr(job, "rmtree", stop)
            finalize(site)
    record = state.read_state(site)
    data = site / "postgres.pg17"
    with child(data) as server:
        _identify_server(monkeypatch, data)
        (data / "postmaster.pid").write_text(f"{server.pid}\n{data}\n")

        with pytest.raises(IllegalTransition, match="still running"):
            finalize(site)

        assert data.is_dir() and (site / "pg-bundle.pg17").is_dir()
        assert state.read_state(site) == record


def test_finalize_refuses_while_another_holds_the_spawn_lock(site, held):
    retain(site, held)
    held.release()
    others: list = []
    other = threading.Thread(target=lambda: others.append(job_lock(site)))
    other.start()
    other.join()
    try:
        with pytest.raises(SpawnLockBusyError):
            finalize(site)
    finally:
        others[0].release()

    assert state.read_state(site).finalize_started_at is None
    assert (site / "postgres.pg17").is_dir()
