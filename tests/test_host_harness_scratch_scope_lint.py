# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-8tnz2; scripts,src/nexus/mcp/core.py,tests/e2e/index-throughput-bench/run.sh
# class: A
"""Repo-wide lint: every host-run harness that indexes or stores into a
service is on an exact, reviewed allowlist naming WHY it is safe
(nexus-8tnz2).

PROBLEM (T2 ``nexus/catalog-cleanup-2026-08-03-executed-and-prevention``
[21385] item 3, prevention doctrine unbuilt until this lint): benchmark/
gate debris lands in the production tenant and nothing at write time keeps
it out. Live 2026-08-28 (``collection_list``, read-only): 13
``code__test-repo-<hex>__voyage-code-3__v1`` collections (1 doc each),
``docs__hotfix_smoke``, ``docs__local_smoketest_336``, ``knowledge__val530``,
``docs__1-2188`` (2,828 docs; owner ``1.2188`` does not exist) -- all with
zero catalog owner/documents. ``nx catalog doctor`` already classifies this
population as ``t3_orphans``; nothing at write time keeps it from
recurring.

THE CENSUS (nexus-8tnz2 developer audit, 2026-08-28, extended in the
fix-round after code-review-expert / substantive-critic round 1: full
per-file table in the bead's hand-back): every ``nx index`` / ``nx
store`` / ``nx collection`` / ``store_put`` / ``nexus.mcp.core`` site
across every TRACKED SHELL (``.sh``) AND PYTHON (``.py``) file under
``tests/e2e/**`` and ``scripts/**`` falls into one of five already-safe
shapes -- NOT ONE of the 34 files found needed a new provisioning
mechanism:

  READ-ONLY       ``nx collection list`` / ``nx store list``, or an
                   ``operator_*`` / ``nx_answer`` MCP tool call -- no
                   catalog/T3 write path exists to land debris through.
                   All 10 ``operator_*`` tools carry ``readOnlyHint``
                   (src/nexus/mcp/core.py); ``nx_answer``'s only write is
                   a T2 ``nx_answer_runs`` telemetry row, not catalog/T3
                   debris.
  CONTAINER       runs INSIDE a throwaway Docker container that
                   provisions its own bundled PG/engine fresh per run (the
                   migration-rehearsal ``rehearse_*.sh`` family), each
                   with its own header comment saying so -- the same
                   isolation class ``test_nx_init_autostart_collision_lint
                   .py``'s ``CONTAINER_ALLOWLIST`` already recognizes for
                   the launchd/systemd-domain hazard. No shared/production
                   tenant is reachable from inside the container at all.
  NX_LOCAL+SANDBOX forces ``NX_LOCAL=1`` (no cloud tenant concept exists in
                   local mode at all) or an isolated ``NEXUS_CONFIG_DIR``/
                   ``$HOME`` under a scratch directory that is not the
                   operator's real config -- including an IN-FILE guard
                   (``scripts/validate/01-mcp-core.py``'s
                   ``_refuse_unless_sandboxed()``) for a file that calls
                   MCP tools directly in-process and is independently
                   ``__main__``-runnable, where reliance on an invoker's
                   env alone was the exact gap fix-round CRITICAL 1 named.
  MARKER+SNAPSHOT  the one harness that DELIBERATELY targets the
                   operator's live cloud service (the throughput bench):
                   marker-scoped owner names (``BENCH_MARKER="benchidx-"``),
                   a before/after ``nx collection list`` snapshot, and
                   EXIT-time teardown that deletes every marker-scoped
                   survivor.
  PROSE-ONLY       a docstring/comment/print()-suggested-command mentioning
                   one of these verbs, never executed by the file itself.

Because every EXISTING site is already safe, there is no shared preamble
to build or source (a first draft of this bead built
``tests/e2e/lib/scratch_tenant.sh`` before this census came back --
DEVIATION, reverted: a mechanism with zero consumers is preventive scope
beyond the evidence). ``ALLOWLIST`` below is therefore not an escape
hatch from a stricter default -- it IS the enforcement: every matched
line must be a NAMED, exact-counted entry, so a NEW site outside it fails
loudly rather than silently joining a population nothing is watching.

A future site that genuinely needs the operator's live service has TWO
conforming routes, named in the failure directive below:

  1. Self-provision an engine and mint its own tenant: ``POST
     <engine>/v1/tenants/create`` under the boot bearer (operator-only;
     TokenAdminHandler.java) -- the ``tests/_engine_substrate.py``
     ``mint_test_tenant`` precedent, or the ``local-service-gate.sh``
     self-provisioned-service-plus-fixture-minted-tenant precedent.
  2. The throughput bench's MARKER+SNAPSHOT shape: a marker-scoped owner
     name, a before/after ``nx collection list`` assertion, and
     EXIT-time teardown of every marker-scoped survivor.

A NEW site outside the ledger, or an EXISTING allowlisted file whose
match count changed, fails loudly by exact file:line -- never a silent
pass. Deliberately dumb (regex, per line), matching the template
(``test_nx_init_autostart_collision_lint.py``)'s own stated philosophy:
the goal is a tripwire that cannot be silently satisfied, not a shell
parser -- a line that merely MENTIONS one of these verbs inside an echo/
label string still counts as a "site" needing a reviewed, named entry.

REPORT MODE (RDR-258 Phase 0 step 5, nexus-2jomg.1). Incident answered: the exact count made each site a red develop run (8 in
the 2026-09-23..11-23 window, rises of +1 to +3; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4). The count check
now fails only when the total of host-harness sites is above ``ALARM_LINE`` (140: today's 120 sites in 42 files plus 20; T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``). Below it each run prints one report line and lists every file whose
live count differs from its ledger entry: a new site in a reviewed file, a site in a file with NO entry (listed as ``no entry:
needs a named reason``, with the entry line to add; about 20 of the window's additions were new-file keys), a site removed with
or without its entry, a stale entry. ``ALLOWLIST`` stays the reported baseline. One guard on a real defect in the ledger's own
text keeps failing whatever the count: an entry whose pasted placeholder reason was never filled in.
"""
from __future__ import annotations

