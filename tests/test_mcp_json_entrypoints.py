# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""conexus/.mcp.json's declared server commands resolve to the intended
console-script entry points (nexus-cnzei.5, nexus-cnzei.1 critic-pass
finding 3, T2 nexus/cnzei1-critic-pass-2026-09-13).

Finding 3 flagged this as a pre-existing, orthogonal gap: no test parsed
``.mcp.json`` against the packaged entry points, or asserted the declared
command resolves to the intended module. This is that test -- config/
deployment-layer wiring, not application code, but still load-bearing: a
``command`` in ``.mcp.json`` that no longer matches a real
``[project.scripts]`` entry (or that resolves to the wrong module) breaks
every session that loads the plugin, silently, with no test failure
anywhere else in the suite.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import json
import pathlib
import tomllib

from tests._hook_wiring import NX_LAUNCH, launched_program

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_MCP_JSON = _REPO_ROOT / "conexus" / ".mcp.json"
_PYPROJECT = _REPO_ROOT / "pyproject.toml"

#: Servers in conexus/.mcp.json backed by THIS repo's own console scripts
#: (as opposed to sequential-thinking, a plugin-local script started through
#: uv, which has no pyproject.toml entry to check against; its launch is
#: pinned by tests/test_plugin_mcp_windows_launch.py).
_LOCAL_SERVERS = {
    "nexus": "nx-mcp",
    "nexus-catalog": "nx-mcp-catalog",
}

#: The module each local server's console script MUST resolve to. A drift
#: here (command renamed to point at the wrong module) would silently wire
#: a session to the wrong tool set.
_EXPECTED_MODULE = {
    "nexus": "nexus.mcp.core",
    "nexus-catalog": "nexus.mcp.catalog",
}


def _load_mcp_json() -> dict:
    return json.loads(_MCP_JSON.read_text())


def _load_console_scripts() -> dict[str, str]:
    with _PYPROJECT.open("rb") as f:
        data = tomllib.load(f)
    return data["project"]["scripts"]


def _launched_console_script(server_cfg: dict) -> str | None:
    """The console script a server entry ends up running.

    Since RDR-228 a local server is ``uv tool run ... python
    ${CLAUDE_PLUGIN_ROOT}/launch/nx_launch.py <console-script>``, so the program
    is the launcher's argument, not the entry's ``command``. ``None`` for any
    entry that is not in the launcher form.
    """
    program = launched_program({"command": server_cfg.get("command"), "args": server_cfg.get("args")})
    return program[0] if len(program) == 1 else None


def test_every_local_server_command_is_a_declared_console_script() -> None:
    """The plugin spawns each local server as ``nx_launch.py <console-script>``. Resolve that name the way the
    spawn does, through the installed distribution's console-script entry points, and load it: a name that no
    longer matches a real entry point, or one whose target does not import to a callable, breaks every session
    that loads the plugin with no failure anywhere else."""
    mcp_json = _load_mcp_json()
    installed = {ep.name: ep for ep in importlib.metadata.entry_points(group="console_scripts")}
    declared = _load_console_scripts()
    for server_name, expected_command in _LOCAL_SERVERS.items():
        assert server_name in mcp_json, f"{server_name!r} missing from {_MCP_JSON.relative_to(_REPO_ROOT)}"
        launched = _launched_console_script(mcp_json[server_name])
        assert launched == expected_command, (
            f"{server_name!r} in .mcp.json launches {launched!r} through {NX_LAUNCH}, expected "
            f"{expected_command!r} (this test's own fixture is stale, .mcp.json drifted, or the entry left the "
            "launcher form)"
        )
        assert launched in declared, (
            f".mcp.json launches {launched!r} for server {server_name!r}, but pyproject.toml [project.scripts] has "
            "no such entry point -- the plugin would fail to spawn this server"
        )
        assert launched in installed, (
            f".mcp.json launches {launched!r} for server {server_name!r}, but the installed conexus declares no "
            "such console script -- the plugin would fail to spawn this server (run `uv sync` if pyproject.toml "
            "just gained it)"
        )
        assert installed[launched].module == _EXPECTED_MODULE[server_name], installed[launched]
        assert callable(installed[launched].load()), installed[launched]


def test_console_script_target_resolves_to_the_intended_module_and_callable() -> None:
    scripts = _load_console_scripts()
    for server_name, command in _LOCAL_SERVERS.items():
        target = scripts[command]  # e.g. "nexus.mcp.core:main"
        module_path, _, func_name = target.partition(":")
        assert module_path == _EXPECTED_MODULE[server_name], (
            f"console script {command!r} points at module {module_path!r}, "
            f"expected {_EXPECTED_MODULE[server_name]!r} for server "
            f"{server_name!r} -- .mcp.json's command would spawn the wrong "
            "tool set"
        )
        mod = importlib.import_module(module_path)
        assert hasattr(mod, func_name), (
            f"{module_path}.{func_name} (the {command!r} entry point) does "
            "not exist"
        )
        assert callable(getattr(mod, func_name))


