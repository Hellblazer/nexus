# SPDX-License-Identifier: AGPL-3.0-or-later
"""The trial start a swapped-in bundle gets when the install's PostgreSQL was not running (nexus-lyfv5), against the
real PostgreSQL bundle: it passes on a whole tree, fails on a tree whose pgvector cannot load, and leaves nothing."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from nexus._install.layout_core import exe_name
from nexus._winsec import grant_user_tree_access
from nexus.daemon.pg_bundle_probe import probe_bundle
from nexus.db.pg_provision import PgBinaries
from tests.db._service_fixture import pg_bin_dir

_PG_BIN = pg_bin_dir()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (_PG_BIN / exe_name("initdb")).exists(),
        reason=f"skipped: nexus-pg bundle self-provisioning failed (no initdb in {_PG_BIN}). "
               "NOT a missing host PostgreSQL — these tests never use one.",
    ),
]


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
