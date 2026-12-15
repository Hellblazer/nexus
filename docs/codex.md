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

## Install

Install the Conexus CLI first. The plugin starts its `nexus` server with the
`nx-mcp-codex` command, which comes with the CLI, so on a machine without the
CLI the skills load but the server does not start, and the `setup` skill cannot
run without that server. In a terminal:

```bash
uv tool install conexus --python 3.12
nx self install
nx init
nx doctor
command -v nx-mcp-codex nx-mcp-catalog uv
```

`nx-mcp-codex` is `nx-mcp` with `NX_MCP_HOST=codex` set before it starts. A
CLI older than the Codex support has no `nx-mcp-codex`, so the server fails to
start on it; that is the version check, and nothing else compares versions.

Then add the marketplace and the plugins you want:

```bash
codex plugin marketplace add https://github.com/Hellblazer/nexus.git
codex plugin add conexus@nexus-plugins
codex plugin add sn@nexus-plugins
codex plugin add conexus-prose-edit@nexus-plugins
codex plugin list --marketplace nexus-plugins
codex mcp list
nx codex install-servers
```

Each plugin is optional. `conexus` brings the Nexus, Nexus Catalog and
Sequential Thinking servers and the skills. `sn` brings Serena (started in its
Codex context) and Context7. `conexus-prose-edit` brings the prose-edit
skills. Commands and agent roles from the Claude plugins appear in Codex as
skills, named `$plugin:skill`, for example `$conexus:rdr-gate`.

To update, run `codex plugin marketplace upgrade nexus-plugins`, then start a
new session.

## Servers in your own Codex config: `nx codex install-servers`

Run `nx codex install-servers` once after installing the plugins. It is needed
for three reasons:

- **The tool budget.** Codex gives the MCP tools of all agent plugins one
  shared budget: 8,000 bytes for one tool's spec and 64,000 bytes for all of
  them together. A tool outside the budget is registered but hidden: the model
  is not shown it, and tool search does not find it. The `conexus` plugin's
  servers come to about 56 KB of that budget by themselves, and Serena's 26 KB
  does not fit beside them. A plugin cannot raise the budget.
- **Serena.** With the `sn` plugin enabled, some tools fall out of view unless
  the big servers leave the plugin budget.
- **The `nx_answer` timeout.** Codex stops a tool call after 300 seconds, and
  `nx_answer` can run close to that. A plugin cannot set a server's timeout.

A `[mcp_servers.<name>]` table in your own `$CODEX_HOME/config.toml`
(`~/.codex/config.toml` by default) with the same name as a plugin's server
replaces that server and is outside the budget. The command writes those
tables:

- `[mcp_servers.nexus]`, running `nx-mcp-codex` with a 600 second tool timeout;
- `[mcp_servers."nexus-catalog"]`, running `nx-mcp-catalog`;
- `[mcp_servers.serena]`, only when the `sn` plugin is enabled, with the
  plugin's own Serena command and arguments.

The two Nexus entries set `NX_MCP_HOST=codex`. Every entry uses absolute paths,
because Codex gives a server its own `PATH`, and a desktop app started from an
icon may not have `~/.local/bin` on it. `sequential-thinking` stays the
plugin's server: its path in the plugin cache carries the plugin version and
would stop working when Codex upgrades the plugin, and it fits in the budget
once the two Nexus servers have left it.

The command writes only between two marker lines and never changes the rest of
the file. Before it writes, it copies the file to
`config.toml.nexus-backup-<time>`; the newest five backups are kept, and each
is a full copy of the file. After writing, it parses the file with `tomllib`
and restores the copy if the check fails. It refuses a file that does not
parse. A `config.toml` that is a symlink is written through the link. A server
you already define yourself, outside the markers, is left alone and named in
the output. If the command finds `nx-mcp-codex` only inside an activated
virtual environment, such as a development checkout, it uses the tool install's
copy in `~/.local/bin` instead, or stops and says why.

- `nx codex install-servers --dry-run` shows whether the file would change and
  writes nothing.
- `nx codex install-servers --remove` takes the block out.
- `nx upgrade` refreshes an existing block, since the paths change when the
  tool is reinstalled. It never creates one.

## Identity and mail

