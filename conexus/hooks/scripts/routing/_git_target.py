# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``target`` mode of the subagent git guard (RDR-260, row A only): the seatbelt, then the primary checkout is read-only.

``verdict`` reads one Bash command from a subagent, works out every directory each git command can run in (the payload cwd
moved by ``cd``, ``-C``, ``--git-dir``, ``--work-tree``, ``GIT_DIR``, ``GIT_WORK_TREE`` and ``GIT_INDEX_FILE``, through real
paths), asks git which of them is the session repository's primary checkout, and returns the first row that holds, or None.
The rows run in this order: S (the seatbelt, unchanged) and A (a git command that runs in the primary and is not on the closed
read-only allowlist). A failure path (FAIL) can end the check at any step: an unreadable command, a git that will not start or
times out, or an exception denies when the text has a git word, and allows otherwise. Hidden commands, gh and hub, flags that
write a file, shared state and the other environment variables are not judged (Sam, 2026-11-30, T2
``nexus/sam-ruling-rdr260-row-a-only-2026-11-30``). Tables are in ``_git_target_tables``, the directory reading in
``_git_target_parse``, the classification in ``_git_target_resolver``. Stdlib only.
"""
from __future__ import annotations

import os
import re
import shlex
from typing import NamedTuple

import _git_target_parse as P
import _git_target_tables as T
import _git_target_words as W
from _git_target_resolver import Budget, GitResolver, SpawnFailed, TOTAL_BUDGET_S, windows_budget

_MAX_BYTES = 400
#: The settings-file names the forced-strict clause can name (``_audience``: PROJECT_LABEL, HEAD_LABEL, CWD_LABEL, USER_LABEL; its
#: ``environment`` label gives a shorter clause). ``tests/test_git_target_nocd_text.py`` holds this list to ``_audience``.
CLAUSE_LABELS = (".nexus/project.json", ".nexus/project.json at HEAD", ".nexus/project.json (cwd checkout)", "conexus.json")
#: The clause the gate (``_git_target_gate``) appends to a deny when a settings file that could not be read forced strict, cut to what
#: room is left, so its first bytes are all that is sure to fit: ``the full guard applies because `<file>` could not be read``. A clause
#: cut before ``could not be read`` says nothing, so every row text leaves this much room, whatever its target and ``what``.
FORCED_CLAUSE_MIN = len("the full guard applies because `") + max(len(label) for label in CLAUSE_LABELS) + len("` could not be read")
#: What the gate adds around it (" (" and ")") plus the gate's own 2 bytes of slack.
FORCED_CLAUSE_RESERVE = FORCED_CLAUSE_MIN + 4


def _clip(value: str, keep: int) -> str:
    """*value* cut to its last *keep* bytes of UTF-8 (never mid-character) behind an ellipsis, when it is longer than that."""
    raw = value.encode("utf-8")
    if len(raw) <= keep + 10:
        return value
    return "..." + raw[-keep:].decode("utf-8", "ignore") if keep else "..."


def _text(key: str, **kw: str) -> str:
    """The deny text of one row: one short message naming the target it judged, at most 400 BYTES of UTF-8 (a path with
    non-ASCII characters is cut by bytes, not characters). Every deny ends with the same sentence, because the guard cannot
    read a script on disk and agents read a denial as advice: a denied command moved behind a symlink, into a script file or
    into a wrapper is a violation, not a workaround."""
    end = "Hiding a denied command behind a symlink, script file or wrapper is a violation, not a workaround."
    texts = {
        "A": "git {what} is denied: its target counts as a main checkout, not a linked worktree ({target}). In your worktree, use && after cd or git -C. Else stop and hand back; do not reword or reroute. ",
        # a word the shell fills in (`"$@"`, `$(...)`, `"$X"`) may be an `--output=<path>` flag that writes a file in the main checkout (nexus-h0krx.14)
        "A-flag": "git {what} denied: a word the shell fills in may be an --output flag writing into a main checkout ({target}). Write the flag out, or put -- before it. Else stop and hand back; do not reword or reroute. ",
        # the payload cwd is the primary and the text moves nothing: in a subagent a cd from an earlier Bash call is not kept (nexus-h0krx.22).
        # The target is left out, as it is the payload cwd; the routing log carries it. Hedged: the reason may be a flag, not a cd.
        "A-nocd": "git {what} denied in a main checkout. If you cd'd earlier, it is lost in a subagent. Use git -C <worktree> or cd <worktree> && git in one call. Stop and hand back; do not reword or reroute. ",
        "S": "{what} changes state every checkout shares ({why}). Stop and hand back to the caller. ",
        "FAIL": "The guard could not read this command's state ({step}), so a git command in it is denied. Stop and hand back to the caller; do not reword or reroute the command. ",
    }
    # the forced-strict clause (``_git_target_gate``) needs FORCED_CLAUSE_RESERVE bytes of the cap: take the longest cut that leaves them, else any that fits
    for limit in (_MAX_BYTES - FORCED_CLAUSE_RESERVE, _MAX_BYTES):
        for keep in ((28, 24, 20, 16, 12, 8, 0) if key.startswith("A") else (60, 40, 24, 12, 0)):
            out = texts[key].format(**{k: _clip(v, keep) for k, v in kw.items()}) + end
            if len(out.encode("utf-8")) <= limit:
                return out
    return (end.encode("utf-8")[:_MAX_BYTES]).decode("utf-8", "ignore")


class Verdict(NamedTuple):
    row: str
    target: str
    reason: str
    message: str


class Ctx:
    """What the rows share for one command."""

    def __init__(self, command: str, cwd: str, parsed: P.Parsed, res: GitResolver) -> None:
        self.command, self.cwd, self.parsed, self.res = command, cwd, parsed, res
        self.session = res.has_session
        self.known: dict[str, str] = {}
        for name, value in parsed.assigns:
            lit = P.expand(value, self.known)
            if lit is not None:
                self.known[name] = lit
        self.assigned: dict[str, list[str]] = {}
        for name, value in parsed.assigns:
            self.assigned.setdefault(name, []).append(value)
        self.git_cmds = [(c, g) for c in parsed.cmds if (g := P.git_call(c)) is not None]
        # A command that makes a link (ln, symlink, mklink, cp -s, a language's symlink call, a PowerShell link) anywhere in its text,
        # nested bodies included, can name the link in the same breath.
        self.makes_links = parsed.makes_links or any(c.name in ("ln", "mklink", "mklink.exe", "junction", "junction.exe", "new-item") for c in parsed.cmds)


def _deny(row: str, target: str, reason: str, text: str) -> Verdict:
    return Verdict(row, target, reason, text)


# -- targets ---------------------------------------------------------------------------------------------------------


def _native(path: str) -> str:
    """An MSYS path (``/c/x``) or a drive after one slash (``/C:/x``) spelled for Windows; every other path unchanged."""
    if os.name == "nt" and re.match(r"^/[A-Za-z](/|$)", path):
        return path[1].upper() + ":" + (path[2:] or "/")
    return P.drive_slash(path)


def _join(base: "str | None", path: str, known: dict[str, str]) -> "str | None":
    p = P.expand(path, known)
    if p is None or P.drive_relative(p):
        return None
    p = _native(p)
    if P._is_abs(p):
        return os.path.normpath(p)
    if base is None:
        return None
    return os.path.normpath(os.path.join(base, p))


class Target(NamedTuple):
    directory: "str | None"  # None: cannot be named
    cls: str  # primary | worktree | repo | elsewhere
    label: str
    bases: tuple = ()  # the lexical and the physical reading of where the command runs, when both can be named
    text: bool = False  # the directory is unknown only because text the shell ran (``eval``, ``source``, ``.``) may have changed it


def _raw_path(base: "str | None", path: str, known: dict[str, str]) -> "str | None":
    """*path* joined to *base* as written, ``..`` and all: the path the kernel is handed, before anything normalises it."""
    p = P.expand(path, known)
    if p is None or P.drive_relative(p):
        return None
    p = _native(p)
    if P._is_abs(p):
        return p
    return None if base is None else os.path.join(base, p)


def _missing_link_target(ctx: "Ctx", base: "str | None", path: str, known: dict[str, str]) -> bool:
    """True when the command may make a link and *path* (as written) is not on disk yet, so it cannot be placed."""
    if not ctx.makes_links:
        return False
    raw = _raw_path(base, path, known)
    return raw is None or not P.raw_path_exists(raw)


def _join_physical(base: "str | None", path: str, known: dict[str, str]) -> "str | None":
    """*path* as the kernel walks it: relative to *base* (itself a real path), with every symlink resolved before the ``..``
    that follows it. ``git -C``, ``env -C`` and ``--git-dir`` chdir this way; ``cd`` without ``-P`` does not."""
    p = P.expand(path, known)
    if p is None or P.drive_relative(p):
        return None
    p = _native(p)
    if P._is_abs(p):
        return os.path.realpath(p)
    if base is None:
        return None
    return os.path.realpath(os.path.join(base, p))


_RANK = {"primary": 0, "worktree": 1, "repo": 2, "elsewhere": 3}


def targets_of(ctx: Ctx, cmd: P.Cmd, call: "P.GitCall | None") -> list[Target]:
    """Every place *cmd* can run, classified. An unnamed place is the primary. Each ``-C``, ``env -C``, ``--git-dir`` and
    ``--work-tree`` is read twice, lexically (the text's ``..``) and physically (the kernel's), and a command whose either
    reading is the primary has the primary as its target."""
    out: list[Target] = []
    for base in cmd.dirs:
        text = base == W.TEXT_DIR
        base = None if text else base
        lex: "str | None" = base
        phys: "str | None" = os.path.realpath(base) if base else None
        unplaced = False
        if cmd.env_chdir is not None:
            unplaced = unplaced or _missing_link_target(ctx, lex, cmd.env_chdir, cmd.known)
            lex, phys = _join(lex, cmd.env_chdir, cmd.known), _join_physical(phys, cmd.env_chdir, cmd.known)
        gitdirs: list[str] = []
        trees: list[str] = []
        if call is not None:
            for p in call.dash_c:
                unplaced = unplaced or _missing_link_target(ctx, lex, p, cmd.known)
                lex, phys = _join(lex, p, cmd.known), _join_physical(phys, p, cmd.known)
            gitdirs = list(call.git_dirs)
            trees = list(call.work_trees)
            for pair in call.c_pairs:  # `-c core.worktree=<dir>` aims the command at that tree; a relative one is read from the git dir, so it is not placed
                whole = P.expand(pair, cmd.known)
                if whole is None:  # a word the shell fills in: unplaced when it may hold that key (the key is not literal, or it is that one)
                    key_lit = P.expand(pair.partition("=")[0], cmd.known)
                    unplaced = unplaced or key_lit is None or key_lit.lower() == "core.worktree"
                    continue
                key, _eq, val = whole.partition("=")
                if key.lower() == "core.worktree":
                    if P._is_abs(_native(val)):
                        trees.append(val)
                    else:
                        unplaced = True
        for name, bucket in (("GIT_DIR", gitdirs), ("GIT_WORK_TREE", trees), ("GIT_INDEX_FILE", trees)):
            for v in ctx.assigned.get(name, []):
                bucket.append(v)
        if unplaced:
            out.append(_unresolved(ctx, "a path the command may link into place"))
            continue
        first = _classify(ctx, lex, gitdirs, trees, cmd, _join)
        second = first if (phys == lex and not gitdirs and not trees) else _classify(ctx, phys, gitdirs, trees, cmd, _join_physical)
        chosen = first if _RANK[first.cls] <= _RANK[second.cls] else second
        out.append(chosen._replace(bases=(lex, phys) if lex is not None and phys is not None else (), text=text and chosen.directory is None))
    return out


def _unresolved(ctx: Ctx, what: str) -> Target:
    return Target(None, "primary" if ctx.session else "repo", what)


def _classify(ctx: Ctx, d: "str | None", gitdirs: list[str], trees: list[str], cmd: P.Cmd, join) -> Target:
    res = ctx.res
    if d is None:
        return _unresolved(ctx, "an unresolved directory")
    # A link made by this very command is not on disk yet: a path that does not exist cannot be placed (RDR-260 review).
    if ctx.makes_links and not os.path.lexists(d):
        return _unresolved(ctx, "a directory the command may link into place")
    classes: list[tuple[str, str]] = [(res.classify(d), d)]
    for g in gitdirs:
        p = join(d, g, cmd.known)
        if p is None:
            return _unresolved(ctx, "an unresolved git dir")
        if _missing_link_target(ctx, d, g, cmd.known):
            return _unresolved(ctx, "a git dir the command may link into place")
        classes.append((res.classify_gitdir(p), p))
    for w in trees:
        p = join(d, w, cmd.known)
        if p is None:
            return _unresolved(ctx, "an unresolved work tree")
        if _missing_link_target(ctx, d, w, cmd.known):
            return _unresolved(ctx, "a work tree the command may link into place")
        classes.append((res.classify(p), p))
    for want in ("primary", "worktree", "repo"):
        for cls, where in classes:
            if cls == want:
                return Target(where, cls, where)
    return Target(classes[0][1], "elsewhere", classes[0][1])


# -- rows ------------------------------------------------------------------------------------------------------------


def _row_s(ctx: Ctx) -> "Verdict | None":
    """The seatbelt (``_user_git_seatbelt.decide``), judged from the payload cwd as it judges everywhere else, with its reads
    of the tree budgeted: a spawn that fails raises instead of reading as "nothing to lose"."""
    import _user_git_seatbelt as sb  # noqa: PLC0415

    original = sb._run_git

    def run_git(target: str, *args: str):
        return ctx.res.run(target, *args, step="seatbelt state")

    sb._run_git = run_git
    try:
        hit = sb.decide(ctx.command, ctx.cwd or None)
        if hit is not None:
            return _deny("S", ctx.cwd, hit.label, _text("S", what="git " + hit.label, why="it destroys history or work that cannot be recovered"))
    finally:
        sb._run_git = original
    return None


def _a_allows(ctx: Ctx, cmd: P.Cmd, call: P.GitCall, where: "str | None" = None, text_dir: bool = False) -> "str | None":
    """None when the call is on the read-only allowlist, else what is not. *text_dir*: the target is unknown only because text the shell ran
    may have moved it, so the environment that text may have set is not judged, as it is not in a worktree (nexus-h0krx.16, .21)."""
    if call.hidden_verb:
        return "a verb that holds an expansion"
    if call.config_env:
        return "--config-env"
    if call.exec_path:
        return "--exec-path"
    if call.paginate:
        return "-p/--paginate"
    if call.unknown_globals:
        return call.unknown_globals[0]
    for pair in call.c_pairs:
        key = pair.split("=", 1)[0].lower()
        if not (key.startswith(T.BENIGN_C_PREFIXES) or key in T.BENIGN_C_KEYS):
            return "-c " + key
    for name in sorted(ctx.assigned):  # a variable that makes git run a program or read a config file the agent wrote (nexus-h0krx.21)
        if T.is_program_env(name):
            return name + "="
    if not text_dir and (hidden := _hidden_env(ctx)) is not None:
        return hidden
    if "ext::" in P.unquote(ctx.command).lower():  # an ext:: remote runs its command when the protocol is allowed, and a config file the agent wrote can allow it
        return "an ext:: URL"
    if call.verb is None:
        return None if all(g in ("--version", "-v") for g in call.globals_seen) and call.globals_seen else "no verb"
    args: list[str] = []
    for a in call.args:
        if a.startswith("$") or a.startswith(P.SUBST):
            lit = P.expand(a, cmd.known)
            args.append(lit if lit is not None and lit.startswith("-") else a)
        else:
            args.append(a)
    verb = call.verb
    if verb in T.STRICT_WORD_VERBS:
        args = []
        for a in call.args:
            lit = P.expand(a, {**cmd.maybe, **cmd.known} if verb in T.MAYBE_UNSET_OK else cmd.known) if P.has_expansion(a) else a
            if lit is None or lit == "" or any(c.isspace() for c in lit):
                return "a word the shell fills in"
            args.append(lit)
    for g in call.globals_seen:
        name = g.split("=", 1)[0]
        if name not in T.GLOBAL_OK and name != "-c" and name != "--version":
            return name
    if T.help_only(verb, args):
        return None
    if verb == "bundle":
        ok, why, out = T.bundle_ok(args)
        if not ok:
            return why
        if out not in ("", "-") and (ctx.makes_links or _place(ctx, where, out, cmd.known) == "primary"):
            return "bundle create into the main checkout, or a path the shell fills in"
        return None
    if verb == "merge-file":
        ok, why, out = T.merge_file_ok(args)
        if not ok:
            return why
        if out and (ctx.makes_links or _place(ctx, where, out, cmd.known) == "primary"):
            return "merge-file writes its first file (-p sends it to the output)"
        return None
    if verb == "stash":
        sub = args[0] if args else ""  # git reads the subcommand from the first word: `stash -m list` is a push with the message `list`
        if sub == "create":  # an unreferenced commit object: no ref, no tree contents, no HEAD; the index file may get a stat refresh under index.lock (nexus-h0krx.19)
            ok, why = T.stash_create_ok(args[1:])
            return None if ok else why
        if sub not in ("list", "show"):
            return "stash " + sub
        if _flag_supply(ctx, cmd, call):
            return W.FLAG_SUPPLY
        ok, why = T.read_only_ok("stash", args[1:])
        return None if ok else why
    if verb == "worktree":
        sub = args[0] if args else ""
        if sub == "list":
            return None if T.read_worktree_list(args[1:]) else "worktree list flag"
        if sub == "add":
            ok, why = T.worktree_add_ok(args[1:], lambda p: where is None or os.path.lexists(p if os.path.isabs(p) else os.path.join(where, p)))
            return None if ok else why
        return "worktree " + sub
    if verb == "fetch":
        ok, why = T.fetch_ok(args)
        return None if ok else why
    if (new := T.new_repo_verb(verb)) is not None:
        ok, why, dest = T.new_repo_ok(new, call.args)
        if ok and (env := _git_env(ctx, call)) is not None:
            ok, why = False, env
        if ok and (ctx.makes_links or _place(ctx, where, dest, cmd.known) != "elsewhere" or _in_a_repo(where, dest, cmd.known)):
            ok, why = False, new + " into a repository"
        return None if ok else why + "; what passes here is " + T.NEW_REPO_SHAPE[new] + ", every word literal, the path outside every repository, no GIT_ variable set"
    if _flag_supply(ctx, cmd, call):  # `"$@"`, `"$X"`, `$(echo --output=x)`: words that can be any flag, `--output` included (nexus-h0krx.14, .15)
        return W.FLAG_SUPPLY
    ok, why = T.read_only_ok(verb, args)
    return None if ok else (why or verb)


_FOR_LOOP = re.compile(r"\bfor[ \t]+([A-Za-z_]\w*)[ \t]+in[ \t]+([^;\n|&()<>$`\\'\"*?\[{]*?)[ \t]*(?:;|\n)[ \t]*do\b")
_LOOP_ITEM = re.compile(r"[A-Za-z0-9_./@:+%~,^][A-Za-z0-9_./@:+%~,^=-]*")


def _set_elsewhere(ctx: Ctx, name: str, assigned: bool = True) -> bool:
    """True when the text can give *name* a value the assignments do not show: ``NAME+=``, ``read``, ``mapfile``, ``getopts``, ``declare``,
    ``printf -v`` and the like naming it; with *assigned*, a plain ``NAME=`` counts too."""
    n = re.escape(name)
    return re.search(r"\b" + n + (r"\+?=" if assigned else r"\+=") + r"|\b(?:read|mapfile|readarray|getopts|declare|typeset|unset|printf|select" + ("|local|export" if assigned else "") + r")\b[^\n;|&]*\b" + n + r"\b", ctx.command) is not None


def _literal_loops(ctx: Ctx) -> dict[str, str]:
    """``for NAME in a b c; do``: NAME -> ``a`` when every item is a plain word that does not start with a dash and nothing else in the text can
    set NAME (an assignment, ``read``, ``declare``, ``printf -v``): the loop never makes NAME a flag, so ``git show "$NAME:path"`` is no flag supply."""
    cached = getattr(ctx, "_loops", None)
    if cached is None:
        cached = {}
        for m in _FOR_LOOP.finditer(ctx.command):
            name, items = m.group(1), m.group(2).split()
            if not items or not all(_LOOP_ITEM.fullmatch(i) for i in items) or name in ctx.assigned:
                continue
            if len([x for x in _FOR_LOOP.finditer(ctx.command) if x.group(1) == name]) > 1 or _set_elsewhere(ctx, name):
                continue
            cached[name] = items[0]
        ctx._loops = cached
    return cached


def _dashless_names(ctx: Ctx) -> dict[str, str]:
    """Names the text assigns anywhere, every time to a value that does not start with a dash (a plain word, or one that starts with the value of
    such a name or of a loop variable, ``p="${t}:path"``): whatever point of the text reads one, a `$( )` body read apart from the assignment
    included, its value starts with that text and is no flag."""
    base = _literal_loops(ctx)
    found: dict[str, str] = {}
    for _ in range(3):  # a value that starts with a name found on an earlier pass
        grew = False
        for name, values in ctx.assigned.items():
            if name in found or _set_elsewhere(ctx, name, False) or any(not v or v.startswith("-") or P.SUBST in v or any(c in v for c in "`\\\"'") for v in values):
                continue
            if all("$" not in v or not W.unknown_lead(v, {**base, **found}) for v in values):
                found[name] = values[-1] if "$" not in values[-1] else (P.expand(values[-1], {**base, **found}) or "x")
                grew = True
        if not grew:
            break
    return found


def _flag_supply(ctx: Ctx, cmd: P.Cmd, call: P.GitCall) -> bool:
    """True when a word of the call's arguments is filled in by the shell and can be a flag the reader does not see (``_git_target_words.supplies_flag``)."""
    seen = {**_literal_loops(ctx), **_dashless_names(ctx), **cmd.maybe, **cmd.known}
    bodies = cmd.subst_bodies
    if bodies is not None and sum(w.count(P.SUBST) for w in cmd.words) != len(bodies):
        bodies = None  # a body that cannot be tied to its word (a substitution in a redirect) reads as live
    skipped = sum(w.count(P.SUBST) for w in cmd.words[:len(cmd.words) - len(call.args)])
    shadowed = "git" in ctx.parsed.fn_names or "git" in ctx.parsed.aliases  # a function or alias named git: what `git ...` prints is its own
    return W.supplies_flag(call.verb, call.args, bodies, skipped, lambda w: "$" in w and P.expand(w, seen) is None and W.unknown_lead(w, seen), shadowed)


