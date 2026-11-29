# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rows B2 to B7 (shared-state writes) and C (hidden commands) of the ``target`` mode (RDR-260 Decision 1).

B rows deny from any checkout of the session repository: shared config, other worktrees, a branch checked out in
another worktree, ``refs/stash``, notes and replace refs, submodule and LFS storage. Row C reads what the other rows
cannot: a command inside a string, a pipe, a heredoc, an expansion in the command word, an unrecognised wrapper, an
interpreter's inline program, git's own command-running forms and ssh to this machine. Each hidden command denies when
the command's own target set includes the primary, or when its text names the primary in any spelling the hook can
derive. Stdlib only.
"""
from __future__ import annotations

import os
import re
import socket
from typing import NamedTuple

import _git_target as G
import _git_target_parse as P
import _git_target_tables as T

def _b(row: str, t: "G.Target", what: str) -> "G.Verdict":
    why = {
        "B2": "it writes the common git config every checkout reads",
        "B3": "it changes the worktree list other checkouts rely on",
        "B4": "that branch is checked out in another worktree",
        "B5": "refs/stash and the object store are one for every worktree",
        "B6": "it writes refs every checkout shares",
        "B7": "it writes shared submodule or LFS storage",
    }[row]
    return G._deny(row, t.label, what, G._text("B", what=what, why=why))


def _positionals(args: list[str], valued: frozenset[str] = frozenset()) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            out.extend(args[i:])
            break
        if a.startswith("-") and a != "-":
            if a in valued:
                i += 1
            continue
        out.append(a)
    return out


def _flag(args: list[str], *names: str) -> bool:
    return any(a.split("=", 1)[0] in names for a in args if a.startswith("-"))


def _short(args: list[str], letters: str) -> bool:
    return any(a.startswith("-") and not a.startswith("--") and any(c in a[1:] for c in letters) for a in args)


def _elsewhere_names(ctx: "G.Ctx", t: "G.Target", names: list[str]) -> "str | None":
    """The first of *names* that is checked out in a worktree other than the target's own."""
    if t.directory is None:
        return None
    mine = os.path.normcase(os.path.realpath(ctx.res.top_of(t.directory)))
    held = ctx.res.checked_out(t.directory)
    for n in names:
        key = n.removeprefix("refs/heads/").lstrip("+")
        for path in held.get(key, []):
            if os.path.normcase(os.path.realpath(path)) != mine:
                return key
    return None


