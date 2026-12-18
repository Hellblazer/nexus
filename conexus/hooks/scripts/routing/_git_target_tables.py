# SPDX-License-Identifier: AGPL-3.0-or-later
"""The closed tables of the ``target`` mode of the subagent git guard (RDR-260, row A only).

Data and the one matcher over it, nothing else: git's built-in command names, the read-only allowlist of row A (closed per
verb and per flag) and the word sets the parser reads. ``tests/test_git_target_unit.py`` prints every table, and
``tests/test_git_target_rule.py`` holds the case table to them.

The read-only allowlist starts from the read forms of RDR-260 and the replay of the denied commands the process audit
sampled (RDR-260 Investigation 2). A flag must match exactly: git accepts an unambiguous abbreviation (``--ext-d`` for
``--ext-diff``), the table does not, so an abbreviation denies when the target is the primary. Stdlib only.
"""
from __future__ import annotations

import re

from typing import NamedTuple

#: The git release the built-in command list below was taken from (``git --list-cmds=builtins,main``). A test compares
#: it with the installed git and fails only when the installed git knows a command this list lacks, on a git no newer
#: than this one.
PINNED_GIT = "2.53.0"

GIT_BUILTINS: frozenset[str] = frozenset("""
add am annotate apply archimport archive backfill bisect blame branch bugreport bundle cat-file check-attr
check-ignore check-mailmap check-ref-format checkout checkout--worker checkout-index cherry cherry-pick clean
clone column commit commit-graph commit-tree config count-objects credential credential-cache
credential-cache--daemon credential-netrc credential-osxkeychain credential-store cvsexportcommit cvsimport
cvsserver daemon describe diagnose diff diff-files diff-index diff-pairs diff-tree difftool difftool--helper
fast-export fast-import fetch fetch-pack filter-branch fmt-merge-msg for-each-ref for-each-repo format-patch fsck
fsck-objects fsmonitor--daemon gc get-tar-commit-id grep hash-object help hook http-backend http-fetch http-push
imap-send index-pack init init-db instaweb interpret-trailers jump last-modified log ls-files ls-remote ls-tree
mailinfo mailsplit maintenance merge merge-base merge-file merge-index merge-octopus merge-one-file merge-ours
merge-recursive merge-recursive-ours merge-recursive-theirs merge-resolve merge-subtree merge-tree mergetool mktag
mktree multi-pack-index mv name-rev notes p4 pack-objects pack-redundant pack-refs patch-id pickaxe prune
prune-packed pull push quiltimport range-diff read-tree rebase receive-pack reflog refs remote remote-ext remote-fd
remote-ftp remote-ftps remote-http remote-https repack replace replay repo request-pull rerere reset restore
rev-list rev-parse revert rm send-email send-pack sh-i18n--envsubst shell shortlog show show-branch show-index
show-ref sparse-checkout stage stash status stripspace submodule submodule--helper subtree switch symbolic-ref tag
unpack-file unpack-objects update-index update-ref update-server-info upload-archive upload-archive--writer
upload-pack var verify-commit verify-pack verify-tag version web--browse whatchanged worktree write-tree
""".split())

#: git's documented global options, for the unrecognised-wrapper trigger.
GIT_GLOBAL_OPTIONS: frozenset[str] = frozenset("""
-C -c -p -P --git-dir --work-tree --namespace --exec-path --super-prefix --config-env --paginate --no-pager --bare
--no-replace-objects --literal-pathspecs --glob-pathspecs --noglob-pathspecs --icase-pathspecs --no-optional-locks
--no-advice --html-path --man-path --info-path --version --help -h -v
""".split())

#: Wrappers the seatbelt skips; the command after them is the one that runs.
WRAPPERS: frozenset[str] = frozenset({"env", "command", "exec", "nohup", "sudo", "nice", "timeout", "time", "builtin"})

#: Options of those wrappers that take a value, on top of the seatbelt's own list (``_user_git_seatbelt._WRAPPER_VALUE_FLAGS``): the
#: value is the next word (or the rest of a short cluster), not the command.
WRAPPER_VALUED_EXTRA: dict[str, frozenset[str]] = {
    "exec": frozenset({"-a"}),
    "time": frozenset({"-f", "-o", "--format", "--output"}),
    "env": frozenset({"-a", "-P", "--argv0"}),
    "sudo": frozenset({"-a", "--user", "--group", "--host", "--prompt", "--chdir", "--role", "--type", "--other-user", "--chroot", "--close-from",
                       "--command-timeout", "--login-class"}),
}

# ---------------------------------------------------------------------------------------------------------------------
# Row A: the read-only allowlist
# ---------------------------------------------------------------------------------------------------------------------


class Spec(NamedTuple):
    """The flags one verb may carry. ``long`` holds every accepted long name (``valued`` is a subset: they take the next
    word when written without ``=``); ``short`` the flag-only letters of a cluster, ``shortv`` the letters that take a
    value (glued or the next word); ``digits`` allows ``-5``."""

    long: frozenset[str]
    valued: frozenset[str]
    short: str
    shortv: str
    digits: bool


