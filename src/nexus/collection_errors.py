# SPDX-License-Identifier: AGPL-3.0-or-later
"""Collection errors the CLI boundary renders cleanly.

Kept apart from ``nexus.corpus`` so ``nexus.cli`` can catch them without
importing the corpus module on every invocation.
"""
from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nexus.db.engine_errors.vector_errors import VectorServiceError


class SupersededCollectionWriteError(RuntimeError):
    """A write named a collection the catalog has retired (``superseded_by``
    is set) and nothing asked for it back (nexus-wwuzp).

    Raised when a cached registration is re-validated
    (``nexus.corpus.ensure_collection_registered``), when a cold implicit
    write finds the name already retired, from the "not registered" retry in
    ``write_with_registration_retry``, and by ``nx index repo`` when the name
    it is about to index into is a tombstone. The ``/collections/upsert`` a
    registration issues clears ``superseded_by`` unconditionally, so
    proceeding would silently un-retire the collection; refusing names the
    successor instead. Exposes ``name`` and ``successor``.

    Also raised from the engine's own refusal (nexus-mp8ys, nexus-i15oc): a write
    that reaches the engine against a retired name is answered 409
    ``collection_superseded`` naming the successor, which
    :func:`superseded_write_error_from_body` turns into this error. That covers
    chunk writes (combined write, append), manifest and centroid writes, and,
    since nexus-i15oc, the taxonomy, aspect, highlight and aspect-queue writes. It
    reaches the process that did not perform the rename and whose registration
    cache still calls the name live. The ``/import/*`` verbs and a rename's
    re-home onto its target are not refused (a fidelity import; a rename onto an
    empty tombstone revives it).
    """

    def __init__(self, name: str, successor: str, *, remedy: str | None = None) -> None:
        self.name = name
        self.successor = successor
        # A caller that is not itself writing to a name of its choosing (the
        # indexer takes it from the repo's registry) says what to do instead;
        # ``{name}`` and ``{successor}`` in *remedy* are filled in, and ``{quoted_name}`` and ``{quoted_successor}``
        # with :func:`shlex.quote` for a command the remedy prints (nexus-88aj0).
        advice = (
            remedy.format(name=name, successor=successor, quoted_name=shlex.quote(name),
                          quoted_successor=shlex.quote(successor))
            if remedy is not None
            else f"Write to {successor!r} instead."
        )
        from nexus.db.rows.registry_rows import NO_SUCCESSOR_LABEL  # noqa: PLC0415 — deferred: this module stays import-free for the CLI boundary

        if successor == NO_SUCCESSOR_LABEL:
            # RDR-229 P4.1: the engine's fixed marker for a retired collection that names no live successor; it is not a label.
            super().__init__(retired_no_successor_message(name))
            return
        super().__init__(
            f"collection {name!r} was superseded by {successor!r}, so a write to "
            f"{name!r} is refused. {advice}"
        )


def superseded_write_error_from_body(
    status: int | None, body: Any,
) -> SupersededCollectionWriteError | None:
    """The typed error for the engine's 409 ``collection_superseded`` body, else None.

    Keyed on the status and the engine's ``reason`` (the body repeats the value
    in ``error`` for a reader of that key). A body that names no collection or
    no successor is not turned into the typed error: the caller keeps its
    generic 409, which is no more retryable.
    """
    from nexus.db.engine_reasons import COLLECTION_SUPERSEDED_REASON, error_reason  # noqa: PLC0415 — deferred: this module stays import-free for the CLI boundary

    if status != 409 or not isinstance(body, dict):
        return None
    if error_reason(body) != COLLECTION_SUPERSEDED_REASON:
        return None
    name, successor = body.get("collection"), body.get("superseded_by")
    if not (isinstance(name, str) and name and isinstance(successor, str) and successor):
        return None
    return SupersededCollectionWriteError(name, successor)


