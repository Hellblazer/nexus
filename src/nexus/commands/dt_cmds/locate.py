# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nx dt open`` and ``nx dt path``: the verbs that take one record reference, a tumbler or a DEVONthink UUID.

``path`` exists so a reader that takes a file path (an agent's file-read tool with a page range,
for one) can look at the pages of an indexed PDF where it lies, inside DEVONthink's database
package. It only reads.

``nexus.commands.dt`` registers both verbs on the ``nx dt`` group.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import click
import structlog

import nexus.aspect_readers as _aspect_readers
import nexus.devonthink as dt_mod
from nexus.devonthink import DTNotAvailableError, _is_darwin
from nexus.doc_sensitivity import SensitivityUnknown, is_sensitive, sensitive_tumbler_for_uri
from nexus.sensitive_output import cli_output_posture

_log = structlog.get_logger(__name__)

_DT_SCHEME = "x-devonthink-item://"

# DT records use canonical 8-4-4-4-12 hex UUIDs; tumblers are
# dot-separated decimal numbers (e.g. ``1.2.3``). The two shapes are
# disjoint — UUIDs have hyphens, tumblers have dots — so a single regex
# pair classifies the argument unambiguously.
_UUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$",
)
_TUMBLER_RE = re.compile(r"^\d+(\.\d+)+$")


def _select_dt_uri_from_entry(entry: object) -> str | None:
    """Pick the ``x-devonthink-item://`` URI off a catalog entry.

    Pure function over an entry-shaped object (anything exposing
    ``meta`` and ``source_uri``). Resolution order mirrors the
    substrate at ``catalog._resolve_via_devonthink``:

    1. ``meta.devonthink_uri`` if it starts with ``x-devonthink-item://``
       (the canonical reverse-lookup recorded on entries that came in
       via DEVONthink, e.g. anything indexed via ``nx dt index``).
    2. ``source_uri`` if it starts with ``x-devonthink-item://``
       (entries registered with a DT identity from the start).
    3. ``None`` otherwise — caller decides how to surface this.

    Extracted from :func:`_resolve_dt_uri_from_tumbler` so the
    selection rule is unit-testable without standing up a Catalog
    fixture.
    """
    meta = getattr(entry, "meta", {}) or {}
    if isinstance(meta, dict):
        dt_uri = meta.get("devonthink_uri", "")
        if isinstance(dt_uri, str) and dt_uri.startswith(_DT_SCHEME):
            return dt_uri
    source_uri = getattr(entry, "source_uri", "")
    if isinstance(source_uri, str) and source_uri.startswith(_DT_SCHEME):
        return source_uri
    return None


