# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-3rc7t.16: the reverted pair earns readmission on the private socket."""

from __future__ import annotations

import shlex
import signal
import stat
import sys
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from nexus.db import pg_bundle, pg_provision
from nexus.db.pg_upgrade import source_check
from nexus.db.pg_upgrade.state import MigrationState, Phase

_SYSTEM_ID = "7412345678901234567"
_DIGEST = "a" * 64
_PRIVATE = "should-never-appear-in-the-error"


@dataclass
class PgProcesses:
    """A fake at the executable boundary for the exceptional process outcomes."""

    record: MigrationState
    return_row: str = "nexus|17|on|f|0.8.7\n"
    password: str = _PRIVATE
    control_version: str = "1700"
    system_identifier: str = _SYSTEM_ID
    checksums: str = "1"
    control_error: str = ""
    query_fails: bool = False
    start_fails: bool = False
    fast_stop_fails: bool = False
    immediate_stop_fails: bool = False
    running: bool = False
    actions: list[str] = field(default_factory=list)
    socket: Path | None = None
    windows: bool = sys.platform == "win32"
    port: str = ""
    interrupt_at: str = ""

    def __call__(
        self, argv: list[str], *, env: dict[str, str], **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        exe = Path(argv[0])
        assert exe.parent == pg_bundle.bundle_bin_dir(self.record.tree_path)

        assert exe.suffix == (".exe" if self.windows else "")
        if exe.stem == "pg_controldata":
            self.actions.append("control")
            assert env["LC_ALL"] == "C"
            assert str(self.record.data_path) in argv
            report = (
                f"pg_control version number: {self.control_version}\n"
                f"Database system identifier: {self.system_identifier}\n"
                f"Data page checksum version: {self.checksums}\n"
            )
            return subprocess.CompletedProcess(argv, 0, report, self.control_error)
        if exe.stem == "psql":
            self.actions.append("query")
            assert self.running
            assert self.password not in argv
            assert env["PGPASSWORD"] == self.password
            assert env["PGREQUIREAUTH"] == "scram-sha-256"
            assert "PGHOSTADDR" not in env
            assert "PGSERVICE" not in env
            assert argv[argv.index("-h") + 1] == ("127.0.0.1" if self.windows else str(self.socket))
            assert argv[argv.index("-p") + 1] == self.port
            assert "nexus_admin" in argv
            assert "nexus" in argv
            assert any("SELECT" in part for part in argv)
            return subprocess.CompletedProcess(argv, int(self.query_fails), self.return_row, _PRIVATE)

        assert exe.stem == "pg_ctl"
        action = argv[-1]
        if action == self.interrupt_at:
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        if action == "start":
            self.actions.append(action)
            self.running = True
            options = shlex.split(argv[argv.index("-o") + 1])
            assert "default_transaction_read_only=on" in options
            self.port = options[options.index("-p") + 1]
            hba_option = next(arg for arg in options if arg.startswith("hba_file="))
            hba = Path(hba_option.split("=", 1)[1])
            self.socket = hba.parent
            if self.windows:
                assert self.port not in {"6432", "5432"}
                assert "listen_addresses=127.0.0.1" in options and "unix_socket_directories=" in options
                assert hba.read_text().strip() == "host nexus all 127.0.0.1/32 scram-sha-256"
                assert "data_directory=" + self.record.data_path.as_posix() in options
            else:
                assert "listen_addresses=" in options and f"unix_socket_directories={self.socket}" in options
                assert stat.S_IMODE(self.socket.stat().st_mode) == 0o700
                assert hba.read_text().strip() == "local nexus all scram-sha-256"
            return subprocess.CompletedProcess(argv, int(self.start_fails), "", _PRIVATE)
        if action == "stop":
            mode = argv[argv.index("-m") + 1]
            self.actions.append(mode)
            failed = self.fast_stop_fails if mode == "fast" else self.immediate_stop_fails
            self.running = failed
            return subprocess.CompletedProcess(argv, int(failed), "", _PRIVATE)
        assert action == "status"
        return subprocess.CompletedProcess(argv, 0 if self.running else 3, "", "")


@pytest.fixture
def processes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PgProcesses:
    data = tmp_path / "data dir"
    data.mkdir()
    (data / "PG_VERSION").write_text("17\n", encoding="ascii")
    tree = tmp_path / "bundle"
    bin_dir = pg_bundle.bundle_bin_dir(tree)
    bin_dir.mkdir(parents=True)
    (tree / ".nx_bundle_extracted").write_text(f"sha256={_DIGEST}\n", encoding="ascii")
    for name in ("initdb", "createdb", "pg_ctl", "pg_controldata", "postgres", "psql"):
        binary = bin_dir / (name + (".exe" if sys.platform == "win32" else ""))
        binary.touch(mode=0o700)
    (tmp_path / "pg_credentials").write_text(
        f"NX_DB_ADMIN_USER=nexus_admin\nNX_DB_ADMIN_PASS={_PRIVATE}\nPG_PORT=6432\n",
        encoding="ascii",
    )
    record = MigrationState(
        Phase.ROLLING_BACK, _SYSTEM_ID, 17, 19, _DIGEST, data, tree, True, source_vector_version="0.8.7",
    )
    fake = PgProcesses(record)
    monkeypatch.setattr(source_check, "run_bounded", fake)
    monkeypatch.setattr(source_check, "windows_start", fake)
    monkeypatch.setattr(source_check, "_bundle_major", lambda _bin_dir: 17)
    monkeypatch.setenv("PGHOSTADDR", "203.0.113.2")
    monkeypatch.setenv("PGSERVICE", "some-other-cluster")
    return fake


def test_windows_probe_avoids_live_port_and_stops(tmp_path, processes, monkeypatch):
    processes.windows = True
    bins = pg_provision.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(processes.record.tree_path), platform="win32")
    monkeypatch.setattr(source_check, "_verify_bundle", lambda _record: bins)
    ports = iter([6432, 41441])
    monkeypatch.setattr(pg_provision, "_find_free_port", lambda: next(ports))
    source_check.verify_source(tmp_path, processes.record)
    assert processes.actions == ["control", "start", "query", "fast"]
    assert processes.port == "41441"
    assert not processes.running and not processes.socket.exists()