class LabelReservedError(RuntimeError):
    """The engine refused a label because it is reserved (409 ``label_reserved``, RDR-229 P3.7, engine 0.1.202).

    A collection renamed away from the label by the one-row rename is not freed of it while a name-keyed table still
    holds a row under that label for another collection id; the label frees when the engine drops the name columns
    (RDR-229 P4.1). A register, a supersede's successor, a rename's target
    and an import of that label are refused before anything is written, so the message is the same for each: the
    label, why, and the way out. Never retried. Exposes ``label`` and ``explanation`` (the first sentence alone, for a
    caller whose own message says what else happened: a delete that already ran, documents that already moved).

    ``user_chooses_label`` is True where the person typed the label (a rename, a register by name): they may pick
    another. It is False where the label is not theirs to change (``nx index repo``'s collection, a re-embed's target):
    renaming the other collection back is the only way out."""

    def __init__(self, label: str, *, user_chooses_label: bool = True) -> None:
        self.label = label
        self.user_chooses_label = user_chooses_label
        back = (f"rename that collection back to {label!r} "
                f"(`nx collection rename <its current name> {shlex.quote(label)}`; it is the collection that was "
                f"named {label!r} before, and no command lists former names, so find it by what it holds in "
                f"`nx collection list`)")
        advice = f"Pick another label, or {back}." if user_chooses_label else f"{back[0].upper()}{back[1:]}."
        super().__init__(f"{self.explanation} Nothing was written. {advice}")

    @property
    def explanation(self) -> str:
        return (f"the collection label {self.label!r} is reserved: a collection that was renamed away from it still "
                f"has rows that carry it, and the label can be used again once the engine drops the name columns that hold them.")

    def with_fixed_label(self) -> "LabelReservedError":
        """The same refusal worded for a caller whose label is not the person's to change."""
        return LabelReservedError(self.label, user_chooses_label=False)


def label_reserved_error_from_body(
    status: int | None, body: Any, *, user_chooses_label: bool = True,
) -> LabelReservedError | None:
    """The typed error for the engine's 409 ``label_reserved`` body, else None.

    Keyed on the status and the body's ``reason``; a body that names no label is not turned into the typed error (the
    caller keeps its generic 409, which is no more retryable)."""
    from nexus.db.engine_reasons import LABEL_RESERVED_REASON, error_reason  # noqa: PLC0415 — deferred: this module stays import-free for the CLI boundary

    if status != 409 or not isinstance(body, dict) or error_reason(body) != LABEL_RESERVED_REASON:
        return None
    label = body.get("label")
    return LabelReservedError(label, user_chooses_label=user_chooses_label) if isinstance(label, str) and label else None


#: How many refused keys the typed error's message lists before it says "and N more".
MAX_LISTED_KEYS: int = 10


@dataclass(frozen=True)
class RefusedChunkKey:
    """One entry of the engine's ``refused`` list: a metadata ``key``, its ``cls`` (DOCUMENT, POSITION, LEGACY or
    UNKNOWN; empty when the engine sent none) and the ``home`` where the value lives instead (empty when none)."""

    key: str
    cls: str = ""
    home: str = ""

    def render(self) -> str:
        detail = ", ".join(part for part in (self.cls, f"belongs in: {self.home}" if self.home else "") if part)
        return f"{self.key!r} ({detail})" if detail else repr(self.key)


