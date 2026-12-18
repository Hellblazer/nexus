# SPDX-License-Identifier: AGPL-3.0-or-later
"""The word readers of the ``target`` mode (RDR-260, nexus-h0krx.14 to .18), without a repository.

``tests/_git_target_cases_words.py`` drives the same five escapes through the hook against real repositories; these tests hold the
pieces under it: what is an array word, which ``$( )`` body is data, what the git-text test sees in a command word, and where
``sudo`` and ``chdir`` send the command that follows.
"""
from __future__ import annotations

import os
import pathlib
import sys
import time

import pytest

_ROUTING = str(pathlib.Path(__file__).parent.parent / "conexus" / "hooks" / "scripts" / "routing")
if _ROUTING not in sys.path:
    sys.path.insert(0, _ROUTING)

import _git_target_parse as P  # noqa: E402
import _git_target_words as W  # noqa: E402

SUBST = W.SUBST


@pytest.mark.parametrize("word", [
    "$@", "${@}", "${@:2}", "${args[@]}", "${!args[@]}", "${a[@]/x/y}", "x$@y", "--o=${a[@]}", "${(@)a}", "$*", "${*}", "${a[*]}", "${*:1}",
    "$arr[@]", "$argv[@]", "$argv[*]", "$@$@",
])
def test_array_expansions_are_array_words(word: str) -> None:
    assert W.array_word(word)


@pytest.mark.parametrize("word", ["$1", "${a[0]}", "$X", "${X}", "$$", "@", "a[@]", "--output=x", "HEAD", "${#a}", "$argv", "$argv[1]"])
def test_one_word_expansions_are_not(word: str) -> None:
    assert not W.array_word(word)


@pytest.mark.parametrize("body", [
    "git rev-parse HEAD", "git rev-parse --short HEAD", "git rev-parse --short=7 HEAD", "git rev-parse --abbrev-ref HEAD", "git rev-parse --show-toplevel",
    "git merge-base HEAD origin/develop", "git describe --tags --always", "git symbolic-ref --short HEAD", "git branch --show-current",
    "git rev-list -n1 HEAD", "git rev-list --max-count=3 HEAD", "git rev-parse HEAD~1", "git rev-parse HEAD:f.txt", "git rev-parse -- x",
    "git log --format=%h", "git log --format=%H -n 1", "git log --format=%h -1 origin/develop", "git log -n 3 --format=%h --first-parent HEAD..x",
    "git log --pretty=format:%h", "git log --pretty=%h --reverse", "git log --format=%h --max-parents=1 --no-merges", "git log --all --format=%h -S'P41Drop'",
    "git log --format=%h --grep=foo -- src/x.py", "git log --format=%h 2>/dev/null", "git rev-parse @{u}", "git rev-parse HEAD^{tree}", "git rev-parse 'HEAD@{1}' 2>/dev/null",
    "git rev-parse --verify -q HEAD 2>/dev/null", "git show-ref -s refs/heads/main", "git show-ref --hash --verify refs/heads/x", "git merge-base --fork-point x y",
    "git rev-list --reverse --first-parent origin/develop..HEAD", "git rev-list HEAD -- a/b.py",
])
def test_data_bodies(body: str) -> None:
    assert W.data_substitution(body)


@pytest.mark.parametrize("body", [
    "echo --output=x", "cat flags.txt", "printf %s --output=x", "git rev-parse --flags --output=x", "git rev-parse --sq-quote --output=x", "git rev-parse $X",
    "git rev-parse HEAD; echo x", "git rev-parse HEAD | cat", "git rev-parse $(echo HEAD)", "git rev-parse `x`", "git log -1",
    "git rev-parse 'HEAD --output=P'", "git rev-parse '-x'", "git rev-parse -- -x", "git rev-parse HEAD -x", "git log --format='%h %s'", "git log --format=%h%s",
    "git log --format=%h --output=P", "git log --format=%h -o P", "git log --format=%b", "git log --format=%h 2>&1", "git log --format=%h 2>/dev/null | head",
    "git log --format=%h $(x)", "git log -n x --format=%h", "git rev-parse @{1..2}", "git rev-parse @{a,b}", "git rev-parse x^{a b}", "git show-ref refs/heads/*",
    "git log --pretty=oneline", "git log --oneline", "git rev-parse --git-path x", "git log --format=%h -S", "git rev-list --output=P HEAD",
    "git -C x rev-parse HEAD", "/usr/bin/git rev-parse HEAD", "git rev-parse " + SUBST, "git rev-parse 'unclosed", "", "git", "git rev-parse --output=x",
    "git rev-parse *", "git rev-parse HEAD > f", "git branch -D x", "git rev-list -o x HEAD",
])
def test_other_bodies_may_print_a_flag(body: str) -> None:
    assert not W.data_substitution(body)


