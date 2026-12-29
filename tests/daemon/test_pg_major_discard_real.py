# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reclaim a real PG19 copy after rollback and reopen the same PG17 data."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus.daemon.storage_service_daemon import storage_service_running
from nexus.db.pg_upgrade import job
from nexus.db.pg_upgrade.prechecks import tree_bytes
from tests.daemon._major_assets import assets
from tests.daemon._major_cluster import cluster
from tests.daemon._major_seed import digest, seed
from tests.daemon.test_pg_major_real_bundles import _IDENT, _UPGRADE, _check, _cli, _state

pytestmark = pytest.mark.integration


def test_discard_kept_after_real_rollback(tmp_path: Path) -> None:
    bundles = assets()
    catalog, checksums = "0.8.7", True
    with cluster(tmp_path, bundles, catalog, checksums) as db, patch.dict(os.environ, db.env, clear=True):
        root = db.config
        pending = root / "service/pg19-pending"
        pending.mkdir(parents=True)
        for file in (bundles.target, bundles.target.with_name("nexus-pg.meta.json")):
            shutil.copyfile(file, pending / file.name)
        seed(db.sql)
        original, fingerprint = db.sql(_IDENT), digest(db.sql)
        assert fingerprint
        db.stop()  # Only the fixture engine. The upgrade job takes over PostgreSQL.
        _cli(db, *_UPGRADE, "--apply")
        _check(db, 19, original, catalog, checksums, fingerprint)
        _cli(db, *_UPGRADE, "--rollback", "--discard-writes-since-upgrade")
        rolled_back = _state(db)
        assert rolled_back["phase"] == "rolled_back"
        _check(db, 17, original, catalog, checksums, fingerprint)
        db.sql("CREATE TABLE public.after_rollback AS SELECT 17 AS committed")

        paths = (root / "postgres.next", root / "pg-bundle.next", pending)
        expected = tuple((path, tree_bytes(path)) for path in paths)
        assert all(size > 0 for _, size in expected)
        assert storage_service_running(root)
        with pytest.raises(job.PgUpgradeRefused):
            job.discard_kept(root, confirm=lambda _: pytest.fail("offered cleanup while serving"))
        assert storage_service_running(root)
        _cli(db, "service", "stop", "--with-pg")
        assert not storage_service_running(root)
        assert not (db.data_dir / "postmaster.pid").exists()

        previews: list[tuple[tuple[Path, int], ...]] = []

        def decline(items: tuple[tuple[Path, int], ...]) -> bool:
            previews.append(items)
            return False

        with pytest.raises(job.PgUpgradeRefused, match="cancelled"):
            job.discard_kept(root, confirm=decline)
        assert previews == [expected]
        assert tuple((path, tree_bytes(path)) for path in paths) == expected

        assert job.discard_kept(root, confirm=lambda items: True).ok
        assert all(not path.exists() for path in paths)
        assert job.discard_kept(root, confirm=lambda _: pytest.fail("nothing left to discard")).ok
        assert _state(db) == rolled_back
        _cli(db, "service", "start")
        _check(db, 17, original, catalog, checksums, fingerprint)
        assert db.sql("SELECT committed FROM public.after_rollback") == "17"
