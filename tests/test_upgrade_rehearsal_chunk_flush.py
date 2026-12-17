# SPDX-License-Identifier: AGPL-3.0-or-later
"""``run_step`` keeps its chunk timeline as current as its log (nexus-zzbtl, nexus-w7df4).

The 8.10.2 6e on hellmini was killed from outside at lab-run's 7200 s cap; the step's ``.log`` held what it had printed
(it is flushed per read) but ``<step>.chunks.jsonl`` lost its tail, because the chunk file was never flushed and a kill
leaves the buffered part unwritten. The test reads the chunk file while the step is still running, which is what a reader
sees after a kill: without the flush it is empty.
"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path

from tests._settle import settle
from tests.test_upgrade_rehearsal_rehearse import ur


def test_the_chunk_file_holds_the_lines_printed_before_the_step_ends(tmp_path: Path) -> None:
    seen: list[list[dict]] = []

    def watch() -> None:
        chunks = tmp_path / "step.chunks.jsonl"
        # settle fails the thread (not the test) when the file stays empty; `seen` stays empty and the assertion below says why
        with contextlib.suppress(BaseException):
            settle(lambda: not (chunks.exists() and chunks.read_text().strip()), 4.0, what="the chunk file")
            seen.append([json.loads(ln) for ln in chunks.read_text().splitlines()])

    t = threading.Thread(target=watch)
    t.start()
    r = ur.run_step(
        "step", ["sh", "-c", "echo before-the-kill; sleep 6"], env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path,
        silence_limit_s=None, ceiling_s=5.0, log_dir=tmp_path,
    )
    t.join()
    assert r.status == "ceiling", "the step was still running while the chunk file was read"
    assert seen, "the chunk file stayed empty while the step ran: its tail is lost when the run is killed"
    assert "before-the-kill" in "".join(c["s"] for c in seen[0])
