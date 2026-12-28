# SPDX-License-Identifier: AGPL-3.0-or-later
"""The programs the 17 to 19 job runs, with their exact arguments and environment, and what
:class:`nexus.db.pg_upgrade.local_steps.LocalSteps` refuses (nexus-3rc7t.15).

The real runner calls a recorder at the process boundary. No PostgreSQL is here.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus._winsec import owner_only_problem
from nexus.daemon import binary_lifecycle, storage_service_daemon
from nexus.daemon.service_registry import ServiceRegistry
from nexus.db import pg_provision
from nexus.db.pg_upgrade import local_steps, runner, start_fence, validate
from nexus.db.pg_upgrade.local_steps import LocalSteps, settings_not_carried
from nexus.db.pg_upgrade.runner import ProgramFailed
from tests._module_seam import setattr_in

SUFFIX = ".exe" if sys.platform == "win32" else ""

PASSWORD = "s3cret-superuser-pw"  # noqa: S105 - a test value
PORT = 55432
USER = pg_provision.bootstrap_superuser()
CONTROL = "Database system identifier:           123\nData page checksum version:           {checksums}\n"


class Programs:
    """Every program spawned: its argv, environment, password file, and the job's process record while it ran.
    ``answer(argv)`` gives ``(exit code, output)``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[SimpleNamespace] = []
        self.answer: Callable[[list[str]], tuple[int, str]] = lambda argv: (0, "")

    def named(self, name: str) -> list[SimpleNamespace]:
        return [call for call in self.calls if Path(call.argv[0]).stem == name]

    def spawn(self, argv: Sequence[str], *, env: dict[str, str], **_kwargs: object) -> "_Process":
        argv = list(argv)
        call = SimpleNamespace(argv=argv, env=env, pwfile=None, pwfile_problem=None, recorded=None)
        for arg in argv:
            if arg.startswith("--pwfile="):
                pwfile = Path(arg.partition("=")[2])
                call.pwfile = (pwfile, pwfile.read_text(encoding="utf-8"))
                call.pwfile_problem = owner_only_problem(pwfile, pwfile.stat().st_mode)
        self.calls.append(call)
        code, output = self.answer(argv)
        return _Process(self, call, code, output)


class _Process:
    pid = 4242

    def __init__(self, programs: Programs, call: SimpleNamespace, code: int, output: str) -> None:
        self.programs, self.call, self.code = programs, call, code
        self.stdout = [f"{line}\n".encode() for line in output.splitlines()]

    def wait(self, timeout: float | None = None) -> int:
        path = start_fence.job_processes_path(self.programs.root)
        self.call.recorded = json.loads(path.read_text()) if path.exists() else None
        return self.code

    def poll(self) -> int:
        return self.code


def _tree(root: Path, digest: str) -> None:
    bin_dir = root / "bundle" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("initdb", "pg_ctl", "psql", "createdb", "pg_upgrade", "vacuumdb", "pg_controldata"):
        (bin_dir / (name + SUFFIX)).write_text("")
    (root / ".nx_bundle_extracted").write_text(f"sha256={digest}\n")


@pytest.fixture
def root(tmp_path) -> Path:
    (tmp_path / "postgres").mkdir()
    (tmp_path / "postgres/PG_VERSION").write_text("17\n")
    (tmp_path / "pg_credentials").write_text(
        f"PG_DATA={tmp_path / 'postgres'}\nPG_PORT={PORT}\n{pg_provision.SUPERUSER_PASS_KEY}={PASSWORD}\n"
    )
    _tree(tmp_path / "pg-bundle", "a" * 64)
    _tree(tmp_path / "pg-bundle.next", "b" * 64)
    return tmp_path


@pytest.fixture
def programs(root, monkeypatch) -> Programs:
    recorder = Programs(root)
    ports = iter([PORT, 41111, 41111, 42222])
    monkeypatch.setattr(pg_provision, "_find_free_port", lambda: next(ports))
    monkeypatch.setattr(runner, "spawn_program", lambda argv, **kw: (recorder.spawn(argv, **kw), None))
    monkeypatch.delenv("PGPASSWORD", raising=False)
    monkeypatch.setenv("PGHOSTADDR", "10.0.0.1")
    return recorder


