## Plugin-only fast lane

A patch release that ships plugin-surface content (`conexus/`, `sn/`,
`tool-spill/`, `prose-edit/`, the three Codex packages, and both marketplaces) while `develop` carries `src/`
work that must not ship yet. It is a client release: same tag form, same
`release.yml` publish, same version surfaces. This section lists only what
differs; every step it points at runs exactly as written in `.claude/skills/release/SKILL.md`. Design record:
T2 `nexus/design-plugin-only-fast-lane.md`.

Base tag is vX.Y.Z (the last client tag), the new release is vX.Y.N with N = Z+1.
Step 0 (beyond the floor check in item 4 below) does not apply, and neither do the
migration decisions in Step 6e: the engine pin does not move and no migration ships.
Step 6e does not run either (the skill's Step 6e says why).

The rules of a cut on this lane ("The go and the rules of a cut" in the skill). Rule 1: the lane has no engine `TAG_SHA` and no develop sha to freeze, because the branch is cut off the base tag, which is already published, and the plugin commits are cherry-picked onto it. So the freeze go reads no sha. The tag-push go is the same go of Sam's for the named release: the owner pushes the tag once the PR's CI is green on the exact head and the battery's PLUGIN-ONLY verdict is in (item 6). Rules 2 and 3 do not apply: the engine pin does not move, so there is no prep commit, no engine tag and no Service CI verdict. Rules 4 to 6 apply as written (a fix lands on the release branch, develop pushes wait while the release PR's CI runs, a changelog-only push reruns only what failed while `NX_RELEASE_PR_CARRY` is on). Rules 7 and 8 apply with `--base vX.Y.Z`, the base tag, in place of `origin/develop`.

**1. When to use it.** The plugin fixes waiting in `conexus/PENDING_RELEASE.md`
are worth shipping now, and there is no open release PR (a release PR already in
flight is the normal release). If `src/`, `service/`, a dependency file or the
engine pin has to move, cut a normal release instead. The lane is open only
while the newest published `engine-service-v*` tag is the one the base tag pins:
`release.yml` runs `check_engine_release_floor.py` at tag time, its pin-currency
check goes red when a newer engine tag exists, and the only remedy (bumping
`REQUIRED_ENGINE_VERSION`) is a `src/` change this lane refuses. A red there
closes the lane: cut a normal release. The lane runs the bare form, not the
workflow's `--paired-deploy-auto`: they agree when the cloud meets the floor, and
when it does not the bare form goes red where the workflow could pass on a fresh
paired engine tag. A paired engine tag means a normal paired release, so the
stricter form is the right one here.

The base tag must itself carry the lane's machinery, because the gate refuses
`scripts/` and the harness in the diff and there is no exemption. The releaser
checks it, instead of trusting a version number:

```bash
git cat-file -e vX.Y.Z:scripts/check_plugin_only_eligibility.py
git cat-file -e vX.Y.Z:tests/e2e/plugin-delivery-proof.sh
git show vX.Y.Z:tests/e2e/release-battery.sh | grep -q -- '--plugin-only'
```

Any non-zero exit means the base tag predates the lane: normal release.

**2. Branch off the tag, never off `develop`.** In a sibling worktree of the primary
checkout (see "Where to run the battery"):

```bash
git fetch origin --tags
git worktree add ../nexus-wt/release-vX.Y.N -b release/vX.Y.N vX.Y.Z
# the ledger names the entries to ship (each entry names its bead); skip those
# under "Deferred to the next client release". This log only helps you FIND
# their commits: pick the ledger's commits, not everything the range lists.
git log --reverse --format='%h %s' vX.Y.Z..origin/develop -- conexus sn tool-spill prose-edit codex .claude-plugin/marketplace.json .agents/plugins/marketplace.json
git cherry-pick -x <sha> [<sha> ...]     # -x records the develop sha in each message
# before the first push, and again before every later push of this branch (nexus-zzbtl):
git fetch origin develop
uv run python scripts/check_release_picks_green.py --release-ref HEAD --base vX.Y.Z --develop origin/develop
```

The picks gate refuses a pick whose develop twin has no green develop CI run yet (wait for the run), a pick from a commit that is not on develop, and a pick whose content CI at its covering develop commit did not test; exit 2 means gh or git could not be read, and a pick whose source sha this clone lacks says to fetch. On this lane the cut point has nothing behind it, so only the picks are judged one by one. A commit written on the branch (the bump) is listed as release-only.

