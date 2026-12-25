# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nexus.db.pg_managed_conf``: the initdb argv and the managed conf block (nexus-3rc7t.3).

The behaviour of the moved functions is tested where it always was
(``test_pg_provision_socket_config.py``, ``test_pg_provision_replace_retry.py``,
``test_service_pg_upgrade.py``). This file holds the seam: callers and tests
read and patch these names on ``pg_provision``, so both modules must carry the
same object and a patch on ``pg_provision`` must still reach its own callers.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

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
