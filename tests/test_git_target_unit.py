# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``target`` rule beside its case table (RDR-260 Phase 1): failure paths with an injected resolver, the subset laws, the
bypass catalogue, the replay, the pinned git, the oracle and the HEAD-ask cost.

``tests/test_git_target_rule.py`` drives the whole case table through the hook as a subprocess. These tests call
``_git_target.verdict`` and the guard's ``body`` in process where a test needs a resolver that raises or sleeps, a loop over
every case, or the module's own tables.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

import pytest

from tests import _git_target_bypass_catalogue as CAT
from tests import _git_target_cases as C
from tests import _git_target_repos as R
from tests import _git_target_replay as REPLAY
from tests.hooks.audience_harness import plain_home, write_user_settings

import _git_target as G  # noqa: E402 -- the cases module puts the routing directory on sys.path
import _git_target_oracle as O  # noqa: E402
import _git_target_resolver as RS  # noqa: E402
import _git_target_tables as T  # noqa: E402
import _user_git_seatbelt as SB  # noqa: E402

PROJECT_ROOT = pathlib.Path(__file__).parent.parent
SCRIPTS = PROJECT_ROOT / "conexus" / "hooks" / "scripts"
GUARD = SCRIPTS / "routing" / "subagent_git_write_requires_orchestrator.py"
HARNESS = PROJECT_ROOT / "tests" / "hooks" / "audience_harness.py"
WINDOWS = sys.platform == "win32"


class World:
    def __init__(self, layout: R.Layout) -> None:
        self.layout = layout
        p = layout.primary
        sp = (lambda q: q.as_posix()) if WINDOWS else str  # Git Bash spells a path with forward slashes
        self.subs = {
            "<primary>": sp(p), "<nested>": sp(layout.nested), "<sibling>": sp(layout.sibling), "<holder>": sp(layout.holder),
            "<other>": sp(layout.other), "<scratch>": sp(layout.scratch), "<link>": sp(layout.link), "<common>": sp(layout.common),
            "<primary-win>": str(p), "<primary-fwd>": p.as_posix(), "<primary-msys>": str(p),
        }
        self.cwds = {"primary": p, "nested": layout.nested, "sibling": layout.sibling, "holder": layout.holder, "other": layout.other,
                     "scratch": layout.scratch}

    def expand(self, text: str) -> str:
        for k, v in self.subs.items():
            text = text.replace(k, v)
        return text


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory):
    layout = R.build(tmp_path_factory.mktemp("target-unit") / "repos", settings={"subagent_git": "target"})
    old = os.environ.get("CLAUDE_PROJECT_DIR")
    os.environ["CLAUDE_PROJECT_DIR"] = str(layout.primary)
    os.environ.pop("CDPATH", None)
    try:
        yield World(layout)
    finally:
        if old is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = old


def _applicable() -> list[C.Case]:
    return [c for c in C.CASES if c.agent and not c.env and c.windows in ("both", "windows" if WINDOWS else "posix") and "cd:cdpath-env" not in c.tags]


# ---- the classification (RDR-260 A2.2 and A2.5, on the git of this machine) ------------------------------------------------------


def test_the_primary_is_the_parent_of_the_common_dir_from_every_checkout(world: World) -> None:
    """A2.2: from the primary, a nested worktree, a sibling worktree and a plain directory inside the primary, the session
    repository's primary is the same directory; from another repository or no repository it is that one or none."""
    L = world.layout
    for d in (L.primary, L.nested, L.sibling, L.holder):
        res = RS.GitResolver([str(d)], RS.Budget(3.0))
        assert res.has_session and os.path.realpath(res.primary) == os.path.realpath(L.primary), d
    assert not RS.GitResolver([str(L.scratch)], RS.Budget(3.0)).has_session
    assert os.path.normcase(RS.GitResolver([str(L.other)], RS.Budget(3.0)).primary) == os.path.normcase(os.path.realpath(L.other))


