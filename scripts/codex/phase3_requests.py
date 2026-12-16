# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whose engine request is it, after the hook's read is over: the hook's own, or one of the model's tool calls.

The hook and the model share one server process, token and identity, so a request carries no tag of who made it. What the harness has
is time: Codex reports each model tool call with its ``item/started`` and ``item/completed`` times (the harness clock, which the
engine's request times use too), and the prompt hook finishes before the model runs. A request is the model's only when it falls
inside the span of one unused, completed ``nexus`` tool call of the verb or route it belongs to, whose arguments do not contradict the
request, one request to one call. Anything at or before the hook's completion, outside every call's span, or with no such call is the
hook's, and is reported by route and time. No call explains a request it did not send, and no call explains more than one.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from phase3_lapse import EngineRequest

#: The routes the hook's read sends, by what each is for: the identity bind, the capability probe, the read, the sender lookups.
_BIND = re.compile(r"/v1/identity(/i[0-9]+/bind)?")
_LOOKUP = re.compile(r"/v1/identity/sessions/.*")
HOOK_ROUTES = {"/version": "probe", "/v1/tuples/mailbox_peek": "read"}
#: The tool whose call sends those routes (the server's ``mailbox_peek``, which the hook runs): one call sends each route once.
PEEK_TOOL = "mailbox_peek"
#: A read shows at most eight messages (``mail_peek``'s page), and the server looks a sender up once per message.
LOOKUPS_PER_PEEK = 8
#: The one server the model's tool calls are read from: a call to any other server explains nothing.
NEXUS_SERVER = "nexus"
#: The tools a model calls for each route it sends, and no others. ``/v1/tuples/inp`` (the probe form) has no tool of its own.
ROUTE_TOOLS: dict[str, tuple[str, ...]] = {
    "/v1/tuples/in": ("tuple_in",), "/v1/tuples/ack": ("tuple_ack",), "/v1/tuples/nack": ("tuple_nack",),
    "/v1/tuples/renew": ("tuple_renew",), "/v1/tuples/release": ("tuple_release",), "/v1/tuples/out": ("mailbox_send", "tuple_out"),
    "/v1/tuples/rd": ("tuple_rd",), "/v1/tuples/rdp": ("tuple_rd",)}
SCRATCH_TOOLS = ("scratch", "scratch_manage")
#: How long before its ``item/started`` notice reached the harness a call may already have sent its request.
SPAN_SLACK_S = 0.25
#: The request fields a call's arguments must agree with when both name one.
MATCH_KEYS = ("claimant", "subspace", "claim_id")


@dataclass(frozen=True)
class ModelCall:
    """One MCP tool call the model made (a completed ``mcpToolCall`` item of the ``nexus`` server): its tool, its arguments, and
    when it started and completed on the harness clock. ``floor_s`` is when the prompt's hook finished: no call of the model began
    before it, so nothing at or before it is the call's."""

    tool: str
    started_s: float
    completed_s: float
    id: str = ""
    floor_s: float = 0.0
    arguments: Mapping[str, Any] = field(default_factory=dict, compare=False, hash=False)

    def covers(self, at_s: float) -> bool:
        return at_s > self.floor_s and self.started_s - SPAN_SLACK_S <= at_s <= self.completed_s

    def fits(self, body: Mapping[str, Any] | None) -> bool:
        """The call's arguments do not contradict the request: a claimant, subspace or claim id both name must be the same."""
        return all(self.arguments[k] == body[k] for k in MATCH_KEYS if body and k in self.arguments and k in body)


def route_tools(path: str) -> tuple[str, ...]:
    """The tools whose call sends ``path`` (none for a route no tool sends)."""
    route = path.split("?")[0]
    return ROUTE_TOOLS.get(route, SCRATCH_TOOLS if route.startswith("/v1/t1/") else ())


class Unused:
    """The model's calls, each of which explains at most one request."""

    def __init__(self, calls: Sequence[ModelCall]) -> None:
        self.calls = list(calls)
        self.used: set[int] = set()

    def take(self, tools: Sequence[str], at_s: float, body: Mapping[str, Any] | None = None) -> ModelCall | None:
        """Use the unused call of one of ``tools`` that covers ``at_s`` and fits ``body`` (the one that ends first), or None."""
        found = [i for i, c in enumerate(self.calls) if i not in self.used and c.tool in tools and c.covers(at_s) and c.fits(body)]
        if not found:
            return None
        pick = min(found, key=lambda i: self.calls[i].completed_s)
        self.used.add(pick)
        return self.calls[pick]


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


def split_after_hook(requests: Sequence[EngineRequest], calls: Sequence[ModelCall]) -> Split:
    """Match each request that came after the hook's window to one model tool call, by time, route and arguments.

    A route the hook's read uses is explained only by the span of the model's own ``mailbox_peek``: that one call sends each of the
    bind, the probe and the read once, and at most :data:`LOOKUPS_PER_PEEK` sender lookups (a peek that sent nothing explains nothing,
    and a peek's span explains nothing outside it). Any other route is explained by the one unused call of the tool that sends it
    (``tuple_in`` for ``/v1/tuples/in``), inside its span; a route no tool sends is never the model's.
    """
    pool = Unused([c for c in calls if c.tool != PEEK_TOOL])
    peeks = [c for c in sorted(calls, key=lambda c: c.started_s) if c.tool == PEEK_TOOL]
    sent: dict[int, list[str]] = {i: [] for i in range(len(peeks))}
    hook: list[EngineRequest] = []
    model: list[tuple[EngineRequest, str]] = []
    for request in sorted(requests, key=lambda r: r.at_s):
        use = hook_route(request.path)
        if use is None:
            call = pool.take(route_tools(request.path), request.at_s, request.body if isinstance(request.body, Mapping) else None)
            (model.append((request, call.tool)) if call else hook.append(request))
            continue
        cap = LOOKUPS_PER_PEEK if use == "lookup" else 1
        slot = next((i for i, c in enumerate(peeks) if c.covers(request.at_s) and sent[i].count(use) < cap
                     and (use != "lookup" or "read" in sent[i])), None)
        if slot is None:
            hook.append(request)
        else:
            sent[slot].append(use)
            model.append((request, PEEK_TOOL))
    return Split(hook, model)
