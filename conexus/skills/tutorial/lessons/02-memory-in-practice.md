# Lesson 2: Memory in practice

## Do

You will write one short note to all three tiers, then find it again in each. The note is:

```text
Heron note: the heron colony on the third pylon has 12 nests.
```

Run the steps in order. Steps 1 to 3 each name the `created:` line to add.

1. T1. Call `mcp__plugin_conexus_nexus__scratch` with action `put`, tags `tutorial` and the note as content. It replies `Stored: <id>`. Add `created: scratch <id>`.
2. T2. Call `mcp__plugin_conexus_nexus__memory_put` with project `tutorial-scratch`, title `<session id>-heron-note` and the note as content. Add `created: memory tutorial-scratch/<session id>-heron-note`. The session id in the title keeps your note apart from anyone else's in a shared project.
3. T3. Pick a subject name for your sandbox collection; the default is `tutorial-scratch`. Run `nx collection list` and read the rows whose OWNER is that subject. A row whose NAME is not yet on a `sandbox_label:` line is not yours, so pick another subject: the Undo deletes the whole collection.
   - This write and the search in step 6 may reach Voyage, a paid outside service. Ask for the yes the skill's off-machine rule calls for in your storage mode. In local keyed mode, read the model as the MODEL of the OWNER row; if there are several rows, any Voyage row counts. With no row yet, run `nx config get local.embed_model`. Only a value that is set and does not start with `voyage` lets you skip the yes. `not set`, a blank, `-` or an unreadable value counts as Voyage. If you decline, skip the T3 write and step 6. That is an expected skip: the Check passes on the other three, `lesson_done:` is written, and the T3 steps are not offered again. In local keyed mode the skill asks the yes again at the next start, for the later lessons that need it.
   - Call `mcp__plugin_conexus_nexus__store_put` with collection your subject, title `<session id>-heron-note`, tags `tutorial` and the note as content.
   - The reply reads `Stored: <doc id> -> <label>`. The label is a name such as `c123`, not your subject, and it is what `nx collection list` and the delete commands take. Show it. Add `sandbox_label: <label>` unless it is already there, then `created: store <label>/<session id>-heron-note`, then `created: collection <label>` if your subject had no row before this write.
4. Fetch the T1 entry: `mcp__plugin_conexus_nexus__scratch` with action `get` and the id from its `created: scratch` line.
5. Search T2: `mcp__plugin_conexus_nexus__memory_search` with query `heron nests` and project `tutorial-scratch`.
6. Search T3: `mcp__plugin_conexus_nexus__search` with query `heron nests` and corpus your label.
7. Search T1, as a demonstration only: `mcp__plugin_conexus_nexus__scratch` with action `search` and query `heron nests`. It reads the whole session's T1 and prints no tags, so some hits may not be yours. Then call it with action `list` and a limit high enough for every entry; `list` prints tags. Show only the hits whose 8-character id is on a `list` row whose tag list includes `tutorial`.
8. Hear a miss from the past. On 2026-11-13, in a nexus course session, a T2 search for "blog posts forty" missed a note that said "40", and "blog sweep" missed it too. T2 search returned only notes that held every word typed, and "forty" and "sweep" were words the note lacked. "blog posts", or the note's title, found it at once. A repeat on conexus 8.2.3 on 2026-11-14 missed the same way. That is history, not a promise about search today.
9. Look the note up by title: `mcp__plugin_conexus_nexus__memory_get` with project `tutorial-scratch` and the full title.

## Check

Pass is all four of these, or the three that do not need T3 if you declined the paid yes:

- Step 4 returns the note text.
- Step 5 returns a row titled `<session id>-heron-note`.
- Step 6 returns a fragment holding the note's words.
- Step 9 returns the note.

Order, ranking and the number of results are not checked. An empty search says something about your words, not about your note: try fewer words, then step 9.

## Why

Each tier answers a different question. You read T1 back by the id its write gives you, and it ends with the session. You find T2 by project and title, or by words in a search. You find T3 by meaning, in a collection you named. A T2 search keeps only notes that hold every word you typed, so when one comes back empty, try fewer words, then the title.

## Undo

Apply the cleanup guards from the skill before each delete.

1. T1: `mcp__plugin_conexus_nexus__scratch` with action `delete` and the id from `created: scratch`, only when `list` shows it tagged `tutorial`.
2. T2: `nx memory delete --project tutorial-scratch --title <session id>-heron-note --yes`. Never the whole project.
3. T3, for each `sandbox_label:` label that `nx collection list` still shows: ask the learner a question of its own, and stop until the learner answers. It names the OWNER subject, the label, the CHUNKS count and the MODEL from `nx collection list`, and asks for a yes, because a deleted collection is gone for good. Asking to run the Undo is not that yes. Only after the yes, run `nx collection delete <label> --yes`. If the learner says no, remove only the note: `nx store delete --collection <label> --title <session id>-heron-note --yes`.

Remove each `created:` line whose delete worked; keep the `sandbox_label:` and `lesson_done:` lines. Confirm with `nx memory list --project tutorial-scratch`, which should no longer show the title, and `nx collection list`, which should show no row for a deleted label.

## Deeper

[Getting started, appendix](https://hellblazer.github.io/nexus/getting-started.html#appendix) explains what sits under the three tiers and how each is searched. This lesson adds one note you write, find and remove in all three, under names you can delete.
