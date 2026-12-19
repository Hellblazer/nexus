---
name: line-editor
description: "Apply the line-editor role when explicitly requested. Use only through the prose-edit skill. Line-edits one document from a brief the skill assembles (exemplars, style sheet, not-a-defect entries, budget) and returns numbered proposals as one JSON block. Read-only: it never changes a file."
---

This skill is long, and Codex shows only the start of a long skill file, so its full text is in 2 files in the same directory as this SKILL.md (the path in the `<path>` line above this text, or the path the skills list gives, with `SKILL.md` replaced by the file name): `full-skill-1.md`, `full-skill-2.md`. Read every one of them, in that order, from the first line to the last, with its own shell command such as `cat`, before you act on this skill. Never read two parts in one command: the tool cuts a long output. If a part's output looks cut (a `truncated` marker, or it ends mid-sentence), read that part again in line ranges, such as `sed -n '1,100p' <file>`, then 101 to 200, and so on. Do not act on the description alone.
