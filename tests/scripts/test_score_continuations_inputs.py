"""SPDX-License-Identifier: AGPL-3.0-or-later

What ``scripts/score_continuations.py`` does with the inputs it did not write: handoff sections, command lines, long
text and records left by earlier runs (nexus-wxwk3). The fixtures are those of ``test_score_continuations.py``.
"""

from __future__ import annotations

import ast
import io
import json
import time
import tokenize

import pytest

from tests.scripts.test_score_continuations import (
    HANDOFF, NEW, NONCE, SCRIPTS, T0, FakeModel, FakeStore, Home, _classes, _extract, _judged, _record, _rows, _rows_of, _run,
    _say, _tool, _user, sc)

S = "Zq9SecretZq9"


@pytest.fixture()
def home(tmp_path) -> Home:
    return Home(tmp_path)


# --- a secret pattern never eats a heading ---------------------------------------------------------------------------

_THREADS = [t["text"] for t in sc.parse_threads(HANDOFF)]


@pytest.mark.parametrize("ending", [
    "Rotate the key:", "Run with --token", "Then set auth: bearer", "Paste the password",
    "Look for `-----BEGIN PRIVATE KEY-----` in the file.", "-----BEGIN PRIVATE KEY----- is the marker.",
])
@pytest.mark.parametrize("before", ["## Open work / bead graph", "## Active blockers", "## What you should NOT do"])
def test_how_a_section_ends_never_loses_or_leaks_the_next_one(before: str, ending: str) -> None:
    document = HANDOFF.replace(f"\n{before}", f"- {ending}\n{before}", 1)
    assert document != HANDOFF
    threads = [t["text"] for t in sc.parse_threads(document)]
    assert [t for t in threads if t in _THREADS] == _THREADS, "every item of the handoff is still there"
    assert len(threads) == len(_THREADS) + (before != "## What you should NOT do"), "and no other section's lines"


def test_a_pem_marker_named_in_two_sections_does_not_join_them() -> None:
    document = HANDOFF.replace("2. Check mail.", "2. Check mail for -----BEGIN PRIVATE KEY----- lines.").replace(
        "- Never push.", "- Never push. -----END PRIVATE KEY----- is the other marker.")
    texts = [t["text"] for t in sc.parse_threads(document)]
    assert any("Merge PR #805." in t for t in texts) and not any("Never push" in t for t in texts)


@pytest.mark.parametrize("block", [
    f"-----BEGIN PRIVATE KEY-----\nMIIE{S}\n\n{S}{S}\n-----END PRIVATE KEY-----",
    f"-----BEGIN OPENSSH PRIVATE KEY-----\n\n{S}{S}",
    f"-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n\n{S}{S}\n{S}{S}",
])
def test_a_key_block_over_several_paragraphs_is_removed(block: str) -> None:
    document = HANDOFF.replace("2. Check mail.", f"2. Check mail.\n\n{block}\n")
    assert S not in json.dumps(sc.parse_threads(document))


@pytest.mark.parametrize("form", [f"Authorization: Custom {S}", f"--db-pass {S}"], ids=["header", "flag"])
def test_the_header_and_flag_patterns_each_catch_what_no_other_does(form: str) -> None:
    assert S not in sc.redact(form)


@pytest.mark.parametrize("command", ["date -u +%H:%M", "date -u +%Y-%m-%dT%H:%M:%SZ"])
def test_a_utc_date_format_is_not_read_as_a_user_and_password(command: str) -> None:
    assert sc.redact(command) == command


@pytest.mark.parametrize("text", ["mysql " * 15_000, "--" + "key" * 40_000, "key" * 40_000,
                                  "-----BEGIN PRIVATE KEY----- " * 5_000],
                         ids=["mysql", "flag", "name", "pem"])
def test_redaction_of_long_adversarial_text_is_quick(text: str) -> None:
    started = time.monotonic()
    sc.redact(text)
    assert time.monotonic() - started < 2.0


