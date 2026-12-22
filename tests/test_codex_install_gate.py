# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24, nexus-c6t9v.1.7; scripts/codex/install_gate.py
# class: U
"""The Codex install gate (RDR-268): its measures as unit tests, and the gate itself against a real Codex CLI.

``scripts/codex/install_gate.py`` installs this tree's wheel and the rendered Codex packages into a throwaway
``CODEX_HOME`` with the Codex CLI, then checks what Codex shows the model and starts. The unit tests need no Codex. The
install and mail privacy integration tests need the CLI. They run whenever the CLI is found
(``NX_CODEX_BIN``, ``codex`` on PATH, or the ChatGPT app's copy) and is skipped only where there is none. A leg that
expects Codex sets ``NX_CODEX_GATE_REQUIRED=1``, and the same absence then fails the test. Run it with
``uv run pytest tests/test_codex_install_gate.py -m integration``.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
import tomllib
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from nexus.db.t2.http_tuple_store import HttpTupleStore
from tests._module_seam import setattr_in

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import install_gate as gate  # noqa: E402
from phase3_ctx import Ctx, TurnSession, nexus_server_config, plugin_hooks, trust_block  # noqa: E402
from phase3_fixture import FixtureModel  # noqa: E402
from phase3_home import Capabilities, Sandbox, detect_source  # noqa: E402
from phase3_mcp import tool_text  # noqa: E402
from phase3_runs import tool_call  # noqa: E402


def _tool(name: str, description: str = "d", properties: dict | None = None, **extra) -> dict:
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties if properties is not None else {}, **extra}}


# -- the measure --------------------------------------------------------------------------------------------------------


def test_a_tool_spec_is_counted_inside_its_namespace_with_the_server_instructions() -> None:
    # The expected spec is written out, not rebuilt from the module's own helpers: Codex wraps a tool in a namespace
    # named for the server, with the server's instructions as its description, and counts the compact JSON.
    expected = ('{"type":"namespace","name":"mcp__nexus__","description":"","tools":[{"type":"function","name":"t",'
                '"description":"d","strict":false,"parameters":{"type":"object","properties":{}}}]}')
    assert len(expected.encode()) == 180
    bare = gate.tool_size("nexus", "", _tool("t")).spec_bytes
    assert bare == 180
    assert gate.tool_size("nexus", "x" * 300, _tool("t")).spec_bytes == 180 + 300
    assert gate.tool_size("nexus-catalog", "", _tool("t")).spec_bytes == 180 + len("-catalog")  # the name is sanitised


def test_instructions_and_descriptions_are_cut_at_1000_bytes_on_a_character_boundary() -> None:
    long = gate.tool_size("s", "é" * 2000, _tool("t", description="é" * 2000)).spec_bytes
    short = gate.tool_size("s", "é" * 500, _tool("t", description="é" * 500)).spec_bytes
    assert long == short  # both are cut to 1,000 bytes: 500 two-byte characters
    assert gate._truncate("é" * 3, 5) == "éé"


def test_only_the_schema_keys_codex_models_are_counted_and_properties_are_sorted() -> None:
    schema = {"type": "object", "title": "T", "default": 1, "properties": {
        "b": {"type": "string", "title": "B", "default": "x", "maxLength": 5, "description": "d"},
        "a": {"type": "array", "items": {"type": "integer", "minimum": 0}, "minItems": 1}}, "required": ["b"]}
    assert json.dumps(gate.project_schema(schema)) == json.dumps({
        "type": "object", "properties": {"a": {"type": "array", "items": {"type": "integer"}, "minItems": 1},
                                         "b": {"type": "string", "description": "d"}}, "required": ["b"]})


def test_a_tool_declaration_over_8000_bytes_loses_its_parameters_and_is_reported() -> None:
    wide = {f"p{i}": {"type": "string", "description": "x" * 100} for i in range(100)}
    big = gate.tool_size("s", "", _tool("big", properties=wide))
    assert big.collapsed and big.declaration_bytes > gate.MAX_SPEC_BYTES and big.spec_bytes < gate.MAX_SPEC_BYTES
    ok, detail = gate.budget_verdict({"s": [big]})
    assert not ok and "big" in detail


def test_the_per_tool_cap_counts_the_namespace_wrapped_spec_not_the_declaration() -> None:
    # Codex caps model_spec_bytes, the spec as the model gets it (mcp_tool_exposure.rs, rust-v0.177.4): a declaration
    # that fits 8,000 bytes still goes over once the server's instructions ride in its namespace.
    props = {f"p{i}": {"type": "string", "description": "x" * 60} for i in range(73)}
    tool = gate.tool_size("s", "i" * 2000, _tool("fat", properties=props))
    assert tool.declaration_bytes <= gate.MAX_SPEC_BYTES < tool.spec_bytes and not tool.collapsed
    ok, detail = gate.budget_verdict({"s": [tool]})
    assert not ok and "over the per-tool limit: ['fat']" in detail
    assert gate.budget_verdict({"s": [gate.ToolSize("fine", 100, gate.MAX_SPEC_BYTES, False)]})[0]  # 8,000 is allowed


def test_the_budget_verdict_fails_a_total_at_64000_and_passes_one_below_it() -> None:
    def tools(n: int) -> dict[str, list[gate.ToolSize]]:
        return {"s": [gate.ToolSize(f"t{i}", 100, 1000, False) for i in range(n)]}

    assert gate.budget_verdict(tools(63))[0]
    assert not gate.budget_verdict(tools(64))[0]  # 64,000 is not under 64,000
    assert not gate.budget_verdict({})[0]  # an empty sweep is not a measurement


# -- the checks that read what Codex printed ----------------------------------------------------------------------------


def test_the_residue_scan_finds_a_claude_only_line_and_names_it() -> None:
    denylist = gate._load_residue_denylist()
    assert len(denylist) >= 15
    hits = gate.residue_hits("fine line\nrun /conexus:setup now\nuse the Agent tool", denylist)
    assert {name for name, _ in hits} == {"slash-invocation", "agent-tool"}
    assert gate.residue_hits("conexus:setup skill\nnothing here", denylist) == []


def test_the_rendered_tree_has_eleven_user_only_skills_and_the_rest_visible() -> None:
    visible, hidden = gate.skill_inventory(ROOT)
    assert len(hidden) == 11 and "conexus:debug" in hidden and "conexus-prose-edit:prose-edit" in hidden
    assert sum(len(v) for v in visible.values()) >= 50 and not hidden & {n for v in visible.values() for n in v}
    assert "sn:symbol-and-docs" in visible["sn"]


def test_the_skills_block_is_found_in_the_prompt_input_and_its_names_are_read() -> None:
    block = ("<skills_instructions>\n### Available skills\n- imagegen: (file: r0/imagegen/SKILL.md)\n"
             "- conexus:analyze: (file: r1/analyze/SKILL.md)\n- sn:symbol-and-docs: desc (file: r3/x/SKILL.md)\n</skills_instructions>")
    _, names = gate.prompt_skills([{"type": "message", "content": [{"text": "other"}, {"text": block}]}])
    assert names == ["imagegen", "conexus:analyze", "sn:symbol-and-docs"]
    with pytest.raises(gate.GateAbort):
        gate.prompt_skills([{"type": "message", "content": [{"text": "no skills here"}]}])


# -- the hooks checks --------------------------------------------------------------------------------------------------


def _listed(plugin_dir: Path, events: dict[str, int] | None = None) -> list[dict]:
    return [{"key": f"conexus@nexus-local:hooks/hooks.json:{e}:0:{i}", "eventName": e, "source": "plugin", "pluginId": "conexus@nexus-local",
             "sourcePath": str(plugin_dir / "hooks/hooks.json"), "trustStatus": "untrusted"}
            for e, n in (events or gate.HOOK_EVENTS).items() for i in range(n)]


def _plugin(tmp_path: Path) -> tuple[Path, dict, dict]:
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks/hooks.json").write_text("{}")
    manifest = {"extensions": {"com.openai": {"hooks": "./hooks/hooks.json"}}}
    hooks_file = {"hooks": {e: [{"hooks": [{}]}] for e in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PreCompact", "Stop", "SessionEnd")}}
    return tmp_path, manifest, hooks_file


def test_a_consistent_manifest_file_and_listing_have_no_hook_problem(tmp_path) -> None:
    plugin, manifest, hooks_file = _plugin(tmp_path)
    assert gate.hook_problems(manifest, hooks_file, _listed(plugin), plugin) == []


@pytest.mark.parametrize("defect", ["no-declaration", "missing-file", "missing-event", "extra-event", "foreign-source", "outside"])
def test_each_hook_defect_is_named(tmp_path, defect) -> None:
    plugin, manifest, hooks_file = _plugin(tmp_path)
    listed = _listed(plugin)
    if defect == "no-declaration":
        manifest = {}
    elif defect == "missing-file":
        (plugin / "hooks/hooks.json").unlink()
    elif defect == "missing-event":
        listed = [h for h in listed if h["eventName"] != "stop"]
    elif defect == "extra-event":
        listed += _listed(plugin, {"stop": 1})
    elif defect == "foreign-source":
        listed[0]["pluginId"] = "other@market"
    elif defect == "outside":
        listed[0]["sourcePath"] = "/elsewhere/hooks.json"
    assert gate.hook_problems(manifest, hooks_file, listed, plugin), defect


def test_a_hook_output_is_held_to_the_event_schema() -> None:
    ok = json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "x"}})
    assert gate.hook_output_problems("SessionStart", ok) == []
    assert gate.hook_output_problems("SessionStart", "") == []
    bad = json.dumps({"reason": "x", "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "x"}})
    assert gate.hook_output_problems("SessionStart", bad), "the Claude envelope with a reason key is the failure Codex reports"
    assert gate.hook_output_problems("Stop", "not json")
    assert gate.hook_output_problems("SessionEnd", "{}"), "SessionEnd takes no output"


# -- finding Codex and the exit codes ---------------------------------------------------------------------------------


def test_the_codex_cli_is_found_by_the_environment_then_the_path(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(gate, "MAC_APP_CODEX", tmp_path / "no-such-app")
    fake = tmp_path / "codex"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    assert gate.locate_codex({gate.CODEX_BIN_ENV: str(fake)}) == fake
    assert gate.locate_codex({"PATH": str(tmp_path)}) == fake
    assert gate.locate_codex({"PATH": str(tmp_path / "empty")}) is None
    monkeypatch.setattr(gate, "MAC_APP_CODEX", fake)  # the ChatGPT app's copy is the last resort, after PATH has none
    assert gate.locate_codex({"PATH": str(tmp_path / "empty")}) == fake
    with pytest.raises(gate.GateAbort):  # a name that does not exist is an error, never a quiet fall-through
        gate.locate_codex({gate.CODEX_BIN_ENV: str(tmp_path / "missing"), "PATH": str(tmp_path)})


def test_no_codex_skips_with_status_3_and_fails_where_a_leg_requires_it(monkeypatch) -> None:
    monkeypatch.setattr(gate, "locate_codex", lambda env=None: None)
    lines: list[str] = []
    monkeypatch.delenv(gate.REQUIRED_ENV, raising=False)
    assert gate.main([], stdout=lines.append) == gate.EXIT_NO_CODEX
    assert gate.main(["--require"], stdout=lines.append) == 1
    monkeypatch.setenv(gate.REQUIRED_ENV, "1")
    assert gate.main([], stdout=lines.append) == 1
    assert any("required" in line for line in lines)


def test_an_empty_report_is_not_a_pass() -> None:
    assert not gate.Report().ok


# -- the stdio client -------------------------------------------------------------------------------------------------


_PAGED_SERVER = textwrap.dedent("""
    import json, sys
    pages = {None: ([{"name": "a"}, {"name": "b"}], "next"), "next": ([{"name": "c"}], None)}
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "initialize":
            result = {"serverInfo": {"name": "paged"}, "instructions": "hello", "capabilities": {}}
        else:
            tools, cursor = pages[msg["params"].get("cursor")]
            result = {"tools": tools, **({"nextCursor": cursor} if cursor else {})}
        print("stray line that is not json", flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
""")


def test_the_client_follows_tool_pages_and_ignores_stray_stdout(tmp_path) -> None:
    script = tmp_path / "server.py"
    script.write_text(_PAGED_SERVER)
    server = gate.StdioServer([sys.executable, str(script)], {"PATH": os.environ["PATH"]}, str(tmp_path), timeout=30)
    try:
        init, tools = server.list_tools()
    finally:
        server.close()
    assert init["instructions"] == "hello" and [t["name"] for t in tools] == ["a", "b", "c"]


def test_a_server_that_exits_before_answering_is_an_error_with_its_stderr(tmp_path) -> None:
    script = tmp_path / "dies.py"
    script.write_text("import sys\nsys.stderr.write('boom: no engine')\n")
    server = gate.StdioServer([sys.executable, str(script)], {"PATH": os.environ["PATH"]}, str(tmp_path), timeout=30)
    try:
        with pytest.raises(gate.GateAbort, match="boom: no engine"):
            server.list_tools()
    finally:
        server.close()


def test_stderr_written_after_stdout_closes_still_reaches_the_error(tmp_path) -> None:
    # The server closes stdout first and writes its reason to stderr a moment later,
    # so request() sees end of stdout before the stderr reader has the text.
    script = tmp_path / "late.py"
    script.write_text(
        "import os, sys, time\n"
        "os.close(1)\n"
        "time.sleep(0.3)\n"
        "sys.stderr.write('boom: written late')\n"
        "sys.stderr.flush()\n"
    )
    server = gate.StdioServer([sys.executable, str(script)], {"PATH": os.environ["PATH"]}, str(tmp_path), timeout=30)
    try:
        with pytest.raises(gate.GateAbort, match="boom: written late"):
            server.list_tools()
    finally:
        server.close()


def test_a_server_gone_before_the_first_write_is_an_error_with_its_stderr(tmp_path) -> None:
    # The server has exited before the client writes initialize, so the write meets a
    # closed pipe; that is the same failure as an exit before the answer.
    script = tmp_path / "gone.py"
    script.write_text("import sys\nsys.stderr.write('boom: gone first')\n")
    server = gate.StdioServer([sys.executable, str(script)], {"PATH": os.environ["PATH"]}, str(tmp_path), timeout=30)
    try:
        server.proc.wait(timeout=30)
        with pytest.raises(gate.GateAbort, match="exited before it answered initialize; stderr: boom: gone first"):
            server.list_tools()
    finally:
        server.close()


def test_a_grandchild_holding_stderr_open_does_not_hang_the_error(tmp_path) -> None:
    # The server starts a child that inherits its stderr, writes its reason and exits.
    # The pipe stays open while the grandchild lives, so the drain wait must be bounded.
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "orphan.py"
    script.write_text(
        "import subprocess, sys\n"
        # The basetemp path in its argv marks the orphaned grandchild as this session's for the signal fence.
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', {str(tmp_path)!r}],"
        " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "sys.stderr.write('boom: parent gone\\n')\n"
        "sys.stderr.flush()\n"
    )
    server = gate.StdioServer([sys.executable, str(script)], {"PATH": os.environ["PATH"]}, str(tmp_path), timeout=30)
    started = time.monotonic()
    try:
        with pytest.raises(gate.GateAbort, match="exited before it answered initialize; stderr: boom: parent gone"):
            server.list_tools()
        server.close()
        assert time.monotonic() - started < 2 * gate.STDERR_DRAIN_S + 10
    finally:
        server.close()
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


_ERROR_SERVER = textwrap.dedent("""
    import json, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" in msg:
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "no such method"}}),
                  flush=True)
