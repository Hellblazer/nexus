# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nexus.db.pg_managed_conf``: the initdb argv and the managed conf block (nexus-3rc7t.3).

The behaviour of the moved functions is tested where it always was
(``test_pg_provision_socket_config.py``, ``test_pg_provision_replace_retry.py``,
``test_service_pg_upgrade.py``). This file holds the seam: callers and tests
read and patch these names on ``pg_provision``, so both modules must carry the
same object and a patch on ``pg_provision`` must still reach its own callers.
It also holds what differs by PostgreSQL major: the managed
``max_locks_per_transaction`` and initdb's data-checksum flag (nexus-3rc7t.4).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from nexus.db import pg_bundle, pg_managed_conf, pg_provision
from tests._child_process import pg_data_tempdir

_MOVED = (
    "_initdb_argv",
    "MANAGED_MAX_LOCKS_PER_TRANSACTION",
    "_MAX_LOCKS_DIRECTIVE",
    "_MAX_LOCKS_VALUE",
    "_configure_cluster",
    "_STALE_STAGING_S",
    "_replace_retrying",
    "_replace_conf",
    "apply_managed_conf_before_start",
)

_MOVED_FUNCTIONS = (
    "_initdb_argv",
    "_configure_cluster",
    "_replace_retrying",
    "_replace_conf",
    "apply_managed_conf_before_start",
)


@pytest.mark.parametrize("name", _MOVED)
def test_a_moved_name_is_the_same_object_on_both_modules(name: str) -> None:
    assert getattr(pg_provision, name) is getattr(pg_managed_conf, name)


@pytest.mark.parametrize("name", _MOVED_FUNCTIONS)
def test_a_moved_function_is_defined_in_the_new_module(name: str) -> None:
    assert getattr(pg_managed_conf, name).__module__ == "nexus.db.pg_managed_conf"


def test_the_new_module_imports_on_its_own_without_pg_provision() -> None:
    # pg_provision imports from it, so a runtime import back would be a cycle that
    # only shows when this module is the first one imported.
    code = (
        "import sys, nexus.db.pg_managed_conf; "
        "sys.exit('nexus.db.pg_provision' in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False,
    )
    assert done.returncode == 0, done.stderr


class _Reached(Exception):
    pass


def test_a_patched_configure_cluster_on_pg_provision_reaches_provision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``provision`` calls the name in pg_provision's own globals."""
    seen: list[tuple[Path, int]] = []

    def _record(pgdata: Path, port: int) -> None:
        seen.append((pgdata, port))
        raise _Reached

    monkeypatch.setattr(pg_provision, "refuse_root", lambda: None)
    monkeypatch.setattr(pg_provision, "refuse_smart_app_control", lambda: None)
    monkeypatch.setattr(pg_provision, "bootstrap_superuser", lambda: "owner")
    monkeypatch.setattr(pg_bundle, "binaries_for_start", lambda config_dir, pgdata: object())
    monkeypatch.setattr(pg_provision, "check_pgvector_available", lambda bins: None)
    monkeypatch.setattr(pg_provision, "_find_free_port", lambda: 55432)
    monkeypatch.setattr(pg_provision, "_init_cluster", lambda *a, **kw: True)
    monkeypatch.setattr(pg_provision, "_configure_cluster", _record)

    # No cluster is started (every step up to the conf write is patched); the
    # helper-made dir is what every provision() call in tests takes.
    config_dir = Path(pg_data_tempdir("nx_conf_seam_"))
    try:
        with pytest.raises(_Reached):
            pg_provision.provision(config_dir)
    finally:
        shutil.rmtree(config_dir, ignore_errors=True)

    assert seen == [(config_dir / "postgres", 55432)]


# ── max_locks_per_transaction by major (nexus-3rc7t.4) ────────────────────────


def _cluster(tmp_path: Path, version: str, conf: str = "") -> Path:
    (tmp_path / "PG_VERSION").write_text(f"{version}\n", encoding="utf-8")
    (tmp_path / "postgresql.conf").write_text(conf, encoding="utf-8")
    return tmp_path


