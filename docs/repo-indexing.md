# Smart Repository Indexing

## Overview

`nx index repo` walks a git repository and classifies each file by extension, routing code
and prose to separate T3 collections served by the native `nexus-service` (Postgres 17 +
pgvector) — embedding happens server-side: bge-768 (ONNX) in local mode by default, or
purpose-built Voyage AI models (`voyage-code-3` for code, `voyage-context-3` for prose) in
managed-cloud mode always, and in local mode too when `NX_VOYAGE_API_KEY` reaches the
service (nexus-umm29 opt-in — one embedding posture per boot, RDR-210 tracks serving both
from one engine).
Code files receive AST-aware chunking via tree-sitter with an embed-only context prefix;
prose files receive semantic markdown chunking. Git frecency scores are computed in a single
subprocess and attached to every chunk.

## File Classification

Every file is classified into one of four categories:

- **CODE** (52 extensions): 44 AST-supported extensions (see table below) plus 8 GPU
  shader extensions (`.cl`, `.comp`, `.frag`, `.vert`, `.metal`, `.glsl`, `.wgsl`, `.hlsl`)
  that receive line-based chunking
- **PDF**: `.pdf` files are extracted and chunked separately, then stored in `docs__`.
- **PROSE**: `.md`, `.markdown`, and any extension not in CODE, PDF, or SKIP.
- **SKIP** (not indexed): `_SKIP_EXTENSIONS` in `src/nexus/classifier.py` names 24
  known-noise config/data extensions — `.xml`, `.json`, `.yml`, `.yaml`, `.toml`,
  `.properties`, `.ini`, `.cfg`, `.conf`, `.gradle`, `.html`, `.htm`, `.css`, `.svg`,
  `.drawio`, `.cmd`, `.bat`, `.ps1`, `.lock`, `.txt`, `.csv`, `.tsv`, `.dat`, `.log` — plus a
  separate `_BINARY_EXTENSIONS` set of 76 binary-asset extensions (images, audio,
  video, fonts, archives, compiled objects, Office documents, embedded databases,
  git/data containers) that are also classified SKIP. 100 extensions total route to
  SKIP.

**Extensionless files** (e.g., `Makefile`, `LICENSE`): if the first two bytes are `#!`
(shebang), the file is classified as CODE; otherwise SKIP.

Classification uses `git ls-files --cached -z` so only tracked files are indexed, fully
respecting `.gitignore`, `.git/info/exclude`, and the global gitignore. Hidden directories
(names starting with `.`) and configurable ignore patterns (`node_modules`, `vendor`,
`.venv`, `__pycache__`, `dist`, `build`, `.git`) are also skipped.

