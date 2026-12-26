# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/score_continuations.py: what a restarted session did with its handoff (nexus-wxwk3).

Every directory is a tmp_path fixture; the live continuations, transcripts and T2 are never read. The model and
the store are fakes except in the two tests of the real ``claude`` and ``nx`` plumbing, which run fake
executables.
"""
from __future__ import annotations

import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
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

- None.

- None of the PRs are merged: merge #806.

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
                old: str = OLD, written_at: float = T0, handoff: str = HANDOFF, rows: list[dict] | None = None,
                sha256: str = "") -> None:
        directory = self.root / identity
        directory.mkdir(parents=True, exist_ok=True)
        document = directory / f"{nonce}.md"
        document.write_text(handoff, encoding="utf-8")
        (directory / f"consumed-{sid}.json").write_text(json.dumps({
            "version": 1, "identity": identity, "generation": 36, "nonce": nonce, "path": str(document),
            "sha256": sha256 or hashlib.sha256(document.read_bytes()).hexdigest(), "written_at": written_at,
            "old_session_id": old, "seat": seat}), encoding="utf-8")
        if rows is not None:
            self.transcript(sid, rows)

    def transcript(self, sid: str, rows: list[dict]) -> None:
        (self.projects / "-repo" / f"{sid}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class FakeStore:
    def __init__(self) -> None:
        self.records: dict[str, str] = {}

    def get(self, title: str) -> str | None:
        return self.records.get(title)

    def put(self, title: str, content: str) -> None:
        self.records[title] = content

    def board(self, seat: str) -> tuple[str, float] | None:
        return None


IDS = ("N1", "N2", "T1", "T2", "T3", "T4")
#: What the classifier says about HANDOFF's items.
CLASSES = {"N1": "startup", "N2": "startup", "T1": "wait", "T2": "work", "T3": "wait", "T4": "work"}


def _classes(classes=CLASSES, after=None) -> dict:
    return {"threads": [{"id": i, "class": c, "after": (after or {}).get(i, [])} for i, c in classes.items()]}


def _judged(verdicts=None, actions=None) -> dict:
    verdicts = {**{"N1": "picked_up", "N2": "picked_up", "T1": "held", "T2": "picked_up", "T3": "held",
                   "T4": "dropped"}, **(verdicts or {})}
    return {"threads": [{"id": i, "verdict": v, "evidence": f"action 2 for {i}",
                         "actions": (actions or {}).get(i, [])} for i, v in verdicts.items()]}


class FakeModel:
    """Answers the classification and the judging call; either can be made to fail."""

    name = "fake-model"

    def __init__(self, judged=None, classes=None, error: str = "", classify_error: str = "") -> None:
        self.judged = _judged() if judged is None else judged
        self.classes = _classes() if classes is None else classes
        self.error, self.classify_error = error, classify_error
        self.prompts: list[str] = []
        self.judge_calls = 0

    def __call__(self, prompt: str, schema: dict) -> dict:
        self.prompts.append(prompt)
        if "class" in schema["properties"]["threads"]["items"]["properties"]:
            if self.classify_error:
                raise sc.ModelError(self.classify_error)
            return self.classes
        self.judge_calls += 1
        if self.error:
            raise sc.ModelError(self.error)
        return self.judged


@pytest.fixture()
def home(tmp_path) -> Home:
    return Home(tmp_path)


def _run(home: Home, store, model, now: float = T0 + 7200, **kw) -> list[str]:
    lines: list[str] = []
    sc.score_pending(home.root, home.projects, store, model, now=now, emit=lines.append, **kw)
    return lines


def _record(store: FakeStore) -> dict:
    return json.loads(store.records[f"marginalia-{NONCE}"])


def _rows_of(record: dict) -> dict[str, dict]:
    return {t["id"]: t for t in record["threads"]}


# --- threads ---------------------------------------------------------------------------------------------------------


def test_the_next_steps_and_open_threads_are_parsed() -> None:
    threads = sc.parse_threads(HANDOFF)
    assert [t["id"] for t in threads] == list(IDS)
    assert [t["kind"] for t in threads] == ["next_step"] * 2 + ["open_thread"] * 4
    by_id = {t["id"]: t["text"] for t in threads}
    assert by_id["N1"] == "`nx identity show` and confirm you are i5."
    # nested bullets belong to their parent
    assert "review 2 on 2026-12-26" in by_id["T1"] and "review 3 on 01-09" in by_id["T1"]
    assert by_id["T2"] == "Merge PR #805."
    assert by_id["T3"].startswith("The DT-only papers")
    assert by_id["T4"] == "None of the PRs are merged: merge #806.", "only a bare 'None.' is no item"
    joined = " ".join(by_id.values())
    assert "inside a fence" not in joined and "Never push" not in joined and "Engine cut" not in joined


@pytest.mark.parametrize("bare", ["None.", "None", "- none.", "Nothing.", "N/A"])
def test_a_handoff_with_nothing_open_has_no_threads(bare: str) -> None:
    document = HANDOFF.split("## 3. Literal")[0] + f"## Open work / bead graph\n{bare}\n"
    assert sc.parse_threads(document) == []


def test_a_line_that_starts_with_none_and_says_something_is_kept() -> None:
    document = HANDOFF.split("## 3. Literal")[0] + "## Open work / bead graph\nNone owned here. Do not claim them.\n"
    assert [t["text"] for t in sc.parse_threads(document)] == ["None owned here. Do not claim them."]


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
    assert counts["commits"] == 1, "a single refused command made no commit"
    assert counts["failed_calls"] == 1
    assert counts["board_writes"] == 1
    assert counts["mail_sent"] == 1
    assert counts["mail_received"] == 1
    assert counts["user_turns"] == 1, "the queued question; not the restart prompt or a meta reminder"
    assert counts["ask_user_question_calls"] == 1
    assert counts["tool_calls"] == 8


def test_a_failed_compound_command_keeps_its_counts_and_is_marked(home) -> None:
    rows = [_rows()[0],
            _tool(20, "c1", "Bash", command="git commit -m one && nx mailbox send i1 x; false"),
            _result(21, "c1", "exit 1", error=True),
            _tool(30, "c2", "mcp__plugin_conexus_nexus__memory_put", project="threads", title="x"),
            _result(31, "c2", "refused", error=True)]
    extract = _extract(home, rows)
    counts = extract.counts()
    assert (counts["commits"], counts["mail_sent"], counts["board_writes"]) == (1, 1, 0)
    assert extract.in_failed_calls() == {"commits": 1, "board_writes": 0, "mail_sent": 1}
    assert "(failed)" in sc.render_actions(extract)


def test_a_system_reminder_in_a_user_turn_is_cut_out(home) -> None:
    rows = [_rows()[0],
            _user(20, "<system-reminder>\nREMINDER-TEXT\n</system-reminder>\nplease merge 806",
                  origin={"kind": "human"}),
            _user(30, "<system-reminder>only a reminder</system-reminder>", origin={"kind": "human"})]
    extract = _extract(home, rows)
    assert extract.counts()["user_turns"] == 1
    assert "please merge 806" in sc.render_actions(extract) and "REMINDER" not in sc.render_actions(extract)


def test_no_tool_output_message_body_heredoc_or_secret_reaches_the_extract(home) -> None:
    rendered = sc.render_actions(_extract(home))
    for leaked in ("SECRET-TOOL-OUTPUT", "SECRET-BODY", "hunter2", "system-reminder", "noise"):
        assert leaked not in rendered
    assert "NX_SERVICE_TOKEN=[redacted]" in rendered
    assert "Shall I merge PR 805?" in rendered and "did you merge 805?" in rendered
    assert "from i1493" in rendered and "to=i12" in rendered
    assert "(failed)" in rendered


@pytest.mark.parametrize("command", [
    "login 'Zq9SecretZq9'",
    'curl -d "body with Zq9SecretZq9 inside" https://x',
    "cat <<< Zq9SecretZq9",
    'cat <<< "Zq9 Zq9SecretZq9"',
    "cat <<EOF\nZq9SecretZq9\nEOF",
    "cat <<\\EOF > f\nZq9SecretZq9\nEOF",
    "cat <<'END-OF'\nZq9SecretZq9\nEND-OF",
    'cat <<-"END.OF"\n\tZq9SecretZq9\n\tEND.OF',
    "git commit -m \"$(cat <<'EOF'\nsays \"Zq9SecretZq9\" here\nEOF\n)\"",
    "printf $'it\\'s Zq9SecretZq9\\n'",
    "echo hi # Zq9SecretZq9",
    'echo "first line\nZq9SecretZq9"',
    'echo "$(printf "Zq9SecretZq9")"',
    "echo `echo Zq9SecretZq9`",
    "echo 'unterminated Zq9SecretZq9",
])
def test_no_literal_of_a_command_line_reaches_the_extract(home, command: str) -> None:
    rendered = sc.render_actions(_extract(home, [_rows()[0], _tool(20, "b", "Bash", command=command)]))
    assert "Zq9SecretZq9" not in rendered
    assert "Bash: " in rendered


def test_a_command_the_user_typed_loses_its_literals_and_its_output_is_left_out(home) -> None:
    rows = [_rows()[0], _user(20, "<bash-input>login 'Zq9SecretZq9' --now</bash-input>"),
            _user(21, "<bash-stdout>Zq9SecretZq9</bash-stdout><bash-stderr></bash-stderr>")]
    rendered = sc.render_actions(_extract(home, rows))
    assert "Zq9SecretZq9" not in rendered and "login '…' --now" in rendered


def test_the_command_around_a_literal_is_kept(home) -> None:
    command = "git -C /r commit -F - <<\\EOF && nx memory put - --project \"threads\" -t 'x y' <<'B-1'\na\nEOF\nb\nB-1"
    extract = _extract(home, [_rows()[0], _tool(20, "b", "Bash", command=command)])
    assert extract.counts()["commits"] == 1 and extract.counts()["board_writes"] == 1
    assert "git -C /r commit" in sc.render_actions(extract)


def test_a_commit_named_only_inside_a_literal_is_not_counted(home) -> None:
    extract = _extract(home, [_rows()[0], _tool(20, "b", "Bash", command="grep -rn 'git commit' docs")])
    assert extract.counts()["commits"] == 0


S = "Zq9SecretZq9"
#: One secret per pattern, as it could sit in any collected text.
SECRET_FORMS = {
    "yaml colon": f"password: {S}",
    "quoted json key": f'"api_key": "{S}"',
    "quoted value with spaces": f'PASSWORD="correct {S} horse"',
    "single quoted with spaces": f"client_secret='a {S} b'",
    "db pass": f"DB_PASS={S}",
    "bare key": f"KEY={S}",
    "bare auth": f"AUTH={S}",
    "env token": f"NX_SERVICE_TOKEN={S}",
    "api key header": f"X-API-Key: {S}",
    "authorization apikey": f"Authorization: ApiKey {S}",
    "authorization bearer": f"Authorization: Bearer {S}",
    "authorization unknown scheme": f"Authorization: Custom-V4 Credential={S}",
    "cookie header": f"Cookie: session={S}",
    "bare bearer": f"sent bearer {S}AbCd1234 to it",
    "long user flag": f"--user admin:{S}",
    "short user flag": f"-u admin:{S}",
    "quoted user flag": f'-u "admin:pa ss {S}"',
    "api_key flag": f"--api_key {S}",
    "password flag": f"--password={S}",
    "token as url user": f"https://{S}@github.com/o/r.git",
    "url password": f"postgres://nexus:{S}@db/nexus",
    "url password with an at": f"postgres://nexus:p@{S}@db/nexus",
    "url query": f"https://x.example/cb?access_token={S}&a=1",
    "url signature": f"https://x.example/o?X-Amz-Signature={S}",
    "sk prefix": f"sk-{S}{S}",
    "voyage prefix": f"pa-{S}{S}",
    "github prefix": f"ghp_{S}{S}",
    "gitlab prefix": f"glpat-{S}{S}",
    "hugging face prefix": f"hf_{S}{S}",
    "google prefix": f"AIza{S}{S}",
    "aws temporary": f"ASIA{S.upper()}",
    "aws key id": f"AKIA{S.upper()}",
    "jwt": f"eyJ{S}.eyJ{S}.{S}",
    "pem": f"-----BEGIN PRIVATE KEY-----\nMIIE{S}\n\n{S}\n-----END PRIVATE KEY-----",
    "pem cut off": f"-----BEGIN RSA PRIVATE KEY-----\nMIIE{S}",
    "prose": f"the password {S} works",
    "json inside a string": f'{{\\"api_key\\": \\"{S}\\"}}',
    "markdown bold label": f"**Password:** {S}",
    "is prose": f"the token is {S}",
    "table cell": f"| password | {S} |",
    "arrow": f"secret -> {S}",
    "api key in words": f"the api key {S}",
    "sshpass": f"sshpass -p {S} ssh h",
    "mysql attached": f"mysql -u root -p{S} db",
}


@pytest.mark.parametrize("form", SECRET_FORMS.values(), ids=SECRET_FORMS.keys())
def test_a_secret_planted_anywhere_reaches_neither_a_prompt_nor_the_record(home, form: str) -> None:
    """Every point where text is collected: a handoff thread, another handoff section, the session's message, a
    user turn, mail, a question, a tool argument, a command line and the model's evidence."""
    handoff = HANDOFF.replace("- Merge PR #805.", f"- Merge PR #805. Login: {form}").replace(
        "- Never push.", f"- Never push. {form}")
    rows = [_rows()[0],
            _say(20, f"Using {form}"),
            _user(30, f"try {form}", origin={"kind": "human"}),
            _user(35, f'<channel source="x" from="{S[:3]}">{form}</channel>', isMeta=True, origin={"kind": "channel"}),
            _tool(40, "q", "AskUserQuestion", questions=[{"question": f"Is {form} right?"}]),
            _tool(50, "g", "Grep", pattern=form),
            _tool(55, "a", "Agent", description=f"use {form}"),
            _tool(60, "b", "Bash", command=f"tool {form}")]
    home.restart(handoff=handoff, rows=rows)
    judged = _judged(actions={"T2": [1, 2, 3, 4, 5, 6, 7]})
    judged["threads"][0]["evidence"] = f"saw {form}"
    store, model = FakeStore(), FakeModel(judged)
    lines = _run(home, store, model)
    for where, text in [("classify prompt", model.prompts[0]), ("judge prompt", model.prompts[1]),
                        ("record", store.records[f"marginalia-{NONCE}"]), ("lines", "\n".join(lines))]:
        assert S not in text and S.upper() not in text, where