import re
import subprocess
import warnings
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests import _count_report as count

pytestmark = [pytest.mark.lint, pytest.mark.class_a]

REPO_ROOT = Path(__file__).resolve().parent.parent

NAME = "host_harness_scratch_scope_lint"
KEY = "sites"
HISTORY_ENV = "NX_HOST_HARNESS_LINT_HISTORY"
#: Sam's line (2026-12-04): the count check fails only above it.
ALARM_LINE = 140

#: `nx index`, `nx store`, `nx collection` (bare or via this repo's `_nx`
#: HOME-swap wrapper form -- same wrapper the nexus-d5yu5 lint scans
#: identically to the bare form, since a wrapped HOME changes nothing about
#: which tenant a write lands in either); the `store_put` MCP tool name
#: (as invoked via a `claude_prompt`-driven live session, a direct Python
#: `store_put(...)` call, or a shell function of that name); and a direct
#: `nexus.mcp.core` reference (nexus-8tnz2 fix-round CRITICAL 1 -- a
#: qualified `nexus.mcp.core.<other_write_tool>(...)` call would carry
#: "nexus.mcp.core" without the bare name "store_put" appearing at all).
#: Scanned identically across shell (`.sh`) AND Python (`.py`) sources --
#: the ORIGINAL scan globbed `*.sh` only, which missed two real in-process
#: MCP-tool call sites entirely (scripts/validate/01-mcp-core.py,
#: scripts/spikes/spike_rdr089_delos.py -- see ALLOWLIST/DEVIATION below).
_NX_INDEX_RE = re.compile(r"(?<![\w])_?nx\s+index(?=\s|$)")
_NX_STORE_RE = re.compile(r"(?<![\w])_?nx\s+store(?=\s|$)")
_NX_COLLECTION_RE = re.compile(r"(?<![\w])_?nx\s+collection(?=\s|$)")
_STORE_PUT_RE = re.compile(r"\bstore_put\b")
_NEXUS_MCP_CORE_RE = re.compile(r"nexus\.mcp\.core")
_ANY_INVOCATION_RE = re.compile(
    "|".join(
        p.pattern for p in (
            _NX_INDEX_RE, _NX_STORE_RE, _NX_COLLECTION_RE, _STORE_PUT_RE, _NEXUS_MCP_CORE_RE,
        )
    )
)