def _spec(long: str = "", valued: str = "", short: str = "", shortv: str = "", digits: bool = False) -> Spec:
    v = frozenset(valued.split())
    return Spec(frozenset(long.split()) | v, v, short, shortv, digits)


def _merge(*specs: Spec) -> Spec:
    return Spec(
        frozenset().union(*(s.long for s in specs)), frozenset().union(*(s.valued for s in specs)),
        "".join(sorted(set("".join(s.short for s in specs)))), "".join(sorted(set("".join(s.shortv for s in specs)))),
        any(s.digits for s in specs),
    )


_DIFF = _spec(
    long="""stat shortstat numstat name-only name-status summary patch no-patch raw patch-with-stat patch-with-raw check
    minimal patience histogram no-color color-words color no-renames find-renames find-copies find-copies-harder
    full-index binary no-abbrev cached staged merge-base exit-code quiet ignore-space-change ignore-all-space
    ignore-space-at-eol ignore-blank-lines ignore-cr-at-eol function-context no-prefix relative text
    irreversible-delete ita-invisible-in-index no-ext-diff no-textconv compact-summary dirstat cumulative
    pickaxe-all pickaxe-regex no-color-moved no-index-stat shortstat default-prefix no-relative skip-to rotate-to
    no-rename-empty rename-empty ws-error-highlight no-stat no-index""",
    valued="""diff-filter unified abbrev word-diff word-diff-regex src-prefix dst-prefix line-prefix ignore-submodules
    submodule inter-hunk-context anchored diff-algorithm find-object color-moved color-moved-ws stat-width stat-name-width
    stat-count stat-graph-width break-rewrites detect-renames diff-merges""",
    short="pwbaszRu", shortv="UMCBSGl",
)
_LOG = _merge(
    _DIFF,
    _spec(
        long="""oneline graph decorate no-decorate all branches tags remotes first-parent merges no-merges reverse follow
        all-match invert-grep regexp-ignore-case extended-regexp fixed-strings perl-regexp basic-regexp abbrev-commit
        no-abbrev-commit parents children left-right cherry-pick cherry-mark cherry ancestry-path simplify-by-decoration
        simplify-merges full-history sparse boundary topo-order date-order author-date-order walk-reflogs source
        show-signature no-notes show-linear-break merge not stdin use-mailmap no-mailmap log-size show-pulls count
        cc remerge-diff dd expand-tabs no-expand-tabs no-walk unsorted-input no-min-parents no-max-parents
        do-walk grep-reflog show-notes-by-default""",
        valued="""max-count skip since until after before author committer grep pretty format date notes decorate-refs
        decorate-refs-exclude glob exclude encoding min-parents max-parents show-notes since-as-filter""",
        short="cmtgiFE", shortv="nL", digits=True,
    ),
)
_SHOW = _merge(_LOG, _spec(long="quiet"))