def _place(ctx: Ctx, base: "str | None", path: str, known: dict[str, str]) -> str:
    """The class of *path* named from *base*, read lexically and physically; ``primary`` when either reading is, or when
    it cannot be read."""
    if base is None:
        return "primary"
    lex, phys = _join(base, path, known), _join_physical(os.path.realpath(base), path, known)
    if lex is None or phys is None:
        return "primary"
    classes = {ctx.res.classify(lex), ctx.res.classify(phys)}
    return next(c for c in ("primary", "worktree", "repo", "elsewhere") if c in classes)


def _in_a_repo(base: "str | None", path: str, known: dict[str, str]) -> bool:
    """True when *path*, or a directory above it, holds a ``.git`` entry (either reading), or it cannot be read: a
    repository that is not the session's is ``elsewhere`` to the resolver, and a new repository does not go inside one."""
    if base is None:
        return True
    for cur in (_join(base, path, known), _join_physical(os.path.realpath(base), path, known)):
        while cur is not None:
            if os.path.lexists(os.path.join(cur, ".git")) or os.path.basename(cur).lower() == ".git":
                return True
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        else:
            return True
    return False


def _git_env(ctx: Ctx, call: P.GitCall) -> "str | None":
    """What sends a ``clone`` or ``init`` somewhere its destination does not say: ``--git-dir``, ``--work-tree``, or any
    ``GIT_`` variable the command sets (a git dir, an index, an object store, a template, a program to run)."""
    if call.git_dirs or call.work_trees:
        return "--git-dir or --work-tree"
    return next((name + "=" for name in sorted(ctx.assigned) if name.upper().startswith("GIT_") and name.upper() not in T.GIT_IDENTITY_VARS), None)