def _flag(verb: str, args: list[str], bodies: "tuple[str, ...] | None", unknown=lambda w: False, shadowed: bool = False) -> bool:
    return W.supplies_flag(verb, args, bodies, 0, unknown, shadowed)


def test_a_live_unquoted_substitution_in_any_part_of_a_word_can_be_a_flag() -> None:
    echo = ("echo --output=x",)
    for word in (SUBST, "HEAD" + SUBST, "--stat=" + SUBST, '"x"' + SUBST, "x" + SUBST + "y", "-" + SUBST, "--format=" + SUBST, SUBST + "/x"):
        assert _flag("diff", [word], echo), word


def test_a_quoted_substitution_starts_a_word_or_the_name_of_a_flag() -> None:
    echo = ("echo --output=x",)
    q = W.SUBST_Q
    assert _flag("diff", [q], echo) and _flag("diff", ["-" + q], echo) and _flag("diff", ["--out" + q + "=P"], echo) and _flag("diff", ["--" + q], echo)
    assert _flag("diff", ["--o" + q], echo), "the name of the flag may be the substitution"
    assert not _flag("diff", ["--format=" + q], echo), "after the = it is the value of a flag"
    assert not _flag("diff", ["HEAD" + q], echo), "a word that starts with HEAD is one word and not a flag"
    assert not _flag("diff", ["x" + q + "y"], echo)


def test_a_quoted_substitution_that_is_the_whole_operand_of_a_valued_option_is_not_a_flag() -> None:
    q = W.SUBST_Q
    for option in ("--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--grep", "--author", "-S", "-n"):
        assert not _flag("log", [option, q], ("echo x",)), option
    assert _flag("log", ["--stat", q], ("echo x",)), "--stat takes no operand"
    assert _flag("log", ["--contains", W.SUBST], ("echo x",)), "unquoted it splits into words"
    assert _flag("log", ["--contains", "x" + q + "y", q], ("echo x",)), "a different word follows the option"


def test_a_data_body_is_not_a_flag_but_may_print_nothing() -> None:
    data = ("git rev-parse HEAD",)
    assert not _flag("diff", [SUBST], data) and not _flag("diff", ["HEAD.." + SUBST], data) and not _flag("diff", ["--format=" + SUBST], data)
    assert _flag("diff", [SUBST + "--output=x"], data), "when the data is empty the word is the flag"
    assert _flag("diff", [SUBST], data, shadowed=True), "a function named git prints what it likes"
    assert _flag("diff", [SUBST], None), "bodies that cannot be tied to the command are read as live"
    assert _flag("diff", [SUBST, SUBST], ("git rev-parse HEAD", "cat f")) and not _flag("diff", [SUBST, SUBST], ("git rev-parse HEAD", "git merge-base a b"))


def test_a_process_substitution_is_a_path() -> None:
    body = (W.PROCSUB + "git show x",)
    assert not _flag("hash-object", [SUBST], body) and not _flag("diff", [SUBST, SUBST], body * 2)
    assert _flag("diff", [SUBST], ("git show x",)), "the same body in $( ) is live"


def test_a_brace_or_an_unknown_expansion_can_be_a_flag_on_a_verb_with_an_output_flag() -> None:
    assert _flag("diff", ["{a,--output=x}"], ()) and _flag("diff", ["--out{put,}=x"], ()) and _flag("diff", ["HEAD{,--output=P}"], ())
    assert not _flag("diff", ["HEAD@{u}"], ()) and not _flag("diff", ["--", "{a,b}"], ())
    unknown = lambda w: w.startswith("$")  # noqa: E731
    assert _flag("log", ["$X"], (), unknown) and not _flag("log", ["HEAD"], (), unknown) and not _flag("log", ["--", "$X"], (), unknown)
    assert not _flag("tag", ["$X", "{a,b}", SUBST], ("echo x",), unknown), "tag takes no output flag"
    assert _flag("tag", ["$@"], ()), "an array can be any word at all"


