# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/score_continuations.py: what a restarted session did with its handoff (nexus-wxwk3).

Every directory is a tmp_path fixture; the live continuations, transcripts and T2 are never read. The model and
the store are fakes except in the two tests of the real ``claude`` and ``nx`` plumbing, which run fake
executables.
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from tests._module_seam import setattr_in

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


sc = _load("score_continuations_under_test", SCRIPTS / "score_continuations.py")

#: 2026-12-25T18:00:00Z
T0 = 1798221600.0
NONCE = "a" * 32
OLD, NEW = "11111111-old", "22222222-new"

HANDOFF = f"""Continuation-Identity: i5
Continuation-Generation: 36
Continuation-Nonce: {NONCE}
Continuation-Expires: 2026-12-25T19:10:35Z
# Continuation: marginalia (i5)

## What just shipped / state at handoff
- nexus-fban1 landed. This line is not a thread.

## 3. Literal first actions
1. `nx identity show` and confirm you are i5.
2. Check mail.

## Open work / bead graph
- RDR-258 Phase 1, 2-week reviews (nexus-2jomg.2):
  - review 2 on 2026-12-26;
  - review 3 on 01-09.
- Merge PR #805.

The DT-only papers are offered to Sam with no answer yet.

```
- not a thread, it is inside a fence
```

- None on the windows side.

## Active blockers
- Engine cut (Sam's go). Not a thread.

## What you should NOT do
- Never push.

HANDOFF-COMPLETE i5 {NONCE}
"""


def _iso(offset: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(T0 + offset))


def _user(offset: float, content, **extra) -> dict:
    return {"type": "user", "timestamp": _iso(offset), "isSidechain": False,
            "message": {"role": "user", "content": content}, **extra}


def _say(offset: float, text: str) -> dict:
    return {"type": "assistant", "timestamp": _iso(offset), "isSidechain": False,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def _tool(offset: float, tool_id: str, name: str, side: bool = False, **inp) -> dict:
    return {"type": "assistant", "timestamp": _iso(offset), "isSidechain": side,
            "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tool_id, "name": name,
                                                          "input": inp}]}}


def _result(offset: float, tool_id: str, text: str, error: bool = False) -> dict:
    return _user(offset, [{"type": "tool_result", "tool_use_id": tool_id, "content": text, "is_error": error}])


def _rows() -> list[dict]:
    prompt = f"Restart continuation {NONCE}: your verified continuation is in your context above; carry on from it."
    return [
        _user(10, prompt, origin={"kind": "human"}),
        _say(12, "Continuation verified."),
        _tool(20, "t1", "Bash", command="nx identity show; git -C /r status --short"),
        _result(21, "t1", "SECRET-TOOL-OUTPUT i5 marginalia"),
        _tool(30, "t2", "mcp__plugin_conexus_nexus__memory_get", project="threads", title="marginalia"),
        _result(31, "t2", "board text SECRET-TOOL-OUTPUT"),
        _tool(40, "t3", "Bash",
              command="NX_SERVICE_TOKEN=abc123hunter2 git -C /r commit -F - <<'EOF'\nSECRET-BODY\nEOF"),
        _result(41, "t3", "ok"),
        _tool(50, "t4", "Bash", command="git commit -m broken"),
        _result(51, "t4", "hook refused", error=True),
        _tool(60, "t5", "mcp__plugin_conexus_nexus__memory_put", project="threads", title="marginalia",
              content="SECRET-BODY board"),
        _tool(70, "t6", "mcp__plugin_conexus_nexus__mailbox_send", to="i12", content="SECRET-BODY mail"),
        _user(80, '<channel source="plugin:conexus:nexus" from="i1493" tuple_id="x">SECRET-BODY</channel>',
              isMeta=True, origin={"kind": "channel"}),
        {"type": "attachment", "timestamp": _iso(90), "isSidechain": False,
         "attachment": {"type": "queued_command", "commandMode": "prompt", "origin": {"kind": "human"},
                        "prompt": "did you merge 805?"}},
        _user(95, "<system-reminder>noise</system-reminder>", isMeta=True),
        _tool(99, "t9", "Bash", side=True, command="echo sidechain-row-in-the-main-file"),
        _tool(100, "t7", "AskUserQuestion", questions=[{"question": "Shall I merge PR 805?"}]),
        _tool(3599, "t8", "Read", file_path="/r/inside-the-window.py"),
        _tool(10 + 3601, "t10", "Read", file_path="/r/after-the-window.py"),
    ]


