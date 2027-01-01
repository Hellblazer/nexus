---
title: "Repository Identity Is the Git Remote: One Owner per Repository, Document URIs That Name No Machine"
id: RDR-275
type: Architecture
status: draft
priority: high
author: Hal Hildebrand
reviewed-by: self
created: 2027-01-01
accepted_date:
related_issues: [nexus-j1gat]
related: [RDR-103, RDR-137, RDR-231, RDR-253, RDR-254, RDR-274]
---

# RDR-275: Repository Identity Is the Git Remote

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

> **Status:** draft. Sam agreed the direction on 2026-12-27: a repository's
> identity is its git remote. This RDR designs it.

Terms. The **catalog** is nexus's registry of documents. Each document has a
**tumbler** (a dotted address such as `1.23.22`) and belongs to an **owner**. A
**repo owner** stands for one git repository that `nx index repo` indexed. Today
it carries a **repo hash**, the first eight hex digits of `sha256` of the
repository's absolute path, and a **repo root**, that path. A document's
**source_uri** is the address of what it came from; for a repository file the
engine derives it as `file://` + repo root + the file's **file_path**, which is
relative to the repo root. A **clone** is one checkout of a repository on one
machine; a **worktree** is an extra checkout that shares a clone's git
directory. The **remote** is the URL `git remote get-url origin` prints, the
server the clone pushes to. The **engine** is the Java service that owns the
catalog's Postgres tables; the **client** is the `nx` command. A **tenant** is
one user's or team's share of a managed engine; every clone that user indexes
writes into it.

## Problem Statement

A repository's identity in the catalog is the path of its folder on one
machine. That was adequate when one person indexed one clone on one laptop. It
is wrong now that one tenant is fed by several clones: a laptop checkout, a
scratch clone, cloud sessions that install `nx` and hold a token, and, after
RDR-274, a remote endpoint that other surfaces search without any local path at
all. Each clone has a different path, so each is a different repository to the
catalog, and each document's address names the one machine that indexed it.

### Enumerated gaps to close

#### Gap 1: Clones of one repository are separate owners, or take one owner over

Two clones of the same repository in folders with different names are two
owners, each with a full copy of every document; search returns both. Under the
same folder name, RDR-254 gave a second clone its own owner,
`<folder>-<repo hash>`, when the first clone's root is a live work tree on the
same machine. A cloud session's clone is not on the laptop, so that test reads
the laptop's root as gone and the cloud clone takes the owner over: the engine
matches the owner by name first and overwrites its repo hash and repo root. The
laptop's next registration misses by hash and takes it back. Links, aspects and
metadata attach to whichever clone's documents happen to exist.

#### Gap 2: A repository document's address names one machine's path

A repository file's `source_uri` is `file:///Users/<name>/git/nexus/src/...` on
the laptop and `file:///home/user/nexus/src/...` in a cloud session. Neither
means anything on the other machine or to the RDR-274 endpoint, which never
resolves a local path. Indexing without the CLI (clients that can search only
pushed commits, RDR-274's scope note) has no way to name a document at all,
because it has no folder to hash.

#### Gap 3: Readers find a file through the owner's one recorded root

Every consumer that opens a repository file joins the owner's single `repo_root`
with the document's `file_path` (`resolve_path`, `reconcile-stale`, the aspect
readers, search result display). When that root is another clone's or another
machine's, the file is reported missing. `nx catalog reconcile-stale` then
classes the owner `owner_root_gone` and its `tombstone-orphaned` arm takes the
owner's zero-chunk documents (nexus-j1gat). The prune-stale guard of 2026-12-27
(0a7b3fc95a) closed the same hazard in one command; the cause is the single
root.

#### Gap 4: No path from path identity to remote identity

Every existing repo owner is keyed by a path hash, and some are RDR-254 split
owners (`nexus-1a2b3c4d`) holding a second clone's documents. Changing the rule
must carry existing owners, their documents and their URIs to the new identity
without re-indexing and without a second copy, and must fold split owners of
one remote into one.

