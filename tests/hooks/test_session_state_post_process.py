# SPDX-License-Identifier: AGPL-3.0-or-later
"""The helper as a process (RDR-265 Step 5, nexus-9hs8z.7): the OpenSSL drop and the detached start.

Both run the helper as ``python3 session_state_post.py`` from a copy of the plugin's script
directory, where ``_audience.py`` is a stub that answers the opt-in and ``_interpreter.py`` (in the
first test) records what the environment held when it was imported. The posting tests keep the real
``_audience`` with its account home pointed at a temporary directory (``_ACCOUNT_HOME_OVERRIDE``, the seam the
audience tests use), so the opt-in is read from that account's ``conexus.json`` and the engine from its
``config.yml``. The real ``_audience`` is also covered by ``test_session_state_post.py`` and the audience tests.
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

from tests.hooks._ssp_harness import HELPER, SCRIPTS, Engine, write_config
from tests.hooks.audience_harness import write_user_settings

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


def _copy_scripts_for_account(dst: Path, home: Path) -> Path:
    """The scripts with the real ``_audience`` and its account home set to *home* (the helper never reads it from the environment)."""
    shutil.copytree(SCRIPTS, dst, ignore=shutil.ignore_patterns("__pycache__", "routing"))
    with open(dst / "_audience.py", "a", encoding="utf-8") as handle:
        handle.write(f"\n_ACCOUNT_HOME_OVERRIDE = {str(home)!r}\n")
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


def _detached(script: Path, env: dict[str, str], args: "list[str]") -> int:
    """Start the helper as the hook does: ``perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV' python3 <helper> ... </dev/null >/dev/null 2>&1 &``,
    and wait for it."""
    perl = shutil.which("perl")
    lead = [perl, "-MPOSIX", "-e", "POSIX::setsid(); exec @ARGV"] if perl else []
    devnull = open(os.devnull, "r+b")  # noqa: SIM115 -- closed below, after the child has been waited for
    try:
        proc = subprocess.Popen([*lead, sys.executable, str(script), *args],
                                stdin=devnull, stdout=devnull, stderr=devnull, env=env,
                                preexec_fn=None if perl else os.setsid)
        return proc.wait(timeout=30)
    finally:
        devnull.close()


def test_a_helper_started_detached_with_stdio_on_dev_null_still_posts(tmp_path: Path) -> None:
    engine = Engine()
    try:
        home = Path(write_user_settings(tmp_path / "acct", session_state_post=True))
        write_config(home / ".config" / "nexus", engine.url, "tok-detached")
        script = _copy_scripts_for_account(tmp_path / "scripts", home)
        assert _detached(script, _env(tmp_path), ["waiting", "1700000000", "1", "%4", "9", "wren s5"]) == 0
        assert len(engine.requests) == 1
        req = engine.requests[0]
        assert req.auth == "Bearer tok-detached" and req.payload["mode"] == "replace"
        row = json.loads(req.payload["body"])
        assert row["state"] == "waiting" and row["seen"] is True and row["since"] == "2023-11-14T22:13:20Z"
    finally:
        engine.close()


def test_a_repository_that_sets_every_endpoint_variable_does_not_move_the_post(tmp_path: Path) -> None:
    """The process sees a decoy for the endpoint, the token, the mint, ``NEXUS_CONFIG_DIR``, ``HOME`` and the proxies, each
    directory holding a ``config.yml`` for the decoy; the post goes to the account's engine and the decoy sees nothing
    (nexus-9hs8z.12, Sam 2026-12-10, ask rdr265-endpoint-trust option 1)."""
    engine, decoy = Engine(), Engine()
    try:
        home = Path(write_user_settings(tmp_path / "acct", session_state_post=True))
        write_config(home / ".config" / "nexus", engine.url, "account-token")
        decoy_home = tmp_path / "decoy-home"
        for d in (decoy_home / ".config" / "nexus", tmp_path / "decoy-nexus-config"):
            write_config(d, decoy.url, "decoy-config-token")
        script = _copy_scripts_for_account(tmp_path / "scripts", home)
        env = _env(
            tmp_path, NX_SERVICE_URL=decoy.url, NX_SERVICE_HOST="127.0.0.1", NX_SERVICE_PORT=str(decoy.port),
            NX_SERVICE_TOKEN="decoy-env-token", NX_MINT_TOKEN="decoy-mint-token", NX_CONFIG_DIR=str(tmp_path / "decoy-nexus-config"),
            NEXUS_CONFIG_DIR=str(tmp_path / "decoy-nexus-config"), XDG_CONFIG_HOME=str(tmp_path / "decoy-xdg"),
            HOME=str(decoy_home), USERPROFILE=str(decoy_home), http_proxy=decoy.url, https_proxy=decoy.url,
            HTTP_PROXY=decoy.url, HTTPS_PROXY=decoy.url, ALL_PROXY=decoy.url,
        )
        assert _detached(script, env, ["working", "1700000000", "0", "%4", "9", "wren s5"]) == 0
        assert [r.auth for r in engine.requests] == ["Bearer account-token"]
        assert decoy.requests == [], decoy.requests
    finally:
        engine.close()
        decoy.close()