@pytest.fixture
def steps(root) -> LocalSteps:
    return LocalSteps(root, lambda _line: None)


def old_bin(root: Path) -> Path:
    return root / "pg-bundle/bundle/bin"


def new_bin(root: Path) -> Path:
    return root / "pg-bundle.next/bundle/bin"


def upgrade_argv(root: Path, target: Path, *extra: str) -> list[str]:
    if SUFFIX:
        old_port = PORT if "-p" in extra else 41111
        extra = ("-p", str(old_port), "-P", "42222", extra[-1])
    return [
        str(new_bin(root) / f"pg_upgrade{SUFFIX}"), "-b", str(old_bin(root)), "-B", str(new_bin(root)),
        "-d", str(root / "postgres"), "-D", str(target), "-U", USER, "-j", str(min(4, os.cpu_count() or 1)), *extra,
    ]


def assert_password_only_in_the_child_env(call: SimpleNamespace) -> None:
    assert call.env["PGPASSWORD"] == PASSWORD
    expected = {"PGPASSWORD": PASSWORD}
    if Path(call.argv[0]).name == "pg_upgrade.exe":
        expected["PGHOSTADDR"] = "127.0.0.1"
    assert {k: v for k, v in call.env.items() if k.startswith("PG")} == expected
    assert not any(PASSWORD in arg for arg in call.argv)
    assert "PGPASSWORD" not in os.environ


# -- pg_upgrade ------------------------------------------------------------------


@pytest.mark.parametrize("check, mode", [(True, "--check"), (False, "--copy")])
def test_pg_upgrade_copies_and_never_links_or_swaps(root, steps, programs, check, mode):
    target = root / "postgres.next"
    target.mkdir()

    steps.pg_upgrade(target, check=check)

    (call,) = programs.calls
    assert call.argv == upgrade_argv(root, target, mode)
    assert not {"--link", "--swap", "--clone", "--copy-file-range", "-k"} & set(call.argv)
    assert_password_only_in_the_child_env(call)
    assert [row["pid"] for row in call.recorded] == [4242]  # a killed job's next command finds it
    assert not start_fence.job_processes_path(root).exists()


def test_the_live_check_only_checks_a_temporary_target(root, steps, programs, monkeypatch):
    sockets: list[tuple[str, str, int]] = []

    @contextlib.contextmanager
    def bridge(path: Path, host: str, port: int) -> Iterator[None]:
        sockets.append((str(path), host, port))
        yield

    monkeypatch.setattr(local_steps, "unix_socket_to_tcp", bridge)
    programs.answer = lambda argv: (0, CONTROL.format(checksums=1) if Path(argv[0]).stem == "pg_controldata" else "")

    ports = iter([PORT, 42222])
    monkeypatch.setattr(pg_provision, "_find_free_port", lambda: next(ports))
    steps.live_check()

    (call,) = programs.named("pg_upgrade")
    target = Path(call.argv[call.argv.index("-D") + 1])
    assert call.argv == upgrade_argv(root, target, "-p", str(PORT), "--check")
    assert target.parent.parent == steps.job_dir and not target.parent.exists()
    assert sockets == ([] if SUFFIX else [(f"/tmp/.s.PGSQL.{PORT}", "127.0.0.1", PORT)])
    assert_password_only_in_the_child_env(call)


# -- initdb ------------------------------------------------------------------------


@pytest.mark.parametrize("source, flag, other", [
    ("1", "--data-checksums", "--no-data-checksums"), ("0", "--no-data-checksums", "--data-checksums"),
])
def test_initdb_takes_the_sources_checksum_setting(root, steps, programs, source, flag, other):
    target = root / "postgres.next"
    programs.answer = lambda argv: (0, CONTROL.format(checksums=source) if Path(argv[0]).stem == "pg_controldata" else "")

    steps.init_target(target)

    (call,) = programs.named("initdb")
    assert flag in call.argv and other not in call.argv and "--auth=scram-sha-256" in call.argv
    assert call.argv[0] == str(new_bin(root) / f"initdb{SUFFIX}") and str(target) in call.argv
    assert call.argv[call.argv.index("--username") + 1] == USER
    pwfile, content = call.pwfile
    assert (pwfile.parent, content, call.pwfile_problem) == (steps.job_dir, f"{PASSWORD}\n", None)
    assert not pwfile.exists()
    assert "PGPASSWORD" not in call.env and not any(PASSWORD in arg for arg in call.argv)
    assert [row["pid"] for row in call.recorded] == [4242]


