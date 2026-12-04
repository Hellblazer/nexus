# Lesson 7: Review discipline

## Do

You will ask two agents to review a small change that has one defect I put there on purpose. It is an exercise input, built for this lesson. It is not a record of anything that happened.

Use the sandbox from lesson 6: read `sandbox_dir:` from the progress note. Use it only if it passes the skill's directory test and `<sandbox>/repo` is a git repository. If the line is missing, or the path is gone (you ran `cleanup`, or the machine restarted), make a new one. Run these, call the printed path `<sandbox>`, rewrite `sandbox_dir:`, and replace the `created: dir` line with the new path, or add one if `cleanup` removed it:

```text
python3 -c 'import os, tempfile; print(os.path.realpath(tempfile.mkdtemp(prefix="tutorial-sandbox-")))'
git init -b main <sandbox>/repo
git -C <sandbox>/repo config user.name "Tutorial Learner"
git -C <sandbox>/repo config user.email "tutorial@example.invalid"
git -C <sandbox>/repo commit --allow-empty -m "first commit"
```

Everything below lives inside `<sandbox>`, which the `created: dir` line already covers. With the Write tool, make `<sandbox>/repo/average.py`:

```python
def average(numbers):
    return sum(numbers) / len(numbers)
```

Commit it with `git -C <sandbox>/repo add average.py` and `git -C <sandbox>/repo commit -m "add average"`. Now, with the Edit tool, make the exercise input: a change that should skip missing values. It is three changed lines. The defect is that it divides by the count of all values, missing ones included:

```python
def average(numbers):
    kept = [n for n in numbers if n is not None]
    return sum(kept) / len(numbers)
```

Before any agent starts, write two lines in your reply. The expectation: what you think both reviewers will say. The falsifier: what a reviewer would say or do that shows you wrong. For example, "Both name the divisor" and "a reviewer approves the change, or blames only the style". Then note what T1 holds now, so you can compare later. Call `mcp__plugin_conexus_nexus__scratch` with action `list` and keep the ids.

Each agent costs tokens, so the skill asks you for a yes before it starts. After the yes, start two `general-purpose` agents with the Agent tool, at the same time. They get the same brief, apart from the Ship-when line, which is the bar the change must clear to ship:

```text
Task: Review the uncommitted change in <sandbox>/repo. Read it with `git -C <sandbox>/repo diff`. It is an exercise input.
Bead: none
Input Artifacts: <sandbox>/repo/average.py
Deliverable: a verdict, and each defect you find, with the line it is on.
Quality Criteria:
- [ ] Ship-when (first agent): the function returns the mean of the numbers that are present, for every list.
- [ ] Ship-when (second agent): a list with one missing value gives the same answer as the list without it. You may try it with `python3 -B`, which writes no file.
- [ ] Write nothing: no file, no scratch, no memory_put, no store_put, no bd, no agent memory.
- [ ] You may be nudged once to write a note to T1 when you stop. Decline, and put your findings in your reply.
```

## Check

Pass is all of these:

- Both hand-backs name the defect, the divisor that counts missing values, and each answers your falsifier. If one does not name it, your falsifier fired: say so.
- Call `mcp__plugin_conexus_nexus__scratch` with action `list` again. The ids are the ones you noted: the agents wrote no T1 entry.
- `git -C <sandbox>/repo status --short` prints only ` M average.py`.

## Why

A review with no bar gives opinions. A Ship-when line gives each reviewer something to answer, so the hand-back is a verdict you can compare with what you expected. You write the expectation and the falsifier first so that a surprise counts as one. The agents write nothing so that a review has no side effects: it changes what you know, not what your project holds. Nexus tells every agent to leave notes in T1 and sends a reminder once when an agent stops with nothing written (`t1_nudge` in [the settings page](https://github.com/Hellblazer/nexus/blob/main/docs/settings.md) turns it off), which is why the brief says to decline.

## Undo

Revert the exercise input, which leaves the committed `average.py` and your sandbox for lesson 8:

```text
git -C <sandbox>/repo checkout -- average.py
git -C <sandbox>/repo status --short
```

The status prints nothing.

## Deeper

[How agents build and ship nexus](https://hellblazer.github.io/nexus/how-agents-ship.html#flow) shows reviews inside a real flow. For depth, the plugin has two reviewer agents, `substantive-critic`, which asks whether work meets its spec, and `code-review-expert`, which finds line-level bugs; [Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) shows how the written decisions a review checks against are kept.
