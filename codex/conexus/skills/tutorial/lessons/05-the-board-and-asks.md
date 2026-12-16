# Lesson 5: The board and asks

## Do

The threads board is a set of notes in the T2 project `threads`, one note per session, that people and other sessions read. A note can hold an ask: a question for the user, with numbered options, that the user answers with `nx ask answer`. The answer goes back as mail to the identity that wrote the note. That identity is the line `identity: <id>` at the top of the note, and an answer is routed only by it. So one identity must lead one note only. If two notes carry it, `nx ask answer` refuses and `nx ask list` reports `duplicate-identity`.

Read your `mailbox/i…` identity with `mcp__nexus__tuple_subscriptions`. Without one, write nothing and take the expected skip. Run `nx identity show` before the CLI exercise. If it says 'this process holds no identity', take the read-only path. Inspect the board with `nx ask list` and, if an ask exists, `nx ask show` on one ref. Skip all writes and answers and go to Check. A different identity or service error is a failure. Stop and report it. Only continue with matching identities.

Look for a note that already carries your id, whatever its title. Run `nx memory search "identity: <your id>" --project threads`. Each hit prints as `[<row id>] threads/<title>  (<ttl>, <date>)` and a short snippet. The search matches those words anywhere in a note, so a hit is only a candidate, and its snippet is not proof. For each title it names, run `nx memory get --project threads --title "<that title>"`, with the quotes, because a title may hold spaces. Use the result only when its title is exactly the one you asked for. The note is yours when one of its lines is exactly `identity: <your id>`. Look for that line and nothing else: in a shared tenant a hit that is not yours belongs to someone else, so do not read out or repeat any other part of it. A search with no hits, or no note with that exact line, means not found.

- Found: this is an expected skip of the write and the answer. Write nothing. Run `nx ask list`, which shows the whole board, not only your note. Then run `nx ask show` on one ref it lists, to read an ask in full. Both only read. Name your note's title and say whether it holds asks.
- Not found: write one note with `mcp__nexus__memory_put`, project `threads`, title `tutorial-board-<session id>`, and this content, with your id and today's date:

```text
identity: <your id>

## Tutorial: a practice ask
state: a practice ask from the tutorial; delete it when the lesson ends
ask: tutorial-practice
asked: <today, YYYY-MM-DD>
question: Do you want to practise answering an ask?
context: This is the tutorial's practice ask. Nothing waits on it.
option: Yes, I will answer it
option: No, leave it
reversible: yes
blocking: no
```

Add `created: memory threads/tutorial-board-<session id>`. Write no other board note for this identity until the Undo has run. Then run `nx ask list`. Your ask is `tutorial-board-<session id>/tutorial-practice`. If the list reports `duplicate-identity` for your note, another note carries your id and the search did not find it. Go straight to the Undo, which deletes only the note this lesson wrote. Name the other note the report lists, tell the learner it carries their identity, and stop: the write and the answer are an expected skip, and you go to the Check.

Read `nx ask show REF --json` for that practice ref. If an answer already exists, stop without touching it. Ask the user for a few words choosing option 1. With their explicit answer run `nx ask answer REF 1 --expect VERSION --via mediator --user-words "USER WORDS"` for this ref alone, passing the exact words as one literal argument. On refusal or failure, report it and leave the answer record alone. Only after success add `created: asks-record asks/<your id>/tutorial-practice/<version>` and `created: mail mailbox/<your id> <tuple id>` with the tuple ID printed by the command.

Claim once with `mcp__nexus__tuple_in` as in lesson 4. Match `tuple.id` to the tuple ID printed by `nx ask answer` and check `dims.correlation_id` of `ask:tutorial-practice@<version>`. Only for that reply call `mcp__nexus__tuple_ack` with its `claim_id` and `claimant`. On a mismatch or error, return any unhandled claim immediately with `mcp__nexus__tuple_release` using the same pair. A missing or unmatched claim is inconclusive. Never consume other mail.

## Check

No mailbox is an expected skip. With a mailbox but no shell identity, a successful read-only walkthrough is also an expected skip. Report which one and record `lesson_done:` without creating an ask. A failed read fails the lesson.

Found path: pass when you named your note and `nx ask list` printed, with nothing written.

Duplicate path: pass as an expected skip when `nx ask list` reported `duplicate-identity`, you named the other note, and the Undo removed your note. The lesson is done.

Not-found path: verify the current answer with `nx ask show REF --json` as in `$conexus:mailbox`. Require choice 1 and the expected version, a successful ack and a fresh `mcp__nexus__tuple_rd` on `mailbox/<your id>` with `n` 100 without the reply. A full page is inconclusive. A refused answer fails.

## Why

A thread on the board says what a session is doing. An ask is the one place where it says that it cannot go on without a person, and it gives the choices so the person only has to pick one. The answer travels twice: as a record in the T2 project `asks`, and as mail to the identity, so the asker can check it against the ask before acting. The note is found by its identity, not by its title or the session id, which is why the identity outlives a `/clear`.

## Undo

Only remove records confirmed created by this run. Check the cleanup guards before deleting each one. Require the answer's current `tuple_id` to match the saved mail ID. Never remove an answer after a refusal or replacement. Skip its command and retain any uncertain entries for review.

```text
nx memory delete --project threads --title "tutorial-board-<session id>" --yes
nx memory delete --project asks --title "<your id>/tutorial-practice/<version>" --yes
```

For each deletion you performed, run `nx memory get --project PROJECT --title TITLE` with its exact project and title and verify that record is gone. Report retained records separately. Leave the reply mail alone if it was not acknowledged.

## Deeper

[How agents ship, decisions](https://hellblazer.github.io/nexus/how-agents-ship.html#decisions) explains how a decision reaches the person who must make it. This lesson adds a real ask, answered and removed.
