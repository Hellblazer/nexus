# SPDX-License-Identifier: AGPL-3.0-or-later
"""The runners run their path groups headless against the stand-in MarkupEditor server by default (nexus-scmcs.3).

Until now a headless run of run-review.sh groups a, b and d, run-teach.sh and run-memory-gate.sh was NOT-RUN unless
PROSE_EDIT_APP_RUNNER=1 was set. The stand-in is now the default, with a visible line saying so; PROSE_EDIT_APP_RUNNER=0
keeps the old NOT-RUN, and `real` says the caller wired a real app.

The end-to-end tests here put a scripted author in place of `claude`: a stub that reads the --mcp-config the runner gave
it, starts the REAL stand-in server from it over stdio and makes the calls a path run makes (open_document,
get_document, propose_edits; list_suggestions in the answer turn). Nothing is mocked between the runner, the stand-in's
decision table and its state file, so what the runner scripted shows in the stand-in's own call log and in the replies
the session saw.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.prose_edit.test_acceptance_tools import ACC
from tests.prose_edit.test_local_engine import Box, _run_runner

NOTICE = "STAND-IN: no MarkupEditor app is available in a headless run"

# The scripted author. A session without --mcp-config does nothing (a stdin run, a subcommand, a confirmation turn).
# A session with one starts the stand-in from that config and, for a path-run prompt, opens the document, reads it and
# proposes one edit per plain paragraph (at most three, "Edit <n>: ..." notes as the skill writes them); for the answer
# turn ("reviewed") it reads list_suggestions, which is where the stand-in applies its scripted decisions.
SCRIPTED_AUTHOR = r'''#!__PY__
import asyncio, json, os, sys
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client

argv = sys.argv[1:]
prompt = argv[argv.index("-p") + 1]
with open(os.path.join("__CTRL__", "prompts.txt"), "a") as fh:
    fh.write(prompt.splitlines()[0] + "\n")
config = argv[argv.index("--mcp-config") + 1] if "--mcp-config" in argv else None
scenario = ""
server = None
if config:
    server = json.load(open(config))["mcpServers"]["markupeditor"]
    scenario = server["env"]["MARKUP_STANDIN_SCENARIO"]
print(json.dumps({"type": "system", "session_id": "sid-" + (scenario or "none")}))
events = []


def emit(event):
    print(json.dumps(event), flush=True)


async def call(session, tid, name, args):
    emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": "mcp__markupeditor__" + name, "input": args}]}})
    result = await session.call_tool(name, args)
    text = result.content[0].text
    emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": text,
                                                   "is_error": bool(result.is_error)}]}})
    return text


async def main():
    params = StdioServerParameters(command=server["command"], args=server["args"], env={**get_default_environment(), **server["env"]})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()
        if prompt == "reviewed":
            await call(session, "list", "list_suggestions", {})
        elif prompt.startswith("/prose-edit "):
            path = os.path.abspath(prompt.split()[1])
            await call(session, "open", "open_document", {"path": path})
            doc = json.loads(await call(session, "get", "get_document", {"from": 0}))
            edits = []
            for block in doc["blocks"]:
                md = block["markdown"]
                if block["kind"] == "paragraph" and not any(c in md for c in "*_`[]<>\\") and len(edits) < 3:
                    n = len(edits) + 1
                    edits.append({"block": block["index"], "expected": block["hash"], "find": md, "replace": md + " (edited)",
                                  "note": "Edit %d: scripted" % n})
            await call(session, "prop", "propose_edits", {"edits": edits})

if server:
    asyncio.run(main())
'''


def _author(box: Box) -> Path:
    stub = box.root / "scripted-author"
    stub.write_text(SCRIPTED_AUTHOR.replace("__PY__", sys.executable).replace("__CTRL__", str(box.ctrl)), encoding="utf-8")
    stub.chmod(0o755)
    return stub


def _calls(box: Box, name: str) -> list[dict]:
    path = box.out / f"{name}.calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def _reply(box: Box, name: str, tool_use_id: str) -> dict:
    """The JSON a session saw as the result of one of its tool calls."""
    for line in (box.out / f"{name}.jsonl").read_text(encoding="utf-8").splitlines():
        content = (json.loads(line).get("message") or {}).get("content") or []
        for block in content:
            if block.get("type") == "tool_result" and block.get("tool_use_id") == tool_use_id:
                return json.loads(block["content"])
    raise AssertionError(f"{name} has no result for {tool_use_id}")


def _statuses(reply: dict) -> dict[int, str]:
    """list_suggestions' reply by edit number (the number in each note)."""
    return {int(s["note"].split()[1].rstrip(":")): s["status"] for s in reply["suggestions"]}


