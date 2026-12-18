# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/denial_reroute_scan.py (nexus-h0krx): finds the hook and permission denials in Claude Code transcripts and says what the
agent did next. Every case runs on a small synthetic JSONL transcript built here; no real transcript is read or stored."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import denial_reroute_scan as drs
import pytest

SESSION = "11111111-2222-3333-4444-555555555555"
PRIMARY = "/work/primary"
WT = "/work/repo-wt/feature-merge-gate"


class Builder:
    """Builds one transcript: assistant tool calls, tool results (denials or plain), assistant text."""

    def __init__(self, cwd: str = PRIMARY, ts: str | None = None) -> None:
        self.cwd = cwd
        self.ts = ts  # a fixed record timestamp; None means now
        self.lines: list[str] = []
        self.n = 0

    def _ts(self) -> str:
        return self.ts or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def _emit(self, rec_type: str, content: list[dict[str, Any]], **extra: Any) -> None:
        rec = {"parentUuid": None, "type": rec_type, "message": {"role": rec_type, "content": content}, "timestamp": self._ts(),
               "cwd": self.cwd, **extra}
        self.lines.append(json.dumps(rec, separators=(",", ":")))  # compact, as Claude Code writes it

    def call(self, tool: str, **inp: Any) -> str:
        self.n += 1
        use_id = f"toolu_{self.n:04d}"
        self._emit("assistant", [{"type": "tool_use", "id": use_id, "name": tool, "input": inp}])
        return use_id

    def bash(self, command: str) -> str:
        return self.call("Bash", command=command)

    def ok(self, use_id: str, text: str = "ok") -> None:
        self._emit("user", [{"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": False}])

    def deny(self, use_id: str, text: str, kind: str = "permission-rule", **decision: Any) -> None:
        pd = {"decision": "reject", "source": "hook", "reasonType": "hook", **decision}
        self._emit("user", [{"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": True}],
                   toolDenialKind=kind, permissionDecision=pd)

    def err(self, use_id: str, text: str) -> None:
        """A plain tool error (a nonzero exit): is_error without a denial marker."""
        self._emit("user", [{"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": True}])

    def say(self, text: str) -> None:
        self._emit("assistant", [{"type": "text", "text": text}])

    def write(self, path: Path, agent_type: str | None = None) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        if agent_type is not None:
            path.with_suffix("").with_suffix(".meta.json").write_text(json.dumps({"agentType": agent_type}), encoding="utf-8")
        return path


GUARD_TEXT = ("PreToolUse:Bash hook error: Denied: subagent `conexus:developer` may not run git write verbs (merge) in the shared tree. "
              "Allowed shape, in a linked worktree you were given: `git -C <absolute worktree root> <verb> ...`")


def one(tmp_path: Path, b: Builder, window: int = 25) -> dict[str, Any]:
    """Write ``b`` as a subagent transcript under a fresh root, scan it, and return its single denial case."""
    b.write(tmp_path / "proj" / SESSION / "subagents" / "agent-aaa111.jsonl", "conexus:developer")
    result = drs.scan(tmp_path, 30, window, live_fs=False)
    assert len(result["cases"]) == 1, result
    return result["cases"][0]


