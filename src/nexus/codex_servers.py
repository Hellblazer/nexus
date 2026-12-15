# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Nexus servers in a user's Codex config (RDR-268, nexus-hxa24).

Codex gives every agent-plugin MCP server one shared tool-spec budget (8,000 bytes a spec, 64,000 in all) and a 300 s
tool timeout, and a plugin's ``mcp.json`` cannot raise either. A ``[mcp_servers.<name>]`` table of the same name in
``$CODEX_HOME/config.toml`` replaces the plugin's server and has neither limit. Setup writes those tables for the
the two servers of the conexus plugin that outgrow the budget (``nexus``, ``nexus-catalog``) and, when the sn plugin is
enabled, for ``serena``, with absolute paths so no ``PATH`` is needed at start. ``sequential-thinking`` stays the
plugin's own: its cached path carries the plugin version, so a block entry would dangle after Codex upgrades the plugin
by itself, and its spec fits the plugin budget once the two big servers leave it. ``nx upgrade`` refreshes the block,
because the paths change when the tool is reinstalled.

Everything lives between two marker lines. The rest of the file is never rewritten (Codex edits the file with ``toml_edit``,
which adds a new table, such as a project's trust, just above the END comment; a refresh or removal keeps every table in the
block that is not one of the installer's and moves it after the block), a file that does not parse is
refused, the file is backed up before a write (the newest :data:`MAX_BACKUPS` backups are kept) and checked with
``tomllib`` after it, and a failed check restores it. A ``config.toml`` that is a symlink is written through the link.
A server the user already defines outside the block is left alone. The block lists the servers this install wrote on a
line of its own; a table inside it under any other name, a ``serena`` the user added while sn was disabled included, is the user's
and is kept like Codex's. A block from an older install has no list: its tables count as ours only when they have the shape the
installer writes, and the command refuses when one has not. An entry point found inside an activated virtual
environment (a development checkout) is not written into a global config: the tool install's copy is used, or the
command refuses.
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
#: The servers the installer can write. Which of them a given block holds is recorded in the block itself (:data:`MANAGED_MARK`):
#: a table under one of these names that the line does not list, such as a ``serena`` the user added while sn was disabled,
#: is the user's.
KNOWN = frozenset({"nexus", "nexus-catalog", "serena"})
MANAGED_MARK = "# conexus-managed servers:"
_MARK = re.compile(r"^#\s*conexus-managed servers:\s*(.*?)\s*$")
#: Backups of config.toml kept (``config.toml.nexus-backup-<stamp>``); a backup holds a copy of everything in the file.
MAX_BACKUPS = 5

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


def render_block(entries: list[dict[str, Any]], subtables: dict[str, list[list[str]]] | None = None) -> str:
    """The marked block for *entries* (name, command, args, optional tool_timeout_sec and env), ending in a newline. A
    server's *subtables* (its name -> the lines of each table under it, as :func:`_server_subtables` returns them) follow
    its own table."""
    lines = [BEGIN, f"{MANAGED_MARK} {', '.join(e['name'] for e in entries)}"]
    for entry in entries:
        lines += ["", f"[mcp_servers.{_key(entry['name'])}]", f"command = {_string(entry['command'])}",
                  "args = [" + ", ".join(_string(a) for a in entry["args"]) + "]"]
        if "tool_timeout_sec" in entry:
            lines.append(f"tool_timeout_sec = {int(entry['tool_timeout_sec'])}")
        if entry.get("env"):
            lines.append("env = { " + ", ".join(f"{_key(k)} = {_string(v)}" for k, v in entry["env"].items()) + " }")
        for table in (subtables or {}).get(entry["name"], []):
            lines += ["", *table]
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


def _header_path(line: str) -> tuple[str, ...] | None:
    """The key path of a ``[table]`` or ``[[array]]`` header line, None for any other line (a key, a comment, a continuation
    line of an array that starts with a bracket)."""
    if not line.lstrip().startswith("["):
        return None
    try:
        node: Any = tomllib.loads(line.strip() + "\n")
    except tomllib.TOMLDecodeError:
        return None
    path: list[str] = []
    while isinstance(node, dict) and len(node) == 1:
        (key, node), = node.items()
        path.append(key)
        if isinstance(node, list) and node:
            node = node[-1]
    return tuple(path)


def _tables(inside: list[str]) -> list[tuple[tuple[str, ...], list[str]]]:
    """Each table of the block's lines as its key path and its own lines, with the comment lines directly above its header.
    Codex edits ``config.toml`` with ``toml_edit``, which adds a new table (a project's trust, a server of the user's, a
    setting of one of our servers) just above the trailing END comment, inside the block.
    A line before the first header that is not a comment is a key of no table of ours: the block cannot be told from a
    hand edit, so it is refused."""
    heads = [i for i, line in enumerate(inside) if _header_path(line.rstrip("\r\n")) is not None]
    for line in inside[:heads[0] if heads else len(inside)]:
        if line.strip() and not line.lstrip().startswith("#"):
            raise CodexConfigError(f"the Nexus block in config.toml holds a line outside any table ({line.strip()!r}); move it "
                                   f"out of the block by hand, then run the command again")
    starts = []
    for i in heads:
        while i > 0 and inside[i - 1].lstrip().startswith("#"):
            i -= 1
        starts.append(i)
    tables = []
    for n, head in enumerate(heads):
        path = _header_path(inside[head].rstrip("\r\n")) or ()
        body = inside[starts[n]:(starts[n + 1] if n + 1 < len(starts) else len(inside))]
        while body and not body[-1].strip():
            body = body[:-1]
        tables.append((path, body))
    return tables


def _under(path: tuple[str, ...], managed: frozenset[str]) -> bool:
    """Whether *path* is the table of a managed server or one below it."""
    return len(path) >= 2 and path[0] == "mcp_servers" and path[1] in managed


def _foreign_tables(inside: list[str], managed: frozenset[str]) -> list[tuple[tuple[str, ...], list[str]]]:
    """The tables of the block that are not the installer's, which are kept and moved after the block. The installer owns
    the table of each *managed* server (exactly ``mcp_servers.<name>``) and nothing below it: a table Codex or the user
    adds under one of them is the user's (:func:`_server_subtables`)."""
    return [(path, body) for path, body in _tables(inside) if not _under(path, managed)]


def _server_subtables(inside: list[str], managed: frozenset[str]) -> dict[str, list[list[str]]]:
    """The tables below a managed server's own (``mcp_servers.<name>.tools.x``), by server name. They are the user's and stay
    with their server, inside the block, for as long as the server is written."""
    found: dict[str, list[list[str]]] = {}
    for path, body in _tables(inside):
        if len(path) > 2 and _under(path, managed):
            found.setdefault(path[1], []).append(body)
    return found


def _looks_written_by_us(name: str, table: dict[str, Any]) -> bool:
    """Whether *table* is what the installer writes for *name*, whatever path it was written with (a block that predates
    :data:`MANAGED_MARK` has no list of its servers, and the entry points move when the tool is reinstalled)."""
    command = Path(str(table.get("command", ""))).name
    args = table.get("args", [])
    if name in ("nexus", "nexus-catalog"):
        exe, timeout = {"nexus": ("nx-mcp-codex", NEXUS_TOOL_TIMEOUT_S), "nexus-catalog": ("nx-mcp-catalog", None)}[name]
        return (command == exe and args == [] and table.get("env") == HOST_ENV and table.get("tool_timeout_sec") == timeout
                and set(table) <= {"command", "args", "env", "tool_timeout_sec"})
    return (command in ("uvx", "uv") and isinstance(args, list) and "serena" in args and "--from" in args
            and set(table) <= {"command", "args"})


_OWN_KEYS = frozenset({"command", "args", "env", "tool_timeout_sec"})


def _managed(inside: list[str]) -> frozenset[str]:
    """The servers the block's installer wrote: the names its :data:`MANAGED_MARK` line lists. A block with no such line
    was written by an older install; a table in it counts as the installer's only if it has the shape the installer
    writes, and a table under a managed name that has not is refused rather than guessed at."""
    for line in inside:
        if found := _MARK.match(line.rstrip("\r\n")):
            return frozenset(n.strip() for n in found[1].split(",") if n.strip()) & KNOWN
    try:
        tables = tomllib.loads("\n".join(inside)).get("mcp_servers", {})
    except tomllib.TOMLDecodeError as exc:
        raise CodexConfigError(f"the Nexus block in config.toml does not parse as TOML ({exc}); fix or delete the lines between "
                               f"the markers by hand, then run the command again") from exc
    ours = {name for name, table in tables.items() if name in KNOWN and isinstance(table, dict) and _looks_written_by_us(name, table)}
    if unsure := sorted(n for n in tables if n in KNOWN and n not in ours):
        raise CodexConfigError(
            f"the Nexus block in config.toml has no list of the servers it wrote, and [mcp_servers.{unsure[0]}] in it is not "
            f"the entry this installer writes, so it may be yours. Move it out of the block by hand, then run the command again")
    return frozenset(ours)


def _holds(actual: Any, expected: Any) -> bool:
    """Whether *actual* contains everything in *expected*: tables key by key, arrays item by item, anything else equal."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and _holds(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and all(any(_holds(a, item) for a in actual) for item in expected)
    return actual == expected


def _check_foreign_kept(inside: list[str], managed: frozenset[str], updated: str, kept: frozenset[str] = frozenset()) -> None:
    """Refuse a rewrite that changed what is in the block and is not the installer's. The tables are told apart by their
    header lines, and a line that looks like a header inside a multi-line string or array is not one; so the tables the
    block held, parsed as TOML, must all be in the file about to be written, or nothing is written. The tables under a
    managed server are held to the same, for each server in *kept*."""
    try:
        held = tomllib.loads("\n".join(inside))
        written = tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise CodexConfigError(f"the Nexus block in config.toml could not be rewritten safely ({exc}); nothing was changed. Move "
                               f"what is not ours out of the block by hand, then run the command again") from exc
    servers = {k: v for k, v in held.get("mcp_servers", {}).items() if k not in managed}
    for name in kept & managed:  # what is under a server we write: its own keys are regenerated, the tables below stay
        below = {k: v for k, v in held.get("mcp_servers", {}).get(name, {}).items()
                 if isinstance(v, (dict, list)) and k not in _OWN_KEYS}
        if below:
            servers[name] = below
    expected = {k: v for k, v in held.items() if k != "mcp_servers"} | ({"mcp_servers": servers} if servers else {})
    if not _holds(written, expected):
        raise CodexConfigError(
            "a table inside the Nexus block in config.toml would change when it is moved out (a line in it looks like a table "
            "header, as one does inside a multi-line string or array); nothing was changed. Move what is not ours out of the "
            "block by hand, then run the command again")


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


def _tool_bin_dir() -> Path:
    """Where ``uv tool install`` puts the entry points: ``UV_TOOL_BIN_DIR``, ``XDG_BIN_HOME``, else ``~/.local/bin``."""
    for var in ("UV_TOOL_BIN_DIR", "XDG_BIN_HOME"):
        if os.environ.get(var):
            return Path(os.environ[var])
    return Path.home() / ".local" / "bin"


def _outside_venv(found: str, notes: list[str]) -> str:
    """*found*, unless it lies inside the activated virtual environment: a development checkout's entry point is not a
    path to put in the user's global config, so the tool install's copy stands in, or the command refuses."""
    venv = os.environ.get("VIRTUAL_ENV")
    if not venv or not Path(found).is_relative_to(Path(venv).absolute()):
        return found
    exe = Path(found).name
    tool = _tool_bin_dir() / exe
    if tool.is_file() and os.access(tool, os.X_OK):
        notes.append(f"{exe} was found in the activated virtual environment {venv}; the tool install's {tool} was written instead")
        return str(tool)
    raise CodexConfigError(
        f"{exe} was found only in the activated virtual environment {venv}, which is not a place for a global Codex config "
        f"to point. Install conexus as a tool (uv tool install conexus --python 3.12, then nx self install), or update it (nx self "
        f"install, then nx upgrade), or deactivate the environment and run this again")


def _entries(home: Path, settings: dict[str, Any], which: Which) -> tuple[list[dict[str, Any]], list[str]]:
    def find(name: str) -> str | None:
        found = which(name)
        return str(Path(found).absolute()) if found else None

    notes: list[str] = []
    server, catalog = find("nx-mcp-codex"), find("nx-mcp-catalog")
    for exe, found in (("nx-mcp-codex", server), ("nx-mcp-catalog", catalog)):
        if not found:
            raise CodexConfigError(f"{exe} was not found on PATH. Install conexus (uv tool install conexus --python 3.12, then nx self "
                                   f"install), or update it (nx self install, then nx upgrade), so the servers have a "
                                   f"command to start, then run this again")
    assert server and catalog
    server, catalog = _outside_venv(server, notes), _outside_venv(catalog, notes)
    entries: list[dict[str, Any]] = [
        {"name": "nexus", "command": server, "args": [], "tool_timeout_sec": NEXUS_TOOL_TIMEOUT_S, "env": HOST_ENV},
        {"name": "nexus-catalog", "command": catalog, "args": [], "env": HOST_ENV},
    ]
    if _enabled(settings, "sn"):
        sn = _plugin_dir(home, settings, "sn", "mcp.json")
        spec = (json.loads((sn / "mcp.json").read_text(encoding="utf-8")).get("mcpServers", {}).get("serena")
                if sn else None)
        command = find(spec["command"]) if spec else None
        if spec and command:
            try:
                command = _outside_venv(command, notes)
            except CodexConfigError as exc:
                notes.append(f"serena was not written: {exc}; the plugin's own server keeps running")
                return entries, notes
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


def _splice(text: str, block: str | None, foreign: list[tuple[tuple[str, ...], list[str]]] | None = None) -> str:
    """*text* with its marked block replaced by *block* (None removes it); a missing block is appended. The *foreign*
    tables (:func:`_foreign_tables`) follow the block, or stand where it was when it is removed."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    span = _span([line.rstrip("\r\n") for line in lines])
    body = block.replace("\n", eol) if block else None
    tables = [eol.join(line.rstrip("\r\n") for line in table) + eol for _path, table in foreign or []]
    if span is None:
        if body is None:
            return text
        if not text.strip():
            return body
        return (text if text.endswith("\n") else text + eol) + eol + body
    first, last = span
    before = lines[:first]
    after = lines[last + 1:]
    if body is None and not tables and before and not before[-1].strip():
        before = before[:-1]  # the blank line that set the block off from the file's own content
    middle = (body or "") + "".join((eol if n or body else "") + table for n, table in enumerate(tables))
    return "".join(before) + middle + "".join(after)


def sync_servers(home: Path | None = None, *, which: Which | None = None, dry_run: bool = False,
                 remove: bool = False) -> SyncResult:
    """Write (or with *remove*, take out) the marked block of Nexus servers in ``<home>/config.toml``."""
    home = home or codex_home()
    config = home / "config.toml"
    text = _read(config)
    lines = text.splitlines()
    span = _span(lines)
    inside = lines[span[0] + 1:span[1]] if span else []
    managed = _managed(inside)
    foreign = _foreign_tables(inside, managed) if span else []
    subtables = _server_subtables(inside, managed) if span else {}
    outside = "\n".join(lines[:span[0]] + lines[span[1] + 1:] + [line for _path, table in foreign for line in ["", *table]]) if span else text
    try:
        settings = tomllib.loads(outside)
    except tomllib.TOMLDecodeError as exc:
        raise CodexConfigError(f"{config} does not parse as TOML ({exc}); nothing was changed. "
                               f"Fix the file, then run this again") from exc
    notes: list[str] = [f"[{'.'.join(path)}] was added inside the block (Codex does that); it is kept and moved after the block"
                        for path, _table in foreign]
    names: tuple[str, ...] = ()
    block: str | None = None
    if not remove:
        entries, entry_notes = _entries(home, settings, which or which_off_cwd)
        notes += entry_notes
        yours = set(settings.get("mcp_servers", {}))
        notes += [f"{e['name']} is defined outside the block (yours), so it was left alone" for e in entries
                  if e["name"] in yours]
        entries = [e for e in entries if e["name"] not in yours]
        names = tuple(e["name"] for e in entries)
        kept_below = {n: tables for n, tables in subtables.items() if n in names}
        block = (render_block(entries, kept_below) if kept_below else render_block(entries)) if entries else None
    kept = frozenset(n for n in subtables if n in names)
    notes += [f"{len(tables)} table(s) under [mcp_servers.{_key(n)}] were removed with the server they configure"
              for n, tables in subtables.items() if n not in kept]
    updated = _splice(text, block, foreign)
    if span:
        _check_foreign_kept(inside, managed, updated, kept)
    if updated == text:
        return SyncResult("unchanged", config, None, names, notes)
    if dry_run:
        return SyncResult("would-write", config, None, names, notes)
    backup = None
    if config.exists():
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        taken = [int(m[2] or 0) for path in config.parent.glob(f"{config.name}.nexus-backup-{stamp}*")
                 if (m := _BACKUP.search(path.name))]
        # one more than the highest taken, never a gap left by a pruned backup: the name order is the age order
        backup = config.with_name(f"{config.name}.nexus-backup-{stamp}" + (f"-{max(taken) + 1}" if taken else ""))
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
    _prune_backups(config)  # after the check: a failed one restores from the new backup
    return SyncResult("removed" if remove else "written", config, backup, names, notes)


_BACKUP = re.compile(r"\.nexus-backup-(\d{8}T\d{6}Z)(?:-(\d+))?$")


def _prune_backups(config: Path) -> None:
    """Keep the newest :data:`MAX_BACKUPS` of ``config.toml.nexus-backup-*``; the name's stamp orders them."""
    found = []
    for path in config.parent.glob(config.name + ".nexus-backup-*"):
        if m := _BACKUP.search(path.name):
            found.append(((m[1], int(m[2] or 0)), path))
    for _, path in sorted(found)[:-MAX_BACKUPS]:
        path.unlink(missing_ok=True)


def _write(path: Path, text: str) -> None:
    """Replace *path* (through a symlink: the link's target) with *text*, atomically."""
    path = path.resolve()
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
