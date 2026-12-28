# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stand-ins the major-version upgrade tests share."""
from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path

from nexus.daemon.service_registry import ServiceRegistry, SpawnLockHold


def job_lock(config_dir: Path) -> AbstractContextManager[SpawnLockHold]:
    """The service spawn lock of *config_dir*, held by this thread as the job holds it."""
    return ServiceRegistry(dir=config_dir, tier="storage_service").try_hold_spawn_lock()


@contextlib.contextmanager
def child(cwd: Path) -> Iterator[subprocess.Popen]:
    """A process of this test's own, sleeping in *cwd*. Stopped here if nothing under test stopped it."""
    python = sys._base_executable if sys.platform == "win32" else sys.executable
    proc = subprocess.Popen(
        [python, "-I", "-c", "import time; print('up', flush=True); time.sleep(120)"],
        cwd=cwd, stdout=subprocess.PIPE, start_new_session=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().splitlines() == [b"up"]
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        proc.stdout.close()
