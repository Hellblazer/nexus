# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hermetic setup checks for the real PostgreSQL major-upgrade fixture."""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from nexus.daemon.binary_install import binary_sidecar_path, verify_installed_binary
from nexus.daemon.binary_lifecycle import well_known_binary_path
from tests.daemon import _major_cluster
from tests.daemon._major_assets import _TARGET_TAG
from tests.daemon._major_cluster import _cli_env


def test_cli_env_routes_real_tools_to_the_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ambient = {
        "NEXUS_CONFIG_DIR": "/other-install",
        "NEXUS_PG_BIN": "/other-postgres",
        "NEXUS_PG_BUNDLE": "/other-bundle",
        "NEXUS_SERVICE_BIN": "/other-engine",
        "NEXUS_SERVICE_JAR": "/other.jar",
        "NX_SERVICE_URL": "https://other.invalid",
        "NX_SERVICE_TOKEN": "other-token",
        "NX_DB_URL": "jdbc:postgresql://other.invalid/nexus",
        "NX_VOYAGE_API_KEY": "other-key",
        "PGHOST": "other.invalid",
        "PGPASSWORD": "other-password",
        "HTTPS_PROXY": "http://other.invalid",
    }
    for key, value in ambient.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", "/test-bin")

    env = _cli_env(tmp_path, tmp_path / "config")
    assert env["NEXUS_CONFIG_DIR"] == str(tmp_path / "config")
    assert env["NEXUS_SERVICE_TAG"] == _TARGET_TAG  # the released engine and bundle, not the client's pin
    assert env["HOME"] == str(tmp_path)
    assert env["NX_LOCAL"] == "1"
    assert env["PATH"].split(os.pathsep) == [str(Path(sys.executable).parent), "/test-bin"]
    assert set(ambient).intersection(env) == {"NEXUS_CONFIG_DIR"}


def test_teardown_attempts_all_three_slots_even_when_one_stop_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.daemon import _major_cluster as fixture  # noqa: PLC0415

    config = tmp_path / "config"
    slots = {"postgres", "postgres.pg17", "postgres.next"}
    for slot in slots:
        data = config / slot
        data.mkdir(parents=True)
        (data / "postmaster.pid").touch()
    attempted = []

    def stop(data: Path, dirs: list[Path]) -> None:
        attempted.append(data.name)
        if len(attempted) == 1:
            raise RuntimeError("stop failed")

    monkeypatch.setattr(fixture, "_stop_postmaster", stop)
    with pytest.raises(RuntimeError, match="stop failed"):
        fixture._remove_fixture(config)
    assert set(attempted) == slots
    assert not config.exists()


def test_windows_env_keeps_runtime_and_isolates_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROCESSOR_ARCHITECTURE", "AMD64")
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ambient-profile"))
    env = _cli_env(tmp_path, tmp_path / "config")
    assert env["PROCESSOR_ARCHITECTURE"] == "AMD64"
    assert env["SYSTEMROOT"] == r"C:\Windows"
    assert env["USERPROFILE"] == str(tmp_path)


def test_engine_copy_includes_receipted_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    released, config = tmp_path / "released", tmp_path / "config"
    binary = well_known_binary_path(released)
    binary.parent.mkdir(parents=True)
    well_known_binary_path(config).parent.mkdir(parents=True)
    binary.write_bytes(b"engine")
    binary.with_name("runtime.dll").write_bytes(b"runtime")
    binary_sidecar_path(released).write_text(json.dumps({
        "tag": _TARGET_TAG,
        "installed_sha256": hashlib.sha256(b"engine").hexdigest(),
        "support_files": {"runtime.dll": hashlib.sha256(b"runtime").hexdigest()},
    }), encoding="utf-8")
    monkeypatch.setattr(_major_cluster, "released_engine", lambda: released)
    _major_cluster.install_released_engine(config)
    assert verify_installed_binary(config).ok
