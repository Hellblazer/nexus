# Lesson 2: Research with a record

## Do

Research is a finding with a class and a method, written to T2 and to the RDR. Each of the two below is recorded with `/conexus:rdr-research add 001`. `<sandbox>` is the last `sandbox_dir:` line of the note. Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), it is the final component of that path.

1. Run the spike. With the Write tool make `<sandbox>/spike-input.txt` holding the lines `one`, `two` and `three`, then two empty lines. Run the vendored helper on it and show the output:

   ```text
   python3 "<sandbox>/vendor/split_lines" "<sandbox>/spike-input.txt"
   ```

   It prints `3 lines`, then `one`, `two` and `three`: the two trailing empty lines are gone.
2. Record the spike. In the skill's `add`, run its steps 1 and 2 only (build with `research_add`, read back, `memory_put`): this lesson writes the file lines itself, in step 4, so the skill does not append them. Give classification `verified`, method `spike`, and this finding, as one line:

   ```text
   vendor/split_lines drops trailing empty lines: a file whose last two lines are empty comes back with those lines gone. Source: ran vendor/split_lines on a three-line file with two trailing empty lines
   ```

3. Record the assumption. Classification `assumed`, method `docs_only`, finding:

   ```text
   Users keep a greeting file in a known place. Source: assumed from the project docs; no user has been asked
   ```

   For each record, the skill builds it with the `research_add` procedure, reads the title back, and writes it with `memory_put`. Add the two one at a time: the second after the first is stored, and never both `research_add` calls in one message. Each build proposes the next free title from what is stored, so a build made before the first is written proposes the same title. After each write add `created: memory <sandbox>_rdr/<title>` (the titles are `001-research-1` and `001-research-2`).
4. Add the two findings to the RDR file, in its Key Discoveries section. Use exactly the four lines below, in this order, after the last line of that section, with no blank line added. Change nothing else in the file, and do not commit it yet: the gate's findings quote line numbers that hold only for this text.

```text
- **✅ Verified** (spike) — `vendor/split_lines` drops trailing empty lines: a file whose last two lines are empty comes back with those lines gone.
  *Source: ran `vendor/split_lines` on a three-line file with two trailing empty lines*
- **❓ Assumed** (docs only) — Users keep a greeting file in a known place.
  *Source: assumed from the project docs; no user has been asked*
```

## Check

Run:

```text
nx rdr preamble rdr-research -- 001
nx memory get --project "<sandbox>_rdr" --title 001-research-1
nx memory get --project "<sandbox>_rdr" --title 001-research-2
grep -n "cuts every greeting at" "<sandbox>/docs/rdr/001-where-greet-reads-its-greeting-from.md"
```

Pass is all of these: the preamble lists `001-research-1` and `001-research-2`; the first record reads `classification: verified` and `verification_method: spike`; the second reads `classification: assumed` and `verification_method: docs_only`; `grep` prints two lines, starting `72:` and `115:`, which are the lines the four new entries moved down from 68 and 111. Then write `lesson_done: 2` and `next: 3`.

## Why

A decision rests on what you know and on what you only believe, and the record keeps the two apart. A spike is a thing you ran. A finding from documents alone is the weakest kind, and the gate flags an assumed finding that rests on documents alone as high risk. Note what the spike did not look at: nothing here read the program that the decision is about. That gap is what the gate finds next.

## Undo

Nothing to run by hand. Cleanup deletes the two T2 titles from the note's `created:` lines and then the directory.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) covers the three classes of evidence and the three verification methods.
