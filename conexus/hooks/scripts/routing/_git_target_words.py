# SPDX-License-Identifier: AGPL-3.0-or-later
"""Words the reader of the ``target`` mode cannot read as written (RDR-260, nexus-h0krx.14 to .18).

Five places where the text of a command is more than its words: an array or positional expansion (``"$@"``) that is several
words, a ``$(...)`` that can be a whole flag, a ``sudo`` option that moves the command that follows, an expansion in command
position followed by an option rather than a verb, and a word quoted in ANSI-C form (``$'g'$'it'``). Where the text cannot be
read the rule's answer is the same as everywhere else: the word is unknown and may be anything, a flag included. Stdlib only.
"""
from __future__ import annotations

import os
import re
import shlex

from _git_target_tables import GIT_BUILTINS, GIT_GLOBAL_OPTIONS, GLOBAL_VALUED

#: The placeholder the seatbelt leaves for a ``$(...)`` or backtick span (``_user_git_seatbelt._SUBST``, repeated here so this module
#: needs nothing from the parser).
SUBST = "NXSUBST"
#: A directory no name resolves to: ``sudo -R <root>`` runs the command under another root, so where it runs cannot be placed. The
#: name is never assigned, so the reader expands it to nothing it can read.
UNPLACED_DIR = "$NXUNPLACEDROOT"

#: A directory in a command's run set that stands for "wherever the text this shell ran (``eval``, ``source``, ``.``) left it": it may be the
#: main checkout, so a git write there is denied, but a read-only git is not judged for the environment the text may have set, as it is
#: not in a worktree (nexus-h0krx.21).
TEXT_DIR = "\0text-dir"

#: ``$@``, ``${@...}``, ``${a[@]...}``, ``${!a[@]}`` and zsh's ``${(@)a}``: an expansion that becomes any number of words, quoted or not.
_ARRAY = re.compile(r"\$@|\$\{(?:@|\(|[!#]?[A-Za-z_]\w*\[@\])")


def array_word(word: str) -> bool:
    """True when *word* holds an expansion that becomes any number of words (``"$@"``, ``"${arr[@]}"``): each of them is a word the
    reader has not seen, and any one of them can be a flag. Inside a longer word too: ``x"$@"y`` is ``xa`` ``b`` ``cy``."""
    return _ARRAY.search(word) is not None


#: Flags of the commands a ``$(...)`` may call whose output is data (a hash, a ref name, a path): the body is read as data only when it
#: is one such command with such flags and literal operands that do not start with a dash. ``rev-parse --flags`` prints the flags it was
#: given, so it is not here.
_DATA_FLAGS: dict[str, frozenset[str]] = {
    "rev-parse": frozenset({"--abbrev-ref", "--verify", "-q", "--quiet", "--show-toplevel", "--git-dir", "--git-common-dir", "--show-prefix",
                            "--symbolic-full-name", "--absolute-git-dir", "--show-cdup", "--is-inside-work-tree"}),
    "merge-base": frozenset({"--fork-point", "-a", "--all"}),
    "describe": frozenset({"--tags", "--always", "--long", "--dirty"}),
    "symbolic-ref": frozenset({"--short", "-q", "--quiet"}),
    "branch": frozenset({"--show-current"}),
    "rev-list": frozenset({"--first-parent", "--reverse", "--all"}),
}
_DATA_NUMBERED = re.compile(r"^(?:--(?:short|abbrev)(?:=\d+)?|--max-count=\d+|-n\d+|-\d+)$")
_SHELL_SYNTAX = re.compile(r"[;&|<>()$`\\\n*?\[\]{}#]|" + SUBST)


def data_substitution(body: str) -> bool:
    """True when the body of a ``$(...)`` is one ``git rev-parse``, ``merge-base``, ``describe``, ``symbolic-ref``, ``branch
    --show-current`` or ``rev-list`` with literal operands and flags that print data: what it prints is a revision, a ref or a path, never
    a flag (a ref cannot start with a dash). Anything else (``echo``, ``cat``, a pipeline, a list, a nested expansion) may print a flag."""
    if _SHELL_SYNTAX.search(body):
        return False
    try:
        words = shlex.split(body)
    except ValueError:
        return False
    if len(words) < 2 or words[0] != "git" or words[1] not in _DATA_FLAGS:
        return False
    flags = _DATA_FLAGS[words[1]]
    for w in words[2:]:
        if w.startswith("-"):
            if w not in flags and _DATA_NUMBERED.match(w) is None:
                return False
        elif not w:
            return False
    return True


def subst_flag_word(word: str) -> bool:
    """True when *word* begins with a substitution (after any dashes): what it prints is the start of the word, so it can be a whole
    flag (``$(echo --output=x)``) or the rest of a short one (``-$(echo -output=x)``). A word with a literal start (``--format=$(x)``,
    ``x$(y)``) is not one."""
    return word.lstrip("-").startswith(SUBST)


