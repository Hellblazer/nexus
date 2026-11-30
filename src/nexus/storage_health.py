# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx doctor``'s storage rows (nexus-6np86): disk headroom, read from the engine's own ``GET /v1/admin/storage``.

Three rows, so the figure that matters is never buried in a sentence about another:

* ``Storage: databases``: the size of every database the engine's role may connect to, with the current one and the
  largest relation named. Information; never a warning.
* ``Storage: WAL``: the size of the WAL directory. Information. ``not available: <reason>`` when the engine's database
  role cannot read it (``pg_monitor``), which is not a warning either.
* ``Storage: free space``: usable bytes on the filesystem of the database's data directory, exact, read only where the
  engine is told that directory (``NX_PG_DATA_DIR``, the disk preflight's contract). **Warns when usable space is under
  a floor computed from the same body**: twice the largest index of any listed relation plus the WAL directory's bytes
  (:data:`FLOOR_FACTOR`), and never under :data:`MIN_FLOOR_BYTES` (1 GiB). The shape is an index rebuild's temporary peak
  (the new index beside the old, plus the WAL it writes); Sam's ruling for RDR-229 P3.4 is 2x that peak (about 9 GB for
  the 4.3 GB it measured). It is an estimate from current sizes, not a measured peak: the largest index (the new one is
  built beside it) plus the WAL directory as it stands now, idle. It is a lower bound when a changeset builds many
  indexes at once (their builds add up) or writes more WAL than the directory holds now. Where the WAL size is not available the floor is twice the index bytes alone, and the row
  says so; where relation sizes are not available it is the minimum, and the row says so. When ``pg_wal`` is on another
  filesystem the engine reports that volume too; its floor is twice the WAL bytes, and the data volume's is twice the
  index bytes. Usable space above the filesystem's total is impossible and warns. Where the engine is not told the data
  directory the figure is ``not available: <reason>`` and never a warning: nothing here is estimated.

One row, ``Storage``, replaces the three when the route cannot be read, and it never warns on that: the engine predates the
route (404: "not available on this engine"), the credential is not accepted at all (401: the route needs the operator
(root) token), or the engine cannot be reached. A credential that is accepted and refused for this route (403: a tenant
token) gets no row in the default local sweep, because a tenant cannot act on it; under ``--verbose`` it gets the one row
saying the storage view needs the operator (root) token. A body that is present and cannot be read warns, as the other
engine rows do: a clean row for a figure that was not read would be worse than a yellow one.

