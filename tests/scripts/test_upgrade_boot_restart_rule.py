# SPDX-License-Identifier: AGPL-3.0-or-later
"""Leg B counts index builds from the engine log (Sam, 2027-01-01; nexus-hnpy4).

T2 ``nexus/sam-ruling-v107-real-restart-fix-and-legb-log-count-2027-01-01``: "leg B counts index builds from the engine
log (pci_build_start / pci_ddl_failed) per collection, and fails when any collection's index is built more than once or
when no id-family index is built before idle." The two reds it answers passed the progress-view rule: qwent-amp-2
(verdict ``under-ceiling``, ``resume_ok`` true, ``built_twice`` empty) built bootw-g's name index twice, the first ended
by the chunks swap with 57P01; B.json ended with no id-family index. halcyon added the ended-build clause the same day
for chas-pre-2, where a name build ended by the swap was redone as the id build. The log lines below are qwent's and
chas's, trimmed to the fields the count reads.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

from tests._module_seam import setattr_in

_REPO = Path(__file__).parent.parent.parent
_SCRIPT = _REPO / "scripts" / "upgrade_boot_writes.py"

spec = importlib.util.spec_from_file_location("upgrade_boot_writes_restart_rule_under_test", _SCRIPT)
_mod = importlib.util.module_from_spec(spec)
sys.modules["upgrade_boot_writes_restart_rule_under_test"] = _mod
spec.loader.exec_module(_mod)

_PREFIX = "2027-01-01 20:53:42,478 INFO  [pci-reconcile-ddl] d.n.service.vectors.PciReconciler [cid=- tenant=- session=-] - "


def _start(letter: str, index: str, by_id: bool) -> str:
    return (f"{_PREFIX}event=pci_build_start leaf=nexus.chunks_m0a90d9bc_t_37a8eec1ce19687d index={index} "
            f"collection=knowledge__bootw-{letter}__bge-base-en-v15-768__v1 by_id={str(by_id).lower()} gate2={str(by_id).lower()}\n")


def _terminated(count: int, reason: str = "data_move_on_complete", move: str = "rdr229-swap-chunks") -> str:
    return f"{_PREFIX}event=pci_builders_terminated count={count} reason={reason} move={move}\n"


def _not_done(index: str) -> str:
    return (f"{_PREFIX}event=pci_index_build_not_done leaf=nexus.chunks_m0a90d9bc_t_37a8eec1ce19687d index={index} "
            f"outcome=CONNECTION_LOST\n")


def _failed(index: str) -> str:
    return (f"{_PREFIX}event=pci_ddl_failed op=build index={index} leaf=nexus.chunks_m0a90d9bc_t_37a8eec1ce19687d "
            f'sqlstate=57P01 cause="FATAL: terminating connection due to administrator command"\n')


_NAME = {"a": "pci_212c", "b": "pci_a54d", "c": "pci_6dfc", "d": "pci_446a", "e": "pci_0202", "f": "pci_6cbc",
         "g": "pci_310f"}
_ID = {"a": "pci_825d", "b": "pci_328e", "c": "pci_0d2c", "d": "pci_504c", "e": "pci_5e0a", "f": "pci_df0d",
       "g": "pci_9ba1"}

#: qwent-fix2-1, green: a-c built in the name family before gate 2 and in the id family after it, d-g id only. The
#: migrator's count=0 terminations are in every boot's log and end nothing.
_HEALTHY = ([_terminated(0, "schema_changesets_pending", "-")] + [_start(x, _NAME[x], False) for x in "abc"]
            + [_terminated(0)] + [_start(x, _ID[x], True) for x in "abcdefg"])
#: chas-pre-2: e's name build pci_020222f5 ended by the chunks swap (count=3, 57P01, CONNECTION_LOST), then e built once
#: in the id family as pci_5e0a. Each family of each collection started at most once.
_PRE2 = ([_start(x, _NAME[x], False) for x in "abcde"]
         + [_terminated(3), _failed(_NAME["e"]), _not_done(_NAME["e"])] + [_start(x, _ID[x], True) for x in "abcdefg"])
#: qwent-amp-2 as the engine logged it, over both boots: g's name build ended (57P01) and started again 10 min later.
_AMP2 = ([_start(x, _NAME[x], False) for x in "abcdefg"]
         + [_terminated(1), _failed(_NAME["g"]), _not_done(_NAME["g"]), _start("g", _NAME["g"], False)])
#: B.json: name builds only; gate 2 never opened before idle.
_NO_ID = [_start(x, _NAME[x], False) for x in "abcdefg"]


def test_a_healthy_leg_b_builds_each_family_once_and_passes() -> None:
    got = _mod.count_builds(_HEALTHY)
    assert got["ok"], got["why"]
    assert got["id_family_builds"] == 7 and got["built_more_than_once"] == []
    assert got["collections"]["knowledge__bootw-a__bge-base-en-v15-768__v1"] == {
        "builds": 2, "by_name": 1, "by_id": 1, "ddl_failed": 0, "indexes": [_NAME["a"], _ID["a"]]}
    assert got["ended_without_completing"] == []


def test_the_qwent_amp_2_shape_is_a_name_index_built_twice() -> None:
    got = _mod.count_builds(_AMP2 + [_start(x, _ID[x], True) for x in "abcdefg"])
    g = "knowledge__bootw-g__bge-base-en-v15-768__v1"
    assert not got["ok"] and got["built_more_than_once"] == [g]
    assert got["collections"][g]["by_name"] == 2 and got["collections"][g]["ddl_failed"] == 1
    assert "built more than once" in got["why"][0] and _NAME["g"] in got["why"][0]


def test_the_chas_pre_2_shape_is_a_build_ended_without_completing_though_no_family_started_twice() -> None:
    got = _mod.count_builds(_PRE2)
    assert got["built_more_than_once"] == [] and got["id_family_builds"] == 7    # the per-family count alone passes it
    assert not got["ok"]
    assert [e["how"] for e in got["ended_without_completing"]] == [
        "pci_builders_terminated count=3 reason=data_move_on_complete move=rdr229-swap-chunks",
        "pci_ddl_failed sqlstate=57P01", "pci_index_build_not_done outcome=CONNECTION_LOST"]
    assert got["why"][0].startswith("builds ended without completing (engine log): pci_builders_terminated count=3")
    assert "knowledge__bootw-e__" in got["why"][0] and "per collection" in got["rule"]


def test_the_b_json_shape_is_no_id_family_build() -> None:
    got = _mod.count_builds(_NO_ID)
    assert not got["ok"] and got["id_family_builds"] == 0 and got["built_more_than_once"] == []
    assert got["why"] == ["no id-family index was built before idle (engine log: no pci_build_start by_id=true)"]


def test_with_pg_down_an_in_flight_index_may_start_once_more_and_no_more() -> None:
    once = _HEALTHY + [_start("c", _NAME["c"], False)]
    assert _mod.count_builds(once, [_NAME["c"]])["ok"]
    assert not _mod.count_builds(once)["ok"]                      # PG kept up: the same shape is a rebuild
    assert _mod.count_builds(once + [_not_done(_NAME["c"])], [_NAME["c"]])["ok"]   # its loss is the expected one
    twice = once + [_start("c", _NAME["c"], False)]
    assert _mod.count_builds(twice, [_NAME["c"]])["built_more_than_once"] == ["knowledge__bootw-c__bge-base-en-v15-768__v1"]
    # the allowance is for that family only: a second id build of c is still a rebuild
    assert not _mod.count_builds(_HEALTHY + [_start("c", _ID["c"], True)], [_NAME["c"]])["ok"]


def _leg_b(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, upgrade_lines: list[str], resume_lines: list[str],
           mode: str = "graceful") -> tuple[int, dict]:
    """``main`` on a restart leg with the real ``boot_new`` and ``measure_boot`` stubbed: both boots' progress view says
    the resume was clean (the qwent-amp-2 report), so only the engine log's lines differ between cases."""
    jar = tmp_path / "nexus-service.jar"
    jar.write_bytes(b"x")
    first = [{"index": _NAME[x], "pid": 10 + i, "left_progress": True} for i, x in enumerate("ab")] + [
        {"index": _NAME["c"], "pid": 12, "left_progress": False}]

    def measure(_inst, _a, _env, label: str, _base: str) -> dict:  # noqa: ANN001
        if label == "upgrade":
            return {"label": "upgrade", "reached_ready": True, "restarted_mid_queue_s": 40.0, "restart_lsn": "0/10",
                    "pci_builds": first, "index_backends_after_stop": [{"pid": 12}],
                    "phases": {"migrate": {"wal_bytes": 3}, "ready": {"wal_bytes": 4}},
                    "_build_log_lines": upgrade_lines}
        return {"label": label, "reached_ready": True, "pci_builds": [{"index": _NAME["c"], "pid": 12, "left_progress": True}],
                "_adopted_lines": [f"event=pci_anchor_adopted index={_NAME['c']}"],
                "phases": {"migrate": {"wal_bytes": 3}, "ready": {"wal_bytes": 4}}, "_build_log_lines": resume_lines}

    def build_old_state(_inst, a, *_r) -> None:  # noqa: ANN001
        a._before = {}  # noqa: SLF001 - the real one records the indexes before the upgrade

    monkeypatch.setattr(_mod, "build_old_state", build_old_state)
    monkeypatch.setattr(_mod, "refresh_old_bundle", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod, "measure_boot", measure)
    monkeypatch.setattr(_mod, "jar_identity", lambda _j: "sha")
    setattr_in(monkeypatch, _mod, "subprocess.run", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod.Install, "pgdata", property(lambda self: tmp_path / "pgdata"))
    monkeypatch.setattr(_mod.Install, "checkpoint_lsn", lambda self: "0/1")
    out = tmp_path / "report.json"
    rc = _mod.main(["--restart-mid-queue", "3", "--restart-mode", mode, "--new-jar", str(jar),
                    "--work", str(tmp_path / "work"), "--json", str(out)])
    return rc, json.loads(out.read_text(encoding="utf-8"))


