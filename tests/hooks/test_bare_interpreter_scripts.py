# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-2jomg.7; conexus/hooks/scripts,conexus/hooks/scripts/routing,conexus/launch
# class: U
"""The plugin's scripts start on a bare interpreter: standard library only, no ``nexus``, no site-packages.

Every hook and launcher runs under ``uv tool run ... python script`` on a machine that may have no Nexus CLI at all, so
a script that needs a third-party module (or ``nexus``) breaks for the user before it can print why. These tests do not
read the scripts' import lines; they start them the way the user's machine does, under ``python -I -S`` (isolated mode,
no ``site``), so an import the bare interpreter cannot satisfy is an ``ImportError`` here too.

Three guarded fallbacks name ``nexus`` (``_GUARDED_NEXUS_IMPORTS``): ``_audience``, ``_hook_logging`` and ``_board_reminder``, whose
thread for the mailbox drain imports it (``nexus.hooks.board_needs``, in ``_Board._read``) and stays silent when it cannot.

* ``test_every_entry_script_runs_on_a_bare_interpreter``: each hook script that Claude Code starts runs with a minimal
  payload, exits 0, and prints no ``ImportError``. The run goes through a recorder on ``sys.meta_path``, so an import that
  fails and is swallowed (most hooks catch every exception and exit 0) is still reported, whatever scope it sits in.
* ``test_no_scope_of_any_script_imports_outside_the_standard_library_and_the_plugin``: the same claim for the paths a
  minimal payload does not reach: every import in every scope of every script (a deferred one inside a function or a
  ``try`` included), against the standard library and the plugin's own files.
* ``test_every_script_imports_with_only_the_standard_library_and_its_siblings``: each script and helper in the plugin's
  script directories is imported in a child with only its own directory on ``sys.path``, and every module it pulled in
  is either the standard library or a file under the plugin.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests._platform import scrubbed_env

_PLUGIN = Path(__file__).resolve().parents[2] / "conexus"
_SCRIPTS = _PLUGIN / "hooks" / "scripts"
_ROUTING = _SCRIPTS / "routing"
_LAUNCH = _PLUGIN / "launch"

_PAYLOAD = '{"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}, "session_id": "bare-test"}'

#: The mode or verb a script needs to do anything. Everything else runs with no argument.
_ARGS: dict[str, list[str]] = {
    "compact_checkpoint.py": ["pre"],
    "nx_hook_shim.py": ["preflight"],
    "nx_launch.py": ["nx-hook", "preflight"],
}


def _entry_scripts() -> list[Path]:
    """The scripts a hook registration or the launcher starts: every public ``*.py`` (helpers start with ``_``)."""
    found = [p for d in (_SCRIPTS, _ROUTING) for p in sorted(d.glob("*.py")) if not p.name.startswith("_")]
    found.append(_LAUNCH / "nx_launch.py")
    return found


def _every_script() -> list[Path]:
    return [p for d in (_SCRIPTS, _ROUTING, _LAUNCH) for p in sorted(d.glob("*.py"))]


def _bare_env(tmp_path: Path) -> dict[str, str]:
    """No nexus on PATH, no generation layout, an empty home: the machine that has the plugin and nothing else."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    return scrubbed_env(PATH=str(bindir), HOME=str(tmp_path / "home"), NX_TOOLS_DIR=str(tmp_path / "no-tools"))


def test_the_walks_find_the_scripts() -> None:
    """Non-vacuity: the sweeps below cover every entry script and helper, so a moved directory cannot empty them."""
    entries = {p.name for p in _entry_scripts()}
    assert {"compact_checkpoint.py", "mailbox_drain.py", "stop_wake_guard.py", "nx_launch.py", "credential_print_guard.py"} <= entries
    assert len(entries) >= 12, sorted(entries)
    assert len(_every_script()) >= 30, len(_every_script())


#: The three guarded fallbacks that name ``nexus``: ``_audience`` takes the wheel's copy of a helper when the plugin's own sibling is
#: not importable, ``_hook_logging`` tries the wheel's logging setup and swallows any failure (nexus-4ti7e), and ``_board_reminder``
#: (the mailbox drain's board thread) imports ``nexus.hooks.board_needs`` inside ``_Board._read``, after the prompt gate and the
#: ``board_reminder`` setting; an ImportError or any other
#: failure there leaves the reminder silent and never reaches the drain (Sam's decision, 2026-12-15, nexus-xmqr2). Every other
#: script and scope is standard library and plugin files only.
_GUARDED_NEXUS_IMPORTS: dict[str, frozenset[str]] = {
    "_audience.py": frozenset({"nexus"}),
    "_hook_logging.py": frozenset({"nexus"}),
    "_board_reminder.py": frozenset({"nexus"}),
}