## Relationship to Prior RDRs

Searched the RDR corpus for repo hash, repo owner identity, second clone,
`source_uri` scheme and git remote.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-103 (collection name authority) | Origin (of the repo hash) | Its "Repo-owner identity stability" section derives the hash from the main repository's path and already names renamed folders as unstable. The rationale, a stable key per repository, still holds; the path was the wrong input. Collection names use the owner tumbler, not the hash, so changing the hash renames no collection. |
| RDR-137 (eliminate repos.json) | Origin (of worktree resolution) | Resolved every worktree to its main repository so worktrees share one owner. This RDR extends the same idea from worktrees to clones, and keeps the catalog as the only registry (no local `repos.json` comes back). |
| RDR-254 (identity when a path moves) | Partly superseded | Its Part 3 gave a second live clone its own owner; Sam's 2026-11-19 ruling was that two live clones are legitimate and neither is refused. This RDR keeps "nothing is refused" and reverses the split for clones of one remote: they share one owner. The split stays for different repositories that share a folder name. Its move command (`nx catalog owners --execute move`) and owner fold (`CatalogMoves.moveOwner`) are reused for migration. |
| RDR-231 (note source_uri scheme) | Precedent | Replaced a storage-named scheme (`chroma://`) with an identity scheme (`nx-note://`) in one change covering writer, engine and readers, with a backfill. The same shape for repository documents. |
| RDR-274 (remote MCP endpoint, draft, PR 1727) | Adjacent draft | Names "repository and document identity by URI" as out of scope and a prerequisite for indexing without the CLI. This RDR is that prerequisite. Boundary: RDR-274 owns the endpoint and its rule that a remote tool never resolves a local path; this RDR owns what a repository document's URI is. Neither blocks the other's gate. Indexing pushed commits without the CLI stays a third, later RDR. |

## Context

### Background

Came out of the Cloud Nexus work (RDR-274, taken over from the cloud session on
2026-12-27). Two reviewers of the prune-stale guard found the one-root hazard
(nexus-j1gat) the same day. Sam chose remote identity over tracking clones by
path on 2026-12-27.

### Technical Environment

Owner matching is in the engine (`CatalogRepository.resolveOwnerAddress`,
`upsertOwner`) and the client (`ensure_owner_for_repo`, `_catalog_hook`,
`repo_owner_name`). The repo hash comes from `src/nexus/repo_identity.py`. The
engine derives repository `source_uri` in Java (`deriveSourceUri`) and in the
SQL body of `nexus.catalog_reconcile_commit`, which has been redefined several
times.

## Research Findings

### Investigation

A read-only survey of the client and engine on develop 62193014d4, plus one
spike against git 2.53.0. Every site below was read at that commit.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| git `remote get-url` | Spike | Applies `url.<base>.insteadOf` rewrites (`gh:Hellblazer/nexus` printed as `git@github.com:Hellblazer/nexus`) where `git config remote.origin.url` does not. Does not expand ssh host aliases (`git@github-work:...` printed as written). A worktree prints its main repository's remote. |
| Postgres partial unique index | Source | `idx_catalog_owners_repo_hash` is `(tenant_id, repo_hash) WHERE repo_hash IS NOT NULL AND repo_hash <> ''` (`catalog-001-baseline.xml:51-53`). |

### Key Discoveries

- **Verified** (source): the repo hash is `sha256(str(main_repo))[:8]`, where the
  main repository is the parent of `git rev-parse --git-common-dir`
  (`repo_identity.py:265-296`). About twenty client sites look an owner up by
  this hash through `owner_for_repo` (`indexer.py`, `doc_indexer.py:879`,
  `repos.py:140`, `collection_name.py:367`, `rdr_canonical.py:288`,
  `engine_writes/hints.py:490`, `commands/upgrade.py:1259`). The hash also names
  the per-repository lock file (`indexer.py:325-334`) and the run log
  (`commands/index.py:1123`), and appears in export bundles
  (`exporter.py:35-39`, `nxexp_owner.py`).