def test_a_failed_initdb_leaves_no_password_file(root, steps, programs):
    programs.answer = lambda argv: (
        (0, CONTROL.format(checksums=1)) if Path(argv[0]).stem == "pg_controldata" else (1, "initdb: broke")
    )

    with pytest.raises(ProgramFailed, match=r"initdb(?:\.exe)? exited 1"):
        steps.init_target(root / "postgres.next")

    assert not list(steps.job_dir.glob(".pg_pwfile_*"))
    assert not start_fence.job_processes_path(root).exists()


def test_the_sweep_removes_a_killed_checks_target_and_password_files(root, steps, monkeypatch):
    stopped: list[Path] = []
    monkeypatch.setattr(LocalSteps, "stop_server", lambda self, data, tree: stopped.append(data))
    (steps.job_dir / "check-abc/data").mkdir(parents=True)
    (steps.job_dir / ".pg_pwfile_x").write_text(PASSWORD)
    (steps.job_dir / "pg_upgrade-check.log").write_text("kept")

    steps.sweep_leftovers()

    assert stopped == [steps.job_dir / "check-abc/data"]
    assert sorted(path.name for path in steps.job_dir.iterdir()) == ["pg_upgrade-check.log"]


# -- after the copy ------------------------------------------------------------------


@pytest.fixture
def private(monkeypatch) -> SimpleNamespace:
    """A private server and its queries: ``nexus`` has vector 0.8.7 where 0.8.8 ships; ``postgres`` has none."""
    seen = SimpleNamespace(avoid=None, executed=[], installed="0.8.7", updates=True)

    @contextlib.contextmanager
    def server(_bins, _data, _workdir, *, avoid_ports):
        seen.avoid = avoid_ports
        yield SimpleNamespace(port=6000)

    class Queries:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def rows(self, database: str, sql: str) -> list[dict[str, str]]:
            if sql == local_steps._DATABASES_SQL:  # noqa: SLF001
                return [{"datname": "nexus"}, {"datname": "postgres"}]
            return [{"installed": seen.installed, "shipped": "0.8.8"}] if database == "nexus" else []

        def execute(self, database: str, sql: str) -> None:
            seen.executed.append((database, sql))
            if seen.updates:
                seen.installed = "0.8.8"

    monkeypatch.setattr(local_steps, "PrivateServer", server)
    monkeypatch.setattr(local_steps, "PsqlRunner", Queries)
    return seen


def test_the_copy_gets_its_extension_updates_and_statistics(root, steps, programs, private):
    steps.job_dir.mkdir(parents=True)
    (steps.job_dir / "update_extensions.sql").write_text("ALTER EXTENSION pg_background UPDATE;\n")
    analyzing: list[int] = []

    steps.finish_target(root / "postgres.next", analyzing=lambda: analyzing.append(len(programs.named("vacuumdb"))))

    assert private.avoid == {PORT}
    assert private.executed == [("nexus", "ALTER EXTENSION vector UPDATE")]
    connect = ["-h", "127.0.0.1", "-p", "6000", "-U", USER]
    (script,) = programs.named("psql")
    assert script.argv == [
        str(new_bin(root) / f"psql{SUFFIX}"), "-X", "-w", "-v", "ON_ERROR_STOP=1", *connect, "-d", "postgres", "-f",
        str(steps.job_dir / "update_extensions.sql"),
    ]
    vacuumdb = [str(new_bin(root) / f"vacuumdb{SUFFIX}"), "-w", *connect, "--all"]
    assert [call.argv for call in programs.named("vacuumdb")] == [
        [*vacuumdb, "--analyze-in-stages", "--missing-stats-only"], [*vacuumdb, "--analyze-only"],
    ]
    assert analyzing == [0]
    for call in programs.calls:
        assert_password_only_in_the_child_env(call)
        assert [row["pid"] for row in call.recorded] == [4242]