""")


def test_a_json_rpc_error_reply_is_a_failure_that_names_the_method_and_the_error(tmp_path) -> None:
    script = tmp_path / "errors.py"
    script.write_text(_ERROR_SERVER)
    server = gate.StdioServer([sys.executable, str(script)], {"PATH": os.environ["PATH"]}, str(tmp_path), timeout=30)
    try:
        with pytest.raises(gate.GateAbort, match=r"initialize returned .*no such method"):
            server.list_tools()
    finally:
        server.close()


def test_the_gate_environment_carries_no_user_credentials_or_config(tmp_path, monkeypatch) -> None:
    for name, value in {"OPENAI_API_KEY": "sk-leak", "ANTHROPIC_API_KEY": "leak", "NX_VOYAGE_API_KEY": "leak",
                        "CODEX_HOME": "/Users/someone/.codex", "NEXUS_CONFIG_DIR": "/Users/someone/.config/nexus",
                        "GITHUB_TOKEN": "leak", "HOME": "/Users/someone"}.items():
        monkeypatch.setenv(name, value)
    work = tmp_path / "work"
    env = gate.Gate(work, Path("codex"), gate.Report()).env()
    for key in ("CODEX_HOME", "HOME", "NEXUS_CONFIG_DIR", "TMPDIR"):
        assert Path(env[key]).resolve().is_relative_to(work.resolve()), (key, env[key])
    assert env["UV_OFFLINE"] == "1" and env["UV_NO_CONFIG"] == "1"
    assert not {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "NX_VOYAGE_API_KEY", "GITHUB_TOKEN"} & env.keys()
    assert "leak" not in " ".join(env.values()) and "/Users/someone" not in " ".join(env.values())


# -- the gate on a real Codex ------------------------------------------------------------------------------------------


@pytest.fixture
def required_codex() -> Path:
    codex = gate.locate_codex()
    if codex is None:
        message = f"no Codex CLI (set {gate.CODEX_BIN_ENV}, or put codex on PATH)"
        if os.environ.get(gate.REQUIRED_ENV) == "1":
            pytest.fail(f"{message}; {gate.REQUIRED_ENV}=1 says this leg expects one")
        pytest.skip(message)
    return codex


@pytest.mark.integration
def test_the_install_gate_passes_on_a_real_codex(tmp_path: Path, required_codex: Path) -> None:
    report = gate.run_gate(tmp_path / "work", required_codex)
    assert report.ok, report.render()
    print(report.counts)  # noqa: T201 — release evidence under pytest -s
    # a gate that examined nothing passes on nothing: every count below is what a full run looks at
    assert report.counts["plugins installed"] == 3
    assert report.counts["hooks listed"] == 6 and report.counts["hook scripts run"] == 5
    assert report.counts["skills listed"] >= 50 and report.counts["user-only skills checked"] == 11
    assert report.counts["servers started"] >= 6  # three servers in the plugin's form, three again at user level
    assert report.counts["tools measured"] >= 100
    assert len(report.checks) >= 40


@pytest.mark.integration
def test_mailbox_body_stays_out_of_parent_and_fork_model_input(
    tmp_path: Path, required_codex: Path, t2_service_env: str,
) -> None:
    """nexus-c6t9v.1.7: a fork can inherit earlier hook output, but subsequent reads belong to the new mailbox."""
    base = os.environ["NX_SERVICE_URL"]
    endpoint = urlsplit(base)
    assert endpoint.hostname == "127.0.0.1" and endpoint.port and endpoint.scheme == "http"
    box = Sandbox(work=tmp_path / "profile", codex=required_codex, bin_dirs=[Path(sys.executable).parent])
    market = tmp_path / "market"
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--local", "--output", str(market)],
                   check=True, cwd=ROOT, timeout=60)
    roots = box.install(detect_source(market), plugins=["conexus"])
    ctx = Ctx(box, Capabilities(), roots)
    server = Path(sys.executable).with_name("nx-mcp-codex")
    assert server.is_file()
    token = os.environ["NX_SERVICE_TOKEN"]
    env = box.env({"NX_SERVICE_HOST": endpoint.hostname, "NX_SERVICE_PORT": str(endpoint.port),
                   "NX_SERVICE_TOKEN": token, "NX_STORAGE_BACKEND": "service", "NX_MCP_HOST": "codex",
                   "NX_ALLOW_PROD_WRITE": "Codex fork privacy test writes only to the pytest loopback tenant"})
    with FixtureModel() as model, closing(HttpTupleStore(base_url=base, tenant="default", _token=token)) as store:
        box.write_config(model.config() + nexus_server_config(str(server), env))
        cfg = tomllib.loads((box.codex_home / "config.toml").read_text())
        assert cfg["model_provider"] == "fixture" and not box.has_auth
        assert cfg["model_providers"]["fixture"]["base_url"] == f"http://127.0.0.1:{model.port}/v1"
        with ctx.app() as app:
            mail, = [h for h in plugin_hooks(app, box) if h.get("tool") == "mailbox_peek"]
        box.write_config(trust_block([mail]))
        with ctx.app() as app:
            parent, _ = ctx.thread(app, box)

            def address(thread: str) -> str:
                result = tool_call(app, thread, "tuple_subscriptions")
                assert not result.get("isError")
                space = json.loads(tool_text(result))["subspace"]
                assert space.startswith("mailbox/i")
                return space

            def prompt(thread: str, text: str) -> str:
                before = len(model)
                observed = TurnSession(ctx, box, app, model, thread, roots).prompt(text, timeout=45)
                assert observed.hook_ran, observed.hook_status
                captured = model.inputs_since(before)
                assert text in captured
                return captured

            def queue(space: str, body: str) -> str:
                keys = {"to": space.split("/")[1]}
                ref = store.out(space, keys, {"from": "i1", "kind": "test"}, body, nonce=uuid4().hex)
                # IDs exclude bodies. A dropped body would otherwise look like a successful privacy check.
                assert any(row.id == ref and row.body == body for row in store.rd(space, keys, n=2))
                return ref

            mailbox = address(parent)
            canary = "RDR268_PRIVATE_" + uuid4().hex
            ref = queue(mailbox, canary)
            parent_prompt = "parent-" + uuid4().hex
            original = prompt(parent, parent_prompt)
            assert f"Nexus mailbox reference {ref}" in original
            assert canary not in original
            fork = app.rpc("thread/fork", {"threadId": parent, "cwd": str(box.project), "sandbox": "read-only",
                                           "approvalPolicy": "never"})["thread"]["id"]
            child_mailbox = address(fork)
            assert fork != parent and child_mailbox != mailbox
            # The original reference can be in copied history. A later reference cannot be.
            parent_only = queue(mailbox, canary)
            child_body = "RDR268_CHILD_" + uuid4().hex
            child_ref = queue(child_mailbox, child_body)
            inherited = prompt(fork, "child-" + uuid4().hex)
            assert parent_prompt in inherited, "the model saw no parent history"
            assert f"Nexus mailbox reference {child_ref}" in inherited
            assert parent_only not in inherited
            assert canary not in inherited and child_body not in inherited


def test_the_gates_stop_sample_is_an_input_the_hook_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate runs the Stop hook on this rollout with the review switch on and expects a continuation, so its output check is
    made on something the hook printed. A sample that stopped being an edit turn would make the check vacuous again."""
    from nexus.hooks import codex_stop_review  # noqa: PLC0415 -- the tree under test

    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps(gate.SAMPLE_ROLLOUT_LINE) + "\n", encoding="utf-8")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    monkeypatch.setenv("NX_CODEX_REQUIRE_REVIEWS", "1")
    payload = {"session_id": gate.SAMPLE_THREAD, "turn_id": gate.SAMPLE_TURN, "transcript_path": str(rollout), "stop_hook_active": False}
    out = codex_stop_review.run(payload).stdout
    assert out is not None and json.loads(out)["decision"] == "block"
    assert gate.hook_output_problems("Stop", out) == []
    monkeypatch.delenv("NX_CODEX_REQUIRE_REVIEWS")
    assert codex_stop_review.run(payload).stdout is None, "off by default: the sample is not an answer without the switch"


