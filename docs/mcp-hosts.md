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
The earlier v8.7.1 tag contains only the Claude packages. Install the CLI and
set up the service first. Make sure Codex can find `uv`, `nx-mcp` and
`nx-mcp-catalog` on its PATH. Use a clean profile for the first installation.

```bash
codex plugin marketplace add https://github.com/Hellblazer/nexus.git
codex plugin add conexus@nexus-plugins
codex plugin add sn@nexus-plugins
codex plugin add conexus-prose-edit@nexus-plugins
codex plugin list --marketplace nexus-plugins
codex mcp list
```

Each plugin is optional. Conexus brings Nexus, Nexus Catalog and Sequential
Thinking. SN brings Serena in Codex mode and Context7. Activate your project
explicitly in Serena. Prose Edit uses Python and Nexus, with MarkupEditor for
file review. Commands and roles appear as skills. Claude hooks, automatic
dispatch, channel notifications and Tool Spill remain Claude-specific.

Run `codex plugin marketplace upgrade nexus-plugins` to update the Git
marketplace and installed copies. Start a new session after an upgrade.

#### Tool budget and what a plugin cannot configure

Codex gives the MCP tools of agent plugins a budget: 8,000 bytes for one tool
spec and 64,000 bytes for all of them together, shared by every agent plugin
you enable (`mcp_tool_exposure.rs` in Codex 0.177.4; open issue
[openai/codex#44308](https://github.com/openai/codex/issues/44308)). The
conexus and sn plugins are agent plugins. A tool that falls outside the budget
is registered but hidden: the model is not shown it and tool search does not
find it. The full Nexus tool set is about 104 KB of specs, so on its own it
exceeds the shared budget, and the Nexus Catalog, Sequential Thinking and Serena
servers draw on the same 64,000 bytes. Check what the model can see with
`codex exec` and a prompt that lists the `mcp__nexus__*` tools.

A same-named entry in your own `~/.codex/config.toml` replaces the plugin's
server and is not counted against the budget, so a `[mcp_servers.nexus]` table
puts every Nexus tool in front of the model. Two costs come with it. The plugin
launcher and `${PLUGIN_ROOT}` do not apply to a user entry, so it needs a command
that resolves on its own, and the variables a standalone `nx-mcp` process needs
are listed under "Reply addresses for standalone MCP sessions" below. Every
exposed tool spec is also repeated in the prompt each turn, which costs tokens.
`nx upgrade` never rewrites a user-level entry.

A plugin's `mcp.json` accepts only `type`, `command`, `args`, `url`, `env` and
`cwd`. A server entry that carries `startup_timeout_sec`, `tool_timeout_sec`,
`required`, `default_tools_approval_mode` or a per-tool `approval_mode` is
dropped without a message, and the plugin still reads as installed. The
`[plugins."conexus@nexus-plugins".mcp_servers.<server>]` tables in `config.toml`
tune a plugin's server without replacing it: `enabled`, `enabled_tools`,
`disabled_tools` and approval modes. Timeouts are not among them, so a longer
timeout needs a same-named user entry. Codex's defaults are 30 seconds to start
a server and 300 seconds for one tool call. In non-interactive `codex exec`, an
MCP call that needs approval is cancelled; set the approval mode in that table
or run interactively.

The [OpenAI plugin guide](https://developers.openai.com/plugins/build/plugins)
covers the marketplace layout and portable manifests.

### Reply addresses for standalone MCP sessions

Hosts that start a dedicated `nx-mcp` process can set `NX_MCP_HOST` to a short
host label and `NX_SESSION_ID` to a unique UUID. The Codex launcher supplies
both. It derives the UUID from `CODEX_THREAD_ID` when the server receives it.
Otherwise it generates a fresh UUID per server process. One server shared by
several conversations has one identity and scratch scope. Use separate
processes when conversations must be isolated.

The server obtains an ephemeral identity from the engine, renews its lease
and ends it at clean shutdown. A reconnect can change the reply address.
Only the server process holds the lease in memory. If its credentials
expire during sleep, reconnect and check the new address before sending.
While binding is pending or expired, `mailbox_send` returns an error.
Use only the bound identity as a sender override for `mailbox_send`.
A `tuple_ack` mailbox reply with no sender also requires a bound identity.
The host label is for display only. No existing seat is claimed. Set
`NX_IDENTITY_BIND=0` to disable binding.

1. Use the Nexus MCP tool `tuple_subscriptions` after startup. The
   `mailbox/i…` entry gives this server's reply address. A separate shell
   running `nx identity show` can have a different process context.
2. Send authorized messages with `mailbox_send`. Use the peer's seat name
   or identity and omit the sender override. The recipient can reply to
   the identity in `from`. Check your mailbox explicitly with `tuple_rd`
   for a non-consuming read. A subscription alone does not wake Codex.
3. For a shared threads board, put `identity: i…` on the first line of
   your own entry. Use the bound MCP server for these writes.
4. If no mailbox appears, use an agreed `board/<topic>` for replies.
   Never use a session UUID as a mailbox address.

### Direct MCP configuration

Config lives in `~/.codex/config.toml`, or `.codex/config.toml` in a trusted project. The ChatGPT desktop app, Codex CLI and IDE extension share it, per the Codex docs.

```toml
[mcp_servers.nexus]
command = "nx-mcp"

[mcp_servers.nexus-catalog]
command = "nx-mcp-catalog"
```

Or add them from the command line:

```bash
codex mcp add nexus -- nx-mcp
codex mcp add nexus-catalog -- nx-mcp-catalog
```

Verify: `codex mcp list` shows configured servers; type `/mcp` in the Codex TUI to see the active ones. Codex limits how long it waits for a server to start; if `nexus` is marked failed at first launch, raise `startup_timeout_sec` on its table. The Codex default is 10 seconds, and `nx-mcp` imports a large Python package before it answers, so it may need more on a cold start; try 30:

```toml
[mcp_servers.nexus]
command = "nx-mcp"
startup_timeout_sec = 30
```

Source: OpenAI, [Connect Codex to an MCP server](https://learn.chatgpt.com/docs/extend/mcp?surface=cli), which gives `startup_timeout_sec` (default 10) and `tool_timeout_sec` (default 60). The 30 is a suggestion, not a measured value. Config per Codex docs, not run here.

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
- **Session scratch (T1).** T1 needs a session id. Claude Code starts the server with a session id, and the server uses it. On other hosts without a launcher or explicit session ID the server has no session id, so the `scratch` tools report that T1 is unavailable for the process and every other tool is unaffected. The server finds a session id in its environment or in the identity token file of a Claude ancestor; a host that gives it neither has none. Set `NX_SESSION_ID` in a host's server entry to give it a scratch scope; that value names the scope, so use a different value per host to keep their scratch separate. See [reply addresses](#reply-addresses-for-standalone-mcp-sessions).
- **`nx_answer`, `nx_tidy`, `nx_plan_audit`, `nx_enrich_beads` and the operator plan steps (summarize, rank, generate and the others in [MCP Servers](mcp-servers.md)).** The operator steps and `nx_answer` run through the LLM backend: the Claude CLI when it is installed and signed in on the same machine, otherwise an Anthropic API key (or an `openai_compat` endpoint such as Ollama), which a host without the CLI needs. A host does not see your shell's exports, so persist the key with `nx config set anthropic_api_key --stdin`; `nx doctor` warns when it lives in shell env only and names the backend in use. `nx_plan_audit` and `nx_enrich_beads` use tools and need the CLI whatever the setting. Search, query, store, memory, catalog and tuple tools need neither. See [Configuration](configuration.md#llm-backend).
- **Working directory.** The Claude plugin's launcher starts `nx-mcp` in your project directory. Other hosts start it in their own working directory, which matters because `nx_answer` names the plans it saves after the directory it runs in. Launch the host from the project directory, or set `cwd` where the host's config allows it.
- **The other plugin servers.** The `sequential-thinking` entry and the `sn` plugin's Serena and Context7 servers are separate and are not part of Nexus.

State is shared. A host reading the same service sees the same T2 memory, T3 knowledge and catalog as Claude Code and the `nx` CLI on that machine ([Storage Tiers](storage-tiers.md)).