def test_vacuumdb_output_reaches_the_caller_as_it_runs(root, programs, private):
    said: list[str] = []
    steps = LocalSteps(root, said.append)
    steps.job_dir.mkdir(parents=True)
    programs.answer = lambda argv: (0, "Generating minimal optimizer statistics" if "vacuumdb" in argv[0] else "")

    steps.finish_target(root / "postgres.next")

    assert "Generating minimal optimizer statistics" in said


@pytest.mark.parametrize("complaint, falls_back", [
    ("vacuumdb: unrecognized option `--missing-stats-only'", True), ("vacuumdb: connection refused", False),
])
def test_an_older_vacuumdb_analyzes_without_the_missing_stats_option(
    root, steps, programs, private, complaint, falls_back,
):
    programs.answer = lambda argv: (1, complaint) if "--missing-stats-only" in argv else (0, "")

    if not falls_back:
        with pytest.raises(ProgramFailed, match="connection refused"):
            steps.finish_target(root / "postgres.next")
        assert len(programs.named("vacuumdb")) == 1
        return
    steps.finish_target(root / "postgres.next")

    assert [call.argv[-2:] for call in programs.named("vacuumdb")][1:] == [
        ["--all", "--analyze-in-stages"], ["--all", "--analyze-only"],
    ]


def test_a_vector_extension_that_does_not_update_refuses(root, steps, programs, private):
    private.updates = False

    with pytest.raises(ProgramFailed, match="is 0.8.7 after the update, not 0.8.8"):
        steps.finish_target(root / "postgres.next")

    assert not programs.named("vacuumdb")


def test_the_repaired_indexes_are_read_back_from_the_validation_record(root, steps, monkeypatch):
    verdict = validate.ValidationVerdict(repaired=(validate.Repair("nexus", "public.chunks_pkey", "torn"),))
    monkeypatch.setattr(validate, "validate_target", lambda *_args, **_kwargs: verdict)

    assert steps.repaired_indexes() == ()
    steps.validate(root / "postgres.next", None)  # type: ignore[arg-type]

    assert LocalSteps(root, lambda _line: None).repaired_indexes() == (("nexus", "public.chunks_pkey"),)
    (steps.job_dir / "validation.json").write_text("{")
    assert steps.repaired_indexes() == ()


def test_the_poor_source_indexes_are_read_back_from_the_validation_record(root, steps, monkeypatch):
    def probe(index: str, baseline: float | None) -> validate.Probe:
        return validate.Probe("nexus", index, index, rows=100, queries=10, recall=0.95, baseline=baseline)

    verdict = validate.ValidationVerdict(probes=(probe("a", 0.61), probe("b", 0.95), probe("c", None)))
    monkeypatch.setattr(validate, "validate_target", lambda *_args, **_kwargs: verdict)

    assert steps.low_recall_indexes() == ()
    steps.validate(root / "postgres.next", None)  # type: ignore[arg-type]

    assert LocalSteps(root, lambda _line: None).low_recall_indexes() == (("nexus", "a", 0.61),)


def test_the_source_manifest_is_private_and_can_be_removed(root, steps, monkeypatch):
    monkeypatch.setattr(validate, "take_manifest", lambda _runner: SimpleNamespace(to_dict=lambda: {"rows": 1}))

    steps.take_manifest()

    path = steps.job_dir / "source-manifest.json"
    assert owner_only_problem(path, path.stat().st_mode) is None
    steps.remove_source_manifest()
    assert not path.exists()
    steps.remove_source_manifest()  # already gone


# -- what is not carried over --------------------------------------------------------


