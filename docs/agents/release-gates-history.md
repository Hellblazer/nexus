# Release gates: history, incident narrative and measurements

This file holds the text that used to sit inside `.claude/skills/release/SKILL.md`: why a gate exists, the incident that produced it, and the measurements behind a threshold. The rules themselves stay in the skill; where this file and the skill differ, the skill wins. Text below is moved verbatim from the skill as it stood at 8.7.x (with the old step numbers), except where a heading says otherwise. Sections are in the order of the old skill.


## Authority paragraph (old header)

**This file is the authority for cutting a release.** `.claude/rules/releases-and-engine.md` § Cutting a
release is a pointer to it (AGENTS.md points at that rules file), not a parallel copy — the authority was inverted
deliberately (2026-09-20) because the two had drifted and a reader had no way
to tell which was current: AGENTS.md carried a retirement the skill contradicted
57 lines later, a `git add` block here absorbed its own commit, and a rule
stated in both had widened in one. Two copies of a procedure decay until the
stale one wins an argument. `docs/contributing.md#release-process` remains the
long form for rollback and one-time setup. (Historical note, T2 [22511] gap 11:
this line once cited a "CLAUDE.md § Release Process" heading that exists in
neither file.)

## Step 0: why the BLOCKING command, and the engine drift

**This is a BLOCKING command, not a prose eyeball-check** (nexus-i5c2u — the prior prose-only version of this step was routinely skipped, letting the cloud engine sit at v0.1.17 for 9+ days across releases while the floor moved to v0.1.34; the pin then independently drifted the identical way in 2026-07-12, sitting at v0.1.36 two tags behind a verified, cloud-deployed fix — which is why the pin is no longer a second hand-typed constant at all):

This gate exists because the engine silently drifted 22 `service/` commits / 4 days behind the cloud (2026-06-26); the PyPI checklist had no step that would have caught it.

<!-- RETIRED 2026-08-24 (nexus-2zmfw). The remediation-commit gate and its committed bead snapshot are gone. It gated nothing — 0 of 428 non-closed beads named a required commit — while asserting a repo-wide invariant from ONE developer's local clone, dumped and committed by hand. It could report confident green over a view that never matched reality, and its staleness check keyed on max(updated_at) across every bead (closed included), so it failed a release on wall-clock rather than on content. It blocked v7.16.2 for exactly that reason. The real requirement it stood for — sequence a remediation behind a commit — is a bead-authoring convention, not a release gate. -->

## 0c: why the preflight runs cheap checks first (retired 2026-12-15)

WHY (the 7.15.0 cut, 2026-08-22). The battery was ordered expensive-first and
abort-on-first-red, so each blocker cost a full replay and hid every other one.
`REQUIRED_CHECK_CONTEXTS` drift against main's live branch protection was a
sub-second assertion found 13.5 minutes into `local-service-gate.sh`. Sequential
abort-on-red turns N cheap blockers into N hours.

## 0c: the peer-holdout incident (7.86.2, 2026-10-25)