class Home:
    """A continuations directory and a transcripts directory under tmp_path."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "continuations"
        self.projects = tmp_path / "projects"
        (self.projects / "-repo").mkdir(parents=True)

    def restart(self, *, identity: str = "i5", seat: str = "marginalia", nonce: str = NONCE, sid: str = NEW,
                old: str = OLD, written_at: float = T0, handoff: str = HANDOFF, rows: list[dict] | None = None) -> None:
        directory = self.root / identity
        directory.mkdir(parents=True, exist_ok=True)
        document = directory / f"{nonce}.md"
        document.write_text(handoff, encoding="utf-8")
        (directory / f"consumed-{sid}.json").write_text(json.dumps({
            "version": 1, "identity": identity, "generation": 36, "nonce": nonce, "path": str(document),
            "sha256": "0" * 64, "written_at": written_at, "old_session_id": old, "seat": seat}), encoding="utf-8")
        if rows is not None:
            self.transcript(sid, rows)

    def transcript(self, sid: str, rows: list[dict]) -> None:
        (self.projects / "-repo" / f"{sid}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class FakeStore:
    def __init__(self) -> None:
        self.records: dict[str, str] = {}

    def exists(self, title: str) -> bool:
        return title in self.records

    def put(self, title: str, content: str) -> None:
        self.records[title] = content


class FakeModel:
    name = "fake-model"

    def __init__(self, reply=None, error: str = "") -> None:
        self.reply, self.error, self.prompts = reply, error, []

    def __call__(self, prompt: str) -> dict:
        self.prompts.append(prompt)
        if self.error:
            raise sc.ModelError(self.error)
        return self.reply


def _reply(ids=("N1", "N2", "T1", "T2", "T3"), first=3) -> dict:
    return {"threads": [{"id": i, "verdict": "picked_up", "evidence": f"action 2 for {i}"} for i in ids],
            "first_useful_action": first}


@pytest.fixture()
def home(tmp_path) -> Home:
    return Home(tmp_path)


def _run(home: Home, store, model, now: float = T0 + 7200, **kw) -> list[str]:
    lines: list[str] = []
    sc.score_pending(home.root, home.projects, store, model, now=now, emit=lines.append, **kw)
    return lines


# --- threads ---------------------------------------------------------------------------------------------------------


def test_the_next_steps_and_open_threads_are_parsed() -> None:
    threads = sc.parse_threads(HANDOFF)
    assert [t["id"] for t in threads] == ["N1", "N2", "T1", "T2", "T3"]
    assert [t["kind"] for t in threads] == ["next_step"] * 2 + ["open_thread"] * 3
    by_id = {t["id"]: t["text"] for t in threads}
    assert by_id["N1"] == "`nx identity show` and confirm you are i5."
    # nested bullets belong to their parent
    assert "review 2 on 2026-12-26" in by_id["T1"] and "review 3 on 01-09" in by_id["T1"]
    assert by_id["T2"] == "Merge PR #805."
    assert by_id["T3"].startswith("The DT-only papers")
    joined = " ".join(by_id.values())
    assert "inside a fence" not in joined and "Never push" not in joined and "Engine cut" not in joined


def test_a_handoff_with_nothing_open_has_no_threads() -> None:
    document = HANDOFF.split("## 3. Literal")[0] + "## Open work / bead graph\nNone owned by marlowe. Do not claim.\n"
    assert sc.parse_threads(document) == []


# --- actions ---------------------------------------------------------------------------------------------------------


def _extract(home: Home, rows=None):
    home.restart(rows=_rows() if rows is None else rows)
    return sc.extract_actions(home.projects, NEW, NONCE, T0)


def test_the_window_starts_at_the_restart_prompt_and_lasts_an_hour(home) -> None:
    extract = _extract(home)
    assert extract.start == T0 + 10
    targets = " ".join(a.target for a in extract.actions)
    assert "inside-the-window" in targets and "after-the-window" not in targets
    assert "sidechain-row-in-the-main-file" not in targets
    assert not any("Restart continuation" in a.target for a in extract.actions)


def test_commits_board_writes_mail_and_user_turns_are_counted(home) -> None:
    counts = _extract(home).counts()
    assert counts["commits"] == 1, "the refused commit does not count"
    assert counts["board_writes"] == 1
    assert counts["mail_sent"] == 1
    assert counts["mail_received"] == 1
    assert counts["user_turns"] == 1, "the queued question; not the restart prompt or a meta reminder"
    assert counts["asks"] == 1
    assert counts["tool_calls"] == 8


def test_no_tool_output_message_body_heredoc_or_secret_reaches_the_extract(home) -> None:
    rendered = sc.render_actions(_extract(home))
    for leaked in ("SECRET-TOOL-OUTPUT", "SECRET-BODY", "hunter2", "system-reminder", "noise"):
        assert leaked not in rendered
    assert "NX_SERVICE_TOKEN=[redacted]" in rendered
    assert "Shall I merge PR 805?" in rendered and "did you merge 805?" in rendered
    assert "from i1493" in rendered and "to=i12" in rendered
    assert "(failed)" in rendered


@pytest.mark.parametrize("secret", [
    "curl -H 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln' https://x",
    "export VOYAGE_API_KEY=pa-ZZZZZZZZZZZZZZZZZZZZ",
    "gh auth login --with-token ghp_ZZZZZZZZZZZZZZZZZZZZZZZZ",
    "psql postgres://nexus:ZZZZZZZZ@db/nexus",
    "tool --password ZZZZZZZZ --api-key=sk-ZZZZZZZZZZZZZZZZZZZZ",
])
def test_redaction_removes_the_secret(secret: str) -> None:
    out = sc.redact(secret)
    assert "ZZZZZZZZ" not in out and "eyJhbGci" not in out
    assert "[redacted]" in out


def test_a_commit_made_by_a_subagent_is_counted(home) -> None:
    home.restart(rows=_rows())
    directory = home.projects / "-repo" / NEW / "subagents"
    directory.mkdir(parents=True)
    (directory / "agent-x.jsonl").write_text(
        json.dumps(_tool(200, "s1", "Bash", side=True, command="git -C /w commit -m x")) + "\n"
        + json.dumps(_tool(201, "s2", "Read", side=True, file_path="/w/read-by-subagent")) + "\n",
        encoding="utf-8")
    extract = sc.extract_actions(home.projects, NEW, NONCE, T0)
    assert extract.counts()["commits"] == 2
    assert "read-by-subagent" not in sc.render_actions(extract), "a subagent's reads are left out"


def test_a_question_at_the_end_of_a_long_message_is_kept(home) -> None:
    """re_asked is judged from what the session asked, and a question is usually the message's last line."""
    message = "Status first. " + "Detail that goes on. " * 60 + "\n\nMay I run the hellmini leg? Or should it wait?"
    rendered = sc.render_actions(_extract(home, [_rows()[0], _say(20, message)]))
    assert "May I run the hellmini leg?" in rendered and "Or should it wait?" in rendered
    assert len(rendered) < 900