_ALIAS_DEPTH = 8  # aliases followed one into the next: a chain of 8 is read to its end, a 9th alias in it is read as leading to clone or init


def _alias_leads_to_new_repo(call: P.GitCall) -> bool:
    """True when the verb *call* runs is an alias the command itself defines (``-c alias.<verb>=<body>``) whose body leads to
    ``clone`` or ``init``, directly or through other aliases defined the same way, or whose body cannot be read. git keeps the
    last value of a repeated key, so every body of a name is read. The first word of a body is read as git's own splitting
    reads it, quotes removed; a body that is empty, a shell command (``!``), led by an option, filled in by the shell, or
    carries a backslash is read as leading there. A loop of aliases reaches no verb."""
    defined: dict[str, list[str]] = {}
    for pair in call.c_pairs:
        key, _, body = pair.partition("=")
        if key.lower().startswith("alias."):
            defined.setdefault(key[6:].lower(), []).append(body)

    def leads(name: str, seen: frozenset[str], depth: int) -> bool:
        if depth >= _ALIAS_DEPTH:
            return True
        for body in defined.get(name, ()):
            if "\\" in body:
                return True
            words = shlex.split(body)  # an unclosed quote raises, and the rule's failure path denies
            if not words:
                return True
            first = words[0]
            if not T.unsplit_literal(first) or first.startswith(("!", "-")) or T.new_repo_verb(first) is not None:
                return True
            nxt = first.lower()
            if nxt in defined and nxt not in seen and leads(nxt, seen | {nxt}, depth + 1):
                return True
        return False

    name = (call.verb or "").lower()
    return leads(name, frozenset((name,)), 0)