**At the cut announcement, list every finished item a peer is holding back from
this release, and ask Sam in one line whether each ships now (pulled in before
the cut) or waits.** Never accept a hold silently: what ships is Sam's call, and
a peer's caution about merge conflicts is a reason to sequence the work, not to
drop it from the release. On the 7.86.2 cut (2026-10-25) a peer held the
finished tool-spill plugin out of the window because it touched
`marketplace.json` and the cut tooling; the hold was accepted and Sam heard only
after the tag, so the plugin landed on develop pointing at v7.86.2, a tag that
does not contain it, and could not be installed (Sam: "wtf did the plugin just
sit there"). A plugin-only item that waits can still ship after the client tag
through the Plugin-only fast lane below: offer that. The retired
`plugin-vX.Y.Z-n` tags are not an option; do not revive them. Source: memory
`feedback_release_and_develop_ci` § peer_holdouts_from_a_release_go_to_sam.

## Step 1: the integration and unit-suite move (nexus-jh1f2 cuts 4 and 5)

**No hand unit suite, and no integration pytest family here** (nexus-jh1f2 cuts
4 and 5, Sam 2026-11-10). PR CI runs both on the release tree: the 12 unit shards
(3.12 and 3.13), and, on a pull request into main, EVERY integration file
(`pytest (integration, affected, shard k/3)`, about 1180 tests), with the same
non-vacuity check as on develop. A hand unit suite on the same tree is the
"never test the same tree twice" duplicate (nexus-fp7ez; its one catch in the
audit window, aba1742e8, is a unit test the PR shards run), and it held a lab-l
grant the release's shards needed. The lsg pytest family ran those integration
tests serially for about 26 minutes and was the battery's long pole; the nightly
local-service gate still runs the whole family with lsg's floor, skip budget and
carve-out counts. What the move gives up, as the audit's table said when Sam
approved it: a run on the laptop's platform (PR CI is Linux) with the operator's
substrates, and the `NX_GATE_SERVICE_EXPECTED` pin that turns
`test_mcp_server_round_trip`'s no-service skip into a failure. On a release PR
whose `service/` is byte-identical to the pinned engine tag, service-ci skips the
Java suite (cut 6), but only when it finds a green `Java tests + jOOQ codegen drift
guard` run on a commit with that tree. A change to `service-ci.yml` on the release
branch turned that skip off, and the suite then ran for over an hour on #1719 and
#1722. Since nexus-m6m69 (Sam, 2026-12-20) a pull request into main also skips when
develop's newest Java verdict on the same `service/`, `service-ci.yml` and
maven-cache action is green; #1722 had such a run. Otherwise the suite runs.

## Step 1: the mvv leg's history

**Battery rounds** (Sam, 2026-09-06, after a day of one stale pin per hour-long
gate; source: T2 `nexus/qo7ie.36-census-feedback_test_runs_before_push`). Run the
whole battery to completion and collect every red, fix once, then rerun only the
reds. Each leg is its own background job, so a red at minute 25 is triaged while
the rest run.

**`fresh-install-mvv.sh` — the virgin-journey gate (nexus-nolqs, 2026-07-21).**
Every other E2E gate starts from a POPULATED install and tests the upgrade
axis; the unit suite THEN pinned the SQLite opt-out backend — since retired at
RDR-158, and today the suite pins the engine substrate instead — which is how
the f1itv/e9ru2/kmo9h/r5f3c/9xfx5 fresh-box defect class shipped through the
full release process unseen. The virgin journey is still covered by no unit
test, which is why this gate exists. It builds the wheel under test, then on a
scrubbed-env virgin HOME: local init (engine sha256+sig-verified, portable PG,
bge-768), ladder converged at init, store put + index md with ENGINE-CATALOG

the added chunk's extraction method must be `mineru`. Until 8.5.5 this check ran

## Step 1: leg 9/10 and the virgin-journey notes

**Leg 9/10 (nexus-utpuw.19) — a generation install on that same virgin HOME.**
Worth naming separately because it is load-bearing twice over: it is the only
fresh-journey coverage of the `<tools>/gen-<stamp>` + shim path, and the only
proof the built WHEEL actually ships `nexus/_install/*.sh`. Every other test of
`packaged_install_dir()` runs against an editable checkout, where that path
exists because the repo does — so those tests would pass against a wheel that
ships none of it.

This step's plain invocation is the LOCAL WHEEL layer only (dependencies
resolve from this checkout's `uv.lock`/wheel metadata). It cannot reproduce a
defect living in dependency RESOLUTION at a fresh `uv tool install` — that
was nexus-l2ku5 (`mcp>=1.0` unbounded resolved `mcp` 2.0.0 straight off PyPI,
killing both MCP servers for 4 days while every gate ran pinned to the dev
venv). `tests/e2e/fresh-install-mvv.sh --published [X.Y.Z]` (nexus-796zn)
installs the real PyPI artifact via `uv tool install conexus[==X.Y.Z]` in the
identical scrubbed sandbox and belongs to the POST-publish shakedown, not
this pre-tag battery (nothing is on PyPI yet at this point in the checklist)
— see T2 `nexus/shakedown-playbook` §2 S1.

## Step 1: the local-mode functional gate, long form

**Local-mode functional gate — two separate proofs, self-provisioning**
(2026-07-06 v6.3.6 lesson; nexus-edwlp 2026-07-07; re-scoped honestly by
nexus-x81ks, 2026-08-02): `tests/e2e/local-service-gate.sh` self-provisions a
throwaway PG + service (scratch NEXUS_CONFIG_DIR, isolated from
~/.config/nexus and prod) and auto-rebuilds a stale dev jar, but the pytest
family it runs does **not** exercise that throwaway service — autouse conftest
fixtures (`_isolate_service_endpoint_env`, `_isolate_config_dir`,
`_pin_t2_substrate`) strip `NX_SERVICE_*` from every test body and route tests
at self-provisioned substrates the suite manages itself; `NX_SERVICE_HOST`/
`PORT` is harmless legacy env, not a pin. The two proofs are kept separate:
- The pytest FLOOR/BUDGET family is the functional surface of local mode,
  proven against those self-provisioned substrates. Since nexus-jh1f2 cut 4 the
  release battery no longer runs it (`NX_GATE_SMOKE_ONLY=1`): the nightly gate
  runs it with this guard, and a release PR runs the same files in PR CI. Historically it only ran
  when a dev-box service HAPPENED to be alive against a lived-in install — an
  ambient, irreproducible gate that silently degraded to 74/516 tests the day
  the ambient service died. A vacuity guard now asserts pinned passed/skipped
  FLOOR/BUDGET at the end of the run.
- The **direct smoke leg** (script-driven, outside pytest, immune to the
  autouse isolation) is what proves the shipped-shape throwaway service
  itself boots and serves: health, version identity, catalog round-trip, the
  RUNFENCE index-run fence, one vector round trip — exact-count non-vacuity
  (`SMOKE_EXPECTED`), fail-loud on any mismatch or unreachable service.

The gate runs the local service **keyless** since nexus-w6h2m (2026-07-28): no
`NX_VOYAGE_API_KEY` reaches it, so it embeds every collection with bge-768 and
`keyed_voyage` tests are deselected — the gate needs no `VOYAGE_API_KEY` for its
own corpus. This is a posture choice, not the engine's ceiling: a keyed local
service embeds with Voyage instead (nexus-umm29 carve-out), but nothing in this
gate, or anywhere else in the release battery, boots the local service keyed —
that combination is untested by any gate. Two markers carve tests out, each
with an exact-count guard: `lived_in` (excludes tests that dispatch real
`claude -p` or need seeded lived-in corpora) and `keyed_voyage`. A guard trip or
any new hard failure is real signal — compensate with live validation of the
release's changed paths (the v6.3.5/v6.3.6 pattern: exercise the advertised
claims against the real deployment).

