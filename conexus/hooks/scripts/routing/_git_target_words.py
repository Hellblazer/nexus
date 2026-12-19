# SPDX-License-Identifier: AGPL-3.0-or-later
"""Words the reader of the ``target`` mode cannot read as written (RDR-260, nexus-h0krx.14 to .18).

Places where the text of a command is more than its words: an array or positional expansion (``"$@"``) that is several words,
a ``$(...)`` that can be a whole flag or word-split into several, a ``sudo`` or ``env`` option that moves the command that follows,
an expansion in command position followed by an option rather than a verb, and a word quoted in ANSI-C form (``$'g'$'it'``). Where
the text cannot be read the rule's answer is the same as everywhere else: the word is unknown and may be anything, a flag included.
Stdlib only.
"""
from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable

from _git_target_tables import GIT_BUILTINS

#: The placeholder the seatbelt leaves for a ``$(...)`` or backtick span (``_user_git_seatbelt._SUBST``, repeated here so this module
#: needs nothing from the parser). ``SUBST_Q`` marks one that sat inside double quotes (``mark_quoted``).
SUBST = "NXSUBST"
SUBST_Q = SUBST + "Q"
#: The first character of the body of a ``<(...)`` or ``>(...)``: the parser reads those as ``$(...)`` and keeps this to tell them apart. The word
#: such a span makes is a path (``/dev/fd/N``), never a flag.
PROCSUB = "\x01"
#: A directory no name resolves to: ``sudo -R <root>`` runs the command under another root, so where it runs cannot be placed. The
#: name is never assigned, so the reader expands it to nothing it can read.
UNPLACED_DIR = "$NXUNPLACEDROOT"

#: A directory in a command's run set that stands for "wherever the text this shell ran (``eval``, ``source``, ``.``) left it": it may be the
#: main checkout, so a git write there is denied, but a read-only git is not judged for the environment the text may have set, as it is
#: not in a worktree (nexus-h0krx.21).
TEXT_DIR = "\0text-dir"

#: The reason a flag-supply deny gives; ``_git_target._text`` picks its own message for it.
FLAG_SUPPLY = "a word the shell fills in may be a flag"

_PLACEHOLDER = re.compile(SUBST + "Q?")


def is_abs(path: str) -> bool:
    """Absolute as the resolver reads it: on Windows a drive and a separator (``C:/x``), never a bare ``/x`` (drive-relative there)."""
    if os.name == "nt":
        return os.path.isabs(path) or bool(re.match(r"^[A-Za-z]:[\\/]", path))
    return os.path.isabs(path)


def mark_quoted(blanked: str) -> str:
    """*blanked* (the text with each ``$(...)`` span already one ``SUBST`` word) with the ones inside double quotes spelled ``SUBST_Q``.
    The quote state is read as ``_user_git_seatbelt._split_substitutions`` read it, so the two agree on which spans are live."""
    out: list[str] = []
    i, n = 0, len(blanked)
    sq = dq = False
    while i < n:
        c = blanked[i]
        if c == "\\":
            out.append(blanked[i:i + 2])
            i += 2
        elif sq:
            out.append(c)
            sq = c != "'"
            i += 1
        elif blanked.startswith(SUBST, i):
            out.append(SUBST_Q if dq else SUBST)
            i += len(SUBST)
        elif dq:
            out.append(c)
            dq = c != '"'
            i += 1
        else:
            out.append(c)
            sq = c == "'"
            dq = c == '"'
            i += 1
    return "".join(out)


def is_subst_word(word: str) -> bool:
    """True when *word* is exactly one substitution, quoted or not."""
    return word in (SUBST, SUBST_Q)


#: ``$@``, ``$*``, ``${@...}``, ``${*...}``, ``${a[@]}``, ``${a[*]}``, ``${!a[@]}``, ``${(@)a}`` and zsh's unbraced ``$a[@]``: an expansion that
#: becomes any number of words (or, quoted, one word that joins them), quoted or not.
_ARRAY = re.compile(r"\$[@*]|\$\{(?:[@*]|\(|[!#]?[A-Za-z_]\w*\[[@*]\])|\$[A-Za-z_]\w*\[[@*]\]")