# -- the mail hook step (RDR-268 Step 4, nexus-c6t9v.1.9) ------------------------------------------------------------------


def test_the_mail_step_is_skipped_in_plain_sight_when_the_model_turns_are_not_asked_for(tmp_path: Path) -> None:
    report = gate.Report()
    work = tmp_path / "work"
    gate.Gate(work, Path("codex"), report).step_mail_hook()
    assert [c for c in report.checks if c.step == "mail"] == []
    assert len(report.skipped) == 1 and "mail hook" in report.skipped[0] and gate.LIVE_MAIL_ENV in report.skipped[0]
    assert not (work / "live-home").exists(), "no home, and so no credentials link, is made without the flag"


def test_the_hook_messages_of_a_thread_are_the_ones_codex_added_from_a_hook(tmp_path: Path) -> None:
    home = tmp_path / "home"
    day = home / "sessions" / "2026" / "12" / "15"
    day.mkdir(parents=True)

    def message(role: str, text: str, kind: str) -> dict:
        return {"type": "response_item", "payload": {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}],
                                                     "internal_chat_message_metadata_passthrough": {"content_item_kinds": [kind]}}}

    lines = [message("user", "the prompt", "user.text"), message("developer", "Nexus mailbox reference " + "ab" * 32, "hooks.additional_context"),
             {"type": "turn_context", "payload": {"model": "gpt-x"}}]
    (day / "rollout-2026-12-15T00-00-00-thread-1.jsonl").write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    (day / "rollout-2026-12-15T00-00-01-thread-2.jsonl").write_text(json.dumps(message("developer", "other", "hooks.additional_context")), encoding="utf-8")
    texts, model = gate.Gate._hook_messages(home, "thread-1")
    assert texts == ["Nexus mailbox reference " + "ab" * 32] and model == "gpt-x"
    assert gate.Gate._hook_messages(home, "thread-none") == ([], ""), "a thread with no rollout is no messages, not another thread's"


