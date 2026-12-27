# Contributing

## Development Setup

```bash
git clone https://github.com/Hellblazer/nexus.git
cd nexus
uv sync
scripts/reinstall-tool.sh           # install nx CLI (preserves optional extras)
nx init                              # provision + start the local service backend (RDR-174 collapsed flow)
nx hooks install                     # auto-index this repo on every commit
```

The unit suite is self-contained — `uv run pytest` uses an in-process
`InMemoryVectorClient` (chromadb is not a dependency) over the suite's
self-provisioned engine substrate, so it needs **no** running daemon or
service. `nx init` is only required for shell CLI usage
(`nx memory`, `nx index`, `nx search`) against persistent state; it provisions
and starts the nexus-service that serves every tier in the default config, and
offers to register the OS autostart unit (accept it, or use `--no-autostart`
for a session-only supervisor).

**Which `nx` a Claude Code session uses.** The plugin's servers and hooks look
for the CLI in the install directory `scripts/reinstall-tool.sh` writes
(`~/.local/share/nexus/tools/current`) BEFORE they look on `PATH` (RDR-228).
So a session runs the generation you last built with `reinstall-tool.sh`, even
when a shell with an activated `.venv` started it; run the script again to get
your edits into sessions. The `/conexus:*` commands still run the `nx` that
`PATH` finds. A test or harness that isolates itself by setting `PATH` must
also set `NX_TOOLS_DIR` to an empty directory, or it finds your install.

The SQLite T2 daemon is retired (nexus-i711w), so there is no daemon to hack
on, restart after a version bump, or run in the foreground. T2 is served by
the nexus-service; for that stack use `nx daemon service start|stop|status`.

## Running Tests

```bash
uv run pytest -n auto                 # full unit suite in parallel (no API keys needed)
uv run pytest                         # serial fallback, for debugging
uv run pytest -m lint                 # repo-structure meta-tests, PR-gated in CI
uv run pytest -m integration          # E2E tests (requires real API keys)
uv run pytest --cov=nexus             # with coverage
uv run pytest tests/test_indexer.py   # single file
uv run pytest -k "test_frecency"      # by name pattern
```

Unit tests use `InMemoryVectorClient` + bundled ONNX MiniLM model — no accounts needed. The default selection (`-m 'not integration and not slow and not lint and not quarantine'`) leaves out the integration, slow, lint and quarantine buckets, so a bare `uv run pytest` is not everything CI runs. After a pull, a rebase, or any edit under `service/`, run `scripts/build-gate-jar.sh` before the first substrate-backed test; a pytest session that boots the engine refuses to start on a missing or stale jar (exit 75). [test-running](agents/test-running.md) has the hand-run rules and the engine-substrate details.

For integration tests: copy `.env.example` to `.env`, fill in your keys, then:

```bash
set -a && source .env && set +a
uv run pytest -m integration
```

### Storage-stack sandbox gate (T1 + T2 + T3)

The HTTP storage-tier suites (`tests/db/test_http_*_integration.py` and the Java
serving contract tests) run entirely in-sandbox: each spins up its own ephemeral
PG17 + a fresh service JAR with an isolated bearer — no production data, no live
daemon, no API keys. Because they are `@pytest.mark.integration` (excluded from the
default CI/unit run), storage-stack regressions can rot unseen. One button-press
runs the whole tier stack:

```bash
scripts/validate/integration-stack.sh               # build jar, run T1+T2+T3
scripts/validate/integration-stack.sh --no-build    # reuse the existing jar
scripts/validate/integration-stack.sh --python-only # T1/T2/catalog suites only
scripts/validate/integration-stack.sh --java-only   # T3 + repo-layer Java tests only
```

Run it after any change to the HTTP stores, the Java service handlers/schema, or
the token/RLS model. Prereqs (dev box): a JDK/GraalVM and pg17 binaries. When the
prereqs are absent the suites self-skip and the gate reports **inconclusive**
(non-zero exit), never a false green.

### Benchmark corpus for local-mode measurements

Indexing the whole repository takes hours in local mode, which is too slow to
repeat for a search-latency survey, a rerank page-quality check or an
index-throughput run. `tests/e2e/benchmark-corpus.sh` builds a small, fixed
corpus in a sandbox instead: a snapshot of `src/nexus` and `docs/` (no
`tests/`, no `docs/rdr/`) at the `v7.77.1` release commit, plus 30 notes in
two subject collections (`distributed-systems`, `vector-search`). The sandbox
has its own HOME, installs the published conexus from PyPI with `uv tool
install` and runs `nx` in local mode under an `env -i` allowlist, the same
way `fresh-install-mvv.sh --published` does.

```bash
tests/e2e/benchmark-corpus.sh run                 # build, assert, print the numbers, tear down
tests/e2e/benchmark-corpus.sh up                  # same, then leave the engine and Postgres up
tests/e2e/benchmark-corpus.sh env  <sandbox>      # the sandbox environment as KEY=VALUE lines
tests/e2e/benchmark-corpus.sh exec <sandbox> -- <command>
tests/e2e/benchmark-corpus.sh down <sandbox>      # stop, assert no process names it, delete
tests/e2e/benchmark-corpus.sh run --exec '<command>'   # measure inside a run
```

