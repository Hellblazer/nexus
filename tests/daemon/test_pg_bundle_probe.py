# SPDX-License-Identifier: AGPL-3.0-or-later
"""The trial start a swapped-in bundle gets when the install's PostgreSQL was not running (nexus-lyfv5), against the
real PostgreSQL bundle: it passes on a whole tree, fails on a tree whose pgvector or a preload library cannot load,
and leaves nothing. A host that should have the bundle (CI, a lab-run grant) fails without it instead of skipping."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from nexus._winsec import grant_user_tree_access
from nexus.daemon.pg_bundle_probe import probe_bundle
from nexus.db import pg_provision
from nexus.db.pg_provision import PgBinaries
from tests.db._service_fixture import pg_bin_dir

_PG_BIN = pg_bin_dir()

pytestmark = pytest.mark.integration

#: Set where the bundle must be there: CI and a lab-run grant. Elsewhere (an offline developer box) a miss skips.
_BUNDLE_EXPECTED = ("CI", "GITHUB_ACTIONS", "LAB_CPUS", "LAB_MEM_MB")


@pytest.fixture(scope="module", autouse=True)
def _bundle_present() -> None:
    if PgBinaries.from_dir(_PG_BIN).all_present():
        return
    reason = (f"nexus-pg bundle self-provisioning failed (no binaries in {_PG_BIN}). "
              "NOT a missing host PostgreSQL: these tests never use one.")
    if any(os.environ.get(name) for name in _BUNDLE_EXPECTED):
        pytest.fail(reason)  # every test here would skip, and the run would report green having proven nothing
    pytest.skip(reason)


def _left(work: Path) -> list[str]:
    return sorted(p.name for p in work.iterdir())


def test_the_trial_start_passes_on_a_whole_bundle_and_leaves_nothing(tmp_path):
    probe_bundle(PgBinaries.from_dir(_PG_BIN), tmp_path)

    assert _left(tmp_path) == []


def test_the_trial_start_fails_when_pgvector_cannot_load(tmp_path):
    bundle = tmp_path / "bundle"
    shutil.copytree(_PG_BIN.parent, bundle, symlinks=True)
    libraries = [p for p in bundle.rglob("vector.*") if p.suffix in (".so", ".dylib", ".dll")]
    assert libraries, "this bundle has no pgvector library to remove"
    for library in libraries:
        library.unlink()
    # pytest's temp directory is owner-only, and on Windows PostgreSQL's restricted token could then not load the
    # copy's DLLs (0xC0000135); a real bundle directory carries this grant.
    grant_user_tree_access(bundle)
    work = tmp_path / "work"
    work.mkdir()

    # it has to be CREATE EXTENSION that fails, saying why: not initdb or the server start
    with pytest.raises(RuntimeError, match=re.compile(r"^psql failed .*vector", re.DOTALL)):
        probe_bundle(PgBinaries.from_dir(bundle / "bin"), work)

    assert _left(work) == []


def test_a_trial_server_that_does_not_start_says_why(tmp_path, monkeypatch):
    configure = pg_provision._configure_cluster

    def _with_a_preload_library_that_is_not_there(pgdata, port):
        configure(pgdata, port)
        with (pgdata / "postgresql.conf").open("a", encoding="utf-8") as conf:
            conf.write("shared_preload_libraries = 'nx_no_such_library'\n")

    monkeypatch.setattr(pg_provision, "_configure_cluster", _with_a_preload_library_that_is_not_there)

    with pytest.raises(RuntimeError, match=re.compile(r"trial server's log ends.*nx_no_such_library", re.DOTALL)):
        probe_bundle(PgBinaries.from_dir(_PG_BIN), tmp_path)

    assert _left(tmp_path) == []
