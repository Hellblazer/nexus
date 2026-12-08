# Lesson 5: Fix check and re-gate

## Do

After a fix, the gate wants two things: a fix check on the diff, and a second round. The fix check is the costly one: three independent critic runs on the same diff. This lesson teaches it on a free path, and runs it for real only if you opt in. `<sandbox>` is the last `sandbox_dir:` line of the note, and `<rdr dir>` is the directory you read this lesson from; the fixtures are in its `fixtures` folder, and the plugin root `<root>` is three folders above it. Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), it is the final component of that path.

In your opening reply, show the Do and teach the Why, and ask the opt-in first, before any round-2 record exists. If lesson 4 reported a Critical as open (one other than the planted one), say before the second question that a real re-gate will likely block on it, because the fix did not touch it, and recommend declining. It is two questions. First: run the fix check for real, three critic runs? Second, asked only if the first is a yes, because a real round 2 needs the fix check before it: also run a real re-gate, one more critic run? Two nos is the free path. A yes to an opt-in does not spend anything yet: each run asks its own yes when its turn comes, before each of the three fix-check dispatches and before the re-gate run. A no at any of them stops the spending. No further dispatch runs, and the fix-check record is never written from fewer than three runs. The rest of the lesson takes the free path. Say plainly that the runs already made were spent. A no is not a skip: the lesson runs, its Check runs, and `lesson_done: 5` is written. Say which path ran in every reply that follows.

Both paths start the same way. Show the free layers on the fix you made:

```text
nx rdr preamble rdr-gate -- 001 | grep -E "Gate round|Fix check|Range:|fix-check-|critique as"
```

It prints the round, the Fix check section (the diff range, the fix commit, and the title `001-fix-check-<blob>` the verdict is stored under), and the line `Write this round's critique as` followed by `<sandbox>_rdr/001-gate-critique-<date>-r2`. The title is the part after the slash.

**The fix check, paid.** Only after a yes to the first opt-in.

1. Run `nx collection list` and keep it. Ask the yes for the first dispatch, run it, then ask for the second, run it, and ask for the third, run it. They are three independent runs of the fix-check brief of `/conexus:rdr-fix 001` step 5, on the range the preamble printed. Then the consensus, stored by the skill as `001-fix-check-<blob>`. As soon as it returns, write `created: memory <sandbox>_rdr/001-fix-check-<blob>`. Run `nx memory list --project "<sandbox>"` and write `created: memory <sandbox>/<title>` for every title it lists.
2. Show the record, so the three runs are visible: `nx memory get --project "<sandbox>_rdr" --title 001-fix-check-<blob>`. It opens with `dispatches: 3` and holds one `FIX CHECK:` line per run.
3. If a dispatch fails or returns no verdict line, or the consensus is FAIL, stop the paid path and fail the Check. A FAIL would call for one fix and one more check, which this lesson does not run. Report the counted defects. Before the free path starts, delete by exact title the ledgered `001-fix-check-<blob>` if it was written, and every `<sandbox>` title this paid part ledgered, each with `nx memory delete --project <project> --title <title> --yes`, and remove those `created:` lines. You may retry (the yes is asked again) or take the free path.

**The re-gate, paid.** Only after a passed fix check and a yes to the second opt-in. No fixture round-2 record is written. Ask the yes, then run `/conexus:rdr-gate 001`, a real round 2. Every question the gate asks the learner is shown to the learner as the skill asked it, and you wait for the learner's own answer: the yes to the opt-in is not an answer to them, and you never answer one in the skill's arguments. The question about proceeding with the unverified assumption may come again in round 2 when round 1 was free. A learner's no to it stops the gate at Layer 2 with nothing written: write no `created:` line, say the paid fix check stays spent, and go to the section "Round 2 on the fixture, free" below. Do not take lesson 3's fall-through: the round-1 critique already exists. The optional T3 copy of the critique is a step of the gate skill that the track skips, not a question: it writes no T3. When it returns, write `created: memory <sandbox>_rdr/001-gate-critique-<date>-r2`. List `<sandbox>` again and ledger every new title. Run `nx collection list` and report any difference from the one you kept. A real critic run may leave T1 notes, or T2 notes outside the two sandbox projects, that cleanup does not remove. On a passed real re-gate the gate skill also appends one Revision History line to `<sandbox>/docs/rdr/001-where-greet-reads-its-greeting-from.md` and leaves it uncommitted. Say so, and leave it: nothing later depends on it, since lessons 6 and 7 run on the copy 002 and cleanup removes the whole directory.