A follow-on command sees `HOME`, `PATH` (the sandbox's `nx` first),
`NX_LOCAL=1`, `NX_BENCH_SANDBOX`, `NX_BENCH_SNAPSHOT` (the indexed
repository) and `NX_BENCH_PYTHON`, and nothing else. The run fails, and cannot
skip, when the chunk counts leave the pinned ranges, the fixture is not
exactly 30 notes in 2 subjects, a phrase from the snapshot or from a note does
not come back from a search, or a process still names the sandbox after
teardown. It prints the chunk count per collection, the wall time of the
first index and the chunks per second. Measured on chas (8 CPUs, shared with
CI, conexus 7.77.1): 10,883 chunks (code 9,263, docs 1,620), first index 1,557 s,
about 7 chunks per second, 27 minutes for the whole run.

The pins (commit, conexus version, chunk ranges, the snapshot's file count and
digest) live in `tests/e2e/benchmark-corpus/benchmark_corpus.py`, and
`test_benchmark_corpus.py` beside it checks them. Moving to a later release
means changing the pins together and re-measuring the ranges; run it on a
test host (on chas, through `lab-run`), not on a busy laptop.

## Code Conventions

- **Python 3.12–3.13**: use `match/case`, `tomllib`, `typing.Protocol`, walrus operator
- **Type hints everywhere**: all public functions, methods, module-level variables
- **No ORM**: raw SQL. T2 is HTTP stores over the engine's Postgres tables (`db/t2/`); legacy `sqlite3` code is migration-source/maintenance-only, never a destination for new state — see AGENTS.md's NO-SQLITE hot rule
- **Logging**: `structlog` — never `print()` in library code
- **TDD**: write tests before implementation
- **Package manager**: `uv` (not pip directly)
- **File size and folder shape**: a source file (`src/nexus/**/*.py`, `service/src/main/**/*.java`) warns over 800 lines and fails over 1,500; a test file fails over 1,000; a `src/nexus` directory holds at most 40 direct modules (`__init__.py` counts), and `x.py` does not sit beside an `x_*.py` family; a new directory over 40 or a new family fails, while a directory listed in `scripts/folder-shape-exceptions.txt` (`src/nexus` itself, `commands/` and `plans/`) carries a ceiling and only warns when it grows past it, and a listed family is exempt. Files already past a cap are listed in `scripts/file-size-exceptions.txt` and `scripts/folder-shape-exceptions.txt` at the size they had at the last review. Before adding to a file over its cap, move the area you touch into its own module first. The check is report mode (RDR-258 Phase 3): it prints `file_size value= baseline= ... verdict:` on every run, lists in its `FILE_SIZE_REPORT` block every listed file that grew, shrank, went stale or came back under its cap (exit 0, a report; the push gate passes `--report-exit` and does not refuse the report), and fails (exit 10) only for a NEW file over its cap or a total excess above the alarm line in `scripts/file-size-exceptions.txt` (`@alarm_excess_lines`, Sam's line). `python3 scripts/file_size_ratchet.py update-exceptions` re-baselines at today's sizes (growth needs no flag; a new over-cap file needs `--allow-raise` and a reason in the commit message) and never moves the line. A directory or family entry that no longer applies still fails until `update-exceptions` removes it. A listed directory that grows only warns; prefer a subpackage. `scripts/` and `conexus/` are not counted. Run `python3 scripts/file_size_ratchet.py check` before a push: the lint bucket is deselected locally. The lint bucket runs `tests/scripts/test_file_size_ratchet.py` (nexus-3ceda.1)

## Project Structure

```
src/nexus/           # Core Python package
  commands/          # Click CLI commands (one file per group)
  db/                # Storage tier implementations (t1, t2, t3)
conexus/                  # Claude Code plugin (skills, agents, hooks)
tests/               # pytest test suite
docs/                # Documentation
```

See [architecture.md](architecture.md) for the full module map.

## Adding a CLI Command

1. Create `src/nexus/commands/your_cmd.py` with a Click group or command
2. Register it in `src/nexus/cli.py` via `main.add_command()`
3. Add tests in `tests/test_your_cmd.py`
4. Document in `docs/cli-reference.md`

## Adding a T2 Domain Feature

T2 is split into nine domain stores under `src/nexus/db/t2/`, each an HTTP
client against the engine's Postgres (the SQLite twins were deleted in
RDR-158 P4, nexus-i711w): `http_memory_store.py`,
`http_plan_library.py`, `http_taxonomy_store.py`,
`http_telemetry_store.py`, `http_chash_index.py`,
`http_document_aspects_store.py`, `http_aspect_queue.py`,
`http_document_highlights_store.py`, and `http_tuple_store.py` (the Linda
tuple space, RDR-205). See
[architecture.md § T2 Domain Stores](architecture.md#t2-domain-stores)
for the map (note: `chash_index`, `taxonomy`, `document_aspects`,
`aspect_queue`, `document_highlights`, and `tuples` are reached directly
via their attributes, not through facade delegates — `memory`, `plans`,
and `telemetry` are the three with facade delegate methods). Two more
`Http*Store` modules live in the same directory but are not part of this
nine-store facade set: `http_centroid_store.py` and `http_token_store.py`
back other subsystems (taxonomy clustering and data-token minting
respectively) and are constructed independently of `T2Database`.

**Adding a method to an existing store** (the common case):

1. Add the method to the store's class in its own module — use the
   store's own HTTP session / engine routes via its internal methods;
   do not reach out to the facade.
2. If the feature needs a new table or column, that is a Liquibase
   changeset in the engine — the client-side migration chain is
   DELETED (RDR-158 P4 Stage 4; there are no per-store SQLite
   migrations in any mode).
   - **Substrate boundary (RDR-120 §A8, restated for the engine
     era):** the changeset ships DDL only. Any work beyond DDL
     (per-row backfills, sweeps, content seeding) belongs in a
     consumer verb under the matching `nx <area>` command group or
     an upgrade-ladder rung. The narrow set of exceptions lives in
     RDR-120 §Research Findings ("§A8-exempt substrate-owned
     writes"); if your change is not on that list, it ships
     DDL-only and the data work moves to a
     consumer verb.
3. If external callers should be able to use the method via the
   `T2Database` facade for backward compatibility, add a one-line
   delegate on `T2Database` in `src/nexus/db/t2/__init__.py`.
   Otherwise prefer the domain call style: `db.memory.your_method(...)`.
4. Tests go in the matching file — `tests/test_memory.py`,
   `tests/test_plan_library.py`, `tests/test_taxonomy.py`,
   or `tests/test_t2.py` for cross-domain cases.

**Adding a whole new domain store** (rare):

1. Schema first: the store's tables are Liquibase changesets in the
   engine (`service/`), DDL-only per the substrate boundary above.
   There is no client-side DDL in any mode (NO-SQLITE directive,
   2026-07-18).
2. Add the engine routes (Java) and gate them with the engine's own
   test suite.
3. Create `src/nexus/db/t2/http_<your_domain>_store.py` following the
   existing `Http*Store` twins (bearer auth, tenant header,
   `_refreshable_client` session handling).
4. Add the store to `T2Database.__init__` in construction order and
   tear it down in `T2Database.close()`.
5. If your store registers cross-domain expiry work, add it to
   `T2Database.expire()`.

**Concurrency rules**:

- Concurrency is arbitered by Postgres in the engine — the client
  stores are stateless HTTP clients and need no cross-store locking.
- Do not add a global T2 lock client-side. If two domains genuinely
  need to coordinate (rare), that coordination belongs in the engine
  (one transaction, one route), not in Python.

## Adding an Agent or Skill

See `conexus/README.md` for the plugin structure. Skills live in `conexus/skills/<name>/SKILL.md`, agents in `conexus/agents/<name>.md`, and both are registered in `conexus/registry.yaml`.

**Context budgets** (nexus-3ceda.12): every `.md` under a plugin's `skills/`, `agents/`, `commands/` or `resources/` (conexus, sn, prose-edit, tool-spill) is loaded into a model's context when used, so each is listed in `tests/fixtures/context-budgets.txt` at its size at the last review. The check is report mode (RDR-258 Phase 3, Sam 2026-11-28): it prints `context_budget value= baseline= ... verdict:` on every run, lists in its `CONTEXT_BUDGET_REPORT` block every file that grew, shrank or went stale (exit 0; the push gate passes `--report-exit` and does not refuse the report), and fails (exit 10) only for a NEW context file with no entry or a total above the alarm line (`@alarm_total_bytes`, 850,000 bytes, Sam's line). A growing file therefore no longer edits the table, but the total is still the plugin's context footprint: cut it, or move detail into a file loaded on demand (that file is counted too, so only a net drop helps). A new file is recorded with `python3 scripts/context_budgets.py update-exceptions --allow-raise` and a reason in the commit message; `update-exceptions` re-baselines at today's sizes (growth needs no flag), never moves the line and refuses a total above it. The table sits under `tests/` so a plugin commit that raises it stays eligible for the plugin-only fast lane. Run `python3 scripts/context_budgets.py check` before a push.

**MCP tools in agents**: Agents do NOT declare a `tools:` or `disallowedTools:` field in frontmatter — Claude Code has confirmed bugs where these fields in plugin-defined agents filter out MCP tools or are silently ignored (see RDR-035, RDR-039). Agents inherit all tools from the parent session; the `settings.json` permissions list provides runtime enforcement. Agent body text references MCP tool syntax (not CLI commands) for storage tier operations. See `conexus/README.md` § MCP Servers for tool names and parameters.

## Version Pinning

Two packages have known breaking incompatibilities and are held to a narrow range in `pyproject.toml` (`llama-index-core>=0.14.21,<0.15`, `tree-sitter-language-pack>=0.13.0,<0.14`); do not widen either without exercising the chunking pipeline:

- `llama-index-core` (AST chunking dependency)
- `tree-sitter-language-pack` (parser compatibility)

Do not bump these without testing the full chunking pipeline.

## Git Workflow

- Branch naming: `feature/<bead-id>-<short-description>`
- **Changelog entries are fragments**, never edits under `## [Unreleased]`: add `changelog/unreleased/<bead-id>.md` one `### <Section>` line and one or more `- ` bullets; the format is in that directory's README.md. `scripts/changelog_fold.py check` (lint bucket) refuses a bullet under `## [Unreleased]`, and the release folds the fragments (nexus-3ceda.2). The plugin changelog takes no fragments: its entries come from `conexus/PENDING_RELEASE.md` at release.
- **Integration branch is `develop`.** Open PRs against `develop`, not `main`. `main` carries the plugin marketplace surface; the develop split protects it from in-flight churn. Releases promote `develop` to `main` via merge (or merge-then-tag).
- **Commit subjects are short.** The first line says what changed, in 72 characters or fewer, as `type(scope): what changed (bead-id)`, with the bead id left out only when no bead exists (a release bump such as `chore(release): conexus X.Y.Z`), for example `fix(daemon): boot keeps an in-flight index build (nexus-f3yqd)`. Leave one blank line, then put the detail (why, evidence, measurements, what was ruled out) in the body. `git log --oneline` is how most readers see a commit; a subject that runs on for a paragraph hides what changed.
- **PR and issue bodies open short and fold the rest.** Start with two or three plain sentences: what changes for a user, and what a reviewer should look at. Put everything else (the full change list, evidence, test output, review notes) in a collapsed block under it:

  ```html
  <details>
  <summary>Details</summary>

  ...the full write-up...

  </details>
  ```

  Keep the blank lines around the content so GitHub renders the Markdown inside. The summary label is `Details`, never a model name (no AI attribution). Closing keywords (`Closes #N`) go outside the block, in the opening lines.
- **A PR body closes an issue only with a closing keyword:** `Closes #N`, `Fixes #N` or `Resolves #N`, one per line. A plain reference ("see #N") leaves the issue open (PR #254).
- `main` takes changes through PRs only, release version-bumps included (nexus-mkj6u replaced the prior direct-to-main carve-out). That is policy, held by the push guard and the release skill, not by the branch protection (below). See Release Process below.
- **Pushing `develop` from the shared checkout goes through `scripts/git-push-develop.sh <sha>...`** (nexus-9wxu6). Every session commits as the same git user, so the outbound range cannot be attributed by author; the script fetches, lists `origin/develop..develop`, and pushes only when that range equals the commits you vouch for on the command line. An unvouched commit, a vouched commit that is not in the range, or a diverged branch refuses with a `PUSH_REFUSED_*` line and pushes nothing. From a detached worktree based on `origin/develop`, `--source HEAD` pushes your worktree's commits and leaves the local `develop` (a peer's in-flight tree) alone. Every setting is a flag, so a push is one command that starts with the script path: `scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range <sha>...` to print the touched files and a digest, then the same command with `--allowed-paths-from-range=<digest>` to push (the `NX_PUSH_*` env forms still work and a flag wins when both are set; a flag the script does not know exits 64 with `PUSH_REFUSED_USAGE`). `git commit --amend` in the primary checkout is refused by the user-level policy hook when HEAD is not a commit this session made (`tests/fixtures/hal_git_policy_hook.py` rule 3); amend in a worktree you own, or make a new commit. Rule 5 below applies to an amend too, so even on your own tip it must name its paths. The same hook (rule 4) denies a bare `git push` to `develop` in any repo whose toplevel carries the script, so the script is the only unblocked path; `# routing-allow: <reason>` is the audited escape. The script also takes the `lock/ci-develop-push` tuple-space lock immediately before the push and releases it right after (nexus-agctp), refusing with `PUSH_REFUSED_LOCK_HELD` (naming the holder and lease expiry) or `PUSH_REFUSED_LOCK_UNREACHABLE`; `--skip-lock '<reason>'` (env `NX_PUSH_SKIP_LOCK`) is the named escape. While a develop red is open on `board/ci/nexus-develop--owner`, the script refuses a push from anyone but the red's owner or the pusher of one of its suspects (`PUSH_REFUSED_DEVELOP_RED`, exit 13; `nx ci check-hold` decides, a failed read warns and does not refuse); `--red-fix '<reason>'` (env `NX_PUSH_RED_FIX`) pushes past it, and the reason goes into the push summary and the push record body (RDR-252, nexus-igea9). The push record is written by `nx ci record-push`; one that is skipped or fails is a `PUSH_RECORD_SKIPPED` / `PUSH_RECORD_FAILED` line on stdout after `PUSH_OK`, a failed stamped write is retried once as a minimal unstamped record (`PUSH_RECORD_FALLBACK`), a record written with nothing to stamp it is `PUSH_RECORD_UNSTAMPED`, and an installed nx with no `ci record-push` gets the legacy `nx tuple out` write (`PUSH_RECORD_LEGACY`). `--red-fix` is matched on the `PUSH_RED_FIX_APPLIED` line `nx ci check-hold` prints for an override. Both commands take the board base as `--base` or derive it from the remote URL and branch; the script passes `nexus-develop`.
- **A push from a Codex shell is recorded with no pusher, and the thread claims it** (nexus-o5x5r). A push record names its pusher only when the write carries a T1 session header or an identity token (`src/nexus/ci_push_record.py`). A shell Claude Code starts finds its token file through its `claude` ancestor. A shell Codex starts has none: `nx-mcp-codex` drops the session variables (`src/nexus/codex_mcp.py`), a Codex thread keeps its identity token in memory only, and `CODEX_THREAD_ID` is not a credential, since the thread's session id is derived from it in public. So the push prints `PUSH_RECORD_UNSTAMPED` and the lock holder reads `unknown`. Setting `NX_SESSION_ID` or handing the shell a token file does not fix this, and `--red-fix` is not a way to claim a tip. The claim is: when `CODEX_THREAD_ID` is set, `scripts/git-push-develop.sh` generates a one-time 32-hex-digit code, writes only its sha256 into the record (`claim_sha256`, from `nx ci record-push --claim-sha256`), and prints the code once, as the last lines it emits (`PUSH_CLAIM ...`, to stderr), in a `ci_push_claim(base, sha, code)` call; with the marker and no claim to make (no installed nx, a failed or legacy record, an nx without `--claim-sha256`) it prints one `PUSH_CLAIM_UNAVAILABLE` line instead. Only the thread the user talks to makes that call: the tool refuses a call whose `_meta.sessionId` (the root thread's id) is not its own `threadId`, which is what a spawned, nested or forked child sends (measured on Codex 0.179, `tests/test_codex_thread_tree_live.py`); the Codex-only MCP tool (`src/nexus/mcp/ci_push_claim.py`) writes a second `--push` row for the tip carrying the code, stamped by the thread's own identity. The engine counts that thread as the pusher only when the code hashes to the earliest row's commitment, both rows name the same base, and the stamp maps to an identity (`PushChain.pusherOf`); the earliest valid claim wins, and an earlier row with its own mapped stamp is never displaced. A claim cannot move an owner once a red covers the tip, and the owner is decided when CI goes red. The claim row carries the code in clear, so a used code is readable by anyone who can read the board (`board/ci/<base>--push`); that costs nothing while the earliest valid claim wins, and a later row with the code counts only when the earlier claimer's stamp maps to no identity (a thread that has not bound its identity yet may call again from the same session). A seat that is not on the push group's roster still goes to the leader (`owner_not_member`); a live ephemeral identity may own without joining. A delegated agent hands the lines back in its report. The tool reports the row it wrote and whether the stamp maps to an identity; it says the claim is recorded and that the engine names the owner if CI goes red, never that the caller is the pusher of record. A push with no valid claim is what it was: a red on it goes to the leader with reason `no_record`, or `codex_push_unclaimed` when the tip had a commitment nobody claimed. When the engine names a non-member owner, it mails that identity one notice (nonce a name-based UUID of the owner row) naming the `ack-<sha12>` and `disclaim-<sha12>` board `tuple_out` calls and saying that acknowledging the mail is not acknowledging the red. A mail-woken Codex turn may call no tool but the mailbox tools and the Codex-only `ci_owner_ack(base, sha, nonce)` (`src/nexus/mcp/ci_owner_ack.py`), which it calls once from the ack line of that notice before acking the mail. It posts a wake ack (`via=wake`), which an engine that advertises `ci_wake_ack_supported` counts as seen, not taken (the deadline and the nudge stand; only a hand ack from `nx ci ack` holds the red), and on an older engine it writes nothing. The mechanics, the checks and the gaps that remain are in `docs/cli-reference.md` under `nx codex wake`. An installed nx without `--claim-sha256` still writes the record and the script says the push cannot be claimed. The wait is the `nx ci wait` command run in the shell tool and polled until it exits, since a Codex thread has no background-command tool.

- **Commits in the shared primary must name their paths, and the push audits what they contain** (nexus-bbriq). Vouching is by SHA: it proves you made the commit and says nothing about what is in it. On 2026-09-17 a peer had staged a 740-line `docs/rdr/rdr-212-*.md` draft in the shared index; an accept commit ran `git add <two paths>` then a bare `git commit`, which commits the whole INDEX, so the peer's draft rode `0249b0c98` to `origin/develop` past every check. Two guards now:
  - **Commit time** — the user-level policy hook (rule 5) refuses a `git commit` that does not name its paths, and refuses `git commit -a` outright, in a primary checkout that has linked worktrees — the observable signature of a checkout several sessions share, so a throwaway single-checkout repo is untouched. A pathspec must name specific FILES: a bare directory, `.`, or a glob is `-a` scoped to a subtree, and reproduces the incident exactly (measured 2026-09-18 — with `docs/rdr/mine.md` and a peer's `docs/rdr/rdr-212-peer.md` both staged, `git commit -m x -- docs/rdr/` committed both). Use `git commit -m "..." -- path/a.py path/b.py`. An amend must clear this too: rule 3 asks whether HEAD is yours to rewrite, rule 5 asks whether you are naming what you commit. A *bare* amend re-commits the whole index exactly as a bare fresh commit does; a scoped one does not — measured 2026-09-18, `git commit --amend --no-edit -- a.txt` kept everything already in HEAD, took the working-tree content of `a.txt`, and left a foreign staged `c.txt` uncommitted. Exempt: linked worktrees, `--allow-empty`, and any merge/cherry-pick/revert/rebase in progress, where git itself refuses a partial commit.
  - **Push time** — `git-push-develop.sh` audits every outbound commit's file set against the allowlist (`--allowed-paths '<space-separated prefixes or globs>'`, `--allowed-paths-from <file>`, or env `NX_PUSH_ALLOWED_PATHS`) and refuses with `PUSH_REFUSED_SCOPE` on a file outside it. `--allowed-paths-from-range` is a two-step confirm. Bare, it lists the union of the files every outbound commit touches (per commit, `git diff-tree -r --root`, the call the audit uses, so a rename lists both paths), prints a 12-hex digest of that sorted list and a pasteable `--allowed-paths-from-range=<digest>` line, and pushes nothing (exit 7). With the digest it pushes only when the digest still matches the outbound range (a file added to a commit after you read the list refuses and reprints) and prints `PUSH_SCOPE_CONFIRMED_RANGE` on stdout. The list is derived from your own commits, so the audit cannot catch a foreign file inside them; your read of the printed list is the check. Name the files with `--allowed-paths` when you can. The allowlist is required rather than optional, because an audit with no allowlist passes everything and a gate that skip-passes when its input is absent proves nothing. On a refusal with it unset the script prints the outbound file set and a pasteable line — always the literal files, never coarsened to directory prefixes, because a `docs/rdr/` allowlist would pass the very file the audit exists to catch and collapse both layers from one habit. A wildcard allowlist (`*`, `.`, `/`) is refused outright: it satisfies the letter of a required variable while auditing nothing, and unlike the named skip it leaves no trace saying so. `--skip-scope-audit '<reason>'` (env `NX_PUSH_SKIP_SCOPE_AUDIT`) is the one escape, and it prints its reason; there is no silent skip.

  Neither guard catches a commit whose named path carries ANOTHER session's uncommitted edit of that same file: `git commit -- <path>` commits the WORKING TREE version, so on a co-edited file it quietly takes their text under your message (measured 2026-09-18). A pathspec protects the paths you did not name; it guarantees nothing about one you did. Check `git diff --staged -- <paths>` before committing a file someone else is in.
- **The repo stays scrubbed** (Sam, 2026-11-09): no personal home path (`/Users/<name>`, `/home/<name>`, `C:\Users\<name>` with a real name), tailnet hostname, claude.ai chat, share or code-session link, or session trailer carrying a conversation id in a committed file or an outbound commit message. Company policy (2026-12-26) adds that no commit, pull request, issue, comment or repository file refers to a private Claude conversation. Write examples with a placeholder (`/Users/you/...`, `~`, `<host>`). `python3 scripts/scrub_check.py check` runs in the lint bucket and the docs lane; `scripts/git-push-develop.sh` also scans the outbound commit messages and refuses an allowlist that widens the remote's (`PUSH_REFUSED_SCRUB`, exit 12; `--skip-scrub '<reason>'` on the record). `tests/fixtures/scrub-allowlist.txt` lists placeholder and service-account names and grandfathers the files that carried hits when the gate came in, with counts that only fall: a commit that removes a hit lowers its count with `update-exceptions` (nexus-3ceda.7).
- **The push runs the checks its diff reaches, against the pushed tree** (Sam, 2026-11-22, nexus-igea9). Five develop reds in one day came from a check that was not run, or was run on the working tree. `scripts/git-push-develop.sh` now materialises the TIP's tree as a detached worktree (removed on every exit path), selects checks by the outbound diff (`scripts/push_check_gate.py` holds the table), and refuses a red with a named `PUSH_REFUSED_<CHECK>` line (exit 14) and the command to reproduce it. Always: `scripts/file_size_ratchet.py check` (source, service and test files by line count), `scripts/changelog_fold.py check`, `scripts/changelog_coverage.py` over the outbound range (it lists, never refuses for a finding; see `changelog-coverage` below) and `scripts/context_budgets.py check` (the context-size budgets of a plugin's `skills/`, `agents/`, `commands/` and `resources/` markdown in conexus, sn, prose-edit and tool-spill, which takes under a second, so a tree already over its alarm line is caught on any push; the size red on `91715b4733` was this check, and the file-size ratchet does not cover `conexus/`). The file-size and context-budget checks are report mode (RDR-258 Phase 3, nexus-2jomg.4, option B): the gate runs them with `--report-exit` and prints every item (a listed file that grew, shrank or went stale, a context file that grew) as `PUSH_CHECK_REPORT file-size` or `PUSH_CHECK_REPORT context-budget` with the check's value line, and the push goes on with `reported=file-size` or `reported=context-budget` on the `PUSH_CHECKS_PASSED` line; only a total above the alarm line or a NEW file (an over-cap file with no exceptions entry, a context file with no entry) refuses, and the same header rule as the wire ledger holds (`FILE_SIZE_REPORT (n)` or `CONTEXT_BUDGET_REPORT (n)` at the start of a line; a crashed script's exit 1 refuses). When the diff touches a `.py` file under `src/`, or `pyproject.toml` or `.github/workflows/ci.yml` (the ruff rules and the pin): `ruff`, which ENFORCES (Sam, 2026-11-28; the develop red on `608cd7f0fe` was a `PLC0415` at `src/nexus/_install/_nx_dispatch.py:101` that only CI's ruff job caught). It runs `uvx ruff@<pin> check --force-exclude` over the changed `src/` `.py` files the tip's tree still has, from inside that tree, so the pushed `[tool.ruff]` config applies; `<pin>` is read from the tip's `.github/workflows/ci.yml` (`uvx ruff@X.Y.Z check src/`), and a tip with no single such line is a refusal. `tests/` and `scripts/` stay out, as in CI. A push that changes `pyproject.toml` or `ci.yml` and no src file still selects it and then lints all of `src/`, as CI does, because CI lints all of it under the new rules. Ruff exits 0 with `All checks passed!` after `warning: Failed to lint <file>` (a dangling symlink named `*.py`): that refuses; after `warning: No Python files found` (every file excluded by the pushed config) it passes and the note says the config excluded them. Any finding refuses, and so does a crash (no `uvx`, a ruff that cannot be fetched or started, a bad config, any nonzero exit without a finding); the message says that a crash refuses. A diff that only deletes `src/` files passes with a `PUSH_CHECK_NOTE ruff examined nothing` line, and a pass prints a `PUSH_CHECK_NOTE ruff <pin> linted N changed src file(s)` line naming them. When the diff touches what `check_wire_contract_pairing.py` treats as wire (or the ledger `docs/wire-contract-pending.md`): that check, which REPORTS and does not refuse (RDR-258 Phase 2, nexus-2jomg.3): its exit 1 (an undeclared both-halves commit, or a stale ledger entry) prints `PUSH_CHECK_REPORT wire-ledger` with the script's output and the push goes on, with `reported=wire-ledger` on the `PUSH_CHECKS_PASSED` line; that exit 1 counts as the finding only when the output has the check's own `UNDECLARED (n)` or `STALE (n)` header at the start of a line; any other exit 1 (a crashed script's traceback), its exit 2 (git could not be read), a missing script and a pass with no `wire-contract ledger clean` line still refuse. A pairing finding still blocks on the release PR into main and in the engine release. For `docs/`: `tests/scripts/test_cloud_leg.py`. For `conexus/`, `sn/`, `tool-spill/`, `prose-edit/` or `.claude-plugin/marketplace.json`: `tests/test_plugin_release_drift_ledger.py` (which holds the pinned-tag freshness check), run with `NX_REQUIRE_PLUGIN_DRIFT_CHECK=1` so a tagless tree fails instead of skipping. For a change to the throwaway-cluster setup (`tests/_engine_substrate.py`, `_tenant_drop.py`, `_child_process.py`, `_ddl_cluster_sites.py`, `_tmp_root.py`, `tests/test_integration_pg_cluster.py` itself, or any changed test that names `pg_data_tempdir(`, `integration_pg_conf(`, `apply_reloadable_throwaway_conf(` or `THROWAWAY_FSYNC_CONF`): `tests/test_integration_pg_cluster.py` with `-m "not slow"`, so the integration marker is not excluded (it pins the exact conf lines of the throwaway clusters; 96 of its 99 tests are in the default loop and 3 in the lint bucket, so the develop red on `2776c549e3` was not caught by either before the push). It runs live rather than as a proof because it needs no engine and no PG bundle and takes about 20 seconds; if a test in it ever needs an engine, it becomes a proof leg like the write-seam. A pytest check passes only with enough tests passing (`cloud-leg` 80, `plugin-ledger` 20) and no skipped test, except the one opt-in `NX_CLOUDLEG_REAL_RUN` skip of the cloud-leg file; the child environment drops `PYTEST_ADDOPTS`, `PYTEST_PLUGINS` and `PYTEST_DISABLE_PLUGIN_AUTOLOAD`. Two heavy legs are never run live: the docs-readers selection (when `docs/` changes; at least 1500 tests) and the write-seam behavioural gate (when ci.yml's `write-seam-gate` path filter matches) need a PROOF, `--proof <file>`, repeatable: the status file of `scripts/watched_pytest.py --status`, which now carries the tree sha (`tree`), whether the checkout was clean (`tree_dirty`: no tracked file differs from HEAD and no untracked, unignored file exists, except a run's own `*.json` or `*.log` at the root or under `output/` or `lab-out/`), pytest's summary line, the start, the duration and the host. A proof counts only for the same tree sha as the tip (bar the carried docs-readers proof below), from a clean checkout, passed, with the leg's own command: every selected file, `-o addopts=` exactly, exactly one `-m` with CI's expression (`not integration and not slow` for docs-readers, `integration` for write-seam), no `-c`, `--config-file`, `--rootdir` or `-p`, no `-o` but `-o addopts=` (and the `-o faulthandler_timeout=N` that `watched_pytest.py` appends), and none of `-k`, `--keyword`, `--ignore`, `--ignore-glob`, `--deselect`, `--lf`, `--last-failed`, `--sw`, `--stepwise`, `--maxfail`, `-x`, `--exitfirst`, `--co` or `--collect-only` (attached forms too); the write-seam also refuses any skip, its prerequisite skip being how it goes vacuous. A docs-readers proof of another tree (Sam, 2026-12-16) counts after a rebase when it carries `head` (the commit `watched_pytest.py` ran on) and the tip's own commits are the proof's own commits over a base that moved forward: the proof's tree is its head's tree, the proof's base is an ancestor of the tip's base, and the commits from each base to its end are non-empty, hold no merge and have the same `git patch-id --verbatim` sequence (same patches, same order, whitespace counted; `scripts/_push_proof_carry.py`). The gate prints `PUSH_PROOF_CARRIED` before `PUSH_PROOF_ACCEPTED`, the push record names the carry (a `docs-readers-carried` entry under `skips`, which records a carried proof and is not an override), a proof of the tip's own tree outranks a carried one, and a refusal names the condition that failed. A carried proof does not show that the docs readers pass over the new upstream commits, from any upstream commit (code included, since the readers read src, tests and service); a clash then shows up as a develop CI red, in the shard matrix on a code push or in `test-docs-readers` on a docs-only push. Still forcing a rerun: a changed own patch (whitespace included), an extra, missing or reordered own commit, a merge among the own commits, an upstream edit within a hunk's context lines (the patch id hashes context), a new docs-reader test file upstream (the proof must name every file the tip's selector picks), and a proof made before the `head` stamp. A proof with no `head` and the write-seam proof keep the exact-tree rule. An accepted proof is printed as `PUSH_PROOF_ACCEPTED` (tree, start, duration, host) and the same four fields go into the push record body under `proofs`. A refusal for a missing proof prints the command that produces it, the same three steps for both legs on chas (AGENTS.md rule 13: only the engine build runs unwrapped, the pytest run goes through `lab-remote`, which runs it under `lab-run`): (a) from a clean worktree at the tip, `lab-remote --host chas! -c lab-s -- true` warms the copy (it prints the copy's path as `lab-remote: chas lab-s in <path>`, under nxtest's home); (b) `ssh nxtest@chas`, cd into that copy, `scripts/build-gate-jar.sh --lab-run lab-m` (the jar, built unwrapped; the copy keeps it); (c) from the laptop, in the same worktree, `lab-remote --host chas! -c lab-m --fetch <docs|seam>.json -- python3 scripts/watched_pytest.py --status <file> -- uv run pytest ...` (the write-seam one runs `env NX_REQUIRE_SERVICE_JAR=1 python3 ...`). The docs-readers run may carry `-n auto` after `uv run pytest`: the gate takes it, because xdist changes how long the run takes and not what it selects, and the refusals of narrowing and of configuration swaps apply beside it. The conftest caps the worker count by the grant's memory (4 GiB a worker) and the box's SysV shared-memory budget, so `lab-m` runs 4. Serial, the proof took 871 s on `lab-m` (2026-12-16) before two slow tests were sped up; at `-n auto` it took 170-259 s, varying with host load. Under `-n` a hang names the last result line, not the hung test (`scripts/watched_pytest.py`). It also prints the whole re-push line with `--proof` added. `--skip-<check> '<reason>'` (`file-size`, `changelog`, `changelog-coverage`, `context-budget`, `ruff`, `wire-ledger`, `cloud-leg`, `plugin-ledger`, `pg-cluster`, `docs-readers`, `write-seam`; flags only, no environment twin) overrides one check: the reason is printed as `PUSH_CHECK_SKIPPED` and written into the push record body (`nx ci record-push --skip CHECK=REASON`, under `skips`). A `docs-readers-carried` entry under `skips` records a carried proof, not an override. **The release back-merge** into develop carries `pyproject.toml`, `uv.lock`, docs and plugin files, so it needs both proofs (docs-readers and write-seam) or `--skip-docs-readers '<reason>'` and `--skip-write-seam '<reason>'`, each recorded, besides passing the checks above. `changelog-coverage` (always selected) runs `scripts/changelog_coverage.py` over the outbound range and lists each commit that changes shipped code and has no changelog fragment naming its bead (`PUSH_CHECK_REPORT` lines, never a refusal for a finding; CI lists the same on a push to develop and a pull request into develop; on the release PR into main the fragment format check, `changelog_fold.py check`, blocks and the coverage listing reports, in `release-ledger-gate`); a crash, an exit 2, a missing script, a timeout, or a range that examined no commit refuses like any check, with two exceptions that pass with a `PUSH_CHECK_NOTE changelog-coverage examined nothing: ...` line: a range of merge commits only, which a release back-merge is (the script exits 10 with a `LEDGER-VACUOUS` line and the gate checks with git that the range holds merge commits and nothing else; an exit 10 with any other output refuses), and a range of release-preparation or revert commits only (the script exits 0 and says so in its summary line). The ledger checks (`changelog`, `changelog-coverage`, `cloud-leg`, `plugin-ledger`) run in block or report mode (RDR-258 Phase 4, `scripts/ledger_mode.py`): `Spec.default_mode` is `report` for all four (RDR-258 Phase 4 step 2, Sam 2026-11-28: a develop push lists a finding and is not refused; a spec's own default is not an override, so nothing is recorded for it), and `--ledger-report '<reason>'` also asks for report mode, on the record (the push record's `skips` carry `<check>-report`): a finding is printed as `PUSH_CHECK_REPORT` lines (eight per check, then a `+N more` line) and not refused, and a run that examined nothing still is, bar the two ranges `changelog-coverage` passes with a note. `NX_LEDGER_MODE` in the environment is ignored by the gate, which prints `PUSH_CHECK_LEDGER_MODE` for each. A reported ledger finding is also named in the `reported=` field of `PUSH_CHECKS_PASSED`, and a check with no findings prints no report line. The gate holds the child's output to the mode it pinned: a finding in block mode, a `LEDGER-VACUOUS` line, or report-mode findings with no `LEDGER-REPORT` summary refuse the check. `NX_LEDGER_REPORT_FILE`, when set, makes report mode also append its lines to that file, so they survive a pytest-xdist worker's pipe; CI's lint leg sets it and prints the file in its "Ledger findings (report mode)" step. In CI the changelog and cloud-leg route ledgers (the lint and docs-readers legs) and the plugin ledger (`plugin-ledger-gate`) run in report mode on develop (a push, or a pull request into develop) and in block mode everywhere else, the release PR into main above all. The plugin ledger also runs in CI as `plugin-ledger-gate`, which `pytest-gate` blocks on for a pull request into main; on develop a red `plugin-ledger-gate` is advisory in `pytest-gate` (a `::warning::`) while the run's own conclusion stays failure. A selected check missing from the tip, or one that passes without examining anything, is a refusal; a gate that cannot start (no Python 3.11 or newer, no temp directory, no pytest) is `PUSH_REFUSED_CHECK_GATE_ERROR` (exit 15, `--skip-check-gate '<reason>'`). A check that runs past its limit is stopped alone; its siblings finish and report. The limit is `NX_PUSH_CHECK_TIMEOUT_S` when set, else the check's own `Spec.timeout_s`, else 300. `cloud-leg` keeps the 300 s default: `tests/scripts/test_cloud_leg.py` boots no engine and runs in 22 to 25 s warm, and the runs that passed 300 s were an unbounded `ps` wait in `tests/conftest.py` (bounded by its own commit). A check stopped at its limit prints the last 20 lines it had printed (the child runs with `PYTHONUNBUFFERED=1`, and every pytest check carries `-o faulthandler_timeout=120`, so a stall dumps the stack where it waits). A check that passes above 70% of its limit prints a `PUSH_CHECK_NOTE` with its seconds. **`class-a`** is a report-mode job, not a check of the gate (nexus-zzbtl, RDR-258). The push script reads the pusher's identity before it takes the push lock (`nx identity show`, at most 5 s); after PUSH_OK, after it has released the lock and after it has written the push record (so a slow launch cannot delay either), it starts `scripts/class_a_bg.py` detached, the way it starts the stage-0 meta-tests job (its own session, a log, a `flock` the kernel releases, its own worktree of the pushed tip, run under `nice`), and prints `PUSH_CLASS_A_DEFERRED class-a: the detached job starts after PUSH_OK` only when a job really started. The launch is bounded (`NX_PUSH_CLASS_A_LAUNCH_TIMEOUT_S`, 20 s); a launch that fails or hangs is one `PUSH_CLASS_A_BACKGROUND_FAILED` note (it says "not started" only when the job's start note is absent; otherwise `PUSH_CLASS_A_BACKGROUND_NOTE`) and the push's exit stays 0. A refused or print-only push starts none. The job runs where the meta-tests job runs (`stage0_meta_bg.meta_route`): locally on a lab host or with `NX_LOCAL_HEAVY=1`, else through `lab-remote -c lab-s` from the tip's worktree at its own fixed path, so a laptop does not run it; with neither it runs nothing and says so (verdict `unverified`). One class-A job runs at a time per repository: the flight lock is keyed by the git common directory, so every worktree shares it, the newest-launch note and the owed file. A job still waiting for the lock ends `superseded` when a newer tip that contains its own has been launched. A push whose report was not produced is owed (its tip, base and identity are recorded) and its pusher is mailed a note with a `reproduce:` line to run the scan by hand: a `superseded` or `deferred` run, a job that gave up waiting for the flight lock, an `unverified`, `aborted` or `error` run, and a partial one (the reporter exited non-zero). A `timeout` is not owed, and its note says so, unless the push was already recorded as owed before the job hung (a watchdog timeout after a deferred or partial run keeps it owed and says that). The next class-A job whose tip contains an owed push scans from the merge base of the owed bases and its own, mails that push's identity the items in the files it changed, and drops the entry once that mail is sent, or when a full run leaves nothing to send. An owed push that is more than three days old, beyond the newest 20 owed, or whose commits are gone is told that no report will be made. In the tip's tree it selects the test files the pushed range reaches (`scripts/select_affected_tests.py`), keeps those marked `class_a`, and runs `scripts/class_a_report.py` over them serially with the `--require` floors of `ci.yml`'s `test-class-a-report` step (a floor is kept only for a file in the run; floors that cannot be read are a note and the reporter still runs). The bound is 600 s (`NX_CLASS_A_TIMEOUT_S`) from the moment it holds the flight lock and covers the checkout, the outbound paths, the selection and the reporter; past it the verdict is `timeout`, and a running reporter's process group is killed. A job waits for the flight lock for up to 2565 s by default (`NX_CLASS_A_QUEUE_S`), as long as a holder can keep it. On the `lab-remote` route the time before the reporter's first line (the lab queue, the host copy being prepared) does not count against that bound: it has its own cap, 1800 s (`NX_CLASS_A_QUEUE_WAIT_S`), and a command that has not started within it is killed with the verdict `deferred`. A tip whose reporter prints no start line has its queue time counted against the bound. A watchdog covers every phase, the worktree add, the outbound paths, the interpreter probe, the cleanup and the mail included: at the flight-lock wait + the queue cap + the bound + 60 s (`NX_CLASS_A_MARGIN_S`) it writes a `timeout` verdict naming the phase and kills the job's own process group and the reporter child (which has a session of its own). The next launch removes a temp directory a killed job left (older than twice the longest a job can live) and the worktree entries of this checkout inside it with `git worktree remove --force`; it prunes nothing else. The job's state files (flight lock, latest, seen) age out at three days like the other private files; the owed file is kept 30 days, so an expired entry can still be told. It mails the pusher's identity (`nx tuple out mailbox/<identity>`, kind `class-a-report`, the first line saying it is the push job's machine-generated report): each `CLASS_A_ITEM` line in a file the push changed in full, marked `[in a file you changed]`; the items in files it did not change, marked `[in a file you did not change]`, in full only when that set differs from the last one mailed to that identity (kept in the private `nx-stage0-<uid>` directory) or that mail is more than 24 hours old, otherwise one count line, and no mail when nothing is new; a clean scan clears the set, and while it is not empty every stage 0 prints `N class-A items at base, last mailed <age> ago`; a run that judged nothing as a note, with the output tail where there is one; a crash after items were printed is mailed as a partial report. The mark is path-based: it says whether the file the item names is one the push changed, or whether a changed path is an exact token of the failure text of the test the item is (the scanner test's own node id is an item that names the scanner's file, while the offender it lists is in the text; the reporter prints, after a `CLASS_A_FAIL_BLOCK <n>` marker, one `CLASS_A_FAIL` line per failing test with its clipped assertion text and the path-like tokens of the whole text; the job reads only the lines after the last marker, so a test's own output cannot inject one), not whether the diff caused the item. A clean result and a range that reaches no `class_a` file mail nothing, as the meta-tests job mails nothing on a pass. With no identity the launch prints `PUSH_CLASS_A_NOTE no mailbox: class-A results go to <log>`, and the next stage 0 prints `PUSH_CLASS_A_UNMAILED` for the newest class-A verdict whose mail did not go out (no identity, a failed send, nothing run). It writes no push-record entry (the meta-tests job writes none either) and refuses nothing, so there is no `--skip` flag. CI's advisory `test-class-a-report` job runs the same scan after the push. **`scripts/git-push-develop.sh --plan`** (no shas, from inside your worktree) prints the checks the range `origin/develop..HEAD` reaches (and, when the remote carries `scripts/class_a_report.py`, a line saying the class-A report runs detached after PUSH_OK) and each required proof (docs-readers, write-seam) with the exact lab-remote, jar-build and `watched_pytest.py` command lines, the stress proof as optional, step 1 of the push command (the exit-7 listing) with the `--proof` flags added, and its limits (stage 0, the scope-audit step, the scrub gate, the hold, the lock and `--skip-*` are not predicted, and a develop move voids all but the carried docs-readers proof; `scripts/_push_check_plan.py`). It runs no check, takes no proof, pushes nothing and takes no lock (it runs `git fetch` and a temporary worktree of the tip, as a push does), and exits 0 once it prints a plan. The check refusals, the gate error, the stress report and the exit-7 listing end by naming it, with the push's own `--source`, `--remote` and `--branch`. The docs-readers recipe runs `uv run pytest -n auto ...` (a lab-run grant caps the workers; the proof accepts `-n`); the write-seam recipe stays serial. **Stage 0** (`scripts/stage0_checks.py`, report mode) runs before all of this, before the scope audit, the scrub gate, the hold and the lock: the five RDR-229 census `--check` scripts, the gate's light legs, `scripts/meta_tests.py run` and, when `service/` is in the range, the seven Java walker classes, together, with every red in one `PUSH_STAGE0_REPORT` block on stderr. In the push the meta-tests are not run (390 s serial, about 180 s at `-n 4`): stage 0 runs their selection on the tip's tree (a stale manifest makes the job run every meta-test) and reports the leg as `deferred` (`PUSH_STAGE0_DEFERRED`, neither green nor red, no mode refuses on it), and `git-push-develop.sh` starts a detached job (`scripts/stage0_meta_bg.py launch`: its own worktree, a log, a verdict file and a lock in the private stage 0 directory, `<tree>.<base12>.meta.*`) only after PUSH_OK, printing `PUSH_STAGE0_BACKGROUND meta-tests log=<path> verdict=<path>`; a refused push, the exit-7 digest step and a Ctrl-C start none. The job is detached (the coordinator's decision, 2026-12-16): on a lab host or with `NX_LOCAL_HEAVY=1` it runs the meta-tests at `-n 4` there; on a laptop it runs `lab-remote -c lab-m --wait <min> -- uv run python scripts/meta_tests.py run --base <base> -- -n auto` from the tip's worktree (one fixed worktree path per repository, so the host keeps one copy), and a lab-remote that did not run it (not on PATH, exit 75, 97, 98, 255 or 130, a killed run, the time bound) gives an `unverified` verdict, neither green nor red. It holds an `flock` on its `.lock` file for its whole life, so the lock, not a pid, tells a running job from a dead one; a KILL can leave a worktree that needs `git worktree prune`. A red is announced only by the `PUSH_STAGE0_LAST_BACKGROUND result=... tree=... age=... verdict=...` advisory every stage 0 prints for the newest job, and by CI (census tests by the pytest shards, lint tests by the lint bucket). Only an empty outbound range skips the leg (`PUSH_STAGE0_SKIPPED meta-tests`); a docs-only range runs it. A hand run of `scripts/stage0_checks.py` runs it inline and waits: with `-n 4` here on a lab host or with `NX_LOCAL_HEAVY=1`, else through `lab-remote -c lab-m --wait <min> -- uv run python scripts/meta_tests.py run --base <base> -- -n auto` (from the checkout when it is clean and at the tip, else from the job's fixed-path worktree of the tip), within the leg's 900 s bound; the job's rules decide the outcome, so a lab-remote that did not run it (not on PATH, exit 75, 97, 98, 255 or 130, a killed run, the bound) is UNVERIFIED, neither green nor red. Report mode never blocks the push; `--stage0 enforce` refuses a red with `PUSH_REFUSED_STAGE0` (exit 16) and `--skip-stage0 '<reason>'` skips it on the record. It runs once the remote branch carries `scripts/stage0_checks.py`. A light leg it ran green is not run again by the gate (`NAME(stage0)` in `PUSH_CHECKS_PASSED`): the two share a file keyed by tip commit, tree and base, read only from a private directory this user owns. The remote branch arms the gate (it carries `scripts/file_size_ratchet.py`), so a push cannot disarm it by deleting the script; it runs after the hold check and before the lock, so a slow check never holds the lock. The light path (always-on checks plus the wire pairing) takes about 4 seconds on the laptop; a docs or plugin diff adds a pytest start of about 10 seconds. The interpreter is, in this order: `NX_PUSH_CHECK_PYTHON` when set (it must work: there is no fallback from it), else this checkout's `.venv/bin/python`, then `python3.13`, `python3.12`, `python3.11` and `python3`, the first that is Python 3.11 or newer; the two pytest checks also need pytest importable there, else they use `uv run --frozen --no-sync --project <checkout> python`, which never touches the lock file or the environment (and is a gate error with `uv sync` as the remedy when that has no pytest either).
- Use `bd` (beads, **≥ 1.0.0**: `brew install beads` or `brew upgrade beads`) for task tracking. Earlier 0.x versions reject the comma-separated `--status` flag the close-skill preamble uses; the bead advisory will silently report no open beads on stale installs.
- **`nx init` / `nx upgrade` install a machine-wide `bd prime` file** (nexus-cnzei.8) when `bd` or the beads Claude Code plugin is detected: a short, generic, conexus-managed `PRIME.md` at the OS user config directory `bd` itself falls back to when no repo-level `.beads/PRIME.md` exists (macOS `~/Library/Application Support/beads/PRIME.md`; Linux `$XDG_CONFIG_HOME/beads/PRIME.md` or `~/.config/beads/PRIME.md`; Windows `%AppData%/beads/PRIME.md`). This is separate from — and applies to every beads repo on the machine, not only — this repo's own tracked `.beads/PRIME.md`, which still wins when present. beads 1.2.x still appends its own `bd remember` memories after this file; installing it does not stop that. The installed marker records a hash of its body, so a hand edit under an intact marker is detected and never overwritten (same protection as an unmarked hand-authored file); `nx uninstall` removes the file only when that hash still matches. Opt out per-run with `--no-beads-prime`, or persistently with `nx config set beads_prime.manage false`; deleting the file restores `bd`'s own default. `nx doctor`'s "Beads PRIME.md (user-level)" row reports its state and the same undo text.
- **Code review**: Plans include review tasks after implementation phases. Use `/conexus:review-code` or dispatch `code-review-expert` at the designated plan steps.

