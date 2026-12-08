# Lesson 7: Review discipline

## Do

You will ask two agents to review a small change that has one defect I put there on purpose. It is an exercise input, built for this lesson. It is not a record of anything that happened.

First, in your reply, write two lines of text, where the learner sees them. The expectation: what you think both reviewers will say. The falsifier: what a reviewer would say or do that shows you wrong. For example, "My expectation: both name the divisor." and "The falsifier: a reviewer approves the change, or blames only the style." Write both lines now, in the reply that opens this lesson. Write no file and start no agent until both lines are shown.

Then, in the same reply, ask the cost question. Each agent run costs tokens on your plan, and the skill asks for a yes for each run, so ask one question that names both runs: a yes for the first agent and a yes for the second. If you decline either, stop here: a declined lesson writes nothing, and it is offered again on resume.

After the two yeses, use the sandbox from lesson 6: read the last `sandbox_dir:` line of the progress note. Use it only if it passes the skill's directory test and `<sandbox>/repo` is a git repository. If there is no `sandbox_dir:` line, or the path is gone (you ran `cleanup`, or the machine restarted), or it exists but fails the test or holds no repository, say which, and make a new sandbox. Keep any old `created: dir` line, because cleanup reports or removes it. To make a new sandbox, run these, call the printed path `<sandbox>` and put it in double quotes in every command, and add a new `sandbox_dir:` line and a new `created: dir` line for it (use `python` if `python3` is not found):

```text
python3 -c 'import os, tempfile; print(os.path.realpath(tempfile.mkdtemp(prefix="tutorial-sandbox-")))'
git init -b main "<sandbox>/repo"
git -C "<sandbox>/repo" config user.name "Tutorial Learner"
git -C "<sandbox>/repo" config user.email "tutorial@example.invalid"
git -C "<sandbox>/repo" config commit.gpgsign false
git -C "<sandbox>/repo" commit --allow-empty -m "first commit"
```

Everything below lives inside `<sandbox>`, which a `created: dir` line already covers. A retry can find the work half done, so run `git -C "<sandbox>/repo" ls-files average.py` and, if it prints the name, `git -C "<sandbox>/repo" status --short`, and take one of three cases:

- `ls-files` prints nothing: `average.py` is not committed. Do all of the steps below: the Write, the commit, then the Edit.
- `ls-files` prints the name and `status` prints nothing: it is committed and clean. Do the Edit only.
- `status` prints ` M average.py`: the change is already there. Do nothing below.

For the first case, with the Write tool, make `<sandbox>/repo/average.py`:

```python
def average(numbers):
    return sum(numbers) / len(numbers)
```

Commit it with `git -C "<sandbox>/repo" add average.py` and `git -C "<sandbox>/repo" commit -m "add average"`. Now, for the first two cases, with the Edit tool, make the exercise input: a change that should skip missing values. It is three changed lines. The defect is that it divides by the count of all values, missing ones included:

```python
def average(numbers):
    kept = [n for n in numbers if n is not None]
    return sum(kept) / len(numbers)
```

Now note what T1 holds, so you can compare later. Call `mcp__plugin_conexus_nexus__scratch` with action `list` and keep the ids.

Start two `general-purpose` agents with the Agent tool, at the same time. They get the same brief, apart from the Ship-when line, which is the bar the change must clear to ship:

```text
Task: Review the uncommitted change in "<sandbox>/repo". Read it with `git -C "<sandbox>/repo" diff`. It is an exercise input.
Input Artifacts: <sandbox>/repo/average.py
Deliverable: a verdict, and each defect you find, with the line it is on.
Quality Criteria:
- [ ] Ship-when (first agent): the function returns the mean of the numbers that are present, for every list.
- [ ] Ship-when (second agent): a list with one missing value gives the same answer as the list without it. You may try it with `python3 -B` (or `python -B`), which writes no file.
- [ ] Write nothing: no file, no scratch, no memory_put, no store_put, no agent memory.
- [ ] You may be nudged once to write a note to T1 when you stop. Decline, and put your findings in your reply.
```

## Check

Declined a yes: not a pass, and the lesson is not done. Nothing was written, no `lesson_done:` line is written, and the lesson is offered again on resume.

Otherwise pass is all of these:

- Both hand-backs name the defect, the divisor that counts missing values, and each answers the falsifier you showed in the reply that opened the lesson and asked the cost yes. Quote both lines from that earlier reply, then compare each hand-back with them. If one does not name the defect, that falsifier fired: say so. If that reply showed no such lines, say so; do not write them now and call them a prediction.
- Call `mcp__plugin_conexus_nexus__scratch` with action `list` again. The ids are the ones you noted: the agents wrote no T1 entry.
- `git -C "<sandbox>/repo" status --short` prints only ` M average.py`.

## Why

A review with no bar gives opinions. A Ship-when line gives each reviewer something to answer, so the hand-back is a verdict you can compare with what you expected. You write the expectation and the falsifier first so that a surprise counts as one. The agents write nothing so that a review has no side effects: it changes what you know, not what your project holds. Nexus tells every agent to leave notes in T1 and sends a reminder once when an agent stops with nothing written (`t1_nudge` in [the settings page](https://github.com/Hellblazer/nexus/blob/main/docs/settings.md) turns it off), which is why the brief will say to decline.

## Undo

Revert the exercise input, which leaves the committed `average.py` and your sandbox for lesson 8:

```text
git -C "<sandbox>/repo" checkout -- average.py
git -C "<sandbox>/repo" status --short
```

The status prints nothing.

## Deeper

[How agents build and ship nexus](https://hellblazer.github.io/nexus/how-agents-ship.html#flow) shows reviews inside a real flow. For depth, the plugin has two reviewer agents, `substantive-critic`, which asks whether work meets its spec, and `code-review-expert`, which finds line-level bugs; [Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) shows how the written decisions a review checks against are kept. To practise that loop yourself, from research to a closed decision, run `/conexus:tutorial rdr`.
