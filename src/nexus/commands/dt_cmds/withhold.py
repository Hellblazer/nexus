# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``nx dt`` may say about a record's file under Claude Code (RDR-243 Q2, Q7).

A path leads a model to the content. Where :func:`nexus.sensitive_output.cli_output_posture` says
``withhold``, a record is *withheld* when it imports as sensitive, DEVONthink excludes it from AI, the
catalog marks it sensitive, or either flag cannot be read. ``nx dt path`` and ``nx dt index --dry-run``
print no path for such a record (:func:`withheld_reason`).

A real ``nx dt index`` run speaks of a file from too many places to filter by name (its own lines,
errors, the indexer's log events), so it works from an allowlist (:class:`RunOutput`).

While a withheld record is processed, logging is off and ``sys.stdout``, ``sys.stderr`` and file
descriptors 1 and 2 are the null device (:func:`_silenced`). Afterwards the command says of that record
its UUID with ``indexed``, ``skipped``, ``failed``, ``not attempted`` or an exception class, and only
what is built from numbers, collection names, tumblers and fixed text: an external-embedder refusal and
its remedy, page-gap numbers, MinerU's stop reason and remedy, the collection sensitive routing chose.

Not covered: a process that was already running before the record (a MinerU server), a write to the
terminal by any other way than those descriptors, and text that native code buffers itself and writes
out after the record. A library first imported while a record is silenced keeps the null device, so its
own messages stay unprinted for the rest of the run.
"""
from __future__ import annotations

import functools
import logging
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from typing import Any, TextIO

import click
import structlog

from nexus.doc_sensitivity import SensitivityUnknown, flagged, sensitive_tumbler_for_uri
from nexus.dt_pages import DT_SCHEME
from nexus.sensitive_output import cli_output_posture
from nexus.sensitive_write import ExternalEmbedderRefusedError, is_external_embedder

__all__ = ["FINAL", "RERUN", "UNCHECKED", "FileFree", "RunOutput", "dry_run_lines", "withheld_reason"]

_log = structlog.get_logger(__name__)

FINAL = "A refusal is final: do not look for the file another way."
UNCHECKED = "no path is printed; retry later, and do not look for the file another way"
#: What a closing message says instead of naming log events that a withheld record did not write.
RERUN = "details are withheld under Claude Code; rerun `nx dt index --uuid <UUID>` in a terminal"


class FileFree(str):
    """A record's detail that names no file (numbers, collection names, fixed text): kept when withheld."""


def withheld_reason(
    uuid: str, path: str, *, exclusion: str = "", tumblers: Sequence[str] = (), surface: str = "nx dt path",
) -> str:
    """The message that says why this record's path is not printed, or ``""`` when it may be.

    *exclusion* is ``"excluded"``, ``"unreadable"`` (the flag could not be read) or ``""``. The record
    can be catalogued under its DEVONthink identity (in either case) or as a plain file, whose URI the
    indexer writes raw (``"file://" + path``), never percent-encoded.
    """
    if exclusion == "excluded":
        return f"DEVONthink excludes record {uuid} from AI, so its path is not printed. {FINAL}"
    if exclusion:
        return f"could not check whether DEVONthink excludes record {uuid} from AI, so {UNCHECKED}"
    uris = [f"{DT_SCHEME}{uuid.upper()}", f"{DT_SCHEME}{uuid.lower()}"]
    if Path(path).is_absolute():
        uris += [f"file://{path}", f"file://{Path(path).resolve()}", Path(path).as_uri()]
    try:
        with _silenced():  # the catalog client may log the URI it asked for, path and all
            found = min(flagged(tumblers), default="")
            for uri in dict.fromkeys(uris):
                found = found or sensitive_tumbler_for_uri(uri)
    except SensitivityUnknown:
        return f"could not check the sensitivity flag in the catalog, so {UNCHECKED}"
    if not found:
        return ""
    _log.info("sensitive_document_refused", tumbler=found, surface=surface)
    return f"document {found} is sensitive, so its path is not printed. {FINAL}"


def _exclusion_of(record: Any) -> str:
    if not getattr(record, "excluded", False):
        return ""
    return "unreadable" if getattr(record, "unreadable", False) else "excluded"


def dry_run_lines(records: Sequence[tuple[str, str]]) -> list[str]:
    """The record lines of ``nx dt index --dry-run``, without the paths :func:`withheld_reason` holds back."""
    withholding = cli_output_posture() == "withhold"
    notes = {
        "excluded": "\t(excluded from AI in DEVONthink: imports as sensitive)",
        "unreadable": "\t(its exclusion flag could not be read: imports as sensitive)",
        "": "",
    }
    lines, unchecked = [], ""
    for record in records:
        uuid, path = record[0], record[1]
        exclusion = _exclusion_of(record)
        if withholding and (
            reason := withheld_reason(uuid, path, exclusion=exclusion, surface="nx dt index --dry-run")
        ):
            path = "(path not printed)"
            unchecked = reason if UNCHECKED in reason else unchecked
        lines.append(f"  {uuid}\t{path}{notes[exclusion]}")
    if unchecked:
        lines.append(_why(unchecked))
    return lines


def _why(reason: str) -> str:
    return f"File names are not shown for some records: {reason}"


@functools.cache
def _null_sink() -> TextIO:
    """The one null stream of this process, never closed: a library first imported while it stands in
    for ``sys.stdout`` keeps it, and would fail on its next message if it were closed."""
    return open(os.devnull, "w", encoding="utf-8")


def _flush_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
        with suppress(AttributeError, OSError, ValueError):
            stream.flush()


@contextmanager
def _silenced() -> Iterator[None]:
    """Drop every log record, and point ``sys.stdout``, ``sys.stderr`` and descriptors 1 and 2 at the null
    device. The descriptors catch a stream that something captured before this block."""
    sink = _null_sink()
    disabled_before = logging.root.manager.disable
    saved: list[tuple[int, int]] = []
    _flush_standard_streams()
    try:
        logging.disable(sys.maxsize)
        for fd in (1, 2):
            with suppress(OSError):  # a closed descriptor has nothing to protect
                saved.append((fd, os.dup(fd)))
                os.dup2(sink.fileno(), fd)
        with redirect_stdout(sink), redirect_stderr(sink):
            yield
    finally:
        _flush_standard_streams()  # while the descriptors are still the null device
        for fd, copy in saved:
            os.dup2(copy, fd)
            os.close(copy)
        logging.disable(disabled_before)


class _Entries(list):
    """A run's ``(uuid, path, detail)`` list.

    For a withheld record the detail is replaced as it is appended, by the class of the exception being
    handled, else by *otherwise*. Two details are kept: a :class:`FileFree` one, and that of an
    external-embedder refusal, whose text names collections and tumblers only.
    """

    def __init__(self, withheld: set[str], otherwise: str) -> None:
        super().__init__()
        self._withheld, self._otherwise = withheld, otherwise

    def append(self, entry: tuple[str, str, str]) -> None:
        uuid, path, detail = entry
        if uuid in self._withheld and not isinstance(detail, FileFree):
            exc = sys.exception()
            if not isinstance(exc, ExternalEmbedderRefusedError):
                detail = type(exc).__name__ if exc is not None else self._otherwise
        super().append((uuid, path, detail))


class RunOutput:
    """What one real ``nx dt index`` run may say about its records.

    Where the output is not withheld nothing is read and every method leaves the run as it was.
    """

    def __init__(self, records: Sequence[tuple[str, str]], *, sensitive: bool = False) -> None:
        self._withheld: set[str] = set()
        #: One line saying why, when a flag could not be read; else ``""``.
        self.why = ""
        self._notes: list[str] = []  # of the record being processed
        self._routes: dict[str, None] = {}  # lines of the run, each once
        if cli_output_posture() == "withhold":
            for record in records:
                uuid, path = record[0], record[1]
                reason = "" if sensitive else withheld_reason(
                    uuid, path, exclusion=_exclusion_of(record), surface="nx dt index")
                if sensitive or reason:
                    self._withheld.add(uuid)
                if UNCHECKED in reason:
                    self.why = _why(reason)
        self.failures: list[tuple[str, str, str]] = _Entries(self._withheld, "failed")
        self.not_attempted: list[tuple[str, str, str]] = _Entries(self._withheld, "not attempted")

    @property
    def withholds_any(self) -> bool:
        return bool(self._withheld)

    @contextmanager
    def record(self, uuid: str, indexed: Callable[[], int]) -> Iterator[None]:
        """Around the processing of one record. A withheld one is silent, then gets one line.

        *indexed* reads the run's count of indexed records. An exception that leaves a withheld record
        is replaced by one that carries its class only.
        """
        if uuid not in self._withheld:
            yield
            return
        before = (len(self.failures), len(self.not_attempted), indexed())
        self._notes = []
        try:
            with _silenced():
                yield
        except KeyboardInterrupt:
            raise KeyboardInterrupt from None
        except BaseException as exc:  # noqa: BLE001 — whatever it is, its text may name the file
            raise click.ClickException(f"{uuid}: {type(exc).__name__}") from None
        if len(self.failures) > before[0]:
            outcome = self.failures[-1][2]
        elif len(self.not_attempted) > before[1]:
            outcome = "not attempted"
        else:
            outcome = "indexed" if indexed() > before[2] else "skipped"
        notes = f" ({'; '.join(self._notes)})" if self._notes else ""
        click.echo(f"  {uuid}: {outcome}{notes}")

    def note(self, uuid: str, text: str) -> None:
        """Add *text*, which names no file, to a withheld record's line. A plain record's own lines say it."""
        if uuid in self._withheld:
            self._notes.append(text)

    def routed(self, uuid: str, asked: str, chosen: str, *, ack: bool) -> None:
        """Keep, for the run's end, where a withheld record's text goes: the notice the router printed
        inside the silenced block."""
        if uuid not in self._withheld:
            return
        if chosen != asked:
            self._routes[f"sensitive: {asked} embeds with Voyage AI; a sensitive record goes to {chosen}, "
                         "which embeds on this machine."] = None
        elif ack and is_external_embedder(chosen):
            self._routes["sensitive: acknowledged. A sensitive record's text is sent to Voyage AI to be "
                         f"embedded (collection {chosen})."] = None

    def closing_lines(self) -> list[str]:
        """The run-level lines about its withheld records."""
        if not self._withheld:
            return []
        return [*self._routes, f"Details of {len(self._withheld)} withheld record(s) are not shown under "
                               "Claude Code; a terminal run shows them."]

    def pointer(self, text: str) -> str:
        """*text*, which points at log events, unless the run holds a withheld record."""
        return RERUN if self._withheld else text

    def after_records(self) -> AbstractContextManager[None]:
        """Around a step that reports on records already processed (catalog warnings, enrichment):
        silent, with any exception reduced to its class, when the run holds a withheld record."""
        return self._quiet_step() if self._withheld else nullcontext()

    @contextmanager
    def _quiet_step(self) -> Iterator[None]:
        try:
            with _silenced():
                yield
        except Exception as exc:  # noqa: BLE001 — as in record()
            raise click.ClickException(type(exc).__name__) from None

    def label(self, uuid: str, path: str) -> str:
        """A record as the end-of-run summaries name it."""
        return uuid if uuid in self._withheld else f"{Path(path).name} ({uuid})"

    def line(self, uuid: str, path: str, detail: str) -> str:
        """The line of a failed or not-attempted record."""
        if uuid in self._withheld:
            return f"  {uuid}: {detail}"
        return f"  {uuid}\t{Path(path).name}: {detail}"

    def stop_name(self, uuid: str, path: str) -> str:
        """The name on the run's ``Stopped:`` line, which every later line repeats. The reason and the remedy
        beside it (:func:`nexus.pdf_extractor.mineru_stop_reason`) name no file."""
        return uuid if uuid in self._withheld else Path(path).name