Both `main` and `develop` carry branch protection. Read the live settings with
`gh api repos/Hellblazer/nexus/branches/develop/protection` (and `.../main/...`);
the settings page is https://github.com/Hellblazer/nexus/settings/branches. As of
2026-10-24 they are:

- **Required status checks** (the same three on both branches):
  - `pytest-gate` (it fans in over the sharded pytest matrix, on the lab pool or hosted runners, plus the
    lint and census legs; it replaced the two `pytest (Python 3.12)` /
    `pytest (Python 3.13)` checks at nexus-n0ful)
  - `service change detection`
  - `Java tests + jOOQ codegen drift guard`
- **Up to date before merging:** required on `develop`, not on `main`.
- **Pull request required:** not at the protection level, on either branch.
  `develop` takes direct pushes through `scripts/git-push-develop.sh`, and the
  PR-only rule for `main` is policy plus the push guard.
- **Force-pushes and deletions:** not allowed on either branch (the develop reset
  on 2026-05-21 was a one-time bypass via the API; routine resets are not permitted).
- **Administrators:** the rules are not enforced for them.

## License

AGPL-3.0-or-later, dual-licensed with a commercial option (see
[LICENSING.md](../LICENSING.md)). For Python source files, use the SPDX header:

```python
# SPDX-License-Identifier: AGPL-3.0-or-later
```