- **Verified** (source): no identity code reads the git remote. The only reader
  is CI: `ci_base.remote_url` runs `git remote get-url origin`
  (`ci_base.py:71-77`), and `slug_from_url` parses ssh, https and scp-style URLs
  into `(owner, repo)` but drops the host (`ci_base.py:26-41`). A
  `git_remote_url` chunk-metadata key existed and was retired under RDR-101
  (`ChunkMetadataKeys.java:79`, LEGACY set).
- **Verified** (source): the engine resolves an owner by `(name, owner_type)`
  first, then by repo hash, and raises `CatalogIdentityConflictException` when
  the two name different owners (`CatalogRepository.java:486-509`). The RDR-254
  split is entirely client-side (`repo_owner_name.py:67-89`, called from
  `http_catalog_client.py:885`, `indexer.py:1494`, `commands/catalog.py:1263`).
  It suffixes the name when a same-name owner with **another hash** records a
  root that is a live work tree elsewhere on this machine
  (`_is_other_live_clone`, `:37-54`).
- **Verified** (source): the owner's root is filled only when blank
  (`backfill_owner_root`, `repo_owner_root.py:17-31`). A clone whose lookup by
  hash hits an existing owner leaves that owner's root alone.
- **Verified** (source): the client sends repository rows with a relative
  `file_path` and no `source_uri` (`indexer.py:1661-1695`); the engine derives
  `file://` + root + `file_path` in `deriveSourceUri`
  (`CatalogRepository.java:933-945`), in the register path's `source_uri` leg
  (`:1174-1187`, a tenant-wide live match), and in the reconcile commit. The
  reconcile function's latest body in include order is
  `vectors-095-rdr229-p41-step5-name-lookup-functions.xml:525`, with the
  derivation at `:684`; earlier bodies are in catalog-048, catalog-049,
  vectors-069, vectors-074, vectors-077 and `db/rdr229/p41-drop-on-complete.sql`.
  The Python `hints.py:372-384` mirrors the derivation as a predicate.
- **Verified** (source): live `source_uri` is unique per tenant
  (`ux_catalog_documents_live_source_uri`, `catalog-016-source-uri-unique.xml:153-155`),
  and the reconcile's match arm (b) matches a derived URI across owners
  (`catalog-048-reconcile.xml:355-362`).
- **Verified** (source): the owner move already rewrites an owner's
  root-derived `file://` URIs in one transaction and folds any owner that holds
  the target hash (`CatalogMoves.moveOwner`, `:576-688`).
- **Documented** (source): readers that turn a repository `source_uri` or
  `repo_root` back into a local file include `search_engine._local_source_path`
  (`:664-690`), `aspect_readers.file_uri_path` (`:525-545`),
  `aspect_worker._entry_by_source_uri` (`:1303-1318`), `reconcile_stale.py:270-294`,
  `http_catalog_client.resolve_path` (`:2917-2960`), `operators/sensitive_paths.py:113-125`,
  `rdr_canonical.py:295-311` and `doctor.py --fix-paths`. The set is derived by
  the implementation (below), not by this list.
- **Documented** (source): `nx catalog backfill` hashes the raw `repos.json`
  path without main-repository resolution (`commands/catalog.py:1244`), unlike
  every other site.

### Critical Assumptions

- [ ] Normalising the remote URL gives one string for every clone of a
  repository that a user has, across the URL forms they use (ssh, https,
  scp-style, `insteadOf` rewrites). — **Status**: Partly verified: `get-url`
  applies `insteadOf` (spike). ssh host aliases are not expanded and need
  `ssh -G` or the override (below). — **Method**: Spike
- [ ] Letting clones on different branches write into one owner, last complete
  walk wins, costs re-registration churn but no lost data, because chunks are
  stored by text hash and a walk that reverts a file reuses its chunks.
  — **Status**: Unverified — **Method**: Spike (index two clones on two
  branches alternately, count embeddings requested on the second round)