def test_the_launcher_answers_mailbox_peek_from_its_file_and_logs_each_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import mail_hook_launcher as launcher  # noqa: PLC0415 -- scripts/codex is on the path above

    from nexus.mcp import mail_peek  # noqa: PLC0415

    refs, calls = tmp_path / "refs.json", tmp_path / "calls.log"
    monkeypatch.setenv("NX_GATE_MAIL_REFS", str(refs))
    monkeypatch.setenv("NX_GATE_MAIL_CALLS", str(calls))
    mail_peek.reset_for_tests()
    refs.write_text(json.dumps(gate.NO_MAIL), encoding="utf-8")
    assert mail_peek.peek(launcher.synthetic_deps()) == "", "no mail is empty tool text, which Codex takes as a no-op"
    refs.write_text(json.dumps(gate.SYNTHETIC_MAIL), encoding="utf-8")
    mail_peek.reset_for_tests()
    text = json.loads(mail_peek.peek(launcher.synthetic_deps()))["hookSpecificOutput"]["additionalContext"]
    assert f"Nexus mailbox reference {gate.SYNTHETIC_REF}" in text
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 2, "each read is logged, which is how the gate knows the hook called"
    mail_peek.reset_for_tests()


# -- the credentials of step 6, against a stub codex ----------------------------------------------------------------------

