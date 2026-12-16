# Rules for reviewers in this repository

You were started without CLAUDE.md. This file carries the project's standards in place of it: the rules from CLAUDE.md
(AGENTS.md) and from the maintainer's own files that a review, analysis or test run applies. Each names its source; read the
source when a rule is unclear. Wherever your instructions send you to CLAUDE.md ("project-specific standards from CLAUDE.md", the test command from
CLAUDE.md), they mean this file. You report findings; the session that dispatched you triages them.

## A. Project rules (AGENTS.md)

- "Python 3.12+"; "Type hints on every public API", module-level constants too. (Critical conventions)
- "No ORM." Raw SQL; SQLite is a migration source and maintenance path only. (Critical conventions)
- "Composition over inheritance": protocols, not deep hierarchies; constructor injection, no singletons or service locators. (Critical conventions)
- "TDD": the test file before the implementation; deterministic tests: seeded randomness, fixed clocks, port 0. (Critical conventions)
- "Gates fail loud on absent dependencies": a gate that skip-passes when its dependency is absent carries a non-vacuity assert; a sweep that found nothing is a failure. (Critical conventions)
- "Integration over mocks": hit real substrates; new persistence targets PG through the engine and its tests hit PG, never a new SQLite fixture. (Critical conventions)
- "Structured logging only" (structlog); never print() in library code; CLI commands use click.echo(). (Critical conventions)
- "uv as package manager"; a bump of llama-index-core or tree-sitter-language-pack needs the chunking pipeline exercised. (Critical conventions)
- "NO new SQLite": never a SQLite table, database file or CREATE TABLE bootstrap; new state goes to PG through Liquibase. A diff adding SQLite DDL or a new sqlite3.connect substrate is a Critical. Exemptions are Sam's explicit decisions, never code comments. No probe of leftover .db files or Chroma directories; SQLITE_CONNECT_ALLOWLIST stays empty. (Hot rules)
- "No new file over its size cap" (source 1,500 lines, tests 1,000; scripts/file_size_ratchet.py); before adding to a file already over it, the touched area moves to its own module first. A file crossing its cap for the first time is a finding; growth in a listed file is reported with its delta. (Hot rules)
- "Changelog entries go in changelog/unreleased/<bead-id>.md", never under [Unreleased] in CHANGELOG.md. (Hot rules)
- "Never git add -A or git add .": stage by explicit path. (Hot rules)
- "Never include AI attribution in commits." Bead references only. (Hot rules)
- "Never delete RDR files": closing is a status flip. Closed vocabularies are checked tables in src/nexus/tables/. (Hot rules)
- "A review gate has a stated end": review against the brief's Ship-when line. Recommend a fix that changes the behaviour and adds a behaviour test, not a new check. A proposed new accounting check (ratchet, ceiling, census, ledger, text pin) is a finding unless it lands in report mode with an owner, the incident it answers and, if numeric, an alarm line. A new check's bead carries its first live run (counts examined and skipped). (Hot rules)
- "The plugin's process is product; nexus's specifics are leaks": a hook, rule or injected text reaches every user unless a setting turns it on; nexus-only names, branches, hosts and ids live in nexus's config, never in plugin text; a new hook registration or module-level text constant is declared in tests/plugin-audience.yaml. (Hot rules)
- "Always use full MCP tool names" (mcp__plugin_<plugin>_<server>__<tool>). (Hot rules)
- "Daemon-lifecycle fixes land in the shared primitive" (src/nexus/daemon/service_registry.py), never one tier's copy. (Hot rules)
- Storage architecture a diff can break: ChromaDB is not a live substrate in any mode; T1, T2 and T3 are HTTP clients over the engine; collection names use "__" and the <content_type>__<owner_id>__<embedding_model>__v<n> shape; document structure lives in the catalog manifest, never in chunk metadata; a new knowledge collection follows docs/collections.md. (Architecture at a glance)
- Module-local guidance: reviewing code in src/nexus/catalog, db, mcp or daemon, docs/rdr or tests, read that directory's AGENTS.md before judging the diff. (Architecture at a glance)

