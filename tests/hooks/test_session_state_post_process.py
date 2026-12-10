# SPDX-License-Identifier: AGPL-3.0-or-later
"""The helper as a process (RDR-265 Step 5, nexus-9hs8z.7): the OpenSSL drop and the detached start.

Both run the helper as ``python3 session_state_post.py`` from a copy of the plugin's script
directory, where ``_audience.py`` is a stub that answers the opt-in and ``_interpreter.py`` (in the
first test) records what the environment held when it was imported. The real ``_audience`` is
covered by ``test_session_state_post.py`` and the audience tests.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.hooks._ssp_harness import HELPER, SCRIPTS, Engine

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the helper is POSIX only (perl, tmux)")

STUB_AUDIENCE = "def session_state_post_enabled():\n    return {on}\n"
STUB_INTERPRETER = """\
import json, os

with open(os.environ["SSP_PROBE"], "w") as f:
    json.dump({k: os.environ.get(k) for k in ("SSLKEYLOGFILE", "OPENSSL_CONF")}, f)


def reexec_if_needed():
    pass
"""


def _copy_scripts(dst: Path, *, enabled: bool, probe_interpreter: bool = False) -> Path:
    shutil.copytree(SCRIPTS, dst, ignore=shutil.ignore_patterns("__pycache__", "routing"))
    (dst / "_audience.py").write_text(STUB_AUDIENCE.format(on=enabled), encoding="utf-8")
    if probe_interpreter:
        (dst / "_interpreter.py").write_text(STUB_INTERPRETER, encoding="utf-8")
    return dst / "session_state_post.py"


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NX_", "NEXUS_")) and k not in ("TMUX", "TMUX_PANE")}
    env.update({"NX_HOOK_PYTHON": sys.executable, "NEXUS_CONFIG_DIR": str(tmp_path / "cfg")})
    (tmp_path / "cfg").mkdir(exist_ok=True)
    env.update(extra)
    return env


def test_the_openssl_variables_are_dropped_before_the_first_import(tmp_path: Path) -> None:
    script = _copy_scripts(tmp_path / "scripts", enabled=False, probe_interpreter=True)
    probe = tmp_path / "probe.json"
    env = _env(tmp_path, SSP_PROBE=str(probe), SSLKEYLOGFILE="/nonexistent/keys.log", OPENSSL_CONF="/nonexistent/openssl.cnf")
    done = subprocess.run([sys.executable, str(script), "working", "1700000000", "0", "%1", "1", "n"],
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(probe.read_text(encoding="utf-8")) == {"SSLKEYLOGFILE": None, "OPENSSL_CONF": None}, (
        "_interpreter is the helper's first sibling import; the variables must already be gone"
    )
    assert done.stdout == "" and done.stderr == ""


def test_nothing_but_os_and_sys_is_imported_before_the_drop() -> None:
    tree = ast.parse(HELPER.read_text(encoding="utf-8"))
    body = tree.body
    drop = next(i for i, n in enumerate(body) if isinstance(n, ast.For) and "SSLKEYLOGFILE" in ast.dump(n))
    before = body[:drop]
    assert isinstance(before[0], ast.Expr), "a docstring first"
    assert isinstance(before[1], ast.ImportFrom) and before[1].module == "__future__", "then from __future__ import annotations"
    for node in before[2:]:
        assert isinstance(node, ast.Import) and {a.name for a in node.names} <= {"os", "sys"}, ast.dump(node)


def test_a_helper_started_detached_with_stdio_on_dev_null_still_posts(tmp_path: Path) -> None:
    """The hook starts it as ``perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' python3 <helper> ... </dev/null >/dev/null 2>&1 &``."""
    engine = Engine()
    try:
        script = _copy_scripts(tmp_path / "scripts", enabled=True)
        env = _env(tmp_path, NX_SERVICE_URL=engine.url, NX_SERVICE_TOKEN="tok-detached")
        perl = shutil.which("perl")
        lead = [perl, "-MPOSIX", "-e", "POSIX::setsid(); exec @ARGV"] if perl else []
        devnull = open(os.devnull, "r+b")  # noqa: SIM115 -- closed below, after the child has been waited for
        try:
            proc = subprocess.Popen([*lead, sys.executable, str(script), "waiting", "1700000000", "1", "%4", "9", "wren s5"],
                                    stdin=devnull, stdout=devnull, stderr=devnull, env=env,
                                    preexec_fn=None if perl else os.setsid)
            assert proc.wait(timeout=30) == 0
        finally:
            devnull.close()
        assert len(engine.requests) == 1
        req = engine.requests[0]
        assert req.auth == "Bearer tok-detached" and req.payload["mode"] == "replace"
        row = json.loads(req.payload["body"])
        assert row["state"] == "waiting" and row["seen"] is True and row["since"] == "2023-11-14T22:13:20Z"
    finally:
        engine.close()
