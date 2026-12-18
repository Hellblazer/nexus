# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fix round for the word readers of the subagent git guard's case table (RDR-260, nexus-h0krx.14 to .18, two reviews of ab7a19d85d).

Each deny row is a command the two reviews or the replay of real subagent commands showed to get past the first fix, and each narrowing
the round makes has its control row: what a worktree may still do stays allowed.

* a ``$(...)`` is read by what it can print, not by where it sits: unquoted it word-splits, quoted it can still start a word or name a flag, and only a
  body that prints a hash, a ref or a path is data (``tests/test_git_target_words.py`` holds the data list's edges);
* a quoted word with no known value (``"$X"``, ``"$1"``) can be a flag on a verb that takes ``--output`` (Sam's 2026-12-16 ruling: fail closed);
* ``sudo`` and ``env`` take a unique prefix of a long option, and ``env -S`` splits its string into options itself;
* an expansion or glob in command position hides git whatever sits between it and the verb.

``tests/_git_target_cases.py`` imports this module after its own rows, so these append to its ``CASES``.
"""
from __future__ import annotations

from tests._git_target_cases import A, D

_WT = ("nested", "sibling")


def _deny(tag: str, *commands: str, cwds: tuple[str, ...] = _WT) -> None:
    for command in commands:
        for cwd in cwds:
            D("A", command, cwd, "h14", tag)


def _allow(tag: str, *commands: str, cwds: tuple[str, ...] = _WT) -> None:
    for command in commands:
        for cwd in cwds:
            A(command, cwd, "h14", tag)


# ---- arrays: every spelling that is many words, or one word that joins them ------------------------------------------------------------------
_deny("h14:array-spelling",
      'git diff "$arr[@]"', 'git diff "$argv[@]"', 'git diff "$*"', 'git diff "${A[*]}"', 'git diff "${@}"', "git diff $*", 'git log "${arr[*]}"',
      'git diff "${*:1}"', 'git diff x"$@"y')

# ---- a substitution that word-splits, or starts a word, or names a flag ----------------------------------------------------------------
_deny("h15:subst-splits",
      'git diff HEAD$(echo " --output=<primary>/x")', 'git diff --stat=$(echo " --output=<primary>/x")', 'git diff "x"$(echo " --output=<primary>/x")',
      'git diff --format=$(echo "x --output=<primary>/x")', 'git diff $(git rev-parse HEAD)$(echo " --output=<primary>/x")',
      'git diff $(git rev-parse HEAD) --stat=$(echo " --output=<primary>/x")', "git diff HEAD`echo ' --output=<primary>/x'`")
_deny("h15:subst-names-a-flag",
      "git diff --out$(echo put)=<primary>/x", "git diff --output$(echo =)<primary>/x", 'git diff "--out$(echo put)=<primary>/x"',
      'git diff --o"$(echo utput)"=<primary>/x', "git diff $''$(echo --output=<primary>/x)", 'git diff "$(echo --output=<primary>/x)"',
      'git diff -"$(echo -output=<primary>/x)"', 'git log -S"$(cat q.txt)"')
_deny("h15:data-list-edge",
      "git diff $(git rev-parse 'HEAD --output=<primary>/x')", 'git diff $(git rev-parse "x --output=<primary>/x")',
      'git diff $(git rev-list -n1 "x -o <primary>/x")', "git diff $(git log --format=%h --output=<primary>/x)", "git diff $(git log --format='%h %s' -1)",
      "git diff $(git rev-parse HEAD 2>&1)", "git diff $(git rev-parse HEAD; echo --output=<primary>/x)", "git diff $(git rev-parse HEAD | cat)",
      "git diff $(git log -1)", "git diff $(git rev-parse --flags --output=<primary>/x)", "git diff $(git rev-parse -- -x)",
      "git diff $(git log --format=%h%s -1)", "git diff $(git rev-parse $X)", "git diff $(git rev-parse HEAD)$(cat f)",
      "git diff $(git rev-parse x)--output=<primary>/x")
_deny("h15:data-list-shadowed",
      "function git { echo --output=<primary>/x; }; command git diff $(git rev-parse HEAD)",
      "git() { echo --output=<primary>/x; }; command git diff $(git rev-parse HEAD)",
      "function git { echo --output=<primary>/x; }; /usr/bin/git diff $(git rev-parse HEAD)")
_deny("h15:brace-and-ansi",
      "git diff {--output=<primary>/x,}", "git diff --{output=<primary>/x,}", "git diff {HEAD,--output=<primary>/x}", "git diff HEAD{,--output=<primary>/x}",
      "git diff --out{put,}=<primary>/x", "git diff {--output,-o}=<primary>/x", "git diff --$'output'=<primary>/x", "git diff --$'out'put=<primary>/x",
      "git archive --$'output'=<primary>/x.tar HEAD", "git log --$'output'=<primary>/x", 'git diff --$"output"=<primary>/x')
_allow("h15:data-list-control",
       "git diff $(git rev-parse HEAD)", "git diff $(git rev-parse HEAD 2>/dev/null)", "git diff $(git rev-parse --abbrev-ref @{u})..HEAD",
       "git diff $(git rev-parse HEAD^{tree})", "git show $(git log -1 --format=%H)", "git show $(git log -1 --format=%h --first-parent HEAD)",
       "git show $(git rev-list -n 1 HEAD -- f.txt)", "git diff --stat $(git merge-base HEAD origin/develop)...HEAD", "git diff `git merge-base HEAD origin/develop`",
       "git log $(git describe --tags --abbrev=0)..HEAD", "git diff $(git rev-parse --show-toplevel)/f.txt", "git diff $(git show-ref -s refs/heads/main)",
       "git log --format=%h $(git rev-parse @{u})", "git diff $(git log --format=%h -n 1 --grep=x -- f.txt)",
       "git diff $(git rev-parse HEAD) $(git merge-base a b)", "git diff HEAD..$(git rev-parse HEAD~1)", "git diff --format=$(git rev-parse HEAD)",
       "alias git=echo; git diff $(git rev-parse HEAD)")
_allow("h15:quoted-after-equals",
       'git log --author="$(git config user.name)"', 'git log --since="$(date +%F)"', 'git log --format="$(echo %h)"', 'git log --grep "$(cat q.txt)"',
       'git log -S "$(cat q.txt)"', 'git diff HEAD"$(echo x)"', 'git diff "x $(echo y)"', 'git diff HEAD:"$(echo f.txt)"', 'git log -n "$(echo 3)"',
       'git diff -- "$(echo --output=<primary>/x)"', "git diff -- $(echo --output=<primary>/x)")
_allow("h15:process-substitution",
       "git hash-object <(git show HEAD:f.txt)", "git diff --no-index <(git show HEAD:f.txt) <(git show HEAD~1:f.txt)", "git diff <(git show a:f) f.txt")
_allow("h15:exempt-verb",
       'git tag --contains $(git log --all --format=%h -S"x" | tail -1)', 'git branch -a --contains $(git log --format=%h -S"x" | tail -1)',
       "git merge-base --is-ancestor $(git rev-parse HEAD) $(git rev-parse origin/develop)", "git grep -n x $(git for-each-ref --format='%(refname)' refs/heads)",
       "git grep -ln x $(git ls-files)", "git status $(echo x)", "git cat-file -p $(echo HEAD)", "git ls-files $(echo x)", "git for-each-ref $(echo refs/heads)",
       "git describe $(echo HEAD)", "git rev-parse $(echo HEAD)", "git name-rev $(echo HEAD)", "git commit -m $(echo x)", "git add $(git ls-files -m)",
       "git cherry-pick $(git rev-list --reverse HEAD~3..HEAD)")
_allow("h15:exempt-verb-primary", 'git tag --contains $(git log --all --format=%h -S"x" | tail -1)', "git grep -ln x $(git ls-files)",
       "git diff --stat $(git merge-base HEAD main)", cwds=("primary",))

# ---- a quoted word with no known value on a verb that takes --output (Sam, 2026-12-16: fail closed) -------------------------------------
_deny("h14:unknown-quoted",
      'git diff "$X"', 'git diff "$1"', 'git diff "${X:-a}"', 'git log "$REV"', 'git diff "${X:---output=<primary>/x}"', 'git diff --stat "$A" "$B"',
      'git show "$REV"..HEAD', 'git diff "${X:+x}"', 'git diff "${arr[$i]}"',
      'X=$(echo --output=<primary>/x); git diff "$X"', 'X=`echo --output=<primary>/x`; git diff "$X"', 'read X <<<"--output=<primary>/x"; git diff "$X"',
      'for X in --output=<primary>/x; do git diff "$X"; done', 'set -- --output=<primary>/x; git diff "$1"', 'A=(--output=<primary>/x); git diff "${A[0]}"',
      'X=--output=<primary>/x git diff "$X"', 'git diff --$X=<primary>/x', 'git diff "--$X=<primary>/x"')
_allow("h14:unknown-control",
       'X=HEAD; git diff "$X"', 'git diff -- "$F"', 'git diff HEAD:"$F"', 'git log --format="$FMT"', 'git log HEAD~"$N"', 'git diff "x $F"',
       'git log --since="$WHEN"', 'git add "$F"', 'git commit -m "$MSG"', 'git status "$F"', 'git grep "$PAT" -- src', 'git ls-files "$D"',
       'git cat-file -p "$REV"', 'git rev-parse "$B"', 'git describe "$T"', 'git for-each-ref "$R"', 'git log --stat -- "$F"', 'git log "x$REV"')

# ---- sudo and env take a unique prefix of a long option, and env -S splits its string into options -----------------------------------------
_deny("h17:prefix",
      "sudo --chd=<primary> git add f.txt", "sudo --chdi <primary> git add f.txt", "sudo --chro <primary> git add f.txt", "sudo --chr=<primary> git add f.txt",
      "sudo --ch=<primary> git add f.txt", "sudo --c=<primary> git add f.txt", "sudo --cwd=<primary> git add f.txt", "sudo -a x -D <primary> git add f.txt",
      "sudo --chd=<primary> -u root git commit -m x", "env --chd=<primary> git add f.txt", "env --chdi <primary> git add f.txt", "env --c=<primary> git add f.txt",
      "env --chdir <primary> git add f.txt", "sudo -D <sibling> env --chd=<primary> git add f.txt", "sudo --chd <nested> --chr x git add f.txt")
_deny("h17:env-split",
      'env -S "-C <primary>" git add f.txt', "env -S'-C <primary>' git add f.txt", "env -S '--chdir=<primary>' git add f.txt",
      'env --split-string "-C <primary>" git add f.txt', 'env --split-string="-C <primary>" git add f.txt', 'env -iS "-C <primary>" git add f.txt',
      'env --spl="-C <primary>" git add f.txt', 'sudo env -S "-C <primary>" git add f.txt', 'sudo -D <sibling> env -S "-C <primary>" git add f.txt')
_allow("h17:prefix-control",
       "sudo --chd=<nested> git add f.txt", "sudo --chdi <sibling> git add f.txt", "sudo --chdir=<sibling> git add f.txt", "env --chd=<nested> git add f.txt",
       "env --chdir=<sibling> git add f.txt", "sudo --user root git add f.txt", "sudo --us root git add f.txt", "sudo --preserve-env git add f.txt",
       "sudo --preserve-e git add f.txt", "sudo -a x git add f.txt", "env --unset X git add f.txt", "env --unse X git add f.txt",
       "env --ignore-environment git add f.txt", 'env -S "-i" git add f.txt', 'env -S "A=1" git add f.txt', "env -i -u X git add f.txt", "env -u X git add f.txt")
_allow("h17:prefix-control", "sudo --chd=<nested> git commit -m x", "env -C <sibling> git commit -m x", cwds=("primary",))

# ---- an expansion or glob in command position hides git whatever sits between it and the verb ---------------------------------------------
_deny("h18:command-word",
      '/usr/bin/gi? -c "user.name=A B C" -C <primary> add f.txt', '$G -c "user.name=A B C" -C <primary> add f.txt', '$G "$@" add f.txt',
      "$G $(echo -C <primary>) add f.txt", '$G "$(echo -C <primary>)" add f.txt', "/usr/bin/gi? $(echo -C <primary>) add f.txt", '$G x y z add f.txt',
      "$G -C <primary> a b c d add f.txt", "$G -- -C <primary> add f.txt", "$G -c user.name=A\\ B\\ C -C <primary> add f.txt", '${G} "$@" add f.txt',
      '"$G" "$@" add f.txt', "/usr/bin/gi? -C<primary> add f.txt", "/usr/bin/gi? --list-cmds=x -C <primary> add f.txt", "$G -C <primary> -- add f.txt",
      "FOO=1 $G -C <primary> add f.txt", "env $G -C <primary> add f.txt", "sudo $G -C <primary> add f.txt", "( $G -C <primary> add f.txt )",
      "echo x; $G -C <primary> add f.txt", "true && $G -C <primary> add f.txt", "$'g'$'it' -c a=b -c c=d -c e=f -c g=h -C <primary> add f.txt")
_allow("h18:command-word-control",
       "$MAKE -C build all", "$PY -c 'print(1)'", "$TAR -C out -xf a.tar", "$SH -c 'ls'", "echo $G -C <primary>", "echo $X -C dir; ls add", "$X --version",
       "[ -f x ] && echo status", "ls $DIR; git status", "echo $X $Y; git add f.txt")

# ---- a quoted word that starts with text written out or with a name that holds such text is no flag; one that may start with a dash is ----------
_allow("r6:known-start",
       'for t in v1 v2; do git show "${t}:README.md"; done', 'for t in v1 v2; do git show "$t:README.md" | head; done',
       'R=origin/x; git show "${R}:a/b.py"', 'R=origin/x; for f in a b; do git show "${R}:$f"; done', 'R=origin/x; X=$(git show "${R}:a" | head -1)',
       'cd <sibling> && R=v1; for f in a b; do p=$(git show "${R}:$f"); done', 'for t in v1 v2; do p="${t}:a"; git show "$p"; done',
       'git log -S"$p" -- README.md', 'git log -G"$re" -- a', 'git log -L"$range" f', 'git log -U"$n" -1', 'git show "HEAD:$f"', 'git log "origin/$B..HEAD"')
_deny("r6:known-start-control",
      'for t in v1 -v2; do git show "$t:README.md"; done', 'for t in v1 v2; do t=$X; git show "$t:a"; done', 'for t in v1 v2; do read t; git show "$t:a"; done',
      'for t in $(ls); do git show "$t:a"; done', 'T=$(echo -x); git show "$T:a"', 'T=a; read T; git show "$T:a"', 'T=a; if x; then T=-b; fi; git show "$T:a"',
      'T=a; T+=-b; git show "$T:a"', 'T=--out; git log "$T$X"', 'while read t; do git show "$t:a"; done < list', 'git log "--$X"', 'git log --out"$X"',
      'git log -o"$X"', 'git log -S"$p" "$q"', 'R=origin/x; git show "${Z}:a"', 'P=v1; Q="${P}:x"; K=$X; git show "${K}:a"')