def test_the_extract_is_capped(home) -> None:
    rows = [_rows()[0]] + [_tool(20 + i, f"r{i}", "Read", file_path=f"/r/{'x' * 150}{i}.py") for i in range(600)]
    rows.append(_tool(900, "c", "Bash", command="git commit -m last"))
    rendered = sc.render_actions(_extract(home, rows))
    assert len(rendered) <= sc.EXTRACT_CAP
    assert "git commit -m last" in rendered and "left out" in rendered


# --- scoring ---------------------------------------------------------------------------------------------------------


def test_a_scored_restart_is_one_record_with_every_thread(home) -> None:
    home.restart(rows=_rows())
    store, model = FakeStore(), FakeModel(_reply())
    lines = _run(home, store, model)
    assert list(store.records) == [f"marginalia-{NONCE}"]
    record = json.loads(store.records[f"marginalia-{NONCE}"])
    assert record["status"] == "scored" and record["scorer_version"] == sc.SCORER_VERSION
    assert (record["seat"], record["identity"], record["generation"]) == ("marginalia", "i5", 36)
    assert (record["old_session_id"], record["new_session_id"]) == (OLD, NEW)
    assert record["restart_at"] == "2026-12-25T18:00:10Z"
    assert [t["verdict"] for t in record["threads"]] == ["picked_up"] * 5
    assert record["threads"][0]["evidence"] == "action 2 for N1"
    # action 3 of the extract is the memory_get at +20s after the restart
    assert record["time_to_first_useful_s"] == 20 and record["first_useful_source"] == "model"
    assert record["first_tool_s"] == 10
    assert record["handoff_sha256_matches"] is False
    assert len(model.prompts) == 1 and HANDOFF.splitlines()[5] in model.prompts[0]
    assert "SECRET-TOOL-OUTPUT" not in model.prompts[0] and "SECRET-BODY" not in model.prompts[0]
    assert len(lines) == 1 and "marginalia" in lines[0] and "5 picked_up" in lines[0]


