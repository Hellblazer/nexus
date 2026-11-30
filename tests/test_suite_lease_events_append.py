# SPDX-License-Identifier: AGPL-3.0-or-later
"""Several processes append to one lease-events log at once and every line survives, whole.

The real use is several pytest runs on one box logging lease waits into one file, so the
writers are separate PROCESSES. On Windows the CRT's ``O_APPEND`` is a seek to the end and
then a separate write, so two writers that read the same end offset overwrite each other
(qwent lost 3 of 40 threaded lines); ``record_event`` opens the file append-only there.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

from tests import _suite_lease

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
WORKERS: int = 6
LINES_PER_WORKER: int = 200

_LINE_RE = re.compile(
    r"^ts=\S+ lease=suite name=suite host=\S+ pid=\d+ waited_s=0 outcome=refused "
    r'holder_pid=(?P<worker>\d+) holder_label="line (?P<line>\d+)"$'
)

_CHILD = """
import sys, time
from pathlib import Path
from tests import _suite_lease
go, worker, lines = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
Path(sys.argv[1] + f".ready{worker}").touch()
while not go.exists():
    time.sleep(0.001)
for i in range(lines):
    _suite_lease.record_event("suite", "refused", 0, holder_pid=worker, holder_label=f"line {i}")
"""


def test_concurrent_processes_never_lose_or_interleave_a_line(tmp_path: Path) -> None:
    log = tmp_path / "state" / "lease-events.log"
    go = tmp_path / "go"
    env = {**os.environ, _suite_lease.EVENTS_LOG_ENV: str(log)}
    children = [
        subprocess.Popen([sys.executable, "-c", _CHILD, str(go), str(w), str(LINES_PER_WORKER)], cwd=REPO_ROOT, env=env)
        for w in range(WORKERS)
    ]
    try:
        deadline = time.monotonic() + 120
        while not all(Path(f"{go}.ready{w}").exists() for w in range(WORKERS)):
            assert time.monotonic() < deadline, "the writers never all started"
            assert all(c.poll() is None for c in children), "a writer exited before the start signal"
            time.sleep(0.01)
        go.touch()  # every writer starts appending at once, and the first ones race to create the file
        assert [c.wait(timeout=120) for c in children] == [0] * WORKERS
    finally:
        for c in children:
            if c.poll() is None:
                c.kill()
    text = log.read_bytes().decode()
    lines = text.splitlines()
    assert len(lines) == WORKERS * LINES_PER_WORKER
    assert text.endswith("\n")
    parsed = [_LINE_RE.match(line) for line in lines]
    assert all(parsed), [line for line, m in zip(lines, parsed) if not m][:5]
    assert {(int(m["worker"]), int(m["line"])) for m in parsed if m} == {
        (w, i) for w in range(WORKERS) for i in range(LINES_PER_WORKER)
    }
