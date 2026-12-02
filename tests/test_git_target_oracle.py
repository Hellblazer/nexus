# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``target`` rule's oracle and its routing-log lines (RDR-260 Phase 1 and the Phase 2 soak, nexus-h0krx.2).

Split out of ``tests/test_git_target_unit.py``, which went over the test-file size cap. The ``world`` and ``target_guard``
fixtures and the ``SCRIPTS`` path come from that module; the tests here are the oracle's snapshot and compare, its silent
exits, and the lines the gate and the stop hook write to the routing log.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time

import pytest

from tests import _git_target_repos as R
from tests.hooks.audience_harness import plain_home
from tests.test_git_target_unit import SCRIPTS, target_guard, world  # noqa: F401 -- fixtures; importing the module puts the routing directory on sys.path

import _git_target as G  # noqa: E402
import _git_target_oracle as O  # noqa: E402
import _git_target_resolver as RS  # noqa: E402


# ---- the oracle -------------------------------------------------------------------------------------------------------------------


def _git_runner(layout: R.Layout):
    def run(cwd: str, *args: str) -> str:
        return R.git(cwd, *args).stdout

    return run


def test_the_oracle_stores_a_snapshot_then_reports_a_change_naming_the_stored_command(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    import _audience as aud  # noqa: PLC0415

    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", home)
    run = _git_runner(layout)
    p = str(layout.primary)
    assert O.compare_and_store(p, run, "git status", "s1", "target") is None, "the first snapshot has nothing to compare with"
    assert O.compare_and_store(p, run, "git log", "s1", "target") is None, "nothing changed"
    (layout.primary / "f.txt").write_text("edited by a command\n", encoding="utf-8")
    line = O.compare_and_store(p, run, "git log -1", "s2", "target", legacy="allow")
    assert line is not None and "status" in line["changed"] and line["candidate_command"] == "git log"
    assert line["old_scan"] == "allow" and line["candidate_session"] == "s1"
    R.git(layout.primary, "commit", "-q", "-am", "by the main session")
    line = O.compare_and_store(p, run, "git diff", "s2", "target")
    assert line is not None and {"head", "index", "refs"} <= set(line["changed"])
    log = pathlib.Path(home) / ".config" / "nexus" / O.DIRNAME / "oracle.log"
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2


def test_the_oracle_status_takes_no_index_lock(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    import _audience as aud  # noqa: PLC0415

    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", home)
    seen: list[tuple[str, ...]] = []

    def run(cwd: str, *args: str) -> str:
        seen.append(args)
        return R.git(cwd, *args).stdout

    O.take(str(layout.primary), run)
    assert ("--no-optional-locks", "status", "--porcelain") in seen
    assert len(seen) == 5, "five git spawns and two file reads, as RDR-260 counts the oracle's cost"
    assert not (layout.common / "index.lock").exists()


def test_a_stored_snapshot_of_another_format_is_replaced_and_noted(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    import _audience as aud  # noqa: PLC0415

    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", home)
    run = _git_runner(layout)
    p = str(layout.primary)
    O.compare_and_store(p, run, "x", "s", "target")
    _folder, path = O._paths(p)
    stored = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    stored["format"] = 999
    pathlib.Path(path).write_text(json.dumps(stored), encoding="utf-8")
    line = O.compare_and_store(p, run, "y", "s", "target")
    assert line is not None and line["event"] == "format-skew"
    assert json.loads(pathlib.Path(path).read_text(encoding="utf-8"))["format"] == O.FORMAT


def test_the_oracle_at_stop_runs_only_under_target(tmp_path: pathlib.Path, monkeypatch) -> None:
    plain = R.build(tmp_path / "plain", settings=None)
    target = R.build(tmp_path / "target", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    import _audience as aud  # noqa: PLC0415

    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", home)
    folder = pathlib.Path(home) / ".config" / "nexus" / O.DIRNAME
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(plain.primary))
    O.at_stop({"cwd": str(plain.primary), "session_id": "s"})
    assert not folder.exists(), "no snapshot under the seatbelt"
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(target.primary))
    O.at_stop({"cwd": str(target.primary), "session_id": "s"})
    assert len(list(folder.glob("*.json"))) == 1, "one snapshot under target"
    O.at_stop({"cwd": "/nonexistent-dir-for-the-test", "session_id": "s"})  # never raises


def test_the_shim_compares_at_a_subagent_stop_and_cannot_change_its_outcome(tmp_path: pathlib.Path) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    code = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "import _audience\n"
        f"_audience._ACCOUNT_HOME_OVERRIDE = {home!r}\n"
        "import nx_hook_shim as shim\n"
        "shim._compare_primary_at_stop(sys.stdin.buffer.read())\n"
        "shim._compare_primary_at_stop(b'not json')\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["CLAUDE_PROJECT_DIR"] = str(layout.primary)
    done = subprocess.run([sys.executable, "-c", code], input=json.dumps({"cwd": str(layout.primary), "session_id": "s"}).encode(),
                          capture_output=True, env=env, timeout=30)
    assert done.returncode == 0, done.stderr
    assert list((pathlib.Path(home) / ".config" / "nexus" / O.DIRNAME).glob("*.json"))


# ---- the soak's routing-log lines (RDR-260 Phase 2, nexus-h0krx.2): the log cuts a line's text at 300 characters ----------------------


def _home(tmp_path: pathlib.Path, monkeypatch) -> str:
    home = plain_home(tmp_path / "home")
    import _audience as aud  # noqa: PLC0415

    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", home)
    return home


def test_the_oracle_orders_its_keys_so_the_decisive_fields_survive_the_log_cut(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    _home(tmp_path, monkeypatch)
    p = str(layout.primary)
    run = _git_runner(layout)
    O.compare_and_store(p, run, "git status", "s1", "target")
    (layout.primary / "f.txt").write_text("edited\n", encoding="utf-8")
    line = O.compare_and_store(p, run, "git status " + "x" * 600, "s2", "target", legacy="allow")
    assert line is not None
    keys = list(line)
    assert keys[:4] == ["event", "primary", "changed", "old_scan"] and keys[-1] == "candidate_command"
    # what the guard sends: the routing log keeps the first 300 characters of it
    seen: list[tuple[str, str]] = []
    res = RS.GitResolver([p], RS.Budget(5.0))
    (layout.primary / "g.txt").write_text("a new file\n", encoding="utf-8")
    O.observe({"session_id": "s3"}, "git diff", res, 4.0, "deny", lambda outcome, detail="": seen.append((outcome, detail)))
    assert seen and seen[0][0] == "target:oracle_candidate"
    detail = seen[0][1]
    assert list(json.loads(detail)) == ["event", "changed", "old_scan", "primary", "candidate_command"]
    assert len(detail) > 300, "the candidate command is long enough that the log cuts the line"
    cut = detail[:300]
    # the primary as the line records it (normcased on Windows: c:\\users\\...; tail-capped when long), escaped as the JSON escapes it
    assert '"changed"' in cut and '"old_scan": "deny"' in cut and json.dumps(json.loads(detail)["primary"])[1:-1] in cut


def test_a_long_primary_is_tail_capped_in_the_routing_detail_so_changed_and_old_scan_survive_the_cut() -> None:
    primary = "C:\\Users\\someone\\" + "deep\\" * 60 + "checkout"  # 300+ characters, every backslash doubled by the JSON
    line = {"event": "candidate", "primary": primary, "changed": ["config", "head", "index", "refs", "stash", "status", "worktrees"],
            "old_scan": "allow", "mode": "target", "candidate_command": "git commit -m " + "y" * 400}
    detail = O._detail(line)
    parsed = json.loads(detail)
    assert list(parsed) == ["event", "changed", "old_scan", "primary", "candidate_command"]
    assert parsed["primary"] == "..." + primary[-117:] and len(parsed["primary"]) == 120, "a long path keeps its tail"
    assert line["primary"] == primary, "oracle.log keeps the primary whole"
    cut = detail[:300]
    assert '"changed": ["config", "head", "index", "refs", "stash", "status", "worktrees"]' in cut and '"old_scan": "allow"' in cut
    assert O._detail({**line, "primary": "/short/primary"}).count("/short/primary") == 1, "a short primary is untouched"
    assert json.loads(O._detail({**line, "primary": "p" * 120}))["primary"] == "p" * 120, "120 characters is the cap, not over it"


def _observe_log(resolver, tmp_path, monkeypatch, left_s: float = 4.0) -> list[tuple[str, str]]:
    _home(tmp_path, monkeypatch)
    seen: list[tuple[str, str]] = []
    O.observe({"session_id": "s"}, "git status", resolver, left_s, None, lambda outcome, detail="": seen.append((outcome, detail)))
    return seen


def test_observe_logs_one_oracle_error_line_for_each_silent_exit(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    assert _observe_log(None, tmp_path, monkeypatch) == [("target:oracle_error", "no resolver")]
    no_repo = RS.GitResolver([str(layout.scratch)], RS.Budget(5.0))
    assert _observe_log(no_repo, tmp_path, monkeypatch) == [("target:oracle_error", "no session repository")]

    class NoPrimary:
        has_session = True
        primary = None

    assert _observe_log(NoPrimary(), tmp_path, monkeypatch) == [("target:oracle_error", "no primary checkout")]

    class Spawn(RS.GitResolver):
        def run(self, cwd, *args, step="git"):
            raise RS.SpawnFailed("git timed out (oracle)")

    seen = _observe_log(Spawn([str(layout.primary)], RS.Budget(5.0)), tmp_path, monkeypatch)
    assert len(seen) == 1 and seen[0][0] == "target:oracle_error" and "SpawnFailed" in seen[0][1] and "timed out" in seen[0][1]
    assert len(seen[0][1]) <= 120


def test_observe_stays_silent_when_it_runs_cleanly_and_never_raises_when_the_log_does(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    ok = RS.GitResolver([str(layout.primary)], RS.Budget(5.0))
    assert _observe_log(ok, tmp_path, monkeypatch) == [], "a first snapshot is not an error and not a candidate"

    def broken(outcome, detail=""):
        raise RuntimeError("the log is down")

    O.observe({}, "git status", None, 4.0, None, broken)  # an error line whose own write fails still raises nothing


def test_observe_logs_an_error_when_there_is_no_account_home_to_keep_a_snapshot_in(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    ok = RS.GitResolver([str(layout.primary)], RS.Budget(5.0))
    _home(tmp_path, monkeypatch)
    monkeypatch.setattr(O, "_config_dir", lambda: None)
    with pytest.raises(O.NoStore):
        O.compare_and_store(str(layout.primary), _git_runner(layout), "git status", "s", "target")
    seen: list[tuple[str, str]] = []
    O.observe({"session_id": "s"}, "git status", ok, 4.0, None, lambda outcome, detail="": seen.append((outcome, detail)))
    assert seen == [("target:oracle_error", "no oracle store")]  # without it the call returned None and was silent


def test_a_git_command_that_exits_non_zero_is_an_oracle_error_and_nothing_is_stored(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = _home(tmp_path, monkeypatch)

    class StatusFails(RS.GitResolver):
        def run(self, cwd, *args, step="git"):
            return None if "status" in args else super().run(cwd, *args, step=step)  # git ran and exited non-zero

    seen: list[tuple[str, str]] = []
    O.observe({"session_id": "s"}, "git status", StatusFails([str(layout.primary)], RS.Budget(5.0)), 4.0, None,
              lambda outcome, detail="": seen.append((outcome, detail)))
    assert len(seen) == 1 and seen[0][0] == "target:oracle_error" and "GitFailed" in seen[0][1] and "status" in seen[0][1]
    assert not list((pathlib.Path(home) / ".config" / "nexus" / O.DIRNAME).glob("*.json")), "a blank digest was not stored"


def test_an_unborn_head_is_still_a_snapshot_not_an_error(tmp_path: pathlib.Path) -> None:
    empty = tmp_path / "unborn"
    empty.mkdir()
    R.git(empty, "init", "-q")
    res = RS.GitResolver([str(empty)], RS.Budget(5.0))
    snap = O.take(str(empty), O._runner(res))  # rev-parse HEAD exits non-zero here; without the allowance take raises GitFailed
    assert snap["head"] == "" and set(snap) == {"head", "index", "status", "stash", "worktrees", "refs", "config"}
    assert O.take(str(empty), O._runner(res)) == snap, "and it is stable"


def test_a_failed_oracle_log_append_does_not_consume_the_change(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = _home(tmp_path, monkeypatch)
    p = str(layout.primary)
    run = _git_runner(layout)
    O.compare_and_store(p, run, "git status", "s1", "target")
    folder = pathlib.Path(home) / ".config" / "nexus" / O.DIRNAME
    (folder / "oracle.log").mkdir()  # an append to a directory fails
    (layout.primary / "f.txt").write_text("edited\n", encoding="utf-8")
    seen: list[tuple[str, str]] = []
    res = RS.GitResolver([p], RS.Budget(5.0))
    O.observe({"session_id": "s2"}, "git log", res, 4.0, None, lambda outcome, detail="": seen.append((outcome, detail)))
    assert len(seen) == 1 and seen[0][0] == "target:oracle_error"
    stored = json.loads(next(folder.glob("*.json")).read_text(encoding="utf-8"))
    assert stored["command"] == "git status", "the old snapshot is still the stored one"
    (folder / "oracle.log").rmdir()
    line = O.compare_and_store(p, run, "git log", "s2", "target")
    assert line is not None and line["candidate_command"] == "git status" and "status" in line["changed"], "the change is found again"  # fails when the snapshot is stored first
    assert len((folder / "oracle.log").read_text(encoding="utf-8").splitlines()) == 1


class _Denied(Exception):
    pass


def _gate_lib(logged: list, denied: list):
    class Lib:
        @staticmethod
        def log_routing_event(**kw):
            logged.append(kw)

        @staticmethod
        def deny(message, summary=""):
            denied.append(message)
            raise _Denied

    return Lib


def test_row_a_denial_is_logged_with_the_target_and_the_deny_text_is_unchanged(tmp_path: pathlib.Path, monkeypatch) -> None:
    import _git_target_gate as GATE  # noqa: PLC0415

    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    _home(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(layout.primary))
    cwd = str(layout.primary)
    command = "git commit -m x"
    logged: list[dict] = []
    denied: list[str] = []
    with pytest.raises(_Denied):
        GATE.gate({"cwd": cwd, "session_id": "s"}, command, "target", _gate_lib(logged, denied), time.monotonic())
    row = next(e for e in logged if e["outcome"] == "target:target_deny_A")
    reason = row["escape_reason"]
    v = G.verdict(command, cwd)
    assert v is not None and v.row == "A"
    assert reason.startswith(v.reason + " [target: ") and reason.endswith(v.target[-90:] + "]") and layout.primary.name in reason
    assert len(reason) <= 300, "the log would cut it"
    assert denied == [v.message], "the deny text is the row's own, untouched"


def test_only_row_a_denials_carry_the_target_in_the_log(tmp_path: pathlib.Path, monkeypatch) -> None:
    import _git_target_gate as GATE  # noqa: PLC0415

    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    _home(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(layout.primary))
    logged: list[dict] = []
    with pytest.raises(_Denied):
        GATE.gate({"cwd": str(layout.nested), "session_id": "s"}, "git reset --hard", "target", _gate_lib(logged, []), time.monotonic())
    row = next(e for e in logged if e["outcome"].startswith("target:target_deny_"))
    assert row["outcome"] == "target:target_deny_S" and "[target:" not in row["escape_reason"]


def _gate_with_verdict(tmp_path: pathlib.Path, monkeypatch, mode: str, verdict) -> tuple[list, list]:
    """Run ``gate`` with the rule's answer replaced by *verdict*; returns (routing rows, deny texts)."""
    import _git_target_gate as GATE  # noqa: PLC0415

    layout = R.build(tmp_path / "repos", settings={"subagent_git": mode})
    _home(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(layout.primary))
    monkeypatch.setattr(G, "verdict", lambda *a, **k: verdict)
    logged: list[dict] = []
    denied: list[str] = []
    with pytest.raises(_Denied):
        GATE.gate({"cwd": str(layout.primary), "session_id": "s"}, "git commit -m x", mode, _gate_lib(logged, denied), time.monotonic())
    return logged, denied


@pytest.mark.parametrize("mode", ["target", "strict"])
def test_a_long_row_a_target_is_logged_as_its_last_97_characters_under_target_and_strict(tmp_path: pathlib.Path, monkeypatch, mode: str) -> None:
    target = "".join(chr(97 + i % 26) for i in range(300))
    fake = G.Verdict("A", target, "commit on the primary", "the deny text")
    logged, denied = _gate_with_verdict(tmp_path, monkeypatch, mode, fake)
    row = next(e for e in logged if e["outcome"] == f"{mode}:target_deny_A")
    assert row["escape_reason"] == f"{fake.reason} [target: ...{target[-97:]}]"  # fails if `where` is the plain target
    assert len(row["escape_reason"]) <= 300 and denied == ["the deny text"]
    whole = G.Verdict("A", "t" * 100, "commit on the primary", "m")
    logged, _ = _gate_with_verdict(tmp_path / "again", monkeypatch, mode, whole)
    assert next(e for e in logged if e["outcome"].endswith("target_deny_A"))["escape_reason"] == f"{whole.reason} [target: {'t' * 100}]"


def test_a_target_that_cannot_be_formatted_logs_the_plain_reason_and_still_denies(tmp_path: pathlib.Path, monkeypatch) -> None:
    import _git_target_gate as GATE  # noqa: PLC0415

    bad = G.Verdict("A", 12345, "commit on the primary", "the deny text")  # len() of an int raises
    assert GATE.logged_reason(bad) == bad.reason
    assert GATE.logged_reason(G.Verdict("A", "", "r", "m")) == "r" and GATE.logged_reason(G.Verdict("S", "/x", "r", "m")) == "r"
    logged, denied = _gate_with_verdict(tmp_path, monkeypatch, "target", bad)  # without the fallback the TypeError escapes the gate
    assert next(e for e in logged if e["outcome"] == "target:target_deny_A")["escape_reason"] == bad.reason
    assert denied == ["the deny text"]


@pytest.fixture
def crashing_guard(target_guard, monkeypatch):
    """The guard with a rule that raises; ``deny`` raises _Denied and the routing lines are collected."""
    import _git_target_gate as GATE  # noqa: PLC0415

    def boom(*a, **k):
        raise RuntimeError("the rule broke")

    logged: list[dict] = []
    denied: list[str] = []
    monkeypatch.setattr(GATE, "gate", boom)
    monkeypatch.setattr(target_guard, "_note_hook_error", lambda *a, **k: None)
    monkeypatch.setattr(target_guard._lib, "log_routing_event", lambda **kw: logged.append(kw))
    monkeypatch.setattr(target_guard._lib, "deny", lambda message, summary="": (denied.append(message), (_ for _ in ()).throw(_Denied))[1])
    return target_guard, logged, denied


@pytest.mark.parametrize("mode", ["target", "strict"])
def test_a_crash_of_the_rule_logs_one_deny_crash_line_and_still_denies(crashing_guard, mode: str) -> None:
    mod, logged, denied = crashing_guard
    with pytest.raises(_Denied):
        mod._target_gate({"cwd": "/x", "session_id": "s"}, "git status", mode)
    assert len(logged) == 1 and logged[0]["outcome"] == f"{mode}:target_deny_CRASH"  # fails without the line
    assert logged[0]["escape_reason"] == "RuntimeError" and logged[0]["rule"] == "subagent_git_write_requires_orchestrator"
    assert len(denied) == 1 and "could not read this command's state" in denied[0] and len(denied[0].encode()) <= 400


def test_a_crash_with_no_git_word_allows_and_logs_a_crash_allow_line(crashing_guard) -> None:
    mod, logged, denied = crashing_guard
    mod._target_gate({"cwd": "/x", "session_id": "s"}, "$X status", "target")  # the rule's trigger fires on the expansion; the failure path has no git word
    assert [e["outcome"] for e in logged] == ["target:target_crash_allow"] and denied == []


def test_a_routing_log_that_raises_on_the_crash_path_changes_nothing(crashing_guard, monkeypatch) -> None:
    mod, _logged, denied = crashing_guard

    def down(**kw):
        raise OSError("the log is down")

    monkeypatch.setattr(mod._lib, "log_routing_event", down)
    with pytest.raises(_Denied):
        mod._target_gate({"cwd": "/x", "session_id": "s"}, "git status", "target")
    assert len(denied) == 1
    mod._target_gate({"cwd": "/x", "session_id": "s"}, "$X status", "target")  # the allow stays an allow


def test_at_stop_also_writes_its_candidate_line_to_the_routing_log(tmp_path: pathlib.Path, monkeypatch) -> None:
    import _lib  # noqa: PLC0415

    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = _home(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(layout.primary))
    calls: list[dict] = []
    monkeypatch.setattr(_lib, "log_routing_event", lambda **kw: calls.append(kw))
    payload = {"cwd": str(layout.primary), "session_id": "stop-session"}
    O.at_stop(payload)
    assert calls == [], "a first snapshot has nothing to compare with"
    (layout.primary / "f.txt").write_text("edited between stops\n", encoding="utf-8")
    O.at_stop(payload)
    assert len(calls) == 1
    call = calls[0]
    assert call["rule"] == "subagent_git_write_requires_orchestrator" and call["outcome"] == "target:oracle_candidate"
    assert call["command_fragment"] == "(subagent stop)" and call["session_id"] == "stop-session"
    assert list(json.loads(call["escape_reason"])) == ["event", "changed", "old_scan", "primary", "candidate_command"]
    log = pathlib.Path(home) / ".config" / "nexus" / O.DIRNAME / "oracle.log"
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1, "oracle.log still gets its line"


def test_at_stop_keeps_its_oracle_line_when_the_routing_log_cannot_be_reached(tmp_path: pathlib.Path, monkeypatch) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = _home(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(layout.primary))
    monkeypatch.setitem(sys.modules, "_lib", None)  # import _lib raises ImportError
    payload = {"cwd": str(layout.primary), "session_id": "s"}
    O.at_stop(payload)
    (layout.primary / "f.txt").write_text("edited between stops\n", encoding="utf-8")
    O.at_stop(payload)
    log = pathlib.Path(home) / ".config" / "nexus" / O.DIRNAME / "oracle.log"
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1


def test_the_shim_context_reaches_the_routing_log_function(tmp_path: pathlib.Path) -> None:
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    out = tmp_path / "routing-calls.jsonl"
    code = (
        "import json, os, sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "import _audience\n"
        f"_audience._ACCOUNT_HOME_OVERRIDE = {home!r}\n"
        "import nx_hook_shim as shim\n"
        "payload = sys.stdin.buffer.read()\n"
        "shim._compare_primary_at_stop(payload)\n"
        f"open({str(layout.primary / 'f.txt')!r}, 'w').write('edited between stops')\n"
        "import _lib  # the shim appended the routing directory to its path\n"
        f"_lib.log_routing_event = lambda **kw: open({str(out)!r}, 'a').write(json.dumps(kw) + chr(10))\n"
        "shim._compare_primary_at_stop(payload)\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["CLAUDE_PROJECT_DIR"] = str(layout.primary)
    done = subprocess.run([sys.executable, "-c", code], input=json.dumps({"cwd": str(layout.primary), "session_id": "s"}).encode(),
                          capture_output=True, env=env, timeout=30)
    assert done.returncode == 0, done.stderr
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["outcome"] == "target:oracle_candidate" and rows[0]["command_fragment"] == "(subagent stop)"