The nx code under test is the tag's own, so there is no main/develop skew and
The skill's Step 7 pre-merge of `main` has nothing to do. A conflict in `CHANGELOG.md` or
`conexus/PENDING_RELEASE.md` is resolved with the release branch's side, because
the bump commit writes both:

```bash
git checkout --ours CHANGELOG.md conexus/PENDING_RELEASE.md   # whichever conflicted
git add CHANGELOG.md conexus/PENDING_RELEASE.md
git cherry-pick --continue
```

A picked commit may carry a root changelog fragment (`changelog/unreleased/`,
nexus-3ceda.2). When the base tag predates fragments (`git cat-file -e
vX.Y.Z:scripts/changelog_fold.py` fails), its eligibility script does not free that
path: pick with `git cherry-pick -n -x <sha>`, `git rm` the fragment, commit, and
write its bullet into the vX.Y.N section by hand at Step 4. When the tag has the
script, Step 4's `changelog_fold.py fold` runs on the branch as written. Either
way the back-merge into develop deletes the shipped fragments (below).

A conflict in a plugin file means the pick depends on a commit you skipped:
`git cherry-pick --abort`, and defer that entry and every entry that builds on
it to the next normal release. A commit that also touches `src/` or `service/`
cannot be cherry-picked whole either: that entry waits. So does a bead whose
other commits do: the eligibility gate (item 4) reads every bead id named in
the picked commits and refuses the release when another commit naming that bead
on `origin/develop` since the tag touches a path the lane does not ship. It
matches the whole bead id in commit messages, so a commit that does not name its
bead is not seen by that check; the per-path rules still bind the diff. A change that names an
nx verb the tag lacks fails the verb-rot tests (`tests/test_release_artifact_verb_rot.py`,
`tests/test_user_surface_verb_rot.py`), which run in PR CI, not in the preflight
(its pin tests are five fixed files); it is not eligible.