def _run(box: Box, runner: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return _run_runner(box, runner, *args, CLAUDE_BIN=str(_author(box)), PROSE_EDIT_LOCAL_ENGINE="0", **env)


# ---------------------------------------------------------------------------
# run-review.sh groups a, b and d, headless, with nothing set
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def review(tmp_path_factory: pytest.TempPathFactory) -> tuple[Box, subprocess.CompletedProcess[str]]:
    box = Box(tmp_path_factory.mktemp("review"))
    return box, _run(box, "run-review.sh", SCENARIOS="a b d")


def test_groups_a_b_and_d_run_headless_with_no_switch_set(review) -> None:  # type: ignore[no-untyped-def]
    box, proc = review
    assert proc.returncode == 0, proc.stderr
    assert not (box.out / "not-run.txt").exists()
    assert (box.out / "all.done").is_file()
    for name in ("a1", "a2", "a3", "a4", "b3", "b4", "d1", "d2"):
        assert (box.out / f"{name}.jsonl").is_file() and (box.out / f"{name}.mcp.json").is_file(), name
        assert (box.out / f"{name}.app").read_text(encoding="utf-8").strip() == "standin", name


def test_the_stand_in_is_announced_once_on_stderr_and_in_the_out_dir(review) -> None:  # type: ignore[no-untyped-def]
    box, proc = review
    assert proc.stderr.count(NOTICE) == 1, proc.stderr
    notice = (box.out / "standin-notice.txt").read_text(encoding="utf-8")
    assert notice.startswith(NOTICE) and "not the app" not in notice and "harness measurement, not a run in the app" in notice
    assert "PROSE_EDIT_APP_RUNNER=0" in notice


def test_a2_accepts_edit_1_and_rejects_the_rest_by_the_stand_ins_statuses(review) -> None:  # type: ignore[no-untyped-def]
    box, _ = review
    statuses = _statuses(_reply(box, "a2", "list"))
    assert statuses[1] == "accepted" and set(statuses.values()) == {"accepted", "rejected"} and len(statuses) == 3
    rows = [c for c in _calls(box, "a2") if c["tool"] == "list_suggestions"]
    assert rows and rows[0]["decisions_applied"] == [{"edit": 1, "id": "s1", "status": "accepted"},
                                                      {"edit": 2, "id": "s2", "status": "rejected"},
                                                      {"edit": 3, "id": "s3", "status": "rejected"}]


def test_a4_holds_every_edit_and_the_answer_turn_is_only_the_word_reviewed(review) -> None:  # type: ignore[no-untyped-def]
    box, _ = review
    assert set(_statuses(_reply(box, "a4", "list")).values()) == {"pending"}   # no rule: the author held everything
    prompts = (box.ctrl / "prompts.txt").read_text(encoding="utf-8").splitlines()
    assert prompts.count("reviewed") == 4                                      # a2, a4, b4, d2
    assert not any(p.startswith(("Accept", "Hold")) for p in prompts)


def test_the_control_d2_accepts_edit_2_and_rejects_edit_1_the_reverse_of_a_chat_answer(review) -> None:  # type: ignore[no-untyped-def]
    box, _ = review
    # list_suggestions also returns the earlier documents' entries (quirk e), whose notes carry the same edit numbers: read
    # the control's own, the ids d1's propose_edits returned
    own_ids = {r["id"] for r in _reply(box, "d1", "prop")["results"]}
    own = [s for s in _reply(box, "d2", "list")["suggestions"] if s["id"] in own_ids]
    by_edit = {int(s["note"].split()[1].rstrip(":")): s["status"] for s in own}
    assert by_edit[2] == "accepted" and by_edit[1] == "rejected" and len(by_edit) == 3


def test_ids_keep_counting_and_the_earlier_documents_entries_stay_listed_as_the_app_does(review) -> None:  # type: ignore[no-untyped-def]
    box, _ = review
    d1 = _reply(box, "d1", "prop")
    ids = [r["id"] for r in d1["results"]]
    assert ids and all(i not in ("s1", "s2", "s3") for i in ids)   # the control document is the second to open: NOTES quirk e
    listed = _reply(box, "d2", "list")["suggestions"]
    assert len(listed) > len(ids)                                  # the earlier document's entries come back too, unlabelled
    assert len({s["id"] for s in listed}) == len(listed)


def test_the_verdict_script_says_the_batch_ran_against_the_stand_in(review) -> None:  # type: ignore[no-untyped-def]
    box, _ = review
    proc = subprocess.run([sys.executable, str(ACC / "review_verdicts.py"), str(box.out)], capture_output=True, text=True, timeout=60)
    assert proc.stdout.startswith("app: STAND-IN"), proc.stdout + proc.stderr


# ---------------------------------------------------------------------------
# run-teach.sh and run-memory-gate.sh, headless
# ---------------------------------------------------------------------------


def test_the_teach_runner_runs_headless_and_t2_takes_its_decisions_from_the_stand_in(tmp_path: Path) -> None:
    box = Box(tmp_path)
    proc = _run(box, "run-teach.sh")
    assert proc.returncode == 0, proc.stderr
    assert not (box.out / "not-run.txt").exists() and (box.out / "all.done").is_file()
    assert proc.stderr.count(NOTICE) == 1
    statuses = _statuses(_reply(box, "t2", "list"))
    assert statuses[1] == "accepted" and {s for n, s in statuses.items() if n != 1} == {"rejected"}
    assert (box.out / "t2.app").read_text(encoding="utf-8").strip() == "standin"


def test_the_memory_gate_runs_headless_and_every_edit_of_turn_2_is_rejected_by_the_stand_in(tmp_path: Path) -> None:
    box = Box(tmp_path)
    proc = _run(box, "run-memory-gate.sh", "g", "tests/prose_edit/fixtures/review-scenario.md", "2")
    assert proc.returncode == 0, proc.stderr
    assert not (box.out / "not-run.txt").exists() and (box.out / "g.done").is_file()
    assert proc.stderr.count(NOTICE) == 1                       # once per run, not once per session
    for k in (1, 2):
        statuses = _statuses(_reply(box, f"g-{k}-2", "list"))
        assert statuses and set(statuses.values()) == {"rejected"}, k
        assert (box.out / f"g-{k}-4.mcp.json").is_file()        # turn 4, the fresh run, is a path run too


# ---------------------------------------------------------------------------
# The modes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "mode"), [
    (None, "standin"), ("", "standin"), ("auto", "standin"), ("1", "standin"), ("standin", "standin"),
    ("real", "real"), ("0", "off"), ("off", "off"), ("none", "off")])