Agent files, skill files, config files: no header needed — the LICENSE file covers them.

Contributions are accepted under the terms in
[LICENSING.md § Contributions](../LICENSING.md#contributions): contributed
code is AGPL-3.0-or-later and may also be included in commercially licensed
editions. This is what keeps the dual-license offer viable.

## Release Process

The `release` skill (`.claude/skills/release/SKILL.md`) is the executable checklist and the authority for a client release; `.claude/rules/releases-and-engine.md` has the short rules and the engine-service cut has its own skill (`engine-release`). This page keeps what those do not: the pointer to the plugin-only fast lane, the schema/data-migration rationale, break-glass, the file quick reference and the one-time setup. A step-by-step copy used to live here and drifted from the skill, so it was removed; do not rebuild one.

Three rules hold for every release:

- **The releaser is Sam.** AI prepares the release branch; the explicit "cut the release" and "tag and push" come from Sam, whose go for a named release lets the AI push that release's tags once their gates are green (`.claude/skills/engine-release/SKILL.md` Step 4).
- **Work in a release worktree off `origin/develop`**, never in the shared primary checkout, which keeps `develop` checked out (AGENTS.md worktree rules 2 to 4). The release branch is cut from `develop`, not `main`, because a release promotes `develop`'s state; `origin/main` is merged into the branch first so the release-only files resolve there and not in the PR.
- **Nothing lands on `main` except through the release PR** (merged with `--merge`, never `--squash`, so the release commit keeps its SHA). The tag points at the merge commit.

What the skill walks, in order: the engine-freshness gate (`scripts/check_engine_release_floor.py`, Step 0, blocking); stage 0 on the release commit (8); the release battery (`tests/e2e/release-battery.sh` and its legs, Step 1); the docs audit against changes since the last tag (2); the version bump across every manifest, the changelogs, the wire ledger, the privacy-policy date and `uv.lock` (3 to 5); the release branch and PR (7); the pre-merge reads of the PR's unique preflight job and the admin-token pins (7b); tag and push (9), which fires `release.yml`; verification that the workflow, GitHub and PyPI all show the release (10, 11); the mandatory back-merge of `main` into `develop` (11b); the published-bytes journeys (11c); the meta-test manifest rebuild (11d); the cloud leg after the deploy (6f); and the local reinstall (12). The checks that gate a tag read GitHub's check-run record and do not re-run the suite on a tree CI already tested.

### Plugin-only releases

Plugin-surface content (`conexus/`, `sn/`, `tool-spill/`, `prose-edit/`, `.claude-plugin/marketplace.json`) that must ship while `develop` carries `src/` work goes out as a patch client release cut off the last client tag, with the plugin commits cherry-picked from `develop`. The procedure is the `release` skill's "Plugin-only fast lane" section; this page does not repeat it. The anchored `plugin-vX.Y.Z-n` channel of RDR-197 was retired on 2026-10-26 (nexus-rbmja.8).

### Schema/data-migration releases (conditional)

Trigger: this release's tag (client `vX.Y.Z` or engine `engine-service-vX.Y.Z`) carries a schema or data migration — a new Liquibase changeset, a new `upgrade_ladder` rung, or any change to a shape data already has to conform to. Four requirements, none of which the release checklist enforced before this section existed (T2 [22511] gap 9 — no schema-migration protocol existed in any release document; every prior trigger for "is this release safe" reduced to version identity and the standard functional gates, none of which speak to migration risk specifically). Operational checklist form: `.claude/skills/release/SKILL.md` Step 6e's migration paragraph (client-side data migrations) and `.claude/skills/engine-release/SKILL.md` Step 5b (engine-side schema DDL). This section is their shared rationale and evidence citations.

1. **Populated-store upgrade rehearsal at a stated, representative scale.** For an engine tag the mechanism is the upgrade rehearsal from the user's seat (`tests/e2e/upgrade-rehearsal.sh`, run from a tree that pins the tag; engine-release skill Step 5b.1, audit cut 7, Sam 2026-11-10). For a client release it is `NEXUS_TARGET_RELEASE=X.Y.Z tests/e2e/migration-rehearsal/run.sh --package-upgrade` (published-bytes mode; see the release skill's Step 11c) run against a corpus seeded above a named floor, not the harness's default toy seed (10-30 documents in `rehearse_package_upgrade.sh` and `rehearse_acquire.sh`). State the floor and the actual seed count used in the release relay. If the seed cannot be brought to a genuinely representative scale before deploy, say so explicitly — do not let a toy-scale pass stand in for an at-scale one. RDR-191 is the standing evidence for why this matters: the cloud 385,484-row unify-chunks migration (T2 [22485]) is the only at-scale proof this project has produced for a chunk-table DDL change, and it ran in PRODUCTION — no pre-production rehearsal at that scale has ever happened. Treat that as a named, accepted gap until a representative-scale pre-production rehearsal exists, not a silently inherited one.