- [ ] Every reader that opens a repository file can go through one resolver
  that maps an owner to a checkout on this machine. — **Status**: Unverified;
  the survey found the readers, and the implementation pins the set with a
  test that fails on any new `file://` parse of a repository URI.
  — **Method**: Source Search

## Proposed Solution

### Approach

A repository with a remote is identified by its normalised remote. Every clone
and worktree of it, on any machine in the tenant, is one owner. A repository
document is identified by that remote and its path inside the repository, and
its URI names no machine. Where a file is on this machine is a per-machine fact
the client records and resolves, never part of the document's identity. A
repository with no remote keeps today's path identity unchanged.

### Technical Design

#### D1. The remote and its normal form

The client reads the remote of the main repository: `git remote get-url origin`,
or the one remote when there is exactly one and it is not named `origin`, or the
remote named by `git config nexus.remote` when set. A remote that is a local
path or a `file://` URL is not a shared identity and counts as no remote.

Normal form, in order: strip the scheme (`ssh://`, `https://`, `http://`,
`git://`) and any user info; turn scp-style `host:path` into `host/path`;
resolve an ssh host alias to its `hostname` with `ssh -G` (cached per host);
lower-case the host; drop a default port (22, 80, 443) and keep any other;
drop a trailing `/` and `.git`. For hosts whose repository paths are
case-insensitive (`github.com`, `gitlab.com`, `bitbucket.org`) the path is
lower-cased too. `git@github.com:Hellblazer/nexus.git` and
`https://github.com/hellblazer/nexus` both become `github.com/hellblazer/nexus`.

One function, `repo_identity.normalized_remote(main_repo) -> str | None`, owns
this, with a table-driven test of URL forms. `ci_base.slug_from_url` keeps its
job (the GitHub API wants case as written) and is not reused for identity.

#### D2. The owner key

`catalog_owners` gains `repo_remote TEXT NOT NULL DEFAULT ''`, with a partial
unique index on `(tenant_id, repo_remote) WHERE repo_remote <> ''`. For a
repository with a remote, the client computes the repo hash as
`sha256("remote:" + normalized_remote)[:8]`, so every existing caller of
`owner_for_repo` gets clone-independent identity without change, and sends
`repo_remote` with every owner registration. The `remote:` prefix keeps the two
hash spaces apart. A repository without a remote keeps
`sha256(main_repo)[:8]` and an empty `repo_remote`.

The owner's name stays the repository folder's base name. RDR-254's split
changes its test: a same-name owner is "another repository" when its
`repo_remote` differs from this clone's (both non-empty), or when either has no
remote and today's live-work-tree test says so. Two clones of one remote never
split; a fork and its upstream in folders of the same name do.

`catalog_owners.repo_root` stays, as the root of the most recent registration,
for readers not yet moved to D4. No identity decision reads it.

#### D3. Repository document URIs

For an owner with a `repo_remote`, the engine derives a document's URI as
`nx-repo://<repo_remote>/-/<file_path>`, for example
`nx-repo://github.com/hellblazer/nexus/-/src/nexus/indexer.py`. The `/-/`
separator marks where the repository ends, because remote paths have no fixed
depth (GitLab subgroups); a repository path segment cannot be `-` on the common
hosts, the same reason GitLab uses it. An owner with no remote keeps `file://`.

The derivation changes in one place per language: Java `deriveSourceUri`, and a
new SQL function `nexus.derive_repo_source_uri(owner, file_path)` that the next
redefinition of `catalog_reconcile_commit` calls in place of its inline
`'file://' ||` concatenation. The Python predicate in `hints.py` calls a client
mirror with a shared test vector. The live-`source_uri` unique index and the
reconcile's cross-owner arm (b) keep working: two clones of one remote derive
the same URI for the same file, which is the intent.

#### D4. Checkouts on this machine