#: Exact per-file allowlist ledger (nexus-8tnz2 developer audit,
#: 2026-08-28). Maps relative path -> (exact live match count, reason).
#: Both directions matter: a live count above the ledger is a NEW or GROWN
#: site (review required); a live count below means a site was
#: fixed/removed and the entry must be lowered (see
#: test_the_site_count_is_within_its_alarm_line) -- a stale high entry is a free slot a
#: future unguarded site could occupy unreviewed.
ALLOWLIST: dict[str, tuple[int, str]] = {
    # nexus-p2m1x.16: RDR-229 P2.R's gate. The checks run `nx index md` / `nx collection rename` through the CLI in
    # process on the pytest engine substrate (a hermetic PG and the stamped jar of this checkout), into a tenant
    # minted for the test, with a scratch NEXUS_CONFIG_DIR; tests/e2e/rdr229-p2r-mvv.sh gives it the production-write
    # reason for that one command. All eight matches are docstring or message text; the CLI calls pass argv lists.
    "tests/e2e/rdr229_p2r_mvv_checks.py": (
        8,
        "NX_LOCAL+SANDBOX: self-provisioned substrate engine, minted tenant, scratch NEXUS_CONFIG_DIR "
        "(like local-service-gate); all eight matches are docstring or message text",
    ),
    # nexus-p2m1x.39: RDR-229 P3.R's gate, the same shape as the P2.R entry above: the checks rename a collection and put
    # one note in process through the CLI and the MCP tool on the pytest engine substrate (a hermetic PG and the stamped jar
    # of this checkout), into a tenant minted for the test, with a scratch NEXUS_CONFIG_DIR; tests/e2e/rdr229-p3r-mvv.sh
    # gives it the production-write reason for that one command. One match is the RDR's quoted text, three are the MCP
    # tool's import, its patched seam and its call.
    "tests/e2e/rdr229_p3r_mvv_checks.py": (
        4,
        "NX_LOCAL+SANDBOX: self-provisioned substrate engine, minted tenant, scratch NEXUS_CONFIG_DIR "
        "(like local-service-gate); one match is quoted RDR text, three are the MCP tool's import, patched seam and call",
    ),
    # nexus-s08oe: the RDR-210 Phase 6 scenarios store one note through the real client into the gate's own
    # engine: a scratch NEXUS_CONFIG_DIR provisioned by `nx init --service` in a fenced HOME, torn down at exit.
    "tests/e2e/dual-embedder-gate.sh": (
        1,
        "nx store put of one note into the gate's self-provisioned scratch engine (fenced HOME, scratch NEXUS_CONFIG_DIR)",
    ),
    # nexus-f3yqd.5: the upgrade rehearsal's small stand-in prepare (development fixture). The rehearsal
    # driver runs every step under an allowlisted environment: a throwaway HOME and NEXUS_CONFIG_DIR under
    # its own work dir, NX_LOCAL=1, no cloud and no Voyage key, so these calls reach only the old client's
    # engine on that scratch store, never the operator's. Two of the four matches are docstring prose.
    "scripts/upgrade_rehearsal_standin_prepare.py": (
        4,
        "NX_LOCAL+SANDBOX: nx store put / index md / collection list run by the rehearsal driver under a throwaway HOME "
        "and NEXUS_CONFIG_DIR with NX_LOCAL=1; two of the four matches are prose",
    ),
    # nexus-3ceda.7: the agent-error probe battery. capture refuses unless nexus is in local mode with a
    # loopback endpoint (local_engine_refusal, tested), and its supported route is
    # tests/scripts/probe_capture_entry.py under the suite's self-provisioned engine. Every probe is a read or a
    # call refused before any write. Two of the four matches are prose and a probe definition.
    # nexus-7fku2.1.7: one prose match, its module docstring naming the
    # read-only `nx collection list` that prose_collections (taxonomy_ab2.py)
    # runs; the script calls only read routes (reviewed by code-review-expert
    # and substantive-critic) and refuses local mode before any read.
    "scripts/bench/taxonomy_coverage.py": (
        1,
        "READ-ONLY: the match is docstring prose naming the `nx collection list` read; the script writes nothing",
    ),
    # nexus-7fku2.2.3: the RDR-134 Step 9 A/B calls nx_answer in-process on
    # each question; its results go to a local file under --out.
    "scripts/bench/topic_route_nx_answer_ab.py": (
        1,
        "READ-ONLY: imports nexus.mcp.core for nx_answer, whose only write is a T2 nx_answer_runs telemetry row",
    ),
    "scripts/agent_error_probes.py": (
        4,
        "NX_LOCAL: capture refuses anything but a local loopback engine; probes are reads or refused writes; "
        "two of the four matches are prose and a probe definition",
    ),
    # nexus-6pfgb.66: RDR-236 Phase 4 Step 2c's per-client-kind smoke. Every child it spawns runs under child_env: an
    # allowlisted environment with NX_LOCAL=1 pinned, an empty NEXUS_CONFIG_DIR and NX_SERVICE_URL fixed to the loopback
    # engine the operator started for it, which require_loopback and a child-side endpoint probe verify before the first
    # write. It has no cloud path, so it cannot reach the production tenant. Nine matches: six docstring lines naming the
    # kinds, the MCP child's import and call, and the stdin note text of the store-put kind.
    "scripts/chunk_key_enforcement_smoke.py": (
        9,
        "NX_LOCAL+SANDBOX: child_env pins NX_LOCAL=1 and an empty NEXUS_CONFIG_DIR, the endpoint is a loopback engine "
        "the operator started (require_loopback plus a child-side probe), no cloud path exists",
    ),
    # nexus-cnzei.5: imports nexus.mcp.core only to read each tool's
    # signature and schema for the committed wire snapshot; it calls no tool
    # and writes nothing, so it touches no tenant.
    "scripts/mcp_wire_snapshot.py": (
        1,
        "imports nexus.mcp.core to read tool signatures for the wire snapshot; no tool call, no write",
    ),
    # ── MARKER+SNAPSHOT: the one harness that deliberately targets the
    # operator's live cloud service. Does all three things the module
    # docstring names: BENCH_MARKER="benchidx-" scoped owner names,
    # before/after `nx collection list` snapshots (collections-before.txt /
    # collections-after.txt), and teardown.sh deletes every benchidx-*
    # collection the after-snapshot still shows.
    "tests/e2e/index-throughput-bench/run.sh": (
        2, "MARKER+SNAPSHOT precedent: cloud-mode throughput bench against the "
           "operator's live service by design -- marker-scoped owner "
           "(BENCH_MARKER=\"benchidx-\") + before-snapshot `nx collection list` "
           "here, teardown.sh below completes the after-snapshot + delete + "
           "EXIT-time teardown.",
    ),
    "tests/e2e/index-throughput-bench/teardown.sh": (
        2, "MARKER+SNAPSHOT precedent (see run.sh): after-snapshot `nx collection "
           "list` + `nx collection delete` of every benchidx-* survivor -- the "
           "teardown half of the same marker-scoped/before-after/"
           "teardown-on-EXIT triple.",
    ),
    # ── CONTAINER: runs INSIDE a throwaway Docker container that
    # provisions its OWN bundled PG/engine fresh per run (own header
    # comment: "runs INSIDE the container"). No shared/production tenant
    # is reachable from inside the container at all -- the container
    # itself is the isolation boundary, the same class
    # test_nx_init_autostart_collision_lint.py's CONTAINER_ALLOWLIST
    # already recognizes for the launchd/systemd-domain hazard.
    "tests/e2e/hook-surface-shakeout/send.py": (
        1, "CONTAINER: copied into the hook-surface shakeout image and run "
           "only inside it (own docstring), where `nx init` provisions the "
           "container's own bundled PG/engine; its mailbox_send writes go to "
           "that engine's tuple space and nowhere else.",
    ),
    # nexus-ly9c2 / nexus-4mptw: the tool-loading A/B on chas. seed.sh runs
    # inside the capture container against the engine `nx init --no-autostart`
    # made there, before the image is committed; the two .py sites are tool
    # names in string sets (a scorer's expectations, an in-container patch).
    "tests/e2e/prefix-capture/ab/seed.sh": (
        4, "CONTAINER: run inside the A/B capture container to seed the engine "
           "its own `nx init` provisioned, before `docker commit`; no other "
           "engine is reachable from there.",
    ),
    "tests/e2e/prefix-capture/ab/score.py": (
        1, "READ-ONLY: `store_put` is a tool name in the scorer's expected-call "
           "sets; it reads proxy logs and writes nothing.",
    ),
    "tests/e2e/prefix-capture/ab/tuplespace/arm_c8_core_meta.py": (
        1, "CONTAINER: `store_put` is a tool name in the always-load set this "
           "file patches into the container's installed core.py; it calls no tool.",
    ),
    # nexus-ppuwc: the macOS test guest on hellmini. row1.sh runs only inside
    # a per-run tart VM cloned from a clean image and deleted at the end.
    "tests/e2e/macos-guest/row1.sh": (
        1, "CONTAINER: runs only inside a throwaway tart macOS VM (a per-run "
           "clone of nexus-mac-clean, deleted at the end of the run); its "
           "setup provisions the VM's own bundled PG/engine, and the one "
           "`store_put` prompt stores the probe note there.",
    ),
    "tests/e2e/migration-rehearsal/rehearse_acquire.sh": (
        3, "CONTAINER: runs INSIDE the container (own header comment: "
           "\"PUBLISHED-ARTIFACT acquire gate\"); provisions its own bundled "
           "PG/engine fresh per run; 2 extra matches are echo/label lines.",
    ),
    # ── NX_LOCAL+SANDBOX: no cloud "production tenant" concept applies
    # (the bundled engine is a private per-install Postgres under the
    # scratch HOME/SANDBOX/NEXUS_CONFIG_DIR) -- the specific hazard this
    # lint guards against (shared cloud tenant debris) cannot occur here.
    "scripts/validate/03-cli.sh": (
        3, "NX_LOCAL+SANDBOX: scripts/validate/lib.sh sets NX_LOCAL=1 + "
           "HOME=\"$SANDBOX\"; `nx collection list` / `nx store list` are also "
           "both read-only listings, no write path at all; the third match is "
           "the \"nx collection list\" step label.",
    ),
    "tests/e2e/lib/setup_journey.py": (
        1, "NX_LOCAL+SANDBOX: tests/e2e/setup-journey.sh starts the driver "
           "under `env -i`, and sandbox_env gives every child a scratch HOME (so its "
           "config dir) built from an allowlist with no "
           "service credentials; `setup` with mode local provisions that "
           "HOME's own bundled engine, and the one `memory_put` round trip "
           "lands there. The match is the REAL_TOOL_NAMES constant.",
    ),
    "tests/e2e/scenarios/03_skills.sh": (
        1, "NX_LOCAL+SANDBOX: LOCAL mode + isolated $TEST_HOME "
           "(tests/e2e/run.sh forces `export NX_LOCAL=1` and swaps $HOME before "
           "any scenario runs) -- `nx index repo` indexes into the scratch "
           "HOME's own bundled engine.",
    ),
    "tests/e2e/fresh-install-mvv.sh": (
        9, "NX_LOCAL+SANDBOX: HOME=\"$HOME_DIR\" (L364, L395) + NX_LOCAL=1 "
           "(L367); the real `_nx store put` / `_nx index md` / `_nx index "
           "pdf` invocations target the scratch HOME's own bundled local "
           "engine. The formula-PDF leg (nexus-gqrg0 round 2, default-on in --published mode, "
           "skippable with NX_MVV_FORMULA_PDF_CHECK=0 and a reason) adds four more, all under the "
           "identical `_nx` wrapper: two `_nx store list` chunk-id "
           "snapshots (before/after the index, a chunk-id-set-diff shape), one `_nx index pdf`, and one `_nx "
           "store get` for the post-hoc extractor-identity read-back. The "
           "ninth site is PROSE-ONLY: the `_fail \"nx index pdf (MinerU "
           "path...\"` line is an error-message string literal naming the "
           "failed step, never itself executed as a command.",
    ),
    "tests/e2e/benchmark-corpus.sh": (
        4, "NX_LOCAL+SANDBOX: every call goes through `_nx`, an `env -i` wrapper with "
           "HOME=\"$HOME_DIR\" under a mktemp sandbox and NX_LOCAL=1, against the bundled "
           "engine that `_nx init` provisions inside it. The four sites are `_nx store put` "
           "(30 fixture notes), `_nx index repo` (the pinned snapshot), `_nx collection list` "
           "and `_nx store list` (read-only listings). Teardown stops that engine and "
           "deletes the sandbox.",
    ),
    "tests/e2e/pdf-on-demand-rehearsal.sh": (
        8, "NX_LOCAL+SANDBOX: every call goes through `_nx`, an `env -i` wrapper with "
           "HOME, NX_TOOLS_DIR, NX_BIN_DIR, NEXUS_CONFIG_DIR and every XDG variable under a "
           "mktemp sandbox (leg u re-points them at a second directory inside it) and NX_LOCAL=1, "
           "against the bundled engine that `_nx init` provisions there (--engine only). The eight "
           "sites are `nx index pdf` (legs b, c, d, f, u), `nx index repo` (leg e) and "
           "`nx collection list` (leg c's before/after snapshot). Teardown stops the service and "
           "deletes the sandbox.",
    ),
    "tests/e2e/cloud-client-path-gate.sh": (
        1, "READ-ONLY: every leg in this gate is a read (per its own header, "
           "it asserts the engine's read-path contracts survive the public "
           "edge); the single match is prose inside a Python error string "
           "(\"...nx collection prune are all inert for every cloud "
           "client\"), not an invocation.",
    ),
    # ── Python sites (nexus-8tnz2 fix-round CRITICAL 1: the scan originally
    # globbed *.sh only). Every operator_* import below is READ-ONLY by
    # construction: all 10 operator_* MCP tools carry readOnlyHint
    # (src/nexus/mcp/core.py:5178-5936) with no store_put / nx index /
    # collection-create path; nx_answer's only write is the T2
    # nx_answer_runs telemetry row (core.py:7057) -- not catalog/T3 debris.
    "scripts/bench/paths.py": (
        2, "READ-ONLY: nx_answer import (telemetry-only write, not catalog/T3 debris).",
    ),
    "scripts/bench/rdr232_extract_measure.py": (
        1, "READ-ONLY: the hit is a docstring naming nx_answer; the script calls only "
           "_nx_answer_request_coverage (no answer, no store_put / index / collection path), reads nx_answer_runs "
           "and the plan list, and refuses to run with NX_ALLOW_PROD_WRITE set.",
    ),
    "scripts/bench/rdr232_phase3_measure.py": (
        1, "READ-ONLY: the hit is live_caller's docstring naming the nexus.mcp.core import; the driver calls "
           "nx_answer, which writes no catalog or T3 data (no store_put / index / collection path). Its T2 "
           "writes are the nx_answer_runs telemetry row and, on a library-plan hit, that plan's success or "
           "failure counter; plan growth (a saved plan) is off by default (--allow-plan-growth opts in), and "
           "--live is run only on Sam's go (nexus-jypmj.3.10).",
    ),
    "scripts/bench/synthesis_tier_study.py": (
        2, "READ-ONLY: line 238 dispatches summarize/generate/compare/aggregate via "
           "getattr(core, fn_name) -- all read-only operator_* tools.",
    ),
    "scripts/bundle_sandbox_probe.py": (
        1, "READ-ONLY: operator_extract/operator_summarize only (lines 98-113).",
    ),
    "scripts/measure_search_per_collection.py": (
        2, "READ-ONLY: both hits name nexus.mcp.core for the MCP tool's per_collection_k_cap constant "
           "(a docstring line and the comment on the lazy import); the script only searches and lists "
           "collections, writes nothing, and runs on the live cloud only in an announced window "
           "(nexus-tu8wp.3).",
    ),
    "scripts/search_page_parity.py": (
        2, "READ-ONLY: lazy imports of nexus.mcp.core's search signature (its default corpora, read by "
           "inspect.signature, never called) and _MCP_PER_COLLECTION_K; no store_put, index or collection "
           "write path (nexus-tu8wp.3).",
    ),
    "scripts/spikes/bench_rdr089_sql_fast_path.py": (
        3, "READ-ONLY: operator_filter/operator_groupby/operator_aggregate imports.",
    ),
    "scripts/spikes/spike_a_check_stability.py": (
        1, "READ-ONLY: operator_check import.",
    ),
    "scripts/spikes/spike_rdr090_5q.py": (
        1, "READ-ONLY: nx_answer import (telemetry-only write, not catalog/T3 debris).",
    ),
    "scripts/spikes/spike_rdr094_lifecycle.py": (
        2, "READ-ONLY: launches `python -m nexus.mcp.core` under a per-run tmpdir "
           "NEXUS_CONFIG_DIR set in main(); the harness only sends OS signals + "
           "closes stdin to probe lifecycle, never a tools/call.",
    ),
    "scripts/spikes/spike_rdr096_a1_chroma_reassembly.py": (
        1, "READ-ONLY: operator_verify import.",
    ),
    "scripts/spikes/spike_rdr096_multichunk_reassembly.py": (
        2, "READ-ONLY/PROSE-ONLY: operator_verify import (line 152); line 361 is a "
           "descriptive note string, not an invocation.",
    ),
    "scripts/validate/01-mcp-core.py": (
        21, "NX_LOCAL+SANDBOX (in-file guard, nexus-8tnz2 fix-round CRITICAL 1): calls "
            "MCP tools (store_put, collection_list, memory_put, ...) directly "
            "in-process via nexus.mcp.core -- safe when run through "
            "scripts/validate/run-all.sh (its sourced lib.sh exports NX_LOCAL=1 + "
            "swaps $HOME before this file runs), but also independently "
            "__main__-runnable. `_refuse_unless_sandboxed()` (this file's own "
            "`main()`) now refuses loudly (exit 2) unless NX_LOCAL=1 is already set, "
            "closing the gap the substantive-critic review flagged rather than "
            "relying on invoker discipline alone.",
    ),
    "scripts/upgrade_boot_seed.py": (
        2, "NX_LOCAL+SANDBOX: run only by scripts/upgrade_boot_writes.py, which strips every NX_/NEXUS_ "
           "variable and sets NEXUS_CONFIG_DIR to its own temp work dir plus NX_LOCAL=1, so `nx store put` "
           "writes to the throwaway install that run provisioned (nexus-f3yqd.1). One of the two sites is "
           "a docstring mention.",
    ),
    "scripts/upgrade_boot_writes.py": (
        2, "NX_LOCAL+SANDBOX: main() strips every NX_/NEXUS_ variable and sets NEXUS_CONFIG_DIR to its own "
           "temp work dir plus NX_LOCAL=1 before `nx index repo` on a synthetic repo it creates, so the "
           "write lands in the throwaway install it provisioned (nexus-f3yqd.1). One of the two sites is "
           "a docstring mention.",
    ),
    "scripts/validate/05-plugin-wiring.py": (
        1, "READ-ONLY: ._tool_manager.list_tools() introspection only (lines 70-79), "
           "never a tool invocation.",
    ),
    "scripts/validate/07-agent-behavior.py": (
        1, "READ-ONLY: nx_answer import (telemetry-only write, not catalog/T3 debris).",
    ),
    "tests/e2e/index-throughput-bench/test_aggregate.py": (
        1, "PROSE-ONLY: docstring mention of \"nx index repo\" describing what this "
           "test aggregates, not a real invocation.",
    ),
}


