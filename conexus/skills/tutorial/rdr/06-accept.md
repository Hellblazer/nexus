# Lesson 6: Accept, on the fixture copy

## Do

Lessons 6 and 7 do not run on your RDR 001. They run on a copy the tutorial ships, RDR 002, because accept refuses a re-gated record that has no fix check, and the free path cannot produce one. Every record this lesson writes for 002 is a fixture: no critic ran, and none is a judgement of your draft. The copy's gate record is a round-1 PASSED record with no `prior:` chain, so accept needs no fix check for it. This lesson and lesson 7 run no `bd` command. `<sandbox>` is the last `sandbox_dir:` line of the note, `<rdr dir>` is the directory you read this lesson from, and `<root>` is the plugin root, three folders above it. Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), it is the final component of that path.

1. With the Read and Write tools, copy `<rdr dir>/fixtures/fixture-002.md` to `<sandbox>/docs/rdr/002-where-greet-reads-its-greeting-from.md`, then commit it by path. Use the commit message exactly as given, with no trailer: no `Co-Authored-By` line and no other line added.

   ```text
   git -C "<sandbox>" add docs/rdr/002-where-greet-reads-its-greeting-from.md
   git -C "<sandbox>" commit -m "RDR 002: the fixture copy" -- docs/rdr/002-where-greet-reads-its-greeting-from.md
   ```

2. Write its T2 record and its index row. Write `created: memory <sandbox>_rdr/002` and `rdr: 002`, then call `memory_put` with project `<sandbox>_rdr`, title `002`, tags `rdr,Feature`, no ttl, and today's date in `created:`:

   ```text
   id: 002
   prefix: RDR
   title: Where greet reads its greeting from (fixture)
   status: draft
   type: Feature
   priority: Medium
   created: <today>
   gated:
   closed:
   close_reason:
   superseded_by:
   supersedes:
   epic_bead:
   archived: false
   file_path: docs/rdr/002-where-greet-reads-its-greeting-from.md
   ```

   With the Edit tool, add this row to `<sandbox>/docs/rdr/README.md` under the row for 001. `nx rdr set-status` finds the row by the file name on the row, and 001's row does not carry one, so write the file name as a link in the ID cell:

   ```text
   | [002](002-where-greet-reads-its-greeting-from.md) | Where greet reads its greeting from (fixture) | Draft | Feature | Medium |
   ```
3. Run `nx rdr preamble rdr-gate -- 002 | grep "Write the critique as"` and take the title it prints, `002-gate-critique-<date>-r1`. Read `<rdr dir>/fixtures/critique-002-r1.md`, and say it is a fixture. Write `created: memory <sandbox>_rdr/002-gate-critique-<date>-r1`, store the file's text under that title, then run `nx rdr preamble rdr-verdict -- 002 002-gate-critique-<date>-r1`. It prints `Gate round 1`, `**Outcome: PASSED**` and a record with `fix_check: none (first gate)` and no `prior:` line. Write `created: memory <sandbox>_rdr/002-gate-latest` and store the record as printed (one sentence for `summary`), tags `rdr,gate`.
4. Run `nx rdr preamble rdr-accept -- 002 | grep "Step count"`. It prints `**Step count detected:** 1`: below accept's threshold of two, so accept asks the planning question as an opt-out.
5. Check the row before the flip: run `grep -n "(002-where-greet-reads-its-greeting-from.md)" "<sandbox>/docs/rdr/README.md"` and show the line. It must hold the file link in the ID cell and `Draft` in the Status cell, the one under the header's Status column; if it does not, fix the row with the Edit tool first. Then run `/conexus:rdr-accept 002`. Its checks pass on that record, and it flips the status with `nx rdr set-status 002 accepted`, which writes the file before it looks for the row. Its output holds `updated README index row -> Accepted`; if it says `README index row not found` instead, the file is already flipped and a second flip changes nothing, so do not run it again: with the Edit tool write `Accepted` in the row's Status cell by hand, the cell under the header's Status column. Leave the flip staged; do not commit it. At the planning question, answer no, and do not offer the yes: a yes would run a planner agent, a plan audit and a bead enrichment, and this track runs none.
6. Print the chain a yes would have run, marked as not run, and where planning happens in a real repository:

   ```text
   sed -n '62,78p' "<root>/skills/rdr-accept-checklist/SKILL.md"
   ```

   Say: this was not run. In a real repository, `/conexus:rdr-accept <id>` asks the same question and runs that chain; the `strategic-planning` skill is the stand-alone planning route.

## Check

Run:

```text
grep -n "^status:" "<sandbox>/docs/rdr/002-where-greet-reads-its-greeting-from.md"
grep -n "002" "<sandbox>/docs/rdr/README.md"
nx memory get --project "<sandbox>_rdr" --title 002
nx memory get --project "<sandbox>_rdr" --title 002-gate-latest
nx memory list --project "<sandbox>_rdr" | grep -c "002-fix-check"
```

Pass is all of these: the file reads `status: accepted`; the README row reads `Accepted`; the record `002` reads `status: accepted`; the gate record is PASSED, round 1, with `fix_check: none (first gate)` and no `prior:` line; the last command prints `0`, because no fix-check record exists for the copy. Say it ran on the fixture copy, that the printed chain was not run, and that no `bd` command ran. Then write `lesson_done: 6` and `next: 7`.

## Why

Accept is the step where a PASSED gate becomes a decision, and the code that flips the status is the same one a real repository uses, so it is the real thing here. What it checks first is the gate record: PASSED, and a fix check on any re-gated record. The planning handoff comes after, and in a real repository it turns the accepted design into tracked work. The track skips it so the practice repository needs no tracker.

## Undo

Nothing to run by hand. Cleanup deletes the ledgered titles and then the directory.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) describes what accept verifies and flips, and the optional planning chain of agents and tools that follows it.
