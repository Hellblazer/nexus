# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-yx833, RDR-210; src/nexus
# class: A
"""Census of the client sites that decide something from the engine's mode string
(RDR-210 Technical Design 10, Gap 8, bead nexus-yx833).

A ``dual`` engine reports a third value, so every site that branches on
``"onnx-local"``, ``== "voyage"`` or ``embedding_mode`` has to be reviewed for the
third value. This test finds those sites by AST (so comments and docstrings do not
count) and fails on any file whose count differs from the reviewed list: a new site
is a prompt to review it, not a lint to silence. Non-vacuity: it asserts it found at
least one site.

REPORT MODE (RDR-258 Phase 0 step 5, nexus-2jomg.1). Incident answered: the exact per-file count made each new site a red develop
run (5 in the 2026-09-23..11-23 window, rises of +2 and +3; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4, item 3).
The census now fails only when the total of mode-string sites is above ``ALARM_LINE`` (49: today's 45 sites in 15 files plus 20 days
of growth, above its largest red rise of 3; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 3). Below it each
run prints one report line and lists every file whose count differs from ``REVIEWED``: a new site, a site in a file with no entry,
a site removed, a stale entry. ``REVIEWED`` stays the reported baseline. A file whose reviewed disposition is a bare count still
fails (``test_every_reviewed_file_carries_a_reason``), a defect in the ledger's own text.
"""
from __future__ import annotations

import ast
import warnings
from pathlib import Path

import pytest

from tests import _count_report as count

pytestmark = [pytest.mark.lint, pytest.mark.class_a]

NAME = "mode_string_site_census"
KEY = "sites"
HISTORY_ENV = "NX_MODE_STRING_CENSUS_HISTORY"
#: Sam's line (2026-12-04): the census fails only above it.
ALARM_LINE = 49

SRC = Path(__file__).resolve().parent.parent / "src" / "nexus"

#: file (relative to src/nexus) -> (number of mode-string decision sites, why they are right
#: for a `dual` engine). A disposition per file, not just a count: swapping a reviewed site
#: for a different compare must change a number or a reason a reviewer reads.
REVIEWED: dict[str, tuple[int, str]] = {
    "commands/collection.py": (4, "the orphan finder decides on the engine's embedding_models; the mode string is display only"),
    "commands/daemon.py": (2, "prints /version embedding_mode in nx daemon status; display only, any string"),
    "commands/init.py": (1, "prints the probed embedding_mode; display only"),
    "commands/service_cmd.py": (1, "prints the capabilities embedding_mode; display only"),
    "corpus.py": (4, "the four write-model sites compare local_embed_profile() == 'voyage' (the profile, not an engine mode); counted by the voyage-compare pattern"),
    "daemon/storage_service_daemon.py": (2, "a log field naming onnx-local when no key is plumbed; Phase 3 gates the key plumbing on local_embed_profile() (nexus-wypwq)"),
    "db/http_engine_status.py": (2, "formats the /v1/status mode into one line; the 'voyage' branch picks wording only, dual prints through"),
    "db/http_vector_client.py": (6, "onnx-local keeps the engine-wide memory cap; voyage and dual decide by the collection's model (_collection_is_bge); the memo and probe seeding accept dual"),
    "db/managed_endpoint.py": (5, "the capabilities dataclass carries embedding_mode verbatim; no decision is made on it"),
    "errors.py": (1, "serving_mode is a diagnostic in the profile-mismatch error; the remedy is chosen by the collection's family"),
    "health.py": (8, "the Embedding family doctor row (nexus-wypwq): voyage mode only suppresses the client-profile fallback (the engine serves Voyage whatever the client intends); dual and onnx-local are read against the profile, and the 'voyage' compare is the profile (bge or voyage), not an engine mode; display and warning only. nexus-njn1a added four embedding_mode reads that only render the not-applicable and both-families detail text, and one embedding_mode == 'voyage' that picks the not-applicable reason wording; no decision changes for dual"),
    "mcp_infra.py": (3, "a warm-up probe step named embedding_mode; no decision"),
    "reembed_job.py": (2, "both compare a target MODEL's family (model_family(...) == 'voyage': the billed cap and the plan's cost lines), never the engine's embedding_mode; a dual engine reaches them by the target model it was asked for"),
    "sensitive_write.py": (1, "the one 'voyage' compare is local_embed_profile() (the install's profile this boot, not an engine mode): a sensitive write that would route to the bge sibling is refused when the install embeds with Voyage, since no bge collection exists to route to; a dual engine reports its profile, so the compare reads the same on it (RDR-243 Q3, nexus-rfvyy.6.9)"),
    "search_engine.py": (3, "the threshold gate is embedding_mode() in _THRESHOLD_ENGINE_MODES (voyage and dual; P1.5, nexus-hf29s); _engine_is_dual reads the same embedding_mode() so a model-less name gets no threshold on a dual engine (nexus-ndr0t S3); the rest is the serving_mode diagnostic"),
}


