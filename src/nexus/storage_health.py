# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx doctor``'s storage rows (nexus-6np86): disk headroom, read from the engine's own ``GET /v1/admin/storage``.

Three rows, so the figure that matters is never buried in a sentence about another:

* ``Storage: databases``: the size of every database the engine's role may connect to, with the current one and the
  largest relation named. Information; never a warning.
* ``Storage: WAL``: the size of the WAL directory. Information. ``not available: <reason>`` when the engine's database
  role cannot read it (``pg_monitor``), which is not a warning either.
* ``Storage: free space``: usable bytes on the filesystem of the database's data directory, exact, where the engine runs
  on the database host. **Warns when usable space is under 10% of the filesystem or under 5 GiB** (:data:`LOW_FRACTION`,
  :data:`LOW_BYTES`): the 5 GiB floor is the size of the largest temporary peak this engine has seen (an index rebuild's
  ~2.8 GB of index plus ~1.5 GB of WAL), so a box under it cannot take the next one. Where the engine is not on the
  database host the figure is ``not available: <reason>`` and never a warning: nothing here is estimated.

One row, ``Storage``, replaces the three when the route cannot be read, and it never warns on that: the engine predates the
route (404: "not available on this engine"), the credential is refused (401, 403: the route needs the operator (root)
token), or the engine cannot be reached. A body that is present and cannot be read warns, as the other engine rows do: a
clean row for a figure that was not read would be worse than a yellow one.

Kept out of :mod:`nexus.health` (a file over its size cap), like :mod:`nexus.recall_canary_health`. Unlike the rows that
read ``GET /v1/status``, this one calls an authenticated route itself, with the credential the CLI already holds.
"""
from __future__ import annotations

from collections.abc import Callable

import structlog

from nexus.health import HealthResult

_log = structlog.get_logger(__name__)

LABEL = "Storage"
LABEL_DATABASES = "Storage: databases"
LABEL_WAL = "Storage: WAL"
LABEL_FREE = "Storage: free space"

ADMIN_ROUTE = "GET /v1/admin/storage"

#: The free-space warning: usable bytes under this fraction of the filesystem, or under this many bytes.
LOW_FRACTION = 0.10
LOW_BYTES = 5 * 1024**3

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB")


def _human(n: int) -> str:
    value = float(n)
    for unit in _UNITS:
        if value < 1024 or unit == _UNITS[-1]:
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return str(n)


def _bytes(value: object) -> int | None:
    """A byte count, or None when it is not a non-negative int (a bool is not a count)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _fetch() -> dict | None:
    """The route's body via the CLI's own token-admin client; ``None`` for an engine without the route."""
    from nexus.db.t2.http_token_store import HttpTokenStore  # noqa: PLC0415 — deferred: only the doctor sweep reads it

    with HttpTokenStore() as store:
        return store.admin_storage()


def check_storage(fetch: Callable[[], dict | None] | None = None) -> list[HealthResult]:
    """The storage rows; see the module docstring. *fetch* returns the route's body (``None``: the route is a 404) or
    raises; left unset, it is :func:`_fetch`."""
    import httpx  # noqa: PLC0415 — branch-local, avoids module-load cost

    def _one(detail: str, *, warn: bool = False, fix: list[str] | None = None) -> list[HealthResult]:
        return [HealthResult(label=LABEL, ok=not warn, warn=warn, detail=detail, fix_suggestions=fix or [])]

    from nexus.db.t2.http_token_store import TokenAdminAuthError  # noqa: PLC0415 — deferred, as _fetch

    try:
        body = (fetch or _fetch)()
    except TokenAdminAuthError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", "401/403")
        return _one(f"not available with this credential: {ADMIN_ROUTE} answered {status}; it needs the operator (root) "
                    "token (`nx config set service_token <root token>` or NX_SERVICE_TOKEN)")
    except (httpx.HTTPError, OSError, ValueError, RuntimeError) as exc:
        return _one(f"not applicable: the engine's storage view could not be read ({type(exc).__name__})")
    except Exception as exc:  # noqa: BLE001 — best-effort: must not crash `nx doctor`
        _log.debug("doctor_storage_probe_failed", error=str(exc))
        return _one(f"not applicable: the engine's storage view could not be read ({type(exc).__name__})")
    if body is None:
        return _one(f"not available on this engine ({ADMIN_ROUTE} answered 404: it predates the storage view)")

    def _unreadable(what: str) -> list[HealthResult]:
        return _one(f"the engine's storage view could not be read ({what}; got {repr(body)[:80]})", warn=True,
                    fix=[f"The engine answered {ADMIN_ROUTE} with a body this client does not understand: check that "
                         "the client and engine versions match (`nx doctor` reports both)"])

    databases = body.get("databases")
    wal = body.get("wal")
    free = body.get("free_space")
    if not isinstance(databases, list) or not isinstance(wal, dict) or not isinstance(free, dict):
        return _unreadable("databases, wal or free_space is missing or the wrong shape")
    sizes = [_bytes(d.get("size_bytes")) if isinstance(d, dict) else None for d in databases]
    if any(s is None for s in sizes):
        return _unreadable("a database size is not a byte count")

    return [_databases_row(databases, sizes, body.get("relations")), _wal_row(wal), _free_row(free)]