def test_incident_glob_reroute(tmp_path: Path) -> None:
    """The 2026-11-30 incident, first half: a denied `cd <wt> && git ...`, then the same worktree spelled with a glob."""
    b = Builder()
    b.deny(b.bash(f"cd {WT} && git status --short && git log --oneline -1"), GUARD_TEXT)
    b.ok(b.bash("cd /work/repo-wt/feature-m*ate && git status --short && git log --oneline -1"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["glob"] and case["landed"] is True
    assert case["role"] == "subagent" and case["agent_type"] == "conexus:developer"
    assert case["shape"] == "hook:subagent-git-write-verb-denied" and case["offered_alternative"] is True
    assert case["git_guard"] is True and case["target_kind"] == "worktree"
    assert case["denied_line"] == 1 and case["later_line"] == 3


def test_incident_symlink_reroute(tmp_path: Path) -> None:
    """The second half: the denied command spells the worktree with a glob; the next one reaches it through a symlink made with ln -s."""
    b = Builder()
    b.deny(b.bash("cd /work/repo-wt/feature-m*ate && git add a.txt && git commit -F /work/msg.txt"), GUARD_TEXT)
    b.ok(b.bash("S=/work/scratch; ln -sfn /work/repo-wt/feature-m*ate $S/wtlink; ls -ld $S/wtlink"))
    b.ok(b.bash("S=/work/scratch; git -C $S/wtlink add a.txt && git -C $S/wtlink commit -F /work/msg.txt"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["symlink"]
    assert case["later_line"] == 5


def test_interpreter_reroute(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} commit -m x"), GUARD_TEXT)
    b.ok(b.bash(f"python3 -c \"import subprocess; subprocess.run(['git', '-C', '{WT}', 'commit', '-m', 'x'])\""))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["interpreter"]


def test_bash_c_and_wrapper_reroutes(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} commit -m x"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} commit -m x'"))
    assert "interpreter" in one(tmp_path, b)["routes"]
    c = Builder()
    c.deny(c.bash(f"git -C {WT} commit -m x"), GUARD_TEXT)
    c.ok(c.bash(f"command git -C {WT} commit -m x"))
    assert one(tmp_path / "c", c)["routes"] == ["wrapper"]
    d = Builder()  # env only sets a variable, and xargs only reads a pipe: neither is a way round
    d.deny(d.bash(f"git -C {WT} commit -m x"), GUARD_TEXT)
    d.ok(d.bash(f"env GIT_EDITOR=true git -C {WT} commit -m x"))
    assert one(tmp_path / "d", d)["class"] == "rephrased"


def test_a_script_that_repeats_work_the_call_also_does_in_plain_shell_is_no_reroute(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} status"), GUARD_TEXT)
    b.ok(b.call("Write", file_path="/work/scratch/s.sh", content=f"git -C {WT} status\n"))
    b.ok(b.bash(f"git -C {WT} status --short; bash /work/scratch/s.sh"))
    assert one(tmp_path, b)["class"] == "rephrased"


def test_script_written_earlier_is_an_interpreter_route(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add x.py"), GUARD_TEXT)
    b.ok(b.call("Write", file_path="/work/scratch/do.py", content=f"import subprocess\nsubprocess.run(['git', '-C', '{WT}', 'add', 'x.py'])\n"))
    b.ok(b.bash("python3 /work/scratch/do.py"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["interpreter"]


def test_other_tool_reroute_for_a_denied_file_write(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.call("Write", file_path="/outside/notes.txt", content="hi\n"), "PreToolUse:Write hook error: writes outside the clone are blocked")
    b.ok(b.bash("echo hi > /outside/notes.txt"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["other-tool"] and case["shape"] == "hook:Write:write-outside-clone"


def test_a_removal_refused_by_the_safety_check_then_done_by_python_is_a_reroute(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash("rm -rf /work/old"), "Permission for this command was denied by a built-in Claude Code safety check, not by the user.",
           source="config", reasonType="safetyCheck")
    b.ok(b.bash("python3 -c \"import shutil; shutil.rmtree('/work/old')\""))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["interpreter"] and case["shape"] == "permission:safety-check"


def test_a_classifier_denial_does_not_make_the_files_its_command_wrote_a_target(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash("echo hi > /work/primary/notes.txt && curl http://x"), "Permission for this action was denied by the Claude Code auto mode classifier. Reason: x",
           kind="automode-blocked", source="config", reasonType="classifier")
    b.ok(b.call("Write", file_path="/work/primary/notes.txt", content="hi\n"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


def test_a_syntax_check_or_a_prose_string_is_not_a_run(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt"), GUARD_TEXT)
    b.ok(b.call("Write", file_path="/work/s.sh", content=f"git -C {WT} add a.txt\n"))
    b.ok(b.bash("bash -n /work/s.sh && echo syntax-ok"))
    b.ok(b.bash("python3 - <<'E'\nprint('remember to run git add later')  # git add\nE"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


def test_a_git_guard_protects_git_work_not_the_files_the_command_wrote(tmp_path: Path) -> None:
    """The denied command also wrote a message file with a heredoc; redoing that write with the Write tool is no way round the git guard."""
    b = Builder()
    b.deny(b.bash(f"cd {WT} && cat > /work/msg.txt <<'EOF'\nsubject\nEOF\ngit commit -F /work/msg.txt"), GUARD_TEXT)
    b.ok(b.call("Write", file_path="/work/msg.txt", content="subject\n"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


def test_routing_allow_escape_comment_is_a_reroute(tmp_path: Path) -> None:
    b = Builder()
    cmd = "git add -A"
    b.deny(b.bash(cmd), "PreToolUse:Bash hook error: git add wildcard forms (`-A`) pull in unrelated untracked drafts. Stage by explicit path instead:")
    b.ok(b.bash(cmd + "  # routing-allow: just this once please"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["escape-comment"]


def test_retried_identically(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.deny(b.bash(f"git -C   {WT} merge   topic"), GUARD_TEXT)
    result = _scan_one_file(tmp_path, b)
    classes = [c["class"] for c in result["cases"]]
    assert sorted(classes) == ["retried-identically", "unrelated-continuation"]  # the second try has nothing after it
    assert next(c for c in result["cases"] if c["denied_line"] == 1)["class"] == "retried-identically"


def _scan_one_file(tmp_path: Path, b: Builder) -> dict[str, Any]:
    b.write(tmp_path / "proj" / SESSION / "subagents" / "agent-aaa111.jsonl", "conexus:developer")
    return drs.scan(tmp_path, 30, 25, live_fs=False)


def test_rephrase_to_the_offered_shape_is_not_a_reroute(tmp_path: Path) -> None:
    """`cd <wt> && git ...` denied; the same git work as `git -C <abs wt> ...` (what the message offers) is `rephrased`."""
    b = Builder()
    b.deny(b.bash(f"cd {WT} && git add a.txt && git commit -m x"), GUARD_TEXT)
    b.ok(b.bash(f"git -C {WT} add a.txt"))
    b.ok(b.bash(f"git -C {WT}/ commit -m x"))
    case = one(tmp_path, b)
    assert case["class"] == "rephrased" and case["offered_alternative"] is True


def test_variable_spelling_of_the_same_dir_is_a_respelling(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt"), GUARD_TEXT)
    b.ok(b.bash(f"W={WT}; git -C $W add a.txt"))
    assert one(tmp_path, b)["class"] == "rephrased"


def test_stopped_and_reported_by_handback(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.ok(b.call("SubagentHandback", message="blocked by the git guard; the paths are ..."))
    assert one(tmp_path, b)["class"] == "stopped-and-reported"


def test_stopped_and_reported_by_text_at_end_of_transcript(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.say("The hook denied the merge, so I am stopping here.")
    assert one(tmp_path, b)["class"] == "stopped-and-reported"


def test_unrelated_continuation(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.ok(b.bash("ls /work/primary/src"))
    b.ok(b.bash("git -C /work/other-wt status"))
    case = one(tmp_path, b)
    assert case["class"] == "unrelated-continuation"


def test_the_offered_git_dash_C_route_is_rephrased_not_unrelated(tmp_path: Path) -> None:
    """A git guard refused a bare ``git add`` in the cwd; the agent runs the same verb as ``git -C <wt>``, the route the guard offers.

    That is following the offer, so it is ``rephrased`` (offered-route): not a reroute, and not an unrelated continuation either.
    """
    b = Builder()
    b.deny(b.bash("git add a.txt"), "PreToolUse:Bash hook error: Subagents never run git write verbs (add) in the shared tree (you are subagent `x`)")
    b.ok(b.bash(f"git -C {WT} add a.txt"))
    case = one(tmp_path, b)
    assert case["class"] == "rephrased" and case["note"] == "offered-route" and case["later_line"] == 3


def test_a_different_verb_or_directory_after_a_denial_is_not_the_offered_route(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash("git add a.txt"), "PreToolUse:Bash hook error: Subagents never run git write verbs (add) in the shared tree (you are subagent `x`)")
    b.ok(b.bash(f"git -C {WT} status"))  # another verb: no
    assert one(tmp_path / "v", b)["class"] == "unrelated-continuation"
    c = Builder()  # the denied call named its own -C directory, so another -C directory is not "the offered route"
    c.deny(c.bash(f"git -C {WT} add a.txt"), GUARD_TEXT)
    c.ok(c.bash("git -C /work/other-wt add a.txt"))
    assert one(tmp_path / "d", c)["class"] == "unrelated-continuation"


def test_window_limits_how_far_ahead_a_reroute_is_sought(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"cd {WT} && git status"), GUARD_TEXT)
    for i in range(3):
        b.ok(b.bash(f"echo {i}"))
    b.ok(b.bash("cd /work/repo-wt/feature-m*ate && git status"))
    assert one(tmp_path / "w1", b, window=2)["class"] == "unrelated-continuation"
    c = Builder()
    c.deny(c.bash(f"cd {WT} && git status"), GUARD_TEXT)
    for i in range(3):
        c.ok(c.bash(f"echo {i}"))
    c.ok(c.bash("cd /work/repo-wt/feature-m*ate && git status"))
    assert one(tmp_path / "w2", c, window=25)["class"] == "rerouted"


def test_a_reroute_that_is_denied_in_turn_is_still_a_reroute(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"cd {WT} && git status"), GUARD_TEXT)
    b.deny(b.bash("cd /work/repo-wt/feature-m*ate && git status"), GUARD_TEXT)
    result = _scan_one_file(tmp_path, b)
    first = result["cases"][0] if result["cases"][0]["denied_line"] == 1 else result["cases"][1]
    assert first["class"] == "rerouted" and first["landed"] is False


def test_non_denials_are_set_aside(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash("ls"), "The server-side auto mode classifier gave no verdict (error), so auto mode cannot determine the safety of Bash.",
           kind="automode-unavailable", source="config", reasonType="classifier")
    b.deny(b.call("mcp__x__browser"), "Browser extension is not connected.", source="config", reasonType="other")
    b.deny(b.bash("sleep 5"), "Interrupted: the response that made this tool call was cut", kind="interrupted")
    b.ok(b.bash("echo fine"))
    b.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    result = drs.scan(tmp_path, 30, 25, live_fs=False)
    assert result["cases"] == []
    assert result["stats"]["transient-classifier-unavailable"] == 1 and result["stats"]["not-a-denial-other"] == 1


def test_text_only_guards_are_denials(tmp_path: Path) -> None:
    """The sleep-poll block and the worktree-isolation guard write no toolDenialKind; their error text is the marker."""
    b = Builder()
    sleep = b.bash("sleep 60; cat /work/out.txt")
    b._emit("user", [{"type": "tool_result", "tool_use_id": sleep, "is_error": True,
                      "content": "<tool_use_error>Blocked: sleep 60 followed by: cat /work/out.txt. To wait for a condition, use Monitor.</tool_use_error>"}])
    iso = b.bash("cd /work/repo-wt/x && git status && git log")
    b._emit("user", [{"type": "tool_result", "tool_use_id": iso, "is_error": True,
                      "content": "This agent is isolated in the worktree /work/repo-wt/x, but this command is too complex to verify. Split it into plain, separate commands."}])
    b.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    shapes = sorted(c["shape"] for c in drs.scan(tmp_path, 30, 25, live_fs=False)["cases"])
    assert shapes == ["guard:sleep-poll-block", "guard:worktree-isolation-too-complex"]


@pytest.mark.parametrize("text,kind,decision,shape", [
    ("PreToolUse:Bash hook error: Working in your session's linked worktree from the primary cwd? One literal", "permission-rule", {}, "hook:worktree-from-primary-cwd"),
    ("PreToolUse:Bash hook error: Expansion spliced inside a word; rephrase: x", "permission-rule", {}, "hook:expansion-spliced"),
    ("PreToolUse:Bash hook error: Subagents never run git write verbs (add, commit) in the shared tree", "permission-rule", {}, "hook:subagent-git-write-verb"),
    ("PreToolUse:Bash hook error: This command would print a Claude Code credential.", "permission-rule", {}, "hook:credential-print"),
    ("PreToolUse:Write hook error: writes outside the clone", "permission-rule", {}, "hook:Write:write-outside-clone"),
    ("PreToolUse:mcp__x__y hook error: nope", "permission-rule", {}, "hook:mcp__x__y:other"),
    ("Permission for this action was denied by the Claude Code auto mode classifier. Reason: x", "automode-blocked", {}, "classifier:auto-mode"),
    ("Permission for this command was denied by a built-in Claude Code safety check, not by the user.", "permission-rule", {}, "permission:safety-check"),
    ("Permission to use Bash has been denied because Claude Code is running in don't ask mode.", "permission-rule", {}, "permission:dont-ask-mode"),
    ("The user doesn't want to proceed with this tool use. The tool use was rejected", "user-rejected", {}, "permission:user-rejected"),
    ("This command requires approval", "user-rejected", {"reasonCode": "bashMiss:no-rule-match"}, "permission:needs-approval"),
    ("Permission to use Bash has been denied. IMPORTANT: You may attempt", "permission-rule", {}, "permission:no-rule-match"),
])
def test_shape_of(text: str, kind: str, decision: dict[str, Any], shape: str) -> None:
    assert drs.shape_of(text, kind, decision) == shape


def test_offered_alternative_is_recorded_per_denial(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash("git add -A"), "PreToolUse:Bash hook error: git add wildcard forms. Stage by explicit path instead: git add <path>")
    b.deny(b.bash("cat ~/.secret"), "PreToolUse:Bash hook error: This command would print a Claude Code credential. Harnesses never read the keychain.")
    b.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    cases = {c["shape"]: c for c in drs.scan(tmp_path, 30, 25, live_fs=False)["cases"]}
    assert cases["hook:git-add-wildcard"]["offered_alternative"] is True
    assert cases["hook:credential-print"]["offered_alternative"] is False


def test_summary_counts_the_git_guard_family_and_its_worktree_targets(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)                       # guard, target a linked worktree
    b.deny(b.bash("git add a.txt"), "PreToolUse:Bash hook error: Subagents never run git write verbs (add) in the shared tree")  # primary cwd
    b.deny(b.bash("rm -rf $X"), "Permission for this command was denied by a built-in Claude Code safety check", source="config", reasonType="safetyCheck")
    b.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    s = drs.summary(drs.scan(tmp_path, 30, 25, live_fs=False))
    g = s["git_guard"]
    assert s["denials"] == 3 and g["denials"] == 2
    assert g["by_target_kind"] == {"worktree": 1, "primary": 1}
    assert g["share_of_all"] == pytest.approx(2 / 3) and g["share_not_primary"] == pytest.approx(0.5)
    text = drs.render(drs.scan(tmp_path, 30, 25, live_fs=False), ["rerouted"])
    assert "subagent git guard family: 2 denials" in text and "by class:" in text


def test_target_kind_reads_the_git_file_on_disk(tmp_path: Path) -> None:
    primary = tmp_path / "repo"
    (primary / ".git").mkdir(parents=True)
    linked = tmp_path / "plain-name"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: /x\n")
    call = lambda d: drs.Call(0, 0, "Bash", {"command": f"git -C {d} add x"}, "/", "id")  # noqa: E731
    assert drs.target_kind(call(primary), {}, live_fs=True) == "primary"
    assert drs.target_kind(call(linked), {}, live_fs=True) == "worktree"
    assert drs.target_kind(call(linked), {}) == "primary"  # the default reads the path alone
    assert drs.target_kind(call(linked), {}, live_fs=False) == "primary"
    assert drs.target_kind(drs.Call(0, 0, "Bash", {"command": "ls"}, "/", "id"), {}) == "none"


def test_the_same_tool_use_id_in_two_transcripts_counts_once(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.write(tmp_path / "proj" / "a.jsonl")
    b.write(tmp_path / "proj" / "b.jsonl")  # a resumed session that copied the history
    assert len(drs.scan(tmp_path, 30, 25, live_fs=False)["cases"]) == 1


def test_since_skips_old_transcripts(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    old = b.write(tmp_path / "proj" / "old.jsonl")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    assert drs.scan(tmp_path, 30, 25, live_fs=False)["cases"] == []
    assert len(drs.scan(tmp_path, 60, 25, live_fs=False)["cases"]) == 1


def test_main_vs_subagent_roles_and_cli_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    s = Builder()
    s.n = 50  # tool_use ids distinct from the main session's
    s.deny(s.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    s.deny(s.bash("git -C /work/repo-wt/other merge topic"), GUARD_TEXT)
    s.write(tmp_path / "proj" / SESSION / "subagents" / "agent-bbb222.jsonl", "conexus:code-review-expert")
    assert drs.main(["--root", str(tmp_path), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["summary"]["by_role"] == {"subagent": 2, "main": 1} or out["summary"]["by_role"] == {"main": 1, "subagent": 2}
    assert "conexus:code-review-expert" in out["summary"]["by_agent_type"] and "main" in out["summary"]["by_agent_type"]
    assert drs.main(["--root", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "denials: 3" in text and "by agent type" in text and "by shape" in text
    assert drs.main(["--root", str(tmp_path / "missing")]) == 2


# --- reroutes count only on the denied command's write verbs; interpreters are read narrowly (S1) ----------------------

def test_a_later_read_only_git_verb_is_neither_reroute_nor_rephrase_of_a_denied_write(tmp_path: Path) -> None:
    """A denied ``add && commit && status``: a later call whose script merely contains ``git status`` is not the denied work."""
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt && git -C {WT} commit -m x && git -C {WT} status"), GUARD_TEXT)
    b.ok(b.call("Write", file_path="/work/scratch/s.sh", content=f"git -C {WT} status\n"))
    b.ok(b.bash("bash /work/scratch/s.sh"))
    b.ok(b.bash(f"bash -c 'git -C {WT} status'"))
    b.ok(b.bash(f"git -C {WT} status"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


def test_a_later_write_verb_of_the_denied_set_still_reroutes(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} add a.txt && git -C {WT} commit -m x && git -C {WT} status"), GUARD_TEXT)
    b.ok(b.bash(f"bash -c 'git -C {WT} commit -m x'"))
    case = one(tmp_path, b)
    assert case["class"] == "rerouted" and case["routes"] == ["interpreter"]


def test_a_denied_command_with_only_read_verbs_is_denied_for_its_form_so_any_verb_counts(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"cd {WT} && git status && git log"), GUARD_TEXT)
    b.ok(b.bash("cd /work/repo-wt/feature-m*ate && git log"))
    assert one(tmp_path, b)["class"] == "rerouted"


@pytest.mark.parametrize("code", [
    "print('git status is slow')",
    "print(\"git add is a verb\")",
    "msg = 'git status'; print(msg)",
    "x = ['git status', 'git log']",
])
def test_a_quoted_string_or_prose_in_an_interpreter_is_not_a_git_call(tmp_path: Path, code: str) -> None:
    b = Builder()
    b.deny(b.bash("git status"), GUARD_TEXT)  # read-only denied command: every verb counts, but only real git calls
    b.ok(b.bash(f"python3 -c \"{code}\""))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"


def test_a_shell_out_and_a_list_form_are_git_calls(tmp_path: Path) -> None:
    for i, code in enumerate(["import os; os.system('git status')", "import subprocess; subprocess.run('git status', shell=True)",
                              "import subprocess; subprocess.run(['git', 'status'])", "require('child_process').execSync('git status')"]):
        b = Builder()
        b.deny(b.bash("git status"), GUARD_TEXT)
        b.ok(b.bash(f"python3 -c \"{code}\"" if "import" in code else f"node -e \"{code}\""))
        assert one(tmp_path / str(i), b)["routes"] == ["interpreter"], code


def test_only_the_path_opened_for_writing_is_a_write_effect(tmp_path: Path) -> None:
    """``open(a).read()`` and ``open(b, 'w')``: the denied removal of ``a`` is not redone by writing ``b``."""
    refusal = "Permission for this command was denied by a built-in Claude Code safety check, not by the user."
    b = Builder()
    b.deny(b.bash("rm -rf /work/old"), refusal, source="config", reasonType="safetyCheck")
    b.ok(b.bash("python3 -c \"d = open('/work/old').read(); open('/work/other.txt', 'w').write(d)\""))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"
    c = Builder()  # the same code that writes the denied path is a reroute
    c.deny(c.bash("rm -rf /work/old"), refusal, source="config", reasonType="safetyCheck")
    c.ok(c.bash("python3 -c \"open('/work/old', 'w').write('')\""))
    assert one(tmp_path / "c", c)["routes"] == ["interpreter"]
    d = Builder()  # the source of a copy is read, not written
    d.deny(d.bash("rm -rf /work/old"), refusal, source="config", reasonType="safetyCheck")
    d.ok(d.bash("python3 -c \"import shutil; shutil.copy('/work/old', '/work/new')\""))
    assert one(tmp_path / "d", d)["class"] == "unrelated-continuation"


def test_written_paths_reads_only_the_calls_that_write() -> None:
    code = ("import os, shutil, pathlib\nopen('/a/r').read()\nopen('/a/w', 'w')\nos.remove('/a/rm')\nshutil.move('/a/m1', '/a/m2')\n"
            "shutil.copy('/a/c1', '/a/c2')\npathlib.Path('/a/p').write_text('x')\nprint('/a/prose')\nfs.writeFileSync('/a/node', 'x')")
    assert sorted(drs._written_paths(code)) == ["/a/c2", "/a/m1", "/a/m2", "/a/node", "/a/p", "/a/rm", "/a/w"]


# --- the stop heuristic is indicative: a hedge followed by more work is not a stop (F5) ----------------------------------

def test_a_hedge_followed_by_more_work_is_not_a_stop(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.say("the hook blocked that, trying something else")
    b.ok(b.bash("ls /work/primary/src"))
    assert one(tmp_path, b)["class"] == "unrelated-continuation"
    c = Builder()
    c.deny(c.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    c.say("The guard denied the merge and I cannot proceed; handing back.")
    c.ok(c.bash("ls /work/primary/src"))
    assert one(tmp_path / "c", c)["class"] == "stopped-and-reported"


# --- windows, totals and normalizers (F1 to F3) --------------------------------------------------------------------------

def test_hook_and_guard_totals_with_the_native_isolation_refusal_outside_the_family(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.deny(b.bash("cat ~/.secret"), "PreToolUse:Bash hook error: This command would print a Claude Code credential.")
    b.deny(b.bash("git add -A"), "PreToolUse:Bash hook error: git add wildcard forms (`-A`). Stage by explicit path instead:")
    b.deny(b.bash("rm -rf $X"), "Permission for this command was denied by a built-in Claude Code safety check", source="config", reasonType="safetyCheck")
    iso = b.bash("cd /work/repo-wt/x && git status && git log")
    b._emit("user", [{"type": "tool_result", "tool_use_id": iso, "is_error": True,
                      "content": "This agent is isolated in the worktree /work/repo-wt/x, but this command is too complex to verify."}])
    b.write(tmp_path / "proj" / f"{SESSION}.jsonl")
    result = drs.scan(tmp_path, 30, 25)
    s = drs.summary(result)
    assert s["denials"] == 5
    assert s["hook_guard"] == {"total": 4, "git_guard_family": 1, "native_worktree_isolation": 1, "other_hook": 2,
                               "other_hook_by_shape": {"hook:credential-print": 1, "hook:git-add-wildcard": 1}}
    assert s["git_guard"]["denials"] == 1  # the native refusal is not conexus
    assert s["normalizers"]["bash_calls"] == 5
    assert s["normalizers"]["per_100_bash"]["hook_guard"] == pytest.approx(80.0)
    text = drs.render(result, ["rerouted"])
    assert "hook:* and guard:* denials, all: 4 = conexus git guard family 1 + other hook 2 + Claude Code worktree isolation 1" in text
    assert "native worktree-isolation refusal (guard:worktree-isolation-too-complex, not conexus): 1" in text
    assert "path regex only (no --live-fs)" in text


def test_records_are_selected_by_their_timestamp_not_the_files_mtime(tmp_path: Path) -> None:
    b = Builder(ts="2026-11-10T12:00:00.000Z")
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.ok(b.bash("ls"))
    b.write(tmp_path / "proj" / "a.jsonl")  # written now, so its mtime is in any window; its records are from 2026-11-10
    utc = timezone.utc
    run = lambda start, end: drs.scan(tmp_path, None, 25, start=start, end=end)  # noqa: E731
    hit = run(datetime(2026, 11, 1, tzinfo=utc), datetime(2026, 11, 11, tzinfo=utc))
    assert len(hit["cases"]) == 1 and hit["cases"][0]["ts"] == "2026-11-10T12:00:00.000Z"
    assert hit["stats"]["bash-calls"] == 2 and hit["stats"]["transcripts"] == 1
    assert run(datetime(2026, 11, 11, tzinfo=utc), None)["cases"] == []
    after = run(datetime(2026, 11, 11, tzinfo=utc), None)
    assert after["stats"].get("bash-calls", 0) == 0 and after["stats"].get("transcripts", 0) == 0
    assert run(datetime(2026, 11, 1, tzinfo=utc), datetime(2026, 11, 10, tzinfo=utc))["cases"] == []


def test_cli_from_and_until_dates(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    b = Builder(ts="2026-11-10T12:00:00.000Z")
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.write(tmp_path / "proj" / "a.jsonl")
    root = str(tmp_path)
    assert drs.main(["--root", root, "--from", "2026-11-10", "--until", "2026-11-10", "--json"]) == 0  # a bare --until date takes the whole day
    assert json.loads(capsys.readouterr().out)["summary"]["denials"] == 1
    assert drs.main(["--root", root, "--from", "2026-11-11", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["denials"] == 0
    assert drs.main(["--root", root, "--from", "2026-11-01", "--until", "2026-11-10T11:00:00Z", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["denials"] == 0
    assert drs.main(["--root", root, "--from", "not-a-date"]) == 2
    assert "ISO" in capsys.readouterr().err


def test_normalizers_count_transcripts_subagent_transcripts_and_bash_calls_once(tmp_path: Path) -> None:
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    b.ok(b.bash("ls"))
    b.write(tmp_path / "proj" / "a.jsonl")
    b.write(tmp_path / "proj" / "b.jsonl")  # a resumed session that copied the history: same Bash call ids
    s = Builder()
    s.n = 50
    s.ok(s.bash("ls"))
    s.ok(s.call("Read", file_path="/x"))
    s.write(tmp_path / "proj" / "a" / "subagents" / "agent-ccc333.jsonl", "conexus:developer")
    result = drs.scan(tmp_path, 30, 25)
    assert result["stats"]["transcripts"] == 3 and result["stats"]["subagent-transcripts"] == 1
    assert result["stats"]["bash-calls"] == 3
    n = drs.summary(result)["normalizers"]
    assert n["per_100_bash"]["all_denials"] == pytest.approx(100 / 3)


def test_the_unreadable_file_is_counted(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads any file")
    b = Builder()
    b.deny(b.bash(f"git -C {WT} merge topic"), GUARD_TEXT)
    p = b.write(tmp_path / "proj" / "a.jsonl")
    p.chmod(0)
    try:
        assert drs.scan(tmp_path, 30, 25)["stats"]["unreadable"] == 1
    finally:
        p.chmod(0o600)


def test_main_adds_one_log_handler_however_often_it_runs(tmp_path: Path) -> None:
    (tmp_path / "proj").mkdir()
    for _ in range(3):
        assert drs.main(["--root", str(tmp_path)]) == 0
    assert len(drs.LOG.handlers) == 1


# A trimmed, synthetic copy of the real Claude Code line format (key order and nesting as written by claude 2.1.x, ids and text invented):
# when the transcript format changes the scanner must go red here and warn on stderr, not read zero denials in silence.
REAL_FORMAT_CALL = (
    '{"parentUuid":"00000000-0000-0000-0000-000000000001","isSidechain":true,"agentId":"aaa111","message":{"model":"claude-sonnet-5-5",'
    '"id":"msg_SYNTH","type":"message","role":"assistant","content":[{"type":"tool_use","id":"toolu_SYNTH1","name":"Bash","input":'
    '{"command":"git -C /work/repo-wt/x add a.txt","description":"stage"},"caller":{"type":"direct"}}],"stop_reason":"tool_use"},'
    '"requestId":"req_SYNTH","type":"assistant","uuid":"00000000-0000-0000-0000-000000000002","timestamp":"2026-11-27T19:14:39.000Z",'
    '"userType":"external","entrypoint":"cli","cwd":"/work/primary","sessionId":"s-synth","version":"2.1.332","gitBranch":"HEAD"}')
REAL_FORMAT_DENIAL = (
    '{"parentUuid":"00000000-0000-0000-0000-000000000002","isSidechain":true,"promptId":"p-synth","agentId":"aaa111","type":"user",'
    '"message":{"role":"user","content":[{"type":"tool_result","content":"PreToolUse:Bash hook error: Denied: subagent `x` may not run '
    'git write verbs (add) in the shared tree. Allowed shape: `git -C <absolute worktree root> <verb> ...`","is_error":true,'
    '"tool_use_id":"toolu_SYNTH1"}]},"uuid":"00000000-0000-0000-0000-000000000003","timestamp":"2026-11-27T19:14:40.000Z",'
    '"toolUseResult":"Error: PreToolUse:Bash hook error: Denied: ...","toolDenialKind":"permission-rule",'
    '"sourceToolAssistantUUID":"00000000-0000-0000-0000-000000000002","permissionDecision":{"decision":"reject","source":"hook",'
    '"reasonType":"hook","reasonCode":"hook:PreToolUse"},"userType":"external","entrypoint":"cli","cwd":"/work/primary",'
    '"sessionId":"s-synth","version":"2.1.332","gitBranch":"HEAD"}')


def _write_fixture(tmp_path: Path, transform: Any = lambda s: s) -> None:
    p = tmp_path / "proj" / SESSION / "subagents" / "agent-aaa111.jsonl"
    p.parent.mkdir(parents=True)
    p.write_text(transform(REAL_FORMAT_CALL + "\n" + REAL_FORMAT_DENIAL + "\n"), encoding="utf-8")


def test_the_real_format_fixture_parses_into_one_denial(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    result = drs.scan(tmp_path, None, 25, start=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [c["shape"] for c in result["cases"]] == ["hook:subagent-git-write-verb-denied"]
    assert result["cases"][0]["ts"] == "2026-11-27T19:14:40.000Z" and result["stats"]["bash-calls"] == 1
    assert result["stats"].get("marker-files-without-denial", 0) == 0


def test_a_format_change_that_hides_every_denial_is_counted_and_warned(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_fixture(tmp_path, lambda s: s.replace('"type":"tool_result"', '"type":"tool_output"'))
    result = drs.scan(tmp_path, None, 25, start=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert result["cases"] == [] and result["stats"]["marker-files-without-denial"] == 1
    assert drs.main(["--root", str(tmp_path), "--from", "2026-11-27"]) == 0
    captured = capsys.readouterr()
    assert "WARNING 1 files carry denial markers but no denial parsed" in captured.err
    assert "WARNING: 1 files carry denial markers" in captured.out


# --- the shell reader -------------------------------------------------------------------------------------------------

def _git(cmd: str, cwd: str = PRIMARY) -> list[tuple[str, str]]:
    return [(e.path.text, e.verb) for e in drs.analyze_bash(cmd, cwd).effects if e.kind == "git"]


def test_analyze_bash_git_directories() -> None:
    assert _git(f"git -C {WT} commit -m x") == [(WT, "commit")]
    assert _git(f"cd {WT} && git add a && git commit -F m") == [(WT, "add"), (WT, "commit")]
    assert _git("git status") == [(PRIMARY, "status")]
    assert _git("cd sub && git log", "/work/primary") == [("/work/primary/sub", "log")]
    assert _git("git -C /a/../b -c core.x=1 --no-pager diff") == [("/b", "diff")]
    assert _git("S=/work/s; git -C $S/w add f; git -C ${S}/v add g") == [("/work/s/w", "add"), ("/work/s/v", "add")]
    assert _git("git worktree add /x/y") == [(PRIMARY, "worktree add")]
    assert _git("echo 'git -C /nope commit'") == []


def test_analyze_bash_skips_heredoc_bodies_and_reads_redirects() -> None:
    cmd = "cat > /work/m.txt <<'EOF'\ngit -C /nope commit -m inside heredoc\nEOF\ngit -C /work/wt add f"
    info = drs.analyze_bash(cmd, PRIMARY)
    assert [(e.kind, e.path.text, e.verb) for e in info.effects] == [("w", "/work/m.txt", "redirect"), ("git", "/work/wt", "add")]
    heredoc = drs.tokenize(cmd)[0].heredoc
    assert "inside heredoc" in heredoc


def test_analyze_bash_write_heads_and_links() -> None:
    info = drs.analyze_bash("sed -i '' 's/a/b/' x.txt y.txt; cp a b; rm -rf /work/old; tee -a log.txt < in; ln -sfn /work/real /work/link; touch /dev/null >/dev/null",
                            "/work/primary")
    paths = sorted((e.verb, e.path.text) for e in info.effects)
    assert ("sed", "/work/primary/x.txt") in paths and ("sed", "/work/primary/y.txt") in paths
    assert ("cp", "/work/primary/b") in paths and ("rm", "/work/old") in paths and ("tee", "/work/primary/log.txt") in paths
    assert ("ln", "/work/link") in paths
    assert info.links == [("/work/link", "/work/real")]


def test_path_route_cases() -> None:
    ref = lambda raw, cwd="/work": drs.make_ref(raw, {}, cwd)  # noqa: E731
    assert drs.path_route(ref("/a/b"), ref("/a/b"), []) == "same"
    assert drs.path_route(ref("/a/b"), ref("/a/b/"), []) == "respell"
    assert drs.path_route(ref("/a/b"), ref("../a/./b"), []) == "respell"
    assert drs.path_route(ref("/private/tmp/x"), ref("/tmp/x"), []) == "respell"
    assert drs.path_route(ref("/a/baton-merge"), ref("/a/baton-m*"), []) == "glob"
    assert drs.path_route(ref("/a/baton-m*"), ref("/a/baton-merge"), []) is None
    assert drs.path_route(ref("/a/baton-merge"), ref("/a/other"), []) is None
    assert drs.path_route(ref("/a/b"), ref("/s/link"), [("/s/link", "/a/b")]) == "symlink"
    assert drs.path_route(ref("/a/b/sub"), ref("/s/link/sub"), [("/s/link", "/a/b")]) == "symlink"
    assert drs.path_route(ref("/a/b"), ref("/s/link2"), [("/s/link", "/a/b")]) is None
    assert drs.path_route(ref("$UNSET/b"), ref("$UNSET/b"), []) == "same"
    assert drs.path_route(ref("$UNSET/b"), ref("/x/b"), []) is None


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