_READ: dict[str, Spec] = {
    "diff": _merge(_DIFF, _spec(shortv="")),
    "log": _LOG,
    "show": _SHOW,
    "whatchanged": _LOG,
    "status": _spec(
        long="""short branch porcelain long verbose ignored renames no-renames column no-column ahead-behind
        no-ahead-behind show-stash no-show-stash""",
        valued="untracked-files ignore-submodules find-renames", short="sbvuz", shortv="",
    ),
    "blame": _spec(
        long="""porcelain line-porcelain incremental show-email show-name show-number root reverse minimal first-parent
        color-lines color-by-age progress no-progress""",
        valued="date since abbrev contents ignore-rev ignore-revs-file diff-algorithm", short="ewstplbf",
        shortv="LMCS",
    ),
    "grep": _spec(
        long="""cached untracked exclude-standard no-exclude-standard recurse-submodules count files-with-matches
        files-without-match line-number ignore-case invert-match word-regexp extended-regexp fixed-strings perl-regexp
        basic-regexp full-name heading break null and or not all-match quiet show-function function-context only-matching
        text no-color color column no-recursive recursive name-only no-line-number threads-never""",
        valued="max-depth context after-context before-context max-count threads regexp file", short="ivwEFPGnclLhHIoqrzapWa",
        shortv="eACBfm", digits=True,
    ),
    "rev-parse": _spec(
        long="""git-dir show-toplevel abbrev-ref short verify quiet show-prefix show-cdup is-inside-work-tree
        is-bare-repository git-common-dir absolute-git-dir symbolic symbolic-full-name all branches tags remotes sq
        revs-only no-revs flags no-flags end-of-options is-inside-git-dir show-superproject-working-tree local-env-vars
        resolve-git-dir show-object-format is-shallow-repository git-path sq-quote""",
        valued="path-format default git-path prefix since until after before disambiguate", short="q",
    ),
    "rev-list": _spec(
        long="""count all branches tags remotes first-parent merges no-merges reverse parents left-right ancestry-path
        topo-order date-order abbrev-commit objects no-walk boundary cherry-pick cherry-mark cherry not stdin
        author-date-order oneline children full-history simplify-by-decoration walk-reflogs""",
        valued="max-count skip since until after before author committer grep abbrev min-parents max-parents format",
        short="", shortv="n", digits=True,
    ),
    "ls-files": _spec(
        long="""cached deleted modified others ignored stage unmerged killed exclude-standard full-name error-unmatch eol
        deduplicate recurse-submodules directory no-empty-directory debug sparse""",
        valued="abbrev exclude exclude-from exclude-per-directory with-tree format", short="cdmoiskuvftz", shortv="xX",
    ),
    "ls-tree": _spec(
        long="name-only name-status full-name full-tree long object-only", valued="abbrev format", short="drtlz",
    ),
    "cat-file": _spec(
        long="""batch batch-check batch-command buffer allow-unknown-type follow-symlinks unordered mailmap use-mailmap
        batch-all-objects""",
        valued="", short="tsepz",
    ),
    "merge-base": _spec(long="all octopus independent is-ancestor fork-point", short="a"),
    "describe": _spec(
        long="""tags all long always exact-match contains dirty broken first-parent debug""",
        valued="abbrev candidates match exclude dirty broken", short="",
    ),
    "shortlog": _spec(
        long="numbered summary email no-merges", valued="group committer format since until before after", short="nsewc",
    ),
    "name-rev": _spec(
        long="name-only tags all annotate-stdin no-undefined always stdin", valued="refs exclude", short="",
    ),
    "for-each-ref": _spec(
        long="shell perl python tcl ignore-case omit-empty stdin",
        valued="format sort count points-at merged no-merged contains no-contains color exclude include-root-refs",
    ),
    "show-ref": _spec(
        long="head heads tags verify quiet hash dereference exists exclude-existing", valued="abbrev", short="dsq",
    ),
    "check-ignore": _spec(long="verbose non-matching quiet stdin no-index", short="vnqz"),
    "stash": _merge(_LOG, _spec()),
    "version": _spec(long="build-options"),
    "archive": _spec(long="worktree-attributes list verbose", valued="format prefix add-file add-virtual-file mtime", short="lv0123456789", digits=True),
    "cherry": _spec(long="verbose abbrev", short="v"),
    "ls-remote": _spec(long="heads tags refs quiet symref get-url", valued="sort", short="qht"),
    # nexus-h0krx.5: verbs that write nothing to the repository they run in. diff-tree and range-diff read commits and print, patch-id
    # reads stdin. hash-object takes -w since nexus-h0krx.19 (Sam, 2026-12-16): it writes one unreferenced loose object, no ref, no tree
    # contents and no HEAD.
    "range-diff": _merge(_DIFF, _spec(long="no-dual-color left-only right-only notes no-notes", valued="creation-factor")),
    "diff-tree": _merge(_LOG, _spec(long="root no-commit-id stdin recursive", short="r")),
    "hash-object": _spec(long="stdin stdin-paths no-filters literally", valued="path", short="w", shortv="t"),
    "patch-id": _spec(long="stable unstable verbatim"),
    "describe-dummy": _spec(),
}
_WORKTREE_LIST = _spec(long="porcelain verbose", valued="expire", short="vz")
_BRANCH_LIST = _spec(
    long="""list all remotes verbose show-current ignore-case no-color color no-column column abbrev no-abbrev
    omit-empty""",
    valued="contains no-contains merged no-merged points-at sort format abbrev", short="larvi", shortv="",
)
_TAG_LIST = _spec(
    long="list ignore-case no-column column omit-empty", valued="contains no-contains merged no-merged points-at sort format",
    short="li", shortv="n",
)
_FETCH_OK = _spec(long="quiet verbose all dry-run no-tags no-recurse-submodules", short="qvn")
_WORKTREE_ADD = _spec(long="detach quiet checkout no-checkout guess-remote no-guess-remote track no-track", short="q", shortv="b")
_CONFIG_READ = _spec(
    long="""get get-all get-regexp list show-origin show-scope name-only null bool int bool-or-int path includes
    no-includes local global system worktree fixed-value""",
    valued="type default file blob", short="lzt", shortv="f",
)
_REMOTE_READ = _spec(long="verbose push all", short="vn")
# Verbs that read when their flags say so and write otherwise; read_only_ok holds the condition.
_APPLY = _spec(
    long="""check stat numstat summary reverse index cached verbose quiet recount ignore-space-change ignore-whitespace unidiff-zero
    no-add binary allow-empty inaccurate-eof""",
    valued="whitespace directory exclude include", short="Rvq", shortv="pC",
)
_MERGE_FILE = _spec(long="stdout quiet diff3 zdiff3 ours theirs union", valued="marker-size diff-algorithm", short="pq", shortv="L")
_MERGE_TREE = _spec(long="trivial-merge")

