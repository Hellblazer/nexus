# From 8.1.2 to 8.5.15

By the time we released Nexus 8.1.2 on November 10, we’d moved the project’s notes, documents and search indexes into Postgres. In [From 7.6.1 to 8.1.2](journey-from-7-6-1.md) I described some of the trouble we’d had upgrading large stores and how we’d finally got the engine to tell us what it was doing while we waited.

Over the next 22 days we shipped 25 releases. One of those releases took us back into the business of upgrading large stores, this time because of the way we’d been naming collections.

A collection is a group of documents you keep together in Nexus. A name that suited the first dozen papers on a subject may be a poor description of the library you’ve assembled a year later. As far as I’m concerned, changing that name ought to involve updating one row in a table, however many papers you’ve added in the meantime.

We’d used the name to identify the collection throughout the database. To give it a permanent identity of its own, we had to put the new collection ID on every passage we’d indexed. On a store the size of ours that took about 38 hours. I can live with a migration that takes a day and a half if I can go on using the store while it runs. Whether you can do that depends on which version of the engine you have.

The same series of releases changed how we install Nexus on Windows, how you back up and restore a tenant on the managed service, and how Claude sessions find one another after a `/clear`. If you’re upgrading from 8.1.x, the checklist at the end brings the steps together.

## Install and upgrade

Run `nx self install` to build the client, then `nx upgrade` to bring the engine and the data up to date. The client picks the engine version. We went from 0.1.187 in 8.1.2 to 0.1.207 in 8.5.15.

If you’re unsure what to run next, look at the last line from `nx self install`. Since 8.1.3 it says `nx upgrade` on a machine you’ve set up and `nx init` on a new one. Both upgrade commands give more detail on failure. If `nx init` or `/conexus:setup` fails, it tells you what to fix and where to find the log.

One consequence of installing successive releases side by side is that we have to decide when it’s safe to remove the older ones. A Claude session you started this morning may still need files from a release you replaced at lunchtime.

Starting with 8.5.6, every Python process running from a particular build holds a lease on it. Cleanup leaves that build alone until the last process exits. You can see what we removed in `install-gc.log` in the logs folder of your configuration directory. For builds older than 8.5.6 we still rely on checking for running processes until they restart.

Since 8.5.6 the first PDF command shows a download before it starts on page one. Those are the 20 MinerU model files, about 1.26 GB. We now distribute them with a Nexus release on GitHub and check the size and SHA-256 of each file. If you already have them in a Hugging Face cache, Nexus links or copies them. If you can’t reach GitHub, set `NX_MINERU_WEIGHTS_BASE_URL` to a mirror.

## Windows

We used to switch Windows installs by changing two directory junctions, `tools\current` and `tools\previous`. On Windows 11 with RedirectionGuard enforced, Windows refuses to follow a junction created by a process without administrator rights. You could finish an upgrade and find that none of `nx`, `nx-hook` or `nx-mcp` would start.

In 8.5.10 we made `current` and `previous` ordinary files. Each contains the name of a build. Your PATH points to the small launchers in `tools\bin`, which read `current` and start the right program. We can replace that file while a hook or the MCP server is running.

There’s a price for that fix if you spend a lot of time at the command prompt. Each `nx` command starts Python twice, which added 110 to 140 ms on the machine we measured. The hooks and the MCP server read the file themselves and avoid that delay.

The version of `nx` that runs the upgrade matters. If it predates 8.5.10, it still writes junctions. Run `nx self install` again from the new release to convert them. Then open a new terminal and restart Claude Code and any MCP host to pick up the new PATH.

You can roll back to an older build, but its copy of `nx` can’t upgrade from that layout. Run `nx self install` from a newer release. Switching builds replaces a damaged pointer file. If `nx` can’t find any build, it prints the repair command, `uv tool run --from conexus nx self install --bootstrap`.

We also fixed missing log lines when several processes wrote at once (8.5.11) and lost `/clear` handoffs when a virus scanner briefly held the marker file (8.5.12).

## Why a collection needs an ID