@dataclass(frozen=True)
class _Site:
    file: str
    line: int
    text: str


def _tracked_scripts() -> list[Path]:
    """Every tracked shell (`.sh`) AND Python (`.py`) file under
    `tests/e2e/**` / `scripts/**` -- nexus-8tnz2 fix-round CRITICAL 1: the
    original scan globbed `.sh` only, missing real in-process MCP-tool
    call sites that carry no shell invocation at all."""
    out = subprocess.run(
        [
            "git", "ls-files",
            "tests/e2e/*.sh", "tests/e2e/**/*.sh", "scripts/*.sh", "scripts/**/*.sh",
            "tests/e2e/*.py", "tests/e2e/**/*.py", "scripts/*.py", "scripts/**/*.py",
        ],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout
    seen: set[str] = set()
    paths: list[Path] = []
    for rel in out.splitlines():
        if not rel or rel in seen:
            continue
        seen.add(rel)
        paths.append(REPO_ROOT / rel)
    return paths


def _find_unguarded_sites(lines: list[str]) -> list[tuple[int, str]]:
    """Return (1-based line number, line text) for every line invoking
    `nx index` / `nx store` / `nx collection` / `store_put`. Comment lines
    are skipped -- a genuine violation is a command that RUNS, not prose
    mentioning one; a descriptive echo/label string that MENTIONS one of
    these verbs still counts (deliberately dumb -- see module docstring)."""
    hits: list[tuple[int, str]] = []
    for i, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if stripped.startswith("#"):
            continue
        if not _ANY_INVOCATION_RE.search(raw):
            continue
        hits.append((i, stripped))
    return hits


def _scan_repo() -> list[_Site]:
    sites: list[_Site] = []
    for script in _tracked_scripts():
        if not script.exists():
            # `git ls-files` reflects the INDEX, not the working tree -- a
            # file `rm`'d but not yet `git rm`'d (this repo's own worktree
            # policy: agents never stage) is still listed here. Skip it
            # rather than crash; the orchestrator's own `git add -u` at
            # commit time reconciles the index.
            continue
        lines = script.read_text(encoding="utf-8", errors="replace").splitlines()
        rel = script.relative_to(REPO_ROOT).as_posix()
        for lineno, text in _find_unguarded_sites(lines):
            sites.append(_Site(file=rel, line=lineno, text=text))
    return sites


# ── Falsification controls (the detector must actually detect) ─────────────


def test_detector_flags_nx_index() -> None:
    lines = ['echo "provisioning"', "uv run nx index repo \"$run_dir\"", "echo done"]
    assert _find_unguarded_sites(lines) == [(2, 'uv run nx index repo "$run_dir"')]


def test_detector_flags_nx_store() -> None:
    lines = ["nx store put \"$docf\" --collection knowledge__x --title t"]
    assert _find_unguarded_sites(lines) == [
        (1, 'nx store put "$docf" --collection knowledge__x --title t'),
    ]


def test_detector_flags_nx_collection() -> None:
    lines = ["uv run nx collection delete \"$coll\" --yes"]
    assert _find_unguarded_sites(lines) == [(1, 'uv run nx collection delete "$coll" --yes')]


def test_detector_flags_store_put_literal() -> None:
    lines = ["claude_prompt \"Then store_put with project=x, title=y\""]
    assert _find_unguarded_sites(lines) == [
        (1, 'claude_prompt "Then store_put with project=x, title=y"'),
    ]


def test_detector_flags_the_wrapper_form() -> None:
    """The repo's `_nx()` HOME-swap wrapper does not change which tenant a
    write lands in -- it must be scanned identically to the bare form."""
    lines = ["_nx index repo \"$REPO_ROOT\""]
    assert _find_unguarded_sites(lines) == [(1, '_nx index repo "$REPO_ROOT"')]


def test_detector_ignores_comment_prose() -> None:
    lines = ["# e.g. 'nx index repo .' would populate the catalog"]
    assert _find_unguarded_sites(lines) == []


def test_scanner_is_nonvacuous() -> None:
    """The sweep must actually see the tracked tree, and must see the
    named lawful sites -- an empty result here means the enumeration or
    the regex broke, not that every site vanished."""
    scripts = _tracked_scripts()
    assert len(scripts) >= len(ALLOWLIST), (
        f"suspicious sweep: only {len(scripts)} scripts enumerated, but "
        f"ALLOWLIST names {len(ALLOWLIST)} files"
    )
    live_sites = _scan_repo()
    assert live_sites, (
        "scan found zero nx index/store/collection/store_put sites anywhere, "
        f"but ALLOWLIST names {len(ALLOWLIST)} files with matches -- the "
        "scanner broke (path drift, regex regression), it did not discover "
        "that every site died"
    )


def _allowlist_entry_lines(offenders: list[_Site]) -> str:
    """The ALLOWLIST entries a reviewed new site needs, one per file, with its live count and a reason slot."""
    counts: dict[str, int] = {}
    for s in offenders:
        counts[s.file] = counts.get(s.file, 0) + 1
    return "\n".join(f'    "{f}": ({n}, "<READ-ONLY | CONTAINER | NX_LOCAL+SANDBOX: why it cannot reach the shared tenant>"),'
                     for f, n in sorted(counts.items()))


def _ledger_fix_lines(live: dict[str, int], ledger: dict[str, int]) -> str:
    """What each drifted entry must become: the live count, or deleted when no site is left."""
    out = []
    for f in sorted(live.keys() | ledger.keys()):
        got, want = live.get(f, 0), ledger.get(f, 0)
        if got == want:
            continue
        if got == 0:
            out.append(f"  delete the {f!r} entry: no site is left")
        elif want == 0:
            out.append(f"  add {f!r} with count {got} (see test_every_host_harness_site_is_allowlisted)")
        else:
            out.append(f"  set {f!r} to count {got} (was {want}){' after reviewing the new site' if got > want else ''}")
    return "\n".join(out)


# ── The pinned invariant ─────────────────────────────────────────────────


def test_every_host_harness_site_is_allowlisted() -> None:
    """nexus-8tnz2: every nx index/store/collection/store_put site under
    tests/e2e/** or scripts/** should be in one of the named ALLOWLIST files. A site outside it is listed here, naming
    the file, the line and the remedy (a warning, RDR-258 report mode: below ``ALARM_LINE`` it is a report item, the same
    as the alarm test's ``no entry`` note; above it the alarm test fails). It is never silent: it would otherwise reach
    the shared production tenant unreviewed."""
    live_sites = _scan_repo()

    offenders = [s for s in live_sites if s.file not in ALLOWLIST]
    if not offenders:
        return
    warnings.warn(
        "host-run harness site (nx index/store/collection, or store_put) not "
        "in the named ALLOWLIST:\n  "
        + "\n  ".join(f"{s.file}:{s.line}  {s.text!r}" for s in offenders)
        + "\n\nOnce the site is reviewed against the rules below, the ALLOWLIST entry is:\n"
        + _allowlist_entry_lines(offenders)
        + "\n\nEvery site here needs a NAMED, reviewed reason it cannot land "
          "debris in the shared production tenant -- READ-ONLY (no write "
          "path), CONTAINER (runs inside a throwaway Docker container that "
          "provisions its own bundled PG/engine), or NX_LOCAL+SANDBOX "
          "(NX_LOCAL=1 or an isolated NEXUS_CONFIG_DIR/$HOME -- local mode "
          "has no cloud tenant concept at all). If none of those apply and "
          "this harness genuinely needs the operator's live service, it "
          "needs ONE of two conforming routes before it can be added here: "
          "(1) self-provision an engine and mint its own tenant via "
          "POST <engine>/v1/tenants/create under the boot bearer (the "
          "tests/_engine_substrate.py mint_test_tenant precedent), or "
          "(2) the throughput bench's MARKER+SNAPSHOT shape -- a "
          "marker-scoped owner name, a before/after `nx collection list` "
          "assertion, and EXIT-time teardown of every marker-scoped "
          "survivor (see tests/e2e/index-throughput-bench/run.sh). "
          "nexus-8tnz2.",
        stacklevel=1,
    )


def _live_counts() -> dict[str, int]:
    live_counts: dict[str, int] = {}
    for s in _scan_repo():
        live_counts[s.file] = live_counts.get(s.file, 0) + 1
    return live_counts


def _assess(live: dict[str, int], ledger: dict[str, int], alarm_line: int = ALARM_LINE, env: count.Environment | None = None) -> count.Assessment:
    """The verdict of one run: the live total against Sam's line, the ledger's own sum as the baseline, and every file whose
    live count differs from its entry as a report item (a file with no entry says so)."""
    notes = [
        f"file {f}: {ledger.get(f, 0)} -> {live.get(f, 0)}" + (" (no entry: needs a named reason)" if f not in ledger else "")
        for f in sorted(live.keys() | ledger.keys()) if live.get(f, 0) != ledger.get(f, 0)
    ]
    return count.assess(
        name=NAME, key=KEY, live_total=sum(live.values()), pin=sum(ledger.values()), alarm_line=alarm_line,
        notes=notes, previous_runs=env.previous if env else (), label=env.label if env else "",
        unit="host-harness sites", context="nexus-8tnz2, alarm line RDR-258 Phase 0 step 5",
        directive="Review each new site against the rules in test_every_host_harness_site_is_allowlisted, then:\n"
        + _ledger_fix_lines(live, ledger),
    )


def test_no_allowlist_reason_is_an_unfilled_placeholder() -> None:
    """A real defect, not a count: a pasted ``<READ-ONLY | CONTAINER | ...>`` reason that was never filled in names no review."""
    unfilled = sorted(f for f, (_n, why) in ALLOWLIST.items() if why.lstrip().startswith("<"))
    assert not unfilled, f"ALLOWLIST entries whose pasted placeholder reason was never filled in: {unfilled}"


def test_the_site_count_is_within_its_alarm_line() -> None:
    """Exact-ledger discipline in report mode: the live total of host-harness sites (listed or not) fails only above
    ``ALARM_LINE``. Every file whose live count differs from its entry is listed in the report line's notes and passes: a
    count above the entry is a new site in a file that already carries a reviewed reason, a file with no entry is listed with
    ``no entry: needs a named reason``, a count below is a site fixed or removed whose entry should be lowered or deleted at
    review (a stale high entry is a free slot a future unguarded site could occupy unreviewed, hence the report)."""
    env = count.environment(KEY, HISTORY_ENV)
    outcome = _assess(_live_counts(), {f: n for f, (n, _reason) in ALLOWLIST.items()}, env=env)
    count.publish(outcome, env, KEY, "host-harness scratch-scope lint", "host-harness-lint")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=1)  # tests/_report_mode_plugin.py prints the line again at line start


def test_the_guard_messages_give_the_entry_to_add_and_the_count_to_set() -> None:
    """Suite audit item 9 (2026-11-19): these two were 14 of the develop reds in two weeks; the failure now gives the
    line to paste or the count to set, while every check stays as it was."""
    add = _allowlist_entry_lines([_Site(file="scripts/x.sh", line=3, text="nx store put"),
                                  _Site(file="scripts/x.sh", line=9, text="nx index repo")])
    assert add.startswith('    "scripts/x.sh": (2, "<READ-ONLY | CONTAINER | NX_LOCAL+SANDBOX:')
    fix = _ledger_fix_lines({"a.sh": 3, "b.sh": 1}, {"a.sh": 2, "c.sh": 1, "b.sh": 1})
    assert "set 'a.sh' to count 3 (was 2) after reviewing the new site" in fix
    assert "delete the 'c.sh' entry: no site is left" in fix and "b.sh" not in fix
    import inspect  # noqa: PLC0415

    assert "_allowlist_entry_lines(offenders)" in inspect.getsource(test_every_host_harness_site_is_allowlisted)
    assert "_ledger_fix_lines(live, ledger)" in inspect.getsource(_assess)