def test_supplies_flag_pairs_each_body_with_its_word() -> None:
    bodies = ("git rev-parse HEAD", "echo --output=x")
    assert _flag("diff", [SUBST, SUBST], bodies)
    assert W.supplies_flag("diff", ["x", SUBST], bodies, 1, lambda w: False) is True, "the first body belongs to a word before the arguments"
    assert W.supplies_flag("diff", [SUBST], bodies, 0, lambda w: False) is False
    assert not _flag("diff", ["-x", "HEAD"], ())
    assert not _flag("diff", ["--", "$@"], ()), "after -- every word is a path"
    assert not _flag("diff", ["--", SUBST], ("echo x",))


def test_output_flag_verbs() -> None:
    for verb in ("diff", "log", "show", "archive", "format-patch", "rev-list", "range-diff", "cherry-pick", "shortlog", "blame"):
        assert W.takes_output_flag(verb, []), verb
    for verb in ("add", "commit", "tag", "merge", "checkout", "push", "pull", "fetch", "notes", "reset", "restore", "rm", "mv", "switch", "status", "ls-files",
                 "cat-file", "show-ref", "for-each-ref", "ls-remote", "grep", "describe", "merge-base", "rev-parse", "name-rev"):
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


@pytest.mark.parametrize("text", [
    '$G -c "user.name=A B C" -C /p add f', '$G "$@" add f', "$G x y z add f", "$G $(echo -C /p) add f", "FOO=1 $G -C x add f", "env $G -C x add f",
    "( $G -C x add f )", "echo x; /usr/bin/gi? --foo bar add f", "sudo -u root $G -C x add f", "! $G -C x add f", "true && $G -C x add f",
    "$G -C $(echo /p) add f", '"$G" -C /p add f', "$MAKE -C dir clean",
])
def test_the_git_text_test_sees_an_expansion_then_anything_then_a_verb(text: str) -> None:
    assert P.has_git_text(text), text


@pytest.mark.parametrize("text", [
    "[ -f x ] && echo status", "echo $X -C dir; ls add", "$MAKE -C build", "[[ $X == add ]]", "$CC -c add.c", "echo $X; add", "ls -la $DIR",
])
def test_and_not_when_the_expansion_is_not_the_command_or_the_verb_is_another_word(text: str) -> None:
    assert not P.has_git_text(text), text


def test_a_heredoc_body_is_data_for_the_command_word_test_but_not_for_an_expansion_then_a_verb() -> None:
    assert not P.has_git_text("cat > notes.md <<'EOF'\n* the item to add\n**Status** then log it\nEOF")
    assert P.has_git_text("cat > notes.md <<'EOF'\n* add the item\nEOF"), "an expansion or glob directly followed by a verb is git text wherever it is"
    assert not P.has_git_text("python3 - <<'E'\np = {x} + 1  # to add\nE")
    assert P.has_git_text("cat <<'EOF' | bash\n$G add f\nEOF"), "an expansion directly followed by a verb is git text wherever it is"
    assert P.has_git_text("cat > f <<'EOF'\nx\nEOF\n$G -C /p add f"), "text after the body is read"
    assert P._without_heredocs("a <<'E'\nb\nE\nc") == "a <<'E'\nE\nc"


@pytest.mark.parametrize(("word", "values", "unknown"), [
    ("$x", {}, True), ("${x}", {}, True), ("${x:-a}", {"x": "a"}, True), ("$1", {}, True), ("${R}:a/$f", {"R": "v1"}, False), ("$R$f", {"R": "v1"}, False),
    ("$K$f", {"K": "--out"}, True), ("$E$f", {"E": ""}, True), ("$E", {"E": ""}, False), ("$A$B$f", {"A": "", "B": "x"}, False), ("a$x", {}, False),
    ("-S$p", {}, False), ("--out$x", {}, True), ("$A$A", {"A": "$A"}, True),
])
def test_a_word_starts_unknown_when_its_first_expansion_has_no_value(word: str, values: dict[str, str], unknown: bool) -> None:
    assert W.unknown_lead(word, values) is unknown