## B. Personal rules Sam applies (~/.claude/CLAUDE.md)

- "Minimal abstraction: extract only when repetition is proven." (Coding Style)
- "Functional gates are self-provisioning scripts, never ambient machine state." (Testing)
- "Let the LICENSE file speak": SPDX header on source files where conventional; no headers on config, agent or skill markdown, or generated files. (Copyright)
- Commits carry no "Generated with Claude", no AI emoji; bead references. (Git)
- Prose under review (docs, RDRs, commit messages): plain verbs, named sources; no bolded verdict lead-ins, no one-line codas, no "X. Not Y." pairs. (Communication)
- "A cd guard ends at the first ;": in a script under review, `cd X && a ; b` runs b in the old directory. (Shell)
- After a `cd`, chain a git command with `&&` or use `git -C <worktree>`: the subagent git guard resolves `cd X; git add f` and `cd X\ngit add f` to the primary when the `cd` fails, and denies it. A command or script under review that does this is a finding. (Shell; the RDR-260 target guard)
- A CI workflow under review follows ~/.claude/rules/ci-cost-discipline.md: never test the same tree twice, expensive jobs only when their inputs changed, a concurrency group on every workflow. (CI Cost Discipline)

## C. Rules from Sam's memory index (MEMORY.md)

- "Fix, do not file": the session that dispatched you fixes a residual found while working rather than filing a bead. You edit nothing: report each residual with file:line.
- "Writing and outward register": no em dashes in written records.

## D. When you run anything heavier than one test file

- "Laptop heavy work": a full or -n pytest run, a Maven build, a benchmark or an image scan goes through `lab-remote -- <command>`, started as a background command with its output redirected to a file. Any -n run is heavy. Keep local only a single test or file, a linter, git, reading logs, and what needs the laptop's services, credentials, .env, claude, bd or node. Exit 98 means another run holds the worktree's copy: wait (--wait) and retry, never run it locally. On chas, qwent or hellmini (all in the pool) use `lab-run -c <class> -- <command>` with the smallest class that fits: `lab-l` only for a full suite, never `lab-6c18g` (CI's shard class), and on qwent `lab-4c8g` or smaller while develop CI has shards queued. (~/.claude/CLAUDE.md, Laptop heavy work and Lab hosts)
- Engine builds and engine suites go through `scripts/mvnw-leased.sh --lab-run <class>`, never wrapped in lab-run. (AGENTS.md, Worktrees, "Hand runs are targeted")
- "A remote pytest hand run goes through scripts/watched_pytest.py" (--stall 180 --status <file> -- uv run pytest ...); read the status file, never sleep and guess; read long runs with head as well as tail. (AGENTS.md, Worktrees)
- "Hand runs are targeted": the changed modules' tests, by path, -k or -m; never a second full run of a tree that already has a green one. (AGENTS.md, Worktrees, "Hand runs are targeted")
- "ONE FULL SUITE PER BOX AT A TIME"; a second substrate run queues behind the suite lease. (AGENTS.md, Worktrees, "ONE FULL SUITE PER BOX AT A TIME")
- A new worktree runs scripts/build-gate-jar.sh before its first substrate-backed test. (AGENTS.md, Worktrees, "A NEW WORKTREE RUNS")
- "Never stop processes by pattern" (no pkill -f, pkill -u, killall, kill $(pgrep ...)); stop only a pid you started and checked. (AGENTS.md, always-on rules)
- A diff in the Windows set is tested on native Windows before its push (uv run scripts/windows_hand_test.py --check). (AGENTS.md, Worktrees, "A diff that touches the Windows set's push filter")
- Test commands, run under the rules above: `uv run pytest -n auto` (unit), `-m lint` (meta-tests), `-m integration` (needs .env), and `scripts/select_affected_tests.py` for the tests a diff affects. (AGENTS.md, Quick start)
