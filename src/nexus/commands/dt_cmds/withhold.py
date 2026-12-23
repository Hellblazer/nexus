# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``nx dt`` may say about a record's file under Claude Code (RDR-243 Q2, Q7).

A path leads a model to the content, so where :func:`nexus.sensitive_output.cli_output_posture` says
``withhold``, no output names the file of a record DEVONthink excludes from AI or of a document the
catalog marks sensitive, and none where either flag cannot be read. ``nx dt path`` and the
``nx dt index --dry-run`` listing ask :func:`withheld_reason` before printing a path. A real
``nx dt index`` run speaks of a file from many places (its own lines, errors, and the indexer's logs),
so its whole output goes through one filter: :func:`withholds_file_names` installs it, and
:func:`hold_back` tells it which records' names to take out.
"""
from __future__ import annotations

import functools
import io
import logging
import re
import sys
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from urllib.parse import quote

import click
import structlog

from nexus.doc_sensitivity import SensitivityUnknown, flagged, sensitive_tumbler_for_uri
from nexus.dt_pages import DT_SCHEME
from nexus.sensitive_output import cli_output_posture

__all__ = ["FINAL", "UNCHECKED", "dry_run_lines", "hold_back", "withheld_reason", "withholds_file_names"]

_log = structlog.get_logger(__name__)

FINAL = "A refusal is final: do not look for the file another way."
UNCHECKED = "no path is printed; retry later, and do not look for the file another way"

_WITHHELD = "(withheld)"
_META_KEY = "nexus.dt.withheld_names"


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
    lines = []
    for record in records:
        uuid, path = record[0], record[1]
        exclusion = _exclusion_of(record)
        if withholding and withheld_reason(uuid, path, exclusion=exclusion, surface="nx dt index --dry-run"):
            path = "(path not printed)"
        lines.append(f"  {uuid}\t{path}{notes[exclusion]}")
    return lines


class _Names:
    """The file names of the withheld records of one run, and the text filter over them."""

    def __init__(self) -> None:
        self._plain: set[str] = set()
        self._stems: set[str] = set()
        self._pattern: re.Pattern[str] | None = None

    def add(self, path: str) -> None:
        p = Path(path)
        forms = {path, p.name, quote(p.name)}
        if p.is_absolute():
            forms |= {str(p.resolve()), p.as_uri()}
        # A log renders a value with repr(), which escapes what a name may hold.
        self._plain |= {f for form in forms if len(form) > 2 for f in (form, repr(form)[1:-1])}
        if len(p.stem) > 3:
            self._stems.add(p.stem)  # a title is often the file name without its suffix
        alternatives = [re.escape(f) for f in sorted(self._plain, key=len, reverse=True)]
        alternatives += [rf"(?<!\w){re.escape(s)}(?!\w)" for s in sorted(self._stems, key=len, reverse=True)]
        self._pattern = re.compile("|".join(alternatives)) if alternatives else None

    def clean(self, text: str) -> str:
        return self._pattern.sub(_WITHHELD, text) if self._pattern else text


class _Filtered(io.TextIOBase):
    """A text stream that writes to *stream* what *names* leaves of each string.

    It has no ``buffer``, so nothing can write around the filter.
    """

    def __init__(self, stream: Any, names: _Names) -> None:
        self._stream, self._names = stream, names

    encoding = property(lambda self: getattr(self._stream, "encoding", "utf-8"))
    errors = property(lambda self: getattr(self._stream, "errors", "strict"))

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return self._stream.isatty()

    def write(self, text: str) -> int:
        self._stream.write(self._names.clean(text))
        return len(text)

    def flush(self) -> None:
        self._stream.flush()


@contextmanager
def _filtered_output() -> Iterator[_Names]:
    """Filter every log record, and everything written to ``sys.stdout`` or ``sys.stderr``.

    Output a child process or a native library writes to the file descriptor itself does not pass here.
    """
    names = _Names()
    make_record = logging.getLogRecordFactory()

    def filtered_record(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make_record(*args, **kwargs)
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            message = str(record.msg)
        record.msg, record.args = names.clean(message), ()
        if record.exc_info:
            record.exc_text = names.clean("".join(traceback.format_exception(*record.exc_info)).rstrip("\n"))
            record.exc_info = None
        return record

    logging.setLogRecordFactory(filtered_record)
    try:
        with redirect_stdout(_Filtered(sys.stdout, names)), redirect_stderr(_Filtered(sys.stderr, names)):
            yield names
    finally:
        logging.setLogRecordFactory(make_record)


def withholds_file_names(command: Callable[..., None]) -> Callable[..., None]:
    """Decorate a command callback: its output and its errors leave out the names :func:`hold_back` adds."""

    @functools.wraps(command)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        if cli_output_posture() != "withhold":
            return command(*args, **kwargs)
        with _filtered_output() as names:
            click.get_current_context().meta[_META_KEY] = names
            try:
                return command(*args, **kwargs)
            except click.ClickException as exc:
                exc.message = names.clean(exc.message)
                raise
            except Exception as exc:
                said = f"{type(exc).__name__}: {exc}"
                if names.clean(said) == said:
                    raise
                raise click.ClickException(names.clean(said)) from None

    return wrapper


def hold_back(records: Sequence[tuple[str, str]], *, sensitive: bool = False) -> None:
    """Leave the file names of the withheld records out of the current command's output.

    A record is withheld when it imports as *sensitive*, or when :func:`withheld_reason` gives a reason.
    Does nothing, and reads nothing, where the output is not withheld.
    """
    names: _Names | None = click.get_current_context().meta.get(_META_KEY)
    if names is None:
        return
    for record in records:
        uuid, path = record[0], record[1]
        if sensitive or withheld_reason(uuid, path, exclusion=_exclusion_of(record), surface="nx dt index"):
            names.add(path)