#: Verbs the allowlist reads, for the case-table non-vacuity test (a verb listed here needs an allow case).
READ_VERBS: tuple[str, ...] = tuple(sorted(
    {v for v in _READ if v != "describe-dummy"}
    | {"branch", "tag", "worktree", "remote", "config", "fetch", "stash", "apply", "merge-file", "merge-tree", "reflog", "bundle"}
))

#: Flags that deny on the primary whatever the verb (they run a command or write a file).
EXEC_FLAGS: tuple[str, ...] = ("--output", "--open-files-in-pager", "--ext-diff", "--textconv")
#: ``-c`` keys that are benign for a read.
BENIGN_C_PREFIXES: tuple[str, ...] = ("color.", "advice.")
BENIGN_C_KEYS: frozenset[str] = frozenset({"core.quotepath", "log.decorate", "diff.noprefix"})
#: Environment variables that make git run a program, or read a config file the agent wrote (``core.fsmonitor``, ``core.pager``,
#: ``diff.external``, an alias, an ``ext::`` remote), when they are set for a git command aimed at the main checkout. Each is in git's
#: documentation (git(1), git-config(1), git-var(1)); ``tests/test_git_target_program_env.py`` runs the real git against every one,
#: and gives the reason for the one that runs no program (``GIT_CONFIG``, which makes ``git config`` read an agent file).
#: ``GIT_TRACE*`` and ``GIT_REDIRECT_*`` write a file at the path they are given and are placed like ``--output`` (``is_trace_env``).
#: Not here: ``PATH``, ``LD_PRELOAD``, ``LD_LIBRARY_PATH`` and ``DYLD_*``. Each needs a planted file (a ``git`` on a path, a library)
#: and gives nothing a script run from the primary does not already give. They are a known gap of the same class as hidden commands
#: (row C is not built), by Sam's ruling of 2026-12-16 (T2 ``nexus/sam-ruling-rdr260-path-ld-gap-2026-12-16``).
PROGRAM_ENV: frozenset[str] = frozenset({
    "PAGER", "EDITOR", "VISUAL", "GIT_PAGER", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_EXTERNAL_DIFF", "GIT_EXEC_PATH",
    "GIT_SSH", "GIT_SSH_COMMAND", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PROXY_COMMAND", "GIT_ALLOW_PROTOCOL",
    "HOME", "XDG_CONFIG_HOME",
    "GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
})
#: ``GIT_CONFIG_KEY_<n>`` and ``GIT_CONFIG_VALUE_<n>`` carry the pairs ``GIT_CONFIG_COUNT`` counts.
PROGRAM_ENV_PREFIXES: tuple[str, ...] = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
#: Names that are everyday words in a command (``$HOME``, ``git grep EDITOR``): the text scan reads them only where they are set.
COMMON_ENV: frozenset[str] = frozenset({"PAGER", "EDITOR", "VISUAL", "HOME", "XDG_CONFIG_HOME"})


def is_program_env(name: str) -> bool:
    """True when assigning *name* can make a git command run a program or read a config file the agent wrote."""
    up = name.upper()
    return up in PROGRAM_ENV or up.startswith(PROGRAM_ENV_PREFIXES)


def is_trace_env(name: str) -> bool:
    """``GIT_TRACE``, ``GIT_TRACE2*``, ``GIT_TRACE_*``, ``GIT_REDIRECT_STDERR`` and ``GIT_REDIRECT_STDOUT``: each names a file git writes."""
    up = name.upper()
    return up.startswith("GIT_TRACE") or up in ("GIT_REDIRECT_STDERR", "GIT_REDIRECT_STDOUT")


#: A trace value that names no file: a flag, a file descriptor, or a redirect to one.
TRACE_NO_FILE = frozenset({"", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "true", "false", "yes", "no", "on", "off", "2>&1", "1>&2"})
_DISTINCT_ENV = "|".join(sorted((n for n in PROGRAM_ENV if n not in COMMON_ENV), key=len, reverse=True))
#: A distinctive name anywhere in the text (quotes and backslashes already removed): set, exported, built by ``printf -v`` or ``read``.
ENV_NAME_RE = re.compile(r"(?:(?<![A-Za-z0-9_])|(?<=-S))(?:GIT_CONFIG_(?:KEY|VALUE)_\w*|" + _DISTINCT_ENV + r")(?![A-Za-z0-9_])", re.IGNORECASE)
_COMMON_ENV = "|".join(sorted(COMMON_ENV, key=len, reverse=True))
#: A common name where it is set: ``NAME=``, ``NAME+=``, ``${NAME:=``, or the operand of a command that sets names.
COMMON_ENV_RE = re.compile(
    r"(?:(?<![\w$])|(?<=-S))(?:" + _COMMON_ENV + r")(?:\+|:)?="
    r"|(?:^|[\s;&|(])(?:export|declare|typeset|readonly|local|read|mapfile|readarray|getopts|let|for|env|printf\s+-v)\s+(?:-\S+\s+)*(?:" + _COMMON_ENV + r")(?![A-Za-z0-9_])")


