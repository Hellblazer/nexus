# From 7.6.1 to 8.1.2

If you’ve been using Nexus for a while, you’ve probably accumulated a good deal of material that would be difficult to reconstruct from your Git repositories. You can always index the code again. The notes you made while you were working on it, and the connections you established between the code and the papers you were reading, are another matter.

I want to be able to back up that work, move it to another machine and pick up where I left off. In the three months between Nexus 7.6.1 and 8.1.2 we finished bringing all of it into a single Postgres database. In the process we changed how Nexus indexes the material and how it decides which passages to return when you search for it.

Getting an existing installation from one release to the next gave us a good deal more trouble than I’d anticipated. On a large local store the upgrade to 8.0.0 could spend twenty minutes or more writing to disk without saying a word about what it was doing. Restarting the engine was a perfectly reasonable response. Unfortunately, each restart threw away work Postgres had already done on the index.

I’ll come back to that upgrade once we’ve had a look at the changes to the store. There’s also quite a bit to catch up on if you use Claude Code, particularly if you run several sessions at once, and this was the period in which we got Nexus running natively on Windows.

If you’re about to upgrade from 7.6.x, read the upgrade section first. There’s a one-way migration of the vectors and you’ll want to check how much space is available on the disk that holds your data.

## Why we moved to Postgres

A note in memory, a document in the catalog and the passages you find when you search for that document are all part of the same project as far as I’m concerned. I’d like to be able to back them up together and have some confidence that when I restore them they’ll still agree with one another.

By 7.23.0 we’d moved the last of the SQLite data into Postgres. Session scratch, memory, the catalog and the vectors now live in the same database behind the engine. We’ve dispensed with both SQLite and ChromaDB. You may still have an old `memory.db` or `.catalog.db` lying around. If `nx doctor` identifies the file as safe to delete, you can remove it.

We used to trust every local connection to the cluster. In 7.74.0 we switched new clusters to scram-sha-256 with a superuser password. Existing clusters switch the next time the service starts. If you connected directly with a local tool, you’ll need the password the service keeps.

From 7.95.0, the engine will not start on PostgreSQL older than 17. It logs `pg_version_below_floor` and stops before it touches the schema. If your local data directory came from an older PostgreSQL, run `nx daemon service pg-upgrade --old-bin <bin dir>` (from 7.99.0). It is a dry run until you add `--apply`.

On a managed service, we used to read the whole catalog as part of starting a session. We took that work out of the automatic upgrade in 7.91.0 and limited upgrades to one at a time per configuration directory. Run `nx upgrade` yourself once, from one machine, to finish the data changes.

## How often does the index miss a match?

Two embedding models can produce vectors of exactly the same width and disagree entirely about which documents are close. We used to let them share an HNSW index. In 7.73.0 (engine 0.1.150) we partitioned the chunk table by model, then by tenant. A search now reads just your data for one model.

On a local install, the first engine start rewrites every vector. You need at least 2.2 times the size of the vector tables in free disk space. You can’t reverse that migration.

We ran into a different problem with small collections. Search a shared index first and filter by collection afterwards, and you can miss the closest matches in the collection you asked for. With so few rows we might as well check them all.

In 7.77.0 we started doing an exact search below 20,000 rows. At or above that size each collection gets its own partial HNSW index. The engine builds one at a time while writes continue. On the managed service those searches went from most of a second to tens of milliseconds. Set `NX_SEARCH_PCI=0` to stop the engine building or dropping indexes. It can still use the ones it has.

What interests me about an approximate index is how often it misses something I’d have found with an exhaustive search. For any one query we can find out. Run the query again, this time comparing the query vector with every row, and see how many of the nearest neighbors the index found.

Doing that on every search would defeat the purpose of having an index. Since 7.97.0 (engine 0.1.181) we’ve been doing it on a sample of recent queries for each indexed collection. `GET /v1/status` counts the indexes marked green, red or unmeasured. If one turns red, reindex the collection. The engine reports the problem and leaves the rebuild to you.

## Which document did that passage come from?

Suppose two papers quote the same paragraph. Storing the text of the paragraph once seems reasonable enough, particularly if you’re also paying to embed it. What we overlooked was that the file name has no business being on that same row. The paragraph belongs to both papers, and the two papers may have entirely different publication dates.