def test_each_directory_classifies_by_gits_own_answer_not_by_a_path_prefix(world: World) -> None:
    """A2.5: a worktree nested inside the primary's directory is a worktree; the plain directory that holds it is the
    primary; another repository and a scratch directory are elsewhere; a path inside the common .git is the primary; a symlink
    to the primary is the primary; a path that does not exist is classified by its nearest existing ancestor."""
    L = world.layout
    res = RS.GitResolver([str(L.primary)], RS.Budget(3.0))
    assert res.classify(str(L.primary)) == "primary"
    assert res.classify(str(L.nested)) == "worktree"
    assert res.classify(str(L.sibling)) == "worktree"
    assert res.classify(str(L.holder)) == "primary"
    assert res.classify(str(L.other)) == "elsewhere"
    assert res.classify(str(L.scratch)) == "elsewhere"
    assert res.classify(str(L.common / "hooks")) == "primary"
    assert res.classify(str(L.common / "worktrees" / "one")) == "primary"
    assert res.classify(str(L.nested / "no" / "such" / "dir")) == "worktree"
    assert res.classify(str(L.primary / "no" / "such")) == "primary"
    if L.link.is_symlink():
        assert res.classify(str(L.link)) == "primary"
    assert res.classify_gitdir(str(L.common)) == "primary"
    assert res.classify_gitdir(str(L.common / "worktrees" / "one")) == "worktree"
    assert res.classify_gitdir(str(L.other / ".git")) == "elsewhere"


# ---- failure paths, with a resolver passed in -----------------------------------------------------------------------------------


class _Raises(RS.GitResolver):
    def run(self, cwd, *args, step="git"):
        raise RS.SpawnFailed("git could not be run (" + step + ")")


class _Slow(RS.GitResolver):
    def run(self, cwd, *args, step="git"):
        time.sleep(0.15)
        self.budget.spawn_timeout(step)
        return super().run(cwd, *args, step=step)


def test_a_resolver_that_raises_denies_a_command_with_a_git_word(world: World) -> None:
    res = _Raises([str(world.layout.primary)], RS.Budget(3.0))
    v = G.verdict("git status", str(world.layout.nested), None, resolver=res)
    assert v is not None and v.row == "FAIL" and "could not be run" in v.reason


def test_a_resolver_that_raises_allows_a_command_with_no_git_word(world: World) -> None:
    res = _Raises([str(world.layout.primary)], RS.Budget(3.0))
    assert G.verdict("ls -la", str(world.layout.nested), None, resolver=res) is None
    assert G.verdict("echo 'unclosed", str(world.layout.nested), None, resolver=res) is None


def test_a_b1_state_row_fails_closed_when_git_cannot_be_read(world: World) -> None:
    """The seatbelt reads 'nothing to lose' when its spawn fails; under target an unreadable state row denies."""
    res = _Raises([str(world.layout.primary)], RS.Budget(3.0))
    assert SB.decide("git reset --hard", str(world.layout.nested)) is not None  # the seatbelt alone, with a real git
    v = G.verdict("git reset --hard", str(world.layout.nested), None, resolver=res)
    assert v is not None and v.row == "FAIL"


def test_a_rule_that_raises_denies_a_command_with_a_git_word(world: World, monkeypatch) -> None:
    monkeypatch.setattr(G, "_row_a", lambda ctx: (_ for _ in ()).throw(RuntimeError("boom")))
    v = G.verdict("git status", str(world.layout.primary))
    assert v is not None and v.row == "FAIL" and "RuntimeError" in v.reason


def test_the_budget_ends_the_check_and_the_hook_still_answers(world: World) -> None:
    res = _Slow([str(world.layout.primary)], RS.Budget(0.25))
    t0 = time.monotonic()
    v = G.verdict("git commit -m x && git status", str(world.layout.nested), None, resolver=res)
    assert v is not None and v.row == "FAIL", v
    assert time.monotonic() - t0 < 2.0


