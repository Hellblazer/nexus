# SPDX-License-Identifier: AGPL-3.0-or-later
"""One rerank time budget for one client search (nexus-nnhwh, GH #1716).

The local engine bounds the rerank of ONE request at 30 s
(``NX_RERANK_DEADLINE_MS``). A client search that fans out over many
collections sends many requests, each with its own 30 s, so the time a search
can take is as long as the sum of its slow requests: one ``corpus=all`` search
with ``lexical=true`` was reported (by the reporter, not measured here) to make
73 rerank requests that each ran to their deadline and not finish in seven
minutes. Measured on a local engine with a slow reranker (76 collections,
lexical): 102.3 s and 81 rerank requests without this budget, 62.3 s and 24 with
it.

:class:`RerankBudget` is the bound the client adds: wall-clock time, from the
search's first rerank request, retrieval included. It is not a sum of rerank
times. One instance is made per search (``search_cross_corpus`` makes it, or
takes the one its caller made, so that a caller that runs the search again for
more rows, as the MCP ``search`` tool does, spends one budget on all of it).
Every rerank request a search makes, on either route, in either leg, in a
per-collection rerun, asks :meth:`RerankBudget.admit` first. Past the budget no
further rerank is requested: the retrieval still runs, the rows come back
unranked, and every collection of the search reports the same degrade through
``rerank_meta_out`` (:meth:`RerankBudget.skipped_meta`), so the whole page is in
the unscored order, even the part that was scored before the budget ran out.
A healthy search that takes longer than the budget, and used to come back fully
reranked, now comes back unscored: the default is 60 s so that a wide search on
a healthy machine (measured 34 s on 76 collections) stays whole.

A slow machine does not wait for the budget. The engine's own deadline
degrade on any call (``rerank_error`` starting :data:`ENGINE_DEADLINE_MARKER`)
ends the budget at once: a machine that cannot score one request in the engine's
30 s will not score the next, so a slow search stops after about one engine
deadline, whatever the budget is.

What this does not bound, stated: a request admitted just before the budget
ran out is already at the engine and runs to its own engine deadline, so a search
can run one engine deadline (30 s) plus the resend waits past the budget. The
request deadline header cannot shorten it, because the engine applies that
deadline to the whole request, retrieval included (on ``/search-per-collection``
a short one fails the embed and the arms).

The gateway's 503 resend ladder in ``http_vector_client`` is below this layer, so
a search binds its budget to the worker thread (:func:`bound`) and the ladder
asks it before each send: a resend after the budget ran out drops the rerank
fields from the body and goes out unranked. When the ladder has used its resends
on the engine's ONNX admission refusal (503 ``local ONNX admission queue full``,
from the embed or the rerank: the body does not say which) and the request asked
for rerank, it sends one last attempt without rerank, and the budget ends
(:meth:`RerankBudget.note_onnx_admission_refusal`): the rows are served and nothing
more is asked of a queue that cannot take it. Any other 503 is handled as before.

The budget applies in local mode by default (the engine's 30 s exists for the
local cross-encoder; Voyage reranks in about a second). ``search.rerank_budget_seconds``
overrides it in either mode: a positive number (or a numeric string, which is what
``nx config set`` stores) is that many seconds, ``0`` turns it off.
"""
from __future__ import annotations

import contextlib
import contextvars
import math
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import structlog

__all__ = [
    "DEFAULT_BUDGET_SECONDS",
    "ENGINE_DEADLINE_MARKER",
    "ONNX_ADMISSION_BODY_MARKER",
    "REMEDY",
    "RerankBudget",
    "bound",
    "current",
]

_log = structlog.get_logger(__name__)

#: The default budget in local mode. Twice the engine's own 30 s per rerank request
#: (``CrossEncoderReranker.DEFAULT_DEADLINE_BUDGET_MS``), so that a healthy wide search (76 collections
#: measured 34 s) stays fully reranked; a slow machine stops sooner, at the engine's own deadline degrade.
DEFAULT_BUDGET_SECONDS: float = 60.0