2. **A rollback decision point, settled before the deploy relay fires.** Determine explicitly whether the migration can be rolled back after it commits. Non-transactional DDL (`CREATE INDEX CONCURRENTLY`, any Liquibase changeset that cannot run inside a transaction) forfeits the free atomic rollback a transactional migration gets — RDR-191's `nexus-o8dil.22` names this exactly: "CIC, non-blocking, +11%, cannot run in a transaction, and therefore forfeits the free atomic rollback that the local path gets." When the answer is no, write **IRREVERSIBLE** in the relay verbatim, and attach its substitute: a written rollback/abort runbook (exact statements, abort criteria) that exists and is in the operator's hand before the window opens, not improvised mid-window.

3. **A freeze window derived from measurement, not a guess.** Generalizing the `nexus-o8dil.22` window pre-flight (T2 [22420] / [22427] / [22485]): (a) copy-peak — the largest transient storage footprint the migration needs mid-flight; (b) WAL budget — retained WAL under the deployment's replication settings during the window, checked against `max_wal_size`; (c) disk floor — abort unless available disk clears (steady-state floor + copy-peak) with a stated margin, re-measured immediately before executing (corpus growth between planning and execution shrinks the margin). Record the threshold and the abort condition in the operator runbook, not just the target duration.

4. **Post-deploy data-integrity verification beyond version identity.** A `/version` match proves the binary shipped, not that the data survived. Verify, per T2 [22485]'s pattern: exact row-count reconciliation pre vs. post (per dimension/table, not an aggregate), that `ANALYZE` actually fired, and that the standing functional gates (`tests/e2e/cloud-client-path-gate.sh`, run with `NX_EXPECTED_OWNERLESS_WRITE_MODE=<the live mode>` once the engine carries the RDR-223 ownerless-write refusal, because the plain form fails leg B3 on any engine that reports a mode; the deploy gate's parity/recall legs) are green post-migration. [22485]'s own verdict is the bar: "ROW INVARIANT EXACT: 385,484 pre == post ... ANALYZE fired ... STEP-6 green (112/113 parity, recall 12/12 pools identical), cloud client-path gate PASSED all four legs."

