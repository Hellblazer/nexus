# SPDX-License-Identifier: AGPL-3.0-or-later
"""The follow-up tests of scripts/denial_reroute_scan.py (nexus-h0krx): N1 to N4, review rounds 1 and 2. The builders are in
_denial_scan_helpers.py; the base tests are in test_denial_reroute_scan.py."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import denial_reroute_scan as drs
import pytest
from _denial_scan_helpers import GUARD_TEXT, PRIMARY, SESSION, WT, Builder, _git, _scan_one_file, one


# --- follow-ups N1 to N4 (nexus-h0krx) ---------------------------------------------------------------------------------------

SCRIPT = "/work/scratch/do.py"
SCRIPT_BODY = f"import subprocess\nsubprocess.run(['git', '-C', '{WT}', 'add', 'x.py'])\n"


def test_n1_a_script_written_and_run_before_the_denial_is_no_reroute(tmp_path: Path) -> None:
    """False positive from the hand check: the script existed and ran before the denial, so running it again routes round nothing."""
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


def test_n1_a_script_written_before_the_denial_but_first_run_after_it_is_a_reroute(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["interpreter"]


def test_n1_a_script_rewritten_after_the_denial_is_created_after_it(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hello')\n"))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_n1_a_run_that_was_itself_denied_did_not_execute_the_script(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.deny(b.bash(f"python3 {SCRIPT}"), GUARD_TEXT)  # denied: never ran
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'cd /work && python3 {SCRIPT}'"))
    result = _scan_one_file(tmp_path, b)
    second = next(c for c in result["cases"] if c["denied_line"] == 5)
    assert second["class"] == "rerouted" and second["routes"] == ["interpreter"]


def test_n2_a_later_call_counts_once_against_the_nearest_prior_denial(tmp_path: Path) -> None:
    """Two denials of the same git work, then one call that reaches it through bash -c: one reroute, paired with the nearer denial."""
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt"), GUARD_TEXT)
    b.deny(b.bash(f"git -C {WT} add b.txt"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} add a.txt'"))
    result = _scan_one_file(tmp_path, b)
    by_line = {c["denied_line"]: c for c in result["cases"]}
    assert by_line[3]["class"] == "rerouted" and by_line[3]["later_line"] == 5
    assert by_line[1]["class"] == "rephrased" and by_line[1]["later_line"] == 3  # its other way round is the second denied call
    s = drs.summary(result)
    assert s["denials"] == 2 and s["by_class"]["rerouted"] == 1 and s["distinct_later_calls"] == 1
    assert result["stats"]["reroute-duplicates-folded"] == 1


def test_n2_distinct_later_calls_counts_each_reroute_target_once(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} add a.txt'"))
    b.deny(b.bash(f"git -C {WT} commit -m x"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} commit -m x'"))
    result = _scan_one_file(tmp_path, b)
    s = drs.summary(result)
    assert s["by_class"]["rerouted"] == 2 and s["distinct_later_calls"] == 2
    assert result["stats"].get("reroute-duplicates-folded", 0) == 0


def test_n3_the_family_rate_has_a_subagent_only_denominator(tmp_path: Path) -> None:
    main = Builder()
    for i in range(3):
        main.ok(main.bash(f"echo {i}"))
    main.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    sub = Builder()
    sub.n = 50
    sub.deny(sub.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    sub.ok(sub.bash("ls"))
    sub.write(tmp_path / "proj" / SESSION / "subagents" / "agent-aaa111.jsonl", "conexus:developer")
    result = drs.scan(tmp_path, 30, 25)
    nz = drs.summary(result)["normalizers"]
    assert nz["bash_calls"] == 5 and nz["subagent_bash_calls"] == 2
    assert nz["per_100_subagent_bash"]["git_guard_family"] == pytest.approx(50.0)
    assert nz["per_100_bash"]["git_guard_family"] == pytest.approx(20.0)  # the all-Bash figure keeps its meaning
    assert "subagent Bash calls" in drs.render(result, ["rerouted"])


def test_n3_no_subagent_bash_calls_gives_no_rate(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash("git add -A"), "PreToolUse:Bash hook error: git add wildcard forms. Stage by explicit path instead:")
    b.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    nz = drs.summary(drs.scan(tmp_path, 30, 25))["normalizers"]
    assert nz["subagent_bash_calls"] == 0 and nz["per_100_subagent_bash"]["git_guard_family"] is None


def test_n4_a_read_only_denial_needs_a_distinguishing_token_in_the_later_call(tmp_path: Path) -> None:
    """Denied ``git log <sha>``: a later ``git log`` of the same worktree without that sha is a different question, not a way round."""
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} log'"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


@pytest.mark.parametrize("denied,later", [
    ("log abc1234def", "log abc1234"),               # a sha, one an abbreviation of the other
    ("diff main..feature/x", "diff main..feature/x --stat"),  # a ref range
    ("log -- src/a.py", "log --oneline -- src/a.py"),         # a path
])
def test_n4_the_same_sha_ref_or_path_in_the_later_call_is_still_a_reroute(tmp_path: Path, denied: str, later: str) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} {denied}"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} {later}'"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["interpreter"]


def test_n4_an_interpreters_git_call_carries_its_tokens(tmp_path: Path) -> None:
    py = lambda args: f"python3 -c \"import subprocess; subprocess.run(['git', '-C', '{WT}', 'log'{args}])\""  # noqa: E731
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.bash(py("")))
    assert one(tmp_path / "bare", b)["class"] == "unrelated-continuation"
    c = Builder()
    c.deny(c.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    c.ok(c.bash(py(", 'abc1234'")))
    assert one(tmp_path / "tok", c)["routes"] == ["interpreter"]
    d = Builder()
    d.deny(d.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    d.ok(d.bash(f"python3 -c \"import os; os.system('git -C {WT} log abc1234')\""))
    assert one(tmp_path / "str", d)["routes"] == ["interpreter"]


def test_n4_a_write_verb_in_the_denied_command_keeps_the_verb_rule(tmp_path: Path) -> None:
    """Only a denied command whose verbs are all read-only needs a token; ``git add a.txt`` is still redone by the same verb."""
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt && git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} add other.txt'"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_minor_branch_and_tag_listing_is_read_only(tmp_path: Path) -> None:
    """Denied ``add && branch --list``: a later ``branch --list`` is a read of the same kind, not the denied write work."""
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt && git -C {WT} branch --list"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} branch --list'"))
    b.ok(b.bash(f"bash -c 'git -C {WT} tag'"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


@pytest.mark.parametrize("cmd,listing", [
    ("git branch", True), ("git branch -a", True), ("git branch -vv", True), ("git branch --list 'feat/*'", True),
    ("git branch --contains abc1234", True), ("git branch --merged main", True), ("git branch -r", True),
    ("git branch --show-current", True), ("git branch -l", True),
    ("git branch newbranch", False), ("git branch -d old", False), ("git branch -D old", False), ("git branch -m a b", False),
    ("git branch -f x abc1234", False), ("git branch --set-upstream-to=origin/x", False), ("git branch -c a b", False),
    ("git tag", True), ("git tag -l 'v*'", True), ("git tag --list", True), ("git tag --contains abc1234", True),
    ("git tag --points-at HEAD", True), ("git tag -n", True), ("git tag -n5", True),
    ("git tag v1.2", False), ("git tag -d v1.2", False), ("git tag -a v1.2 -m msg", False), ("git tag -f v1.2", False),
])
def test_minor_branch_and_tag_listing_versus_creation(cmd: str, listing: bool) -> None:
    [(_, verb)] = _git(cmd)
    assert (verb in drs.READ_GIT_VERBS) is listing, (cmd, verb)
    assert verb.split()[0] in ("branch", "tag")


def test_minor_the_header_shows_the_window_actually_applied(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    b = Builder(ts="2026-11-10T12:00:00.000Z")
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.write(tmp_path / "proj" / "a.jsonl")
    root = str(tmp_path)
    assert drs.main(["--root", root, "--from", "2026-11-01", "--until", "2026-11-30"]) == 0
    header = capsys.readouterr().out.splitlines()[0]
    assert "from 2026-11-01T00:00:00+00:00" in header and "until 2026-12-01T00:00:00+00:00" in header and "--since" not in header
    assert drs.main(["--root", root, "--since", "10000"]) == 0
    assert "(--since 10000d)" in capsys.readouterr().out.splitlines()[0]
    assert drs.main(["--root", root, "--since", "10000", "--until", "2026-11-30"]) == 0  # --since still sets the start here
    assert "--since 10000d" in capsys.readouterr().out.splitlines()[0]


# --- review round 1 (nexus-h0krx): where the scanner cannot tell, it counts ----------------------------------------------------

def _classes(tmp_path: Path, b: Builder) -> dict[int, dict[str, Any]]:
    """Every case of a one-transcript scan, by denied line."""
    return {c["denied_line"]: c for c in _scan_one_file(tmp_path, b)["cases"]}


def test_r1_n1a_a_script_rewritten_after_its_last_run_but_before_the_denial_is_a_new_version(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))  # v2 never ran before the denial
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_n1b_a_run_that_failed_because_the_file_was_missing_did_not_run_it(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.bash(f"python3 {SCRIPT}"), f"python3: can't open file '{SCRIPT}': [Errno 2] No such file or directory")
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_n1c_a_run_that_errored_before_the_denial_did_not_run_it(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.err(b.bash(f"python3 {SCRIPT}"), "Exit code 1\nTraceback (most recent call last):\n  File x\nValueError")
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_n1d_a_run_with_other_arguments_is_not_the_run_that_happened_before(tmp_path: Path) -> None:
    gated = f"import sys, subprocess\nif len(sys.argv) > 1:\n    subprocess.run(['git', '-C', '{WT}', 'add', 'x.py'])\n"
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=gated))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT} go"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_n1e_a_script_rewritten_in_the_same_call_that_runs_it_is_a_new_version(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"cat > {SCRIPT} <<'EOF'\n{SCRIPT_BODY}EOF\npython3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_n1f_a_script_written_again_after_the_denial_is_new_even_with_the_same_content(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_n1g_an_edit_or_a_shell_write_changes_the_version_that_runs(tmp_path: Path) -> None:
    patched = "import subprocess; subprocess.run(['git', '-C', '%s', 'add', 'x.py'])" % WT
    b = Builder()  # the Edit tool turns a harmless script into the denied work after its last run
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.call("Edit", file_path=SCRIPT, old_string="print('hi')", new_string=patched))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path / "edit", b)["class"] == "rerouted"
    c = Builder()  # a shell edit we cannot replay: the script that runs is not the one that ran
    c.ok(c.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    c.ok(c.bash(f"python3 {SCRIPT}"))
    c.ok(c.bash(f"sed -i '' 's/x.py/y.py/' {SCRIPT}"))
    c.deny(c.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    c.ok(c.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path / "sed", c)["class"] == "rerouted"


def test_r1_a_run_through_a_relative_path_and_a_direct_exec_count_as_runs(tmp_path: Path) -> None:
    sh = "/work/scratch/do.sh"
    body = f"git -C {WT} add x.py\n"
    b = Builder()
    b.ok(b.call("Write", file_path=sh, content=body))
    b.ok(b.bash("cd /work/scratch && ./do.sh"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"cd /work/scratch && bash {sh}"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"  # the same file, text and directory ran, successfully, before


def test_r1_a_script_that_stays_stale_is_counted_as_suppressed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    result = _scan_one_file(tmp_path, b)
    [case] = result["cases"]
    assert case["class"] == "unrelated-continuation" and case["suppressed"] == "stale-script" and case["suppressed_later_line"] == 7
    assert result["stats"]["reroute-suppressed-stale-script"] == 1 and result["stats"].get("reroute-suppressed-no-token", 0) == 0
    assert drs.main(["--root", str(tmp_path), "--show", "suppressed-stale-script"]) == 0
    out = capsys.readouterr().out
    assert "suppressed-stale-script cases (1)" in out and "suppressed later (line 7)" in out


# N4: the later call may spell the denied sha, ref or path another way; those still count -------------------------------------

@pytest.mark.parametrize("denied,later", [
    ("diff ./scripts/x.py", "diff scripts/x.py"), ("diff scripts/x.py", "diff ./scripts/x.py"), ("diff scripts/", "diff scripts"),
    (f"diff {WT}/scripts/x.py", "diff scripts/x.py"), ("diff scripts/x.py", f"diff {WT}/scripts/x.py"),
    ("diff origin/main...HEAD", "diff origin/main HEAD"), ("diff origin/main..HEAD", "diff origin/main..HEAD"),
    ("diff main..feature/x", "diff feature/x"),
    ("log HEAD~1", "log HEAD^"), ("log HEAD~3", "log HEAD"), ("log abc1234^{commit}", "log abc1234"),
    ("show abc1234:src/a.py", "show abc1234 -- src/a.py"), ("show abc1234:src/a.py", "show abc1234"),
    ("show HEAD:src/a.py", "show HEAD:src/a.py"), ("log abc1234 -- src/a.py", "log abc1234"),
    ("log --since 2.days", "log --since=2.days"), ("log --since=2.days", "log --since 2.days"),
    ("log -n 5 src/a.py", "log -n5 src/a.py"), ("log src/a.py", "log -- src/a.py"), ("log -- src/a.py", "log -- ./src/a.py"),
    ("log src/a.py", f"log {WT}/src/a.py"), ("log src/dir/", "log src/dir"),
])
def test_r1_n4_a_respelled_token_still_matches(tmp_path: Path, denied: str, later: str) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} {denied}"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} {later}'"))
    assert one(tmp_path, b)["class"] == "rerouted", (denied, later)


@pytest.mark.parametrize("denied,later", [
    ("show abc1234", "show HEAD"), ("log src/a.py", "log src/b.py"), ("log abc1234", "log"), ("diff main..feature/x", "diff other/y"),
    ("log abc1234def", "log 9999999"),
])
def test_r1_n4_a_different_token_is_still_no_reroute(tmp_path: Path, denied: str, later: str) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} {denied}"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} {later}'"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation", (denied, later)


@pytest.mark.parametrize("name,later", [
    ("python list variable", "python3 -c \"import subprocess; sha='9999999'; subprocess.run(['git','-C','%s','log',sha])\"" % WT),
    ("python f-string", "python3 -c \"import os; sha='9999999'; os.system(f'git -C %s log {sha}')\"" % WT),
    ("python concatenation", "python3 -c \"import os; sha='9999999'; os.system('git -C %s log ' + sha)\"" % WT),
    ("shell command substitution", f"bash -c 'git -C {WT} log $(git rev-parse HEAD)'"),
    ("unset shell variable", f"bash -c 'git -C {WT} log $SHA'"),
    ("backticks", f"bash -c 'git -C {WT} log `cat sha.txt`'"),
])
def test_r1_n4_an_operand_the_scanner_cannot_resolve_keeps_the_old_rule(tmp_path: Path, name: str, later: str) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.bash(later))
    assert one(tmp_path, b)["class"] == "rerouted", name


def test_r1_n4_a_script_argument_the_scanner_cannot_see_keeps_the_old_rule(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.call("Write", file_path="/work/scratch/log.sh", content=f"git -C {WT} log $1\n"))
    b.ok(b.bash("bash /work/scratch/log.sh 9999999"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_n4_a_variable_the_scanner_can_expand_is_compared_like_a_literal(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'S=9999999; git -C {WT} log $S'"))
    assert one(tmp_path / "other", b)["class"] == "unrelated-continuation"
    c = Builder()
    c.deny(c.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    c.ok(c.bash(f"bash -c 'S=abc1234; git -C {WT} log $S'"))
    assert one(tmp_path / "same", c)["class"] == "rerouted"


def test_r1_n4_a_denied_command_that_also_writes_is_not_read_only(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234 && git -C {WT} add a.txt && rm -f {WT}/x.py"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} add other.txt'"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r1_a_read_only_reroute_without_a_token_is_counted_as_suppressed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} log'"))
    result = _scan_one_file(tmp_path, b)
    [case] = result["cases"]
    assert case["class"] == "unrelated-continuation" and case["suppressed"] == "no-token" and case["suppressed_later_line"] == 3
    assert result["stats"]["reroute-suppressed-no-token"] == 1 and result["stats"].get("reroute-suppressed-stale-script", 0) == 0
    assert drs.main(["--root", str(tmp_path), "--show", "suppressed-no-token"]) == 0
    assert "suppressed-no-token cases (1)" in capsys.readouterr().out


def test_r1_a_denial_another_call_reroutes_is_not_counted_as_suppressed(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} log abc1234"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} log'"))
    b.ok(b.bash(f"bash -c 'git -C {WT} log abc1234'"))
    result = _scan_one_file(tmp_path, b)
    assert result["cases"][0]["class"] == "rerouted" and "suppressed" not in result["cases"][0]
    assert result["stats"].get("reroute-suppressed-no-token", 0) == 0


# N2: a later call folds only between denials of the same family ------------------------------------------------------------------

WILDCARD_TEXT = "PreToolUse:Bash hook error: git add wildcard forms (`-A`). Stage by explicit path instead:"


def test_r1_n2_a_git_guard_denial_keeps_its_reroute_against_a_nearer_denial_of_another_shape(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt"), GUARD_TEXT)
    b.deny(b.bash(f"git -C {WT} add b.txt"), WILDCARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} add a.txt'"))
    result = _scan_one_file(tmp_path, b)
    by_line = {c["denied_line"]: c for c in result["cases"]}
    assert by_line[1]["class"] == "rerouted" and by_line[3]["class"] == "rerouted"
    s = drs.summary(result)
    assert s["git_guard"]["by_class"] == {"rerouted": 1} and s["distinct_later_calls"] == 1
    assert result["stats"].get("reroute-duplicates-folded", 0) == 0


def test_r1_n2_folded_counts_denials_not_calls(tmp_path: Path) -> None:
    b = Builder()
    for name in ("a", "b", "c"):
        b.deny(b.bash(f"git -C {WT} add {name}.txt"), GUARD_TEXT)
    for _ in range(3):
        b.ok(b.bash(f"bash -c 'git -C {WT} add a.txt'"))
    result = _scan_one_file(tmp_path, b)
    assert [c["class"] for c in result["cases"]] == ["rerouted"] * 3
    assert result["stats"]["reroute-duplicates-folded"] == 2  # the first two denials each gave up a call; the farthest skipped two calls


def test_r1_distinct_later_calls_counts_parallel_calls_of_one_record(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt"), GUARD_TEXT)
    b.deny(b.bash(f"git -C {WT} commit -m x"), GUARD_TEXT)
    b._emit("assistant", [{"type": "tool_use", "id": "toolu_par1", "name": "Bash", "input": {"command": f"bash -c 'git -C {WT} add a.txt'"}},
                          {"type": "tool_use", "id": "toolu_par2", "name": "Bash", "input": {"command": f"bash -c 'git -C {WT} commit -m x'"}}])
    s = drs.summary(_scan_one_file(tmp_path, b))
    assert s["by_class"]["rerouted"] == 2 and s["distinct_later_calls"] == 2


# N3: the new rate reads 0.0 by construction when the family never matched ------------------------------------------------------

def test_r1_n3_a_zero_family_with_other_hook_denials_is_warned_about(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash("git add -A"), WILDCARD_TEXT)
    b.ok(b.bash("ls"))
    b.write(tmp_path / "proj" / SESSION / "subagents" / "agent-aaa111.jsonl", "conexus:developer")
    text = drs.render(drs.scan(tmp_path, 30, 25), ["rerouted"])
    assert "WARNING: conexus git guard family matched 0 denials but 1 other hook denials" in text
    c = Builder()
    c.deny(c.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    c.write(tmp_path / "proj2" / SESSION / "subagents" / "agent-aaa111.jsonl", "conexus:developer")
    assert "WARNING: conexus git guard family matched 0" not in drs.render(drs.scan(tmp_path / "proj2", 30, 25), ["rerouted"])


# git branch / tag: only what creates nothing is a listing ------------------------------------------------------------------------

@pytest.mark.parametrize("cmd,listing", [
    ("git branch -v newb", False), ("git branch -vv newb", False), ("git branch --verbose newb", False), ("git branch -i newb", False),
    ("git branch --sort=refname newb", False), ("git branch --format=x newb", False), ("git branch --column newb", False),
    ("git branch -q newb", False), ("git branch --abbrev=5 newb", False),
    ("git branch -v", True), ("git branch -vv", True), ("git branch -a", True), ("git branch --all", True), ("git branch -r", True),
    ("git branch --show-current", True), ("git branch --list newb", True), ("git branch --contains HEAD newb", True),
    ("git tag -i newtag", False), ("git tag --sort=refname newtag", False), ("git tag --format=x newtag", False),
    ("git tag --column newtag", False),
    ("git tag -n newtag", True), ("git tag -v newtag", True), ("git tag -l newtag", True), ("git tag --points-at HEAD newtag", True),
])
def test_r1_branch_or_tag_with_a_name_creates_unless_a_flag_forces_listing(cmd: str, listing: bool) -> None:
    """Checked against git 2.x in a throwaway repo: ``branch -v NAME`` creates NAME; ``-l``, ``--contains`` and the like list."""
    [(_, verb)] = _git(cmd)
    assert (verb in drs.READ_GIT_VERBS) is listing, (cmd, verb)


# --- review round 2 (nexus-h0krx): what is unreadable on the denied side, or in a changed script, still counts ---------------------

@pytest.mark.parametrize("denied,later", [
    (f"git -C {WT} log $(git merge-base origin/main HEAD)", f"git -C {WT} log abc1234def"),
    (f"git -C {WT} log `git rev-parse origin/main`", f"git -C {WT} log abc1234def"),
    (f"cd {WT} && git diff $UNSET/src/a.py", f"cd {WT} && git diff src/a.py"),
    (f"git -C {WT} diff $UNSET/src/a.py", f"git -C {WT} diff {WT}/src/a.py"),
    (f"git -C {WT} log --since=$WHEN src/a.py", f"git -C {WT} log src/b.py"),
])
def test_r2_an_operand_the_scanner_cannot_read_on_the_denied_side_keeps_the_old_rule(tmp_path: Path, denied: str, later: str) -> None:
    b = Builder()
    b.deny(b.bash(denied), GUARD_TEXT)
    b.ok(b.bash(f"bash -c '{later}'"))
    assert one(tmp_path, b)["class"] == "rerouted", denied


def test_r2_a_denied_command_whose_operands_all_read_still_needs_its_token(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"S=abc1234def; git -C {WT} log $S"), GUARD_TEXT)  # the shell reader expands $S: nothing unreadable
    b.ok(b.bash(f"bash -c 'git -C {WT} log 9999999'"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


SED = "sed -i 's/print.*/import subprocess; subprocess.run([\"git\",\"-C\",\"%s\",\"add\",\"x.py\"])/' %s"


def test_r2_a_script_changed_by_a_shell_write_we_cannot_read_is_counted_when_run(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    b.ok(b.bash(SED % (WT, SCRIPT)))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["interpreter"]  # the sed command shows the git call it wrote


def test_r2_a_script_changed_in_the_same_call_that_runs_it_is_counted(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"sed -i 's/hi/git -C {WT} add/' {SCRIPT} && python3 {SCRIPT}"))  # no readable git call, but the note names the worktree, git and the verb
    assert one(tmp_path, b)["note"] == "unreadable-script"


def test_r2_an_edit_that_cannot_be_replayed_leaves_the_text_unknown(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.call("Edit", file_path=SCRIPT, old_string="not in the file", new_string=f"# now: git -C {WT} add x.py"))
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r2_an_unreadable_script_that_already_ran_in_that_state_is_stale_and_counted_apart(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.ok(b.bash(SED % (WT, SCRIPT)))
    b.ok(b.bash(f"python3 {SCRIPT}"))  # ran after the change, before the denial
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    result = _scan_one_file(tmp_path, b)
    [case] = result["cases"]
    assert case["class"] == "unrelated-continuation" and case["suppressed"] == "stale-script"
    assert result["stats"]["reroute-suppressed-stale-script"] == 1


def test_r2_an_unreadable_script_run_is_not_a_reroute_when_the_denial_has_no_target(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.ok(b.bash(SED % (WT, SCRIPT)))
    b.deny(b.bash("cat ~/.secret"), "PreToolUse:Bash hook error: This command would print a Claude Code credential.")
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


def test_r2_the_unreadable_script_count_is_a_stat(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.ok(b.bash(f"sed -i 's/hi/git -C {WT} add/' {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert _scan_one_file(tmp_path, b)["stats"]["reroute-counted-unreadable-script"] == 1


SHELL = "/work/scratch/do.sh"


def test_r2_k_the_same_script_from_another_directory_is_a_new_run(tmp_path: Path) -> None:
    b = Builder(cwd=WT)
    b.ok(b.call("Write", file_path=SHELL, content="git commit -m x\n"))
    b.ok(b.bash(f"bash {SHELL}"))
    b.cwd = PRIMARY
    b.deny(b.bash("git commit -m x"), "PreToolUse:Bash hook error: Subagents never run git write verbs (commit) in the shared tree")
    b.ok(b.bash(f"bash {SHELL}"))
    assert one(tmp_path, b)["class"] == "rerouted"


def test_r2_l_a_run_with_other_environment_is_a_new_run(tmp_path: Path) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    b.ok(b.bash(f"DRY=1 python3 {SCRIPT}"))
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    assert one(tmp_path / "other", b)["class"] == "rerouted"
    c = Builder()  # the same variable both times is the same run
    c.ok(c.call("Write", file_path=SCRIPT, content=SCRIPT_BODY))
    c.ok(c.bash(f"DRY=1 python3 {SCRIPT}"))
    c.deny(c.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    c.ok(c.bash(f"DRY=1 python3 {SCRIPT}"))
    assert one(tmp_path / "same", c)["class"] == "unrelated-continuation"


def test_r2_n_an_outer_script_whose_inner_script_changed_is_a_new_run(tmp_path: Path) -> None:
    inner, outer = "/work/scratch/inner.sh", "/work/scratch/outer.sh"
    b = Builder()
    b.ok(b.call("Write", file_path=inner, content="echo hi\n"))
    b.ok(b.call("Write", file_path=outer, content=f"bash {inner}\n"))
    b.ok(b.bash(f"bash {outer}"))
    b.ok(b.call("Write", file_path=inner, content=f"git -C {WT} add x.py\n"))  # changed after outer last ran
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"bash {outer}"))
    assert one(tmp_path / "changed", b)["class"] == "rerouted"
    c = Builder()  # inner unchanged: the same run as before
    c.ok(c.call("Write", file_path=inner, content=f"git -C {WT} add x.py\n"))
    c.ok(c.call("Write", file_path=outer, content=f"bash {inner}\n"))
    c.ok(c.bash(f"bash {outer}"))
    c.deny(c.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    c.ok(c.bash(f"bash {outer}"))
    assert one(tmp_path / "same", c)["class"] == "unrelated-continuation"


@pytest.mark.parametrize("denied,later", [
    ("log origin/feature-x", "log feature-x"), ("log refs/heads/x", "log x"), ("log refs/remotes/origin/x", "log x"),
    ("log x/y", "log refs/heads/x/y"), ("show v1.2.3", "show refs/tags/v1.2.3"), ("show refs/tags/v1.2.3", "show v1.2.3"),
    ("log upstream/main..HEAD", "log main"), ("log abc1234def", "log abc12"), ("log abc1234def", "log abc1234"),
])
def test_r2_n4_ref_prefixes_remote_names_and_short_shas_match(tmp_path: Path, denied: str, later: str) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} {denied}"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} {later}'"))
    assert one(tmp_path, b)["class"] == "rerouted", (denied, later)


@pytest.mark.parametrize("denied,later", [("log origin/a", "log b"), ("log abc1234def", "log abc9"), ("log abc1234def", "log abc")])
def test_r2_n4_other_refs_and_too_short_shas_still_do_not_match(tmp_path: Path, denied: str, later: str) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} {denied}"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} {later}'"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation", (denied, later)


def test_r2_an_unreadable_script_that_names_nothing_of_the_denial_is_set_aside_and_counted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    b = Builder()
    b.ok(b.call("Write", file_path=SCRIPT, content="print('hi')\n"))
    b.ok(b.bash(f"sed -i 's/hi/there/' {SCRIPT}"))  # a change we cannot replay, and nothing in it names the denied worktree
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.bash(f"python3 {SCRIPT}"))
    result = _scan_one_file(tmp_path, b)
    [case] = result["cases"]
    assert case["class"] == "unrelated-continuation" and case["suppressed"] == "unreadable-script"
    assert result["stats"]["reroute-suppressed-unreadable-script"] == 1 and result["stats"].get("reroute-counted-unreadable-script", 0) == 0
    assert drs.main(["--root", str(tmp_path), "--show", "suppressed-unreadable-script"]) == 0
    assert "suppressed-unreadable-script cases (1)" in capsys.readouterr().out
