# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx codex``: the Codex side of setup (RDR-268, nexus-hxa24)."""
from __future__ import annotations

from pathlib import Path

import click

from nexus import codex_agents, codex_servers

_HOME = click.option("--home", type=click.Path(file_okay=False, path_type=Path), default=None,
                     help="Codex home (default: $CODEX_HOME, else ~/.codex).")


@click.group("codex")
def codex_group() -> None:
    """Set up Nexus for the Codex CLI and app."""


def _say_agents(result: codex_agents.AgentsResult, *, remove: bool) -> None:
    where = result.directory
    if result.status == "removed":
        click.echo(f"Removed {len(result.removed)} agent profiles from {where}")
    elif result.status == "would-write":
        click.echo(f"Would {'remove' if remove else 'write'} {len(result.removed if remove else result.written)} agent "
                   f"profiles {'from' if remove else 'to'} {where}"
                   + (f" and remove {len(result.removed)} dropped ones" if result.written and result.removed else ""))
    elif result.status == "written":
        click.echo(f"Wrote {len(result.written)} agent profiles to {where}"
                   + (f" and removed {len(result.removed)} dropped ones" if result.removed else ""))
    elif result.status == "unchanged":
        click.echo(f"Already up to date: {where} (agent profiles)")
    for note in result.notes:
        click.echo(f"Note: {note}")


@codex_group.command("install-servers")
@_HOME
@click.option("--dry-run", is_flag=True, help="Say what would change and write nothing.")
@click.option("--remove", is_flag=True, help="Take the Nexus block out of config.toml and the agent profiles out of agents/.")
@click.option("--no-agents", is_flag=True, help="Leave the agent profiles alone (see nx codex install-agents).")
def install_servers_cmd(home: Path | None, dry_run: bool, remove: bool, no_agents: bool) -> None:
    """Write the Nexus MCP servers and agent profiles into Codex's user config.

    Adds [mcp_servers.nexus] and nexus-catalog (and serena when the sn plugin is
    enabled) between two marker lines in config.toml. Same names as the plugin's
    servers, so they replace it and escape Codex's 64,000-byte tool budget; nexus gets a
    600 s tool timeout. Nothing outside the markers changes, the file is backed up first, and
    a file that does not parse is refused. Run it again after nx upgrade changes the install
    paths (nx upgrade does that for you once the block exists).

    Also copies the plugin's agent profiles (nexus-code-review-expert and the
    rest) into $CODEX_HOME/agents, because a Codex plugin cannot ship agents.
    A profile file carries a marker line; a file of yours without it is never
    touched. --no-agents skips them.
    """
    try:
        result = codex_servers.sync_servers(home, dry_run=dry_run, remove=remove)
        profiles = None if no_agents else codex_agents.sync_agents(home, dry_run=dry_run, remove=remove)
    except codex_servers.CodexConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    verb = {"written": "Wrote", "unchanged": "Already up to date:", "would-write": "Would write",
            "removed": "Removed the Nexus servers from"}[result.status]
    click.echo(f"{verb} {result.path}" + (f" ({', '.join(result.servers)})" if result.servers and not remove else ""))
    if result.backup:
        click.echo(f"Previous file kept as {result.backup}")
    for note in result.notes:
        click.echo(f"Note: {note}")
    if profiles is not None:
        _say_agents(profiles, remove=remove)
    if result.status in {"written", "would-write"} or (profiles is not None and profiles.status in {"written", "would-write"}):
        click.echo("Start a new Codex session to load them.")


@codex_group.command("install-agents")
@_HOME
@click.option("--project", type=click.Path(file_okay=False, exists=True, path_type=Path), default=None,
              help="Install into <project>/.codex/agents instead of the Codex home's agents directory.")
@click.option("--dry-run", is_flag=True, help="Say what would change and write nothing.")
@click.option("--remove", is_flag=True, help="Take the managed profiles out.")
def install_agents_cmd(home: Path | None, project: Path | None, dry_run: bool, remove: bool) -> None:
    """Install the Nexus agent profiles into Codex's agents directory.

    Copies the conexus plugin's cached agent profiles (nexus-code-review-expert,
    nexus-substantive-critic, nexus-developer and the rest) to $CODEX_HOME/agents,
    or to <project>/.codex/agents with --project (Codex reads a project's agents
    only when it trusts the project). The plugin must be enabled. Each file
    starts with a marker line; a file of yours without it is never overwritten,
    pruned or removed. A second run with nothing changed writes nothing.
    """
    try:
        result = codex_agents.sync_agents(home, project=project, dry_run=dry_run, remove=remove)
    except codex_servers.CodexConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    if result.status == "none":
        raise click.ClickException(" ".join(result.notes))
    _say_agents(result, remove=remove)
    if result.status == "written":
        click.echo("Start a new Codex session to load them."
                   + (" Codex reads a project's .codex/agents only when it trusts the project." if project else ""))
