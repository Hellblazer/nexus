# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forget a boot floor seen (nexus-p2m1x.35): the flag is process state, and a test session is one process.

``gateway_backoff`` remembers that a call waited out a ``boot_floor`` 503 so the next one reads ``/v1/status`` before it waits. In
production the flag clears on the engine's first success; across thousands of tests it would leak from a test that exhausts a floor
retry into the next test that meets one, which then reads a real status. This resets it before and after every test.
"""
from __future__ import annotations

import pytest

from nexus.db import gateway_backoff


@pytest.fixture(autouse=True)
def _reset_boot_floor_seen():
    gateway_backoff.reset_boot_floor_seen()
    yield
    gateway_backoff.reset_boot_floor_seen()