def supplies_flag(args: list[str], bodies: "tuple[str, ...] | None") -> bool:
    """True when a word of *args* (up to ``--``) can be a flag the reader does not see: an array or positional expansion, or a word that
    begins with a substitution when any substitution of the command prints more than data. *bodies* are the bodies of the substitutions
    the command holds, None when they could not be paired with the command (read as not data)."""
    for a in args:
        if a == "--":
            break
        if array_word(a):
            return True
        if subst_flag_word(a) and (bodies is None or not all(data_substitution(b) for b in bodies)):
            return True
    return False


#: Verbs that read no diff or revision options, so an unknown word after them is a message, a name or a path and cannot name an output
#: file. The rest (``diff``, ``log``, ``show``, ``rev-list``, ``format-patch``, ``archive``, ``cherry-pick`` and the like) take ``--output``
#: or ``-o`` and write the file the word names.
NO_OUTPUT_VERBS: frozenset[str] = frozenset({
    "add", "rm", "mv", "commit", "tag", "merge", "notes", "checkout", "switch", "restore", "reset", "push", "pull", "fetch", "remote",
    "branch", "config", "rebase", "worktree", "clean", "init", "clone", "submodule", "am", "gc", "prune", "maintenance", "sparse-checkout",
})
_STASH_WRITES = frozenset({"push", "save", "pop", "apply", "drop", "branch", "create", "store", "clear"})


def takes_output_flag(verb: str, args: list[str]) -> bool:
    """False for a verb that reads no ``--output``/``-o`` (a message, a name or a path follows it); True for every other verb, and for
    ``stash`` unless its subcommand is a literal one that writes."""
    if verb == "stash":
        return not (args and args[0] in _STASH_WRITES)
    return verb not in NO_OUTPUT_VERBS


def sudo_dir(words: list[str], i: int, valued: frozenset, cluster) -> "tuple[str | None, int]":
    """For the ``sudo`` option at ``words[i]``: ``(the directory it moves the command to, or UNPLACED_DIR for a new root, or None)`` and
    how many words the option takes. ``-D <dir>`` and ``--chdir[=]<dir>`` run the command in that directory; ``-R <root>`` and
    ``--chroot[=]<root>`` run it under another root, where no path of the text names the same place."""
    f = words[i]
    nxt = words[i + 1] if i + 1 < len(words) else None
    if f in ("-D", "--chdir"):
        return nxt, 2
    if f.startswith("--chdir="):
        return f.split("=", 1)[1], 1
    if f in ("-R", "--chroot"):
        return UNPLACED_DIR, 2
    if f.startswith("--chroot="):
        return UNPLACED_DIR, 1
    if f.startswith("-") and not f.startswith("--") and len(f) > 2 and f not in valued:
        skip, letter, glued = cluster(f, valued)  # `-nD dir`, `-D<dir>`, `-nR root`: the valued letter takes the rest or the next word
        if letter == "D":
            return (glued or nxt), skip
        if letter == "R":
            return UNPLACED_DIR, skip
        return None, skip
    return None, (2 if f in valued else 1)


def chain_dir(prev: "str | None", new: "str | None") -> "str | None":
    """The directory two wrappers that each move the command (``sudo -D a env -C b``) leave it in: a later absolute one stands, a later
    relative one is read from the earlier one, which the reader does not follow, so it is unplaced."""
    if new is None or prev is None:
        return new if new is not None else prev
    if prev == UNPLACED_DIR or new == UNPLACED_DIR:
        return UNPLACED_DIR
    return new if (os.path.isabs(new) or re.match(r"^[A-Za-z]:[\\/]", new)) else UNPLACED_DIR


#: ``-C``, ``-c``, ``--git-dir`` and the like, as one alternation, longest first.
_OPTION = "|".join(re.escape(o) for o in sorted({*GIT_GLOBAL_OPTIONS, *GLOBAL_VALUED}, key=len, reverse=True))
_VERB = "|".join(sorted(GIT_BUILTINS, key=len, reverse=True))
#: A command word that is an expansion or a glob, then git options (each with up to two operand words), then a git verb:
#: ``$G -C <dir> add f`` and ``/usr/bin/gi? -C <dir> add f`` hold git whatever the word is. An expansion or glob followed directly by a verb
#: is the form ``EXPANSION_VERB`` had before this one; the options make it longer.
EXPANSION_VERB = re.compile(
    r"(?:^|[;&|(\s])(?:\$\{?\w+\}?|[^\s;&|()]*[*?\[{][^\s;&|()]*)(?:\s+(?:" + _OPTION + r")(?:=\S*)?(?:\s+[^\s;&|()-]\S*){0,2})*\s+(?:" + _VERB + r")\b"
)
