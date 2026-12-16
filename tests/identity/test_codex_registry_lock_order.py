# SPDX-License-Identifier: AGPL-3.0-or-later
"""The subscription cache's lock may take the thread registry's lock, never the reverse (nexus-hxa24, round 9).

A call loads its subscription set under the cache lock and, inside that load, reads the token header, which asks the
registry for the call's lease and so takes the registry lock; the detach asks ``_came_back`` the same way. Letting a
thread go used to take the cache lock under the registry lock: each held one and wanted the other, and an ``unpin`` on
the event loop stopped the server."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCENARIO = Path(__file__).with_name("lock_order_scenario.py")


def test_letting_a_thread_go_while_another_call_loads_its_subscription_set_does_not_deadlock() -> None:
    done = subprocess.run([sys.executable, str(SCENARIO)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")})
    assert done.returncode == 0 and "DONE" in done.stdout, (done.stdout, done.stderr[-2000:])
