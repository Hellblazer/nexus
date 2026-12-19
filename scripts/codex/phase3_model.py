# SPDX-License-Identifier: AGPL-3.0-or-later
"""Results, aggregation, the breaker oracle and the JSON report of the RDR-268 Phase 3 harness (nexus-c6t9v).

No Codex and no network here: this is the logic the unit tests drive with a fake clock.
"""
from __future__ import annotations

import enum
import re
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

# The decided values of Open Questions 5 and 8 (bead nexus-c6t9v.1.2, Sam 2026-12-15): the design budget is 2.5 s, but Codex
# declares hook timeouts in whole seconds, so Sam approved 3 s as the DECLARED timeout the same day (board ask
# codex-hook-timeout-3s). The engine read ends at 1.5 s, and 3 failures in a row skip the read for 60 s; one success resets.
HOOK_TIMEOUT_S = 3.0
DESIGN_BUDGET_S = 2.5
READ_DEADLINE_S = 1.5
BREAKER_FAILURES = 3
BREAKER_SKIP_S = 60.0
#: A prompt whose read is skipped must return this fast (the hook returns the fixed notice without a read).
SKIPPED_LATENCY_S = 0.5
#: Slack past the read deadline for Codex's scheduling and the tool's return. Half a second: a hook that waits 2.2 s on a 1.5 s
#: deadline is a defect, not scheduling.
READ_MARGIN_S = 0.5
#: The fixed notice the tool returns when it could not check the mail (Sam, bead nexus-c6t9v.1.2: "mail could not be checked").
NOTICE_PATTERN = r"could not be checked"
NOTICE_RE = re.compile(NOTICE_PATTERN, re.I)
#: The exit status of a run in which nothing failed but a bead is still unproven.
EXIT_INCOMPLETE = 3


class Status(enum.StrEnum):
    PASS = "pass"
    FAIL = "fail"
    SKIP = "skip"
    INCONCLUSIVE = "inconclusive"  # the run could not exercise the scenario (a model turn ended first): never counted as a pass


class Tier(enum.StrEnum):
    """What a result proves. Only ``bead`` results prove what a bead names; the rest are groundwork that must not read as it."""

    SETUP = "setup"  # the harness and the build are sound enough to run anything
    CONTROL = "control"  # Codex itself does what the RDR says it does, on a fixture
    PARTIAL = "partial"  # a part of the bead's claim, without the scenario the bead names
    BEAD = "bead"  # the scenario the bead names


class Skip(Exception):
    """Raised inside a check part: it cannot run here, and ``str(exc)`` says why."""

    implemented = True


class NotImplementedPart(Skip):
    """A part this harness cannot do yet. It skips like any other, but the report says the code is missing, not the input."""

    implemented = False


@dataclass(frozen=True)
class Result:
    id: str
    bead: str
    status: Status
    reason: str
    duration_s: float
    tier: Tier = Tier.PARTIAL
    implemented: bool = True

    def as_json(self) -> dict[str, Any]:
        return {**asdict(self), "status": self.status.value, "tier": self.tier.value, "duration_s": round(self.duration_s, 3)}


