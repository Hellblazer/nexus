### Step 4: Update State

1. Update T2 record: mcp__nexus__memory_put(content="... (same fields, status: closed, closed: YYYY-MM-DD, close_reason: Implemented, archived: true)", project="{repo}_rdr", title="NNN", tags="rdr,{type},closed"  # omit ttl (memory_put's ttl is int|None; permanent by omission)
   If T3 archive fails, set `archived: false` — retryable by re-running `$conexus:rdr-close`

2. **Flip the file frontmatter + README via the CLI (do NOT hand-edit):**
   ```bash
   nx rdr set-status NNN closed
   ```
   Code-enforced flip: rewrites the RDR file `status -> closed`, adds `closed_date`, and updates the README index-row status cell in one tested action. A record still `draft` (work shipped without the accept gate) closes only with `--reason "<why it shipped without acceptance>"`, the table's guarded `close-unaccepted` edge; without it the command refuses `reason-not-stated`. Hand-edited frontmatter caused ledger drift. (`--date YYYY-MM-DD` overrides the default of today.)
3. (The README index row is updated by the command in step 2 — no separate regen step.)
3a. Run `nx memory gate-rollup --rdr NNN --all` with `--dry-run` first and tell the user its count; the real run (`--counted N`) gives the records a 30-day TTL and waits for their word. Nothing blocks the close without it.
3b. **Tick or annotate every remaining `- [ ]` checkbox in the RDR body** — check it off if done, or replace with `- [deferred: <bead-id>]` / `- [waived: <reason>]`. A closed RDR with unchecked boxes reads as hidden scope loss to every future audit.
4. **Scoped conditional reindex** — if the RDR body changed during close (e.g. divergence notes added, post-mortem link inserted, or any text outside the frontmatter block modified), run `nx index rdr` **scoped to the single RDR file**, NOT the whole corpus. A frontmatter-only edit (status/closed_date/close_reason) needs no reindex: the chunk text is unchanged. This check finds the file and decides. Each fenced block is its own shell call and no variable survives to the next, so the block carries its own `RDR_DIR` (type the Path Detection value on its first line) and prints the path; type the zero-padded number where it says `NNN`:

   ```bash
   RDR_DIR=docs/rdr
   # One file, in any of the three name styles (NNN-slug.md, RDR-NNN-slug.md, rdr-NNN-slug.md); stop unless exactly one
   # matches. find, not a glob: zsh makes an unmatched glob an error. The name is anchored, so a longer number such as 0012 misses 001.
   f=$(find "$RDR_DIR" -maxdepth 1 -type f \( -name 'NNN-*.md' -o -iname 'rdr-NNN-*.md' \) 2>/dev/null)
   [ -n "$f" ] && [ "$(echo "$f" | wc -l)" -eq 1 ] || { echo "STOP: expected one RDR file for NNN, found: ${f:-none}"; exit 1; }
   echo "FILE: $f"
   # Step 2's set-status leaves an uncommitted flip, so an empty diff means look, not skip.
   git diff HEAD -- "$f" | grep -q . || { echo "STOP: no diff against HEAD for $f (no change, untracked, or already committed)"; exit 1; }
   c=$(git diff HEAD -- "$f" | sed -n '/^@@/,$p' | grep -Ev '^[+-][a-z_-]+:( |[[:space:]]*$)' | grep -E '^[+-]' | head -1)
   if [ -n "$c" ]; then echo "BODY CHANGED: $c"; else echo "FRONTMATTER ONLY: skip the reindex"; fi
   # The signal is the output, not the exit status.
   # The sed keeps the lines from the first hunk on, so the `--- a/..` and `+++ b/..` file headers never reach the filter.
   # The filter drops a changed `key: value` line, a key with a hyphen (`reviewed-by`) and a key left empty (`accepted_date:`).
   # A diff has no frontmatter boundary, so a body line written `word: text` or `word:` at column 0 is dropped too.
   ```

   Read the output. `FRONTMATTER ONLY` → skip the reindex. `BODY CHANGED` → run the single-file reindex with the literal path from the `FILE:` line, typed into the command (`<path>` below stands for it; use no shell variable):

   ```bash
   nx index rdr <path>
   ```

   `STOP` → no single file, or no diff to read: look, do not skip.

   **Do NOT run the directory form `nx index rdr` (no argument)** at close time: it walks the whole corpus. The file form takes only the target RDR.

### Step 5: Catalog Links (if catalog initialized)

The RDR already has a catalog entry from the original accept-time indexing. Create links to capture implementation provenance (if catalog is initialized):

1. **Code→RDR links**: Nothing generates `implements-heuristic` links any more (the pass was turned off at engine v0.1.57); an older RDR may still carry some. Review them with `nx catalog links <rdr-tumbler> --type implements-heuristic` and promote high-confidence ones to `implements` via `mcp__nexus_catalog__link` for link-boost scoring benefit (heuristic links have zero search boost weight). For a new RDR, link the implementing files with `implements` directly.

2. **RDR→prior-RDR links**: If the RDR's T2 record has a `supersedes` field, create the catalog link:
   ```
   mcp__nexus_catalog__link(from_tumbler="<this-rdr-title>", to_tumbler="<superseded-rdr-title>", link_type="supersedes", created_by="rdr-close")
   ```

3. **RDR→research links**: If research findings reference indexed papers, create `cites` links:
   - Read T2 research findings for this RDR
   - For each finding with a URL or paper title as source, search catalog: `mcp__nexus_catalog__search(query="<source>")`
   - If found, resolve the RDR tumbler (`mcp__nexus_catalog__search(query="RDR-NNN")`), then: `mcp__nexus_catalog__link(from_tumbler="<rdr-tumbler>", to_tumbler="<paper-tumbler>", link_type="cites", created_by="rdr-close")`

Skip all catalog steps silently if catalog is not initialized. The T2 record and markdown are the authorities — catalog links are supplementary graph enrichment.

### Step 6: T3 Archive (post-mortem only)

The main RDR is already in its `rdr__` collection from `nx index repo`, drafts included (and refreshed in Step 4 only if the body changed during close). Do **not** duplicate it with store_put tool — that would create non-CCE blob entries in the same collection, degrading search quality.

Per the collection rules (https://github.com/Hellblazer/nexus/blob/main/docs/collections.md), Rule 1, a knowledge collection is a subject area, never an owner id. The post-mortem's target is the bare subject `{repo}-rdr-research` (per Rule 3, never the four-segment form — `store_put` finds the collection by its attributes and, on first write, mints it), with `category="rdr_postmortem"` stamped on the chunk metadata so it is queryable as a distinct slice without needing its own collection.

Check for an existing subject before writing (Rule 2, reuse before create). A new subject's collection is labelled `c<id>` by the engine, so it is found by its CONTENT_TYPE and OWNER columns (OWNER is the subject), not by its name; a live collection named `knowledge__<subject>__...` counts too, and a retired one does not:
```bash
SUBJECT="$(printf '%s' "{repo}" | tr _ -)-rdr-research"   # the engine turns _ into - in a subject
subject_collections() { nx collection list | awk -v s="$SUBJECT" '$1=="NAME"{for(i=1;i<=NF;i++){if($i=="CONTENT_TYPE")t=i;if($i=="OWNER")o=i};next} /superseded->/{next} {split($1,p,"__")} (t&&o&&$t=="knowledge"&&$o==s)||(p[1]=="knowledge"&&p[2]==s){print $1}'; }
subject_collections
```
It prints the collection's name, or nothing when the subject has none. If it prints one, reuse it — pass its bare subject name to `store_put` below regardless; the catalog resolves the rest. If it prints nothing and the legacy `knowledge__rdr_postmortem__<repo>` collection exists, run the one-time migration below BEFORE the first `store_put`.

Seed link-context so the post-mortem auto-links to the RDR:
```
mcp__nexus__scratch(action="put", content='{"targets": [{"tumbler": "<rdr-tumbler>", "link_type": "relates"}], "source_agent": "rdr-close"}', tags="link-context")
```

Archive the post-mortem directly:
```
mcp__nexus__store_put(
    content=(contents of $RDR_DIR/post-mortem/NNN-kebab-title.md),
    collection="{repo}-rdr-research",
    title="PREFIX-NNN Title (post-mortem)",
    tags="rdr,post-mortem,{drift-categories}",
    category="rdr_postmortem"
)
```

Post-mortems are then queryable as a slice of the knowledge collection:
```
mcp__nexus__search(query="...", corpus="knowledge__{repo}-rdr-research", where='category=rdr_postmortem')
```

#### One-time migration (the legacy `knowledge__rdr_postmortem__<repo>` collection)

Rename that collection onto the subject BEFORE the first `store_put` to `{repo}-rdr-research`: `nx catalog rename-collection` refuses a target that exists, and a first `store_put` on a new subject mints a `c<id>` label, leaving no conformant name to rename onto. The target is the subject's four-segment name with the legacy collection's own model (a rename never re-embeds):

```bash
CUR="${CUR:?set CUR to the model this install writes knowledge in (read it as described below)}"
[ -n "${SUBJECT:-}" ] && type subject_collections >/dev/null 2>&1 || { echo "run the reuse check above first" >&2; exit 1; }
OLD="knowledge__rdr_postmortem__<repo>"
# the subject must have no live collection yet, whatever its label: `subject_collections` from the reuse check above
[ -z "$(subject_collections)" ] \
  || { echo "$SUBJECT already has a collection: skip" >&2; exit 1; }
# the legacy collection's model, by the MODEL header; a retired (superseded) row is not the collection
MODEL=$(nx collection list | awk -v o="$OLD" '$1=="NAME"{for(i=1;i<=NF;i++) if($i=="MODEL") c=i; next} /superseded->/{next} $1==o && c {print $c; exit}')
[ -n "$MODEL" ] || { echo "$OLD is not listed: nothing to migrate" >&2; exit 1; }
[ "$MODEL" != "-" ] || { echo "no registered model for $OLD: skip" >&2; exit 1; }
[ "$MODEL" = "$CUR" ] || { echo "MODEL is $MODEL, this install writes $CUR: skip" >&2; exit 1; }
nx catalog rename-collection "$OLD" "knowledge__${SUBJECT}__${MODEL}__v1" --yes
```

`nx collection list` has no `--json` form, so the filters read NAME (first word) and the CONTENT_TYPE, OWNER and MODEL headers, never a column position or a name split; the legacy name keeps `<repo>` as written. Afterwards the bare subject resolves to this collection for `store_put` and `search(corpus="knowledge__{repo}-rdr-research")`, but only when `MODEL` is the model this install writes knowledge in today, so the block stops unless `MODEL` equals `CUR`; otherwise a later `store_put` mints a second collection.

Set `CUR` to what this install writes knowledge in today:
- cloud mode: `voyage-context-3`;
- local mode: read `nx config get local.embed_model`. A value starting `voyage` means `voyage-context-3`; any other value means `bge-base-en-v15-768`. When it is unset, a Voyage key saved in `config.yml` (shown by `nx config list`) means `voyage-context-3`, and no saved key means `bge-base-en-v15-768`. A key that is only in the environment does not choose the model.

**Skip** (legacy post-mortems stay findable by their old collection and tags: `search(corpus="knowledge__rdr_postmortem__<repo>")`) when the subject already has a collection, when `MODEL` is not your current knowledge model, or when the post-mortems sit in an owner-id-shaped `knowledge__<owner-id>__...` collection that holds other knowledge too. Not `nx catalog migrate-fallback`: it re-points documents onto owner-id-shaped targets and does not move chunks.

Renamed chunks lack `category="rdr_postmortem"`; they stay findable by their `tags="rdr,post-mortem,..."`. To add the category, re-run `store_put` with it against the subject, overwriting by title.

## Flow: Reverted or Abandoned

1. Prompt for reason (free text) — e.g. "reverted" (implementation started, then rolled back) or "never going to happen". This reason is recorded in T2 and the post-mortem only; it is NOT a file status. The lifecycle table's status domain is `{draft, accepted, deferred, closed, superseded, abandoned}` — `reverted` was explicitly retired, so both reasons above close the file to the SAME status, `abandoned`.
2. Offer post-mortem (useful for capturing what was learned, even from abandoned work)
3. Update T2 record with close reason — record the reason text (e.g. "reverted") even though the file status written in step 4 is always `abandoned`.
4. **Flip the file frontmatter + README via the CLI (do NOT hand-edit):** run `nx rdr set-status NNN abandoned`. Code-enforced — same ledger-drift fix as the Implemented flow. (`reverted` is not a valid `set-status` target — the CLI exits 2 on it; the T2 reason from step 3 is where "reverted" is recorded.)
5. **Scoped conditional reindex** — if the RDR body changed, run `nx index rdr <path>` (single-file form), with the literal path from the `FILE:` line of the Step 4 check of the Implemented flow, which also decides whether to reindex. A frontmatter-only `status: abandoned` flip does not warrant a reindex.
6. Archive post-mortem (if created) to the conformant knowledge collection via Step 6 of the Implemented flow: same `{repo}-rdr-research` subject, same `category="rdr_postmortem"` stamp.
7. (README index row is updated by `set-status` in step 4 — no separate regen.)

## Flow: Superseded

1. Prompt for superseding RDR ID
2. **Write `superseded_by` into the OLD RDR's YAML frontmatter FIRST.** `nx rdr set-status ... superseded`'s `successor` guard reads this key from the file AT CALL TIME and refuses `successor-not-named` if it is absent — the frontmatter edit must happen BEFORE the CLI call in step 3, never after. Edit the old RDR's frontmatter block to add (or set) the key:
   ```
   superseded_by: "RDR-NNN"
   ```
   (NNN = the superseding RDR's numeric ID.)
3. **Flip the old RDR's file status + README via the CLI:** run `nx rdr set-status MMM superseded` (code-enforced; do NOT hand-edit the `status:` line itself — the frontmatter edit in step 2 is the only direct edit, and it comes first). The README index cell is written as "Superseded by RDR-NNN" automatically, reading the `superseded_by` key from step 2. Then cross-link both RDRs (bidirectional):
   - **Old RDR**: In T2, set `superseded_by: "RDR-NNN"` (the T2 record; separate from the frontmatter key already written in step 2). In markdown BODY (below the frontmatter fence), add a "Superseded by RDR-NNN" note.
   - **New RDR**: In T2, set `supersedes: "MMM"`. In markdown, add "Supersedes RDR-MMM" note
4. **Scoped reindex** — this flow typically DOES warrant a reindex because the markdown notes added in step 3 live in the RDR body. Run the Step 4 check of the Implemented flow twice, typing MMM and then NNN where the block says NNN; obey each verdict; for each `BODY CHANGED`, run `nx index rdr <path>` with that run's `FILE:` path. Do NOT run the whole-corpus form.
5. **Catalog link** (if catalog initialized): Create `supersedes` link in the catalog so the graph reflects the relationship:
   ```
   # Find both RDRs by title in catalog
   mcp__nexus_catalog__link(from_tumbler="<new-rdr-title>", to_tumbler="<old-rdr-title>", link_type="supersedes", created_by="rdr-close")
   ```
   If catalog is not initialized or either RDR is not found, skip silently — the T2 record is the authority.
6. Regenerate index

## Failure Handling

The close operation performs multiple state mutations. If any step fails:
- Each step emits clear status (e.g., "T2 updated ✓", "Bead gate ✓", "T3 archive ✗ FAILED")
- T2 `archived` flag tracks whether T3 archival succeeded
- Re-running `$conexus:rdr-close` is idempotent: checks T2 state and skips completed steps

## Agent Invocation

**Only one agent is dispatched by this skill:** `substantive-critic` (Step 1.75, implemented close only). All other operations use MCP tools directly.

Post-mortem archival calls `mcp__nexus__store_put` directly (no agent spawn), as Step 6 shows: the bare subject `{repo}-rdr-research` (never the owner-id-shaped `nx catalog collection-name --content-type knowledge` resolution), `category="rdr_postmortem"`, with link-context seeded first.