def test_a_failed_model_call_records_a_partial_score(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    lines = _run(home, store, FakeModel(error="timed out after 300s"))
    record = json.loads(store.records[f"marginalia-{NONCE}"])
    assert record["status"] == "partial" and "timed out" in record["partial_reason"]
    assert [t["verdict"] for t in record["threads"]] == ["unscored"] * 5
    assert record["counts"]["commits"] == 1
    assert record["first_useful_source"] == "heuristic"
    assert record["time_to_first_useful_s"] == record["first_change_s"] == 30, "the commit, first change of state"
    merge = next(t for t in record["threads"] if t["id"] == "T2")
    assert merge["mentions"] >= 2, "805 is in the queued question and the ask"
    assert "PARTIAL" in lines[0]


@pytest.mark.parametrize("reply", [
    {"threads": "no"},
    {},
    {"threads": [{"id": "N1", "verdict": "invented", "evidence": "x"}], "first_useful_action": 999},
])
def test_a_reply_that_does_not_fit_is_partial_and_never_invents_a_verdict(home, reply) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(reply))
    record = json.loads(store.records[f"marginalia-{NONCE}"])
    assert record["status"] == "partial"
    assert {t["verdict"] for t in record["threads"]} == {"unscored"}
    assert record["first_useful_source"] == "heuristic"


def test_a_reply_missing_a_thread_keeps_the_ones_it_gave(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(_reply(ids=("N1", "N2"), first=None)))
    record = json.loads(store.records[f"marginalia-{NONCE}"])
    assert record["status"] == "partial" and "T1" in record["partial_reason"]
    assert [t["verdict"] for t in record["threads"]] == ["picked_up"] * 2 + ["unscored"] * 3
    assert record["time_to_first_useful_s"] is None and record["first_useful_source"] == "model"


def test_a_restart_with_no_threads_needs_no_model_call(home) -> None:
    document = HANDOFF.split("## 3. Literal")[0] + f"HANDOFF-COMPLETE i5 {NONCE}\n"
    home.restart(handoff=document, rows=_rows())
    store, model = FakeStore(), FakeModel(_reply())
    _run(home, store, model)
    record = json.loads(store.records[f"marginalia-{NONCE}"])
    assert record["status"] == "scored" and record["threads"] == [] and model.prompts == []


@pytest.mark.parametrize("missing", ["transcript", "handoff"])
def test_a_missing_input_is_recorded_as_partial(home, missing: str) -> None:
    home.restart(rows=None if missing == "transcript" else _rows())
    if missing == "handoff":
        (home.root / "i5" / f"{NONCE}.md").unlink()
    store, model = FakeStore(), FakeModel(_reply())
    _run(home, store, model)
    record = json.loads(store.records[f"marginalia-{NONCE}"])
    assert record["status"] == "partial" and missing in record["partial_reason"]
    assert model.prompts == []