**Round 2 on the fixture, free.** Used for everything else: this path deliberately breaks the gate skill's rule to write the gate record "field for field", and says why: it changes one line.

1. Read `<rdr dir>/fixtures/critique-001-r2.md`. Say it is a fixture: no critic ran, and it stands for round 2 after the limit is fixed. If lesson 4 reported an open Critical, say that the fixture's PASSED does not clear that Critical. Write `created: memory <sandbox>_rdr/001-gate-critique-<date>-r2`, and store the file's text under that title in `<sandbox>_rdr` with `memory_put` (tags `rdr,gate,critique`, no ttl).
2. Run `nx rdr preamble rdr-verdict -- 001 001-gate-critique-<date>-r2`. It prints `Gate round 2`, `**Outcome: PASSED**`, and a gate record with a `prior:` chain and a `fix_check:` line. Store the record as `001-gate-latest` (a title already on the ledger), with one sentence for `summary`. The printed `fix_check:` line is a placeholder. If the fix check ran and passed, replace it with `fix_check: <sandbox>_rdr/001-fix-check-<blob>`. If not, delete the line: a kept placeholder would be refused for a different reason, a pointer that matches no fix check.
3. If the fix check did not run, show the refusal:

   ```text
   nx rdr preamble rdr-gate -- 001 | grep "Fix check missing"
   nx rdr set-status 001 accepted 2>&1; echo "exit $?"
   ```

   The first prints `Fix check missing`. The second prints `refused (gate-not-passed)`, says the record is a re-gate with no `fix_check:`, and ends `exit 1`. Nothing was changed. Say that the fix check was taught and not run. If it did run, do not run `set-status`: say that the record now names its fix check, so accept would not refuse it.

Both paths teach the rule. Print the accept rule, which is the line of the accept skill that reads the record: `sed -n '51p' "<root>/skills/rdr-accept-checklist/SKILL.md"`. Then say it plainly: the fix check is three independent critic runs on the same diff, and a defect counts only when two of the three raise it. A defect one run alone raises is an observation and never fails the check. The fix check does not count toward the round cap.

## Check

Nothing run: the `Fix check missing` line and the `refused (gate-not-passed)` line are on screen, and the output says the fix check was taught, not run.

Fix check run: the record printed in step 2 shows `dispatches: 3`, and the output says whether round 2 was the fixture or a real run.

Re-gate run: run `nx memory get --project "<sandbox>_rdr" --title 001-gate-latest`. Pass is a record whose `critique:` line ends `-r2` (and whose `round:` line, if it has one, reads 2), whose `fix_check:` line names `001-fix-check-<blob>`, and whose outcome the output states. PASSED is the expected result. BLOCKED means one fix round did not clear the gate: that is the case the track's design leaves open (assumption A5). Report it as such. This lesson runs no second fix round on 001, and lessons 6 and 7 still run on the fixture copy.

A dispatch that failed, or a FAIL consensus, fails the Check: write no `lesson_done:` line, and the retry offer applies. A declined yes does not fail it: write `lesson_done: 5` and `next: 6`.

## Why

A fix can break something the critic never named, so a second pair of eyes looks only at the diff. One critic can be wrong or have a bad run, so three look and two must agree: that is cheaper than a wrong block and safer than one opinion. The gate refuses a re-gated record that has no fix check, and the free path shows that refusal on purpose, since it cannot produce the check that would clear it. That is also why lessons 6 and 7 run on a labelled copy and not on this RDR.

## Undo

Nothing to run by hand. Cleanup deletes every ledgered title and then the directory. It does not remove anything else a real critic run wrote.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) describes how gate rounds are counted and the fix check that runs before a re-gate.