def test_include_directives_and_host_rules_the_copy_lacks_are_listed(root, steps):
    source, target = root / "postgres", root / "postgres.next"
    target.mkdir()
    (source / "postgresql.conf").write_text("include_dir = 'conf.d'\n")
    (target / "postgresql.conf").write_text("include_dir = 'conf.d'\n")
    (source / "pg_hba.conf").write_text(
        "# TYPE  DATABASE  USER  ADDRESS  METHOD\n"
        "host    all   all   127.0.0.1/32   scram-sha-256\n"
        "host    all   all   10.0.0.0/8     md5   # the office\n"
    )
    (target / "pg_hba.conf").write_text("host all all 127.0.0.1/32 scram-sha-256\n")

    listed = steps.conf_not_carried(target)

    assert listed == [
        "postgresql.conf: include_dir = 'conf.d' (the files it names are not read or carried over)",
        "pg_hba.conf: host    all   all   10.0.0.0/8     md5   # the office",
    ]
    written = steps.job_dir / "settings-not-carried.txt"
    assert written.read_text() == "".join(f"{line}\n" for line in listed)
    assert owner_only_problem(written, written.stat().st_mode) is None

    (source / "postgresql.conf").write_text("")
    (source / "pg_hba.conf").write_text("")
    assert steps.conf_not_carried(target) == [] and not written.exists()


def test_a_cluster_without_host_rules_lists_none(tmp_path):
    assert settings_not_carried(tmp_path, tmp_path) == []


# -- refusals ---------------------------------------------------------------------


def test_credentials_without_a_data_directory_refuse(root, steps):
    (root / "pg_credentials").write_text(f"PG_PORT={PORT}\n")

    with pytest.raises(ProgramFailed, match="records no PG_DATA"):
        steps.data()


@pytest.fixture
def source(root, steps, programs, monkeypatch) -> list[str]:
    """What the running server says its data directory is."""
    served = [str(root / "postgres")]
    monkeypatch.setattr(LocalSteps, "_source_query", lambda self: lambda _sql: served)
    monkeypatch.setattr(local_steps.source_check, "source_vector_version", lambda _query: "0.8.7")
    programs.answer = lambda argv: (0, CONTROL.format(checksums=0))
    return served


def test_the_source_facts_are_the_running_clusters(steps, source):
    facts = steps.source_facts()

    # the marker's own text, newline and all; state.begin reduces it to the bare digest
    assert (facts.system_identifier, facts.data_checksums, facts.tree_digest) == ("123", False, f"sha256={'a' * 64}\n")


def test_a_server_that_serves_another_directory_refuses(root, steps, source):
    source[0] = str(root / "elsewhere")

    with pytest.raises(ProgramFailed, match="elsewhere"):
        steps.source_facts()


def test_a_17_tree_without_an_archive_digest_refuses(root, steps, source):
    (root / "pg-bundle/.nx_bundle_extracted").write_text("nexus-pg.txz 10 20\n")

    with pytest.raises(ProgramFailed, match="records no archive digest"):
        steps.source_facts()


def test_a_server_that_will_not_stop_is_reported(root, steps, monkeypatch):
    modes: list[str] = []
    monkeypatch.setattr(start_fence, "live_server", lambda _data: 77)
    monkeypatch.setattr(pg_provision, "_run", lambda argv, **_kwargs: modes.append(argv[argv.index("-m") + 1]))

    with pytest.raises(ProgramFailed, match="could not stop"):
        steps.stop_server(root / "postgres", root / "pg-bundle")

    assert modes == ["fast", "immediate"]


def test_a_stopped_server_is_left_alone(root, steps, monkeypatch):
    monkeypatch.setattr(pg_provision, "_run", lambda *_args, **_kwargs: pytest.fail("pg_ctl ran"))

    steps.stop_server(root / "postgres", root / "pg-bundle")


def test_a_service_that_survives_its_stop_is_reported(steps, monkeypatch):
    monkeypatch.setattr(
        storage_service_daemon, "stop_storage_service",
        lambda **_kwargs: SimpleNamespace(pids=(7,), refused=(), stubborn=(7,), unsignalled=()),
    )

    with pytest.raises(ProgramFailed, match="7"):
        steps.stop_service()


