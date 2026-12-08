# From 8.1.2 to 8.5.15

Nexus shipped twenty-five releases in the twenty-two days after 8.1.2 (10 November). The Windows install no longer depends on directory junctions. Previously a security setting could block the install. Every document collection now has an id, and `nx backup` backs up a cloud tenant and that backup can restore into a cloud tenant. A Claude session will now keep its identity across `/clear` (they are very happy about this), and the two settings files decide the plugin's optional behaviour. Any large data rewrites during upgrades run as background jobs that you can monitor, not as work the engine does while it starts. This means no more long pauses wondering wtf...

This page is the continuation of [From 7.6.1 to 8.1.2](journey-from-7-6-1.md). It describes the changes by what you notice day to day, not by release. Near the end, a short list says what an upgrade from 8.1.x does automagically and what you should do yourself.

## Install and upgrade

The two-step upgrade is the same: `nx self install` builds the new client, and `nx upgrade` moves the engine and the data to match. Each client release names the engine it needs. 8.1.2 pinned engine 0.1.187, 8.5.15 pins 0.1.207, and `nx upgrade` downloads the pinned one.

Since 8.1.3, both commands are verbose when something goes wrong. `nx self install` ends with the one command your machine needs next. That is `nx upgrade` on a machine that is set up and `nx init` on one that is not. A failed `nx init` or `/conexus:setup` says what to fix and where the log is.

Cleanup of old builds is safer. A long Claude session can keep running from an older generation of the install, and a cleanup that removed it would delete files that the session still reads. Since 8.5.6, each new generation carries a lease that every Python started from it holds for as long as it runs, and cleanup never removes a generation whose lease is held. Each cleanup also appends to `install-gc.log` in the logs folder of your config directory, so a generation that disappears leaves a trace. Generations built before 8.5.6 have no lease, and the process check alone protects them until their processes restart.

PDF indexing gets its models from a new place. Since 8.5.6, the first PDF command downloads the 20 MinerU model files, about 1.26 GB, from a release of the Nexus repository instead of Hugging Face. It shows the download as a step before the first page. Each file is checked by size and SHA-256. If a Hugging Face cache already holds the same files, Nexus links or copies them. `NX_MINERU_WEIGHTS_BASE_URL` points the download at a mirror, for a machine where GitHub is blocked.

## Windows

Since 8.5.10, an upgrade on Windows 11 no longer breaks the launchers when the RedirectionGuard mitigation is enforced. Before, `nx self install` pointed `tools\current` and `tools\previous` at a generation with directory junctions. With the mitigation enforced, Windows refuses to follow a junction that a process without administrator rights made, and `nx`, `nx-hook` and `nx-mcp` stopped resolving. Now `current` and `previous` are plain files that name a generation. Your user PATH names `tools\bin`, a folder of small launchers that read `current` and start that generation's own program. A flip replaces one file, so it works while the MCP server or a hook is running.

The cost is time at the prompt. Each `nx` that you type starts Python twice, which added 110 to 140 ms on the machine measured. The plugin's hooks and the MCP server read the pointer themselves and do not pay it.

An install from before 8.5.10 converts the next time you run `nx self install` from 8.5.10 or later. An upgrade that an older `nx` drives still flips with junctions, and changes nothing else. After the conversion, open a new terminal and restart Claude Code and any MCP host, because the ones that are open still have the old PATH entry. A rollback to a generation from the junction era works, but that generation's own `nx` cannot upgrade, and it says so. Run `nx self install` from a newer release to leave it. The next flip replaces a damaged pointer file, and if `nx` cannot find a generation at all it prints the repair command, `uv tool run --from conexus nx self install --bootstrap`.

Two smaller Windows fixes: log files no longer lose lines when several processes write at once (8.5.11). A `/clear` handoff is no longer dropped when a virus scanner briefly holds its marker file (8.5.12).

## Collections have ids

Since 8.5.6, every collection has an id, a number that the engine assigns and never reuses. `nx collection list` shows it in a new `ID` column, and a row that has no id yet shows `-` there. The name you type is now a label on that row. When you write to a new knowledge subject such as `distributed-systems`, Nexus registers the collection by its attributes. The engine mints a label made of `c` and the id, for example `c4812`. Your subject appears in the `OWNER` column, so look there before you create a second collection for it. A subject that already has a collection keeps writing into it.

Commands still take the label: `c4812` is a label, and a bare `4812` is never read as an id. The one exception is `nx collection delete --id 4812`, since 8.5.9. A label names one live collection, and a delete by label refuses a retired label whose successor is live. Most code paths now read a collection's content type and embedding model from its row and no longer parse the name.