A new engine table `catalog_owner_checkouts (tenant_id, tumbler_prefix, host_id,
root, last_indexed_at)`, primary key `(tenant_id, tumbler_prefix, host_id,
root)`, records every clone the client has indexed for an owner, keyed by the
client's existing host key (`identity/hostname.this_host`, RDR-253: an HMAC of
the OS machine identifier, falling back to the hostname). `nx index repo`, `nx index
md` and `nx index rdr` upsert the row for the clone they walked.

One client resolver, `local_checkout(owner) -> Path | None`, returns the
most recently indexed root on this host that still exists and whose
`normalized_remote` still matches. Every reader in the survey list goes through
it, or through `local_path(document) -> Path | None`, which joins that root
with the document's `file_path`. A reader that gets `None` says the file is
not on this machine; it never concludes the file is gone. That is the fix for
Gap 3 and nexus-j1gat: `reconcile-stale` classes a document whose owner has no
checkout on this host as `not_on_this_host` and no arm acts on it.

A test walks `src/nexus` for `file://` parses and `repo_root` joins applied to
repository documents and fails on any that bypass the resolver, so the reader
set is derived, not typed here.

#### D5. Migration

No bulk job. The first registration after upgrade from a clone with a remote
does it, in one engine transaction:

1. The client looks up by the new hash. On a miss it registers with its folder
   name, the new hash, `repo_remote` and its root, as today.
