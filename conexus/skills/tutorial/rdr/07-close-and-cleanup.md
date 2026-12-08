# Lesson 7: Close as abandoned, then clean up

## Do

You close the fixture copy, RDR 002, as abandoned, and then remove everything the track made. The Abandoned close flow of `/conexus:rdr-close` dispatches no critic and has no bead gate. The Implemented flow would add a critic run, a bead gate and a post-mortem stored in T3; this lesson takes none of them, and runs no `bd` command. `<sandbox>` is the last `sandbox_dir:` line of the note. Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), it is the final component of that path.

1. Run steps 1 to 4 of the Abandoned flow of `/conexus:rdr-close 002`, and then stop. Step 1: reason Abandoned, with the free-text reason `tutorial: the fixture copy is closed`. Step 2: decline the post-mortem, so nothing is written to T3. Step 3: let the skill record the reason in the T2 record `002`. Step 4: it runs `nx rdr set-status 002 abandoned`, which prints `set 002-where-greet-reads-its-greeting-from.md status -> abandoned`.
2. Do not run steps 5 to 7 yet. Step 5 is the reindex, and it depends on whether the file's body changed. Find out with the check in the Implemented flow's Step 4 of the rdr-close skill, which the Abandoned flow's step 5 points to: run the block there that begins `RDR_DIR=docs/rdr`, as one shell call from `<sandbox>`, with `002` typed where it says `NNN`. Show its output. For this file it prints:

   ```text
   FILE: docs/rdr/002-where-greet-reads-its-greeting-from.md
   FRONTMATTER ONLY: skip the reindex
   ```

   `FRONTMATTER ONLY` passes: skip steps 5 to 7. Step 6 archives a post-mortem and there is none, and step 7 is a note that `set-status` already updated the index row. Nothing is reindexed. `BODY CHANGED` or `STOP` means stop the lesson here: report the line it printed, fail the Check, and never run `nx index rdr`, because that writes to T3, which the track never does.
3. Show the status, and compare T3 with the baseline of lesson 1a. Both come before cleanup, which removes the directory that holds the baseline:

   ```text
   grep -n "^status:" "<sandbox>/docs/rdr/002-where-greet-reads-its-greeting-from.md"
   nx collection list | diff "<sandbox>/.git/t3-baseline.txt" -
   nx collection list | awk 'NR>1 {print $1}' | sort | comm -13 <(awk 'NR>1 {print $1}' "<sandbox>/.git/t3-baseline.txt" | sort) -
   ```

   The first reads `status: abandoned`. Show the second's diff and name each collection whose line changed. Other work on the machine may index into T3 while the lesson runs, so chunk and stored counts moving on a collection that was already in the baseline do not fail the lesson: say so and name them. The third command prints the collections that are new since the baseline, and only a new collection can be something the track created. If it prints nothing, T3 passes, whatever the diff showed. If it prints a name, stop and fail the Check, and say which collection it is. This holds on the free and the paid path alike. After a paid path in lesson 3 or 5, a new collection may come from a real critic run: report it, and note that cleanup does not remove it.
4. Clean up. Cleanup needs no yes from the learner: its T2 deletes and the directory removal need none, because every one is guarded by the note's `created:` lines, and only a `collection` delete asks one, which this track never makes. Do not ask before it runs; the learner's go for this lesson covers it. Run the skill's `cleanup` on the progress note, by the title it was found under, the same walk `/conexus:tutorial rdr cleanup` runs: the T2 titles first, newest `created:` line first, each deleted by its exact title and only in `<sandbox>_rdr` or `<sandbox>`, and the directory last. The directory is this session's own, so after the last step it no longer exists. Say so: start a new session before you run anything that reads the current directory. If a command fails because the current directory is gone, run it as `cd "$HOME" && <command>`.

## Check

Run these, with the absolute path, once cleanup has ended:

```text
nx memory list --project "<sandbox>_rdr"
nx memory list --project "<sandbox>"
ls -d "<sandbox>"
nx collection list
nx memory get --project rdr-tutorial --title "<note title>" | grep -c "^created:"
```

`<note title>` is the title the progress note was found under (the skill's title rule, or the fallback of `TRACK.md`). Pass is all of these: the first two print `No entries found.`; the third says the path does not exist; `nx collection list` shows no collection that is new since the baseline of lesson 1a (counts moving on existing ones do not matter), as step 3 showed; the last prints `0`, so every `created:` line is gone; and the `status: abandoned` line was shown before cleanup. Then write `lesson_done: 7`. No lesson is left: say so, and offer `/conexus:tutorial rdr reset`, which removes the note.

## Why

Closing is where a decision leaves the active set, and the status flip is again the code's job. An abandoned RDR changes only its frontmatter, so no reindex runs: the text that was indexed is the text that is there. The diff check is how that is known and not assumed. Cleanup runs last and in the order that keeps the guards true: the records are deleted by exact title, and the directory is removed after them, because the session's own directory is the one being deleted.

## Undo

Nothing to undo after cleanup. If it stopped part-way, run `/conexus:tutorial rdr cleanup` again; it reports what it kept and why.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) describes the close step and the `abandoned` status, and says what closing an implemented RDR adds: a post-mortem, and re-indexing when the text changed.