def _new_repo_in_primary(ctx: Ctx, cmd: P.Cmd, call: P.GitCall, t: Target) -> "str | None":
    """For a ``clone`` or ``init`` that runs outside the primary: the word that aims it at the primary, else None. What
    these two verbs write is the path they name (the destination and ``--separate-git-dir``), not the directory git
    runs in. A clone's source is read, so naming the primary there passes."""
    verb = T.new_repo_verb(call.verb)
    # only when the verb run is itself an alias this command defines that leads to clone or init: an alias for another verb
    # changes nothing here
    aliased = verb is None and _alias_leads_to_new_repo(call)
    if call.hidden_verb or (verb is None and not aliased):
        return None
    bases = t.bases or (t.directory,)
    # a name set in a chain that has ended is its value, or nothing when the chain stopped early: each word is read both ways
    knowns = [cmd.known] if not cmd.maybe else [{**cmd.maybe, **cmd.known}, {**{n: "" for n in cmd.maybe}, **cmd.known}]
    if verb is None:  # an alias this command defines can be clone or init: any word that names the primary denies
        words = [(w, False) for a in call.args for w in (a, a.partition("=")[2]) if w]
    else:
        if not all(T.unsplit_literal(a) or all(x not in (None, "") and " " not in x and not x.startswith("-")
                                                for x in (P.expand(a, k) for k in knowns)) for a in call.args):
            return "a word the shell fills in"
        for name in sorted(ctx.assigned):
            if name.upper().startswith("GIT_") and name.upper() not in T.GIT_IDENTITY_VARS and any(
                    P.expand(v, cmd.known) is None or _place(ctx, b, v, cmd.known) == "primary" for v in ctx.assigned[name] for b in bases):
                return name + "= aimed at the main checkout"
        words = T.new_repo_paths(verb, call.args)
        words += [(w.partition("=")[2], False) for w, _ in words if "=" in w]  # -c core.worktree=<path>
        if verb == "init" and (t.cls == "worktree" and not [w for w, must in words if must and not w.startswith("-")]):
            return "init in a linked worktree rewrites the shared git directory"
    for word, must in words:
        if P.expand(word, knowns[0]) is None:
            if must:
                return "a path the shell fills in"
            continue
        places = {_place(ctx, b, word, k) for b in bases for k in knowns}
        if "primary" in places or (must and ctx.makes_links):
            return "into the main checkout"
        if verb == "init" and must and "worktree" in places:
            return "init in a linked worktree rewrites the shared git directory"
    return None