class ChunkMetadataKeyRefusedError(RuntimeError):
    """The engine refused a chunk write because its metadata names a key a chunk row does not carry
    (422 ``chunk_metadata_key_refused``, RDR-236 Phase 4, nexus-6pfgb.66).

    Answered on ``upsert-chunks``, ``update-metadata`` and the combined manifest writes (``append``, ``append_many``,
    ``write_many``) for a collection outside the ``quarantine-`` prefix (a retired ``taxonomy__`` name is checked like any other). It is a defect in the
    writer, which put a document or position field (or an unknown one) on a chunk, so resending can only repeat it:
    never retried, never turned into a registration. Not a ``VectorServiceError`` on purpose, as with
    :class:`SupersededCollectionWriteError`, so no degrade path or retry ladder treats it as a transient engine failure.

    Exposes ``refused`` (a tuple of :class:`RefusedChunkKey`; empty when the body named none), ``route``,
    ``collection``, ``collection_id``, ``refused_chunks`` and ``requested_count`` (each ``None`` when the engine
    did not send it) and ``engine_message`` (the engine's own prose).
    """

    def __init__(
        self, *, refused: tuple[RefusedChunkKey, ...] = (), route: str | None = None, collection: str | None = None,
        collection_id: int | None = None, refused_chunks: int | None = None, requested_count: int | None = None,
        engine_message: str | None = None,
    ) -> None:
        self.refused = refused
        self.route = route
        self.collection = collection
        self.collection_id = collection_id
        self.refused_chunks = refused_chunks
        self.requested_count = requested_count
        self.engine_message = engine_message
        where = ", ".join(part for part in (
            f"collection {collection}" if collection else "", f"route {route}" if route else "") if part)
        head = "the engine refused this write: its chunk metadata names keys a chunk row does not carry"
        if where:
            head += f" ({where})"
        if refused:
            shown = refused[:MAX_LISTED_KEYS]
            lines = [f"  {k.render()}" for k in shown]
            if len(refused) > len(shown):
                lines.append(f"  ... and {len(refused) - len(shown)} more")
            body = f"{head}:\n" + "\n".join(lines)
        else:
            body = f"{head}. {engine_message}" if engine_message else f"{head}."
        if refused_chunks is not None and requested_count is not None:
            body += f"\n{refused_chunks} of {requested_count} chunks in the request carried one."
        super().__init__(
            body + "\nThe engine reported this request refused. Repeating it is refused the same way, so retrying will not help. "
            "If the nx client is older than the engine, upgrade it; otherwise report this message.")


def find_chunk_key_refusal(exc: BaseException) -> ChunkMetadataKeyRefusedError | None:
    """The :class:`ChunkMetadataKeyRefusedError` in *exc*'s cause chain (or *exc* itself), else None.

    A writer may wrap the typed error in its own failure type; the chain is walked so a producer or the
    chunk batcher can still tell this refusal from any other."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, ChunkMetadataKeyRefusedError):
            return cur
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return None


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def chunk_key_refused_error_from_body(status: int | None, body: Any) -> ChunkMetadataKeyRefusedError | None:
    """The typed error for the engine's ``chunk_metadata_key_refused`` body, else None.

    Keyed on the body's ``reason`` (the engine's stable discriminator) and read defensively: a 4xx or an absent
    status is accepted, ``refused`` is optional and a malformed entry is skipped, and a body with no usable
    ``refused`` falls back to the engine's ``error`` prose. Never raises."""
    from nexus.db.engine_reasons import CHUNK_METADATA_KEY_REFUSED_REASON, error_reason  # noqa: PLC0415 — deferred: this module stays import-free for the CLI boundary

    if status is not None and not 400 <= status < 500:
        return None
    if not isinstance(body, dict) or error_reason(body) != CHUNK_METADATA_KEY_REFUSED_REASON:
        return None
    raw = body.get("refused")
    refused = tuple(
        RefusedChunkKey(key=e["key"], cls=_opt_str(e.get("class")) or "", home=_opt_str(e.get("home")) or "")
        for e in (raw if isinstance(raw, list) else ())
        if isinstance(e, dict) and isinstance(e.get("key"), str) and e["key"]
    )
    return ChunkMetadataKeyRefusedError(
        refused=refused, route=_opt_str(body.get("route")), collection=_opt_str(body.get("collection")),
        collection_id=_opt_int(body.get("collection_id")), refused_chunks=_opt_int(body.get("refused_chunks")),
        requested_count=_opt_int(body.get("requested_count")), engine_message=_opt_str(body.get("error")),
    )


