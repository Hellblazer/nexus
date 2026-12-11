# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The suite's structlog configuration, set once from ``pytest_configure``.

Logged exceptions render as plain text, which is the shape production
writes (``nexus.logging_setup`` uses ``format_exc_info``). structlog's
default console renderer draws every ``exc_info`` as a rich traceback with
each frame's locals: about 40 ms and 9 MiB of allocation a render on an idle
laptop, against 0.2 ms and a few KiB for plain text.

Why this matters to the suite: in CI run 48769514746
(``test_ack_reply_to_keys_only_subspace_leaves_request_claimed``) a
process-local stall of about 30 s, and a second one of about 14 s, each began
at a rich ``exc_info`` render inside a tuple claim's lease, and the claim
lapsed. nexus-bpikw's MVV journey showed the same pairing. The engine and its
PG kept ticking through the stall and the host load was about 6x, far short
of what a 40 ms render would need to take 30 s, so what stretched the stall is
not identified. Rendering plain text removes the 9 MiB burst from the claim
window; it is not shown to remove the stall's trigger.
"""
from __future__ import annotations

import copy

import structlog


def _plain(renderer: structlog.dev.ConsoleRenderer) -> structlog.dev.ConsoleRenderer:
    """A copy of *renderer* that differs only in rendering exceptions as plain text.
    A fresh ``ConsoleRenderer()`` would also turn colors on, and tests that strip
    structlog's lines from captured stdout by their timestamp would then keep them."""
    plain = copy.copy(renderer)
    plain.exception_formatter = structlog.dev.plain_traceback
    return plain


def plain_traceback_processors(processors: list) -> list:
    """*processors* with every ``ConsoleRenderer`` replaced by a copy that renders
    exceptions as plain text. Refuses a chain that has no ``ConsoleRenderer``,
    since then nothing was made plain."""
    replaced = sum(isinstance(p, structlog.dev.ConsoleRenderer) for p in processors)
    if replaced < 1:
        raise RuntimeError(f"no ConsoleRenderer to make plain in the structlog processors: {processors}")
    return [_plain(p) if isinstance(p, structlog.dev.ConsoleRenderer) else p for p in processors]


def configure_suite_structlog(level: int) -> None:
    """Filter below *level* and render logged exceptions as plain text."""
    structlog.configure(
        processors=plain_traceback_processors(structlog.get_config()["processors"]),
        wrapper_class=structlog.make_filtering_bound_logger(level),
    )