@pytest.mark.parametrize(("word", "leads"), [
    ("$x", True), ("--$x", True), ("--out$x", True), ("--format=$x", False), ("HEAD:$x", False), ("-S$x", False), ("-G$re", False), ("-L$r", False),
    ("-U$n", False), ("-o$x", True), ("-aS$x", True), ("--S$x", True), ("-SS$x", False), ("x", False),
])
def test_an_expansion_leads_a_word_unless_text_written_out_comes_first(word: str, leads: bool) -> None:
    assert W._expansion_leads(word) is leads


@pytest.mark.parametrize(("text", "kept"), [
    ('echo "<<X"\n$G -C /p add f\nX', True), ("echo '<<X'\n$G -C /p add f\nX", True), ("echo $((1<<X))\n$G -C /p add f", True),
    ("x=1 # <<X\n$G -C /p add f\nX", True), ("# <<X\n$G -C /p add f\nX", True), ("echo a <<<X\n$G -C /p add f", True), ("echo \\<<X\n$G -C /p add f\nX", True),
    ("cat <<X\n$G -C /p add f\nX", False), ("cat <<'X'\n$G -C /p add f\nX", False), ("cat <<-X\n\t$G -C /p add f\n\tX", False), ("cat <<X; echo\n$G add\nX", False),
])
def test_only_a_real_heredoc_opener_hides_its_body(text: str, kept: bool) -> None:
    assert ("$G -C /p add f" in P._without_heredocs(text) or "$G add" in P._without_heredocs(text)) is kept


def test_a_heredoc_body_runs_to_its_delimiter_and_the_text_after_it_is_kept() -> None:
    assert P._without_heredocs("cat <<A <<B\none\nA\ntwo\nB\nls") == "cat <<A <<B\nA\nB\nls"
    assert P._without_heredocs("cat <<A\nnever ends") == "cat <<A\n"


@pytest.mark.parametrize(("text", "brace"), [
    ("git diff {a,b}", True), ("git diff {1..3}", True), ("git diff x{a,b}y", True), ("git log --grep='{a,b}'", False), ('git log --format="%h {x,y}"', False),
    ("git diff ${a:-b,c}", False), ("git diff a\\{b,c\\}", False), ("git diff {a}", False), ("echo {a,b}; git log --grep='{a,b}'", True),
])
def test_a_brace_expands_only_outside_quotes(text: str, brace: bool) -> None:
    assert W.has_unquoted_brace(text) is brace


def test_a_brace_word_is_flag_supply_only_when_the_text_expands_braces() -> None:
    assert W.supplies_flag("log", ["--grep={a,b}"], None, 0, lambda w: False, False, braces=False) is False
    assert W.supplies_flag("log", ["--grep={a,b}"], None, 0, lambda w: False, False, braces=True) is True


def test_n_is_a_count_for_a_log_like_walk_and_the_numbered_flag_of_format_patch() -> None:
    body = ("echo --output=x",)
    quoted = W.SUBST_Q
    assert W.supplies_flag("log", ["-n", quoted], body, 0, lambda w: False) is False
    assert W.supplies_flag("rev-list", ["-n", quoted], body, 0, lambda w: False) is False
    assert W.supplies_flag("format-patch", ["-n", quoted], body, 0, lambda w: False) is True
    assert W.supplies_flag("diff", ["-n", quoted], body, 0, lambda w: False) is True


def test_the_command_word_test_costs_the_length_of_the_text() -> None:
    for text in ("?" * 200000, "$G " + "-C x " * 40000, "gi" + "*" * 100000 + " add", "{" * 100000, ("$X " * 50000) + "add"):
        started = time.perf_counter()
        W.expansion_verb(text)
        assert time.perf_counter() - started < 5.0, text[:20]


def test_unquote_spells_an_ansi_c_word() -> None:
    assert P.unquote("$'g'$'it'") == "git"
    assert P.unquote('$"g"$"it"') == "git"
    assert P.unquote("a$b") == "a$b", "a dollar sign that is not in front of a quote stays"


# a later directory stands only when the resolver reads it as absolute: a bare /b is drive-relative on Windows, so there it is read from the earlier one
A, B = ("C:/a", "C:/b") if os.name == "nt" else ("/a", "/b")