@pytest.fixture
def engine(monkeypatch) -> SimpleNamespace:
    """The engine installed and running here: by default none runs and the receipt names the pinned tag."""
    found = SimpleNamespace(running=None, installed="engine-service-v1.0.4")
    monkeypatch.delenv("NEXUS_SERVICE_JAR", raising=False)
    monkeypatch.delenv("NEXUS_SERVICE_BIN", raising=False)
    monkeypatch.setattr(local_steps.binary_install, "resolve_service_tag", lambda: "engine-service-v1.0.4")
    monkeypatch.setattr(
        ServiceRegistry, "discover",
        lambda self, _scope: None if found.running is None else SimpleNamespace(endpoint={"port": 1}),
    )
    monkeypatch.setattr(binary_lifecycle, "fetch_service_version", lambda _host, _port: {"release_version": found.running})
    monkeypatch.setattr(binary_lifecycle, "read_installed_provenance", lambda _root: {"tag": found.installed})
    return found


@pytest.mark.parametrize("running, installed, refusal", [
    (None, "engine-service-v1.0.4", None),
    ("1.0.4", "engine-service-v1.0.4", None),
    ("1.0.2", "engine-service-v1.0.4", "running engine reports version 1.0.2"),
    (None, "engine-service-v1.0.2", "installed engine is engine-service-v1.0.2"),
])
def test_an_engine_that_is_not_the_pinned_one_refuses(steps, engine, running, installed, refusal):
    engine.running, engine.installed = running, installed

    found = steps.engine_version_refusal()

    if refusal is None:
        assert found is None
    else:
        assert refusal in found and "1.0.4" in found


def test_a_named_engine_build_is_not_held_to_the_receipt(steps, engine, monkeypatch):
    engine.installed = "engine-service-v1.0.2"
    monkeypatch.setenv("NEXUS_SERVICE_JAR", "/somewhere/engine.jar")

    assert steps.engine_version_refusal() is None


def test_live_check_keeps_the_cluster_if_the_server_did_not_stop(steps, programs, monkeypatch):
    programs.answer = lambda argv: (0, CONTROL.format(checksums=1))
    monkeypatch.setattr(local_steps, "unix_socket_to_tcp", lambda *_args: contextlib.nullcontext())

    def failed_stop(data, tree):
        raise ProgramFailed("still running")

    monkeypatch.setattr(steps, "stop_server", failed_stop)
    with pytest.raises(ProgramFailed, match="still running"):
        steps.live_check()
    (target,) = steps.job_dir.glob("check-*/data")
    assert target.is_dir()


@pytest.mark.parametrize("live", [True, False])
def test_windows_upgrade_uses_the_bootstrap_role_and_separate_tcp_ports(root, steps, programs, monkeypatch, live):
    setattr_in(monkeypatch, local_steps, "sys.platform", "win32")
    monkeypatch.setattr(runner, "WINDOWS", True)
    sid = "S-1-5-21-4321"
    monkeypatch.setattr(pg_provision, "_on_windows", lambda platform=None: True)
    monkeypatch.setattr("nexus.daemon.service_registry.service_identity", lambda **kw: sid)
    monkeypatch.setattr(local_steps, "unix_socket_to_tcp", lambda *_: pytest.fail("attempted Unix socket"))
    programs.answer = lambda argv: (0, CONTROL.format(checksums=1))
    if live:
        steps.live_check()
    else:
        steps.pg_upgrade(root / "postgres.next", check=False)
    (call,) = programs.named("pg_upgrade")
    assert_password_only_in_the_child_env(call)
    assert call.argv[0] == str(new_bin(root) / "pg_upgrade.exe")
    assert call.argv[call.argv.index("-U") + 1] == pg_provision.windows_superuser_name(sid)
    assert call.argv[call.argv.index("-p") + 1] == str(PORT if live else 41111)
    assert call.argv[call.argv.index("-P") + 1] == str(41111 if live else 42222)
    if live:
        (initdb,) = programs.named("initdb")
        assert initdb.argv[initdb.argv.index("--username") + 1] == pg_provision.windows_superuser_name(sid)
        assert programs.named("pg_controldata")[0].argv[0] == str(old_bin(root) / "pg_controldata.exe")