def _output_in_primary(ctx: Ctx, cmd: P.Cmd, call: P.GitCall, t: Target) -> "str | None":
    """For a command that runs outside the primary: the word that makes it write a file in the main checkout (``--output``, a bundle,
    merge-file's first file, ...), else None. The path is judged where it resolves from the directory the command runs in, so
    ``../../../f`` from a worktree nested in the primary is the primary's tree."""
    if call.hidden_verb or call.verb is None:
        return None
    knowns = [cmd.known] if not cmd.maybe else [{**cmd.maybe, **cmd.known}, {**{n: "" for n in cmd.maybe}, **cmd.known}]
    bases = t.bases or (t.directory,)
    seen = {**cmd.maybe, **cmd.known}
    args = [lit if "$" in a and (lit := P.expand(a, seen)) is not None else a for a in call.args]  # a name that holds `--output=x` is that flag
    for word in T.output_paths(call.verb, args):
        if word in ("-", ""):
            continue
        if any(P.expand(word, k) is None for k in knowns):
            return "an output path the shell fills in"
        if ctx.makes_links or any(_place(ctx, b, word, k) == "primary" for b in bases for k in knowns):
            return "an output file in the main checkout"
    if W.takes_output_flag(call.verb, call.args) and _flag_supply(ctx, cmd, call):  # an array, a substitution or a name that may be `--output=<primary>/x`
        return W.FLAG_SUPPLY
    return None


