# SPDX-License-Identifier: AGPL-3.0-or-later
"""The word readers of the ``target`` mode (RDR-260, nexus-h0krx.14 to .18), without a repository.

``tests/_git_target_cases_words.py`` drives the same five escapes through the hook against real repositories; these tests hold the
pieces under it: what is an array word, which ``$( )`` body is data, what the git-text test sees in a command word, and where
``sudo`` and ``chdir`` send the command that follows.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

_ROUTING = str(pathlib.Path(__file__).parent.parent / "conexus" / "hooks" / "scripts" / "routing")
if _ROUTING not in sys.path:
    sys.path.insert(0, _ROUTING)

import _git_target_parse as P  # noqa: E402
import _git_target_words as W  # noqa: E402

SUBST = W.SUBST


@pytest.mark.parametrize("word", ["$@", "${@}", "${@:2}", "${args[@]}", "${!args[@]}", "${a[@]/x/y}", "x$@y", "--o=${a[@]}", "${(@)a}"])
def test_array_expansions_are_array_words(word: str) -> None:
    assert W.array_word(word)


@pytest.mark.parametrize("word", ["$1", "$*", "${*}", "${a[0]}", "${a[*]}", "$X", "${X}", "$$", "@", "a[@]", "--output=x", "HEAD", "${#a}"])
def test_one_word_expansions_are_not(word: str) -> None:
    assert not W.array_word(word)


@pytest.mark.parametrize("body", [
    "git rev-parse HEAD", "git rev-parse --short HEAD", "git rev-parse --short=7 HEAD", "git rev-parse --abbrev-ref HEAD", "git rev-parse --show-toplevel",
    "git merge-base HEAD origin/develop", "git describe --tags --always", "git symbolic-ref --short HEAD", "git branch --show-current",
    "git rev-list -n1 HEAD", "git rev-list --max-count=3 HEAD", "git rev-parse HEAD~1", "git rev-parse HEAD:f.txt",
])
def test_data_bodies(body: str) -> None:
    assert W.data_substitution(body)


@pytest.mark.parametrize("body", [
    "echo --output=x", "cat flags.txt", "printf %s --output=x", "git rev-parse --flags --output=x", "git rev-parse --sq-quote --output=x", "git rev-parse $X",
    "git rev-parse HEAD; echo x", "git rev-parse HEAD | cat", "git rev-parse $(echo HEAD)", "git rev-parse `x`", "git log -1", "git rev-parse -- x",
    "git -C x rev-parse HEAD", "/usr/bin/git rev-parse HEAD", "git rev-parse " + SUBST, "git rev-parse 'unclosed", "", "git", "git rev-parse --output=x",
    "git rev-parse *", "git rev-parse HEAD > f", "git branch -D x", "git rev-list -o x HEAD",
])
def test_other_bodies_may_print_a_flag(body: str) -> None:
    assert not W.data_substitution(body)


@pytest.mark.parametrize("word,expected", [
    (SUBST, True), ("-" + SUBST, True), ("--" + SUBST, True), (SUBST + "..HEAD", True), (SUBST + "/x", True),
    ("--format=" + SUBST, False), ("x" + SUBST, False), ("HEAD", False), ("-x", False), ("", False),
])
def test_a_word_that_starts_with_a_substitution(word: str, expected: bool) -> None:
    assert W.subst_flag_word(word) is expected


def test_supplies_flag_reads_the_bodies() -> None:
    assert W.supplies_flag(["$@"], ())
    assert W.supplies_flag([SUBST], ("echo --output=x",))
    assert W.supplies_flag([SUBST], None), "bodies that cannot be tied to the command are read as not data"
    assert W.supplies_flag([SUBST, SUBST], ("git rev-parse HEAD", "cat f")), "one body that is not data is enough"
    assert not W.supplies_flag([SUBST], ("git rev-parse HEAD",))
    assert not W.supplies_flag(["--format=" + SUBST], ("echo x",))
    assert not W.supplies_flag(["-x", "HEAD"], ())
    assert not W.supplies_flag(["--", "$@"], ()), "after -- every word is a path"
    assert not W.supplies_flag(["--", SUBST], ("echo x",))


def test_output_flag_verbs() -> None:
    for verb in ("diff", "log", "show", "archive", "format-patch", "rev-list", "range-diff", "cherry-pick", "shortlog", "blame"):
        assert W.takes_output_flag(verb, []), verb
    for verb in ("add", "commit", "tag", "merge", "checkout", "push", "pull", "fetch", "notes", "reset", "restore", "rm", "mv", "switch"):
        assert not W.takes_output_flag(verb, []), verb
    assert W.takes_output_flag("stash", ["show"]) and W.takes_output_flag("stash", []) and W.takes_output_flag("stash", ["list"])
    assert not W.takes_output_flag("stash", ["push"]) and not W.takes_output_flag("stash", ["pop"])


@pytest.mark.parametrize("text", [
    "/usr/bin/gi? -C /p add f", "/usr/bin/gi[t] -C /p add f", "$G -C /p add f", '"$G" -c core.x=y -C /p add f', "${G} --work-tree=/p add f",
    "$G --no-pager -C /p commit -m x", "/usr/bin/gi* --git-dir /p/.git add f", "x; $G -C /p add f", "$'g'$'it' -C /p add f", "$'g'$'it' add f",
    '$"g"$"it" add f', "$G add f", "/usr/bin/gi[t] add f",
])
def test_the_git_text_test_sees_an_expansion_then_options_then_a_verb(text: str) -> None:
    assert P.has_git_text(text), text


@pytest.mark.parametrize("text", [
    "$MAKE -C build all", "$PY -c 'print(1)'", "/usr/bin/pyth? -c x", "$TAR -C out -xf a.tar", "$SH -c 'ls'", "$X --version", "$X -C", "echo $X -C dir",
    "$G; add f", "$HOME/bin/tool -c x", "make -C dir all",
])
def test_and_sees_nothing_in_other_words(text: str) -> None:
    assert not P.has_git_text(text), text


def test_unquote_spells_an_ansi_c_word() -> None:
    assert P.unquote("$'g'$'it'") == "git"
    assert P.unquote('$"g"$"it"') == "git"
    assert P.unquote("a$b") == "a$b", "a dollar sign that is not in front of a quote stays"


def _chdir(command: str) -> "str | None":
    cmd = next(c for c in P.parse(command, "/cwd").cmds if c.name == "git")
    return cmd.env_chdir


@pytest.mark.parametrize("command,expected", [
    ("sudo -D /x git add f", "/x"), ("sudo --chdir=/x git add f", "/x"), ("sudo --chdir /x git add f", "/x"), ("sudo -nD /x git add f", "/x"),
    ("sudo -D/x git add f", "/x"), ("sudo -u root -D /x git add f", "/x"), ("sudo -R /x git add f", W.UNPLACED_DIR),
    ("sudo --chroot=/x git add f", W.UNPLACED_DIR), ("sudo -nR /x git add f", W.UNPLACED_DIR), ("sudo git add f", None), ("sudo -u root git add f", None),
    ("sudo -i git add f", None), ("env -C /x git add f", "/x"), ("sudo -D /a env -C /b git add f", "/b"), ("sudo -D /a env -C b git add f", W.UNPLACED_DIR),
    ("sudo -D a env -C /b git add f", "/b"), ("sudo -R /a sudo -D /b git add f", W.UNPLACED_DIR),
])
def test_sudo_and_env_say_where_the_command_runs(command: str, expected: "str | None") -> None:
    assert _chdir(command) == expected, command


def test_a_name_that_holds_sudo_is_read_again() -> None:
    parsed = P.parse("w=sudo; $w -D /x git add f", "/cwd")
    assert next(c for c in parsed.cmds if c.name == "git").env_chdir == "/x"


def test_eval_source_and_dot_leave_the_directory_unknown() -> None:
    for text in ('eval "cd /x"', "source f", ". f", "builtin eval x"):
        parsed = P.parse(text + "; git add f", "/cwd")
        git = next(c for c in parsed.cmds if c.name == "git")
        assert W.TEXT_DIR in git.dirs and "/cwd" in git.dirs, text
    parsed = P.parse("git add f; eval x", "/cwd")
    assert next(c for c in parsed.cmds if c.name == "git").dirs == ("/cwd",), "text that runs after the git moves nothing for it"


def test_chdir_is_a_cd() -> None:
    parsed = P.parse("chdir /x && git add f", "/cwd")
    assert next(c for c in parsed.cmds if c.name == "git").dirs == ("/x",)
    assert parsed.has_dir_change


def test_a_command_holds_the_bodies_of_its_substitutions() -> None:
    parsed = P.parse("git log $(git rev-parse HEAD) $(echo x)", "/cwd")
    git = next(c for c in parsed.cmds if c.name == "git" and c.args[:1] == ["log"])
    assert git.subst_bodies == ("git rev-parse HEAD", "echo x")
    assert next(c for c in P.parse("git status", "/cwd").cmds).subst_bodies == ()
