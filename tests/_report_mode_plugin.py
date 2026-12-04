# SPDX-License-Identifier: AGPL-3.0-or-later
"""Put the report-mode value lines of a pytest check where the CI log reader and the Actions UI can see them (RDR-258, nexus-2jomg.1).

A check that runs inside a blocking job (the collection-name parse census is one: ``test-lint``) reports its value line as a
pytest warning, and pytest prints a warning indented, inside a warnings summary a reader has to go and find. At the end of the
run, on the controller only, this plugin takes every warning that carries a report line (``tests/_report_mode.py``'s format)
and writes it again at the start of a line, with a ``::warning::`` annotation after it when the verdict is not ``ok``.
``scripts/check_review.py`` reads the line from that job's log. A warning that is not a report line is left alone.

Standard library, ``structlog`` and ``tests._report_mode`` only.
"""
from __future__ import annotations

import re

import structlog

from tests import _report_mode as rm

_log = structlog.get_logger(__name__)


#: A report line inside a formatted warning: pytest's ``WarningReport.message`` is ``<path>:<line>: <Category>: <text>``, so the line
#: follows a prefix, and the notes below it (indented) never match.
_EMBEDDED = re.compile(r"(\w+ value=-?\d+ baseline=\S+ .* alarm_line=\S+ verdict: (?:ok|report|fail))\s*$")


def report_lines(warning_messages: list[str]) -> list[str]:
    """The lines to print: for each warning that carries a report line, that line, then its annotation unless ``ok``."""
    out: list[str] = []
    for message in warning_messages:
        for raw in message.splitlines():
            found = _EMBEDDED.search(raw)
            fields = rm.parse_report_line(found.group(1)) if found else None
            if fields is None:
                continue
            out.append(found.group(1))
            if fields["verdict"] != rm.OK:
                out.append(rm.warning_line(fields["name"].replace("_", "-"), found.group(1)))
            break
    return out


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """A reporting aid, never a gate: an exception of its own is logged and swallowed, so it cannot change pytest's exit status."""
    if hasattr(config, "workerinput"):
        return
    try:
        messages = [str(getattr(rep, "message", "")) for rep in terminalreporter.stats.get("warnings", [])]
        for line in report_lines(messages):
            terminalreporter.write_line(line)
    except Exception:  # noqa: BLE001 - see the docstring
        _log.exception("report_mode_plugin_failed")
