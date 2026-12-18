# SPDX-License-Identifier: AGPL-3.0-or-later
"""Row A's deny text for a command the payload cwd alone sent to the main checkout (RDR-260, nexus-h0krx.22).

In a subagent a ``cd`` made in an earlier Bash call does not carry over (Claude Code, sub-agents page): every call starts in the
main conversation's cwd. A bare ``git add`` after such a ``cd`` really runs in the primary, so the deny says so and names the two
shapes that work. When the text has a ``cd``, ``-C``, ``--git-dir`` or ``--work-tree`` of its own, the older text (chain with ``&&``
after ``cd``, or use ``git -C``) is the right advice and is kept.
"""
from __future__ import annotations

import pathlib

import pytest

from tests import _git_target_cases as C  # noqa: F401 -- puts the routing directory on sys.path
from tests import _git_target_repos as R

import _git_target as G  # noqa: E402 -- the repos module puts the routing directory on sys.path
import _git_target_resolver as RS  # noqa: E402

NOCD = "lost in a subagent"


@pytest.fixture(scope="module")
def layout(tmp_path_factory: pytest.TempPathFactory) -> R.Layout:
    return R.build(tmp_path_factory.mktemp("nocd") / "repos", settings={"subagent_git": "target"})


def _deny(layout: R.Layout, command: str, cwd: pathlib.Path) -> "G.Verdict | None":
    for name in ("<primary>", "<nested>", "<scratch>", "<common>"):  # Git Bash spells a path with forward slashes: an unquoted backslash is an escape there
        command = command.replace(name, {"<primary>": layout.primary, "<nested>": layout.nested, "<scratch>": layout.scratch,
                                         "<common>": layout.common}[name].as_posix())
    return G.verdict(command, str(cwd), None, resolver=RS.GitResolver([str(layout.primary)], RS.Budget(10.0)))


@pytest.mark.parametrize("command", [
    "git commit -m x", "git add f.txt", "git reset HEAD~1", "git push origin HEAD", "git -c core.fsmonitor=x status",
    "GIT_CONFIG_GLOBAL=/tmp/x git log", "git -c core.fsmonitor=touch status", "git --config-env=a.b=V status", "GIT_CONFIG_PARAMETERS=x git log",
    "git status && git commit -m x", "git log | git commit -F -", "LC_ALL=C git add f.txt",
])
def test_a_bare_git_command_in_the_primary_is_told_a_cd_from_an_earlier_call_is_not_kept(layout: R.Layout, command: str) -> None:
    v = _deny(layout, command, layout.primary)
    assert v is not None and v.row == "A", (command, v)
    m = v.message
    assert NOCD in m and "subagent" in m and "earlier" in m, m
    assert "git -C <worktree>" in m and "cd <worktree> && git" in m and "in one call" in m, m
    assert "main checkout" in m
    assert "stop and hand back" in m.lower() and "do not reword or reroute" in m.lower() and "violation, not a workaround" in m
    assert len(m.encode("utf-8")) <= 400, len(m.encode("utf-8"))
    assert len(m.encode("utf-8")) <= 400 - G.FORCED_CLAUSE_RESERVE, f"the forced-strict clause needs {G.FORCED_CLAUSE_RESERVE} bytes of room ({len(m.encode('utf-8'))}): {m}"
    assert "if you cd'd" in m.lower(), "the cd is a hedge: the reason may be a flag"


@pytest.mark.parametrize("command, cwd", [
    ("cd <primary> && git commit -m x", "nested"), ("git -C <primary> commit -m x", "nested"), ("git -C <primary> commit -m x", "primary"),
    ("cd <primary> && git commit -m x", "primary"), ("cd <nested>; cd <primary>; git add f", "primary"),
    ("git --git-dir=<common> --work-tree=<primary> commit -m x", "nested"), ("GIT_DIR=<common> git commit -m x", "primary"),
    ("cd <scratch> && git -C <primary> commit -m x", "primary"), ("git commit -m x && cd <nested>", "primary"),
    ("sudo -D <primary> git commit -m x", "nested"), ("sudo --chdir=<primary> git commit -m x", "nested"),
    ("git -c core.worktree=<nested> commit -m x", "primary"), ("GIT_COMMON_DIR=<common> git commit -m x", "primary"),
    ("GIT_OBJECT_DIRECTORY=<scratch> git commit -m x", "primary"), ("eval cd <nested>; git commit -m x", "primary"),
    ("source ./f; git commit -m x", "primary"),
])
def test_a_command_with_its_own_cd_or_dash_c_keeps_the_older_text(layout: R.Layout, command: str, cwd: str) -> None:
    v = _deny(layout, command, {"primary": layout.primary, "nested": layout.nested}[cwd])
    assert v is not None and v.row == "A", (command, cwd, v)
    assert NOCD not in v.message, v.message
    assert "In your worktree, use && after cd or git -C." in v.message, v.message
    assert len(v.message.encode("utf-8")) <= 400


