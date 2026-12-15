# Nexus

**Nexus gives AI coding agents a shared, lasting memory of your project.** It indexes your code and documents so agents find things by meaning, not keywords, and it keeps the decisions they reach as records you can read and review. Everything runs on your machine: no account, no API key, no database to install.

[![CI](https://github.com/Hellblazer/nexus/actions/workflows/ci.yml/badge.svg)](https://github.com/Hellblazer/nexus/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/conexus)](https://pypi.org/project/conexus/)
[![Python versions](https://img.shields.io/pypi/pyversions/conexus)](https://pypi.org/project/conexus/)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)

**Install:** follow the [install guide at hellblazer.github.io/nexus](https://hellblazer.github.io/nexus/). It has a version for Claude Code, for the `nx` CLI alone, and for Claude Desktop, on macOS, Linux and Windows. On macOS, Nexus needs macOS 14 or later on Apple Silicon (the embedder runtime, onnxruntime, ships only macOS 14 wheels from 1.24 on). Windows 11 x64 is supported, with the limits listed in the [Windows install guide](https://github.com/Hellblazer/nexus/blob/main/docs/windows-install.md#what-is-not-supported-or-not-measured).

The package on PyPI is `conexus`. The command it installs is `nx`.

Search and storage need no key. The steps that call a language model (the `nx_answer` operators, aspect extraction, topic labels) use the Claude Code CLI when it is installed, and otherwise an Anthropic API key you set with `nx config set anthropic_api_key`.

## Install

There are two routes, and both end in the same install.

**Route one: run one command in a terminal.** It installs [uv](https://docs.astral.sh/uv/) if you do not have it, installs the `nx` command, adds the plugin to Claude Code when `claude` is on your PATH, and asks you one question before it downloads anything. With Local it asks a second, whether to start at login.

On macOS and Linux:

```bash
curl -LsSf https://hellblazer.github.io/nexus/install.sh | sh
```

On Windows, in a normal PowerShell window:

```powershell
irm https://hellblazer.github.io/nexus/install.ps1 | iex
```

To skip the question, add a flag: `--local`, `--cloud` or `--cli-only`, and with `--local` also `--autostart` or `--no-autostart`. The script installs PDF support too; add `--slim` to leave it out. It also installs beads (`bd`) when it is missing; add `--no-beads` to skip that. On macOS and Linux put the flags after `sh -s --`, for example `curl -LsSf https://hellblazer.github.io/nexus/install.sh | sh -s -- --local --no-autostart`. The `iex` form cannot take flags, so on Windows run the script as a script block: `& ([scriptblock]::Create((irm https://hellblazer.github.io/nexus/install.ps1))) --local --no-autostart`.

When the script asks whether the service should start at login, the answer is No unless you type `y`. If you press Enter at the question, or the script has no terminal, it installs the `nx` command only. `/conexus:setup` in Claude Code, or `nx init` (Local) or `nx config init` (Cloud) in a terminal, sets up a service later.

The script does not need Git, but Claude Code fetches the plugin with Git, so install Git first if you want the script to add the plugin. On Linux the script installs the CPU build of torch, because the GPU build adds about 4.5 GB that Nexus does not use; `NX_TORCH_BACKEND` chooses another build. If the build stops with "unexpected argument '--torch-backend'", your `uv` is too old for that option: run `uv self update` and run the script again.

**Route two: install uv, add the plugin, answer one question.** Install `uv` (and git, if you do not have it), then start `claude` and type these two lines inside Claude Code, not in the terminal:

```
/plugin marketplace add Hellblazer/nexus
/plugin install conexus@nexus-plugins
```

When the install finishes, run `/reload-plugins` or start a new session. In that session Claude tells you that Nexus is not installed and asks the question. If you answered Not now or want to answer later, type `/conexus:setup`. Setup runs in the background. When Claude says it is done, reconnect the `nexus` server (`/mcp`, the server, Reconnect) or start a new session.

In Claude Desktop, install `uv`, open Customize → Plugins, add the marketplace `Hellblazer/nexus`, install `conexus`, and say "Set up Nexus" in a conversation. When setup is done, quit Desktop fully and open it again; a new conversation keeps the old server. If you added `Hellblazer/nexus` before, remove it and add it again first. An older copy has no setup tool. Do not type `/conexus:setup` in Desktop; it lists the plugin's skills, not its commands. To update the plugin in Desktop, remove the marketplace and add it again.

**The question.** Route two asks it with these four choices. The script asks the same question without Not now, because typing the command is your permission to install:

| Choice | What happens | Download |
|---|---|---|
| Local | Install the CLI and run a Nexus service on this machine | about 0.8 GB down (1.0 GB on Linux); 2.6 to 2.9 GB on disk |
| Cloud | Install the CLI and connect it to a managed service you have an address, token and tenant for | about 0.5 GB down (0.6 GB on Linux); 1.9 to 2.2 GB on disk |
| CLI only | Install the CLI and decide about a service later | about 0.5 GB down (0.6 GB on Linux); 1.9 to 2.2 GB on disk |
| Not now | Nothing is installed | none |

These sizes include PDF support (MinerU and torch), which the script and the setup tool install by default. They were measured on 7.89.0 on macOS and Linux; Windows was not measured. The script's `--slim` and the setup tool's `slim` leave PDF support out, which takes about 0.27 GB less off the download on macOS (0.37 GB on Linux) and 1.0 GB less off the disk on macOS (1.3 GB on Linux). A slim install gets PDF support the first time you index a PDF: about 272 MB down on macOS and 374 MB on Linux, and 1.0 GB on disk on macOS and 1.3 GB on Linux. A bare `uv tool install conexus` gets it after `nx self install`. The Claude Desktop extension gets it from its Include PDF support setting, which is off by default. The model weights (about 1.2 GB) download with the first PDF index. [PDF support](docs/getting-started.md#pdf-support-installs-on-first-use) has the details: installing it ahead of time, working offline, and the exit codes.

`uv` also keeps a download cache that shares most files with the install, about 2.1 GB on Linux and 1.9 GB on macOS after a first install (running the macOS script adds about 0.83 GB for its throwaway bootstrap environment). `uv cache clean` empties it but frees only the files the install does not share. The [install guide](https://hellblazer.github.io/nexus/#before) has the requirements, the Windows path, the Claude Desktop extension, and how to index your first repository.

## Install by hand

Use these commands when a route above fails, or when you want each step yourself. The common case is Claude Code on macOS or Linux, with `uv` and git already installed.

```bash
uv tool install conexus --python 3.12   # install nx; Python 3.12 and 3.13 work, 3.14 does not yet
nx self install                         # move nx to the layout Nexus manages
nx init                                 # download and start the storage service; answer yes to start at each login (route one defaults to no)
nx doctor                               # no line may show ✗; read every ⚠ line
```

The commands are the same on every platform. A bare `uv tool install conexus` carries no torch, so Linux needs no extra flag here; the PDF install described above names the CPU build of torch for you.

No line of `nx doctor` may show ✗, except "Vector service (/v1/vectors)" on a CLI-only install, which shows ✗ until you set up a service; read every ⚠ line. A ⚠ row is a soft warning and does not change the exit code. Right after `nx self install`, `Orphan uv install` is expected: it clears when a later `nx self install` or `nx self gc` removes the old uv copy once nothing runs from it.

If `nx` is not found after the first command, put `~/.local/bin` on your PATH (`uv tool update-shell` does it). On Windows, `nx self install` adds `tools\bin` to your user PATH, so open a new PowerShell window afterwards and restart Claude Code if it was open.

Then add the plugin with the two lines from route two.

## Update, remove, problems

- **Update:** run `nx self install` (it builds the new version beside the running one), then `nx upgrade` (it updates the engine, the data and the plugins, and, when you run it yourself, restarts a running storage service on the new version). Do not update with `uv tool install conexus`: it builds a second copy that Nexus does not use, and with `--force` it also takes the `nx` shims back and drops the `[local]` extra. Details: [Update Nexus](https://hellblazer.github.io/nexus/#update).
- **Remove:** [Remove Nexus completely](https://hellblazer.github.io/nexus/#uninstall) covers exporting your knowledge first, removing the Claude integration, and deleting the service and data.
- **Problems:** see [Problems](https://hellblazer.github.io/nexus/#problems). If nothing there helps, paste the [recovery runbook](https://gist.github.com/Hellblazer/08f0a615e3d73e47d8062bce4829b611) as the first message of a Claude Code session. It checks the install step by step and asks before it changes any data.

## What you installed

With Local, one service runs on your computer: Postgres 17 with pgvector, holding three stores. With Cloud, a managed service holds them. Scratch lasts one session. Memory holds project facts. Knowledge holds everything you index: code, documents, PDFs, and the decisions you record. With Local, the search model runs on your machine, so your data does not leave it.

Once a day the MCP server sends one message with six values: a random install id, the conexus version, the install mode, operating system, CPU type, and Python version. No hostname, paths, collection names, or content. The service also keeps a keyed fingerprint of the network address the message came from, never the address itself; see the [privacy policy](docs/privacy-policy.md). `nx telemetry off` stops it; `nx telemetry status` shows the setting.

## Learn

- [Getting started](https://hellblazer.github.io/nexus/getting-started.html): your first search, memory, scratch, knowledge and an RDR, all done inside Claude Code.
- [The Conexus Tutorial](https://hellblazer.github.io/nexus/tutorial.html): the two tutorial tracks, which one to take first, what each lesson asks of you, what it costs, what it leaves on your machine, and how to clean up.
- [Working with RDRs](https://hellblazer.github.io/nexus/rdr.html): record a decision before you build.
- [Research with Nexus](https://hellblazer.github.io/nexus/research.html): what you say to Claude at each step of research work, and what you see.
- [How New Research Shapes Nexus](https://hellblazer.github.io/nexus/research-in-nexus.html) follows an idea from a paper on indexing through the experiment that helped us decide what to change.
- [From 7.6.1 to 8.1.2](https://hellblazer.github.io/nexus/journey-from-7-6-1.html): what changed in Nexus between 7.6.1 and 8.1.2, theme by theme, and what an upgrade from 7.6.x needs.
- [From 8.1.2 to 8.5.15](https://hellblazer.github.io/nexus/journey-from-8-1-2.html): what changed between 8.1.2 and 8.5.15, grouped by what you notice, and what an upgrade from 8.1.x needs.
- [The Nexus Tuple Space](https://hellblazer.github.io/nexus/tuple-space.html): how sessions, agents, and hooks coordinate.
- [Coordination](https://hellblazer.github.io/nexus/coordination.html): how sessions and agents coordinate through the tuple space, and which steps the hooks, the channel, and Claude each do.
- [How Agents Build and Ship Nexus](https://hellblazer.github.io/nexus/how-agents-ship.html): how agent sessions, the conexus instance, GitHub and a second build machine coordinate through the tuple space to build, test, review and release Nexus.
- [CLI reference](https://github.com/Hellblazer/nexus/blob/main/docs/cli-reference.md), [architecture](https://github.com/Hellblazer/nexus/blob/main/docs/architecture.md), [storage tiers](https://github.com/Hellblazer/nexus/blob/main/docs/storage-tiers.md), and the [docs tree](https://github.com/Hellblazer/nexus/blob/main/docs/README.md).
- [Managed service](https://github.com/Hellblazer/nexus/blob/main/docs/managed-onboarding.md), for a hosted deployment with server-side embeddings.

## Push delivery into your session (Claude Code channels)

A message that arrives while you are away waits until your next prompt, when a hook delivers it. Claude Code's channel preview can push it into a running session instead, but only when you launch the session with a channel flag every time. [Tuple space: turning on push delivery](https://github.com/Hellblazer/nexus/blob/main/docs/tuple-space.md#setup-turning-on-push-delivery) has the steps, and [Coordination](https://hellblazer.github.io/nexus/coordination.html#channel) explains what the channel does.

## License

Nexus, the `nx` command, and the plugin are free to use. The license covers the Nexus code only. Everything you make with it is yours: the repositories you index, the notes and memory Claude keeps, the documents you store, the RDRs you write, and anything Claude produces in a session are not covered by this license and carry no obligation from it.

The code is AGPL-3.0-or-later ([LICENSE](https://github.com/Hellblazer/nexus/blob/main/LICENSE)). That matters only if you modify Nexus itself and offer the modified version to others. Commercial licenses are available for organizations that need other terms; see [LICENSING.md](https://github.com/Hellblazer/nexus/blob/main/LICENSING.md).
