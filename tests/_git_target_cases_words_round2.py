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

# ---- a quoted word that starts with text written out is no flag; a name the text can change is not read by its value (Sam, 2026-12-16) ----------
_allow("r6:known-start",
       'git show "HEAD:$f"', 'git log "origin/$B..HEAD"', 'R=origin/x; git show "${R}:a/b.py"', 'R=origin/x; for f in a b; do git show "${R}:$f"; done',
       'X=ok; git diff "$X"', 'X=ok; Y=ok; git diff "$X$Y"', 'X=a Y=b; git diff "$X$Y"', 'git log -S"$p" -- README.md', 'git log -G"$re" -- a',
       'git log -L"$range" f', 'git log -U"$n" -1', 'git archive -U"$x" HEAD', "git log --grep='{a,b}'", "git log --format='%h {x,y}' -1",
       'git log --grep="{a,b}"', "git log -n \"$(echo 3)\"", 'git log --max-count="$(echo 3)"')
_deny("r6:known-start-control",
      'for t in v1 v2; do git show "$t:README.md"; done', 'for t in v1 v2; do git show "${t}:README.md"; done', 'cd <sibling> && R=v1; for f in a b; do p=$(git show "${R}:$f"); done',
      'for t in v1 v2; do p="${t}:a"; git show "$p"; done', 'R=origin/x; X=$(git show "${R}:a" | head -1)', 'T=$(echo -x); git show "$T:a"',
      'T=a; read T; git show "$T:a"', 'T=a; T=-b; git show "$T:a"', 'T=a; T+=-b; git show "$T:a"', 'T=--out; git log "$T$X"',
      'while read t; do git show "$t:a"; done < list', 'git log "--$X"', 'git log --out"$X"', 'git log -o"$X"', 'git log -S"$p" "$q"',
      'R=origin/x; git show "${Z}:a"', 'cd <sibling> && git log "$REV"', 'git diff {--output=<primary>/o,x}', "echo {a,b}; git log --grep='{a,b}' \"$X\"")

# ---- the review of a20316cc65: a name read by its text, spliced after a dash or changed where the reader does not look --------------------------
_deny("r6:name-after-dash",
      'for x in a output=<primary>/o1; do git diff "--$x"; done', 'for x in output=<primary>/o2 b; do git diff --"$x"; done',
      'for x in output=<primary>/o3; do git diff "--${x}"; done', 'for x in o; do git format-patch -"$x" <primary>/d1 HEAD~1; done',
      'for x in output; do git diff --"$x"=<primary>/o4; done', 'for x in a b; do git diff "--$x"; done', 'for x in a b; do git diff -"$x"; done',
      'K=output=<primary>/o5; git diff "--$K"', 'K=a; K=output=<primary>/o6; git diff "--$K"', 'K=output=<primary>/o7; if true; then K=ok; fi; git diff "--$K"',
      'f(){ K=output=<primary>/o8; }; K=ok; f; git diff "--$K"', 'K=ok; ( K=output=<primary>/o10; git diff "--$K" )', 'p=output=<primary>/o11; git diff "--$p"',
      'X=output; Y=<primary>/o12; git diff --$X=$Y', 'X=output; git diff --$X=<primary>/o12', 'X=output; git diff "--$X" <primary>/o12',
      'f() { X=foo; }; f; for X in --output=<primary>/x; do git diff "$X"; done')
_deny("r6:name-changed-unseen",
      'X=ok; X=( --output=<primary>/a ); git diff "$X"', 'X=ok; X[0]=--output=<primary>/a; git diff "$X"', 'X=ok; eval "X=--output=<primary>/a"; git diff "$X"',
      'X=ok; eval "$(echo X=--output=<primary>/a)"; git diff "$X"', 'X=ok; source flags.sh; git diff "$X"', 'X=ok; . flags.sh; git diff "$X"',
      'X=ok; let X=1; git diff "$X"', 'X=ok; n=X; declare "$n=--output=<primary>/a"; git diff "$X"', 'X=ok; n=X; printf -v "$n" %s --output=<primary>/a; git diff "$X"',
      'X=ok; n=X; read "$n" <<< --output=<primary>/a; git diff "$X"', 'X=ok; n=X; export "$n=--output=<primary>/a"; git diff "$X"',
      'X=ok; f(){ local -n R=X; R=--output=<primary>/a; }; f; git diff "$X"', 'X=ok; typeset -n X=Y; Y=--output=<primary>/a; git diff "$X"',
      'X=ok; readonly X=--output=<primary>/a; git diff "$X"', 'X=ok; declare -g X=--output=<primary>/a; git diff "$X"', 'X=ok; getopts a X; git diff "$X"',
      'X=ok; mapfile X < flags; git diff "$X"', 'X=ok; printf -v X %s --output=<primary>/a; git diff "$X"', 'X=ok; : ${X:=--output=<primary>/a}; git diff "$X"',
      'X=ok; select X in --output=<primary>/a; do git diff "$X"; done', 'X=ok; export X=--output=<primary>/a; git diff "$X"',
      'X=ok; f(){ X=--output=<primary>/a; }; f; git diff "$X"', 'for x in a b; do eval "x=--output=<primary>/a"; git diff "$x"; done',
      'for x in a b; do n=x; declare "$n=--output=<primary>/a"; git diff "$x"; done', 'for x in a b; do source f.sh; git diff "$x"; done')

# ---- a heredoc opener is one only outside quotes, arithmetic and comments (C3) -----------------------------------------------------------------
_deny("r6:not-a-heredoc",
      'echo "<<X"\n$G -c "user.name=A B C" -C <primary> add f.txt\nX', "echo '<<X'\n$G -c \"user.name=A B C\" -C <primary> add f.txt\nX",
      'echo $((1<<X))\n$G -c "user.name=A B C" -C <primary> add f.txt\nX', 'echo $((1<<X))\n$G -C <primary> add f.txt', 'echo "<<X"\n$G -C <primary> add f.txt',
      'x=1 # <<X\n$G -c "user.name=A B C" -C <primary> add f.txt\nX', '# <<X\n$G -c "user.name=A B C" -C <primary> add f.txt\nX',
      'echo a <<<X\n$G -C <primary> add f.txt')
_allow("r6:heredoc-body",
       "cat <<'EOF'\n* [ ] a\n- b\nEOF", "cat > notes.md <<'EOF'\n* the item to add\n**Status** then log it\nEOF", "cat <<-E\n\t* a bullet\n\tE")

# ---- -n is a count only for a log-like walk (C4); a byte the reader uses to mark a process substitution is in the text (C5) -------------------
_deny("r6:valued-n", 'git format-patch -n "$(echo --output=<primary>/o)" HEAD~1', 'git format-patch -n "$X" HEAD~1', 'git format-patch -n "$(echo --output=<primary>/o)"',
      'git diff -n "$(echo --output=<primary>/o)"')
_allow("r6:valued-n", 'git log -n "$(echo 3)"', 'git show -n "$(echo 3)" HEAD', 'git rev-list -n "$(echo 3)" HEAD')
_deny("r6:marker-byte", "git diff $(\x01;echo --output=<primary>/o)", "git diff $(\x01echo --output=<primary>/o)", "git diff \x01 f.txt")
