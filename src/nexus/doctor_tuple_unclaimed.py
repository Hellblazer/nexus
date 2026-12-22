# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``tuples.oldest_unclaimed`` doctor row (RDR-205 row 1, nexus-em75s.10), moved out of ``nexus.health`` at the file-size
cap. ``nexus.health`` imports :func:`_check_tuple_unclaimed_age` back and registers it; the helpers the other tuple rows
share (``_fmt_age``, ``_parse_tuple_timestamp`` and the rest) stay in ``nexus.health`` and are read from there on each call,
so a patch on ``nexus.health`` still reaches this row.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from nexus.health import HealthResult

_log = structlog.get_logger(__name__)

_TUPLE_UNCLAIMED_LABEL = "tuples.oldest_unclaimed"

#: A mailbox subspace of one identity: ``mailbox/i<digits>``. Anything else under ``mailbox/`` (an alias, a name) is not
#: looked up.
_MAILBOX_IDENTITY_RE = re.compile(r"^mailbox/(i\d+)$")

#: The identity states whose mail no consumer is stuck on. ``live`` is not one: a live recipient that does not drain is a
#: stuck consumer. Any state outside this set and ``live`` is not guessed at.
_NO_LIVE_SESSION_STATES: frozenset[str] = frozenset({"ended", "lapsed", "unheld"})

#: What the lookup answers for an identity the engine has no row for (the engine's 404 ``unknown_identity``).
_UNKNOWN_IDENTITY = "unknown"


class _RecipientLookup:
    """The state of a mailbox's recipient identity, from one ``IdentityClient`` built on first use and closed on exit.

    :meth:`state` answers ``None`` whenever it cannot name a state it knows: the caller then keeps the row a failure, as it
    would without this lookup.
    """

    def __init__(self) -> None:
        self._client: Any = None
        self._failed = False

    def __enter__(self) -> "_RecipientLookup":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception as exc:  # noqa: BLE001 — best-effort: a close failure must not crash `nx doctor`
                _log.debug("doctor_tuple_unclaimed_age_identity_close_failed", error=str(exc))

    def state(self, identity: str) -> str | None:
        """``live``, a state in :data:`_NO_LIVE_SESSION_STATES`, ``unknown`` (the engine's 404 ``unknown_identity``), or
        ``None`` for anything else. A failure that is not an answer about this identity (no client, transport, a 5xx, a
        404 that is not ``unknown_identity``) also ends every later lookup of the run."""
        from nexus.identity.bind_client import IdentityApiError, IdentityClient  # noqa: PLC0415 — deferred: CLI startup cost

        if self._failed:
            return None
        try:
            if self._client is None:
                self._client = IdentityClient.from_config()
            state = self._client.show(identity).get("state")
        except IdentityApiError as exc:
            if exc.status == 404 and exc.code == "unknown_identity":
                return _UNKNOWN_IDENTITY
            self._fail(identity, exc)
            return None
        except Exception as exc:  # noqa: BLE001 — best-effort: no lookup means no guess, and the row stays a failure
            self._fail(identity, exc)
            return None
        if isinstance(state, str) and (state == "live" or state in _NO_LIVE_SESSION_STATES):
            return state
        _log.debug("doctor_tuple_unclaimed_age_identity_state_unrecognised", identity=identity, state=repr(state))
        return None

    def _fail(self, identity: str, exc: Exception) -> None:
        _log.debug("doctor_tuple_unclaimed_age_identity_lookup_failed", identity=identity, error=str(exc))
        self._failed = True


