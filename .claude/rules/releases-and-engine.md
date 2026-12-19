---
paths:
  - "pyproject.toml"
  - "uv.lock"
  - "mcpb/**"
  - ".claude-plugin/**"
  - "conexus/.claude-plugin/**"
  - "sn/.claude-plugin/**"
  - "tool-spill/.claude-plugin/**"
  - "prose-edit/.claude-plugin/**"
  - "CHANGELOG.md"
  - "conexus/PENDING_RELEASE.md"
  - "service/**"
  - "src/nexus/engine_version.py"
  - "scripts/check_engine_release_floor.py"
  - "scripts/mvnw-leased.sh"
  - "tests/e2e/release-battery.sh"
  - "tests/e2e/plugin-delivery-proof.sh"
  - "scripts/check_plugin_only_eligibility.py"
  - "scripts/plugin_channel.py"
  - ".claude/skills/release/**"
  - ".claude/skills/engine-release/**"
---

## Release cadence policy (nexus-mkj6u)

Full text: [release-cadence](../../docs/agents/release-cadence.md).

1. **Releases are hand-cut.** CI does not publish on merge; a tag push publishes.
2. **`source.ref` only ever points at immutable release tags.** Never a branch, never main HEAD.
3. **One channel until proven otherwise.** No `-dev` / `-rc` / `-canary` variants.
4. **Bump cadence matches user-visible impact, not commit volume.**
5. **Releaser is Sam. AI prepares; Sam cuts** (merge, tag, push tag), or his go for a named release lets the AI push that release's tags once their gates are green, recorded on the cut bead (engine-release skill Step 4).
6. **Parity tests stay strict.** `pyproject.toml` version must match `mcpb/pyproject.toml`, `mcpb/manifest.json`, marketplace.json `plugins[].version` and `source.ref`, every plugin's `plugin.json`, and `uv.lock`. No `# noqa` escape hatches.

## Plugin-only releases (fast lane)

Full text: [plugin-release-channel](../../docs/agents/plugin-release-channel.md). Plugin-surface content (`conexus/`, `sn/`, `tool-spill/`, `prose-edit/`, `.claude-plugin/marketplace.json`) ships ahead of `src/` work as a patch client release cut off the last client tag with the plugin commits cherry-picked from `develop`; the `release` skill's "Plugin-only fast lane" section is the procedure, and `scripts/check_plugin_only_eligibility.py` refuses anything that leaves the plugin surface. The anchored `plugin-vX.Y.Z-n` channel of RDR-197 is retired. Never cut while a release PR is open.

## Engine-service release (a SECOND lifecycle — decoupled from the PyPI release)

**Authority and the full incident archive: [engine-service-release](../../docs/agents/engine-service-release.md)** (the full text, not a summary). Invoke the `engine-release` skill as the executable checklist.

