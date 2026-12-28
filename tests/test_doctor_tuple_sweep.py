# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``tuples.sweep_freshness`` doctor row (``nexus.doctor_tuple_sweep``, RDR-205 row 3).

The first class injects the psql runner: no subprocess, no Postgres. The second runs the row's real SQL through a real
``psql`` against the unit suite's engine substrate.
"""
from __future__ import annotations

import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import nexus.engine_version as ev
import nexus.health as h
from tests._engine_substrate import ensure_engine
from tests.test_health_tuple_doctor_rows import _make_creds_file, _psql_runner


class TestCheckTupleSweepFreshness:
    def test_no_pg_credentials_local_mode(self, tmp_path) -> None:
        missing = tmp_path / "pg_credentials"
        with patch("nexus.config.is_local_mode", return_value=True):
            r = h._check_tuple_sweep_freshness(creds_path=missing)[0]
        assert r.ok is False and r.warn is True
        assert "pg_credentials absent" in r.detail

    def test_table_absent_at_floor_is_loud_warn(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(ev, "REQUIRED_ENGINE_VERSION", h._TUPLE_ROUTE_FIRST_ENGINE_VERSION)
        creds = _make_creds_file(tmp_path)

        def responder(sql, cmd):
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="f\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is False and r.warn is True
        assert "UNKNOWN" in r.detail

    def test_table_absent_above_floor_is_loud_warn(self, tmp_path, monkeypatch) -> None:
        above = tuple(list(h._TUPLE_ROUTE_FIRST_ENGINE_VERSION[:-1]) + [h._TUPLE_ROUTE_FIRST_ENGINE_VERSION[-1] + 1])
        monkeypatch.setattr(ev, "REQUIRED_ENGINE_VERSION", above)
        creds = _make_creds_file(tmp_path)

        def responder(sql, cmd):
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="f\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is False and r.warn is True
        assert "UNKNOWN" in r.detail

    def test_no_tenants_is_ok(self, tmp_path) -> None:
        creds = _make_creds_file(tmp_path)
        calls = {"n": 0}

        def responder(sql, cmd):
            calls["n"] += 1
            if calls["n"] == 1:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="t\n", stderr="")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="0|||\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is True
        assert "no tuple tenants" in r.detail

    def test_recent_sweep_is_ok(self, tmp_path) -> None:
        creds = _make_creds_file(tmp_path)
        recent = datetime.now(UTC).isoformat(sep=" ")
        calls = {"n": 0}

        def responder(sql, cmd):
            calls["n"] += 1
            if calls["n"] == 1:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="t\n", stderr="")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=f"3|0|{recent}|0\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is True
        assert "3 tenant(s)" in r.detail

    def test_new_never_swept_tenants_are_informational(self, tmp_path) -> None:
        creds = _make_creds_file(tmp_path)
        first_seen = datetime.now(UTC).isoformat(sep=" ")
        calls = {"n": 0}

        def responder(sql, cmd):
            calls["n"] += 1
            if calls["n"] == 1:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="t\n", stderr="")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=f"2|2|{first_seen}|0\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is True
        assert "none swept yet" in r.detail
        assert "not persisted" in r.detail

    def test_stale_sweep_is_a_hard_finding(self, tmp_path) -> None:
        creds = _make_creds_file(tmp_path)
        stale = (datetime.now(UTC) - timedelta(hours=24)).isoformat(sep=" ")
        calls = {"n": 0}

        def responder(sql, cmd):
            calls["n"] += 1
            if calls["n"] == 1:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="t\n", stderr="")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=f"1|0|{stale}|1\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is False and r.warn is not True
        assert "over the" in r.detail

    def test_a_stale_sweep_names_the_engine_log_events_to_search(self, tmp_path) -> None:
        creds = _make_creds_file(tmp_path)
        stale = (datetime.now(UTC) - timedelta(hours=24)).isoformat(sep=" ")
        calls = {"n": 0}

        def responder(sql, cmd):
            calls["n"] += 1
            if calls["n"] == 1:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="t\n", stderr="")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=f"1|1|{stale}|1\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is False and r.warn is not True
        assert "none swept yet" not in r.detail
        advice = " ".join(r.fix_suggestions)
        assert "tuple_sweep_arm_failed" in advice
        assert "identity_retention_row_failed" in advice

    def test_one_fresh_and_one_stale_tenant_warns_on_the_laggard(self, tmp_path) -> None:
        """nexus-xapt8: the defect this row existed to catch. Before the
        MIN-vs-MAX fix, a query aggregating on MAX(last_swept_at) would
        report the FRESH tenant's recent sweep and the row would pass --
        masking the stale tenant entirely. The SQL under test is faked here
        (the responder does the MIN/stale-count arithmetic the real
        query would do server-side), so this pins the ROW's interpretation
        of that output, not Postgres's own aggregate behaviour."""
        creds = _make_creds_file(tmp_path)
        laggard = (datetime.now(UTC) - timedelta(hours=24)).isoformat(sep=" ")
        calls = {"n": 0}

        def responder(sql, cmd):
            calls["n"] += 1
            if calls["n"] == 1:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="t\n", stderr="")
            # total=2, never=0, MIN(last_swept_at)=the 24h-stale laggard
            # (not the fresh tenant's timestamp), stale_count=1.
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=f"2|0|{laggard}|1\n", stderr="")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is False and r.warn is not True
        assert "over the" in r.detail
        assert "1 stale" in r.detail

    def test_engine_unreachable(self, tmp_path) -> None:
        creds = _make_creds_file(tmp_path)

        def responder(sql, cmd):
            return subprocess.CompletedProcess(args=cmd, returncode=2, stdout="", stderr="connection refused")

        r = h._check_tuple_sweep_freshness(
            creds_path=creds, psql_bin=Path("/fake/psql"), psql_runner=_psql_runner(responder),
        )[0]
        assert r.ok is False and r.warn is True
        assert "engine unreachable" in r.detail


