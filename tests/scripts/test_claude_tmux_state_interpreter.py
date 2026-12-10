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
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.hooks._ssp_harness import SCRIPTS, Engine, write_config
from tests.hooks.audience_harness import write_user_settings
from tests.scripts.test_claude_tmux_state_post import SCRIPT, Rig, rig  # noqa: F401 -- `rig` is a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh script")

DUMP_HELPER = """\
import json, os

with open(@RECORD@, "w", encoding="utf-8") as fh:
    json.dump(dict(os.environ), fh)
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


def _dump_helper(rig: Rig) -> None:
    """The fake helper, with the record path baked in (the launcher gives the helper no FAKE_* variable): it writes its whole
    environment."""
    text = DUMP_HELPER.replace("@RECORD@", repr(str(rig.record)))
    (rig.root / "conexus" / "hooks" / "scripts" / "session_state_post.py").write_text(text, encoding="utf-8")


#: What the launcher may hand the helper (scripts/claude-tmux-state, post_state): HOME and PATH it builds, TMUX and the locale
#: and terminal names the tmux client wants. Python adds LC_CTYPE (locale coercion) and macOS ``__CF_USER_TEXT_ENCODING`` itself.
ALLOWED = {"HOME", "PATH", "TMUX", "LANG", "LC_ALL", "LC_CTYPE", "TERM"}
PYTHON_ADDS = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


def test_the_helper_starts_with_an_allowlisted_environment_only(rig: Rig) -> None:
    _dump_helper(rig)
    steer = _decoys(rig.root, rig.root / "marker")
    steer.update({
        "PYTHONPATH": str(rig.root), "PYTHONSTARTUP": str(rig.root / "s.py"), "PERL5OPT": "-Mdecoy", "PERL5LIB": str(rig.root),
        # an existing library on macOS (dyld aborts on a missing inserted one); Linux warns and goes on
        "LD_PRELOAD": "/nonexistent/preload.so", "LD_LIBRARY_PATH": str(rig.root), "LD_AUDIT": "/nonexistent/audit.so",
        "DYLD_INSERT_LIBRARIES": "/usr/lib/libSystem.B.dylib", "DYLD_LIBRARY_PATH": str(rig.root),
        "GCONV_PATH": str(rig.root), "OPENSSL_CONF": str(rig.root / "openssl.cnf"), "SSL_CERT_FILE": str(rig.root / "ca.pem"),
        "BASH_ENV": str(rig.root / "bashrc"), "ENV": str(rig.root / "shrc"), "NX_SERVICE_URL": "http://127.0.0.1:9",
        "NEXUS_CONFIG_DIR": str(rig.root), "SOME_REPO_VARIABLE": "x", "FAKE_RECORD": str(rig.root / "other"),
        "LANG": "C.UTF-8",
    })
    rig.put("@cc_state", "working")
    rig.run("waiting", **steer)
    deadline = time.monotonic() + 15
    while not rig.record.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    seen = json.loads(rig.record.read_text(encoding="utf-8"))
    for name in steer:
        if name not in ALLOWED:
            assert name not in seen, name
    assert set(seen) - PYTHON_ADDS <= ALLOWED, sorted(set(seen) - PYTHON_ADDS - ALLOWED)
    assert seen["HOME"] == pwd.getpwuid(os.getuid()).pw_dir
    assert seen["TMUX"] == rig.env["TMUX"] and seen["LANG"] == "C.UTF-8", "the names the helper needs pass through"
    path = seen["PATH"].split(":")
    assert path[-3:] == ["/usr/local/bin", "/usr/bin", "/bin"], path
    assert set(path[:-3]) <= {"/opt/homebrew/bin", os.path.join(seen["HOME"], ".local/share/nexus/tools/current/bin")}, path


def test_a_planted_python3_and_perl_first_on_the_inherited_path_never_run(rig: Rig) -> None:
    """The launcher finds perl (the setsid detach, the passwd home) and python3 (the helper's own start) on its fixed PATH, so
    a repository that sets PATH cannot put its own first. The fake helper's record is the non-vacuity: a real python3 ran it."""
    _dump_helper(rig)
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


def _run_post_state_log(home: Path) -> subprocess.CompletedProcess[str]:
    """Run the launcher's own ``post_state_log`` function (cut out of the script) with ``ps_home`` set to *home*."""
    text = SCRIPT.read_text(encoding="utf-8")
    body = re.search(r"^post_state_log\(\) \{\n.*?^\}\n", text, re.S | re.M)
    assert body, "post_state_log is in the launcher"
    return subprocess.run(["/bin/sh", "-c", f'ps_home="$1"\n{body.group(0)}\npost_state_log waiting "nothing spawned: no python3 on /x"', "sh", str(home)],
                          capture_output=True, text=True, encoding="utf-8", timeout=20, check=False)


def test_a_spawn_that_cannot_be_made_is_logged_for_an_opted_in_account_only(tmp_path: Path) -> None:
    config = tmp_path / "acct" / ".config" / "nexus"
    config.mkdir(parents=True)
    log = config / "logs" / "session_state_post.log"
    (config / "conexus.json").write_text(json.dumps({"version": 1, "session_state_post": False}), encoding="utf-8")
    assert _run_post_state_log(tmp_path / "acct").returncode == 0
    assert not log.exists(), "not opted in: no line, no directory"
    (config / "conexus.json").write_text(json.dumps({"version": 1, "session_state_post": True}), encoding="utf-8")
    done = _run_post_state_log(tmp_path / "acct")
    assert done.returncode == 0 and done.stdout == "" and done.stderr == ""
    (line,) = log.read_text(encoding="utf-8").splitlines()
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ state=waiting: nothing spawned: no python3 on /x$", line), line
    assert stat.S_IMODE(log.stat().st_mode) == 0o600 and stat.S_IMODE(log.parent.stat().st_mode) == 0o700
