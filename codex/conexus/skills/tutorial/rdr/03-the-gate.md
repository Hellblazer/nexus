# Lesson 3: The gate, round 1

## Do

The gate has three layers. Layer 1 checks the structure and Layer 2 audits the research, and both are computed, so they cost nothing. Layer 3 is a critic's judgement, one real agent run on your plan, which costs money. You choose the path. In your opening reply, show the Do, teach the Why, and ask: a yes runs the paid path, one critic run; a no runs the free path, which reads a recorded critique. Say which path ran, in every reply that follows. `<sandbox>` is the last `sandbox_dir:` line of the note, and `<rdr dir>` is the directory you read this lesson from; the fixtures are in its `fixtures` folder. Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), it is the final component of that path.

1. Commit the draft with the research in it, by path. Use the commit message exactly as given, with no trailer: no `Co-Authored-By` line and no other line added. Without the commit, the gate record cannot name the text it judged:

   ```text
   git -C "<sandbox>" add docs/rdr/001-where-greet-reads-its-greeting-from.md
   git -C "<sandbox>" commit -m "RDR 001: research findings" -- docs/rdr/001-where-greet-reads-its-greeting-from.md
   ```

2. Read the free layers:

   ```text
   nx rdr preamble rdr-gate -- 001 | grep -E "First gate|Layer|HIGH RISK|plan-grammar"
   ```

   Show the lines. Expect a note that the plan-grammar check is skipped, the line `First gate. Write the critique as` with a title ending `001-gate-critique-<date>-r1`, the Layer 2 count (2 research records, one assumed), and the assumed finding marked HIGH RISK. Use the date in that title as `<date>` below.
3. Free path. Read `<rdr dir>/fixtures/critique-001-r1.md`. Say in the output that it is a fixture: no critic ran, and it is not a judgement of your draft. Write `created: memory <sandbox>_rdr/001-gate-critique-<date>-r1`, then store it with `memory_put`: project `<sandbox>_rdr`, that title, the file's text as content, tags `rdr,gate,critique`, no ttl.
   Paid path. Run `nx collection list` and keep it. Run `/conexus:rdr-gate 001`. Every question the gate asks the learner is shown to the learner as the skill asked it, and you wait for the learner's own answer before the run goes on: the yes that chose this path is not an answer to them, and you never answer one in the skill's arguments. When it asks whether to proceed with the unverified assumption, a yes from the learner lets the skill's own step mark the finding acknowledged, in a title already on the ledger: you never write `acknowledged: true` on your own, and the skill's own step writes it after that yes. A learner's no stops the gate at Layer 2 before anything is written: write no `created:` line, and take the free path from step 3, as round 1. The optional T3 copy of the critique is a step of the gate skill, not a question: the track skips it and writes no T3. If the learner asks for it, explain that the track writes no T3, and skip it. When it returns, before you report anything, write `created: memory <sandbox>_rdr/001-gate-critique-<date>-r1` and `created: memory <sandbox>_rdr/001-gate-latest`. Then run `nx memory list --project "<sandbox>"` and write `created: memory <sandbox>/<title>` for every title it lists, because the critic may file its own record under the repository's name. Run `nx collection list` again and report any difference.
   Say plainly: a real critic run may leave T1 notes, or T2 notes outside the two sandbox projects, that cleanup does not remove.
4. Compute the verdict. The critique title for the command is the one after the slash:

   ```text
   nx rdr preamble rdr-verdict -- 001 001-gate-critique-<date>-r1
   ```

   It prints `Gate round 1`, the counts, `**Outcome: BLOCKED**`, and a gate record. On the free path, write `created: memory <sandbox>_rdr/001-gate-latest`, then store that record with `memory_put`: project `<sandbox>_rdr`, title `001-gate-latest`, tags `rdr,gate`, no ttl, its fields as printed, with one sentence in place of `<one sentence>`. On the paid path the skill already wrote it; do not write it again.

## Check

Run:

```text
nx memory get --project "<sandbox>_rdr" --title 001-gate-latest
```

Pass is `outcome: "BLOCKED"`, `critical_count` of 1 or more, round 1 (a `round: 1` line, or a `critique:` line that ends `-r1`), and a `blob:` line that holds a hex string and not a placeholder, which shows the draft was committed. Say which path ran.

On the free path, also run `grep -n "Sites" "<rdr dir>/fixtures/critique-001-r1.md"` and show it next to the `grep -n "cuts every greeting at"` output of lesson 2: the critique's `Sites:` line names the Technical Design at line 72 and the Implementation Plan at line 115, the two lines that state the greeting limit as 40 and as 80. On the paid path the check is `critical_count` of 1 or more and nothing more: the critic may raise a different Critical, or miss this one.

If the paid check fails, you may retry on the free path. First delete, only titles that exist and by exact title from the `created:` lines, `001-gate-critique-<date>-r1` and `001-gate-latest` from `<sandbox>_rdr`, and every `<sandbox>` title the paid run ledgered, each with `nx memory delete --project <project> --title <title> --yes`, and remove those `created:` lines. Then run `nx rdr preamble rdr-gate -- 001 | grep -E "First gate|Re-gate"` and show that it reports no gate record, the line `First gate.`. Only then run the free path from step 3, as round 1.

## Why

The outcome is never a judgement call: a tool computes it from the critique and the round number, and round 1 blocks on any Critical. Layers 1 and 2 are code. Layer 3 is the one part that needs a mind, which is why it is the paid part and why the free path hands you a recorded critique to read, labelled as a fixture. The gate record also keeps the text it judged, so a later round can show exactly what changed. The plan of this toy has one step. The preamble skipped the plan-grammar check for it, because that check applies only to an RDR numbered above 205, whose plan should sit under Phase and Step headings. Even then it only warns: it does not block the gate.

## Undo

Nothing to run by hand beyond the retry above. Cleanup deletes the ledgered titles and then the directory. It does not remove anything else a real critic wrote.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) describes the gate's three layers, when a gate blocks, and the fix step that follows a finding.