#: A stand-in ``codex`` that answers what step 6 asks before the model turns and then does what ``mode`` (a file beside it) says in
#: ``exec``. It reads and writes only under ``CODEX_HOME``, and the real credentials file of these tests is a file in ``tmp_path``.
_STUB = """#!{python}
import json, os, sys
from pathlib import Path
here = Path(__file__).parent
home = Path(os.environ["CODEX_HOME"])
args = sys.argv[1:]
EVENTS = ("sessionStart", "userPromptSubmit", "preToolUse", "preCompact", "stop", "sessionEnd")
if args[:1] == ["app-server"]:
    config = (home / "config.toml").read_text() if (home / "config.toml").exists() else ""
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("method") == "initialize":
            print(json.dumps({{"id": msg["id"], "result": {{}}}}), flush=True)
        elif msg.get("method") == "hooks/list":
            hooks = []
            for event in EVENTS:
                key = "conexus@nexus-local:hooks/hooks.json:" + event + ":0:0"
                hooks.append({{"key": key, "eventName": event, "pluginId": "conexus@nexus-local", "currentHash": "sha256:a/sha256:b",
                              "trustStatus": "trusted" if json.dumps(key) in config else "untrusted"}})
            print(json.dumps({{"id": msg["id"], "result": {{"data": [{{"hooks": hooks}}]}}}}), flush=True)
    sys.exit(0)
if args[:2] == ["plugin", "add"] and (here / "mode").read_text().strip() == "droppin":
    (home / "config.toml").write_text('model = "x"')
if args[:1] == ["exec"]:
    mode = (here / "mode").read_text().strip()
    link = home / "auth.json"
    with open(here / "execs", "a") as log:
        log.write("exec")
    if mode == "exit1":
        sys.exit(1)
    if mode == "through":
        link.write_text("refreshed-token")
    if mode == "chmod":
        os.chmod(os.readlink(link), 0o644)
    if mode == "retarget":
        link.unlink()
        link.symlink_to(here / "elsewhere.json")
    if mode == "gone":
        Path(os.readlink(link)).unlink()
    if mode in ("swap", "swap_and_change_real"):
        if mode == "swap_and_change_real":
            Path(os.readlink(link)).write_text("other-token")
        link.unlink()
        link.write_text("rotated-token")
        os.chmod(link, 0o600)
    print(json.dumps({{"type": "thread.started", "thread_id": "t1"}}))
    print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "NONE"}}}}))
    sys.exit(0)
if args[:2] == ["mcp", "list"]:
    print("[]")
else:
    print("{{}}")
"""