def chunk_key_refusal_stats(refused: Mapping[str, ChunkMetadataKeyRefusedError]) -> dict[str, Any]:
    """The run-stats entries for the files whose batch the engine refused for chunk metadata keys.

    ``chunk_flush_refused_files`` (a count), ``chunk_flush_refused_paths`` (sorted) and
    ``chunk_flush_refused_keys``: every distinct refused ``{key, class, home}`` over all the files, sorted by
    key, so a run that refused 400 files for one key names it once. The files are also in the run's failed-file
    count (that is what holds the ``--since-head`` base back); these entries say which of them the engine refused."""
    distinct: dict[tuple[str, str, str], None] = {}
    for err in refused.values():
        for k in err.refused:
            distinct[(k.key, k.cls, k.home)] = None
    return {
        "chunk_flush_refused_files": len(refused),
        "chunk_flush_refused_paths": sorted(refused),
        "chunk_flush_refused_keys": [
            {"key": key, "class": cls, "home": home} for key, cls, home in sorted(distinct)
        ],
    }


def chunk_key_refusal_report(stats: Mapping[str, Any], total_files: int) -> tuple[str, str] | None:
    """``(warning, error)`` for ``nx index repo``'s summary when the engine refused files' chunk keys, else None.

    The warning names the refused keys and where each value lives instead (at most :data:`MAX_LISTED_KEYS`, then
    "and N more"), says a re-run is refused the same way, and says what to do. It does not say what the refused requests left behind: the engine has not shown that. The
    error is the one line the command exits with."""
    count = int(stats.get("chunk_flush_refused_files") or 0)
    if count <= 0:
        return None
    paths = list(stats.get("chunk_flush_refused_paths") or [])
    shown_paths = paths[:10]
    more_paths = len(paths) - len(shown_paths)
    keys = [
        RefusedChunkKey(key=str(k.get("key", "")), cls=str(k.get("class", "")), home=str(k.get("home", "")))
        for k in (stats.get("chunk_flush_refused_keys") or []) if isinstance(k, Mapping) and k.get("key")
    ]
    lines = [f"  {k.render()}" for k in keys[:MAX_LISTED_KEYS]]
    if len(keys) > MAX_LISTED_KEYS:
        lines.append(f"  ... and {len(keys) - MAX_LISTED_KEYS} more")
    named = (", ".join(shown_paths) if shown_paths else "paths not recorded") + (f" and {more_paths} more" if more_paths > 0 else "")
    warning = (
        f"Warning: {count}/{total_files} file(s) refused by the engine: their chunk metadata names keys a chunk row "
        f"does not carry: {named}.\n"
        + ("The refused keys:\n" + "\n".join(lines) + "\n" if lines else "")
        + "The engine reported these requests refused. A re-run is refused the same way, so it "
        "does not fix these files. If the nx client is older than the engine, upgrade it; otherwise report this message."
    )
    error = (
        f"{count} file(s) refused by the engine for their chunk metadata keys; a re-run is refused the same way. "
        "If the nx client is older than the engine, upgrade it; otherwise report the Warning above."
    )
    return warning, error


