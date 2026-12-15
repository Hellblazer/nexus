# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx doctor``'s "Recall canary" row (nexus-4lnn1.1.10, RDR-230 Technical Design 7 and Day 2 Operations).

The engine reports its recall canary as counts under ``per_collection_indexes.this_engine.maintenance.canary`` in
``GET /v1/status`` (``green``, ``red``, ``unmeasured``, ``last_run_at``): this engine's own history, kept after it
becomes a standby, and zeros for an engine that has never held the builder lock. The route is unauthenticated, so no
``pci_`` index is named (Sam, 2026-11-06, ask ``pci-names-on-status``, option b); the per-index list is ``canary_indexes``
on the operator-only ``GET /v1/admin/chunks-leaves``. This row names that route, and calls it only to describe a held index
(below), best-effort.

* warn, held (nexus-enew7 step 3; Sam, 2026-12-12: "show it as its own state"): ``held`` > 0. The engine counts the
  indexes whose anchor holds ``red_unfixed`` (a remedy ran and could not lift them) as ``held``, a subset of ``red``: the
  0.99 red line is unchanged and an older client that reads only ``red`` still sees them. The row says so in its own words,
  and reads each held index's recall, remedy and held-at from ``canary_indexes`` on the operator route when the CLI's
  token can; otherwise it says where to read them. An engine that does not report ``held`` reads as before.
* warn: ``red`` > 0, with the count, the other counts and where the names are.
* pass: no red; the counts are shown (``unmeasured`` is information, not a warning).
* not applicable (ok, no warning): the engine cannot be reached, or does not report ``per_collection_indexes``,
  ``this_engine``, ``maintenance`` or ``canary`` (an older engine, or one still starting).
* warn "could not read": a key that is present and cannot be read (not an object, or a count that is not a non-negative
  int). The row never reads such a value as 0, which would be a clean row it did not check.

Kept out of :mod:`nexus.health` (a file over its size cap), like :mod:`nexus.data_moves_health`. The status body is
fetched by the caller, as for the other engine-status rows.
"""
from __future__ import annotations

from typing import Any

import structlog

from nexus.health import _ENGINE_STATUS_UNSET, HealthResult

_log = structlog.get_logger(__name__)

LABEL = "Recall canary"

#: The authenticated route whose ``canary_indexes`` names each index the status counts.
ADMIN_ROUTE = "GET /v1/admin/chunks-leaves"

#: The operator-route read of a held index is a nicety on a default `nx doctor`: it gets a short timeout, not the client's 30 s.
ADMIN_READ_TIMEOUT_SECONDS = 5.0

_RDR = "https://github.com/Hellblazer/nexus/blob/main/docs/rdr/rdr-230-event-keyed-reindex-and-recall-canary.md (Day 2 Operations)"


def _count(value: object) -> int | None:
    """A canary count, or None when it is not a non-negative int (a bool is not a count)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _fetch_canary_indexes() -> tuple[list | None, str]:
    """The ``canary_indexes`` list of the operator route and why it is missing when it is: ``(entries, "")`` or
    ``(None, reason)``. Never raises: the row is built from the status counts whether or not this read works."""
    try:
        from nexus.db.t2.http_token_store import HttpTokenStore, TokenAdminAuthError  # noqa: PLC0415 — deferred: only a held canary reads it
    except Exception as exc:  # noqa: BLE001 — best-effort: must not crash `nx doctor`
        return None, f"the operator route could not be read ({type(exc).__name__})"
    try:
        with HttpTokenStore(timeout=ADMIN_READ_TIMEOUT_SECONDS) as store:
            body = store.chunks_leaves()
    except TokenAdminAuthError as exc:
        return None, (f"{ADMIN_ROUTE} answered {exc.response.status_code}: it needs the operator (root) token "
                      "(`nx config set service_token <root token>` or NX_SERVICE_TOKEN)")
    except Exception as exc:  # noqa: BLE001 — best-effort: must not crash `nx doctor`
        _log.debug("doctor_recall_canary_admin_read_failed", error=str(exc))
        return None, f"{ADMIN_ROUTE} could not be read ({type(exc).__name__})"
    if body is None:
        return None, f"{ADMIN_ROUTE} answered 404: this engine predates the route"
    entries = body.get("canary_indexes") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        return None, f"{ADMIN_ROUTE} carries no canary_indexes list"
    return entries, ""


def _held_entries(entries: object) -> list[tuple[dict, dict]]:
    """``(entry, red_unfixed)`` for each held index in the operator route's ``canary_indexes``; entries this client cannot
    read are skipped. Never raises."""
    if not isinstance(entries, list):
        return []
    held: list[tuple[dict, dict]] = []
    for e in entries:
        ru = e.get("red_unfixed") if isinstance(e, dict) else None
        if isinstance(ru, dict) and ru.get("held") is True:
            held.append((e, ru))
    return held


