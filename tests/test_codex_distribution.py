# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; codex/, .agents/plugins/, scripts/codex/
# class: U
"""Exercise the packages as a consumer of the Git marketplace, outside the checkout."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tomllib
import uuid
from urllib.parse import urlsplit

import pytest
import yaml
from tests._codex_skills import skill_text

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ".agents/plugins/marketplace.json"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


@pytest.fixture(scope="module")
def delivered_skills(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("delivery")
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--output", str(output),
                    "--skip-ref-check"], cwd=output, check=True)
    return output / "codex/conexus/skills"


@pytest.mark.parametrize("name", ["mailbox", "peer-messaging"])
def test_codex_mail_distinguishes_waiting_from_waking(delivered_skills: Path, name: str) -> None:
    _, header, body = skill_text(delivered_skills / name / "SKILL.md").split("---", 2)
    assert "Codex" in yaml.safe_load(header)["description"]
    mail = body.split("## Two-way mail", 1)[1]
    for step in ("tuple_subscriptions", "mailbox_send", "mailbox_peek", "tuple_rd", "tuple_in", "tuple_ack", "tuple_release"):
        assert f"mcp__nexus__{step}" in mail
    assert "UserPromptSubmit" in mail and "references" in mail and "does not wake" in mail
    wake = " ".join(mail.split("### Read or wait during this turn", 1)[0].split())
    assert "The receiving user can start the opt-in foreground watcher with `nx codex wake`" in wake
    assert "for a loaded local Desktop thread" in wake
    assert "--idle-only" in wake and "session log" in wake
    assert "appears as automated user input and can start a paid turn" in wake
    assert "Queue acceptance confirms only admission" in wake
    assert "trusted prompt hook can surface pending references" in wake
    assert "starts at the latest write" in wake and "Check the mailbox directly for backlog or missed mail" in wake
    assert "Keep message bodies out of wake notices" in wake
    assert "installed session start hook supplies the handling procedure" in wake
    assert "show a brief confirmation after Nexus accepts the reply" in wake
    assert "The sender's reply is the receipt" in wake
    assert "matching message ID in the receiving thread" not in wake
    assert ("Neither authorizes a destructive, credential or spend action, a push, or publishing a release") in wake
    assert "acks a reply or ack row with no reply" in wake
    assert "Nobody answers an approval prompt in a woken turn" in wake
    assert "no automatic Nexus" not in mail
    assert "nx ask show REF --json" in mail and "--replace" in mail
    for field in ("answer_id", "tuple_id", "choice", "via", "sent", "irreversible"):
        assert field in mail
    assert "dims.correlation_id" in mail and "since_created_at" in mail and "since_id" in mail
    # Exercise the copyable wait example. Filtering correlation_id as a key silently misses replies.
    request = json.loads(mail.split("```json\n", 1)[1].split("```", 1)[0])
    assert request["subspace"] == "mailbox/" + request["keys_pattern"]["to"]
    assert set(request["keys_pattern"]) == {"to"} and 0 < request["timeout_s"] <= 25
    assert "claimant" not in request and "lease_s" not in request


def test_proactive_handoff_examples_ship_in_both_plugins(delivered_skills: Path) -> None:
    source = ROOT / "conexus/skills/proactive-work/SKILL.md"
    examples = _handoff_examples(source)
    assert _handoff_examples(delivered_skills / "proactive-work/SKILL.md") == examples
    assert examples["offer"]["project"] == examples["list"]["project"] == "handoffs-RECEIVER_ID"
    assert examples["offer"]["title"] != examples["progress"]["title"] == examples["pending"]["title"] == examples["done"]["title"]
    assert examples["list"].get("title", "") == ""


def _handoff_examples(path: Path) -> dict[str, dict]:
    return json.loads(skill_text(path).split("```json\n", 1)[1].split("```", 1)[0])


def test_delivered_read_example_can_find_a_reply_behind_unrelated_mail(
        delivered_skills: Path, t2_service_env: str, tmp_path: Path) -> None:
    """Run the rendered example through Codex's thread metadata, including a fenced claim."""
    from mcp import ClientSession  # noqa: PLC0415 -- only this test starts an MCP server
    from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: PLC0415

    assert urlsplit(os.environ["NX_SERVICE_URL"]).hostname in {"127.0.0.1", "::1"}
    env = {k: v for k, v in os.environ.items() if k.startswith(("NX_SERVICE_", "NX_ENGINE_", "NX_TEST_"))}
    env.update(NX_MCP_HOST="codex", NEXUS_CONFIG_DIR=str(tmp_path), PYTHONPATH=str(ROOT / "src"),
               PYTHONDONTWRITEBYTECODE="1", PYTEST_CURRENT_TEST=os.environ["PYTEST_CURRENT_TEST"],
               NX_ALLOW_PROD_WRITE="only the loopback tenant of the Codex communication skill test")
    params = StdioServerParameters(command=sys.executable, args=["-c", "from nexus.mcp.core import main; main()"], env=env)
    sender, owner = str(uuid.uuid4()), str(uuid.uuid4())
    example = skill_text(delivered_skills / "mailbox/SKILL.md").split("```json\n", 1)[1].split("```", 1)[0]

    async def exercise() -> None:
        # errlog: the default is whatever sys.stderr was at mcp's first import, which under CliRunner has no fileno.
        async with asyncio.timeout(60), stdio_client(params, errlog=sys.__stderr__) as (read, write), ClientSession(read, write) as client:
            await client.initialize()

            async def call(thread: str, name: str, **args: object) -> list[str]:
                result = await client.call_tool(name, args, meta={"threadId": thread, "sessionId": thread})
                assert not result.is_error, (name, result.content)
                return [block.text for block in result.content]

            mailbox = json.loads((await call(owner, "tuple_subscriptions"))[0])["subspace"]
            assert mailbox.startswith("mailbox/i")
            me = mailbox.removeprefix("mailbox/")
            request = json.loads(example.replace("i123", me))
            # Persist the sender's reference before notification. Use the shipped
            # examples, scoped to this receiver and a unique assignment.
            handoff = _handoff_examples(delivered_skills / "proactive-work/SKILL.md")
            key = uuid.uuid4().hex
            origin = json.loads((await call(sender, "tuple_subscriptions"))[0])["subspace"].removeprefix("mailbox/")
            args = json.loads(json.dumps(handoff).replace("RECEIVER_ID", me).replace("REQUESTER_ID", origin).replace("task42", key))
            stored, = await call(sender, "memory_put", **args["offer"])
            assert stored.startswith("Stored:"), stored
            await call(sender, "mailbox_send", to=me, body="older", kind="request", correlation_id=key)
            first, = map(json.loads, await call(owner, "tuple_rd", **request))
            sent, = map(json.loads, await call(sender, "mailbox_send", to=me, body="reply", correlation_id="wanted"))
            assert sent["from"] != me and sent["to"] == me
            rows = await call(owner, "tuple_rd", **request, since_created_at=first["created_at"], since_id=first["id"])
            row, = map(json.loads, rows)
            assert row["id"] == sent["tuple_id"] and row["dims"]["correlation_id"] == "wanted"
            # A read cursor cannot target a claim. Release the older row and leave both messages intact.
            claim, = map(json.loads, await call(owner, "tuple_in", subspace=mailbox, keys_pattern={"to": me},
                                               claimant=me, lease_s=120))
            assert claim["tuple"]["id"] == first["id"]
            await call(owner, "tuple_release", claim_id=claim["claim_id"], claimant=me)
            retained = list(map(json.loads, await call(owner, "tuple_rd", **request)))
            assert [(r["id"], r["claim_state"]) for r in retained] == [(first["id"], None), (row["id"], None)]

            # A receipt-only wake consumes the message without doing the work.
            claim, = map(json.loads, await call(owner, "tuple_in", subspace=mailbox, keys_pattern={"to": me},
                                               claimant=me, lease_s=120))
            assert claim["tuple"]["dims"]["correlation_id"] == key
            reply = {"subspace": f"mailbox/{origin}", "keys": {"to": origin},
                     "dims": {"from": me, "kind": "reply", "correlation_id": key}, "body": "Work remains"}
            receipt, = await call(owner, "tuple_ack", claim_id=claim["claim_id"], claimant=me, reply=reply)
            assert receipt.startswith("Acked claim") and "with reply" in receipt, receipt
            assert [json.loads(r)["id"] for r in await call(owner, "tuple_rd", **request)] == [row["id"]]
            inbox = json.loads(example.replace("i123", origin))
            received, = map(json.loads, await call(sender, "tuple_rd", **inbox))
            assert received["dims"]["correlation_id"] == key and received["body"] == "Work remains"

            # Discover the key and return address from storage alone on both resumptions.
            async def recover(receiver: str) -> tuple[str, str, str]:
                project = f"handoffs-{receiver}"
                listing, = await call(owner, "memory_get", project=project)
                found, = re.findall(r"\boffer-([a-f0-9]{32})\b", listing)
                offer, = await call(owner, "memory_get", project=project, title="offer-" + found)
                destination, = re.findall(r"Requester (i[0-9]+)\b", offer)
                work, = await call(owner, "memory_get", project=project, title="work-" + found)
                return found, destination, work

            found, destination, work = await recover(me)
            assert (found, destination) == (key, origin) and work.startswith("Not found:")
            for step in ("progress", "pending"):
                result, = await call(owner, "memory_put", **args[step])
                assert result.startswith("Stored:"), result
                assert args[step]["content"] in (await recover(me))[2]

            # Execution finished before the interruption. Only delivery remains.
            found, destination, work = await recover(me)
            assert "Delivery pending" in work and destination == origin and found == key
            result = json.loads(json.dumps(handoff["result"]).replace("RECEIVER_ID", me).replace("REQUESTER_ID", destination)
                                .replace("task42", found))
            attempting = args["pending"]["content"].replace("unattempted", "attempting")
            await call(owner, "memory_put", **{**args["pending"], "content": attempting})
            assert attempting in (await recover(me))[2]
            confirmation, = await call(owner, "tuple_out", **result)
            # Losing the response while the row is live must not duplicate the hand-back.
            assert "Delivery pending" in (await recover(me))[2]
            assert await call(owner, "tuple_out", **result) == [confirmation]
            messages = list(map(json.loads, await call(sender, "tuple_rd", **inbox)))
            assert [(m["dims"]["correlation_id"], m["body"]) for m in messages] == [
                (key, "Work remains"), (key, "Verified on issue 73")]
            assert messages[-1]["id"] == confirmation and messages[-1]["dims"]["kind"] == "reply"
            done = args["done"]["content"].replace("RESULT_ID", confirmation)
            await call(owner, "memory_put", **{**args["done"], "content": done})
            assert done in (await recover(me))[2]
            original, = await call(owner, "memory_get", **args["list"], title=args["offer"]["title"])
            assert args["offer"]["content"] in original

    asyncio.run(exercise())


