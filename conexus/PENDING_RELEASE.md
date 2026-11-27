# Pending release: plugin changes that are NOT live yet

`.claude-plugin/marketplace.json` pins `plugins[].source.ref` to an immutable
release tag. Claude Code loads this plugin's hooks, commands, skills, and agents
from **that tag**, not from your working tree. So every change below is merged
on `develop` and **inert in every running session** until the next release ships
and users install it.

This file is the acknowledgement ledger for that gap. It exists because the gap
is otherwise invisible: on 2026-07-25 a subagent ran `git stash -u` in a shared
tree and the guard that covers exactly that verb did not fire, because the
coverage had landed hours earlier and the installed plugin was still `v6.18.1`.
Three guards had been merged, closed as "mechanized", and were protecting
nothing.

**Rules, enforced by `tests/test_plugin_release_drift_ledger.py`:**

- Every file under the behavioural surface that differs from the pinned tag MUST
  be listed here. Adding a guard without declaring it fails the suite.
- When a release ships and the pin advances, drift goes to zero and this list
  MUST be emptied. A stale entry also fails the suite, so the ledger cannot
  quietly become fiction.
- Do NOT "fix" a failure by deleting entries. The entry is the honest statement
  that the thing is not yet live.

**Do not use this to justify skipping a release.** If a guard matters enough to
mechanize, it matters enough to ship.

**Deferring a straddling entry (nexus-2x3qy, nexus-rbmja.10).** A plugin-only
release cherry-picks commits from `develop` onto a branch off the last client
tag (`release` skill, "Plugin-only fast lane"). The eligibility gate reads the
bead ids named in those commits and refuses the release when any other commit
on `origin/develop` since the tag that names the same bead touches a path the
lane does not ship (`src/`, `service/`, `scripts/`, `.github/`, `mcpb/`,
`conexus/plans/`, `conexus/daemon/`, release machinery under `tests/`, and so
on). Attribution is by commit message, matched on the whole bead id, so a
commit that does not name its bead is not seen by that check. To keep a
straddling entry out of the release, move it under
`## Deferred to the next client release` below and do not cherry-pick its
commits, so the whole bead ships together at the next normal release. A
deferred entry is exempt from the release-window "ledger must be empty" rule
above -- still declared there is correct, not stale -- and stays exactly where
it is until moved back deliberately.

---
## Awaiting the next release (pinned: v8.5.9)

ONE PATH PER BULLET, on the bullet's FIRST line.

- `conexus/hooks/scripts/_audience.py`: `show` labels a missing project file "(no checkout)" outside a git checkout, instead of "(no account home)", nexus-sby49; `telemetry_child_env` also drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the telemetry child's environment (a project's settings can set them; on Windows the first kills a process that makes a default TLS context), nexus-ec37o; a new project-only text key `commit_scope_audit` with its provenance label (inert in the plugin alone: only the client's `nx command-context continuation` prints it), nexus-sby49. A second project-only key, `release_tag_check` (boolean, default false), has its reader `release_tag_check`, nexus-sby49.

- `conexus/hooks/audience.yaml`: removed from the plugin. The audience manifest is maintainer-only and no shipped hook reads it, so it lives in the source repository now (nexus-sby49).

- `conexus/hooks/scripts/_endpoint_resolve.py`: the bearer TLS context sets TLS 1.2 as an explicit floor (`minimum_version`), matching the CLI's `bearer_transport`; behaviour is unchanged (Python's client default is already TLS 1.2), the floor is now stated, nexus-ec37o. The module also drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the hook process's environment at import, before it builds a TLS context (nexus-ec37o).
- `conexus/launch/nx_setup.py`: the `nx setup` check's tokenless `GET /version` takes the proxy and extra CA of `config.yml` (`_endpoint_resolve.bearer_opener`); the two requests that carry the token take no proxy, no redirect and the trust store with no environment in it, nexus-ec37o.