We’d managed to make the name of a collection do several jobs. Apart from distinguishing one collection from another, it gave us information about what the collection contained and how to search it. That’s a nuisance when all you want to do is give the collection a more descriptive name.

You can see the change most readily when you save a note on a new subject. Say you use `distributed-systems` and then run `nx collection list`. You may be surprised to find a collection called `c4812`. Look across that row to the `OWNER` column and you’ll find `distributed-systems`. If you already had a collection for the subject, Nexus continues to use it.

Since 8.5.6 the engine registers new collections by their attributes and gives each one a number it never reuses. You’ll see that number in the `ID` column, or `-` if the engine hasn’t assigned it yet. The engine uses the number to make the initial label.

So in this example `4812` is the permanent ID and `c4812` is the label you’re free to change. There’s a small trap here if you write scripts. A perfectly legitimate label might consist entirely of digits. Pass `4812` by itself and the command will interpret it as a label. To delete by ID, you have to say so explicitly with `nx collection delete --id 4812` (8.5.9).

Deletion by label refuses an old label when its successor is still in use. Most commands can now look up the content type and embedding model on the collection itself.

Once the engine has filled in the IDs and restarted, `nx collection rename` changes a single row and the ID stays put. Until that restart a rename still gives the collection a new ID. Just after the restart the engine may ask you to wait a few seconds, or longer if it’s building an index. It tells you what’s holding up the rename.

## How long the upgrade takes

Giving each collection a number was the easy part. Every table that refers to a collection has to carry that number as well, and we’d like to be able to interrupt that work without paying for it all over again.

In 8.4.0 we started keeping a record of each data migration. The engine commits a small batch at a time and picks up after the last commit if it restarts. When a failure looks temporary it retries, waiting up to 15 minutes between attempts.

We don’t want it quietly retrying forever. Since 8.5.6, `nx doctor` shows a red row after 20 consecutive transient failures, or three consecutive lock or statement timeouts at completion. The row tells you which step hit which limit. Since 8.1.3 you can also see what’s running and the cost of interrupting it in `nx upgrade`, `nx doctor` and `nx daemon service status`.

The collection IDs were the first substantial test of this arrangement. Starting in 8.5.6 the engine fills in a column in as many as sixteen tables. There’s one migration per table, and the one you’ll spend most of your time waiting for is the table of chunks.

We update 100 chunks at a time and pause for 20 seconds between batches. That pause accounts for most of the 38 hours I mentioned earlier. Your chunk count will give you a better estimate for your own store. Allow about 12 hours for 215,000 chunks or 57 hours for a million. Leave `NX_DATA_MOVE_SLEEP_MS` unset, as it overrides the pause for every migration.

Update, 2026-12-14: starting with 8.8.0 a local install no longer pauses. The supervisor starts the local engine with `NX_DATA_MOVE_SLEEP_MS=0` unless you have set that variable yourself, and `nx upgrade` waits for the moves and the one restart. The 20 seconds and the 38 hours above describe the pace on the cloud engine and on earlier versions.

What you can do with the store in the meantime depends on the version of the engine. On 0.1.207, the one we shipped with 8.5.15, and earlier engines, you can keep searching, storing and indexing.

Starting with 0.1.208, collection reads and writes return `503 boot_floor` until the IDs are in place and the engine has restarted. That includes search, store, the catalog and the MCP collection tools. Memory, plans and tuples still work.

You can always check progress with `nx daemon service status`. When all the tables are ready, it and `nx doctor` report `The engine needs one restart`. On a local install run `nx daemon service stop` and then `nx daemon service start`. If you need to wait, you won’t lose the work.

The moves need the `pg_background` extension. The bundled PostgreSQL carries it on all four platforms since 8.2.1. A local `nx upgrade` replaces an older bundle that lacks it (8.5.4).

## Backup and restore

In 8.1.2, `nx backup` dumped a local database. Since 8.2.3, it also backs up a cloud tenant. It reads your own tenant page by page from one consistent snapshot and writes one `.nxtenant` file under `~/nexus-backups/`, readable only by you. It needs a tenant or data token, and it refuses the engine's root token. `nx backup --check FILE` verifies a file without a network.

