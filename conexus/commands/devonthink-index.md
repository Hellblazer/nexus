---
allowed-tools: Bash
description: Index DEVONthink records into the T3 knowledge store through nx dt index, with catalog identity on the x-devonthink-item URI and a page-coverage check
---

# DEVONthink Index

!`nx command-context devonthink-index`

## Records to Index

$ARGUMENTS

**Targeted load**: parse the selector from `$ARGUMENTS` (a record UUID, a group path starting with `/`, or a smart-group name) and any `--collection` / `--allow-page-gap` / `--extractor` flags, then run, via the Bash tool, `nx command-context devonthink-index -- <selector> <flags>` with literal argv tokens. Never splice raw `$ARGUMENTS` into a shell-quoted line.

## Action

The sections above are the command's own gathered data when the `!` preamble ran; if a section is missing or empty, run `nx command-context devonthink-index` via the Bash tool rather than proceeding on nothing.

- Run the printed `nx dt index ...` line via the Bash tool, with `--collection knowledge__<subject>` naming an existing subject from the list above (a subject area, never a source app or a session). Omit `--collection` only to take the default `knowledge__dt-papers`.
- Read the summary line. `Indexed N record(s)` with no `failed` is done. `page-coverage failed` names the records and their missing pages: re-run those with `--extractor mineru`, or accept with `--allow-page-gap` when the pages are blank by design (cover, figures). `page coverage unverified` means the DEVONthink MCP was unreachable; report it as unverified, never as covered.
- Verify by content: `nx catalog show "<title>" --json` shows `source_uri: x-devonthink-item://<UUID>` and the DEVONthink url; a `search` in the target collection returns the document.
- Re-running the same selector is a no-op under the same tumbler; `--force` re-chunks in place.

## Viewing pages of an indexed PDF

To look at pages of a DEVONthink-indexed PDF (figures, equations, a table the extracted text garbled), run `nx dt path <tumbler|uuid>`, then open the printed file with your file reader and give it a page range. A `search` or `query` hit on such a PDF names the command with its tumbler. Read it where it is: never write, move or copy anything inside a DEVONthink database. The command refuses a record excluded from AI, or a sensitive document, only when Claude Code runs it; there the refusal is final. When it says it could not check, retry later. In both cases do not look for the file another way.