## Step 3: how the engine pin was edited before it was derived

Before this derivation the tuple was hand-edited per release and missed on 7.23.0: the unit leg of the battery red'd on it after the paired engine gate was already green.

## Step 4: the 2026-10-01 triple-bullet incident

On 2026-10-01 three landings resolved this way left develop with one nexus-z0o2p.24 bullet three times in two variants; on 2026-10-30 a scripted keep-both resolver across four rebases left six superseded bullets on develop's Unreleased section, once three generations of one bullet.

## Step 4b: why the move is in the release commit (7.74.2)

Do it here, not after the tag. `scripts/check_wire_contract_pairing.py` calls
an Unshipped entry STALE as soon as a `v*` tag containing its commit exists,
and the ledger lint (`test_live_repo_ledger_is_clean`) is in `-m lint`. An
entry left in Unshipped therefore turns `develop` red the moment the tag is
pushed. That happened at 7.74.2, where four entries reddened develop's lint
until a follow-up commit (a5d59f08b). Moving them in the release commit means
the tagged tree and the back-merge are both clean. Doing it before the tag is
safe: "declared" accepts either section, so the commits are still declared.

## Step 9: the paired-release deploy-order measurement

**PAIRED-RELEASE DEPLOY ORDER (nexus-1emxn — measured twice 2026-08-29: the
"deploy fires at tag push" relay is human-mediated, PyPI publishes in ~90 s,
and the v7.23.0 refusal window sat open 48+ minutes on the releaser's own
box).** Before pushing the client tag of a PAIRED release, settle which
branch applies:

## Step 10: the 2026-07-06 CI-cost pass

One job must complete: `Build and publish to PyPI`. (2026-07-06 CI-cost
pass, PR #1375: the tag-time pytest matrix was removed — the tag points at a
main merge commit whose identical tree just passed the release PR's required
checks, so the re-run was the same tree's fourth test pass and made publish
hostage to the nexus-9eaz GHA-flake family. The publish job still verifies
tag == pyproject version before building.)

## Step 11b: the 7.87.0 CHANGELOG-section incident

**Check the CHANGELOG section before the push** (7.87.0, 2026-10-26: git
auto-merged `CHANGELOG.md` with no conflict, but the release commit had inserted
`## [X.Y.Z]` right under `## [Unreleased]`, so every entry develop added after
the cut landed under the release heading; the release section then claimed code
the tag does not carry; fixed in ed04993f2 after a peer caught it). Diff develop's
`## [X.Y.Z]` section against the tag's:

## Step 11b: why back-merging is mandatory (2026-07-23)

Why mandatory (2026-07-23 incident): from 6.12.0 through 6.17.0 no release
was ever merged back, so develop's seven manifests froze at 6.11.0 — all
stale TOGETHER, so the parity tests stayed green on a coherent lie (a
consistency gate cannot detect consistent staleness). Every dev-tree
install self-identified as 6.11.0: doctor nagged, the downgrade guard
misfired on reinstalls, and the RDR-143 lockstep hook was primed to
silently replace a deliberate dogfood install with PyPI. Each release also
re-paid Step 7's conflict tax, whose forgotten-step failure mode is a
release PR with NO CI checks at all. Running this step immediately after
tag-push is the moment the merge is conflict-free by construction; skipping
it re-opens the divergence that Step 7 then has to re-resolve under
pressure. Do it every release, zero-change releases included.

## Step 7b: the 7.75.0 PR opened before its engine tag existed

PR CI, the hellmini suite and the battery all boot the engine substrate,
which downloads the PINNED tag's PG bundle. Before the tag is published,
every substrate-backed test fails at setup. On 2026-10-08, 7.75.0's PR CI
(12 shards) and a hellmini full suite (25,636 setup errors) both ran while
engine-service-v0.1.154 was still building. The suite's session-start
preflight now refuses such a run in seconds, but a refused CI run is still a
wasted round: check first. Opening a PR, or pushing to a branch that has one, IS
a long run for this reason: PR #1597 (7.75.0) was opened before its pinned
engine-service-v0.1.154 existed and all 12 test shards failed on the PG-bundle
download.

## Step 6e: two rules retired from the live text (2026-12-14)

The PCI engine-version rule. The old Step 6e header read "engine 0.1.187 or later" and the text said the PCI keep check passes on engine 0.1.187 or later and fails on 0.1.186 (aspects-005-2), so a candidate had to pin 0.1.187 or later before the 7.76.0 start could pass, and that failure "cannot be waived". Retired: `REQUIRED_ENGINE_VERSION` is far above 0.1.187 (0.1.209 at this writing) and the driver itself judges the PCI check on every run, so the rule can no longer be the reason a gate fails. Nothing was loosened: a PCI failure is a FAILED like any other.

