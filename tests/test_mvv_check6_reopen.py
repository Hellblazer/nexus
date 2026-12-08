# SPDX-License-Identifier: AGPL-3.0-or-later
"""MVV check 6's re-open of the repair moves (nexus-clfse.2 step 6), offline.

``tests/e2e/rdr229_p2r_mvv_checks.py`` check 6 re-opens catalog-052's ``rdr229-p31-residue-catalog-documents`` move so the engine's worker
meets a fixture. halcyon's ruling (2026-11-27): never a ledger write against a running engine. So the check stops the engine, applies
its fixture and the re-open as plain SQL on the stopped substrate, and restarts on the same PGDATA. The engine-backed run of the check
is the gate (``tests/e2e/rdr229-p2r-mvv.sh``); what is pinned here needs no engine: the SQL's scope (the p31 moves only; the old
``rdr229-residue-*`` rows, their ``supersedes`` links and ``paused_*`` untouched), its counted asserts, and the order of the three steps.
"""
from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def mvv():
    saved = list(sys.path)
    sys.path.insert(0, str(_REPO / "tests" / "e2e"))
    sys.path.insert(0, str(_REPO))
    try:
        return importlib.import_module("rdr229_p2r_mvv_checks")
    finally:
        sys.path[:] = saved


_URIS = [("1.1.7", "chroma://gate-stem//abs/path/r.md"), ("1.2.1", "chroma://elsewhere//abs/z.md")]
_ASPECTS = ("gate-stem", "1.1.7", "abs/path/r.md", "chroma://gate-stem//abs/path/r.md")


def test_the_script_seeds_through_the_file_then_re_opens_only_the_p31_moves(mvv) -> None:
    sql = mvv.reopen_script_sql("tenant-a", _URIS, _ASPECTS)
    assert "CREATE OR REPLACE FUNCTION pg_temp.nx_seed_aspects(" in sql, "the script carries the seed file"
    own = sql[sql.rindex("$nx$;") + len("$nx$;"):]   # what the check itself sends, after the file's text
    assert own.count("pg_temp.nx_seed_invalid_source_uri(") == 2
    assert own.count("pg_temp.nx_seed_aspects(") == 1
    # the fixture comes before the re-open, so a refused fixture row leaves the ledger alone (the script is one transaction in any case)
    assert own.index("nx_seed_aspects") < own.index("UPDATE nexus.data_moves")
    # the re-open's scope: the three p31 labels and nothing else
    labels = set(re.findall(r"'(rdr229-[a-z0-9-]+)'", own))
    assert labels == {"rdr229-p31-residue-catalog-documents", "rdr229-p31-residue-document-aspects", "rdr229-p31-residue-document-highlights"}, labels
    assert "rdr229-residue-" not in own.replace("rdr229-p31-residue-", ""), "the old, superseded moves are never read or written"
    assert "supersedes" not in own and "paused_" not in own
    ledger_delete = own[own.index("DELETE FROM nexus.data_moves"):own.index("END\n$reopen$")]
    assert "LIKE" not in ledger_delete, "no pattern delete of the ledger"
    runs = own[own.index("LIKE ANY("):].split("\n", 1)[0]
    assert re.findall(r"'(rdr229-[a-z0-9-]+/%)'", runs) == [
        "rdr229-p31-residue-catalog-documents/%", "rdr229-p31-residue-document-aspects/%", "rdr229-p31-residue-document-highlights/%"], runs
    assert "label LIKE 'rdr229-p31-residue-%'" not in own, "no wider prefix"
    # one row re-opened, two satellites deleted, each counted in SQL
    assert re.search(r"UPDATE nexus\.data_moves SET completed_at = NULL WHERE label = 'rdr229-p31-residue-catalog-documents'", own)
    assert "<> 1 THEN" in own and "<> 2 THEN" in own
    assert own.count("DELETE FROM nexus.data_moves") == 1
    assert "dml_utils.archive_migration_run(" in own


def test_the_steps_run_stop_then_apply_then_restart_and_the_restart_survives_a_failed_apply(mvv, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    class _Svc:
        pid = 4242

    state = {"svc": _Svc(), "svc_port": 5555}
    monkeypatch.setattr(mvv._substrate, "ensure_engine", lambda: state)
    monkeypatch.setattr(mvv._substrate, "stop_engine", lambda st: calls.append("stop"))
    monkeypatch.setattr(mvv._substrate, "engine_is_stopped", lambda st: None)
    monkeypatch.setattr(mvv._substrate, "apply_on_stopped_substrate", lambda st, sql: calls.append("apply") or "")
    monkeypatch.setattr(mvv._substrate, "restart_engine", lambda st: calls.append("restart"))
    ev: dict = {}
    mvv._reopen_on_stopped_substrate({"tenant": "tenant-a"}, ev, _URIS, _ASPECTS)
    assert calls == ["stop", "apply", "restart"]
    assert ev["engine_stopped"]["still_up"] is None and ev["engine_restarted"]["port"] == 5555

    calls.clear()

    def _boom(st, sql):
        calls.append("apply")
        raise RuntimeError("psql failed")

    monkeypatch.setattr(mvv._substrate, "apply_on_stopped_substrate", _boom)
    with pytest.raises(RuntimeError, match="psql failed"):
        mvv._reopen_on_stopped_substrate({"tenant": "tenant-a"}, {}, _URIS, _ASPECTS)
    assert calls == ["stop", "apply", "restart"], "the substrate must serve again for the rest of the session"


def test_an_engine_that_is_still_up_is_a_gate_error_not_a_write(mvv, monkeypatch: pytest.MonkeyPatch) -> None:
    class _Svc:
        pid = 1

    state = {"svc": _Svc(), "svc_port": 5555}
    calls: list[str] = []
    monkeypatch.setattr(mvv._substrate, "ensure_engine", lambda: state)
    monkeypatch.setattr(mvv._substrate, "stop_engine", lambda st: calls.append("stop"))
    monkeypatch.setattr(mvv._substrate, "engine_is_stopped", lambda st: "engine pid 1 is still alive")
    monkeypatch.setattr(mvv._substrate, "apply_on_stopped_substrate", lambda st, sql: calls.append("apply") or "")
    monkeypatch.setattr(mvv._substrate, "restart_engine", lambda st: calls.append("restart"))
    with pytest.raises(Exception, match="still up after the stop"):
        mvv._reopen_on_stopped_substrate({"tenant": "tenant-a"}, {}, _URIS, _ASPECTS)
    assert "apply" not in calls