def test_verify_source_reconnects_over_private_socket_and_stops(tmp_path: Path, processes: PgProcesses) -> None:
    source_check.verify_source(tmp_path, processes.record)

    assert processes.actions == ["control", "start", "query", "fast"]
    assert not processes.running
    assert processes.socket is not None and not processes.socket.exists()


@pytest.mark.parametrize(
    ("attribute", "value", "message"),
    [
        ("control_version", "1800", "control file version"),
        ("system_identifier", "7412345678901234568", "system identifier"),
        ("checksums", "0", "data checksums"),
        ("control_error", _PRIVATE, "control data"),
    ],
)
def test_offline_mismatch_refuses_before_start(
    tmp_path: Path, processes: PgProcesses, attribute: str, value: str, message: str,
) -> None:
    setattr(processes, attribute, value)
    with pytest.raises(source_check.SourceVerificationError, match=message) as exc:
        source_check.verify_source(tmp_path, processes.record)

    assert processes.actions == ["control"]
    assert _PRIVATE not in str(exc.value)


def test_wrong_tree_digest_refuses_before_running_bundle(tmp_path: Path, processes: PgProcesses) -> None:
    with pytest.raises(source_check.SourceVerificationError, match="bundle digest"):
        source_check.verify_source(tmp_path, replace(processes.record, source_tree_digest="c" * 64))

    assert processes.actions == []


def test_an_already_running_cluster_is_neither_probed_nor_stopped(tmp_path: Path, processes: PgProcesses) -> None:
    processes.running = True

    with pytest.raises(source_check.SourceVerificationError, match="already running"):
        source_check.verify_source(tmp_path, processes.record)

    assert "start" not in processes.actions and "fast" not in processes.actions
    assert processes.running