Since 8.3.0, `nx backup restore FILE` loads a file into your own empty tenant. It verifies the whole file first and sends nothing from a damaged one. The engine stages the file in parts of at most 8 MiB and loads it in one transaction, so the load lands completely or not at all. Restored rows get fresh ids. Do not use the tenant until the command reports the outcome, because a write during the upload makes the engine refuse the load. On a local install, the restore asks the engine for a short-lived token for the `default` tenant, which must be empty. A file whose collections use a Voyage embedding model restores only into an engine that holds a Voyage key. Otherwise the engine refuses it before anything is sent.

Whichever service you use, make a backup before you start the upgrade. It’s easy to assume that an upgrade which is about to rewrite that much of your data would take a backup for you. Ours doesn’t.

## What a clean doctor report means

There’s a tradeoff in making `nx doctor` faster that’s easy to miss. An exit code of zero can mean we couldn’t check your sensitive documents. Read those three rows. If the engine caps the list or can’t supply it, they say `not checked` and explain why. A leak that used to produce exit 1 on a full scan can now go undetected with exit 0 (8.4.0).

We stopped reading the whole catalog on a default run in 8.1.3. We moved more checks to engine requests that limit how much they read in 8.2.0, 8.4.0 and 8.5.1.

`nx doctor --fix` runs the dead-tuple VACUUM (8.2.0) and starts the engine's job that validates the chash width checks (8.2.1), which the engine no longer does at boot. Since 8.4.0, `nx doctor` warns when the recall canary reads red.

Since 8.5.12, the engine reports its own disk headroom. `nx doctor` shows `Storage: databases`, `Storage: WAL` and `Storage: free space`. The last one warns when usable space is under twice the largest index plus the WAL, with a floor of 1 GiB. `nx store expire` names each note it retires and has a `--dry-run` (8.5.9).

## Search and answers

We tried searching each collection separately. On the managed service, with its many small collections, that took about twice as long as batching the searches. That convinced us to go back to batching by default. To try separate searches, set `NX_SEARCH_PER_COLLECTION=1` (8.2.0).

When several collections contain the same chunk, the MCP `search` tool shows it once and lists the others under `also in:` (8.2.0). In 8.2.3 we added a short chunk ID to text hits for use with `store_get_many`. If every document behind a hit has been superseded, the hit ranks lower and says `superseded by <title>`.

A search across code and prose collections at a loose distance threshold no longer drops the prose rows before ranking, because the comparison now uses calibrated distances (8.5.2). `--corpus` resolves a short form of a collection name by the collection's catalog row before it tries the name prefix (8.5.4).

We used to rebuild a collection’s vector index on a schedule. Since 8.3.0 the engine looks for evidence that it’s deteriorating. It checks bytes per row, the fraction of deleted rows, any drop in row count and how often the index misses a match. `NX_SEARCH_PCI_REINDEX=0` disables only this rebuild and the VACUUM after a delete.

For questions that take several lookups to answer, a passage that looks uninteresting on its own may supply the connection between two other passages. In 8.3.0 we increased the amount of text we give the model for a lookup from 6 chunks to 20. On our multi-hop questions F1 rose from 0.500 to 0.764 in three of four paid runs. The fourth scored 0.614. You get that change when `nx upgrade` updates the built-in plan library.

## Moving a file without losing its links

We used to treat a file at a new path as a new document. That left the links and extracted fields attached to the old one. In 8.5.3 we added `nx catalog owners --execute move` to change the path on the existing record. Use `--document` and `--new-path` for a file, or `--owner` and `--new-root` for a repository.

Despite the word `execute`, you get a dry run until you add `--no-dry-run --confirm`. Since 8.5.4, `nx index pdf`, `nx index md` and `nx index repo` print the dry-run command when they detect a move.

## Who gets the next message after /clear?

Suppose you’ve asked another session to run a test suite, and while the tests are running you type `/clear` to make room for the next piece of work. It would be a little odd to have to tell the other session you’d changed your address. From Claude’s point of view, though, you have. Claude changes the session ID on `/clear`, and we’d been using that ID to deliver the mail.

