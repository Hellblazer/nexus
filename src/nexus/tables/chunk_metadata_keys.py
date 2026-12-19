# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chunk-metadata key table, read from ``chunk-metadata-keys.toml`` (RDR-236 Phase 0, nexus-qyx35).

One row per key of a chunk row's metadata (and the columns and tables the RDR's
key table names beside them): the class that fixes where the key lives after
normalization, where the key stands today, its home and the census remedy.
The TOML carries the field meanings and the decisions Phase 0 settled; this
module loads it through the house loader, closes the vocabularies, and answers
the questions the parity test, the read-site lint and the Java generator ask.

The legacy-fallback surface the read lint exempts is
``src/nexus/catalog/note_ttl.py`` (see ``LEGACY_FALLBACK_MODULES``); every other
row read of a non-CHUNK key is a listed site in
``tests/chunk_metadata_read_sites.toml``.
"""
from __future__ import annotations

import importlib.resources
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

from nexus.tables.load import Table, load_packaged_table

TABLE_RESOURCE: Final = "chunk-metadata-keys.toml"

CLASSES: Final[tuple[str, ...]] = ("CHUNK", "DOCUMENT", "POSITION", "ROW", "LEGACY", "NOT_ROW", "STAMP")
KINDS: Final[tuple[str, ...]] = ("metadata-key", "column", "table", "catalog")
ON_ROW: Final[tuple[str, ...]] = ("allowed", "unvalidated", "engine", "stored", "absent")
REMEDIES: Final[tuple[str, ...]] = ("R1", "R2", "R3", "R4", "R5", "R6", "keep", "n/a")
_REQUIRED_EMIT_FIELDS: Final[tuple[str, ...]] = ("class", "kind", "on_row", "home", "remedy", "moved_by")

#: Files whose row reads of a non-CHUNK key are the legacy fallback by design:
#: the note TTL rules read the row until the keyless-note count is zero (RDR-236
#: RF-8). Repo-relative POSIX paths.
LEGACY_FALLBACK_MODULES: Final[frozenset[str]] = frozenset({"src/nexus/catalog/note_ttl.py"})

#: The only keys the legacy-fallback modules may read off a row. The exemption bounds what the
#: fallback reads, not just where: a read of any other key there is a lint finding.
LEGACY_FALLBACK_KEYS: Final[frozenset[str]] = frozenset({"catalog_doc_id", "title"})


@dataclass(frozen=True)
class KeyRow:
    key: str
    cls: str
    kind: str
    on_row: str
    home: str
    remedy: str
    moved_by: str
    #: The remedy for the key's READERS where it differs from the writer's ``remedy`` (the
    #: census 2/2 split: R2 stops the writer, R5 moves the readers to the manifest); "" = same.
    remedy_reader: str = ""


@lru_cache(maxsize=1)
def load_table() -> Table:
    return load_packaged_table(TABLE_RESOURCE)


@lru_cache(maxsize=1)
def rows() -> tuple[KeyRow, ...]:
    """Every key row, in file order; a row outside the closed vocabularies is refused."""
    out: list[KeyRow] = []
    for row in load_table().rows:
        emit = row.outcome
        if not isinstance(emit, dict):
            raise ValueError(f"{TABLE_RESOURCE}: row {row.id!r} has no emit table")
        key = str(row.match["key"])
        missing = [f for f in _REQUIRED_EMIT_FIELDS if f not in emit]
        if missing:
            raise ValueError(f"{TABLE_RESOURCE}: row {row.id!r} (key {key!r}) lacks emit field(s) {missing}")
        built = KeyRow(
            key=key, cls=emit["class"], kind=emit["kind"], on_row=emit["on_row"],
            home=emit["home"], remedy=emit["remedy"], moved_by=emit["moved_by"],
            remedy_reader=emit.get("remedy_reader", ""),
        )
        for field, value, domain in (
            ("class", built.cls, CLASSES), ("kind", built.kind, KINDS),
            ("on_row", built.on_row, ON_ROW), ("remedy", built.remedy, REMEDIES),
        ):
            if value not in domain:
                raise ValueError(f"{TABLE_RESOURCE}: key {key!r} has {field} {value!r}, not one of {domain}")
        if built.remedy_reader and built.remedy_reader not in REMEDIES:
            raise ValueError(
                f"{TABLE_RESOURCE}: key {key!r} has remedy_reader {built.remedy_reader!r}, not one of {REMEDIES}"
            )
        out.append(built)
    return tuple(out)


@lru_cache(maxsize=1)
def _raw() -> dict:
    data = importlib.resources.files("nexus.tables").joinpath(TABLE_RESOURCE).read_bytes()
    return tomllib.loads(data.decode("utf-8"))


#: Collections the engine's chunk-key allow-list leaves alone, named once here: the quarantine prefix (RDR-229 P4.3
#: took ``taxonomy__`` out). A test pins it against ``nexus.db.t3._BYPASS_SCHEMA_PREFIXES``, the client's wider skip.
BYPASS_PREFIXES: Final[tuple[str, ...]] = tuple(_raw()["chunk_metadata"]["bypass_prefixes"])


#: Prefixes the plan still SENDS so an engine that predates RDR-229 P4.3 (nexus-p2m1x.39) accepts it: that engine's rule
#: is "the bypass set is exactly quarantine- and taxonomy__", so a plan without the second is a 400 there. The current
#: engine accepts the entry and ignores it (it exempts nothing; the client's own table above does not list it either).
#: Drop this, and the entry in ``docs/wire-contract-pending.md``, once ``REQUIRED_ENGINE_VERSION`` names the engine
#: tag that carries the change.
SENT_FOR_OLD_ENGINES: Final[tuple[str, ...]] = ("taxonomy__",)


def keys_of(cls: str, *, kind: str = "metadata-key") -> frozenset[str]:
    """The keys of class *cls* that are metadata keys (or of *kind*)."""
    if cls not in CLASSES:
        raise KeyError(cls)
    return frozenset(r.key for r in rows() if r.cls == cls and r.kind == kind)


#: The pair the quarantine CHECK is built from: ``quarantined_by`` may be present only when ``quarantined_at`` is
#: (RDR-236 RF-16: 158 engine moves carry ``quarantined_at`` alone, so the implication is one-directional). Both
#: are ROW keys of the table, and a test holds them to it.
QUARANTINE_IMPLIES: Final[tuple[str, str]] = ("quarantined_by", "quarantined_at")


def engine_plan() -> dict[str, list[str]]:
    """The request fields the engine's retire-keys and chunk-constraint routes take, rendered from this table
    (nexus-6pfgb.43): ``allowed_keys`` (the CHUNK and ROW metadata keys, sorted), ``bypass_prefixes`` and
    ``quarantine_implies``. The engine cannot name the ROW keys, so it takes them from here, and it pins what it
    gets: the ROW keys must hash to the digest ``scripts/gen_chunk_metadata_keys_java.py`` renders from this table,
    the bypass prefixes must name the quarantine prefix and no unknown one (the engine takes the retired taxonomy prefix
    and ignores it, see :data:`SENT_FOR_OLD_ENGINES`), the implication must be this pair.
    A list that differs (a dropped or unknown key, a missing or unknown prefix) is a 400."""
    return {
        "allowed_keys": sorted(keys_of("CHUNK") | keys_of("ROW")),
        "bypass_prefixes": [*BYPASS_PREFIXES, *SENT_FOR_OLD_ENGINES],
        "quarantine_implies": list(QUARANTINE_IMPLIES),
    }


def non_chunk_row_keys() -> frozenset[str]:
    """The metadata keys a reader must not take from a shared chunk row: DOCUMENT, POSITION, LEGACY."""
    return keys_of("DOCUMENT") | keys_of("POSITION") | keys_of("LEGACY")


def row_for(key: str) -> KeyRow:
    for r in rows():
        if r.key == key:
            return r
    raise KeyError(key)
