# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-c3y18.12: the upgrade-boot write harness gives an old install the PG bundle a real upgrade would.

Legs B and C start from 7.76.0, whose bundle has no pg_background. The harness boots the new engine on that bundle
without ``nx upgrade``, so every RDR-229 move parks "pg_background is not installed" and the chunk stamp that the PCI
count now depends on never runs (T2 nexus/cut-0.1.208-step3h-parked-moves-2026-12-07). The harness runs the bundle
refresh a real upgrade runs, before the measured boot, when the old bundle lacks pg_background. These pin the
decisions without a cluster or a download: when it runs, where the WAL baseline is taken, what the report records,
and that a refresh that does not give the install pg_background is a harness error rather than a red leg.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

from nexus import engine_version
from nexus.daemon import pg_bundle_refresh, replace_quiesce
from nexus.db import pg_bundle
from nexus.engine_version import REQUIRED_ENGINE_VERSION
from tests._module_seam import setattr_in

_REPO = Path(__file__).parent.parent.parent
_SCRIPT = _REPO / "scripts" / "upgrade_boot_writes.py"

spec = importlib.util.spec_from_file_location("upgrade_boot_writes_bundle_under_test", _SCRIPT)
_mod = importlib.util.module_from_spec(spec)
sys.modules["upgrade_boot_writes_bundle_under_test"] = _mod
spec.loader.exec_module(_mod)

_OLD_TAG = "engine-service-v0.1.156"
_PIN = "engine-service-v" + ".".join(str(p) for p in REQUIRED_ENGINE_VERSION)   # follows the pin, never a literal


def _lay_bundle(config: Path, *, sha: str, tag: str | None, pg_background: bool) -> None:
    """The files of an extracted install the snapshot reads: the extraction marker, the archive sidecar, the control file."""
    root = config / "pg-bundle"
    ext = root / "bundle" / "share" / "postgresql" / "extension"
    ext.mkdir(parents=True, exist_ok=True)
    (ext / "vector.control").write_text("x", encoding="utf-8")
    pgb = ext / "pg_background.control"
    if pg_background:
        pgb.write_text("x", encoding="utf-8")
    elif pgb.exists():
        pgb.unlink()
    (root / ".nx_bundle_extracted").write_text(f"sha256={sha}\n", encoding="utf-8")
    (config / "service").mkdir(parents=True, exist_ok=True)
    side = config / "service" / "nexus-pg.meta.json"
    if tag is None:
        side.unlink(missing_ok=True)
    else:
        side.write_text(json.dumps({"tag": tag, "sha256": sha}), encoding="utf-8")


class _Inst:
    """An old install whose cluster is stopped: the LSN it reports depends on whether the refresh has happened."""

    def __init__(self, config: Path, events: list[str], *, after_lsn: str = "0/AAA") -> None:
        self.config_dir = config
        self.events = events
        self.after_lsn = after_lsn

    def checkpoint_lsn(self) -> str:
        self.events.append("checkpoint")
        return self.after_lsn if "refresh" in self.events else "0/AAA"


def _args(**over) -> types.SimpleNamespace:  # noqa: ANN003
    return types.SimpleNamespace(**{"bundle_refresh": True, "bundle_tag": None, "prev_client": "7.76.0", **over})


def _fake_refresh(monkeypatch: pytest.MonkeyPatch, config: Path, events: list[str], *, gives_pg_background: bool = True,
                  result: dict | None = None, seen: list | None = None, laid_tag: str = _PIN,
                  laid_sha: str = "NEW") -> None:
    def run(cmd, env, **kw):  # noqa: ANN001, ANN003
        events.append("refresh")
        if seen is not None:
            seen.append((cmd, env, kw))
        if gives_pg_background:
            _lay_bundle(config, sha=laid_sha, tag=laid_tag, pg_background=True)
        return "uv noise\n" + json.dumps(result or {"refreshed": True, "problem": None, "next_step": ""}) + "\n"

    monkeypatch.setattr(_mod, "run", run)


def test_snapshot_names_the_marker_the_archive_tag_and_pg_background(tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="abc", tag=_OLD_TAG, pg_background=False)
    assert _mod.bundle_snapshot(tmp_path) == {
        "pg_background": False, "extract_marker": "sha256=abc", "archive_tag": _OLD_TAG, "archive_sha256": "abc"}
    _lay_bundle(tmp_path, sha="def", tag=_PIN, pg_background=True)
    snap = _mod.bundle_snapshot(tmp_path)
    assert snap["pg_background"] is True and snap["extract_marker"] == "sha256=def" and snap["archive_tag"] == _PIN


