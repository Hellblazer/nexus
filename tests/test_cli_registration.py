# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-j738q; src/nexus/cli.py,src/nexus/commands
# class: U
"""Verify all CLI command groups are registered in cli.py.

Catches the class of bug where a command file exists in commands/
but is not wired into the main CLI group.
"""
from pathlib import Path

import pytest

# A repo-structure census in the default loop: scripts/meta_tests.py runs it before a push
# when the diff reaches what it scans.
pytestmark = pytest.mark.census

COMMANDS_DIR = Path(__file__).parent.parent / "src" / "nexus" / "commands"

# Files that are NOT top-level click command groups (helpers, hidden internals, and subcommand modules that
# another group registers: service_pg_upgrade.py is `nx daemon service pg-upgrade`, added to daemon.py's
# service group, which tests/test_service_pg_upgrade.py invokes by that path; nexus-j738q; likewise
# service_note_uri_pairs.py is `nx daemon service note-uri-pairs`, pinned below and by
# tests/test_service_note_uri_pairs.py; nexus-bivz3.28; preflight_doctor.py and claude_md_language.py are blocks of
# `nx command-context nx-preflight`, split out of command_context.py to keep it under its size ceiling, GH #1689;
# pdf_process_preamble.py holds the PDF list and subject blocks of `nx command-context pdf-process`;
# commit_scope_block.py is the project's commit-scope audit block of `nx command-context continuation`, nexus-sby49)
_NOT_COMMANDS = {
    "_helpers.py", "_provision.py", "__init__.py", "__pycache__", "service_pg_upgrade.py", "service_note_uri_pairs.py",
    "preflight_doctor.py", "claude_md_language.py", "pdf_process_preamble.py", "commit_scope_block.py",
    "continuation_context.py",  # the body of command_context continuation (nexus-od6ju.2)
    "continuation_target.py",  # helper for command_context continuation --target (nexus-7t5q1)
}


def _command_modules() -> list[str]:
    """Return the module names of all command files in commands/."""
    return sorted(
        f.stem for f in COMMANDS_DIR.glob("*.py")
        if f.name not in _NOT_COMMANDS and not f.name.startswith("_")
    )


def test_all_command_modules_registered():
    """Every command module in commands/ must be registered in cli.py."""
    from nexus.cli import main

    registered_names = {cmd for cmd in main.commands}
    modules = _command_modules()

    # Map module names to expected CLI command name(s). A value may be a
    # single name or a list when one module registers multiple commands via
    # several add_command() calls (all of which must be present).
    _MODULE_TO_CLI = {
        "agents_cmd": "agents",
        "aura_cmd": "aura",
        "backup_cmd": "backup",
        "ci_cmd": "ci",
        "codex_cmd": "codex",
        "command_context": "command-context",
        "config_cmd": "config",
        "context_cmd": "context",
        "migration_audit_cmd": "migration-audit",
        "doctor": "doctor",
        "group_cmd": "group",
        "hook": "hook",
        "identity_cmd": "identity",
        "mineru": "mineru",
        # `self.py` would be a confusing module name next to the keyword;
        # `self_cmd` -> `self` follows config_cmd/search_cmd/service_cmd.
        "self_cmd": "self",
        "search_cmd": "search",
        "service_cmd": "service",
        "settings_cmd": "settings",
        "storage_cmd": "storage",
        "taxonomy_cmd": "taxonomy",
        "telemetry_cmd": "telemetry",
        "tenant_cmd": "tenant",
        "tuple_cmd": "tuple",
        "tier_status": "tier-status",
        "answer_runs": "answer-runs",
        "run_cmd": "run",
    }

    missing = []
    for mod in modules:
        expected = _MODULE_TO_CLI.get(mod, mod)
        expected_names = [expected] if isinstance(expected, str) else expected
        for name in expected_names:
            if name not in registered_names:
                missing.append(f"{mod} (expected CLI name: {name})")

    assert not missing, (
        f"Command modules not registered in cli.py: {missing}. "
        f"Registered: {sorted(registered_names)}"
    )