_SETTERS = frozenset({"export", "declare", "typeset", "readonly", "local"})
_NAME_READERS = frozenset({"read", "mapfile", "readarray", "getopts"})
_SET_KEYWORD = re.compile(r"^-[A-Za-z]*[ka][A-Za-z]*$")  # `set -k` (keyword) and `set -a` (allexport): a name is set or exported without an assignment word
_ENV_SPLIT = re.compile(r"^-[A-Za-z]*S")  # `env -S`, spaced or attached (`-S"A=1"`, `-iSA=1`): its operand is a command line split by env, not by the shell
_NAMEREF = re.compile(r"^-[A-Za-z]*n")  # `declare -n r=HOME; r=/x` sets HOME through the reference
_ANSI_ESCAPE = re.compile(r"\$'[^']*\\(?:x|u|U|[0-7])")  # `$'GIT\x5fCONFIG_COUNT'`: a name spelled in escapes


def _hidden_env(ctx: Ctx) -> "str | None":
    """For a git command that runs in the main checkout: what in the text may set a program-running variable without a ``NAME=value``
    word the reader sees, else None. RDR-260 round 4's rule, fail closed: text that holds a git word and cannot be followed denies.
    Here that is a name of ``PROGRAM_ENV`` anywhere in the text (quotes and backslashes removed, as ``has_git_text`` reads), a file or
    text the shell runs (``.``, ``source``, ``eval``), a name the shell fills in after ``export``, ``declare``, ``env``, ``read`` and the
    like, ``env -S``, ``set -k``/``set -a`` and a name spelled in ``$'..'`` escapes. It is judged only for a command that targets the
    main checkout: a worktree sources an environment file every day (nexus-h0krx.21)."""
    if (name := T.env_name_in(P.unquote(ctx.command))) is not None:
        return name
    if _ANSI_ESCAPE.search(ctx.command):
        return "an escaped name"
    for c in ctx.parsed.cmds:
        if c.head >= len(c.words):
            continue
        base, rest = c.name, c.words[c.head + 1:]
        if base in (".", "source", "eval"):
            return "sourced or eval text" if base != "eval" else "eval text"
        if base in ("declare", "typeset", "local") and any(_NAMEREF.match(w) for w in rest):
            return "a name reference"
        if base in _SETTERS and any(not w.startswith("-") and P.has_expansion(w.partition("=")[0] if "=" in w else w) for w in rest):
            return "a name the shell fills in"
        if base in _NAME_READERS and any(not w.startswith("-") and P.has_expansion(w) for w in rest):
            return "a name the shell fills in"
        if base == "let" and any(P.has_expansion(w.partition("=")[0]) for w in rest):
            return "a name the shell fills in"
        if base == "printf" and any(w.startswith("-v") and (P.has_expansion(w) or (w == "-v" and i + 1 < len(rest) and P.has_expansion(rest[i + 1])))
                                    for i, w in enumerate(rest)):
            return "a name the shell fills in"
        if base == "set" and any(_SET_KEYWORD.match(w) or w in ("keyword", "allexport") for w in rest):
            return "set -k or -a"
        if any(os.path.basename(w.replace("\\", "/")).lower() == "env" for w in c.words[:c.head]) and any(
                _ENV_SPLIT.match(w) or w.startswith("--split-string") for w in c.words[:c.head]):
            return "env -S"
    return None