- `conexus/hooks/scripts/compact_checkpoint.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/nx_hook_shim.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/nx_setup_notice.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/routing/credential_print_guard.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/routing/destructive_action_advice.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/settings_notice.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/stop_wake_guard.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/version_lockstep_hook.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/launch/nx_launch.py`: drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from the process environment before its first import (a project's settings can set them; OpenSSL reads the second when it starts and the first kills a Windows process), nexus-ec37o.

- `conexus/hooks/scripts/mailbox_drain.py`: the ask-answer frame says "the user" instead of a person's name and fences the relayed words with `user-words` in place of `sam-words`; nonce, record-sourced words and one-option authorization are unchanged (RDR-259 S6, nexus-sby49). The script also drops `SSLKEYLOGFILE` and `OPENSSL_CONF` from its environment before its first import, nexus-ec37o. The sender legend no longer cites a decision-record id (JDR-002), nexus-sby49.

- `conexus/commands/pdf-process.md`: the command says what to do with a URL input (download into its own empty directory, read the metadata from the source, index with `--enrich`, make title, author and year agree with the source, set the identity with `nx catalog update --source-uri`), drops `--enrich` from the batch loop, and sends the agent to the after-indexing file only when the user asked for those steps; its preamble lists the real PDFs (no worktree copies, `.venv` or ignored directories) and the existing knowledge subjects with document counts, pdf-process-pipeline.
- `conexus/resources/pdf-process/after-indexing.md`: new; the optional steps after indexing a PDF (aspects, citation links, related-work links, an integration note), read on demand by `/conexus:pdf-process`, pdf-process-pipeline.
- `conexus/commands/nx-preflight.md`: the summary reads a check printed as SKIP (nx doctor outlasting its bound, nx not installed) as a WARN, GH #1689.
- `conexus/hooks/scripts/compact_checkpoint.py`: a docstring only; it names the one-line placeholder the continuation's in-progress-beads subsection now carries where it used to say "bd unavailable or no results", GH #1689. It also reads in-flight bead ids of any repo prefix (the in-progress section's bd rows, else the board entry's `ref:` lines) instead of only `nexus-`, and takes the release-tag lookup from the new `release_tag_check` setting, nexus-sby49.
- `prose-edit/skills/prose-edit/SKILL.md`: the rejections row says `--remove N` prints the renumbered list that is left and is run once, a stdin run takes "Yes, apply." as no pick, and the apply-question exception names a bare apply, nexus-scmcs.
- `prose-edit/skills/prose-edit/markup-route.md`: a bare "Yes, apply." after a held query counts as No on the query, applies in the same turn (even when every edit is held), and leaves the voice-card question to step 13, nexus-scmcs.
- `conexus/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py`: the linked-worktree probe asks git for its git dir and common dir in one `rev-parse` instead of two, one process fewer per subagent Bash call that reaches it; a reply that is not exactly two lines fails closed as a failed call does (no bead; found diagnosing the Windows test set timeout, 2026-11-27).
- `conexus/skills/orchestration/SKILL.md`: Review Gate gains item 6, "Answer a finding in the product, not with a new check": a finding is answered by fixing the behaviour and adding a behaviour test of the product, never by a new check; a new accounting check (a check of the repository, not the product: a count, size, list or exact text of files) lands in report mode (it reports instead of blocking routine pushes; a numeric one fails only past its alarm line) with an owner, the incident it answers and, for a numeric value, an alarm line; any new check, gate, census or lint still pastes its first live run into its bead. The commit and test-validator items renumber to 7 and 8. Skill text only, no hook or setting, nexus-2jomg.9.
- `conexus/commands/continuation.md`: Step 0 says a tripped retro threshold files a bead for its cause, not a mechanization bead; the fix is a change to the behaviour that tripped it, and a new accounting check follows the review gate's rule on answering a finding. Command text only, nexus-2jomg.9.

- `conexus/hooks/scripts/_cli_lookup.py`: the lookup reads `<tools>/current` as a pointer FILE (the Windows pointer since RedirectionGuard refuses a junction made without administrator rights), and falls back to `readlink` for the symlink or junction of an earlier install, nexus-f9bgu.47.
- `conexus/hooks/scripts/version_lockstep_action.py`: `generation_install_present` accepts a pointer file naming an existing generation, as `current` is on Windows now, nexus-f9bgu.47.

- `conexus/hooks/scripts/_session_facts.py`: board lines name release tags (`engine-service-vX.Y.Z`, a bare `0.1.N`, `conexus X.Y.Z`) as checkable facts only when the project sets `release_tag_check`; off, no tag is recognised and no origin lookup runs, nexus-sby49.

- `conexus/hooks/scripts/routing/README.md`: removed from the plugin. The maintainer-facing README (it named a person and bead ids) moved to the source repository's docs (nexus-sby49).

- `conexus/skills/mailbox/SKILL.md`: the sender-claim rule and the `from` note drop the decision-record id (JDR-002), nexus-sby49.

- `conexus/skills/orchestration/reference.md`: the implementer-brief git rule says "never a protected branch such as `main`" instead of naming `develop`, nexus-sby49.

- `conexus/skills/writing-nx-skills/SKILL.md`: generic skill-authoring guidance only; the steps that need the nexus repository (its structure test, `registry.yaml`, the SessionStart text) moved to the repository's own `.claude/skills`, and the skill says "run your project's plugin-structure checks", nexus-sby49.

- `conexus/skills/orchestration/SKILL.md`: drops the JDR-001 citation from the notification rule, nexus-sby49.

- `conexus/hooks/scripts/routing/registry.yaml`: a comment only; it points at the audience manifest kept in the source repository, nexus-sby49.

- `conexus/skills/writing-nx-skills/promotion.md`: a hook target is live once it has its entry in "the project's plugin audience manifest" instead of a file inside the plugin, nexus-sby49.

- `conexus/skills/upgrade/SKILL.md`: the upgrade skill says a collection rename is not refused before the engine restart and is refused for the length of one background move after it, instead of "refused until the restart"; text only, nexus-p2m1x.48.

## Deferred to the next client release

- `conexus/skills/asks/SKILL.md`: the mediator passes `--user-words` instead of `--sam-words`; it needs a client that has `--user-words`, so it ships with the client release that adds it, nexus-sby49.

- `conexus/commands/continuation.md`: Step 0's commit-pathspec audit no longer names nexus's own script or its GitHub link; it runs the command the preamble's `### Commit-scope audit` section names (the project's `commit_scope_audit` setting), else compares `git diff --name-only` by hand. That section is printed by the client's `nx command-context continuation`, so this ships with the client release that adds it, nexus-sby49.

- `conexus/skills/orchestration/SKILL.md`: registers a hand-run job with `nx identity work run --kind remote-run` (was `--kind labrun`); it needs a client that has `--kind remote-run`, so this line ships with the client release that adds it. The old kind name stays a hidden alias on the client and is removed in the second client release after the one that first ships `--kind remote-run`, nexus-sby49.