@pytest.mark.parametrize(
    ("attribute", "expect_actions", "message"),
    [
        ("query_fails", ["control", "start", "query", "fast"], "authenticated PostgreSQL query"),
        ("start_fails", ["control", "start", "fast"], "start the private PostgreSQL"),
    ],
)
def test_probe_failure_stops_and_discards_private_output(
    tmp_path: Path, processes: PgProcesses, attribute: str, expect_actions: list[str], message: str,
) -> None:
    setattr(processes, attribute, True)

    with pytest.raises(source_check.SourceVerificationError, match=message) as exc:
        source_check.verify_source(tmp_path, processes.record)

    assert _PRIVATE not in str(exc.value)
    assert processes.actions == expect_actions
    assert not processes.running
    assert processes.socket is not None and not processes.socket.exists()


def test_wrong_live_server_refuses_and_stops(tmp_path: Path, processes: PgProcesses) -> None:
    processes.return_row = "nexus|19|on|f|0.8.7\n"

    with pytest.raises(source_check.SourceVerificationError, match="private PostgreSQL query returned"):
        source_check.verify_source(tmp_path, processes.record)

    assert processes.actions == ["control", "start", "query", "fast"]
    assert not processes.running


@pytest.mark.parametrize(
    ("recorded", "found"),
    [("0.8.7", "0.8.2"), ("0.8.7", ""), ("", "0.8.7"), ("", "")],
    ids=["another-version", "no-extension", "not-recorded", "neither"],
)
def test_a_restored_cluster_with_another_vector_version_refuses_and_stops(
    tmp_path: Path, processes: PgProcesses, recorded: str, found: str,
) -> None:
    processes.return_row = f"nexus|17|on|f|{found}\n"

    with pytest.raises(source_check.SourceVerificationError, match="vector extension version"):
        source_check.verify_source(tmp_path, replace(processes.record, source_vector_version=recorded))

    assert processes.actions == ["control", "start", "query", "fast"]
    assert not processes.running


def test_the_version_recorded_at_begin_is_the_one_the_cluster_reports() -> None:
    asked: list[str] = []

    def query(sql: str) -> list[str]:
        asked.append(sql)
        return ["0.8.7"]

    assert source_check.source_vector_version(query) == "0.8.7"
    assert "pg_extension" in asked[0] and "'vector'" in asked[0]


@pytest.mark.parametrize("rows", [[], [""], ["0.8.7", "0.8.2"]], ids=["none", "blank", "two"])
def test_a_cluster_that_reports_no_single_vector_version_is_not_recorded(rows: list[str]) -> None:
    with pytest.raises(source_check.SourceVerificationError, match="vector extension version"):
        source_check.source_vector_version(lambda _sql: rows)


def test_failed_shutdown_never_counts_as_verified(tmp_path: Path, processes: PgProcesses) -> None:
    processes.fast_stop_fails = processes.immediate_stop_fails = True

    with pytest.raises(source_check.SourceVerificationError, match="stop the private PostgreSQL"):
        source_check.verify_source(tmp_path, processes.record)

    assert processes.actions == ["control", "start", "query", "fast", "immediate"]


@pytest.mark.parametrize("moment", ["start", "stop"])
def test_windows_probe_defers_ctrl_c_until_stopped(tmp_path, processes, monkeypatch, moment):
    processes.windows = True
    processes.interrupt_at = moment
    bins = pg_provision.PgBinaries.from_dir(pg_bundle.bundle_bin_dir(processes.record.tree_path), platform="win32")
    monkeypatch.setattr(source_check, "_verify_bundle", lambda _record: bins)
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            source_check.verify_source(tmp_path, processes.record)
        assert processes.actions == ["control", "start", *(["query"] if moment == "stop" else []), "fast"]
        assert not processes.running and not processes.socket.exists()
    finally:
        signal.signal(signal.SIGINT, previous)


def test_verify_stopped_source_does_not_start_a_probe(processes):
    source_check.verify_stopped_source(processes.record)
    assert processes.actions == ["control"]
    processes.system_identifier = "42"
    with pytest.raises(source_check.SourceVerificationError, match="system identifier"):
        source_check.verify_stopped_source(processes.record)
    processes.running = True
    with pytest.raises(source_check.SourceVerificationError, match="stopped"):
        source_check.verify_stopped_source(processes.record)
    assert processes.actions == ["control", "control"] and processes.running