def test_console_script_module_exposes_the_expected_fastmcp_server() -> None:
    """The resolved module's ``mcp`` object is a MCPServer server with the
    server name .mcp.json's client-facing key implies (RDR-062 split)."""
    for server_name, module_path in _EXPECTED_MODULE.items():
        mod = importlib.import_module(module_path)
        assert hasattr(mod, "mcp"), f"{module_path} has no module-level `mcp` MCPServer instance"
        assert mod.mcp.name == server_name, (
            f"{module_path}.mcp.name is {mod.mcp.name!r}, expected "
            f"{server_name!r} to match its .mcp.json server key"
        )


# --------------------------------------------------------------------------
# env values must be usable as-is (bead nexus-2xso4)
# --------------------------------------------------------------------------

#: Every .mcp.json this repo ships. sn's is checked too: the defect is a
#: property of MCP env blocks, not of one plugin, and sn happens to be
#: clean today only because it declares no env at all.
_ALL_MCP_JSON = (
    _REPO_ROOT / "conexus" / ".mcp.json",
    _REPO_ROOT / "sn" / ".mcp.json",
)


def _declared_env() -> list[tuple[str, str, str, str]]:
    """(file, server, key, value) for every env entry in every .mcp.json."""
    out = []
    for path in _ALL_MCP_JSON:
        if not path.is_file():
            continue
        for server, cfg in json.loads(path.read_text()).items():
            for key, value in (cfg.get("env") or {}).items():
                out.append((path.name, server, key, str(value)))
    return out


def test_no_mcp_env_value_is_an_unexpanded_placeholder() -> None:
    """Claude Code does not expand ``${...}`` inside an MCP env block.

    conexus/.mcp.json set CLAUDE_PLUGIN_ROOT to the literal string
    ``${CLAUDE_PLUGIN_ROOT}`` for both servers, so every nx-mcp and
    nx-mcp-catalog process carried that text as the value. Measured
    2026-09-20 on all six such processes on one box across three
    repositories, so it was every conexus user, not a local quirk.

    It is worse than leaving the variable unset. A non-empty literal is
    TRUTHY, so every caller that tested it for truth took the env branch
    and built a path that can never exist, and the documented unset
    fallback never ran. Three hooks were silently dead: the session-end
    verification config read empty so on_stop was false, every dispatched
    subagent lost its whole T2 Memory section, and the RDR-205 ledger
    projection wrote nothing for ten days.

    There is no correct value to substitute -- no expansion syntax
    reaches an MCP env block -- so the rule is simply that a value here
    must be usable exactly as written.
    """
    offenders = [
        f"{f}: {server}.env.{key} = {value!r}"
        for f, server, key, value in _declared_env()
        if "${" in value or value.startswith("$")
    ]
    assert not offenders, (
        "an MCP server env value is an unexpanded placeholder; Claude Code "
        "passes it through literally, and a non-empty literal is truthy, so "
        "it reads as a valid value everywhere downstream. Either give a real "
        "value or drop the entry — an unset variable is strictly better than "
        f"a fake one. Offenders: {offenders}"
    )


def test_the_placeholder_check_would_have_caught_the_original() -> None:
    """Non-vacuity, against the exact value that shipped.

    The check above passes trivially once every env block is gone, which
    is the current state — so on its own it cannot distinguish "no
    placeholders" from "not looking". This pins the predicate against the
    literal string conexus/.mcp.json actually carried.
    """
    shipped = "${CLAUDE_PLUGIN_ROOT}"
    assert "${" in shipped, "the predicate no longer matches the historical value"
    assert not any(
        "${" in value for _, _, _, value in _declared_env()
    ), "a placeholder is present again; see the test above"


# --------------------------------------------------------------------------
# alwaysLoad contract (nexus-rf87b; commits 3cd9e7d12, bf134131a)
# --------------------------------------------------------------------------

#: conexus 4.34.4 (3cd9e7d12) set alwaysLoad on every server because sessions
#: stopped invoking tools whose schemas Claude Code defers behind tool search;
#: bf134131a (nexus-ivi4s) turned it off for nexus-catalog only, whose ten
#: tools load on first use. sequential-thinking carries a tool sessions use
#: most, so flipping it off stops that tool being invoked.
#:
#: nexus (nexus-fbtyl) carries NO server-level key: eight of its tools are
#: flagged per tool in their ``_meta`` instead (tests/test_mcp_always_load.py),
#: and a server-level ``false`` would override those flags and defer all 44.
_EXPECTED_ALWAYS_LOAD = {
    "nexus": None,
    "sequential-thinking": True,
    "nexus-catalog": False,
}


def test_always_load_values_are_pinned() -> None:
    mcp_json = _load_mcp_json()
    actual = {name: cfg.get("alwaysLoad") for name, cfg in mcp_json.items()}
    assert actual == _EXPECTED_ALWAYS_LOAD, (
        "conexus/.mcp.json alwaysLoad drifted: deferred schemas are not "
        "invoked, so sequential-thinking must stay true, nexus-catalog false "
        f"and nexus unset (per-tool flags); got {actual!r}"
    )
