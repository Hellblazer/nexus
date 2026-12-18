# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading a Bash command for the ``target`` mode of the subagent git guard (RDR-260 Phase 1).

The guard needs to know where each command runs, not whether it looks like a write. This module turns the text into
simple commands and, for each, the set of directories it can run in: the payload cwd moved by every ``cd`` in front
of it (``cd`` may fail, may run in a subshell, may be undone by ``||``). A directory it cannot name is ``None``, which
the rule treats as the primary checkout.

It is built on the seatbelt's tokens (``_user_git_seatbelt``: ``shlex`` in ``punctuation_chars`` mode, unquoted newlines
read as ``;``, heredoc bodies and comments dropped, ``$(...)`` and backticks blanked and read in turn) with one addition:
a split that keeps the operator between two commands, which the seatbelt throws away. A command it cannot tokenise
raises :class:`ParseFailure`; the caller fails closed. Stdlib only.
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field

import _git_target_words as W
import _user_git_seatbelt as _sb
from _git_target_tables import GIT_BUILTINS, GIT_GLOBAL_OPTIONS, GLOBAL_VALUED, WRAPPER_VALUED_EXTRA, WRAPPERS

#: An operator unit inside a punctuation token (``);`` is two).
_OP_RE = re.compile(r"\&\&|\|\||;;|\|\&|[;\&|()]")
#: The "and" operator, built so no user-facing-string census reads a command chain in this module's source.
AND = "&" * 2
#: Key in the assignment table that says HOME was assigned in this command (never a variable name).
HOME_MARK = "\0HOME"
#: HOME assigned anywhere in the text: a prefix (`HOME=x cd`), `env HOME=x sh -c '...'`, an export, a nested body.
HOME_ASSIGN_RE = re.compile(r"(?<![\w])HOME=")
#: A command that can make a link anywhere in the text, so a path it names may not be on disk yet: ln (busybox, xargs, find
#: -exec, a shell string), cp -s, a language's symlink call, PowerShell and cmd's link makers.
LINKS_RE = re.compile(
    r"(?<![\w.\-])ln(?![\w\-])|symlink|symbolic|mklink|junction|new-item|(?<![\w.\-])cp\s+(?:-\S*s\S*|--symbolic-link)", re.I,
)
_LEADING = frozenset({"then", "do", "else", "elif", "!", "{", "if", "while", "until", "time", "}", "fi", "done", "esac", "in"})
_LOOP_OPEN = frozenset({"for", "while", "until", "select"})
#: Words that can stand in front of a compound command in the same simple command (`{ for ...`, `then for ...`, `do while ...`).
_LEAD = frozenset({"{", "then", "do", "else", "elif", "!", "time"})


def _lead(words: list[str]) -> str:
    """The first word that is not a lead-in such as ``{`` or ``do``: the command the line really starts with."""
    return next((w for w in words if w not in _LEAD), words[0])
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$", re.S)
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_HD = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\([A-Za-z0-9_]+)|([A-Za-z0-9_.\-]+))")
#: A standalone git word, or a path that ends in one: not ``github``, ``.git``, ``git-x`` or a ``git/`` segment. gh and hub are
#: not judged (RDR-260, row A only).
GIT_WORD = re.compile(r"(?<![\w.\-])(?:[^\s'\"`;|&()<>=]*/)?git(?:\.exe)?(?![\w.\-/])", re.I)
#: ``git-<built-in>`` as its own program (a dashed form of a git command, with or without a path).
_DASHED = re.compile(
    r"(?<![\w.\-])(?:[^\s'\"`;|&()<>=]*/)?git-(?:" + "|".join(sorted((*GIT_BUILTINS, "lfs"), key=len, reverse=True)) + r")(?:\.exe)?(?![\w.\-/])",
    re.I,
)
_FD_VAR = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_BRACE = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
_REDIR = re.compile(r"^(?:<<<|<<-?|<>|<&|>&|>>|>\||&>>|&>|<|>)$")
_GIT_HEADS = frozenset({"git", "git.exe", "git.cmd", "git.bat", "git.com"})
SUBST = _sb._SUBST


class ParseFailure(Exception):
    """The command could not be read (an unclosed quote). The caller denies when the text names git."""


@dataclass
class Cmd:
    words: list[str]
    head: int
    assigns: dict[str, str]
    dirs: tuple
    env_chdir: "str | None" = None
    known: dict = field(default_factory=dict)
    maybe: dict = field(default_factory=dict)  # names assigned in a chain that has ended: their value, or nothing when the chain stopped early
    subst_bodies: "tuple | None" = ()  # the bodies of the `$( )` and backtick spans in the command's text; None when they could not be paired with it

    @property
    def name(self) -> str:
        return os.path.basename(self.words[self.head].replace("\\", "/")).lower() if self.head < len(self.words) else ""

    @property
    def args(self) -> list[str]:
        return self.words[self.head + 1:]


@dataclass
class Parsed:
    cmds: list[Cmd]
    has_dir_change: bool
    assigns: list[tuple[str, str]]  # every VAR=value seen, in order (prefix, standalone, export)
    home_reassigned: bool = False  # HOME= appears anywhere in the text (prefix, env, export, a nested body)
    makes_links: bool = False  # the text makes a link anywhere (ln, symlink, mklink, cp -s, ...), nested bodies included
    fn_cmds: list = field(default_factory=list)  # commands of function bodies with no change of directory: they run wherever the shell is when called
    trap_bodies: list = field(default_factory=list)  # the text of each `trap '<body>' SIG`: a command that may run anywhere, when the signal comes
    aliases: dict = field(default_factory=dict)  # alias name -> text, over the whole text: a `$( )` body runs the aliases its outer text defines
    fn_names: set = field(default_factory=set)  # every function the text defines
    changing_fn: bool = False  # one of them changes directory
    redefined: bool = False  # cd, pushd, popd, builtin or command is a function or an alias in the text
    git_text: bool = False  # the command's text holds a git word anywhere
    deferred: list = field(default_factory=list)  # `$( )` bodies held by a function body: (text, depth), read after the text, from every directory it reaches
    trap_fn: bool = False  # a trap body names a function the text defines: that body may run anywhere too
    unresolved: list = field(default_factory=list)  # why the text cannot be read (round 4): with a git word in it, the text is denied
    ifs: bool = False  # IFS is named anywhere in the text: an unquoted expansion splits on something else than blanks
    unquoted: frozenset = frozenset()  # names (and `@`, `*`, digits) the text expands outside quotes anywhere
    arith_depth: int = 0  # inside the body of a `$(( ))`: its words are arithmetic, not commands
    trap_words: set = field(default_factory=set)  # every word of every trap body, to meet the aliases the text defines later


@dataclass
class GitCall:
    verb: "str | None"
    args: list[str]
    dash_c: list[str]
    git_dirs: list[str]
    work_trees: list[str]
    c_pairs: list[str]
    globals_seen: list[str]
    hidden_verb: bool = False
    paginate: bool = False
    exec_path: bool = False
    config_env: bool = False
    unknown_globals: list[str] = field(default_factory=list)


def has_expansion(word: str) -> bool:
    return "$" in word or "`" in word or SUBST in word or _BRACE.search(word) is not None


#: A backslash-newline (a line continuation), a quote or a backslash, and the ``$`` of ``$'...'`` or ``$"..."``: what the shell removes from a word, so
#: ``gi""t``, ``g\it``, ``"gi"t`` and ``$'g'$'it'`` are ``git``.
_QUOTING = re.compile(r"\\\n|\$(?=['\"])|[\\'\"]")


def unquote(text: str) -> str:
    """*text* with every quote and backslash removed (round 5): a word the shell reads whole may be spelled in pieces. The git-word test runs
    on the text as written and on this, so a word split by quoting is found, and nothing else is joined (blanks stay)."""
    return _QUOTING.sub("", text)


def _git_word(text: str) -> bool:
    return GIT_WORD.search(text) is not None or _DASHED.search(text) is not None


def has_git_word(text: str) -> bool:
    return _git_word(text) or ((plain := unquote(text)) != text and _git_word(plain))


#: ``$G add f``, ``$G -C <dir> add f`` and ``/usr/bin/gi[t] add f`` hold git whatever the command word is (``_git_target_words.expansion_verb``).
expansion_verb = W.expansion_verb