In practice a search could turn up the paragraph and attribute it to whichever paper we’d indexed last. More surprisingly, if you restricted the search to the year the other paper appeared, you could lose the match altogether.

The catalog knows which documents own the passage. In 7.90.0 we started using it for paths in search and `query`. In 7.91.0 we began checking `where` filters for tags and categories against each owner. We extended that to metadata, aspect and graph searches and to `get` in 7.95.0. As of 8.0.0 the client writes only chunk keys on the chunk row. The catalog also decides when a note expires.

## Search and answers

“Which companies were affected?” is an awkward question to answer well. If the answer names four companies, how do you know there wasn’t a fifth?

In 7.89.0 we taught `nx_answer` to check whether the passages it found cover each part of a question. When something’s missing you’ll see `[insufficient-evidence: <n> unresolved]`. The check costs extra model calls. Set `NX_ANSWER_COVERAGE=0` to turn it off.

Questions that ask for a list used to get a single query and skip that check altogether. Since 7.97.0 the built-in `entity-resolution` plan follows links and ranks results before writing the answer and checking coverage. It takes considerably longer.

If you set `entity.collections` (7.95.0), a plan can look up a document by matching an entity key to its exact title. From 7.97.0 the coverage check also uses that mapping by default to fill gaps. On the HERB test we got every company right. We still haven’t measured precision when an answer relies on a join the coverage check couldn’t confirm.

We replaced Docling with MinerU in 7.89.0 for `nx index pdf`, `nx dt index` and `nx dt capture`. The old options still work. They print a notice and run MinerU.

One of the easier changes to justify came from timing 35 sentence-length queries locally. Hybrid search used to check both full-text and trigram matches before ranking the results. The trigram check cost 20 to 30 times as much and let through zero rows.

We now skip trigrams for queries longer than eight words. That costs us a way of finding a passage with one word changed, or an identifier buried in a sentence. The managed service got the change in engine 0.1.185 on 9 November. Local installs got it in 8.1.0 with engine 0.1.186.

We also fixed a case where hybrid search returned too few results, sometimes none. Plenty of chunks matched the text, but closer matches that failed the text filter crowded them out. In 8.1.2 (engine 0.1.187) the engine ranks the qualifying set exactly in that case.

## Sensitive documents

Since 7.96.0, you can mark a document as sensitive. Nexus then keeps it out of what goes to the LLM or to an outside embedding service. Set the flag when you add the document, with `--sensitive` on `nx index pdf`, `nx index md`, `nx dt index`, `nx dt capture` or `nx store put`. You can also set it later with `nx catalog sensitive`. A local install embeds a sensitive document with the local model. Only `--ack-external-embedder` sends it to Voyage. In cloud mode the CLI requires that flag and first tells you what will leave the machine. The MCP `store_put` tool cannot acknowledge, so it refuses. Nexus records every change of the flag, with its reason when one is given and the person who made it.

Since 7.98.0, reads obey the flag too. A read that sends data to a model, such as `nx_answer` or taxonomy discovery, asks the engine to remove flagged chunks inside the read. On an engine that cannot do this, the read refuses. By default the MCP read tools do not give flagged hits to the model of the session. `nx dt index` copies the DEVONthink AI exclusion setting into the flag. The flag has known gaps, listed in the sensitivity guide. Read the guide before you depend on the flag.

## Install and platforms

In 7.81.0 we added a `setup` tool to the conexus plugin’s MCP server. Say “Set up Nexus” to install the CLI, with a local service or on its own. Check the result with `nx doctor`. For a managed service, setup opens a page on your machine where you enter the token. The model never sees it.

We’ve recommended the plugin for Claude Desktop since 7.83.0. The old extension can’t update itself. Its notice explains how to switch.

Nexus now runs natively on Windows x64. 7.72.0 installs and runs the local engine, the bundled PostgreSQL 17 with pgvector, and the CLI. You do not need WSL. 7.72.1 fixes a hang in MCP search on Windows. The executables are not code-signed yet. Windows on ARM and 32-bit Windows refuse to install. `nx init` checks Smart App Control before it provisions, and `nx doctor` reports it (7.81.0). The Windows guide lists the supported versions.