def env_name_in(text: str) -> "str | None":
    """The program-running name *text* holds anywhere a shell could set it, else None. *text* has its quotes and backslashes removed."""
    m = ENV_NAME_RE.search(text) or COMMON_ENV_RE.search(text)
    return None if m is None else re.sub(r"\s+", " ", m.group(0)).strip(" \t;&|(")[:30]


#: Global options that are safe to carry on a read; ``-C``, ``--git-dir`` and ``--work-tree`` are read as targets.
GLOBAL_OK: frozenset[str] = frozenset({
    "-C", "--git-dir", "--work-tree", "--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs",
    "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs", "--no-replace-objects", "--namespace",
    "--no-advice",
})
#: Global options that take a value as the next word.
GLOBAL_VALUED: frozenset[str] = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env", "--attr-source"})


def _walk_seen(spec: Spec, args: list[str]) -> tuple[bool, str, list[str], frozenset[str]]:
    """``(every flag is on *spec* exactly, the first flag that is not, the positionals, the flags that are flags)``. Words that do not
    start with ``-`` are positionals; a flag that takes a value takes the next word when written without ``=``, and that word is
    its value, never a flag; ``--`` ends the flags. The last item holds each flag as ``--name`` or ``-c``: the one place a verb's
    condition (``--check``, ``-p``, ``--list``) may be read from, never the raw words."""
    pos: list[str] = []
    seen: set[str] = set()
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            pos.extend(args[i:])
            break
        if not a.startswith("-") or a == "-":
            pos.append(a)
            continue
        if a.startswith("--"):
            name, eq, _val = a[2:].partition("=")
            if name not in spec.long:
                return False, a, pos, frozenset(seen)
            seen.add("--" + name)
            if name in spec.valued and not eq:
                i += 1
            continue
        cluster = a[1:]
        if spec.digits and cluster.isdigit():
            continue
        j = 0
        while j < len(cluster):
            ch = cluster[j]
            if ch in spec.shortv:
                seen.add("-" + ch)
                if j == len(cluster) - 1:
                    i += 1
                break
            if ch in spec.short or (spec.digits and ch.isdigit()):
                seen.add("-" + ch)
                j += 1
                continue
            return False, a, pos, frozenset(seen)
    return True, "", pos, frozenset(seen)


def _walk(spec: Spec, args: list[str]) -> tuple[bool, str, list[str]]:
    ok, why, pos, _seen = _walk_seen(spec, args)
    return ok, why, pos


def _flags_ok(spec: Spec, args: list[str]) -> tuple[bool, str]:
    ok, why, _pos = _walk(spec, args)
    return ok, why


def _positionals(args: list[str], spec: Spec) -> list[str]:
    return _walk(spec, args)[2]


#: Verbs whose read-only form depends on a flag or word being absent (``apply`` without ``--check``, ``reflog expire``): a
#: word the shell fills in at run time could be that flag or word, so each word is read as its literal value, and one that has none
#: (an unknown variable, a substitution, a glob, a brace) or splits into several denies.
STRICT_WORD_VERBS: frozenset[str] = frozenset({"apply", "merge-file", "merge-tree", "reflog", "bundle", "hash-object"})


#: Of those, the verbs whose words are all files or revisions: a name that holds a value only when the chain before it ran is its value
#: or nothing, and nothing leaves the verb without that operand. (``bundle`` and ``merge-file`` take their operands by place.)
MAYBE_UNSET_OK: frozenset[str] = frozenset({"apply", "hash-object", "merge-tree", "reflog"})


def stash_create_ok(args: list[str]) -> tuple[bool, str]:
    """``stash create [<message>]`` with the words after it: a message, and no word that starts with a dash. It builds a commit object for the
    dirty state and stores it nowhere: no ref (``refs/stash`` included), no tree contents, no HEAD. Like ``git status``, it may refresh the
    stat data of the index file under ``index.lock``. It takes no flags (git reads a dash-led word as part of the message); one denies."""
    if any(a.startswith("-") for a in args):
        return False, "stash create with a flag"
    return True, ""


def help_only(verb: str, args: list[str]) -> bool:
    """``git <builtin> -h`` and ``git <builtin> --help``, and nothing after them: git prints the usage, or runs ``git help``
    on the verb, before the command does anything (git.c). With a word after it, ``-h`` may be a flag of the verb."""
    return len(args) == 1 and args[0] in ("-h", "--help") and verb in GIT_BUILTINS


