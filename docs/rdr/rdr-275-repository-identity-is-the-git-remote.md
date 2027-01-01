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

> **Status:** draft, revised after the critique of 6de2813a6a (T2
> `ah/critique-6de2813a6a-none-2027-01-01-substantive-critic`). Sam agreed the
> direction on 2026-12-27: a repository's identity is its git remote.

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
| RDR-103 (collection name authority) | Origin (of the repo hash) | Its "Repo-owner identity stability" section derives the hash from the main repository's path and already names renamed folders as unstable. The rationale, a stable key per repository, still holds; the path was the wrong input for a repository with many clones. This RDR keeps the path hash as a checkout's key, so legacy collection names that embed it still resolve, and adds the remote as the owner's key. |
| RDR-137 (eliminate repos.json) | Origin (of worktree resolution) | Resolved every worktree to its main repository so worktrees share one owner. This RDR extends the same idea from worktrees to clones, and keeps the catalog as the only registry (no local `repos.json` comes back). |
| RDR-254 (identity when a path moves) | Partly superseded | Its Part 3 gave a second live clone its own owner; Sam's 2026-11-19 ruling was that two live clones are legitimate and neither is refused. This RDR keeps "nothing is refused" and reverses the split for clones of one remote: they share one owner. The split stays for different repositories that share a folder name. Its absorb and its move's URI-rewrite step are reused; its fold (by target hash) cannot fold owners that hold path hashes, so this RDR adds a fold by owner pair (D5). |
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
| OpenSSH `ssh -G` | Spike | Prints the configured `hostname`; on this laptop `github.com` maps to `ssh.github.com` port 443. Not used by the design (D1). |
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
- **Verified** (spike, this laptop): `~/.ssh/config` maps `Host github.com` to
  `Hostname ssh.github.com`, port 443, and `ssh -G github.com` prints that
  hostname, while `git remote get-url origin` prints `git@github.com:...`. Resolving
  ssh aliases with `ssh -G` would give this clone a different identity from an
  https clone of the same repository. `ssh -G` can also run `Match exec`
  clauses.
- **Verified** (source): a walk retires files fast only when it walks the main
  checkout and that checkout is the owner's recorded root; it retires every live
  row that is neither in the walk, tracked by git, nor on disk
  (`_gone_from_main_checkout`, `indexer.py:1327-1362`). With one owner shared by
  clones on different branches, that walk would retire the other clones' files.
- **Verified** (source): the owner move refuses when two live rows of one owner
  would take the same rewritten URI (`CatalogMoves.refuseHeldUris`, `:700-718`),
  a state the reconcile reports as `duplicate_path`. It folds only an owner that
  holds the target hash (`:586-676`), and its URI rewrite takes `file://` rows
  only (`:685-699`).
- **Verified** (source): the reconcile refuses a repository row whose derived
  path falls outside the owner's `repo_root` (containment guard,
  `vectors-095-rdr229-p41-step5-name-lookup-functions.xml:704`), and Java
  `deriveSourceUri` takes the root only (`CatalogRepository.java:933`, used at
  `:1174` and `:1398`).
- **Verified** (source): an owner lookup that misses is not harmless. `nx index
  rdr` then synthesises a collection name from the hash
  (`indexer.py:554-660`, `commands/index.py:1136-1144`), `doc_indexer` loses
  its repo-owner probe (`:878-882`), and recovery and import parse path hashes
  out of legacy collection names and export bundles
  (`commands/catalog.py:1785-1807`, `nxexp_owner.py:51-60`). Any lookup key
  change must keep the path hash resolving.

### Critical Assumptions

- [ ] Normalising the remote gives one string for every clone of a repository a
  user has, across ssh, https, scp-style and `insteadOf` forms. —
  **Status**: Partly verified: `get-url` applies `insteadOf` (spike); the forge
  ssh endpoints (`ssh.github.com`, `altssh.gitlab.com`, `altssh.bitbucket.org`)
  are mapped back by D1's table, not by `ssh -G`. A private alias
  (`github-work`) needs the `nexus.identity` override. — **Method**: Spike
- [ ] A cloud session's `origin` is a forge URL, or the session can set
  `nexus.identity`. If cloud checkouts use a loopback git proxy URL, D1 treats
  it as no remote and the session keeps path identity until it sets the
  override. — **Status**: Unverified — **Method**: Spike in a cloud session
  (`git remote get-url origin`)
