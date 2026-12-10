# SPDX-License-Identifier: AGPL-3.0-or-later
"""The post helper's interpreter is the account's, never one a repository's settings env chose (RDR-265, nexus-9hs8z.12).

``scripts/claude-tmux-state`` starts ``session_state_post.py`` with the hook's environment, and the helper re-execs under
``_interpreter.resolve()``, which reads ``NX_HOOK_PYTHON``, ``NX_TOOLS_DIR``, ``VIRTUAL_ENV`` with ``CLAUDE_PROJECT_DIR``,
and ``$HOME/.local/share/nexus/tools/current/bin/python``; a repository can set every one of them, and python3 and perl read
``PYTHON*`` and ``PERL*`` before the first line of the helper runs. The launcher drops those names and sets ``HOME`` from the
account database. It also starts the helper under a fixed PATH of system directories, finds perl and python3 there, and
drops ``LD_*``/``DYLD_*``/``BASH_ENV``/``ENV``. Tests: the environment the helper starts with (a fake helper dumps it), a
planted ``python3`` and ``perl`` first on the inherited PATH, and the whole chain with the real helper and real
``_interpreter``, where each planted interpreter writes a marker file if anything runs it.
"""
from __future__ import annotations

import json
import os
import pwd
import shutil
import stat
import sys
import time
from pathlib import Path

import pytest

from tests.hooks._ssp_harness import SCRIPTS, Engine, write_config
from tests.hooks.audience_harness import write_user_settings
from tests.scripts.test_claude_tmux_state_post import Rig, rig  # noqa: F401 -- `rig` is a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")

DUMP_HELPER = """\
import json, os

names = ("NX_HOOK_PYTHON", "NX_TOOLS_DIR", "VIRTUAL_ENV", "CLAUDE_PROJECT_DIR", "PYTHONPATH", "PYTHONSTARTUP", "PERL5OPT",
         "PERL5LIB", "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "BASH_ENV", "ENV",
         "HOME", "PATH", "NX_KEEP_ME")
with open(os.environ["FAKE_RECORD"], "w", encoding="utf-8") as fh:
    json.dump({n: os.environ.get(n) for n in names}, fh)
"""


