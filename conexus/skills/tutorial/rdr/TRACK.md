# The RDR Track

Read by `/conexus:tutorial rdr` and by nothing else. It holds what the skill defers to the track: the lessons, the pick rule, the progress note's extra line, the sandbox bounds and the paid steps. The loop, the ledger, the cleanup guards and the off-machine rule are the skill's own.

The track teaches the RDR loop on a toy decision: research, gate, fix, accept and close. Each lesson is one file in this directory with five parts: Do, Check, Why, Undo, Deeper. Load one lesson file at a time.

## Lesson ids

Read the lesson by one of these exact names, in the `rdr/` directory beside this file, never a guessed one. If the Read fails, name the file and stop.

- `1a`: `01a-bootstrap.md`
- `1b`: `01b-the-practice-repository.md`
- `2`: `02-research.md`
- `3`: `03-the-gate.md`
- `4`: `04-fix-the-findings.md`
- `5`: `05-fix-check-and-regate.md`
- `6`: `06-accept.md`
- `7`: `07-close-and-cleanup.md`

Lesson 1a runs in the learner's own session. The learner then restarts Claude Code in the practice repository, and lessons 1b to 7 run there.

## The pick rule

The skill picks the next lesson from the `lesson_done:` lines only, and under `rdr` it takes the ids from the list above, in that order. `next:` is a record for the learner and the pick ignores it; its value is one of those ids.

- On resume, the next lesson is the first id with no `lesson_done:` line.
- Within a run, after a skip, it is the first id after the skipped one with no `lesson_done:` line.
- A lesson that is skipped writes no `lesson_done:` line and is offered again on resume. A no to a paid yes is not a skip (see below).

The numeric rule of the nexus tutorial cannot name 1a and 1b, and would return 1a again after the restart, so it does not apply here. Lesson 1a writes the note's first lines (`sandbox_dir:` and `created: dir`), then `lesson_done: 1a` and `next: 1b` after its Check. Lesson 1b finds the note again by the skill's title rule, or by the fallback below, and writes `lesson_done: 1b`.

## The progress note

One T2 note in project `rdr-tutorial`, not the nexus tutorial's `tutorial`, so the two tracks share no note. Its title is `progress-<identity id>` when the session holds a seat, and `progress` otherwise. It has the skill's line shapes and one more:

```text
rdr: <RDR number>
```

One `rdr:` line for each RDR number the track wrote: `001`, and `002` for the fixture copy.

The note holds one `session:` line. The restart before lesson 1b is a new session with a new id: when a write finds a `session:` line that names another id, it replaces that line with this session's id and does not add a second one. Under `rdr` this replaces the skill's rule to add the line only if it is absent. Nothing in the track reads an older id: the skill's `session:` guard applies to the `tutorial-scratch` and `threads` titles, and the track writes neither.

After the restart, the session in the practice repository may hold a different seat, or none, so its title rule can miss the note that lesson 1a wrote. The fallback runs only when no note is found under this session's title and the session's working directory is a directory whose name starts with `rdr-tutorial-`. Then list project `rdr-tutorial` and take only a progress note whose last `sandbox_dir:` line equals that directory's real path (`pwd -P`). If no note matches, it is a first start, as before. From then on, read and write that note by the title it was found under. This fallback is the rdr track's own: under the nexus track the skill's title rule alone stands.

## Cost-yes lessons and skips

Cost-yes lessons: 3 (gate critic) and 5 (fix check and real re-gate).

Each of them holds a paid yes, and a no selects the free path: the free path runs, the Check still runs, and `lesson_done:` is written. `lesson_done:` is withheld when the lesson does not pass its Check: a skip (including one chosen after a failed Check), or a refusal or stop (lesson 1b stops when the practice repository already holds records, and when the session was not started there). That lesson is offered again on resume.

The track has no expected skip based on identity. That is a rule for writing its lessons: none may depend on a session identity, so the skill's identity skips for lessons 4 and 5 do not apply. An expected skip is only a part that a lesson's Check names as not applying; the Check passes and `lesson_done:` is written.

## Sandbox bounds