- [ ] A document re-homed by the fold, keeping its `physical_collection` and a
  copy of its chunk manifest under a new tumbler, is returned by search. —
  **Status**: Unverified — **Method**: Spike (phase 2 engine test)
- [ ] Every reader that opens a repository file can go through one resolver.
  — **Status**: Unverified; the implementation pins the set with a walk test
  (D4). — **Method**: Source Search

## Proposed Solution

### Approach

A repository with a remote is identified by its normalised remote. Every clone
and worktree of it, on any machine in the tenant, is one owner, and a
repository document is identified by that remote and its path inside the
repository, with a URI that names no machine. Each clone is recorded as a
**checkout** of the owner: which host, which folder, and the folder's path hash.
The path hash keeps resolving, so no existing lookup, collection name or export
bundle changes meaning. A repository with no remote keeps today's path
identity unchanged.

Three rules carry the design: an owner is found by its remote or by any of its
checkouts' path hashes, never by name when a remote is known (D2); a walk
retires a document only when no live checkout still claims it (D4); and merging two
existing owners stays an explicit command (D5), as RDR-254 ruled.

### Technical Design

#### D1. The remote and its normal form

The client reads the main repository's remote: `git config nexus.identity` when
set (a URL, used as the remote), else `git remote get-url origin`, else the only
remote when there is exactly one. A remote that is a local path, a `file://`
URL or a loopback host counts as no remote.

Normal form, in order: strip the scheme (`ssh://`, `https://`, `http://`,
`git://`) and user info; turn scp-style `host:path` into `host/path`; lower-case
the host; map a forge's alternate ssh endpoint to the forge (`ssh.github.com`
to `github.com`, `altssh.gitlab.com` to `gitlab.com`, `altssh.bitbucket.org` to
`bitbucket.org`); drop any port; drop a trailing `/` and `.git`. For those three
forges, whose repository paths are case-insensitive, the path is lower-cased.
`git@github.com:Hellblazer/nexus.git`, `ssh://git@ssh.github.com:443/Hellblazer/nexus`
and `https://github.com/hellblazer/nexus` all become
`github.com/hellblazer/nexus`. No ssh configuration is read, so no `Match exec`
runs.

One function, `repo_identity.normalized_remote(main_repo) -> str | None`, owns
this, with a table-driven test of URL forms. `ci_base.slug_from_url` keeps its
CI job (the GitHub API wants case as written).

#### D2. Owner identity and lookup

`catalog_owners` gains `repo_remote TEXT NOT NULL DEFAULT ''` with a partial
unique index on `(tenant_id, repo_remote) WHERE repo_remote <> ''`. The owner's
`repo_hash` stays what it is on an existing owner: the path hash of the clone
that first registered it. It is never rewritten. An owner created with a remote
gets an empty `repo_hash`; its identity is the remote and its checkouts.

A new engine table, `catalog_owner_checkouts`, records each clone (D4), keyed by
host and root. Its `path_hash` column (`sha256(main_repo)[:8]`, today's rule)
is not unique: two hosts can hold a clone at the same path (two cloud sessions,
two Macs with one user name). `GET /owners/by_repo?repo_hash=H&host=K` answers
the owner whose `repo_hash` is H, or that has a live checkout on host K with
`path_hash` H; the client always sends its own host key. Every existing
`owner_for_repo` caller, the legacy collection-name parsers and the import path
therefore resolve a registered clone's path hash to the shared owner. A new
`GET /owners/by_remote?remote=R` answers the owner holding R. Every indexer
registers its checkout before it names a collection, so a clone that was never
registered is registered, not synthesised a name (`nx index rdr` names its
collection first today, `commands/index.py:4196`; that order changes).

Registration (`ensure_owner_for_repo`, `_catalog_hook`, the in-repo `nx index
md`/`rdr` path) becomes one client function, `resolve_repo_owner(main_repo)`,
and one engine route, `POST /owners/checkout`, with `{name, path_hash, root,
host, repo_remote}`, in one transaction:

1. **Path hash hit** (owner or checkout). If that owner's `repo_remote` equals R,
   or R is empty: upsert the checkout, done. If the owner has no remote and R is
   held by no other owner: set the owner's `repo_remote` to R (the **claim**),
   upsert the checkout, and run D5's URI rewrite. If R is held by another owner
   B: stay on this owner, upsert the checkout, and answer `fold_with: B`; the
   client prints the fold command (D5) on every run until it is run. If the
   owner's `repo_remote` is a different non-empty remote (the folder was
   deleted and re-cloned from another repository, or `git remote set-url`):
   deactivate this host's checkout at this root, treat the hit as a miss and go
   on to step 2. The old owner keeps its documents; the printed line names both
   remotes.