- The Java engine-service binary is cut by an `engine-service-vX.Y.Z` tag, separate from the PyPI release and not gated by it. **Prep is AI; Sam pushes the tag, or the AI does on Sam's go for the named release (the `engine-release` skill, Step 4).** Version is tag-stamped; there is no manifest to bump.
- Build or test the engine only through `scripts/mvnw-leased.sh`, never a bare `./mvnw`/`mvn` (one builder at a time). On a lab pool host pass `--lab-run <class>` rather than wrapping it in `lab-run`: the lease comes before the grant, so a build waiting its turn holds no cores (nexus-iqmih).
- **ONE engine identity per release:** bump `REQUIRED_ENGINE_VERSION` in `src/nexus/engine_version.py` unconditionally to the engine the release was built and gated with. It also derives `PINNED_SERVICE_TAG`. Local-mode installs get only what that constant names.
- **Paired release:** cut the engine tag FIRST (a tag cut is never blocked); the client release bumps the pin in the same release; the deploy fires before or at client-tag push, never "eventually". `scripts/check_engine_release_floor.py --client-precondition engine-service-vX.Y.Z` gates the DEPLOY, never the tag cut.
- The go is the freeze: `TAG_SHA` is a develop commit whose CI and Service CI are already green. The upgrade-boot write gate (Step 3h, legs A, B and C, on every cut) and the cloud-leg route sweep (Step 3j) start at the go with the tag gates and block the deploy relay and the client tag, not the engine tag. The engine cut has no pre-tag cloud leg: the cloud leg runs once, after the deploy (the client release's Step 6f on a paired cut, the engine skill's Step 6.1 on an unpaired one), and it never blocks the client tag. A cut is paired when a client release will pin its tag; the owner decides at the go and records it on the cut bead. A paired cut that meets Step 5b's trigger (a changeset or a data-shape change) sends its relay in two parts (halcyon (coordinator), 2026-12-16, under Sam's approve-all of the deep cut; Sam's own 2026-12-16 ruling is narrower: a paired cut with a schema change waits for 6e): the DATA EFFECTS table and its attestation at the tag, before the client release's pin commit (the attestation is recorded in the client release worktree), and the deploy request after the client release's Step 6e passes, quoting its figures. If that client release slips, the cut is unpaired and Step 5b.1 runs before the relay (Step 3h's leg B ran at the go, on every cut); Part 1 stands and the single relay reuses its table, but the attestation is recorded again in the engine checkout (`--record-relay-attestation`, committed there, before `--client-precondition`; here at slip time, because its DATA EFFECTS paste was Part 1, and right after the single relay's DATA EFFECTS paste on an unpaired cut): the check reads the checkout it runs in, and an unpaired cut has no client release worktree.
- Engine work batches through one integration branch: one census regen (the rewrite of the committed census rows), one proof set (the proofs the push gate asks for) and one push per batch, not one per commit.
- A gate already green on a tree whose gated inputs are unchanged is not run again. That is an engine leg (`engine-java`, `engine-native`, `engine-3h`, `engine-3j`) for which `scripts/gate_equivalence.py` prints EQUIVALENT against a complete green run with the same external inputs, which the script does not check (the cut bead names the commit and the verdict line), and the docs proof after a rebase. Every other cut gate, and a leg that reads DIFFERS, reruns on a new `TAG_SHA`. After a rebase, `scripts/git-push-develop.sh` accepts a docs proof made on another tree when the tip's own commits are the proof's own commits over a base that moved forward (`PUSH_PROOF_CARRIED`; rule in `scripts/_push_proof_carry.py`). A carried proof does not show that the docs readers pass over the new upstream commits, from any upstream commit (code included, since the readers read src, tests and service); a clash then shows up as a develop CI red, in the shard matrix on a code push or in `test-docs-readers` on a docs-only push. Still forcing a rerun: a changed own patch (whitespace included), an extra, missing or reordered own commit, a merge among the own commits, an upstream edit within a hunk's context lines (the patch id hashes context), a new docs-reader test file upstream (the proof must name every file the tip's selector picks), and a proof made before the `head` stamp.
- Deploy and cloud-gate are conexus-side: surface "relay: deploy `engine-service-vX.Y.Z` + re-gate" to Sam, never as autonomous.
- After every cloud deploy run `tests/e2e/cloud-client-path-gate.sh` from a cloud-mode box with `NX_EXPECTED_OWNERLESS_WRITE_MODE=log-only` (or `=enforce` after the flip); plain, it FAILS leg B3. A cut that carries RDR-236 Phase 4 Step 2c also needs `NX_EXPECTED_CHUNK_KEY_CHECK_MODE=log-only` (or `=enforce` after its flip); plain, it FAILS leg B3b.

## Cutting a release (version bump + tag-push to PyPI)

**The `release` skill is the authority and the executable checklist.** Invoke it with `Skill` on `release`; this section is a pointer. `docs/contributing.md#release-process` is the long form for rollback and one-time setup. Full text: [cutting-a-release](../../docs/agents/cutting-a-release.md).

**Step 0 stays here because other sections cite it.** The engine-freshness gate is BLOCKING and is a command, not a prose eyeball-check (nexus-i5c2u):

```bash
uv run python scripts/check_engine_release_floor.py
```

Non-zero means STOP. It fails in both directions — a cloud behind the pinned identity, and a gated engine tag that was never pinned — and the remedy differs per direction. The skill's Step 0 carries both, the `--paired-deploy` form for a paired release (nexus-k1c08), and the post-tag verify obligation.
