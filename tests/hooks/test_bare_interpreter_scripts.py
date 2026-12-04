# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: conexus/hooks/scripts/*.py,conexus/hooks/scripts/routing/*.py,conexus/launch/*.py (RDR-258 Phase 6, nexus-2jomg.7)
# class: U
"""The plugin's scripts start on a bare interpreter: standard library only, no ``nexus``, no site-packages.

Every hook and launcher runs under ``uv tool run ... python script`` on a machine that may have no Nexus CLI at all, so
a script that needs a third-party module (or ``nexus``) breaks for the user before it can print why. These tests do not
read the scripts' import lines; they start them the way the user's machine does, under ``python -I -S`` (isolated mode,
no ``site``), so an import the bare interpreter cannot satisfy is an ``ImportError`` here too.

* ``test_every_entry_script_runs_on_a_bare_interpreter``: each hook script that Claude Code starts runs with a minimal
  payload, exits 0, and prints no ``ImportError``.
* ``test_every_script_imports_with_only_the_standard_library_and_its_siblings``: each script and helper in the plugin's
  script directories is imported in a child with only its own directory on ``sys.path``, and every module it pulled in
  is either the standard library or a file under the plugin.
"""
from __future__ import annotations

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


@pytest.mark.parametrize("script", _entry_scripts(), ids=lambda p: p.name)
def test_every_entry_script_runs_on_a_bare_interpreter(script: Path, tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(script), *_ARGS.get(script.name, [])],
        input=_PAYLOAD, capture_output=True, text=True, encoding="utf-8", timeout=60, env=_bare_env(tmp_path), cwd=tmp_path, check=False,
    )
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert "ImportError" not in done.stderr and "ModuleNotFoundError" not in done.stderr, done.stderr
    assert "Traceback" not in done.stderr, done.stderr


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
