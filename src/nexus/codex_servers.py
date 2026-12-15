# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Nexus servers in a user's Codex config (RDR-268, nexus-hxa24).

Codex gives every agent-plugin MCP server one shared tool-spec budget (8,000 bytes a spec, 64,000 in all) and a 300 s
tool timeout, and a plugin's ``mcp.json`` cannot raise either. A ``[mcp_servers.<name>]`` table of the same name in
``$CODEX_HOME/config.toml`` replaces the plugin's server and has neither limit. Setup writes those tables for the
servers the conexus plugin starts (``nexus``, ``nexus-catalog``, ``sequential-thinking``) and, when the sn plugin is
enabled, for ``serena``, with absolute paths so no ``PATH`` is needed at start. ``nx upgrade`` refreshes them, because the
paths change when the tool is reinstalled.

Everything lives between two marker lines. The rest of the file is never rewritten, a file that does not parse is
refused, the file is backed up before a write and checked with ``tomllib`` after it, and a failed check restores it.
A server the user already defines outside the block is left alone.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nexus.util.nx_argv import which_off_cwd

BEGIN = "# >>> conexus: Codex MCP servers (written by nx codex install-servers; nx upgrade refreshes it) >>>"
END = "# <<< conexus: Codex MCP servers <<<"

#: Codex's default tool timeout is 300 s and nx_answer's tail runs to about 300 s.
NEXUS_TOOL_TIMEOUT_S = 600
HOST_ENV = {"NX_MCP_HOST": "codex"}
#: How a marketplace names its plugins in config.toml: ``<plugin>@<marketplace>``.
_UV_RUN = ["run", "--no-config", "--no-project", "--python", ">=3.12"]

Which = Callable[[str], "str | None"]


class CodexConfigError(Exception):
    """The config cannot be changed safely; the message says why and nothing was written."""


@dataclass
class SyncResult:
    status: str  # written | unchanged | would-write | removed
    path: Path
    backup: Path | None = None
    servers: tuple[str, ...] = ()
    notes: list[str] = field(default_factory=list)


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z0-9_]+", name) else json.dumps(name)


def _string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def render_block(entries: list[dict[str, Any]]) -> str:
    """The marked block for *entries* (name, command, args, optional tool_timeout_sec and env), ending in a newline."""
    lines = [BEGIN]
    for entry in entries:
        lines += ["", f"[mcp_servers.{_key(entry['name'])}]", f"command = {_string(entry['command'])}",
                  "args = [" + ", ".join(_string(a) for a in entry["args"]) + "]"]
        if "tool_timeout_sec" in entry:
            lines.append(f"tool_timeout_sec = {int(entry['tool_timeout_sec'])}")
        if entry.get("env"):
            lines.append("env = { " + ", ".join(f"{_key(k)} = {_string(v)}" for k, v in entry["env"].items()) + " }")
    return "\n".join([*lines, "", END]) + "\n"


def _span(lines: list[str]) -> tuple[int, int] | None:
    begins = [i for i, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == END]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise CodexConfigError(
            "the Nexus block in config.toml has a damaged marker pair (a missing, repeated or reversed marker line); "
            "fix or delete the lines between the markers by hand, then run the command again")
    return begins[0], ends[0]


def _plugin_dir(home: Path, settings: dict[str, Any], plugin: str, wanted: str) -> Path | None:
    """Newest cached version of an enabled *plugin* that holds *wanted*, or None."""
    for key, item in settings.get("plugins", {}).items():
        name, _, market = key.partition("@")
        if name != plugin or not market or not isinstance(item, dict) or not item.get("enabled"):
            continue
        versions = sorted((d for d in (home / "plugins/cache" / market / plugin).glob("*") if (d / wanted).is_file()),
                          key=lambda d: [int(n) for n in re.findall(r"\d+", d.name)], reverse=True)
        if versions:
            return versions[0]
    return None


def _enabled(settings: dict[str, Any], plugin: str) -> bool:
    return any(key.partition("@")[0] == plugin and isinstance(item, dict) and item.get("enabled")
               for key, item in settings.get("plugins", {}).items())