## Why restarting made the upgrade slower

Back to that silent upgrade. Two different things were going on. While the engine was migrating the schema it gave no indication of progress. Once it got to building the per-collection indexes, we’d managed to tie the lifetime of a build to the lifetime of the engine process, even though Postgres was doing the work.

Restart the engine and the current build began again from scratch. Restart it often enough and a collection towards the end of the queue might never get an index. The particularly irritating part of this was that Postgres could have gone on building the index while the engine restarted.

On 10 November we shipped the fixes in 8.1.0 through 8.1.2, with engines 0.1.186 and 0.1.187.

In 8.1.0 a build can survive an engine restart if Postgres stays up and the schema stays the same. The next engine finds the finished index. If the build fails, we retry it in the same pass instead of waiting ten minutes. In 8.1.2 the build can survive even if the engine process is killed.

We also gave each build more memory, up to 1 GB on the bundled Postgres. In a local test, building an index on 40,000 rows took about 35 seconds, down from 125. On 80,000 rows the build wrote at most 1.2 GB to disk, down from about 3.2 GB. Use `NX_SEARCH_PCI_BUILD_MEM_MB` to change the memory allowance.

Check `GET /v1/status` in 8.1.2 to see what the engine is doing and whether it’s safe to stop. A reboot, a stop with `--with-pg` or the first start after an upgrade that changes the schema still interrupts the build. The next pass starts it over.

That still leaves the person sitting at the terminal wondering whether it’s safe to interrupt an upgrade. As of 8.1.0, `nx upgrade`, `nx self install` and `nx doctor` show the current step and elapsed time, including waits for the engine. Downloads show size, rate and time remaining. A new Claude session also leaves a healthy storage service alone when two Nexus clients are installed.

We cut out some repeated reads of the catalog. On a large store, `nx doctor` went from three or four minutes to about 15 seconds. In 8.1.1 the data steps for an upgrade from 7.x took about three minutes on a 140,000-row store, down from nine.

In 8.1.2, if the engine restarts during a data step, `nx upgrade` waits up to two minutes locally or pauses 15 seconds on a managed service, then retries. If the engine is still down, the next `nx upgrade` picks up the deferred step.

Run `nx backup` before your next upgrade. We don’t run it automatically. In 8.1.2 it copies the local database to a single file about the size of the database while the engine keeps serving requests. Support for backing up a cloud tenant came later, in 8.2.3.

## Waiting for another session or for CI

We use the tuple space to hand work from one session to another. One session writes a short record and another claims it. We introduced that in 7.41.0, added claim renewal and replies with acknowledgements in 7.44.0, and set size limits in 7.45.0. In 7.51.0 we added boards, queues, locks and a way to give a claim back.

A session started without the channel flag, including one in the Claude Desktop Code tab, can run `nx tuple wait` in the background to resume when mail arrives (7.90.0). In 8.0.0 we put CI results on a board. If you host the GitHub webhook adapter (RDR-220), `nx ci wait <sha>` prints one line per run and sets the exit code for scripts.

## When an agent needs your decision

With several sessions running it’s quite possible to be the only person holding up a job and have no idea anybody is waiting for you. A question in a terminal window you haven’t looked at for a couple of hours is particularly easy to miss.

Sessions using the conexus `asks` skill put the question in their status entry on a shared board, along with the options and an indication of which choices you can undo.

`nx console` puts open questions first (7.86.2). Since 7.97.0 you can use `nx ask list`, `show`, `answer` and `digest` in the terminal. Nexus routes each answer back to the session that asked.

## Small programs for repetitive work

We were asking agents to write the same kind of record over and over, then relying on every agent to get the format right. In 8.0.0 we handed two of those jobs to Lua procedures. The agent supplies the facts and stores the formatted record the procedure returns.

Since 7.99.0 you can run a library procedure with `nx run NAME` or the MCP tool `procedure_run`. A four-line header declares its arguments and what it may read. Nexus checks the procedure before running it in a separate Lua 5.4 worker with an empty environment and limits on instructions, memory, time and result size.

## What survives compaction

