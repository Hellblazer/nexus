# Installing nexus on Windows

Native Windows 11 on x64 runs the full local stack: the `nx` client, the nexus
engine, PostgreSQL with pgvector, and the conexus plugin in Claude Code. Some
setups are not supported; see
[What is not supported or not measured](#what-is-not-supported-or-not-measured).
Run every command in a normal (not elevated) PowerShell window.

## Before you start

- **Windows 11 on x64.** Windows on ARM is not supported, because there is no
  engine build for it. Windows 10 is not supported either.
- **You need no administrator rights.** Every step installs per user. Git is the
  one place to take care: the Git for Windows installer always asks for
  elevation, so step 2 uses PortableGit instead.
- **Application control can block the install.** If an administrator enforces
  AppLocker's default rules or a WDAC (App Control for Business) policy, a
  standard account cannot run the uv and Claude Code installers, PortableGit, or
  any program installed under the user profile. An administrator has to allow
  them first. [Application control](#application-control) lists the rules.
- **Claude Code** is where the plugin lives. If it is not installed, run
  `irm https://claude.ai/install.ps1 | iex` in a new window first. Route one
  adds the plugin only when `claude` is on your PATH.
- **Smart App Control must not be on.** It blocks the unsigned binaries nexus
  installs. Check it in Windows Security, App & browser control.
  [Smart App Control](#smart-app-control) says what each state means and that
  turning it off can be permanent.
- **PDF support needs three Visual C++ runtime DLLs:** `msvcp140.dll`,
  `msvcp140_1.dll` and `msvcp140_atomic_wait.dll`. The engine and the
  PostgreSQL bundle carry all three. `nx init` and `nx upgrade` place them for
  you without administrator rights, beside the engine or under
  `%USERPROFILE%\.config\nexus\vcrt`. A machine that has none of them yet (for
  example a cloud-only machine before its first `nx upgrade`, or a machine that
  installs before `nx init` has run) builds nexus without PDF support, says so,
  and never refuses the install. Once `nx init` or `nx upgrade` has placed the
  DLLs, the first PDF you index installs PDF support. If the DLLs cannot be
  placed, that first PDF stops with a link, and the "PDF support" row in
  `nx doctor` shows what is missing. Microsoft's Visual C++ redistributable also
  supplies the DLLs, but it needs administrator rights. The base client, local
  embedding and the engine do not need them.
- **The Windows binaries are not signed.** See
  [Signing and SmartScreen](#signing-and-smartscreen).

## Two routes

Both routes end in the same install. Install Git first (step 2 below), because
Claude Code needs it to fetch the plugin and `nx doctor` warns when it is
missing. The route-one script does not need Git itself. If Claude Code does not
take the plugin, the script prints the two `/plugin` lines for you to type later.

**Route one: run one command.**

```powershell
irm https://hellblazer.github.io/nexus/install.ps1 | iex
```

The script installs `uv` if you do not have it, installs the `nx` command, and
adds the plugin to Claude Code when `claude` is on your `PATH`. It asks you one
question before it downloads anything. Typing the command is your permission to
install the `nx` command, so the question has no Not now choice. If you choose
Local, it asks a second question, whether the service should start when you sign
in. The answer is No unless you type `y`. If you press Enter at the question, or
the script has no terminal, it installs the `nx` command only. Later,
`/conexus:setup` in Claude Code, or `nx init` (Local) or `nx config init`
(Cloud) in a terminal, sets up a service.

The `iex` form cannot take flags. To skip the question, run the script as a
script block and add `--local`, `--cloud` or `--cli-only`. With `--local` you can
also add `--autostart` or `--no-autostart`:

```powershell
& ([scriptblock]::Create((irm https://hellblazer.github.io/nexus/install.ps1))) --local --no-autostart
```

**Route two: install `uv`, add the plugin, answer one question.** Install `uv`
(step 1 below), then add the plugin in Claude Code:

```
/plugin marketplace add Hellblazer/nexus
/plugin install conexus@nexus-plugins
```

When the install finishes, run `/reload-plugins` or start a new session. In that
session Claude tells you that Nexus is not installed and asks the question. To
answer later, type `/conexus:setup`. Setup runs in the background. When Claude
says it is done, reconnect the `nexus` server (`/mcp`, the server, Reconnect) or
start a new session. If you added `Hellblazer/nexus` before, remove it and add it
again first, because an older copy has no setup tool.

**The question.** Route two asks it with these four choices. The script asks the
same question without Not now:

| Choice | What happens | Download |
|---|---|---|
| Local | Install the CLI and run a Nexus service on this machine | about 0.8 GB down (1.0 GB on Linux), 2.6 to 2.9 GB on disk |
| Cloud | Install the CLI and connect it to a managed service you have an address, token and tenant for | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| CLI only | Install the CLI and decide about a service later | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| Not now | Nothing is installed | none |

These sizes include PDF support (MinerU and torch), which the script and the
setup tool install by default. The script's `--slim` and the setup tool's `slim`
leave it out (about 0.27 GB less down on macOS, 0.37 GB on Linux; 1.0 GB less on
disk on macOS, 1.3 GB on Linux), and the first PDF you index then fetches it. The
sizes are measured on 7.89.0 on macOS and Linux; Windows was not measured. The
download is the wheels in the lock, the Python and, for Local, the service and its
models. The sizes on disk are the install itself. `uv` also keeps a download
cache, about 2.1 GB on Linux and 1.9 GB on macOS after a first install (running
install.sh on macOS adds about 0.83 GB for its throwaway bootstrap environment,
2.7 GB in all). The cache shares files with the install, so it is not all extra
space. `uv cache clean` empties it but frees only the files the install does not
share.

If the first Claude Code session after the install shows no nexus context, start
a new session. The plugin's startup hooks can run out of time while `uv` prepares
their environment for the first time.

## Install by hand

Use these steps when a route above fails, or when you want to run each step
yourself.

### 1. Install uv

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

`winget install --id astral-sh.uv --scope user` works too. The first time you
use winget it asks you to accept its source agreements (answer `Y`). Open a new
PowerShell window afterwards so `uv` is on your PATH.

### 2. Install Git

`nx doctor` warns when git is missing, Claude Code fetches the plugin
marketplace with git, and Claude Code on Windows runs its Bash tool in Git Bash.
The Git for Windows installer asks for elevation (a UAC prompt) however you start
it: through winget, with `--scope user`, and with its `/CURRENTUSER` switch alike.
PortableGit, the same Git with Git Bash in a self-extracting archive, needs no
administrator rights. This block downloads the latest release, checks its SHA-256
against the one GitHub publishes, extracts it to
`%LOCALAPPDATA%\Programs\Git`, and puts its `cmd` folder on your user PATH:

```powershell
$ProgressPreference = 'SilentlyContinue'
$rel = Invoke-RestMethod https://api.github.com/repos/git-for-windows/git/releases/latest
$asset = $rel.assets | Where-Object name -Match '^PortableGit-.*-64-bit\.7z\.exe$'
Invoke-WebRequest $asset.browser_download_url -OutFile "$env:TEMP\PortableGit.exe" -UseBasicParsing
if ((Get-FileHash "$env:TEMP\PortableGit.exe").Hash -ne ($asset.digest -replace '^sha256:')) { throw 'PortableGit checksum mismatch' }
Start-Process "$env:TEMP\PortableGit.exe" -ArgumentList "-o`"$env:LOCALAPPDATA\Programs\Git`"", '-y' -Wait
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
[Environment]::SetEnvironmentVariable('Path', "$userPath;$env:LOCALAPPDATA\Programs\Git\cmd", 'User')
```

Open a new window afterwards. `git` then resolves to
`%LOCALAPPDATA%\Programs\Git\cmd\git.exe`, and Claude Code finds that Git Bash
without extra setup. If Claude Code reports that it cannot find Git Bash, set
`CLAUDE_CODE_GIT_BASH_PATH` to `%LOCALAPPDATA%\Programs\Git\bin\bash.exe`.

If you have administrator rights and prefer the installer,
`winget install --id Git.Git -e --source winget` works and puts Git on the
machine PATH. Approve the UAC prompt when it appears.

### 3. Install conexus and start the local stack

```powershell
uv tool install conexus --python 3.12
nx self install
```

uv downloads Python 3.12 for you. **If `uv tool install` fails with "untrusted
mount point (os error 448)",** a stale `python3.exe` in `%USERPROFILE%\.local\bin`
is hiding uv's managed Python. Add `--python-preference only-managed` to the
install command and run it again.

`nx self install` moves the install to the layout Nexus manages:

- Each version lives in its own folder under
  `%USERPROFILE%\.local\share\nexus\tools`.
- A `current` file names the version in use. It is a file, not a junction,
  because Windows 11's RedirectionGuard refuses a junction made without
  administrator rights.
- `tools\bin` holds small fixed launchers that run whatever `current` names.
  `nx self install` puts that folder at the front of your user PATH and prints a
  line saying so.

Upgrades then build the new version next to the running one and never replace a
file that a running process uses. The uv copy that `nx self install` replaces
stays until nothing runs from it. The next `nx self install`, `nx self gc`, or
the start of a Claude Code session with the plugin removes it, together with
uv's `nx.exe` launchers in `.local\bin`. Until then `nx doctor` shows one
amber row, "Orphan uv install", which is expected.

`nx self install` ends by telling you the next step: `nx init` on a machine
where nothing is set up yet, `nx upgrade` after it upgraded an existing install.
Programs started before the install, such as open terminals, Claude Code and MCP
hosts, still have the old PATH. Open a new window and restart Claude Code if it
is open. Then run:

```powershell
nx init --yes
```

`nx init` downloads the pinned engine and PostgreSQL bundle (signature-checked),
creates the local database, fetches the embedding model and the reranker, and
registers a Task Scheduler logon task, `NexusStorageService`, that starts the
stack when you sign in. Without `--yes` it asks before it registers the task.
On a fresh install, `nx init` also migrates the data itself. If it prints
"Upgrade-ladder convergence deferred", run `nx upgrade` once.

Check the result:

```powershell
nx doctor
nx daemon service status
```

`nx doctor` ends with "All checks passed", followed by a warning count when some
rows are amber. An amber row is a soft warning and does not fail the run. Right
after `nx self install`, "Orphan uv install" is the one to expect. Any other
amber or red row is worth reading. `status` should show `health: ok` and
`pg: up`.

### 4. Claude Code and the plugin

```powershell
irm https://claude.ai/install.ps1 | iex
```

Open a new window and add the plugin from the command line:

```powershell
claude plugin marketplace add Hellblazer/nexus
claude plugin install conexus@nexus-plugins
```

Then start `claude`. The first launch asks you to sign in with your Claude
account. The conexus hooks and MCP tools run against the local stack.

You can add the plugin from inside a session instead, then restart Claude Code:

```
/plugin marketplace add Hellblazer/nexus
/plugin install conexus@nexus-plugins
```

## Claude Desktop (chat and Cowork)

Claude Desktop is optional. Chat and Cowork read the plugins on your claude.ai
account, not the ones you installed in Claude Code, so step 4 does not cover
them. The plugin launches `nx-mcp` from the CLI install and talks to the stack
that step 3 started.

In Claude Desktop, open Customize → Plugins, add the marketplace
`Hellblazer/nexus`, and install `conexus`
([Desktop deployment](desktop-deployment.md)). If you added `Hellblazer/nexus`
before, remove it and add it again first, because an older copy has no setup tool.

With no CLI on the machine, open a conversation and say "Set up Nexus". Claude
shows the four choices from [Two routes](#two-routes) and asks which you want.
Desktop does not tell you when Nexus is missing, so you have to ask. Do not type
`/conexus:setup` in Desktop, because it lists the plugin's skills, not its
commands. To see progress, ask "Is Nexus set up yet?". When Claude says setup is
done, quit Claude Desktop fully and open it again, because a new conversation
keeps the old server. Or do steps 1 to 3 first.

The `conexus.mcpb` Desktop Extension is not a working route on Windows. Claude
Desktop registers no `.mcpb` file type, and the Customize → Plugins upload
dialog hides `.mcpb` files. Use the plugin marketplace instead.

## Stopping, starting and upgrading

- `nx daemon service stop` stops the engine and leaves PostgreSQL running.
- `nx daemon service stop --with-pg` stops PostgreSQL too.
- `nx daemon service start` starts the stack again, PostgreSQL included, without
  signing out.
- Signing out or restarting Windows stops the stack cleanly. The logon task
  starts it at the next sign-in.
- Remove the logon task with `nx daemon service uninstall --autostart`. That
  leaves the running stack up, so stop it as above. Put the task back with
  `nx daemon service install --autostart`.

### Upgrade

Upgrade with `nx self install`, then `nx upgrade`.

1. `nx self install` builds the new version beside the running one and never
   replaces files that a running process uses. It upgrades the program only. It
   also points the `NexusStorageService` logon task at the new version and says
   so. If it could not repoint the task, it prints a line that names
   `nx daemon restart-stale`; run that command. The running storage service keeps
   its old version.
2. `nx upgrade` then runs the migrations the new version needs and restarts a
   running storage service that is on an older version. Only an interactive
   `nx upgrade` restarts the service. `nx upgrade --auto`, `--skip-t3` and the
   Claude Code session hook leave it running. To move it by hand, sign out and in,
   or run `nx daemon service stop` and then
   `Start-ScheduledTask NexusStorageService`.

The old version stays on disk until nothing runs from it. A later
`nx self install` or `nx self gc` removes it. If you skipped `nx self install` in
step 3, the first `nx self install` converts the uv install the same way.

Do not use `uv tool install --force conexus` while the stack runs, because it
replaces files that the stack is using.

## Removing Nexus

Run these steps in order. Remove the plugin first if you added it
(`/plugin uninstall conexus@nexus-plugins` inside Claude Code). Then close every
Claude Code window. A running session keeps the Nexus servers open, and they hold
files that the next two commands remove. With a session still open,
`nx uninstall` cannot remove `.config\nexus`, and `uv tool uninstall conexus`
fails with "Access is denied".

To keep a copy of your data first, run `nx backup` while the stack is running. It
writes the whole database, memory included, to one file in `~/nexus-backups/`. `nx store export --all -o
<dir>` keeps only the knowledge store, one file per collection.

```powershell
nx uninstall --yes --remove-data
uv tool uninstall conexus
Remove-Item -Recurse -Force "$HOME\.local\share\nexus" -ErrorAction SilentlyContinue
Remove-Item -Force "$HOME\.local\bin\nx.exe", "$HOME\.local\bin\nx-mcp.exe", "$HOME\.local\bin\nx-mcp-catalog.exe", "$HOME\.local\bin\nx-session-end-launcher.exe", "$HOME\.local\bin\nx-hook.exe" -ErrorAction SilentlyContinue
```

`nx uninstall --yes --remove-data` does this:

- It stops the stack (PostgreSQL included) and the background workers nexus
  started: the aspect worker, topic labeling and MinerU.
- It removes the `NexusStorageService` task and `%LOCALAPPDATA%\nexus`.
- It takes `tools\bin` (and the older `tools\current\bin`) off your user PATH.
  The edit keeps every other entry as written, `%VAR%` entries included, and keeps
  the value's registry type. Windows that are already open keep their old PATH.
- It deletes `%USERPROFILE%\.config\nexus`, which holds the database, notes,
  plans and catalog, and `%USERPROFILE%\.cache\nexus`, which holds the search
  models and, once you have indexed a PDF, MinerU's model weights.
- It removes the `onnxruntime-java<n>` folder in your temp directory that the
  engine's last run left. It touches only a folder named `onnxruntime-java` plus
  digits, so a folder of yours such as `onnxruntime-java-backup` stays.
- It reports `%USERPROFILE%\.djl.ai\tokenizers`, which an earlier engine may have
  made, and never deletes it, because every program built on DJL shares that
  folder. Delete it yourself if nothing else on the machine uses it.

`nx uninstall` without flags only shows what it would do.

The `Remove-Item` lines remove the program itself, which `nx` cannot delete while
it runs. `uv tool uninstall conexus` either removes the uv copy that
`nx self install` left behind, or prints "`conexus` is not installed" when a
later `nx self install`, `nx self gc` or Claude Code session has already reaped
it. Both results are fine. On an install made only with `uv tool install`,
`.local\share\nexus` never exists, and the `Remove-Item` lines skip missing files
quietly.

What stays belongs to uv and to you: uv, the Python 3.12 it downloaded, its
download cache (`uv cache clean` empties it) and PortableGit.

## Signing and SmartScreen

The Windows binaries are not Authenticode-signed. In practice:

- Files `nx init` downloads carry no Mark of the Web, so SmartScreen does not
  screen them.
- A file you download with a browser does carry it.
- Smart App Control in enforcing mode blocks unsigned code; see
  [Smart App Control](#smart-app-control).
- AppLocker with its default rules blocks the whole install for a standard
  account, signed or not, because everything installs under the user profile. A
  WDAC policy built from Windows' default example does the same.

### Application control

AppLocker needs Windows 11 Pro or above; Home has no AppLocker. With AppLocker's
default executable rules enforced, a standard account can install once an
administrator adds these path rules to the executable collection:

```text
%OSDRIVE%\Users\*\.local\bin\*
%OSDRIVE%\Users\*\.local\share\nexus\*
%OSDRIVE%\Users\*\AppData\Roaming\uv\*
%OSDRIVE%\Users\*\AppData\Local\uv\cache\*
%OSDRIVE%\Users\*\AppData\Local\Programs\Git\*
%OSDRIVE%\Users\*\.config\nexus\*
%OSDRIVE%\Users\*\.claude\downloads\*
%OSDRIVE%\Users\*\AppData\Local\Temp\PortableGit.exe
```

The rules cover uv and the `nx` programs, the Python that uv downloads,
PortableGit, the engine and PostgreSQL, and the two installers.
`.local\share\nexus` is where `nx self install` puts each version. Without that
rule, `nx self install` fails with "This program is blocked by group policy" on
the new version's `python.exe`. With all eight rules, install, upgrade, the
restart through the logon task and removal complete with no AppLocker block.
Three limits:

- These rules let any program in those folders run, and the user can write to
  those folders. Publisher rules cannot replace them, because the engine and the
  PostgreSQL bundle are not signed.
- Enforced script rules are expected to put PowerShell in ConstrainedLanguage
  mode, where the uv installer in step 1 is expected to fail whatever the
  executable rules say. Install uv another way on such a machine.
- DLL rules need two more folders than the executable rules. With the DLL
  collection enforced, the engine fails to load ONNX Runtime until these are
  allowed for DLLs: `%OSDRIVE%\Users\*\.cache\nexus\*` (the tokenizer library and
  ONNX Runtime that the engine extracts) and
  `%OSDRIVE%\ProgramData\Microsoft\Windows Defender\Platform\*` (Defender's own
  DLL, which it loads into every process). Both are folders the user can write to.

#### WDAC (App Control for Business)

A WDAC policy built from Windows' `DefaultWindows_Enforced.xml` example lets only
code that Windows itself signs run, for every account, administrators included. A
standard account can install once the policy has file path rules for these
folders in that account's profile, and two rule options set: 18,
`Disabled:Runtime FilePath Rule Protection`, and 11, `Disabled:Script Enforcement`.

```text
C:\Users\<account>\.local\bin\*
C:\Users\<account>\.local\share\nexus\*
C:\Users\<account>\AppData\Roaming\uv\*
C:\Users\<account>\AppData\Local\uv\cache\*
C:\Users\<account>\AppData\Local\Programs\Git\*
C:\Users\<account>\.config\nexus\*
C:\Users\<account>\.claude\downloads\*
C:\Users\<account>\AppData\Local\Temp\PortableGit.exe
C:\Users\<account>\.cache\nexus\*
```

What differs from AppLocker:

- WDAC path rules take a wildcard only at the start or the end, so each rule names
  the account's profile instead of `Users\*`.
- Without option 18, WDAC refuses path rules for folders the user can write to,
  and all of these are.
- WDAC always covers DLLs, so the DLL folders from the AppLocker section are in
  the list. Defender's DLL is signed by Windows and needs no rule.
- PortableGit's programs are signed by the Git for Windows project, not by
  Windows, so they need a rule like unsigned programs do. A Git installed for all
  users under Program Files is refused too.
- With script enforcement on, PowerShell is expected to run a script that the
  policy does not allow in ConstrainedLanguage mode, as AppLocker's script rules
  do.

### Smart App Control

Smart App Control on is not supported. With it on, the local stack cannot be set
up. Windows blocks files that nexus downloads, such as the PostgreSQL bundle's
`pg_config.exe` and `initdb.exe`, and files nexus does not ship, such as uv's
Python and the `nx.exe` launcher, all for lacking a trusted signature. Signing
the engine and the bundle would not be enough on its own. Depending on which file
Windows blocks first, the install stops at different points, and `nx` itself may
be blocked and unable to report the problem. The message is "An Application
Control policy has blocked this file" or `[WinError 4551]`.

Where `nx` runs, `nx init` refuses with a message that links here when Smart App
Control is on and an unsigned stand-in executable does not run. `nx doctor` has a
Smart App Control row: a failure when it is on in local mode and the bundle
binary is blocked or cannot be tried, a warning when it is on but a program ran
unblocked, and a warning in evaluation. Where Windows has no Smart App Control
(Windows 10 and older Windows 11 builds), there is no row.

A new Windows install starts Smart App Control in evaluation mode, and nexus
installs and runs in that mode. Windows can later switch evaluation to on, and
the bundle, uv's Python or `nx.exe` are then expected to be blocked at the next
start. The `nx doctor` warning can only speak before that switch. To use nexus,
turn Smart App Control off in Windows Security (App & browser control). On some
Windows 11 builds you cannot turn it back on without resetting or reinstalling
Windows, so check Microsoft's current guidance before you switch it off.

## What is not supported or not measured

- Windows on ARM and Windows 10: not supported.
- Smart App Control on: not supported. Smart App Control switching from
  evaluation to on after the install: expected to block, not measured.
- Unsigned binaries: the engine and the PostgreSQL bundle are not code-signed.
- AppLocker and WDAC: the install needs an administrator's path rules
  ([Application control](#application-control)).
- The `conexus.mcpb` Desktop Extension: not a working route on Windows. Chat and
  Cowork get conexus from the plugin marketplace instead
  ([Claude Desktop](#claude-desktop-chat-and-cowork)).
- Not measured: AppLocker with enforced script rules, WDAC with script
  enforcement on, `nx upgrade` and removal under WDAC, a Microsoft or domain
  account, host sleep, the Claude Desktop install dialog, and a Claude Desktop
  chat or Cowork session connecting to the nexus servers after the plugin install.