After the stamp has finished and the engine has restarted once, `nx collection rename` rewrites one row and the collection keeps its id. For a while after that restart the engine refuses a rename and says what it waits for: a few seconds on a small store, longer behind an index build. Until then a rename works the old way and gives the collection a new id. The stamping is background work, described next.

## Background data work

Since 8.4.0, the engine keeps a registry of data moves and works them in the background, in small batches that each commit, so a restart resumes where the last batch stopped. A move that fails for a passing reason is retried by itself, with a wait that grows to 15 minutes. Since 8.5.6, a move that keeps failing becomes a red `nx doctor` row that names the move, the step and the bound it missed. That means 20 passing failures in a row, or three lock or statement timeouts in a row when the move completes. `nx upgrade`, `nx doctor` and `nx daemon service status` also print what the engine is working on and what stopping it would cost (8.1.3).

The first large job is the id stamp. After you reach 8.5.6, the engine fills the new id column of up to sixteen tables, one move per table. On an engine before 0.1.208, search, store and indexing keep working. From engine 0.1.208 they do not: while the stamp is open the engine answers `503 boot_floor` on every route that reads or writes a collection (search, store, the catalog, the MCP collection tools), and the floor holds until the stamp has finished and the engine has restarted once. Memory, plans and tuples keep working. The chunks move is the long one. Each batch of 100 chunks is followed by a 20-second pause, which came to about 38 hours on the project's production-size store, so your time grows with your chunk count: about 12 hours for 215,000 chunks, about 57 hours for a million. `nx daemon service status` shows how far each move is and answers while the floor is closed. Leave `NX_DATA_MOVE_SLEEP_MS` unset, because it replaces every move's pause. Once every stamp move has finished, `nx doctor` and `nx daemon service status` say `The engine needs one restart`. On a local install, `nx daemon service stop` and then `nx daemon service start` does it, and nothing is lost by waiting.

The moves need the `pg_background` extension, which the bundled PostgreSQL carries on all four platforms since 8.2.1. A local `nx upgrade` replaces an older bundle that lacks it (8.5.4).

## Backup and restore

In 8.1.2, `nx backup` dumped a local database. Since 8.2.3, it also backs up a cloud tenant. It reads your own tenant page by page from one consistent snapshot and writes one `.nxtenant` file under `~/nexus-backups/`, readable only by you. It needs a tenant or data token, and it refuses the engine's root token. `nx backup --check FILE` verifies a file without a network.

Since 8.3.0, `nx backup restore FILE` loads a file into your own empty tenant. It verifies the whole file first and sends nothing from a damaged one. The engine stages the file in parts of at most 8 MiB and loads it in one transaction, so the load lands completely or not at all. The restored rows get fresh ids. Do not use the tenant until the command reports the outcome, because a write during the upload makes the engine refuse the load. On a local install, the restore asks the engine for a short-lived token for the `default` tenant, which must be empty. A file whose collections use a Voyage embedding model restores only into an engine that holds a Voyage key. Otherwise the engine refuses it before anything is sent.

Nothing runs a backup for you. Run one before the upgrade.

## Doctor and disk

`nx doctor` reads less and says more. Since 8.1.3, a default run no longer reads the whole catalog, and later releases moved its other checks onto engine routes that answer a bounded question (8.2.0, 8.4.0, 8.5.1). When the engine's list of sensitive documents is capped or unavailable, the three sensitive-document rows read `not checked` with the cause. A `not checked` row never fails the run, so a leak that the old full read reported with exit 1 can now give exit 0 (8.4.0).

`nx doctor --fix` runs the dead-tuple VACUUM (8.2.0) and starts the engine's job that validates the chash width checks (8.2.1), which the engine no longer does at boot. Since 8.4.0, `nx doctor` warns when the recall canary reads red.

Since 8.5.12, the engine reports its own disk headroom. `nx doctor` shows `Storage: databases`, `Storage: WAL` and `Storage: free space`. The last one warns when usable space is under twice the largest index plus the WAL, with a floor of 1 GiB. `nx store expire` names each note it retires and has a `--dry-run` (8.5.9).

## Search and answers

Searches take the batched path again by default, because the per-collection route measured about twice as slow on the managed service's many small collections. Since 8.2.0, `NX_SEARCH_PER_COLLECTION=1` opts back in. The MCP `search` tool shows an identical chunk once and names the other collections that hold it on an `also in:` line (8.2.0). Since 8.2.3, a text hit carries a short chunk id that `store_get_many` accepts, and a hit whose documents are all superseded says `superseded by <title>` and ranks lower.

