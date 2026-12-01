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
import posixpath
import shutil
import statistics
import subprocess
import sys
import time
import warnings

import pytest

from tests._module_seam import setattr_in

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
            "<linknested>": sp(layout.link_nested), "<bare>": sp(layout.bare),
            "<primary-win>": str(p), "<primary-fwd>": p.as_posix(), "<primary-msys>": str(p),
        }
        self.cwds = {"primary": p, "nested": layout.nested, "sibling": layout.sibling, "holder": layout.holder, "other": layout.other,
                     "scratch": layout.scratch, "bare": layout.bare}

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


def _applicable(layout: "R.Layout | None" = None) -> list[C.Case]:
    """The cases for this OS. Given *layout*, a ``symlink`` case is dropped when the layout has no links (neither a symlink
    nor, on Windows, a junction could be made): ``build`` then names a path that does not exist, the command cannot reach the
    primary, and the table's row does not hold. The drop is never silent: it prints the count and warns."""
    cases = [
        c for c in C.CASES
        if c.agent and not c.env and c.windows in ("both", "windows" if WINDOWS else "posix") and "cd:cdpath-env" not in c.tags
    ]
    if layout is None or R.has_links(layout):
        return cases
    kept = [c for c in cases if "symlink" not in c.tags]
    note = f"no symlink or junction could be made: {len(cases) - len(kept)} symlink cases dropped"
    print(note)
    warnings.warn(note, stacklevel=2)
    return kept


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
    assert res.classify(str(L.bare)) == "elsewhere", "a bare repository: rev-parse --show-toplevel exits 128 there, its git dir says elsewhere"
    assert res.classify(str(L.other / ".git")) == "elsewhere", "another repository's own .git directory"
    assert res.classify(str(L.common / "hooks")) == "primary"
    assert res.classify(str(L.common / "worktrees" / "one")) == "primary"
    assert res.classify(str(L.nested / "no" / "such" / "dir")) == "worktree"
    assert res.classify(str(L.primary / "no" / "such")) == "primary"
    if R.has_links(L):
        assert res.classify(str(L.link)) == "primary"
    assert res.classify_gitdir(str(L.common)) == "primary"
    assert res.classify_gitdir(str(L.common / "worktrees" / "one")) == "worktree"
    assert res.classify_gitdir(str(L.other / ".git")) == "elsewhere"


# ---- failure paths, with a resolver passed in -----------------------------------------------------------------------------------


class _Raises(RS.GitResolver):
    def _run_raw(self, cwd, *args, step):
        raise RS.SpawnFailed("git could not be run (" + step + ")")


class _Slow(RS.GitResolver):
    def _run_raw(self, cwd, *args, step):
        time.sleep(0.15)
        self.budget.spawn_timeout(step)
        return super()._run_raw(cwd, *args, step=step)


def test_a_resolver_that_raises_denies_a_command_with_a_git_word(world: World) -> None:
    res = _Raises([str(world.layout.primary)], RS.Budget(3.0))
    v = G.verdict("git status", str(world.layout.nested), None, resolver=res)
    assert v is not None and v.row == "FAIL" and "could not be run" in v.reason


def test_a_resolver_that_raises_allows_a_command_with_no_git_word(world: World) -> None:
    res = _Raises([str(world.layout.primary)], RS.Budget(3.0))
    assert G.verdict("ls -la", str(world.layout.nested), None, resolver=res) is None
    assert G.verdict("echo 'unclosed", str(world.layout.nested), None, resolver=res) is None


def test_a_seatbelt_state_row_fails_closed_when_git_cannot_be_read(world: World) -> None:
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
    assert RS.windows_budget() == pytest.approx(3.7), "the default is the measured Windows start-up (269 ms on qwent), rounded up"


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
    low = denied["permissionDecisionReason"].lower()  # the crash text of the guard's own handler says the same as every row
    assert "stop and hand back" in low and not any(w in low for w in ("rephrase", "run it again", "spell it", "try again")), low
    assert run("ls -la") == {}


# ---- the subset laws -------------------------------------------------------------------------------------------------------------


@pytest.fixture
def restore_sys_path():
    """The guard import adds its own dirs to sys.path; put the list back afterwards without rebinding it."""
    saved = list(sys.path)
    yield
    sys.path[:] = saved