def _exec_prefix(flag: str) -> bool:
    """A long flag git reads as one of ``EXEC_FLAGS`` by its prefix (``--out``, ``--ext``, ``--textc``): parse-options takes a unique
    prefix of a long name. ``--text`` is a flag of its own and stays."""
    name = flag[2:] if flag.startswith("--") else ""
    return len(name) >= 3 and name != "text" and any(f[2:].startswith(name) for f in EXEC_FLAGS)


def read_only_ok(verb: str, args: list[str], target_exists=None) -> tuple[bool, str]:
    """``(allowed, why not)``: is ``git <verb> <args>`` on the read-only allowlist, every flag included. The two
    conditioned writes (``fetch`` and ``worktree add``) are here, with their conditions. *target_exists* answers whether a
    path exists (for ``worktree add``); None means it does not."""
    for a in args:
        if a == "--":
            break
        low = a.split("=", 1)[0]
        if low.startswith("-O") or low in EXEC_FLAGS or _exec_prefix(low):
            return False, a
    if help_only(verb, args):
        return True, ""  # usage, or the manual page: nothing is written
    if verb in _READ:
        ok, why = _flags_ok(_READ[verb], args if verb != "stash" else args)
        return ok, why
    if verb == "apply":  # a dry run or a report writes nothing; the default applies the patch to the tree
        ok, why, _pos, seen = _walk_seen(_APPLY, args)
        if not ok:
            return False, why
        return bool(seen & {"--check", "--stat", "--numstat", "--summary"}), "apply that writes (needs --check, --stat, --numstat or --summary)"
    if verb == "merge-file":  # without -p the result is written over the first file: the caller judges where that is
        ok, why, out = merge_file_ok(args)
        return (ok and not out), why or "merge-file writes its first file without -p"
    if verb == "merge-tree":  # three operands is the old form that writes nothing; --write-tree writes the merge into the object store
        ok, why = _flags_ok(_MERGE_TREE, args)
        if not ok:
            return False, why
        return len(_positionals(args, _MERGE_TREE)) == 3, "merge-tree writes objects (--write-tree, or the two-operand form)"
    if verb == "reflog":  # expire, delete and drop rewrite the logs
        ok, why = _flags_ok(_LOG, args)
        if not ok:
            return False, why
        pos = _positionals(args, _LOG)
        return not pos or pos[0] not in ("expire", "delete", "drop"), "reflog " + (pos[0] if pos else "")
    if verb == "branch":
        ok, why, pos, seen = _walk_seen(_BRANCH_LIST, args)
        if not ok:
            return False, why
        listing = bool(seen & {"-l", "--list", "--contains", "--merged", "--no-merged", "--points-at", "--show-current", "-a", "-r"})
        return (listing or not pos), "branch with a name"
    if verb == "tag":
        ok, why, pos, seen = _walk_seen(_TAG_LIST, args)
        if not ok:
            return False, why
        listing = bool(seen & {"-l", "--list", "--contains", "--merged", "--no-merged", "--points-at", "-n"})
        return (listing or not pos), "tag with a name"
    if verb == "remote":
        pos = [a for a in args if not a.startswith("-")]
        flags = [a for a in args if a.startswith("-")]
        if not _flags_ok(_REMOTE_READ, flags)[0]:
            return False, "remote flag"
        return (not pos or pos[0] in ("show", "get-url")), "remote " + (pos[0] if pos else "")
    if verb == "config":
        ok, why, _pos, seen = _walk_seen(_CONFIG_READ, args)
        if not ok:
            return False, why
        read = bool(seen & {"--get", "--get-all", "--get-regexp", "--list", "-l"}) or (args[:1] in (["get"], ["list"]))
        return read, "config write"
    return False, verb


def fetch_ok(args: list[str]) -> tuple[bool, str]:
    """``fetch`` on the allowlist: no ``<src>:<dst>`` refspec and none of the flags that write or run something."""
    ok, why = _flags_ok(_FETCH_OK, args)
    if not ok:
        return False, why
    for a in _positionals(args, _FETCH_OK):
        if ":" in a or a.startswith("+"):
            return False, a
        if any(c in a for c in "$`") or "NXSUBST" in a:  # a word the shell fills in at run time may be a ``src:dst`` refspec, or several words
            return False, "fetch operand is not a literal"
    return True, ""


def merge_file_ok(args: list[str]) -> tuple[bool, str, str]:
    """``merge-file`` with its three operands: ``(ok, why, file it writes)``, the file being the first operand unless ``-p`` or
    ``--stdout`` sends the result to the output ("" then)."""
    ok, why, pos, seen = _walk_seen(_MERGE_FILE, args)
    if not ok:
        return False, why, ""
    if len(pos) != 3:
        return False, "merge-file operands", ""
    return True, "", "" if seen & {"-p", "--stdout"} else pos[0]


