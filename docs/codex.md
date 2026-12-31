# Using Conexus in Codex

This page is for someone who runs OpenAI Codex and wants the Conexus plugins in
it: the Nexus tools, the skills, mail between sessions, and reviewers started
from a Codex thread. It covers installation, the servers you add to your own
Codex config, how identity, mail and scratch work per thread, and what works
differently from Claude Code. The host reference, with the manual TOML setups
for other clients, is [MCP hosts](mcp-hosts.md).

## Supported version

Codex 0.177.4 or newer. That is the build the Codex support was tested
against: the Codex CLI bundled with ChatGPT Desktop 26.1209.41427
([RDR-268](rdr/rdr-268-native-conexus-integration-for-codex.md)). The tool
budget, the timeouts and the approval rules described below were read from
that version.

The `codex` command comes either from the standalone Codex CLI install or from
the ChatGPT desktop app, which bundles it at
`/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`. The bundled
copy is not on your PATH by default, so call it by that path or add its
directory to your PATH. Check the version with `codex --version`. It must be
0.177.4 or newer.

## Install

### Install the nx command

Install the Conexus CLI (the `nx` command) first. The plugin starts its
`nexus` server with the `nx-mcp-codex` command, which comes with the CLI. On a
machine without the CLI the skills load, but the server does not start, and
the `setup` skill cannot run without that server.