def test_codex_children_and_tutorial_use_the_right_destination(delivered_skills: Path) -> None:
    orchestration = skill_text(delivered_skills / "orchestration/SKILL.md")
    section = orchestration.split("## Sending a Mid-Turn Message", 1)[1].split("## ", 1)[0]
    assert "send_message" in section and "wait_agent" in section and "tuple_subscriptions" in section
    assert "mailbox/<agent id>" not in section
    tutorial = delivered_skills / "tutorial"
    main = skill_text(tutorial / "SKILL.md")
    assert "CODEX_THREAD_ID" in main and "Nexus ready (session:" not in main
    for lesson in ("04-a-second-session-and-mail.md", "05-the-board-and-asks.md"):
        text = (tutorial / "lessons" / lesson).read_text()
        assert "mcp__nexus__tuple_subscriptions" in text and "mcp__nexus__tuple_ack" in text
        assert "mcp__nexus__tuple_release" in text and "dims.correlation_id" in text
        assert "drain hook" not in text and "launch flag" not in text
    asks = skill_text(delivered_skills / "asks/SKILL.md")
    assert "drain hook" not in asks and "nx ask show" in asks


def test_board_lesson_separates_missing_shell_identity_and_failed_writes(delivered_skills: Path) -> None:
    lesson = (delivered_skills / "tutorial/lessons/05-the-board-and-asks.md").read_text()
    exercise, check = lesson.split("## Check", 1)
    assert "this process holds no identity" in exercise and "read-only" in exercise
    assert "expected skip" in check and "shell identity" in check and "lesson_done:" in check
    assert "different identity" in exercise and "service error" in exercise
    assert exercise.index("Only after success") < exercise.index("created: asks-record")
    assert "tuple_id" in check and "before deleting" in check


