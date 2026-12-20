# Cutting a release, full text

Moved from AGENTS.md on 2026-10-14 (nexus-2ziaz); the short rules-only form is [`.claude/rules/releases-and-engine.md`](../../.claude/rules/releases-and-engine.md), which links here. A `§ <heading>` reference below names a section of AGENTS.md or of a sibling file; [README.md](README.md) maps each heading to its file.

### Cutting a release (version bump + tag-push to PyPI)

**The `release` skill is the authority and the executable checklist.** Invoke it
(`Skill` on `release`); this section is a pointer, not a
parallel copy. `docs/contributing.md#release-process` is the long form for
rollback and one-time setup.

The authority used to run the other way and the two drifted, which is why it was
inverted (2026-09-20). Measured on 2026-09-19: this file recorded the
remediation-commit gate as RETIRED while the skill listed it as a live preflight
leg 57 lines after carrying that retirement inside an HTML comment; the skill's
`git add` block ended in a trailing backslash that swallowed its own
`git commit`, so it staged files and never committed; the skill described a
SQLite backend deleted at RDR-158 in the present tense; and "the human pushes
the tag" had widened in the skill into "human by default, OR the AI pushes it
when authorized". Two copies of a procedure decay until the stale one wins an
argument, and a reader had no way to tell which was current.

What did NOT move, and why this is not a mechanical rule:
[engine-service-release.md](engine-service-release.md) is not a pointer and
should not become one. It is not a summary of its skill; it is the incident
archive that skill defers to, and the `engine-release` skill's own
back-references name it as the authority on wording conflicts. A pointer cannot
win a wording conflict.

**Step 0 stays here because other sections cite it.** The engine-freshness gate
is BLOCKING and is a command, not a prose eyeball-check (nexus-i5c2u):

```bash
uv run python scripts/check_engine_release_floor.py
```

Non-zero means STOP. It fails in both directions — a cloud behind the pinned
identity, and a gated engine tag that was never pinned — and the remedy differs
per direction. The skill's Step 0 carries both, the `--paired-deploy` form for a
paired release (nexus-k1c08), and the post-tag verify obligation. `ONE engine
identity per release` and the `REQUIRED_ENGINE_VERSION` -> `PINNED_SERVICE_TAG`
derivation are stated in [engine-service-release.md](engine-service-release.md).

**What the 2026-12-15 deep cut changed.** Sam approved cutting the checklist to what judges a release no CI job or push check already judges (T2 `nexus/sam-ruling-release-deep-cut-approve-all-2026-12-15`). The skill's Step 8 is now stage 0, one report in report mode from `scripts/stage0_checks.py --release` that holds the old Step 8 greps and the cheap legs of the removed hand preflight; only its release legs block the tag. The removed preflight's remaining legs run in PR CI (`release-ledger-gate`, `release-preflight-unique`), and the four GitHub-backed regression pins run by hand before the merge (`tests/e2e/release-preflight.sh --only mandatory-pins`, Step 7b), because the one leg that named the contexts pin passed when the pin skipped. The source.sha pin PR (Step 8a) and the migration-branch step (6d) are gone, 6d's decisions now sit in Step 6e, and the cloud leg (6f) runs once after the deploy and never blocks the tag. The plugin canary moved to Step 11c, and Step 11d rebuilds the meta-test manifest after the back-merge. Since 2026-12-20 the upgrade rehearsal (6e) starts after stage 0 and is running before the release PR opens (Step 7b, Part 1). The rules of a cut (what "go" means, fixes on the release branch, develop pushes held during release-PR CI) are in the skill's "The go and the rules of a cut". [release-gates-history.md](release-gates-history.md) holds the measurements behind each removal.