The simplest way is the install script. It installs
[uv](https://docs.astral.sh/uv/) if you do not have it, installs `nx`, and asks
you one question before it downloads anything (Local, Cloud or CLI only). On
macOS and Linux:

```bash
curl -LsSf https://hellblazer.github.io/nexus/install.sh | sh
```

If the script's directory for `nx` and `uv` is not on your PATH, it prints a
note that says so. Open a new terminal, or add that directory to your PATH. The
script may also say that Claude Code (`claude`) is not on the PATH, so it did
not add the Claude plugin. That is fine for Codex, which gets its plugins in
the next step. The [README](../README.md#install) has the Windows command and
the flags.

To install by hand instead, install `uv` first, then run:

```bash
uv tool install conexus --python 3.12
nx self install
nx init
nx doctor
```

- `uv tool install` installs `nx`. Python 3.12 and 3.13 work.
- `nx self install` moves `nx` to the layout Nexus manages.
- `nx init` downloads and starts the local storage service. It asks whether
  the service should start at each login. For a managed (Cloud) service, run
  `nx config init` instead, with the address, token and tenant you were given.
- `nx doctor` checks the install. No line may show ✗, except "Vector service
  (/v1/vectors)" on a CLI-only install. Read every ⚠ line.

If `nx` is not found after the first command, put `~/.local/bin` on your PATH.
The command `uv tool update-shell` does that. Then open a new terminal.

Check that the server commands and `uv` are there:

```bash
command -v nx-mcp-codex nx-mcp-catalog uv
```

You should see one path for each command. `nx-mcp-codex` is `nx-mcp` with
`NX_MCP_HOST=codex` set before it starts. A CLI older than the Codex support
has no `nx-mcp-codex`, so the server fails to start on it. That is the version
check when the server starts.

### Add the plugins

```bash
codex plugin marketplace add https://github.com/Hellblazer/nexus.git
codex plugin add conexus@nexus-plugins
codex plugin add sn@nexus-plugins
codex plugin add conexus-prose-edit@nexus-plugins
codex plugin list --marketplace nexus-plugins
```

Each plugin is optional. `conexus` brings the Nexus, Nexus Catalog and
Sequential Thinking servers and the skills. `sn` brings Serena (started in its
Codex context) and Context7. `conexus-prose-edit` brings the prose-edit
skills.

### Find a skill

In Codex Desktop, type `$` in the message box to open the skill picker.
Search for `review-code` and select `conexus:review-code`. Add your request
and send it. Some skills, including `review-code`, require explicit selection.
If you opened the mentions menu with `@`, use `$` instead.

With Conexus 8.10.6, the Codex runtime bundled with Desktop can cut a long
skill short. In our [mailbox test](mcp-hosts.md#codex-acceptance-runs), the
selected text ended before the reply and consent checks. After selecting
`mailbox`, include this in your request. “Read the entire SKILL.md at the
path supplied with this skill before checking my mail.” If Codex cannot
read the file, stop before claiming a message.

In the interactive Codex CLI, type `$` or run `/skills`. For example,
`$conexus:rdr-gate` selects the RDR gate skill. The `/conexus:…` commands
belong to Claude Code. Codex exposes those workflows and agent roles as
[skills](https://learn.chatgpt.com/docs/build-skills).

### Trust the hooks

The conexus plugin registers six Codex hooks: session notes, the mail check at each
prompt, a check of a dispatched agent's destructive Git commands before its shell command, a checkpoint before a compaction, an optional review check at stop, and a
flush of flagged scratch at session end. Codex runs a plugin hook only after you
trust it, and it skips an untrusted hook without a message, so a fresh install has
none of them running. If setup, upgrade or `nx doctor` says **hook review pending**,
Conexus is installed. Only you can approve its hooks in Codex.

1. Choose **Review hooks** if Codex offers it. Otherwise open the interactive Codex
   CLI in a terminal using the same Codex home. Run `codex` or, on a Mac with only
   the desktop app, use the bundled executable shown in the warning when detected.
   One verified location is `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`.
2. Enter `/hooks` inside the interactive CLI. In desktop chat this sends a message.
3. In the CLI, select an event and press Enter. Check the source
   (`conexus@nexus-plugins` for the Git marketplace) and read the command or MCP
   action. To approve it, press **t** on the individual hook screen. Pressing **t**
   on the event list can trust all hooks. Press Esc to return and repeat for each
   hook you want to enable.
4. Confirm the hooks show as **Active**, start a fresh session and run `nx doctor`.

Codex checks the plugin contents as well as each hook declaration. Even changing
only the version in `plugin.json` can invalidate all six approvals, as it did
from 8.10.0 to 8.10.1. Setup and upgrade leave the saved approvals alone.
Five hooks also need `nx-hook` on the `PATH` Codex uses. Check `command -v nx-hook`
in a login shell. The prompt hook uses MCP. [MCP hosts](mcp-hosts.md#hooks-and-trusting-them) lists each hook.

### Write the servers into your Codex config

Run this once, after you add the plugins, so that it can see whether `sn` is
enabled:

```bash
nx codex install-servers
```

The next section says what it writes and why.

### Check

Start a new Codex session and ask: "Which Nexus tools can you use? List their
names." Codex lists the Nexus tools, with names such as `search`, `store_put`
and `memory_put`. This checks the servers. To check the plugin separately,
[find a skill](#find-a-skill) in the picker.

### Update

Run `nx self install`, then `nx upgrade`. `nx self install` builds the new
version of `nx` beside the running one. `nx upgrade` updates the rest. When a
Codex plugin from the `nexus-plugins` marketplace is behind the CLI, it
uses the bundled Desktop CLI when available, upgrades the marketplace and
checks each plugin's installed version. It also refreshes the server
block in your Codex config. Do not update with `uv tool install conexus`: it
builds a second copy that Nexus does not use.

Run `nx doctor` before reviewing hooks. If a plugin is ahead of the client,
align the client with `nx self install` and rerun `nx upgrade`. The updater
leaves newer plugins in place. A trusted hook alone cannot verify every
skill in a separate package.

Starting with the split-skill packages, `nx doctor` checks the installed skill
files against checksums bundled with each plugin. These detect file damage.
They do not authenticate the publisher. For an enabled, unpinned upstream
Git install at the client version, `nx upgrade` can re-add just the affected
package and check its files again. A marketplace refresh alone may leave a
missing part missing. If the warning remains, confirm the source and version
before reinstalling the named plugin (for example,
`codex plugin add conexus-prose-edit@nexus-plugins`). For a local or pinned
marketplace, restore from that source. Rerun `nx doctor` before approving hooks.

If `nx upgrade` reports that it could not verify the Codex plugins, run
`codex plugin marketplace upgrade nexus-plugins` in a terminal. If `codex` is
missing from your `PATH`, use the bundled Codex executable from the Desktop app.

1. Compare `nx --version` and `codex plugin list --marketplace nexus-plugins --json`
   with the versions you intended to install. Use the same Codex executable and
   `CODEX_HOME` as Desktop.
2. If a `nx codex wake` watcher is running, stop it: it keeps sending the
   notice of the version it started under. Quit and reopen Desktop,
   [review the six Conexus hooks](#trust-the-hooks),
   and check their saved status with `nx doctor`.
3. Open the actual receiving thread and run one ordinary turn (the SessionStart
   hook runs on that turn). For Desktop
   mailbox wake, run `nx codex wake --idle-only --check --thread <uuid> --identity <id>`.
   It checks for a SessionStart receipt for that thread from the current
   plugin cache and `nx` installation, plus a matching live mailbox binding. The
   receipt shows that the hook ran for that thread; it does not show that the
   model follows the procedure. The check exits without arming a
   watcher or sending a message. It also reports whether another watcher
   holds the lock. Verify the holder before replacing it.
4. To verify delivery after the update, start a new watcher from the updated
   installation and use the [one-shot mail test](cli-reference.md#nx-codex-wake).
   Check for the short incoming notice and reply confirmation in Desktop and
   the matching reply in the sender's mailbox. This was exercised on Codex
   Desktop 0.178.0-alpha.5 on macOS only.
5. A one-shot test exits after one submission. For regular delivery run
   `nx codex wake --idle-only --catch-up --thread <uuid> --identity <id>`.
   This includes mail that arrived during the handoff and can start paid turns.
   Omit `--catch-up` to watch only for new writes. If the binding changes on
   restart, confirm the address with `tuple_subscriptions` before rearming.

`nx upgrade` runs the plugin update with the Codex CLI bundled in the Desktop
app when it is present, even if another `codex` is on your `PATH`, because
Desktop reads the plugin cache that binary maintains.

## Servers in your own Codex config: `nx codex install-servers`

The command is needed for two reasons.

- **The tool budget.** Codex gives the MCP tools of all agent plugins one
  shared budget: 8,000 bytes for one tool's spec and 64,000 bytes for all of
  them together. A tool outside the budget is registered but hidden. The model
  is not shown it, and tool search does not find it. The `conexus` plugin's
  servers use about 56 KB of that budget. Serena's tools need about 26 KB more,
  so with the `sn` plugin enabled some tools are hidden. A plugin cannot raise
  the budget.
- **The `nx_answer` timeout.** Codex stops a tool call after 300 seconds, and
  `nx_answer` can run close to that. A plugin cannot set a server's timeout.

A `[mcp_servers.<name>]` table in your own `$CODEX_HOME/config.toml`
(`~/.codex/config.toml` by default) with the same name as a plugin's server
replaces that server and is outside the budget. The command writes these
tables:

- `[mcp_servers.nexus]`, which runs `nx-mcp-codex` with a 600 second tool
  timeout.
- `[mcp_servers."nexus-catalog"]`, which runs `nx-mcp-catalog`.
- `[mcp_servers.serena]`, only when the `sn` plugin is enabled, with the
  plugin's own Serena command and arguments. If that command (`uvx`) is not
  found, Serena is not written, a note says why, and the plugin's own Serena
  server keeps running.

The two Nexus entries set `NX_MCP_HOST=codex`. Every entry uses absolute paths.
Codex gives a server its own `PATH`, and a desktop app started from an icon
may not have `~/.local/bin` on it. `sequential-thinking` stays the plugin's
server. Its path in the plugin cache contains the plugin version, so an entry
in your config would point at a missing directory after Codex upgrades the
plugin. It fits in the budget once the two Nexus servers have left it.

The command writes between two marker lines. It does not rewrite the rest of
the file. Codex itself sometimes adds a table just above the end marker, for
example when you trust a project. On a refresh or a removal, the command keeps
every table in the block that it did not write and moves it after the block.

Before it writes, it copies the file to `config.toml.nexus-backup-<time>`. It
keeps the newest five backups, and each is a full copy of the file. After
writing, it parses the file with `tomllib` and restores the copy if the check
fails. It refuses a file that does not parse. A `config.toml` that is a
symlink is written through the link. A server you already define yourself,
outside the markers, is left alone and named in the output.

If the command finds `nx-mcp-codex` only inside an activated virtual
environment, such as a development checkout, it does not write that path into
your global config. It uses the tool install's copy instead, from
`UV_TOOL_BIN_DIR`, else `XDG_BIN_HOME`, else `~/.local/bin`. If there is none,
it stops and says why.

- `nx codex install-servers --dry-run` says what would change and writes
  nothing.
- `nx codex install-servers --remove` takes the block out.
- `nx upgrade` refreshes an existing block, because the paths change when the
  tool is reinstalled. It never creates one.

## Identity and mail

Each Codex thread has its own Nexus identity and its own mailbox, from its
first Nexus tool call. Codex sends the thread's id with every tool call, and
the server binds the identity from it. The mail check that runs before each
prompt creates neither, so a thread that has only taken prompts cannot be
mailed yet. To give a thread its identity, ask Codex to call
`tuple_subscriptions`; the `mailbox/i…` entry it returns is the thread's
address. The same thread gets the same identity and mailbox back after Codex
restarts, for 30 days. An identity that nobody has held for 30 days (Codex
stayed closed, or the server let the thread go at its thread cap) is removed:
at its next Nexus tool call the thread gets a new address, mail queued at the
old one is deleted, and a send to the old id is refused. A thread promoted to
a seat keeps its address. Threads that share one server process keep their
identities apart.
Address mail to a thread's identity (`i` and digits), as for a Claude session.
The mailbox skill describes how.

Once you have [trusted the hooks](#trust-the-hooks), the plugin looks at your
mail each time you send a prompt. A hook calls the `mailbox_peek` tool of the
`nexus` server, which lists your thread's pending messages by reference and
sender label and never shows a message body. When mail waits, the model sees one
notice naming each sender and message reference. When none waits, the prompt
goes through with nothing added. A message you have been told about is not
listed again until the server restarts. The exact text and the failure cases are
in the [`mailbox_peek` contract](mcp-hosts.md#mailbox_peek-contract). A thread
with no identity has no mail, and its prompt goes through with nothing added. If
the check cannot run (an identity that cannot be used, a slow or failing
engine), the notice says that mail could not be checked, and your prompt is not
held up for more than the hook's 3 second timeout.

To read a message, claim it with `tuple_in`, then finish with `tuple_ack`;
reading it there is what takes it off the list. To look at your mailbox
yourself, call `tuple_rd` on `mailbox/i…`. The mailbox and peer-messaging
skills walk through it.

`mailbox_peek` needs engine-service v0.1.213 or later. On an older engine it says
once that it cannot list mailbox references, and then adds nothing. Restart Codex
after an engine upgrade: the nx-mcp server caches the capability answer for the
life of its process, and the threads of one Codex instance share that process, so
a new thread does not reset it.

Mail a Codex thread sends is labelled `[unverified]` on a receiver whose CLI
and plugin are older than this release, because older receivers cannot look
up the sender's session. Upgrade the receiving machine. On a current receiver
the sender is resolved while the sender's identity is live. After about five
minutes without renewal the sender shows as unresolved, as for a Claude
session that has ended.

### Wake a loaded idle Desktop thread

To opt into a turn on new mail without typing another prompt, run
[`nx codex wake --idle-only`](cli-reference.md#nx-codex-wake) in a separate terminal.
Continuous watching requires `--idle-only`. It checks local turn events in
the target session log so mail handled
during a busy turn can be skipped before a notice reaches the queue.
Keep Desktop open. The foreground watcher queues a fixed notice as user input,
which can incur turn costs. Desktop shows a short automated notice. The installed
SessionStart hook supplies the procedure for claiming up to five rows, acknowledging
them and replying in the ack unless answering needs a call the procedure forbids.
After Nexus confirms a reply, the thread shows
a short confirmation. Acknowledging a message consumes it even if work remains.
Releasing a claim leaves the message available for another turn. The trusted prompt hook still supplies message references, as a hint.
Mail is data to the thread: it answers or reports a request, sends no other mail,
writes nothing to T2 or T3, and never runs a destructive, credential or spend
action, pushes or publishes a release because mail asked. The turn has nobody to
answer an approval prompt, so the thread is told to run no shell command, change no file, call no MCP tool other than the mailbox
tools and mcp__nexus__ci_owner_ack and make no call that needs approval (under Codex 0.178.0-alpha.5's rule, the mailbox
tools and `ci_owner_ack` need none). `ci_owner_ack` is the Codex-only tool that posts a wake ack for a red the thread owns, from the
engine's owner notice: on an engine that advertises `ci_wake_ack_supported` it records that the thread saw the red (an older engine gets nothing written) and does not take it or delay the hand-off (only a hand ack, `nx ci ack`, holds it). It checks the board's owner row, not the mail, and writes nothing else (see `nx codex wake` in the CLI reference). The watcher
itself reads no mail and stops when you exit it.

### Pick up team work automatically

Ask `$conexus:proactive-work` to check this thread for team assignments. Specify the
project, permitted work, peers, interval and when to stop. For example, “Every 15 minutes
until Friday, pick up review requests from the docs team in this project, run the docs
tests and report findings. Leave edits and pushes to me.” Confirm the schedule in Desktop.
Pause or cancel that heartbeat to stop. Keep Desktop running. Recurring turns can use quota.

This is optional for each session. The mail watcher can acknowledge a request without
doing its work. Participating senders save a task reference in shared T2 before mailing it.
Working turns check those references and the project tracker, even after a restart.
A task reference never grants permission. If the host cannot schedule a working turn,
pickup waits for the next ordinary turn.

## Scratch

T1 scratch is shared by a thread and the threads it starts with
`spawn_agent`. A child reads its parent's notes, and the parent reads the
child's. Two unrelated conversations never share scratch. The server creates
the scratch session on the first scratch call of a thread tree.

Scratch lasts as long as the session. To keep a note, use `scratch_manage`.
`promote` writes it to T2 at once. `flag` marks it to be written to T2 later:
when the server closes that thread tree's scratch store, or when the server
exits.

## Dispatching reviewers

Reviewers and other roles are skills in Codex. To start one, call
`spawn_agent` with these arguments.

- `fork_turns` set to `"none"`. The child then starts fresh and does not get
  a copy of your whole conversation.
- A unique `task_name` of lowercase letters, digits and underscores, ending in
  the round number, such as `code_review_r1` and then `code_review_r2` for a
  confirmation pass. A finished child keeps its name, so never reuse one.
- A `message` that names the role's skill and gives the path of its
  `SKILL.md`, tells the child to read it, carries the full brief, and states
  the role's tool restrictions in words.

Then call `wait_agent`. It returns when a message arrives or its timeout
passes. The child's final answer arrives as a message. Codex allows four
active agents in all, and you are one of them, so at most three children run
at once. The skills carry these instructions, so a skill that dispatches a
reviewer already does this.

### Agent profiles and the two reviewers

To register the agent profiles, run `nx codex install-agents` once
(`nx codex install-servers` does it too). It copies the roles' profiles into
`$CODEX_HOME/agents`, or into a project's `.codex/agents` with `--project`, and
`nx upgrade` refreshes them. With a profile installed, name it in `spawn_agent`'s
`agent_type`, for example `nexus-code-review-expert`, and the child starts with
that role's instructions. Pass the role's effort in `reasoning_effort` when
`spawn_agent` accepts it. Without a profile, the child reads the role's skill
instead.

Before dispatch, check `nx codex review-collect --help`. **8.10.6** lacks
`--revision`. On that version, add this instruction to both briefs before
sending them. “Start your final message with the complete `TARGET_OK` line
exactly as printed.” Omit `--revision` and its value in step 3 and compare
both lines with the brief yourself. Hold the review if either is missing
or differs, even if the collector reports DONE. Newer collectors also
rely on the reviewer to report the check honestly.

For an independent review, dispatch both `nexus-code-review-expert` and
`nexus-substantive-critic`, each with `fork_turns` set to `"none"`:

1. `nx codex review-brief` builds each reviewer's brief: the task, the worktree,
   the full revision, a digest for each uncommitted file and the condition for
   shipping.
2. The reviewer runs `nx codex review-check` first and goes on only when it prints
   a `TARGET_OK` line, so it reviews the tree the brief names, and starts its final message with that line.
3. You pass both final messages to `nx codex review-collect --revision <the brief's revision>`.
   It says WAIT until both are in, HOLD when a reviewer saw a different tree or its
   message lacks the exact check line for that revision (dispatch a new reviewer for
   that child only, resend the sibling's verdict, and name the new reviewer in `--child` in place of the ended one), and FAILED for a child
   that ended without a `## Verdict` block.

See [what the sandbox and hooks enforce](mcp-hosts.md#codex-guardrails).
Codex has no per-role tool limits, so the reviewers' read-only rule is advice in
their instructions. The commands are in the [CLI reference](cli-reference.md#nx-codex-install-agents)
and the rules in [MCP hosts](mcp-hosts.md#servers-in-your-own-codex-config-nx-codex-install-servers).

## What differs from Claude Code

- **No per-role tool limits.** Codex ignores the tool settings in a role
  definition, and removing a tool from a child also removes it from the parent.
  A child has every tool you have, so a "read-only" reviewer is read-only only
  because its brief says so. That is advice to the model, not a guard.
- **Questions to you.** Skills ask with the `request_user_input_async` tool
  when Codex offers it. That tool returns at once, before you answer, so the
  agent ends its turn and your answer arrives as your next message. When the
  tool is not in the agent's tool list, the agent asks in plain text and ends
  its turn.
- **Claude-only parts.** Claude's hook events, automatic dispatch, channel
  notifications and Tool Spill do not apply in Codex. The package registers
  six hooks of its own, which you [trust](#trust-the-hooks) before they run.
- **Serena.** Activate your project in Serena explicitly.

## Troubleshooting

**Mail does not show up when you send a prompt.** The conexus hooks are untrusted
or changed since you trusted them (run `nx doctor`, then [review the hooks](#trust-the-hooks)),
the Nexus MCP server is unavailable, or the engine is older than
v0.1.213 (the notice says it cannot list mailbox references). After an engine
upgrade, restart Codex.

**A Nexus or Serena tool is missing.** The tool budget is full, and Codex has
hidden the tool. Run `nx codex install-servers` and start a new session. To see
what the model is shown, run `codex exec` with a prompt that asks it to list
the `mcp__nexus__*` tools.

**`nx-mcp-codex` is not found.** Install the CLI as in
[Install](#install-the-nx-command), or update it with `nx self install`, then
`nx upgrade`. Then run `nx codex install-servers` so that the config holds
absolute paths.

**Codex asks for approval on a Nexus tool.** Codex asks before a tool call
unless the tool says it is read-only, or says it neither deletes anything nor
reaches outside the machine. The local Nexus tools say so and run without a
prompt. The deleting tools, `setup` (which installs from the network) and
catalog `register` (which may make one web request) still ask. In
`codex exec`, which cannot ask, a call that needs approval is cancelled. Set an
approval mode for the server in your `config.toml`, or run interactively. The
`[plugins."conexus@nexus-plugins".mcp_servers.<server>]` tables accept
`enabled`, `enabled_tools`, `disabled_tools` and approval modes.

**Context7 tools fail.** Context7 is a remote HTTP server
(`https://mcp.context7.com/mcp`). Right after the `sn` plugin is installed,
`codex mcp list` shows context7 with the auth status "Not logged in".
`codex mcp login context7` accepts the plugin's server and opens a Context7
sign-in page. After you sign in, start a new session.

**`nx_answer` stops after 300 seconds.** The `nexus` server is still the
plugin's, with Codex's default timeout. Run `nx codex install-servers`, which
sets 600 seconds.