class TestCheckTupleSweepFreshnessRealPostgres:
    """Code review finding 8 / test-validator gap (nexus-xapt8 fix round):
    every test above fakes the ``psql_runner`` and hands the row a pre-baked
    SQL response string, so none of them proves the ACTUAL SQL text in
    ``_check_tuple_sweep_freshness`` computes ``MIN`` (versus, if someone
    reverted it, ``MAX``) correctly against a real ``nexus.tuple_tenants``
    table -- the exact defect class the row exists to catch. This class
    closes that gap: it runs the row's REAL SQL, through a REAL ``psql``
    binary, against the REAL Postgres the Python unit suite's own engine
    substrate boots for every test (``tests/_engine_substrate.py`` --
    the same cluster ``t2_service_env`` points the T2 HTTP client at, not a
    separate fixture). No ``psql_runner`` override anywhere in this class.

    Deliberately NOT folded into ``TestCheckTupleSweepFreshness`` above:
    that class holds the row's LOGIC tests, with no subprocess and no real PG,
    and worth keeping so. This is a second, explicitly-scoped layer for the
    SQL itself.
    """

    def test_min_based_staleness_against_a_real_tuple_tenants_table(
        self, t2_service_env, tmp_path,
    ) -> None:
        state = ensure_engine()
        psql_bin = state["pg_bin"] / "psql"
        pg_port = state["pg_port"]
        pg_user = state["pg_user"]
        dbname = "nexus_t2_substrate"  # tests/_engine_substrate.py's _DBNAME

        fresh_tenant = f"xapt8-fresh-{tmp_path.name}"
        stale_tenant = f"xapt8-stale-{tmp_path.name}"
        now = datetime.now(UTC)
        fresh_swept_at = now.isoformat(sep=" ")
        stale_swept_at = (now - timedelta(hours=24)).isoformat(sep=" ")

        # No RLS on nexus.tuple_tenants (tuples-001-3's own header: "this
        # table names tenants and holds no tenant-owned data of its own"),
        # so a plain INSERT as the cluster's own admin/superuser role needs
        # no tenant GUC. first_seen/last_seen are NOT NULL with no default.
        insert_sql = (
            "INSERT INTO nexus.tuple_tenants (tenant_id, first_seen, last_seen, last_swept_at) VALUES "
            f"('{fresh_tenant}', now(), now(), '{fresh_swept_at}'), "
            f"('{stale_tenant}', now(), now(), '{stale_swept_at}') "
            "ON CONFLICT (tenant_id) DO UPDATE SET last_swept_at = EXCLUDED.last_swept_at;"
        )
        proc = subprocess.run(
            [str(psql_bin), "-h", "127.0.0.1", "-p", str(pg_port), "-U", pg_user,
             "-d", dbname, "-v", "ON_ERROR_STOP=1", "-c", insert_sql],
            capture_output=True, text=True, encoding="utf-8",
        )
        assert proc.returncode == 0, f"seeding nexus.tuple_tenants failed: {proc.stderr}"

        creds = _make_creds_file(
            tmp_path,
            PG_PORT=str(pg_port),
            NX_DB_ADMIN_URL=f"jdbc:postgresql://127.0.0.1:{pg_port}/{dbname}",
            NX_DB_ADMIN_USER=pg_user,
            NX_DB_ADMIN_PASS="",
        )

        # No psql_runner override: this is the row's REAL SQL running
        # through a REAL psql subprocess against the REAL table.
        r = h._check_tuple_sweep_freshness(creds_path=creds, psql_bin=psql_bin)[0]

        assert r.ok is False, (
            "the stale_tenant row (24h old) must make this row a hard finding via the "
            f"real MIN(last_swept_at) SQL, not the fresh_tenant's own recent sweep: {r.detail!r}"
        )
        assert r.warn is not True
        assert "over the" in r.detail
        assert stale_tenant not in r.detail  # detail carries counts, not tenant ids -- non-vacuity on the message shape
        assert "stale" in r.detail

    def test_a_tenant_never_swept_is_stale_once_it_is_old(self, t2_service_env, tmp_path) -> None:
        """nexus-fban1: a tenant whose sweep fails every pass is never stamped, so a NULL
        ``last_swept_at`` is judged by ``first_seen``. Counted as a difference, since other
        tests leave rows in the shared table."""
        state = ensure_engine()
        psql_bin = state["pg_bin"] / "psql"
        pg_port = state["pg_port"]
        pg_user = state["pg_user"]
        dbname = "nexus_t2_substrate"
        creds = _make_creds_file(
            tmp_path,
            PG_PORT=str(pg_port),
            NX_DB_ADMIN_URL=f"jdbc:postgresql://127.0.0.1:{pg_port}/{dbname}",
            NX_DB_ADMIN_USER=pg_user,
            NX_DB_ADMIN_PASS="",
        )

        def seed(tenant: str, age: str) -> None:
            proc = subprocess.run(
                [str(psql_bin), "-h", "127.0.0.1", "-p", str(pg_port), "-U", pg_user,
                 "-d", dbname, "-v", "ON_ERROR_STOP=1", "-c",
                 "INSERT INTO nexus.tuple_tenants (tenant_id, first_seen, last_seen) VALUES "
                 f"('{tenant}', now() - interval '{age}', now())"],
                capture_output=True, text=True, encoding="utf-8",
            )
            assert proc.returncode == 0, f"seeding nexus.tuple_tenants failed: {proc.stderr}"

        def stale_count() -> tuple[int, h.HealthResult]:
            row = h._check_tuple_sweep_freshness(creds_path=creds, psql_bin=psql_bin)[0]
            found = re.search(r"(\d+) stale", row.detail)
            return (int(found.group(1)) if found else 0), row

        before, _ = stale_count()
        seed(f"fban1-new-{tmp_path.name}", "1 minute")
        after_new, _ = stale_count()
        assert after_new == before
        seed(f"fban1-old-{tmp_path.name}", "24 hours")
        after_old, row = stale_count()
        assert after_old == before + 1
        assert row.ok is False and row.warn is not True

    def test_engine_unreachable_bad_port_is_a_real_connection_failure(
        self, t2_service_env, tmp_path,
    ) -> None:
        """Companion non-vacuity check: the REAL psql binary against a port
        nothing listens on must produce the SAME 'engine unreachable' warn
        this file's mocked test asserts -- proving the mocked responder's
        shape (returncode != 0, stderr populated) is not a fiction of the
        test double."""
        state = ensure_engine()
        psql_bin = state["pg_bin"] / "psql"
        dead_port = 1  # privileged, nothing listens; refused immediately, no timeout wait

        creds = _make_creds_file(
            tmp_path,
            PG_PORT=str(dead_port),
            NX_DB_ADMIN_URL=f"jdbc:postgresql://127.0.0.1:{dead_port}/nexus_t2_substrate",
            NX_DB_ADMIN_USER=state["pg_user"],
            NX_DB_ADMIN_PASS="",
        )
        r = h._check_tuple_sweep_freshness(creds_path=creds, psql_bin=psql_bin)[0]
        assert r.ok is False and r.warn is True
        assert "engine unreachable" in r.detail
