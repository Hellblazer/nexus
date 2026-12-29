# SPDX-License-Identifier: AGPL-3.0-or-later
"""The continuation check run as Claude Code runs it, with nothing stubbed: a fake ``claude`` that is a symlink to
bash, found by walking the process table. POSIX-only by construction, so the whole module skips on Windows, and the
Windows test set leaves this file out instead of counting its skips (the rest of the hook's tests are
tests/hooks/test_continuation_verify.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from nexus.identity import continuation as c
from nexus.identity.token_file import TokenFile, write_token_file
from tests.hooks.test_continuation_verify import NONCE, REPO, _armed, _payload

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake claude is a symlink to bash, found by ps")


@pytest.mark.parametrize("bound_after", [0.0, 1.5], ids=["already-bound", "bound-while-it-waits"])
def test_the_real_hook_entry_point_end_to_end(tmp_path, bound_after: float) -> None:
    """``nx-hook continuation-check`` as Claude Code runs it: a process under one named ``claude`` whose command line
    carries the prompt, the SessionStart payload on stdin, the identity read from a token file, the files on disk."""
    cfg = tmp_path / "cfg"
    path = _armed(c.continuations_root(cfg))
    token = tmp_path / "identity.token"
    staged = tmp_path / "staged.token"
    write_token_file(staged, TokenFile(identity="i5", generation=4, token=None, expires_at=None,
                                       session_id="new-sid", pid=1, started_at=1, proc_start=None))
    claude = tmp_path / "claude"
    claude.symlink_to("/bin/bash")
    # bash stays alive as the parent (no exec), so its pid is the hook's claude ancestor
    script = (f'(sleep {bound_after}; mv "{staged}" "{token}") &\n'
              f'[ {bound_after} = 0.0 ] && wait\n'
              f'"{sys.executable}" -m nexus._hook_runtime.entry continuation-check\n'
              f'rc=$?; wait; exit $rc')
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "NEXUS_CONFIG_DIR": str(cfg),
           "NX_IDENTITY_TOKEN": str(token), c.CHECK_ENV: "1"}
    done = subprocess.run([str(claude), "-c", script, "claude", "-n", "wren", "--", c.first_prompt(NONCE)],
                          input=json.dumps(_payload()), env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(f"continuation verified: {path} nonce {NONCE} identity i5 generation 3 -> 4"), (
        done.stdout, done.stderr)
    assert done.stdout.rstrip().endswith(c.completion_line("i5", NONCE))
    assert (cfg / "continuations" / "i5" / "consumed-new-sid.json").exists()


#: The bind as SessionStart runs it, against a stand-in engine holding the seat "wren" (identity i1) at generation 3.
_BIND = """
import os, sys
from pathlib import Path
from nexus.hooks.identity_bind import bind_at_session_start
from tests.identity.fake_engine import FakeEngine
engine = FakeEngine()
assert engine.stage(kind="seat", name="wren", state="unheld", generation=3) == "i1"
said = bind_at_session_start("new-sid", "startup", env={"NX_SEAT": "wren"}, claude_pid=int(sys.argv[1]),
                             client=engine, config_dir=Path(os.environ["NEXUS_CONFIG_DIR"]))
print(said.notices, file=sys.stderr)
"""


def test_the_check_finds_the_identity_the_bind_beside_it_wrote_under_the_registry_named_token_file(tmp_path) -> None:
    """No NX_IDENTITY_TOKEN: the bind names the token file from the Claude process's registry entry, and the check has
    to arrive at the same name by walking to that process itself."""
    cfg, home = tmp_path / "cfg", tmp_path / "home"
    (home / ".claude" / "sessions").mkdir(parents=True)
    path = _armed(c.continuations_root(cfg), "i1")
    driver = tmp_path / "bind.py"
    driver.write_text(_BIND, encoding="utf-8")
    claude = tmp_path / "claude"
    claude.symlink_to("/bin/bash")
    script = (f'printf \'{{"pid": %s, "startedAt": 123000, "sessionId": "new-sid"}}\' $$ > "{home}/.claude/sessions/$$.json"\n'
              f'(sleep 1; "{sys.executable}" "{driver}" $$) &\n'
              f'"{sys.executable}" -m nexus._hook_runtime.entry continuation-check\n'
              f'rc=$?; wait; exit $rc')
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "NEXUS_CONFIG_DIR": str(cfg), c.CHECK_ENV: "1",
           "PYTHONPATH": str(REPO)}
    done = subprocess.run([str(claude), "-c", script, "claude", "-n", "wren", "--", c.first_prompt(NONCE)],
                          input=json.dumps(_payload()), env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(f"continuation verified: {path} nonce {NONCE} identity i1 generation 3 -> 4"), (
        done.stdout, done.stderr)
    assert [p.name.split(".", 1)[1] for p in (cfg / "identity").glob("*.token")] == ["123000.token"]


def test_session_start_finds_the_identity_its_bind_wrote_and_tells_a_fresh_start(tmp_path) -> None:
    """The fresh-start line as ``session-start`` adds it: after the bind, in a process that has to find its own
    ``claude``, that process's command line (no restart prompt) and its token file."""
    cfg, home = tmp_path / "cfg", tmp_path / "home"
    (home / ".claude" / "sessions").mkdir(parents=True)
    path = _armed(c.continuations_root(cfg), "i1")
    driver = tmp_path / "start.py"
    driver.write_text(_BIND + "from nexus.hooks.session_start_verb import with_handoff\n"
                      'print(with_handoff("GUIDANCE", {"session_id": "new-sid", "source": "startup"}))\n',
                      encoding="utf-8")
    claude = tmp_path / "claude"
    claude.symlink_to("/bin/bash")
    script = (f'printf \'{{"pid": %s, "startedAt": 123000, "sessionId": "new-sid"}}\' $$ > "{home}/.claude/sessions/$$.json"\n'
              f'"{sys.executable}" "{driver}" $$\n'
              f'rc=$?; exit $rc')
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "NEXUS_CONFIG_DIR": str(cfg), c.CHECK_ENV: "1",
           "PYTHONPATH": str(REPO)}
    done = subprocess.run([str(claude), "-c", script, "claude", "-n", "wren"], env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(f"GUIDANCE\n\na handoff for i1 is at {path}, written "), (done.stdout, done.stderr)
    assert (cfg / "continuations" / "i1" / c.PENDING).exists(), "a fresh start consumes nothing"