def _held_lines(held: list[tuple[dict, dict]]) -> list[str]:
    """One line per held index: when it was held, the remedy that ran and the canary's mean recall at the hold (for a hold
    written before the engine recorded it, the entry's current mean recall instead)."""
    lines: list[str] = []
    for e, ru in held:
        recall = ru.get("recall")
        if isinstance(recall, (int, float)) and not isinstance(recall, bool):
            recall_text = f"recall {recall:.4f}"
        else:
            now = e.get("mean_recall")
            recall_text = "recall at hold not recorded" + (
                f"; now {now:.3f}" if isinstance(now, (int, float)) and not isinstance(now, bool) else "")
        reason = ru.get("reason")
        remedy = ru.get("remedy", "?")
        lines.append(f"{e.get('index', '?')}: held at {ru.get('at', '?')} after the {remedy} remedy, {recall_text}"
                     + (f" ({reason})" if isinstance(reason, str) and reason else ""))
    return lines


#: What lifts any hold (PciReindexPolicy.redUnfixedHolds): a green run clears it, a rebuild or 10% growth of the collection ends it.
_LIFTS_ANY_HOLD = "a green canary run, a rebuild of the index or 10% growth of the collection"
#: PciRedRemedy.ROLLED_BACK: the planner does not use the remedy's index at this size, so a new red query changes nothing.
_ROLLED_BACK = "rebuild_unused_rolled_back"
#: PciReindexPolicy.redUnfixedHolds: such a hold names the pair the planner skipped; when the remedy would now try another pair
#: (an engine cut moved it) the hold is stale and the index is retried once, at the next red-canary pass after the 24 hour floor.
_STALE_PAIR = "a hold naming a pair other than the one the remedy would now try is retried once"


def _lift_text(held: list[tuple[dict, dict]], shown_all: bool) -> str:
    """When the red-canary REINDEX stops skipping a held index, per hold. A red query the hold does not list also lifts a
    hold, except one recorded under the reason rebuild_unused_rolled_back. With no reasons to read (the admin read failed, or
    it did not list every held index) the text says "most holds" and names the exception instead of claiming one set."""
    head = "The red-canary REINDEX skips a held index until "
    tail = ". The 0.99 red line is unchanged"
    generic = (f"{head}{_LIFTS_ANY_HOLD} lifts the hold (most holds also lift on a red query the hold does not list; "
               f"one whose reason is {_ROLLED_BACK} does not, but {_STALE_PAIR}){tail}")
    if not held or not shown_all:
        return generic
    rolled = [str(e.get("index", "?")) for e, ru in held
              if isinstance(ru.get("reason"), str) and ru["reason"].startswith(_ROLLED_BACK)]
    if not rolled:
        return f"{head}{_LIFTS_ANY_HOLD} or a red query the hold does not list lifts the hold{tail}"
    if len(rolled) == len(held):
        return (f"{head}{_LIFTS_ANY_HOLD} lifts the hold: a new red query does not lift a {_ROLLED_BACK} hold, "
                f"because the planner does not use the rebuilt index at this size; {_STALE_PAIR}{tail}")
    return (f"{head}{_LIFTS_ANY_HOLD} lifts the hold; a red query the hold does not list also lifts it, except for the "
            f"{_ROLLED_BACK} holds ({', '.join(rolled)}), which a new red query does not lift ({_STALE_PAIR}){tail}")


def _held_row(held: int, red: int, counts: str, when: str, standby: str) -> list[HealthResult]:
    """The row for ``held`` > 0: its own state, not a plain red. The figures come from the operator route when it can be read."""
    try:
        entries, why = _fetch_canary_indexes()
    except Exception as exc:  # noqa: BLE001 — best-effort: must not crash `nx doctor`
        _log.debug("doctor_recall_canary_admin_read_failed", error=str(exc))
        entries, why = None, f"{ADMIN_ROUTE} could not be read ({type(exc).__name__})"
    held_entries = _held_entries(entries)
    lines = _held_lines(held_entries)
    others = f"; {red - held} other {'index reads' if red - held == 1 else 'indexes read'} red" if red > held else ""
    plural = held != 1
    detail = (f"this engine's recall canary holds {held} per-collection {'indexes' if plural else 'index'} in a held-red "
              f"state: a remedy ran and could not lift {'them' if plural else 'it'} ({counts}; {when}){standby}{others}")
    if entries is not None and len(lines) < held:
        detail += f"; {len(lines)} of {held} held {'index' if held == 1 else 'indexes'} shown"
    if lines:
        detail += "; " + "; ".join(lines)
    fixes = [_lift_text(held_entries, len(lines) >= held)]
    if lines:
        fixes.append(f"Read from {ADMIN_ROUTE} (operator token): canary_indexes, red_unfixed")
    elif entries is not None:
        fixes.append(f"{ADMIN_ROUTE} was read, but the {held} held {'index' if held == 1 else 'indexes'} counted by /v1/status "
                     "were not in the listing (lifted since the status read)")
    else:
        why_text = f" ({why})" if why else ""
        fixes.append(f"{ADMIN_ROUTE} needs the operator (root) token (`nx config set service_token <root token>` or "
                     f"NX_SERVICE_TOKEN): its canary_indexes entry names each held index and its red_unfixed object gives "
                     f"the canary recall, the remedy that ran and when it was held{why_text}")
    fixes += ["The engine log has event=pci_red_unfixed_recorded and event=pci_red_after_reindex lines with the index, "
              "collection and tenant", _RDR]
    return [HealthResult(label=LABEL, ok=False, warn=True, detail=detail, fix_suggestions=fixes)]