The stamp-wait exemption. T2 `nexus/sam-ruling-870-step6e-2026-12-07` item 1 (Sam, 2026-12-07) let a 6e leg that failed only on the search or doctor ceilings, while the rdr229 stamp was still running and with no failed move, count as passed. The driver never implemented it, so the gate printed FAILED and the clearance was a note on the cut bead. On 2026-12-14 Sam ruled it applied to 8.7.0 only (T2 `nexus/sam-ruling-870-stamp-wait-exemption-scope-2026-12-14`: "only."). From 8.8.0 on, any FAILED blocks the tag. The old text is in the verbatim block below.

## Step 6e as it stood before the 2026-12-14 restructure, with its ceiling history and measurements

The skill's Step 6e now states the five starts, the 1200 s ceilings and the PCI judgment. The block below is the previous text, kept for the measurements and the incident record. It names ceilings (120 s, 420 s, 600 s), margins and a 0.1.187 branch that no longer apply.

### 6e. Upgrade rehearsal from the user's seat (BLOCKING on a candidate that pins engine 0.1.187 or later, nexus-f3yqd.5)

Why (Sam, 2026-11-10): two upgrades to 8.0.0 each rewrote the local store for about
20 minutes at the first engine boot, with nothing on screen, and no gate looked at
what a user sees. This one takes a real install of the previous release with a
sizeable local store, upgrades it the way a user does, and times what the user
waits through.

Engine pin: the step is blocking only on a candidate whose wheel pins engine 0.1.187
or later. On an older pin the PCI keep check of the 7.76.0 start FAILS by design
(aspects-005-2) and that failure cannot be waived, so raise the pin first (Step 0).
`--engine-jar PATH` is how to prove a fixed engine before its tag; that run is not the
release gate.

Run it after Step 3's version bump, in the release worktree, on chas. It outruns a
10-minute foreground call, so start it as a background command with its output in a
file, and read the file when the notice comes (never poll):

```bash
lab-remote -c lab-m -- tests/e2e/upgrade-rehearsal.sh > /tmp/upgrade-rehearsal-X.Y.Z.out 2>&1   # run_in_background
```

It starts from two or three previous releases, each in its own work dir with its own
step table and its own `UPGRADE REHEARSAL START (from X)` line: the newest published
version below the candidate (8.0.0 for an 8.1.0 cut), the last published 7.x (7.99.0),
and 7.76.0, the last release before per-collection indexes (PCI), whose upgrade boot
builds every `pci_` index. The first two are one start when they are the same release
(an 8.0.0 cut starts from 7.99.0 once), and 7.76.0 is left out when the candidate is
not newer than it. A candidate above 8.2.0 also starts from 8.2.0, the last release whose
PostgreSQL bundle has no pg_background (nexus-f3yqd.2.23), twice: plainly, and as
`8.2.0+engine-first`, where `install-binary <pin> --no-pg-bundle` puts the candidate's engine
on the box first so only the bundle leg of `nx upgrade` can fix it. Each must end with
`pg_background.control` in `~/.config/nexus/pg-bundle`, `pg_background` in `pg_extension`,
no blocked data move and no `PostgreSQL bundle` row in `nx doctor`; a start whose bundle
already had it is a finding, not a pass. For each start it:

1. installs that release and builds its local store with the f3yqd.1 seeder
   (`scripts/upgrade_boot_writes.py --prepare-only`: 86,000 knowledge rows, about
   2.4 GB; the 7.76.0 start seeds five large collections instead, about 140,000
   rows), then starts its engine;
2. upgrades the package to the candidate wheel built from the worktree
   (`NEXUS_TARGET_RELEASE=X.Y.Z` uses the published version instead: that is a
   post-publish rerun, never the pre-tag gate), and checks that
   `nx --version` names the candidate;
3. runs `nx upgrade`, `nx doctor` and `nx search` for the seeder's sentinel note, and
   checks that `nx doctor` reports the install converged on the engine the candidate
   wheel pins (`REQUIRED_ENGINE_VERSION`); the start's line ends with that engine.

Each of those steps runs under a pty and FAILS when it prints nothing for 10 s, runs
past its ceiling, or exits non-zero. Seven limits are Sam's decision of record
(Sam 2026-11-10, halcyon): the 10 s silence limit, the three `nx upgrade` ceilings
below, `nx doctor`, `nx search` and the package upgrade. The 1800 s hang guard, the
900 s PCI end wait, the 50,000-row floor and the ten probe errors named below are the
gate's own, not his. The ceilings are per start, measured on 2026-11-10 on chas lab-m:

- `nx upgrade` from the newest release below the candidate: 600 s (Sam 2026-12-07 for engine 0.1.208's
  boot-floor wait: 362 s from 8.6.0; before that 120 s, 12.7 s from 8.0.0,
  a real engine change, 0.1.184 to 0.1.186).