def _resolve_dt_uri_from_tumbler(tumbler: str) -> str | None:
    """Return the ``x-devonthink-item://`` URI for a tumbler, or
    ``None`` when the entry exists but carries no DT URI.

    Catalog plumbing only — the URI-selection rule lives in
    :func:`_select_dt_uri_from_entry`.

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
        return _select_dt_uri_from_entry(entry)
    finally:
        # CatalogDB owns the SQLite connection + WAL lock; close it
        # explicitly so back-to-back CliRunner invocations (and any
        # future in-process callers) don't leak the write lock until
        # GC. Existing nx catalog commands rely on process-exit cleanup
        # which is fine for one-shot CLI but not for in-process reuse.
        cat.close()


def _dt_uri_for(tumbler_or_uuid: str) -> str:
    """The ``x-devonthink-item://`` URI the argument names.

    A UUID is converted directly (no catalog read); a tumbler is resolved through the catalog.
    """
    if _UUID_RE.match(tumbler_or_uuid):
        return f"{_DT_SCHEME}{tumbler_or_uuid}"
    if _TUMBLER_RE.match(tumbler_or_uuid):
        uri = _resolve_dt_uri_from_tumbler(tumbler_or_uuid)
        if uri is None:
            raise click.ClickException(f"no DEVONthink URI for tumbler {tumbler_or_uuid}")
        return uri
    raise click.ClickException(
        "argument is neither a tumbler (e.g. 1.2.3) nor a UUID "
        "(e.g. 8EDC855D-213F-40AD-A9CF-9543CC76476B).",
    )


def _require_macos() -> None:
    if not _is_darwin():
        raise click.ClickException("DEVONthink integration is macOS-only")


def _ask_failed(exc: Exception) -> click.ClickException:
    detail = (getattr(exc, "stderr", None) or "").strip() or str(exc)
    return click.ClickException(f"could not ask DEVONthink: {detail}")


def _record_file(uuid: str) -> str:
    """The absolute path of the record's file, read from DEVONthink's ``path`` property."""
    try:
        # Asked first because `tell application` would launch DEVONthink.
        if not dt_mod._dt_is_running():
            raise click.ClickException("DEVONthink is not running. Open it and retry.")
        path, detail = _aspect_readers._devonthink_resolver_default(uuid)
    except (DTNotAvailableError, OSError, subprocess.SubprocessError) as exc:
        raise _ask_failed(exc) from exc
    if path is None:
        raise click.ClickException(f"no file path for DEVONthink record {uuid}: {detail}")
    # A record without a file (a group, a bookmark) reports an empty path or "missing value".
    if not (Path(path).is_absolute() and Path(path).is_file()):
        raise click.ClickException(f"DEVONthink record {uuid} has no file to read (it reports {path!r})")
    return path


def _refuse_withheld(uuid: str, path: str, tumbler: str) -> None:
    """Under Claude Code, refuse the path of a record whose content must not reach a model (RDR-243 Q2, Q7).

    The path is a way to the content: whoever gets it can read the file into the model. So a record
    DEVONthink excludes from AI, and a document the catalog marks sensitive, are refused, and so is
    one whose flag cannot be read. In a terminal the path prints.
    """
    if cli_output_posture() != "withhold":
        return
    try:
        excluded = dt_mod._dt_record_excluded(uuid)
    except (DTNotAvailableError, OSError, subprocess.SubprocessError) as exc:
        raise _ask_failed(exc) from exc
    if excluded:
        raise click.ClickException(
            f"DEVONthink excludes record {uuid} from AI: its path is not printed under Claude Code",
        )
    # The record can be catalogued under its DEVONthink identity (in either case) or as a plain file.
    uris = (f"{_DT_SCHEME}{uuid}", f"{_DT_SCHEME}{uuid.lower()}", Path(path).as_uri())
    try:
        found = tumbler if is_sensitive(tumbler) else ""
        for uri in uris:
            found = found or sensitive_tumbler_for_uri(uri)
    except SensitivityUnknown as exc:
        raise click.ClickException(f"{exc}: the path is not printed under Claude Code") from exc
    if found:
        _log.info("sensitive_document_refused", tumbler=found, surface="nx dt path")
        raise click.ClickException(
            f"document {found} is sensitive: its path is not printed under Claude Code",
        )


@click.command("open")
@click.argument("tumbler_or_uuid")
def open_cmd(tumbler_or_uuid: str) -> None:
    """Open a record in DEVONthink by tumbler or UUID.

    A UUID-shaped argument (``8-4-4-4-12`` hex) is converted directly
    to ``x-devonthink-item://<UUID>`` — no catalog hit, no osascript.
    A tumbler (e.g. ``1.2.3``) is resolved through the catalog,
    preferring ``meta.devonthink_uri`` and falling back to
    ``source_uri`` when the entry was registered with a DT identity.
    """
    # Platform gate fires before any branch-specific work so non-darwin
    # users get the documented "macOS-only" message regardless of
    # argument shape. Previously the tumbler branch would open the
    # catalog and resolve the tumbler before checking platform, leaking
    # catalog errors (uninitialized, not-found) ahead of the real
    # diagnostic.
    _require_macos()
    subprocess.run(["open", _dt_uri_for(tumbler_or_uuid)], check=True)  # noqa: S603,S607


@click.command("path")
@click.argument("tumbler_or_uuid")
def path_cmd(tumbler_or_uuid: str) -> None:
    """Print the file path of a DEVONthink record, by tumbler or UUID.

    Prints one line, the absolute path, and nothing else on stdout. To look
    at pages of a PDF, read that path with a page range. The file lies inside
    DEVONthink's database: never write, move or rename anything there.
    """
    _require_macos()
    # Upper case is DEVONthink's own form, and the one the catalog stores.
    uuid = _dt_uri_for(tumbler_or_uuid).removeprefix(_DT_SCHEME).upper()
    if not _UUID_RE.match(uuid):
        raise click.ClickException(f"{uuid!r} (from {tumbler_or_uuid}) is not a DEVONthink record UUID")
    path = _record_file(uuid)
    _refuse_withheld(uuid, path, tumbler_or_uuid if _TUMBLER_RE.match(tumbler_or_uuid) else "")
    click.echo(path)