def _entries(home: Path, settings: dict[str, Any], which: Which) -> tuple[list[dict[str, Any]], list[str]]:
    def find(name: str) -> str | None:
        found = which(name)
        return str(Path(found).absolute()) if found else None

    notes: list[str] = []
    server, catalog = find("nx-mcp-codex"), find("nx-mcp-catalog")
    for exe, found in (("nx-mcp-codex", server), ("nx-mcp-catalog", catalog)):
        if not found:
            raise CodexConfigError(f"{exe} was not found on PATH. Install or upgrade conexus (uv tool install conexus, "
                                   f"then nx upgrade) so the servers have a command to start, then run this again")
    assert server and catalog
    entries: list[dict[str, Any]] = [
        {"name": "nexus", "command": server, "args": [], "tool_timeout_sec": NEXUS_TOOL_TIMEOUT_S, "env": HOST_ENV},
        {"name": "nexus-catalog", "command": catalog, "args": [], "env": HOST_ENV},
    ]
    if _enabled(settings, "conexus"):
        conexus, uv = _plugin_dir(home, settings, "conexus", "mcp/sequential_thinking.py"), find("uv")
        if conexus and uv:
            entries.append({"name": "sequential-thinking", "command": uv,
                            "args": [*_UV_RUN, str(conexus / "mcp/sequential_thinking.py")]})
        else:
            notes.append("sequential-thinking was not written: " + (
                "uv was not found on PATH" if not uv else "the conexus plugin's cached copy was not found") +
                "; the plugin's own server keeps running")
    if _enabled(settings, "sn"):
        sn = _plugin_dir(home, settings, "sn", "mcp.json")
        spec = (json.loads((sn / "mcp.json").read_text(encoding="utf-8")).get("mcpServers", {}).get("serena")
                if sn else None)
        command = find(spec["command"]) if spec else None
        if spec and command:
            entries.append({"name": "serena", "command": command,
                            "args": [a.replace("${PLUGIN_ROOT}", str(sn)) for a in spec.get("args", [])]})
        else:
            notes.append("serena was not written: " + (
                "the sn plugin's cached copy was not found" if not spec else f"{spec['command']} was not found on PATH") +
                "; the plugin's own server keeps running")
    return entries, notes


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError as exc:
        raise CodexConfigError(f"{path} is not UTF-8 ({exc}); nothing was changed") from exc


def _splice(text: str, block: str | None) -> str:
    """*text* with its marked block replaced by *block* (None removes it); a missing block is appended."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    span = _span([line.rstrip("\r\n") for line in lines])
    body = block.replace("\n", eol) if block else None
    if span is None:
        if body is None:
            return text
        if not text.strip():
            return body
        return (text if text.endswith("\n") else text + eol) + eol + body
    first, last = span
    before = lines[:first]
    if body is None and before and not before[-1].strip():
        before = before[:-1]  # the blank line that set the block off from the file's own content
    return "".join(before) + (body or "") + "".join(lines[last + 1:])


def sync_servers(home: Path | None = None, *, which: Which | None = None, dry_run: bool = False,
                 remove: bool = False) -> SyncResult:
    """Write (or with *remove*, take out) the marked block of Nexus servers in ``<home>/config.toml``."""
    home = home or codex_home()
    config = home / "config.toml"
    text = _read(config)
    lines = text.splitlines()
    span = _span(lines)
    outside = "\n".join(lines[:span[0]] + lines[span[1] + 1:]) if span else text
    try:
        settings = tomllib.loads(outside)
    except tomllib.TOMLDecodeError as exc:
        raise CodexConfigError(f"{config} does not parse as TOML ({exc}); nothing was changed. "
                               f"Fix the file, then run this again") from exc
    notes: list[str] = []
    names: tuple[str, ...] = ()
    block: str | None = None
    if not remove:
        entries, notes = _entries(home, settings, which or which_off_cwd)
        yours = set(settings.get("mcp_servers", {}))
        notes += [f"{e['name']} is defined outside the block (yours), so it was left alone" for e in entries
                  if e["name"] in yours]
        entries = [e for e in entries if e["name"] not in yours]
        names = tuple(e["name"] for e in entries)
        block = render_block(entries) if entries else None
    updated = _splice(text, block)
    if updated == text:
        return SyncResult("unchanged", config, None, names, notes)
    if dry_run:
        return SyncResult("would-write", config, None, names, notes)
    backup = None
    if config.exists():
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = config.with_name(f"{config.name}.nexus-backup-{stamp}")
        n = 1
        while backup.exists():
            backup = config.with_name(f"{config.name}.nexus-backup-{stamp}-{n}")
            n += 1
        shutil.copy2(config, backup)
    _write(config, updated)
    try:
        written = tomllib.loads(_read(config))
        if missing := set(names) - set(written.get("mcp_servers", {})):
            raise CodexConfigError(f"the written file lacks {sorted(missing)}")
    except (tomllib.TOMLDecodeError, CodexConfigError) as exc:
        if backup is not None:
            shutil.copy2(backup, config)
        else:
            config.unlink(missing_ok=True)
        raise CodexConfigError(f"the written {config} failed its check ({exc}); the original was restored") from exc
    return SyncResult("removed" if remove else "written", config, backup, names, notes)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
        if path.exists():
            shutil.copymode(path, temp)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def refresh_servers(home: Path | None = None, *, which: Which | None = None, dry_run: bool = False) -> str | None:
    """For ``nx upgrade``: bring an existing block up to date. None when there is no block or it is current."""
    config = (home or codex_home()) / "config.toml"
    try:
        if BEGIN not in _read(config):
            return None
        result = sync_servers(home, which=which, dry_run=dry_run)
    except CodexConfigError as exc:
        return f"Codex servers in {config} were not refreshed: {exc}"
    if result.status == "unchanged":
        return None
    if dry_run:
        return f"Codex servers in {config} would be refreshed."
    return f"Codex servers in {config} refreshed (previous file kept as {result.backup.name if result.backup else 'none'})."
