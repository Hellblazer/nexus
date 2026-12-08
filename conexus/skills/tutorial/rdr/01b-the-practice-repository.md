# Lesson 1b: Check the names, then create RDR 001

## Do

This lesson runs in the practice repository: your session started there. Its first action is a guard, before anything is written. Where this lesson says `<rdr dir>`, it means the directory you read this lesson file from; the fixtures are in its `fixtures` folder. `<sandbox>` is the last `sandbox_dir:` line of the note. Look the note up by the skill's title rule; if that finds nothing, use the fallback in `TRACK.md`: it runs only when the working directory is a directory whose name starts with `rdr-tutorial-`, and it takes only a note in project `rdr-tutorial` whose last `sandbox_dir:` line equals that directory's real path (`pwd -P`). If none matches, it is a first start. Whenever this lesson writes the note, it sets the note's single `session:` line to this session's id, replacing the line lesson 1a wrote, and adds no second one. Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), it is the final component of that path.

1. Check the two names. Run `nx rdr preamble rdr-create` and read its `Repo:` line, which names the repository: `<sandbox>`. Then build, without writing, a research record for it: call `mcp__plugin_conexus_nexus__procedure_run` with name `research_add` and args `{"rdr": 1, "classification": "assumed", "method": "docs_only", "finding": "name check, nothing is written"}`, and read `project` in the reply, which names the T2 project: `<sandbox>_rdr`. Show both. The `Repo:` line must be `<sandbox>` and `project` must be `<sandbox>_rdr`. If either differs, stop with nothing written: the session did not start in the practice repository. Print the restart instruction of lesson 1a again, and write no `lesson_done:` line.
2. Check that both projects are empty:

   ```text
   nx memory list --project "<sandbox>_rdr"
   nx memory list --project "<sandbox>"
   ```

   Each must print `No entries found.` If one lists records, stop with nothing written, and write no `lesson_done:` line. Say: run `/conexus:tutorial rdr reset` from a session started outside the practice repository (it removes this directory, which is this session's own), then `/conexus:tutorial rdr`. The tutorial starts again at lesson 1a and makes a sandbox with a new name.
3. Run `/conexus:rdr-create` with the title `Where greet reads its greeting from`, type Feature, priority Medium and no related issues. Give the file the name `<sandbox>/docs/rdr/001-where-greet-reads-its-greeting-from.md`. The preamble may print another default file-name style; use this name, because the later lessons name this path. Write `created: memory <sandbox>_rdr/001` and `rdr: 001` before the skill's step that writes the T2 record `001`, not after it: a `created:` line goes in before the thing it names. The skill also copies `REGISTER.md` into `<sandbox>/docs/rdr` and writes the index row for 001 in `<sandbox>/docs/rdr/README.md`; that row carries no file link, which lesson 6 allows for. Let the skill do both: do not copy `REGISTER.md` or add the row yourself. The `created: dir` line already covers the file, and both are committed in step 5 with `docs/rdr`.
4. Replace the body of that file with the shipped draft. Read the file, then write it back with its first 12 lines unchanged (the frontmatter, up to and including the closing `---`), one blank line, and then the whole text of `<rdr dir>/fixtures/draft-001.md`, from its title line on. Add no frontmatter line and no second blank line: the later lessons quote line numbers that depend on the draft starting at line 14.
5. Commit the bootstrap files, the draft and the two programs, by path. Use the commit message exactly as given, with no trailer: no `Co-Authored-By` line and no other line added.

   ```text
   git -C "<sandbox>" add docs/rdr greet vendor/split_lines
   git -C "<sandbox>" commit -m "RDR 001: the practice repository and the draft"
   ```

## Check

Run:

```text
sed -n '12,14p' "<sandbox>/docs/rdr/001-where-greet-reads-its-greeting-from.md"
grep -n "cuts every greeting at" "<sandbox>/docs/rdr/001-where-greet-reads-its-greeting-from.md"
ls "<sandbox>/docs/rdr"
git -C "<sandbox>" status --short
nx memory list --project "<sandbox>_rdr"
nx memory get --project "<sandbox>_rdr" --title 001
```

Pass is all of these: `sed` prints `---`, an empty line, and `# RDR 001: Where greet reads its greeting from`; `grep` prints two lines, starting `68:` and `111:`; `ls` lists `001-where-greet-reads-its-greeting-from.md` among the other files, `REGISTER.md` too, which the skill copied; `git status` prints nothing; the list shows one row, `<sandbox>_rdr/001`, so the title is exactly `001`, and the record's `file_path:` line names that file. The two names and the two empty projects were shown on screen before the first write. Then write `lesson_done: 1b` and `next: 2`.

## Why

The skills take the repository's name from where the session started, and that name is a T2 project. The preamble and the record builder can disagree about it, and a write under the wrong name lands in a project that is not yours. So the lesson reads both names before it writes. The draft is a prepared one with a flaw planted in it; you meet the flaw at the gate, so do not hunt for it now. It is committed so that the gate can tie its record to the exact text it judged.

## Undo

Nothing to run by hand: `/conexus:tutorial rdr cleanup` removes the T2 titles from the note's `created:` lines, then the directory.

## Deeper

[Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) describes the create step and the T2 record that each RDR keeps beside its file.