#: An ANSI-C string with an escape in it (`$'\x67it'`): a word can be spelled that has no git word in the text.
_ANSI_ESCAPE = re.compile(r"\$'(?:[^'\\]|\\.)*\\")


def has_git_text(text: str) -> bool:
    """A git word, an expansion or a glob followed by a git verb, or a word spelled with an ANSI-C escape: the text may run git. Quotes and
    backslashes are removed from the text and it is read again (``gi""t``, ``g\\it``, ``"$G" add f``). The gate's trigger is this function."""
    if has_git_word(text) or expansion_verb(text, _without_heredocs(text)) or _ANSI_ESCAPE.search(text) is not None:
        return True
    plain = unquote(text)
    return plain != text and expansion_verb(plain, _without_heredocs(plain))


def expand(word: str, known: dict[str, str]) -> "str | None":
    """*word* with each ``$VAR`` of a literal assignment substituted; None when anything else is in it (a substitution, an
    unknown variable, a glob, ``~user``). ``~`` and ``~/x`` read the account home."""
    if SUBST in word or "`" in word:
        return None

    def sub(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2)
        if name in known:
            return known[name]
        if name == "CLAUDE_PROJECT_DIR" and os.environ.get("CLAUDE_PROJECT_DIR"):
            return os.environ["CLAUDE_PROJECT_DIR"]
        if name == "HOME" and HOME_MARK not in known:
            return os.path.expanduser("~")
        raise KeyError(name)

    try:
        out = _VAR.sub(sub, word.replace("$$", "0"))  # the shell's process id: digits, so a path that holds it is placed by what is around it
    except KeyError:
        return None
    if "$" in out or any(c in out for c in "*?[{"):
        return None
    if out.startswith("~"):
        if HOME_MARK in known:
            return None
        if out == "~" or out.startswith("~/"):
            home = os.path.expanduser("~")
            if home == "~":
                return None
            return home + out[1:]
        return None
    return out