- `nx upgrade` from the last 7.x: 600 s (441 s from 7.99.0 on 2026-12-07; before that 120 s, 12.6 to 14.2 s from 7.99.0).
- `nx upgrade` from 7.76.0: 600 s (448 s on 2026-12-07, Sam's 8.7.0 ruling; before that 420 s, calibrated on chas lab-m). Measured 209 to 211 s on chas lab-m with the
  rung-scan fix (nexus-mjmjl, conexus 8.1.1: 211 s on the pre-fix commit, 209.1 s on develop
  after 8.1.1) for 140,000 rows in five collections (2.6 GB); 460 to 662 s before that
  fix. The ceiling is twice the measurement, because the same upgrade varied about 1.45
  times between hosts, and no more, so the pre-fix 460 to 662 s still fails. Like the
  others it bounds this fixture, not a larger store. A start whose ceiling is ever unset
  again (a `None` entry) cannot pass: its `nx upgrade` runs under a 1800 s hang guard
  (not a ceiling: it kills a hung step and never makes a pass), the start is reported
  PENDING and the gate line says NOT RUN (exit 2). A release does not go past 6e on
  that; Sam decides.
- The pre-PCI rung of that start, report only (nexus-518aj): the 7.76.0 start also reads one step of its
  `nx upgrade`, "Run the upgrade ladder's data steps", from the step durations `nx upgrade` prints in its own
  summary, and records it in the table and in `verdict.json` (`pre_pci_rung`: `within`, `over` or `unreadable`)
  against the line of 420 s that Sam set on 2026-12-10. It adds no finding and fails no start; the 600 s whole-upgrade ceiling
  above stays the only gate on `nx upgrade`'s time. Why it exists: 600 s sits above the 460 to 662 s the whole
  upgrade took before the nexus-mjmjl fix, so that regression would no longer fail 6e. The 420 s is
  twice the 209 to 211 s whole-upgrade measurement, which is a whole-upgrade figure. Measured on the same fixture (140,042 rows) on chas lab-m on 2026-12-10, one run each:
  the rung took 103 s inside a 128 s `nx upgrade` with the fix (conexus 8.7.1, engine 0.1.209) and 513 s inside
  a 528 s `nx upgrade` before it (conexus 8.1.0, engine 0.1.186). The engine data-move wait runs inside the
  ladder step, and the reading now takes it out (the step less the `data-move wait total` `nx upgrade` prints;
  a wait longer than the step by more than its printed rounding, or one that opened and printed no total, reads `unreadable`). Before that the wait showed up on the rung: engine 0.1.208's
  accepted 448 s upgrade put its rung near 428 s, by estimate, and the 7.76.0 start read 826 s on 2026-12-16. The rung stays
  report only: Sam's line is revisited after two releases of readings before any move out of report mode. Read the
  line `pre-PCI rung (report only): N s ...` and judge it yourself. Owner: halcyon (release conductor).
- `nx doctor` 60 s (7.5 s), `nx search` 30 s (2.8 s), package upgrade 120 s (0.4 s).

The margins are not uniform. Doctor, search and the two newer-start `nx upgrade`
ceilings sit at about 8 to 11 times the slowest measured (120 s against 12.7 s and
12.6 to 14.2 s); only the package ceiling, 300 times its 0.4 s, is a pure floor against
a hang, not a margin. The silence limit leaves a margin of about 2: the longest silent
gap measured on the current build is 4.0 to 5.1 s (doctor showed 5.7 s on an older
build). All of them bound this fixture's size and say nothing about a store many times
larger, where a silent stretch grows with the data.

A run also fails when it checked nothing: PG's own row count (read through the
install's psql) under 50,000 before or after `nx upgrade`, or fewer rows after than
before; a step not run; a cross in doctor; the sentinel not found; a `DEFERRED` rung;
or a PCI watcher whose PG probe failed more than ten times.

Around `nx upgrade` the driver reads the install's own PG (`pg_current_wal_lsn`,
`pg_stat_wal`, `pg_stat_io`) and records the WAL bytes, seconds and MB/s per start,
the second reading taken when `nx upgrade` returns (MB = 2**20 bytes), in each table
and `verdict.json`. The bytes an upgrade writes scale with the store, so at the
measured MB/s a store of S GB spends about S*1024*r/MBps seconds on that work, r being
the run's WAL bytes over store bytes (also recorded); the 2.4 GB fixture bounds only
itself.

The 7.76.0 start adds the PCI keep check, made DURING `nx upgrade` (which waits
for every `pci_` build before it returns, so a restart after it proves nothing).
A watcher polls from before the upgrade; on the first `pci_` build in flight while
`nx upgrade` still runs, a second thread restarts the engine as a user in a second
shell does (`nx daemon service stop`, then `start`, PG left running) and records the
(index, pid, progress), the restart's outputs and exit codes, and what `nx upgrade`
did afterwards (judged by its own step rules). Never seeing a build in flight during
`nx upgrade` is a failure, not a pass. After the search step the driver waits (up to
900 s) for every `pci_` index to be valid and judges by backend pid, from the moment
the restart finished: the in-flight build counts as kept only if the same pid is seen
building after the restart AND the engine log carries a `pci_anchor_adopted` line with
that index AND the index ends valid (a build also leaves the progress view when the
next boot terminates it, so pid continuity alone proves nothing); each index is built
by exactly one pid, every index ends valid, and the engine log carries no
`pci_index_dropped` (failed_build), `pci_index_build_not_done` (CONNECTION_LOST) or
`pci_ddl_failed` (57P01) after the restart. A rebuild under a new pid is the failure
it catches. To run it against an engine newer than the wheel's pin, add
`--engine-jar PATH` (or set `NEXUS_SERVICE_JAR`); that run is not the release gate.

