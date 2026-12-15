# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx codex``: the Codex side of setup (RDR-268, nexus-hxa24)."""
from __future__ import annotations

from pathlib import Path

import click

from nexus import codex_servers


@click.group("codex")
def codex_group() -> None:
    """Set up Nexus for the Codex CLI and app."""


@codex_group.command("install-servers")
@click.option("--home", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="Codex home (default: $CODEX_HOME, else ~/.codex).")
@click.option("--dry-run", is_flag=True, help="Say what would change and write nothing.")
@click.option("--remove", is_flag=True, help="Take the Nexus block out of config.toml.")
def install_servers_cmd(home: Path | None, dry_run: bool, remove: bool) -> None:
    """Write the Nexus MCP servers into Codex's user config.

    Adds [mcp_servers.nexus], nexus-catalog and sequential-thinking (and serena when the sn
    plugin is enabled) between two marker lines in config.toml. Same names as the plugin's
    servers, so they replace it and escape Codex's 64,000-byte tool budget; nexus gets a
    600 s tool timeout. Nothing outside the markers changes, the file is backed up first, and
    a file that does not parse is refused. Run it again after nx upgrade changes the install
    paths (nx upgrade does that for you once the block exists).
    """
    try:
        result = codex_servers.sync_servers(home, dry_run=dry_run, remove=remove)
    except codex_servers.CodexConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    verb = {"written": "Wrote", "unchanged": "Already up to date:", "would-write": "Would write",
            "removed": "Removed the Nexus servers from"}[result.status]
    click.echo(f"{verb} {result.path}" + (f" ({', '.join(result.servers)})" if result.servers and not remove else ""))
    if result.backup:
        click.echo(f"Previous file kept as {result.backup}")
    for note in result.notes:
        click.echo(f"Note: {note}")
    if result.status in {"written", "would-write"}:
        click.echo("Start a new Codex session to load them.")
