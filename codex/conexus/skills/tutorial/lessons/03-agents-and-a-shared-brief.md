# Lesson 3: Agents and a shared brief

## Do

An agent starts with none of your conversation. Here you give one a brief by writing it to T1, where the agent can read it, and the agent writes one finding back. The agent is one `general-purpose` subagent, started with `spawn_agent`. It runs on your plan and costs money, so the skill asks for its own yes first, in every storage mode. If you decline, stop here: a declined lesson writes nothing, and it is offered again on resume.

After the yes:

1. Call `mcp__nexus__scratch` with action `list` and a limit high enough for every entry. Note which rows are tagged `tutorial` now.
2. Write the brief with `mcp__nexus__scratch`, action `put`, tags `tutorial` and this content. Add `created: scratch <id>` for the id it returns.

   ```text
   Brief: name the tier. In one sentence, say which tier (T1, T2 or T3) you would use
   for a note that must be found by its title in a later session, and why.
   You may write exactly one thing: one T1 entry, through the scratch tool with
   action put and tags tutorial, holding that sentence. Write nothing else anywhere:
   no T2, no T3, no files. Return the id that put gave you.
   ```

3. Start the agent: call `spawn_agent` with `fork_turns` set to `"none"` (the default forks your whole conversation and ends independence), a `message` that carries the full brief, then call `wait_agent`: it sleeps until a message arrives or its timeout passes and returns no content, because the child's final answer comes to you as a message (if it woke without one, call it again); the prompt is:

   ```text
   ## Relay: general-purpose

   **Task**: Read the brief in T1 and do what it says.

   ### Input Artifacts
   - nx scratch: <the brief's id>

   ### Deliverable
   One T1 entry tagged tutorial, and a hand-back that names its id.

   ### Quality Criteria
   - [ ] Read the brief with the scratch tool, action get, using the id above
   - [ ] Wrote exactly one entry, tagged tutorial, and nothing else anywhere
   - [ ] The hand-back names that entry's id
   ```

4. Wait for the hand-back. Add `created: scratch <finding id>` for the id it names. If it names no id, take the one new row besides the brief, since step 1, and say you did.

## Check

Declined the cost yes: not a pass, and the lesson is not done. Nothing was written, no `lesson_done:` line is written, and the lesson is offered again on resume.

Otherwise call `mcp__nexus__scratch` with action `list` again. Pass is all three:

- The finding's 8-character id is on a row whose tag list includes `tutorial`, and that row was not there in step 1. Only `list` prints tags; `get` does not.
- Action `get` with the finding's id returns a sentence. Whether the sentence is right is not judged.
- It is the only new row besides the brief. A second new row means the agent wrote beyond its brief: that is a fail, so name the extra rows, and add `created: scratch <id>` for each one tagged `tutorial` so the cleanup can find it.

## Why

An agent starts with only the prompt you give it. T1 is the one pad that a session and its agents share, so a brief written there is something you and the agent both read, and what the agent writes back lands where you can find it by id. Letting it write one named entry keeps the result predictable and the cleanup short, because you know exactly what to look for. T1 ends with your session, so nothing here outlives it.

## Undo

Apply the cleanup guards from the skill. Call `mcp__nexus__scratch` with action `delete` for the brief's id and the finding's id, each only when `list` shows it tagged `tutorial`. An extra row from the Check is deleted only when its `list` row is tagged `tutorial` and the learner says yes; an untagged row is named and left alone. Call `list` again to confirm the entries are gone, then remove their `created: scratch` lines. T1 also ends with the session.

## Deeper

[Getting started, memory and scratch](https://hellblazer.github.io/nexus/getting-started.html#memory) explains scratch notes and how a session and its agents share them. This lesson adds a real agent run that reads a brief and writes one finding back.