The last line is the gate's own, `UPGRADE REHEARSAL GATE: <word> ...`, and the only
one the wrapper reads (per-start lines say `UPGRADE REHEARSAL START`). The exit code
says the same:

- exit 0, `PASSED`: every start passed and no non-default setting was used.
- exit 1, `FAILED`: a breach, a failed step, a non-vacuity finding, a postmaster
  that survived the run, or a wheel build that failed. A run that ends with no gate
  line is FAILED too.
- exit 2, `NOT RUN`: the harness could not start (no usable Python, an unreadable PyPI
  listing, or the candidate wheel's version already published on PyPI because the bump
  was skipped) or a start's ceiling is PENDING; each prints its own `GATE: NOT RUN`
  line. Or `NOT THE RELEASE GATE`: every start passed but some option was set to
  other than its default (any of them, for example `--standin`, a single
  `--from-version`, `--engine-jar` or `NEXUS_SERVICE_JAR`, any `--*-ceiling`); `--work`,
  the target, `--json-out` and `--keep-work` do not count.

Only exit 0 clears 6e. A FAILED is a release blocker, never waived here: a silent or
slow step is what the user sees. NOT RUN and NOT THE RELEASE GATE are not passes
either, and a release does not proceed on them. A failure prints
`FAILURE EVIDENCE PRESERVED: <dir>` on stderr: the step logs, verdicts and the engine and
PG logs stay in that directory on chas under the host's temp directory, and the
multi-GB work tree is removed. Copy those logs into the cut bead promptly, and paste each
start's step table there too.

A run that ends with no gate line and no verdict (`lab-remote` exit 98 because another
run holds this worktree's copy, `lab-run` exit 137 over the class's memory cap, a dropped
ssh) is an infrastructure outcome, not a judgement of the candidate: rerun it (`--wait`
on 98), never run the script unwrapped on the host. A driver that dies without a gate
line (a crash, a bad flag) makes the wrapper print its own `GATE: FAILED` and exit 1.

A setup failure is not a judged breach. When a start's install, prepare, engine start
or version check fails (the network, PyPI, a stuck download), the start reports a
`setup step ... failed` finding and every later step carries that reason; the gate
line is FAILED (exit 1) but nothing about the candidate was judged. Rerun the gate;
the same setup failure twice is a blocker to run down before the cut. A judged breach
is a `package-upgrade`, `upgrade`, `doctor` or `search` step that says silent, ceiling
or failed, or a non-vacuity or PCI finding: that is the candidate, and rerunning
without a fix proves nothing.

Wall time, from the measured parts: about 50 to 75 minutes. Preparing the store takes
about 13 minutes for each 86,000-row start and about 20 minutes for the five-collection
7.76.0 start; `nx upgrade` takes 12 to 14 s from the other starts and 209 to 211 s from
7.76.0; the PCI end wait adds up to 900 s; installs and the wheel build come on top.

Seed cache (preparation only; no criterion, ceiling, limit, judgment or exit code
changes). The cache touches the preparation in item 1 above and nothing else, and the
wall-time sentence above describes a cache miss (a hit replaces the preparation with a copy,
a PG start and stop, and a catalog rewrite). Once a start's store is prepared, the driver
saves it on the run host under `~/.cache/lab-remote/upgrade-rehearsal-seeds/`
(`$NEXUS_UPGRADE_REHEARSAL_SEED_CACHE` moves the root; it is never the work dir or the repo),
keyed on the previous release, the engine tag that release pins, the platform, the Python, the
prepare command and its collection arguments, and `SEED_FORMAT` (it was the sha256
of the seeder scripts until the 8.10.2 6e seeded every start, 1680 s from 8.10.1 and 1656 s
from 7.99.0, because the cache was per host and any seeder edit missed it in silence). The
entry records the seeder files' hashes, and a hit whose files differ names it on the prepare
row ("seeder changed since bake <date>; bump SEED_FORMAT and rebake if its output changed").
A shared baked store on chas, `scripts/upgrade_rehearsal_seed_store.py`, holds one entry per
platform and start; the parallel script fetches each start's entry into the cache of the
start's planned host and of the other Linux hosts in `--hosts` (lab-remote moves a plain
`--host` run only within an OS family), and into hellmini only for a start planned there,
before it dispatches (the launcher relays, since hellmini cannot ssh to chas), and `bake`
makes them.
The 7.76.0 start's `install-prev` ran past its 900 s ceiling twice on chas (2026-12-16, torch
at 260 of 847 MB; a bake of the same version earlier that night got through), so a slow PyPI
download failed the start as non-vacuity. A bake now also keeps the uv wheel cache of its cold
install as a second store entry, `<version>-install-<hash>`, with a digest of its files. A run
seeds the throwaway HOME's own uv cache from it (hardlinks and copies; the entry is never
written) and runs the same `uv tool install`, leaving `UV_CACHE_DIR` unset: a first version
pointed `UV_CACHE_DIR` at the entry, which left HOME's cache empty, so the judged
`package-upgrade` step (a 120 s ceiling) would have downloaded torch cold.

