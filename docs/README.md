# Nexus Documentation

Start on the site, then find your section below by what you're trying to do.

- [Install guide](https://hellblazer.github.io/nexus/) — setup for Claude Code, the `nx` CLI alone, or Claude Desktop, with copyable commands
- [Getting started](https://hellblazer.github.io/nexus/getting-started.html) — seven lessons inside Claude Code: index and search a repository, add notes and documents, explore with research and links, ask questions that need many documents, record a decision with an RDR, end and resume a session, and keep Nexus healthy
- [Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) — the RDR lifecycle as it's practised, in six lessons

`docs/*.md` is living reference documentation — kept current with the codebase and safe to trust as-is. `docs/rdr/*.md` is a different thing entirely: an append-only historical decision log (230+ RDR files, plus per-RDR post-mortems) capturing the reasoning behind past design choices, some since superseded. If you're looking for a how-to or a current design reference, stay in `docs/`; only dig into `docs/rdr/` when you need the "why" behind a decision.

## New user

- [Getting Started](getting-started.md) — Install, first index + search, the Claude Code plugin, troubleshooting
- [Installing on Windows](windows-install.md): Windows 11 x64, prerequisites, the step-by-step path, signing and application-control limits
- [Desktop Deployment](desktop-deployment.md) — Install, update and uninstall for Claude Code, Claude Desktop chat and Cowork, and the Desktop extension, plus failure modes
- [MCP Hosts](mcp-hosts.md): run the stdio MCP server in Cursor, Codex CLI, Gemini CLI, VS Code Copilot or another host, and what stays Claude-only
- [Managed Onboarding](managed-onboarding.md) — Use the hosted managed service instead of a local stack

## I want to...

- **Decide which collection something belongs in, or name a new one** — [Choosing and Naming Collections](collections.md) — content type by source, `knowledge` subjects not containers, reuse before create, bare names only
- **Back up my knowledge store** — [Storage Tiers § T3 Backup and Migration](storage-tiers.md#t3-backup-and-migration-exportimport) — `nx store export`/`import`, live T3, `.nxexp` format
- **Fix empty search results after upgrading** — [Getting Started § Troubleshooting](getting-started.md#troubleshooting) (`nx search` returns no results); if you upgraded straight from a pre-PG install, see [Upgrading an existing install](getting-started.md#upgrading-an-existing-install-skip-this-if-this-is-your-first-install) for the two-hop path
- **Check my install's health** — `nx doctor`, see [CLI Reference — nx doctor](cli-reference.md#nx-doctor)
- **Upgrade an existing install** — [Getting Started § Upgrading an existing install](getting-started.md#upgrading-an-existing-install-skip-this-if-this-is-your-first-install) — [`nx self install`](cli-reference.md#nx-self-install) + `nx upgrade`; installs still on ChromaDB (5.x, or 6.x that never migrated) need a two-hop through `conexus==6.18.1` first (run against a local engine; the managed cloud is a later hop, see the migration runbook), since the Chroma-era migration machinery retired at RDR-155 P4b
- **Get a line in my threads entry when a board post arrives** (a red develop run, for one) — [Auras](auras.md) — `nx aura list`, `auras:` in config, `NX_AURAS_OFF`
- **Coordinate agents or sessions** (a mailbox, a work queue, a board, a lock) — [Tuple Space](tuple-space.md) — `nx tuple`, the `tuple_*` MCP tools, atomic claim under a lease

## Operator reference

- [Configuration](configuration.md) — Config hierarchy, `.nexus.yml`, environment variables, logging
- [Container Integration](container-integration.md) — Daemon model for containers and Cowork
- [Agent Lifecycle & Operations](operations/agent-lifecycle.md) — Install → provision → run → upgrade → uninstall: the state model, then each stage in turn
- [Upgrading nexus](migration-runbook.md) — The two upgrade commands (`nx self install`, then `nx upgrade`), what each does, verifying, installs that predate Postgres, a stranded migration banner, and a service that will not start
- [Privacy Policy](privacy-policy.md) — What data nexus stores and where
- [Sensitive documents](sensitivity.md) — How to set, clear and list the sensitive flag, what each surface does with a flagged document, the threat scope, and what is not enforced
- [`operations/`](operations/) — Operator runbooks: [Apple code signing](operations/apple-code-signing.md), [audit-membership interpretation](operations/audit-membership-interpretation.md), [T3 health checks (historical template)](operations/t3-health.md), [engine reaper](operations/engine-reaper.md), [catalog TTL CHECK](operations/catalog-ttl-check.md) (RDR-236 operator step), [manifest chunk-index CHECK](operations/manifest-chunk-index-check.md) (RDR-236 operator step), [manifest labels CHECK](operations/manifest-labels-check.md) (RDR-236 operator step), [ownerless-write cutover](operations/ownerless-write-cutover.md) (executed 2026-10-12; kept as the record), [Tuple space](operations/tuple-space.md) — the seven `nx doctor` tuple rows, dead-letter triage, sweep reading
- [`runbooks/`](runbooks/) — Runbooks for one release, one upgrade step or one incident:
  - Upgrade steps: [the `rdr192-manifest-backfill` rung](runbooks/upgrade-rdr192-manifest-backfill.md), [the retired `aspect-queue-tuples` rung](runbooks/upgrade-aspect-queue-tuples.md), [the `note-tags-array` rung](runbooks/upgrade-note-tags-array.md), [the `manifest-section-labels` rung](runbooks/upgrade-manifest-section-labels.md), [the `manifest-span-fill` rung](runbooks/upgrade-manifest-span-fill.md), [the `retire-keys-sweep` rung](runbooks/upgrade-retire-keys-sweep.md), [`nx upgrade --auto`](runbooks/upgrade-auto.md), [8.5.5 to 8.5.6](runbooks/upgrade-8-5-5-to-8-5-6.md)
  - Installs and recovery: [installs that predate Postgres](runbooks/installs-that-predate-postgres.md), [a local cluster older than PostgreSQL 17](runbooks/local-cluster-older-than-pg17.md), [the RDR-231 note-URI backfill halt](runbooks/rdr-231-note-uri-backfill-halt.md), [restoring a `pg_dump`](runbooks/pg-dump-restore.md)
  - Earlier phases: [RDR-191 Phase 5 cloud FK](runbooks/rdr-191-phase5-cloud-fk.md), [RDR-225 cloud deploy and abort](runbooks/rdr-225-cloud-deploy.md), [RDR-225 tenant removal](runbooks/rdr-225-tenant-removal.md), [RDR-229 P3.1 rollback](runbooks/rdr-229-p31-rollback.md)
  - Maintainer checks: [Desktop surface checks](runbooks/desktop-surface-checks.md)

## Contributor reference

- [Contributing](contributing.md) — Dev setup, testing, code style, release process
- [Architecture](architecture.md) — Reference architecture, module map, design decisions
- [Named workflows](workflows.md): the repo-local Workflow-tool scripts in `.claude/workflows/` (pressure test, dead-wire census)
- [Benchmarking](benchmarking.md) — `scripts/bench/` harnesses: retrieval-quality scoring (RDR-090) and the operator quality proxy (RDR-196 .p2a)
- [Wire Contract Pending](wire-contract-pending.md) — Ledger of engine/client wire-contract pairings deployed ahead of their client half (nexus-1vogq tripwire)
- [Tuple Space](tuple-space.md) — reference for the RDR-205 coordination substrate: engine and client (`nx tuple`, the `tuple_*` MCP tools) shipped together in conexus 7.41.0, paired with `engine-service-v0.1.114`; [walkthroughs](tuple-space-walkthroughs.md)
- [`testing/`](testing/) — [6.0.0 plugin surface coverage matrix](testing/6.0.0-plugin-surface-coverage-matrix.md)

## Reference

- [Storage Tiers](storage-tiers.md) — T1/T2/T3 model, data flow, service substrate
- [Document Catalog](catalog.md) — Document registry, typed links, purposes, topic taxonomy
- [Repo Indexing](repo-indexing.md) — File classification, chunking pipeline, frecency scoring
- [Querying Guide](querying-guide.md) — When to use which retrieval interface
- [Plan-Centric Retrieval](plan-centric-retrieval.md) — `nx_answer`, plan matching, scenario templates
- [Plan Authoring Guide](plan-authoring-guide.md) — YAML schema for plan templates
- [CLI Reference](cli-reference.md) — Every command, every flag
- [MCP Servers](mcp-servers.md) — The two bundled MCP servers and their tools; [MCP Hosts](mcp-hosts.md) for other hosts
- [RDR: Research-Design-Review](rdr.md) — Lifecycle, workflow, Nexus integration, templates

## Researcher / historian

Historical and exploratory material — design reasoning, forensic records, and proposals that are not live reference docs. Read for context, not as current behavior.

- [`rdr/`](rdr/) — All accepted and historical RDRs; [`rdr/README.md`](rdr/README.md) is the RDR index. [`rdr/post-mortem/`](rdr/post-mortem/) holds per-RDR post-mortems (drift between an RDR's decision and what shipped) — not to be confused with [`postmortem/`](postmortem/) below, which covers incident post-mortems unrelated to any single RDR.
- [`postmortem/`](postmortem/) — Incident post-mortems (production bugs, forensics investigations), e.g. [PDF index collection mismatch](postmortem/2026-03-23-pdf-index-collection-mismatch.md), [daemon concurrency forensics](postmortem/2026-06-05-daemon-concurrency-forensics.md), [RDR-110/113 remediation chain](postmortem/2026-05-16-rdr110-113-remediation-chain.md) (reads live atop abandoned RDR-110..119; successor is RDR-127).
- [`exploration/`](exploration/) — Internal design exploration, surveys, draft proposals. Two entries are normative despite the folder name: [MCP Tools vs Agents](exploration/mcp-vs-agents.md) (why `nx_answer` replaced the agent pair, cited from [Querying Guide](querying-guide.md#see-also)) and [Taxonomy Projection Tuning](exploration/taxonomy-projection-tuning.md) (cited from [Storage Tiers](storage-tiers.md#t2----memory-bank)). Subsystem essays, kept true to the code: [Xanadu in Nexus](exploration/xanadu-in-nexus.md), [Linda in Nexus](exploration/linda-in-nexus.md), [Research in Nexus](exploration/research-in-nexus.md). Historical records: [agentic-cockpit](exploration/agentic-cockpit.md) and [a2ui-summary](exploration/a2ui-summary.md) read atop abandoned RDR-110..119, with successor RDR-127 (closed); the May 2026 workflow-engine set ([README](exploration/workflow-engine-README.md), [brainstorm](exploration/workflow-engine-brainstorm.md), [synthesis](exploration/workflow-engine-synthesis.md), [design](exploration/workflow-engine-with-ext-apps.md)) is an exploration that no RDR adopted. [metadata-consistency-matrix.md](exploration/metadata-consistency-matrix.md) is the template for historical-banner framing used across this tree.
- [`migration/`](migration/) — Frozen records: the pre-6.0 [upgrade guide for 4.34.x](migration/upgrading-to-4.34.md) and the RDR-101 event-sourced catalog migration (Phases 0-6, complete; the verbs those docs reference were retired). Nothing there is a live procedure. For the current upgrade path, see [Upgrading nexus](migration-runbook.md) and [`nx upgrade`](cli-reference.md#nx-upgrade).
- [`plans/`](plans/) — Historical implementation plans, e.g. [RDR-078 plan-centric retrieval](plans/2026-04-14-rdr-078-plan-centric-retrieval-impl-plan.md), [RDR-079 operator dispatch](plans/2026-04-15-rdr-079-operator-dispatch-plan.md), [RDR-080 migration scope](plans/2026-04-15-rdr-080-migration-scope.md).
- [`field-reports/`](field-reports/) — Production shakeout reports, e.g. [architecture-as-code from ART](field-reports/2026-04-15-architecture-as-code-from-art.md).
- [`proposals/`](proposals/) — Standalone application proposals and design write-ups: [Beyond Similarity Search](proposals/beyond-similarity-search-application.md), [Open Ontologies](proposals/open-ontologies-application.md). Both not adopted (nexus-z93bq, 2026-09-28); kept as historical records.
- [`integrations/`](integrations/) — External integrations: [DEVONthink scripts](integrations/devonthink-scripts.md), [DEVONthink smart rules](integrations/devonthink-smart-rules.md).

## Claude Code Plugins

- [conexus Plugin](../conexus/README.md) — Agents, skills, session hooks, MCP servers, slash commands
- [sn Plugin](../sn/README.md) — Serena + Context7 MCP servers with subagent guidance

## Origins

Nexus synthesizes patterns from mgrep (UX, citation format), SeaGOAT (git frecency scoring, hybrid search), Arcaneum (PDF extraction pipeline), and Mixedbread (cloud vector store, succeeded by self-hosted ChromaDB and now by the native nexus-service over Postgres 17 + pgvector). Three storage tiers, no raw content storage outside the source repos, and a specification-before-code workflow recorded across 230+ RDRs.
