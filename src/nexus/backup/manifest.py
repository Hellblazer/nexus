# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a local ``nx backup`` archive holds, written beside it (nexus-3rc7t.38).

``<archive>.manifest.json`` records the SHA-256 of the archive, the row count of every table at the snapshot the
dump was taken from, the source cluster's system identifier and PostgreSQL major, the engine version, the roles
the dump refers to and the time. :func:`nexus.backup.verify.verify_backup` restores the archive and holds it to
this file.

The format and the counting live here and nowhere else, so the counts taken from the source and the counts taken
from the restored copy are made by the same statements. Nothing here runs a backup or starts a server.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any

#: The manifest's name is the archive's name plus this.
MANIFEST_SUFFIX = ".manifest.json"
MANIFEST_VERSION = 1
#: Where ``nx backup`` writes by default: this directory under the user's home, outside the engine's data
#: directory. Here, not beside the dump code, so a reader of the archives does not import the thing that makes them.
BACKUP_DIRNAME = "nexus-backups"

#: Tables counted per transaction, so one transaction never holds a lock on every partition of a large store.
_COUNT_BATCH = 200
_SHA256 = re.compile(r"[0-9a-f]{64}")

#: Every table whose rows a dump carries: ordinary tables and partition leaves outside the system schemas, less
#: an extension's own (``pg_dump`` does not write those).
_LIST_TABLES = """SELECT to_json(format('%I.%I', n.nspname, c.relname))
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND c.relpersistence <> 't'
  AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
  AND NOT EXISTS (SELECT 1 FROM pg_depend d
                  WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')
ORDER BY n.nspname, c.relname;"""

#: Runs a psql script (``-q -t -A``, ``ON_ERROR_STOP``) and returns what it printed.
RunScript = Callable[[str], str]


class ManifestError(Exception):
    """The manifest cannot be trusted as written; the message says why."""


@dataclass(frozen=True)
class BackupManifest:
    """One archive's manifest. *tables* maps a quoted ``schema.table`` name to its row count."""

    archive: str
    archive_sha256: str
    archive_bytes: int
    created_at: str
    system_identifier: str
    pg_major: int
    engine_version: str | None
    database: str
    roles: tuple[str, ...]
    #: The roles among them that are superusers: only a superuser can own some objects (an event trigger).
    superusers: tuple[str, ...]
    tables: Mapping[str, int]
    manifest_version: int = MANIFEST_VERSION

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> BackupManifest:
        """Parse *text*, refusing (:class:`ManifestError`) anything that is not a whole version-1 manifest."""
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ManifestError(f"it is not JSON: {exc}") from None
        if not isinstance(data, dict):
            raise ManifestError("it is not a JSON object")
        version = data.get("manifest_version")
        if version != MANIFEST_VERSION:
            raise ManifestError(f"manifest_version is {version!r}; this client reads {MANIFEST_VERSION}")
        missing = sorted(f.name for f in fields(cls) if f.name not in data)
        if missing:
            raise ManifestError(f"missing {', '.join(missing)}")
        for name, ok in _FIELD_CHECKS.items():
            if not ok(data[name]):
                raise ManifestError(f"{name} is not what it must be: {str(data[name])[:80]!r}")
        values = {f.name: data[f.name] for f in fields(cls)}
        values["roles"] = tuple(values["roles"])
        values["superusers"] = tuple(values["superusers"])
        return cls(**values)


def _is_count(value: Any) -> bool:
    return type(value) is int and value >= 0  # bool is an int: excluded


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _is_instant(value: Any) -> bool:
    """An ISO 8601 time with its offset: a naive one would mean whatever the reader's zone is."""
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except (TypeError, ValueError):
        return False


def _is_names(value: Any) -> bool:
    return isinstance(value, list) and all(_is_text(name) for name in value)


_FIELD_CHECKS: Mapping[str, Callable[[Any], bool]] = {
    "archive": _is_text,
    "archive_sha256": lambda v: isinstance(v, str) and _SHA256.fullmatch(v) is not None,
    "archive_bytes": _is_count,
    "created_at": _is_instant,
    "system_identifier": _is_text,
    "pg_major": _is_count,
    "engine_version": lambda v: v is None or _is_text(v),
    "database": _is_text,
    "roles": _is_names,
    "superusers": _is_names,
    "tables": lambda v: isinstance(v, dict) and all(_is_text(k) and _is_count(n) for k, n in v.items()),
}


def manifest_path(archive: Path) -> Path:
    """Where *archive*'s manifest is: beside it."""
    return archive.with_name(archive.name + MANIFEST_SUFFIX)


def read_manifest(archive: Path) -> BackupManifest:
    """*archive*'s manifest. :class:`FileNotFoundError` when there is none, :class:`ManifestError` when it cannot
    be read or is not a whole manifest."""
    path = manifest_path(archive)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(f"it cannot be read: {exc}") from None
    return BackupManifest.from_json(text)


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def count_tables(run_script: RunScript, *, snapshot: str | None = None, lock_timeout: str = "0") -> dict[str, int]:
    """The row count of every table a dump of the connected database carries, keyed by quoted ``schema.table``.

    With *snapshot* (an id from ``pg_export_snapshot()`` whose exporting transaction is still open) every count is
    read as of that snapshot. *lock_timeout* bounds the wait for a table somebody holds exclusively.
    """
    head = (
        "SET row_security = off;\nSET statement_timeout = 0;\n"
        f"SET lock_timeout = {_literal(lock_timeout)};\n"
    )
    begin = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
    if snapshot is not None:
        begin += f"SET TRANSACTION SNAPSHOT {_literal(snapshot)};\n"

    listed = run_script(f"{head}{begin}{_LIST_TABLES}\nCOMMIT;\n")
    names = [json.loads(line) for line in listed.splitlines() if line.strip()]
    if not names:
        return {}
    script = [head]
    for start in range(0, len(names), _COUNT_BATCH):
        script.append(begin)
        script.extend(
            # *name* is already a quoted identifier (format %I above)
            f"SELECT json_build_array({_literal(name)}, count(*)) FROM ONLY {name};\n"
            for name in names[start:start + _COUNT_BATCH]
        )
        script.append("COMMIT;\n")
    out = run_script("".join(script))
    counts = dict(json.loads(line) for line in out.splitlines() if line.strip())
    if counts.keys() != set(names):
        raise ManifestError(f"counted {len(counts)} of {len(names)} tables")
    return counts
