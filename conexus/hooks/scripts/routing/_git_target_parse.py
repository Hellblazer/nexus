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

import _user_git_seatbelt as _sb
from _git_target_tables import GIT_BUILTINS, GIT_GLOBAL_OPTIONS, GLOBAL_VALUED, WRAPPERS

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
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$", re.S)
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_HD = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\([A-Za-z0-9_]+)|([A-Za-z0-9_.\-]+))")
#: A standalone git, gh or hub word, or a path that ends in one: not ``github``, ``.git``, ``git-x`` or a ``git/`` segment.
GIT_WORD = re.compile(r"(?<![\w.\-])(?:[^\s'\"`;|&()<>=]*/)?(?:git|gh|hub)(?:\.exe)?(?![\w.\-/])", re.I)
#: ``git-<built-in>`` as its own program (a dashed form of a git command, with or without a path).
_DASHED = re.compile(
    r"(?<![\w.\-])(?:[^\s'\"`;|&()<>=]*/)?git-(?:" + "|".join(sorted((*GIT_BUILTINS, "lfs"), key=len, reverse=True)) + r")(?:\.exe)?(?![\w.\-/])",
    re.I,
)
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
    wrappers: list[str]
    dirs: tuple
    region: bool = False
    heredocs: list[str] = field(default_factory=list)
    here_strings: list[str] = field(default_factory=list)
    piped_in: bool = False
    env_chdir: "str | None" = None
    env_split: "str | None" = None
    sub: bool = False
    known: dict = field(default_factory=dict)
    redirs: list = field(default_factory=list)
    pipe_feed: list = field(default_factory=list)  # heredoc and here-string bodies of the earlier commands of its pipeline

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
    text_has_heredoc: bool = False
    home_reassigned: bool = False  # HOME= appears anywhere in the text (prefix, env, export, a nested body)
    makes_links: bool = False  # the text makes a link anywhere (ln, symlink, mklink, cp -s, ...), nested bodies included
    all_bodies: list = field(default_factory=list)  # every heredoc and here-string body of the whole command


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


def has_git_word(text: str) -> bool:
    return GIT_WORD.search(text) is not None or _DASHED.search(text) is not None


def has_git_word_hidden(text: str) -> bool:
    """:func:`has_git_word`, also with quotes and backslashes removed: a word split by quotes or a backslash is still the
    program name to the shell that reads the string."""
    return has_git_word(text) or has_git_word(re.sub(r"[\\'\"]", "", text))


def is_git_word(token: str) -> bool:
    base = os.path.basename(token.replace("\\", "/")).lower()
    return base in {"git", "git.exe", "gh", "gh.exe", "hub", "hub.exe"} and not has_expansion(token)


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
        out = _VAR.sub(sub, word)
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
    """``<(cmd)`` and ``>(cmd)`` read as ``$(cmd)``: the body runs, and the word is a substitution."""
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
            out.append("$(")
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


def _head(words: list[str]) -> tuple[int, dict[str, str], list[str], "str | None", "str | None"]:
    """``(index of the command word, prefix assignments, wrappers, env -C dir, env -S string)``."""
    i, n = 0, len(words)
    assigns: dict[str, str] = {}
    wrappers: list[str] = []
    chdir: "str | None" = None
    split: "str | None" = None
    while i < n:
        w = words[i]
        base = os.path.basename(w.replace("\\", "/")).lower()
        if w in _LEADING:
            i += 1
        elif (m := _ASSIGN.match(w)) is not None and not w.startswith("="):
            assigns[m.group(1)] = m.group(2)
            i += 1
        elif base in WRAPPERS:
            wrappers.append(base)
            i += 1
            valued = _sb._WRAPPER_VALUE_FLAGS.get(base, frozenset())
            while i < n and (words[i].startswith("-") or _ASSIGN.match(words[i])):
                f = words[i]
                if (m := _ASSIGN.match(f)) is not None and not f.startswith("-"):
                    assigns[m.group(1)] = m.group(2)
                    i += 1
                    continue
                if base == "env" and f in ("-C", "--chdir") and i + 1 < n:
                    chdir = words[i + 1]
                elif base == "env" and f.startswith("--chdir="):
                    chdir = f.split("=", 1)[1]
                skip = 1
                if base == "env" and f in ("-S", "--split-string") and i + 1 < n:
                    split = words[i + 1]
                    skip = 2
                elif base == "env" and f.startswith("--split-string="):
                    split = f.split("=", 1)[1]
                elif base == "env" and f.startswith("-") and not f.startswith("--") and "S" in f[1:]:
                    rest = f[f.index("S") + 1:]
                    if rest:
                        split = rest
                    elif i + 1 < n:
                        split = words[i + 1]
                        skip = 2
                if split is not None:
                    split = split.replace("\\_", " ")
                i += 2 if f in valued else skip
            if base == "timeout":
                i += 1
        else:
            break
    return i, assigns, wrappers, chdir, split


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
    if base is None and not _is_abs(target):
        return None
    if not _is_abs(target):
        if cdpath:
            return None
        target = os.path.join(base, target)  # type: ignore[arg-type]
    if raw_exists and not os.path.lexists(target):  # a link this command makes is not on disk yet; `X/..` is read as written
        return None
    if physical:
        target = os.path.realpath(target)
    return os.path.normpath(target)