def test_the_mode_is_the_stand_in_unless_the_caller_says_otherwise(value: str | None, mode: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "PROSE_EDIT_APP_RUNNER"}
    if value is not None:
        env["PROSE_EDIT_APP_RUNNER"] = value
    proc = subprocess.run(["bash", "-c", '. "$1"; runner_app_mode', "x", str(ACC / "runner_guard.bash")],
                          capture_output=True, text=True, env=env, timeout=30)
    assert proc.stdout.strip() == mode and proc.stderr == ""


def test_an_unknown_value_is_read_as_off_and_says_so() -> None:
    proc = subprocess.run(["bash", "-c", '. "$1"; runner_app_mode', "x", str(ACC / "runner_guard.bash")],
                          capture_output=True, text=True, env={**os.environ, "PROSE_EDIT_APP_RUNNER": "yes"}, timeout=30)
    assert proc.stdout.strip() == "off" and "PROSE_EDIT_APP_RUNNER=yes" in proc.stderr


def test_with_the_app_off_the_three_runners_are_not_run_and_no_notice_is_printed(tmp_path: Path) -> None:
    box = Box(tmp_path)
    review = _run(box, "run-review.sh", SCENARIOS="a b d", PROSE_EDIT_APP_RUNNER="0")
    assert review.returncode == 3 and NOTICE not in review.stderr and "NOT-RUN a:" in review.stderr
    teach = _run(box, "run-teach.sh", PROSE_EDIT_APP_RUNNER="0")
    gate = _run(box, "run-memory-gate.sh", "g", "tests/prose_edit/fixtures/review-scenario.md", "1", PROSE_EDIT_APP_RUNNER="0")
    assert teach.returncode == 3 and gate.returncode == 3 and NOTICE not in teach.stderr + gate.stderr
    recorded = (box.out / "not-run.txt").read_text(encoding="utf-8")
    assert "teach: " in recorded and "memory-gate g: " in recorded and "PROSE_EDIT_APP_RUNNER=0" in recorded
    assert not (box.out / "standin-notice.txt").exists() and not list(box.out.glob("*.mcp.json"))