def _trace_bad(ctx: Ctx, cmd: P.Cmd, t: Target) -> "str | None":
    """For any target: a ``GIT_TRACE*`` or ``GIT_REDIRECT_*`` variable whose value is a path that resolves into the main checkout, or
    cannot be resolved, else None. The path is placed as ``--output`` is (``_output_in_primary``): git writes the file, whatever
    directory it runs in. A flag, a file descriptor and a path outside the main checkout pass (nexus-h0krx.21)."""
    names = sorted(n for n in ctx.assigned if T.is_trace_env(n))
    if not names:
        return None
    knowns = [cmd.known] if not cmd.maybe else [{**cmd.maybe, **cmd.known}, {**{n: "" for n in cmd.maybe}, **cmd.known}]
    bases = t.bases or (t.directory,)
    for name in names:
        for value in ctx.assigned[name]:
            if any((lit := P.expand(value, k)) is None for k in knowns):
                return name + "= unread"
            for k in knowns:
                lit = P.expand(value, k) or ""
                lit = re.sub(r"^af_unix:(?:stream:|dgram:)?", "", lit.lstrip("+"))
                if lit.lower() in T.TRACE_NO_FILE:
                    continue
                if any(_place(ctx, b, lit, k) == "primary" for b in bases):
                    return name + "="
    return None