2. **Remote hit** (R non-empty, path hash missed): upsert a checkout under the
   owner holding R, done. This is the second clone, the cloud session and the
   worktree-less scratch clone.
3. **Both missed**: create an owner with `repo_remote` = R (empty `repo_hash`
   when R is non-empty, the path hash when R is empty, as today), and the
   folder's base name. If that name is taken, the name is
   `<folder>-<path hash>`, as RDR-254 names a split owner, and no existing owner
   is touched.

The engine never matches an owner by name when the request carries a remote or
when the named owner has one. Name-first matching stays only between requests
and owners that both lack a remote, which is today's rule for repositories
without a remote. An upsert from an older client that carries no remote and
matches, by name, an owner that has one, returns that owner and writes nothing:
no hash, root or remote is overwritten. That leaves such a client where it is
today (joining a same-name owner), never worse, and the capability flag lets a
new client refuse an old engine.

`catalog_owners.repo_root` keeps its write rule (filled only when blank,
`backfill_owner_root`). Its readers move to D4's resolver; the split test in
`repo_owner_name` is replaced by step 3.

#### D3. Repository document URIs

For an owner with a `repo_remote`, a document's URI is
`nx-repo://<repo_remote>/-/<file_path>`, for example
`nx-repo://github.com/hellblazer/nexus/-/src/nexus/indexer.py`. The `/-/`
separator marks where the repository ends, because remote paths have no fixed
depth (GitLab subgroups); GitLab reserves the `-` segment for the same reason.
An owner with no remote keeps `file://`.

The derivation moves into one function per language: Java `deriveSourceUri`
takes the owner row (root and remote) instead of the root, and a new SQL
function `nexus.derive_repo_source_uri(p_owner, p_file_path)` replaces the
inline `'file://' ||` concatenation in the next redefinition of
`catalog_reconcile_commit`, whose latest body is the vectors-095 one. For a
remote owner the containment guard after it checks that the normalised
`file_path` is relative and has no `..` segment, in place of the root prefix
test. `hints.py`'s predicate calls a client mirror; Java, SQL and Python share
one test vector. Two clones of one remote derive the same URI for the same file,
so the live-URI unique index and the reconcile's cross-owner arm (b) keep
working.

#### D4. Checkouts, the resolver, and retirement

`catalog_owner_checkouts (tenant_id, tumbler_prefix, host, root, path_hash,
remote, head_hash, last_walked_at, deactivated_at)`, primary key `(tenant_id, tumbler_prefix,
host, root)`, under the tenant row-level-security policy the other catalog
tables use. `host` is the client's host key (`identity/hostname.this_host`,
RDR-253). The table lives in the engine, not in a client file, for three
reasons: the path-hash lookup in D2 must answer for every client and for import
and recovery; the fold hint needs to see checkouts from every host; and RDR-137
made the catalog the only repository registry. A checkout whose root is gone is
deactivated by the next run on its own host; rows from other hosts are only
read. Owner move, fold and deactivate carry an owner's checkouts with it.

**The resolver.** One client function, `local_checkout(owner) -> Path | None`,
returns the most recently walked live checkout on this host whose root exists
and whose path hash still matches; with no checkout rows on this host (an owner
not re-indexed here since upgrade) it falls back to the owner's `repo_root` when that
exists and its path hash equals the owner's `repo_hash`, which is today's
behaviour. `local_path(document) -> Path | None` joins the result with the
document's `file_path`. Every reader in the survey goes through one of the two.
A reader that gets `None` says the file is not on this machine and never
concludes that it is gone. A test walks `src/nexus` for `file://` parses and
`repo_root` joins applied to repository documents and fails on any that bypass
the resolver, so the reader set is derived by the test, not listed here.