def _check_tuple_unclaimed_age() -> list[HealthResult]:
    """RDR-205 doctor row 1 (nexus-em75s.10): the oldest UNCLAIMED tuple's
    age, per subspace, over CLAIMABLE rows only (live, unclaimed, not
    dead-lettered) — reads exclusively through
    ``nexus.db.t2.http_tuple_store.HttpTupleStore`` (``subspace_list`` +
    ``rd``), never a second HTTP client.

    ``rd`` returns dead-lettered and claimed rows too (dead-lettering is a
    claim state, not an exclusion, RDR-205 §Contradiction Check) — the
    ``claim_state is None`` filter below is what actually narrows to
    "claimable". Reads at most ``QUOTAS.MAX_QUERY_RESULTS`` rows per
    subspace (a single page); a subspace with more live rows than that
    whose oldest unclaimed tuple falls outside the first page is a known,
    documented limitation of a census check, not a silent miss (nothing
    here claims exhaustive coverage past one page).

    RDR-235 gate S4 and nexus-p909o: the ``aspects`` queue template is a bulk
    backlog by design (about 136 documents an hour per worker), and a retry-
    delayed task counts as available, so the flat threshold on the oldest
    unclaimed row could not tell a busy healthy consumer from a stuck one. An
    engine that renders the census's ``oldest_claimable_created_at`` (the
    oldest live unclaimed row whose ``available_at`` is null or reached) lets
    this row measure aspects against that instead: a task waiting out a retry
    is not stuck. Older than the threshold is red only when no claim is in
    flight (``claimed`` minus ``lapsed`` is 0), because a draining backlog has
    claims; with claims in flight it is a warning. An engine without the field
    keeps the skip (``_check_tuple_queue_depth`` still covers aspects).

    Two review fixes (nexus-em75s.12): a subspace whose resolved template
    has ``take.enabled: false`` (e.g. ``board/<topic>`` — read-only
    by design, rows are never claimed) is skipped outright, since
    "oldest unclaimed" carries no signal there; and a subspace whose
    census ``oldest_created_at`` (spans ALL rows, not just unclaimed) is
    already younger than the staleness threshold skips the per-subspace
    ``rd(n=300)`` fetch, since nothing in it could possibly be stale.

    Mail to an identity with no live session (8.8.0 shakedown class 4a): a stale ``mailbox/i<digits>`` subspace whose
    recipient identity is ``ended``, ``lapsed``, ``unheld`` or unknown to the engine is a warning, not a failure, because
    no consumer is stuck: a lapsed or unheld identity drains it only if it binds again, and so does an ended seat; a new
    session does not bind an ended ephemeral identity, only its own process restarting in place does, so its mail is
    read only then. (An engine with the nexus-7zu1h check refuses new mail to an identity it has no record of; an older
    engine accepts it, and a row already there stays a warning.) A
    ``live`` recipient that does not drain stays a failure, and so does any subspace whose recipient could not be looked
    up (the row does not guess; its entry says "recipient state unavailable", and one failed lookup ends the lookups of the run). Only a closed set of states warns, and only the engine's 404 ``unknown_identity`` counts as unknown. Precedence: stale failure, then no-live-recipient warning, then draining warning; one
    warning row lists both warning kinds.
    """
    # The helpers the other tuple rows share live in nexus.health; read them per call so a patch there still reaches this row.
    from nexus.health import (  # noqa: PLC0415 — health imports this module
        _TUPLE_ROUTE_FIRST_ENGINE_VERSION,
        _TUPLE_STALE_UNCLAIMED_AGE_S,
        HealthResult,
        _fmt_age,
        _is_aspects_template,
        _parse_tuple_timestamp,
        _resolve_tuple_template,
        _template_take_enabled,
        _tuple_route_predates_floor,
    )

    label = _TUPLE_UNCLAIMED_LABEL
    route_predates_floor = _tuple_route_predates_floor()

    import httpx  # noqa: PLC0415 — deferred to keep CLI startup fast

    try:
        from nexus.db.t2.http_tuple_store import CensusTimeoutError, HttpTupleStore  # noqa: PLC0415 — deferred: CLI startup cost
        store = HttpTupleStore()
    except Exception as exc:  # noqa: BLE001 — best-effort: engine/config unreachable, must not crash `nx doctor`
        _log.debug("doctor_tuple_unclaimed_age_connect_failed", error=str(exc))
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"engine unreachable ({type(exc).__name__}: {exc})",
        )]

    try:
        subspaces = store.subspace_list()
    except CensusTimeoutError as exc:
        # Critique finding 10 (nexus-xapt8 fix round): this row's own
        # unpaged subspace_list() call is exactly the one caller that
        # cannot opt into paging (it needs every claimable subspace), so
        # it is the most exposed to subspaceListPage's own request-path
        # statement_timeout as a tenant's row count grows. Deliberately a
        # SEPARATE branch from the generic except-Exception fallthrough
        # below: the engine is fully reachable and healthy here -- ONE
        # statement ran past its own budget -- so "engine unreachable"
        # would misdirect whoever reads this row toward the wrong fix.
        _log.debug("doctor_tuple_unclaimed_age_census_timeout", error=str(exc))
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=(
                f"census query exceeded its statement_timeout budget "
                f"(NX_TUPLE_SUBSPACE_LIST_TIMEOUT_SECONDS): {exc}. The engine "
                "is reachable and healthy -- this tenant's subspace count has "
                "grown past what an unpaged scan can complete within budget. "
                "Raise NX_TUPLE_SUBSPACE_LIST_TIMEOUT_SECONDS, or investigate "
                "why this tenant carries so many subspaces."
            ),
        )]
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            if route_predates_floor:
                return [HealthResult(
                    label=label, ok=True,
                    detail=(
                        "informational — this engine predates GET "
                        "/v1/tuples/subspace_list "
                        f"(REQUIRED_ENGINE_VERSION pins a floor at or below "
                        f"{_TUPLE_ROUTE_FIRST_ENGINE_VERSION}, before the "
                        "route shipped on any released engine-service tag). "
                        "This is EXPECTED, not a defect."
                    ),
                )]
            return [HealthResult(
                label=label, ok=False, warn=True,
                detail=(
                    "UNKNOWN — the engine floor should carry GET "
                    "/v1/tuples/subspace_list but the route 404s. "
                    "Investigate the engine install; this is no longer the "
                    "expected pre-route-floor gap."
                ),
            )]
        _log.debug("doctor_tuple_unclaimed_age_list_failed", error=str(exc))
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"engine unreachable ({type(exc).__name__}: {exc})",
        )]
    except Exception as exc:  # noqa: BLE001 — best-effort: failure logged, must not crash `nx doctor`
        _log.debug("doctor_tuple_unclaimed_age_list_failed", error=str(exc))
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"engine unreachable ({type(exc).__name__}: {exc})",
        )]

    if not subspaces:
        return [HealthResult(label=label, ok=True, detail="no subspaces")]

    try:
        templates = store.registry().get("templates") or []
    except Exception as exc:  # noqa: BLE001 — best-effort: a registry fetch failure must not crash `nx doctor`
        # nexus-em75s.42 review fix: a registry() exception is a
        # transient registry blip, not evidence about any subspace.
        # Falling through with templates=[] used to default EVERY
        # subspace to "checked" (_template_take_enabled's own
        # unmatched-defaults-True rule) -- including a take.enabled:false
        # read-only subspace like board/<topic>, whose rows are
        # never claimed by design and would misreport as a stale-
        # unclaimed HARD finding purely because the registry blipped.
        # Report a soft warning for this run instead of guessing.
        _log.debug("doctor_tuple_unclaimed_age_registry_failed", error=str(exc))
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=(
                f"templates could not be resolved ({type(exc).__name__}: "
                f"{exc}); skipping the unclaimed-age check for this run"
            ),
        )]

    stale: list[str] = []
    no_live_recipient: list[str] = []
    draining: list[str] = []
    reported: list[str] = []
    with _RecipientLookup() as recipients:
        for census in subspaces:
            if census.available <= 0:
                continue
            if not _template_take_enabled(templates, census.subspace):
                # Read-only template (take.enabled: false, e.g. board/<topic>):
                # rows are never claimed by design, so "oldest unclaimed" carries
                # no signal here (nexus-em75s.12 review fix).
                continue
            template = _resolve_tuple_template(templates, census.subspace)
            if template is not None and template.get("lock"):
                # nexus-sis0m.2: a lock template's available token IS the idle
                # lock; its age is how long nobody has held it, not stuck work
                # (shakeout 7.64.1 Surface E F7 flagged lock/ci-develop-push).
                continue
            if _is_aspects_template(template):
                # RDR-235 gate S4. The aspects queue is a bulk backlog by design: one
                # worker drains about 136 documents an hour, so a routine
                # 1,000-document index leaves the oldest unclaimed task older than
                # this flat threshold for hours while the consumer is healthy and
                # busy, and a backoff-delayed task counts as available. Without the
                # census's claimable age (an engine that predates it) the queue-depth
                # row is the only aspects signal, so skip here.
                if not getattr(census, "claimable_known", False):
                    continue
                # nexus-p909o: age is the oldest task a worker could claim NOW; a
                # delayed-only backlog has none and is not stuck.
                claimable_dt = _parse_tuple_timestamp(census.oldest_claimable_created_at)
                delayed = getattr(census, "delayed", 0)
                if claimable_dt is None:
                    reported.append(f"{census.subspace}=none claimable (delayed={delayed})")
                    continue
                age_s = (datetime.now(UTC) - claimable_dt).total_seconds()
                reported.append(f"{census.subspace}={_fmt_age(age_s)}")
                if age_s > _TUPLE_STALE_UNCLAIMED_AGE_S:
                    # A lapsed claim is a dead worker's leftover (reclaimed lazily by
                    # the next claim attempt), not activity.
                    live_claims = census.claimed - getattr(census, "lapsed", 0)
                    if live_claims > 0:
                        draining.append(
                            f"{census.subspace} ({_fmt_age(age_s)} old, {live_claims} claim(s) in flight)"
                        )
                    else:
                        stale.append(f"{census.subspace} ({_fmt_age(age_s)} old, no claim in flight)")
                continue
            census_oldest_dt = _parse_tuple_timestamp(census.oldest_created_at)
            if census_oldest_dt is not None:
                census_age_s = (datetime.now(UTC) - census_oldest_dt).total_seconds()
                if census_age_s < _TUPLE_STALE_UNCLAIMED_AGE_S:
                    # oldest_created_at spans ALL rows in the subspace (live,
                    # claimed, dead, consumed) -- if even that overall oldest
                    # row is younger than the staleness threshold, no row here,
                    # unclaimed included, can possibly be older. Skip the
                    # per-subspace rd(n=300) fetch entirely (nexus-em75s.12
                    # review fix).
                    #
                    # nexus-em75s.42 review fix: census_age_s is an UPPER
                    # BOUND (the age of the overall-oldest row, any claim
                    # state), not a verified oldest-UNCLAIMED age -- report
                    # it with "<" ("every row here, unclaimed included, is
                    # younger than this"), never "=", so this row's detail
                    # never reads as a measured oldest-unclaimed age it did
                    # not actually compute. "=" is reserved for the verified
                    # per-row rd() path below.
                    reported.append(f"{census.subspace}<{_fmt_age(census_age_s)}")
                    continue
            try:
                rows = store.rd(census.subspace, None, n=300)
            except Exception as exc:  # noqa: BLE001 — best-effort per-subspace; one bad subspace must not sink the whole row
                _log.debug(
                    "doctor_tuple_unclaimed_age_rd_failed",
                    subspace=census.subspace, error=str(exc),
                )
                continue
            unclaimed = [r for r in rows if r.claim_state is None]
            if not unclaimed:
                continue
            ages = [
                (r, _parse_tuple_timestamp(r.created_at))
                for r in unclaimed
            ]
            dated = [(r, dt) for r, dt in ages if dt is not None]
            if not dated:
                continue
            oldest_row, oldest_dt = min(dated, key=lambda pair: pair[1])
            age_s = (datetime.now(UTC) - oldest_dt).total_seconds()
            reported.append(f"{census.subspace}={_fmt_age(age_s)}")
            if age_s > _TUPLE_STALE_UNCLAIMED_AGE_S:
                mailbox = _MAILBOX_IDENTITY_RE.match(census.subspace)
                recipient_state = recipients.state(mailbox.group(1)) if mailbox else None
                if recipient_state is not None and recipient_state != "live":
                    no_live_recipient.append(f"{census.subspace} ({recipient_state}, oldest mail {_fmt_age(age_s)})")
                else:
                    stale.append(
                        f"{census.subspace} ({_fmt_age(age_s)} old, id={oldest_row.id[:12]}"
                        + (", recipient state unavailable" if mailbox and recipient_state is None else "")
                        + ")"
                    )

    no_live_detail = (
        f"{len(no_live_recipient)} mailbox subspace(s) with mail older than "
        f"{_fmt_age(_TUPLE_STALE_UNCLAIMED_AGE_S)} waiting for a recipient with no live session: "
        + "; ".join(no_live_recipient)
    )
    no_live_fix = (
        "Mail waits until its expiry (at most seven days from the send), then the sweep deletes it; there is nothing to "
        "clear by hand. A lapsed or unheld identity, and an ended seat, drains it if it binds again; an ended ephemeral "
        "identity is bound again only by its own process restarting in place, so resend anything that mattered to a live "
        "identity. Read it with: nx tuple rd <subspace>"
    )
    draining_detail = (
        f"{len(draining)} queue(s) draining a backlog older than "
        f"{_fmt_age(_TUPLE_STALE_UNCLAIMED_AGE_S)}, with claims in flight: "
        + "; ".join(draining)
    )
    draining_fix = (
        "A worker is claiming, so this is a slow drain, not a stall; "
        "watch it with: nx tuple stats <subspace>"
    )
    if stale:
        return [HealthResult(
            label=label, ok=False,
            detail=(
                f"{len(stale)} subspace(s) with an unclaimed tuple older "
                f"than {_fmt_age(_TUPLE_STALE_UNCLAIMED_AGE_S)}: "
                + "; ".join(stale)
                + (
                    "; also waiting for a recipient with no live session: " + "; ".join(no_live_recipient)
                    if no_live_recipient else ""
                )
                + (
                    "; also draining past the threshold: " + "; ".join(draining)
                    if draining else ""
                )
            ),
            fix_suggestions=[
                "Check for a stuck or absent consumer on the named "
                "subspace(s): nx tuple rd <subspace>",
                *([no_live_fix] if no_live_recipient else []),
            ],
        )]
    if no_live_recipient or draining:
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail="; ".join(
                part for part in (
                    no_live_detail if no_live_recipient else "",
                    draining_detail if draining else "",
                ) if part
            ),
            fix_suggestions=[
                *([no_live_fix] if no_live_recipient else []),
                *([draining_fix] if draining else []),
            ],
        )]
    return [HealthResult(label=label, ok=True, detail="; ".join(reported) or "none")]
