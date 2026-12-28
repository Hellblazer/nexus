# SPDX-License-Identifier: AGPL-3.0-or-later
"""One form for the upgrade record's two archive digests, so its three readers agree (nexus-3rc7t).

The job may hand a digest over bare or as the extraction marker writes it. The record holds bare hex, and the
recovery pair, the 17 source check and the bundle freeze all read it.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from nexus.daemon.binary_install import pg_bundle_asset_name, pg_bundle_dest
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import recovery_pair, source_check
from nexus.db.pg_upgrade import state as st
from nexus.db.pg_upgrade.state import Phase
from tests.db._pg_major_fakes import job_lock
from tests.db.test_pg_major_source_check import _PRIVATE, _SYSTEM_ID, PgProcesses

_SOURCE, _TARGET = b"recovery archive 17", b"recovery archive 19"
_SOURCE_HEX, _TARGET_HEX = hashlib.sha256(_SOURCE).hexdigest(), hashlib.sha256(_TARGET).hexdigest()
FORMS = {"bare": "{}", "marker": "sha256={}\n"}


def _begin(root: Path, digest: str) -> st.MigrationState:
    return st.begin(
        root, system_identifier=_SYSTEM_ID, source_major=17, target_major=19, source_tree_digest=digest,
        data_path=root / "postgres", tree_path=root / "pg-bundle", data_checksums=True, source_vector_version="0.8.7",
    )


def _install(root: Path) -> None:
    """A 17 cluster and tree marked with the source archive, and both recovery pairs."""
    (root / "postgres").mkdir(parents=True)
    (root / "postgres/PG_VERSION").write_text("17\n", encoding="ascii")
    bin_dir = pg_bundle.bundle_bin_dir(root / "pg-bundle")
    bin_dir.mkdir(parents=True)
    for name in ("initdb", "createdb", "pg_ctl", "pg_controldata", "postgres", "psql"):
        (bin_dir / (name + (".exe" if os.name == "nt" else ""))).touch(mode=0o700)
    (root / "pg-bundle/.nx_bundle_extracted").write_text(f"sha256={_SOURCE_HEX}\n", encoding="ascii")
    (root / "pg_credentials").write_text(
        f"NX_DB_ADMIN_USER=nexus_admin\nNX_DB_ADMIN_PASS={_PRIVATE}\nPG_PORT=6432\n", encoding="ascii",
    )
    archive = pg_bundle_dest(root)
    for directory, body, digest in ((archive.parent, _SOURCE, _SOURCE_HEX),
                                    (archive.parent / "pg19-pending", _TARGET, _TARGET_HEX)):
        directory.mkdir()
        (directory / archive.name).write_bytes(body)
        (directory / "nexus-pg.meta.json").write_text(json.dumps({"asset": archive.name, "sha256": digest}))


@pytest.mark.parametrize("form", FORMS.values(), ids=list(FORMS))
def test_every_reader_takes_the_record_made_from_either_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, form: str,
) -> None:
    _install(tmp_path)
    _begin(tmp_path, form.format(_SOURCE_HEX))
    with job_lock(tmp_path):
        st.advance(tmp_path, Phase.FENCED)
    record = st.advance(tmp_path, Phase.STAGED, target_archive_digest=form.format(_TARGET_HEX))
    assert (record.source_tree_digest, record.target_archive_digest) == (_SOURCE_HEX, _TARGET_HEX)

    recovery_pair.preflight_pair(tmp_path, record)

    probe = PgProcesses(record, return_row="nexus|17|on|f|0.8.7\n")
    monkeypatch.setattr(source_check, "run_bounded", probe)
    monkeypatch.setattr(source_check, "windows_start", probe)
    monkeypatch.setattr(source_check, "_bundle_major", lambda _bin_dir: 17)
    source_check.verify_source(tmp_path, record)
    assert probe.actions == ["control", "start", "query", "fast"]

    row = json.loads(st.state_path(tmp_path).read_text())
    times = {**row["phase_times"], Phase.ADMITTED.value: 1.0, Phase.RETAINED.value: 2.0}
    st.state_path(tmp_path).write_text(json.dumps({**row, "phase": Phase.RETAINED.value, "phase_times": times}))
    pending = pg_bundle_dest(tmp_path).parent / "pg19-pending" / pg_bundle_asset_name()
    assert st.bundle_change_refusal(tmp_path, pending) is None
    assert st.bundle_change_refusal(tmp_path, pg_bundle_dest(tmp_path)) is not None


_NOT_A_DIGEST = {
    "uppercase": "A" * 64, "short": "a" * 63, "newline": "a" * 64 + "\n", "two-newlines": f"sha256={'a' * 64}\n\n",
    "no-hex": "sha256=", "other-scheme": f"sha512={'a' * 64}\n", "space": f"sha256={'a' * 64} ",
    "size-marker": "size=12\n", "empty": "",
}


@pytest.mark.parametrize("value", _NOT_A_DIGEST.values(), ids=list(_NOT_A_DIGEST))
def test_anything_else_is_refused_and_nothing_is_written(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError, match="source_tree_digest"):
        _begin(tmp_path, value)
    assert not st.state_path(tmp_path).exists()

    _begin(tmp_path, "b" * 64)
    with job_lock(tmp_path):
        st.advance(tmp_path, Phase.FENCED)
    before = st.state_path(tmp_path).read_bytes()
    with pytest.raises(ValueError, match="target_archive_digest"):
        st.advance(tmp_path, Phase.STAGED, target_archive_digest=value)
    assert st.state_path(tmp_path).read_bytes() == before
