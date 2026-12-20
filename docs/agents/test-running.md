# Test running details

Moved from AGENTS.md on 2026-10-14 (nexus-2ziaz); AGENTS.md keeps only the per-turn rules and links here. A `§ <heading>` reference below names a section of AGENTS.md or of a sibling file; [README.md](README.md) maps each heading to its file.

`-n auto` is capped automatically to what this machine's SysV shared-memory
budget can support (nexus-6qp25). Each worker boots its own Postgres
substrate, each substrate holds one segment against `kern.sysv.shmmni`, and
that budget is shared with every other cluster on the box — a running gate, a
peer's suite, a cluster orphaned by a killed battery. Past the limit `initdb`
fails and every substrate-backed test errors at SETUP, so the run reports
thousands of setup errors that read as catastrophic breakage rather than as
resource contention. The cap binds only when headroom is genuinely low and
prints the reason when it does; `NX_XDIST_NO_CAP=1` opts out. If you see that
wall of setup errors anyway, look at `ipcs -m` before you look at the diff.

Unit tests use the in-process `InMemoryVectorClient` (`nexus.db.inmemory_vector_store`) + bundled ONNX MiniLM — no API keys or network; engine-substrate tests self-provision a local service (`ensure_engine`/`mint_test_tenant` in `tests/_engine_substrate.py`) or skip. **After any pull/rebase or edit touching `service/` (a comment in a Java file or a changelog XML counts: the gate is mtime-keyed), run `scripts/build-gate-jar.sh`** — the substrate's freshness gate rejects a stale jar, lint-marked tests included (tests marked `needs_stamped_jar` also skip on an unstamped one), and a session start now refuses on it (exit 75, one line naming `scripts/build-gate-jar.sh`; the same preflight refuses when the pinned engine tag's PG bundle is not downloadable, and `NX_TEST_T2_SUBSTRATE=none` skips it). A jar rebuilt DURING a run is a different case: the preflight has already passed, so that run still reports a wall of setup errors that is not a test failure. Never backdate mtimes to get past it; rebuild. **A test gets a tenant only when it asks** (a `t2_tenant`/`t2_service_env` parameter or `@pytest.mark.t2_tenant`); one that reaches storage without it fails at teardown naming itself, `NX_TEST_T2_SUBSTRATE=none` provisions nothing, and the `per-test` hatch is retired (nexus-j23ni, nexus-llo7w; [`tests/AGENTS.md`](../../tests/AGENTS.md) § The tenant is opt-in). Test-authoring directives (scenario journeys, lint bucket, contract-suite patterns, parametrize rules) live in [`tests/AGENTS.md`](../../tests/AGENTS.md).

## Hand runs and develop CI

nexus-clmlb (labrun RDR-001 lever 3, approved by Sam 2026-10-18). In the week of 2026-10-11 to 10-18, 91 hand full-suite runs through `scripts/watched_pytest.py` took about 1,108 GB-h, two thirds of the lab pool's hand memory-hours; 53 of them ran 10+ minutes on 16+ CPUs, mostly repeating develop CI on the same commit, and hand `lab-l` grants are the longest wait agents see (p90 about 17 minutes).

1. **Iterate on a selection.** Run the tests of the modules you changed (a path list, a `-k` expression or a `-m` marker) on chas: `lab-run -c lab-m -- python3 scripts/watched_pytest.py --stall 180 --status <file> -- uv run pytest <paths>`. `watched_pytest.py` prints a one-line hint when its command selects nothing. Name the status file `<something>status<something>.json` at the worktree root, or put fetched output under `lab-out/`: git ignores both, so a commit that builds its paths from `git status` cannot take them along (nexus-0asrr).
2. **One green full run per tree.** A green full run of a tree (the same sha, clean) is not repeated by anyone, whoever ran it: an implementer hands on the sha and the status file, and the reviewer or orchestrator reads them instead of rerunning. Once the commit is on develop, its CI run is the verdict (`gh api repos/Hellblazer/nexus/commits/<sha>/check-runs`): every develop push runs the Python shards and the lint bucket, and a push touching `service/**` also runs Service CI's Java job. An agent that cannot see CI asks the session that pushed instead of rerunning. A review fix round reruns its reds plus the tripwire for its change class; a round that touches only a test or a doc file does not trigger a full run.
3. **A hand full suite is announced with its reason**, in the announcement to the pool owner, carrying three things: the change class it is for and the run that class requires (the full Python suite for a change under `src/nexus/` or `service/`, the full Java suite and integration group for an engine change, the lint bucket for a new test file: this pre-push practice is unchanged, because CI runs only after the push); the tree sha; and that no green full run of that tree exists. "Pre-push" alone is not a reason. The other reasons are a selection CI cannot run (a Linux-only test from a Mac, a host-specific gate) and a flake being bisected. When two sessions stack commits, the last to push owns one full run on the combined tree. The release battery is unaffected.
4. **Where.** Full Python suites run on chas inside a `lab-l` grant through `watched_pytest.py`, with the gate jar built first ([self-hosted-runners.md](self-hosted-runners.md)); `-n auto` inside a grant sees the grant's cores. Engine builds and Java suites go through `scripts/mvnw-leased.sh --lab-run <class>` (or `scripts/build-gate-jar.sh --lab-run <class>` for the gate jar), never wrapped in `lab-run`. Inside a grant the worker count is also clamped to the grant's memory at 4 GiB a worker, a full suite's measured peak plus headroom (`tests/_xdist_cap.py`): lab-s 1, lab-m 4, lab-6c18g 4, lab-l 12, lab-xl 24, lab-mac-s 1, lab-mac-m 2. A full suite at more workers than lab-l's 12 belongs on lab-xl.

   | run | class |
   |---|---|
   | full pytest suite (no -k, no -m, no path or node id) | `lab-l` |
   | `pytest -m lint`, or a targeted pytest run | `lab-m` |
   | full `mvn verify` | `lab-l` |
   | targeted maven run (`-Dtest=`) | `lab-m` |

   `lab-6c18g` is CI's class and is never used for hand runs.

   A hand Maven line stops early too: add `-Dsurefire.skipAfterFailureCount=5` to a `-Dtest=` or full-suite line. Surefire then stops scheduling tests after about five failures (the count is not exact across forks) and the run exits red, so a broken tree does not spend 60 minutes before it says so. It is on hand lines only: no `pom.xml` carries it and CI's Maven steps do not pass it, so a CI run still reports every failure. Exceptions that need the whole suite to finish (`-Dnexus.ddl.count=true`, a census run) leave it off. A class tagged `class_a` (a Java gate in report mode, RDR-258) is in the pom's default excluded groups, so a `-Dtest=` hand run of it runs zero tests unless the line also carries `-Dtest.excluded.groups=integration,measurement`.