2. The engine matches the existing owner by name (today's rule), sets its hash
   and `repo_remote`, and rewrites that owner's root-derived `file://` URIs to
   `nx-repo://` with `moveOwner`'s URI-rewrite step, reused. Documents keep
   their tumblers, links, aspects and highlights; no chunk is touched, because
   no chunk carries a path.
3. Aspect and highlight rows that store the old `file://` URI are rewritten in
   the same transaction, as RDR-254's move does.

RDR-254 split owners of the same remote (`nexus-1a2b3c4d`) are not folded
automatically. `nx catalog owners` and `nx index repo` print the fold command
for every pair of owners whose roots on this host share a `normalized_remote`,
using RDR-254's existing `--execute move` fold; the user runs it. This keeps
RDR-254's rule that merging identity is an explicit act.

A capability flag in `GET /version` gates the client: against an engine
without `repo_remote`, the client keeps path identity and prints nothing new.

#### D6. What this RDR does not change

Branches. One owner holds whatever the most recent complete walk of any clone
saw, as one clone switching branches does today. Indexing a named branch or
pushed commits without the CLI is the later RDR that RDR-274 scoped out, and
will key on this RDR's `repo_remote`. Curator documents (`nx index pdf`) keep
absolute `file://` identity.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| `normalized_remote` | `ci_base.slug_from_url` | Replace for identity only: it drops the host and keeps case for the GitHub API, which CI still needs. |
| Owner key | `catalog_owners.repo_hash` and `idx_catalog_owners_repo_hash` | Extend: same column and index, new derivation; add `repo_remote` beside it. |
| Second-clone split | `repo_owner_name._is_other_live_clone` | Extend: compare remotes first, fall back to today's test. |
| URI rewrite on migration | `CatalogMoves.moveOwner` URI step | Reuse. |
| Split-owner fold | `nx catalog owners --execute move` (RDR-254) | Reuse, printed as a hint. |
| Local file lookup | `http_catalog_client.resolve_path`, per-reader joins | Replace with `local_checkout` / `local_path`. |
| Host identity | `identity/hostname.this_host` (RDR-253) | Reuse. |

### Decision Rationale

Keying on the remote matches what a user means by "the repository" and is the
only identity a client without a folder (RDR-274's later indexing) can compute.
Deriving the repo hash from the remote leaves twenty callers unchanged and
keeps the existing unique index as the guard. Moving local paths into a
per-host table is what makes one owner with many clones safe to read; without
it, D2 alone would make Gap 3 worse, since the first clone's root would stay on
the owner for every other clone.

## Alternatives Considered

### Alternative 1: Keep path identity and link clones to each other

**Description**: Each clone stays its own owner; a `same-repo` link joins them
and search collapses linked owners.

**Pros**: No identity change, no migration.

**Cons**: Every document exists once per clone, with its own aspects and links;
search has to de-duplicate at read time; RDR-274's endpoint still has no
machine-free address.

**Reason for rejection**: It hides Gap 1 at read time and leaves Gaps 2 and 3.

### Alternative 2: One owner per remote and branch

**Description**: Key owners on `(repo_remote, branch)`.

**Pros**: Clones on different branches never overwrite each other.

**Cons**: Every feature branch and worktree becomes an owner with a full copy,
which RDR-137 resolved worktrees to the main repository to avoid.

**Reason for rejection**: Branch-aware indexing belongs to the pushed-commit
RDR, which can key on a commit without duplicating the working-tree owner.

### Briefly Rejected

- **Remote host and path without normalisation**: ssh and https clones of one
  repository would be two owners.
- **Keep `file://` and resolve through D4 only**: fixes Gap 3 but leaves every
  document's address naming one machine (Gap 2).
- **Fold split owners automatically**: merges identity without the user, which
  RDR-254 ruled out.

## Trade-offs

### Consequences

- Positive: one owner and one copy of each document for every clone of a
  repository in a tenant; document addresses that mean the same thing on every
  machine and to the remote endpoint.
- Negative: clones on different branches overwrite each other's view of the
  owner until a branch-aware RDR lands.
- Negative: a repository renamed or transferred on its host gets a new remote,
  so a new identity; the RDR-254 move command carries the owner across.

### Risks and Mitigations

- **Risk**: an ssh alias or an unusual URL form normalises differently on two
  machines, splitting one repository into two owners.
  **Mitigation**: `ssh -G` alias resolution, the `nexus.remote` override, and
  the fold hint, which names the pair.
- **Risk**: a reader missed by the survey still joins `repo_root` and reads the
  wrong clone.
  **Mitigation**: the D4 walk test fails on any bypass.
- **Risk**: two different repositories normalise to one string (a
  case-sensitive host wrongly treated as insensitive).
  **Mitigation**: lower-case paths only for the three named hosts; the host
  list is a constant with a test.

### Failure Modes

- The engine lacks the capability flag: the client keeps path identity and the
  URIs stay `file://`. Visible in `nx catalog owners` (empty remote column).
- Migration transaction fails: the owner keeps its path hash and `file://`
  URIs, and the next registration retries. Nothing is half-rewritten, because
  it is one transaction.
- No checkout on this host: readers say "not on this machine"; search still
  returns the document from T3 with its `nx-repo://` address.

## Implementation Plan

### Prerequisites

- [ ] All Critical Assumptions verified
- [ ] RDR-274 boundary confirmed with its reviewer (no overlap in the URI rule)

### Phases

1. **Normal form** (D1): `normalized_remote` with the table test; no behaviour
   change.
2. **Engine schema and derivation** (D2, D3): `repo_remote` column and index,
   `derive_repo_source_uri`, reconcile redefinition, capability flag; engine
   tests against Postgres for derivation, migration transaction and URI
   uniqueness across two clones.
3. **Checkouts and resolver** (D4): table, upsert from the indexers,
   `local_checkout` / `local_path`, readers moved, the walk test;
   `reconcile-stale` `not_on_this_host` (closes nexus-j1gat).
4. **Client identity switch and migration** (D2 client side, D5): new hash,
   split test by remote, fold hint; end-to-end test with two clones of one
   remote at different paths and one fork under the same folder name.

Phase 3 ships before phase 4 so that no owner has more than one clone's
documents before every reader can find the right checkout.

## Open Questions

- The case-insensitive host list: are there self-hosted hosts in use (for
  example a company GitLab) that need adding?
- Should `nx catalog backfill`'s inline path hash (`commands/catalog.py:1244`)
  be brought onto `_repo_identity` in phase 4 or retired with the legacy
  `repos.json` path?