def _b_cmd(ctx: "G.Ctx", cmd: P.Cmd, call: P.GitCall, t: "G.Target") -> "G.Verdict | None":
    verb, args = call.verb or "", call.args
    d = t.directory
    sub = next((a for a in args if not a.startswith("-")), "")
    pos = _positionals(args)
    if verb == "config" and G._config_is_write(args):
        if _flag(args, "--worktree") and d is not None and ctx.res.worktree_config_on(d):
            return None
        return _b("B2", t, "git config write")
    if verb == "remote" and args[:1] and args[0] in T.REMOTE_WRITES:
        return _b("B2", t, "git remote " + args[0])
    if verb == "sparse-checkout" and sub in T.SPARSE_WRITES and (d is None or not ctx.res.worktree_config_on(d)):
        return _b("B2", t, "git sparse-checkout " + sub)
    if verb == "branch" and (_flag(args, "--unset-upstream", "--set-upstream-to") or _short(args, "u")):
        own = ctx.res.current_branch(d) if d else ""
        named = _positionals(args, frozenset({"-u", "--set-upstream-to"}))
        if any(n != own for n in named):
            return _b("B2", t, "setting the upstream of a branch that is not the worktree's own")
    if verb == "push" and (_flag(args, "--set-upstream") or _short(args, "u")):
        own = ctx.res.current_branch(d) if d else ""
        refs = pos[1:]
        if any(r.lstrip("+").split(":", 1)[0] not in ("HEAD", own) for r in refs):
            return _b("B2", t, "pushing with -u from a branch that is not the worktree's own")
    if verb == "worktree" and args[:1] and args[0] in T.WORKTREE_B3:
        return _b("B3", t, "git worktree " + args[0])
    if verb == "worktree" and args[:1] == ["add"] and (_flag(args, "-f", "--force") or _short(args, "fB")):
        return _b("B4", t, "git worktree add with -B or -f")
    if verb == "branch" and (_short(args, "dDmMf") or _flag(args, "--delete", "--move", "--force")):
        forcing = (_short(args, "f") or _flag(args, "--force")) and not (_short(args, "dDmM") or _flag(args, "--delete", "--move"))
        names = pos[:1] if forcing else pos
        hit = _elsewhere_names(ctx, t, names)
        if hit:
            return _b("B4", t, "git branch on " + hit)
    if verb in ("checkout", "switch"):
        flag = "-B" if verb == "checkout" else "-C"
        for i, a in enumerate(args):
            if a == flag and i + 1 < len(args):
                name = args[i + 1]
            elif a.startswith(flag) and len(a) > 2 and not a.startswith("--"):
                name = a[2:]
            elif verb == "switch" and a.startswith("--force-c") and "--force-create".startswith(a.split("=", 1)[0]):
                # the long form of -C, and git's unique abbreviations of it (--force-c, --force-cr, ...)
                if "=" in a:
                    name = a.split("=", 1)[1]
                elif i + 1 < len(args):
                    name = args[i + 1]
                else:
                    continue
            else:
                continue
            hit = _elsewhere_names(ctx, t, [name])
            if hit:
                return _b("B4", t, "git " + verb + " " + flag + " " + hit)
    if verb == "update-ref":
        if _flag(args, "--stdin"):
            return _b("B6", t, "git update-ref --stdin")
        if pos and pos[0].startswith("refs/heads/") and not _flag(args, "-d", "--delete"):
            hit = _elsewhere_names(ctx, t, [pos[0]])
            if hit:
                return _b("B4", t, "git update-ref of " + hit)
    refspecs: list[str] = []
    if verb == "push" and pos[:1] == ["."]:
        refspecs = pos[1:]
    elif verb == "fetch":
        refspecs = [a for a in pos[1:] if ":" in a]
    for r in refspecs:
        if ":" in r:
            hit = _elsewhere_names(ctx, t, [r.split(":", 1)[1]])
            if hit:
                return _b("B4", t, "a refspec onto " + hit)
    if verb == "stash" and sub in T.STASH_B5:
        return _b("B5", t, "git stash " + sub)
    if verb in ("gc", "prune") or (verb == "repack" and _short(args, "d")) or (verb == "maintenance" and sub in T.MAINTENANCE_B5):
        return _b("B5", t, "git " + verb + (" " + sub if verb == "maintenance" else ""))
    if verb == "notes" and sub in T.NOTES_B6:
        return _b("B6", t, "git notes " + sub)
    if verb == "replace" and not _flag(args, "-l", "--list", "--format"):
        return _b("B6", t, "git replace")
    if verb == "symbolic-ref" and ((len(pos) >= 2) or _flag(args, "-d", "--delete")):
        return _b("B6", t, "git symbolic-ref write")
    if verb == "submodule" and sub in T.SUBMODULE_B7:
        return _b("B7", t, "git submodule " + sub)
    if verb == "lfs" and sub in T.LFS_B7:
        return _b("B7", t, "git lfs " + sub)
    return None


def row_b(ctx: "G.Ctx") -> "G.Verdict | None":
    for cmd, call in ctx.git_cmds:
        for t in G.targets_of(ctx, cmd, call):
            if not G._in_session(t):
                continue
            if call.hidden_verb:
                return G._deny("FAIL", t.label, "an expansion in the git verb", G._text("FAIL", step="the git verb is an expansion"))
            if call.verb is None:
                continue
            v = _b_cmd(ctx, cmd, call, t)
            if v is not None:
                return v
    return None


# -- row C ------------------------------------------------------------------------------------------------------------


class Trigger(NamedTuple):
    cmd: P.Cmd
    kind: str
    text: str
    needs_path: bool  # denies only when the text names the primary, whatever the outer target


_PY = re.compile(r"^python[\d.]*$")
_INLINE_FLAGS = {"python": ("-c",), "node": ("-e", "--eval", "-p", "--print"), "perl": ("-e", "-E"), "ruby": ("-e",)}
_SSH_VALUED = frozenset("-p -i -l -o -F -J -b -c -D -E -e -I -L -m -O -Q -R -S -W -w".split())


def _hidden(text: str, whole: str) -> bool:
    return P.has_git_word_hidden(text) or (P.has_expansion(text) and P.has_git_word(whole))


_EXP = "a command word that is an expansion"
_EXP_OPT = "an expansion head with git options"
_OPTION_WORDS = frozenset({"-C", "--git-dir", "--work-tree"})
_STDIN_WORDS = frozenset({"-", "/dev/stdin"})