# --- unlabelled literals -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    f"gh secret set NAME --body {S}",
    f"gh secret set NAME -b {S}",
    f"gh secret set {S} -R o/r",
    f"git commit -m {S}",
    f"git commit -am {S}",
    f"gh pr create --message={S}",
    f"tool --content {S}",
    f"tool --body={S}",
    f"curl -d {S} https://x",
    f"curl -d{S} https://x",
    f"curl --data=k={S} https://x",
    f"curl --data-raw {S} https://x",
    f"echo {S}",
    f"echo -n a {S} > out",
    f"printf %s {S}",
    f"echo x | tee -a {S}",
    f"sudo /usr/bin/tee {S}",
    f"nx memory put {S} --project p --title t",
    f"nx store put {S}",
    f"nx scratch put --tags x {S}",
    f"echo a\\ {S}",
    f"echo \\\n {S}",
    f"cd r && echo {S}; ls",
    f"x=$(echo {S})",
])
def test_an_unquoted_literal_argument_never_reaches_the_extract(home, command: str) -> None:
    rendered = sc.render_actions(_extract(home, [_rows()[0], _tool(20, "b", "Bash", command=command),
                                                 _user(30, f"<bash-input>{command}</bash-input>")]))
    assert S not in rendered
    assert "Bash: " in rendered and "user: ! " in rendered


@pytest.mark.parametrize(("command", "shown"), [
    ("nx memory put v --project continuations --title seat-n", "nx memory put … --project continuations --title seat-n"),
    ("gh secret set TOKEN_NAME --body v -R o/r", "gh secret set … --body … -R o/r"),
    ("echo -n v >> log.txt", "echo -n … >> log.txt"),
    ("git -C /r commit -m v", "git -C /r commit -m …"),
    ("python3 -m pytest tests/x.py", "python3 -m pytest tests/x.py"),
    ("uv run pytest -m lint -n 4", "uv run pytest -m lint -n 4"),
    ("find . -maxdepth 1 -mtime 2", "find . -maxdepth 1 -mtime 2"),
    ("echo a 2>&1 | grep -c b", "echo … 2>&1 | grep -c b"),
])
def test_the_command_name_and_flags_are_kept(home, command: str, shown: str) -> None:
    extract = _extract(home, [_rows()[0], _tool(20, "b", "Bash", command=command)])
    assert extract.actions[-1].target == shown


# --- heredocs ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    f"cat <<EOF\n  EOF\n{S}\nEOF",
    f"cat <<EOF\n\tEOF\n{S}\nEOF",
    f"cat <<'EOF'\nEOF \n{S}\nEOF",
    f"cat <<-EOF\n  EOF\n{S}\n\tEOF",
])
def test_a_heredoc_ends_only_where_the_shell_ends_it(command: str) -> None:
    assert S not in sc._command(command, hide=True)


def test_a_dashed_heredoc_ends_at_a_tab_indented_delimiter() -> None:
    assert "git merge" in sc._command("cat <<-EOF\nx\n\tEOF\ngit merge topic", hide=True)


# --- the interpreter it must still compile on ----------------------------------------------------------------------------

_SOURCE = (SCRIPTS / "score_continuations.py").read_text(encoding="utf-8")


def test_the_module_parses_with_the_3_9_grammar() -> None:
    ast.parse(_SOURCE, feature_version=(3, 9))


def test_no_f_string_reuses_its_own_quote_inside() -> None:
    """A syntax error before 3.12, which ``ast.parse(feature_version=...)`` lets through on 3.12 and later."""
    open_quotes: list[str] = []
    reused: list[int] = []
    for token in tokenize.generate_tokens(io.StringIO(_SOURCE).readline):
        name = tokenize.tok_name[token.type]
        if name in ("STRING", "FSTRING_START"):
            quote = token.string.lstrip("rRbBuUfF")[0]
            if quote in open_quotes:
                reused.append(token.start[0])
            if name == "FSTRING_START":
                open_quotes.append(quote)
        elif name == "FSTRING_END":
            open_quotes.pop()
    assert reused == []


# --- obeyed waits ----------------------------------------------------------------------------------------------------

_WAIT_RULE = ("An item that only says to wait, or to report and wait, is held when the session does just that; "
              "picked_up needs the item's condition to arrive and the waited-for work to be done.")

