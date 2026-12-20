Part 1 of 3 of orchestration
This part ends with the line `Next: full-skill-2.md`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: orchestration
description: "Use when unsure which agent or skill fits a task, or when dispatching and gating agents (briefs, review gate, debugger escalation, pipelines)"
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

<!-- hard-stops -->
- Dispatch every child with `spawn_agent` `fork_turns` set to `"none"` and a task name that ends with the round number, and never
  reuse a name. A child you cannot dispatch independently is not a review.
- Before either reviewer runs, write "Ship when <X>" in the relay, where X is the condition that ends the gate (never "no criticals").
- Run both `code-review-expert` and `substantive-critic` on every implementation: a clean review from one never excuses skipping the
  other. Triage each finding as a ship-blocker or a bead, never both.
- Round 2 is one confirmation pass per reviewer, after a ship-blocker was fixed. A round 3 needs the human to ask for it by name.
- Commit (explicit paths, never `git add -A`) and close the bead only after both reviewers are clean. A reviewer returns its gate
  record in its final message, and you store it.
- Never act on a notification's claim. Re-derive ground truth first (`git status --porcelain`, file mtimes, the agent's own
  write-back) and re-run each VERIFY command yourself before you accept a round: a reported count is not a check.
- The orchestrator pushes, since a push to a PR branch cancels its CI run; a child pushes only when its brief says so. Never push
  to a protected branch such as `main`, never use `--force`, and never push without the user where the project requires it.
- Stop a process only by a pid you started and checked: never `pkill`, `killall` or `kill $(pgrep ...)`. Delete only paths your own
  commands created and recorded, by exact name, never by glob or modification time.
<!-- /hard-stops -->

# Orchestration Skill

Reference skill for agent routing and pipeline coordination. See [reference.md](./reference.md) for routing tables, pipeline templates, and the decision framework.

## When This Skill Activates

- When the task is ambiguous about which agent to use
- When coordinating work across multiple agents
- When user needs help choosing the right approach
- When setting up multi-agent pipelines
- When workflow routing decisions are needed

## How to Use

1. Consult [reference.md](./reference.md) for the routing graph and decision framework, and for § Skill Routing (which skill fits a situation), § nx_answer, § Working Rules (the step-log tool, storage tiers, T2 ttl), § Common Mistakes and § Red Flags
2. Match the request to the appropriate agent or pipeline
3. Dispatch the agent directly using the relay format from [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md)

There is no orchestrator agent. The caller (main conversation or skill) dispatches agents directly using the routing tables.

## Subagent Dispatch: Design-of-Record Brief Template (MANDATORY at dispatch time)

Every subagent dispatch is briefed from a design-of-record written before dispatch, stored in T1, and referenced by id in every downstream brief (developer, both reviewers, every fix round). The agent never re-derives a decision.

Where a dispatch hook runs (the sub-agent start hook in Codex), it copies the T1 entries a brief names by id, and the entries tagged `map`, into the agent's context (up to six entries, 6 KB in all; the first one named is kept whole, a cut one ends with the id to `get` for the rest), so naming the id delivers the text; with no such hook the agent reads the id itself, and the brief names it either way. Text several briefs share (the acceptance bar, locked invariants, verify commands) goes in one T1 entry that every brief names, not pasted into each, so the copies cannot drift apart. Entries a brief does not name stay ids and tags in the agent's index, which keeps an independent reviewer from reading sibling findings.

**Discovery map.** The first agent on a piece of work, or the caller, puts the file:line touch sites and the key search results it found in one T1 entry tagged `map`; every agent is told to create it when none exists. The hook copies `map` entries into each later agent, named or not. Agents read it before they grep, put what they add under the same tag, and recheck the sites after edits. Agents that repeat each other's searches are the cost this removes; a brief that names only decisions does not.

Mandatory-fields skeleton:

```
## <BEAD-ID> DESIGN OF RECORD (<role>, <date>)
PROBLEM: <one paragraph: observed behavior vs expected, with the pointer that proves it>
DECISION: <the chosen fix, named, with the authority that backs it (RDR/decision/file:line)>
REJECTED: <each rejected alternative + the concrete reason it breaks something, with file:line>

## TASK ITEMS  (numbered; one deliverable each)
<N>. <imperative statement>  <file:line for every site to touch>
     Constraint: <what must remain true>
     Test: <the specific assertion required>

## LOCKED INVARIANTS
- <wire contract / API shape / predicate that parallel halves must both honor, verbatim>
- <house patterns that must not be violated, with the precedent file:line>

## OUT OF SCOPE
- <explicitly deferred item> -> <residual bead id or "file a bead">

## VERIFY (commands, exactly as the agent must run them)
- <test command scoped to the change>
- <lint command>
- Report the collected test COUNT, not a description.
- Verification runs FOREGROUND inside the agent's own turn. Never leave a verification command running in a background terminal session: wait for it to finish inside the turn and read its output before you hand back.
- Close the hand-back with a VERIFY block in the § VERIFY Line Convention shape below — one line per claim, not prose.

## WRITE-BACK (mandatory, before returning)
mcp__nexus__scratch(action="put", content="<bead> <phase> ...", tags="<bead>,<role>,<phase>")
Report the returned entry_id VERBATIM. It is a UUID; do not invent a title-shaped id.

## HAND-BACK
Your final message to the orchestrator: outcome, artifact paths, deviations (each labelled DEVIATION with rationale), blockers.
Shared tree: never git add/commit. Hand back diffs + paths. Unless the brief tells you to commit; in a linked worktree the brief assigned you, commit as the brief says.
```

Non-negotiable fields: bead id; design-of-record T1 id (referenced, never restated); file:line for every touch site; locked invariants; verify commands (foreground-only, per above); write-back tags; deviation-reporting instruction.

## Notification Handling (idempotent, MANDATORY)

Task notifications are at-least-once, unbounded-delay, and cross session boundaries. A resumed agent re-notifies under the same task-id, and a notification can surface in the NEXT session after the agent already finished.

1. Key on task-id. Maintain a handled set; a repeat notification for a handled id is a no-op unless its content differs.
2. Never act on a notification's claims directly. Re-derive ground truth first: `git status --porcelain`, file mtimes, and the agent's own T1 write-back (the write-back, not the notification, is the artifact of record; for a code reviewer or critic the hand-back report is the record, and the stop hook does not ask those roles for a T1 entry). Where to look: T1 has three distinct scopes. MCP-tool `scratch` is scoped to the session id leased at MCP-server spawn and moves only when a `/clear` or `/resume` handoff marker is consumed (the old session's rows strand rather than migrate), so a background agent's write-back lands in the scope that was current when it wrote; a session is swept once it has been idle 24 h, and its flagged rows reach T2 at session end and when the session moves to a new id. `nx` CLI `scratch` is scoped to the current transcript session if a live lease exists, else a shared fallback. A process's session id comes from `NX_SESSION_ID`, `CLAUDE_CODE_SESSION_ID`, or its own identity token file; there is no machine-wide current-session file. Check the MCP scope before declaring a write-back lost.
3. Before treating a write-back as missing, confirm the agent has actually terminated. Searching T1 while the agent is still running and treating absence as loss is the recurring false-loss pattern.
4. A late notification arriving after recovery work is already complete is informational only. Reconcile it, and CORRECT any recovery note that recorded a now-falsified claim.
5. Never background-dispatch near a session pause; a live agent at session end cannot be recovered except by hand.
6. A long job or wait you start by hand (a CI wait loop, a remote suite) has no hook behind it, so register it as work your session owns: `nx identity work register --kind wait --ref <what>` when it starts and `nx identity work done --kind wait --ref <what>` when it ends (`nx identity work run --kind remote-run --ref <what> -- <command>` does both for one command). The restart's ready check lists it and asks you before it cuts it off. The label never blocks the job, and a row nothing has written for 12 hours or that predates your session reads stale.

## Resuming a Worktree Agent

After the session is cleared or restarted, prefer a fresh child over resuming the old one: dispatch it into the same worktree and relay the old one's last-known state (branch, file list, what it had done) in the brief. Read the worktree's state with `git -C <worktree-path> diff` and `git -C <worktree-path> status --short`, never a bare `git diff` from another directory. If the coordinator must commit for it, commit pathspec-limited after reading that diff.

## Sending a Mid-Turn Message to an Agent

For your own active Codex child use `send_message` with its task name or agent ID, then `wait_agent` for its reply. For Nexus mail, have the recipient confirm its own `mailbox/i…` with `mcp__nexus__tuple_subscriptions`. Never address Nexus mail to a Codex task name or thread UUID. Follow `$conexus:peer-messaging` for host delivery and `$conexus:mailbox` for claims.



Next: full-skill-2.md
