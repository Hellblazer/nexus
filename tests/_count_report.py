# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared half of a numeric check that runs inside a blocking pytest job and has an alarm line (RDR-258 Phase 0 step 5, nexus-2jomg.1).

A check built on it fails only when its count is above the alarm line and reports every other change against its baseline
(the pin). Each run builds one line in the shared report format (``tests/_report_mode.py``), lists the changes it found, appends
both to the job summary (``$GITHUB_STEP_SUMMARY``) and to a history file when the check's own environment variable names one,
and the test emits the line as a ``UserWarning``, which ``tests/_report_mode_plugin.py`` prints again at line start with a
``::warning::`` annotation. ``scripts/check_review.py`` reads the line from the lint legs' log, or the class-A report job's for a check marked ``class_a``. The collection-name parse census
(``tests/_collection_name_census_report.py``) and the host-harness scratch-scope lint use it; each keeps its own counting, its own
pins and its own line.

Standard library and ``tests._report_mode`` only.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from tests import _report_mode as rm

SUMMARY_ENV = "GITHUB_STEP_SUMMARY"
LABEL_ENV = "GITHUB_SHA"


@dataclass(frozen=True)
class Assessment:
    name: str
    value: int
    baseline: int
    alarm_line: int
    verdict: str
    line: str
    notes: tuple[str, ...]
    runs: tuple[dict, ...] = ()
    unit: str = "sites"
    context: str = ""
    directive: str = ""

    @property
    def failed(self) -> bool:
        return self.verdict == rm.FAIL

    def report(self) -> str:
        """The report line, then every change the run found, one per line."""
        return "\n  ".join((self.line, *self.notes))

    def failure(self) -> str:
        """What a failing run says: the check, the line, how far over, what changed, and what to do."""
        over = self.value - self.alarm_line
        return (
            f"{self.name}: {self.value} {self.unit} is {over} above the alarm line {self.alarm_line} "
            f"(baseline {self.baseline}, {rm.signed(self.value - self.baseline)}{'; ' + self.context if self.context else ''}).\n  "
            + self.report() + ("\n" + self.directive if self.directive else "")
        )


def moves(kind: str, live: Mapping[str, int], pinned: Mapping[str, int]) -> list[str]:
    return [
        f"{kind} {key}: {pinned.get(key, 0)} -> {live.get(key, 0)}"
        for key in sorted(live.keys() | pinned.keys())
        if live.get(key, 0) != pinned.get(key, 0)
    ]


def assess(
    *, name: str, key: str, live_total: int, pin: int, alarm_line: int, notes: Iterable[str] = (),
    previous_runs: Sequence[dict] = (), label: str = "", unit: str = "sites", context: str = "", directive: str = "",
) -> Assessment:
    """The verdict and the report of one run. ``fail`` only when *live_total* is above *alarm_line*; ``report`` when *notes*
    (the changes against the baseline, built by the caller) is not empty; ``ok`` when it is."""
    rm.check_alarm(alarm_line, "alarm_line", floor=pin, floor_name="the pin")
    found = tuple(notes)
    verdict = rm.FAIL if live_total > alarm_line else rm.REPORT if found else rm.OK
    runs = rm.with_run(list(previous_runs), label, **{key: live_total})
    line = rm.report_line(name, key, live_total, pin, alarm_line, verdict, runs)
    return Assessment(name, live_total, pin, alarm_line, verdict, line, found, tuple(runs), unit, context, directive)


@dataclass(frozen=True)
class Environment:
    """Where this run records itself, read from the environment: the history (off unless named), the job summary, the label."""
    history: Path | None
    summary: Path | None
    label: str
    previous: tuple[dict, ...]


def environment(key: str, history_env: str, environ: Mapping[str, str] | None = None) -> Environment:
    env = os.environ if environ is None else environ
    history = Path(env[history_env]) if env.get(history_env) else None
    summary = Path(env[SUMMARY_ENV]) if env.get(SUMMARY_ENV) else None
    return Environment(history, summary, env.get(LABEL_ENV, ""), tuple(rm.load_history(history, (key,))))


def publish(outcome: Assessment, env: Environment, key: str, heading: str, tag: str, out: TextIO | None = None) -> None:
    """Append this run to the job summary and write the history. Neither can fail the check (``rm.record``)."""
    markdown = rm.summary_markdown(heading, [outcome.line, *outcome.notes], key, list(outcome.runs))
    rm.record(env.history, env.summary, list(outcome.runs), markdown, sys.stderr if out is None else out, tag=tag)