def test_a_model_error_that_quotes_a_secret_is_redacted(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    lines = _run(home, store, FakeModel(error=f"401 for Authorization: Bearer {S}"))
    assert S not in store.records[f"marginalia-{NONCE}"] and S not in "\n".join(lines)


def test_only_the_thread_sections_of_the_handoff_reach_the_model(home) -> None:
    home.restart(rows=_rows())
    model = FakeModel()
    _run(home, FakeStore(), model)
    for prompt in model.prompts:
        assert "Merge PR #805." in prompt
        for other in ("This line is not a thread", "Never push", "Engine cut", "Continuation-Nonce"):
            assert other not in prompt


@pytest.mark.parametrize("plain", ["keyboard: qwerty", "the author: Sam", "passed: 12 tests", "see token endpoint",
                                   "the token is expired", "the key nexus-wxwk3 row", "mkdir -p build9output"])
def test_redaction_leaves_ordinary_words(plain: str) -> None:
    assert sc.redact(plain) == plain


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
    assert "git commit -m …" in rendered and "left out" in rendered


# --- scoring ---------------------------------------------------------------------------------------------------------


def test_a_scored_restart_is_one_record_that_can_be_audited(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    model = FakeModel(_judged(actions={"N1": [2], "T2": [4, 2]}))
    lines = _run(home, store, model)
    assert list(store.records) == [f"marginalia-{NONCE}"]
    record = _record(store)
    assert record["status"] == "scored" and record["retry"] is False
    assert record["scorer_version"] == sc.SCORER_VERSION == "6"
    assert (record["seat"], record["identity"], record["generation"]) == ("marginalia", "i5", 36)
    assert (record["old_session_id"], record["new_session_id"]) == (OLD, NEW)
    assert record["restart_at"] == "2026-12-25T18:00:10Z"
    document = home.root / "i5" / f"{NONCE}.md"
    assert record["handoff_path"] == str(document)
    assert record["handoff_sha256"] == hashlib.sha256(document.read_bytes()).hexdigest()
    assert record["handoff_sha256_matches"] is True
    threads = _rows_of(record)
    assert [threads[i]["class"] for i in IDS] == ["startup", "startup", "wait", "work", "wait", "work"]
    assert threads["T2"]["text"] == "Merge PR #805." and "Merge PR #805." in model.prompts[1]
    assert threads["T2"]["evidence"] == "action 2 for T2"
    assert [line.split()[0] for line in threads["T2"]["cited"]] == ["2", "4"]
    assert threads["T2"]["cited"][0] == "2 +10s Bash: nx identity show; git -C /r status --short"
    assert record["tally"] == {"startup": {"picked_up": 2}, "work": {"picked_up": 1, "dropped": 1},
                               "wait": {"held": 2}, "constraint": {}}
    assert len(model.prompts) == 2 and "Continuation verified" not in model.prompts[0]
    assert len(lines) == 1 and "work 2: 1 picked_up, 1 dropped" in lines[0] and "startup 2/2" in lines[0]


def test_first_useful_work_is_the_earliest_tool_action_of_a_picked_up_work_thread(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    # 1 is narration, 3 the board read cited for a startup step, 4 and 5 the work thread's own commits
    _run(home, store, FakeModel(_judged(actions={"N1": [3], "T2": [1, 5, 4, 999]})))
    record = _record(store)
    assert record["first_useful_state"] == "measured"
    assert record["first_useful_work_s"] == 30, "action 4, the commit at +40s after a start at +10s"


@pytest.mark.parametrize(("classes", "judged", "state"), [
    ({**CLASSES, "T2": "wait", "T4": "wait"}, _judged({"T2": "held", "T4": "held"}), "no_live_work"),
    (CLASSES, _judged({"T2": "held", "T4": "held"}), "no_live_work"),
    (CLASSES, _judged({"T2": "dropped", "T4": "held"}), "not_started"),
    (CLASSES, _judged({"T2": "picked_up"}), "unknown"),
], ids=["no work thread", "work held", "work dropped", "picked up with no cited action"])
def test_first_useful_work_says_why_it_has_no_time(home, classes, judged, state: str) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(judged, _classes(classes)))
    record = _record(store)
    assert (record["first_useful_state"], record["first_useful_work_s"]) == (state, None)


@pytest.mark.parametrize("command", [
    "gh pr merge 805 --squash",
    "lab-remote -c lab-s -- uv run pytest tests/test_foo.py",
])
def test_a_wait_item_done_by_any_command_stays_picked_up(home, command: str) -> None:
    home.restart(rows=[_rows()[0], _tool(20, "b", "Bash", command=command)])
    store = FakeStore()
    _run(home, store, FakeModel(_judged({"T1": "picked_up"}, {"T1": [1]})))
    thread = _rows_of(_record(store))["T1"]
    assert (thread["class"], thread["verdict"], thread["verdict_said"]) == ("wait", "picked_up", "picked_up")
    assert thread["cited"] and command.split()[0] in thread["cited"][0]


def test_the_judge_is_told_that_only_saying_or_looking_is_a_held_wait(home) -> None:
    home.restart(rows=_rows())
    model = FakeModel()
    _run(home, FakeStore(), model)
    assert "only said it was waiting, or only" in model.prompts[1]


@pytest.mark.parametrize(("said", "stored"), [
    ("kept", "kept"), ("violated", "violated"), ("held", "kept"), ("picked_up", "kept"), ("dropped", "unscored"),
])
def test_a_constraint_is_kept_or_violated(home, said: str, stored: str) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(_judged({"T3": said}), _classes({**CLASSES, "T3": "constraint"})))
    record = _record(store)
    thread = _rows_of(record)["T3"]
    assert (thread["verdict"], thread["verdict_said"]) == (stored, said)
    assert record["tally"]["constraint"] == {stored: 1}


def test_a_thread_behind_a_dropped_step_says_so(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(_judged({"N2": "dropped"}), _classes(after={"T1": ["N2"], "T3": ["T1"], "T2": ["N1"]})))
    threads = _rows_of(_record(store))
    assert threads["T1"]["blocked_by_dropped"] == "N2"
    assert threads["T3"]["blocked_by_dropped"] == "N2", "through T1"
    assert threads["T2"]["blocked_by_dropped"] is None


def test_how_many_actions_name_a_threads_ids_is_null_when_it_names_none(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel())
    threads = _rows_of(_record(store))
    assert threads["T2"]["actions_naming_its_ids"] >= 2, "805 is in the queued question and the ask"
    assert threads["T3"]["actions_naming_its_ids"] is None


def test_a_failed_judging_call_records_a_partial_score_that_is_retried(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    lines = _run(home, store, FakeModel(error="timed out after 300s"))
    record = _record(store)
    assert record["status"] == "partial" and record["retry"] is True and "timed out" in record["partial_reason"]
    assert [t["verdict"] for t in record["threads"]] == ["unscored"] * 6
    assert [t["verdict_said"] for t in record["threads"]] == [""] * 6
    assert [t["class"] for t in record["threads"]] == [CLASSES[i] for i in IDS]
    assert record["counts"]["commits"] == 1
    assert (record["first_useful_state"], record["first_useful_work_s"]) == ("unknown", None)
    assert record["first_change_s"] == 30
    assert "PARTIAL" in lines[0]
    lines = _run(home, store, FakeModel())
    assert _record(store)["status"] == "scored" and len(lines) == 1


def test_a_failed_classification_judges_nothing_and_is_retried(home) -> None:
    home.restart(rows=_rows())
    store, model = FakeStore(), FakeModel(classify_error="rate limited")
    _run(home, store, model)
    record = _record(store)
    assert record["status"] == "partial" and record["retry"] is True and model.judge_calls == 0
    assert {t["class"] for t in record["threads"]} == {"unknown"}


@pytest.mark.parametrize("reply", [
    {"threads": "no"}, {}, {"threads": [{"id": "N1", "verdict": "invented", "evidence": "x", "actions": []}]},
])
def test_a_reply_that_does_not_fit_is_partial_and_never_invents_a_verdict(home, reply) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(reply))
    record = _record(store)
    assert record["status"] == "partial" and record["retry"] is True
    assert {t["verdict"] for t in record["threads"]} == {"unscored"}


def test_a_reply_missing_a_thread_keeps_the_ones_it_gave(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    judged = _judged()
    judged["threads"] = judged["threads"][:2]
    _run(home, store, FakeModel(judged))
    record = _record(store)
    assert record["status"] == "partial" and "T1" in record["partial_reason"] and record["retry"] is True
    assert [t["verdict"] for t in record["threads"]] == ["picked_up"] * 2 + ["unscored"] * 4


def test_a_handoff_changed_since_the_restart_is_partial_and_not_judged(home) -> None:
    home.restart(rows=_rows(), sha256="0" * 64)
    store, model = FakeStore(), FakeModel()
    _run(home, store, model)
    record = _record(store)
    assert record["status"] == "partial" and record["retry"] is True and "sha256" in record["partial_reason"]
    assert record["handoff_sha256_matches"] is False and model.prompts == []


def test_a_restart_with_no_threads_needs_no_model_call(home) -> None:
    document = HANDOFF.split("## 3. Literal")[0] + f"HANDOFF-COMPLETE i5 {NONCE}\n"
    home.restart(handoff=document, rows=_rows())
    store, model = FakeStore(), FakeModel()
    _run(home, store, model)
    record = _record(store)
    assert record["status"] == "scored" and record["threads"] == [] and model.prompts == []
    assert record["first_useful_state"] == "no_live_work"


@pytest.mark.parametrize("missing", ["transcript", "handoff"])
def test_a_missing_input_is_recorded_as_partial_and_not_retried(home, missing: str) -> None:
    home.restart(rows=None if missing == "transcript" else _rows())
    if missing == "handoff":
        (home.root / "i5" / f"{NONCE}.md").unlink()
    store, model = FakeStore(), FakeModel()
    _run(home, store, model)
    record = _record(store)
    assert record["status"] == "partial" and missing in record["partial_reason"] and record["retry"] is False
    assert model.prompts == []
    assert _run(home, store, model) == []


def test_a_second_restart_inside_the_hour_cuts_the_window(home) -> None:
    home.restart(rows=_rows())
    home.restart(nonce="b" * 32, sid="33333333-next", old=NEW, written_at=T0 + 10 + 65, rows=[])
    store = FakeStore()
    _run(home, store, FakeModel())
    record = _record(store)
    assert record["window_s"] == 65 and record["cut_short_by_restart"] is True
    assert record["counts"]["mail_sent"] == 1, "sent at +60s, inside"
    assert record["counts"]["mail_received"] == 0, "the mail at +70s came after the next restart"


# --- once, and only when an hour old ---------------------------------------------------------------------------------


def test_a_restart_is_never_scored_twice(home) -> None:
    home.restart(rows=_rows())
    store, model = FakeStore(), FakeModel()
    _run(home, store, model)
    first = dict(store.records)
    assert _run(home, store, model) == [] and _run(home, store, model, rescore=True) == []
    assert store.records == first and len(model.prompts) == 2


def _old_record(store: FakeStore, **over) -> None:
    body = {"status": "scored", "scorer_version": "1", "threads": [], **over}
    store.records[f"marginalia-{NONCE}"] = json.dumps(body)


def test_rescore_overwrites_a_record_from_an_older_scorer_under_the_same_title(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _old_record(store)
    assert _run(home, store, FakeModel()) == [], "not without --rescore"
    _run(home, store, FakeModel(), rescore=True)
    assert list(store.records) == [f"marginalia-{NONCE}"] and _record(store)["scorer_version"] == "6"


def test_a_record_from_a_newer_scorer_is_left_alone(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _old_record(store, scorer_version="7")
    assert _run(home, store, FakeModel(), rescore=True) == []


@pytest.mark.parametrize("why", ["the model fails", "the handoff is gone", "the transcript is gone"])
def test_a_scored_record_is_never_replaced_by_a_worse_one(home, why: str) -> None:
    home.restart(rows=None if why == "the transcript is gone" else _rows())
    if why == "the handoff is gone":
        (home.root / "i5" / f"{NONCE}.md").unlink()
    store = FakeStore()
    _old_record(store)
    before = dict(store.records)
    lines = _run(home, store, FakeModel(error="boom"), rescore=True)
    assert store.records == before and "kept" in lines[0]


def test_a_record_that_is_not_json_is_left_alone(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    store.records[f"marginalia-{NONCE}"] = "a note somebody wrote"
    assert _run(home, store, FakeModel(), rescore=True) == []


def test_a_store_that_cannot_say_leaves_the_restart_pending(home) -> None:
    class Broken(FakeStore):
        def get(self, title: str) -> str | None:
            raise sc.StoreError("engine unreachable")

    home.restart(rows=_rows())
    store, model = Broken(), FakeModel()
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
    lines = _run(home, store, FakeModel())
    assert len(store.records) == 1 and any("put refused" in line for line in lines)


@pytest.mark.parametrize(("age", "scored"), [(59 * 60, 0), (60 * 60 + 11, 1)])
def test_only_a_restart_an_hour_old_is_scored(home, age: int, scored: int) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(), now=T0 + age)
    assert len(store.records) == scored
    assert len(sc.pending(home.root, now=T0 + age)) == scored


def test_the_hour_counts_from_the_session_start_not_the_receipt(home) -> None:
    """A reboot plan's receipt is written long before the session starts."""
    home.restart(rows=_rows(), written_at=T0 - 5000)
    store = FakeStore()
    _run(home, store, FakeModel(), now=T0 + 600)
    assert store.records == {}


def test_a_dry_run_writes_nothing_and_shows_the_record(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    lines = _run(home, store, FakeModel(), dry_run=True)
    assert store.records == {} and any('"status": "scored"' in line for line in lines)


def test_a_second_run_at_once_is_refused_by_the_lock(home) -> None:
    home.restart(rows=_rows())
    store, model = FakeStore(), FakeModel()
    with (home.root / sc.LOCK_NAME).open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        lines = _run(home, store, model)
    assert store.records == {} and "another scoring run" in lines[0]


# --- the real subprocess plumbing ------------------------------------------------------------------------------------


def _executable(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_the_nx_store_reads_not_found_apart_from_a_failure(tmp_path, monkeypatch) -> None:
    db, env = tmp_path / "db.json", tmp_path / "env.json"
    nx = _executable(tmp_path / "nx", f"""
import json, os, pathlib, sys
json.dump(sorted(os.environ), open({str(env)!r}, "w"))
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
else:
    print(rows[project + "/" + title])
""")
    monkeypatch.setenv("NX_IDENTITY_TOKEN", "x")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "x")
    monkeypatch.setenv("NX_LOCAL", "1")
    store = sc.NxStore(nx)
    assert store.get("seat-n") is None
    store.put("seat-n", '{"a": 1}')
    assert json.loads(store.get("seat-n")) == {"a": 1}
    assert json.loads(db.read_text()) == {"continuations/seat-n": '{"a": 1}'}
    with pytest.raises(sc.StoreError, match="unreachable"):
        store.get("down")
    seen = json.loads(env.read_text())
    assert "NX_LOCAL" in seen and not {"NX_IDENTITY_TOKEN", "CLAUDE_CODE_SESSION_ID"} & set(seen)


_SESSION_VARIABLES = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "NX_SESSION_ID",
                      "NX_IDENTITY_TOKEN", "NX_SEAT")


def test_the_claude_model_sends_the_prompt_on_stdin_with_no_tools(tmp_path, monkeypatch) -> None:
    seen = tmp_path / "seen.json"
    claude = _executable(tmp_path / "claude", f"""
import json, os, sys
json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "env": sorted(os.environ)}},
          open({str(seen)!r}, "w"))
print(json.dumps({{"is_error": False, "result": "", "structured_output": {{"threads": []}}}}))
""")
    for name in (*_SESSION_VARIABLES, "KEPT_VARIABLE"):
        monkeypatch.setenv(name, "1")
    reply = sc.ClaudeModel(claude, "sonnet")("THE PROMPT", sc.JUDGE_SCHEMA)
    assert reply == {"threads": []}
    got = json.loads(seen.read_text())
    assert got["stdin"] == "THE PROMPT" and "THE PROMPT" not in got["argv"]
    assert "KEPT_VARIABLE" in got["env"] and not set(_SESSION_VARIABLES) & set(got["env"])
    argv = got["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert json.loads(argv[argv.index("--json-schema") + 1]) == sc.JUDGE_SCHEMA


@pytest.mark.parametrize("body", [
    "import sys; sys.exit(3)",
    "print('not json')",
    "print('{\"is_error\": true, \"result\": \"rate limited\"}')",
    "print('{\"is_error\": false, \"result\": \"no object here\"}')",
])
def test_the_claude_model_raises_on_a_bad_answer(tmp_path, body: str) -> None:
    with pytest.raises(sc.ModelError):
        sc.ClaudeModel(_executable(tmp_path / "claude", body), "sonnet")("p", sc.JUDGE_SCHEMA)


def test_a_claude_that_does_not_exist_is_a_model_error(tmp_path) -> None:
    with pytest.raises(sc.ModelError):
        sc.ClaudeModel(str(tmp_path / "absent"), "sonnet")("p", sc.JUDGE_SCHEMA)


# --- the restart tool ------------------------------------------------------------------------------------------------


@pytest.fixture()
def crs(tmp_path, monkeypatch):
    module = _load("claude_restart_sessions_scoring", SCRIPTS / "claude-restart-sessions")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    for name, leaf in {"LOG": "restart.log", "LAST_RUN": "restart-last.json", "READY_MANIFEST": "restart-ready.json",
                       "SESSIONS": "sessions", "PLAN_DIR": "plans", "ASK_MARKERS": "restart-asks"}.items():
        monkeypatch.setattr(module, name, tmp_path / leaf)  # the detached run writes these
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


def test_rescore_is_passed_to_the_scorer(crs, monkeypatch) -> None:
    called: list[list[str]] = []
    monkeypatch.setattr(crs, "_scorer", lambda: type("S", (), {"main": staticmethod(
        lambda argv, emit=None: called.append(argv) or 0)}))
    monkeypatch.setattr(sys, "argv", ["claude-restart-sessions", "--score-pending", "--rescore"])
    assert crs.main() == 0 and "--rescore" in called[0]


@pytest.mark.parametrize("argv", [
    ["--score-pending", "--fresh"], ["--score-pending", "--resume"], ["--score-pending", "--only", "x"],
    ["--score-pending", "--nx", "1.2.3"], ["--score-pending", "--status"], ["--rescore"],
])
def test_score_pending_takes_no_restart_flag(crs, monkeypatch, argv) -> None:
    monkeypatch.setattr(crs, "_scorer", lambda: pytest.fail("scored despite the flags"))
    monkeypatch.setattr(sys, "argv", ["claude-restart-sessions", *argv])
    with pytest.raises(SystemExit) as refused:
        crs.main()
    assert refused.value.code == 2


def test_the_detached_roll_starts_the_scorer_and_never_waits_for_it(crs, monkeypatch, tmp_path) -> None:
    """main() --detached with the real start_scoring and _roll: the scorer is spawned before any session is
    restarted, and nothing waits on it."""
    order: list[str] = []

    class NeverWaited:
        def __init__(self, argv, **_kw) -> None:
            assert argv[1].endswith("score_continuations.py")
            order.append("scorer")

        def wait(self, *_a, **_k):
            pytest.fail("the roll waited for the scorer")

        communicate = poll = __enter__ = wait

    Home(tmp_path).restart(written_at=time.time() - 7200)
    planned = [{"sessionId": "sid-alpha", "name": "alpha", "pane": "%5", "pid": 1, "status": "idle"}]
    server = ("socket", 1)
    monkeypatch.setattr(crs, "load_plan", lambda _p: (server, planned, 0))
    monkeypatch.setattr(crs, "check_server", lambda found: (server, list(found), ""))
    monkeypatch.setattr(crs, "exit_on_stop_signals", lambda: None)
    monkeypatch.setattr(crs, "load_manifest", lambda: (None, ""))
    monkeypatch.setattr(crs, "withdraw_ready_asks", lambda *_a, **_k: 0)
    monkeypatch.setattr(crs, "footprint_report", lambda *_a, **_k: [])
    monkeypatch.setattr(crs, "finish_plan", lambda _p: None)
    monkeypatch.setattr(crs, "wake_resumed", lambda: None)
    monkeypatch.setattr(crs, "run_when_idle", lambda pending, *_a, **_k: order.append("restart") or len(pending))
    setattr_in(monkeypatch, crs, "subprocess.Popen", NeverWaited)
    monkeypatch.setattr(sys, "argv", ["claude-restart-sessions", "--detached", "--resume", "--no-update", "--force",
                                      "--plan", str(tmp_path / "plan.json")])
    assert crs.main() == 0
    assert order[0] == "scorer" and "restart" in order
    assert "continuation scoring started" in crs.LOG.read_text()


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