def _sites(tree: ast.AST) -> int:
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and node.value == "onnx-local":
            n += 1
        elif isinstance(node, ast.Compare) and any(
            isinstance(c, ast.Constant) and c.value == "voyage" for c in node.comparators
        ) and any(isinstance(o, (ast.Eq, ast.NotEq)) for o in node.ops):
            n += 1
        elif isinstance(node, ast.Attribute) and node.attr == "embedding_mode":
            n += 1
        elif isinstance(node, ast.Name) and node.id == "embedding_mode":
            n += 1
        elif isinstance(node, ast.Constant) and node.value == "embedding_mode":
            n += 1
        elif isinstance(node, ast.keyword) and node.arg == "embedding_mode":
            n += 1
    return n


def _census() -> dict[str, int]:
    found: dict[str, int] = {}
    for path in sorted(SRC.rglob("*.py")):
        count = _sites(ast.parse(path.read_text(encoding="utf-8")))
        if count:
            found[str(path.relative_to(SRC))] = count
    return found


def _assess(found: dict[str, int], reviewed: dict[str, int], alarm_line: int = ALARM_LINE, env: count.Environment | None = None) -> count.Assessment:
    """The verdict of one run: the live total against Sam's line, the reviewed sum as the baseline, every drifted file a report item."""
    notes = [
        f"file {f}: {reviewed.get(f, 0)} -> {found.get(f, 0)}" + (" (no entry: review it for the `dual` value)" if f not in reviewed else "")
        for f in sorted(found.keys() | reviewed.keys()) if found.get(f, 0) != reviewed.get(f, 0)
    ]
    return count.assess(
        name=NAME, key=KEY, live_total=sum(found.values()), pin=sum(reviewed.values()), alarm_line=alarm_line, notes=notes,
        previous_runs=env.previous if env else (), label=env.label if env else "", unit="mode-string sites",
        context="nexus-yx833, RDR-210 TD10; alarm line RDR-258 Phase 0 step 5",
        directive="Review each new site for the `dual` value (RDR-210 TD10), then update REVIEWED to the live counts above.",
    )


def test_every_mode_string_site_is_on_the_reviewed_list() -> None:
    """Fails only above ``ALARM_LINE``; every change against ``REVIEWED`` is a report item (a new site, an unlisted file, a fall)."""
    found = _census()
    assert found, "census found no mode-string site at all: the scan is vacuous"
    env = count.environment(KEY, HISTORY_ENV)
    outcome = _assess(found, {f: n for f, (n, _why) in REVIEWED.items()}, env=env)
    count.publish(outcome, env, KEY, "mode-string site census", "mode-string-census")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=1)  # tests/_report_mode_plugin.py prints the line again at line start


def test_every_reviewed_file_carries_a_reason() -> None:
    thin = [f for f, (_n, why) in REVIEWED.items() if len(why.strip()) < 25]
    assert not thin, f"a reviewed file needs a disposition, not a bare count: {thin}"
