# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nx dt open`` and ``nx dt path``: the verbs that take one record reference (a tumbler, a DEVONthink UUID or its URL).

``path`` exists so a reader that takes a file path (an agent's file-read tool with a page range,
for one) can look at the pages of an indexed PDF where it lies, inside DEVONthink's database
package. It only reads.

A path leads to content, so under Claude Code (:func:`nexus.sensitive_output.cli_output_posture`)
no path is printed for a record DEVONthink excludes from AI or a document the catalog marks
sensitive, here or in ``nx dt index --dry-run`` (:func:`dry_run_lines`).

``nexus.commands.dt`` registers both verbs on the ``nx dt`` group.
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

import click
import structlog

import nexus.aspect_readers as _aspect_readers
import nexus.devonthink as dt_mod
from nexus.devonthink import DTNotAvailableError, _is_darwin
from nexus.doc_sensitivity import SensitivityUnknown, flagged, sensitive_tumbler_for_uri
from nexus.dt_pages import DT_SCHEME as _DT_SCHEME
from nexus.dt_pages import database_pdf_of
from nexus.dt_pages import select_dt_uri as _select_dt_uri_from_entry
from nexus.sensitive_output import cli_output_posture

_log = structlog.get_logger(__name__)

# DT records use canonical 8-4-4-4-12 hex UUIDs; tumblers are
# dot-separated decimal numbers (e.g. ``1.2.3``). The two shapes are
# disjoint — UUIDs have hyphens, tumblers have dots — so a single regex
# pair classifies the argument unambiguously. Use ``fullmatch``.
_UUID_RE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
)
_TUMBLER_RE = re.compile(r"\d+(\.\d+)+")

_FINAL = "A refusal is final: do not look for the file another way."


def _catalog_entry(tumbler: str) -> object:
    """The catalog entry of *tumbler*.

    Raises:
        click.ClickException: when the tumbler doesn't resolve to any
            catalog entry (caller surfaces this as a non-zero exit).
    """
    from nexus.catalog import resolve_tumbler  # noqa: PLC0415 — command-local import (catalog)
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — command-local import (catalog.factory)

    # nexus-kmo9h: factory delegation — the old local gate raised a false
    # "run 'nx catalog setup'" on healthy service-mode boxes.
    cat = make_catalog_reader()
    if cat is None:
        raise click.ClickException(
            "Catalog is empty. Index or store documents first (nx index repo / nx store put).",
        )
    try:
        t, err = resolve_tumbler(cat, tumbler)
        if err:
            raise click.ClickException(f"tumbler not found: {tumbler}")
        entry = cat.resolve(t)
        if entry is None:
            raise click.ClickException(f"tumbler not found: {tumbler}")
        return entry
    finally:
        # CatalogDB owns the SQLite connection + WAL lock; close it
        # explicitly so back-to-back CliRunner invocations (and any
        # future in-process callers) don't leak the write lock until
        # GC. Existing nx catalog commands rely on process-exit cleanup
        # which is fine for one-shot CLI but not for in-process reuse.
        cat.close()


def _resolve_dt_uri_from_tumbler(tumbler: str) -> str | None:
    """Return the ``x-devonthink-item://`` URI for a tumbler, or ``None`` when the entry carries none."""
    return _select_dt_uri_from_entry(_catalog_entry(tumbler))


def _not_a_reference() -> click.ClickException:
    return click.ClickException(
        "argument is neither a tumbler (e.g. 1.2.3) nor a UUID "
        "(e.g. 8EDC855D-213F-40AD-A9CF-9543CC76476B) nor its x-devonthink-item:// URL.",
    )


def _given_uri(ref: str) -> str:
    """The URI a UUID or an ``x-devonthink-item://`` URL names (no catalog read), or ``""``."""
    uuid = ref.removeprefix(_DT_SCHEME)
    if _UUID_RE.fullmatch(uuid):
        return f"{_DT_SCHEME}{uuid}"
    if ref.startswith(_DT_SCHEME):
        raise _not_a_reference()
    return ""


def _require_macos() -> None:
    if not _is_darwin():
        raise click.ClickException("DEVONthink integration is macOS-only")


def _ask_failed(exc: Exception) -> click.ClickException:
    # Never str(exc) of a subprocess error: it renders the whole script, and the script that looks a
    # record up by its file holds the path. An AppleScript message that quotes a path is dropped too.
    if isinstance(exc, DTNotAvailableError):
        detail = str(exc)
    else:
        detail = (getattr(exc, "stderr", None) or "").strip()
        if not detail or "/" in detail:
            detail = type(exc).__name__
    return click.ClickException(f"could not ask DEVONthink: {detail}")


def _require_running() -> None:
    # Asked without launching: `tell application` would start DEVONthink.
    if not dt_mod._dt_is_running():
        raise click.ClickException("DEVONthink is not running. Open it and retry.")