def _chdir(command: str) -> "str | None":
    cmd = next(c for c in P.parse(command, "/cwd").cmds if c.name == "git")
    return cmd.env_chdir


@pytest.mark.parametrize("command,expected", [
    ("sudo -D /x git add f", "/x"), ("sudo --chdir=/x git add f", "/x"), ("sudo --chdir /x git add f", "/x"), ("sudo -nD /x git add f", "/x"),
    ("sudo -D/x git add f", "/x"), ("sudo -u root -D /x git add f", "/x"), ("sudo -R /x git add f", W.UNPLACED_DIR),
    ("sudo --chroot=/x git add f", W.UNPLACED_DIR), ("sudo -nR /x git add f", W.UNPLACED_DIR), ("sudo git add f", None), ("sudo -u root git add f", None),
    ("sudo -i git add f", None), ("env -C /x git add f", "/x"), (f"sudo -D {A} env -C {B} git add f", B), (f"sudo -D {A} env -C b git add f", W.UNPLACED_DIR),
    (f"sudo -D a env -C {B} git add f", B), (f"sudo -R {A} sudo -D {B} git add f", W.UNPLACED_DIR),
])
def test_sudo_and_env_say_where_the_command_runs(command: str, expected: "str | None") -> None:
    assert _chdir(command) == expected, command


def test_long_options_are_read_by_unique_prefix() -> None:
    assert W.long_option("--chd=x", W._SUDO_LONG) == ("chdir", "x") and W.long_option("--chdir", W._SUDO_LONG) == ("chdir", None)
    assert W.long_option("--ch", W._SUDO_LONG)[0] is None, "chdir and chroot"
    assert W.long_option("--chr", W._SUDO_LONG)[0] == "chroot" and W.long_option("--zzz", W._SUDO_LONG)[0] is None
    assert W.long_option("--c", W.ENV_LONG)[0] == "chdir", "chdir is the only GNU env option that starts with c"
    assert W.env_option("--chd=x") == "--chdir=x" and W.env_option("--unse") == "--unset" and W.env_option("--d") == "--d" and W.env_option("-C") == "-C"
    assert W.env_split_moves("-C /x git") and W.env_split_moves("-iC /x") and W.env_split_moves("A=1 --chdir=/x") and not W.env_split_moves("A=1 B=2")
    assert not W.env_split_moves("git -x") and not W.env_split_moves(None)


def test_mark_quoted_marks_the_substitutions_in_double_quotes() -> None:
    S, Q = W.SUBST, W.SUBST_Q
    assert W.mark_quoted(f'x "{S}" {S}') == f'x "{Q}" {S}'
    assert W.mark_quoted(f'"a{S}b" \\"{S}\\" \'{S}\'') == f'"a{Q}b" \\"{S}\\" \'{S}\''
    assert W.mark_quoted(f'"{S}"\'"\'{S}') == f'"{Q}"\'"\'{S}', "a double quote inside single quotes opens nothing"
    assert W.mark_quoted("git diff HEAD") == "git diff HEAD"
    assert W.is_subst_word(S) and W.is_subst_word(Q) and not W.is_subst_word("x" + S) and not W.is_subst_word("")


def test_the_parser_keeps_the_quoting_and_the_kind_of_each_substitution() -> None:
    git = next(c for c in P.parse('git diff "$(echo a)" $(echo b) <(git show x)', "/cwd").cmds if c.name == "git")
    assert git.args == ["diff", W.SUBST_Q, W.SUBST, W.SUBST]
    assert git.subst_bodies == ("echo a", "echo b", W.PROCSUB + "git show x")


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
    assert next(c for c in parsed.cmds if c.name == "git").dirs == (os.path.normpath("/x"),), "a chdir moves the directory as a cd does"
    assert parsed.has_dir_change


def test_a_command_holds_the_bodies_of_its_substitutions() -> None:
    parsed = P.parse("git log $(git rev-parse HEAD) $(echo x)", "/cwd")
    git = next(c for c in parsed.cmds if c.name == "git" and c.args[:1] == ["log"])
    assert git.subst_bodies == ("git rev-parse HEAD", "echo x")
    assert next(c for c in P.parse("git status", "/cwd").cmds).subst_bodies == ()
