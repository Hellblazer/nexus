# Lesson 1: Setup check and the three tiers

## Do

The tutorial skill's loop already ran before this lesson, in the order the skill states, and wrote the progress note. That note is this lesson's only write. If you are in managed cloud without a named seat, the note may be shared across your tenant: another learner's yes can count for you, and another learner's cleanup can delete titles you wrote.

Now look at your setup. Run these two commands:

```text
nx settings show
nx collection list
```

`nx settings show` prints each setting with its value and the source label it came from. `nx collection list` prints the T3 collections you have, with the model each one uses.

A code collection is a row with `code` in the CONTENT_TYPE column of `nx collection list`. If there is none, nothing is indexed for this repository yet. This lesson indexes nothing; the [getting-started indexing lesson](https://hellblazer.github.io/nexus/getting-started.html#l1) teaches it.

## Check

Run `nx doctor` and read its exit code.

- Exit 0 means healthy, or soft warnings only. A warning line never changes the code.
- Exit 1 means at least one hard failure, including a FAIL from a gating supplementary row.
- Exit 2 is fatal: nothing will start.

Pass is exit 0. On 1 or 2, read the failing rows and fix them before going on.

Then read the output of `nx settings show`. Pass is a line for `subagent_git` that ends with its source, for example `subagent_git = seatbelt  (source: default)`. The value and the source depend on your files; the source is, for example, `project`, `user` or `default`. A list with no code collection is an expected result here, not a failure.

## Why

Nexus keeps what you and your agents learn in three tiers, and each answers a different question. T1 is the scratch pad of one Claude session: quick notes your subagents can read too, gone when the session ends. T2 is project memory, notes found by their title, which stay until you delete them; the tutorial's progress note lives here. T3 is the knowledge store, collections of text and code that you search by meaning and that stay until you remove them. Pick the tier by how long the thing must live and how you will look for it.

## Undo

Nothing to undo. The progress note is removed only by `reset`.

## Deeper

[Getting started, lesson 7](https://hellblazer.github.io/nexus/getting-started.html#l7) covers keeping Nexus healthy, including how to read the `nx doctor` rows you are likely to meet, and [its appendix](https://hellblazer.github.io/nexus/getting-started.html#appendix) explains what sits underneath. This lesson adds practice on your own setup and a map of the three tiers.