A search across code and prose collections at a loose distance threshold no longer drops the prose rows before ranking, because the comparison now uses calibrated distances (8.5.2). `--corpus` resolves a short form of a collection name by the collection's catalog row before it tries the name prefix (8.5.4).

Since 8.3.0, the engine reindexes a per-collection vector index when it has degraded, not on a timer. It looks at the bytes per row, the share of deleted rows, a drop in the row count and the recall canary. `NX_SEARCH_PCI_REINDEX=0` stops the reindex and the VACUUM that follows a delete, and nothing else.

Answers to lookup questions read 20 retrieved chunks instead of 6 (8.3.0). On the project's multi-hop test questions, F1 rose from 0.500 to 0.764 in three of four paid runs. The fourth run scored 0.614. `nx upgrade` reconciles the builtin plan library against the release, which is how an install picks up the new default.

## Moved files keep their identity

A moved file or a renamed repository used to look like new documents, with none of the old links and aspects. `nx catalog owners --execute move` keeps the old identity (8.5.3). With `--document` and `--new-path` it re-points the old document at the file's new path, and with `--owner` and `--new-root` it re-roots a repository. It is a dry run until you add `--no-dry-run --confirm`. Since 8.5.4, `nx index pdf`, `nx index md` and `nx index repo` print the dry-run form of the command when they notice a move.

## Sessions keep their identity

A Claude session used to be known by its session id, which changes on `/clear`. Since 8.5.0, the conexus plugin binds each session to an identity at start, and `nx identity show` names it. A session launched with `NX_SEAT`, or with a `-n` name that matches a seat, takes that seat, which is a long-lived identity. Any other session gets an ephemeral identity named after its `-n`. `/clear` and a fork keep the identity and change only the session id, `resume` rebinds the identity of the resumed session, and compaction changes nothing.

Things now follow the identity. `nx scratch --scope identity` keeps session notes that survive `/clear` and a restart, and `nx memory put --mine` writes to a project named for the identity. `nx identity claim SEAT --take-over` moves a seat to the session you are in, and `create`, `release`, `rename`, `promote` and `purge` manage seats. Cloud installs keep seats too (8.5.1).

After `/clear`, SessionStart prints one line that says where the session left off (8.5.3). SessionStart also prints about half as much on a resume, a clear or a fork. It carries the rules and this session's state, and the reference context loads on demand with `nx brief [TOPIC]`, whose topics are `memory`, `beads`, `caps`, `map`, `rdr` and `me`.

## Settings, permissions and credentials

conexus no longer sends the text that made the API safety classifier stop some subagents (8.2.2 and 8.3.1). A subagent may commit, add, push, rebase and merge in your repositories, and a short deny list covers the forms that cannot be undone (8.5.7). Agents run `bd` only where a `.beads/` directory exists, and they skip their nexus-tool steps when those tools are absent.

The plugin's optional behaviour now comes from two settings files (8.5.9). A project's tracked `.nexus/project.json` can tighten a rule or add text, and never loosen a rule. Your own `~/.config/nexus/conexus.json` holds your choices, for example `subagent_git`, `t1_nudge` and `telemetry`. `nx settings show` prints what applies and where each value came from, and `nx settings check` prints only the problems. The first prompt of a session tells you when a file has one.

The plan library has new names: the MCP tools are `answer_plan_save`, `answer_plan_search` and `answer_plan_delete`, and the CLI group is `nx answer-plan`. The old names still work for now and print a deprecation line. conexus no longer overrides a permission rule of yours that asks before a conexus tool, so that tool prompts again. Conexus tools with no rule are still approved automatically (8.5.8).

Since 8.5.9, a saved token goes only to the service it was issued for. A project's `.claude/settings.json` can set `NX_SERVICE_URL`, and `nx` used to attach your saved token to whatever host that named. Now each credential is tied to one origin, and when the URL in use is another origin, nothing is sent and the command stops with a message that names the fix. Plain `http` to a host that is not this machine is refused whenever a token would be sent. A request that carries a token also ignores the proxy and CA variables of the environment. It reads `network.https_proxy` and `network.ca_bundle` from your own `config.yml`, which you set with `nx config set`.

The plugin's guards write two kinds of usage record, routing events and the agent-dispatch record. In 8.1.x both went to your engine. Since 8.5.9 they go only when `telemetry` is true in your own `conexus.json`, and a project file cannot turn it on.

## If you run several sessions on one repository

Sessions keep a status entry on a threads board and can raise asks for a person, and `nx ci wait` lets a session wait for a commit's CI without polling. A session can also turn on auras, small programs that write one line on its entry when a board post arrives. Each aura is off by default, and `nx aura list` shows them. [Auras](../auras.md) lists what ships, and [How agents ship](https://hellblazer.github.io/nexus/how-agents-ship.html) covers the board, asks and CI waits.