**Claims and retirement.** A new table `catalog_document_claims (tenant_id,
doc_id, checkout)` records which checkouts hold each live row of a remote
owner. A walk adds its checkout's claim to every row it saw. Every way a walk
can retire a row removes only its own checkout's claim: the two-walk sweep's
miss count, the content-hash `rename` fate (`vectors-095...xml:1038-1105`), the
client's fast path (`_gone_from_main_checkout`) and the explicit `deleted` rows
of a `--since-head` run. The row is retired, by the path it takes today, only
when no live claim remains; a `rename` moves links to the new row only then, and
otherwise the new row is simply a new document. A file two clones hold
survives either clone's branch switch.

A claim is live while its checkout is live. A checkout is deactivated by its own
host when its root is gone, and counts as expired when no walk has touched it
for 30 days (`CHECKOUT_EXPIRY_DAYS`), which covers a cloud session that ended;
its claims then stop protecting rows, and the next walk of any other checkout
retires rows left with no live claim. `nx catalog owners --checkouts` lists
expired checkouts and the rows only they held, before they expire.

When an owner claims a remote (D5), every live row gets a claim from the
checkout being registered, so legacy rows start protected by exactly one
claim, and a file deleted before the upgrade is retired by that checkout's next
walk as today.

A reconcile commit or `--since-head` run that names no checkout (an older
client) retires nothing on a remote owner; its present rows still register.

**The since-head base.** The git hook's `--since-head` run diffs from the
owner's single `head_hash` (`hooks.py:137`, `indexer.py:5053-5055`). With
several clones that base is another clone's commit, and the diff reports that
clone's added files as deleted. `head_hash` moves to the checkout row; an
owner with a remote reads and writes only the checkout's base, and the owner
column is kept for owners without one.

**reconcile-stale (nexus-j1gat).** A repository document is judged only through
the resolver. No checkout on this host gives `not_on_this_host`, which no
`--execute` arm takes. A missing file in a checkout that does not claim the row
is not evidence. An owner root that is absent here is `root_not_here`, not
`owner_root_gone`. The last rule does not depend on remote identity and ships
first (phase 0).

#### D5. Claiming a remote, and folding two owners

**The claim** (D2 step 1) rewrites the owner's root-derived `file://` URIs to
`nx-repo://` in the same transaction as setting `repo_remote`, with the rewrite
step of `CatalogMoves.moveOwner` generalised to take the target scheme. Aspect
and highlight rows that store the old URI are rewritten with it, as RDR-254's
move does. Documents keep their tumblers, links, aspects and highlights; no
chunk is touched, because no chunk carries a path. When two live rows of the
owner share a `file_path` (`refuseHeldUris` would refuse, and retrying would
never clear it), the claim first absorbs the row whose URI is not the
root-derived one into the one that is, with RDR-254's absorb, and lists both
tumblers in its answer. Because `moveOwner`'s test of "root-derived" accepts
any root (`CatalogMoves.java:685-718`), both rows can pass it; the survivor is
then the row whose `source_uri` is derived from the owner's current
`repo_root`, else the most recently updated row. A claim that fails for any other reason leaves the
owner unclaimed and on `file://`, and the next registration retries.

**The fold**: `nx catalog owners --execute fold --survivor <prefix> --folded
<prefix>`, reporting by default and writing only with `--no-dry-run --confirm`,
like RDR-254's move. The engine refuses unless the two owners hold the same
remote or the folded owner has none and the client has checked that one of its
live checkouts normalises to the survivor's remote. One transaction:

1. For each live folded row whose `file_path` the survivor also holds, absorb it
   into the survivor's row (the survivor keeps its tumbler; links are remapped).
2. For each live folded row with no counterpart, register it under the survivor
   with a new tumbler, remap its links onto the new tumbler
   (`remapLinksForMerge`), re-key its aspect and highlight rows, copy its chunk
   manifest (`catalog_document_chunks`, keyed by `doc_id`) to the new row, and
   keep its `physical_collection`, so its chunks stay where they are and stay
   searchable without re-embedding. The old row is trashed as an alias. The
   next walk of a survivor checkout re-registers the file into the survivor's
   collection by its ordinary path, reusing embeddings by chunk text hash. Phase
   2 tests that a re-homed document is returned by search before and after that
   walk.