Classification is overridable via `.nexus.yml` (see [Per-Repo Configuration](#nexusyml-per-repo-configuration)).
`prose_extensions` config takes priority over all built-in classifications including SKIP.

> **Important**: Because `.yml`, `.yaml`, `.xml`, `.json`, `.toml`, `.txt`, `.csv`, and `.log`
> are in the SKIP list, **CI workflow files, Maven POMs, `package.json`, plain text files, and
> similar config and data files are not searchable via `nx search`**. Changes to these files are
> still tracked by git hooks (the indexer scans them for staleness) but no embeddings are
> generated. Use `Grep` or `Glob` for config and data file searches. To override this for a
> specific repo, add the extension to `prose_extensions` in `.nexus.yml`. Note that this
> captures *all* files with that extension, not just specific ones.

## Dual-Collection Architecture

Each indexed repository produces a `code` and a `docs` T3 collection, and a third, `rdr`, when it has RDR files (below). Embedding happens server-side in the nexus-service (local mode: bge-768 by default, Voyage when keyed; managed-cloud: always Voyage AI):

| Collection | Managed-cloud model | Local model, default | Local model, keyed | Contents |
|---|---|---|---|---|
| `code__<owner_id>__voyage-code-3__v1` | `voyage-code-3` | `bge-768` | `voyage-code-3` | Code files |
| `docs__<owner_id>__voyage-context-3__v1` | `voyage-context-3` (CCE) | `bge-768` | `voyage-context-3` | Prose + PDF files |

Conformant collection names (RDR-103) follow the 4-segment shape
`<content_type>__<owner_id>__<embedding_model>__v<n>`, where `<owner_id>` is the owner
tumbler's first two segments joined by a hyphen (e.g. `1-1`; a slug such as `nexus-1-1` is a carried legacy
owner, not the shape a new collection gets) — see [RDR-103](rdr/rdr-103-catalog-collection-name-authority.md)
and [Storage Tiers § Collections](storage-tiers.md#collections). Collections created before
the conformance migration may still carry the legacy 2-segment shape
(`<content_type>__<repo>-<hash8>`). Collection names are **stable across git
worktrees** — `git rev-parse --git-common-dir` resolves to the shared `.git` directory,
so a worktree and its parent produce identical collection names.

**A second clone** of a repository in a folder with the same name (`~/work/nexus` and `~/scratch/nexus`) no longer takes the first clone's owner over (RDR-254 Gap 4). When another owner of that name records a root that is a different live git work tree on this machine (or one `nx` cannot read), `nx index repo` registers the repository under its own owner, named `<folder>-<repo hash>`, and leaves the first owner alone, so that clone's copies of the shared files are documents of their own. A root that is gone, the same clone reached through a symlink, or a root recorded by another machine, a container path or an unmounted volume keeps the one owner. An owner two clones already share keeps its documents; the clone whose hash it no longer carries gets its own owner and a new collection on its next run, which indexes and embeds the whole clone again.

Additionally, markdown files under RDR paths (default: `docs/rdr/`) are indexed into a
separate `rdr__*` collection via the batch markdown indexer.

**Note**: All collections use the same embedding model for both index and query. Mixing models produces random noise. `voyage-context-3` uses Contextualized Chunk Embeddings (CCE) for `docs__*`, `rdr__*`, `knowledge__*`.

## Code Chunking

Code files are chunked via tree-sitter AST parsing using `llama-index` `CodeSplitter` and
`tree-sitter-language-pack`.

**AST-supported languages** (44 extension mappings, 31 parsers):

| Extensions | Parser |
|---|---|
| `.py` | python |
| `.js`, `.jsx` | javascript |
| `.ts` | typescript |
| `.tsx` | tsx |
| `.java` | java |
| `.go` | go |
| `.rs` | rust |
| `.c`, `.h` | c |
| `.cpp`, `.cc`, `.cxx`, `.hpp` | cpp |
| `.rb` | ruby |
| `.cs` | c\_sharp |
| `.sh`, `.bash` | bash |
| `.kt`, `.kts` | kotlin |
| `.scala`, `.sc` | scala |
| `.swift` | swift |
| `.m` | objc |
| `.php` | php |
| `.r` | r |
| `.lua` | lua |
| `.proto` | proto |
| `.ex`, `.exs` | elixir |
| `.erl`, `.hrl` | erlang |
| `.hs` | haskell |
| `.clj`, `.cljs`, `.cljc` | clojure |
| `.ml` | ocaml |
| `.mli` | ocaml\_interface |
| `.el` | elisp |
| `.dart` | dart |
| `.zig` | zig |
| `.jl` | julia |
| `.pl`, `.pm` | perl |

Additionally, 8 GPU shader extensions (`.cl`, `.comp`, `.frag`, `.vert`, `.metal`, `.glsl`, `.wgsl`, `.hlsl`) are classified as CODE with line-based chunking (no AST parser).

When AST parsing fails or no parser exists for the extension, the chunker falls back to
line-based splitting: 150-line chunks with 15% overlap.

### Minified Code Handling

Individual lines exceeding the byte limit (12 KB) are pre-split at natural code delimiters (`;`, `,`, `}`) before chunking. AST-produced chunks that individually exceed the byte limit are post-processed by the same line-level splitting. This prevents minified JavaScript, CSS, and similar files from producing single oversized chunks that consume disproportionate storage and degrade search quality.

### Context Prefix Injection (Embed-Only)

Each code chunk's **embedded text** is prefixed with a one-line context header identifying
the file, class, method, and line range. The raw chunk text is stored in the T3 vector store unchanged
— the prefix affects only the server-side embedding call, not stored documents or search previews.

```
// File: art-modules/art-core/src/FuzzyART.java  Class: FuzzyART  Method: computeMatch  Lines: 200–350
<original chunk text>
```

Class and method names are extracted by tree-sitter using `DEFINITION_TYPES` covering 23
languages (Python, JavaScript, TypeScript, TSX, Java, Go, Rust, C, C++, C#, Ruby, PHP,
Swift, Kotlin, Scala, R, Lua, Dart, Haskell, Julia, OCaml, Perl, Erlang).
For a chunk spanning multiple methods, the method field is empty. For unsupported languages
or when parsing fails, the prefix falls back to `File + Lines` only.

The comment character (`//` vs `#`) is selected per language. This prefix anchors each
chunk's semantic meaning for retrieval, improving recall for algorithm-level queries in
domain-specific codebases where many files share vocabulary.

Each chunk carries metadata: `filename`, `source_path`, `file_extension`,
`programming_language`, `line_start`, `line_end`,
`ast_chunked` (bool), `class_name`, `method_name`, `content_hash`, `frecency_score`,
`embedding_model`. (The flat `git_*` keys are retired from the chunk row, RDR-236 Phase 0; the catalog document carries the owner's head commit.)

## Prose Chunking

Markdown files (`.md`, `.markdown`) are chunked using `SemanticMarkdownChunker`, built on
the `markdown-it-py` AST parser.

- Headers create section boundaries; the header hierarchy is tracked as `section_title`.
- Sections that fit within the token budget (512 tokens by default) are emitted as single
  chunks.
- Oversized sections are split at content-part boundaries with the section header repeated;
  an oversized part is itself split at a natural cut (newline, sentence end or space) rather
  than truncated, so nothing is dropped (nexus-2s91y).
- YAML frontmatter is extracted via `parse_frontmatter()` and preserved; character offsets
  in chunk metadata account for the frontmatter length.
- Chunks carry `chunk_start_char` and `chunk_end_char` instead of line numbers.
- Fenced code blocks are preserved intact (`preserve_code_blocks=True` by default) through
  the section-splitting pass, but a final post-pass still splits ANY chunk — code block
  included — that exceeds the storage byte cap (`SAFE_CHUNK_BYTES`) or the target embedding
  model's token window, at a natural cut rather than a truncation (nexus-2s91y, nexus-spujb).
- Structural markdown-it-py tokens (`paragraph_open`, `list_item_open`, `tr_open`, etc.)
  are filtered via `_STRUCTURAL_TOKEN_TYPES` blocklist so content appears exactly once
  per chunk (no duplication from open/close token pairs).

Non-markdown prose files use the same line-based fallback as unsupported code languages:
150-line chunks with 15% overlap.

When `markdown-it-py` is unavailable, `SemanticMarkdownChunker` degrades to naive
paragraph-boundary splitting.

## Git Frecency Scoring

Frecency measures how recently and frequently a file has been touched in git history.

**Formula**: `score = sum(exp(-0.01 * days_since_commit))` for every commit that touched
the file. Recent commits contribute close to 1.0; a commit 100 days old contributes ~0.37.

`batch_frecency()` computes scores for the entire repository in a single
`git log --format="COMMIT %ct" --name-only` subprocess, avoiding one-process-per-file
overhead.

Frecency is used by hybrid search:

```
hybrid_score = 0.7 * vector_similarity_norm + 0.3 * frecency_norm
```

Normalization uses min-max over the combined result window. Hybrid scoring applies only to
`code__` collections; `docs__` and `knowledge__` collections use pure vector similarity.

The `--frecency-only` flag on `nx index repo` refreshes frecency metadata on all existing
chunks without re-embedding — useful for a fast score update after a burst of commits.

## `.nexus.yml` Per-Repo Configuration

Place a `.nexus.yml` at the repository root to customize indexing behavior:

```yaml
indexing:
  code_extensions: [".thrift"]              # added to the default code set
  prose_extensions: [".txt.j2", ".md.tmpl"] # forced to prose (wins over code and SKIP)
  rdr_paths: ["docs/rdr", "decisions"]      # directories indexed into rdr__ collection
  include_untracked: true                   # also index untracked (but not .gitignored) files
```

`prose_extensions` takes precedence over everything — if an extension appears in both lists,
or is normally SKIP, it is classified as PROSE. `code_extensions` is additive.

Configuration merges over global config at `~/.config/nexus/config.yml` (repo wins).

## Staleness and Incremental Indexing

A file is skipped on re-index when its catalog document says it is current: the index-run
fence is `complete` at the file's SHA-256 and a chunk of the document is present in T3 with the
current `embedding_model`. Nothing is re-chunked, re-embedded or sent. The hash is read from the
catalog document, not from T3 chunk metadata: a chunk is stored once per distinct text, so a chunk
two files share carries the `content_hash` of whichever wrote it last. A file with no `complete`
fence (indexed before the fence existed, or a failed or interrupted run) is indexed on the next
run, and its completion records the fence. After that the file is skipped, provided the document
has at least one chunk of its own to check: a file that yields no chunks is indexed on every run. A `--since-head` run applies the same test to the files its delta names, so a delta file that was already indexed at its current hash is skipped.
A note or other document with no source file in an index walk is indexed again only when its
source is.

When a file is deleted from the repository, the pruning pass removes its orphaned chunks
from both collections. When a file's classification changes (e.g., `.nexus.yml` update
moves it from code to prose, or a previously-PROSE extension is now SKIP), the
misclassification pruner deletes chunks from the old collection. Previously-indexed
SKIP files are cleaned automatically on the next `nx index repo` run.

Git hooks (`post-commit`, `post-merge`, `post-rewrite`) trigger automatic re-indexing
in the background after each qualifying git operation. Install them with `nx hooks install`.

## Unchunkable Sources and Completion Fencing (7.8/7.9)

The indexer never registers a catalog document for a file it will not chunk. `repo`
discovery silently skips zero-byte, binary-content and whitespace-only files (a
non-empty text file of at most 4 KB whose `str.strip()` is empty, such as a lone newline in an
`__init__.py` or a `Module.manifest`; counted in a
`skipped_unchunkable` summary line — expected noise in an unbounded walk); the single-file
forms (`md`, `pdf`, `rdr`) instead fail loud with a clean error naming the file, since the
operator named that exact file and a silent no-op would mislead. A row an earlier run
registered for such a file is retired in the same run that skips it: on a full run for
every such file, and on `--since-head` for a file the commit changed (a `--since-head` run
only walks the delta). The file is still on disk and positively blank, so there is no
rename to wait out, and its document is tombstoned through the same path a git deletion
takes (its chunks follow when `nx catalog purge-trash` reclaims the tombstone, as for any
deleted document). Housekeeping's two-run miss-count sweep remains the fallback, but it runs
only on a full run, so in a repo indexed only by the post-commit hook, the row of an
untouched blank file waits for a full `nx index repo` or for
`nx catalog reconcile-stale --execute tombstone-zero-content`, which also serves an install
that does not re-index. `.drawio` joins the skipped extensions: an existing `.drawio`
document is tombstoned by housekeeping's sweep (two full runs) once the file leaves
discovery, and its chunks follow at `nx catalog purge-trash`.

Every completed index run is verified by the engine before the document is stamped
`index_state='complete'`; a refused verification leaves the fence at `'indexing'` and a
subsequent normal run drains it automatically (no `--force` needed). `nx index repo` and
`nx dt index` exit non-zero when a run ends with any completion refusal, catalog
manifest-write failure, or similar damage — a change from the prior WARNING-only behavior,
so scripts gating on exit code should account for it. See [CLI Reference — nx index](cli-reference.md#nx-index) for the full behavior and remedies.

## Transient Error Resilience

All nexus-service network calls (staleness checks, upserts, deletes, queries) are wrapped
with `_vector_with_retry` — an exponential backoff helper in `retry.py` (renamed from
`_chroma_with_retry` at RDR-155 P4b; it wraps the `/v1/vectors` HTTP calls to the service). If a call raises a
transient error (HTTP 502/503/504/429, or a transport-level error such as `ConnectError` or
`ReadTimeout`), except a 503 `search_statement_timeout` (a search past the engine's statement bound, which runs to the same bound again and is never resent), it is tried up to 5 times in all (four retries), sleeping 2, 4, 8 and 16 s between attempts (the delay doubles from 2 s and is capped at 30 s; a rate-limit reply can widen the limit to 8 attempts).
Non-retryable errors (400, 401, 403, 404) raise immediately without retry. An upsert that times out is not retried either: it raises `VectorUpsertTimeoutError`, because the engine may still be writing the batch.

Each retry attempt is logged at WARNING level with the event key
`vector_transient_error_retry`. After 5 failed attempts the original exception propagates
and the indexing job fails fast.

This means a single transient 504 from the nexus-service endpoint no longer aborts a
multi-thousand-file indexing run. See [RDR-019](rdr/rdr-019-chromadb-transient-retry.md)
for the original (ChromaDB-era) decision record; the retry mechanism was carried forward to
the service path.

## Catalog Registration

When you index a repo, every classified file is automatically registered in the [document catalog](catalog.md) with its tumbler address, content type, file path, and T3 collection name. Code files that match RDR titles by name get `implements-heuristic` links auto-generated.

This means `nx catalog search` and `nx catalog links` work immediately after indexing — there is no separate setup step at all (`nx catalog setup` is retired; the nexus service owns the catalog and registers documents automatically at index time).

## Taxonomy Auto-Discovery

> **Note:** The whole taxonomy runs on the nexus-service backend: embeddings are
> read server-side and topics + centroids persist through the service
> (nexus-7ydks), and `nx taxonomy split`, `nx taxonomy project`, and the
> automatic cross-collection projection pass run there too (their
> service-backend refusal was removed at nexus-i711w).

After indexing completes, `nx index repo` automatically runs topic discovery on the new or updated collections. HDBSCAN clusters the collection's embeddings to find natural topic groupings, and each cluster first takes its top three c-TF-IDF terms as a label, which a short descriptive phrase then replaces: the phrase comes from the LLM backend every nexus LLM step uses: the `claude` CLI when it is on PATH, otherwise an Anthropic API key (`nx config set anthropic_api_key`), see [Configuration](configuration.md#llm-backend). With neither, the term label stays. The results are stored in T2 and surfaced by `nx search` as topic filters.

To skip this step, pass `--no-taxonomy`. This is useful for fast incremental updates or in CI pipelines where the additional API calls are not wanted.

In **local mode running keyless** (bge-768 ONNX embeddings, embedded server-side by the nexus-service — today's default), code collections are excluded from taxonomy discovery by default — general-purpose embeddings produce poorly separated clusters on code. Prose, RDR, and knowledge collections are still discovered. In **managed-cloud mode**, and in **local mode running keyed** (`NX_VOYAGE_API_KEY`, nexus-umm29), all collection types including code are included, since `voyage-code-3` embeddings produce well-separated clusters.

## Searching Indexed Repos

```bash
nx search "query" --corpus code                    # search code collections only
nx search "query" --corpus docs                    # search prose collections only
nx search "query" --corpus code --corpus docs      # both, merged via reranker
nx search "query" --corpus code --hybrid           # semantic + frecency blend
nx search "some_exact_name" --corpus code --lexical  # semantic + exact-text hits (adds rows; --hybrid only re-ranks)
nx search "query" --corpus code --hybrid --no-rerank  # hybrid without cross-corpus reranking
```

`--corpus` resolves as a prefix: `code` matches all `code__*` collections, `docs` matches
all `docs__*` collections. A fully-qualified name (containing `__`) matches exactly.

All collections are queried with the same model used at index time: `voyage-code-3` for `code__*`, `voyage-context-3` for CCE collections (`docs__*`, `rdr__*`, `knowledge__*`). Mixing models produces near-random similarity scores.