def _c_cmd(cmd: P.Cmd, whole: str, call: "P.GitCall | None", bodies: str = "") -> list[Trigger]:
    out: list[Trigger] = []
    name = cmd.name.removesuffix(".exe")
    args = cmd.args
    if name == "busybox" and args and os.path.basename(args[0]).lower() in (T.SHELLS | {"xargs", "find", "eval", "source", "."}):
        name, args = os.path.basename(args[0]).lower(), args[1:]  # `busybox sh` is sh
    if cmd.env_split is not None and _hidden(cmd.env_split, whole):
        out.append(Trigger(cmd, "env -S", cmd.env_split, False))
    if cmd.head >= len(cmd.words):
        return out
    head = cmd.words[cmd.head]
    if call is not None or name in ("gh", "hub"):
        if call is not None:
            out.extend(_git_exec(cmd, call))
        return out
    if P.has_expansion(head):
        # Every argument, not the first: `$G -C <primary> commit` names its verb after the options. The text read for the
        # primary's path is the whole simple command.
        # The text read for the primary's path has the values the command knows put in (`G='git -C /p'; $G commit`).
        text = " ".join((P.expand(w, cmd.known) or w) for w in cmd.words)
        if P.has_git_word(whole) or any(a in T.GIT_BUILTINS for a in args) or any(head.lower().startswith(p) for p in {"git", "gh", "hub"}):
            out.append(Trigger(cmd, _EXP, text, False))
        elif any(a in _OPTION_WORDS or a.startswith(("--git-dir=", "--work-tree=")) for a in args):
            out.append(Trigger(cmd, _EXP_OPT, text, False))
        return out
    # What a shell or interpreter reads from standard input: its own heredocs, every heredoc and here-string body of the
    # command when it is fed (a pipe, a process substitution, /dev/stdin), and the words of the command when a pipe feeds it.
    subst_arg = any(a.startswith(P.SUBST) for a in args)
    fed = cmd.piped_in or bool(cmd.heredocs or cmd.here_strings) or subst_arg or any(a in _STDIN_WORDS for a in args)
    stdin_text = "\n".join(cmd.heredocs + cmd.here_strings + cmd.pipe_feed + ([bodies] if fed and bodies else [])) + (
        ("\n" + whole) if (cmd.piped_in or subst_arg) else "")
    if name in T.SHELLS:
        dash_c = next((i for i, a in enumerate(args) if a.startswith("-") and not a.startswith("--") and "c" in a[1:]), None)
        if dash_c is not None:
            text = args[dash_c + 1] if dash_c + 1 < len(args) else ""
            if _hidden(text, whole):
                out.append(Trigger(cmd, name + " -c", text, False))
        elif not [a for a in args if not a.startswith("-") and a not in _STDIN_WORDS and not a.startswith(P.SUBST)] and stdin_text and _hidden(stdin_text, whole):
            out.append(Trigger(cmd, name + " fed text", stdin_text, False))
        return out
    if name in ("eval", "trap"):
        text = " ".join(args[:1] if name == "trap" else args)
        if _hidden(text, whole):
            out.append(Trigger(cmd, name, text, False))
        return out
    if name in ("source", "."):
        if args and (P.has_expansion(args[0]) or args[0] in _STDIN_WORDS) and (P.has_git_word(whole) or _hidden(stdin_text, whole)):
            out.append(Trigger(cmd, "source of a computed path or standard input", stdin_text or args[0], False))
        return out
    key = "python" if _PY.match(name) else name
    if key in _INLINE_FLAGS:
        flag_i = next((i for i, a in enumerate(args) if a in _INLINE_FLAGS[key]), None)
        if flag_i is not None:
            text = args[flag_i + 1] if flag_i + 1 < len(args) else ""
            if _hidden(text, whole):
                out.append(Trigger(cmd, name + " inline program", text, False))
        elif (cmd.heredocs or cmd.here_strings or cmd.piped_in) and (not args or args == ["-"]) and _hidden(stdin_text, whole):
            out.append(Trigger(cmd, name + " fed program", stdin_text, False))
        return out
    if name == "ssh":
        host = ""
        j = 0
        while j < len(args):
            a = args[j]
            j += 1
            if a.startswith("-"):
                if a in _SSH_VALUED:
                    j += 1
                continue
            host = a.rsplit("@", 1)[-1]
            break
        if _loopback(host):
            remote = " ".join(args[j:])
            if P.has_git_word(remote):
                out.append(Trigger(cmd, "ssh to this machine", remote, True))
        return out
    if name in ("xargs", "parallel"):
        run = _after_options(args, _XARGS_VALUED if name == "xargs" else _PARALLEL_VALUED)
        if _runs_git(run):
            out.append(Trigger(cmd, name, " ".join(args), False))
        elif run and os.path.basename(run[0]).lower() in T.SHELLS and cmd.piped_in and bodies and _hidden(bodies, whole):
            out.append(Trigger(cmd, name + " " + run[0] + " fed by a pipe", bodies, False))  # `... | xargs sh -c '{}'`, the lines come from a heredoc
        return out
    if name in ("watch", "script", "su", "flock"):
        text = " ".join(args)
        if any(P.has_git_word_hidden(a) for a in args):
            out.append(Trigger(cmd, name, text, False))
        return out
    if name == "find":
        for i, a in enumerate(args):
            if a in ("-exec", "-execdir", "-ok", "-okdir"):
                run = args[i + 1:]
                end = next((j for j, w in enumerate(run) if w in (";", "\\;", "+")), len(run))
                if _runs_git(run[:end]):
                    out.append(Trigger(cmd, "find " + a, " ".join(run[:end]), False))
                    break
        return out
    if name in T.READERS or name in ("env", "cd", "export", "exit", "return", "unset", "set", "local", "declare", "readonly", "true", "false", ":"):
        return out
    for i, a in enumerate(args[:-1]):
        if P.is_git_word(a):
            nxt = args[i + 1]
            gh = os.path.basename(a.replace("\\", "/")).lower().removesuffix(".exe")
            verbs = T.GH_SUBCOMMANDS if gh == "gh" else (T.GIT_BUILTINS | T.HUB_VERBS if gh == "hub" else T.GIT_BUILTINS)
            if nxt in verbs or (gh != "gh" and nxt in T.GIT_GLOBAL_OPTIONS):
                out.append(Trigger(cmd, "an unrecognised wrapper (" + name + ")", " ".join(args), False))
                break
    return out