def test_leg_b_fails_the_qwent_amp_2_log_that_the_progress_view_passed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    upgrade, resume = _AMP2[:3], _AMP2[3:] + [_start(x, _ID[x], True) for x in "abcdefg"]
    rc, report = _leg_b(monkeypatch, tmp_path, upgrade, resume)
    assert report["resume"]["resume_ok"] is True            # the old rule passed it
    assert rc == 1 and report["verdict"] == "log-count-red"
    assert report["log_builds"]["built_more_than_once"] == ["knowledge__bootw-g__bge-base-en-v15-768__v1"]
    assert "built more than once" in report["error"]


def test_leg_b_fails_the_chas_pre_2_log_with_a_build_ended_and_redone_in_the_id_family(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rc, report = _leg_b(monkeypatch, tmp_path, _PRE2[:3], _PRE2[3:])
    assert report["resume"]["resume_ok"] is True
    assert report["log_builds"]["built_more_than_once"] == []
    assert rc == 1 and report["verdict"] == "log-count-red" and "ended without completing" in report["error"]
    assert report["log_builds"]["rule"] == _mod.count_builds([])["rule"]


def test_leg_b_fails_the_b_json_log_with_no_id_family_build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rc, report = _leg_b(monkeypatch, tmp_path, _NO_ID[:3], _NO_ID[3:])
    assert report["resume"]["resume_ok"] is True
    assert rc == 1 and report["verdict"] == "log-count-red" and "no id-family index" in report["error"]


def test_leg_b_passes_a_healthy_log_and_reports_the_count(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rc, report = _leg_b(monkeypatch, tmp_path, _HEALTHY[:3], _HEALTHY[3:])
    assert rc == 0, report
    assert report["verdict"] == "measured"      # no ceiling given
    assert report["log_builds"]["ok"] and report["log_builds"]["id_family_builds"] == 7


# ── the idle rule waits for the id family on a resume boot, and the lines come from the real log reader ──


class _Inst:
    """The two reads the idle rule makes: the HNSW indexes and the count of valid id-family indexes."""

    def __init__(self, indexes: list[tuple[str, str, bool]], id_family: int) -> None:
        self.indexes, self.id_family = indexes, id_family

    def sql(self, q: str) -> list[list[str]]:
        assert "collection_id =" in q, q
        return [[str(self.id_family)]]


class _Logs:
    def lines(self, *needles: str) -> list[str]:
        return ["event=pci_reconcile_pass ran_to_end=true builds=7"] if "event=pci_reconcile_pass" in needles else []


def _rule(monkeypatch: pytest.MonkeyPatch, label: str, restart: int, id_family: int) -> tuple[bool, list[int]]:
    names = [(f"pci_n{i}", "1", True) for i in range(7)]
    monkeypatch.setattr(_mod, "hnsw_indexes", lambda inst: inst.indexes)
    monkeypatch.setattr(_mod, "reconcile_pass_did_work", lambda lines: bool(lines))
    a = types.SimpleNamespace(reconcile_wait=True, collections=7, restart_mid_queue=restart)
    extra, missing = _mod.idle_pci_rule(a, label, _Logs(), _Inst(names, id_family))
    return extra(), list(missing)


def test_a_resume_boot_is_not_idle_on_the_name_indexes_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _rule(monkeypatch, "resume", 3, 0) == (False, [7])      # seven valid name indexes meet the old count: idle fired here before
    assert _rule(monkeypatch, "resume", 3, 6) == (False, [1])
    assert _rule(monkeypatch, "resume", 3, 7) == (True, [])
    assert _rule(monkeypatch, "reboot", 0, 0) == (True, [])        # leg A keeps its rule
    assert _rule(monkeypatch, "upgrade", 3, 0) == (True, [])       # the upgrade boot of a restart leg is stopped mid-queue, never idle


def test_a_resume_boot_that_never_gets_its_id_indexes_is_a_log_count_red(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boot_new(_inst, _a, _env, _rep) -> None:  # noqa: ANN001
        raise _mod.IdIndexesNeverBuilt("new engine (resume): 7 of 7 large collections had no valid id-family index")

    jar = tmp_path / "nexus-service.jar"
    jar.write_bytes(b"x")
    monkeypatch.setattr(_mod, "build_old_state", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod, "refresh_old_bundle", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod, "boot_new", boot_new)
    monkeypatch.setattr(_mod, "jar_identity", lambda _j: "sha")
    setattr_in(monkeypatch, _mod, "subprocess.run", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod.Install, "pgdata", property(lambda self: tmp_path / "pgdata"))
    out = tmp_path / "report.json"
    rc = _mod.main(["--restart-mid-queue", "3", "--new-jar", str(jar), "--work", str(tmp_path / "work"), "--json", str(out)])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 1 and report["verdict"] == "log-count-red" and "id-family index" in report["error"]


def test_the_build_lines_come_from_this_boots_engine_log_in_order(tmp_path: Path) -> None:
    """``build_log_lines`` through the real ``LogWatch``: the lines written after the watch began, every needle, in log order; a line of
    the previous incarnation (before the offset) and other events are left out, and a rotated (new) file is read from its start."""
    logs = tmp_path / "logs"
    logs.mkdir()
    jar_log = logs / "storage_service_jar.log"
    jar_log.write_text(_start("a", _NAME["a"], False), encoding="utf-8")            # the previous boot's build
    watch = _mod.LogWatch(tmp_path)
    with jar_log.open("a", encoding="utf-8") as f:
        f.writelines([_start("g", _NAME["g"], False), f"{_PREFIX}event=pci_sweep added=1\n", _terminated(1), _failed(_NAME["g"]),
                      _not_done(_NAME["g"]), _start("g", _NAME["g"], False)])
    got = _mod.build_log_lines(watch)
    assert [ln.split(" - ")[1].split()[0] for ln in got] == [
        "event=pci_build_start", "event=pci_builders_terminated", "event=pci_ddl_failed", "event=pci_index_build_not_done", "event=pci_build_start"]
    assert _mod.count_builds(got)["built_more_than_once"] == ["knowledge__bootw-g__bge-base-en-v15-768__v1"]

    jar_log.unlink()                                                                  # the supervisor rotates the log at spawn
    jar_log.write_text(_start("b", _ID["b"], True), encoding="utf-8")
    assert [ln for ln in _mod.build_log_lines(watch)] == [_start("b", _ID["b"], True)]
