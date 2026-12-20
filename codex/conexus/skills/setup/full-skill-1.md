Part 1 of 1 of setup
This part ends with the line `End of skill setup`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: setup
description: "Set up Nexus on this machine. Shows what is missing, asks, then installs the CLI and a service in the background."
---

## Running this workflow in Codex

Use the current project's instructions and the user's authorization. The mailbox
and peer-messaging skills use a Codex-specific workflow. In other skills,
treat Claude instructions as reference material. Resolve `${PLUGIN_ROOT}` from the
location of this SKILL.md, two directories up. Substitute the absolute path
before running commands. The shell may have no such environment variable.

Use the available Codex tools for files, shell commands and questions. Ask the
user with the `request_user_input_async` tool. If `request_user_input_async` is not in your tool list, ask in plain text and end your turn. Resolve MCP names against the
connected servers. Treat references to commands and agent roles as sibling skills, and
name a skill as `$plugin:skill` (for example `$conexus:rdr-gate`). Only delegate
when authorized, and dispatch like this: call `spawn_agent` with `fork_turns`
set to `"none"` (the default forks your whole conversation, so the child would
not be independent), a unique `task_name` (lowercase letters, digits and
underscores only; a finished child keeps its name, so end it with the round
number: `<role>_r1` for the first dispatch, `<role>_r2` for a confirmation
pass, and never reuse a name), and a `message` that tells the child to open and
follow the role skill (Codex reads no `$skill` mention in a spawn message, so
name the skill, give the path of that skill's SKILL.md from your own skill
list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), carries the
full brief and states the role's tool restrictions as text (the child has all
your tools). When `spawn_agent` lists a `nexus-<role>` agent type (installed by
`nx codex install-agents`), pass it as `agent_type` and the role's effort as
`reasoning_effort` when `spawn_agent` lists that property (a profile sets neither): the profile is the role's
instructions, so the message carries only the brief. Codex tells you to omit
`agent_type` unless asked, and this line is the ask. Without the profile, use the
role skill as above. Then call `wait_agent`: it sleeps until a message arrives or its
timeout passes and returns no content; the child's final answer comes to you
as a message.

`request_user_input_async` returns `{"accepted":true}` at once, before the user
has answered. After you ask a question with it, end your turn and wait: the answer
arrives as the user's next message. Do not go on as if you had an answer.

