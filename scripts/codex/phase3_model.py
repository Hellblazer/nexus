# SPDX-License-Identifier: AGPL-3.0-or-later
"""Results, aggregation, the breaker oracle and the JSON report of the RDR-268 Phase 3 harness (nexus-c6t9v).

No Codex and no network here: this is the logic the unit tests drive with a fake clock.
"""
from __future__ import annotations

import enum
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

# The decided values of Open Questions 5 and 8 (bead nexus-c6t9v.1.2, Sam 2026-12-15): hook timeout 2.5 s, engine read
# deadline 1.5 s, and a breaker that skips the read for 60 s after 3 consecutive failures; one success resets it.
HOOK_TIMEOUT_S = 2.5
READ_DEADLINE_S = 1.5
BREAKER_FAILURES = 3
BREAKER_SKIP_S = 60.0
#: A skipped read must return this fast (the hook returns the fixed notice without a read).
SKIPPED_LATENCY_S = 0.25
#: A failed hook ends at the timeout, give or take Codex's own scheduling.
TIMEOUT_TOLERANCE_S = 0.5


class Status(enum.StrEnum):
    PASS = "pass"
    FAIL = "fail"
    SKIP = "skip"


class Skip(Exception):
    """Raised inside a check part: it cannot run here, and ``str(exc)`` says why."""


@dataclass(frozen=True)
class Result:
    id: str
    bead: str
    status: Status
    reason: str
    duration_s: float

    def as_json(self) -> dict[str, Any]:
        return {**asdict(self), "status": self.status.value, "duration_s": round(self.duration_s, 3)}


def summarize(results: Sequence[Result]) -> dict[str, Any]:
    """Counts and the overall verdict. Overall is ``fail`` on any failure and also when nothing passed: a run in which
    every check skipped examined nothing, and a pass over input it never examined is the vacuous gate this harness
    exists to refuse (the nexus-moht0 doctrine)."""
    counts = Counter(r.status for r in results)
    n_pass, n_fail, n_skip = counts[Status.PASS], counts[Status.FAIL], counts[Status.SKIP]
    if n_fail:
        overall, why = Status.FAIL, f"{n_fail} check(s) failed"
    elif n_pass == 0:
        overall, why = Status.FAIL, ("vacuous: every check skipped" if results else "vacuous: no check ran")
    else:
        overall, why = Status.PASS, f"{n_pass} passed, {n_skip} skipped"
    return {"overall": overall.value, "why": why, "total": len(results), "pass": n_pass, "fail": n_fail,
            "skip": n_skip, "beads": sorted({r.bead for r in results})}


def exit_code(summary: dict[str, Any]) -> int:
    return 0 if summary["overall"] == Status.PASS.value else 1


def report(results: Sequence[Result], *, build: dict[str, Any], catalog: Sequence[dict[str, str]],
           dry_run: bool) -> dict[str, Any]:
    return {"dry_run": dry_run, "build": build, "summary": summarize(results), "catalog": list(catalog),
            "checks": [r.as_json() for r in results]}


# ---------------------------------------------------------------------------------------------------------------------
# The breaker, as the oracle for the hook-timeout check


@dataclass
class Breaker:
    """The decided rule: ``failures`` consecutive failed reads open it for ``skip_s``; one success resets the count.

    The clock is injected, so a test steps time without sleeping. This class is what the check *expects* the packaged
    hook to do; it is not the hook's implementation.
    """

    clock: Callable[[], float]
    failures: int = BREAKER_FAILURES
    skip_s: float = BREAKER_SKIP_S
    _count: int = 0
    _open_until: float | None = field(default=None, repr=False)

    def allow(self) -> bool:
        if self._open_until is None:
            return True
        if self.clock() >= self._open_until:
            self._open_until = None
            self._count = 0
            return True
        return False

    def record(self, ok: bool) -> None:
        if ok:
            self._count = 0
            return
        self._count += 1
        if self._count >= self.failures:
            self._open_until = self.clock() + self.skip_s


@dataclass(frozen=True)
class PromptObservation:
    """One prompt against a hung engine: when it was submitted, how long its hook took, and how the hook ended."""

    at_s: float
    latency_s: float
    hook_status: str  # completed | failed | timed_out (any other word counts as a failure)


def read_failed(obs: PromptObservation, read_deadline_s: float = READ_DEADLINE_S) -> bool:
    """A read failed when its hook did not complete, or when it ran to the engine-read deadline: with a hung engine the
    tool gives up at the deadline and returns the notice, so the hook completes late but the read still failed."""
    return obs.hook_status != "completed" or obs.latency_s >= read_deadline_s - 0.1


def verify_breaker_trace(trace: Sequence[PromptObservation], *, hook_timeout_s: float = HOOK_TIMEOUT_S,
                         read_deadline_s: float = READ_DEADLINE_S, failures: int = BREAKER_FAILURES,
                         skip_s: float = BREAKER_SKIP_S) -> tuple[bool, str]:
    """Replay a trace of prompts against a hung engine through the breaker rule and compare. Returns (ok, reason).

    While the breaker is closed a prompt against a hung engine must fail its read within the hook timeout. While it is
    open the hook must return at once (the read is skipped and the fixed notice returned) and the engine is not asked.
    After ``skip_s`` the next prompt reads again. Prompts must be ordered by ``at_s``.
    """
    now = [0.0]
    breaker = Breaker(clock=lambda: now[0], failures=failures, skip_s=skip_s)
    reads = skips = 0
    for i, obs in enumerate(trace):
        now[0] = obs.at_s
        if breaker.allow():
            reads += 1
            failed = read_failed(obs, read_deadline_s)
            if obs.latency_s > hook_timeout_s + TIMEOUT_TOLERANCE_S:
                return False, (f"prompt {i}: the hook took {obs.latency_s:.2f} s, past the {hook_timeout_s} s hook "
                               f"timeout (+{TIMEOUT_TOLERANCE_S} s)")
            if not failed and i < failures:
                return False, f"prompt {i}: a hung engine gave a read that did not fail ({obs.latency_s:.2f} s)"
            breaker.record(not failed)
        else:
            skips += 1
            if obs.latency_s > SKIPPED_LATENCY_S:
                return False, (f"prompt {i} at {obs.at_s:.1f} s: the breaker is open, so the read must be skipped, but "
                               f"the hook took {obs.latency_s:.2f} s")
    if skips == 0:
        return False, f"the breaker never opened in {len(trace)} prompts ({reads} reads); expected {failures} failures then a skip"
    return True, f"{reads} reads and {skips} skipped prompts match the rule ({failures} failures, then {skip_s:g} s)"


# ---------------------------------------------------------------------------------------------------------------------
# The lapsed lease (RDR-268 Step 17, nexus-c6t9v.3.10)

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

    @property
    def is_send(self) -> bool:
        """A mailbox send: the one write that acts as the caller's identity."""
        return self.method == "POST" and self.path.split("?")[0] == "/v1/tuples/out"

    @property
    def is_create(self) -> bool:
        """The mint of a new ephemeral identity."""
        return self.method == "POST" and self.path.split("?")[0] == "/v1/identity"

    def binds(self, identity: str) -> bool:
        return self.method == "POST" and self.path.split("?")[0] == f"/v1/identity/{identity}/bind"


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