#: Runs a script as ``__main__`` with a finder first on ``sys.meta_path`` that records every import of a module that is neither
#: the standard library nor a file of the plugin, whether or not it succeeds (a hook that swallows the ImportError still exits 0).
_RECORDING_DRIVER = """
import importlib.abc, json, os, runpy, sys
script, record, plugin = sys.argv[1], sys.argv[2], os.path.realpath(sys.argv[3])
stems = {n[:-3] for d, _, fs in os.walk(plugin) for n in fs if n.endswith(".py")}
allowed = json.loads(sys.argv[4])
seen = []

class Recorder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        top = name.split(".")[0]
        if top in sys.stdlib_module_names or top in stems or top == "__future__":
            return None
        frame, caller = sys._getframe(1), "?"
        while frame is not None:
            filename = os.path.realpath(frame.f_code.co_filename)
            if filename.startswith(plugin + os.sep):
                caller = os.path.basename(filename)
                break
            frame = frame.f_back
        if top not in allowed.get(caller, []):
            seen.append(f"{top} (imported by {caller})")
        return None

sys.meta_path.insert(0, Recorder())
sys.argv = [script, *sys.argv[5:]]
code = 0
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
finally:
    with open(record, "w", encoding="utf-8") as out:
        json.dump(seen, out)
sys.exit(code)
"""


@pytest.mark.parametrize("script", _entry_scripts(), ids=lambda p: p.name)
def test_every_entry_script_runs_on_a_bare_interpreter(script: Path, tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    record = tmp_path / "imports.json"
    done = subprocess.run(
        [
            sys.executable, "-I", "-S", "-c", _RECORDING_DRIVER, str(script), str(record), str(_PLUGIN),
            json.dumps({k: sorted(v) for k, v in _GUARDED_NEXUS_IMPORTS.items()}), *_ARGS.get(script.name, []),
        ],
        input=_PAYLOAD, capture_output=True, text=True, encoding="utf-8", timeout=60, env=_bare_env(tmp_path), cwd=tmp_path, check=False,
    )
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert "ImportError" not in done.stderr and "ModuleNotFoundError" not in done.stderr, done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    assert json.loads(record.read_text(encoding="utf-8")) == [], (
        f"{script.name} reached for modules that are neither the standard library nor the plugin's own: {record.read_text(encoding='utf-8')}"
    )


def test_no_scope_of_any_script_imports_outside_the_standard_library_and_the_plugin() -> None:
    """The recorder above sees only the paths a minimal payload takes. This walks every import statement in every scope of every
    script, so one deferred inside a function, a ``try`` or a rarely taken branch is found too."""
    own = {p.stem for p in _every_script()}
    allowed = set(sys.stdlib_module_names) | {"__future__"} | own
    scanned, found = 0, []
    for script in _every_script():
        for node in ast.walk(ast.parse(script.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = {node.module.split(".")[0]}
            else:
                continue
            scanned += len(names)
            found += [f"{script.name}:{node.lineno} {n}" for n in sorted(names - allowed - _GUARDED_NEXUS_IMPORTS.get(script.name, frozenset()))]
    assert scanned > 200, f"only {scanned} imports examined: the walk went blind"
    assert found == [], found


_IMPORT_PROBE = """
import importlib, os, sys
here = os.path.realpath(sys.argv[1])
plugin = os.path.realpath(sys.argv[2])
sys.path.insert(0, os.path.dirname(here))
importlib.import_module(os.path.basename(here)[:-3])
outside = []
for name, module in sorted(sys.modules.items()):
    if module is None or name == "__main__" or name.split(".")[0] in sys.stdlib_module_names:
        continue
    origin = getattr(module, "__file__", None)
    if origin is None or not os.path.realpath(origin).startswith(plugin + os.sep):
        outside.append(name)
print("\\n".join(outside))
"""


@pytest.mark.parametrize("script", _every_script(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_script_imports_with_only_the_standard_library_and_its_siblings(script: Path, tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", _IMPORT_PROBE, str(script), str(_PLUGIN)],
        capture_output=True, text=True, encoding="utf-8", timeout=60, env=_bare_env(tmp_path), cwd=tmp_path, check=False,
    )
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert done.stdout.strip() == "", f"{script.name} pulled in modules that are neither the standard library nor the plugin's own: {done.stdout.split()}"