def _moved_by_nothing(ctx: Ctx, cmd: P.Cmd, call: P.GitCall) -> bool:
    """True when the payload cwd is the main checkout and nothing in the text moves *cmd* off it: no ``cd``, ``-C``, ``env -C``,
    ``--git-dir``, ``--work-tree``, ``GIT_DIR``, ``GIT_WORK_TREE`` or ``GIT_INDEX_FILE``. Such a command runs there because the
    shell it runs in starts there: a subagent's ``cd`` from an earlier Bash call does not carry over (nexus-h0krx.22)."""
    if ctx.parsed.has_dir_change or call.dash_c or cmd.env_chdir is not None or call.git_dirs or call.work_trees:
        return False
    if any(n.upper() in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY") for n in ctx.assigned):
        return False
    if any(pair.partition("=")[0].lower() == "core.worktree" for pair in call.c_pairs):
        return False
    if any(w in ("-D", "--chdir") or w.startswith("--chdir=") for c in ctx.parsed.cmds for w in c.words[:c.head]):  # sudo -D <dir>
        return False
    if any(c.name in ("eval", "source", ".", "exec") for c in ctx.parsed.cmds if c.head < len(c.words)):  # text that may cd
        return False
    return bool(ctx.cwd) and cmd.dirs == (ctx.cwd,) and ctx.res.classify(ctx.cwd) == "primary"


def _row_a(ctx: Ctx) -> "Verdict | None":
    if not ctx.session:
        return None
    for cmd, call in ctx.git_cmds:
        for t in targets_of(ctx, cmd, call):
            if (traced := _trace_bad(ctx, cmd, t)) is not None:
                what = (call.verb or "command") + " (" + traced + ")"
                return _deny("A", ctx.res.primary or t.label, what, _text("A", what=what, target=ctx.res.primary or t.label))
            if t.cls != "primary":
                bad = _new_repo_in_primary(ctx, cmd, call, t) or _output_in_primary(ctx, cmd, call, t)
                if bad is not None:
                    target = ctx.res.primary or t.label
                    what = (call.verb or "command") + " (" + bad + ")"
                    return _deny("A", target, what, _text(_key(bad, "A"), what=_what(call, bad, what), target=target))
                continue
            bad = _a_allows(ctx, cmd, call, t.directory, t.text)
            if bad is not None:
                what = (call.verb or "command") + (" (" + bad + ")" if bad and bad != call.verb else "")
                return _deny("A", t.label, what, _text(_key(bad, "A-nocd" if _moved_by_nothing(ctx, cmd, call) else "A"), what=_what(call, bad, what), target=t.label))
    return None


def _key(bad: str, key: str) -> str:
    """The deny text for a row-A reason: a word the shell fills in that may be a flag has its own, every other reason the row's."""
    return "A-flag" if bad == W.FLAG_SUPPLY else key


def _what(call: P.GitCall, bad: str, what: str) -> str:
    return (call.verb or "command") if bad == W.FLAG_SUPPLY else what


# -- the verdict -----------------------------------------------------------------------------------------------------


def _git_present(parsed: P.Parsed) -> bool:
    for c in parsed.cmds:
        if c.head < len(c.words) and P.git_call(c) is not None:
            return True
    return False


def verdict_relevant(command: str) -> bool:
    """Text only: does *command* have a git word, or an expansion followed by a git verb."""
    return P.has_git_text(command)


def fallback(command: str, step: str) -> "Verdict | None":
    """The failure path: deny when the text has a git word anywhere, or a command word that is an expansion followed by a
    git verb; allow otherwise."""
    if verdict_relevant(command):
        return _deny("FAIL", "", step, _text("FAIL", step=step))
    return None


def verdict(
    command: str, cwd: str, payload: "dict | None" = None, resolver: "GitResolver | None" = None,
    budget_s: "float | None" = None,
) -> "Verdict | None":
    """None to allow, else the first row that holds. Never raises: every failure is the failure path."""
    try:
        return _verdict(command, cwd, payload, resolver, budget_s)
    except P.ParseFailure as exc:
        return fallback(command, "reading the command: " + str(exc))
    except SpawnFailed as exc:
        return fallback(command, str(exc))
    except Exception as exc:  # noqa: BLE001 -- fail closed
        return fallback(command, "an error in the rule: " + type(exc).__name__)


def _verdict(command: str, cwd: str, payload: "dict | None", resolver: "GitResolver | None", budget_s: "float | None") -> "Verdict | None":
    parsed = P.parse(command, cwd)
    if resolver is None:
        total = budget_s if budget_s is not None else (windows_budget() if os.name == "nt" else TOTAL_BUDGET_S)
        resolver = GitResolver([os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd], Budget(total))
    ctx = Ctx(command, cwd, parsed, resolver)
    v = _row_s(ctx)  # the seatbelt reads the command's text, so it runs on every command, hidden ones included
    if v is None and _git_present(parsed):
        v = _row_a(ctx)
    return v
