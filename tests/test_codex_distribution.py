# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; codex/, .agents/plugins/, scripts/codex/
# class: U
"""Exercise the packages as a consumer of the Git marketplace, outside the checkout."""
from __future__ import annotations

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

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ".agents/plugins/marketplace.json"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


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