5. **A refused or queued full run is logged**, per user per host, to `${XDG_STATE_HOME:-$HOME/.local/state}/nexus/lease-events.log` (`NX_LEASE_EVENTS_LOG` for a shared path); fields in [engine-service-release.md](engine-service-release.md) (the paragraph on the `suite` lease).
6. **A second substrate-heavy run queues; on a Mac laptop the conftest enforces `lab-remote`** (nexus-tvt6u). The suite lease no longer refuses a second run by default: it waits up to 30 minutes for the holder, prints the holder and the time waited once a minute (which also keeps `watched_pytest.py`'s stall clock from killing it), then runs; a wait that runs out exits 75 naming the holder. Waiters are served in arrival order (a ticket under `suite.queue`, touched on every pass; a dead or 30-second-silent ticket is skipped), the budget is read on the monotonic and the wall clock so a sleeping Mac does not stretch it, and a run that queued re-reads the worker caps once it holds the lease (nexus-74bc6). `NX_SUITE_LEASE_WAIT=0` keeps the immediate exit 75. Runs with `NX_SUITE_LEASE_WAIT=0` or `NX_SUITE_LEASE_UNGUARDED=1`, and the shell build lease's `hold` (`host.sh`), take no ticket and can take a free lease ahead of the line. Inside a lab-run grant (`LAB_CPUS`/`LAB_MEM_MB`) on Linux the lease steps aside and lab-run is the only queue; it admits by CPU and memory, so it does not keep two `lab-l` suites apart on chas. A macOS `lab-mac` grant is admission only: the lease is still taken there (`tests/e2e/macos-guest/host.sh` reads it). On macOS with no grant, `tests/conftest.py` `_refuse_heavy_laptop_run` now enforces the global rule that any `-n` run is heavy: an xdist run with more than one effective worker whose `NX_TEST_T2_SUBSTRATE` is not `none` (the engine can boot) exits 75 naming `lab-remote -c <class> -- uv run pytest <the same args>` (`<class>` from the table under rule 4: `lab-l` only when the args select the whole suite, `lab-m` otherwise). An `-n` that came from `PYTEST_ADDOPTS` is included in that line. `NX_LOCAL_HEAVY=1` opts out (a stderr line says so, and a `local_heavy` line with the worker count and the optional `NX_LOCAL_HEAVY_REASON` goes to the lease events log, rule 5) for a run that needs claude, bd or the laptop's credentials; a serial or `-n 1` run, `--collect-only` and `NX_TEST_T2_SUBSTRATE=none` are not refused. `tests/e2e/release-preflight.sh` reports a pytest leg stopped by the lease as `suite lease held by <holder>`.
7. **Launch a session's background run through `nx identity work run`** (RDR-253 Step 6). A `lab-remote` hand run is `nx identity work run --kind remote-run --ref <label> -- lab-remote ...`, and a background watcher loop (a CI or log until-loop) is `nx identity work run --kind watcher --ref <label> -- <the loop>`. The row it registers is what the restart's ready check and the compaction checkpoint read, so a run started without it can be cut off by a restart nobody warned about. The wrapper never fails the run: with no identity or no engine it just runs the command.
8. **`scripts/lab-preflight -- <argv...>` tells `lab-remote` before dispatch that the command would exit 75 at session start** (labrun-0uy.2.4, nexus-zzbtl): it exits 75 with one line naming `scripts/build-gate-jar.sh --lab-run lab-m` (run it in the copy first, or `NX_TEST_T2_SUBSTRATE=none`) when a pytest run whose `NX_TEST_T2_SUBSTRATE` can boot an engine (anything but `none` and the retired values; `-m lint` and `--collect-only` still boot) finds `service/target/nexus-service-1.0-SNAPSHOT.jar` absent, which a `lab-remote` copy always is until the jar is built, or STALE by the session start's own test (`_service_fixture.jar_freshness_skip_reason`, mirrored in `jar_staleness`: a file under `service/src/main/java`, the db changelog and vendor trees or `service/src/build` is newer than the jar or `service/target/.gate-jar-key`; the traced native-image metadata, the pom and the other resources are not read, here or there; `tests/scripts/test_lab_preflight.py` pins the trees, the marker and the verdict to the fixture's). The argv is literal, as `lab-remote` runs it: only a `bash -c` / `sh -c` script is shell text, split at `&&`, `;`, `|` and newlines, its pytest judged with the `NX_TEST_T2_SUBSTRATE` that an `export` or assignment before it sets; a script that sources a file, `eval`s or otherwise names the variable is not judged (warning, exit 0). A command line that builds the jar itself (`build-gate-jar.sh`, `mvnw-leased.sh`, `mvnw`, `mvn`) skips the jar checks. Warnings on stderr, never a refusal: a held suite or service build lease in the copy, and no docker daemon answering `docker info` in 3 s (the engine substrate boots the PG bundle; only the docker-postgres tests need one). A command that only mentions pytest and any error of its own exit 0. A lease held by another copy and a half-written jar are out of scope. Stdlib only, no network.

9. **Select what the change reaches** (RDR-258 (f)): `pytest --maxfail=5 $(scripts/select_affected_tests.py --base origin/develop)` (`--maxfail=5` stops a hand run after the fifth red; a `--proof` run carries none, and the push gate refuses a proof whose command does) runs the test files that import a changed `src/nexus` module directly or through any chain, that name a changed non-Python file (path, basename or pathlib chain; a test that names it only through a directory literal or a glob is left to develop CI, under the cutoff as over it, and `--full-closure` prints it), or that `scripts/meta_tests.py` and `scripts/select_docs_reader_tests.py` pick; `--explain` says why each file was picked, `--range <before>..<after>` replays a push, `--max-depth N` is a smoke tier. A selection over 30% of the test files is cut to the direct tier (changed tests, direct importers, path and basename readers, docs and route readers; stderr says so and that develop CI runs the full suite), so a change to `tests/conftest.py`, `pyproject.toml`, `uv.lock` or a helper the root conftest loads no longer prints `tests`; `--full-closure` restores the whole closure and that output. A `service/` change prints the `scripts/mvnw-leased.sh` line for the touched engine classes and selects the Python files naming a `/v1` route the changed Java serves (and, while the selection is under the cutoff, every file that boots the engine; `--no-service-substrate` drops those). It also selects, in both tiers, the test files that name a snake_case engine table the changed Java or `db/` changeset reads or writes (nexus-8ps97: a repository-layer file serves no route; a jOOQ constant, a name in a SQL string or a changeset statement, comments ignored; the test side is a name, attribute or keyword or a word of any string, any case and length) and those that import a `src/` module whose file name carries the table. A table more than 100 test files name is skipped with a note. These table readers sit outside the cutoff: they do not count toward the 30%, so they never tip a selection over it and drop the engine-booting set. Measured on single repository files they add a median of about 40 files, p90 about 166, at most about 225 (8-9% of the suite). Run `scripts/meta_tests.py run` beside it: the lint and census tests it selects carry marks the default `-m` deselects. It is a hand lane, not a replacement for the full run on the release PR. Replayed over 124 develop pushes (measured before nexus-8ps97 added the table readers) whose pytest jobs went red, the cutoff gives a median selection of 8% of the test files, 16% at the upper quartile and 50% at most (none selects everything); it carries 16 of the 40 diff-caused reds the uncapped closure carried 27 of, and develop CI's full run catches the other 11.

10. **Checks that only CI runs have a lab twin before a lane stacks**. `scripts/lab-entry-conditions.toml` lists each such check with its lab command: Service CI's integration-ran assert and the other post-suite asserts over the lane's own surefire reports, the native jar listing, the CA-3 bundle build, live test and Liquibase-against-bundle smoke (every changeset lane triggers them), the native embedded-resources check (a partial twin: chas has no GraalVM, so it is `ResourceConfigCensusTest` plus the checker's unit tests, and a real binary stays the PR trip-wire's job), the pipefail lint (a partial twin: one file of the lint bucket), and leg A of `scripts/upgrade_boot_writes.py` with `NX_GATE_JAR_CACHE=off` on the stack tip. Every other script or test file a CI step runs is listed as excluded with its step and reason. The twins that need docker or a primed model say `conditional` and have not yet run on a lab host. `tests/scripts/test_lab_entry_conditions.py` parses `ci.yml`, `service-ci.yml` and the composite actions and fails when the list and CI disagree; its sweep is keyed on repo scripts and test files, so a CI step that runs neither is covered only where the list's `[[script_less]]` names it, and the release and nightly workflows are not swept.