def test_build_resolves_tagged_self_contained_plugins(tmp_path: Path) -> None:
    # The release tag does not hold the codex/ tree until the version is bumped, so this
    # renders without the ref check; tests/test_codex_build_ref.py covers the check.
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--output", str(tmp_path),
                    "--skip-ref-check"], cwd=tmp_path, check=True)
    entries = json.loads((tmp_path / CATALOG).read_text())["plugins"]
    assert sorted(p["name"] for p in entries) == ["conexus", "conexus-prose-edit", "sn"]
    servers = {}
    used_servers: set[str] = set()
    references = 0
    for plugin in entries:
        source = plugin["source"]
        assert source["source"] == "git-subdir" and source["ref"] == f"v{VERSION}"
        package = (tmp_path / source["path"]).resolve()
        assert package.is_relative_to(tmp_path)
        manifest = json.loads((package / "plugin.json").read_text())
        assert (manifest["name"], manifest["version"]) == (plugin["name"], VERSION)
        assert (package / "hooks").exists() == (plugin["name"] == "conexus"), "only conexus ships hooks"
        skills = list(package.glob("skills/*/SKILL.md"))
        assert skills
        for skill in skills:
            _, header, body = skill.read_text().split("---", 2)
            meta = yaml.safe_load(header)
            assert meta["name"] == skill.parent.name and meta["description"]
            used_servers.update(re.findall(r"mcp__([a-z0-9_-]+?)__", body))
            for relative in re.findall(r"\$\{PLUGIN_ROOT\}/([\w./-]+)", body):
                resource = (package / relative.rstrip(".")).resolve()
                assert resource.is_relative_to(package) and resource.exists(), (skill, relative)
                references += 1
            assert "CLAUDE_PLUGIN_ROOT" not in body and "mcp__plugin_" not in body
        if (package / "mcp.json").exists():
            spec = json.loads((package / "mcp.json").read_text())
            assert spec["$schema"] == "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
            source_servers = json.loads((ROOT / plugin["name"] / ".mcp.json").read_text())
            assert spec["mcpServers"].keys() == source_servers.keys()
            for config in spec["mcpServers"].values():
                for arg in [config.get("command", ""), *config.get("args", [])]:
                    if "${PLUGIN_ROOT}" in arg:
                        target = Path(arg.replace("${PLUGIN_ROOT}", str(package))).resolve()
                        assert target.is_relative_to(package) and target.exists(), arg
            servers.update(spec["mcpServers"])
    assert references and used_servers
    assert used_servers <= {name.replace("-", "_") for name in servers}
    assert set(servers) == {"nexus", "nexus-catalog", "sequential-thinking", "serena", "context7"}
    assert "codex" in servers["serena"]["args"]
    assert servers["context7"]["type"] == "streamable-http"
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert path.read_bytes() == (ROOT / path.relative_to(tmp_path)).read_bytes(), path
    assert {p.relative_to(tmp_path) for p in (tmp_path / "codex").rglob("*") if p.is_file()} == {
        p.relative_to(ROOT) for p in (ROOT / "codex").rglob("*") if p.is_file() and "__pycache__" not in p.parts
    }