def output_paths(verb: str, args: list[str]) -> list[str]:
    """The words of ``git <verb> <args>`` that name a file or directory it writes outside the repository's own files: ``--output``
    (diff, log, show, archive), ``archive -o``, ``format-patch -o`` and ``--output-directory``, the first operand of ``merge-file``
    unless ``-p`` or ``--stdout`` sends the result to the output, and the file ``bundle create`` writes. Flags are read until ``--``."""
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            break
        name = a.split("=", 1)[0][2:] if a.startswith("--") else ""
        if len(name) >= 3 and ("output".startswith(name) or "output-directory".startswith(name)):  # git takes a unique prefix of a long name
            if "=" in a:
                out.append(a.split("=", 1)[1])
            elif i < len(args):
                out.append(args[i])
                i += 1
        elif verb in ("archive", "format-patch") and a.startswith("-") and not a.startswith("--") and "o" in a[1:]:
            k = a.index("o", 1)  # `-o`, `-ko`, `-no`, `-so`, `-ksno`: the letter `o` ends the cluster's flags; its value is what follows it or the next word
            if len(a) > k + 1:
                out.append(a[k + 1:])
            elif i < len(args):
                out.append(args[i])
                i += 1
    if verb == "merge-file":
        ok, _why, first = merge_file_ok(args)
        out.extend([first] if ok and first else [] if ok else [a for a in args if not a.startswith("-")])
    elif verb == "bundle" and args[:1] == ["create"]:
        ok, _why, first = bundle_ok(args)
        out.extend([first] if ok and first not in ("", "-") else [] if ok else [a for a in args[1:] if not a.startswith("-")])
    return out


_BUNDLE_QUIET = frozenset({"-q", "--quiet", "--progress", "--no-progress"})


def bundle_ok(args: list[str]) -> tuple[bool, str, str]:
    """``bundle verify|list-heads <file>`` and ``bundle create <file> <revs>`` read the repository; ``(ok, why, output file)``, the
    file being what ``create`` writes ("" for the other two, "-" for stdout). The caller judges where that file is. ``unbundle``
    writes objects and is not here; ``create`` takes the quiet and progress flags and ``--version=<n>`` before the file, and after
    it revisions and ``--all`` only."""
    sub, rest = (args[0] if args else ""), args[1:]
    if sub not in ("create", "verify", "list-heads"):
        return False, "bundle " + sub, ""
    flags = 0
    while flags < len(rest) and (rest[flags] in _BUNDLE_QUIET or (sub == "create" and rest[flags].startswith("--version="))):
        flags += 1
    rest = rest[flags:]
    if not rest or (rest[0].startswith("-") and rest[0] != "-"):
        return False, "bundle " + sub + " file", ""
    if sub != "create":
        return (len(rest) == 1 or sub == "list-heads"), "bundle " + sub + " operands", ""  # list-heads takes optional refs
    if any(a.startswith("-") and a != "--all" for a in rest[1:]):
        return False, "a flag on bundle create beyond the quiet, progress and --all ones", ""
    return True, "", rest[0]


def worktree_add_ok(args: list[str], exists) -> tuple[bool, str]:
    """``worktree add <path> [<commit-ish>]`` with ``-b <new branch>`` or ``--detach`` and a literal path that does not exist."""
    ok, why = _flags_ok(_WORKTREE_ADD, args)
    if not ok:
        return False, why
    has_b = any(a == "-b" or (a.startswith("-b") and len(a) > 2 and not a.startswith("--")) for a in args)
    if not (has_b or "--detach" in args):
        return False, "worktree add without -b or --detach"
    pos = _positionals(args, _WORKTREE_ADD)
    if not pos or len(pos) > 2:
        return False, "worktree add path"
    path = pos[0]
    if not _literal_path(path):
        return False, "worktree add path is not a literal"
    if exists(path):
        return False, "worktree add path exists"
    return True, ""