@pytest.fixture
def target_guard(world: World, monkeypatch):
    """The real guard module, run in process under a project that says ``target`` (``body`` is what the hook runs)."""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(world.layout.primary))
    monkeypatch.setenv("NX_HOOK_PYTHON", sys.executable)
    saved_path = list(sys.path)  # the guard import adds its own dirs; restore them, never rebind sys.path
    mod = _guard_module()
    import _audience as aud  # noqa: PLC0415

    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", plain_home(world.layout.root / "home"))
    try:
        yield mod
    finally:
        sys.path[:] = saved_path


def _denies(c: C.Case) -> bool:
    """Does the case table expect a deny (every row with a row name does; there is no escape under target)."""
    return bool(c.row)


def test_seatbelt_denials_are_a_subset_of_the_gates_denials_with_and_without_the_escape(world: World, target_guard, capsys) -> None:
    """Driven through the guard's ``body`` (the gate, escape and all), not ``verdict``: every command the seatbelt denies is
    denied under target, and still denied when it carries a ``# routing-allow:`` comment, because the seatbelt has no escape."""
    primary = str(world.layout.primary)
    pool = [(world.expand(c.cmd), str(world.cwds[c.cwd])) for c in _applicable() if not any(t.startswith("escape") for t in c.tags)]
    pool += [(cmd.replace("{repo}", primary), primary) for cmds in CAT.DENIED.values() for cmd in cmds]
    denied = escaped = 0
    for cmd, cwd in pool:
        if SB.decide(cmd, cwd) is None:
            continue
        denied += 1
        assert _inproc(target_guard, cmd, cwd, capsys) == "deny", f"the seatbelt denies {cmd!r} and the gate allows it"
        with_escape = cmd + C._ESC
        if SB.decide(with_escape, cwd) is not None:
            escaped += 1
            assert _inproc(target_guard, with_escape, cwd, capsys) == "deny", f"the gate lets an escape past a seatbelt deny: {cmd!r}"
    assert len(pool) > 400 and denied > 40 and escaped > 40, (len(pool), denied, escaped)


def test_no_escape_passes_any_row(world: World, target_guard, capsys) -> None:
    """Sam's ruling (2026-11-30): a ``# routing-allow:`` comment passes no command under target, on any row. Every escape case
    denies through the guard's ``body``, and the table has an escape case for each row and every ``escape-ruled`` one among them."""
    seen: set[str] = set()
    ruled = 0
    for c in _applicable():
        if not any(t.startswith("escape:") for t in c.tags):
            continue
        seen.add(str(c.row))
        ruled += "escape-ruled" in c.tags
        got = _inproc(target_guard, world.expand(c.cmd), str(world.cwds[c.cwd]), capsys)
        assert got == "deny", f"{c.cmd!r} ({c.row}) with an escape comment: {got}, expected deny"
    assert seen == {"A", "S", "FAIL"}, seen
    assert ruled >= 3, ruled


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
    mod._T0 = time.monotonic()  # the hook's deadline runs from its start; an in-process call starts one per command
    try:
        mod.body(payload)
    except SystemExit:
        pass
    out = capsys.readouterr().out
    return "deny" if '"permissionDecision": "deny"' in out or '"permissionDecision":"deny"' in out else "allow"


def test_target_denials_are_a_subset_of_strict_denials(strict_world: World, monkeypatch, capsys, restore_sys_path) -> None:
    """Strict runs the old scan AND the target rule, so a user's strict, or a stale strict in a branch's copy of the project
    file, never runs a weaker rule than target."""

    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(strict_world.layout.primary))
    monkeypatch.setenv("NX_HOOK_PYTHON", sys.executable)
    mod = _guard_module()
    import _audience as aud  # noqa: PLC0415

    home = plain_home(strict_world.layout.root / "home")
    monkeypatch.setattr(aud, "_ACCOUNT_HOME_OVERRIDE", home)
    examined = 0
    for c in _applicable(strict_world.layout):
        if not _denies(c):
            continue
        cmd, cwd = strict_world.expand(c.cmd), str(strict_world.cwds[c.cwd])
        examined += 1
        assert _inproc(mod, cmd, cwd, capsys) == "deny", f"target denies {cmd!r} ({c.row}) from {c.cwd}, strict allows it"
    assert examined > 150


# ---- the bypass catalogue and the replay ------------------------------------------------------------------------------------------