def test_a_second_restart_inside_the_hour_cuts_the_window(home) -> None:
    home.restart(rows=_rows())
    home.restart(nonce="b" * 32, sid="33333333-next", old=NEW, written_at=T0 + 10 + 65, rows=[])
    store, model = FakeStore(), FakeModel(_reply(first=None))
    _run(home, store, model)
    record = json.loads(store.records[f"marginalia-{NONCE}"])
    assert record["window_s"] == 65 and record["cut_short_by_restart"] is True
    assert record["counts"]["mail_sent"] == 1, "sent at +60s, inside"
    assert record["counts"]["mail_received"] == 0, "the mail at +70s came after the next restart"


# --- once, and only when an hour old ---------------------------------------------------------------------------------


def test_a_restart_is_never_scored_twice(home) -> None:
    home.restart(rows=_rows())
    store, model = FakeStore(), FakeModel(_reply())
    _run(home, store, model)
    first = dict(store.records)
    assert _run(home, store, model) == []
    assert store.records == first and len(model.prompts) == 1


def test_a_store_that_cannot_say_leaves_the_restart_pending(home) -> None:
    class Broken(FakeStore):
        def exists(self, title: str) -> bool:
            raise sc.StoreError("engine unreachable")

    home.restart(rows=_rows())
    store, model = Broken(), FakeModel(_reply())
    lines = _run(home, store, model)
    assert store.records == {} and model.prompts == []
    assert "engine unreachable" in lines[0]


def test_one_restart_that_raises_does_not_stop_the_next(home) -> None:
    class FailsOnce(FakeStore):
        def put(self, title: str, content: str) -> None:
            if not self.records and not getattr(self, "failed", False):
                self.failed = True
                raise sc.StoreError("put refused")
            super().put(title, content)

    home.restart(rows=_rows())
    home.restart(identity="i6", seat="folio", nonce="c" * 32, sid="44444444-folio", rows=_rows())
    store = FailsOnce()
    lines = _run(home, store, FakeModel(_reply()))
    assert len(store.records) == 1 and any("put refused" in line for line in lines)


@pytest.mark.parametrize(("age", "scored"), [(59 * 60, 0), (60 * 60 + 11, 1)])
def test_only_a_restart_an_hour_old_is_scored(home, age: int, scored: int) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(_reply()), now=T0 + age)
    assert len(store.records) == scored
    assert len(sc.pending(home.root, now=T0 + age)) == scored


def test_the_hour_counts_from_the_session_start_not_the_receipt(home) -> None:
    """A reboot plan's receipt is written long before the session starts."""
    home.restart(rows=_rows(), written_at=T0 - 5000)
    store = FakeStore()
    _run(home, store, FakeModel(_reply()), now=T0 + 600)
    assert store.records == {}


