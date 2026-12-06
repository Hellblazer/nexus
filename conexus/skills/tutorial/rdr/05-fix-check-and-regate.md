# Lesson 5: Fix check and re-gate

## Do

After a fix, the gate wants two things: a fix check on the diff, and a second round. The fix check is the costly one: three independent critic runs on the same diff. This lesson teaches it on a free path, and runs it for real only if you opt in. `<sandbox>` is the last `sandbox_dir:` line of the note, and `<rdr dir>` is the directory you read this lesson from; the fixtures are in its `fixtures` folder, and the plugin root is three folders above it.

In your opening reply, show the Do and teach the Why, and ask the opt-in first, before any round-2 record exists. Name four runs, each with its own yes: the first, second and third fix-check runs, and one real gate critic run for round 2. A yes to all four runs the paid path. Any no, to one or to all, runs the free path, and nothing is dispatched: there is no partial run, because a fix check of fewer than three runs is not a fix check, and accept refuses it. A no is not a skip: the lesson runs, its Check runs, and `lesson_done: 5` is written. Say which path ran in every reply that follows.

Both paths start the same way. Show the free layers on the fix you made:

```text
nx rdr preamble rdr-gate -- 001 | grep -E "Gate round|Fix check|Range:|fix-check-"
```

It prints the round and the Fix check section: the diff range, the fix commit, and the title `001-fix-check-<blob>` the verdict would be stored under.

**Free path (a no).** This path deliberately breaks the gate skill's rule to write the gate record "field for field", and says why: it deletes one line.

1. Read `<rdr dir>/fixtures/critique-001-r2.md`. Say it is a fixture: no critic ran, and it stands for round 2 after the limit is fixed. Take the title `001-gate-critique-<date>-r2` from the line `Write the critique as` of the preamble above, write `created: memory <sandbox>_rdr/001-gate-critique-<date>-r2`, and store the file's text under that title in `<sandbox>_rdr` with `memory_put` (tags `rdr,gate,critique`, no ttl).
2. Run `nx rdr preamble rdr-verdict -- 001 001-gate-critique-<date>-r2`. It prints `Gate round 2`, `**Outcome: PASSED**`, and a gate record that has a `prior:` chain and a `fix_check:` line. Store the record as `001-gate-latest` (a title already on the ledger), with one sentence for `summary`, but delete the `fix_check:` line. That line is a placeholder for a fix check that has not run, and a kept placeholder would be refused for a different reason, a pointer that matches no fix check.
3. Show the refusal:

   ```text
   nx rdr preamble rdr-gate -- 001 | grep "Fix check"
   nx rdr set-status 001 accepted 2>&1; echo "exit $?"
   ```

   The first prints `Fix check missing`. The second prints `refused (gate-not-passed)`, says the record is a re-gate with no `fix_check:`, and ends `exit 1`. Nothing was changed. Say that the fix check was taught and not run.

**Paid path (four yeses).** No fixture round-2 record is written.

1. Run `nx collection list` and keep it. Run the fix check as step 5 of `/conexus:rdr-fix 001` describes it: three independent dispatches of the fix-check brief on the range the preamble printed, then the consensus, stored by the skill as `001-fix-check-<blob>`. As soon as it returns, write `created: memory <sandbox>_rdr/001-fix-check-<blob>`. Run `nx memory list --project "<sandbox>"` and write `created: memory <sandbox>/<title>` for every title it lists.
2. If a dispatch fails or returns no verdict line, stop the paid path: write no fix-check record from fewer than three runs, say which run failed, and fail the Check. If the consensus is FAIL, stop too: the skill would fix once and check once more, which this lesson does not run. Report the counted defects, and fail the Check. Either way you may retry (the four yeses are asked again) or take the free path.
3. Run `/conexus:rdr-gate 001`, a real round 2. Decline the optional T3 copy. When it returns, write `created: memory <sandbox>_rdr/001-gate-critique-<date>-r2`. List `<sandbox>` again and ledger every new title. Run `nx collection list` and report any difference. A real critic run may leave T1 notes, or T2 notes outside the two sandbox projects, that cleanup does not remove.

Both paths teach the rule. Print the accept rule, which is the line of the accept skill that reads the record: `sed -n '51p' "<root>/skills/rdr-accept-checklist/SKILL.md"`, where `<root>` is the plugin root. Then say it plainly: the fix check is three independent critic runs on the same diff, and a defect counts only when two of the three raise it. A defect one run alone raises is an observation and never fails the check. The fix check does not count toward the round cap.

## Check

Free path: the `Fix check missing` line and the `refused (gate-not-passed)` line are on screen, and the output says the fix check was taught, not run.

Paid path: run `nx memory get --project "<sandbox>_rdr" --title 001-gate-latest`. Pass is a record whose `critique:` line ends `-r2` (and whose `round:` line, if it has one, reads 2), whose `fix_check:` line names `001-fix-check-<blob>`, and whose outcome the output states. PASSED is the expected result. BLOCKED means one fix round did not clear the gate: that is the case the track's design leaves open (assumption A5). Report it as such. This lesson runs no second fix round on 001, and lessons 6 and 7 still run on the fixture copy.

Then write `lesson_done: 5` and `next: 6`.

## Why

A fix can break something the critic never named, so a second pair of eyes looks only at the diff. One critic can be wrong or have a bad run, so three look and two must agree: that is cheaper than a wrong block and safer than one opinion. The gate refuses a re-gated record that has no fix check, and the free path shows that refusal on purpose, since it cannot produce the check that would clear it. That is also why lessons 6 and 7 run on a labelled copy and not on this RDR.

## Undo

Nothing to run by hand. Cleanup deletes every ledgered title and then the directory. It does not remove anything else a real critic run wrote.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) explains rounds, the fix check and the consensus rule in the context of a real decision.
