# Install and First Steps

## Prerequisites

- **Python 3.12 or 3.13.** Python 3.14 is not supported yet. You do not need to install Python yourself: the install command names its interpreter (`--python 3.12`) and `uv` downloads it.
- **[uv](https://docs.astral.sh/uv/)**, the Python package manager. Route one under [Install](#install) installs it for you; route two needs it first.
- **git**, to index repositories and for Claude Code to fetch the plugin. The CLI and the service run without it.
- **A supported machine**: an Apple Silicon Mac on macOS 14 or later, Linux on x86-64 or arm64, or Windows 11 on x64. Nexus ships its own PostgreSQL and never uses one you installed. The bundle exists for those four targets only, so an Intel Mac or Windows on ARM cannot run a local install: `nx init` stops and says so. macOS 14 is the floor because the embedder runtime (onnxruntime) ships only macOS 14 wheels from version 1.24 on. On macOS 13 or earlier the install fails with a platform-tag error. Windows has its own limits: see [Installing nexus on Windows](windows-install.md) and [What is not supported or not measured](windows-install.md#what-is-not-supported-or-not-measured).
- **Memory.** Plan for about 1.2 GB of RAM when the service is idle and 4 to 5 GB while you index a large repository. The engine process holds almost all of it.

No GPU is needed, and none is used. Search embeds with a bundled model on the CPU.

## Install

There are two routes, and both end in the same install. The [install guide on the site](https://hellblazer.github.io/nexus/) shows them per operating system.

**Route one: run one command in a terminal.** It installs `uv` if you do not have it, installs the `nx` command, adds the plugin to Claude Code when `claude` is on your PATH, and asks you one question before it downloads anything. With Local it asks a second, whether to start at login.

```bash
curl -LsSf https://hellblazer.github.io/nexus/install.sh | sh        # macOS and Linux
```

```powershell
irm https://hellblazer.github.io/nexus/install.ps1 | iex             # Windows, normal PowerShell window
```

To skip the question, add a flag: `--local`, `--cloud` or `--cli-only`, and with `--local` also `--autostart` or `--no-autostart`. On macOS and Linux put the flags after `sh -s --`:

```bash
curl -LsSf https://hellblazer.github.io/nexus/install.sh | sh -s -- --local --no-autostart
```

The `iex` form cannot take flags, so on Windows run the script as a script block:

```powershell
& ([scriptblock]::Create((irm https://hellblazer.github.io/nexus/install.ps1))) --local --no-autostart
```

When the script asks whether the service should start at login, the answer is No unless you type `y`. If you press Enter at the question, or the script has no terminal, it installs the `nx` command only. `/conexus:setup` in Claude Code, or `nx init` (Local) or `nx config init` (Cloud) in a terminal, sets up a service later.

The script does not need Git, but Claude Code fetches the plugin with Git, so install Git first if you want the script to add the plugin. The script installs PDF support too; add `--slim` to leave it out. It also installs beads (`bd`) when it is missing, with beads' own installer, which checks the release archive against its `checksums.txt` and needs no admin rights (if that download fails it may try `go install` or a source build, which take minutes); add `--no-beads` to skip that. If the build stops with "unexpected argument '--torch-backend'", your `uv` is too old for that option: run `uv self update` and run the script again. Check the result with `nx doctor`; how to read it is under [Install by hand](#install-by-hand).

**Route two: install `uv`, add the plugin, answer one question.** Install `uv` (and git, if you do not have it), then add the plugin in Claude Code:

```
/plugin marketplace add Hellblazer/nexus
/plugin install conexus@nexus-plugins
```

When the install finishes, run `/reload-plugins` or start a new session. In that session Claude tells you that Nexus is not installed and asks the question. If you want to answer later, type `/conexus:setup`. Setup runs in the background. It does not install `bd` (beads); `nx doctor` notes that and prints the install commands. When Claude says it is done, reconnect the `nexus` server (`/mcp`, the server, Reconnect) or start a new session. Check the result with `nx doctor`; how to read it is under [Install by hand](#install-by-hand).

In Claude Desktop, add the plugin in Customize → Plugins, then say "Set up Nexus" in a conversation. When setup is done, quit Desktop fully and open it again; a new conversation keeps the old server. If you added `Hellblazer/nexus` before, remove it and add it again first. An older copy has no setup tool. Do not type `/conexus:setup` in Desktop; it lists the plugin's skills, not its commands. To update the plugin in Desktop, remove the `Hellblazer/nexus` marketplace and add it again.

**The question.** Route two asks it with these four choices. The script asks the same question without Not now, because typing the command is your permission to install:

| Choice | What happens | Download |
|---|---|---|
| Local | Install the CLI and run a Nexus service on this machine | about 0.8 GB down (1.0 GB on Linux), 2.6 to 2.9 GB on disk |
| Cloud | Install the CLI and connect it to a managed service you have an address, token and tenant for | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| CLI only | Install the CLI and decide about a service later | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| Not now | Nothing is installed | none |

These sizes include PDF support (MinerU and torch), which the script and the setup tool install by default. They were measured on 7.89.0 on macOS and Linux: the download is the wheels in the lock, the Python and, for Local, the service and its models; the sizes on disk are the install itself. Windows was not measured. The script's `--slim` and the setup tool's `slim` leave PDF support out (about 0.27 GB less to download on macOS, 0.37 GB on Linux; 1.0 GB less on disk on macOS, 1.3 GB on Linux), and the first PDF you index then installs it; see [PDF support](#pdf-support-installs-on-first-use). `uv` also keeps a download cache that shares most files with the install, about 2.1 GB on Linux and 1.9 GB on macOS after a first install (running the macOS script adds about 0.83 GB for its throwaway bootstrap environment). `uv cache clean` empties it but frees only the files the install does not share. The service is the **nexus-service**: the native Postgres + pgvector + bge-768 backend that serves every persistent tier.

### Install by hand

Use these commands when a route above fails, or when you want each step yourself.

```bash
uv tool install conexus --python 3.12   # Python 3.12 and 3.13 work, 3.14 does not yet
nx self install                         # move nx to the layout Nexus manages
nx init                                 # download and start the storage service
nx doctor                               # no line may show ✗; read every ⚠ line
```

The commands are the same on every platform. Then add the plugin with the two lines from route two. These commands do not install `bd` (beads) either: `brew install beads`, or the commands `nx doctor` prints. To have the Python-side bge-768 embedder as well, install `"conexus[local]"` in the first command; the extra carries across `nx self install`. See [Embedding models](#embedding-models-optional).

`nx` must be on your PATH. On macOS and Linux that means `~/.local/bin`; if `nx` is not found after the first command, `uv tool update-shell` puts it there. On Windows, `nx self install` adds `tools\bin` to your user PATH, so open a new PowerShell window afterwards and restart Claude Code if it was open. [Installing nexus on Windows](windows-install.md) has that platform's prerequisites.

`nx doctor` prints one row per check. No row may show `✗`: fix any that does (the command then exits 1, or 2 when nothing will start). The one exception is a CLI-only install, where "Vector service (/v1/vectors)" shows `✗` until you set up a service. A `⚠` row is a soft warning and leaves the exit code at 0, but read it. Right after `nx self install`, `Orphan uv install` is expected: the old uv copy is registered for removal, and a later `nx self install` or `nx self gc` removes it once nothing runs from it.

### PDF support installs on first use

The script and the setup tool install PDF support (MinerU and torch) with everything else. A slim install gets it the first time you index a PDF. A bare `uv tool install conexus` does not: its first PDF index stops with exit 69 and "Run: nx self install", which moves the tree onto the generation layout and brings PDF support with it. The Claude Desktop extension gets it from its Include PDF support setting instead (off by default, applied at the extension's next start).

Where `nx` installs it on first use, it installs it into a new generation and runs your command again there. You see one line on stderr naming the size (about 272 MB down on macOS and 374 MB on Linux; 1.0 GB on disk on macOS and 1.3 GB on Linux) and uv's progress. Later upgrades keep it. To install it ahead of time, for instance before going offline, run `nx self install --extras pdf`. That installs the stack and fetches no model weights.

The model weights (about 1.2 GB, from a Nexus release asset into `~/.cache/nexus/mineru`) download as a visible step before the first page of the first PDF index. To fetch them ahead of time, run `nx mineru start` once or index one PDF. Offline with no weights, the command exits 75. Where GitHub is blocked, set `NX_MINERU_WEIGHTS_BASE_URL` to a mirror that holds the release assets.

If the install cannot run, the PDF command stops before it writes anything:

| Exit | Meaning |
|---|---|
| 69 | The install was refused, and the message names the command to run. Causes: a source checkout (`uv sync` carries the stack there), the Desktop extension with its setting off, a `uv tool` tree not yet moved to generations, a Windows machine without the Visual C++ runtime, or `NX_PDF_STACK=refuse` |
| 75 | The network failed. Retry |
| 70 | The installer failed |

A background run, such as the post-commit hook, never starts the download. It indexes code and prose, names the PDFs it held back, and exits 69. `nx doctor` counts them under "PDF support".

**GPU boxes.** torch arrives only with PDF support. On Linux the installers ask `uv` for the CPU build, so a box with an NVIDIA GPU does not download the CUDA build (about 4.5 GB more). Set `NX_TORCH_BACKEND` before `nx self install` to choose another build. The default is `cpu`, and `auto` picks a build from the NVIDIA driver. A driver that supports CUDA 12.6 to 12.8 needs `cu126`; a newer driver can use `cu129` or `cu130`. There is no `cu128` build for the torch Nexus pins, so `auto` on a driver that supports only CUDA 12.8 can fail to resolve: name `cu126` instead. macOS and Windows wheels carry no CUDA payload, so nothing is chosen there.

## Use it (no API keys needed)

On Local, everything below works immediately, with no accounts and no network. On Cloud, finish [Cloud mode](#cloud-mode-optional) first.

### Index and search a repo — permanent semantic store (T3)

```bash
cd your-project
nx index repo .              # index with local ONNX embeddings
nx search "retry logic"      # semantic search, results grouped by topic
nx taxonomy status           # see auto-discovered topics and coverage
nx taxonomy review           # curate topic labels interactively (optional)
```

After indexing, Nexus automatically discovers topics across your codebase and groups search results by them. If the `claude` CLI is available, topics are also auto-labeled with human-readable names. Run `nx taxonomy status` to see what was discovered.

Auto-labeling is on by default (`taxonomy.auto_label: true` in `.nexus.yml`). To turn it off, or to exclude specific collections. Local mode already excludes code collections by default; a `local_exclude_collections` key replaces that default, so name the content type beside it if you still want code excluded:

```yaml
# .nexus.yml
taxonomy:
  auto_label: false                          # disable AI label generation
  local_exclude_collections:                 # skip these in local mode
    - docs__myrepo
  local_exclude_content_types: [code]        # keep the default code exclusion
```

Common search flags: `--n 20` (result count; also `-m` and `--max-results`), `--json`, `--files` (paths only), `-c` (show matched text), `--corpus code` (which collection group to search: `code`, `docs`, `knowledge`, ...). `--hybrid` blends git frecency into the ranking for code corpora. `--lexical` adds exact-text hits to the results, which finds a rare identifier that a semantic search misses. They do different jobs despite the similar names.

### Scratch — ephemeral inter-agent context (T1)

```bash
nx scratch put "working hypothesis: the cache TTL is too short"
nx scratch list
nx scratch search "cache"
```

### Memory — persistent project notes (T2)

```bash
nx memory put "auth uses JWT with 24h expiry" -p myproject -t auth-notes
nx memory search "JWT" -p myproject
nx memory get -p myproject -t auth-notes
```

### Catalog — document registry and link graph (optional)

```bash
nx catalog search "auth"       # find documents by metadata
nx catalog show "auth module"  # full entry with all links
nx catalog links "paper X"     # explore the citation/implementation graph
```

The catalog tracks every indexed document and the relationships between them. It is populated automatically when you index repos and PDFs; there is no separate init or setup step (`nx catalog setup` and `init` are retired and only explain this). The catalog lives in the nexus service's Postgres, the same database that holds T2 and (for local-service users) T3, so it is as durable as that service's storage.

The enhanced `query` MCP tool uses catalog metadata for scoped search — `query(question="...", author="Fagin")` searches only that author's collections in a single call.

See [Document Catalog](catalog.md) for details.

### Embedding models (optional)

Local mode embeds with the on-device bge-768 model (768 dimensions) that the service provisions by default. A bundled minilm-384 model stays as a fallback that needs no download. A local install can embed with Voyage AI instead: see [CLI reference § Local mode with Voyage](cli-reference.md#nx-init). Set the API key and also switch `local.embed_model`. Setting only the key mismatches the client and the service, and every request fails with HTTP 422. One running service embeds with one model at a time. Both modes rerank on the server: bge-768 mode with an `ms-marco-MiniLM` cross-encoder, Voyage mode with `rerank-2.5`.

The Python-side bge-768 embedder is a separate thing. Only non-service local indexing paths use it; the service embeds with bge-768 on its own side. To add it to an existing install, run `nx self install --extras local`. It merges with the extras already installed. To have it from the first install on the by-hand route, install `"conexus[local]"` in the first command (`uv tool install "conexus[local]" --python 3.12`) and then run `nx self install`; the extra carries across. The generation's receipt records the extra, and every later `nx self install` carries it forward.

## Claude Code plugin (optional)

The conexus plugin gives Claude Code agents access to all three storage tiers, 10 specialized agents, and skills covering the RDR lifecycle, plan-centric retrieval, and development workflows.

```bash
/plugin marketplace add Hellblazer/nexus
/plugin install conexus@nexus-plugins
```

With no `nx` command on the machine, the plugin asks the question under [Install](#install) in the first session after you add it and installs what you choose. After installing, run `/conexus:nx-preflight` to verify all plugin dependencies are present.

See [plugin documentation](https://github.com/Hellblazer/nexus/blob/main/conexus/README.md) for the full agent/skill reference. For local development from a repo checkout:

```bash
claude --plugin-dir ./conexus
```

(For the Serena/Context7 companion plugin, add `--plugin-dir ./sn` as well.)

## Cloud mode (optional)

In managed-cloud mode there is no local service and no local Postgres. `nx` talks HTTPS to a hosted nexus service that owns its cloud Postgres + pgvector and embeds on the server with Voyage AI (1024 dimensions, with cross-chunk context). You do not supply a Voyage key; the service owns it. [Managed service onboarding](managed-onboarding.md) has the full setup.

### 1. Point nx at the managed service

Set the service endpoint and your bearer token in the environment:

```bash
export NX_SERVICE_URL=https://api.conexus-nexus.com   # or your provider's URL
export NX_SERVICE_TOKEN=<your-managed-service-token>
```

Both are required with a static token. An account that holds a mint credential sets `NX_MINT_TOKEN` and `NX_MINT_TENANT` instead; see [Managed-Cloud Credentials](configuration.md#managed-cloud-credentials). Mode detection never reads the token by itself, so a box that exports only `NX_SERVICE_TOKEN` resolves to local mode and the token is silently ignored. `NX_SERVICE_URL` is what switches `nx` into managed mode; the URL is deliberately never defaulted for mode resolution, even on the default deployment. `nx` reads both from the environment, so persist them in your shell profile or your process manager. To force local mode even when cloud credentials exist, set `NX_LOCAL=1`.

### 2. Verify

```bash
nx doctor
```

Read the result as described under [Install by hand](#install-by-hand): no row may show `✗`.

### 3. Index and search

```bash
nx index repo .
nx search "how does authentication work"
nx search "retry logic" --corpus code
nx search "API changelog" --corpus docs
nx search "database pool" --hybrid       # semantic, re-ranked by git frecency
nx search "resolve_active_session_id" --lexical   # semantic + exact-text hits
```

Topics are discovered and labeled automatically after indexing. Search results are grouped and boosted by topic. Check `nx taxonomy status` to see the topic map for each collection.

## Upgrading an existing install

<a id="upgrading-an-existing-install-skip-this-if-this-is-your-first-install"></a>

```bash
nx self install               # 1. install the new version (keeps your extras, e.g. [local])
nx upgrade                    # 2. update the engine, the data and the plugins
```

Run both steps, every time. Step 1 builds a new generation under `~/.local/share/nexus/tools/gen-<stamp>` and repoints `current`. Running processes keep their old tree and move to the new one at their next start, so it is safe with Claude Code sessions open, the service up, and an index in flight.

Step 2 installs the engine the new version pins, carries PDF support forward, restarts a running storage service on the new version (when you run it yourself; see below), walks any pending data step, and updates the plugins. You can run it again safely. `nx doctor` shows what is pending; `nx upgrade --dry-run` previews without changing anything.

If this nx is still the older `uv tool install` copy, step 1 moves it onto the generation layout: it builds the first generation, repoints the `nx` shims, and registers the uv copy for removal. `nx doctor`'s *Generation layout* row tells you which layout you have.

Do not upgrade with `uv tool install conexus` or `uv tool upgrade conexus`. Neither upgrades a generation install: they build or refresh a second copy that Nexus does not use. `uv tool upgrade` (once a newer release exists) and `uv tool install --force` also take the `nx` shims back, and `--force` drops the `[local]` extra. If the shims were taken, run `nx self install`: it puts them back and keeps the extra. Never run `uv tool uninstall conexus` on a generation install. Search over existing collections does not depend on the extra, because the service embeds on its own side.

`nx upgrade` decides everything itself. A step that would bill you for re-embedding would ask first (`--yes` or `NX_ASSUME_YES=1` pre-approves it); none does today. A source collection that has vanished is deferred, not guessed, and rollback is always yours to invoke.

If you update the plugin with `/plugin update`, the next Claude Code session upgrades the CLI to match in the background. That background upgrade does not restart the storage service; run `nx upgrade` yourself for that, or to do the whole upgrade now.

### Upgrading from a pre-Postgres install

An install that still holds a ChromaDB store (5.x, or 6.x that never migrated) cannot go straight to a current release. A current release does not look for it. Migrate on `conexus==6.18.1`, the last release that carries the migration, against a local engine, then upgrade to current. Install that release with `nx self install --version 6.18.1` on a generation install, or `uv tool install conexus==6.18.1` on a legacy uv install. Do not run `nx upgrade` on a current release over a pre-Postgres store: it migrates nothing and searches look empty, but nothing is lost. [Migration Runbook § Installs that predate Postgres](migration-runbook.md#installs-that-predate-postgres) has the steps and the settings to clear first, and [§ Getting that data into the managed cloud](migration-runbook.md#getting-that-data-into-the-managed-cloud) covers a move to the cloud.

### Beads (`bd`) task tracking

The conexus skills and agents use `bd`, so route one installs it and `nx doctor` notes when it is missing (route two and the by-hand route do not install it: run `brew install beads`, or use the commands `nx doctor` prints). When `bd` (or its Claude Code plugin) is on this machine, both `nx init` and `nx upgrade` install or refresh a small, generic `PRIME.md` at `bd`'s machine-wide user config path. `bd` reads it when a repo has no `.beads/PRIME.md` of its own (which always wins when present). This applies to **every beads repo on this machine**, not just this one, and `bd` 1.2.x still appends its own `bd remember` memories after this file. Nexus never overwrites a file you edited by hand. Opt out with `--no-beads-prime` on either command, or persistently with `nx config set beads_prime.manage false`; deleting the file restores `bd`'s own default. See [CLI Reference](https://github.com/Hellblazer/nexus/blob/main/docs/cli-reference.md#nx-init) § nx init for the full contract.

## Troubleshooting

**The plugin is added but Claude shows no Nexus tools** — The `nx` command is not installed, or setup has not finished. In Claude Code type `/conexus:setup`. In Claude Desktop say "Set up Nexus". After setup is done, in Claude Code reconnect the `nexus` server (`/mcp`) or start a new session; in Claude Desktop quit the app fully and open it again, because a new conversation keeps the old server.

**`nx` command not found** — On macOS and Linux, make sure `~/.local/bin` is on your PATH; that is where the `nx` entry point lives (`NX_BIN_DIR` moves it). On Windows, `nx` comes from `%USERPROFILE%\.local\share\nexus\tools\bin`: open a new window after `nx self install`, because terminals that were already open keep the old PATH. If the directory is on PATH and `nx` still does not resolve, `ls -l ~/.local/bin/nx` says which layout you are on. A small shell script is a nexus-owned generation shim. A symlink into `~/.local/share/uv/tools/` is the older uv-tool layout. Run `nx self install` from any working `nx`. If nothing is installed yet, run `uv tool install conexus --python 3.12` and then `nx self install`.

**`nx` resolves but nothing starts** — On the generation layout every command reads `~/.local/share/nexus/tools/current` when it starts. A missing `current` makes the shims exit 70 and say "no current generation"; a `current` that points at a deleted directory fails with "not found". The shim cannot run `nx doctor` then, so use the newest generation's own program: `~/.local/share/nexus/tools/gen-<stamp>/bin/nx doctor` shows the *Generation layout* row, and `~/.local/share/nexus/tools/gen-<stamp>/bin/nx self install` builds a generation and repoints `current`. On Windows, see [Installing nexus on Windows](windows-install.md).

**Crash on startup (Python 3.14)** — Nexus needs Python 3.12 or 3.13. This is a symptom of the older uv-tool layout only: a generation install builds its own virtualenv at a supported Python every time, so it cannot land on 3.14. Check which interpreter your install uses with `head -1 $(which nx)` on the uv-tool layout. If it reports 3.14, rebuild the uv environment and then move onto a generation:

```bash
uv tool install conexus --force --python 3.12   # use "conexus[local]" here if you rely on the bge-768 embedder
nx self install                                 # moves onto a generation, installed at the versions the release's uv.lock resolved
```

A bare `uv tool install` resolves the dependencies afresh, unpinned; the `nx self install` after it is what pins them. `uv tool upgrade` reuses the existing environment's Python, so it does not switch from 3.14 to 3.12; that is why this one case needs `--force`. Because `--force` rebuilds from scratch, it drops optional extras, so name `"conexus[local]"` again if you use the bge-768 embedder. Do not use this on a generation install: it rebuilds the uv tree and takes the shims back without fixing anything, since the generation's own interpreter is already supported.

**`import voyageai` or Pydantic v1 error** — The tool is running under Python 3.14, so this is the same uv-tool-layout case as *Crash on startup* above and has the same fix.

**`nx index repo .` fails with a service-auth error** — In managed-cloud mode, indexing needs a reachable service and a valid `NX_SERVICE_TOKEN`. Export the token (`export NX_SERVICE_TOKEN=…`) and confirm the endpoint with `nx doctor`, or use local mode (run `nx daemon service start`, no token needed).

**`nx upgrade` or the service stops and says to run `nx backup`** — Your store holds old-format rows that the engine's first start would delete, so Nexus refuses to start the engine until a complete backup exists. Run `nx backup` now (a backup taken before the refusal does not count), then `nx daemon service start`. Do not run `nx upgrade` again: it can time out while it checks a large backup, and the start command has no time limit.

**First index is slow or hits a rate limit** — Large repos may take a few minutes. Add `--monitor` for per-file progress. Re-running is safe — unchanged files are skipped.

**`nx search` returns no results** — Run `nx doctor` to verify connectivity. If indexing was interrupted, re-run `nx index repo .` to resume.

**A `com.nexus.t2` LaunchAgent or `nexus-t2.service` unit fails at boot** — It is left over from an old install. `nx upgrade` removes it.

**Upgrading from an earlier version — topics missing from search** — Topic discovery runs automatically on new indexes. To populate topics for collections indexed before this feature was added, run:

```bash
nx taxonomy discover --all
```

## Next steps

- [CLI Reference](https://github.com/Hellblazer/nexus/blob/main/docs/cli-reference.md) — every command, every flag
- [Storage Tiers](https://github.com/Hellblazer/nexus/blob/main/docs/storage-tiers.md) — T1, T2, T3 architecture
- [Repo Indexing](https://github.com/Hellblazer/nexus/blob/main/docs/repo-indexing.md) — file classification, chunking, frecency
- [Configuration](https://github.com/Hellblazer/nexus/blob/main/docs/configuration.md) — config keys, environment variables, tuning
- [Taxonomy](https://github.com/Hellblazer/nexus/blob/main/docs/catalog.md#topic-taxonomy) — topic discovery, auto-labeling, and search clustering
- [RDR Overview](https://github.com/Hellblazer/nexus/blob/main/docs/rdr.md) — decision tracking with Research-Design-Review