#: The body of the engine's 503 for an interactive ONNX call that waited its whole admission timeout
#: (``OnnxAdmissionReply.BODY``). The same body answers the query embed and the rerank, so it names neither.
#: ``tests/test_nnhwh_rerank_budget.py`` pins it to the Java source.
ONNX_ADMISSION_BODY_MARKER = "local ONNX admission queue full"

#: What a reader can do about a spent budget, appended to every degrade reason.
REMEDY = "search fewer collections, or raise search.rerank_budget_seconds"

#: The start of the message the engine puts in ``rerank_error`` when its own deadline cut a rerank
#: (``RerankDeadlineExceededException``). A degrade that carries it means this machine cannot score
#: what it was handed in the time allowed, so asking again is futile. ``tests/test_nnhwh_rerank_budget.py``
#: pins it to the Java source.
ENGINE_DEADLINE_MARKER = "the local rerank ran out of time"


class RerankBudget:
    """The rerank time one search may spend. Thread-safe: a search's pool workers share one instance.

    *seconds* ``None`` or ``<= 0`` is no budget: every request is admitted. *clock* is injectable
    (``time.monotonic`` units).
    """

    def __init__(self, seconds: float | None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._seconds = float(seconds) if seconds is not None and seconds > 0 else None
        self._clock = clock
        self._lock = threading.Lock()
        self._started_at: float | None = None
        self._reason: str | None = None
        self._admitted = 0
        self._skipped = 0

    @classmethod
    def for_search(cls, cfg: dict, *, local_mode: bool, clock: Callable[[], float] = time.monotonic) -> RerankBudget:
        """The budget for one search under *cfg*.

        ``search.rerank_budget_seconds``: a positive number = that many seconds in either mode, ``0`` =
        none, unset = :data:`DEFAULT_BUDGET_SECONDS` in local mode and none in cloud mode. A negative,
        non-numeric, non-finite or bool value is a config mistake that must not switch the bound off
        silently: logged, and the mode's default applies.
        """
        default = DEFAULT_BUDGET_SECONDS if local_mode else None
        configured = (cfg.get("search") or {}).get("rerank_budget_seconds")
        if configured is None:
            return cls(default, clock=clock)
        if isinstance(configured, str):  # ``nx config set`` stores what was typed
            try:
                configured = float(configured.strip())
            except ValueError:
                pass
        if (isinstance(configured, (int, float)) and not isinstance(configured, bool)
                and math.isfinite(configured) and configured >= 0):
            return cls(configured, clock=clock)
        _log.warning(
            "search_rerank_budget_seconds_invalid",
            value=repr(configured),
            consequence=f"the default of {default} seconds applies" if default is not None else "no budget applies (cloud mode)",
        )
        return cls(default, clock=clock)

    @property
    def seconds(self) -> float | None:
        return self._seconds

    @property
    def tripped(self) -> bool:
        """True once a request has been refused (or the engine said it cannot score in time)."""
        return self._reason is not None

    @property
    def admitted(self) -> int:
        return self._admitted

    @property
    def skipped(self) -> int:
        return self._skipped

    def admit(self) -> bool:
        """May the caller send one more rerank request? Starts the clock on the first call.

        Once refused, always refused: the budget does not come back."""
        if self._seconds is None:
            return True
        with self._lock:
            now = self._clock()
            if self._started_at is None:
                self._started_at = now
            self._expire_locked(now)
            if self._reason is not None:
                self._skipped += 1
                return False
            self._admitted += 1
            return True

    def _expire_locked(self, now: float) -> None:
        if self._reason is None and self._started_at is not None and now - self._started_at >= self._seconds:  # type: ignore[operator]
            self._reason = (
                f"the {self._seconds:g} s rerank budget for this search ran out after "
                f"{self._admitted} rerank request(s)"
            )
            _log.warning(
                "search_rerank_budget_spent",
                budget_s=self._seconds, admitted=self._admitted, elapsed_s=round(now - self._started_at, 3),
            )

    @property
    def active(self) -> bool:
        """True when a budget applies (a disabled one admits everything and refuses nothing)."""
        return self._seconds is not None

    def refuse_resend(self) -> bool:
        """Must a request that is about to be sent again drop its rerank? True once the budget is spent.

        Called by the HTTP layer before each send of a request that asks for rerank. Does not count as an
        admission: the caller admitted the request once, a resend is the same request."""
        if self._seconds is None:
            return False
        with self._lock:
            self._expire_locked(self._clock())
            if self._reason is None:
                return False
            self._skipped += 1
            return True

    def note_onnx_admission_refusal(self) -> None:
        """The engine's ONNX admission queue refused a request that asked for rerank, through every resend, and the
        HTTP layer is about to send it once more without. Ends the budget: more rerank requests would only deepen
        the queue. The refusal does not say whether the embed or the rerank was refused, so the reason does not."""
        with self._lock:
            if self._reason is None:
                self._reason = (
                    f"the engine's ONNX queue stayed full for a request that asked for rerank, after "
                    f"{self._admitted} rerank request(s)"
                )
                _log.warning("search_rerank_budget_spent", cause="onnx_admission", admitted=self._admitted)
            self._skipped += 1

    def note_meta(self, meta: dict[str, Any]) -> None:
        """Read one rerank call's degrade state: the engine's own deadline firing ends the budget at once."""
        if self._seconds is None or self._reason is not None:
            return
        error = meta.get("error")
        if meta.get("degraded") and isinstance(error, str) and error.startswith(ENGINE_DEADLINE_MARKER):
            with self._lock:
                if self._reason is None:
                    self._reason = (
                        f"the engine's own rerank deadline fired after {self._admitted} rerank request(s)"
                    )
                    _log.warning("search_rerank_budget_spent", cause="engine_deadline", admitted=self._admitted)

    def skipped_meta(self) -> dict[str, Any]:
        """The degrade state of a call that was not sent for rerank, in the shape ``rerank_meta_out`` has."""
        return {
            "degraded": True,
            "error": self._text(),
            "model": None,
            "retry_after_seconds": None,
            "rerank_budget_spent": True,
        }

    def _text(self) -> str:
        """The one degrade text every collection of a search with a spent budget reports, scored or not."""
        return f"{self._reason or 'the rerank budget ran out'}, so the page is in vector order; {REMEDY}"

    def stamp(self, meta: dict[str, Any]) -> None:
        """Mark a call's degrade state as part of a search whose budget was spent.

        A call that was scored before the budget ran out still sits in a page whose other rows were not, so its
        scores are not comparable with theirs: it is a degrade too, which makes every consumer (``nx search``,
        the MCP ``search`` tool, the enrichment cut) order the whole page by the unscored order. Every such call
        reports the budget's text, so the CLI shows one reason; a call that degraded for another reason keeps it. Does nothing unless a request was actually refused: a search whose
        requests all ran reports what the engine said, as it always did."""
        if self._skipped == 0:
            return
        error = meta.get("error")
        if not meta.get("degraded") or (isinstance(error, str) and error.startswith(ENGINE_DEADLINE_MARKER)):
            # scored in time, or cut by the engine's own deadline (which is the reason the budget gives):
            # the page is in vector order either way, and every collection says it in the same words
            meta.update(self.skipped_meta())
        meta["rerank_budget_spent"] = True


#: The budget of the search whose request this thread is sending, read by the HTTP layer's resend ladder.
_BOUND: contextvars.ContextVar[RerankBudget | None] = contextvars.ContextVar("nexus_rerank_budget", default=None)


def current() -> RerankBudget | None:
    """The budget bound to this thread's current client call, or ``None``."""
    return _BOUND.get()


@contextlib.contextmanager
def bound(budget: RerankBudget) -> Iterator[None]:
    """Bind *budget* to the calling thread for the length of one client call. A pool worker is a new
    context, so the search binds it in the worker, around the call."""
    token = _BOUND.set(budget)
    try:
        yield
    finally:
        _BOUND.reset(token)
