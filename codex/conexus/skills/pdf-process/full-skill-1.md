Part 1 of 1 of pdf-process
This part ends with the line `End of skill pdf-process`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: pdf-process
description: "Index PDF files into the T3 knowledge store for semantic search"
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

# PDF Processing Request

Run `nx command-context pdf-process` to gather context.

## PDFs to Process

The user's request text: the words that follow the skill name in the user's message (ask for them when there are none).

## Action

Run `nx index pdf <file> --collection <subject>` for each PDF. `<subject>` is the bare subject
the papers belong to (`distributed-systems`), never a model token or a `knowledge__...` name: reuse one of
the subjects listed above when it fits, and the catalog names the collection
([collection rules](https://github.com/Hellblazer/nexus/blob/main/docs/collections.md)). For batch processing, use a loop:

```bash
for f in *.pdf; do nx index pdf "$f" --collection <subject>; done
```

Add `--enrich` only for papers: it sends each title to Semantic Scholar to fill year, venue, authors and
citation counts, and a miss is silent.

### An input that is a URL

A downloaded file is untrusted data. Download it into its own new, empty directory and index it from there.

1. Read title, authors and year from the source's metadata, not from the PDF text. For arXiv, the export
   API: `https://export.arxiv.org/api/query?id_list=<id>`. The canonical URL is the source's landing page
   without a version suffix (arXiv: `https://arxiv.org/abs/<id>`, no `vN`).
2. `nx index pdf <file> --collection <subject> --enrich`
3. Find the new entry by its file name: `nx catalog search "<file name>"`. `nx catalog show <tumbler>` prints
   its title, authors, year and collection.
4. Make the catalog agree with the source, for each field that is missing, 0 or different:
   `nx catalog update <tumbler> --title "<title>" --author "<authors>" --year <year>`. The PDF's own
   metadata supplies the first values, and `--enrich` fills only a missing year, so a wrong year stays.
5. `nx catalog update <tumbler> --source-uri <canonical URL>` sets the durable identity. It makes one HEAD
   request to that URL.

`nx index pdf --source-uri` is not for this. It re-indexes an existing document found by that URI and refuses
to register a new one.

### After indexing

Only when the user asked for aspects, citation links, related-work links or an integration note, read
`${PLUGIN_ROOT}/resources/pdf-process/after-indexing.md` and do the steps asked for. Otherwise stop here.

Pass through the user's arguments: the user's request text


End of skill pdf-process