In 8.5.0 the conexus plugin started assigning a separate identity at startup. Run `nx identity show` to see it. A session launched with `NX_SEAT`, or a `-n` name matching a seat, takes that long-lived identity. Other sessions get a temporary identity named after their `-n`. A fork or `/clear` changes the session ID and keeps the identity. `resume` restores the identity of the session you resumed. Compaction leaves both alone.

Use `nx scratch --scope identity` for notes you want to keep across `/clear` and a restart. `nx memory put --mine` writes to a project named for the identity. To move a seat to your current session, run `nx identity claim SEAT --take-over`. The other seat commands are `create`, `release`, `rename`, `promote` and `purge`. Cloud installs gained seats in 8.5.1.

After `/clear`, SessionStart prints one line that says where the session left off (8.5.3). On a resume, a clear or a fork, SessionStart also prints about half as much as before. It carries the rules and this session's state. The reference context loads on demand with `nx brief [TOPIC]`, whose topics are `memory`, `beads`, `caps`, `map`, `rdr` and `me`. In the first release after 8.10.10, five of these topics were removed and only `me` is left.

## Settings, permissions and credentials

conexus no longer sends the text that made the API safety classifier stop some subagents (8.2.2 and 8.3.1). A subagent may commit, add, push, rebase and merge in your repositories. A short deny list covers the forms that cannot be undone (8.5.7). Agents run `bd` only where a `.beads/` directory exists, and they skip their nexus-tool steps when those tools are absent.

If a setting surprises you, run `nx settings show`. It tells you which value won and which file it came from. Use `nx settings check` to see just the errors. The first prompt of a session also flags a problem.

Since 8.5.9 your choices for `subagent_git`, `t1_nudge`, `telemetry` and other options live in `~/.config/nexus/conexus.json`. A project’s tracked `.nexus/project.json` can add instructions or tighten a rule. It can’t relax one.

The plan library has new names. The MCP tools are `answer_plan_save`, `answer_plan_search` and `answer_plan_delete`, and the CLI group is `nx answer-plan`. The old names still work for now and print a deprecation line. conexus no longer overrides a permission rule of yours that asks before a conexus tool, so that tool prompts again. Conexus tools with no rule are still approved automatically (8.5.8).

Since 8.5.9, a saved token goes only to the service it was issued for. A project's `.claude/settings.json` can set `NX_SERVICE_URL`, and `nx` used to attach your saved token to whatever host that named. Now each credential is tied to one origin. When the URL in use is another origin, nothing is sent, and the command stops with a message that names the fix. Plain `http` to a host that is not this machine is refused whenever a token would be sent. A request that carries a token also ignores the proxy and CA variables of the environment. It reads `network.https_proxy` and `network.ca_bundle` from your own `config.yml`, which you set with `nx config set`.

The plugin's guards write two kinds of usage record: routing events and the agent-dispatch record. In 8.1.x both went to your engine. Since 8.5.9 they go only when `telemetry` is true in your own `conexus.json`. A project file cannot turn it on.

## If you run several sessions on one repository

Sessions keep a status entry on a threads board and can raise asks for a person. `nx ci wait` lets a session wait for a commit's CI without polling. A session can also turn on auras, small programs that write one line on its entry when a board post arrives. Each aura is off by default. `nx aura list` shows them. [Auras](../auras.md) lists what ships, and [How agents ship](https://hellblazer.github.io/nexus/how-agents-ship.html) covers the board, asks and CI waits.

## If you are upgrading from 8.1.x

Run `nx self install` and then `nx upgrade`. The first command builds the new release beside the one in use and keeps your extras. On an install made with `uv tool install`, it moves you to that layout at the latest release. Running sessions continue using the old files until they start a new process. Don’t run `uv tool upgrade conexus` on a side-by-side install. It puts uv’s own copy of `nx` back on your PATH in place of the one Nexus manages.

