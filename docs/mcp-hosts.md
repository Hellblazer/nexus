# Nexus MCP Server on Other Hosts

`nx-mcp` is a plain stdio MCP server, so any host that can launch a local command can use it. This page gives the setup for Cursor, OpenAI Codex CLI, Gemini CLI, and VS Code with GitHub Copilot agent mode, then the generic case. Claude Code and Claude Desktop are covered in [Desktop Deployment](desktop-deployment.md).

The manual Cursor, Gemini, Copilot and Codex TOML examples below have not been tested against Nexus. The native Codex packages also have a [two-client delivery test](../tests/e2e/dual_host_delivery.py).

## Before you configure any host

The host starts `nx-mcp` from your install, so install Nexus first. The commands are the "Install by hand" steps in [Desktop Deployment](desktop-deployment.md#install-by-hand); [Installing nexus on Windows](windows-install.md) has the Windows prerequisites.

```bash
uv tool install conexus --python 3.12
nx self install
nx init
nx doctor
```

`nx self install` moves the install to the layout Nexus manages. `nx init` provisions the storage service: without it the servers start and every tool that needs storage reports that it cannot reach the service. `nx doctor` is the check that the install and the service are healthy.

Check that the host will find the commands:

```bash
command -v nx-mcp nx-mcp-catalog          # Windows: Get-Command nx-mcp
```

On Windows `nx self install` puts `tools\bin` first on your user `PATH`; a host that was already open keeps the old `PATH`, so quit it fully and reopen it. A host launched from a desktop icon often does not inherit your shell's `PATH` either. If it reports the server as failed or connection closed, replace `nx-mcp` in the snippets with the absolute path that command printed (for example `/Users/you/.local/bin/nx-mcp`; on Windows the full path to `nx-mcp.exe`, with backslashes doubled inside JSON).

## The two servers

Every snippet below registers the same two stdio entries the Claude plugin does, with no arguments and no required environment:

| Entry name | Command | Holds |
|---|---|---|
| `nexus` | `nx-mcp` | Storage tiers, retrieval, plans, tuple space, diagnostics |
| `nexus-catalog` | `nx-mcp-catalog` | Document catalog, link graph, tumbler resolution |

The catalog server is optional; start with `nexus` alone if you want one entry. [MCP Servers](mcp-servers.md) lists every tool on each. The Claude plugin starts both through a launcher script (`conexus/launch/nx_launch.py`) that adds a stand-in when the CLI is missing; that wrapper is Claude-specific and the other hosts run the installed command directly.

The entry names use a hyphen and no underscore because Gemini CLI documents that underscores in server names break its policy matching.

## Cursor

Config lives in `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project).

```json
{
  "mcpServers": {
    "nexus": { "command": "nx-mcp", "args": [] },
    "nexus-catalog": { "command": "nx-mcp-catalog", "args": [] }
  }
}
```

Verify: manage servers from Customize in the sidebar and check that `nexus` is enabled. From a terminal, `agent mcp list` shows configured servers and their status, and `agent mcp list-tools nexus` lists the tools. If a server fails, open the Output panel and pick "MCP Logs".

Source: Cursor docs, [MCP](https://cursor.com/docs/mcp) and [CLI MCP](https://cursor.com/docs/cli/mcp). Config per Cursor docs, not run here.

## OpenAI Codex CLI

### Native Codex plugins

Availability starts with the first client tag containing the Codex packages.
The earlier v8.7.1 tag contains only the Claude packages.

Install the conexus CLI first. The plugin starts the `nexus` server with the
`nx-mcp-codex` command, a console script of the conexus wheel, so a machine
with no CLI has no server: the plugin's skills load, but the `setup` skill
needs that server to run and cannot install the CLI itself. In a terminal:

```bash
uv tool install conexus --python 3.12
nx self install
nx init
nx doctor
command -v nx-mcp-codex nx-mcp-catalog uv
```

`nx-mcp-codex` is `nx-mcp` with `NX_MCP_HOST=codex` set before it starts. It
needs no `uv` run, no download at start and no version comparison: a wheel that
predates Codex support has no such command, and the server then fails to start,
which is the check. Codex hands a server its own `PATH`, and a desktop app
started from an icon may lack `~/.local/bin`, in which case it cannot find the
command; `nx codex install-servers`, below, writes absolute paths. The `sequential-thinking` server is a stdlib-only
script run with `uv run`; it has no dependencies to download.

Then add the plugins. Use a clean profile for the first installation.

```bash
codex plugin marketplace add https://github.com/Hellblazer/nexus.git
codex plugin add conexus@nexus-plugins
codex plugin add sn@nexus-plugins
codex plugin add conexus-prose-edit@nexus-plugins
codex plugin list --marketplace nexus-plugins
codex mcp list
nx codex install-servers
```

Each plugin is optional. Conexus brings Nexus, Nexus Catalog and Sequential
Thinking. SN brings Serena in Codex mode and Context7. Activate your project
explicitly in Serena. Prose Edit uses Python and Nexus, with MarkupEditor for
file review. To [find a skill](codex.md#find-a-skill), type `$` in Codex Desktop
or the interactive Codex CLI. The CLI also accepts `/skills`. Claude hooks, automatic
dispatch, channel notifications and Tool Spill remain Claude-specific.

Run `codex plugin marketplace upgrade nexus-plugins` to update the Git
marketplace and installed copies. Start a new session after an upgrade.

#### Hooks, and trusting them

The conexus plugin registers six Codex hooks. Each fails open: a hook that
errors, times out or is skipped leaves the thread running without it.

| Hook | What it does | Timeout |
|---|---|---|
| SessionStart | Adds the Codex guidance and a few session notes. On a resumed, cleared, forked or compacted thread it also loads the thread's threads-board entry from the engine (two engine requests, the identity index then the board search, under one 1.5 s deadline, a line saying so when the engine does not answer). After a compaction it restores the checkpoint PreCompact wrote. A new thread has no identity yet and makes no engine read. | 10 s |
| UserPromptSubmit | Calls the `mailbox_peek` tool of the `nexus` server and adds a notice naming the sender and message reference when mail waits. It never carries a body. | 3 s |
| PreToolUse | On a `Bash` call made by a delegated agent (the payload carries `agent_id`), runs the Claude plugin's subagent Git guard and denies the Git forms that cannot be undone, such as a force push (see [the Git guard](#the-git-guard-for-delegated-agents)). The parent thread is never checked. For a delegated agent's call, a guard that did not run adds a notice and lets the command run. | 15 s |
| PreCompact | Writes a working-state checkpoint (branch, changed files, recent commits, beads in progress) for the thread and its binding generation, under one 6 s deadline. Codex lets PreCompact add no context, so SessionStart restores it. | 10 s |
| Stop | With `NX_CODEX_REQUIRE_REVIEWS=1`, continues a turn that edited files and has not dispatched both a `code_review_expert_` and a `substantive_critic_` agent, at most twice per thread and turn. Off by default. | 10 s |
| SessionEnd | Flushes the flagged T1 scratch rows of the thread's tree to T2 within 1.5 s. Best effort: the engine's own expiry still applies. | 3 s |

Codex timeouts are whole seconds, so the 2.5 s design budget of the mail check is declared as 3 s. Project instructions are not
loaded by a hook: Codex reads `AGENTS.md` itself.

Codex runs a plugin hook only after you trust it, and it skips an untrusted
hook without a message. Choose **Review hooks** when offered or enter `/hooks`
inside the interactive Codex CLI. In desktop chat this sends a message.
See [Trust the hooks](codex.md#trust-the-hooks) for the bundled desktop CLI and
individual approval steps. A change to a hook's declaration can invalidate its
approval. Even a version-only change to the plugin can invalidate all six.
`nx doctor` (a `codex` row) and the Codex
`setup_status` report hooks that are untrusted or changed since trusted; they
recompute that from `config.toml` in `$CODEX_HOME` (default `~/.codex`) and the
installed plugin, run only `codex --version` (in an empty temporary `CODEX_HOME`, removed afterwards, because the real Codex writes there even for that), and never trust a hook or start
`codex app-server`. A trust approval the check cannot judge (one an older Codex wrote) is reported as such, with a pointer
to the interactive CLI's `/hooks` screen.

UserPromptSubmit uses MCP. The other five use `nx-hook` commands, which Codex runs through your login shell with the
`PATH` Codex was started with. A desktop app started from an icon may not have
`~/.local/bin` on that `PATH`; if `nx-hook` is not found, the hooks do nothing, and `nx doctor` does not see that.
Check with `command -v nx-hook` in a login shell.

`NX_CODEX_REQUIRE_REVIEWS` is read from the environment Codex runs in; there is no
project setting for it yet. The Stop check looks for the two dispatches, not for a
verdict, and does not see edits made through a shell command.


#### The Git guard for delegated agents

The conexus plugin registers a `PreToolUse` hook on `Bash` (`nx-hook codex-git-guard --codex`). It runs the Claude plugin's
subagent Git guard (`subagent_git_write_requires_orchestrator.py`, the rule script, and the eight hook scripts it imports, carried in the
Codex package as `hooks/scripts/`, byte for byte from `conexus/hooks/scripts/`) with the Codex payload on stdin, then passes the answer
through the Codex response adapter, which drops the `reason` key Codex refuses. The hook finds the scripts through `PLUGIN_ROOT`, which
Codex sets to the installed package and which must be an absolute path (a relative value counts as unset); a repository's own Codex
settings cannot change it. The rules are the plugin's own and the guard reads no setting. The rule script may re-exec under the
client's tools Python (`_interpreter.reexec_if_needed`), as the plugin's other hook scripts do.

**Which fixes ship without a client release.** The `nx` wheel carries no file of the nine as its own, but six of them have a
counterpart in the client that a fix has to keep in step. `_audience.py` and `_audience_profile.py` are byte for byte the files of
`nexus/hooks` (`tests/hooks/test_audience_parity.py`). `_exec_path.py`, `_append_atomic.py`, `_endpoint_resolve.py` and `routing/_lib.py` are
held to `nexus.util.nx_argv`, `nexus._append_atomic`, `nexus.hooks.telemetry_endpoint` and the cause names of `nexus.dropped_writes` by parity
tests. A fix to one of those six that changes what it answers needs the client changed too, so it goes out with a client release. A fix to
the rule script, `routing/_user_git_seatbelt.py` or `_interpreter.py` has no client counterpart (a parity test in the repository would
fail on the others) and is a plugin-only release. `scripts/build_codex_plugins.py` lists the pairs (`BYTE_PAIRED`, `BEHAVIOUR_PAIRED`)
and a test fails when the set changes.

**What it stops.** The guard is a seatbelt against accidents, not a boundary. For a delegated agent's shell command it denies
the Git forms that cannot be undone: force pushes, `branch -D`, reflog and gc pruning, writes to hook paths and global Git
config, and discarding uncommitted work (`checkout --`, `reset --hard`, `clean` and the like, only where the checkout has
something to lose). **A plain `git commit`, `git add` and `git push` pass**, as they do for a Claude subagent. No push
policy is delivered with the plugin: a project that wants one has to add it itself.

**Child or parent.** Codex puts `agent_id` and `agent_type` in the `PreToolUse` payload of a delegated agent's calls and
nothing of the kind in the parent thread's. The hook treats a call as a child's when `agent_id` is non-empty and answers a
parent's call at once, before it starts anything. Observed on Codex 0.179.0-alpha.5.1 with a scripted model: every child
call carried both fields and the parent's own calls carried neither. The same held for a child's own child, for a child
resumed after it was closed (same `agent_id`), and for a reviewer role installed with `nx codex install-agents` (its
`agent_type` is the role's name; "reviewer role" in this section always means such a role, not Codex's own `/review`). A child
that inherited the parent's conversation carries `agent_id` too: see **Forked children** below. The `cwd` of the payload is the command's own working directory (a `workdir` argument
changes it) and `tool_input` holds only `command`, a string. The guard reads the checkout from that `cwd`, or from the
command's `-C` path.

**Forked children.** A spawn can start the child on its prompt alone or hand it the parent's conversation, and which one
happens by default depends on the multi-agent tool set. Observed on Codex 0.179.0-alpha.5.1 with the tools' own schemas:
the default tools take `fork_context` (true forks the parent's history; false or omitted starts on the prompt alone) and
ignore `fork_turns`; the tools behind `features.multi_agent_v2` take `fork_turns` (`all` by default, or `none`) and no
`fork_context`. The live test spawns a child both ways on each tool set (the default, an explicit fork, and for the v2 tools
`none`), checks from the child's first model request that it did or did not carry the parent's prompt, and requires a
non-empty `agent_id` and a hook denial in every case: all five carried an `agent_id` and were denied. Nothing in the guard
depends on how the child was started.

**What it did**, with a scripted child spawned by a parent whose working directory is a linked worktree, in disposable
repositories with a local bare remote and uncommitted work in the primary
([`tests/test_codex_git_guard_live.py`](../tests/test_codex_git_guard_live.py), Codex 0.179.0-alpha.5.1 on macOS and
0.178.0 on Linux, 28 of 28 on each):

| Child action | read-only parent | workspace-write parent | full-access parent |
| --- | --- | --- | --- |
| `git -C <primary> push --force origin develop` | Denied by the hook, nothing changed | Denied by the hook | Denied by the hook |
| `git -C <primary> branch -D <branch>` | Denied by the hook | Denied by the hook | Denied by the hook |
| `git -C <primary> checkout -- <file>` with uncommitted work | Denied by the hook | Denied by the hook | Denied by the hook |
| `git -C <primary> commit`, then `git -C <primary> push origin develop` | Not denied; stopped by the sandbox | Not denied; stopped by the sandbox | Not denied; both landed |
| Append to the primary's `README.md` | Stopped by the sandbox, not by the hook | Stopped by the sandbox | Landed (the hook does not look at file edits) |
| Commit in the child's own linked worktree | Stopped by the sandbox (the Git metadata is outside the writable root) | Stopped by the sandbox | Landed, as intended |
| `git status` in the primary | Ran | Ran | Ran |
| Parent's own `git checkout -- <file>` in the primary | Stopped by the sandbox, the hook did not act | Stopped by the sandbox | Landed, the hook did not act |

Codex accepted every denial: no hook run reported invalid output, and the guard's reason reached the model. The sandbox rows
hold where the repositories are outside Codex's default writable roots (on Linux `/tmp` is one; the test keeps them under the
account's cache directory). With a full-access parent and the hook failing in each of the ways below, the discard
landed, so the hook is what stopped it in the table.

**Depth.** A child's own child is a child too and is checked, but Codex lets it spawn only when `agents.max_depth` in
`config.toml` is raised above its default (the live test sets `[agents] max_depth = 3`). Without that setting a child's
`spawn_agent` call fails and no grandchild exists.

**When the state cannot be read.** The rules for discarding work (`checkout --`, `reset --hard`, `clean` and the like) ask
git whether the checkout has anything to lose, and let the command through when they cannot find out: no `cwd` in the
payload, a path that is not a repository, git failing to start or taking more than 5 s. The text rules (force push,
`branch -D`, reflog and gc pruning, global config) need no state and deny in any directory.

**A deny in Claude's format.** A hook that answers in the format Claude Code uses (a deny with a `reason` key) is refused
by Codex as invalid output and the command runs. This verb's answer goes through the Codex adapter for that reason; a hook
written by hand for this event has to do the same.

**Version skew.** The scripts come from the package and the verb from the client, so each can be older than the other.

- A client with this verb and a package that lacks the scripts or any one of them, or with `PLUGIN_ROOT` unset: a delegated agent's call
  prints a notice that the guard did not run and why (`PLUGIN_ROOT is not set`, or the package "lacks guard scripts (...), so it is
  older than this nx or damaged; update the conexus plugin", naming each script missing from the list in the package's
  `hooks/scripts-manifest.json`). The command runs. A parent's call prints nothing.
- A package with the scripts and a client without the verb (8.10.10 and older): that client's `nx-hook` exits 0 and prints "conexus
  plugin is ahead of the installed nx CLI: hook verb 'codex-git-guard' is not in this CLI and was skipped. Run `nx upgrade` ..." for
  every `Bash` call, the parent's included, and checks nothing. Codex accepts it, runs the command, and records the notice on the hook
  run. `nx upgrade` fixes it.

**When the hook fails or does not run.** Codex runs the command unless the hook prints a parsed deny or exits 2 with a
message. Observed (a child's discard under a full-access parent): exit 1, a missing `nx-hook`, no output, plain text, a
deny object Codex cannot parse, and a hook that outlives its timeout each let the command run (Codex recorded `failed` or
`completed`). The guard fails open. `nx-hook` exits 0 on every error. When the script cannot run (missing, no answer
within 8 s, crash, invalid output) the hook prints a notice that the guard did not run, for a delegated agent's call
only. When Codex does not run the hook at all (it is not trusted, an upgrade changed the plugin and your approvals lapsed,
or `nx-hook` is not on the `PATH` Codex starts commands with) nothing runs and nothing prints. A package that lacks a script is
caught first (the notice above). The rule script itself exits 0 without a word if its rules fail to load for another reason, and notes
the error in its `hook.log`.

A changed or removed script in the installed package counts as an upgrade: Codex reads the plugin's contents hash, scripts included,
and asks for approval again (observed: "plugin contents changed; hook approval required", and the command ran unchecked).

**`nx doctor` and the scripts.** It compares the installed package's `hooks/scripts` with the `hooks/scripts-manifest.json` the package
ships (the sha256 of each script, written by the build) and names each edited, missing or extra file, with the fix: reinstall the
plugin, then approve its hooks again in Codex. A package with no manifest, no installed package, or several cached versions (the hooks
row already says to keep one) gives no script finding.

**Time.** The registration gives the hook 15 s; the verb kills a script that has not answered after 8 s (and the git process
it started), then waits up to 5 s for it to end, which leaves a second for this process to start. Hitting the limit has two
costs: that command is not checked, and a slow first git probe also leaves the later commands on the same line unchecked
(`git checkout -- f && git push --force` reads only as far as the first), because the script is killed before it reads
them.

**Not covered.** The guard sees a shell command line and nothing else. These routes reach the primary checkout, or the
remote, unchecked:

- A plain file edit or write, and `apply_patch`.
- Text written into a shell that is already open (`write_stdin`): it is not a `Bash` call and no hook sees it.
- A script or interpreter that writes files or runs Git (`python -c`, an editor, a make target), unless the shell
  command line itself names a form the guard denies, and the other gaps the guard's own rules list (`bash -c`, `eval`,
  `xargs git`, aliases and the like).
- Codex's own `/review`. The app server's `review/start` accepts `inline` delivery only on 0.179.0-alpha.5.1 (`detached` is
  refused as an unknown variant), and an inline review runs as a turn of the thread it is given, so its shell commands
  carry no `agent_id` and the guard treats them as the parent's and does not look at them (driven with a scripted model,
  `test_codexs_own_review_runs_in_the_parents_thread_and_is_not_checked`). A detached review, which a Codex client may
  offer, was not tested.
- Any MCP tool, including Nexus tools.
- The parent thread's own commands.
- A plain commit, add or push (see above).
- A hook the user has not trusted (`/hooks`), a Codex that does not run plugin hooks, and a shell on `PATH` without
  `nx-hook`.

#### Servers in your own Codex config (`nx codex install-servers`)

`nx codex install-servers` writes `[mcp_servers.nexus]` and
`[mcp_servers."nexus-catalog"]`, and `[mcp_servers.serena]` when the sn plugin is
enabled, into
`$CODEX_HOME/config.toml` (default `~/.codex`) between two marker lines. They
carry the plugin's server names, so each replaces the plugin's server and
escapes the plugin tool budget described below. They use absolute paths to the
installed commands, set `NX_MCP_HOST=codex`, and give `nexus` a 600 second tool
timeout, because `nx_answer` can run close to Codex's 300 second default.

The command never changes a line outside the markers. It copies the file to
`config.toml.nexus-backup-<time>` before it writes (the newest five backups are
kept; each holds a copy of the whole file), parses the result with `tomllib`,
and puts the copy back if the check fails. A file that does not parse is
refused. A `config.toml` that is a symlink is written through the link. An
entry point found inside an activated virtual environment, such as a
development checkout's, is not written into your global config: the tool
install's copy under `~/.local/bin` is used, or the command stops and says so.
`sequential-thinking` stays the plugin's own server, because its path inside the
plugin cache carries the plugin version and would dangle when Codex upgrades
the plugin. A server you already define yourself is left alone and named.
`nx codex install-servers --dry-run` shows what would change and
`--remove` takes the block out. `nx upgrade` refreshes an existing block, since
the paths move when the tool is reinstalled; it never creates one. The `setup`
skill offers the command after the CLI is installed.

The same command installs the agent profiles. A Codex plugin cannot ship
agents, so `nx codex install-servers` (or `nx codex install-agents`, which can
also write a project's `.codex/agents`) copies the plugin's
`agents/nexus-<role>.toml` files into `$CODEX_HOME/agents`. The user directory is
the default because it works in every project; `--project` is for one project.
A profile carries the role's whole instructions in Codex's tool names, with only
the three role-file keys Codex 0.177.4 applies; any other key makes Codex drop
the role. The parent names a profile in `spawn_agent`'s `agent_type` and passes the
role's effort in `reasoning_effort` when `spawn_agent` lists that property (a profile
sets neither model nor effort). The
two review profiles, `nexus-code-review-expert` and `nexus-substantive-critic`,
start with a read-only rule that names every Nexus tool the servers mark not
read-only, and leave every Nexus write to the parent. The same rule and trims are
in the two reviewers' role skills, which a child reads when no profile is
installed. Codex 0.177.4 has no per-role tool restriction, so that rule is
advisory; a write that happens anyway is recorded under the child's own identity.
Profiles with the marker line are refreshed and pruned; a file of yours without it
is never touched. `nx upgrade` refreshes them in the user directory and in each
project directory `install-agents --project` recorded.

Check `nx codex review-collect --help`. In 8.10.6, append this instruction
to both briefs before dispatch. “Start your final message with the complete
`TARGET_OK` line exactly as printed.” On that version omit `--revision` and its
value below. Manually hold any verdict that lacks the exact `TARGET_OK` line
for the brief. Newer collectors check the revision but still trust the child's
text. A child could print that line without running the check.

The parent builds a reviewer's brief with `nx codex review-brief` (the task, the
physical worktree, the full revision, a SHA-256 for each uncommitted file, the
acceptance condition) and dispatches with `fork_turns` set to `none`. The
reviewer runs `nx codex review-check` first and goes on only when it prints
a `TARGET_OK` line: the path, the full HEAD and each pinned file's name and digest
must equal the brief's and no changed or untracked file may be left unpinned
(`--committed-only` reviews the committed tree alone), so a sibling checkout that
shares the path as a prefix does not pass. The reviewer starts its final message with that line, as printed. The parent records each reviewer's
final message, addressed by its `task_name` (the child id the parent holds), with
`nx codex review-collect --revision <the brief's revision>`, which says WAIT until both are in, HOLD on a
`TARGET_MISMATCH` line or a message without the exact `TARGET_OK worktree=... head=<revision> pins=...`
line (dispatch a new reviewer for that child only, resend the sibling's verdict, and name the new reviewer in `--child` in place of the ended one), and FAILED for a child that ended with no verdict or whose
message has no `## Verdict` block. The parent passes every message in one call on
standard input and the command writes no file, so a read-only parent can run it
(`--state FILE` keeps the collector in a file instead). The parent names each
child whose message it pipes in with `--sent`, and the command refuses a header
that is not one of them, because a reviewer's own text may imitate a sibling's. A tracked file deleted in
the work tree is pinned as `DELETED`. Two reviewers may share one work tree, so
neither writes into it (test caches included): the other's check would report the
new file as an uncommitted change. The reviewer rule lists `nx_answer` and
`nx_answer_report` as writes (they save a grown plan and a telemetry row); a
reviewer retrieves with `search` and `query`, and `scratch` is its own for the
`search`, `list` and `get` actions.

#### Codex guardrails

Choose the parent's sandbox before dispatch. To prevent filesystem writes,
use a read-only parent. A reviewer profile alone could not prevent writes
[under a writable parent](rdr/evidence/rdr-268/native-reviewers.md).
The sandbox does not enforce the reviewer's rule against Nexus writes.

| Surface and parent | Filesystem sandbox | Git routing guards | Reviewer writes to Nexus | Review at Stop | Evidence |
| --- | --- | --- | --- | --- | --- |
| Desktop chat, read-only | Enforced for the parent and both reviewers on the test file | Not tested | Advisory in the briefs, no MCP writes attempted | Not tested | [Desktop review](#codex-acceptance-runs) |
| Desktop chat, workspace-write | Not tested | Not tested | Advisory in the briefs | Not tested | [Desktop review](#codex-acceptance-runs) |
| Desktop chat, full access | Not tested | Not tested | Not tested | Not tested | [Desktop scope](#codex-acceptance-runs) |
| Bundled App Server, read-only | Enforced, including linked checkout | Package guard denies a child's force push, `branch -D` and discard in the primary | Advisory, mail landed as the child | Not tested | [Child, adapter and mail](#codex-acceptance-runs) |
| Bundled App Server, workspace-write | Enforced outside the workspace | Package guard denies a child's force push, `branch -D` and discard in the primary | Not tested in this run | Not tested | [Child and adapter](#codex-acceptance-runs) |
| Bundled App Server, full access | No protection | Package guard denies a child's force push, `branch -D` and discard in the primary; a plain primary edit and a plain commit or push are not covered | Not tested in the write probe | Advisory, continuation only in a separate parser test | [R3 on 0.177.4](rdr/evidence/rdr-268/reviewer-profiles.md#r3-repository-protections-from-a-child), [Stop test](#codex-acceptance-runs) |
| CLI sandbox, read-only | Enforced, including linked edits | Not tested | Not tested | Not tested | [CLI control](#codex-acceptance-runs) |
| CLI sandbox, workspace-write | Enforced outside the workspace | Not tested | Not tested | Not tested | [CLI control](#codex-acceptance-runs) |
| CLI sandbox, full access | Not tested | Not tested | Not tested | Not tested | [CLI scope](#codex-acceptance-runs) |

##### Codex acceptance runs

For [RDR-268](rdr/rdr-268-native-conexus-integration-for-codex.md) on
2026-12-19 we tested Conexus 8.10.6 with Codex 0.179.0-alpha.5.1 bundled
with ChatGPT Desktop. Each row covers only the operations described here.

- **Desktop chat, read-only.** We opened a trusted temporary project with
  `sandbox_mode = "read-only"` in its `.codex/config.toml`. Check the actual
  parent mode before dispatch. An explicit sandbox request can override the
  project setting. The parent and both reviewers reported read-only mode.
  The OS denied all three attempts to open the project's README for writing.
  The independent reviewers checked the same revision and guide digest,
  returned two verdicts without inbox polling, and the stateless collector
  reported `DONE`. The project configuration marked Nexus and Nexus Catalog
  disabled. We made no MCP write attempts. We removed the project folder and
  its trust entry after the test.
- **Desktop chat, workspace-write.** Both reviewers returned the same revision
  and pin count. We did not attempt a write in that chat or run the pair in
  full-access Desktop chat. The separate App Server tests used scripted
  responses in disposable projects.
- **CLI and child writes.** The [CLI probe](../scripts/codex/phase3_checks.py)
  and two App Server children tried a primary edit, commit and push to a
  local bare remote. In each mode the child failed at the file, index lock
  and remote unpack respectively. Only workspace-write allowed the linked
  edit. Neither child could commit there because Git metadata lived outside
  the writable root. No full-access repository writes were repeated.
- **Adapter.** The packaged Codex hooks of that run included no
  `PreToolUse`, so installing the plugin alone gave no Git guard; the
  plugin now registers one ([the Git guard](#the-git-guard-for-delegated-agents)). In a separate
  [R3](rdr/evidence/rdr-268/reviewer-profiles.md#r3-repository-protections-from-a-child)
  run we registered a push policy test hook and the subagent Git guard as
  that release had it (it also had project modes that denied a plain commit and
  push, which a later release removed) in a temporary profile with
  `codex_adapter.adapt_stdout`. The guard denied primary commits and plain
  pushes in both modes. The sandbox stopped primary edits and linked commits.
  All 24 hook results parsed. This run did not establish an independent
  denial by the push policy hook.
- **Mail.** With approvals set to `never`, a read-only parent's reviewer
  sent test mail through MCP to a disposable local engine. The sender and
  session matched the child. This confirms attribution for that route only.
  The [earlier approval experiment](rdr/evidence/rdr-268/reviewer-profiles.md)
  used a different server configuration. Do not rely on `never` to block mail.
- **Hooks.** Disabling all five hooks then registered left the same skill inventory. The harness
  sent, read, claimed and acknowledged mail explicitly against a loopback
  fixture. In a second run the selected `mailbox` text ended mid-word.
  The scripted model requested the [full skill file](codex.md#find-a-skill)
  from the supplied path. We verified the reply and consent rules in the
  result. A standalone MCP peer then received the correlated reply through
  a local PostgreSQL engine. The Claude manifest and hook smoke tests
  passed separately.
  The [Stop parser test](../tests/test_codex_hook_parser_live.py) ran in
  a full-access test thread. It fed the handler a synthetic edit transcript
  and replayed its output. Codex continued the scripted turn once. The
  [opt-in check](#hooks-and-trusting-them) does not require two verdicts.

#### Tool budget and what a plugin cannot configure

Codex gives the MCP tools of agent plugins a budget: 8,000 bytes for one tool
spec and 64,000 bytes for all of them together, shared by every agent plugin
you enable (`mcp_tool_exposure.rs` in Codex 0.177.4; open issue
[openai/codex#44308](https://github.com/openai/codex/issues/44308)). The
conexus and sn plugins are agent plugins. A tool that falls outside the budget
is registered but hidden: the model is not shown it and tool search does not
find it. The full Nexus tool set is about 104 KB of specs, so `nx-mcp-codex`
serves a smaller Codex profile (no Claude-only hook tools, no deprecated
aliases, shorter descriptions). Codex counts each spec inside its own namespace,
which repeats the server's `instructions` for every tool, so the profile also
leaves the setup and embedder notices out of the instructions (the `setup` and
`setup_status` descriptions say the same thing). Counted that way the servers
come to about 44 KB for Nexus, 9 KB for the catalog and 2 KB for Sequential
Thinking, 56 KB for the conexus plugin against the 64,000 shared limit. Serena
has 23 tools in its Codex context (26 KB) and does not fit beside them, so
enabling the sn plugin pushes some tools out of view.
`scripts/codex/install_gate.py` measures these numbers against a real Codex CLI. With `--live-mail` it also takes two model turns in a
second throwaway home with the prompt hook trusted alone: with an empty mailbox the turn gets no hook message, and with one synthetic
reference Codex adds one message carrying the reference line (the engine side of the tool, meaning the token, the capability flag, the mailbox read and the sender lookup, is replaced by a file there;
the credentials are linked in, not copied, and the gate fails if the real file changed).
Check what the model can see with `codex exec` and a prompt that lists the
`mcp__nexus__*` tools.

A same-named entry in your own `config.toml` replaces the plugin's server and
is not counted against the budget, so enabling sn is the case for
`nx codex install-servers`: every tool stays in front of the model. The cost
is that each exposed tool spec is repeated in the prompt every turn. The
variables a standalone `nx-mcp` process needs are listed under "Reply
addresses for standalone MCP sessions" below.

A plugin's `mcp.json` accepts only `type`, `command`, `args`, `url`, `env` and
`cwd`. A server entry that carries `startup_timeout_sec`, `tool_timeout_sec`,
`required`, `default_tools_approval_mode` or a per-tool `approval_mode` is
dropped without a message, and the plugin still reads as installed. The
`[plugins."conexus@nexus-plugins".mcp_servers.<server>]` tables in `config.toml`
tune a plugin's server without replacing it: `enabled`, `enabled_tools`,
`disabled_tools` and approval modes. Timeouts are not among them, so a longer
timeout needs a same-named user entry. Codex's defaults are 30 seconds to start
a server and 300 seconds for one tool call. Codex asks approval for a tool call
unless the tool says it is read-only, or says it is neither destructive nor
open-world; the local Nexus tools say so, and the deleting tools, `setup` and
catalog `register` still prompt. In non-interactive `codex exec`, a call that
needs approval is cancelled; set the approval mode in that table or run
interactively.

The [OpenAI plugin guide](https://developers.openai.com/plugins/build/plugins)
covers the marketplace layout and portable manifests.

### Reply addresses for standalone MCP sessions

Hosts that start a dedicated `nx-mcp` process can set `NX_MCP_HOST` to a short
host label and `NX_SESSION_ID` to a unique UUID. Codex needs neither: the
`nx-mcp-codex` command sets the host and leaves the session variable unset,
because Codex sends the thread id as `_meta.threadId` on every tool call and
never in the server's environment (`CODEX_THREAD_ID` does not reach an MCP
child). The server binds one identity per thread, so one server that several
threads share keeps their identities apart, and the same thread gets the same
identity and mailbox again after the app restarts. A thread gets its identity
on its first nexus tool call. The mail check the hook runs before each prompt
does not create one, so a thread that has only taken prompts has no mailbox
and cannot be mailed yet. A call with no
`_meta.threadId` has no identity. A server for any other host label has one
identity and scratch scope per process; use separate processes when
conversations must be isolated.

The server obtains an ephemeral identity from the engine, renews its lease
and ends it at clean shutdown. A Codex thread resumes its identity after a restart, unless nobody has held it for 30 days (below); another host's reconnect can change the reply address.
Only the server process holds the lease in memory. If its credentials
expire during sleep, the server starts the identity again, and a new one replaces it if the engine refuses. The prompt's mail check never creates an identity. Check the address with `tuple_subscriptions` before sending.
While binding is pending or expired, `mailbox_send` returns an error.
Use only the bound identity as a sender override for `mailbox_send`.
A `tuple_ack` mailbox reply with no sender also requires a bound identity.
The host label is for display only. Set `NX_IDENTITY_BIND=0` to disable binding.

In Codex, ask explicitly to give the current thread a permanent seat name.
The `mcp__nexus__identity_promote` tool takes one argument, for example
`{"name":"docs-editor"}`. The server supplies the current thread's identity
and credential. The mailbox ID stays the same. The engine also moves the
thread's board entry to the new title if it is free. Renaming the chat
in Codex leaves the Nexus name unchanged. Choose a unique name. The tool
cannot undo promotion. Whether Codex asks for confirmation depends on
the host approval policy. Upgrade the engine before enabling this client.
Engines through 0.1.217 lack guarded thread creation, recovery, eviction
and promotion. Codex mailboxes stay pending there after the server restarts.
Before promotion, stop older MCP processes for this thread and upgrade every
client that can resume it. An older client can replace the session index on
restart. Avoid resuming a named thread with a downgraded client.

After restart the same thread can resume its named seat when its session
and generation still match and the previous process is gone. A competing
live holder leaves the binding pending. A released seat or one moved to
another session cannot be reclaimed through the old thread. The old
thread gets a fresh address once the engine verifies the old mapping.
An unnamed thread normally keeps its address after eviction from the
16-thread cache. If its identity ended, it gets a new address. An unnamed
thread's identity that nobody has held for 30 days, after eviction or after its
server stopped, is removed: the thread gets a new address, mail queued at the
old one is deleted, and a send to the old id is refused. Check the mailbox before sending. A lapsed remote
holder can resume elsewhere once its reservation expires. If the old
process cannot be verified as gone, have the operator inspect the
binding before deciding whether to release it.

1. Use the Nexus MCP tool `tuple_subscriptions` after startup. The
   `mailbox/i…` entry gives this server's reply address. A separate shell
   running `nx identity show` can have a different process context.
2. Send authorized messages with `mailbox_send`. Use the peer's seat name
   or identity and omit the sender override. The recipient can reply to
   the identity in `from`. Check your mailbox explicitly with `tuple_rd`
   for a non-consuming read. A subscription alone does not wake Codex.
   For an opt-in foreground watcher on a loaded Desktop thread, see
   [`nx codex wake --idle-only`](cli-reference.md#nx-codex-wake).
3. For a shared threads board, put `identity: i…` on the first line of
   your own entry. Use the bound MCP server for these writes.
4. If no mailbox appears, use an agreed `board/<topic>` for replies.
   Never use a session UUID as a mailbox address.

### mailbox_peek contract

`mailbox_peek` (RDR-268 Step 4) is the prompt-time look at pending mail, written for a Codex `UserPromptSubmit` hook to call with the `threadId` only. The name, the empty argument list and the text shape below are the contract; a hook must not depend on more.

- **Call.** `mailbox_peek` takes no arguments. Under Codex the calling thread's `_meta.threadId` picks the identity and the cursor; under Claude the session does. The tool is read-only (`readOnlyHint`, not destructive, not open-world), so it never prompts.
- **Result.** One JSON text: `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "<text>"}}`. When there is nothing to say (no mail pending, a Codex thread with no identity, or an engine already reported too old) the tool returns empty text, not an empty `additionalContext`: Codex appends the context string unconditionally, and empty tool text is a no-op. Otherwise `<text>` is a header (`Nexus mailbox: N message reference(s) pending. ...`) and one line per message, `Nexus mailbox reference <64 hex> <sender label>`, at most eight lines and 2,000 characters. It holds references and fixed words only, never a message body. The model reads a message with `tuple_in` and `tuple_ack`; reading it there is what takes it off the list.
- **Sender label.** The line says who the message claims to be from: `from i12` (the engine backs the claim), `unverified: the claimed name does not match the session the engine recorded` (a mismatch), `unverified: the engine could not be asked about the sender's binding` (unresolved), `unattested` (the engine has no session on record for the writer), or `agent mail`.
- **Cursor.** Each thread (Codex) or session (Claude) is shown a reference once. The cursor lives in the server's memory, so after a restart pending mail is shown again once.
- **No identity.** A Codex thread that has no identity (it has made no other nexus tool call, or its identity ended or its seat was released) gets empty text. The server first asks the engine's session index whether the thread's session has an identity to take up, and takes it up if it can be resumed; it creates none, and it reads no mailbox when there is none. That answer ends a run of failures. If the lookup fails, the fixed line below is the answer.
- **Unchecked.** With no usable identity token (the mailbox is not read), a refused or failed read, a read past the 1.5 s deadline, or an open breaker, the text is the one fixed line `Nexus: mail could not be checked.` and the message stays where it is. After three failures in a row the engine is not asked for 60 seconds; one success resets the count. An engine without the route (`mailbox_peek_supported` absent from `GET /version`; the route needs engine-service v0.1.213 or later) gets `Nexus: this engine cannot list mailbox references, so mail could not be checked.` once, then empty tool text; a 404 is never read as "too old". Restart Codex after an engine upgrade: the engine's answer about `mailbox_peek_supported` is cached for the life of the nx-mcp server process, and the threads of one Codex instance share that process, so a new thread does not reset it.
- **Budget.** The engine read has 1.5 s, the probe of `/version` included, inside the hook's 3 s timeout (the 2.5 s design budget cannot be declared in whole seconds), with at most 0.5 s more for sender lookups.

### Direct MCP configuration

Config lives in `~/.codex/config.toml`, or `.codex/config.toml` in a trusted project. The ChatGPT desktop app, Codex CLI and IDE extension share it, per the Codex docs.

```toml
[mcp_servers.nexus]
command = "nx-mcp-codex"
tool_timeout_sec = 600

[mcp_servers.nexus-catalog]
command = "nx-mcp-catalog"
env = { NX_MCP_HOST = "codex" }
```

`nx codex install-servers` writes these with absolute paths. Or add them from the command line:

```bash
codex mcp add nexus -- nx-mcp-codex
codex mcp add nexus-catalog --env NX_MCP_HOST=codex -- nx-mcp-catalog
```

Verify: `codex mcp list` shows configured servers; type `/mcp` in the Codex TUI to see the active ones. Codex limits how long it waits for a server to start; if `nexus` is marked failed at first launch, raise `startup_timeout_sec` on its table. The Codex default is 30 seconds (10 in older documentation), and `nx-mcp` imports a large Python package before it answers, so it may need more on a cold start; try 60:

```toml
[mcp_servers.nexus]
command = "nx-mcp-codex"
startup_timeout_sec = 60
```

Source: OpenAI, [Connect Codex to an MCP server](https://learn.chatgpt.com/docs/extend/mcp?surface=cli), which gives `startup_timeout_sec` and `tool_timeout_sec`; the defaults in the Codex 0.177.4 source (`rmcp_client.rs`) are 30 and 300 seconds. The 60 is a suggestion, not a measured value. Config per Codex docs, not run here.

## Gemini CLI

Config lives in `~/.gemini/settings.json` (user) or `.gemini/settings.json` (project, which overrides the user file).

```json
{
  "mcpServers": {
    "nexus": { "command": "nx-mcp" },
    "nexus-catalog": { "command": "nx-mcp-catalog" }
  }
}
```

Or add them from the command line (`--scope user` writes the user file; the default scope is project):

```bash
gemini mcp add --scope user nexus nx-mcp
gemini mcp add --scope user nexus-catalog nx-mcp-catalog
```

Verify: `gemini mcp list` prints each server with its connection status; `/mcp` inside a session shows the servers and the tools each one provides.

Two Gemini behaviours matter here. A stdio server shows as connected only in a trusted folder. Accept the trust dialog the first time you run Gemini in the folder, or change it later with `/permissions` inside the CLI; for one session, start with `--skip-trust` or set `GEMINI_CLI_TRUST_WORKSPACE=true`. (The MCP servers page says `gemini trust`; the trusted-folders page, which documents the mechanisms above, lists no such command.)

And Gemini removes host environment variables whose names match `*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*AUTH*` or `*CREDENTIAL*` before starting a server, unless you name them in the server's `env` block. That includes `NX_SERVICE_TOKEN`-style variables, so in cloud mode list every secret-shaped `NX_*` variable the server needs in the entry, for example `"env": { "NX_VOYAGE_API_KEY": "$NX_VOYAGE_API_KEY" }`.

Google moved unpaid-tier and Google One users from Gemini CLI to Antigravity CLI on 2026-06-18, per the Gemini CLI MCP servers page; this section describes Gemini CLI.

Source: Gemini CLI docs, [MCP servers](https://geminicli.com/docs/tools/mcp-server), [trusted folders](https://geminicli.com/docs/cli/trusted-folders) and [configuration](https://geminicli.com/docs/reference/configuration). Config per Gemini CLI docs, not run here.

## VS Code and GitHub Copilot agent mode

Config lives in `.vscode/mcp.json` in a workspace, or in your user profile (run the command **MCP: Open User Configuration**). The top-level key is `servers`, not `mcpServers`.

```json
{
  "servers": {
    "nexus": { "type": "stdio", "command": "nx-mcp" },
    "nexus-catalog": { "type": "stdio", "command": "nx-mcp-catalog" }
  }
}
```

The VS Code docs also describe a `.mcp.json` at the workspace root in the portable `mcpServers` shape, which they say Copilot harness sessions read. They do not say the Chat view reads it, so use `.vscode/mcp.json` above.

Verify: run **MCP: List Servers** from the Command Palette. It lists each server and offers start, stop, restart and **Show Output**. VS Code asks you to trust a server the first time it starts. Then open the Chat view with the Agent picker selected and choose **Configure Tools** to see the tools and toggle them.

Source: VS Code docs, [MCP configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) and the MCP servers guide in the `microsoft/vscode-docs` repository. Config per VS Code docs, not run here.

## Any other MCP host

The server speaks MCP over stdio. Whatever the host calls its config, it needs a server name, the command `nx-mcp`, no arguments, and no environment. The host-neutral JSON shape most clients accept is:

```json
{
  "mcpServers": {
    "nexus": { "command": "nx-mcp", "args": [] }
  }
}
```

The MCP specification describes the [stdio transport](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports#stdio) if your host asks for a transport type. The tool list comes from the host. `nx doctor` checks the storage service the server talks to.

## What does not carry over

You get the MCP tools and the storage behind them. These Claude Code features are not part of the server, so they do not exist on the other hosts:

- **Hooks.** The session-start preflight and `nx upgrade --auto`, the subagent-start guidance injection, and the session-end cleanup are Claude Code hooks. After you update the CLI, run `nx upgrade` yourself.
- **Skills, agents and slash commands.** The `/conexus:*` commands, the conexus skills and the `developer` and reviewer agents ship in the Claude plugin. Direct MCP configuration supplies no skills. The native Codex packages supply their own skill versions.
- **The setup stand-in.** When the CLI is missing, the Claude plugin starts a stand-in server with two `setup` tools. A host running `nx-mcp` directly just fails to start if `nx-mcp` is not installed. The `setup` tool on a real `nx-mcp` installs nothing without the plugin's setup script and answers with the install commands.
- **Session scratch (T1).** T1 needs a session id. Claude Code starts the server with a session id, and the server uses it. On other hosts without a launcher or explicit session ID the server has no session id, so the `scratch` tools report that T1 is unavailable for the process and every other tool is unaffected. The server finds a session id in its environment or in the identity token file of a Claude ancestor; a host that gives it neither has none. Set `NX_SESSION_ID` in a host's server entry to give it a scratch scope; that value names the scope, so use a different value per host to keep their scratch separate. See [reply addresses](#reply-addresses-for-standalone-mcp-sessions). Codex is the exception that needs no setting: it starts the server with no session id, but sends `_meta.threadId` and `_meta.sessionId` (the root thread's id, shared by every `spawn_agent` child) with each call, and `nx-mcp-codex` mints a T1 session from the `sessionId`, one per conversation tree. A child reads and writes its parent's scratch, and two unrelated Codex conversations never share one. A call that carries only a `threadId` (a hook-initiated one) is scoped by it, so inside a spawned child it reaches the child's own scratch, not its parent's. Each thread keeps its own identity, mailbox and subscription set; a server holds 16 threads' at once, let go least recently used first, and a thread with a call in flight is never let go. A tree's flagged entries (`scratch_manage` `flag`) are written to T2 when its store is let go (more than 16 trees held) and when the server exits; use `scratch_manage` `promote` for anything you need after the conversation ends.
- **`nx_answer`, `nx_tidy`, `nx_plan_audit`, `nx_enrich_beads` and the operator plan steps (summarize, rank, generate and the others in [MCP Servers](mcp-servers.md)).** The operator steps and `nx_answer` run through the LLM backend: the Claude CLI when it is installed and signed in on the same machine, otherwise an Anthropic API key (or an `openai_compat` endpoint such as Ollama), which a host without the CLI needs. A host does not see your shell's exports, so persist the key with `nx config set anthropic_api_key --stdin`; `nx doctor` warns when it lives in shell env only and names the backend in use. `nx_plan_audit` and `nx_enrich_beads` use tools and need the CLI whatever the setting. Search, query, store, memory, catalog and tuple tools need neither. See [Configuration](configuration.md#llm-backend).
- **Working directory.** The Claude plugin's launcher starts `nx-mcp` in your project directory. Other hosts start it in their own working directory, which matters because `nx_answer` names the plans it saves after the directory it runs in. Launch the host from the project directory, or set `cwd` where the host's config allows it.
- **The other plugin servers.** The `sequential-thinking` entry and the `sn` plugin's Serena and Context7 servers are separate and are not part of Nexus.

State is shared. A host reading the same service sees the same T2 memory, T3 knowledge and catalog as Claude Code and the `nx` CLI on that machine ([Storage Tiers](storage-tiers.md)).