def array_word(word: str) -> bool:
    """True when *word* holds an expansion that becomes any number of words (``"$@"``, ``"${arr[@]}"``, ``"$arr[@]"``): each of them is a word the
    reader has not seen, and any one of them can be a flag. Inside a longer word too: ``x"$@"y`` is ``xa`` ``b`` ``cy``."""
    return _ARRAY.search(word) is not None


# -- what a $(...) may print -------------------------------------------------------------------------------------------

#: Flags of the commands a ``$(...)`` may call whose output is data (a hash, a ref name, a path): the body is read as data only when it
#: is one such command with such flags and operands that cannot start with a dash. ``rev-parse --flags`` prints the flags it was given,
#: so it is not here. ``log`` and ``rev-list`` also need ``_DATA_FORMAT`` (``log``) or print hashes by default (``rev-list``).
_DATA_FLAGS: dict[str, frozenset[str]] = {
    "rev-parse": frozenset({"--abbrev-ref", "--verify", "-q", "--quiet", "--show-toplevel", "--git-dir", "--git-common-dir", "--show-prefix",
                            "--symbolic-full-name", "--absolute-git-dir", "--show-cdup", "--is-inside-work-tree", "--symbolic"}),
    "merge-base": frozenset({"--fork-point", "-a", "--all"}),
    "describe": frozenset({"--tags", "--always", "--long", "--dirty"}),
    "symbolic-ref": frozenset({"--short", "-q", "--quiet"}),
    "branch": frozenset({"--show-current"}),
    "show-ref": frozenset({"-s", "--hash", "--verify", "-q", "--quiet", "--heads", "--tags", "--head"}),
    "rev-list": frozenset({"--first-parent", "--reverse", "--all", "--no-merges", "--merges", "--no-walk"}),
    "log": frozenset({"--first-parent", "--reverse", "--all", "--no-merges", "--merges", "--no-walk"}),
}
#: ``--format=%h`` and the like: the one output a ``log`` body may ask for is a hash, and nothing else in the format.
_DATA_FORMAT = re.compile(r"^--(?:format=|pretty=(?:t?format:)?)%[hH]$")
#: Flags with a number or a filter value that change which commits print, not what is printed.
_DATA_NUMBERED = re.compile(
    r"^(?:--(?:short|abbrev)(?:=\d+)?|--(?:max-count|max-parents|min-parents|skip)=\d+|-n\d+|-\d+"
    r"|--(?:grep|author|committer|since|until|after|before|diff-filter)=.*|-[SG].+)$"
)
#: What a ref, a revision or a path can be made of: no blank, and a brace only in ``@{...}`` or ``^{...}`` with no ``..`` or comma in it.
_REF_BRACE = r"[@^]\{(?:[A-Za-z0-9_:/-]|\.(?!\.))*\}"
_REF = re.compile(r"^(?:[A-Za-z0-9_.+=,:%/~^@-]|" + _REF_BRACE + r")+$")
_SHELL_SYNTAX = re.compile(r"[;&|<>()$`\\\n*?\[\]{}#]|" + SUBST)
_TRAILING_STDERR = re.compile(r"\s+2>\s*/dev/null$")