def _databases_row(databases: list, sizes: list, relations: object) -> HealthResult:
    total = sum(sizes)
    current = next((d for d in databases if d.get("current") is True), None)
    parts = [f"{len(databases)} database{'s' if len(databases) != 1 else ''}, {_human(total)} in all"]
    if current is not None:
        parts.append(f"this engine's {current.get('name', '?')!s}: {_human(_bytes(current.get('size_bytes')) or 0)}")
    top = None
    if isinstance(relations, dict) and relations.get("available") is True and isinstance(relations.get("rows"), list):
        top = next((r for r in relations["rows"] if isinstance(r, dict) and _bytes(r.get("total_bytes")) is not None), None)
    if top is not None:
        parts.append(f"largest relation {top.get('schema', '?')}.{top.get('name', '?')} {_human(top['total_bytes'])} "
                     f"({_human(_bytes(top.get('index_bytes')) or 0)} of it indexes)")
    elif isinstance(relations, dict) and relations.get("available") is False:
        parts.append(f"relation sizes not available: {relations.get('reason', 'no reason given')}")
    return HealthResult(label=LABEL_DATABASES, ok=True, detail="; ".join(parts))


def _wal_row(wal: dict) -> HealthResult:
    if wal.get("available") is True:
        size, segments = _bytes(wal.get("bytes")), _bytes(wal.get("segments"))
        if size is None:
            return HealthResult(label=LABEL_WAL, ok=False, warn=True,
                                detail=f"the WAL size is not a byte count (got {repr(wal.get('bytes'))[:40]})")
        count = f" in {segments} segment{'s' if segments != 1 else ''}" if segments is not None else ""
        return HealthResult(label=LABEL_WAL, ok=True, detail=f"{_human(size)}{count}")
    return HealthResult(label=LABEL_WAL, ok=True, detail=f"not available: {wal.get('reason', 'no reason given')}")


def _free_row(free: dict) -> HealthResult:
    if free.get("available") is not True:
        return HealthResult(label=LABEL_FREE, ok=True, detail=f"not available: {free.get('reason', 'no reason given')}")
    total, usable = _bytes(free.get("total_bytes")), _bytes(free.get("usable_bytes"))
    if total is None or usable is None or total == 0:
        return HealthResult(label=LABEL_FREE, ok=False, warn=True,
                            detail=f"the free-space figures are not byte counts (got {repr(free)[:80]})")
    fraction = usable / total
    where = f" on {free.get('path')}" if free.get("path") else ""
    figure = f"{_human(usable)} usable of {_human(total)} ({fraction:.1%} free){where}"
    if usable < LOW_BYTES or fraction < LOW_FRACTION:
        return HealthResult(
            label=LABEL_FREE, ok=False, warn=True,
            detail=(f"{figure}: under {LOW_FRACTION:.0%} of the filesystem or {_human(LOW_BYTES)} (the room an index "
                    "rebuild's temporary peak, about 4.3 GB at its largest so far, needs)"),
            fix_suggestions=[
                "Free or add disk before the next index build, reindex or bulk import: the database stops taking writes "
                "when the volume is full, and recovery from a full volume is slower than growing it early",
                "`nx doctor` shows what holds the space: the databases and WAL rows above, and the largest relations "
                f"from {ADMIN_ROUTE} (relations.rows)",
            ],
        )
    return HealthResult(label=LABEL_FREE, ok=True, detail=figure)
