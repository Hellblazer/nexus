# SPDX-License-Identifier: AGPL-3.0-or-later
"""Process boundaries and failure paths of the engine rehearsal."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexus.db.pg_upgrade import engine_smoke as smoke
from nexus.db.pg_upgrade.validate import DatabaseManifest, Failure, QueryCase, SourceManifest, ValidationVerdict


@pytest.fixture
def case(tmp_path):
    data = tmp_path / "managed.next"
    data.mkdir()
    (data / "PG_VERSION").write_text("19\n")
    creds = dict(PG_DATA=str(tmp_path / "managed"), PG_PORT="12345", NX_DB_USER="svc", NX_DB_PASS="service",
                 NX_DB_ADMIN_USER="admin", NX_DB_ADMIN_PASS="admin-pass", NX_SERVICE_TOKEN="stable",
                 NX_DB_URL="live", NX_DB_ADMIN_URL="live", NX_DB_SUPERUSER_PASS="never")
    return dict(bins=object(), pgdata=data, credentials=creds, workdir=tmp_path / "logs",
                engine=tmp_path / "engine", expected_version="1.0.3")


@pytest.mark.parametrize("problem", ["source", "wrong_major", "link", "wrong_dir", "missing_token"])
def test_reject_before_server_start(case, monkeypatch, problem):
    def unexpected(*args, **kwargs):
        pytest.fail("must not start any server")

    monkeypatch.setattr(smoke, "PrivateServer", unexpected)
    data = case["pgdata"]
    if problem == "source":
        case["pgdata"] = Path(case["credentials"]["PG_DATA"])
    elif problem == "wrong_major":
        (data / "PG_VERSION").write_text("17")
    elif problem == "link":
        data.rename(data.parent / "real")
        data.symlink_to(data.parent / "real")
    elif problem == "wrong_dir":
        case["credentials"]["PG_DATA"] += "-other"
    else:
        del case["credentials"]["NX_SERVICE_TOKEN"]
    with pytest.raises(RuntimeError):
        smoke.smoke_private(**case)


@pytest.mark.parametrize("fail", [True, False])
def test_isolated_child_stopped_on_success_and_failure(case, monkeypatch, fail):
    events = []

    class Server:
        port = 32100

        def __init__(self, bins, pgdata, workdir, *, avoid_ports):
            assert 12345 in avoid_ports

        def __enter__(self):
            return self

        def __exit__(self, *_):
            assert not pidfile.exists() or not alive()
            events.append("pg stopped")

    def alive():
        try:
            os.kill(int(pidfile.read_text()), 0)
        except ProcessLookupError:
            return False
        return True

    def probe(port, *, expected_version, token, sql_groups):
        assert (port, expected_version, token) == (32101, "1.0.3", "stable")
        assert alive()
        events.append("probe")
        if fail:
            raise RuntimeError("catalog refused")
        return 3

    monkeypatch.setattr(smoke, "PrivateServer", Server)
    monkeypatch.setattr(smoke, "check_engine", probe)
    monkeypatch.setenv("NX_VOYAGE_API_KEY", "never")
    monkeypatch.setenv("NX_SERVICE_URL", "live")
    engine = case["engine"]
    pidfile = engine.parent / "child.pid"
    engine.write_text("""#!/bin/sh
set -eu
test "$NX_DB_ADMIN_URL" = "jdbc:postgresql://127.0.0.1:32100/nexus"
test "$NX_DB_URL" = "$NX_DB_ADMIN_URL"
test "$NX_SERVICE_BIND:$NX_SERVICE_PORT" = "127.0.0.1:0"
test -z "${NX_SERVICE_URL-}${NX_VOYAGE_API_KEY-}${NX_DB_SUPERUSER_PASS-}"
echo $$ > "$(dirname "$0")/child.pid"
echo 32101 > "$NX_SERVICE_PORT_FILE"
exec sleep 30
""")
    engine.chmod(0o700)
    if fail:
        with pytest.raises(RuntimeError, match="catalog"):
            smoke.smoke_private(**case)
    else:
        assert smoke.smoke_private(**case) == 3
    assert events == ["probe", "pg stopped"]


def test_live_starts_only_matching_generation(case, monkeypatch):
    root = case["pgdata"].parent
    creds = case["credentials"]
    data = Path(creds["PG_DATA"])
    data.mkdir()
    (data / "PG_VERSION").write_text("17")
    (root / "pg_credentials").write_text(f"PG_DATA={data}\n")
    seen = []

    def start(config_dir):
        seen.append(config_dir)
        return SimpleNamespace(endpoint=dict(host="127.0.0.1", port=55555, token="published"))

    monkeypatch.setattr("nexus.commands.daemon.ensure_storage_supervisor", start)
    monkeypatch.setattr(smoke, "check_engine", lambda port, **kw: seen.append((port, kw)))
    with pytest.raises(RuntimeError):
        smoke.smoke_live(19, config_dir=root, expected_version="1.0.3")
    assert seen == []
    smoke.smoke_live(17, config_dir=root, expected_version="1.0.3")
    assert seen == [root, (55555, dict(expected_version="1.0.3", token="published", sql_groups=frozenset()))]


@pytest.mark.parametrize("ok,total,expected", [(True, 3, {"voyage-code-3"}), (False, 3, set()), (True, 1, set())])
def test_only_completed_default_tenant_chunk_probes_count(ok, total, expected):

    def query(table, tenant, collection):
        return QueryCase(table, "embedding_1024", "nexus", "collection_id", tenant, collection, "[1]", [("x", 0.0)])

    queries = [query("nexus.chunks", "default", "42"), query("nexus.chunks", "other", "43"),
               query("nexus.taxonomy_centroids", "default", "44")]
    manifest = SourceManifest({"nexus": DatabaseManifest({}, {}, {}, [], queries)})
    verdict = ValidationVerdict(failures=() if ok else (Failure("check", "nexus", "x", "failed"),),
                                examined={"exact_queries": total})

    def rows(database, sql):
        assert database == "nexus" and "tenant_id = 'default'" in sql
        return [dict(id="42", model="voyage-code-3"), dict(id="43", model="voyage-context-3"),
                dict(id="44", model="bge-base-en-v15-768")]

    assert smoke.verified_sql_groups(manifest, verdict, SimpleNamespace(rows=rows)) == expected


def test_failed_validation_never_boots_candidate(case, monkeypatch):

    monkeypatch.setattr(smoke, "PrivateServer", lambda *a, **kw: pytest.fail("booted invalid candidate"))
    failed = ValidationVerdict(failures=(Failure("check", "nexus", "x", "failed"),))
    with pytest.raises(RuntimeError, match="validation"):
        smoke.smoke_private(**case, validation=(SourceManifest({}), failed))