def _stub_gate(tmp_path: Path, mode: str) -> tuple[gate.Gate, gate.Report, Path, Path]:
    stub = tmp_path / "bin" / "codex"
    stub.parent.mkdir()
    stub.write_text(_STUB.format(python=sys.executable), encoding="utf-8")
    stub.chmod(0o755)
    (stub.parent / "mode").write_text(mode, encoding="utf-8")
    real = tmp_path / "real-home" / "auth.json"
    real.parent.mkdir()
    real.write_text("original-token", encoding="utf-8")
    real.chmod(0o600)
    report = gate.Report()
    work = tmp_path / "work"
    g = gate.Gate(work, stub, report, live_mail=True, auth=real)
    return g, report, real, work / "live-home" / "auth.json"


def _credentials_check(report: gate.Report) -> gate.Check:
    return next(c for c in report.checks if c.name.startswith("the real credentials file is unchanged"))


def test_a_codex_that_exits_1_leaves_the_real_credentials_and_no_link(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "exit1")
    g.step_mail_hook()
    assert real.read_text(encoding="utf-8") == "original-token" and (real.stat().st_mode & 0o777) == 0o600
    assert not link.is_symlink() and not link.exists(), "the link is removed"
    assert _credentials_check(report).ok, _credentials_check(report).detail
    assert any(c.name.endswith("the turn completes on the model asked for") and not c.ok for c in report.checks), "the failed turn is reported"
    assert 'cli_auth_credentials_store = "file"' in (g.work / "live-home" / "config.toml").read_text(encoding="utf-8")


