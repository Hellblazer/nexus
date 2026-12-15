# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Nexus agent profiles in a user's Codex agents directory (RDR-268 Step 9, nexus-c6t9v.2.6).

A Codex plugin is not relied on to ship agents: Codex 0.177.4 was seen to load agent roles from the user layer
(``$CODEX_HOME/agents``) and from a trusted project layer (``<project>/.codex/agents``); whether it loads or ignores a
plugin's own agents directory is untested, and Codex's loader source was not read (RDR-268). The Codex build renders one role file per shared role into the
conexus and conexus-prose-edit packages (``codex/<plugin>/agents/nexus-<role>.toml``, ``scripts/build_codex_plugins.py``).
This module copies the cached copies of those files, so they match the installed plugin version, into the agents
directory.

A file whose first line starts with :data:`MARKER` is managed: refreshed when the plugin changes, removed when a release
drops its role and by ``--remove``. A file without the marker is the user's and is never written, pruned or removed, even
when it has the name of one of ours (it is named in a note). When no plugin is enabled, or no enabled plugin's cached copy
has agents, nothing is written and nothing is pruned; when only one plugin is enabled, the managed profiles of the other are
pruned. ``nx upgrade`` refreshes existing managed files and never creates them: those in the user directory, and those in
each project directory that ``install-agents --project`` recorded (:data:`PROJECTS_FILE` in the Nexus config directory;
a project directory that is gone is skipped and dropped from the record).
"""
from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from nexus import config as _config
from nexus.codex_servers import CodexConfigError, _plugin_dir, _read, _write, codex_home

_log = structlog.get_logger(__name__)

#: First line of every generated role file (``scripts/build_codex_plugins.py`` ``MANAGED_MARKER``).
MARKER = "# conexus-managed role file"
#: A file the plugin's cached copy must hold for that copy to count as one with agents.
#: The project directories ``install-agents --project`` wrote into, one JSON list, in the Nexus config directory.
PROJECTS_FILE = "codex-agent-projects.json"
SENTINELS = {"conexus": "agents/nexus-code-review-expert.toml", "conexus-prose-edit": "agents/nexus-line-editor.toml"}


@dataclass
class AgentsResult:
    status: str  # written | unchanged | would-write | removed | none
    directory: Path
    written: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    notes: list[str] = field(default_factory=list)


def _projects() -> list[str]:
    try:
        data = json.loads((_config.nexus_config_dir() / PROJECTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [p for p in data if isinstance(p, str)] if isinstance(data, list) else []


def _save_projects(projects: list[str]) -> None:
    path = _config.nexus_config_dir() / PROJECTS_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, json.dumps(sorted(set(projects)), indent=1) + "\n")
    except OSError as exc:  # the record is a convenience for nx upgrade; an install does not fail on it
        _log.warning("codex_agent_projects_not_saved", path=str(path), error=str(exc))


def _remember(project: Path) -> None:
    here = str(project.resolve())
    known = _projects()
    if here not in known:
        _save_projects([*known, here])


def agents_dir(home: Path | None = None, project: Path | None = None) -> Path:
    return (project / ".codex" / "agents") if project else (home or codex_home()) / "agents"


def _managed(path: Path) -> bool:
    """True when *path* is a role file this module wrote: it opens with the marker."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return handle.readline().startswith(MARKER)
    except (OSError, UnicodeDecodeError):
        return False


def _sources(home: Path, settings: dict[str, Any]) -> dict[str, str]:
    """role file name -> text, from the newest cached copy of each enabled plugin that has agents."""
    found: dict[str, str] = {}
    for plugin, sentinel in SENTINELS.items():
        cached = _plugin_dir(home, settings, plugin, sentinel)
        if cached is None:
            continue
        for path in sorted((cached / "agents").glob("*.toml")):
            text = _read(path)
            if text.startswith(MARKER):
                found[path.name] = text
    return found


def sync_agents(home: Path | None = None, *, project: Path | None = None, dry_run: bool = False,
                remove: bool = False) -> AgentsResult:
    """Write (or with *remove*, take out) the managed role files in the agents directory of *home* or *project*."""
    home = home or codex_home()
    target = agents_dir(home, project)
    notes: list[str] = []
    existing = sorted(p for p in target.glob("*.toml") if p.is_file()) if target.is_dir() else []
    if remove:
        gone = tuple(p.name for p in existing if _managed(p))
        if gone and not dry_run:
            for name in gone:
                (target / name).unlink()
        if project and not dry_run:
            _save_projects([p for p in _projects() if p != str(project.resolve())])
        return AgentsResult("would-write" if gone and dry_run else "removed" if gone else "unchanged", target,
                            removed=gone, notes=notes)
    config = home / "config.toml"
    try:
        settings = tomllib.loads(_read(config))
    except tomllib.TOMLDecodeError as exc:
        raise CodexConfigError(f"{config} does not parse as TOML ({exc}); nothing was changed. "
                               f"Fix the file, then run this again") from exc
    sources = _sources(home, settings)
    if not sources:
        notes.append("the conexus plugin is not enabled, or its cached copy has no agent profiles (enable it with "
                     "`codex plugin add conexus@nexus-plugins`, then run this again), so none were written")
        return AgentsResult("none", target, notes=notes)
    mine = {p.name: p for p in existing}
    write: list[str] = []
    for name, text in sources.items():
        path = mine.get(name)
        if path is None:
            write.append(name)
        elif not _managed(path):
            notes.append(f"{path} is yours (it has no conexus marker line), so it was left alone and the profile {name} "
                         f"was not installed")
        elif _read(path) != text:
            write.append(name)
    prune = tuple(name for name, path in mine.items() if name not in sources and _managed(path))
    if not (write or prune):
        if project and not dry_run:
            _remember(project)
        return AgentsResult("unchanged", target, notes=notes)
    if dry_run:
        return AgentsResult("would-write", target, tuple(write), prune, notes)
    for name in write:
        _write(target / name, sources[name])
    for name in prune:
        (target / name).unlink()
    if project:
        _remember(project)
    return AgentsResult("written", target, tuple(write), prune, notes)


def _refresh_one(home: Path, target: Path, project: Path | None, dry_run: bool) -> str | None:
    if not target.is_dir() or not any(_managed(p) for p in target.glob("*.toml")):
        return None
    try:
        result = sync_agents(home, project=project, dry_run=dry_run)
    except CodexConfigError as exc:
        return f"Codex agent profiles in {target} were not refreshed: {exc}"
    if result.status in {"unchanged", "none"}:
        return None
    if dry_run:
        return f"Codex agent profiles in {target} would be refreshed."
    return (f"Codex agent profiles in {target} refreshed ({len(result.written)} written, {len(result.removed)} removed). "
            f"Start a new Codex session to load them.")


def refresh_agents(home: Path | None = None, *, dry_run: bool = False) -> str | None:
    """For ``nx upgrade``: bring managed role files up to date, in the user directory and in each recorded project directory.

    None when there are none or they are current. A recorded project whose directory is gone is skipped and, on a real run,
    dropped from the record; a project directory without managed files is skipped and left in it."""
    home = home or codex_home()
    notices = [_refresh_one(home, agents_dir(home), None, dry_run)]
    kept = []
    for name in _projects():
        project = Path(name)
        if not project.is_dir():
            continue
        kept.append(name)
        notices.append(_refresh_one(home, agents_dir(home, project), project, dry_run))
    if not dry_run and kept != _projects():
        _save_projects(kept)
    return "\n".join(n for n in notices if n) or None
