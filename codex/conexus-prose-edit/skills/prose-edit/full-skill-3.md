Part 3 of 3 of prose-edit
This part ends with the line `End of skill prose-edit`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

    Before the real apply (path run, suggestions sent): follow section "Step 12 before the real apply" of `markup-route.md`.

    On exit 1 with `--accept`, `--hold`, `--reject`, `--reason` or `--reasons-file` in stderr (a number that is not an edit, an edit named twice, an answer that is not numbers, or a reasons file that is not valid), show stderr and ask again; WORK is still there. On exit 2 (a usage error: nothing ran), keep WORK, show stderr, fix the command and run it again. On exit 1 with `expired` in stderr, the work directory was swept after two hours idle and the review in it is gone: there is nothing to delete. Path run: follow section "Step 12 expired" of `markup-route.md`. Then start again at step 1. On exit 3, or exit 1 with `run apply again` in stderr (T2 unavailable or refusing, the file changed while the edits were applied, mixed line endings, a permission or disk problem), apply did not change the file (a change the author saved meanwhile is the author's own) and WORK is still there: keep WORK, show stderr, tell the author the cause, and ask the author to say when to retry; on retry run the dry run again, show it, and run the real apply after the author confirms. On any other failure, delete WORK, show stderr, run the paragraph below that returns the app to the file when suggestions were sent, and stop. A successful apply has already deleted WORK (unless it reports `log_error`, below); do not delete it again. Show the author:

    | Part | Show |
    | --- | --- |
    | `applied` | Each as `<n>. <old> -> <new>`. A stdin run applies nothing. |
    | `skipped` | Each as `<n> skipped: <cause> (<detail>)`. The edit stays in the file as it was. |
    | `rejected` | The numbers the author rejected. A path run stored them as rejections for the document, each with its reason when it had one. A stdin run stores none: say they were declined. |
    | `held` | The numbers left undecided: not applied, nothing stored. |
    | `unplaced` | The numbers the review could not show. They were not stored. |
    | `log_error` | When present: the file was written but the session log was not, and WORK is still there. Tell the author the edits are in the file and the session is not yet in the accept-rate record, then run `REVIEW log-retry --work '<work>'` (now, and again when the author says T2 is back). It prints `log` and deletes WORK. If it fails, show stderr, keep WORK and stop; a WORK idle for more than two hours may be swept when the next one is made. Never run apply again for it. |
    | `staged_beside_document` | When present: the new text was staged beside the document, not in the git directory. Say so; nothing else to do. |
    | `text` | A stdin run only: the text with the accepted edits applied, in a code block. |

    A path run returns the app to the file at three points: follow section "Step 12 return the app to the file" of `markup-route.md`.

13. Offer to keep what the author taught you. Each offer is a `request_user_input_async` call that shows the text that will be stored in the question, so choosing an option is the yes. Do any of these only after the author has read the text that will be stored and has said yes by choosing to keep it.
    - A correction in the answer or in conversation (for example "lead with the point here"): write it as a diagnostic that states its exception, then ask one question, header `Keep`: "Keep this correction for later runs?" with the text in the question and the options "This repository (Recommended)", "All my repositories" (user level), "This document only" (a stdin run has no document level, so leave it out) and "Do not keep". End your turn with it. Make a fresh work directory as step 3 of the Steps list does, with the command of its stdin row: it prints the `ENTRY=` path. Write `{"scalars": {}, "lists": {"diagnostics": ["<text>"]}}` with the Write tool to its `ENTRY=` path, run `MEMORY add-entry --level <level> [--path <path>] --from-stdin < '<entry>'`, then `BRIEF rmtmp '<work>'` for its `WORK=` path.
    - A correction that targets a rule of the site-page style sheet, section 3 (for example "no motivate-a-new-thing rule on this essay"; the no-semicolons rule needs no entry, because the brief drops it for an exploration essay by genre): find the rule in the brief's section 3 and copy its first words, then ask two questions in one call, with the rule's opening words and the reason in the question text: which treatment the author wants for it (header `Treatment`: "Ignore the rule", "Query only" or "Editor's note only") and which level it belongs to (header `Level`: "This repository (Recommended)" or "This document only"). The two answers are the confirmation. End your turn with it. Make a fresh work directory as step 3 of the Steps list does, with the command of its stdin row. Write `{"scalars": {}, "lists": {"<key>": ["\"<opening words>...\" (<why>)"]}}` with the Write tool to its `ENTRY=` path, where `<key>` is `site_page_section3_ignored`, `site_page_section3_query_only` or `site_page_section3_note_only`. The entry has the form `"<opening words>..." (<why>)`: the rule's opening words in double quotes, three dots inside the closing quote, then the reason in parentheses. Run `MEMORY add-entry --level <repo|doc> [--path <path>] --from-stdin < '<entry>'`, then `BRIEF rmtmp '<work>'`. A stdin run has no document level. The next build applies the narrower layer's treatment to that rule.
    - The voice card the editor returned (`voice_card` in the filtered proposal, step 10), a path run only (a stdin run has no document, so it stores no card): follow section "Step 13 voice card" of `markup-route.md`.
    - An edit the author says is never a defect:
      1. Run `MEMORY promote <path> <n> --level <user|repo> --dry-run`, where `n` is the number in `MEMORY rejections <path>`.
      2. Show the entry, quoted exactly as `<old> -> <new>`, taking `old` and `new` from the `entry` of the dry-run output, word for word. Do not paraphrase it, shorten it or describe it in your own words: the author confirms the text that will be stored, so the author must see that text. Then say what it does once stored: the editor is told never to propose that change, and the filter drops any edit that makes it, in every document at that level.
      3. Ask the author to confirm with one `request_user_input_async` question that carries the entry as `<old> -> <new>` and what it does once stored, with the options "Store it (Recommended)" and "Do not store", and end your turn.
      4. When the author confirms, run the same command without `--dry-run`. The script refuses a real promote that no matching dry run came before (the same rejection and level, within two hours): exit 1 with `dry run` in stderr, nothing stored. Run the dry run, show it, and ask again; never skip it.

## Rules

| Rule |
| --- |
| Never change the document except through `REVIEW apply`. |
| Never write to T2 except through MEMORY and REVIEW. |
| A path run also follows section "Rules" of `markup-route.md`. |
| Never pass the author's text in a shell string. |
| On any failure, show stderr and stop. |

## Asking the author

Every question to the author goes through the `request_user_input_async` tool, so the author picks from a short list instead of writing prose. The steps say what to ask. A question ends the turn's work until the author answers: call the tool, then stop, and never answer for the author. The tool's limits:

| Limit | Rule |
| --- | --- |
| Questions per call | 1 to 4. |
| Options per question | 2 to 4. The tool adds an "Other" choice with free text to every question, so never list one yourself. |
| Option label | At most five words. The description beside it says what choosing it does. |
| Header | A short chip of at most 12 characters. |
| Recommended option | List it first and end its label with `(Recommended)`. |
| Several answers | `multiSelect: true`, for a question where the author may pick more than one. `preview` goes only on a single-select question. |

When the question tool is not available (a headless `codex exec` session) or the call fails, ask the same question in plain text: the question, then its options as a numbered list with each description, the recommended one first. End your turn and read the author's reply as the choice. Never pick for the author because the tool is missing.

What the author must read to choose (a stored passage, an entry, an edit) goes in the question text or an option's description, not only in your reply. The author's pick is the decision; text typed into "Other" is the author's own words.

## Setup run

Setup is a short wizard. It asks only about what is missing, asks every question with `request_user_input_async` (see above), and changes nothing without the author's pick. Never show the raw JSON of `BRIEF setup` unless the author picks "Show me the JSON".

1. Run `BRIEF setup`. It prints JSON. On any failure, show stderr and stop.
2. `nexus.found` false: say in one plain sentence that prose-edit keeps its memory in Nexus, that Nexus is not installed on this machine, and that `$conexus:setup` installs it, then stop. `t2.reachable` false: say in one sentence what `t2.detail` reports, that Nexus must answer before any run, and that `$conexus:setup` fixes it, then stop.
3. Use Codex permissions for temporary files. Skip the Claude permissions step.
3b. The MarkupEditor check (a path run needs the app): follow section "Setup step 3b" of `markup-route.md`, which this setup run reads now with the Read tool.
4. Genres. A genre is the kind of writing a document is; it sets what the editor looks for and whether it may add words. The built-in map covers `docs/rdr/*.md` (rdr), `docs/exploration/*.md` (exploration-essay), top-level `docs/*.md` (reference-doc), `web/*.html` (how-to) and `CHANGELOG.md` (changelog). When `genre_candidates` is empty, go to step 5. When it holds one candidate, skip the `Genres` question and ask that candidate's question below at once. Otherwise ask ONE question first, before any per-folder question, header `Genres`: the question text opens with the sentence "A genre is the kind of writing a document is; it sets what the editor looks for and whether it may add words.", then lists every candidate as `<key> (<files> files) -> <suggested>` (`1 file` for one), one per line, each suggested genre followed by its line from `genre_descriptions`, and the options are "Use my suggestions (Recommended)" (every candidate gets its suggested genre), "Go one by one" (a question for each candidate, below) and "Ask me when I edit" (nothing is mapped; a run on a file asks for its genre then). The author's pick is the confirmation.

   - "Use my suggestions": map every candidate to its `suggested` genre in a single `add-entry` (the entry below, with the key exactly as `genre_candidates` printed it: `notes/=how-to`, `README.md=reference-doc`).
   - "Go one by one": ask one question per candidate, up to four per `request_user_input_async` call and two calls at most (the report holds eight). Each question: text "What kind of writing is `<key>`?" with the file count and `sample` in it, header the last folder name of the key or the file name, cut to 12 characters (`docs/runbooks/` is `runbooks`, `README.md` is `README.md`), and four options: `suggested` with `(Recommended)`, the next two of `ranked`, and "Leave unmapped". An option's description is that genre's line in `genre_descriptions`; for "Leave unmapped" it is "Files there stay unmapped; a run on one asks for a genre." The three genres the options leave out are named in the question text, which "Other" accepts, but only an exact genre name counts: an "Other" answer that is not exactly one of `rdr`, `reference-doc`, `how-to`, `exploration-essay`, `changelog` or `commit-message` is never stored; say so and ask that question again.
   - "Ask me when I edit": store nothing and go on to the summary.

   To store the picks, make a fresh work directory as step 3 of the Steps list does, with the command of its stdin row, write `{"scalars": {}, "lists": {"genre_map": ["<key>=<genre>", ...]}}` with the Write tool to its `ENTRY=` path, run `MEMORY add-entry --level repo --from-stdin < '<entry>'`, then `BRIEF rmtmp '<work>'`. `MEMORY add-entry` refuses an entry whose genre is not one of the six (exit 1): show stderr and ask again. Leave the entry out when nothing was mapped. Then show one line of what was mapped, such as `Mapped docs/runbooks/ as how-to, README.md as reference-doc.`. When `unmapped_other` is above 0, add one sentence: that many other Markdown and HTML files were not offered, they still work, and a run on one asks for a genre.
5. Run `BRIEF setup` again when step 3 or step 4 changed anything, and read `exemplars`, `genres_in_use`, `ready` and `try_path` from that run. Exemplars: the editor imitates stored example passages, and a genre with none runs on the style sheet alone. When a genre in `genres_in_use` has 0 in `exemplars`, ask one question, header `Examples`, with those genres named in the question text and this sentence in it: "An example is a few lines of your own writing that you like; the editor matches its voice. Without one it follows the general style rules.": "Later (Recommended)" or "Add one now". On "Add one now", for each such genre ask the author in plain words for a passage the author likes (a path and a line range, two to ten lines), Read those lines, then ask one question, header `Store it?`, with the passage in the question text: "Store it (Recommended)" or "Skip this genre". On "Store it", run `MEMORY exemplar-add '<genre>' '<path>:<start>-<end>'` and show what it stored.
6. Close. When `ready` is true, say "Ready." and, in a line or two, what is set: the folders mapped, the genres that have examples, and whether the repository has a site-page layer. Then, when `try_path` is not null, `Try: $conexus-prose-edit:prose-edit '<root>/<try_path>'`, with `<root>` the `root` of the report, so the command works from any folder, in single quotes so a space in the path does no harm; when it is null, say there is no Markdown or HTML document to try yet and a run takes any file path. When `ready` is false, say what is still missing and how to fix it: the permission rules (run `$conexus-prose-edit:prose-edit setup` again and pick "Add them"). Do not call a setup that is not ready "ready". Add one sentence on the MarkupEditor requirement of step 3b: present, or missing and what to do. `ready` is unchanged by it, because the script cannot see the app's tools.


End of skill prose-edit