def test_a_link_swapped_for_a_file_is_kept_and_its_bytes_are_moved_over_an_unchanged_real_file(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "swap")
    g.step_mail_hook()
    check = _credentials_check(report)
    assert not check.ok and "moved over" in check.detail, check.detail
    assert real.read_text(encoding="utf-8") == "rotated-token" and (real.stat().st_mode & 0o777) == 0o600, "the new sign-in survives, mode 600"
    assert link.is_file() and not link.is_symlink() and link.read_text(encoding="utf-8") == "rotated-token", "Codex's file is never deleted"
    assert not list(real.parent.glob(".auth.json.nx-gate-*")), "no scratch file is left"


def test_a_link_swapped_for_a_file_after_the_real_file_changed_goes_to_a_600_file_beside_it(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "swap_and_change_real")
    g.step_mail_hook()
    check = _credentials_check(report)
    assert not check.ok and "nothing was moved over the real file" in check.detail, check.detail
    assert real.read_text(encoding="utf-8") == "other-token", "the real file is left as it was when the step ended"
    beside = list(real.parent.glob("auth.json.nx-gate-*"))
    assert len(beside) == 1 and beside[0].read_text(encoding="utf-8") == "rotated-token" and (beside[0].stat().st_mode & 0o777) == 0o600
    assert str(beside[0]) in check.detail, "the report says where the new bytes are"
    assert link.read_text(encoding="utf-8") == "rotated-token", "Codex's file is never deleted"


def test_a_write_through_the_link_fails_the_step_and_is_not_reverted(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "through")
    g.step_mail_hook()
    check = _credentials_check(report)
    assert not check.ok and "wrote through the link" in check.detail, check.detail
    assert real.read_text(encoding="utf-8") == "refreshed-token", "what Codex wrote is kept: it may be the only valid token"
    assert not link.is_symlink() and not link.exists(), "the link itself is removed"
    assert not report.ok


