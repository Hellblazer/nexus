#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Render the Codex Git subdirectories from the client tree before tagging.

Only Git inputs are eligible for distribution. Never package an editor backup,
a virtual environment, an installed plugin or an untracked local skill.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import tomllib

ROOT: Path = Path(__file__).resolve().parents[1]
ADAPTERS: Path = ROOT / "scripts/codex"
CATALOG: str = ".agents/plugins/marketplace.json"
DESCRIPTIONS: dict[str, str] = {
    "conexus": "Search Nexus, use session and project memory, and run research, planning and review workflows.",
    "sn": "Navigate symbols with Serena and look up current library documentation with Context7.",
    "conexus-prose-edit": "Propose and review line edits with Nexus memory and MarkupEditor.",
}


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _adapt(text: str) -> str:
    text = re.sub(r"mcp__plugin_(?:conexus|sn)_([a-zA-Z0-9-]+)",
                  lambda m: "mcp__" + m[1].replace("-", "_"), text)
    text = re.sub(r"\$\{?CLAUDE_PLUGIN_ROOT\}?/agents/([\w-]+)\.md",
                  r"${PLUGIN_ROOT}/skills/\1/SKILL.md", text)
    text = re.sub(r"\$\{?CLAUDE_PLUGIN_ROOT\}?", "${PLUGIN_ROOT}", text)
    text = re.sub(r"^!(`nx [^`]+`)$", r"Run \1 to gather context.", text, flags=re.M)
    text = text.replace("$ARGUMENTS", "the user's arguments")
    return "\n".join(line.rstrip() for line in text.rstrip().splitlines()) + "\n"


def _skill(path: Path, name: str, role: bool) -> str:
    _, raw, body = path.read_text(encoding="utf-8").split("---\n", 2)
    # Command argument hints follow Claude syntax and can be invalid YAML.
    description = next(line.removeprefix("description: ").strip() for line in raw.splitlines()
                       if line.startswith("description: "))
    if description.startswith('"'):
        description = json.loads(description)
    if role:
        description = f"Apply the {name} role when explicitly requested. {description}"
    # The two messaging skills share Claude metadata only. Their channel
    # and drain instructions depend on Claude hooks, so Codex owns the body.
    if name in {"mailbox", "peer-messaging"}:
        body = (ADAPTERS / "messaging.md").read_text(encoding="utf-8")
    if name in {"prose-edit", "prose-cut"}:
        start = body.index("Run every command from the directory")
        end = body.index("| Name | Command prefix |", start)
        body = body[:start] + ("Run the scripts from the project directory. Resolve each path against the installed "
                              "plugin and pass each argument separately, quoting paths with spaces.\n\n") + body[end:]
    if name == "prose-edit":
        start = body.index("3. `allow_rules.missing`")
        end = body.index("3b. The MarkupEditor check", start)
        body = body[:start] + "3. Use Codex permissions for temporary files. Skip the Claude permissions step.\n" + body[end:]
    header = _adapt(json.dumps(description, ensure_ascii=False)).strip()
    guidance = (ADAPTERS / "guidance.md").read_text(encoding="utf-8")
    return f"---\nname: {name}\ndescription: {header}\n---\n\n{guidance}\n{_adapt(body.lstrip())}"


def _servers(plugin: str, root: Path = ROOT) -> dict:
    if plugin == "sn":
        source = json.loads((root / "sn/.mcp.json").read_text(encoding="utf-8"))
        serena = source["serena"]
        pin = serena["args"][serena["args"].index("--from") + 1]
        return {
            "serena": {"type": "stdio", "command": serena["command"],
                       "args": ["--from", pin, "serena", "start-mcp-server", "--context", "codex",
                                "--enable-web-dashboard", "false", "--enable-gui-log-window", "false"]},
            "context7": {"type": "streamable-http", "url": source["context7"]["url"]},
        }

    def script(path: str) -> dict:
        return {"type": "stdio", "command": "uv",
                "args": ["run", "--no-config", "--no-project", "--python", ">=3.12",
                         "${PLUGIN_ROOT}/" + path]}

    return {"nexus": script("launch/codex_session.py"),
            "nexus-catalog": {"type": "stdio", "command": "nx-mcp-catalog", "args": []},
            "sequential-thinking": script("mcp/sequential_thinking.py")}


def _verify_ref(root: Path, ref: str, names: list[str]) -> None:
    """Refuse a marketplace whose ref exists but holds no Codex package.

    A ref that does not exist yet is the normal state while preparing a release:
    the tag is cut from the tree this build renders. Only local refs are read.
    """
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)

    if git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}").returncode != 0:
        return
    missing = [f"codex/{name}/plugin.json" for name in names
               if git("cat-file", "-e", f"{ref}:codex/{name}/plugin.json").returncode != 0]
    if missing:
        raise ValueError(
            f"ref {ref} already exists and does not contain {', '.join(missing)}, so a marketplace that "
            f"names it cannot install. The ref predates the Codex packages: bump the version, then "
            f"render again (--local renders a preview marketplace, --skip-ref-check skips this check)")