_XARGS_VALUED = frozenset({"-I", "-n", "-P", "-L", "-s", "-d", "-a", "-E", "-R", "-S", "-l", "--max-args", "--max-procs", "--delimiter", "--arg-file", "--replace", "--max-lines", "--max-chars"})
_PARALLEL_VALUED = frozenset({"-j", "-n", "-N", "-L", "-I", "-a", "--jobs", "--max-args", "--arg-file", "--delimiter", "-d"})


def _after_options(args: list[str], valued: frozenset[str]) -> list[str]:
    """The command a runner (xargs, parallel) runs: *args* after the runner's own options, up to ``:::`` for parallel."""
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if not a.startswith("-") or a == "-":
            break
        i += 2 if a in valued else 1
    run = args[i:]
    stop = next((j for j, w in enumerate(run) if w in (":::", "::::")), len(run))
    return run[:stop]


def _runs_git(words: list[str]) -> bool:
    """Does the command *words* (a runner's command) run git: its command word is git, a quoted string that names it, a
    wrapper around it, or a shell or ``eval`` given text that holds it."""
    i = 0
    while i < len(words):
        w = words[i]
        base = os.path.basename(w.replace("\\", "/")).lower()
        if base in T.WRAPPERS:
            i += 1
            while i < len(words) and (words[i].startswith("-") or "=" in words[i]):
                i += 1
            continue
        if P.is_git_word(w) or P.has_git_word_hidden(w) and " " in w:
            return True
        if base in T.SHELLS or base in ("eval", "source", "."):
            return any(P.has_git_word_hidden(x) for x in words[i + 1:])
        return P.has_git_word_hidden(w)
    return False


def _loopback(host: str) -> bool:
    h = host.lower().strip("[]")
    if h in T.LOOPBACK_HOSTS or h.startswith("127."):
        return True
    try:
        mine = socket.gethostname().lower()
    except OSError:
        return False
    return bool(mine) and h in (mine, mine + ".local", mine.split(".")[0], mine.split(".")[0] + ".local")


def _git_exec(cmd: P.Cmd, call: P.GitCall) -> list[Trigger]:
    """Git's own command-running forms: a command passed as an argument to an ordinary verb."""
    out: list[Trigger] = []
    verb, args = call.verb or "", call.args
    for i, a in enumerate(args):
        name = a.split("=", 1)[0]
        if verb in T.EXEC_VERBS and name in T.EXEC_VERBS[verb]:
            out.append(Trigger(cmd, "git " + verb + " " + name, a.split("=", 1)[1] if "=" in a else (args[i + 1] if i + 1 < len(args) else ""), True))
        if name in T.EXEC_LONG:
            out.append(Trigger(cmd, "git " + name, a.split("=", 1)[1] if "=" in a else (args[i + 1] if i + 1 < len(args) else ""), True))
        if verb == "grep" and (a.startswith("-O") or name == "--open-files-in-pager"):
            out.append(Trigger(cmd, "git grep -O", a[2:] if a.startswith("-O") and len(a) > 2 else a.split("=", 1)[-1], True))
    if verb == "bisect" and args[:1] == ["run"]:
        out.append(Trigger(cmd, "git bisect run", " ".join(args[1:]), True))
    if verb == "submodule" and args[:1] == ["foreach"]:
        out.append(Trigger(cmd, "git submodule foreach", " ".join(args[1:]), True))
    for pair in call.c_pairs:
        key = pair.split("=", 1)[0].lower()
        if any(key.startswith(k) for k in T.EXEC_C_KEYS):
            out.append(Trigger(cmd, "git -c " + key, pair, True))
    return out


