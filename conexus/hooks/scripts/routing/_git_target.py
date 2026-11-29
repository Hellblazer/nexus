# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``target`` mode of the subagent git guard (RDR-260): deny what reaches the primary checkout or shared state.

``verdict`` reads one Bash command from a subagent, works out every directory each git, gh or hub command can run in,
asks git where those directories sit relative to the session repository's primary checkout, and returns the first row
that holds, or None. The rows run in this order: B1 (the seatbelt's rows, unchanged), A (the primary, off the read-only
allowlist), G (gh and hub on the primary), W (a flag that writes into the primary), E (an environment variable that
redirects git), B2 to B7 (shared state), C (hidden commands that could reach the primary). A failure path (FAIL) can end
the check at any step: an unreadable command, a git that will not start or times out, or an exception denies when the
text has a git word, and allows otherwise. Tables are in ``_git_target_tables``, the directory reading in
``_git_target_parse``, the classification in ``_git_target_resolver``, rows B2 to B7 and C in ``_git_target_rows``.
Stdlib only.
"""
from __future__ import annotations

import os
import re
from typing import NamedTuple

import _git_target_parse as P
import _git_target_tables as T
from _git_target_resolver import Budget, GitResolver, SpawnFailed, TOTAL_BUDGET_S, windows_budget

_MAX_BYTES = 400


def _clip(value: str, keep: int) -> str:
    """*value* cut to its last *keep* bytes of UTF-8 (never mid-character) behind an ellipsis, when it is longer than that."""
    raw = value.encode("utf-8")
    if len(raw) <= keep + 10:
        return value
    return "..." + raw[-keep:].decode("utf-8", "ignore") if keep else "..."


def _text(key: str, cd_hint: bool = False, **kw: str) -> str:
    """The deny text of one row: one short message naming the target it resolved and the working shape, at most 400 BYTES
    of UTF-8 (a path with non-ASCII characters is cut by bytes, not characters). Every deny ends with the same sentence,
    because the guard cannot read a script on disk and agents read a denial as advice: a denied command moved behind a
    symlink, into a script file or into a wrapper is a violation, not a workaround."""
    end = "Hiding a denied command behind a symlink, script file or wrapper is a violation, not a workaround."
    cd_text = "If a `cd X;` put you here, chain it with " + "&" * 2 + " or use git -C X. "  # built, so no census reads a command chain in this source
    texts = {
        "A": "git {what} would run in the primary checkout ({target}), which is read-only for agents. Run it in a linked worktree, or hand back the diff. ",
        "G": "{what} would act on the primary checkout ({target}). Run it in a linked worktree, or hand back what it should do. ",
        "W": "git {what} would write {path}, inside the primary checkout. Write the file outside the primary, or hand it back. ",
        "E": "{name} can redirect git's index, objects or commands, so it is not allowed on a git, gh or hub command. Drop it. ",
        "B": "{what} changes state every checkout shares ({why}). Hand it back to the caller. ",
        "C": "{what} hides a command that could reach the primary checkout ({target}). Spell it plainly, as its own command with its target as a literal path, so the guard can read it. ",
        "FAIL": "The guard could not read this command's state ({step}), so a git command in it is denied. Spell it plainly, as its own command, with its target as a literal path, and run it again. ",
    }
    for hint in ((cd_text, "") if cd_hint else ("",)):
        for keep in (60, 40, 24, 12, 0):
            out = texts[key].format(**{k: _clip(v, keep) for k, v in kw.items()}) + hint + end
            if len(out.encode("utf-8")) <= _MAX_BYTES:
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
    """An MSYS path (``/c/x``) spelled for Windows; every other path unchanged."""
    if os.name == "nt" and re.match(r"^/[A-Za-z](/|$)", path):
        return path[1].upper() + ":" + (path[2:] or "/")
    return path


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
    return raw is None or not os.path.lexists(raw)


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
        for name, bucket in (("GIT_DIR", gitdirs), ("GIT_WORK_TREE", trees)):
            for v in ctx.assigned.get(name, []):
                bucket.append(v)
        if unplaced:
            out.append(_unresolved(ctx, "a path the command may link into place"))
            continue
        first = _classify(ctx, lex, gitdirs, trees, cmd, _join)
        second = first if (phys == lex and not gitdirs and not trees) else _classify(ctx, phys, gitdirs, trees, cmd, _join_physical)
        out.append(first if _RANK[first.cls] <= _RANK[second.cls] else second)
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


def _in_session(t: Target) -> bool:
    return t.cls in ("primary", "worktree", "repo")


# -- rows ------------------------------------------------------------------------------------------------------------


def _row_b1(ctx: Ctx) -> "Verdict | None":
    import _user_git_seatbelt as sb  # noqa: PLC0415

    original = sb._run_git

    def run_git(target: str, *args: str):  # budgeted, and a spawn that fails raises instead of reading as "nothing to lose"
        return ctx.res.run(target, *args, step="seatbelt state")

    sb._run_git = run_git
    try:
        hit = sb.decide(ctx.command, ctx.cwd or None)
        if hit is not None:
            return _deny("B1", ctx.cwd, hit.label, _text("B", what="git " + hit.label, why="it destroys history or work that cannot be recovered"))
        for cmd, call in ctx.git_cmds:
            if call.verb is None or call.hidden_verb:
                continue
            for t in targets_of(ctx, cmd, call):
                form = sb._form(call.verb, call.args, t.directory)
                if form is None:
                    continue
                if form.kind == "text" or t.directory is None or sb._has_something_to_lose(form, t.directory):
                    return _deny("B1", t.label, form.label, _text("B", what="git " + form.label, why="it destroys history or work that cannot be recovered"))
    finally:
        sb._run_git = original
    return None


def _a_allows(ctx: Ctx, cmd: P.Cmd, call: P.GitCall, where: "str | None" = None) -> "str | None":
    """None when the call is on the read-only allowlist, else what is not."""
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
    for name in ("PAGER", "EDITOR"):
        if name in ctx.assigned:
            return name + "="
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
    for g in call.globals_seen:
        name = g.split("=", 1)[0]
        if name not in T.GLOBAL_OK and name != "-c" and name != "--version":
            return name
    if verb == "stash":
        sub = next((a for a in args if not a.startswith("-")), "")
        if sub not in ("list", "show"):
            return "stash " + sub
        i = args.index(sub)
        ok, why = T.read_only_ok("stash", args[:i] + args[i + 1:])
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
    ok, why = T.read_only_ok(verb, args)
    return None if ok else (why or verb)


def _row_a(ctx: Ctx) -> "Verdict | None":
    if not ctx.session:
        return None
    for cmd, call in ctx.git_cmds:
        for t in targets_of(ctx, cmd, call):
            if t.cls != "primary":
                continue
            bad = _a_allows(ctx, cmd, call, t.directory)
            if bad is not None:
                what = (call.verb or "command") + (" (" + bad + ")" if bad and bad != call.verb else "")
                return _deny("A", t.label, what, _text("A", cd_hint=ctx.parsed.has_dir_change, what=what, target=t.label))
    return None


_GH_READ = frozenset({
    ("pr", "view"), ("pr", "list"), ("pr", "diff"), ("pr", "checks"), ("pr", "status"), ("issue", "view"),
    ("issue", "list"), ("issue", "status"), ("run", "view"), ("run", "list"), ("workflow", "view"),
    ("workflow", "list"), ("repo", "view"), ("release", "view"), ("release", "list"), ("auth", "status"),
})


def _gh_api_ok(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a in ("-f", "-F", "--field", "--raw-field", "--input") or a.startswith(("--field=", "--raw-field=", "--input=")):
            return False
        if a in ("-X", "--method"):
            if i < len(args) and args[i].upper() != "GET":
                return False
        elif a.startswith("-X") and a[2:].upper() != "GET":
            return False
        elif a.startswith("--method=") and a.split("=", 1)[1].upper() != "GET":
            return False
    return True


def _gh_allows(cmd: P.Cmd) -> "str | None":
    args = list(cmd.args)
    while args and args[0] in ("-R", "--repo", "--hostname"):
        args = args[2:]
    while args and args[0].startswith(("--repo=", "-R")) and len(args[0]) > 2 and args[0] != "-R":
        args = args[1:]
    words = [a for a in args if not a.startswith("-")]
    first = words[0] if words else ""
    if any(P.has_expansion(w) for w in words[:1 if first in ("api", "search") else 2]):
        return "an expansion in the subcommand"
    second = words[1] if len(words) > 1 else ""
    if first == "search" or (first, second) in _GH_READ:
        return None
    if first == "api":
        return None if _gh_api_ok(args[args.index("api") + 1:] if "api" in args else []) else "api with a write method or body"
    return ("gh " + first + (" " + second if second else "")).strip()


def _row_g(ctx: Ctx) -> "Verdict | None":
    if not ctx.session:
        return None
    for cmd in ctx.parsed.cmds:
        name = cmd.name.removesuffix(".exe")
        if name not in ("gh", "hub") or P.has_expansion(cmd.words[cmd.head]):
            continue
        for t in targets_of(ctx, cmd, None):
            if t.cls != "primary":
                continue
            if name == "gh":
                bad = _gh_allows(cmd)
                what = bad or ""
            else:
                call = P._split_git(cmd.args)
                if call.verb is not None and call.verb in T.GIT_BUILTINS:
                    bad = _a_allows(ctx, cmd, call, t.directory)
                    what = "hub " + (call.verb or "")
                else:
                    bad = "hub " + (call.verb or "")
                    what = bad
            if bad is not None:
                return _deny("G", t.label, what, _text("G", what=what or "gh", target=t.label))
    return None


def _config_is_write(args: list[str]) -> bool:
    flags = [a.split("=", 1)[0] for a in args if a.startswith("-")]
    if any(f in ("--get", "--get-all", "--get-regexp", "--list", "-l", "--get-urlmatch") for f in flags) or args[:1] in (["get"], ["list"]):
        return False
    pos = [a for a in args if not a.startswith("-")]
    return bool(any(f in ("--add", "--unset", "--unset-all", "--replace-all", "--rename-section", "--remove-section", "--edit", "-e") for f in flags) or args[:1] in (["set"], ["unset"], ["edit"]) or len(pos) >= 2)


def _write_paths(call: P.GitCall) -> list[str]:
    """The paths a write-bearing flag of *call* names, abbreviations of the long flags included."""
    verb = call.verb or ""
    out: list[str] = []
    args = call.args
    if verb == "bundle" and args[:1] == ["create"]:
        pos = [a for a in args[1:] if not a.startswith("-")]
        if pos:
            out.append(pos[0])
        return out
    entry = T.W_FLAGS.get(verb)
    if entry is None or (verb == "config" and not _config_is_write(args)):
        return out
    longs, shorts = entry
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            break
        if a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            if len(name) >= 2 and any(f.startswith(name) for f in longs):
                if eq:
                    out.append(val)
                elif i < len(args):
                    out.append(args[i])
                    i += 1
        elif shorts and a.startswith("-") and len(a) > 1:
            cluster = a[1:]
            for j, ch in enumerate(cluster):
                if ch in shorts:
                    rest = cluster[j + 1:]
                    if rest:
                        out.append(rest.lstrip("="))
                    elif i < len(args):
                        out.append(args[i])
                        i += 1
                    break
    return out


def _row_w(ctx: Ctx) -> "Verdict | None":
    if not ctx.res.has_session:
        return None
    for cmd, call in ctx.git_cmds:
        paths = _write_paths(call)
        if not paths:
            continue
        for t in targets_of(ctx, cmd, call):
            for p in paths:
                resolved = _join(t.directory, p, cmd.known)
                if resolved is None or ctx.res.classify(resolved) == "primary":
                    shown = resolved or p
                    return _deny("W", t.label, (call.verb or "") + " writes " + shown,
                                 _text("W", what=call.verb, path=shown if resolved else "a path the guard cannot resolve (" + p + ")"))
    return None


def _row_e(ctx: Ctx) -> "Verdict | None":
    for name, value in ctx.parsed.assigns:
        if not (name.startswith("GIT_") or name.startswith("GH_")):
            continue
        if name in T.ENV_BENIGN or name in T.ENV_TARGET:
            continue
        if name in T.ENV_CONDITIONAL and value in T.ENV_SAFE_VALUES:
            continue
        return _deny("E", name, name, _text("E", name=name))
    return None


# -- the verdict -----------------------------------------------------------------------------------------------------


def _git_present(parsed: P.Parsed) -> bool:
    for c in parsed.cmds:
        if c.head < len(c.words) and (P.git_call(c) is not None or c.name.removesuffix(".exe") in ("gh", "hub")):
            return True
    return False


_EXPANSION_VERB = re.compile(r"(?:^|[;&|(\s])\$\{?\w+\}?\s+(?:" + "|".join(sorted(T.GIT_BUILTINS, key=len, reverse=True)[:60]) + r")\b")


def verdict_relevant(command: str) -> bool:
    """Text only: does *command* have a git, gh or hub word, or an expansion followed by a git verb."""
    return P.has_git_word(command) or _EXPANSION_VERB.search(command) is not None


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
    import _git_target_rows as R  # noqa: PLC0415

    parsed = P.parse(command, cwd)
    triggers = R.c_triggers(parsed)
    if not _git_present(parsed) and not triggers:
        return None
    if resolver is None:
        total = budget_s if budget_s is not None else (windows_budget() if os.name == "nt" else TOTAL_BUDGET_S)
        resolver = GitResolver([os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd], Budget(total))
    ctx = Ctx(command, cwd, parsed, resolver)
    for row in (_row_b1, _row_a, _row_g, _row_w, _row_e, R.row_b, lambda c: R.row_c(c, triggers)):
        v = row(ctx)
        if v is not None:
            return v
    return None
