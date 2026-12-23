# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``nx dt`` may say about a record's file under Claude Code (RDR-243 Q2, Q7).

A path leads a model to the content. Where :func:`nexus.sensitive_output.cli_output_posture` says
``withhold``, a record is *withheld* when it imports as sensitive, DEVONthink excludes it from AI, the
catalog marks it sensitive, or either flag cannot be read. ``nx dt path`` and ``nx dt index --dry-run``
print no path for such a record (:func:`withheld_reason`).

A real ``nx dt index`` run speaks of a file from too many places to filter by name (its own lines,
errors, the indexer's log events), so it works from an allowlist (:class:`RunOutput`): while a withheld
record is processed, every log record is dropped and ``sys.stdout`` and ``sys.stderr`` go to the null
device, and the command says of that record only its UUID with ``indexed``, ``skipped``,
``not attempted`` or an exception class. This covers the command's own process. What a child process or
native code writes to a file descriptor itself is outside it.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import click
import structlog

from nexus.doc_sensitivity import SensitivityUnknown, flagged, sensitive_tumbler_for_uri
from nexus.dt_pages import DT_SCHEME
from nexus.sensitive_output import cli_output_posture

__all__ = ["FINAL", "UNCHECKED", "RunOutput", "dry_run_lines", "withheld_reason"]

_log = structlog.get_logger(__name__)

FINAL = "A refusal is final: do not look for the file another way."
UNCHECKED = "no path is printed; retry later, and do not look for the file another way"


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


@contextmanager
def _silenced() -> Iterator[None]:
    """Drop every log record, and send ``sys.stdout`` and ``sys.stderr`` to the null device."""
    disabled_before = logging.root.manager.disable
    with open(os.devnull, "w", encoding="utf-8") as sink:
        logging.disable(sys.maxsize)
        try:
            with redirect_stdout(sink), redirect_stderr(sink):
                yield
        finally:
            logging.disable(disabled_before)


class _Entries(list):
    """A run's ``(uuid, path, detail)`` list.

    For a withheld record the detail is replaced as it is appended, by the class of the exception being
    handled, else by *otherwise*: nothing an append site wrote about such a record is kept.
    """

    def __init__(self, withheld: set[str], otherwise: str) -> None:
        super().__init__()
        self._withheld, self._otherwise = withheld, otherwise

    def append(self, entry: tuple[str, str, str]) -> None:
        uuid, path, detail = entry
        if uuid in self._withheld:
            exc = sys.exception()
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
        click.echo(f"  {uuid}: {outcome}")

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

    def mineru_stop(self, uuid: str, path: str, exc: Exception, detail: str, remedy: str) -> tuple[str, str, str]:
        """``(name, detail, remedy)`` of the run's ``Stopped:`` line, which every later line repeats."""
        if uuid in self._withheld:
            return uuid, type(exc).__name__, "Run `nx doctor`, then rerun."
        return Path(path).name, detail, remedy
