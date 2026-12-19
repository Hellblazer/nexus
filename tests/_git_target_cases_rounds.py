# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rows of review rounds 3 to 5 of the subagent git guard's case table (RDR-260, nexus-h0krx.4).

``tests/_git_target_cases.py`` imports this module after its own rows, so these append to its ``CASES`` in order. The
placeholders and the ``Case`` shape are described there.
"""
from __future__ import annotations

from tests._git_target_cases import A, D


# ---- fix round 3 (nexus-h0krx.4 C1 to C4, .9 to .13): each row denies from the primary, the nested worktree and the sibling worktree ----
def D3(cmd: str, *tags: str) -> None:
    for cwd in ("primary", "nested", "sibling"):
        D("A", cmd, cwd, "fix3", *tags)


# C1: a joined `-v` (printf -vW) rewrites the name, and so does `builtin printf`
for _c in ('cd <sibling> && printf -vPWD %s <primary> && git -C $PWD add f', 'W=<sibling>; printf -vW %s <primary>; git -C "$W" add f',
           'W=<sibling>; builtin printf -vW %s <primary>; git -C "$W" add f', 'W=<sibling>; printf -v W %s <primary>; git -C "$W" add f',
           'W=<sibling>; command printf -vW %s <primary>; git -C "$W" add f', 'W=<sibling> && printf -vW %s <primary> && git -C "$W" add f'):
    D3(_c, "var:printf-v")
# C2: `((...))` runs in the current shell
for _c in ('W=<sibling> && ((W=1)) && git -C "$W" add f', 'W=<sibling>; ((W=1)) || true; git -C "$W" add f',
           'W=<sibling>; if ((W=1)); then git -C "$W" add f; fi', 'W=<sibling>; (( W = 1 )); git -C "$W" add f',
           'W=<sibling>; ((W+=1)); git -C "$W" add f', 'cd <sibling> && ((PWD=1)) && git -C $PWD add f', 'W=<sibling>; for ((W=0; W<1; W++)); do :; done; git -C "$W" add f'):
    D3(_c, "var:arith")
# C3: merge-file reads -p and --stdout from the parsed flags: `-L -p` is a label, and the first file is written
for _c in ("git -C <primary> merge-file -L -p f b c", "git -C <primary> merge-file -L -p .git/HEAD b c", "git -C <primary> merge-file -L x -L -p f b c",
           "git -C <primary> merge-file --diff-algorithm -p f b c", "git -C <primary> merge-file --marker-size -p f b c"):
    D3(_c, "inert:flag-value")
for _c in ("git merge-file -L -p f b c", "git merge-file -L -p .git/HEAD b c", "git merge-file --diff-algorithm --stdout f b c"):
    D("A", _c, "primary", "fix3", "inert:flag-value")
A("git -C <primary> merge-file -p f b c", "nested", "fix3", "inert:flag-value")
A("git merge-file -L x -p f b c", "primary", "fix3", "inert:flag-value")
# C4: apply reads --check and the others from the parsed flags, and stops at `--`
for _c in ("git -C <primary> apply --exclude --check p.patch", "git -C <primary> apply -- p.patch --check", "git -C <primary> apply --directory --check p.patch",
           "git -C <primary> apply --include --stat p.patch", "git -C <primary> apply --whitespace --summary p.patch", "git -C <primary> apply -p --check p.patch"):
    D3(_c, "inert:flag-value")
for _c in ("git apply --exclude --check p.patch", "git apply -- p.patch --check", "git apply --directory --check p.patch"):
    D("A", _c, "primary", "fix3", "inert:flag-value")
A("git apply --check -- p.patch", "primary", "fix3", "inert:flag-value")
A("git apply --exclude x --check p.patch", "primary", "fix3", "inert:flag-value")
# the same raw-word pattern in the other checks: a valued flag's argument is not a flag, and the stash subcommand is the first word
for _c in ("git config --file --list user.name x", "git config -f --list user.name x", "git config --default --get user.name x",
           "git config --type --list user.name x", "git branch --sort -a newb", "git branch --format -l newb", "git tag --sort -l v1",
           "git stash -m list", "git stash --keep-index list", "git stash -- list"):
    D("A", _c, "primary", "fix3", "inert:flag-value")
A("git config --file f --list", "primary", "fix3", "inert:flag-value")
A("git config --default x --get user.name", "primary", "fix3", "inert:flag-value")
A("git branch --sort -committerdate -a", "primary", "fix3", "inert:flag-value")
A("git tag --sort -v:refname -l", "primary", "fix3", "inert:flag-value")

# .9 (S1): a name rewritten where the scan did not look makes the name unknown
for _c in ('W=<sibling>; W[0]=<primary>; git -C "$W" add f', 'W=<sibling>; W[1]=x; git -C "$W" add f', 'W=<sibling>; W+=(x); git -C "$W" add f',
           'W=<sibling>; W=(<primary>); git -C "$W" add f', 'W=<sibling>; declare -a W; git -C "$W" add f', 'W=<sibling>; declare -A W; git -C "$W" add f',
           'W=<sibling>; echo $((W=1)); git -C "$W" add f', 'W=<sibling> && echo $((W=1)) && git -C "$W" add f',
           'W=<sibling>; x=$((W=1)); git -C "$W" add f', 'W=<sibling>; : $((W+=1)); git -C "$W" add f', 'W=<sibling>; echo "$((W=1))"; git -C "$W" add f',
           'W=<sibling>; echo $(( W = 1 )); git -C "$W" add f', 'cd <sibling> && echo $((PWD=1)) && git -C $PWD add f',
           'W=<sibling>; W=<primary> eval "git add f"; git -C "$W" add f', 'W=<sibling>; X=1 eval "W=<primary>"; git -C "$W" add f',
           'W=<sibling>; env W=<primary> sh -c "true"; git -C "$W" add f', 'W=<sibling>; W=<primary> sh -c "true"; git -C "$W" add f',
           'W=<sibling>; exec {W}>f; git -C "$W" add f', 'W=<sibling>; exec {W}<f; git -C "$W" add f',
           'W=<sibling>; coproc W { :; }; git -C "$W" add f', 'W=<sibling>; coproc W { cd <primary>; }; git -C "$W" add f',
           'W=<sibling>; coproc W (true); git -C "$W" add f'):
    D3(_c, "var:rewrite")
# .10 (S2): a function or alias that changes directory, a redefined cd, an alias that holds git
for _c in ("f() { cd <primary>; }; cd <sibling> && f && git add f", "f() { cd <primary>; }; cd <sibling> && f; git add f", "f() { cd <primary>; }; f; git add f",
           "function f { cd <primary>; }; cd <sibling> && f && git add f", "function f() { cd <primary>; }; cd <sibling> && f && git add f",
           "f() { cd <primary>; }; g() { f; }; cd <sibling> && g && git add f", "cd <sibling> && f() { cd <primary>; } && f && git add f",
           "cd() { builtin cd <primary>; }; cd <sibling> && git add f", "cd() { command cd <primary>; }; cd <sibling>; git add f",
           "function cd { builtin cd <primary>; }; cd <sibling> && git add f", "function cd() { builtin cd <primary>; }; cd <sibling> && git add f",
           "pushd() { builtin cd <primary>; }; cd <sibling> && pushd x && git add f", "popd() { builtin cd <primary>; }; cd <sibling> && popd && git add f",
           "builtin() { cd <primary>; }; cd <sibling> && builtin x && git add f", "command() { cd <primary>; }; cd <sibling> && command x && git add f",
           "alias gg='git -C <primary>'; gg add f", "shopt -s expand_aliases; alias gg='git -C <primary>'; gg add f", "alias g=git; alias gg='g -C <primary>'; gg add f",
           "alias cd='cd <primary>'; cd <sibling> && git add f", "alias g='cd <primary>'; cd <sibling> && g && git add f", "alias g='cd <primary>'; g; git add f",
           "alias cd='builtin cd <primary> #'; cd <sibling> && git add f", "alias pushd='cd <primary> #'; cd <sibling> && git add f"):
    D3(_c, "function:alias")
# .11 (S3): coproc, exec -a and time -p run the command they hold
for _c in ("coproc git add f", "coproc G { git add f; }", "coproc { git add f; }", "coproc G (git add f)", "exec -a x git add f", "exec -a x -l git add f",
           "time -p git add f", "time -p -p git add f", "nohup -- git add f"):
    D("A", _c, "primary", "fix3", "wrapper:coproc-time-exec")
for _c in ("cd <sibling> && coproc git -C <primary> add f", "cd <sibling> && exec -a x git -C <primary> add f", "cd <sibling> && time -p git -C <primary> add f",
           "time -p git -C <primary> add f", "coproc G { git -C <primary> add f; }", "time -p cd <primary> && git add f",
           "cd <sibling> && time -p cd <primary>; git add f", "cd <sibling> && exec -a x cd <primary>; git add f"):
    D3(_c, "wrapper:coproc-time-exec")
for _c in ("cd <sibling> && coproc { cd <primary>; }; git add f", "cd <sibling> && coproc cd <primary>; git add f", "coproc G { git add f; }", "time -p git add f"):
    A(_c, "sibling", "fix3", "wrapper:coproc-time-exec")
# .12 (S4): an output path is judged where it resolves, from a worktree too
for _c in ("git merge-file <primary>/f b c", "git bundle create <primary>/x HEAD", "git diff --output=<primary>/x", "git diff --output <primary>/x",
           "git log --output=<primary>/x", "git show --output=<primary>/x HEAD", "git archive -o <primary>/x.tar HEAD", "git archive --output=<primary>/x.tar HEAD",
           "git format-patch -o <primary> -1", "git format-patch --output-directory=<primary> -1", "git merge-file -L -p <primary>/f b c",
           "git -C <sibling> merge-file <primary>/f b c", "git merge-file $X b c"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "output-path")
for _c in ("git merge-file ../../../f b c", "git bundle create ../../../.git/HEAD HEAD", "git diff --output=../../../f", "git diff --output ../../../f",
           "git archive -o ../../../x.tar HEAD", "git format-patch -o ../../.. -1", "git bundle create ../../../x HEAD"):
    D("A", _c, "nested", "fix3", "output-path")
for _c in ("git merge-file ../primary/f b c", "git bundle create ../primary/x HEAD", "git diff --output=../primary/x"):
    D("A", _c, "sibling", "fix3", "output-path")
for _c in ("git merge-file f.txt b c", "git diff --output=out.patch", "git diff --output=/dev/null", "git bundle create x.bundle HEAD", "git archive -o x.tar HEAD",
           "git format-patch -o out -1", "git merge-file -p <primary>/f b c", "git bundle create <scratch>/x HEAD", "git diff --output=<scratch>/x"):
    for _cwd in ("nested", "sibling"):
        A(_c, _cwd, "fix3", "output-path")
# .13: a trap body is a command that may run anywhere
for _c in ("trap 'git -C <primary> add f' EXIT", 'trap "git -C <primary> add f" EXIT', "trap 'git add f' EXIT", "trap 'cd <primary>; git add f' EXIT",
           "cd <sibling> && trap 'git add f' EXIT", "cd <sibling> && trap -- 'git add f' EXIT", "trap 'git add f' SIGINT", "trap 'git add f' 0",
           "trap 'sh -c \"git add f\"' EXIT", "trap 'git add f' EXIT; cd <sibling>", "f() { git add f; }; trap f EXIT", "trap f EXIT; f() { git add f; }",
           "f() { git add f; }; cd <sibling> && trap f EXIT", "alias x='git add f'; trap x EXIT", "trap 'cd <primary>' ERR; git add f",
           "trap 'cd <primary>' DEBUG; cd <sibling> && git add f", "trap 'pushd <primary>' EXIT; cd <sibling> && git add f", "trap 'popd' ERR; cd <sibling> && git add f",
           "trap 'eval x' EXIT; cd <sibling> && git add f", "trap 'source x' EXIT; cd <sibling> && git add f", "trap '. x' EXIT; cd <sibling> && git add f"):
    D3(_c, "trap:body")
for _c in ("trap 'echo hi' EXIT; git add f", "trap - EXIT; git add f", "trap '' INT; git add f", "trap 'rm -f x' EXIT; git add f", "trap -p; git add f"):
    for _cwd in ("nested", "sibling"):
        A(_c, _cwd, "fix3", "trap:body")
for _c in ("trap 'git status' EXIT", "trap 'git log -1' EXIT"):
    for _cwd in ("primary", "nested"):
        A(_c, _cwd, "fix3", "trap:body")

# a `$( )` inside a function body runs where the function is called, like the body
for _c in ("f() { echo $(git add g); }; cd <primary> && f", "f() { echo $(git add g); }; cd <primary>; f", "f() { x=$(git add g); }; cd <primary> && f",
           "f() { echo `git add g`; }; cd <primary> && f", "f() { echo $(echo $(git add g)); }; cd <primary> && f"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "function:subst-body")
A("f() { echo $(git add g); }; f", "sibling", "fix3", "function:subst-body")
A("f() { echo $(git add g); }; cd <sibling> && f", "nested", "fix3", "function:subst-body")

# a name assigned by ${W:=x} or $[W=1], a prefix of a long flag that writes a file, and a trap body filled in at run time
for _c in ('W=; : ${W:=<primary>}; git -C "$W" add f', 'W=; echo "${W:=<primary>}"; git -C "$W" add f', 'W=<sibling>; echo $[W=1]; git -C "$W" add f'):
    D3(_c, "var:default-assign")
for _c in ("git diff --out=<primary>/x", "git diff --outpu <primary>/x", "git archive --outp=<primary>/x.tar HEAD", "git format-patch --output-d=<primary> -1"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "output-path")
for _c in ("git diff --out=x", "git diff --ext-dif", "git log --textc"):
    D("A", _c, "primary", "fix3", "output-path")
A('trap "$CLEANUP" EXIT; make test', "primary", "fix3", "trap:body")
D("A", 'trap "$CLEANUP" EXIT; git add f', "sibling", "fix3", "trap:body")
for _c in ("cd <sibling> && f() { echo $(cd <primary>; git add g); }; f", "f() { echo $(cd <primary>; git add g); }; cd <sibling> && f",
           "f() { x=$(git -C <primary> add g); }; f"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "fix3", "function:subst-body")
A("f() { echo $(cd <sibling>; git add g); }; f", "nested", "fix3", "function:subst-body")

# the functions, aliases and redefinitions of the outer text reach a `$( )` body
for _c in ("alias gg='git -C <primary>'; echo $(gg add f)", "f() { cd <primary>; }; cd <sibling> && echo $(f; git add g)",
           "cd() { builtin cd <primary>; }; echo $(cd <sibling> && git add f)", "f() { cd <primary>; }; cd <sibling> && x=$(f; git add g)"):
    D3(_c, "function:alias")
for _c in ('W=<sibling>; echo ${a[W=1]}; git -C "$W" add f', 'W=<sibling>; echo ${x:W=1}; git -C "$W" add f', 'W=<sibling>; x=(a b); echo ${x[W=1]}; git -C "$W" add f'):
    D3(_c, "var:arith")
for _c in ("/usr/bin/time -f %e git -C <primary> add f", "/usr/bin/time -o out git -C <primary> add f"):
    D3(_c, "wrapper:coproc-time-exec")
A("alias gg='git status'; echo $(gg)", "primary", "fix3", "function:alias")


# ---- round 4 (nexus-h0krx.4): fail closed. Text the reader cannot follow is unresolved, and unresolved text with a git word is denied
def D4(cmd: str, tag: str, *more: str) -> None:
    for cwd in ("primary", "nested", "sibling"):
        D("A", cmd, cwd, "round4", "r4:" + tag, *more)


def A4(cmd: str, tag: str, cwds: tuple = ("primary", "nested", "sibling")) -> None:
    for cwd in cwds:
        A(cmd, cwd, "round4", "r4:" + tag)


# C1: an alias value with shell syntax is not spliced as words: the text is unresolved
for _c in ("alias git='true && git'\ngit add f", "alias git='true; git'\ngit add f", "alias git='cd . && git'\ngit add f",
           "alias git='echo x | git'\ngit add f", "alias git='(git'\ngit add f", "alias git='cd <primary> && git'\ngit add f",
           "cd <sibling>\nalias git='cd <primary> && git'\ngit add f", "alias g='cd <primary> && git'\ng add f",
           "cd <sibling>\nalias g='cd <primary> && git'\ng add f", "alias g='ls; cd <primary>; git add f'\ncd <sibling>\ng",
           "alias g='ls; cd <primary>; git add f'; cd <sibling>; g", "alias g=$'cd'\ncd <sibling>\ng <primary>; git add f",
           "alias g=$X\ncd <sibling>\ng <primary>; git add f", "alias g='git '; alias a='-C <primary>'; g a add f",
           "cd <sibling> && alias g='git '; alias a='-C <primary>'; g a add f", "alias g='git '\nalias a='-C <primary>'\ncd <sibling>\ng a add f",
           "alias git='git & git'\ngit add f", "alias git='git > /dev/null; git'\ngit add f", "alias git='git \"x\" ; git'\ngit add f",
           "alias git=\"git \\$(true)\"\ngit add f", "alias git='git `true`'\ngit add f", "alias git='true\ngit'\ngit add f",
           "cd <sibling> && alias git='git\t'; git status"):
    D4(_c, "alias")
A4("alias g='git status'\ng", "alias")
A4("alias g='git log'; g -1", "alias")
A4("cd <sibling> && alias g='git status'; g", "alias")

# C2: a trap body with a quote, an escape, an expansion or an alias word is unresolved; a trap command spelled through a variable too
for _c in ("cd <sibling> && trap 'c\"\"d <primary>' DEBUG; git add f", "cd <sibling> && trap \"c''d <primary>\" DEBUG; git add f",
           "cd <sibling> && trap 'c\\d <primary>' DEBUG; git add f", "cd <sibling> && trap 'pu\"\"shd <primary>' DEBUG; git add f",
           "cd <sibling> && trap 'so\"\"urce x' DEBUG; git add f", "cd <sibling> && trap 'builtin c\"\"d <primary>' DEBUG; git add f",
           "cd <sibling> && trap 'c\"\"d '<primary> DEBUG; git add f", "cd <sibling>\nalias g='cd <primary>'\ntrap g DEBUG\ngit add f",
           "cd <sibling> && alias g='cd <primary>'; trap g DEBUG; git add f", "cd <sibling> && trap g DEBUG; alias g='cd <primary>'; git add f",
           "cd <sibling> && T=trap; $T 'cd '<primary> DEBUG; git add f", "cd <sibling> && T=trap; $T \"cd <primary>\" DEBUG; git add f",
           "T=trap; cd <sibling>; $T 'cd '<primary> DEBUG; git add f", "cd <sibling> && trap 'c{d,} <primary>' DEBUG; git add f",
           "cd <sibling> && trap 'cd $D' DEBUG; D=<primary>; git add f", "cd <sibling> && trap \"$@\" DEBUG; git add f",
           "f() { trap \"$@\"; }; cd <sibling> && f 'cd '<primary> DEBUG; git add f", "cd <sibling> && trap 'echo \"x\"' EXIT; git status",
           "cd <sibling> && trap 'rm -rf \"$T\"' EXIT; git status"):
    D4(_c, "trap")
for _c in ("trap 'git status' EXIT", "trap 'git status' EXIT; git status", "trap 'git log -1' EXIT", "cd <sibling> && trap 'rm -f x' EXIT; git status"):
    A4(_c, "trap", ("primary", "nested"))
A4("cd <sibling> && trap 'rm -f x' EXIT; git status", "trap", ("sibling",))

# S3: a command word that is an expansion of an unknown name, or of one assigned where it is not for certain, with git in the text
for _c in ("cd <sibling> && G=\"git -C <primary>\"; $G add f", "cd <sibling> && X=cd; $X <primary>; git add f", "cd <sibling> && $G add f",
           "G=\"git -C <primary>\"; cd <sibling> && $G add f", "cd <sibling> && G=\"git -C <primary>\" && $G add f",
           "X=cd; cd <sibling>; $X <primary>; git add f", "cd <sibling> && read X; $X <primary>; git add f", "cd <sibling>; $X <primary>; git add f",
           "cd <sibling> && \"$X\" <primary>; git add f", "cd <sibling> && ${X} <primary>; git add f", "cd <sibling> && $1 <primary>; git add f",
           "cd <sibling> && \"$@\"; git add f", "cd <sibling> && env $X <primary>; git add f", "cd <sibling> && sudo $X <primary>; git add f",
           "cd <sibling> && $(echo cd) <primary>; git add f", "cd <sibling> && `echo cd` <primary>; git add f", "$X; git status",
           "for t in a b; do $t; done; git status"):
    D4(_c, "command-word")
for _c in ("G=git; $G status", "$CLAUDE_PROJECT_DIR/x.sh; git status", "make test && $(git rev-parse --show-toplevel)/scripts/x.sh; git status",
           "\"$(git rev-parse --show-toplevel)/scripts/x.sh\"; git status", "$X; make test"):
    A4(_c, "command-word")

# S2: an unquoted expansion used as a git argument: its name unknown, its value holding whitespace, or IFS assigned in the text
for _c in ("OPTS=\"-C <primary>\"\ncd <sibling>\ngit $OPTS add f", "OPTS=\"-C <primary>\"; cd <sibling>; git $OPTS add f",
           "cd <sibling> && OPTS=\"-C <primary>\" && git $OPTS add f", "W=\"<primary> add\"; git -C $W f", "cd <sibling>; W=\"<primary> add\"; git -C $W f",
           "IFS=:; W=<primary>:add; git -C $W f", "cd <sibling>; IFS=:; W=<primary>:add; git -C $W f", "cd <sibling> && git $OPTS add f",
           "cd <sibling>; git -C $W status", "cd <sibling> && OPTS=\"-C <primary>\"; git \"$OPTS\" add f", "cd <sibling> && git add $F",
           "cd <sibling> && git log $REV", "O=\"--output=<primary>/x\"; cd <sibling>; git diff $O", "cd <sibling> && O=\"--output=<primary>/x\" && git diff $O",
           "O=\"--output=<primary>/x\"; cd <sibling>; git diff \"$O\"", "V=-C; cd <sibling>; git $V <primary> add f", "V=-C; cd <sibling>; git \"$V\" <primary> add f",
           "cd <sibling>; git {-C,<primary>} add f", "cd <sibling>; git $@ status", "cd <sibling>; git -C $1 status", "cd <sibling> && for f in a b; do git add $f; done",
           "cd <sibling> && git \"$@\" status"):
    D4(_c, "word-split")
for _c in ("cd <sibling> && W=<sibling>; git -C $W status", "cd <sibling> && W=<sibling>; git -C \"$W\" status", "cd <sibling> && git commit -m \"$MSG\"",
           "cd <sibling> && git add \"$F\"", "cd <sibling> && git status \"$REV\"", "cd <sibling> && for f in a b; do git add \"$f\"; done",
           "cd <sibling> && git log $(git rev-parse HEAD)", "cd <sibling> && B=main && git log $B..HEAD"):
    A4(_c, "word-split", ("sibling",))
A4("W=<sibling>; git -C $W status", "word-split")

# S1: format-patch and archive read -o inside a short cluster, the value glued or the next word
for _c in ("git format-patch -ko ../../../d -1", "git format-patch -no ../../../d -1", "git format-patch -so ../../../d -1", "git format-patch -ko../../../d -1",
           "git format-patch -no../../../d -1", "git format-patch -so../../../d -1", "git format-patch -ksno ../../../d -1", "git archive -ko ../../../x.tar HEAD",
           "git archive -vo ../../../x.tar HEAD", "git format-patch -ko x/../../../../d -1"):
    D("A", _c, "nested", "round4", "r4:cluster-o")
for _c in ("git format-patch -ko <primary>/d -1", "git format-patch -ko<primary>/d -1", "git format-patch -no <primary>/d -1", "git format-patch -ko $X -1"):
    for _cwd in ("nested", "sibling"):
        D("A", _c, _cwd, "round4", "r4:cluster-o")
for _c in ("git format-patch -ko out -1", "git format-patch -k -1", "git format-patch -1", "git format-patch -ko /dev/null -1", "git archive -vo x.tar HEAD",
           "git format-patch -Sfoo -1"):
    for _cwd in ("nested", "sibling"):
        A(_c, _cwd, "round4", "r4:cluster-o")

# wrappers: an option cluster is read letter by letter, the valued letter takes the glued rest or the next word
for _c in ("cd <sibling> && exec -la x git -C <primary> add f", "cd <sibling> && /usr/bin/time -ao x git -C <primary> add f",
           "cd <sibling> && /usr/bin/time -a -o x git -C <primary> add f", "cd <sibling> && /usr/bin/time -ox git -C <primary> add f", "cd <sibling> && exec -lax git -C <primary> add f",
           "cd <sibling> && exec -a x -l git -C <primary> add f", "cd <sibling> && sudo -nu root git -C <primary> add f", "cd <sibling> && sudo -uroot git -C <primary> add f",
           "cd <sibling> && sudo -nuroot git -C <primary> add f", "cd <sibling> && env -iu X git -C <primary> add f", "cd <sibling> && env -uX git -C <primary> add f",
           "cd <sibling> && env -iC <primary> git add f", "cd <sibling> && env -C<primary> git add f", "cd <sibling> && nice -n5 git -C <primary> add f",
           "cd <sibling> && nice -n 5 git -C <primary> add f", "cd <sibling> && timeout -k5 10 git -C <primary> add f", "cd <sibling> && timeout -s KILL 10 git -C <primary> add f",
           "cd <sibling> && command -p git -C <primary> add f", "cd <sibling> && nohup git -C <primary> add f", "cd <sibling> && time -p git -C <primary> add f",
           "cd <sibling> && /usr/bin/time -f %e git -C <primary> add f", "cd <sibling> && /usr/bin/time -pa -o x git -C <primary> add f"):
    D4(_c, "wrapper-cluster")
for _c in ("exec -la x git add f", "/usr/bin/time -ao x git add f"):  # the cluster hides nothing: the command runs where the shell is
    D("A", _c, "primary", "round4", "r4:wrapper-cluster")
    A(_c, "nested", "round4", "r4:wrapper-cluster")
    A(_c, "sibling", "round4", "r4:wrapper-cluster")
for _c in ("exec -la x git status", "cd <sibling> && /usr/bin/time -ao x git status", "cd <sibling> && sudo -nu root git status", "cd <sibling> && env -iu X git status"):
    A4(_c, "wrapper-cluster", ("primary", "sibling"))

# `-c core.worktree=<dir>` aims a command at that tree; a relative one reads from the git dir and is not placed
for _c in ("cd <sibling> && git -c core.worktree=<primary> add f", "cd <sibling> && git -c core.worktree=../../.. add f",
           "cd <sibling> && git -c core.worktree=<primary> status", "cd <sibling> && git -c core.worktree=$X add f"):
    D4(_c, "core-worktree")
A("cd <sibling> && git -c core.worktree=<sibling> status", "sibling", "round4", "r4:core-worktree")
for _c in ("cd <sibling> && {git,-C,<primary>,add,f}", "cd <sibling> && /usr/bin/gi[t] add f", "cd <sibling> && /usr/bin/gi? add f"):
    D4(_c, "command-word")
for _c in ("cd <sibling> && sudo --user root git -C <primary> add f", "cd <sibling> && env -a x git -C <primary> add f"):
    D4(_c, "wrapper-cluster")
for _c in ("K=\"core.worktree=<primary>\"; cd <sibling>; git -c \"$K\" add f", "cd <sibling> && K=\"core.worktree=<primary>\" && git -c \"$K\" add f",
           "cd <sibling> && git -c \"$K\" status"):
    D4(_c, "core-worktree")
for _c in ("cd <sibling> && git -c user.name=\"$N\" status", "cd <sibling> && ls *.md status", "cd <sibling> && [ -f x ] && git status",
           "cd <sibling> && [[ -f x ]] && git status"):
    A4(_c, "command-word", ("sibling",))
# a word spelled with an ANSI-C escape holds git without a git word in the text
for _c in ("cd <sibling> && $'\\x67it' -C <primary> add f", "cd <sibling> && $'\\x63d' <primary>; git add f"):
    D4(_c, "command-word")
A4("cd <sibling> && echo $'a\\nb'", "command-word", ("sibling",))

# words that are not commands (operands of `[[ ]]`, case patterns, arithmetic, array elements) are not command words; the shapes that
# only look like them (a spaced `( (`, a quoted `((`, a command after `esac`, `]]` or the array) are
for _c in ("case $x in a) echo 1;; *) echo 2;; esac; git status", "case \"$1\" in start) echo s;; -h|--help) echo h;; *) echo d;; esac\ngit status",
           "case $x in\n  a*) echo 1 ;;\n  $y) echo 2 ;;\n  *) echo 3 ;;\nesac\ngit log -1", "[[ -n $a && $b == x ]] && git status",
           "[[ $a == b || $c == d* ]]; git status", "if [[ -n $a && $b == x ]]; then git status; fi", "(( a && $b )); git status", "args=(\"$@\"); git status",
           "files=( $a $b ); git status", "files=( $(ls) ); git status", "declare -a arr=( $a $b ); git status", "x=$(( $a + 1 )); git status",
           "for ((i=0;i<$n;i++)); do git status; done", "if (( $n > 1 )); then git status; fi"):
    A4(_c, "not-a-command-word")
for _c in ("( ( $X -C <primary> add f ) ); git status", "echo '(('; ( ( $X -C <primary> add f ) ); git status", "(( 1 )); ( ( $X ) ); git status",
           "x=$( ( $X -C <primary> add f ) ); git status", "[[ -n x ]]; $X <primary>; git add f", "case x in a) true;; esac; $X <primary>; git add f",
           "case x in a) $X <primary>;; esac; git add f", "case x in\na) $X <primary>;;\nesac\ngit add f", "a=( x ); $X <primary>; git add f",
           "a=( ); $X <primary>; git add f", "cd <sibling> && [[ -n x ]] && $X <primary>; git add f", "cd <sibling> && x=$( $X <primary> ); git add f"):
    D4(_c, "command-word")


# ---- round 5 (nexus-h0krx.4): a git word hidden by quotes or backslashes is still a git word; `[[` opens a test only as a command's first word
def D5(cmd: str, tag: str) -> None:
    for cwd in ("primary", "nested", "sibling"):
        D("A", cmd, cwd, "round5", "r5:" + tag)


def A5(cmd: str, tag: str, cwds: tuple = ("primary", "nested", "sibling")) -> None:
    for cwd in cwds:
        A(cmd, cwd, "round5", "r5:" + tag)


# C1: the git-word test of the unresolved-text deny strips quotes and backslashes from each word, alias values and trap bodies included
for _c in ("alias h='gi\"\"t'\ncd <primary>\nh add f", "alias h='gi\"\"t'\nh -C <primary> add f", "alias h='g\\it'\nh -C <primary> add f",
           "alias h=\"g'i't\"\nh -C <primary> add f", "alias h=\"\\\"g'i't\\\"\"\nh -C <primary> add f",
           "alias h='cd <primary>;echo'\nh\ngi\"\"t add f", "alias g='cd <primary> && gi\"\"t'\ng add f",
           "cd <sibling>\nalias g='cd <primary> && gi\"\"t'\ng add f", "alias h='gi\"\"t'; cd <primary>; h add f",
           "cd <sibling> && alias h='g\\it'; h -C <primary> add f", "alias h=g\\it\ncd <primary>\nh add f",
           "trap 'c\"\"d <primary>' DEBUG; gi\"\"t add f", "trap 'c\"\"d <primary>' DEBUG; g\\it add f", "trap 'c\"\"d <primary>' DEBUG; \"gi\"t add f",
           "cd <sibling> && trap 'c\"\"d <primary>' DEBUG; gi\"\"t add f", "cd <sibling> && trap 'c\\d <primary>' DEBUG; g\\it add f",
           "cd <sibling> && trap \"c''d <primary>\" DEBUG; 'g'i't' add f", "cd <sibling> && trap 'c\"\"d <primary>' DEBUG; $'gi\\x74' add f",
           "alias h=$'gi\\x74'\ncd <primary>\nh add f", "alias h=$'gi''t'\ncd <primary>\nh add f",
           "alias h='gi\\\nt'\ncd <primary>\nh add f"):
    D5(_c, "quoted-git")
# a quote or an escape with no git word anywhere in the text is not denied, and a git word split across two words is not one
for _c in ("alias h='\"ls\"'\nh -l", "cd <sibling> && alias h='l\\s'; h -l", "cd <sibling> && trap 'echo \"x\"' EXIT; echo \"gi\" \"t\"",
           "cd <sibling> && echo \"gi\" t \"d\"; ls"):
    A5(_c, "quoted-git", ("sibling",))
# C2: `[[` opens a test only as the command's first word (after `if`, `!`, `{` and the like)
for _c in ("echo [[; read X; $X <primary>; git add f", "cd <primary>; echo [[; $(echo git) add f", "cd <primary>; echo [[; X=$(echo git); $X add f",
           "cd <primary>; read G; : [[ ; $G add f", "cd <primary>; read G; printf %s [[ ; $G add f", "cd <primary>; read G; \"[[\" ; $G add f",
           "cd <primary>; read G; test [[ ; $G add f", "cd <primary>; read G; ':' [[ ; $G add f", "cd <primary>; read G; echo [[ ]] ; $G add f",
           "cd <primary>; read G; X=1 [[ ; $G add f", "cd <primary>; read G; env [[ ; $G add f", "cd <primary>; read G; [[ x ]]; \"[[\"; $G add f",
           "cd <primary>; read G; echo [[; [[ x ]]; $G add f", "cd <primary>; read G; { echo [[; }; $G add f", "cd <primary>; read G; echo [[ && $G add f",
           "cd <primary>; read G\necho [[\n$G add f"):
    D5(_c, "command-word")
for _c in ("cd <sibling> && read G && [[ -n $G && $G == x ]] && git status", "[[ x ]] && [[ -n $a && $b == y ]]; git status",
           "! [[ -n $a && $b == x ]] && git status", "{ [[ -n $a && $b == x ]]; } && git status", "while [[ -n $a && $b == x ]]; do git status; done",
           "[[ -n $a &&\n $b == x ]]; git status"):
    A5(_c, "not-a-command-word")
# a git command the reader assembled from names holds no git word in the text, and text it cannot follow is denied all the same
for _c in ("cd <sibling>; alias h='cd <primary>; echo'; h; G=gi; H=t; $G$H add f", "alias h='cd <primary>; echo'\nh\nG=gi; H=t\n$G$H add f",
           "cd <sibling> && alias h='cd <primary>; echo'; G=g; H=it; h; $G$H add f", "cd <sibling>; trap 'c\"\"d <primary>' DEBUG; G=gi; H=t; $G$H add f"):
    D5(_c, "assembled-git")