def test_a_link_that_now_points_elsewhere_fails_the_step_and_is_removed_without_touching_either_file(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "retarget")
    other = tmp_path / "bin" / "elsewhere.json"
    other.write_text("other-sign-in", encoding="utf-8")
    g.step_mail_hook()
    check = _credentials_check(report)
    assert not check.ok and "now points to" in check.detail and str(other) in check.detail, check.detail
    assert real.read_text(encoding="utf-8") == "original-token" and other.read_text(encoding="utf-8") == "other-sign-in"
    assert not link.is_symlink() and not link.exists(), "the link is removed"


def test_a_changed_mode_fails_the_step_and_the_mtime_is_only_reported(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "chmod")
    g.step_mail_hook()
    check = _credentials_check(report)
    assert not check.ok and "mode changed from 0o600 to 0o644" in check.detail and "recorded, not compared" in check.detail, check.detail
    (tmp_path / "again").mkdir()
    g2, report2, real2, _ = _stub_gate(tmp_path / "again", "exit1")
    os.utime(real2, (1, 1))  # an mtime moved with the same bytes and mode is not a failure
    g2.step_mail_hook()
    assert _credentials_check(report2).ok


def test_a_real_file_that_vanished_still_has_its_link_removed(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "gone")
    g.step_mail_hook()
    check = _credentials_check(report)
    assert not check.ok and "is gone" in check.detail, check.detail
    assert not link.is_symlink() and not link.exists()


def test_a_name_collision_beside_the_real_file_picks_a_new_name_and_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "auth.json"
    real.write_text("changed", encoding="utf-8")
    real.chmod(0o600)
    link = tmp_path / "home" / "auth.json"
    link.parent.mkdir()
    link.write_text("new-token", encoding="utf-8")
    before = gate.AuthSnapshot(digest="0" * 64, mtime_ns=1, mode=0o600)
    setattr_in(monkeypatch, gate, "time.strftime", lambda fmt: "T")
    (tmp_path / "auth.json.nx-gate-T").write_text("squatter", encoding="utf-8")
    ok, detail = gate.settle_credentials(link, real, before, linked=True)
    assert not ok and "auth.json.nx-gate-T-1" in detail, detail
    assert (tmp_path / "auth.json.nx-gate-T").read_text(encoding="utf-8") == "squatter"
    assert (tmp_path / "auth.json.nx-gate-T-1").read_text(encoding="utf-8") == "new-token"
    assert link.read_text(encoding="utf-8") == "new-token"


def test_an_os_error_while_settling_is_reported_and_not_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "auth.json"
    real.write_text("x", encoding="utf-8")
    real.chmod(0o600)
    before = gate.snapshot_auth(real)
    link = tmp_path / "link.json"
    link.symlink_to(real)
    monkeypatch.setattr(gate, "snapshot_auth", lambda path: (_ for _ in ()).throw(PermissionError("denied")))
    ok, detail = gate.settle_credentials(link, real, before, linked=True)
    assert not ok and "denied" in detail and not link.is_symlink()


def test_a_lost_pin_aborts_before_any_link_or_turn(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "droppin")
    with pytest.raises(gate.GateAbort, match="pin"):
        g.step_mail_hook()
    assert not (tmp_path / "bin" / "execs").exists(), "no model turn ran"
    assert not link.is_symlink() and not link.exists()
    assert real.read_text(encoding="utf-8") == "original-token"


def test_the_mail_step_does_not_link_credentials_when_an_earlier_check_failed(tmp_path: Path) -> None:
    g, report, real, link = _stub_gate(tmp_path, "exit1")
    report.add("hooks", "an earlier check", False)
    g.step_mail_hook()
    assert not (g.work / "live-home").exists() and any("not run" in s for s in report.skipped)
    assert real.read_text(encoding="utf-8") == "original-token"


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("RDR268_LIVE") != "1", reason="spends two real model turns: set RDR268_LIVE=1")
def test_the_install_gate_mail_step_on_a_real_codex_and_a_real_model(tmp_path: Path) -> None:
    codex = gate.locate_codex()
    if codex is None:
        assert os.environ.get(gate.REQUIRED_ENV) != "1", "RDR268_LIVE=1 and NX_CODEX_GATE_REQUIRED=1 but no Codex CLI"
        pytest.skip("no Codex CLI")
    report = gate.run_gate(tmp_path / "work", codex, live_mail=True)
    assert report.ok, report.render()
    assert report.counts["model turns"] == 2 and report.counts["mailbox_peek calls made by Codex's hook"] >= 2
    assert len([c for c in report.checks if c.step == "mail"]) >= 12 and not [s for s in report.skipped if "mail hook" in s]

