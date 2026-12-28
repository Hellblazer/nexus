# SPDX-License-Identifier: AGPL-3.0-or-later
"""The version-lockstep hook must run under ANY installed CLI, or none.

Lockstep is the one hook whose job is to repair plugin-ahead skew: a plugin
update lands before the CLI does, the hook notices, and it dispatches the
detached reinstall. So it cannot depend on the CLI it is there to replace.
nexus-t9klx moved it to ``nx-hook version-lockstep``; an older ``nx-hook``
exits 2 on a verb it does not know, and the repair path died with the skew
it exists to repair (caught by tests/e2e/plugin-lockstep-gate.sh during the
7.58.0 battery, restored before release).

Two properties, both about the shipped plugin tree:

* hooks.json runs it as a plugin-resident script through ``uv run``
  (nexus-efk2h; stock Windows has no ``python3``), never as an ``nx-hook``
  verb;
* the script, its action and its interpreter helper import only the
  standard library and each other at module scope, so an absent or older
  ``nexus`` cannot stop the hook from starting.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from tests.hooks._registered import Box, registrations
from tests._hook_wiring import NX_HOOK_SHIM, NX_LAUNCH, UV_LAUNCHER_ARGV, command_verb, launcher_script_args

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = _ROOT / "conexus" / "hooks" / "scripts"
_HOOK = "version_lockstep_hook.py"
_CHAIN = (
    _HOOK, "version_lockstep_action.py", "_interpreter.py", "_exec_path.py",
    "_endpoint_resolve.py", "_cli_lookup.py", "_append_atomic.py", "_run_tree.py",
)
_PLUGIN_LOCAL = {"_interpreter", "_exec_path", "_endpoint_resolve", "_cli_lookup", "_append_atomic", "_run_tree"}


def _session_start_entries() -> list[dict]:
    hooks = json.loads((_ROOT / "conexus" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    return [
        entry
        for group in hooks["hooks"].get("SessionStart", [])
        for entry in group.get("hooks", [])
    ]


def _lockstep_as_nx_hook_verb(entries: list[dict]) -> list[dict]:
    """Entries that run version lockstep as an ``nx-hook`` verb, bare or through
    the launcher (RDR-228). The shim form is not one: the shim is what turns an
    older ``nx-hook``'s exit 2 into a skip."""
    return [
        e for e in entries
        if command_verb(e) == "version-lockstep" and NX_HOOK_SHIM not in launcher_script_args(e)
    ]


def test_the_lockstep_verb_check_sees_every_form_but_the_shim() -> None:
    """Non-vacuity: a lockstep verb in either unguarded form is found, so the
    check below cannot pass because the manifest moved to a form it ignores."""
    launched = {"type": "command", "command": "uv", "args": [*UV_LAUNCHER_ARGV, NX_LAUNCH, "nx-hook", "version-lockstep"]}
    bare = {"type": "command", "command": "nx-hook", "args": ["version-lockstep"]}
    shimmed = {"type": "command", "command": "uv", "args": [*UV_LAUNCHER_ARGV, NX_HOOK_SHIM, "version-lockstep"]}
    other = {"type": "command", "command": "uv", "args": [*UV_LAUNCHER_ARGV, NX_LAUNCH, "nx-hook", "rdr"]}
    assert _lockstep_as_nx_hook_verb([launched, bare, shimmed, other]) == [launched, bare]


#: An ``nx-hook`` from a release older than the plugin: exit 2 on every verb it does not know (the lockstep verb included).
_OLD_NX_HOOK = (
    "import sys\n"
    "sys.stderr.write(f\"nx-hook: unknown verb {sys.argv[1]!r} -- no hook is registered under that name\\n\")\n"
    "sys.exit(2)\n"
)


def test_lockstep_still_runs_when_the_installed_nx_hook_does_not_know_a_lockstep_verb(tmp_path: Path) -> None:
    """Start the SessionStart entry that runs lockstep, as ``hooks.json`` declares it, on a machine whose ``nx-hook`` exits 2 on
    an unknown verb. Lockstep is what repairs plugin-ahead skew, so it has to run there: the script's own debug line (the marker
    matches the plugin's version, so nothing is dispatched) shows it got past its guards and ran."""
    box = Box(tmp_path)
    box.fake("nx", "print('nx, version 0.0.1')\n")
    box.fake("nx-hook", _OLD_NX_HOOK)
    plugin_version = json.loads((_ROOT / "conexus" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    marker = tmp_path / "lockstep-marker"
    marker.write_text(plugin_version, encoding="utf-8")
    entries = [r for r in registrations("SessionStart") if any("lockstep" in a for a in r.hook.get("args", []))]
    assert len(entries) == 1, [r.label for r in entries]
    proc = box.run(
        entries[0].hook, {"hook_event_name": "SessionStart", "source": "startup", "session_id": "skew"},
        NX_LOCKSTEP_MARKER=str(marker), NX_HOOK_DEBUG="1",
    )
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    assert "marker matches plugin version" in proc.stderr, f"lockstep never ran under the skewed CLI: {proc.stderr!r}"
    assert "unknown verb" not in proc.stderr


def test_lockstep_chain_imports_only_stdlib_at_module_scope() -> None:
    allowed = set(sys.stdlib_module_names) | _PLUGIN_LOCAL | {"__future__"}
    for name in _CHAIN:
        tree = ast.parse((_SCRIPTS / name).read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in tree.body:
            for sub in ast.walk(node) if isinstance(node, (ast.Try, ast.If)) else [node]:
                if isinstance(sub, ast.Import):
                    found |= {a.name.split(".")[0] for a in sub.names}
                elif isinstance(sub, ast.ImportFrom) and sub.level == 0 and sub.module:
                    found.add(sub.module.split(".")[0])
        assert found, f"{name}: no module-scope imports found; the scan examined nothing"
        assert found <= allowed, f"{name} imports {sorted(found - allowed)} at module scope"
