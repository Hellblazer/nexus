# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.6, nexus-c6t9v.2.7, nexus-c6t9v.2.18; scripts/build_codex_plugins.py agent profiles, codex/*/agents
"""The generated Codex agent profiles (RDR-268 Steps 9, 10 and 12).

Codex 0.177.4 reads a role file through ``codex-rs/agent-roles/src/agent_role_config.rs``: a key it does not know drops
the whole role, and it says so only on the App Server's stderr. Of the keys it does know, ``apply_role_to_config`` in
``codex-rs/core/src/agent/role.rs`` applies ``developer_instructions``, ``model``, ``model_reasoning_effort``,
``model_reasoning_summary``, ``model_verbosity``, ``personality``, ``service_tier``, ``features`` and ``skills``. These
profiles emit three: ``name``, ``description`` and ``developer_instructions``.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402

TREE = ROOT / "codex"
EMIT = {"name", "description", "developer_instructions"}
#: The Claude-only role keys of 268-research-18, plus the two a role file ignores or rejects (268-research-19).
CLAUDE_ONLY = {"color", "effort", "version", "memory", "disallowedTools", "omitClaudeMd", "tools", "model",
               "mcp_servers", "disabled_tools"}
CLAUDE_FORM = re.compile(
    r"mcp__plugin_|CLAUDE_PLUGIN_ROOT|\$\{PLUGIN_ROOT\}|\bSubagentHandback\b|\bSendMessage\b|\bToolSearch\b|"
    r"\bAskUserQuestion\b|\bAgent tool\b|subagent_type|\bTodoWrite\b|`Skill`|\bClaude\b|CLAUDE\.md|~/\.claude")
READ_ONLY = ("code-review-expert", "substantive-critic")
#: A Nexus write the reviewers do not make: called out by name only inside the read-only block.
WRITE_CALL = re.compile(r"mcp__nexus__(?:memory_put|memory_delete|store_put|scratch_manage|tuple_out|mailbox_send)\b|"
                        r"mcp__nexus__scratch\(action=\"put\"|mcp__nexus_catalog__(?:link|update|register)\b")
WRITE_NAME = re.compile(r"\b(?:store_put|memory_put|scratch_manage|tuple_out|mailbox_send)\b")
BINARY = os.environ.get("RDR268_CODEX") or "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
#: The load test skips when the binary is absent (the CI hosts); ``test_the_only_declared_skip_is_the_binary_one`` bounds it.
_MAX_SKIP = 1


def _sources() -> dict[str, Path]:
    found = {}
    for directory in ("conexus/agents", "prose-edit/agents"):
        found.update({p.stem: p for p in sorted((ROOT / directory).glob("*.md"))})
    return found


def _profiles() -> dict[str, Path]:
    return {p.stem: p for p in sorted(TREE.glob("*/agents/*.toml"))}


def _load(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_every_shared_role_has_one_profile_and_nothing_else_is_generated() -> None:
    sources = _sources()
    assert len(sources) == 11, "the 10 conexus roles and the prose-edit line editor"
    assert set(_profiles()) == {"nexus-" + stem for stem in sources}


def test_a_profile_emits_only_the_keys_codex_applies_and_all_three_are_filled() -> None:
    profiles = _profiles()
    assert profiles
    for stem, path in profiles.items():
        data = _load(path)
        assert set(data) == EMIT, stem
        assert data["name"] == stem
        assert all(isinstance(data[k], str) and data[k].strip() for k in EMIT), stem
        assert not CLAUDE_ONLY & set(data), stem


def test_a_profile_has_no_claude_form_tool_name_or_path() -> None:
    bad = []
    for stem, path in _profiles().items():
        text = _load(path)["developer_instructions"]
        bad += [f"{stem}: {m[0]}" for m in CLAUDE_FORM.finditer(text)]
    assert not bad, bad[:20]


def test_the_role_body_is_the_shared_source_in_its_codex_form() -> None:
    """The profile carries the whole role (268-research-18 loaded ~20 KB bodies): tool names are the Codex form and the
    plugin's resource links read as plain names, because a role file has no plugin root to resolve them against."""
    text = _load(_profiles()["nexus-developer"])["developer_instructions"]
    assert "mcp__nexus__memory_put" in text and "mcp__nexus__search" in text
    assert "Shared Context Protocol" in text and "](" not in text.split("Shared Context Protocol", 1)[1][:4]
    assert len(text) > 10_000


def test_a_profile_is_a_toml_file_that_round_trips_its_body() -> None:
    """The multi-line string escaping holds for a backslash, a triple quote and a trailing quote."""
    for value in ['a\\b "q" end"', 'x """ y', 'tab\tand\nnewline"', "plain"]:
        assert tomllib.loads("k = " + builder._toml_text(value) + "\n")["k"] == value