Each Codex thread has its own Nexus identity and its own mailbox. Codex sends
the thread's id with every tool call, and the server binds the identity from
it. The same thread gets the same identity and mailbox back after Codex
restarts, and threads that share one server process keep their identities
apart. Address mail to a thread's identity (`i` and digits), as for a Claude
session; the mailbox skill describes how.

Mail does not appear by itself yet. Read it with the mailbox tools
(`mailbox_peek`, then `tuple_in` and `tuple_ack`); the mailbox skill walks
through it. The check that shows new mail when you send a prompt comes with
the Codex hooks, which this release does not include.

Mail a Codex thread sends shows as `[unverified]` on a receiver whose CLI and
plugin are older than this release, because older receivers cannot look up the
sender's session. Upgrade the receiving machine. On a current receiver the
sender is resolved while the sender's identity is live; once it has been idle
for about five minutes it reads as unresolved, as for a Claude session that
has ended.

## Scratch

T1 scratch is shared by a thread and the threads it starts with
`spawn_agent`: a child reads its parent's notes, and the parent reads the
child's. Two unrelated conversations never share scratch. The server creates
the scratch session on the first scratch call of a thread tree.

Scratch lasts as long as the session. To keep a note, use `scratch_manage`:
`promote` writes it to T2 at once, and `flag` marks it to be written to T2 when
the server lets that thread tree's scratch go or when the server exits.

## Dispatching reviewers

Reviewers and other roles are skills in Codex. To start one, call
`spawn_agent` with:

- `fork_turns` set to `"none"`, so the child starts fresh and does not inherit
  your whole conversation;
- a unique `task_name` of lowercase letters, digits and underscores, ending in
  the round, such as `code_review_r1` and then `code_review_r2` for a
  confirmation pass (a finished child keeps its name, so never reuse one);
- a `message` that names the role's skill and gives the path of its
  `SKILL.md`, tells the child to read it, carries the full brief, and states
  the role's tool restrictions in words.

Then call `wait_agent`. It returns when a message arrives or its timeout
passes, and the child's final answer arrives as a message. At most four
children run at once. The skills carry these instructions, so a skill that
dispatches a reviewer already does this.

## What differs from Claude Code

- **No per-role tool limits.** Codex ignores the tool settings in a role
  definition, and removing a tool from a child also removes it from the parent.
  A child has every tool you have, so a "read-only" reviewer is read-only only
  because its brief says so. Treat that as advice to the model, not a guard.
- **Questions to you.** Skills ask with the `request_user_input_async` tool
  when Codex offers it. That tool returns at once, before you answer, so the
  agent ends its turn and your answer arrives as your next message. Codex offers
  the tool only when the model's catalog lists it and the thread's
  capabilities are not restricted. Without it the agent asks in plain text and ends its turn.
- **Claude-only parts.** Claude hooks, automatic dispatch, channel
  notifications and Tool Spill do not apply in Codex.
- **Serena.** Activate your project in Serena explicitly.

## Troubleshooting

**A Nexus or Serena tool is missing.** The tool budget is full, and Codex has
hidden the tool. Run `nx codex install-servers` and start a new session. To see
what the model is shown, run `codex exec` with a prompt that asks it to list
the `mcp__nexus__*` tools.

**`nx-mcp-codex` is not found.** Install or upgrade the CLI (`uv tool install
conexus`, then `nx upgrade`), then run `nx codex install-servers` so the config
holds absolute paths.

**Codex asks for approval on a Nexus tool.** Codex asks before a tool call
unless the tool says it is read-only, or says it neither deletes anything nor
reaches outside the machine. The local Nexus tools say so and run without a
prompt. The deleting tools, `setup` (which installs from the network) and
catalog `register` (which may make one web request) still ask. In
`codex exec`, which cannot ask, a call that needs approval is cancelled: set an
approval mode for the server in your `config.toml`, or run interactively. The
`[plugins."conexus@nexus-plugins".mcp_servers.<server>]` tables accept
`enabled`, `enabled_tools`, `disabled_tools` and approval modes.

**Context7 tools fail or are missing.** Context7 is a remote HTTP server
(`https://mcp.context7.com/mcp`) and works without a login. Run
`codex mcp list` and look at its line. Only if it shows that context7 needs
authentication, run `codex mcp login context7`, then start a new session.

**`nx_answer` stops after 300 seconds.** The `nexus` server is still the
plugin's, with Codex's default timeout. Run `nx codex install-servers`, which
sets 600 seconds.