3. Move the folded owner's checkouts to the survivor, clear its `repo_remote`
   and `repo_hash`, and deactivate it.

The report counts absorbed, re-homed and trashed rows and names every tumbler
that changed. `nx catalog owners` and every `nx index repo` print the fold for
each `fold_with` answer. The fold's survivor is the owner holding the remote;
the engine refuses the reverse. Checkouts record the normalised remote they
registered with, so `nx catalog owners` on any host can also name an
unclaimed owner whose checkout on another host reported a claimed remote.

A capability flag in `GET /version` gates the client: against an engine without
it the client keeps path identity and prints nothing new.

#### D6. What this RDR does not change

Branches. An owner holds, for each file, what the clone that last walked it
saw; D4's claim rule keeps one clone's walk from retiring another's files.
Indexing a named branch or pushed commits without the CLI is the later RDR that
RDR-274 scoped out, and will key on `repo_remote`. Curator documents (`nx index
pdf`) keep absolute `file://` identity.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| `normalized_remote` | `ci_base.slug_from_url` | New: the CI parser drops the host and keeps case for the GitHub API, which CI still needs. |
| Owner lookup | `GET /owners/by_repo`, `owner_for_repo` | Extend: the engine also answers through checkout path hashes; callers unchanged. |
| Owner registration | `ensure_owner_for_repo`, `_catalog_hook`, `doc_indexer` in-repo path, `repo_owner_name` | Replace with `resolve_repo_owner` and `POST /owners/checkout`. |
| URI rewrite on claim | `CatalogMoves.moveOwner` rewrite step | Extend: take the target scheme. |
| Absorb | RDR-254 absorb (`mergeDocuments` steps) | Reuse, in the claim and in the fold. |
| Fold | `moveOwner` fold (by target hash) | New route by owner pair; the hash fold cannot fold owners that hold path hashes. |
| Local file lookup | `resolve_path`, per-reader joins | Replace with `local_checkout` / `local_path`. |
| Walk retirement | `_gone_from_main_checkout`, reconcile sweep | Extend: remove only this checkout's claim; retire when no live claim remains. |
| Host key | `identity/hostname.this_host` (RDR-253) | Reuse. |

### Decision Rationale

The remote is what a user means by "the repository" and the only identity a
client without a folder can compute. Keeping the path hash and adding checkouts
beside it means no lookup, collection name or export bundle changes meaning, so
the switch needs no re-embedding and no bulk migration, and an older client
cannot undo it. Matching by remote or hash and never by name when a remote is
known is what stops the wrong owner being claimed. Per-checkout
claims and a per-checkout since-head base are what make one owner safe for
clones on different branches.

## Alternatives Considered

### Alternative 1: Keep path identity and link clones to each other

**Description**: Each clone stays its own owner; a `same-repo` link joins them
and search collapses linked owners.

**Pros**: No identity change, no migration.

**Cons**: Every document exists once per clone, with its own aspects and links;
search de-duplicates at read time; document addresses still name a machine.

**Reason for rejection**: It hides Gap 1 at read time and leaves Gaps 2 and 3.

### Alternative 2: Derive the repo hash from the remote

**Description**: Keep one key column and compute `repo_hash` as
`sha256("remote:" + remote)[:8]`; rekey existing owners on first registration.

**Pros**: Fewer new parts: no checkout table for lookup, no new route.

**Cons**: Every lookup by a path hash misses after the rekey: `nx index rdr`
synthesises a new collection name and re-embeds, recovery and import mint
rootless owners, and an older client writes the path hash back. The rekey is
found by name, so the first clone to register after upgrade can rekey the
wrong owner.

**Reason for rejection**: The first draft of this RDR chose it; the critique of
6de2813a6a traced each failure to a cited site.

### Alternative 3: One owner per remote and branch

**Description**: Key owners on `(repo_remote, branch)`.

**Pros**: Clones on different branches never share rows.

**Cons**: Every feature branch and worktree becomes an owner with a full copy,
which RDR-137 resolved worktrees to the main repository to avoid.

**Reason for rejection**: Branch-aware indexing belongs to the pushed-commit
RDR; the claim rule covers the working-tree case.

### Briefly Rejected

