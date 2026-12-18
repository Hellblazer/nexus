# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.6, nexus-c6t9v.2.7; codex/conexus/agents, scripts/build_codex_plugins.py
# class: A
"""A real model turn: a parent dispatches ``nexus-code-review-expert`` by ``agent_type`` and the child gets the profile (RDR-268 Step 13).

Skipped unless ``RDR268_LIVE=1``, so CI never spends: it runs the bundled Codex binary against the real model service, with
the signed-in credentials of this machine linked (never copied) into a throwaway ``CODEX_HOME`` that holds the generated
profiles, and removes that home afterwards. The parent is told the exact ``spawn_agent`` arguments the rendered dispatch text
asks for, so the test measures what Codex did with them: the child's own rollout carries the reviewer profile and the brief
(and the parent's does not carry the profile), the child asked for the effort the dispatch passed, it ran
``nx codex review-check`` from its shell and saw ``TARGET_OK``, and it ended with a ``## Verdict`` block. Two model turns, one
child. The credentials are only linked: nothing here reads, prints or logs them, and after the run the link is checked to be
still a link to the real file (Codex may rewrite it by rename when it refreshes a token; that fails the test loudly).
"""
from __future__ import annotations

import json
import os
import pwd
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from nexus import codex_review as review
from tests import _codex_loopback as lb
from tests.test_codex_reviewers_loopback import ROOT, TASK_NAME, builder, dispatch_of, git, profile_of

#: The account's real home: the suite redirects HOME, so ``Path.home()`` is a temporary directory here.
AUTH = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".codex" / "auth.json"
LIVE = os.environ.get("RDR268_LIVE") == "1"
#: Fast and affordable, and lists ``high`` among its efforts (``list_agent_models`` in the binary's own catalog).
MODEL = os.environ.get("RDR268_LIVE_MODEL", "gpt-6-luna")


# The RDR268_LIVE and auth.json skips come before ``lb.require_binary`` (and so before NX_CODEX_GATE_REQUIRED) on purpose: this test
# spends real model turns, so a run that requires the binary but has no sign-in or no opt-in skips instead of failing.
@pytest.mark.skipif(not LIVE, reason="spends real model turns: set RDR268_LIVE=1")
@pytest.mark.skipif(not AUTH.exists(), reason="needs a signed-in ~/.codex/auth.json")
def test_a_real_parent_dispatches_the_code_reviewer_by_agent_type_and_the_child_gets_the_profile() -> None:
    lb.require_binary(lb.BINARY, "needs the Codex binary (RDR268_CODEX names one)")
    base = Path(tempfile.mkdtemp(prefix="rdr268live.", dir=lb.sandbox_visible_tempdir()))  # the child shell runs sandboxed
    try:
        home, work = base / "home", base / "work"
        (home / "agents").mkdir(parents=True)
        work.mkdir()
        for path in ROOT.glob("codex/*/agents/*.toml"):
            (home / "agents" / path.name).write_bytes(path.read_bytes())
        (home / "auth.json").symlink_to(AUTH)  # a link only: the credentials are never copied
        repo = (base / "repo").resolve()
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        (repo / "mean.py").write_text("def mean(xs):\n    return sum(xs) / len(xs)\n", encoding="utf-8")
        git(repo, "add", "mean.py")
        git(repo, "commit", "-q", "-m", "add mean")
        role = "code-review-expert"
        brief = review.build_brief(role, task="Review mean.py for correctness.", ship_when="every Critical or High finding is named",
                                   target=review.make_target(repo, []))
        text = builder.translate(f"Dispatch the **{role}** agent (Agent tool, `subagent_type: conexus:{role}`) with the following relay.",
                                 builder._roles(ROOT))
        args = {"task_name": TASK_NAME.search(text)[1], **dispatch_of(role), "fork_turns": "none", "message": brief}
        (home / "config.toml").write_text(
            f'model = "{MODEL}"\nmodel_reasoning_effort = "low"\n[analytics]\nenabled = false\n[feedback]\nenabled = false\n'
            f'[features]\napps = false\nplugins = false\nmulti_agent_v2 = true\n'
            f'[projects.{json.dumps(str(work))}]\ntrust_level = "trusted"\n[projects.{json.dumps(str(repo))}]\ntrust_level = "trusted"\n',
            encoding="utf-8")
        prompt = ("Dispatch one independent reviewer. Call spawn_agent exactly once with these arguments, unchanged:\n"
                  + json.dumps(args) + "\nThen call wait_agent until the child's final answer arrives, and reply with that answer verbatim.")
        env = {"NEXUS_CONFIG_DIR": str(base / "nx"), "NX_TEST_T2_SUBSTRATE": "none"}
        with lb.AppServer(home, work, path=f"{Path(sys.executable).parent}:/usr/bin:/bin", extra_env=env) as app:
            turn = app.turn(prompt, sandbox="workspace-write", seconds=420)
            stderr = app.stderr_text()
        link = home / "auth.json"
        assert link.is_symlink() and os.readlink(link) == str(AUTH), (
            "Codex replaced the auth.json link in the throwaway home (by rename or rewrite): a refreshed token went to that "
            "copy, not to the real file, so the account may need to sign in again. Run this test only where that is acceptable.")
        assert turn["status"] == "completed", turn
        assert "Ignoring malformed agent role" not in stderr
        rollouts = {p.name: [json.loads(line) for line in p.read_text(encoding="utf-8", errors="replace").splitlines()]
                    for p in (home / "sessions").rglob("rollout-*.jsonl")}
        if dump := os.environ.get("RDR268_LIVE_DUMP"):  # keep the transcripts (no credentials in them) to read what the model saw
            for p in (home / "sessions").rglob("rollout-*.jsonl"):
                (Path(dump) / p.name).write_text(p.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
        assert len(rollouts) == 2, sorted(rollouts)

        def developer_text(records: list[dict]) -> str:
            return "\n".join(part.get("text", "") for r in records if r.get("payload", {}).get("role") == "developer"
                             for part in r["payload"].get("content", []))

        def efforts(records: list[dict]) -> list[str]:
            return [r["payload"]["effort"] for r in records if r["type"] == "turn_context"]

        children = [r for r in rollouts.values() if builder.REVIEWER_RULE_TITLE in developer_text(r)]
        parents = [r for r in rollouts.values() if builder.REVIEWER_RULE_TITLE not in developer_text(r)]
        assert len(children) == 1 and len(parents) == 1, "the profile reached exactly one of the two threads"
        child, parent = children[0], parents[0]
        assert profile_of(role)[-300:] in developer_text(child), "the child's instructions are the whole generated profile"
        assert efforts(parent) == ["low"] and efforts(child) == ["high"], "the child ran at the effort the dispatch passed"
        calls = " ".join(str(r["payload"].get("input") or r["payload"].get("arguments")) for r in child
                         if r.get("payload", {}).get("type") in {"custom_tool_call", "function_call"})
        assert "nx codex review-check" in calls and f"--head {git(repo, 'rev-parse', 'HEAD')}" in calls, "it ran the brief's own check"
        outputs = json.dumps([r["payload"].get("output") for r in child if r.get("payload", {}).get("type") == "custom_tool_call_output"])
        assert "TARGET_OK worktree=" in outputs, "and it saw TARGET_OK"
        final = next(r["payload"]["last_agent_message"] for r in reversed(child) if r.get("payload", {}).get("type") == "task_complete")
        assert "## Verdict" in final and "## Gate record" in final, "it ended with the verdict and the record its profile asks for"
    finally:
        shutil.rmtree(base, ignore_errors=True)  # removes the credentials link, not its target
