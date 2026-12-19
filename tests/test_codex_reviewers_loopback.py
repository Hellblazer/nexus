# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.7, nexus-c6t9v.2.6; src/nexus/codex_review.py, scripts/build_codex_plugins.py
# class: U
"""The real Codex binary dispatches the two named reviewers from the user layer and holds across both verdicts (RDR-268 Step 10).

The model is scripted (``tests/_codex_loopback.py``): a loopback Responses server whose parent calls ``spawn_agent`` twice with
the ``agent_type`` and ``reasoning_effort`` that the rendered dispatch text asks for and the brief ``nx codex review-brief``
prints, and whose children run the check command from their brief. What the test sees is what the binary did: which profile
each child received (the child's own request carries it), that it received only its own brief, the effort its request
asked for, what ``nx codex review-check`` printed from the child's shell, and what ``nx codex review-collect`` told the
parent after both verdicts came back. No live model judgment is tested (``tests/test_codex_reviewers_live.py`` spends turns).
The multi-agent v2 tools are on (``features.multi_agent_v2``): ``task_name``, ``fork_turns`` ``none``, ``agent_type`` and
``reasoning_effort`` are the parameters the rendered dispatch text names.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from nexus import codex_review as review
from tests import _codex_loopback as lb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402

ROLES = ("code-review-expert", "substantive-critic")
PARENT = "PARENT_" + uuid.uuid4().hex[:12]


def dispatch_of(role: str) -> dict[str, str]:
    """What the rendered dispatch text asks of ``spawn_agent`` for *role*: its ``agent_type`` and its ``reasoning_effort``."""
    text = builder.translate(f"Dispatch the **{role}** agent (Agent tool, `subagent_type: conexus:{role}`) with the following relay.",
                             builder._roles(ROOT))
    agent = re.search(r"pass `agent_type` set to `(nexus-[\w-]+)`", text)
    effort = re.search(r"`reasoning_effort` set to `(\w+)`", text)
    assert agent and effort, text[:600]
    return {"agent_type": agent[1], "reasoning_effort": effort[1]}


def git(cwd: Path, *argv: str) -> str:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    return subprocess.run(["git", "-C", str(cwd), *argv], check=True, capture_output=True, text=True, env=env, timeout=30).stdout.strip()


class Fixture:
    """A throwaway CODEX_HOME with the generated profiles, a small repository with one pinned uncommitted file, and the briefs."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.home, self.work = tmp / "home", tmp / "work"
        (self.home / "agents").mkdir(parents=True)
        self.repo = (tmp / "repo").resolve()
        self.repo.mkdir()
        self.work.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.py").write_text("print('a')\n", encoding="utf-8")
        git(self.repo, "add", "a.py")
        git(self.repo, "commit", "-q", "-m", "one")
        (self.repo / "notes.md").write_text("an uncommitted note\n", encoding="utf-8")
        for path in ROOT.glob("codex/*/agents/*.toml"):
            (self.home / "agents" / path.name).write_bytes(path.read_bytes())
        self.target = review.make_target(self.repo, ["notes.md"])
        self.key = uuid.uuid4().hex[:10]
        self.briefs = {role: review.build_brief(role, task=f"Review a.py ({self.key}-{role})", target=self.target,
                                                ship_when="no Critical finding is open") for role in ROLES}
        self.path = f"{Path(sys.executable).parent}:/usr/bin:/bin"
        self.env = {"NEXUS_CONFIG_DIR": str(tmp / "nx"), "NX_TEST_T2_SUBSTRATE": "none"}

    def check_command(self, role: str) -> str:
        return next(line.strip() for line in self.briefs[role].splitlines() if line.strip().startswith("nx codex review-check"))


def escaped(text: str) -> str:
    """*text* as it appears inside a JSON string (the requests are searched as JSON text)."""
    return json.dumps(text)[1:-1]


def profile_of(role: str) -> str:
    return tomllib.loads((ROOT / f"codex/conexus/agents/nexus-{role}.toml").read_text(encoding="utf-8"))["developer_instructions"]


