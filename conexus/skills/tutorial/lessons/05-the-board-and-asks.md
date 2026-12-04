# Lesson 5: The board and asks

## Do

The threads board is a set of notes in the T2 project `threads`, one note per session, that people and other sessions read. A note can hold an ask: a question for the user, with numbered options, that the user answers with `nx ask answer`. The answer goes back as mail to the identity that wrote the note. That identity is the line `identity: <id>` at the top of the note, and an answer is routed only by it. So one identity must lead one note only. If two notes carry it, `nx ask answer` refuses and `nx ask list` reports `duplicate-identity`.

Run `nx identity show` and read the id on its first line, such as `i11`. If it prints an error, this session has no identity and no note can be routed to it: that is an expected skip of the write and the answer. Say so, write nothing, and go to the Why.

Look for a note that already carries your id. Run `nx memory list --project threads`, then `nx memory get` with `--project threads` and `--title` for each title it lists, and look for a line that is exactly `identity: <your id>`. A search is not enough here, because a missed note is a note you would collide with.

- Found: this is an expected skip of the write and the answer. Write nothing. Run `nx ask list`, which shows the whole board, not only your note. Then run `nx ask show` on one ref it lists, to read an ask in full. Both only read. Name your note's title and say whether it holds asks.
- Not found: write one note with `mcp__plugin_conexus_nexus__memory_put`, project `threads`, title `tutorial-board-<session id>`, and this content, with your id and today's date:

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

Right after it returns, write `created: memory threads/tutorial-board-<session id>`. Write no other board note for this identity until the Undo has run. Then run `nx ask list`. Your ask is `tutorial-board-<session id>/tutorial-practice`. If the list reports `duplicate-identity` for your note, go straight to the Undo and report it.

Run `nx ask show` on that ref and read the `version` line. Ask the user for a few words that choose option 1. Then run `nx ask answer` with the ref, `1`, `--expect <version>`, `--via mediator` and `--user-words "<the user's words>"`. It prints `sent: <ref>@<version> choice 1 via mediator:<session id>; tuple <tuple id>`. Right after, write `created: asks-record asks/<your id>/tutorial-practice/<version>` and `created: mail mailbox/<your id> <tuple id>`. Answer only this ref: the board holds other people's asks too. If `nx ask answer` refuses, show its message as it is and go to the Undo.

The answer sent a reply to your mailbox. Claim it as lesson 4 does: at most 5 calls of `mcp__plugin_conexus_nexus__tuple_in` with `subspace` `mailbox/<your id>`, `keys_pattern` `{"to": "<your id>"}`, `lease_s` 120, `timeout_s` 5, and a new `claimant` each time (`<your id>-tutorial-1`, then `-2`). Stop when it returns nothing. When a row's `dims.correlation_id` is `ask:tutorial-practice@<version>`, call `mcp__plugin_conexus_nexus__tuple_ack` with its `claim_id` and `claimant`, and stop. Never ack, nack or delete any other row: note its `claim_id` and `claimant`, and claim again. At the end, give every noted row back with `mcp__plugin_conexus_nexus__tuple_release`.

## Check

Found path: pass when you named your note and `nx ask list` printed, with nothing written.

Not-found path: run `nx ask show` on the ref again. Pass is a line `answer: sent at <time> via mediator:<session id> (choice 1)`. Then run `mcp__plugin_conexus_nexus__tuple_rd` on `mailbox/<your id>` with `n` 20: pass when no row has `ask:tutorial-practice@<version>` as its `correlation_id`. Your ack consumed it, or the drain hook did and showed it at your next prompt; both pass. Any refusal from `nx ask answer` is a fail; show it as it is.

## Why

A thread on the board says what a session is doing. An ask is the one place where it says that it cannot go on without a person, and it gives the choices so the person only has to pick one. The answer travels twice: as a record in the T2 project `asks`, and as mail to the identity, so the asker can check it against the ask before acting. The note is found by its identity, not by its title or the session id, which is why the identity outlives a `/clear`.

## Undo

Delete the two records this lesson wrote, by exact title. Skip a line whose thing was never made.

```text
nx memory delete --project threads --title tutorial-board-<session id> --yes
nx memory delete --project asks --title <your id>/tutorial-practice/<version> --yes
```

Then run `nx memory list --project threads` and `nx memory list --project asks` and confirm neither title is listed. The reply mail needs no delete: it was consumed, or it expires 7 days after it was sent. Your own board note, if you keep one, is yours to write again.

## Deeper

[How agents ship, decisions](https://hellblazer.github.io/nexus/how-agents-ship.html#decisions) explains how a decision reaches the person who must make it. This lesson adds a real ask, answered and removed.
