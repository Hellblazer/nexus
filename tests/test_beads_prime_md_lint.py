# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: docs
# guards: nexus-cnzei.2; .beads
# class: A
"""``.beads/PRIME.md`` overrides the beads plugin's bundled ``bd prime``
output for this repo (nexus-cnzei.2 item 4).

Installed ``bd`` (Homebrew 1.0.5) resolves ``.beads/PRIME.md`` relative to
cwd BEFORE any global default, and REPLACES the whole ``bd prime`` output.
So a worktree or a fresh clone only gets this override if the file is
actually committed, not merely present in one developer's checkout
(``.beads/.gitignore`` does not exclude it). Without this file, the
plugin's bundled prime text tells the model "Do NOT use MEMORY.md files",
shows a bare ``git add . && git commit`` example, and defaults to a
conservative no-commit/no-push posture that contradicts this repo's
AGENTS.md workflow and the T2/auto-memory split Sam ruled on 2026-09-13
(memory_get project=nexus title=bd-prime-analysis-2026-09-13).

This is a static-content lint, not a `bd` behavior test: it does not shell
out to `bd prime` (that would pin a specific installed `bd` version's
lookup semantics, which have already drifted once between 1.0.5 and
1.2.x, see the T2 record above). It only asserts the FILE ITSELF is
present, tracked, small, and free of the specific wrong content the
plugin default carries.

REPORT MODE (RDR-258 Phase 0 step 5, nexus-2jomg.1). The byte budget keeps its number: ``_MAX_BYTES`` (1024) is Sam's line (2026-12-04,
line 19, "the existing ceiling, no edit"; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``), and the file fails only above it.
Each run prints one report line against ``_BASELINE_BYTES`` (the file's size when the line was set), so an edit that moves the size
is a report item below the line (no red run in the 2026-09-23..11-23 window; the file was last edited 09-13; T2
``nexus/rdr258-phase0-first-report-2026-12-03`` section 4, item 19). The module joined the lint bucket so the line reaches the log
the lint-leg reader fetches. The other tests (the file exists, is tracked, restates no git command, repeats no wrong claim) are not
counts and keep failing.
"""
from __future__ import annotations

import subprocess
import warnings
from pathlib import Path

import pytest

from tests import _count_report as count

pytestmark = pytest.mark.lint

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PRIME_MD = PROJECT_ROOT / ".beads" / "PRIME.md"

NAME = "beads_prime_md_lint"
KEY = "bytes"
HISTORY_ENV = "NX_BEADS_PRIME_MD_HISTORY"
#: Well under the plugin's own bundled default (6.5 KB) and small enough
#: that nobody is tempted to restate a workflow instead of pointing at it.
#: Sam's line: the file fails only above it.
_MAX_BYTES = 1024
_BASELINE_BYTES = 992


def test_prime_md_exists() -> None:
    assert PRIME_MD.exists(), (
        ".beads/PRIME.md is missing -- without it, every session in this "
        "repo gets the beads plugin's bundled bd prime text instead "
        "(nexus-cnzei.2 item 4)"
    )


def test_prime_md_is_git_tracked() -> None:
    """A committed file, not one developer's untracked convenience. A
    fresh clone or an isolation worktree resolves ``.beads/PRIME.md``
    relative to ITS OWN cwd, so an untracked file helps only the checkout
    that created it."""
    result = subprocess.run(
        ["git", "-C", str(PROJECT_ROOT), "ls-files", "--error-unmatch", ".beads/PRIME.md"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, (
        f".beads/PRIME.md exists but is not git-tracked: {result.stderr}"
    )


def _assess(size: int, alarm_line: int = _MAX_BYTES, env: count.Environment | None = None) -> count.Assessment:
    """The verdict of one run: the file's size against Sam's line, ``_BASELINE_BYTES`` as the pin, a move as the report item."""
    return count.assess(
        name=NAME, key=KEY, live_total=size, pin=_BASELINE_BYTES, alarm_line=alarm_line, unit="bytes",
        notes=count.moves("file", {".beads/PRIME.md": size}, {".beads/PRIME.md": _BASELINE_BYTES}),
        previous_runs=env.previous if env else (), label=env.label if env else "", context="nexus-cnzei.2; alarm line RDR-258 Phase 0 step 5",
        directive="This file replaces the plugin's ENTIRE bd prime output every session; keep it a pointer, not a restated workflow. "
        "Set _BASELINE_BYTES to the new size once reviewed.",
    )


def test_prime_md_stays_within_its_byte_alarm_line() -> None:
    """Fails only above ``_MAX_BYTES``; a size that moved against ``_BASELINE_BYTES`` is a report item."""
    env = count.environment(KEY, HISTORY_ENV)
    outcome = _assess(PRIME_MD.stat().st_size, env=env)
    count.publish(outcome, env, KEY, "beads PRIME.md size", "beads-prime-md")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=1)  # tests/_report_mode_plugin.py prints the line again at line start


def test_prime_md_does_not_repeat_the_plugin_defaults_wrong_claims() -> None:
    """The specific wrong claims the plugin's bundled default makes,
    per the 2026-09-13 analysis: no MEMORY.md prohibition, no bd remember
    endorsement, no emoji."""
    text = PRIME_MD.read_text(encoding="utf-8")
    assert "Do NOT use MEMORY.md" not in text
    assert "bd remember" not in text or "not used" in text.lower()
    assert text.isascii(), (
        ".beads/PRIME.md contains a non-ASCII character (emoji included)"
    )