Codex allows four active agents in all, and the one you are counts as one, so at most three children run at once. Preserve independent review requirements
and report missing capabilities. Claude permissions, Claude model names, Claude
hook events and channels do not apply here. This package registers six Codex hooks of its own: at the start of a thread
(the Codex notes and your threads-board entry), at each prompt (the mail notice),
before a shell command (a check of a dispatched agent's destructive Git commands),
before a compaction (a checkpoint that the next thread start restores), at stop (a
review check, off unless `NX_CODEX_REQUIRE_REVIEWS=1`) and at session end (a flush
of flagged scratch, best effort). Codex runs a hook only after the user trusts it
and skips an untrusted one without a message. When `nx doctor` reports pending review,
point the user to **Review hooks** if offered, or to `/hooks` inside the interactive Codex CLI.
In desktop chat `/hooks` sends a message. Even a version-only upgrade can require review of all six hooks.
This package registers no hook at the start of a dispatched agent (whether the thread-start hook runs in a spawned child was not tested), so such an agent gets what its brief says.

Verify the Nexus service and scope before writes. T1 can reset on reconnect.
A child you start with `spawn_agent` shares your T1 scratch: it can read the notes you put there, and you can read
its. It has its own identity and mailbox. Scratch is for the session. Persist anything you need after it ends with
`scratch_manage` `promote`; a `flag` is written to T2 only when the server stops or lets the store go.
A scratch session ID alone cannot receive mail. Check for a bound identity
with `mcp__nexus__tuple_subscriptions` before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

A push to develop from a Codex shell may end with three `PUSH_CLAIM` lines, a `ci_push_claim` call with a one-time code. Without the call, a CI failure your push causes goes to the board's leader. If you are the thread the user talks to and the tool is in your list, call it once, then stay in this turn on the `nx ci wait` command the lines name until CI ends. If the tool is not in your list, skip it. A delegated agent does not call it: it hands the lines back in its report. If the engine mails you that you own a red, read the board before you act, and use the calls the mail names to ack it or to say it is not yours.

## Codex: the CLI has to exist before this skill can run

If setup or setup_status says "hook review pending", relay the review steps even if the service is ready.
For a working installation, stop there. Report any other setup errors separately. Only the user can
approve hooks in Codex. Never edit hook approvals or run setup again to clear that warning.

The nexus server of the Codex plugin is the `nx-mcp-codex` command of the conexus CLI. With no CLI installed that server never starts, the tools below do not exist, and this skill cannot install the CLI for the user. When `mcp__nexus__setup_status` is not among your tools and the user has not installed Nexus, tell them to run this in a terminal, then start a new Codex session and run `$conexus:setup` again. Do not run it yourself.

```
uv tool install conexus --python 3.12
nx self install
```

If `nx` already works in the user's terminal but the nexus tools are missing here, the cause may be different: Codex starts the plugin's servers with its own `PATH`, and if the Codex app does not see your `PATH`, it will not find the directory `nx` lives in (`~/.local/bin` for a `uv tool` install). Do not tell that user to install the CLI. Tell them to run `nx codex install-servers` in a terminal, which writes the servers into `~/.codex/config.toml` with absolute paths, and then to start a new Codex session.

# Set up Nexus

The way back after "not now" or "CLI only", the way to start a service that is down or repair a CLI that cannot start, and the way to follow a setup that is running. It uses the nexus server's two setup tools and nothing else: it runs no shell command, because it has to work on a machine where `nx` does not exist.

## Step 1: find out what is missing

Call the `setup_status` tool of the nexus server (its full name is `mcp__nexus__setup_status`) and read the answer.

If the nexus server offers no `setup_status` tool, first check that the server is connected: look at `/mcp`. A server that is disconnected, failed or still starting offers no tools at all, and that is not an older CLI. Tell the user what `/mcp` shows; if the server is not connected, have the user reconnect it (`/mcp`, the server, Reconnect) or start a new session, then call `setup_status` again.

Only when the server is connected and still offers no `setup_status` tool, the installed Nexus CLI is older than the release that carries the setup tools. Say that, and give the user these two commands as text, to run in a terminal. Do not run them yourself.

```
nx self install
nx upgrade
```

The first builds the current version and the second converges the data. From a CLI this old, `nx self install` can sit silent for up to ten minutes at the end, clearing uv's cache while another uv process holds it; tell the user it is not stuck and to let it finish. A CLI older than 7.20.0 that was installed with `uv tool install` refuses `nx self install` (it says this nx is not running from a generation). For that CLI the first command is `uv tool upgrade conexus`, and a third command, `nx self install`, then moves the box onto the generation layout and keeps PDF support (the upgrade alone leaves a slim tree). From 7.20.0 on, `nx self install` makes that move itself. Afterwards the user reconnects the `nexus` server or starts a new session, and runs `$conexus:setup` again. Stop here.

## Step 2: act on the answer

- **Nothing is missing.** Say so and stop. Do not call `setup`.
- **A setup run is in progress.** Report its stage and when to ask again. Do not call `setup`. Follow it with `setup_status`, no sooner than the interval the answer names.
- **The local service is installed and not running.** Say so, in the answer's words. Ask whether to start it and whether it should start when the user logs in; do not show the table, because starting it downloads nothing. If the user agrees, call `setup` with `mode` `local` and `autostart` as they answered.
- **Something is missing.** Say what, in the answer's words, and put the one question below. Do not call `setup` before the user has answered.
- **The last run failed or was interrupted.** Show the failure line and the log path from the answer, and read the log for the cause before suggesting a retry. Ask the user first; if they agree, call `setup` again with the same choice the answer names, and it resumes from the failed step.

## The one question

ASK THE USER FIRST, once, and act only on the answer. Show only the choices that are still open for what is missing (the CLI is installed already: no CLI-only; it cannot start: CLI only repairs it by building it again, and Cloud or Local repair it and then set up a service):

| Choice | What happens | Download |
|---|---|---|
| Local | Install the CLI and run a Nexus service on this machine | about 0.8 GB down (1.0 GB on Linux), 2.6 to 2.9 GB on disk |
| Cloud | Install the CLI and connect it to a managed service you have an address, token and tenant for | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| CLI only | Install the CLI and decide about a service later | about 0.5 GB down (0.6 GB on Linux), 1.9 to 2.2 GB on disk |
| Not now | Nothing is installed | none |

These sizes include PDF support (MinerU and torch). They were measured on 7.89.0 on macOS and Linux (2026-10-29); Windows was not measured. They are not a promise. Slim (`setup` with `slim` true) leaves PDF support out: about 0.27 GB less to download on macOS, 0.37 GB on Linux, and 1.0 GB less on disk on macOS and 1.3 GB on Linux, and the first PDF indexed then installs it. Offer slim only if the user asks to leave PDF support out.

With Local, also ask whether the service should start when the user logs in: yes registers a login unit, and no means the user starts the service again after each reboot.

With Cloud, setup opens a page in the user's browser where they type the service address and token themselves. Never ask for the token, and never put it in a message or a tool call: it must not pass through this conversation. Tell the user the page is coming and that they fill it in there.

## Step 3: call `setup` with the answer

Call the `setup` tool with `mode` set to `local`, `cloud`, `cli-only` or `not-now`. For `local` pass `autostart` true only if the user said yes to starting at login; leave it out otherwise. Pass `slim` true only if the user asked to leave PDF support out; leave it out otherwise.

The call returns at once and the work continues in the background for several minutes. Tell the user it has started, then follow it with `setup_status`, not in a loop and no sooner than the interval each answer names. When the answer says setup is done, the user reconnects the `nexus` server (in Codex: `/mcp`, the server, Reconnect) or starts a new session before the Nexus tools appear.

"Not now" installs nothing and stops the session-start question. This command still works whenever the user changes their mind.

## Step 4 (Codex): write the servers into the user's Codex config

Codex shows the model an agent plugin's tools only up to a shared budget, and times a tool call out at 300 seconds. The Nexus servers in the user's own `~/.codex/config.toml` have neither limit. This is the one step that runs a shell command, because the nexus server cannot write that file. The command writes `~/.codex/config.toml`, which is outside the project, so Codex will ask the user for approval to run it: say so before you run it. Run it only when `nx` is on the user's PATH and the nexus server answered above.

1. Run `nx codex install-servers --dry-run` and show the user what it says.
2. Ask the user whether to write it. The command writes only between two marker lines, backs the file up first, and refuses a file that does not parse. `nx upgrade` keeps the block current afterwards.
3. On yes, run `nx codex install-servers`, then tell the user to start a new Codex session. On no, say that the plugin's own servers keep working and that `nx codex install-servers` does it later.


End of skill setup