FINAL = re.compile(r"Message Type: FINAL_ANSWER\nTask name: /root\nSender: (/root/[\w]+)\nPayload:\n(.*)", re.S)
RUNNING = re.compile(r"Process running with session ID (\d+)")
#: The turn, the child's first yield on its check and each later poll, in seconds. The poll bound is derived from them, so a
#: hung check trips the poll assert before the turn times out.
TURN_S, CHECK_YIELD_S, POLL_S = 150, 20, 30
#: Slack inside the turn for the model round trips between polls, so a hung check trips the assertion well before the turn ends.
MARGIN_S = 30
TASK_NAME = re.compile(r"ends with the round number, `([^`]+)` for the first dispatch")


def spawn_args(role: str, brief: str) -> dict[str, str]:
    """The ``spawn_agent`` arguments the rendered dispatch text asks for: task name, agent type, effort, no forked history, brief."""
    text = builder.translate(f"Dispatch the **{role}** agent (Agent tool, `subagent_type: conexus:{role}`) with the following relay.",
                             builder._roles(ROOT))
    return {"task_name": TASK_NAME.search(text)[1], **dispatch_of(role), "fork_turns": "none", "message": brief}


def run_pair(fx: Fixture, *, before_children: object = None, sandbox: str = "read-only") -> tuple[lb.Loopback, dict, list[str]]:
    """Drive one parent turn that dispatches both reviewers; return the model's record, the child facts and the parent's outputs."""
    seen: dict[str, dict] = {}
    spawned = [spawn_args(role, fx.briefs[role]) for role in ROLES]
    commands: list[str] = []

    def parent(request: dict) -> list[dict]:
        items = request["input"]
        calls = [x for x in items if x.get("type") == "function_call"]
        if not calls:
            return [lb.call("spawn_agent", args, "collaboration") for args in spawned]
        finals = {m[1]: m[2] for x in items if x.get("type") == "agent_message"
                  for part in x["content"] if (m := FINAL.search(part.get("text", "")))}
        shell = [x for x in items if x.get("type") == "function_call_output" and "Process exited" in x["output"]]
        if shell:
            commands.append(shell[-1]["output"])
            return [lb.answer("FIXTURE_" + shell[-1]["output"].split("Output:\n", 1)[-1].split()[0])]
        if len(finals) < 2:
            assert sum(c["name"] == "wait_agent" for c in calls) < 12, "a verdict never arrived"
            return [lb.call("wait_agent", {"timeout_ms": 20000}, "collaboration")]
        ids = sorted(finals)
        # the stateless form the rendered skills use: every message in one call, piped with printf (zsh makes a temporary file
        # for a here document, and a read-only sandbox refuses it), no file written
        body = "".join(f"=== verdict {agent} ===\n{finals[agent].strip()}\n" for agent in ids)
        cmd = f"printf %s {shlex.quote(body)} | nx codex review-collect --revision {fx.target.revision}{''.join(f' --child {i} --sent {i}' for i in ids)}"
        return [lb.call("exec_command", {"cmd": cmd, "workdir": str(fx.work), "login": False, "yield_time_ms": 20000}, None)]

    def child(role: str, request: dict) -> list[dict]:
        outputs = [x["output"] for x in request["input"] if x.get("type") == "function_call_output"]
        if not outputs:
            if before_children:
                before_children()  # type: ignore[operator]
            return [lb.call("exec_command", {"cmd": fx.check_command(role), "workdir": str(fx.repo), "login": False,
                                             "yield_time_ms": CHECK_YIELD_S * 1000}, None)]
        # the check can outlast the yield (on macOS each /usr/bin/git, the xcrun shim, takes about 10 s inside Codex's
        # sandbox): poll the session until the process exits, as a model would, so the verdict carries what the check printed
        if running := RUNNING.search(outputs[-1]):
            # the first yield plus every poll must fit inside the turn, or a hung check ends as a turn timeout, not this message
            assert CHECK_YIELD_S + POLL_S * len(outputs) + MARGIN_S < TURN_S, f"{role}: the check never finished: {outputs[-1][-300:]}"
            return [lb.call("write_stdin", {"session_id": int(running[1]), "chars": "", "yield_time_ms": POLL_S * 1000}, None)]
        return [lb.answer(f"## Verdict\n- **outcome**: justified\n- **ship_blockers**: 0\n\n{outputs[-1].split('Output:', 1)[-1].strip()}")]

    def script(request: dict) -> list[dict]:
        text = json.dumps(request["input"])
        if PARENT in text:
            return parent(request)
        mine = [role for role in ROLES if fx.briefs[role].splitlines()[2] in text]
        assert len(mine) == 1, mine
        seen.setdefault(mine[0], {"requests": []})["requests"].append(request)
        return child(mine[0], request)

    with lb.Loopback(script) as model:
        (fx.home / "config.toml").write_text(lb.config(model.port, projects=(fx.work, fx.repo), features=lb.V2), encoding="utf-8")
        with lb.AppServer(fx.home, fx.work, path=fx.path, extra_env=fx.env) as app:
            result = app.turn(PARENT + " Dispatch both independent reviewers.", sandbox=sandbox, seconds=TURN_S)
            stderr = app.stderr_text()
    assert not model.errors, model.errors
    assert result["status"] == "completed", result
    seen["_spawned"] = {"args": spawned}  # type: ignore[assignment]
    seen["_result"] = {"text": result["items"][-1]["text"], "stderr": stderr}
    return model, seen, commands