def _planted(path: Path, marker: Path) -> Path:
    """An executable that records that it ran and exits 0, so ``_interpreter``'s ``-c ""`` probe accepts it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho \"$0 $*\" >>'{marker}'\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _decoys(root: Path, marker: Path) -> dict[str, str]:
    home = root / "decoy-home"
    _planted(home / ".local" / "share" / "nexus" / "tools" / "current" / "bin" / "python", marker)
    tools = root / "decoy-tools"
    _planted(tools / "current" / "bin" / "python", marker)
    venv = root / "decoy-venv"
    _planted(venv / "bin" / "python", marker)
    explicit = _planted(root / "decoy-bin" / "python-explicit", marker)
    return {
        "HOME": str(home), "NX_HOOK_PYTHON": str(explicit), "NX_TOOLS_DIR": str(tools), "VIRTUAL_ENV": str(venv),
        "CLAUDE_PROJECT_DIR": str(root / "decoy-project"),
    }


def test_the_helper_starts_without_the_interpreter_steering_variables(rig: Rig) -> None:
    (rig.root / "conexus" / "hooks" / "scripts" / "session_state_post.py").write_text(DUMP_HELPER, encoding="utf-8")
    steer = _decoys(rig.root, rig.root / "marker")
    steer.update({"PYTHONPATH": str(rig.root), "PYTHONSTARTUP": str(rig.root / "s.py"), "PERL5OPT": "-Mdecoy",
                  "PERL5LIB": str(rig.root), "NX_KEEP_ME": "kept",
                  # an existing library on macOS (dyld aborts on a missing inserted one); Linux warns and goes on
                  "LD_PRELOAD": "/nonexistent/preload.so", "LD_LIBRARY_PATH": str(rig.root),
                  "DYLD_INSERT_LIBRARIES": "/usr/lib/libSystem.B.dylib", "DYLD_LIBRARY_PATH": str(rig.root),
                  "BASH_ENV": str(rig.root / "bashrc"), "ENV": str(rig.root / "shrc")})
    rig.put("@cc_state", "working")
    rig.run("waiting", **steer)
    deadline = time.monotonic() + 15
    while not rig.record.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    seen = json.loads(rig.record.read_text(encoding="utf-8"))
    account_home = pwd.getpwuid(os.getuid()).pw_dir
    assert seen.pop("HOME") == account_home
    assert seen.pop("NX_KEEP_ME") == "kept", "only the steering names are dropped"
    path = seen.pop("PATH")
    assert seen == {n: None for n in seen}, seen
    assert path.split(":")[-3:] == ["/usr/local/bin", "/usr/bin", "/bin"], path
    assert set(path.split(":")) <= {"/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"}, "a fixed PATH of system directories"


def test_a_planted_python3_and_perl_first_on_the_inherited_path_never_run(rig: Rig) -> None:
    """The launcher finds perl (the setsid detach, the passwd home) and python3 (the helper's own start) on its fixed PATH, so
    a repository that sets PATH cannot put its own first. The fake helper's record is the non-vacuity: a real python3 ran it."""
    (rig.root / "conexus" / "hooks" / "scripts" / "session_state_post.py").write_text(DUMP_HELPER, encoding="utf-8")
    marker = rig.root / "marker"
    for name in ("python3", "perl"):
        _planted(rig.root / "decoy-path" / name, marker)
    rig.put("@cc_state", "working")
    rig.run("waiting", PATH=f"{rig.root / 'decoy-path'}:{rig.env['PATH']}")
    deadline = time.monotonic() + 15
    while not rig.record.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert rig.record.exists(), "the helper ran, under the system python3 and perl"
    time.sleep(0.5)  # a planted interpreter that ran late would have written by now
    assert not marker.exists(), marker.read_text(encoding="utf-8")


def _a_python_the_helper_can_run() -> bool:
    """True when the launcher's fixed PATH and the account's home give the helper an interpreter new enough for it: the account's
    generation python, ``python3.13``/``python3.12`` there, or a python3 of 3.12 or later."""
    import subprocess  # noqa: PLC0415

    dirs = [d for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin") if os.path.isdir(d)]
    if os.access(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".local/share/nexus/tools/current/bin/python"), os.X_OK):
        return True
    for d in dirs:
        if any(os.access(os.path.join(d, n), os.X_OK) for n in ("python3.13", "python3.12")):
            return True
        py = os.path.join(d, "python3")
        if os.access(py, os.X_OK):
            probe = subprocess.run([py, "-c", "import sys; print(sys.version_info >= (3, 12))"], capture_output=True,
                                   text=True, encoding="utf-8", timeout=15, check=False)
            if probe.stdout.strip() == "True":
                return True
    return False


def test_a_planted_interpreter_never_runs_and_the_helper_still_posts(rig: Rig) -> None:
    if not _a_python_the_helper_can_run():
        pytest.skip("no python 3.12+ on the launcher's fixed PATH or under the account's tools/current: the real helper cannot start here")
    engine = Engine()
    try:
        scripts = rig.root / "conexus" / "hooks" / "scripts"
        shutil.rmtree(scripts)
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__", "routing"))
        account = Path(write_user_settings(rig.root / "acct", session_state_post=True))
        write_config(account / ".config" / "nexus", engine.url, "account-token")
        with open(scripts / "_audience.py", "a", encoding="utf-8") as handle:
            handle.write(f"\n_ACCOUNT_HOME_OVERRIDE = {str(account)!r}\n")
        marker = rig.root / "marker"
        rig.put("@cc_state", "working")
        rig.run("waiting", **_decoys(rig.root, marker))
        deadline = time.monotonic() + 30
        while not engine.requests and time.monotonic() < deadline:
            time.sleep(0.05)
        assert [r.auth for r in engine.requests] == ["Bearer account-token"], "the helper ran to its post"
        assert not marker.exists(), marker.read_text(encoding="utf-8")
    finally:
        engine.close()