### Break-glass: retry, yank, revert, and tag retraction

Two prior pointers to this content — `.claude/skills/release/SKILL.md`'s "See also" list and AGENTS.md § Cutting a release, both saying "rollback / one-time setup steps live in `docs/contributing.md` § Release Process" — named nothing until this subsection existed (T2 [22511] Explore sweep, dangling-pointer finding). This is what they were pointing at.

**Publish failed after the tag already pushed.** Never move, delete, or force-push a published release tag (`vX.Y.Z` or `engine-service-vX.Y.Z`) to retry a failed publish — see "Tag retraction" below for why. Use the `release.yml` `workflow_dispatch` retry path instead: it checks out the ALREADY-PUSHED tag but runs the CURRENT workflow file from `main`, so a bug in the pipeline itself (not the artifact) can be fixed on `main` and re-run against the same immutable tag.
```bash
gh workflow run release.yml --ref main -f tag=vX.Y.Z
```
This is exactly the v7.7.0 sequence (2026-08-14, commit `62da4273b`): the first tag-push run failed because `GITHUB_REF_NAME` resolves to the triggering BRANCH on `workflow_dispatch`, not the tag, so the version-verify step compared `main` against `pyproject.toml`'s `7.7.0` and red'd on the retry path's first real exercise. The fix landed on `main` (`RELEASE_TAG` now resolves from the dispatch's `tag` input when present, mirroring the checkout step), and the SAME `v7.7.0` tag was re-dispatched without ever being moved. Before this path existed, `v7.6.0`'s publish failure (a `twine`/metadata-version mismatch, unrelated to the artifact — `gh-action-pypi-publish`'s bundled twine predated `hatchling`'s Metadata-Version 2.5) had no such recourse and the tag was moved twice to retry — see "Tag retraction" for why that was the wrong fix and is now forbidden.

