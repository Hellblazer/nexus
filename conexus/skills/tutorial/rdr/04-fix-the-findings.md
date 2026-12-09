# Lesson 4: Fix before editing

## Do

You fix one Critical of lesson 3, the planted contradiction, with `/conexus:rdr-fix 001`, steps 1 to 4, and then commit. You stop before the rest of step 5, because step 5 dispatches the three-run fix check, and that is lesson 5's paid opt-in. This lesson dispatches no agent on either path. `<sandbox>` is the last `sandbox_dir:` line of the note. Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), it is the final component of that path.

1. Run `nx rdr preamble rdr-fix -- 001`. Show every Critical it prints, with its `Sites:` line. The steps below fix the planted contradiction. Identify it by content: it is the Critical that sets the 40 against the 80 (the Technical Design against the Implementation Plan), or whose `Sites:` line names those two sections or lines 72 and 115, written in any form (section names, a range, `file:line`, either line count). Fix that one with steps 2 to 6. If none of them is it, the critic missed the planted one: say so, and still fix the planted site with steps 2 to 6, labelled "not a critic finding", so that lesson 5's fixture claim that the limit is fixed stays true; the critic's Criticals stay open, and you report them. Report each other Critical to the learner with its `Sites:` line, in both cases. This track never fixes it, and cleanup removes it. This departs on purpose from the fix skill's rule that every Critical is fixed: a teaching track fixes one finding.
2. Read the sources with tools, and show the output:

   ```text
   grep -n "^LIMIT" "<sandbox>/greet"
   grep -n "cuts every greeting at" "<sandbox>/docs/rdr/001-where-greet-reads-its-greeting-from.md"
   ```

   It prints `6:LIMIT = 40`, then line 72 (the Technical Design, 40) and line 115 (the Implementation Plan, 80). The Implementation Plan's 80 disagrees with the program's 40 and with the Technical Design's 40.
3. Write the research entry before the edit. Use the skill's `add` steps 1 and 2 only (build with `research_add`, read back, `memory_put`), and do not append it to the RDR file. Classification `verified`, method `source_search`, one line:

   ```text
   The program's limit is 40 (greet line 6: LIMIT = 40); the Technical Design (RDR line 72) says "cuts every greeting at 40 characters" and the Implementation Plan (RDR line 115) says "cuts every greeting at 80 characters", so the plan's 80 is the wrong one. Source: grep -n output of this lesson
   ```

   Add `created: memory <sandbox>_rdr/001-research-3` after the write.
4. Edit only the sites that are wrong. With the Edit tool, in the Implementation Plan (line 115) change `cuts every greeting at 80 characters` to `cuts every greeting at 40 characters`. Line 72 already agrees with the program, so it needs no edit.
5. Show the diff before you commit, then commit by path. Use the commit message exactly as given, with no trailer: no `Co-Authored-By` line and no other line added.

   ```text
   git -C "<sandbox>" diff --stat
   git -C "<sandbox>" add docs/rdr/001-where-greet-reads-its-greeting-from.md
   git -C "<sandbox>" commit -m "RDR 001: make the Implementation Plan limit agree with the program (40)" -- docs/rdr/001-where-greet-reads-its-greeting-from.md
   ```

6. Fill the entry's `commits:` field now that the commit exists. Read the new short hash with `git -C "<sandbox>" log -1 --format=%h`, read the record `001-research-3`, and write it back under the same title and same tags (`rdr,research`) with one added line, `commits: <hash>`.

Then stop, and say that the gate preamble and the fix check of step 5 are lesson 5's.

## Check

Run:

```text
git -C "<sandbox>" log --oneline -2
git -C "<sandbox>" show -U0 --format= HEAD
nx memory get --project "<sandbox>_rdr" --title 001-research-3
```

Pass on the free path is all of these: the `diff --stat` you showed names one file and says `1 insertion(+), 1 deletion(-)`; the `show -U0` hunk header is `@@ -115 +115 @@`, the one site that was wrong, and the changed line says 40; the log's top line is the new commit; the record `001-research-3` exists and its `commits:` line names that commit's hash. In this transcript the record was written before the edit, which is what "the entry precedes the commit" means.

Pass on the paid path is the same: the `show -U0` hunk headers fall on the planted site, line 115, and on nothing outside the `Sites:` lines of any Critical you fixed, and the entry quoted its sources before the edit.

A diff that touches any other line fails the lesson: undo it with the Undo below and redo step 4. Then write `lesson_done: 4` and `next: 5`.

## Why

A fix that is written from memory repeats the mistake that caused the finding. So the evidence goes into the record first, quoted from the source by a tool, and the edit follows from it. The fix changes the named fact and nothing else, so a reader of the diff can check it against the finding in one look, and the fix check of lesson 5 has a small range to judge.

## Undo

Before the commit: `git -C "<sandbox>" checkout -- docs/rdr/001-where-greet-reads-its-greeting-from.md`. After it, leave it: cleanup removes the whole directory.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) describes the fix step: the research entry recorded before the edit, and one fix check for each fix round.