def data_substitution(body: str) -> bool:
    """True when the body of a ``$(...)`` prints nothing that can start with a dash: one ``git rev-parse``, ``merge-base``, ``describe``,
    ``symbolic-ref``, ``branch --show-current``, ``show-ref`` (hashes), ``log`` (``--format=%h`` or ``%H`` only) or ``rev-list``, with flags from
    the print-only list and operands made of ref characters, and at most ``2>/dev/null`` after them. Anything else (``echo``, ``cat``, a
    pipeline, a list, a nested expansion, an operand with a blank in it) may print a flag."""
    body = _TRAILING_STDERR.sub("", body.strip())
    if _SHELL_SYNTAX.search(re.sub(_REF_BRACE, "x", body)):
        return False
    try:
        words = shlex.split(body)
    except ValueError:
        return False
    if len(words) < 2 or words[0] != "git" or words[1] not in _DATA_FLAGS:
        return False
    verb = words[1]
    flags = _DATA_FLAGS[verb]
    formatted = False
    after_dashes = False
    i = 2
    while i < len(words):
        w = words[i]
        i += 1
        if not w.startswith("-") or after_dashes:
            if not _REF.match(w) or w.startswith("-"):
                return False
        elif w == "--":
            after_dashes = True
        elif _DATA_FORMAT.match(w):
            formatted = True
        elif w in flags or _DATA_NUMBERED.match(w):
            pass
        elif w == "-n" and verb in ("log", "rev-list") and i < len(words) and words[i].isdigit():
            i += 1
        else:
            return False
    return formatted or verb != "log"


# -- which words can be a flag -----------------------------------------------------------------------------------------

#: Verbs that read no diff or revision options, so an unknown word after them is a message, a name or a path and cannot name an output
#: file. The rest (``diff``, ``log``, ``show``, ``rev-list``, ``format-patch``, ``archive``, ``cherry-pick`` and the like) take ``--output``
#: or ``-o`` and write the file the word names. ``status``, ``ls-files``, ``cat-file``, ``show-ref``, ``for-each-ref``, ``ls-remote``,
#: ``grep``, ``describe``, ``merge-base``, ``rev-parse`` and ``name-rev`` have no flag that names a file to write (nexus-h0krx.14 fix round).
NO_OUTPUT_VERBS: frozenset[str] = frozenset({
    "add", "rm", "mv", "commit", "tag", "merge", "notes", "checkout", "switch", "restore", "reset", "push", "pull", "fetch", "remote",
    "branch", "config", "rebase", "worktree", "clean", "init", "clone", "submodule", "am", "gc", "prune", "maintenance", "sparse-checkout",
    "status", "ls-files", "cat-file", "show-ref", "for-each-ref", "ls-remote", "grep", "describe", "merge-base", "rev-parse", "name-rev",
})
_STASH_WRITES = frozenset({"push", "save", "pop", "apply", "drop", "branch", "create", "store", "clear"})


def takes_output_flag(verb: "str | None", args: list[str]) -> bool:
    """False for a verb that reads no ``--output``/``-o`` (a message, a name or a path follows it); True for every other verb, and for
    ``stash`` unless its subcommand is a literal one that writes."""
    if verb == "stash":
        return not (args and args[0] in _STASH_WRITES)
    return verb not in NO_OUTPUT_VERBS


#: Options whose next word is their operand, not a flag: a quoted substitution there is that operand (``--contains "$(...)"``).
_VALUED_OPERAND = frozenset({
    "--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--grep", "--author", "--committer", "--since", "--until",
    "--after", "--before", "--max-count", "--skip", "-S", "-G",
})
#: ``-n`` is the count of a log-like walk; of ``format-patch`` it is ``--numbered`` and the next word is a revision or a flag.
_COUNTED = frozenset({"log", "rev-list", "show", "whatchanged"})
_BRACE = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")


