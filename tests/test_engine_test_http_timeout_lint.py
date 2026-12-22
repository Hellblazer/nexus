# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-9meyc; service/src/test/java
# class: A
"""Ratchets timeout-less ``java.net.http`` use in the engine test tree.

nexus-9meyc. A ``java.net.http`` request with no timeout sits on a socket read
forever. Three engine-suite runs wedged that way on 2026-09-07 and 2026-09-08:
28 minutes in ``TaxonomyCentroidHandlerTest``, about an hour and forty in
``VectorsRepointFunctionsIntegrationTest``, and thirty-plus minutes in a
full-suite pass. Each sat at 0% CPU **holding the shared build lease**, so one
hang blocked every other engine build on the box until an operator jstack'd and
killed it, and each reran clean in seconds or minutes. The whole cost was the
hang.

A timeout does not fix the cause. It converts an unbounded wedge into a test
failure with a stack, which is the difference between a defect someone can
debug and a box someone has to rescue.

**Why a ratchet rather than a ban.** At filing, 44 files built their own client
and there were 123 timeout-less request sites (43 and 120 after migrating
``TaxonomyCentroidHandlerTest``, the file that actually hung, which is what
proves the helper works rather than merely compiles). Rewriting them all in one
change would be a
large mechanical diff across the whole engine test tree, with real regression
risk and no way to review it meaningfully — and it would have to land before
any protection existed at all. The ratchet gives the protection immediately: the
count can fall and never grow, so every new test gets ``TestHttp`` while the
existing ones are migrated as their files are touched for other reasons. That is
the same shape as this repo's raw-SQL gate ceiling.

**This lint is one of three layers and the weakest.** ``TestHttp`` supplies the
timeouts at the source; ``forkedProcessTimeoutInSeconds`` in ``service/pom.xml``
is the backstop that needs no cooperation and is the only one that covers the
third occurrence, where every class had reported and the fork simply never
exited, so no per-request timeout could have caught it.

REPORT MODE (RDR-258 Phase 0 step 5, nexus-2jomg.1). Incident answered: the two exact ceilings made each new bare client or request
a red develop run (3 in the 2026-09-23..11-23 window, 43 and 44 against 41; both counts only fell since 10-07; T2
``nexus/rdr258-phase0-first-report-2026-12-03`` section 4, item 7). Each count now fails only above its line (T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 7): bare clients above ``BARE_CLIENTS_ALARM_LINE`` (44), timeout-less
requests above ``TIMEOUTLESS_ALARM_LINE`` (119), each today's value plus 3, the largest overage a red showed. Below its line each
prints one report line with the move against ``BARE_CLIENTS_BASELINE`` (41) or ``TIMEOUTLESS_BASELINE`` (115); a fall is reported, so
the old slack test is gone. The helper and the surefire backstop tests are not counts and keep failing.
"""

from __future__ import annotations

import re
import warnings
from pathlib import Path

import pytest

from tests import _count_report as count

pytestmark = [pytest.mark.lint, pytest.mark.class_a]

_REPO = Path(__file__).resolve().parents[1]
_TEST_TREE = _REPO / "service" / "src" / "test" / "java"

#: Census taken 2026-09-12, the day the helper and the backstop landed; the BASELINEs are the counts a run reports against: lower
#: them whenever a file is migrated to TestHttp. The ALARM_LINEs are Sam's (2026-12-04): a count fails only above its line, and a
#: failing run means a new test shipped able to wedge the box for half an hour: use ``TestHttp.client()`` / ``TestHttp.request(uri)``.
#: Lowered 2026-09-12 when TupleHandlerWiringTest migrated to TestHttp (nexus-h61dl.4): 43 -> 42 and 120 -> 118.
#: Lowered 2026-10-01 when VectorHandlerUpsertReferenceOnlyTest was rewritten and OwnerlessWriteRefusalTest added on TestHttp
#: (nexus-z0o2p.24). 42 -> 41 and 118 -> 116.
BARE_CLIENTS_BASELINE = 41
TIMEOUTLESS_BASELINE = 115  # the first report counted 116 on 3cd082e234; the tree counts 115 here, and Sam's line stays 119
BARE_CLIENTS_ALARM_LINE = 44
TIMEOUTLESS_ALARM_LINE = 119
BARE_NAME = "engine_test_http_timeout_bare_clients"
TIMEOUTLESS_NAME = "engine_test_http_timeout_timeoutless_requests"
BARE_HISTORY_ENV = "NX_ENGINE_HTTP_TIMEOUT_BARE_HISTORY"
TIMEOUTLESS_HISTORY_ENV = "NX_ENGINE_HTTP_TIMEOUT_REQUESTS_HISTORY"