- **Resolve ssh aliases with `ssh -G`**: on this laptop it turns `github.com`
  into `ssh.github.com` and splits identity; it can also run `Match exec`.
- **Keep `file://` and fix only the resolver**: fixes Gap 3 and leaves every
  document's address naming one machine (Gap 2).
- **Checkouts in a client-local file**: other hosts' checkouts and the
  path-hash lookup for import and recovery would be invisible.
- **Fold split owners automatically**: merges identity without the user, which
  RDR-254 ruled out; the fold is one printed command.

## Trade-offs

### Consequences

- Positive: one owner and one copy of each document for every clone of a
  repository in a tenant; document addresses that mean the same on every
  machine and to the remote endpoint.
- Positive: nexus-j1gat closes on its own in phase 0.
- Negative: until a user runs a printed fold, a pair of owners for one remote
  stays two owners (as today).
- Negative: a repository renamed or transferred on its forge gets a new remote;
  its owner refuses the new remote (D2 step 1) until the user runs the move or
  sets `nexus.identity`.

### Risks and Mitigations

- **Risk**: a URL form normalises differently on two machines and one
  repository becomes two owners.
  **Mitigation**: the forge endpoint table, the `nexus.identity` override, and
  the fold hint that names the pair.
- **Risk**: a reader missed by the survey still joins `repo_root`.
  **Mitigation**: the D4 walk test fails on any bypass.
- **Risk**: two different repositories normalise to one string.
  **Mitigation**: paths are lower-cased only for the three named forges; the
  table is a constant with a test.
- **Risk**: checkout rows from short-lived hosts (cloud sessions) accumulate.
  **Mitigation**: each row is small and keyed by host; `nx catalog owners
  --checkouts` lists them and the owner's deactivate removes them. Pruning
  another host's rows is left out on purpose, since no host can see another's
  disk.

### Failure Modes

- Engine lacks the capability flag: the client keeps path identity and URIs stay
  `file://`; `nx catalog owners` shows an empty remote column.
- A claim fails: the owner stays unclaimed on `file://`, in one transaction, and
  the next registration retries; a duplicate `file_path` no longer blocks it
  (D5).
- Remote changed under a claimed owner: registration refuses with both remotes
  named and indexes nothing new for that clone until the user acts.
- No checkout on this host: readers say "not on this machine"; search still
  returns the document from T3 with its `nx-repo://` address.

## Implementation Plan

### Prerequisites

- [ ] All Critical Assumptions verified (the cloud-session `origin` spike first)
- [ ] RDR-274 boundary confirmed with its reviewer

### Phases

0. **reconcile-stale** (D4 last rule): an absent owner root is `root_not_here`
   and no arm takes it. Closes nexus-j1gat; independent of the rest.
1. **Normal form** (D1): `normalized_remote` and its table test; no behaviour
   change.
2. **Engine** (D2, D3, D4 tables): `repo_remote`, `catalog_owner_checkouts`,
   `catalog_document_claims`, checkout `head_hash`, the two lookup routes, `POST /owners/checkout`,
   `derive_repo_source_uri` and the reconcile redefinition with the new
   containment rule, the claim, the fold, the capability flag; tests against
   Postgres for each D2 case, the claim with a duplicate `file_path`, and the
   fold's re-home.
3. **Resolver and retirement** (D4): `local_checkout` / `local_path`, readers
   moved, the walk test, claim-based retirement on every retire path, the
   per-checkout since-head base, register-before-naming in every indexer.
4. **Client switch** (D2 client, D5 hints): `resolve_repo_owner`, fold hints;
   an end-to-end test with two clones of one remote on two branches (walks,
   branch switches and post-commit hooks in both), one fork under the same
   folder name, one RDR-254 split owner, a folder re-cloned at the same path
   from another remote, two hosts with one path, and an older client
   registering and committing against a claimed owner.

Phase 3 lands before phase 4, so no owner gains a second clone's documents
before readers and retirement honour checkouts.

## Open Questions

- Are self-hosted forges in use whose paths are case-insensitive and need
  adding to D1's table?
- Should `nx catalog backfill`'s inline path hash (`commands/catalog.py:1244`)
  move onto `_repo_identity` in phase 4, or retire with the legacy `repos.json`
  path?