def _max_locks_lines(pgdata: Path) -> list[str]:
    text = (pgdata / "postgresql.conf").read_text(encoding="utf-8")
    return [line for line in text.splitlines() if "max_locks_per_transaction" in line]


def _managed_block(value: int) -> str:
    return f"# nexus-managed: BEGIN\nmax_locks_per_transaction = {value}\n# nexus-managed: END\n"


@pytest.mark.parametrize(("major", "locks"), [(None, 128), (17, 128), (18, 128), (19, 256), (20, 256)])
def test_managed_max_locks_by_major(major: int | None, locks: int) -> None:
    assert pg_managed_conf.managed_max_locks(major) == locks


@pytest.mark.parametrize(("version", "locks"), [("17", 128), ("19", 256)])
def test_the_block_takes_the_value_of_the_data_directorys_major(
    tmp_path: Path, version: str, locks: int,
) -> None:
    pgdata = _cluster(tmp_path, version)
    with capture_logs() as logs:
        pg_managed_conf._configure_cluster(pgdata, 55432)
    assert _max_locks_lines(pgdata) == [f"max_locks_per_transaction = {locks}"]
    assert logs == []


def test_a_19_cluster_written_with_the_old_value_is_raised(tmp_path: Path) -> None:
    pgdata = _cluster(tmp_path, "19", _managed_block(128))
    pg_managed_conf._configure_cluster(pgdata, 55432)
    assert _max_locks_lines(pgdata) == ["max_locks_per_transaction = 256"]


@pytest.mark.parametrize("version", ["17", "19"])
@pytest.mark.parametrize(
    "conf", ["max_locks_per_transaction = 512\n", _managed_block(512)], ids=["own-line", "managed-line"],
)
def test_a_higher_user_value_is_kept(tmp_path: Path, version: str, conf: str) -> None:
    pgdata = _cluster(tmp_path, version, conf)
    pg_managed_conf._configure_cluster(pgdata, 55432)
    assert _max_locks_lines(pgdata) == ["max_locks_per_transaction = 512"]


@pytest.mark.parametrize("version", ["17", "19"])
def test_a_second_run_writes_the_same_conf(tmp_path: Path, version: str) -> None:
    pgdata = _cluster(tmp_path, version)
    pg_managed_conf._configure_cluster(pgdata, 55432)
    first = (pgdata / "postgresql.conf").read_text(encoding="utf-8")
    pg_managed_conf._configure_cluster(pgdata, 55432)
    assert (pgdata / "postgresql.conf").read_text(encoding="utf-8") == first


@pytest.mark.parametrize("marker", ["missing", "directory", "not-utf8", "not-a-number", "empty"])
def test_an_unreadable_pg_version_gets_the_17_value_and_says_so(tmp_path: Path, marker: str) -> None:
    path = tmp_path / "PG_VERSION"
    if marker == "directory":
        path.mkdir()
    elif marker != "missing":
        path.write_bytes({"not-utf8": b"\xff\xfe19", "not-a-number": b"nineteen\n", "empty": b""}[marker])
    with capture_logs() as logs:
        pg_managed_conf._configure_cluster(tmp_path, 55432)
    assert _max_locks_lines(tmp_path) == ["max_locks_per_transaction = 128"]
    assert [(e["event"], e["log_level"], e["pgdata"]) for e in logs] == [
        ("pg_conf_cluster_major_unknown", "warning", str(tmp_path)),
    ]


# ── initdb's data-checksum flag (nexus-3rc7t.4) ───────────────────────────────


@pytest.mark.parametrize(
    ("data_checksums", "flags"),
    [(None, []), (True, ["--data-checksums"]), (False, ["--no-data-checksums"])],
)
def test_initdb_argv_checksum_flag(data_checksums: bool | None, flags: list[str]) -> None:
    bins = pg_provision.PgBinaries.from_dir(Path("/pg/bin"))
    argv = pg_managed_conf._initdb_argv(
        bins, Path("/d"), "u", auth="trust", data_checksums=data_checksums,
    )
    assert [a for a in argv if "checksums" in a] == flags
    # The flag is the only difference from a command that names no choice.
    assert [a for a in argv if a not in flags] == pg_managed_conf._initdb_argv(bins, Path("/d"), "u", auth="trust")