@pytest.mark.parametrize("stem", READ_ONLY)
def test_a_reviewer_profile_carries_the_read_only_rule_and_leaves_every_record_to_the_parent(stem: str) -> None:
    text = _load(_profiles()["nexus-" + stem])["developer_instructions"]
    assert text.startswith(builder.REVIEWER_RULE.split("\n", 1)[0]), "the rule comes first"
    for needle in ("read-only", "Change no file", "Your parent stores every record", "memory_put", "tuple_out",
                   "mailbox_send", "advisory", "your own identity", "TARGET_OK", "TARGET_MISMATCH"):
        assert needle in text, needle
    outside = text.replace(builder.REVIEWER_RULE, "").replace(builder.REVIEWER_GATE_RECORD, "")
    assert not WRITE_CALL.search(outside), WRITE_CALL.search(outside)[0]
    assert not WRITE_NAME.search(outside), WRITE_NAME.search(outside)[0]
    assert "bd create" not in outside and "Persist Findings" not in outside
    assert "## Gate record" in text, "the verdict record is returned in the final message for the parent to store"


@pytest.mark.parametrize("stem", sorted(set(_sources()) - set(READ_ONLY)))
def test_the_other_roles_keep_their_nexus_writes(stem: str) -> None:
    text = _load(_profiles()["nexus-" + stem])["developer_instructions"]
    assert builder.REVIEWER_RULE.split("\n", 1)[0] not in text
    if stem not in {"line-editor"}:
        assert "mcp__nexus__memory_put" in text or "mcp__nexus__store_put" in text, stem


def test_a_role_states_its_tool_restrictions_as_text() -> None:
    text = _load(_profiles()["nexus-test-validator"])["developer_instructions"]
    assert "Serena" in text and "Context7" in text
    assert "change nothing" in _load(_profiles()["nexus-line-editor"])["developer_instructions"]


def test_the_committed_tree_is_what_the_build_renders(tmp_path: Path) -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--output", str(tmp_path),
                    "--skip-ref-check"], cwd=tmp_path, check=True)
    rendered = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.glob("codex/*/agents/*.toml")}
    committed = {p.relative_to(ROOT): p.read_bytes() for p in TREE.glob("*/agents/*.toml")}
    assert rendered and rendered == committed, "run scripts/build_codex_plugins.py and commit codex/"


def test_every_profile_names_its_source_and_carries_the_managed_marker() -> None:
    for stem, path in _profiles().items():
        first = path.read_text(encoding="utf-8").splitlines()[0]
        assert first.startswith(builder.MANAGED_MARKER), stem


# --- the binary: every generated role loads (268-research-18) -----------------------------------------------------------

MALFORMED = "Ignoring malformed agent role definition"


def _app_server_stderr(home: Path, work: Path) -> str:
    """Start the App Server with *home* as CODEX_HOME, ask for a thread (which loads the config and its roles), close it."""
    (home / "config.toml").write_text(
        'model = "gpt-5.4"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "fixture"\n'
        'wire_api = "responses"\nbase_url = "http://127.0.0.1:9/v1"\nsupports_websockets = false\n'
        "[analytics]\nenabled = false\n[feedback]\nenabled = false\n[features]\napps = false\nplugins = false\n",
        encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home.parent), "CODEX_HOME": str(home)}
    proc = subprocess.Popen([BINARY, "app-server", "--listen", "stdio://"], cwd=work, env=env, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    answers: queue.Queue[dict] = queue.Queue()

    def pump() -> None:
        for line in proc.stdout:
            with contextlib.suppress(ValueError):
                answers.put(json.loads(line))

    threading.Thread(target=pump, daemon=True).start()

    def send(message: dict) -> None:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def answer(wanted: int) -> dict:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            with contextlib.suppress(queue.Empty):
                message = answers.get(timeout=1)
                if message.get("id") == wanted:
                    return message
        raise AssertionError(f"no answer to request {wanted} from the App Server")

    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "profiles-test", "version": "1"},
                                                          "capabilities": {"experimentalApi": True}}})
        answer(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "thread/start", "params": {"cwd": str(work), "sandbox": "read-only",
                                                           "approvalPolicy": "never"}})
        assert "error" not in answer(2)
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    return proc.stderr.read()


@pytest.mark.skipif(not Path(BINARY).is_file(), reason="the Codex 0.177.4 binary is absent (RDR268_CODEX names one)")
def test_every_generated_role_loads_in_codex_and_a_bad_key_is_seen(tmp_path: Path) -> None:
    home, work = tmp_path / "home", tmp_path / "work"
    (home / "agents").mkdir(parents=True)
    work.mkdir()
    for path in _profiles().values():
        shutil.copy2(path, home / "agents" / path.name)
    clean = _app_server_stderr(home, work)
    assert MALFORMED not in clean, clean[-600:]
    # the control: the same capture reports a role whose file carries a Claude-only key, so the empty result above is a measurement
    (home / "agents" / "probe-color.toml").write_text(
        'name = "probe-color"\ndescription = "probe"\ndeveloper_instructions = "x"\ncolor = "red"\n', encoding="utf-8")
    assert MALFORMED in _app_server_stderr(home, work)


def test_the_only_declared_skip_is_the_binary_one() -> None:
    declared = [name for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)
                and any(m.name == "skipif" for m in getattr(obj, "pytestmark", []))]
    assert declared == ["test_every_generated_role_loads_in_codex_and_a_bad_key_is_seen"]
    assert len(declared) == _MAX_SKIP
