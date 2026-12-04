# Lesson 1: Setup check and the three tiers

## Do

The tutorial skill's loop already ran before this lesson: the check that you are in Claude Code, `nx doctor`, the storage mode, the progress note lookup, and the off-machine yes where one applies. The loop is the one statement of that order, and this lesson does not repeat it. The progress note it wrote is this lesson's only write.

Two things to know about that note:

- In managed cloud with no named seat, the note's title is plain `progress`, and it may be shared across your tenant. Under the shared note, another learner's `yes:` line satisfies the yes step for you, and another learner's `cleanup` can delete titles you wrote. The tutorial discloses this limit and does not fix it.
- In local keyed mode, a declined yes leaves no `yes:` line, but `mode:` and `session:` are still written. The tutorial skips the Voyage-family steps and asks again at the next start.

Now look at your setup. Run these two commands:

```text
nx settings show
nx collection list
```

`nx settings show` prints each setting with its value and the file it came from. `nx collection list` prints the T3 collections you have, with the model each one uses.

If the list holds no code collection, nothing is indexed for this repository yet. This lesson indexes nothing. The getting-started lessons teach indexing, and the link is under Deeper.

## Check

Run `nx doctor` and read its exit code.

- Exit 0 means healthy, or soft warnings only. A warning line never changes the code.
- Exit 1 means at least one hard failure, including a FAIL from a gating supplementary row.
- Exit 2 is fatal: nothing will start.

Pass is exit 0. On 1 or 2, read the failing rows and fix them before going on.

Then read the output of `nx settings show`. Pass is a line for `subagent_git` that ends with its source, for example `subagent_git = seatbelt  (source: default)`. The value and the source depend on your files; the source is `project`, `user` or `default`. A list with no code collection is an expected result here, not a failure.

## Why

Nexus keeps what you and your agents learn in three tiers, and each answers a different question. T1 is the scratch pad of one Claude session: quick notes your subagents can read too, gone when the session ends. T2 is project memory, notes found by their title, which stay until you delete them; the tutorial's progress note lives here. T3 is the knowledge store, collections of text and code that you search by meaning and that stay until you remove them. Pick the tier by how long the thing must live and how you will look for it. Later lessons use all three and do not explain them again.

## Undo

Nothing to undo. The progress note is removed only by `reset`.

## Deeper

[Getting started, lesson 7](https://hellblazer.github.io/nexus/getting-started.html#l7) covers keeping Nexus healthy, including how to read each `nx doctor` row, and [its appendix](https://hellblazer.github.io/nexus/getting-started.html#appendix) explains what sits underneath. This lesson adds practice on your own setup and a map of the three tiers.