## If you are upgrading from 8.1.x

Run `nx self install` and then `nx upgrade`. `nx self install` builds 8.5.15 as a new generation beside the one that you run and keeps your extras. On an install made with `uv tool install`, it moves you onto the generation layout at the newest release. Live sessions keep their old tree and move at their next spawn. Do not use `uv tool upgrade conexus` on a generation install, because uv then rebuilds its own copy and replaces the `nx` command that Nexus manages.

`nx upgrade` moves the engine to 0.1.207, restarts the service, updates the plugin and the generated agents, and walks the data ladder. Each step is safe to repeat, and `nx upgrade --dry-run` reports what is pending without changing anything. A few things may need you:

- **Windows.** Run `nx self install` a second time from the new release, so that it converts the pointers and the PATH. Then open a new terminal and restart Claude Code and any MCP host.
- **The id stamp.** On a large store the engine fills the new collection ids for hours. `nx doctor` shows a `Collection ids` warning while rows still lack an id, and the `Data moves` and `RDR-229 completion` rows count the work. They need nothing from you, and `nx daemon service status` shows how far each move is. A red `Data move` row means a move failed 20 times in a row and needs a person, so read what it names. When `nx doctor` or `nx upgrade` says `The engine needs one restart`, run `nx daemon service stop` and then `nx daemon service start`.
- **The retired-key sweep.** `nx upgrade` has a new step that removes the chunk metadata keys that the catalog replaced. On a local install the unattended `nx upgrade --auto` at session start runs it too, so it is a real write, and it keeps no copy of a removed key. The step never accepts a leftover for you. When rows stand in the way (old section labels, notes with no key, documents with no home, NULL spans) it defers, writes nothing, names each count and says what accepting it would destroy. To accept one, run `nx t3 retire-keys --tenant <TENANT> --apply --accept NAME=N`, once for each leftover you accept. `nx upgrade` has no `--accept`. `nx doctor` shows the `Retired chunk keys` row. On a managed service the unattended run never sweeps, and an interactive `nx upgrade` defers it when your credential is a minted or data token, which is the usual one. The operator runs `nx t3 retire-keys`.
- **Two aspect rows for one document.** Engine 0.1.207 builds a unique index that refuses a second one, once the id stamp has finished and the engine has restarted. A store that holds duplicates keeps working and the index waits, with one warning in the engine log. Run `nx enrich aspects-duplicates` to see them and add `--apply` to delete the extra rows. Nothing runs it for you.
- **A proxy or a private CA.** If you reach the service through one and set `HTTPS_PROXY` or `SSL_CERT_FILE` for it, move them with `nx config set network.https_proxy` and `nx config set network.ca_bundle`.
- **Scripts that edit the catalog.** `nx catalog unlink` needs `--type`. A catalog filter that is empty or only spaces is refused with exit 2, where it used to act on every row. `nx catalog list --sensitive` refuses a `--type` or `--meta` listing above 10,000 sensitive documents, and names `--owner` to narrow it.
- **A service address from the environment.** If you set `NX_SERVICE_URL`, `NX_SERVICE_HOST` or `NX_SERVICE_PORT` to reach an engine that your saved token was not issued for, export `NX_SERVICE_TOKEN` for it, or save the address with `nx config set service_url`. Plain `http` to a host that is not this machine is refused when a token would be sent, so use `https` or a loopback address.
- **Saved plans.** `nx_answer` no longer reuses a grown plan, a plan that it saved from an earlier answer, because of the label its request carried. Such a plan serves nothing until a reviewed decision trusts its route.
- **The first PDF index.** It downloads the model files, about 1.26 GB, unless a Hugging Face cache already has them.

Then run `nx doctor`. Warnings are worth reading, because most name what to do. The migration runbook has the detail for each step.

## Further reading

- [Migration runbook](../migration-runbook.md), every upgrade step and how to check it
- [Choosing and naming collections](../collections.md), ids, labels and the rules for a subject
- [Backup and restore](../operations/backup-restore.md), what `nx backup` writes and how to restore it
- [Windows install](../windows-install.md), the native Windows path
- [conexus plugin settings](../settings.md), the two settings files and every key
- [Auras](../auras.md), what ships, and how to turn one on
- [How agents ship](https://hellblazer.github.io/nexus/how-agents-ship.html) and [Coordination](https://hellblazer.github.io/nexus/coordination.html), how sessions hand off work and wait for CI
- [CHANGELOG](../../CHANGELOG.md), every release in this window, with the details this essay leaves out
