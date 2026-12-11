# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The suite's structlog configuration, set once from ``pytest_configure``.

Logged exceptions render as plain text, as production writes them
(``nexus.logging_setup`` uses ``format_exc_info``). structlog's default
console renderer draws every ``exc_info`` as a rich traceback with each
frame's locals: about 40 ms and 9 MiB of allocation a render on an idle
laptop, against 0.2 ms and a few KiB for plain text. On a loaded CI shard
that render stalled a worker for tens of seconds inside a tuple claim's
lease, and the claim lapsed before the test's next call (CI run
48769514746, ``test_ack_reply_to_keys_only_subspace_leaves_request_claimed``;
earlier, nexus-bpikw's MVV journey).
"""
from __future__ import annotations

import structlog


def plain_traceback_processors(processors: list) -> list:
    """*processors* with every ``ConsoleRenderer`` replaced by one that renders
    exceptions as plain text. Refuses a chain that has no ``ConsoleRenderer``,
    since then nothing was made plain."""
    swapped = [
        structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)
        if isinstance(p, structlog.dev.ConsoleRenderer) else p
        for p in processors
    ]
    replaced = sum(isinstance(p, structlog.dev.ConsoleRenderer) for p in processors)
    assert replaced >= 1, f"no ConsoleRenderer to make plain in the structlog processors: {processors}"
    return swapped


def configure_suite_structlog(level: int) -> None:
    """Filter below *level* and render logged exceptions as plain text."""
    structlog.configure(
        processors=plain_traceback_processors(structlog.get_config()["processors"]),
        wrapper_class=structlog.make_filtering_bound_logger(level),
    )
