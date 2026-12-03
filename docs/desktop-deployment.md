# Desktop deployment

Nexus runs in three Claude surfaces, all backed by shared host state so it round-trips across them and with the `nx` CLI. This document covers install, first-run behavior, drift detection, update and uninstall for each surface. State is shared through the nexus storage service on your computer, or through a managed service.

To update an install you already have, see [Upgrading nexus](migration-runbook.md). An install from before the move to Postgres follows [Installs that predate Postgres](migration-runbook.md#installs-that-predate-postgres): a bare `nx upgrade` on one of those does not migrate anything.

## Surface 1: Claude Code (terminal)

**Audience**: developers who already use Claude Code from the command line.

There are two routes, and both end in the same install:

1. **Route one, one command in a terminal.** `curl -LsSf https://hellblazer.github.io/nexus/install.sh | sh` on macOS and Linux, or `irm https://hellblazer.github.io/nexus/install.ps1 | iex` in a normal PowerShell window on Windows. It installs `uv` if you do not have it, installs the CLI, adds the plugin to Claude Code when `claude` is on your `PATH`, and asks you one question before it downloads anything. With Local it asks a second, whether to start at login. The script's question has no Not now choice, because typing the command is your permission to install. To skip the question, add a flag (`--local`, `--cloud` or `--cli-only`, and with `--local` also `--autostart` or `--no-autostart`): after `sh -s --` on macOS and Linux, and on Windows as `& ([scriptblock]::Create((irm https://hellblazer.github.io/nexus/install.ps1))) --local --no-autostart`, because the `iex` form cannot take flags. The start-at-login question defaults to No. If you press Enter at the question, or the script has no terminal, it installs the `nx` command only. `/conexus:setup` in Claude Code, or `nx init` (Local) or `nx config init` (Cloud) in a terminal, sets up a service later. On Linux the script asks `uv` for the CPU build of torch, because the GPU build adds about 4.5 GB that Nexus does not use. If the build stops with "unexpected argument '--torch-backend'", your `uv` is too old for that option: run `uv self update` and run the script again.
2. **Route two, from inside Claude.** Install `uv` (and git, if you do not have it), add the plugin, and answer one question. When the install finishes, run `/reload-plugins` or start a new session, and in that session Claude asks it:

```bash
/plugin marketplace add Hellblazer/nexus
/plugin install conexus@nexus-plugins
```

The question has four choices:

| Choice | What happens | Download |
|---|---|---|
| Local | Install the CLI and run a Nexus service on this machine | about 0.8 GB down (1.0 GB on Linux), 2.6 to 2.9 GB on disk |
| Cloud | Install the CLI and connect it to a managed service you have an address, token and tenant for | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| CLI only | Install the CLI and decide about a service later | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| Not now | Nothing is installed | none |

These sizes include PDF support (MinerU and torch), which the setup tool installs by default. The setup tool's `slim` option leaves it out (about 0.27 GB less down on macOS, 0.37 GB on Linux; 1.0 GB less on disk on macOS, 1.3 GB on Linux), and the first PDF you index then fetches it. The sizes are measured on 7.89.0 on macOS and Linux: the download is the wheels in the lock, the Python and, for Local, the service and its models; the sizes on disk are the install itself. Windows was not measured.

`uv` also keeps a download cache, about 2.1 GB on Linux and 1.9 GB on macOS after a first install (running install.sh on macOS adds about 0.83 GB for its throwaway bootstrap environment, 2.7 GB in all). On Linux the cache and the install together measured about 2.3 GB, not 4.3 GB, because they share files, so the cache is not all extra space. `uv cache clean` empties it but frees only the files the install does not share. Besides Claude itself and git, `uv` is the one prerequisite of route two. Route two is described under "First run" below, and the commands that both routes run for you are under "Install by hand" at the end of that section.

On first session start with the CLI installed, the plugin's SessionStart hook runs `nx upgrade --auto` (converging any pending migration) plus a preflight check. The hook starts no service. `nx init` provisions the storage service, and `nx daemon service start|status|stop` manages it.

Tool names: `mcp__plugin_conexus_nexus__*` and `mcp__plugin_conexus_nexus-catalog__*`. Slash-command prefix: `/conexus:*`.

### First run

The plugin installs the Nexus CLI only after you answer the question, and the plugin's servers and most of its hooks are programs of the CLI. What a first session does depends on whether the CLI is there:

- **The CLI is installed and `nx init` has run.** The two Nexus servers start and connect, and the session-start hooks run. This is the working state.
- **The CLI is installed and `nx init` has not run.** The servers start, and every tool that needs the service reports that it cannot reach it. Run `nx init`.
- **The CLI is not installed.** Nothing is installed until you answer. Each Nexus server entry starts a stand-in that connects and offers two tools, `setup` and `setup_status`. `setup` installs only after the model has asked you and acted on your answer (`local`, `cloud`, `cli-only` or `not-now`; `cloud` opens a page in your browser where you type the managed service's address, token and tenant yourself); it starts a background process, downloads up to about 0.8 GB (1.0 GB on Linux) for the local choice, PDF support included, and `setup_status` follows it. Without the plugin's setup process, or on a host that cannot run it, the tools answer with the commands below and install nothing. One session-start message tells the model that Nexus is not installed. In a Desktop conversation the hooks run in a cloud workspace and that message is not sent; the stand-in's tool descriptions say it there. Every other command hook that needs the CLI writes one line to its error stream and does nothing; the lockstep hook says nothing; the hook that calls a server tool when a subagent starts finds no such tool on the stand-in, which Claude Code records in the subagent's transcript and does not show. The `/conexus:*` commands that run `nx` fail with the shell's "command not found".

When setup is done, in Claude Code reconnect the `nexus` server (`/mcp`, the server, Reconnect) or start a new session. In Claude Desktop quit the app fully and open it again: Desktop keeps a plugin's server running across conversations and has no Reconnect, so a new conversation still talks to the stand-in. `/conexus:setup` runs the same question again for a user who answered Not now.

The plugin's three local servers and all of its command hooks start through `uv`, so `uv` must be on the `PATH` the application starts with. Without `uv` none of them runs and the application shows the servers as failed. Skills, commands and the `sn` plugin's hosted server do not need it.

### Install by hand

When a route fails, or when you want each step yourself, the install is three terminal commands, then a reconnect of the `nexus` server or a new session:

```bash
uv tool install conexus --python 3.12
nx self install
nx init
```

The commands are the same on Windows; [Installing nexus on Windows](windows-install.md) has that platform's prerequisites.

## Surface 2: Claude Desktop chat and Cowork (account plugin)

**Audience**: Claude Desktop users who open chat or Cowork sessions.

**This is the recommended Desktop route.** The `.mcpb` extension (Surface 3) does not update itself; the account plugin runs the `nx` you have installed and installs the CLI for you. On macOS this route was run in a live Desktop conversation. On Windows only Desktop's local half was run, through an MCP client that starts the plugin's server as Desktop does. If you run the `.mcpb`, switch to this surface, and once the plugin works remove the extension (Settings → Connectors → Desktop → Conexus → Uninstall) so two servers do not run.

Claude Desktop keeps two plugin stores. Claude Code and the Desktop Code tab read `~/.claude`, which is where `claude plugin install` writes. Chat and Cowork read the plugins enabled on your claude.ai account, which Desktop downloads itself. A plugin installed only from the command line is not visible to chat or Cowork.

Install, with the same two routes as Surface 1:

1. **Route one.** Run the one command from Surface 1 in a terminal. It cannot reach the plugin store of your claude.ai account, so you still do the plugin step of route two in the application.
2. **Route two.** Install `uv`. In Claude Desktop, open Customize → Plugins, add the marketplace `Hellblazer/nexus`, and install `conexus` (and `sn` if you want it). If you added `Hellblazer/nexus` before, remove it and add it again first. An older copy has no setup tool. Then open a conversation and say "Set up Nexus". Claude calls the plugin's `setup` tool, shows the four choices from Surface 1, and asks which you want. Desktop shows no message when Nexus is missing, because the session-start hook runs in a cloud workspace and not on your machine, so you have to ask. Do not type `/conexus:setup` in Desktop; it lists the plugin's skills, not its commands. Desktop has no progress display: ask "Is Nexus set up yet?" and Claude reads the status with `setup_status`. When it says setup is done, quit Claude Desktop fully and open it again: Desktop keeps the plugin's server running across conversations, so a new conversation still talks to the stand-in.

The plugin runs `nx-mcp` from the CLI install, so the account plugin alone is not enough: without the CLI each Nexus server entry starts a stand-in that has only the two setup tools (see "First run" under Surface 1). To install the CLI by hand instead, see "Install by hand" under Surface 1.

### Update Nexus from Desktop

Update with two commands in a terminal, in this order:

```bash
nx self install   # the new program
nx upgrade        # the engine, your data, the Claude Code plugins
```

The plugin runs whichever CLI is installed, so `nx self install` updates what the plugin runs. A Desktop-only user has no hook that runs `nx upgrade`, because Desktop's hooks run in a cloud workspace. Nothing else runs it, and the engine and your data stay on the old release until you do. [Upgrading nexus](migration-runbook.md) says what each command does.

The plugin copy itself does not follow release tags. To refresh it after a new release, remove the `Hellblazer/nexus` marketplace in Customize → Plugins and add it again. An account marketplace that was added earlier stays at the release it was added at, and Desktop does not move it forward. `nx upgrade` does not refresh the account plugin.

Having both the account plugin and the CLI plugin is fine. The Code tab logs that the plugin exists in both places and uses the account copy, so there is one set of tools.

Both Nexus servers (`nexus` and `nexus-catalog`) connect from the account plugin; Desktop starts them on the host with a login-shell `PATH`. A plugin copy from before the plugin ran the installed `nx-mcp` failed both with `MCP error -32000: Connection closed`. Remove the marketplace and add it again to get the current copy.

State is shared with the host CLI Claude and any other session running against the same service.

Session scratch (T1) is not available in a Desktop chat or a Cowork session. The Nexus server has no session id: Claude Desktop sets none for the server it starts, and the server does not borrow the last Claude Code session's. A Cowork conversation's cloud container does carry session variables, but `nx-mcp` runs on your computer, started by Desktop, and never sees them. So the `scratch` tools report that T1 is unavailable for the process; search, memory, store and catalog work as usual, and T2 (`memory_put`) is the store that carries notes across conversations. A server you configure yourself can be given a scratch scope by setting `NX_SESSION_ID` in its environment; the account plugin's server entry is not editable, so there T1 stays unavailable. `mailbox_send` and `tuple_subscribe` need the same variable (`NX_SESSION_ID`, a UUID, unique per server). On the account-plugin server a Desktop or Cowork session can pass its real session id as `mailbox_send`'s `from_address`. That server has no session token to send, so the engine records no session for the write and a recipient's drain hook and channel mark the message `unattested`; that is the expected reading for mail from here, not a fault (see [Tuple Space](tuple-space.md)). On the account-plugin server Claude Desktop starts (chat, Cowork), `tuple_subscribe` is refused, since no session id resolves there. On a self-configured server outside Claude Code that sets `NX_SESSION_ID`, it arms the directory name and the channel waiter runs, but whether that host shows a channel push is unverified, so read with `tuple_in` or `tuple_rd`.

## Surface 3: Claude Desktop chat (Desktop Extension)

**Audience**: Claude Desktop users who do NOT have Claude Code installed.

**Not the recommended route.** The extension does not update itself, so users sit on old versions; prefer the account plugin in Surface 2. The extension stays available.

The plugin route in Surface 2 is the one that installs the CLI for you. The extension is an alternative, and it needs the CLI and the service installed by hand first ("Install by hand" under Surface 1). Do not run the extension and the plugin together: once the plugin works, uninstall the extension (see "Uninstall" below), because two servers run side by side otherwise.

Pre-requisite: [uv](https://docs.astral.sh/uv/) on host PATH.

- macOS: `brew install uv`
- Linux: `pipx install uv` or `curl -LsSf https://astral.sh/uv/install.sh | sh`
- Windows: `winget install astral-sh.uv` (the full path is in [Installing nexus on Windows](windows-install.md)). The bundle's launcher resolves `uv` through `PATHEXT` (to `uv.exe`). Windows has no `exec`, so the launcher runs the MCP server as a child on its own stdin and stdout handles, waits for it, exits with its exit code, and ends the server with it if the host kills the launcher (a Job Object). The service itself comes from `nx init`, which works on native Windows x64. The `.mcpb` bundle is not a working route on Windows ([Installing nexus on Windows](windows-install.md#5-claude-desktop-chat-and-cowork) § 5); Windows 11 x64 itself is supported, through the account plugin.

Install:

1. Download `conexus.mcpb` from the [latest GitHub release](https://github.com/Hellblazer/nexus/releases/latest).
2. Double-click the file. Claude Desktop registers it under Settings → Connectors → Desktop as "Conexus". On Windows the double-click does nothing: the Claude Desktop package registers only the `claude:` protocol and no `.mcpb` file type, and the Customize → Plugins upload dialog accepts zips and hides `.mcpb` files. No working way to install the bundle on Windows has been found, so use the account plugin (Surface 2) there.
3. First launch: uv resolves Nexus's dependency stack. A cold install takes longer than a warm restart, and the first start with Include PDF support on (below) downloads the PDF stack too and takes longer still. If you install soon after a release, PyPI may not serve the new version yet. The bundle's bootstrap then retries the resolution with backoff, logging `[conexus-mcpb] PyPI has not finished propagating…` to the extension's log each attempt, and gives up with a try-again-shortly message when the retries run out. `NX_MCPB_SKIP_RESOLVE_RETRY=1` (or `true`) disables the retry, and with it the dependency lock: the launch then hands off to `uv run` with no step left to fall back unpinned, so it installs unpinned.
4. **First launch installs and starts nothing else.** The extension expects the storage service to already exist on the host: provision it once with `nx init`. Without it, tools that reach T2 or T3 fail with an unresolvable-endpoint error rather than silently starting anything.

Tool names: `mcp__conexus__*` (no `plugin_` infix — this is the .mcpb namespace, distinct from the Claude Code plugin's).

Note: if you have the conexus account plugin (Surface 2), do not also install the `.mcpb`. The bundle adds a second copy of the tools under a different namespace. That combination has not been tested. The Claude Code plugin by itself does not give chat or Cowork any tools; see Surface 2.

## CLI coexistence

`nx <verb>` commands run on the host shell. They route through the same `nexus-service` all three surfaces use. State is fully shared:

- `nx memory put -p X -t Y` → visible from Claude Code, Cowork, and Claude Desktop chat
- `nx search foo` → searches the same T3 collections the MCP `search` tool sees
- `nx index repo .` → indexes show up immediately in all surface tool results

Service lifecycle: `nx daemon service status` / `start` / `stop` are the canonical operations (`nx init` provisions and offers the OS autostart unit). No Claude surface installs the CLI, provisions the service or starts it; see "First run" under Surface 1.

## Drift detection

After upgrading conexus or after the plugin rename (`nx` → `conexus` at v5.0.0), `nx doctor` surfaces two kinds of drift:

- **Plugin name drift**: the installed Claude Code plugin still has `name: "nx"` but the CLI expects `conexus`. Fix is three commands, in order:

  ```
  /plugin uninstall nx@nexus-plugins      # in Claude Code: removes the old plugin and its hooks
  /plugin install conexus@nexus-plugins   # in Claude Code: registers the new plugin
  /reload-plugins                          # in Claude Code: activates it
  ```

  The uninstall is not optional. Claude Code does not remove a renamed plugin, and the old `nx` plugin keeps its own hooks while it is installed: v4.34.x hooks auto-approved every Bash command (GHSA-mc84-6gjq-vm2p). `nx doctor` fails the "Retired Claude Code plugin" row, and every MCP startup logs `retired_plugin_still_installed`, while `nx@nexus-plugins` is still in the plugin registry. Install alone leaves the new plugin staged but inactive; reload alone won't pick up the renamed plugin from marketplace.json.

- **Post-commit hook stanza drift**: the installed `.git/hooks/post-commit` predates the pgrep guard fix. Fix:

  ```
  nx hooks update <repo>
  ```

Both warnings include the resolution commands; `nx doctor` is the single explicit-invocation surface that consolidates them.

For Claude Desktop `.mcpb` users specifically, the bundle also performs a best-effort stale-install check at MCP server startup (MCPB v0.4 has no auto-update). When the installed `conexus` is older than the latest on PyPI, it writes a warning to stderr, which Claude Desktop puts only in the extension's log (`~/Library/Logs/Claude/mcp-server-Conexus.log` on macOS); a user who never opens that log does not see it, so this page and the install page are the main way `.mcpb` users learn of the plugin route. The warning says the extension does not update itself and names the recommended route, the conexus plugin (Surface 2), with the switch steps and the release URL as the manual fallback:

```
[conexus-mcpb] installed conexus=X.Y.Z, latest on PyPI=A.B.C. This .mcpb
extension does not update itself. The recommended Desktop route is the
conexus plugin: it runs the nx you have installed, so `nx self install`
updates Nexus for it. In Claude Desktop open Customize -> Plugins, add the
marketplace Hellblazer/nexus (if you added it before, remove it and add it
again, because the plugin copy does not follow new releases), install
conexus, say "Set up Nexus", then quit Claude Desktop fully and open it
again. Afterwards remove the Conexus extension (Settings -> Connectors) so
two servers do not run. To stay on the .mcpb, re-download it from
https://github.com/Hellblazer/nexus/releases/latest and re-install it.
(Set NX_MCPB_SKIP_UPDATE_CHECK=1 to silence.)
```

The check is non-fatal: a network failure, timeout, or unreachable PyPI never blocks startup. Set `NX_MCPB_SKIP_UPDATE_CHECK=1` in the environment to opt out entirely.

## Updating the Desktop Extension

The `.mcpb` does **not** auto-update, and the account plugin (Surface 2) is the recommended Desktop route, because it runs your installed `nx` and installs the CLI for you; the plugin copy itself is refreshed by removing and re-adding the marketplace (see Surface 2). If you stay on the `.mcpb`, the steps below are the only update path. MCPB v0.4 has no update mechanism, and the extension's Python environment is pinned at install time: Claude Desktop builds a `uv` venv under `~/Library/Application Support/Claude/Claude Extensions/local.mcpb.<id>.conexus/.venv` from the bundle's `pyproject.toml` (`conexus>=X.Y.Z`), and every launch runs `uv run` against **that existing venv**. `uv run` reuses the resolved venv rather than re-resolving against PyPI, so a newer published conexus is not picked up until the bundle is re-installed and the venv is rebuilt. The venv is built under the release's dependency lock: the bundle carries the release's `constraints.txt` (the file the wheel and the installers ship) and `bootstrap.py` writes it into the bundle's `pyproject.toml` before `uv sync`, so a transitive dependency published after the release cannot reach the extension. The bundle also pins `conexus` itself to the release it was built from. If the sync cannot resolve with the pins in force (any failure other than the post-release PyPI lag), the launcher removes them, logs that to the extension's log, and installs once without them rather than failing the start; a bundle packed without the file installs unpinned and logs that too. Every launch re-applies the pins, so an extension that fell back repeats the failed pinned resolve first.

To opt out of the lock (resolve every dependency fresh; versions may then differ from the release's lock), use any one of:

- **The extension's setting.** The extension's settings in Claude Desktop (Settings → Connectors → Desktop → Conexus) list "Install the newest dependencies (unpinned)". It reaches the launcher as `NX_MCPB_INSTALL_UNPINNED=true`. Restart the extension.
- **An environment variable the app can see**: `NX_INSTALL_UNPINNED=1`, the variable the CLI installers read. Desktop does not inherit a shell's environment, so on macOS run `launchctl setenv NX_INSTALL_UNPINNED 1` and quit and reopen Claude Desktop; on Windows set a user environment variable (System Properties → Environment Variables) and restart Claude Desktop. Only `1` and `true` count.
- **`NX_MCPB_SKIP_RESOLVE_RETRY=1`**, which also skips the PyPI-propagation retry (above).
- **Delete `constraints.txt`** from the extension directory (`~/Library/Application Support/Claude/Claude Extensions/local.mcpb.<id>.conexus/` on macOS). The launcher then installs unpinned and logs that the file is missing.

**PDF support is opt-in for the extension.** The bundle installs bare `conexus`, so PDF indexing is off unless you turn on "Include PDF support" in the extension's settings (Settings → Connectors → Desktop → Conexus) and restart the extension. It reaches the launcher as `NX_MCPB_INCLUDE_PDF=true`, and `bootstrap.py` rewrites the bundle's requirement to `conexus[pdf]` before the sync: about 0.27 GB more to download and 1.0 GB more on disk on macOS (the CLI's measured figures). The model weights follow with the first PDF (about 1.2 GB). Turning it off writes the bare requirement back, and the next start's sync removes the PDF packages; downloaded model weights and uv's download cache stay. The sizes are macOS figures: on Linux the bundle takes PyPI's torch, which is the CUDA build and several GB larger (the CLI installers choose the CPU build there; the extension does not). The extra is not declared in the bundle's `pyproject.toml`, because `uv sync` resolves every declared extra on every start: with the setting off, a start resolves exactly what it did before the setting existed. If the sync fails with PDF support on, the launcher logs it, reverts to the bare requirement, re-applies the release's lock and syncs once more, so a PDF-only failure does not stop the extension starting (a failure that bare would hit too, such as PyPI's post-release lag outlasting the retries, still does). With `NX_MCPB_SKIP_RESOLVE_RETRY=1` the launcher does not sync and leaves the requirement as the last start wrote it. The first start after turning the setting on downloads the PDF stack before the server answers; on a slow connection Claude Desktop may report that the extension failed to start, and restarting it continues from uv's download cache. With the setting off, or after a fallback, indexing a PDF stops before writing anything (exit 69) and names the setting.

So the update is a manual, idempotent re-install:

1. **Download** the new `conexus.mcpb` from the [latest release](https://github.com/Hellblazer/nexus/releases/latest) (the same asset attached to every GitHub release alongside the wheel and sdist).
2. **Double-click it** (or Claude Desktop → Settings → Connectors → Desktop → install). Claude Desktop replaces the existing "Conexus" extension in place; you do not need to uninstall first.
3. **First launch resolves the new version.** `uv` rebuilds the venv from the new manifest's `conexus>=X.Y.Z` pin, pulling the new conexus from PyPI; it takes longer with Include PDF support on. The stale-install warning stops firing once installed == latest.
4. **Verify** (optional): the installed version is the `version` field in the extension's `manifest.json`, and the resolved package is `<ext>/.venv/bin/python -c "from importlib.metadata import version; print(version('conexus'))"`.

What the update does **not** touch: the host storage service (`nexus-service` + Postgres), the T3 store, the catalog, and all stored data are owned by the OS / user account and shared across the CLI, the Claude Code plugin, and the Desktop extension. Re-installing the bundle swaps only the bundle files and its venv. The service is not restarted by an extension update.

**Version skew is expected and tolerated.** The Desktop connector (its venv) and the host CLI are independent installs that can briefly differ, since they update on different triggers (a `.mcpb` re-install vs a CLI update). Both are clients of the same `nexus-service` over HTTP, so align them by updating whichever is behind. After a release, update both: the CLI with `nx self install` and then `nx upgrade`, and the Desktop extension with the re-install above. `nx upgrade` is the step that updates the engine and your data, and an extension re-install does not run it. `nx self install` builds a new generation under `~/.local/share/nexus/tools`, switches the `current` pointer to it and rewrites the shims. Do not use uv to update a generation install: when uv still has its own `conexus` tool, `uv tool upgrade conexus` (once a newer release exists) and `uv tool install --force conexus` replace the `nx` shims with uv's, and `nx upgrade` then repairs them. On a box still on the legacy uv tree, `nx self install` converts it. The engine is a separate artifact on its own release cadence; `nx doctor` reports when it is below the version this client expects.

## Uninstall

### Claude Code plugin

```
/plugin uninstall conexus@nexus-plugins
```

The plugin cache is removed. The host storage service and stored data are unaffected — they belong to the OS / user account, not the plugin.

### Claude Desktop Extension

Settings → Connectors → Desktop → Conexus → Uninstall. This removes the extension bundle and nothing else. Claude Desktop does not stop the storage service or remove its login autostart unit, because the MCPB format has no uninstall hook. If you are switching to the account plugin, you need nothing more: the plugin uses the same service and data. To remove the service and data as well, follow "Service and data" below.

### Cowork

Remove `conexus` (and the `Hellblazer/nexus` marketplace, if you want it gone) in Claude Desktop under Customize → Plugins. This is separate from the Claude Code plugin; uninstalling one leaves the other.

### Service and data

```
nx backup                          # optional: write your data to one file in ~/nexus-backups/ (a local backup needs the service running)
nx uninstall                       # DRY RUN: preview what would be removed
nx uninstall --yes                 # stop the service and remove the autostart unit; keeps your data
nx uninstall --yes --remove-data   # the same, and also delete the local data
```

Copy the backup file off this computer before you remove the data. Do not delete `~/.config/nexus` by hand while the service runs: it holds the live Postgres data directory. `nx uninstall` stops the service before it removes anything. Read its warnings: if it says the service did not stop, stop it with `nx daemon service stop` and run `nx uninstall` again before you delete anything by hand.

`nx uninstall` is a dry run until you pass `--yes`. With `--remove-data` it also wipes the local nexus data directory (irreversible; a shallow-path guard refuses a misconfigured `NEXUS_CONFIG_DIR`) and the model cache at `~/.cache/nexus`. The data directory also holds `config.yml`, so `--remove-data` removes your saved settings and credentials. On a local install it stops the engine-service and Postgres stack, removes the OS autostart unit, and clears the first-run marker. On a managed-only client there is no local service to stop: it clears the local endpoint config (`service_url` and `service_token`) and never touches the remote tenant's data.

The `daemon_uninstall` MCP tool does the equivalent teardown in one step for in-chat use (`confirm=true` to act, plus `remove_data=true` for the data wipe; `confirm=false` only describes what would be removed).

On Windows, `nx uninstall --yes` also takes the `nx` directory off your user PATH. Elsewhere these commands leave the `nx` program in place. The site's [Remove Nexus completely](https://hellblazer.github.io/nexus/#uninstall) section lists the full order, including removing the program.

## Failure modes

- **uv not on PATH (Claude Desktop chat install)**: the `.mcpb` install fails with a cryptic error. Install `uv` first: `brew install uv` or `pipx install uv`.
- **The `.mcpb` reads `config.yml`, NOT your shell env — the mode record and service URL must be persisted, or the extension resolves the wrong embedding mode** (the single most likely Desktop footgun). Claude Desktop starts the `.mcpb` as a GUI subprocess that does **not** inherit your interactive shell's environment. `is_local_mode()` resolves the persisted mode record, then `service_url`, then PG credentials, via `~/.config/nexus/config.yml`, never `~/.zshrc` or `~/.bashrc` exports. (It does NOT key on API keys: `VOYAGE_API_KEY` is not a client credential at all, because the client does no embedding.) So a machine whose cloud configuration lives only in shell exports runs the extension in **local mode** (bge-768 local embedder), even though your CLI in a terminal resolves cloud mode fine, and the bge-768 local query cannot match cloud voyage-1024 collections.

  **Symptom: a named, loud error, never a silent empty result.** The search or query tool's response text, readable directly in the Claude Desktop chat, starts with `this install's current query-side embedding mode (<mode>) cannot serve N of the targeted collection(s): ...`. It names, for each affected collection, the model it was written with and this process's actual serving mode (`onnx-local` for the footgun above). The same message names BOTH remedies below by case, so read it before picking one:

  - **Managed/cloud service intended** (this footgun): persist the cloud config via `nx config set service_url <url>` and `nx config set service_token <token>` (or the interactive wizard, `nx config init`; there is no `nx init --cloud` flag), then fully **quit and relaunch Claude Desktop** so the extension re-spawns and re-reads `config.yml`. A terminal `nx config set` alone does nothing for an already-running `.mcpb` process.
  - **Local install with Voyage embeddings intended**: the already-running service has not picked up `NX_VOYAGE_API_KEY` (it is read only at process spawn). Set it in the SERVICE's own environment and restart the service: `nx daemon service stop`, then `nx daemon service start`.

  **Cloud credentials** are the managed nexus-service endpoint plus either a mint credential and its tenant (`NX_SERVICE_URL` + `NX_MINT_TOKEN` + `NX_MINT_TENANT`, saved as `service_url`, `mint_token` and `mint_tenant`) or a static service token (`NX_SERVICE_URL` + `NX_SERVICE_TOKEN`); the setup page and `nx config init` ask for the kind you hold. Embedding runs server-side, so you do **not** supply a Voyage key.

  > **Managed-cloud Desktop (the working path):** persist the endpoint and token to `config.yml` with `nx config set service_url <url>` and `nx config set service_token <token>` (or `nx config init`). Resolution is env-first-then-`config.yml`, so the `.mcpb` (which never sees your shell env) picks the persisted values up on relaunch; a terminal session with `NX_SERVICE_*` exported still wins there. See [Managed-Cloud Credentials](configuration.md#managed-cloud-credentials). For a **local** install there is no footgun: `nx init` writes the token to `~/.config/nexus/pg_credentials` and the service is discovered through its lease.

  Then fully quit and relaunch Claude Desktop so the extension re-spawns and re-reads `config.yml`. **Verify** it took: search for something specific and ask for the top `file:line` results with scores; confirm the cited locations are real (a great-sounding answer is not proof, because the model can reconstruct from `store_get` or full-text search even when vector search is skipping), and confirm the search or query response text no longer opens with `this install's current query-side embedding mode (...) cannot serve`. On a fresh machine with no CLI you only get local mode (bge-768). That is fine for content you index locally at 768 dimensions, but it does not reach existing cloud 1024-dimension collections until the credentials are in `config.yml`.

  A different failure shape: one stale, orphaned collection (for example named `…minilm-l6-v2-384…` but storing 1024-dimension vectors, left over from an earlier embedder generation) is tolerated when other targeted collections are healthy. The search skips it and logs `collection_search_failed` at WARNING, and the CLI and MCP responses both name it, so a partial result is never mistaken for a complete one. Delete it with `nx collection delete <name>`. If a search's entire targeted scope is that kind of orphan, the search raises the same named error as the mode mismatch above, instead of returning an empty result.
- **Cowork SDK bridge dropped a tool call**: rare. Run `nx daemon service status`, then `nx memory list -p _cowork_test`. [Desktop surface checks](runbooks/desktop-surface-checks.md) has the full recipe.

Maintainers: the manual Cowork round-trip check and the state of Desktop validation are in [Desktop surface checks](runbooks/desktop-surface-checks.md).