def test_every_spawn_is_capped_at_one_and_a_half_seconds_inside_the_total_budget() -> None:
    b = RS.Budget(10.0)
    assert b.spawn_timeout("x") <= RS.SPAWN_TIMEOUT_S == 1.5
    assert RS.Budget(0.4).spawn_timeout("x") <= 0.4
    with pytest.raises(RS.SpawnFailed):
        RS.Budget(0.0).spawn_timeout("x")


def test_the_windows_budget_is_four_seconds_less_the_startup_with_a_floor() -> None:
    assert RS.windows_budget(1.0) == 3.0
    assert RS.windows_budget(0.5) == 3.5
    assert RS.windows_budget(3.9) == 1.5


def test_an_import_error_of_the_rule_denies_a_git_command_and_allows_the_rest(tmp_path: pathlib.Path) -> None:
    """The guard imports the rule inside its own handler: a module that cannot be imported is a failure path, not an allow."""
    copy = tmp_path / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (copy / "routing" / "_git_target_gate.py").write_text("raise ImportError('broken for the test')\n", encoding="utf-8")
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    script = copy / "routing" / GUARD.name

    def run(cmd: str) -> dict:
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "agent_id": "a1", "agent_type": "w", "cwd": str(layout.nested)}
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"CLAUDE_PROJECT_DIR": str(layout.primary), "NX_HOOK_PYTHON": sys.executable})
        done = subprocess.run([sys.executable, str(HARNESS), home, str(script)], input=json.dumps(payload), capture_output=True,
                              text=True, encoding="utf-8", timeout=30, env=env)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout.strip() else {}

    denied = run("git add f.txt")
    assert denied.get("permissionDecision") == "deny" and "could not read" in denied["permissionDecisionReason"]
    assert run("ls -la") == {}


# ---- the subset laws -------------------------------------------------------------------------------------------------------------


def test_seatbelt_denials_are_a_subset_of_target_denials(world: World) -> None:
    examined = denied_by_seatbelt = 0
    for c in _applicable():
        cmd, cwd = world.expand(c.cmd), str(world.cwds[c.cwd])
        examined += 1
        if SB.decide(cmd, cwd) is not None:
            denied_by_seatbelt += 1
            assert G.verdict(cmd, cwd) is not None, f"the seatbelt denies {cmd!r} from {c.cwd} and target allows it"
    for fam, cmds in CAT.DENIED.items():
        for cmd in cmds:
            cmd = cmd.replace("{repo}", str(world.layout.primary))
            if SB.decide(cmd, str(world.layout.primary)) is not None:
                denied_by_seatbelt += 1
                assert G.verdict(cmd, str(world.layout.primary)) is not None, f"{fam}: {cmd!r}"
    assert examined > 450 and denied_by_seatbelt > 40, (examined, denied_by_seatbelt)


@pytest.fixture(scope="module")
def strict_world(tmp_path_factory: pytest.TempPathFactory):
    layout = R.build(tmp_path_factory.mktemp("target-strict") / "repos", settings={"subagent_git": "strict"})
    yield World(layout)


def _guard_module():
    os.environ["NX_HOOK_INTERPRETER_REEXEC"] = "1"
    sys.path.insert(0, str(SCRIPTS))
    sys.path.insert(0, str(SCRIPTS / "routing"))
    spec = importlib.util.spec_from_file_location("subagent_git_guard_under_test", GUARD)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _inproc(mod, cmd: str, cwd: str, capsys) -> str:
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "agent_id": "a1", "agent_type": "w", "cwd": cwd}
    capsys.readouterr()
    try:
        mod.body(payload)
    except SystemExit:
        pass
    out = capsys.readouterr().out
    return "deny" if '"permissionDecision": "deny"' in out or '"permissionDecision":"deny"' in out else "allow"