Measured on chas (lab-s, 2026-12-16, 7.76.0, uv 0.12.24, a scratch install root; PyPI was fast that
night, a cold install took 44 s): digest check of the 8,090 MB entry 8.7 s, seeding HOME's cache 1.4 s
(41,708 `archive-v0` files hardlinked, none of them refused; the other files of the tree are copies),
`install-prev` itself 0.9 s with 0.0 MB from PyPI. The whole step took 11.5 s: the 11.0 s of those three
and about 0.5 s for the entry lookup, two short uv calls and the manifest touch. The step's worst case is
2100 s (a cached attempt's 600 s ceiling, the retry's 600 s, the plain install's 900 s), plus the 10 s above. A `package-upgrade`-shaped `uv tool install --force` of 7.99.0 in that HOME took 1.5 s and
fetched 45.9 MB; the same command on an empty HOME cache fetched 793.6 MB (3.8 s that night). The slow
download that broke the 900 s ceiling did not recur, so the slow case itself is not measured.

Timings on record, each with its host. Seeding, a cache miss: 2721 s for 7.76.0 on hellmini,
and 6050 s for the three cache-miss starts of the 8.10.2 serial run there (2026-12-16), which
lab-run ended at its 7200 s cap; the 13 and 20 minute figures above are from the first measured
parts and the host they were taken on is not recorded. Whole runs, both 2026-12-14 on the 8.8.0
tree at lab-m (T2 `nexus/6e-parallel-first-runs-2026-12-14`): all five starts in one part on
qwent took 37 minutes with the seed cache restoring the stores, and the first two-host run
(chas: 7.76.0 and 8.2.0; qwent: the other three) took 49 minutes wall. The record does not say
whether each part of the two-host run started from a cache that held its starts, so 49 minutes
is that run's wall time and not a hit-run figure. A parallel run whose starts all come from the
shared store: 1513 s (25 minutes) on chas and qwent, 2026-12-16, with a candidate bumped to 8.10.3 for the measurement. Each restore took 5 to 10 s. The bound is `nx upgrade` itself: about 500 s from 7.99.0, 8.2.0 and 8.2.0+engine-first, and 7 s from 8.10.2. In a kept 7.99.0 run on qwent, 608 of its 728 s were the `rdr229-stamp-chunks` data move (861 batches, every chunk), which every start from before RDR-229 pays. The 7.76.0 start never reached its restore in that run or a rerun: its install of conexus 7.76.0 ran past the 900 s setup ceiling while downloading torch (260 of 847 MB), so the figure has no 7.76.0 upgrade in it.

A later run with the same key restores that store, its PG cleanly stopped, in place of running the
seeder, and goes on to start-old as before. One entry is kept per start and per prepare
family (real or `--standin`), and an entry unused for 30 days is removed by the next run, so
the host holds the starts of the releases cut in the last 30 days, about 2.4 to 2.6 GB each
(three starts a release). An entry is used only when its destination is empty, it matches its
manifest (every path, size and the sha256 of every file), its cluster reads as cleanly shut
down, and a row count taken with PG started alone meets the 50,000-row floor and equals the
manifest's. Any doubt (a corrupt, partial or mismatched entry, a failing read, a count that
differs) seeds in full, the table says why, and an entry found defective is deleted; a
restore that merely could not finish (a lock, a full disk, the 15-minute ceiling) leaves the
entry alone.