class RetiredNoSuccessorError(VectorServiceError):
    """The engine refused a request because it names a collection that was retired and has no live successor (409
    ``collection_superseded`` with no ``superseded_by``, RDR-229 R7, engine 0.1.202+).

    A retired collection whose successor was deleted names none. Its id was always refused; from this engine a request
    that names it by LABEL is refused too, where it used to be served from the tombstone with 200. There is nothing live
    under the label, so nothing can be read from or written to it; the way out is to use a live collection. Never
    retried.

    It IS a :class:`~nexus.db.engine_errors.vector_errors.VectorServiceError` with ``code`` 409, ``reason`` ``collection_superseded``
    and the engine's body as ``engine_body``, exactly what the generic 409 raised before this type existed, so every
    handler written for the engine's 409 (a degrade path, a "collection unreadable" skip) recovers as it did. Only the
    message is specific. Catch it BEFORE ``VectorServiceError`` where it deserves its own treatment. Exposes ``name`` and
    ``collection_id`` (None when the engine named none)."""

    def __init__(self, name: str, collection_id: int | None = None, *, engine_body: dict | None = None) -> None:
        from nexus.db.engine_reasons import COLLECTION_SUPERSEDED_REASON, error_reason  # noqa: PLC0415 — deferred: engine_reasons is a leaf, kept lazy like the others here

        self.name = name
        self.collection_id = collection_id
        # The engine's own reason when its body carried one (retired_no_successor, or collection_superseded from the earlier body).
        super().__init__(
            retired_no_successor_message(name), code=409,
            reason=error_reason(engine_body) or COLLECTION_SUPERSEDED_REASON, engine_body=engine_body,
        )


def retired_no_successor_message(name: str) -> str:
    """The one message for a collection retired with no successor, whichever route or command met it."""
    return (
        f"collection {name!r} was retired and has no successor, so there is nothing to read or write under that label. "
        f"`nx collection list` shows the live collections; to bring its documents back, index their files into a live "
        f"collection (`nx index md <path>` or `nx index pdf <path>`). `nx index repo` is refused while the repository's "
        f"own collection is this retired one. Nothing was changed."
    )


def retired_no_successor_error_from_body(status: int | None, body: Any) -> RetiredNoSuccessorError | None:
    """The typed error for the engine's 409 body that names a retired collection and no successor, else None.

    Keyed on the status, ``reason`` being ``retired_no_successor`` or ``collection_superseded``, a non-empty
    ``collection``, and NO ``superseded_by`` and NO ``successor_collection_id`` (absent, null or empty): a body that
    names a successor is :func:`superseded_write_error_from_body`'s, and every other 409 is left to its own handler.

    The one place that reads the engine's RETIRED_NO_SUCCESSOR reason marker (every transport calls this function). An
    engine that predates the marker sends ``collection_superseded`` with no successor fields; that body is read the same
    way."""
    from nexus.db.engine_reasons import COLLECTION_SUPERSEDED_REASON, RETIRED_NO_SUCCESSOR_REASON, error_reason  # noqa: PLC0415 — deferred: this module stays import-free for the CLI boundary

    # The engine's explicit reason (RETIRED_NO_SUCCESSOR_REASON) and the earlier body, which kept collection_superseded with no successor fields.
    if status != 409 or not isinstance(body, dict) or error_reason(body) not in (COLLECTION_SUPERSEDED_REASON, RETIRED_NO_SUCCESSOR_REASON):
        return None
    if body.get("superseded_by") or body.get("successor_collection_id") not in (None, "", 0):
        return None
    name = body.get("collection")
    if not (isinstance(name, str) and name):
        return None
    cid = body.get("collection_id")
    return RetiredNoSuccessorError(
        name, cid if isinstance(cid, int) and not isinstance(cid, bool) else None, engine_body=body,
    )


#: What each condition of the engine's boot floor waits for, by the value the engine sends in ``missing`` (RDR-229 P4.0).
_BOOT_FLOOR_WAITS: dict[str, str] = {
    "gate3_latch": "the engine has not finished moving collections to ids (it waits for its stamp moves and its id indexes)",
    "name_key_drop_move": "the engine is running its last background step, the name-key drop move",
    "restart": "the engine needs one restart to apply changes it has not applied yet, and the operator orders it",
    "p35b_list_missing": "this engine build does not name its pending changes, and a restart does not fix that: upgrade the engine",
    "readiness_unreadable": "the engine has not read its own migration state yet (it has just started, or the read failed)",
    "p35c_readers_absent": "this engine's id readers are not present",
    "pg_background": "the data-move library pg_background is not in this install's PostgreSQL bundle, and the engine's moves over tables whose storage is not empty need it",
    "data_move_libraries": "the engine could not install its data-move libraries, and its moves over tables whose storage is not empty need them",
}