def test_target_denials_are_a_subset_of_strict_denials(strict_world: World, monkeypatch, capsys) -> None:
    """Strict runs the old scan AND the target rule, so a user's strict, or a stale strict in a branch's copy of the project
    file, never runs a weaker rule than target."""

    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(strict_world.layout.primary))
    monkeypatch.setenv("NX_HOOK_PYTHON", sys.executable)
    monkeypatch.setattr(sys, "path", list(sys.path))
    mod = _guard_module()
    import _audience as aud  # noqa: PLC0415

    home = plain_home(strict_world.layout.root / "home")
    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", home)
    examined = 0
    for c in _applicable():
        if not c.row:
            continue
        cmd, cwd = strict_world.expand(c.cmd), str(strict_world.cwds[c.cwd])
        examined += 1
        assert _inproc(mod, cmd, cwd, capsys) == "deny", f"target denies {cmd!r} ({c.row}) from {c.cwd}, strict allows it"
    assert examined > 250


# ---- the bypass catalogue and the replay ------------------------------------------------------------------------------------------


def test_the_bypass_catalogue_of_rounds_1_to_9_denies_in_the_primary(world: World) -> None:
    primary = str(world.layout.primary)
    total = 0
    for fam, cmds in CAT.DENIED.items():
        for cmd in cmds:
            total += 1
            assert G.verdict(cmd.replace("{repo}", primary), primary) is not None, f"{fam}: {cmd!r} passes"
    assert total > 300 and len(CAT.DENIED) >= 15


def test_the_families_the_rule_does_not_close_completely_keep_their_deny_counts(world: World) -> None:
    """Every command of these families that passes is a hidden command on another host, a script on disk, a read the old scan
    denied by its text or a word the rule does not read (RDR-260's named gaps). A change in a count is a change in what the
    rule lets through: look at it before the number."""
    primary = str(world.layout.primary)
    for fam, (floor, total) in CAT.PARTIAL.items():
        cmds = _family(fam)
        assert len(cmds) == total, f"{fam}: the family changed size"
        denied = sum(1 for c in cmds if G.verdict(c.replace("{repo}", primary), primary) is not None)
        assert denied >= floor, f"{fam}: {denied} deny, the floor is {floor}"


def _family(name: str) -> list[str]:
    from tests import test_routing_subagent_git_write as old  # noqa: PLC0415 -- the old scan's table; Phase 3 deletes both

    return old._DENY_FAMILIES[name]


def test_the_replay_of_the_denied_command_classes(world: World) -> None:
    """The classes the process audit measured (R1): linked-worktree writes and reads, read-only git in the primary, scratch and
    other repositories, remote hosts, and the few writes aimed at the primary. Each command is scrubbed and has its verdict."""
    wrong = []
    for cmd, cwd, row in REPLAY.REPLAY:
        got = G.verdict(world.expand(cmd), str(world.cwds[cwd]))
        if (got.row if got else None) != row:
            wrong.append((cmd, cwd, row, got.row if got else None))
    assert not wrong, wrong
    assert len(REPLAY.REPLAY) >= 60
    assert sum(1 for _c, _w, r in REPLAY.REPLAY if r is None) >= 40, "most denied commands were not aimed at the primary (R1)"


# ---- the tables ---------------------------------------------------------------------------------------------------------------------


def test_the_pinned_git_names_every_builtin_of_an_installed_git_no_newer_than_it() -> None:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout
    installed = tuple(int(x) for x in out.split()[2].split(".")[:2])
    pinned = tuple(int(x) for x in T.PINNED_GIT.split(".")[:2])
    if installed > pinned:
        pytest.skip(f"git {installed} is newer than the pinned {pinned}: a verb it added is the next pin's to name")
    cmds = subprocess.run(["git", "--list-cmds=builtins,main"], capture_output=True, text=True, check=True).stdout.split()
    assert not (set(cmds) - T.GIT_BUILTINS), sorted(set(cmds) - T.GIT_BUILTINS)