When it reads. This is the one doctor row that calls an authenticated route, so the default sweep reads it only where the
CLI's token is the install's operator token: **local mode**. In cloud mode (a managed or remote engine, where the token is
a tenant's) it is read only under ``nx doctor --verbose``, the way the "Chunks leaf bloat" row reads
``GET /v1/admin/chunks-leaves``; without the flag there is no Storage row and no request. The console's Health panel runs
the default sweep, so in cloud mode it never reads the route.

Kept out of :mod:`nexus.health` (a file over its size cap), like :mod:`nexus.recall_canary_health`.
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

#: The labels of the rows this module returns, exactly; the console's Storage card selects on these and nothing wider
#: (``Storage service health`` is another row).
STORAGE_LABELS = frozenset({LABEL, LABEL_DATABASES, LABEL_WAL, LABEL_FREE})

#: The free-space floor is this many times (largest index's bytes + WAL bytes): Sam's 2x ruling for the P3.4
#: peak (T2 nexus/sam-ruling-rdr229-p34-disk-headroom-2026-11-22).
FLOOR_FACTOR = 2
#: The floor is never lower than this: a box under it cannot take any maintenance.
MIN_FLOOR_BYTES = 1024**3

#: A row whose detail starts with one of these is "no figure", which is neither a pass nor a warning.
UNAVAILABLE_PREFIXES = ("not available", "not applicable")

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


def check_storage(fetch: Callable[[], dict | None] | None = None, *, local: bool = True,
                  verbose: bool = False) -> list[HealthResult]:
    """The storage rows; see the module docstring. *fetch* returns the route's body (``None``: the route is a 404) or
    raises; left unset, it is :func:`_fetch`. Outside local mode the route is read only with *verbose*; otherwise there
    are no rows and *fetch* is not called."""
    if not local and not verbose:
        return []
    import httpx  # noqa: PLC0415 — branch-local, avoids module-load cost

    def _one(detail: str, *, warn: bool = False, fix: list[str] | None = None) -> list[HealthResult]:
        return [HealthResult(label=LABEL, ok=not warn, warn=warn, detail=detail, fix_suggestions=fix or [])]

    from nexus.db.t2.http_token_store import TokenAdminAuthError  # noqa: PLC0415 — deferred, as _fetch

    try:
        body = (fetch or _fetch)()
    except TokenAdminAuthError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status == 403:
            # A credential the engine accepts and this route refuses (a tenant's). The default local sweep stays quiet: a
            # tenant cannot act on it. Under --verbose the operator asked, so say what the view needs.
            if not verbose:
                return []
            return _one(f"not available with this credential: {ADMIN_ROUTE} answered 403; the storage view needs the "
                        "operator (root) token (`nx config set service_token <root token>` or NX_SERVICE_TOKEN)")
        return _one(f"not available with this credential: {ADMIN_ROUTE} answered {status or 401}; it needs the operator "
                    "(root) token (`nx config set service_token <root token>` or NX_SERVICE_TOKEN)")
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

    relations = body.get("relations")
    return [_databases_row(databases, sizes, relations, body.get("databases_reason")), _wal_row(wal),
            _free_row(free, relations, wal)]


def _databases_row(databases: list, sizes: list, relations: object, reason: object = None) -> HealthResult:
    if not databases and isinstance(reason, str) and reason:
        return HealthResult(label=LABEL_DATABASES, ok=True, detail=f"not available: {reason}")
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


def _top_index_bytes(relations: object) -> int | None:
    """The largest index bytes of any listed relation (the table that is biggest in total is not always the one with the
    biggest indexes), or None when relation sizes were not given."""
    if not (isinstance(relations, dict) and relations.get("available") is True and isinstance(relations.get("rows"), list)):
        return None
    indexes = [i for r in relations["rows"] if isinstance(r, dict) and (i := _bytes(r.get("index_bytes"))) is not None]
    return max(indexes, default=None)


def _floor(index_bytes: int | None, wal_bytes: int | None, *, index: bool = True, wal: bool = True) -> tuple[int, str]:
    """The free-space floor in bytes and the basis it is computed from, in words. *index* and *wal* say which of the two
    land on this volume: a part that does not is neither summed nor reported missing."""
    have_index, have_wal = index and index_bytes is not None, wal and wal_bytes is not None
    base = (index_bytes if have_index else 0) + (wal_bytes if have_wal else 0)
    floor = max(MIN_FLOOR_BYTES, FLOOR_FACTOR * base)
    if not have_index and not have_wal:
        return floor, f"the {_human(MIN_FLOOR_BYTES)} minimum, because the sizes it is computed from are not available"
    parts = []
    if have_index:
        parts.append(f"{_human(index_bytes)} of the largest index")
    if have_wal:
        parts.append(f"{_human(wal_bytes)} of WAL")
    basis = f"{FLOOR_FACTOR} x ({' + '.join(parts)})"
    if index and not have_index:
        basis += ", relation sizes not available"
    if wal and not have_wal:
        basis += ", WAL size not available"
    if floor == MIN_FLOOR_BYTES and FLOOR_FACTOR * base < MIN_FLOOR_BYTES:
        basis += f", raised to the {_human(MIN_FLOOR_BYTES)} minimum"
    return floor, basis


def _free_row(free: dict, relations: object = None, wal: dict | None = None) -> HealthResult:
    if free.get("available") is not True:
        return HealthResult(label=LABEL_FREE, ok=True, detail=f"not available: {free.get('reason', 'no reason given')}")
    total, usable = _bytes(free.get("total_bytes")), _bytes(free.get("usable_bytes"))
    if total is None or usable is None or total == 0:
        return HealthResult(label=LABEL_FREE, ok=False, warn=True,
                            detail=f"the free-space figures are not byte counts (got {repr(free)[:80]})")
    wal_bytes = _bytes(wal.get("bytes")) if isinstance(wal, dict) and wal.get("available") is True else None
    index_bytes = _top_index_bytes(relations)
    volume = free.get("wal_volume")
    separate_wal = isinstance(volume, dict)
    # the WAL lands on its own volume when pg_wal is a symlink to one: each volume is held to what lands on it
    data_floor, data_basis = _floor(index_bytes, wal_bytes, wal=not separate_wal)
    where = f" on {free.get('path')}" if free.get("path") else ""
    figure = f"{_human(usable)} usable of {_human(total)} ({usable / total:.1%} free){where}"
    problems: list[str] = []
    if usable > total:
        problems.append(f"{figure}: usable space is greater than the filesystem's total, which cannot be")
    elif usable < data_floor:
        problems.append(f"{figure}: under the floor of {_human(data_floor)} ({data_basis})")
    detail = figure + f"; floor {_human(data_floor)} ({data_basis})" if not problems else problems[0]
    wal_reason = free.get("wal_volume_reason")
    if not separate_wal and isinstance(wal_reason, str) and wal_reason:
        # pg_wal's own filesystem could not be read: the data volume's figure stands, and the WAL volume is said to be
        # unavailable (information, not a warning: it is a part that could not be read, as the WAL row's reason is)
        detail += f"; WAL volume not available: {wal_reason}"
    if separate_wal:
        v_total, v_usable = _bytes(volume.get("total_bytes")), _bytes(volume.get("usable_bytes"))
        if v_total is None or v_usable is None or v_total == 0:
            problems.append(f"the WAL volume's free-space figures are not byte counts (got {repr(volume)[:80]})")
            detail += f"; {problems[-1]}"
        else:
            wal_floor, wal_basis = _floor(index_bytes, wal_bytes, index=False)
            v_figure = f"WAL volume {volume.get('path', '?')}: {_human(v_usable)} usable of {_human(v_total)}"
            if v_usable > v_total:
                problems.append(f"{v_figure}: usable space is greater than the volume's total, which cannot be")
                detail += f"; {problems[-1]}"
            elif v_usable < wal_floor:
                problems.append(f"{v_figure}: under the floor of {_human(wal_floor)} ({wal_basis})")
                detail += f"; {problems[-1]}"
            else:
                detail += f"; {v_figure}; floor {_human(wal_floor)} ({wal_basis})"
    if not problems:
        return HealthResult(label=LABEL_FREE, ok=True, detail=detail)
    return HealthResult(
        label=LABEL_FREE, ok=False, warn=True, detail=detail,
        fix_suggestions=[
            "Free or add disk before the next index build, reindex or bulk import: the database stops taking writes "
            "when the volume is full, and recovery from a full volume is slower than growing it early",
            "`nx doctor` shows what holds the space: the databases and WAL rows above, and the largest relations "
            f"from {ADMIN_ROUTE} (relations.rows)",
        ] + (["Usable space above the total means the figures do not describe one filesystem: check what NX_PG_DATA_DIR "
              "points at (a container bind mount of another volume)"] if any("cannot be" in p for p in problems) else []),
    )