In 8.5.15, `nx upgrade` installs engine 0.1.207, restarts the service, updates the plugin and generated agents, and runs the data migrations. You can repeat each step. Use `nx upgrade --dry-run` to see what’s pending. The items below cover what you may need to do before, during and after that run.

- **Windows.** Run `nx self install` a second time from the new release, so that it converts the pointers and the PATH. Then open a new terminal and restart Claude Code and any MCP host.
- **Collection IDs.** The engine can spend hours filling in the IDs on a large store. `nx doctor` shows a `Collection ids` warning while rows still lack an ID. The `Data moves` and `RDR-229 completion` rows count the work, and they need nothing from you. `nx daemon service status` shows how far each move is. A red `Data move` row means a move failed 20 times in a row and needs a person, so read what it names. When `nx doctor` or `nx upgrade` says `The engine needs one restart`, run `nx daemon service stop` and then `nx daemon service start`.
- **The retired-key sweep.** `nx upgrade` has a new step that removes the chunk metadata keys the catalog replaced. On a local install, the unattended `nx upgrade --auto` at session start runs it too. It is a real write, and it keeps no copy of a removed key. The step never accepts a leftover for you. When rows stand in the way (old section labels, notes with no key, documents with no home, NULL spans), it defers, writes nothing, names each count, and says what accepting it would destroy. To accept one, run `nx t3 retire-keys --tenant <TENANT> --apply --accept NAME=N`, once for each leftover you accept. `nx upgrade` has no `--accept`. `nx doctor` shows the `Retired chunk keys` row. On a managed service the unattended run never sweeps. An interactive `nx upgrade` defers it when your credential is a minted or data token, which is the usual one. The operator runs `nx t3 retire-keys`.
- **Two aspect rows for one document.** Engine 0.1.207 builds a unique index that refuses a second one, once the engine has filled in the collection IDs and the engine has restarted. A store that holds duplicates keeps working, and the index waits, with one warning in the engine log. Run `nx enrich aspects-duplicates` to see them, and add `--apply` to delete the extra rows. Nothing runs it for you.
- **A proxy or a private CA.** If you reach the service through one and set `HTTPS_PROXY` or `SSL_CERT_FILE` for it, move them with `nx config set network.https_proxy` and `nx config set network.ca_bundle`.
- **Scripts that edit the catalog.** `nx catalog unlink` needs `--type`. A catalog filter that is empty or only spaces is refused with exit 2, where it used to act on every row. `nx catalog list --sensitive` refuses a `--type` or `--meta` listing above 10,000 sensitive documents, and names `--owner` to narrow it.
- **A service address from the environment.** If you set `NX_SERVICE_URL`, `NX_SERVICE_HOST` or `NX_SERVICE_PORT` to reach an engine that your saved token was not issued for, export `NX_SERVICE_TOKEN` for it, or save the address with `nx config set service_url`. Plain `http` to a host that is not this machine is refused when a token would be sent, so use `https` or a loopback address.
- **Saved plans.** A plan that `nx_answer` saved while answering an earlier question is called a grown plan. A matching request label used to be enough to reuse one of these plans. The route now needs to be reviewed and explicitly trusted before the plan can serve another request.
- **The first PDF index.** It downloads the model files, about 1.26 GB, unless a Hugging Face cache already has them.

Finish with `nx doctor`. Most warnings tell you how to fix the problem. The migration runbook covers each step in detail.

## Further reading

- [Migration runbook](../migration-runbook.md), every upgrade step and how to check it
- [Choosing and naming collections](../collections.md), ids, labels and the rules for a subject
- [Backup and restore](../operations/backup-restore.md), what `nx backup` writes and how to restore it
- [Windows install](../windows-install.md), the native Windows path
- [conexus plugin settings](../settings.md), the two settings files and every key
- [Auras](../auras.md), what ships, and how to turn one on
- [How agents ship](https://hellblazer.github.io/nexus/how-agents-ship.html) and [Coordination](https://hellblazer.github.io/nexus/coordination.html), how sessions hand off work and wait for CI
- [CHANGELOG](../../CHANGELOG.md), every release in this window, with the details this essay leaves out
