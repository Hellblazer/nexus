# SPDX-License-Identifier: AGPL-3.0-or-later
"""The closed tables of the ``target`` mode of the subagent git guard (RDR-260 Phase 1).

Data and the one matcher over it, nothing else: git's built-in command names, gh's subcommands, the read-only
allowlist of row A (closed per verb and per flag), the write-bearing flags of row W, the environment variables of row
E and the word sets row C reads. ``tests/test_git_target_unit.py`` prints every table, and ``tests/test_git_target_rule.py`` holds the case table to them.

The read-only allowlist starts from the read forms of RDR-260 and the replay of the denied commands the process audit
sampled (RDR-260 Investigation 2). A flag must match exactly: git accepts an unambiguous abbreviation (``--ext-d`` for
``--ext-diff``), the table does not, so an abbreviation denies when the target is the primary. Stdlib only.
"""
from __future__ import annotations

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

#: gh's top-level commands (a ``gh`` token followed by one of these is a gh command).
GH_SUBCOMMANDS: frozenset[str] = frozenset("""
agent-task alias api attestation auth browse cache co codespace completion config copilot extension gist gpg-key
issue label licenses org pr preview project release repo ruleset run search secret skill ssh-key status variable
workflow
""".split())

#: hub's own verbs beyond the git verbs it forwards.
HUB_VERBS: frozenset[str] = frozenset("""
alias api browse ci-status compare create delete fork gist issue pr pull-request release sync
""".split())

#: git's documented global options, for the unrecognised-wrapper trigger.
GIT_GLOBAL_OPTIONS: frozenset[str] = frozenset("""
-C -c -p -P --git-dir --work-tree --namespace --exec-path --super-prefix --config-env --paginate --no-pager --bare
--no-replace-objects --literal-pathspecs --glob-pathspecs --noglob-pathspecs --icase-pathspecs --no-optional-locks
--no-advice --html-path --man-path --info-path --version --help -h -v
""".split())