11. **Run stage 0 first** (report mode, owner release). `uv run python scripts/stage0_checks.py` (from the checkout, base `origin/develop`, tip HEAD) runs the seconds-scale checks together before any long run: the five RDR-229 census `--check` scripts, the push gate's light legs (file-size, changelog, context-budget, ruff, wire-ledger), `scripts/meta_tests.py run -- -n 4` (about 3 minutes; it was 6.5 serial; on a laptop, with no `lab-run` and no `NX_LOCAL_HEAVY`, `lab-remote -c lab-m ... -- -n auto` instead), and, when `service/` is in the range, the seven Java source-walker classes in one `mvnw-leased.sh` run (`--with-java` forces it; on a lab host add `--java-lab-class lab-m`). While the committed meta-surface manifest is stale (every meta-test listed as "run whatever the diff") the meta-tests leg reports UNVERIFIED, names the cause and runs nothing; `scripts/meta_tests.py build` (a lab run) rebuilds the manifest and clears it. An empty outbound range skips the meta-tests leg (`PUSH_STAGE0_SKIPPED meta-tests reason=...`); a docs-only range does not, because lint and census meta-tests read docs/ and CI's docs-only lane runs neither. A hand run runs the leg inline on this checkout and waits for it. Off a lab host it goes through `lab-remote` as the job does (same command, same exit mapping, within the leg's 900 s bound): from this checkout when it is clean and HEAD is the tip, else from the job's fixed-path worktree of the tip, in which case the leg reads only the tip's tree and a tip that is not HEAD is judged too. Lab-remote missing, its exit 75, 97, 98, 255 or 130, a killed run (above 128) or the bound passing is UNVERIFIED, never red; a real non-zero exit or an exit 0 with no verdict line is red. In the push (`--meta-background --launch-note FILE`, which `git-push-develop.sh` passes) stage 0 still runs `meta_tests.py select` on the tip's tree (a stale manifest there makes the job run every meta-test, with the staleness alarm still printed) and then reports the leg as `deferred` (`PUSH_STAGE0_DEFERRED`; neither green nor red, `--enforce` does not refuse on it) and writes the tip, tree and base to the note. `git-push-develop.sh` starts the job (`scripts/stage0_meta_bg.py launch`) only after PUSH_OK and prints `PUSH_STAGE0_BACKGROUND meta-tests log=<path> verdict=<path>` there; a refused push, the print-only first step of `--allowed-paths-from-range` (exit 7) and a Ctrl-C start none. The job is detached (new session, its own worktree at the tip, 30 minute bound; the coordinator's decision, 2026-12-16), and the push never waits for it. On a lab host (`lab-run` on PATH) or with `NX_LOCAL_HEAVY=1` it runs `meta_tests.py run -- -n 4` there. Anywhere else, a laptop, it runs `lab-remote -c lab-m --wait <min> -- uv run python scripts/meta_tests.py run --base <base> -- -n auto` from the tip's worktree (no `--host`; the wait is half the bound), because any `-n` run on a laptop goes through lab-remote. That worktree has one fixed path per repository (`<dir>/meta-remote/<repo hash>/nexus-meta-tests`, made and removed around each run), since lab-remote names a host copy by the worktree's path: a new path per push would send the whole tree and build a `.venv` on the pool host every time. A job whose slot another job holds uses a path of its own. A signal to the job sends TERM to lab-remote, which closes its ssh so the host ends the command, and KILL after 45 s (`NX_STAGE0_META_STOP_S`) if it is still there. Its files sit in `<TMPDIR>/nx-stage0-<uid>/`, named `<tree>.<base12>.meta.*`: `.log`, `.verdict.json` (`result` green, red, aborted, error or unverified, with the exit code, the seconds and `finished_at`; `unverified` is the remote route only: lab-remote missing from PATH, its exit 75, 97, 98, 255 or 130, a run killed with a code above 128, or the time bound passing while it queued; nothing was judged, so it is neither green nor red), `.start.json` (the pid and start time) and `.lock`. The job holds an `flock` on the lock file for its whole life and hands it to the meta-tests process, so the lock, not the start note's pid, tells a running job from a dead one; a second launch for the same tree and base finds it held and says `already running`, and a base or tree that differs is a separate job with separate files. A KILL of the job cannot clean up and can leave a worktree entry that needs `git worktree prune`. A red is announced only by the `PUSH_STAGE0_LAST_BACKGROUND result=<green|red|aborted|error|unverified|running|none> tree=<12> age=<min> verdict=<path>` line every stage 0 prints for the newest job (whatever its tree; report mode, never a refusal) and by CI: census tests are gated by the pytest shard matrix, lint tests by the lint bucket. A leg that reads the checkout (the meta-tests run inline on a lab host or with `NX_LOCAL_HEAVY=1`, the Java run, the release legs) is UNVERIFIED too when the tip is not HEAD; the inline meta-tests leg on a laptop reads the tip's tree and is not. It prints every red in one `PUSH_STAGE0_REPORT` block and exits 0; `--enforce` exits 1 on a red. `--release` adds the release Step 0 floor check, Step 8's greps and pytest lines, the first-run triage gate and `plugin-out-of-repo-gate.sh --static-only`; `--paired-deploy <tag>` and `--require-windows <tag>` pass the floor check its paired-deploy and Windows variants. `scripts/git-push-develop.sh` calls it before the scope audit, the develop-red hold and the lock (`--stage0 report|enforce`, `--skip-stage0 '<reason>'`) and hands its results to `push_check_gate.py` through a file keyed by the tip commit, its tree and the base (private directory, owner and mode checked), so a light leg runs once per push.

12. **See what a push needs before you make proofs**: `scripts/git-push-develop.sh --plan` (no shas, from inside your worktree; `--source`, `--remote` and `--branch` as for the push) prints the checks `origin/develop..HEAD` reaches and each required proof (docs-readers, write-seam) with its lab-remote, jar-build and `watched_pytest.py` command lines, the stress proof as optional, and the push command with the `--proof` flags added. It runs no check and pushes nothing. Make proofs after your final commit; a develop move voids all but the carried docs-readers proof. Its `limits` lines say what it does not predict.

labrun measures the change a week after it lands: `kind=hand` full-suite lines in chas and qwent `/var/log/lab-runs.log` whose commit already had a finished develop CI run, and full-suite runs on a sha that already had a green hand full run.

## Flake quarantine (RDR-258 Phase 5, nexus-2jomg.6)

The `quarantine` marker marks a flaky pytest test listed in `tests/quarantine.toml`. It is never written in a test file: `tests/_quarantine.py` (loaded by the root conftest) applies `@pytest.mark.quarantine(since=, deadline=, bead=)` at collection from the registry. **Being listed takes a test out of the merge gate** (Sam, 2026-11-30, no overdue check in the gate): the default `addopts` carry `not quarantine`, so the pytest shards, the census job and a hand run on the default selection skip it, and Service CI's two `mvnw test` steps (main suite and integration group) pass a `-Dtest` exclusion for java entries (`quarantine_report.py select --kind java --format surefire-exclude`; this needs `python3` on the host before the suite). The `lint`, `test-docs-readers`, `scripts/meta_tests.py` and integration legs carry their own `-m`, so they still run a quarantined test: an integration-marked entry still gates in the integration legs. To run the quarantined tests by hand, pass `-o addopts= -m quarantine`.

- **The registry.** One `[[quarantine]]` table per test: `nodeid`, `kind` (`pytest`, a path-qualified pytest id; or `java`, `Class::method`), `since`, `deadline`, `bead`, `reason`, `source` (the sha256 of the candidates file's bytes, as committed), and for a pytest entry `path_source` (how the report found its file path). Add entries with `scripts/quarantine_report.py add --candidates <file> --bead <id> --reason <text> <nodeid>...`: the file is `red_run_report.py candidates` output, plain or `.json.gz`; `add` reads its `candidates` array, refuses a nodeid the file does not name, refuses a pytest row the report found no file path for (`path_source` none, or no path in the id: no run can collect it), and accepts a nodeid found only under `unattributed` solely with `--review <the 2-week review's reference>` and one nodeid per call (the ref is stored in the reason; Sam's ruling: the review moves each test it confirms flaky into quarantine, one decision at a time). `--since` may be today or yesterday (UTC).
- **The 14-day rule** (Sam, 2026-11-27). `deadline` is `since` + 14 days, checked whenever the registry is read. The code checks the format and that sum; `since` and the `--review` reference are policy it does not check (a hand edit of `since` resets the clock). Past the deadline the test is fixed or deleted and its entry removed by hand (a passing test is not released by any job). `scripts/quarantine_report.py` lists each entry's age, deadline and days left, flags an overdue one, and exits 1 on any; `--junit <file or dir> [--expect-all]` joins a run's results.
- **One check on the registry.** A malformed registry (a deadline that is not since + 14 days, a missing field, a duplicate) fails every pytest run before it starts, serial or xdist, exit 4 with the reason. An entry no test has never aborts an ordinary run, scoped or full; in the nightly, pytest itself exits 4 on a nodeid it cannot find, which is red.
- **The nightly** (`.github/workflows/quarantine-nightly.yml`; schedule and dispatch only, from main once it lands there). Four jobs. A hosted `prepare` reads the registry (a malformed one fails it) and, only when a pytest entry exists, builds the service jar. The `pytest` job runs on the pool (`lab-6c18g`, ci.yml's shard handling: host probe, shared venv, bytecode on `/dev/shm`; `NX_CI_POOL=off` falls back to `ubuntu-latest`) with `-n 4`, the shards' worker count, and `NX_ALLOW_PROD_WRITE` as ci.yml's integration jobs set it, so an entry under `tests/integration` runs (the engine substrate is the same as every other test's; no VOYAGE key is passed). The `java` job runs on `lab-16c16g` (Service CI's class, which has Docker for the jOOQ codegen) through surefire `-Dtest=Class#method` with the group exclusion cleared. Each runs its selection `NX_QUARANTINE_PASSES` (5) times: a flake that fails 1 run in 5 shows in a night with probability 0.67. Three of the first 13 candidates failed only on hosted runners and will rarely reproduce on the pool.
- **What the nightly reads as red.** Each pass's exit code goes through `quarantine_report.py classify`: 0 is fine; 1 is fine only when that pass's junit has a failed or errored testcase (a quarantined test failing is the expected state); anything else is red, and so is exit 1 with no failed testcase (a conftest guard verdict, a collection or build error). A guard verdict that fires in a pass where a quarantined test also failed reads as that failure and is not red. A broken engine substrate shows as setup errors in the junit, which read as failures, so the job stays green: the report's "failed k of N" is where it shows. An entry whose module skips at import on the pool has no examined run and reads as not run. A hosted `report` job prints each test's results (`passed N of N`, `failed k of N`), age and deadline, and is red past a deadline or when a listed test was never examined (no testcase, or only skips). An empty registry prints "0 quarantined" and starts nothing else. The pass count and the run times are estimates until the first runs.

## Native Windows

The `win-release` runner on qwent's Windows side runs CI's Windows set only after a push, so a Windows-only red used to surface a CI run late (2026-11-01: an import probe that passed on macOS and Linux charged nexus's own Windows truststore setup to the dispatch recorder, red on the Windows set for two pushes). Run it before the push instead:

    uv run scripts/windows_hand_test.py --check                         # does this branch need it? exit 1 = yes
    uv run scripts/windows_hand_test.py --session <name> -- tests/hooks/test_x.py
    uv run scripts/windows_hand_test.py --session <name> --set          # CI's whole Windows suite and both floors, ~38 min
    uv run scripts/windows_hand_test.py --session <name> --with-engine -- tests/test_chunk_seed.py   # engine-backed files: not in --set

`--check` reads the workflow's `on.push.paths` and lists the changed files it matches. A run tests a COMMIT, `HEAD` by default; one not in `origin/develop` travels as an incremental git bundle over scp. `--uncommitted` (for a dispatched agent, which cannot commit) also sends the working tree's uncommitted changes, tracked edits and untracked unignored files, as a patch the remote applies and commits locally before CI's fixup, so the fixup's copies of the symlinked resource trees carry the edit; without it a dirty tree is warned about. It works under `C:\build\hand\<name>\nexus` on `qwentescence` (a partial clone made on first use and kept), applies CI's own checkout fixup step (LF, tracked symlinks materialised), checks that `HEAD` is the commit, and runs `C:\build\lab\lab-run-win.cmd uv run --python 3.13 --frozen pytest ... -p no:cacheprovider` with `NX_TEST_T2_SUBSTRATE=none`; `--set` runs the whole Windows suite: the Windows-set step's arguments, then the `git-guard-windows` job's xdist pytest, then both floor steps (2026-11-27 on qwent: the set 1597 s, the git-guard step 673 s at `-n 8`). Every CI-specific piece is read from the workflow file. Exit: pytest's code, 97 for a setup failure (never a test result), 98 when pytest passed and the floor failed.

Where it differs from CI: it runs as the ssh account (`Sam`, temp under `C:\Users\Sam\AppData\Local\Temp`), not the runner's `ghwin`, which holds no symlink privilege; `CI` and `GITHUB_ACTIONS` are unset (`tests/conftest.py` and a few tests branch on them); and a full `--set` under load can trip timing tests that pass alone (nexus-dr57n). The slot is labrun's cooperative lock: a hand run waits for a running CI leg, and a CI leg waits for a hand run up to 30 minutes and then runs beside it, so do not start a `--set` in a release window. One session name per concurrent run; session directories are not cleaned up.

An engine-backed test (the service jar and its PG bundle: `tests/test_chunk_seed.py`, the label test) needs `--with-engine`; `--set` excludes the engine-backed `label-windows` job, and `--check` marks the files only that job covers with "needs --with-engine". Run it as `uv run scripts/windows_hand_test.py --session <name> --with-engine -- tests/test_chunk_seed.py -m "not lint and not slow"`. A pool host (`lab-remote -c lab-s` picks chas, qwent or hellmini) builds the stamped gate jar with `scripts/build-gate-jar.sh`; the tool sends it to the hand checkout after the checkout and clean and runs pytest with `NX_TEST_T2_SUBSTRATE` unset, without holding the shared Windows slot for the build. With no pytest arguments it runs the `label-windows` job's own Label test step and floor, read from the workflow, and says so on stderr; explicit pytest arguments run no floor. `--jar <path>` sends a jar already built.

Where it differs from CI's `label-windows` job: the hand jar is stamped (release_version, build_ref) where CI's `-Pprebuilt-jooq` jar is not, so a null-version path is not exercised; the Java runtime may differ from CI's GraalVM 25.0.3.

The jar goes in with a fresh mtime, so the stale-jar check cannot catch an old one. The tool proves instead that it comes from the checkout's `service/` tree and has the bytes it was stamped with. The build host records `git rev-parse HEAD:service` and `git status --porcelain` of the copy it builds; a dirty copy, or a tree that differs from this worktree's HEAD, refuses. The sidecar `<jar>.service-tree` holds the tree and the jar's sha256 and size; `--jar` needs it and checks it against the jar, and the Windows script checks the tree against the checkout's `HEAD:service` and the copied jar's hash and size. Any failure exits 95. The proof covers the tree, not Maven's incremental build, and a dirty `service/` refuses, so `--uncommitted` with edits under `service/` refuses. It builds from this worktree, so `--ref` needs `--jar`; `--set` cannot take it. A failed build, a missing jar or a failed copy exits 97. A nonzero exit with no pytest summary is 97 when pytest never started (a remote script that failed to parse exits 1); once pytest started its own code stands, with a note, and each of `--set`'s two pytest runs must print a summary line of its own (96 when one did not).

The conformance job has little room: its serial set took 23.5 of its 30 minutes on CI and 26:37 by hand (2026-11-27), and it grows with every file under `tests/daemon/` and `tests/hooks/`. Before adding a test file to the set, time it natively (`--session <name> -- <file> --durations=40`) and count its spawns, about 70 ms each on native Windows. A spawn-heavy file goes in `git-guard-windows` or a job of its own, not in the serial set: the three git-guard routing files (about 17,000 spawns, 1753 s serially) cancelled six develop runs at the 30-minute limit before they moved. Those files and the RDR-260 target-rule files that joined them were deleted with the `strict` and `target` modes of the subagent git guard (nexus-h0krx.3); the job now runs what is left of the guard's routing tests.

A run ends when its client does (nexus-bj8e7). The client sends a heartbeat byte on the ssh stdin every 5 s, and the remote script ends its whole tree, the slot wait and pytest included, on end of file (the client process died, however it was killed) or after 150 s with no byte. So a laptop that sleeps, or a link that is down for longer than that, loses the run. The reason is in `C:\build\hand\<name>\watchdog.log` and on the client's stderr. The watchdog arms only under the client's `NX_WIN_HAND_HEARTBEAT=1`, so rerunning `win-hand.ps1` by hand over plain ssh is never ended. The run's children see NUL as stdin. A client that is itself orphaned (its `uv run` parent SIGKILLed) keeps beating, and its run finishes unobserved.

## Test substrate, guard and ratchet mechanics

Moved from `tests/AGENTS.md` on 2026-10-24 (docs tidy, agents guidance) so that file keeps the rules a test author obeys; the text below is the mechanism, measurements and procedures behind them, unchanged where kept; parts that a module docstring already carried were dropped in favour of it. The module docstrings (`tests/_xdist_cap.py`, `tests/_engine_substrate.py`, `tests/_tmp_root.py`, `tests/_tenant_pool.py`, `tests/_storage_touch_guard.py`, `tests/_ddl_counter.py`) are the first source for each.

### Worker caps

**`-n` is also capped to the run's memory grant** (nexus-vo9qn,
`tests/_xdist_cap.py`): workers <= min(`LAB_MEM_MB`, cgroup `memory.max`) / 4096
MiB (4 GiB). A FULL Python suite (engine JVM + Postgres cluster + the cluster's
tmpfs pages, charged to the grant) measured 52,370 MB at 15 workers on lab-xl
(2026-11-09, labrun record hand-1a68e126, 0 limit hits), about 3.5 GB a worker;
the budget adds about 17%. The previous 3264 MiB (15 on lab-l) let two lab-l
full suites hit the 48 GB cap with OOM kills (2026-11-08 and 11-09). So `-n auto`
runs 12 on lab-l and 4 on lab-m; the clamp prints its reason. Nothing applies without a
visible limit (a laptop). `NX_XDIST_NO_CAP=1` opts out of both caps. The cost on
lab-m is real: `-n auto` goes from 8 workers to 4 (half the parallelism, a longer
wall clock), because 8 at 14.5 of 16 GB left no room for the run to stay on tmpfs.
Both caps rewrite xdist's `option.tx` as well as `numprocesses`
(`set_worker_count`): xdist builds `tx` before conftest loads, so setting the
count alone prints "clamped" and still spawns every worker (the SysV cap was inert
this way until nexus-vo9qn; `TestClampsReallyReduceWorkers` runs real xdist).


Measured on a 16-core box: one substrate cluster is one 56-byte SysV segment, and the full suite at `-n 16` peaks at 20 of 32 segments and passes, so the shared-memory cap does nothing on a quiet machine and binds only when something else has already taken the budget.

### Where substrate clusters live

**Where substrate clusters live** (nexus-me3gm, nexus-vo9qn): on Linux with
`/dev/shm` mounted tmpfs, writable and with 3 GiB free (and 3 GiB of cgroup memory
headroom), each worker's Postgres cluster is created under
`/dev/shm/nexus-test-pg-<uid>` with `pg_wal` capped at 64 MB and dynamic shared
memory kept inside the cluster dir; otherwise (no tmpfs, low room) it stays under
the tempdir, and a Linux fallback warns with its reason. On macOS it stays under
the tempdir too, unless that tempdir is too long for a unix socket path (macOS's
`sun_path` is 104 bytes; `lab-remote` on hellmini ran under one and errored every
test at setup): then each cluster goes to `/tmp/nexus-test-pg-<uid>` (a disk root,
created 0700, no WAL cap). An explicit `NX_TEST_PG_ROOT` that is too long still
refuses loud. **The choice is made
once per run, never per cluster**: the xdist controller takes it before it spawns
workers (a serial run, at its first cluster) and persists it in
`NX_TEST_PG_ROOT_SESSION`, which every worker inherits. A run that chose tmpfs
therefore never drifts to ext4 as the grant's memory fills (tmpfs pages are charged
to it; that drift wrote 3.9 GB to the NVMe in 4 minutes on lab-l). A cluster start
that finds under 512 MiB of tmpfs space or cgroup headroom (droppable page cache
counted as room) waits up to 45 s for it to recover, then raises
`SubstrateRootExhausted`; a start within 120 s of such a raise in the same process
looks once and raises at once instead of waiting again (nexus-gsjzh) (see "If `SubstrateRootExhausted` trips" in `tests/AGENTS.md`). The start
decision uses the same page-cache-credited headroom, so a grant warmed by a build or
`uv sync` still picks tmpfs; `nexus_t2_substrate.root_decision_headroom` logs the raw
and the credited figure. Every cluster start
logs `nexus_t2_substrate.cluster_root` (root, `on=tmpfs|disk`, the refusal reason, and a
`note` when the clusters moved to the `/tmp` root; a disk start with a refusal reason is
a warning, the note is info), and the pytest summary ends with
`clusters on tmpfs N, on disk M`, followed by the refusal reason or the move note. `NX_TEST_PG_ROOT=<dir>` picks a root,
`NX_TEST_PG_ROOT=default` forces the tempdir for new clusters. The stray-cluster
sweep and `scripts/sweep-test-substrates.sh` always look in the tmpfs root too
(and, on macOS, the `/tmp` root), so a crash-orphaned cluster in RAM is reaped; a
root that is not a real directory owned by this user is skipped and logged
(`nexus_t2_substrate.sweep_root_skipped`). A nested pytest whose test globs
its own `TMPDIR` for clusters must set `NX_TEST_PG_ROOT=default`. A test that
drives the decision itself starts from a cleared `NX_TEST_PG_ROOT_SESSION`
(`tests/test_engine_substrate_pg_root.py` has the fixture).

### Integration clusters

The `-m integration` fixtures that boot their own cluster (nexus-942h9) use the
same root and conf: `pg_data_tempdir(prefix)` creates the dir through the root
chooser and records it in `<root>/nexus_integration_owner_<pid>-<token>.json` (with the
engine JVM, via `spawn_service`), and the fixture appends
`integration_pg_conf(pgdata)` to `postgresql.conf` (fsync, synchronous_commit and
full_page_writes off; on tmpfs also the 64 MB WAL cap and mmap DSM). The sweep
reaps a record whose owner is dead (its lock, beside the record, is free), and
runs once before a process's first integration cluster. A new fixture must append the conf
(`tests/test_integration_pg_cluster.py` has a census). A fixture that needs
durability semantics passes `parent_dir=` to stay on disk; none does today.

Out of scope of that routing (still write PG to disk; census and fix tracked in
nexus-szyun): the `tmp_path_factory` initdb creators `tests/db/test_svc_monitor_role_live.py`,
`tests/db/test_nexus_diag_role.py` and `tests/daemon/test_storage_service_daemon_pg_monitor_backfill.py`,
and the two `docker run postgres` tests `tests/db/test_write_seam_gate_integration.py` and
`tests/db/test_http_combined_query_integration.py`. The cluster prefix may reach 26 chars
(`nexus_recovery_inttest_pg_`); `integration_cluster_dir` refuses a path whose
socket would pass `sun_path`.

### Liveness of a dir, a cluster, a lock: flock, not pid (nexus-fuz9t)

A sweeper decides whether a run dir (`tests/_tmp_root.py`), a substrate cluster or an
integration owner record (`tests/_engine_substrate.py`) and an e2e lockdir
(`tests/e2e/lib/lock.sh`) still has an owner by trying the owner's `flock`, not by looking up a
pid: a pid means nothing across PID namespaces, and lab-run #88 gives each CI job its own. The
lock is taken before the dir, record or lockdir is visible, and a name that is shared across
jobs carries a per-process token (`nexus_integration_owner_<pid>-<8 hex>`), not the pid alone.

**Re-enabling PID-namespaced CI (lab-run #88) needs every tree that runs the suite on the pool
host to carry this fix, hand runs and old branches included.** A tree from before it still judges
the integration owner records and substrate clusters by pid and cmdline, so its sweep reads a
sibling job's new-format record as dead across a namespace and removes a live cluster. Only the
`_tmp_root` run dirs are shielded from such a tree (their `owner.json` shows it pid 1, which is
alive in every namespace); `owner.json`'s `controller_pid` holds the real controller. Before the
re-enable: announce on the bus that sessions merge `develop` first, and run the canary day with
no old-tree run on the host.

A dir kept because its lock is held (or cannot be tried) for more than six hours is logged
(`nexus_test_tmp.kept_long`, `test_substrate_kept_long`), never reaped on age. On a lockdir that
times out, `lock.sh` names the pids that hold `holder.flock` (`/proc`, Linux).

### Storage-touch sweep

- `NX_STORAGE_TOUCH_GUARD_MODE=report` prints what would fail without failing it.
  `NX_STORAGE_TOUCH_SWEEP=1` adds the whole-run shape checks (some test provisioned, some clean,
  some touch event, and Python children that were spawned reached the shim: `children_seen` must be
  non-zero when `children_spawned` is) and marks the report as a whole-run one for the ratchet (the "saving is ratcheted" rule in `tests/AGENTS.md`);
  set it on a full-suite run, not a scoped one. A run that pytest-split is splitting (`--splits`: a CI
  shard, whatever its size) or that collects at least `SWEEP_AUTO_FLOOR` (4000,
  `tests/_storage_touch_guard.py`) tests asks them by itself; the docs-readers leg (1561, not split)
  and any one-directory run do not; `NX_STORAGE_TOUCH_SWEEP_FLOOR=<n>` moves the floor. **An automatic
  run is advisory**: whatever the shape checks or the late-touch check find is a yellow warning with
  the test names (and a `warnings` entry in the report), never a `vacuity` entry, so it cannot change
  the exit status; its report still says `sweep: true` so the fan-in accepts it. Only an explicit
  `NX_STORAGE_TOUCH_SWEEP=1` run fails on them, late touch included. **The CI shards export it**
  (nexus-ey246), so on CI each shard gates; a split run outside CI is advisory. The late touches seen
  before (5 on a hellmini full run, 2026-10-19; 1 per CI run until 2026-10-20 15:40Z) had deterministic
  causes, since fixed. **Downgrade trigger:** the first shard red on a late touch that passes on a rerun
  with no code change moves late touches back to a warning (`_vacuity` in the guard, one line); the
  shape, children-seen and guard-error checks keep gating. A scoped run whose Python children never
  reached the shim prints a yellow warning instead of a verdict.

### Tenant pool

By default `t2_service_env` / `t2_tenant` lease one lazily minted tenant per xdist worker (`tests/_tenant_pool.py`)
instead of minting and dropping one per test. While the pool is on, the substrate engine boots with
`NX_TEST_TENANT_RESET_ROUTE=1`, `NX_SEARCH_PCI=0` and `NX_REAPER_ENABLED=false`; the reaper's first pass (60 s after
boot) writes `nexus.gc_audit` rows per tenant, and one landing between a lease's wipe and its census failed the census.
`NX_TEST_TENANT_POOL=0` turns the pool off, and the engine is then exactly the one develop boots; unset and `1` are on,
and any other value is on too. Measured on 13 storage-touching files at `-n 4` (767 tests): DDL 41,968 -> 576, WAL
268 MB -> 15 MB, 373 leases on 4 mints, 0 retired. The default-flip A/B on chas (3+3 interleaved full runs, 16
workers): wall off 1125/1097/1091 s vs on 1109/1084/1095 s, suite `io_wbytes` 817 MB -> 9.4 MB, DDL 574,525 ->
30,287, test WAL 6.6 GB -> 0.5 GB. A test that needs per-collection index builds or the engine reaper to run belongs
under `@pytest.mark.fresh_tenant` plus its own engine, or under `NX_TEST_TENANT_POOL=0`; none does today.

A lease ends with four steps, in this order: (1) one psql transaction deletes the tenant's rows from every tenant-keyed
relation (derived from the catalog at call time; token rows included; DML only, no DDL, no `TRUNCATE`); (2) `POST
/v1/_test/tenant-reset` evicts every JVM cache keyed by the tenant (nexus-0bl77; the route answers 503 while per-collection index builds, which
are DDL, are on, and the engine's default for an unset `NX_SEARCH_PCI` is on, hence the pool-on flags above); (3) a
census proves zero rows in at least 40 relations including a required set, and zero `pci_` indexes. It runs AFTER the
wipe in the same teardown, so it proves the wipe completed and the tenant was quiet through the teardown window; it
cannot see rows a test left before the wipe, because the wipe deletes them; (4) `POST /v1/tenants/create` for the same name
re-issues a bearer, so the old one answers 401 and the Python `(url, token)`-keyed slots rebuild by construction. ANY
failure of a step (a leak verdict, an httpx error, a psql timeout, a bad re-issue reply) retires the tenant (counted; the
next lease mints a fresh one) and errors the test whose teardown failed, naming the cause; a body's own exception is
never replaced. A lease also STARTS with a census, before the test body: a row there was committed after the previous
lease's teardown census, and the NEW test's setup errors naming the previous lease's test as the likely leaker, then the
tenant is retired. One lease at a time is enforced: re-entry raises `TenantLeaseBusyError`. Python caches keyed by
collection name (`search_engine._poisoned_collections`, `aspect_extractor._ENGINE_ASPECTS_ENABLED_CACHE`, the vector
client singleton and lease cache) are cleared on every lease.

### DDL counter, Java side

The primary gated signal is the **DDL count per test** (exact, the same on every host, and the lever that
explains the writes); the WAL bytes are a churn proxy for disk thrashing, not a disk meter. Every run with the engine substrate prints
`ddl: migration=<n> tests=<n> per_test=<x> wal: migration=<size> tests=<size> per_test=<size>
[io_wbytes=<size>] | <n> uncounted cluster start sites (static tree census) + <m> product-provisioning commands (sh_nx_init, counted apart)` in the terminal summary and writes `nx-ddl-report.json`
(under `NX_DDL_REPORT_DIR`, else the controller's basetemp; a worker's own file is under
`<basetemp>/popen-gwN`). WAL bytes are `pg_current_wal_insert_lsn()` differences between the probe's
`start`, `ready` and `end` marks (insert, not the write pointer `pg_current_wal_lsn()`, which lags
by megabytes under `synchronous_commit=off`), so `migration` is the engine's boot and `tests` is
everything the tests caused. **WAL is a relative, lower-bound churn proxy, not what a disk-backed
cluster would write, and on Linux it lands on tmpfs and never reaches the NVMe**: the clusters run `fsync=off` and `full_page_writes=off` (no full-page images),
the Python substrate also `wal_level=minimal` (WAL-skipped bulk operations log nothing), so Python
and Java WAL are not comparable with each other. Clusters sit on tmpfs on Linux with headroom, else
the tempdir. `io_wbytes` is the job cgroup's `io.stat` `wbytes` over the pytest window where
readable (Linux, cgroup v2); it is informational, not ratcheted (the fan-in sums it over the shards and
prints it), and means something only when the run owns its cgroup. **Not measured**: the job workspace and checkout, `target/`, `.venv`, jar
builds, journald, anything before pytest starts, and the docker-run and e2e shell clusters. The
labrun NVMe sampler is the source of truth for bytes written to disk. There is no per-test WAL figure
in Python (an LSN read at every test boundary is a round trip per test); the per-test number is the
tests' bytes over the test count. `tests/_ddl_counter.py` explains the DDL signals
(`log_statement=ddl` for client statements, an event trigger for the DDL a function runs through
`EXECUTE`, which is every tenant mint and drop) and the counting rule. The probe's own install is
the `boot` bucket and is never counted. The Java twin is `DdlLogParser`/`DdlCounts` (per-fork files
in `service/target/ddl-counts/`, named by suite and run; per class bytes where the class is known).
The Java counter's DDL log never goes through Docker's log driver (json-file logs sit under
`/var/lib/docker` on the host disk: with the log on stderr the main suite wrote 1.63 GB against 0.48 GB
without the counter). The engine test containers run `logging_collector=on` and write one unrotated
file, `PgContainerHelper.SERVER_LOG_FILE` (`<PGDATA>/nx-log/postgresql.log`, on the data directory's
tmpfs), and everything that reads the server log (`DdlCounts`, the `auto_explain` readers) calls
`PgContainerHelper.serverLog(container)`, which `cat`s that file; `container.getLogs()` is Docker's log and
holds only the postmaster's first lines. Because the collector also takes the "ready to accept connections"
line off Docker's log, the container waits on a `pg_isready -h 127.0.0.1` TCP probe (60 s a start attempt).
`PgServerLogTest` pins all three. A `docker exec` that never returns (seen once on colima, cause not
established) is abandoned after 60 s and retried, 3 tries; each abandon is a WARN
(`event=server_log_read_abandoned`) naming `owner` (the class that BOOTED the container; `unknown` for a
handle) and `reader` (the test class on the calling thread; `unknown` for a read from the JVM-exit hook, whose thread has no test frame). That bounds the caller. What becomes of the stuck
exec depends on where it hangs, and which one happened on colima is not established: if it is parked in
docker-java's `awaitCompletion` waiting for its stream, `Future.cancel(true)` wakes it and its `finally`
closes the stream; if the hang is inside the synchronous execCreate/inspect HTTP call, the reader thread stays
blocked until the JVM exits. A start whose wait times out logs the last 50 lines of the log file at ERROR
(Testcontainers' own dump is Docker's log and lacks them). That tail is readable only while the container is
still up (a slow initdb, a hung probe): a postmaster that died takes PID 1, the tmpfs and the file with it, and
the line then reads `(server log unreadable: ...)`. The JVM-exit hook reads the still-live containers under
one 15 s budget, inside surefire's 30 s `forkedProcessExitTimeoutInSeconds` (not set in `service/pom.xml`) so
the `log_errors` mark of an abandoned read is flushed before the fork is halted; a read slower than 15 s is
cut and counted as a log error, so the ratchet refuses that run (conservative, by design). A test must not
call `getLogs()` on a Postgres container; `PgContainerTmpfsGateTest` fails the build if one does.


The counter turns fully off for a same-sha A/B (nexus-3cwsw): `-Dnexus.ddl.count=false` for Java,
`NX_DDL_COUNT=0` for pytest (default on; any other value fails loud). Off adds none of the counter's
settings to a container or cluster (no `log_statement`, collector, probe, event trigger, marks, WAL
reads), uses the library's default ready wait, and writes no count file or report; on Java the server
log is then Docker's log again, so `PgContainerHelper.serverLog` falls back to `getLogs()`.
`DdlCountSwitchTest` pins the off recipe (command line, probe copy, ready wait), an off container's boot,
the empty-database probe, and that an off run leaves `DdlCounts`' live set and totals exactly as they were
after `register`, `noteDatabase`, `noteRelease`, `record` and `flush` (`stateForTest` reads them back; each
guard was removed once and the test failed). Two things carry no guard of their own and are not pinned
separately: `markEnd` (only `record` reaches it) and `FailFastPostgreSQLContainer.start()` (its `register`
call checks the switch). `test_ddl_counter.py` pins the Python half (an AST check that every probe use in
the substrate sits under `ddl_count_enabled()`). A ratchet run has nothing to read from an off run, by design.
A Java test that asserts on a counter-only surface (the collector file, the probe, marks, WAL reads, the
parser on a live log) starts with `assumeTrue(DdlCounts.enabled(), ...)` so an off run is green with those
skipped; `tests/test_java_counter_tests_assume_lint.py` (lint, class A: CI lists a `@Test` that lacks it and does not fail develop) scans for it. The scan is
textual and keyed on a list of surface names in that file, so a test that reaches the counter through a name
not on the list is not caught: extend the list when a new counter-only surface appears.

### DDL counter A/B

**Same-sha A/B (nexus-3cwsw).** Is the counter what writes to the host disk? Measure it with the sampler,
`scripts/diag/container_io_sampler.sh` (no root; its header states what the numbers are not). Run on chas
when the pool is quiet: the daemon and device deltas are host-wide, so a CI job running beside the arm
lands in them. Take an idle window first (`scripts/diag/container_io_sampler.sh -i 5 -- sleep 600`), then
the arms in the order on, off, off, on (two off runs give the noise floor). Each arm gets its own run id,
exported, because the container filter is the run-id label and an unset id would match every nexus test
container with an empty id (the sampler refuses an empty filter value):

```bash
# arm "on"; for "off" use a different id and -Dnexus.ddl.count=false
export NX_TEST_RUN_ID=3cwsw-on-$(date +%s)
scripts/diag/container_io_sampler.sh -i 1 -f "label=dev.nexus.test.run=$NX_TEST_RUN_ID" -- \
  scripts/mvnw-leased.sh --lab-run lab-xl -Dnexus.ddl.count=true test
# the second suite, same arm and id scheme: add -Dgroups=integration
```

The sampler exits 3 (and warns) when `-f` matched no container, so a wrong id cannot pass as a measurement.
An off run writes no count files, so do not run the ratchet on it; an on run's files in
`service/target/ddl-counts/` persist into the next arm unless the directory is cleared or the ratchet gets
`--run`. What to read in the report: `containers seen` (a lower bound; `docker events --filter
label=dev.nexus.test.run=$NX_TEST_RUN_ID --filter event=start` counts every start); the daemon rows
(dockerd, containerd, systemd-journal) and the json-log total, each on minus off, against the idle window
and the off/off spread; the device row and `unattributed = device - attributed`, because cgroup `wbytes`
omit the filesystem's journal and metadata and writeback charged to no sampled cgroup, so the sampled sum
can sit far below the device; the `docker (driver, logging driver, debug, cgroup version)` line, which must
match across arms. Measured on chas (2026-10-19, Java main, two arms each): the counter costs nothing
measurable. Per-container sum 64-72 KiB in every arm, 17-18 containers a run. containerd 49/47 MiB on vs
45/46 off; dockerd 18/16 on vs 27/27 off (on is lower: Docker's json log shrinks from 4.2 MB to 30 KB, sized every tick; the sampler now sizes an unreadable log through `docker logs` every 30 s, so set `NX_IO_SAMPLER_LOGS_EVERY=1` to compare arms on log bytes);
systemd-journald 662/436 on vs 690/407 off, host noise that does not follow the counter, written against
about 2 MB of journal entries (ssh login and veth/network churn, present at idle), so journald's own write
amplification dominates. The lab owner's nvme0n1 sampler gave 0.84 / 0.66 / 0.51 / 0.52 GB for on / off /
off / on, so the on arms sit at both ends of the off spread. That refutes the hypothesis the bead opened on,
that copying the probe script into each container was the writer: a run starts only 17-18 containers, their
sum is 64-72 KiB, and containerd writes the same on and off. The writer was journald itself; the lab owner
moved it to RAM on 2026-10-19 (Storage=volatile), so a later A/B should show a near-zero journald row. The
switch stays so that any later change to the counter can be A/B'd at the same sha. Diagnosing a stall: `BOUNDS THAT EXPIRED` in the report lists the docker calls and the loop that
were cut off.

### DDL counter, uncounted clusters and Java buckets

Clusters other than the substrate's are not counted. `tests/ddl_uncounted_clusters.toml` lists the
`pg_ctl_start` / `initdb` / `docker_run` (postgres image) sites a static scan of the Python in `tests/`
and `scripts/` finds, the `pg_ctl start` / `initdb` / `docker run` commands in `tests/e2e/**/*.sh` (`sh_*` kinds,
keyed by file and kind with a per-file count), and the jOOQ code generator. The `nx init` commands in those scripts
are product provisioning, not a cluster a test started: they sit in their own `[provisioning]` table and print as a
separate `+ <m> product-provisioning commands` figure, never folded into the start-site number. Not scanned, so the
list is not every start site: shell outside `tests/e2e`, among it files that do start clusters
(`scripts/liquibase_bundle_smoke.sh`, `service/native-smoke.sh`, `tests/containers/fanout.sh`, `tests/cc-validation/*`),
e2e clusters started by anything but a literal `nx init`, and a `docker run` whose argv or image is not a literal
(`tests/_ddl_cluster_sites.py` lists the limits).
The terminal line prints the total as `<n> uncounted cluster start sites (static tree census)`: a
census of call sites, not clusters (one Python cluster usually counts twice: its `<module>::initdb` and its
`pg_instance::pg_ctl_start`), the same on every run whichever tests ran, unweighted by size.
`tests/test_ddl_uncounted_clusters_lint.py` reports a new or vanished start site below 78 sites as a note naming the entry
to add or remove and fails above 78, so a new start site must be read through the counter or listed on purpose; a Python
start site with no traced `pg_data_tempdir` still fails its provenance guard.

The Java report has five buckets: `boot` (before the container's `start` mark; the probe's install),
`shared_migration` (the per-fork template), `shared_tests` (clones, the tests' own DDL, and each fork's owner-template build, about 2.3k statements, attributed to the first class in that fork that takes an owner clone),
`shared_empty` (everything logged against a database from `startEmptyDatabase`, the
migration-process classes' own walks; nexus-7xfh7) and `dedicated` (a container of its own). A
`template0` database has no event trigger, so `acquireEmptyDatabase` installs the probe into each one
inside a `DO` block, which the count does not see.

Which Java test classes may build their own schema is a checked table, not a habit
(nexus-0ty8z). A schema-only class takes a clone of the migrated template: `PgContainerHelper.start()`,
or `startMigratedByOwner()` for production's ownership shape (a non-superuser owner of every relation,
cloned from a second template built once per fork). A class that calls `startEmptyDatabase`,
`startDedicated` or `newContainer` is listed in
`service/src/test/resources/db-start-classification.tsv` with a kind and a reason, and
`DbStartClassificationGateTest` fails on an unlisted caller, a stale row or a kind that does not fit the
call (a direct call or a method reference); it is a class-A gate in report mode (`@Tag("class_a")`, batch 5, Sam 2026-12-20), so the
failure is listed by Service CI's "Report the class-A Java gates" step and does not fail develop. The pom excludes the `class_a` group by default, so run it by hand with `-Dtest=DbStartClassificationGateTest -Dtest.excluded.groups=integration,measurement`, which replaces the pom's default list that carries `class_a`. The gate checks that a row exists and that its kind is in the
vocabulary allowed for that call; a kind is a label and a reason is free text, neither is checked against what
the class does, so the table forces a decision and a place to review it, not a proof of it. The first
`PgContainerHelper.applyProductSchema` on a clone made by `start()` is a no-op, because the template already
holds the walk, its runAlways grants and the `nexus_test` objects; a second call, an empty database, an
owner-template clone or `-Dnexus.test.pg.shared=false` runs the changelog. The skip is "first call per clone",
not "nothing touched yet": a class that changes the clone and then calls `applyProductSchema` to heal it is
skipped on that call. `PristineCloneSkipTest` pins the premise (a pristine clone's catalog equals the same
clone after a real second apply) and the edges.

### Seeding chunks, Java side

Java engine tests use `PgContainerHelper.insertChunks` and the other seeds of `PgContainerHelper`,
`CollectionIdSeeds` and `ReapableFixtures`. On a schema at or past vectors-068 (the id columns exist) they pass to
`service/src/test/resources/seed/nexus_seed.sql` (nexus-clfse.2), the one head-schema seeding file for test substrates:
a session loads it (`SeedFile`) and calls its `nx_seed_` functions in `pg_temp`, so a schema change breaks that file and
`SeedSchemaGuardTest`, in the commit that makes it, and not a hand-kept INSERT. A container migrated only part way
(the pre-walk fixtures, the upgrade rehearsals) keeps the older INSERT. The file writes the way the store route does:
it runs as the connection's role (the superuser in the existing callers, so RLS does not apply), stamps the registered
model and the collection id, picks the embedding column from the collection's registered model, and a chash that exists
has its text and vector replaced, its metadata merged, `retention` reset and `last_written_at` restamped. A Java test
that re-seeds a chash therefore sees the route's conflict behavior, not `DO NOTHING`. A Java seed keeps its own INSERT only where the file cannot say it: a chunk into a collection whose lifecycle is `quarantine`
or with a quarantine-only metadata key (`quarantined_at` and its siblings; a quarantine is the engine's own work,
`nx_seed_quarantine`, and the Java tests that probe hand-written quarantine rows need to forge one); a refusal test that inserts the
invalid row it exists to refuse (an unknown model, a wrong-width vector); and a schema in a state the migration never leaves (the
latch row without the id key, a manifest row with no chunk). A Python seed or an e2e gate forges invalid state through the file's
`nx_seed_invalid_*` functions, never by hand. A test whose SUBJECT
is the route itself (deadline mapping, embed errors, the `{"upserted": N}`
envelope) cannot move; it asserts the refusal or pre-owns its chashes instead.
`PgContainerHelper.insertOwnedChunks(ctx, tenant, collection, dim, chashes...)` is the
pre-own form: a zero vector of the collection's width, a live owner, and the test then
POSTs with `force_re_embed` when it needs the embedder reached (an owned chash with a
stored vector skips it otherwise). nexus-z0o2p.24 (P3.2) landed the refusal and settled the route-subject tests:
`OwnerlessWriteRefusalTest` pins the refusal (both chunk-write routes, the `force_re_embed` and
supplied-vector branches, the order of the three 4xx checks, log-only mode, the `/v1/status` counters);
`VectorHandlerUpsertReferenceOnlyTest` now asserts the retired route answers 410, and the engine has no writer of
reference-only rows at all (nexus-z0o2p.36 deleted `upsertReferenceOnlyChunk`; `ReferenceOnlyWriterAbsentScanTest` pins
its absence from main): a test that needs one builds it with `PgContainerHelper.insertReferenceOnlyChunk`;
the parity tests in `tests/test_chunk_seed.py` compare the route's CONFLICT write against the helper
(the route refuses a first write); the Python helper `tests/_chunk_seed.py` is a thin caller of `nx_seed_chunks` in the same
file (and `tests/_reapable_age.py` of `nx_seed_age_chunks`, `nx_seed_age_orphans` and `nx_seed_age_quarantine`), so
those parity tests pin the file; and `tests/test_z0o2p24_reembed_concurrent_supersede.py` pins the
`nx collection re-embed` answer to a chunk that loses its owner mid-run.

### Host-run harness write guard

The hazard in `tests/AGENTS.md` § Host-run harness write-time guard: a harness that indexes/stores real content into a service, rather than registering a system unit. Benchmark/gate debris (13 `code__test-repo-<hex>__voyage-code-3__v1` collections, `docs__hotfix_smoke`, `docs__local_smoketest_336`, `knowledge__val530`, a 2,828-doc `docs__1-2188` with no owner — all zero-catalog-doc T3 orphans) landed in the production tenant because nothing at write time kept a host-run harness from writing into whatever service `NX_SERVICE_URL`/`NX_SERVICE_TOKEN` happened to point at. `tests/test_host_harness_scratch_scope_lint.py` mechanically enforces an exact, per-file allowlist of every `nx index`/`nx store`/`nx collection`/`store_put`/`nexus.mcp.core` site across every tracked **shell (`.sh`) AND Python (`.py`)** file under `tests/e2e/**` and `scripts/**` — the scan originally globbed `.sh` only, which missed real in-process MCP-tool call sites entirely (fix-round CRITICAL 1: `scripts/validate/01-mcp-core.py`, `spike_rdr089_delos.py` (under the former `scripts/spikes`), the latter DELETED outright — a spike with a live, unsandboxed `nx index pdf` write path and zero non-docstring references anywhere else in the repo). A nexus-8tnz2 census found every one of the 34 existing sites already safe under one of five shapes (READ-ONLY — including every `operator_*`/`nx_answer` MCP tool, which carry `readOnlyHint` or write only a telemetry row, never catalog/T3 debris — CONTAINER-isolated, `NX_LOCAL` + a sandboxed HOME/config dir (one enforced by an in-file guard, `01-mcp-core.py`'s `_refuse_unless_sandboxed()`, for a file that is independently `__main__`-runnable), the throughput bench's MARKER+SNAPSHOT precedent, or PROSE-ONLY), so there is no shared preamble to source — the allowlist IS the enforcement, not an escape hatch from one. A genuinely new site needing the operator's live service has two conforming routes named in the lint's failure directive: self-provision an engine and mint its own tenant (`POST <engine>/v1/tenants/create` under the boot bearer — the `tests/_engine_substrate.py` `mint_test_tenant` precedent), or the throughput bench's marker-scoped-owner + before/after `nx collection list` snapshot + EXIT-time teardown shape. The lint is deliberately dumb (per-line regex, same philosophy as the sibling lint above) — a descriptive echo/label string that merely mentions one of these verbs still counts as a site needing a reviewed, exact-counted entry. The write-time guard is SCOPED to this repo's own tracked harnesses, not a root-cause fix: the actual live debris population's producer is external and unidentified — see `_WRITE_TIME_GUARDS["tombstone-vanished"]` in `reconcile_stale.py` for that honesty note, and `nx catalog reconcile-stale --execute drop-orphan-collections` for the symptom-level sweep.