**PyPI yank for a bad full release** (distinct from yanking a pre-release version such as an `rcN`, `alpha` or `beta` at https://pypi.org/manage/project/conexus/releases/ so `pip install conexus` does not resolve it). PyPI yanking marks a release as yanked; it does not delete it. Effect: `pip install conexus` (unpinned, or a range) stops resolving to the yanked version; an exact pin (`conexus==X.Y.Z`) still installs it, with a warning. It does **not** un-install it from any box that already ran `pip install`/`uv tool install` before the yank, and it does **not** touch `.claude-plugin/marketplace.json`'s `source.ref` on `main` — if the bad release's plugin-side commit already landed and got tagged, `source.ref` still points new `/plugin install` users at that content until a NEW release supersedes it. To yank: https://pypi.org/manage/project/conexus/release/X.Y.Z/ → "Yank release", with a reason. A yank is a signal, not a recall; the actual fix is always a new release.

**Engine-deploy revert.** The engine-service cloud deployment is conexus-managed infrastructure this repo does not drive directly (`docs/agents/t1-sub-agent-contract.md`'s "Hal relays the cross-instance bus" convention applies here too). A revert is **relay-mediated**, with real limits:
- There is no button here to press; surface an explicit relay naming the target tag to redeploy (normally the previous `engine-service-v*` identity), never frame it as autonomous.
- For a migration-carrying tag, redeploying an older BINARY does not undo an already-committed schema change — the schema and the binary are two different things to revert, and a `CREATE INDEX CONCURRENTLY`-style migration (see "Schema/data-migration releases" above) has no free rollback once committed. "Revert the engine" without "revert the schema" can leave an old binary talking to a new schema shape.
- **After RDR-229 P3.1 the tag flip alone is wrong.** P3.1's engine adds `NOT VALID` CHECKs that a previous engine's writes violate (SQLSTATE 23514), so the revert is the operator down-step first and the tag flip second, and only before a data-table stamp completes (the registry's own stamp does not count): `docs/runbooks/rdr-229-p31-rollback.md` (conexus-owned, the SQL is generated from `service/src/main/resources/db/rdr229/p31-checks.tsv`). Outside that window the revert is PITR only.
- **No engine older than `engine-service-v0.1.209` is a valid revert target on the current schema.** `vectors-094-rdr229-p41-step4-continue.xml` (first in 0.1.209) dropped the legacy `collection`, `source_collection`, `target_collection` and `physical_collection` columns on eleven tables, and an older binary still reads them (0.1.208's aspect upsert fails on the current schema); older tags add further breaks (0.1.143 dropped the staging schema, 0.1.208 dropped `legacy_grandfathered`). The practical rollback past that point is a restore from a pre-upgrade backup (`docs/operations/backup-restore.md`), not a binary revert.
- Local-mode installs are unaffected by any cloud revert — they pull whatever `REQUIRED_ENGINE_VERSION` (`src/nexus/engine_version.py`) pins on the client side. Walking local installs back to a prior engine identity requires a NEW client release that moves the pin backward, not a cloud-side action.
- There is no automated post-revert verification today (T2 [22511] gap 2): confirm the revert landed with `nx service probe` (reads `/version` live) rather than any recorded value. The `deployed-engine-version` T2 tracker and `nx service record-deploy` were deleted (cleanup step 10b); `/version` is the only source of truth.

**Tag-retraction policy.** Moving, deleting, or force-pushing a published `vX.Y.Z` or `engine-service-vX.Y.Z` tag is **forbidden** except as an explicit, admin-only (Hal) decision — never a default remedy for a failed publish. Why: `.claude-plugin/marketplace.json`'s `source.ref` pins installed Claude Code plugin users to a specific, named tag as an IMMUTABLE identity; moving what a tag name resolves to after the fact is a supply-chain integrity violation, not a convenience — a user (or CI cache) that already resolved the old tag can silently diverge from one that resolves it after the move, with no way to tell from the tag name alone that this happened. `v7.6.0` is the standing lesson (2026-08-11): before the `workflow_dispatch` retry path existed, a publish failure (the twine/metadata mismatch above) was "fixed" by moving the tag, twice — `.github/workflows/release.yml`'s own header comment records it verbatim ("7.6.0 moved twice for exactly that reason") as the incident that justified building the retry path in the first place. If a tag genuinely must be retracted (e.g. a published artifact is actively harmful), it requires Hal's explicit authorization and: (a) a NEW tag carries the fix — never a reused or re-pointed old identity; (b) the bad PyPI release is yanked per the procedure above; (c) if `main`'s `source.ref` already points at the bad tag, a new release supersedes it — retracting the old tag alone does not move already-tagged users off it.

### Quick reference — files that change every release

| File | What to update |
|------|----------------|
| `pyproject.toml` | `version` field |
| `mcpb/pyproject.toml` | `version` field |
| `mcpb/manifest.json` | `version` field |
| `uv.lock` | auto-updated by `uv sync` — **must be committed** |
| `changelog/unreleased/` | `python3 scripts/changelog_fold.py fold` empties it into `CHANGELOG.md`'s Unreleased (README.md stays) |
| `CHANGELOG.md` | move Unreleased → `[X.Y.Z]`, add empty Unreleased |
| `conexus/CHANGELOG.md` | add `[X.Y.Z]` entry |
| `.claude-plugin/marketplace.json` | bump `plugins[].version` for every plugin listed (conexus, sn, conexus-tool-spill, conexus-prose-edit) **and every `plugins[].source.ref` to `vX.Y.Z`** (parity-tested) |
| `conexus/.claude-plugin/plugin.json` | bump `"version"` to match — **controls nx cache refresh** |
| `sn/.claude-plugin/plugin.json` | bump `"version"` to match — **controls sn cache refresh** |
| `tool-spill/.claude-plugin/plugin.json` | bump `"version"` to match — **controls conexus-tool-spill cache refresh** |
| `prose-edit/.claude-plugin/plugin.json` | bump `"version"` to match, which controls the conexus-prose-edit cache refresh |
| `docs/cli-reference.md` | new/changed CLI flags and subcommands |
| `docs/architecture.md` | new/changed modules |
| `docs/repo-indexing.md` | indexing pipeline changes |
| `docs/configuration.md` | new config keys or tuning parameters |
| `docs/storage-tiers.md` | new storage capabilities |
| `README.md` | high-level feature descriptions |
| `src/nexus/upgrade_ladder/` | new DATA-convergence axes land as rungs registered in `registry.py` (the client-side T2 migration chain is deleted — RDR-158 P4 Stage 4; schema is Liquibase in the engine) |
| `conexus/PENDING_RELEASE.md` | empty the pending-drift list for every entry this release ships — advancing `source.ref` is what makes the declared plugin changes live; a stale entry fails `tests/test_plugin_release_drift_ledger.py` |

### Pre-push release checklist

Before pushing the version-bump commit, verify:

```bash
git diff --name-only HEAD          # uv.lock must appear here
nx --version                       # must print the new X.Y.Z
grep "^version" pyproject.toml    # must match the tag you'll push
```

If `uv.lock` is not in the diff, you forgot to run `uv sync` or forgot to stage it.
**Do not push the tag until `uv.lock` is committed.**

### One-time Release Infrastructure Setup

Two things to configure before the first automated release:

#### 1. GitHub `pypi-release` Environment

The release workflow uses a GitHub Actions environment named `pypi-release` to gate PyPI publishing. Create it at https://github.com/Hellblazer/nexus/settings/environments:

1. Click "New environment"
2. Name: `pypi-release`
3. Optionally add required reviewers (manual approval gate before publish)
4. Save

#### 2. PyPI Trusted Publisher

Configure PyPI to accept OIDC tokens from the `pypi-release` environment:

1. Go to https://pypi.org/manage/project/conexus/settings/publishing/
2. Click "Add a new publisher"
3. Fill in:
   - **Owner**: `Hellblazer`
   - **Repository**: `nexus`
   - **Workflow filename**: `release.yml`
   - **Environment name**: `pypi-release`
4. Click "Add"

The environment name in PyPI must match exactly — `pypi-release` — or OIDC authentication will fail. This eliminates the need for a `PYPI_API_TOKEN` secret.