def check_recall_canary(engine_status: object = _ENGINE_STATUS_UNSET) -> list[HealthResult]:
    """The recall canary row; see the module docstring. *engine_status* is the ``GET /v1/status`` body the doctor already
    fetched (``None`` when that failed); left unset, this fetches its own."""
    status: dict | None
    if engine_status is _ENGINE_STATUS_UNSET:
        try:
            from nexus.db.http_engine_status import fetch_engine_status  # noqa: PLC0415 — deferred to keep CLI startup fast

            status = fetch_engine_status()
        except Exception as exc:  # noqa: BLE001 — best-effort: must not crash `nx doctor`
            _log.debug("doctor_recall_canary_probe_failed", error=str(exc))
            status = None
    else:
        status = engine_status if isinstance(engine_status, dict) else None

    def _na(why: str) -> list[HealthResult]:
        return [HealthResult(label=LABEL, ok=True, detail=f"not applicable: {why}")]

    def _unreadable(what: str) -> list[HealthResult]:
        return [HealthResult(
            label=LABEL, ok=False, warn=True,
            detail=f"could not read the engine's recall canary: {what}",
            fix_suggestions=["The engine reports a canary object this client does not understand: check that the "
                             "client and engine versions match (`nx doctor` reports both)", _RDR],
        )]

    if status is None:
        return _na("the engine's status endpoint could not be read")
    pci = status.get("per_collection_indexes")
    if pci is None:
        return _na("this engine's status does not include the per-collection index object (an older engine, or one "
                   "that is still starting)")
    if not isinstance(pci, dict):
        return _unreadable(f"per_collection_indexes is not an object (got {repr(pci)[:60]})")
    this_engine = pci.get("this_engine")
    maintenance = this_engine.get("maintenance") if isinstance(this_engine, dict) else None
    if maintenance is None:
        return _na("this engine's status does not report its maintenance state (an older engine, or one that is "
                   "still starting)")
    if not isinstance(maintenance, dict):
        return _unreadable(f"maintenance is not an object (got {repr(maintenance)[:60]})")
    canary = maintenance.get("canary")
    if canary is None:
        return _na("this engine's status does not report a recall canary (an older engine)")
    if not isinstance(canary, dict):
        return _unreadable(f"maintenance.canary is not an object (got {repr(canary)[:60]})")

    red, green, unmeasured = _count(canary.get("red")), _count(canary.get("green")), _count(canary.get("unmeasured"))
    if red is None:
        return _unreadable(f"maintenance.canary.red is not a non-negative count (got {repr(canary.get('red'))[:40]})")
    last_run = canary.get("last_run_at")
    when = (f"last run {last_run}" if isinstance(last_run, str) and last_run
            else "no run yet" if last_run is None else "no run time reported")
    counts = f"{'?' if green is None else green} green, {red} red, {'?' if unmeasured is None else unmeasured} unmeasured"

    # RDR-230 Technical Design 7: the counts are this engine's own history and stay after it becomes a standby.
    standby = (" (this engine is a standby: the counts are from when it held the builder lock)"
               if isinstance(this_engine, dict) and this_engine.get("builder_state") == "standby" else "")
    held_raw: Any = canary.get("held")   # absent on an engine that predates nexus-enew7 step 3: read as before
    held = _count(held_raw) if held_raw is not None else None
    if held_raw is not None and held is None:
        return _unreadable(f"maintenance.canary.held is not a non-negative count (got {repr(held_raw)[:40]})")
    if held:
        return _held_row(held, red, counts, when, standby)
    if red > 0:
        return [HealthResult(
            label=LABEL, ok=False, warn=True,
            detail=(f"this engine's recall canary reads {red} per-collection "
                    f"{'index' if red == 1 else 'indexes'} red ({counts}; {when}){standby}; /v1/status carries "
                    f"counts only, so {ADMIN_ROUTE} (operator token) lists them under canary_indexes"),
            fix_suggestions=[
                f"{ADMIN_ROUTE} needs the operator (root) token (`nx config set service_token <root token>` or "
                "NX_SERVICE_TOKEN): its canary_indexes entry names each red index with its min_recall, trigger and "
                "red_after_reindex",
                "The engine log has event=pci_canary lines for each run, with the index, collection and tenant",
                _RDR,
            ],
        )]
    if green is None or unmeasured is None:
        bad = "green" if green is None else "unmeasured"
        return _unreadable(f"maintenance.canary.{bad} is not a non-negative count (got {repr(canary.get(bad))[:40]})")
    return [HealthResult(label=LABEL, ok=True, detail=f"{counts}; {when}{standby}")]
