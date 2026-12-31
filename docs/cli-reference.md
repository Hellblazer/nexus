# Nexus CLI Reference

Every `nx` command and flag. This is the **command reference** — exhaustive but skim-friendly. For **which retrieval interface to reach for** (`nx search` vs the MCP `search()` / `query()` / `nx_answer` tools), see [Querying Guide](querying-guide.md). For the MCP tool catalog, see [MCP Servers](mcp-servers.md).

Global flags: `--help`, `--version`, `-v`/`--verbose` (enable debug logging).

---

## nx search

Semantic search across T3 knowledge collections. For how `nx search` relates to the MCP search interfaces and the search-quality mechanics (topic boost, distance thresholds, contradiction flags), see [Querying Guide § Search quality features](querying-guide.md#search-quality-features).

```
nx search "authentication middleware" --corpus code --hybrid --n 20
nx search "resolve_active_session_id" --corpus code --lexical
```

| Flag | Description |
|------|-------------|
| `QUERY` (positional) | Search query text |
| `PATH` (positional, optional) | Scope search to files under that directory |
| `--corpus NAME` | Collection prefix or full name (repeatable; default: `knowledge`, `code`, `docs`) |
| `--repo NAME_OR_TUMBLER` | Scope to one registered owner's collections, by owner name or dotted tumbler (repeatable). Replaces the default `--corpus` prefixes; combines with an explicit `--corpus` (GH #1527) |
| `--hybrid` | Blend git frecency into the ranking for code corpora (0.7*vector + 0.3*frecency). Until nexus-06aei this also merged ripgrep keyword hits from a local line cache; that half is gone and the flag is now the frecency switch alone |
| `--lexical` | Also search the engine's exact-text indexes (PostgreSQL full-text + trigram; a one-word query matches by exact, case-insensitive substring in place of trigram similarity, and a query of more than 8 words uses full-text only) and ADD those hits to the vector results. Finds a rare identifier or exact token a semantic search misses; measured 0.167 -> 0.698 precision@10 on rare tokens (RDR-217 Phase 1). Lexical hits are exempt from the distance threshold. Refuses on a backend without the route rather than silently returning vector-only rows |
| `--no-rerank` | Disable cross-corpus reranking (use round-robin instead). Reranking runs SERVER-side (RDR-188): the engine scores candidates (Voyage rerank-2.5, or the local ms-marco cross-encoder without a Voyage key); a degraded rerank is reported on stderr and results fall back to distance order. In local mode the engine scores the first `max(3 x n, 60)` candidates in vector order, not all of them; cloud mode scores every candidate (`search.rerank_max_candidates` overrides either; [Querying Guide](querying-guide.md#rerank-scores-a-capped-candidate-set)) |
| `--where KEY{op}VALUE` | Metadata filter (repeatable; multiple flags are ANDed). Operators: `=`, `>=`, `<=`, `>`, `<`, `!=`. Range operators (`>=`, `<=`, `>`, `<`) auto-coerce an unambiguous numeric literal to a number for ANY field (numeric compare; JSON-string metadata values will not match a numeric operand); quote the value (`--where "created>='2026-01-01'"`) to force an ordered-STRING compare (correct for ISO dates; beware `'9' > '10'` lexically). Equality/`!=` coerce only the known numeric fields (`bib_year`, `bib_citation_count`, `page_count`, `chunk_count`). Example: `--where bib_year>=2024 --where section_type!=references`. The engine takes one condition per field, so two conditions on one key with an operator in either (a range such as `--where bib_year>=2020 --where bib_year<=2024`, or two `!=`) are refused up front: filter on one bound and drop the rest yourself. Repeating the same key with `=` for two DIFFERENT values (`--where k=a --where k=b`) is a caller error, not an OR — no record can equal both — and raises loudly instead of silently keeping the last value; scope "any of several exact values" as two queries unioned client-side (single-key `$in` tracked as nexus-4gzc8; see [PDF Extraction Backends](#pdf-extraction-backends) for a worked `extraction_method` example) |
| `--max-file-chunks N` | Exclude chunks from files larger than N chunks (code corpora only; ANDs with `--where`) |
| `-m` / `--n` / `--max-results NUM` | Max results (default 10) |
| `-A N` | Show N lines of context after each matching line (within chunk) |
| `-B N` | Show N lines of context before each matching line (within chunk) |
| `-C N` | Show N lines before and after each match (equivalent to `-B N -A N`) |
| `-c` / `--content` | Show matched text inline under each result (truncated at 200 chars) |
| `-r` / `--reverse` | Reverse result order (highest-scoring last) |
| `--vimgrep` | Output as `path:line:col:content` (query-aware: reports best-matching line) |
| `--json` | JSON array output |
| `--files` | Unique file paths only |
| `--compact` | One line per result: `path:line:text` (grep-compatible) |
| `--bat` | Syntax highlight with `bat` (ignored with `--json`/`--vimgrep`/`--files`) |
| `--no-color` | Disable colored output (also skips `--bat`) |
| `--threshold DISTANCE` | Override per-collection distance threshold (raw cosine distance, lower = stricter). Applies uniformly across selected collections. (RDR-087) |
| `--no-threshold` | Disable distance-threshold filtering entirely. Mutually exclusive with `--threshold`. Workaround for silent threshold-drop on dense-prose collections. (RDR-087) |
| `--quiet` | Suppress the RDR-087 silent-zero stderr note ("candidates dropped across N collections...") when every candidate is filtered by the distance threshold |

### Sensitive hits (RDR-243)

The flag, the withhold and badge behaviour, the threat scope and what is not enforced are described in [Sensitive documents](sensitivity.md).

A hit from a document its owner flagged sensitive is handled by who reads stdout. Under Claude Code (`CLAUDECODE` or `CLAUDE_CODE_ENTRYPOINT` set to a non-blank value), `nx search` replaces the hit, in every output format, with one line, `[sensitive] <tumbler>: content withheld` (the tumbler is the hit's first sensitive owner in tumbler order, left out when none resolves; no title, path or snippet), and prints `N sensitive hits withheld` after the results. `--json` keeps the array's length: a withheld hit becomes `{"sensitive": true, "sensitive_owner": "<tumbler>", "stub": "<the line>"}`. In a terminal the hit prints with a `[sensitive]` badge (the `--vimgrep` badge sits in the text field, `--files` is unchanged) and, in the prose formats, a line asking the reader not to quote it. Every `--json` item carries a `sensitive` bool. `sensitivity.mcp_output` governs the MCP tools only; the CLI has no switch.

`nx catalog show`, `nx catalog list` and `nx catalog search` follow the same rule (RDR-243 Q2, nexus-rfvyy.1). Under Claude Code a sensitive document's row is its stub: `[sensitive] <tumbler>: content withheld` takes the row's slot, followed by `N sensitive hit(s) withheld`; `--json` keeps the array's length and the stub row carries the tumbler, `content_type`, `physical_collection`, `chunk_count`, `indexed_at`, `sensitive: true` and `withheld`, and no title, author, path, URI or bibliographic field. `show` prints the stub card; an edge that touches a sensitive document keeps its tumblers and type, loses its `meta` (in `--json`) and prints no span text. In a terminal the row prints whole with a `[sensitive]` badge, preceded by the reader line in the text formats; `--json` rows carry `sensitive: true` and `badge`. A page with no sensitive row prints as before.

**A search past the engine's statement bound fails once.** The engine answers it with HTTP 503 `search_statement_timeout`; the client raises `SearchStatementTimeout`, does not resend it, and the remedy is a narrower search (fewer collections, a filter, a smaller `--n`). Engines up to 0.1.211 still send a 500. A search that runs out of fan-out answers 503 `search_fanout_exhausted`; the client resends it once after `Retry-After` and then raises `SearchFanoutExhausted`, and the remedy is to try again shortly or narrow the search. See [architecture](architecture.md), client-side search.

### Search telemetry (`.nexus.yml`)

RDR-087 observability surfaces are configurable via the `telemetry` section:

```yaml
telemetry:
  search_enabled: true        # Phase 2.2: persist per-call threshold-filter rows to T2 (search_telemetry table)
  stderr_silent_zero: true    # Phase 1.2: emit stderr note when a query returns zero results due to threshold filtering
```

Both default `true`. Set either to `false` to opt out project-wide. Query strings are sha256-hashed before persistence — raw queries are never stored.

---

## nx index

Index content into T3 collections.

```
nx index repo ./my-project
```

| Subcommand | Description |
|------------|-------------|
| `repo PATH` | Index code repository (smart classification: code to `code__`, prose to `docs__`, RDRs to `rdr__`) |
| `rdr [PATH]` | Index RDR documents in `docs/rdr/` into `rdr__` collection (default: current dir) |
| `pdf PATH` | Index a PDF document into T3 `docs__CORPUS` |
| `md PATH` | Index a Markdown file into T3 `docs__CORPUS` |
| `failures` | List durable per-file index-failure records (nexus-nukn3) |

**Unchunkable sources (nexus-rqsh1, Hal directive 2026-08-15):** the indexer never registers a catalog document for a file it will not chunk. `repo` discovery silently skips zero-byte, binary-content and whitespace-only files (the last under nexus-5j8fp; counted in a `skipped_unchunkable` summary line — expected noise in an unbounded walk); the single-file forms (`md`, `pdf`, `rdr`) instead FAIL LOUD with a clean error naming the file (the operator named that exact file, so plain success with nothing registered would mislead); for a zero-byte, binary or whitespace-only file that happens before any catalog write. Content that chunks to nothing (only empty headings, or frontmatter alone) is found only after registration: `md` and `pdf` raise `UnchunkableContentError` and roll back a document this call minted, so no document with zero chunks is left reporting success. In `repo`, a PDF that chunks to nothing is marked failed and skipped for that file, and the run goes on (see the unextractable-file exit code below). In `rdr`'s batch walk an unchunkable file fails that file only, counted, never aborting the batch. `repo` staleness also now treats a doc whose catalog `index_state` is `indexing`/`failed` as stale regardless of content-hash match (nexus-cp46b) — a doc stranded by a failed upload drains on the next normal run, no `--force` needed.

**Repo files register under the repo owner (nexus-3o4lt, 2026-09-04):** a Markdown or RDR file that lies inside a git checkout is a repo document whichever command indexes it. `rdr` and `md` (and `nx collection reindex`) register such a file under the repository's own owner, the identity `repo` mints, with a repo-relative path and content type `rdr` when it lies under one of the repo's configured `indexing.rdr_paths` (default `docs/rdr`); `--corpus` no longer selects the owner for a repo file (an info log names the divergence). Before this, those commands resolved a curator owner by corpus name and stored the absolute path, so an RDR indexed before `repo` had walked it was invisible to every owner-scoped reader (canonical RDR resolution, supersedes and related edges) and re-registered as "new" by every later `repo` run: 198 such rows on one install. PDFs keep the corpus identity: a paper filed in a repo is a curated corpus document. Files outside any git repo, and anything under nexus's own config directory (where `nx dt index` stages DEVONthink content), are unchanged. A file that exists only inside an agent worktree (`<primary>/.claude/worktrees/<agent>/`) has no durable identity and the command FAILS LOUD naming it, before any chunk or catalog write, the same rule as unchunkable content; a worktree file the primary also holds registers as the primary's file.

**Common flags (`repo`, `rdr`, `pdf`, `md`):**

| Flag | Description |
|------|-------------|
| `--force` | Force re-indexing, bypassing staleness check (re-chunks and re-sends every chunk in place). Does NOT by itself force a Voyage re-embed — `repo` (nexus-4jj40 round 5) and `pdf`/`md`/`rdr` (nexus-8143o, same split) all share this: the server's own existence-partition still skips the billed embed call for a chunk whose text is byte-identical to what is already stored, refreshing only its metadata. See `--re-embed` below |
| `--re-embed` | Requires `--force`. Also forces a Voyage re-embed of every chunk, even one whose text is unchanged (the pre-decoupling `--force` behaviour). Without it, `--force` alone re-chunks and re-sends every file/document; the server's own existence-partition still skips the billed embed call for a chunk whose text is byte-identical to what is already stored, refreshing only its metadata (e.g. a chunker classification change). Reserve `--re-embed` for a genuine embedding-model change. Applies to `repo`, `pdf`, `md`, `rdr`, and `nx dt index` |
| `--monitor` | Print per-file progress lines. For `pdf` and `md`, also shows a per-chunk tqdm progress bar during embedding. Auto-enabled when stdout is not a TTY (piped, backgrounded, CI) |

**On a plain re-index, `--force` alone keeps the skip — this is the common case, not an edge case.** Re-running `--force` on an already-indexed file re-chunks and re-sends every chunk, but for a chunk whose text has not changed the server's existence-partition still recognizes the same chash and skips the billed embed, refreshing only metadata; nothing about `--force` clears that chunk out first. For `pdf` specifically, `--force`'s own pre-flight cleanup (breaking a partial-ingest deadlock, unrelated to `--re-embed`) does NOT change this: it only deletes T3 chunks no live catalog manifest still references, so an already-indexed PDF's CURRENT chunks — the ones a re-run would otherwise skip re-embedding — survive that cleanup untouched. `--re-embed` is the only lever that forces the embed regardless.

**`repo`-only flags:**

| Flag | Description |
|------|-------------|
| `--frecency-only` | Update frecency scores only; skip re-embedding (faster, for re-ranking refresh). Mutually exclusive with `--force` |
| `--since-head` | Index only the git delta since the last indexed commit (`owners.head_hash`): changed files re-index, deleted files' docs prune, full-tree passes (staleness pulls, housekeeping, misclassified/orphan prunes) are skipped. A file the delta names that the catalog already holds as indexed (fence `complete` at the file's current hash, a chunk of the document in T3 with the current model) is skipped, not re-indexed: the delta is the files that differ from the base commit, and a base that did not advance, or a file that changed and changed back, offers files an earlier run already indexed. The skip is decided from the catalog for the delta's own documents, with no sweep of the collection. Worktree-inclusive. Falls back to a full index when no usable base exists; ignored with `--force`. The per-commit hook's fast path. The base is NOT advanced past a run that dropped a file for want of a catalog document (see the paragraph on files with no catalog document below), and a `since_head_base_not_advanced` WARNING says so; the next run re-offers the file |
| `--corpus [docs\|knowledge]` | Corpus routing for auto-classified prose/PDF files (default: `docs`). `docs` routes to `docs__` collections; `knowledge` routes to `knowledge__` collections instead. The opt-in is durable: it stamps a marker on the `knowledge__` collection's catalog row so a later, unrelated write (a T3 chunk write, a migration cascade) can never silently repoint prose back to `docs__` (GH #451; nexus-l52ms). **Repos that opted in before this marker existed:** re-run `nx index repo --corpus knowledge` once — the command always re-derives and re-registers the knowledge collection on every invocation, which backfills the marker on the existing row with no other action needed |
| `--sensitive-glob PATTERN` | Repeatable (RDR-243 Q8). Register every file whose repo-relative path matches `PATTERN` as sensitive. Matching is gitignore-like: a pattern with no `/` (a trailing one aside) is matched against every file and directory name at any depth (`*.pem`), and a directory name matches its whole subtree (`secrets`, `secrets/`; a trailing `/` matches directories only); one with a `/` is matched against the POSIX path from the repo root; `**/` matches zero or more directories (`**/*.pem` finds a top-level `a.pem`, `secrets/**/x` finds `secrets/x`); `*` also matches across `/` (`secrets/*` is the subtree). The run prints how many of the files it visited each pattern matched, and warns on stderr when a pattern matched none (a typo would otherwise index the files it meant to protect as ordinary); with `--since-head` only the files the delta visits are flagged. The flag is set during catalog registration, before any chunk is written, on a new document in its register request and on an existing one through the audited `set_sensitivity` route (also when the file is unchanged). A later run never lowers it (`nx catalog sensitive --clear --reason` does). A repo run has no `--ack-external-embedder`: a matched file whose collection embeds with Voyage AI (every collection in cloud mode) is skipped with a warning, not sent; with a local embedder it is indexed on this machine, and a matched PDF is extracted by the local MinerU subprocess. A matched file whose flag the catalog did not confirm is not indexed. Refuses before any write when the engine does not advertise `catalog_sensitivity_supported`. |
| `--on-locked {skip,wait}` | Behavior under contention (default: `wait`). Per-repo advisory lock (two `nx index repo` on the same repo): `skip` exits immediately, `wait` blocks. |

| `--no-taxonomy` | Skip automatic topic discovery after indexing |
| `--debug-timing` | Emit an end-of-run per-stage breakdown to stderr (chunking / embed / upload / retry seconds per file, aggregated with percentages). Instruments code, prose, and PDF per-file paths — silent without the flag. Use when investigating "why did indexing take N minutes?" (introduced 4.9.0, nexus-7niu) |

Per-file indexing runs with bounded concurrency (6.3.1, nexus-cfc72): by default, when both the vectors and catalog backends are the HTTP service, `min(4, max(2, cores // 4))` workers in local mode (2 on 4 and 8 cores, 4 from 16 cores up; the engine admits `cores / 2` concurrent embeds and shares the machine with the client) and 2 against the cloud service; a source file over the local 16-chunk cap is written one request at a time by its own worker, so the worker count is what keeps more than one embedding batch in flight. 1 otherwise. `NX_INDEX_CONCURRENCY=N` overrides (a warning is logged when it forces concurrency past the backend gate). Progress callbacks and post-store hook chains are serialized; `--debug-timing` gains a `hooks_s` bucket so hook-serialization wait is visible separately from upload time.

Every `nx index repo` run also writes a per-repo log file at `~/.config/nexus/logs/index-<repo>-<hash8>.log` (6.3.3, nexus-mjc9l) — `tail -f` it to watch progress independent of terminal buffering, or check it after the fact if the terminal session is lost. Each run starts with a fresh file; the previous run's content survives as `.log.1`.

**Two clones with one folder name (RDR-254, Gap 4):** a repository's owner is named after its folder. When you index a second clone whose folder name matches an existing repo owner, and that owner's recorded root is a different git work tree that is still on this machine (or one `nx` is not permitted to read), the second clone gets its own owner, named `<folder>-<hash8>` (the hash is the one in the log file name above), and the first owner is left as it is. Nothing is refused. Anywhere an owner is named (`nx catalog owners`, `--owner` and `--repo` on the search and catalog commands), the first clone is `nexus` and the second `nexus-1a2b3c4d`; the tumbler works for either. A root that is gone keeps one owner, and so does the same clone reached through a symlink, or through a differently cased path on a case-insensitive filesystem (a network share that reports every file as inode 0 can make two directories look like one). A root recorded by another machine, a container path or an unmounted volume reads as gone too, so those keep the single-owner behaviour, and after a remount the roles can reverse: the clone that took the owner over keeps it, and the first clone becomes `<folder>-<hash8>` on its next run. If the name `<folder>-<hash8>` is already taken by another repository's owner, the second clone's owner takes the full hash instead. An owner that two clones already share keeps its documents and the mixed roots they have, and `nx index repo` prints the [move hint](#move-hints) for it. The clone whose hash that owner no longer carries gets its own owner on its next registration, with a new collection: that run indexes and embeds the whole clone again, which costs embedding calls in cloud mode. Two clones registering their first owner at the same moment can both claim the plain name; the later one overwrites the owner once, and splits itself on its next run.

**Observability output** (stderr, all emitted automatically during `repo` runs):

- **Per-file line** — `  [N/total] path — K chunks  (T.Ts)` printed as each file completes (or when `--monitor` / no-TTY).
- **`[eta]` line** — every 5 s (was 60 s until nexus-s71lr; a single file taking anywhere under the old interval produced zero in-loop signal — the reported case was a 13-minute bulk embed with no output at all): `[eta] N/total files · C chunks · Xs/file avg · ~M min remaining`. Fires regardless of TTY so CI / `nohup` / `tail -f` see pace even when tqdm suppresses its bar (introduced 4.8.0, nexus-vatx Gap 3).
- **`[post]` phase markers** — after the per-file loop, the pipeline keeps running for RDR discovery, pruning, pipeline-version stamping, and catalog registration. Each phase emits `[post] <phase>…` / `[post] <phase> done (Xs)`, bookended by `[post] Post-processing complete (Xs)` (introduced 4.8.0, nexus-vatx Gap 2). Catalog linking is three of those phases since 7.22.0 (nexus-jg3x5): `[post] Catalog linking: rdr…` / `… rdr done (8.1s)`, then `prose`, then `pdf` — each pair only for a generator that has a new document of its source type to link (no phantom `pdf` pair on a batch with no PDF), the duration being the one recorded in the `catalog_hook_stage_timing` log event; a generator that fails closes its phase with `… <kind> failed (Ns)`.
- **Transient-error backoff summary** — on exit, if any Voyage / vector-store retry fired: `Transient-error backoff: Xs total (voyage ..., chroma ...)` (the second label still reads `chroma`; it counts vector-store write retries). Silent on clean runs. Visible on exception paths (introduced 4.8.0, nexus-vatx Gap 4a).
- **Rate-limit brake summary** — on exit, if the shared rate-limit brake paused any writer this run: `Rate-limit brake: N pauses, Ss`. Silent when the brake was never tripped. Emitted by `nx index repo`, `nx index pdf` (single-file and `--dir`), and `nx index md`. See "Voyage per-project rate limit" below (nexus-cy9u7).
- **`nx index rdr`'s `[embed]` heartbeat** (nexus-s71lr) — unlike `repo`, this command had no in-loop signal at all. A background heartbeat, armed for the whole run and touched at every file completion, prints `  [embed] N/total RDR document(s) still running (Xs elapsed)` every 5 s while a file's embedding is taking longer than that — always on, not gated behind `--monitor`. Silent for a normal, fast run (no file clears the 5 s window).
- **`nx index pdf --dir`'s `[embed]` heartbeat** (nexus-s71lr) — the batch loop echoes `[i/total] name…` and only completes the line after that PDF finishes indexing; a slow PDF was silence between those two echoes. Same mechanism as `index rdr`'s heartbeat above: `  [embed] i/total PDF(s), N chunks still running (Xs elapsed)` every 5 s, always on.
- **`nx store import`'s `[embed]` heartbeat** (nexus-s71lr) — the import is one call with no per-record progress at all (worse than the per-file loops: not even a start/end line per record). Same mechanism, armed for the whole call: `  [embed] importing <file> still running (Xs elapsed)` every 5 s, always on.
- **`nx store put`'s `[embed]` heartbeat** (nexus-s71lr pass 3) — a single document is still ONE embed call, and a large document's embed can run a minute+ with zero progress signal. Same mechanism, armed for the whole `db.put()` call: `  [embed] storing <title> still running (Xs elapsed)` every 5 s, always on.
- **`GET /v1/status`** (nexus-s71lr, engine-side) — additive endpoint serving live embed-activity counters (`embedding_mode`, `local_embed_activity` for the local bge path, and — pass 3 — `embedder_activity`, a map keyed by model token covering the cloud-mode Voyage/CCE embedders too, so a cloud install is no longer always `null`). `nx doctor` (also `--check-engine-activity` standalone) polls it and renders one "Engine activity: …" line, falling back to the busiest tracked embedder when `local_embed_activity` is null.
- **`POST /v1/install-ping`** (nexus-h5olw, engine-side) — additive unauthenticated route recording the client's daily install ping into the global, RLS-free `nexus.install_pings` table (telemetry-014) and a keyed source fingerprint (telemetry-015). 202 on accept; 400 on any malformed or over-long field; 429 with `Retry-After` past the mint-route rate limits (per remote address, then per install id). Active installs = distinct `install_id` in the trailing 28 days. See `nx telemetry status`.

**Voyage per-project rate limit (nexus-cy9u7):** the engine embeds server-side on write, so a bulk `nx index` run's real "embed pressure" is its T3 vector-write and catalog manifest-write request rate. Voyage's RPM budget (4000 RPM for `voyage-context-3`) is per PROJECT, not per process or per worker — every concurrent worker thread AND every concurrent `nx index` session sharing that Voyage project draws from the SAME budget. Every write path now routes through a shared process-wide "rate brake" — `HttpVectorClient.upsert_chunks` (the one choke point every T3 write call site funnels through: the ChunkBatcher's combined-write flush, the per-file prose/code fallback, and PDF indexing, which never uses the batcher), the catalog manifest write, and the migration-ETL leg. The first worker to see ANY retryable transient failure — a 429, 502, 503, or 504, or a retryable transport error (connect refused, read timeout, ...), not only a narrow 429/503-with-`Retry-After` signal — pauses EVERY writer in this process until the same shared deadline, instead of each worker backing off independently and re-firing the limit the moment its own backoff elapses (the 2026-08-15 incident, conexus-ddh0/nexus-99r7y: the engine was retrying Voyage internally and the edge's own timeout surfaced to the client as a 502/504 with no `Retry-After` at all — a signal the narrower pre-fix scope would have missed entirely). The pause is floored at the server's `Retry-After` when one is supplied, otherwise an escalating default (2s, doubling per consecutive process-wide trip, capped at 60s); it resumes at the base delay once a write succeeds. `nexus-99r7y` (engine fail-fast with an explicit 429 + `Retry-After` instead of a bare edge timeout) sharpens this signal but is **not required** for the brake to engage — the escalating-default path covers every retryable failure shape either way.

**Deliberate coupling, disclosed (nexus-gvuv0):** the catalog manifest write also trips this SAME brake on a plain connectivity error (a dropped connection, a timeout) with no HTTP status involved at all — not only on a rate-limit signal. This is intentional: the manifest write and the T3 vector write land on the same local engine process, so a connectivity blip there is evidence the ENGINE is struggling, not evidence of a Voyage-specific problem — pausing every writer briefly is cheap and self-corrects on the next successful write. A locally-restarting engine can therefore pause bulk vector writes too, briefly, even though the vector-write path itself saw nothing wrong.

This brake is a per-PROCESS coordination mechanism — it cannot see or pace OTHER processes/sessions sharing the same Voyage project, and it is attempt-bounded, not time-unbounded: each write-retry wrapper keeps its own attempt budget (only widened for a narrow 429/503+`Retry-After` signal), so a genuinely dead upstream still fails in bounded time — worst case per call ranges from ~2-5 minutes (a generic transient failure, process already mid-incident — this includes `http_vector_client._request`'s own inner gateway retry, ~17s, stacking with the outer wrapper's per-attempt sleep) to ~35 minutes (a sustained rate-limit window with the server consistently reporting a large `Retry-After`); see `nexus.retry`'s wrapper docstrings for the exact per-path numbers. Operators running several bulk `nx index` invocations concurrently (multiple terminals, multiple CI jobs, multiple agents) against the same account should size that concurrency with the shared 4000 RPM budget in mind; the brake reduces self-inflicted pile-ups within one process but is not a substitute for sizing the job.

**Concurrent / interrupted runs (nexus-lcmbp):** a pipeline row stranded in `running` state is checked by heartbeat freshness before a retry proceeds. A `running` row younger than the stale threshold (5 minutes) now fails LOUD — HTTP 409 `conflict_running`, surfaced client-side as a non-zero exit with a remedy string — instead of the old silent `rc=0` skip that wrote zero chunks and reported success. A `running` row older than the threshold, or one marked `failed`, resumes normally; a `completed` row is skipped as up to date. Batch `--dir` mode places a fresh-heartbeat conflict in the run's failures bucket rather than aborting the whole batch — every file is still attempted, unless a MinerU breaker trip stops the run (RDR-237, below) (nexus-uqq9z: the batch as a whole now exits non-zero once any file lands in that bucket; see the Exit code note below).

Two related output lines are new since the RUNFENCE arc (nexus-5xn3k): `skipped: index fresh (use --force)` on `repo`/`pdf`/`md`/`rdr`/`nx dt index` paths where a staleness no-op previously printed nothing or `Indexed 0 chunk(s)`; and an end-of-run `WARNING: N of the M indexed above had completion refused by the engine's fail-closed verify (fence left at 'indexing') — NOT fully indexed. Re-index or --force to retry.` The refusal warning means the manifest write succeeded but the engine's completion-verify step declined to stamp the document complete — `index_state` stays `'indexing'`, the chunks are real (already counted among the files indexed this run) but the document is not fully indexed until a subsequent run — usually `--force` — completes the fence. `nx catalog show TUMBLER_OR_TITLE` (`index_state`) and `nx doctor`'s `stale index-run fences` check (see [nx doctor](#nx-doctor)) both name documents left in this state (`nx catalog manifest-verify`, formerly the other pointer here, is [retired](#nx-catalog-manifest-verify--retired) as of RDR-191 Phase 6). Since 7.22.0 (nexus-l6tr7) a `nx dt index` batch that mixes a flush-grain refusal (counted in `indexed`) with a propagating one (bucketed into `failed`) prints the split instead — `N completion refusal(s) …: K of the M indexed above and J listed under failed` — and a bucket count the run-wide collector cannot account for is reported as recording drift (`complete_refused_count_mismatch`), never clamped; either way the run exits non-zero.

**Superseded-chunk sweep summary (nexus-39upx):** when a re-index changes a document's extracted text, the new chunks land under new content hashes and the old ones fall out of the manifest. An old chunk no other document owns is then out of search and the get/list reads, which require a live owner in the chunk's own collection (RDR-192), but it stays in T3 until swept, and a lookup by chash (a citation, `resolve_chash`/`resolve_span`) still returns its text by default (`resolve_chash` until the reaper's quarantine copy is deleted). `nx index repo` / `nx dt index` / `nx index pdf` / `nx index md` report the sweep at end-of-run: `swept N superseded T3 chunk(s) left behind by a changed re-index (nexus-39upx)` is informational (a successful cleanup, not a problem — it does not affect the exit code). `WARNING: superseded-chunk sweep skipped for N document(s) (REASON, ...): dropped chunks no other document owns are out of search but stay in T3, readable by chash, until the engine reaper collects them (quarantined after a 30-day grace, deleted 14 days later).` means the post-commit sweep did not delete the chunks one or more documents dropped this run. Reasons: `gate_timeout` (a lock wait over 2 s in the sweep's transaction, either the per-collection sweep gate, which concurrent writes and other sweeps on that collection hold, or a row lock; the engine reports both as SQLSTATE 55P03), `statement_timeout`, `sweep_failed`, `before_read_failed`, `note_lookup_failed`, `delete_failed`, `no_catalog`. A dropped chunk another document still owns stays searchable, as it should. The engine reaper finds ownerless chunks from the manifest with no record of the skip, when it is enabled and its checks pass (a refusal is a `gc_audit` row and an engine WARN). No command reclaims them sooner: a re-index does not drop them again, and `nx t3 gc` uses the reaper's grace; when the reaper is disabled or refuses, `nx t3 gc -c COLLECTION` collects them once the grace has passed. The run also logs one `superseded_sweep_skipped` event with the skip count, the distinct document count, the count per reason and the collections, and the line still counts toward the non-zero exit described next.

**Exit code (nexus-tp8yk):** `nx index repo` and `nx dt index` now EXIT NON-ZERO when the run ends with any completion refusal, catalog manifest-write failure, manifest-identity drop, or superseded-chunk sweep skip — the WARNING classes described above. Previously these were WARNING-only (`rc=0`); a script or CI job that gated on the exit code alone could not tell a damaged run from a clean one. The failure message names the remedy (re-index with `--force`; `nx catalog manifest-verify <tumbler>`, formerly also named here, is [retired](#nx-catalog-manifest-verify--retired) as of RDR-191 Phase 6 — use `nx catalog show <tumbler>` instead). This is a NEW exit-code condition on an existing command — a "clean" run that used to exit 0 with WARNING lines now exits non-zero; any automation keying on `nx index repo` / `nx dt index`'s rc should account for this. An UNCONFIRMED completion stamp (a pre-fence engine's `None` sentinel — no verify was possible at all) is a separate case and stays WARNING-only at `rc=0`; only a POSITIVE engine verdict (a refusal) or a write/identity failure triggers the non-zero exit.

**Files with no catalog document (RDR-223, nexus-z0o2p.20):** `nx index repo` no longer writes the chunks of a file that has no catalog document. Before, those chunks went through the legacy ownerless upsert: stored, hidden from every read by the `live(c)` filter, and refused outright once the engine stops accepting ownerless writes. Now the run refuses such a file before chunking it, counts it as neither indexed nor fresh, and prints, on stderr at end of run:

```
  WARNING: 2 document(s) (collection(s): code__repo__voyage-code-3__v1) were NOT indexed: catalog registration returned no document identity to own their chunks, so nothing was written. Fix the registration failure (see the 'catalog_hook_register_failed', 'catalog_hook_register_refused', 'catalog_hook_failed' or 'preflight_register_failed' log event) and re-run the index.
    not indexed: /path/to/a.py (register_failed)
    not indexed: /path/to/b.py (catalog_hook_failed)
```

The cause after each name is `register_failed` (the hook could not build the file's landing row), `register_refused` (the engine refused the row: its derived source URI lies outside the owner's repository root), `no_outcome_row` (the commit answered no row for a row that was staged), `catalog_hook_failed` (the run's reconcile commit failed, for example a catalog outage or another run of the repository committing at the same time), `oversize_no_catalog_document` (an oversize file whose document id was lost after the run dispatched it, so its oversize write had no owner; the net under the up-front refusal) or `unexplained`. Up to 10 files are named; the rest are counted. **The run exits non-zero** when this happens, where a per-file register failure or a catalog outage used to exit 0 with ownerless chunks hidden from search. A script that gated on `rc=0` against a real catalog can now see a failure it never saw before. The remedy is to fix the registration failure (`nx doctor`, the service health) and re-run; nothing was written, so there is nothing for `nx catalog reconcile` to repair. The same files are recorded in the durable per-file failure record (`nx index failures`) under error class `IdentityLessFile` with the cause, so the going-forward count does not depend on rotating logs. Because `nx doctor` fails on any unacknowledged row of that record, every `IdentityLessFile` row is a file that was lost: `nx doctor` names it with its cause and says to fix the registration failure, re-run `nx index repo`, and clear the run's rows (`nx index failures --clear --run-id ...`). Files that registration refused on purpose (a worktree or temp-dir path) are NOT recorded there: they keep their own `skipped — not registered` summary line and do not fail the run, hold the `--since-head` base or turn `nx doctor` red. If the durable write itself fails the run prints `WARNING: N dropped file(s) could not be durably recorded` (the files are still named in the summary and the run still exits non-zero for the drop); `nx doctor` will not report them. A refused file does not count toward the extraction-skip ratio of the systemic-skip verdict, and the progress total shrinks by it. A file dropped by the oversize backstop (`oversize_no_catalog_document`) is counted as dropped and never as `skipped: index fresh`, holds the `--since-head` base like the others, and is listed and recorded the same way.

**Deferred-file exit code (nexus-z0o2p.14): a file whose write hit a transient error fails the run.** A file whose write to the engine hits a transient condition (an HTTP 429, 502, 503 or 504, the embed timeout, or a connection-level failure the client's own retries could not outlast) is deferred: nothing was indexed for it this run, and the run goes on with the rest. After the rest has finished, `nx index repo` prints `Warning: N/M file(s) deferred on a transient write error (nothing was indexed for them this run): <paths> [and K more]. Re-run 'nx index repo' to retry.` (the first ten paths are named) and EXITS NON-ZERO. Earlier a deferred file left one log line and `rc=0`, a clean-looking run that had not indexed the file. Re-run the command to retry; a deferred file is stale, so the next run picks it up. Two consequences to plan for. A file that always times out (an oversize file behind a gateway that cuts its requests short) makes every run exit non-zero until it succeeds or is excluded (`.nexus.yml` `server.ignorePatterns`). And `--since-head`'s base stays pinned at its previous commit while any file is deferred, so the next `--since-head` run re-walks the same delta instead of advancing. When a run has several failures, every warning line prints first and the command exits once, with the message of the first failure (manifest problems, quality gate, a MinerU stop, systemic skips, chunk flush, deferred files, taxonomy assignment, in that order). A MinerU stop prints its `Stopped:` line and the PDFs it did not attempt even when an earlier failure in that list wins the exit message.

**Blank chunks and upstream Voyage errors (engine 0.1.212 and later, nexus-emptychunk-engine).** A `write_many`, `append` or `append_many` request with a chunk of empty or blank text is refused with a typed 400 that names each such chunk by its position in the request's `chunks` array. An upstream Voyage 400, 413 or 422 on the catalog write routes and on `/v1/vectors` is answered 422 with Voyage's message, cut at 500 characters; any other upstream 4xx is answered 502, and a 5xx stays 500.

**Unextractable-file exit code (nexus-deyd5): a single skip stays clean, a systemic skip does not.** A file that raises `UnextractableContentError` during `nx index repo` is skipped and counted, but no longer fails the run by itself (`rc=0`) — nothing was ever written for that file, so skipping it alone costs no data; a `Note:` line on stderr names the count and points at the WARNING/ERROR log line(s) for the affected path(s). A PDF that registers but chunks to nothing is one of these skips (its document is marked failed and it raises `UnextractableContentError`), so it counts toward the systemic-skip floor below like any other. Separately, after the run's drain and post-processing have all already completed and committed, the AGGREGATE skip population across the whole run is checked against a systemic-skip floor: 100% of attempted files skipped, or at least 20 files attempted with 50% or more skipped. Crossing that floor raises a `ClickException` (non-zero exit) naming the skipped/attempted counts and percentage, even though the run itself finished and its successful work was already committed — nothing is discarded by this check, it only decides the exit code. The message suggests the most likely legitimate cause: scanned/image-only PDFs, since the default extractor does not run OCR (retry with `--extractor mineru` or set `pdf.extractor: mineru` in `.nexus.yml`).

**`pdf --dir` batch exit code (nexus-uqq9z):** `nx index pdf --dir` now EXITS NON-ZERO when one or more files land in the run's failures list — real per-file exceptions (extraction errors, pipeline conflicts, completion refusals) AND manifest-identity drops alike, i.e. any entry the printed `N failure(s):` list carries. Previously the batch always exited 0 regardless of how many files failed, the same "clean rc, damaged run" gap `nx index repo` / `nx dt index` closed above, just left open one layer down for the `--dir` batch path. Per-file isolation is UNCHANGED — every PDF in the directory is still attempted and the failures list still prints exactly as before, with one exception: a MinerU breaker trip (RDR-237) names the install or the machine, not the file, so it stops the run and lists the remaining PDFs as not attempted; only the batch's own exit code is new. The failure message is `N of M file(s) failed — see list above`. Single-file `nx index pdf PATH` (no `--dir`) already exited non-zero on its own failures (nexus-7f5qj) and is unaffected.

**Reserved labels and restore during `nx index repo` (RDR-229 P3.7; conexus 8.5.6 with engine 0.1.202).** If registering the repo's collection is refused with 409 `label_reserved` (a collection was renamed away from that label), the run stops with the refusal; renaming that collection back is the way out, since the repo's label is not yours to change. During the orphan-GC step, a collection whose quarantined chunks name an origin with no registry row (409 `restore_origin_unregistered`) is skipped for that pass with a `gc_restore_origin_unregistered` warning, and the run goes on to the next collection.

**`pdf` and `md` flags:**

| Flag | Description |
|------|-------------|
| `--corpus NAME` | Corpus name for the `docs__` collection, and the curator owner a `pdf` registers under (default: `default`). `nx index pdf` with only `--collection` naming a `knowledge__` collection (or a bare name) takes that collection's subject instead (`--collection knowledge__delos` registers under owner `delos`); a `docs__` or `code__` `--collection` leaves it `default`, and an explicit `--corpus` always wins. `nx index md` has no such rule: its default stays `default` |
| `--collection NAME` | T3 collection name, overriding `--corpus` when set. A bare name (`delos`) or a two-segment `knowledge__delos` names a knowledge subject, never `docs__delos`: a real run registers the subject by attributes and writes to the label the catalog holds for it, which is the existing collection's label when the subject already has one (whatever its shape), and for a new subject an engine-minted `c<id>` (RDR-229 P3.8; see [collections.md](collections.md) Rule 3). A `--dry-run` registers nothing and shows `knowledge__delos__<model>__v1`. Only a `docs__X`, `code__X` or `rdr__X` name renders as `<type>__X__<model>__v1`; a full four-segment name is used as given |
| `--sensitive` | Mark the document sensitive (RDR-243, [Sensitive documents](sensitivity.md)): kept from every model-bound surface; one-way, cleared only by `nx catalog sensitive --clear --reason`. Refuses before the register call unless the engine advertises `catalog_sensitivity_supported`. A `pdf` is never sent to any MinerU URL (loopback included; extraction runs as the local subprocess). Cannot be combined with `--enrich` |
| `--ack-external-embedder` | With `--sensitive`: accept an external embedder. Without it, local mode writes a sensitive document to the bge collection of the same subject (`<prefix>__<subject>__bge-base-en-v15-768__v1` for `knowledge__`, `docs__`, `rdr__` and `code__`), cloud mode refuses (every cloud collection embeds through Voyage; with the flag a one-line disclosure names the endpoint and Voyage), and a document already registered in a Voyage collection refuses rather than moves |
| `--source-uri URI` | Resolve catalog identity by URI (e.g. `x-devonthink-item://<UUID>`) INSTEAD of by file path (nexus-y8qtj). Use when re-indexing a document that was originally registered under an out-of-band identity — a plain path-based re-index misses it and forks a second catalog Document, leaving the original's chunks live and un-swept. **Fail-loud, no silent fallback:** a URI that resolves to no live document is an error (never registers a new document); a URI that resolves to a document in a *different* `--collection` than this run targets is also an error (a move, not a re-index — use `nx catalog update` to move it deliberately). `pdf --source-uri` is mutually exclusive with `--dir` |

At the end of an index run, if the freshly-indexed document shares more than
a quarter of its chunks with another *live* catalog document, a
`index_possible_document_fork` WARNING is logged and a summary line is
printed (`N possible document fork(s) detected`) — this is a heads-up, not a
refusal: legitimate near-duplicates (a preprint vs. its camera-ready
revision) can share a meaningful minority of chunks without being the same
catalog identity.

**`pdf`-only flags:**

| Flag | Description |
|------|-------------|
| `--dir DIR` | Index all PDFs in a directory (mutually exclusive with `PATH`) |
| `--enrich` | Query Semantic Scholar for bibliographic metadata (year, venue, authors, citations). Off by default. Use `nx enrich bib <collection>` for bulk backfill |
| `--extractor [mineru\|pymupdf]` | PDF extraction backend (default: `pdf.extractor` from `.nexus.yml`, else `mineru`). `auto` and `docling` are still accepted and run as `mineru`, with a one-line notice. `pymupdf` reads each page's own text layer and needs no PDF support (no layout, tables or math; an image-only page is `unextracted`). See [PDF Extraction Backends](#pdf-extraction-backends) below |
| `--dry-run` | Preview extraction and chunking only — nothing is embedded, stored, or written (no API keys needed). Prints a chunk preview. Also registers no catalog document (nexus-uxg4u) — a preview never mints a Document row a subsequent refusal would leave behind. A real (non-dry) run that fails after registering a brand-new document rolls that registration back automatically; re-indexing a pre-existing document is left exactly as the completion fence marked it |
| `--streaming [auto\|always\|never]` | Pipeline mode (default: `auto`). `auto` uses the streaming pipeline for all PDFs: pages and chunks are staged on the engine as they are produced, so a killed run (even a hard kill) is resumed by the next run without extracting the PDF again and without embedding anything twice (the rerun re-sends the document from its first chunk through a fresh write; the engine skips chunks it already holds), and a run that finished uploading and died before the completion stamp sends only the stamp; `never` forces the in-process path (extract and chunk the whole document first, then write it in batches with the same chunk-plus-owner write; a killed run restarts from the first chunk, extracts again, and re-embeds nothing) |
| `--allow-degraded-extraction` | Accept extracted text that fails the post-extraction quality gate (nexus-wi1uv, see [Post-Extraction Quality Gate](#post-extraction-quality-gate) below) instead of failing the run |

### PDF Extraction Backends

MinerU is the default and the only layout- and math-aware extractor. Every PDF goes straight to MinerU: there is no formula pre-screen and no second extractor to route to. If MinerU is not installed the run stops (see the exit codes below) rather than falling back to another extractor. `auto` and `docling` are still accepted for `pdf.extractor` and `--extractor`; both run as `mineru` and print a one-line notice once per process. Any other `pdf.extractor` value in a config file falls back to `mineru`. Every PDF now runs MinerU, about 4 to 10 s per page, and the first PDF on a box downloads about 1.2 GB of model weights. `nx index repo`, `nx collection reindex` and `nx dt index` run MinerU on every PDF they index; `--extractor pymupdf` (or `pdf.extractor: pymupdf`) is the fast, text-only choice.

MinerU reads the document in page batches. A page whose MinerU attempt fails is retried without formulas (rung 2), then read from its PDF text layer through PyMuPDF (rung 3), then recorded `unextracted` (rung 4). One bad page no longer aborts the document; see MinerU OOM resilience below for the details. Math-heavy PDFs get a `has_formulas: true` flag on their chunks (useful for filtering).

**Text only (`pymupdf`).** `--extractor pymupdf` (or `pdf.extractor: pymupdf`) reads each page's own text layer through PyMuPDF, a core dependency, so it installs, starts and probes nothing from the PDF stack. There is no layout, no table structure and no math. A page with no text layer (a scan) is recorded `unextracted`; a PDF with no text layer on any page fails. Nothing chooses it automatically. The run summary of `nx index pdf` and `nx dt index` names the extractor and lists the unextracted pages (`nx index repo` and `nx collection reindex` print no extraction summary); the catalog document records `extraction_method: pymupdf`. A `pymupdf` rerun over the pipeline buffer a tripped MinerU run kept does not resume over it: it wipes that buffer and extracts every page from the text layer, so the document is uniformly text-only and recorded `pymupdf` (a buffer an earlier `pymupdf` run left is resumed).

**What MinerU gives you:**
- LaTeX extraction for display and inline equations, plus layout and tables
- Large PDFs are split into page batches, each processed in an isolated
  subprocess to prevent OOM on formula-dense documents

**PDF support is the `pdf` extra, installed on demand** (nexus-2k66t.4.2). MinerU, torch, torchvision and pdftext are 62 to 65% of the download and 54 to 62% of the installed size (measured on 7.89.0, 2026-10-29), and search and store never import them, so a fresh install leaves them out. The first PDF index installs them: [`nx index pdf`](#nx-index), `nx dt index` of a PDF record, `nx index repo` when its walk finds a PDF, and `nx mineru start` check first, before any catalog or T3 write, and either install the stack or stop. An install builds a new generation with the `pdf` extra at the version already running (never an upgrade) through the generation builder's own arguments: CPU torch on Linux, the packaged overrides, the constraints shipped in the wheel. The command then re-runs inside that generation, so it needs no second invocation. The receipt records the extra, so every later `nx self install` keeps it. MinerU's model weights are a separate download, about 1.26 GB, fetched by the first PDF-indexing command (`nx index pdf`, `nx index repo` with a PDF, `nx dt index`, `nx mineru start`) as a visible step before any page is timed (nexus-7t3w1). The 20 files the English pipeline loads are pinned by size and sha256 and come from the immutable `mineru-pipeline-ed6b654c` release assets on Hellblazer/nexus, not Hugging Face, into `~/.cache/nexus/mineru/pipeline-ed6b654c` (`%USERPROFILE%\.cache\nexus\mineru\...` on Windows); every MinerU process nexus starts is pointed at that copy (`MINERU_MODEL_SOURCE=local`, a nexus-owned `mineru.json`, `HF_HUB_OFFLINE=1`; your own `mineru.json` is never written). Files already in your Hugging Face cache that match by sha256, at any revision, are linked or copied in with no download. `NX_MINERU_WEIGHTS_BASE_URL` points the download at a mirror that holds the release assets, for a machine where GitHub is blocked. Offline with no usable copy and no Hugging Face cache, the command exits 75 with the retry advice (run again to resume, set a mirror, or use your own models with `MINERU_MODEL_SOURCE=local`); a background run under `NX_PDF_STACK=refuse` (the post-commit hook) never downloads, and holds the PDFs it cannot parse. `MINERU_FORMULA_CH_SUPPORT` keeps the older Hugging Face fetch, since that formula model is not among the hosted files.

A PDF index never degrades quietly (nexus-2fyb: an opt-in extra once produced silent formula loss). When the stack is missing and cannot be installed, the command exits before writing anything:

| Exit | Meaning |
|---|---|
| 69 | The stack is absent or broken and the install was refused: `NX_PDF_STACK=refuse` (or `pdf_stack.auto_install: false`), an install the auto path does not rebuild (a checkout, a directory-source generation, a legacy `uv tool` tree), or Windows without the Visual C++ redistributable. The message names the command to run. |
| 75 | The fetch failed on the network or TLS. Retry, or run `nx self install --extras pdf` ahead of time. |
| 70 | The installer failed for another reason, or the stack is still absent after a reported success. The message carries the tail of uv's output. |

`NX_PDF_STACK=install` (the default, on a terminal and off one) installs; `NX_PDF_STACK=refuse` never starts a download. The post-commit hook's background run exports `refuse`: `nx index repo` then indexes code and prose, does NOT register or index the PDFs, logs an ERROR line naming each, and exits 69; `nx doctor`'s "PDF support" row counts them. Hooks written before this change are rewritten by `nx upgrade`. `nx doctor` shows "PDF support" as informational (not red) when the stack is absent, and `nx doctor --check-mineru` reports N/A.

**An existing install keeps the stack.** The first upgrade after the split carries `pdf` forward unconditionally: a receipt written before the split (`installer_schema` below 2) is treated as having it, `nx upgrade` builds the generation that adds it, and a legacy `uv tool` tree converging onto generations gets it too. Only a fresh install goes without. A failed carry-forward (offline) leaves the install working and is retried by the next `nx upgrade`; the automatic run waits six hours between attempts. If MinerU is missing at runtime on an install that has the stack, the install is corrupt: reinstall with [`nx self install`](#nx-self-install) (from a dev checkout, `scripts/reinstall-tool.sh`; `NX_REINSTALL_EXTRAS=pdf` adds the extra to a checkout-built install).

**Setting a default backend (sticky config):**

```bash
nx config set pdf.extractor=mineru    # global, applies to all repos
```

Or add to `.nexus.yml` (per-repo) or `~/.config/nexus/config.yml` (global) directly:

```yaml
pdf:
  extractor: mineru   # mineru | pymupdf (auto and docling are accepted and run as mineru)
  mineru_page_batch: 1          # pages per MinerU subprocess (memory isolation)
  mineru_page_timeout_s: 180    # per-page wall-clock budget (× pages-in-range); × mineru_page_batch must be at most 240
  mineru_memory_ceiling_mb: 0   # 0 = disabled; Linux-only RLIMIT_AS cap (see below)
  ladder_breaker: 3             # consecutive pages failing both MinerU rungs with one cause that stop a document; 0 = off
```

The `--extractor` flag overrides the config when passed explicitly.

**Which commands read `pdf.extractor`.** `nx index pdf` (flag first, then the setting), `nx index repo` and `nx collection reindex` (the setting only; they have no flag). A repo configured `pymupdf` indexes every new or changed PDF from its text layer alone, and the default sends every one to MinerU. Already-indexed, unchanged PDFs are not re-extracted either way. `nx dt index` and `nx dt capture` do the same as `nx index pdf` (flag first, then the setting), so a host configured `pymupdf` neither runs MinerU nor asks for the PDF stack there.

**Time limit of one MinerU attempt (RDR-237).** `mineru_page_timeout_s` times
`mineru_page_batch` is the longest one attempt runs without a progress write, and a
streaming run's pipeline row is taken over after 300 s of silence. A MinerU run
refuses to start when the product is above 240 s, naming both settings (the commands
exit 1); the defaults (180 × 1) pass, and a batch of 4 pages needs 60 s or less per
page. A setting that holds no integer (`soon`, `true`, `2.5`) is named the same way and
exits 1 without a traceback. `nx config set` warns when a change would cross the limit.
A server request that times out sends its page to the next rung on the subprocess path
(a batch that times out bisects on the subprocess path too, never on the server); the server is
restarted after the first such timeout on a one-slot server (macOS) or after two
consecutive pages on a server with more slots, and only a server nexus started itself.

**MinerU OOM resilience (RDR-148, RDR-237).** Formula-dense pages can OOM-kill
MinerU's formula model. The recovery ladder: a failed multi-page batch bisects
toward single pages; a single page that still fails (a timeout, an OOM, a worker
error, a dropped server connection) is retried without formulas
(`formula_enable=false`, recorded `mineru-no-formula`), then read from the PDF's
own text layer (`pymupdf-text`), then recorded `unextracted`; the document
finishes and `extraction_method` reads `mineru+degraded`, with the pages by rung
in `extraction_pages`. When `pdf.ladder_breaker` consecutive pages (default 3) fail both MinerU attempts with
the same cause (a timeout, or the same worker exit and stderr line) the install or
the machine is failing, not the PDF: the document stops, naming the cause. The
pages before that window stay in the kept buffer, so a rerun does not write them
again, but MinerU runs over every earlier page again (the buffer only spares the
writes), so repair the install first. A breaker trip, and the machine-resource error
(POSIX semaphores exhausted), name the machine and not the file, so each stops the
MinerU work of the run and nothing else. `nx index pdf --dir` ends the whole run: the
remaining PDFs are listed as not attempted, since each would trip the same check after
its own timeouts. `nx dt index` skips the remaining PDF records and lists them under
`Not attempted:` (markdown and web records keep running), and `nx index repo` stops its
PDF loop and lists the PDFs not reached (code, prose and RDR files keep running and
the `--since-head` base is held back); both exit non-zero. On **Linux** you can additionally set
`mineru_memory_ceiling_mb` to cap the worker's address space (RLIMIT_AS) so a
runaway page fails fast and catchably instead of thrashing; macOS does not honour
RLIMIT_AS (the knob logs a warning and is ignored there). Note RLIMIT_AS caps
**virtual** address space, not physical RAM; PyTorch/MinerU mmap weights
aggressively, so set it generously (several GB).

**Forcing a specific backend (one-off):**

```bash
nx index pdf paper.pdf --extractor mineru    # MinerU (the default; stops if the PDF stack is not installed)
nx index pdf paper.pdf --extractor pymupdf   # Page text layer only (no layout, tables or math)
```

#### Post-extraction quality gate

An extractor can complete "successfully" on some pages while producing
**space-stripped, unsearchable text**: words run together (`istheasetofthe`), with heavy raw-LaTeX noise.
Nothing about the run looked wrong — it reported success, the chunks were
indexed and embedded — the document just could not be found by search
(nexus-wi1uv).

Every extraction (MinerU and the PyMuPDF text layer alike) now
passes through one post-extraction sanity gate before chunking: three cheap
signals — whitespace ratio, mean token length, and the fraction of
abnormally long tokens — computed on the raw extracted text and compared
against thresholds calibrated against real extracted text (clean prose,
legitimately dense math/formula notation, and code-identifier-dense prose,
so the gate does not reject real papers for being equation- or
algorithm-heavy). A document whose signals cross the thresholds **fails the
run** naming the failing signal(s), the measured value, and the remedy:

```
PDF paper.pdf failed the post-extraction quality gate (extraction_method=mineru):
whitespace_ratio=0.0114 < floor 0.05. This is the space-stripped-garbage failure
mode (nexus-wi1uv) — the extracted text is likely unsearchable if indexed.
Remedy: if this document is legitimately dense/unusual and you have reviewed
the extracted text, rerun with `--allow-degraded-extraction` to index it anyway;
otherwise fix the PDF (re-export it, or OCR a scan) and index it again.
```

When the extractor was `pymupdf`, the remedy instead says to rerun with
`--allow-degraded-extraction` if the extracted text is acceptable, and that
`--extractor mineru` reads the page images and needs the PDF stack.

**Blast radius of a failure differs by command.** `nx index pdf` (single
file or `--dir`) fails just that invocation/file — `--dir` continues the
rest of the batch and exits non-zero listing every failure, except after a
MinerU breaker trip or machine-resource error (RDR-237), which stops the batch and lists the PDFs it did
not attempt. `nx dt index`
contains a gate failure to the offending record (per-record batch
isolation, same as any other recoverable indexing error) and continues the
rest of the run. `nx index repo` contains it to the offending PDF too —
the rest of the repo (code, prose, other PDFs, RDR docs) still indexes —
but a non-zero count of gated PDFs still fails the overall `nx index repo`
run's exit code (after post-processing completes), naming the count and
the per-file remedy below.

**Non-spaced scripts (CJK).** `str.split()` cannot segment Han, Hiragana,
Katakana, or Hangul text — a real Chinese/Japanese/Korean document has no
inter-word ASCII spaces and would otherwise look identical to the
space-stripped-garbage signature on every signal. The gate detects
non-spaced-script-dominant text and **skips** evaluation for it (logged at
INFO as `extraction_quality_gate_skipped`) rather than force-fitting a
threshold that cannot discriminate for that input — a mixed document
(e.g. English section headers in an otherwise-CJK paper) is unaffected as
long as CJK characters are not the dominant script.

Pass `--allow-degraded-extraction` only after reviewing the extraction (or
for a document you've confirmed genuinely trips the heuristic) — the run
logs a WARNING so the override is visible immediately, AND every chunk of
the document is stamped `quality_gate_overridden: true` in its persisted
metadata, so a later shakedown/audit has a durable handle on which
documents were accepted with known-degraded text. The document's own record is its
catalog `meta` (nexus-6pfgb.6: an explicit `false` on a clean index, `true` on an
override), and the audit filters the documents themselves:

```bash
nx catalog list --meta quality_gate_overridden=true
```

The older form, `nx search "" --corpus docs --where quality_gate_overridden=true --files`,
reads the CHUNK ROWS, and a row two documents share holds the last writer's value:
a clean re-index of document B erased the marker from rows document A still owns,
so A dropped out of the audit. Use it only for documents that share no chunk, until
the engine answers `where=` per owning document (nexus-6pfgb.24).

**Querying by extractor identity (`extraction_method`, nexus-1oguj).** Every
PDF chunk's metadata carries which backend actually produced its text:
`mineru` | `pymupdf`, or the honest mixed aggregate
`mineru+degraded` when a page settled below the first MinerU attempt (RDR-237;
the pages by rung are the catalog document's `meta.extraction_pages`, a map from rung
to 1-based pages that the PDF hook writes on every extraction, `{}` when clean, so a
clean re-extract clears an old map). `nx store get` and the MCP `store_get` print them
as a `Degraded:   mineru-no-formula 3,7; pymupdf-text 12` line after `Extractor:`
(one line per document, labelled with its title, when several documents hold the
chunk; `nx store get --json` adds a `degraded_pages` list, only when some document has
any), and `nx index pdf` and `nx dt index` list the degraded pages per document after
their summary. A run that cannot write the record (no reachable catalog, a refused
ephemeral path, a catalog error) logs `catalog_pdf_extraction_not_recorded` naming the
document. `nx index repo` records the map on the document it registered (right after
extraction, before the upload), so a clean re-extract through it clears an old map too,
and logs the same warning when it cannot. After a kept-buffer resume the record covers the
pages already in the buffer. Limit: a buffered page written by an earlier build names no
rung, so its rung cannot be known; such a resume logs `resume_provenance_unknown` (the
document and the count of buffered pages with no rung) and keeps the method at
`mineru+degraded` rather than claim a clean `mineru`, and the map lists only the pages
whose rung is known.
Documents indexed before RDR-237 keep the values they were written with:
`docling`, `pymupdf_normalized`, and `mineru+docling-degraded` (a page degraded to
Docling by an earlier release). They stay readable and
queryable. This is what makes an extractor
regression scopeable after the fact (e.g. "which documents did MinerU
extract, so I can re-index just those").

```bash
nx catalog list --meta extraction_method=mineru
```

Each document's catalog `meta` carries its own `extraction_method`,
`quality_gate_overridden` and `extraction_source` (`file`, or `dt_content` /
`dt_ocr` / `dt_transcribe` for DEVONthink text; an absent source means `file`), and
`nx catalog list --meta KEY=VALUE` (repeatable, ANDed) filters the documents on them: it
asks the engine's metadata route a page at a time (the engine release that carries the by-meta route), and
an engine without the route is an error naming it, never a scan of the catalog.
`nx store get` prints them from the same place: an `Extractor:` line, a `Gate:` line for
a document that overrode the quality gate and a `Source:` line for text that did not come
from a file, one set per owning document when a chunk is shared. The chunk row's copy is
the last writer's and is no longer read (nexus-6pfgb.16). The `nx search --where
extraction_method=mineru --files` form still filters the rows; it can name a document by
another document's extraction when they share a chunk.

- **Scoping "any mineru-touched document" is two queries today, not one.**
  `--meta` equality, like `--where`, has no single-key OR/`$in` yet (repeating the
  same key with different values is a caller error for `--where` and matches nothing
  for `--meta`, since no document equals both) — `mineru`, `mineru+degraded` and, on
  documents indexed before RDR-237, `mineru+docling-degraded` are distinct exact
  values. Run one query per value and union the results:
  `--meta extraction_method=mineru` and `--meta extraction_method=mineru+degraded`
  separately. Single-key `$in` support for `--where` is tracked as nexus-4gzc8.
- **Absence of the key is not evidence of "not mineru."** A document indexed before
  nexus-6pfgb.6 has no `extraction_method` in its `meta`, so `--meta extraction_method=mineru`
  does not list it and neither does any other value; treat a missing key as *unknown*,
  never as a negative result (`quality_gate_overridden=false` likewise finds only the
  documents that recorded an explicit `false`). `nx catalog backfill-meta` (nexus-6pfgb.10)
  fills the keys from the rows of a document that is the sole owner of its chunks;
  a document whose chunks are all shared needs a forced re-index to record its own
  (nexus-0qc4b).

### nx index failures

```
nx index failures [--run-id ID] [--days N] [--limit N]
nx index failures --clear [--run-id ID] [--older-than-days N] [--dry-run]
nx index failures --acknowledge (--file PATH | --error-class CLASS) [--reason TEXT]
nx index failures --acks
nx index failures --unacknowledge (--file PATH | --error-class CLASS)
```

Lists, clears, acknowledges, unacknowledges, or lists acknowledgments of durable per-file index-failure records (nexus-nukn3, Sam's design: "when a file fails, ENQUEUE the failure and move on"). A `repo` run that skips a file it cannot extract (`nexus.errors.UnextractableContentError`) now writes a durable row — file path, error class, reason, run id — to `nexus.index_failures` (engine-side PG table, event-log shape, mirrors `hook_failures`) instead of only a log line and an in-memory counter that die with the process. The error class is the raised type's own name: `UnextractableContentError` for a file with nothing to extract, `AllPagesUnextractedError` for a PDF on which MinerU failed on every page (nexus-q6nw0), so a class-wide `--acknowledge --error-class UnextractableContentError` does not hide a MinerU failure. `nx index repo`'s systemic-skip floor (nexus-deyd5) reads this same durable count rather than the in-memory list — see the note on `--acknowledge` below for why that floor deliberately does NOT honor acknowledgments.

`--clear`, `--acknowledge`, `--unacknowledge`, and `--acks` are pairwise mutually exclusive. `--dry-run` only means anything paired with `--clear`; used with any other mode (or alone) it is a usage error rather than a silent no-op.

| Flag | Description |
|------|-------------|
| `--run-id ID` | Only show (or, with `--clear`, only clear) failures from this run (default: every run) |
| `--days N` | Only show failures within the last N days (default: `0`, unbounded). Ignored with `--clear`/`--acknowledge`/`--unacknowledge`/`--acks` |
| `--limit N` | Max rows to print (default: `100`). The printed count is always the exact total, independent of this cap. Ignored with `--clear`/`--acknowledge`/`--unacknowledge`/`--acks` |
| `--clear` | Delete rows instead of listing them, scoped by `--run-id` and/or `--older-than-days` (at least one is required — an unscoped `--clear` is refused) |
| `--older-than-days N` | With `--clear`: also delete rows older than N days (>= 1; omit for no age bound). Combine with `--run-id`, or use alone to age-sweep every run |
| `--dry-run` | With `--clear`: preview the count that would be deleted, using the identical predicate, without deleting anything |
| `--acknowledge` | Durably adjudicate a recurring failure instead of listing or clearing. Requires `--file` and/or `--error-class` |
| `--unacknowledge` | Revoke a durable acknowledgment instead of creating one. Requires `--file` and/or `--error-class`, mirroring how it was created — a class-wide acknowledgment (created with `--error-class` alone) is revoked the same way |
| `--acks` | List durable acknowledgments instead of failures (scope, error class, reason, created-at) |
| `--file PATH` | With `--acknowledge`/`--unacknowledge`: the file (file-scoped — only that exact file + error-class pair is covered/revoked). Omit `--error-class` to auto-resolve: `--acknowledge` resolves from the file's most recently recorded failure; `--unacknowledge` resolves from the file's existing acknowledgment (refused as ambiguous if the file has acknowledgments under more than one error class — pass `--error-class` explicitly) |
| `--error-class CLASS` | With `--acknowledge`/`--unacknowledge`: the error class. Alone (no `--file`), targets the error-class-scoped acknowledgment covering ANY file with this error class — a corpus-wide exemption for a known systemic issue |
| `--reason TEXT` | With `--acknowledge`: optional free-text note, shown against the acknowledged row(s) in the list view |

```bash
nx index failures                              # every recorded failure
nx index failures --run-id abc123               # one run only
nx index failures --days 7                      # last week
nx index failures --clear --run-id abc123        # retire one run
nx index failures --clear --older-than-days 90   # age-sweep
nx index failures --clear --older-than-days 90 --dry-run  # preview first
nx index failures --acknowledge --file broken.pdf --reason "known encrypted PDF"
nx index failures --acknowledge --error-class UnextractableContentError
nx index failures --acks                         # list active acknowledgments
nx index failures --unacknowledge --file broken.pdf
nx index failures --unacknowledge --error-class UnextractableContentError
```

`--clear` is a ONE-TIME delete: the next index run that hits the same file mints a fresh row (and a fresh run id), so a permanently unextractable file re-indexed on a cadence undoes a bare `--clear` every time. `--acknowledge` is the durable fix — it writes a permanent `kind='acknowledgment'` marker into the same table that the read path (and the doctor gate) treats as "known", so a recurring failure for an acknowledged file no longer gates while a genuinely new file, or a new error class for that same file, still does. `--unacknowledge` revokes that marker (an exact-match delete mirroring the scope it was created with — never a fuzzy match); `--acks` lists every active one, since a write-only acknowledgment that can never be listed or revoked cannot be audited. Acknowledged rows are marked `[ACKNOWLEDGED]` in the list view. An unreachable service, or a call against an engine that predates the corresponding nexus-nukn3 route, raises a clean `ClickException` naming the condition rather than a raw traceback.

`--acknowledge` is deliberately NOT read by `nx index repo`'s systemic-skip floor (nexus-deyd5): acknowledging a failure records that an operator has adjudicated it, not that the file actually indexed, so the floor keeps counting every failed file regardless of acknowledgment state.

Pairs with `nx doctor --check-index-failures` for a pass/fail signal on the backlog; this verb answers *which* files. The doctor check's own footnote also names the count of active acknowledgments when any exist, pointing at `nx index failures --acks`.

---

## nx dt

DEVONthink integration verbs (macOS only). Wraps DT so selections, smart
groups, tags, and groups flow into Nexus indexing without manual
UUID/path copying, and Nexus search results round-trip back to DT via
`nx dt open` (or to the record's file via `nx dt path`). Design rationale and acceptance criteria live in
[RDR-099](rdr/rdr-099-devonthink-integration.md); the smart-rule recipe
is in [`devonthink-smart-rules.md`](integrations/devonthink-smart-rules.md).

The substrate (`x-devonthink-item://` URI scheme,
`meta.devonthink_uri` reverse-lookup) shipped in 4.17.0; `nx dt` is
the operator-facing surface.

### nx dt index

Index DT records into Nexus. Exactly one selector flag must be supplied:
`--selection`, `--tag`, `--group`, `--smart-group`, or one or more
`--uuid`. Per-record dispatch routes `.pdf` paths to `nx index pdf` and
`.md` paths to `nx index md`; other extensions are skipped with a WARN.

```bash
# Whatever is currently selected in DT's UI.
nx dt index --selection

# Every record carrying a tag, across all open libraries.
nx dt index --tag research

# Same, scoped to one library.
nx dt index --tag research --database NexusTest

# Recursive walk under a group path.
nx dt index --group "/AI/2025"

# Execute a smart group's saved query (honouring its search-group scope
# and exclude-subgroups flag).
nx dt index --smart-group "Recent PDFs"

# One or more known UUIDs.
nx dt index --uuid 8EDC855D-213F-40AD-A9CF-9543CC76476B
nx dt index --uuid UUID-A --uuid UUID-B --uuid UUID-C

# See what would be indexed without writing.
nx dt index --selection --dry-run

# Force re-indexing even if the record's content is unchanged (metadata-
# only refresh for a byte-identical chunk -- add --re-embed to also pay
# for a fresh Voyage embed).
nx dt index --uuid 8EDC855D-213F-40AD-A9CF-9543CC76476B --force
nx dt index --uuid 8EDC855D-213F-40AD-A9CF-9543CC76476B --force --re-embed
```

| Flag | Description |
| --- | --- |
| `--selection` | Index records currently selected in DT's UI |
| `--tag <name>` | Index every record carrying this tag |
| `--group <path>` | Index every record under this group path (recursive) |
| `--smart-group <name>` | Run the smart group's saved query and index its results |
| `--uuid <UUID>` | Index a single record; repeat for batch ingest |
| `--database <name>` | Limit selectors to one DT library (default: every open library) |
| `--collection <name>` | T3 collection override. Wins over the extension-based default (e.g. `--collection knowledge__delos`) |
| `--corpus <name>` | Corpus name used to derive the default collection (default: `dt`). PDFs route to `knowledge__<corpus>-papers` (paper-shaped, aspect-eligible); markdown notes route to `docs__<corpus>` |
| `--dry-run` | Print records that would be indexed; make no T3 writes |
| `--extractor [mineru\|pymupdf]` | PDF extraction backend for file-backed records (default `mineru`; `auto` and `docling` are still accepted and run as `mineru`; `nx dt index` and `nx dt capture` use the flag when passed, else `pdf.extractor`). `pymupdf` reads each page's own text layer and needs no PDF support; a page with no text layer is left out, so page coverage fails unless `--allow-page-gap`. `mineru` is formula-aware; a page whose MinerU attempt fails is retried without formulas, then read from its text layer, so the record still completes |
| `--force` | Force re-indexing every record, bypassing the staleness check (re-chunks and re-sends every chunk in place) — same decoupled semantics as `nx index pdf --force` (nexus-8143o): does NOT by itself force a Voyage re-embed. Forwarded to `index_pdf`/`index_markdown`'s own `force` kwarg for both file-backed records and, with `--dt-content`, non-file-backed ones; catalog identity and tumbler are preserved (nexus-gup3b). Without it, an unchanged record prints `skipped: index fresh (use --force)` |
| `--re-embed` | Requires `--force`. Also forces a Voyage re-embed of every chunk, even one whose text is unchanged (the pre-nexus-8143o `--force` behaviour). Forwarded to `index_pdf`/`index_markdown`'s own `force_re_embed` kwarg, same split as `nx index pdf`/`md`/`rdr`/`repo` |
| `--allow-page-gap` | Accept a PDF whose extracted pages do not cover DEVONthink's `pageCount` (nexus-i0cwh). By default a gap is a per-record failure listed under `Failures:` with the missing page numbers, and the run exits non-zero; either way the gap is recorded on the catalog row as `meta.page_gap` (cleared on the next full-coverage run) |
| `--link-semantic` | After a record indexes, create `relates` edges to its DT similarity + explicit-link neighbours already indexed in nexus (RDR-139 Layer B). DT unavailable → zero edges. Opt-in |
| `--writeback` | After a record indexes, stamp the nexus identity back onto the DT record (RDR-139 Layer F): `nx-indexed` / `nx-tumbler:<t>` tags + a tumbler backlink annotation. nexus-owned namespace only; never edits user content. Opt-in |
| `--enrich` | After indexing, run a DT-CrossRef bibliographic gap-fill over each touched collection (RDR-139 Layer C): the `auto` primary backend, then DT's CrossRef resolver fills only still-empty `bib_*` fields (lowest precedence, never overwrites S2/OpenAlex). Opt-in |
| `--dt-content` | Index non-file-backed records (web archives, bookmarks, formatted notes) from DT's AI-extracted text instead of skipping them (RDR-139 Layer D). Web-archive boilerplate (navigation chrome, cookie banners, footers) is stripped before chunking (nexus-mok9x). Every such chunk is stamped `extraction_source=dt_content`; file-backed records still index from their file. DT unavailable → records skipped as before. Opt-in |
| `--highlights` | After a record indexes, ingest its DT highlights + mentions as a markdown note attached to the record's tumbler in the `document_highlights` T2 table (RDR-139 Layer E). Read back with `nx dt highlights`. Opt-in |

**Page coverage and DEVONthink metadata (nexus-i0cwh).** On every fresh PDF index the verb reads the record's properties over the DEVONthink MCP (`get_record_properties`) and compares the pages the extractor produced text for (`pages_with_text`, every backend's per-page callback; never the pages chunks happen to start on) with DEVONthink's `pageCount`. A gap prints `page coverage: N of M pages produced text; missing pages …`, counts as `page-coverage failed` in the summary, and exits non-zero unless `--allow-page-gap` (then `page gap allowed`). When the MCP is unreachable, or the extraction was resumed from a pipeline buffer written before this check existed, the record counts as `page coverage unverified` with the reason printed: unverified is never covered. The same read stamps `meta.devonthink_url` and `meta.devonthink_page_count` onto the catalog row beside the `x-devonthink-item://` identity. It stamps no year: DEVONthink's `creationDate` is the file's or the import's date, not the publication's (nexus-55clh). `/conexus:devonthink-index <uuid|/group path|smart group>` is the plugin command over this verb.

**Records excluded from AI in DEVONthink (RDR-243 Q7, nexus-rfvyy.8.5).** A record the operator excluded from AI in DEVONthink, on the record or on its whole database (the AppleScript property `exclude from chat`; the database flag takes priority), is imported as sensitive, as if `--sensitive` were given for that record alone, and takes the same rules: the engine-capability refusal, the cloud rule, the bge routing for a Voyage collection, and `--ack-external-embedder` (which on its own is accepted when a selected record is excluded, and is a usage error otherwise). When the rule refuses an excluded record (cloud mode without the acknowledgement, or an engine that cannot hold the flag), that record is listed as failed with nothing written for it and the rest of the batch goes on; the run exits non-zero. `--enrich` is not refused for the run: the enrichment pass skips a sensitive catalog row. `--dry-run` marks each such record. A record also inherits the exclusion from any ancestor group that has it set (the record's `parents` are walked up to the root). The group inheritance and the ancestor walk are implemented but not yet verified against a live DEVONthink 4: DEVONthink 4.4.2 hung on every database query on 2026-11-07, so only the AppleScript text and the fail-closed paths are tested. If the walk reads a property wrongly, the result is over-exclusion (a record with a parent reads as unreadable and imports as sensitive), never a leak. A property DEVONthink cannot read fails closed on DEVONthink 4 or later (a read failure, including an unreadable ancestor group): the record is treated as excluded and a `dt_exclusion_unreadable_fail_closed` warning names it; the same holds when the DEVONthink version itself cannot be read. Before DEVONthink 4 there is no such property, so the record reads as not excluded, with a `dt_exclusion_unreadable` warning. A PDF the run marked excluded skips the page-coverage check (DEVONthink's MCP refuses an excluded record's UUID) with one `page coverage not checked` line. The flag is read, never written: nothing is written to DEVONthink. Clearing the exclusion in DEVONthink later does not unmark the nexus document (a flag is never lowered by an import); use `nx catalog sensitive --clear --reason`.

**RDR-139 layered ingest.** The opt-in flags above compose: a single
`nx dt index --selection --link-semantic --writeback --enrich --highlights`
indexes the selection, links it into the graph, gap-fills bibliographic
metadata, stamps the nexus identity back onto each DT record, and ingests its
highlights. Each flag degrades cleanly when DEVONthink is absent (zero edges /
no write-back / primary-backend-only enrich / no highlight ingest); the index
itself always succeeds. See [`docs/rdr/rdr-139-devonthink-mcp-semantic-linking-sync.md`](rdr/rdr-139-devonthink-mcp-semantic-linking-sync.md).

**Default routing by extension** (nexus-cvaw): `nx dt index --uuid X` without `--collection` picks the home based on file type. PDFs land in `knowledge__<corpus>-papers`, where `nx enrich aspects` routes each document by shape (nexus-kmbys): paper-shaped documents get `scholarly-paper-v1`, other prose gets `general-prose-v1` — a `knowledge__*` collection is never paper-only. Markdown notes land in `docs__<corpus>`, which gets no aspect extraction unless the collection is opted in through `aspects.docs_collections` (nexus-kk4ut; see [Configuration](configuration.md#aspects)), in which case its prose files get `general-prose-v1`. Pre-nexus-cvaw both extensions defaulted to `docs__default`, which stranded paper PDFs.

Multi-database default is the right behaviour for tags shared across
libraries (a `nexus-test` tag in both `Inbox` and a project library
returns records from both). Use `--database` when scope matters.

Smart groups honour their author-defined `search group` and
`exclude subgroups` properties. A smart group with `search group =
missing value` falls through to whole-library search.

Exit codes:

- `0`: indexed (or dry-ran) successfully, including the no-records case.
- `1`: DT not running, malformed selectors, or non-darwin platform.
- `1`, after the whole batch has run: one or more records failed with an unexpected error or with `RuntimeError` or `ImportError` (nexus-gjxkb). Each is listed under `Failures:`, the other records are indexed, and the next run retries the failed ones; the `dt_index_unexpected_error` log event carries the traceback. A record withheld under Claude Code writes no log event: repeat the same command in a terminal with the same flags, replacing its selector with `--uuid <UUID>` to narrow it.
- `2`: Click usage error (missing or mutually-exclusive flags).

### nx dt capture

Capture a URL, DOI, or file into DEVONthink and index it end to end, in one
verb (RDR-139 Layer G). Provide exactly one source: a URL argument, `--doi`,
or `--file`. The captured record is then indexed (and optionally linked,
written-back, highlight-ingested, enriched).

This is the one DT-bound verb: unlike `nx dt index` (which degrades silently
when DEVONthink is absent), `nx dt capture` reports DT-required and exits
non-zero, because capture is impossible without DEVONthink.

```bash
# Capture a web page (default: web archive) and index it.
nx dt capture https://example.com/article

# Capture as a PDF and run the full incorporation chain.
nx dt capture https://example.com/paper --type pdf --link-semantic --writeback

# Download a DOI's open-access PDF (Unpaywall) and index it.
nx dt capture --doi 10.1038/nature12373 --contact-email you@example.com

# Import a loose file from disk.
nx dt capture --file ~/Downloads/notes.pdf
```

| Flag | Description |
| --- | --- |
| `<URL>` | Capture a web page via `capture_web_page` |
| `--doi <doi>` | Capture by DOI: download the open-access PDF (Unpaywall) |
| `--file <path>` | Import a loose file from this POSIX path |
| `--type [html\|webarchive\|markdown\|pdf]` | Web-capture format (default `webarchive`). `pdf` and `markdown` index from the on-disk file DT creates; `html` and `webarchive` are non-file-backed |
| `--contact-email <addr>` | Caller email for Unpaywall PDF discovery on `--doi` (else `$OPENALEX_MAILTO`) |
| `--collection` / `--corpus` | Index-step collection / corpus (as `nx dt index`) |
| `--link-semantic` / `--writeback` / `--highlights` / `--enrich` / `--extractor` | Forwarded to the index step |
| `--sensitive` | Mark the captured document sensitive (RDR-243); see `nx index md`. Refused before DEVONthink is touched when the engine cannot hold the flag; cannot be combined with `--enrich` |
| `--ack-external-embedder` | With `--sensitive`: accept Voyage. In cloud mode this is required and a one-line disclosure of the managed tenant and Voyage is printed before the capture; in local mode a Voyage target takes the bge sibling without it |

Exit codes:

- `0`: captured and indexed (or the index step surfaced a per-record failure with exit 0).
- non-zero: DEVONthink not running (DT-required), no capture source / more than one, or capture produced no record.

### nx dt highlights

Show the DEVONthink highlights + mentions ingested for a record (RDR-139
Layer E). Accepts a tumbler or a DT UUID. This is a pure T2 read of the
`document_highlights` table populated by `nx dt index --highlights`;
DEVONthink need not be running.

```bash
nx dt highlights 1.14.4
nx dt highlights 886082AB-87B6-4AE6-AAF6-2E80891014B6
```

### nx dt open

Open a record in DEVONthink by tumbler or UUID. UUIDs become
`x-devonthink-item://<UUID>` directly; tumblers are resolved via the
catalog, preferring `meta.devonthink_uri` and falling back to
`source_uri` when the entry was registered with a DT identity.

```bash
# UUID form: no catalog hit, no osascript spawn.
nx dt open 8EDC855D-213F-40AD-A9CF-9543CC76476B

# Tumbler form: catalog lookup yields the DT URI.
nx dt open 1.2.3
```

Exit codes:

- `0`: `open <uri>` invoked successfully.
- `1`: tumbler not found, no DT URI on the entry, malformed argument,
  or non-darwin platform.

### nx dt path

Print the absolute path of a record's file, by tumbler, UUID or
`x-devonthink-item://` URL (a `?page=` query is ignored). One line on
stdout and nothing else; errors go to stderr. A tumbler whose entry has no
DEVONthink URI but whose PDF lies inside a database is looked up by that path. The path is DEVONthink's own
`path` property, and it lies inside the database package: read it, never write,
move or rename anything there. To look at pages of an indexed PDF, open that
path with a reader that takes a page range. On macOS, `search`, `query` and the
document-level scoped search tools name the command with the tumbler on a PDF
kept in DEVONthink.

```bash
nx dt path 1.2.3
nx dt path 8EDC855D-213F-40AD-A9CF-9543CC76476B
```

The command does not launch DEVONthink. When Claude Code starts the command, it
refuses a record that DEVONthink excludes from AI, and a document the catalog
marks sensitive (or whose flag it cannot read), because the path leads to the
content. A refusal is final. When a flag could not be checked, the message says
so and asks you to retry later. In a terminal the path prints.

`nx dt index` follows the same rule when Claude Code starts it. While it
processes a record that is excluded or sensitive (or whose flag it cannot read),
it turns logging off and points its standard output and error, the Python streams
and file descriptors 1 and 2, at the null device. It then reports that record by
its UUID, as `indexed`, `skipped`, `failed`, `not attempted` or an exception
class. Beside that it says only what names no file: an external-embedder refusal
with its `--ack-external-embedder` remedy, page-gap numbers and
`--allow-page-gap`, the kind and exit status of a MinerU stop with its remedy
(never the worker's stderr line), a failed catalog stamp, page coverage not
checked, and the collection that sensitive routing chose. The record's other
lines are not repeated, the stripped-text warning and the `--force` hint among
them. The run-end summary of degraded or unextracted page numbers lists such a
record too, by UUID. In a run with such a record, the details of catalog write warnings and of
`--enrich` are not shown, and `--dry-run` prints no path for it. Where a closing
message would name a log event that such a record did not write, it says to
repeat the command in a terminal.

Not covered: a process that was already running before the record (a MinerU
server), a write to the terminal by any other way than those two descriptors, and
text that native code buffers itself and writes out later. A library first loaded
while such a record is processed stays silent for the rest of the run.

Exit codes:

- `0`: the path was printed.
- `1`: DEVONthink not running, record or tumbler not found, no DT URI on the
  entry, the record has no file, the record is excluded or sensitive (under
  Claude Code), malformed argument, or non-darwin platform.

### nx dt incorporate

```
nx dt incorporate UUID
```

Incorporate an already-indexed DEVONthink record into the nexus graph (macOS-only; relocated from the retired `nx-mcp-devonthink` proxy's `dt_incorporate` tool, nexus-goypg). Resolves the record's tumbler (the record must already be indexed — run `nx dt index` or `nx dt capture` first), generates DT-derived `relates` edges to its DEVONthink similarity and explicit-link neighbours that are also indexed in nexus (Layer B), and stamps the nexus identity back onto the DT record (Layer F: `nx-indexed`/`nx-tumbler` tags plus a tumbler backlink annotation). Prints the tumbler, link counts, and writeback summary.

### nx dt install-scripts

Install (or remove) DT-side AppleScripts that wrap `nx dt index` so
the actions are reachable from inside DEVONthink without a Claude
Code or terminal detour. Each script appears as a draggable Toolbar
button (`Toolbar/`) and/or in DT's own Scripts menu (`Menu/`, left
of Help).

```bash
# Default: install everything into both Toolbar/ and Menu/.
nx dt install-scripts

# Toolbar buttons only.
nx dt install-scripts --target toolbar

# Preview without writing.
nx dt install-scripts --dry-run

# Remove every installed script.
nx dt install-scripts --uninstall
```

| Flag | Description |
|------|-------------|
| `--target [toolbar\|menu\|all]` | Which DT script slot to install into. Default `all`. |
| `--uninstall` | Remove installed scripts instead of installing. Idempotent on missing files. |
| `--force` | Overwrite existing files without prompting. |
| `--dry-run` | Show what would happen without writing or deleting. |
| `--app-scripts-dir PATH` | Override the DT Application Scripts root. Used by tests; rarely needed. |

Default install root:
`~/Library/Application Scripts/com.devon-technologies.think/`. The
verb is macOS-only and exits non-zero on other platforms.

Shipped scripts (DT4):

| File | Subdirs | Behaviour |
|------|---------|-----------|
| `Index Selection in nx.applescript` | `Toolbar/`, `Menu/` | Calls `nx dt index --selection` for whatever is highlighted in the front viewer window. |
| `Index Selection in nx (Knowledge).applescript` | `Menu/` | Prompts for a collection name, then calls `nx dt index --selection --collection knowledge__<name>`. |
| `Index Current Group in nx.applescript` | `Toolbar/`, `Menu/` | Recursively walks the current group's records and calls `nx dt index --uuid <U> --uuid <V> ...` in a single subprocess. |

After install, restart DEVONthink so newly-installed Toolbar files
become draggable in `View > Customize Toolbar…`. Menu items are
picked up on the next menu open. Each script logs to
`~/Library/Logs/nexus-dt-scripts.log` and backgrounds the shell call
with a trailing `&` so DT's UI stays responsive.

For automatic indexing on import (no manual click), see the smart-rule
recipe in [`docs/integrations/devonthink-smart-rules.md`](integrations/devonthink-smart-rules.md).

### Cross-references

- In-DT scripts (toolbar / menu):
  [`docs/integrations/devonthink-scripts.md`](integrations/devonthink-scripts.md).
- Smart rule + folder action recipes:
  [`docs/integrations/devonthink-smart-rules.md`](integrations/devonthink-smart-rules.md).
- Manual smoke runbook + fixture creation:
  [`tests/e2e/devonthink-manual.md`](../tests/e2e/devonthink-manual.md).
- Design rationale + acceptance criteria:
  [RDR-099](rdr/rdr-099-devonthink-integration.md).

---

## nx enrich

Subcommand group. The previous single-shape `nx enrich <coll>` is now `nx enrich bib <coll>`; a new `nx enrich aspects <coll>` ships RDR-089's structured-aspect extraction.

### nx enrich bib

Backfill bibliographic metadata for an existing T3 collection. `--source` picks the backend: `auto` (the default) uses Semantic Scholar when `S2_API_KEY` is set and OpenAlex otherwise, `s2` and `openalex` force one, and `dt` runs the `auto` backend and then gap-fills empty `bib_*` fields from DEVONthink's CrossRef resolver.

```
nx enrich bib knowledge__papers --delay 0.5 --limit 50
nx enrich bib knowledge__papers --source openalex --delay 0.5
```

The unit is the catalog document, not the chunk title (nexus-6pfgb.21): a T3 chunk is shared by every document that holds the same text, and its `title` is whichever document wrote it last, so grouping by it enriched one document with another's bib. The catalog manifest names each document's chunks. For each document in the collection whose catalog row does not yet hold the backend's id: with OpenAlex (and `--source dt`) it extracts a DOI / arXiv ID from the document's chunk body text and file name and tries the direct identifier lookup first, then falls back to a fuzzy search on the document's catalog title; Semantic Scholar looks up by the catalog title only. Writes `bib_year`, `bib_venue`, `bib_authors`, `bib_citation_count`, plus the source-specific identifier (`bib_semantic_scholar_id` and / or `bib_openalex_id`) to the document's catalog row, and to its chunks that no other document holds; a chunk two documents hold keeps the values it had. A document whose catalog row already holds the backend's id is skipped, so the command is idempotent. A document enriched before the catalog carried `bib_*` columns (nexus-9l2lg) has its id only on its chunk rows, so its catalog row does not hold it; when a chunk that document alone holds names it as its last indexer (see `--backfill-catalog`) and carries the id, and its chunks of that kind all agree on the id, it is skipped too and counted in the progress line ("with the id on their chunks only"); a document whose such chunks disagree is looked up and counted ("whose chunks disagree on the id"), since `--backfill-catalog` skips it, and the cost of looking up every other such document again is one backend call each (`--delay`, and Semantic Scholar's 100 requests per 5 minutes without a key), so on a collection enriched before then **run `--backfill-catalog` first**. `nx dt index --enrich` runs this verb over every collection it touched and inherits that cost. A document with no catalog title, and a titled one whose manifest names no chunk of the collection, cannot be looked up and are each counted in the progress line. Only documents not yet enriched are read past one catalog listing of the collection (plus the T3 id scan the command always makes), so a fully enriched collection costs one catalog listing and the T3 id scan. `--limit` bounds the backend calls only: the manifest read and the chunk-owner lookup cover every document still to look up. The command needs the catalog: when the catalog cannot say which documents hold the chunks, it stops and changes nothing (`nx dt index --enrich` warns and keeps its indexing summary).

| Flag | Description |
|------|-------------|
| `COLLECTION` (positional) | Fully-qualified T3 collection name (e.g. `knowledge__papers`) |
| `--source {auto\|s2\|openalex\|dt}` | Bibliographic backend (default: `auto`) |
| `--delay SECONDS` | Delay between API calls (default: 0.5s). Increase to avoid rate limiting |
| `--limit N` | Maximum number of documents to look up (default: 0 = unlimited). Bounds the backend calls only, not the manifest read or the chunk-owner lookup |
| `--content-type {any\|code\|knowledge\|markdown\|paper\|pdf\|prose\|rdr}` | Look up only the collection's catalog documents of this type (default: `paper`, which also takes the legacy `pdf` type). `any` looks up every titled document, notes and markdown included, which is what the command did before GH #1611; a miss writes nothing, so a non-paper document looked up this way is looked up again on every run. The documents left out are counted in the run's summary (`N not papers (not looked up; --content-type any looks them up)`). `nx dt index --enrich` always looks up every type, since a DEVONthink record is not always catalogued as a paper |
| `--backfill-catalog` | A recovery tool: fill the catalog write from ALREADY-enriched chunk metadata — no external API calls. When in doubt prefer `nx enrich bib` (the API lookup). Populates the catalog Document rows' `bib_*` fields (surfaced by `catalog_search` / `catalog_list` / `nx catalog show`) for collections enriched before those columns had a writer. Fill-only per backend id: a document whose catalog row already holds that backend's id is left as it is (counted in the summary), but a row holding only the OTHER backend's id is filled and its author, year and venue are overwritten. A chunk row is evidence for a document only when BOTH exactly one live document holds the chunk (per the catalog manifest) AND the row names that document as its LAST INDEXER: a note's row by `catalog_doc_id`, an indexed file's row by `content_hash` equal to the document's own (`index_content_hash`, else `meta.content_hash`); the chunks the indexers write carry `content_hash` and no `catalog_doc_id`. That names who last indexed the row, not who wrote its `bib_*`: a re-index restamps `content_hash` and keeps the `bib_*`, so a bib a former co-holder wrote and a later re-index kept cannot be told apart, and may be copied onto the indexing document's empty catalog row. A chunk that is unheld, shared, or whose row names another document as its last indexer is skipped and counted, never matched to a catalog row by title. Every such chunk of a document is read; a document whose chunks disagree on the id is skipped and named in the summary. The write is by tumbler |

Enrichment also writes the same bib fields to the matching **catalog**
Document rows (year, authors, venue, citation count, backend id), so
`catalog_search`, `catalog_list`, and `nx catalog show` surface them.

**Note**: Semantic Scholar's public API allows 100 requests per 5 minutes without an API key. OpenAlex is unauthenticated but encourages including a contact email via `pyalex.config.email`. For large collections, increase `--delay` or use `--limit` to process in batches. DOI extraction prefers labeled DOIs (`DOI: 10.x/y`) over bare DOI strings to avoid contamination from cited references.

### nx enrich aspects

Batch-extract structured aspects (problem formulation, proposed method, datasets, baselines, results, extras) for documents in a `knowledge__*` collection. Iterates the catalog (one entry per source document, NOT per chunk) and calls the synchronous extractor directly, bypassing the post-document hook chain to avoid double-firing on documents already triggered at ingest. Aspects land in T2 `document_aspects`.

**Input bound (nexus-95qz4).** A model-backed extractor reads at most 150,000 characters of a document, the head first. A whole PDF once overflowed the model's context, and that document got null fields on every run. The text is cut there, the cut is marked in what the model reads (it is told to leave a field null when its evidence would come after the cut, and to lower its confidence), an `aspect_extractor_content_truncated` warning is logged, and the record carries `extras.input_truncated` with `kept_chars` and `total_chars` so a partial record can be told from a full one. A batch of documents is split into calls whose document text together stays within the same budget. The deterministic `rdr__` parser reads the whole file and has no bound.

**GAP-FILL IS THE DEFAULT (7.18.0, `nexus-ym9ey`).** A bare invocation processes
only documents with NO aspect row. Before 7.18.0 it re-extracted the entire
collection every time: three consecutive runs over the same `rdr__` collection
each reported "294 extracted" while filling zero gaps. That was free there
because `rdr__` routes to the deterministic parser, but on a Claude-CLI-backed
collection it re-spends on the whole corpus — filling one missing document in a
421-document collection re-dispatched all 421, and re-rolled 420
non-deterministic extractions that were already correct. Pass `--all` for the
old behaviour.

```
nx enrich aspects knowledge__delos                     # gap-fill: only uncovered documents
nx enrich aspects knowledge__delos --all               # re-extract everything (pre-7.18.0 default)
nx enrich aspects knowledge__delos --dry-run
nx enrich aspects knowledge__delos --validate-sample 10
nx enrich aspects knowledge__delos --validate-sample 10 --validation-out /tmp/aspects.jsonl
nx enrich aspects knowledge__delos --re-extract --extractor-version claude-haiku-5-5   # rows made before the 5.5 flip
```

| Flag | Description |
|------|-------------|
| `COLLECTION` (positional) | A collection whose catalog row has an extractor config: `knowledge` (scholarly-paper, or general-prose for a document shaped like prose), `rdr` (the deterministic frontmatter parser), or a `docs` collection opted in through `aspects.docs_collections` or `nx collection aspects`. The row's content type decides, not the name, so a minted `c<id>` knowledge collection qualifies. Any other collection returns a "no extractor config" error |
| `--all` | Re-extract EVERY document, including ones that already have an aspect row. The pre-7.18.0 default; now opt-in because it re-spends on the whole corpus. Without it, only documents with NO aspect row are processed |
| `--dry-run` | Report document count + cost estimate (Haiku-class). No API calls, no T2 writes. The read-side skip prediction samples the first 25 entries (one vector-service round-trip each) and projects the skip rate onto the rest (7.21.0, nexus-bocft: one round-trip per entry ran a 407-entry cloud dry-run past five minutes with nothing printed); the exact per-entry verdicts come from the real run |
| `--validate-sample N` | Validate N% of newly-extracted aspects via `operator_verify` against the full document text. Disagreements append to `<nexus config dir>/aspect_validation_failures.jsonl` (nexus-xwvwx: never the current working directory). A document whose text is truncated before the check is reported as **unverifiable**, not as a disagreement. Pass 0 to skip. Default 5 |
| `--validation-out PATH` | Override the validation-failures JSONL path (nexus-xwvwx). Names the failures file only; it keeps its schema |
| `--validation-all-out PATH` | Override the all-outcomes record, default `<nexus config dir>/aspect_validation.jsonl` (RDR-189 P1). Every sampled record writes one row whatever its outcome: `status` (`verified`, `disagreement`, `unverifiable`, `errored`), `reason_code`, host-bound witness items (`tumbler`, `chash`, `collection` from the catalog manifest, never from the model) and the evidence window. A true verdict with no bound supporting item is `unverifiable`. Must differ from `--validation-out` (resolved paths), or the command refuses before extracting |
| `--validation-trace` / `--no-validation-trace` | Default on. Off nulls the free text (claims, quotes, verifier reasons) in BOTH validation files and keeps ids, states and counts. The failures file keeps its key set (`extracted_aspects` and `operator_verify_reason` become `null`, `citations` becomes `[]`; `source_path` stays). Unrelated to `nx_answer`'s `trace` |
| `--re-extract` | Re-run only on rows whose `model_version` is strictly less than `--extractor-version` (and rows that are missing entirely) |
| `--extractor-version v` | Threshold for `--re-extract` (lexicographic STRICT-less-than) |

Both validation files keep their newest 10,000 complete rows: every append and the prune at the end of a run hold an exclusive lock on a sibling `<file>.lock`; delete a file to start over. They are local to the machine, never synced to T2 or T3.

### nx enrich aspects-show

Display the aspect record for a single document.

```
nx enrich aspects-show 1.653.83
nx enrich aspects-show "CacheRAG"
nx enrich aspects-show 1.653.83 --json
nx enrich aspects-show 1.653.83 --field experimental_datasets
```

Resolves the tumbler (or document title) via the catalog, looks up the aspect row by its `doc_id` (the tumbler; a note with no `file_path` shows too), and renders all fields: `problem_formulation`, `proposed_method`, `experimental_datasets`, `experimental_baselines`, `experimental_results`, `extras`, `confidence`, plus extractor metadata (extractor name, model version, extracted-at timestamp).

| Flag | Description |
|------|-------------|
| `TUMBLER_OR_TITLE` (positional) | Catalog tumbler (`1.653.83`) or document title (case-insensitive substring match) |
| `--json` | Emit JSON instead of human-readable form |
| `--field NAME` | Project a single aspect field (`problem_formulation`, `proposed_method`, `experimental_datasets`, `experimental_baselines`, `experimental_results`, `extras`, `confidence`). Output is the raw value |

### nx enrich aspects-list

List aspect records for a collection, or the gaps with `--missing`.

```
nx enrich aspects-list --collection knowledge__delos
nx enrich aspects-list --collection knowledge__delos --missing
nx enrich aspects-list --collection knowledge__delos --json --limit 0
```

Companion to `aspects-show` at the collection level (preview / audit shape) instead of single-record detail. With `--missing` the verb inverts to gap detection: catalog rows in the collection that do not have a matching aspect row.

**`--missing` refuses a collection the catalog does not know (nexus-ngpx0).** A bare subject name (e.g. `knowledge__dt-papers` written where the physical four-segment collection name belongs) returns zero catalog rows and therefore zero gaps; reporting "no missing aspects" for that state is a vacuous pass, not a real audit — measured on a collection where 54 of 58 rows had no aspect record. `--missing` now raises naming the collection and pointing at `nx collection list` for the physical name instead.

**`--missing` uses the gap-fill's own key (nexus-bocft).** A catalog entry is covered when its tumbler already has an aspect row under ANY `source_path`: `document_aspects.doc_id` is the row's identity (NOT NULL since hygiene-001, and the engine upsert refuses a blank one), and the queue worker, `nx enrich aspects` and a re-index each pick a different `source_path` for one document (chunk hash for an MCP-stored note, `file_path or title`, the new path). Before 7.21.0 the audit keyed on `file_path` alone and silently dropped every title-only note (416 entries, 10 with a file path: 1 gap reported, 407 dispatched); before this change the gap-fill matched on `source_path` alone, so a note the worker had already extracted under its chunk hash was extracted and paid for again, and a second row written (four notes in one live collection, 2026-11-28). The read is one `list_by_collection` per collection, never a call per entry. The audit also reports **orphaned aspect rows**: rows whose `doc_id` is no current catalog entry's tumbler. `--json` emits `{collection, entries, aspect_rows, gaps: [{tumbler, title, file_path, identity}], orphaned_aspect_rows: [...]}`.

| Flag | Description |
|------|-------------|
| `--collection NAME` (required) | T3 collection to inspect (e.g. `knowledge__delos`) |
| `--limit N` | Maximum rows to display (default: 20; use 0 for unlimited) |
| `--missing` | Flip output: list catalog rows with NO aspect record (matched by `doc_id`, the gap-fill's key), plus any orphaned aspect rows no current entry claims |
| `--json` | Emit JSON array instead of human-readable form |

### nx enrich aspects-duplicates

List documents that hold more than one aspect row, and which row is kept. Report only by default.

```
nx enrich aspects-duplicates
nx enrich aspects-duplicates --collection knowledge__delos --json
nx enrich aspects-duplicates --collection knowledge__delos --apply
```

`document_aspects` is keyed `(collection, source_path)`, and writers used to choose different `source_path` values for one document, so a document could hold several rows. The row kept is the newest `extracted_at` (compared as an instant), then the smallest `source_path`: the row `get_by_doc_id` returns on an engine that carries nexus-bocft.

What the writers guarantee, exactly. A stored write through `complete_aspect` (the queue worker, `nx enrich aspects`, a re-index) removes the stray rows of the same document that it can see (the one its probe found, then up to 8 more by re-probing, which matters only on an engine whose `get_by_doc_id` has no order), and an engine that carries nexus-bocft replaces them in the upsert's own transaction. The client cleanup cannot see a stray another process writes between its probe and the upsert, nor a second old row of a document whose own path is already the newest. Duplicates that already exist stay until this verb runs with `--apply`. Until the engine release, readers that go through `get_by_doc_id` (`aspects-show`, `primary_evidence`, `has_aspects`, the sensitivity doctor) can see an arbitrary row of a document that holds two.

The report prints how many rows and collections it examined, so an empty result is not a vacuous one, and an unknown `--collection` is refused (as `aspects-list --missing` does, nexus-ngpx0). `--apply` re-reads every row of a group just before deleting; a group whose rows changed since the plan is skipped and named, and a second run picks it up. It deletes the others, prints each row it deleted, and is never run for you: no boot-time or implicit migration. A uniqueness constraint on `doc_id` waits for the existing duplicates to be cleaned.

| Flag | Description |
|------|-------------|
| `--collection NAME` | Check one collection (refused when the catalog does not know it). Default: every collection of the registry, a collection whose documents are all trashed included (the engine's unique index counts those rows too) |
| `--apply` | Delete every duplicate row but the one reported as kept, group by group, after re-reading it |
| `--json` | Emit `{applied, examined: {collections, rows}, duplicates: [{collection, doc_id, keep, drop: [...]}], deleted: [...], skipped: [...]}` |

### nx enrich aspects-backfill-uri

Fill in a missing `source_uri` on existing aspect rows. Dry-run by default.

```
nx enrich aspects-backfill-uri
nx enrich aspects-backfill-uri --collection knowledge__delos__voyage-context-3__v1
nx enrich aspects-backfill-uri --apply
```

`document_aspects.source_uri` is the key the `aspect_sql` operators look a row up by: `operator_filter`, `operator_groupby` and `operator_confidence_aggregate` re-derive it with `aspect_readers.uri_for` and the engine matches it byte-equal. A row stored **without** one matches nothing — and the operator reports that miss as `"does not match"`, a content verdict rather than an error, so the row is silently absent from analytic answers instead of loudly missing.

The affected rows were written by the batch aspect builder (`_build_record_from_entry`) while it omitted the `source_uri` kwarg both single-doc builders passed. Only its happy path was affected — its schema-failure branch returned `_empty_record`, which did mint the URI — which is why affected collections are mixed rather than uniformly empty. Measured before the writer fix: 481 of 2232 aspect rows, all of them in `knowledge__` collections (481 of the 658 rows those collections held), with 0 refusals.

Changes only `source_uri`, and only where it is empty, so a second run is a no-op. Rows are refused rather than repaired when `uri_for` mints nothing (an empty `source_path`, or a relative one in a file-routed collection with no `repo_root` — it never guesses), when `confidence` is below the engine's upsert gate of 0.3 or absent (the write would be dropped silently), or when `doc_id` is blank (`upsert` refuses an unattributable row). The per-collection census prints with or without `--apply`.

| Flag | Description |
|------|-------------|
| `--collection NAME` | Repair one collection (default: every collection the catalog's live documents live in, read with one distinct-collections call; a collection with no aspect rows plans nothing, so the output is the same) |
| `--apply` | Perform the repair (default: dry-run report only) |
| `--json` | Emit JSON instead of the human-readable report |

### nx enrich list

```
nx enrich list COLLECTION [--limit N] [--scheme SCHEME]
```

Day 2 Ops: list extracted aspect rows for a collection. One row per source document (not per chunk), in `source_path ASC` order. Returns source path, extractor name, model version, extracted-at timestamp, and a confidence indicator. `--limit` caps the printed rows (default `0` = unlimited). `--scheme` (RDR-096 P3.2) filters to rows whose `source_uri` scheme matches (`file`, `nx-note`, `https`, `nx-scratch`, ...); rows with empty/NULL `source_uri` are excluded once `--scheme` is set. No `--json` output. Useful for triaging "what got extracted?" before running `--re-extract` against a model upgrade.

### nx enrich info

```
nx enrich info COLLECTION SOURCE_PATH
```

Day 2 Ops: show the full aspect record for a single document. Takes no options — output is always JSON. Includes the five fixed columns (problem_formulation, proposed_method, experimental_datasets, experimental_baselines, experimental_results), the `extras` JSON object, confidence, extracted_at, model_version, and extractor_name.

### nx enrich delete

```
nx enrich delete COLLECTION SOURCE_PATH [--yes]
nx enrich delete COLLECTION --all [--no-dry-run] [--yes]
nx enrich delete --tumbler T [--yes]
```

Day 2 Ops: remove aspect rows. Pass SOURCE_PATH to remove a single row — use when re-indexing a document with a content change that should drop the prior aspects rather than overwrite. `--yes` skips the confirmation prompt. Safe: the underlying chunks in T3 are untouched.

`--tumbler T` (RDR-243, nexus-rfvyy.6.17) removes the aspect row of the document with catalog tumbler `T`, whatever its collection. It is the remedy `nx catalog doctor --sensitive-with-aspects` prints for each flagged document that already has an aspect row. It takes no COLLECTION, SOURCE_PATH or `--all`, and it does not remove a task still queued for the document.

`--all` (nexus-3foc9) removes every aspect row in COLLECTION instead — the cleanup step after opting a collection out of `aspects.docs_collections` (opting out stops new extraction but leaves rows already written fully visible to aspect-scoped search and groupby). Exactly one of SOURCE_PATH or `--all` is required. `--all` is **dry-run by default**: it reports the row count and collection and writes nothing; pass `--no-dry-run --yes` (or answer the confirmation prompt) to actually delete. Refuses on a collection name the catalog does not know at all; a known collection with zero aspect rows is reported as a no-op.

### nx enrich aspects-promote-field

```
nx enrich aspects-promote-field [--history]
```

Show the `extras` -> fixed-column promotion history (RDR-089 Phase E).

**The runtime promotion verb is retired** (nexus-70x7y, 2026-07-25). It ran an `ALTER TABLE` + backfill directly against SQLite; under the ALL-DDL-through-Liquibase directive there is no substrate where that is legal, so it was deleted rather than reimplemented service-side. Invoking the command with a field name prints the replacement recipe and exits 2.

Promoting `extras.<name>` is now ONE Liquibase changeset that does all three phases together:

1. `ALTER TABLE nexus.document_aspects ADD COLUMN <name> <TYPE>;`
2. `UPDATE nexus.document_aspects SET <name> = extras->>'<name>' WHERE <name> IS NULL AND extras ? '<name>';`
3. `INSERT` the promotion event into `nexus.aspect_promotion_log`, so `--history` still reports it.

The optional extras prune (`SET extras = extras - '<name>'`) is a **separate, later** changeset — run it only once every reader consumes the typed column, preserving the dual-read cutover. Record it with `pruned = 1`. The full changeset template lives in `src/nexus/aspect_promotion.py`.

| Flag | Description |
|------|-------------|
| `--history` | List prior promotions from `aspect_promotion_log`, oldest first. Reads `GET /v1/aspects/promotion/list` |
| `FIELD_NAME` (positional, optional) | Accepted for compatibility with the retired form. Supplying it prints the changeset recipe and exits 2 |

---

## nx aspects

Aspect-extraction queue management (the async queue feeding the aspect-extraction worker). Verbs: `drain` and `requeue-failed`.

### nx aspects drain

```
nx aspects drain [--timeout SECONDS] [--poll-interval SECONDS]
```

Stops the singleton `AspectExtractionWorker` (if running in this process), then waits until the `aspects` tuple queue has no task available or claimed, or `--timeout` (default 30s) elapses; `--poll-interval` (default 0.1s) sets the poll cadence. A tuple task held back by backoff counts as available, so the check is conservative. Dead tasks do not block a drain. Use before `nx upgrade` when a `MigrationError` reports the aspect queue is not drained. Exit 0 once drained (or already empty); exit 1 on timeout, naming the stuck-task count.

### nx aspects gc / gc-fixtures — RETIRED (hidden from `--help`)

```
nx aspects gc [--apply]              # refuses unconditionally
nx aspects gc-fixtures [--yes]       # refuses unconditionally
```

All four retired aspect verbs are hidden from `nx aspects --help` (nexus-uks83)
so the help lists only what works; each still EXISTS and still refuses loudly
with guidance, because answering an old invocation with "No such command"
would drop the guidance entirely.

Both verbs are RETIRED and always raise a `click.UsageError` regardless of the flag — they are guided refusals, not report-only fallbacks. `gc` ATTACHed the local `.catalog.db` SQLite cache to the local T2 to sweep `source_uri`-keyed orphan aspect rows; `gc-fixtures` issued raw SQL `DELETE`s against the local SQLite `document_aspects` / `aspect_extraction_queue` tables (RDR-120 §A8). Both local SQLite substrates were deleted in the RDR-158 P4 retirement, so neither has a service-backend equivalent. On the service backend, aspect rows orphaned by a document delete cannot accumulate — `document_aspects.doc_id` is FK-bound to `catalog_documents` `ON DELETE CASCADE` (`fk-001-catalog-cross-store`) — but that FK does not cover the `source_uri`-keyed class `gc` used to sweep, since `source_uri` is a path string, not a tumbler reference. Tracked: nexus-ingey (`gc`), nexus-gmiaf.37 (`gc-fixtures`).

### nx aspects requeue-failed

Bulk revive the dead tasks of the `aspects` tuple queue. A task dies after exhausting the backoff-retry ladder (RDR-163), on a non-retryable error, or when the engine's lease sweep finds it at `max_attempts`. Once the root cause is fixed (e.g. restored API quota, repaired source identity), this verb writes each dead task back as available with its attempts reset and its retention clock restarted (`out` with `mode=replace` on the task's own body), so the worker picks it up again. The write is daemon-routed; the dead-backlog visibility counterpart is `nx doctor --check-aspect-queue`.

The table's failed rows are not read here: the `aspect_extraction_queue` table is retired (nexus-hbnml), and the engine moves a kept table's failed rows to dead `aspects` tasks once at start, which this verb then revives. `NX_ASPECT_QUEUE=table` is a refusal here (nexus-bpikw): with that value set the verb prints the retirement message and exits 1 before it reads or writes (see [Configuration](configuration.md)). An engine with no `aspects` template (older than `engine-service-v0.1.169`) has no dead tasks.

| Flag | Description |
|------|-------------|
| `--collection NAME` | Only revive dead tasks in this collection, matched on the collection in the task body. Default: all collections |
| `--limit N` | Revive at most N tasks, oldest first. Paces recovery of a large backlog so a burst of newly-available tasks doesn't immediately re-hammer a just-restored API quota |
| `--dry-run` | Report the dead tasks that would be revived without writing anything |

This is a single-operator recovery verb. It is safe to re-run, because it only touches dead tasks, but do not run two instances concurrently: the read and the per-task writes have no shared transaction.

```bash
nx aspects requeue-failed                        # revive all dead tasks
nx aspects requeue-failed --collection knowledge__x
nx aspects requeue-failed --limit 100            # pace a large backlog
nx aspects requeue-failed --dry-run              # report only, no writes
```

### nx aspects backfill-source-uri (retired, hidden from `--help`)

```
nx aspects backfill-source-uri [--apply]   # refuses with guidance
```

**RETIRED.** This verb backfilled NULL/empty `source_uri` rows in the LOCAL
SQLite `document_aspects` (RDR-120 §A8 repair verb) ahead of the 4.31.0
migration that dropped the legacy `source_path` column. That migration
chain was deleted in the RDR-158 P4 retirement, and on this version the
local `.db` is a FROZEN migration source (RDR-176 Gap 2) that must never be
written — the unguarded raw UPDATE this verb carried was the last write path
into it. The command now raises `click.UsageError` unconditionally, with or
without `--apply`. If a pre-migration install still needs the repair, run it
on the last migration-capable 6.x release, which still ships both the verb
and the migration it serves.

### nx aspects gc-pre-rdr096 (retired, hidden from `--help`)

```
nx aspects gc-pre-rdr096 [--apply]   # refuses with guidance
```

**RETIRED.** This verb deleted pre-RDR-096 read-failure rows from the LOCAL
SQLite `document_aspects` (RDR-120 §A8 repair verb), using the seven-clause
discriminator from RDR-096 research-3: every aspect field empty AND
`confidence IS NULL`, reachable only from a pre-RDR-096 read failure. On
this version the local `.db` is a FROZEN migration source (RDR-176 Gap 2)
that must never be written — the raw DELETE this verb carried was an
unguarded write path into it — and the engine's live table cannot hold the
pre-RDR-096 fingerprint (the going-forward writer contract predates the
migration), so there is nothing to sweep service-side either. The command
now raises `click.UsageError` unconditionally, with or without `--apply`.
If a pre-migration install still needs the sweep, run it on the last
migration-capable 6.x release.

---

## nx catalog

Document catalog — track indexed documents and the relationships between them.

**Blank filters are refused.** The engine reads a blank or whitespace-only filter value as absent, so a catalog read given one would widen to the whole catalog. The client refuses it before any request and the CLI reports a usage error (exit 2) instead of an empty or full result. This holds across the catalog reads (owner, collection, content type, file path, source URI, link type, link creator and the like). A link-type entry made only of commas and spaces (`","`) names no type and is refused too, and a subtree or descendants prefix must be ASCII digits joined by dots (`1`, `1.2`). An omitted option, or an empty string for an optional filter, still means "no filter".

### nx catalog setup / init (retired)

```
nx catalog setup      # refuses with guidance
nx catalog init       # refuses with guidance
```

**Retired in 7.0.0 (nexus-i711w).** The nexus service owns the catalog in
every mode and documents are registered automatically at index/store time —
there is nothing to initialize or set up. Both verbs remain as guided
refusals so old scripts fail with an explanation instead of a usage error.
The local SQLite catalog (and the `NX_STORAGE_BACKEND_CATALOG=sqlite`
opt-out these verbs served) no longer exists.

### nx catalog search

```
nx catalog search QUERY [--limit N] [--offset N] [--json]
```

Find documents by title, author, corpus, or file path. Returns tumbler, content type, and title.

### nx catalog export / import

```
nx catalog export FILE     # write the recovery bundle (run BEFORE a reinstall)
nx catalog import FILE [--ack-external-embedder]     # restore it (after reinstall + re-index)
```

A note flagged sensitive (RDR-243), in the bundle or already in the catalog under the same `source_uri`, is refused when it would be restored into a Voyage collection (or one whose embedder cannot be told), unless `--ack-external-embedder` is given; a catalog that cannot answer reads as flagged. The refusal is that note's failure, counted and listed; the rest of the bundle restores.

One paired recovery verb (GH #1419.9): a human-inspectable JSONL bundle
carrying the catalog **link graph** and **store_put-origin knowledge
content** — the two things a reinstall cannot regenerate. Identity is
`source_uri` (tumblers are not stable across reindex); no embeddings are
carried (import re-embeds through the note writer `store_put` uses, so the
bundle survives an embedding-mode change); import is idempotent and
reports every unresolvable link or failed note without aborting the rest,
and exits non-zero when any note did not verify. Export exits non-zero
when it left a note out (a split note with a piece missing or a gap in
its manifest), after
writing the bundle and naming the note.
See `docs/catalog.md` § Recovery bundle for the format contract. For an
embedding-preserving per-collection backup use `nx store export COLLECTION`
(`.nxexp`) instead.

### nx catalog show

```
nx catalog show TUMBLER_OR_TITLE [--json]
```

Full document metadata, physical collection, and all links in and out. Accepts tumblers or titles.

**Owner prefixes (nexus-v3w9n, catalog-034):** the tumbler grammar is enforced at the engine's API boundary (HTTP 400, rule `tumbler-grammar`) — a schema CHECK follows once the engine test fixtures conform (nexus-ia69x). On the ENGINE side an owner prefix is exactly 2 dot-separated segments (e.g. `1.7` or `bt.1`; segment content need not be numeric), a document tumbler is 3 or more. Passing a depth-2 NUMERIC tumbler to `nx catalog show` renders an owner card (`"kind": "owner"` in `--json`; name, type, repo hash, next sequence number, document count in text) instead of a document; depth 3+ is unchanged. An unknown depth-2 prefix still reports `Not found: <value>`. This CLI/MCP feature is numeric-only — `Tumbler.parse` (the Python client) is int-segmented, so a mnemonic owner prefix like `bt.1` falls through to title-fallback resolution instead of an owner card; production owner prefixes are always numeric (`1.N`) in practice, so this does not affect real usage.

### nx catalog manifest-verify — RETIRED

**RETIRED, RDR-191 Phase 6 (bead nexus-o8dil.33), 2026-08-15.** Both modes
(`TUMBLER_OR_TITLE` single-document check and `--list` corpus-wide
enumeration) are removed — the manifest-chunk FK
(`nexus.catalog_document_chunks` → `nexus.chunks`, added and VALIDATEd in
RDR-191 Phase 5) now REJECTS a dangling manifest row at write time (a
manifest INSERT referencing a nonexistent chunk, or a DELETE of a
still-referenced chunk, both fail loudly at the database), making the
diagnostic this command existed to run unreachable by construction: there
is no dangling-manifest state left for it to ever find. The underlying
engine functions it called (`nexus.manifest_orphans(dim)`,
`nexus.manifest_verify_all()`) are dropped outright
(`catalog-030-retire-manifest-verify.xml`); `nexus.manifest_verify(text)`
itself is kept, but only for `CatalogRepository.completeIndexRun`'s
internal write-path use — there is no client route or CLI surface onto it
any more.

To confirm a specific document is fully indexed, inspect
`nx catalog show TUMBLER_OR_TITLE` for `index_state` and re-index with
`nx index repo <path> --force` (or `pdf`, `md`, `rdr` for that kind of document) if it reads anything other than `complete` — the
write-path fail-closed verify-then-stamp (`CatalogRepository
.completeIndexRun`) already refuses to mark a document `complete` unless
its manifest is verified whole, so `index_state == 'complete'` is itself
the ground truth this retired command used to re-derive after the fact.

Not to be confused with [`nx catalog verify`](#nx-catalog-verify) below
(nexus-whh61.4, a pre-existing and unrelated command, unaffected by this
retirement) — that one reconciles the whole catalog against T3 on the
chash identity (vanished/lost finding classes in full mode;
vanished/damaged/lost in `--collection`-scoped mode, which computes damage
independently of the retired functions above).

### nx catalog links

```
nx catalog links [TUMBLER] [--from TEXT] [--to TEXT] [--type TEXT] [--created-by TEXT] [--direction in|out|both] [--depth N] [--limit N] [--offset N] [--json] [--resolve] [--unique-targets]
```

With a positional tumbler/title: BFS graph traversal. Without: flat filter query across all links. `--resolve` renders each endpoint as `<title-or-path> (<tumbler>)` instead of a bare tumbler; `--unique-targets` collapses rows that point at the same `file_path` via different owner tumblers (e.g. after re-indexing), keeping the first edge seen per target.

### nx catalog link

```
nx catalog link FROM TO --type TYPE [--from-span SPAN] [--to-span SPAN]
```

Create a typed link. Both endpoints accept tumblers or titles. Types in use: `cites`, `implements`, `implements-heuristic`, `supersedes`, `quotes`, `relates`, `comments`, `formalizes`; any other type string is accepted and stored.

Span formats: `line-line` (positional), `chunk:char-char` (positional), `chash:<sha256hex>` (whole chunk, content-addressed), `chash:<sha256hex>:<start>-<end>` (character range within a chunk), or `dchash:<hash>:<start>-<end>` (character offsets in the document's canonical text; make one with `nx catalog span`). A `dchash` span survives re-chunking of unchanged text, and a `chash` span does not (re-chunking changes the chunk's text and so its hash); positional spans may become stale. A `dchash:` span that does not parse (a hash that is not 64 lowercase hex digits, an offset with a leading zero, or a start that is not below the end) is refused before the link is written, on the CLI, the MCP tool, the batch writer and `nx catalog import`; the import lists each such link under `links refused` and imports the rest.

**Dangling endpoints are refused** (engine >= v0.1.61, nexus-9ssih): if either `FROM` or `TO` does not resolve to a live catalog document, the engine returns `400 {"code": "dangling_endpoint", ...}` and the CLI surfaces a clean `ValueError`-derived message naming both endpoints — no edge is written. Older engines that don't emit this code accept the link silently, same as before. `allow_dangling=True` bypasses the refusal but is **Python-API-only** (`HttpCatalogClient.link(..., allow_dangling=True)`) — the CLI `nx catalog link` command has no `--allow-dangling` flag.

### nx catalog unlink

```
nx catalog unlink FROM TO --type TYPE
```

Remove the links of one type between the pair. `--type` is required; there is no remove-all-types mode.

### nx catalog span

```
nx catalog span TUMBLER (--passage TEXT | --start N --end N)
```

Print a `dchash:<hash>:<start>-<end>` span for a passage of the document's source file, for `nx catalog link --from-span` or `--to-span`. Exactly one mode: `--passage` (recommended) quotes the passage, which must occur exactly once in the document (overlapping matches count, so `aa` in `aaa` is refused); line ends in the quote match LF or CRLF in the file. `--start`/`--end` give half-open offsets instead. Offsets are Unicode code points in the document's canonical text (strict UTF-8, one leading BOM removed, CRLF and lone CR turned into LF), not bytes. `--passage` with offsets, neither mode, or one offset alone is a usage error (exit 2). The span is printed alone on one line.

Refused (exit 1, with the reason): a PDF (content type `paper` or `pdf`, or a `.pdf` suffix on the file path or the source URI path), a document with no file source (an `nx-note://` note, or a source `nx` cannot find), an offset range outside `0 <= start < end <= length`, a passage that is empty, absent or repeated, a source file that is missing or cannot be read, and a source file that is not valid UTF-8. TUMBLER is a tumbler, a title or filename, or a source URI, resolved as for `nx catalog link`: an exact title match wins, and a value that matches no document, or several documents with no exact match, is refused (exit 1). An empty TUMBLER is a usage error (exit 2). The span is checked against the file on disk, so it is only as current as that file.

### nx catalog resolve

```
nx catalog resolve [TUMBLER | --tumbler T] [--owner OWNER] [--corpus CORPUS] [--json]
```

Resolve a document tumbler (or source URI), an owner (dotted tumbler or registered name) and/or a corpus to physical T3 collection names, for `nx search --corpus`. The same function as the MCP tool `resolve`. Prints one name per line, sorted and distinct; `--json` prints a JSON array instead. With several arguments the result is their union. No argument is a usage error (exit 2).

`--corpus` takes a collection content type (`code`, `docs`, `rdr`, `knowledge`), which returns every live collection of that type, or a free-form document `corpus` label, matched exactly against each document's `corpus` metadata. A value that is both returns both sets. The indexers do not set a document's label to a content type by default, so `--corpus rdr` normally returns only the content-type form. A content type with no live collections prints nothing (exit 0, `[]` with `--json`); a collection that is quarantined, or registered with no chunks yet, is not listed or is listed but searches empty. A value that is neither a content type nor a label any document carries is refused (exit 1) with a message that names the value and lists the valid content types. A tumbler that is not dotted (the `1-2188` prefix `nx doctor` prints is not one) and an unknown or ambiguous owner name are refused the same way.

### nx catalog link-audit (hidden)

```
nx catalog link-audit [--json]
```

Hidden from `--help` but fully functional. Reports link graph stats: total
count, orphaned links (endpoint no longer resolves), duplicates, a
by-type and by-creator breakdown, and the list of orphaned links
themselves. It also prints a `Stale dchash:` count and, when it is above zero,
a `Stale dchash spans:` list with one line per span that no longer resolves:
`<from> → <to> (<type>) <side>: <status>`, the status being `malformed`,
`missing`, `unreadable`, `changed` or `out_of_range`. The stale dchash check
reads each document's source file, so it describes the machine it runs on, and
an engine error fails the command. `--json` emits the same fields as a
machine-readable object, with `stale_dchash` (rows of `from_tumbler`,
`to_tumbler`, `link_type`, `side`, `span`, `status`) and `stale_dchash_count`
always present.

### nx catalog link-bulk-delete (hidden)

```
nx catalog link-bulk-delete [--from TUMBLER] [--to TUMBLER] [--type TYPE]
                             [--created-by NAME] [--created-at-before ISO_TIMESTAMP]
                             [--no-dry-run --confirm]
```

Hidden from `--help` but fully functional. Bulk-remove links matching the
given filters (all optional; omitting every filter matches every link, but a
whitespace-only `--type`, `--created-by` or `--created-at-before` is a usage error, exit 2).
Same double-gate as `nx catalog gc`: report-only by default, and
`--no-dry-run` alone still only reports — pass `--confirm` alongside it to
actually delete (nexus-9nim, 4.29.1 inverted the old delete-unless-dry-run
default). **Not reversible in-product**: the pre-delete JSONL backup
snapshot died with the local catalog in 7.0.0 (nexus-i711w).

### nx catalog register (hidden)

```
nx catalog register --title TITLE --owner OWNER [--author NAME] [--year YEAR]
                     [--type CONTENT_TYPE] [--file-path PATH] [--source-uri URI]
                     [--corpus NAME]
```

Hidden from `--help` but fully functional: single-document, explicit
catalog registration, mirroring the MCP `catalog_register` tool. An
absolute `--file-path` under a known repo is relativized automatically
(RDR-060). `--source-uri` accepts an explicit persistent URI (`nx-note://`,
`https://`, `nx-scratch://`, `x-devonthink-item://`) or is omitted to
derive `file://<abspath>` from `--file-path`; malformed URIs are rejected
at register time. Refuses (nexus-u8n4r) to register a path that sits under
an agent worktree or system temp dir unless the owner's own `repo_root` is
itself rooted there, so an ephemeral checkout can't leave a permanent
orphan behind. Most indexing paths (`nx index repo`/`pdf`/`md`/`rdr`, `nx dt
index`) register through their own pipelines; this verb is for one-off or
scripted registration outside those flows.

**Side effect for `https://` (nexus-0ne1m):** after a successful register, this
makes ONE real outbound HEAD request to capture the resource's `ETag` for
`nx doctor --check-references` to compare against later — bounded to
`aspect_readers.HTTPS_ETAG_CAPTURE_TIMEOUT_S`/`HTTPS_ETAG_CAPTURE_CONNECT_TIMEOUT_S`
(connect and read/write/pool are independent phase budgets, so worst case is
about 5s, not ~3s), one attempt, best-effort (a slow, failed, or `ETag`-less
response never fails the register and records nothing). No other scheme
makes any network call. Set `NX_REFERENCE_ETAG_CAPTURE=0` to disable this
HEAD entirely — checked in `capture_https_etag` itself, so `nx catalog
backfill-etags` (below) honors the same opt-out. `nx catalog
backfill-etags` captures it in bulk for references already registered before
this shipped.

### nx catalog backfill (hidden)

```
nx catalog backfill [--dry-run]
nx catalog backfill --from-t3 --collection NAME
nx catalog backfill --from-t3 --all-repo-collections
```

Hidden from `--help` but fully functional. Bare form (no `--from-t3`)
populates the catalog from existing T3 collections and the legacy repo
registry — the standard multi-pass backfill; `--dry-run` reports without
writing. `--from-t3` is a per-file recovery mode: it enumerates T3 chunks
directly and registers one catalog row per unique `source_path` under the
repo owner, skipping the standard passes. It requires either `--collection
NAME` (a single `docs__<repo>-<hash>` or `code__<repo>-<hash>` collection
whose repo owner is already registered) or `--all-repo-collections` (run
recovery against every matching collection in T3); the two are mutually
exclusive.

The paper pass of the bare form registers each `docs__` paper collection from its first
chunk. A T3 chunk row is shared by every document that holds the text and carries the last
writer's title and `bib_*` (nexus-6pfgb.21), so when a live document holds that chunk its
catalog row supplies the title, author and year; a chunk no live document holds (the
recovery case) is read from its row as before; a first chunk several documents hold names
none of them, so the collection is skipped and reported, not registered under a stranger's
title.

### nx catalog compact — RETIRED (hidden from `--help`)

```
nx catalog compact   # refuses with guidance
```

Retired in 7.0.0 alongside the local JSONL/SQLite catalog it compacted
(catalog-git-DECISION Option C) — the nexus service's Postgres is the sole
catalog authority and needs no client-side compaction. Refuses with
`click.ClickException` and a pointer to that, rather than the uncaught
`NotImplementedError` it used to raise.

### nx catalog sync / pull (retired)

```
nx catalog sync [-m MESSAGE]     # refuses with guidance
nx catalog pull                  # refuses with guidance
```

**Retired in 7.0.0 (catalog-git-DECISION Option C).** The nexus service's
Postgres is the sole catalog authority in every mode — every write already
lands there, so there is nothing to commit, push, or pull. Both verbs remain
as guided refusals (`click.ClickException`, no traceback) so an interactive
caller or old script sees an explanation instead of an uncaught
`NotImplementedError`. (Callers that suppress output, like the session-close
Stop hook's best-effort `|| true` invocation, still exit non-zero silently —
same as before, minus the buried traceback.) The git-backed JSONL durability
layer these verbs served no longer exists.

### nx catalog reconcile

```
nx catalog reconcile [--dry-run]
```

Repairs `document_chunks` manifest gaps left by a persistently-failed manifest-write hook (e.g. the catalog engine-service was briefly unreachable during indexing). A gap is a document with `chunk_count > 0` but fewer manifest rows than that (including zero) — such a document silently drops out of catalog-aware retrieval even though T3 still has its chunks.

A gapped document with NO manifest rows is rebuilt from the T3 chunks in its `physical_collection`, matched by the whole-file `content_hash` recorded on both the document and every one of its chunks, ordered by character/line span, and written by appending; the append sets its `chunk_count` to the number of rows rebuilt. A gapped document that already has some rows is never written into and its `chunk_count` is never changed: a chunk shared with another document carries that document's hash, so the chunks found by hash cannot say which positions are missing. It is marked for re-index instead (its index fence is set to `failed`, listed as a `REINDEX` line), and re-indexing its source rewrites the manifest at the right positions without re-embedding unchanged text. The scope is the whole catalog, so the route depends on how the document was indexed: the next `nx index repo` for a repo file, `nx index pdf` / `md` / `rdr` for a document indexed that way, `nx store put` again under the same collection and title for a note (a note has no source file; it can be gapped with rows only if a producer left its rows short of its `chunk_count`, which the normal writers do not, and nothing else re-indexes it). A rebuilt document that comes out short of its `chunk_count` is written (its `chunk_count` becomes the rows written, so a later pass does not list it again) and marked the same way; one that comes out with more rows than its `chunk_count` is not written, keeps no rows and is listed again until re-indexed. A document whose fence is `indexing` is skipped. A marked document stays `failed` until its source is re-indexed (one outside a run's walk, such as an `--since-head` run or a deleted file, stays marked), and `nx t3 gc` refuses a collection that holds one unless `--allow-incomplete-index-state` is passed. The output lists the first 20 marked documents and a count of the rest. T3 fetches are batched per collection (a paged `$in` over content hashes), and the pass emits a scan header plus per-collection progress lines — on a 21k-document service-mode catalog a full pass takes minutes, not hours. `--dry-run` reports the same counts and lists and writes nothing, fence included.

The summary splits unmatched documents into two classes so real regressions are never buried in expected noise: `N with chunks LOST (real gap)` (the document recorded chunks but T3 no longer has them — investigate) versus `M never-chunked (expected: nothing to rebuild)` (e.g. empty `__init__.py` files that legitimately produced no chunks). A LOST document (no manifest rows, so nothing to rebuild it from) is also marked for re-index, with the same `REINDEX` line and `failed` fence as a gapped document that has rows, and its `LOST` line says `(marked for re-index)` (`would be marked`, with `--dry-run`): no T3 chunk carries its content hash, or the T3 chunks carrying its content hash name no chunk hash, or no content hash or collection is recorded, or its collection does not exist (not in the service's live listing: a collection whose every document is trashed reads as absent). A document with no manifest rows is re-indexed by the next index run that walks its file whether or not it is marked, as long as none of its T3 chunks carries a `doc_id` metadata key (every chunk written since RDR-108 Phase 3); a pre-Phase-3 chunk that still carries one puts the document in the staleness cache, and then the mark is what makes the run re-index it. In every case the mark changes what the fence says, which `nx t3 gc` and the PDF early probe in `nx index repo` read. A LOST document the pass does not mark has `(not marked: <reason>)` on its `LOST` line: a T3 fetch that failed (`the T3 fetch for its chunks failed`), a service error while asking whether the collection exists (`the service could not be asked whether its collection exists`), or a re-read that showed it no longer owes the mark (`a run landed its manifest rows since the pass began`, `its chunk_count is now 0 (a run re-indexed it as empty)`, `an index run is in progress on it (fence 'indexing')`, or `the fence write failed (see the log)`). A never-chunked document is never marked.

`nx index repo` also runs this heal automatically (owner-scoped) after per-file indexing and before orphan GC, so manifest gaps self-repair on the next index without re-embedding. The manual verb remains useful for catalog-wide passes.

Also see the end-of-run summary on `nx index repo`: a persistent manifest-write failure during indexing is now surfaced there (`WARNING: catalog manifest write failed for N document(s)`) with a pointer to this command.

**Manifest write failures vs. identity drops at exit time (RDR-192 Step 3b, nexus-wbfpw.29):** a manifest-write hook EXCEPTION during `nx index repo` (not just a detected write failure) is recorded per document and fails the run — UNLESS the same run's own self-heal pass above actually closed the gap. Confirmation is checked AFTER the whole run (self-heal included) finishes, by reading the catalog manifest back and verifying every chash the failing write was trying to record is now present; a confirmed doc prints an informational `restored by self-heal in this same run — no action needed` line instead. (Round 5 tried comparing self-heal's rebuilt row count against the document's `chunk_count` at self-heal time instead — that reads 0 for a document whose manifest hook raised, since only a successful hook write ever bumps it, so it wrongly confirmed any rebuild including a genuinely partial one; round 6 replaced it with the manifest read-back above.) A merely PARTIAL same-run repair (missing at least one chash the failed write was trying to record) is never treated as confirmed, so the run still fails loud. Manifest-identity drops (a chunk batch indexed with no resolvable catalog document identity) always fail the run — there is no same-run self-heal for this class. Remedies differ by cause: a write failure alone names `nx catalog reconcile`; an identity drop names `nx catalog reconcile`, then `--force` re-index for anything still missing afterward (reconcile can sometimes rebuild an identity-dropped document from an already-registered catalog entry, but not one that never registered at all); a completion refusal names `nx catalog show <tumbler>` or `--force` re-index.

An identity drop whose chunks were **never written** (a file refused for want of a catalog document, above) is the exception to the `nx catalog reconcile` remedy: there is no manifest to rebuild because no chunk exists. The failure message then says to fix the registration failure and re-run the index.

#### Orphan-GC quarantine (soft delete)

The `nx index repo` orphan GC never hard-deletes directly: orphan chunks MOVE to a sibling collection (`quarantine-<origin collection name>`, e.g. `quarantine-code__<owner>__<model>__v<n>`, excluded from every search surface by its prefix), embeddings intact. A chunk moves only after it has been without an owner for 30 days (the engine's reapable(c) grace, RDR-192 Step 8): the clock starts when a manifest change last drops one of its owner rows (or when it was last written, if that is later), so a deleted file's chunks and the old tail of a multi-batch re-index stay in place for 30 days, and a pass over a freshly deleted file quarantines nothing. For 30 days after an engine carrying that change is first deployed nothing that already exists is old enough, so the first cleanups after an upgrade move nothing. If a later heal or re-index references a quarantined chunk again, it is restored automatically. Quarantined chunks expire by the rules under [`nx t3 gc` § Who expires what](#nx-t3-gc): the client expires what it moved once it is older than `NX_GC_QUARANTINE_DAYS` (default `14`), on a later `nx index repo` pass, and the engine reaper expires what it moved on its own retention (see `docs/operations/engine-reaper.md`). `NX_GC_FLOOR_FRACTION` and `NX_GC_FORCE` do not apply to the expiry; they guard `nx t3 gc`'s own move into quarantine. Ordinary mass updates (a large `git pull` superseding much of a repo) quarantine silently and expire quietly — no warnings, no action needed. Every move logs a per-document identity sample. A chunk quarantined wrongly (it has no manifest row, so re-referencing cannot bring it back) is restored by hand with `nx t3 quarantine restore`.

### nx catalog orphans

```
nx catalog orphans --no-links
```

Find catalog entries with zero incoming and outgoing links. Useful for identifying documents that need linking or cleanup.

### nx catalog audit-membership

```
nx catalog audit-membership <COLLECTION>
nx catalog audit-membership <COLLECTION> --json
nx catalog audit-membership <COLLECTION> --canonical-home '/git/ART' --purge-non-canonical --dry-run
nx catalog audit-membership <COLLECTION> --canonical-home '/git/ART' --purge-non-canonical --yes
nx catalog audit-membership --all-collections
nx catalog audit-membership --all-collections --json
```

Detect cross-project source_uri contamination in a single physical_collection. Catalog entries are grouped by their `source_uri` "home" (the first four path segments for `file://` URIs, `<scheme>://<netloc>` otherwise); per-home counts surface multi-root collections that look correct in `nx catalog list` but break aspect extraction (the chunks live under one project's identity, every other-project entry skips with `reason=empty`).

`--all-collections` runs the audit across every physical_collection in the catalog and emits one sorted summary (contaminated first). Use it as a daily or post-release health check to confirm the register-time guard (see [Catalog](catalog.md#cross-project-source_uri-guard-nexus-3e4s-nexus-e7cys)) is preventing new contamination. The sweep is read-only. `--purge-non-canonical` and `--canonical-home` are per-collection contexts and raise a usage error when combined with `--all-collections`.

The sweep is owner-aware: when a collection is owned by exactly one `repo` owner with a known `repo_root`, the dominant source_uri home is cross-checked against that root. A single-home collection whose home does not match the owner's tree is flagged as 100% contaminated with a `[wrong-home]` tag (text mode) and `wrong_home: true` field (JSON mode). Without the owner check, single-home wrong-home collections appear "clean" by majority vote, which was the failure mode that masked ~4,200 wrong-home rows in `code__ART-...` pre-fix.

| Flag | Description |
|------|-------------|
| `COLLECTION` (positional) | Physical collection to audit (e.g. `rdr__ART-8c2e74c0`). Required unless `--all-collections` is set |
| `--all-collections` | Sweep every physical_collection in the catalog and emit a summary report. Read-only |
| `--purge-non-canonical` | Delete entries whose home does not match the canonical one. Use with `--dry-run` first. Per-collection only |
| `--canonical-home SUBSTR` | Override the dominant-home heuristic. Required when the contaminating entries outnumber the legitimate ones (e.g. `--canonical-home '/git/ART'`). Per-collection only |
| `--dry-run` | With `--purge-non-canonical`, preview without writing |
| `--yes` / `-y` | Skip the purge confirmation prompt |
| `--json` | Emit per-home counts as JSON. Works in both single-collection and `--all-collections` modes |

The dominant home (numerical majority) is the default canonical. When dominance is wrong (e.g. ART-lhk1: 140 contaminating nexus URIs vs 105 legitimate ART URIs in `rdr__ART-...`), pass `--canonical-home` with a unique substring of the right home. Deletion is the standard `delete_document` path: soft-tombstoned in the catalog (restorable with `nx catalog restore` until `purge-trash`), links kept.

### nx catalog coverage

```
nx catalog coverage [--owner OWNER_PREFIX]
```

Per content-type report showing what percentage of catalog entries have at least one link. Use `--owner 1.1` to scope to a specific owner prefix.

### nx catalog suggest-links

```
nx catalog suggest-links [--limit N] [--threshold X]
```

`--threshold` is reserved for a future similarity threshold and is unused today.

Find unlinked code-RDR pairs by module name overlap. Read-only — shows potential links without creating them.

### nx catalog links-for-file

```
nx catalog links-for-file FILE_PATH
```

Show all linked documents for a specific file (by relative path). Displays link type and direction.

### nx catalog session-summary

```
nx catalog session-summary [--since HOURS]
```

Show linked RDRs for recently git-modified files. Default: last 24 hours. Useful for understanding design context of files you're working on.

A file path can name more than one catalog document — one file catalogued under two owners is a normal steady state — and every such document is reported, each labelled with its tumbler. Before 7.57.0 only the first was consulted, so this could print "No linked RDRs found" while the links sat on a sibling row.

### nx catalog footnotes

```
nx catalog footnotes FILE.md [FILE2.md ...]
    [--check] [--dry-run] [--to-links] [--refresh] [--style long|short]
```

GH #896 (nexus-sxiay) — the in-place converter the issue actually asked for
(`nx doc render`/`nx doc validate`'s catalog-link resolution, nexus-sevlu,
covers a `.rendered.md` sidecar only; GitHub/GitLab/VS Code preview render
the *source* file, which that half never touches). Converts every
`[label](nx://catalog/<tumbler>)` markdown link IN PLACE in the source file
into a stable GFM footnote marker `[label][^tumbler-<slug>]` — the label
STAYS bracketed, immediately followed by the footnote reference, which is
what makes `--to-links` exact regardless of what precedes or follows a
citation on its line (see the module docstring in
`src/nexus/doc/footnote_converter.py` for why the label must stay
bracketed). Appends or refreshes a `## Footnotes` section at the bottom
with one definition per unique tumbler: title, content type, indexed date
(when available), a working link or `(repo-relative)` label (see
`nx doc render`'s note on link safety — the same `safe_link_target`
helper, same rules), any merge note, and outbound links.

The file is read as STRICT UTF-8 — never a lossy decode — and refused
outright (exit 2, nothing written) if it contains invalid UTF-8 bytes;
writes are ATOMIC (a sibling `.tmp` file, then an atomic rename), so a
crash mid-write can never leave the file half-written.

Idempotent: re-running an already-converted file with an unchanged catalog
state is a byte-for-byte no-op, trailing newline (or its absence) and
CRLF-vs-LF line endings preserved exactly. Once a tumbler has a marker,
that marker NEVER moves or changes on a later run — only the footnote
section's DEFINITION bodies are rewritten when the cited catalog entries
have drifted (a title edit, a merge). Slugs are derived deterministically
from the entry's title (`tumbler-<slugified-title>`, falling back to the
tumbler itself when there is no title), with a numeric suffix on collision
(`tumbler-x`, `tumbler-x-2`, ...). Fenced code blocks, inline backtick code
spans (including double-backtick spans), and 4-space-indented code blocks
are never touched.

GH #896's own acceptance criterion, held literally: a tumbler that does
not resolve means NOTHING is written for that file — not even the parts
that would have converted cleanly. Every failure is still reported as
`file:line: unresolved tumbler <tumbler>` on stderr, and the command exits
1. `--dry-run` always shows the full picture (the diff as if the write had
happened) regardless of any dangling reference.

```
--check         Exit non-zero if the file is not already in current,
                converted form (a dangling reference also counts). Writes
                nothing — for CI / pre-commit.
--dry-run       Print a unified diff of what would change; write nothing.
--to-links      Reverse conversion: expand every footnote marker back into
                its nx://catalog/<tumbler> link and drop the Footnotes
                section. No catalog access needed — the tumbler is read
                back out of the footnote body itself.
--refresh       Only refresh EXISTING footnote bodies against current
                catalog state; add no new markers for links not already
                converted (a brand-new link is left completely untouched
                — never attempted, never reported).
--style TEXT    Footnote body verbosity: 'long' (default: title, content
                type, indexed date, link, outbound links) or 'short'
                (title + tumbler id only).
```

`--check`/`--dry-run`, `--check`/`--to-links`, and `--refresh`/`--to-links`
are each mutually exclusive (exit 2, a usage error) — `--dry-run` combines
with `--to-links` freely, to preview the reverse conversion.

`## Footnotes` is recognized and managed ONLY when every line under it
matches this command's own definition format; a file that already has an
unrelated `## Footnotes` section (hand-written, or from another tool) is
refused outright (exit 2) rather than risked.

```
nx catalog footnotes docs/rdr/rdr-200-example.md
nx catalog footnotes docs/rdr/*.md --check     # CI gate
nx catalog footnotes docs/rdr/rdr-200.md --dry-run
nx catalog footnotes docs/rdr/rdr-200.md --to-links   # reverse
nx catalog footnotes docs/rdr/rdr-200.md --refresh    # bodies only, no new markers
nx catalog footnotes docs/rdr/rdr-200.md --style short
```

### nx catalog sensitive

```
nx catalog sensitive TUMBLER [--json]
nx catalog sensitive --collection C [--json]
nx catalog sensitive --path GLOB [--collection C] [--owner OWNER] [--json]
nx catalog sensitive <target> --clear --reason TEXT
nx catalog list --sensitive [--owner O] [--type T] [-n N] [--offset K] [--json]
```

RDR-243 (see [Sensitive documents](sensitivity.md)). Sets or clears the document sensitivity flag after the document was written. Setting needs no reason; clearing needs `--reason`, and every change writes a row (old, new, reason, actor, time) to the engine's `catalog_sensitivity_changes` table. There is no CLI view of that table yet, and no MCP tool clears the flag.

`TUMBLER` is a dotted tumbler (never a title) and excludes the other options. `--collection C` takes every document in that physical collection. `--path GLOB` is an `fnmatch` pattern on the document's file path (`*` crosses `/`); the engine has no glob, so it reads the catalog, and `--collection` or `--owner` narrows that read first. `--owner` is accepted only with `--path`. A whitespace-only `--collection` is a usage error (exit 2, `--collection is blank; name a physical collection.`), because the engine would read it as no filter and list the tenant.

The verb refuses, before it resolves a target or calls the engine, when the engine does not advertise `catalog_sensitivity_supported` (an engine without the column would drop the flag without an error). A target that matches nothing is an error. A large target is sent in batches of 500; a failure part-way names how many documents changed, and re-running the same command finishes the rest.

`nx catalog list --sensitive` keeps only flagged documents, and `-n`/`--offset` page the matches. Without `--owner` it reads the engine's sensitive list (`GET /v1/catalog/sensitive`, engine-service 0.1.188 or later), in tumbler order, and resolves the tumblers it needs: with no `--type` or `--meta`, only the first `--offset` + `-n` tumblers are asked for and only the page is resolved, so a first page works on a tenant of any size (the route's count is exact and gives the "Next page" line); with `--type` every listed tumbler is resolved and the page is cut from the matches. With `--meta` it asks the metadata route (`GET /v1/catalog/docs/by-meta`) with its `sensitive` clause, which has no cap on the number of sensitive documents. Where the sensitive list cannot answer (a `--type` listing, or a page reaching past its first 10000 on a capped tenant) and the engine has the metadata route, that route answers the page the same way, so those no longer refuse; on an engine without it, the sensitive list's answer and its refusal stand and the refusal also says the by-meta route is missing. It never scans the catalog instead, and it exits non-zero, with a message, in each of these cases: the engine does not advertise the route or answers 404 (`needs an engine with the sensitive list route (engine-service 0.1.188 or later)`); the `GET /version` probe failed, so no capability could be read (`the engine's capabilities could not be read; try again`); the route answers 503 (`the engine could not answer in time`, which also suggests `--owner`); the route fails another way or cannot be reached (`the engine could not be reached or failed`); the answer is not the route's shape (`the engine's sensitive list answer could not be read`); and the list is capped (the tenant has more than 10000 sensitive documents) while the command needs more than its first 10000, that is a `--type` listing or a page reaching past the first 10000, on an engine without the metadata route (the message names `--owner` as the way to narrow). With `--owner` it reads that owner's documents and keeps the flagged ones, as before.

### nx catalog link-generate

```
nx catalog link-generate [--dry-run]
```

**Deprecated alias** for `nx catalog generate-links` (nexus-2297) — prefer
the canonical command below. It delegates in full, so `--dry-run` here gets
the same real preview described there. Use for initial setup or after bulk
imports; normal index runs are incremental.

### nx catalog generate-links

```
nx catalog generate-links [--citations/--no-citations] [--filepath/--no-filepath]
                          [--prose/--no-prose] [--pdf/--no-pdf]
                          [--rdr-dependency/--no-rdr-dependency] [--dry-run] [--sample N]
```

`--dry-run` prints what each generator would create, `--sample N` proposed
links per generator to show under it (default 5).

Auto-generate typed links from metadata cross-matching. Five generators, all
enabled by default: `--citations` (citation links from bibliographic
metadata), `--filepath` (RDR-to-code links by file path), `--prose`
(prose/markdown filepath links), `--pdf` (PDF corpus links) and
`--rdr-dependency` (RDR-to-RDR links from `supersedes` / `superseded_by` /
`parent_rdr` / `related_rdrs` frontmatter).

`--prose` and `--pdf` were reachable at index time but not from this command
until 7.16.4 (nexus-glivh); before that a full pass here understated itself by
103 of its 133 links. Pass `--no-prose` / `--no-pdf` to restore the older,
narrower scope.

`--dry-run` reports what a pass WOULD create — per generator, by link type, by
creator, and source fan-out — and writes nothing. With `--pdf` (the default) it
also reports the stale `same-as` links the write pass would retract
(nexus-h0uy7: a PDF re-indexed with new bytes no longer duplicates the document
it was linked to), a count and up to `--sample` of them, and the total link
count it prints is net of those retractions. The preview runs the SAME
generators through a recording writer rather than a separate preview path, so
it cannot drift from the write path. Counts mean "would create", never "would
attempt": pre-existing links are deduped against and repeated proposals within
a run collapse. A generator that fails to preview reports UNKNOWN, never zero.

Measure before writing. This generator's failure mode is VOLUME — the
implements-heuristic flood had to be disabled engine-side after exactly one
unmeasured pass.

### nx catalog update

```
nx catalog update [TUMBLER] [--title TEXT] [--author TEXT] [--year N] [--corpus TEXT] [--meta JSON] [--meta-unset KEY]... [--source-uri URI] [--file-path PATH] [--alias-of TUMBLER]
nx catalog update TUMBLER [--clear-bib] [--bib-doi DOI] [--bib-year N] [--bib-venue TEXT] [--bib-authors TEXT] [--bib-citation-count N] [--bib-openalex-id ID] [--bib-semantic-scholar-id ID]
nx catalog update --owner PREFIX --corpus TEXT    # batch update all entries under an owner
nx catalog update --search QUERY --corpus TEXT    # batch update all entries matching search
```

Update catalog entry metadata. `TUMBLER` accepts a tumbler or title. Batch mode uses `--owner` or `--search` to update multiple entries at once.

`--source-uri` sets or replaces the catalog identity URI — recovery path for
entries whose DT-URI stamp failed during `nx dt index` (the entry carries
`source_uri=file://…` instead of `x-devonthink-item://<UUID>`), or for
manual reassignment of catalog identity. Validated against the same scheme
allowlist as register-time. **Side effect for `https://` (nexus-0ne1m):**
same bounded, best-effort ETag-capture HEAD request `nx catalog register`
makes (see above) — one attempt, ~5s worst-case bound (connect and read are
separate budgets), `NX_REFERENCE_ETAG_CAPTURE=0` disables it. Refused
outright in combination with `--owner`/`--search`
batch mode: `source_uri` is a per-document identity, and a batch write
would either collide on the engine's live-`source_uri` uniqueness
constraint or fan out one HEAD request per matched document — use
`nx catalog backfill-etags` for bulk ETag capture instead.

`--file-path` sets or replaces the `file_path` column (nexus-y8qtj) —
repoints an entry whose recorded path is dead (moved/renamed on disk)
*without* touching its `source_uri` identity; the two are separate columns
updated independently.

`--alias-of TUMBLER` (nexus-bt8w8) points this entry at its canonical
duplicate. The catalog follows the alias chain on resolve/show, so `nx
catalog show` on the aliased tumbler afterward returns the canonical
entry instead of the duplicate.

**This sets ONLY the alias pointer.** It does NOT move `source_uri` onto
the canonical and does NOT remap the duplicate's links onto it — used by
itself, the duplicate's identity URI stays where it is (which can still
collide with a fresh re-index) and its links keep pointing at the alias
rather than the canonical. **Use `nx catalog merge DUPLICATE CANONICAL`
instead** (see below) for the atomic path that moves `source_uri` and
remaps every link in one transaction — that is the actual recovery path
for a duplicate registration. `--alias-of` is for the rarer case where
the pointer alone is what's wanted, e.g. scripting the same three-step
recipe `merge` now automates. Rejected as a `ClickException` (no
traceback) if the target is not a well-formed tumbler.

`--meta JSON` merges the keys into the entry's metadata; it never removes
one. In THIS command (not in `writer.update(meta=...)`, the MCP
`catalog_update` tool or any other caller, which still merge and store a
null) a top-level key whose value is JSON `null` is deleted (nexus-zir6y),
and `--meta-unset KEY` (repeatable) deletes a key by name, a key that holds a
null left by an earlier `--meta '{"k": null}'` included. A key given a value
in `--meta` and also named in `--meta-unset` is refused. A nested null is
stored as it is. Key removal needs an engine that carries the
`meta_delete_keys` update field: against an older one the command exits with
a message saying the engine must be upgraded (single document: nothing is
written; `--owner`/`--search`: it reports how many updates the engine
refused, or did not land, and the others were written). An engine that has
the field and refuses the value (more than 64 keys, a non-string key) says so
in its own words.

**Correcting a wrong bibliographic match (nexus-zir6y).** When enrichment
matched the wrong paper, its `bib_*` columns describe another document and
`nx enrich bib` skips the row (it holds a backend id). The match also wrote
the matched paper's `author` and `year` onto the catalog row and its
reference list into `meta.references`. One document at a time (the `bib`
flags are refused with `--owner`/`--search`):

- `--bib-doi`, `--bib-year`, `--bib-venue`, `--bib-authors`,
  `--bib-citation-count`, `--bib-openalex-id`, `--bib-semantic-scholar-id`
  set that column and stamp `bib_enriched_at` (not when every value given is
  empty or 0); columns not named keep their value. A DOI is stored without a
  `https://doi.org/` or `doi:` prefix, in lower case. `--bib-year 0` unsets
  the year.
- `--clear-bib` empties all eight `bib_*` columns, the backend ids and
  `bib_enriched_at` included, and removes `meta.references` (references you
  supply with `--meta '{"references": [...]}'` in the same command are set:
  the removal runs first). With `--bib-*`
  flags it clears first and then sets those, so the wrong paper's other
  columns do not survive a partial correction. Reset the `author` and `year`
  the match overwrote with the existing `--author` and `--year`.
- Both also remove the `bib_*` keys that indexers before RDR-236 Phase 4
  Step 1 left on the T3 chunk rows the entry alone holds (a chunk another
  document also holds is left as it is). Those keys would send a cleared
  entry to `--backfill-catalog`, which copies the wrong id back. A T3 or
  catalog failure after the row is written exits non-zero and says to run the
  command again; it is idempotent.
- `--bib-*` and `--clear-bib` work on today's engine; only the removal of
  `meta.references` (and `--meta-unset`) needs `meta_delete_keys`. On an older
  engine `--clear-bib` writes everything else and says `meta.references` was
  left; run `--meta-unset references` after the engine is upgraded.

**What survives a later `nx enrich bib`.** That verb runs per COLLECTION: it
looks up every document of the collection whose row holds no id for the
chosen backend (`--limit` and `--delay` apply), by a DOI found in the
document's chunk text (OpenAlex or `--source dt`) or by title. It never uses
`bib_doi`, and there is no per-document run. A hand-set correction therefore
survives it only when the row carries a backend id: give `--bib-openalex-id`
(for `--source openalex`) or `--bib-semantic-scholar-id` (for `--source s2`)
beside the other values. Without one the row reads as un-enriched and the
next run overwrites the values, `author` and `year` included. `--clear-bib`
alone is the way to ask for a fresh lookup.

```
# 1.12.304 (Grossberg and Williamson 2001), no backend id known: the values
# hold until the next `nx enrich bib art-papers` run, which looks the paper
# up again; add --bib-openalex-id W... once its OpenAlex id is known.
nx catalog update 1.12.304 --clear-bib --author "Grossberg, S.; Williamson, J. R." --year 2001 \
    --bib-doi 10.1093/cercor/11.1.37 --bib-year 2001 --bib-venue "Cerebral Cortex" \
    --bib-authors "Grossberg, S.; Williamson, J. R."
# once the engine carries meta_delete_keys: the six null keys a failed --meta workaround left
nx catalog update 1.12.304 --meta-unset bib_doi --meta-unset bib_year --meta-unset bib_venue \
    --meta-unset bib_authors --meta-unset bib_openalex_id --meta-unset bib_citation_count
```

### nx catalog merge

```
nx catalog merge DUPLICATE CANONICAL [--force]
```

Collapse `DUPLICATE` into `CANONICAL` in ONE engine transaction
(nexus-z4rpi) — the atomic replacement for `--alias-of`'s manual recipe of
three separate `nx catalog update` calls (`--source-uri ''` on the
duplicate, `--source-uri` on the canonical, `--alias-of` on the duplicate),
which `ux_catalog_documents_live_source_uri` forces apart and which a
failure between any two calls could tear — leaving a document with no
identity, or two live rows both claiming the same document with no alias
between them.

The engine moves `source_uri` from `DUPLICATE` onto `CANONICAL` only when
`CANONICAL` currently lacks a durable one; either way `DUPLICATE`'s own
`source_uri` is unconditionally freed. `DUPLICATE`'s `alias_of` is then set
to `CANONICAL` — either the whole thing lands or nothing does.

Also remaps every catalog link touching `DUPLICATE` onto `CANONICAL`, in
the same transaction — a merge that moved identity but stranded the link
graph would be only half a merge. A link is renamed in place; a link whose
rewrite would collide with one already on `CANONICAL` is collapsed into it
(the same co-discovery metadata fold `nx catalog link` performs when a
link already exists — the surviving link keeps its original creator, the
other's creator folds into its `co_discovered_by`); a link the rewrite
would turn into a self-link (e.g. a pre-existing `DUPLICATE`↔`CANONICAL`
edge) is dropped rather than written. The command reports
`links_remapped`, `links_collapsed`, and `links_dropped` alongside
`source_uri_moved`.

Refuses, with a clean error and no traceback, on: a self-merge; either
tumbler not found (including one belonging to a different tenant, which
reads identically to "not found" under RLS); a `DUPLICATE` already aliased
to some OTHER canonical (settle that alias first); or a merge that would
close an alias cycle.

The merge moves identity and links, never chunks or the collection
(nexus-bivz3.27). When `DUPLICATE` holds chunks and `CANONICAL` holds none,
the merged document would read as having no chunks, so the command refuses
and suggests merging the other way; `--force` merges anyway. Every merge
prints both chunk counts (`chunks: duplicate N, canonical M`).

### nx catalog gc

```
nx catalog gc                          # report-only (default is --dry-run)
nx catalog gc --no-dry-run --confirm   # actually delete
```

Remove orphan catalog entries (entries with `miss_count >= 2`, i.e. missed in 2 consecutive index runs; a complete `nx index repo` run from the main checkout already retires a file that is gone from the repository in one run, GH #1610). Double-gated like `nx t3 gc`: report-only by default; both `--no-dry-run` AND `--confirm` are required to actually delete — `--no-dry-run` alone silently makes no changes (nexus-tnz3: 4.29.1 inverted the default so a forgotten flag no longer silently destroys entries). **Not reversible in-product**: the pre-delete JSONL backup snapshots died with the local catalog in 7.0.0 (nexus-i711w).

### nx catalog list-backups / vacuum-backups (removed)

Removed in 7.0.0 (nexus-i711w) together with the RDR-106 pre-delete JSONL
snapshot machinery: snapshots were written by the LOCAL catalog, which no
longer exists. Historical snapshots under
`$NEXUS_CONFIG_DIR/catalog/.deleted-backups/` remain plain JSONL you can
inspect by hand. Treat the destructive catalog verbs (`delete`, `gc`,
`prune-stale`, `link-bulk-delete`) as **not reversible in-product**.

### nx catalog remediate-paths

```
nx catalog remediate-paths SOURCE_DIR [--dry-run] [--collection NAME] [--owner PREFIX]
                           [--prefer-deepest] [--mark-missing] [--extensions LIST] [--rdr-prefix-mode]
```

Repair catalog entries whose `file_path` is a bare basename or points at a file that no longer exists on disk. Walks `SOURCE_DIR`, indexes files by basename (default extensions `.pdf,.md,.markdown`; `--extensions '*'` matches everything), and updates each remediable entry to the absolute path of its unique basename match. Use after moving PDFs from `~/Downloads` into a papers archive, or any time the original ingest paths went away.

- Entries whose `meta` carries a `devonthink_uri` are resolved via DEVONthink first (macOS only); DT's answer is authoritative when the reported path exists.
- Multiple basename matches are ambiguous and skipped by default; `--prefer-deepest` breaks ties by longest path.
- `--rdr-prefix-mode` adds a fallback for RDRs renamed end-to-end: when basename match fails, match by the durable `rdr-NNN-` prefix instead.
- `--mark-missing` sets `meta.status='missing'` on entries with no candidate, so `nx catalog gc` can sweep them.

A whitespace-only `--collection` is a usage error (exit 2, `--collection is blank; name a physical collection.`); an omitted one means no collection filter.

Idempotent: re-running on the same `SOURCE_DIR` is a no-op once entries are resolved. Empty-`file_path` entries (MCP-stored knowledge with no source file) are never touched.

### nx catalog prune-stale

```
nx catalog prune-stale [--collection NAME] [--owner PREFIX] [--source-dir DIR] [--dry-run/--no-dry-run] [--confirm]
```

Drop catalog entries whose `file_path` is missing on disk. This is the supported stale-content sweep: `nx t3 prune-stale` was retired in 7.0.0 (nexus-bm8dd), and this verb followed by `nx t3 gc` replaces it. Pairs naturally with `remediate-paths`: run the remediator first to repair what's recoverable, then prune the rest. Default is report-only; both `--no-dry-run` AND `--confirm` are required to delete. **Not reversible in-product** (the pre-delete snapshots died with the local catalog, 7.0.0/nexus-i711w).

A whitespace-only `--collection` is a usage error (exit 2, `--collection is blank; name a physical collection.`).

Never deleted: entries with empty `file_path` (MCP-stored), basename-only paths (remediable, not stale), paths that exist, relative-path entries whose owner has no `repo_root` (presence cannot be verified; repair the owner first), entries whose owner's `repo_root` is not a directory on this machine (a cloud clone, another machine, or a deleted checkout; reported as a separate skip count), absolute paths under an owner with no `repo_root` whose parent directory is not on this machine, and, when `--source-dir` is set with `--rdr-prefix-skip` (the default; `--no-rdr-prefix-skip` disables it), RDR entries whose `rdr-NNN-` prefix matches a file under the source dir (a plausible rename; prefer remediation over destructive prune). Relative paths are resolved against the owner's `repo_root`, not the cwd (nexus-6ims).

### nx catalog link-density

```
nx catalog link-density [--by-collection/--no-by-collection] [--sample N] [--depth N] [--threshold N]
```

Per-collection report of outgoing-link counts at the depth-N BFS frontier (default depth 2). For each `physical_collection`, samples up to `--sample` seed tumblers (default 50, capped to keep latency bounded) and runs a depth-`--depth` BFS from each. Output: one row per collection with `frontier_p50`, `frontier_p90`, and the set of `link_types` that fired during traversal. Introduced 4.18.0 (RDR-097, `nexus-8el5`) as observability for the hybrid retrieval plan: a collection with median frontier below `--threshold` (default 3) is flagged as a poor candidate for `hybrid-factual-lookup` — graph traversal adds latency with little recall gain there, and vector-only retrieval is the better choice. `--by-collection` is the only implemented mode today; `--no-by-collection` prints a "not yet implemented" message (the flag exists as a stable placeholder for a future global rollup). The CLI is observability only; it does not auto-rewrite plans. No `--json` output.

### nx catalog list / stats / owners / delete

```
nx catalog list [--owner PREFIX_OR_NAME] [--type TEXT] [--meta KEY=VALUE]... [-n/--limit N] [--offset N] [--json]
```

| Flag | Description |
|------|-------------|
| `--owner` | Filter to one owner. Accepts a dotted tumbler (`1.2`) or an owner name (resolved via catalog lookup); a name shared by a repo and a curator owner resolves to the repo (GH #1544); any other shared name raises a clean error naming the candidates |
| `--type` | Filter to a `content_type` (e.g. `code`, `rdr`, `knowledge`) |
| `--meta KEY=VALUE` | Keep the documents whose own catalog `meta` has `KEY` equal to `VALUE`; repeatable, all must match (nexus-6pfgb.16). A boolean compares as `true` / `false`. An absent key matches nothing (absent is unknown), except `extraction_source`, which is `file` when absent. Without `--owner` the engine's metadata route (`GET /v1/catalog/docs/by-meta`) answers one page at a time with an exact count, so `--limit` is the page and an engine without the route is an error naming it, never a scan (nexus-uwggq.2.14); with `--owner` the owner's documents are read and filtered here. The audit forms: `--meta quality_gate_overridden=true`, `--meta extraction_method=mineru` |
| `-n`, `--limit` | Page size. Default `50`. **Server-side cap (nexus-xoimv)** — the underlying query is limited at the source, not truncated client-side after a full fetch |
| `--offset` | Skip this many entries (pagination) |
| `--json` | Emit entries as a JSON array instead of text rows |

The `Next page: --offset N` hint printed when more rows exist means "more entries exist beyond this page," not a total count — `--limit` bounds what the server returns, so the total catalog size is not implied by a single page.

`stats`, `owners`, and `delete` remain standard catalog management. Run `nx catalog COMMAND --help` for details.

### nx catalog owners --census

```
nx catalog owners [--include-deactivated] [--json]
nx catalog owners --census [--include-deactivated] [--json]
nx catalog owners --census --execute deactivate [--no-dry-run] [--confirm]
nx catalog owners --execute reactivate --owner <tumbler_prefix> [--no-dry-run] [--confirm]
nx catalog owners --execute move --document <tumbler> --new-path <file> [--no-dry-run] [--confirm]
nx catalog owners --execute move --owner <prefix> --new-root <dir> [--no-dry-run] [--confirm]
```

Read-only classification of every registered repo owner's on-disk `repo_root` (nexus-7kl32): `healthy` (root exists, has content), `path_vanished` (root does not exist at all — the bench-index-sandbox / throwaway-probe-checkout / stale-worktree debris population), `path_exists_empty` (root is still there but has been emptied out), `not_a_repository` (root is a directory with content, but neither it nor any ancestor holds a `.git` entry and no immediate child is a git directory, so the parent of a bare repository with worktrees or of a `--separate-git-dir` git dir stays `healthy`: an index run pointed at a directory of repositories instead of one of them, nexus-0rjbm), or `unreadable` (existence/contents could not be confirmed, e.g. a permission error — deliberately never folded into `healthy`, same honesty principle as `nx doctor`'s git-hooks fix below). Owners with no `repo_root` set are reported separately and excluded from all five buckets. Since round 3 (T2 21467), classification only ever runs against the CURRENTLY ACTIVE owner set — deactivated owners are excluded from these buckets on every pass (they were already handled) and, if `--include-deactivated` is not passed, only a hidden-count hint is printed. The classification call itself now always fetches the full (active + deactivated) set in one round trip, both to support `--include-deactivated` and to compute the engine-capability signal below without a second call.

`--execute deactivate` (nexus-cw262) is the mutation arm: it soft-deletes (`catalog_owners.deactivated_at`) the `path_vanished` and `not_a_repository` owners that also have **zero live documents attached** (corroborated via a `by_owner` lookup per candidate — a transiently-unmounted path with real, still-queryable documents is excluded with a named reason, never silently deactivated; this corroboration adds one `by_owner` call per candidate to the census, so a run with a large dead-owner population is proportionally slower than the pre-cw262 census-only pass — a deliberate cost for the correctness it buys). `path_exists_empty` and `unreadable` owners are NEVER mutation-eligible, regardless of flags. Requires `--census`; double-gated exactly like `nx catalog reconcile-stale` — a bare `--execute deactivate` (or `--no-dry-run` alone) reports only, and only `--no-dry-run --confirm` together actually deactivate. `--json` cannot be combined with `--execute`.

Immediately before EACH write, the execute loop RE-VERIFIES that specific owner's eligibility (path re-classified into the bucket it was a candidate in, `by_owner` re-counted as zero) — the same "classification invariant re-check" discipline `nx catalog reconcile-stale`'s tombstone arm uses. An owner whose state changed between the census pass and its turn in the write loop (a long candidate list, a path that remounted, a document that got registered in the interim) is skipped with a named reason, never deactivated on stale evidence.

**THE RESIDUAL.** `catalog_owners` carries no `created_at`/`updated_at` column, so a genuinely healthy but transiently-unmounted owner (a network volume, an external drive, a container mount that is simply not attached right now) with zero currently-registered documents is **wire-indistinguishable** from actual debris — both read `path_vanished` + `doc_count=0`. This cannot be closed by more corroboration signal (there is no timestamp to age-gate against); it is bounded and made honest instead: every eligible candidate row states the residual explicitly in both the human report and `--json`'s `mutation_eligible[].residual_note`; deactivation is reversible (see `--execute reactivate` below, plus the automatic reactivate-on-reregister); and `--include-deactivated` keeps deactivated owners auditable rather than silently gone. A `not_a_repository` candidate carries its own residual: with zero documents it cannot be told apart from a repository whose `.git` is temporarily absent, or from an unmounted mount point with stray files left in it, and the same undo applies.

`--execute reactivate --owner <tumbler_prefix>` (nexus-cw262 round 3) is the undo affordance: it clears `deactivated_at` for ONE named owner. No `--census` needed — pass the exact target and the same `--no-dry-run --confirm` double-gate. This is the manual-recovery path alongside the automatic one: any live re-registration of the same owner (e.g. `nx index repo` on a remounted/re-cloned path) clears the flag automatically too, with no separate command needed — `--execute reactivate` exists for the case where re-registration isn't the fastest fix (the path is still down, or Hal just wants to undo a batch deactivate immediately).

`--include-deactivated` (nexus-cw262 round 3) surfaces owners that were deactivated — a past `--execute deactivate` is not a silent permanent exclusion; it is auditable state. Works on both `nx catalog owners` (plain listing) and `--census`.

`--census` also reports, for each owner with a root, `docs_outside_root` (RDR-254, [Move hints](#move-hints)): `true` when the owner's first page of documents (200, one request per owner, never a second page) holds a document the owner move would rewrite (a root-derived `source_uri` that differs from the one a fresh registration at the owner's root gives), `false` when not, `null` (unknown) when the page could not be read or every entry on it was malformed. It sits beside the root class and is not one: it is not a census class, and it never makes an owner deactivate-eligible. A flagged `healthy` owner's row carries `move_command`, the owner move (a dry run) with its own root; a flagged owner of another class (`not_a_repository`, `path_exists_empty`, `unreadable`) keeps the flag and gets no command, since `--execute move --owner` accepts only a root inside a git work tree. The human report lists the flagged owners under "Documents outside their root". Each `path_vanished` row carries `move_command` with a `<new root>` placeholder, beside the deactivate arm it already has. The move lines appear only when the engine reports the move routes; the flag is reported either way, so on an engine without the routes the census still makes one `/list` request per owner with a root, which costs time on a tenant with many owners and buys no command there.

The mutation arm's availability depends on which engine build the tenant is connected to. `nx catalog owners --census`'s `--json` output reports `mutation_status` as `"available"`, `"unavailable"` (the connected engine confirmed NOT to carry the nexus-cw262 owner-deactivate route — e.g. the live cloud engine before its next tag deploys), or `"unknown"` (no owners to read the signal from either way). The human report and `nx doctor`'s git-hooks fix_suggestion word themselves accordingly — neither ever claims `--execute deactivate` works against an engine confirmed not to support it.

`nx doctor`'s git-hooks check (a `path_vanished`/`path_exists_empty` owner used to render there as a signal-free `ok=True` "could not check") points a dead CATALOG owner, and a catalog owner whose root is not a git repository, at this verb's `--execute deactivate` arm, capability-qualified as above — but a dead owner registered only in the legacy `repos.json` file is invisible to this census (catalog owners only); doctor's suggestion for that case is to edit `repos.json` directly instead.

### nx catalog owners --execute move

```
nx catalog owners --execute move --document <tumbler> --new-path <file> [--no-dry-run] [--confirm]
nx catalog owners --execute move --owner <prefix> --new-root <dir> [--no-dry-run] [--confirm]
```

Keeps an identity when a path moves (RDR-254, GH #1571). A curator document's identity is its path, so a PDF or markdown file that moved and was indexed again from its new path is a second document there, and the first keeps its dead path, its links and its aspects. `--document` works on curator-owned documents only (a repo-owned document moves with its owner), and `--owner` on repo owners only; the engine refuses the other kind. `--document` re-points the old document at the file's new path and absorbs the row already registered there: the old tumbler survives, the new row is trashed, and its links, aspect rows and highlights move onto the survivor. `--owner` does the same for a repository that moved: it re-roots the repo owner at the new directory, folds an owner already registered at the new root into it, and rewrites its documents' `source_uri` to the new root.

A dry run by default, double-gated like the other `owners` mutation arms: it writes only with `--no-dry-run --confirm`, and `--no-dry-run` alone reports. The dry run runs the engine's own transaction and rolls it back, so its counts are the counts the write reports. The report lists the counts the engine answers, one per line: `repointed`, `absorbed (trashed)`, `trashed (folded owner's rows with no counterpart)` (an owner move only), `skipped`, `unchanged`, `aspect rows rewritten`, `aspect rows deleted`, `highlight rows rewritten`, `highlight rows deleted`, `links remapped`, `links collapsed`, `links dropped` and, for `--owner`, `owners folded`; every absorbed document by tumbler, and ends with the exact command that writes, its paths shell-quoted.

The new path must exist: `--new-path` is a file, `--new-root` a directory inside a git work tree. The document's new identity is spelled the way `nx index pdf` and `nx index md` spell it (the resolved absolute path and the raw `file://<abspath>`), so a later index of the file finds the moved row. The owner's new root is the main repository's path and its hash, as `nx index repo` registers them, so a worktree of the repository names the repository. A refusal from the engine (a document that does not exist or is trashed, another live row already holding a target path, a curator owner, a deactivated owner) leaves nothing written.

The engine must carry the move routes (`catalog_move_supported` on `GET /version`); an engine that does not, or whose answer cannot be read, is refused before any move route is called; the refusal names the minimum engine, engine-service-v0.1.199.

A sensitive document keeps its flag through a move. A deny rule you wrote against its old path (a client permission rule or a hook that names the file) does not follow it: update the rule for the new path. The deny decisions the client derives from the catalog (the sensitive-file checks that read the flagged documents) follow the catalog, so they name the new path after the move.

A failed write says what is known. A 400 or 409 from the engine means nothing was written. Any other failure (a 5xx, a gateway or edge answer, a timeout or lost connection after the request went out) leaves the outcome unknown: the command says so and tells you to re-run it as a dry run, which is safe, to see what is left to move. The write is never resent automatically.

#### Move hints

Index runs print one line naming the move command when the catalog shows the signs of a move (RDR-254 Phase 3). A hint detects and never acts: it writes nothing, it is always the command's dry-run form (never `--no-dry-run --confirm`), its paths are shell-quoted, and it is printed only when the engine reports the move routes, so a client never prints a command its engine refuses. Every catalog read a hint makes is advisory: a refused or failed read, a timeout or an engine without the metadata route drops the hint, logs it, and leaves the exit code as it was. The reads are bounded: the curator hint asks about at most 50 files per run (a `--dir` batch included), spends at most 30 seconds in its own catalog queries, summed over the run, reads each owner's kind once, and after its first failed read asks about no more files for the rest of the run. The 30 seconds count only the time inside those queries: extraction, chunking and embedding before the first file is written, and the time between the files of a `--dir` batch, do not spend them. When a run's hint did not check every file (the cap, the budget, or a failed read), its hints end with one note, `move hints checked for N of M files; run nx index pdf --force on a moved file to check it again`; the note is not a command. The renamed-repository hint has its own 30 seconds, counted from when it starts.

**A moved curator file (`nx index pdf`, `nx index md`).** The run that registers the file at its new path asks the metadata route for live documents with the same `meta.content_hash` under the same curator owner, and prints `nx catalog owners --execute move --document <old tumbler> --new-path <new path>` for each one whose file is absent on this machine (a copy whose original is still on disk is two documents, not a move; an alias row and an in-repo markdown file get none). The line is the last line of the run's output; a run that ends with an error message (a `--dir` batch that reports `N of M failed`) prints the hints of the files it did write before that message, because the hint is not repeated on a later run. It prints on a run that writes the document, which includes the one that creates the duplicate; an unchanged file re-indexed later returns at the staleness check before any writer and prints nothing and asks nothing (the hint is not repeated on every run). The documented command repairs the duplicate at any time.

"Absent on this machine" is read as "moved": a row whose file lives on another machine that shares the catalog, or on a volume that is not mounted, can be named too. The line is a dry run only, so the report shows what it would do before anything is written.

A document indexed by a client older than v7.95.0 (before 2026-11-03) and not indexed since carries no `meta.content_hash`, so the hint cannot see it. Before a planned move of such a file, run `nx index pdf --force` (or `md`) on it once; the hint then works. For a file that already moved, the old row can no longer be stamped: find its tumbler with `nx catalog search '<file name>'` (`nx search` prints paths, not tumblers) and run the document move by hand. Every single-file writer stamps the hash, including a document large enough for the batched writer; only the repository indexers' oversize writer does not, and it never writes a curator document.

**A moved repository (`nx index repo`).** Two hints read the catalog's durable state at the end of every `nx index repo`, just before `Done.`, so each repeats on every run until the move is made or the old owner is deactivated, and neither depends on catching the moment of registration.

- *Documents outside their root.* The run reads the first page (200) of the repository owner's documents and counts the ones the owner move would rewrite: a root-derived `source_uri` (a `file://` URI that ends in its relative `file_path`) that differs from the one a fresh registration at the repository root gives (the same rule as the engine's, pinned by a parity test; a Windows-shaped root derives nothing, as on the engine, so such a repository is never flagged). When any do, it prints `nx catalog owners --execute move --owner <prefix> --new-root <repo root>`. This is the same-name move after registration re-rooted the owner row and left its documents naming the old root.
- *Renamed repository.* When another repo owner's recorded root is gone on this machine (`path_vanished`, active owners only), the run takes the repository's first 20 documents (in tumbler order, from that same first page) that carry `meta.content_hash`, asks the metadata route once per hash, and counts, per vanished owner, the hashes that also sit on a live row under it. An owner that matches at least half of the hashes asked, and at least two of them, prints `nx catalog owners --execute move --owner <old prefix> --new-root <repo root>`; when several qualify each prints, the highest match count first and ties in tumbler order (`1.9` before `1.10`). If the 30-second budget runs out part way, the hashes not yet asked are dropped and the owners are judged on those asked. A document with no `meta.content_hash` is not counted, and a repository with fewer than two such documents prints nothing. The 20, the half and the two are starting values, tuned on a real renamed repository.

Each repository hint is read independently: one that cannot be read is dropped alone.

### nx catalog backfill-owner-id (removed)

Removed in 7.0.0 (nexus-i711w). The one-time RDR-137 P1.5a migration wrote
through a raw SQLite handle on the local catalog, which no longer exists;
it already refused in service mode, now the only mode.

### nx catalog collections-census

```
nx catalog collections-census [--tenant-label TEXT] [--json]
```

Read-only census of this tenant's `catalog_collections` rows against their names (RDR-229 P1.2, nexus-p2m1x.2). One read of the registry (every lifecycle state), no write, no catalog walk. Counts: row versus name for `content_type`, `embedding_model` and `model_version` on each live row whose name parses (a `quarantine-` row against the name it quarantines), with `owner_id` differences in a separate bucket and `lifecycle_state` checked against the `quarantine-` prefix on every live row; live names held by more than one live row (what a partial UNIQUE on live `(tenant_id, name)` would refuse); live `(content_type, owner_id, embedding_model)` tuples with more than one candidate row (the `legacy_grandfathered` filter this once also counted went with its column, RDR-229 P4.2), and those tied at the top version; live names matching `^c[0-9]+$`; and tombstones whose `superseded_by` names no row. Run it once per tenant and store the `--json` report.

| Flag | Description |
|------|-------------|
| `--tenant-label TEXT` | Name the tenant in the report (not sent anywhere) |
| `--json` | Print the whole report as JSON instead of counts and the first rows of each list |

### nx catalog backfill-source-uri

```
nx catalog backfill-source-uri [--apply] [--json]
```

Re-derives `chroma://` catalog `source_uri` values for filesystem-backed collections (nexus-poigc). A note's identity is `nx-note://` (RDR-231; the store_put-origin marker for `knowledge__` documents minted via `nx store put` / MCP `store_put`, see `_STORE_PUT_URI_PREFIX` in `commands/catalog_cmds/reconcile_stale.py`) and is left alone by this verb; the retired `chroma://` spelling of it is residue the engine rewrites. It ONLY rewrites rows whose physical collection routes to `file://` in `nexus.aspect_readers.uri_for` (the `rdr__`/`docs__`/`code__` prefixes): those rows carry a `chroma://` identity solely because an older `uri_for` build minted it before those prefixes routed to `file://` — migration residue, not a legitimate origin marker.

For each candidate, parses the path component out of the stored `chroma://<collection>/<path>` URI and re-derives through the CURRENT `uri_for(collection, path)`. Refuses (reports, never writes) a row whose parsed path is not absolute — there is no `repo_root` to anchor a relative one at backfill time, and this verb never guesses at one. Always prints a per-collection census of every `chroma://` row first — candidates (file-routed) vs. store_put-origin markers (left alone) — regardless of `--apply`.

| Flag | Description |
|------|-------------|
| `--apply` | Perform the rewrite (default: dry-run report only) |
| `--json` | Emit JSON instead of the human-readable report |

### nx catalog repair-note-uris

```
nx catalog repair-note-uris [--apply] [--merge] [--json] [--sample N] [--batch-size N] [--ledger PATH]
```

Repairs note `source_uri` values that name a collection the note no longer lives in (nexus-bivz3.24, RDR-231 critique Issue 7). A note moved by a re-home, a collection update or a rename before RDR-231 step 4 keeps `nx-note://X/t` on a row living in `Y`; the `chroma://` to `nx-note://` backfill changed only the scheme, so the row is still stale and a re-put under `Y` mints a duplicate. The census and the rewrite run in the engine (`POST /v1/catalog/note_uri_repair`, one tenant, one SQL census), and the verb needs an engine that has the route (an older one answers with a named refusal). Dry run by default; the census is always printed.

Classes of live note row whose URI collection differs from `physical_collection`:

- **rewrite candidates**: no other live row holds `nx-note://<physical collection>/<title>`, and no other stale row rewrites onto it. `--apply` rewrites the catalog row, its `document_aspects` row and its `document_highlights` row in ONE transaction, each by its own value (a legacy `chroma://` spelling comes out as `nx-note://`). A twin that appears while it runs is a 409 naming the holder, with nothing written for that batch.
- **merge candidates**: a live twin holds the target in either spelling (`twin`), or two stale rows would rewrite onto one URI (`sibling`). Listed by the plain verb and merged only by `--merge` (below): `POST /v1/catalog/merge` moves neither chunks, aspects nor highlights, so the row that holds the chunks survives. Each entry carries what a choosing rule reads: `chunk_count`, `indexed_at`, `has_aspects`, `has_highlights`, and the twin's under a `twin_` prefix.
- **refused**: a row not proven to be a note in a note collection. The proof is the collection's registry `content_type`, read from its row and never from its name: only `knowledge` qualifies. Reasons: `malformed` (blank physical collection, or a URI with no title part), `unregistered_collection` (no registry row), `file_routed_collection` (content type docs, rdr or code, where a note URI reads as residue) and `unproven_content_type` (any other type, such as `unknown` or a quarantine type). Reported, never rewritten.
- **tombstoned**: stale rows with `deleted_at` set. Counted, never rewritten: only live rows can mint a duplicate. A restore makes one live again, so a restored stale tombstone appears in the next census as a rewrite or merge candidate.
- **`nxexp://` export copies**: census only, by scope. The inner collection of `nxexp://<target>/<note uri>` names the export's source by design, so it is not stale; the census counts the copies whose `<target>` is no longer the collection they live in. That count grows with every rename and re-home, because the move paths skip `nxexp://` values (`NoteUri.moveTo`); a re-import into the new collection then misses the copy and mints another. Repairing it needs its own rule and is a follow-on.

`--apply` runs the census, rewrites in batches of `--batch-size` until no rewrite candidate is left, then prints the census again. A chain (a stale row whose target is held by another stale row) needs a second pass once the first has moved, so it re-censuses and goes round again while candidates remain, up to `ceil(rewrite candidates / batch size) + 10` batches (the slack covers chains up to ten deep). It stops with exit 1 if a batch rewrites nothing while candidates remain, at that cap, and on a 409.

**The ledger is the only undo record.** `--apply` writes one JSON line per row changed, in all three tables (`catalog_documents` keyed by tumbler, `document_aspects` and `document_highlights` by row id, with `doc_id`), each with `old_uri` and `new_uri` and its `batch`, flushed to disk after every batch before the next is asked for. Default file: `nx-note-uri-repair-<UTC timestamp>.jsonl` in the working directory; an existing file is appended to, and a new one is created owner-only (it names every rewritten note's title). A response lost to a timeout can leave one batch rewritten with no ledger lines: the engine keeps no other record of the old URIs, so that batch cannot be undone from the ledger; the timeout message says so. A later census shows its rows as already in their own collection, so re-running is safe. If the engine returns a batch whose ledger is unusable, the batch has still committed: the raw report is saved beside the ledger as `<ledger>.rejected` and the run stops.

**The merge pass (`--merge`).** Sam's ruling (RDR-231 Decision 6): chunks decide, because `POST /v1/catalog/merge` moves no chunks, aspects or highlights. "Holds chunks" is `catalog_documents.chunk_count`, the column `nx catalog merge` reads for its bivz3.27 refusal; it is not a manifest recount (`nx catalog verify` recounts). For a stale row S and the live twin W holding its target, W wins by default; S wins only if S holds chunks and W holds none, or both hold chunks and S's `indexed_at` is strictly newer (a missing one is the oldest); ties go to W. Stale rows that would rewrite onto one URI are ranked by the same key, a tie going to the lowest tumbler; the others merge into the winner. A twin shared by two stale rows is one group.

- W wins: `merge(S -> W)`, one request. W keeps its URI; S's becomes `''` and S leaves the census for good.
- S wins: S's stale losers are merged into it first, the twin W is merged last, then S alone is rewritten at once. The window is real: between W's merge and the rewrite S holds its old URI and nothing holds the new one, so a re-put under the new collection inside it mints a third row. With W merged last it is one request long, and a refused or failed earlier merge leaves W in place (it keeps the URI) and S unrewritten. A run that stops inside the window (the rewrite refused, or the connection dropped) is finished by `nx catalog repair-note-uris --apply`, which rewrites S, now a plain rewrite candidate.
- The census can be a round old, so the pass reads both rows' `chunk_count` again just before each merge and refuses, without a call, a pair whose loser holds chunks while the winner holds none.
- The loser's aspects and highlights stay behind the alias; nothing moves them, and no aspect read follows `alias_of`. So do its chunks and meta (tags, ttl): when both rows hold chunks, the loser's chunks stay under its tumbler and its tags and ttl are not carried to the winner.
- A refused merge (self, not found, already aliased, cycle) is reported for that pair and the run goes on; a pair is tried once. Any other engine error, or a request that got no answer (timeout, refused or dropped connection: it may have been applied), stops the run with the ledger written. There is no `--force`. `--sample` and `--batch-size` do not apply with `--merge`.
- `--merge` is a dry run (each group's winner and why). `--merge --apply` merges in rounds of up to 500 listed pairs, prints the census first and after, and writes the ledger. Plain rewrite candidates are left to `--apply` alone.
- The ledger (`--ledger PATH`, owner-only) has, per pair, a `merge-intent` line written before the request (the loser's URI before, the only copy a lost response would take), then a `merge` line (`winner`, `loser`, `loser_uri_before`, `loser_uri_after`, `rule`, `outcome`, `detail`, `links_remapped`, `rewrite_needed`), then for a stale winner a `rewrite-intent` line, `rewrite` lines (the rows changed, as for `--apply`) and a `rewrite-result` line saying whether the rewrite followed. The rewrite counts as followed only when the engine's ledger names the winner's row; a response that names another row or cannot be read (the request may have committed) is kept raw in the `rewrite-result` line and stops the run. A merge is undone by restoring the loser's URI and clearing its `alias_of`; the ledger records the links remapped as counts only.

| Flag | Description |
|------|-------------|
| `--apply` | Perform the rewrite (default: dry-run census only) |
| `--json` | Emit JSON: the engine's report, or with `--apply` `{before, rewritten, batches, ledger, after}` |
| `--sample N` | Example rows listed per class (0 to 500, default 20). The counts are never capped |
| `--batch-size N` | Rewrite candidates one engine transaction rewrites (1 to 5000, default 1000) |
| `--merge` | The merge pass above (dry run by default; `--merge --apply` performs it) |
| `--ledger PATH` | With `--apply`: the undo ledger file (default a timestamped `.jsonl` in the working directory) |

### nx catalog backfill-etags

```
nx catalog backfill-etags [--owner PREFIX] [--dry-run] [--limit N]
```

Captures the ETag for every `https://` catalog reference that lacks one (nexus-0ne1m): a reference registered/refreshed before ETag capture shipped, or whose HEAD request failed at the time, reads `unknown` forever under `nx doctor --check-references` otherwise. Candidates are live (non-alias) documents whose `source_uri` starts with `https://` and whose metadata does not already carry an ETag; already-recorded documents are excluded automatically, so re-running is idempotent and safe to repeat past the `--limit` cap. `--dry-run` lists the candidates and makes NO network call and NO write. Otherwise one bounded HEAD request per candidate (the same tight ~5s worst-case write-path budget `nx catalog register`/`update` use — connect and read are separate budgets, not a single ~3s bound) shares ONE `httpx.Client` across the run; a document whose HEAD fails or returns no ETag is reported, not retried, and a document whose catalog write fails is reported and counted (exit 1 if any failed), without aborting the rest. `NX_REFERENCE_ETAG_CAPTURE=0` disables capture here too (checked in `capture_https_etag` itself, the function this command calls), making every candidate come back with no ETag and zero outbound HEAD requests.

| Flag | Description |
|------|-------------|
| `--owner PREFIX` | Restrict to this owner tumbler (e.g. `1.1`). Default: every owner |
| `--dry-run` | Report candidates only; no network calls, no writes |
| `--limit N` | Cap on candidates processed in one run (default 500, max 2000) — a bounded sweep, never an unlimited fan-out |

### nx catalog backfill-meta

```
nx catalog backfill-meta [--apply] [--json] [--batch-size N] [--pause-ms M] [--max-rps R] [--stop-after-failed-rounds K] [--start-after TUMBLER] [--list-ttl-first-sign | --list-ttl-first-sign-only]
```

One-time, fill-only stamp of the catalog `meta` keys that the RDR-236 Phase 1 homes now write at index and put time, for documents written before them (nexus-6pfgb.10). Dry run by default. A key the entry already holds (a retraction `''` / `0` / `[]` included, tested by presence, not truthiness) and a non-empty catalog column are never touched, except an indexed document's `tags` and `category`, where an absent, `None`, `''` or `[]` value is filled as a re-index would fill it (nexus-3ax49) and only a non-empty value is kept, and a key is sent only with a real value (the catalog merges `meta`; an explicit empty overwrites). A run that examines no document exits 1. The first line counts every live non-alias document; each key line counts only its own kind (`note.*` keys the notes, `doc.*` keys every other document), so a catalog of one note and one file reads `Examined 2 documents` and `examined 1` on every key line, and a line says `note.* keys cover the N note(s); doc.* keys cover the M non-note document(s)`; M is every live document that is not a note, a placeholder with no chunks included. A key with residue lists its reasons in parentheses.

- **Notes** (`knowledge`): `ttl_days` and `put_at` come only from a chunk row the note itself wrote (`row_written_by`: stamp and title), `put_at` being that row's `indexed_at`. `tags` (written as a JSON array, a legacy comma string split once), `category` and `source_agent` come from that row or, when there is none, from a row of a chunk the note solely owns that `row_may_give_tags` allows. A note recovered that way has no TTL to give: it gets `put_at` and `ttl_days` 0 and leaves the keyless count. An entry that already holds a note key is authoritative: only `put_at` may still be filled, and only from a row with the same TTL.
- **Indexed documents**: `extraction_method`, `quality_gate_overridden` (only where the rows say `True`), `extraction_source` (only where a row carries a value), `frecency_score` with `frecency_computed_at` (the rows' latest `indexed_at`; a score of 0 is not sent) and the catalog `author` (from `source_author`, a plain string only; where the column is empty) are copied from chunks the document solely owns, when its sampled rows (64 at most, spread over the document) agree and are no later than the document plus five minutes. `source_format` (`pdf`, `markdown`, `code` or `prose`, nexus-6pfgb.23) is not read from a chunk at all: it is derived from the entry's own `content_type` and `file_path` by the rule of the engine's `nexus.catalog_source_format` (the extension is read first: `.pdf`, or type `pdf`/`paper`, is `pdf`; `.md`/`.markdown` is `markdown` whatever the type; type `code` is `code`; type `prose`/`rdr` is `prose`), so a document whose chunks are all shared gets it too. A pair the rule derives nothing for is residue, with the reason `no_rule` (it has a path, no rule matched) or `no_file_path` (it has none and its type is outside the rules). The `--json` report carries these under `keys.doc.source_format`. `tags` (a one-element JSON array) and `category` of an indexed document are derived the same way (nexus-9cstf), by the rules the indexers stamp at register (nexus-6pfgb.8), each key on its own (open when unset: absent, `None`, `''` or `[]`) and with no chunk read, so a document whose chunks are all shared gets them too. Code: `category` `code`, `tags` the lower-cased extension. Prose and RDR: `category` `prose`, `tags` `["markdown"]` for a `.md` or `.markdown` file. Type `paper` at a `.pdf` path is what `nx index pdf` registers (`["pdf"]`, `paper`) and type `pdf` what the repo PDF path registers (`["pdf"]`, `prose`); the catalog type is the discriminator the register-time stamp keys on, and the path is read as well. A key the entry cannot settle is residue with its reason: `ambiguous_indexer` (the `tags` of a prose or RDR file that is not `.md`/`.markdown`: `nx index repo` tags the extension, `nx index md` of the same file tags `markdown`, and nothing on the entry says which ran, so by policy a document in its own repository's `docs__` or `rdr__` collection at a repo-relative path takes the extension instead (nexus-6pfgb.43); its `category` is still stamped; for a prose or RDR file at a `.pdf` path both keys, because `nx index pdf` of the same file would stamp `paper`), `not_pdf_path` (both keys of a `paper` whose path is not `.pdf`), `no_extension` (code with no extension, and such a prose file in its own repository's collection), `no_file_path` (both keys of a `paper` with no path too: it is an `nx catalog backfill` placeholder, not an `nx index pdf` document), `no_rule` (a content type no indexer writes in the repo or single-file paths; `markdown`, which only the `index_markdown` fallback can register, lands here). The `--json` report carries the counts under `keys.doc.tags` and `keys.doc.category`. A legacy `tags` string is never converted here; the `note-tags-array` upgrade rung does that.
- Single-owner means `chash_positions` shows exactly one live owner in the chunk's own collection. A document whose chunks are all shared is skipped and counted. A tombstoned co-owner is not counted (no 0.1.165 client read lists one); the `indexed_at` guard stands against a departed co-owner that wrote last. A failed owner or row lookup withholds that document's row-sourced keys and counts it; it never fails the run.

The dry run prints, per key, how many documents were examined, already held it, were skipped as shared, would be stamped, or are residue (the reasons are in `--json`). The `bib_*` columns of documents indexed with `nx index pdf --enrich` on the batch path are filled by `nx enrich bib COLLECTION --backfill-catalog`, which now also accepts chunks that carry year, authors, venue and citation count but no backend id (fill-only, no id written, `bib_enriched_at` set).

| Flag | Description |
|------|-------------|
| `--apply` | Write the keys (default: dry run, counts only) |
| `--json` | Emit JSON instead of the human-readable report |
| `--batch-size N` | Documents examined per round (default 50, at least 1) |
| `--pause-ms M` | Milliseconds slept after each round's reads and again after its write (default 0). Spaces the rounds; it does not bound a rate (see `--max-rps`) |
| `--max-rps R` | A hard limit of R HTTP requests a second (a number above 0; default no limit), on every request the command sends: the catalog listing, manifest, owner and store-get pages, the writes, each gateway retry and each per-document fallback of a failed write page. The guard for a shared or cloud service |
| `--stop-after-failed-rounds K` | Stop cleanly after K rounds in a row with a failed lookup or write (default 3; 0 never stops) |
| `--start-after TUMBLER` | Resume: skip the listing up to and including this tumbler (the stop message prints the exact command) |
| `--list-ttl-first-sign` | Dry run only: also list the notes whose expiry Step 1 changes (below), with whether each has already lapsed. Reads the manifests and chunk rows of every note with a TTL, so it runs only when asked. Refused with `--apply` |
| `--list-ttl-first-sign-only` | Dry run only: `--list-ttl-first-sign` without the stamping plan (no owner lookups, no document rows, no per-key counts). Refused with `--apply` |

**Notes whose expiry Step 1 changes (nexus-6pfgb.65, RDR-236 Phase 4 Step 1).** Under `--list-ttl-first-sign`, a dry run reads the manifest and chunk rows of every note that has a `put_at` and a catalog TTL (the plain run and the apply pass read none of them: such a note is complete) and lists the notes that `note_ttl.catalog_ttl_stale` held until Step 1 by its first sign alone: a row that names the note whose TTL differs from the catalog's while its `indexed_at` is not later than `put_at` plus five minutes (reason `first sign only`; a pre-`.18` import's permanent row, or a note whose owner changed its TTL with a new-client re-put, two shapes the rows cannot tell apart), or whose row has no `indexed_at` at all (reason `first sign, no indexed_at`). Step 1 stops holding them (the catalog's TTL is the authority). The summary counts them and prints each with its expiry and whether it has already lapsed, which is what the first sweep after Step 1 ships would retire; `--json` carries them under `ttl_first_sign_only` (`count`, `unread`, and per note: `tumbler`, `title`, `collection`, `catalog_ttl_days`, `put_at`, `row_ttl_days`, `row_indexed_at`, `rows`, `reason`, `expires_at`, `lapsed_now`). A catalog-permanent note is never listed (it never lapses), nor a note a later row also holds (the `indexed_at` sign), nor one whose TTLs match, nor an entry with no `put_at`. `unread` counts keyed notes whose manifest or rows could not be read: for them the answer is unknown, not none, the summary says the list is incomplete, and the command exits 1. Read-only: nothing is written or stamped, and no expiry decision changes.

**Load of the listing.** On top of the pass's own reads, the listing sends one manifest request per `--batch-size` documents (50 by default) that holds a keyed note, and ceil(chunks/300) `store-get` requests per collection a round touches, for the chunks of those notes, chunk text included (the rows are read whole). `--list-ttl-first-sign-only` sends only these, after the catalog listing. `--max-rps` holds the listing too.

**Load on a shared service.** Every pass, dry run or `--apply`, lists the whole catalog and re-reads the chunk rows of most documents: a key is filled only where it is absent, and a dry run writes nothing, so the apply that follows (and a second dry run, and every restart) costs the same read again. A round reads every collection it needs once (the chunk rows of all its notes and documents in one `store-get` per collection, 300 ids a request, not one per document; the 2026-10-31 saturation of the cloud edge was 35,700 per-document requests), so a round of 50 documents sends one manifest request, one owner request, ceil(chunks/300) `store-get` requests per collection it touches (chunk text included) and one `update_many`: about seven when it touches a few collections of under 300 chunks each, more when a collection holds more. A pass over 42,000 documents is therefore about 6,000 requests or more, plus the listing's 44; `--max-rps R` makes that at least 6,000 / R seconds (about 50 minutes at `--max-rps 2`). `--max-rps` is the guard; `--pause-ms` and `--batch-size` only shape the rounds. For a cloud catalog start with `--max-rps 2` and a small `--batch-size`.

**Runbook.** Keep every other writer of catalog `meta` (indexers, hooks, `nx store put`, `nx enrich`) quiet for the whole of every pass, the dry runs included, not only the apply: the listing is taken once at the start, and the write merges a key into the entry's `meta` and overwrites a value a writer set after the listing was read, so on a pass of hours the window for that is the pass. Plan the window for several passes.

A progress line per round goes to stderr (every round of a short run, about 300 lines for a long one): `backfill-meta: batch 12/860, 600/43000 documents, 91 requests (1.97/s since start, 1.99/s over the last 10 rounds), 0 lookups failed, 0 writes failed, 46.2s, 13.0 docs/s, at 1.4.52`. The request count is the HTTP requests the command has sent, counted where they leave the process (listing pages, retries and fallbacks included). Stdout carries only the report, so `--json` is unchanged. A failed `store-get` for a collection withholds the row-sourced keys of the round's documents that needed it, as a failed owner lookup does, and counts them; a rerun fills them.

**Stopping and resuming.** Ctrl-C (SIGINT) or SIGTERM stops after the round in progress, prints the report of the finished rounds (`--json` adds `"interrupted": true`, `batches_done`, `batches_total`, `stop_reason` and `resume_after`) and prints the command to resume, which is the same command with `--start-after <the last document of the last finished round>`. The same stop happens after `--stop-after-failed-rounds` failing rounds in a row. The verb is fill-only, so running it again, resumed or not, is safe. `--start-after` skips by position in the catalog's own listing (`ORDER BY tumbler` in the database's collation, so `1.10` can come before `1.2`; tumblers are never compared), a tumbler the listing does not hold is refused before any read, and the skipped documents still count as owners of their chunks. A resume after the last document says so and exits 0. A second SIGINT aborts the round in progress at once: that round is not in the report, and a write it had already sent may have landed. A second SIGTERM ends the process.

Exit codes: 0 finished; 1 a write failed, or the run stopped on failed rounds (a failure outranks an interrupt, so 130 never hides one); 130 stopped by Ctrl-C; 143 stopped by SIGTERM; 2 a usage error.

### nx catalog backfill-collections

```
nx catalog backfill-collections [--dry-run/--no-dry-run]
```

Populate the RDR-101 Phase 6 collections projection from existing state. Walks both the live T3 vector store and the catalog `documents.physical_collection` column, unions the two sets, and registers each name not already in the projection.

Idempotent. Dry-run by default for operator review; `--no-dry-run` applies.

### nx catalog collection-name

```
nx catalog collection-name --content-type code|docs|rdr|knowledge [--repo DIR]
```

Resolve and print the canonical conformant T3 collection name for a content type in a repo (default: cwd). Output is a single line, suitable for shell substitution:

```
nx catalog collection-name --content-type code
```

Requires an initialized catalog AND a registered owner for the repo (the indexer's `_catalog_hook` registers it on first `nx index repo`); errors with that remediation otherwise. Use it for the repo-owned types (`code`, `docs`, `rdr`). Do not feed `--content-type knowledge` to `nx store put --collection`: it renders the repo's owner-id-shaped name (`knowledge__1-7__...`), which [collections.md](collections.md) Rule 1 forbids for a knowledge collection (a knowledge collection is a subject you name; nexus-vupim removed the call from rdr-close for that reason).

### nx catalog collection-gc

```
nx catalog collection-gc [--apply]
```

Sweep zombie T3 collections, the junkyard pattern flagged by `nx catalog doctor --collections-drift`: collections pre-created by an interrupted index or deleted worktree (`get_or_create_collection`) that never received a chunk. Conservative: a collection is deleted only when it has 0 chunks AND is not in the collections projection AND is not referenced by any `documents.physical_collection` row AND is not bypass-schema (`taxonomy__*`). Dry-run by default; `--apply` deletes. Stale projection rows (row exists, T3 collection gone) are NOT handled here (the event log is append-only), so those need an explicit `supersede_collection`; use the recipe printed by `nx catalog doctor --collections-drift`.

### nx catalog rename-collection

```
nx catalog rename-collection OLD NEW [--dry-run/--no-dry-run] [--yes] [--allow-legacy]
```

Runs the engine's one atomic rename (see `nx collection rename` for what that changes before and from gate 3) behind this verb's gates, and keeps the collections registry in step. On an engine that renames the registry row in place (from the gate 3 latch: the collection keeps its `collection_id` and the old name has no row afterwards) that is all there is to do, and the verb reports success; conexus 8.5.6 with engine 0.1.202 reports it that way. On an engine that retires the old row as a superseded tombstone, the verb also marks it superseded by the new name and says so. `nx collection rename` runs the engine rename alone, without the name-conformance gate and the registry check. A reserved target label is refused (409 `label_reserved`, nothing written), and a rename the engine cannot open yet answers 409 `rename_refused`, which names the restart when that is what it waits for (see `nx collection rename`).

Validation gates fire BEFORE any side effect:
- new name must be conformant (`<content_type>__<owner_id>__<embedding_model>__v<n>`) or pass `--allow-legacy`
- old name must be in the collections projection
- old name must not already be superseded
- new name must not already exist in T3
- the new name's `__<model>__` token must match the old collection's catalog-row `embedding_model` (nexus-7f4o4): the engine rename keeps the row's model, so a token that disagrees would name a model the vectors are not in. The model is read from the engine row the verb has already fetched, not from the stats-view cache, so a failed listing cannot let a mismatch through. A mismatch is refused, naming both models and the name that would be accepted. A legacy old name with no row, or a row with no model, has nothing to compare and is accepted; a `disputed` source (its bytes disagree with its row) is not compared and prints a warning. `nx collection rename --force-prefix-change` gets past the same guard; it renames and never changes the row. This verb has no override of its own. The client also sends the token to the engine (nexus-ucagi), which refuses a disagreement with 409 `collection_model_mismatch` and writes nothing, so the check holds even when the engine row is the only thing that knows the model. The summary line adds `N aspect tasks` and `N aspect queue rows` when the engine rewrote any (nexus-l0ai3).

Default is report-only; both `--no-dry-run` AND `--yes` are required to actually rename.

Before gate 3 the old name survives the rename as a **superseded tombstone**: its projection row
stays, carrying `superseded_by` = the new name and a `superseded_at` timestamp, so a
rename remains auditable after the fact. From gate 3 the rename changes one registry row (its label, and its content type and owner from the new name, bar one exception for a tumbler owner; [collections.md](collections.md) Rule 3) and leaves
no tombstone, and everything below about a tombstoned name applies only to renames made before it. It holds no chunks or documents (everything
re-homes onto the new name) and `superseded_by` keeps it out of collection-for-tuple
resolution, so it can never be picked as a write target. Renaming *back* onto a
tombstoned name revives it. Before 7.0.0 the row was deleted instead, which silently
discarded the rename's history (nexus-cecqy).

A write that names the tombstoned collection directly is refused with an error
naming its successor, and `nx index repo` stops the same way with the remedy
(nexus-wwuzp). A long-running process that registered the old name before the
rename checks its cached registration again within 60 s; before 7.67.0 it kept
writing chunks under the tombstone. Since engine-service-v0.1.163 the engine itself
refuses such a write with 409 `collection_superseded` naming the successor: chunk and
manifest writes (nexus-mp8ys), and taxonomy, aspect, highlight and aspect-queue writes
(nexus-i15oc). The client raises `SupersededCollectionWriteError` and never re-registers
the retired name.

### nx catalog migrate-fallback

```
nx catalog migrate-fallback SOURCE [--target-model M] [--target-version v1] [--dry-run/--no-dry-run] [--yes]
```

Walk a fallback collection (`docs__default`, `knowledge__knowledge`, etc.) and propose a per-document target conformant collection. With `--yes`, re-points each document's `physical_collection` in the catalog and auto-registers the target rows in the projection. Fallback collections are deprecated when the migration empties them (single-target case auto-emits `CollectionSuperseded`); never silently nuked, per RDR-101 §"Phase 6".

Target form: `<content_type>__<owner>__<model>__<version>` where content_type comes from the source's prefix, owner comes from each tumbler (`1.5.42` → `1-5`; tumbler dots become hyphens (the collection-name grammar)), model defaults to the source's Voyage family.

T3 chunks are NOT moved by this verb. Operators repopulate the target via `nx index` on the source files; old chunks become orphans (catalog now points elsewhere) and get swept by `nx t3 gc` on the next cycle.

If the target label is reserved (a collection was renamed away from it; 409 `label_reserved`), the documents are re-pointed and stay moved, but the source is NOT marked superseded: the verb says so and names the way out (rename the other collection back to the target label, or wait until the engine drops the name columns, RDR-229 P4.1).

### nx catalog doctor

```
nx catalog doctor [--collections-drift] [--chunk-size-distribution] [--chunk-text-dedup]
                  [--t3-vs-catalog] [--name-vs-embed-dim] [--store-put-integrity]
                  [--link-coverage] [--visible-outside-manifest]
                  [--sensitive-in-aspect-eligible] [--sensitive-with-aspects]
                  [--sensitive-in-external-embedder] [--sensitivity-mcp-output]
                  [--uri-residue] [--json]
```

RDR-101 catalog doctor surface; pass at least one check flag.

> `--replay-equality`, `--t3-doc-id-coverage` and `--strict-not-in-t3` were removed in 7.0.0. All three read their expectations out of the local `events.jsonl`, and replay-equality diffed a projection rebuilt from it against the local `.catalog.db` — artifacts that do not exist in service mode, where the catalog is owned by the nexus service. They already refused there; they are now gone along with the local catalog.

- `--collections-drift`: every T3 collection and every distinct `documents.physical_collection` has a row in the collections projection (Phase 6 release gate).
- `--chunk-size-distribution`: per-collection chunk-size stats (p50/p95/p99/max); FAIL on any chunk over `MAX_DOCUMENT_BYTES`, WARN when >5% of chunks are micro-chunks (<100 bytes).
- `--chunk-text-dedup`: chunk-text-hash duplication ratios — within-collection dupes >5% signal a chunker bug; >100 cross-collection dupes flag a cross-ingest investigation lead.
- `--t3-vs-catalog`: projection-vs-T3 triage — T3 collections with no LIVE catalog documents (orphan or tombstoned-only), projected collections with 0 chunks (zombie), and catalog documents whose `physical_collection` is gone from T3. The orphan half is a SHARED classification (nexus-8tnz2, `classify_t3_orphan_collections`) — `nx catalog verify`'s `orphan_collections` field and `nx catalog reconcile-stale --execute drop-orphan-collections` consume the exact same function, so all three agree by construction. It splits by class: `t3_orphans` (zero live AND zero tombstoned docs — genuine debris, counts toward FAIL) vs `t3_tombstoned_only` (zero live docs, but 1+ tombstoned/restorable docs, RDR-156 D6 — reported separately, never FAILs, never a `drop-orphan-collections` delete target).
- `--name-vs-embed-dim`: samples one chunk per conformant collection and compares the actual embedding dimension to the one implied by the collection name's `__<model>__` segment; FAIL suggests `nx collection rename` (cosmetic, no re-embed).
- `--store-put-integrity`: store_put-origin integrity (nexus-b6enc, GH #1419 Issue 8) — for `content_type='knowledge'` documents with no `file_path`: FAIL on `chunk_count` != manifest-row count (drift) and on ghosts (catalog row with zero manifest rows AND zero T3 chunks), reporting title + tumbler so the content can be re-created while it is still remembered.
- `--link-coverage` (7.16.4, nexus-glivh): per-content-type link coverage. FAILs only on a content type holding at least 10 documents with ZERO links — which means no generator has ever run for that type, not that its documents are unrelated. Percentages are reported and never flagged: a measured full generator pass over this corpus yields 133 links, so a low percentage is the natural ceiling of filepath extraction and no available remedy moves it. Index-time generation only links NEWLY registered tumblers, so a corpus can sit permanently unlinked with every other check green. Remediate with `nx catalog generate-links --dry-run` first.
- `--visible-outside-manifest` (nexus-wbfpw.26, RDR-192 Step 14): a canary for a live(c) regression. Under live(c) a chunk with no manifest row in its own collection is hidden from search and get. For each `knowledge__` collection the check takes the manifest-less census's `superseded` bucket (chunks whose owning note is live and whose manifest names a different chash) and asks the normal `get` reader, never the stored-row one (no `include_non_live`), whether each is visible. A visible chunk is a finding naming the collection, the note's tumbler and title, and the chash, and fails the check (exit 1); the census and the probe are separate reads, so re-run to confirm a finding. A healthy engine finds none; a finding means live(c), or a predicate that drifted from it, stopped hiding the chunk. A split note legitimately has several live chunks, so the check does not count chunks per title; it flags only chunks the census classes as superseded. It probes `get` only, not search: a search probe needs the superseded chunk's text, and the engine never returns text for a stored row that live(c) hides. It reads at most 300 per call, probes each census page as it lands, probes at most 5,000 chunks and checks a 120-second budget between calls (one call can run to the 120-second HTTP timeout, so a run can take about 240 seconds), and prints `checked N of M` so a clean result says what it covered. A run cut short by either budget says so and still passes if it probed something and found nothing visible; a run cut short before it probed anything reads **INCONCLUSIVE** and exits 1. When the superseded bucket is empty in every collection (the steady state once the reaper has drained it) it reads **nothing to probe** (exit 0, no PASS word, `vacuous: true` in `--json`): that run could not have detected a regression. It reads **not applicable** (exit 0, no PASS line) on a box with no `knowledge__` collection and against an engine without the census route. Needs an engine that carries `POST /v1/vectors/manifest-less-census`.
- `--sensitive-in-aspect-eligible` (RDR-243, nexus-rfvyy.6.17): WARN for each sensitive document whose collection has an aspect extractor (`select_config`, which includes an opted-in `docs__` collection) or already holds aspect rows. Does not change the exit status. Reads the engine's bounded sensitive list (`GET /v1/catalog/sensitive`, engine-service 0.1.188) and never the catalog's documents. Reads **not applicable**, never a pass, on a tenant with no sensitive documents. Reads **not checked: ...** (with the cause and what to do) when the list is unavailable, capped above 10,000 documents, the engine does not advertise `catalog_sensitivity_supported`, or the catalog or the aspect store cannot be read.
- `--sensitive-with-aspects` (RDR-243, nexus-rfvyy.6.17): FAIL (exit 1) for each sensitive document that already has an aspect row or a queued aspect task in either side of the queue, with `nx enrich delete --tumbler <t>` printed per document. Same not-applicable and not-checked rules; the row reads the same bounded list, never the catalog's documents. A row that reads **not checked** exits **3**, "could not check", so a gate that could not run is not a pass; a fail still exits 1 and wins over 3. Over 10,000 sensitive documents this gate exits 3 until the list can be paged (RDR-241 Phase 2). See [Sensitivity, Doctor rows](sensitivity.md#doctor-rows).
- `--sensitive-in-external-embedder` (RDR-243, nexus-rfvyy.8.7): WARN for each sensitive document in a collection embedded by an external service: a Voyage model token, or a legacy name that carries none. A collection whose name carries a local model token (`bge-base-en-v15-768`, `minilm-l6-v2-384`) is not flagged. Does not change the exit status. Same not-applicable and not-checked rules as the two rows above.
- `--sensitivity-mcp-output` (RDR-243, nexus-rfvyy.8.7): prints the posture the MCP tools apply for `sensitivity.mcp_output` (`withhold`, the default, or `flag`), read through the tools' own reader: the global `config.yml` only, never a repo's `.nexus.yml`. WARN when it is `flag` (sensitive content reaches the session model with a badge), when the value is not one of the two (the tools withhold, and the row says so), or when the file cannot be read (the tools withhold). A config row, so it never reads not applicable. Does not change the exit status.
- `--uri-residue` (RDR-229 P1.2, nexus-p2m1x.2): counts the `chroma://` source-URI rows whose collection segment has no `rdr__`/`docs__`/`code__` prefix on `catalog_documents`, `document_aspects` and `document_highlights`, split by whether the row's collection has content type `code`, `docs` or `rdr` and by whether the segment is the row's own collection, and the `nx-note://` rows of such a collection with a prefix-free segment. It also reports the `chroma://` rows whose segment is file-routed, the residue [`nx catalog backfill-source-uri`](#nx-catalog-backfill-source-uri) repairs. One engine read (`GET /v1/catalog/uri_segment_census`, engine-service 0.1.200) groups the rows; the client classifies them with `aspect_readers.FILE_ROUTED_PREFIXES` and never walks the catalog. WARN on any such row; never changes the exit status: it is a pre-flight whose repair is RDR-229 P2.10's data move, and a FAIL would exit `nx doctor` non-zero on installs that cannot yet clear it. Reads `not checked`, never a pass, on an engine without the route, on a timeout, or on an answer above 10,000 groups; N/A on a catalog with no `chroma://` or `nx-note://` row.

Returns 1 on any check failure, and 3 when `--sensitive-with-aspects` could not check (a failure wins over 3). `--json` emits the per-check result for CI consumption.

### nx catalog verify

```
nx catalog verify [--collection NAME] [--heal] [--json]
```

Reconcile the catalog against T3 on the RDR-108/180 chash identity (rebuilt by nexus-sj4a3; the pre-rebuild version keyed on the retired pre-RDR-108 `meta.doc_id` and had collapsed to near-zero coverage). Every check walks `tumbler -> document_chunks.chash -> T3 chunk id`.

**RDR-191 Phase 6 (nexus-o8dil.33), 2026-08-15: full mode's damaged-manifest finding class (formerly "Class B", one collection-granular engine round trip via `manifest_verify_all()`) is RETIRED.** The manifest-chunk FK (`catalog_document_chunks -> nexus.chunks`, VALIDATEd) now REJECTS a dangling manifest row at write time, so the state that class detected is unreachable by construction — full mode's `damaged`/`damaged_collections` in the `--json` payload are always `[]`/`0`, permanently. Full mode still detects the two classes below; damaged-manifest detection survives ONLY in `--collection` scoped mode, computed independently and client-side (never via the retired `manifest_verify_all()`):

- **vanished collections** — a `physical_collection` with catalog docs that T3 no longer knows about at all (deleted, renamed). FINDING, both modes.
- **lost documents** — `chunk_count > 0` but the manifest has fewer rows than that (including none). FINDING, both modes.
- **damaged manifests** (`--collection` scoped mode ONLY) — a document's manifest references chashes T3 does not have, reported per DOCUMENT via a direct `get_manifests` + T3 `existing_ids` read (no engine-side anti-join function involved). Full mode never reports this — see above.
- **never-chunked** — `chunk_count == 0` and no manifest, split into `rdr145_exempt` (`knowledge__*` store_put notes with no file_path/source_uri whose chunks ARE in T3 — a manifest-only gap, legitimate by design and backfillable via `nx t3 backfill-manifest --dry-run --only-gapped`), `rdr145_ghost` (7.21.0, nexus-1uekf: the same shape with NO chunk in T3 under the note's chash or title — nothing to backfill, the title is the only surviving record; `tumblers` listed, and `nx catalog doctor --store-put-integrity` reports the same population by the same lookup), `rdr145_unverified` (a count of exempt-shaped notes whose T3 probe failed; counted as exempt, never as ghosts), `zero_content_by_design`, and `unclassified` (candidate data loss, see nexus-cdypx and `nx catalog reconcile-stale`). Before 7.21.0 the exempt class was a pure shape test that rendered "legitimate by design" over 226 rows whose content was gone. In full-catalog mode the split is decided by a live T3 lookup per exempt-shaped row; in `--collection` scoped mode, or when T3 is unreachable, the shape class stands alone. Report-only; never affects the exit code. Both modes.
- **ghosts** (full mode ONLY, nexus-xeux8) — a read-only CENSUS of documents with a blank/NULL `physical_collection`. This population is dropped outright by BOTH `verify`'s own health classification above (no owning-collection identity for a chunk_count-vs-manifest comparison to mean anything) AND by `nx catalog reconcile-stale`'s candidate filter — so before this section, nothing sized it at all. Computed from the SAME full-catalog document sweep `verify` already does for the classes above (no extra engine round trip, so it stays cheap even when the surrounding sweep is already minutes-scale). Reports `count`, a `by_owner` breakdown (tumbler 2-segment owner address), `by_tenant` (`{"available": false, "reason": ...}` — this client's reads are already single-tenant scoped via RLS and `CatalogEntry` carries no per-row tenant id to break out by even if it were), and a capped `sample_tumblers` list (with `sample_truncated` when the population exceeds the cap). A ghost is UNREPAIRABLE without a manual `physical_collection` assignment — this section never changes what `verify`/`reconcile-stale` repair, and it NEVER affects the exit code or the `docs`/`never_chunked_docs`/etc. counts above. Absent entirely in `--collection` scoped mode (a ghost has no collection to scope into by definition).
- **orphan collections** (full mode ONLY, nexus-8tnz2) — the reverse-direction sibling of ghosts: T3 collections with chunks but ZERO LIVE catalog documents referencing them. Same shared classification `nx catalog doctor --t3-vs-catalog` reports as `t3_orphans`/`t3_tombstoned_only` (`classify_t3_orphan_collections`) — one definition, three consumers. Each row carries a `class`: `"orphan"` (zero live AND zero tombstoned docs — genuine benchmark/gate debris, `{name, chunk_count, class}`), `"tombstoned-only"` (zero live docs but 1+ tombstoned/restorable docs, RDR-156 D6 — `{name, chunk_count, class, tombstoned_count}`, NEVER a `drop-orphan-collections` delete target), or `{name, error}` when the T3 read failed. Count-only in the summary, like ghosts — NEVER affects the exit code; act on `class=="orphan"` rows via `nx catalog reconcile-stale --execute drop-orphan-collections`.

Exit code: 0 when clean (never-chunked, ghosts, and orphan collections alone still exit 0); 1 on any vanished/lost finding (plus damaged, in `--collection` mode). A check or collection that could not be read at all (degraded T3, pre-fence engine, un-backfilled manifest rows, or a failed orphan-collection classification) is INCOMPLETE, not clean — that raises a distinct, louder error regardless of findings.

`--json` is the CI contract: `{"summary": {...}, "vanished_collections": [...], "damaged": [...], "lost": [...], "never_chunked": {...}, "unreadable": [...]}` (plus `"unverifiable_rows"` when present — full mode's `unverifiable_rows` is also retired alongside the damaged-manifest class it cross-checked, so this key is now permanently absent/empty for full mode; `"ghosts": {...}` plus `summary.ghost_docs`, full mode only; and `"orphan_collections": [...]` plus `summary.orphan_collections`, full mode only — see above). Full-catalog mode is cheap and meant to gate CI; `--collection` mode trades that cheapness for per-document detail, including the ONLY surviving damaged-manifest detection. `--heal` (requires `--collection`, incompatible with `--json`) prompts per damaged document: drop the tumbler, or print the `nx store put` invocation that would repopulate it.

```
nx catalog verify                                  # full sweep (CI)
nx catalog verify --json                           # CI-friendly output
nx catalog verify --collection knowledge__foo      # per-doc detail
nx catalog verify --collection knowledge__foo --heal   # interactive fix
```

### nx catalog reconcile-stale

```
nx catalog reconcile-stale [--execute recount|tombstone-vanished|tombstone-orphaned|tombstone-zero-content|tombstone-ghost-notes|drop-orphan-collections] [--dry-run/--no-dry-run] [--confirm] [--json]
```

Classify — and optionally repair — catalog documents with unreliable `chunk_count`/manifest state (nexus-cdypx: 61.2% of production catalog docs carried `chunk_count == 0`, so catalog-aware routing ranked over a corpus where most docs had no retrievable content). The default invocation is a pure read-only census: it constructs NO catalog writer. Exit 0 means the report was produced; a nonzero exit (the INCOMPLETE guard shared with `nx catalog verify`) means part of the classification could not be trusted and none of the findings should be acted on. This command is not itself a correctness gate over the findings — `nx catalog verify` is that gate.

**Substrate anchor (7.22.0, nexus-cwhci).** The first line of every census is the non-vacuity check the shakedown playbook's §S4 calls for: `Substrate anchor: OK — the engine counts N live catalog document(s) and this walk saw N (…)`. `N` on the engine side is `catalog_stats.doc_count` — one server-side SQL `count(*)` over `catalog_documents WHERE deleted_at IS NULL`, served by `GET /v1/catalog/stats` — reachable on a cloud-managed box with the store's own credentials; no `psql`. The walk side is every row `all_documents` paged through (aliases and rows without a collection are counted here and then excluded from the "examined" total). The walk is bracketed by a count taken before it and one after it, so writes that land during the walk on a busy box are corroborated (`moved_during_walk`), not mis-read as a probe failure. `MISMATCH` (the walk fell outside both counts) and `UNAVAILABLE` (the reader cannot report a count) both print the census and then exit non-zero as INCOMPLETE — a census the substrate does not corroborate is a probe failure, unverifiable is never a pass, and every `--execute` arm refuses on the same guard. **What it proves and what it cannot:** the aggregate and the walk are independent mechanisms, so agreement proves the walk saw every row the engine serves this caller (paging, truncation, swallowed reads); they share the caller's tenant scope and RLS, so a document hidden by scope is invisible to both — that class (the playbook's S4b) still needs a server-operator count. `--json` carries `substrate_anchor` (`status`, `substrate_doc_count`, `substrate_doc_count_before`/`_after`, `walked_docs`, `delta`, `moved_during_walk`, `reason`) plus `walked_docs`, `alias_docs`, `no_collection_docs`.

**Write-time guard census (7.22.0, nexus-41zr9; updated nexus-8tnz2).** Each mutation arm opens with `Write-time guard (playbook §5.4, as of <date>): <status> — <guard> [<where>]` naming the guard that prevents the population it is about to clean from recurring: `shipped`, `shipped-with-residuals` (with the residual beads listed), or `UNGUARDED`. `recount` is UNGUARDED (the chunk_count desync writer it repairs after, nexus-wu8s1, is still unfound). `tombstone-vanished` and `drop-orphan-collections` are now `shipped-with-residuals`, and the guard text is explicit that the scope is PARTIAL: `tests/test_host_harness_scratch_scope_lint.py` (nexus-8tnz2) prevents THIS repo's own tracked host-run harnesses from indexing/storing debris into a service — an exact, reviewed allowlist naming why each existing site is safe (read-only, container-isolated, `NX_LOCAL` under a sandboxed HOME, or the throughput bench's marker-scoped-owner + before/after-snapshot + EXIT-teardown shape) — plus the cascaded API delete/rename path. It does NOT address the observed live population's actual root cause: the design-of-record found no producer of the real debris names (`code__test-repo-<hex>`, `docs__hotfix_smoke`, `docs__local_smoketest_336`, `knowledge__val530`, `docs__1-2188`) anywhere in this repo — that producer is external and remains completely unguarded. `drop-orphan-collections` (below) is the sweep that cleans the SYMPTOM regardless of source — already-landed debris, or whatever the still-unidentified external producer adds next. The table in `reconcile_stale.py` is the record (the playbook points at it rather than restating it); the printed `as of` date says how old its claims are, and the shakedown's instrument-freshness census is what catches a row that has rotted. The census `--json` carries the table as `write_time_guards` plus `write_time_guards_as_of`.

Six mutation arms, each printing the classification report first, then its own target list, then acting only with `--no-dry-run --confirm` (the same double gate as `purge-trash`):

- **recount** — resync `chunk_count` for zero-count docs whose manifest is actually non-empty. Restores the COUNT, not verified content; re-run `nx catalog verify` afterward.
- **tombstone-vanished** — delete zero-manifest docs in vanished collections. Non-empty-manifest vanished docs are NEVER touched by this arm (nexus-3ck2g).
- **tombstone-orphaned** — delete zero-count docs whose confirmed on-disk location is gone (file missing, or the owner's repo_root/worktree itself deleted). Docs whose absence could not be CONFIRMED (no repo_root, malformed tumbler, a non-file source_uri, or no provenance at all) are never in this arm's target set — see `unresolvable_provenance` in the report. `store_put_origin` docs (see below) are also never in this arm's target set.
- **tombstone-zero-content** (nexus-rqsh1) — delete docs classified `zero_content_by_design`: the source file verifiably CAN never chunk (zero bytes by `stat`, binary content by the same `looks_like_binary_content` sniff the indexer's registration guard uses, or whitespace-only text by the same `is_whitespace_only_text` check, nexus-5j8fp). These docs never drain via re-indexing (the producer no longer registers such files at all), so without this arm they reappear in every census forever. A source that is merely unreadable (permission error) or missing is NEVER classified into this bucket — absence of proof is not proof of zero content. The bucket also appears as its own count + sample listing in `nx catalog verify` and this census, and stays counted until actually tombstoned (an honest bucket, not a suppression).
- **tombstone-ghost-notes** (7.21.0, nexus-1uekf) — delete store_put-origin notes whose content is gone from T3. Candidates are every zero-count row that is *note-shaped* (no `file_path`, a recorded chash — the same predicate `nx catalog doctor --store-put-integrity` scans by), from any `zero_count_*` bucket and any collection; which collection a note was put in says nothing about whether its content survives. Each candidate is then re-proved **per row at execution time**: the manifest is still empty (the invariant re-check every tombstone arm runs) AND T3 has no chunk under the note's chash OR its title (`note_chunks_present`, the lookup `verify` and `--store-put-integrity` report by). A note whose chunks are present under either key is a manifest-only gap (a `nx t3 backfill-manifest` candidate) and is never tombstoned; a row whose T3 probe fails is skipped and named, never tombstoned. Reversible until `purge-trash`. First production run 2026-08-28: 226 + 2 tombstoned, one live note correctly skipped; `--store-put-integrity` went from 228 ghosts to 0.
- **drop-orphan-collections** (7.22.0, nexus-8tnz2) — delete whole T3 collections that have chunks but ZERO catalog documents — live OR tombstoned — referencing them (benchmark/gate debris — the reverse direction of `tombstone-vanished`). Consumes the SAME classification `nx catalog doctor --t3-vs-catalog` reports as `t3_orphans` and `nx catalog verify` reports as `orphan_collections` (`classify_t3_orphan_collections` — one definition, three consumers). Only `class == "orphan"` (zero live AND zero tombstoned docs) is ever a delete target: a `class == "tombstoned-only"` collection (every referencing catalog document is soft-deleted, still restorable until `purge-trash`, RDR-156 D6) is listed distinctly with its `tombstoned_count` and NEVER dropped, and a collection whose chunk count OR tombstone count could not be read from T3 is never a delete target either — an unavailable tombstone-disambiguation read refuses the whole `--execute` as INCOMPLETE rather than guess. Drops go through the cascaded API delete path (`HttpCatalogClient.delete_collection`), never a raw vector-store delete, never `psql`. The tombstone/all-rows count requires an engine serving `GET /v1/catalog/docs/collection-counts-all` (nexus-8tnz2 fix-round-2 — a brand-new route, not a query param on the pre-existing `/docs/collection-counts`, so an older engine 404s cleanly instead of silently returning live-only data); on an older engine the arm reports INCOMPLETE and refuses `--execute`.

The `dishonest` bucket (`chunk_count > 0` but the manifest is empty; diagnosis only, never auto-swept per nexus-wq1e4) carries an `origin` field per document (nexus-0y0gk), checked in this order:

- **`store_put_origin`** (critique fix-round, nexus-0y0gk) — the nexus-sdp0u store_put signature: `reason: "note_uri"` when `source_uri` is the synthesized `nx-note://<collection>/<title>` identity (named `chroma_uri` before RDR-231), or `reason: "knowledge_single_chunk_no_path"` when `chunk_count == 1`, the collection is `knowledge__*`, and BOTH `file_path`/`source_uri` are empty (store_put docs are single-chunk by construction). This is a RECOGNIZABLE, likely FK-safe `nx t3 backfill-manifest --only-gapped` candidate — NOT "cannot confirm, leave it" — so it must not collapse into `unresolvable_provenance`. A real `file_path` always wins as `reindex_candidate` instead (never silently reclassified).
- **`reindex_candidate`** — a concrete on-disk location resolves and exists.
- **`orphaned_path`** — confirmed absent (plus `reason`/`resolved_path`/`file_path`).
- **`unresolvable_provenance`** — absence could never be confirmed (plus `reason`).

This makes the triage between file-backed re-index, store_put-origin backfill, and genuinely-unknown provenance mechanical instead of a hand-run SQL query. `--json` also carries `dishonest_by_origin`, a count-by-origin summary alongside the existing `dishonest` list.

The zero_count triage gets the SAME `store_put_origin` treatment: a `zero_count_store_put_origin` bucket (parallel to `zero_count_reindex_candidate`/`zero_count_orphaned_path`/`zero_count_unresolvable_provenance`) holds zero-chunk-count `knowledge__` store_put docs carrying the synthesized `nx-note://` `source_uri` (`reason` is always `"note_uri"` here — the single-chunk sub-signature requires `chunk_count == 1`, unreachable at `chunk_count == 0`). Formerly folded into `zero_count_unresolvable_provenance`/`source_uri_only`. `--json`'s `zero_count_live` block carries `store_put_origin` (the row list) and `store_put_origin_by_reason` alongside the existing `orphaned_path_by_reason`/`unresolvable_provenance_by_reason` counts, and `summary.zero_count_store_put_origin` is the count.

`--json` emits the full structured classification on stdout (diagnostics on stderr) and refuses to combine with `--execute`.

```
nx catalog reconcile-stale                          # census
nx catalog reconcile-stale --json                   # CI-friendly
nx catalog reconcile-stale --execute recount --no-dry-run --confirm
nx catalog reconcile-stale --execute tombstone-vanished --no-dry-run --confirm
nx catalog reconcile-stale --execute tombstone-ghost-notes             # dry-run plan
nx catalog reconcile-stale --execute drop-orphan-collections           # dry-run plan
```

### nx catalog reconcile-fences

```
nx catalog reconcile-fences [--dry-run] [--limit N]
```

Stamps index-run fences on non-repo documents that carry none (GH #1512). `nx doctor --check-index-runs`'s "stale index-run fences" row names documents whose `index_state` is reported NULL although they were indexed after the install's fence baseline. For a repo file the remedy is `nx index repo <path> --force`; a document of a non-repo owner (the knowledge store's curator owner, `1.1.*`) has no file path, so that remedy cannot apply. Such rows come from `nx store put` / `store_put` before that path fenced its writes (7.3.x) or from a bulk import in a migration window, and until this command nothing could stamp or clear them. It walks the catalog once, selects non-repo documents with a NULL reported `index_state` and a non-empty manifest, and runs the same begin + verify-then-stamp pair the fenced write paths run; the engine refuses a document whose manifest chunks are not all present in T3, and the command names those, exits non-zero, and stamps nothing for them. `--dry-run` names what would be stamped. The recorded `index_content_hash` is the chunk's chash for a one-chunk document (what `store put` records) and a digest over the manifest chashes otherwise, so the next real index of a multi-chunk document sees "changed" once and re-records the real value.

### nx catalog trash / restore

```
nx catalog trash [--limit N]
nx catalog restore TUMBLER_OR_TITLE
```

nexus-dkymw — Sam's 2026-09-07 ruling on the RDR-106 Option A regression (bead nexus-dkymw): tombstones ARE the recovery story, not a resurrected backup-before-delete mechanism. `nx catalog delete` only ever soft-tombstones (`deleted_at` stamped, nothing cascaded); these two verbs are the operator door in and out of that state that nexus-xavu7 found missing — `nexus.document_restore` (`catalog-003-soft-delete.xml`, RDR-156 P1.2) had existed engine-side with zero callers anywhere in the stack until now.

`nx catalog trash` lists this tenant's tombstoned documents, newest-tombstoned first: tumbler, title, and `deleted_at`. `nx catalog restore` clears the tombstone on one document (accepts a tumbler or a title — title resolution considers tombstoned rows, since the live resolver alone cannot see them) and prints whether anything was actually restored. Restoring a document that is already live, unknown, or genuinely gone (see below) is a no-op — the command says so rather than pretending success.

**The recovery horizon is `nx catalog purge-trash`'s grace window — for tombstones made by `nx catalog delete` only.** A document tombstoned by `nx catalog delete` keeps its catalog row, manifest, and T3 chunks together until `--older-than-days` passes (catalog-026; the default is one day, so a bare `purge-trash --no-dry-run --confirm` reclaims a tombstone that is a day old; pass a larger N to keep a longer window) — `nx catalog restore` works for the whole window. Once `purge-trash` physically reclaims a tombstone, restore returns nothing: recovery at that point means re-indexing the source, not a hand-written SQL `UPDATE` against `catalog_documents.deleted_at` — there is no supported direct-SQL recovery path, and none should be improvised.

**This guarantee does NOT extend to two other paths that reach the same content** (narrowed by Sam's second 2026-09-07 ruling on nexus-dkymw): `nx t3 gc`'s sweep uses the engine's own chunk-level clock (the later of `last_written_at` and when the chunk last lost an owner, 30 days; not `purge-trash`'s window), but the engine predicate counts a tombstoned-but-not-yet-purged document's manifest row as an owner (nexus-dkymw's ruling, now structural since nexus-wbfpw.18), so it can no longer move a just-tombstoned document's chunks *inside* the grace window above. The MCP `store_delete` tool tombstones the catalog row and hard-deletes the T3 chunk in the *same* call, so there is no window at all; and `nx collection delete` / `nx collection prune` (`purge_collection_cascade`) delete without ever tombstoning — irreversible, immediate. After either of those two, recovery is a re-index, not `nx catalog restore`. `restore` reports success on the CATALOG ROW regardless of whether the T3 chunks survived — it never checks — so after restoring a document that may have gone through one of these two paths, confirm with `nx catalog show`'s chunk count before trusting the content is actually back.

```
nx catalog trash                          # what is restorable right now
nx catalog restore 1.2.3                  # bring one document back by tumbler
nx catalog restore "My Document Title"    # or by title
```

Requires an engine carrying the nexus-dkymw routes (`POST /v1/catalog/restore`, `GET /v1/catalog/trash`); an older engine raises a clear error naming the required release rather than a silent 404.

### nx catalog gc-audit list

```
nx catalog gc-audit list [--collection NAME] [--operation OP] [--limit 50] [--offset 0] [--json]
```

Read the destructive-T3-op audit trail, `nexus.gc_audit` (nexus-jqvzk), newest first. Rows are written by the engine's background reaps (`actor="engine"`: `purge_trash`, `gc_quarantine_orphans`, `gc_expire_quarantine`, the chunk sweep) and, from 7.22.0 until `nx t3 gc` moved onto the engine's quarantine route (nexus-wbfpw.18), by `nx t3 gc` reporting its own client-side delete (`operation=t3_gc`, `actor="nx t3 gc"`; those rows remain in the trail, new passes write the engine's `gc_quarantine_orphans` row instead). Until this verb the only reader was `nx doctor`'s pass/fail non-empty check. Text mode prints one line per row (id, created_at, operation, actor, dry_run, chash_count, collection); `--json` emits every field including the engine-capped `chashes` list and the producer's `details`. An engine without the route (pre-v0.1.62) is reported as such, never as an empty trail.

### nx catalog purge-trash

```
nx catalog purge-trash [--older-than-days N] [--dry-run/--no-dry-run] [--confirm] [--json]
```

Physically reclaim tombstoned catalog rows and their manifest-orphaned T3 chunks (nexus-3ck2g). `nx catalog delete` soft-tombstones: it stamps `deleted_at` on the catalog row and deliberately leaves the `document_chunks` manifest and the T3 chunk rows in place, so [`nx catalog restore`](#nx-catalog-trash--restore) stays possible and the engine's own `nexus.purge_trash` orphan predicate (a manifest row exists but no live parent document does) still has something to sweep. This verb is the caller for that engine-side sweep, which previously had none.

Default is a read-only dry-run: a per-dim stranded-chunk count preview plus an aged-tombstone document count (`--older-than-days`, default 1, must be >= 1), computed engine-side and printed. Nothing is deleted in this mode, and `--json` emits the same counts as machine-parseable JSON.

**Age semantics are symmetric since catalog-026 (nexus-5da44, RDR-191 GATE-2; this paragraph described the earlier asymmetric behaviour for two weeks after the engine retired it — nexus-kcm6c):** both the `documents_purged` row delete AND the `chunks_<dim>_stranded` sweep honor `--older-than-days`. A tombstoned document inside the grace window keeps its catalog row, manifest rows, and chunks TOGETHER — the chunk sweep protects any chunk whose manifest row belongs to a live or still-in-window document, the exact complement of the row delete's predicate — and loses all three together once the window passes. `nx catalog restore` therefore genuinely works for the whole window, even across mutating `purge-trash` runs — past it, restore returns nothing and recovery means re-indexing. This holds for tombstones `nx catalog delete` made, and for `nx t3 gc`'s sweep too: the engine predicate it takes its candidates from counts a tombstoned-but-not-yet-purged document's manifest row as an owner (nexus-dkymw's ruling, structural since nexus-wbfpw.18), so its own 30 day clock can no longer move chunks inside this window. The MCP `store_delete` tool (tombstones and hard-deletes the T3 chunk in one call) and `nx collection delete`/`nx collection prune` (never tombstones, irreversible) still bypass this window entirely — see [nx catalog trash / restore](#nx-catalog-trash--restore) for the full carve-out. Consequence for reading the counts: a near-zero stranded count at 30 days next to a large one at `--older-than-days 1` means recent tombstones are being protected, by design — the 2026-08-27 shakedown read exactly that pair and concluded the counter was lying when the stale prose was (nexus-kcm6c). **The default is one day since 7.32.0** (Sam, 2026-09-05): the 30-day window held 880 tombstoned documents and 1,503 stranded chunks for months against a standing request to delete them. `nx doctor --fix` runs the one-day purge (see [garbage sweep](#nx-doctor)).

Mutation is gated behind BOTH `--no-dry-run` AND `--confirm` (same gate as `nx catalog reconcile-stale`): `--no-dry-run` alone still reports only, and `--json` cannot be combined with `--no-dry-run` (the mutation path prints a plain-text report, not JSON).

**A partial purge is an error, not a footnote (nexus-ff85q).** The execute report carries `documents_eligible` — the age-gated population the engine measured in the same transaction as the purge — alongside `documents_purged`. Under identical state the two are equal. If fewer documents were purged than were eligible, the command prints the full report (the chunk sweep may have completed) and then exits non-zero naming the shortfall, rather than reporting a bare success. `purge-trash` is idempotent, so re-running is the correct first response. This exists because the first production execute purged 2 of the 63 documents its own dry-run reported and exited 0: the threshold the execute path applied was a calendar month rather than the requested 30 days, and every tombstone in the gap was silently skipped. Both halves are fixed — the interval is now exact days and the preview evaluates its threshold with the same expression and the same server clock as the purge — but the discrepancy check stays as the standing guard.

```
nx catalog purge-trash                                    # dry-run count preview
nx catalog purge-trash --json                              # CI-friendly preview
nx catalog purge-trash --older-than-days 90 --no-dry-run --confirm   # reclaim
```

Unlike `reconcile-stale`, the catalog writer is constructed even for the default dry-run — the count preview is itself computed engine-side via `nexus.purge_trash(dry_run=true)`, not a classification derived from client-side reads. On an engine older than nexus-3ck2g (no `/v1/catalog/purge-trash` route yet), the command raises a clear error naming the required engine release rather than silently no-op'ing.

Note: this verb reclaims storage; it is not the search-visibility fix for a deleted document. On engines carrying the nexus-3ck2g read-side tombstone filter, content stops appearing in search results as soon as `nx catalog delete` tombstones it — independent of when `purge-trash` later reclaims the underlying rows.

**Population (nexus-heizf):** the stranded-chunk count here is EXISTING chunk rows of TOMBSTONED documents with no live parent (direction chunk → parent). RDR-191 Phase 6 (nexus-o8dil.33) retired the instrument this note used to warn against cross-reading (`nx doctor`'s "dangling manifest chashes" warn / `nx catalog manifest-verify --list`, both gone — see [nx catalog manifest-verify — retired](#nx-catalog-manifest-verify--retired)) — the manifest-chunk FK makes that opposite-direction population (LIVE documents' manifest rows with no backing chunk) unreachable, so there is no other instrument left to conflate this one with.

### nx catalog sweep-ghosts

```
nx catalog sweep-ghosts [--apply] [--json]
```

Operator-facing sweep for RDR-204 ghost collections (nexus-29drn, Sam's
2026-09-23 ruling). The engine's ghost sweep
(`CatalogRepository.sweepGhostsAndMarkDormant`) already runs automatically,
but at most ONCE PER TENANT for the life of the estate (the durable
`rdr204_ghost_sweep_v1` marker in `nexus.catalog_meta`): it clears the
backlog the first time a tenant makes an authenticated request after the
marker is absent, then disarms itself for that tenant forever. Any
collection that BECOMES a ghost afterwards — a quarantine sibling finishing
its drain, a re-home whose source collection empties out — accumulates with
nothing to collect it. This verb is the on-demand caller for the SAME
classification (no separate client-side reimplementation) via `POST
/v1/catalog/ghost-sweep`, and never touches the automatic sweep's durable
marker — running it, in either mode, does not count as the automatic
per-tenant sweep having run.

Two dispositions, per row:

- **ghosts** — collections nothing references any more (no live row in any
  non-audit `COLLECTION_SCOPED_TABLES` entry). `--apply` physically deletes
  the registry row. A rename's retired row whose successor is still registered
  is a live redirect, not a ghost: it is left unchanged (counted in `scanned`
  only); one whose successor is gone is a ghost (nexus-s80u9).
- **referenced-but-empty (marked dormant)** — collections still referenced
  somewhere but with no `collection_vector_stats` row (nothing to embed or
  read). `--apply` flips `lifecycle_state` to `dormant`; the row itself is
  NOT deleted — `nx doctor`'s "Collections dormant" row (see [nx doctor](#nx-doctor))
  is how an operator later decides to re-index or remove the references. Only a
  live row is marked: a row already dormant is not listed again by a later sweep
  or dry run, and a disputed row keeps its flag. After a re-index, an `--apply`
  sweep sets a dormant row that holds chunks again back to live (the engine logs
  it; the report has no field for it).

A quarantine row still referenced by something is held unconditionally
(reported as a count only, never a name, since nothing about it changed).
An ORIGIN whose chunks all sit in quarantine is held too, and counts in the
same `quarantine_held` figure: it has no content of its own, but deleting its
registry row would leave those rows with no live origin (restore refuses a
non-live origin and `nx t3 gc` refuses an unknown name), so it stays, and is
neither deleted nor marked dormant, for as long as a registered quarantine
collection holds a row that is its own (nexus-wbfpw.71). A held origin is still a
registered origin, so the engine's rows in its quarantine siblings go on the
ordinary 14 day engine expiry (before this, a ghost-swept origin's rows were
skipped for ever as `origin_not_registered`); once they expire or are restored
the next sweep reclaims the origin. Rows the client moved (`nx index repo`,
`nx t3 gc`) wait for `nx t3 gc`, which the floor still blocks for such a
collection (nexus-wbfpw.74, nexus-wbfpw.75), so the origin can stay registered
and empty; `nx collection delete <origin>` clears the hold and takes the rows
(audited). The held origin names are logged by the engine at INFO
(`event=ghost_sweep_held_quarantined_origin`); the response carries the count only.

Default is dry-run: reports what the sweep WOULD do without writing. Pass
`--apply` to actually reclaim/mark; `--json` emits the engine's response
verbatim.

```
nx catalog sweep-ghosts          # dry-run report
nx catalog sweep-ghosts --apply  # actually reclaim/mark
```

On an engine older than nexus-29drn (no `/v1/catalog/ghost-sweep` route
yet), the command raises a clear error naming the required engine release
rather than silently no-op'ing — same posture as `purge-trash`'s engine-floor
refusal above.

### nx catalog orphan-backfill

```
nx catalog orphan-backfill dt-link COLLECTION [--min-score 0.75] [--owner PREFIX] [--dry-run/--no-dry-run]
nx catalog orphan-backfill synthetic COLLECTION [--owner PREFIX] [--dry-run/--no-dry-run]
nx catalog orphan-backfill dump-csv COLLECTION [--out-dir DIR] [--min-score 0.75]
nx catalog orphan-backfill apply-csv COLLECTION CSV_PATH [--owner PREFIX]
nx catalog orphan-backfill link-existing COLLECTION [--by title|content_hash] [--also-synthetic/--no-also-synthetic] [--dry-run/--no-dry-run]
```

Subgroup that backfills catalog Documents for T3 chunks that have no catalog entry. Complementary to `backfill-collections` (which syncs the collections projection) and to the manifest backfill (which writes manifest rows when Documents already exist). All destructive subcommands default to dry-run.

- `dt-link`: walks T3 chunks for the collection, groups by title, fuzzy-matches against DEVONthink via osascript, and registers a Document with `source_uri=x-devonthink-item://<UUID>` per high-precision match (score >= 0.75 by default). Requires DEVONthink running; macOS only.
- `synthetic`: registers Documents with `nx-orphan-backfill://` URIs for chunks `dt-link` cannot claim, populating the manifest without claiming false provenance. Untitled chunks fall back to per-chash singleton Documents.
- `dump-csv`: writes matched / low-confidence / unmatched title CSVs (default under `$NEXUS_CONFIG_DIR/backfill-queue/`) for operator triage; edit `operator_decision` / `operator_dt_uuid` columns.
- `apply-csv`: reads the operator-curated CSV back and registers Documents with the verified UUIDs.
- `link-existing`: links MANIFEST-LESS T3 chunks to EXISTING catalog Documents: `--by title` (MCP-style title metadata, e.g. `knowledge__knowledge`) or `--by content_hash` (PDF-shaped chunks matched to the Document's file-content hash, `index_content_hash` else `meta.content_hash`; never `head_hash`, and a hash two Documents share matches neither; a title two live Documents share matches neither either, and its group is counted and skipped). A chunk row is shared by every Document holding that text and its `title` and `content_hash` are the last writer's, so a match is only a candidate: a chunk some live Document's manifest in the collection already names is skipped, one the target Document holds (under any collection value of its rows) and one another live Document of the collection owns, and the counts are printed. A chunk whose only owner is a Document in the trash, or that an earlier version of the target left behind (nothing names it), counts as manifest-less and IS linked. The dry run (the default) walks the same chunks and prints `Would link N chunks across M existing Documents` with those counts, and writes nothing (link counts only: it stops before the `--also-synthetic` step and does not count the chunks that step would leave alone). Writes `document_chunks` manifest rows after the highest position the Document holds; `--also-synthetic` falls through to synthetic registration for the chunks of title groups with no matching Document, except those a live Document already owns (counted); the standalone `synthetic` verb is unchanged.

Owner resolution: `--owner` overrides; otherwise the owner is looked up from the built-in per-collection default map and unknown collections error with instructions.

---

## nx t3

T3 vector-store maintenance commands. As of 6.0 the live T3 store is Postgres 17 + pgvector behind the native nexus-service; these commands operate on that store through the vector client. Distinct from `nx catalog gc`: `nx t3` operates on T3 chunks, the catalog command operates on catalog rows.

### nx t3 prune-stale — RETIRED in 7.0.0

Exits with an error explaining what to run instead, whatever flags are passed (`--dry-run` included; it is kept so old invocations parse). It swept chunks by their `source_path` metadata; RDR-102 D2 removed that key from the chunk schema, so the sweep matched nothing and reported a clean "0 stale" on every collection regardless of how many indexed files had been deleted from disk (nexus-bm8dd). It also resolved paths through the local catalog, which has not existed since 7.0.0/nexus-i711w.

Use the catalog-native pipeline:

```
nx catalog prune-stale [--collection COLLECTION] --no-dry-run --confirm   # drop stale documents
nx t3 gc -c COLLECTION --no-dry-run --yes                                 # collect their chunks
```

Note the flags differ: `nx catalog prune-stale` takes `--collection` (no short form); `nx t3 gc` takes `-c`/`--collection` and **requires** it.

Prune first, GC second. Deleting chunks while their document still references them leaves the dangling manifest `nx doctor` flags (nexus-5xn3k).

`nx t3 gc` **requires** `-c` (the orphan diff is per-collection), so the retired verb's sweep-every-collection mode has no direct replacement — `nx catalog prune-stale` does take all collections, but the GC half must be looped per collection:

```
nx collection list | awk 'NR>1 && NF {print $1}' | xargs -I{} nx t3 gc -c {} --no-dry-run --yes
```

(`nx collection list` is the collection enumerator; `nx catalog list` lists *documents* and emits no collection name.) Tracked as `nexus-iitif`.

### nx t3 gc

```
nx t3 gc -c COLLECTION [--no-dry-run --yes]
         [--allow-empty-manifest-set] [--allow-incomplete-index-state]
```

Quarantine the T3 chunks the engine's reapable predicate selects (RDR-192 Step 8, nexus-wbfpw.18). **Needs an engine that carries the reapable routes**; against an older engine the verb refuses with a message saying so, and it ships paired with that engine tag.

**What counts as garbage is the engine's call, not the client's.** A chunk is reapable (`nexus.chunk_is_reapable`) when no manifest row in this collection names it in ANY owner state, and it has been ownerless past the engine's 30 day grace. A tombstoned owner keeps its manifest row, so a chunk held only by a tombstoned document is not reapable here: `nx catalog purge-trash` ages the tombstone and reclaims it. The clock changed with the move. Aging runs on the later of `last_written_at` and the moment the chunk last lost an owner row (recorded in the side table `nexus.chunk_orphaned_at` when a manifest change drops the key), not on the chunk's `indexed_at`; a chunk with no `indexed_at` used to be skipped and is now a candidate once it is old enough. The grace is fixed in the engine and has no client knob.

**The verb moves, it does not delete.** The act is the engine route `POST /v1/vectors/gc/quarantine-orphans` (`gc_quarantine_orphans`, the BOUNDED form: 2,000 rows per call, looped until the response's `remaining` is 0; the unbounded form has a 5 s statement timeout, and the client falls back to it only when its T3 handle has no bounded method, which no engine-backed handle lacks). That statement carries the predicate, takes the exclusive per-collection sweep gate and moves the rows to the collection's `quarantine-*` sibling. A mistaken pass is therefore recoverable until the chunks expire, where the old verb hard-deleted by chunk id (see "Who moves what, and when" below for who expires them and who restores). A client that re-writes a chunk after the listing wins: the predicate is evaluated against the rows the statement actually locks, so such a chunk stays. The route is collection-wide and takes no chunk list, no exclusion list and no window.

Default is report-only; both `--no-dry-run` AND `--yes` are required to move anything. The dry run prints the chunks the route would take at that instant, and **exits 1 when it names a refusal** (a real run would refuse), so `nx t3 gc -c C --dry-run && nx t3 gc -c C --no-dry-run --yes` stops where the real run would; a dry run with no refusal exits 0. (The unknown-collection check that only a real run applies, below, is not part of a dry run's verdict.) That listing is advisory (`POST /v1/vectors/reapable`, a lock-free snapshot with the engine's default grace, paged by keyset) and equals what `nx store list --reapable -c COLLECTION` prints.

**`--orphan-window` was removed.** The engine functions expose no tunable grace, so there is nothing to clamp client-side and the verb must not add a way to pass 0 or 1h around that. A script that still passes the flag is refused with a message naming the removal.

**Who moves what, and when.** Three callers reach the same engine move, and they do not share guards.

- **The engine reaper is the default path.** It runs hourly inside the engine, selects with the same predicate, and has its own floor (`NX_REAPER_FLOOR_FRACTION`, read in the engine's environment, not yours) and a per-collection hourly row cap. It is the reaper work (nexus-2x9xa), in the same engine cut as this verb; until an engine carries it, nothing moves chunks on a schedule.
- **`nx t3 gc` is the manual path.** It adds the census gate, the index-state breaker and the unknown-collection guard, and it sends the GC family's fraction floor (`NX_GC_FLOOR_FRACTION`, 100 reapable chunks minimum, `NX_GC_FORCE`) to the route, which judges it itself (nexus-wbfpw.52, below). The engine reaper's own floor is a different one: it lives in a function with no HTTP route and reads `NX_REAPER_FLOOR_FRACTION` in the engine's environment. `NX_GC_FORCE=1 nx t3 gc` is how an operator gets past a floor refusal, and it overrides the route's floor only: a reaper that refused a collection on its own floor keeps refusing, so the manual run with `NX_GC_FORCE=1` is the way to move that collection.
- **The indexer sends the same floor.** `indexer._prune_deleted_files` (the end of `nx index repo`) moves through `gc_quarantine_orphans` with `NX_GC_FLOOR_FRACTION`, the 100-chunk minimum and `NX_GC_FORCE` on the request (nexus-wbfpw.52; it sent no floor before, and `NX_GC_FLOOR_FRACTION` guarded nothing about the move). A refused pass moves nothing, logs `gc_prune_refused_by_floor` with the engine's counts, and still runs the expiry that follows, which has no floor (nexus-wbfpw.74). If the engine does not echo the floor (an engine that predates it) and the pass moved chunks, the prune logs `gc_prune_floor_not_applied_by_engine`: that move was unguarded. **`NX_GC_FORCE=1` in the environment disables this floor too.** A shell that exported it for a manual `nx t3 gc` turns the floor off for every `nx index repo` it runs afterwards, hook-run indexing included, so set it per command (`NX_GC_FORCE=1 nx t3 gc ...`), not with `export`.
- **The route's floor (nexus-wbfpw.52).** `POST /v1/vectors/gc/quarantine-orphans`, bounded or not, takes optional `floor_fraction` (0 to 1), `floor_min_chunks` (default 100; sent without `floor_fraction` it is a 400) and `force`. With a fraction and no force the engine judges the reaper's reading inside the move's own call, under the exclusive sweep gate, on the collection's WHOLE reapable set: at least `floor_min_chunks` reapable chunks AND strictly more than `floor_fraction` of every stored chunk refuses. A refusal moves nothing and answers `refused: true` with `reapable_count` and `total_count`, and writes one `gc_audit` row, `operation=gc_quarantine_orphans_refused`, `actor=engine` (one per refused state: a repeat of the same refusal, with identical counts and floor values and under an hour after the last row, answers `refused: true` and writes nothing; `details` carry the counts, the floor and the form). Every response carries `floor` (`{"given": false}` for a request without one, else the fraction, minimum and force it applied), which is how a client tells an engine that honours the fields from one that ignores them and moves unguarded. A request with no floor fields behaves as before.

**Who expires what.** The move frees no storage: moved chunks sit in a `quarantine-*` collection (these collections appear in `nx collection list`) until they expire, and each side expires what it moved (Sam, 2026-10-01), with one engine-side exception for `knowledge__*` (below, Sam, 2026-10-04).

- **The client expires the chunks the client moved**, once they are older than `NX_GC_QUARANTINE_DAYS` (default 14), with no fraction floor (nexus-wbfpw.74; the engine keeps every chunk the manifest still references, and `NX_GC_FLOOR_FRACTION` / `NX_GC_FORCE` do not apply to the expiry). `nx index repo` runs that expiry at the end of its prune for the repo's `code`, `docs` and `rdr` collections. `nx t3 gc` runs it for any collection it moves, after its own move and also on a run with nothing to move, so a `knowledge__*` quarantine (which no repo index sweeps) expires too. The sibling is not only the one the catalog row names today: `nx t3 gc` asks the engine which quarantine collections hold the collection's chunks and expires from each (`nx index repo` reaches the same siblings from its first restore page of a collection, since `engine-service-v0.1.163` (nexus-wbfpw.64), where the engine answers the question inside the route. There is no scan behind that answer (nexus-6bk7i: `engine-service-v0.1.163` is the oldest supported engine, so the dry-run probe `nx t3 gc` used against an older one is gone). If the engine's 2 s read times out, both callers keep the row-derived name and `quarantine-<collection>` only, and `nx t3 gc` says another sibling may wait for the next run. If the first page answers neither key (an engine below v0.1.163, such as a local one not restarted since a client upgrade: `nx doctor`, `nx daemon restart-stale`), or commits with its answer lost, `nx t3 gc` expires from those two names, then exits 1 saying the siblings were not named and to re-run; `nx index repo` logs `quarantine_sibling_resolution_unanswered` and carries on). Its output is one line per sibling it tried, `Client expiry of <quarantine> ...: N expired, M refused`, with that sibling's own counts, where refused counts the chunks the manifest references again, always kept. A bulk quarantine of any size expires with no extra flag. The expiry is the bounded, request-keyed drain (RDR-222 Amendment A1, nexus-1579m): pages of 2,000 rows, each committed on its own, each sent with an `Idempotency-Key` so a resend after a timeout cannot repeat it. `nx t3 gc` runs it strict: a drain that stops short, an error on the first page, or a page that fails after earlier ones committed is an exit 1 that names the pages and rows that did expire and, for a page the request ledger could not settle, its request key (`GET /v1/requests/<key>` says whether it committed); a page that committed with its count lost makes the line read `at least N expired`, and a refused count the engine did not give reads `refused unknown`. `nx index repo` runs the same loop non-strict: it logs a failed page and carries on. A T3 handle with no expire route prints `Client expiry of <quarantine> did NOT run: ...` on stderr, and a failing sibling exits 1 naming what the earlier siblings already expired. The client expiry leaves chunks the engine's reaper tagged alone. In a `knowledge__*` quarantine, `NX_GC_QUARANTINE_DAYS` is not the only clock: an engine that expires client-moved knowledge quarantine (below) deletes at the later of its own retention and the retention this client stamps on each knowledge row it moves, so a value above 14 holds for rows moved after the stamp existed. The client sends the stamp for a `knowledge__*` origin only, because the engine's expiry reads it nowhere else; a code, docs or rdr move carries none.
- **The engine expires the chunks its reaper moved**, on its own retention (`NX_REAPER_QUARANTINE_RETENTION_DAYS`, default 14), in every sibling.
- **The engine also expires the chunks a client moved, in `quarantine-knowledge__*` siblings only** (nexus-wbfpw.75), because no repo index sweeps a knowledge collection and these rows used to wait for a hand-run `nx t3 gc`. Its retention is the LATER of two: its own, `NX_REAPER_CLIENT_QUARANTINE_RETENTION_DAYS` (default 14, an engine setting), counted from the row's own `quarantined_at`; and yours, which the client stamps on each knowledge row when it moves it (nexus-alsq3: `quarantine_expires_at`, the move time plus your `NX_GC_QUARANTINE_DAYS`, written by the engine in the same call as the move; the client sends it for a knowledge origin only, since nothing else reads it). A row moved before the stamp existed, or by a client or engine without it, has no stamp and keeps the engine's retention alone; so does a row whose stamp is not an instant in that shape (the engine ignores it, so it can never hold a row longer than the engine's default). It keeps every chunk the origin's manifest references, has no fraction floor, and is audited as `gc_audit` operation `reaper_expire_client_quarantine` (`nx catalog gc-audit list --operation reaper_expire_client_quarantine --json`), distinct from `reaper_expire_quarantine` for the rows the reaper moved. Code, docs and rdr quarantine is never touched by it, and neither is a knowledge row whose sibling or origin is not registered as such (the origin must be live). Your `NX_GC_QUARANTINE_DAYS` governs rows moved after the stamp existed, on an engine that carries it: set it to 60 and a knowledge row moved now is kept 60 days (a lower value than the engine's 14 does not shorten the engine's retention). Rows moved before that, and rows moved against an engine without the stamp, are still deleted at the engine's 14 days. The stamp is fixed when the row moves, so changing the variable later does not move it. Your `nx t3 gc` expiry still works beside it: the engine's rows are a strict subset of what yours would take, and a row one took is simply absent to the other. An engine without this change expires none of these rows; only your `nx t3 gc` does.

If a later manifest references a quarantined chunk again, the next `nx index repo` run restores it automatically. The operator restore verb is `nx t3 quarantine restore` (nexus-wbfpw.49), a separate verb; it and its engine route are on develop, and the route is in the same engine tag as the reaper. It refuses this verb's `gc_quarantine_orphans` audit rows, which list a sample of the batch rather than every chash, so restore a chunk this verb moved with its `--quarantined-since` / `--quarantined-before` window or explicit `--chash` values.

**What the verb does not do.** **Nothing that already exists is reapable for 30 days after an engine carrying this change is first deployed** (every existing chunk took the migration time as its `last_written_at`), so for that long `nx t3 gc` reports `0 reapable chunk(s); nothing to do` and exits 0, and a script that used `--orphan-window` to reclaim space sooner has no replacement.

**Audit record.** The engine writes its own `nexus.gc_audit` rows for the move (`operation=gc_quarantine_orphans_bounded`, or `gc_quarantine_orphans` on the unbounded fallback; `actor=engine`), readable with `nx catalog gc-audit list`: one row per bounded call, so a pass of up to 2,000 chunks writes exactly one and a larger pass writes one per batch. The verb asks for the engine's audit sample ceiling (5,000 chashes), which exceeds a batch, so every moved chash is in a row for forensics (the engine's default sample is only 20, so a caller that does not pass one could not). The row is a record, not a restore source: `nx t3 quarantine restore` (nexus-wbfpw.49) refuses a `gc_quarantine_orphans` audit row. The verb writes none of its own, and the `t3_gc` row and `t3_gc_chunks_deleted` log event it used to record for its client-side delete are gone: they described a hard delete by chunk id that no longer happens, and keeping them would record the same pass twice. Old `t3_gc` rows stay in the trail.

**Refusals.** A `--dry-run` prints which of these a real run would hit (`a --no-dry-run --yes run will REFUSE: ...`); a real run exits 1 and moves nothing.

- **Manifest-less census (RDR-192 R8).** The verb calls `POST /v1/vectors/manifest-less-census` for the collection on every run, and refuses when `legacy-unmanifested` is not 0 or `unclassified` is not 0 (the reaper refuses on both: a row the census cannot classify is a collection state nobody has understood). A live legacy note stored before nexus-b6enc has a catalog document but no manifest row, and once its chunk is old it reads reapable. The route has no exclusion list, so the verb cannot exclude notes per chunk; when the bucket reads 0 no live note lacks a manifest row and there is nothing to exclude. Inspect with `nx t3 census-manifest-less -c COLLECTION` (it exits 1 on `unclassified`), re-put the notes so each has a manifest row and resolve any unclassified rows, then re-run. The census is read at the start of the run and again immediately before the move. It is the verb's own call, not the engine's, so the time between that last read and the move is accepted because the chunks go to quarantine, not away. A census response with no `scope_chunk_total` field is refused as well (the floor and the empty-manifest guard both divide by it; reading it as 0 would switch both off), as is a listing that names reapable chunks against a census reading 0 stored chunks.
- **Fraction floor.** A pass of at least 100 reapable chunks that is more than `NX_GC_FLOOR_FRACTION` (default 0.25) of the collection's stored chunks is the manifest-gap misclassification shape and is refused. This is the engine's own reading (the reaper counts the 100 minimum on the reapable set and compares the fraction by division, strictly greater), so a pass of 99 reapable chunks is exempt however large a share of the collection they are; `NX_GC_FORCE=1` overrides it. **The engine judges it (nexus-wbfpw.52, nexus-teduy).** The verb sends the fraction, the minimum and `NX_GC_FORCE` on the first batch of the move, and the engine judges the floor under its sweep gate on the whole reapable set. A pass over the floor is refused there: exit 1, `REFUSING to move: the engine judged N of M chunk(s) ... under its own lock`, a message that names the `NX_GC_FLOOR_FRACTION` floor and the `NX_GC_FORCE=1` override, nothing moved by the refused call, and a `gc_quarantine_orphans_refused` `gc_audit` row. The answer arrives only with the move, so a `--dry-run` does not foresee a floor refusal (it still reports the census, index-state and empty-manifest refusals). Every batch lowers the reapable fraction, so a drain the engine admitted on its first batch is not refused halfway; the later batches carry no floor, which also keeps the whole-collection count out of their statement bound. The denominator is every chunk the collection holds, including manifest-less ones. The variables are the GC family's `NX_GC_FLOOR_FRACTION` and `NX_GC_FORCE`, the names the indexer's fail-safe parser reads, with the same default and 100-chunk minimum. They govern the move (this verb's and the indexer's) only: the client's expiry of quarantined rows has no floor (nexus-wbfpw.74). The engine reaper's `NX_REAPER_FLOOR_FRACTION` is not reused: it configures a different process whose environment a CLI run does not set, so honouring it here would tie the floor to a variable nobody exports.
- **RUNFENCE index-state precondition (nexus-g6k6b).** A chunk carries no `doc_id` (post-RDR-108), so a candidate cannot be attributed to the document that most recently owned it. A document mid-reindex (`index_state='indexing'`), one whose reindex fenced a failure (`'failed'`), or one reporting `NULL` may leave a partial manifest, so the WHOLE collection's run refuses while any such document exists (manifest-less notes are excluded; they never carry `index_state`). A pre-RUNFENCE engine that does not report `index_state` is floor-tolerated: the check is skipped. The check guards the move only: a run with nothing reapable is not blocked and goes straight to the quarantine expiry, so a dry run in that case prints the documents with a note that they block a move, not as a refusal, and exits 0 (nexus-wbfpw.69). `--allow-incomplete-index-state` overrides it. DANGEROUS: only pass it once you have confirmed no reindex is running against the collection.
- **Empty manifest set (nexus-jqrtp).** The collection holds chunks but none has a manifest row in it (read off the census: stored chunks minus the five manifest-less buckets is 0), the shape of a fresh or mis-scoped tenant or an unbackfilled manifest. Investigate with `nx t3 backfill-manifest -c COLLECTION` or `nx catalog reconcile`. `--allow-empty-manifest-set` overrides it.
- **An unknown collection name (nexus-v1zdu).** A name no T3 collection or catalog registration carries is refused before anything else ("no collection named ..."). A name T3 holds but the catalog has never registered is refused at act time, because the catalog read cannot tell "known, zero documents" from "unknown"; `--allow-empty-manifest-set` overrides that too, with a WARNING naming the collection.

**A drain that stops early is exit 1.** The bounded move is looped until the engine answers `remaining = 0`. If it stops short (a batch moves nothing while `remaining` is above 0, the 200 batch cap is reached with `remaining` above 0, or a batch fails after earlier ones succeeded) the verb exits 1 and says how many chunks were already moved, in how many batches, and how many were still reapable. Each batch commits on its own, so the moved chunks stay moved and re-running the verb is safe. A failure of the first batch says "no batch is known to have moved a chunk": a timeout or transport error can follow a server commit, so `nx catalog gc-audit list` is the record of what the engine did. A failure after earlier batches says the failed batch's own outcome is unknown. A drain that moves MORE than the listing named (chunks aged past the grace while it ran; the engine judged the floor on the whole reapable set before the first batch, or, against an engine without the floor, only the listing was judged) says so in its summary. A failure of the client expiry after a good move is exit 1 as well, with the move reported as standing.

No longer present: the client-side orphan diff against the catalog alive-set, the manifest-less-note exclusion (`protecting N manifest-less note chunk(s)`, now the census gate above), and the `Protected by pending tombstones: N chunk(s)` line, whose protection is now structural (the engine predicate counts a tombstoned owner as an owner, so those chunks are never candidates).

### nx t3 backfill-manifest

```
nx t3 backfill-manifest [-c COLLECTION] [--no-dry-run] [-n N | --limit N] [--resume/--no-resume] [--only-gapped/--no-only-gapped]
```

Backfill the `document_chunks` manifest from T3 chunk metadata (RDR-108 D2). Reads each catalog document's T3 chunk metadata (`doc_id`, `chunk_index`, `chunk_text_hash`, span coordinates) and writes one manifest row per chunk, so the catalog can answer "what chunks compose this Document, in what order?" without consulting T3. Omitting `-c` processes every collection registered in the catalog; `-n` caps documents per collection.

Idempotent: re-running overwrites the manifest with the same content (DELETE + INSERT in one transaction per document). Progress goes to stderr; SIGINT flushes a state file (`$NEXUS_BACKFILL_STATE_FILE`) so `--resume` skips collections already marked done. Carve-outs: `taxonomy__*` skipped, pre-RDR-053 chunks without `chunk_text_hash` error out.

`--only-gapped` (nexus-3n7pr) restricts the run to documents that currently have ZERO manifest rows — a batched pre-pass over the target collection's doc_ids determines the gapped set before any T3 read or write, so a document that already has a manifest is never rewritten. Use this for a targeted repair pass over a large, mostly-healthy collection (the default, unset behavior processes and rewrites every document `-c`/the full catalog selects, which is correct for a first-time backfill but not for repairing a small damaged subset). Honored under `--dry-run` too — the dry run is the sizing instrument, so it reports the same skip/process partition a real run would touch. Skipped docs are counted separately from the other skip classes (`no T3 collection`, `zero chunk matches`, `phase3 no chunk_index`, `chash id/metadata divergent`, `FK conflict`) in both the per-collection and summary output. Under `--only-gapped`, `-n N` bounds the GAPPED set (at most N zero-manifest documents are SELECTED for processing; healthy documents are still counted as skipped), so a canary such as `-n 25 --only-gapped` always exercises the write path when any gapped document exists — but selection is not the same as a written outcome: a selected doc that then hits `zero chunk matches`, `chash id/metadata divergent`, or `FK conflict` still counts against the N budget without producing a written manifest row, so `-n 25` is not a guarantee of 25 written rows. Without `--only-gapped`, `-n N` bounds the raw tumbler-ordered document list as before. `--resume` and `--only-gapped` combine cleanly: `--resume` skips whole COLLECTIONS already marked done in the state file, before `--only-gapped`'s per-DOCUMENT filter ever runs on the remaining ones.

Two skip classes guard the write path itself (nexus-dmf7r / nexus-r7g3i, from the nexus-3n7pr 910-doc remediation): a T3 chunk's own id is the row `fk_catalog_chunks_chunk` actually validates against (the id IS the chash by construction, RDR-108/RDR-180); if that id ever disagrees with its `chunk_text_hash` metadata copy, the whole document is skipped and counted as `chash id/metadata divergent` rather than writing a manifest row keyed on the unverifiable copy. Separately, a manifest write can still 409 against `fk_catalog_chunks_chunk` when no `nexus.chunks` row exists at all for the written chash (no manifest-only route exists for that document — it needs re-indexing or re-putting first); that is caught PER DOCUMENT and counted as `FK conflict`, and the rest of the collection keeps processing rather than aborting the remainder unmarked. Any other write error still propagates and aborts the collection, same as before.

Because those two classes are caught per-document and never raise, a collection containing one or more of them still "completes" this run without error — so `--resume`'s state file (nexus-69c94 critique) does NOT mark such a collection `__done__`. `zero chunk matches` joins the same residual (critique C2): it is the DOMINANT live gap class, and a future remediation pass (re-index / re-put) can make exactly those docs recoverable, so a collection whose only gaps are `zero chunk matches` must also stay revisitable rather than being marked permanently done. Any collection with a nonzero `zero chunk matches` / `chash id/metadata divergent` / `FK conflict` residual is recorded `__partial__` with the residual counts instead, and a future `--resume` run reprocesses the WHOLE collection (per-doc idempotency makes the full re-pass safe and cheap for the docs that already healed). The CLI prints which collections were left partial and why; `--resume`'s startup line also reports how many partial collections from a prior run are about to be retried.

`chunk count mismatch` (nexus-wbfpw.41) is a fourth skip class on the forward path: a document is skipped, counted, and left `__partial__` when two of its matched chunks share a position (the manifest key is `(doc_id, position)`, so the atomic replace would fail with a 409), or, under `--only-gapped`, when more chunks match than its registered `chunk_count` (chunks it no longer owns still carry its tumbler, typically the old and the current text of a re-put legacy note). Fewer matched than registered is not skipped: identical chunk text collapses to one stored row by design, so a note with a repeated piece keeps the position gap. Under `--only-gapped` the manifest is also re-read immediately before each write, and a document that gained one since the pre-pass is left alone (counted as `already has manifest`).

---

### nx t3 census-manifest-less

```
nx t3 census-manifest-less (--collection NAME | --all) [--json] [--require-zero BUCKET]
```

Client half of RDR-192 Step 2 (bead nexus-wbfpw.5), wrapping the engine's read-only `POST /v1/vectors/manifest-less-census` route (bead nexus-wbfpw.4). Classifies every chunk carrying no own-collection manifest row into one of five buckets — `superseded`, `legacy-unmanifested`, `dead-owner`, `no-owner`, `unclassified` — and prints, per collection, the count in each bucket, the owning document (tumbler + how it was found: `forward`, `reverse`, or `none`) for each item, and a total (`scope_chunk_total`, every chunk the collection holds in any manifest state). A `legacy-unmanifested` row in text output also prints its owner document's `title` (nexus-wbfpw.41): that chunk is hidden from `nx store get` and search, so the title is the handle for re-putting the note. `--all` iterates every T3 collection except `quarantine-*` ones — `live(c)` applies to every collection, not only `knowledge__*`. `--json` emits the same counts plus the route's `owners` map (`owner_tumbler`/`owner_path` per chash). See `scripts/sql/manifest_less_census.sql`'s header — the identical text the engine route runs — for the full bucket definitions and the forward/reverse precedence rule (from engine-service-v0.1.171, a tenant that has its `rdr192-manifest-backfill` completion record in `nexus.ladder_completions` is attributed by the reverse path alone, so a chunk no live note names reads `no-owner` whatever stale `catalog_doc_id` its row carries; run `--all --require-zero legacy-unmanifested` and get zero before the RDR-236 sweep that removes those keys; otherwise a live forward pointer wins; a live reverse note-guard match rescues a chunk whose forward pointer is null or names a tombstoned document; ties break on fewest manifest rows anywhere, then lowest tumbler).

Exit codes:

| Code | Meaning |
|------|---------|
| 0 | Clean. |
| 1 | `unclassified` > 0 — a census that cannot classify a row has failed. |
| 2 | `--require-zero` names a bucket whose count is above zero. |
| 3 | `--all` finds no collection (excluding `quarantine-*`) — the listing itself SUCCEEDED and is genuinely empty; a failed listing is exit 5, never this code. |
| 4 | The connected engine predates the `manifest-less-census` route (bead nexus-wbfpw.4) — upgrade the engine (compare its version against `REQUIRED_ENGINE_VERSION` in `src/nexus/engine_version.py`; which tags carry the route changes over time, so check the version, not a fixed date). Never a traceback. |
| 5 | A real engine error other than "predates the route": a `quarantine-*` `--collection`'s 400 (`VectorHandler.requireNotQuarantineCollection`), a transient 5xx, or a failed `--all` collection listing. In `--all`, collections already censused before the failure are still printed (or, under `--json`, still emitted as a parseable document naming the failed collection under a `census_error` key). Never a traceback. |

Exit-code precedence: 4 and 5 (the census is INCOMPLETE) always win over 1 and 2 (a gate condition computed from what WAS censused) — an incomplete census cannot pass a gate. Between 4 and 5: 4 is a whole-engine condition (the connected engine predates the route entirely) and is checked first, on the very first collection attempted, before a later per-collection 5 could ever fire. This never hides a finding: `unclassified`/`--require-zero` are always computed over whatever collections DID succeed, even when 4/5 also fires, and both are always present in the output (text and `--json`) alongside the incomplete-census report.

With `--json`, human-readable diagnostics (the `--require-zero` violation notice, an engine-error line, the "no collections found" notice) always go to stderr, never stdout — stdout carries exactly one JSON document on every exit code above, parseable regardless of exit code. One exception: an invalid invocation (for example both `--collection` and `--all`, or an unknown `--require-zero` bucket) is rejected by the argument parser with exit 2 and nothing on stdout, the same number as a `--require-zero` violation. A gate should read the document's `exit_code` field, or treat empty stdout under `--json` as a usage error. The document's fields:

| Field | Meaning |
|-------|---------|
| `collections` | Per-collection census results (possibly partial, if a later collection failed). |
| `collections_discovered` | How many collections were found to census; `null` when discovery itself failed (the listing-failure flavor of exit 5). |
| `collections_censused` | How many collections actually completed — compare against `collections_discovered` to tell "stopped after 1 of 50" from "stopped after 1 of 2". |
| `census_error` | `null`, or `{"collection", "error", "kind"}` naming which collection failed and why (`kind` is `"no_route"`, `"engine_error"`, or `"listing_failed"`). |
| `unclassified` | `true` if any censused collection reports `unclassified` > 0. |
| `require_zero_violations` | List of `--require-zero` bucket names found above zero across the censused collections. |
| `exit_code` | The process exit code, mirrored into the document. |

Needs engine-service-v0.1.133 or later. Against an older engine the verb exits 4; the same census runs as direct SQL (`scripts/sql/manifest_less_census.sql`) under psql.

---

### nx t3 retire-keys

```
nx t3 retire-keys --tenant ID [--dry-run | --apply] [--accept NAME=N ...] [--collection NAME] [--batch-size N] [--max-rps R] [--operator LABEL] [--json]
nx t3 retire-keys --add-check [--replace] --apply [--max-rps R] [--json]
nx t3 retire-keys --validate --apply [--max-rps R] [--json]
```

The sweep vehicle of RDR-236 Phase 4 Step 3 (bead nexus-6pfgb.43): the operator's way into the engine's `POST /v1/admin/chunk-keys/sweep`, `/add-constraints` and `/validate-constraints`. `nx upgrade` runs the same sweep as the `retire-keys-sweep` rung (the last of the five; see [migration-runbook](migration-runbook.md#the-retire-keys-sweep-rung)): `nx upgrade --auto` runs it on a local engine, which is an unattended write; it defers and writes nothing while a precondition stands. The rung never accepts a residue, so `--accept`, `--add-check` and `--validate` stay operator-only. The allowed keys, the bypass prefixes and the quarantine implication are rendered from the key table (`src/nexus/tables/chunk-metadata-keys.toml`) into every request, because the engine cannot name the ROW keys; the engine pins what it receives (the ROW keys by a digest generated from the table, the bypass set exactly the quarantine prefix, the implication pair) and answers 400 to a plan that differs, since a dropped key would be stripped from every row and an extra prefix would exempt a collection from the CHECK for good.

Order, per install: dry run for each tenant, `--apply` for each tenant, then `--add-check --apply` once, then `--validate --apply` once.

**The sweep (`--tenant`).** Strips every metadata key the allow-list (the CHUNK and ROW keys) does not name from the chunk rows of the tenant `ID`, in batches of up to 1000 rows. `--tenant` is sent to the engine. A tenant credential is bound to one tenant, so it sweeps only that one: run it with that tenant's `NX_SERVICE_TOKEN`. The ROOT credential may name any registered tenant, the default tenant, a tenant that holds a `service_tokens` row (a revoked or expired row still counts), or a tenant that holds chunk rows even with no token row (a tenant whose data-only tokens aged out); the wildcard and a name that differs by case, whitespace or a zero-width character from a real tenant are not registered. The engine then runs the dry run or the apply in that tenant's scope exactly as a tenant credential would (row-level security applies per batch). A tenant credential naming a different tenant is refused (403 `tenant_mismatch`, exit 2); a data or mint credential is refused by the scope guard (403 without a reason code, exit 1); a name the engine has not registered is 422 `unknown_tenant` (exit 2). **Every sweep the root credential makes is audited, whether or not it names a tenant, naming its own tenant included**, in the TARGET tenant's `gc_audit` (operation `retire_keys_sweep`): an *intent* row written before the sweep reads or changes any chunk row (only the check that the named tenant is registered runs before it; mode, target and caller tenant, accept map, batch size, whether the call resumed, the `--operator` label) and an *outcome* row after the work (the counts; on a refusal or a failure part-way, the phase `refused` or `failed` and the counts of the batches that did commit). The actor is a hash prefix of the credential, never the secret; one shared root token names no person, so pass `--operator LABEL` (at most 80 printable characters) and it is recorded in both rows. The answer carries the row ids and the actor and the verb prints them. The audit fails closed, dry run and apply alike: an engine with no audit sink refuses the call (503 `audit_unavailable`) and one that cannot write the intent row refuses it (500 `audit_intent_failed`), both before any chunk row is read or changed (exit 1, "No chunk row was read or changed"); an outcome row that cannot be written after the work is 500 `audit_write_failed` (the rows ARE changed; the verb prints the counts, says so, shows the resume hint and exits 6), and an error inside the work is 500 `sweep_failed` (partial counts of the confirmed batches; a batch in flight at the failure may also have committed; exit 6). A pool exhaustion or admission-queue timeout during a root sweep keeps the shared typed 503 (retryable), after the outcome row is written. Re-running the same command after either is safe: the sweep takes only the rows still there. A tenant credential's sweep is not audited. The resume object the apply loop passes back is bound to the tenant it was issued for. The verb checks that the engine's answer names `ID`, before any apply and on every apply call: an engine that predates the target field ignores it and answers for the credential's own tenant, and the verb then prints one line (`This engine cannot sweep another tenant ... upgrade the engine`) and exits 4, with nothing written. `--json` names the tenant at the top level. The default is a dry run, which writes nothing, locks no row and runs no UPDATE (not even one that is rolled back); `--dry-run` spells that out and `--apply` writes. The dry run prints, per collection, the rows with a retired key, how many are swept and how many are left alone, then the preconditions and the time of the batch SELECT on up to three collections. That figure is the SELECT only, so the projected duration is a lower bound: the update half of a batch is not measured, and the first applied batch prints its real time. A `quarantine-` collection is never swept. A retired `taxonomy__` collection is not exempt from the allow-list since RDR-229 P4.3, and it is not swept either: the dry run lists it as `BLOCKED (taxonomy_collection_retired)` with what to do (its rows cannot be exported or imported again and nothing in nexus reads them; `nx collection delete <name>` removes the collection, asks for confirmation and clears the block), and the apply reports it as left alone. A row whose chash is not 32 bytes is left alone (the width CHECK would refuse the update), a row whose metadata is not a JSON object is skipped and counted (`non_object_metadata_rows`), and a collection whose manifest-less census reads `legacy-unmanifested` above zero (or could not be read, `census_unread`) is skipped and reported as blocked. The sweep does not set `last_written_at`. It works in keyset order, so a row it could not take (locked by a writer) is not read again until the pass wraps; a run is done only when a pass from the start finds nothing, and rows still held by a lock are reported (`locked_skipped_rows`) with the run not done. The engine checks the preconditions and runs the census once per run, on the first apply call; later calls of the run carry the continuation the engine returns, so a large tenant's 8-second budget is spent on batches (inside the apply job the engine makes those calls itself).

*The dry run and the apply are engine jobs.* The counts of a large tenant take longer than the public edge allows one request (about 30 seconds: four 504s on the production tenant), and an apply that sweeps for hours would be a root-credential request every few seconds, so the verb starts each as a background job (`POST /v1/admin/chunk-keys/sweep` with `async`, answered 202 with a `job_id`) and polls `GET /v1/admin/chunk-keys/sweep/jobs/{job_id}`, printing the stage on stderr as it changes (`census 2/9: <collection>`, `precondition:<name>`, `sampling`, `sweeping`) and, for the apply, the batches, rows swept and rows left. The poll backs off: it sleeps 2, 4, 8 and 16 seconds after the first four polls and 30 seconds after each later one, so a long job sends about 10 requests in 5 minutes (the public edge logs every root-credential request and pages security at 20 in 5 minutes; this is the one constraint the job puts on the edge, which passes `GET /v1/admin/chunk-keys/sweep/jobs/{job_id}` and `POST .../cancel` through with no allow-list entry). The dry run's answer and the `--json` document are the synchronous dry run's. `--wait-seconds N` bounds each wait (default 1800 for the dry run, 15300 for the apply, a little over the engine's 4-hour cap); giving up exits 1 with the job id and leaves the job running (an apply keeps sweeping), and the same command joins it: a `--apply` that finds its tenant's apply running asks for the same apply, and the engine hands it the running job when the request is the same, else refuses it (409 `sweep_job_running`, naming the job and its kind). A finished job is only read by its id for 30 minutes; a new start never joins it and always recounts, so a rerun after fixing a residue sees the fix. A poll answered 429 or 5xx counts toward an allowance of five failed polls in a row. The engine holds the jobs in memory (an engine restart loses them: the verb starts the job once more, then stops; an apply keeps the batches it committed, and the next start counts and takes what is left; but a job the engine lost after you asked to cancel it is never started again: the verb says so and exits 1), runs at most two at a time engine-wide, and allows one per tenant, dry run or apply. Two long applies (of any tenants) hold both workers, so a third job waits queued and a dry run's `--wait-seconds` (1800 by default) runs while it waits; a job's 4-hour cap starts when it starts running, not when it was queued. A job is readable by a credential of the same caller tenant that started it and, when a root credential started it, only by a root credential (anything else is 404 `sweep_job_not_found`, so a tenant credential of the root's own tenant does not see a root job). An engine without the job answers the dry run itself and the verb says `This engine predates the background dry run`; one without the apply job sweeps in the request that started it, and the verb says `This engine predates the background apply` and goes on with the old call loop from that answer.

*The apply job is the old loop, inside the engine.* Its first call counts every precondition and refuses on a residue that is not accepted under your `--accept` map exactly as a synchronous apply does (exit 3, the blocking counts printed, nothing swept), so a residue that grew since the dry run is seen, however long ago the dry run was. It then sweeps in calls of the verb's batch budget, carrying the engine's signed token from call to call, until the tenant is done; three calls in a row that sweep nothing while rows remain (a writer's locks) end it unfinished (exit 5). Ctrl-C asks whether to cancel: yes asks the engine to stop at the next batch boundary, never inside a batch, and the verb waits for the outcome (exit 1, `Cancelled at a batch boundary: N rows swept, M left`; the batches that ran are kept and the same command takes what is left); no, a second Ctrl-C, or no terminal leaves the job running and prints its id. A job keeps sweeping until the tenant is done, a cancel, or one of the engine's own stops, and the engine checks for them at every batch boundary and at each stage of the first count: the 4-hour wall clock (exit 1, `stopped: wall_clock_cap`; run the command again), a tenant reset, and the starting credential no longer resolving (revoked or expired: `stopped: credential_revoked`). A stop during the first count sweeps nothing and counts nothing (`remaining_rows` null). A cancel by a root credential writes its own `gc_audit` row (`phase: cancel_requested`, the job id, the cancelling credential's hash prefix). A second Ctrl-C while the cancel is in flight leaves the job and prints its id. The root credential's outcome row records the totals and, when it stopped early, `stopped` and `cancelled`.

*Preconditions.* The engine counts, per tenant: `legacy_label_rows`, `keyless_notes`, `keyless_ttl_rows`, `homeless_documents`, `null_span_rows` (per manifest span column that is NULL while the chunk row records a value for it, counted by value: a line or char end above 0, a char start above 0 or an integer beside a recorded end; a 0, string, float, boolean or null key is not counted, and the sweep deletes it) and `generated_nulls` (printed by content type and by which of `source_format`, `tags`, `category` is missing), the residues the sweep would leave without a home. An operator accepts each with `--accept NAME=N`: up to N rows. Apply is refused with exit 3 while a live count is above what was accepted, so a count that grows between the dry run and the apply blocks it. For the constraint steps the engine also counts `chunk_text_hash_mismatch`, `embedding_model_mismatch`, `wrong_width_rows`, `row_keys_on_live_rows` and `quarantine_implication_violations`; and, for the manifest constraints the RDR-236 Phase 4 cut will add, `manifest_unwritten_label_rows` (manifest rows with `labels_written` false beside a section title, section type or page number, over every manifest row of the tenant). That last count is informational: it is not an `--accept` name and never blocks an apply. `--collection` limits an apply to one collection; `--batch-size` sets the rows per batch.

**The CHECKs (`--add-check`, `--validate`).** Table-wide and operator only (the root token); both write and need `--apply`, and without it exit 2 (they have no dry run: the sweep's is the rehearsal). The engine first reads every tenant with chunk rows on its admin connection, a tenant with no `service_tokens` row included, and names the tenants it checked. `--add-check` adds the allow-list CHECK, the `chunk_text_hash` equality, the `embedding_model` equality and the quarantine implication to `nexus.chunks`, all NOT VALID, and is refused (exit 1, the tenants named) while a tenant has rows the sweep can still take, a hash or model that differs from its column, a chash that is not 32 bytes, a half-stamped quarantine row, or retired-key rows the sweep's own view cannot account for. A constraint that already exists is compared with the definition the key table would add: `present` when equal, `present_differs` (with the expected definition) when not, and `--replace` drops and re-adds each in one statement, which is how a changed key table reaches the database; a constraint that was VALID is NOT VALID after `--replace` until `--validate` runs again, and the output says so. `--validate` validates those four and the existing `chunks_chash_octet_check`, reading `pg_constraint.convalidated` first, and is refused while any tenant still holds a retired key (blocked collections included) or breaks an equality or the width. Neither is ever run by a startup changeset. A run is several statements and none is rolled back: after a `lock_timeout` refusal an earlier constraint may already have landed, and a rerun is safe.

`--max-rps` holds every request the verb sends to that rate (the request gate, nexus-ldf2s); against a managed service start with `--max-rps 2`. An apply goes through the production-write guard: from a development checkout it needs `NX_ALLOW_PROD_WRITE` with a reason. DATA EFFECT of an apply: each swept row loses its retired keys and nothing else on the row changes. DATA EFFECT of `--add-check`: a write that carries a key outside the allow-list, an unequal hash or model, or `quarantined_by` without `quarantined_at` is refused by the database (SQLSTATE 23514), and so is any UPDATE of a row that still holds a retired key, because a NOT VALID CHECK is evaluated on every new row version. Those are the rows the sweep leaves in a blocked collection; the output names them per tenant, and they stay frozen until fixed, and VALIDATE cannot pass while they stand.

Exit codes:

| Code | Meaning |
|------|---------|
| 0 | Done (or a dry run reported). |
| 1 | A call failed, or the engine refused a table-wide step and named the tenants. |
| 2 | A usage error (a malformed `--accept`, `--add-check` or `--validate` without `--apply`), or the engine refused the tenant named by `--tenant` (403 `tenant_mismatch`: a non-root credential naming another tenant; 422 `unknown_tenant`). |
| 3 | A sweep precondition is non-zero and not accepted. |
| 4 | The connected engine predates the routes, or cannot sweep another tenant (it answered for the credential's own tenant, not `--tenant`). |
| 5 | The apply stalled: three calls in a row swept nothing while rows remain. |
| 6 | The engine ran the sweep but could not write its audit row (`audit_write_failed`: the rows were changed, the verb prints how many), or the sweep failed part-way (`sweep_failed`, partial counts printed). |

Needs the engine release that carries nexus-6pfgb.43; naming a tenant other than the credential's own, and the audit of every root sweep, need the engine release that carries the root-names-the-target change, which is carried first by `engine-service-v0.1.180` (an older engine gives exit 4, as above). Both halves are required: the engine, and a client that carries `--tenant` and `--operator` (conexus 7.96.0 and later).

**Managed service (Phase E), the operator procedure.** On a managed cloud client credentials are mint-locked, so a per-tenant token cannot be made: the root service token is the credential. Set it as `NX_SERVICE_TOKEN` (and the managed endpoint as `NX_SERVICE_URL`) for the command; never paste its value into a shell history, a ticket or a log. Requirements: an engine at or past the tag that carries the root-names-the-target change (before the first dry run, `nx t3 retire-keys --tenant ID` against an older engine prints the one-line exit-4 message and writes nothing) and a client that carries `--tenant` (conexus 7.96.0 and later). In order:

1. A dry run for every tenant, one at a time, each with your name: `nx t3 retire-keys --tenant nexus --operator <you> --max-rps 2`, then the same for each other tenant (for example `gate-xr789`). Read the counts and the preconditions; the dry run writes no chunk row, but it is audited, so it leaves two rows.
2. Accept only the residues you have judged (`--accept NAME=N`, N at least the live count).
3. Apply, one tenant at a time, from the checkout: `NX_ALLOW_PROD_WRITE="<reason>" nx t3 retire-keys --tenant nexus --apply --accept NAME=N --operator <you> --max-rps 2` (one `--accept` for each residue you accepted in step 2; leave it out when the dry run showed none). A development checkout is refused a production write without that variable and a reason.
4. Only after every tenant is swept: `--add-check --apply` once, then `--validate --apply` once (the table-wide steps check every tenant with chunk rows, token or not, and name the tenants they checked).

Reading the audit afterwards: the verb prints, per call, the ids of the intent and outcome rows and the actor; those ids and the counts are always available. A dry run leaves two rows, and an apply leaves two rows per engine call plus the two of the preliminary dry run the verb makes first, so a large tenant leaves many (`nx catalog gc-audit list` shows 50 rows unless you pass `--limit`). The rows live in the TARGET tenant, and `nexus.gc_audit` has forced row-level security keyed on `nexus.tenant`. `nx catalog gc-audit list --operation retire_keys_sweep --json --limit N` reads the tenant of the credential it runs with, so it needs a credential bound to that tenant (a root token bound to the default tenant sees only the default tenant's rows). A tenant with no live tenant-bound credential (on a mint-locked cloud, `gate-xr789` may be one) is read through SQL on the database host: either a `BYPASSRLS` or superuser role, filtering `tenant_id` and `operation = 'retire_keys_sweep'`, or a role subject to row-level security after `SET nexus.tenant = '<tenant>'` (without that, such a role sees no rows). The shared root token is the same actor on every row, so the `--operator` label in `details` is what names the person.

---

### nx t3 validate-chash-checks

```
nx t3 validate-chash-checks [--dry-run] [--no-wait] [--json]
nx t3 validate-chash-checks --job ID [--json]
nx t3 validate-chash-checks --job ID --cancel [--no-wait] [--json]
```

Validates the chash width CHECKs on `nexus.chunks` and `nexus.catalog_document_chunks` by starting the engine's job (`POST /v1/admin/validate-constraints`, engine 0.1.190) and polling it to the end. The engine never runs this at boot; this command and `nx doctor --fix` start it. The job is safe to stop: a CHECK it validated stays valid, and the next run skips it. It needs the engine's operator credentials, so on a managed install the operator runs it. A finished job is read by its verdict, not its state, and each refused or deferred CHECK is printed with its own next step: rows that break a CHECK (the operator, with the unkeyable chunks the engine lists), a CHECK whose definition differs (the operator), a busy table (run again), or a VALIDATE past the engine's time limit (the operator raises `nexus.validate.statement_timeout_ms`). Stopping the command leaves the job running; `--job ID` follows it again, and `--job ID --cancel` cancels it (`DELETE /v1/admin/validate-constraints/{job_id}`) and waits for it to end: a CHECK it validated stays valid, the table it was on stays not validated, and the next run resumes there. Cancelling a job that has already ended changes nothing and prints its verdict. While a cancelled job is ending, a new start is refused until it ends. `--dry-run` reports what each CHECK would do and changes nothing; on a table whose rows the job cannot count it says a real run decides. Exit 0 when every CHECK is validated or `--cancel` saw the job end cancelled, 1 when one is refused or deferred, the job failed, was cancelled (when following it without `--cancel`) or was lost, or the engine could not be reached, 3 when the engine is too old or the credentials cannot run it.

### nx t3 quarantine restore

```
nx t3 quarantine restore --collection NAME (--chash HEX ... | --audit-id N | --quarantined-since WHEN [--quarantined-before WHEN]) [--reattach | --no-reattach] [--dry-run] [--json]
```

Moves chunks from a collection's `quarantine-` sibling back to the collection (RDR-192 Step 9 Day-2, beads nexus-2x9xa and nexus-wbfpw.49), through the engine route `POST /v1/vectors/gc/quarantine-restore`. It is the way back for a chunk the engine reaper moved wrongly. That chunk has no manifest row (a manifest defect is why the reaper took it), and the only other restore, `gc_restore_rereferenced` (run by `nx index repo`), needs a manifest row in the collection naming the chunk, so before this verb the recovery was hand SQL against the `gc_audit` chash list. The step-by-step procedure, with what to do about a chunk that comes back hidden, is [Getting a chunk back](operations/engine-reaper.md#getting-a-chunk-back) in the reaper runbook.

`--collection` is the collection the chunks were quarantined FROM, not the sibling; the engine finds the sibling itself, from the collection's name and from the chunks' own `origin_collection` tag, never from the collection's catalog row (which disagrees with the name for repo collections since catalog-044, nexus-wbfpw.55), and the output names every quarantine collection it looked in. Name the chunks one of three ways, exactly one:

| Source | What it takes | Use it when |
|--------|---------------|-------------|
| `--chash HEX` (repeatable) | the 64-hex chashes you name | you know which chunks |
| `--audit-id N` | the chash list of a `gc_audit` row, found with `nx catalog gc-audit list --operation reaper_quarantine` | the reaper moved them. A `gc_quarantine_orphans` row (what `nx index repo` and `nx t3 gc` write) lists only a sample of what it moved, and the verb refuses it and says so. A row that names a different quarantine collection than the one this collection's catalog row gives is refused too |
| `--quarantined-since WHEN` and/or `--quarantined-before WHEN` | the chunks in the sibling that were quarantined from this collection inside the window (ISO-8601 date or datetime, UTC when naive) | the audit row is a sample, or you want everything from a pass or a day. At least one bound is required, so a bare command never restores a whole sibling |

What happens, in one engine statement under the exclusive sweep gate (a manifest writer holding the collection's gate, or an owning document's index-run lock, makes it wait 2 seconds and then fail with nothing moved: exit 6):

- The chunk MOVES: it leaves the quarantine sibling and becomes a row of the collection with its text, vector and `created_at` intact. Its metadata is reduced to the chunk keys of the key table (`chunk_text_hash`, `embedding_model`, derived from the row's columns): the quarantine stamp (`quarantined_at`, `origin_collection`), the reaper's own tags (`quarantined_by`, `reaper_quarantined_at`) and every document key (`catalog_doc_id`, `doc_id`, `chunk_index`, `title`, `content_hash`, ...) are removed on restore, because the collection's metadata allow-list (RDR-236 Phase 4) refuses them and the catalog is where a document key lives. The collection must be live (not `dormant` or `disputed`).
- A chunk the collection already holds is skipped, never overwritten, and reported `present`; its quarantine copy is left for expiry. A second restore of the same chashes therefore reads `present` for all of them. A chunk that is nowhere in this collection's quarantine sibling, and not in the collection either, reports `missing`; so does a chunk another collection quarantined into the same sibling. `dim_conflict` is `present` with a different embedding width in the quarantine copy: nothing is overwritten, and it means the collection's model identity needs a look.
- **Reattach (`--reattach`, the default).** A chunk with no live owning manifest row is hidden from search and get, so a restore that moved bytes only would hand back text nothing shows. When the restored chunk's metadata names a document that is still live in the collection (its `catalog_doc_id` or `doc_id`, or a single live note whose own `doc_id` is the chunk), the engine also writes that document's manifest row at the chunk's `chunk_index` (0 for a one-chunk document) and the chunk is returned by search and get again. **Reach:** only chunks that name their document: chunks written before RDR-108, chunks `nx store put` wrote, and single-chunk legacy notes. A chunk the indexer cut from a file (`docs__`, `code__`, `rdr__`) carries no key, reads `no_live_owner` even when its file's document is live, and returns as bytes; re-index the file. It writes nothing, and the row reads `superseded` with a `reason` (`complete`, `indexing`, `failed`, `version`, `position_taken`, `rival`, `other_collection`, `has_rows`, `past_end`), when the document is stamped complete (its manifest is authoritative, so a manifest-less chunk of it is stale), is mid index run or its last index run failed (its manifest is partial), was cut from another content hash, already holds a chunk at that position, has the position past its registered chunk count or manifest rows under another collection, or when another stored chunk, in the collection or in any quarantine collection of the origin, names the same document and position (`rival`). A `rival` chunk is **not restored**: it stays in quarantine with the keys it came with, its row reads outcome `kept` (reattach `superseded`, reason `rival`), and the verb exits 1. So is a chunk whose owning document is mid index run (reason `indexing`) or whose last index run failed (reason `failed`): those states end, and the remedy (run the verb again once the run has finished; for `failed`, re-index first) needs the keys a move would delete, so the rerun attaches the chunk. The other version is still a stored chunk naming the position, so it is refused the same way on the next page of a window or audit selection, in the next call, in either order, across quarantine collections and on the retry of a busy call; neither version is ever attached alone. The manifest is never changed to make room, and the document's `chunk_count` is not touched, so a multi-chunk document can end up partly attached; the output says `M of N attached: restore the rest or re-index it`. `--no-reattach` moves the bytes only; the output still says what reattach would have done. **A `--no-reattach` restore cannot be finished by running the verb again, except for a note:** the document keys that tell the verb where a chunk belongs live on the quarantine copy and go with it when the chunk moves, so a chunk whose owner was named by its own `catalog_doc_id` or `doc_id` loses that link; its row reads reason `owner_link_dropped` (reattach `attach`, `attached` false, owner and position naming what is lost), the output prints a warning that recommends the default, and a rerun reads `no_live_owner`. A live note that names the chunk by its own `doc_id` is still attached on a rerun. Restore with reattach, the default, to attach in the same call.
- **A chunk that is not attached stays hidden, and the output says what to do about it.** `no_live_owner` (no document named, tombstoned, registered under another collection, or ambiguous) and `no_position` (a live owner of several chunks and no `chunk_index` on the chunk) are restored as bytes only. In a `knowledge__` collection the output prints `nx store put - --collection C --title 'T'` with the owner's title and tumbler (or the chunk's own title when none is named): re-put your copy of the note under that title and the new chunk is manifested under the same document. In a `docs__`, `code__` or `rdr__` collection it says the owning file is probably still indexed but its chunks carry no key, and to re-index it (`nx index repo --force`, or `nx index pdf` / `md` / `rdr`); a re-put there would mint a stray note. A `superseded` chunk gets neither: its document's current text is live, so nothing is needed unless you want the old text (a `rival`, a mid-index-run document and a failed run are not restored at all, see `kept` above: re-index the document or re-put the note, since `nx store get` does not read the quarantine copies; or, for a run in progress or failed, run again when the run has finished, within 14 days of the quarantine). The reaper may take a hidden chunk again 30 days after the restore; the output prints that date. `nx t3 backfill-manifest` does nothing for this class.
- The restored chunk's `last_written_at` is set to the restore time, so the reaper's grace starts over and the next hourly pass does not take it. An attached chunk has an owner and is not the reaper's at all.
- One `gc_audit` row per call that restores or attaches anything (`operation=quarantine_restore`, the collection, `actor` naming this verb and the login, the FULL list of chashes restored or attached, and `details` with the quarantine collection, the source audit id, the counts and chashes of each outcome, the reattach counts and the date the reaper may take unattached chunks again, in UTC). Read it with `nx catalog gc-audit list --operation quarantine_restore`. A dry run writes none.
- Tenant-scoped under row-level security: another tenant's chunk reads `missing`, another tenant's audit id reads as no such row, and another tenant's document is never an owner.

`--dry-run` classifies every chunk (`would restore`, `present`, `dim_conflict`, `kept`, `missing`) and, for each, what reattach would do (`would attach`, `superseded`, `no_live_owner`, `no_position`), and moves nothing. The output is a table of chash, outcome and a note, then the totals, the reattach tally, the audit row ids and, for chunks that would stay hidden, the recipe and the date they become reapable. More than 100 rows print the first 100; `--json` carries every row (with `reattach`, `reason`, `attached`, `owner`, `owner_title`, `position`, `chunk_title`, `owner_rows`, `owner_chunks`), `reattach_totals`, `hidden` (how many restored or present chunks stay hidden), `owners` and `partial_owners` (per owner: `attached`, `manifest_rows`, `chunk_count`) and `reapable_again_after` (the earliest such date).

Exit codes:

| Code | Meaning |
|------|---------|
| 0 | Every requested chunk was restored or was already present, and is visible to search and get (attached, or already owned). |
| 1 | A requested chunk is missing from quarantine, its embedding width conflicts, or it was kept in quarantine (a `rival`, or an owner mid index run or with a failed run). The rest were still restored. A dry run exits 1 for the same reasons, since a real run would leave them too. Wins over 3. |
| 2 | A bad option (no source, two sources, a malformed chash, a bad date); nothing was sent. |
| 3 | Every requested chunk is back, but at least one stays hidden from search and get: no live owner names it, reattach refused it (`superseded`), or `--no-reattach` left it. A dry run exits 3 when a real run would leave it hidden. `--json` carries the count as `hidden`. |
| 4 | The connected engine predates the route. Upgrade it (compare its version against `REQUIRED_ENGINE_VERSION` in `src/nexus/engine_version.py`). |
| 5 | The engine refused the request or failed: a sample-only audit row, an audit row for another collection or quarantine collection, a collection that is not registered or not live, a transient 5xx, a 409 `restore_origin_unregistered` (chunks quarantined from a collection that had no registry row carry no origin id; the whole call is refused and they stay quarantined, so restore the others by naming only them, or register the origin and run it again); or the client hit an unexpected error. One line on stderr says which. |
| 6 | The engine was busy (the typed `quarantine_restore_busy` 503, with `Retry-After: 5`): a manifest writer held a lock for more than 2 seconds, or the call lost a deadlock with another writer. A real run goes in pages of at most 74 chashes (the engine's keyed ceiling) and a page is one transaction across every quarantine collection it touches, so the busy page rolled back whole: nothing of it moved, and only earlier pages are committed (their `gc_audit` ids are in the report). Against an engine that predates keyed restore, and for a dry run, each quarantine collection is restored in its own transaction, so the message says whether an earlier one had already committed (`nothing_moved: false` on the wire) and names its `gc_audit` ids, which `--json` also puts in `audit_ids`. A chunk it restored reads `present` on the rerun, and a chunk kept in quarantine (a `rival`, an `indexing` or a `failed` owner) is kept again. Run the same command again. |
| 7 | The engine committed a page but its answer was lost and could not be read back (the request ledger holds no stored answer), so that page's counts are UNKNOWN, not zero, and later pages were not sent. `--json` carries `error.counts_unknown`. Read `nx catalog gc-audit list --operation quarantine_restore`, then run the same command again: what was restored reads `present`. |

A failure on a later page (exit 4, 5, 6 or 7) still prints the report, the totals and the `gc_audit` ids of the pages already committed, then the error; `--json` keeps its one document and adds an `error` key. The verb pages itself: a real run takes at most 74 chashes a page (a dry run, 1000), whether the chashes are named, listed by an audit row (by offset) or found in a window (by chash cursor). If the engine refuses a page keyed because its answer would not fit the request ledger's 64 KB stored-response cap (422 `keyed_restore_body_over_cap`; nothing ran), the client sends that same page once more without the key, and a line on stderr names the page that ran that way. An unkeyed page has no replay protection. Needs the engine and the client from the same release (the route first ships in the engine that carries changeset `vectors-025`); against an older engine it exits 4.

---

## nx taxonomy

Topic taxonomy — HDBSCAN clustering of T3 collection embeddings into topics for navigation, search grouping, and relevance boosting.

Topics are auto-discovered after `nx index repo`, gated on the run actually having indexed files (an all-unchanged re-index skips the discover/kmeans/label/project/L1 pass entirely — a self-heal guard still runs discovery if a target collection has zero topics). A run that writes files refreshes co-occurrence links, topic links and the L1 context cache whenever its collections already have topics; the cross-collection projection pass runs only when discovery created topics, since the engine projects each new chunk as it is written. `nx taxonomy rebuild`, `merge` and `split` change one collection's topics in place and do not recompute other collections' projections onto them; each says so and names `nx taxonomy project --backfill --persist` as the refresh. The gate is per-collection: only collections whose own content kind (code / docs / rdr) wrote files this run enter the discover loop. Non-force discovery on a collection that already has topics returns instantly with `topics already exist … use `nx taxonomy rebuild` to re-discover` — previously the same no-op was decided only after fetching and clustering the full collection; incremental flush-grain assignment is what keeps existing topics current. Labeling with Claude haiku runs in a DETACHED background process spawned at the end of indexing (nexus-qqc1v) — the CLI exits immediately and labels land minutes later (progress: `~/.config/nexus/logs/deferred_labeling.log`; run `nx taxonomy label` manually if the spawn failed or you don't want to wait). Search results are grouped by topic and boosted when results share a topic cluster.

A rebuild REFUSES when the collection's existing centroids and its documents sit in different embedding spaces — a collection that migrated embedders since its last rebuild (nexus-dtqd7). Similarity between two embedding spaces is not defined, so operator labels cannot be carried across, and rebuilding regardless would drop every label on the collection silently. The two ways forward are named in the refusal: re-embed so both sides share one space and rebuild, or discard the taxonomy deliberately with `nx taxonomy reset` and discover afresh. `reset` removes the collection's topics, assignments, links and centroids; it does NOT touch the documents or their chunks, which is what separates it from `nx collection delete`. It prompts, showing how many topics are operator-accepted, and `--yes` skips the prompt.

```
nx taxonomy status                              # health: collections, coverage, review state
nx taxonomy discover --all                      # discover topics for all T3 collections
nx taxonomy discover -c docs__nexus             # discover for a single collection
nx taxonomy discover -c docs__nexus --force     # re-discover (preserves operator labels)
nx taxonomy list                                # topic tree
nx taxonomy list -c docs__nexus                 # topic tree for one collection
nx taxonomy show 5                              # docs assigned to topic 5
nx taxonomy show 5 --assignments                # per-assignment quality: chunk/confidence/provenance
nx taxonomy review                              # interactive: accept/rename/merge/delete/skip
nx taxonomy review --auto                       # unattended: batched claude_dispatch verdicts
nx taxonomy review --auto --dry-run             # preview verdicts; persists them for a later apply
nx taxonomy review --auto --apply-destructive   # skip the destructive-action confirm prompt
nx taxonomy review --auto --accept-only         # apply accept/rename only; leave delete/merge pending
nx taxonomy review --auto --batch-size 20       # topics per claude_dispatch call (default 40)
nx taxonomy label                               # batch-relabel with Claude haiku
nx taxonomy assign doc-id "topic label"         # manually assign a doc (see below)
nx taxonomy drain -c COLLECTION                 # assign chunks that have no topic (see below)
nx taxonomy acknowledge CHASH -c COLL --note X  # mark a chunk the engine always refuses (see below)
nx taxonomy rename "old label" "new label"      # rename a topic
nx taxonomy merge "source" "target"             # merge topics
nx taxonomy split "label" --k 3                 # split into sub-topics
nx taxonomy links                               # show inter-topic relationships
nx taxonomy rebuild -c docs__nexus              # full rebuild
nx taxonomy reset -c docs__nexus                # discard this collection's taxonomy (prompts first)
nx taxonomy reset -c docs__nexus --yes          # same, unattended
nx taxonomy project code__nexus                 # project against sibling collections
nx taxonomy project code__nexus --against knowledge__art  # explicit targets
nx taxonomy project code__nexus --use-icf --persist  # suppress hub topics (RDR-077)
nx taxonomy project --backfill --persist        # project all collections
nx taxonomy hubs --min-collections 5 --max-icf 1.2 --explain  # hub detector (RDR-077)
nx taxonomy audit --collection code__nexus                    # projection quality audit (RDR-077)
nx taxonomy audit --collection code__nexus --fix-doc-count    # preview doc_count drift (bead nexus-c0g6e, GH #1529)
nx taxonomy audit --collection code__nexus --fix-doc-count --yes  # apply the correction (tenant-wide; --collection scopes only the display)
nx taxonomy validate-refs docs/**/*.md                        # stale-reference validator (RDR-081)
nx taxonomy backfill-source-collection                        # RETIRED: refuses with guidance
nx taxonomy backfill-source-collection --apply                # RETIRED: refuses with guidance
```

### `nx taxonomy project` and superseded collections

A supersede tombstone (the retired source of a re-embed cutover) keeps its topics and centroids. `nx taxonomy project`
(single source, and `--backfill`) leaves such collections out of its default targets, and `--backfill` out of its
sources, using one `/catalog/collections/list` read. Naming one with `--against` is allowed, but from the next engine
cut the engine skips every `assigned_by=projection` row whose topic belongs to a superseded collection
(`assign_many` reports the count as `skipped_superseded`), so `--persist` never raises a retired topic's `doc_count`.
The engine's server-side cross pass, `nx doctor --check-assignments`' recompute and the cross-link pass of
`nx taxonomy discover` skip those collections too. Assignments written before the engine cut are not rewritten.

### `nx taxonomy show --assignments`

`nx taxonomy show TOPIC_ID --assignments [-n/--limit N]` (nexus-92uh0) shows
per-assignment quality instead of a plain doc-id list: chunk (doc_id),
confidence (`similarity`, blank when the assign path recorded none),
`source_collection`, `assigned_by`, and `assigned_at` (UTC ISO-8601). This is
the read path for `topic_assignments.similarity` / `source_collection` /
`assigned_at` — written by every assign path (discover, `assign`,
`assign_single`, projection) but previously visible nowhere; without it an
operator could see a doc was assigned to a topic but not how confident the
assignment was, when it was made, or which collection it came from
(nexus-onjvy). `--limit` bounds how many of the topic's doc_ids are looked up
(same default as the plain `show`, 20); rows are additionally filtered to the
requested topic id defensively, in case a doc_id was reassigned between the
doc-id lookup and the detail fetch.

### `nx taxonomy drain`

Assign every chunk a collection holds with no topic from its own taxonomy: `nx taxonomy drain -c COLLECTION [-c ...] [--max-chunks N]`, or `--all` for every live collection. It asks the engine for the collection's manifest-backed chunks that carry no assignment to the collection's own topics (`POST /v1/taxonomy/assignments/unassigned`, engine-service-v0.1.132) and assigns them page by page through the same retrying path indexing uses. This recovers assignments lost when a batch still failed after the split-in-half retry (nexus-mg8gx), when a run crashed, or when a hook deferred its assign; it is derived from state, so it finds losses from any box (nexus-iygza). A chunk that HDBSCAN left as noise at discover time also gets its nearest topic, as every chunk the per-flush hook assigns does. A chunk with no catalog manifest is not listed (that population is RDR-192's). Per collection it prints how many were unassigned, assigned and lost, and says so when the chunk budget (default 2000) left more for the next run; a collection with no topics is reported and left alone, and an engine below v0.1.132 is a named skip. Exits 1 when any chunk still failed to assign; the next drain lists it again.

`nx index repo` runs the same drain for the repo's collections at the end of every run, including a run with no changed files, and prints a line only for a collection where it found something.

`nx index repo` defers taxonomy assignment, both the per-flush assign and this drain, when the engine's `/version` reports `process_uptime_seconds` under 600 (restarted within ten minutes: cold cache, the nexus-mg8gx loss), or when a run against the same engine lost an assignment in the last 15 minutes (recorded in `~/.config/nexus/taxonomy_assign_failed_at.<digest>`, one file per engine endpoint; delete it to stop the backoff early). `NX_TAXONOMY_DEFER_UPTIME_S` and `NX_TAXONOMY_FAILURE_BACKOFF_S` override the two thresholds. The deferral is a window, not a verdict on the run: it lifts when the 600 s or 15 min has passed, even mid-run, and the end-of-run discovery and drain then run (a first index started shortly after `nx init` used to defer all of it). It prints `Taxonomy deferred: <reason>` once, naming how long before the run the engine restarted and when assignment resumes, and defers discovery in the same window while co-occurrence links, topic links and the L1 cache still refresh from the existing taxonomy (nexus-x3gig; a collection with no topics yet self-heals on the next run). Deferred chunks are not losses and do not fail the run; the end-of-run drain (or a later run's) assigns them. Within one run, a batch still lost after the retry stops further assign calls for the rest of that run. An engine or edge that omits the uptime field defers nothing (the field only ever excludes). `nx taxonomy drain` and the MCP `store_put` path never defer (nexus-tawfg).

### `nx taxonomy acknowledge`

`nx taxonomy acknowledge CHASH [...] -c COLLECTION --note TEXT`, `--remove`, `--list`. The drain lists every unassigned chunk on every run, so a chunk the engine always refuses to assign would fail every `nx index repo`. (The other recurring exit checks already have escapes: index ignore patterns for a file that always fails to flush, `--allow-degraded-extraction` for a PDF the quality gate rejects.) After diagnosing such a chunk, acknowledge it with a note: the drain skips it in that collection instead of retrying it, prints `N acknowledged stuck (skipped)` on every run, and does not count it as a loss. Unacknowledged failures still fail the run. Acknowledgments are per collection (identical text in another collection is not covered) and live in T2 memory (project `nexus_taxonomy_ack`, title `<collection>/<chash>`), so every box and CI runner on the same tenant sees them. `--remove` withdraws one once the chunk is fixed (nexus-j7ae6).

### `nx taxonomy assign`

Manually assign one document (chunk) to a topic by label: `nx taxonomy assign
DOC_ID "topic label" [-c/--collection SCOPE]`. `DOC_ID` must be a conformant
64-character lowercase hex chunk chash (RDR-194 D1) — `topic_assignments.doc_id`
is a chunk chash end to end, not a title or catalog tumbler; pass the chash
`nx search --json` (or the MCP `search` and `query` tools) reports.

`--collection` scopes the LABEL LOOKUP only (disambiguates same-named topics
in different collections) — it does not, by itself, decide what gets stored.
`source_collection` on the written assignment row is resolved from the
RESOLVED topic's own `collection` field, not from `--collection` (RDR-194
D1/P3b): `--collection` is an optional filter with no default, whereas the
topic's own collection is always on record once the topic exists, so it is
the authoritative value — the same identity `assign_from_chashes_<dim>`'s
centroid branch and the engine's own non-projection assignment path resolve
to. `topic_assignments.source_collection` is `NOT NULL`; a resolved topic
with no collection on record is a corrupt `topics` row, not user error, and
the command raises a `UsageError` naming the topic id rather than silently
guessing a value.

### `nx taxonomy review --auto`

Unattended alternative to the interactive judge: batches pending topics
(`--batch-size`, default 40) and asks `claude_dispatch` for a verdict per
topic — `accept` / `rename` / `delete` / `merge` — using the same rubric a
human reviewer would apply (specific-coherent label -> accept; coherent
cluster with a bad label -> rename; syntax pattern-pollution such as
pytest/monkeypatch scaffolding, Java test boilerplate, license/import
headers, CSS blobs, or home-directory path fragments -> delete;
near-duplicate of another topic -> merge into its real topic id).

```
nx taxonomy review --auto                       # default: up to 5000 pending topics
nx taxonomy review --auto -c docs__nexus         # scope to one collection
nx taxonomy review --auto --limit 200            # cap topics considered
nx taxonomy review --auto --batch-size 20        # topics per claude_dispatch call
nx taxonomy review --auto --dry-run              # print verdicts, persist them for a later apply
nx taxonomy review --auto --apply-destructive    # skip the destructive-action confirm prompt
nx taxonomy review --auto --accept-only          # apply accept/rename only; delete/merge stay pending
```

`accept` and `rename` apply immediately (unless `--dry-run`, which suppresses
every mutation including those). `delete` and `merge` are held and printed as
a grouped destructive plan — topic id, label, doc count, and the model's
one-line reason for deletes; source label -> target label and doc counts for
merges — then applied only after an interactive `y/N` confirm or
`--apply-destructive`. Declining leaves those topics pending. `--yes`/`-y` no
longer skips this confirmation by itself (nexus-afnht) — it is kept for CLI
compatibility, but a plain `--yes` run with destructive verdicts pending now
prints a one-line notice and still prompts; pass `--apply-destructive` (with
or without `--yes`) for unattended destructive apply. `--accept-only` is the
alternative for the common case ("label and accept these N topics"): it
applies accept/rename and withholds delete/merge entirely — no prompt, no
printed plan, topics stay pending for explicit human review.

**`--dry-run` is authoritative, not merely indicative (nexus-afnht).** Two
independent batched `claude_dispatch` passes are two independent, unseeded
stochastic draws — before this fix, a `--dry-run` preview predicted nothing
about the destructive set a following `--auto` apply actually deleted or
merged. `--dry-run` now persists every verdict it computes, per topic, keyed
by collection plus a content hash covering exactly what the verdict prompt
was built from — id, label, terms, the doc sample, and doc_count. A later
`--auto` on the same collection reuses a cached verdict for any topic whose
hash still matches — so reviewing a preview and then applying it produces
EXACTLY the verdicts shown, never an independent re-sample. A topic with no
cached verdict, or whose hash no longer matches — a discover/rebuild pass or
a manual edit changed its label/terms, or incremental indexing changed which
docs are assigned to it (doc sample/doc_count alone, with label and terms
completely untouched) — is re-dispatched fresh, with a loud `NOTE:` line
naming which topic ids were invalidated. Running `--dry-run` twice in a row
with nothing changed dispatches only once — the second preview is served
entirely from the cache and reports the identical verdict set. The cached
entry expires after 7 days. A cached entry that exists but is malformed or
wrong-shaped (a corrupted row, not simply absent) is never silently
discarded: it is logged and echoed as a `NOTE: ... was discarded (...)`
notice, then treated as empty so every topic in that collection re-samples.

Fail-open throughout: a `claude_dispatch` exception, a malformed response, or
an invalid verdict entry leaves that topic pending rather than raising.
Verdicts are matched back to topics by their real id, not list position, so a
model response cannot be misapplied to the wrong topic. Merge verdicts are
additionally guard-validated once the whole batch is known — self-merge, a
target that is itself a merge source in the same run (the same-run
merge-chain guard: dropping this is what prevents a same-run `A->B, B->C`
chain from silently orphaning `A`'s doc assignments onto an already-deleted
`B`), a missing target, a target in a different collection, or a target that
was itself verdict-deleted this run all drop the merge (topic stays pending)
rather than applying it. Each destructive apply is independently
fault-tolerant — one delete or merge raising does not abort the rest of the
batch; it is counted as failed and logged, and remaining actions still apply.
A closing summary line reports exact counts: accepted, renamed, deleted,
merged, skipped (declined, fail-open, and guard-dropped), and failed
(apply-time errors).

`--limit` defaults to 15 for interactive review and 5000 for `--auto` —
pass `--limit` explicitly to override either mode. Dispatch is sequential,
one batch at a time; parallel dispatch is an explicit non-goal for this
version (nexus-6i01g).

### `nx taxonomy validate-refs`

Scan markdown docs for stale collection references and chunk-count claims
that have drifted from current T3 state. **Deterministic** — pure regex
plus `collection_list()` / `count()` lookups; no LLM.

```
nx taxonomy validate-refs docs/rdr/README.md docs/architecture.md
nx taxonomy validate-refs docs/**/*.md --strict                 # exit 1 on Missing too
nx taxonomy validate-refs docs/**/*.md --tolerance 0.20         # ±20% count window
nx taxonomy validate-refs docs/**/*.md --format json            # machine-readable
nx taxonomy validate-refs docs/**/*.md --prefixes docs,code     # override whitelist
```

Scans for `<prefix>__<name>` references (default prefixes `docs`, `code`,
`knowledge`, `rdr`) and proximate chunk-count claims like `"12,900 chunks"`,
`"~13k chunks"`. References inside fenced code blocks (``` ``` ``` or `~~~`)
are ignored so tutorial snippets don't false-positive.

Per-reference verdicts:
- `OK` — collection exists and (when a count is claimed) it matches within tolerance.
- `Drift` — collection exists but the claimed count differs by more than `--tolerance`.
- `Missing` — collection is not in the current T3 (renamed, split, or never indexed).

Exit codes: `0` = all OK (or only `Missing` without `--strict`); `1` = drift
(or `Missing` with `--strict`); `2` = scanner or T3 failure.

Prefix whitelist can be configured in `.nexus.yml`:

```yaml
taxonomy:
  collection_prefixes: [docs, code, knowledge, rdr, custom]
```


| Subcommand | Description |
|------------|-------------|
| `status` | Collections, topic count, coverage, review state. `-c NAME` filters to one collection, `-n N` / `--limit N` caps to the top N collections by doc count (default: all), `--summary` shows only the totals line, `--needs-review` shows only collections with pending topics |
| `discover` | Discover topics via HDBSCAN. `--all` for all collections, `-c NAME` for one, `--force` to re-cluster |
| `list` | Topic tree with doc counts. `-c NAME` filters by collection, `-d N` / `--depth N` sets tree depth (default: 2) |
| `show ID` | Documents assigned to a topic. `-n N` limits results (default: 20) |
| `review` | Interactive review: accept, rename, merge, delete, skip. `-c NAME` to filter, `-n N` topics per session (default: 15). `--auto` swaps in batched `claude_dispatch` verdicts (default limit 5000); `--apply-destructive` skips the destructive-action confirm (`--yes` alone does not), `--accept-only` withholds delete and merge verdicts, `--dry-run` applies nothing, `--batch-size N` sets topics per dispatch (default: 40) |
| `label` | Batch-relabel topics with Claude haiku. `--all` relabels accepted topics too |
| `assign DOC LABEL` | Manually assign a doc to a topic by label. `-c NAME` scopes label lookup |
| `rename OLD NEW` | Rename a topic. `-c NAME` scopes label lookup; `--no-accept` renames without transitioning `review_status` to `accepted` |
| `merge SOURCE TARGET` | Merge source into target. `-c NAME` scopes label lookup |
| `split LABEL --k N` | Split into N sub-topics via KMeans. `-c NAME` scopes label lookup |
| `links` | Inter-topic link counts from catalog graph. `-c NAME` filters by collection; `--refresh` recomputes catalog-derived links first (requires catalog) |
| `rebuild` | Full re-cluster (alias for `discover --force`). `-c NAME` required |
| `project SOURCE` | Cross-collection projection: match chunks against other collections' centroids. `--against TARGETS` for explicit targets (default: sibling collections). `--threshold N` (optional; when omitted uses the default of the collection's catalog content type: `code` 0.70, `knowledge` 0.50, `docs`/`rdr` 0.55, read from its catalog row and falling back to its name's prefix only when no row backs it or the row read fails — see [taxonomy-projection-tuning.md](exploration/taxonomy-projection-tuning.md)). `--top-k N` caps centroids considered per chunk (default: 3). `--use-icf` suppresses hub topics via Inverse Collection Frequency weighting (RDR-077); the corpus threshold always applies to the raw cosine and the ICF weight is clamped to 1, so it can only rank and suppress, never admit (GH #1528). `--persist` to write assignments. `--backfill` to project all collections against each other. `--prune-below-threshold` (recovery, GH #1528) deletes projection assignments whose stored raw cosine is below the corpus threshold: for the source collection given at its (or the explicit) threshold, or with `--backfill` for every collection (the live catalog listing plus the collections that hold topics) at its own row's default, one prune per full collection name. It never deletes on a guess: a collection whose catalog row cannot be read is refused with a line saying so, and so is a collection whose name prefixes one with an unreadable row; any refusal ends the command with a non-zero exit, since the recovery is incomplete (pass `--threshold` to prune anyway). The engine matches a prune by name prefix, so a collection whose name prefixes a lower-threshold collection is pruned only down to that lower threshold, and the command ends with an `N skipped` line (an engine whose `/version` advertises `taxonomy_prune_exact_supported` gets `match: "exact"` and needs no such guard) |
| `hubs` | List generic-pattern hub topics (RDR-077 Phase 5). `--min-collections N` (default 2), `--max-icf F` filter, `--warn-stale` flags hubs whose evidence predates the last rebuild (a contributing source collection's `last_discover_at` post-dates the hub's latest assignment, or a source was never discovered), `--explain` shows DF / ICF / matched stopword tokens per row. |
| `audit --collection NAME` | Per-collection projection-quality report (RDR-077 Phase 6): total assignments, p10/p50/p90 of raw cosine, count below threshold (re-projection candidates), top receiving topics with ICF, pattern-pollution flags. `--threshold F` overrides the collection's default (its catalog content type's); `--top-n N` caps the receiving-topic list. |
| `backfill-source-collection` | **RETIRED.** Backfilled `topic_assignments.source_collection` for legacy hdbscan/centroid rows (RDR-087 Phase 4.1) via raw SQL over the LOCAL SQLite store, which was deleted in the RDR-158 P4 retirement; the engine exposes no equivalent read-then-update API. Raises `click.UsageError` unconditionally, with or without `--apply`. If a pre-migration install still holds legacy NULL `source_collection` rows, run the backfill on the last migration-capable 6.x release before migrating |

**Configuration** (in `.nexus.yml`):

```yaml
taxonomy:
  auto_label: true                    # label with Claude haiku after discover (default: true)
  local_exclude_content_types: [code] # default: [code], matched against the collection's row — local embeddings cluster poorly on code
  local_exclude_collections: []       # default: [] — glob patterns on collection labels; setting it (even []) without local_exclude_content_types turns the code default off
```

**Upgrade path**: Run `nx upgrade` — it converges every pending rung, including the cross-collection projection backfill. Run `nx taxonomy discover --all` to populate topics for new collections.

---

## nx store

Manage T3 knowledge entries.

```
echo "# Cache Strategy" | nx store put - --collection distributed-systems --title "decision-cache" --tags "decision,arch"
```

| Subcommand | Description |
|------------|-------------|
| `put FILE_OR_DASH` | Store document (use `-` for stdin). `--entity-key KEY` stamps a stable identifier such as `CUST-0018` into the catalog document's metadata (see [Configuration](configuration.md#entity-keys)); refused on a `code__` collection, over 256 characters or with a control character |
| `get DOC_ID` | Retrieve entry by 64-char hex ID (from `nx store list`) |
| `list` | List stored entries |
| `delete` | Delete a single entry by ID or title |
| `export [COLLECTION]` | Export a collection to portable `.nxexp` backup |
| `import FILE` | Import a `.nxexp` file into T3 |
| `expire` | Remove expired entries |

**`put` flags:**

| Flag | Description |
|------|-------------|
| `-c` / `--collection NAME` | Collection name or prefix (required) |
| `-t` / `--title TITLE` | Entry title (required when SOURCE is `-`) |
| `--tags TAG,TAG` | Comma-separated tags |
| `--category LABEL` | Category label |
| `--ttl TTL` | Time to live (`30d`, `4w`, `permanent`; default: `permanent`) |
| `--sensitive` | Mark the note sensitive (RDR-243); see `nx index md`. A re-put raises the flag on the existing note, in the collection the note is in. In local mode, if a live note with the same title is already in the Voyage collection, the put refuses (nothing is written) unless `--ack-external-embedder` is given, because routing it to the bge collection would leave the original note unflagged beside a new one; with the ack the existing note is flagged in place on Voyage |
| `--ack-external-embedder` | With `--sensitive`: accept a Voyage collection. Without it, local mode stores into the bge collection of the same subject and cloud mode refuses |

A note whose text is too large for the collection's embedding model's token window (small-window local embedders such as bge-base; a Voyage collection never splits, nexus-spujb) is written as several chunk pieces under one title rather than refused or truncated. `put` writes each piece and links them to one catalog document; `get` and the MCP `store_get`/`store_get_many` tools detect a split note by its chunk ids and transparently reassemble the full text, so a caller never has to know the note was split to read it back whole.

**How a `put` ends** (nexus-z0o2p.16, RDR-223 Phase 2). `put` sends the note's chunks and its catalog owner rows to the engine as ONE request, through the note writer MCP `store_put` uses, so no chunk is ever stored without its owner and a failed `put` leaves the note's previous version as it was. Empty input (an empty file, or nothing on stdin) is refused with `nothing to store` before anything is sent. Every outcome is worded by one table shared with `nx memory promote`, `nx catalog import` and MCP `store_put` (`note_write.failure_message`); a `put` that did not store exits 1 and prints one of:

| Outcome | What the message says |
|---------|-----------------------|
| Stored | `Stored: <id>  →  <collection>`, plus `(N chunks, split to the embedding model's token window)` for a split note |
| Stored, and a re-put removed chunks (nexus-wbfpw.25, RDR-192 Step 13) | A second line, `Superseded: N chunk(s) removed: [<chash>, ...]`: the chunks the engine's sweep deleted in the note's own write, at most three chashes spelled out, then `(and M more)`. Only when something was removed, so a first put and an identical re-put print as before; a chunk another document still owns is kept and not listed. An engine that predates the field prints the count only (`Superseded: N chunks removed`). The same line follows `Stored:` in MCP `store_put`. |
| Stored, and a re-put's sweep did not finish (nexus-wbfpw.25) | A second line, `Superseded: the sweep did not finish; up to N replaced chunk(s) were not removed. Those no other document owns are hidden from search; the engine reaper collects them later, once the collection passes its census and floor.` The engine fails a note's sweep open (a gate or statement timeout, a failed delete): the new version is stored and complete, the replaced chunks stay in storage, and `up to N` is the manifest's drop list, an upper bound because the sweep never ran. When the engine could not read the previous manifest the line names no count and says which chunks the put replaced is not known (an identical re-put replaced none). The same line follows `Stored:` in MCP `store_put`. |
| Stored after a lost acknowledgement (the request committed, its answer was lost, the client resent) | No `Superseded:` line, even when the first attempt removed the old chunk: the resend's own sweep removes nothing and the first attempt's answer is gone, so the client cannot name what was removed and does not claim that nothing was. Run `nx store get` on the title to read the current text. |
| The client refused before writing (a stale embedding profile, a missing Voyage key, a retired collection name) | The refusal's own remedy first, then `The note was not written and its chunks and manifest are unchanged; run the command again once that is fixed. If the note was stored before, its index state may read 'failed' until a write succeeds.` It never says "retry is safe": a retry fails the same way until you act |
| The engine could not be reached | `could not store '<title>' in <collection>: <reason>. The engine could not be reached, so the note was not written and its chunks and manifest are unchanged; retry once it is running. If the note was stored before, its index state may read 'failed' until a write succeeds.` |
| The engine refused the request | `could not store '<title>' in <collection>: <reason>. The note was not stored ... no chunk was left behind and any earlier version of the note is unchanged (chunks whose text was already stored may have had their metadata refreshed); retry is safe.` The metadata sentence appears only here |
| The request died in flight, or its outcome could not be read back | `could not confirm that '<title>' landed ...`. Nothing was rolled back and the write may already have succeeded; check with `nx store list` before retrying (a retry is an idempotent re-write either way); a caller with no check command says `look for the note in the store` |
| The engine accepted the write and refused to stamp the document complete (new) | `wrote <id> to <collection> and the engine accepted the write, but it refused to stamp the document complete (<engine's reason>). The document stays 'indexing'. Nothing was rolled back; a retry is an idempotent re-write.` |
| The write landed and the response did not stamp it complete | `wrote <id> to <collection>, but the document was not stamped complete.` Nothing was rolled back |
| The note could not be cataloged | `could not catalog '<title>' in <collection>: catalog registration failed: <cause>. Nothing was written` |

**`list` flags:**

| Flag | Description |
|------|-------------|
| `-c` / `--collection NAME` | Collection name or prefix (default: `knowledge`, every live `knowledge__*` collection: lists them with their sizes, as MCP `store_list` does; name one to page its entries) |
| `-n` / `--limit NUM` | Maximum entries to show (default: 200); applies once a collection is named |
| `--offset N` | Skip this many entries (for pagination); applies once a collection is named |
| `--docs` | Show unique documents instead of individual chunks; applies once a collection is named |
| `--reapable` | List the chunks the engine's reapable predicate selects in `--collection` (RDR-192 Step 10, nexus-wbfpw.19); see below |

**`list --reapable`.** Read-only: it lists the chunks `nx t3 gc` would quarantine now, from the engine route `POST /v1/vectors/reapable` with the engine's default 30 day grace (a lock-free snapshot, so it is advisory: it can differ from what a later `gc` moves). It requires an explicit `--collection` (omitting it is a usage error, so an audit never silently targets the default `knowledge` collection), and it cannot be combined with `--docs` or `--offset`; `--limit` bounds the rows shown and a notice says when more exist. Each row prints the chunk's `chash`, `ownerless_since`, the age in days since that instant, `last_written_at`, `created_at`, `title`, `catalog_doc_id` and `text_prefix`. `title` and `catalog_doc_id` are the chunk's manifest owner's (RDR-236 Phase 3; blank and `-` when no manifest row names one, which is usual for a chunk that is reapable), and `text_prefix` is the first 80 characters of its text, the label of an ownerless chunk (an engine older than engine-service-v0.1.171 prints the chunk row's own title and document id and no `text_prefix`). `ownerless_since` is the grace clock the engine uses: the later of `last_written_at` and when the chunk last lost an owner (`nexus.chunk_orphaned_at`), so the age answers "how long has this chunk been ownerless" and is at least the 30 day grace for every listed chunk. An engine older than the field omits it, and the age then falls back to time since the last write (which can overstate how long the chunk has been ownerless). `created_at` is write-once and never the grace clock, so no age is derived from it. A name that no T3 collection or catalog registration carries is refused ("no collection named ..."), as `nx t3 gc` refuses it, instead of printing `0 reapable chunks`. When nothing is reapable in a known collection it prints `0 reapable chunks in <collection>` and exits 0. Needs an engine that carries the route (the same engine tag as `nx t3 gc` above); an older engine gets an error saying so.

**`delete` flags:**

| Flag | Description |
|------|-------------|
| `-c` / `--collection NAME` | Collection name (required) |
| `--id ID` | Exact 64-char document ID from `nx store list` |
| `--title TITLE` | Title of the document(s) to delete; a chunk another document still holds is kept and that document named |
| `-y` / `--yes` | Skip confirmation prompt |

Note: IDs shown by `nx store list` are 64 hex chars (the full `sha256(text)` digest — RDR-180). Pre-cohort 32-hex IDs are no longer resolvable at all: the `chash_alias` legacy-reference route was retired at nexus-lgdel.l1 (its beneficiary population reached zero) — re-index the source to mint a canonical 64-hex chash. `--title` delete is paginated and safe for multi-chunk documents. To delete an entire collection use `nx collection delete`.

Deleting a `store_put`-origin document (`content_type == "knowledge"`, no `file_path`) also tombstones its catalog row via a chash-keyed, best-effort reap, so it drops out of `nx catalog list` immediately rather than waiting for the next `nx catalog gc` sweep. **The reap now runs BEFORE the T3 chunk delete, not after (RDR-191 F10c, nexus-o8dil.5).** The engine's delete is anti-join-scoped: it refuses to remove a chunk that any live catalog manifest row still references, including the note's own not-yet-tombstoned row, so reaping first is what lets the ordinary single-owner delete succeed at all.

For `--id`, the id is existence-checked against `--collection` before anything else runs: `nx store delete --id X -c Y` fails with `Entry 'X' not found in Y` when X is not actually in Y, catching a bogus id, or an id paired with the wrong collection, before the reap or the T3 delete can touch anything. When another collection that `nx store get` with the same `--collection` reads holds the id (a live model sibling, or for bare `knowledge` any knowledge collection), the error adds `it is in S: pass --collection S` (nexus-9ts7n); `--title` does the same for chunks with that title (nexus-jald5). The delete itself never reaches into another collection.

When the chash's catalog lookup is ambiguous (more than one candidate catalog document shares it), the reap deliberately declines to tombstone anything: nothing is guessed (nexus-5axey). That is no longer a benign no-op: with no live-manifest-row retracted, the engine's anti-join then refuses the chunk delete, and the command exits non-zero instead of silently leaving a ghost catalog row behind:

```
Error: Entry 'X' existed in Y moments ago but the delete did not remove it -- likely
anti-join-protected by another live reference, or a concurrent modification. Any
catalog cleanup for it has already run; check 'nx catalog list' / 'nx catalog reconcile'.
```

Run `nx catalog gc` / `nx catalog reconcile` to resolve the ambiguity, then retry the delete.

`--title` names documents (nexus-sis0m.5). Each store_put-origin catalog document titled X in Y (or a ghost with no collection that owns one of X's chunks) is tombstoned with its own manifest rows retracted first, then its chunks are deleted. A chunk whose row carries title X but that no catalog document owns (stored before the catalog existed) goes through the chunk-id reap above alongside. Two notes with identical bodies share one chunk, so deleting one of them keeps the chunk for the other. Before nexus-sis0m.5 neither note was removed there, and the command printed `Deleted 0 entries` at exit 0 with X still live. The output is one line per removed document, then the SERVER's actual chunk count (nexus-o8dil.45), then on stderr any chunks kept and who holds them:

```
Deleted document 'X' (1.2.3) from Y.
Deleted K entries with title 'X' from Y.
  N-K of N chunk(s) kept: still held by 'W' (1.2.4).
```

The count line is omitted when K is 0. Exit is non-zero only when X was not removed as asked: a document whose manifest could not be retracted (left live, named on stderr), or uncataloged chunks that were all kept.

`nx store expire [--dry-run]` (removes all TTL-lapsed `knowledge__*` entries) has the same actual-count contract: it prints `Expired N entries.` where N is the count `batch_delete` actually removed, not the number of lapsed rows it found. The reap-before-delete ordering above applies here too: each expired chash's manifest row is retracted before the chunk delete is attempted, so a genuinely shared chash correctly stays retained and correctly stays out of the reported count, rather than being counted as expired while the chunk survives. Each note is judged by its own TTL and its own put time, kept in its catalog entry (not by the chunk row, which two notes with the same text share): a lapsed note is retired even when a permanent note put later shares its chunk, and the chunk stays served for the permanent one. Before the totals it prints one line per retired note: `retired  <collection>  '<title>' (<tumbler>)  expired <instant>`, with `(judged by its chunk row)` appended for a note put before the catalog held TTLs. `--dry-run` runs the same judgement, the catalog TTL included (a chunk-row listing misses a note whose row carries no TTL), and writes nothing: it prints `would retire` lines, `Would retire N notes.`, the chunks the real run would send to the delete, and `Dry run: nothing was written.`. When the sweep retires notes, a second line says how many (it can exceed N); a note that could not be retired is named on stderr and the command exits non-zero. A lapsed note whose own chunk row records a later put or a different TTL than its catalog keys (the cause may be an older client or an import) is held, not retired: the summary line adds `N lapsed notes held, not retired.`, stderr names each held note, the exit stays 0, and a held note never expires until it is re-put or deleted. See [storage-tiers.md](storage-tiers.md) "A note's own keys in the catalog".

**`get` flags:**

| Flag | Description |
|------|-------------|
| `-c` / `--collection NAME` | Collection name or prefix (default: `knowledge`, every live `knowledge__*` collection, the scope `search` uses; a shorthand also reads every live model sibling) |
| `--json` | Output as JSON |

**`export` flags:** (`COLLECTION` is resolved as for every store verb: a bare subject or a two-segment name finds the conformant collection it promotes to, or an existing legacy collection of that name when no conformant counterpart exists; nexus-sis0m.5)

| Flag | Description |
|------|-------------|
| `-o` / `--output PATH` | Output file path (`.nxexp`) or directory (when `--all`) |
| `--include GLOB` | Glob pattern matched against `source_path` (repeatable; OR logic) |
| `--exclude GLOB` | Glob pattern matched against `source_path` (repeatable; OR logic) |
| `--all` | Export every collection to separate `.nxexp` files |

**`import` flags:**

| Flag | Description |
|------|-------------|
| `-c` / `--collection NAME` | Override target collection name (default: from export header). Resolved as every store verb resolves `-c`: a bare subject or a legacy two-segment name that has no existing collection becomes the conformant name for this install's model, and an existing legacy collection keeps its name unless its conformant counterpart also exists, which wins (nexus-8o7ae, nexus-sis0m.5) |
| `--remap OLD:NEW` | Path substitution for `source_path` metadata (repeatable) |
| `--assume-model MODEL` | Override the export header's declared embedding model. Pre-migration `.nxexp` files can carry a wrong label (GH #1370); use this to supply the true model instead of trusting the header |
| `--skip-existing` | Do not send the text or vector of a record whose chunk the target collection already holds: the stored chunk and vector stay, and the record still gets its owner row. Without it every record is written with the file's vector, which replaces a stored one |
| `--ack-external-embedder` | Accept that a document the file flags `sensitive` is written to a Voyage collection (RDR-243). Without it, an import of a flagged document into a Voyage collection, or into one whose embedder cannot be told, refuses before anything is written, naming the document; import into a bge collection with `--collection` instead, which needs no flag. With it the import runs and a one-line disclosure names Voyage (cloud mode: the managed tenant and Voyage). The flag is the file's, and also the catalog's: a document the catalog already flags under the same `source_uri` counts as flagged though the file does not say so, and a catalog that cannot answer reads as flagged (only a Voyage target asks) |

Non-conformant legacy chunk ids (16- or 32-char pre-migration ids that fail
the service backend's `chash` length constraint) are re-hashed to full 64-char
content-derived ids automatically (RDR-180); the CLI reports how many were
re-hashed.

**Owner registration:** `import` writes every chunk together with its owner row
(RDR-223, nexus-z0o2p.19), so a chunk is never stored without a catalog
document that owns it. Since RDR-192 Step 5 a chunk with no manifest row in
its own collection is invisible to search and get (the live(c) read
predicate), and the reaper deletes it after its grace window. The client needs
an engine that carries the RDR-223 routes (`append_many` with `complete`, the
`begin-many` manifest snapshot, supplied vectors). Against an older engine the
import stops before it has stored a chunk, says "the engine is older than this
client", and names the fix: upgrade the local engine (`nx upgrade`, then
`nx daemon service start`), or wait for the cloud engine deploy. There is no
fallback to the old write. An older engine's `begin-many` has already marked
the documents of its first page `indexing` by the time the client sees it has
no snapshot; the failed import marks them `failed`, and a rerun resumes
`indexing` and `failed` documents alike.

- The file is read three times: once to hash it (the hash is the fence's content
  hash, and how a rerun recognizes its own dead run), once to count the records
  of each owner group (the export's `owner` record field: `source_uri`, `title`,
  `content_type`, `position`; memory holds the counts, never the records), then
  to write. The counts say which page is a document's last.
- Between the count and the first page every owner group is resolved to its
  catalog document, found or registered. A document is counted once however
  many groups resolve to it (a live document holding both owner-tagged and
  legacy records, two legacy ids aliased to one document, a literal
  `nxexp://<target>/<uri>` identity beside the original that was copied to it):
  its count is the sum of theirs, so it is finished once, when all of its
  records have arrived.
- Pages hold up to 300 records (the combined-write request cap). The
  per-collection embed cap (64 for a CCE collection) does not apply: it bounds
  the engine's embedding time, and an import embeds nothing.
- Each page goes to the engine through the catalog manifest routes with the
  exported vectors: a document's first request replaces its manifest
  (`write_many`) and every later request appends to it (`append_many`), each
  carrying the page's chunks. A document written in a SINGLE request (its first
  page is its last) is written with the sweep on and its stamp in that same
  request; every other first request has the sweep off and no stamp. The engine
  embeds nothing; the model and dimension are checked against the collection,
  and an engine that embeds anyway fails the import. For a legacy two-segment
  target the request names the model the collection is registered with (the
  export header holds only a prefix-based guess, which in a local install is
  not the local model); the dimension check still applies.
- **Every payload chunk is written with the file's vector**, replacing the
  stored one when the collection already holds the chunk, including a chunk
  another live document shares (Sam, 2026-09-30). The engine counts the stored
  vectors that differed, and the command reports the count. Metadata is
  merged, not replaced, so keys another document's enrichment set on a shared
  chunk survive.
- A document is fenced (`index_state` `indexing`) before its first page. On
  its own last page the same request carries its deferred sweep (what the
  replace dropped from its previous manifest, from the snapshot the fence
  returns) and its completion stamp (content hash and manifest row count,
  verified by the engine), so a finished document reads `complete` while the
  import is still running, and `nx t3 gc` and `nx doctor` see it as done. A
  crash costs only the documents still open. A run that survives a failure marks
  the fences of at most 50 of them `failed` (there is no batch route; each is one
  request) and leaves the rest `indexing`, and the next run of the same file
  resumes both alike. The fence is not a lock: two writers on one document (an
  import beside an `nx index` of the same file, two imports of different files
  that share a document) are not supported. Their stamps are still verified, so a
  manifest the other writer changed no longer has the row count this run landed,
  the engine refuses the stamp, and the document is reported and stays
  `indexing`.
- A document whose superseded chunks the engine could not sweep (its sweep fails
  open) is complete, and the summary counts these documents; the old chunks stay
  stored, owned by no document, until `nx t3 gc` removes them.
- Importing into a collection other than the one the documents live in
  (`-c`/`--collection`) COPIES rather than moves: the source collection's
  documents are left untouched and stay live, and the target gets its own
  documents under `nxexp://<target>/<original source_uri>`.
- A legacy record carrying `meta.doc_id` (a pre-RDR-108 export with no
  `owner` field) keeps that document when it is still live in the target
  collection, and otherwise gets a new one scoped to the file
  (`nxexp://<target>/<file>#<doc_id>`).
- A record with no owner at all (an older export predating this field, or a
  live-but-unmanifested chunk the export could not resolve) is grouped under
  one document per import file, keyed by the target collection and file name.
- Two records of one document that claim one position keep both chunks: the
  later one goes past the document's highest position, so no legitimate
  record moves.
- **Keep-existing, and its one exception.** An import never replaces or
  extends the manifest of a document that already owns chunks (nexus-wbfpw.40).
  That document's current chunk list is what search shows; an older export
  imported over a re-put note would otherwise hide the correction. The file's
  chunks for such a document are left out of the import altogether (counted
  as skipped, and never stored ownerless). The command reports how many chunks
  were left out and names up to 5 documents. To restore a document from the
  file instead, delete it first, then import. A kept document another run left
  `indexing` or `failed` (another export, or an index run) is reported as
  unfinished, not as one "with a different chunk list", with the same remedy. The exception (Sam,
  2026-09-30): a document left `indexing` or `failed` whose recorded content
  hash equals THIS file's hash is the leftover of an earlier run of this same
  file that died. A rerun finishes it, with the append form (same file, same
  positions: each row is an upsert by position, so nothing is dropped and no
  chunk of the dead run is left without an owner while the rerun catches up).
  A document with another hash, or in any other state (`complete` included),
  stays kept.
- `--skip-existing` does not change ownership: a record whose chunk is already
  stored is sent without its text and vector, so the stored vector stays, and
  its owner row is still written; a chunk stored earlier without an owner
  gains one.
- An owner with no title (an export whose document had none) keeps its
  source URI as the registered document's title.
- `taxonomy__*` and `quarantine-*` targets are refused before anything is
  written: their ids are not chunk hashes and they have no catalog documents,
  so no chunk of theirs can be written with an owner row.
- If a document cannot be registered, written, swept or stamped, the rest of
  the import still completes; the command then fails, naming up to 5 of them
  (`source <URI>` for a group that could not be registered, `document
  <tumbler>` for one that failed while writing or stamping; a count of the
  rest). Running the same command again finishes the documents it left
  unfinished.

**Restoring a pre-migration (Chroma-era) backup:**

```
nx store import old-backup.nxexp
# Error: header claims 'voyage-context-3' (1024-dim) but vectors are
# 768-dim for collection '...' -- the header label is wrong (a known
# defect of pre-migration exports, GH #1370); re-run with --assume-model.
nx store import old-backup.nxexp --assume-model bge-base-en-v15-768
```

```
nx store import big-backup.nxexp
# interrupted (^C, a dropped connection, a killed process)
nx store import big-backup.nxexp
# finishes the documents the first run left open; documents it completed are
# kept as they are
```

---

## nx memory

T2 persistent memory (service-backed Postgres — see [nx daemon](#nx-daemon) below; the SQLite substrate is retired, RDR-158 P4). See [Storage Tiers](storage-tiers.md) for what T2 holds and how it bridges sessions.

```
nx memory put "auth uses JWT" --project nexus_active --title findings.md --ttl 30d
```

| Subcommand | Description |
|------------|-------------|
| `put CONTENT --project NAME --title NAME` | Write a memory entry |
| `get [ID]` | Read entry by numeric ID |
| `get --project NAME --title NAME` | Read entry by project + title |
| `search QUERY` | Keyword search (served by the engine's Postgres full-text index) |
| `list` | List entries (`--quarantined`: the quarantined entries instead, expired and replaced) |
| `delete` | Delete one or more entries, a quarantined one included |
| `expire` | Quarantine expired entries (hidden, not deleted) |
| `reap` | Delete the quarantined entries that carry a rollup mark |
| `restore ID` | Bring a quarantined entry back as a permanent entry |
| `summaries [ID]` | List rollup summaries, or show one by ID |
| `rollup --project NAME` | Summarize a project's expired entries by month and mark them for `reap` |
| `curate [--files] [--t2] [--agents] [--cold] [--days N]` | Report what to curate: memory files, T2 rows, reviewer memory (report only; stored in T2) |
| `promote ID --collection NAME` | Promote entry to T3 by ID |

**Chosen reads.** Every `get` raises an entry's `access_count`. A read that someone picked on purpose also raises `chosen_count` and stamps `chosen_at`, the signal that tells a note in use from one that only hooks and sweeps touch. `nx memory get` counts as chosen when both standard input and standard output are a terminal, so a person typing it counts. A pipe or captured output does not count. A script that inherits your terminal does count, so pass `--not-chosen` when a script reads a note on your behalf. Agent shells do not count: Claude Code's Bash tool has no terminal on either stream, and a Codex tool call is excluded even when it holds a pseudo-terminal, because its shell carries `CODEX_TOOL_CALL_ID` and a person's own terminal does not. `--chosen` counts the read whatever the terminal, and `--not-chosen` does not count it even at a terminal; giving both is a usage error and makes no read. The MCP `memory_get` tool always counts as chosen when it is given a title; `memory_search` and the title list never do.

**Quarantine (RDR-207, RDR-238).** Expiry does not delete. An entry past its TTL is quarantined: `get`, `search` and `list` stop showing it, but the row stays in the table. That is why an entry you expected to be gone can still exist while nothing finds it. A `memory_put` with `replaces` quarantines the entry it names in the same way, in the same write as the new entry. The replaced entry is never rolled up and never reaped: it stays until you restore it or delete it by id. `nx memory list --quarantined` shows it as "replaced", and `nx memory get --project P --title T` on its old title says it is quarantined and gives the restore command.

- `nx memory list --quarantined [--project NAME]` shows the quarantined entries with the time each was quarantined. An entry that also shows "rolled up" is covered by a rollup summary. An entry shown as "replaced" was quarantined by a replace and is never reaped.
- `nx memory reap` deletes only quarantined entries that carry a rollup mark, and removes their topic assignments. A replaced entry never carries a mark. It has no age horizon: an unmarked entry stays quarantined however old it is. It lists what it will delete and asks first; `-y` / `--yes` skips the prompt.
- `nx memory restore ID` brings an entry back as permanent. It does not re-enter its old TTL, and any rollup mark is cleared.
- `nx memory delete --id ID` (or `--project` + `--title`) deletes one quarantined entry outright. You do not restore it first. `--all` covers only live entries.
- `nx memory promote` reads the entry the way `get` does, so it reports a quarantined entry as not found. Restore the entry first, then promote it. Delete and promote differ because the design names delete as the way to remove a quarantined entry and names no promote for one.
- `nx memory summaries [ID] [--project NAME]` lists rollup summaries, or shows one with its source entry ids. A summary is kept after `reap` deletes the entries it covers. No verb deletes a summary; that is an operator's decision, taken in SQL.
- `nx doctor` reports a `memory.quarantine` row: quarantined entries without a mark, entries marked and waiting for `reap`, and the summary count. It is informational: it warns only when it cannot read the memory store at all, and shows "not applicable" on a box with no engine-backed T2.
- Against an engine older than RDR-207 these verbs exit with "the engine predates RDR-207 quarantine".

**`--mine` (put, get, search, list; RDR-253 Step 6):** work in this identity's own T2 project, `identity/<id>`, instead of `--project`. The project is keyed by the identity's id, never its name, so renaming a seat moves nothing. A delegated `claude -p` child reads its parent's project, as its identity scratch does, and cannot write it: `put --mine` from a delegated child is refused. Only a seat writes `identity/<id>`, and only its own: an ephemeral or delegated identity, and a seat writing another seat's project, are refused by the client before any request (`identity/<id>` is client-guarded, not fenced by the engine). Giving both `--mine` and `--project` is a usage error, and `--mine` from a process that holds no identity is an error that says so. `put` takes `--project` or `--mine`.

**`put` flags:** `--tags`, `--ttl` (default: `permanent`, reversed 2026-09-12 by nexus-473mx: a caller now asks for a clock explicitly; `--ttl 0` is rejected, not coerced), `--merge` (canonical-fact merge: fold into an existing high-overlap entry instead of creating a duplicate, non-destructive), `--merge-threshold FLOAT` (word-set Jaccard threshold for `--merge`, default: `0.5`)

**`list` flags:** `--project NAME` (filter by project), `-a` / `--agent NAME` (filter by agent name), `--quarantined` (list quarantined entries instead, expired and replaced)

**`reap` flags:** `-y` / `--yes` (skip the confirmation prompt)

**`summaries` flags:** `-p` / `--project NAME` (filter by project)

**`rollup` flags:** `-p` / `--project NAME` (required), `--dry-run` (print the groups and their summaries; write nothing)

`nx memory rollup` is the attended step that makes expired entries reapable. It groups one project's unmarked expired entries by month (entries a replace quarantined are skipped, and the engine refuses them as summary sources) and prints the groups before doing anything; the cost is one summarizer call (`claude -p`, the same path `operator_summarize` uses) per group. The month is that of each entry's timestamp, which is its last write, since a put or a merge refreshes it and no creation date is kept. A summary must contain every source entry's title, or that group is reported and left unmarked; this is a floor, not a check that the summary is faithful. A group that passes is stored as a summary and its entries are marked, one group at a time. A group that fails (the summarizer errors, the title check fails, one of its entries was restored or re-put while its summary was being written, or the engine refuses the summary) is reported, the other groups still run, and the command exits nonzero. Marking deletes nothing: `nx memory reap` does that later, and `nx memory restore` still brings an entry back until then.

**`curate` flags:** `--files`, `--t2`, `--agents`, `--cold` (each selects a section; with none, the first three run), `--days N` (default 30; the window for the transcript-backed rows)

`nx memory curate` (RDR-238) prints a curation report and stores it in T2 as `<repo>/curation-report-<YYYY-MM-DD>` with a 90-day TTL (tag `curation-report`; the repo name is the primary checkout's, so a worktree reports under it). A run that selects fewer than `--files`, `--t2` and `--agents`, or that adds `--cold`, stores `<repo>/curation-report-<YYYY-MM-DD>-<sections>` (for example `-files`, `-t2-agents` or `-files-t2-agents-cold`) instead, so a partial run never replaces the day's full report and a default run never replaces a cold one. It only lists: it deletes, quarantines and edits nothing, and it exits 0 whatever it finds. A section that cannot run (T2 unreachable, no memory directory) prints one `not available: <reason>` line and the others still run. The 90-day TTL puts each report on RDR-207's quarantine path; only a rolled-up row is ever reaped, so old reports stay quarantined.

`nx memory gate-rollup --rdr N (--phase P --beads b1,b2,... | --all) [--project REPO] [--dry-run]` (RDR-209 Phase 3) lists a phase's gate records and writes a pointer record to T3. The bead list is the `Item N = <bead-id>` lines of the `phase-review-gate` close step; `--all` (the `rdr-close` step) takes every phase of the RDR by its `rdr:<NNN>` tag instead. It makes one read of the repository's project (`--project`, which must be the repository the command runs in, the default; a name ending `_rdr` is refused) and prints how many rows it examined and how many carry `kind:gate` and matches whole tags: a gate record has the tag `kind:gate` and belongs to a listed bead with `bead:<id>`. With `--phase` it also lists an older record that has no tags when its title holds a listed bead id as a whole token (`nexus-1` is not found in `nexus-12`, a parent id is not found in its child's). The pointer is a T3 note in the knowledge subject `nexus-rdr-research`, category `gate_pointer`, titled `gate-records-rdr-<NNN>-phase-<P>` (`-all` with `--all`), so a rerun replaces it. Each listed record's full text is first written to T3 as a note of its own (category `gate_record`, titled `<project>/<T2 title>`, split into parts titled `... (part 2)` when over the cap), read back and compared with the record; one that already reads back whole is not rewritten, and an unmapped record is not archived. The pointer lists each record's project, title, kind, bead, reviewed sha, verdict, timestamp (as the read returned it), archive title and part count, and under `unmapped` the records it can select but not tie to a bead: a `kind:gate` record of the RDR with no `bead:` tag (under `--phase`, one whose title names the phase) and a record whose verdict cannot be read. An unmapped record gets no TTL. A pointer over the 16,384-byte store_put cap is written as parts titled `<title>`, `<title> (part 2)` and so on, and a rerun that needs fewer parts names the older ones as stale. The run refuses an open phase (the RDR is not closed, or the phase heading has no close marker) and a bead whose newest record is `partial` or `not-justified` unless `--accept-open <bead>` names it (repeatable; the pointer records it; a bead is named only with Sam's stamp for it, RDR-209 Step 2.3), before it writes anything; a record an earlier pointer listed that the read no longer lists (the reap deleted it) stays in the new pointer while its archive reads back whole. `--dry-run` runs those checks, prints the listing and writes no TTL and no T3 note (it records its count). Once the archives are written and the pointer has read back, the command gives each listed record that has no TTL `ttl=30` (RDR-207's quarantine, rollup and reap then retire it), through the verbatim import route, so content, tags, agent, session, `access_count`, `last_accessed`, `chosen_count`, `chosen_at` and the timestamp stay as they were (the route also clears the quarantine stamps and re-stamps the row's identity with the caller; the chosen pair is not sent, so a chosen read that lands during the run keeps its count); it reads the rows back and names any field that differs, except that a `chosen_count` that rose or a `chosen_at` that moved later since the read is accepted. A record with a TTL already is left alone, and so is a record a person restored (`nx memory restore` clears the TTL): the pointer marks each record a run gave a TTL, so a rerun names the restored one (`restored, left alone`) and does not give it a TTL again, a record with no bead or no readable verdict is unmapped and keeps none, and nothing is written to `<repo>_rdr`. A real run that would write a TTL refuses, writing nothing, unless a `--dry-run` of the same RDR and phase (or `--all`) has recorded its count (one T2 row in `<repo>`, `gate-rollup-count-rdr-<NNN>-phase-<P>` or `-all`), the run passes `--counted N` with that count, and every candidate is a record the dry run counted; the count goes to Sam first and the real run waits for his word. `--dry-run` writes one T2 count row, no TTL and no T3 note, and lists the records the run would give a TTL with their timestamp and `access_count` and reports how many the engine's expiry rule (`ttl * (1 + ln(access_count + 1))` with the natural log, the age in whole seconds, strictly past; a row with no timestamp is skipped) would quarantine at the next sweep.

**At session start** (RDR-238 Phase 3 Step 1): where the memory directory holds `MEMORY-ondemand.md`, the SessionStart output (from `nx-hook session-start` and `nx hook session-start` alike) ends with at most one line, for the first of: `MEMORY.md` over its token budget (its bytes / 4), a memory file in neither index nor linked from a file one of them names, a file another file's `replaces:` frontmatter names that still exists, or an index link to a missing file. The budget is `memory.index_budget_tokens`, a key directly under a top-level `memory:` line in the primary checkout's `.nexus.yml` (the memory directory is the primary's, so a worktree's own `.nexus.yml` does not set it); a missing key, a value that is not plain digits or is zero, flow style (`memory: {...}`) or a nested key means 1500. It uses the same directory and the same scan as `--files`, prints nothing when they are clean, reads nothing beyond one listing in a directory without `MEMORY-ondemand.md`, and never blocks a session (an unreadable directory or index is logged to `hook.log`). It runs inside the session-start hook, so `hooks.json` gains no entry; `nx-hook memory-curation-check` runs it alone.

- `--files` reads the repository's Claude Code memory directory. The directory is found by `nexus._hook_runtime.memory_dir.memory_dir`, the function the SessionStart curation hook shares: `autoMemoryDirectory` from `.claude/settings.local.json`, `.claude/settings.json` (in the working directory, then the primary checkout) or `<config dir>/settings.json` when one holds an absolute or `~/` path to an existing directory; otherwise `<config dir>/projects/<key>/memory`, where `<config dir>` is `$CLAUDE_CONFIG_DIR` or `~/.claude` and `<key>` is the primary checkout's absolute path with every non-alphanumeric character replaced by `-`. A linked worktree reports its primary's directory; the primary is found by reading `.git` (a directory, or a `gitdir:` file and its `commondir`), with no process spawned, and git is asked only when `GIT_DIR` or `GIT_COMMON_DIR` is set, a `GIT_CEILING_DIRECTORIES` entry lies above the working directory, or the layout is unrecognised. The section lists: files named in neither `MEMORY.md` nor `MEMORY-ondemand.md` (the two index files are never listed, and are exempt from the size check); files over 8192 bytes; index links naming a missing file; files that another file names in its frontmatter `replaces:` and that still exist (the writer should delete the old file); and **likely near-duplicates**, for you to review and never acted on. There is no rule that infers a file was replaced without saying so (Sam's decision S-7); a file declares supersession with `replaces: <slug>` in its frontmatter, and the near-duplicate list is the only help for the ones that did not. The near-duplicate measure is the Jaccard overlap of the tokens of each file's frontmatter `name` (its file name if absent) and `description`: lowercase `[a-z0-9]+` words of two or more characters minus a short stopword list; a pair is listed at overlap 0.5 or more, and a file with fewer than four tokens is not compared. Read counts come from RDR-240's `transcripts` procedure, query `memory`, over this repository's sessions (project `repo`: the main checkout and its worktrees), every page joined (nexus-qo7ie.18). The window is `--days` back from now, capped at 30 days because Claude Code keeps transcripts about that long, and capped again at the oldest session of the repository still on disk (a shorter `cleanupPeriodDays`, or a young repository); the report prints the span and why it was capped (`covered <since> .. <until> (requested 60 days, capped at 30: transcripts are kept about 30 days)`). A session counts in the window that holds its first record, as the procedure counts it, so the list is headed `no Read-tool open or subagent load in any session that started in the window`, and the report prints how many sessions started in it: a session started earlier and resumed inside the window is not counted. What counts as a read is a `Read` of the file, or its load into a subagent's instructions; a write is not a read, and a file read with `cat`, `grep` or `sed` through Bash, found by Grep, or attached to a prompt is not counted either (the report prints this under the list). `MEMORY.md` is excluded, since it loads every session. Then come T2 reads per title from `memory_get` calls and searches per project from `memory_search` calls (a search names no title). When records were cut the report says the counts are floors. Those rows print `not available` and the reason, never an empty list, and the command still exits 0, when: the procedure runtime is missing or the query fails; no session of the repository started in the window; the memory directory has no `/memory/` path component (a relocated `autoMemoryDirectory`), since the query recognizes memory files by it; or on native Windows, whose paths it does not match.
- `--t2` reads every live row of the repository's T2 projects (the repo name and `<repo>_*`; one large read for a big project) and lists the rows that a later row names as replaced: a line in the later row's title or body of the form `replaces: <title>` or `supersedes <title>` (several titles separated by `,` or `;`, or in backticks), where the title matches a row of the same project exactly and is older than the row that names it. Rows carrying an audit tag from the AUDIT_TAGS table (`src/nexus/tables/audit-tags.toml`, whole-tag match) or matching its title backstop are skipped, and the count skipped is printed. A title that is only a number (`100`, `RDR-107`: an incidental number after `supersedes` names an RDR, not a row) is never a candidate, and neither is a row already tagged `superseded`. The read returns live rows only, so a quarantined row is never listed. It also prints the RDR-209 Phase 3 Step 4 census: gate records (tag `gate` or `kind:gate`, in `<repo>` and `<repo>_rdr`) older than 30 days, with no TTL, whose phase is closed. The record's RDR is its `rdr:<NNN>` tag, or the leading number of its title in `<repo>_rdr`. It is flagged when that RDR's frontmatter `status` is `closed`, or when every phase its title names is a closed phase of that RDR (nexus-qo7ie.28; RDR-209 Phase 3 Step 4): the title's `-p<N>` or `-phase-<N>` pieces name the phases (`rdr-238-p3a-critique` is Phase 3a; a sub-phase counts as closed when its phase is, but a closed 3a does not close Phase 3), and a phase is closed when its own `## Phase N` to `#### Phase N` heading carries a parenthetical or dash-led CLOSED, SHIPPED, DONE or COMPLETE, the marker the `phase-review-gate` close step writes (`### Phase 3 (CLOSED, 2026-11-06)`). A record of an open RDR whose title names no phase is not judged. Both are read from the working tree's RDR directory (`docs/rdr`, or the first `indexing.rdr_paths` entry in `.nexus.yml`). A gate record that maps to no RDR is counted and not judged.
- `--agents` reads each `<config dir>/agent-memory/<agent>/` directory that holds a `MEMORY.md` (the reviewers' own memory). Per directory: index length (the reviewer definitions say to keep it under 40 lines, so 40 or more is flagged); entries (`- [title](file.md) ...`) whose line and linked file name no repo (one of `repo: <name>`, `learned in <name>` or `<name> repo`; a generic word such as `whole`, `this`, `any`, `git` or a language name like `Java` is not a name, so `whole repo` and `the Java repo` do not count); and four signs of concurrent-write damage, since two sessions running one reviewer edit one `MEMORY.md` and the last writer wins: a duplicate entry (an identical line, or two entries linking one file), a truncated last line (no final newline and a bullet that does not close, down to a line cut to just `-`), a dangling entry (links a file the directory lacks), and an orphan file (no index line names it).
- `--cold` lists each store with no write and no use in the window (`--days`, capped as for `--files`), one row per store: store, last write where it has writes, last use, size, owner. Counts come from RDR-240's transcript queries, each run once per report, so `--files` and `--cold` together read the `memory` query once per section; `--cold` reads up to three queries (memory, tools, loads) and is the slow section. Six kinds: memory files (used by a Read or a subagent load, written by a Write or Edit or an mtime in the window), T2 namespaces (the repo's projects; used by a `memory_get` of a title, a `memory_search` naming the project (one naming none is credited to no project: the engine stamps `last_accessed` only on the rows it returns) or a row whose `last_accessed` is in the window, which the engine stamps on every tracked get and on each row a search returns, Bash `nx memory` ones included; written by a row timestamp; the repo's own namespace reads as written after the first run because the stored report lands there, and the namespaces the SessionStart prefix scan reads at every session start, the 3 newest rows of up to 5 of them, read as used because that tracked get stamps `last_accessed`), MCP tools of the `nexus` and `nexus-catalog` servers (the registry diffed with the calls, keyed by server and short name, so a tool never called is listed, with its definition size in tokens), CLI verbs (the click tree diffed with the `nx` commands found in Bash text; a group's child is `nx group verb`) tracked nested `CLAUDE.md` files never loaded by a `nested_memory` or `instructions` attachment (size in tokens, bytes/4), and tuple subspaces (below). A tool or verb the plugin runs outside a model's tool calls never shows in the transcripts, so it is printed as "invoked by a hook, not seen in transcripts" (the `mcp_tool` entries of `conexus/hooks/hooks.json`, and the string-literal `nx` argvs in the plugin's hook scripts and in `src/nexus/hooks`) or "run by a slash command, not seen in transcripts" (the `!nx ...` lines of `conexus/commands/*.md`), not as cold; both sections end with a limits line (hooks and subprocesses, terminal and CI use, `bash -c` and `ssh` bodies, a group option before the sub verb, other repositories' sessions). Not judged, and said so: a nested `AGENTS.md` with no CLAUDE.md beside it (Claude Code loads only `CLAUDE.md` on demand), tracked fixtures (files below `tests/`, or under a `fixtures` or `e2e` directory; `tests/CLAUDE.md` itself is judged), nested files symlinked to the root instruction file, and on-demand `.claude/rules/*.md` files. K6 (nexus-qo7ie.5): always-loaded items carry no "never used" claim and are excluded: `MEMORY.md` and `MEMORY-ondemand.md` as a whole (an index line counts as used when its linked file is read), the root `CLAUDE.md` and `AGENTS.md`, every file an `instructions` attachment loads, and tool definitions as injected text; the report prints this and how many `instructions` files it saw. Uses are counted in this repository's sessions only. Without the procedure runtime, on a failed query, with no session of the repository started in the window, with a tools, memory or loads query that returned no rows for sessions that did start, or for a memory directory or path the query cannot recognize (no `/memory/` component, native Windows), the affected kinds print `not available` and the reason, never a cold list, and the command exits 0; cut records are named because they bias the counts low (a store used in one may be listed). Tuple subspaces (RDR-238 Phase 3 Step 3b, from RDR-239's dictionary view) come from the engine, not the transcripts, through the same client calls `nx tuple dictionary` uses (`registry(doc=True)` and the census): a concrete subspace is listed when its newest post (`newest_created_at`, which spans consumed and expired rows, so a take-enabled subspace that reads zero live rows is not cold while it is posted to) is older than `--days` (used as given, not capped or clipped to the transcripts' coverage, since the census is not transcript-bound), with its last post, its available, claimed, consumed and dead counts, and its owner, the template's `writers` as the doc lists them (last use is `n/a`: the census records no read time). After the rows, a template with no verified writer (its `writers` empty, or every entry starting with `Unverified: `, which is how `board/<topic>` and `queue/<name>` read today) and no subspace in the census is listed by name; a subspace whose rows are all consumed or expired still counts as a subspace. An engine that serves no doc for any template prints `tuple subspaces: not available: the engine predates the dictionary`, still lists its cold subspaces with the owner unknown, and judges no template; an unreachable engine prints `not available` and the reason. The tuple row does not depend on the transcripts, so it runs when the transcript kinds are not available, and the command exits 0 in every case.

**`promote` flags:** `--collection` (required), `--tags`, `--remove`

`nx memory promote` writes the promoted note to T3 and its catalog manifest in one request to the engine, through the same note writer MCP `store_put` uses. No chunk is ever stored without its catalog owner, and a failed promote leaves the document's previous version as it was. The T2 entry is deleted (with `--remove`) only after the engine confirms the note is stored and stamped complete. If the write fails, or the outcome cannot be confirmed (a timeout, or the engine accepting the write but refusing the completion stamp), the command exits 1 and the T2 entry stays, `--remove` or not. The message is the one `nx store put` prints for the same outcome (see its table under `nx store`): "retry is safe" means the engine refused and nothing was stored, a refusal the client made before sending (a missing Voyage key, a stale embedding profile) leads with its remedy, and "could not confirm" means the note may already be stored and a retry is an idempotent re-write. A promoted note longer than the embedding model's token window is stored as several chunks, and the command prints `, N chunks` after the id.

**`search` flags:** `--project NAME`

**Degenerate queries now fail loud instead of returning a silent empty result** (nexus-senub, engine v0.1.69+): a query with no searchable terms — every word an English stopword (`nx memory search AND`) or punctuation-only — used to come back as an ordinary `No results found.`, indistinguishable from a real empty result. The engine now returns `400 {"code": "no_searchable_terms", ...}` for this case and `nx memory search`/`search_glob`/`search_by_tag` exit non-zero with a clean error message instead. This is corpus-dependent, not a blanket rejection: a stopword-only query can still resolve a real hit through the title/tag index (which doesn't strip stopwords) and return normally — only a search that finds nothing AND has no searchable content-side term hits the 400. Older engines fail open to the prior silent-empty-result behavior (no version gate).

**`delete` flags:**

| Flag | Description |
|------|-------------|
| `-p` / `--project NAME` | Project namespace |
| `-t` / `--title NAME` | Entry title |
| `--id ID` | Numeric row ID |
| `--all` | Delete all entries in `--project` (requires `--project`) |
| `-y` / `--yes` | Skip confirmation prompt |

`--id` is mutually exclusive with `--project`, `--title`, and `--all`. Confirmation prompt shows `project/title` and content preview before deleting.

---

## nx scratch

T1 ephemeral session notes (PG-backed storage-service session, shared across agents; no in-process opt-out — nexus-4lkmz).

```
nx scratch put "hypothesis: cache invalidation is stale"
```

| Subcommand | Description |
|------------|-------------|
| `put CONTENT` | Store ephemeral note |
| `get ID` | Retrieve by ID |
| `search QUERY` | Search scratch notes |
| `list` | List all notes |
| `delete ID` | Delete one entry by ID prefix (no prompt) |
| `flag ID` | Mark for auto-flush to T2 at session end (accepts the 8-char ID prefix `list` shows) |
| `unflag ID` | Remove flush mark (accepts the 8-char ID prefix) |
| `promote ID --project NAME --title NAME` | Promote to T2, report `action=new` or `overlap_detected` |
| `clear` | Delete all scratch notes — prompts with an entry/flagged count unless `-y`/`--yes` (scripts must pass `-y`) |

**`--scope session|identity` (before the subcommand, default `session`; RDR-253 Step 6):** `nx scratch --scope identity list` works in the scratch of this session's identity, the T1 scope `identity:<id>`. It survives `/clear` and a restart and lasts as long as the identity; a session's end never closes it. Writes are fenced: only the identity's own process may write (the engine checks the identity token and its generation). Reads are open. A `claude -p` child with a delegated identity reads its **parent's** identity scratch and cannot write it. A process with no identity gets an error naming that, never the session scope. `put --persist`, `flag` and `clear` are refused with this scope (nothing flushes at a session's end that never ends, and the engine never closes the scope, so `clear` would report success and delete nothing: delete entries one by one); use `promote` to copy an entry to T2. The `scratch` MCP tool takes the same choice as its `scope` argument, refuses `persist` for it, and `scratch_manage` takes `scope` too (`promote` only; `flag` is refused).

**`put` flags:** `--tags` (comma-separated), `--persist` (auto-flush to T2), `-p` / `--project` / `-t` / `--title` (explicit T2 destination)

**`flag` flags:** `-p` / `--project` / `-t` / `--title` (explicit T2 destination)

**`search` flags:** `--n N` (max results, default: 10)

**`promote` output and semantics:** `nx scratch promote` echoes the
promotion result as `Promoted <id> -> <project>/<title> (action=<ACTION>)`.
Two actions are possible today:

- `action=new` — no similar entry found under the target project. Clean write.
- `action=overlap_detected` — a keyword scan (PostgreSQL full-text search) found a similar entry in the
  target project under a different title. The new row is **still** written to
  T2 as a separate entry — the report is an advisory, not a rejection.
  Agents should decide whether to manually merge via `memory_consolidate(action="merge", ...)`.

The underlying `T1.promote()` method returns a full `PromotionReport` dataclass
with `action`, `existing_title`, and `merged` fields. The CLI surfaces only the
`action` field; the full report is available to agents through `scratch_manage`
and Python API callers. See [Storage Tiers § Progressive Formalization](storage-tiers.md#progressive-formalization-rdr-057).

**Wall-clock budget (`NX_T1_CLI_BUDGET_S`, default 60):** every bare-CLI
scratch operation runs under a total wall-clock budget covering the
session-token mint/borrow and any 401 self-heal retry legs. Past the budget no
further leg starts and the command fails with a "T1 service slow/unreachable"
remedy pointing at `nx doctor`; an operation slower than 5s emits a visible
slow-path warning. `0` (or negative) is the strictest setting — no retry legs
ever — not unlimited.

---

## nx ci

CI results: develop and main from the CI board, any other branch from GitHub's check-runs.

### nx ci wait

```
nx ci wait <sha> [--timeout MIN] [--fresh | --latest-attempt] [--repo REPO] [--branch BRANCH] [--gh-repo OWNER/NAME]
```

Waits until the CI runs for `<sha>` (a full sha, or a prefix of at least 7 hex digits) have all completed, then prints one line: the sha, the outcome, each run's workflow and conclusion, and the run URL. It parks on `board/ci/<repo>-<branch>--done`, where `<repo>` is `--repo`, else the repository name of the `origin` remote, and the GitHub reads go to `--gh-repo`, else the origin remote's owner and name (there is no default repo or owner; with none to read the wait exits 5 and names the flag; the repo name is lower-cased, as the adapter writes the topic, an explicit `--repo` included). `<branch>` is `--branch`, else `develop` when `refs/remotes/origin/develop` exists, else the branch `refs/remotes/origin/HEAD` points at; with neither the wait exits 5 and names `--branch`) (the CI board's wake topic; tuple reads under the engine's 25 s park cap). A row already on the topic counts; when a rerun gave the sha more than one row, the newest is used. `--fresh` counts only a row that arrives after the wait starts: use it for a wait on a rerun, while the earlier attempt's row is still on the topic (rows stay a day). `--latest-attempt` follows a re-run instead: a row counts only when GitHub's push runs for the sha show no newer attempt of any run in it (for a capped row, no dropped run on a later attempt either), so the wait reports the latest attempt, never the one it replaced. While a newer attempt exists the wait goes on for its row, reading GitHub at most once a minute and the board between reads, so a new row is noticed up to a minute late. When two reads in a row show every run finished but its row has not come (a dropped wake), the result is read from GitHub, marked `(no board row for the latest attempt: read from GitHub)`; at `--timeout` with a newer attempt still running it exits 2, saying only a replaced attempt's row is on the topic. A failed GitHub read is retried at the next minute and never accepts a row; when no read worked by `--timeout`, the row found is printed with `(latest attempt not checked: GitHub could not be read)` and a green one exits 4, not 0. A prefix sha works throughout (GitHub is read by the row's full sha). A re-run requested a moment before the wait may not be on GitHub's listing yet, and then the earlier attempt's row is accepted: start the wait once `gh run view` shows the re-run. It cannot be combined with `--fresh` (exit 5) and is ignored in GitHub-only mode, which reads the latest attempts already. Run it as a background command after a push: its exit is the wake, which is how a session launched without the Claude Code channel learns its CI result (`scripts/git-push-develop.sh` prints the command after `PUSH_OK`, on stderr, beside the `tuple_subscribe` call for a session with the channel).

The outcome reduces GitHub's own run conclusions with no policy of ours: failure if any run is `failure`, `timed_out`, `startup_failure` or `action_required`; else cancelled if any is `cancelled` or `stale`; else success (`success`, `neutral` and `skipped` count as success). Required checks and flake judgment stay with the reader. When the row carries the board's own `outcome` and it disagrees with that reduction, both are printed and the exit is 4. A row written before the board carried conclusions (its runs are `[run_id, attempt]` pairs) gets them from one `gh api` read per run attempt, after the row arrives. The row's `n` counts every run; the board caps a row at 1024 bytes by dropping its highest run ids, so a row can list fewer runs than `n`. A listed failure settles such a row. Otherwise the sha's push runs on `--branch` are read from GitHub once and used only when they are the board's runs by identity: exactly `n` runs, the listed ids with the attempts the row names, and every missing run on its first attempt. Anything else (GitHub unreadable, a run rerun since the row was written) exits 4, and the line says how many of `n` runs were listed. A row whose `n` is not a whole number, at least 1 and at least the runs it lists, is malformed and skipped, like any malformed row, so an earlier row for the same sha can answer instead.

The board wake is best effort: a run set the adapter could not fold posts no row. So when no row has come by `--timeout` (default 60 minutes, at most a day) and the sha is a full one (and the wait is not `--fresh`, since GitHub cannot tell a rerun that has not started from the attempt it replaces), it reads the sha's push runs from GitHub once: if every run has finished it prints their outcome, marked as read from GitHub, with the usual exit code; otherwise it exits 2 saying how many are still running. A board read that fails because the engine is unreachable, times out or answers 5xx or 429 is retried every 5 seconds until the deadline; any other failure ends the wait at once. The deadline read asks for the sha's push runs on `--branch` only, so the same sha's runs on main or a release tag do not count.

| Exit | Meaning |
|---|---|
| 0 | every run succeeded |
| 1 | a run failed |
| 2 | no row for the sha before `--timeout`, and GitHub does not show every run finished |
| 3 | runs were cancelled or stale and none failed |
| 4 | a conclusion could not be read, is one this table does not know, or disagrees with the board's outcome; or the board row was capped (its `n` counts more runs than it lists, none listed failed) and GitHub's runs for the sha are not exactly the missing ones |
| 5 | the wait could not run: not a sha, a sha the current checkout does not hold (or an ambiguous prefix) when the origin remote would name the board's repo or the GitHub repository (run from a checkout of the sha's repository, fetching first, or give `--repo NAME --gh-repo OWNER/NAME`), a sha the GitHub repository answers 404 or 422 for, asked twice 5 s apart (before the board wait; a lookup that cannot be made does not refuse), no tuple store, a refused board read, or the engine unreachable until the deadline, or a `--gh-repo` that is not `OWNER/NAME` (checked before either mode), or no `--repo` and no origin remote with a repo name to read it from, or a `--repo` that is not the origin remote's repository with no `--gh-repo` (there is no default repo or owner: the wait refuses and names the flag) |

Click's own usage errors (a missing sha, `--timeout` out of range) exit 2, as for every `nx` command.

**GitHub-only mode.** The board has CI topics for `develop` and `main` only. For any other `--branch` (a release or feature branch, whose CI runs on `pull_request` events the board never sees), or when the engine refuses the topic as unknown, the board is skipped and the wait reads the sha's check-runs from GitHub (`gh api repos/<gh-repo>/commits/<sha>/check-runs --paginate`, all events, the latest run of each check). Reads are about 60 seconds apart and never closer, so a wait is a request a minute, plus one read at the deadline's edge; a read that would fall after `--timeout` is skipped. A finished set that includes a failure is reported at once. Any other finished set is reported only when two consecutive reads list the same completed check-runs, so a workflow that registers within one read interval is not missed; the cost is one extra read, 60 seconds. A sha with no check-runs yet waits. When a watched branch falls back, the time already spent on the board counts against `--timeout`. The result line ends `(GitHub only: the board was not used for <branch>)` and names the check-runs that did not pass. `--fresh` is ignored. `--gh-repo` must be `OWNER/NAME` (default `Hellblazer/<repo>`).

| Exit (GitHub-only) | Meaning |
|---|---|
| 0 | every check-run completed as success, neutral or skipped, on two consecutive reads |
| 1 | a check-run failed (`failure`, `timed_out`, `startup_failure`, `action_required`) |
| 2 | `--timeout` passed with check-runs still running, unconfirmed, or none listed |
| 3 | check-runs were cancelled or stale and none failed |
| 4 | a conclusion is missing or one this table does not know |
| 5 | GitHub could not be read: at once for `gh` missing, HTTP 401, 404 or 422 or a login prompt; after 3 consecutive failed reads with the same error; or at the deadline when no read worked. The line names the last error. Also a `--gh-repo` that is not `OWNER/NAME` |

### nx ci ack

```
nx ci ack <sha> [--base BASE | --topic BASE--owner] [--not-mine [--note TEXT]]
```

`--base` names the board of any repo (`--base halcyon-main` acks on `board/ci/halcyon-main--owner`). With neither `--base` nor `--topic` the command reads the repo name from the `origin` remote (the last path segment of its URL, `.git` dropped: `git@github.com:Hellblazer/halcyon.git` is `halcyon`, the repo part of the board's name as in `nx ci wait --repo`), reads the owner post of each board the CI adapter posts for it (`<repo>-develop`, `<repo>-main`), and uses the one with an open red. An ack has no push branch to tell the boards apart, so with an open red on none or on both it refuses and names `--base`; with no origin, or one with no repo name, it refuses and names `--base`. No repo is a default: a plain `nx ci ack` outside a nexus checkout never reads nexus's board. `--topic` is the same post spelled whole, and giving both is refused. The ack, the disclaim and the `nx group ack-times` display read whatever board they are pointed at and name no repo.

`--not-mine` says the red is not yours instead of acknowledging it. The row is `kind=disclaim` (same subspace, same sha handling, same owner check, same `from=<your identity id>`), and `--note` adds one line (at most 200 printable characters, no control characters) as the row's body. Since engine-service-v0.1.201 a disclaim from the red's current owner hands the red on at once, as a missed deadline does (reason `disclaimed`), and a disclaim from anyone else is ignored (so the verb refuses a caller who is not the owner). The first hand-on goes to next up: the pusher of a later suspect commit (a push after the last green up to and including the red commit; a fix pushed after the red commit does not count), if that pusher is a live member other than the owner; else the leader if live and not the owner; else the first live member in join order other than the owner. With none, on a second disclaim or a missed deadline after a hand-on, or for a red the stamper could not evaluate, it escalates to the leader if live, else the first live member, which can be the disclaimer again. An escalated red is not handed on by a disclaim, and the verb refuses. A red cannot be addressed to a chosen session: `--note` is shown, never used to route it. An ack only says "seen"; a disclaim says "someone else should take this". `nx group ack-times` lists a red's disclaims (`disclaims` in `--json`, one `disclaimed by` line each) and never counts one as an ack; a disclaim that is not from the owner's stamped session is marked `(ignored: not the owner)` (`counted` false in `--json`, null when the poster could not be resolved).

Acknowledges a red develop: posts the owner's `kind=ack` row on `board/ci/<topic>` with `from=<your identity id>`, the full sha and a fresh nonce, and prints `acked <sha7> on <subspace> as <identity>`. `<sha>` is the red's sha or a prefix of at least 7 hex digits; it is resolved against the tips of the CURRENT red on the owner post (the `sha` of each of its owner rows; a red that a newer one replaced or a `clear` row ended is not open, and a `suspects` entry is not a tip), and refused when it is no tip of it, when it is ambiguous, when no red is open, or when it is not 7 to 40 hex digits. It also refuses a caller who is not the red's current owner (`the red is owned by iN (alias); an ack from iM counts for nobody`), because the engine counts an ack only from the owner. With no identity the command refuses (`nx identity show` says whether the session holds one). The engine counts the row's sender-session stamp, never `from`; `from` is a label people read (`nx group ack-times` does not read it), and this verb writes the identity id there, never a name. A delegated child (a `claude -p` process with an identity of its own) is checked and signed as its parent, the identity the engine counts its session for; one whose parent cannot be read is refused. A `kind=owner` or `kind=clear` row that a session wrote, not the engine (`from` other than `engine`, or a sender-session stamp), is ignored when finding the open red, as the engine ignores it. The `ci_develop_red` aura's state line ends `Ack: nx ci ack <sha7>`. `--topic` names the owner post and must end `--owner`.

### nx ci check-hold

```
nx ci check-hold [--base <repo>-<branch> | --remote origin --branch <branch>] [--tip <sha> ...] [--red-fix <reason>] [--release-pr-ci]
```

Says whether this session may push now (RDR-252, the push script's hold-your-pushes check; `scripts/git-push-develop.sh` is its first caller and passes `--base nexus-develop`). While a red is open on `board/ci/<base>--owner` (the red `nx ci ack` reads), only its owner and the pusher of one of its suspects may push. A suspect's pusher is the identity the push record's sender-session stamp maps to; `from` on a push record is never read. A caller with no identity is held like any other non-owner, and the refusal says so and names `nx identity show`; a caller whose identity could not be read (a delegated child whose parent is unreadable, a failed token read, or a failed read of its identity record, which `nx ci ack` still answers with the token's own id) is not that caller and is never refused: one `PUSH_GATE_UNCHECKED` line on standard error says what failed. Anyone else gets `PUSH_REFUSED_DEVELOP_RED` on standard output (naming the owner and the red's sha) and exit code 13; a suspect whose push record is missing, or whose stamp is no session id or one the session index does not hold (its own 404), is named as unattributed with the way out (`--red-fix`) and does not stop the rest of the check; only a real read or lookup failure (an exception or a transport error) makes the check unchecked. `--red-fix <reason>` overrides it (a reason that is blank once cleaned counts as no flag: the push is refused and told to give one): the command prints one `PUSH_RED_FIX_APPLIED <reason> (...; the hold was overridden)` line and exits 0, or one `PUSH_RED_FIX_UNNEEDED <reason> (not needed: ...)` line when nothing held the push; the reason is cleaned to one line first. The push script matches `PUSH_RED_FIX_APPLIED ` exactly as a line prefix to decide the reason goes into the push record. A failed read of the red or of the push records is one `PUSH_GATE_UNCHECKED` line on standard error and exit 0. `--base` is never defaulted, and one you give is lower-cased like a derived one (so are `nx ci ack --base` and `--topic`): without it the base is derived as `<repo>-<branch>` from the `--remote` URL's repo name and `--branch` (`nexus-develop` for Hellblazer/nexus pushing develop), and a base that cannot be derived (no such remote, an unparseable URL, no `--branch`) is refused with exit 2, naming `--base`.

`--release-pr-ci` also reports an open PR into main from a `release/*` branch whose CI is queued or running, read through `gh` after the red: one `PUSH_HOLD_REPORT release-pr-ci <run>` line on standard output for each such run, naming the PR, the workflow and `gh run watch <run>`. Report mode, owner release: it never refuses a push. The `gh` calls share a 5 s deadline, and a read that fails is one `PUSH_GATE_UNCHECKED release-pr-ci` line on standard error. `scripts/git-push-develop.sh` passes the flag, and runs the check again without it when the installed nx predates it.

### nx ci record-push

```
nx ci record-push [--base <repo>-<branch> | --remote origin --branch <branch>] --from-sha <sha> --to-sha <sha> [--count N] [--red-fix <reason>] [--skip <check>=<reason> ...] [--proof-info <leg>=<tree12>,<started>,<seconds>,<host> ...] [--release-ci <count line>] [--claim-sha256 <hex>] [--join-group <group>]
```

`--claim-sha256` takes the sha256 (64 hex digits) of a one-time claim code and writes it into the body as `claim_sha256`. `scripts/git-push-develop.sh` passes it for a push made from a Codex shell (`CODEX_THREAD_ID` set), prints the code once, and the thread that holds the code claims the push with the Codex-only `ci_push_claim` tool, which makes the engine count that thread as the pusher (nexus-o5x5r). Only the hash is written, on the stamped record and on the minimal fallback; the code is never an option of this command.

`--release-ci` takes the release-PR CI count line the push saw (release PRs, runs examined, in flight) and writes it into the body as `release_ci`: report data for a later hold decision, read by nothing at push time.

`--join-group` names the live group that serves the base (`push-train` for `nexus-develop`; the engine has no lookup from a base to its group, so the caller names it). After the record is written, the command joins the caller to that group when the caller is a seat, is not a member yet, and the group is live and serves the base, because the owner of a red is the earliest suspect's pusher only when it is on that roster (otherwise the leader takes the red, `owner_not_member`, and the pusher's own `nx ci ack` is refused). It joins only the caller itself, never an ephemeral or delegated identity. Output: `PUSH_GROUP_JOINED <group> <identity> (...)` on standard output when it joined; `PUSH_GROUP_JOIN_FAILED <group>: <reason> (the push stands)` when it could not, a name that is not a group name included (checked after the record, so a typo never costs the record); `PUSH_GROUP_JOIN_SKIPPED` when the command had already run more than 5 s; one `PUSH_GROUP_NOT_JOINED <group>: <why> (no group joins this push)` line on standard error when the group is missing, disbanded or serves something else (a renamed group is a fault to see, not a case to pass over). A caller that is already a member, is not a seat or holds no identity gets nothing. The exit status stays 0. Time: the join starts only inside the first 5 s of the command, gets at most 6 s, checked before each of its calls, and the client has a 3 s timeout per phase of a call. The budget is not a hard wall (a call can be in flight when it ends, and the fenced join may resend once on a 401): the worst case is about 14 s for the whole command, 17 s with the resend, under the 20 s at which the push script stops the command and would report a written record as failed.

What joining means. It is the same membership `nx group join` makes, and it is permanent: nothing expires it, and a later push joins a seat again that ran `nx group leave` (`NX_PUSH_GROUP=""` turns the join off for a seat that wants out). A member can be next up for a red, gets the escalation wake, loads the group's aura after `/mcp`, and gets the managed pre-push hook at the next `nx upgrade`. The red goes to the pusher of the earliest suspect, not to whoever joined last. What it does not reach: a delegated `claude -p` child that pushes (its push maps to its parent seat, which this does not join, so that parent's red can still be `owner_not_member`); a push made by hand outside `scripts/git-push-develop.sh`; and a seat whose installed nx predates `--join-group` (the script then writes the record without the join and says so on standard error). `scripts/git-push-develop.sh` passes `--join-group push-train` (`NX_PUSH_GROUP` names another group, empty turns it off) and runs the command again without the option when the installed nx predates it, keeping the record's other options.

Writes the push record of a push that landed (RDR-252): one tuple on `board/ci/<base>--push`, key `topic=<base>--push`, nonce `push-<to-sha>`, dims `from=<your identity id, or unknown>`, `kind=push`, `sha=<to-sha>`, body `{"base": <from-sha>, "n": <count>, "proofs": {<leg>: {"tree", "at", "s", "host"}}, "skips": {<check>: <reason>}, "red_fix": <reason>}` (`n`, `proofs`, `skips` and `red_fix` only when given; `--proof-info LEG=TREE12,STARTED,SECONDS,HOST` is repeatable and names the heavy-leg proof (`--proof` of the push script) the push relied on: tree prefix, start (UTC ISO), seconds, host (cut to 40 characters); a malformed value exits 2; `--skip CHECK=REASON` is repeatable and names a push-time check of `scripts/git-push-develop.sh` the push overrode, nexus-igea9: a lower-case check name and a non-blank reason, else exit 2; the skips are fitted first, each reason cut and a name never, within about 400 bytes; the reason is cleaned to one line, control characters and newlines becoming spaces, and cut so the whole UTF-8 body fits the template's 1024 bytes, at most 500 characters). The owner stamper links `base` to the tip to order the branch's tips and maps the record's sender-session stamp to the pusher; it never reads `from`. A failed stamped write is retried once as a minimal record (base, tip, from; the same nonce) written without the T1 session header, so the chain keeps its link. Only that header is dropped: a process that holds an RDR-253 identity token still has the record stamped by it (the status line says `still stamped by the identity token`), and one that holds none writes it unstamped (`no identity token stamps it ... no pusher`). One status line on standard output: `PUSH_RECORD_OK ... stamped`, `PUSH_RECORD_UNSTAMPED` (written with no session token or identity token to stamp it, or resent without the token or tokens the engine rejected, a 401 resend of the session header or of the identity token, with none left: the chain keeps its link but the push names no pusher), `PUSH_RECORD_FALLBACK` or `PUSH_RECORD_FAILED`. The exit code is 0 whatever it says, because the push has landed and the record never fails it; only a base that cannot be derived (see `nx ci check-hold`) is refused, with exit 2.

## nx codex

Setup and optional mailbox notifications for the Codex CLI and app.

### nx codex wake

```
nx codex wake --thread UUID --identity ID --idle-only [--catch-up] [--timeout SECONDS]
nx codex wake --thread UUID --identity ID --once [--idle-only [--catch-up]] [--timeout SECONDS]
nx codex wake --thread UUID --identity ID [--idle-only] --check
```

Watch one loaded local Desktop thread's mailbox in the foreground. **Each wake
can start a paid turn and appears as automated user input in the conversation.**
Run this only for a thread you control. No watcher runs by default.

1. In the receiving Codex thread, get the exact `CODEX_THREAD_ID` with
   `printenv CODEX_THREAD_ID` and the identity after `mailbox/` from
   `mcp__nexus__tuple_subscriptions`. Use the identity ID (such as `i123`),
   even if the seat has a name.
2. In a local terminal with the same Nexus config and `CODEX_HOME`, run the
   command above with those values. For a first test add `--once --timeout 120`.
   Keep Desktop running. Use a Codex CLI with `queue --thread` support.
   Set `NX_CODEX_BIN` to its absolute path if needed. The engine must advertise
   `mailbox_peek_supported`. Trust the Conexus [prompt and session-start hooks](codex.md#trust-the-hooks),
   then restart Desktop and run a normal turn in the receiving thread: the
   SessionStart hook runs on that turn and gives the thread the mailbox procedure.
   The watcher requires one enabled Conexus plugin and a
   single cached version so it never guesses between installations.
   Use `--check` to verify the installed hooks, the target thread's SessionStart
   receipt and its live mailbox binding without starting a watcher. The receipt
   shows that the hook ran for that thread from the installed plugin copy and
   `nx` install. It does not show that the model follows the procedure; the
   one-shot test does. After an upgrade, stop any running watcher, restart
   Desktop, run a normal turn in the target thread, run the check, and start
   a new watcher. Check the holder reported by `--check` even on a successful
   check. Older watchers can keep sending the old notice. This version stops
   when it detects a managed installation change. A second watcher for
   the same thread is refused with the holder's pid and `nx` version (a holder from an older `nx` records none).
   This was exercised on Codex Desktop 0.178.0-alpha.5 on macOS only.
3. Wait for `Armed` before sending a new Nexus message. A woken thread
   answers each request it claims unless answering needs a call the guidance
   forbids (below), so the **sender's** reply is the receipt:
   check for it, and check the receiving thread for the reply it sent. Queue
   admission alone proves only that the CLI accepted the request. A busy
   thread may handle it later.

`--once` stops after the first accepted submission. `--timeout` limits the
watch in positive seconds, excluding completion of in-flight calls. Expiry
without a submission exits with an error. Otherwise use Ctrl-C to stop.
Only one watcher per thread and Nexus config can run at a time. On a binding
change or a failed check, verify the thread and start again. Check the thread
before retrying an ambiguous queue failure. The watcher never retries that submission.
During a watch, a temporary transport or census timeout defers delivery until
the original binding can be checked again. An unheld or changed binding
requires a new check. Wait for the thread to regain its identity, verify
`tuple_subscriptions` and use the new live binding. Never substitute another mailbox.

The watcher checks the thread's current session index against the live local
holder, process start and binding generation. It polls tenant-visible mailbox
counts and timestamps every five seconds and rechecks the binding immediately
before queueing. It sends one short automated notice with the mailbox ID. It never
resumes an unloaded thread. Installed SessionStart guidance tells the woken thread to confirm its own
address with `mcp__nexus__tuple_subscriptions`, then claim and handle up to 5
rows, oldest first, with `mcp__nexus__tuple_in` (`timeout_s` 0, a lease of 120
seconds), and end the turn when it returns nothing or after 5. The claim is keyed
to the thread's own address, so the engine checks ownership. The hook's references
are a hint, not a precondition: a row the hook showed in an earlier prompt is
still claimed and handled. Each request is answered in the `tuple_ack` (unless the
answer needs a call listed below, in which case the reply says so), with the
reply addressed to the mailbox of the row's `dims.from`, carrying its
correlation ID and `dims.kind` `reply`. A row that is itself a reply or an ack (`dims.kind`), or needs no
answer, is acked with no reply, so two woken threads do not answer each other
forever. The thread sends no other mail, writes nothing to T2 or T3 and makes no
model-spending call such as `nx_answer` because mail asked. A row it cannot
handle is released with `mcp__nexus__tuple_release`, and the thread
never claims again after a release in that turn. A row whose answer would need a
forbidden call is not released: it is acked with a reply that says so. The next wake claims the
oldest row first, so a row that keeps being released holds up newer mail:
read the mailbox directly when a row keeps returning. Desktop assigns the notice
the user role. Its automated label is plain text. Neither the notice nor mail
authorizes a destructive, credential or spend action, a push, or publishing a
release: the thread answers or reports a request and does not carry out one of
those because mail asked.

Nobody answers an approval prompt in a woken turn, and a call that raises one
stops the turn there. The installed guidance tells the thread to run no shell command, change no file, call no MCP
tool other than the mailbox tools and mcp__nexus__ci_owner_ack and make no call that needs approval, and to
say so in an acked reply. This rests on
Codex 0.178.0-alpha.5's Auto approval rule, observed in a real-model probe: a
read-only tool, or one that says it is neither destructive nor open-world, runs
without a prompt, and an unannotated tool raised one. The Nexus mailbox tools
(`tuple_subscriptions`, `tuple_in`, `tuple_rd`, `tuple_ack`, `tuple_release`,
`mailbox_send`) and the Codex-only `ci_owner_ack` are annotated that way, and a test checks it. Another Codex
release may apply a different rule. The cause of one reported hang of a woken
thread was not confirmed; this removes one known way for it to happen.

The one board write a woken turn may make is a wake ack of a red it owns. The engine mails the owner of a claimed push one notice
when the push goes red, and acking that mail does not touch the board. Before its `tuple_ack` the turn calls `ci_owner_ack(base, sha,
nonce)` once with the values of the notice's ack line (the notice has an ack line and a disclaim line), and says `Red on <base> at
<sha7>: seen on the board; nx ci ack takes it.`, `Red on <base> at <sha7>: ack written, not confirmed (<reason>).` or `Red on <base> at <sha7>: not acked (<reason>).` The tool reads the engine's owner rows on
`board/ci/<base>--owner` and never the mail. It posts `{kind: ack, sha, via: wake}` under that nonce plus `-wake` (so the notice's own nonce stays free for a hand ack: one nonce with other dims is a conflict, whichever comes second) only when the red is open and not
escalated, its owner is the caller, `sha` is a tip of the red, the nonce is `ack-<sha12>-<episode_at in milliseconds, base 36>` and the
engine advertises `ci_wake_ack_supported` in `GET /version`. Otherwise it refuses with a reason and writes nothing (an engine without the
capability gets `engine predates wake acks`). It posts no push, no disclaim and no other row, and takes no argument for `via`.

What a wake ack means: the owner thread saw the red. An engine that supports it counts the ack as seen, not taken: the original
acknowledgement deadline stands and the nudge to next up still fires. Only a hand ack (`nx ci ack`, no `via`) holds the red for the stall
window. The engine counts an ack by sha and sender session and checks neither nonce nor episode, so the episode check is the tool's; its fail-safe escalation counts only an ack on the current owner row's own tip. The
same wake nonce again is the same board row. A client cannot write `from=engine` on a `board/ci` subspace (`BoardCiGuard.reservedDimRefusal`), so
a tenant token alone cannot forge the owner row the tool trusts; an engine older than that guard does not refuse it, and nothing in the row
signs it. Gaps that remain: the tool authenticates the red, not the notice, so a call with the true values gets its ack whatever prompted
it (a peer's mail can lead a turn to make a true call); any Codex turn of the thread can call it, not only a wake turn; the nonce is derived
from rows anyone who can read the board can read, so anyone who can write the board can use it first (when the tool's row does not map to the
owner it says so and a retry changes nothing: `nx ci ack` is the route); nothing verifies `via`, so a woken turn that posts the ack
itself with `tuple_out` and no `via` makes a hand ack with the full hold, and the barrier against that is the hook's tool list, not the
engine (any turn of the owner could already hand-ack); and the Codex tool specs together leave almost no room under the
60,000 byte plan, so the next Codex-only tool needs a larger description trimmed first. Changing `mail-wake.md` resets every thread's wake
receipt: after a plugin update `nx codex wake` reports "copy" (on a same-path install, "content"), and the thread is not woken until Desktop
is restarted or the thread resumed and run for one turn.

Continuous watching requires `--idle-only`, including when using `--timeout`.
Add it to existing startup commands when you upgrade. The watcher waits for the
thread to finish its current turn and checks the mailbox again. If you already
handled the mail, it queues nothing. It submits at most one notice per observed
idle boundary. At the next idle boundary it can signal remaining mail after a batch of
five or when a previously unavailable row becomes the new claimable head. A one-shot watch with `--once` alone uses only
the mailbox census and can signal a busy thread. Include `--idle-only` when
testing the regular delivery path.

Each idle check reads roughly the last 1 MiB of the target thread’s local session log under
CODEX_HOME/sessions to check turn events. That data can include conversation
text. The watcher neither logs it nor sends it to the queue. This depends on
the local Desktop JSONL format and a UUIDv7 thread. A missing or ambiguous
file fails startup. A time zone change can move the expected date directory.
A busy, incomplete or unknown state defers delivery.
If the watcher keeps deferring after the turn finishes, check mail manually.
Use `--idle-only --check` to inspect the current state without arming.

By default the watcher starts at the latest write. After downtime or a
restart, use `--idle-only --catch-up` to include waiting mail. **This can start
paid turns for existing messages.** It still requires a verified live binding,
trusted hooks and a fresh idle check. The watcher records counts, timestamps
and the last idle offset in a private file in the Nexus locks directory
before it submits a notice. The file is scoped to the engine, tenant, Codex
home, thread and mailbox. It contains no mail or conversation text. A restart
keeps the 30-second cooldown and suppresses a repeat of an unchanged
submission, including one whose outcome is unknown. After a queue error
or an interrupted submission, check the mailbox directly.

Delivery is best effort. Counts and timestamps cannot distinguish all
simultaneous writes, expired rows and releases. The thread can become busy
or consume mail between the last check and the queue call. The hook
reads up to eight pending references per turn, oldest first after its cursor.
A ninth arrival in the same burst can wait until a later prompt. Check the
mailbox explicitly for backlog and missed mail.

### nx codex install-servers

```
nx codex install-servers [--home DIR] [--dry-run] [--remove] [--no-agents]
```

Writes the Nexus MCP servers into Codex's user config, `$CODEX_HOME/config.toml` (default `~/.codex`; `--home` names another). Codex hides an agent plugin's MCP tools beyond a shared budget (8,000 bytes a tool spec, 64,000 bytes for all plugin servers) and times a tool call out at 300 s, and a plugin's `mcp.json` cannot change either. A `[mcp_servers.<name>]` table of the same name in `config.toml` replaces the plugin's server and has neither limit, so this command writes `nexus` (the `nx-mcp-codex` entry point, `NX_MCP_HOST=codex`, `tool_timeout_sec = 600`), `nexus-catalog` (`nx-mcp-catalog`, `NX_MCP_HOST=codex`) and, when the sn plugin is enabled, `serena` (the sn plugin's cached arguments, started with the absolute `uvx`). `sequential-thinking` stays the plugin's own server: its cached path carries the plugin version and would dangle when Codex upgrades the plugin. Paths are absolute, so the servers start without a `PATH`.

Everything is written between two marker lines (`# >>> conexus: Codex MCP servers ... >>>` and `# <<< conexus: Codex MCP servers <<<`). The rest of the file is never rewritten. The file is copied to `config.toml.nexus-backup-<UTC time>` before a write and parsed with `tomllib` after it; a failed check restores the copy. The newest five backups are kept. A `config.toml` that is a symlink is written through the link, so a dotfiles checkout keeps its file. An entry point found inside an activated virtual environment, a development checkout's for example, is not written into the global config: the tool install's copy under `~/.local/bin` is used, or the command stops and says so. A file that does not parse, a damaged marker pair, or a missing `nx-mcp-codex` on `PATH` is refused with nothing written. A server the user already defines outside the block (`[mcp_servers.nexus]`, for instance) is left alone and named in a note, and `serena` is skipped with a note when `uvx` or the plugin's cached copy is missing. A second run with nothing changed writes nothing and makes no backup. `--dry-run` reports and writes nothing; `--remove` takes the block out and leaves the rest of the file.

`nx upgrade` refreshes the block when it exists (the paths change when the tool is reinstalled); it never creates one. Start a new Codex session after a change.

The same command copies the plugin's agent profiles into `$CODEX_HOME/agents` (see `nx codex install-agents`); `--no-agents` leaves them alone and `--remove` takes them out with the block.

### nx codex install-agents

```
nx codex install-agents [--home DIR] [--project DIR] [--dry-run] [--remove]
```

A Codex plugin cannot ship agents, so this copies the conexus plugin's cached `agents/nexus-<role>.toml` files (the ten conexus roles, and the prose-edit line editor when that plugin is enabled) into `$CODEX_HOME/agents`, or into `DIR/.codex/agents` with `--project` (Codex reads a project's agents only when it trusts the project). The user directory is the default because it works in every project; `--project` is for one project only. The plugin must be enabled in `config.toml`; without it the command stops and says so. Each file's first line is a marker (`# conexus-managed role file`). A marked file is refreshed when the plugin's copy changes, removed when a release drops the role, and removed by `--remove`. A file without the marker is the user's: it is never overwritten, pruned or removed, and a profile of the same name is not installed over it (a note names the file). A second run with nothing changed writes nothing. When only one of the two plugins is enabled, the marked profiles of the other are pruned; when neither is enabled, nothing is written and nothing is pruned. Pass a profile's name as `agent_type` to `spawn_agent` (`nexus-code-review-expert`, `nexus-substantive-critic`, `nexus-developer` and the rest); the rendered dispatch skills do this when `spawn_agent` lists the type.

`nx upgrade` refreshes the marked profiles in the user directory and in each project directory that `--project` installed into, and never creates a profile. The project directories are recorded in `codex-agent-projects.json` in the Nexus config directory (`--project` adds one, `--project --remove` drops it); a recorded directory that no longer exists is skipped and dropped from the record. A project directory that was filled some other way (a copied file, another machine) is not in the record, so `nx upgrade` leaves it alone: run `nx codex install-agents --project DIR` again to refresh it. Start a new Codex session after a change.

### nx codex review-brief

In 8.10.6, append this instruction to both generated briefs before dispatch.
“Start your final message with the complete `TARGET_OK` line exactly as printed.”
Newer briefs include this instruction.

```
nx codex review-brief --role code-review-expert|substantive-critic --worktree DIR --task TEXT --ship-when TEXT [--pin FILE]... [--committed-only]
```

Prints the brief for one of the two named Codex reviewers, for the parent's `spawn_agent` message (dispatch with `fork_turns` set to `none`, so the child has no conversation to learn its scope from). The brief names the task, the physical worktree (`--worktree`, required, symlinks resolved; the parent's own directory may be another checkout), the full HEAD revision, the acceptance condition (`--ship-when`) and the SHA-256 of each pinned uncommitted file (`--pin FILE`, relative to the worktree, repeatable; HEAD alone does not say which bytes were reviewed; a tracked file deleted in the work tree is pinned as `DELETED`, and the child reviews the removal against HEAD). A changed, staged, deleted, renamed or untracked file (`git status --porcelain`) that is not pinned is refused with the files named: pin it, or pass `--committed-only` to review the committed tree alone, which the brief then says and the child's check honours. The brief gives the child the `nx codex review-check` command to run before it reads code, tells it to review only that target, tells it to write nothing into the work tree (another reviewer may share it, and its check reports a new file as an uncommitted change), and names the handback: the final message starts with the line the check printed (`TARGET_OK worktree=<path> head=<revision> pins=<n>`), copied as it printed, then a `## Verdict` block and a `## Gate record` section, which the parent stores. A role other than the two reviewers, a pin outside the worktree and a pin that is not a file are refused.

### nx codex review-check

```
nx codex review-check --worktree PATH --head REVISION [--pin PATH=SHA256]... [--committed-only]
```

Run by the reviewer child from its own directory. Prints `TARGET_OK worktree=<path> head=<revision> pins=<n>` and exits 0 only when the work tree it is in has exactly the brief's physical path and full HEAD, every `--pin` file has the brief's name and SHA-256, and no changed or untracked file is left unpinned, compared whole: a sibling checkout that shares the path as a prefix, an abbreviated revision, a different file name with the same digest, and an uncommitted file the brief does not name all fail. With `--committed-only` the uncommitted changes are ignored. Anything else prints `TARGET_MISMATCH` with each difference and exits 1, and so does a directory that is not in a git work tree. The reviewer's profile tells it to stop and return the output when it is not `TARGET_OK`.

### nx codex review-collect

The syntax below applies when `nx codex review-collect --help` lists
`--revision`. On 8.10.6, omit that option and its value. Compare both
`TARGET_OK` lines with the brief manually before accepting either verdict.

```
nx codex review-collect --revision SHA --child ID [--child ID]... [--sent ID]...            (messages on standard input)
nx codex review-collect --revision SHA --state FILE [--child ID]... [--record ID] [--failed ID]
```

The parent's side of a review pair. `--revision` is required: the full revision the briefs name. A verdict counts as checked only if it holds the exact line `nx codex review-check` prints for that revision, `TARGET_OK worktree=<path> head=<revision> pins=<n>`, at the start of a line with no markdown prefix; a bare `TARGET_OK`, one inside a sentence, quote or code span, a truncated line and one for another revision do not count. A state file records its revision, and a call with another one is refused. `--child` names the dispatched children (their `task_name`s). The stateless form, which the rendered review skills use, writes no file and so works in a read-only parent: every final message received so far goes on standard input, each after a header line `=== verdict ID ===` (`=== failed ID ===` for a child that closed or errored with no verdict), and the parent calls it again with all the messages it then holds. `--sent ID` names each child whose message is piped in, and the headers in the input must be exactly those children: a child's own text can contain a line that imitates another child's header, so a header that `--sent` does not name, a `--sent` child with no header, and a header that appears twice are refused with the child named. `--sent` belongs to this form only. Pipe them in with `printf %s '<text>' | nx codex review-collect ...`: a here document fails under a read-only sandbox, because zsh makes a temporary file for it. The stateful form keeps a JSON file between calls (`--record ID` reads one child's final message from standard input, `--failed ID` marks a child with no verdict); put the file outside the reviewed work tree, where inside one it counts as an uncommitted change (the command says so on standard error).

After each call the first word printed is the instruction: `HOLD` (a message has a line that begins `TARGET_MISMATCH`, or lacks the exact check line for `--revision`, so its check never finished or ran against another target: triage nothing; fix the target, and for an unchecked child dispatch a new reviewer, with a new task name, for that child only and resend the sibling's verdict, since the ended child cannot send a second one; then call again naming the new reviewer in `--child` (and `--sent`) in place of the ended one, because an ended child left in the roster holds the collector for good, and with `--state` start a new state file, since the old one tracks the old roster and refuses another; the line after `HOLD` names the unchecked children, and a child absent from it is a mismatch), `FAILED` (a child ended with no verdict, or its final message has neither a `## Verdict` block nor a mismatch line, such as an empty message or `nx: command not found`), `WAIT` (call `wait_agent` again for the children named) or `DONE` (every verdict is in; each follows with its first line). `HOLD` outranks `FAILED`, which outranks `WAIT`. The exit status is 0 for `DONE` and 1 for the rest. The collector trusts its children's output: a child that knows the revision can print the check line without running the check, so `--revision` closes a stale or wrong-target check and is advisory beyond that. A verdict from a child that was not named, a second different verdict from one child, a child named twice and a state file this command did not write are refused.

## nx collection

Manage T3 collections (local or cloud).

```
nx collection list
```

| Subcommand | Description |
|------------|-------------|
| `list [--all]` | All T3 collections with their chunk counts (`CHUNKS` is live, owned chunks; `STORED` is what physically sits in the collection, and exceeds `CHUNKS` for quarantine siblings and chunks with no manifest owner, which `collection shape` and `catalog verify` count; nexus-7q8zg) and the catalog's columns: `ID`, `CONTENT_TYPE`, `OWNER`, `MODEL`, `DIM`, `STATE` (`live`, `quarantine`, `dormant`, `disputed`). `ID` is the registry's `collection_id` (RDR-229 P3.12, nexus-p2m1x.32); a row the stamp has not given one yet prints `-`. Every column is read from the collection's catalog row, never parsed from its name (RDR-204 Day 2, nexus-ft04v.32), so a row whose name disagrees with its columns shows the columns. A collection with no catalog row prints `-` in each column; a registered row with no chunks prints `0`. `STATE` is the stored `lifecycle_state`, not derived from the counts: a row reads `dormant` only after a ghost sweep marked it (the engine's one-time sweep at a tenant's first request, or [`nx catalog sweep-ghosts --apply`](#nx-catalog-sweep-ghosts)), and the sweep counts STORED rows, so a collection showing `CHUNKS` `0` with `STORED` above zero (unowned or quarantined rows) stays `live` (nexus-bnh9n). If the catalog cannot be read the listing says so and prints names and counts only. A collection a subject first wrote to since 8.5.6 lists under its engine-minted `c<id>` label with the subject in `OWNER` (see [collections.md](collections.md) Rule 3). Before gate 3 of RDR-229's completion check (see [Doctor rows](#doctor-rows)) a rename's old name keeps a retired catalog row naming its successor; an empty one is left out unless `--all`, and one still holding chunks shows `STATE` `superseded-><new name>` (nexus-sis0m.3), and `nx collection delete <new name>` also removes the empty retired rows that name it (nexus-s80u9). From gate 3 a rename is one registry-row update, so the old label has no row and no listing shows it |
| `info NAME` | Details for one collection: live chunks (plus stored, when they differ), the index and query model from the collection's catalog row (both the row's and the name's when a model-encoding name disagrees with its row), and the newest document `indexed_at` from the catalog's collection-health aggregate (nexus-ktsa1; it used to page every chunk). On the retired old name of a rename made before gate 3 it exits non-zero naming the new one (nexus-sis0m.3); after a one-row rename the old label has no row, and `info` says it is not found |
| `aspects NAME [--enable\|--disable] [--yes]` | Show or set the engine's tenant-wide `catalog_collections.aspects_enabled` attribute — the docs__ aspect-extraction opt-in (nexus-l46pu, follow-up to nexus-kk4ut). Bare invocation shows the current value, or, on a row nobody has ever set (`aspects_enabled` is `NULL` — a fresh install, an old engine, or simply untouched), names the local `aspects.docs_collections` fallback answer instead of guessing. `--enable`/`--disable` sets it and prints the tenant-wide blast radius and the LLM-call cost before writing, then prompts for confirmation unless `--yes`/`-y` is given (a non-interactive run without `--yes` refuses rather than hanging). Refuses (nonzero exit) a non-docs__ collection. The engine is AUTHORITATIVE once it has an opinion — an explicit `true`/`false`, never a column default — a machine's local `aspects.docs_collections` config.yml entry is consulted only when the engine has none yet |
| `aspects --from-config [--dry-run] [--yes]` | Sync every registered docs__ collection this machine's local `aspects.docs_collections` list matches onto the engine (sets `aspects_enabled=true` there); the migration path off the local-only list. Prompts once for the whole batch unless `--yes`/`-y` is given. `--dry-run` reports without writing and never prompts. Cannot combine with `NAME` or `--enable`/`--disable` |
| `verify NAME` | Existence check + document count |
| `reindex NAME` | Delete and re-index a collection from its source documents |
| `rename OLD NEW` | Rename a collection, never re-embedding; same-prefix renames whose embedding-model segment differs are rejected (6.3.1, nexus-tcvpn). One engine transaction does it. Before gate 3 it rewrites every table that names the collection (chunks, taxonomy, aspects, highlights, telemetry, catalog documents) and leaves the old name as a superseded tombstone; the new collection takes the content type and owner its name implies, and each note's `nx-note://<old>/<title>` source URI follows (a rewrite onto a URI a live document already holds is refused, nexus-sis0m.3). From the gate 3 latch (RDR-229 P3.7) it updates one registry row: the label, and the content type and owner its new name implies, bar one exception for a tumbler owner ([collections.md](collections.md) Rule 3). The collection keeps its `collection_id`, no chunk or child row is rewritten, only note URIs follow the label, and the old label has no row afterwards. From the latch until the engine can do that it answers 409 `rename_refused` and nothing changes, with `missing=name_key_drop_move` until the name-key drop move finishes. That window starts at the latch, which the restart that applies RDR-229's changesets brings, and lasts as long as the move: about 10 s on an empty store, longer while it waits behind a running index build. Run the rename again; if it still refuses after several minutes, run `nx doctor` and report its "RDR-229 collection rename" row, since a stalled move gives the same refusal. `missing=restart` appears only when a listed changeset fails to apply on its own, and then the operator orders a restart. Before the latch the rename runs as before and is not refused. From the latch, the label a collection was renamed away from is reserved (409 `label_reserved`, "Nothing was written") for a registration, a rename target, a re-embed target, a supersede successor or an import while a name-keyed table still holds a row under it for another collection; it frees when the engine drops the name columns (RDR-229 P4.1). Renaming that collection back is allowed |
| `re-embed NAME --to MODEL` | In-place re-embed for Voyage models, `voyage-context-3` included since nexus-tysei (the engine embeds each chunk on its own, so an in-place CCE re-embed writes the vector a fresh index would; it also repairs stored vectors that no longer match their text). Service mode: same-model only — the engine embeds by the model the collection's catalog row records (by the model its name encodes only when no row backs the name or the row records none), so a `--to` that differs from that model fails loud, `--dry-run` included, instead of stamping a model the engine did not use (nexus-dxifx); cross-model moves re-index from source into a collection named for the new model. `--no-dry-run --yes` to apply (6.3.1, nexus-c9xr2/u37lw) |
| `re-embed --all`, `re-embed NAME --to MODEL` (a different model), `re-embed --status [JOB]`, `--pause JOB`, `--resume JOB`, `--abort JOB` | The cross-model re-embed job (RDR-210 Phase 6, nexus-cnxjk), local engine only: it refuses in any other mode. See [re-embed job](#nx-collection-re-embed-job) |
| `rewrite-metadata [NAME]` | Rewrite/repair chunk metadata in place; `--all` for every collection, `--source-path` to scope to one source, `--dry-run` to report counts only |
| `audit NAME` | Deep-dive per-collection report: distance histogram, top-5 cross-projections, orphan chunks, hub topics (RDR-087 Phase 4) |
| `shape [--json] [--full]` | Read-only audit of the whole collection SET against the rules in [docs/collections.md](collections.md): placeholder, date-like, task-or-document-shaped, and source-app subjects, the `default` corpus, likely duplicate subjects (name evidence only; `merge-candidates` is unavailable, so confirm by reading both), a model the install no longer writes with, a stored dimension that disagrees with the name's model (the GH #667 class), thin and one-document collections, fan-out-floor casualties, test residue, ghost rows, grandfathered relics, blank catalog attributes, superseded-but-live, chunks with no catalog row. One finding per violation with a proposed action; the human view lists at most 10 collections per check, `--full` lists every one, `--json` always carries all; never writes, never calls a model; a read failure is an error, never an empty report (nexus-ger23) |
| `health` | Composite per-collection health table — chunk counts (T3-sourced), staleness, hub score (RDR-087 Phase 3.4) |
| `merge-candidates` | Unavailable. It was the pair-wise cross-collection overlap ranking (RDR-087 Phase 4.3), which ran over the local SQLite taxonomy store deleted at RDR-158 P4, and the engine does not expose the analysis yet (nexus-i711w.1). Since 7.65.0 the verb prints that and exits 1, under `--format json` too (nexus-sis0m.4); before, it exited 0 and the message read as an empty result |
| `delete NAME`, `delete --id N` | Delete collection by label or by its `ID` (irreversible); see the `delete` flags below |
| `prune` | List collections whose name-declared embedding dim mismatches the ACTIVE serving embedder — orphans from a prior embedder generation that every search silently skips (GH #1113, nexus-9tsdf). Fail-safe: no flags lists only; `--yes` deletes via the same cascade as `delete`; `--dry-run` always wins over `--yes`. An unresolved active-embedder probe lists nothing (never guesses). `nx doctor` names these orphans and points here |

<a id="nx-collection-re-embed-job"></a>
**`re-embed` job (local engine only).** A collection is stale when its catalog row's model differs from the engine's profile model for its content type. `nx collection re-embed --all` plans every live collection that is stale (quarantine, dormant, disputed and superseded rows never are); `NAME --to MODEL` with a MODEL other than the collection's own does the same for one collection, and MODEL must be the profile's model (`bge-base-en-v15-768` is accepted since this change). Dry run is the default and states, per collection: the documents and chunks that move, the tokens estimated against the cap, and what the source's delete would remove: quarantine rows, topic assignments of other collections that point at its topics, topic links, and satellite rows (aspects, queue, highlights) naming it whose document is not moved. With `--no-dry-run --yes` it starts one engine-side job per collection; the job moves each live document into the sibling collection that carries the profile's model, one transaction per document, then supersedes and deletes the source. The client names the target `<content_type>__<owner>__<model>__v1` and the engine uses an existing live sibling instead when there is one. Every collection is planned before any is started, and a refusal on any of them starts none. `--skip NAME` (repeatable, with `--all` only) leaves a collection out of the run, for one that is refused for good: it is not planned and is listed as `NAME: skipped (--skip)`, and a NAME that is not one of `--all`'s candidates (stale, held by a job, or a re-entry) is an error naming them (nexus-kyzmw).

| Flag | Description |
|------|-------------|
| `--skip NAME` | With `--all`: leave NAME out of the run (repeatable). Listed as skipped; a NAME that is not a stale, held or re-entry candidate is an error |
| `--keep-source` | Keep the emptied source (superseded, with its quarantine rows and topic data) instead of deleting it. Stored on the job row |
| `--force-delete` | Delete the source even when aspect, queue or highlight rows that match no moved document still name it (otherwise the job ends `kept_residue` and keeps the source). Does not lift a parity failure. Stored on the job row |
| `--token-cap N` | Tokens a Voyage target may bill; default 10,000,000. A plan above the cap is refused before anything is written. The on-device bge model bills nothing and has no cap, so the flag is not sent for it. With `--resume`, raises the cap of a job that stopped on it |
| `--status [JOB]` | Every job (or the one JOB id): state and disposition, source to target, documents moved and skipped, chunks embedded and reused, tokens billed against the cap, the last error. A source the cutover deleted shows as `<label> (deleted)` when the job recorded its label at start (jobs started on 8.7.1 or later), else as `(deleted collection <id>)` |
| `--wait` | With a start or `--resume JOB`: wait for every job to reach `done`, `done_with_skips`, `aborted`, `failed` or `paused`, name the state, and run taxonomy discover for the target on the first two. Exit 1 on the other three |
| `--pause JOB`, `--resume JOB`, `--abort JOB` | Act on a job. A repeat of the state the job is already in changes nothing and says so. Documents already moved stay moved after an abort |

The plan refuses, naming the missing piece, when the engine cannot serve the target model (`GET /version` `embedding_models`: no Voyage key, or no bge model files, after a degraded boot); it reads that list before it plans, and an engine that does not report it is not refused. A source another job holds is named, not planned a second time. `--all` also lists a source a `kept_tombstoned` job left superseded once its tombstones are gone or one of its documents was restored, and with `--no-dry-run` re-enters that job (the job keeps its own target, cap and flags); it never lists a `kept_by_flag` or `kept_residue` source. Engine 0.1.202 refuses a re-entry whose target is retired or gone (409), so `--all` skips it and prints `NAME: not re-entered: <why>` with the remedy: `nx collection delete NAME` when the source holds no document, or, when a document is live in it again, the advice to keep it live.

How a job ends (the engine's cutover, in this order): a live document still in the source ends it `done_with_skips`, the source untouched. Otherwise the source is superseded, and then a soft-deleted document still holding it ends the job `done`/`kept_tombstoned` (no parity check, no delete; purge the trash or restore a document, then `--all` re-enters the job); `--keep-source` ends it `kept_by_flag`; the parity check fails it `failed`/`parity_mismatch` when a manifest row still names the source, a live document is homed there, or a moved document is not on the target by both its manifest and its physical collection. A parity failure deletes nothing and names the documents to inspect in the last error: `--resume` runs the pass and the check again, `--abort` leaves the source superseded and undeleted, and `--force-delete` does not lift it. Aspect, queue or highlight rows still naming the source that match no moved document end it `done`/`kept_residue` unless the job was started with `--force-delete`. Otherwise the source is deleted: `done`/`deleted`. `--status` shows, beside a job that has a delete ahead of it or kept its source, the quarantine rows, topic assignments of other collections, topic links and unmatched satellite rows that delete removes.

`--wait` (with `--all`, `NAME --to MODEL` and `--no-dry-run`, or `--resume JOB`) polls until every job is `done`, `done_with_skips`, `aborted`, `failed` or `paused`, names each state, and runs `nx taxonomy discover --collection TARGET` for the target of a job that ended `done` or `done_with_skips`; it exits 1 when a job ended `aborted`, `failed` or `paused`, sits in a blocked `cutover` (it prints the job's last error), or the discover failed. Interrupting it leaves the jobs running. Without `--wait`, the start output and `--status` name the discover command: until it has run, topic-scoped search and topic boosts miss the moved documents.

The hint: `nx config set` / `nx config unset` of `local.embed_model` or `voyage_api_key` print a second line naming `nx collection re-embed --all` when the change flips the embedding profile (`bge` to `voyage` or back), and `nx daemon service start` prints the same line when a live collection is off the engine's profile: after the "Storage service running on" line, on stderr under `--announce-stdout` (stdout stays one JSON object), and from the supervisor under `--foreground`.

**`nx doctor` rows (nexus-s08oe).** Two rows read the job state. *Collections off-profile* uses the hint's rule: a live collection under another model, and a `kept_tombstoned` source a restore put a live document back in (it names `nx collection re-embed --all`, in any mode; a stale live collection names `re-embed --all` in local mode and `nx collection reindex <name>` elsewhere). A `--keep-source` source and a purged or tombstone-only `kept_tombstoned` source are not drift. When the job table or the document counts cannot be read the row says `superseded sources not judged (job table unread)` (or `(document counts unread)`) instead of a clean `none`, and a stale collection a running or failed job holds is named with that job. *Re-embed jobs* is local mode only: not applicable and green when the box is not in local mode, the table is empty or unreadable, or nothing in it is running or failed; green with counts by state for `running`, `planned`, `cutover` and `paused` jobs; a soft warning for a `failed` job (its reason, last error, and `--resume JOB` or `--abort JOB`; `profile_changed` is aborted then planned again, `token_cap` resumed with a higher `--token-cap`) and for a job parked in a blocked `cutover` (only `--abort` applies there: there is no resume out of cutover, and the abort is refused once the delete step has started); and a soft warning for the live target of a `done` or `done_with_skips` job that no taxonomy discover has run on since the job finished, naming `nx taxonomy discover --collection <target>` (what `--wait` runs). A run counts whether or not it formed topics (`nx taxonomy discover` and `nx index` record each attempt); a target under 5 chunks, where discover builds nothing, and a deleted or superseded target are not named. A target whose chunk count cannot be read is named as not judged, and when the job targets cannot be read at all the row says so instead of a clean not-applicable.

**`verify` flags:**

| Flag | Description |
|------|-------------|
| `--deep` | Multi-probe health check: embeds up to 5 documents already in the collection, queries each back, and reports the probe hit rate. Status: `healthy` (100%), `degraded` (partial hits), `broken` (0%). Shows distance of last successful probe and the metric used |

**`reindex` flags:**

| Flag | Description |
|------|-------------|
| `--force` | Skip the pre-delete safety check (which verifies the source documents are still present before wiping the collection) |
| `--ack-external-embedder` | Accept that a document flagged sensitive (RDR-243) in a Voyage collection is rebuilt on Voyage, which sends its text off this machine. Without it, a collection that embeds with Voyage (or whose embedder cannot be told) and holds a flagged document, or whose flags cannot be read, refuses BEFORE anything is deleted, naming the documents. A bge collection needs no flag |

The `reindex` command performs a pre-delete safety check before wiping the collection: it confirms the original source documents are still accessible. If the check fails, the command aborts unless `--force` is given. The delete step keeps the collection's rows in its `quarantine-` siblings (it sends `keep_quarantine` to the engine), because the same name is registered again straight away and the rows stay restorable with `nx t3 quarantine restore`; `nx collection delete` takes them. If the service does not confirm the delete (a read timeout makes one attempt, so it may or may not have committed), the command stops before it re-registers or re-indexes anything and exits non-zero. Its message says to run `nx collection info NAME`: if the collection still lists chunks, re-run `reindex`; if it reports not found, the delete committed, so re-index from the original sources (`nx index repo`, `nx index md` or `nx index pdf`) and run `nx collection delete NAME` to clear any pipeline rows the unconfirmed delete left. After re-indexing, a `verify --deep` probe runs automatically to confirm retrieval health. The command dispatches per collection type (`docs__`, `rdr__`, `knowledge__`) to the appropriate indexer; a `code__` collection is refused up front, before any scan or delete, because this verb has no re-index driver for code (use `nx index repo <path>`, which re-indexes in place). A `docs__` or `knowledge__` collection that holds a file `nx index repo` indexed that is not markdown or PDF (a repo prose file such as `.sql`, `.mdx` or `.tf`, recognised by its repo-owned catalog row) is refused the same way, before the delete, naming up to five such files: this verb re-indexes through the markdown path, which would re-chunk them unlike `nx index repo`, and `--force` does not change that; re-index them with `nx index repo <path> --force`. Files `nx index md` wrote, whatever their suffix, re-index as before (nexus-rmp2p).

**`re-embed` flags:**

| Flag | Description |
|------|-------------|
| `--to MODEL` | Target embedding model (required): `voyage-3`, `voyage-code-3` or `voyage-context-3` (the last since nexus-tysei). In service mode it must be the model the collection's catalog row records, or the model its name encodes when no row backs the name or the row records none |
| `--dry-run` / `--no-dry-run` | Default `--dry-run`; pass `--no-dry-run` to actually write |
| `--yes` | Skip the destructive-action confirmation prompt |

**`rewrite-metadata` flags:**

| Flag | Description |
|------|-------------|
| `--all` | Rewrite metadata in every T3 collection |
| `--source-path PATH` | Only rewrite chunks whose `source_path` equals this value |
| `--dry-run` | Report counts without issuing any writes |

**`merge-candidates` flags:**

| Flag | Description |
|------|-------------|
| `--min-shared N` | Minimum distinct shared topics between two collections to qualify as a candidate (default: 3) |
| `--min-similarity F` | Minimum mean similarity across shared topics (default: 0.5) |
| `--exclude-hubs` | Drop top-N cross-collection hub topics before thresholding (reduces false positives) |
| `--hub-top-n N` | Hub depth used by `--exclude-hubs` (default: 10) |
| `--limit N` | Max number of candidate pairs returned (default: 50) |
| `--format {table,json}` | Output format (default: `table`) |
| `--create-link` | (deferred) Reports a deferred-workflow advisory instead of writing catalog links — use `nx catalog link` manually |

**`rename` flags:**

| Flag | Description |
|------|-------------|
| `--force-prefix-change` | Allow a cross-prefix rename (e.g. `code__foo` → `docs__foo`; a source with no type prefix (a minted `c<id>` or a plain label) is compared by its row's type when the row can be read, and a plain new label counts as `knowledge`; for a prefixed two-segment new name, such a source also takes its model from its row and is compared with the model this install reads and writes that name with, a plain new label is not model-compared, a source with no row model is compared through its name (a minted one with none is not compared), and a `disputed` source is not compared and prints a warning) OR a same-prefix rename whose embedding-model segment differs (6.3.1, nexus-tcvpn). Rename never re-embeds, so either change leaves the vectors in the OLD model space under a name claiming the new one — use only when you know the vectors already match the target name (cross-model moves use `nx collection re-embed NAME --to MODEL` or a re-index into the new model's collection) |

**Model-token guard (nexus-7f4o4).** The engine keeps the source collection's catalog-row `embedding_model` across a rename. When the new name is conformant, its `__<model>__` token is therefore compared with the SOURCE ROW's model, not with a model read from the old name; the old name of a legacy collection says nothing reliable (a bge-row `docs__foo` reads as voyage). A mismatch is refused with a message naming both models and the name that would be accepted, and `--force-prefix-change` overrides it. The flag only renames: the row keeps its model, so it is for a rename the operator knows is right, not a repair of the row. A `disputed` source (its bytes disagree with its row) is not compared and prints a warning. The engine repeats the check (nexus-ucagi): the data plane sends the new name's token and the engine answers 409 `collection_model_mismatch` with nothing written; `--force-prefix-change` withholds the token, so it still overrides. The summary line adds `N aspect tasks` and `N aspect queue rows` when the engine rewrote any (nexus-l0ai3). With no row behind the old name the comparison falls back to the models the two names derive, as before; a non-conformant new name carries no token and keeps the name-to-name comparison, except that a source with no type prefix (a plain label or a minted `c<id>`) whose row has a model, renamed to a prefixed two-segment name (`foo` to `knowledge__x`), compares that row model with the model this install reads and writes the new name with (nexus-a7o92): `voyage-context-3` for a `knowledge`, `docs` or `rdr` name (`voyage-code-3` for `code`) on cloud or on a local install on the voyage profile, the one local model on a local install on the bge profile. A plain new label (`foo` to `bar`) is not model-compared, and a `disputed` source is not compared with a prefixed name.

The rename is one engine transaction (no embedding re-upload, no Voyage cost, no vector egress; `chash_index` is retired, RDR-187), so a failure leaves the collection unchanged and the rename can simply be run again. Before gate 3 it re-points every collection-scoped engine table — chunks, taxonomy (assignments, topics, meta, centroids), aspects, highlights, telemetry, and the catalog documents and registration (nexus-i711w). From gate 3 it changes one registry row, as the `rename` row above says (nexus-p2m1x.27).

**`audit` flags:**

| Flag | Description |
|------|-------------|
| `--format {table,json}` | Output format (default: `table`) |
| `--live` | When the 30-day `search_telemetry` histogram is empty, sample live chunks from the vector store and derive the distance histogram from self-queries (4.8.0, nexus-fx2d). Budget ~10 s at default `--live-n` |
| `--live-n N` | Number of live-probe samples when `--live` fires (default: 25) |

Renders four sections: distance histogram, top-5 cross-projections, orphan chunks (>30d with no incoming links), and top-10 cross-collection hub topics this collection contributes to. (A fifth `chash_index` coverage section was removed at nexus-70vpz / RDR-187 — once RDR-187 dropped `chash_index`, the ratio it reported compared a chunk count to itself and could never read anything but 1.0.)

**`health` flags:**

| Flag | Description |
|------|-------------|
| `--sort COLUMN` | Sort the table by a named column (`name`, `chunk_count`, `last_indexed`, `zero_hit_rate_30d`, `median_query_distance_30d`, `cross_projection_rank`, `orphan_catalog_rows`, `hub_domination_score`). Default: `name` |
| `--format {table,json}` | Output format (default: `table`). `--format=json` returns `{generated_at, collections: [...]}` for dashboards and CI gates |

`zero_hit_rate_30d` is the share of searches in which the collection contributed no rows to the engine's candidate pool (counted before the topic filter, the enrichment cap and the page cut; the pool limit is at least 300 rows, not `--limit`). On the per-collection search route a collection whose rows all lose that pool limit counts as a zero hit although no threshold dropped them; the batched route counts rows kept after the threshold, so the 30-day figure mixes both meanings until the per-collection route is the only one (nexus-079ly).

Chunk counts come from T3's live `coll.count()` (same source as `nx collection list`) so the two surfaces cannot disagree — catalog-sourced counts were historically drifting to 0 on tenants that predated the catalog's `chunk_count` column (fixed 4.9.0, nexus-39zi).

**`delete` flags:**

| Flag | Description |
|------|-------------|
| `NAME` | The collection's label. Give this or `--id`, never both and never neither (a usage error, exit 2) |
| `--id N` | The collection's `collection_id`, the `ID` column of `nx collection list` (RDR-229 P3.12, nexus-p2m1x.32). Needs an engine whose `GET /version` carries `catalog_collection_delete_by_id_supported` (engine-service 0.1.203 or later: the flag is in 0.1.202's source, but that release's native binaries lack the `db/rdr229/` resources); on one that does not, or whose `/version` cannot be read, the command refuses before the prompt and sends nothing. The id goes to the engine as it is: no lookup from id to label, since a rename between a lookup and the delete would delete another collection |
| `-y` / `--yes` / `--confirm` | Skip interactive confirmation prompt |

Refusals, each with nothing removed and a non-zero exit: an unknown id (`no collection with id N`); a label that two live collections hold (the message names both ids; delete one with `--id`); a retired label whose successor is live (the message names the successor's label and id, and the retired row stays as the history), and a retired id (the engine's 409, naming the successor when it has one). A retired label with no live successor is still deleted, so the remedy the `re-embed --all` skip lines print (`nx collection delete SRC`, for a kept source whose target is retired or gone) works; a successor counts as live only when it is the row the tombstone names, not retired and not itself superseded. A delete by a retired label used to remove the tombstone in every case; it is refused now when a live successor exists. The client reads the registry listing before it sends anything; a listing it cannot read, or no catalog client, is always said on stderr, and the delete goes on, the engine being the authority. `Deleted:` names the label and, for `--id`, the id the engine resolved.

With conexus 8.5.6 and engine 0.1.203, a delete (by name or id) is refused with 409 `collection_busy`, and removes nothing, while a re-embed job in `planned`, `running`, `paused`, `cutover` or `failed` state holds the collection as its source or target (RDR-229 P3.5a, engine 0.1.202). The message names the job and the way out: wait for a running or cutover job, resume or abort a paused one, abort a failed one (`nx collection re-embed --status|--resume|--abort JOB`). `prune` and `reindex` meet the same refusal and report it without deleting.

Delete cascade (engine-side, RDR-164 P2) covers the collection's chunks, taxonomy assignments + topics + centroids, aspects, highlights, aspect-queue rows, and catalog documents + manifest + collection registration; the streaming pipeline buffer is swept by its own engine endpoint (RDR-186). `chash_index` is retired (RDR-187).

The command prints what went, for example `Deleted: <name> (41 chunks; 3 topics, ...; 7 quarantined chunks (gc_audit: collection_delete_quarantine))`. Deleting an origin also deletes its rows in its `quarantine-` siblings in the same transaction (nexus-wbfpw.71): one `gc_audit` row per sibling, and a sibling this empties is unregistered. An untagged quarantine row in a sibling shared with another live collection of the same owner, model, version and content type is not attributable and stays. `nx collection delete quarantine-<name>` is the audited manual route for quarantined rows whose origin is gone: it removes the whole quarantine collection, prints `N quarantined chunks (gc_audit: quarantine_collection_delete)`, and writes one audit row carrying the chashes (truncated at 5,000, count exact). Read the audit rows with `nx catalog gc-audit list --operation collection_delete_quarantine` (or `quarantine_collection_delete`). An engine that predates the change prints no quarantine count. Collection `rename` and `rehome`, and `nx store delete`, refuse a `quarantine-*` collection with a 400 that names `nx t3 quarantine restore` and `nx t3 gc`; a rename of an origin before gate 3 retags its quarantine rows to the new name (`quarantine_retag`, one row per sibling), except the cross-model copy (RDR-162), which leaves them with the live source; from gate 3 a rename rewrites no chunk, so the rows stay under the sibling they sit in and the restore finds the collection by its id (a background move writes `origin_collection_id` on quarantine rows). `store-put` and `update-metadata` on a `quarantine-*` name are not guarded.

---

## nx hooks

Git hook management for automatic repo indexing.

```
nx hooks install [PATH]
```

| Subcommand | Description |
|------------|-------------|
| `install [PATH]` | Install `post-commit`, `post-merge`, `post-rewrite` hooks (default: `.`). `--pre-push` installs only the `pre-push` hook (below), not the three index hooks |
| `uninstall [PATH]` | Remove nexus hook stanza; leaves other hook content intact (a hook that was there before gets its bytes back). `--pre-push` removes only the `pre-push` stanza |
| `status [PATH]` | Show hook status for each hook file |
| `update [PATH]` | Refresh THIS repo's nexus stanza to the current one (default: `.`). The remedy `nx doctor` names when it reports stanza drift. The managed-repo sweep is demoted, not gone — hidden `nx hooks update-all` (see [Internal upgrade primitives](#internal-upgrade-primitives)) still runs it; `nx upgrade` calls it for you, so most operators never need it directly |

Hooks run `nx index repo` in the background after each qualifying git operation, appending output to `index.log` in the config directory (`$NEXUS_CONFIG_DIR`, else `~/.config/nexus`). If that log cannot be written, the hook prints one line saying so and runs without a log. If a hook file already exists, the nexus stanza is appended (sentinel-bounded) without overwriting existing content.

**The `pre-push` hook (RDR-252, nexus-igea9).** For a repository the CI board covers, a managed `pre-push` stanza runs `nx ci check-hold` for each `develop` or `main` ref a push updates (the branches the CI adapter watches) and refuses the push (exit 13, the command's `PUSH_REFUSED_DEVELOP_RED` lines shown) while a red is open that the pusher did not cause; a refused push writes no record. A check that cannot run (no `nx`, a base it cannot derive, a failed read, `NX_PUSH_GATE_TIMEOUT_S` seconds elapsed, 20 by default; `NX_PRE_PUSH_GATE_S` is read as an alias) holds nobody. The `nx` it runs is the first on PATH that is not under a `.venv` or the repo, as in the push script. A refusal ends with a line naming `NX_PUSH_RED_FIX='<reason>' git push ...`, the channel for a push that is the fix (the hook passes it on as `--red-fix`). Git has no post-push hook, so once every ref is allowed the stanza starts a detached job per ref that waits for the `git push` that ran the hook to exit, then until the remote branch shows the pushed tip (a few checks within 30 seconds of the push exiting, `NX_PRE_PUSH_GRACE_S`), and runs `nx ci record-push`. The whole job is bounded by ten minutes (`NX_PRE_PUSH_WAIT_S`) and each remote call by a watchdog, so a remote that never answers cannot keep it alive; it never holds the push, logs to `pre-push.log` in the nexus config directory (`~/.config/nexus`, or `NEXUS_CONFIG_DIR`; rotated at 1 MiB), and gives up quietly when the tip never shows. `scripts/git-push-develop.sh` sets `NX_PUSH_VIA_SCRIPT=1` on its own push, and the hook then does nothing: the script has already checked the hold and writes its own record. The stanza is placed right after the hook's shebang, ahead of an existing body (a beads shim ending in `exec` still runs after it, and still reads standard input as git sent it), and goes in the directory `core.hooksPath` names (when that file is tracked by the repo, as recording-rig's `.beads/hooks/pre-push` is, the install says so: the stanza shows as a change to it). A `pre-push` hook that is not a shell script is left alone. Because the hook can refuse pushes, `nx upgrade` installs it only in a catalog-registered repo whose base (`<repo>-develop` or `<repo>-main`, from the origin URL) a live group you belong to serves, when the hooks directory is that repo's own (a `core.hooksPath` shared with other repos gets nothing from the upgrade), and installs nothing when the groups cannot be read or the process holds no identity; the upgrade prints one line for each of those and for each non-shell hook it left alone. It still rewrites a `pre-push` stanza that is already there, in any repo. `nx hooks update`, `uninstall` and `status`, and the drift check in `nx doctor`, cover it like the other hooks.

**Hook status values:** `not installed` · `owned` (nexus-created) · `appended` (added to existing hook) · `unmanaged` (no nexus sentinel)

`owned` and `appended` carry `, stanza stale` (and a `!` in place of the `✓`) when the installed stanza differs from the current template. That is the same comparison `nx doctor` uses for its stanza-drift line, and the remedy is the same: `nx hooks update [PATH]`; the repo path in the printed command is shell-quoted.

A hook with a begin sentinel but no end sentinel reports `malformed sentinel (begin without end) — repair by hand: <path>` (also `!`). It is not `stale`: nx cannot tell where the stanza ends, and stripping from the begin marker to end of file could delete your own hook content. `install`, `uninstall` and `update` refuse while any of the managed hooks (the three index hooks and `pre-push`) is malformed, naming each file and leaving every hook untouched; `nx doctor` reports the same file as `git hooks (malformed stanza)` with no `nx hooks update` suggestion. Repair the file by hand, then re-run. The hidden `update-all` sweep (and the hook refresh inside `nx upgrade`) skips a malformed hook, prints its path, and reports it as `N malformed hook(s) left for hand repair`, separate from `N repo(s) skipped`; the repo's other hooks are still refreshed. When a repo has both a malformed and a stale hook, `nx doctor`'s drift row says to repair the malformed one first, then run `nx hooks update`.

The four verbs that take a `PATH` (`status`, `install`, `uninstall`, `update`) exit with a one-line error instead of a traceback when `PATH` is not a git repository (`Not a git repository: <path>`) or does not exist (`Not a directory: <path>`).

### nx hook routing-stats

The `nx hook` group (hidden from `nx --help`) hosts Claude Code lifecycle plumbing: `session-start`, `session-end`, `session-end-flush`, and `session-end-detach` are invoked by the conexus plugin's SessionStart/SessionEnd hooks with a JSON payload on stdin and are not intended for manual use. `mailbox-arm --session-id ID` prints the same `tuple_subscribe` instruction `session-start` emits, or nothing when it could not succeed; nothing calls it automatically any more (RDR-211 nexus-rplay.14 deleted the per-prompt re-arm it used to serve), so it stays only for manual use — the `UserPromptSubmit` drain hook is the unconditional floor regardless of whether a session ever subscribes. `routing-stats`, `failures` and `replay` are its operator-facing verbs.

```
nx hook routing-stats [--log-path PATH] [--json] [--escapes] [--from-store] [--since ISO_DATE]
```

Aggregates the per-rule JSONL log written by the RDR-121 routing-hook
framework (`conexus/hooks/scripts/routing/_lib.log_routing_event`). Reports
fire counts, deny / allow / escape outcomes, block-rate, and
escape-rate per rule.

| Flag | Description |
|------|-------------|
| `--log-path PATH` | Read from this path instead of the default |
| `--json` | Emit aggregated stats as JSON instead of a table |
| `--escapes` | List escape events with their `# routing-allow:` reasons (the escape-audit surface); combines with `--json` |
| `--from-store` | Read the durable `routing_events` engine table (nexus-gjv9b PART 2's replacement for the JSONL log) instead; `--log-path` is ignored |
| `--since ISO_DATE` | With `--from-store`: only events at or after this date/datetime |

JSON output shape (nexus-mzvwa.9): `{"rules": {<rule>: {...}}, "selftest_excluded": N,
"unregistered_rules": [...]}` — `unregistered_rules` present only when a
hooks.json registration surface was found. Fail-ladder self-test rows
(`selftest_*`, plus the historical `test_rule`/`unknown` suite pairs) are
excluded from the stats and counted in `selftest_excluded`; the table view
footnotes the same count. Rules present in the log but absent from the
plugin's hooks.json are marked `(unregistered)` — the log is append-only
history, so a stats row alone never proves a hook is currently live.

Default log path resolves to `$NX_ROUTING_LOG_PATH`, falling back to
`~/.config/nexus/routing_log.jsonl`. That file is legacy: nothing has
written to it since the 7.32.0 plugin, and its rotation was deleted at
nexus-gjv9b PART 3. Used at the 30-day soak review
(RDR-121 §Phase 4) to spot false positives (high escape rate), inert
matchers (zero fires), or overly broad blocks (high block rate).

**Writer swap (nexus-gjv9b PART 2, 2026-09):** the routing hooks record
to the engine's `routing_events` table now (best-effort POST via
`urllib` from a detached child, so a guard's decision never waits on the
engine; no `nexus` import — see `conexus/hooks/scripts/routing/_lib.py`'s
`log_routing_event`), not the JSONL log this command reads by default. Use
`--from-store` to read the table instead — an unreachable service exits
non-zero with `UNAVAILABLE: <reason>`, never a fabricated empty report. A
routing event that could not reach the engine (service down, or an
`NX_SERVICE_HOST`/`PORT`/`TOKEN`-less session — the common case for a
plain interactive terminal) is counted in `nx doctor`'s drop meter
(`nexus.dropped_writes`, `hook="routing_events"`), never appended to the
JSONL log — that machinery stays in place only to protect installs still
running pre-swap code.

**Opt-in:** the routing hooks record an event only when `telemetry` is true in the user's
`~/.config/nexus/conexus.json` (default false; a project's `.nexus/project.json` cannot turn it on). Otherwise
`log_routing_event` returns before it resolves an endpoint, so a user's command fragments are never sent to their
engine, and this report and `--from-store` have nothing to read there.

---

### nx hook failures, nx hook replay

```
nx hook failures [--json]
nx hook replay [--recorded-env] PATH
```

A hook never fails the session: when a hook verb crashes, the crash is swallowed and the event proceeds. The input that caused it is saved to a bounded local ring under `~/.config/nexus/hook-failures/` (at most 50 entries and 2 MiB, one entry at most 128 KiB, oldest dropped first), and the swallowed-crash line on the hook's stderr names the saved file. `NX_HOOK_FAILURE_RING=0` turns the capture off.

What is kept: the payload as the hook received it, so prompts, command lines and file text are stored as they were, apart from credentials. Those are masked: `Authorization`, `Bearer` and `Basic` values, `NAME_TOKEN=...`-style assignments, quoted JSON keys and `--password value` flags whose name carries a credential word (a quoted value is masked whole), PEM private keys, `Cookie` headers, URL userinfo, `curl -u user:pass`, and well-known token prefixes (`sk-`, `ghp_`, `xox*-`, `AKIA`, `pa-` and others); a string or structure under a credential-named key (`token`, `privateKey`, `api-key` and the like, matched as whole words, so `author` is not one) is dropped, while a boolean or number there is kept. Not masked: a short flag with the value attached (`mysql -pSecret`) or after it (`sshpass -p value`), a credential stated in prose, and secrets carried in a URL's path or query (a webhook path, a signed URL's signature). The environment is cut to `NX_`, `NEXUS_` and `CLAUDE_` variables whose names carry no credential word (`KEY`, `TOKEN`, `SECRET`, `PASS`, `PWD`, `AUTH`, `URL`, `DSN` and others). Long strings and lists are cut to fit, and the entry says `truncated`. On POSIX the files are readable only by you (0600 in a 0700 directory); on Windows the profile's permissions decide.

`failures` lists the saved entries, newest first. `replay` runs the recorded verb's `run(payload)` on the saved input outside the never-fail boundary, so the crash raises with its traceback. `--recorded-env` also applies the recorded environment flags (less any variable naming a path, directory, host, port, service or interpreter) and the working directory; use it only for an entry you recorded yourself, since an entry handed to you can steer what runs through them. It refuses an entry whose module is not a hook verb (`nexus.hooks.*`, `nexus._hook_runtime.*`). It runs the verb for real, side effects included, and the input is the masked one, so a crash that depended on a masked or cut value may not come back; it warns when the entry was cut.

## nx init

First-run setup for local mode. Distinct from `nx config init` (the
cloud-credentials wizard): `nx init` provisions the local service stack and the
bge-768 embedding model it reads. Run it after the `nx` command is installed:
the install script runs `nx self install --bootstrap` for you, and by hand you
run `uv tool install conexus --python 3.12` and then `nx self install`.

```
nx init                       # local: provision + interactively offer autostart (default yes)
nx init --yes                 # accept service-autostart registration, no prompt
nx init --no-autostart        # provision + start a session supervisor only; register no unit
nx init --embedder minilm-384 # advisory only: the service path provisions bge-768 either way
nx init --service             # DEPRECATED — plain `nx init` now does this by default
```

| Flag | Description |
|------|-------------|
| `--embedder [bge-768\|minilm-384]` | Embedder request for the local service step. `minilm-384` only prints an advisory: the service path provisions bge-768 either way, and an existing `voyage-*` `local.embed_model` is kept. |
| `--yes` / `-y` | Register the autostart entry without asking: it starts the storage service each time you log in (local mode). The autostart unit is installed as the **sole** starter; `nx init` waits for it to come up rather than also starting a session supervisor. |
| `--no-autostart` | Do not register the autostart unit; start a session supervisor only (local mode). Takes precedence over `--yes`. |
| `--service` | **DEPRECATED** (RDR-174 P3.1) — plain `nx init` now provisions the local service backend by default; the flag still works (and prints a deprecation notice) but will be removed in a future release. Provisions the local Postgres + pgvector cluster the RDR-152 service backend uses, stamps the embedder as bge-768 (keeping an existing `voyage-*` `local.embed_model`), acquires + verifies the native service binary, fetches the bge-768 ONNX, and starts the service. Idempotent. The binary + PG bundle are acquired automatically from the wheel's pinned engine tag (override: `NEXUS_SERVICE_TAG` env or a prior `nx daemon service install-binary`). |
| `--no-beads-prime` | Skip installing/refreshing the user-level beads PRIME.md this run — see below. Explicit decline always wins, like `--no-autostart`. For a standing opt-out (every future run, every command) use `nx config set beads_prime.manage false` instead. |

**First-run ladder convergence:** once the backend is serving,
`nx init` converges the upgrade ladder as its final step, so a virgin box's
first `nx doctor` shows no pending rungs and the diagnostic views exist. A
convergence failure never fails init — it defers with a pointer at
`nx upgrade` (idempotent).

**Builtin plan-template seeding:** immediately after the
ladder converges, `nx init` also seeds/reconciles the builtin plan-template
library (the same reconcile `nx answer-plan reseed` runs). Before this, a virgin
install left the global plan tier at zero rows — only the manual
`nx answer-plan reseed` populated it — so `nx_answer`'s plan-match gate missed
100% of the time on a fresh box. Idempotent (dedups on the plan's
`(project, dimensions)` key) and best-effort: a seeding failure is echoed
to stderr and logged, never silently swallowed, and never fails an
otherwise-successful init. `nx doctor --check-plan-library` is the durable
signal if it ever fails; the fix is `nx answer-plan reseed`.

**Service autostart (RDR-174 P2.4, decide-first):** in local mode `nx init`
decides autostart *before* starting any supervisor. Interactive runs prompt
(default yes); `--yes` accepts, `--no-autostart` declines. A non-interactive run
with neither flag declines — a system unit is **never** written without explicit
consent. On yes the OS unit becomes the single process watchdog; on no (or a
headless host where the unit can't activate) a session supervisor starts instead.

**Local mode** provisions the bge-768 embedder (`BAAI/bge-base-en-v1.5`, 768-dim)
the service reads and records it in `~/.config/nexus/config.yml` under
`local.embed_model`. The RDR-144 two-choice picker (bge-768 / minilm-384) was
removed at RDR-174 P1.3, so `nx init` asks no embedder question. A keyless
local engine serves bge-768 only. A keyed one serves Voyage, and bge-768 beside
it when the bge model files are present and the engine is at or above
`engine-service-v0.1.161` (it boots `dual`); a key with no bge files serves
Voyage only. MiniLM is never served locally, and a collection the running
engine cannot embed for is refused (422). A fresh, bge or minilm
`local.embed_model` is stamped `BAAI/bge-base-en-v1.5` (one-time ~140 MB model
download). If `local.embed_model` already holds a `voyage-*` value, `nx init`
keeps it and says so, adding a second line when no Voyage key is configured;
rerunning `nx init`, or the upgrade
ladder's provision step, does not reset a local-Voyage install to bge-768.

In local mode `nx init` also:

1. **Does NOT add the `[local]` extra.** It once did, right here, via an
   extras-preserving `uv tool` reinstall — that step went with the RDR-144
   embedder picker at RDR-174 P1.3. Extras are fixed when the install is
   created and travel in the generation's install receipt, which every
   [`nx self install`](#nx-self-install) carries forward, so an upgrade never
   silently drops the 768-dim embedder. `nx doctor` flags the case where
   `local.embed_model` is bge-768 but the extra is absent (search silently
   falls back to 384-dim).
2. **Pre-fetches the model** the service reads (the standard bge ONNX, at the
   stable Java-read path). An offline failure is fatal for `nx init`,
   because the service cannot boot without the file; re-run when online.
3. **Migrates nothing.** The safe 384-to-768 collection migration it once
   offered went with the picker (RDR-174 P1.3). `nx init` never re-embeds or
   deletes a collection. An engine that has both a Voyage key and the bge
   files, at or above `engine-service-v0.1.161`, serves both families side
   by side, so a restart strands neither. An engine with only one of them
   (no key, no bge files, or an older tag) serves one family and answers 422
   for collections of the other until the missing piece is supplied or they
   are re-indexed; `nx doctor`'s "Embedding family" row warns when the
   engine serves no model of its profile's family. Details under "Local mode
   with Voyage" below.

**Cloud mode** is a no-op: embeddings run server-side via Voyage. `nx init`
points you at `nx config init` for credentials.

`nx doctor` reminds you if you are on the default 384-dim embedder, and flags
the degraded case where `local.embed_model` is `BAAI/bge-base-en-v1.5` but the `[local]`
extra is missing (so search silently runs at 384-dim).

**Local mode with Voyage.** `nx init` stamps
bge-768, but a local install CAN use Voyage instead: set `local.embed_model` to
a voyage-shaped value and configure a key (`nx init` then keeps that value) —

```
nx config set local.embed_model voyage-code-3
nx config set voyage_api_key <key>
nx daemon service stop                               # restart the service so the
nx daemon service start                              # engine reads the new key
```

The restart (nx daemon service stop, then nx daemon service start) is needed because the engine only reads `NX_VOYAGE_API_KEY` at process spawn (the supervisor
resolves it from the credential chain and injects it into the native
binary's environment), so **a restart is required** after either command
above for the change to take effect — `nx config set` alone does not
reach an already-running engine. Once restarted, the engine serves Voyage
collections, and `nx index`/`nx store` mint `voyage-code-3`/`voyage-context-3`
collection names to match, exactly like cloud mode. The supervisor also tells
the engine this profile through `NX_EMBED_PROFILE`, taken from the same
function the client's write model reads, and an `NX_EMBED_PROFILE` in your own
environment is overridden. Whether the engine still serves bge-768
collections beside the Voyage ones depends on the bge model files, which
`nx init` fetches: with them, an engine at or above `engine-service-v0.1.161`
boots `dual`; without them it serves Voyage only (no local ONNX fallback).

**When the supervisor passes the key.** The supervisor reads the
tag of the engine binary it is about to spawn from the install receipt beside
`nexus-service`. At or above `engine-service-v0.1.161` it passes the key from
the credential chain whenever there is one, whatever `local.embed_model` says,
so a bge choice with a key boots a dual engine too: Voyage-named collections
are served, and a query that touches them calls Voyage. Below that tag, or
with no verified receipt (a `NEXUS_SERVICE_BIN` or `NEXUS_SERVICE_JAR`
launch, a missing or unreadable receipt), the older rule stands: the key
passes only when `local.embed_model` names a Voyage model or records none,
because a key flips an older engine Voyage-only. An explicit
`NX_VOYAGE_API_KEY` in your environment always passes through.

**What happens to a corpus you already indexed under bge/minilm** depends
on whether the key is configured yet, not just on `local.embed_model`:

| `local.embed_model` | `voyage_api_key` | Read (search / list / get) | Write (index / store put) |
|---|---|---|---|
| bge/minilm (default) | — | bge/minilm collection, as always | bge/minilm collection, as always |
| voyage-* | absent | finds the existing bge/minilm collection | **grandfathers onto the existing bge/minilm collection** (the engine has no key yet, so it's still serving bge — writing there still works) |
| voyage-* | present, no voyage collection yet | finds the existing bge/minilm collection | **targets the voyage collection — a NEW sibling**, never the old bge/minilm one |
| voyage-* | present, voyage collection already exists | picks the voyage collection; reads also look in every live sibling of the corpus, the bge/minilm one included (see caveat below) | targets the (already-existing) voyage collection |

The "targets a new sibling" row is the one to plan around: once the key is
configured (whether or not the engine has been restarted yet), a write
does not extend your existing bge/minilm corpus — it starts a separate
`voyage-code-3`/`voyage-context-3` collection alongside it. Indexing
without a configured `voyage_api_key` in this state fails loud at write
time rather than silently falling back to bge. Pre-existing bge/minilm
collections are never deleted or migrated automatically. On a dual engine
(the usual case: `nx init` fetches the bge files) a bge-768 collection stays
readable and writable through the restarted engine; only a Voyage-only
engine (no bge files, or a tag below `engine-service-v0.1.161`) makes them
unreadable through it entirely (not just unwritable) until you reindex, so
if yours is one of those, budget time to reindex into the new voyage
collection.

**Caveat — once a voyage sibling exists, a shorthand name picks it, and only reads look further.**
The first keyed write creates the voyage collection, and the single-name
resolver picks it from then on. Reads look in every live sibling of a
shorthand name such as `art` or `knowledge__art` (found by the collections'
catalog rows): the MCP `search`, `query`, `store_get`, `store_list` and
`store_get_many` tools, `nx search --corpus`, and `nx store get`,
which names the sibling it found the entry in, and `nx store list`, which pages
the picked collection and names its siblings so you can list one by name.
`nx store delete` and MCP `store_delete` stay in the one
collection they resolve; when an `--id` or a `--title` is not there but a sibling
holds it, the error names the `--collection` to pass. The Voyage-only flip after a restart
now applies only to an engine that cannot serve both families.

**Re-running `nx init` keeps this opt-in.** When `local.embed_model`
already holds a `voyage-*` value, `nx init` and the upgrade ladder's provision
leg leave it alone and say so (with a second line when no Voyage key is
configured); they used to write it back to
bge-768, which stranded the Voyage collections at the next service restart. To
go back to bge-768 on purpose, run `nx config set local.embed_model
BAAI/bge-base-en-v1.5` and restart the service; nothing checks first. New
collections are then minted for bge. Whether the Voyage collections keep
serving depends on the restarted engine: one that is dual (a tag of
`engine-service-v0.1.161` or later read from the install receipt, a configured
key, the bge files) serves both families, and any other boots with one family
and answers 422 for the other's collections until you switch back.

**Beads PRIME.md (user-level)**. Runs unconditionally,
independent of the local/managed/cloud dispatch above: when `bd` is on
`PATH` or the beads Claude Code plugin is installed (either of its two real
layouts — a marketplace checkout under `plugins/marketplaces/<name>/plugins/
beads/`, or the version-pinned `plugins/cache/<name>/beads/<version>/`),
`nx init` installs or refreshes a generic, conexus-managed `PRIME.md` at the
OS user config directory `bd` falls back to when a repo has no
`.beads/PRIME.md` of its own (macOS
`~/Library/Application Support/beads/PRIME.md`; Linux
`$XDG_CONFIG_HOME/beads/PRIME.md` or `~/.config/beads/PRIME.md`; Windows
`%AppData%/beads/PRIME.md`).

The first line of the installed file is a marker,
`<!-- conexus-managed beads PRIME v<N> sha256:<hex> -->`, recording a hash
of the body as installed. A body edited by hand while the marker line is
left intact no longer matches that recorded hash, and is treated exactly
like a file with no marker at all — reported `left alone (user-authored)`,
never silently overwritten on the next run (this was a ship-blocker fixed
before release: staleness used to be decided by a bare byte-compare against
the current template, so a hand-edited-but-still-marked file looked
"stale" and got clobbered). Replacing an existing managed file first backs
up its previous content to a single rolling `PRIME.md.bak` sibling
(overwritten each time, not timestamped). An installed file whose marker
version is NEWER than this install's packaged template (a downgrade) is
left alone rather than regressed backward.

This file is **machine-wide** — it affects every beads repo on the box, not
only the current one — and beads 1.2.x still **appends its own `bd
remember` memories** after this file's text; installing it does not stop
that. A repo-level `.beads/PRIME.md` always wins when one exists. Opt out
with `--no-beads-prime` for one run, or persist the decision with
`nx config set beads_prime.manage false`; deleting the installed file
restores `bd`'s own default until the next un-declined `nx init`/
`nx upgrade`. Best-effort: a failure prints a one-line warning and never
fails `nx init`. On a write, the printed line names the path and repeats
this same undo/disclosure text; a no-op (`up to date`, `left alone (...)`)
prints a shorter line; nothing prints when beads is not detected at all.
`nx doctor`'s "Beads PRIME.md (user-level)" row reports the durable state
and names the same fix/undo. See `docs/contributing.md` § Git Workflow for
the full contract.

---

## nx config

Configuration management.

```
nx config init
```

| Subcommand | Description |
|------------|-------------|
| `init` | Interactive managed-service (cloud) credential wizard. Asks the service address, then the token (hidden as you type it), then which kind it is: a mint credential bound to one tenant (also asks the tenant; saves `mint_token` + `mint_tenant`) or a static service token (saves `service_token`). Only the chosen kind's keys are kept, and the other kind's are removed. A blank token keeps what is saved. Local mode uses `nx init` instead. |
| `list` | Show all config values (secrets masked to their first and last four characters) |
| `get KEY` | Get single value (masked by default) |
| `set KEY VALUE` | Set single value; also accepts `KEY=VALUE` form, or `KEY --stdin` / `KEY --from-file PATH`. |
| `unset KEY` | Remove a saved credential from the config file. Removing a key that is not saved is not an error; an environment variable of the same name still applies, and `unset` says so. |

**`get` flags:**

| Flag | Description |
|------|-------------|
| `--show` | Reveal the full value instead of masking |

**`list` flags:**

| Flag | Description |
|------|-------------|
| `--keys-only` | Print each key with `set` / `not set` and its source, and no value characters at all. Use this whenever the output leaves your own terminal, instead of redacting the default listing yourself (nexus-6fvwo). |

**`set` flags:**

| Flag | Description |
|------|-------------|
| `--stdin` | Read the value from stdin, so it never appears in the process list. |
| `--from-file PATH` | Read the value from a file. On POSIX it is refused unless only you can access it (mode `0600`, or stricter such as `0400`); on Windows the file's ACL is not checked, and `set` says so on stderr. |

A secret given inline (`KEY VALUE` or `KEY=VALUE`) is visible to every process
you run through `ps`; `set` still accepts it and prints a note pointing at
`--stdin`. The two ways that keep it off the command line:

```
printf %s "$VOYAGE_KEY" | nx config set voyage_api_key --stdin
nx config set voyage_api_key --from-file ~/.secrets/voyage.key
```

**Managed-service credentials** (RDR-166 greenfield onboarding):

| Key | Env var | Purpose |
|-----|---------|---------|
| `service_url` | `NX_SERVICE_URL` | Managed endpoint base URL (e.g. `https://api.conexus-nexus.com`) |
| `service_token` | `NX_SERVICE_TOKEN` | Per-tenant bearer token (operator-provisioned) |
| `mint_token` | `NX_MINT_TOKEN` | Self-minting credential (RDR-005 2a, nexus-wrwb7): a `scope=mint` or `scope=mint-locked` bearer. When set, `nexus.db.data_token.DataTokenManager` self-mints short-TTL data tokens (`POST /v1/data-tokens/mint`) and presents those instead of the static `service_token` on every T1/T2/T3 engine call. Unconfigured (the default) is zero behavior change. Issue a mint-locked credential locally via `nx service token issue --scope mint-locked --tenant <t>` (see [`nx service`](#nx-service)). |
| `mint_tenant` | `NX_MINT_TENANT` | The tenant stamped in the mint request BODY (nexus-ssqk9), overriding the caller-passed tenant every `Http*Store` otherwise defaults to (`"default"`). A `scope=mint-locked` credential is bound server-side to whatever tenant it was ISSUED under (e.g. `"nexus"`) — `DataTokenHandler` 403s the mint the instant the body tenant differs from that bound tenant, so a real deployed credential routinely needs this set. **`mint_token` and `mint_tenant` travel as a PAIR**: set `mint_tenant` to the credential's actual bound tenant whenever that tenant is not literally `"default"`. Not a secret — displays UNMASKED from `nx config get`/`nx config list` (unlike every other credential in this table). `nx config set mint_tenant <tenant>` |

**LLM credentials** (nexus-2k66t.3; see [Configuration § LLM backend](configuration.md#llm-backend)):

| Key | Env var | Purpose |
|-----|---------|---------|
| `anthropic_api_key` | `ANTHROPIC_API_KEY` | Anthropic API key for the `anthropic` LLM backend. Used when `claude` is not on PATH (`auto`) or `llm.backend` is `anthropic`. Masked by `nx config get`/`list`. A key kept in `config.yml` is never copied into a `claude` child's environment; an exported `ANTHROPIC_API_KEY` is inherited by `claude -p` children, as before. Persist it with `nx config set anthropic_api_key --stdin` so a GUI-launched `nx-mcp` sees it. |
| `openai_compat_api_key` | `NX_LLM_OPENAI_API_KEY` | Optional key for the `openai_compat` backend (`llm.backend: openai_compat`, endpoint in `llm.openai_compat.base_url` / `.model`). `OPENAI_API_KEY` is deliberately not read. |

Resolution is env first, then `config.yml`, for both. See
[managed-onboarding.md](managed-onboarding.md) for the full greenfield journey.

---

## nx settings

Inspect the conexus plugin's project and user settings files. The project file is `.nexus/project.json` in the repository; the user file is `conexus.json` under `.config/nexus` in your account home. Neither holds a credential, and there is no command that writes them: edit them by hand. The user file is read from the operating system's account home even when `NEXUS_CONFIG_DIR` is set, because that is the file the hooks read. Credentials stay in [`nx config`](#nx-config). The keys, how two values combine and what a bad value does are in [settings.md](settings.md).

```
nx settings show [--cwd PATH] [--json]
nx settings check [--cwd PATH]
```

| Subcommand | Description |
|------------|-------------|
| `show` | Print both file paths and whether each exists, whether the project file at `HEAD` differs from the working tree, every setting's effective value and its source (`default`, `user`, `project`, `project (HEAD)` or `project (cwd checkout)`) plus each file's own value where it differs, every text the hooks print under its label, every problem, the retired files that still exist, and the plugin's and the CLI's versions with a warning when they differ. The plugin's version comes from Claude Code's record of installed plugins; when that record names none, `show` says so and names the plugin's own `python3 <plugin root>/hooks/scripts/_audience.py show`. Its output equals that command's except for the version lines. When `telemetry` is on and no engine is named under the account's config directory, it reports that too. |
| `check` | Print only the problems, and exit 1 when a settings file has one, so a project can lint its file in CI. A problem in the machine (no account home, a missing remote branch in a shallow clone, no telemetry engine) is printed but does not change the exit code. |

**`show` and `check` flags:**

| Flag | Description |
|------|-------------|
| `--cwd PATH` | The directory to read the settings for. Defaults to the current directory. |
| `--json` | (`show` only) Print the same report as JSON. |

---

## nx doc

Author, validate, and cite documents backed by the Nexus content-addressed chunk surface
(RDR-082 / RDR-083 / RDR-086).

### nx doc render

Render markdown tokens (`{{bd:…}}`, `{{rdr:…}}`, `{{nx-anchor:…}}`) into a
`<stem>.rendered.md` sibling. With `--expand-citations` (RDR-086 Phase 4),
also resolves every `[display](chash:<hex>)` span and appends a `## Citations`
footnote block containing the chunk text (truncated at 500 chars). Unresolvable
chash values render as `[unresolved chash: <first8>…]` rather than crashing.

Unconditionally (no flag) also resolves every `[display](nx://catalog/<tumbler>)`
link (GH #896 render/validate half — the in-place `nx catalog footnotes`
converter GH #896 also asks for is `nx catalog footnotes`, nexus-sxiay)
against the catalog and appends a `## Catalog References` footnote block naming
the title, content type, owner, and a link. The link is never a `file://` URI
or an absolute/UNC/`~`/upward-escaping path — `nx index repo` derives
`source_uri` as `file://<abspath>` for every registration, so a bare
preference would leak the indexing machine's own path layout, and a
filesystem-native "is this absolute" check misses a Windows or UNC path on a
POSIX host. `source_uri` is preferred only when its scheme (parsed
case-insensitively) is on an explicit allowlist (`https`, `x-devonthink-item`
— never "anything that isn't `file://`"; `nx-scratch` is deliberately
excluded too, since T1 scratch is session-scoped and unresolvable by any
later reader); a `file_path` is the fallback only after a content-based
classifier (percent-decoded first, so `%2e%2e%2f` doesn't hide a traversal)
clears it of every unsafe shape (POSIX-absolute, Windows drive-letter, UNC,
`~`, or a `..` sequence that climbs above its own root). A cleared
`file_path` becomes a WORKING relative link — re-expressed relative to the
rendered file's own directory via the entry's owner's `repo_root` — only
when that repo_root is known AND the rendered file's own directory is
actually inside it; a citing file outside the entry's repo (or an unknown
repo_root) instead shows plain, non-clickable `(repo-relative)` text rather
than a link that has never been confirmed to resolve, or a `../../..`
traversal into an unrelated repository's layout. Neither candidate being
safe omits the link segment entirely (title/type/owner only). A tumbler
that has been
MERGED into another (a duplicate whose
`alias_of` points at a canonical tumbler — the row survives the merge, it is
never tombstoned) resolves to the canonical entry's data, with a
`merged into` \`nx://catalog/<canonical>\` note — never the stale duplicate's
own fields. A tumbler that no longer resolves at all renders
`[unresolved tumbler: <tumbler>]` rather than crashing; a doc with no such
links opens no catalog client at all. A catalog service outage aborts the
whole render (exit 1) rather than silently reporting every citation as
unresolved (the same nexus-ib6uy precedent `--expand-citations` follows).

```
nx doc render docs/paper.md
nx doc render docs/paper.md --expand-citations
nx doc render docs/paper.md --allow-unresolved        # preserve unresolved tokens verbatim
nx doc render docs/paper.md --out-dir build/          # write to a specific directory
nx doc render docs/paper.md --project-root /path/to/repo  # resolver context (bead DB, rdr_paths); default: cwd
```

### nx doc validate

Parse-and-resolve without emission. Exits non-zero on any unresolved token, and
on any `nx://catalog/<tumbler>` link (GH #896 render/validate half; see
`nx catalog footnotes` for the in-place converter) that no longer resolves —
reported as
`file:line: unresolved tumbler <tumbler> (nx://catalog/<tumbler>)` ONCE PER
CITING LINE (a tumbler cited twice is reported twice; deduplication is correct
for the render footnote, wrong for an error report a reader must act on line
by line). Exit 2 (distinct from exit 1's "this tumbler genuinely does not
resolve") means the catalog service itself was unreachable while checking —
an environment failure, not a content finding; fix the service and re-run.

```
nx doc validate docs/paper.md
nx doc validate docs/paper.md --project-root /path/to/repo  # resolver context (bead DB, rdr_paths); default: cwd
```

### nx doc check-grounding

Report citation-coverage per markdown file — chash / prose / bracket counts
and the chash-coverage ratio. With `--fail-ungrounded` (RDR-086 Phase 4),
additionally exits 1 when any `chash:` span fails `Catalog.resolve_chash`
and prints `file:line: unresolved chash:<first8>…` to stderr.

```
nx doc check-grounding docs/paper.md
nx doc check-grounding docs/paper.md --fail-ungrounded
nx doc check-grounding docs/paper.md --fail-under 0.80   # coverage-ratio gate
nx doc check-grounding docs/paper.md --format json
```

| Flag | Description |
| --- | --- |
| `--fail-ungrounded` | Exit 1 when any `chash:` citation fails to resolve |
| `--fail-under N` | Exit 1 when chash-coverage ratio falls below `N` (0.0–1.0) |
| `--format table\|json` | Report format; default `table` |

### nx doc check-extensions

Flag doc chunks that don't project into a primary source collection at the
given similarity threshold. RDR-086 Phase 4 caller-side fix: the chash spans
in your markdown are resolved to T3 chunk ids *before* calling
the taxonomy's `chunk_grounded_in`, so you get real candidates instead of
the RDR-083 v1 "all inputs returned no_data" warning.

```
nx doc check-extensions docs/paper.md --primary-source docs__art-grossberg-papers
nx doc check-extensions docs/paper.md --primary-source docs__foo --threshold 0.85
nx doc check-extensions docs/paper.md --primary-source docs__foo --format json
```

| Flag | Description |
| --- | --- |
| `--primary-source NAME` | Required. Collection whose projection defines "grounded" |
| `--threshold F` | Projection-similarity cutoff (default 0.70). Docs at-or-above are grounded; below are author-extension candidates |
| `--format table\|json` | Report format; default `table` |

### nx doc cite

One-shot authoring command: given a claim string, search the target collection,
resolve the top chunk's hash via `Catalog.resolve_chash`, and emit a paste-ready
`[excerpt](chash:<hex>)` markdown link. With `--json`, returns the full
`{candidates, query, threshold_met}` envelope.

```
nx doc cite "orange foxes navigate Voronoi fields" --against docs__art-grossberg-papers
nx doc cite "chromatic analysis" --against docs__art-grossberg-papers --json
nx doc cite "claim" --against knowledge__corpus --limit 10 --min-similarity 0.25
```

| Flag | Description |
| --- | --- |
| `--against <collection>` | Required. Collection to search for a grounding chunk |
| `--limit N` | Candidate fan-out (default 5); tied candidates within 0.01 surface in `--json` |
| `--min-similarity F` | Maximum acceptable distance (lower is stricter); default 0.30 |
| `--json` | Emit full candidate schema instead of a markdown link |

Exit codes:
- `0` — cite emitted; in JSON mode, `threshold_met=true`
- `1` — top distance above `--min-similarity`; stderr warning, stdout empty (markdown); JSON still returns candidates
- `2` — the store holds no chunks (index content first with `nx index`), the collection has no indexed content, or the resolver cannot open

---

## nx doctor

Health check for all dependencies.

```
nx doctor
```

**Exit codes (7.21.0, nexus-be6x8).** The exit code says what the glyphs
say: `0` — every check is ✓ or ⚠ (soft warnings never move it, RDR-129 B4);
`1` — at least one hard ✗, something needs fixing; `2` — at least one fatal
✗, nexus cannot function (a broken generation layout, a missing base
interpreter). Before 7.21.0 only the two `fatal` checks could move the code,
so a sweep that printed genuine ✗ lines exited `0` and any script gating on
`$?` read a constant. Automation that wants "healthy or only warnings" tests
`== 0`; automation that only cares whether nexus will run at all tests `< 2`.

**One mode per invocation (7.65.0, nexus-sis0m.2).** Each `--check-*`,
`--fix-paths` and `--clean-*` mode runs and returns, so a command naming two
of them used to run only the first and exit on its result. Naming more than
one mode is now a usage error that lists them; run each separately.

**Retired plugin row (7.65.0, nexus-qocnk).** The default sweep reads Claude
Code's plugin registry and fails the "Retired Claude Code plugin" row while
`nx@nexus-plugins`, the plugin's name before the conexus rename, is still
installed. Claude Code does not remove a renamed plugin, and the old one keeps
running its own hooks, which on v4.34.x approved every Bash command
(GHSA-mc84-6gjq-vm2p). The remedy is `/plugin uninstall nx@nexus-plugins`.
Only that marketplace's `nx` counts. The row reads "none installed" on a box
without the plugin or without a registry.

**Process footprint row (nexus-3ceda.3).** "Process footprint" lists each
running supervised daemon (the storage service supervisor and the aspect
workers) with its own resident memory, peak, CPU seconds and threads, read from
the `footprint` the daemon writes into its lease on each heartbeat (on macOS memory is the larger of resident size and the physical footprint, which counts compressed pages; threads are OS threads on Linux and Python threads elsewhere; sampled at
most every 30 s; a sample older than 5 minutes shows its age). It warns when one
is past `NX_FOOTPRINT_WARN_MB` (default 1024). It measures the Python
supervisor process, not the Java engine it runs. Memory reads on Linux and
macOS; on Windows only CPU and threads. With no supervised daemon running the
row passes and says so. The console's health panel shows the same row.

**Unfinished session starts row (nexus-fban1).** Claude Code cancels the
`session-start` hook at the timeout its `hooks.json` entry states, and a hook
that is cancelled or crashes prints nothing: the session then starts without
the guidance, the resume line or the T1 handoff. The row counts such starts of
the last 7 days and names the latest (source, session, local time); with none
it says when the last session start was recorded, or "no session start
recorded" when the detector has never run. It warns when there are any, when
the last start could not write its marker, and when the markers cannot be read;
it never fails the sweep. The user of the affected session is also told at its
next prompt, with `/clear` advised only where the session the user is then in
began with a startup or a clear (after a resume, compaction or fork it would
drop the conversation). On Windows, where the cancel can miss the hook process,
the limit is counted from when Claude Code started the hook's first process,
and a run that ends in the last half second of it is still counted: its output
may not have been read, and writing it succeeds either way. Another session's
start adds one line about it for the model only once the affected Claude Code
process is gone, or when no prompt there will tell it (a plugin without the
notice, or no `CLAUDE_PID` in the hook's environment). A lost start of an
unattended run (`claude -p`) is told to no session; the row counts it. The
markers are under `<config>/hook-runs/`, and the 20 newest reported ones are
kept in `hook-runs/unfinished/`, so a count past that reads "at least". A start
that is stopped or crashes before the hook's Python verb has written its marker
(a slow `uv` or interpreter start, an install that cannot be imported) leaves
nothing and is not counted. The Codex session start
(`nx-hook codex-session-start`, 10 s limit) is not covered: it writes no
marker, so a Codex start that is cancelled goes unnoticed.

**Config directory access row (Windows only, nexus-f9bgu.50).** "Config
directory access (non-elevated)" fails when the config directory's access list has
no entry for the current user (the shape an elevated first run leaves, which
grants only Administrators and SYSTEM) or cannot be read, so a normal session
cannot write it. The fix it prints is an `icacls` grant to the current
user, run from an elevated Command Prompt. The row is absent on POSIX.

**Smart App Control row (Windows only, nexus-f9bgu.57).** "Smart App Control"
reads `VerifiedAndReputablePolicyState` under
`HKLM\SYSTEM\CurrentControlSet\Control\CI\Policy`. The registry value alone does
not decide: with it on, in local mode, the row runs the real PostgreSQL bundle
binary (`--version`, once a bundle is installed; an unsigned stand-in
executable before that) and asks whether Windows blocks it. A program that ran
is a warning (the registry says on but nothing is blocked now, and Windows can
start enforcing). The row is a failure only when the bundle binary is blocked
(`WinError 4551`) or cannot be tried. In cloud mode on is a warning, where its
effect is not measured. Evaluation is a warning, because Windows can switch it
on later. A state that cannot be read is a warning; off passes. `nx init`
follows the same probe: it refuses local provisioning when the state is on and
an unsigned stand-in does not run (blocked, or not told), and goes on when it
runs. A bundle binary blocked after the download raises the same refusal
instead of a raw `[WinError 4551]`. See
[Smart App Control](windows-install.md#smart-app-control). The row is absent on
POSIX, and also on a Windows that has no Smart App Control (the registry value
does not exist, as on Windows 10 and older Windows 11).

**Local PostgreSQL version row (nexus-90flw).** "Local PostgreSQL version"
reads the bundled cluster's `PG_VERSION` marker (no connection) and fails below
PostgreSQL 17, the engine's floor (a cluster keeps the version that created it;
the service exits with `event=pg_version_below_floor`, or `pg_ctl` refuses the
directory as incompatible), and also when the marker cannot be read. The remedy
is in [migration-runbook](migration-runbook.md#a-local-cluster-older-than-postgresql-17).
The row is absent where there is no bundled cluster: a box that has not run
`nx init`, or one using a managed Postgres.

**Local PostgreSQL authentication row (nexus-ja4pq).** "Local PostgreSQL
authentication" reads the bundled cluster's own `pg_hba.conf` (no connection, no
password) and fails while any active line still says `trust`, which let any
local OS account connect to the cluster's port without a password. New clusters
are `scram-sha-256` from creation; an older one is converted on the next
`nx daemon service start`, and the row also stays red when that conversion
failed and rolled back (the reason is the `pg_auth_migration_failed` line in the
nx log). The row is absent where there is no bundled cluster: a box that has not
run `nx init`, or one using a managed Postgres.

**Supplementary checks (new in 7.11.0).** After the default sweep prints its
own result, `nx doctor` additionally runs the cheap, read-only subset of the
`--check-*` diagnostics inline: `resources`, `plan-library`, `taxonomy`,
`aspect-queue`, `t1`, `engine-activity`, `index-failures`, `fanout-floor`,
`ghost-sweep`, `harness-grant`, `docs-aspects-config`, `sensitive-in-aspect-eligible`, `sensitive-with-aspects`,
`sensitive-in-external-embedder`, `sensitivity-mcp-output`, `uri-residue`, `codex`
(the last ten have no `--check-*` flag of their own, `fanout-floor` through
`codex`: they only run as part of this supplementary set. `t1` does have
`--check-t1`).
`codex` (RDR-268 Step 4, nexus-c6t9v.1.9) prints rows only when a Codex CLI is on the machine (`NX_CODEX_BIN`, `codex` on `PATH`, or the ChatGPT
app's copy), and one line saying so otherwise: the Codex version against the verified floor (0.177.4) and whether the conexus hooks are
trusted, untrusted or changed since trusted (Codex skips the last two without a message). The trust is recomputed from `config.toml` in
`$CODEX_HOME` and the installed plugin; the only Codex process started is `codex --version`, run in an empty temporary `CODEX_HOME` that is removed afterwards (the real Codex writes under its home even for that), and the whole row is bounded at 3 s. It warns
and never gates. The Codex `setup_status` answer carries the same rows.
`docs-aspects-config` (nexus-l46pu round 2) warns when a local
`aspects.docs_collections` glob matches a registered `docs__` collection
whose engine `aspects_enabled` is not yet `True` — the engine is
authoritative once it has an opinion (see [Aspects](configuration.md#aspects)),
so an unsynced local match is silent cross-machine drift. N/A on a machine
with an empty `docs_collections` list.
`sensitive-in-aspect-eligible` and `sensitive-with-aspects` (RDR-243,
nexus-rfvyy.6.17) are the same two rows `nx catalog doctor
--sensitive-in-aspect-eligible` and `--sensitive-with-aspects` print: a sensitive document
whose collection has an aspect extractor or already holds aspect rows (warn), and a sensitive
document that already has an aspect row or a queued aspect task (fail; one `nx enrich delete
--tumbler <t>` line each). Both read the engine's bounded sensitive list
(`GET /v1/catalog/sensitive`), never the catalog's documents. Both read `[ ]` not applicable, never a pass, on a tenant
with no sensitive documents, and `[ ] not checked: <cause>` when the list is unavailable or capped above 10,000
documents, the engine lacks the sensitivity column, or the catalog or the aspect store cannot be read. A "not checked" row
never fails `nx doctor`. The warn row prints and never changes the exit code; a `sensitive-with-aspects`
fail is the one supplementary finding that gates: `nx doctor` (text mode) exits 1 on it, as
`nx catalog doctor --sensitive-with-aspects` does. That dedicated command also exits 3 when its row reads "not checked";
`nx doctor` does not. See [Sensitivity, Doctor rows](sensitivity.md#doctor-rows).
`sensitive-in-external-embedder` and `sensitivity-mcp-output` (RDR-243, nexus-rfvyy.8.7) are the rows `nx catalog
doctor --sensitive-in-external-embedder` and `--sensitivity-mcp-output` print; both warn and neither gates.
`uri-residue` (RDR-229 P1.2, nexus-p2m1x.2) is the row `nx catalog doctor --uri-residue` prints (see that flag above); it warns and never gates.
`ghost-sweep` (nexus-29drn) reports the
current RDR-204 ghost-collection count via a dry-run call to the same engine
route [`nx catalog sweep-ghosts`](#nx-catalog-sweep-ghosts) uses, and names
that verb when the count is nonzero — see that section for why this row
exists (the automatic per-tenant sweep runs at most once for the life of the
estate). Reads `[ ]` not-applicable, never a red/warn, when the catalog
writer cannot be resolved, the engine is unreachable, or the engine predates
the route. `harness-grant` (RDR-219 amendment, nexus-wauo1.35 / .38) reports
whether this process's own environment carries
`NX_HARNESS_CLAUDE_OAUTH_TOKEN` — present only under a harness launched
through `tests/e2e/lib/claude_mcp_grant.sh`'s nx-mcp dispatch grant, so
`[ ]` not-applicable is the expected reading on every ordinary install.
Before 7.11.0 all fourteen `--check-*` modes were
opt-in only, so a real backlog was invisible unless an operator happened to
run its exact flag (the motivating case: an aspect-queue throwing hundreds of
claim failures while nothing in the default run watched it). These are
visibility-only and never change the sweep's exit code: their failure
semantics are not uniform, so gating on them would be an unreviewed policy
change. Each runs isolated, so one crashing cannot hide the rest, and the
section ends by naming the flags a default run still does NOT cover
(`--check-schema`, `--check-search`, `--check-quotas`, `--check-mcp-logs`,
`--check-tier-discipline`, `--check-storage-boundary`,
`--check-post-store-hooks`, `--check-mineru`, `--check-wal-retention`,
`--check-collection-shape`, `--check-embeddings`, `--check-assignments`,
`--check-references`) so the blind spots stay explicit.

**Rows the default sweep does not read the whole catalog for (F30, nexus-f3yqd.6).** A default run must stay
fast as the catalog grows (measured on a laptop tenant: 2 m 16 s before this change). The three index-run rows
(stale index-run fences, failed index runs with hidden chunks, tumbler allocator drift) are read from the engine's
two census routes (`GET /v1/catalog/index-run/census`, `GET /v1/catalog/owners/next_seq_drift`, engine 0.1.189):
two bounded requests and no walk of the catalog. An engine that does not advertise `catalog_index_run_census_supported`
and `catalog_next_seq_drift_read_supported` gets three `[ ]` `not checked` rows that say its `/version` does not advertise the census routes (engine 0.1.189 or later; on the managed service, also the edge's `/version` allowlist). A `/version` probe that itself failed says so and asks again on the next run.
Whatever the engine cannot answer (a bucket that timed out, a 404 or 503) prints `[ ]` `not checked`, and a capped
failed-runs census with nothing found prints `not fully checked`, never `none`. The supplementary taxonomy row prints
`not checked` and names `nx doctor --check-taxonomy`. These
lines are marked not checked (`[ ]`, and `"status": "skipped"` under `--json`): neither a pass nor a warning,
and they do not change the exit code. The section is printed on the human-readable path
only. Under `--json` the main sweep's rows keep their shape, with one addition: a row not checked this run has `"status": "skipped"`, counted in `summary.skipped`.

Checks (live T3 first): the nexus-service vector reachability probe (RDR-155: probed unconditionally — a pgvector install with the service down does NOT doctor all-green), the T3 collection census via the pgvector service, the service bge-768 model in local-service mode, and (local-service mode only) the service cross-encoder reranker model.

**LLM backend (nexus-2k66t.3).** The "LLM backend" row names the backend the LLM steps use and why (`cli: claude is on PATH`, `anthropic: claude is not on PATH; the anthropic API is used (anthropic_api_key is set)`, `openai_compat: ...`) and never prints a key. A box with neither `claude` nor a key is reported as not applicable (a pass: search and storage work). It warns when `llm.backend` names a backend that cannot serve (`anthropic` without a key, an `openai_compat` without a base_url and model, an unknown value). The "Answer-kind extraction" row (nexus-jypmj.16) says whether the structured request extraction that feeds the answer-kind gate can run here: it names the backend and model (`runs on cli (claude is on PATH), model haiku`), is not applicable (a pass) when `NX_ANSWER_STRUCTURED_EXTRACT` or `NX_ANSWER_KIND_ELIGIBILITY` is off or the box has no LLM backend at all, and warns for an `openai_compat` endpoint (it runs its configured model, not the measured Haiku) or a backend setting that cannot serve, because every request then keeps its first-pass kind, and the answer-kind gate runs in shadow for it (it reports what it would exclude and excludes no plan; the one-source rule still excludes citation-traversal for a request naming exactly one source). It makes no model call; for the `cli` backend it runs `claude --version` once (bounded to 5 s) and warns when that fails, because a `claude` that is on PATH but cannot start used to read green. A CLI that starts but cannot answer (signed out, offline) is not seen here, and the row's detail says so. A process whose extraction calls keep failing also logs one `answer_kind_gate_extraction_failing` warning per streak; an extraction that works re-arms it. The warning and the row both name the choice: `NX_ANSWER_STRUCTURED_EXTRACT=0` saves the failed call's wait on every request, and what a shadow gate forfeits (refusing a wrong-shape plan) a failing process has already lost. The "LLM key persistence (GUI spawn)" row warns when the key the chosen backend would use is in shell env only, naming `nx config set anthropic_api_key "$ANTHROPIC_API_KEY"`; it stays silent when `claude` is the backend, so exporting `ANTHROPIC_API_KEY` for other reasons is not nagged.

Data-token self-minting (nexus-wrwb7, RDR-005 2a): a `mint_token` presence + reachability check that always runs (not behind a `--check-*` flag). Unconfigured (the default — most installs) reports a loud-but-passing skip line, since self-minting is optional and the static `service_token` path runs unchanged. When `mint_token` IS configured it routes through `DataTokenManager`'s own process-wide, TTL-cached singleton (never a throwaway manager — nexus-ssqk9 fixed a residue-discipline bug where the check used to mint a FRESH token on every single `nx doctor` invocation) and reports which of three things happened on success, plus the granted TTL: MINTED a fresh token, REUSED one already live in-process, or REUSED one borrowed from the cross-process lease file (nexus-9c7t9, below). A real `nx doctor` invocation is its own fresh subprocess with an empty in-process cache, so its own two outcomes are "minted a fresh" (no lease existed yet, or it had gone stale) or "reused the cached (lease file)" (a prior `nx` invocation's mint is still fresh); "reused the cached (in-process)" is observable only inside a long-lived process such as the MCP server. Degrades to a soft warning (never fatal, never a silent "ok") on an unresolvable endpoint or a rejected mint. If the credential is bound to a tenant other than `"default"` (see `mint_tenant` above), configure `mint_tenant` too — the doctor check mints against `mint_tenant` (or `"default"`) exactly like every other call site; an unconfigured `mint_tenant` against a mint-locked credential bound to a different tenant surfaces as the same 403 the `mint_tenant` table entry above documents. The managed edge forwards the client's `Authorization` on `/v1` unvalidated (conexus-qomd), so a successful mint means the engine checked this credential and its tenant.

**Cross-process data-token lease cache (nexus-9c7t9).** Every successful mint also (best-effort) persists the short-TTL data token — never the mint credential itself — to `~/.config/nexus/data_token_lease.<key>` (mode `0600`, atomic write; `<key>` is a filesystem-safe digest of the endpoint host:port and tenant, never a raw URL). The NEXT `nx` invocation for the same `(endpoint, tenant)` borrows this lease instead of minting, as long as it is still within the same 20%-of-TTL freshness window the in-process cache uses; a stale, corrupt, or foreign lease is silently ignored and the manager mints as before, so a lease-write failure never breaks a mint. This is what makes back-to-back scripted `nx` loops safe: before this cache, every invocation minted its own token and 5+ back-to-back invocations in one minute exhausted the engine's `MintRateLimiter` default burst (5 per credential+tenant per minute) and failed loud; now the engine sees roughly one mint per `(endpoint, tenant)` per TTL window rather than per invocation, and the rate-limiter ceiling only binds a genuine cold-start storm (many `nx` processes launched concurrently before any lease exists), not ordinary sequential CLI usage. `nx uninstall` removes every `data_token_lease.*` file unconditionally, alongside the managed credentials.

Then, corpus-integrity checks (both modes, all read-only, all degrade to a skip rather than crash `nx doctor`): dimension-orphaned collections (nexus-9tsdf, remedy `nx collection prune`); the embedding-profile rows (RDR-204 Day 2, nexus-ft04v.31, 7.38.0): the engine's install-scoped profile per content type (`GET /v1/catalog/embedding_profile`), the client's intent (`local.embed_model` plus key state) against it (a disagreement names the service restart, since the engine reads the model only at spawn), off-profile live collections (informational), and `disputed`, `dormant` and `quarantine` rows each with their remedy; an engine below the route reports the row as unread rather than clean; the re-embed job rows (nexus-s08oe): the off-profile row follows the job's rule and the *Re-embed jobs* row reports running and failed jobs (local mode; see [the re-embed job](#nx-collection-re-embed-job)); **the dangling-manifest ROW census RETIRED (RDR-191 Phase 6, nexus-o8dil.33, 2026-08-15)** — `nx doctor` used to run a corpus-wide "populated manifest whose ROWS no longer resolve to a T3 chunk" sweep via the engine's `manifest_verify_all()`; that function is DROPPED, and the check is removed entirely, because the manifest-chunk FK (`catalog_document_chunks -> nexus.chunks`, VALIDATEd) now REJECTS the dangling state at write time — there is no longer anything for a corpus-wide sweep to find. The per-document form (formerly `nx catalog manifest-verify`) is [retired](#nx-catalog-manifest-verify--retired) the same way; use `nx catalog verify --collection NAME` for the one surviving damaged-manifest detection surface (client-side, per document, independent of the retired engine function — see [nx catalog verify](#nx-catalog-verify)). The pre-backfill NULL-collection census (`manifest pre-backfill rows (collection IS NULL)`) is UNAFFECTED and still runs — the FK does not cover NULL-collection rows (`MATCH SIMPLE` exempts them), so that census remains live. **The `--check-dangling-links` / `--strict-dangling-links` flags are RETIRED (RDR-194 Phase P1, bead nexus-tk070.p1, 2026-08-15)**, the identical shape as the manifest-verify retirement above: `nx doctor` used to report `catalog_links` rows whose `from_tumbler`/`to_tumbler` resolved to no document at all (nexus-ysrwi, GH #1419 issue 7) via the engine's `GET /v1/catalog/links/orphaned`; the flags are gone because `fk_catalog_links_from_document`/`fk_catalog_links_to_document` (`catalog-032-links-tumbler-fk.xml`, ON DELETE CASCADE) now REJECT a link naming a tumbler with no `catalog_documents` row at write time, so that state is unreachable by construction. The underlying `GET /v1/catalog/links/orphaned` route and the `HttpCatalogClient.orphaned_links()` method are NOT retired — they still report the one case the FK deliberately does not cover (a link whose endpoint document exists but is TOMBSTONED, since soft delete does not fire `ON DELETE CASCADE`); there is simply no `nx doctor` flag surfacing it any more. `nx catalog purge-trash`'s stranded-chunk count (the opposite direction: existing T3 chunks with no live manifest referrer) is unrelated to any of the above and still runs; stale index-run fences (only under `nx doctor --check-index-runs`) — documents stranded in `index_state='indexing'` beyond 6 hours (safe but wasteful: every intervening `nx index` re-chunks and re-embeds at full cost; remedy `nx index repo <path> --force`; nexus-5xn3k.6); failed index runs with hidden chunks (only under `--check-index-runs`) — documents stamped `index_state='failed'` whose run stored chunks but never wrote their manifest rows, so live(c) hides those chunks from every read (since RDR-223 every writer sends a chunk with its owner row, so a failed run no longer leaves such chunks and a failed run does not rebuild a manifest, nexus-z0o2p.35; this row finds the debris of runs made before that, or killed outright); remedy `nx catalog reconcile`, then re-index the source; PDF chunk metadata — PDF chunks still carrying the streaming uploader's placeholder metadata (empty `title`, no `extraction_method`), which means the extraction post-pass never landed or a late write overwrote it; readers keyed on the chunk title skip them silently (`nx enrich bib` is not one since nexus-6pfgb.21: it selects chunks through the catalog document's manifest). Scans every `knowledge__`/`docs__` collection with an engine-side filter, names each affected document by source URI (chunks whose source URI does not resolve, which includes chunks no manifest names, are listed apart by content hash), and names a collection it could not read as NOT CHECKED rather than counting it clean; remedy a `--force` re-index of the named document, then `nx enrich bib` (nexus-rte90, the detection half of nexus-w94eo); chash width-conformance — width-non-conformant chash rows (the GH #1414 class, `octet_length(chash) <> 32`) via the engine's tenant-scoped `GET /v1/catalog/chash/conformance` route (nexus-du2dw, RDR-180): reports per-dim (`embedding_<dim>` column of the unified `nexus.chunks` table) total/non-conformant/sample counts, names collections it cannot route to a dim instead of silently skipping them, and degrades honestly (loud skip, never a false clean) on a pre-route engine; and tumbler-allocator ("next_seq") drift (only under `--check-index-runs`; it counts tombstoned children) — owners whose sequence counter has fallen at or below their own highest child. Self-heals per-owner on that owner's next registration (`nx index repo <path>`; the check's own text says `nx index <path>`, a form that does not exist); the engine also exposes an all-owners `sweepNextSeqDrift` converge route for the same drift class, not yet wired to a `nx` client verb (nexus-0ehwe).

Then: Voyage AI key, git binary, git hooks status for registered repos, the MinerU server (as of 6.16.0 probed only when actually provisioned — an explicit non-default `pdf.mineru_server_url` or a live `nx mineru start` pid; unprovisioned fresh boxes render the not-configured skip instead of a red ✗), index log last-write time, orphaned PDF checkpoints, orphaned pipeline buffer entries, PDF extraction (mineru) (the modules MinerU imports, `mineru`, `cv2`, `torch` and `torchvision`, are present; a missing one is a hard failure, because a MinerU pass that cannot import is an indexing error, not a PyMuPDF fallback), a `Docling model cache` warning that appears only when a leftover Docling model cache (about 1.1 GB, in the Hugging Face hub cache or at `NEXUS_DOCLING_ARTIFACTS_PATH`) exists and prints the `rm -rf` command to remove it (nothing deletes it automatically), T2 schema applied, T2 best-effort writes (the meter's only producer — the RDR-129 chash dual-write hook — is retired by RDR-187, so a nonzero count is reported as a frozen HISTORICAL count, never a warning), and — in service mode — a stray T2 autostart unit left over from a pre-service-mode install (GH #1405: soft warning naming the unit path and the removal command). (The RDR-129 T2 daemon-singleton check is retired along with the T2 daemon it guarded — nexus-i711w Stage 2 sub-stage B; the single-writer invariant it enforced now belongs to Postgres, not to a pid count.) The Voyage credential line (`VOYAGE_API_KEY`) is informational only: it describes enrichment/engine-bootstrap config, never a serving requirement, and is never fatal — the live T3 health surface is the vector-service probe above and `nx daemon service status`. (The `CHROMA_*` credential rows retired with the migration machinery at RDR-155 P4b.)

Migration-report checks retired (RDR-155 P4b): the RDR-178 migration-report / write-divergence doctor rows died with the migration machinery; `<config>/migration-reports/*.json` files on disk remain as inert audit artifacts.

```
nx doctor --clean-checkpoints   # Delete orphaned PDF checkpoint files
nx doctor --clean-pipelines     # Delete orphaned pipeline buffer entries
nx doctor --fix --dry-run       # Count the catalog garbage --fix would delete; deletes nothing
nx doctor --fix                 # DELETE catalog garbage permanently (orphaned links, tombstones past 1 day)
nx doctor --fix-paths           # Migrate absolute file_path entries to relative (catalog + T3)
nx doctor --fix-paths --dry-run # Preview migration without applying
```

**Other check flags:**

| Flag | Description |
|------|-------------|
| `--check-search` | Run probes 3a and 3b: the name-resolution canary from `src/nexus/name_canaries.py`, then a retrieval probe that queries each collection with one of its own chunks and checks that some other chunk survives the distance threshold. A collection whose nearest real neighbours all fall past its threshold is a warning row naming that distance, the threshold, and the sample it rests on. Exits 2 when a surface raises, when a collection's registered embedding model is not one its own catalog row's content type allows, or when the model check judged nothing. The expected model follows the install's embedding posture (bge-768 on a local bge install, Voyage on the voyage profile and in cloud mode), and either family's model is accepted for a content type, since bge and Voyage collections can coexist (RDR-210): the posture's model, the Voyage canonical for that type, or the local bge token. Any other model (`voyage-code-3` on a docs collection) is `model_drift`. It is a row-consistency check, not a compare against the label's model token, which is not authority once the one-row rename is live (8.5.6 and later, after the engine's restart, a rename changes only the label); a collection whose row has no content type is judged by its label, and a collection with no content type in either (an engine-minted `c<id>`) is counted as unjudged and printed in a `Model check:` line (`model_check` in `--json`). When every examined collection is unjudged the line says NOT RUN and the exit is 2: nothing was compared, so it is not a pass (RDR-087 Phase 3; GH #1702) |
| `--check-resources` | Probe POSIX semaphore headroom and count orphan multiprocessing trackers (MinerU workers and trackers re-parented to init after ungraceful MCP shutdowns; each holds POSIX semaphores until it exits). Exits 2 with `Errno 28` when the namespace is exhausted. Only your own processes are counted: another user's tracker is neither counted nor named. Zero is a green row. Any orphan is a warning that names the owner, the first ten pids and the total count, and prints a `kill -TERM` line for those pids (never SIGKILL a tracker; run the check again for the rest). At 1000 or more the row is marked URGENT and printed on stderr |
| `--check-index-runs` | Run only the three index-run rows (they also run in the default sweep), read from the engine's census routes (engine 0.1.189 or later; an older engine prints them not checked): stale index-run fences, failed index runs with hidden chunks, and tumbler allocator drift (which counts tombstoned children, as the engine's own sweep does). Exits as the default sweep does on a failing row |
| `--check-taxonomy` | Verify the `topic_links` ≡ projection-assignment invariant (GH #252) against the ENGINE. Exits 1 on drift or an engine-side error, 2 when no engine answers or the deployed engine lacks the `/links/drift` route (unverifiable is not a pass; the frozen-SQLite fallback was deleted 2026-08-29 — there is no path back to that era) |
| `--check-tier-discipline` | Audit tier-write activity for the current session: prints the tier-write summary and warns when a substantive session has no write-back (Phase 1B nexus-a52i) |
| `--check-mcp-logs` | Summarize ERROR/CRITICAL events in nexus's OWN structured MCP log (`<NEXUS_CONFIG_DIR>/logs/mcp.log` plus rotations), counted by event name with the most-recent example per event. Until 7.11.0 this scanned ONLY Claude Code's per-server cache, so nexus's own error signatures had no automated consumer at all; that cache scan survives as a clearly-labeled secondary section, since it carries a distinct signal the nexus-side log cannot (client-side stdio transport death: `STDIO connection dropped`, `stdio transport error`, macOS only, skips cleanly elsewhere — RDR-094 Phase H, nexus-50u5) |
| `--mcp-log-hours N` | Lookback window in hours for `--check-mcp-logs` (default: 24) |
| `--check-storage-boundary` | RDR-120 P0.A AST-scan for direct `sqlite3.connect` / `voyageai.Client` calls and `T2Database`/`T3Database` constructions outside the named allowlists in `storage_boundary_lint.py`. The per-line `# epsilon-allow:` escape token is retired (RDR-186 P4): surviving sites are enumerated per file with exact counts; a new site is a hard violation |
| `--fail-on-violation` | With `--check-storage-boundary`, exit 1 if any violation is found (otherwise the lint is informational). With `--check-schema`, treat an honest N/A (fingerprint withheld by design) as a failure too — for release-gate callers that need an actual OK rather than an unprovable N/A that reads identically to a pass (nexus-b1v9z) |
| `--phase ID` | With `--check-storage-boundary`, the RDR-120 phase identifier used to record the `120-phase-<phase>-catalog-allowlist-count` T2 metric |
| `--check-t1` | Diagnose T1 session lease presence + freshness. Checks `~/.config/nexus/t1_session_lease.<session_id>`. Exits 1 only when a session-id resolves AND a lease file exists AND it is expired/corrupt; a resolved session with no lease file at all is informational (a bare CLI legitimately has none — the MCP lifespan mints its own) |
| `--check-mineru` | Verify MinerU is importable and run a real one-page parse against a synthesized formula PDF (nexus-gqrg0, GH #1533) — surfaces a corrupt install, or a resolved dependency (e.g. `pdftext`) that breaks mineru's own parse path, at doctor-time instead of waiting for the first math-heavy PDF index to fail. Reports an informational skip when model weights are not yet downloaded. Exits 1 when a row is red; a MinerU server running from an environment other than the current install is a warning, with `nx mineru stop` then `nx mineru start` as the remedy |
| `--check-wal-retention` | Sample retained WAL bytes (local service only) via `pg_ls_waldir()`, escalating a `nexus_svc` session to `pg_monitor` with `SET ROLE` first — unconditionally, since `nexus_svc` is `NOINHERIT` in every deployment posture, so `pg_monitor`'s privileges are never ambient without it. Purely informational (RDR-191 Phase 4 trough-window context, not a pass/fail gate): **always exits 0**. Reports UNMEASURED (never a false clean) when the sample can't be taken |
| `--check-collection-shape` | Read-only shape audit of the collection set against [docs/collections.md](collections.md), the doctor surface of `nx collection shape`: one row per check with its finding count and an examined count so a clean tenant is never confused with an audit that saw nothing. Findings are curation input and never fail doctor; **exit 1 only when the tenant cannot be read** (nexus-ger23) |
| `--check-embeddings` | Embedding drift probe (nexus-f9duo): samples chunks per collection, embeds their stored text again with the collection's registered model (`POST /v1/vectors/embed`, which stores nothing) and compares with the stored vector. A chunk below cosine 0.99 is named with its collection's median and minimum; healthy engine-written chunks measure 0.998 or above, and the nexus-tysei stale vectors sat at 0.25 to 0.87. `--embeddings-sample N` (default 20, max 300) sets chunks per collection, drawn from non-overlapping windows at random offsets in four equal strata (engine rows are ordered by chash, so a window is not one document or one indexing era); a sampled chunk with text but no stored vector at the collection's dim (a re-embed in progress) is counted and not compared, and a collection with nothing comparable is named NOT CHECKED; `--embeddings-collection NAME` (repeatable) narrows the scope from every collection holding chunks; `--embeddings-seed` repeats a sample (default: today's UTC date, printed in the result). **Exit 1** when any sampled chunk is below the floor, when any collection could not be probed, or when nothing was compared. Opt-in because it costs one embedding call per sampled chunk. Remedy: `nx collection re-embed <collection>`, a production write |
| `--check-assignments` | Cross-collection ("projection") topic-assignment audit (nexus-v4pj4): since engine-service-v0.1.132 the projection pass of `assign_from_chashes_<dim>` picks each chunk's nearest FOREIGN-collection centroid via an HNSW `LATERAL` (approximate) instead of an exact join — measured equal to exact under production insertion order, but a wrong pick would be silent. Round 1 compared a STORED historical pick against today's live centroids and could false-alarm on healthy taxonomy growth; round 2 closes that structurally with a new read-only engine route, `POST /v1/taxonomy/assignments/cross-preview` (`nexus.cross_preview_<dim>`, taxonomy-021 — a read-only twin of `assign_from_chashes`'s cross branch: the byte-identical `batch`/`nearest` CTE under the identical HNSW/access-path settings, but no persisted INSERT, so it can never write to `topic_assignments`). For each sampled chunk this compares the engine's LIVE ANN pick (via that route, right now) against an exact Python recompute over the SAME live foreign-centroid snapshot fetched in the same run — never a stored row; a currently-persisted assignment, if any, is shown in a disagreement's report line as context only (`stored=N`), never consulted to decide pass or fail. Same tie-break as the engine's own `ORDER BY distance, topic_id`. From the next engine cut both the pick and the recompute leave out the centroids of superseded collections (nexus-2k8wi), which a supersede tombstone keeps. At the default sample of 20, a systemic wrong-pick rate of 10% is caught with ~88% probability, 20% with ~99%; a rare, isolated bad pick under 1% of a collection's population may not land in any one run's sample. `--assignments-sample N` (default 20, max 300), `--assignments-collection NAME` (repeatable; default: every collection holding chunks), `--assignments-seed` (default: today's UTC date). Each sampled chunk's foreign-centroid snapshot is fetched twice per attempt — once immediately before the `cross-preview` call, once immediately after — and compared; a change (a topic added, removed, or revised in place mid-probe) means this collection's batch is not compared this run, retried once, and if it still changed, reported CHANGED DURING PROBE rather than risking a comparison against a snapshot the engine's own answer never actually saw. **Exit 1** when any sampled chunk disagrees beyond a float-noise tolerance, any collection could not be probed, or nothing was compared. A collection with no live foreign centroid to project onto is not applicable; a sample that turned up no comparable chunk is reported INCONCLUSIVE; an engine older than this route 404s on the first call and is reported not applicable, exit 0 — none of the four counts as a failure alone. No billed calls, but opt-in: real per-collection network work (up to `sample` route calls plus up to four foreign-centroid fetches per collection audited), and its false-positive behavior against a real corpus is not yet observed |
| `--check-references` | Reference-only staleness sweep (RDR-169 Gap 6 leg 3): the first production caller of `stat_source`/`staleness_signal` (`nexus.aspect_readers`). Samples up to `--references-sample` catalog documents whose `source_uri` names an external, non-`file://` resource (`https://`, `obsidian://`, `x-devonthink-item://`, `nx-scratch://`, `nx-note://`) and stats each one's CURRENT source against its RECORDED `source_mtime` (or, for `https://` with no usable `Last-Modified`, its recorded `ETag` — see `nx catalog register`/`update` below for how that ETag gets recorded) with up to 8 concurrent stats sharing one `httpx.Client`. Candidates come from one read of the engine's `GET /v1/catalog/docs/by-scheme` per scheme listed, never a walk of the catalog (RDR-241); a registered scheme in capitals (`HTTPS://`) is read as `https`, and a row whose scheme no reader can stat (a leftover `chroma://` row, a Windows drive path) is not read. Reports fresh/stale/dangling/unknown counts per scheme and names the stale and dangling documents (capped). `--references-sample N` (default 10, max 300), `--references-seed` (default: today's UTC date). Every scheme but `https://` is a cheap local check; the `https://` HEAD is bounded per call to `aspect_readers.HTTPS_STAT_MAX_ATTEMPTS` attempts, each up to twice `aspect_readers.HTTPS_STAT_TIMEOUT_S` (httpx applies that timeout to connect/read/write/pool separately), plus `aspect_readers.HTTPS_STAT_RETRY_DELAYS_S` backoff, plus one confirming HEAD after an ETag mismatch — about 81.5s worst case per document, so `ceil(sample / min(8, sample)) * 81.5s` worst case for the whole run (~163 s at the default sample of 10 if every sampled document were `https://` and every one exhausted its retries); a run prints its own estimate for the `--references-sample` it was given as its first line. **Exit 1** when any sampled document reads stale or dangling; `unknown` never fails the check alone. Not applicable (exit 0) on a box with no reference-only catalog documents; **exit 3** (not checked) on an engine without the by-scheme route (no `catalog_docs_by_scheme_supported` on `GET /version`). Remedy for a document stuck at `unknown` because it predates ETag capture: `nx catalog backfill-etags`. A host that mints a fresh `ETag` on every response (no stable validator, which `backfill-etags` cannot fix) reads `unknown`, not `stale`: an `https://` ETag mismatch is confirmed with one more HEAD, and an ETag that changes again while `Content-Length` holds (or is absent from both) and no `Last-Modified` is sent is reported as an unstable validator (nexus-ltrjf); a second ETag equal to the recorded one reads `fresh`. A mismatch the second HEAD repeats, or one where the length also moved, stays `stale`, so a fresh-ETag host whose length also varies still reads `stale`. A real change can read `unknown` this way (a same-length rewrite behind per-node ETags, or a page edited between the two HEADs) |
| `--git-hooks-scope PATH` | Restrict the git-hooks stanza-drift check (part of the default sweep, not a `--check-*` flag) to repos registered at or under `PATH`; repos elsewhere are excluded from the walk rather than reported. The registered-repo catalog is shared machine-wide, not scoped to `$HOME`, so an unscoped sweep run from an isolated automation sandbox also sees (and can be reddened by) every other repo ever indexed on the same machine. Default: unscoped, walks every registered repo (nexus-jds59) |
| `--json` | Emit machine-parseable JSON. On the MAIN sweep (no mode flag) this emits `{"checks": [{name, ok, status: ok\|warn\|fail\|skipped, detail, fatal, fix_suggestions}], "summary": {total, ok, warn, fail, skipped}, "local_mode"}` (nexus-0vycz — previously the flag was silently ignored there). Also honored by `--check-search`, `--check-quotas`, `--check-mcp-logs`. Combining `--json` with any other mode flag that cannot honor it is a usage error, never a silent ignore. |
| `--verbose` | Main sweep only: add the detail the sweep leaves out (nexus-i827c). The Chunks leaf bloat row, when it warns, lists each leaf of `nexus.chunks` that needs attention, read from the engine's operator-only `GET /v1/admin/chunks-leaves` (needs the root service token). A listing from an expired engine view is headed `STALE` with the time of its last read. Ignored by the `--check-*` modes. This is the `nx doctor` flag, not the global `-v`/`--verbose` that turns on debug logging (it is a different flag: `nx -v doctor` and `nx doctor --verbose` do different things) |

**Garbage sweep (7.32.0; Sam, 2026-09-05).** Two rows on every run. `Local garbage` reaps, in place, the litter nothing else touches: `t1_mint_<session>.lock` files older than a day whose session holds no lease (706 had accumulated since July), rotated logs (`*.log.N`) older than 14 days, and `operator-timeout-*` / `operator-budget-*` dispatch dumps older than 7. `Catalog garbage` counts orphaned links (an endpoint that resolves to no live document) and tombstoned documents plus stranded chunks past **one** day; a non-zero count is a ⚠ that offers `nx doctor --fix --dry-run` (counts what would go, deletes nothing) before `nx doctor --fix` (deletes them permanently), and an unreachable engine is a ⚠ too, never a clean row. The catalog count and the `Ghost collections` row are dry runs the engine answers read-only, so they run from a development checkout too (the checkout's production-write guard still refuses every live purge and sweep). Each litter class this repo produces is a row in `nexus.garbage`; a new class is a new row there, not a new command.

The `--fix` flag permanently deletes the catalog garbage the sweep counted (there is no undo; `--fix --dry-run` shows the counts and deletes nothing): it deletes every orphaned link, then runs the one-day `purge-trash` (it fails loud on an engine error), then, on a local install, runs `VACUUM ANALYZE` on each tuple-space table the `tuples.dead_tuple_ratio` row would fail, through the install's own admin credentials (`pg_credentials`), so no database password or SQL is needed (GH #1609; `--fix --dry-run` lists it, a managed service is left to its operator, and a failed VACUUM fails the command), then, when the engine reports a chash width CHECK not validated, starts the engine's validate job and waits for it (the job `nx t3 validate-chash-checks` runs; it deletes nothing, `--fix --dry-run` starts a dry-run job, a refused or deferred CHECK prints its next step without failing the command, and on a managed install it says to ask the operator), then runs the HNSW `search_ef` step, which does nothing on the service-backed store (pgvector tunes HNSW on the server, through the engine's `NX_HNSW_EF_SEARCH`); in cloud mode it prints that tuning is server-side.

**`Beads PRIME.md (user-level)`** (nexus-cnzei.8). Reports `[]` (no row at
all) when neither `bd` nor the beads Claude Code plugin is detected on this
machine. Otherwise reports the state of the machine-wide, conexus-managed
`PRIME.md` [`nx init`/`nx upgrade` install](#nx-init): OK when up to date,
OK ("user-authored, left alone") for a hand-written file at that path OR
one whose marker's recorded body hash no longer matches its actual body (a
hand edit under an intact marker) — never a suggestion to overwrite either
— and a soft warning naming `nx init` or `nx upgrade` as the fix, plus the
same undo text `nx init` prints on a write (delete the file, `--no-beads-
prime`, or `nx config set beads_prime.manage false`), when the file is
missing or genuinely stale (marker hash matches its own body, but that
body predates the currently-packaged template). Never fatal; read-only
except for the detection probe itself.

```
nx doctor --check-schema          # Report where the T2 schema lives
```

The `--check-schema` flag (RDR-076; service-backed since RDR-152) validates
that the T2 schema is actually applied. The local-SQLite table/index/FTS5
census this check used to run died with the `=sqlite` opt-out (RDR-158 P3,
nexus-7bomn); nexus-p0clh replaced it with an unconditional N/A stub that
validated nothing. nexus-vl8lk PORTED it: the check now asks the engine's
`GET /version` for the applied Liquibase changelog fingerprint
(`schema_latest_id` / `schema_changeset_count` / `schema_error`) and renders
an honest verdict — OK with the changeset count, FAIL on `schema_error` or
zero applied changesets, exit 2 (state UNKNOWN) when the engine is
unreachable, or an explicit N/A when the endpoint withholds the fingerprint
by design (managed/cloud service).

The honest N/A is exit 0 by default (nexus-vl8lk: an operator asking "is my
schema okay?" interactively should not get a false failure). Combined with
`--fail-on-violation` (nexus-b1v9z), that same N/A exits 1 instead — for a
release-gate caller (e.g. a sandbox gate) that cannot tell
an honest N/A apart from a real pass by exit code alone, and for which the
whole point of running the check is proving the substrate is actually
present and correct. A genuine `schema_error` or zero-changeset FAIL is
already non-zero regardless of this flag.

```
nx doctor --check-plan-library    # Report plan-library dimensional health
```

The `--check-plan-library` flag (introduced 4.9.13, nexus-4x9q) buckets
every row in the plan library into authored / backfilled / non-dimensional
and enforces the RDR-078 builtin floor. The local-SQLite census this check
used to run died with the `=sqlite` opt-out (RDR-158 P3, nexus-7bomn);
nexus-p0clh replaced it with an unconditional N/A stub that validated
nothing. nexus-vl8lk PORTED it: the check now reads the live plan library
via `HttpPlanLibrary.list_plans` (no new engine route) and renders the same
census against real service data — exit 1 when the global-tier builtin
count is below the floor (fix: `nx answer-plan reseed`), exit 2 (counts UNKNOWN)
when the service is unreachable. No `nx answer-plan repair` hint (that command
group no longer exists; see [`nx answer-plan repair`](#nx-answer-plan-repair-removed)).

**Disk-vs-live template parity (nexus-f1mbo).** The count floor above can
only fail against a library that is nearly empty — it cannot fail against
one that is the wrong shape. Beside the floor, the check now compares every
template shipped on disk against its stored row and fails with the same
exit 1 (fix: `nx answer-plan reseed`, which also rewrites a drifted row — see [`nx answer-plan reseed`](#nx-answer-plan-reseed)) on:

- **missing** — a shipped template with no library row at all;
- **drifted** — a library row whose content no longer matches its
  template.

An **orphaned** row (a `builtin-template`-tagged row with no template
shipped on disk) is reported as a WARN, not a failure — remove it with
`nx answer-plan delete <id>` if intended. When the live listing hits its page cap,
absence is unprovable — the check reports drift (still trustworthy for the
rows it did see) but notes that missing templates were not checked, rather
than silently under-reporting.

A WARN (orphaned rows, or non-dimensional legacy rows) never flips the exit
code on its own — only the FAIL-class conditions above do that. But the
verdict line names any WARN emitted in the same run (`Plan library: passed,
with N warning(s).`) instead of an unqualified pass next to a WARN two lines
above, which read as the block contradicting itself (nexus-eg5tw). It names
the plan library because the default sweep prints this block among its
supplementary checks, where a bare "All checks passed" read as the verdict of
a sweep that had exited 1.

`--check-t3-legacy-metadata` / `--strict-legacy-metadata` (nexus-1714) were
DELETED at nexus-lgdel.l2: the check surveyed local Chroma T3 collections
for pre-RDR-108-Phase-3 `doc_id`/`source_path` chunk metadata, and reported
*not applicable* on every service-backed install. Since the RDR-155 P4b
Chroma deletion (7.0.0) the dependency itself is gone — there is no
Chroma-backed `T3Database` left to survey, in production or in test
fixtures — so the check had reported *not applicable* unconditionally for
every current install; structurally dead, not merely legacy-flavored.

```
nx doctor --trim-telemetry              # Delete aged search_telemetry + hook_failures rows (default 30 days)
nx doctor --trim-telemetry --days 7     # Aggressive retention (minimum 1 day)
nx doctor --trim-telemetry --dry-run    # Preview the row count WITHOUT deleting
```

`--trim-telemetry` trims both age-reaped, no-cascade audit tables: `search_telemetry` (RDR-087, one row per (query, collection) pair on every `nx search` / MCP search call when `telemetry.search_enabled` is true) and `hook_failures` (RDR-164 P0 audit-table TTL parity). Both trims go through the engine (`POST /v1/telemetry/{search,hook_failures}/trim` via `HttpTelemetryStore`) in every mode — there is no longer a local-SQLite arm (nexus-i711w Stage 2 sub-stage A collapsed the seam; nexus-ingey). Run periodically from cron or a CI job; the default 30-day window keeps an analytical signal long enough to detect slow-burn silent-threshold-drop patterns.

Combine with the global `--dry-run` flag to preview the count before deleting anything — the engine computes the preview from the exact same `WHERE` predicate the real delete uses (never a separate count query), so the previewed number is guaranteed to match what a follow-up non-dry-run call removes. `--dry-run` applies to BOTH tables together; there is no way to preview one while trimming the other in the same invocation.

```
nx doctor --check-quotas            # Vector-store limits + embedder caps + reranker + retry headroom
nx doctor --check-quotas --json     # Structured output for dashboards / CI gates
```

The `--check-quotas` flag (introduced 4.9.0, nexus-c590) emits a four-section pre-flight report: (1) `vector_store` — the per-request limits from `nexus.db.limits.QUOTAS` (`MAX_QUERY_RESULTS`, `MAX_RECORDS_PER_WRITE`, `MAX_CONCURRENT_*`, document size caps), which remain the authoritative chunking and paging caps, plus a reachability probe of the T3 vector store; (2) `voyage` — per-model token and dimension caps (`voyage-3`, `voyage-code-3`, `voyage-context-3` in cloud mode, the active local embedder in local mode), and in local mode `voyage.engine`, what the running engine's `/version` says it serves; the engine embeds with the posture it booted with (RDR-210), so a model this config writes with that the engine does not serve is a warning naming the restart command (nexus-9oplr); (3) `cross_encoder` — the reranker's model info; (4) `retry` — the cumulative accumulator from `nexus.retry.get_retry_stats()`, so transient-error backoffs observed in the current process surface alongside the static limits.

For a small-window local embedder (nexus-ajvjx, nexus-spujb), the `voyage` section also reports the model's token window: `max_tokens`, whether chunks are actually checked against it (`enforced`), and the tokenizer file that decides that. When the tokenizer cannot be loaded from disk, `enforced` is `false` and the human-readable report prints a warning line naming the missing tokenizer path — chunks past the model's token window are silently left out of the vector rather than refused, so this line is the visible backstop for that warn-and-skip behavior; the fix is to re-provision the local model (`nx init`).

Exit codes:
- `0` — the T3 vector store is reachable.
- `1` — unreachable; the report is not actionable without a working store. Suitable as a CI gate.

**Breaking change in 7.0.0**: the JSON section key `chromadb` was renamed to `vector_store`. It had carried the dependency's name for machine-consumer stability; RDR-155 P4b removed the dependency, and a MAJOR release is the point at which this documented payload's shape changes. Dashboards and CI gates parsing `--json` must read `vector_store`. The `voyage`, `cross_encoder` and `retry` sections were unchanged by that rename; `retry` later dropped `etl_seconds` and `etl_count` (nexus-nhym2).

```
nx doctor --check-post-store-hooks   # Enumerate registered post-store hook chains
```

The `--check-post-store-hooks` flag (introduced 4.18.0, `nexus-b0ka`) prints every hook the MCP runtime has registered against the document-grain and batch-grain post-store chains, in fire order. Surfaces the side-effect surface that a `store_put` triggers (taxonomy assignment, aspect extraction queueing, link generation, etc.) without grepping `mcp_infra.py`. Use after a hook-registration change to confirm the chain wires up as intended.

```
nx doctor --check-aspect-queue       # Surface RDR-089 aspect-extraction worker depth
nx doctor --check-engine-activity    # Live engine embed activity from GET /v1/status (nexus-s71lr)
nx doctor --check-index-failures     # Surface the durable index-failures backlog (nexus-nukn3)
```

The `--check-aspect-queue` flag (introduced 4.18.0, `nexus-1pfq`) reads the live service queue, not the local file. It reads the `aspects` tuple queue (RDR-235): its available tasks count as pending, its dead tasks count as failed, and its claimed tasks are in flight and count as neither. The report prints one `aspect queue: N pending, N failed (service backend)` line, then a `  tuple queue (aspects): N available, N claimed (in flight, not pending), N dead` line when the queue has any tasks, and `  dead tuple tasks: nx tuple stats aspects` when it has dead ones, then points at `nx aspects requeue-failed`. A queue that cannot be read prints `aspect queue: service backend unreachable (...)` and no count, never a zero. The retired `aspect_extraction_queue` table is not counted in those lines (nexus-hbnml); the engine's `GET /v1/status` reports whether it still holds rows its start-up drain could not move, and the check prints a `retired aspect_extraction_queue table` line for it: nothing when the table is gone, `present and empty` before the next engine start drops it, `UNKNOWN` when the status cannot be read or the engine predates the field, a WARN when its rows cannot be counted, and a FAIL (exit 1) with the count, the reasons and a remedy when rows are stranded (`docs/migration-runbook.md`). The same data surfaces in the `nx console` Aspect Queue card on `/health` for live monitoring.

Exit codes. A pending backlog never fails the check. A WARN line on stderr says the worker is idle when rows are pending and `claude` is not on PATH with no `anthropic_api_key` set, and that does not change the exit code. A second WARN, with the same exit code, says rows are pending, `claude` is available and no aspect worker holds a lease: a worker exits after an hour without the engine and only the next store or index starts another, so a backlog from before an outage sits until then; it names `nx daemon aspect-worker start` as the remedy. A transport failure to the service prints `Queue depth UNKNOWN` on stderr and exits 0, so it reports neither pass nor fail. If the tuple side cannot be read, the report prints the table side's figures with `tuple queue (aspects) UNKNOWN` on stderr and no combined count, and the exit code follows the table side alone. Any failed count, meaning failed table rows plus tuple dead tasks, above zero exits 1 with a `✗ FAIL: N failed aspect-extraction row(s) in the queue.` marker on stderr, matching the other promoted supplementary checks (nexus-fylxo).

The `--check-index-failures` flag (introduced nexus-nukn3, also part of the default sweep) reports the `nexus.index_failures` all-time row count (see `nx index failures` above) as information, and gates the sweep on the LATEST run that recorded any UNACKNOWLEDGED failure — never the all-time total, and never a failure an operator has durably acknowledged. Deliberately written FAIL-FIRST: this is the exact bead nexus-fylxo names as the trap to avoid, a durable failure queue whose reader never raises reproduces the aspect-queue check's original silent-backlog defect for a second queue. Two rounds of scoping close two separate traps found in review: (1) an unscoped all-time gate turned the FIRST permanent extraction failure in a tenant's history into an unfixable FAIL forever — fixed by gating on the latest run instead, with a failure older than 30 days no longer gating at all (self-heals over time with no operator action); (2) staleness alone did not self-heal a corpus re-indexed on a cadence SHORTER than that window, since every run mints a fresh run id for the identical recurring failure — fixed by `nx index failures --acknowledge`, a durable adjudication the gate excludes regardless of how many times it recurs under a new run id. `nx index failures --clear` remains the immediate one-time remedy for a failure an operator has already handled and does not want to wait out the staleness window for. A transport failure reports UNKNOWN and exits 0; a fresh (within 30 days), unacknowledged latest-run failure exits 1 with a `✗ FAIL:` marker naming that run's count.

```
nx doctor --probe-edge                              # Prove Idempotency-Key reaches the engine through the edge (nexus-t0ms7)
nx doctor --probe-edge --expect-host <host>         # Same, and refuse any other endpoint host
```

The `--probe-edge` flag (nexus-t0ms7, RDR-222) checks the one hop failure that nothing else shows: the client resends a keyed sweep after an unknown outcome, which is safe only if the engine saw `Idempotency-Key`, and a gateway, CDN or proxy that drops the header (RDR-007 A5 did, conexus-c4i2) turns that resend into a second unkeyed run. It sends ONE keyed bounded expire-quarantine page that cannot do anything: it names a dedicated sibling, `quarantine-nx-doctor-edge-probe`, that nothing ever fills, with `row_limit` 1, `force` false, cutoff `2000-01-01` and a registered collection of the tenant as origin, so no real drain contends with it and no row can qualify. It then reads `GET /v1/requests/<key>` whatever the response header said, and requires a 200 with `expired` 0, the ledger answering `state: committed`, and the `Idempotency-Key` response header echoing the key.

A failure prints `[✗] Edge idempotency probe (host <host>): FAIL: ...` and a `hop:` line naming where the key most likely stopped: the network, the edge, an engine without the keyed form, the request path (the ledger has no row and no echo: the engine never saw the key), the response path (the ledger committed under the key but the response header was stripped on the way back: the key reached the engine), a status route not served through the path, or a ledger with no committed row. Only the two key-loss hops point at the RDR-007 A5 origin request policy. Every row names the endpoint host it probed. A loopback or local-lease endpoint has no edge to lose the key, so it is `NOT PROBED: not a managed edge`; `--expect-host <host>` pins the host a scheduled step means to test (a different resolved host is `NOT PROBED`), and naming a loopback host there lets the probe run against a local engine. A tenant with no registered collection to name as the origin is `NOT PROBED` too: a pass over nothing is not a pass.

The same POST also checks `X-Correlation-ID` (RDR-167 Phase 2). The probe sends a known id P for that request (32 hex characters, never the engine's `nxe-` prefix) and prints a second row, `[✓]` or `[✗] Edge correlation probe: correlation: <outcome> (sent X-Correlation-ID P, echo ...)`, naming one of four outcomes from the id the engine echoes: `pass-through` (the echo is P), `inbound strip` (the echo starts with `nxe-`: the engine received no valid header and generated its own), `overwrite` (any other echo: something on the path replaced the id) or `response strip` (no echo: a hop removed the response header, or the engine predates RDR-167 Phase 1 and echoes nothing; compare the engine's version with the release that carries Phase 1 before reading it as a strip). An echo is read from any answer, since only the engine sets the header; a missing echo is a response strip only on the engine's parsed 200. An error answer with no echo gives no row, because it may come from the edge, a sidecar or a gateway that never reached the engine (a WAF refusal, a 502/504 from CloudFront, the ALB or nginx), and the row is also absent when no HTTP response came back or a 200 body did not parse. It never changes the exit code: a lost correlation id breaks log joining across tiers, not the resend guarantee the exit code reports, and there is no flag that makes it fail the run.

Exit codes:
- `0` — passed.
- `1` — failed, or could not probe (not a managed edge, wrong `--expect-host`, no collection, no endpoint).
- `2` — inconclusive, printed `[?] ... NOT PROBED`: the credentials cannot send the write (HTTP 401 or 403 with no edge-refusal header) or the engine's sweep gate was busy (503 `sweep_gate_busy`). Neither says anything about the edge; fix the credential or run it again.

It is opt-in on purpose and is never part of the default sweep or `--json`: it sends a mutating request, and `nx doctor` is a command users run unasked. It writes one request-ledger row per run, which the engine keeps 7 days (`NX_REQUEST_LEDGER_RETENTION_DAYS`), and deletes nothing. It takes one mode per invocation like the `--check-*` flags. It goes through the client's own transport, so a process run from a dev checkout is still stopped by the production-write guard unless `NX_ALLOW_PROD_WRITE` carries a reason. No workflow runs it: scheduling it needs production credentials, so the command is the step and the schedule is the operator's call.

### Doctor rows

The rows below are written up at length because their remedies are not obvious from the row text.

**PostgreSQL major upgrade.** On local Linux, macOS and Windows x64 installations, `nx doctor` offers a preview with `nx daemon service pg-upgrade` while PostgreSQL 17 is in use. It reports interrupted migrations and tells you how to resume or roll back. After migration, it reports the retained 17 copy and explains how to finalize once you have a verified PostgreSQL 19 backup.

**Ownerless writes (nexus-20onx).** `nx doctor`'s "Ownerless writes" row reads the
engine's `GET /v1/status` counters `ownerless_writes_refused_total` and
`ownerless_writes_would_refuse_total` (RDR-223 Phase 3 Step 2). It warns when either
is above zero: some machine that writes to this engine runs a client older than the
RDR-223 Phase 2 release, a process upgraded on disk still runs the code it started
with, or a caller that is not the nexus client (`curl`, a script) writes that way and
never sends the version header. The remedy is to upgrade conexus and then restart every long-lived `nx-mcp`
server (one per Claude Code session) and hook-spawned `nx`; `nx daemon restart-stale`
lists what predates the install. The counters are since the engine booted. The row is
green and says "not applicable" when the engine cannot be reached or predates the
refusal. `/v1/status` sits under the auth-gated `/v1` prefix: the probe sends the static
`service_token` when one resolves and otherwise mints the per-request data token, the same
bearer the stores send, so a cloud box with no static token reads the row (through 7.69.0 it
sent no bearer there and the row read "could not be read" on every cloud install). The row
warns from since-boot totals and cannot clear after the cause is
fixed until the engine restarts. The order of operations for the cloud engine is
[`docs/operations/ownerless-write-cutover.md`](operations/ownerless-write-cutover.md).

**Plugin setup (nexus-sv2wx.19, RDR-228).** `nx doctor`'s "Plugin setup" row reads what the conexus plugin's
`setup` tool leaves in `setup/` under the Nexus config directory: `status.json`, the lock's heartbeat and
`status.error` (a run that could not write its own status). It names `setup/setup.log`. Outcomes: no setup has
run (no status file and no live lock) is green and says "not applicable", which is what a new box reads; a run in
progress (a fresh heartbeat) is green and names its mode and stage, because the setup process runs `nx doctor` as
its own verify step while it holds the lock; a last run that failed (`failed`, or `doctor-failed` with the failing
rows it recorded) warns with the failure line and the log path; a run whose status says `running` but whose
heartbeat is older than 60 seconds, or whose lock is gone, warns that it was interrupted and that calling `setup`
again with the same mode resumes it; a finished run, and a host where setup was `unsupported`, are green. A
`status.json` that cannot be read warns, unless a run is live. A setup directory with a stale lock or a log with
text in it and no `status.json` also warns (a run started and recorded nothing); a fresh lock reads as a run in
progress. The three warnings about the last run (failed, verify failed, interrupted) are reported as information when no other row in the same `nx doctor` run is a
failure or a warning, because nothing but another `setup` call clears them. The row reads the directory the setup
script writes: `NEXUS_CONFIG_DIR`, then `NX_CONFIG_DIR`, then `~/.config/nexus`. The row never fails the run (a warning at most).
The plugin script and the CLI ship separately, so `tests/fixtures/setup_status_format.json` pins the format and
both `tests/hooks/test_nx_setup.py` and `tests/test_doctor_setup_row.py` read it.

**Engine reaper (nexus-wbfpw.56).** `nx doctor`'s "Engine reaper" row reads the `reaper`
object of `GET /v1/status`: `last_completed_pass_at`, the time the engine's chunk reaper
last finished a pass, and `interval_seconds`. It warns when the last pass is older than three
intervals plus the pass's own wall-clock budget (`wall_clock_budget_seconds`) plus two minutes, and when an engine more than that old has made none. A pass that
died does not move the time, and a pass with nothing to move writes no `gc_audit` row, so this
is the one durable sign that the reaper is alive (a cloud operator has no engine log). The row
is green and says "not applicable" when the engine cannot be reached (a box with no engine),
predates the field, or runs with the reaper off (`NX_REAPER_ENABLED=false`). A pass completes whatever its
tenants did, so the object also carries `last_pass` (`tenants_visited`, `tenants_errored`, `tenants_refused`,
`tenants_empty` for the last completed pass, null before the first): when a recent pass visited tenants that hold chunks
(`tenants_visited - tenants_empty`; the default tenant is always visited and empty in cloud) and every one of them was
refused (the RDR-192 backfill rung not run: `nx upgrade`) or errored (read the engine log for
`reaper_tenant_failed`), the row warns "alive but doing nothing". The counts are per tenant: one collection that threw marks its tenant
errored, so the warning means no tenant finished a clean pass, not that no chunk was examined. A reaper
that refuses every collection (legacy chunks, `CENSUS_SCOPE_MISMATCH`, a statement bound) but not the tenant
still reads green here; the per-collection refusals are in `gc_audit` (`reaper_refused`). An engine that sends no `last_pass` is
judged on the time alone.

**Per-collection indexes (nexus-43ulx.24, RDR-227).** `nx doctor`'s "Per-collection indexes" row reads the
`per_collection_indexes` object of the same `GET /v1/status` body: the read half's `valid`, `invalid`, `unparsed` and
`reindex_leftover` counts and, under `this_engine`, `builder_state` (`ok`, `standby`, `off`, `auth_failed`, `no_privilege`), `failing` and
`last_ddl_pass_at`. It fails (hard) on `auth_failed` (restart the engine after a `nexus_admin` rotation) and on
`no_privilege` (the engine's admin role cannot create indexes on the leaves), checked before the counts so a dead builder
cannot read green; it warns when `invalid` or `failing` is above zero, when a DDL pass has been in flight for more than an
hour (`pass_started_at`; there is no pass deadline), and when `builder_state` is `ok` with no completed pass
(`last_ddl_pass_at`, or the engine's `process_start_time` before its first) for three sweep periods plus 15 minutes (the
engine's `sweep_seconds`, 600 when absent); it passes on `ok` and `standby` (a peer holds the builder lock; a standby
with a fresh read passes `invalid` above zero with a note, since the invalid index may be the peer's build in flight), and
on `off` with the note "builds disabled by `NX_SEARCH_PCI=0`". `unparsed` is shown, never a warning.
`valid_id` and `invalid_id` (RDR-229 P3.4, additive, engine-service 0.1.202) count the id-predicate indexes, which serve once gate 3 has latched and the name indexes retire, when `valid` alone reads 0; the row shows them ("3 valid + 2 by id") and `invalid_id` warns like `invalid`, with the same build-in-flight and standby notes. An older engine omits them and they read 0.
`reindex_leftover` (nexus-rn1yd) counts the invalid `pci_<hash>_ccnew`/`_ccold` indexes a failed `REINDEX CONCURRENTLY`
left behind, apart from `unparsed` (an index is counted once). The row shows it ("2 reindex leftover") and warns only
when `builder_state` is `off`, because then nothing drops it (set `NX_SEARCH_PCI=1`, or `DROP INDEX CONCURRENTLY` it by
hand); `auth_failed` and `no_privilege` already fail and carry the count, on `ok` the next pass drops it and on `standby`
a peer does.
The row is green and says "not applicable" when the engine cannot be reached or its status does not include the object (an
older engine, or one still starting). An object the row
cannot read, or a `builder_state` outside `ok`, `auth_failed`, `no_privilege`, `off` and `standby`, warns and names what
it got. It works in local and managed mode alike, over HTTP only.

**Chunks leaf bloat (nexus-dxsjc, HNSW maintenance policy nexus-4lnn1 R4).** `nx doctor`'s "Chunks leaf bloat" row reads the
`chunks_leaf_bloat` object of the same `GET /v1/status` body. The object carries **aggregates only**, because the route is
unauthenticated (Sam's ruling, 2026-10-19): counts over every leaf of `nexus.chunks` (`leaves_total`, `policy_unset`,
`autovacuum_disabled`, `overdue`, `pinned`, `starved`), `max_overdue_for_seconds`, and the sweep-health fields. It names no leaf. A leaf is
overdue when its dead rows pass `overdue_base_rows` (1000) plus `overdue_scale_factor` (10%) of its rows, so a small leaf at a high dead
fraction, which autovacuum leaves alone, is not overdue. Rows is the larger of the statistics' live plus dead tuples and the planner's row
estimate (`pg_class.reltuples`, the figure autovacuum scales by), so a leaf whose counters a crash or restore zeroed is judged on the estimate. The row warns, stating how many leaves are `pinned` (a vacuum finished and the dead
rows remain) or `starved` (overdue for `overdue_warn_after_seconds` with no vacuum finished), how many lack any of the four autovacuum
settings, and how many have `autovacuum_enabled` off; a `waiting` leaf passes with a note. The warning says the leaf names are in the
engine log: grep it for `event=chunks_leaf_bloat_leaf`, one WARN per leaf with its problem, dead rows and live rows. `nx doctor --verbose`
(nexus-i827c) names them from the engine instead: when the row warns, it reads the operator-only `GET /v1/admin/chunks-leaves` and lists each
leaf that is pinned or starved, lacks one of the four autovacuum settings or has autovacuum off, with its rows, dead rows, last autovacuum,
overdue state and `pci_` index bytes (the first 20, then a count of the rest). The route needs the root token (a tenant or mint token is 403,
no credential 401; the row says so and where to set one, `nx config set service_token <root token>` or `NX_SERVICE_TOKEN`); against an engine
that predates it (404) the row prints one line saying so, never an error. A listing read from a view that has `expired` (the body's flag or the row's own) is headed `STALE` with the time of the last read, and an empty one then says so instead of saying the leaves recovered; failed reads after a good one are named. The default sweep reads no admin route, and `--verbose` is ignored by
the `--check-*` modes. `--verbose` here is the `nx doctor` flag, not the global `-v`/`--verbose` (debug logging). It also warns when the
engine's view has `expired`, and when its reads have failed since it started and none has succeeded (`ever_read`, `consecutive_failures`).
Not applicable when the engine cannot be reached, does not report the object, or reports no leaves with no failed read. It works in local
and managed mode alike, over HTTP only; it is not the local-only tuples-bloat row.

**Data moves (RDR-246, nexus-f3yqd.2.17).** The engine's move worker reports each open or failed data move (a row move registered in `nexus.data_moves`) as a `data-move:<label>` entry of the `boot_work` list in the same `GET /v1/status` body, and `nx doctor` turns the entries into rows. `Data move <label>` is red for a `blocked:` move (the engine retries it by itself) and for a `failed:` one (not retried; the failure text is in `nexus.data_moves.failure` and the engine log). One `blocked:` case is a warning: a move blocked on `pg_background is not installed` (the engine marks the entry `reason_class: missing_prerequisite`) waits for the extension and shows a warning until the engine's retry cap (about four hours), then red. The engine looks for the extension only at boot, so install it and restart the engine (`nx upgrade` does both for a local install whose extracted bundle lacks it; a self-managed PostgreSQL needs pg_background installed, then the engine restarted). It is a warning for a `stalled:` move, a CALL with no chunk done for `NX_DATA_MOVE_STALL_MINUTES` (default 15; a slow chunk looks the same), and a note, never red, for a `paused:` one (the fix line gives the `UPDATE` that resumes it). A move that keeps failing enters the needs-an-operator state (20 consecutive transient failures, or 3 consecutive lock or statement timeouts at `on_complete`) and its row is red, `needs an operator: <label> has failed N times in a row`, naming the step and the bound it missed, the last attempt and the next retry; a retry may end the index builds a chunk-family move holds, and the fix line says so (RDR-246; `/v1/status` `data_moves_need_operator`). A move is also listed when a chunk worker left by an earlier attempt is past the engine's bound: the row says the worker is still running, or that it is gone and the move waits for a chunk to commit, and offers no retry reset; `nx upgrade` fails on the first and keeps waiting on the second. A move that is working, queued or complete has no row of its own. `Data move worker` is red when the engine reports that its move worker is not running (every registered move then waits), and `Data move reporting` is red when the worker runs but nothing reports its moves (a green summary would hide a blocked or failed one). `Data moves` is the summary row, always green: it counts the open or failed moves by state, or says "no data move is open or failed". `Retired data-move library` is a green informational row that appears when an older engine's `dml_utils` install was renamed aside by the library upgrade and the engine never drops it: it lists the `<lib>_retired_<sha>` schemas and the matching `liquibase.<lib>_databasechangelog[lock]_retired_<sha>` tables, and its fix line suggests the `DROP SCHEMA ... CASCADE; DROP TABLE ...` statement to run as `dml_utils_owner`. Nothing reads those schemas, so dropping them is optional. The status carries only the move's label, a class and an SQLSTATE, so each row's hint says where the full text is. Not applicable (green) when the engine cannot be reached or predates `boot_work`. The state table, with what each state means and what to do, is in [engine-service-release](agents/engine-service-release.md#data-moves-a-changeset-changes-schema-a-move-moves-rows-rdr-246).

**RDR-229 rows (collection ids; engine-service 0.1.202, nexus-p2m1x).** RDR-229 gives every collection a stable `collection_id`, and the engine fills it into every table that names a collection with background stamp moves (`rdr229-stamp-<table>`, resumed after a restart; the chunks move is the long one, about 38 hours on a production-size store at its registered pacing (a local engine started by 8.8.0 or later runs the moves without the pause), and needs the `pg_background` extension). The engine reads three gates after boot and reports them in `/v1/status` under `rdr229_completion` (absent until its first read; the rows say "not known" then, never "ok"). Gate 1: the stamp moves and the id-twin foreign-key moves are done and their CHECKs exist. Gate 2: gate 1, the chunk and centroid index swaps, the child-table validations and the quarantine origin backfill. Gate 3: gate 2 and a valid id index for every required collection; it latches (`nexus.rdr229_gate_latch`), after which the engine's readers select by id and a rename is a one-row update. None of these rows is red, because each waiting state clears by itself or by a step the row names:

- "RDR-229 completion" says `N of 3 gates hold` with the engine's summary. Beside it: a warning for a listed CHECK that is missing (`checks_missing`; the `superseded_by` one is held back on purpose while a registry tombstone has a blank `model_version`, and clears itself), and one "RDR-229 VALIDATE <table>" warning per table whose stamp is done but whose CHECK is still NOT VALID (`validate_waits`). With orphan rows (a name no registry row of this tenant carries; such a row is write-frozen, any UPDATE fails SQLSTATE 23514) the fix is to register each missing collection or delete the orphan rows, then run `SELECT nexus.rdr229_restamp('<table>')` as `nexus_admin`; with none, that restamp step alone finishes it. The counts are this tenant's own, from `GET /v1/catalog/rdr229_completion_counts`; an unread count says so and is never shown as zero.
- "RDR-229 collection rename" appears only from the gate 3 latch, while a rename is refused (409 `rename_refused`); before the latch every rename is refused with `missing` `gate3_latch` (there is no name-path rename; the boot floor already answers 503 on these routes until the latch) and the row does not show. It names what the rename waits for, from `rename_missing`, normally `name_key_drop_move` alone: `name_key_drop_move` (the `rdr229-name-key-drop` move, registered once gate 3 has latched; the refusal lasts as long as the move, about 10 s on an empty store and longer behind an index build, and the rename is run again then; a move waiting behind a build is normal and `nx doctor` notes it, warning only past six hours, while a stalled move gives the same refusal, so a refusal that outlasts several minutes with no build running is worth reporting), `restart` (a listed changeset failed to apply on its own: restart the engine once; the engine also lists `rdr229-restart` in `boot_work` once every stamp move is complete (gate 1), until the changesets have applied, nothing is lost, and a client before 8.5.6 counts it as work in `nx upgrade`'s idle check and defers the swap, which is the restart that clears it), `p35b_list_missing` (the build lacks its changeset list; a restart cannot fix it), `readiness_unreadable` (the next sample answers) or `p35c_readers_absent` (this engine's id readers are not present). Renames are refused with nothing written until it is gone.
- "RDR-229 boot floor" appears while the engine's `/v1/status` `boot_floor` says it is serving migration-only (collection routes answer 503 `boot_floor`). Information while it waits for its own migration steps, which a fresh install finishes in seconds, also without `pg_background` (the engine finishes the moves its floor waits on over an empty table itself). A warning when `missing` carries `pg_background`: a table the engine's moves drive is not empty (a row was read, or, where the engine's role sees no row, the table's storage has blocks), the install's PostgreSQL bundle lacks the extension, and no wait lifts it; run `nx upgrade`, which replaces the bundle. A store whose rows were all deleted counts as not empty until the database vacuums its tables, and the fix line says so. `data_move_libraries` is the same warning for any other install failure (the "RDR-246 data moves" row shows why; if the install failed on a lock timeout, restart the engine; on a one-role install, give the engine a separate admin role: `NX_DB_ADMIN_URL`, `NX_DB_ADMIN_USER` and `NX_DB_ADMIN_PASS`, all three). The CLI and the clients stop waiting at the first answer in that case and print the same advice.
- "RDR-229 dangling tombstones" and "RDR-229 self-id tombstones" count this tenant's registry tombstones whose `superseded_by` names no row (dangling) and those the stamp resolved to their own id (retired, no successor), by content type, with the read-only query that lists them by name, to run as `nexus_admin`. Informational.
- "RDR-229 id-predicate index" appears while a per-collection id index is INVALID (a build or `REINDEX` running, or killed; the engine's reconciler drops it and builds it again). A warning once gate 3 has latched, since searches of that collection then have no index; an information row before. "RDR-229 gate 3 latch posture" notes that gate 3 latched while `NX_SEARCH_PCI` was off.
- "Collection ids" counts this tenant's rows that name a collection and have no id yet, per table whose CHECK is still NOT VALID. It warns while any are left (unstamped rows clear when the stamp move runs; orphans point at the VALIDATE rows) and fails only for a registry row with no `collection_id`, naming the labels. The four history tables (`relevance_log`, `search_telemetry`, `hook_failures`, `gc_audit`) keep NULL on old rows by design and are named, not counted. "Collection label clash" fails, naming both ids, when two live registry rows share a label (the primary key keeps it at zero until P4.1). "Live-label index" warns while the engine's unique index on live labels (`catalog-053`, `live_label_index_present` in `/v1/status`) is not built: harmless until P4.1, and a lock timeout the next boot retries or a migration role that no longer owns the registry table are the usual causes. "Collection tuples" warns, naming the tuple and collections, when two live registry rows share `(content_type, owner_id, embedding_model, model_version)`, which holds back the unique tuple index; "Collection tuple index" is an information row when that index is absent with no duplicate and no open or failed re-own move to explain it and the engine's process started no more than a minute after the re-own move completed, or the engine is older than 8.7.1 and sends no completion time: the engine builds the index at its next start, so a fresh install or an upgrade shows this until its first restart. It is a warning that points at the engine boot log (changeset `collections-001-2`) when the engine started more than a minute after the re-own move completed and the index is still absent. The row's duplicate check reads this tenant's registry; the index's own precondition counts every tenant's.

The rollback runbook for the P3.1 expand is [rdr-229-p31-rollback.md](runbooks/rdr-229-p31-rollback.md).

**Storage (nexus-6np86).** `nx doctor` shows three rows read from the engine's operator-only `GET /v1/admin/storage`, so disk headroom needs no external dashboard: "Storage: databases" (the size of every database the engine's role may connect to, the current one, and the largest relation with its index share), "Storage: WAL" (the size of the WAL directory) and "Storage: free space" (usable bytes of the filesystem holding the database's data directory, exact). In local mode the rows are read on every `nx doctor`, because the CLI's token is the install's operator token; in cloud mode they are read only under `nx doctor --verbose` (as the "Chunks leaf bloat" row reads its admin route), and without the flag there is no Storage row and no request. Only the free-space row warns, and the floor is computed from the same body: it warns when usable space is under 2 x (the largest index of any listed relation + the WAL directory's bytes), and never under 1 GiB. The floor is an estimate from current sizes, not a measured peak: the largest index (a rebuild builds the new one beside it) plus the WAL directory as it stands, idle, so it is a lower bound when a changeset builds many indexes at once or writes more WAL than the directory holds now. That is Sam's 2x ruling for the index-rebuild peak (RDR-229 P3.4 peaked at about 2.8 GB of index plus 1.5 GB of WAL, so a floor of about 9 GB). With the WAL size not available the floor is 2 x the index bytes alone, and with relation sizes not available it is 2 x the WAL bytes, and the row says which; with neither it is the 1 GiB minimum. For example, 3.0 GiB of indexes and 1.4 GiB of WAL make a floor of 8.8 GiB: 5 GiB usable warns, 10 GiB does not. Usable space above the filesystem's total is impossible and warns. When `pg_wal` is a symlink to another volume the engine reports that volume too, held to 2 x the WAL bytes, and the data volume to 2 x the index bytes. When the engine cannot look at `pg_wal` (it is missing, is not a directory, or the engine's user may not search the data directory, as in the cloud where it is private to the postgres user) the free-space row ends "WAL volume not available: <reason>", never a warning; the data volume's own figure stands. A figure the engine cannot give is "not available: <reason>" and never a warning: WAL needs the engine's database role to be a member of `pg_monitor` (grants-004), and free space needs `NX_PG_DATA_DIR` set in the engine's environment to a data directory the engine process can see ([configuration](configuration.md): an engine in a container needs the directory bind-mounted, read-only is enough); on an engine that is not told it, free space reads "not available". There is no estimate and no cloud API. The route needs the root service token: an engine that predates the route (404), or a credential the engine does not accept (401), makes the three rows one "Storage" row that says so, "not available on this engine" or "not available with this credential", and never an error; a credential the engine accepts and this route refuses (403, a tenant's token) gets no Storage row in the default sweep, and under `nx doctor --verbose` one row saying the storage view needs the operator (root) token. The console's Health panel shows the same rows on a Storage card, read from the sweep it already runs (so in cloud mode the card is empty and says where the figures are); a row with no figure shows a neutral dash, not a check. The route's full body, including the 20 largest relations with table, index and total bytes, is in the wire-contract ledger entry and `StorageHandler`'s javadoc.

**Recall canary (nexus-4lnn1.1.10, RDR-230 Technical Design 7).** `nx doctor`'s "Recall canary" row reads `per_collection_indexes.this_engine.maintenance.canary` from the same `GET /v1/status` body: the counts of this engine's per-collection (`pci_`) indexes whose recall canary reads green, red or unmeasured, and when the canary last ran. The route is unauthenticated, so it carries counts only. The row warns when any index reads red and points to the operator-only `GET /v1/admin/chunks-leaves`, whose `canary_indexes` entry names each red index with its `min_recall`, `trigger` and `red_after_reindex`; the engine log's `event=pci_canary` lines name them too. A red index that a remedy ran on and could not lift is held (nexus-enew7): the engine counts it in `canary.held`, a subset of `red` (an index that is not red now, or whose hold records no remedy, is not counted), and the row says "held" in its own words instead of the plain red wording and counts any other red indexes apart; the 0.99 red line is unchanged. The status carries the count only, so for a held index the row makes one best-effort read of `canary_indexes` (5 second timeout, the CLI's token) and shows, per held index, when it was held, the remedy that ran, the canary's mean recall at the hold (for a hold written before the engine recorded it, the current mean recall) and the reason; when the read fails, for want of the operator (root) token or otherwise, the row says why and names the route. This row calls that route only when `canary.held` counts a held index; the plain red row and the other counts never do (`nx doctor --verbose`'s Chunks leaf bloat row calls it on its own). With no red it shows the counts. The counts are this engine's own history: a standby keeps the counts from when it held the builder lock, and the row says so. An engine without the `maintenance` or `canary` key reads not applicable, and a value the row cannot read says "could not read" rather than passing.

**Reranker (nexus-yuh4a, RDR-210 P3.1).** `nx doctor`'s "Reranker" row reads `reranker_available` from the same `GET /v1/status`
body. `reranker` names the reranker the profile chose even when the cross-encoder's model files are absent, so the name does not say
whether search is reranked; `reranker_available` is the engine's answer on whether the reranker's model files are present, read live
from the files on every response. Files a load already failed on read false until either is replaced (nexus-vk1l1); files never
tried, and the Voyage reranker, read true, so true is not a promise that a rerank would succeed. The row warns when it is false, naming the reranker, and says to run
`nx init`; the value is a bare boolean and carries no path. A value that is not a boolean warns. Not
applicable (green) when the engine cannot be reached or an older engine does not report the key, which is "cannot tell", never "available".
It works in local and managed mode alike, over HTTP only.

**Embedding family (nexus-wypwq, RDR-210 Phase 3 Step 1).** `nx doctor`'s "Embedding family" row reads `GET /version`. An engine told a profile it cannot serve boots degraded, not refused: it seeds the profile, serves the family it can, and answers 422 for the other family's collections. The row takes the engine's own `embedding_profile` (an engine that does not report one is read against this client's `local_embed_profile()`, in local mode only, and not at all when it reports `embedding_mode` `voyage`) and warns when `embedding_models` has no model of that family: a `voyage` profile with no key (persist one with `nx config set voyage_api_key --stdin`, then restart the service) or a `bge` profile with no bge model files (`nx init`, then restart). Not applicable (green) when the engine cannot be reached, an older engine does not report `embedding_models`, or the profile cannot be determined, which is "cannot tell", never "served". A value that is not a list of strings warns. It works in local and managed mode alike, over HTTP only.

**Prose collections at the index threshold (nexus-qqoak, RDR-227).** `nx doctor`'s "Prose collections at the index
threshold" row warns when a live collection whose catalog content type is `docs`, `rdr` or `knowledge` holds more than
`NX_SEARCH_EXACT_MAX_ROWS` rows (default 20,000). At or below that count the router runs the collection exact; above it
the collection is routed to its own HNSW index once one is built (`NX_SEARCH_PCI_BUILD_MIN_ROWS`, `NX_SEARCH_PCI`; see
docs/configuration.md). The threshold is read from `nx doctor`'s own shell. It is an engine setting, so a managed or
service engine run with another value is invisible to the row, which then uses the default.

What the warning claims depends on each named collection's embedding model, shown on its entry. On `voyage-context-3`
the index measured 0.9833 minimum tail recall (mean 0.9992, no top-1 miss) at 10,308 rows (`docs__1-2`) and 14,300
(`rdr__1-79`), under the 0.99 target, and was not measured above 20,000 rows. On any other model the row says "recall on
<model> is unmeasured". `knowledge` collections are included by analogy: they share `voyage-context-3` with `docs` and
`rdr`, but no `knowledge` collection was measured, and the warning says so. A `code` collection does not warn at any
size: it measured recall 1.0 above the threshold, on `voyage-code-3` only. A prose collection exactly at the threshold
is exact and does not warn. A collection whose `lifecycle_state` is `quarantine`, `dormant` or `disputed`, and a rename
tombstone, are ignored.

The only remedy the warning gives is to measure: for k of 40, 60, 80, 100 and 120, compare the collection's index top-k
with an exact top-k, on query vectors written for the collection's own topics, and expect 0.99 or better at every k
(RDR-227 Gap 1). `scripts/prose_index_recall_check.py` runs it from a nexus source checkout (nexus-a6mys): `uv run python scripts/prose_index_recall_check.py <collection> --queries-file <file>` (or `--sample N --seed S`; `--dry-run` prints the plan and request count first). It is read only. The index arm is the collection's ordinary single-collection search at each k; the exact arm is the same search with the collection's chunk hashes sent as `chash_allow` in slices of 3000, merged by distance. It prints recall per k and the minimum and exits 1 under 0.99, 2 when it cannot run (an engine without `chash_allow`, an empty or incompletely listed collection, fewer than 10 queries, or an engine or network error), 3 when the collection is at or below the threshold (the router runs it exact, so the answer would be 1.0 whatever the index does; `--threshold` takes the engine's `NX_SEARCH_EXACT_MAX_ROWS`, which a client cannot read). Each search embeds its query on the engine, so a run is 5 + ceil(rows/3000) Voyage-embedded searches per query; tell the engine's operator before a run against a shared engine. A client cannot see which route a search took, so a run before the collection's index is built measures the `ef_search` 1000 walk. Raising `NX_SEARCH_EXACT_MAX_ROWS` keeps a collection exact and
is the engine's remedy when the measurement fails, but it is engine-wide, bounded (docs/configuration.md names 30000
for this; each exact arm reads every row of its collection, and the 27,893- and 29,355-row code collections
went from 25-50 ms index arms to 0.6-0.9 s exact arms), and `nx doctor` cannot see the value the engine runs with, so the
warning stays on after you raise it. A collection with no catalog content type is not classified; the row counts them in
its detail, and is "not applicable" if none is classified. The `GET /v1/status` object carries counts only, so the row
reads the collection listing, which `nx doctor` fetches once per run and shares with its "T3 collections" row. The row
is green and says "not applicable" when the listing is empty or cannot be read, as on a box with no engine.

**Chunk tenant isolation (nexus-wbfpw.48).** `nx doctor`'s "Chunk tenant isolation" row reads
`chunks_tenant_isolation_intact` from `GET /v1/status`: true when no permissive row-level-security
policy on `nexus.chunks` other than `tenant_isolation` applies to the role the engine serves
tenant traffic as, and row-level security on the table is still enabled, forced and carrying
`tenant_isolation`. Since RDR-225 the table is partitioned by embedding model and then by tenant,
and PostgreSQL inherits neither the row-security flags nor the policies down that tree, so the field
also reads the tree: every model partition and tenant leaf of `nexus.chunks` and of
`nexus.taxonomy_centroids` must have row security enabled and forced and the parent's permissive
policies (RESTRICTIVE policies only narrow and are not compared). `false` is a hard failure: either that
role can read or write every tenant's
chunks (usually the owner policy `chunks_gate_probe_owner_read` from engine changeset vectors-029 reaching the
service role through the migrating role being the service role, or through a role membership
with INHERIT), or a table of the tree lost its row-level security, or a partition or leaf does not
mirror its parent. A restarted engine refuses to boot in every one of those cases and logs
`chunks_isolation_check_failed` naming the policy and the role, or
`chunks_isolation_structure_gaps` listing the relations; the field is a boolean because the
route is unauthenticated. The field is refreshed in the background, never on the status request,
so a saturated connection pool cannot stall `/v1/status`. The row is green and says "not applicable" when the engine cannot be
reached, predates the field, or could not run the probe. The remedy is to run the engine's
migrations as a role the service role does not inherit (`NX_DB_ADMIN_URL`, `NX_DB_ADMIN_USER`,
`NX_DB_ADMIN_PASS`) and, as the table owner, `DROP POLICY chunks_gate_probe_owner_read ON
nexus.chunks` or revoke the inheriting membership. For a partition or leaf that does not mirror its
parent, as the table owner run `SELECT nexus.partition_sync_access('nexus.chunks'::regclass)` and the
same for `nexus.taxonomy_centroids` (put right any wrong policy on the parent first: the function copies
from it).

**Partition rows (RDR-225, nexus-3wh8d.16).** Three `nx doctor` rows cover the per-model, per-tenant layout of
`nexus.chunks` and `nexus.taxonomy_centroids`. They read the engine's PostgreSQL through the same local admin
`psql` path as "RLS policies", so they need no engine route. A managed deployment has no `pg_credentials` on the
client, so on one all three rows render as not applicable (`[ ]`, JSON status `skipped`, no warning) with a line
saying the check was not run from this client; they never show a checkmark for a check nobody performed.

- "RLS policies" also walks both partition trees and is fatal on any model partition or leaf whose
  row security is off or not forced, or whose permissive policies are not the parent's.
- "Tenant partitions": every tenant that has a token must have a leaf under each model partition of both tables. A
  tenant without one cannot write (a 500 naming the tenant). The row prints the recovery as the table owner,
  `SELECT nexus.create_tenant_partitions('nexus.chunks'::regclass, '<tenant>'), nexus.create_tenant_partitions('nexus.taxonomy_centroids'::regclass, '<tenant>')`.
  A tenant removed on purpose with `nexus.drop_tenant_partitions` keeps its tokens until you delete them (the
  runbook's last step), and reads as a finding until you do.
- "Model partitions": every row of `nexus.embedding_models` must have a partition under both tables. The engine
  changeset that registers a model creates them, so a finding means that changeset has not run
  (`nx init`).
- "Partition leaves": the leaf count, informational. Each new tenant adds one leaf per model partition of each
  table and a `mint`-scoped credential can create tenants, so `mint` is an operator credential.

The new rows read "not applicable" (green, never a warning) where there is nothing to compare: no
`pg_credentials` on a local box (a virgin box), tables that are not partitioned (an engine that predates
RDR-225), no token tenant, or no registered model. A finding is evaluated first. On a managed deployment the
rows show the same `[ ]` line as `Storage service health`, `Schema migrations`, `RLS policies`,
`tuples.dead_tuple_ratio` and `tuples.sweep_freshness`: the check was not run from this client, it is in
neither the warning count nor the verdict, and the operator's read-only query is in
`docs/runbooks/rdr-225-cloud-deploy.md`.

A green managed doctor carries no evidence on these eight rows. What stands behind them is the engine's boot checks, the
live "Chunk tenant isolation" row, and the operator-side read-only query in that runbook. Three of the eight have no
server-side check at all: `tuples.dead_tuple_ratio`, `tuples.sweep_freshness` and "Partition leaves". The human
output ends with a line giving how many rows were not checked on this deployment.

A managed client that has `mint_token` configured presents the minted data token on every route, and the retire-keys sweep route refuses it, so the `Upgrade ladder` row lists `retire-keys-sweep` as not applicable (no warning, not counted as checked; `[ ]` when it is the only rung), and the version-change callout says the same: its sweep is the operator verb `nx t3 retire-keys`, which needs the root token and runs from a host without `mint_token`. The test is `mint_token` configured and nothing more: a managed client with a tenant or root credential, a static data-scope token without `mint_token`, or a local install keeps "not checked" with the warning. Every other rung in the row is unchanged.

After the ownerless-write release, restart every long-lived `nx-mcp` server and hook-spawned `nx`; the steps are under [`nx upgrade`](#nx-upgrade).

---

## nx answer-plan

Answer-plan library maintenance commands (RDR-092 Phase 0d): the library holds the retrieval plans `nx_answer` matches, never implementation plans (those go in beads).

`nx plan` is the old name of this group. It still works, prints a deprecation notice on stderr that names `nx answer-plan`, and is removed one client release after this one.

```
nx answer-plan list                     # Tabulate plans in the library
nx answer-plan show ID_OR_NAME          # Full record for one plan
nx answer-plan delete PLAN_ID           # Delete a plan row (prompts unless -y)
nx answer-plan disable PLAN_ID          # Soft-disable a plan without deleting it
nx answer-plan enable PLAN_ID           # Re-enable a previously disabled plan
nx answer-plan set-scope PLAN_ID TAGS   # Override a plan's scope_tags
nx answer-plan reseed [--force] [--insert-only]  # Re-run the builtin seed loader
nx answer-plan hygiene [--apply]        # Flag/disable bead-dumps, embedded step refs, operator steps missing a claim/evidence/check_instruction, null-verb, always-failing plans
```

Service mode is the only mode: all verbs (`list` / `show` / `delete` /
`disable` / `enable` / `set-scope` / `reseed` / `hygiene`) route to the live
engine-served plan library over HTTP. The `NX_STORAGE_BACKEND=sqlite` escape
hatch is retired (RDR-158 P3 — setting it is a hard error), and the `repair`
group that used to require it was deleted along with the local SQLite plan
library (RDR-158 P4, nexus-i711w sub-stage A3); see below. `reseed`
reconciles by default (nexus-f1mbo) — see below.

### nx answer-plan hygiene

```
nx answer-plan hygiene            # report-only scan
nx answer-plan hygiene --apply    # disable the flagged plans (reversible)
```

Scans the plan library for five pollution classes and, with `--apply`,
DISABLES them (never deletes; reverse with `nx answer-plan enable ID`):

- plans whose `plan_json` is not an executable retrieval DAG (unparseable
  JSON, no/empty `steps`, steps without a `tool`) — the bead-dump class that
  can match a question and then crash the plan runner;
- plans with a `$stepN.<field>` reference inside other text or an object in a
  step arg, which the runner never substitutes and refuses before dispatch
  (the plan matcher already skips them and logs the exclusion);
- operator steps missing a claim, evidence or check_instruction;
- null-verb rows (legacy pollution predating the save-time verb requirement;
  unmatchable by verb-filtered `nx_answer`);
- always-failing plans (zero recorded successes, 3+ failures) — the matcher
  already skips these live; hygiene retires them durably.

Unlike the retired `nx answer-plan repair` group (see below), this verb works in
service mode: it routes through the storage facade and cleans the live
engine-served library on migrated installs. Partial apply failures are
reported per plan; a scan that hits the 10,000-row limit says so rather than
silently truncating.

### nx answer-plan list

```
nx answer-plan list [--scope S] [--origin builtin|grown|user] [--name SUBSTR] [-n N | --limit N] [--json] [--include-disabled]
```

Tabulates plans: id, origin, verb, scope, use count, last used, name. Origin is
read from the row's tag tokens and its answer-kind declaration (nexus-7bwe):
`grown` for the `grown` tag, a grown declaration, or the legacy shape (project
`personal`, no tags); `builtin` for the `builtin-template` tag; `user` otherwise. `--include-disabled` also shows soft-disabled rows,
marked `[D]`. `--json` emits the same fields as a JSON array. Default limit 50.
See § `nx answer-plan show` below for what `use count` actually counts.

### nx answer-plan show

```
nx answer-plan show ID_OR_NAME [--json]
```

Prints a plan's full record: metadata, run metrics (use / match / success /
failure counts), dimensions, and the pretty-printed `plan_json`. The argument
is a numeric id or a name substring (first match wins). `--json` dumps the raw
row.

**`use_count` counts recorded runs, not plan matches (RDR-203).** Before RDR-203,
`use_count` incremented at the plan-match site, before the run executed, so it
counted attempts rather than completions: a plan that began often and finished
rarely could pad `use_count` past `plans/promote.py`'s `use_count >= 3`
promotion gate on abandoned attempts, with nothing to reconcile that against
`success_count + failure_count`. Under RDR-203's composite run record,
`use_count` increments at the same terminating write that records
`success_count`/`failure_count`, so `use_count == success_count + failure_count`
is an invariant per plan, checkable rather than merely observed. It holds on
every path, not only the composite one: the two arms that record a run without
going through the composite response (a planner-failure before any plan runs,
and the RDR-200 continuation handoff) each issue their own deferred use-count
bump paired with their own terminal write, so no path records an outcome
without having counted its use. One consequence: `last_used` now moves at the
end of a run rather than the start, later by the run's duration (up to about
80 seconds at p50 — nothing reads it at finer resolution than that). It moves
only while the plan is inside its TTL: a run on an expired plan counts but
leaves `last_used` alone, so the plan stays expired (nexus-i1eb4).

### nx answer-plan delete

```
nx answer-plan delete PLAN_ID [-y]
```

Deletes the plan row. The numeric id is required (not a name) because deletion
is destructive and a name-substring lookup is fuzzy; find the id with
`nx answer-plan list` or `nx answer-plan show <name>` first. Prompts for confirmation unless
`-y`/`--yes`.

### nx answer-plan disable / enable

```
nx answer-plan disable PLAN_ID [--reason TEXT]    # Soft-disable a plan without deleting it
nx answer-plan enable PLAN_ID                     # Re-enable a previously disabled plan
```

Introduced 4.18.0 (`nexus-mrzp`). `disable` sets `disabled_at` on the plan row so both matcher lanes (T1 cosine via `list_active_plans`, T2 Postgres full-text via `search_plans`) skip it, without losing its row id, telemetry counters, or T1 cache embedding. `--reason` appends a `disable-reason:<text>` tag as a historical record (preserved even after re-enable). `enable` clears `disabled_at`. Useful for triaging a plan whose match-text is misrouting traffic without committing to a delete + re-seed cycle.

### nx answer-plan set-scope

```
nx answer-plan set-scope PLAN_ID TAGS
nx answer-plan set-scope PLAN_ID --from-project
```

Explicit admin override of a plan's `scope_tags` (comma-separated; can widen or
narrow scope). The matcher reads scope_tags fresh on every call, so changes take
effect immediately. Applies the same normalization as `answer_plan_save`: hash suffixes
and glob tails stripped, scope-agnostic sentinels (`all`) dropped, stored
sorted-unique. Idempotent. `--from-project` (mutually exclusive with `TAGS`)
stamps scope_tags from the plan's own `project` column, the same recovery
source as the automatic #1069 fallback in `save_plan`.

### answer_plan_save (MCP tool; there is no `nx answer-plan save`)

```
answer_plan_save(query, plan_json, verb, answer_kind, project="", outcome="success", tags="", ttl=None, scope_tags="")
```

`answer_kind` is **required** (nexus-0vh80, Sam 2026-11-03): `lookup`, `synthesis`, `discovery/listing`,
`comparison`, `audit`, `debug` or `unknown`. A save without one, or with another word, is refused, as a save
without a `verb` is. It is stored as a `saved` declaration in `plan_json` (`{"version": 1, "kind": ..., "provenance":
"saved"}`); an `answer_kind` key embedded in `plan_json` is replaced by it, never trusted. `nx_answer` serves a saved
plan only for a request of the same kind, only from the project that saved it (`project`; a save with none serves no
request, and the reply says so) and never for a request of unknown kind; a plan saved as `unknown` serves nothing. A
plan whose last step is not an operator (`summarize`, `generate`, `extract`, `rank`, `compare`, `filter`, `check`,
`verify`, `groupby`, `aggregate`) is refused when it claims `lookup`, `synthesis`, `comparison`, `audit` or `debug`:
it hands back what it retrieved, which is a listing; declare `discovery/listing` or `unknown`, or add the step that
puts the answer together. The check reads the last step only: `search` then `rank`, `filter` or `extract` passes,
and a caller can still mislabel the kind. `project` is the repository's name (not a worktree's); the reply warns when
it is not the session's project (its directory name or its primary checkout's) and when the kind is `unknown`. The `grown` and `builtin-template` tags are removed from `tags` (nexus-3ihve). A plan
saved before this change declares nothing and serves no request; save it again with a kind.

### nx answer-plan reseed

```
nx answer-plan reseed [--force] [--insert-only]
```

Re-runs the four-tier plan-library seed loader. **Reconciles by default**
(nexus-f1mbo): each shipped template is compared against its stored row and
the row is rewritten when they differ, and any missing template is inserted.
A row whose description changed is re-created, so its match/use counters reset —
correct, since those counters described the superseded text. A row whose
description is unchanged is rewritten in place and keeps its counters. Rows tagged grown/ad-hoc
are never rewritten, and library rows with no template on disk are left
alone; both cases are reported rather than acted on.

Reconcile used to be gated behind `--force`, which meant an install could
only be made correct by a user who already knew the library was wrong — an
install that never ran `--force` silently kept a stale snapshot with
templates missing and rows drifted. `--force` is now **accepted for
compatibility and is a no-op**: reconcile is the default, so the flag
changes nothing. `--insert-only` selects the pre-nexus-f1mbo behavior —
skip the update leg, insert missing templates only, and leave drifted rows
alone.

Only the builtin tier (`conexus/plans/builtin`, the global scope) declares its answer kinds `curated`. A
template under the project, RDR or repo tier (`.nexus/plans`, `docs/rdr/rdr-*/`) that sets `answer_kind` is written
with `saved` provenance whatever tags it carries (nexus-0vh80; closes nexus-8ofx8). It is never curated, and in
practice it serves nothing: those rows are filed under the tier's scope name (`project`, `repo`, `rdr-<slug>`), and a
saved plan serves only a request from the project it is filed under, whose name is a repository's. A row written
before that, still saying `curated`, is rewritten by the next reconcile.

### nx answer-plan repair (removed)

```
nx answer-plan repair scope-tags          # Backfill empty scope_tags + rewash legacy 'all' sentinels
nx answer-plan repair dimensions          # Backfill verb/name/dimensions on NULL-dimension rows
nx answer-plan repair match-text          # Populate plans.match_text + refresh plans_fts
nx answer-plan repair retire-legacy       # Delete pre-RDR-078 'operation'-shape rows
nx answer-plan repair builtin-bindings    # Patch bindings into pre-4.10.1 builtin rows
nx answer-plan repair all                 # Every pass, in dependency order
```

These were consumer-side content-repair verbs (RDR-120 §A8) that mutated row
content via raw SQL against the local T2 SQLite plan library. The `dimensions`
pass, for example, used a 20-rule verb-from-stem dictionary over the `query`
column with a wh-question fallback (`how` / `what` → research; `why` →
review), tagging confident matches `backfill` and wh-fallback rows
`backfill-low-conf`.

The whole group was **deleted in 7.0.0** along with the local SQLite plan
library (RDR-158 P4, nexus-i711w sub-stage A3); the `NX_STORAGE_BACKEND=sqlite`
escape hatch that could reach the local file is retired too (RDR-158 P3 —
setting it is now a hard error). `nx answer-plan repair ...` is no longer a
registered command. The local file, where present, is a frozen pre-migration
snapshot.

---

## nx daemon

Storage daemon lifecycle (RDR-120). Every command that touches persistent state goes through the nexus-service, which serves T2 and T3 over Postgres + pgvector in local and cloud mode alike; Postgres is the write arbiter, and the T2 daemon is retired ([`nx daemon t2`](#nx-daemon-t2--retired)). A first install is [`nx init`](#nx-init), which acquires the pinned engine and offers the autostart unit, and later upgrades are [`nx self install`](#nx-self-install) then [`nx upgrade`](#nx-upgrade).

For a brand-new install the recommended setup is:

```
curl -LsSf https://hellblazer.github.io/nexus/install.sh | sh    # the nx CLI and its layout, built with `nx self install --bootstrap` (Windows: irm https://hellblazer.github.io/nexus/install.ps1 | iex)
nx init                    # acquire the pinned signed engine + PG bundle, provision Postgres+pgvector, fetch bge-768, start the service, offer autostart
```

No engine tag to choose: each release is pinned to the `engine-service` release it was tested against. `nx daemon service install-binary` remains as an advanced pre-stage or override (below).

### nx daemon restart-stale

```
nx daemon restart-stale [--dry-run]
```

Finish an upgrade: after [`nx self install`](#nx-self-install) the new generation
is `current`, but every long-lived process (MCP hosts, the aspect-worker, MinerU)
keeps executing from the generation it resolved at spawn — by design, not by
fault. This verb reports every conexus process still bound to an older
generation, restarts the classes that are safe to cycle (aspect-worker —
respawns on demand; MinerU — cycled via its own lifecycle verbs), and names the
ones only you can close (MCP hosts belong to live Claude sessions).

A process that attributes to a generation is judged by IDENTITY — stale exactly
when its prefix differs from `readlink(current)`, no clock inference (this is
what catches a shim bypass: a process bound to an old generation but *started*
after the new one was installed, which the old start-time heuristic read as
fresh). Anything that attributes to no generation keeps the age heuristic
(started before the install's mtime), which is the only discriminator available
on a box that never migrated off the legacy uv tree — where in-place replacement
really does happen.

It also reports where this install came from, which explains why an upgrade did
or did not move. On a generation install that answer comes from the CURRENT
generation's own receipt and reads one of: `local checkout
(<path>)` — `nx self install` rebuilds from that checkout, so a new PyPI release
will not move it; `PyPI, built with --version X` — that pin was one-shot, `nx
self install` resolves the current release; or plain `PyPI` — `nx self install`
upgrades normally. Only when no generation receipt is readable does it fall back
to uv's receipt in uv's own vocabulary (`local checkout` / `PyPI, PINNED (==X)`,
where `uv tool upgrade` will never move past the pin / `PyPI, unpinned`) — the
answer a box that has not migrated actually needs.

**Engine convergence.** The same pass also converges the
installed engine-service binary to this release's engine — the exact
version the release was built and tested with. If the on-disk install
provenance shows a different engine, the release's pinned tag is
downloaded through the signed install path and the service is cycled.
A store blocked by the chash-poison install gate is never converged
silently: the pass prints the exact unblock steps instead. The same
pass repairs diag-view grant/ownership drift (GH #1402) and, in service
mode, unloads/removes a stale pre-service-mode T2 autostart unit
(com.nexus.t2 LaunchAgent on macOS, nexus-t2.service on Linux) left over
from a SQLite-era install (GH #1405) — such a unit otherwise respawns a
T2 daemon that exits instantly by design, forever. Each leg is
independent — a failure in one (even a missing `ps` binary on minimal
containers) never blocks the others.

The engine leg prints one `engine:` line when it has no convergence action to report, and that line describes the running service as well as the disk. It says `engine: converged` only when the running service reports the release's engine version. With the service down it prints `engine: installed engine is vX (the release dependency); the service is not running (<reason>). Start it with nx daemon service start (its output names the reason if the engine halts at startup).` A service that answers with another version prints `engine: not converged`, naming both versions. A service that answers without a version prints `convergence is unverified`. Either of those two exits the verb 1, after every other leg has run and only if the running service is still off the release's engine then, since the autostart leg can cycle it; a stopped service and a stack the leg does not apply to exit 0. When a convergence cycle runs and the service does not come back on the release's engine, the verb prints one of these `NEEDS HUMAN` lines:

- `the storage service did not start (nx daemon service start exited N); the engine is NOT converged to vX. Its reason: <start output>`. An engine that halts at a schema migration and whose supervisor exits shows its reason here. The reason is the start output after its `Error:` marker, up to 1000 characters, so the migration RAISE and its runbook URL are shown.
- `nx daemon service start returned N and nothing answers yet; the service may still be migrating, so convergence to vX is UNVERIFIED. Its output: <reason>`. This is used when the supervisor is alive but the engine has not answered within start's 60-second window.
- `the service restarted but is STILL running vY, not the required vX`. Something else holds the old engine.
- `the service restarted but its version could not be confirmed (<reason>) — convergence to vX is UNVERIFIED`.

This runs automatically on the first `nx` invocation after a version change
(a `last_seen_version` stamp in the config dir), printing one
`[upgrade-finish]` summary line; the verb is the manual form. `nx doctor`'s
"Process freshness" check surfaces the same skew, and its
"Engine convergence" check reports a pending engine convergence
(long-lived MCP-host-only boxes where no CLI runs won't auto-trigger —
`nx doctor` or this verb is the path there). On a local install with an extracted
PostgreSQL bundle the pass also takes the pinned release's bundle, when the engine changes or the bundle has no
pg_background, but only in an attended run and with the engine idle: the swap restarts PostgreSQL, so the unattended
first-`nx`-after-upgrade pass installs the engine and leaves the bundle, and `nx upgrade` replaces it (`nx doctor`'s
`PostgreSQL bundle` row names it). See [nx upgrade](#nx-upgrade).

### nx daemon t2 — RETIRED

The entire `nx daemon t2` verb group (`start`, `stop`, `status`,
`ensure-running`, `install --autostart`, `uninstall --autostart`) has been
removed. It ran a SQLite-backed T2 daemon that arbitrated a single writer
across the host CLI, the MCP server, and dev-container clients. T2 is served
by the nexus-service over Postgres, which is the write arbiter, so there is
nothing left for it to arbitrate.

**If you have a leftover autostart unit** from a pre-retirement install
(`com.nexus.t2.plist` on macOS, `nexus-t2.service` on Linux), it will try to
run `nx daemon t2 start` on every boot and fail. `nx upgrade` removes it for
you on the next run — on every install, not just service-backed ones. To
check by hand: `launchctl list | grep com.nexus.t2` (macOS) or
`systemctl --user list-unit-files | grep nexus-t2` (Linux).

Reboot-persistence for every tier is now the service's own unit:
`nx daemon service install --autostart`, or accepting the `nx init` prompt.

### nx daemon service start / stop / status

The storage-service supervisor (RDR-152 P5.1): the managed native
nexus-service binary + nx-managed Postgres. `start` ensures PG is running,
spawns the native binary (resolving `NX_VOYAGE_API_KEY` through the credential
chain), waits for `/health`, and publishes the endpoint lease that clients
auto-discover. The native binary is the sole launch artifact (RDR-161: the
`java -jar` path is expunged); acquire it with `install-binary` (below) or
`nx init`, which places and verifies it.

When the storage-service autostart unit is installed and the OS manager reports
it enabled (`nx daemon service install --autostart`), `start` asks the manager
to start the unit (`systemctl --user start`, `launchctl kickstart`, or
`schtasks /Run`) and waits up to 60 s for the supervisor it starts to publish
the endpoint, so the manager supervises and restarts the service. That path
never spawns a supervisor itself, and a wait that times out is an
error, not a fallback spawn, naming the unit's own log (`nexus-service.err`
beside the unit's other logs; on Windows `storage_service.crash.log` and
`windows_autostart.crash.log` under the config dir's `logs`). With no unit, a
unit installed for a different config dir than the one `start` resolved (or
one whose config dir cannot be read), a
`NEXUS_SERVICE_BIN` or `NEXUS_SERVICE_JAR` set in the calling process (the
unit's supervisor runs with the unit's environment and would not see it), a
unit the manager does not report enabled (or cannot be asked), or a manager
command that fails, `start` spawns
the detached supervisor as before and prints one stderr line saying why the
unit was not used (nothing when no unit is installed); that spawn can race a
unit that is itself mid-start. A service that is
already running is reported without asking the manager. `nx init`
and the Windows upgrade's service restart start the service the same way.
`--foreground` (what the unit itself runs) is unchanged.

`status` is the single is-the-stack-healthy surface: the lease (host, port,
service pid, generation), supervisor pid, addr-file path, live `/health` probe,
the PG cluster (port, data dir, up/down, installed pgvector version,
pg_credentials path), the log-file paths (below), and the running service's
`/version` handshake (`app_version`, `embedding_mode` voyage|onnx-local with
the dispatchable models, `schema_latest_id`, `schema_changeset_count`). It
warns when the running binary differs from the installed one.

**Observability.** Every component of the stack writes a persistent log
(none of them is ever DEVNULL'd); when the stack dies, the evidence lives
in (all under `~/.config/nexus/` unless noted):

| File | Contents |
|------|----------|
| `logs/storage_service.log` | Supervisor lifecycle (rotating): start/exit breadcrumbs, service exit codes, restart attempts, PG recoveries, crash backstop. |
| `logs/storage_service_native.log` | The native service's stdout/stderr (banners, fatal errors). Size-rotated at respawn. |
| `logs/storage_service.crash.log` | Pre-startup failures of the detached supervisor (import errors, bad argv) and interpreter-fatal tracebacks. Quiet in healthy operation. |
| `logs/hs_err_<pid>.log` | JVM crash report from a development `NEXUS_SERVICE_JAR` launch (`-XX:ErrorFile`); the shipped native launch writes none. The supervisor's `storage_service_exit_detected` warning names it when one exists; each launch keeps the newest 5. |
| `<pg_data>/pg.log` | The nx-managed Postgres cluster log (`pg_ctl`). |

A supervisor death without a `storage_service_supervisor_exit` breadcrumb
in `storage_service.log` means it was killed, not that it chose to exit —
check the service log tail and `pg.log` next.

`stop` stops the supervisor + service but **leaves Postgres running by
design** (it is independently managed and may serve other clients) — the
command says so; pass `--with-pg` to stop the cluster too (`pg_ctl -m
fast`). `--with-pg` is the full-stack stop: it also stops the MinerU server that
indexing auto-starts, when `mineru.pid` names one (what `nx mineru stop` and
`nx uninstall` key on), and prints `MinerU server stopped (PID n)`. A
`mineru-api` you started without nexus has no pid file and is left alone, and a
`--config-dir` other than the default never reaches the default dir's MinerU.

A process the stop identified as this directory's service (an explicit `--config-dir` supervisor, the engine, or a start whose own environment names this directory) but could not signal, because another user owns it (EPERM on both signals), is reported separately from one that survived a kill: `stop` prints `FAILED`, names the pids, says to stop them as their owner and not to run `start` until then, and exits 1. That exit comes before PostgreSQL, so `--with-pg` leaves the cluster running. The sweep signals only what it can place in this directory: a process that merely names the engine jar (as another command's `--jar` option value) is not a JVM running it, and a wrapper such as `sudo`, `ssh` or `lab-run` that carries the supervisor's command line is not the supervisor, so neither is signalled.

On Windows (RDR-224), `stop` sends the supervisor CTRL_BREAK and waits;
a supervisor that does not exit in time is ended through its Job Object, which
takes the engine with it. A supervisor running in another logon session is
refused, never killed. At sign-out, restart or shutdown the supervisor stops
the engine and PostgreSQL itself.

| Flag | Description |
|------|-------------|
| `--foreground` | Block until SIGTERM (for launchd/systemd supervision). On Windows the supervisor stops on CTRL_BREAK (`SIGBREAK`). |
| `--config-dir` | Config directory override. |
| `--json` | (`status`) Raw JSON output. |
| `--with-pg` | (`stop`) Full-stack stop: also stop the nx-managed Postgres cluster and the MinerU server nexus started. |
| `--announce-stdout` | (`start`) Emit the discovery JSON on stdout at startup. |
| `--legacy-backup PATH` | (`start`, `--foreground` too) After a legacy-chash refusal (exit 75: the store holds legacy-width chash rows the engine's first boot deletes), a dump written by `nx backup --to PATH` outside `~/nexus-backups/`. It must be newer than the refusal; `pg_restore -l` must list the empty marker schema the refusal created (`nx_legacy_guard_<token>`, which proves the dump is of this store) and the chunk and manifest table data, and `pg_restore -a` must read all of it; the start then goes on. A refusal about another database, or one whose rows are gone, is retired at the next start. A dump in `~/nexus-backups/` is found without it. Managed and bring-your-own Postgres are exempt from the guard (their operator owns backups). |

**Memory-constrained hosts.** Set `NX_SERVICE_MAX_HEAP` (e.g. `NX_SERVICE_MAX_HEAP=1g`)
to cap the native service's JVM heap. On low-RAM laptops and containers the
combined peak (service binary + bge-768 ONNX + Postgres + supervisor) can trip
the OS OOM-killer at first start; capping the heap reduces that risk. Default is
unset (no cap).

**Container reachability (`NX_SERVICE_BIND`, since engine-service v0.1.11).** The
service binds `127.0.0.1` (loopback) by default. Set `NX_SERVICE_BIND=0.0.0.0`
to bind all interfaces so a dev/CI container can reach a host-run service across
its network namespace. **Security:** the service has **no TLS** — a non-loopback
bind exposes a token-authed *plaintext* service (and unauthenticated `/health` /
`/version`) on the LAN; use it only on trusted/host-private container networks,
and never on an untrusted network. **Necessary but not sufficient:** the bind
makes the service *reachable*, but a container still cannot *discover* it — the
published lease host stays loopback by design (it is the host-side connect
address), and the service port is OS-allocated. A container must therefore set
`NX_SERVICE_HOST` / `NX_SERVICE_PORT` / `NX_SERVICE_TOKEN` explicitly (it cannot
read the host's lease file). A fixed/known-port mechanism for the full container
flow is not available yet. (This does **not** apply to Claude Cowork,
which uses SDK transport to a host-resident MCP server per RDR-126.)

### nx daemon service install --autostart

```
nx daemon service install --autostart
nx daemon service install --autostart --force
```

Register the storage service to start at login/boot — writes a launchd
LaunchAgent (macOS, `~/Library/LaunchAgents/com.nexus.service.plist`) or a
systemd user unit (Linux, `~/.config/systemd/user/nexus-service.service`) that
execs `nx daemon service start --foreground`. The OS init system is the single
process watchdog (RDR-175), and the in-process respawn layer is retired. The
systemd unit restarts on a non-zero exit (`Restart=on-failure` +
`SuccessExitStatus=143` excludes a graceful SIGTERM stop; `StartLimitIntervalSec=0`
removes the give-up threshold). The launchd plist uses `KeepAlive` with
`SuccessfulExit=false` and a 30 s `ThrottleInterval`, so it restarts the service
after a crash or any non-zero exit, and a graceful `nx daemon service stop` (exit
0) stays stopped. To keep a service that keeps failing down, use
`nx daemon service uninstall --autostart` (or `launchctl bootout`). `nx init` runs this for you when you
accept the autostart prompt (decide-first — the unit is the sole starter, no
session supervisor underneath it). `--force` overwrites an existing unit whose
content differs. Remove with `nx daemon service uninstall --autostart`.

On Windows (RDR-224) the same command registers a per-user Task Scheduler task,
`NexusStorageService`, with a logon trigger for you only. It runs while you are
logged on (`InteractiveToken`, no stored password), with no elevation, no
execution time limit and no battery restrictions, and it starts the service once
at install. The task runs a small launcher under `pythonw` (no window), not the
supervisor itself: the launcher starts the supervisor in its own hidden console
and process group, which is what `nx daemon service stop` signals with
`CTRL_BREAK`, and it restarts the supervisor 30 s after any non-zero exit. A
clean stop (exit 0) ends the launcher and the task stays idle until the next
logon or `schtasks /Run /TN NexusStorageService`. The task's own "restart on
failure" setting only covers a launch failure of the launcher: Task Scheduler
does not restart a task whose process exits non-zero. Uninstalling ends the
launcher and deletes the task; a supervisor that is running keeps running (it
is not in the task's job), so run `nx daemon service stop` as well. `nx doctor`
reports the task through the `Service autostart unit` row (registered, enabled,
and its definition current).

`nx daemon service stop` does not rely on the discovery lease alone (15 s TTL),
because a supervisor whose heartbeat has stalled is alive and serving but
invisible to it. When the lease is absent, `stop` reads the OS process table. It
also sweeps for a surviving engine child after it signals a lease-named
supervisor, so it never reports "already stopped" while a matching process is
still running.

| Flag | Description |
|------|-------------|
| `--autostart` | Required. Install the OS autostart unit. |
| `--force` | Overwrite an existing unit file even when its content differs. |

### nx daemon service pg-upgrade

#### From PostgreSQL 17 to 19

On Linux, macOS and Windows x64, use the managed binaries. Omit `--old-bin`. Pass the
same `--config-dir DIR` on every invocation if you use a custom directory.

```
nx daemon service pg-upgrade
nx daemon service pg-upgrade --check-only
nx daemon service pg-upgrade --apply
nx daemon service pg-upgrade --status
nx daemon service pg-upgrade --rollback
nx daemon service pg-upgrade --rollback --discard-writes-since-upgrade
nx daemon service pg-upgrade --discard-kept
nx daemon service pg-upgrade --finalize [--backup PATH]
```

The default dry run reports prechecks, data size, free space, peak space
(the copy, and the 19 bundle while it is not yet unpacked), the space a kept
PostgreSQL 19 copy would give back (`reclaimable`) and an approximate copy
time, a lab speed scaled by your data size. Allow additional time for
validation and startup. `--check-only` stages the PostgreSQL 19 bundle, runs
the prechecks and `pg_upgrade --check` against a temporary cluster, and
stops nothing. `--apply` starts or resumes the migration; on a cluster that
is already PostgreSQL 19 with no upgrade recorded, `--apply` and
`--check-only` say so and start nothing. `--apply`,
`--check-only`, `--rollback` and `--finalize` print a line for each step.

`--status` prints JSON without starting the service. The `job` object has the
phase, timestamps, liveness, readiness to finalize, the reason and
`reclaimable_bytes`. Its `retained_until` is always null: the retained
PostgreSQL 17 copy has no expiry. The top-level fields describe the last
command and can be stale. Their `phase` is one of these while a command runs:
`staging`, `prechecks`, `stopping`, `manifest`, `initdb`, `check`, `copy`,
`extensions`, `analyze`, `validating`, `smoke`, `swapping`,
`starting_service`, `rollback`, `finalizing`. It is one of these after the
command ends: `refused`, `checked`, `complete`, `restored`, `finalized`,
`followup_failed`, `rollback_incomplete`, `interrupted`.

A rollback of an upgrade that had reached the swap keeps the PostgreSQL 19
data directory beside the restored one, as `<data>.next`, with everything
written on 19. It costs about as much disk as a second data directory. The
exception is the run that fails: when its swap fails before a rename is
logged, it removes the copy it made, unless the reversal itself fails. A
resumed run removes nothing. The next `--apply` removes a kept copy, just before it
copies, after the storage service and PostgreSQL 17 have stopped. A refused
`--apply` or `--check-only` keeps it, and the disk precheck counts its space
as free for the copy. `--status`, the dry run, `--rollback` and `nx doctor`
report its size. The unpacked 19 binaries at `pg-bundle.next` and the
downloaded archive in `service/pg19-pending` take disk as well; the next run
uses them again when they are of the pinned release.

To stay on PostgreSQL 17 after a verified rollback (`job.phase` is
`rolled_back`), use `--discard-kept` to remove the kept 19 data, binaries
and downloaded bundle. **This permanently deletes any writes present only
on 19.** Stop the service and PostgreSQL 17 with
`nx daemon service stop --with-pg`. The staged 19 cluster must also be
stopped. The command shows each path and its byte count and asks for
confirmation in an interactive terminal. Press Enter to cancel. Only
`--config-dir` can accompany this mode. Restart with
`nx daemon service start`. See [Reclaim space on PostgreSQL 17](runbooks/local-pg17-to-19.md#reclaim-space-on-postgresql-17).
To keep 19 and remove the retained 17 copy, use `--finalize` instead.

When validation or the engine check of the copy fails, the run is rolled back
and the message says what to do. `nx upgrade` keeps that message and prints
it above its offers until a later attempt gets past the prechecks. See
[When a check fails](runbooks/local-pg17-to-19.md#when-a-check-fails).

From admission until `--finalize`, the PostgreSQL bundle is not replaced:
`--rollback` and `--finalize` work from the 19 binaries and the recovery
archive.

Before admission use `--rollback` to restore PostgreSQL 17. After admission,
rollback requires `--discard-writes-since-upgrade` and **loses subsequent
writes to PostgreSQL 19**. To keep PostgreSQL 19, run `nx backup` after
admission. Finalization verifies the specified archive or the newest
eligible backup of this cluster before removing the retained PostgreSQL 17
copy. That removal ends the rollback option. The restore runs in a scratch
cluster under the config directory: `--finalize` refuses before it creates
it when less than 1.1 times the data directory plus 1 GiB is free there, and
the dry run names that figure while a finalize is still ahead.

Exit code 0 means the requested operation completed, 1 indicates a refusal
or failure, and 2 indicates invalid command usage. A successful status read
can report an unknown or failed job.

#### From a version below PostgreSQL 17

```
nx daemon service pg-upgrade --old-bin <bin dir>                 # dry run: prints the plan
nx daemon service pg-upgrade --old-bin <bin dir> --check-only
nx daemon service pg-upgrade --old-bin <bin dir> --apply
nx daemon service pg-upgrade --status
```

Upgrades a local cluster made by PostgreSQL below 17 (for example one made by a
Homebrew PostgreSQL 16, before nx shipped its own) to the bundle's PostgreSQL 17,
with the bundle's `pg_upgrade`. The engine refuses a cluster below 17 and
`nx daemon service start` stops before `pg_ctl` with a pointer to this command.
It is the scripted form of "A local cluster older than PostgreSQL 17" in
[the migration runbook](migration-runbook.md). Linux and macOS only.

Use `--status` during an apply or after an interruption, with the same config directory.
It reads the last local observation without contacting the service. Match the operation ID
to the one printed by `--apply`. Ignore any other record. Check the current or interrupted
phase, elapsed seconds and age of the last heartbeat. A heartbeat every ten
seconds shows only that the reporting thread ran. It cannot measure copy progress.
After thirty seconds without one, treat the observation as stale. A missing or invalid
record gives unknown status. The legacy repair command cannot attest writer fencing or
cluster selection. Never restart or remove data based on this snapshot alone.

**Run once against a real pre-17 cluster on Linux, not yet with the service start; copy the data directory first.** `--apply` and `--check-only`
hold the storage service's spawn lock (`<config dir>/storage_service_spawn.lock`, the lock a supervisor takes
in its start) for the whole run, and are refused up front when another process holds it. A concurrent
`nx daemon service start` then waits on the lock instead of starting a supervisor on the half-built cluster:
the verb times out waiting for the service, and the supervisor it spawned stays blocked on the lock and
proceeds (or exits, if another one has started meanwhile) once the lock is freed. Each concurrent start leaves
one such blocked supervisor. That the verb waits is tested; how an autostart unit (launchd, systemd) behaves
while the lock is held, including its own start timeout and restart limits, is not, so stop the unit before
`--apply`. The lock is freed just before the command starts the service again.

`--apply` refuses while the storage service or the old PostgreSQL server is running, and stops neither: it
finds the service the way `nx daemon service stop` does (a live lease, then the process table) and the
server with the old `pg_ctl status`. The message names `nx daemon service stop --config-dir <dir>` and, for
a server, `<old pg_ctl> -D <data> -m fast stop`; run them, stop the server's service manager (brew services,
systemd) so it does not restart, and run the command again. Nothing is changed by a refusal. `nx daemon
service stop` leaves a PostgreSQL server that nx started running by default, so a running server is the
usual second refusal. The lock does not keep a server that another manager restarts from coming back.
The command is tested against fake PostgreSQL binaries only. Until a real run
exists, take a copy of the data directory (`cp -a <data> <copy>`) before
`--apply`; the dry run and `--apply` both print this reminder.

`--old-bin` is the `bin/` directory of the PostgreSQL that created the cluster;
its `pg_ctl --version` must match the cluster's `PG_VERSION`. If that PostgreSQL
is gone, install the same major version first. A cluster already at 17 or newer,
a `--old-bin` of another major, and an existing `<data>.old` are refused before
anything changes.

Without a mode flag the command changes nothing: it validates the cluster and
`--old-bin` and prints every step `--apply` would take. `--check-only` runs
`initdb` into a temporary directory (never the real data directory) with the
options nx creates its own clusters with, runs `pg_upgrade --check` against the
real cluster (it starts and stops the old server on it and does not modify it),
and removes the temporary directory; the old server must not be running. If the check fails or is interrupted,
`--check-only` stops the old server only when `pg_upgrade --check` started it (`pg_ctl status` found no server
running when it began; a stale pid file from a crash does not count); a server someone else started meanwhile is left running and the output says so. `--apply`
checks with the old `pg_ctl` that no server runs, moves the data directory to `<data>.old`, runs
`initdb` (`--auth=trust` for the upgrade; the next service start converts it to
`scram-sha-256`), `pg_upgrade --check` and `pg_upgrade`, starts the service, then
runs `update_extensions.sql` (it looks in its work directory and under
`<new data>/pg_upgrade_output.d`, and says whether it found one) and
`vacuumdb --all --analyze-in-stages` over TCP.

The superuser password from `pg_credentials` reaches `pg_upgrade`, `psql` and
`vacuumdb` only as `PGPASSWORD` in that child's environment: never on a command
line, in the output or in a log, and never in the service's environment.
If the copy fails, rollback first checks that both servers have stopped.
It saves the logs privately before removing the failed target and restoring the
original. If copying the logs fails, rollback tries to move the whole target
into a private sibling directory. If that fails, preserve both directories in
place. Treat retained evidence as sensitive because it can contain password
hashes. After `pg_upgrade` succeeds, a service or maintenance failure leaves
the new cluster in place. Reconcile any writes before choosing a recovery path.
An incomplete rollback prints `ROLLBACK INCOMPLETE` with the
manual steps when it cannot finish. On Linux, an old PostgreSQL from a
distribution may not start under the bundle's libraries; the command rolls back. After a success the pre-upgrade cluster stays at `<data>.old`: remove it
by hand once the service has run and your data reads back. Check the result with
`nx doctor` ("Local PostgreSQL version" passes, "Local PostgreSQL authentication"
shows `scram-sha-256`).

| Flag | Description |
|------|-------------|
| `--old-bin PATH` | Required except with `--status`. The `bin/` of the PostgreSQL that created the cluster. |
| `--check-only` | `initdb` into a temporary directory and `pg_upgrade --check` against the real cluster (starts and stops the old server, modifies nothing). |
| `--apply` | Run the upgrade. Rollback applies only through the copy step. |
| `--status` | Read the latest private JSON observation. Combine only with `--config-dir`. |
| `--config-dir PATH` | Config directory override. |

### nx daemon service note-uri-pairs

```
nx daemon service note-uri-pairs
nx daemon service note-uri-pairs --check      # exit 3 when a pair exists, 0 when none
```

Lists the notes the RDR-231 note-URI backfill (changeset `note-uri-001-1`) halts on: one note stored under
both `chroma://` and `nx-note://` as two live catalog documents. It runs the guard's own query in the local
cluster as the cluster's superuser, so it works while the engine is halted, and it is the same on Linux, macOS
and Windows: the command finds the port, the bundled `psql`, the superuser's name (the login name on Linux
and macOS; `nx_` plus 16 hex digits of the SHA-256 of the service SID on Windows) and its password
(`PG_SUPERUSER_PASS` in `pg_credentials`) itself. The password reaches `psql` only as `PGPASSWORD` in that
child's environment, never on a command line, in the output or in an error message. The child
runs with `PGCLIENTENCODING=UTF8` and English messages, and psql separates fields and rows with NUL, so a
`source_uri` that holds a tab or a newline cannot corrupt the table. If the login-name role is refused, a POSIX
run retries as `postgres` once (a cluster provisioned by a process with no `USER`); the message names every
role tried.

Output: a first line with the number of pairs, a tab-separated table (`tenant_id`, `chroma_row`,
`nx_note_row`, `source_uri`) when there are any, and a last line saying whether the changeset has run
(`EXECUTED`, `not run`, or that `public.databasechangelog` could not be read). Merge each pair with
`nx catalog merge <duplicate> <canonical>`. Exit 0 when the query ran, with or without pairs (with `--check`: 3 when
a pair exists, so a script can gate on it); exit 1 with a message when it could not: a managed or cloud install (it has no local cluster; the cloud steps of the
runbook run the same query as the operator's diagnostic role), no `pg_credentials`, no bundled `psql`, a
cluster that is not accepting connections, or a refused role. Steps: `docs/migration-runbook.md`, "If the
RDR-231 note-URI backfill halts startup".

| Flag | Description |
|------|-------------|
| `--config-dir PATH` | Config directory override. The credentials, and the bundled `psql` (unless `NEXUS_PG_BIN` names one), are read from that directory. |
| `--check` | Exit 3 when any pair exists, 0 when there is none. The listing is printed either way. |

### nx daemon service install-binary

```
nx daemon service install-binary <engine-service-vX.Y.Z>
nx daemon service install-binary <engine-service-vX.Y.Z> --no-pg-bundle
```

**Advanced / normally unnecessary** — a bare `nx init` acquires the wheel's
pinned engine automatically; use this command only to pre-stage a binary
(air-gapped installs) or to install a DIFFERENT engine tag than the pin
(engine testing). Downloads, verifies, and installs the signed native
nexus-service binary (and, by default, the relocatable PostgreSQL bundle)
from a GitHub release to the well-known location (`~/.config/nexus/service/`) with a provenance sidecar
(version, tag, sha256, install metadata). Supervisor discovery and
`nx init` use this location.

TAG is an EXPLICIT `engine-service-v*` release tag (e.g.
`engine-service-v0.1.3`); there is no "latest" resolution. Each per-platform
asset, its `.sha256`, and its `.sigstore.json` bundle are fetched and verified
(sha256 + keyless Sigstore signature, pinned to the engine-service release
workflow identity), then placed atomically. Verification **fails closed**:
nothing is installed unless BOTH gates pass. One verified seam covers the
binary and the PG bundle (RDR-161).

On every platform the swap itself runs with the storage service stopped, under
one stop and one start for the whole run. The first replacement that actually
happens stops the service running from this config directory (the same stop as
`nx daemon service stop`; a service of another config directory is never
touched), and when the run ends the service is started again on the new files,
so there is nothing to restart by hand. A service that was not running is left
stopped, and a run that fails part way starts it again. The download and the
verification run with the service up. An engine already at this release (the
install receipt names the tag and asset and records the verified digest, and the
files on disk match it) is not replaced, and a PostgreSQL bundle already
extracted from the same bytes is not swapped, so a repeat run stops nothing. When
the PostgreSQL bundle does change, the same stop also stops a running cluster and
the same start brings it back first. If the stop could not rule out a running
service (the process table could not be read), the swap goes ahead and the run
prints a warning telling you to restart by hand. If the service was started again
but has not answered within 60 seconds (the new engine may be migrating the
database), the run prints a warning naming `nx daemon service status`, `nx doctor`
and the engine log, and exits 0; a supervisor that exited, an autostart unit whose
supervisor reported an error during the start (a crash loop or a halted migration),
or a start that failed otherwise, exits 2. Here the bundle is downloaded after the engine is placed, so on a
run that replaces the engine the service is down during that download; `nx upgrade`'s engine convergence downloads
and stages the bundle first, through the same install-and-extract function, and stops the stack once for both
(a bundle that lacks pg_background on an engine already at the pin is replaced by a plain `nx upgrade`, which is the
usual way: this verb is the explicit one). A swap that would change the PostgreSQL major version or drop
pg_background is refused with exit 2 and no stop. Before this
change the stop applied to Windows only; on macOS and Linux the old engine kept
serving until a manual `stop` and `start`.

| Flag | Description |
|------|-------------|
| `--pg-bundle/--no-pg-bundle` | Also acquire + verify the relocatable PostgreSQL bundle from the same release (default on), and extract it into `~/.config/nexus/pg-bundle`, where the storage service finds PostgreSQL. The archive already extracted is left alone (the same bytes, by SHA-256 recorded in the extraction marker, not the same file); a different one is extracted beside the running tree and swapped in (the service and PostgreSQL stop only for the swap and start again after it). The recovery archive a swap replaces is kept in `service/pg-previous/` until the next swap, and the command prints how to go back to it. `--no-pg-bundle` installs only the service binary (e.g. a cloud habitat with a managed Postgres). |
| `--config-dir` | Config directory override. |
| `--force` | Override the chash-poison pre-check (GH #1414). The gate classifies the store first: width-non-conformant rows REFUSE the install (re-index the affected collections and confirm `nx doctor` clears before swapping engines — see [migration-runbook.md](migration-runbook.md)); an unverifiable store (service/PG not up) proceeds with a loud UNVERIFIED warning — install-binary is the designated recovery tool for the will-not-boot class. Use `--force` ONLY after remediating. |

### nx daemon aspect-worker start

```
nx daemon aspect-worker start [--config-dir DIR] [--tenant TENANT] [--engine-unreachable-exit-seconds N]
```

Start the aspect-worker daemon in the foreground (runs until SIGTERM/SIGINT):
a leased, per-tenant host for the aspect-extraction loop (claim → `claude -p`
→ upsert `document_aspects` → ack) — one
more leased tier on the RDR-149 service-registry substrate (RDR-173). Rides
a per-tenant lease, so a second `start` for the same tenant fences the
predecessor (one owner survives).

| Flag | Description |
|------|-------------|
| `--config-dir` | Config directory override (default: `~/.config/nexus/`) |
| `--tenant` | Tenant scope for the lease (default `default`). Per-tenant only — per-host would need `BYPASSRLS`, forbidden by RDR-152 |
| `--engine-unreachable-exit-seconds` | Exit when the engine has not answered for this long (default `3600`; `0` turns it off; negative values are refused). The clock starts at the first failed claim round trip and any later claim round trip that is answered clears it. The `--stale-timeout-seconds` flag and the daemon's reclaim sweep are gone with the aspect queue table: a claim lives and dies by its lease, and the engine returns a lapsed one on the next claim. The worker outlives `nx daemon service stop` by design, so the bound is far longer than a restart; the next enqueue spawns a new worker if the engine returns |

The worker also exits within a few seconds of its config directory being
removed (two consecutive heartbeats that find it gone), and does not re-create it: a gate's scratch directory deleted under a
worker no longer leaves an orphan polling a dead engine.

**Credential model (RDR-173):** this command MUST be spawned as a CHILD of a
process that already has `claude -p` credentials, so it inherits the
`claude` binary on `PATH`, `~/.claude`, and the Anthropic credential
context — a credential-bare invocation fails extraction. In normal
operation you never run this manually: the `store_put` enqueue hook
spawns it automatically (spawn-if-absent, single-flight) from the storing
process precisely so that inheritance happens.

### nx daemon aspect-worker stop

```
nx daemon aspect-worker stop [--config-dir DIR]
```

Stop the aspect-worker daemon leased in a config directory (default
`~/.config/nexus/`) and drop its lease. The pid comes from the tier's own lease
record and is re-checked against the process's live command line, which must
be an aspect worker whose `--config-dir` is this directory (compared by real
path), so a worker serving another config directory is never touched and
nothing is found by matching process names. Idempotent: with no worker, prints
`No aspect-worker running.` and exits 0. Exits 1 if a worker survives the stop,
or if a lease names a live process that is not this directory's worker (a
recycled pid): that process is not signalled, its lease is kept, and stderr
names it. `nx daemon
service stop` leaves the worker running by design (it belongs to the store
path), so an e2e gate's cleanup calls this before it stops its scratch service.

---

## nx agents

```
nx agents install worktree-developer [--check] [--dry-run] [--sn-dir DIR] [--conexus-dir DIR] [--dest FILE]
```

Generate a user-scope Claude Code agent from parts the installed plugins ship
(nexus-uympf). `worktree-developer` is the conexus `developer` agent with a
PRIVATE Serena MCP server (`serena-wt`) that the agent roots at its own
worktree, so symbol-level editing is safe under `isolation: "worktree"` where
the sn guard denies the shared server's write tools. Plugin-shipped agents
cannot declare `mcpServers`, which is why the file has to live in
`~/.claude/agents/` and why it is generated rather than copied: the
frontmatter and activation preamble come from `sn/examples/worktree-developer.md`,
the body is `conexus/agents/developer.md` verbatim with its `_shared/` links
rewritten to the installed conexus directory, and the generated header names
both source versions.

| Flag | Effect |
|------|--------|
| `--check` | Write nothing; exit 1 if `~/.claude/agents/worktree-developer.md` is missing or differs from what the installed plugins would generate. Run it after a plugin update. |
| `--dry-run` | Print the composed agent to stdout. |
| `--sn-dir`, `--conexus-dir` | Read the parts from these directories instead of the paths in `~/.claude/plugins/installed_plugins.json` (a dev checkout, or tests). |
| `--dest` | Write somewhere other than `~/.claude/agents/<name>.md`. |

After installing, allow the `mcp__serena-wt__*` tools the agent needs in
`~/.claude/settings.json` permissions; the sn auto-approve covers only the
plugin's own server. Name them: the wildcard also allows `jet_brains_debug`
(arbitrary Groovy/Java in the IDE's JVM), `query_project` and every writer,
with no prompt.
`nx doctor` warns (non-fatal) when the generated file lags the installed
plugins, so drift is caught without anyone remembering `--check`.
`--check` and `--dry-run` are mutually exclusive.

## nx self install

```
nx self install [--keep N] [--version X.Y.Z] [--extras NAME] [--bootstrap] [--dry-run]
```

Upgrade this install of `nx`. Installs are **side-by-side generations**: the
command builds a NEW generation at `<tools>/gen-<stamp>` from the receipt of the
generation this process is running from, flips the `<tools>/current` symlink,
rewrites the shims in `<bin>`, then reaps old generations. Nothing is ever
swapped underneath a running process — a live holder keeps executing its own
generation byte-identically and converges at its next spawn, so no session has
to be closed and there is nothing to force.

**On native Windows** `current` and `previous` are plain
files that name a generation (a directory junction made without administrator
rights is refused by Windows 11's RedirectionGuard, WinError 448, and a symlink
needs Developer Mode). There are no shim files in `~\.local\bin`: the user PATH
gets `<tools>\bin`, ahead of uv's bin dir, which holds one small fixed launcher
per command that reads `current` and runs that generation's own launcher, so an
upgrade only replaces the `current` file. A running launcher exe cannot be
replaced on Windows, and the fixed launchers never are. An install from before
this change has junctions; `nx self install` converts them on its next run,
and rollback to a junction `previous` still works. Terminals and MCP hosts started before the one-time PATH change
have a PATH that no longer reaches `nx` (`current\bin` is gone and `<tools>\bin` is not on theirs): open a new
terminal and restart the host. A legacy `uv tool install` tree is migrated
on the first run and its old launchers are removed by `nx self gc` once
nothing runs them. The installer runs in Python there, never through `bash`.

**Dependency versions follow the release's `uv.lock`.** Every
generation build installs the versions the release locked, not a fresh package-index
resolution. The wheel ships `nexus/_install/constraints.txt`, generated from
`uv.lock` by `scripts/regen-install-constraints.sh` (runtime set plus every extra,
platform markers kept), and the builder reads it out of the package it is about to
install: it fetches the package alone (`uv pip install --no-deps`), then installs it
with the dependencies under `--constraints`. The file comes from the package being
installed, not from the `nx` running the command, so an upgrade is held to the NEW
release's lock. That holds once the running `nx` carries this installer: an
install of this release, and every upgrade after it, is pinned, but the upgrade
INTO this release from an older `nx` is built by the older, unpinned installer.
A package that predates the file (a rollback with `--version`) still installs,
with a warning on stderr that no `constraints.txt` was found in it and its
dependencies were resolved unconstrained. The same rule covers `--bootstrap`, the legacy-tree convergence and,
on Windows, the Python builder. `scripts/reinstall-tool.sh` from a checkout exports
the checkout's own `uv.lock` instead, so a lock edit not yet regenerated into the
shipped file is still what a developer's install runs. A local `uv tool install
conexus` or `pip install conexus` is not an `nx` install path and is not pinned;
converge it with `nx self install`. A GPU build of torch on Linux
(`NX_TORCH_BACKEND=auto`) still resolves from the shipped file, which carries no
`+cpu` local label; `scripts/reinstall-tool.sh`'s checkout flow exports the raw
lock with its `+cpu` labels, so it cannot pick a CUDA build.
`NX_TORCH_BACKEND` defaults to `cpu`. `auto` picks a build from the NVIDIA
driver. A CUDA 12.6 to 12.8 driver needs `cu126`; newer drivers can use `cu129`
or `cu130`. `cu128` no longer exists for this torch (2.13): `auto` on a
CUDA 12.8-only driver can fail to resolve, so name `cu126`.

**`--extras pdf` installs PDF support now.** The extra merges with the receipt's, like any other. The on-demand install in `nx index pdf` is this command with `--extras pdf --version <running version>`, run for you. Use it directly to fetch the stack before going offline. Not available on a directory-source generation (use `NX_REINSTALL_EXTRAS=pdf scripts/reinstall-tool.sh`), a legacy uv tree (run `nx self install` first) or a dev checkout (`uv sync`, whose dev group carries the stack).

**Taking a dependency fix ahead of a release: `NX_INSTALL_UNPINNED=1`.** Set it
on the command (`NX_INSTALL_UNPINNED=1 nx self install`), never exported in a shell
profile (the session hook's background upgrades would inherit it and install
unpinned, with the warning only in `<config>/logs/upgrade-auto-child.log`), and the builder skips the
pin: one install that resolves every dependency fresh from the package index,
and a warning that the install is not pinned to the release's lock. Use it when a
transitive dependency has a security fix the release's lock does not yet carry.
An explicit `--constraints` file (the checkout flow) still wins. The next plain
`nx self install` pins again.

**Building with the running release's installer: `NX_INSTALL_RUNNING_INSTALLER=1`**. An upgrade builds the new generation with the installer the release being installed ships (fetched first for a registry source, read from the checkout or wheel for a directory source), so a release that changes how it installs is installed its own way; a release that ships no usable installer is built with the running one, and the command says so. Set this on the command to skip the fetch and build with the running release's installer, for example when the fetch fails or the new installer's build does.

**macOS 14 or later on Apple Silicon.** The pinned dependency set includes
onnxruntime (the embedder runtime), which ships only macOS 14 wheels from 1.24 on,
and Apple patches only recent releases. On macOS 13 or earlier, or an Intel Mac,
the install fails resolving with a platform-tag error, and `nx self install` says
macOS 14 or later is required.

**First install from nothing: `--bootstrap` (RDR-228).** The
plain command refuses a program that is not a generation or a packaged
install, which includes the throwaway `uv` environment that
`uv tool run --from conexus==X nx ...` runs from. `--bootstrap` is the one way
into a first install from there, and nothing is inferred from where the
process runs. The command the plugin runs is:

```
uv tool run --python 3.12 --from conexus==<version> nx self install --bootstrap --extras pdf
```

(`--extras pdf` is what the one-line installers and the plugin's setup pass, so a new install has PDF support; the throwaway
environment that runs the command stays slim, and only the generation gets the
extra. Leave it off, or pass `--slim` to the installers, for an install without
MinerU and torch; the first PDF index then fetches them.)

With the flag the command installs the released package from the package
index, at the version of the `nx` that is running it, into a new
`gen-<stamp>`, points `current` at it and writes the command shims (on Windows,
the launchers and the user PATH entry described above). The receipt lists the
extras named with `--extras` and none otherwise; `nx init` provisions the
service. Unlike the plain command it does **not** run `uv cache prune` at the
end, because that prune removes unreferenced packages from `uv`'s cache, which
is shared with every other tool on the account. It takes no `--version`
(it is refused: the version is the running program's); `--extras` is accepted
and merged as a set (`--extras PDF,pdf` is `pdf`), and `--keep` has no effect
because nothing is reaped. With a complete install already present it refuses in one line that
names the plain `nx self install` (with `--extras` named, `nx self install --extras <the same>`, which adds them) and changes nothing. Complete means `current`
pointing at a generation with a receipt **and** the shim step's output in place
(POSIX: `<bin>/nx` is a nexus shim or a symlink into the `uv tool` tree;
Windows: `<tools>\bin\nx.exe` exists and that directory is on the user PATH), or
a `uv tool install conexus` tree. `--dry-run`
prints the build and stops (and refuses the same way when an install exists).
There is no fallback to `uv tool install` followed by `nx self install`:
that route runs the prune and leaves two copies on disk.

Two states the flag handles itself, because on that machine there is no `nx` to
run the plain command:

- **A run that died after its build or after the flip.** The receipt is written
  when the build ends, before `current`, and `current` is flipped before the
  shims, so a run that dies, fails or is killed between those steps leaves a
  receipted generation that nothing runs from: `current` absent or pointing at
  nothing, or `current` set with no shims (on Windows, no PATH entry).
  Running the same `--bootstrap` command again finishes the install with no
  rebuild and names the generation and its version. It does so only for a
  generation whose receipt names the running version, lists every extra the command
  asks for (a slim leftover is rebuilt for `--extras pdf`, not finished without it; one
  that has more than was asked is finished as it is) and whose own interpreter
  answers the console-script lookup the shim step makes; an older-version or
  broken leftover is not finished, and the command builds afresh. If the build
  itself failed there is no generation, and the command builds from the start.
  A failed build names re-running the same bootstrap command (with
  `UV_INDEX_URL=https://pypi.org/simple` when the index was a private one that
  could not be reached), not `nx self install`. When `current` names an existing
  directory whose receipt is missing or unreadable, the command refuses in one
  line, naming it and the `bin/nx` inside it that can repair it with
  `self install`, and moves nothing.
- **A program in the bin directory that is not nexus's.** Before building, the
  command refuses in one line, naming the file, when `nx`, `nx-mcp` or another
  name it would write already exists there and is neither a shim this install
  wrote nor a symlink into the `uv tool` conexus tree (a pipx or npm `nx`, for
  example). Move or remove it and run the command again. On Windows nothing is
  written into the bin directory, so this check does not apply.

- **The version-lockstep marker.** A bootstrap that installs a generation (a
  fresh build or a finished leftover) writes the running version to
  `cli_lockstep_marker` in the config directory (`NX_LOCKSTEP_MARKER` replaces the
  path), the file the plugin's SessionStart hook compares with the plugin's
  version. The installer scripts (`web/install.sh`, `web/install.ps1`) build the
  CLI with this command and without the plugin's setup, which writes the same
  marker after its own checked build; without it the hook falls back to
  the CLI's own `nx --version` on every session. A dry run, a
  refusal and a failed build write nothing, and a marker that cannot be written is a warning,
  not a failure.

Two bootstraps running at once are not guarded here; the setup process's lock
(RDR-228 P2.2) covers that.

**Adding an extra:** `nx self install --extras local` builds the
new generation with that extra ADDED — the flag MERGES with the extras the
receipt already carries, never replaces them (repeatable, or comma-separated:
`--extras local,dt`). This is the supported way to get `[local]` (bge-768)
onto a box that installed without it; the legacy
`uv tool install --reinstall "conexus[local]"` answer rebuilds uv's tree over
the nexus-owned shims on a generation box and must not be used there.
`--extras` applies to generation installs only — on an unconverged legacy uv
box, converge first (`nx self install` with no flags), then re-run with the
flag.

**A uv takeover self-repairs.** On a
generation box a plain `uv tool install conexus` rebuilds uv's tree (a
`[local]`-less copy) but refuses to overwrite the nexus shims; `--force`
takes them, and then every spawn resolves through uv's tree — wrong install,
maybe wrong version, wrong extras. `nx self install` run from that state (and
`nx upgrade`, which the SessionStart hook runs, so a box heals at its next
session with nothing to do) puts it back: shims rewritten to `current`, uv's
tree registered for reap, and — when uv's tree is the *newer* version, i.e.
you meant to upgrade — a generation built at that version from `current`'s
own receipt, so `[local]` survives. A pure uv-tool box (no generation layout)
is not a takeover; that is the convergence path above. Never run
`uv tool uninstall conexus` on a generation box: it deletes the nexus shims
at those paths. A reaped tree is what makes uv refuse to rebuild
(`uv tool upgrade conexus` → "not installed").

`<tools>` defaults to `~/.local/share/nexus/tools` (`NX_TOOLS_DIR`) and `<bin>`
to `~/.local/bin` (`NX_BIN_DIR`). A generation is a `gen-*` directory containing
a valid `nexus-install.json` receipt; the receipt is written last, so a
half-built tree is never mistaken for a working one.

| Flag | Description |
|------|-------------|
| `--keep N` | Generations to retain (default 3). The five never-delete rules still apply on top of it: the generation `current` points at, the previous one (free rollback), any generation with a live holder (a process the census sees, or a live interpreter holding the generation's lease), and the generation hosting the running installer. |
| `--version X.Y.Z` | Install this version instead of whatever the source resolves to. **One-shot** — the pin is not sticky, and the next bare `nx self install` resolves the current release. Downgrades are safe by construction here: they build a new generation and flip, leaving the old tree for its holders. |
| `--extras NAME` | Extra(s) to add, repeatable or comma-separated. Merged with the extras the receipt already carries, never replacing them (see above). |
| `--dry-run` | Print the build command and stop. |

Extras travel in the generation's receipt and are threaded into the build
explicitly, so an upgrade never silently drops `[local]` (and with it the
768-dim embedder). An existing generation's extras never change; `--extras`
adds one by building the next generation with it.

**A build that cannot reach the package index says so.** When
the generation build fails with a network-shaped error (DNS, connect,
timeout, retry exhaustion), the command prints, above uv's own output: the
index URL uv tried (scheme, host, port and path only; credentials, query and
fragment are dropped), where that host is set (`UV_INDEX_URL`,
`UV_DEFAULT_INDEX`, `UV_INDEX` or `PIP_INDEX_URL` by name, `uv.toml` or
`pip.conf` by path, or that no setting names it), that the running install was
not changed, and the remedy: reach the index (connect the VPN it needs), or
build once from PyPI with `UV_INDEX_URL=https://pypi.org/simple nx self install`.
A certificate failure, or a set `HTTPS_PROXY`/`ALL_PROXY`, gets proxy and
certificate advice instead (`SSL_CERT_FILE`, `UV_NATIVE_TLS=1`). A local-mode
upgrade also downloads the pinned engine from GitHub releases, which the same
network may block. Resolver failures and other errors print uv's output as
before.

It distinguishes three sites. From a generation it builds the next one, as
above. From a **legacy `uv tool install conexus` layout** it converges that
install onto the generation layout. This is the supported route from a packaged
install: a fresh `uv tool install conexus` has uv-owned symlinks and no `gen-*`
directory, no `current` and no `<tools>` directory at all, and the command
builds all three.

The converge builds the new generation side-by-side and never uninstalls: the
legacy tree is registered as a pseudo-generation and reaped by a LATER, separate
pass once nothing holds it, so live holders keep running from it and converge at
their next spawn. Extras bridge across from the legacy `uv-receipt.toml` — that
is the only path by which `[local]` survives the move.

Run from a dev checkout's `.venv` the command still refuses, naming
`scripts/reinstall-tool.sh` instead — a thin repo wrapper around the same
packaged scripts (`nexus/_install/*.sh`). One installer, not two. A packaged
install is no longer mistaken for a checkout: the packaged-vs-checkout question
is answered by `upgrade_finish.running_from_tool_install()`, and "where is uv's
tool dir" now has ONE resolver, `install_layout.uv_tool_root()`, honouring
`UV_TOOL_DIR` then `$XDG_DATA_HOME/uv/tools` then `~/.local/share/uv/tools`.

This installs the new program only. [`nx upgrade`](#nx-upgrade) updates the
engine and the data and walks the migration ladder; they are two commands on
purpose. `nx upgrade` does not install a newer release. It can rebuild the
current one with the same builder when PDF support or a newer installer needs
it.

**Relationship to uv.** A box with no `nx` at all gets its first install from
the install script or the plugin's setup tool (`--bootstrap` above), not from
`uv tool install conexus`. When uv still has its own `conexus` tool,
`uv tool upgrade conexus` (once a newer release exists) and
`uv tool install --force conexus` rebuild uv's tree and
re-symlink over the nexus-owned shims on a generation install, which
`nx upgrade` repairs (`repair_uv_takeover` in `commands/self_cmd.py`) and
`nx self install` (or `scripts/reinstall-tool.sh`) rewrites. A plain
`uv tool install conexus` leaves the shims alone. `nx self install` and
`nx self gc` reap a legacy uv tree once nothing is running from it. Do not run
`uv tool uninstall conexus` on a generation install.

---


## nx self gc

```
nx self gc [--keep N] [--dry-run] [--prune-uv-cache]
```

Reap old generations without installing one. It is the
same reap `nx self install` runs last, with the same keep window (default 3)
and the same five never-delete rules, and it is what turns a held generation
back into free disk: a generation held by a long-lived `nx-mcp` at install
time is not reclaimed until the reap runs again, so on a box whose sessions
live for days the tree grows by one generation per upgrade until they end.
The plugin's SessionStart hook runs this, so a tree goes
the moment its holders are gone. Every held tree the reap keeps is printed
(`kept <gen>: held by <pids>`), from both this verb and `nx self install`. A generation kept because a live
interpreter holds its lease (below) prints `kept <gen>: leased: ...`. `nx doctor`'s
Holders row names each held generation's size on disk and the remedy (end those
sessions, then `nx self gc`), and reports the lease-held generations and the lease
error and unsupported counts from the last gc run record.

When the process census cannot be trusted (`ps` fails, times out or is not on
PATH, or its table does not list the cleanup's own process), no complete
generation is reaped: each is kept with `kept <gen>: process census
unavailable`. Every run except `--dry-run`, from this verb, the SessionStart
hook, `nx self install` or the bootstrap, appends JSON lines to
`~/.config/nexus/logs/install-gc.log` (under `NEXUS_CONFIG_DIR` when set) as
it goes: `gc_reap_begin` before each delete, `gc_reaped`, `gc_reap_kept` or
`gc_reap_failed` after it (a begin with no end is a killed run), and a
`gc_run` summary. They carry the reason, the holder count and a holder map,
the census (state, why, `ps` duration, rows), `caller` (`self-gc-hook`,
`self-gc`, `self-install`, `bootstrap`) and the nx that ran the reap; the
begin and summary lines add the parent process chain, with token, key,
secret, password and auth values redacted. Each generation's line also carries
its `lease` state (`absent`, `held`, `free`, `unsupported` or `error:<what>`), and
the `gc_run` summary carries `lease`, a count of each state, and `lease_unsupported`
(`true` when the filesystem has no locks; a `lease_unsupported` line is also written
once). A generation built by a release that has leases carries a `.nx-lease` file
that every interpreter started from it locks for its life; gc asks that lock in
addition to the process census, so a process the census cannot see (started through
`current`, or with a rewritten or cut command line) still keeps its generation. Where
the filesystem has no locks the census alone decides; any other lease error keeps the
generation for that run and says so. The file is owner-only (0600) and
rotates to `install-gc.log.1` past 1 MB.

| Flag | Description |
|------|-------------|
| `--keep N` | Generations to retain (default 3); the five rules still apply on top. |
| `--dry-run` | Report what would go; delete nothing. |
| `--prune-uv-cache` | Also run `uv cache prune`. Every generation build unpacks its wheels into uv's archive cache and nothing else ever removes them; `nx self install` runs the prune after every successful flip. |

`--keep N` bounds the unheld generations, not the total: a held generation
is retained outside the window by rule, so a box with many long-lived
staggered sessions retains one generation per distinct holder set until those
sessions end, and the Holders row is where that count shows. A receipt-less
`gen-*` tree written to within the last hour (`NX_GC_BUILD_GRACE_MINUTES`), or
carrying the builder's `.nx-building` claim marker younger than six hours
(`NX_GC_BUILD_CLAIM_MINUTES`, since a slow resolve or download writes into
uv's cache, not the tree), is another session's build in progress and is kept
and named, never reaped as wreckage; the receipt is written last, so wreckage
is what is still receipt-less after both windows. `uv cache prune` is best-effort: uv holds its
own lock on the cache, so a prune that lands beside another uv process either
waits or fails, and the one line printed says which.

Silent and exit 0 on a box with no generation layout.

## nx upgrade

The single trigger for the upgrade ladder ([RDR-185](rdr/rdr-185-single-ladder-convergent-upgrade.md)).

Upgrading nexus is two commands: install the new program ([`nx self install`](#nx-self-install)), then run `nx upgrade`. `nx upgrade` installs the engine the new version pins (and, on a local install, the extracted PostgreSQL bundle when it predates pg_background), carries PDF support forward, restarts a running storage service on the new version (an interactive run does; `--auto` does not), and checks the process and plugin state. It then walks one ordered ladder that applies whichever data migrations your install needs. The ladder holds five rungs: `rdr192-manifest-backfill`, `note-tags-array`, `manifest-section-labels`, `manifest-span-fill` and `retire-keys-sweep`, each described in the [migration runbook](migration-runbook.md#the-normal-path). A pre-Postgres install is not on the ladder: a current release detects it and redirects it to the last release that carries the migration. Each rung detects, converges, and verifies before it records completion, and each is resumable and idempotent. There is nothing to sequence by hand and no era to know: `nx doctor` reports pending rungs read-only, `nx upgrade` walks them, and an install that has been dormant for a year converges the same way a current one does nothing. A step that would bill you for re-embedding asks first, with a cost preview before anything charges. No step in the current release bills.

On a local PostgreSQL 17 installation on Linux or macOS, an attended
`nx upgrade` shows the migration plan when the engine is idle and the
prechecks permit it. Answer **y** to migrate to PostgreSQL 19. Press Enter
or answer **n** to leave the cluster on 17 and continue the other steps.
Search, indexing, memory, scratch and tuples stop during the migration. The
copy estimate excludes validation and startup. The offer comes after the
run's wait for the engine's data moves. After the migration, an attended run
says the upgrade is done and that `--finalize` removes the kept 17 copy (or
finishes an interrupted removal). If part of the kept copy is missing, it
says that `--finalize` refuses it and names the paths it belongs at.
Automatic runs say nothing about a finished upgrade.

A busy engine, redirected input or output, `--dry-run`, `--auto`, `--skip-t3`,
`--yes`, `NX_ASSUME_YES=1` and `NX_UPGRADE_UNATTENDED=1` leave the migration
pending. Automatic runs log the pending command. To schedule the migration
explicitly, preview it with `nx daemon service pg-upgrade`, then run
[`nx daemon service pg-upgrade --apply`](#nx-daemon-service-pg-upgrade).

```
nx upgrade                        # Converge: preconditions, then every pending rung
nx upgrade --dry-run              # Report what is pending, read-only — changes nothing
nx upgrade --auto                 # Quiet mode for hook invocation (exit 0 always)
nx upgrade --yes                  # Unattended: pre-approve a billed re-embed (=NX_ASSUME_YES=1); none is asked today
nx upgrade --client-steps         # Only this machine's local client steps; never restarts a service (a rollout's step)
```

| Flag | Description |
|------|-------------|
| `--dry-run` | Report pending ladder rungs without executing — each rung's read-only `detect()`. Nothing is written; a rung's `detect()` may READ the completion ledger (`rdr192-manifest-backfill` does, and takes no census), so an unreachable engine reports the rung pending with the reason. (`--force` no longer exists: there is no version gate left to reset) |
| `--auto` | Quiet mode for the SessionStart hook. The engine install and the PostgreSQL bundle replacement are skipped (hook timeout budget; a bundle without pg_background is only reported); exit 0 always. Stops starting new work at safe points (between census calls, backfill collections and ladder rungs) after `NX_UPGRADE_AUTO_DEADLINE_SECONDS` seconds (default `900`, minimum `60`); the next session resumes. It does not bound a census call in flight (up to its HTTP timeout), one collection's whole backfill once started (it can run well past the limit on a large collection), the finish pass before the upgrade, or the service restart after the ladder (see [configuration](configuration.md)). On a local engine it can write unattended: the `retire-keys-sweep` rung runs at every session start until the install is swept, and defers, writing nothing, when a precondition stands in its way. It also regenerates the generated agents when they lag the installed plugins, under the unattended rules below |
| `--skip-t3` | Skips the precondition stage's engine install and process cycle (verdicts are still reported), the storage-service restart, the PDF stack carry-forward, the installer rebuild and the collection-name check. The old service keeps running until you run a plain `nx upgrade`. The data steps still run |
| `--yes` | Pre-approve a billed re-embedding of your collections, for an unattended run (same as `NX_ASSUME_YES=1`). Not a blanket "say yes to everything": a vanished source still defers rather than guessing, and rollback is never automatic. This flag does not authorize the PostgreSQL migration |
| `--no-beads-prime` | Skip installing/refreshing the user-level beads PRIME.md this run — see [`nx init`](#nx-init). For a standing opt-out use `nx config set beads_prime.manage false` instead |
| `--client-steps` | Run only the local client steps of an interactive upgrade, in this order, and nothing that restarts or stops a service: refresh the nexus git hooks in registered repos, check for retired plugin installs, refresh the generated agents, install the beads PRIME file. No client migration, engine, PostgreSQL-bundle or PDF-stack convergence, no ladder rung, no plugin marketplace fetch, no storage-service, aspect-worker or MinerU restart; the version-transition pass that runs before every command only reports a stale aspect-worker or MinerU in this mode and restarts neither. It is the step a coordinated rollout (`scripts/claude-restart-sessions`, which reinstalls nx, updates the plugins and restarts the sessions itself) runs after its plugin update. Refuses `--auto`, `--dry-run` and `--skip-t3`. `--no-beads-prime` and `beads_prime.manage: false` are honoured; the PRIME step is left out when `NX_UPGRADE_UNATTENDED` is set (a file under the user's home is a person's step), and the agent refresh leaves an agent file that lacks the generated marker alone. It writes under the caller's own home (`~/.claude/agents`, `~/.config/beads`) and in the repositories registered with nexus, so run it as yourself |

**The PostgreSQL bundle.** A local install keeps the bundle it was first set up with, and
pg_background first shipped in the bundle at engine-service-v0.1.190 (conexus 8.2.1), so an install first set up
on 8.2.0 or earlier has none and every registered data move stays blocked. A plain `nx upgrade` now takes the
pinned release's bundle and swaps it in when the engine version changes, and when the engine is already the
pinned one but `~/.config/nexus/pg-bundle` has no `pg_background.control`. The bundle is downloaded and staged
with the service running; the engine and the bundle are then replaced under one stop and one start of PostgreSQL
and the storage service. The swap moves no data and keeps the PostgreSQL major version: one that would change it
(read from the data directory's `PG_VERSION`) or drop pg_background is refused before anything stops. The
swap restarts PostgreSQL, which an engine replacement alone does not and which stops an index build in flight, so
it runs only in an attended `nx upgrade` and only while the engine is idle (no boot work except a data move that is
only blocked, failed or paused, and no index build or vacuum). On an engine change an unattended run or a busy
engine still installs the engine and leaves the bundle for the next attended run; on a converged engine it waits and
says so, naming `nx daemon service install-binary <tag>` as the explicit route. `--auto`, an unattended lockstep run
and an MCP start only report it, `--dry-run` lists it as pending, and `nx doctor` warns on a `PostgreSQL bundle` row
while it holds. A download or extraction failure leaves the old bundle and the running
stack, and the next `nx upgrade` tries again. An install on its own PostgreSQL has no extracted bundle and cloud
mode has no local one; neither is touched.

**The storage-service restart.** An upgrade restarts a running storage service on the new version. An interactive run prints a line before the restart and one after it. If the new service is still starting (its first start after an upgrade can migrate the database for several minutes), it says so, points at `nx daemon service status`, and the upgrade still succeeds. If the restart fails, the upgrade ends with what failed, the command to run and what `nx daemon service start` said, and exits 1. `--auto` and the lockstep hook's unattended run (`NX_UPGRADE_UNATTENDED=1`) print nothing for it, log it, and exit 0.

Environment: `NX_ASSUME_YES=1` is `--yes`. `NX_UPGRADE_AUTO_DEADLINE_SECONDS` (seconds, default `900`, minimum `60`; anything else falls back to `900` with a warning) is the `--auto` time limit above and is ignored by an interactive `nx upgrade`.

**Restart after the ownerless-write release.** A local install enforces the ownerless-write
refusal from the first boot of the upgraded engine, so after `nx upgrade` restart every
long-lived `nx-mcp` server (one per Claude Code session) and every hook-spawned `nx`
(`nx daemon restart-stale`, then `nx doctor`'s `Process freshness` row). A process that still
runs the old code is refused on its first note or document write. See
[Ownerless writes](#nx-doctor) and `docs/operations/ownerless-write-cutover.md`.

**Plugin update.** After the ladder, `nx upgrade` reads
Claude Code's plugin registry (`~/.claude/plugins/installed_plugins.json`)
and, for each installed `conexus` / `sn` plugin strictly behind this wheel,
runs `claude plugin update <plugin>@<marketplace> -s <scope> -y` at the
scope the registry records for it. One line per plugin
touched; silent when already in lockstep or on a box without the plugins.
The updated plugin loads at the next session start (the CLI says "Restart
to apply", and so does this step, once). Advisory by design: a failed
update prints the reason and the manual command and the upgrade still
exits 0, because the data convergence above already happened; an exit 0
the parser does not recognise is reported as "not confirmed", never as
done. Distinct from the `Precondition [plugin-lockstep]` line above it,
which reports the RDR-143 marker state read-only. Skipped
under `--auto` (the budgeted SessionStart-hook invocation; the detached
RDR-143 lockstep action calls plain `nx upgrade`, where it runs) and
reported without running under `--dry-run`. This is the reverse of the
RDR-143 hook, which drives `nx self install` + `nx upgrade` from a plugin
update; together they make either entry point converge all three.

**Generated agents follow the plugins.** Right after plugin
lockstep, and under the same `--auto`/`--dry-run` gating, the upgrade
regenerates the opt-in user-scope agents that are composed FROM the
installed plugins (`worktree-developer`, the one `nx agents install`
produces) when the installed file lags them; an absent agent means nothing
to do. `--auto` runs this step too. Unattended (`--auto`, and the rollout's
`--client-steps`), a file without the generated marker (hand-written, or
hand-edited with the marker line removed) is reported and left as it is; an
edited file that keeps the marker is regenerated. The write is atomic (a temp
file, then a rename), keeps the file's mode, and follows a symlink: the file
it points at is replaced and the link stays. A write that fails, a read-only
directory for example, prints `could not write <path>` and leaves the old file.

**Plan-library precondition runs on every invocation, never skipped.**
Beside package/engine/process/lockstep, `nx upgrade` also converges the
builtin plan-template library (reconciling it against the templates this
build ships, the same reconcile `nx answer-plan reseed` runs) as its own
precondition axis. Unlike the others, this one is never suppressed by
`--skip-t3` or `--auto` — it is stateless and recurs on every release that
edits a template, so it is re-derived every time rather than gated behind a
flag. Failure is non-fatal and reported (a stale plan library degrades
retrieval; it does not block the upgrade or fail the invocation).

**Beads PRIME.md (user-level)**. Same install/refresh as
[`nx init`](#nx-init) — see there for the full contract — gated the same
way as the git-hooks refresh: only when `not --auto` and `not --dry-run`.
Best-effort; a failure prints a one-line warning and never fails the
upgrade.

**Ladder position is derived, never stored.** How far an install is from current has exactly two answers, by class: DATA-rung state comes solely from the ladder position derived from per-rung completion records; PRECONDITION freshness (package, engine, processes) comes solely from a fresh comparison of on-disk installed state against required, and is deliberately stateless — re-derived at every invocation, never recorded. A rung is recorded complete only when its own verify passed ([RDR-142](rdr/rdr-142-migration-completeness-vs-version-row.md)), so the position never advances past deferred or failed work.

**Auto-upgrade**: `nx upgrade --auto` runs as the first SessionStart hook in the Claude Code plugin — pending ladder rungs and preconditions converge silently on every session start. Long rungs run only via explicit `nx upgrade`.

**Local T2 migrations are retired.** The client-side migration chain is gone. Schema is engine-owned via Liquibase in every mode; the local `.db` files are a frozen migration source that `nx upgrade` never touches. New schema changes go through Liquibase changesets in the engine; a new DATA axis becomes a ladder rung in `src/nexus/upgrade_ladder/rungs/`, registered in `registry.py` — not a new verb.

### Internal upgrade primitives

RDR-155 P4b **deleted** the migration verbs outright (`nx guided-upgrade`,
`nx migrate-to-service`, `nx migration-audit`, the `nx storage` migrate
group, `nx daemon t3`): installs still carrying pre-PG data use the pinned
last migration-capable release, `conexus==6.18.1` (see [Installs that predate Postgres](migration-runbook.md#installs-that-predate-postgres)), run
against a local engine (`service_url` cleared and `NX_LOCAL=1` exported, both
needed): never `nx guided-upgrade --service-url`, and never a
managed endpoint: that path is unsupported (the engine retired the `/v1/staging`
routes that migration lands its data through). The remaining
demoted-not-deleted primitives — still callable, out of `--help`:

| Demoted verb | Its only job was | Now done by |
|---|---|---|
| `nx hooks update-all` | manual managed-hook sweep | `nx upgrade` refreshes managed hooks itself |

`nx migration`, the verb that read the RDR-159 migration sentinel, is gone with the sentinel: nothing writes `~/.config/nexus/migration.state` and nothing reads it, so a file left there by a 6.x run is inert for this release and can be deleted. The pinned `conexus==6.18.1` that the pre-Postgres hop installs still reads and writes it, so leave it alone until that hop is finished.

`nx collection backfill-hash` is gone (RDR-223 P3 follow-up): it called `col.upsert`, which the service-backed collection handle does not have, and in the PG era the chunk id is the chash, so there is no `chunk_text_hash` metadata to repair.

Verbs that appeared in the old upgrade graph but have a genuine **non-upgrade**
job keep their surface — `nx collection reindex` (refresh changed content),
`nx collection re-embed --to MODEL` (deliberately choose a different embedder),
`nx daemon restart-stale` (covers the aspect-worker/MinerU population the process
precondition does not touch), `nx init` (fresh install), `nx hooks install`
(new-repo setup).

---

## nx backup

```
nx backup [--to PATH]
nx backup --check FILE
nx backup restore FILE
```

An explicit, user-run backup (nexus-f3yqd.4, nexus-csayy.3): in local mode one `pg_dump -Fc` file of the local engine's database, in managed (cloud) mode one `.nxtenant` file of your own tenant, as [Cloud mode](#nx-backup-cloud-mode) below says. **Nothing runs it for you.** `nx upgrade`, `nx doctor`, `nx init`, `nx self`, the hooks and the daemons never call it; a test fails on a Python import, a subprocess command line, or a hook or script line under the repository's code directories that would (it cannot see a command assembled at run time).

There is no automatic backup; this file is the only copy besides the live database. Copy it to another disk or machine.

It dumps with the bundled Postgres binaries the engine runs (`NEXUS_PG_BIN`, then the extracted bundle; `.exe` on Windows; never a host Postgres) against the running local cluster, as the cluster's superuser with the password in `pg_credentials`. The snapshot is online and consistent, and holds every tenant. The engine keeps serving. The bundle is built without zlib, so **the dump is not compressed**: expect a file about the size of the database.

- `--to PATH`: where to write the dump. The default is `~/nexus-backups/nexus-<UTC yyyymmddThhmmssZ>.dump`, outside the engine's data directory on purpose. The file is created owner-only (on Windows with an owner-only ACL, through the helper the credentials files use); a parent directory it creates is owner-only on macOS and Linux, and on Windows takes the parent folder's ACL. **An existing file is refused, never overwritten**, and the bytes there stay as they were. The dump goes to a `.partial` file beside the destination and is checked with the bundled `pg_restore -l`, then moved into place; a failure, a file that does not verify, Ctrl-C, SIGTERM or SIGHUP removes it. An unwritable or too-long destination is a one-line refusal.
- Output: first the database's size on disk (tables, indexes and bloat; indexes are not dumped, so the file can be smaller or larger), then the bytes written and the rate through the shared step reporter (redrawn on a terminal, plain lines every 30 s otherwise). It warns, and carries on, if the destination disk has less free space than the database occupies. `pg_dump` waits at most 60 s for a table lock; when it gives up, the verb fails saying something holds locks, most likely a schema migration, and to run it again afterwards. At the end it prints the path, the size, the exact restore commands for this machine, and the runbook's path in the repository.
- Manifest: beside the dump, `<file>.manifest.json` (owner-only): the dump's SHA-256 and size, the snapshot time, the cluster's system identifier and PostgreSQL major, the engine version (when one can be read), the role names and every table's row count, counted in the snapshot `pg_dump` dumps. Keep it beside the dump. A manifest that cannot be made fails the backup, and neither file is left. [The runbook](operations/backup-restore.md#taking-a-backup) says what checks a dump against it.
- Refusals (exit 1, nothing written): no `pg_credentials` (run `nx init`); Postgres not accepting connections (start it with `nx daemon service start`); a bundle without `pg_dump`, `pg_restore` or `psql`; an existing destination or manifest.

There is no `nx restore` of a whole local database: a restore over a live database is destructive. (`nx backup restore FILE` is the cloud-tenant verb; see below.) [docs/operations/backup-restore.md](operations/backup-restore.md) is the runbook: back the live database up first, stop the engine, `pg_restore` into a fresh database with the bundled binaries (macOS, Linux and Windows commands), check for connections, swap names in one transaction, start the engine, and how to undo. It says what each step overwrites (only the last, the optional drop of the replaced database, deletes anything), and that the restore rebuilds every index without progress and that the first boot after restoring an older backup runs migrations; neither should be interrupted.

### nx backup: cloud mode

In managed mode `nx backup` opens an export session on the engine (RDR-248) and pulls every data and derived table of the token's own tenant, page by page, from one consistent snapshot, into `~/nexus-backups/nexus-<tenant>-<UTC yyyymmddThhmmssZ>.nxtenant` (or `--to PATH`; created owner-only, an existing file refused, the bytes there untouched). It needs a tenant or data token (the operator's root token is refused) and an engine that has the export routes (0.1.191 or later); an older engine is refused before any session opens, naming that version (and noting that the public edge must relay `tenant_export_supported` on `/version`). The export format is read from the session header, not from `/version`. Each page is checked against the engine's SHA-256 and row count and asked for again from the same key when it fails (five tries, 1, 2, 4 and 8 s apart); an engine that answers busy is waited on for its `Retry-After`, up to about two minutes per request, without using the tries; a token that expires mid-run is refreshed and the same page asked for again; a session the engine forgot starts over (twice at most), and one past the engine's 60-minute limit fails naming it; when the tries run out the session is closed, the partial file removed, and the verb says to run it again. Ctrl-C, SIGTERM and SIGHUP remove the partial file and then send a best-effort DELETE. The finished file is checked from disk before it is moved into place. The run prints size and time, rows by class, how many sensitive documents the file holds, what the file leaves out (tuples and their claims, in-flight PDF and re-embed jobs, session scratch, operational logs), and the only-copy sentence.

- `--check FILE`: verify a `.nxtenant` file offline (no engine, no token, either mode): frame structure, every page's SHA-256 and row count, each table's count and SHA-256 against the trailer, and the whole file's SHA-256; then print the header (tenant, engine version, export format, schema changeset count, snapshot time) and every table. A damaged file is refused naming the table (exit 1). `--check` and `--to` together are a usage error.

### nx backup restore

```
nx backup restore FILE
```

Loads a `.nxtenant` file (nexus-csayy.6, RDR-248) into the token's own tenant, which must be empty. It needs a **tenant or data token**; the operator's (root) token is refused with 403 `import_scope_forbidden`, and the verb says what to use instead. On the managed service that is the `service_token` the operator issued for a fresh tenant. A **local engine** serves the same routes, but a local install holds only the supervisor's operator token, so the verb mints a four-hour token for the `default` tenant (the install's own, which must be empty) through the token route `nx service token issue` uses, and sends that; the operator token never goes to an import route. A token exported as `NX_SERVICE_TOKEN` that is not the supervisor's is used as it is (for another tenant), and if the mint fails the verb says to issue one by hand: `nx service token issue --tenant <tenant>`, then `export NX_SERVICE_TOKEN=<that token>` (a local install reads its token from that variable; `nx config set service_token` applies only when a `service_url` is set). The minted token is revoked when the verb ends. A file whose collections use a Voyage model is refused at the open, naming the model, by an engine that holds no Voyage key (`NX_VOYAGE_API_KEY`); a keyed engine whose `NX_EMBED_PROFILE` is `bge` opens a cloud file and fails its load on the profile rows instead (runbook step 1). The engine must report `tenant_import_supported` on `/version`; an older engine is refused before anything is sent, naming the release that has the routes (0.1.192 or later).

What it does, in order:

- **Verifies the whole file first**, as `--check` does (every page's SHA-256 and row count, every table against the trailer, the whole file). A file that fails is refused with the table named, and the engine is never sent a byte.
- **Opens a session** with the file's header, the SHA-256 of the header frame (which the engine's restore marker names) and the page bytes' total. The engine refuses, before any upload and naming what failed, a tenant that is not empty (when the marker shows this very file is already in the tenant, the message says so), a file the engine cannot load, a missing `embedding_models` row, a file past its size cap, and a tenant that already has a session. A session left by a killed earlier run is deleted once through the route of its kind (import or export) and the open repeated. An import is deleted only when its state was read as staging or already ended (or the engine says it is gone); one that is loading or verifying, or whose state could not be read, is left alone and the verb says so, because deleting a loading import cancels the load.
- **Uploads** every table the engine will load, in the order it names. Each exported page is cut at row boundaries into parts of at most the engine's part size (8 MiB), each a whole binary COPY stream with its own SHA-256 header, numbered from 0 within the table. The open declares the bytes the engine will stage (the page bodies plus each part's COPY header and trailer), and a part that would pass the engine's staged cap is not sent. A part that fails on the wire, with a 5xx or with a hash refusal is sent again (five tries, 1, 2, 4 and 8 s apart); `part_in_flight` waits the engine's `Retry-After` on its own budget (two minutes per request); `part_already_staged` means the part is in and counts as sent. Each table is closed with the trailer's row count, which the engine checks against what it staged. A failure at this stage deletes the staged session and says to run again.
- **Commits, then waits.** A `restore_busy` answer (another restore is loading on the engine) keeps the upload staged and the commit is sent again every 60 s until the engine closes the session at its bound. The status is then read every 2 s until `committed` or `failed`, reading the body of every answer (a 200 can carry `failed: <reason>`). After a lost connection the verb reads the status again. After "no such session" (an engine restart), and after ANY `failed` answer that follows a commit attempt, it reads `GET /v1/tenant/import-marker` and reports the restore committed **only when the marker names this file**; a marker that is absent or names another file means the load rolled back. A 404 that is not "no such session", an error after the first commit attempt (a token refused mid-poll), a status that cannot be read to the end of the engine's load bound, and a load the engine still reports as running past it are all an **unknown outcome**: the verb says a load may be running or may have committed, exits 1, and leaves the load alone. Ctrl-C and the like never cancel a load that may be running.
- **Prints** the rows loaded by class, the rows the engine had already written for the tenant (kept, not loaded again), the derived tables and retired columns it skipped, the soft-reference columns with their remapped, passed-through and negated counts, the rows dropped (centroids whose topic was gone), and the engine's notes, including the changeset-count difference when the file came from another engine release.

Ids are assigned afresh in the tenant, so a restored row refers to its restored neighbours and not to the old tenant's ids. The load is one transaction: it all lands or none of it does. Do not use the tenant until the verb reports the outcome, because a write during the upload makes the engine refuse the load. The runbook for the operator's side is [docs/operations/backup-restore.md](operations/backup-restore.md#cloud-tenant-backups-managed-mode).

## nx uninstall

First-class agent teardown (RDR-165). See
[docs/operations/agent-lifecycle.md](operations/agent-lifecycle.md) for the full
install → upgrade → uninstall lifecycle map. Cleanly removes nexus, auto-detecting
and handling BOTH install shapes — each branch is a no-op when its target is absent:

- **Local service**: stops the engine-service + Postgres stack
  (`nx daemon service stop --with-pg`), removes the OS
  autostart unit (a leftover pre-service T2 unit included), and clears the first-run marker. It then stops the background
  workers the service stop leaves running, before anything is removed: every
  aspect worker named by its lease, a detached `nx taxonomy label` run named by
  `deferred_labeling.pid`, and the MinerU server when `mineru.pid` shows nexus
  started it (`nx mineru stop`). Each recorded pid is signalled only while its
  live command line is still that worker; MCP servers belong to Claude sessions
  and are never stopped.
- **Windows user PATH**: removes the `<tools>\bin` entry (and the `<tools>\current\bin` one that
  earlier installs added) that
  `nx self install` added to `HKCU\Environment` `Path`, keeping every other
  entry (unexpanded `%VAR%` entries included) and the value's registry type, and
  broadcasts the change as the install did. Unconditional, like the two steps
  below. On macOS and Linux `nx self install` edits no PATH and no shell rc file,
  so there is nothing to revert.
- **Managed-only client**: clears the managed endpoint config
  (`service_url` + `service_token` + `mint_token` + `mint_tenant`) from `config.yml`. Skips service-stop (no
  local service) and never touches the remote tenant's data.
- **Cross-process data-token leases** (nexus-9c7t9): removes every
  `data_token_lease.*` file under `nexus_config_dir()` unconditionally —
  mode-agnostic (a `mint_token` credential can be configured in either
  local or managed mode), not gated on `--remove-data`.
- **User-level beads PRIME.md** (nexus-cnzei.8): removes the machine-wide
  `PRIME.md` at `nexus.beads_prime.user_prime_path()`, but ONLY when it is
  still exactly what conexus installed (its marker's recorded body hash
  still matches). A hand-edited or otherwise user-authored file at that
  path is left in place and reported, never destroyed. Mode-agnostic and
  unconditional, like the data-token lease sweep, and independent of
  `--remove-data`.

```
nx uninstall                  # DRY RUN (default): preview what would be removed
nx uninstall --yes            # Perform the teardown
nx uninstall --yes --remove-data   # ALSO wipe the local data dir (notes + index) and model cache
```

| Flag | Description |
|------|-------------|
| `--yes` | Perform the teardown. Without it, `nx uninstall` only previews (dry-run default). |
| `--remove-data` | Also wipe the local nexus data dir (notes + search index) and the model cache `~/.cache/nexus` (`%USERPROFILE%\.cache\nexus` on Windows; the ONNX models, MinerU's pipeline weights under `mineru/` (about 1.26 GB), the engine's DJL tokenizer library under `djl/` in releases after 7.74.0, the ONNX Runtime native libraries the engine extracts once under `ort_native/`, and MinerU scratch output). The cache goes only after the service stack is confirmed stopped; a model root you set with `NX_ONNX_MODEL_DIR`, or a native-library root you set with `NX_ORT_NATIVE_DIR`, outside it is kept and named. On Windows, in releases after 7.74.0, it also removes the `onnxruntime-java<n>` directories the engine's last run left in the temp directory (`TMP`, else `TEMP`; normally `%TEMP%`), again only after the confirmed stop and only by the predicate the engine's own boot sweep uses, narrowed to names that are `onnxruntime-java` plus digits (a real directory of regular files, old enough, whose loaded libraries delete); a directory in use or too recent is left and named. `~/.djl.ai/tokenizers`, where engine starts up to 7.74.0 extracted the tokenizer library, is DJL's shared default cache: it is reported and never removed. Irreversible; only acts with `--yes`. **Does NOT touch a managed/remote tenant's data.** |

**Managed env override:** if `NX_SERVICE_URL` / `NX_SERVICE_TOKEN` are exported in
your shell (not just `config.yml`), `nx uninstall` clears `config.yml` and warns
you to `unset` the shell export — it cannot unset the parent shell itself.

---

## nx console

Embedded web UI with two panels, Threads and Health. `/` redirects to `/threads`.

```
nx console [--port PORT] [--host HOST]
```

Starts a foreground FastAPI/uvicorn server. The PID file is written to `~/.config/nexus/console.<project>.pid` and removed on exit.

**Threads** (`/threads`) is a board of every Claude session's open threads. It reads two sources: T2 project `threads`, one entry per session (the entry title is the session name), and the live beads labelled `needs-sam` (`bd list --status open,in_progress,blocked`, run from the directory the console was started in; if `bd` is missing or fails, the panel says so in one line). An entry looks like:

```
## Prose editor, Phase 2
ref: RDR-221, nexus-ger02.8
state: two of four documents edited
waiting_on: none
needs_sam: none
```

A `#`, `##` or `###` heading starts a thread; fields before any heading belong to a thread named for the session. Fields are `key: value`; `-`, space and `_` in a key are the same (`needs-sam`, `needs sam`, `Needs_Sam`), and a line that fits nothing is kept as a note. A line whose key mentions "sam" or "needs" is shown as an ask whatever its spelling. `identity:`, `session:` and `updated:` lines are ignored (the entry's first line, `identity: i<n>`, is the key every board reader finds the entry by, and an older `session:` line is read by nothing; the board does not show either): a session's age is the T2 entry's own write time, which every `memory_put` refreshes. The headline says "Nothing needs you" only when both sources were read and at least one session has reported; with a source down it says "At least N things need you" or "Can't tell what needs you right now". "Needs you" comes first: thread asks, then the `needs-sam` beads (a thread that lists a bead's id in `ref:` is shown on that bead's row, not twice). Below it are the session cards, newest first; a session whose entry is older than 24 hours is greyed with its age. The board prints "As of HH:MM" and reloads itself every 60 seconds.

**Health** (`/health`) shows T1 session leases, MinerU, the catalog cache, the index log, the aspect queue and the `nx doctor` checks.

| Flag | Description |
|------|-------------|
| `--port PORT` | Port for the console server (default: 8765) |
| `--host HOST` | Host to bind to (default: `127.0.0.1`) |

---

## nx brief

Reference context that SessionStart does not inject, on demand. SessionStart prints the T1 contract, the threads due, one identity-notes line, a warning when T2 is unreachable, `bd prime` where the beads plugin is off, and one index line naming the one topic left. The `brief` MCP tool returns the same text. The topics `memory`, `beads`, `caps`, `map` and `rdr` were removed (nexus-hczdo). Use these instead: `bd ready` lists ready beads, `memory_search` and `memory_get` read T2 notes, `nx context show` prints the topic map that `nx context refresh` builds, the index in the RDR folder's `README.md` lists the RDRs, and the MCP tools' own descriptions and `nx --help` list what nexus can do.

```
nx brief [TOPIC]
```

With no `TOPIC`, prints the topics and what each holds. A removed topic is a usage error naming the topics that are left.

| Topic | Prints |
|-------|--------|
| `me` | This seat's startup note: the entry titled `startup` in the identity's own project (`identity/<id>`), printed as data for you to read and decide on. Nothing executes it. Says so in one line when the session has no identity or the note does not exist; for a note that does not exist, a seat is told the `nx memory put --mine` command, and any other caller is given the identity guard's own reason for refusing it that write (an ephemeral and a delegated identity get different wording, and a lookup the engine did not answer prints a "could not confirm" line); if the lookup itself fails the line carries a neutral hint |

A topic that cannot be produced prints one line saying why on stderr and exits 1. Every call appends one JSON line (`ts`, `event` of `brief_load`, `topic`, `ok`, `bytes`, `source`, `session_id`, `repo`) to `<config>/logs/brief.log`, and every SessionStart appends one `session_start` line (`ts`, `session_id`, `repo`, `source`) to the same file: the denominator. Past 1 MB the file moves to `brief.log.1` (replacing an older one) and a new file starts; two processes crossing the cap together can lose or duplicate a line, which a usage count tolerates.

**The 30-day review** (2026-12-20) found memory, beads, caps, map and rdr loaded by one session on one day, and they were removed; the usage record stays so the same count can be run on `me`.

---

## nx context

Project context cache for agent cold-start acceleration. Generates a compact topic map (~200 tokens) from taxonomy data and caches it. The SubagentStart hook adds the cache to a subagent's start (`nexus.hooks.subagent_start`); SessionStart does not print it and only checks its age. `nx context show` prints it.

```
nx context refresh
nx context show
```

| Subcommand | Description |
|------------|-------------|
| `refresh` | Regenerate the L1 context cache from current taxonomy topics |
| `show` | Display the current cached context for the current repo. Prints guidance if no cache exists |

**`refresh` flags:**

| Flag | Description |
|------|-------------|
| `--global` | Generate a single global cache (all collections) instead of per-repo |

The per-repo cache is stored at `~/.config/nexus/context/<repo>-<hash>.txt`. The global cache (via `--global`) is at `~/.config/nexus/context_l1.txt`. `nx context show` and the SessionStart hygiene check resolve the per-repo path first, falling back to the global file; the SubagentStart hook no longer falls back to it (`nexus.hooks.subagent_start`) and reads only the per-repo cache. The cache is automatically regenerated after `nx taxonomy discover` and `nx index repo`.

---

## nx mineru

MinerU server lifecycle management for PDF extraction. MinerU ships with PDF support, the `pdf` extra (nexus-2k66t.4.2): `nx mineru start` installs it on first use like any PDF command (exit 69/75/70 when it cannot); `stop` and `status` need no stack.

MinerU also **auto-starts on demand** (nexus-1qdb9): when the PDF pipeline
routes a document to MinerU and no server is running, it spawns one
automatically — race-free across concurrent indexing runs — and waits up to
two minutes for it to come healthy. The model weights are fetched before the
server is spawned, as a visible step of the PDF command that needed them (see
PDF Extraction Backends above), so a first start no longer downloads from inside
the page budget; if the server is still warming up, the current document falls back
to the in-process extractor and the warmed server handles later ones — the
warm-up wait is a shared budget, so a slow first start never stalls each
document in a batch. If the spawned process dies immediately (for example
the configured port is already in use), the pipeline falls back right away
and points you at the `mineru_server` child log. Set
`pdf.mineru_autostart: false` in `config.yml` — or
`NX_MINERU_AUTOSTART=0` / `false` / `no` / `off` (any other non-empty
value force-enables, overriding config) — if you manage the server
out-of-band; the same switch also disables the automatic crash-restart
during extraction. An explicit non-local `pdf.mineru_server_url` is never
shadowed by a local spawn, and `nx mineru start` (the explicit verb) is
never gated.

**Upgrades do not start MinerU.** The post-upgrade process sweep only
*cycles* a MinerU server it finds running (so a stale binary is replaced);
a server that was not running at upgrade time stays absent — by design,
since the on-demand spawn above covers first use. The trade-off is that the
first post-upgrade PDF extraction pays the full cold start (model warm-up,
possibly a model download). Run `nx mineru start` after an upgrade if you
want the server warm before the first extraction touches it.

### nx mineru start

```
nx mineru start [--port PORT]
```

Start a persistent `mineru-api` FastAPI process for PDF extraction. Stores PID file at `~/.config/nexus/mineru.pid`.

| Flag | Description |
|------|-------------|
| `--port PORT` | Port for mineru-api (default: 0 = auto-assign) |

### nx mineru stop

```
nx mineru stop [--force]
```

| Flag | Description |
|------|-------------|
| `--force` | Clear the PID file even when the server cannot be stopped from here (it runs in another PID namespace that shares the config directory, or its process could not be identified). Nothing is signalled for such a server |

Stop the running MinerU server: SIGTERM, then SIGKILL after 10s, sent to
the PID file's whole process group — MinerU's multiprocessing workers and
their `resource_tracker` children need the signal too, or POSIX semaphores
leak into the global namespace (nexus-ze2a). The PID is judged before it
is signalled (nexus-5yrob): a PID file left by an unclean death can name a
PID the OS has since reused for something else, so `stop` re-checks the
live command line first and refuses to signal it if it is no longer a
`mineru-api` (the stale PID file is removed instead). When the command
line cannot be read at all — a `ps` timeout reads the same as a vanished
process — `stop` signals nothing and keeps the PID file rather than risk
orphaning a server that is still ours; re-run `nx mineru stop`, or signal
the group yourself.

The PID file records the PID namespace it was written from (`pid_ns`, Linux),
as the service leases do (nexus-dyfsw). A file from another namespace that
shares the config directory (a container sharing `HOME`) names a PID that
means nothing here, so it is never signalled and is judged by its server: a
`/health` body that carries the MinerU counters (`processing_tasks` and
`queued_tasks`), or a `started_at` under 120 s old (the server may still be
loading models). Such a server that is up makes `stop` exit 1 and keep the
file, and `nx mineru start` report it running instead of starting a second
one; `nx mineru stop --force` clears the record. A file from this namespace, or
one with no `pid_ns`, is judged by PID alone, whatever answers on its port.

A foreign server counts as alive only when its recorded port is reachable from
the reader at `127.0.0.1`, as in a shared network namespace. A container on the
default Docker bridge network is not covered: its port is not reachable from the
host, so the file it wrote is alive for 120 s after `started_at` and stale after
that, and `nx mineru start` can then start a second server.

### nx mineru status

```
nx mineru status
```

Show server status: running/stopped, PID, port, and the processing, queued and completed task counts. Removes stale PID file if the server process is no longer running.

A 200 from `/health` is not taken as health (nexus-x3m8e). The command prints `UNHEALTHY` with each fault and exits 1 when the server's working directory is gone, when its interpreter, executable or output directory no longer exists, when no POSIX semaphore can be created (the remedy names `/dev/shm` on Linux and `kern.posix.sem.max` on macOS), or when at least 3 recent tasks failed and at least 90% of the finished ones did. A server that does not answer, or answers with another status, also exits 1.

## nx tenant

Tenant provisioning for the RDR-152 storage service (bead nexus-gmiaf.32.3). Requires `NX_SERVICE_PORT` and `NX_SERVICE_TOKEN` (the bootstrap credential the storage-service supervisor publishes). All SQL runs in the Java service; the CLI is a thin client.

### nx tenant create

```
nx tenant create NAME
```

Create tenant `NAME` and mint its first bound service token. The token is printed **once** (store it immediately); only its hash is kept server-side. The name `*` is reserved for the bootstrap token and is rejected.

## nx tuple

The RDR-205 Linda tuple space: a coordination primitive over Postgres for cross-agent/cross-instance state (mailboxes, boards, work queues). Every subcommand calls through `HttpTupleStore` over `/v1/tuples`; requires `NX_SERVICE_PORT` / `NX_SERVICE_TOKEN`. A *subspace* (e.g. `mailbox/agent-7`) resolves to a registered template (`nx tuple templates`), which pins which `--key`/`--dim` fields it accepts.

### nx tuple out

```
nx tuple out SUBSPACE [--key KEY=VALUE ...] [--dim KEY=VALUE ...] [--body TEXT] [--nonce TEXT] [--ttl-seconds N]
```

Write a tuple into `SUBSPACE`. Idempotent by construction: the tuple id is derived from the template's `id_from` fields only (never the insert time), so a retry lands on the same tuple. Prints the tuple id (lowercase hex).

The tuple space is a coordination and metadata store, not a value store: `--body` is at most 4096 bytes UTF-8 (a template may set a lower cap), a `--key`/`--dim` value at most 256 bytes, `SUBSPACE` at most 256 bytes, `--nonce` at most 128 bytes — refused as `TooLarge` over the limit, never echoing the oversized value. Longer content goes in T2 (`nx memory put`) or T3 (`nx store put`), with the tuple carrying a reference.

| Flag | Description |
|------|-------------|
| `--key KEY=VALUE` | A pinned key field (repeatable; every key the template requires) |
| `--dim KEY=VALUE` | A dimension field (repeatable) |
| `--body TEXT` | Tuple payload — a short message or signal, at most 4096 bytes UTF-8 (see above) |
| `--nonce TEXT` | Caller-minted nonce, for templates whose `id_from` includes it |
| `--ttl-seconds N` | Explicit TTL, capped at the template's retention ceiling (`TtlTooLong` if it isn't) |

An ack of a develop red is the one write whose `from` is not the caller's to choose: a `kind=ack` row on a `board/ci/<topic>--owner` subspace is stamped with the caller's own identity id (the token record's, as `nx group` reads it) whatever `--dim from=` said (one info line logs the replaced value), and refused when the process holds no identity (`nx identity show` says whether it does). The MCP `tuple_out` tool does the same, and so does an `ack` whose reply is such a row. The stamp is a hint: the engine counts the row's sender-session stamp, and from engine 0.1.200 stamps `from` itself as the identity that session maps to. `nx ci ack` is the verb that posts one.

### nx tuple rd

```
nx tuple rd SUBSPACE [--pattern KEY=VALUE ...] [-n N] [--since CREATED_AT,ID] [--all | --newest] [--max-rows N] [--timeout-s SECONDS] [--json]
```

Non-destructive read from `SUBSPACE`. Matches on equality over whatever subset of the pinned keys `--pattern` supplies (an empty pattern reads the whole subspace); returns dead-lettered rows too (dead-lettering is a claim state, not an exclusion). A probe by default (`--timeout-s 0`, never blocks); parks up to `--timeout-s` seconds when nothing matches immediately. The engine caps this at 25 seconds by default: a `--timeout-s` at the cap returns the probe result at expiry like any other park, but a `--timeout-s` ABOVE the cap is refused outright as `TimeoutTooLong`, never silently clamped. A wait of minutes is a LOOP of parked calls at or under the cap, not one long park.

| Flag | Description |
|------|-------------|
| `--pattern KEY=VALUE` | A key-equality filter (repeatable; subset match) |
| `-n N` | Max rows to return (default 1). One engine read returns at most 300; with `--newest`, how many of the newest rows to keep |
| `--since CREATED_AT,ID` | Start after this cursor, the one a truncation note prints. Both halves are required |
| `--all` | Page through every matching row, oldest first, up to `--max-rows` (`-n` is ignored) |
| `--newest` | Return the newest `-n` rows instead of the oldest, by one descending engine read (an engine without it is paged oldest-first up to `--max-rows`) |
| `--max-rows N` | Hard bound on rows read by `--all`, and by `--newest` against an engine without descending reads (default 10000) |
| `--timeout-s SECONDS` | Seconds to park when nothing matches immediately; 0 (default) never blocks |
| `--json` | Output as a JSON array |

Rows come back OLDEST first. A plain read returns one page; when more rows exist past it, a line on stderr beginning `nx tuple rd: truncated` says more may exist and names the `--since` cursor for the next page. `--all` prints the same marker when it stops at `--max-rows` with rows left. `--newest` asks the engine for a descending read (nexus-kp5q3), so it returns the real newest rows whatever the subspace size; asking for more than the engine's read cap (300 by default) returns the newest cap-many rows with the marker and a note naming the cap, exit 0. Only against an engine that predates the read does it page oldest-first, print the marker at `--max-rows` and exit 3, since the rows it printed are not the newest. Stdout stays a JSON array under `--json` either way (nexus-sh1ea). Each row prints `sender_session` (text and JSON) when the engine sent the key: the session the engine recorded for the write, null when it recorded none, absent from an engine at v0.1.162 or earlier. It is the raw stamp, with no `unverified`/`unattested` mark; the drain hook and the channel apply those (see [Tuple Space](tuple-space.md)). Each row also prints `announced_at` and `announce_count`, the row's mailbox announce budget (the same fields the MCP `tuple_rd` and `tuple_in` tools return; GitHub #1567).

### nx tuple in

```
nx tuple in SUBSPACE --pattern KEY=VALUE ... --claimant ID --lease-s N [--timeout-s SECONDS] [--json]
```

Destructive (claiming) read from `SUBSPACE`. Unlike `rd`, every key the template declares must be pinned in `--pattern` (no subset match) and dead-lettered rows are never returned. A probe by default (`--timeout-s 0`); prints the claimed tuple and its claim id, or exits 1 with "No matching tuple." on a probe miss. `--timeout-s` above the engine's 25-second default cap is refused as `TimeoutTooLong` rather than clamped — loop the call at or under the cap for a wait of minutes. Ack or nack the claim with `nx tuple ack`/`nx tuple nack` — the row stays claimed (and unavailable to others) until then or until the lease lapses.

| Flag | Description |
|------|-------------|
| `--pattern KEY=VALUE` | Every pinned key the template declares, exact match (repeatable, required) |
| `--claimant ID` | This caller's identity (required) |
| `--lease-s N` | Claim lease length: refused above the template's `max_lease_seconds`, clipped to the row's remaining TTL (required) |
| `--timeout-s SECONDS` | Seconds to park when nothing matches immediately; 0 (default) never blocks |
| `--json` | Output as JSON |

### nx tuple ack

```
nx tuple ack CLAIM_ID --claimant ID [--reply-subspace SUBSPACE] [--reply-key KEY=VALUE ...] [--reply-dim KEY=VALUE ...] [--reply-body TEXT] [--reply-ttl-seconds N]
```

Consume a claimed tuple. The row is invisible to `rd`/`in` after this, except when an `out --mode replace` rewrote it while it was claimed: then the ack does not consume it. The row returns to available with the new body, attempts unchanged, and the claim log records the transition as `ack_dirty` (RDR-235 E4).

With `--reply-subspace`, the engine writes a reply into that subspace in the same transaction that consumes the claim (RDR-206), and the confirmation gains a `reply_id=` line carrying the reply's tuple id. Without any `--reply-*` flag the confirmation is unchanged. `--reply-subspace` must resolve to a `keys+nonce` template — a keys-only target (e.g. `lock/<resource>`) is refused as `SchemaViolation` before the transaction opens, so the request is left still claimed and still ackable. There is no `--reply-nonce` flag: the engine sets the reply's nonce itself, to the request's tuple id. Every other `--reply-*` flag requires `--reply-subspace`; using one without it is a usage error, not a silently dropped flag. Same size limits as `out` apply to the reply and are refused as `TooLarge` before the transaction opens, leaving the request still claimed: `--reply-body` at most 4096 bytes UTF-8, `--reply-subspace` at most 256, a `--reply-key`/`--reply-dim` value at most 256.

| Flag | Description |
|------|-------------|
| `--claimant ID` | Must match the identity that made the claim (required) |
| `--reply-subspace SUBSPACE` | Write a reply into this subspace as part of the ack's own transaction |
| `--reply-key KEY=VALUE` | A pinned key field for the reply (repeatable; requires `--reply-subspace`) |
| `--reply-dim KEY=VALUE` | A dimension field for the reply (repeatable; requires `--reply-subspace`) |
| `--reply-body TEXT` | Reply payload — a short message or signal, at most 4096 bytes UTF-8 (requires `--reply-subspace`) |
| `--reply-ttl-seconds N` | Explicit TTL for the reply, capped at its template's retention ceiling (requires `--reply-subspace`) |

### nx tuple nack

```
nx tuple nack CLAIM_ID --claimant ID
```

Release a claim back to available. Counts an attempt toward the template's `max_attempts` (dead-lettered at the cap).

| Flag | Description |
|------|-------------|
| `--claimant ID` | Must match the identity that made the claim (required) |

### nx tuple renew

```
nx tuple renew --claim-id ID --claimant ID --lease-s N
```

Extend a live claim held by `--claimant` before its lease lapses (RDR-206). Prints the engine's new `lease_until` — never a locally computed one, because a duration inside the template's `max_lease_seconds` cap can still be silently clipped to the tuple's own expiry. A `--lease-s` above the cap is refused as `LeaseTooLong`, not capped. Refused on a lapsed claim as `ClaimNotFound` rather than resurrecting it, and on a claim held by another claimant as `ClaimOwnership`. Never touches `attempts`, and writes one claim-log row with transition `renew`.

| Flag | Description |
|------|-------------|
| `--claim-id ID` | The claim id returned by `nx tuple in` (required) |
| `--claimant ID` | Must match the identity that made the claim (required) |
| `--lease-s N` | New lease length from now, refused above the template's `max_lease_seconds` and silently clipped to the tuple's own expiry (required) |

### nx tuple release

```
nx tuple release CLAIM_ID --claimant ID
```

End a live claim WITHOUT counting an attempt (`release`, RDR-211): a hand-back that is not a failure. Use `nx tuple nack` instead when the work genuinely failed and should count toward the template's `max_attempts`. Refused on a lapsed claim as `ClaimNotFound` rather than resurrecting it, and on a claim held by another claimant as `ClaimOwnership` — the same two refusals `renew` raises.

| Flag | Description |
|------|-------------|
| `--claimant ID` | Must match the identity that made the claim (required) |

### nx tuple templates

```
nx tuple templates [--json]
```

The boot-loaded template registry: digest, source directories, and the registered template names. `digest` changes whenever a template file changes.

| Flag | Description |
|------|-------------|
| `--json` | Output as JSON |

### nx tuple dictionary

```
nx tuple dictionary [NAME] [--json]
```

The tuple-space dictionary (RDR-239): what each template is for. With no `NAME`, every template: its name with the one-line `summary` of its doc block, then a totals line over its live census (`subspaces`, `available`, `claimed`, `consumed`, `dead`), from one listing of every subspace grouped by template. Subspaces that outlived their template (the engine names no template for them, or one the registry no longer holds) are not left out: a final `(no template)` entry shows their totals line, and appears only when there are such rows. With `NAME`, the template's doc (`summary`, `writers`, `readers`, `fields`, `body`, `example`, `see_also`; only the parts it declares) and a census table with a row per concrete subspace under that template: `available`, `claimed`, `consumed`, `dead` and `newest_created_at`. The census reads `nx tuple list`, so a take-enabled template such as `queue/<name>` shows its acked rows under `consumed`.

`NAME` is a template name (`'board/ci/<topic>'`; quote it, because the shell reads `<` as a redirection) or a concrete subspace (`board/ci/example-branch`), which resolves to its template. Resolution order: a registry template of exactly that name; else the template the engine names on the census row of exactly that subspace; else the client's literal-before-pattern match against the registry (a `<param>` segment matches one segment). A `NAME` nothing resolves is an error naming the argument (`NAME 'x' matches no template; run 'nx tuple dictionary' to list them`, exit 1).

The doc is requested with `?doc=1` and is served only then. An engine that predates the dictionary serves no doc for any template: the doc part prints `engine predates the dictionary`, the census still shows, and the exit status is 0 (with no `NAME`, the line is printed once after the list). When other templates carry a doc and the named one does not (a template loaded from `NX_TUPLE_TEMPLATE_DIR` whose doc the engine dropped), the doc part prints `this template has no doc block` instead.

| Flag | Description |
|------|-------------|
| `--json` | With `NAME`: `{"template": "<name>", "doc": {...} or null, "census": [{"subspace", "available", "claimed", "consumed", "dead", "newest_created_at"}, ...]}`; `doc` is `null` when the engine serves none. With no `NAME`: a list of those same objects, one per template, its `census` the rows of the subspaces that resolve to it, then, only when some census row resolves to no registered template, a final `{"template": null, "doc": null, "census": [...]}` holding those rows |

The `tuple_registry` MCP tool takes the same switch as `doc` (default false) and returns each template's doc block as the engine serves it.

### nx tuple list

```
nx tuple list [--prefix PREFIX] [--limit N] [--after CURSOR] [--json]
```

Concrete tuple subspaces that exist, optionally filtered to those starting with `--prefix`. Each row reports `total`/`available`/`claimed`/`lapsed`/`dead`/`consumed`/`expired_unpurged` (`lapsed` is the part of `claimed` whose lease has passed on the engine's clock). Unpaged by default — every matching subspace, exactly as before this paging addition (bead nexus-xapt8). With `--limit`, a truncated page prints a `next: --after=<cursor>` hint line (under `--json`, the array's last element is `{"next_cursor": "..."}` instead); pass that cursor back as `--after` to continue. Results are always ordered by subspace name.

| Flag | Description |
|------|-------------|
| `--prefix PREFIX` | Filter to subspaces starting with this prefix |
| `--limit N` | Page size; omitted returns every matching subspace unpaged |
| `--after CURSOR` | Subspace-name cursor from a prior truncated page |
| `--json` | Output as a JSON array |

### nx tuple stats

```
nx tuple stats SUBSPACE [--json]
```

The census for one subspace: `total`, `available`, `claimed`, `lapsed`, `dead`, `consumed`, `expired_unpurged`, `oldest_created_at`, `newest_created_at`.

| Flag | Description |
|------|-------------|
| `--json` | Output as JSON |

### nx tuple wait

```
nx tuple wait [--session SESSION_ID] [--timeout-s SECONDS] [--max-parks N] [--force] [--json]
```

The channel-free push path (RDR-233) for a Claude Code session launched without `--channels`, such as the Claude Desktop Code tab, where the channel below never arrives. Run it as a background task (`run_in_background`): it parks on the bound identity's `mailbox/<identity id>` (RDR-253 Phase 2: mail goes to the identity, never to a session id) and the board topics it subscribed with `tuple_subscribe`, and exits as soon as a row arrives that the session did not write itself. That exit re-invokes the idle session. It prints the channel's own notice for each row (subspace, tuple id, how to claim or read it, sender label), never a tuple body, then a line saying to run it again. The SessionStart line tells a session without the channel to do exactly this.

Delivery position is the engine's: each row is announced to this waiter once (a per-subscriber stamp under `wait:<session id>`, apart from the channel's), and only while it is claimable, so mail the drain hook already consumed never wakes the session and re-arming never repeats a row. A board topic starts at its subscribe time. A newer `nx tuple wait` for the same session replaces an older one. Board subscriptions are re-read from T1 between parks; when T1 is unreachable it waits on the mailbox alone and says so on stderr.

Exits 0 when rows arrived, when a newer waiter replaced it, when the session's binding changed (`/clear`, or a switch to another identity), when the `claude` process exited, or when `--max-parks` empty parks ran out; 4 when the `claude` command line carries a conexus channel flag (the channel already pushes; `--force` overrides); 5 when the engine does not honour the per-subscriber announce; 1 when the engine refuses the wait or stays unreachable for six parks in a row (a failed park is retried after 5, 10, 20, 40 and 60 s, since any exit wakes the session).

In a permission mode that prompts before Bash, allow it with `Bash(nx tuple wait:*)` in `permissions.allow` (`~/.claude/settings.json`), or every arm and re-arm is a prompt.

| Flag | Description |
|------|-------------|
| `--session SESSION_ID` | Watch the mailbox of the identity this session is bound to. Default: the identity this process is bound to (its token file). Required when the process holds no identity; a session bound to none has no mailbox and is refused |
| `--timeout-s SECONDS` | Seconds per engine park (default 25); liveness and subscriptions are re-checked between parks |
| `--max-parks N` | Give up after N empty parks (default: wait until something arrives) |
| `--force` | Run even where the channel launch flag is present; for a flagged session whose channel never registers (plugin not on the channel allowlist, channels disabled by the organisation) |
| `--json` | Print `{reason, notices, rerun, hint}` as JSON: `rerun` is true only when rows were delivered, and `hint` is the line text mode prints (run it again, or do not) |

A session launched with the channel needs no CLI verb (RDR-211 nexus-rplay.14
deleted the prior CLI ping-then-pull watcher outright): its own nexus MCP
server pushes its identity's mailbox over the Claude Code channel
automatically, once the session is bound, with no subscribe call needed.
`nx tuple directory` and the `directory/<name>` name lease were removed in 8.6
(RDR-253 Phase 2): a peer reaches a session by its identity id or its seat's
name (`mailbox_send` resolves the name through `alias/<name>`), never by its
`ListAgents` name or session id. See
[Tuple space § Push delivery](tuple-space.md#push-delivery-rdr-211-the-channel).

## nx identity

Session identity (RDR-253, Step 4). A **seat** is a long-lived identity such as `marginalia`: created once, held by one Claude process at a time, and bound by a launch that names it (`NX_SEAT`, or a `-n` that exactly matches the seat). A launch that names no seat gets an **ephemeral** identity that can be promoted to a seat. A `claude -p` child started by the `nx` operator dispatcher gets a **delegated** identity of its own. Every subcommand calls the engine's `/v1/identity` routes with the tenant credential `nx` already resolves; a refusal prints the engine's code and reason and exits 1.

### nx identity create

```
nx identity create NAME [--created-by sam|restart]
```

Create the seat `NAME`: unheld, generation 0, with a live alias. Names that look like identity ids (`i<digits>`) are reserved.

| Flag | Description |
|------|-------------|
| `--created-by sam\|restart` | Who made the seat (default `sam`). `scripts/claude-restart-sessions` passes `restart` |

### nx identity show

```
nx identity show [SEAT] [--session ID] [--json]
nx identity show --all
```

Show an identity: its alias, kind, state, liveness, current generation, holder (pid and host), the holder's client version and the five most recent binding rows. `SEAT` is a seat name or an id (`i7`); with neither argument it is the identity of the Claude session the command runs under.

`--all` lists every binding held on this host, each with its client version, and then the live Claude processes here that have no binding (read from the registry files and checked against the process table; a `claude -p` child, entrypoint `sdk-cli`, is left out because its binding is its dispatcher's, and so is a registry file whose pid now belongs to another process). RDR-253's Phase 2 gate reads this list. The engine has no route that lists unheld seats, so an identity with no holder on this host does not appear. A lapsed holder already recorded gone is listed too, marked "recorded gone".

| Flag | Description |
|------|-------------|
| `--all` | Bindings on this host plus live Claude processes with none. Takes no other argument |
| `--session ID` | Show the identity a Claude session id belongs to (the session index) |
| `--json` | Print the engine's identity record as JSON instead of text |

### nx identity alive

```
nx identity alive [TARGET]
```

Run the holder check and report gone holders to the engine's `gone` route, as the SessionStart sweep does. `TARGET` is a seat name, an id or a pid on this host. With no argument every binding on this host is checked, skipping the caller's own process; a delegated identity is judged by its dispatcher's pid and start time, since it has no registry file. A holder on another host is judged by its lease alone, never by this command.

### nx identity claim

```
nx identity claim SEAT --take-over
```

Supersede `SEAT`'s current holder with the Claude session this command runs under: that process is bound as a new generation and its token file is written, and the identity it held before is closed (`end` for an ephemeral, `release` for a seat). Refused when the nearest Claude ancestor is not an interactive session (its registry `entrypoint` must be `cli` or `claude-desktop`; a `claude -p` child is `sdk-cli`), when the seat's holder is an ancestor of this process, and when there is no Claude ancestor with a registry file (a plain shell).

A seat is bound with the `start` event and printed as `claimed` when nobody holds it (`unheld` or `ended`), when its holder is gone (the engine recorded it gone, or the holder check on this host finds it gone, as after a crash or a power outage), when it lapsed on another host and its 10-minute reservation has passed, or when this session's own process already holds it. Any other held seat is taken over with `takeover` and printed as `took over`. A data-scoped credential, such as a Claude Desktop session's, may send `start` but not `takeover`, so it can claim a seat in the first group while it runs, and taking over any other needs the tenant credential.

| Flag | Description |
|------|-------------|
| `--take-over` | Required. Confirms superseding the holder |

### nx identity renew

```
nx identity renew
```

Get the Claude session this command runs under a fresh identity token, one that has expired included. The token lives an hour and the session's MCP server refreshes it; after the engine was unreachable past its life, or a long sleep, the server cannot refresh it and instead binds the identity again from the same Claude process, within a minute of the engine answering. `renew` does the same at once, for a person who will not wait or a session whose server is not running. Run it inside the session, from its Bash tool or as `! nx identity renew`. The `nx` commands and MCP tools name this command when they refuse for a lapsed token: a write the engine refuses for want of a token, a mailbox claim included, and a command that would otherwise only say the process holds no identity, which says whose token expired. The hook that drains mail into a prompt does not. A refusal in a shell with no Claude process, a delegated child or a Codex server does not name it, since `renew` cannot help there.

It keeps the identity and its generation, writes the new token into the session's token file, and prints the identity, generation and expiry (never the token). Exit 1, with nothing bound in its place, from a plain shell; from a delegated `claude -p` child (`NX_IDENTITY_TOKEN` is set; its identity lasts only its dispatch, so renew the dispatching session and dispatch again); when this Claude process has no token file; when the identity was released, ended or taken over; when another Claude process resumed this session id; and when the engine does not answer.

The resumed-session case is a limit the server's own re-bind has too: the second process moves the engine's session index, and the engine then refuses the holder's re-bind although it still holds the identity. `/clear` in the session binds it again, and so does `/resume` of an earlier session of the same process. Resuming the same session id does not.

### nx identity release

```
nx identity release SEAT
```

Free `SEAT` whose holder is gone. It carries none of the take-over guards, binds nothing and runs from a plain shell. For a holder on this host it runs the holder check and is refused while the holder runs or cannot be judged; for a holder on another host it is refused while the lease is live, and allowed once a lapsed lease's 10-minute reservation has passed. A seat nobody holds is reported as such and left alone. It needs the tenant credential: with a data-scoped one (cloud mode with no static service token) it is refused before any call, since the engine never lets that credential free a seat. Once the holder is gone, `nx identity claim SEAT --take-over` in a Claude session claims the seat, and exiting that session frees it.

### nx identity rename

```
nx identity rename [--token-file FILE] OLD NEW
```

Rename the seat `OLD` (a name or an id) to `NEW`. The old name keeps resolving for 7 days with a notice naming the new one, then is refused; a retired name is never reissued, so a rename cannot be undone (renaming back is `name_taken`). The seat's threads entry is retitled in the same call. Claude Code's `/rename` changes only the display name. In cloud mode (the data credential, no static service token) a session renames only its own seat, with its own live identity token: run inside that session it sends the session's own token, and `--token-file FILE` names the token file of the session that holds the seat, for a terminal that is not that session. Any other seat, or one nobody holds, needs the tenant credential, which ignores `--token-file`. An engine that predates this answers `renaming a seat from a session needs a newer engine in cloud mode`.

### nx identity promote

```
nx identity promote [--token-file FILE] IDENTITY NAME
```

Make the ephemeral identity `IDENTITY` a seat named `NAME`. Its binding, scratch and board entry stay. In cloud mode (the data credential, no static service token) the engine admits the promote only on the identity token of `IDENTITY` itself: run inside that session it sends the session's own token, and `--token-file FILE` names the token file of a session that is not the caller (the restart script passes `~/.config/nexus/identity/<pid>.<startedAt>.token` of the session it restarts). A tenant credential ignores both. An engine older than 0.1.197 answers `seats need engine 0.1.197 in cloud mode`. `nx identity create` follows the same rule and needs a live identity of its own in cloud mode. `NAME` may not look like an id (`i<digits>`). The board entry is moved to the title `NAME` by the engine, in the promote's own transaction, so it works from any shell and from the restart script; the limit that it worked only inside the session that owns the entry is gone from engine 0.1.198 on. An entry already titled `NAME` is never overwritten: the promote still succeeds, the entry keeps its title, and the command says so. Against an older engine the client retitles on a best-effort basis, only inside the owning session (the engine lets only that session write the entry); run anywhere else the entry keeps its old title and readers still find it by its `identity:` line.

### nx identity may-stop

```
nx identity may-stop --kind worktree|tmux|watcher|wait|remote-run|agent --ref REF
```

The check before removing a worktree or killing a tmux server (RDR-253 Step 6). Exit 0 when no live identity other than the caller owns the resource; otherwise exit 3, naming the owner. Ownership is read from the work rows (`nx identity work register`) and liveness from the same holder check `nx identity alive` runs; a name pattern, a process listing or the directory's contents decide nothing. An owner whose holder is gone, ended, released or unknown to the engine is not alive: its `running` row is stale and ignored. A holder that cannot be judged counts as alive. A `done` row never blocks, and a resource no row names is unowned (said so, exit 0). An engine that does not answer is an error: the check fails closed. **Exit status:** 0 no live owner (or unowned); 3 a live identity owns it; 1 any other failure (the engine does not answer, nothing resolves). A script keys on the status, never the text, and treats any nonzero status as "do not stop it". A worktree's `REF` is resolved to its real path, on every `work` verb as well, so a trailing slash, a relative path or a symlinked prefix finds the same row. A caller with no readable identity (none bound, or its token expired) is told it cannot tell whether it is the owner.

### nx identity work

```
nx identity work register --kind KIND --ref REF
nx identity work done --kind KIND --ref REF [--identity ID]
nx identity work forget --kind KIND --ref REF [--identity ID]
nx identity work list [SEAT] [--session ID] [--running] [--reap] [--json]
nx identity work owners --kind KIND --ref REF
nx identity work run --kind KIND --ref REF -- COMMAND [ARGS...]
```

Background work this session's identity owns (RDR-253 Step 6): `worktree` (the absolute path), `tmux` (the `-L` socket name), `watcher`, `wait`, `remote-run` and `agent` (a dispatched agent, ref `agent:<agent id>`). `remote-run` was `labrun`: the old `--kind labrun` still works as a hidden alias that prints one deprecation line on stderr and is removed in the second client release after the one that first ships `--kind remote-run`; the engine keeps storing the kind as `labrun`, so rows written before the rename read as before. Text output (`list`, `register`, `done`, `forget`, `owners`, `may-stop`) shows `remote-run`; `list --json` carries the stored `labrun` in `kind`, which scripts such as the restart script match. A work row is a label, not a fenced write: a lab run on another host has no token file. An identity holds at most 200 rows (`409 work_limit`; a registrar with time first forgets the identity's own `done` rows, its worktree rows whose directory is gone, its waits for an earlier session and its running rows that read stale, and retries once; the SubagentStart hook never purges and is refused instead). The `agent` kind needs engine `identity-005`: an older engine (0.1.198) answers `400 bad_kind`, which a hook logs once per process and ignores, so agent rows begin with the engine release, not the client release.

- `register` writes the caller's row in state `running`; `done` marks it finished (for work with no row it is a no-op that says so); `forget` drops it. `done` and `forget` take `--identity ID`, the id `register` printed, for a process that has lost its session (a lab-remote whose shell ended before the run did is reparented and holds no identity, so its plain `done` changes nothing). A process with no identity registers nothing and exits 0, so a skill or script that labels its work never fails over the label. The creator registers and the same party ends it: the `git-worktrees` skill for a worktree (the `finishing-branch` skill marks it done after removing it), `nx tuple wait` and `nx ci wait` (kind `wait`, ref `ci:<branch>@<sha>`) for their waits, `run` for a command, `lab-remote` for its `remote-run` row (ref `<host>:<pid>:<started>`), and the SubagentStart and SubagentStop hooks for a dispatched agent (the stop removes the row; a `done` row per dispatch would fill the limit). A wait you start by hand is `nx identity work register --kind wait --ref WHAT` and `nx identity work done --kind wait --ref WHAT`; with no process behind it, it is judged by the ghost and 12-hour rules below.
- `run` registers the work, runs `COMMAND` with this process's streams, marks it `done` when it exits and exits with the command's status (128 plus the signal for a signalled child). SIGTERM and SIGHUP sent to `run` are forwarded to the command, and the row is then marked done. SIGINT is not forwarded: a terminal's Ctrl-C already reaches the command through its process group, and `run` ignores it so it can mark the row done after the command ends. Every part of the label is best effort: an engine that cannot be reached, a refusal or an unexpected answer is logged and the command still runs. A lab run from a session is `nx identity work run --kind remote-run --ref LABEL -- lab-remote ...`.
- `list` shows one identity's rows: `SEAT` (a name or an id), `--session ID`, or the caller's own. **A `running` row is stale** when its identity is not alive, when it is a worktree whose directory is gone, when it is a `wait` named by a session id (a UUID) the identity no longer holds, or, for a `wait`, `remote-run`, `agent` or `watcher`, on the first of three witnesses: (1) its process is gone or was replaced, read from a ref of the form `<host>:<pid>:<started>` or from the owner record a long-lived registrar writes under the identity directory (`work-owners/`); (2) it was last written before the current holder started (a restart with the work in flight never ends it); (3) nobody has written it for 12 hours. A stale row is marked, with its reason, and `--running` drops it. `--json` prints `{identity, alive, work: [{kind, ref, state, updated_at, stale, why}]}` (`why` only on a stale row). `--reap` first closes each running row whose work has ended, the way its registrar would have (an `agent` row is forgotten, any other is marked `done`; the witnesses are in the next item). The closed rows are printed as `closed` lines and, under `--json`, as `reaped: [{kind, ref, why, closed}]`; a reap that fails is reported as `reap_error` and the rows are listed anyway.
- **Rows end with their work.** Each registrar writes the end itself: the SubagentStop hook forgets an agent's row, retrying once on a 5 s bound when the first 2 s call fails; `nx ci wait`, `nx tuple wait` and `run` mark theirs done on exit, also with one retry; when their registration failed as far as they know (a write that timed out may still have landed), they forget the row instead. An end that still does not write is logged (`subagent_work_stop_failed` in hook.log, `identity_work_finish_failed`); a process with no identity registered nothing and ends nothing, silently. The backstop is the reap. Every SessionStart of a session that holds its own identity starts a detached child that reaps it (`NX_WORK_REAP_DISABLED=1` turns it off), and the restart's gate reaps before it counts. SessionStart also starts a second detached child that reports this host's gone holders and cleans their local files (`NX_IDENTITY_SWEEP_DISABLED=1` turns it off, which also stops its cleanup of local token, pending and temp files). A compaction start under a data credential with no token file starts no such child, so it skips that cleanup too. Each child's own output goes to `logs/work_reap.crash.log` or `logs/identity_sweep.crash.log`. The reap closes a `wait`, `remote-run`, `agent` or `watcher` row on one of the witnesses above (a wait for an earlier session only when no running process vouches for it), and an agent row also when a transcript records the agent's end in a task notification (its `enqueue` entry) written after the row: the holder session's own, or for an agent the current one does not settle, the other transcripts of its project directory changed since the row was written (an agent that ended before a `/clear`); a `worktree` or `tmux` row, and a row whose only fault is that its identity is not alive, are never closed. Each reap logs `identity_work_reaped` with a count: a count above zero is a lead to an end that did not write, or to work that was in flight across a restart.
- `owners` lists every identity that registered a resource and whether each owner's holder is alive.

The restart script's `--status` table and the readiness ask list each target's running work, stale rows included and marked `(stale)` (not the session's own standing mail wait). A session that replies ready while a running `wait`, `watcher`, `remote-run` or `agent` row of its live identity is listed, and not stale, is not counted ready, the same as one whose process table still shows a background task (Sam, 2026-11-19); a stale row is listed and never blocks. The restart's own gate reads with `--reap`, so a row whose work has ended is closed (and logged) before it is counted; `--status`, `--dry-run` and the ask only read. A read that times out at 5 s is retried once at 30 s (the first `nx` after `--nx` reinstalled the client starts cold). A work list that still cannot be read holds that one session back from the batch, named with the reason (a timeout, an `nx` exit and its message, unreadable JSON); the other sessions restart. A batch made only of such sessions is refused, and `--force` restarts every session it names. A `worktree` or `tmux` row outlives the session and never blocks; the session's own standing mail wait is meant to run and is left out. Every gate decision (not a `--dry-run`, and not the second call after `--nx` installed) appends one JSON line per session (round, session, ready, blockers, work, stale rows) to `restart-ready-rounds.jsonl` beside the script's log; that is all the journal records.

### nx identity purge

```
nx identity purge IDENTITY --operator
```

Remove the fenced state of `IDENTITY` (board entry, mailbox, scratch, memberships). Refused for a live or unheld identity and for a lapsed one with no recorded `gone`; allowed when it has ended, or lapsed with its holder recorded gone. The engine audit-logs it with the caller. The engine's purge does not remove T2 notes, and a seat's `identity/<id>` notes (its `startup` note) are permanent, so they stay. When the identity is a seat the command reads that project and prints `notes in identity/i12 stay (the purge does not remove them): startup; list them with: nx memory list -p identity/i12`; if the read fails it says the notes stay and how to list them. The read waits a few seconds at most and the purge is never undone by it.

| Flag | Description |
|------|-------------|
| `--operator` | Required. Confirms the operator override |

## nx group

Groups (RDR-252): a named set of seats that answers a board topic, with one leader. A group is an engine record (`/v1/group`), not a tuple; its members are the memberships RDR-253 keeps on each identity. `form` makes the caller's identity the leader, and every write is fenced by an identity token (the leader's for the record, the member's for a membership), so the verbs run in a Claude session or a Bash child of one. Only `override` takes no token. A refusal prints the engine's code and reason and exits 1. Group names and topic names follow the engine's address pattern: a letter or digit, then letters, digits, `.`, `_` and `-`, at most 64; a topic name has no `--`.

An MCP server reads the identity's memberships once, when it starts, to decide which group-gated auras to load. `join` and `leave` therefore say that the server must reconnect (`/mcp`, or restart the session).

### nx group form

```
nx group form NAME --serves TOPIC [--serves TOPIC ...] [--purpose TEXT] [--ends UTC|open]
              [--ack-deadline MINUTES] [--ack-deadline-for TOPIC=MINUTES ...] [--requested-by WHO]
```

Form `NAME` with the caller as leader, and write the leader's membership in the same call. The caller must hold a live, leased seat. A disbanded name is re-formed by the same call (by its former leader while that one is live, else by any live, leased seat). One live group serves a topic: a second is refused (`topic_served`).

| Flag | Description |
|------|-------------|
| `--serves TOPIC` | Required, repeatable. A board topic base name the group answers, such as `nexus-develop` (it covers `--done`, `--push` and `--owner`) |
| `--purpose TEXT` | What the group is for |
| `--ends UTC\|open` | When the group ends: a UTC instant in the future, such as `2026-12-01T00:00:00Z`, or `open` |
| `--ack-deadline MINUTES` | Default acknowledgement deadline, 5 to 240. The engine's default is 20 |
| `--ack-deadline-for TOPIC=MINUTES` | Deadline for one served topic, 5 to 240; repeatable. The topic must be in `--serves` |
| `--requested-by WHO` | Who asked for the group; default the caller's identity id |

### nx group set

```
nx group set NAME [--leader SEAT] [--ack-deadline MINUTES] [--ack-deadline-for TOPIC=MINUTES ...]
                  [--ends UTC|open] [--serves TOPIC ...]
```

Change `NAME` in place; only its leader may. Only the fields given are sent, and at least one is required. `--leader` takes a seat name or an identity id; the new leader must already be a member and a live, leased seat. `--ack-deadline-for` is merged into the stored per-topic deadlines (the engine replaces the whole map, so the command reads the record first). `--serves` replaces the list; removing a topic removes its deadline.

### nx group disband

```
nx group disband NAME
```

End `NAME` now. `ended_at` is set once and every membership is removed, the leader's included; the record stays as history, and the name can be formed again. Only the leader may.

### nx group override

```
nx group override NAME --leader SEAT
nx group override NAME --disband
```

The operator override, for a leader that cannot write: it uses the tenant credential and sends no identity token. Exactly one of the two flags. The engine allows it only while the stored leader is `ended`, `unheld`, `lapsed` with its holder recorded gone, gone from the table, or `live` with an `unleased` binding, and refuses it while the leader is live (`leader_not_overridable`). A new leader must be a member and a live, leased seat. The change is written to the engine's audit log.

| Flag | Description |
|------|-------------|
| `--leader SEAT` | A seat name or identity id to lead the group |
| `--disband` | End the group |

### nx group join

```
nx group join NAME
```

Join `NAME` as a member, as the caller's own identity. Only a seat joins: an ephemeral or delegated identity is refused. A group already held is left alone, so a leader keeps its role. The command prints that the MCP server must reconnect before group-gated auras load.

### nx group leave

```
nx group leave NAME
```

Leave `NAME`. The current leader is refused (`leader_cannot_leave`): hand the group on with `nx group set --leader`, or disband it. Leaving a group never joined changes nothing and says so. The command prints that the MCP server must reconnect.

### nx group list

```
nx group list NAME [--json]
```

The record of `NAME` (serves, deadlines, `ends`, whether it is live or disbanded), its leader, and its members in join order by alias, each with its role and its RDR-253 state: `unheld`, `live`, `lapsed`, `ended`, or `unleased` (a live binding whose MCP server cannot renew, so the engine cannot say whether its holder is alive).

| Flag | Description |
|------|-------------|
| `--json` | Print the record and the members as JSON |

### nx group ack-times

```
nx group ack-times NAME [--json]
```

The calibration read for `NAME`'s acknowledgement deadline: per red on the topics the group serves, the sha, when its first owner row's episode began (`episode_at`), the time of the counting acknowledgement and the minutes between, with the number of hand-ons (a hand-off or an escalation). A hand-off or an escalation row carries a new `episode_at` from the engine, but it continues the open red: it is one red, and the minutes run from the first row's `episode_at`. It reads `board/ci/<topic>--owner` and counts an ack the way the engine does: the `kind=ack` row's sender-session stamp is mapped through the identity service's session index (`GET /v1/identity/sessions/<id>`, a delegated child's session to its parent, read from the answer or the child's identity record) and must name the owner at that time, for a red tip (the `sha` of an owner row, not a `suspects` entry). Only owner and clear rows the engine wrote (`from=engine`, no sender stamp, a readable body for an owner row) make or end a red. `from` is a label (the caller's identity id from this client on, anything typed before) and is never read: an ack with no sender-session stamp (a tenant credential holds no session), or whose stamp maps to no identity, counts for nobody, as it does in the engine, whatever `from` says. Such an ack on a red tip inside the red is counted as ignored: `ignored_acks` per red in `--json` (up to the counting ack), and one note on standard error (`N acks on red tips carried no session stamp the engine maps; they did not count`), never in the minutes. It tells an owner who was too slow from an owner whose ack the engine could not see. The cheap checks (an owner, a red tip) come before any lookup, and each key is asked once. A lookup the service answers with its own "unknown session" (404 `unknown_session`) is final. Anything else is counted per ack and noted once on standard error (`N acks could not be resolved; counts may be low`) and not remembered, so a transient error cannot turn an ack into no ack for the rest of the run: a failed or refused call, a 404 from an engine with no such route, a stamp that is not a session id, an engine or host with no session route to ask, and a delegated child whose parent the credential cannot read (the engine-side fix is `parent` in the session route's answer). A red with no counting ack prints `no ack`. The read pages until the board has no more rows and stops at 10,000 rows per topic, saying so on standard error. The text form prints one summary line (reds, acknowledged reds, median and longest minutes) and then one line per red, naming the acknowledging owner by the alias the engine stamped on its owner row (engine 0.1.198 on), else by its id.

| Flag | Description |
|------|-------------|
| `--json` | Print the reds as JSON (`topic`, `sha`, `episode_at`, `reason`, `owner`, `owner_alias`, `handoffs`, `acked_at`, `acked_by`, `acked_by_alias`, `minutes`, `cleared_at`, `disclaims`: each `{at, from, sha, note}` of the `nx ci ack --not-mine` rows posted while the red was open); each alias is null when the owner row carries none |

## nx service

Storage-service administration.

### nx service probe

```
nx service probe [--url URL]
```

Probe a managed nexus service for reachability and version compatibility. `--url` defaults to `NX_SERVICE_URL` (or the `service_url` credential). Reports the endpoint, `release_version`, `app_version`, and embedding mode; exits non-zero when the service is unreachable.

### nx service token issue

```
nx service token issue --tenant TENANT [--label LABEL] [--ttl SECONDS] [--scope tenant|mint|mint-locked|board-ci|board-read]
```

Issue a new bearer token bound to `TENANT`. Printed once; only the hash is stored. `--ttl` sets an optional lifetime in seconds (default: no expiry). A token bound to a tenant ignores the client `X-Nexus-Tenant` header; the tenant comes from the token.

`--scope` (nexus-868dq / conexus RDR-005): default `tenant` (ordinary bearer). `mint` issues a **data-token mint credential** — it may ONLY call `POST /v1/data-tokens/mint` (minting short-TTL per-tenant data tokens, cross-tenant allowed, rate-limited) and is rejected on every admin and data route. `mint-locked` (nexus-xidcq / RDR-005 2a; requires engine-service ≥ 0.1.36) is the tenant-locked variant: identical surface confinement, but it may mint ONLY for its own bound tenant — a cross-tenant mint attempt gets a 403 (and does not consume rate-limit budget). Prefer `mint-locked` when a tenant self-custodies its mint credential; `mint` (cross-tenant) is the control-plane/edge shape. Issuing either mint scope requires the operator (root) bearer. `board-ci` (nexus-r3ur5; requires engine-service ≥ 0.1.134) is a **CI board-post-only credential**: it may ONLY call `POST /v1/tuples/out`, and only to write the `board/ci/<topic>` template — every other route, method, and tuples op (including `rd`/`in`/`registry`) gets a 403. It replaces a tenant-scope token (full corpus read/write/delete) sitting in a public repo's CI or a public Lambda: a leaked board-ci token's blast radius is "post CI status to one subspace", not the whole tenant. Issuing it does NOT require the operator bearer — like a plain `tenant` token, the operator may issue it for any tenant, and a tenant token may issue it for its OWN tenant only; it may not issue anything itself (rejected on the entire admin surface, same as `mint`/`mint-locked`/`data`) and cannot mint data tokens. `board-read` (nexus-kp0xx; requires an engine-service tag carrying `service-tokens-008`, newer than 0.1.207; see `docs/wire-contract-pending.md`) is a **read-only board credential**: it may ONLY `GET /v1/memory/list`, `/v1/memory/get` and `/v1/memory/all`, and only for the project `threads` (the board) or `asks` (the ask answer records), given once as a query parameter; and (RDR-264, an engine-service tag carrying the board write notices) it may `POST /v1/tuples/rd` and `/v1/tuples/wait` with no query string, on the subspaces `notice/memory/threads` and `notice/memory/asks` (a `keys_pattern` is absent, `{}` or exactly `{"project": <that project>}`) and, since RDR-265, `session/state` (any `keys_pattern`, or none), and on no other subspace; a `wait` spec may not carry `announce`. It holds at most two parked calls at a time (a third gets 429 `BoardReadParkCap`). Any other method, route, project or subspace, a request with no project or with the project repeated, and a `get` by `id` all get a 403 whose body names the scope. It is the credential for a panel that runs `nx ask list --json` and must not be able to write. Issuing and rotating it follow `board-ci`: the operator may issue it for any tenant, a tenant token for its OWN tenant only, and a `board-read` bearer may not issue anything. The token is for the tenant it was issued for: it reads that tenant's rows only. To use it, export `NX_SERVICE_URL=<engine url>` and `NX_SERVICE_TOKEN=<the board-read token>`; on a machine that holds only that token, `nx ask list --json` and `nx ask show` work, and a command the engine refuses for this token (a write such as `nx ask answer` or `nx memory put`, or a read of another project) stops with the engine's refusal text and a note that the command needs a read-write token. A `board-read` read never records an access: `/get` for this token leaves the row's `access_count` and `last_accessed` alone (`/all` and `/list` never record one for any caller), so the credential writes nothing. Before rolling the engine back below the tag that carries `service-tokens-008`, revoke every `board-read` token: an older engine does not know the scope and reads a leftover row as an unrestricted tenant token. A collector that calls the engine directly sends `Authorization: Bearer <token>`. `data` tokens are never issued here — only minted by the endpoint; `root` is never issuable. Revoking a mint credential (`nx service token revoke`) stops its mints immediately; outstanding data tokens drain on their own TTL (≤ 3600s ceiling, `NX_DATA_TOKEN_TTL_CEILING_SECONDS`).

The issue response (and the CLI output, a `Scope: <scope>` line above the printed token) now names the scope the minted token actually carries.

### nx service token rotate

```
nx service token rotate --tenant TENANT [--grace SECONDS] [--scope tenant|mint|mint-locked|board-ci|board-read]
```

Rotate `TENANT`'s tokens with zero downtime: issue a new token and set the previous live tokens to expire after the grace window (`--grace`, service default 300s), so both are valid during the overlap. Running clients pick up the new token by rediscovering the lease the storage-service supervisor publishes; no restart and no 401s during the window. The rotate response (and the CLI output) now names the replacement token's `Scope:`.

**`--scope`** (nexus-r3ur5 rotate-scope-collapse fix, requires an engine-service tag carrying it — see `docs/wire-contract-pending.md`): rotate only the tenant's tokens of THAT scope, leaving its other-scoped tokens untouched — a tenant holding both a `tenant`-scope and a `board-ci`-scope token can rotate the `board-ci` one alone with `--scope board-ci`. Without `--scope`: if the tenant's live tokens span exactly one scope (the common case), rotation behaves as before, carrying that scope. If the tenant holds live tokens of **more than one scope**, rotation is **refused with a clean error naming the scopes present** and asking for an explicit `--scope` — nothing is expired or minted. This replaces an earlier behavior (fixed as a ship-blocker before nexus-r3ur5's board-ci scope reached any tenant) that silently collapsed a mixed-scope tenant's rotation to its OLDEST token's scope: rotating a tenant holding both a `board-ci` token and an older `tenant`-scope token would grace-expire the `board-ci` credential and hand back a full tenant-scope replacement, with only a server-side log line to notice by.

### nx service token revoke

```
nx service token revoke SELECTOR
```

Revoke a token by full hash or a unique hash prefix. Revocation is immediate on the storage service that handles the request (its auth cache is invalidated in-process). For any other reader, revocation propagates within the AuthFilter token-cache TTL bound (default 30s). Exits non-zero if no unique token matches.

### nx service token list

```
nx service token list [--tenant TENANT]
```

List service tokens: 12-char id prefix, tenant, status (`active`/`expired`/`revoked`), label, expiry, and revocation time. Never prints the raw token. Use the id prefix with `nx service token revoke`.

## nx tier-status

```
nx tier-status [--session SESSION_ID] [--last N] [--since ISO8601] [--json]
```

Audit tier-write activity (T1 scratch, T2 memory/plans, T3 store) for a session. Defaults to the current session (`NX_SESSION_ID`); `--last N` aggregates the most recent N sessions, `--since` bounds by timestamp (accepts `2026-08-01`, `2026-08-01T12:00:00`, or full offset forms; date-only means midnight UTC — nexus-spbay), `--json` emits structured output instead of the human table. Phase 1B (nexus-a52i).

In service mode the counts are read from the engine via `GET /v1/telemetry/tier_writes/query` (nexus-59wjj) — same filters as the verb takes. Requires an engine that carries the route; against an older engine (or an unreachable service) the command degrades to an honest "service-backed; read unavailable" message rather than reporting a false zero. The doctor tier-discipline check reads through the same route.

---

## nx answer-runs

```
nx answer-runs [--since ISO8601] [--limit N | --before-id N | --all] [--steps] [--include-failed] [--derive-budget] [--json]
```

Reads the `nx_answer_runs` telemetry table: every `nx_answer` MCP call
writes a row here via `POST /v1/telemetry/nx_answer_runs/record`, and until
`GET /v1/telemetry/nx_answer_runs/query` (nexus-eho3u) landed nothing ever
read one back — the ETL `import_nx_answer_run` path doesn't count, it only
writes in the other direction. Service-mode only; the table has no
session_id column, so unlike `nx tier-status` there is no per-session
default — `--since` bounds the window (accepts `2026-08-01`, `2026-08-01T12:00:00`, or full offset forms; date-only means midnight UTC — nexus-spbay), `--limit` caps the listed page
(default 20, does not affect the whole-set aggregates below), `--json`
emits structured output.

**Reading past the newest 300 runs (nexus-1ss4n).** The engine caps a page at
300 rows, so `--limit` alone only ever sees the newest 300 of a `--since`
window. `--before-id N` lists the runs with id below N, highest id first, and
`--all` pages the whole window for you, 300 rows per request, to its oldest
run (`--all` replaces `--limit` and cannot be combined with `--limit`,
`--before-id` or `--derive-budget`). To page by hand, start with a `--before-id`
above the newest id (or use `--all`), and take each next `--before-id` from the
smallest `id` of a page that was itself read with `--before-id`; an empty page is
the start of the window. Never take the cursor from an unbounded page: that page
is `created_at`-ordered, so its smallest `id` can sit above ids it did not list
and the walk would skip them. `--all` prints one progress line per page to
stderr, never stdout, so `--json` stays one clean document. Any read failure
under `--all` or `--before-id` (a transport error or HTTP 5xx on a page, a
cursor that does not advance, a row without an `id`) exits 1; only an unbounded
read keeps the exit-0 "service unreachable" message. When the `/version` probe
itself fails, the message says the probe failed, not that the engine lacks the
capability. Ids do not move while runs are recorded (a new run takes a higher id
than every cursor), so the pages neither skip nor repeat, which an offset could
not promise. Under `--before-id` and `--all` the rows are ordered by id; an
unbounded call keeps its `created_at` order (the two agree for runs the engine
stamped itself and can differ for imported ones). **The whole-set aggregates
below do not change meaning: they cover the whole `--since`-filtered set on
every page, never only the bounded window**, so a `--before-id` page reports the
same `total` as the first page, and `--json` echoes `before_id` (or `all: true`)
beside `since` and `limit` so a snapshot says which window its rows came from.
Paging needs an engine that advertises `nx_answer_runs_before_id_supported` on
`GET /version` (engine-service-v0.1.177 and later). Against an engine
without it, both flags refuse with exit 1 and a message naming the flag: an older engine ignores
the unknown `before_id` and would return the newest 300 again with HTTP 200. The
public cloud edge trims `/version` to an allowlist, so a cloud client also reads
the capability as absent, and refuses, until conexus lists
`nx_answer_runs_before_id_supported` (engine-release pre-tag check 3e). Python:
`HttpTelemetryStore.query_nx_answer_runs(before_id=N)` for one page and
`query_nx_answer_runs_all()` for the walk.

Reports, computed by the ENGINE over the WHOLE `--since`-filtered set
independent of `--limit`, **including degenerate and failed rows**: total
run count, oldest run timestamp, plan-match hit count vs. inline-planner
fallback count, average `duration_ms`/`cost_usd`, and a fixed-edge latency
histogram (`<5s`, `5s-30s`, `30s-2min`, `2min-5min`, `>5min` — the same
buckets as the production distribution `nx_answer`'s own docstring cites,
and the shape the shakedown playbook's §4.5 telemetry baseline snapshot
captures every run). The human output labels this block explicitly
(`engine aggregate: ALL rows incl. degenerate + failed, whole
--since-filtered set`) — see § Row split below for the
executed-ok-only counterpart, printed alongside it. Against an engine that
predates the route (or an unreachable service) the command degrades to an
honest "service-backed; read unavailable" message — a 404 is diagnosed as
version skew, any other HTTP status points at a live engine error, never a
silent "total: 0".

A "hit" is a row with a REAL matched plan (`plan_id` set and non-zero).
`plan_id = 0` is the synthetic ad-hoc `Match` sentinel every SUCCESSFUL
inline-planner run carries internally — not a matched plan — so it counts
toward `fallback`, and the per-row listing renders it `fallback` rather
than the misleading `plan=0`. (This per-row display convention is separate
from the `--steps` by-plan grouping key — see below.)

The run log's `plan_id` is the MATCHED plan only. A run that missed and grew
a plan shows `plan_id = 0` here, while the `nx_answer` `structured=True`
envelope for the same call carries the id of the plan it saved (0 when
no row was saved, for example ttl 0, a failed save, or a run that ended before a plan was grown). The two agree on a library match
and differ on a grown-on-miss run by design (nexus-wvz8i).

`created_at` is stamped by the ENGINE's clock, not this machine's. A run
recorded moments ago may not appear for a sub-second-precision `--since`
value if this machine's clock and the engine's have drifted by even a few
hundred milliseconds (observed non-hypothetically during development);
prefer cutoffs with real separation — minutes or more — from any write you
expect the read to see.

`--json` wraps the store's result in a query envelope —
`{since, limit, captured_at, ...}` — mirroring `nx tier-status --json`'s
`{scope, session_id, last_n, since, ...}` shape, so a caller diffing
successive §4.5 baseline snapshots can see the window and page size that
produced each one. `captured_at` is this process's own wall clock at
render time (display metadata only, never compared against a server
timestamp).

### Row split: executed-ok / executed-failed / handed-off / degenerate (RDR-196 .p1e, RDR-200)

Of the `--limit` rows actually listed (a PAGE-scoped diagnostic, DIFFERENT
from the whole-set engine block above — never mistake one for the other),
every run row is split four ways (the insufficient-evidence bucket below is
taken off first). Continuation REPORT rows are events, not runs, and land in
none of the four:

- **executed-ok** (`step_count > 0` and the run succeeded) — the default
  population for every `--steps` aggregate below and for the page-scoped
  `executed_ok_*` latency fields.
- **executed-failed** (`step_count > 0` but the run FAILED: `final_text`
  starts with `"Error:"`, or — only detectable with `--steps` — the last
  recorded step's `ok` is `false`). A run that completed real, billable
  steps and then failed is a genuinely different population from a
  success; conflating the two reproduces the exact 45x-wrong-latency
  mistake this arc exists to end (a prior cut of this command did exactly
  that — see the code-review finding on nexus-nyry9.11).
- **handed-off** (RDR-200, nexus-4e75w.5) — a continuation HANDOFF row: the
  run stopped at a cut and handed its reduction on, marked by a parseable
  `continuation_id` in its `final_text`. It is checked before `step_count`, so
  a handoff with no completed step (a cut at the first plan step) is
  handed-off, not degenerate. The report pairs each handoff with the report
  event the calling model posts afterwards (`continuation` in `--json`:
  handoff, reported and unreported counts and `unreported_rate`; an
  unreported handoff is not an abandoned one, since the mechanism cannot tell
  a reduction that never happened from one never reported) and carries
  `whole_set_continuation_caveat`, because the engine's whole-set aggregate
  does not separate these rows.
- **degenerate** (`step_count == 0`, or one of the well-formed classes named
  below at any step count) — further named by a read-time
  heuristic over `question`/`final_text`, never treated as a homogeneous
  "broken" bucket, since the nx-answer-degenerate-row-taxonomy census
  found 62% of a real degenerate population was the *benign* `redacted`
  class, not an error:
  - `redacted` — `trace=False` privacy opt-out (`final_text`/`question`
    == `"[redacted]"`).
  - `planner_error` — the inline-planner phase failed before any plan
    step ran.
  - `error` — a plan-execution or binding error before/without any
    completed step.
  - `other` — anything else (harness probes, unclassified rows).
  - `query_listing_reroute`, `empty_hydration` and `budget_warning_only`
    (nexus-x79ne) — three well-formed bodies that carry real steps but are
    empty by shape (a `query()` listing the plan was rerouted to, an empty
    hydration refusal, a body that holds only a budget warning). They divert a
    row to degenerate whatever its `step_count`.
  - `non_answer/<shape>` (nexus-90gyo / nexus-zy0kj) — reachable at ANY
    `step_count`, like the nexus-x79ne well-formed shapes: the run
    retrieved evidence but never reduced it. `<shape>` is one of
    `hydration_dump` (the body is a `store_get_many` payload),
    `extractions_only` (a bare `operator_extract` payload),
    `ranking_only`, `operator_payload` (filter, check, verify or groupby
    payload), `retrieval_only` (a search/query/traverse result payload),
    `listing`, `empty`, and, from RDR-232 Phase 3 (nexus-jypmj.3.3), `uncovered`
    (evidence was retrieved and neither supported nor contradicted any requested part) and `no_evidence`
    (nothing usable reached the reduction). A row
    written by a post-fix client carries the `[non-answer: <shape>]`
    notice as its `final_text` and is named by that prefix; a pre-fix row
    (the 2026-09-06 run 706 / plan 488 class) is named from its body by
    the same classifier `nx_answer` uses (`nexus.plans.answer_shape`).
    Before this class existed these rows counted as executed-ok and the
    plan-grow path saved them as successes.

- **insufficient-evidence** (RDR-232 Phase 3, nexus-jypmj.3.3) — a partial
  answer: `nx_answer` returned prose behind the `[insufficient-evidence: <n>
  unresolved]` notice (`answer_shape` `insufficient_evidence`). It is a success,
  not a failure, so it is taken off BEFORE the split above and is in none of
  executed-ok, executed-failed, handed-off or degenerate; it is therefore also
  outside the executed-ok latency block and the `--steps` aggregates. A row that
  carries a run summary is bucketed from it, for `trace=True` and `trace=False`
  alike: a successful `nx_answer` run whose summary has `coverage_partial` 1 (the
  summary records the state the call returned, so text that merely opens like the
  notice cannot override it, and a partial ledger on a run that did not succeed is
  not an insufficient-evidence result). A row without a summary (an engine that
  predates the `run_summary` column, or a row written before it) is bucketed from
  the notice at the start of its text when that text is visible (`trace=True`). A
  `trace=False` row without a run summary has nothing left to read: its text is
  `[redacted]`, so it stays redacted, is counted where it was before and is not
  recognizable as insufficient-evidence. The human report's `of the N row(s)
  shown` line counts the bucket as `insufficient-evidence N`.

**How a row's class was decided.** A run's `final_text` is stored
cut at 2000 characters, so a raw ids or extractions payload longer than that no
longer parses on read-back and the text-only heuristic counts it as an answer.
A client that records a run summary now classifies the FULL final text at write
time with the same classifier and records `final_chars` (the full length),
`answer_class` and `class_version` (the number of the classifier's rule) in the
summary; the reader takes that class when it is one of the classifier's known
names, and falls back to the heuristic on a row without one (a row written before
this change, or by an engine that does not keep the run summary). A `trace=False`
row takes its recorded class too, because the writer classified the real text
before it was redacted and records only the class name and the length; a
`trace=False` row with none recorded stays `redacted`. The report says how many
rows each way: `classified: N by recorded class (full final text), M by read-time
heuristic (stored text, cut at 2000 characters), K redacted with no recorded
class`. While any heuristic row is counted the degenerate counts are not exact,
and the report says so: a raw payload cut at 2000 characters reads as an answer on
those rows (a miss), and the empty-hydration phrase match can count a real answer
as degenerate on any row (an over-count; on a recorded row the phrase was matched
anywhere in the full text). So the counts are not a lower bound.

`--json` carries `executed_ok_count`, `executed_failed_count`,
`handed_off_count`, `continuation`, `whole_set_continuation_caveat`,
`degenerate_count`, `degenerate_breakdown: {class: count}`,
`classification_basis: {recorded: N, heuristic: M, redacted: K}`,
`degenerate_count_truncation_limited` (true while a heuristic row is counted),
`insufficient_evidence_count`, plus a
page-scoped, executed-ok-only latency view: `executed_ok_avg_duration_ms`
and `executed_ok_latency_buckets` (same fixed edges as the whole-set
`latency_buckets` above, computed client-side from just the executed-ok
rows shown).

`--include-failed` folds executed-failed rows into the `--steps`
breakdown population alongside executed-ok rows (default: executed-ok
only) — the default answers "what does a working run cost", the flag
answers "what did failures cost too". Degenerate rows are never eligible
either way — they carry no steps to aggregate.

### Per-step breakdown (`--steps`)

Also fetches each listed row's `steps` (`GET
.../nx_answer_runs/query?include_steps=true`, nexus-lme1s / RDR-196
.p1c-b) and renders, from the executed-ok rows by default (executed-ok +
executed-failed with `--include-failed`; see above):

- **by operator** and **by source** (`llm` | `sql` | `bundle`), stable
  `--json` keys per entry (consumed directly by RDR-196 .p2a/.p2c):
  `count`, `known_cost_count`, `unknown_cost_count`, `total_cost_usd`,
  `median_cost_usd`, `total_elapsed_ms`, `median_elapsed_ms`.
- **by plan** (keyed by `plan_id` as a string, or `"fallback"` for a
  genuine planner-error miss with no `plan_id` at all — `plan_id=0`, the
  ad-hoc inline-planner sentinel, gets its OWN `"0"` key, distinct from
  `"fallback"`): `run_count`, `median_cost_usd`, `median_elapsed_ms`. A run's
  elapsed time is the sum of its steps' `elapsed_ms` with the coverage assessment
  counted once: the assessment's calls run concurrently, each its own
  `operator_check` step past the plan's own steps, so a row whose run summary
  carries `coverage.assessment_latency_ms` counts those steps as `min(sum of their
  elapsed_ms, assessment_latency_ms)`, and a row without it keeps the plain sum
  (an upper bound). `by_operator` and `by_source` entries still report each
  call's own time. The key is the run log's matched plan, so a run that grew and saved a plan
  still lands under `"0"` even though its `nx_answer` envelope reported the
  saved id.
- **cost-consistency violations**: rows where a row's own `cost_usd`
  disagrees with `sum(steps.cost_usd)` beyond a relative epsilon (0.5%,
  sub-cent absolute floor — a literal to-the-cent tolerance is too loose
  for typical $0.0001-$0.05 per-call costs). Both unknown (`None`) agrees
  trivially; exactly one unknown never agrees. A run that took the inline
  planner (`plan_id` 0) also carries the planner dispatch's cost, which
  belongs to no step (nexus-jypmj.1.20): for those rows a run cost at or above
  the step sum agrees, and a known run cost agrees with no known step cost; a
  run cost below its steps is still flagged. The structured request extraction's
  call is part of the run's cost too (nexus-jypmj.9) and belongs to no step: a
  row whose run summary records an extraction cost agrees at the step sum plus that
  cost (exact, so an over-count is still flagged) or, for a row written by a release
  that left the call out of the run cost, at the step sum alone. A plan-miss run
  that stored its out-of-step share (`out_of_step_cost_usd`, nexus-jypmj.5; the inline
  planner call plus the request-extraction call, so a plan-match hit that made the
  extraction call has one too) is checked from both sides whatever its `plan_id`: its
  run cost must equal the step sum plus that share, so an over-count is flagged too,
  and the one-sided allowance and the run summary's extraction cost are not consulted.
  A row with no stored share (written before the field, by an older client, or read
  from an engine without the column) keeps the checks above. `by_plan` medians
  stay step sums, so they remain comparable with the predicted cost.

A step's `cost_usd` of `None` ("unknown", not a measured cost — see
`StepRecord`'s own docstring, `plans/runner.py`) is excluded from every
sum/median but its count is always shown, never silently folded into a
zero.

Against an engine that predates the `nx_answer_steps` read route, `--steps`
degrades honestly: the human output states "does not support
include_steps"; `--json`'s `step_breakdown` is exactly
`{"steps_supported": false}` — never an empty breakdown indistinguishable
from "no steps were ever recorded".

### Predicted vs actual cost (RDR-196 Phase 3 Step 1)

When `plan_match` returns more than one above-floor candidate, `nx_answer`
picks among the CONTIGUOUS PREFIX of candidates (matcher order, starting
from the top match) within `PLAN_CHOICE_CONFIDENCE_BAND` (a named
constant, `nexus.plans.cost_estimate`) of the best raw confidence by the
**lowest PREDICTED cost** — an estimate from the candidate's step shape
(`nexus.plans.cost_estimate.estimate_plan_cost`), not a recorded per-plan
median (nexus-nyry9.3's `.r3` census found zero plans with a rankable
recorded-run population — see the RDR for detail). The prefix stops
permanently at the first candidate outside the band even if a later one
would individually qualify, so cost-ranking can never reach past a
relevance demotion the matcher's own scope-fit re-ranking (RDR-091)
already made; ties within the prefix break by earlier matcher position,
never by confidence. Outside the prefix, confidence wins regardless of
predicted cost. This decision runs on EVERY plan-match hit, not only when
more than one candidate is returned (candidate_count=1 is the common
case today per nexus-nyry9.3's census) — every candidate considered, its
predicted `usd`/`ms`/`basis`, and which one was chosen are written to
`structlog` as a `nx_answer_plan_choice` event on every hit (tail
`~/.config/nexus/logs/mcp.log`), and to the `structured=True` envelope's
`plan_choice` field (`{candidates, candidate_count, chosen_plan_id,
predicted_cost_usd, basis}`; `None` on any path that never reaches Step
1's hit branch — force_dynamic, a plan-miss, or an error before Step 1).

The envelope's `chunks` list (id, chash, collection, distance per chunk) is
deduplicated by chunk id, keeping the first occurrence, so the order the plan's
steps returned them in survives, and capped at 50 entries (GH #1667; a plan
with several retrieval steps used to return every id once per step, which made
the reply tens of thousands of characters). `chunks_truncated` is always
present: the number of distinct chunk ids the cap dropped, 0 when none were
(duplicates removed by the dedupe are not counted).

The envelope also carries `answer_shape` (nexus-90gyo; extended by RDR-232 Phase 3, nexus-jypmj.3.3):
what `final_text` structurally is. Two shapes carry prose. `answered` is a
synthesized answer. `insufficient_evidence` is a partial answer: the coverage
check found some requested parts supported and others not, so `final_text`
opens `[insufficient-evidence: <n> unresolved]` (a count, no question text),
names each unresolved part and why (no supporting evidence found, the evidence
contradicts it, not assessed, or its named source was not found), then gives
the prose for the rest. A part counted as covered has at least one supporting
item that reached the answer; that does not mean it is complete. It counts as a plan success, and a run planned inline
is never saved as a plan. Every other value is a non-answer: `final_text` is a
one-line `[non-answer: <shape>]` notice (the raw payload is never returned as
prose), the `chunks` list still carries what was retrieved, the run is
recorded as a failure, and no plan is grown from it (nexus-zy0kj). Of those,
`hydration_dump`, `extractions_only`, `ranking_only`, `operator_payload`,
`retrieval_only`, `listing` and `empty` classify the final text itself;
`planner_error` and `error` are set on a failure path; `no_evidence` means
nothing usable reached the reduction (every retrieval step returned zero
results, or a scope conflict removed it all); and `uncovered`
(nexus-jypmj.3.12) means retrieval returned evidence and none of it supported
or contradicted a requested part, so no answer is given. Terminal generation is
skipped when the check has assessed every facet and found each unsupported, and
prose generated anyway is withheld. A contradicted part does not count as
uncovered: it is reported ahead of the prose as `insufficient_evidence`
(nexus-jypmj.3.13), as is prose while any facet is unassessed. `None` on
paths that never classified: the single-step fast path, a continuation
handoff and a budget-exhausted stop. The coverage check is on by default
(Sam, 2026-10-28, nexus-jypmj.17); `NX_ANSWER_COVERAGE=0` (or `false`, `off`,
`no`) turns it off, and with it off every run is unassessed and `answer_shape`
is what it was before RDR-232 Phase 3. A value that is neither an on nor an off
word (`disable`, `off!`) reads as off, not as the default: the safe direction
for a typo. With the check on, a run adds model calls, latency and a small USD
cost, and can come back `uncovered`; one live run of the earlier serial design
took 147.3 s and 0.430 USD against 29.4 s and 0.433 USD with it off (the
assessment: 118 s, 0.0166 USD), and the concurrent design has no live figure yet
(see `docs/configuration.md`, `NX_ANSWER_COVERAGE`).
Grown plans are additionally gated on identifier agreement at match time
(nexus-wj12p): a grown plan whose originating question named identifiers
(RDR/JDR ids, bead ids, engine tags, client versions, GH/PR numbers) is
offered only to an intent naming exactly the same set, so a question
about RDR-197 can no longer be answered by a plan grown for RDR-176; the
drop is logged as `plan_match_grown_literal_disagreement_dropped` and
the call falls through to the inline planner.

The envelope has thirteen RDR-232 keys, all always present (`scope_diagnostics`,
`scope_normalized`, `evidence_request`, `named_sources`, `single_source_narrowing`, `primary_evidence`,
`reserved_stream`, `lifecycle_stream`, `evidence_diagnostics`, `request_coverage`,
`plan_eligibility`, `run_summary` and `coverage`; `scope_diagnostics` is `[]` when it has
nothing to report, `request_coverage`, `plan_eligibility`, `run_summary` and `coverage` are
always objects, and the other eight are `null` when they have nothing to report). `coverage`
is the run's coverage object, below (`coverage`, nexus-jypmj.3.6); the same object is
`continuation.coverage` in a continuation hand-off:

- `scope_normalized` (nexus-jypmj.1.8, nexus-n1908): `{given, applied, reason}`
  when the caller's `scope` was a comma-list. `scope` takes one corpus prefix or
  catalog subtree; a list cannot be applied, so the run is unscoped (a broad
  search). The text says so in a `[scope: ... NOT scoped ...]` line and
  `evidence_diagnostics.scope_check` is `not_evaluated`, never `not_applicable`.
  `null` otherwise.

- `scope_diagnostics` (nexus-jypmj.1.3): a list with one entry per
  corpus-taking retrieval step the caller's `scope` reached,
  `{step_index, tool, plan_corpus, caller_scope, scope_kind, outcome,
  resolved_corpus}`; `[]` when the call had no scope or never reached a
  retrieval step. A corpus scope narrows the corpus a plan declares
  (`outcome: "narrowed"`, `"within_scope"`, `"scope_applied"`). A step whose
  corpus has nothing under the scope is skipped (`outcome: "conflict"`,
  `resolved_corpus: null`) and its text-mode notice is a
  `[scope conflict: ...]` line after any leading `[non-answer: ...]` or
  `[budget exhausted ...]` marker. A run in which every retrieval step
  conflicted is recorded, but counts no success or failure for the plan: the
  scope was the caller's. A catalog-subtree scope is a filter, never a corpus
  (nexus-jypmj.1.16), and it does not depend on the step's corpus. On `query` and
  `search_metadata_scoped` it becomes the step's own `subtree` argument whatever
  the corpus is (none, `all` or a list): `outcome: "subtree_filtered"`, the
  corpus left as it was, or the default (`knowledge,code,docs,rdr`) when the
  step named none. The single-step fast path sends the same `subtree` to `query`
  and reports the same outcome. The other retrieval tools (`search`,
  `search_topic_scoped`, `search_graph_hop`, `search_aspect_scoped`) have no
  subtree filter: the step runs exactly as it would with no scope and is
  reported `outcome: "subtree_not_applied"` with a `detail` naming the tool. A
  document-level address (three or more segments, such as `1.2.4686`) is not a
  subtree filter and `query` rejects it, so it is passed to no step and every
  retrieval step is `subtree_not_applied` (`detail`: "a document-level address
  is not a subtree filter"); it still resolves a named source. A step that sets
  its own `subtree` keeps it, also `subtree_not_applied`. Every
  `subtree_not_applied` step is named in the text answer, in a
  `[scope not applied: scope '1.2' could not filter step 1 (search): ...]` line,
  so a caller without the structured envelope sees it. A step pinned through
  `collection` or `collections` keeps its pin
  (`outcome: "unscoped_collection_pin"`). A subtree never narrows by owner.
  An explicit owner (nexus-jypmj.1.18: the `owner` or `project` binding; a
  catalog-subtree `scope` is not one) adds one more entry per
  corpus-taking step, `scope_kind: "owner"`, with `caller_scope` the owner
  segment (`1-2`), `owners` the owner tumblers, `removed_collections`,
  `unattributed` and `kept_collections`: the step's corpus is expanded to
  collections and the `code`, `docs` and `rdr` ones of another owner are removed
  (`knowledge` and other types pass; a project-owned collection whose owner id
  is not tumbler-shaped, such as `docs__nexus-571b8edd`, is kept and listed in
  `unattributed`), so `resolved_corpus` becomes the kept collection names
  (`outcome: "narrowed"`; `"within_scope"` when nothing was removed). A step left
  with no collection is skipped (`outcome: "conflict"`) exactly like a scope
  conflict and never runs unscoped; a step pinned through `collection` or
  `collections` keeps its pin (`unscoped_collection_pin`). An owner that
  resolution did not take from the caller, or a qualifier that conflicted or did
  not resolve, narrows nothing, and `scope_check.owner_narrowing.not_applied`
  says so.
- `evidence_request` (nexus-jypmj.1.2): the caller's reserved bindings
  `source`, `owner` and `project`, plus a subtree `scope` as owner
  qualifier: `{source, source_error, owner: {status, tumbler, ...},
  sources, active_project}`. `owner.status` is `none`, `resolved`,
  `conflict`, `unresolved` or `inferred`; a qualifier that failed picks
  nothing. `inferred` (nexus-jypmj.2.4, RDR-232 assumption A5) is the third
  tier of source resolution, after an explicit `owner`/`project` binding and a
  catalog-subtree `scope`: with an RDR `source` and none of those, the
  session's project qualifies the source when it is reliable (the host
  declared it in `CLAUDE_PROJECT_DIR`, the server's working directory is that
  directory, and the catalog has an owner for it). `scope="rdr"` is a corpus
  and never selects a project; a conformant collection-name `scope` and a
  catalog-subtree `scope` are scope tiers and the project is not consulted.
  Claude Desktop and Cowork start the server without `CLAUDE_PROJECT_DIR`, so
  there the project is never inferred and a number that more than one project
  holds stays `candidates`: pass `owner` or `project` (an owner name such as ART, or its tumbler) to choose. A reliable
  session of another repo still resolves its own project's RDR (`inferred`) when
  the question does not contradict it. The question contradicts it by a title
  that the session's document does not fit while another project's does (a veto
  only: the title never picks a document), or by a registered project name
  (matched case-insensitively against the owner names) that is not the
  session's; both give the `candidates` ambiguity, and `active_project.reason`
  says the inference was set aside. The title counts only with at least two
  distinctive words ("in detail" vetoes nothing). A title is read in two
  forms: after a cue verb as the topic sentence (`Synthesize RDR-084, LIST
  PARSE Canonical Consolidation`), and, anywhere in the question, in
  parentheses or double quotes right after the id (`What did RDR-084 (LIST
  PARSE Canonical Consolidation) decide?`, `RDR-084 titled "..."`; a comma,
  colon, `titled`, `called` or `named` may sit between). A parenthesis that
  names another RDR or opens like an aside (`see`, `e.g.`, `also`) is not a
  title, and single quotes are not read. If the owner names cannot be
  read while the question has a word that could name a project, the inference
  is declined and the reason says "name check unavailable". A number the
  session's project does not hold resolves to the other project's document and
  the text says the active project holds no such number. `active_project` (present once the tier was
  consulted) is `{applied, reliable, owner, name, reason}`; when it is not
  applied, `reason` says why and an ambiguous source stays `candidates`. An
  inferred owner qualifies source resolution only: it never narrows the vector
  or graph streams, and a document tumbler given as `source` is never held to
  it. An RDR id that only the question names (no `source` binding) is fed to the
  same resolution, through the same three tiers (nexus-jypmj.2.4): the request
  then carries `source_origin: "question"` and `sources` holds the ids read from
  the text, at most 3 resolved per request (the rest are in
  `named_sources.dropped`). The question is scanned for ids, ranges, project
  names and titles up to 64,000 characters (a longer one adds a `scan_limit`
  ambiguity with subject `question`), and the envelope lists at most 20 of
  them: `sources` and `request_coverage.named_sources` stop at 20
  (`sources_omitted` and `named_source_count` give the rest),
  `named_sources.dropped` stops at 20 (`dropped_omitted` counts the rest, and
  the text notice says `and N more`). A range (`RDR-078 through RDR-095`) keeps its two
  ends as sources (the second end may be a bare number: `RDR-078 through 095`)
  and is listed in `named_sources.ranges` and in a text notice
  ("range RDR-078 to RDR-095 not expanded: RDR-079 to RDR-094 not resolved"):
  the numbers between are not resolved. `Compare RDR-078 to RDR-095` is a
  comparison of two documents, not a range. A `source` binding wins and replaces them. A source
  read from the question is never an owner: only an `owner` or `project` binding
  narrows the secondary streams. `None` when no reserved binding was passed and
  the question names no RDR.
- `named_sources` (nexus-jypmj.1.4): how each named source resolved,
  `{sources: [{source, status, tumbler, title, file_path, qualified, inferred,
  origin, candidates, candidates_truncated, detail}], dropped, catalog_calls,
  origin}`. `origin` is `explicit` (a `source` binding) or `question` (RDR ids
  read from the question's text, nexus-jypmj.2.4; at most 3 are resolved, the
  rest are in `dropped` and named in a text notice).
  `status` is `resolved`, `candidates` (several documents fit; nothing is
  picked) or `unresolved`; `qualified` says an owner qualifier narrowed the
  choice, and `inferred` that the qualifier was the active project. Where one RDR number has sibling files (`rdr-200-*.md`: the RDR and
  its phase notes), a bare `source=RDR-200` resolves to the one file whose
  frontmatter `id` is that number (nexus-xho6c, Sam's ruling of 2026-10-25);
  `detail` names the files passed over, and text mode says so on a
  `[evidence request: ... resolved to ...]` line. Zero files carrying the id,
  several carrying it, or a sibling whose id could not be read (a second
  carrier might hide there) is `candidates` with the reason in `detail`. The
  id is compared as a `source` binding is (`RDR-200`, `rdr-200`, `200` are
  equal; `id: companion-note` is no RDR id; an `id` meant as an RDR id but
  unreadable, such as `RDR-200 (superseded)`, makes that sibling unknown, not
  clear). It comes from the document's `rdr-frontmatter-v1` aspect row
  (`extras.rdr_id`, in the engine in local and cloud mode alike). The aspect
  rows are filled asynchronously by the aspect worker, so a document the
  worker has not reached has none; a row counts only when it shows the
  frontmatter was parsed (a confidence and non-empty `extras`, which rows
  written before nexus-xho6c lack), and otherwise the lookup reads the file
  under the registration's `file://` source where the server has it (a `.md`
  under `docs/rdr`, no host part, symlinks resolved first; a failing aspect
  store falls back to the file too). A document with neither is not guessed:
  `detail` counts the files by cause and names the remedy,
  `nx enrich aspects <rdr collection> --validate-sample 0` for missing rows and
  `nx enrich aspects <rdr collection> --all --validate-sample 0` for rows that
  exist but were not parsed (empty `extras`, or another extractor's row). The
  parse is deterministic, but without `--validate-sample 0` the command
  spot-checks 5% of the new rows with a model call. Run it where the files are. At most
  `max_frontmatter_lookups` (24) reads per number, each given at most
  `frontmatter_call_seconds` (5) or what is left of the answer's budget; a
  document tumbler as the source still wins outright. `None` when no source was named. Text mode adds one
  `[evidence request: ...]` line per ambiguous, unresolved or
  not-owner-qualified source, and states a failed owner qualifier once. On
  the single-step fast path the notice says the plan has no primary evidence
  stream, so a resolved document is not read as evidence there. The owner-name
  lookup and the resolution (up to about 13 catalog calls) run in a worker
  thread, not on the event loop, and are bounded by `max_seconds` (20 s) and the
  call's own `budget_seconds`, whichever is shorter: no call starts past it, and
  a call that has not returned by then is abandoned. Every source not resolved
  by then is `unresolved` with "stopped at the deadline" as its reason (an owner
  lookup that did not return makes the qualifier `unresolved`, never a guess),
  and the answer proceeds without the stream.
- `single_source_narrowing` (nexus-4xmpv, nexus-jypmj, RDR-232 section 2a; Sam's decisions of 2026-10-30): what the
  one-source rule did. A synthesis or `unknown` request that names exactly one source (one distinct id, however it is
  spelled: `RDR-078 through RDR-078` is one) and whose source resolved to one document reads THAT DOCUMENT only. The
  run's scope binding is the document's collection (a caller `scope` that is the document's own address is kept) and
  its owner binding the document's owner, so a step the plan pinned to other collections is skipped and listed in
  `scope_diagnostics` (never run unscoped). Every secondary retrieval step is then confined to the document itself
  (`confinement`): `engine_filter` when `GET /version` advertises `vector_search_chash_allow_supported`, where
  the `search` and `query` steps carry the document's manifest chunk hashes as `chash_allow` (at most 3,000, and
  `allow_sampled` says when that is a sample of a larger manifest) and the engine restricts and ranks exactly, and
  `traverse` walks under the document's address; a step on a route that takes no such filter (`search_metadata_scoped`,
  `search_topic_scoped`, `search_graph_hop`, `search_aspect_scoped`, a `query` with `author`, `content_type`,
  `follow_links` or `subtree`) is not dispatched. `steps_not_run` when the engine does not advertise the flag (an
  older engine, or an edge that trims `/version`; the cloud is not one of these: its `/version` reports
  `vector_search_chash_allow_supported` since `engine-service-v0.1.171` and the edge allowlist (conexus-zvbp),
  so a cloud request runs `engine_filter`, and this fallback has not run live): no secondary retrieval step and no traversal is dispatched, and
  each skipped step is listed in `scope_diagnostics` with `scope_kind: document` and outcome `document_confined`
  (a step that carried the filter reports `document_filtered`, the traversal `document_scoped`). The coverage
  repair keeps only hits whose chunk hash is in the document's manifest (a verbatim chunk shared with a sibling
  document counts as in-document); in `engine_filter` mode it asks under the same filter, and in `steps_not_run`
  mode it asks a 40-wide unfiltered page and filters it by hash. When a confined search returns a row outside
  the document's hashes (the engine ignored the key, inside the 300 s window the capability flag is cached for),
  the row is dropped and counted: `chash_allow_dropped` on the step output and `rows_outside_allow` in its
  `scope_diagnostics` entry. Only a
  request the rule concerns has the object, `{applied, source, tumbler, document, collection, owner, caller_scope,
  effective_scope, reason, confinement, read_chunks, manifest_chunks, allow_chunks, allow_sampled}`; otherwise it is
  `null` (a lookup, a comparison, a request that names no source or several). `effective_scope` is the document's
  tumbler when applied (the caller's scope otherwise), `read_chunks` and `manifest_chunks` are the primary read's S
  of the document's M chunks, `allow_chunks` the hashes the filter carries (0 when none is sent) and `confinement`
  is `null` when not applied. `applied` is false when nothing could be confined to: the source did not resolve to
  one document, the caller's `scope` does not admit its collection, the source was resolved by the session's
  project and another project carries the same number (an inferred source narrows only when none does), or the
  derivation itself failed; `reason` says which. Text mode adds one `[evidence request: ...]` line naming the
  document, how the secondary steps were confined, the primary read's S of M chunks and that a repair may add up
  to 12 more chunks of the same document, or the reason. The primary read of a confined run takes up to 82 chunks
  (`max_narrowed_source_items` in `primary_evidence.caps`) of 88 reserved slots (the T2 records take 6); the
  coverage repair's 12 supplement items take the rest of the reducer's 100 input slots. A document longer than
  the 60,000-character primary budget relies, in `engine_filter` mode, on the confined repair and search for the
  rest of its chunks and, in `steps_not_run` mode, on the repair alone, and its
  primary read of about 70,000 characters with headers is over the continuation prompt cap of 60,000, so such a
  run does not hand off: the plan is not re-run, and the call returns `answer_shape` `error` with `continuation`
  null and the reason (`continuation=False` gives the headless answer). One source that is not narrowed (a lookup) keeps 44
  and the 50-slot share. The price: a request that names one RDR in passing loses the cross-document context its
  other retrieval would have found, and the text says so. A document named only by its title counts as no named
  source and is not narrowed. A one-source synthesis or `unknown` request is also not offered the citation-traversal
  plan (plan eligibility reason `single_source_synthesis`; abstract-themes stays allowed).
- `primary_evidence` (nexus-jypmj.1.6): what was read from the resolved
  sources, `{selected_items, selected_chars, manifest_rows_hydrated,
  fetched_chars, fetch_errors, error, partial, caps_hit, caps, documents, items}`;
  `items` carry positions, labels and chashes, not bodies. `error` is the
  exception type name when the whole read failed (empty otherwise); the text
  says the primary evidence could not be read. The read runs in a worker thread
  bounded by `caps.max_seconds` (20 s) and the call's `budget_seconds`: no fetch
  starts past it, a read that has not returned is abandoned, and `deadline` is
  on `caps_hit` with a text line. `None` when no source resolved or the plan took
  the single-step fast path.
- `reserved_stream` (nexus-jypmj.1.6): what the runner did with it, `{reserved_items,
  reserved_chars, merged, merged_at_step, over_share_dropped, deduped_secondary,
  secondary_cut, capped, dropped_before_terminal}`. The reserved items are
  merged ahead of the plan's inputs at the first operator that consumes retrieved
  evidence, whether it receives them by `ids`, as an explicit `inputs` list
  (`extract` included) or, as the planner's tool reference teaches, in the
  operator's own evidence arg as a list of fetched texts
  (`summarize(content=$stepN.contents)`, `generate(context=...)`,
  `rank(items=...)`, nexus-jypmj.1.20), so the operator input cap cuts only the plan's own items;
  an explicit-`inputs` operator is capped at that point only when a stream was
  merged. `dropped_before_terminal` (`{step, missing, of}`) counts reserved
  items that a later operator's input no longer held after a `rank` or `filter`
  that ran as its own step. It is `None` inside a bundle and after a `summarize`,
  `generate` or `extract`, where the later step holds a deferred ref or a
  reduction, not the items. Text mode adds a `[evidence request: ...]` line when
  a read stream was never merged or items were dropped. `None` when no stream
  was built. A document with more than `max_manifest_rows_read` (3000)
  manifest rows is spread-sampled after the catalog reply. The read itself is
  capped on what it requests (nexus-jypmj.1.17): documents are read smallest
  recorded chunk count first, in calls that fit the cap, and once the rows read
  reach it no further manifest is requested (`status: "manifest_not_read"`,
  `max_manifest_rows_read` in `caps_hit`). The cap is soft: a call that fit
  when planned, or one document larger than what is left, takes the rows read
  past it, so rows read can reach the cap plus one document (a single named
  source larger than the cap is still read). The order and the grouping use the
  chunk count the catalog records for a document; a count recorded as 0 or too
  low reads that document early and can put it in one call with others, while
  the stop uses the rows actually returned. A document never requested says why
  in `not_read_reason` and in its `[evidence request: ...]` line:
  `max_manifest_rows_read`, `deadline` (`caps_hit` has `deadline`), or
  `earlier_request_failed: <ExceptionType>` (an earlier manifest call raised;
  only the documents of that call are `manifest_error`). One document's own
  reply is still whole, because the service has no row limit.
- `lifecycle_stream` (nexus-jypmj.1.7): the T2 metadata record and latest gate
  record of a resolved RDR source, `{sources: [{source, status, project,
  rdr_number, detail}], records: [{source, project, title, kind, chars,
  chars_full, kept, truncated}], reads, chars, caps_hit, caps}`. The records
  lead the reserved share (their bodies are in the reduction's input, not in
  this key). `status` is `read`, `no_records`, `not_rdr` (a resolved document
  that is not an RDR file), `not_resolved` (ambiguous or unresolved; no
  stream), `project_undetermined`, `read_failed`, `over_cap`, `read_capped`
  (a cap cut the lookup before a record was found, so one may exist) or
  `duplicate` (the same RDR and project as an earlier source; read once). The T2
  project is `<owner name>_rdr` for the repo owner holding the resolved
  document, never taken from the request; an owner that is not a repo owner,
  has no name, or is not in the catalog leaves it undetermined and nothing is
  read. Titles are tried as `84`, `084`, `RDR-84`, `RDR-084`, then
  `<shape>-gate-latest`, with exact reads only, through the shared T2
  transport. `caps` is `{max_records: 6, max_reads: 24, max_record_chars: 4000,
  max_chars: 18000, max_seconds: 20.0, call_timeout_seconds: 5.0}`; each read
  gets what is left of `max_seconds` or of the answer's own `budget_seconds`
  (at most `call_timeout_seconds`) as its timeout, and none is retried at that
  clamp. A cut or refused record is named in `kept`, `truncated` and
  `caps_hit` (`max_records`, `max_reads`, `max_chars`, `deadline`). `None` when
  no source was named or the run took the single-step fast path. Text mode adds
  an `[evidence request: ...]` line for an undetermined project, a failed or
  empty read, a source that is not an RDR, a source with only one of its two
  records, an over-cap or cut-short source, a cut record, and every cap in
  `caps_hit`. `named_sources[].rdr_number`
  is the RDR number the resolved document's path carries (`null` when it is
  not an RDR file). The stream is read only when the request has a
  gate, lifecycle or status facet (see `request_coverage`), or when the clause
  structure is uncertain and the request names an RDR source, bound or read from the question (it fails open);
  a request about something else leaves it `null` even for a named RDR.
- `request_coverage` (nexus-jypmj.2.2, RDR-232 Phase 2): what the request asks
  for, derived before plan matching: a first pass with no model call, then at most one
  structured model call for what it leaves open (on by default since nexus-jypmj.2.8,
  see `extraction`). Its `answer_kind` is the request kind `plan_eligibility` judges
  plans by, so it does choose among plans when the gate enforces; the rest is
  reported, and the other plan-visible use is the lifecycle-stream gate above. `{answer_kind, kind_decision, facets,
  constraints, named_sources, named_source_count, source_origin, source_hints,
  source_hint_count, source_ranges, subject, explicit_scope, current_code_requested,
  ambiguities, wants_lifecycle_stream, facets_certain, active_project_tier,
  active_project, extraction, derive_ms}`. `answer_kind` is `lookup`,
  `synthesis`, `discovery/listing`, `comparison`, `audit`, `debug` or
  `unknown` (the plan-side `PlanAnswerKind` vocabulary); `kind_decision` is
  `explicit` (a `dimensions["answer_kind"]` hint, which `nx_answer` removes
  before plan matching), `heuristic`, `model-assisted` or `unknown`. A bare
  question word is `lookup` only for a single-facet question. `facets` are the
  topics that need evidence (`{id, origin, topics, text, source_hints}`;
  `origin` `clause` or `whole_question`) and `constraints` the treatment
  instructions (`{id, kind, text}`; cite sources, distinguish dates, do not
  infer, format) that trigger no retrieval. When the clause structure cannot
  be read, the question is longer than 8000 characters or the constraints
  pass 8, `facets_certain` is `false` and one `whole_question` facet carries
  the full question. `ambiguities` discloses what the request left open: an
  RDR named without an owner, project or catalog-subtree scope
  (`source_unqualified`, withdrawn once the resolver resolved it to one
  document; replaced by `source_inferred` when the active project chose among
  documents that other projects also carry), a conflicting or unresolved qualifier, a project named only in
  the text, a `dimensions["answer_kind"]` that is not a kind (`kind_hint_invalid`:
  ignored, and the kind is derived from the question), a question scanned only
  in part or more ids than are listed (`scan_limit`). When the inline planner
  has to plan, its prompt carries the request's answer kind, up to six facets and
  up to six constraints (each clipped, 600 characters in all; nothing when the
  coverage holds no more than `unknown`); the prompt is never logged.
  `extraction` is `{outcome, calls, timeout_s, latency_ms,
  cost_usd}` for the structured call (`NX_ANSWER_STRUCTURED_EXTRACT`, on by default, `0` turns it off;
  `outcome` `disabled`, `not_needed`, `skipped_deadline`, `ok`, `unchanged`,
  `timeout`, `error` or `invalid`; at most one call). With `trace=False` the
  log event carries counts only. The first-pass patterns were written with
  the 24 golden requests in view, so any agreement figure measured on them is
  in-sample.
- `plan_eligibility` (nexus-jypmj.2.3, RDR-232 Phase 2): whether each plan the matcher
  considered may serve the request's answer kind, from the compatibility matrix in
  RDR-232 section 1. `{request_kind, kind_decision, enforced, shadow_reason,
  library_check, builtins_checked, undeclared_builtins, undeclared_builtin_names, branches,
  excluded_total, excluded_plan_ids, returned, selected, fallback_reason, enforced_reasons,
  enforced_excluded_total, refused_recorded_kinds}`. `refused_recorded_kinds` maps each kind a
  grown plan recorded to the number of its `grown_route_not_lookup`, `grown_route_not_discovery` and
  `grown_route_untrusted_label` exclusions, counted like
  `excluded` (one plan found by two branches counts twice); `{}` when there were none.
  `request_kind` and `kind_decision` are those of `request_coverage`. `branches` has
  `cosine`, `category_route` (the below-floor category route) and `fts` (the FTS5
  fallback), each `{examined, excluded, reasons}`; a reason is `kind_mismatch`,
  `unknown_request_untrusted_plan`, `unknown_request_narrow_plan`,
  `untrusted_unknown_plan`, `undeclared_builtin` (a builtin seeded before
  nexus-jypmj.2.1 that `nx answer-plan reseed` has not yet given its declaration),
  `untrusted_curated_claim`, `single_source_synthesis` (a request naming one source refusing
  citation-traversal), `unreviewed_route` (a grown plan whose recorded kind is discounted:
  `eligibility.TRUSTED_ROUTES` is empty until a reviewed decision, nexus-jypmj.2.8,
  names a route, so every grown plan reads as unknown-kind), `grown_route_not_lookup`
  (a lookup request refusing a grown plan whose discounted recorded kind is not lookup: the
  recorded kind never widens eligibility but does narrow it, nexus-indyo), `grown_route_not_discovery`
  (a discovery/listing request refusing a grown plan that recorded another kind, nexus-a4g2a),
  `grown_route_unrecorded` (a lookup or discovery/listing request refusing a grown plan that recorded no kind;
  a curated claim without the builtin tag is refused there under `untrusted_curated_claim`, nexus-a4g2a),
  `grown_route_untrusted_label` (a lookup or discovery/listing request refusing a grown plan that recorded the
  request's own kind: that kind is the growing request's label, not a check of the plan's steps, so a grown plan
  on an untrusted route serves no request kind until a reviewed decision names its route, nexus-a4g2a), `unattested_plan`
  (a lookup or discovery/listing request refusing a plan that declares no answer kind, such as a
  user-saved one; the other request kinds refuse it under their own reasons, nexus-rflvp),
  `saved_unknown_plan` (a saved plan of unknown kind serves no request), `saved_other_project` (a saved
  plan serves only a request from the project that saved it; a blank project on either side refuses it) or
  `saved_retrieval_only` (a saved plan whose last step is not an operator, declared lookup, synthesis,
  comparison, audit or debug; nexus-0vh80), or `judge_error`
  (judging the candidate failed; kept when not enforcing, dropped when enforcing). A **saved** plan
  (`answer_plan_save`'s `answer_kind`, or a template in a project, RDR or repo tier) serves only a request of its own
  declared kind, none of the compatibility cells a curated plan has and never the `unknown` request (reason
  `unknown_request_untrusted_plan`, a mismatched kind `kind_mismatch`); the request's project is the session's
  directory name (the name a grown plan is filed under) or the name of the primary checkout of its git repository, so
  a session in a linked worktree matches a plan saved under the repository's name; both sides are compared stripped.
  The filter judges after every other drop (unmet binding, scope conflict,
  always-failing, FTS literal drop), so a count is "would have been returned, but for
  eligibility". The gate is on by default (nexus-jypmj.2.8; `NX_ANSWER_KIND_ELIGIBILITY=0`,
  `false`, `off` or `no` turns it off). In shadow mode `enforced` is `false`, nothing is
  excluded, and the object reports what the gate would exclude; `shadow_reason` says why:
  `disabled_by_setting` (`NX_ANSWER_KIND_ELIGIBILITY` is off), `extraction_disabled`
  (`NX_ANSWER_STRUCTURED_EXTRACT` is off: the gate on first-pass kinds alone is the
  regime that failed the held-out lookup measurement), `extraction_failed` (this
  request's extraction call timed out, errored or answered outside the schema, so it
  keeps the first pass's kind: the answer-kind rows run in shadow for that request only,
  nexus-x3eoc; `request_coverage.extraction.outcome` names which failure),
  `extraction_skipped` (the extraction call was needed and skipped for lack of time budget,
  `skipped_deadline`; handled the same way) or `library_not_reseeded`. In the two
  extraction shadows the one-source rule (a request naming exactly one source is not given
  citation-traversal, nexus-4xmpv) keeps excluding: `enforced` is still `false`,
  `enforced_reasons` is `["single_source_synthesis"]` and `enforced_excluded_total` counts the
  candidates actually dropped; `excluded_total` and `excluded_plan_ids` still list every
  would-be exclusion. `enforced_reasons` is `[]` in every other case.
  When several apply the first in that order wins. `library_not_reseeded` means the plan library holds builtin templates with no
  answer-kind declaration: `library_check` is `checked`, `builtins_checked` is how
  many builtin rows a reseed can fix were examined, `undeclared_builtins` how many
  of them lack the declaration and `undeclared_builtin_names` names up to 8, each as
  `<name> (id <n>)` (several builtin rows share a name). Run `nx answer-plan reseed`, or upgrade,
  which reconciles them. If the state outlives a reseed, the reseed's own warnings say
  why: a `seed load error` for a template means the installed conexus rejects it, and
  only an upgraded conexus clears it; a `not reconciled` warning (`description already
  belongs to library row id=N`) clears when row N is deleted (`nx answer-plan delete N`) and
  `nx answer-plan reseed` is run again. The once-per-process warning in the log carries the same
  text as its `remedy`. A builtin-tagged orphan that
  no shipped template describes is not counted: the seed loader leaves it in place, so
  a reseed could not fix it. A library with no such row enforces and says
  `builtins_checked` 0. `library_check` is `unreadable` (and the gate keeps enforcing)
  when the library could not be read, and `null`, with the other three keys `null`
  or empty, when no check ran (the gate was already in shadow, or no plan match ran).
  `shadow_reason` is `null` when the gate enforces.
  With the gate enforcing, ineligible plans are removed from every branch and from the inline
  planner's few-shot examples, and a call left with no candidate plans inline with
  `fallback_reason` `all_candidates_ineligible`. `returned` is `{total, eligible}` for
  the plans the matcher returned; `selected` is `{plan_id, eligible, kind, provenance,
  route, reason}` for the plan that ran (`null` for an inline plan). `fallback_reason` is
  `null` when a library plan ran, else `force_dynamic`, `no_plan_candidates`,
  `all_candidates_ineligible` or `below_confidence_floor`. A plan grown by the inline
  planner records the request's kind and route in its `plan_json` only when
  `kind_decision` is `explicit`, `heuristic` or `model-assisted`; eligibility honours
  the recorded kind for no route yet. Any agreement or wrong-shape figure measured
  on the 24 golden requests is in-sample: the request kinds are the first pass fitted
  to that set, so a wrong-shape count of 0 is a floor and the figures are not rates.
- `evidence_diagnostics` (nexus-jypmj.1.8): per-stream counts, the reducer input,
  and two deterministic checks, built without a model call from the run's step
  outputs and what the runner handed the first evidence-consuming operator
  (including an operator whose evidence arg resolved to a list of fetched texts;
  before nexus-jypmj.1.20 `reducer_input` stayed `null` on that shape, which is the
  planner's documented Pattern A). The
  same counts go to one structured log event, `nx_answer_evidence_diagnostics`,
  which carries ids and counts only (no question, source label, title or text,
  whatever `trace` is). The event is written for every plan run, whether or not
  `structured` is set; only the structured envelope carries the object. A
  single-query fast path run in text mode has no per-chunk output, so it logs
  no event (a scope conflict on it does). Not persisted before RDR-232 Phase 3.
  `null` when no retrieval ran (an error before the plan, a plan-miss refusal)
  or the single-query fast path ran in text mode. Shape:
  - `streams`: `vector` (the search family), `graph` (`traverse`) and `primary`
    (the named source's chunks) each `{references, by_collection, in_scope,
    out_of_scope}` (`vector` and `graph` add `steps: [{step_index, tool,
    corpus}]`, the corpus the step resolved to; `primary` adds `by_source`);
    `t2`: `{references, by_project}`. `by_collection` keys are collection names
    (never parsed; an output with no per-chunk collections counts under `""`).
    `in_scope` and `out_of_scope` are `null` without a corpus or collection
    scope or when any reference is unattributed. A chunk in both retrieval
    streams counts once in each stream.
  - `reducer_input`: what the first operator that consumes retrieved evidence
    received, after the reserved merge and the input cap: `{step, items, chars,
    by_stream, by_stream_collection, by_collection, in_scope, out_of_scope,
    unattributed}`. `by_stream` keys are `primary`, `t2`, `vector`, `graph`,
    `unattributed` and `coverage_note` (the note the coverage check hands the
    final reduction; it is counted apart, not as an unattributed input). A reserved item carries its stream and collection; any other
    item is attributed by the hash of its text (with the `[source: ...]` line
    removed) against the ids the retrieval steps returned, the stream that
    produced it first winning; an item that hashes to nothing retrieved (a
    manifest-joined document), or whose stream is known but whose collection is
    not (`""`), is counted in `unattributed` and never assumed in scope. `null`
    when no operator consumed retrieved evidence (a handoff cut before it, a
    fast-path query, an error).
  - `source_check`: `{state, sources, reducer_input_recorded, unresolved}`.
    `state` is the worst source's: `missing` (no document carries it, nothing
    read, no reduction handed it, none of its chunks reached the reducer, or
    every reserved chunk was dropped by an intermediate `rank` or `filter`
    before the final reduction), `unresolved` (the source is ambiguous
    (candidates), its candidate lookup hit the cap, or the lookup failed, timed
    out or had no catalog; disclosed here and in `coverage.sources`, and it
    blocks no facet; nexus-jypmj.3.17), `partial` (the document is over the primary
    budget, some selected chunks did not reach the reducer, or some reserved
    chunks were dropped before the final reduction) or `covered`;
    `not_applicable` when no source was named. Each source row is `{source,
    tumbler, state, detail, selected, reached_reducer, manifest_rows,
    dropped_before_terminal, lifecycle}`; `lifecycle` is `{state,
    status, detail, delivered, reached_reducer}` with `state` `resolved`,
    `partial` (one of the two records absent, lost before the reducer, or
    dropped before the final reduction),
    `unresolved` (`no_records`, `project_undetermined`, `read_capped`,
    `read_failed` or `over_cap`: the records may exist, so this is a facet
    unresolved, not silence), `not_applicable` (`not_rdr`, `duplicate`,
    `not_resolved`) or `null` when no T2 stream ran. `unresolved` lists the
    `{source, facet: "lifecycle", status}` entries that are `unresolved` or
    `partial`.
  - `scope_check`: `{state, scope, scope_kind, conflict_steps,
    conflict_traversals, recorded_reasons, violations, streams_out_of_scope,
    out_of_scope, reducer_out_of_scope, reducer_unattributed, unattributed_refs,
    examined, detail}`. `state`: `violated` (a collection outside the scope
    reached a retrieval stream with no recorded reason; `violations` names
    stream, collection and how many are in the reducer input), `conflict` (a step
    was skipped for the scope, `conflict_steps`, or a `traverse` step's scope
    emptied an implementation expansion, `conflict_traversals`), `not_evaluated`
    (the check cannot say, and `detail` names why: a catalog subtree, which a
    multi-step plan does not intersect with its corpora; no item examined; a
    stream reference or reducer item with no collection, which may lie outside
    the scope; no reducer input recorded; or a comma-list scope that was not
    applied), `widened` (a named source sits outside the scope by request;
    `recorded_reasons`), `satisfied` (every examined item was attributed and
    none is outside the scope) or `not_applicable` (no scope or `all`). The
    single-query fast path has no reducer by design, so its streams alone are
    judged. Precedence: violated, conflict, not_evaluated, widened, satisfied.
  - `scope_check.owner_narrowing` (nexus-jypmj.1.18): `{applied, not_applied,
    owners, removed_total, steps: [{step_index, tool, outcome, kept, removed,
    unattributed}], skipped_steps, unattributed}`, the owners applied and, per
    step, the collections removed and the unattributable ones kept, and the
    steps skipped. `applied` is true when an explicit owner or project resolved.
    `not_applied` is `{reason: "unresolved" | "conflict", detail}` when the
    caller named an owner or project that did not resolve or disagreed with
    another qualifier: the run went on without owner narrowing (nothing was
    guessed), and the detail says why. It is `null` otherwise. Empty when no
    explicit owner narrowed. A step skipped by the owner is in
    `conflict_steps` and `skipped_steps`.
  - `skipped_steps`: `[{step_index, tool, reason: "scope_conflict", plan_corpus,
    caller_scope}]`. A skipped step dispatched nothing, so it has no `steps`
    record and no telemetry row. `steps` holds the executed steps and
    `step_count` is the length of the run's step outputs, which includes a
    skipped step's marker output; `skipped_steps` names those.
  - `traversals`: one summary per `traverse` step (`policy_applied`,
    `policy_failed`, `possibly_truncated`, `contained`, `nodes_walked`,
    `nodes_retained`, `dropped_out_of_scope`, `dropped_out_of_owner`, `owners`,
    `owner_unattributed`, `dropped_role`, `dropped_cap`, `scope_conflict`, `scope_prefilter`,
    `engine_dropped_out_of_scope`, `secondary_omitted`, `widened`); `capped_traversals`: how many came back at the
    engine's 500-node cap (the count nexus-jypmj.1.12 posts on nexus-jypmj.1.13). `scope_prefilter` is `applied` when
    the engine ran the caller's scope before its cut (it advertises `catalog_graph_scope_filter_supported` and its
    reply carried the `scope_filter` marker; `engine_dropped_out_of_scope` counts what it removed), `not_scoped` for a
    run with no restricting scope, and `unavailable` otherwise: an engine without the predicate, or an edge that
    trims the flag, or a single-role policy (`require_link_role` other than `factual`) on an engine that lacks
    `catalog_graph_node_walk_supported` (the walk is made without the predicate, nexus-jypmj.18; so is the repeat
    after a reply that applied the predicate but carried no `node_walk`). An `unavailable` scoped walk that may have been cut at the cap sets `secondary_omitted` and
    returns only its seed documents as graph evidence, never `contained`; one that was not cut is unchanged.
  - `reserved`: `{items, merged, over_share_dropped, deduped_secondary,
    secondary_cut, capped, dropped_before_terminal}`, the `reserved_stream`
    report in brief; `null` when no stream was built.
  - `request_coverage` (nexus-jypmj.2.2): the counts and closed names of the
    `request_coverage` key (kind, `kind_decision`, facet and constraint counts,
    constraint kinds, ambiguity codes, `wants_lifecycle_stream`, the extraction
    outcome); no facet text and no source hint.
  An empty set of retrieval ids no longer turns an answer into the no-match
  notice when the reserved stream was merged into the reduction (a resolved
  source with no vector or graph hits is answered from its primary chunks and T2
  records); a stream no operator consumed does not count (the continuation
  handoff's empty-evidence check uses the same predicate). A planner-made plan
  whose own retrieval steps found nothing keeps that answer but is not grown
  into the plan library.
- `run_summary` (nexus-jypmj.3.5, RDR-232 Phase 3): what became of the run's
  summary, with the coverage state the call returned kept apart from the one
  stored. `{version, persistence, detail, returned_coverage_state,
  persisted_coverage_state, digest}`; always an object. The summary (version 1:
  coverage counts and state, request kind, eligibility, per-stream counts, scope,
  repair, cost and latency, and the same assessment counters the `coverage` object
  carries, additive to version 1; no question text, so a `whole_question` facet is listed
  without its text, and with `trace=False` no facet text or source hint) rides on the run's `/record` and `/complete` write, in the same
  row, and is sent only when the engine's `/version` advertises
  `nx_answer_run_summary_supported` (engine-service-v0.1.167 and later).
  `persistence` is `persisted` (the run row was read back and carries a summary
  of the same version and a matching digest over canonical JSON), `dropped`
  (written, but the row came back without it, with another version or digest, or
  the write failed; `detail` says which, and a warning is logged), `unsupported`
  (the engine does not advertise the flag, so nothing was sent: the state on
  every engine older than v0.1.167, and on the public edge until it allowlists the
  flag), `unverified` (sent, but no readback was asked for or the readback could
  not be read; a text call, `structured=False`, reads nothing back) or
  `not_recorded` (no record was written, or the summary could not be built).
  HTTP 200 is not evidence of persistence: an engine that predates the column
  answers 200 and discards the field, so only `persisted` means the summary was
  kept. A `trace=False` run redacts its question and text, so the readback
  matches its row by timestamp, duration and step count only. `returned_coverage_state` is `complete`, `partial`, `unavailable` or
  `unassessed` for a run that reached its terminal reduction, and `none` for one
  that never did (an error before it, the single-query fast path, a budget or
  deadline stop before it).
  `persisted_coverage_state` is the state read back from the stored row, `null`
  unless `persistence` is `persisted`. A summary failure never fails the answer.
- `coverage` (nexus-jypmj.3.6, RDR-232 section 4): what the evidence covered of
  what was asked; always an object. For a run whose final reduction was assessed
  it is the coverage boundary's wire form (the `continuation.coverage` object,
  below) at the state the call RETURNED, the value `run_summary.returned_coverage_state`
  reports, so a run whose prose was not a usable answer shows `unavailable` here
  even when the ledger said `complete`. It adds `requested_facet_ids` and
  `covered_facet_ids`, `residual_gaps` (`{facet_id, state, reason}` for every
  facet not covered, an unassessed one included), `primary_source`
  (`{state, sources}`; `state` is `not_named`, `covered`, `partial`,
  `unresolved` (ambiguous or not looked up; disclosed, blocks no facet) or
  `missing`, worst first `missing`, `unresolved`, `partial`, `covered`) and `corpus_counts` (`{anchors, by_stream, by_collection}`, what the
  final reduction was handed); `repair` holds the repair attempt. A run no
  boundary assessed has the same keys, state `unassessed` and a `reason`:
  `switch_off` (`NX_ANSWER_COVERAGE` is off), `no_facets`,
  `terminal_reduction_not_reached` (an error before the final reduction, the
  single-query fast path, a run whose reduction raised) or `boundary_not_run`;
  its facet lists are empty. A `partial` state goes with `answer_shape`
  `insufficient_evidence`, never `answered`. Ids, states, counts and closed
  names only; no evidence text and no facet text, and with `trace=False` the
  source labels and row details are blanked as in `continuation.coverage`.
- `continuation.coverage` (nexus-jypmj.3.2, nexus-jypmj.3.3): the coverage
  object of a continuation hand-off, so the hand-off reports the same state a
  headless run would instead of reverting to `unassessed` (it is also the top-level
  `coverage` of that envelope); always present in the
  `continuation` envelope, `null` when no boundary ran. It is the coverage
  boundary's wire form (`CoverageResult.to_wire`): `{state, reason,
  skip_generation, facets_required, facets, rounds, findings, anchors, sources,
  scope, assessment, repair, ...}`. `state` is `complete` (every required facet
  covered), `partial`, `unavailable` or `unassessed` (no facets, the assessor
  failed, or `NX_ANSWER_COVERAGE` is off); `reason` says why. `facets` counts
  findings by state (`covered`, `unsupported`, `contradicted`, `unassessed`);
  `findings` has one `{facet_id, state, evidence_ids, reason}` per required
  facet (a facet with both supporting and contradicting evidence is `covered`
  with reason `conflicted`; an assessor reply with no usable evidence record
  leaves its facets `unassessed` with reason `assessment_unusable`, and the
  assessment `detail` starts `assessor_unusable`); `anchors` is a list of `{item_id, stream, kind, chash, collection,
  tumbler, t2_record_id}` and carries identity only, never evidence text;
  `sources` and `scope` are the deterministic source and scope rows; `assessment`
  and `repair` report calls, facets per call, latency and outcome, with counts and
  closed names only; the one exception is the exact-key branch's key lists below, which may carry entity keys
  (identifiers the operator configured in `entity.collections`), never evidence text. `repair` also says why it ran (nexus-z6yvk): `reason` is `unsupported`
  (a facet no held evidence bears on), `unread_tail` (a covered or contradicted facet with more than half of
  the ledger's anchors left unread by the assessment's per-call size cap, which the repair then
  reads) or `unsupported_and_unread_tail`, empty when no repair ran, and `unread_facet_ids` names the
  facets of the second kind (`facet_ids` lists the unsupported ones first, then the contradicted, then the covered). A covered
  facet stays covered whatever the unread anchors say: a supporting one adds to its evidence, a
  contradicting one marks it `conflicted`. A contradicted facet (nexus-se11w) is recorded as covered
  with the reason `conflicted_from_contradicted` when an unread anchor supports it, and the run stays `partial` with its notice;
  it stays contradicted otherwise. The repair budget is unchanged (6 queries, 12 items). A facet whose text names an identifier or a quoted
  string also gets a lexical search for those terms alone (nexus-0ihqj), only in the query slots the facet-text
  searches leave, so the budget still holds; `queries` counts both kinds. With
  `NX_ANSWER_RESOLUTION_REPAIR` on (the default since RDR-147 Phase 2; `0` turns it off; nexus-qpimy) the repair may instead take an
  exact-key branch, and `repair` then adds keys, only once the branch was considered (with the switch off, or with no
  `entity.collections` configured, the wire is unchanged): `resolution_entered` (the branch resolved keys in place of the semantic queries) and
  `resolution_reason` (why a considered branch did not enter: `confined_run`, `entity_config_error`,
  `no_pattern_for_anchor_collections` when no anchor's collection has a key pattern, or `no_key_tokens` when the
  anchors of the collections that do name none), `anchors_scanned` and `anchors_without_pattern` (how many anchors the
  scan read, and how many of them lie in a collection with no pattern: the keys scanned for are those of the
  configured collections only), `resolution_tokens` (distinct keys sent to `resolve`, at most 12), `resolved`,
  `missing` and `ambiguous` (the keys by outcome), `joined_added` (the joined items merged into the reduction's
  input, which is `items_merged`; `items_found` is how many were built), `joined_dropped` (each
  `<key>@<anchor item_id>:<reason>` pair that made no item: `cap`, `no_text` (the record has no readable text),
  `out_of_scope` (the record lies outside the caller's scope), `held` (the input already holds that joined text, or an earlier anchor with the same text made that join in this run) or
  `self` (the anchor is the resolved record itself, which joins nothing)), `tokens_dropped` (the keys the item cap
  kept from being resolved) and `anchor_key_ids` (every distinct key the anchors named, less a key only its own record
  names) and `joined_keys` (the distinct keys of the joined items that were merged). Each of these seven lists holds at most 50 entries and `<list>_truncated` counts the rest. With `NX_ANSWER_POOL_KEY_SCAN` on (off by default; RDR-250, nexus-io7tw) `repair` also adds `pool_scanned` (the search step's chunks the generator does not read, fetched), `pool_candidate_keys` (keys found only there), `pool_keys_kept` and `pool_keys_rejected` (the candidates the precision filter did and did not keep; a closed filter rejects all), `pool_filter_calls` (calls started, including ones cut or failed), `pool_filter_cost_usd` (their summed cost, or null when unknown) and `pool_need_s` and `pool_room_s` (when the pool was skipped for time or budget: the seconds one assessment call needs, and the seconds the filter had; null otherwise) and `pool_reason` (`cap_full`, `no_search_step`, `no_fetch`, `fetch_failed`, `no_facets`, `resolution_failed`, `filter_skipped_budget`, `filter_skipped_deadline`, `filter_timeout`, `filter_failed`, `filter_empty_reply` (every filter call that did not complete replied with no evidence record; such a reply is a failed call, not a reject), `filter_partial_failure`, `filter_unread`, `pool_resolve_failed` or `pool_error`; empty when the scan ran through), `pool_filter_empty_calls` (filter calls that replied with no evidence record) and `pool_filter_log` (one entry per filter call, cut at 20 with `pool_filter_log_truncated`: call number, `payload_sha256` of the items and instruction sent, reply length and sha256 over the model's evidence records, input and output tokens, cache token counts and model as the runner recorded them (null when none), the `supports` item and facet ids the assessment would accept, `unmatched` and `host_rejected` counts, `outcome` (`supports`, `no_support`, `empty`, `all_rejected`, `malformed`, `raised` or `timeout`) and `error` for a raised or timed-out call; no chunk text; the run summary keeps per-call scalars only); the three key lists are cut at 50 with `<list>_truncated`, and with the switch off none of these appear. A record is cut at
  its first 3 chunks, and the cut is named in `detail`. Every answer from a run that merged a joined item opens with
  `[exact-key join: <n> record(s) joined by exact key (<keys>)]` (`<n>` is the distinct records, ahead of the
  insufficient-evidence notice on a partial answer). When the final ledger covers no facet (`unavailable` /
  `uncovered`), the run still generates, the line ends `; the coverage check did not confirm this answer`, `repair`
  adds `generated_on_join: true`; when the generated text is an answer it counts as one and is never grown (text that is not an answer takes the usual `no_usable_answer` downgrade); `coverage_state` stays
  `unavailable`, and `repair.resolution_generated_on_join` in the run summary means generation was permitted on the join, not that the run answered: it stays true after a `no_usable_answer` downgrade. The outcome stays one of the existing ones: `completed`,
  `no_new_evidence` when no key yielded a joined item, `retrieval_failed` when the resolve or the record fetch failed. `assessment` also reports what each call came back as
  (nexus-jypmj.3.10): `reply_classes` (`support`, `neutral_or_contradict`,
  `all_rejected`, `no_records`, `raised`, counted over the attempted calls),
  `reply_by_stream`, an ordered `call_log` of `[stream, facets, class, accepted,
  rejected]`, `accepted_records`, `unusable_calls`, `raised_calls` and
  `failure_cause` (`raised_call`, `unusable_reply`, `mixed`, `budget_skip`, `deadline_skip` or `none`;
  a failed call outranks a skip, and a skip is named only when at least one call ran: an assessment skipped
  whole reads `none`), `skipped_budget_calls` and `skipped_deadline_calls` (planned calls that never
  started because the USD allowance or the deadline share was spent). The coverage
  object also has `facets_conflicted` (the conflicted subset of `facets.covered`),
  `unassessed_by_cause` (`unusable_reply`, `deadline_skip`, `budget_skip`,
  `raised_call`, `stopped_after_failure` (always 0 since nexus-jypmj.17: the assessment
  calls run concurrently and a call that raised or replied unusably no longer stops the others, so
  the key stays for older records), `other`) and `repair_entered`. With `trace=False` the source labels and the `detail` of
  `sources` and `scope` are blanked; ids, counts and closed names stay.

- `traverse` under `nx_answer` (nexus-jypmj.1.5): `nx_answer` always supplies the
  traversal policy, so an unscoped call is not the legacy `traverse`. The
  document cap (500, the engine's node cap) does not bind with no scope, but
  documents are ranked by link role then distance instead of graph order, the
  300-chunk budget is spent with a reserved share per document instead of the
  graph-order prefix, a step whose link types are one role admits only that
  role, and the result adds `chunk_collections` and `traversal`. With an explicit
  owner the policy also carries `allowed_owners` (owner tumblers such as `1.2`,
  nexus-jypmj.1.18): a non-seed document of a project-owned collection (code,
  docs, rdr) whose tumbler is not under one is dropped before the cap
  (`dropped_out_of_owner`); a document in any other collection, or in a
  collection whose owner cannot be read (`owner_unattributed`), is kept, as in
  the vector stream. A seed document is kept, and a plan cannot remove the
  owners from the policy. A `traverse` call with no
  `policy` argument is unchanged.

### `--derive-budget` (RDR-196 .p3a, nexus-nyry9.19)

Derives the default `budget_usd` from recorded **post-flip** history and
prints, instead of the report: rows scanned, executed-ok count, the three
exclusion counts (no step records = pre-7.14.0 client; pre-flip = a
flipped-operator step (`model_tiers.FLIPPED_OPERATORS`, read live)
recorded a non-cheap canonical model;
unknown cost), the qualifying run count `n`, and for p50/p75/p90/p95 the
per-run cost value plus the fraction of qualifying runs each would have
refused. Below the non-vacuity floor (`MIN_DERIVATION_RUNS`, 30) it names
NO value. `--since` bounds the scanned window; `--limit` is raised to at
least 300 (the telemetry page cap; the derivation needs every row it can
see, not a display page); `--steps` is implied and `--include-failed` is
ignored (failed runs never enter a budget derivation). The post-flip predicate is a per-step **model** filter (the
cheap tier's alias family against `StepRecord.model`), not a timestamp,
so it survives a later re-flip; `--steps`' `by_operator` aggregate keys on
operator only and pools both populations, and must never be used for this
derivation. `nx_answer(budget_usd=None)` now means "use
`nexus.plans.budget_default.DERIVED_BUDGET_USD`", which stays `None` (no
cap; enforcement OFF) until a sufficient derivation is recorded there with
its provenance.

**In this table**: `--steps`' `by_plan` entries carry `predicted_cost_usd`
and `predicted_basis` alongside the recorded `median_cost_usd` —
estimate vs actual, side by side. This is computed READ-TIME on every
`nx answer-runs --steps` call (fetches each plan's stored `plan_json`
from the plan library, prices it via `estimate_plan_cost` against a price
table built from the SAME telemetry query), never persisted — there is
still no `predicted_cost_usd` COLUMN on `nx_answer_runs`/`nx_answer_steps`
(the engine-side wire is unchanged; folding a persisted column in is
deferred to a later RDR-196 Phase 3 step). The `"fallback"` bucket (a
genuine planner-error miss with no `plan_id`, hence no stored plan JSON)
always reports `predicted_basis: "ad-hoc-no-plan-json"`; a plan library
lookup failure or a deleted plan degrades that row's predicted fields to
`None` with a named `predicted_basis` (`"unavailable"` /
`"plan-not-found"` / `"plan-json-missing"`), never a crash and never a
silent `0`.

### Per-operator model tiering (RDR-196 Phase 2 Step 3)

`nexus.operators.model_tiers.FLIPPED_OPERATORS` — `operator_filter`,
`operator_groupby`, `operator_extract`, `operator_rank`, plus
`operator_check` and `operator_verify` since 2026-08-21 (nexus-3mea3) —
dispatch at the cheap model tier **by default**, no opt-in required. The
original four cleared both pre-registered refutation criteria in the .p2c
A/B measurement (nexus-nyry9.16/.17: 14-20x cheaper, agreement at/above
the .p2a quality-proxy threshold on every measured pair); check/verify
were added on the pre-registered three-arm study (T2
`nexus_rdr/196-model-tier-study`: check agreed 1.000 on every pair across
all three models, verify fable-vs-haiku min 0.941 against a 0.70
threshold, cheap tier ~0.07-0.08x the cost — verify carries a recorded
caveat: it is UNDECIDABLE on the .p2a strong-vs-strong proxy, margin
+0.033). Every other operator (`aggregate`/`summarize`/`compare`/
`generate`) is unaffected by default — no quality proxy exists to
validate a cheap-tier switch, and the synthesis three-arm study
(`nexus_rdr/196-synthesis-tier-study`) REFUTED the cheap arms for
summarize/generate/compare outright. See
`docs/rdr/rdr-196-cost-aware-nx-answer.md`'s Phase 2 OUTCOME block for
the full per-operator decision table.

`NX_OPERATOR_MODEL_TIERING` is a 3-state override, consulted by the two
production call sites that route operator dispatches (`plans/runner.py`'s
isolated-step path, `mcp/core.py`'s inline planner):

| value | meaning |
|---|---|
| unset (default) | flipped operators route cheap; EVERY other known operator, every bundle, and the inline planner dispatch with the explicit `--model opus` pin (re-pointed from fable 2026-08-21 on the synthesis-study opus arm) (`model_tiers.STRONG_DEFAULT_ALIAS`, nexus-ek8tr). Direct MCP operator calls and `nx_tidy`/`nx_plan_audit`/`nx_enrich_beads` pin the same way at their own entry points (`_pin_default_model`), so no dispatch on this path inherits the box CLI default; only the `0` kill switch restores bare dispatch |
| `1` | measurement override: consult the WHOLE tier table (`nexus.operators.model_tiers.OPERATOR_MODEL_TIER`), including "strong" entries — for A/B re-verification, not production traffic |
| `0` | kill switch: no model injection anywhere (true pre-tiering bare dispatch — operators, bundles, and the planner inherit the box CLI default), without a code change — rollback lever |

A plan step (or MCP tool call) that already supplies its own `model=`
argument always wins over any of the above — the tiering machinery only
ever fills a gap the caller left unset. Bundled operator dispatches
(`nexus.plans.bundle.dispatch_bundle`) never consult per-operator tiers —
a bundle containing a flipped operator still dispatches strong — but
since nexus-ek8tr they carry the explicit strong pin (`STRONG_DEFAULT_ALIAS`) on every
path except the `0` kill switch, and the recorded canonical id is
checked against the requested family on every dispatch (a mismatch logs
a loud `model_family_drift` warning).

---

## nx telemetry status / off / on

```
nx telemetry status
nx telemetry off
nx telemetry on
```

The daily install ping (nexus-h5olw): once every 24 hours the
MCP server POSTs six fields to the managed service's unauthenticated
`POST /v1/install-ping` route so active installs can be counted across
local and cloud mode. Fields: `install_id` (random UUID in
`~/.config/nexus/install_id`), `client_version`, `mode` (`local`/`cloud`,
the same dispatch `nx init` uses), `os`, `arch`, `python`. Nothing else is
sent. The service also records a keyed fingerprint of the source address,
never the address itself (see `docs/privacy-policy.md` §2).
Daemon thread, 2 s timeout, every failure swallowed at debug level; the
last successful send is recorded in `~/.config/nexus/install_ping.last`.

Opt-out, default on. `off` writes `telemetry.enabled: false` to
`config.yml`; `NX_NO_TELEMETRY=1` (any value but `0`) wins over config.
The ping also skips itself in automated environments, and `status` names the
reason (`automation: <kind> (<signal>)`) and appends the opt-in hint: a pytest
process (`PYTEST_CURRENT_TEST`), a lab-run (`LAB_CPUS` or `LAB_MEM_MB`, which
`lab-run` exports), CI (`CI` and the vendor variables such as `GITHUB_ACTIONS`,
`GITLAB_CI`, `BUILDKITE`, `JENKINS_URL`, `TF_BUILD`; a value of `0`, `false`,
`no`, `off` or empty counts as not set), and containers (`/.dockerenv`,
`/run/.containerenv`, a docker/containerd/kubepods/lxc entry in
`/proc/1/cgroup`, `KUBERNETES_SERVICE_HOST`; detection is best effort, per
runtime). To count a containerized install, set `NX_TELEMETRY=1` (for example
`docker run -e NX_TELEMETRY=1 ...`): it overrides these automation skips only.
`NX_NO_TELEMETRY`, `NX_TELEMETRY=0` (or `false`, `no`, `off`, which is an
opt-out), `nx telemetry off` and the dev-checkout skip all still win over it.
`nx telemetry on` clears the config opt-out; when an automation signal still
keeps the ping off it says so and prints the same hint.
`NX_INSTALL_PING_URL` overrides the target (tests, private deployments).
`status` prints the decision, its source, the install id, and the last
ping time.

## nx telemetry baseline

```
nx telemetry baseline [--since ISO8601] [--json]
```

Captures the shakedown playbook's §4.5 fixed-shape telemetry baseline
snapshot (nexus-v0x32) — until this command existed, the same seven
figures were hand-assembled by composing several existing readers on
2026-08-04, -11, -19, and -27. Composes, never re-derives:

1. **nx_answer runs** — all-time total, `--since`-scoped count, plan-match
   hit vs. inline-planner fallback, the fixed-edge latency histogram
   (`answer-runs`'s own `_BUCKET_ORDER` — one definition), and the
   oldest/newest event timestamp — the instrument behind the 08-27
   capture's headline "zero rows since \<ts\>" finding. With `--since`
   these two are the oldest and newest rows inside the window, not the
   all-time ones; the text form prints them as `oldest_in_window=` and
   `newest_in_window=` beside the all-time `total=` (the JSON keys stay
   `oldest_created_at` and `newest_created_at`).
2. **Tier writes** since `--since` (or all-time) — by tier, by tool, by
   agent, plus the null-agent share as a number.
3. **relevance_log** — row count, oldest/newest event timestamp (`GET
   /v1/telemetry/relevance/stats`, new at this bead; a server-side SQL
   `count`/`min`/`max` — this is the baseline's actual substrate-direct
   TELEMETRY figure), plus the cumulative-deletes retention marker for
   `nexus.relevance_log` (the existing `nexus-24p05` route). The two
   reads fail independently — a pre-v0x32 engine 404s on the new route
   but still answers the retention-marker one.
4. **search_telemetry** global row count, collections examined, and
   per-collection `zero_hit_rate` — looping the existing `search/stats`
   route over every T3 collection (the same enumeration `nx collection
   health` performs; `zero_hit_rate` costs no extra round trip — it is
   already on every response; it is the share of searches in which the collection contributed no rows to the engine's candidate pool, and it mixes the batched and per-collection route meanings across its window, nexus-079ly). Always rendered as a **LOWER BOUND**: a
   collection absent from the enumeration is invisible independent of
   any per-call error, so the caveat is unconditional, not gated on
   `errors > 0`. The text form prints the two worst (highest)
   `zero_hit_rate` readings, matching the 08-27 capture's own vocabulary
   (`zero_hit_rate 0.524 knowledge__dt-papers, 0.325 knowledge__knowledge`);
   `--json` carries the full per-collection map.
5. **Drop meter** — the RDR-129 B4 dropped-best-effort-write counter.
6. **Consent** — the literal row `RETIRED (nexus-lqqb2, 2026-08-28)`: the
   consent-audit telemetry writer family is dead wire, deleted in the
   same session this bead was designed. Never omitted, never rendered
   unavailable, never wrapped in a window — it is not a windowed read.
7. **Substrate check** — one engine-side SQL count,
   `catalog_stats.doc_count`, the same figure reconcile-stale's own
   "Substrate anchor" reads. Labeled explicitly as **context, not a
   telemetry anchor**: it is a catalog metric (`count(*)` over
   `catalog_documents`) unrelated to any telemetry aggregate in this
   block — it cross-checks neither search_telemetry's client-side sum
   nor tier_writes' by-tier sum. Kept because it still satisfies the
   playbook's §4.6 non-vacuity rule (one engine-side SQL count in the
   block); figure 3 (relevance_log's count) is this baseline's actual
   substrate-direct telemetry figure.

**Window scoping.** `--since` applies ONLY to figures 1 and 2
(nx_answer_runs, tier_writes); every other figure is always
whole-tenant/all-time. Every figure — except the consent literal, which
carries no window at all — reports its own window: `{"since": <iso>}` in
`--json` when scoped, the literal string `"all-time"` otherwise; the text
form prints the window on every line (`nx_answer runs: total N (+M since
<since>); hit H / fallback F; newest <ts>; oldest <ts>` when scoped,
`total N (all-time); ...` otherwise; `tier writes (since <since>): ...` /
`tier writes (all-time): ...`; `relevance_log (all-time): count N
(server-side SQL) ...`; `search_telemetry (all-time): ...`). No figure
may imply a window it does not honour — there is no single top-level
`since` key in `--json`, only `captured_at`.

A figure that cannot be read renders as the literal string
`"UNAVAILABLE: <reason>"` in place of its normal value — never omitted,
never a fabricated zero. `--json` keeps every key present regardless;
only the value's shape (number/dict vs. string) changes on failure. The
text form is one line per figure, diffable against a previous run's
output — "SAME QUERIES, SAME BUCKETS, EVERY TIME" (playbook §4.5).

---

## nx run

```
nx run NAME [--args-file F | -]
nx run --list
```

Run a library procedure (RDR-240, RDR-242): a reviewed Lua script that runs in a sandboxed worker process, reads state through read-only verbs and returns a JSON value. The command calls the same runner as the MCP tool `procedure_run` and nothing else. The result is printed as JSON on standard output.

`NAME` matches `[a-z][a-z0-9_]{0,63}`. The procedure's arguments are a JSON object, read from the file `F` with `--args-file F`, or from standard input with `--args-file -` or a bare `-`; with neither, they are `{}`. The names and types the procedure accepts are in its header (`string`, `integer`, `number`, `boolean`); the host fills `now` and `repo` itself and refuses a caller who passes them. An argument file that is not valid JSON, or not an object, is a usage error (exit 2).

An error prints as `<kind>: <detail>` on standard error and the exit status is 1. The kinds are `args`, `header`, `static_check`, `lua` and `result` (the script or its call was refused or raised), `name` (the name is outside the rule or is a Windows device name, is in neither root, resolves outside its root or its repository, is a repo procedure named like a shipped one, is in the repo root while that is off, or could not be read; the detail begins with the reason: `invalid_name`, `not_found`, `outside_root`, `shadows_shipped`, `repo_root_off` or `unreadable`), `limit` (a resource limit ended the run), `worker`, `busy` (the client already runs its maximum of workers), `unavailable` (this build has no runtime) and `repo` (git could not say where the repository is). An error of a kind not listed prints as `<ErrorClass>: <message>`.

`--list` prints one line per procedure, `NAME<TAB>SUMMARY`, with `(repo)` added for a procedure from the checkout's `.nexus/procedures/`. The procedures that ship with `nx` are always listed. A checkout's own procedures run, and are listed, only while the environment variable `NX_PROCEDURES_REPO_ROOT` is exactly `1`; otherwise `--list` says so on standard error, and `nx run NAME` for a name found only there is refused with the reason `repo_root_off`.

**The `transcripts` procedure.** `nx run transcripts` (arguments `{"query", "since", "until", "project"}`) reads Claude Code transcripts. Its `project` is ONE Claude Code project directory name under `~/.claude/projects`, or `all`. A repository's linked-worktree sessions sit in their own directories (`-Users-me-git-nexus-wt-<name>` beside `-Users-me-git-nexus`), so a per-repository count runs the procedure for each directory and sums them: measured 2026-11-08, 98 of the nexus repository's 178 main sessions in a two-week window were in the primary checkout's directory. Counts are floors where a record was cut to 1 MB (`truncated_records`). A result is paged: run again with `since` set to `next_since` and the returned `until` until `next_since` is absent.

---

## nx aura

```
nx aura check [NAME]
nx aura list [--json]
```

Declarative auras (RDR-249): `<name>.aura.toml` files in the same two roots as procedures (`src/nexus/procedures/` and, only while `NX_PROCEDURES_REPO_ROOT=1`, the checkout's `.nexus/procedures/`). Nothing here runs an aura.

`nx aura check` parses every aura file (or `NAME`) against the closed key set and checks what a file cannot check alone: the `procedure` resolves through the library and its header parses; every required argument of the header is mapped and no mapping names an argument it lacks; a `[clear]` that a post could meet together with `trigger.match` is refused (so is one beside an absent `trigger.match`); two auras that write the same `display.threads` block are both refused; and, from the engine's registry, `trigger.subspace` resolves to a template and every field of `trigger.match`, `clear.match` and each `dims.<field>` source is a dimension of it (a `body.<field>` source is checked against the template's `doc.body` where it serves one). Each refusal names the aura, the check and the key. A repo file that shadows a shipped aura, and a file whose name breaks the name rule, are listed as refused. When the registry cannot be read the dictionary checks are skipped, each skipped check is printed by name with the reason (`pass; skipped: dictionary`), and the rest still run; a skipped check is never shown as a plain pass. A **warning** does not refuse an aura (RDR-252): an aura triggered on a `board/ci/<base>--owner` subspace whose `[load]` group is missing, has no record, is disbanded, or does not serve `<base>` prints `warning serving_group <key>: <why>` (`pass; warning: serving_group`), and the summary adds `N with warnings`. An aura on any other subspace is not checked for this, and a group that cannot be read is skipped by name, never passed. The grammar also takes a `[load]` table with one key, `group`; the argument source `self.identity`, accepted for a declared string argument and refused for any other type; and `display.channel` as the name of a boolean field of the procedure's result. While `NX_PROCEDURES_REPO_ROOT` is off the checkout's own aura files are not checked: one line, `repo root not scanned (NX_PROCEDURES_REPO_ROOT unset): N aura file(s) not checked`, says how many, and it counts as a skipped check in the summary. A name under `auras:` in either config file, or in `NX_AURAS_OFF`, that matches no aura prints a warning on standard error naming where it came from (a misspelled name would otherwise fail open); `all` is exact and lowercase, so `ALL` is warned about as an unknown name. Exit status 1 when any aura is refused.

`nx aura list` prints one line per aura: name, summary, trigger (subspace and match), `on` or `off`, and the level that decided it (`default`, `global`, `repo` or `env`). A file that breaks the grammar is listed with its refusal. For an aura that is on, the line ends `loaded` or `not loaded: <reason>`, with the group of its `[load]` table in parentheses (reasons: `not_a_member`, `unbound`, `group_disbanded`, `no_group_record`, `memberships_unreadable`, `group_unreadable`, and `refused_threads`, `refused_subscription`, `load_failed`). This is read from the state file of the MCP server of this process's nearest Claude ancestor (`~/.config/nexus/auras/loaded-<claude pid>.<startedAt>.json`); a file whose process is gone is deleted, and with no state file the line says nothing about loading, except that a group-gated aura that is on says `not loaded: no state file` and to reconnect (`/mcp`). A load that could not read the engine (`memberships_unreadable`, `group_unreadable`) also says to reconnect, since it is not repeated until the server restarts. With no Claude ancestor, standard error lists every state file (Claude pid, identity, server pid, and each aura's decision) and claims none, so the table and `--json` stay as they are. When the auras were loaded for another identity than this process now resolves to (a cross-seat `/resume`), standard error says to reconnect the MCP server. `--json` prints a list of objects with `name`, `root`, `summary`, `trigger` (`subspace`, `match`), `state`, `level`, `error` and `loaded` (`loaded`, `reason`, `group`, or `null`). The same warnings go to standard error, so `--json` stays parseable. The aura files and `.nexus.yml` are both read from the repository top (the working directory outside a repository). A value under `auras:` that is not on or off is an error that names the file and the key (exit 1). See [Configuration](configuration.md#auras).

---

## nx command-context

Generates the agent-relay preamble context that the conexus skills consume (RDR-130 P2). Each subcommand mirrors a skill (`analyze-code`, `architecture`, `create-plan`, `implement`, `debug`, `deep-analysis`, `enrich-plan`, `knowledge-tidy`, `pdf-process`, `plan-audit`, and more) and prints the working-directory, project-type, git-branch, and ready-bead context blocks the agent needs. Run `nx command-context --help` for the full subcommand list. Primarily invoked by tooling, not by hand.

---

## nx rdr

RDR (Research-Design-Review) authoring helpers.

| Subcommand | Description |
|------------|-------------|
| `set-status STATUS` | Flip an RDR's `status:` frontmatter field and README row (refused unless the lifecycle table allows the transition); then append `needs-reexamination` to the T2 entry of every RDR joined to it by a `supersedes` edge (RDR-201 P3.3). The flip also mirrors the file's `accepted_date`, `closed_date`, `close_reason`, `deferred_date`, `deferred_reason`, `resumed_date` and `superseded_by` into the T2 `<repo>_rdr` record, for each one the file carries with a value (a blank is never copied, so it cannot erase what the record holds). A flip to `superseded` first writes the `superseded_by` successor's `supersedes` catalog edge itself (idempotent; the walk never waits for an index run), and `nx index repo` re-feeds an RDR whose content changed to the dependency link generator, so a frontmatter edit seeds its edges at the next index. `--date YYYY-MM-DD` sets `accepted_date`/`closed_date` (default today, UTC); `--root DIR` names the repo root (default git toplevel); `--reason TEXT` is required for `draft` → `closed` (the table's guarded `close-unaccepted` edge, for work that shipped without the record ever being accepted) and ignored on every other edge. Re-running the command for the status the file already holds completes the T2 mirror a T2-unreachable first run left behind, and only along an edge the table admits |
| `preamble` | Subgroup backing the RDR lifecycle skills (`rdr-list`, `rdr-create`, `rdr-gate`, `rdr-fix`, `rdr-accept`, `rdr-research`, `rdr-audit`). `rdr-fix <id>` prints the latest gate's findings with their `Sites:` lists, the diff range and fix commits since the gate, whether a fix-check record exists for the file's current blob, the pre-edit research title, and the fix rules (nexus-zbdm0). `rdr-verdict <id> <critique-title>` computes a gate's outcome from the stored critique and the derived round (issue blocks and `Ship-blocker: yes` marks counted, the larger of each self-reported and counted number used, a missing `ship_blockers` line read as `critical_count`) under `review-rounds.toml`'s rdr-gate rows, and prints the gate record to write with the `prior:` chain pre-filled (nexus-yxo2l). `rdr-audit` in default mode leads with a Gate loop health block: per gated RDR, rounds, Criticals per round from the `prior:` chain, residual count, and a flag when the loop ran past the round cap |

Run `nx rdr --help` / `nx rdr preamble --help` for the full subcommand list. The `preamble` subcommands are primarily invoked by the conexus RDR-lifecycle skills.

---

## nx ask

Structured asks on the threads board (RDR-245, nexus-wc4jj.7): the mediator's tool and the user's fallback. An ask is an `ask:` block in a session's T2 `threads` entry. It is named `<entry>/<id>`; a bare `<id>` is accepted only when exactly one entry holds it. Answers are recorded in T2 project `asks` (title `<asker identity>/<ask id>/<version>`) and mailed to `mailbox/<asker identity>` as a raw `tuple_out`. The record, batch record and mail body shapes are pinned by `tests/fixtures/asks/`.

| Subcommand | Description |
|------------|-------------|
| `list [--json] [--all]` | Interrupt asks, then the batch, then one-line counts of quiet, conditional and answered asks (`--all` lists them), then legacy asks and needs-sam beads (a bead that a structured ask folds into carries `-> <entry>/<ask id>`; the ask stays in its own group), then lint findings, then the last 48 hours of answers and, when the digest could not read some `asks` rows, a line naming them. An ask whose answer record is `sending` or `failed` shows `[answer sending]` or `[answer failed]` (`[answer sending: outcome unknown]` when the mail may have been delivered). `--json` carries every parsed field of every ask with its version and `answer_status`, the bead objects with `ask_pointers`, the lint findings, the digest and `digest_skipped` |
| `show <ref> [--json]` | Every field of one ask: numbered options with the recommendation marked, the version, the asker identity, the entry age, the raw ask lines, the repeated and bad-valued fields, and the answer record for this version, if any |
| `answer <ref> <n\|text> --expect VERSION [--note TEXT] [--via cli\|mediator] [--user-words TEXT] [--batch-words TEXT] [--replace]` | Answer one ask. A number picks that option; any other text is a note-only answer that authorizes no option |
| `digest` | Every answer of the last seven days, newest first: time, `via`, the user's words, the batch reply they came from, and the tuple id (or the `sending` / `failed` status) |

A blocking ask can also be pushed to a phone: set `ask_notify_url` (see [settings](settings.md)). Nothing is sent while it is unset.

### nx ask answer

```
nx ask answer ENTRY/ID N|TEXT --expect VERSION [--note TEXT] [--via cli|mediator] [--user-words TEXT] [--batch-words TEXT] [--replace]
```

Refused, with nothing recorded or sent: `--expect` differs from the ask's current version (the current text is printed); the ask has an `after:` value; the entry has no `identity:` line, or two or more entries carry the same `identity:` id; a number outside `1..` the option count; a `sent` record for the same version without `--replace`; a `sending` record under 10 minutes old (even with `--replace`). A `sending` record over 10 minutes old, or a `failed` one, is retried without `--replace`. The record is written `sending` with a fresh `answer_id`, read back, and the command stops without sending if the `answer_id` read back is not its own (first record wins). It then posts the tuple and updates the record to `sent` with the tuple id, or `failed` with the error, and prints which. When the post's outcome is unknown (a read or write timeout, a dropped connection, a half-read response, a 502, 503 or 504, in any link of the exception chain) the mail may have been delivered: the record stays `sending` with `error: "outcome unknown: <reason>"`, the command exits non-zero and says "do not re-run", and a re-send is refused for 10 minutes and allowed after that. A refusal the engine answered (a 4xx, 500 or 503), a client pre-check or a connect failure is `failed`.

| Flag | Description |
|------|-------------|
| `--expect VERSION` | Required. The 16-hex version of the ask the user saw |
| `--note TEXT` | A note on a chosen option. Not allowed with a free-text reply (the reply is the note) |
| `--via cli\|mediator` | `cli` (default): stdin must be a TTY; the note, or the text of a note-only answer, is recorded as the user's words. `mediator`: a session relaying the user's words; needs `--user-words` and this session's own id (tuple-watch marker, then `NX_T1_SESSION_ID`) |
| `--user-words TEXT` | `--via mediator` only. The contiguous span the user typed for this ask, 1 to 500 characters. The old name `--sam-words` still works as a hidden alias that prints a deprecation line on stderr, and is removed in the second client release after the one that first ships `--user-words`; giving both is a usage error |
| `--batch-words TEXT` | `--via mediator` only. The user's whole reply when it covered several asks, at most 2000 characters; shown only by `digest`. Answers sent with the same words by the same mediator within 10 minutes share one `batch/<mediator session>/<YYYYMMDDTHHMMSSZ>` record |
| `--replace` | Supersede a `sent` answer to the same version |

`--via cli` mails with a sender id minted once and kept in the nexus config dir (`ask-cli-sender`); `--via mediator` mails with the mediator's own session id. A batch record is written after the mail and the `sent` update, under an exclusive lock on `ask-answer.lock` in the same directory (waits at most 5 seconds; if the lock cannot be taken or opened, the answer still stands and a warning is printed); a `failed` answer never joins a batch.

### nx ask list

```
nx ask list [--json] [--all]
```

| Flag | Description |
|------|-------------|
| `--json` | One JSON object with the groups `interrupt`, `batch`, `quiet`, `conditional`, `answered`, plus `legacy`, `beads`, `beads_error`, `lint`, `unreadable`, `digest` (the last 48 hours) and `digest_skipped` (titles of `asks` rows the digest could not read). Each ask object carries every parsed field, `group`, `mark` and `answer_status` (`""`, `sending`, `sent`, `failed` or `unreadable`) |
| `--all` | List the quiet, conditional and answered asks instead of only counting them |

### nx ask show

```
nx ask show ENTRY/ID [--json]
```

| Flag | Description |
|------|-------------|
| `--json` | The ask as one JSON object (every parsed field, `entry_age`, and `answer`: null when there is no record for this version, else only the closed-pattern fields `answer_id`, `choice`, `via`, `time`, `status` and `tuple_id` (plus `outcome_unknown: true` on a `sending` record that says the post's outcome is unknown), or `{"unreadable": true}` when any of them does not match; Sam's words, notes and errors are never shown here) |

### nx ask digest

```
nx ask digest
```

Lists every answer record of the last seven days, newest first, then a line naming any `asks` row it could not read (not JSON, an unexpected title, or an unparseable time). Takes no flags.