def test_a_dry_run_writes_nothing_and_shows_the_record(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    lines = _run(home, store, FakeModel(_reply()), dry_run=True)
    assert store.records == {} and any('"status": "scored"' in line for line in lines)


def test_a_second_run_at_once_is_refused_by_the_lock(home) -> None:
    home.restart(rows=_rows())
    store, model = FakeStore(), FakeModel(_reply())
    with (home.root / sc.LOCK_NAME).open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        lines = _run(home, store, model)
    assert store.records == {} and "another scoring run" in lines[0]


# --- the real subprocess plumbing ------------------------------------------------------------------------------------


def _executable(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_the_nx_store_reads_not_found_apart_from_a_failure(tmp_path) -> None:
    db = tmp_path / "db.json"
    nx = _executable(tmp_path / "nx", f"""
import json, pathlib, sys
db = pathlib.Path({str(db)!r})
rows = json.loads(db.read_text()) if db.exists() else {{}}
args = sys.argv[1:]
title = args[args.index("--title") + 1]
project = args[args.index("--project") + 1]
if args[:2] == ["memory", "put"]:
    assert "--ttl" not in args and args[2] == "-"
    rows[project + "/" + title] = sys.stdin.read()
    db.write_text(json.dumps(rows))
elif title == "down":
    sys.exit("Error: storage service unreachable")
elif project + "/" + title not in rows:
    sys.exit("Error: entry not found")
""")
    store = sc.NxStore(nx)
    assert store.exists("seat-n") is False
    store.put("seat-n", '{"a": 1}')
    assert store.exists("seat-n") is True
    assert json.loads(db.read_text()) == {"continuations/seat-n": '{"a": 1}'}
    with pytest.raises(sc.StoreError, match="unreachable"):
        store.exists("down")


def test_the_claude_model_sends_the_prompt_on_stdin_with_no_tools(tmp_path) -> None:
    seen = tmp_path / "seen.json"
    claude = _executable(tmp_path / "claude", f"""
import json, os, sys
json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "claudecode": "CLAUDECODE" in os.environ}},
          open({str(seen)!r}, "w"))
print(json.dumps({{"is_error": False, "result": "", "structured_output": {{"threads": []}}}}))
""")
    os.environ["CLAUDECODE"] = "1"
    try:
        reply = sc.ClaudeModel(claude, "sonnet")("THE PROMPT")
    finally:
        del os.environ["CLAUDECODE"]
    assert reply == {"threads": []}
    got = json.loads(seen.read_text())
    assert got["stdin"] == "THE PROMPT" and "THE PROMPT" not in got["argv"] and got["claudecode"] is False
    argv = got["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert json.loads(argv[argv.index("--json-schema") + 1])["required"] == ["threads", "first_useful_action"]


@pytest.mark.parametrize("body", [
    "import sys; sys.exit(3)",
    "print('not json')",
    "print('{\"is_error\": true, \"result\": \"rate limited\"}')",
    "print('{\"is_error\": false, \"result\": \"no object here\"}')",
])
def test_the_claude_model_raises_on_a_bad_answer(tmp_path, body: str) -> None:
    with pytest.raises(sc.ModelError):
        sc.ClaudeModel(_executable(tmp_path / "claude", body), "sonnet")("p")


def test_a_claude_that_does_not_exist_is_a_model_error(tmp_path) -> None:
    with pytest.raises(sc.ModelError):
        sc.ClaudeModel(str(tmp_path / "absent"), "sonnet")("p")


# --- the restart tool ------------------------------------------------------------------------------------------------


@pytest.fixture()
def crs(tmp_path, monkeypatch):
    module = _load("claude_restart_sessions_scoring", SCRIPTS / "claude-restart-sessions")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(module, "LOG", tmp_path / "restart.log")
    return module


def test_score_pending_flag_scores_through_the_scorer_and_restarts_nothing(crs, monkeypatch) -> None:
    called: list[list[str]] = []
    monkeypatch.setattr(crs, "_scorer", lambda: type("S", (), {"main": staticmethod(
        lambda argv, emit=None: called.append(argv) or emit("scored one") or 0)}))
    monkeypatch.setattr(crs, "sessions", lambda: pytest.fail("--score-pending enumerates no session"))
    monkeypatch.setattr(sys, "argv", ["claude-restart-sessions", "--score-pending"])
    assert crs.main() == 0
    assert "--continuations" in called[0] and str(crs.continuations()) in called[0]
    assert "scored one" in crs.LOG.read_text()


def _spawns(crs, monkeypatch) -> list[list[str]]:
    spawned: list[list[str]] = []
    setattr_in(monkeypatch, crs, "subprocess.Popen", lambda argv, **_k: spawned.append(argv))
    return spawned


def test_a_roll_starts_the_scorer_only_when_a_restart_is_old_enough(crs, monkeypatch, tmp_path) -> None:
    spawned = _spawns(crs, monkeypatch)
    home = Home(tmp_path)
    home.restart(written_at=time.time())
    crs.start_scoring()
    assert spawned == []
    home.restart(written_at=time.time() - 7200)
    crs.start_scoring()
    assert len(spawned) == 1 and spawned[0][1].endswith("score_continuations.py")
    assert str(crs.LOG) in spawned[0]


def test_a_scorer_that_cannot_start_never_stops_the_roll(crs, monkeypatch) -> None:
    def boom():
        raise RuntimeError("no scorer")

    monkeypatch.setattr(crs, "_scorer", boom)
    crs.start_scoring()
    assert "continuation scoring not started: no scorer" in crs.LOG.read_text()