We looked at two automatic summaries from one long Claude Code session. Each retained about half a percent of the context. That’s asking a lot of a summary. I’d prefer to leave it room for the parts of the discussion we’d have trouble reconstructing later. Git can tell us which worktree we were in and which files we’d changed, so we can save that information separately.

Since 7.91.1 a conexus hook saves a checkpoint before Claude Code replaces the conversation with a summary. It records the session’s notes, worktree, branch, HEAD, open tasks, uncommitted files, open pull requests and recent commits. After compaction another hook restores the checkpoint to the context and adds the summary to the same file.

We assumed the checkpoint would be needed within 30 minutes. Claude Code can compact a session after about an hour of inactivity and, since 2.1.314, use the summary at the next message, possibly hours later. In 7.94.0 we started pairing each checkpoint with the compaction that uses it. In 8.1.2 we extended the lifetime of an unused checkpoint from two days to seven because another session’s hook could delete it before the idle session resumed.

## If you are upgrading from 7.6.x

Read through the items that apply to your installation before starting the upgrade. Make sure you have a current backup of the store. In particular, the first two can prevent the engine from starting. The list also covers a safeguard added after 8.1.2 for people coming straight from 7.6.x to a later release.

- **Free disk, on a local install.** The first start of the 7.73.0 engine rewrites every vector in one transaction, and that cannot be undone. Before you upgrade, check that the disk holding the Postgres data has at least 2.2 times the vector tables in free space. Also reindex or delete any collection whose vectors do not match its model's width. Either problem stops the migration, and the engine stays stopped.
- **A local cluster older than PostgreSQL 17.** The engine will not start on it. Copy the data directory, run `nx daemon service pg-upgrade --old-bin <bin dir>`, read the dry run, then run it again with `--apply`. If you do not need the data, move the directory aside and run `nx init`.
- **A store with old chunk rows, on the bundled local Postgres.** Since 8.2.1, a first start that would delete legacy-width chunk rows is refused until you run `nx backup` after the refusal. A backup taken earlier does not count. Then run `nx daemon service start`, not `nx upgrade` again. `nx upgrade` tells you so.
- **The managed service.** Run `nx upgrade` once yourself, from one machine, so the data steps that the automatic upgrade skips run for your tenant.
- **Note expiry.** 8.0.0 reads a note's expiry from its catalog entry, so some lapsed notes become due. With the 8.0.0 client, `nx catalog backfill-meta --list-ttl-first-sign` is a dry run. It lists the lapsed notes the first expiry sweep under the new rule would retire. Read the list before that sweep runs.
- **The desktop extension.** If you installed Nexus in Claude Desktop as the `.mcpb` extension, switch to the conexus plugin and remove the extension.
- **A self-hosted engine role with BYPASSRLS that is not a superuser.** The engine refuses it from 7.95.0. Run `ALTER ROLE <role> NOBYPASSRLS` as a superuser, then restart.

If you’re on 7.6.x, run `uv tool upgrade conexus` first. Then run `nx self install` to move to side-by-side installs and keep PDF support. You need this step because `nx upgrade` can tell you about a newer client but can’t install it.

Now run `nx upgrade`. It installs the engine version the client requires and updates the running service, the database roles and grants, the plugin and the plan library. It also fills in the new catalog fields. The engine migrates its schema on first start, and the next service start switches the local cluster to password authentication. You can repeat these steps.

There’s one repair you’ll have to request explicitly. In 7.6.1 some `nx store put` and MCP knowledge writes left chunks without catalog entries. We fixed new writes in 7.7.0. For older ones, run `nx catalog orphan-backfill synthetic <collection>` to register the missing entries.

Then run `nx doctor`. No row should show as failed. The migration runbook has the detail for each step.

## Further reading

- [Migration runbook](../migration-runbook.md), every upgrade step and how to check it
- [Sensitive documents](../sensitivity.md), what the flag covers and what it does not
- [Backup and restore](../operations/backup-restore.md), what `nx backup` writes and how to restore it
- [Windows install](../windows-install.md), the native Windows path
- [The tuple space](https://hellblazer.github.io/nexus/tuple-space.html) and [Coordination](https://hellblazer.github.io/nexus/coordination.html), how agents wait and hand off work
- [CHANGELOG](../../CHANGELOG.md), every release in this window, with the details this essay leaves out