def _is_abs(path: str) -> bool:
    if os.name == "nt":
        return os.path.isabs(path) or bool(re.match(r"^[A-Za-z]:[\\/]", path))
    return os.path.isabs(path)


def drive_relative(word: str) -> bool:
    """``C:x``: what Git Bash makes of an unquoted ``C:\\x`` (it removes the backslash); no directory is named by it."""
    return bool(re.match(r"^[A-Za-z]:[^\\/]", word))


def parse(command: str, cwd: str) -> Parsed:
    """The simple commands of *command* with the directories each can run in. Raises :class:`ParseFailure`."""
    out = Parsed([], False, [])
    bodies = _heredoc_bodies(command)
    out.text_has_heredoc = bool(bodies)
    cdpath = "CDPATH" in os.environ
    out.home_reassigned = HOME_ASSIGN_RE.search(command) is not None
    out.makes_links = LINKS_RE.search(command) is not None
    _parse_text(command, frozenset({cwd or None}), out, bodies, 0, False, cdpath)
    out.all_bodies = list(bodies) + [h for c in out.cmds for h in c.here_strings]
    return out


def _parse_text(
    text: str, start: frozenset, out: Parsed, bodies: list[str], depth: int, sub: bool, cdpath_env: bool,
) -> None:
    if depth > _sb._MAX_DEPTH:
        raise ParseFailure("substitution nesting")
    blanked, sub_bodies = _sb._split_substitutions(_procsub(text))
    toks = _sb._tokens(_sb._preprocess(blanked))
    if toks is None:
        raise ParseFailure("tokenize")
    events = _events(toks)
    seen_dirs: set = set(start)
    _interpret(events, start, out, bodies, sub, cdpath_env, seen_dirs)
    for body in sub_bodies:
        _parse_text(body, frozenset(seen_dirs) or start, out, [], depth + 1, True, cdpath_env)


def _regions(events: list[tuple[str, object]]) -> list[bool]:
    """For each ``cmd`` event, whether it sits inside a function, loop, ``case`` or ``trap`` body."""
    flags: list[bool] = []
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
        signature = events[idx + 1:idx + 3] == [("op", "("), ("op", ")")]
        if first in _LOOP_OPEN:
            loops += 1
            in_region = True
        elif first == "case":
            cases += 1
            in_region = True
        elif (first == "function" or (len(words) == 1 and re.fullmatch(r"[A-Za-z_][\w.-]*", first))) and signature:
            fn_pending = True
            skip = 2
            in_region = True
        elif first == "function":
            fn_pending = True
            in_region = True
        if fn_pending and first == "{":
            fn_pending = False
            fn = 1
        elif fn and first == "{" and not signature:
            fn += 1
        flags.append(in_region or bool(fn))
        for w in words:
            if w == "done" and loops:
                loops -= 1
            elif w == "esac" and cases:
                cases -= 1
            elif w == "}" and fn:
                fn -= 1
    return flags