def _withheld_reason(
    uuid: str, path: str, *, excluded: bool, tumblers: Sequence[str] = (), surface: str = "nx dt path",
) -> str:
    """Why the path of this record must not reach a model (RDR-243 Q2, Q7), or ``""``.

    A record DEVONthink excludes from AI, a document the catalog marks sensitive, and one whose flag
    cannot be read. The record can be catalogued under its DEVONthink identity (in either case) or as
    a plain file, whose URI the indexer writes raw (``"file://" + path``), never percent-encoded.
    """
    if excluded:
        return f"DEVONthink excludes record {uuid} from AI"
    uris = [f"{_DT_SCHEME}{uuid.upper()}", f"{_DT_SCHEME}{uuid.lower()}"]
    if Path(path).is_absolute():
        uris += [f"file://{path}", f"file://{Path(path).resolve()}", Path(path).as_uri()]
    try:
        found = min(flagged(tumblers), default="")
        for uri in dict.fromkeys(uris):
            found = found or sensitive_tumbler_for_uri(uri)
    except SensitivityUnknown:
        return "could not read the sensitivity flag from the catalog"
    if not found:
        return ""
    _log.info("sensitive_document_refused", tumbler=found, surface=surface)
    return f"document {found} is sensitive"


def dry_run_lines(records: Sequence[tuple[str, str]]) -> list[str]:
    """The record lines of ``nx dt index --dry-run``, without the paths :func:`_withheld_reason` holds back."""
    withholding = cli_output_posture() == "withhold"
    lines = []
    for rec in records:
        uuid, path = rec[0], rec[1]
        excluded = getattr(rec, "excluded", False)
        note = "\t(excluded from AI in DEVONthink: imports as sensitive)" if excluded else ""
        if withholding and _withheld_reason(uuid, path, excluded=excluded, surface="nx dt index --dry-run"):
            path = "(path not printed: excluded or sensitive)"
        lines.append(f"  {uuid}\t{path}{note}")
    return lines


@click.command("open")
@click.argument("tumbler_or_uuid")
def open_cmd(tumbler_or_uuid: str) -> None:
    """Open a record in DEVONthink by tumbler or UUID.

    A UUID-shaped argument (``8-4-4-4-12`` hex), or its
    ``x-devonthink-item://`` URL, is used directly — no catalog hit,
    no osascript. A tumbler (e.g. ``1.2.3``) is resolved through the
    catalog, preferring ``meta.devonthink_uri`` and falling back to
    ``source_uri`` when the entry was registered with a DT identity.
    """
    # Platform gate fires before any branch-specific work so non-darwin
    # users get the documented "macOS-only" message regardless of
    # argument shape. Previously the tumbler branch would open the
    # catalog and resolve the tumbler before checking platform, leaking
    # catalog errors (uninitialized, not-found) ahead of the real
    # diagnostic.
    _require_macos()
    uri = _given_uri(tumbler_or_uuid)
    if not uri:
        if not _TUMBLER_RE.fullmatch(tumbler_or_uuid):
            raise _not_a_reference()
        uri = _resolve_dt_uri_from_tumbler(tumbler_or_uuid)
        if uri is None:
            raise click.ClickException(f"no DEVONthink URI for tumbler {tumbler_or_uuid}")
    subprocess.run(["open", uri], check=True)  # noqa: S603,S607


@click.command("path")
@click.argument("tumbler_or_uuid")
def path_cmd(tumbler_or_uuid: str) -> None:
    """Print the file path of a DEVONthink record, by tumbler or UUID.

    Prints one line, the absolute path, and nothing else on stdout. To look
    at pages of a PDF, read that path with a page range. The file lies inside
    DEVONthink's database: never write, move or rename anything there.
    """
    _require_macos()
    uri, database_file, tumblers = _given_uri(tumbler_or_uuid), "", ()
    if not uri:
        if not _TUMBLER_RE.fullmatch(tumbler_or_uuid):
            raise _not_a_reference()
        entry = _catalog_entry(tumbler_or_uuid)
        tumblers = (tumbler_or_uuid, str(getattr(entry, "tumbler", "") or ""))
        uri = _select_dt_uri_from_entry(entry)
        database_file = "" if uri else database_pdf_of(entry)
        if not (uri or database_file):
            raise click.ClickException(f"no DEVONthink URI for tumbler {tumbler_or_uuid}")
    try:
        _require_running()
        if uri:
            uuid = uri.removeprefix(_DT_SCHEME)
        else:
            uuid = next(iter(dt_mod._dt_uuids_for_path(database_file)), "")
            if not uuid:
                raise click.ClickException(f"no DEVONthink record for the file of tumbler {tumbler_or_uuid}")
        if not _UUID_RE.fullmatch(uuid):
            raise click.ClickException(f"the DEVONthink URI of tumbler {tumbler_or_uuid} is not a DEVONthink record UUID")
        uuid = uuid.upper()  # DEVONthink's own form, and the one the catalog stores
        path, detail = _aspect_readers._devonthink_resolver_default(uuid)
        if path is None:
            raise click.ClickException(f"no file path for DEVONthink record {uuid}: {detail}")
        # Refused before anything about the file is said: a path names the record even in an error.
        if cli_output_posture() == "withhold":
            excluded = dt_mod._dt_record_excluded(uuid)
            if reason := _withheld_reason(uuid, path, excluded=excluded, tumblers=tumblers):
                raise click.ClickException(f"{reason}: its path is not printed under Claude Code. {_FINAL}")
    except (DTNotAvailableError, OSError, subprocess.SubprocessError) as exc:
        raise _ask_failed(exc) from exc
    # A record without a file (a group, a bookmark) reports an empty path or "missing value".
    if not (Path(path).is_absolute() and Path(path).is_file()):
        raise click.ClickException(f"DEVONthink record {uuid} has no file to read")
    click.echo(path)