The track's own steps may write only inside these bounds, and each delete checks them first.

- Files: one directory whose real path lies inside the OS temporary location (symbolic links resolved), whose final name starts with `rdr-tutorial-`, and which equals a `sandbox_dir:` line in the note. No other path is deleted. The directory is removed last, after every T2 delete, because the session's own directory is the sandbox from lesson 1b on.
- T2: the track's own steps write only to projects `rdr-tutorial` (the progress note only), `<sandbox>_rdr` and `<sandbox>`, where `<sandbox>` is the final component of the sandbox directory. The track's own titles go in `<sandbox>_rdr`: `001`, `001-research-<seq>`, `001-gate-latest`, `001-gate-critique-<date>-r<N>` and `001-fix-check-<sha>`, and the three fixture titles `002`, `002-gate-latest` and `002-gate-critique-<date>-r1`. Each delete names its exact title from a `created:` line. No lesson or cleanup deletes a whole project.
- Commits: the track's commit steps (lessons 1b, 3, 4 and 6) use the commit message exactly as given, with no trailer: no `Co-Authored-By` line and no other line added.
- Session: the RDR skills write into the repository their session started in, so the learner starts Claude Code in the practice repository before lesson 1b. Lesson 1a prints the restart instruction, and the first action of 1b checks it.
- T3: the track's own steps write none. Lesson 7 declines the post-mortem offer and skips the reindex, the two steps of the Abandoned close flow that touch T3. Lessons 3 and 5 skip the gate skill's optional T3 copy of a critique, a step the track skips and not a question it asks, and research entries skip the optional catalog link.
- Beads: none is created and the track writes nothing with `bd`. The one `bd` call is read-only: the `nx rdr preamble rdr-create` of lesson 1b runs `bd list` and may print the in-progress beads it finds. The planning handoff is declined in lesson 6, and the track does not offer the yes.

The T2 bound is not exhaustive. It covers the track's own steps plus the listing of project `<sandbox>` after each paid run: a paid critic run (lesson 3, or lesson 5 on an opt-in) may write its gate record under `<sandbox>`, the repository's own name, with a title of its choosing, so the lesson lists that project after each such run and ledgers every title it finds.

A real critic or RDR-skill run is an agent whose own instructions allow more. It may write T1 scratch, promote notes to T2 under a project it chooses, or write to T3. Cleanup removes only the ledgered titles in `<sandbox>`; it does not remove any other write of that kind. The lesson says so, and the check for T3 is a comparison of `nx collection list` before and after the whole run.

## Paid steps

Each paid step has its own yes, in every storage mode, and a no takes the free path. On a first pass lesson 3 asks the yes for the gate critic, and lesson 5 asks the opt-in for the fix check and, after a yes to that, for the re-gate. No paid step runs without a yes.

| Step | Default on a first pass | Paid if the learner opts in | Runs if opted in |
| --- | --- | --- | --- |
| Lesson 3, gate Layer 3 | asked; one critic run behind its own yes | yes | 1 |
| Lesson 5, fix check | taught, not run (the refusal and the consensus rule) | yes | 3 |
| Lesson 5, re-gate Layer 3 | fixture path, labelled | yes | 1 |
| Lesson 6, planning handoff | declined, shown and not run | not offered | 0 |
| Lesson 7, close (Abandoned flow) | no critic, no bead gate, post-mortem declined | not offered | 0 |

A first pass runs one critic run. The fix check and the real re-gate add four more if the learner opts in, five in all. Lessons 6 and 7 add none. With the gate step declined too, the track runs no critic at all, and the learner still sees the verdict logic, because the verdict tool runs on the fixture in both paths.

A recorded critique is a fixture. Lesson 3 labels it as one in its output, and the track never presents it as a real critique. The round-2 critique of lesson 5 and the round-1 critique and gate record of lesson 6 are labelled the same way. A fixture is for learning the verdict and accept paths, not for the gate's judgement.

Under `rdr` the subagent runs are the RDR skills' own: the gate critic, and the three fix-check dispatches. Each runs behind its own yes, and none is a lesson's brief.