#: The floor condition that waits on the engine's stamp moves and id indexes: a wait of hours on a large store. The name-key drop move
#: is not one: it runs over the small ``catalog_collections`` table and only waits for any index build in progress.
_BOOT_FLOOR_STAMP_WINDOW = "gate3_latch"

#: The shipped pacing of the stamp moves (100 chunks, then a 20 s pause), as a rate a reader can multiply by their own store.
_MOVE_PACE = "about 18,000 chunks an hour, at 100 chunks per 20 s"

#: How long the id moves take, by engine: a local engine started by conexus 8.8.0 or later runs them without the pause (the local supervisor
#: sets ``NX_DATA_MOVE_SLEEP_MS=0``); a managed or throttled engine keeps :data:`_MOVE_PACE`.
_MOVE_TIME = (
    "A local engine started by conexus 8.8.0 or later runs these moves without a pause between chunks: minutes, up to the better part "
    f"of an hour on a large store. A managed or throttled engine takes hours on a large store ({_MOVE_PACE}, so 215,000 chunks take "
    "about 12 hours)"
)

#: The conditions that name an engine build without what the migration needs: no wait lifts them, an upgrade does.
_BOOT_FLOOR_ENGINE_BUILD: frozenset[str] = frozenset({"p35b_list_missing", "p35c_readers_absent"})


def boot_floor_waits(missing: tuple[str, ...] | list[str]) -> str:
    """What the engine waits for, in words, for the engine's ``missing`` conditions (a condition the table lacks is named as sent).

    The one table (:data:`_BOOT_FLOOR_WAITS`) behind the error text and ``nx doctor``'s floor row."""
    return "; ".join(_BOOT_FLOOR_WAITS.get(m, m) for m in missing) or "its migration state"


def boot_floor_outlook(missing: tuple[str, ...] | list[str], surface: str | None = "cli") -> str:
    """How long a floor that waits on a lifting cause lasts, and whether anything is to be done, by cause (not the library causes).

    The stamp window (``gate3_latch``) is minutes to the better part of an hour on a local engine started by 8.8.0 and hours on a managed or throttled one; the name-key drop move alone is a few minutes; ``restart`` is lifted
    by one restart and no wait; the rest lift within a minute or two. *surface* is ``"cli"`` or ``"mcp"`` for the error (its retry
    advice names the verb of that surface) and ``None`` for ``nx doctor``'s floor row, which has nothing to repeat."""
    missing = tuple(missing)
    again = {"mcp": "Call this tool again", "cli": "Run the command again"}.get(surface or "")
    gerund = {"mcp": "Calling this tool again", "cli": "Running the command again"}.get(surface or "")
    if "restart" in missing:
        # No wait applies a restart: the operator's command does. Retry advice would send the user into the same floor.
        from nexus.corpus import _SERVICE_RESTART_COMMAND  # noqa: PLC0415 — deferred: this module stays import-free for the CLI boundary

        text = f"The engine needs one restart to finish: run {_SERVICE_RESTART_COMMAND}. Waiting does not lift this. Memory, plans and tuples keep working."
        if _BOOT_FLOOR_STAMP_WINDOW in missing:
            text += f" After the restart its collection-id moves run on their own. {_MOVE_TIME}."
        return text
    if _BOOT_FLOOR_ENGINE_BUILD.intersection(missing):
        # The table says to upgrade the engine for these: no wait supplies a missing reader or a pending-change list.
        text = "This engine build needs upgrading: run `nx upgrade`. Waiting does not lift this. Memory, plans and tuples keep working."
        if _BOOT_FLOOR_STAMP_WINDOW in missing:
            text += f" Once it is upgraded, its collection-id moves run on their own. {_MOVE_TIME}."
        return text
    if _BOOT_FLOOR_STAMP_WINDOW in missing:
        # The stamp moves run in the background. A local engine started by 8.8.0 runs them without the pause between chunks; a
        # managed or throttled one keeps the shipped pacing (100 chunks, then a 20 s pause). Either way a retry in a minute gets the same
        # answer. T2 routes name no collection and keep serving.
        sooner = f"; {gerund} will not get through sooner" if gerund else ""
        return (
            f"{_MOVE_TIME}. The engine does this on its own and "
            f"nothing needs doing{sooner}. Memory, plans and tuples keep working."
        )
    if "name_key_drop_move" in missing:
        # The drop move is a short move over catalog_collections that waits only for an index build in progress (unmeasured: minutes).
        after = f" Once it has finished, {gerund.lower()} works." if gerund else ""
        return f"This usually finishes in a few minutes, longer while an index build is in progress. The engine does it on its own.{after}"
    if "readiness_unreadable" in missing:
        # The cause includes a failed read of the migration state, which a wait does not mend: no promise that nothing needs doing.
        retry = f" {again} then." if again else ""
        # nx doctor's row (no surface) also says what lifts it: the engine's next read finding nothing pending (nexus-p2m1x.34).
        when = "" if again else ", when the engine next reads that nothing is pending"
        return f"This usually lifts within a minute{when}.{retry} If it does not, the engine log shows why."
    return f"{again} in a minute or two." if again else "This lifts within a minute or two."