def _interpret(
    events: list[tuple[str, object]], start: frozenset, out: Parsed, bodies: list[str], sub: bool, cdpath_env: bool,
    seen_dirs: set,
) -> None:
    regions = _regions(events)
    changes_dir = out_has_change_pending(events)
    ok: frozenset = start
    fail: frozenset = start
    prev_r: frozenset = start
    pipe_base: frozenset = start
    acc: frozenset = frozenset()
    and_fail: frozenset = frozenset()
    stack: list[tuple[frozenset, frozenset, str]] = []
    cond_stack: list[tuple[frozenset, frozenset]] = []
    known: dict[str, str] = {HOME_MARK: "1"} if out.home_reassigned else {}
    cdpath = cdpath_env
    last_op = ";"
    ci = 0
    n = len(events)
    body_queue = list(bodies)
    pipe_acc: list[str] = []
    for idx, (kind, val) in enumerate(events):
        if kind == "op":
            op = val  # type: ignore[assignment]
            if op == "(":
                stack.append((ok, fail, "sub"))
                last_op = "("
                continue
            if op == ")":
                if stack:
                    s_ok, s_fail, _mode = stack.pop()
                    ok, fail = s_ok, s_fail
                last_op = ";"
                continue
            if op == AND:
                and_fail = fail
            elif op == "||":
                acc = acc | ok
            elif op in (";", ";;"):
                acc = frozenset()
            last_op = op  # type: ignore[assignment]
            continue
        words: list[str] = val  # type: ignore[assignment]
        in_region = regions[ci]
        ci += 1
        words, redirs = _strip_redirects(words)
        if not words:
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
            run = prev_r
        else:
            run = ok | fail
        first = words[0]
        if first == "then" and cond_stack:
            run = cond_stack[-1][0]
        elif first == "else" and cond_stack:
            run = cond_stack[-1][1]
        if not run:
            run = frozenset({None})
        if last_op not in ("|", "|&"):
            pipe_base = run
        is_cond = first in ("if", "elif", "while", "until")
        idx_head, assigns, wrappers, env_chdir, env_split = _head(words)
        for name, value in assigns.items():
            out.assigns.append((name, value))
        head_word = words[idx_head] if idx_head < len(words) else ""
        base = os.path.basename(head_word.replace("\\", "/")).lower()
        eff_run = frozenset({None}) if (in_region and changes_dir) else run
        if idx_head < len(words) and has_expansion(head_word):
            literal = expand(head_word, known)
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
                head_word = parts[0]
                base = os.path.basename(head_word.replace("\\", "/")).lower()
        cmd = Cmd(words, idx_head, assigns, wrappers, tuple(sorted(eff_run, key=lambda d: (d is None, d or ""))),
                  region=in_region, piped_in=last_op in ("|", "|&"), env_chdir=env_chdir, env_split=env_split, sub=sub,
                  known=dict(known))
        cmd.redirs = redirs
        for op, operand in redirs:
            if op in ("<<", "<<-") and body_queue:
                cmd.heredocs.append(body_queue.pop(0))
            elif op == "<<<":
                cmd.here_strings.append(operand)
        if cmd.piped_in:
            cmd.pipe_feed = list(pipe_acc)
        else:
            pipe_acc = []
        pipe_acc = pipe_acc + cmd.heredocs + cmd.here_strings
        out.cmds.append(cmd)
        seen_dirs.update(eff_run)
        # Assignments and exports.
        if base in ("export", "declare", "typeset", "readonly", "local") or (idx_head >= len(words) and assigns):
            pairs = list(assigns.items()) if idx_head >= len(words) else []
            for a in words[idx_head + 1:] if base in ("export", "declare", "typeset", "readonly", "local") else []:
                m = _ASSIGN.match(a)
                if m:
                    pairs.append((m.group(1), m.group(2)))
                    out.assigns.append((m.group(1), m.group(2)))
            for name, value in pairs:
                if name == "HOME":
                    known[HOME_MARK] = "1"  # a reassigned HOME: a bare cd and a ~ no longer name the account's home
                lit = expand(value, known)
                if lit is not None:
                    known[name] = lit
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
        # Its effect on the directory.
        if in_region and base in ("cd", "pushd", "popd"):
            c_ok = c_fail = run | frozenset({None})
        elif base in ("cd", "pushd"):
            c_ok = frozenset(_cd_target(words[idx_head + 1:], d, known, cdpath, out.makes_links) for d in run)
            c_fail = run
        elif base == "popd":
            c_ok, c_fail = frozenset({None}), run
        elif base == "exit":
            c_ok = c_fail = frozenset()
        else:
            c_ok = c_fail = run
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
            c_ok = c_fail = pipe_base
        # Combine with the operator in front.
        if last_op == AND:
            ok, fail = c_ok, and_fail | c_fail
        elif last_op == "||":
            ok, fail = acc | c_ok, c_fail
        else:
            ok, fail = c_ok, c_fail
        prev_r = run
        if in_region and out.has_dir_change and any(w in ("done", "esac", "}") for w in words):
            ok, fail = ok | frozenset({None}), fail | frozenset({None})
        seen_dirs.update(ok)
        seen_dirs.update(fail)
        if idx_head < len(words) and base == "trap":
            out.has_dir_change = out.has_dir_change or any("cd " in w for w in words)


def out_has_change_pending(events: list[tuple[str, object]]) -> bool:
    """True when any command of the text changes directory, names a git dir or work tree, or assigns ``GIT_DIR``: the
    case where a command inside a function, loop, ``case`` or ``trap`` cannot be placed."""
    for kind, val in events:
        if kind != "simple":
            continue
        words: list[str] = val  # type: ignore[assignment]
        for w in words:
            if w in ("cd", "pushd", "popd", "-C", "--git-dir", "--work-tree", "--chdir") or w.startswith(("--git-dir=", "--work-tree=", "--chdir=")):
                return True
            if w.startswith(("GIT_DIR=", "GIT_WORK_TREE=")) or "cd " in w:
                return True
    return False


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