@pytest.mark.parametrize("command, name", [
    ("SSH_ASKPASS=x git fetch origin", "SSH_ASKPASS="), ("GIT_CONFIG_PARAMETERS=x git log", "PARAMETERS="), ("GIT_TRACE=<primary>/t git status", "GIT_TRACE="),
    ("GIT_TRACE2_EVENT=<primary>/t git status", "EVENT="), ("git -c core.pager=x log", "core.pager"), ("GIT_EXTERNAL_DIFF=x git diff", "GIT_EXTERNAL_DIFF="),
    ("declare -n r=HOME; git status", "name reference"),
])
def test_the_deny_text_names_what_denied_it(layout: R.Layout, command: str, name: str) -> None:
    """The reason the guard gives (the variable, the flag) survives the cut to 400 bytes, with the forced-strict room kept."""
    v = _deny(layout, command, layout.primary)
    assert v is not None and v.row == "A", (command, v)
    assert name in v.message, v.message
    assert len(v.message.encode("utf-8")) <= 400 - G.FORCED_CLAUSE_RESERVE, len(v.message.encode("utf-8"))
    assert "((" not in v.message and "))" not in v.message


def test_the_nocd_text_is_cut_by_bytes_and_stays_under_the_cap() -> None:
    for char in ("a", "é", "中", "\U0001f600"):
        text = G._text("A-nocd", what=char * 300, target=char * 300)
        assert len(text.encode("utf-8")) <= 400 and text.encode("utf-8").decode("utf-8") == text
        assert "violation, not a workaround" in text and "cd <worktree> && git" in text


def test_a_command_aimed_at_a_worktree_from_the_primary_is_allowed_and_says_nothing(layout: R.Layout) -> None:
    assert _deny(layout, "git -C <nested> status", layout.primary) is None


def test_the_reserve_is_the_longest_clause_the_gate_can_name() -> None:
    """The labels the forced-strict clause can name are ``_audience``'s, and the reserve covers the longest."""
    import _audience as AU  # noqa: PLC0415 -- the hooks scripts directory is on sys.path through the cases module

    labels = {AU.PROJECT_LABEL, AU.HEAD_LABEL, AU.CWD_LABEL, AU.USER_LABEL}
    assert labels == set(G.CLAUSE_LABELS), "a label the clause can name is not in _git_target.CLAUSE_LABELS"
    assert G.FORCED_CLAUSE_MIN == len("the full guard applies because `") + max(map(len, labels)) + len("` could not be read")
    assert G.FORCED_CLAUSE_RESERVE == G.FORCED_CLAUSE_MIN + 4


@pytest.mark.parametrize("key", ["A", "A-nocd", "S", "FAIL"])
@pytest.mark.parametrize("what", ["commit", "status (SSH_ASKPASS=)", "status (GIT_CONFIG_PARAMETERS=)", "x" * 300, "\u4e2d" * 120, "\U0001f600" * 80])
def test_every_row_text_leaves_room_for_the_whole_forced_clause_head(key: str, what: str) -> None:
    """Whatever the verb, reason and target, the text plus `` (the full guard applies because `<file>` could not be read)`` fits in
    400 bytes for every file the clause can name, so the gate never cuts it before ``could not be read``."""
    text = G._text(key, what=what, target="/very/long/path/to/the/primary/checkout/" * 4, why=what, step=what)
    for label in G.CLAUSE_LABELS:
        clause = "the full guard applies because `" + label + "` could not be read"
        assert len((text + " (" + clause + ")").encode("utf-8")) <= 400, (key, label, len(text.encode("utf-8")))