class EngineBootFloorError(RuntimeError):
    """The engine is serving migration-only and refused a collection-scoped route (503 ``boot_floor``, RDR-229 P4.0).

    Until gate 3 has latched, the name-key drop move has completed and every P3.5b changeset has applied, the engine runs its
    moves and refuses every route that reads or writes a collection table; the routes that name no collection keep serving.
    The 503 rides the clients' gateway retry, so a floor that lifts within seconds is never seen; this is what a floor that
    outlasts the retry becomes at the CLI boundary: one message that says what the engine waits for and where to look, never a
    traceback. Exposes ``missing`` (the engine's condition names, in the order it sends them) and ``surface``: ``"cli"`` (the
    default) tells a person to run the command again, ``"mcp"`` tells an agent to call the tool again; nothing else differs."""

    def __init__(self, missing: tuple[str, ...], surface: str = "cli") -> None:
        self.missing = tuple(missing)
        self.surface = surface
        waits = boot_floor_waits(self.missing)
        self.needs_bundle = "pg_background" in self.missing
        if self.needs_bundle:
            # waiting does not help: the move that holds the floor cannot run until the bundle has the library
            tail = (
                "Waiting does not lift this: refresh the PostgreSQL bundle with `nx upgrade`, which installs one that has the library "
                "and restarts the engine; `nx doctor` shows where the engine stands."
            )
        elif "data_move_libraries" in self.missing:
            tail = (
                "Waiting does not lift this. If the library install failed on a lock timeout, restart the engine and it tries again; "
                "if the engine runs with one database role, give it a separate admin role (NX_DB_ADMIN_URL, NX_DB_ADMIN_USER and NX_DB_ADMIN_PASS, all three). "
                "`nx doctor` shows why the libraries are not installed."
            )
        else:
            # `nx daemon service status` reads /health, /version and /v1/status (and local probes), never a collection route, so it answers while the floor is closed.
            where = (
                "`nx daemon service status` and `nx doctor` show how far the engine's moves are."
                if _BOOT_FLOOR_STAMP_WINDOW in self.missing
                else "`nx doctor` shows where the engine stands."
            )
            tail = f"{boot_floor_outlook(self.missing, surface)} {where}"
        super().__init__(
            "The engine is serving migration-only: collection operations are refused until it finishes its collection migration "
            f"(RDR-229). Waiting for: {waits}. {tail}"
        )