def build(output: Path, *, root: Path = ROOT, local: bool = False, verify_ref: bool = True) -> None:
    """Write a complete, relocatable marketplace under output.

    The default marketplace names the git ref of the client release and is checked
    against it. local=True writes a preview marketplace whose plugins are the
    rendered directories themselves; it names no ref and checks none.
    """
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    market = json.loads((root / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    entries = []
    written: set[Path] = set()
    if verify_ref and not local:
        wanted = [e for e in market["plugins"] if e["name"] in DESCRIPTIONS]
        for ref in sorted({e["source"]["ref"] for e in wanted}):
            _verify_ref(root, ref, [e["name"] for e in wanted])

    def write(dest: Path, content: str, executable: bool = False) -> None:
        if dest in written:
            raise ValueError(f"two inputs produce {dest}")
        written.add(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")
        if executable:
            dest.chmod(0o755)

    for entry in market["plugins"]:
        name = entry["name"]
        if name not in DESCRIPTIONS:
            continue
        source = entry["source"]
        if entry["version"] != version or source["ref"] != "v" + version:
            raise ValueError(f"bump the Claude marketplace to v{version} first")
        package = output / "codex" / name
        where = ({"source": "local", "path": f"./codex/{name}"} if local else
                 {"source": "git-subdir", "url": source["url"], "ref": source["ref"], "path": f"./codex/{name}"})
        entries.append({"name": name, "source": where,
                        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                        "category": "Productivity"})
        write(package / "plugin.json", _json({
            "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
            "name": name, "version": version, "description": DESCRIPTIONS[name],
            "author": market["owner"], "license": "AGPL-3.0-or-later",
        }))
        if name in {"conexus", "sn"}:
            write(package / "mcp.json", _json({
                "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
                "mcpServers": _servers(name, root),
            }))
        if name == "sn":
            write(package / "skills/symbol-and-docs/SKILL.md", (ADAPTERS / "symbol-and-docs.md").read_text())
            continue
        if name == "conexus":
            write(package / "launch/codex_session.py", (ADAPTERS / "codex_session.py").read_text())
        base = root / source["path"]
        files = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "skills", "commands", "agents", "resources", "mcp", "registry.yaml"],
            cwd=base, text=True,
        )
        if name == "conexus":
            files += subprocess.check_output(
                ["git", "ls-files", "--error-unmatch", "-z", "--", "launch/_stdio_loop.py"], cwd=base, text=True)
        for rel in filter(None, files.split("\0")):
            path = base / rel
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"expected a regular source file at {path}")
            if path.name == "SKILL.md" or path.parent.name in {"commands", "agents"}:
                skill = path.parent.name if path.name == "SKILL.md" else path.stem
                write(package / "skills" / skill / "SKILL.md", _skill(path, skill, path.parent.name == "agents"))
                continue
            data = path.read_text(encoding="utf-8")
            # The orchestration and RDR skills link to the pipeline order in registry.yaml.
            if path.suffix == ".md" or path.name in {"registry.yaml", "sequential_thinking.py"}:
                data = _adapt(data)
            if path.name == "brief.py":
                # The Codex setup workflow has no Claude settings dependency.
                start = data.index("def allow_rules()")
                end = data.index("def folder_key(", start)
                data = data[:start] + data[end:]
                start = data.index("    needed = allow_rules()")
                end = data.index('    root = Path(str(status["root"]))', start)
                ready = '    out["ready"] = bool(out["nexus"]["found"] and out["t2"]["reachable"])\n'
                data = data[:start] + ready + data[end:]
            write(package / rel, data, bool(path.stat().st_mode & 0o111))

    if {e["name"] for e in entries} != DESCRIPTIONS.keys():
        raise ValueError("missing Claude marketplace entry for a Codex package")
    title = ("nexus-local", "Nexus Local") if local else (market["name"], "Nexus Plugins")
    write(output / CATALOG, _json({"name": title[0], "interface": {"displayName": title[1]},
                                  "plugins": entries}))
    stale = [str(p) for p in (output / "codex").rglob("*")
             if p.is_file() and p not in written and "__pycache__" not in p.parts]
    if stale:
        raise ValueError(f"review and remove obsolete generated files: {stale}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT)
    parser.add_argument("--local", action="store_true",
                        help="write a preview marketplace of local sources (name nexus-local) with no git ref")
    parser.add_argument("--skip-ref-check", action="store_true",
                        help="do not check that the named ref already contains the Codex packages")
    args = parser.parse_args()
    build(args.output.resolve(), local=args.local, verify_ref=not args.skip_ref_check)