def _live_substitution(word: str, bodies: "tuple[str, ...] | None", before: str, shadowed: bool, verb: "str | None" = None) -> bool:
    """True when a substitution in *word* can supply a flag. *bodies* are the bodies of the word's own substitutions, in order (None when they are
    not known: read as live); *before* is the word before this one."""
    parts = re.split("(" + SUBST + "Q?)", word)
    literal = ""  # what is written before the substitution being read
    vanishing = False  # a substitution that prints data may print nothing, so what follows it can start the word
    for idx in range(1, len(parts), 2):
        literal += parts[idx - 1]
        quoted = parts[idx] == SUBST_Q
        body = bodies[idx // 2] if bodies is not None and idx // 2 < len(bodies) else None
        if body is not None and (body.startswith(PROCSUB) or (not shadowed and data_substitution(body))):
            vanishing = vanishing or not body.startswith(PROCSUB)
            continue
        if not quoted:
            return True  # an unquoted substitution splits into words: any of them can be a flag
        if word == parts[idx] and (before in _VALUED_OPERAND or before == "-n" and verb in _COUNTED):
            continue  # `--contains "$(...)"`: the operand of a valued option, whatever it prints
        if literal.strip("-") == "" or (literal.startswith("-") and "=" not in literal):
            return True  # the substitution can be the start of the word, or the name of the flag
    if vanishing and not word.startswith("-") and _PLACEHOLDER.sub("", word).startswith("-"):
        return True  # `$(git rev-parse x)--output=p`: when the data is empty the word is the flag
    return False


_ATTACHED_VALUE = frozenset({"-S", "-G", "-L", "-U"})  # single-dash options (pickaxe, line range, context) whose value is the rest of the word


def _expansion_leads(word: str) -> bool:
    """True when the first ``$`` of *word* can start the word or be part of the name of a flag: nothing but dashes before it, or the word starts with
    a dash and no ``=`` comes before it. ``--format=$F`` and ``HEAD:$F`` are one word whose start is written out."""
    at = word.find("$")
    if at < 0:
        return False
    before = word[:at]
    if before[:2] in _ATTACHED_VALUE:
        return False  # `-S"$p"`, `-G$re`, `-L$range`, `-U$n`: the option takes the rest of the word as its value, whatever that holds
    return before.strip("-") == "" or (before.startswith("-") and "=" not in before)


_LEAD_NAME = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")


def unknown_lead(word: str, values: "dict[str, str]") -> bool:
    """True when the start of *word* is an expansion whose value is not in *values* (a name with no value, a ``${X:-a}`` form, ``$1``, ``$(``): what
    it prints can begin with a dash. A known name is replaced by its value first, so ``${R}:path/$f`` starts with ``R``'s text and is no flag
    whatever ``$f`` holds, while ``$K$X`` with ``K=--out`` is read from ``--out`` on."""
    for _ in range(32):
        if not word.startswith("$"):
            return word.startswith("-") and "$" in word and _expansion_leads(word)
        m = _LEAD_NAME.match(word)
        if m is None or (m.group(1) or m.group(2)) not in values:
            return True
        word = values[m.group(1) or m.group(2)] + word[m.end():]
        if word == "":
            return False
    return True


def has_unquoted_brace(text: str) -> bool:
    """True when *text* has a brace expansion outside quotes: ``{a,b}`` or ``{1..3}`` not preceded by ``$`` (``${x}`` is a parameter) or a backslash.
    Inside single or double quotes the braces are text (``--grep='{a,b}'``)."""
    sq = dq = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if sq:
            sq = c != "'"
        elif c == "\\":
            i += 1
        elif dq:
            dq = c != '"'
        elif c == "'":
            sq = True
        elif c == '"':
            dq = True
        elif c == "{" and text[i - 1:i] != "$" and _BRACE.match(text, i):
            return True
        i += 1
    return False


def supplies_flag(
    verb: "str | None", args: list[str], bodies: "tuple[str, ...] | None", skipped: int, unknown: Callable[[str], bool], shadowed: bool = False,
    braces: bool = True,
) -> bool:
    """True when a word of *args* (up to ``--``) can be a flag the reader does not see.

    An array or positional expansion is many words (``"$@"``). For a verb that can take an output flag, a substitution (unquoted anywhere in a word;
    quoted at its start or before the ``=`` of a word that starts with a dash), a brace expansion and an expansion with no known value (*unknown*) can
    be one too (*braces*: the text has a brace expansion outside quotes; a brace word is read as one only then). *bodies* are the bodies of the substitutions of the whole command, *skipped* how many of them sit before *args* (None when they could
    not be paired with the command). *shadowed*: the text defines a function or an alias named ``git``, so no body is read as data."""
    full = takes_output_flag(verb, args)
    n = skipped
    before = ""
    for a in args:
        if a == "--":
            break
        count = a.count(SUBST)
        mine = bodies[n:n + count] if bodies is not None and n + count <= len(bodies) else None
        n += count
        previous, before = before, a
        if array_word(a):
            return True
        if not full:
            continue
        if count and _live_substitution(a, mine, previous, shadowed, verb):
            return True
        bare = _PLACEHOLDER.sub("", a) if count else a
        if (braces and _BRACE.search(a)) or (_expansion_leads(bare) and unknown(bare)):
            return True
    return False


# -- sudo and env ------------------------------------------------------------------------------------------------------

#: sudo's long options (1.9) and whether each takes a value. getopt_long takes a unique prefix of any of them.
_SUDO_LONG: dict[str, bool] = {
    "askpass": False, "background": False, "bell": False, "close-from": True, "chdir": True, "chroot": True, "preserve-env": False, "edit": False,
    "group": True, "set-home": False, "help": False, "host": True, "login": False, "remove-timestamp": False, "list": False,
    "non-interactive": False, "preserve-groups": False, "prompt": True, "reset-timestamp": False, "role": True, "stdin": False, "shell": False,
    "type": True, "other-user": True, "user": True, "command-timeout": True, "version": False, "validate": False, "login-class": True,
}
#: GNU env's long options and whether each takes a value (``--default-signal``, ``--ignore-signal`` and ``--block-signal`` take one only after ``=``).
ENV_LONG: dict[str, bool] = {
    "ignore-environment": False, "chdir": True, "null": False, "unset": True, "split-string": True, "debug": False, "default-signal": False,
    "ignore-signal": False, "block-signal": False, "list-signal-handling": False, "argv0": True, "help": False, "version": False,
}


def long_option(word: str, table: dict[str, bool]) -> "tuple[str | None, str | None]":
    """``(the option's full name, its attached value or None)`` for the long option *word* under getopt_long's unique-prefix rule; the name is
    None when the prefix names more than one option, or none."""
    name, eq, value = word[2:].partition("=")
    if name in table:
        return name, (value if eq else None)
    found = [k for k in table if k.startswith(name)]
    return (found[0] if len(found) == 1 and name else None), (value if eq else None)


def sudo_dir(words: list[str], i: int, valued: frozenset, cluster) -> "tuple[str | None, int]":
    """For the ``sudo`` option at ``words[i]``: ``(the directory it moves the command to, or UNPLACED_DIR for a new root or an option that
    cannot be read, or None)`` and how many words the option takes. ``-D <dir>`` and ``--chdir[=]<dir>`` (and any unique prefix of it: ``--chd``)
    run the command in that directory; ``-R <root>`` and ``--chroot[=]<root>`` run it under another root, where no path of the text names the same
    place; a prefix that fits both (``--ch``) is an error to sudo, and is unplaced here."""
    f = words[i]
    nxt = words[i + 1] if i + 1 < len(words) else None
    if f in ("-D", "-R"):
        return (nxt if f == "-D" else UNPLACED_DIR), 2
    if f == "--":
        return None, 1
    if f.startswith("--"):
        name, value = long_option(f, _SUDO_LONG)
        if name is None:
            return UNPLACED_DIR, 1
        takes = _SUDO_LONG[name] and value is None
        where = (value if value is not None else nxt) if name == "chdir" else UNPLACED_DIR if name == "chroot" else None
        return where, 2 if takes else 1
    if f.startswith("-") and len(f) > 2 and f not in valued:
        skip, letter, glued = cluster(f, valued)  # `-nD dir`, `-D<dir>`, `-nR root`: the valued letter takes the rest or the next word
        if letter == "D":
            return (glued or nxt), skip
        if letter == "R":
            return UNPLACED_DIR, skip
        return None, skip
    return None, (2 if f in valued else 1)


_SPLIT_CHDIR = re.compile(r"(?:^|\s)(?:-[A-Za-z]*C|--c)")


def env_split_moves(operand: "str | None") -> bool:
    """True when the string of ``env -S`` holds a ``-C`` or ``--chdir``: env splits it into options itself, so the directory it names is not one
    the reader sees."""
    return operand is not None and _SPLIT_CHDIR.search(operand) is not None


def env_option(word: str) -> str:
    """*word*, a GNU env long option, spelled in full (``--chd=x`` is ``--chdir=x``); the word itself when the prefix names none or several."""
    if not word.startswith("--") or word == "--":
        return word
    name, value = long_option(word, ENV_LONG)
    return word if name is None else "--" + name + ("" if value is None else "=" + value)


def chain_dir(prev: "str | None", new: "str | None") -> "str | None":
    """The directory two wrappers that each move the command (``sudo -D a env -C b``) leave it in: a later absolute one stands, a later
    relative one is read from the earlier one, which the reader does not follow, so it is unplaced."""
    if new is None or prev is None:
        return new if new is not None else prev
    if prev == UNPLACED_DIR or new == UNPLACED_DIR:
        return UNPLACED_DIR
    return new if is_abs(new) else UNPLACED_DIR


# -- an expansion in command position ----------------------------------------------------------------------------------

_VERB = re.compile("(?:" + "|".join(sorted(GIT_BUILTINS, key=len, reverse=True)) + r")\b")
_VERB_WORD = re.compile("(?:" + "|".join(sorted(GIT_BUILTINS, key=len, reverse=True)) + ")")
_SEGMENT = re.compile(r"[;&|\n]+")
_PAREN = re.compile(r"[()`]")
_EXPANSION_WORD = re.compile(r"^\$\{?\w+\}?$|[*?\[{]")
_COMMAND_FILLER = re.compile(r"^(?:[A-Za-z_]\w*=\S*|!|\{|then|do|else|elif|if|while|until|time|env|command|exec|nohup|nice|sudo|timeout|builtin)$")
_WRAPPER_VALUED = frozenset({"-u", "-g", "-h", "-p", "-C", "-r", "-t", "-U", "-D", "-R", "-T", "-a", "-n", "-s", "-k", "-S"})


def _filled_in(word: str) -> bool:
    """A word the shell fills in or globs: an expansion, a substitution, a brace or a glob."""
    return "$" in word or "`" in word or re.search(r"[*?\[{]", word) is not None


def expansion_verb(text: str, outside_heredocs: "str | None" = None) -> bool:
    """True when *text* holds a command that may be git whatever its first word is: an expansion or glob directly followed by a git verb
    (``$G add f``, ``/usr/bin/gi? add f``), or a command word that is an expansion or glob with a git verb anywhere after it in the same simple
    command (``$G -C <dir> add f``, ``$G -c "a b" -C <dir> add f``). One pass over the words of each simple command: a long word costs its length.
    The first form is read everywhere in *text*; the second only in *outside_heredocs* (the text without its heredoc bodies, whose lines are data
    and not commands), which is *text* when not given."""
    for segment in _SEGMENT.split(text):
        words = _PAREN.sub(" ", segment).split()  # a substitution or a subshell is not a break: the words of its body are the command's too
        for k in range(len(words) - 1):
            if _EXPANSION_WORD.search(words[k]) and _VERB.match(words[k + 1]):
                return True
    for segment in _SEGMENT.split(text if outside_heredocs is None else outside_heredocs):
        words = _PAREN.sub(" ", segment).split()
        k = 0
        while k < len(words):
            if _COMMAND_FILLER.match(words[k]):
                k += 1
            elif words[k].startswith("-") and k > 0:
                k += 2 if words[k] in _WRAPPER_VALUED else 1
            else:
                break
        if k < len(words) - 1 and words[k] not in ("[", "[[") and _filled_in(words[k]) and any(_VERB_WORD.fullmatch(w) for w in words[k + 1:]):
            return True
    return False