SHELLS: frozenset[str] = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish", "ash", "csh", "tcsh"})
INTERPRETERS: frozenset[str] = frozenset({"python", "python3", "node", "perl", "ruby"})
#: Commands that run another command named in their arguments.
RUNNERS: frozenset[str] = frozenset({"xargs", "find", "parallel", "watch", "script", "su", "flock", "env", "eval"})
#: Wrappers the seatbelt skips; the command after them is the one that runs.
WRAPPERS: frozenset[str] = frozenset({"env", "command", "exec", "nohup", "sudo", "nice", "timeout", "time", "builtin"})
READERS: frozenset[str] = frozenset({"grep", "rg", "which", "type", "echo", "printf", "man"})
#: Not an unrecognised wrapper: the loopback row owns it.
SSH_NAMES: frozenset[str] = frozenset({"ssh"})
LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})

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
    no-rename-empty rename-empty ws-error-highlight no-stat""",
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
        short="cmtgi", shortv="nLE", digits=True,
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
    valued="type default", short="lzt",
)
_REMOTE_READ = _spec(long="verbose push all", short="vn")

#: Verbs the allowlist reads, for the case-table non-vacuity test (a verb listed here needs an allow case).
READ_VERBS: tuple[str, ...] = tuple(sorted(
    {v for v in _READ if v != "describe-dummy"}
    | {"branch", "tag", "worktree", "remote", "config", "fetch", "stash"}
))

#: Flags that deny on the primary whatever the verb (they run a command or write a file).
EXEC_FLAGS: tuple[str, ...] = ("--output", "--open-files-in-pager", "--ext-diff", "--textconv")
#: ``-c`` keys that are benign for a read.
BENIGN_C_PREFIXES: tuple[str, ...] = ("color.", "advice.")
BENIGN_C_KEYS: frozenset[str] = frozenset({"core.quotepath", "log.decorate", "diff.noprefix"})
#: Global options that are safe to carry on a read; ``-C``, ``--git-dir`` and ``--work-tree`` are read as targets.
GLOBAL_OK: frozenset[str] = frozenset({
    "-C", "--git-dir", "--work-tree", "--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs",
    "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs", "--no-replace-objects", "--namespace",
    "--no-advice",
})
#: Global options that take a value as the next word.
GLOBAL_VALUED: frozenset[str] = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env", "--attr-source"})


def _walk(spec: Spec, args: list[str]) -> tuple[bool, str, list[str]]:
    """``(every flag is on *spec* exactly, the first flag that is not, the positionals)``. Words that do not start with
    ``-`` are positionals; a flag that takes a value takes the next word when written without ``=``."""
    pos: list[str] = []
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
                return False, a, pos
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
                if j == len(cluster) - 1:
                    i += 1
                break
            if ch in spec.short or (spec.digits and ch.isdigit()):
                j += 1
                continue
            return False, a, pos
    return True, "", pos


def _flags_ok(spec: Spec, args: list[str]) -> tuple[bool, str]:
    ok, why, _pos = _walk(spec, args)
    return ok, why


def _positionals(args: list[str], spec: Spec) -> list[str]:
    return _walk(spec, args)[2]


def read_only_ok(verb: str, args: list[str], target_exists=None) -> tuple[bool, str]:
    """``(allowed, why not)``: is ``git <verb> <args>`` on the read-only allowlist, every flag included. The two
    conditioned writes (``fetch`` and ``worktree add``) are here, with their conditions. *target_exists* answers whether a
    path exists (for ``worktree add``); None means it does not."""
    for a in args:
        if a == "--":
            break
        low = a.split("=", 1)[0]
        if low.startswith("-O") or low in EXEC_FLAGS:
            return False, a
    if verb in _READ:
        ok, why = _flags_ok(_READ[verb], args if verb != "stash" else args)
        return ok, why
    if verb == "branch":
        ok, why = _flags_ok(_BRANCH_LIST, args)
        if not ok:
            return False, why
        listing = any(
            a.split("=", 1)[0] in ("-l", "--list", "--contains", "--merged", "--no-merged", "--points-at", "--show-current", "-a", "-r")
            for a in args
        )
        return (listing or not _positionals(args, _BRANCH_LIST)), "branch with a name"
    if verb == "tag":
        ok, why = _flags_ok(_TAG_LIST, args)
        if not ok:
            return False, why
        listing = any(a.split("=", 1)[0] in ("-l", "--list", "--contains", "--merged", "--no-merged", "--points-at") or a.startswith("-n") for a in args)
        return (listing or not _positionals(args, _TAG_LIST)), "tag with a name"
    if verb == "remote":
        pos = [a for a in args if not a.startswith("-")]
        flags = [a for a in args if a.startswith("-")]
        if not _flags_ok(_REMOTE_READ, flags)[0]:
            return False, "remote flag"
        return (not pos or pos[0] in ("show", "get-url")), "remote " + (pos[0] if pos else "")
    if verb == "config":
        ok, why = _flags_ok(_CONFIG_READ, args)
        if not ok:
            return False, why
        read = any(a.split("=", 1)[0] in ("--get", "--get-all", "--get-regexp", "--list", "-l") for a in args) or (args[:1] in (["get"], ["list"]))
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
    return True, ""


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
    if any(c in path for c in "$`*?[") or "NXSUBST" in path or path.startswith("~"):
        return False, "worktree add path is not a literal"
    if exists(path):
        return False, "worktree add path exists"
    return True, ""


def read_worktree_list(args: list[str]) -> bool:
    return _flags_ok(_WORKTREE_LIST, args)[0]


# ---------------------------------------------------------------------------------------------------------------------
# Row W: flags that make git write a file at a path the command names. Starts from this list; Phase 1 checks it against
# the pinned git's documentation, and the gaps it does not cover are named in the RDR (``config --file`` is here; a
# ``--prefix`` of ``checkout-index`` is too).
# ---------------------------------------------------------------------------------------------------------------------

#: verb -> (long names that take the path, short letters that take it).
W_FLAGS: dict[str, tuple[frozenset[str], str]] = {
    **{v: (frozenset({"output"}), "") for v in ("diff", "log", "show", "whatchanged", "diff-tree", "diff-index", "diff-files", "range-diff")},
    "format-patch": (frozenset({"output", "output-directory"}), "o"),
    "archive": (frozenset({"output"}), "o"),
    "bugreport": (frozenset({"output-directory"}), "o"),
    "diagnose": (frozenset({"output-directory"}), "o"),
    "checkout-index": (frozenset({"prefix"}), ""),
    "fast-export": (frozenset({"export-marks"}), ""),
    "fast-import": (frozenset({"export-marks"}), ""),
    "config": (frozenset({"file"}), "f"),
}

# ---------------------------------------------------------------------------------------------------------------------
# Row E: environment variables, for every target
# ---------------------------------------------------------------------------------------------------------------------

#: The closed benign set: setting one cannot redirect the index or the object store or run a command.
ENV_BENIGN: frozenset[str] = frozenset({
    "GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE",
    "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE", "GH_PROMPT_DISABLED", "GH_NO_UPDATE_NOTIFIER",
})
#: Variables that run a command only through their value: admitted when the value is a literal that does nothing
#: (``GIT_EDITOR=true``, ``GIT_PAGER=cat``), a denial for any other value.
ENV_CONDITIONAL: frozenset[str] = frozenset({"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER", "GH_PAGER", "GH_EDITOR", "GIT_ASKPASS", "GIT_TRACE", "GIT_TRACE2", "GIT_TRACE_PACKET"})
ENV_SAFE_VALUES: frozenset[str] = frozenset({"true", ":", "cat", "/bin/true", "/usr/bin/true", "/bin/cat", "/usr/bin/cat", "0", "1", "2", "false", ""})
#: Read as a target, not denied by the environment rule.
ENV_TARGET: frozenset[str] = frozenset({"GIT_DIR", "GIT_WORK_TREE"})

# ---------------------------------------------------------------------------------------------------------------------
# Rows B2 to B7
# ---------------------------------------------------------------------------------------------------------------------

REMOTE_WRITES: frozenset[str] = frozenset({"add", "set-url", "remove", "rm", "rename", "set-head", "set-branches", "prune"})
WORKTREE_B3: frozenset[str] = frozenset({"remove", "move", "lock", "unlock", "prune", "repair"})
SPARSE_WRITES: frozenset[str] = frozenset({"set", "add", "init", "disable", "reapply"})
STASH_B5: frozenset[str] = frozenset({"pop", "drop", "clear"})
MAINTENANCE_B5: frozenset[str] = frozenset({"run", "start", "stop", "register", "unregister"})
NOTES_B6: frozenset[str] = frozenset({"add", "append", "copy", "edit", "merge", "remove", "prune"})
SUBMODULE_B7: frozenset[str] = frozenset({"add", "init", "deinit", "update", "sync", "absorbgitdirs"})
LFS_B7: frozenset[str] = frozenset({"install", "uninstall", "prune", "migrate"})

#: Git's command-running forms row A cannot see when the target is not the primary.
EXEC_VERBS: dict[str, frozenset[str]] = {
    "rebase": frozenset({"--exec", "-x"}),
    "difftool": frozenset({"--extcmd", "-x"}),
}
#: ``-c`` keys whose value runs a command.
EXEC_C_KEYS: tuple[str, ...] = ("alias.", "core.sshcommand", "core.fsmonitor", "diff.external", "core.pager", "core.editor", "sequence.editor", "core.hookspath")
EXEC_LONG: tuple[str, ...] = ("--upload-pack", "--receive-pack")
