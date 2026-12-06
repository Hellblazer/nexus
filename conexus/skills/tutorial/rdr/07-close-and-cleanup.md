# Lesson 7: Close as abandoned, then clean up

## Do

You close the fixture copy, RDR 002, as abandoned, and then remove everything the track made. The Abandoned close flow of `/conexus:rdr-close` dispatches no critic and has no bead gate. The Implemented flow would add a critic run, a bead gate and a post-mortem stored in T3; this lesson takes none of them, and runs no `bd` command. `<sandbox>` is the last `sandbox_dir:` line of the note.

1. Run `/conexus:rdr-close 002`, with reason Abandoned. Give the free-text reason `tutorial: the fixture copy is closed`. Decline the post-mortem, so nothing is written to T3. Let the skill record the reason in the T2 record `002`, and run `nx rdr set-status 002 abandoned`. It prints `set 002-where-greet-reads-its-greeting-from.md status -> abandoned`.
2. Before the skill's step 5, the reindex, run its diff check. It is the check in the Implemented flow's Step 4 of the rdr-close skill, which the Abandoned flow's step 5 reuses. Run that skill's first fenced block as one shell call from `<sandbox>`: type `docs/rdr` where it sets `RDR_DIR`, and `002` where it says `NNN`. Show its output. For this file it prints:

   ```text
   FILE: docs/rdr/002-where-greet-reads-its-greeting-from.md
   FRONTMATTER ONLY: skip the reindex
   ```

   `FRONTMATTER ONLY` means step 5 is skipped, and nothing is reindexed. `BODY CHANGED` or `STOP` means stop here: report the line it printed, fail the Check, and never run `nx index rdr`, because that writes to T3, which the track never does.
3. Show the status before cleanup:

   ```text
   grep -n "^status:" "<sandbox>/docs/rdr/002-where-greet-reads-its-greeting-from.md"
   ```

   It reads `status: abandoned`.
4. Clean up. Run the skill's `cleanup` on the note, the same walk `/conexus:tutorial rdr cleanup` runs: the T2 titles first, newest `created:` line first, each deleted by its exact title and only in `<sandbox>_rdr` or `<sandbox>`, and the directory last. The directory is this session's own, so after the last step it no longer exists. Say so: start a new session before you run anything that reads the current directory. If a command fails because the current directory is gone, run it as `cd "$HOME" && <command>`.

## Check

Run these, with the absolute path, once cleanup has ended:

```text
nx memory list --project "<sandbox>_rdr"
nx memory list --project "<sandbox>"
ls -d "<sandbox>"
nx memory get --project rdr-tutorial --title "<note title>" | grep -c "^created:"
```

`<note title>` is the title the skill's title rule gave the progress note. Pass is all of these: the first two print `No entries found.`; the third says the path does not exist; the last prints `0`, so every `created:` line is gone; and the `status: abandoned` line was shown before cleanup. Then write `lesson_done: 7`. No lesson is left: say so, and offer `/conexus:tutorial rdr reset`, which removes the note.

## Why

Closing is where a decision leaves the active set, and the status flip is again the code's job. An abandoned RDR changes only its frontmatter, so no reindex runs: the text that was indexed is the text that is there. The diff check is how that is known and not assumed. Cleanup runs last and in the order that keeps the guards true: the records are deleted by exact title, and the directory is removed after them, because the session's own directory is the one being deleted.

## Undo

Nothing to undo after cleanup. If it stopped part-way, run `/conexus:tutorial rdr cleanup` again; it reports what it kept and why.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) describes the close flows, including the post-mortem and the bead gate that this lesson left out.
