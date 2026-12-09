# RDR-261 post-mortem: trimming subagent start-up context

## What the RDR set out to do

Every subagent dispatched in nexus loaded CLAUDE.md, the plugin's agent body and
the hook's injected context before it did any work, and a reviewer's first turn
cost well over 72k tokens. The RDR set out to cut that: copies of the five
read-only reviewer roles (`nexus-*`) that start without CLAUDE.md and get a
short project-named rules file instead, agent bodies cut to their role, and the
shared protocol text moved to one home in the hook. The cut had to be measured
by what the agents do, not only by token counts.

## Implementation status

Implemented. Phases 0 to 3 are closed (nexus-y1ijm.1 to .4). A reviewer's first
turn in nexus is 54.4k to 56.2k tokens, under the 72k bar. The ten bodies are
159,411 bytes against 224,541 before. The tier-read regression the cut caused
was fixed in conexus 8.5.15. In the week after, every agent type with the fix
in its prompt made start-of-work reads at or above the pre-cut rate
(`nexus/rdr261-discovery-reads-week-2026-12-09`). The agent-outcome eval passed
on the shipped text with the current CLI (`nexus/rdr261-eval-v871-run-2026-12-09`).

## What diverged

**The body cut stopped agents from reading the memory tiers.** The cut moved
the mandatory start-of-work reads out of the agent bodies, which sit in the
system prompt, into the hook's protocol block, which arrives later as an
attachment. Agents stopped doing them. The `nexus-*` copies made no discovery
read in 21 dispatches, and plugin agents in other projects fell as far (the
developer from 42 of 144 dispatches with a search to 1 of 26). It shipped to
every plugin user in 8.5.12 and was found only by the close critique, not
by any test. The eval could not have caught it: its sandbox never reaches the
memory tiers, and its graders score output blocks, not reads. The fix put one
start-of-work line back at the head of each body.

*Drift: unvalidated assumption* (that an instruction keeps its force when it
moves from the system prompt into a later attachment).

*Drift: missing failure mode* (the eval measured outputs, and nothing measured
the reads the cut could remove).

**The protocol lost its one home.** The design moved the shared protocol text
(9.3 to 18.6 KB per body) out of the bodies on the belief that the hook already
injected the tier-read order for every agent type. It did not: the hook skips
its storage blocks for the code-review and code-nav types, so for
code-review-expert and codebase-deep-analyzer the order lived only in the body.
After the fix the start-of-work line sits in each of the ten bodies on purpose,
and the protocol has several homes (those lines, the hook's block and
`CONTEXT_PROTOCOL.md`). A plugin user saves about 1.3k to 1.8k tokens per
reviewer turn.

*Drift: unvalidated assumption.*

**The first-turn prediction missed.** The RDR predicted 44.9k tokens; the
measured first turn is 54.4k to 56.2k. The bar (72k) was met.

*Drift: unvalidated assumption.*

**The close record carried a wrong known gap.** The close critic said the
shipped bodies were never re-scored after 8.5.15 and 8.5.16. The bodies in
v8.7.1 are byte-identical to the tree the 12-02 run scored. Checking the git
tree hash before asking Sam would have saved the ask.

*Drift: internal contradiction* (the record against the artifact).

## What stays open

- The Claude desktop app's own plugin copy was at 8.5.12, without the fix, and
  its projects kept the lower read rates until it updates.
- Why the critic copy's reads fell before the fix is not established; the fix
  raised it to 131 of 135 dispatches.
- The independent-reviewer exception was read more broadly than written (3 of
  3 briefs naming T1 ids skipped every search).
- `.nexus/subagent-rules.md` has nothing that keeps it current with AGENTS.md.

## For the next one

Before cutting text an agent is told to obey, measure the behaviour that text
produces in live transcripts, before and after. Output graders in a sandbox do
not see it.
