# `docs/rdr/` — AGENTS.md

**RDRs are decision archaeology, not API documentation.**

## When to read RDRs

Read an RDR when you're **researching design intent** — "why is the catalog modelled this way?", "why was X rejected when Y was chosen?". The RDR carries the alternatives-considered and the rationale, which the code does not.

## When NOT to read RDRs

If your question is "how does X work *right now*?", read these in order:

1. **The code.** Module docstrings + the relevant module's `AGENTS.md`.
2. **`CHANGELOG.md`.** What changed and when, with PR links.
3. **`docs/architecture.md`.** The current module map and post-store hook contracts.
4. **`docs/cli-reference.md`.** Live CLI surface.

Only after that, if you still want the *why*, reach for an RDR — and check its `status:` field first.

## RDR lifecycle

Frontmatter `status:` field carries one of six values (RDR-201):

- `draft` — entry state; under discussion or revision, **don't quote as authoritative**.
- `accepted` — gate passed; current design intent, implementation may start.
- `deferred` — parked; resumes to `draft` only, never directly to `accepted`.
- `closed` — implemented and shipped; RDR is historical record (terminal).
- `superseded` — replaced by a named successor RDR (terminal).
- `abandoned` — not going to happen; merges the retired `scrapped` value (terminal).

`draft` → `closed` exists as one guarded edge, `close-unaccepted`: `nx rdr set-status NNN closed --reason "..."`, for work that shipped without the record ever being accepted (nexus-nc08w.4). Without `--reason` it refuses `reason-not-stated`.

This is a **checked table, not prose** (RDR-201): the authoritative source is the
packaged `src/nexus/tables/rdr-lifecycle.toml` (loaded via
`nexus.tables.load.load_packaged_table`, so it is reachable from any installed
`conexus`, not just a checkout). `nx rdr set-status` enforces
every transition against that table's state machine; `nx rdr preamble
rdr-audit` reports any on-disk status outside the table's domain as a
finding. A lint test (`tests/test_tables_lint.py`) asserts this list matches
the table's `status` domain exactly, so this section cannot silently drift
from the table again.

The table governs RDR records only: the top-level `docs/rdr/rdr-NNN-*.md` files that are not `kind: companion`. Companion notes, the JDRs under `joint/` and the post-mortems under `post-mortem/` carry their own `status:` words (`frozen` on a pre-registration, `active` on a JDR, `resolved` on a post-mortem), and nothing in the lifecycle acts on them; `rdr-audit` skips companions and scans `docs/rdr/` non-recursively, so it never reports them.

The **only** way to retire an RDR is the `status:` flip. **Never delete an RDR file** — they're the project's permanent decision record.


Supersedes edges are part of the lifecycle and of indexing (nexus-y8bkt): `nx rdr set-status <id> superseded` writes the successor's `supersedes` catalog edge itself, and `nx index repo` re-feeds any RDR whose content changed to the dependency link generator, so a `supersedes:` / `superseded_by:` frontmatter edit seeds its edges at the next index rather than only on first registration. The needs-reexamination walk runs successor to predecessor over those edges.

## RDR scale and scope

`docs/rdr/` is large (several MB). Most of that is draft and historical content from earlier design cycles. Don't load every RDR you find — the directory's volume can dominate context budgets.

If you need to find an RDR by topic, prefer the index in `docs/rdr/README.md` over a wide grep. The index lists every RDR with its current status; an RDR that isn't in the index is suspect.

## Authoring a new RDR

Use the lifecycle skills: `/conexus:rdr-create` → `/conexus:rdr-research` → `/conexus:rdr-gate` → `/conexus:rdr-accept` → `/conexus:rdr-close`. List existing with `/conexus:rdr-list`; show one with `/conexus:rdr-show NNN`.

The numbering is monotonic; pick the next unused integer. `/conexus:rdr-audit` checks each file's frontmatter `status:` against the `rdr-lifecycle` table and reports a value outside it; nothing else checks the frontmatter shape.

## Frontmatter quoting — `#` is comment-start in YAML

When listing PR / issue / bead refs in YAML frontmatter, **always quote them.** YAML treats `#` as comment-start at any token-start position, so an unquoted flow sequence like `prs: [#381, #382]` silently parses as an empty list followed by a comment that eats the closing `]`. The scanner then runs off the end of the frontmatter and raises `ScannerError: while parsing a flow sequence … got '<stream end>'`. The indexer marks the RDR `failed` (since nexus-qr9d) and skips it; before that fix it hung.

```yaml
# ❌ broken — # makes the rest of the line a comment
references:
  prs: [#381, #382, #383]

# ✅ flow form, quoted
references:
  prs: ["#381", "#382", "#383"]

# ✅ block form, quoted
references:
  prs:
    - "#381"
    - "#382"
```

There is no `nx rdr lint` command and nothing checks this before a commit. A frontmatter that does not parse fails when the file is indexed (`nx index repo`, `nx index rdr`): the indexer reads it with `parse_frontmatter(..., strict=True)` (`src/nexus/doc_indexer.py`), marks the RDR `failed` and skips it. Quote refs as above.

## Joint decision records (`docs/rdr/joint/`)

A rule that two or more RDRs would each carry a copy of lives once, as
`docs/rdr/joint/JDR-NNN-<slug>.md` (template: `joint/TEMPLATE.md`), and
the owning records cite the number. The registry is append-only: never
merge, split or renumber a JDR, because citations anchor on the number
and a moved anchor is the duplicate-contract drift this exists to end
(a rule living in two places until the stale one wins). Amend in place
with a dated Revision History line; retire with `status: retired` and a
pointer to what replaced it. `tests/test_docs_reference_rot.py` (lint
bucket) fails on any `JDR-NNN` cited under `docs/` that has no file here.
JDRs are not RDRs: `nx rdr` lifecycle verbs, the README index, and the
standalone `nx index rdr` (non-recursive) do not see them. `nx index repo`
does walk `docs/rdr/` recursively and registers them under the `rdr`
corpus, exactly as it does `post-mortem/`; that is fine, they are
decision records, but nothing in the lifecycle acts on them.
Seeded (nexus-vuiid) with JDR-001, the T1 three-scopes contract
shared by RDR-105, RDR-149 and RDR-184.