def rollup(results: Sequence[Result], beads: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Per bead: ``pass`` only when it has bead-tier checks, every one of them passed and nothing failed; ``fail`` on any
    failure; otherwise ``incomplete``, with the open bead-tier checks and why."""
    out: dict[str, dict[str, Any]] = {}
    for bead in beads:
        mine = [r for r in results if r.bead == bead]
        core = [r for r in mine if r.tier == Tier.BEAD]
        open_ = [r for r in core if r.status in (Status.SKIP, Status.INCONCLUSIVE)]  # an inconclusive run is not a pass
        if any(r.status == Status.FAIL for r in mine):
            verdict = "fail"
        elif core and not open_:
            verdict = "pass"
        else:
            verdict = "incomplete"
        out[bead] = {"verdict": verdict, "checks": len(mine), "pass": sum(r.status == Status.PASS for r in mine),
                     "fail": sum(r.status == Status.FAIL for r in mine), "skip": sum(r.status == Status.SKIP for r in mine),
                     "bead_tier": len(core), "bead_tier_pass": sum(r.status == Status.PASS for r in core),
                     "not_implemented": sum(not r.implemented for r in mine),
                     "open": [{"id": r.id, "implemented": r.implemented, "reason": r.reason[:240]} for r in open_]
                     or ([] if core else [{"id": "(none)", "implemented": False, "reason": "no bead-tier check ran"}])}
    return out


def summarize(results: Sequence[Result], beads: Sequence[str] | None = None) -> dict[str, Any]:
    """Counts, the per-bead rollup and the overall verdict.

    ``fail`` on any failure, and also when nothing passed (a run in which every check skipped examined nothing: the
    nexus-moht0 doctrine). ``incomplete`` when nothing failed but some bead has no passing bead-tier check or still has a
    skipped one; ``pass`` only when every bead is proven. The exit status follows: 0, 1, :data:`EXIT_INCOMPLETE`.
    """
    names = sorted(set(beads) if beads is not None else {r.bead for r in results})
    per_bead = rollup(results, names)
    counts = Counter(r.status for r in results)
    n_pass, n_fail, n_skip = counts[Status.PASS], counts[Status.FAIL], counts[Status.SKIP]
    n_inconclusive = counts[Status.INCONCLUSIVE]
    unproven = [b for b, v in per_bead.items() if v["verdict"] != "pass"]
    if n_fail:
        overall, why = "fail", f"{n_fail} check(s) failed"
    elif n_pass == 0:
        overall, why = "fail", ("vacuous: every check skipped" if results else "vacuous: no check ran")
    elif unproven:
        overall, why = "incomplete", f"{len(unproven)} of {len(per_bead)} bead(s) have no complete bead-tier proof: {', '.join(unproven)}"
    else:
        overall, why = "pass", f"{n_pass} passed, {n_skip} skipped, every bead proven"
    return {"overall": overall, "why": why, "total": len(results), "pass": n_pass, "fail": n_fail, "skip": n_skip, "inconclusive": n_inconclusive,
            "not_implemented": sum(not r.implemented for r in results),
            "by_tier": {t.value: {s.value: sum(r.tier == t and r.status == s for r in results) for s in Status} for t in Tier},
            "beads": names, "per_bead": per_bead}


def exit_code(summary: dict[str, Any]) -> int:
    return {"pass": 0, "incomplete": EXIT_INCOMPLETE}.get(summary["overall"], 1)


def report(results: Sequence[Result], *, build: dict[str, Any], catalog: Sequence[dict[str, str]], dry_run: bool,
           beads: Sequence[str] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {"dry_run": dry_run, "build": build, "summary": summarize(results, beads), "catalog": list(catalog),
           "checks": [r.as_json() for r in results]}
    out.update(extra or {})
    return out


# ---------------------------------------------------------------------------------------------------------------------
# The breaker, as the oracle for the hook-timeout check (nexus-c6t9v.3.9)


@dataclass
class Breaker:
    """The decided rule: ``failures`` consecutive failed reads open it for ``skip_s``; one success resets the count.

    The decision does not say what happens when the window ends. Two readings fit it, and the check accepts both and reports
    which the hook follows: ``half_open=False`` (the default) forgets the failures at the end of the window, so a failing
    read after it is failure 1 of 3; ``half_open=True`` keeps them, so one failing read after the window opens it again.
    The clock is injected, so a test steps time without sleeping. This is what the check *expects* of the packaged hook.
    """

    clock: Callable[[], float]
    failures: int = BREAKER_FAILURES
    skip_s: float = BREAKER_SKIP_S
    half_open: bool = False
    _count: int = 0
    _open_until: float | None = field(default=None, repr=False)
    opened: list[float] = field(default_factory=list)

    def allow(self) -> bool:
        if self._open_until is None:
            return True
        if self.clock() >= self._open_until:
            self._open_until = None
            self._count = max(0, self.failures - 1) if self.half_open else 0
            return True
        return False

    def record(self, ok: bool) -> None:
        if ok:
            self._count = 0
            return
        self._count += 1
        if self._count >= self.failures:
            self._open_until = self.clock() + self.skip_s
            self.opened.append(self.clock())


@dataclass(frozen=True)
class PromptObservation:
    """One prompt: when it was submitted, how long its hook took, how the hook ended, and what the engine and the model saw.

    ``engine`` is the state the harness put the stand-in engine in for the prompt (``ok`` or ``hang``). ``attempts`` counts
    the engine connections made during the hook, ``late_attempts`` those that began later than the read deadline (plus a
    margin) after the hook started. ``ran`` is False when Codex reported no UserPromptSubmit hook run at all.
    """

    at_s: float
    latency_s: float | None
    hook_status: str
    engine: str = "hang"
    ran: bool = True
    attempts: int = 0
    late_attempts: int = 0
    notice: bool = False
    mail_pending: bool = False
    delivered: bool = False
    #: The late attempts in words (method, route, seconds, and that no model tool call explains them), for a failure's text.
    late_what: str = ""
    #: The model's own ``mailbox_peek`` calls in this prompt that asked the engine. They run after the hook and share the server's
    #: breaker (``mail_peek._STATE``, one per server process), so each one records like a hook read: a failure on a hung engine,
    #: a success on a healthy one, and none while the breaker is open.
    model_reached: int = 0


class _Stepper:
    """Iterates a trace and sets the replay clock to each prompt's time as it is handed out."""

    def __init__(self, trace: Sequence[PromptObservation], now: list[float]) -> None:
        self.trace, self.now = trace, now

    def __len__(self) -> int:
        return len(self.trace)

    def __iter__(self) -> Iterator[PromptObservation]:
        for obs in self.trace:
            self.now[0] = obs.at_s
            yield obs


def _replay(trace: _Stepper, breaker: Breaker, read_deadline_s: float, pin_within_s: float | None = None) -> tuple[bool, str]:
    reads = skips = after_window = late_skips = 0
    for i, obs in enumerate(trace):
        tag = f"prompt {i} at {obs.at_s:.1f} s"
        if not obs.ran:
            return False, f"{tag}: Codex ran no UserPromptSubmit hook (hook status {obs.hook_status!r}); nothing was checked"
        if obs.latency_s is None:
            return False, f"{tag}: Codex reported no hook duration"
        if breaker.allow():
            reads += 1
            after_window += bool(breaker.opened) and obs.at_s >= breaker.opened[-1] + breaker.skip_s
            if obs.attempts < 1:
                return False, f"{tag}: the breaker is closed, so the hook must read, but the engine saw no connection"
            if obs.late_attempts:
                return False, (f"{tag}: {obs.late_attempts} engine attempt(s) began after the {read_deadline_s} s read deadline "
                               f"(the read must stop at the deadline){f': {obs.late_what}' if obs.late_what else ''}")
            if obs.hook_status != "completed":
                return False, (f"{tag}: the hook ended {obs.hook_status} after {obs.latency_s:.2f} s instead of completing with the "
                               f"notice at the {read_deadline_s} s read deadline: the read outlived its deadline")
            if obs.engine == "hang":
                if obs.latency_s > read_deadline_s + READ_MARGIN_S:
                    return False, f"{tag}: the hook took {obs.latency_s:.2f} s against a {read_deadline_s} s read deadline"
                if not obs.notice:
                    return False, f"{tag}: a hung read returned no 'mail could not be checked' notice"
                breaker.record(False)
            else:
                if obs.mail_pending and not obs.delivered:
                    return False, f"{tag}: the engine was healthy and mail was pending, but the reference did not reach the model"
                breaker.record(True)
        else:
            skips += 1
            late_skips += pin_within_s is not None and obs.at_s >= breaker.opened[-1] + breaker.skip_s - pin_within_s
            if obs.attempts:
                return False, f"{tag}: the breaker is open, yet the engine saw {obs.attempts} connection(s)"
            if obs.latency_s > SKIPPED_LATENCY_S:
                return False, f"{tag}: the breaker is open, so the read must be skipped, but the hook took {obs.latency_s:.2f} s"
            if not obs.notice:
                return False, f"{tag}: a skipped read returned no 'mail could not be checked' notice"
            if obs.delivered:
                return False, f"{tag}: the breaker is open but pending mail was delivered (it must wait for a later healthy read)"
        for _ in range(obs.model_reached):  # the model's own reads, after the hook, through the same breaker
            if not breaker.allow():
                return False, (f"{tag}: the breaker is open, yet the model's own mailbox_peek reached the engine (an open breaker "
                               "skips every read, the model's included)")
            breaker.record(obs.engine != "hang")
    if not breaker.opened:
        return False, f"the breaker never opened in {len(trace)} prompts ({reads} reads); expected {breaker.failures} failures then a skip"
    if skips == 0:
        return False, "no prompt fell inside the skip window"
    if pin_within_s is not None and late_skips == 0:
        return False, (f"no skipped prompt fell in the last {pin_within_s:g} s of the {breaker.skip_s:g} s window, so a window shorter "
                       "than the decided one would pass")
    if after_window == 0:
        return False, f"no prompt came after the {breaker.skip_s:g} s window, so the end of the window was not examined"
    return True, f"{reads} reads and {skips} skipped prompts match the rule ({breaker.failures} failures, then {breaker.skip_s:g} s)"


def verify_breaker_trace(trace: Sequence[PromptObservation], *, read_deadline_s: float = READ_DEADLINE_S,
                         failures: int = BREAKER_FAILURES, skip_s: float = BREAKER_SKIP_S,
                         pin_within_s: float | None = None) -> tuple[bool, str]:
    """Replay a trace of prompts through the breaker rule and compare. Returns (ok, reason). The reason names the reading of
    "the count after the window" that matched (it accepts both; see :class:`Breaker`).

    Closed breaker: the hook reads (the engine sees a connection), every attempt starts before the read deadline, the hook
    completes at the deadline with the fixed notice when the engine hangs, and delivers pending mail when it is healthy.
    Open breaker: no connection, a fast hook, the notice, and no delivery. A trace with no hook run, with no attempt, or that
    never opens the breaker or never reaches the end of the window fails. Prompts must be ordered by ``at_s``. With
    ``pin_within_s`` a trace must also hold a skipped prompt in the last ``pin_within_s`` seconds of the window (measured from
    the failing prompt's submit time): without one, a window shorter than the decided one is indistinguishable from it.
    """
    now = [0.0]
    first_failure = ""
    for half_open in (False, True):
        breaker = Breaker(clock=lambda: now[0], failures=failures, skip_s=skip_s, half_open=half_open)
        ok, why = _replay(_Stepper(trace, now), breaker, read_deadline_s, pin_within_s)
        if ok:
            reading = ("one failing read after the window opens it again (half-open)" if half_open
                       else "the failure count resets when the window ends")
            return True, f"{why}; after the window: {reading}"
        first_failure = first_failure or why
    return False, first_failure