def test_the_bypass_catalogue_of_rounds_1_to_9_denies_in_the_primary(world: World) -> None:
    primary = str(world.layout.primary)
    total = 0
    for fam, cmds in CAT.DENIED.items():
        for cmd in cmds:
            total += 1
            assert G.verdict(cmd.replace("{repo}", primary), primary) is not None, f"{fam}: {cmd!r} passes"
    assert total > 100 and len(CAT.DENIED) >= 8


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


# ---- the deny text is at most 400 BYTES -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("char", ["a", "\u00e9", "\u4e2d", "\U0001f600"])
@pytest.mark.parametrize("key", ["A", "S", "FAIL"])
def test_the_deny_text_is_cut_by_bytes_never_by_characters(key: str, char: str) -> None:
    long = char * 300
    kw = {"A": {"what": long, "target": long}, "S": {"what": long, "why": long}, "FAIL": {"step": long}}[key]
    text = G._text(key, **kw)
    raw = text.encode("utf-8")
    assert len(raw) <= 400, (key, char, len(raw))
    assert raw.decode("utf-8") == text, "never cut inside a character"
    assert "violation, not a workaround" in text


def test_a_deny_through_the_hook_with_a_non_ascii_path_is_at_most_400_bytes(tmp_path: pathlib.Path) -> None:
    root = tmp_path / ("\u00fcn\u00efc\u00f6d\u00e9-" * 5)  # short enough for native Windows MAX_PATH once the nested worktree is under it
    layout = R.build(root, settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"CLAUDE_PROJECT_DIR": str(layout.primary), "NX_HOOK_PYTHON": sys.executable, "PYTHONIOENCODING": "utf-8"})
    sp = (lambda q: q.as_posix()) if WINDOWS else str
    assert len("\u4e2d" * 66) <= 70 < len(("\u4e2d" * 66).encode("utf-8")), "the case must fit the old cut by characters and not by bytes"
    seen = {}
    for label, cmd, cwd in (
        ("A", "git commit -m x", layout.primary),
        ("A", f"git -C {sp(layout.primary)} commit -m x", layout.nested),
        ("S", "git reset --hard", layout.nested),
        # 66 characters (a character-counting cut leaves it alone) of 3 bytes each (198 bytes): the cut must be by bytes
        ("A", "git " + "\u4e2d" * 66, layout.primary),
    ):
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "agent_id": "a1", "agent_type": "w", "cwd": str(cwd)}
        done = subprocess.run([sys.executable, str(HARNESS), home, str(GUARD)], input=json.dumps(payload), capture_output=True,
                              encoding="utf-8", timeout=30, env=env, cwd=str(layout.scratch))
        assert done.returncode == 0, done.stderr
        reason = json.loads(done.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        seen[label] = max(seen.get(label, 0), len(reason.encode("utf-8")))
        assert len(reason.encode("utf-8")) <= 400, (cmd, len(reason.encode("utf-8")), reason)
        assert "violation, not a workaround" in reason
        if "\u4e2d" in cmd:
            assert "..." in reason, "the 198-byte verb was not cut: only a byte count would cut it"
    assert set(seen) == {"A", "S"}


# ---- the seatbelt's state rows run on the rule's budgeted git, and its function is put back --------------------------------------------


class _Recording(RS.GitResolver):
    steps: list[str]

    def run(self, cwd, *args, step="git"):
        self.steps.append(step)
        return super().run(cwd, *args, step=step)


def test_the_seatbelts_decide_calls_the_patched_run_git_and_it_is_restored(world: World) -> None:
    original = SB._run_git
    res = _Recording([str(world.layout.primary)], RS.Budget(3.0))
    res.steps = []
    v = G.verdict("git reset --hard", str(world.layout.nested), None, resolver=res)
    assert v is not None and v.row == "S"
    assert "seatbelt state" in res.steps, "the seatbelt's decide no longer reaches the rule's budgeted git through _run_git: " + str(res.steps)
    assert SB._run_git is original, "the seatbelt's own function was not put back"


def test_the_seatbelts_function_is_put_back_when_decide_raises(world: World, monkeypatch) -> None:
    original = SB._run_git

    def boom(command, cwd):
        raise RuntimeError("boom")

    monkeypatch.setattr(SB, "decide", boom)
    v = G.verdict("git status", str(world.layout.nested))
    assert v is not None and v.row == "FAIL"
    assert SB._run_git is original


# ---- the tables ---------------------------------------------------------------------------------------------------------------------


def test_the_pinned_git_names_every_builtin_of_an_installed_git_no_newer_than_it() -> None:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True, encoding="utf-8", check=True).stdout
    installed = tuple(int(x) for x in out.split()[2].split(".")[:2])
    pinned = tuple(int(x) for x in T.PINNED_GIT.split(".")[:2])
    if installed > pinned:
        pytest.skip(f"git {installed} is newer than the pinned {pinned}: a verb it added is the next pin's to name")
    cmds = subprocess.run(["git", "--list-cmds=builtins,main"], capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout.split()
    assert not (set(cmds) - T.GIT_BUILTINS), sorted(set(cmds) - T.GIT_BUILTINS)


def test_the_tables_print_and_the_allowlist_is_closed(capsys) -> None:
    """Prints the read-only allowlist, so a review reads it; every verb carries flags."""
    out = sys.stdout.write
    with capsys.disabled():
        out("\nRDR-260 read-only allowlist (pinned git %s)\n" % T.PINNED_GIT)
        for verb in T.READ_VERBS:
            spec = T._READ.get(verb)
            out(f"  {verb}: " + (f"{len(spec.long)} long flags, short {spec.short!r}+{spec.shortv!r}" if spec else "conditioned form") + "\n")
    assert len(T.READ_VERBS) >= 25 and "commit" not in T.READ_VERBS
    for verb, spec in T._READ.items():
        assert not any(f.startswith(("output", "ext-diff", "textconv", "open-files")) for f in spec.long), verb
    for name in ("--output", "-O", "--ext-diff", "--textconv"):
        assert T.read_only_ok("log", [name])[0] is False


def test_the_failure_path_trigger_names_every_git_verb_after_an_expansion() -> None:
    """``$G <verb>`` can be git: the text trigger of the failure path reads every builtin, the commonest write verbs included."""
    for verb in ("commit", "push", "add", "status", "checkout", "reset", "rebase", "merge", "stash"):
        assert G.verdict_relevant(f"$G {verb} -m x"), verb
    assert not G.verdict_relevant("$CC -O2 main.c") and not G.verdict_relevant("ls -la")


def test_raw_path_exists_checks_the_part_before_the_first_dotdot_on_every_os(monkeypatch) -> None:
    """Win32 collapses ``X\\..`` before it looks, so ``lexists`` of the whole path says yes for a missing ``X``; the rule must say no.
    ``os.path.lexists`` is faked to answer as Win32 does (the whole path exists, the prefix does not), so this runs on every OS."""
    import _git_target_parse as P  # noqa: PLC0415

    present = {"/scratch", "/scratch/real"}

    def fake(path: str) -> bool:
        # what Win32 does to ``..`` before it touches the disk; posixpath, because os.path.normpath on
        # Windows turns ``/`` into a backslash and the collapsed path would never match ``present``
        collapsed = posixpath.normpath(path)
        return collapsed in present or (path in present)

    setattr_in(monkeypatch, P, "os.path.lexists", fake)
    assert fake("/scratch/missing/..") and not fake("/scratch/missing"), "the fake answers as Win32 does"
    assert P.raw_path_exists("/scratch/missing/..") is False, "a missing prefix before the first .. cannot be placed"
    assert P.raw_path_exists("/scratch/missing/../real") is False
    assert P.raw_path_exists("/scratch/real/..") is True
    assert P.raw_path_exists("/scratch/real") is True
    assert P.raw_path_exists("/scratch/nothing") is False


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


# ---- latency (RDR-260 Phase 1 done-when: p95 at most 400 ms on macOS and 1,000 ms on native Windows) ---------------------------------


def _p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[max(0, int(len(xs) * 0.95) - 1)]


# A no-op interpreter start on a quiet host (macOS measures 15 to 20 ms; a native Windows start is slower, 60 ms is an
# estimate no run has confirmed). It is the unit the load factor is read in: a host whose no-op takes NOOP_REF_S is quiet,
# one whose no-op takes twice that is twice as loaded. The hook runs about 7 times a no-op quiet (106 ms against 15 ms), and
# the ceiling is about 20 times one, so the loaded warn level leaves the hook roughly 3x of load that hits it harder than
# the no-op, and the hard bound twice that. A smaller figure here is more lenient on a loaded host, a larger one stricter.
NOOP_REF_S = 0.02 if not WINDOWS else 0.06
LATENCY_SAMPLES = 12  # per label; the hook samples and the no-op samples alternate, one each
START_UP_SAMPLES = 15  # the print-only Windows start-up measure (RDR-260; the resolver's WINDOWS_START_P95_S comes from it)
HARD_FACTOR = 2.0  # the hard bound is twice the warn level, as the test has always been (warn over 1x, fail over 2x)
LOAD_FACTOR_CAP = 8.0  # a no-op this many times its quiet reference or more is a broken host; the bound stops growing there


def _load_factor(noop_median: float) -> float:
    """``min(8, max(1, noop_median / NOOP_REF_S))``: how many times slower than quiet this host starts an interpreter. The
    median, not the p95, of the no-op samples, so one stalled spawn does not read as load; the cap, so a hook that is slow on
    its own cannot buy itself headroom on a host whose no-op is just as slow."""
    return min(LOAD_FACTOR_CAP, max(1.0, noop_median / NOOP_REF_S))


def _latency_warn_level(ceiling: float, noop_median: float) -> float:
    """``ceiling * min(8, max(1, noop_median / NOOP_REF_S))``: the RDR-260 ceiling scaled by the load the no-op shows. On a
    quiet host (no-op median at or under NOOP_REF_S) it is the ceiling itself; a host that slows a no-op interpreter start
    by a factor F above that gets F times the ceiling, because the same load slows the hook by about the same factor."""
    return ceiling * _load_factor(noop_median)


def _latency_bound(ceiling: float, noop_median: float) -> float:
    """The hard p95 bound, ``2 * ceiling * min(8, max(1, noop_median / NOOP_REF_S))``: twice the warn level."""
    return HARD_FACTOR * _latency_warn_level(ceiling, noop_median)


def _check_latency(label: str, hook_samples: list[float], noop_samples: list[float], ceiling: float) -> None:
    """The shipped latency check, shared by the test and its planted control. Prints the figures (visible with ``-s``),
    warns when the hook's p95 is over the load-scaled warn level, and raises AssertionError when it is over the hard bound."""
    hook_p95, noop_median = _p95(hook_samples), statistics.median(noop_samples)
    warn_at, bound = _latency_warn_level(ceiling, noop_median), _latency_bound(ceiling, noop_median)
    sys.stdout.write(f"\nlatency {label}: hook p95 {hook_p95 * 1000:.0f} ms, no-op median {noop_median * 1000:.0f} ms "
                     f"(ceiling {ceiling * 1000:.0f} ms, no-op reference {NOOP_REF_S * 1000:.0f} ms), warn {warn_at * 1000:.0f} ms, "
                     f"bound {bound * 1000:.0f} ms\n")
    if hook_p95 > warn_at:
        warnings.warn(f"RDR-260 latency: {label} p95 {hook_p95 * 1000:.0f} ms is over the {warn_at * 1000:.0f} ms load-scaled "
                      f"ceiling (no-op median {noop_median * 1000:.0f} ms, bound {bound * 1000:.0f} ms)", stacklevel=2)
    assert hook_p95 <= bound, (label, hook_p95, noop_median, bound)


def _hook_runner(layout: R.Layout, home: str):
    """``(timed_hook, timed_noop)`` for one layout: both spawn the same interpreter the same way (a subprocess, the same
    env, cwd and capture), so a load that slows one slows the other. *sleep* delays the hook's start (the planted control)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"CLAUDE_PROJECT_DIR": str(layout.primary), "NX_HOOK_PYTHON": sys.executable})
    run = {"capture_output": True, "text": True, "timeout": 60, "env": env, "cwd": str(layout.scratch)}
    delayed = ("import runpy, sys, time; time.sleep(float(sys.argv[1])); sys.argv = sys.argv[2:]; "
               "runpy.run_path(sys.argv[0], run_name='__main__')")

    def timed_hook(cmd: str, cwd: pathlib.Path, sleep: float = 0.0) -> float:
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "agent_id": "a1", "agent_type": "w", "cwd": str(cwd)}
        argv = [sys.executable, str(HARNESS), home, str(GUARD)]
        if sleep:
            argv = [sys.executable, "-c", delayed, str(sleep), str(HARNESS), home, str(GUARD)]
        t0 = time.perf_counter()
        done = subprocess.run(argv, input=json.dumps(payload), encoding="utf-8", **run)
        elapsed = time.perf_counter() - t0
        assert done.returncode == 0, done.stderr
        return elapsed

    def timed_noop() -> float:
        t0 = time.perf_counter()
        done = subprocess.run([sys.executable, "-c", "pass"], input="", encoding="utf-8", **run)
        elapsed = time.perf_counter() - t0
        assert done.returncode == 0, done.stderr
        return elapsed

    return timed_hook, timed_noop


def _interleaved(timed_hook, timed_noop, cases, sleep: float = 0.0) -> tuple[list[float], list[float]]:
    """One no-op sample beside each hook sample, alternating which goes first, so both see the same load."""
    hook: list[float] = []
    noop: list[float] = []
    for i, (cmd, cwd) in enumerate(cases):
        if i % 2:
            hook.append(timed_hook(cmd, cwd, sleep))
            noop.append(timed_noop())
        else:
            noop.append(timed_noop())
            hook.append(timed_hook(cmd, cwd, sleep))
    return hook, noop


def _rule_cases(layout: R.Layout) -> list[tuple[str, pathlib.Path]]:
    nested = layout.nested.as_posix() if WINDOWS else str(layout.nested)
    cmds = ("git status --short", "git log --oneline -3", f"git -C {nested} add f.txt && git -C {nested} commit -m x")
    return [(c, layout.primary) for c in cmds * (LATENCY_SAMPLES // len(cmds))]


_LATENCY_LABELS = (("target", {"subagent_git": "target"}), ("seatbelt", {"preflight": "true"}))


def test_the_hook_answers_inside_the_load_normalised_latency_ceiling(tmp_path) -> None:
    """RDR-260 Phase 1 done-when: the hook's p95 over allow cases that need git (the rule), under ``target`` AND under the
    seatbelt in a repository with a tracked project file (the HEAD-ask cost), is at most 400 ms (1,000 ms on native Windows).

    A loaded CI shard slowed the hook to p95 0.8 to 0.9 s while it measures 110 to 140 ms quiet, so the bound is read
    against a no-op measured in the same run. Per label, 12 hook samples alternate with 12 no-op samples (the same
    interpreter, spawned the same way, doing nothing), so both see the same load. The hard assertion, unchanged in
    shape from the old test (warn over the ceiling, fail over twice it), is::

        p95(hook samples) <= 2 * ceiling * min(8, max(1, median(no-op samples) / NOOP_REF_S))

    and the warning level is the same without the 2. On a quiet host the no-op median is at or under NOOP_REF_S, so the
    factor is 1: the hook warns over the RDR ceiling and fails over twice it, as before. A load that slows the no-op start
    by a factor F (up to 8) multiplies both by F, the factor it slows the hook by, so shared-pool load does not fail the
    test. A hook that gets slower on its own leaves the no-op alone, so its p95 climbs past the bound; the check is
    ``_check_latency``, and ``test_the_latency_check_raises_on_a_hook_slowed_past_its_bound`` runs that same function over
    a slowed hook and requires it to raise. The figures print with ``-s``; a p95 over the warn level WARNS.

    The hook's start-up p95 (an allow case that needs no git, 15 runs) prints beside the Windows budget derived from it,
    with no assertion: it is the instrument ``WINDOWS_START_P95_S`` in ``_git_target_resolver`` was measured with."""
    ceiling = 0.4 if not WINDOWS else 1.0
    for label, settings in _LATENCY_LABELS:
        layout = R.build(tmp_path / label / "repos", settings=settings)
        home = plain_home(tmp_path / label / "home")
        timed_hook, timed_noop = _hook_runner(layout, home)
        timed_hook("ls -la", layout.nested)  # a warm-up: the first spawn pays the disk cache
        timed_noop()
        if label == _LATENCY_LABELS[0][0]:
            start_up = _p95([timed_hook("ls -la", layout.nested) for _ in range(START_UP_SAMPLES)])
            sys.stdout.write(f"\nhook start-up p95 {start_up * 1000:.0f} ms ({START_UP_SAMPLES} runs); "
                             f"Windows budget would be {RS.windows_budget(start_up):.2f} s\n")
        hook, noop = _interleaved(timed_hook, timed_noop, _rule_cases(layout))
        _check_latency(label, hook, noop, ceiling)


def test_the_latency_bound_reads_load_off_the_no_op_and_nothing_else() -> None:
    """The formula on fixed figures: no clock, no spawn. A quiet no-op leaves the warn level at the ceiling and the hard
    bound at twice it (the old test's 1x and 2x); a 4x-loaded no-op gives 4x of each; a no-op faster than the reference
    never tightens either; and the factor stops at 8, so a no-op 20x its reference gets 8x, not 20x."""
    assert _latency_warn_level(0.4, NOOP_REF_S / 2) == pytest.approx(0.4)
    assert _latency_bound(0.4, NOOP_REF_S / 2) == pytest.approx(0.8)
    assert _latency_bound(0.4, NOOP_REF_S) == pytest.approx(0.8)
    assert _latency_warn_level(0.4, NOOP_REF_S * 4) == pytest.approx(1.6)
    assert _latency_bound(0.4, NOOP_REF_S * 4) == pytest.approx(3.2)
    assert _latency_warn_level(0.4, NOOP_REF_S * 8) == pytest.approx(3.2)
    assert _latency_warn_level(0.4, NOOP_REF_S * 20) == pytest.approx(3.2), "the load factor is capped at 8"
    assert _latency_bound(0.4, NOOP_REF_S * 20) == pytest.approx(6.4)
    quiet_hook, loaded_hook = 0.14, 0.14 * 6  # each slowed as much as its no-op: both pass
    assert quiet_hook <= _latency_bound(0.4, NOOP_REF_S / 2)
    assert loaded_hook <= _latency_bound(0.4, NOOP_REF_S * 6)
    assert 0.9 > _latency_bound(0.4, NOOP_REF_S / 2), "a hook at 0.9 s beside a quiet no-op is a regression, not load"


def test_the_latency_check_raises_on_a_hook_slowed_past_its_bound(tmp_path) -> None:
    """The planted control, through the shipped check. The run's own no-op samples give the bound once; the real hook,
    started late by 1.25 times that bound, is one sample (its time includes the sleep, so it is over the bound whatever the
    host does); the same ``_check_latency`` the main test calls must raise on it. Loosen or drop that check and this
    test goes red."""
    ceiling = 0.4 if not WINDOWS else 1.0
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    timed_hook, timed_noop = _hook_runner(layout, plain_home(tmp_path / "home"))
    timed_hook("ls -la", layout.nested)
    noop = [timed_noop() for _ in range(3)]
    bound = _latency_bound(ceiling, statistics.median(noop))
    cmd, cwd = _rule_cases(layout)[0]
    slowed = [timed_hook(cmd, cwd, sleep=1.25 * bound)]
    with pytest.raises(AssertionError):
        _check_latency("planted", slowed, noop, ceiling)


def test_the_windows_budget_never_exceeds_four_seconds_or_falls_below_its_floor() -> None:
    """The derived Windows budget stays between its floor and 4 s at any start-up, however slow or fast; a fact about the
    formula, no measurement. The exact-value test above (``test_the_windows_budget_is_four_seconds_less_the_startup_with_a_floor``)
    pins the max, so this one only holds the range."""
    for start_up in (0.0, 0.27, 1.0, 2.5, 3.9, 10.0, 60.0):
        assert RS.WINDOWS_BUDGET_FLOOR_S <= RS.windows_budget(start_up) <= 4.0, start_up


def test_the_stop_comparison_leaves_the_hooks_own_timeout_a_margin() -> None:
    """The SubagentStop comparison runs before the nudge verb and takes ``AT_STOP_S``; hooks.json gives the stop hook 10 s."""
    hooks = json.loads((PROJECT_ROOT / "conexus" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    entries = [h for e in hooks["hooks"]["SubagentStop"] for h in e["hooks"]]
    timeout = min(int(h["timeout"]) for h in entries)
    assert O.AT_STOP_S + 3.0 <= timeout, f"AT_STOP_S {O.AT_STOP_S} leaves under 3 s of the stop hook's {timeout} s for the nudge verb"
    assert O.MAX_S <= 1.0, "the PreToolUse oracle keeps the RDR's one second"