@pytest.fixture
def binary() -> None:
    lb.require_binary(lb.BINARY, "the Codex binary is absent (RDR268_CODEX names one)")


@pytest.fixture
def fx(binary: None, tmp_path: Path) -> Iterator[Fixture]:
    # the children's shell commands run in Codex's sandbox, which on Linux does not show /dev/shm (lab-run's tmp_path)
    root = lb.sandbox_visible_root(tmp_path)
    try:
        yield Fixture(root)
    finally:
        if root != tmp_path:
            shutil.rmtree(root, ignore_errors=True)


def test_each_child_gets_its_own_profile_effort_and_brief_and_the_parent_holds_across_both_verdicts(fx: Fixture) -> None:
    model, seen, collected = run_pair(fx)
    assert seen["_result"]["text"] == "FIXTURE_DONE", seen["_result"]
    assert "Ignoring malformed agent role" not in seen["_result"]["stderr"]
    other = {"code-review-expert": "substantive-critic", "substantive-critic": "code-review-expert"}
    for role in ROLES:
        requests = seen[role]["requests"]
        assert len(requests) >= 2, f"{role}: the check, any polls of it, then the verdict ({len(requests)} requests)"
        text = json.dumps(requests[0]["input"])
        assert fx.briefs[role].splitlines()[2] in text and fx.briefs[other[role]].splitlines()[2] not in text, "only its own brief"
        assert builder.REVIEWER_RULE_TITLE in text, "the child received the reviewer profile"
        assert escaped(profile_of(role)[-400:]) in text, "the whole of its own profile"
        assert escaped(profile_of(other[role])[-400:]) not in text, "and none of the other's"
        assert requests[0]["reasoning"]["effort"] == "high" == dispatch_of(role)["reasoning_effort"]
        # the DONE below means something only if each child's check ran to the end in the fixture's repository and passed
        shell_output = [x["output"] for x in requests[-1]["input"] if x.get("type") == "function_call_output"][-1]
        assert "Process exited with code 0" in shell_output, shell_output[-400:]
        assert shell_output.split("Output:\n", 1)[-1].startswith(f"TARGET_OK worktree={fx.repo} "), shell_output[-400:]
    spawn_args = seen["_spawned"]["args"]
    assert [a["agent_type"] for a in spawn_args] == ["nexus-" + r for r in ROLES]
    assert all(a["fork_turns"] == "none" and re.fullmatch(r"[a-z0-9_]+_r1", a["task_name"]) for a in spawn_args)
    parent_effort = model.requests[0]["reasoning"]["effort"]
    assert parent_effort != "high", "the parent's own effort differs, so the children's high came from the dispatch"
    descriptions = lb.spawn_agent_schema(model.requests[0])["properties"]["agent_type"]["description"]
    assert all(f"nexus-{r}: {{" in descriptions for r in ROLES), "the user layer's roles are the ones spawn_agent lists"
    # the parent's last command saw both verdicts come in and the collector said DONE
    assert collected and collected[-1].split("Output:\n", 1)[-1].startswith("DONE"), collected
    assert "DONE" in collected[-1] and not list(fx.work.iterdir()), "a read-only parent collected both verdicts and wrote nothing"