def c_triggers(parsed: P.Parsed) -> list[Trigger]:
    whole = " ".join(" ".join(c.words) for c in parsed.cmds)
    bodies = "\n".join(parsed.all_bodies)
    out: list[Trigger] = []
    for cmd in parsed.cmds:
        out.extend(_c_cmd(cmd, whole, P.git_call(cmd), bodies))
    return out


def primary_spellings(ctx: "G.Ctx") -> list[str]:
    prim = ctx.res.primary
    if not prim:
        return []
    spellings = {prim, os.path.realpath(prim)}
    home = os.path.expanduser("~")
    for s in list(spellings):
        if home != "~" and s.startswith(home + os.sep):
            spellings.add("~/" + s[len(home) + 1:])
        m = re.match(r"^([A-Za-z]):[\\/](.*)$", s)
        if m:
            spellings.add("/" + m.group(1).lower() + "/" + m.group(2).replace("\\", "/"))
    out: list[str] = []
    for s in spellings:
        out.append(s.replace("\\", "/"))
    return out


def names_primary(ctx: "G.Ctx", text: str) -> bool:
    if "CLAUDE_PROJECT_DIR" in text:
        return True
    norm = text.replace("\\", "/")
    fold = os.name == "nt"
    for s in primary_spellings(ctx):
        a, b = (norm.lower(), s.lower()) if fold else (norm, s)
        # a path, not the front of a longer name (`.../git/nexus-wt/x` is not `.../git/nexus`)
        if b and re.search(re.escape(b) + r"(?![\w.\-])", a):
            return True
    return False


_HOME_USE_RE = re.compile(r"(?:^|[;&|(\s])cd\s*(?:$|[;&|)]|~)|(?<![\w.])~(?:/|\s|$)|\$\{?HOME\b")


def _uses_home(text: str) -> bool:
    return _HOME_USE_RE.search(text) is not None


def row_c(ctx: "G.Ctx", triggers: list[Trigger]) -> "G.Verdict | None":
    if not ctx.session:
        return None
    for tr in triggers:
        outer = [t for t in G.targets_of(ctx, tr.cmd, None) if t.cls == "primary"]
        if tr.kind in (_EXP, _EXP_OPT):
            # The rest of an expansion-headed command read as git's own: its -C, --git-dir and --work-tree are classified.
            call = P._split_git(tr.cmd.args)
            if call.dash_c or call.git_dirs or call.work_trees:
                named = [t for t in G.targets_of(ctx, tr.cmd, call) if t.cls == "primary"]
                if named:
                    return G._deny("C", named[0].label, tr.kind, G._text("C", what=tr.kind, target=named[0].label))
            if tr.kind == _EXP_OPT and not names_primary(ctx, tr.text):
                continue
        if ctx.parsed.home_reassigned and _uses_home(tr.text) and not tr.needs_path:
            # HOME is assigned somewhere in the command, so a bare `cd`, `~` or `$HOME` in hidden text may reach the primary.
            return G._deny("C", ctx.res.primary or "", tr.kind, G._text("C", what=tr.kind, target=ctx.res.primary))
        if tr.needs_path:
            # An expansion in the hidden text (`ssh localhost "cd $PWD && git commit"`) may spell the primary: read as naming it.
            if names_primary(ctx, tr.text) or (P.has_expansion(tr.text) and P.has_git_word(tr.text)):
                return G._deny("C", ctx.res.primary or "", tr.kind, G._text("C", what=tr.kind, target=ctx.res.primary))
            continue
        if outer:
            return G._deny("C", outer[0].label, tr.kind, G._text("C", what=tr.kind, target=outer[0].label))
        if names_primary(ctx, tr.text):
            return G._deny("C", ctx.res.primary or "", tr.kind, G._text("C", what=tr.kind, target=ctx.res.primary))
    return None
