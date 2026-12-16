# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``target`` rule beside its case table (RDR-260 Phase 1): failure paths with an injected resolver, the subset laws, the
bypass catalogue, the replay, the pinned git and the HEAD-ask cost. The oracle and its routing-log lines are in
``tests/test_git_target_oracle.py``.

``tests/test_git_target_rule.py`` drives the whole case table through the hook as a subprocess. These tests call
``_git_target.verdict`` and the guard's ``body`` in process where a test needs a resolver that raises or sleeps, a loop over
every case, or the module's own tables.
"""
from __future__ import annotations

import contextlib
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
from tests._platform import WINDOWS_SHEBANG, install_windows_exe_fake
from tests.hooks.audience_harness import plain_home, write_user_settings

import _git_target as G  # noqa: E402 -- the cases module puts the routing directory on sys.path
import _git_target_oracle as O  # noqa: E402
import _git_target_parse as P  # noqa: E402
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
            "<primary-win>": str(p), "<primary-fwd>": p.as_posix(), "<primary-msys>": str(p), "<primary-name>": p.name,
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


# ---- a drive letter after one slash (nexus-h0krx.6) -----------------------------------------------------------------------------------
# `S=<scratch>/s-$$` that never ran leaves `$S/C:/Users/x/primary/r` as `/C:/Users/x/primary/r`. Windows resolves that as `C:/Users/x/primary/r`,
# so the guard must place it in the primary. The tests force Windows path semantics (`os.name`) around the pure calls only, so they run on
# macOS and Linux too (pytest and pathlib must not see the forged name).


@contextlib.contextmanager
def _as_os(name: str):
    old = os.name
    os.name = name
    try:
        yield
    finally:
        os.name = old


def _as_windows():
    return _as_os("nt")


def _fwd(path: "str | None") -> "str | None":
    return None if path is None else path.replace("\\", "/")


@pytest.mark.parametrize("raw,expected", [
    ("/C:/Users/x/primary/r", "C:/Users/x/primary/r"),
    ("/c:\\Users\\x", "c:\\Users\\x"),
    ("/C:/", "C:/"),
    ("/C:", "/C:"),  # no separator after the colon: not a drive path
    ("/C:x", "/C:x"),
    ("//C:/x", "//C:/x"),  # two slashes: a UNC prefix, left to the platform
    ("/c/Users/x", "C:/Users/x"),  # the MSYS spelling is still read
    ("C:/x", "C:/x"),
    ("/usr/x", "/usr/x"),
])
def test_a_drive_letter_after_one_slash_is_read_as_the_drive_on_windows(raw: str, expected: str) -> None:
    with _as_windows():
        got = G._native(raw)
    assert got == expected


def test_a_drive_letter_after_one_slash_is_left_alone_off_windows() -> None:
    with _as_os("posix"):
        drive = G._native("/C:/Users/x")
        msys = G._native("/c/Users/x")
    assert drive == "/C:/Users/x"
    assert msys == "/c/Users/x"


def test_every_reading_of_a_path_places_a_slash_drive_path_on_the_drive() -> None:
    """The lexical join, the raw join and the physical join all take the drive reading, and so does ``cd``."""
    with _as_windows():
        lex = _fwd(G._join("/base", "/C:/Users/x/primary/r", {}))
        lex_abs = _fwd(G._join(None, "/C:/Users/x/primary/r", {}))
        raw = _fwd(G._raw_path("/base", "/C:/Users/x/../y", {}))
        cd1 = _fwd(P._cd_target(["/C:/Users/x/primary"], None, {}, False))
        cd2 = _fwd(P._cd_target(["/C:\\Users\\x"], "/base", {}, False))
    assert lex == "C:/Users/x/primary/r"
    assert lex_abs == "C:/Users/x/primary/r"
    assert raw == "C:/Users/x/../y"
    assert cd1 == "C:/Users/x/primary"
    assert cd2 == "C:/Users/x"
    if not WINDOWS:
        assert G._join("/base", "/C:/x", {}) == "/C:/x"
        assert P._cd_target(["/C:/x"], None, {}, False) == "/C:/x"


def test_an_unset_name_before_a_primary_path_is_placed_in_the_primary_on_windows() -> None:
    """The case ``cd <sibling> && S=<scratch>/s-$$; git clone URL $S/<primary>/r``: with the cd failed, ``$S`` is empty and the
    destination is ``/<primary>/r``, which on Windows (``C:/...``) reads as ``/C:/...``."""
    classified: list[str] = []

    class Res:
        def classify(self, path: str) -> str:
            classified.append(_fwd(path))
            return "primary" if _fwd(path).startswith("C:/repos/primary") else "elsewhere"

    ctx = type("Ctx", (), {"res": Res()})()
    with _as_windows():
        placed = G._place(ctx, "/base", "/C:/repos/primary/r", {})
    assert placed == "primary"
    assert "C:/repos/primary/r" in classified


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


def test_the_stop_hook_still_delivers_its_nudge_when_the_comparison_takes_its_whole_budget(tmp_path: pathlib.Path) -> None:
    """hooks.json gives the SubagentStop hook a timeout and Claude Code cancels the hook silently at that mark, so
    the nudge would vanish. Run the real shim (``nx_hook_shim.main``) with the oracle forced to its worst case (the
    comparison sleeps ``AT_STOP_S``) and a stub ``nx-hook`` that prints a nudge: the nudge must reach stdout with at
    least 3 s to spare (an ASSUMED figure for the real verb's own cost: the stub returns at once, so nothing here measures it) under the timeout the registration gives the hook."""
    hooks = json.loads((PROJECT_ROOT / "conexus" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    timeout = min(int(h["timeout"]) for e in hooks["hooks"]["SubagentStop"] for h in e["hooks"])
    layout = R.build(tmp_path / "repos", settings={"subagent_git": "target"})
    home = plain_home(tmp_path / "home")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub_script = "import sys\nsys.stdin.buffer.read()\nprint('NUDGE-DELIVERED')\n"
    if WINDOWS:
        # The plugin's PATH lookup refuses a .cmd/.bat hit, so the stub is a real nx-hook.exe (setuptools' console launcher
        # running nx-hook-script.py beside it).
        install_windows_exe_fake(bindir, "nx-hook", WINDOWS_SHEBANG + "\n" + stub_script)
    else:
        stub = bindir / "nx-hook"
        stub.write_text(f"#!{sys.executable}\n" + stub_script, encoding="utf-8")
        stub.chmod(0o755)
    code = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        f"sys.path.append({str(SCRIPTS / 'routing')!r})\n"
        "import _audience\n"
        f"_audience._ACCOUNT_HOME_OVERRIDE = {home!r}\n"
        "import _git_target_oracle as O\n"
        "O.compare_and_store = lambda *a, **k: time.sleep(O.AT_STOP_S)\n"
        "import nx_hook_shim as shim\n"
        "sys.exit(shim.main(['subagent-stop-t1-nudge']))\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["CLAUDE_PROJECT_DIR"] = str(layout.primary)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["NX_TOOLS_DIR"] = str(tmp_path / "no-tools")  # the shim reads the generation layout before PATH: never the developer's install
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code], input=json.dumps({"cwd": str(layout.primary), "session_id": "s"}).encode(),
                          capture_output=True, env=env, timeout=timeout + 20)
    elapsed = time.monotonic() - started
    assert done.returncode == 0 and b"NUDGE-DELIVERED" in done.stdout, (done.returncode, done.stdout, done.stderr)
    assert elapsed >= O.AT_STOP_S, "non-vacuity: the comparison really took its whole budget"
    assert elapsed + 3.0 <= timeout, f"the stop hook took {elapsed:.1f} s of its {timeout} s registration timeout"


def test_the_pre_tool_use_oracle_keeps_the_rdrs_one_second() -> None:
    assert O.MAX_S <= 1.0, "the PreToolUse oracle keeps the RDR's one second"


# ---- the cd habit is where an agent reads it (nexus-h0krx.7) ------------------------------------------------------------------------


def test_the_cd_habit_is_in_every_place_an_agent_reads_it() -> None:
    """After a `cd`, git is chained with `&&` or given `-C`: the rules file (for the agent's own commands too, inside the 8,000-character
    cap the hook enforces), the shared agent protocol, the SubagentStart Git row and row A's deny text."""
    root = pathlib.Path(__file__).resolve().parents[1]
    rules = (root / ".nexus" / "subagent-rules.md").read_text(encoding="utf-8")
    assert len(rules) <= 8000, f"the hook leaves a rules file over 8,000 characters out ({len(rules)})"
    assert "in your own commands" in rules and "chain git with `&&` or use `git -C <your worktree>`" in rules
    protocol = (root / "conexus" / "resources" / "agent-shared" / "CONTEXT_PROTOCOL.md").read_text(encoding="utf-8")
    assert "chain the git command with `&&`" in protocol and "`git -C <worktree>`" in protocol
    row = (root / "src" / "nexus" / "hooks" / "subagent_start.py").read_text(encoding="utf-8")
    assert "After `cd`, use `&&` or `git -C`." in row
    text = G._text("A", what="commit", target="/p/primary")
    assert "In your worktree, use && after cd or git -C." in text and "stop and hand back" in text


# ---- round 4 (nexus-h0krx.4): text the reader cannot follow ----------------------------------------------------------------------------


def _causes(command: str) -> list[str]:
    import _git_target_parse as P  # noqa: PLC0415

    return list(P.parse(command, "/work").unresolved)


@pytest.mark.parametrize("text,expected", [
    ("git -C $W add f", {"W"}), ('git -C "$W" add f', set()), ("git -C ${W} $X", {"W", "X"}), ('echo "$(git -C $W x)"', {"W"}),
    ("echo '$W'", set()), ("echo $'a\\'$W'", set()), ('echo "a $W b"', set()), ("echo $@ $1 \"$2\"", {"@", "1"}), ('echo `git $W`', {"W"}),
    ('echo "`git -C $W x`"', {"W"}), ("echo \\$W", set()), ('x="$W"; git $V', {"V"}),
])
def test_unquoted_names_reads_the_names_a_text_expands_outside_quotes(text: str, expected: set) -> None:
    import _git_target_parse as P  # noqa: PLC0415

    assert set(P.unquoted_names(text)) == expected


def test_every_round_four_cause_fires_on_a_case_of_the_table() -> None:
    """Non-vacuity: each unresolved-text cause the code names is the cause of at least one deny row, and the allow rows next to it are not."""
    fired: set[str] = set()
    for c in C.CASES:
        if "round4" in c.tags and c.row and "<" in c.cmd:
            fired |= set(_causes(c.cmd.replace("<primary>", "/p").replace("<sibling>", "/s").replace("<nested>", "/n")))
    assert {"alias-syntax", "trap-text", "command-word", "word-split"} <= fired, fired


def test_unresolved_text_denies_only_when_it_holds_a_git_word() -> None:
    import _git_target_parse as P  # noqa: PLC0415

    assert _causes("alias g='a; b'; make test") == ["alias-syntax"]
    assert not any(P.git_call(c) for c in P.parse("alias g='a; b'; make test", "/work").cmds)
    synthetic = [c for c in P.parse("alias g='a; b'; git status", "/work").cmds if c.words[:2] == ["git", "alias-syntax"]]
    assert len(synthetic) == 1 and synthetic[0].dirs == (None,)
    assert [c.words for c in P.parse("$G add f", "/work").cmds if c.words[0] == "git"] == [["git", "command-word"]]  # an expansion and a git verb
    # a value whose own text holds the git word the command's text does not (`$'gi''t'` reads as `$git` once the quotes are gone)
    assert [c for c in P.parse("alias g=$'gi''t'; g", "/work").cmds if c.words[:2] == ["git", "alias-syntax"]]


@pytest.mark.parametrize("flag,valued,expected", [
    ("-la", {"-a"}, (2, "a", "")), ("-ao", {"-f", "-o"}, (2, "o", "")), ("-ox", {"-f", "-o"}, (1, "o", "x")), ("-nu", {"-u"}, (2, "u", "")),
    ("-iC", {"-C", "-u"}, (2, "C", "")), ("-C/x", {"-C"}, (1, "C", "/x")), ("-ip", {"-u"}, (1, None, "")), ("-10", {"-n"}, (1, None, "")),
])
def test_a_wrappers_option_cluster_is_read_letter_by_letter(flag: str, valued: set, expected: tuple) -> None:
    import _git_target_parse as P  # noqa: PLC0415

    assert P._cluster(flag, frozenset(valued)) == expected


@pytest.mark.parametrize("verb,args,expected", [
    ("format-patch", ["-ko", "d", "-1"], ["d"]), ("format-patch", ["-no../d", "-1"], ["../d"]), ("format-patch", ["-ksno", "d"], ["d"]),
    ("archive", ["-vo", "x.tar", "HEAD"], ["x.tar"]), ("format-patch", ["-k", "-1"], []), ("format-patch", ["--", "-ko", "d"], []),
    ("archive", ["--format=tar", "HEAD"], []), ("diff", ["-ko", "d"], []),
])
def test_output_paths_reads_o_inside_a_short_cluster(verb: str, args: list, expected: list) -> None:
    assert T.output_paths(verb, args) == expected


# ---- round 5 (nexus-h0krx.4): a git word hidden by quotes or backslashes; `[[` as an argument; the gate and the parser read git the same way ----


@pytest.mark.parametrize("text", [
    'gi""t add f', "g\\it add f", "\"gi\"t add f", "g'i't add f", "alias h='gi\"\"t'", "/usr/bin/gi\"\"t add f", "\"/usr/bin/\"g\\it add f", "gi\\\nt add f",
])
def test_a_git_word_split_by_quotes_or_backslashes_is_a_git_word(text: str, monkeypatch) -> None:
    import _git_target_parse as P  # noqa: PLC0415

    assert P.has_git_text(text) and P.has_git_word(text), text
    monkeypatch.setattr(P, "unquote", lambda t: t)  # revert the stripping: the same text holds no git word
    assert not P.has_git_text(text) and not P.has_git_word(text), text


@pytest.mark.parametrize("text", ['echo "gi" "t"', "echo gi t", 'echo "digit" l\\s', "ls 'x'\"y\"", "github.com/x", "echo '.git'", 'echo "a-git"', "echo gi; echo t"])
def test_the_stripping_does_not_join_words_or_find_a_git_word_in_other_names(text: str) -> None:
    import _git_target_parse as P  # noqa: PLC0415

    assert not P.has_git_text(text), text


def test_an_alias_value_or_a_trap_body_with_a_quote_split_git_word_makes_the_text_a_git_command() -> None:
    import _git_target_parse as P  # noqa: PLC0415

    for text in ("alias h='gi\"\"t'; cd /p; h add f", "alias h='cd /p;echo'; h; gi\"\"t add f", "trap 'c\"\"d /p' DEBUG; g\\it add f"):
        parsed = P.parse(text, "/work")
        assert parsed.unresolved and parsed.git_text, text
        assert [c.words for c in parsed.cmds if c.words[:1] == ["git"] and c.words[1:2] == [parsed.unresolved[0]]], text
    assert not P.parse("alias h='\"ls\"'; h -l", "/work").git_text


@pytest.mark.parametrize("command", [
    "/usr/bin/gi? add f", "$'\\x67it' add f", '"$G" add f', "$G$H add f", 'gi""t add f', "g\\it add f", "$G add f", "ls -la", "cd /p && git add f", "echo $'a\\nb'",
    "/usr/bin/gi[t] add f", "{git,-C,/p,add,f}", "git-add f", "env FOO=1 \"git\" add f", "echo ok", "",
])
def test_the_gate_trigger_and_the_parsers_git_text_agree(command: str) -> None:
    """The gate skips the rule when its trigger finds no git in the text: it must read the text as the parser does, or a command the parser
    would deny never reaches it."""
    import _git_target_gate as GT  # noqa: PLC0415
    import _git_target_parse as P  # noqa: PLC0415

    assert GT.trigger(command) is P.has_git_text(command) is G.verdict_relevant(command), command
    if command in ("/usr/bin/gi? add f", "$'\\x67it' add f", 'gi""t add f', "g\\it add f", "$G add f"):
        assert GT.trigger(command), command


def test_a_double_bracket_opens_a_test_only_as_the_first_word_of_a_command() -> None:
    import _git_target_parse as P  # noqa: PLC0415

    def synthetic(text: str) -> list:
        return [c for c in P.parse(text, "/work").cmds if c.words[:2] == ["git", "command-word"]]

    for text in ("echo [[; $X /p; git add f", "read G; : [[ ; $G add f", "read G; printf %s [[ ; $G add f", 'read G; "[[" ; $G add f',
                 "read G; test [[ ; $G add f", "read G; X=1 [[ ; $G add f", "read G; [[ x ]]; \"[[\"; $G add f", "read G; echo [[; [[ x ]]; $G add f"):
        assert synthetic(text), text
    for text in ("[[ -n $a && $b == x ]] && git status", "if [[ -n $a && $b == x ]]; then git status; fi", "! [[ -n $a && $b == x ]] && git status",
                 "[[ x ]] && [[ -n $a && $b == y ]]; git status"):
        assert not synthetic(text), text
    assert P._dbrack_opens("[[ a ]]; echo [[ ; \"[[\"; '[[' x; \\[[ ; a[[ ; ${x}[[") == 2
