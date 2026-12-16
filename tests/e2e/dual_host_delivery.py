# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise both installed CLIs against two local tags, without using a real profile or publishing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT: Path = Path(__file__).resolve().parents[2]
CATALOGS: dict[str, str] = {"claude": ".claude-plugin/marketplace.json", "codex": ".agents/plugins/marketplace.json"}
URL: str = "https://example.invalid/nexus.git"


def exercise(home: Path) -> None:
    """Use actual package files and the normal Git marketplace update paths."""
    source = home / "source"
    source.mkdir()
    (home / ".codex").mkdir()
    env = dict(HOME=str(home), PATH=os.environ["PATH"], CODEX_HOME=str(home / ".codex"),
               CLAUDE_CONFIG_DIR=str(home / ".claude"), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    (home / ".gitconfig").write_text(
        '[user]\n name = Fixture\n email = test@example.invalid\n'
        f'[url "{source.as_uri()}"]\n insteadOf = {URL}\n'
    )

    def run(*args: str) -> str:
        return subprocess.check_output(args, env=env, cwd=source if args[0] == "git" else home,
                                       stdin=subprocess.DEVNULL, text=True, timeout=90)

    run("git", "init", "-q", "-b", "main")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    markets = {host: json.loads((ROOT / path).read_text()) for host, path in CATALOGS.items()}
    assert len(markets["claude"]["plugins"]) >= 4 and len(markets["codex"]["plugins"]) == 3
    packages = [p["source"]["path"] for m in markets.values() for p in m["plugins"]]
    for package in packages:
        folder = (ROOT / package).resolve()
        assert folder.is_relative_to(ROOT)
        paths = subprocess.check_output(["git", "ls-files", "-z", "--", package], cwd=ROOT, text=True)
        for path in filter(None, paths.split("\0")):
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, source / path)

    for release in ("0.0.1", version):
        for host, market in markets.items():
            for entry in market["plugins"]:
                entry["source"].update(url=URL, ref=f"v{release}")
                if host == "claude":
                    entry["version"] = release
                folder = source / entry["source"]["path"]
                manifest = folder / (".claude-plugin/plugin.json" if host == "claude" else "plugin.json")
                content = json.loads(manifest.read_text())
                assert content["name"] == entry["name"]
                content["version"] = release
                manifest.write_text(json.dumps(content))
                (folder / "delivery.txt").write_text(release)
            catalog = source / CATALOGS[host]
            catalog.parent.mkdir(parents=True, exist_ok=True)
            catalog.write_text(json.dumps(market))
        run("git", "add", "--", *CATALOGS.values(), *packages)
        run("git", "commit", "-qm", release)
        run("git", "tag", f"v{release}")
        for folder in packages:
            (source / folder / "delivery.txt").write_text("unreleased")
        run("git", "commit", "-qam", "untagged edits")

        for host, market in markets.items():
            install = release == "0.0.1"
            if install:
                run(host, "plugin", "marketplace", "add", URL)
            else:
                run(host, "plugin", "marketplace", "upgrade" if host == "codex" else "update", market["name"])
            for plugin in market["plugins"]:
                name = plugin["name"]
                if host == "claude" or install:
                    action = "add" if host == "codex" else ("install" if install else "update")
                    run(host, "plugin", action, f"{name}@{market['name']}")
                cache = home / f".{host}" / "plugins/cache" / market["name"] / name / release
                assert (cache / "delivery.txt").read_text() == release, cache
                if host == "codex":
                    assert list(cache.glob("skills/*/SKILL.md")), cache
                    if name == "conexus-prose-edit":
                        brief = cache / "skills/prose-edit/scripts/brief.py"
                        assert json.loads(run(sys.executable, str(brief), "parse", "setup"))["mode"] == "setup"

        codex_market = markets["codex"]
        installed = json.loads(run("codex", "plugin", "list", "--marketplace", codex_market["name"], "--json"))
        assert {p["pluginId"]: p["version"] for p in installed["installed"]} == {
            plugin["name"] + "@" + codex_market["name"]: release for plugin in codex_market["plugins"]
        }
        servers = {row["name"]: row for row in json.loads(run("codex", "mcp", "list", "--json")) if row["enabled"]}
        assert set(servers) == {"nexus", "nexus-catalog", "sequential-thinking", "serena", "context7"}, servers.keys()
        # nexus starts through the nx-mcp-codex console script with no arguments (53764b553e); it runs from the package dir
        nexus = servers["nexus"]["transport"]
        assert nexus["command"] == "nx-mcp-codex" and nexus["args"] == [], nexus
        assert Path(nexus["cwd"]).name == release, nexus["cwd"]
        script = Path(servers["sequential-thinking"]["transport"]["args"][-1])
        assert script.is_file() and script.parent.parent.name == release, script
        sys.stdout.write(f"v{release} verified {len(packages)} packages and {len(servers)} Codex MCP registrations\n")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="nexus-delivery-") as tmp:
        exercise(Path(tmp).resolve())