_BARE_CLIENT = re.compile(r"HttpClient\.newHttpClient\(\)")
_REQUEST_BUILDER = re.compile(r"HttpRequest\.newBuilder")
# Builder.timeout(Duration) supplies a deadline; HttpRequest.timeout() only reads it.
# The possessive repeat keeps skipped whitespace and comments out of the argument.
_TIMEOUT_SETTER = re.compile(
    r"\.\s*timeout\s*\("
    r"(?=(?:\s+|/\*[\s\S]*?\*/|//[^\r\n]*)*+[^)\s])"
)


def _java_files() -> list[Path]:
    return sorted(_TEST_TREE.rglob("*.java"))


def _counts() -> tuple[int, int, dict[str, int]]:
    """(bare clients, timeout-less request sites, per-file bare-client counts)."""
    bare = 0
    builders = 0
    timeouts = 0
    per_file: dict[str, int] = {}
    for path in _java_files():
        src = path.read_text(encoding="utf-8", errors="replace")
        n_bare = len(_BARE_CLIENT.findall(src))
        if n_bare:
            per_file[str(path.relative_to(_REPO))] = n_bare
        bare += n_bare
        builders += len(_REQUEST_BUILDER.findall(src))
        timeouts += len(_TIMEOUT_SETTER.findall(src))
    return bare, max(0, builders - timeouts), per_file


def _assess(name: str, live: int, baseline: int, alarm_line: int, unit: str, directive: str,
            env: count.Environment | None = None) -> count.Assessment:
    """One count's verdict: *live* against Sam's line, *baseline* as the pin, the move (a rise or a fall) as the report item."""
    return count.assess(
        name=name, key=name, live_total=live, pin=baseline, alarm_line=alarm_line, unit=unit,
        notes=count.moves("count", {name: live}, {name: baseline}), previous_runs=env.previous if env else (),
        label=env.label if env else "", context="nexus-9meyc; alarm line RDR-258 Phase 0 step 5", directive=directive,
    )


def _settle(name: str, history_env: str, live: int, baseline: int, alarm_line: int, unit: str, directive: str) -> None:
    assert _java_files(), "no engine test file found: the scan is vacuous"
    env = count.environment(name, history_env)
    outcome = _assess(name, live, baseline, alarm_line, unit, directive, env)
    count.publish(outcome, env, name, unit, "engine-http-timeout-lint")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=1)  # tests/_report_mode_plugin.py prints the line again at line start


def test_bare_http_clients_are_within_their_alarm_line() -> None:
    """A client with no connectTimeout can park forever on a socket read, holding the shared build lease (three runs wedged that way
    for 28 min, ~1h40 and 30+ min). Fails only above ``BARE_CLIENTS_ALARM_LINE``; a rise or a fall is a report item."""
    bare, _, per_file = _counts()
    _settle(BARE_NAME, BARE_HISTORY_ENV, bare, BARE_CLIENTS_BASELINE, BARE_CLIENTS_ALARM_LINE, "bare HttpClient.newHttpClient() sites",
            f"Use TestHttp.client(). Top files: {sorted(per_file.items(), key=lambda kv: -kv[1])[:5]}")


def test_timeoutless_requests_are_within_their_alarm_line() -> None:
    """Fails only above ``TIMEOUTLESS_ALARM_LINE``; a rise or a fall is a report item."""
    _, timeoutless, _ = _counts()
    _settle(TIMEOUTLESS_NAME, TIMEOUTLESS_HISTORY_ENV, timeoutless, TIMEOUTLESS_BASELINE, TIMEOUTLESS_ALARM_LINE,
            "timeout-less HttpRequest builder sites",
            "Use TestHttp.request(uri), which applies the timeout so a caller cannot forget it: a timeout-less request is what "
            "wedged TaxonomyCentroidHandlerTest for 28 minutes.")


def test_the_helper_exists_and_sets_both_timeouts() -> None:
    """The lint is only half a remedy without somewhere to send people."""
    helper = _TEST_TREE / "dev" / "nexus" / "service" / "TestHttp.java"
    assert helper.is_file(), "TestHttp.java is missing — the lint points nowhere"
    src = helper.read_text(encoding="utf-8")
    assert "connectTimeout(" in src, "TestHttp.client() must set a connect timeout"
    assert ".timeout(REQUEST_TIMEOUT)" in src, (
        "TestHttp.request() must apply the per-request timeout — that is the whole "
        "point of routing callers through it"
    )


def test_the_surefire_backstop_is_wired() -> None:
    """The layer that needs no cooperation, and the only one covering occurrence 3.

    The third hang was NOT a request read: every class had reported and the fork
    never exited. No per-request timeout could have caught it, so the fork
    timeout is not redundant with the other two layers.
    """
    pom = (_REPO / "service" / "pom.xml").read_text(encoding="utf-8")
    assert "forkedProcessTimeoutInSeconds" in pom, (
        "service/pom.xml has no forkedProcessTimeoutInSeconds — a wedged fork can "
        "again hold the shared build lease indefinitely (nexus-9meyc)"
    )