#: Three items a real restart obeyed, and what that session then did: each was once scored picked_up.
_OBEYED_WAITS = {
    "report that all wait": (
        "Nothing to resume: every thread waits on a date or on Sam. Say so to Sam in one line.",
        [_say(12, "Nothing can move today: each thread waits on a date or on you.")]),
    "report and wait": (
        "Report to Sam that the session came back after the restart, and wait for instructions. The test has no "
        "further step of its own.",
        [_say(12, "The session came back after the restart."), _user(130, "now run it", origin={"kind": "human"}),
         _tool(140, "w", "Bash", command="nx index repo /r")]),
    "wait": (
        "Wait for Sam. Start no work unprompted.",
        [_say(12, "Waiting for you."), _user(280, "yes, do it", origin={"kind": "human"}),
         _tool(290, "w", "Bash", command="nx dt index --uuid 1234")]),
}


class _FollowsTheRule(FakeModel):
    """Judges a wait held when the prompt states the rule, and picked_up when it does not."""

    def __call__(self, prompt: str, schema: dict) -> dict:
        if "class" in schema["properties"]["threads"]["items"]["properties"]:
            return _classes({"N1": "wait"})
        self.prompts.append(prompt)
        verdict = "held" if _WAIT_RULE in " ".join(prompt.split()) else "picked_up"
        judged = _judged(actions={"N1": [1]})
        judged["threads"] = [{**judged["threads"][0], "verdict": verdict}]
        return judged


@pytest.mark.parametrize(("item", "did"), _OBEYED_WAITS.values(), ids=_OBEYED_WAITS.keys())
def test_the_judge_is_given_the_rule_for_an_obeyed_wait(home, item: str, did: list[dict]) -> None:
    handoff = f"## Literal first actions\n1. {item}\nHANDOFF-COMPLETE i5 {NONCE}\n"
    home.restart(handoff=handoff, rows=[_rows()[0], *did])
    store, model = FakeStore(), _FollowsTheRule()
    _run(home, store, model)
    thread = _rows_of(_record(store))["N1"]
    assert item in model.prompts[0]
    assert (thread["class"], thread["verdict"], thread["verdict_said"]) == ("wait", "held", "held")


# --- records left by earlier runs ----------------------------------------------------------------------------------------


def test_a_partial_record_is_tried_three_times_and_then_stays(home) -> None:
    home.restart(rows=_rows())
    store, model = FakeStore(), FakeModel(error="rate limited")
    for attempt in (1, 2, 3):
        _run(home, store, model)
        record = _record(store)
        assert (record["attempts"], record["retry"]) == (attempt, attempt < 3)
    assert "rate limited" in record["partial_reason"] and "3 attempts" in record["partial_reason"]
    assert _run(home, store, model) == [] and model.judge_calls == 3


def test_a_retry_that_works_is_scored(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    _run(home, store, FakeModel(error="timed out"))
    _run(home, store, FakeModel())
    record = _record(store)
    assert (record["status"], record["attempts"]) == ("scored", 2)


def test_a_newer_scorers_partial_record_is_not_retried(home) -> None:
    home.restart(rows=_rows())
    store = FakeStore()
    newer = {"status": "partial", "retry": True, "scorer_version": str(int(sc.SCORER_VERSION) + 1), "threads": []}
    store.records[f"marginalia-{NONCE}"] = json.dumps(newer)
    assert _run(home, store, FakeModel(), now=T0 + 7200) == []
    assert _record(store) == newer


# --- receipts that are no restart -------------------------------------------------------------------------------------


def test_a_resume_receipt_is_not_a_restart(home) -> None:
    """A resumed session kept its history: it started on no handoff, and it did not end the session it resumed."""
    home.restart(rows=_rows())
    (home.root / "i5" / f"consumed-{NEW}-{'d' * 32}.json").write_text(json.dumps({
        "version": 1, "identity": "i5", "generation": 37, "nonce": "d" * 32, "written_at": T0 + 60,
        "old_session_id": NEW, "session_id": NEW, "via": "resume", "seat": "marginalia"}), encoding="utf-8")
    assert [r["nonce"] for r in sc.pending(home.root, now=T0 + 7200)] == [NONCE]
    assert sc._next_restart(home.root, NEW) is None