def test_taxonomy_subcommands_exist():
    """All 12 taxonomy subcommands must be registered."""
    from nexus.commands.taxonomy_cmd import taxonomy

    expected = {
        "status", "discover", "list", "show", "review", "label",
        "assign", "rename", "merge", "split", "links", "rebuild",
    }
    actual = set(taxonomy.commands)
    missing = expected - actual
    assert not missing, f"Missing taxonomy subcommands: {missing}"


def test_mcp_hooks_registered():
    """Post-store hooks land in their declared chains after install_default_hooks.

    Post-RDR-118-successor refactor: the three hook chains live on
    per-invocation ``HookRegistry`` instances rather than module-level
    globals. ``install_default_hooks(registry)`` wires the load-bearing
    default consumers onto every registry the entry points construct;
    this test pins their order on a fresh registry built the same way.

    RDR-095 + symmetric-fire follow-up: taxonomy + chash dual-write are
    batch-only registrations (the batch hook handles single-document MCP
    events via 1-element batches). Single-doc chain is empty by default;
    future single-doc-only consumers (RDR-089 aspect extraction) will
    add themselves here.
    """
    from nexus.hook_registry import HookRegistry, install_default_hooks

    registry = HookRegistry()
    install_default_hooks(registry)

    batch_names = [h.__name__ for h in registry._batch]
    # RDR-108 D2 (nexus-572g): manifest_write_batch_hook joins the chain
    # so chunk batches landing in T3 update the catalog manifest at the
    # same boundary that chash_dual_write and taxonomy_assign run on.
    # RDR-187 (nexus-piwya.4): the chash dual-write hook is retired — the
    # chunks tables are the chash store; the exact-order assert keeps its
    # absence pinned here too.
    assert batch_names == [
        "taxonomy_assign_batch_hook",
        "manifest_write_batch_hook",
    ], f"unexpected batch chain order: {batch_names}"

    single_names = [h.__name__ for h in registry._single]
    # Single-doc chain may be empty or carry only future hooks; assert
    # the legacy taxonomy_assign_hook is gone.
    assert "taxonomy_assign_hook" not in single_names


def test_nexus_mcp_tools_registered():
    """All expected MCP tools must be registered on the nexus server."""
    from nexus.mcp.core import mcp

    tools = set(mcp._tool_manager._tools)
    expected = {
        "search", "query", "store_put", "store_get", "store_list",
        "memory_put", "memory_get", "memory_search", "memory_delete",
        "memory_consolidate", "scratch", "scratch_manage",
        "collection_list", "answer_plan_save", "answer_plan_search",
    }
    missing = expected - tools
    assert not missing, f"Missing nexus MCP tools: {missing}"


def test_catalog_mcp_tools_registered():
    """All expected MCP tools must be registered on the catalog server."""
    from nexus.mcp.catalog import mcp

    tools = set(mcp._tool_manager._tools)
    expected = {
        "search", "show", "list", "register", "update",
        "link", "links", "link_query", "resolve", "stats",
    }
    missing = expected - tools
    assert not missing, f"Missing catalog MCP tools: {missing}"


def test_cli_import_enables_line_buffered_stdio():
    """Issue #370: importing nexus.cli must reconfigure stdout/stderr
    to line-buffered so long-running commands flush progress lines
    in non-interactive contexts (background, piped, subprocess).

    Python's default in non-TTY contexts is FULL buffering, which
    swallows 10+ minutes of progress on large repo indexes.
    """
    import sys
    # Re-import is a no-op if already imported, but the side effect
    # (reconfigure) ran once at module load time.
    import nexus.cli  # noqa: F401
    assert sys.stdout.line_buffering, (
        "nexus.cli import must enable line-buffering on stdout"
    )
    assert sys.stderr.line_buffering, (
        "nexus.cli import must enable line-buffering on stderr"
    )