def test_the_committed_codex_catalog_pins_the_release_version() -> None:
    # The catalog is tracked on develop and has to land on main at release with the new pins: users add the
    # marketplace from main's default branch. A release that bumps pyproject and forgets the render fails here.
    catalog = json.loads((ROOT / CATALOG).read_text())["plugins"]
    assert sorted(p["name"] for p in catalog) == ["conexus", "conexus-prose-edit", "sn"]
    for plugin in catalog:
        source = plugin["source"]
        assert source["ref"] == f"v{VERSION}", plugin["name"]
        assert source["path"] == f"./codex/{plugin['name']}"
        manifest = json.loads((ROOT / source["path"] / "plugin.json").read_text())
        assert manifest["version"] == VERSION, plugin["name"]


def test_the_nexus_server_starts_through_the_wheel_entry_point_and_not_a_launcher() -> None:
    servers = json.loads((ROOT / "codex/conexus/mcp.json").read_text())["mcpServers"]
    assert servers["nexus"] == {"type": "stdio", "command": "nx-mcp-codex", "args": []}
    assert not (ROOT / "codex/conexus/launch/codex_session.py").exists()
    assert not (ROOT / "scripts/codex/codex_session.py").exists()
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    assert servers["nexus"]["command"] in scripts and servers["nexus-catalog"]["command"] in scripts


def test_codex_prose_setup_uses_nexus_and_t2_without_claude_permissions(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    brief = runpy.run_path(str(ROOT / "codex/conexus-prose-edit/skills/prose-edit/scripts/brief.py"))
    status = {"root": tmp_path, "repo": "example", "genre_map": {}, "exemplars": []}
    for reachable in (True, False):
        report = brief["setup_report"](shlex.quote(sys.executable), {"reachable": reachable}, status)
        assert report["ready"] is reachable and "allow_rules" not in report


def test_packaged_sequential_thinking_advertises_its_tool_over_stdio(tmp_path: Path) -> None:
    package = ROOT / "codex/conexus"
    server = json.loads((package / "mcp.json").read_text())["mcpServers"]["sequential-thinking"]
    script = server["args"][-1].replace("${PLUGIN_ROOT}", str(package))
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    response = subprocess.run(
        [sys.executable, "-I", "-B", script], input=json.dumps(request) + "\n", cwd=tmp_path,
        capture_output=True, text=True, timeout=10,
    )
    assert response.returncode == 0, response.stderr
    message = json.loads(response.stdout)
    assert message["id"] == 1 and [tool["name"] for tool in message["result"]["tools"]] == ["sequentialthinking"]