#: ``clone`` and ``init`` run in the primary write only their destination. These are the flags that keep it so: none runs a
#: program (``--upload-pack``, ``-c``), copies hooks (``--template``), places the git dir elsewhere (``--separate-git-dir``) or
#: reads a second repository's objects in place (``--reference``, ``--recurse-submodules``).
_NEW_REPO = {
    "clone": _spec(long="""quiet verbose progress bare mirror no-checkout sparse single-branch no-single-branch no-tags local
                   no-local no-hardlinks""", valued="depth branch origin filter", short="qvnl", shortv="bo"),
    "init": _spec(long="quiet bare", valued="initial-branch", short="q", shortv="b"),
}
#: Per verb, the long and short flags of ``clone`` and ``init`` that take a value, and those whose value is a path git writes
#: to or copies from. Read for a command that runs outside the primary, where the flags are otherwise not this rule's business.
NEW_REPO_VALUED = {
    "clone": (frozenset("""template origin branch upload-pack reference reference-if-able separate-git-dir depth shallow-since
              shallow-exclude jobs config server-option filter bundle-uri revision ref-format object-format""".split()), "obucj"),
    "init": (frozenset("template separate-git-dir object-format ref-format initial-branch".split()), "b"),
}
#: The long flags of ``clone`` and ``init`` that take no path: switches, and the ones whose optional ``=`` value is a pathspec or a
#: permission (``--recurse-submodules=<pathspec>``, ``--shared=<perm>``). A ``no-`` form of one is known too. This is wider than
#: what the primary allows (``_NEW_REPO``): outside it, a flag that only changes what a clone does with its source still hides
#: no path, and must not turn the source into an unknown word.
NEW_REPO_BOOL = {
    "clone": frozenset("""quiet verbose progress bare mirror checkout sparse single-branch tags local hardlinks shared dissociate
                       recurse-submodules recursive shallow-submodules remote-submodules also-filter-submodules reject-shallow
                       ipv4 ipv6""".split()),
    "init": frozenset("quiet bare shared".split()),
}
#: ``GIT_`` variables that say who a commit is by and nothing else: a ``clone`` or ``init`` that sets them still writes only its destination.
GIT_IDENTITY_VARS: frozenset[str] = frozenset({
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE",
})
#: ``--separate-git-dir`` is the one flag whose value must resolve. ``--template`` is read too, as a value that need not.
NEW_REPO_PATH_FLAGS = frozenset(("separate-git-dir",))
#: What a refused ``clone`` or ``init`` in the primary is told it may be.
NEW_REPO_SHAPE = {
    "clone": "git clone [-q -n -b <branch> --depth <n> --filter=<spec> --single-branch --no-tags --bare --mirror] <source> <path>",
    "init": "git init [-q -b <branch> --bare] <path>",
}


def _literal_path(path: str) -> bool:
    return not (any(c in path for c in "$`*?[") or "NXSUBST" in path or path.startswith("~"))


def new_repo_verb(verb: "str | None") -> "str | None":
    """``clone`` or ``init`` (``init-db`` is init), else None."""
    return "init" if verb == "init-db" else verb if verb in _NEW_REPO else None


def unsplit_literal(word: str) -> bool:
    """A word the shell passes on as exactly the one word written: no expansion, substitution, brace or glob in it. A
    word that is anything else can turn into a flag, or several words, at run time."""
    return not (any(c in word for c in "$`*?[{") or "NXSUBST" in word)


def new_repo_ok(verb: str, args: list[str]) -> tuple[bool, str, str]:
    """``clone <source> <literal path>`` or ``init <literal path>`` with flags that write nowhere else: ``(ok, why, path)``."""
    ok, why, pos = _walk(_NEW_REPO[verb], args)
    if not ok:
        return False, why, ""
    want = 2 if verb == "clone" else 1
    if len(pos) != want:
        return False, verb + " without one named destination", ""
    if not all(unsplit_literal(a) for a in args):
        return False, "a word the shell fills in", ""
    if verb == "clone" and "::" in pos[0]:
        return False, "a remote helper (" + pos[0].split("::", 1)[0] + "::)", ""
    if not _literal_path(pos[-1]):
        return False, verb + " destination is not a literal", ""
    return True, "", pos[-1]


def new_repo_paths(verb: str, args: list[str]) -> list[tuple[str, bool]]:
    """Every word of a ``clone`` or ``init`` that may name a place git writes: ``(word, must resolve)``. The first
    positional of a clone is its source, which is read and not listed, unless a long flag this table does not know by
    its full name came first: git accepts an abbreviation (``--separate <dir>``), whose value is then the first
    positional, so every positional is listed. ``--separate-git-dir`` must resolve; any other flag's
    value is listed and need not."""
    valued, shortv = NEW_REPO_VALUED[verb]
    pos: list[str] = []
    out: list[tuple[str, bool]] = []
    unknown = False
    known = _NEW_REPO[verb].long | valued | NEW_REPO_PATH_FLAGS
    bools = NEW_REPO_BOOL[verb]
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            pos.extend(args[i:])
            break
        if not a.startswith("-") or a == "-":
            pos.append(a)
            continue
        if a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            base = name[3:] if name.startswith("no-") else name
            negated = base != name and base in valued | NEW_REPO_PATH_FLAGS  # --no-template: the flag reset, which takes no value
            unknown = unknown or not (name in known or base in bools or negated)
            if name in bools or base in bools or negated:
                pass  # no path: an optional value is a pathspec or a permission
            elif eq:
                out.append((val, name in NEW_REPO_PATH_FLAGS))
            elif name in valued and i < len(args):
                out.append((args[i], name in NEW_REPO_PATH_FLAGS))
                i += 1
            continue
        cluster = a[1:]
        for j, ch in enumerate(cluster):
            if ch in shortv:
                rest = cluster[j + 1:]
                if rest:
                    out.append((rest, False))
                elif i < len(args):
                    out.append((args[i], False))
                    i += 1
                break
    out.extend((p, True) for p in pos[1 if verb == "clone" and not unknown else 0:])
    return out


def read_worktree_list(args: list[str]) -> bool:
    return _flags_ok(_WORKTREE_LIST, args)[0]
