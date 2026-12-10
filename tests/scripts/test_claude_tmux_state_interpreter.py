# SPDX-License-Identifier: AGPL-3.0-or-later
"""The post helper's interpreter is the account's, never one a repository's settings env chose (RDR-265, nexus-9hs8z.12).

``scripts/claude-tmux-state`` starts ``session_state_post.py`` with the hook's environment, and the helper re-execs under
``_interpreter.resolve()``, which reads ``NX_HOOK_PYTHON``, ``NX_TOOLS_DIR``, ``VIRTUAL_ENV`` with ``CLAUDE_PROJECT_DIR``,
and ``$HOME/.local/share/nexus/tools/current/bin/python``; a repository can set every one of them, and python3 and perl read
``PYTHON*`` and ``PERL*`` before the first line of the helper runs. The launcher drops those names and sets ``HOME`` from the
account database. Two tests: the environment the helper starts with (a fake helper dumps it), and the whole chain with the
real helper and real ``_interpreter``, where each planted interpreter writes a marker file if anything runs it.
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
         "PERL5LIB", "HOME", "NX_KEEP_ME")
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
                  "PERL5LIB": str(rig.root), "NX_KEEP_ME": "kept"})
    rig.put("@cc_state", "working")
    rig.run("waiting", **steer)
    deadline = time.monotonic() + 15
    while not rig.record.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    seen = json.loads(rig.record.read_text(encoding="utf-8"))
    account_home = pwd.getpwuid(os.getuid()).pw_dir
    assert seen.pop("HOME") == account_home
    assert seen.pop("NX_KEEP_ME") == "kept", "only the steering names are dropped"
    assert seen == {n: None for n in seen}, seen


def test_a_planted_interpreter_never_runs_and_the_helper_still_posts(rig: Rig) -> None:
    engine = Engine()
    try:
        scripts = rig.root / "conexus" / "hooks" / "scripts"
        shutil.rmtree(scripts)
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__", "routing"))
        account = Path(write_user_settings(rig.root / "acct", session_state_post=True))
        write_config(account / ".config" / "nexus", engine.url, "account-token")
        with open(scripts / "_audience.py", "a", encoding="utf-8") as handle:
            handle.write(f"\n_ACCOUNT_HOME_OVERRIDE = {str(account)!r}\n")
        python3 = rig.root / "tbin" / "python3"
        python3.symlink_to(sys.executable)  # the bare ``python3`` the launcher names: an interpreter that can run the helper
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