What a hit shows the judged steps, against a seed. The store is as old as its entry, and the
table says when it was saved. The PG port is a fresh free one, written to `pg_credentials` and
`postgresql.conf`, as a seed gets. The old run dir is rewritten to the new one in the small
text files and symlinks of the copy, and in every `repo_root`, `source_uri`, `file_path` and
`repo_path` text column of the `nexus` schema, by SQL with PG started alone, so `nx doctor`
sees no dead catalog owner; the restore is refused unless the rows naming the old dir match
the count recorded at save and none are left. Chunk titles, chunk metadata and the old
engine and PG logs still hold the seeding run's dir as text; nothing judged reads them (the
search step matches the sentinel note's text). The row counts before and after `nx upgrade`
are PG's own read of the store that step ran on, as for a seed. The prepare row of each table
is a setup row, not a step, and reads `store restored from cache <key> (saved <date>)` on a
hit and `seeded (cache miss, saved <key>)` on a miss; say which in the relay. The cache is on
by default, so a run that uses it is still the release gate (Sam, 2026-11-16, by dialog in
halcyon's session: "On by default, counts as the gate"). `--no-seed-cache` seeds every
start in full and, like any option set to other than its default, makes a pass NOT THE RELEASE
GATE; a custom `--prepare-cmd` bypasses the cache.

The plugin-only fast lane does not run it: the wheel and engine that lane ships are the
base tag's, apart from the version, so there is nothing new to rehearse.


## The 2026-12-15 deep cut: what left the checklist and why

Sam approved the cut on 2026-12-15 (T2 `nexus/sam-ruling-release-deep-cut-approve-all-2026-12-15`), from the analysis of the 8.9.0 cut and the 24 release PRs since 2026-11-15 (T2 `nexus/release-process-deep-cut-analysis-2026-12-15`, which holds the evidence cited here). The 8.9.0 go came at 01:40 and the tag at 11:36 the same day, 9 h 56 min later. Gate machine time on the path was about 3 hours. The rest was waiting: 4.4 hours of engine content still landing on develop after the go, a 48-minute Service CI queue behind a superseded develop run, and four release-PR CI restarts that cost two hours. The skill's rules of a cut answer those; the removals below answer the gates that caught nothing the rest of the path did not.

The removals, each with its reason:

- The hand preflight (0c). It ran in a few minutes and reran on all five release shas of 8.9.0, with no catch in the 8.4.0 to 8.9.0 records (the last was a 7.98.0 lint finding, since moved to PR CI). Its legs overlapped `release-ledger-gate` (merge-blocking CI), the nightly's mandatory pins and PR CI's pin tests. The two legs nothing else ran, `wire-ledger-shipped` and `mineru-weights-published`, became the `release-preflight-unique` job on a PR into main, which is report-only, so the skill reads its summary before the merge. The live branch-protection pin needs an admin token, so it is a hand step before the merge, run as the `mandatory-pins` leg: the `ci-evidence-contexts` leg records PASS on pytest exit 0 and so passes when its pin skips, while `mandatory-pins` holds a zero skip budget and an exact count of 4.
- The old Step 8 greps and its two pytest lines. About 3 seconds, no catch recorded (8.8.0's pin miss was outside them). They are legs of stage 0, with the floor check, the first-run gate and the plugins static pass, so one report lists every red.
- 8a, the post-merge `source.sha` PR. A second PR cycle on main that voided the preflight and the plugins leg, with no recorded use, and a window in which main named a `vX.Y.Z` that was not tagged yet.
- 6d, the migration-release branch. 6e is the representative-scale rehearsal such a release needs, so the rollback decision, the freeze window and the post-deploy row-count reconciliation moved into 6e's text and the step number went.
- 6f before the tag. It needed a Sam window and a deployed engine, and a paired release could not drive its own routes before the tag. No product catch since 8.5.0: the reds from 8.5.2 to 8.9.0 were probe or harness faults. 3e guards the 8.5.0 header class before the tag and 6.1 guards the edge contracts after the deploy. 6f now runs once, after the deploy, with `--require-deployed`.
- The battery's lsg, dual, resolve and pkgup legs. lsg (about 5 minutes) had one catch, a harness race in 8.0.0, and boots the gate jar and not the shipped native engine. dual caught only its own flakes. resolve is `constraints-resolve-gate` in PR CI on the same inputs. pkgup (1 to 5 minutes) had no catch since September, on a toy seed; 6e upgrades the package from five real starts, and 11c keeps the published-bytes form. lsg and dual run in the nightly local-service workflow.
- The plugin canary before the tag. The plugins leg's static pass is deterministic and caught the 8.5.9 `RELATIVE-DEAD` promotion; the canary (six `claude -p` runs) had no recorded catch, so it runs once at 11c against the plugins as the marketplace installed them.
- The engine side (3i, the 5c re-read, the paired 5b.1, and leg B of 3h for a paired cut) is in the engine-release skill and its own history. Sam, 2026-12-16 (T2 `nexus/sam-ruling-engine-skill-legb-relay-2026-12-16`): leg B returns for an unpaired engine cut only, and a paired cut with a schema change holds its engine relay until the client's 6e passes.
- Superseded 2026-12-17 (Sam, T2 `nexus/sam-ruling-drop-7760-from-6e-2026-12-17`, nexus-uy54u): leg B of 3h now runs on every engine cut, paired or unpaired, because 6e no longer has a 7.76.0 start and its PCI keep check (the graceful restart with an index build in flight) is gone from the default gate. The line above is the 2026-12-16 state.

- The prep commit. The 8.9.0 go preceded the client content, and a paired cut has no green release commit at its go because the pin needs a published engine tag. A paired cut may open its PR on a prep commit, the release commit without the pin, `tests/ddl_ceiling.toml`, the new pairing line and the relay attestation; the pin commit adds them after the tag. `test_pinned_floor_is_current` reads the first engine tag the newest released section names, so the prep commit's pairing line names the engine the tree still pins.

Two additions came with the cut. Step 11d rebuilds `tests/meta_surfaces.json.gz` once per release, after the back-merge, on a clean tree and a Linux host, so a stale entry does not make a meta-test run on every push. The rules of a cut state what 8.9.0 cost: the go means both commits are frozen and green, release fixes go on the release branch, develop pushes wait during release-PR CI, a push to the release PR reruns failed jobs where the carry allows it, and new tests are stressed before they are pushed.
