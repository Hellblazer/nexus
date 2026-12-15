---
name: release
description: Use when cutting a client release (conexus on PyPI): version bump, release branch and PR, the gates before the tag, tag, publish. This skill IS the release checklist and its authority; AGENTS.md points here.
---

# Release Checklist

Follow every step, in the order of "Order: one gated sha" below. Do not skip or reorder.

**This file is the authority for cutting a release.** `.claude/rules/releases-and-engine.md` § Cutting a release and AGENTS.md point here; neither is a parallel copy. `docs/contributing.md#release-process` keeps rollback, break-glass and one-time setup. History, incident narrative and measurements that used to sit in this file are in [`docs/agents/release-gates-history.md`](../../../docs/agents/release-gates-history.md); every rule stays here. The plugin-only fast lane is in [`docs/agents/plugin-only-fast-lane.md`](../../../docs/agents/plugin-only-fast-lane.md).

## Order: one gated sha

Every gate judges one commit, the release commit, and the cut bead records it before the first gate runs. Step labels keep their old numbers; this is the order the steps run in:

| # | Steps | What happens |
|---|---|---|
| 1 | 7 | Cut the release worktree off `origin/develop` and merge `origin/main` into it |
| 2 | 0 | Engine freshness. A release that pairs with a new engine tag moves the engine pin and `tests/ddl_ceiling.toml` here |
| 3 | 2, 3, 4, 4a, 4b, 5 | Docs audit, the eight version targets, the changelog fold, the privacy date, the wire-ledger move to Shipped, `uv sync` and the constraints regen |
| 4 | 5a | One `chore(release)` commit holds all of it, the relay attestation included. Record `RELEASE_SHA` and its tree on the cut bead |
| 5 | 8, 7b (push and open) | Cheap checks first: the version greps and the parity and constraints tests, then push and open the release PR, so PR CI runs beside the gates and not after them |
| 6 | 0c, 8b, 1 | Preflight, the MinerU weights upload (only when 0c's `mineru-weights-published` leg is red; otherwise a no-op), the battery |
| 7 | 6d, 6e, 6f | Migration branch (conditional), upgrade rehearsal, cloud leg |
| 8 | 7b (merge), 8a, 9 | Merge when the gates and PR CI are green, optional `source.sha`, tag |
| 9 | 10, 11, 11b, 11c, 12, 12a | Publish, back-merge, post-publish gates, local install, curation report |

Before every gate run (0c, each battery leg, 6e, 6f) run this in the release worktree, and paste the sha with the gate's evidence on the bead:

```bash
: "${RELEASE_SHA:?set it from the cut bead}"
{ [ "$(git rev-parse HEAD)" = "$RELEASE_SHA" ] && [ -z "$(git status --porcelain)" ]; } || { echo "not the gated tree"; exit 1; }
```

Each Bash call starts without your variables, so read the sha from the cut bead and set it in the same call. `git status --porcelain` lists an untracked file that `.gitignore` does not cover, so such a file makes the check refuse: delete it, ignore it, or commit it (a commit voids gates, per the table below). `lab-remote` copies the worktree's HEAD and its uncommitted changes (as unstaged), so a gate that ran on a dirty tree judged bytes nobody will tag.

Why the release commit comes first. These are measured from the scripts, not guessed:

- The 0c verdict marker is bound to `HEAD` and a clean tracked tree; the battery's `--skip-preflight` refuses any commit made after 0c.
- `wire-ledger-shipped` is NOT-APPLICABLE until `pyproject.toml` is newer than the newest `v*` tag, so before the bump it passes over nothing; it only checks Step 4b's work on the bumped tree.
- `tests/test_engine_version.py::test_pinned_floor_is_current` reads the engine pairing from the newest released `CHANGELOG.md` section: a pin bump with no section yet is red at 0c.
- `migration-rehearsal/run.sh --package-upgrade` (leg `pkgup`) picks its starting release by dropping the tag equal to the tree's own version. On an unbumped tree that drops the newest release and tests the hop from the one before it.
- The cheap checks (Step 8's greps and the parity and constraints tests) and the PR's CI run on the release commit too, and they cost far less than a gate, so they go before the long gates: a red there is fixed like any gate red, under the table below, before 6e is started.
- The `resolve` leg reads `src/nexus/_install/constraints.txt`, which Step 5 regenerates. 6e refuses a wheel whose version is already on PyPI (exit 2), so it needs the bump. 6f reads the `## Shipped` ledger entries Step 4b writes.

The tag lands on the merge commit of the PR. When `origin/main` has no commit the branch lacks, that merge commit's tree equals the gated tree; Step 9 refuses to tag otherwise. When main has moved, merge it into the branch again and treat what it brought as a change class below.

## What a change voids

A commit made after a gate ran voids the gates its row marks. A voided gate reruns, whole, on the new `RELEASE_SHA` before the tag; the bead then names the new sha and the gates that reran. A commit that touches several classes voids the union. A partial run (`--only`, `--from-version`) is an iteration and voids nothing it did not judge, but it clears nothing either (see "Iterate, then gate").

`V` = rerun. `-` = the gate does not read that input. `?` = judgment: rerun unless you can name, on the cut bead, why the changed lines are outside what the gate exercises.

| Change class | 0c | lsg | pkgup | mvv | dual | resolve | plugins | 6e | 6f |
|---|---|---|---|---|---|---|---|---|---|
| Engine pin (`src/nexus/engine_version.py`) | V | V | V | V | V | - | V | V | V |
| Upgrade-path code (`src/nexus/upgrade*`, `upgrade_ladder`, `upgrade_data_move_wait`, daemon spawn env) | V | V | V | V | V | - | V | V | ?(1) |
| Other wheel code (`src/nexus`, and the wheel-shipped `conexus/plans`, `conexus/daemon`, `dt/scripts`) | V | V | ?(2) | V | V | - | V | ?(2) | V |
| `pyproject.toml` beyond the version lines, `uv.lock`, `constraints.txt`, `overrides.txt` | V | V | V | V | V | V | ?(6) | V | V |
| `service/` (engine source) (3) | V | V | - | - | V | - | - | - | V |
| `scripts/build-gate-jar.sh` | V | V | - | - | V | - | - | - | V |
| `scripts/check_wire_contract_pairing.py` (0c's pairing check; `tests/e2e/lib/cloud_leg.py` imports it) | V | - | - | - | - | - | - | - | V |
| `scripts/check_*.py` other than that one (the preflight's own checks; the row above is not covered by this glob) | V | - | - | - | - | - | - | - | - |
| Plugin surface (`conexus/` except `plans/` and `daemon/`, `sn/`, `tool-spill/`, `prose-edit/`, `marketplace.json`) | V | - | - | - | - | - | V | - | - |
| `tests/plugin-audience.yaml` | V | - | - | - | - | - | V | - | - |
| `mcpb/` | V | - | - | ?(7) | - | - | - | - | - |
| `.github/` (CI runs it on the PR) | V | - | - | - | - | - | - | - | - |
| Docs or changelog only | V | - | - | - | - | - | - | - | ?(4) |
| Tests only (other than the two rows above) | V | - | - | - | ?(5) | - | - | - | - |

A change class with no row here voids every gate. That includes any other file under `scripts/`, `tests/e2e/` aside from a gate's own files (below), and a new top-level directory.

0c reruns on every new sha: its checks read the ledger, the changelog, the pin and the tests, and its marker is bound to `HEAD`. Reading each column from the scripts:

- `lsg` and `dual` run `uv run nx` from the tree and boot the gate jar built from `service/`, stamped from the pin constants. `pkgup`, `mvv` and 6e install the tree's wheel and the pinned, published engine bytes, not the jar. `resolve` reads `pyproject.toml` dependencies, `constraints.txt` and `overrides.txt` and nothing else of the tree. `plugins` runs the four plugins' static checks and, for conexus, its hooks with the checkout's `nx` (`plugin-out-of-repo-gate.sh`'s behaviour pass), judged against `tests/plugin-audience.yaml`, so it reads the wheel's code as well as the plugin directories. 6f installs the candidate wheel, boots the gate jar for its local slot and reads `docs/wire-contract-pending.md`.
- The plugin-surface row is the plugin-only battery's own rule (`release-battery.sh --plugin-only` skips `lsg`, `pkgup`, `mvv`, `dual` and `resolve` for a diff that leaves the plugin surface).

1. 6f installs the wheel and drives write paths and ledger routes; it does not run `nx upgrade`, but its local slot boots an engine through the daemon spawn path. Judgment.
2. `pkgup` and 6e reach upgrade, init-convergence, doctor and search. `conexus/plans` and `conexus/daemon` are package data the wheel ships, not command modules (init seeds the plans; the daemon install reads its templates), so a change there is judgment on the same terms. A change to a command module they do not call is unlikely to change their verdict, but no script enforces that: name the module and the reason on the bead, or rerun.
3. A release tree carries no engine source past the pinned tag (Step 7b), so on a release branch this class cannot stand: it means a new engine cut and the engine-pin row. The cells say what the gates read.
4. A ledger edit (`docs/wire-contract-pending.md`) voids 6f, which selects its routes from the `## Shipped` entries; a changelog edit does not.
5. `dual` runs the three `keyed_voyage` tests of `tests/test_integration.py`; a change to those voids it.
6. The hooks run in the environment `uv run` resolves from `uv.lock`; a lock change that touches nothing the hooks import is judgment.
7. `mvv` drives the wheel and its install shapes, not `mcpb/`, but a parity test pins `mcpb/src/bootstrap.py` against its retry signature; a change under `mcpb/src` is judgment, a version-line change is not.

A change to a gate's own script, library or fixture voids that gate whatever its row says: `tests/e2e/*` and `tests/e2e/lib/*` for the leg, `scripts/upgrade_rehearsal*.py` and `scripts/upgrade_boot_writes.py` (the seeder, which is also part of the seed-cache key) for 6e, `tests/fixtures/bft-to-smr.pdf` for `mvv`, `tests/e2e/plugin-out-of-repo-allowlist.txt` for `plugins`. The table covers commits. PyPI, package indexes and the Voyage key change with time too (`resolve`, `mvv`, `pkgup` and `dual` read them); a rerun for that reason is the releaser's call. The cells come from the scripts as of this commit: a gate that grows a new input changes its column, so update the row in the same change.

## Iterate, then gate

A gate run clears the tag only when it runs on the sha you mean to tag. Everything before that is iteration, and iteration is cheaper than the gate.

- While a leg or start is red, iterate on the failing part alone, on the fix branch. One battery leg: `tests/e2e/release-battery.sh --only <leg>` (its closing line reads `RELEASE BATTERY PASSED (PARTIAL: ... not a release verdict)`), or that leg's own command from Step 1. One 6e start: `lab-remote -c lab-m -- tests/e2e/upgrade-rehearsal.sh --from-version <start>` (it ends NOT THE RELEASE GATE). Neither clears anything.
- Start no gate run on a tree that still has a fix in review.
- Run each voided gate once, on the final sha, after the table has told you which they are.
- Battery rounds (Sam, 2026-09-06, T2 `nexus/qo7ie.36-census-feedback_test_runs_before_push`, after a day of one stale pin per hour-long gate): run the whole battery to completion and collect every red, fix once, then rerun only the reds. Each leg is its own background job, so a red at minute 25 is triaged while the rest run. A fix is a commit: the table decides which already-green legs it also voids, and those rerun with the reds in the one final run.
- Sam, 2026-12-14: "you run the rehearsal N times and another release is N + 1."

6e specifically. A gate run is every start on `RELEASE_SHA`, as the serial run or the parallel form (Sam's ruling, T2 `nexus/sam-ruling-parallel-6e-2026-12-14`; Step 6e). A red start is iterated alone: `--from-version 7.76.0` for the PCI start, `--from-version 8.2.0+engine-first` for the constructed bundle start, and so on; a start that passes that way is a trial and the gate still has to run. Do not start the gate run while any fix for a red start is in review, and finish the fixes before it, because a code change after it voids it (the table: upgrade-path code and other wheel code both mark 6e). An engine-time run of this gate, which engine-release Step 5b.1 asks for, is iteration; the client-time run on `RELEASE_SHA` is the gate. A development run with `--engine-jar` is iteration too. A hand `--from-version` run carries no run id and never merges, so it stays a trial; only the parts the parallel script launches under one run id clear the gate.

## Rulings this skill carries

The Sam rulings found that the steps rely on (T2 was searched for each row; "none found in T2" means the search found no record). "Standing" holds until Sam moves it; "one cut" was a decision for that cut. Entries cite the T2 project `nexus` unless noted.

| Ruling | T2 title or source | Date | Standing | Step |
|---|---|---|---|---|
| The pin is one engine identity, not a minimum (Sam; older records say Hal) | `engine-release` skill, `docs/agents/engine-service-release.md` | 2026-07-15 | standing | 0 |
| First-run UX gate: no cut with an untriaged first-run finding | `nexus/first-run-ux-triage` (the record) | 2026-11-10 | standing | 0c |
| Rehearse a change to the cut machinery in isolation; build the missing rehearsal, do not file it | memory `feedback_release_and_develop_ci` | 2026-08-30 | standing | 0c |
| A peer's held-back finished item goes to Sam in one line at the cut announcement | memory `feedback_release_and_develop_ci` | 2026-10-25 | standing | 0c |
| No lint bucket in the preflight; no hand unit suite and no integration family in the battery | `nexus/release-pipeline-audit-2026-11-10` (nexus-jh1f2 audit, cuts 3 to 5) | 2026-11-10 | standing | 0c, 1 |
| Paired-acceptance rows are advisory | none found in T2 | 2026-09-04 | standing | 1 |
| Battery rounds: collect every red, fix once, rerun the reds | `nexus/qo7ie.36-census-feedback_test_runs_before_push` | 2026-09-06 | standing | 1, iterate |
| Formula-PDF check on the candidate wheel before the tag | `nexus/sam-ruling-855-go-2026-11-21` | 2026-11-21 | standing | 1, 11c |
| 6e is blocking; the seven limits (10 s silence, three `nx upgrade` ceilings, doctor, search, package upgrade) | nexus-f3yqd.5, relayed by halcyon (none found in T2) | 2026-11-10 | standing | 6e |
| The seed cache is on by default and a run that uses it is the gate | by dialog in halcyon's session; the work is recorded in `nexus/6e-seed-cache-proof-2026-11-16` | 2026-11-16 | standing | 6e |
| Pre-PCI rung line of 420 s, report only | nexus-518aj (none found in T2) | 2026-12-10 | standing | 6e |
| Count a stamp-wait red as passed (item 1); release note and a 600 s ceiling (item 2) | `nexus/sam-ruling-870-step6e-2026-12-07`; scope: `nexus/sam-ruling-870-stamp-wait-exemption-scope-2026-12-14` ("only") | 2026-12-07, 2026-12-14 | one cut (8.7.0); it does not carry to later cuts and the live 6e text no longer states it | 6e |
| PCI keep check judges from the stop (item 3); rerun the 7.76.0 start (item 1) and fix the search wait before 8.8.0 (item 2) | `nexus/sam-ruling-880-step6e-2026-12-14` | 2026-12-14 | item 3 standing; items 1 and 2 one cut (8.8.0) | 6e |
| 1200 s for every start's `nx upgrade` (item 1); the engine's autovacuum fix goes in the next engine cut (item 2) | `nexus/sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14` (supersedes `nexus/sam-ruling-880-776-ceiling-2026-12-14`) | 2026-12-14 | item 1 standing until moved; item 2 one cut | 6e |
| Local data-move pace near 0; a measured run before the tag | `nexus/sam-ruling-880-local-move-pacing-2026-12-14` | 2026-12-14 | pace standing; the measured run is the cut that ships it, and 6e records it | 6e |
| The 6e gate may be per-start runs on different hosts whose verdicts a merge combines | `nexus/sam-ruling-parallel-6e-2026-12-14` | 2026-12-14 | standing | 6e |
| Iteration: "you run the rehearsal N times and another release is N + 1" | halcyon's session (none found in T2) | 2026-12-14 | standing | iterate |
| Cloud leg on the candidate, in an announced window, test tenant only | `nexus/sam-ruling-cloud-leg-and-test-seats-2026-11-19` | 2026-11-19 | standing | 6f |
| The plugin ledger check (pinned-tag freshness, `conexus/PENDING_RELEASE.md`) blocks a PR into main; `NX_LEDGER_MODE=block` rests on it | `nexus/sam-ruling-rdr258-plugin-ledger-release-gate-2026-11-27` | 2026-11-27 | standing | 0c |
| Plugin-only lane: no hand unit suite, PR opens before the battery | `nexus/sam-ruling-fast-lane-trim-2026-11-18` | 2026-11-18 | standing | fast lane |
| One version across sessions; a restart keeps names; ready replies are one-way; no `uv cache clean` | memory `feedback_release_and_develop_ci` § coordinated_upgrade_restart | 2026-10-22, 10-31, 11-19 | standing | 12 |
| The releaser is Sam; his go for a named release lets the AI push that release's tags | `engine-release` skill Step 4 | standing | standing | 9 |

## Steps

**Numbering note.** Cleanup step 11 (nexus-0r1uz) removed Step 1c, Step 6, Step 6b and Step 6c with the scripts they ran; the numbers were left as they were. The battery is six legs behind one preflight: the fresh-install MVV (mvv), the package-upgrade convergence MVV (pkgup), the local-service gate (lsg), the dual-embedder gate (dual), the constraints resolve gate (resolve) and the plugin out-of-repo gate (plugins). Steps that remain, in the order they run (the Order table above is the same list, and a test keeps the two equal; 7b appears twice, its push-and-open half and its merge half): 7, 0, 2, 3, 4, 4a, 4b, 5, 5a, 8, 7b, 0c, 8b, 1, 6d, 6e, 6f, 7b, 8a, 9, 10, 11, 11b, 11c, 12, 12a.

**RDR-237 prerequisite (the release that first carries MinerU-only extraction).** That release (every PDF through MinerU, the old extractor removed, no default-on MinerU end-to-end check in PR CI) has one more prerequisite, checked before Step 1 and not discovered at Step 11c: the RDR-237 Minimum Viable Validation (nexus-tr1rj.6, real MinerU on the laptop and chas, numbers in T2 `nexus_rdr/237-mvv-<date>`) must be done and its bead closed before the tag. After the publish, Step 11c's formula-PDF check on the published bytes is required as well (default-on; a skip needs a recorded reason). Later releases need only Step 11c's check.

### Where to run the battery

In the release worktree, on the release branch, never in the shared primary checkout. `docs/agents/worktrees.md` (the reference copy of AGENTS.md § "Worktrees: one session, one worktree") rule 4 carries the reason and the incident: rule 9 fast-forwards the primary on every push to `develop`, and a tree that moves mid-battery changes what the remaining legs build and gate. Step 7 cuts that worktree first, so every gate builds and judges the tree that ships.

### 7. Cut the release branch (first; the PR and merge are Step 7b)

Per the marketplace-pinned-source playbook (also used by `Hellblazer/palinex`), release commits go through a PR: CI gates the bump before it lands on main, with no direct-to-main exception. Base the branch on DEVELOP, not main: a release PROMOTES develop's accumulated state to main (CLAUDE.md: "releases promote develop to main via merge"), and a branch off main would omit develop's unmerged fixes. The primary checkout keeps develop checked out and is never edited or switched (AGENTS.md worktree rules 2 and 3), so the branch lives in its own linked worktree cut off `origin/develop`, with no checkout of develop.

```bash
git fetch origin develop main
# Read develop's tip CI before cutting on it; a red is diagnosed first, never carried into the release PR (7.46.0: fix, rebase, force-push, second PR cycle).
gh api repos/Hellblazer/nexus/commits/$(git rev-parse origin/develop)/check-runs --jq '.check_runs[] | [.name, .conclusion] | @tsv'
# Run the next two lines FROM THE PRIMARY: the relative path ../nexus-wt is the
# primary's sibling directory and resolves nowhere else (from another worktree,
# spell the primary's absolute path):
git worktree add -b release/vX.Y.Z ../nexus-wt/<session>-release origin/develop
cd ../nexus-wt/<session>-release   # everything below runs here

# PRE-MERGE MAIN FIRST (added 2026-07-04, learned on v6.3.1): a release branch
# based on develop ALWAYS conflicts with main's release-only files (the eight
# bump targets from Step 3, both changelogs, the engine pin) because release
# bumps land on main and never merge back to develop. GitHub cannot build the
# PR merge ref while CONFLICTING, so PR checks silently never run ("no checks
# reported"): the conflict must be resolved BEFORE the bumps, or you resolve
# it under pressure post-PR. Resolve by construction:
git fetch origin main
git merge origin/main   # resolve: changelogs = union (fold main's released
                        # sections in, verbatim; verify with a diff of the
                        # section against origin/main, not by eye: a truncated
                        # fold is silent history loss); everything else will be
                        # re-bumped in Step 3 anyway. Then run `uv sync`.
```

Also expect develop's manifests and engine pin to be OLDER than the last release (they were never bumped on develop): Step 3 bumps from whatever is present, so bump by pattern, not by exact-previous-version string match.

### 0. Engine-freshness gate (PREREQUISITE — the two-lifecycle check)

The Java **engine-service** is a SEPARATE release artifact from this PyPI release: its own `engine-service-vX.Y.Z` tag fires `engine-service-release.yml`, version is tag-stamped (no manifest bump), and it is **decoupled from the luxe6 / RDR-155-P4a develop release boundary**. This PyPI release pins ONE engine IDENTITY, `REQUIRED_ENGINE_VERSION` (`src/nexus/engine_version.py`) — the engine the release was built and gated with, installed on EVERY path (fresh init AND upgrade). It is NOT a compatibility minimum and NOT a range (Hal directive 2026-07-15). `PINNED_SERVICE_TAG` (`src/nexus/daemon/binary_install.py`, the exact tag a fresh local `nx init` install downloads) is DERIVED from it, not an independently hand-typed literal — there is no floor/exact split to reason about, bumping the one constant moves both together, by construction.

**This is a BLOCKING command, not a prose eyeball-check** (nexus-i5c2u):

```bash
uv run python scripts/check_engine_release_floor.py
```

If it exits non-zero, STOP — do not proceed with the PyPI release. The gate fails in TWO directions and the remedy differs:

- **cloud BEHIND the pinned identity** → EITHER conexus has not deployed it yet (surface the deploy relay and wait), OR this is a **PAIRED release** (Sam's directive 2026-08-02, older records say Hal: the floor bump rides the SAME release as the engine's deploy, and the deploy relay fires at client-tag push, parallel with the PyPI publish — see .claude/rules/releases-and-engine.md § Engine-service release). For a paired release, cloud-behind is the EXPECTED pre-tag state ONLY on the non-additive branch — when every wire-ledger `## Unshipped` entry leads with `[additive]`, prefer deploying the engine BEFORE the client tag (nexus-1emxn; Step 9 carries the branch decision) and this state never arises. Otherwise mechanized via `--paired-deploy` (nexus-k1c08):
  ```bash
  uv run python scripts/check_engine_release_floor.py --paired-deploy engine-service-vX.Y.Z
  ```
  Name the EXACT tag this release pairs with — never a guess. The flag accepts a below-floor cloud solely where that tag independently verifies as (a) a published, non-draft GH release carrying the `nexus-service-linux-amd64` asset (`gh release view` — a missing/failing `gh` fails the gate, it does not pass it), (b) exactly equal to `REQUIRED_ENGINE_VERSION`, (c) the newest published `engine-service-v*` tag, and (d) authored within 72h (`--paired-tag-max-age-hours` to override); the wire-contract ledger and the DATA EFFECT relay must also pass. Any single miss stays red with a named reason — this is a stricter, mechanized check, not a looser one. On acceptance it prints an explicit "PAIRED MODE" acknowledgment naming both versions and the POST-TAG VERIFY obligation. Do that verify: once the deploy lands, re-run the SAME command WITHOUT `--paired-deploy`. A still-behind cloud at that point is real drift, escalate loudly, do not re-arm the flag to silence it.
- **a gated engine tag was never pinned** (`REQUIRED_ENGINE_VERSION` behind the newest published tag) → bump `REQUIRED_ENGINE_VERSION` to that tag (this alone also moves `PINNED_SERVICE_TAG`). This is the local-install delivery failure: cloud users get the deployed engine regardless, local-mode users get ONLY what this constant names, so an unpinned tag reaches nobody. When the unpinned tag carries engine halves of features whose CLIENT halves ship in THIS release, the bump into this release is mandatory, not optional — floor-lag ships a client whose pinned engine lacks the engine halves of its own features (the 7.1.0/v0.1.62 inversion).
- **the release bumps `REQUIRED_ENGINE_VERSION`** (the bullet above, or any pin move) → read the `bundle-canary` job of that tag's engine release run (`gh run list --workflow=engine-service-release.yml --branch=<tag> --limit 1`, then `gh run view <id> --json jobs` and the job's summary; a call is a job of that run, and `gh run list --workflow=engine-bundle-canary.yml` shows only hand dispatches) and carry its measured count into `tests/ddl_ceiling.toml` `[python_unit] migration_ddl_per_worker` in the release commit, with the reason (the bundle's PostgreSQL or pgvector change, from the summary) in the commit message; a canary warning "changes migration DDL from P to T" names the new value T. No such job (the tag predates the canary): dispatch it by hand (`gh workflow run engine-bundle-canary.yml --ref develop -f tag=<tag>`), never while a `bundle-canary` job is running; the release PR's CI is otherwise the first to measure the new bundle (conexus 8.3.0, 2431 to 2578).

Re-run (without `--paired-deploy`) until it exits 0 — including the post-tag verify for a paired release.

`release.yml`'s own copy of this gate runs `--paired-deploy-auto` (nexus-gc9ir) instead of bare — it derives the candidate tag from `REQUIRED_ENGINE_VERSION` itself and only engages the paired-acceptance path when the cloud is actually below floor, so the workflow no longer red's during a paired release's expected parallel-deploy window. This pre-tag human invocation still uses the explicit `--paired-deploy <tag>` form above — name the tag deliberately here, where you already know it.

**The core tradeoff:** paired acceptance (either flag) proves the engine TAG is legitimate — it does not prove the deploy has actually landed. That's an accepted gap, and no automation backstops it: the only check that the deploy landed is the human POST-TAG VERIFY (re-run `check_engine_release_floor.py` bare once the deploy lands, as the acceptance message directs). See `check_engine_release_floor.py`'s module docstring for the full statement.

**Known CI-side failure mode, no bypass by design:** the workflow's `--paired-deploy-auto` invocation has no bypass flag, so a non-additive `docs/wire-contract-pending.md` `## Unshipped` entry fails that step CLOSED during a paired release, before the tag/cloud checks even run — correctly, do not ask for a CI-side bypass. **Re-running the SAME tag via `workflow_dispatch` does NOT fix this** (nexus-55r6o) — the checkout pins the tag's immutable tree, and the ledger check reads the ledger off that same frozen tree, so a same-tag retry re-reads the identical blocking entry and fails identically. Real remedy: (a) cut a FRESH client tag whose tree carries the ledger fix (a new release, not a retry of the failed one), or (b) implemented (nexus-55r6o): ci.yml's `release-ledger-gate` job runs the identical ledger-only check (`check_engine_release_floor.py --ledger-only`) on EVERY PR targeting main, before any tag exists — not narrowed to `release/*`-named branches, so a hand-named branch promoting to main is covered too. **This is mechanically MERGE-BLOCKING, not advisory:** the job is wired into `pytest-gate`'s `needs:`, and `pytest-gate` is main's actual required branch-protection check — a release PR with a blocking entry fails CI on Step 7 and cannot merge, no separate GitHub repo-settings change needed. Because the ledger this job reads is repo-GLOBAL, this is deliberately broad friction: a single non-additive `## Unshipped` entry blocks EVERY PR to main, not just the eventual release PR, until its client half ships or a human edits the ledger — intended, matching the ledger's own philosophy of surfacing an unshipped both-halves commit as a standing risk, not a tag-time surprise.

Supplementary context (useful when deciding whether recent `service/` work is cloud-relevant, but the script above is the actual gate):

```bash
git tag -l "engine-service-v*" | sort -V | tail -1          # last engine tag
git log --oneline <last-engine-tag>..HEAD -- service/        # cloud-relevant drift?
```

1. Confirm the pinned engine tag is (a) cloud-DEPLOYED and (b) cloud-GATED (recall + hybrid parity, xr7.8.9-style) — read the authoritative bead + conexus bus, **not memory** (cross-repo gate state goes stale fast: 2026-06-26 a `luxe6` condition had been cleared a week earlier than memory implied).
2. If `service/` has drifted with cloud-relevant changes (pooler/RLS, pgvector, catalog conformance, aspect queue, batch endpoints), cut a fresh engine FIRST — see **`docs/agents/engine-service-release.md`** — bump `REQUIRED_ENGINE_VERSION` to it IN THIS release (this alone also moves `PINNED_SERVICE_TAG` — nothing else to bump), gate the release battery against that engine, and arm the deploy relay to fire at client-tag push, parallel with the PyPI publish (paired-release choreography; send the relay to the conexus instance DIRECTLY — tuple mailbox or cross-session `SendMessage`, both reach it — and never frame the cross-instance deploy as autonomous: a relay carries the tag, the gate evidence and what changed, never authorization. The engine cut is NOT luxe6-gated, so refreshing it never blocks on the develop boundary, and it is never blocked by client-release preconditions either — those gate the DEPLOY, and pairing satisfies them the instant the client tag exists.
3. The engine cut itself: full `service/` suite green on the tagged commit (confirm the `service/` tree equals a green-`service-ci` commit — the Java CI `Java tests + jOOQ codegen drift guard` is a required check on `main` and `develop`, so a PR into either is gated on it, but a direct push to `develop` is not and a run can be cancelled or time out, so verify the tree), then Sam pushes `engine-service-vX.Y.Z`, or the AI does on Sam's go for the release (`engine-release` skill Step 4).

Run on the release branch (Step 7 has cut it). Whatever this step moves (`REQUIRED_ENGINE_VERSION`, `tests/ddl_ceiling.toml`) goes into the Step 5a release commit, so 0c and the legs judge the pin they ship. The gate here reads the cloud and the tags, and is run again at Step 7b before the PR and after the tag.

### 2. Audit docs against changes since last tag

```bash
git log --oneline v<prev>..HEAD
```

Cross-walk against:

- `docs/cli-reference.md` (CLI flags added / changed / removed)
- `docs/architecture.md` (module map, post-store hook contracts, T2 schema)
- `README.md` (user-visible drift)

Update any drift before bumping version. Doc audit is what catches "we changed the wire format but forgot to document it."

### 3. Bump version in ALL EIGHT bump targets

CI enforces parity on all but one of these (`conexus/PENDING_RELEASE.md` is a drift ledger, not a version field — see `.claude/rules/releases-and-engine.md` § Release cadence policy rule 6 and Step 3 below for the exact enumeration these agree on, nexus-smsau 2026-09-27). Missing any one of the seven CI-enforced ones fails the marketplace-version-matches-pyproject test, the marketplace-source-ref-matches-pyproject test, the mcpb-manifest-version-matches-pyproject test, the every-plugins-own-plugin-json-version-matches-pyproject test (covers BOTH conexus and sn, plus any plugin added later — no longer sn-only), or the uv-lock-version-matches-pyproject test.

- `pyproject.toml`: `version = "X.Y.Z"` (canonical source of truth)
- `mcpb/pyproject.toml`: `version` **and** the `conexus>=X.Y.Z` dependency pin (bare `conexus`, no extra, the same distribution the plugin's `nx-mcp` runs from: the engine embeds T3, so the `[local]` extra the bundle once pinned only fetched a second bge copy; `tests/test_plugin_structure.py::test_mcpb_pins_bare_conexus` enforces the bare pin and that it tracks the version.)
- `mcpb/manifest.json`: `version`
- `.claude-plugin/marketplace.json`: **`plugins[].version` for every plugin the file lists** (today conexus, sn, conexus-tool-spill and conexus-prose-edit; a loop, not a fixed set)
- `.claude-plugin/marketplace.json`: **`plugins[].source.ref` for every plugin the file lists** — must be `"vX.Y.Z"` (the tag form). Easy to forget. This is what decouples installed users from main HEAD: plugin installs follow the pinned tag, not whatever main currently is. **CRITICAL: nexus-mkj6u 2026-05-23**
- `uv.lock`: `version` — pinned exact versions the release publishes from
- every plugin's own `<plugin>/.claude-plugin/plugin.json`: `version` (today `conexus/.claude-plugin/plugin.json`, `sn/.claude-plugin/plugin.json`, `tool-spill/.claude-plugin/plugin.json` **and** `prose-edit/.claude-plugin/plugin.json`; the directories are `tool-spill/` and `prose-edit/`, the plugins `conexus-tool-spill` and `conexus-prose-edit`; bump each file the marketplace lists; `test_every_plugins_own_plugin_json_version_matches_pyproject` loops over all of them, so a plugin added there is covered with no test edit)
- **Verify both plugin clients, and render the Codex marketplace for the new version.** After the version and Claude pins agree, run `uv run python scripts/build_codex_plugins.py`. This renders `.agents/plugins/marketplace.json` and the three `codex/` packages with every plugin's `ref` at `vX.Y.Z`. The file is tracked on develop and must land on main in the release PR with the new pins: the site tells users to run `codex plugin marketplace add https://github.com/Hellblazer/nexus.git`, which reads main's default branch, so a catalog left at the old tag installs the old release. Stage `.agents/plugins/marketplace.json`, `codex/conexus`, `codex/sn` and `codex/conexus-prose-edit` and run `uv run python tests/e2e/dual_host_delivery.py` with both CLIs installed. See [dual-host delivery](../../../docs/agents/plugin-release-channel.md). Order: before the tag exists, the build's ref check finds no `vX.Y.Z` in the clone, says so on stderr and renders (`--skip-ref-check` says the same without the note; use it only when a stale local `vX.Y.Z` tag from a failed cut exists). After the tag is pushed, the post-tag check in Step 9 is the proof that the tag carries `codex/`. `tests/test_codex_distribution.py::test_the_committed_codex_catalog_pins_the_release_version` fails the PR if the catalog's version, ref or path was left at the old release, and the byte comparison of a fresh render against `codex/` fails if a package file was not regenerated.
- **Codex install gate (BLOCKING, by hand, pre-tag).** CI hosts have no Codex CLI, so `tests/test_codex_install_gate.py` skip-passes there and nothing in CI runs the gate against a real Codex. Run it on the laptop in the release worktree before Step 7, with the ChatGPT app's bundled CLI: `PATH=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin:$PATH NX_CODEX_GATE_REQUIRED=1 uv run pytest -o addopts= -m integration tests/test_codex_install_gate.py` (`NX_CODEX_BIN=<path>` names a CLI that is not on PATH; `NX_CODEX_GATE_REQUIRED=1` turns an absent CLI into a failure instead of a skip). Paste the gate's counts (plugins installed, skills listed, servers started, tools measured) into the release record; a pass with a skipped test is not a pass. Installing Codex on a CI host is Sam's decision, not a release step.
- `conexus/PENDING_RELEASE.md`: **empty the pending list.** Not a version field (nothing here equals `X.Y.Z`) — a drift LEDGER. Advancing `source.ref` is exactly what makes those plugin changes live, so the ledger's entries stop being pending at this step. `tests/test_plugin_release_drift_ledger.py` FAILS on a stale entry, so a forgotten clear blocks the release rather than rotting silently. The list you are deleting is also the honest "what becomes active in this release" note for the CHANGELOG (nexus-mk3tw / the 2026-07-25 inert-guard incident: three guards were merged, closed as "mechanized", and protecting nothing because the pin had not moved).

Optional but recommended: also bump `plugins[].source.sha` to the 40-char SHA of the release commit, for protection against tag force-push. Add post-commit (Step 8a, see below).

**Engine-service pin (conditional 9th target — nexus-3rq00).** The Python/Java boundary rides one more constant that sits OUTSIDE the seven-manifest parity gate: `PINNED_SERVICE_TAG` in `src/nexus/daemon/binary_install.py`, the `engine-service-vX.Y.Z` release this build auto-installs. It is DERIVED from `REQUIRED_ENGINE_VERSION`, so it is never hand-edited (it was, before the derivation): moving the engine identity moves the pin by construction. Two invariants the `TestEnginePinParity` test enforces: (1) `PINNED_SERVICE_TAG`'s numeric version must be `>= REQUIRED_ENGINE_VERSION` (`src/nexus/engine_version.py`) — never ship a client that auto-installs an engine it then refuses as too old; (2) at the 6.0 release boundary the pin must be non-None (it is intentionally `None` pre-6.0). A release that bumps pyproject to 6.x without setting a real pin trips CI. **The pin's VALUE is asserted in exactly one test** — `tests/test_engine_version.py::TestRequiredEngineVersion::test_pinned_floor_is_current` — and since nexus-9gggv (2026-09-08) it is DERIVED, not typed: the floor must equal the first `engine-service-vX.Y.Z` the newest released `CHANGELOG.md` section names. So a `REQUIRED_ENGINE_VERSION` bump needs no test edit; it needs the release's CHANGELOG section to name its engine pairing as the FIRST `engine-service-v` mention in that section (a `was engine-service-vX` aside goes after the pairing, never before it; every released section to date satisfies this, 358 checked), and a bump without that line, or that line without the bump, is the red. Add the bump's reason to the test's comment trail for provenance.

Semver: MAJOR for breaking, MINOR for new features, PATCH for bug fixes.

### 4. Update both changelogs

- Changelog fragments first: `python3 scripts/changelog_fold.py fold` moves every `changelog/unreleased/*.md` fragment under `CHANGELOG.md`'s `## [Unreleased]` (grouped by section, oldest first) and deletes the fragments; stage the deletions with `git add -- changelog/unreleased` (nexus-3ceda.2). On a release branch that cherry-picks rather than merges develop, fold only the fragments it carries.
- `CHANGELOG.md` (root): move `## [Unreleased]` content into a new `## [X.Y.Z] - YYYY-MM-DD` section. Leave a fresh empty `## [Unreleased]` at the top.
- `conexus/CHANGELOG.md` (plugin changelog): always update, even if no plugin changes (note: "Plugin version aligned with conexus X.Y.Z. No plugin-side changes." is acceptable).

**Resolving a `CHANGELOG.md` or `docs/wire-contract-pending.md` conflict (Step 7's merge of main, Step 11b, a landing's rebase): never keep both sides.** When one side EDITED an existing bullet, the conflict block holds the old and the new version of it, and concatenation ships both. Print each side's lines with a same-as marker (the leading `- **title**` or the cited sha), keep ONE copy of an entry present on both sides (the edited one), then check the result by bullet OPENING, because a line-level `uniq -d` passes on a rewritten bullet:

```bash
awk '/^## \[Unreleased\]/{f=1;next} /^## \[/{f=0} f && /^- \*\*/{k=substr($0,1,70); if (seen[k]++) {print "DUPLICATE OPENING: " k; bad=1}; n++} END{print n+0 " bullets examined"; exit bad}' CHANGELOG.md
```

When a pair shares an opening, keep the newest version (the one carrying the latest round's wording). `0 bullets examined` is a pass over nothing, not a clean Unreleased. Since changelog fragments (nexus-3ceda.2) develop's `## [Unreleased]` holds no bullets, so run this after `changelog_fold.py fold`, or on the release section, not on develop's tip.

For `docs/wire-contract-pending.md`, the same keep-both slip duplicates ledger entries and their cited shas. Check the entry lines after the resolution:

```bash
F=docs/wire-contract-pending.md
echo "$(grep -cE '^- `[0-9a-f]{7,40}`' $F) entries examined"
grep -E '^- `[0-9a-f]{7,40}`' $F | sort | uniq -d                                     # must print nothing: an exact duplicate entry
grep -oE '^- `[0-9a-f]{7,40}` -- bead [^ ]+' $F | sort | uniq -c | awk '$1>1'         # a rewritten entry shows here
```

One commit can carry several entries for one bead (a commit that adds four routes has four), so the last line is a list to compare with each side's counts, not a must-be-empty test; the one above it must be empty. Source: memory `feedback_release_and_develop_ci` § changelog_keep_both_duplicates.

### 4a. Set the privacy-policy effective date (nexus-5zv4j)

`docs/privacy-policy.md` line 3 carries the effective date. If it reads `_Effective: RELEASE-DATE (set when the release carrying nexus-5zv4j is cut)_` (or, on a later release, any line starting `_Effective: RELEASE-DATE`), replace it with `_Effective: <release date YYYY-MM-DD>_` using the SAME `YYYY-MM-DD` the CHANGELOG section above just used — the placeholder exists precisely because nexus-5zv4j's own bead landed with no known release date yet. If the line already carries a real date (a prior release already stamped it), leave it alone; this step is a no-op past the release that first stamps it. `tests/test_privacy_policy_release_date.py` fails a tagged release tree (pyproject version == the newest `v*` tag) that still carries the placeholder.

### 4b. Move this release's wire-ledger entries to Shipped (IN the release commit)

Every `docs/wire-contract-pending.md` `## Unshipped` entry whose commit this release carries moves to `## Shipped` in the release commit itself, in the Shipped form the lint enforces: `` - `<sha>` -- bead <id> -- shipped in `vX.Y.Z` -- engine half engine-service-vA.B.C (<when it deployed>) -- [additive] <note> ``. Keep the note and its direction-safety prose; rewrite only the head.

Do it here, not after the tag. `scripts/check_wire_contract_pairing.py` calls an Unshipped entry STALE as soon as a `v*` tag containing its commit exists, and the ledger lint (`test_live_repo_ledger_is_clean`) is in `-m lint`. An entry left in Unshipped therefore turns `develop` red the moment the tag is pushed. Moving them in the release commit means the tagged tree and the back-merge are both clean. Doing it before the tag is safe: "declared" accepts either section, so the commits are still declared. The engine deploy that needed the Unshipped entries (`--client-precondition`) has already been decided by this point (Step 0).

List the entries this release carries:
```bash
git merge-base --is-ancestor <sha> HEAD   # for each ## Unshipped sha; true = it ships in this release
uv run python scripts/check_wire_contract_pairing.py   # must report clean after the move
```
`tests/e2e/release-preflight.sh` enforces this: its `wire-ledger-shipped` leg (`check_wire_contract_pairing.py --release-tree`, nexus-mm3u5) fails a release tree (pyproject newer than the newest `v*` tag) that still carries an `## Unshipped` entry whose commit is an ancestor of HEAD, naming each sha and bead. It reports NOT-APPLICABLE on any other tree.

### 5. Refresh `uv.lock`

```bash
uv sync
```

The lock file MUST be committed. CI also checks this.

Then regenerate the constraints the wheel ships (nexus-2k66t.4.1) and commit them with the lock:

```bash
scripts/regen-install-constraints.sh   # rewrites src/nexus/_install/constraints.txt
```

Every install path hands `src/nexus/_install/constraints.txt` to `uv pip install --constraints`, so a stale file means users install versions the release did not lock. A bare version bump leaves it unchanged (the project itself is not constrained); a dependency change in the cycle does not. `tests/test_install_constraints_pin.py` fails the default suite, and so the release PR's unit shards, while the file and `uv.lock` disagree (the battery runs no unit suite).

### 5a. The release commit (record `RELEASE_SHA`)

Stage ALL EIGHT bump targets from Step 3 (`uv.lock` among them), both changelogs and the cleared `conexus/PENDING_RELEASE.md` ledger, plus what Steps 0, 2, 4a, 4b and 5 changed: the engine pin and `tests/ddl_ceiling.toml` when Step 0 moved them, the relay attestation `docs/data-effect-relay/<engine-tag>.json` when a paired release's engine range carries a data-effecting changeset (below), the doc drift fixes, the `docs/wire-contract-pending.md` move, `docs/privacy-policy.md`, `src/nexus/_install/constraints.txt` and the deleted changelog fragments. `mcpb/pyproject.toml` and `mcpb/manifest.json` are the easy-to-miss pair; omitting either fails CI's mcpb-manifest-version parity check.

**A paired release whose engine range carries a data-effecting changeset needs its relay attestation in THIS branch's tree.** Before the commit, run `uv run python scripts/list_data_effects.py <prev-engine-tag> <engine-tag> --record-relay-attestation` (it writes `docs/data-effect-relay/<engine-tag>.json`) and stage that file with the rest. `release.yml` and its `workflow_dispatch` retry both check out the tagged tree and a tag is immutable, so a file landed on develop or after the tag can never satisfy the check for that tag (v7.83.0 was tagged without it and cost a whole new release, 7.83.1; v7.97.0 was refused the same way). The battery does not run this check; only the release workflow does, so Step 7b re-runs Step 0's `--paired-deploy engine-service-vX.Y.Z` form before the PR is handed over.

```bash
git add pyproject.toml uv.lock CHANGELOG.md conexus/CHANGELOG.md \
        mcpb/pyproject.toml mcpb/manifest.json \
        .claude-plugin/marketplace.json .agents/plugins/marketplace.json codex/conexus codex/sn codex/conexus-prose-edit \
        conexus/.claude-plugin/plugin.json \
        sn/.claude-plugin/plugin.json \
        tool-spill/.claude-plugin/plugin.json \
        prose-edit/.claude-plugin/plugin.json \
        conexus/PENDING_RELEASE.md
# then each other changed path by name (git add <path> ...); never `git add -A` or `git add .`
git commit -m "chore(release): conexus X.Y.Z"
git status --porcelain                                         # must print nothing
RELEASE_SHA=$(git rev-parse HEAD); git rev-parse HEAD^{tree}   # write both on the cut bead
```

Steps 0c to 6f judge this commit. Step 8's greps and tests and the push that opens the PR (Step 7b, part 1) come next, before any long gate. A further commit voids gates per "What a change voids"; if one lands, record the new `RELEASE_SHA` on the bead with the gates it voided.


### 0c. PREFLIGHT — run the cheap blockers FIRST, all of them

> Budget a few minutes. The `-m lint` bucket is NOT in it any more (nexus-jh1f2
> cut 3, Sam 2026-11-10): it was about 15 of the old ~19 minutes, and PR CI's
> `test-lint` job runs it on the release PR and feeds `pytest-gate`, main's
> required check.

```bash
./tests/e2e/release-preflight.sh
```

Run this on `RELEASE_SHA` (Step 5a made it), BEFORE step 1 and before any expensive leg, ONCE: Step 1 then runs the battery with `--skip-preflight` on the same sha, so the same checks never run twice on one tree. It is the ONE preflight (the former pin-sweep script is folded into it) and it evaluates every seconds-scale, deterministic, release-BLOCKING check in one pass without aborting on the first red -- it reports every failure it finds, so one cycle surfaces the whole fix list. The checks:

- `wire-contract-ledger` -- `check_engine_release_floor.py --ledger-only`, which is MERGE-BLOCKING on every PR to main, not just at tag time. It also fails when `REQUIRED_ENGINE_VERSION` is below `NOTE_URI_MIN_ENGINE_VERSION` (RDR-231: a release must pin an engine that can hold `nx-note://`; the floor leads the pin on develop, which no develop run checks), and when it is below `SENSITIVITY_EXCLUDE_MIN_ENGINE_VERSION` (RDR-243 Phase 2: a release must pin an engine with vectors-055, or every `nx_answer` search step is refused), and when it is below `RESOLVE_SENSITIVE_MIN_ENGINE_VERSION` (RDR-193 Step 6: a release must pin an engine whose `resolve_or_register` accepts `sensitive`, or every sensitive titled put and curator register is refused with a 400), and when it is below `CATALOG_PHASE2_ROUTES_MIN_ENGINE_VERSION` (RDR-241 Phase 2: a release must pin an engine with the catalog routes, or author search, `list --meta`, `gc` and `--check-references` answer errors and operator dispatch drops its file tools);
- `wire-ledger-shipped` -- on a release tree (pyproject newer than the newest `v*` tag), no `## Unshipped` wire-ledger entry may ship in it (Step 4b); `check_wire_contract_pairing.py --release-tree`, NOT-APPLICABLE on any other tree;
- `ci-evidence-contexts` -- the required-context drift tests, run with `-m ""` so the integration-marked live branch-protection check actually executes;
- `mandatory-pins` -- the GitHub-backed `mandatory_regression_pin` tests under the operator's REAL HOME (they need `gh` auth, so they cannot run inside the local-service gate's fenced HOME), exact count asserted, zero skip budget;
- the pin sweep -- the pin tests that are not lint-marked, `check_wire_contract_pairing.py`, and `ruff check src`. The lint-marked ones run in PR CI's `test-lint`; a lint red shows there about 12 minutes into the PR's run. The sweep pins `NX_LEDGER_MODE=block`: the plugin ledger, the changelog fragments and the cloud-leg route ledger report on develop and block on a release, so run any of them by hand for a release with `NX_LEDGER_MODE=block` (RDR-258 Phase 4).
- `mineru-weights-published` -- the MinerU weights tag (`WEIGHTS_ASSET_TAG`, F35) serves this tree's pinned `MANIFEST.tsv` and every asset at its pinned size: one GET and one HEAD per asset against the public download URL, so it needs the network (offline reads UNVERIFIED). An absent tag or asset FAILS with step 8b's upload as the fix; a tag serving other bytes FAILS with "new tag and pins" as the fix, since the upload never overwrites.


Exit codes: `0` PREFLIGHT PASSED, `1` PREFLIGHT FAILED (fix everything listed, then re-run), `2` PREFLIGHT UNVERIFIED (a dependency was absent; "could not check" is never "fine").

The engine-identity check (`check_engine_release_floor.py` bare form) is NOT in the preflight; Step 0 above runs it by hand.

Do not let this file grow into a second battery. Admission requires: genuinely release-blocking and deterministic (no service, no sandbox HOME).

**The first-run gate (Sam 2026-11-10, nexus-f3yqd.6): no cut while a known first-run or upgrade UX problem is untriaged.** Every finding lives in T2 `nexus/first-run-ux-triage`, one line each: `F<n> | <status> | <owner> | <reason>`. The cut may proceed only when every line reads `fixed <sha>` or `accepted (Sam
<date>[, where he gave it])`. A `fix-<version>` line is open work for this release, and a
`proposed-accept` line is waiting on Sam; either blocks. A first-run finding that turns up during the cut is added there before the cut goes on, never noted elsewhere. Run it with the preflight:

```bash
t=$(nx memory get -p nexus -t first-run-ux-triage) || { echo "UNVERIFIED: the triage record could not be read"; exit 2; }
n=$(printf '%s\n' "$t" | grep -cE '^F[0-9]+ \| ')
[ "$n" -gt 0 ] || { echo "UNVERIFIED: no finding lines in the triage record"; exit 2; }
open=$(printf '%s\n' "$t" | grep -E '^F[0-9]+ \| ' | grep -vE '^F[0-9]+ \| (fixed [0-9a-f]{7,}|accepted \(Sam [0-9]{4}-[0-9]{2}-[0-9]{2}(, [^)]*)?\)) \|')
[ -z "$open" ] && echo "first-run gate clear ($n findings)" || { printf 'CUT BLOCKED, first-run findings not fixed or accepted:\n%s\n' "$open"; exit 1; }
```

The check passes only on the two closed statuses, so a misspelt or new status blocks too.

**When this release changes the cut or release machinery itself** (`release.yml`, the cut and floor scripts, the battery), rehearse the whole flow end to end in isolation before the real run: a fake target (bare origin, fork, container) with the real scripts and CI's real checkout shape (depth-1, explicit tag fetches, event payloads, `GITHUB_ACTIONS` set), with the source's uncommitted work committed into the sandbox so fixes are rehearsed before they land. A rehearsal that passed on a full clone has not rehearsed CI. When you find the gap, build the rehearsal now; do not file it (Sam, 2026-08-30, after the RDR-197 cut refused three times). Source: memory `feedback_release_and_develop_ci` § release_and_ci_mechanics.

**At the cut announcement, list every finished item a peer is holding back from this release, and ask Sam in one line whether each ships now (pulled in before the cut) or waits.** Never accept a hold silently: what ships is Sam's call, and a peer's caution about merge conflicts is a reason to sequence the work, not to drop it from the release. A plugin-only item that waits can still ship after the client tag through the Plugin-only fast lane below: offer that. The retired `plugin-vX.Y.Z-n` tags are not an option; do not revive them. Source: memory `feedback_release_and_develop_ci` § peer_holdouts_from_a_release_go_to_sam.

### 8b. Publish the MinerU weights assets (F35, nexus-7t3w1; BEFORE the tag, under the release's go)

The preflight's `mineru-weights-published` leg (step 0c) fails on any tree that carries it until the tag serves every asset, because a client cut without the tag ships broken fresh installs. Run this step only when 0c's `mineru-weights-published` leg is red (dry run, then the upload under the release's go), then re-run the preflight. Otherwise the tag already carries every asset, the leg passes and this step is a no-op. A plugin-only lane runs the preflight its base tag carries, so a lane off a tag older than F35 has no such leg, and a lane off a later tag finds the weights already published.

A fresh install fetches MinerU's pipeline weights (about 1.2 GB) from the release assets of the immutable tag `mineru-pipeline-ed6b654c` (`WEIGHTS_ASSET_TAG` in `src/nexus/mineru_weights.py`), never from Hugging Face. The wheel Step 9 publishes needs those assets to exist, so they go up first. Run it from the release commit; the pinned files and their digests are `MANIFEST` in that module, the one source the client, the gate and this script share:

```bash
STAGE="$(mktemp -d)"
uv run --extra pdf python scripts/publish-mineru-weights.py --stage-dir "$STAGE" --upload --dry-run   # stage, verify, print the plan and the tag target
uv run --extra pdf python scripts/publish-mineru-weights.py --stage-dir "$STAGE" --upload              # only under the release's go
```

The script stages the 20 files from the local Hugging Face cache (any revision whose bytes verify; otherwise a download at the pinned revision), verifies each against the manifest, writes `LICENSE-AGPL-3.0.txt`, `LICENSE-Apache-2.0.txt`, `THIRD-PARTY-NOTICES.md` and `MANIFEST.tsv`, and uploads to the tag only what is absent. It creates the release when it is absent, with the tag at `--target` (default `main`, printed in the dry run; not marked latest), and otherwise uploads only the missing assets, never overwriting. It is a no-op once the tag carries every asset. It refuses, with nothing uploaded and a one-line reason:

- a staged weight file or `MANIFEST.tsv` that does not match the manifest (delete it and stage again);
- an existing release asset whose sha256 differs for a weight file or `MANIFEST.tsv`;
- a release that exists only as a draft (publish or delete it by hand first);
- a release it cannot read through `gh`.

An existing license or notice asset that differs from the repo's text is not a refusal: the published copy stays and the script prints a warning, so a wording fix in `THIRD-PARTY-NOTICES.md` never makes a later cut fail. (A fix that must reach the release is a manual asset replacement the releaser decides.) Staging and the dry run need no go; the upload is a release-asset write, so it waits for the releaser's go for this release. A release that bumps the pin (new upstream revision) changes `WEIGHTS_REVISION`, `WEIGHTS_ASSET_TAG`, `MANIFEST` and the notice text together, and uses a new tag; never re-upload under the old one.

### 1. Run the release battery

```bash
tests/e2e/release-battery.sh --skip-preflight   # Step 0c passed on this HEAD (it refuses otherwise); runs the legs below in ONE parallel run: per-leg logs, verdict table, exit 1 on any red
# The lines below are WHAT THE BATTERY RUNS, for reading and for rerunning one red leg alone. Do not run them as well.
env NX_GATE_SMOKE_ONLY=1 tests/e2e/local-service-gate.sh   # leg lsg: the throwaway service as shipped boots and serves (15 smoke probes + the engine log); the integration pytest family runs in PR CI
tests/e2e/migration-rehearsal/run.sh --package-upgrade   # leg pkgup: ONE-engine convergence MVV (nexus-cfgo9)
tests/e2e/fresh-install-mvv.sh       # leg mvv: VIRGIN-journey gate (nexus-nolqs), and the formula-PDF check through MinerU on the CANDIDATE wheel with an empty model cache (F34, nexus-7t3w1): its row in the verdict table names that check's status; a skip needs NX_MVV_FORMULA_PDF_CHECK=0 plus NX_MVV_FORMULA_PDF_SKIP_REASON and reads as SKIPPED there — see below
tests/e2e/constraints-resolve-gate.sh   # leg resolve: the shipped constraints.txt + overrides.txt RESOLVE (uv pip compile, no install): 22 compiles on Linux x86_64/aarch64 py3.12/3.13 (cpu; [pdf] also cu130 and cu126), Windows x64 and macOS 14 arm64, default and [pdf], plus a macOS 13 negative control (nexus-2k66t.4.4); network; needs a uv that knows --torch-backend cu130 and cu126 (the gate probes and says so); offline self-test tests/e2e/constraints_resolve_gate_test.sh
tests/e2e/plugin-out-of-repo-gate.sh --all   # leg plugins: the four plugin dirs run from a project outside any nexus checkout (nexus-z7ddd): the static pass plus a canary (a fixture plugin with random nonces that measures what Claude Code substitutes, judged on events not prose; six live runs, so UNVERIFIED is red: rerun, never waive); no per-target model sweep; where claude is absent the leg is --static-only, and its row AND the battery's closing line say "static pass only": run it again on the laptop; offline self-test tests/e2e/plugin_out_of_repo_gate_test.sh
tests/e2e/dual-embedder-gate.sh      # leg dual: the keyed bge + Voyage engine (nexus-oc2bk); needs the operator's Voyage key, and an absent key fails the leg, it does not skip it
tests/e2e/hook-cli-skew/run.sh       # every hooks.json entry vs every published CLI from 7.55.0 (nexus-rcoze); not a leg of the full battery, it is the `skew` leg only in `--plugin-only` mode (Plugin-only fast lane below)
```

All must pass.

**No hand unit suite, and no integration pytest family here** (nexus-jh1f2 cuts 4 and 5, Sam 2026-11-10). PR CI runs both on the release tree: the 12 unit shards (3.12 and 3.13) and, on a pull request into main, EVERY integration file (`pytest (integration, affected, shard k/3)`, about 1180 tests), with the same non-vacuity check as on develop. A hand unit suite on the same tree is the "never test the same tree twice" duplicate (nexus-fp7ez). The nightly local-service gate still runs the whole pytest family with lsg's floor, skip budget and carve-out counts. What the move gives up: a run on the laptop's platform (PR CI is Linux) with the operator's substrates, and the `NX_GATE_SERVICE_EXPECTED` pin that turns `test_mcp_server_round_trip`'s no-service skip into a failure. On a release PR whose `service/` is byte-identical to the pinned engine tag, service-ci skips the Java suite (cut 6), but only when it finds a green `Java tests + jOOQ codegen drift guard` run on a commit with that tree; otherwise the suite runs. A change to `service-ci.yml` on the release branch also runs it.

**Reading the battery's table, which is where a vacuous pass hides.** The driver's long pole is the smoke-only lsg leg and dual. Reds never stop it and it prints one table at the end, so the verdict you act on is the table, not the exit. **A leg with no verdict line is MISSING, never passed** — implemented in `release-battery.sh` (`LEG_STATUS[$leg]="MISSING"`), and it is the rule that stops a silently-empty leg reading as green. Each leg builds its own wheel or jar (the gate jar is cached on `service/` content), so a dirtied tree rebuilds.

Count the advisories too. A gate that passed on a fallback prints one `GATE PASSED-BY-DEFAULT: <gate> <reason>` line and still exits 0 (nexus-1c7oq; producers: the choreography rows marked `advisory`, which include the four paired-acceptance rows where a below-floor cloud passes on the paired tag rather than a live engine at floor (Sam, 2026-09-04), the evidence gate's borrowed-parent path, `local-service-gate.sh` under `NEXUS_GATE_NO_VOYAGE=1`). `grep -c 'GATE PASSED-BY-DEFAULT:'` over the battery output; a non-zero count is not a failure, it is the list of greens that rest on a default, and each one is named in the ship record. **Battery rounds:** collect every red, fix once, rerun the reds; see "Iterate, then gate" for the rule and what a fix voids.

**`fresh-install-mvv.sh` (leg mvv), the virgin-journey gate (nexus-nolqs).** Every other E2E gate starts from a POPULATED install, and no unit test covers the virgin journey. It builds the wheel under test, then on a scrubbed-env virgin HOME: local init (engine sha256+sig-verified, portable PG, bge-768), ladder converged at init, store put + index md with ENGINE-CATALOG registration asserted, semantic search returns both sentinels, doctor with zero crosses and warnings checked against the script's allowlist. Must end `FRESH-INSTALL MVV PASSED — ... (LOCAL WHEEL, release-battery layer)`. Before the tag it also runs the formula-PDF check on the candidate wheel (F34, nexus-7t3w1; Sam 2026-11-21, T2 `nexus/sam-ruling-855-go-2026-11-21`): the wheel is installed with the `pdf` extra, `tests/fixtures/bft-to-smr.pdf` is indexed through MinerU in the virgin HOME with an empty model cache, the index must fetch MinerU's pipeline weights as its own step before the first page, and the added chunk's extraction method must be `mineru`. The mvv row of the verdict table carries `formula-PDF check (MinerU, candidate wheel, local layer): ran` (the script prints `formula-PDF check (MinerU, $FORMULA_PDF_LAYER)`; the layer is `candidate wheel, local layer` for the battery's local wheel and `published bytes, uv-tool layer` for `--published`); anything else there (SKIPPED with its reason, or no status line) is not a release pass unless the skip was recorded on purpose with `NX_MVV_FORMULA_PDF_CHECK=0` and `NX_MVV_FORMULA_PDF_SKIP_REASON`. The check adds the MinerU stack install and the weight download (about 1.2 GB) to the leg, so its work tree is several GB larger than the 2.5 GB below. `FRESH_MVV_CACHE=/tmp/fresh-mvv-cache` reuses the 416MB model download across runs. The work tree (about 2.5 GB) is created under `$TMPDIR` and removed on exit. On failure the script prints `FAILURE EVIDENCE PRESERVED: <dir>`, a small `$TMPDIR/fresh-mvv-*-logs` dir holding the leg logs plus the engine and Postgres logs from the sandbox HOME (never config or credentials); `FRESH_MVV_KEEP_WORK=1` keeps the whole tree on failure instead (nexus-0tqr7). Every new fresh-box warning is a decision: fix it or allowlist it in the script WITH a rationale + bead reference. Its leg 9/10 (nexus-utpuw.19) installs a generation on the same virgin HOME: the only fresh-journey coverage of the `<tools>/gen-<stamp>` + shim path, and the only proof the built wheel ships `nexus/_install/*.sh`.

This invocation is the LOCAL WHEEL layer only: dependencies resolve from this checkout's `uv.lock` and wheel metadata, so it cannot reproduce a defect in dependency RESOLUTION at a fresh `uv tool install` (nexus-l2ku5). `tests/e2e/fresh-install-mvv.sh --published [X.Y.Z]` (nexus-796zn) installs the real PyPI artifact in the identical scrubbed sandbox and belongs to Step 11c, after the publish (T2 `nexus/shakedown-playbook` §2 S1).

**`--package-upgrade` — the fix-delivery gate (GH #1402, nexus-cfgo9).** Proves what 6.10.0 shipped without: that an EXISTING install upgrading the package actually receives this release's engine. It provisions a real previous-release box (PyPI + its own cold-acquired engine), upgrades ONLY the conexus package to the working tree, and asserts — with the harness forbidden from supplying or touching any engine binary (sha256-verified) — that the product converges the engine to `REQUIRED_ENGINE_VERSION`, the service boots, the chash probe answers via the view path, and T1 survives the cycle. Must end `PACKAGE-UPGRADE CONVERGENCE MVV PASSED`. `run.sh` derives the starting point from the git tags: `NEXUS_PREV_RELEASE` is the newest `vX.Y.Z` tag whose `REQUIRED_ENGINE_VERSION` is strictly older than this tree's (so a release that skipped an engine tag, or pinned the same engine as its predecessor, is walked past), and `NEXUS_PREV_ENGINE_TAG` is the engine that release pinned. There is no default to rotate. The staleness FATAL is reached through a hand-set override: when `NEXUS_PREV_RELEASE`/`NEXUS_PREV_ENGINE_TAG` names an engine equal to the current pin, unset it, or point it at a release that pinned an older engine. The scenario must always start from a genuinely older engine.

**Local-service gate (leg lsg), self-provisioning** (nexus-edwlp, nexus-x81ks): `tests/e2e/local-service-gate.sh` provisions a throwaway PG and service (scratch NEXUS_CONFIG_DIR, isolated from ~/.config/nexus and prod) and rebuilds a stale dev jar. Its pytest family does not exercise that throwaway service: autouse conftest fixtures (`_isolate_service_endpoint_env`, `_isolate_config_dir`, `_pin_t2_substrate`) strip `NX_SERVICE_*` from every test body and route tests at substrates the suite provisions itself. Two proofs are kept separate:

- The pytest FLOOR/BUDGET family is the functional surface of local mode. The battery no longer runs it (`NX_GATE_SMOKE_ONLY=1`); the nightly gate runs it with a vacuity guard that asserts pinned passed and skipped FLOOR/BUDGET counts, and a release PR runs the same files in PR CI.
- The direct smoke leg (script-driven, outside pytest) proves the shipped-shape throwaway service boots and serves: health, version identity, catalog round-trip, the RUNFENCE index-run fence, one vector round trip, with exact-count non-vacuity (`SMOKE_EXPECTED`) and a fail on any mismatch or unreachable service.

The gate runs the local service keyless (nexus-w6h2m): no `NX_VOYAGE_API_KEY` reaches it, so it embeds with bge-768 and `keyed_voyage` tests are deselected. Only the dual leg boots the local service keyed. Two markers carve tests out, each with an exact-count guard: `lived_in` (tests that dispatch real `claude -p` or need seeded lived-in corpora) and `keyed_voyage`. A guard trip or any new hard failure is real signal: compensate with live validation of the release's changed paths.

If a PR CI unit shard on Py3.13 (the release runs no hand unit suite) surfaces a nexus-9eaz-family flake (`test_stop_claiming_on_running_worker_causes_exit` is the one that remains; the `@_skip_on_gha_flake` skip helper was retired in RDR-120 P3b, so nothing skips it on main): that is signal, not noise. Investigate before proceeding.

### 6d. Migration-release branch (CONDITIONAL — this release ships a data migration)

Trigger: this release carries a schema or data migration — a new `upgrade_ladder` rung (`src/nexus/upgrade_ladder/registry.py`), or any client-side change to a shape data already has to conform to (T2 [22511] gap 9). Skip this step entirely when the release carries no such change.

1. **Representative-scale rehearsal.** Run the populated-store upgrade rehearsal against a corpus seeded ABOVE a stated floor, not the harness's default toy seed (10-30 docs in `rehearse_package_upgrade.sh` / `rehearse_acquire.sh`, which is what Step 1's `--package-upgrade` leg uses, so it does not satisfy this item). Pre-tag, that is Step 6e's `tests/e2e/upgrade-rehearsal.sh` (seeded above its 50,000-row floor). Post-publish, Step 11c's published-bytes `--package-upgrade` run proves the PUBLISHED bytes upgrade, with the same toy seed, so it closes the loop on identity and not on scale:
   ```bash
   NEXUS_TARGET_RELEASE=X.Y.Z tests/e2e/migration-rehearsal/run.sh --package-upgrade
   ```
   Name the floor and the actual seed count used in the release relay. RDR-191's cloud 385,484-row unify-chunks migration (T2 [22485]) remains the only at-scale proof this project has produced for a comparable change — and it ran in PRODUCTION. If the rehearsal cannot be brought to a genuinely representative scale before tagging, say so explicitly rather than letting a toy-scale pass stand in for one.

2. **Rollback decision point, settled before the release branch is committed.** Determine whether this migration can be rolled back on an already-upgraded install. When the answer is no, write **IRREVERSIBLE** in the release notes / relay verbatim, and have the substitute in hand: a written rollback/abort runbook with exact statements and named abort criteria — the RDR-191 `nexus-o8dil.22` pattern.

3. **Freeze-window derivation.** Only applies when this migration is coupled to a server-side schema change (an engine tag deploying alongside this release). If so, do not re-derive the window math here — it lives in `.claude/skills/engine-release/SKILL.md` Step 5b; confirm that step ran and its threshold/abort condition are recorded before this release's tag pushes.

4. **Post-deploy data-integrity verification, beyond version identity.** Once Step 11c's published-bytes rehearsal lands, verify data integrity beyond a version match: exact row-count reconciliation, not just `/version` naming X.Y.Z — the T2 [22485] pattern ("ROW INVARIANT EXACT: 385,484 pre == post ... ANALYZE fired").

Full rationale and evidence citations: `docs/contributing.md` § Schema/data-migration releases.

### 6e. Upgrade rehearsal from the user's seat (BLOCKING, nexus-f3yqd.5)

Why (Sam, 2026-11-10): two upgrades to 8.0.0 each rewrote the local store for about 20 minutes at the first engine boot, with nothing on screen, and no gate looked at what a user sees. This one takes a real install of each of several previous releases with a sizeable local store, upgrades it the way a user does, and times what the user waits through.

Run it on `RELEASE_SHA`, in the release worktree, through `lab-remote`. It outruns a 10-minute foreground call, so start it as a background command with its output in a file, and read the file when the notice comes (never poll):

```bash
lab-remote -c lab-m -- tests/e2e/upgrade-rehearsal.sh > /tmp/upgrade-rehearsal-X.Y.Z.out 2>&1   # run_in_background
```

`--engine-jar PATH` is how to prove a fixed engine before its tag (`NEXUS_SERVICE_JAR` does the same); that run is not the release gate. `NEXUS_TARGET_RELEASE=X.Y.Z` uses the published wheel instead: a post-publish rerun, never the pre-tag gate. Iterating on a red start is in "Iterate, then gate".

**The parallel form.** The gate may instead be per-start runs on different hosts whose verdicts a merge combines (Sam, 2026-12-14, T2 `nexus/sam-ruling-parallel-6e-2026-12-14`), under the same requirements and exit codes as the serial run. Either form is the gate; run one, not both. From the release worktree, in the background with the output in a file:

```bash
tests/e2e/upgrade-rehearsal-parallel.sh --class chas=lab-m,qwent=lab-4c8g > /tmp/upgrade-rehearsal-X.Y.Z.out 2>&1   # run_in_background
```

The starts are split by time over chas and qwent (7.76.0, the longest, shares its host with one start and goes to the first host in `--hosts`, chas by default). The script starts one `lab-remote --host <host>! -c <class> --fetch <part>.json -- tests/e2e/upgrade-rehearsal.sh --from-version <starts> --json-out <part>.json --run-id <id>` per host, leaves each part's output in `part-N.out` and its lab-remote exit code in `part-N.rc`, and runs `scripts/upgrade_rehearsal_merge.py merge`, whose last line is the gate's own (`UPGRADE REHEARSAL GATE: <word> ...`) and whose exit code is the script's. A part alone ends NOT THE RELEASE GATE (a `--from-version` run never is the gate) and records in its verdict the tree sha, the uncommitted-change digest, the candidate, the wheel's content digest, the engine pin, the run id, the host and its starts. Everything lands in a new directory, `output/upgrade-rehearsal-parallel/<tree>-<time>`; an existing `--out` is refused. The merge is PASSED, exit 0, only when:

- every part ended with lab-remote exit 2 and a last gate line of NOT THE RELEASE GATE (the wrapper's own verdict: exit 1 or a FAILED line, for a surviving postmaster, a failed wheel build or a driver with no gate line, fails the gate whatever the part's verdict file says);
- every start the serial run would run for this candidate is present exactly once, and that list is the one the script planned;
- every part has the same tree sha, uncommitted changes, candidate, wheel contents, engine pin and run id;
- the merge is given the worktree the script ran from, and that worktree's HEAD and uncommitted changes are those every part ran. It voids on ANY new commit or tracked change, so it is stricter than the void table: a docs- or tests-only commit after the parts ran makes the merge refuse, though the table would let a merged verdict recorded before that commit stand. Record the merge's last line and `merged.json` on the bead when it prints (it prints the tree on each part line and a summary line);
- no part used a non-default option other than `--from-version`, and every start's state is PASSED.

A FAILED start, or a part that ended with exit 1 or a FAILED line (with or without a verdict), is FAILED (exit 1). A missing, duplicated, unexpected or unknown-state start, a pending ceiling, a mismatch, an unreadable verdict, or a part that ended with exit 75, 97, 98, 130 or 137, or with 255 (an ssh drop), is NOT RUN (exit 2) with the reason named. lab-remote returns the command's own exit code, so a failed fetch shows as the part's exit 2 with no verdict file, which the merge reports as "no verdict file ... its fetch failed", also NOT RUN. NOT RUN is an infrastructure outcome, not a judgement: rerun that part. A part under any other option is NOT THE RELEASE GATE. Only exit 0 clears 6e here too. A FAILED part is a FAILED gate: fix it and run the whole gate again on the new sha (iterate on the failing start alone first, as above); never rerun only the failed part, on any host, to turn the merge green.

To rerun a part that ended NOT RUN, run its line in `$OUT/commands.txt` (output to `part-N.out`, exit code to `part-N.rc`; it keeps the run id), then the merge line there. A failed part's `FAILURE EVIDENCE PRESERVED: <dir>` stays on that part's host, so read every `part-N.out` and copy each host's logs into the cut bead, with the merge's per-part lines (host, lab-remote exit, starts, wheel digest) and each start's step table. One part per host: lab-remote keeps one copy of a worktree per host and refuses a second run on it (exit 98), and the `!` pin (`--host chas!`) keeps a plain `--host chas` redirect from moving a part. Do not pass `--no-git`: a part without git records no tree sha. AGENTS.md rule 12 puts a qwent run at `lab-4c8g` or smaller while develop CI has shards queued, hence the command above; `--class lab-m` sets every part to lab-m. qwent's first readings of the 1200 s ceiling (2026-12-14, lab-m, one run each; T2 `nexus/6e-parallel-first-runs-2026-12-14`): `nx upgrade` 13 s from 8.7.1, 378 s from 7.99.0, 786 s from 7.76.0, 406 s from 8.2.0 and 434 s from 8.2.0+engine-first (chas, 8.8.0 gate: 18, 492, 1018, 497 and 485 s); `lab-4c8g` has no reading. The first two-host run (chas: 7.76.0 and 8.2.0; qwent: the other three) took 49 minutes wall and its merge was PASSED. `--hosts`, `--wait` and `--out` are the script's other options (`--help`); driver flags after `--` are non-default options.

**The five starts.** The gate runs up to five starts, one after another in the serial run and split over hosts in the parallel form, each in its own work dir with its own step table and its own `UPGRADE REHEARSAL START (from X)` line:

1. the newest published version below the candidate (8.0.0 for an 8.1.0 cut);
2. the last published 7.x (7.99.0). It is the same start as 1 when they are the same release (an 8.0.0 cut starts from 7.99.0 once);
3. 7.76.0, the last release before per-collection indexes (PCI), whose upgrade boot builds every `pci_` index. Left out when the candidate is not newer than it;
4. 8.2.0, the last release whose PostgreSQL bundle has no pg_background (nexus-f3yqd.2.23). A candidate above 8.2.0 starts from it;
5. `8.2.0+engine-first`, the same release where `install-binary <pin> --no-pg-bundle` puts the candidate's engine on the box first, so only the bundle leg of `nx upgrade` can fix it.

Each start whose old bundle lacks pg_background (4 and 5, and the 7.x starts, Sam 2026-11-21) must end with `pg_background.control` in `~/.config/nexus/pg-bundle`, `pg_background` in `pg_extension`, no blocked data move and no `PostgreSQL bundle` row in `nx doctor`; a start whose bundle already had it is a finding, not a pass. For each start the driver:

1. installs that release and builds its local store with the f3yqd.1 seeder (`scripts/upgrade_boot_writes.py --prepare-only`: 86,000 knowledge rows, about 2.4 GB; the 7.76.0 start seeds five large collections instead, about 140,000 rows), then starts its engine;
2. upgrades the package to the candidate wheel built from the worktree, and checks that `nx --version` names the candidate;
3. runs `nx upgrade`, `nx doctor` and `nx search` for the seeder's sentinel note, and checks that `nx doctor` reports the install converged on the engine the candidate wheel pins (`REQUIRED_ENGINE_VERSION`); the start's line ends with that engine.

Each of those steps runs under a pty and FAILS when it prints nothing for 10 s, runs past its ceiling, or exits non-zero. Seven limits are Sam's decision of record (Sam 2026-11-10, halcyon): the 10 s silence limit, the three `nx upgrade` ceilings below, `nx doctor`, `nx search` and the package upgrade. The 1800 s hang guard, the 900 s PCI end wait, the 50,000-row floor and the ten probe errors named below are the gate's own, not his. Ceilings, per start:

- `nx upgrade` from the newest release below the candidate: 1200 s.
- `nx upgrade` from the last 7.x: 1200 s.
- `nx upgrade` from 7.76.0: 1200 s.
- The 8.2.0 and 8.2.0+engine-first starts use the ceiling their kind maps to (the newest-below one: 1200 s).
- `nx doctor` 60 s (7.5 s), `nx search` 30 s (2.8 s), package upgrade 120 s (0.4 s).

The three `nx upgrade` ceilings are 1200 s for every start by Sam's ruling of 2026-12-14 (T2 `nexus/sam-ruling-880-6e-ceilings-and-swap-race-2026-12-14`, item 1). The earlier values (120 s, 420 s, 600 s) and the measurements behind each are in [the history file](../../../docs/agents/release-gates-history.md). A start whose ceiling is ever unset again (a `None` entry) cannot pass: its `nx upgrade` runs under a 1800 s hang guard (not a ceiling: it kills a hung step and never makes a pass), the start is reported PENDING and the gate line says NOT RUN (exit 2). A release does not go past 6e on that; Sam decides.

- The pre-PCI rung of the 7.76.0 start, report only (nexus-518aj): the start also reads one step of its `nx upgrade`, "Run the upgrade ladder's data steps", from the step durations `nx upgrade` prints in its own summary, and records it in the table and in `verdict.json` (`pre_pci_rung`: `within`, `over` or `unreadable`) against the line of 420 s that Sam set on 2026-12-10. It adds no finding and fails no start; the whole-upgrade ceiling stays the only gate on `nx upgrade`'s time. The 420 s is twice the 209 to 211 s whole-upgrade measurement. An engine data-move wait inside the ladder step shows up on the rung, and the rung stays report only: Sam's line is revisited after two releases of readings before any move out of report mode. Read the line `pre-PCI rung (report only): N s ...` and judge it yourself. Owner: halcyon (release conductor). Why it exists and what it measured: the history file.

Doctor and search sit at about 8 and 11 times their measurements (60 s against 7.5 s, 30 s against 2.8 s); only the package ceiling, 300 times its 0.4 s, is a pure floor against a hang, not a margin. The silence limit leaves a margin of about 2: the longest silent gap measured on the first real-store runs (2026-11-10) is 4.0 to 5.1 s (doctor showed 5.7 s on an older build). All of the limits bound this fixture's size and say nothing about a store many times larger, where a silent stretch grows with the data.

A run also fails when it checked nothing: PG's own row count (read through the install's psql) under 50,000 before or after `nx upgrade`, or fewer rows after than before; a step not run; a cross in doctor; the sentinel not found; a `DEFERRED` rung; or a PCI watcher whose PG probe failed more than ten times.

Around `nx upgrade` the driver reads the install's own PG (`pg_current_wal_lsn`, `pg_stat_wal`, `pg_stat_io`) and records the WAL bytes, seconds and MB/s per start, the second reading taken when `nx upgrade` returns (MB = 2**20 bytes), in each table and `verdict.json`. The bytes an upgrade writes scale with the store, so at the measured MB/s a store of S GB spends about S*1024*r/MBps seconds on that work, r being the run's WAL bytes over store bytes (also recorded); the 2.4 GB fixture bounds only itself.

**Local data-move pace (Sam 2026-12-14, T2 `nexus/sam-ruling-880-local-move-pacing-2026-12-14`).** The local supervisor starts the local engine with a short data-move pause (`NX_DATA_MOVE_SLEEP_MS` near 0; the engine's DataMoveWorker overrides every move's `sleep_ms` with it), because the registered pacing (20 s per 100-row chunk, 4 s per 1000-row table move) would take about 4.8 h on 86,000 rows and 7.8 h on 140,000. An operator's own value wins, and cloud and managed pacing are unchanged. `nx upgrade` waits for the moves, with progress, and for the boot floor, so `nx search` works when it returns. Sam accepted the cost: a WAL burst of about 2 GB during the upgrade, and a measured run before the tag. This gate is that measured run. Paste each start's WAL bytes and MB/s on the cut bead next to the 2 GB figure; a figure well above it, or a breached ceiling, goes back to Sam (the 1200 s ruling replaced only this ruling's "ceilings unchanged" clause).

The 7.76.0 start adds the PCI keep check, made DURING `nx upgrade` (which waits for every `pci_` build before it returns, so a restart after it proves nothing). A watcher polls from before the upgrade; on the first `pci_` build in flight while `nx upgrade` still runs, a second thread restarts the engine as a user in a second shell does (`nx daemon service stop`, then `start`, PG left running) and records the (index, pid, progress), the restart's outputs and exit codes, and what `nx upgrade` did afterwards (judged by its own step rules). Never seeing a build in flight during `nx upgrade` is a failure, not a pass. After the search step the driver waits (up to 900 s) for every `pci_` index to be valid and judges by backend pid, from the moment the `nx daemon service stop` step finished, not from the end of the restart (`judge_pci` in `scripts/upgrade_rehearsal.py`; Sam 2026-12-14, T2 `nexus/sam-ruling-880-step6e-2026-12-14`, item 3: a build that finishes while the start is running can never be seen after the restart, so the end of the restart fails a build that was kept). The in-flight build counts as kept only if the same pid is seen building after the stop finished AND the engine log carries a `pci_anchor_adopted` line with that index AND the index ends valid (a build also leaves the progress view when the next boot terminates it, so pid continuity alone proves nothing); each index is built by exactly one pid, every index ends valid, and the engine log carries no `pci_index_dropped` (failed_build), `pci_index_build_not_done` (CONNECTION_LOST) or `pci_ddl_failed` (57P01) after the restart. A rebuild under a new pid is the failure it catches.

The last line is the gate's own, `UPGRADE REHEARSAL GATE: <word> ...`, and the only one the wrapper reads (per-start lines say `UPGRADE REHEARSAL START`). The exit code says the same:

- exit 0, `PASSED`: every start passed and no non-default setting was used.
- exit 1, `FAILED`: a breach, a failed step, a non-vacuity finding, a postmaster that survived the run, or a wheel build that failed. A run that ends with no gate line is FAILED too.
- exit 2, `NOT RUN`: the harness could not start (no usable Python, an unreadable PyPI listing, or the candidate wheel's version already published on PyPI because the bump was skipped) or a start's ceiling is PENDING; each prints its own `GATE: NOT RUN` line. Or `NOT THE RELEASE GATE`: every start passed but some option was set to other than its default (any of them, for example `--standin`, a single `--from-version`, `--engine-jar` or `NEXUS_SERVICE_JAR`, any `--*-ceiling`); `--work`, the target, `--json-out` and `--keep-work` do not count.

Only exit 0 clears 6e. A FAILED is a release blocker, never waived here: a silent or slow step is what the user sees. The stamp-wait exemption of 2026-12-07 was 8.7.0's alone (rulings index); from 8.8.0 on every FAILED blocks the tag. NOT RUN and NOT THE RELEASE GATE are not passes either, and a release does not proceed on them.

A failure prints `FAILURE EVIDENCE PRESERVED: <dir>` on stderr: the step logs, verdicts and the engine and PG logs stay in that directory on the run host under its temp directory, and the multi-GB work tree is removed. Copy those logs into the cut bead promptly, and paste each start's step table there too.

A run that ends with no gate line and no verdict (`lab-remote` exit 98 because another run holds this worktree's copy, `lab-run` exit 137 over the class's memory cap, a dropped ssh) is an infrastructure outcome, not a judgement of the candidate: rerun it (`--wait` on 98), never run the script unwrapped on the host. A driver that dies without a gate line (a crash, a bad flag) makes the wrapper print its own `GATE: FAILED` and exit 1.

A setup failure is not a judged breach. When a start's install, prepare, engine start or version check fails (the network, PyPI, a stuck download), the start reports a `setup step ... failed` finding and every later step carries that reason; the gate line is FAILED (exit 1) but nothing about the candidate was judged. Rerun the gate; the same setup failure twice is a blocker to run down before the cut. A judged breach is a `package-upgrade`, `upgrade`, `doctor` or `search` step that says silent, ceiling or failed, or a non-vacuity or PCI finding: that is the candidate, and rerunning without a fix proves nothing.

Preparing a store takes about 13 minutes for each 86,000-row start and about 20 minutes for the five-collection 7.76.0 start; the PCI end wait adds up to 900 s; installs and the wheel build come on top. The `nx upgrade` times of the 8.8.0 runs are in the history file.

Seed cache (preparation only; no criterion, ceiling, limit, judgment or exit code changes). Once a start's store is prepared, the driver saves it on the run host under `~/.cache/lab-remote/upgrade-rehearsal-seeds/` (`$NEXUS_UPGRADE_REHEARSAL_SEED_CACHE` moves the root; never the work dir or the repo), keyed on the previous release, its engine tag, the platform, the Python, the prepare command and the sha256 of the seeder scripts, and restores it in place of the seeder when the key matches and the entry checks out; any doubt seeds in full. An entry unused for 30 days is removed. The wall-time sentence above describes a cache miss. The prepare row of each table is a setup row that reads `store restored from cache <key> (saved <date>)` on a hit and `seeded (cache miss, saved <key>)` on a miss; say which in the relay. The cache is on by default, so a run that uses it is still the release gate (Sam, 2026-11-16, by dialog in halcyon's session: "On by default, counts as the gate"). `--no-seed-cache` seeds every start in full and, like any option set to other than its default, makes a pass NOT THE RELEASE GATE; a custom `--prepare-cmd` bypasses the cache. What a hit changes for the judged steps, and the restore conditions, are in the history file and in the header of `tests/e2e/upgrade-rehearsal.sh`.

The plugin-only fast lane does not run it: the wheel and engine that lane ships are the base tag's, apart from the version, so there is nothing new to rehearse.

### 6f. Cloud leg on the release candidate (BLOCKING; the cloud test tenant only)

Sam, 2026-11-19: 8.5.0 shipped two faults only cloud mode showed (the CDN stripped `X-Nexus-Identity-Token`, so identity-line board writes answered 403; the laptop's data credential could not create seats), and every gate ran against a local engine. After Step 4b has moved this release's ledger entries to `## Shipped`, and before the tag, run `tests/e2e/cloud-leg.sh` on `RELEASE_SHA`, inside an announced cloud window, against the cloud test tenant only (run `scripts/build-gate-jar.sh` first: the local slot boots the gate jar):

```bash
rm -rf output/candidate-wheel && uv build --wheel -o output/candidate-wheel/   # output/ is git-ignored
tests/e2e/cloud-leg.sh --wheel output/candidate-wheel/conexus-X.Y.Z-py3-none-any.whl --window <window-id> --release vX.Y.Z
```

It installs the wheel into a scratch HOME, drives the core write paths (identity-line T2 write, seat and identity, mailbox send and claim, T1, T3 round trip) and each route of THIS release's `## Shipped` wire-ledger entries (`docs/wire-contract-pending.md`, selected by `--release`) through the real client, once on a local engine and once through the public edge, and FAILS on any 4xx or 5xx the cloud run returns that the local run does not. It also fails on an unmapped ledger route (map it in `ROUTE_MAP`, or `--accept-skip "<route>:<reason>"`) and on zero ledger entries (a release with none says `--no-ledger-entries-ok "<reason>"`). A route whose engine half the cloud does not run yet (read from `GET /version`) is SKIPPED, not driven, and the verdict reads `NOT A RELEASE PASS` (nexus-h4hge): that report does not clear the tag. The run that clears it passes `--require-deployed`, which fails on any such skip. When every paired entry is `[additive]` the engine deploys first and that run precedes the tag; when a non-additive entry holds the deploy for the client tag, the leg cannot drive those routes before the tag, so say so on the cut bead and run the `--require-deployed` leg right after the deploy. A red in the run before the tag blocks the tag; a red in the rerun after the deploy is a release fault, to roll forward or escalate, since the tag already stands. It refuses without the window marker (`~/.config/nexus-cloud-windows/<id>.window`, mode 0600, at most 4 h, written by the releaser after announcing the window: it records an announcement and does not verify one), on any credential but the `release-test` tenant's (1Password item `nexus cloud test tenant (release-test)`, read with `op-auto`), and on any edge but `api.conexus-nexus.com`. `--local-vs-local` proves the plumbing with no cloud. Run no other cloud walk outside a window. Paste the report, from the `examined` line to the verdict line (counts, `ledger entries driven`, window id, run id, `PASSED`), onto the cut bead.

### 8. Pre-push verification (do NOT skip)

Run from the release branch BEFORE pushing, right after Step 5a, before any long gate (measured once, 2026-12-14, warm, on the laptop: about 3 s for the two pytest lines together; the greps are instant):

```bash
git diff --name-only main..HEAD          # all release files must appear
nx --version                             # must NOT yet print X.Y.Z (reinstall happens post-tag)
grep '^version' pyproject.toml           # must equal X.Y.Z
grep '"version"' .claude-plugin/marketplace.json    # every plugin entry must equal X.Y.Z
grep '"version"' conexus/.claude-plugin/plugin.json # must equal X.Y.Z
grep '"version"' sn/.claude-plugin/plugin.json      # must equal X.Y.Z
grep '"version"' tool-spill/.claude-plugin/plugin.json  # must equal X.Y.Z
grep '"version"' prose-edit/.claude-plugin/plugin.json  # must equal X.Y.Z
grep '"ref"' .claude-plugin/marketplace.json        # every plugin entry must equal "vX.Y.Z"
grep '"version"' mcpb/manifest.json                 # must equal X.Y.Z
grep '^version' mcpb/pyproject.toml                 # must equal X.Y.Z
NX_TEST_T2_SUBSTRATE=none uv run pytest tests/test_install_constraints_pin.py tests/test_engine_version.py -q   # the constraints and engine-pin parity
NX_TEST_T2_SUBSTRATE=none uv run pytest tests/test_plugin_structure.py -q -m "" -k TestMarketplaceVersion  # marketplace version and ref parity; the file is lint-marked, so -m "" is needed or nothing is selected
```

The version+ref strings must all line up. CI's `TestMarketplaceVersion` parity checks (version field AND `source.ref` field, looped over EVERY plugin marketplace.json lists — not a fixed count) fail the build if any mismatch. Add one more `grep '"version"' <plugin>/.claude-plugin/plugin.json` line here for each plugin marketplace.json gains; the four shown are today's set (conexus, sn, tool-spill, prose-edit), not a ceiling.

### 7b. Push, open the release PR, merge (nexus-mkj6u: replaces direct-to-main)

Part 1 (push and open the PR) runs right after Step 8, before 0c: `git rev-parse HEAD` equals `RELEASE_SHA` and Step 8 has passed. Part 2 (merge) runs after Steps 0c to 6f are green on `RELEASE_SHA` and PR CI is green. A commit made in between, for a gate red or a CI red, is a change class in "What a change voids"; push it and rerun what the table marks.

**When this release pins a NEW engine tag, open the PR only after that tag is published** (draft=false, every asset attached):
```bash
uv run python scripts/check_engine_release_floor.py --require-windows engine-service-vA.B.C   # exit 0 before `gh pr create` or any push to the open release branch
```
`--require-windows` is the strict form of "published": it always requires the six Windows assets (36 in all, 27 for a tag cut before the POSIX engine archives), so a tag cut with `NX_WINDOWS_RELEASE_LEGS` off fails it even though it is published (30 assets). That is intended for a client that must carry Windows: the recovery is another engine cut with the switch on, never a pin on the Windows-less tag. A cut that deliberately ships without Windows is Sam's call; confirm it by hand (`gh release view <tag> --json isDraft,assets`: not a draft, the 30 assets) and say so on the cut bead. PR CI, the hellmini suite and the battery all boot the engine substrate, which downloads the PINNED tag's PG bundle. Before the tag is published every substrate-backed test fails at setup, and a refused or failed CI run is a wasted round: check first. Opening a PR, or pushing to a branch that has one, IS a long run for this reason.

**A paired release's relay attestation is already in this branch's tree (Step 5a).** Before handing over the PR, in the release worktree, re-run Step 0's `--paired-deploy engine-service-vX.Y.Z` form: it runs the same relay check as the workflow's `--paired-deploy-auto` whenever the cloud is still below the floor. The battery does not run this check; only the release workflow does.

**The release tree carries no engine source past the pinned tag.** The floor gate's source-ancestry arm refuses a tree whose `service/src/main` differs from the pinned engine tag. A release branch based on develop can carry such source, so before stacking beads on it run `git diff --stat engine-service-vX.Y.Z HEAD -- service/src/main`: anything non-empty waits until after the client tag. A patch release with no new code is based on main, not develop. The same arm runs in the post-tag bare verify (Steps 0 and 12), and a develop checkout after the release has engine source past the pin: run the post-tag verifies from a worktree at the client tag. A client that ships with engine source its pinned engine lacks has features its engine does not (the 7.1.0/v0.1.62 inversion).

```bash
git push -u origin release/vX.Y.Z
gh pr create --base main --title "release: conexus X.Y.Z" --body-file <body.md>
```

The body follows `docs/contributing.md` § Git Workflow: two or three plain sentences first (what this release changes for a user, and anything a reviewer must check), any `Closes #N` lines, then the full release notes inside `<details><summary>Details</summary> ... </details>`.

A PR body closes an issue only with `Closes #N`, `Fixes #N` or `Resolves #N`, one per line; a plain reference leaves the issue open (PR #254). If the release PR is meant to close issues, write the keyword lines in the opening lines of the body file.

PR CI now runs beside the gates. A CI red is fixed like any gate red: a fix commit, a new `RELEASE_SHA` on the bead, and the gates the table marks rerun.

Part 2. When the gates are green on the final `RELEASE_SHA` and CI is green on the same head, merge:

```bash
: "${RELEASE_SHA:?set it from the cut bead}"
[ "$(gh pr view <N> --json headRefOid -q .headRefOid)" = "$RELEASE_SHA" ] || { echo "the PR head is not the gated sha"; exit 1; }
gh pr merge <N> --merge   # NOT --squash — preserves the chore(release) commit verbatim; NEVER --auto (see below)
git fetch origin main     # the merge commit is now origin/main; nothing checks out main
```

Never `gh pr merge --auto` on a release PR: it fires when the required checks pass, including while a non-required check is red, and squashes only the tip at that moment, orphaning later pushes (three times, 2026-05 to 2026-06). Merge by hand, after CI is green.

Why merge-not-squash: tag-push (Step 9) must reference the release commit by SHA. Squash rewrites the SHA; merge preserves it. The optional `source.sha` field in marketplace.json (if you added it pre-tag) would point at the original branch SHA, not the squashed one.

If you forgot something — say you missed the `source.ref` bump — push another commit to the release branch and re-CI. No rebase needed; CI re-runs.

### 8a. Optional: bump source.sha post-merge (defends against tag force-push)

After Step 7b's merge lands on main, the release commit has a known SHA. Optionally add it to marketplace.json's `plugins[].source.sha`. Main takes changes through PRs only, so this is a second, small release PR; there is no direct push to main:

```bash
git fetch origin main
MERGE_SHA=$(git rev-parse origin/main)  # the merge commit Step 7b produced
git switch -c release/vX.Y.Z-pin-sha origin/main   # in the release worktree
# Edit .claude-plugin/marketplace.json: add "sha": "$MERGE_SHA" alongside "ref": "vX.Y.Z" for every plugin the file lists
git add .claude-plugin/marketplace.json
git commit -m "chore(release): pin sha for vX.Y.Z"
PIN_SHA=$(git rev-parse HEAD)   # write it on the cut bead
git push -u origin release/vX.Y.Z-pin-sha
gh pr create --base main --title "release: pin sha for vX.Y.Z" --body-file <body.md>
```

Wait for CI green and merge by hand with `gh pr merge <N> --merge` (never `--auto`), as in Step 7b. Step 9 then tags the NEW merge commit on main, not `MERGE_SHA`. Record the pin PR's head as `PIN_SHA` on the cut bead (`git rev-parse HEAD` on the pin branch): Step 9 compares main's tree with `PIN_SHA`'s when this step ran, and `RELEASE_SHA` stays the gated sha.

Tradeoff: an extra PR cycle and commit on main, and for that whole CI cycle main's marketplace.json already names a `vX.Y.Z` that is not tagged yet, so a plugin install in that window fails. It guards against someone force-pushing the `vX.Y.Z` tag. For solo / small-team projects the `ref` alone is usually fine; skip this step unless the force-push risk outweighs that window. This commit is plugin surface (`marketplace.json`) after the gates ran, so by "What a change voids" it voids 0c and the plugins leg: run `tests/e2e/release-battery.sh --only plugins` (it runs the preflight and that leg) after the check below, which stands in for the `RELEASE_SHA` check for this one rerun, and write `PIN_SHA` beside the result on the bead, or say on the cut bead why the `source.sha` field is outside what they read.

```bash
: "${PIN_SHA:?set it from the cut bead}"
{ [ "$(git rev-parse HEAD)" = "$PIN_SHA" ] && [ -z "$(git status --porcelain)" ]; } || { echo "not the pin branch head"; exit 1; }
```

### 9. Tag and push IMMEDIATELY after merge (triggers Release workflow + PyPI publish via OIDC)

**PAIRED-RELEASE DEPLOY ORDER (nexus-1emxn).** The "deploy fires at tag push" relay is human-mediated and PyPI publishes in about 90 s, so a refusal window can open on the releaser's own box. Before pushing the client tag of a PAIRED release, settle which branch applies:

- **All wire-ledger `## Unshipped` entries carry `[additive]`** (old client + new engine safe — `check_engine_release_floor.py --client-precondition` accepts this shape by name): have the engine DEPLOYED before this step. The client tag then cannot open a window at all. This is the preferred branch whenever the ledger allows it.
- **Any entry is not additive**: do NOT push the tag until the redeploy is staged with conexus — image built, a named trigger ("fires when vX.Y.Z appears on origin") — and that is CONFIRMED back. An unstaged non-additive pairing does not tag; "I'll send the relay right after" is the exact shape that opened both measured windows. This is a human confirmation; no script checks it.

Authority for the protocol: `docs/agents/engine-service-release.md` (nexus-1emxn refinement paragraph) — this step carries the operational form; on any wording conflict, that file wins.

The releaser pushes the tag: Sam, or the AI on Sam's go for the named release (`engine-release` skill Step 4). After Step 7b's PR merges (or, when you ran Step 8a, the pin PR's merge commit), fetch and tag `origin/main`, with no checkout of main. When Step 8a ran, set `PIN_SHA` from the cut bead before the block (the pin PR's head tree is what main carries now); when it did not run, leave `PIN_SHA` unset and the check compares against `RELEASE_SHA`:

```bash
git fetch origin main
TAG_TARGET=$(git rev-parse origin/main)  # the merge commit you mean to tag; write it on the bead
: "${RELEASE_SHA:?set it from the cut bead}"
EXPECT_SHA="${PIN_SHA:-$RELEASE_SHA}"
[ "$(git rev-parse "$TAG_TARGET^{tree}")" = "$(git rev-parse "$EXPECT_SHA^{tree}")" ] || { echo "main's tree is not the gated tree: name what differs and run the gates the table marks"; exit 1; }
git tag -a vX.Y.Z -m "conexus X.Y.Z" "$TAG_TARGET"
git push origin vX.Y.Z
```

**Post-tag check for the Codex marketplace (right after the push).** The tag must carry the Codex packages and the catalog on main must pin it:

```bash
git fetch origin main --tags
git ls-tree -r --name-only vX.Y.Z -- codex/conexus/plugin.json codex/sn/plugin.json codex/conexus-prose-edit/plugin.json   # three lines
git show vX.Y.Z:.agents/plugins/marketplace.json | python3 -c 'import json,sys; [print(p["name"], p["source"]["ref"]) for p in json.load(sys.stdin)["plugins"]]'   # every ref is vX.Y.Z
git show origin/main:.agents/plugins/marketplace.json | cmp - <(git show vX.Y.Z:.agents/plugins/marketplace.json)   # main serves the tagged catalog
uv run python scripts/build_codex_plugins.py --output "$(mktemp -d)"   # now the ref exists, so the build's ref check runs and refuses a tag without codex/
```

A red here means users who add the marketplace get a catalog that cannot install: stop and tell Sam before anything else (a tag is not moved, `docs/contributing.md` § Break-glass).

Tag-push must follow the commit on origin in tight succession (seconds). marketplace.json's `source.ref` points at `vX.Y.Z`; if any user runs `/plugin install` between commit-push and tag-push, the install would fail.

Tag-immediately is safe even though the merge commit's own check-runs have not arrived yet at that point (main has no push CI; the merge commit only gets its own `pytest-gate` check-run from the develop-push CI fired by step 11b's back-merge, ~15 min later). The nexus-jvhsw evidence gate (`scripts/check_release_ci_evidence.py`) accepts evidence from the merge commit's second parent — the PR head, whose checks already ran and completed at PR-merge time — when the merge commit's own evidence is still missing (nexus-au8zz). It only does this after confirming, via GitHub's own PR-association record, that the parent is genuinely the head of a merged PR whose `merge_commit_sha` is the tagged commit — never on the two-parent shape alone. A publish run that reds citing "no check-run named 'pytest-gate'" on a genuinely fresh tag now indicates a real problem (e.g. a broken/renamed required check, or a merge commit with no PR-head parent), not this race — investigate it rather than assuming a retry will clear it. A run that instead prints `CANNOT VERIFY` (exit 2, distinct from the red `BLOCKED` exit 1) means the gate could not reach the GitHub API to resolve the parent, its check-runs, or its PR association — a transient network/API issue, not evidence the release is broken; retry once connectivity is confirmed.

Do NOT use `gh release create`: the Release workflow at `.github/workflows/release.yml` creates the GitHub release automatically from the tag and extracts notes from CHANGELOG.md. Running `gh release create` produces a duplicate.

Do NOT run `uv publish` or `twine upload` manually: the Release workflow handles this via OIDC trusted publisher.

### 10. Watch and verify the Release workflow

```bash
gh api repos/Hellblazer/nexus/commits/<merge-sha>/check-runs --jq '.check_runs[] | [.name, .status, .conclusion] | @tsv'   # read once; re-read later, never `gh run watch` or a polling loop (AGENTS.md worktree rule 7)
```

Read completion from the check-run `conclusion` (or the run's own status). The jobs API and `statusCheckRollup` can show a job in progress forever on a completed run, and a wait on them never fires (7.6.0, 2026-08-11). A run that sits at `waiting` is a deployment-environment approval, a person's click, never runner backlog: find the pending environment and tell Sam (`.claude/rules/ci-and-runners.md` § GitHub Actions traps).

One job must complete: `Build and publish to PyPI`. There is no tag-time pytest matrix: the tag points at a main merge commit whose identical tree just passed the release PR's required checks. The publish job verifies tag == pyproject version before building.

**A burned tag means the local battery has a shape gap.** Do not move the tag yourself (`docs/contributing.md` § Break-glass: a failure in the pipeline retries through `workflow_dispatch`; a failure in the tagged tree is fixed by the next version; re-pointing a tag is an admin decision). Before cutting that next version, reproduce the failed job's exact commands locally, fix everything that shape surfaces, not only the visible line, then cut once ("It's ALWAYS just one more thing", Sam, 2026-09-05). Then build the shape into a rehearsal leg (nexus-xihsm) rather than filing it. Source: memory `feedback_release_and_develop_ci` § release_and_ci_mechanics.

### 11. Verify release landed

```bash
gh release view vX.Y.Z
curl -s "https://pypi.org/pypi/conexus/json" | \
    python3 -c "import sys,json; print(json.load(sys.stdin)['info']['version'])"
```

Both must report `vX.Y.Z` / `X.Y.Z`. **Do not declare done before this check passes.** PyPI publish is skipped when a gate before it in the Release workflow fails (the tagged commit's check-run evidence, the tag-matches-pyproject check, the engine-floor check, the relay attestation); the workflow runs no pytest at tag time. The tag alone does not guarantee publication.

The aggregate JSON above lags the simple index (7.48.0 and 7.49.0 both): a still-old `info.version` is not a pass, and not yet a failure. Re-read after a few minutes; once `https://pypi.org/simple/conexus/` serves the wheel, rerun any check that read the aggregate (`tests/e2e/fresh-install-mvv.sh --published X.Y.Z` is the usual candidate) rather than treating the first red as a publish failure.

### 11b. Back-merge main into develop (MANDATORY — ends the stale-develop class)

Run it from a linked worktree on a branch cut off `origin/develop`, never from the primary (it keeps `develop` checked out and is not edited: AGENTS.md worktree rules 2 and 3, so `checkout develop` is refused in a worktree and forbidden in the primary). Cut a fresh worktree for it and leave the release worktree alone: Steps 11c and 12 run from a worktree at the client tag (in the release worktree, `git switch --detach vX.Y.Z`), and a back-merge branch there would be in their way.

```bash
# From the primary (the relative path is the primary's sibling directory):
git fetch origin develop main
git worktree add -b backmerge/vX.Y.Z ../nexus-wt/<session>-backmerge origin/develop
cd ../nexus-wt/<session>-backmerge    # everything below runs here
git merge origin/main --no-edit    # conflict-free right after a release (the release
                                   # branch just CONTAINED develop), but clean is
                                   # NOT correct: check CHANGELOG.md below first
```

**Check the CHANGELOG section before the push.** Git can auto-merge `CHANGELOG.md` with no conflict while every entry develop added after the cut lands under the release heading, so the release section claims code the tag does not carry. Diff develop's `## [X.Y.Z]` section against the tag's:

```bash
diff <(git show vX.Y.Z:CHANGELOG.md | sed -n '/^## \[X.Y.Z\]/,/^## \[[0-9]/p') \
     <(sed -n '/^## \[X.Y.Z\]/,/^## \[[0-9]/p' CHANGELOG.md)   # must be empty
```

Move every extra entry (with its `###` heading) back under `## [Unreleased]` in this same merge commit. The fast lane below hand-resolves this merge, but its CHANGELOG order carries the same risk: run this check there too.

Push from that worktree with `--source HEAD`, which pushes the worktree's commits and leaves the local `develop` (the primary's) alone:

```bash
M=$(git rev-parse HEAD)    # the merge commit, the one sha you vouch for
scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range "$M"
# step 1 prints the files and a digest and pushes nothing (exit 7); read the list
# (it should be the release's bump files and main's release commits), then:
scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range=<digest> "$M"
# the merge commit vouches for what it merged in (nexus-9wxu6)
```

Three things stand between the merge and `PUSH_OK`, none of them optional:

- **The check gate runs against the pushed tree.** Beyond the always-on checks, this merge carries `pyproject.toml`, `uv.lock`, docs and plugin files, so it needs BOTH heavy proofs: the docs-readers selection and the write-seam gate, each a `scripts/watched_pytest.py --status` file made on this merge's own tree sha and passed with `--proof <file>` (repeatable). Step 1 stops at the scope audit (exit 7, the list and the digest) before the check gate runs, so it shows no proof refusal. The refusal comes on step 2: a missing proof refuses (`PUSH_REFUSED_DOCS_READERS` / `PUSH_REFUSED_WRITE_SEAM`, exit 14) and prints the three-step chas recipe and the whole re-push line with `--proof` added. To avoid the extra round, make both proofs on the merge commit `M` before step 2 (the tree must be clean at `M`; a later commit changes the tree and voids them). The other way is `--skip-docs-readers '<reason>' --skip-write-seam '<reason>'`; each reason goes on stdout and into the push record, so write the real one (what the same files already passed in, with the run) and never a placeholder.
- **The develop-red hold.** While a red is open on `board/ci/nexus-develop--owner`, a push from anyone but the red's owner or a suspect's pusher is refused (`PUSH_REFUSED_DEVELOP_RED`, exit 13). The back-merge is not a fix for it, so say so on the bus and wait for the red to clear when you can; `--red-fix '<reason>'` pushes past the hold, on the record, and is for a merge that touches nothing the red names (state that in the reason). A develop red that the merge could worsen is Sam's call.
- **The primary follows.** Once the push lands, fast-forward the primary in the same breath (`git -C <primary> merge --ff-only origin/develop`, worktree rule 9), and read the pushed sha's develop CI before cutting anything else on it (rule 7).

Why mandatory: from 6.12.0 through 6.17.0 no release was merged back, develop's seven manifests froze together at 6.11.0, and every parity test stayed green on a coherent lie. Do it every release, zero-change releases included; the incident text is in the history file.

### 11c. Post-publish: published-bytes UPGRADE journey (nexus-86mx2, 2026-08-14)

The first two commands below drive the just-published PyPI bytes, not the working tree — "identical tree" is an argument that the pre-tag battery already ran this; it is not a run of the actual published artifact. The third drives the published plugins as the marketplace installed them. Run them once Step 11 confirms PyPI shows the new version.

```bash
tests/e2e/fresh-install-mvv.sh --published X.Y.Z    # FRESH-install axis, published bytes
NEXUS_TARGET_RELEASE=X.Y.Z tests/e2e/migration-rehearsal/run.sh --package-upgrade   # UPGRADE axis, published bytes
tests/e2e/plugin-out-of-repo-gate.sh --installed X.Y.Z --sweep   # PLUGIN axis, installed marketplace copies: static pass over the installed copies + the fixture canary (it does not load them) + the advisory per-target sweep (laptop: needs claude)
```

The first (nexus-796zn) is the post-publish shakedown for a box that has never run conexus before, see Step 1's `mvv` entry. The second (nexus-86mx2) closes the loop the pre-tag `--package-upgrade` run cannot: that run always upgrades to the WORKING-TREE wheel, which proves the code but not the bytes PyPI now serves (a difference in wheel packaging, MANIFEST.in or dependency resolution at the real `uv tool install` layer, the nexus-l2ku5 shape, is invisible to a worktree-wheel run). `NEXUS_TARGET_RELEASE=X.Y.Z` makes `run.sh` download the real published wheel from PyPI (sha256-verified against PyPI's own JSON API) and upgrade to THAT, with the same GH #1402 convergence assertions. Must end `PACKAGE-UPGRADE CONVERGENCE MVV PASSED — ... -> published conexus X.Y.Z -> ...`; the verdict line always names which target ran, and a plain `-> working tree` on a post-publish run means `NEXUS_TARGET_RELEASE` was not set and the loop was NOT closed.

**Formula-PDF / MinerU coverage (default-on, required; nexus-gqrg0 GH #1533, nexus-tr1rj.20 RDR-237).** PR CI's resolver-bound pin test (`tests/test_install_source_wiring_pins.py`; the battery does not run it) covers the LOCAL wheel's dependency resolution only. The `--published` invocation above also proves that the PUBLISHED dependency resolution indexes a real formula PDF through MinerU (`tests/fixtures/bft-to-smr.pdf`, `--extractor mineru`) and that the added chunk's `extraction_method` is literally `mineru`. It installs `conexus[pdf]` for that, so the plain command above runs it; the summary block above the PASSED sentinel (two lines up, with the leg 9b line between) reads `formula-PDF check (MinerU, published bytes, uv-tool layer): ran`.

Since RDR-237 every PDF goes to MinerU and PR CI carries no MinerU end-to-end check by decision. This run is the release's only MinerU end-to-end coverage, so a release is not closed out without it. It runs against the published bytes, after the tag and publish, so a red result cannot stop the ship: it means yank or fix forward, and it goes to Sam. It pays a MinerU pipeline model download (~2-3 GB) on a cold cache.

A skip is allowed only with a recorded reason, the way a skipped slim leg is named in the summary and a pass-by-default gate is named in the ship record:

```bash
NX_MVV_FORMULA_PDF_CHECK=0 NX_MVV_FORMULA_PDF_SKIP_REASON='<why>' \
    tests/e2e/fresh-install-mvv.sh --published X.Y.Z
```

Without the reason the script refuses (exit 2) before it does anything. With it, the summary line reads `formula-PDF check (MinerU, published bytes, uv-tool layer): SKIPPED (reason: <why>)`; copy that line and the reason into the ship record. A skip is a release decision: take it to Sam. The first release that carries RDR-237 also needs the Minimum Viable Validation done before the tag (see the prerequisite near the top of this file).

**Plugin out-of-repo gate (nexus-z7ddd).** A user's project has no nexus checkout, so a relative `../resources` link, `conexus/registry.yaml` or a repo script that opens inside the checkout fails there. Two runs, with different standing:

- **The pre-tag battery's `plugins` leg is the static pass plus a live canary.** `--all` runs the static pass over the four plugin directories of the checkout (every file reference classified; the allowlist and its stale check; deterministic) plus a canary: a fixture plugin the gate builds with random nonces, six short `claude -p` runs judged on the Read events, the text Claude Code delivered and each run's init event. The model's prose is not consulted, except that a session has to print its nonce. The canary loads its own fixture through `--plugin-dir`; it does not measure the plugins as the marketplace installed them, and whether the two substitute alike is not measured. It measures what the static classes assume (the plugin-root variable is substituted in an agent, a skill's SKILL.md and a command, and is NOT substituted in a file the model Reads, in an agent's frontmatter description, or when written without braces; a skill's base directory is announced and a relative link resolves against it) and fails when Claude Code says otherwise. A model that skips a step leaves a measurement missing: that session is retried twice with a pause, and then the leg is UNVERIFIED. UNVERIFIED is red: rerun the leg (an API error, a rate limit or an outage looks the same), never waive it. No per-target model sweep is in the battery. On chas or in CI (no `claude`) the leg is static only, and both its row and the battery's closing line say so: run it again on the laptop.
- **`--installed X.Y.Z --sweep` after publish is advisory.** It runs the static pass over what the marketplace delivered, `~/.claude/plugins/cache/nexus-plugins/<plugin>/X.Y.Z` for `conexus`, `sn`, `conexus-tool-spill` and `conexus-prose-edit`, plus the same fixture canary (the canary does not load the installed copies), then the sweep: one `claude -p` per agent and loadable skill, the model quoting and Reading each reference. Update the marketplace first (`/plugin marketplace update nexus-plugins`, then update each of the four) so all four directories exist at X.Y.Z, with a `plugin.json` that names that plugin and that version; a plugin missing there, mislabelled or hollow fails the run, it is never skipped.

Read the verdict as follows:

- Expected shape: `conexus` and `conexus-prose-edit` passed, `sn` (hook-injected sections only) and `conexus-tool-spill` NOT-APPLICABLE. The gate pins this: a `conexus` that is NOT-APPLICABLE, or an `sn` with no hook markdown, is a hollow plugin and a failure.
- The sweep fails only on definite evidence from events (a Read error on a path that exists, a Read given the literal variable or a relative path from an agent, a path opened from a nexus checkout, an init event that shows another plugin, an MCP server, other tools or a non-default permission mode). What the model only quotes is not evidence. A target it could not probe is UNPROBED: counted and named, retried twice, never red. Below its coverage floor (at least one opened reference per mechanism) it is UNVERIFIED, exit 2.
- Exit 2 (`UNVERIFIED`) is not a pass. `(static pass only)` in a verdict means `claude` was absent.
- The live runs are isolated from the real install, as far as the gate observes: the plugin under test runs from a scratch copy with its hooks emptied and its agents narrowed to Read, `NX_UPGRADE_AUTO=0`, scratch tool, cache and config directories and an empty plugin registry, and every run's init event is checked for any other plugin, MCP server or tool. The sign-in is read from the real HOME, and `~/.claude.json`, the plugin cache and the model's own context (`~/.claude/CLAUDE.md`, rules) are not observed. Claude Code files a project directory under `~/.claude/projects` for each run; the gate removes its own (only that one, only when it holds nothing but subagent meta files), and `plugin-out-of-repo-gate.sh --clean-residue` lists and removes earlier runs'. If a gate run ever leaves a `gen-*` directory under `~/.local/share/nexus/tools`, that is a gate defect.
- A red result is a plugin defect in the published copy: fix forward as a plugin-only patch release and take it to Sam. A reference that must stay as written goes in `tests/e2e/plugin-out-of-repo-allowlist.txt` with a written reason; that file ships empty, and a stale entry fails the gate.

Logs for a run you want to keep: add `--out <dir>` (one subdirectory per plugin holds the stream-json events and `gate.log`).

### 12. Reinstall local tool and verify

**After a release the sessions hold, then move together** (Sam, 2026-10-22: he wants every session on one version). While other sessions are live, nobody runs `nx upgrade`, `scripts/reinstall-tool.sh` or `claude plugin update`, and no session restarts itself, this one included: mixed nx and plugin versions across sessions hit hook and verb skew, and a floor-bumped client spawned before the cloud engine is deployed gets the managed service refused (GH #1402). One run does all of it, so hand Sam that command instead of reinstalling only this session's nx:

```bash
~/.local/bin/claude-restart-sessions --ask-ready      # asks every idle session whether it can restart; read the replies with --status
~/.local/bin/claude-restart-sessions --nx X.Y.Z --dry-run   # read it, then the same line without --dry-run
```

`~/.local/bin/claude-restart-sessions` is a symlink to `scripts/claude-restart-sessions`; its docstring is the reference for every mode (`--nx`, `--fresh`, `--ask-ready`, `--status`, `--revive`). `--fresh` has a cost: the peer-name lease stays held by both session ids for up to 300 s after each restart, so `mailbox_send` by name is refused while by id works, and anything keyed on the old id (its mailbox, its T1 board subscriptions, unflagged scratch) is orphaned; the log names each old id for `claude --resume <id>` back-out. With `--nx` it runs the engine gate (re-reading `/version` every 30 s up to `--engine-wait`, default 1800 s, so a paired release's redeploy can land; `--skip-engine-gate` on a local-mode box), then `reinstall-tool.sh conexus==X.Y.Z`, then the marketplace and plugin update, and restarts nothing unless every step holds. The exact pin exists because a bare `conexus` spec can resolve from uv's cached index just after a publish: read `nx --version`, never the "built generation" line. The script does not run `uv cache clean` (Sam, 2026-11-19): it waits on `~/.cache/uv/.lock`, which every live session's MCP server holds. The pin, the `nx --version` check and the plugin version check turn a stale index into an abort, never a silent wrong install. Before handing Sam the command:

- Before `--ask-ready`, post the upgrade hold on the board and message every live peer. The hold is a one-way announcement: it asks for no reply, and no peer answers READY to it (Sam, 2026-11-19; two ready rounds cost every session two turns). The script's file reply is the only readiness answer. The ask the script sends names each session's own background tasks and tells it to stop them with TaskStop, finished ones included, before it answers ready. A session with the channel gets the ask as mail whatever its status; one without it is typed to only when idle, so a session pinned at `shell` is not typed to and is skipped after `--wait`. A later `--ask-ready` round within `--ready-max-age` asks again only the sessions whose last answer was not ready, missing, unreadable or stale, or who have since gone busy or opened a shell, and keeps the others' fresh ready answers; `--status` names the sessions it re-asked and the answers it kept. Re-run it until `--status` shows every target ready. A session `--status` lists as not asked (no channel, and not at its prompt) never sees the ask: message it directly to stop its background shells and agents with TaskStop, finished ones included, then re-run `--ask-ready`. Start the restart soon after the round: a kept answer can be close to `--ready-max-age` old, and the go gate and each session's guard refuse an answer past it (nothing restarts; ask again). If the `--nx` install aborts because the new version does not resolve yet (PyPI's index can lag a publish by minutes), nothing was restarted: wait and run the same command again.

- Read the dry run's `-n` values against ListAgents. A restart keeps each session's CURRENT name (Sam, 2026-10-31); before the script dropped the launch `-n`, every `/rename`d session would have come back as `nexus_7ff`.
- A session pinned at status `shell` is not restarted (the script waits for idle and skips it after `--wait`, 600 s). Live background shells keep that status even when the prompt is idle, finished background agents' shells included (footer "N shells"): stop stale agents' shells (TaskStop) and check every pane footer for "shells". `--force` restarts such a session anyway.
- Afterwards read `~/.claude/restart-sessions.log` for `N of N resumed`, and `nx --version` must print X.Y.Z. After a reboot the restart mode finds nothing (it needs live pids); `claude-restart-sessions --revive [--dry-run]` resumes the sessions whose transcripts were written in the 30 minutes before boot.
- A restart that misbehaved (a session not resumed, a pane closed, a missing wake, a busy session exited) is read from `~/.claude/restart-sessions.log` and understood before the next restart. There is no sandbox run for it: the restart sandbox and its pass record were removed (Sam, 2026-11-19), and the script no longer checks for one.
- Read the `SKIP` lines in the log and the "(M skipped: not on this tmux server)" note on the script's last line and on the log's `=== done` line. A skipped session was not restarted: the run reaches one tmux server and restarts only the sessions that server hosts (a pane it has, with the session's process under it). A run that reaches a server holding none of the sessions refuses (exit 6) before anything is sent; with `TMUX` unset tmux used the default server, and the message says so.

Source: memory `feedback_release_and_develop_ci` § coordinated_upgrade_restart. The rest of this step is what that run does to this box, and the manual form for a box with no live sessions.

**CLOUD-MODE BOX GATE (nexus-1emxn (c)):** on a cloud-mode box, run the post-tag floor verify FIRST (the bare form):

```bash
uv run python scripts/check_engine_release_floor.py
```

Exit codes, precisely:
- **0** — cloud current; go ahead with the run above (or the reinstall below, with no other session live).
- **1** — cloud still BEHIND the new floor: new spawns after this reinstall would REFUSE the managed service (the GH #1402 class, on your own box). Wait for the deploy to land, re-verify, then reinstall.
- **2** — cannot verify (network/API): fix connectivity and re-run; not evidence either way.

Local-mode boxes skip this gate — their engine converges from `PINNED_SERVICE_TAG` at reinstall.

Run this verify from a worktree at the client tag, not a develop checkout: the source-ancestry arm compares `service/src/main` with the pinned engine tag, and develop has engine source past it.

The manual form, for a box with no other live session (the coordinated run does exactly this install):

```bash
scripts/reinstall-tool.sh    # preserves [local] and other extras; the PDF stack (mineru, torch) is the on-demand [pdf] extra: NX_REINSTALL_EXTRAS=pdf scripts/reinstall-tool.sh keeps it
nx --version                 # must print X.Y.Z
```

`pyproject.toml` bumps the project version, but the local `nx` shim does not point at a wheel: it resolves `<tools>/current` at spawn time and execs the generation that pointer names, so until this step flips `current` every new spawn still lands in the old generation (and existing holders keep running from theirs afterwards). Caught on v4.9.11: `nx --version` reported 4.9.10 even after PyPI showed 4.9.11.

### 12a. Memory curation report (RDR-238; report only, never blocks)

Once Step 12's restart has every session on the new version, run the curation report in one session, with the reinstalled `nx`. With no other session live, run it as soon as `nx --version` prints X.Y.Z. If Sam defers the restart, skip the step and say so in the ship record: a long run would hold a session at `shell` through the restart round.

Start the command with the Bash tool's `run_in_background`, with the redirect around the whole group so the `|| echo` line lands in the file too, and read the file after the completion notice. Do not run it in the foreground: a foreground Bash call is cut at 10 minutes (2 by default) and the run takes about 5, so the tool would end it or hold the session.

```bash
{ nx memory curate --files --t2 --agents --cold || echo "curation step skipped (exit $?); the release goes on"; } > /tmp/curation-report.txt 2>&1
```

It prints the report and stores it in T2 as `<repo>/curation-report-<date>-files-t2-agents-cold` (90-day TTL; the `-cold` title keeps a later default run from replacing it): memory files that are unindexed, oversized or dangling, T2 rows and reviewer memory to look at, and (`--cold`) memory files, T2 namespaces, MCP tools, CLI verbs and nested CLAUDE.md files with no write and no use in 30 days. With `--files` and `--cold` together it reads every transcript of the window four times (`--files` once for read counts, `--cold` three times), so it takes a while: 305 s on the laptop on 2026-11-09, over a 30-day window. If the notice has not come after 30 minutes, stop it (kill the one pid you started and checked with `ps`, never by pattern), say so in the ship record and finish the release.

This step never blocks the release. The command exits 0 whatever it finds, and a section that cannot run prints a "not available" line (`--cold` prints one per kind) while the others still run. A last line "report not stored" means the T2 write failed: there is nothing to link, so say that in the ship record. A non-zero exit or "No such command" (in the plugin-only lane the local `nx` can predate the verb) is reported in the ship record, and the release is still done. The report changes nothing: retiring what it lists is a person's decision and rides its own change, so link the report from the ship record and leave the list to Sam.

## Plugin-only fast lane

A patch release that ships plugin-surface content (`conexus/`, `sn/`, `tool-spill/`, `prose-edit/`, the three Codex packages, and both marketplaces) while `develop` carries `src/` work that must not ship yet. Same tag form, same `release.yml` publish, same version surfaces; cut off the last client tag with the plugin commits cherry-picked, gated by `scripts/check_plugin_only_eligibility.py` and `tests/e2e/release-battery.sh --plugin-only vX.Y.Z`. The procedure and its decisions of record are in [`docs/agents/plugin-only-fast-lane.md`](../../../docs/agents/plugin-only-fast-lane.md); it points back at Steps 4, 7, 8, 9, 10, 11, 11b, 11c, 12 and 12a of this file, which run as written.


## Common Mistakes

- **Holding a release on the curation report (Step 12a).** The report never blocks: a red section, a non-zero exit or a missing verb goes in the ship record and the release is done. Acting on what it lists is Sam's decision, not a release step.
- **Freehanding a version surface or a tag from memory of AGENTS.md instead of invoking this skill.** It skips the pre-push and post-publish verification that catches a failed publish (v4.32.13: the tag's workflow failed, PyPI was skipped, and the release was declared done anyway). Invoke `release` (or `engine-release`) before touching either.
- **Bumping only `pyproject.toml` and missing the four plugin manifests.** CI parity check catches this late. Run the Step 8 pre-push check.
- **Running a gate before the release commit exists, or on a tree that has moved since** ("Order: one gated sha"). The battery, 6e and 6f judge `RELEASE_SHA`; a commit after them voids what "What a change voids" marks.
- **Starting a gate run while a fix for one of its reds is in review** ("Iterate, then gate"). Iterate on the failing leg or start alone, then run each voided gate once on the final sha.
- **Merging a release PR whose integration shards did not all run.** On a pull request into main, CI runs every integration file in three shards (nexus-jh1f2 cut 4); `pytest-gate` needs all three green. A release PR CI where `pytest (integration, affected, shard k/3)` is missing or skipped is not evidence: re-run it.
- **Running the full unit suite CONCURRENTLY with the E2E gates** (neither the full release path nor the plugin-only lane runs one by hand any more: nexus-jh1f2 cut 5, and Sam's 2026-11-18 ruling for the lane; the lane's battery runs beside the PR's CI, which runs on the CI runners, not on the box the battery runs on). (2026-08-17, 7.9.0 battery.) The E2E gates parallelize safely among THEMSELVES, but their teardown phases (`nx daemon service stop --with-pg`, gate cleanup, the engine-substrate orphan sweep) share a machine-wide blast radius with the unit suite's self-provisioned engine substrates — the suite ran clean to ~75% then block-failed the moment a sandbox teardown fired. Sequence: E2E gates in parallel, the unit suite SERIAL (before or after). A block-shaped mass failure under concurrency is contention-shaped, but the quiet re-run of the failed set is mandatory evidence either way.
- **Using `gh release create` after `git push origin vX.Y.Z`.** Duplicate release. The Release workflow already creates one.
- **Forgetting `uv sync`.** `uv.lock` not updated; CI fails or local install resolves differently.
- **Forgetting the coordinated install after tag-push (Step 12).** Local `nx` stays on the old version; the post-merge "verify locally" step lies. The opposite slip is also a mistake: running `scripts/reinstall-tool.sh` or `nx upgrade` in one session while others are live.
- **Pushing the tag before the version-bump commit.** Tag points at the wrong commit; the Release workflow's version-match step fails (`tag != pyproject.toml version`).
- **Running `uv publish` or `twine upload` manually.** The Release workflow handles PyPI via OIDC; manual publish either duplicates or fights the workflow.
- **Declaring "release done" after `git push origin vX.Y.Z`.** Step 11 (PyPI + GitHub release verification) is what closes the loop. The tag-push only TRIGGERS the workflow; if one of its gates refuses (check-run evidence, engine floor, relay attestation), publish is skipped.
- **Closing follow-on beads as "done" before Step 11 confirms PyPI publication.** Bead-close before publish-verified == the publish-was-skipped class of failure goes undetected.

## See also

- `.claude/rules/releases-and-engine.md` § Cutting a release (a pointer to this file; this file is canonical for the procedure)
- `docs/agents/release-gates-history.md` (history, incident narrative and measurements moved out of this file) and `docs/agents/plugin-only-fast-lane.md`
- `docs/contributing.md#release-process` (long form: the Break-glass subsection for retry / yank / revert / tag-retraction procedures, and the Schema/data-migration releases subsection Step 6d above draws its rationale from)
- `feedback_release_and_develop_ci` (memory entry, merged 2026-10-29: the release and CI mechanics, engine-cut, develop-CI and restart rules cited above, plus the parts that stay Sam's)
- `.claude/rules/ci-and-runners.md` § GitHub Actions traps and `docs/agents/worktrees.md` rules 7 and 8 (develop CI reads and push batching)