def boot_floor_error_from_body(status: int | None, body: Any, surface: str = "cli") -> EngineBootFloorError | None:
    """The typed error for the engine's 503 ``boot_floor`` body, else None.

    Keyed on the status and the body's ``reason`` (an edge's own 503 carries none, and another engine 503 another reason).
    ``missing`` is read defensively: a body without it is still the floor, with nothing named. Never raises."""
    from nexus.db.engine_reasons import BOOT_FLOOR_REASON, error_reason  # noqa: PLC0415 — deferred: this module stays import-free for the CLI boundary

    if status != 503 or not isinstance(body, dict) or error_reason(body) != BOOT_FLOOR_REASON:
        return None
    raw = body.get("missing")
    return EngineBootFloorError(tuple(m for m in (raw if isinstance(raw, list) else ()) if isinstance(m, str) and m), surface)


def boot_floor_error_from_exception(exc: BaseException, surface: str = "cli") -> EngineBootFloorError | None:
    """The typed error behind *exc* when it is a client's rendering of the engine's 503 ``boot_floor``, else None.

    Two shapes reach a boundary after the gateway retry gave up: the vector client's ``VectorServiceError`` (``code``,
    ``engine_body``) and the T2 and catalog clients' ``httpx.HTTPStatusError`` (``response``). A wrapper that chains one
    (``raise X from exc``, or one raised while handling it unless ``from None`` hid it) is read through ``__cause__`` and ``__context__``, at most
    :data:`_CHAIN_DEPTH` links deep, each exception once. *surface* is ``"cli"`` or ``"mcp"`` (:class:`EngineBootFloorError`). Never raises."""
    seen: set[int] = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen and len(seen) < _CHAIN_DEPTH:
        seen.add(id(link))
        if (floor := _boot_floor_error_of(link, surface)) is not None:
            return floor
        # ``raise X from None`` (and ``from e``) sets __suppress_context__: the context is then not part of the story. A cause is
        # tested with ``is not None``, never truthiness: an exception object may define __bool__ or __len__.
        link = link.__cause__ if link.__cause__ is not None else (None if link.__suppress_context__ else link.__context__)
    return None


#: How many links of a ``__cause__`` / ``__context__`` chain :func:`boot_floor_error_from_exception` reads.
_CHAIN_DEPTH = 8


def _boot_floor_error_of(exc: BaseException, surface: str) -> EngineBootFloorError | None:
    """:func:`boot_floor_error_from_exception` for one exception, without its chain."""
    body = getattr(exc, "engine_body", None)
    status = getattr(exc, "code", None)
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            status, body = response.status_code, response.json()
        except Exception:  # noqa: BLE001 — an unreadable body is never the floor
            return None
    return boot_floor_error_from_body(status, body, surface)


class BlankModelVersionError(ValueError):
    """A registry row whose ``model_version`` is blank, and whose name is conformant, is refused, with the repair in the message.

    RDR-229 P1.4 read such a row's version from its conformant label; Sam ruled 2026-12-13 (nexus-p2m1x.39) that it is refused instead,
    because D2's cloud run left none. The repair is the engine's data move ``repair-catalog-collection-model-version`` (engine 0.1.200
    and later), which sets the column from a conformant name; re-registering the collection does not, since an upsert never rewrites
    an existing row's version. A row with a non-conformant (slug) name is not refused: it is answered as it is, with no version
    (RDR-229 P2.8). The CLI shows the message as one error line (``_StorageBackendGuardGroup``); it is a ``ValueError`` so callers
    that already treat a malformed ``model_version`` as one still catch it.
    """

    def __init__(self, label: object) -> None:
        self.label = label
        super().__init__(
            f"collection {label!r} has a blank model_version, so its version cannot be read (it is no longer read from the name). "
            "The engine's data move repair-catalog-collection-model-version (engine 0.1.200 and later) sets it from a conformant "
            "name: run `nx upgrade` so the engine is current, restart it, and check the Data moves rows of `nx doctor` (the move "
            "shows there as blocked when PostgreSQL lacks pg_background, which `nx upgrade` fixes). "
            "`nx catalog collections-census` lists the rows still blank."
        )