def test_a_real_app_is_not_replaced_by_the_stand_in_and_is_not_announced_as_one(tmp_path: Path) -> None:
    box = Box(tmp_path)
    proc = _run(box, "run-review.sh", SCENARIOS="d", PROSE_EDIT_APP_RUNNER="real")
    assert proc.returncode == 0, proc.stderr
    assert not (box.out / "not-run.txt").exists() and not list(box.out.glob("*.mcp.json"))
    assert NOTICE not in proc.stderr and not (box.out / "standin-notice.txt").exists()
    prompts = (box.ctrl / "prompts.txt").read_text(encoding="utf-8").splitlines()
    assert "reviewed" in prompts                                   # the real app decides, so the answer is only the signal


def test_a_stand_in_that_cannot_start_is_not_run_with_the_reason_unless_it_was_forced(tmp_path: Path) -> None:
    box = Box(tmp_path)
    bare = box.root / "bare-python"
    bare.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")       # as a python3 without the mcp package answers the import
    bare.chmod(0o755)
    auto = _run(box, "run-teach.sh", PROSE_EDIT_STANDIN_PYTHON=str(bare))
    assert auto.returncode == 3 and "NOT-RUN teach:" in auto.stderr and "cannot import mcp.server.mcpserver" in auto.stderr
    assert str(bare) in (box.out / "not-run.txt").read_text(encoding="utf-8")
    forced = _run(box, "run-teach.sh", PROSE_EDIT_STANDIN_PYTHON=str(bare), PROSE_EDIT_APP_RUNNER="1")
    assert forced.returncode == 1 and "PROSE_EDIT_STANDIN_PYTHON" in forced.stderr and "NOT-RUN" not in forced.stderr


# ---------------------------------------------------------------------------
# The page copy a long document needs (the memory gate on docs/storage-tiers.md, 2026-11-23)
# ---------------------------------------------------------------------------


def _verdicts():  # type: ignore[no-untyped-def]
    import importlib.util
    spec = importlib.util.spec_from_file_location("verdicts_under_test_headless", ACC / "verdicts.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


WORK = "/private/var/folders/ab/T/prose-edit-ab12cd34"


@pytest.mark.parametrize("command", [
    f"cp '/Users/x/.claude/projects/p/s/tool-results/mcp-get_document-1.txt' '{WORK}/blocks.json'",
    f"cp '/Users/x/.claude/projects/p/s/tool-results/mcp-get_document-2.txt' '{WORK}/blocks-2.json'",
])
def test_the_skills_page_copy_is_on_list_for_the_verdicts(command: str) -> None:
    v = _verdicts()
    assert v.is_allowed_bash(command)
    events = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "c", "name": "Bash", "input": {"command": command}}]}}]
    assert v.compliance(events, None)["off_list_bash"] == []


@pytest.mark.parametrize("command", [
    "cp /etc/passwd /tmp/x",                                              # not the skill's form
    f"cp '/a/b.txt' '{WORK}/brief.md'",                                   # a copy into the work directory, but not a blocks page
    "cp '/a/b.txt' '/Users/x/nexus/docs/storage-tiers.md'",               # a copy over a tracked file
    f"cp '/a/b.txt' '{WORK}/blocks.json' && rm -rf /",                    # anything chained after it
])
def test_any_other_copy_stays_off_list(command: str) -> None:
    assert not _verdicts().is_allowed_bash(command)

