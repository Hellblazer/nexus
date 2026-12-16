# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whose engine request is it, after the hook's read is over: the hook's own, or one of the model's tool calls.

The prompt hook runs before the model. A request the engine sees while the hook runs is the hook's. A real model, told "mail could not
be checked", then calls tools of its own, and the same server sends those to the same engine. A request after the hook's window is the
model's only when a tool call the model made can explain it; one nothing explains is the hook's (a straggler: a retry begun after the
read deadline) and is reported by route and time.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from phase3_lapse import EngineRequest

#: The routes the hook's read sends, by what each is for: the identity bind, the capability probe, the read, the sender lookups.
_BIND = re.compile(r"/v1/identity(/i[0-9]+/bind)?")
_LOOKUP = re.compile(r"/v1/identity/sessions/.*")
HOOK_ROUTES = {"/version": "probe", "/v1/tuples/mailbox_peek": "read"}
#: The tool whose call sends those routes (the server's ``mailbox_peek``, which the hook runs): one call sends each route once.
PEEK_TOOL = "mailbox_peek"


def hook_route(path: str) -> str | None:
    """What the hook's read uses this route for (``bind``, ``probe``, ``read``, ``lookup``), or None for a route it never sends."""
    route = path.split("?")[0]
    if route in HOOK_ROUTES:
        return HOOK_ROUTES[route]
    if _LOOKUP.fullmatch(route):
        return "lookup"
    return "bind" if _BIND.fullmatch(route) else None


@dataclass(frozen=True)
class Split:
    """Requests after the hook's window, told apart: the model's (with the tool that explains each) and the ones nothing explains."""

    hook: list[EngineRequest]
    model: list[tuple[EngineRequest, str]]

    def describe(self, origin_s: float = 0.0) -> str:
        """Each request by method, route and seconds after ``origin_s``, and who made it."""
        rows = sorted([(r, f"the model, through its tool {tool}") for r, tool in self.model]
                      + [(r, "no model tool call explains it") for r in self.hook], key=lambda row: row[0].at_s)
        return "; ".join(f"{r.method} {r.path.split('?')[0]} at +{r.at_s - origin_s:.1f} s ({who})" for r, who in rows) or "no request"


def split_after_hook(requests: Sequence[EngineRequest], tool_calls: Sequence[str]) -> Split:
    """Match each request that came after the hook's window to a tool call the model made in the same prompt.

    A route the hook's read uses is explained only by the model's own ``mailbox_peek`` (one call sends each of the bind, the probe
    and the read once; sender lookups are not counted). Any other route is explained by a tool call that is not ``mailbox_peek``: the
    model called some tool and the server sent what the tool needs. A tuple verb's own tool (``tuple_in`` for ``/v1/tuples/in``) is
    named when the model made it; a tool's routes are not listed beyond that, so a request off the hook's path is not checked against
    which of the model's other tools sent it.
    """
    peeks = Counter({use: tool_calls.count(PEEK_TOOL) for use in ("bind", "probe", "read")})
    others = [t for t in tool_calls if t != PEEK_TOOL]
    hook: list[EngineRequest] = []
    model: list[tuple[EngineRequest, str]] = []
    for request in sorted(requests, key=lambda r: r.at_s):
        use = hook_route(request.path)
        if use is None:
            verb = f"tuple_{request.path.split('?')[0].rsplit('/', 1)[-1]}"
            tool = verb if verb in others else (others[0] if others else None)
            (model.append((request, tool)) if tool else hook.append(request))
        elif use == "lookup" and PEEK_TOOL in tool_calls:
            model.append((request, PEEK_TOOL))
        elif peeks[use] > 0:
            peeks[use] -= 1
            model.append((request, PEEK_TOOL))
        else:
            hook.append(request)
    return Split(hook, model)
