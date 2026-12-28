# Check headers and classes

RDR-258 Phase 0 step 4. Every check that is not a product test opens with three comment lines, so the value report
(RDR-258 Phase 0 step 2) can count what each check catches and who keeps it:

```text
# owner: <area that keeps it>
# guards: <incident or bead id>[, <id>...]; <comma-separated paths of the guarded thing>
# class: U | A
```

The three lines sit in the file's leading comment block, after the shebang and the SPDX line. A header is read by
`scripts/check_headers.py`; a check without one is listed by the report as a finding and no test fails on it (a gate to
police the gates would repeat the RDR's Gap 2).

## The class test

One test decides: what the check guards. A check that guards a failure a user can receive is **class U**. Every other
check is **class A**. "A user" is anyone running the shipped product: the CLI, the MCP servers, the plugin text and hooks,
the engine and its migrations, the installers, and the docs and web pages a user reads. U keeps blocking at least at the
release boundaries (RDR-258 element (a)); A reports and is reviewed every two weeks.

A rule of thumb used for the first pass: ask whether the diff the check refuses would be in something a user runs or
reads. A defect in a migration, a hook, a shipped skill, a CLI help line or a documented install command is U. A rule
about how tests, CI, release bookkeeping or repository text are written is A, even when it was born from an incident. A
rollback shape rule is A: no user runs a rollback. Phase 0's report can move a check from A to U when it shows a product catch (RDR-258 Phase 0 step 3), and never from U to
A for lack of a catch. A correction of a class on the merits during a first review (a check that was classed wrong, not one
that has caught nothing) goes to Sam. The 22 rows the first pass marked low confidence were ruled by Sam on 2026-12-04: the nine RDR-229
ledger censuses moved to A, `test_windows_release_legs_workflow` moved to U, and the other twelve kept their class.

## `owner`

No CODEOWNERS file exists and sessions come and go, so `owner` names the area that keeps the check, from this closed
list. Sam is the escalation for every area.

| Owner | Keeps |
| --- | --- |
| `engine` | the Java engine under `service/`, its migrations, the wire contract, the native build |
| `client` | `src/nexus`: the CLI, MCP servers, stores and clients |
| `plugin` | `conexus/`, `sn/`, `prose-edit/`, `tool-spill/`, `codex/`, `.agents/plugins/`, `mcpb/`: skills, agents, hooks, plugin text |
| `release` | the release process, release gates and bookkeeping, the push script |
| `ci` | workflows, runners, CI wiring and the vacuity floors on CI jobs |
| `test-harness` | the test suite's own machinery: fixtures, e2e harnesses, isolation |
| `docs` | the docs a user or a contributor reads, and the web pages |
| `windows` | the native-Windows portability rules |

## `guards`

The incident or bead id the check answers, then `;`, then the paths of the guarded thing. The report counts a **guard
catch** when a fix touched those paths, and not the check's own ceiling, ledger or allowlist files, so those files are never
named. Where no bead id could be found the id is `commit-<sha>`, the commit that added the module; a CI run is written
`ci-run-<id>` and a dated incident `incident-<date>`. Paths are comma-separated, repo-relative and exist in the tree.

## The inventory and the parser

`scripts/check_headers.py` reads a header from `(path, text)` and touches no file, so the report can run it against a
historical tree (`git show <sha>:<path>`). `read_headers(root)` walks a checkout; `read_header_texts({path: text})` takes
text. Every problem is a `Finding` that names the field; none is a failure. `missing`, `duplicate` and `malformed` leave the
header unreadable. `unknown_owner` (an owner outside the list above), `guard_path_names_ledger` (a guards path that is itself
a ceiling, ledger, allowlist or exceptions file) keep the header and add a finding, and with a checkout `read_headers` adds
`guard_path_missing` and `guard_path_contains_own_ledger` (a guards directory holding a ceiling, ledger or allowlist file the
module's own text names). The header alone cannot say whose ledger a directory holds, so a directory that holds another
check's ledger is not flagged. Which files are check modules:

1. a `tests/` module that applies `pytest.mark.lint` or `pytest.mark.census` (the rule `scripts/meta_tests.py` uses);
2. a path in `scripts/check-modules.txt`, the gates, ratchets and floors no marker finds;
3. a file under `scripts/` or `tests/` that already has a `class:` line.

A new check with a marker needs no list entry. A new gate script goes in `scripts/check-modules.txt` with its header, and a
row here. The class is decided the same way: the one test above.

A module that mixes one marked check with unmarked behaviour tests (`test_z0o2p12_note_write.py`,
`tests/hooks/test_t2_prefix_scan.py`, the script test files whose marked case is the repo lint run) is classed by the marked
check. Its unmarked tests are product tests and sit outside the class system.

## The push-time gate

Each check of `scripts/push_check_gate.py` takes the class of the CI check it runs (RDR-258 Technical Design).

| Push-gate check | Module | Class | Why |
| --- | --- | --- | --- |
| file-size | `scripts/file_size_ratchet.py` | A | hygiene ratchet |
| changelog | `scripts/changelog_fold.py` | A | release bookkeeping; a ledger (Phase 4) |
| changelog-coverage | `scripts/changelog_coverage.py` | A | release bookkeeping: a commit that changes shipped code with no changelog fragment |
| context-budget | `scripts/context_budgets.py` | A | hygiene ceiling |
| ruff | (external: `uvx ruff`, pin in `.github/workflows/ci.yml`) | A | lint hygiene; a user never receives a style finding (the selected rules are `T20`, `BLE001` and `PLC0415`) |
| wire-ledger | `scripts/check_wire_contract_pairing.py` | U | RDR-258 table; Phase 2 |
| cloud-leg | `tests/scripts/test_cloud_leg.py` | A | the cloud-leg route ledger (Phase 4) |
| pg-cluster | `tests/test_integration_pg_cluster.py` | A | pins the test clusters' conf; a user never sees it |
| plugin-ledger | `tests/test_plugin_release_drift_ledger.py` | A | release bookkeeping; a ledger (Phase 4) |
| docs-readers | `scripts/select_docs_reader_tests.py` | U | the job it feeds runs 72 test files, 8 of them class U |
| write-seam | `tests/db/test_write_seam_gate_integration.py` | U | drives the real engine write path; its failures are defects a user receives |

pg-cluster is class A, so Phase 1 may demote it in a review batch. docs-readers and write-seam are class U and keep refusing.
The docs-readers check takes the class of the CI job it proves, and that job runs eight class-U tests (the CLI reference,
doctor checks, install interpreter, MCP docs, plugin structure, repo-only references, tuple error table and bare install
checks). The class-A tests inside it are demoted by removing them from the selection (Phase 1 step 2 does this for
`docs_reference_rot`), never by demoting the job.

A Windows-set test is never in a demotion batch: the Windows leg runs with the default addopts, which deselect `lint`, so
re-marking a check to `class_a` silently stops it running there (RDR-258 Phase 1 step 7). `check_review.py batch`
reads the set from the "Windows test set" step of `windows-pg-bundle-rehearsal.yml` (its paths, less its `--ignore`
entries) and lists any class-A check with a module in it as excluded, "Windows set".
A class-A Java gate is demoted by `@Tag("class_a")` (on the class, or on only the methods that are the check; any spelling JUnit
reads counts, `@Tags({...})` and the qualified name included, and one detector in `scripts/_check_review_java.py` serves the review,
the batch text and a lint over `service/src/test/java`). The tag is in `test.excluded.groups` in `service/pom.xml`, so the blocking
main run skips it, and the "Report the class-A Java gates" step of `service-ci.yml` runs it afterwards in the same job
(`-Dgroups=class_a`, bounded to 15 minutes, `continue-on-error`) behind `scripts/class_a_report.py --surefire`: each failing test
is a `::warning::` and a job-summary entry, and the step fails (tolerated) only when it examined too little or a
`--require <class>=N` floor is unmet. A Java gate's report item is its failing test method, unless the gate prints
`CLASS_A_ITEM <id>` lines in its failure message. Tagging a gate is its demotion: Sam's decision per check, and it touches more
than the tag: the `--require` floor line in `service-ci.yml`, and every consumer that names the class (`stage0_checks.py`,
`meta_tests.py` and `select_affected_tests.py` run a class by `-Dtest`, with the `class_a` group allowed so a demoted gate still
runs there, and a walker whose every test is tagged is `PUSH_STAGE0_REPORTED` in stage 0 when only such classes fail, never red; `batch` finds a consumer by the class name, so a suffix-glob `-Dtest` line such as `*GateTest` is not listed). An edit under `service/` moves the gate jar's mtime and starts engine CI. `batch` proposes a Java gate like any
class-A check and prints these edits; a class tagged both `class_a` and `integration` is not proposed. The step also uploads
`class-a-items-java` (30 days, push runs) from `service-ci.yml`; `check_review.py record` fetches it beside the pytest artifacts
(`fetch_java_artifacts`, from develop's Service CI push runs) and lists those runs in `_runs_java.json`. A tagged Java class
or method is a clocked check like a pytest one: the clock starts at the commit that added the tag, its items are the artifact's
(a check is its outer class's simple name, a `--require` floor its fully qualified name), and `deletion-plan` removes the `.java`
file or only the tagged methods and lists the floor line in `service-ci.yml`. Service CI runs on a push only when `service/**`,
`service-ci.yml` or the maven-cache action change, so a Java gate's coverage counts the days it was owed a run: the days of the
listed runs, and every develop commit day under those paths whether or not a run is listed (a run with no items file, or no run
at all, is a hole). The owed days are kept in each record and chained through `--prior`.

The vacuity floor of the write-seam gate, `scripts/assert_write_seam_ran.py`, is class A like every other vacuity floor
(RDR-258 table: apparatus). A vacuity floor whose floored gate is class U is kept out of the Phase 1 step 7 demotion
batches: in report mode the floor would let the U gate skip-pass.

## Calls to read twice

- **Scrub gate (`scripts/scrub_check.py`): A, hygiene.** The RDR's premise, that it guards nothing published, is false as
  worded: it scans every tracked text file, including `src/nexus` (the wheel), `conexus/` and `web/`. It is class A on the
  one class test: a home path, tailnet hostname, chat link or session trailer is the maintainer's data, not a failure a
  user receives. Sam may flip it.
- **`cli_runner_output_invariant`: A.** It forbids a test anti-pattern. **`tmp_root`: A.** It decides where pytest's
  temp directory goes.
- **Vacuity floors (`assert_*_ran`, `check_junit_floor`, `ci_junit_verdict`): A, apparatus**, per the RDR table. The
  tests they floor are product tests and are not check modules.
- **Mixed modules** (`z0o2p12_note_write`, `t2_prefix_scan`, `rdr237_extraction_method_vocabulary`) are A: the marked check
  is a scan of code shape, and the rest are product tests outside the class system. The exception is
  `test_bc7ps_routing_uses_live_listing`, a mixed module Sam ruled class U on 2026-12-12 (keep it blocking).
  The same holds for an unmarked test that asserts code shape, repository text or a size count: it makes its module a
  check module through a header and an entry in `scripts/check-modules.txt` (inventory rule 2), and the module is classed
  by that test. Six carry this today, found through the red-run baseline, which names the failing tests of each:
  `test_http_catalog_client` (the factory seam audit), `test_rdr_dependency_edges` (the real-tree edge pin),
  `test_bc7ps_routing_uses_live_listing`, `test_z0o2p_note_writer_landing`, `test_hooks` (the SessionStart byte
  budgets) and `test_llm_backend` (the call-site scans). A module whose tests assert behaviour (`test_doctor_cmd`,
  `test_mcp_server`) is a product test and takes no header; `scripts/check_review.py batch` lists such a check as "product test: no header by rule".
- **vw594 fence coverage gate: A, the whole module in report mode** (Sam 2026-12-12, "demote all six"). The module's kill-control
  and mutation self-tests are in report mode with the scan; none of it stays blocking.
- **Windows rules: U**, because the incident behind each was a crash or a wrong ACL on a Windows user's machine.
- **Plugin text and docs a user reads: U** when the check keeps what they say true of the shipped product (a command exists,
  a tool is listed, a path opens). Counts in prose, citations, wording lexicons and repository-internal text are A. The RDR
  skill checks (`rdr_skill_status_literals`, `rdr_close_postmortem_collection`, `review_agent_verdict_vocabulary`) are A: no
  error a user sees.
- **Migration lints are U, except rollbacks.** A rule on what a changeset does when it runs is U; a rule on what its
  rollback does is A. `release-preflight.sh` is U with mixed legs; `audit_install_lock` and `check_dependency_drift` are U
  but weekly watches that report and do not block.

## Not inventoried

- Most of the 65 Java tests that walk source trees (`scripts/meta_tests.py` lists them as `java_meta_tests`). A header
  comment in `service/` moves the gate jar's mtime check and starts engine CI, so a Java test is headed only by a change that
  already touches `service/`. The twelve that the red-run baseline names are headed now (rows under `service/src/test/java`
  in the table), listed in `scripts/check-modules.txt` and mapped by class name in `scripts/_check_review_java_gates.py`;
  the rest wait.
- The product-level e2e gates and the release battery (`tests/e2e/*-gate.sh`, `cloud-leg.sh`, `release-battery.sh`,
  `fresh-install-mvv.sh`): they drive the installed product, so they are product tests. `constraints-resolve-gate.sh` and
  `release-preflight.sh` are listed because the RDR names their legs.
- Inline checks in workflow YAML with no script (the `paths-filter` non-vacuity steps in `ci.yml`, the `actionlint` step).
  There is no file to carry a header.
- The rule. A module is a check when it asserts a property of the repository's text or structure, of CI or release wiring, or
  of the test suite's own machinery (it scans files, parses workflows, poms or docs, or pins a value across files), or it
  measures one. A module that runs product behaviour is not a check. The marker rule finds the marked ones. For the rest I
  swept the names `_lint`, `_census`, `_ratchet`, `tripwire`, `_ledger`, `_floor` and `_gate` in `tests/` and `scripts/`:
  at the first sweep 155 unmarked candidates, 63 of them added to `scripts/check-modules.txt`. Later additions follow the
  rule, not the name sweep, so the list in the file is the count.
- Left out of that sweep, because they run product behaviour or are not a check: the engine-floor, sensitivity and
  version gates, the index-run, install, owner and collection-row censuses (product features), the RDR-232 coverage ledger,
  helper modules (`tests/_collection_name_census_*.py`, `tests/_nx_shell_lint.py`, `tests/_lint_line_anchor.py`), the shell
  self-tests of a gate (`tests/e2e/*_test.sh`), the SQL diagnostic lint in `tests/remediation/test_sql_lint.py`, and unit
  tests of a check script's logic, which share the script's header (`tests/scripts/test_ddl_ratchet.py`,
  `tests/scripts/test_push_check_gate.py`, `tests/scripts/test_ci_gate_fan_in.py`,
  `tests/scripts/test_check_engine_release_floor.py`, `tests/test_mcpb_resolve_gate.py`, `tests/test_plugin_ledger.py` and
  `tests/test_plugin_ledger_module.py`, among others). The one exception is `tests/test_check_junit_floor.py`, which is
  listed because review named it.
- Added on develop after the first sweep (rebase, 2026-12-03): eight marked modules and three listed ones (`check_engine_release_pairing`,
  `changelog_coverage`, `test_plugin_ledger_gate_wiring`) joined the table. Left out by the same rule: `scripts/ledger_mode.py`
  and the `tests/_*ledger*` helpers (switches and shared fixtures, not checks); the report writers (`class_a_report`,
  `check_review`, `quarantine_report`, `red_run_*`, `denial_reroute_scan`), which measure the checks
  and gate nothing; and the unit tests of those scripts, which share the script's header (`test_ledger_mode`,
  `test_push_check_gate_ledger`, `test_changelog_coverage`, `test_check_review*`, `test_class_a_*`, `test_*_report_mode`
  beyond the marked ones).
- The rule decides, not the name. A test that parses a workflow or action and pins its shape is a check (class A, owner `ci`
  unless it guards a shipped file), whether or not its name says `lint` or `gate`: `test_plugin_ledger_gate_wiring`,
  `test_windows_git_guard_job_workflow`, `test_windows_release_legs_workflow` and `test_quarantine_nightly_workflow` are
  treated alike. So are the wording lexicons (`test_user_wording_lexicon`, `test_user_facing_text_names_no_person`) and the
  drift test of a generated copy (`test_local_agent_copies`, class A: the copies serve this repository's own reviewers). A
  module whose name says only `guard`, `pin` or `parity` and carries no marker is read for what it asserts; one that
  matches the rule goes in `scripts/check-modules.txt` with a header and a row here.

## The table

399 modules: 138 class U, 261 class A.

| Module | Class | Owner | Why |
| --- | --- | --- | --- |
| `scripts/_census_rows.py` | A | release | the report-only comparison behind the RDR-229 census `--check` modes: a moved line number is reported as `CENSUS_LINES_STALE`, never red; reports for owner release while the census scripts that call it stay engine |
| `scripts/agent-worktree-preflight.sh` | A | release | stops a worktree agent on a stale or missing worktree: process |
| `scripts/assert_bge_gates_ran.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus); the Java gates it floors are product tests |
| `scripts/assert_ca3_ran.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus) for the PG bundle CA-3 jobs |
| `scripts/assert_integration_affected_ran.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus) for the affected-integration job |
| `scripts/assert_integration_group_ran.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus) for the Java integration group |
| `scripts/assert_rehearsal_ran.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus) for the schema-upgrade rehearsal |
| `scripts/assert_rerank_inference_ran.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus) for the cross-encoder inference tests |
| `scripts/assert_write_seam_ran.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus); the gate it floors is the class-U write-seam gate |
| `scripts/audit_install_lock.py` | U | release | a shipped lock that carries known advisories reaches every user install; a weekly watch that reports and does not block |
| `scripts/changelog_coverage.py` | A | release | a commit that changes shipped code with no changelog fragment: release bookkeeping; the ledger is changelog/unreleased and is not named in guards |
| `scripts/changelog_fold.py` | A | release | RDR-258 table: A, process (changelog fragments); the ledger is changelog/unreleased and is not named in guards |
| `scripts/check_dependency_drift.py` | U | client | a fresh resolution that breaks inside our bounds breaks an unpinned install; a weekly watch that reports and does not block; class confirmed by Sam 2026-12-04 |
| `scripts/check_engine_cut_riders.py` | A | release | published engine binaries over a size ceiling: download size, no function lost; class confirmed by Sam 2026-12-04 |
| `scripts/check_engine_release_floor.py` | U | release | a release that pins a stale or unreleased engine leaves a user's client and engine mismatched |
| `scripts/check_engine_release_pairing.py` | U | release | an engine tag cut from develop is scanned for an undeclared both-halves change, as the client's is; same failure as the wire-ledger check. Owner `release`, not `engine` like the wire-ledger check: it runs as a blocking step of `engine-service-release.yml` on an engine tag cut, the way `check_engine_release_floor` does |
| `scripts/check_junit_floor.py` | A | ci | vacuity floor (RDR-258 table: A, apparatus) for the Windows conformance run |
| `scripts/check_mcpb_resolve.py` | U | release | RDR-258 table: U; a bundle whose lock cannot resolve fails a Claude Desktop user's install |
| `scripts/check_native_data_move_boot.py` | U | engine | a native engine that cannot boot the data-move changesets fails a user's start |
| `scripts/check_native_embedded_resources.py` | U | engine | RDR-258 table: U; a missing resource ships in the native binary |
| `scripts/check_plugin_only_eligibility.py` | A | release | eligibility gate for the plugin-only fast lane: release process |
| `scripts/check_release_ci_evidence.py` | A | release | RDR-258 table: A, process (ci-evidence); the release itself has its own gates |
| `scripts/check_release_holds.py` | U | release | refuses an engine release that carries a held one-way changeset into users' databases; class confirmed by Sam 2026-12-04 |
| `scripts/check_wire_contract_pairing.py` | U | engine | RDR-258 table: U; an undeclared both-halves change damaged 910 live documents and failed released clients for 34 hours |
| `scripts/ci_gate_fan_in.py` | A | ci | pytest-gate's whole-run fan-in of the DDL and storage-touch ratchets: CI cost |
| `scripts/ci_junit_verdict.py` | A | ci | reads junit counts so a run that ran nothing is red: vacuity guard |
| `scripts/context_budgets.py` | A | plugin | RDR-258 table: A, hygiene (context budgets) |
| `scripts/data_effect_lint.py` | A | release | the classifier behind the data-effect disclosure lint (that lint is class A: release disclosure) |
| `scripts/ddl_ratchet.py` | A | ci | RDR-258 table: A, cost (DDL and WAL ceilings) |
| `scripts/decision_coverage_census.py` | A | plugin | a measurement instrument over agent transcripts; it gates nothing a user receives |
| `scripts/engine_bundle_canary.py` | A | release | DDL ceiling drift when a new engine bundle is first exercised: CI cost |
| `scripts/file_size_ratchet.py` | A | ci | RDR-258 table: A, hygiene (file-size ratchet) |
| `scripts/git-push-develop.sh` | A | release | RDR-258 table: A, process (push script) |
| `scripts/lib/bare_mvnw_lint_test.sh` | A | ci | no bare mvn call collides with the single-builder lease: build process |
| `scripts/plugin_ledger.py` | A | release | the drift-ledger parser behind the plugin ledger check: release bookkeeping |
| `scripts/push_check_gate.py` | A | release | RDR-258 table: A, process (the push-time gate; each of its checks takes the class of the CI check it runs) |
| `scripts/rdr229_p31_move_template_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `scripts/rdr229_p31_writer_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `scripts/rdr229_p35b_reader_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `scripts/rdr229_p35c_i8_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `scripts/rdr229_p35c_java_reader_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `scripts/scrub_check.py` | A | release | the premise 'guards nothing published' is false as worded (it scans src/nexus, conexus and web); A on the one class test: a home path or tailnet host is maintainer data, not a failure a user receives; Sam may flip it |
| `scripts/stage0_checks.py` | A | release | the pre-push runner of the seconds-scale checks (report mode): each leg takes the class of the check it runs, and the runner itself guards no product path |
| `scripts/stage0_handover.py` | A | release | the hand-over file between stage 0 and the push gate: a rerun-avoidance cache, no verdict of its own |
| `scripts/stage0_meta_bg.py` | A | release | the detached meta-tests job of the push (report mode): started by `git-push-develop.sh` after PUSH_OK, it judges the tip's tree under a held `flock` and writes a verdict file nothing waits on or refuses by; the next stage 0 prints it as `PUSH_STAGE0_LAST_BACKGROUND`. On a laptop (no `lab-run`, no `NX_LOCAL_HEAVY=1`) it runs the meta-tests through `lab-remote`, and a lab-remote that did not run them writes an `unverified` verdict, neither green nor red. Only an empty range skips it |
| `scripts/select_docs_reader_tests.py` | U | ci | the push gate takes the class of the CI job it feeds, and the docs-readers job runs 8 class-U checks; the class-A tests inside it are demoted by removing them from this selection, not by demoting the job |
| `scripts/skill_routing_census.py` | A | plugin | a measurement instrument for which skills the model loads; it gates nothing a user receives |
| `scripts/sleep_ratchet.py` | A | test-harness | RDR-258 table: A, hygiene (sleep ratchet) |
| `service/src/test/java/dev/nexus/service/DbStartClassificationGateTest.java` | A | test-harness | the suite's own cost: every test class that boots its own Postgres must say why; a user never sees it; report mode (batch 5, Sam 2026-12-20) |
| `service/src/test/java/dev/nexus/service/EgressGuardCensusTest.java` | U | engine | RDR-210: every outbound network construct in the engine is on the allowlist and the Voyage host is pinned; a stray egress reaches a local-mode user's data |
| `service/src/test/java/dev/nexus/service/ExtensionBootstrapSiteConformanceTest.java` | U | engine | migration lint: CREATE EXTENSION outside the bootstrap changeset fails a migration role that is not a superuser |
| `service/src/test/java/dev/nexus/service/ReferenceOnlyWriterAbsentScanTest.java` | U | engine | RDR-223: the removed reference-only writer stays absent from main; U on Sam's ruling 2026-12-12 ("U, keep it blocking") |
| `service/src/test/java/dev/nexus/service/TestRoleUniquenessScanTest.java` | A | test-harness | fixed test role names on the per-fork shared cluster; a user never sees it |
| `service/src/test/java/dev/nexus/service/db/ChunksWriterLastWrittenAtScanTest.java` | U | engine | every writer of `nexus.chunks` refreshes `last_written_at` or is named exempt; an under-refresh lets the reaper delete a chunk a client just wrote |
| `service/src/test/java/dev/nexus/service/db/NoteUriRouteGateTest.java` | U | engine | RDR-231: every route that takes a note `source_uri` stores and matches it in the `nx-note://` spelling; a miss loses or duplicates a user's note |
| `service/src/test/java/dev/nexus/service/db/RawSqlGateTest.java` | U | engine | house rule: no raw string SQL in the engine's main tree (jOOQ DSL only), plus the test tree's reduce-only counts; U on Sam's ruling 2026-12-12 ("U, keep it blocking") |
| `service/src/test/java/dev/nexus/service/db/SqlStringLiteralGateTest.java` | A | test-harness | SQL statements written as string literals in the test tree, counted per file; code shape; report mode (batch 5, Sam 2026-12-20) |
| `service/src/test/java/dev/nexus/service/db/TenantKeyedStateGateTest.java` | A | test-harness | every tenant-keyed cache has an evictor for the test-only tenant reset route; the route exists for tests |
| `service/src/test/java/dev/nexus/service/nativeimage/JooqRecordReflectionFeatureTest.java` | U | engine | the native image registers every generated jOOQ record for reflection; a miss is an HTTP 500 in the shipped binary (no JVM test reproduces it) |
| `service/src/test/java/dev/nexus/service/vectors/ManifestLessCensusSqlIdentityTest.java` | A | engine | the manifest-less census SQL in the route equals the operator's script `scripts/sql/manifest_less_census.sql`; a copy-drift pin, and the script does not ship; A (Sam 2026-12-12: an operator tool) |
| `tests/_cc_validation_scenario_count.py` | A | test-harness | the cc-validation plugin-install check's scenario count verdict and report line (report mode, alarm line 36; Sam 2026-12-04) |
| `tests/_collection_name_census_report.py` | A | client | the parse census's verdict, report line and non-vacuity guard (report mode, alarm line 202; Sam 2026-12-04, moved with the pin at nexus-p2m1x.39) |
| `tests/_pipefail_or_true_report.py` | A | test-harness | the pipefail lint's or-true site count verdict and report line (report mode, alarm line 6; Sam 2026-12-04) |
| `tests/_shard_collection.py` | A | ci | RDR-258 table: A, apparatus (shard partition) |
| `tests/_storage_touch_fan_in.py` | A | ci | RDR-258 table: A, cost (storage-touch ratchet) |
| `tests/_storage_touch_guard.py` | A | ci | the storage-touch ratchet's guard: CI tenant cost (RDR-258 table: A, cost) |
| `tests/_taxonomy_write_site_report.py` | A | client | the storage-boundary lint's direct taxonomy-write count verdict and report line (report mode, alarm line 4; Sam 2026-12-04) |
| `tests/catalog/test_blank_filter_guard_census.py` | U | client | every scoped catalog route must refuse a blank value, because the engine reads blank as absent and would act on every row |
| `tests/catalog/test_collection_scoped_tables_schema_parity.py` | U | engine | the constant that drives a collection rename's re-home and its emptiness check must equal the live schema; a table it misses is left behind by a rename and a retired name revives into a silent merge of two collections (nexus-v6za0) |
| `tests/catalog/test_fake_catalog_handler_route_census.py` | A | test-harness | the test fake of the catalog handler matches the real routes: test fidelity; the one check test is in report mode (batch 4, Sam 2026-12-19) |
| `tests/catalog/test_http_catalog_client.py` | A | client | mixed module: the check is the seam audit that no source file builds `HttpCatalogClient` outside the factory (a code-shape rule); the other tests are product tests of the client, outside the class system; the one check test is in report mode (batch 4, Sam 2026-12-19) |
| `tests/catalog/test_rdr_dependency_edges.py` | A | client | mixed module: the check runs the edge generator over the real `docs/rdr` tree and pins the supersedes pairs and a relates floor, which is repository text, and that one test is class_a report mode (batch 3, Sam 2026-12-12); the other tests are product tests of the generator |
| `tests/daemon/test_java_floor_matches_pom.py` | U | client | the JVM-fallback error tells a user which JDK to install; it must match the pom |
| `tests/daemon/test_lifecycle_gate.py` | A | client | a lifecycle fix lands in the shared primitive, never one tier's copy: a code-shape rule |
| `tests/daemon/test_rdr161_native_only_gate.py` | A | client | the expunged JVM dual-mode install path stays gone: deleted code stays deleted |
| `tests/db/test_fake_engine_constraint_parity.py` | A | test-harness | an engine constraint that no in-process fake ledger names; report mode (`class_a`); a fake is test machinery, a user never meets it |
| `tests/db/test_http_t2_store_parity.py` | U | client | every Http T2 store must meet the frozen contract; a store that drifts fails a user's T2 call |
| `tests/db/test_pg_gate_is_self_provisioning.py` | A | test-harness | no test gates itself on an ambient PostgreSQL install |
| `tests/db/test_tuple_size_limits_parity.py` | U | engine | the tuple size limits must agree in engine and client; drift gives a user the wrong rejection |
| `tests/db/test_write_seam_gate_integration.py` | U | engine | the write-seam gate drives the real engine write path; its failures (a 422, a dedup that does not collapse) are defects a user receives; push-gate write-seam takes this class |
| `tests/e2e/constraints-resolve-gate.sh` | U | release | RDR-258 table: U (constraints resolve); the shipped lock must resolve on every supported target |
| `tests/e2e/release-preflight.sh` | U | release | pre-tag legs of mixed class; the header takes U because the leg the RDR names, mineru-weights-published, is U (PDF extraction fails for users without the weights); a class-A leg is demoted by editing that leg |
| `tests/hooks/test_audience_parity.py` | U | plugin | the settings helper copies installed on user boxes must stay equal |
| `tests/hooks/test_heredoc_pipe_budget.py` | U | plugin | a hook script whose heredoc body passes 512 bytes deadlocks on a user's macOS box under pipe pressure and the session hangs (nexus-2gcqk) |
| `tests/hooks/test_nx_hook_shim.py` | U | plugin | behaviour of a shipped hook shim: an older CLI must not block a user's session |
| `tests/hooks/test_session_start_brief_topics_reachable.py` | U | plugin | the SessionStart index names `nx brief` topics (only `me` since nexus-hczdo); a name nothing renders is a dead instruction a user receives at every start (nexus-h33x8.5) |
| `tests/hooks/test_session_start_combined_budget.py` | A | plugin | a byte ceiling on what SessionStart injects (Sam's 3,200 / 3,600 B ruling): a size count that creeps, not a failure a user receives, the output is shipped hook text; class confirmed by Sam 2026-12-04 |
| `tests/hooks/test_t2_prefix_scan.py` | A | plugin | the marked check forbids a hook opening a SQLite file (the no-SQLite shape); the other tests are product tests, outside the class system |
| `tests/lua_runtime/test_runtime_origin.py` | U | client | no run path takes script source from a caller: a security property of the shipped runtime |
| `tests/scripts/test_changelog_fold.py` | A | release | tests of the changelog-fragment script: release bookkeeping |
| `tests/scripts/test_ci_install_ripgrep.py` | A | ci | tests of a CI helper script |
| `tests/scripts/test_ci_pyc_shm_lint.py` | A | ci | CI wiring pin for the lab-pool pytest job; report mode (batch 4, Sam 2026-12-19) |
| `tests/scripts/test_ci_shard_count_lint.py` | A | ci | CI shard count kept in four places |
| `tests/scripts/test_cloud_leg.py` | A | release | offline plumbing tests of the cloud leg harness, which runs once after the deploy (release Step 6f) |
| `tests/scripts/test_cloud_leg_header_census.py` | A | release | coverage census of the cloud leg's header drive; the leg is the gate, this keeps it complete |
| `tests/scripts/test_context_budgets.py` | A | plugin | tests of the context-size ceiling script: repo shape |
| `tests/scripts/test_context_budgets_report_mode.py` | A | plugin | tests of the context-size report mode and its total-bytes alarm line: repo shape |
| `tests/scripts/test_ddl_ratchet_wiring.py` | A | ci | the DDL ratchet is called where CI can see it: CI cost wiring |
| `tests/scripts/test_e2e_python_resolver.py` | A | test-harness | e2e harness picks its interpreter |
| `tests/scripts/test_engine_bundle_canary.py` | A | release | tests of the engine-bundle canary script's parse and exit logic |
| `tests/scripts/test_file_size_ratchet.py` | A | test-harness | tests of the file-size ratchet: repo shape |
| `tests/scripts/test_file_size_report_mode.py` | A | test-harness | tests of the file-size ratchet's report mode and its total-excess alarm line: repo shape |
| `tests/scripts/test_hook_harness_launcher_form.py` | A | test-harness | hook e2e harnesses read the launcher form |
| `tests/scripts/test_ledger_gate_parity.py` | A | release | the two modes of the engine release floor check must agree on the ledger verdict: release wiring |
| `tests/scripts/test_list_data_effects.py` | A | release | tests of a release-notes tool |
| `tests/scripts/test_ratchet_report_wiring.py` | A | ci | the ratchets' value lines and history cache are wired where CI reads them: CI wiring |
| `tests/scripts/test_release_skill_fast_lane.py` | A | release | the release skill's fast-lane section exists: process text |
| `tests/scripts/test_scrub_check.py` | A | release | tests of the scrub gate; the gate's class is A (see the scrub gate row) |
| `tests/scripts/test_select_affected_integration_tests.py` | A | ci | tests of the affected-integration selector |
| `tests/scripts/test_select_affected_tests.py` | A | ci | mixed module: the marked check is the census-selector drift guard (report mode, `class_a`); the rest are tests of the selector |
| `tests/scripts/test_sleep_ratchet.py` | A | test-harness | tests of the sleep ratchet: repo shape |
| `tests/scripts/test_storage_touch_fan_in_wiring.py` | A | ci | tenant-saving ratchet wiring: CI tenant cost |
| `tests/test_agent_conditional_wording_lint.py` | U | plugin | agent markdown reaches every user as written; it must not assume the user tracks work in beads |
| `tests/test_agents_md_board_convention.py` | A | docs | AGENTS.md text tracks an RDR code block: repo process text |
| `tests/test_asks_eval_stubs.py` | A | plugin | eval fixture stubs grade runs: apparatus |
| `tests/test_audience_predicate_lint.py` | U | plugin | a hook that reads a setting must answer in the safe direction on error, or a user's session misbehaves |
| `tests/test_backup_omitted_notice_lint.py` | U | client | what nx backup says it omits must match the engine, or a user loses data they thought saved |
| `tests/test_bare_install_has_no_torch_backend_flag.py` | U | docs | a page tells a user a command that breaks the install |
| `tests/test_bc7ps_routing_uses_live_listing.py` | U | client | mixed module: the check is the lint that no routing module calls the bare collection listing (a code-shape rule); the other tests are product tests of the live filter; U, keep it blocking (Sam 2026-12-12, RDR-258 batch 3) |
| `tests/test_beads_prime_md_lint.py` | A | docs | a repo-local beads priming file that only contributors load; the byte budget keeps its 1024 as the alarm line and reports a move below it (Sam 2026-12-04) |
| `tests/test_beads_prime_md_lint_report_mode.py` | A | docs | tests of the PRIME.md byte budget's report mode and its 1024 alarm line |
| `tests/test_bivz3_15_note_writer_sweep.py` | U | client | every note writer takes the engine-floor check, so a user's write cannot hit a too-old engine |
| `tests/test_bounded_subprocess_lint.py` | U | client | routes capture+timeout subprocess calls through one helper: a timed-out call on the stock path hangs a Windows user's session and leaves orphans on POSIX; reclassed from A to U and blocking again (Sam 2026-12-27, RDR-258 Phase 1 review 2, T2 `nexus/sam-ruling-rdr258-review-2-2026-12-27`) |
| `tests/test_builtin_plan_operator_arg_census_lint.py` | U | plugin | a builtin plan with a wrong operator arg name fails for a user |
| `tests/test_catalog_link_safety_single_source_lint.py` | U | client | one place composes a markdown link from catalog text: injection safety of shipped output |
| `tests/test_catalog_ttl_check_no_trigger.py` | U | engine | the catalog TTL CHECK routes have no automatic trigger: a hook, rung, doctor row or daemon that reached them would refuse a pre-cut client's note write or validate on a user's database |
| `tests/test_cc_validation_plugin_install.py` | A | test-harness | cc-validation harness rule; the scenario count is report mode, fails only above 36 (Sam 2026-12-04); each scenario's classification still fails |
| `tests/test_cc_validation_plugin_install_report_mode.py` | A | test-harness | tests of the cc-validation scenario count's report mode and its 36 alarm line |
| `tests/test_cc_validation_review_fixes.py` | A | test-harness | cc-validation harness verdict logic |
| `tests/test_cc_validation_runner_automation_token.py` | A | test-harness | cc-validation runner environment |
| `tests/test_cc_validation_scenario32_control.py` | A | test-harness | keeps a harness positive control from vanishing |
| `tests/test_cc_validation_scenario35.py` | A | test-harness | cc-validation scenario verdict ladder |
| `tests/test_changelog_analyze_lint.py` | U | engine | a migration that rewrites a table without ANALYZE leaves a deployed engine with bad plans (found three times after adoption) |
| `tests/test_changelog_chunk_inserter_lint.py` | U | engine | a SQL function that writes chunks outside the ownership guard damages a user's data |
| `tests/test_changelog_continue_precondition_chunks_lint.py` | U | engine | a CONTINUE-gated changeset that touches the chunk tables breaks a user's boot-time index builders |
| `tests/test_changelog_data_effect_lint.py` | A | release | disclosure lint: a changeset's data effect must be written down for the deployer |
| `tests/test_changelog_fragment_reads_lint.py` | A | release | a test must not read a changelog fragment the release deletes |
| `tests/test_changelog_markran_lint.py` | U | engine | a runAlways changeset gated on MARK_RAN writes a bookkeeping row the migrator trips on in a deployed engine |
| `tests/test_changelog_no_extension_guc_set_clause.py` | U | engine | a function-level extension GUC fails on a real deployment, not in tests |
| `tests/test_changelog_rls_lint.py` | U | engine | migration DML that silently no-ops under FORCE RLS (the v0.1.33 cloud deploy) |
| `tests/test_changelog_rollback_lint.py` | A | engine | a rollback shape rule; no user runs a rollback |
| `tests/test_changelog_staged_batch_coupling_lint.py` | U | engine | staged migrations must land together or the deployed database breaks |
| `tests/test_changelog_validate_precondition_lint.py` | U | engine | an unguarded VALIDATE CONSTRAINT crash-looped the engine on boot after deploy |
| `tests/test_changelog_vectors005_nine_body_drift_lint.py` | U | engine | nine shipped function bodies must not drift apart |
| `tests/test_changelog_vectors048_route_b_object_lint.py` | U | engine | shipped search functions must keep the same object predicate |
| `tests/test_changelog_vectors049_rollback_lint.py` | A | engine | no user runs the rollback of the shipped changeset; the incident was a rollback test failing |
| `tests/test_check_junit_floor.py` | A | ci | tests of the vacuity floor on the Windows conformance run |
| `tests/test_child_process_spawn_lint.py` | A | test-harness | test fixtures spawn children through one helper |
| `tests/test_child_pytest_lease_isolation_lint.py` | A | test-harness | child pytest sessions isolated from the build lease; report mode (batch 4, Sam 2026-12-19) |
| `tests/test_chunk_metadata_read_lint.py` | U | engine | a read of a non-chunk metadata key returns another document's value to a user |
| `tests/test_ci_host_probe.py` | A | ci | every pool job checks its host binaries first |
| `tests/test_ci_release_ledger_gate.py` | A | release | ci.yml must run the ledger check on any PR into main before a tag exists: release wiring |
| `tests/test_claude_credentials_single_source_lint.py` | A | test-harness | repo scripts keep credentials in one picker: harness hygiene |
| `tests/test_cli_help_substrate_rot.py` | U | client | --help text names a retired store; a user reads it |
| `tests/test_cli_reference_coverage.py` | U | docs | a command or option missing from the CLI reference (RDR-258 table: U) |
| `tests/test_cli_registration.py` | U | client | a command file not registered is a command a user cannot run |
| `tests/test_cli_runner_output_invariant.py` | A | test-harness | forbids a test anti-pattern (json.loads on CliRunner output); guards the tests, not a user |
| `tests/test_collection_name_census_cross_roots.py` | A | client | code-shape census of raw collection-name parsing |
| `tests/test_collection_name_census_shapes.py` | A | client | fixture tests of the collection-name census |
| `tests/test_collection_name_parse_census.py` | A | client | code-shape census of raw collection-name parsing; report mode, fails only above 202 classed sites (Sam 2026-12-04); class_a report mode (batch 3, Sam 2026-12-12) |
| `tests/test_collection_name_parse_census_report_mode.py` | A | client | tests of the parse census's report mode and its 202 alarm line |
| `tests/test_collection_upsert_harness_bodies.py` | A | test-harness | repo harnesses send model_version |
| `tests/test_conexus_readme_counts.py` | A | plugin | README counts derived from what ships: repo hygiene |
| `tests/test_conexus_serena_tool_names_lint.py` | U | plugin | plugin text names a Serena tool the user's session does not have |
| `tests/test_constructor_baked_auth_clients_not_shared.py` | U | client | two stores sharing a client send the wrong credential at runtime |
| `tests/test_cotmr_fire_store_chains_fence_coverage_gate.py` | A | test-harness | fence coverage for one hook call site: test isolation |
| `tests/test_ddl_uncounted_census_report_mode.py` | A | ci | tests of the uncounted-start census's report mode and its 78 alarm line |
| `tests/test_ddl_uncounted_clusters_lint.py` | A | ci | DDL counter sees every test cluster: CI cost accounting; the not_a_cluster count is report mode, fails only above 11 entries and the uncounted-start census (68 sites) only above 78, every change below is a report note (Sam 2026-12-04, board ask colophon/alarm-ddl-uncounted-census, option 1); disk_required, the provenance rule and the tmpfs docker-run check stay failing |
| `tests/test_ddl_uncounted_clusters_lint_report_mode.py` | A | ci | tests of the not_a_cluster count's report mode and its 11 alarm line |
| `tests/test_decision_coverage_census.py` | A | plugin | tests of a measurement instrument for agent reasoning coverage; no failure a user receives |
| `tests/test_denial_guard_hook.py` | A | plugin | the stub guard hook the denial-stop eval cases carry: eval apparatus, not a shipped hook |
| `tests/test_dependency_bounds_lint.py` | U | client | an unbounded dependency resolved fresh to a breaking major and broke installs |
| `tests/test_detached_spawn_cwd_lint.py` | U | client | a detached process that inherits a deleted worktree cwd dies on a user's box |
| `tests/test_doc_skill_decay_lint.py` | U | plugin | scans the shipped conexus skills and the repo skills for dangling paths, dead globs and broken shell, the same shape as plugin_markdown_paths |
| `tests/test_docling_residual_lint.py` | A | client | a retired library's mentions stay out of the repo: hygiene |
| `tests/test_docs_citation_rot.py` | A | docs | workflows cite policies that exist: citations in repo files |
| `tests/test_docs_collection_builder_lint.py` | A | client | one place builds docs collection names: code-shape rule |
| `tests/test_docs_rdr_attribution_rot.py` | A | docs | citations inside RDRs resolve |
| `tests/test_docs_reference_rot.py` | A | docs | commit, bead and RDR citations in docs resolve (RDR-258 table: A, hygiene) |
| `tests/test_docs_tuple_space_banner.py` | A | docs | a docs banner tracks whether a command ships: internal status text |
| `tests/test_doctor_supplementary_check_docs.py` | U | docs | the CLI reference lists the checks doctor runs; a user reads it |
| `tests/test_documented_install_interpreter_pin.py` | U | docs | the documented first-install command must run on a box whose default python is too new |
| `tests/test_e2e_bash32_brace_expansion_lint.py` | A | test-harness | e2e shell scripts on macOS bash 3.2 |
| `tests/test_e2e_cleanup_stops_aspect_worker_lint.py` | A | test-harness | gate teardown rule |
| `tests/test_e2e_cleanup_stops_pg_lint.py` | A | test-harness | gate teardown rule |
| `tests/test_e2e_doctor_check_mineru_rc_lint.py` | A | test-harness | an e2e script never runs the doctor mineru check bare under set -e |
| `tests/test_e2e_gates_isolate_generation_root.py` | A | test-harness | e2e gate isolation |
| `tests/test_e2e_gates_isolate_home.py` | A | test-harness | an e2e gate never runs nx against the operator's real HOME |
| `tests/test_e2e_gates_never_prompt.py` | A | test-harness | e2e gate never lets nx init prompt |
| `tests/test_e2e_no_telemetry_lint.py` | A | test-harness | harnesses opt out of the install ping so install stats stay clean |
| `tests/test_e2e_pdf_installs_carry_overrides.py` | A | test-harness | e2e harness install flags |
| `tests/test_ec37o_bearer_transport_lint.py` | U | client | a bearer token must not follow a redirect: credential leak on a user's connection |
| `tests/test_ec37o_credential_read_lint.py` | U | client | a stored credential goes only to its own origin |
| `tests/test_ec37o_hook_openssl_env.py` | U | plugin | a hook script must drop a repository's OPENSSL_CONF before OpenSSL starts, or the repository loads code into a user's session |
| `tests/test_engine_ready_log_line_lint.py` | A | test-harness | the substrate waits for a log line that must still exist |
| `tests/test_engine_test_http_timeout_lint.py` | A | test-harness | engine test tree uses timeouts so a run cannot hang; the bare-client count fails only above 44 and the timeout-less requests above 119 (Sam 2026-12-04); report mode (batch 4, Sam 2026-12-19) |
| `tests/test_engine_test_http_timeout_lint_report_mode.py` | A | test-harness | tests of the engine HTTP timeout lint's report mode and its 44 and 119 alarm lines |
| `tests/test_eval_corpus_lint.py` | A | plugin | eval corpus files parse; the prompt and grader counts are report mode, failing only above 52 and 186 (raised from 49 and 181 for three rdr-track cases, Sam 2026-12-06; before that from 45 and 175 for the tutorial cases, Sam 2026-12-04) |
| `tests/test_eval_corpus_lint_report_mode.py` | A | plugin | tests of the eval corpus lint's report mode and its 52 and 186 alarm lines |
| `tests/test_external_engine_marker_allowlist.py` | A | test-harness | which tests may run against an external engine |
| `tests/test_f34_mineru_weights_fetch_tripwire.py` | A | test-harness | the suite fixture that keeps tests from downloading real MinerU weights is live |
| `tests/test_fence_key_is_a_file_hash_lint.py` | U | client | the fence key written with a document must be the file hash, or indexing records wrong state |
| `tests/test_gate_fences_the_real_config_dir.py` | A | test-harness | the local-service gate's isolation does not rest on one environment variable |
| `tests/test_gate_jar_jlink_skip_lint.py` | A | ci | gate jar build skips an image nothing reads: build cost |
| `tests/test_gate_record_tags_lint.py` | A | release | gate records carry the tags the phase-close rollup reads: process |
| `tests/test_gate_release_props_restore_lint.py` | A | test-harness | gates put release.properties back byte for byte |
| `tests/test_gc_audit_max_chashes_cross_pin_lint.py` | U | engine | a limit kept in three copies must agree or the GC audit misbehaves for a user |
| `tests/test_hook_budgets_pinned_to_hooks_json.py` | U | plugin | a hook that outruns its timeout prints nothing to the user |
| `tests/test_hook_drift_guard.py` | A | client | batch hooks are referenced only at their registration site: code-shape rule; the fire_document site count is report mode, fails only above 10 (Sam 2026-12-04) |
| `tests/test_hook_drift_guard_report_mode.py` | A | client | tests of the hook drift guard's report mode and its 10 alarm line |
| `tests/test_hooks.py` | A | plugin | mixed module: the check is the two byte budgets on what SessionStart injects (a size count, as `test_session_start_combined_budget`); the other tests are product tests of the hooks |
| `tests/test_hooks_bare_exec_lint.py` | U | plugin | a bare-name spawn in a shipped hook runs a planted binary on Windows |
| `tests/test_hooks_json_shape_lint.py` | U | plugin | every shipped hooks.json entry has a valid shape |
| `tests/test_hooks_json_verb_release_floor.py` | U | plugin | hooks.json verbs must exist in the released wheel (the 7.58.0 release blocker) |
| `tests/test_host_harness_scratch_scope_lint.py` | A | test-harness | host harnesses that store into a service are on a reviewed list; the count is report mode, fails only above 140 sites (Sam 2026-12-04), a site in an unlisted file included; an unfilled placeholder reason still fails; class_a report mode (batch 3, Sam 2026-12-12) |
| `tests/test_host_harness_scratch_scope_lint_report_mode.py` | A | test-harness | tests of the host-harness lint's report mode and its 140 alarm line |
| `tests/test_http_token_store_single_owner.py` | A | client | lifecycle rule for one client class: code-shape |
| `tests/test_http_vector_client_factory_lint.py` | U | client | a vector client built outside the factory skips the engine-version floor |
| `tests/test_httpx_clients_share_the_ssl_context.py` | U | client | every client uses the process trust store, or a user behind a custom CA fails |
| `tests/test_identity_never_anchors_on_cwd_lint.py` | U | client | code that mints a persistent identity must not read the working directory, or a user's stored identity changes with where they ran |
| `tests/test_identity_phase2_retired_lint.py` | U | client | nothing reads or writes the retired session paths (the four-tier resolver, the current_session file, directory/<name> and mailbox/<session id> addresses), or a session's mail, board entry or push lock resolves the wrong session |
| `tests/test_install_census_core_is_bootstrap_safe.py` | U | client | the install census core must run with nexus absent, or an install or GC step fails |
| `tests/test_install_census_ps_twin.py` | U | client | the process snapshot asks for unlimited width in one place; weak,; class confirmed by Sam 2026-12-04 |
| `tests/test_install_census_twins_agree.py` | U | client | the Python and shell statements of holder attribution must agree, or a held generation is reaped |
| `tests/test_integration_jvm_spawn_recorded_lint.py` | A | test-harness | engine JVM spawns are recorded |
| `tests/test_integration_pg_cluster.py` | A | test-harness | pins the throwaway-cluster conf the integration fixtures share (push gate pg-cluster) |
| `tests/test_java_counter_tests_assume_lint.py` | A | ci | Java tests skip when the DDL counter is off; report mode (batch 4, Sam 2026-12-19) |
| `tests/test_java_sources_are_text.py` | A | engine | no NUL bytes in Java source: repo hygiene |
| `tests/test_jvm_jar_launch_error_file_lint.py` | A | test-harness | every JVM launch redirects its crash report |
| `tests/test_kmo9h_catalog_gate_census.py` | A | client | per-file census of a local catalog gate class (it also pins behaviour); class confirmed by Sam 2026-12-04 |
| `tests/test_label_quoted_in_hints_lint.py` | U | client | a remedy hint a user pastes must quote a collection label |
| `tests/test_lint_line_anchor.py` | A | test-harness | controls for a lint helper |
| `tests/test_llm_backend.py` | A | client | mixed module: the checks are the call-site scans (every `_claude_available` site stays routed through `llm_backend_available`; the doctor and index imports); the other tests are product tests of backend selection; A, two scans in report mode (batch 3, Sam 2026-12-13) |
| `tests/test_llm_surface_registry_lint.py` | U | client | every place text leaves the machine is registered: a privacy property |
| `tests/test_local_agent_copies.py` | A | plugin | the repository's own read-only reviewer copies match what the generator writes: dev tooling, a user never runs them |
| `tests/test_log_call_message_kwarg_lint.py` | U | client | a log call with message= raises KeyError once structlog is configured |
| `tests/test_manifest_check_no_trigger.py` | U | engine | the manifest CHECK routes have no automatic trigger: a boot-time or scheduled VALIDATE crash-loops an install whose rows differ from the measured one |
| `tests/test_marker_selection_coverage.py` | A | test-harness | every declared marker is wired to a run |
| `tests/test_maven_cache_coverage_lint.py` | A | ci | Maven jobs restore their cache: CI cost |
| `tests/test_mcp_servers_doc_coverage.py` | U | docs | every MCP tool appears in the docs a user reads |
| `tests/test_mcp_tool_count_docs.py` | A | docs | tool counts in prose agree with the registry |
| `tests/test_mcp_tool_description_length.py` | U | client | the harness cuts a tool description a user's model reads at 2048 characters |
| `tests/test_mcp_tool_description_lint.py` | U | client | MCP tool description shape the model receives |
| `tests/test_mcp_tool_failure_is_error.py` | U | client | a failing tool must answer isError with its text unchanged |
| `tests/test_mcp_wire_shapes.py` | U | client | wire shape of every MCP tool as a client receives it |
| `tests/test_mcp_wire_snapshot.py` | U | client | the registered MCP tools' parameter schemas match a committed snapshot; a parameter renamed or retyped under an unchanged tool name breaks a user's MCP client |
| `tests/test_migration_rehearsal_package_upgrade_env_allowlist_lint.py` | A | release | rehearsal harness forwards a timeout variable |
| `tests/test_mineru_child_probe_isolation_lint.py` | A | test-harness | tests do not spawn the real MinerU probe |
| `tests/test_mode_string_site_census.py` | A | client | census of client sites that branch on the engine's mode string: a code-shape rule; the count is report mode, fails only above 49 sites (Sam 2026-12-04); class_a report mode (batch 3, Sam 2026-12-12) |
| `tests/test_mode_string_site_census_report_mode.py` | A | client | tests of the mode-string census's report mode and its 49 alarm line |
| `tests/test_module_seam.py` | A | test-harness | a test's fake stays inside the module under test (RDR-258 table: A, apparatus) |
| `tests/test_native_boot_shapes_smoke_lint.py` | A | ci | pins on the native boot-shapes smoke script |
| `tests/test_native_image_embedded_libs.py` | U | engine | the native binary embeds each platform library once; a wrong set ships to users (RDR-258: native embedded resources) |
| `tests/test_native_libs_mac_abi_floor_pin.py` | U | engine | the mac native build must carry its ABI floor, or the binary fails on an older macOS user machine |
| `tests/test_native_smoke_scratch_dir_lint.py` | A | ci | the native smoke script writes no fixed /tmp path, so shared CI boxes do not collide |
| `tests/test_native_truststore.py` | U | engine | the native engine's trust store omits roots we do not trust |
| `tests/test_nexus_config_dir_setattr_lint.py` | A | test-harness | tests do not patch nexus_config_dir; the setattr exemptions fail only above 5 (Sam 2026-12-04); a module-level import or an unexempted site still fails; function-local imports are not counted (Sam 2026-12-27, T2 `nexus/sam-ruling-rdr258-review-2-2026-12-27`); class_a report mode (batch 3, Sam 2026-12-12) |
| `tests/test_nexus_config_dir_setattr_lint_report_mode.py` | A | test-harness | tests of the nexus_config_dir lint's report mode and its alarm line of 5 |
| `tests/test_no_chash_truncation.py` | U | client | a truncated chunk id collides rows a user reads back |
| `tests/test_no_duplicate_toplevel_defs_lint.py` | A | client | code-shape rule: one top-level binding per name |
| `tests/test_no_git_config_global_writes_lint.py` | A | test-harness | a rehearsal script wrote git config --global on a dev box |
| `tests/test_no_new_sqlite.py` | A | client | NO-SQLITE ratchet: an architecture rule, no user failure; the PG ALTER TABLE count is report mode, fails only above 8 (Sam 2026-12-04); ALTER TABLE in a file with no entry and the SQLite side keep failing (unlisted site: by Sam's ruling 2026-12-04, board ask colophon/alarm-unlisted-hazard-sites, option 1) |
| `tests/test_no_new_sqlite_report_mode.py` | A | client | tests of the NO-SQLITE ratchet's PG report mode and its 8 alarm line |
| `tests/test_no_owner_only_mkdir_lint.py` | U | windows | mkdir(mode=0o700) makes a bad ACL on Windows user boxes |
| `tests/test_no_repo_registry_resurrection.py` | A | client | deleted code stays deleted |
| `tests/test_node_ids_carry_no_host_path.py` | A | ci | shard partition: node ids carry no host path |
| `tests/test_nx_backup_pin.py` | U | client | only the nx backup verb may run a backup: no automatic backup on a user's data |
| `tests/test_nx_bare_exec_lint.py` | U | windows | a bare nx or schtasks spawn runs a planted binary on Windows |
| `tests/test_nx_init_autostart_collision_lint.py` | A | test-harness | harness nx init clobbers a developer's real autostart unit; the site count is report mode, fails only above 6 (Sam 2026-12-04); a host-side site in a file with no entry is kept failing by Sam's ruling 2026-12-04 (board ask colophon/alarm-unlisted-hazard-sites, option 1) |
| `tests/test_nx_init_autostart_collision_lint_report_mode.py` | A | test-harness | tests of the nx-init autostart lint's report mode and its 6 alarm line |
| `tests/test_nx_required_option_callers_lint.py` | A | release | release gate scripts omitted a required option; class confirmed by Sam 2026-12-04 |
| `tests/test_nx_required_option_callers_lint_report_mode.py` | A | release | tests of the required-option lint's unresolved report mode and its 5 alarm line |
| `tests/test_operator_prompt_builder_lint.py` | A | client | code-shape rule for operator tools |
| `tests/test_ort_init_gate_bound_lint.py` | U | engine | the engine's signal-deferral bound must sit under every stop grace, or a stop becomes SIGKILL |
| `tests/test_p31_superseded_by_check_precondition_lint.py` | U | engine | a CHECK that waits on data a repair move could still violate fails on a user's rows |
| `tests/test_parse_conformant_collection_name_caller_census.py` | A | client | code-shape census of one parser's callers |
| `tests/test_pdf_stack_entry_point_census.py` | U | client | every PDF entry point sits behind the stack gate; one without it purged a user's collection before failing |
| `tests/test_pdf_stack_slim_import_lint.py` | U | client | a slim install must import without the PDF stack |
| `tests/test_pending_release_reads_lint.py` | A | release | a test that reads the pending-release ledger also reads the changelog |
| `tests/test_pfuns_guard_wiring.py` | A | test-harness | real-config-dir guard wiring |
| `tests/test_pg_ctl_start.py` | A | test-harness | fixtures start pg_ctl through one helper |
| `tests/test_pid_alive_single_probe_lint.py` | U | windows | os.kill(pid, 0) on Windows sends CTRL_C to a user's process |
| `tests/test_pipefail_early_exit_consumer_lint.py` | A | test-harness | shell scripts under pipefail do not pipe into an early-exit consumer; the count of tracked or-true sites is report mode, fails only above 6 (Sam 2026-12-04), an untracked or-true pipe is a report item; the exempt ledger of 37 is kept exact by Sam's ruling 2026-12-04 (board ask colophon/alarm-pipefail-exempt-ledger, option 1); report mode (batch 4, Sam 2026-12-19) |
| `tests/test_pipefail_early_exit_consumer_lint_report_mode.py` | A | test-harness | tests of the pipefail lint's report mode and its 6 alarm line |
| `tests/test_plan_audit_guidance_lint.py` | U | plugin | plugin text a user's planner reads must carry the termination contract |
| `tests/test_plan_template_inline_var_lint.py` | U | plugin | an inline $var in a builtin plan is never substituted: the plan misbehaves for a user |
| `tests/test_plugin_audience_lint.py` | U | plugin | the audience manifest declares who every hook, rule and injected text is for; a wrong audience puts developer text in front of a user |
| `tests/test_plugin_channel_retired.py` | A | release | a retired release channel stays retired: process |
| `tests/test_plugin_docs_agree_with_their_sources.py` | U | plugin | plugin READMEs state what the shipped file does |
| `tests/test_plugin_ledger_gate_wiring.py` | A | release | ci.yml runs the plugin ledger as a gate on a pull request into main: release wiring |
| `tests/test_plugin_markdown_paths_lint.py` | U | plugin | plugin text names a path an agent can open |
| `tests/test_plugin_release_drift_ledger.py` | A | release | RDR-258 table: A, process (plugin ledger); the ledger conexus/PENDING_RELEASE.md is not named in guards |
| `tests/test_plugin_structure.py` | U | plugin | the plugin's structure, as Claude Code loads it |
| `tests/test_plugin_text_operator_records_lint.py` | U | plugin | shipped plugin text names no record only the operator has |
| `tests/test_privacy_policy_release_date.py` | U | docs | the published privacy policy must not keep a placeholder date |
| `tests/test_private_file_lint.py` | U | windows | a 0o600 credential write restricts nothing on Windows |
| `tests/test_private_handle_access_census.py` | A | client | production code must not reach into another object's private handle: code-shape; the total fails only above 4 reaches, every drift in a listed file is a report item (Sam 2026-12-04); a reach in a file with no entry is kept failing by Sam's ruling 2026-12-04 (board ask colophon/alarm-unlisted-hazard-sites, option 1) |
| `tests/test_private_handle_access_census_report_mode.py` | A | client | tests of the private-handle census's report mode and its 4 alarm line |
| `tests/test_procedure_front_doors_lint.py` | A | client | code-shape rule for two entry points |
| `tests/test_process_group_killpg_lint.py` | U | client | a group kill that hits the multiprocessing resource tracker leaks POSIX semaphores machine-wide (exhaustion on macOS) |
| `tests/test_ps_command_width_lint.py` | U | client | ps output cut at COLUMNS makes a match on the tail of a command line miss; weak,; class confirmed by Sam 2026-12-04 |
| `tests/test_ps_proc_sites_have_windows_branch_lint.py` | U | windows | a ps or /proc read with no Windows branch fails on a Windows user's box |
| `tests/test_psql_subprocess_encoding_lint.py` | A | test-harness | text-mode psql calls in tests name an encoding |
| `tests/test_q81g7_history_readers_are_public_qualified.py` | U | client | readers of the Liquibase tables name the schema, or a user's client reads the wrong one; class confirmed by Sam 2026-12-04 |
| `tests/test_q81g7_manager_tripwire.py` | A | test-harness | no test reaches a real service manager with a mutating verb: protects a developer's box |
| `tests/test_quarantine_nightly_workflow.py` | A | ci | the nightly quarantine workflow keeps the CI cost rules: CI wiring |
| `tests/test_rdr155_p4b_deletion_gate.py` | A | client | the Chroma-era deletion set stays deleted |
| `tests/test_rdr188_tripwires.py` | U | client | zero client Voyage consumption on the search path: a regression spends a user's paid quota |
| `tests/test_rdr192_pins_not_integration_marked_lint.py` | A | test-harness | pins must run in a routine gate |
| `tests/test_rdr223_ownerless_route_literals_lint.py` | A | test-harness | tests reach ownerless routes only with a reason |
| `tests/test_rdr223_p33_dead_chunk_write_paths_gone.py` | A | client | deleted code stays deleted |
| `tests/test_rdr229_census_line_free.py` | A | release | the census `--check` modes ignore line numbers and still fail on an added, removed or changed row; tests of the comparison, on small trees |
| `tests/test_rdr229_gate_latch_never_deleted_lint.py` | U | engine | nothing in the product may update or delete the gate latch of a user's database |
| `tests/test_rdr229_non_stranding_inventory.py` | A | test-harness | the non-stranding guard tests all still exist |
| `tests/test_rdr229_p22_census.py` | A | client | census after parsers moved |
| `tests/test_rdr229_p31_move_template_census.py` | U | engine | a registered data move that fails CHECK 23514 fails on a user's rows |
| `tests/test_rdr229_p31_writer_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `tests/test_rdr229_p35b_continue_list.py` | U | engine | the list of gated changesets must match, or a user's rename waits wrongly; class confirmed by Sam 2026-12-04 |
| `tests/test_rdr229_p35b_reader_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `tests/test_rdr229_p35b_rollbacks_restore_last_definer_lint.py` | A | engine | no user runs these rollbacks (the module says so); a rollback-shape rule |
| `tests/test_rdr229_p35c_i8_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `tests/test_rdr229_p35c_java_reader_census.py` | A | engine | ledger-freshness census: a red is fixed by regenerating its TSV; A on Sam's ruling 2026-12-04 (its engine sites are covered by behaviour tests) |
| `tests/test_rdr231_note_scheme_literals_lint.py` | A | client | note scheme spelled in one place: code-shape |
| `tests/test_rdr237_extraction_method_vocabulary.py` | A | client | the marked check scans src for a retired value; the other tests are product tests, outside the class system |
| `tests/test_rdr_close_postmortem_collection_lint.py` | A | plugin | no error a user sees |
| `tests/test_rdr_close_tripwire.py` | A | docs | RDR lifecycle drift at the close step: repository process |
| `tests/test_rdr_skill_status_literals_lint.py` | A | plugin | no error a user sees |
| `tests/test_real_autostart_unit_guard.py` | A | test-harness | a test run must not change a developer's real autostart unit |
| `tests/test_rehearsal_container_guard_lint.py` | A | release | rehearsal scripts refuse to run outside their container |
| `tests/test_release_artifact_log_event_rot.py` | A | release | release-only procedures grep for events that still exist; the two table counts are report mode, each fails only above 3 entries (Sam 2026-12-04); a dead literal in a positive grep still fails |
| `tests/test_release_artifact_log_event_rot_report_mode.py` | A | release | tests of the log-event rot check's report mode and its two 3 alarm lines |
| `tests/test_release_artifact_verb_rot.py` | A | release | the nx verbs that release-only artifacts (repo skills, e2e and release scripts) run must exist: release procedures, not a user surface |
| `tests/test_release_battery_propagation_wait_summary.py` | A | release | release battery keeps its wait summary |
| `tests/test_release_battery_refuses_moving_tree.py` | A | release | the battery refuses a tree a peer can move |
| `tests/test_repo_only_references_lint.py` | U | plugin | text a user reads names no file only a checkout has |
| `tests/test_retire_keys_no_trigger.py` | U | engine | the retire-keys routes have no automatic trigger: no automatic deletion of a user's data |
| `tests/test_retired_command_callers_lint.py` | U | plugin | a shipped hook invokes a command that can only refuse, so its work silently never happens |
| `tests/test_review_agent_verdict_vocabulary_lint.py` | A | plugin | no error a user sees |
| `tests/test_rlkgu_per_record_catch_tripwire.py` | A | client | per-record exception-catch shape rule, a recurrence guard |
| `tests/test_run_ladder_credentials.py` | A | test-harness | harness credential path |
| `tests/test_scenario_wiring_lint.py` | A | test-harness | scenario journey layer cannot vanish |
| `tests/test_sensitivity_include_literals_allowlist.py` | U | client | which code may read sensitive chunks: a privacy property |
| `tests/test_sensitivity_scope.py` | U | client | behaviour of the sensitivity scope that hides sensitive chunks from a model |
| `tests/test_service_ci_bytes_lint.py` | A | ci | two cuts that keep Service CI disk writes down |
| `tests/test_service_identity_lint.py` | U | windows | os.getuid does not exist on Windows; a call outside the helper crashes there |
| `tests/test_service_jooq_codegen_skip_behaviour.py` | U | ci | build-time codegen skip logic; U, keep it blocking (Sam 2026-12-12, RDR-258 batch 3) |
| `tests/test_service_jooq_codegen_skip_lint.py` | A | ci | build-time codegen skip wiring |
| `tests/test_service_start_uncontained.py` | U | windows | a detached start must not be job-contained or Windows kills it with the caller |
| `tests/test_session_start_cold_start_allowance.py` | U | plugin | a SessionStart hook cancelled by a cold uv start prints nothing to a user |
| `tests/test_settings_docs_lint.py` | U | docs | docs/settings.md lists the keys, types and defaults the settings helper accepts; a user reads it |
| `tests/test_shell_continuation_lint.py` | A | test-harness | a backslash continuation lands on a comment line in an e2e script |
| `tests/test_shipped_procedures_lint.py` | U | client | shipped procedures parse and reach a built wheel |
| `tests/test_shipped_text_names_no_retired_store.py` | U | docs | text a user reads names the storage nexus has |
| `tests/test_skill_routing_census.py` | A | plugin | tests of a measurement instrument for skill routing; no failure a user receives |
| `tests/test_skip_bound_lint.py` | A | test-harness | environment-keyed skips have a bound (non-vacuity); the allowlist total is report mode, fails only above 19 (Sam 2026-12-04); an unlisted unbounded site still fails; report mode (batch 4, Sam 2026-12-19) |
| `tests/test_skip_bound_lint_report_mode.py` | A | test-harness | tests of the skip-bound lint's report mode and its 19 alarm line |
| `tests/test_spawn_tripwire.py` | A | client | a tripwire that only logs when a spawn runs from a stale generation; it never fails a user |
| `tests/test_stale_dim_table_reference_lint.py` | A | engine | retired table names stay out of the repo; report mode (batch 4, Sam 2026-12-19) |
| `tests/test_storage_boundary_lint.py` | A | client | no storage opens outside the substrate: architecture rule; the direct taxonomy-write count is report mode, fails only above 4 sites (Sam 2026-12-04); a write in a file with no entry is kept failing by Sam's ruling 2026-12-04 (board ask colophon/alarm-unlisted-hazard-sites, option 1) |
| `tests/test_storage_boundary_lint_report_mode.py` | A | client | tests of the storage-boundary lint's taxonomy-write report mode and its 4 alarm line |
| `tests/test_storage_touch_guard.py` | A | ci | tests of the storage-touch ratchet's guard: CI tenant cost |
| `tests/test_storage_touch_guard_real_paths.py` | A | ci | the storage-touch guard on the real tenant paths: CI tenant cost |
| `tests/test_storage_touch_guard_report.py` | A | ci | the storage-touch ratchet's report: CI tenant cost |
| `tests/test_structlog_event_names.py` | A | client | event-name style; the count of prose events is report mode, fails only above 37 (Sam 2026-12-04); report mode (batch 4, Sam 2026-12-19) |
| `tests/test_structlog_event_names_report_mode.py` | A | client | tests of the event-name lint's report mode and its 37 alarm line |
| `tests/test_subprocess_text_encoding_lint.py` | U | client | a text-mode subprocess without an encoding fails to decode on a user's box; class confirmed by Sam 2026-12-04 |
| `tests/test_suite_lease_unguarded_lint.py` | A | ci | CI never opts out of the suite lease |
| `tests/test_t2_domain_store_count_docs.py` | A | docs | a count in prose agrees with the facade |
| `tests/test_t2_retention_and_signature_guidance.py` | U | plugin | model-facing plugin text about T2 stays accurate |
| `tests/test_t3_singleton_leak_lint.py` | A | test-harness | fixtures that seed the T3 singleton un-seed it |
| `tests/test_tables_lint.py` | A | client | closed-vocabulary tables are well formed: repo shape |
| `tests/test_text_io_encoding_lint.py` | U | client | a text-mode file call without an encoding fails on a user's locale; class confirmed by Sam 2026-12-04 |
| `tests/test_thread_target_patch_lint.py` | A | test-harness | a test enters patches on its own thread; report mode (batch 4, Sam 2026-12-19) |
| `tests/test_tmp_root.py` | A | test-harness | decision of where pytest temp goes (RDR-258 names tmp_root as unclassed; it only moves test I/O) |
| `tests/test_tuple_error_table_pin.py` | U | engine | the engine and client must agree on the 14 typed errors and statuses |
| `tests/test_tuple_template_doc_paths_lint.py` | A | docs | template docs cite paths that exist |
| `tests/test_tuple_watch_deletion_census.py` | A | client | deleted code stays deleted |
| `tests/test_tutorial_eval_stubs.py` | A | plugin | the tutorial evals' stub `nx`, memory stand-in and graders behave as the cases assume, before a paid run |
| `tests/test_tutorial_lessons.py` | U | plugin | the shipped tutorial skill names only nx commands and MCP tools that exist, and each lesson has its shape: a learner following a lesson runs what it names |
| `tests/test_user_facing_text_names_no_person.py` | A | client | CLI text names no person of the project: a wording lexicon, the same class as `test_user_wording_lexicon` |
| `tests/test_user_surface_verb_rot.py` | U | docs | every nx command a user is told to run exists (RDR-258 table: U) |
| `tests/test_user_wording_lexicon.py` | A | plugin | a lexicon scan of wording, the same shape as the scrub gate; no failure a user receives |
| `tests/test_vw594_fence_coverage_gate.py` | A | test-harness | test-isolation fence coverage; report mode (batch 3, Sam 2026-12-12) |
| `tests/test_walk_site_ratchet.py` | A | client | count of all_documents walk sites: a cost ratchet; fails only above 20 calls, every disagreement with the table is a report item (Sam 2026-12-04) |
| `tests/test_walk_site_ratchet_report_mode.py` | A | client | tests of the walk-site ratchet's report mode and its 20 alarm line |
| `tests/test_web_install_size_rows.py` | A | docs | numbers in published prose: counts are class A by this doc; report mode (batch 4, Sam 2026-12-19) |
| `tests/test_windows_gate_driver.py` | A | windows | shape pins of the hand-run Windows gate driver: apparatus |
| `tests/test_windows_gate_signed_in.py` | A | windows | shape pins of the Windows gate's signed-in checkpoint: apparatus |
| `tests/test_windows_git_guard_job_workflow.py` | A | ci | shape pins of the native-Windows git-guard job in the rehearsal workflow: CI wiring |
| `tests/test_windows_kill_primitives_census.py` | U | windows | SIGKILL, killpg and getpgid do not exist on Windows |
| `tests/test_windows_phase5_gate_script.py` | A | windows | shape pins of the Windows Phase 5 gate script: apparatus |
| `tests/test_windows_portability_lint.py` | U | windows | a POSIX-only import at module scope crashes a Windows client |
| `tests/test_windows_release_legs_workflow.py` | U | ci | shape pins of the Windows release legs (switch, label, cache key, asset set, signing step); CI wiring, though a mis-signed Windows engine asset would reach a user; U on Sam's ruling 2026-12-04 for the cosign signing-step pin |
| `tests/test_wire_contract_pairing_lint.py` | U | engine | both-halves wire change tripwire (RDR-258 table: U) |
| `tests/test_workflow_dispatch_ref_lint.py` | A | ci | a dispatchable workflow must not hard-pin the branch it checks out |
| `tests/test_workflow_run_pipefail_lint.py` | A | ci | workflow run blocks set pipefail |
| `tests/test_z0o2p12_note_write.py` | A | client | the marked check scans for one copy of the metadata map (code shape); the other tests are product tests of the note writer, outside the class system |
| `tests/test_z0o2p24_client_version_header.py` | A | client | clients name their version in a header: engine logging |
| `tests/test_z0o2p_note_writer_landing.py` | A | client | mixed module: the check is the AST scan that no source function but the listed producers calls `put_note` (a code-shape rule); the other tests are product tests of the note writer; the one check test is in report mode (batch 4, Sam 2026-12-19) |
