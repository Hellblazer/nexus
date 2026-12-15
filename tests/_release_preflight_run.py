# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run tests/e2e/release-preflight.sh end to end against stub ``uv`` and ``git``, and report what each leg ran.

The stubs make every leg cheap and let a test choose one leg's exit code, so a test sees what the script does with a
caller's environment and with each exit code of a leg, not what its text says. ``uv`` appends one line per call
(``<NX_LEDGER_MODE as the call saw it>\\t<its argv>``) to the log; the mineru weights check
(``publish-mineru-weights.py``) exits ``mineru_rc``; every other ``uv`` call exits 0. ``git`` does nothing, so the
script's ``git fetch`` never reaches a remote and no verdict marker is written.
"""
from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "e2e" / "release-preflight.sh"

_UV_STUB = """#!/bin/bash
printf '%s\\t%s\\n' "${NX_LEDGER_MODE-<unset>}" "$*" >> "$STUB_LOG"
case "$*" in *publish-mineru-weights.py*) exit "${STUB_MINERU_RC:-0}" ;; esac
exit 0
"""
_GIT_STUB = "#!/bin/bash\nexit 0\n"


@dataclass(frozen=True)
class PreflightRun:
    proc: subprocess.CompletedProcess[str]
    calls: list[tuple[str, str]]  # (NX_LEDGER_MODE seen by the call, its argv) per uv call, in order

    def call(self, needle: str) -> tuple[str, str]:
        hits = [c for c in self.calls if needle in c[1]]
        assert len(hits) == 1, f"expected exactly one uv call mentioning {needle!r}, got {self.calls}"
        return hits[0]


def run_release_preflight(tmp_path: Path, *, mineru_rc: int = 0, extra_env: dict[str, str] | None = None,
                          args: tuple[str, ...] = (), git_stub: str = _GIT_STUB) -> PreflightRun:
    stubs = tmp_path / "stub-bin"
    stubs.mkdir()
    for name, body in (("uv", _UV_STUB), ("git", git_stub)):
        (stubs / name).write_text(body)
        (stubs / name).chmod(stubs.joinpath(name).stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "uv-calls.log"
    env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}", "STUB_LOG": str(log),
           "STUB_MINERU_RC": str(mineru_rc), **(extra_env or {})}
    env.pop("RELEASE_PREFLIGHT_SOURCE_ONLY", None)
    proc = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=120, check=False)
    calls = [tuple(line.split("\t", 1)) for line in log.read_text().splitlines()] if log.exists() else []
    return PreflightRun(proc, calls)  # type: ignore[arg-type]