**3. Bump (Steps 3, 4, 5).** The same surfaces as Step 3 (`pyproject.toml`,
`mcpb/pyproject.toml`, `mcpb/manifest.json`, `.claude-plugin/marketplace.json`
version and `source.ref` for every plugin, every `plugin.json`, `uv.lock`), both
changelogs, and `conexus/PENDING_RELEASE.md` emptied of the entries that shipped.
After the bump, regenerate with `uv run python scripts/build_codex_plugins.py`.
Stage `.agents/plugins/marketplace.json`, `codex/conexus`, `codex/sn` and
`codex/conexus-prose-edit` and repeat Step 3's two-client delivery check.
In `uv.lock` change only the `version` line under `name = "conexus"` and confirm
with `uv lock --check`; do not run Step 5's `uv sync`. A local uv newer than the
one that wrote the tag's lock rewrites the whole file (on 7.87.1 it added
`revision = 2` and changed platform markers on a dozen dependencies), and that is
churn the base tag's tested wheel never had. The engine pin does not move, and a
diff that touches `src/` or `scripts/` is refused, so do not run
`scripts/regen-install-constraints.sh` either. Steps 4a and 4b do not apply. The new `CHANGELOG.md` section must name
its engine pairing as its first `engine-service-v` mention, for example `Pairs
with engine-service-vA.B.C (REQUIRED_ENGINE_VERSION unchanged from X.Y.Z)`
(A.B.C is the engine tag the base tag's own CHANGELOG section names),
or `tests/test_engine_version.py` fails in the release PR's CI (nexus-9gggv).
Commit it all as one `chore(release): conexus X.Y.N` commit.

**4. Eligibility and floor gates.** On the committed HEAD:

```bash
uv run python scripts/check_plugin_only_eligibility.py --base vX.Y.Z   # last line must be PLUGIN-ONLY ELIGIBILITY PASSED
uv run python scripts/check_engine_release_floor.py                    # must exit 0 before the PR (item 1: red closes the lane)
```

For the eligibility script, exit 1 lists each offending path or straddling bead
(naming the commit) and why; exit 2 means it could not check, including a
`--develop-ref` (default `origin/develop`, so fetch first) that does not resolve.
Neither is a pass.

**5. Open the release PR, then run the battery beside its CI.** As soon as items 3
and 4 pass, run Step 8 (stage 0: `scripts/stage0_checks.py --release --base vX.Y.Z`, the base tag, because this branch is cut off it and not off develop; the default base would select checks for every commit develop gained since), tell halcyon the PR is about to open (the skill's Step 7b, Part 1; this lane has no 6e to start first), push the branch and open the
PR, so the PR's CI and the battery run at the same time. The branch from item 2
already exists and is built off the tag, so skip Step 7's branch-creation and
pre-merge lines. From the release worktree with a clean tree (the battery
refuses uncommitted or untracked paths):

```bash
git push -u origin release/vX.Y.N
gh pr create --draft --base main --head release/vX.Y.N --title "release: conexus X.Y.N" --body-file <body>   # a draft: CI runs on it, and it cannot be merged before the battery passes. Body shape as in Step 9; keep <body> outside the worktree, the battery refuses an untracked path
uv run python scripts/check_plugin_only_eligibility.py --base vX.Y.Z   # on the exact PR head: git rev-parse HEAD equals git rev-parse origin/release/vX.Y.N
tests/e2e/release-battery.sh --plugin-only vX.Y.Z
gh pr ready release/vX.Y.N   # only after the battery closes with "RELEASE BATTERY PASSED (PLUGIN-ONLY vs vX.Y.Z: ...)" and the line does not say "static pass only"; any other closing line is not a pass
```

After any later push to the branch, first put the PR back to draft
(`gh pr ready --undo release/vX.Y.N`), then re-run the eligibility script on the exact
PR head and the battery, and mark it ready again only on the battery's verdict.

There is no hand unit suite in this lane. The release PR's CI runs, on the head
merged into main, the unit shards with the default markers (`not integration and
not slow and not lint`, the same set a hand `pytest -n auto` selects), the lint job,
and every integration file in three shards, less the markers CI deselects on every
PR (`lived_in`, `keyed_voyage`, `mandatory_regression_pin`, `pg_bundle_artifact`). AGENTS.md
rule 13 says no tree gets two green full runs (Sam 2026-11-18, T2
`nexus/sam-ruling-fast-lane-trim-2026-11-18`, which records what the hand run cost on
8.3.1). A hand run that does need the engine substrate builds
the gate jar first with `scripts/build-gate-jar.sh --lab-run <class>`, never inside
a lab-run grant (AGENTS.md rule 13).

The battery runs the eligibility gate again, then the plugins leg, the
hook-CLI skew leg and the plugin-lockstep leg. It runs no preflight, and since 2026-12-15 no release has one.
`mvv` is shown as
`SKIPPED(plugin-only: ...)`, never omitted, and the closing
line names the mode and the skipped count; a plain `RELEASE BATTERY PASSED` is
not what this lane prints.

**Full-tree coverage of this lane.** The battery's preflight was the only full-tree gate the lane ran by hand, and it
is gone, so the lane's full-tree coverage is the release PR's CI plus the
`release-preflight-unique` job. PR CI runs on the head merged into main: the
unit shards, the lint job, every integration file, the ledger and pin tests, and
`constraints-resolve-gate`. `release-preflight-unique` (`ci.yml`, a report job, owner release,
not a required check) runs the two preflight legs nothing else covers on every PR
into main: `wire-ledger-shipped` and `mineru-weights-published`. Its red is a
warning and a job summary and does not block the merge, so read it on the PR before
`gh pr ready`; a red `wire-ledger-shipped` on this lane means an `## Unshipped`
ledger entry ships in the tree. The battery proves none of this, which is why the PR stays a
draft until both the battery and that CI are in. **Accepted risk:** `mvv` is skipped (the
integration family is not: the lane's PR into main runs every integration file in
three shards, cut 4); it is skipped because the wheel and the engine are identical to
the base tag's but for the version, not because its inputs are identical: `mvv`
also depends on package indexes and keys that change with time, so a dependency or index break since the base tag
goes undetected by a plugin-only run. The constraints resolve is covered, because
PR CI's `constraints-resolve-gate` runs it when its inputs change. The evidence for skipping is one measured
identical-code bump (2026-10-26, all six legs of the battery of that day passed). Step 11c of the skill stays in the
lane as the post-publish control for exactly this risk.

**6. Publish.** The merge waits for both: the PR's CI green on the exact head, and
the battery's PLUGIN-ONLY verdict (the PR leaves draft only on that verdict). A later
push means item 4's eligibility check and the battery run again. Step 7b Part 2's two reads
apply here too: the `release-preflight-unique` job summary, and the mandatory-pins hand run,
`tests/e2e/release-preflight.sh --only mandatory-pins`, from the release worktree on the exact
head with an admin-scoped `gh` login, before the merge. PR CI deselects those four pins and this
lane's battery runs no preflight, so the hand run is the only run of them before the tag; exit 0
is the pass, and a pin that skips fails it. Then merge (never squash), Sam's "tag and push" (Step 9; its paired-release
deploy paragraph does not apply, because the engine pin is unchanged), Step 10
(release.yml publishes the identical nx code under the new version), Step 11, and
Step 11b's back-merge of `main` into `develop`.

The back-merge is not conflict-free in this lane (Step 11b's remark assumes the
release branch contained develop; this one did not), and Step 11b's CHANGELOG
section diff against the tag applies here too. Expect conflicts in both
changelogs and the ledger, and resolve them by hand; there is no helper script.
On 7.87.1 only `CHANGELOG.md` conflicted: the ledger merged cleanly to develop's
side, because each cherry-pick's ledger conflict was resolved to the tag's side, so
main never changed the file. Clean is not done: delete the shipped entries and
move the `## Awaiting the next release (pinned: ...)` heading to vX.Y.N by hand.
Changelog fragments: a cherry-picked fragment was added and folded on main inside
this range, so the merge does not delete develop's copy; `git rm` each
`changelog/unreleased/` fragment that shipped in X.Y.N in this merge, or the next
release folds it again. Changelogs, in this order: develop's `## [Unreleased]` first, with the entries that
shipped in X.Y.N deleted from it, then main's `## [X.Y.N]` section, then the older
sections. `conexus/PENDING_RELEASE.md`: develop's side minus the entries that
shipped (the deferred ones and any plugin commit not picked stay pending). A
later develop edit to a file whose entry you removed still differs from the new
pin, so keep or re-add an entry for it; `tests/test_plugin_release_drift_ledger.py`
fails on an undeclared file or a stale entry. Commit the merge before running that
test: it compares committed HEAD with the pin, so before the commit it reports the
version surfaces as undeclared drift.

**7. Post-publish.** Once Step 11 shows PyPI at X.Y.N, on the laptop (it needs the
`claude` CLI), run Step 11c exactly as written (`tests/e2e/fresh-install-mvv.sh
--published X.Y.N` and the `--package-upgrade` leg with `NEXUS_TARGET_RELEASE`;
they are the only check of the published bytes), then Step 11d (the meta-test manifest rebuild, as written; it runs after every client release), then Step 11e (the seed bake for the version just published, as written: from a worktree at `develop`, never the lane's worktree, whose tree is cut off the last client tag and may lack the bake script or carry another `SEED_FORMAT`), and in addition:

```bash
tests/e2e/plugin-delivery-proof.sh --prev X.Y.Z --new X.Y.N   # must print PLUGIN DELIVERY PROOF PASSED; exit 2 (UNVERIFIED) is not a pass
```

It installs the previous release in a scrubbed HOME, runs Claude Code's normal
plugin update and checks that the new plugin files arrived; with no `--source` it
also adds the real GitHub marketplace and checks every plugin's version and
`source.ref`. What it does not cover is a running session's in-session
auto-update. Then Step 12 (the `nx --version` check), and restart sessions
together, as after any release: a plugin update says "Restart to apply" and only a
restarted session loads it. Restart with `scripts/claude-restart-sessions`: ask
first with `--ask-ready` (a hold message to peers is one-way; the script's file reply
is the only answer, and a later round re-asks only the sessions that were not ready) and
read the table with `--status`. The restart itself
needs that round: it refuses (exit 3) with no round, a malformed or old one, or
any target without a fresh ready reply that is idle now (the session running the
script is exempt from idle only), and checks again after the install and before
each session's exit. Name the mode: after a `--fresh` run a bare restart is
refused until you pass `--fresh` or `--resume`. `--force` overrides the round.
No Windows guest leg.
After the restart, run Step 12a (the curation report); it tolerates a local `nx`
that predates the verb.

For the first real use of this lane, paste the eligibility output, the battery
table and the delivery-proof verdict into bead nexus-rbmja.13.

The releaser is Sam: the AI prepares the branch and runs the gates; Sam says
"cut the release" and pushes the tag, or his go for the named release lets the AI
push its tags once their gates are green (engine-release skill Step 4 states the rule).