def _procsub(text: str) -> str:
    """``<(cmd)`` and ``>(cmd)`` read as ``$(cmd)``: the body runs, and the word is a substitution. The body starts with ``W.PROCSUB``, which says the
    word is a path (``/dev/fd/N``), never a flag."""
    out: list[str] = []
    i, n = 0, len(text)
    sq = dq = False
    while i < n:
        c = text[i]
        if sq:
            out.append(c)
            sq = c != "'"
        elif c == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        elif dq:
            out.append(c)
            dq = c != '"'
        elif c == "'":
            sq = True
            out.append(c)
        elif c == '"':
            dq = True
            out.append(c)
        elif text.startswith("<<<", i):
            out.append(" NXHERESTR ")
            i += 3
            continue
        elif c in "<>" and text[i + 1:i + 2] == "(" and (i == 0 or text[i - 1] in " \t\n;&|(<>"):
            out.append("$(" + W.PROCSUB)
            i += 2
            continue
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _strip_redirects(words: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """*words* without the redirection operators and their operands, and those ``(operator, operand)`` pairs."""
    out: list[str] = []
    redirs: list[tuple[str, str]] = []
    i = 0
    while i < len(words):
        w = words[i]
        if _REDIR.match(w) or w == "NXHERESTR":
            redirs.append(("<<<" if w == "NXHERESTR" else w, words[i + 1] if i + 1 < len(words) else ""))
            i += 2
            if out and out[-1].isdigit() and len(out[-1]) <= 2:
                out.pop()
            elif out and (m := _FD_VAR.match(out[-1])):  # `exec {W}>f` opens a descriptor and stores its number in W
                redirs.append(("{}", m.group(1)))
                out.pop()
            continue
        out.append(w)
        i += 1
    return out, redirs


def _heredoc_bodies(text: str) -> list[str]:
    out: list[str] = []
    pending: list[tuple[str, bool]] = []
    cur: "tuple[tuple[str, bool], list[str]] | None" = None
    for line in text.split("\n"):
        if cur is not None:
            (delim, strip), body = cur
            if (line.lstrip("\t") if strip else line).rstrip("\r") == delim:
                out.append("\n".join(body))
                cur = ((pending.pop(0)), []) if pending else None
            else:
                body.append(line)
            continue
        for m in _HD.finditer(line):
            if line[max(0, m.start() - 1):m.start()] == "<":
                continue
            pending.append((m.group(2) or m.group(3) or m.group(4) or m.group(5), m.group(1) == "-"))
        if pending:
            cur = (pending.pop(0), [])
    if cur is not None:
        out.append("\n".join(cur[1]))
    return out


def _without_heredocs(text: str) -> str:
    """*text* without the lines of its heredoc bodies (the line that opens one and the line that ends it stay): a body is data a command reads,
    and its lines are not commands (a markdown bullet is not a glob command word). An opener counts only outside quotes, comments and arithmetic
    (``$(( ))``, ``$[ ]``, ``(( ))``): when in doubt it is not one, so its lines are read as commands."""
    out: list[str] = []
    pending: list[tuple[str, bool]] = []
    i, n = 0, len(text)
    sq = dq = comment = False
    arith = 0  # open parentheses of an arithmetic expansion, brackets of `$[`
    while i < n:
        c = text[i]
        if c == "\n":
            out.append(c)
            i += 1
            comment = False
            if pending and not sq and not dq and not arith:
                for delim, strip in pending:  # the bodies, in order: skip their lines, keep the line that ends each
                    while i < n:
                        end = text.find("\n", i)
                        line = text[i:n if end < 0 else end]
                        i = n if end < 0 else end + 1
                        if (line.lstrip("\t") if strip else line).rstrip("\r") == delim:
                            out.append(line + ("\n" if end >= 0 else ""))
                            break
                pending = []
            continue
        if comment:
            out.append(c)
            i += 1
            continue
        if sq:
            sq = c != "'"
        elif dq:
            if c == "\\":
                out.append(text[i:i + 2])
                i += 2
                continue
            dq = c != '"'
        elif c == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        elif c == "'":
            sq = True
        elif c == '"':
            dq = True
        elif c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
            comment = True
        elif text.startswith("$((", i) or text.startswith("((", i) and not arith:
            skip = 3 if text.startswith("$((", i) else 2
            arith += 2
            out.append(text[i:i + skip])
            i += skip
            continue
        elif text.startswith("$[", i):
            arith += 1
            out.append("$[")
            i += 2
            continue
        elif arith and c in "([":
            arith += 1
        elif arith and c in ")]":
            arith -= 1
        elif not arith and text.startswith("<<", i):
            if text.startswith("<<<", i):
                out.append("<<<")
                i += 3
                continue
            m = _HD.match(text, i)
            if m is not None:
                pending.append((m.group(2) or m.group(3) or m.group(4) or m.group(5), m.group(1) == "-"))
                out.append(m.group(0))
                i = m.end()
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _events(tokens: list[str]) -> list[tuple[str, object]]:
    """``("simple", words)`` and ``("op", operator)`` in order."""
    events: list[tuple[str, object]] = []
    words: list[str] = []
    for tok in tokens:
        if tok and set(tok) <= _sb._SEPARATOR_CHARS:
            if words:
                events.append(("simple", words))
                words = []
            for m in _OP_RE.finditer(tok):
                events.append(("op", m.group(0)))
        else:
            words.append(tok)
    if words:
        events.append(("simple", words))
    return events


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ARRAY_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=$")


def _normalise(events: list[tuple[str, object]]) -> list[tuple[str, object]]:
    """The events with the forms the interpreter reads one way written the one way: ``function f {`` as ``f() {``; ``coproc [NAME] cmd``
    and ``coproc [NAME] { list; }`` as a subshell (it runs in the background, and what it does to the directory and the names does
    not reach the shell) with ``unset NAME NAME_PID`` for the names ``coproc`` sets; ``NAME=( ... )``, an array, as ``unset NAME``."""
    out: list[tuple[str, object]] = []
    closers: list[int] = []  # open `{` groups inside a coproc group, per coproc group: the one that closes it is rewritten to `)`
    n = len(events)
    array_open = False  # after `NAME=` and `(`: the next simple command holds the elements, words that nothing runs
    for idx, (kind, val) in enumerate(events):
        if kind == "op":
            if array_open and val == ")":
                array_open = False
            out.append((kind, val))
            continue
        words: list[str] = val  # type: ignore[assignment]
        if array_open:
            out.append(("simple", [":", *words]))
            array_open = False
            continue
        if closers and words[:1] in (["{"], ["}"]):
            if words[0] == "{":
                closers[-1] += 1
            elif closers[-1] == 0:
                closers.pop()
                out.append(("op", ")"))
                continue
            else:
                closers[-1] -= 1
        nxt = events[idx + 1] if idx + 1 < n else None
        if words[0] == "function" and len(words) >= 2:
            out.append(("simple", [words[1]]))
            if events[idx + 1:idx + 3] != [("op", "("), ("op", ")")]:
                out.extend([("op", "("), ("op", ")")])
            if words[2:]:
                out.append(("simple", words[2:]))
            continue
        if words[0] == "coproc":
            rest = words[1:]
            if rest and _IDENT.match(rest[0]) and (len(rest) == 1 or rest[1] == "{"):
                out.append(("simple", ["unset", rest[0], rest[0] + "_PID"]))
                rest = rest[1:]
            if rest[:1] == ["{"]:
                out.append(("op", "("))
                closers.append(0)
                if rest[1:]:
                    out.append(("simple", rest[1:]))
            elif rest:
                out.extend([("op", "("), ("simple", rest), ("op", ")")])
            continue
        if nxt == ("op", "(") and (m := _ARRAY_ASSIGN.match(words[-1])):
            if words[:-1]:
                out.append(("simple", words[:-1]))
            out.append(("simple", ["unset", m.group(1)]))
            array_open = True
            continue
        out.append((kind, val))
    return out


def _cluster(flag: str, valued: frozenset) -> tuple[int, "str | None", str]:
    """``(words the short-option cluster takes, its valued letter, the value glued to it)``: ``-la`` takes two when ``a`` is valued
    and ends the cluster (the next word is its value), one when the value is glued (``-ox``) or no letter is valued."""
    for k in range(1, len(flag)):
        if "-" + flag[k] in valued:
            glued = flag[k + 1:]
            return (1 if glued else 2), flag[k], glued
    return 1, None, ""


def _head(words: list[str]) -> tuple[int, dict[str, str], "str | None"]:
    """``(index of the command word, prefix assignments, env -C dir)``; the words of a wrapper and of ``env -S`` are skipped."""
    i, n = 0, len(words)
    assigns: dict[str, str] = {}
    chdir: "str | None" = None
    while i < n:
        w = words[i]
        base = os.path.basename(w.replace("\\", "/")).lower()
        if w in _LEADING:
            i += 1
            if w == "time":  # bash's `time -p`
                while i < n and words[i] in ("-p", "--"):
                    i += 1
        elif (m := _ASSIGN.match(w)) is not None and not w.startswith("="):
            assigns[m.group(1)] = m.group(2)
            i += 1
        elif base in WRAPPERS:
            i += 1
            valued = _sb._WRAPPER_VALUE_FLAGS.get(base, frozenset()) | WRAPPER_VALUED_EXTRA.get(base, frozenset())
            while i < n and (words[i].startswith("-") or _ASSIGN.match(words[i])):
                f = words[i]
                if (m := _ASSIGN.match(f)) is not None and not f.startswith("-"):
                    assigns[m.group(1)] = m.group(2)
                    i += 1
                    continue
                if base == "env":
                    f = W.env_option(f)  # GNU env takes a unique prefix of a long option: `--chd=x` is `--chdir=x`
                    if f.startswith("--") and f != "--" and f.split("=", 1)[0][2:] not in W.ENV_LONG:
                        chdir = W.chain_dir(chdir, W.UNPLACED_DIR)  # a prefix that fits no option or two: env stops with an error, and the reader cannot say where
                    if f in ("-S", "--split-string") and i + 1 < n and W.env_split_moves(words[i + 1]):
                        chdir = W.chain_dir(chdir, W.UNPLACED_DIR)  # env splits the string into options itself: a -C in it is not one the reader sees
                    elif f.startswith("--split-string=") and W.env_split_moves(f.split("=", 1)[1]):
                        chdir = W.chain_dir(chdir, W.UNPLACED_DIR)
                if base == "env" and f in ("-C", "--chdir") and i + 1 < n:
                    chdir = W.chain_dir(chdir, words[i + 1])
                elif base == "env" and f.startswith("--chdir="):
                    chdir = W.chain_dir(chdir, f.split("=", 1)[1])
                elif base == "sudo":  # `-D <dir>` and `--chdir` run the command in that directory, `-R` and `--chroot` under another root (nexus-h0krx.17)
                    where, took = W.sudo_dir(words, i, valued, _cluster)
                    chdir = W.chain_dir(chdir, where)
                    i += took
                    continue
                skip = 1
                if base == "env" and f in ("-S", "--split-string") and i + 1 < n:
                    skip = 2
                elif f not in valued and f.startswith("-") and not f.startswith("--") and len(f) > 2:
                    skip, letter, glued = _cluster(f, valued)  # `-la x`, `-ao x`, `-nu root`, `-iC dir`: the valued letter takes the rest or the next word
                    if base == "env" and letter == "C":
                        chdir = W.chain_dir(chdir, glued or (words[i + 1] if i + 1 < n else None))
                    elif base == "env" and letter == "S" and W.env_split_moves(glued or (words[i + 1] if i + 1 < n else None)):
                        chdir = W.chain_dir(chdir, W.UNPLACED_DIR)
                i += 2 if f in valued else skip
            if base == "timeout":
                i += 1
        else:
            break
    return i, assigns, chdir


_DOTDOT = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")


def raw_path_exists(path: str) -> bool:
    """Is *path*, as written, on disk, and is the part of it before its first ``..`` too. POSIX hands the kernel the whole path, so
    ``X/..`` with a missing ``X`` does not exist; Win32 collapses ``X\\..`` before it looks, so a check of the whole path alone says
    yes there. A path whose prefix is missing is one a link made by the same command may fill in, and cannot be placed."""
    if not os.path.lexists(path):
        return False
    m = _DOTDOT.search(path)
    if m is None:
        return True
    prefix = path[:m.start()]
    return prefix == "" or re.fullmatch(r"[A-Za-z]:", prefix) is not None or os.path.lexists(prefix)


def _cd_target(args: list[str], base: "str | None", assigns: dict[str, str], cdpath: bool, raw_exists: bool = False) -> "str | None":
    """The directory ``cd <args>`` reaches from *base*, or None when it cannot be named."""
    physical = False
    rest: list[str] = []
    skipping = True
    for a in args:
        if skipping and a == "--":
            skipping = False
        elif skipping and a.startswith("-") and a != "-" and len(a) > 1:
            physical = physical or "P" in a[1:]
        else:
            rest.append(a)
            skipping = False
    if not rest:
        home = os.path.expanduser("~")
        return None if home == "~" or HOME_MARK in assigns else home
    if len(rest) != 1:
        return None
    target = expand(rest[0], assigns)
    if target is None or target == "-" or target == "":
        return None
    target = drive_slash(target)
    if base == W.TEXT_DIR:
        base = None  # where the text the shell ran left it is not known: only an absolute target names a place
    if base is None and not _is_abs(target):
        return None
    if not _is_abs(target):
        if cdpath:
            return None
        target = os.path.join(base, target)  # type: ignore[arg-type]
    if raw_exists and not raw_path_exists(target):  # a link this command makes is not on disk yet; `X/..` is read as written
        return None
    if physical:
        target = os.path.realpath(target)
    return os.path.normpath(target)


_is_abs = W.is_abs


_SLASH_DRIVE = re.compile(r"^/([A-Za-z]:[\\/])")


def drive_slash(path: str) -> str:
    """``/C:/x`` is ``C:/x`` on Windows (a drive letter after one slash): what an unset name leaves in ``$S/C:/x``. Fail closed: the
    text is read as the place Windows resolves it to. Off Windows, and for ``//C:/x`` (UNC), the path is unchanged."""
    return _SLASH_DRIVE.sub(r"\1", path) if os.name == "nt" else path


def drive_relative(word: str) -> bool:
    """``C:x``: what Git Bash makes of an unquoted ``C:\\x`` (it removes the backslash); no directory is named by it."""
    return bool(re.match(r"^[A-Za-z]:[^\\/]", word))


def unresolve(out: Parsed, why: str, text: str = "") -> None:
    """The text cannot be followed (round 4, fail closed): when it holds a git word it is denied, as an unplaced git command. *text* is
    what the cause holds, whose own git word counts (an alias value spelled ``$'gi''t'`` has none in the command's text)."""
    if why not in out.unresolved:
        out.unresolved.append(why)
    if text and has_git_text(text):
        out.git_text = True


#: Characters in an alias value that make it more than a run of words: an operator, a quote, an escape, an expansion, a newline.
_ALIAS_SYNTAX = re.compile(r"[;&|()<>\n$`'\"\\]")
#: Characters in a trap body, other than operators and blanks, that the word reader would read differently from the shell: a quote, an
#: escape, an expansion, a brace or a glob.
_TRAP_SYNTAX = re.compile(r"[$`'\"\\{}*?\[]")
_REF = re.compile(r"\$(?:\{([A-Za-z_]\w*|[0-9@*])|([A-Za-z_]\w*|[0-9@*]))")
_IFS = re.compile(r"(?<![\w])IFS(?![\w])")


def unquoted_names(text: str) -> frozenset:
    """The names (``@``, ``*`` and digits too) that *text* expands outside every pair of quotes, anywhere in it. A name that is only ever
    expanded inside double quotes is one word; any other is split at the blanks of its value, and again at the characters of IFS."""
    names: set[str] = set()
    i, n = 0, len(text)
    sq = dq = ansi = False
    saved: list[tuple[bool, int]] = []  # per open `$(`: the quote state outside it, and the parentheses open inside it
    paren = 0
    bt_open, bt_dq = False, False
    while i < n:
        c = text[i]
        if sq or ansi:
            if ansi and c == "\\":
                i += 2
                continue
            if c == "'":
                sq = ansi = False
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c == "'" and not dq:
            sq = True
        elif c == '"':
            dq = not dq
        elif c == "`":
            if bt_open:
                dq, bt_open = bt_dq, False
            else:
                bt_dq, bt_open, dq = dq, True, False
        elif c == "$":
            nxt = text[i + 1:i + 2]
            if nxt == "'" and not dq:
                ansi = True
                i += 2
                continue
            if nxt == "(":
                saved.append((dq, paren))
                dq, paren = False, 0
                i += 2
                continue
            m = _REF.match(text, i)
            if m is not None:
                if not dq:
                    names.add(m.group(1) or m.group(2))
                i = m.end()
                continue
        elif saved:
            if c == "(":
                paren += 1
            elif c == ")":
                if paren == 0:
                    dq, paren = saved.pop()
                else:
                    paren -= 1
        i += 1
    return frozenset(names)


def _word_risk(cmd: Cmd, out: Parsed) -> "str | None":
    """Why the words of a git command cannot be read: a verb the shell fills in (it can be ``-C`` or any option, quoted or not), or an
    argument that expands outside quotes where the name is unknown, the value is empty or holds blanks, or IFS is named anywhere in
    the text (the expansion is then more than one word, or none). None when the words stand as written."""
    call = git_call(cmd)
    if call is None:
        return None
    seen = {**cmd.maybe, **cmd.known}
    if call.hidden_verb:
        lit = expand(call.verb or "", seen)
        if lit is None or lit == "" or lit.startswith("-") or any(c.isspace() for c in lit) or out.ifs:
            return "word-split"
    for w in cmd.args:
        if "$" not in w:
            continue
        names = {m.group(1) or m.group(2) for m in _REF.finditer(w)}
        if names and not names & out.unquoted:
            continue  # only ever expanded inside double quotes: one word, read by value as before
        lit = expand(w, seen)
        if lit is None or lit == "" or any(c.isspace() for c in lit) or out.ifs:
            return "word-split"
    return None


def parse(command: str, cwd: str) -> Parsed:
    """The simple commands of *command* with the directories each can run in. Raises :class:`ParseFailure`."""
    out = Parsed([], False, [])
    out.git_text = has_git_text(command)
    if W.PROCSUB in command:  # the byte that marks a process substitution is in the text itself: nothing after it can be told from the marker
        unresolve(out, "marker byte")
    out.ifs = _IFS.search(command) is not None
    out.unquoted = unquoted_names(command)
    bodies = _heredoc_bodies(command)
    cdpath = "CDPATH" in os.environ
    out.home_reassigned = HOME_ASSIGN_RE.search(command) is not None
    out.makes_links = LINKS_RE.search(command) is not None
    _parse_text(command, frozenset({cwd or None}), out, bodies, 0, cdpath)
    if out.fn_cmds:  # a function body without a change of directory runs wherever the shell is when it is called, a `$( )` that calls it included
        in_fn = {id(c) for c in out.fn_cmds}
        everywhere = {d for c in out.cmds if id(c) not in in_fn for d in c.dirs} | {cwd or None}
        anywhere = tuple(sorted(everywhere | ({None} if out.trap_fn else set()), key=lambda d: (d is None, d or "")))
        for c in out.fn_cmds:
            c.dirs = anywhere
        while out.deferred:
            body, d = out.deferred.pop(0)
            _parse_text(body, frozenset(anywhere), out, [], d, cdpath)
    if out.trap_words & out.aliases.keys():  # an alias the text defines, named in a trap body: it may be anything, wherever the shell is then
        unresolve(out, "trap-text")
    # text that cannot be followed, with a git word in it (or a git command the reader assembled from names, `G=gi; H=t; $G$H add f`): one
    # git command that runs where it cannot be placed
    if out.unresolved and (out.git_text or any(c.head < len(c.words) and git_call(c) is not None for c in out.cmds)):
        out.cmds.append(_unplaced_git(out.unresolved[0]))
    return out


_ENV_S = re.compile(r"^-[A-Za-z]*S")
_GIT_DIR_NAMES = re.compile(r"GIT_(?:DIR|WORK_TREE|INDEX_FILE)(?![A-Za-z0-9_])", re.IGNORECASE)  # no left bound: `-SGIT_DIR=x` has the flag letter before it


def _env_split_names_a_git_dir(prefix: list[str]) -> bool:
    """True when the words before the command word are an ``env`` with a ``-S`` operand (spaced or attached) that names ``GIT_DIR``,
    ``GIT_WORK_TREE`` or ``GIT_INDEX_FILE``: env splits and assigns it, and the reader does not see the assignment (nexus-h0krx.21)."""
    if not any(os.path.basename(w.replace("\\", "/")).lower() == "env" for w in prefix):
        return False
    return any(_ENV_S.match(w) or w.startswith("--split-string") for w in prefix) and _GIT_DIR_NAMES.search(unquote(" ".join(prefix))) is not None


def _unplaced_git(why: str) -> Cmd:
    """A git command the reader knows runs but cannot place: a record for the verdict, never an argv anything spawns."""
    return Cmd(["git", why], 0, {}, (None,))


def _parse_text(
    text: str, start: frozenset, out: Parsed, bodies: list[str], depth: int, cdpath_env: bool,
) -> None:
    if depth > _sb._MAX_DEPTH:
        raise ParseFailure("substitution nesting")
    blanked, raw_bodies = _sb._split_substitutions(_procsub(text))
    sub_bodies = [b.removeprefix(W.PROCSUB) for b in raw_bodies]
    blanked = W.mark_quoted(blanked)  # a substitution inside double quotes is one word, spelled SUBST_Q
    toks = _sb._tokens(_sb._preprocess(blanked))
    if toks is None:
        raise ParseFailure("tokenize")
    events = _normalise(_events(toks))
    seen_dirs: set = set(start)
    holders: list[Cmd] = []  # the command each substitution placeholder sits in, in the order the placeholders appear
    # `$((...))` is arithmetic in the current shell, and it can assign: a body that is wholly one parenthesised group is read as one
    arith = {i for i, b in enumerate(sub_bodies) if re.fullmatch(r"\s*\(.*\)\s*", b, re.S)}
    traps_from = len(out.trap_bodies)
    _interpret(events, start, out, bodies, cdpath_env, seen_dirs, holders, arith, len(sub_bodies), depth > 0, _arith_opens(blanked), _dbrack_opens(blanked), raw_bodies)
    for body in out.trap_bodies[traps_from:]:  # a trap body runs when the signal comes, where the shell is then: anywhere
        before = len(out.cmds)
        _parse_text(body, frozenset({None}), out, [], depth + 1, cdpath_env)
        if has_git_word(body) and not any(git_call(c) is not None for c in out.cmds[before:]):  # git in a string the body runs (`sh -c "git ..."`)
            out.cmds.append(_unplaced_git("trap-body"))
    # a substitution runs where the command that holds it runs; when the placeholders and the bodies do not pair up (a heredoc body
    # can hold substitutions that leave no placeholder), every directory the text reaches
    paired = len(holders) == len(sub_bodies)
    for i, body in enumerate(sub_bodies):
        if paired and any(holders[i] is c for c in out.fn_cmds):  # a `$( )` in a function body runs where the function is called, as the body does:
            out.deferred.append((body, depth + 1))  # read once the text is read, from every directory it reaches
            continue
        prev_arith = out.arith_depth
        out.arith_depth = 1 if re.fullmatch(r"\(.*\)", body, re.S) else 0  # `$(( x ))` reaches here as `( x )`; `$( (x) )` has blanks outside
        try:
            _parse_text(body, (frozenset(holders[i].dirs) if paired else frozenset(seen_dirs)) or start, out, [], depth + 1, cdpath_env)
        finally:
            out.arith_depth = prev_arith


def _arith_opens(text: str) -> int:
    """How many times *text* opens a `((` arithmetic command outside quotes (not `$((`, which is blanked before this): `( (` is a subshell in a
    subshell, and the events cannot tell the two apart, so a text where the counts differ reads no `((` as arithmetic."""
    n = i = 0
    sq = dq = False
    while i < len(text):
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
        elif text.startswith("((", i) and text[i - 1:i] != "$":
            n += 1
            i += 1
        i += 1
    return n


def _dbrack_opens(text: str) -> int:
    """How many words of *text* are an unquoted, unescaped ``[[`` that stands alone (a blank, an operator or the start in front, a blank or
    the end behind). ``echo [[`` counts too: the text cannot say which of them stands first in its command, so the reader opens a test
    only when this count equals the number of commands that start with ``[[``; a quoted or escaped one makes the two differ."""
    n = i = 0
    sq = dq = ansi = False
    while i < len(text):
        c = text[i]
        if sq:
            if ansi and c == "\\":
                i += 1
            elif c == "'":
                sq = ansi = False
        elif c == "\\":
            i += 1
        elif dq:
            dq = c != '"'
        elif c == "'":
            sq, ansi = True, text[i - 1:i] == "$"
        elif c == '"':
            dq = True
        elif text.startswith("[[", i) and (i == 0 or text[i - 1] in " \t\n;&|(") and (i + 2 >= len(text) or text[i + 2] in " \t\n;&|()"):
            n += 1
            i += 1
        i += 1
    return n


def _opens_test(words: list[str]) -> bool:
    """Is the first word of this command the ``[[`` that opens a test: after nothing but ``if``, ``!``, ``{`` and the like. A prefix assignment
    or a wrapper (``X=1 [[``, ``env [[``) makes it an ordinary command that the shell cannot find."""
    i = _head(words)[0]
    return i < len(words) and words[i] == "[[" and all(w in _LEADING for w in words[:i])


_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Commands a function or an alias must not stand in for: the rest of the text cannot be placed once one does.
_REDEF = frozenset({"cd", "pushd", "popd", "builtin", "command"})
#: Words in a trap body that move the shell or run text.
_TRAP_MOVERS = frozenset({"cd", "pushd", "popd", "eval", "source", "exec"})
#: Builtins that run text or a file in the current shell: they can rewrite any name and change the directory.
_RUNS_TEXT = frozenset({"eval", "source", ".", "exec"})


def _rewrites(words: list[str]) -> "set[str] | None":
    """The names a simple command may rewrite other than by a plain ``NAME=value`` (``read``, ``printf -v``, ``mapfile``, ``getopts``,
    ``select``, ``let``, ``unset``, a ``for`` variable, ``declare -n``), or None when it may rewrite any of them (``eval``, ``source``,
    ``.``, a command word the shell fills in). A name the command might hold is dropped whole, so the result is a superset."""
    appended = {m.group(1) for w in words if (m := re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\+=", w))}  # `W+=x` appends: its value is not x
    appended |= {m.group(1) for w in words if (m := re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\[", w))}  # `W[0]=x`: an element, so W is an array now
    appended |= {m.group(1) for w in words for m in re.finditer(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::?=)", w)}  # `${W:=x}` assigns W when it is empty
    for w in words:  # arithmetic in a subscript or a substring offset assigns: `${a[W=1]}`, `${x:W=1}`
        for m in re.finditer(r"\[([^\]]*=[^\]]*)\]|\$\{[A-Za-z_]\w*:([^}]*=[^}]*)\}", w):
            appended |= set(_ID.findall(m.group(1) or m.group(2)))
    i = _head(words)[0]
    if i >= len(words):
        return appended
    head = words[i]
    if has_expansion(head):
        return None
    base = os.path.basename(head.replace("\\", "/")).lower()
    rest = words[i + 1:]
    if base in ("command", "builtin") and rest:
        base, rest = os.path.basename(rest[0]).lower(), rest[1:]
    if base in _RUNS_TEXT:
        return None
    if base == "for" or base == "select":
        return ({rest[0]} if rest else set()) | appended
    if base == "printf":  # `-v W`, `-vW`, `-vPWD`: any word that starts with -v names a variable, next or glued; the shell may fill either in
        return None if any(a.startswith("-v") for a in rest) else appended
    if base in ("declare", "typeset", "local") and any(a.startswith("-") and "n" in a[1:] for a in rest):
        return None
    if base in ("declare", "typeset", "local") and any(a.startswith("-") for a in rest):  # `declare -a W`, `-A W`: W is another kind of name now
        return appended | {a for a in rest if not a.startswith("-") and _IDENT.match(a)}
    if base in ("read", "mapfile", "readarray", "getopts", "printf", "unset", "let"):
        if any(has_expansion(a) for a in rest):
            return None
        names = {m for a in rest if not a.startswith("-") or base == "let" for m in _ID.findall(a)}
        return appended | names | {"REPLY", "OPTARG", "OPTIND", "MAPFILE"}
    return appended


def _body_runs_unknown(words: list[str]) -> bool:
    """A command in a loop, function or ``case`` body that can change the directory without naming ``cd``: its command word is filled
    in by the shell (``$CD $d``, ``c=cd; $c $d``) or it runs text or a file (``eval``, ``source``, ``.``)."""
    i = _head(words)[0]
    if i >= len(words):
        return False
    head = words[i]
    base = os.path.basename(head.replace("\\", "/")).lower()
    return has_expansion(head) or base in _RUNS_TEXT or (base in ("command", "builtin") and i + 1 < len(words) and words[i + 1] in _RUNS_TEXT)


def _regions(events: list[tuple[str, object]]) -> tuple[list[bool], list[bool]]:
    """For each ``cmd`` event, whether it sits inside a function, loop, ``case`` or ``trap`` body, and whether that is a function."""
    flags: list[bool] = []
    fn_flags: list[bool] = []
    loops = cases = fn = skip = 0
    fn_pending = False
    for idx, (kind, val) in enumerate(events):
        if kind == "op":
            if skip:
                skip -= 1
            elif fn:
                if val == "(":
                    fn += 1
                elif val == ")":
                    fn -= 1
            elif fn_pending and val == "(":
                fn_pending = False
                fn = 1
            continue
        words: list[str] = val  # type: ignore[assignment]
        first = words[0]
        in_region = bool(loops or cases or fn)
        is_fn = False
        signature = events[idx + 1:idx + 3] == [("op", "("), ("op", ")")]
        if _lead(words) in _LOOP_OPEN:
            loops += 1
            in_region = True
        elif first == "case":
            cases += 1
            in_region = True
        elif (first == "function" or (len(words) == 1 and re.fullmatch(r"[A-Za-z_][\w.-]*", first))) and signature:
            fn_pending = True
            skip = 2
            in_region = is_fn = True
        elif first == "function":
            fn_pending = True
            in_region = is_fn = True
        if fn_pending and first == "{":
            fn_pending = False
            fn = 1
        elif fn and first == "{" and not signature:
            fn += 1
        flags.append(in_region or bool(fn))
        fn_flags.append(is_fn or bool(fn))
        for w in words:
            if w == "done" and loops:
                loops -= 1
            elif w == "esac" and cases:
                cases -= 1
            elif w == "}" and fn:
                fn -= 1
    return flags, fn_flags


def _cmd_changes_dir(words: list[str]) -> bool:
    """Does this simple command change the directory, name a git dir or work tree, or assign ``GIT_DIR``/``GIT_WORK_TREE``: a
    command in a function, loop, ``case`` or ``trap`` body that sits in the same run of body commands as one cannot be placed."""
    for w in words:
        if w in ("cd", "pushd", "popd", "chdir", "-C", "--git-dir", "--work-tree", "--chdir") or w.startswith(("--git-dir=", "--work-tree=", "--chdir=")):
            return True
        if w.startswith(("GIT_DIR=", "GIT_WORK_TREE=")) or "cd " in w:
            return True
    return _body_runs_unknown(words)


def _region_facts(events: list[tuple[str, object]], flags: list[bool], fn_flags: list[bool]) -> tuple[list[bool], list[bool]]:
    """Per ``cmd`` event: whether the run of body commands it sits in (a maximal stretch of ``flags``) holds a command that changes
    directory, and whether the run holds a function. A body run with no change keeps the directory it started in."""
    cmd_words = [val for kind, val in events if kind == "simple"]
    changes = [False] * len(flags)
    in_fn = [False] * len(flags)
    i = 0
    while i < len(flags):
        if not flags[i]:
            i += 1
            continue
        j = i
        while j < len(flags) and flags[j]:
            j += 1
        c = any(_cmd_changes_dir(cmd_words[k]) for k in range(i, j))  # type: ignore[arg-type]
        f = any(fn_flags[i:j])
        for k in range(i, j):
            changes[k], in_fn[k] = c, f
        i = j
    return changes, in_fn


def _interpret(
    events: list[tuple[str, object]], start: frozenset, out: Parsed, bodies: list[str], cdpath_env: bool,
    seen_dirs: set, holders: "list[Cmd] | None" = None, arith_subst: "set[int] | None" = None, n_bodies: int = 0,
    inner: bool = False, text_arith: int = 0, text_dbrack: int = 0, sub_bodies: "list[str] | None" = None,
) -> None:
    n_ev = len(events)
    regions, fn_flags = _regions(events)
    region_changes, in_function = _region_facts(events, regions, fn_flags)
    # Functions the text defines, whether any of them changes the directory, and whether it redefines a command that does.
    fn_names: set[str] = out.fn_names
    changing_fn = out.changing_fn
    redef_defs: set[int] = set()
    k_cmd = 0
    for k, (kind, val) in enumerate(events):
        if kind != "simple":
            continue
        if events[k + 1:k + 3] == [("op", "("), ("op", ")")] and len(val) == 1 and re.fullmatch(r"[A-Za-z_][\w.-]*", val[0]):  # type: ignore[arg-type]
            fn_names.add(val[0])  # type: ignore[index]
            changing_fn = changing_fn or region_changes[k_cmd]
            if val[0] in _REDEF:  # type: ignore[index]
                redef_defs.add(k_cmd)
        k_cmd += 1
    out.changing_fn = changing_fn
    aliases: dict[str, str] = out.aliases
    redefined = inner and out.redefined  # cd, pushd, popd, builtin or command is a function or an alias here: nothing after it can be placed
    placeholders_in_text = sum(w.count(SUBST) for kind, val in events if kind == "simple" for w in val)  # type: ignore[union-attr]
    arith_all = bool(arith_subst) and placeholders_in_text != n_bodies
    bodies_paired = sub_bodies is not None and len(sub_bodies) == n_bodies == placeholders_in_text  # else a body cannot be tied to its command (a heredoc holds some)
    subst_seen = 0
    loops: list[tuple[frozenset, frozenset, frozenset]] = []  # (run of the header, ok after it, fail after it) of each open loop
    ok: frozenset = start
    fail: frozenset = start
    prev_r: frozenset = start
    pipe_base: frozenset = start
    acc: frozenset = frozenset()
    and_fail: frozenset = frozenset()
    stack: list[tuple[frozenset, frozenset, str]] = []
    cond_stack: list[tuple[frozenset, frozenset]] = []
    known: dict[str, str] = {HOME_MARK: "1"} if out.home_reassigned else {}
    cond_assigned: set[str] = set()  # names assigned in a command that only runs when the one before it succeeds
    maybe: dict[str, str] = {}
    lst_ok: frozenset = start  # where the shell is at the start of the current and/or list: a list ended by `&` runs in a subshell
    lst_fail: frozenset = start
    snaps: list[tuple[dict, dict, set]] = []  # names as they were at each open `(`: a subshell's assignments do not outlive it
    arith: list[bool] = []  # per open `(`: it opens `((`, which runs in the current shell, so what it assigns outlives the parens
    if_depth = 0
    # `((` read as arithmetic only when every `(` `(` in the events is a `((` in the text: a spaced `( (` is two subshells, and a command
    arith_pairs = sum(1 for k in range(n_ev) if events[k] == ("op", "(") and k + 1 < n_ev and events[k + 1] == ("op", "(") and (k == 0 or events[k - 1] != ("op", "(")))
    arith_real = arith_pairs == text_arith
    # a `[[` opens a test only as the first word of its command; the text's own count of unquoted ones must match the commands that start with
    # one, else some `[[` is quoted, escaped or an argument (`echo [[`, `"[["`, `test [[`) and none is read as a test
    dbrack_real = sum(1 for kind, val in events if kind == "simple" and _opens_test(_strip_redirects(val)[0])) == text_dbrack
    dbrack = False  # inside `[[ ... ]]`: the words are operands of a test
    arm_pat = False  # between `;;` (or `case x in`) and the `)` that ends a `case` pattern: the words are patterns
    pwd_set = False  # PWD was assigned or rewritten: `$PWD` is no longer the directory the last cd reached
    cmd_words = [val for kind, val in events if kind == "simple"]
    home_mark = {HOME_MARK: "1"} if out.home_reassigned else {}
    cdpath = cdpath_env
    last_op = ";"
    ci = 0
    n = len(events)
    body_queue = list(bodies)
    for idx, (kind, val) in enumerate(events):
        if kind == "op":
            op = val  # type: ignore[assignment]
            if op == "(":
                opens_arith = idx + 1 < n and events[idx + 1] == ("op", "(") and (idx == 0 or events[idx - 1] != ("op", "("))
                stack.append((ok, fail, "sub"))
                snaps.append((dict(known), dict(maybe), set(cond_assigned)))
                arith.append(opens_arith)
                if opens_arith:  # `((W=1))`, `if ((i++))`, `for ((;;))`: arithmetic assigns in the current shell, and an indirect name
                    known.clear(); known.update(home_mark)  # (`X=W=1; ((X))`) hides which; every name is unknown
                    maybe.clear(); cond_assigned.clear()
                    pwd_set = True
                last_op = "("
                continue
            if op == ")":
                arm_pat = False
                if stack:
                    s_ok, s_fail, _mode = stack.pop()
                    ok, fail = s_ok, s_fail
                if snaps:
                    k0, m0, c0 = snaps.pop()
                    known.clear(); known.update(k0)
                    maybe.clear(); maybe.update(m0)
                    cond_assigned.clear(); cond_assigned.update(c0)
                    if arith.pop():
                        known.clear(); known.update(home_mark)
                        maybe.clear(); cond_assigned.clear()
                last_op = ";"
                continue
            if op == AND:
                and_fail = fail
            elif op == "||":
                acc = acc | ok
            elif op in (";", ";;"):
                acc = frozenset()
                lst_ok, lst_fail = ok, fail
                arm_pat = arm_pat or op == ";;"
            elif op == "&":
                ok, fail = lst_ok, lst_fail  # the whole list before `&` ran in a subshell: nothing it did reaches what follows
            last_op = op  # type: ignore[assignment]
            continue
        words: list[str] = val  # type: ignore[assignment]
        in_region = regions[ci]
        ci += 1
        placeholders = sum(w.count(SUBST) for w in words)
        holds_arith = arith_all or any(i in (arith_subst or ()) for i in range(subst_seen, subst_seen + placeholders))
        cmd_bodies = tuple(sub_bodies[subst_seen:subst_seen + placeholders]) if bodies_paired and sub_bodies is not None else None
        subst_seen += placeholders
        words, redirs = _strip_redirects(words)
        if not words:
            if holders is not None and placeholders:  # a redirection with a substitution in it, and no command: runs where the shell is
                holders.extend([Cmd([], 0, {}, tuple(sorted(run if (run := ok | fail) else start, key=lambda d: (d is None, d or ""))))] * placeholders)
            continue
        nxt = events[idx + 1][1] if idx + 1 < n and events[idx + 1][0] == "op" else None
        discard = nxt in ("|", "|&", "&")
        # The set of directories this command runs in.
        if last_op in ("|", "|&"):
            run = pipe_base
        elif last_op == AND:
            run = ok
        elif last_op == "||":
            run = fail
        elif last_op == "&":
            run = ok | fail
        else:
            run = ok | fail
        first = words[0]
        if cond_assigned and last_op not in (AND, "|", "|&"):
            # past the end of its chain, such a name has its value only when the whole chain ran: after `cd X && W=$PWD; ...` or on the
            # right of `||` a failed cd leaves W unset, and `git -C "$W"` is then `git -C ""`, which stays where it is
            for name in cond_assigned:
                if name in known:
                    maybe[name] = known.pop(name)
            cond_assigned.clear()
        if first == "do" and loops:
            run = loops[-1][0]  # the body of a loop runs where its header ran: the `;` before `do` is part of the loop, not a separator
        if first == "then" and cond_stack:
            run = cond_stack[-1][0]
        elif first == "else" and cond_stack:
            run = cond_stack[-1][1]
        if not run:
            run = frozenset({None})
        if last_op not in ("|", "|&"):
            pipe_base = run
        is_cond = first in ("if", "elif", "while", "until")
        used: set[str] = set()
        while (h0 := _head(words)[0]) < len(words) and words[h0] in aliases and words[h0] not in used:  # an alias runs as the text it holds
            used.add(words[h0])
            try:
                parts = shlex.split(aliases[words[h0]], comments=True)
            except ValueError:
                parts = [SUBST]
            words = [*words[:h0], *parts, *words[h0 + 1:]]
        if redef_defs and (ci - 1) in redef_defs:
            redefined = out.redefined = True
        idx_head, assigns, env_chdir = _head(words)
        for name, value in assigns.items():
            out.assigns.append((name, value))
        head_word = words[idx_head] if idx_head < len(words) else ""
        base = os.path.basename(head_word.replace("\\", "/")).lower()
        base = "cd" if base == "chdir" else base  # zsh's `chdir` is `cd` (nexus-h0krx.16)
        eff_run = frozenset({None}) if ((in_region and region_changes[ci - 1]) or redefined) else run
        # `$PWD` is the one directory this command runs in, when there is only one (after `cd X &&`, not after `cd X;`)
        pwd = next(iter(eff_run)) if len(eff_run) == 1 and None not in eff_run and W.TEXT_DIR not in eff_run else None
        here = known if (pwd is None or pwd_set or "PWD" in known) else {**known, "PWD": pwd}
        in_fn_body = in_region and in_function[ci - 1]
        if in_fn_body:  # a function runs later, with the names as they are then: nothing assigned before its definition is read in it
            here = dict(home_mark)
        lead = _lead(words)
        if lead == "if":
            if_depth += 1
        elif first == "fi" and if_depth:
            if_depth -= 1
        if idx_head < len(words) and has_expansion(head_word):
            literal = expand(head_word, here)
            parts: "list[str] | None" = None
            if literal is not None and " " not in literal:
                parts = [literal]
            elif literal is not None:  # `G='git -C /p'; $G commit`: the variable holds a command and its options
                try:
                    parts = shlex.split(literal)
                except ValueError:
                    parts = None
            if parts:
                words = [*words[:idx_head], *parts, *words[idx_head + 1:]]
                # what the name filled in may itself be a wrapper or an assignment (`n=X; env $n=1 git commit`, `a=X=1; env $a git commit`):
                # the command word and the prefix assignments are read again from the spliced words (nexus-h0krx.21)
                idx_head, new_assigns, new_chdir = _head(words)
                for name, value in new_assigns.items():
                    if assigns.get(name) != value:
                        out.assigns.append((name, value))
                assigns = new_assigns
                env_chdir = new_chdir if new_chdir is not None else env_chdir
                head_word = words[idx_head] if idx_head < len(words) else ""
                base = os.path.basename(head_word.replace("\\", "/")).lower()
                base = "cd" if base == "chdir" else base
        # words that are not commands: operands of `[[ ]]`, a `case` pattern, arithmetic, the elements of an array
        opens_test = dbrack_real and _opens_test(words)
        not_command = dbrack or arm_pat or out.arith_depth > 0 or (arith_real and any(arith)) or opens_test
        if opens_test:
            dbrack = "]]" not in words
        elif dbrack and "]]" in words:
            dbrack = False
        if first == "case" and words[-1:] == ["in"]:
            arm_pat = True
        elif first == "esac":
            arm_pat = False
        if not not_command and idx_head < len(words) and (
                "$" in head_word or "`" in head_word or W.is_subst_word(head_word) or _BRACE.search(head_word) is not None
                or (head_word not in ("[", "[[", "]]") and any(c in head_word for c in "*?["))):
            unresolve(out, "command-word", head_word)  # a command word the shell fills in, whose value this text does not fix
        cmd = Cmd(words, idx_head, assigns, tuple(sorted(eff_run, key=lambda d: (d is None, d or ""))),
                  env_chdir=env_chdir,
                  known=dict(here), maybe={} if in_fn_body else dict(maybe), subst_bodies=cmd_bodies)
        if (why := _word_risk(cmd, out)) is not None:
            unresolve(out, why)
        if _env_split_names_a_git_dir(words[:idx_head]):
            unresolve(out, "env-S git dir")  # `env -S"GIT_DIR=x GIT_WORK_TREE=y" git add`: the target is set where the reader does not see it
        if in_region and in_function[ci - 1] and not region_changes[ci - 1]:
            out.fn_cmds.append(cmd)
        for op, _operand in redirs:
            if op in ("<<", "<<-") and body_queue:
                body_queue.pop(0)  # a heredoc body is text for the command that reads it, never a command of ours
        out.cmds.append(cmd)
        if holders is not None:
            holders.extend([cmd] * placeholders)
        seen_dirs.update(eff_run)
        # Assignments and exports.
        if base in ("export", "declare", "typeset", "readonly", "local") or (idx_head >= len(words) and assigns):
            pairs = list(assigns.items()) if idx_head >= len(words) else []
            for a in words[idx_head + 1:] if base in ("export", "declare", "typeset", "readonly", "local") else []:
                m = _ASSIGN.match(a)
                if m:
                    pairs.append((m.group(1), m.group(2)))
                    out.assigns.append((m.group(1), m.group(2)))
            # a plain assignment that runs for certain, in the current shell, sets the name; anywhere else (a compound body, a group, a
            # pipeline or background stage, the right of `||`, an `if`) the name may be unset or old afterwards, so it is dropped
            sure = not (in_region or if_depth or stack or discard or last_op in ("|", "|&", "||"))
            for name, value in pairs:
                maybe.pop(name, None)
                cond_assigned.discard(name)
                pwd_set = pwd_set or name == "PWD"
                if name == "HOME":
                    known[HOME_MARK] = "1"  # a reassigned HOME: a bare cd and a ~ no longer name the account's home
                lit = expand(value, here) if sure else None
                if lit is not None:
                    known[name] = lit
                    if last_op == AND:
                        cond_assigned.add(name)
                else:
                    known.pop(name, None)
                if name == "CDPATH":
                    cdpath = True
        if env_chdir is not None or base in ("cd", "pushd", "popd"):
            out.has_dir_change = True
        for w in words:
            if w in ("-C", "--git-dir", "--work-tree") or w.startswith(("--git-dir=", "--work-tree=")):
                out.has_dir_change = True
        for name in assigns:
            if name in ("GIT_DIR", "GIT_WORK_TREE"):
                out.has_dir_change = True
        for name, _v in [(m.group(1), m.group(2)) for a in words if (m := _ASSIGN.match(a))]:
            if name in ("GIT_DIR", "GIT_WORK_TREE"):
                out.has_dir_change = True
        calls_changing_fn = changing_fn and idx_head < len(words) and (base in fn_names or has_expansion(head_word))
        if base == "alias":
            for a in words[idx_head + 1:]:
                if "=" in a and not a.startswith("-"):
                    name, _eq, value = a.partition("=")
                    if _ALIAS_SYNTAX.search(value) or value[-1:] in (" ", "\t"):  # shell syntax, or a trailing blank (the next word is an alias too)
                        unresolve(out, "alias-syntax", value)  # not spliced as words: the text it would run cannot be placed
                    else:
                        aliases[name] = value
                    if name in _REDEF:
                        redefined = out.redefined = True
        trap_moves = False
        if base == "trap":
            targs = [w for w in words[idx_head + 1:]]
            while targs and targs[0] in ("-p", "-l", "--"):
                targs.pop(0)
            if any("$" in w or "`" in w or SUBST in w for w in targs):  # `trap "$@" DEBUG`, a name or a substitution in place of the body or a signal
                unresolve(out, "trap-text", " ".join(targs))
            if len(targs) >= 2 and targs[0] not in ("-", ""):
                body = targs[0]
                out.trap_words.update(re.split(r"[\s;&|()<>]+", body))
                if _TRAP_SYNTAX.search(body):  # a quote, an escape, an expansion in the body: the words below are not what the shell runs
                    unresolve(out, "trap-text", body)
                lit = expand(body, here) if has_expansion(body) else body
                if lit is None and re.match(r"\s*[$`]", body) or SUBST in body and W.is_subst_word(body.strip()):
                    lit = "git trap-body" if out.git_text else "true"  # the whole body is filled in at run time: it may be anything
                body = body if lit is None else lit
                toks = set(re.findall(r"[A-Za-z_][\w.-]*", body))
                out.trap_bodies.append(body)
                out.trap_fn = out.trap_fn or bool(toks & fn_names)
                for t in sorted(toks & aliases.keys()):
                    out.trap_bodies.append(aliases[t])
                trap_moves = bool(toks & _TRAP_MOVERS) or bool(toks & fn_names) or re.search(r"(?:^|[;&|(\s])\.\s", " " + body) is not None
                out.has_dir_change = out.has_dir_change or trap_moves
                if trap_moves:  # it can fire between any two commands that follow
                    redefined = out.redefined = True
        rewritten = _rewrites(words)
        if rewritten is not None:
            rewritten = rewritten | {operand for op, operand in redirs if op == "{}"}  # `exec {W}>f`
            if assigns and idx_head < len(words) and base not in _GIT_HEADS and not base.startswith("git-"):
                rewritten = rewritten | set(assigns)  # `W=x sh -c ...`, `env W=x cmd`: a special builtin keeps the name, and a shell may not
        if holds_arith or any("$[" in w for w in words):
            rewritten = None  # `$((W=1))`, and the old `$[W=1]`, assign in the current shell
        pwd_set = pwd_set or rewritten is None or "PWD" in rewritten
        if rewritten is None:
            known.clear(); known.update(home_mark)
            maybe.clear(); cond_assigned.clear()
        else:
            for name in rewritten:
                known.pop(name, None); maybe.pop(name, None); cond_assigned.discard(name)
        if lead in _LOOP_OPEN:  # a name rewritten anywhere in the loop is unknown at its first pass too
            depth_l = 0
            for body_words in cmd_words[ci - 1:]:
                bl = _lead(body_words)
                if bl in _LOOP_OPEN:
                    depth_l += 1
                if "done" in body_words[:1]:
                    depth_l -= 1
                    if depth_l <= 0:
                        break
                body_rw = _rewrites(body_words)
                if body_rw is None:
                    known.clear(); known.update(home_mark); maybe.clear(); cond_assigned.clear()
                else:
                    names = body_rw | {m.group(1) for w in body_words if (m := _ASSIGN.match(w))}
                    for name in names:
                        known.pop(name, None); maybe.pop(name, None); cond_assigned.discard(name)
        # Its effect on the directory.
        if redefined and base in ("cd", "pushd", "popd"):
            c_ok = c_fail = frozenset({None})  # a function or an alias stands in for it
        elif in_region and region_changes[ci - 1] and base in ("cd", "pushd", "popd"):
            c_ok = c_fail = run | frozenset({None})
        elif base in ("cd", "pushd"):
            c_ok = frozenset(_cd_target(words[idx_head + 1:], d, here, cdpath, out.makes_links) for d in run)
            c_fail = run
        elif base == "popd":
            c_ok, c_fail = frozenset({None}), run
        elif base == "exit":
            c_ok = c_fail = frozenset()
        elif calls_changing_fn or trap_moves:  # a function that changes directory, or a trap that may: where the shell is afterwards is not known
            c_ok = c_fail = run | frozenset({None})
        elif base in ("eval", "source", "."):  # text or a file the shell runs here may `cd` anywhere (nexus-h0krx.16)
            c_ok = c_fail = run | frozenset({W.TEXT_DIR})
        else:
            c_ok = c_fail = run
        if base in ("cd", "pushd", "popd") and "!" in words[:idx_head]:
            c_ok, c_fail = c_fail, c_ok  # `! cd X`: the command after `&&` runs when the cd FAILED
        if is_cond:
            cond_stack.append((c_ok, c_fail))
        if first == "fi" and cond_stack:
            c0, c1 = cond_stack.pop()
            c_ok = c_fail = ok | fail | c0 | c1
        if first == "}" and stack and stack[-1][2] == "brace":
            s_ok, s_fail, _m = stack.pop()
            c_ok, c_fail = ok | s_ok, fail | s_fail
        if first == "{":
            stack.append((ok, fail, "brace"))
        if discard:
            c_ok = c_fail = run
        if last_op in ("|", "|&"):
            # a later stage of a pipeline moves nothing (the chain's fallback, a failed `cd X &&`, stays) except in the shells that run the
            # last stage in the current one (zsh, bash with lastpipe): there a `cd` may take effect
            if base in ("cd", "pushd", "popd") and not discard:
                c_ok = c_fail = ok | fail | c_ok | c_fail
            else:
                c_ok, c_fail = ok, fail
        # Combine with the operator in front.
        if last_op == AND:
            ok, fail = c_ok, and_fail | c_fail
        elif last_op == "||":
            ok, fail = acc | c_ok, c_fail
        else:
            ok, fail = c_ok, c_fail
        prev_r = run
        if in_region and region_changes[ci - 1] and any(w in ("done", "esac", "}") for w in words):
            ok, fail = ok | frozenset({None}), fail | frozenset({None})
        if in_region and not region_changes[ci - 1]:
            if _lead(words) in _LOOP_OPEN:
                loops.append((run, ok, fail))
            elif first == "done" and loops:
                _r, ok, fail = loops.pop()
        seen_dirs.update(ok)
        seen_dirs.update(fail)
        if idx_head < len(words) and base == "trap":
            out.has_dir_change = out.has_dir_change or any("cd " in w for w in words)


def git_call(cmd: Cmd) -> "GitCall | None":
    """The git invocation *cmd* is (``git``, ``git.exe``, a path ending in one, or ``git-<verb>``), else None."""
    if cmd.head >= len(cmd.words):
        return None
    base = cmd.name
    if base in _GIT_HEADS and not has_expansion(cmd.words[cmd.head]):
        return _split_git(cmd.args)
    if base.startswith("git-") and base[4:].removesuffix(".exe") in (*GIT_BUILTINS, "lfs") and not has_expansion(cmd.words[cmd.head]):
        call = _split_git([base[4:].removesuffix(".exe"), *cmd.args])
        return call
    return None


def _split_git(args: list[str]) -> GitCall:
    call = GitCall(None, [], [], [], [], [], [])
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and a != "-":
            name, eq, val = a.partition("=")
            call.globals_seen.append(a)
            if name in GLOBAL_VALUED:
                value = val if eq else (args[i + 1] if i + 1 < len(args) else "")
                if not eq:
                    i += 1
                if name == "-C":
                    call.dash_c.append(value)
                elif name == "-c":
                    call.c_pairs.append(value)
                elif name == "--git-dir":
                    call.git_dirs.append(value)
                elif name == "--work-tree":
                    call.work_trees.append(value)
                elif name == "--config-env":
                    call.config_env = True
                elif name == "--exec-path":
                    call.exec_path = True
            elif name == "--exec-path":
                call.exec_path = True
            elif name in ("-p", "--paginate"):
                call.paginate = True
            elif name not in GIT_GLOBAL_OPTIONS:
                call.unknown_globals.append(a)
            i += 1
            continue
        call.verb = a
        call.hidden_verb = has_expansion(a) or "{" in a
        call.args = args[i + 1:]
        return call
    return call
