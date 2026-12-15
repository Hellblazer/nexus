# Plugin-only releases

The independent plugin channel of RDR-197 (anchored `plugin-vX.Y.Z-n` tags, a cut script, a verify-only tag workflow) was retired on 2026-10-26 (nexus-rbmja.8). It could not carry forward wheel references (nexus-konsk, nexus-semdv). RDR-197 stays as the record.

Plugin-surface content (`conexus/`, `sn/`, `tool-spill/`, `prose-edit/`, the three `codex/` plugin directories, `.claude-plugin/marketplace.json` and `.agents/plugins/marketplace.json`) now ships ahead of `src/` work as a patch release on the normal client tag form: the plugin-only fast lane. [plugin-only-fast-lane.md](plugin-only-fast-lane.md) is the only description of the steps; the `release` skill's "Plugin-only fast lane" section points to it. The pieces it uses:

- `scripts/check_plugin_only_eligibility.py` refuses a diff that leaves the plugin surface, reusing the allowlist in `scripts/plugin_channel.py`, and refuses a release whose picked commits name a bead with another commit on `origin/develop` since the tag that touches a refused path.
- `tests/e2e/release-battery.sh --plugin-only` runs the legs a plugin-only diff can change and reports the rest as skipped.
- `tests/e2e/plugin-out-of-repo-gate.sh` runs the four plugins from a project outside any nexus checkout: `--all` on the tree (the battery's `plugins` leg: the deterministic static pass plus a live fixture canary judged on events, delivered text and the init event; it needs the model to print a nonce, UNVERIFIED is red, rerun and never waive; the canary loads its own fixture, not the marketplace copies; also in `--plugin-only` mode) and `--installed X.Y.Z --sweep` on the marketplace copies after publish (release skill Step 11c; the per-target model sweep is advisory). References that must stay as written are listed with a reason in `tests/e2e/plugin-out-of-repo-allowlist.txt`.
- `tests/e2e/plugin-delivery-proof.sh` proves, after publish, that an install of the previous release receives the new plugin files through Claude Code's normal plugin update.
- `conexus/PENDING_RELEASE.md` is the cherry-pick list, and `tests/test_plugin_release_drift_ledger.py` keeps it honest.

**A new plugin enters the marketplace on develop first.** Its `marketplace.json` entry carries the current client version and the client tag as `source.ref`, a tag that does not hold its directory yet; the drift ledger keeps that honest, because every file on the plugin's surface differs from the pinned tag and so is declared in `conexus/PENDING_RELEASE.md` until a release moves the ref. A directory that is not a plugin name needs both `ALLOWED_PREFIXES` and `PLUGIN_BY_ALLOWLIST_PREFIX` in `scripts/plugin_channel.py` (conexus-tool-spill installs from `tool-spill/`).

`docs/` is NOT in the allowlist, deliberately: docs-only commits outnumber plugin-surface commits about 12 to 1, and admitting them would make nearly every plugin-only release a docs release.

## One client tag for both hosts

The existing Claude packages stay in their own directories. The Codex
catalog lives at `.agents/plugins/marketplace.json`. Every entry uses a
Git subdirectory under `codex/` at the matching client tag. Local-directory
marketplaces do not exercise the Git upgrade path.

Edit shared content in `conexus/`, `prose-edit/` and `sn/`. The build
uses the Git file list, so stage new source paths explicitly before generation.
Codex-specific guidance and the session launcher live in `scripts/codex/`.
Regenerate after changing a shared input or bumping the client and Claude pins.

The common guidance applies to everyone using the generated skills. The
mailbox and peer-messaging skills share descriptions with Claude and use
`scripts/codex/messaging.md` for their whole workflow. Orchestration and RDR
skills read pipeline definitions from `registry.yaml`. Its Claude command paths
are reference metadata. Invoke the equivalent sibling skills in Codex.

The Prose Edit adapter locates the Claude setup steps by their text. An edit
to those lines may require an adapter change and a full client release.

```bash
uv run python scripts/build_codex_plugins.py
uv run pytest tests/test_codex_distribution.py tests/test_codex_upgrade.py
```

The build also checks the ref its marketplace names. When the client tag
already exists locally and holds no `codex/` packages, the build refuses: such
a marketplace cannot install, so bump the version first (`--local` renders a
preview marketplace, `--skip-ref-check` renders without the check). A ref that
does not exist yet is the normal state before a release is cut, and a clone
without the tags (a shallow CI checkout) cannot see an existing one: both skip
the check and say so on stderr, so read the build's output before cutting.

Review the generated paths and stage them explicitly. Declare each changed
package file in `conexus/PENDING_RELEASE.md` while the prior tag is pinned.
The Codex catalog is counted once under Conexus. A release cut clears shipped
entries as usual. The first cut and changes to the generator, session binding
or wheel require a normal client release. Subsequent changes confined to the
plugin directories and catalogs qualify for the existing eligibility check.

Run `uv run python tests/e2e/dual_host_delivery.py` after staging, with both
CLIs installed. It builds a temporary Git source and clean profiles, checks
each host's initial install and upgrade with an untagged change at HEAD,
and verifies Codex server discovery and launcher paths. The older fixture
tag is synthetic. This covers packaging without publishing or calling models.
After publishing, verify the real Git marketplace from clean profiles,
including a live Nexus handshake, mailbox reply and an upgrade from the
prior release when available. Keep local conversions until those checks pass.

A release that carries the Codex packages also runs the Codex install gate by hand before the tag; the command, the CLI it
uses and what to paste into the release record are in the `release` skill, Step 3. It installs the rendered plugins into a
clean `CODEX_HOME` and fails on a tool spec over 8,000 bytes or a plugin over 64,000. CI hosts have no Codex CLI, so the
test skips there.
