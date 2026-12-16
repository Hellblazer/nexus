# SPDX-License-Identifier: AGPL-3.0-or-later
"""The object-writer rows of the subagent git guard's case table (RDR-260, nexus-h0krx.19).

Sam ruled on 2026-12-16 (ask ``rdr260-object-writers``, option 1, narrowed by the review ruling the same day) that
``git hash-object -w`` and ``git stash create`` pass from the primary: each adds unreferenced objects to the object store and
writes no ref, no tree contents and no HEAD (``stash create`` may refresh the stat data of the index file under ``index.lock``, as
``git status`` does). ``git merge-tree --write-tree`` and the two-operand ``merge-tree`` stay denied: they can run a configured merge
driver (``merge.<name>.driver``) with the primary as the working directory. ``git write-tree`` stays denied, and so does every other
verb or flag that writes a ref, the index or the tree. ``tests/_git_target_cases.py`` imports this module after its own rows, so these
append to its ``CASES`` in order.
"""
from __future__ import annotations

from tests._git_target_cases import A, D

_ALLOW = (
    # hash-object -w: a loose object, no ref
    "git hash-object -w f.txt", "git hash-object --stdin -w", "git hash-object -tblob -w f.txt", "git hash-object -t blob -w --no-filters f.txt",
    "git hash-object --literally -w f.txt", "git hash-object --stdin-paths -w", "git hash-object -w --path=x.py f.txt",
    "git hash-object -w --stdin < f.txt", "echo hi | git hash-object -w --stdin", "F=f.txt; git hash-object -w $F",
    "X=-w; git hash-object $X f.txt",  # a name that resolves to -w is read as -w, and -w is on the list now (it denied before nexus-h0krx.19)
    # stash create: a commit object for the dirty state, never refs/stash
    "git stash create", "git stash create wip", "git stash create 'a message'", "git stash create wip | head -1",
)
for _c in _ALLOW:
    for _cwd in ("primary", "nested", "sibling"):
        A(_c, _cwd, "objwriter", "objwriter:" + _c.split()[1])
    for _cwd in ("nested", "sibling"):  # the primary, named from a worktree
        A(_c.replace("git ", "git -C <primary> ", 1) if _c.startswith("git ") else _c, _cwd, "objwriter", "objwriter:-C")
A("cd <primary> && git hash-object -w f.txt", "nested", "objwriter", "objwriter:cd")
A("cd <primary> && git stash create", "sibling", "objwriter", "objwriter:cd")

# merge-tree stays on its three-operand trivial form: --write-tree and the two-operand form can run a configured merge driver
# (merge.<name>.driver, which nexus itself sets for beads) with the primary as the working directory (Sam, 2026-12-16)
_MERGE_TREE_DENY = (
    "git merge-tree --write-tree a b", "git merge-tree --write-tree --name-only a b", "git merge-tree a b", "git merge-tree -z --write-tree a b",
    "git merge-tree --write-tree --messages a b", "git merge-tree --write-tree --quiet a b", "git merge-tree --write-tree --merge-base=HEAD a b",
    "git merge-tree --write-tree -X ours a b", "git merge-tree --write-tree --stdin", "git merge-tree --write-tree HEAD origin/develop | head -1",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=merge.x.driver GIT_CONFIG_VALUE_0=x git merge-tree --write-tree a b",
)
for _c in _MERGE_TREE_DENY:
    D("A", _c, "primary", "objwriter-deny", "objwriter-deny:merge-tree")
    for _cwd in ("nested", "sibling"):
        D("A", _c.replace("git merge-tree", "git -C <primary> merge-tree", 1), _cwd, "objwriter-deny", "objwriter-deny:merge-tree")
D("A", "cd <primary> && git merge-tree --write-tree a b", "nested", "objwriter-deny", "objwriter-deny:merge-tree")

# the same verbs with anything the closed flag table does not know, or that is not shaped as the verb is, stay denied
_DENY_SHAPE = (
    "git hash-object --filters f.txt", "git hash-object -w --output=x f.txt", "git hash-object -w --bogus f.txt",
    "git hash-object -w ${X}", "git hash-object -w $(echo f.txt)", "X=--bogus; git hash-object -w $X f.txt",
    "git stash create -u", "git stash create --include-untracked wip",
)
for _c in _DENY_SHAPE:
    D("A", _c, "primary", "objwriter-deny", "objwriter-deny:shape")
    D("A", _c.replace("git ", "git -C <primary> ", 1) if _c.startswith("git ") else "cd <primary> && " + _c, "nested", "objwriter-deny", "objwriter-deny:shape")

# what a ruling that passes the object writers does not pass: the tree, the index, HEAD and every ref
_DENY_WRITES = (
    "git write-tree", "git write-tree --missing-ok", "git write-tree --prefix=sub/", "git stash store abc", "git stash store -m x abc",
    "git stash", "git stash push", "git stash push -m x", "git stash pop", "git stash apply", "git stash branch nb",
    "git update-ref refs/heads/x HEAD", "git update-ref refs/stash abc", "git update-ref --stdin", "git commit-tree abc -m x",
    "git mktree", "git mktag", "git read-tree HEAD", "git update-index --add f.txt",
    # an object-only writer in the same line as the command that makes its object reachable: each command is judged on its own
    "git hash-object -w f.txt && git update-ref refs/heads/x HEAD", "git update-ref refs/heads/x $(git hash-object -w --stdin)",
    "git update-ref refs/stash $(git stash create)", "git stash store $(git stash create)", "git stash create && git stash store abc",
    "git commit-tree $(git merge-tree --write-tree a b) -m x", "git merge-tree --write-tree a b && git read-tree HEAD",
    "git hash-object -w f.txt && git add f.txt", "git hash-object -w f.txt | git update-ref --stdin", "git merge-tree --write-tree a b; git write-tree",
)
for _c in _DENY_WRITES:
    D("A", _c, "primary", "objwriter-deny", "objwriter-deny:writes")
    if _c.startswith("git ") and "&&" not in _c and ";" not in _c and "|" not in _c and "$(" not in _c:
        for _cwd in ("nested", "sibling"):
            D("A", _c.replace("git ", "git -C <primary> ", 1), _cwd, "objwriter-deny", "objwriter-deny:writes")
D("A", "S=create; git stash $S", "primary", "objwriter-deny", "objwriter-deny:shape")  # the subcommand is read from the literal first word
D("S", "git stash -u", "primary", "objwriter-deny", "objwriter-deny:writes")  # the seatbelt reads it first
# a failed cd leaves the command in the primary: the object writer after `;` is judged there, so is the ref update beside it
D("A", "cd <sibling> && git hash-object -w f.txt; git update-ref refs/heads/x HEAD", "primary", "objwriter-deny", "objwriter-deny:cd-twin")
D("A", "cd <sibling> && git stash create; git stash store abc", "primary", "objwriter-deny", "objwriter-deny:cd-twin")
D("A", "cd <sibling> && git merge-tree --write-tree a b; git write-tree", "primary", "objwriter-deny", "objwriter-deny:cd-twin")
