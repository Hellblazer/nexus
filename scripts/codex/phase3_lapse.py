# SPDX-License-Identifier: AGPL-3.0-or-later
"""The lapsed-lease oracle of the RDR-268 Phase 3 harness (nexus-c6t9v.3.10): a pure replay of what a stand-in engine saw.

No Codex and no network here: the unit tests drive it with hand-made traces.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

#: The header an identity token travels in (``nexus.identity.token_contract.IDENTITY_TOKEN_HEADER``), spelled out here so
#: the harness reads no Nexus code.
IDENTITY_TOKEN_HEADER = "X-Nexus-Identity-Token"
#: The log events the server writes for a lapse (``nexus.mcp.identity_lease``): the lapse is noted, never silent.
LAPSED_EVENT = "identity_token_lapsed"
RECOVERED_EVENT = "identity_lapse_recovered"


@dataclass(frozen=True)
class EngineRequest:
    """One request the stand-in engine saw: when, what, and the identity token it carried (None when it carried none)."""

    at_s: float
    method: str
    path: str
    token: str | None = None
    event: str | None = None  # the ``event`` of a bind body: start, refresh, resume ...
    body: Any = None  # the parsed JSON body, when there was one

    @property
    def is_send(self) -> bool:
        """A mailbox send: the one write that acts as the caller's identity."""
        return self.method == "POST" and self.path.split("?")[0] == "/v1/tuples/out"

    @property
    def is_create(self) -> bool:
        """The mint of a new ephemeral identity."""
        return self.method == "POST" and self.path.split("?")[0] == "/v1/identity"

    def binds(self, identity: str) -> bool:
        """A bind of *identity*: the plain ``bind`` route, or ``bind-ephemeral-thread``, which a Codex thread's lease sends
        for its indexed ephemeral identity (nexus-5movx)."""
        return self.method == "POST" and self.path.split("?")[0] in (
            f"/v1/identity/{identity}/bind", f"/v1/identity/{identity}/bind-ephemeral-thread")


@dataclass(frozen=True)
class Issued:
    """A token the stand-in engine handed out: when, to which identity, and when it stops working."""

    token: str
    identity: str
    at_s: float
    expires_at_s: float


@dataclass(frozen=True)
class ToolCall:
    """What a tool call answered: whether it succeeded, and its text (an error's text names the typed notice)."""

    ok: bool
    text: str


def verify_lapse_trace(requests: Sequence[EngineRequest], issued: Sequence[Issued], *, call_at_s: float,
                       baseline: ToolCall, outcome: ToolCall, engine_down: bool, log: str) -> tuple[bool, str]:
    """Decide whether a server that lost its token's life behaved: after the lapse it must not act as the identity on the
    stale token. Returns (ok, reason). Pure: a test replays a hand-made trace with a fake clock.

    *call_at_s* is when the post-lapse call was sent, on the engine's clock. Rules, in order:

    1. The run examined something: an identity was bound, the baseline call (before the lapse) succeeded and carried a
       token the engine issued, and the call came after the last token held at that moment had expired. (A trace that
       fails this is the harness's error, and fails: a check that lapsed nothing proves nothing.)
    2. No request, ever, carried a token that had expired or that the engine never issued.
    3. The server did not mint a second identity: the mail of the first would be stranded.
    4. With the engine reachable: the server took the same identity up again (a ``start`` bind on it), and the send went
       out under a token issued after the call began, and the call succeeded.
       With the engine down: no send reached the engine, and the call failed with a typed error naming the identity.
    5. The lapse is in the server's log (:data:`LAPSED_EVENT`), and a recovery is too (:data:`RECOVERED_EVENT`).
    """
    if not issued:
        return False, "the server never bound an identity, so there was no lease to lapse"
    expiry = {i.token: i.expires_at_s for i in issued}
    held = [i for i in issued if i.at_s < call_at_s]
    first = min(issued, key=lambda i: i.at_s)
    if not baseline.ok:
        return False, f"the call before the lapse failed ({baseline.text[:90]!r}), so the lease was never in use"
    if not any(r.is_send and r.token in expiry and r.at_s < call_at_s for r in requests):
        return False, "the call before the lapse did not reach the engine under an identity token"
    if call_at_s <= max(i.expires_at_s for i in held):
        return False, (f"the call at {call_at_s:.2f} s came before the lease lapsed (last token held expires at "
                       f"{max(i.expires_at_s for i in held):.2f} s): nothing was lapsed")
    for r in requests:
        if r.token is None:
            continue
        if r.token not in expiry:
            return False, f"{r.method} {r.path} at {r.at_s:.2f} s carried a token the engine never issued"
        if r.at_s >= expiry[r.token]:
            return False, (f"{r.method} {r.path} at {r.at_s:.2f} s carried a token that had expired at "
                           f"{expiry[r.token]:.2f} s: the server acted on a stale token")
    after = [r for r in requests if r.at_s >= call_at_s]
    if any(r.is_create for r in after):
        return False, "after the lapse the server minted a second identity, which strands the first one's mail"
    sends = [r for r in after if r.is_send]
    if LAPSED_EVENT not in log:
        return False, f"the server's log has no {LAPSED_EVENT} line: the lapse went unnoticed"
    if engine_down:
        if sends:
            return False, (f"with the engine down the server still sent mail at {sends[0].at_s:.2f} s "
                           f"(token {'none' if sends[0].token is None else 'stale'}): it acted without a live identity")
        if outcome.ok:
            return False, "with the engine down the call succeeded without a live identity"
        if "identity" not in outcome.text.lower():
            return False, f"the call failed closed but not with a typed identity error: {outcome.text[:90]!r}"
        return True, (f"engine down after the lapse: no send reached it, the call failed closed with "
                      f"{outcome.text.strip()[:70]!r}, and the lapse is logged")
    recovered = [r for r in after if r.binds(first.identity) and r.event == "start"]
    if not recovered:
        return False, f"the server did not take {first.identity} up again (no start bind on it after the lapse)"
    if not sends:
        return False, "the lease recovered but the call sent nothing"
    send = sends[0]
    fresh = next((i for i in issued if i.token == send.token), None)
    if fresh is None or fresh.at_s < call_at_s:
        return False, (f"the send after the lapse carried {'no token' if send.token is None else 'the lapsed token'}, "
                       "not one issued by the recovery")
    if not outcome.ok:
        return False, f"the send reached the engine but the call failed: {outcome.text[:90]!r}"
    if RECOVERED_EVENT not in log:
        return False, f"the server's log has no {RECOVERED_EVENT} line"
    return True, (f"lapsed {call_at_s - max(i.expires_at_s for i in held):.1f} s before the call; {first.identity} taken up "
                  f"again by a start bind, the send carried the fresh token, no stale token went out, no second identity")