def test_snapshot_of_an_install_without_a_sidecar_or_marker_says_none_not_a_guess(tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="abc", tag=None, pg_background=False)
    (tmp_path / "pg-bundle" / ".nx_bundle_extracted").unlink()
    assert _mod.bundle_snapshot(tmp_path) == {
        "pg_background": False, "extract_marker": None, "archive_tag": None, "archive_sha256": None}


def test_a_bundle_without_pg_background_is_refreshed_before_the_baseline_is_read(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    events: list[str] = []
    seen: list = []
    _fake_refresh(monkeypatch, tmp_path, events, seen=seen)
    inst = _Inst(tmp_path, events, after_lsn="0/AAA")
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    _mod.refresh_old_bundle(inst, _args(), {"NEXUS_CONFIG_DIR": str(tmp_path), "NX_LOCAL": "1"}, rep)
    r = rep.bundle_refresh
    assert r["ran"] is True and r["tag"] == _PIN
    assert r["before"]["pg_background"] is False and r["before"]["extract_marker"] == "sha256=OLD"
    assert r["after"]["pg_background"] is True and r["after"]["extract_marker"] == "sha256=NEW"
    # The baseline is read after the refresh, on the stopped cluster: its WAL is never counted against --ceiling-boot.
    assert events.index("refresh") < len(events) - 1 and events[-1] == "checkpoint"
    assert rep.checkpoint_lsn == "0/AAA" and r["checkpoint_lsn_before"] == "0/AAA" and r["checkpoint_lsn_after"] == "0/AAA"
    assert r["refresh_wal_bytes"] == 0
    cmd, env, kw = seen[0]
    assert cmd[:4] == ["uv", "run", "--project", str(_REPO)] and cmd[-2:] == [_PIN, str(tmp_path)]
    assert env["NEXUS_CONFIG_DIR"] == str(tmp_path) and env["NX_LOCAL"] == "1" and kw["cwd"] == _REPO


def test_wal_from_a_refresh_on_a_stopped_cluster_is_a_harness_error_and_stays_in_the_report(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # PG is stopped, so any WAL means the baseline of the measured boot is not the old install's.
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    events: list[str] = []
    _fake_refresh(monkeypatch, tmp_path, events)
    inst = _Inst(tmp_path, events, after_lsn="0/BBB")
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    with pytest.raises(_mod.HarnessError, match=f"wrote {0xBBB - 0xAAA} bytes of WAL"):
        _mod.refresh_old_bundle(inst, _args(), {}, rep)
    assert rep.bundle_refresh["refresh_wal_bytes"] == 0xBBB - 0xAAA


def test_an_archive_of_another_tag_than_the_one_asked_for_is_a_harness_error(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    _fake_refresh(monkeypatch, tmp_path, [], laid_tag="engine-service-v0.1.190")   # pg_background present, wrong tag
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    with pytest.raises(_mod.HarnessError, match="asked for " + _PIN):
        _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(), {}, rep)
    assert rep.bundle_refresh["after"]["archive_tag"] == "engine-service-v0.1.190"


def test_a_pg17_old_install_is_checked_against_the_release_its_bundle_comes_from(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # nexus-lyfv5: past 1.0.0 a PostgreSQL 17 install takes the held tag engine-service-v1.0.2's bundle, not the pin's.
    monkeypatch.setattr(engine_version, "REQUIRED_ENGINE_VERSION", (1, 0, 3))
    (tmp_path / "postgres").mkdir()
    (tmp_path / "postgres" / "PG_VERSION").write_text("17\n", encoding="utf-8")
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    events: list[str] = []
    _fake_refresh(monkeypatch, tmp_path, events, laid_tag="engine-service-v1.0.2")
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    _mod.refresh_old_bundle(_Inst(tmp_path, events), _args(), {}, rep)
    assert rep.bundle_refresh["tag"] == "engine-service-v1.0.3" and rep.bundle_refresh["ran"] is True


def test_an_install_with_no_sidecar_after_the_refresh_is_not_taken_for_the_asked_tag(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)

    def run(cmd, env, **kw):  # noqa: ANN001, ANN003
        _lay_bundle(tmp_path, sha="NEW", tag=None, pg_background=True)
        return json.dumps({"refreshed": True, "problem": None, "next_step": ""}) + "\n"

    monkeypatch.setattr(_mod, "run", run)
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    with pytest.raises(_mod.HarnessError, match="asked for"):
        _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(), {}, rep)


def test_a_bundle_with_pg_background_but_another_digest_is_swapped_as_nx_upgrade_swaps_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Leg A (8.6.0): its bundle has pg_background but is not the pinned archive. nx upgrade swaps on the digest, so
    # the harness runs the refresh instead of leaving it alone for having pg_background.
    _lay_bundle(tmp_path, sha="OLD", tag="engine-service-v0.1.200", pg_background=True)
    events: list[str] = []
    seen: list = []
    _fake_refresh(monkeypatch, tmp_path, events, seen=seen)
    rep = _mod.Report(prev_client="8.6.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    _mod.refresh_old_bundle(_Inst(tmp_path, events), _args(prev_client="8.6.0"), {}, rep)
    r = rep.bundle_refresh
    assert len(seen) == 1 and r["ran"] is True and r["tag"] == _PIN
    assert r["before"]["pg_background"] is True and r["before"]["extract_marker"] == "sha256=OLD"
    assert r["after"]["extract_marker"] == "sha256=NEW" and r["after"]["archive_tag"] == _PIN
    assert "differs" in r["reason"]


def test_a_bundle_already_the_pinned_one_is_recorded_not_run_when_nx_upgrade_swaps_nothing(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="SAME", tag=_PIN, pg_background=True)
    events: list[str] = []
    seen: list = []
    _fake_refresh(monkeypatch, tmp_path, events, seen=seen, laid_sha="SAME",
                  result={"refreshed": False, "problem": None, "next_step": ""})
    rep = _mod.Report(prev_client="8.6.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    _mod.refresh_old_bundle(_Inst(tmp_path, events), _args(prev_client="8.6.0"), {}, rep)
    r = rep.bundle_refresh
    assert len(seen) == 1, "the decision is prepare_refresh's, so the child runs even when the bundle has pg_background"
    assert r["ran"] is False and r["reason"].startswith("already current")
    assert r["before"] == r["after"] and r["after"]["pg_background"] is True and rep.checkpoint_lsn == "0/AAA"


def test_a_bundle_with_pg_background_is_left_alone_under_no_bundle_refresh(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="OLD", tag="engine-service-v0.1.200", pg_background=True)
    monkeypatch.setattr(_mod, "run", lambda *a, **k: pytest.fail("refreshed despite --no-bundle-refresh"))
    rep = _mod.Report(prev_client="8.6.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(bundle_refresh=False), {}, rep)
    r = rep.bundle_refresh
    assert r["ran"] is False and "--no-bundle-refresh" in r["reason"] and "parks" not in r["reason"]


def test_no_bundle_refresh_keeps_the_old_no_refresh_boot_and_says_so(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    monkeypatch.setattr(_mod, "run", lambda *a, **k: pytest.fail("refreshed despite --no-bundle-refresh"))
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(bundle_refresh=False), {}, rep)
    r = rep.bundle_refresh
    assert r["ran"] is False and "--no-bundle-refresh" in r["reason"] and r["after"]["pg_background"] is False


def test_a_refresh_that_leaves_no_pg_background_is_a_harness_error_not_a_red_leg(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    _fake_refresh(monkeypatch, tmp_path, [], gives_pg_background=False,
                  result={"refreshed": False, "problem": "held back: the engine is busy", "next_step": ""})
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    with pytest.raises(_mod.HarnessError, match="held back: the engine is busy"):
        _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(), {}, rep)
    assert rep.bundle_refresh["result"]["problem"] and rep.bundle_refresh["after"]["pg_background"] is False   # kept for the report


def test_no_problem_reported_but_no_pg_background_after_is_still_a_harness_error(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The ``or not after["pg_background"]`` half of the check: a child that reports success and swaps nothing."""
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    _fake_refresh(monkeypatch, tmp_path, [], gives_pg_background=False,
                  result={"refreshed": False, "problem": None, "next_step": ""})
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    with pytest.raises(_mod.HarnessError, match="no problem reported"):
        _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(), {}, rep)
    assert rep.bundle_refresh["after"]["pg_background"] is False


def test_a_refresh_that_reports_a_problem_fails_even_if_the_files_changed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    _fake_refresh(monkeypatch, tmp_path, [], result={"refreshed": False, "problem": "swap refused", "next_step": ""})
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    with pytest.raises(_mod.HarnessError, match="swap refused"):
        _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(), {}, rep)


def test_the_bundle_tag_is_the_one_this_client_pins_unless_the_flag_names_another(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert _mod.default_bundle_tag() == "engine-service-v" + ".".join(str(p) for p in REQUIRED_ENGINE_VERSION)
    _lay_bundle(tmp_path, sha="OLD", tag=_OLD_TAG, pg_background=False)
    seen: list = []
    _fake_refresh(monkeypatch, tmp_path, [], seen=seen, laid_tag="engine-service-v0.1.190")
    rep = _mod.Report(prev_client="7.76.0", new_jar="j", rows_per_collection=1, checkpoint_lsn="0/AAA")
    _mod.refresh_old_bundle(_Inst(tmp_path, []), _args(bundle_tag="engine-service-v0.1.190"), {}, rep)
    assert seen[0][0][-2] == "engine-service-v0.1.190" and rep.bundle_refresh["tag"] == "engine-service-v0.1.190"


def test_the_child_prints_the_refresh_result_as_its_last_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    """Run the child's own code with the nexus refresh functions replaced: its names exist and its output parses."""
    calls: list = []

    class _Shared:
        def __init__(self, config, restart_after=True) -> None:  # noqa: ANN001
            calls.append(("shared", config, restart_after))

        def __enter__(self):  # noqa: ANN204
            return self

        def __exit__(self, *_a) -> None:  # noqa: ANN002
            return None

        def guard(self, what):  # noqa: ANN001, ANN201
            return what

    monkeypatch.setattr(pg_bundle_refresh, "prepare_refresh", lambda tag, config: calls.append(("prepare", tag, config)) or "PREP")
    monkeypatch.setattr(pg_bundle_refresh, "apply_refresh", lambda prep, config, q: calls.append(("apply", prep, q))
                        or pg_bundle_refresh.BundleRefresh(refreshed=True))
    monkeypatch.setattr(replace_quiesce, "SharedQuiesce", _Shared)
    monkeypatch.setattr(pg_bundle, "discard_staging", lambda root: calls.append(("discard", root)))
    monkeypatch.setattr(sys, "argv", ["-c", _PIN, str(tmp_path)])
    exec(compile(_mod.BUNDLE_REFRESH_CHILD, "<child>", "exec"), {"__name__": "__main__"})  # noqa: S102
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert json.loads(last) == {"refreshed": True, "problem": None, "next_step": ""}
    assert ("prepare", _PIN, tmp_path) in calls and ("apply", "PREP", "pg_bundle") in calls
    assert ("shared", tmp_path, False) in calls, "nothing may start after the swap: the harness's own boot is the next start"
    assert ("discard", tmp_path / "pg-bundle") in calls


def test_the_child_discards_staging_even_when_apply_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The finally of the child: a staged tree is hundreds of megabytes, and an apply that raises must not leave it."""
    discarded: list = []

    class _Shared:
        def __init__(self, config, restart_after=True) -> None:  # noqa: ANN001
            pass

        def __enter__(self):  # noqa: ANN204
            return self

        def __exit__(self, *_a) -> None:  # noqa: ANN002
            return None

        def guard(self, what):  # noqa: ANN001, ANN201
            return what

    def boom(prep, config, q):  # noqa: ANN001, ANN202
        raise RuntimeError("apply blew up")

    monkeypatch.setattr(pg_bundle_refresh, "prepare_refresh", lambda tag, config: "PREP")
    monkeypatch.setattr(pg_bundle_refresh, "apply_refresh", boom)
    monkeypatch.setattr(replace_quiesce, "SharedQuiesce", _Shared)
    monkeypatch.setattr(pg_bundle, "discard_staging", lambda root: discarded.append(root))
    monkeypatch.setattr(sys, "argv", ["-c", _PIN, str(tmp_path)])
    with pytest.raises(RuntimeError, match="apply blew up"):
        exec(compile(_mod.BUNDLE_REFRESH_CHILD, "<child>", "exec"), {"__name__": "__main__"})  # noqa: S102
    assert discarded == [tmp_path / "pg-bundle"]


def test_main_refreshes_after_the_old_state_and_before_the_new_boot_and_records_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    order: list[str] = []
    jar = tmp_path / "nexus-service.jar"
    jar.write_bytes(b"x")

    def refresh(inst, a, env, rep) -> None:  # noqa: ANN001
        order.append("refresh")
        rep.bundle_refresh = {"ran": True, "tag": _PIN}

    def boot(inst, a, env, rep) -> None:  # noqa: ANN001
        order.append("boot")
        rep.boots = [{"label": "upgrade", "reached_ready": True}]

    monkeypatch.setattr(_mod, "build_old_state", lambda *_a, **_k: order.append("old"))
    monkeypatch.setattr(_mod, "refresh_old_bundle", refresh)
    monkeypatch.setattr(_mod, "boot_new", boot)
    monkeypatch.setattr(_mod, "jar_identity", lambda _j: "sha")
    setattr_in(monkeypatch, _mod, "subprocess.run", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod.Install, "pgdata", property(lambda self: tmp_path / "pgdata"))
    out = tmp_path / "report.json"
    rc = _mod.main(["--new-jar", str(jar), "--work", str(tmp_path / "work"), "--json", str(out), "--no-second-boot"])
    assert rc == 0 and order == ["old", "refresh", "boot"]
    assert json.loads(out.read_text(encoding="utf-8"))["bundle_refresh"] == {"ran": True, "tag": _PIN}


def test_prepare_only_boots_nothing_new_and_refreshes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(_mod, "build_old_state", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod, "refresh_old_bundle", lambda *_a, **_k: pytest.fail("refreshed in --prepare-only"))
    monkeypatch.setattr(_mod.Install, "pgdata", property(lambda self: tmp_path / "pgdata"))
    assert _mod.main(["--prepare-only", "--work", str(tmp_path / "work")]) == 0


def test_the_flags_parse_and_default_to_the_refresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list = []
    jar = tmp_path / "nexus-service.jar"
    jar.write_bytes(b"x")
    monkeypatch.setattr(_mod, "build_old_state", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod, "refresh_old_bundle", lambda inst, a, env, rep: seen.append((a.bundle_refresh, a.bundle_tag)))
    monkeypatch.setattr(_mod, "boot_new", lambda inst, a, env, rep: setattr(rep, "boots", [{"label": "upgrade", "reached_ready": True}]))
    monkeypatch.setattr(_mod, "jar_identity", lambda _j: "sha")
    setattr_in(monkeypatch, _mod, "subprocess.run", lambda *_a, **_k: None)
    monkeypatch.setattr(_mod.Install, "pgdata", property(lambda self: tmp_path / "pgdata"))
    base = ["--new-jar", str(jar), "--no-second-boot"]
    _mod.main([*base, "--work", str(tmp_path / "w1")])
    _mod.main([*base, "--work", str(tmp_path / "w2"), "--no-bundle-refresh", "--bundle-tag", "engine-service-v0.1.190"])
    assert seen == [(True, None), (False, "engine-service-v0.1.190")]


_TAG = "30f3f98dfb2d6216407cf324f9e305db84d2a468"


def test_the_identity_check_binds_the_tag_built_jar_whatever_this_branchs_head_is() -> None:
    """The rerun runs this branch's harness (HEAD is not the tag) with --new-jar-commit <tag sha>: the check compares the
    jar's own build_ref stamp to that sha and never to HEAD, so a jar built in the tag tree passes without git."""
    def no_git(_c: str) -> None:
        raise AssertionError("a jar stamped with the tag commit needs no tree comparison")

    v = _mod.jar_identity_verdict(_TAG, _mod.build_commit("30f3f98dfb+a1b2c3"), no_git)
    assert v["ok"] and v["how"] == "same commit"
    # A jar built on this branch's HEAD, not the tag, is refused when the engine trees differ.
    other = _mod.jar_identity_verdict(_TAG, _mod.build_commit("4b1a647efc+a1b2c3"), lambda c: "tree-" + c[:4])
    assert not other["ok"] and other["how"] == "different engine"