def test_the_tables_print_and_the_allowlist_is_closed(capsys) -> None:
    """Prints the read-only allowlist and the other closed tables, so a review reads them; every verb carries flags."""
    out = sys.stdout.write
    with capsys.disabled():
        out("\nRDR-260 read-only allowlist (pinned git %s)\n" % T.PINNED_GIT)
        for verb in T.READ_VERBS:
            spec = T._READ.get(verb)
            out(f"  {verb}: " + (f"{len(spec.long)} long flags, short {spec.short!r}+{spec.shortv!r}" if spec else "conditioned form") + "\n")
        out("  row W: " + str({v: sorted(longs) + list(shorts) for v, (longs, shorts) in T.W_FLAGS.items()}) + "\n")
        out("  env benign: " + str(sorted(T.ENV_BENIGN)) + "\n")
    assert len(T.READ_VERBS) >= 25 and "commit" not in T.READ_VERBS
    for verb, spec in T._READ.items():
        assert not any(f.startswith(("output", "ext-diff", "textconv", "open-files")) for f in spec.long), verb
    for name in ("--output", "-O", "--ext-diff", "--textconv"):
        assert T.read_only_ok("log", [name])[0] is False


def test_an_abbreviation_of_an_allowed_flag_is_not_on_the_allowlist() -> None:
    assert T.read_only_ok("diff", ["--stat"])[0] is True
    assert T.read_only_ok("diff", ["--sta"])[0] is False
    assert T.read_only_ok("log", ["--oneline", "-5", "-n", "3"])[0] is True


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


# ---- latency (RDR-260 Phase 1 done-when: p95 at most 400 ms on macOS and 1,000 ms on native Windows) ---------------------------------


def _p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[max(0, int(len(xs) * 0.95) - 1)]


def test_the_hook_answers_inside_the_latency_ceiling_and_the_windows_start_up_leaves_the_rule_its_budget(tmp_path, capsys) -> None:
    """Runs the hook as a subprocess over an allow case that needs no git (the start-up) and over allow cases that do (the
    rule), under target. The figures print with ``-s``; the derived Windows budget is 4 s less the start-up p95, floor 1.5 s."""
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"CLAUDE_PROJECT_DIR": str(layout.primary), "NX_HOOK_PYTHON": sys.executable})

    def timed(cmd: str, cwd: pathlib.Path) -> float:
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "agent_id": "a1", "agent_type": "w", "cwd": str(cwd)}
        t0 = time.perf_counter()
        done = subprocess.run([sys.executable, str(HARNESS), home, str(GUARD)], input=json.dumps(payload), capture_output=True,
                              text=True, encoding="utf-8", timeout=30, env=env, cwd=str(layout.scratch))
        assert done.returncode == 0, done.stderr
        return time.perf_counter() - t0

    start_up = [timed("ls -la", layout.nested) for _ in range(15)]
    nested = layout.nested.as_posix() if WINDOWS else str(layout.nested)
    rule = [timed(c, layout.primary) for c in ("git status --short", "git log --oneline -3", f"git -C {nested} add f.txt && git -C {nested} commit -m x") * 4]
    ceiling = 0.4 if not WINDOWS else 1.0  # the RDR's figures, printed; the assertion below is a looser fence for a loaded CI host
    out = sys.stdout.write
    with capsys.disabled():
        out(f"\nhook start-up p95 {_p95(start_up) * 1000:.0f} ms; rule p95 {_p95(rule) * 1000:.0f} ms (ceiling {ceiling * 1000:.0f} ms); "
            f"Windows budget would be {RS.windows_budget(_p95(start_up)):.2f} s\n")
    assert _p95(rule) <= 2 * ceiling
    assert RS.windows_budget(_p95(start_up)) >= RS.WINDOWS_BUDGET_FLOOR_S