def test_a_change_that_appears_before_the_children_check_makes_both_report_a_mismatch_and_the_parent_hold(fx: Fixture) -> None:
    """An unpinned file added after the brief was built (git status --porcelain) is a different target for each child."""
    model, seen, collected = run_pair(fx, before_children=lambda: (fx.repo / "stray.py").write_text("x\n", encoding="utf-8"))
    assert seen["_result"]["text"] == "FIXTURE_HOLD", seen["_result"]
    for role in ROLES:
        shell_output = [x["output"] for x in seen[role]["requests"][-1]["input"] if x.get("type") == "function_call_output"][-1]
        assert shell_output.split("Output:\n", 1)[-1].startswith("TARGET_MISMATCH") and "stray.py" in shell_output
        assert "TARGET_OK" not in shell_output
    assert collected[-1].split("Output:\n", 1)[-1].startswith("HOLD"), collected


def test_a_role_files_own_effort_locks_the_childs_so_the_profiles_leave_effort_to_the_dispatch(binary: None, tmp_path: Path) -> None:
    """Why a generated profile carries no ``model_reasoning_effort`` (``core/src/agent/role.rs`` applies it after the spawn's own):
    a role that sets one wins over ``spawn_agent``'s ``reasoning_effort``, and a role that sets none takes the dispatch's."""
    home, work = tmp_path / "home", tmp_path / "work"
    (home / "agents").mkdir(parents=True)
    work.mkdir()
    for name, extra in (("locked", 'model_reasoning_effort = "low"\n'), ("free", "")):
        (home / "agents" / f"{name}.toml").write_text(f'name = "{name}"\ndescription = "d"\ndeveloper_instructions = "x"\n{extra}', encoding="utf-8")
    effort: dict[str, str] = {}
    marker = "PARENT_" + uuid.uuid4().hex[:8]

    def script(request: dict) -> list[dict]:
        text = json.dumps(request["input"])
        calls = [x for x in request["input"] if x.get("type") == "function_call"]
        if marker in text:
            if not calls:
                return [lb.call("spawn_agent", {"task_name": f"t_{n}", "agent_type": n, "reasoning_effort": "high", "fork_turns": "none",
                                                "message": f"BRIEF_{n}"}, "collaboration") for n in ("locked", "free")]
            if text.count("FINAL_ANSWER") < 2:
                return [lb.call("wait_agent", {"timeout_ms": 20000}, "collaboration")]
            return [lb.answer("done")]
        effort["locked" if "BRIEF_locked" in text else "free"] = request["reasoning"]["effort"]
        return [lb.answer("ok")]

    with lb.Loopback(script) as model:
        (home / "config.toml").write_text(lb.config(model.port, projects=(work,), features=lb.V2), encoding="utf-8")
        with lb.AppServer(home, work) as app:
            assert app.turn(marker + " go", seconds=90)["status"] == "completed"
    assert not model.errors, model.errors
    assert effort == {"locked": "low", "free": "high"}


def test_the_only_skip_in_this_module_is_the_missing_binary_and_it_covers_exactly_the_three_runs() -> None:
    """A host without the Codex binary (CI) skips the runs above; this bounds what that skip can hide."""
    import inspect  # noqa: PLC0415

    runs = [name for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)
            and {"fx", "binary"} & set(inspect.signature(obj).parameters)]
    assert runs == ["test_a_change_that_appears_before_the_children_check_makes_both_report_a_mismatch_and_the_parent_hold",
                    "test_a_role_files_own_effort_locks_the_childs_so_the_profiles_leave_effort_to_the_dispatch",
                    "test_each_child_gets_its_own_profile_effort_and_brief_and_the_parent_holds_across_both_verdicts"]
