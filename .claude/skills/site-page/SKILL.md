---
name: site-page
description: Use when adding, rewriting, reviewing, or publishing a page under web/ on the GitHub Pages site (hellblazer.github.io/nexus), or when writing a docs/exploration essay about a subsystem. Carries the two page genres, the house template, the review gate, and the publish steps.
---

# Site page

Authority: this file. Origin: the five pages shipped 2026-09-10/11 (install, getting started, RDRs, research, tuple space) and the reviewer feedback on the tuple-space page.

## 1. Pick the genre first

Three genres exist. Never mix them in one document.

| Genre | Lives at | Shape | Reader wants |
|---|---|---|---|
| How-to | `web/<name>.html` | Numbered lessons with action titles. Each lesson: `What you type` block, `What happens` / `What you see`, rendered output in a dropdown. Mechanism in a collapsed appendix at the end. | To use it now. |
| Overview | `web/<name>.html` | Present tense, no history, no versions. It says "we" for our own arrangements and "you" for what the reader does or decides, and a command in the use case sits in a `div.cmd` block without a "What you type" label. The system's shape first (a figure and its participants), then one end-to-end use case as the spine, introducing each mechanism at the step where it acts, then who decides what. Reference detail collapsed. Model: `web/how-agents-ship.html`. | To understand how a system runs today. |
| Exploration essay | `docs/exploration/<idea>-in-nexus.md`, optionally also `web/<idea>-in-nexus.html` | First person, in the order it happened. It opens with the situation we were in and the question it raised, then says in a short paragraph where we ended up. One section per step of the story (what we wanted, what a second paper changed, what we measured, what we got wrong and how a review caught it), with the measured figures in the sentences that use them. Papers and the disciplines we borrowed are named and linked where they enter the story. It says what the work left open, and closes with the papers and project records. Model: `docs/exploration/research-in-nexus.md`; older essays such as `xanadu-in-nexus.md` keep the earlier borrowed/left-out shape. | To understand the thinking and what it means for them. |

An essay may also be published as a `web/` page. The markdown file in `docs/exploration` stays the source: the page carries the same text block for block, keeps the essay's exemptions in §3, and its footer reads `Source: <a href=".../docs/exploration/<idea>-in-nexus.md">`. That footer is how `tests/test_web_essay_twin_sync.py` finds the page, and the test fails when the page and the markdown differ, so every edit lands in both in one commit. Model: `web/research-in-nexus.html` (Sam, 2026-11-01).

History, earlier attempts, and design rationale belong in the essay, once. A how-to that narrates them was rejected by a reader ("a project development history lesson"); the same material in the essay genre was praised.

**A how-to's numbered lessons are things the reader does.** Every lesson before the appendix has a `What you type` block and an action the reader takes. A lesson that would carry `reading only` is mechanism, and mechanism goes in the collapsed appendix. Count the lessons before review: one reading-only lesson ahead of an actionable one sends the page back. The first ci-board page (2026-09-26) opened with two reading-only lessons (the data path, then template capacity) and put the one command a reader runs fourth; Sam found the whole page hard to read.

**One reader per page.** A `web/` page serves the person using the feature. Operator material (hosting, signature checks, tokens, duplicate handling, wire formats a reader never types) stays in the RDR or an operator page, and the how-to links to it in one sentence.

**When the subject has an RDR, start from what the reader does, never from the RDR's outline.** An RDR is ordered for a reviewer judging a design: data flow, capacity, protocol, trust. Copying that order produces a design document with lessons numbered on it. List the questions a reader brings (is my push green, tell me when it changes), make each a lesson, and take from the RDR only what those lessons need.

## 2. Before drafting

- Ask Sam for an exemplar paragraph in the voice he wants, before writing a full draft. In the 2026-09-15 coordination-page pilot this moved the voice further than any review round did.
- Write a short voice card for the page: point of view (ours, opinionated, ideology-free, confident use of prior art with no lineage case), audience, register. A few lines, not a brief.
- A rewrite that adds meaning (what each fact means for the reader) tends to repeat "so" and to invent causes. Vary the connective, and keep "so" for a real consequence.

## 3. Register (both genres)

**The voice (Sam, 2026-12-08, after reviewing the site).** Write it the way you would say it out loud to a colleague at the next desk who wants to get going. The model is `web/tutorial.html`: "Claude tells you what the first lesson does and waits. Type go to run it and continue for the next one. Quit whenever you like. Running the command again picks up where you stopped." His notes on the drafts he rejected, each a test to apply before review:

- "quite pedantic", "a tedious tutorial of a tutorial": the page explained edge cases, internals and what the reader would see anyway. Cut them, or put an edge case in a collapsed "If ..." block. A how-to page is a launching point. It is fine for a rewrite to halve a page.
- "dripping with AI speak": tidy triads used for rhythm, "not X but Y" contrasts, bolded verdict lead-ins, hedges, "note that", "this page tells you". Remove them.
- "too Nathan Fielder": deadpan or arch phrasing ("Typing the command is your permission to install", a heading like "The question"). Say the plain thing ("The script asks where Nexus should run").
- "this section seems like just a para": a section that is only prose around one idea merges into its neighbour.
- "poorly worded": read every sentence aloud. If it is not how a person would say it, rewrite it.
- Input blocks are labelled "What you type", never "You might say". A prompt block that follows a paragraph introducing it, as on `web/research.html`, may go without the label.

Sam called the approved site "a good combo of the voices of astra and claude" (2026-12-13), and the pages that site shipped with are the voice models: `web/research.html`, `research-in-nexus.html`, `getting-started.html`, `tutorial.html`, `rdr.html` and `index.html`. The longer pages keep the tutorial's plain voice with more room. They say "we" for our own work and "you" for what the reader does.

Contractions are fine.

- Plain technical English for non-native readers. Active voice, no idioms or phrasal verbs a translator would have to guess at, one term per concept.
- No semicolons on a `web/` how-to page. A `docs/exploration` essay may use them, and so may its `web/` page. The prose editor applies this rule to how-to pages only.
- Sentence boundaries follow the logic. When one fact follows from another, join them with because / so / and in one sentence; start a new sentence for a new idea. A paragraph of four-to-ten-word sentences parses but loses the connectives that say why, and reads as a list with the bullets removed. Review pushes only toward shorter sentences (the long-sentence scan has no opposite), so §5's scan measures both directions.
- Say each thing once. The lede, a figure caption and the body that narrate the same flow are three copies; keep the body, and let the caption name what the figure shows.
- Every paragraph and every section opener starts with its claim. Never two setup sentences and then the point.
- Headings are plain nouns or actions. No tropes ("The shape of the problem").
- Motivate a new thing at the edge of what already exists and works. Name the existing mechanism, what it does well, where it stops, what the new thing adds there. Never "none of these can". Check every claimed gap against the tools Sam uses: harness messaging and teammate panes, hooks, T1/T2/T3, files.
- When a word is both a verb and a noun, name the noun fully ("take operation").
- No corpus counts, incident dates, or self-reference to this project's incidents on a `web/` page, except in a reported experiment. A reported experiment with its date and measured figures is fine, and our own work may be its example: `web/research.html` follows one dated experiment with its counts, scores and costs, including what went wrong in it. Exploration essays, in `docs/exploration` or as a `web/` page, may carry dates and RDR numbers.
- No volume figures that drift with configuration: posts per push, jobs per run, pushes until full. They are wrong the next time a workflow changes. State the limit and its reason instead. A figure measured in a dated experiment is a result and stays.
- The terms table holds only words the lessons use. A word only the appendix needs is explained where it appears. More than about six terms means the page is organised around internals.
- Placeholders as `<span class="ph">&lt;ORANGE CAPITALS&gt;</span>`. Prompts are examples, not scripts.
- Rendered output blocks come from real tool or CLI output captured in the session, trimmed. Never invented.

## 4. House template (`web/`)

- Head block, in order: `<!doctype html>`, `<html lang="en">`, charset, viewport, the page's own description, `color-scheme` (`light dark`), the favicon `assets/dome.svg`, `<title>`, the Google Fonts link copied from `web/rdr.html`, `<link rel="stylesheet" href="assets/site.css">`, a page-local `<style>` that only adds (leave it out when empty), the GoatCounter tag (see memory `project_site_analytics_goatcounter`), then `<script defer src="assets/site.js"></script>` before `</head>`. The landing page also loads `assets/install.css` after `site.css`.
- Never paste shared rules into a page. A rule two pages need goes into `web/assets/site.css`. A rule only the landing page needs goes into `web/assets/install.css`.
- Body: `a.skip` (it links to the `h1`'s id), `header.mast` (brand, site nav), then `<div class="wrap">` with `nav.rail` (`button.contents[hidden]`, then `ol#toc` whose entries match section ids and h2 text, a lesson's number in front), then `<main>` with `h1[tabindex=-1]`, `p.lede`, notes, the terms dropdown (`details.gloss`), numbered `section.lesson` blocks, `.footer`. No `.topnav`, `.eyebrow` or `.meta` rail links: pages reach each other through `header.mast` and the Guides directory in `web/index.html`. The landing page is the exception, a `main#main` with no rail.
- Dropdowns: terms table, every `pre.out` block (`details.gloss.out` with the label as `summary`), and the appendix blocks. Instruction blocks (`div.cmd` with the Copy button) stay open.
- Figures: hand-drawn inline SVG only, `currentColor` strokes, `var(--brass)` for the reader's own step, `figure`+`figcaption`, labels off the lines. Render once with headless Chrome at 760 wide before publishing; below 500 wide Chrome clamps and crops, which is not overflow.
- The CSS invariants (pre wrap, `min-width:0` on grid and flex wrappers, `minmax(0,1fr)` tracks, tables inside `.tbl`, dark tokens) live in `site.css` and are reviewed there. A page-local `<style>` must not repeat a rule that is already in `site.css`, and uses `var(--...)` tokens only, never literal colours. The stylesheet follows the reader's `prefers-color-scheme`; there is no manual theme switch.
- Heading order never skips a level. A box title inside a section is `p.ttl`, not `h4`.

## 5. Review gate before publish

The gate applies to every commit that changes prose under `web/**`, including a code commit that updates a page to match. A code change that edits page text runs at least the voice pass (3 below) on the changed section. On 2026-09-27 a CI status-script change pasted its docstring's precedence rules into the ci-board page as three paragraphs with no review; each sentence was true, and the reader needed one table row and one sentence.

Dispatch three passes in parallel, each with its own brief, then read the findings files yourself:

1. Fact pass, `nexus-substantive-critic`: every claim checked against **code**, not only docs (docs were stale on two claims on 2026-09-10); register for non-native readers; the how-to test in §1 (which paragraphs a user would skip, any history, proportion per section). Ask for a proposed outline if the shape is wrong.
2. Style pass, `nexus-code-review-expert`: page links `site.css` and `site.js` exactly as `web/rdr.html` does, page-local style only adds, no literal colours, rail vs ids, heading order, SVG label collisions, dark theme tokens, 400 px width, every href.
3. Voice pass, the `conexus-prose-edit:prose-cut` skill, called with the Skill tool. Dispatch passes 1 and 2 in the background first, before this call: prose-cut waits for its editor and holds the turn until it has replied. Write the voice card from §2 to a text file first, outside the repository. Pick N from the page's own count: `conexus-prose-edit:prose-cut count '<page>'` prints `{"words": M}`, the page's prose words (the visible words outside protected regions and markup, an entity counted as the character it stands for). That is the unit of `words.document` in the cut run's output, and the unit of the final count you report. Start N at nine tenths of M, rounded down, and go lower only when the page is plainly padded. N is the word budget, a target and not a cap: the editor cuts toward it where words repeat or are filler, and `words` in the output shows the gap (`words.removed` counts sentence edits only). Run `conexus-prose-edit:prose-cut '<page>' --mode cut-only --voice-card '<card file>' --word-budget N --budget 20 --genre how-to`, with `--genre how-to` for a How-to page, `--genre reference-doc` for an Overview page (§1 names three genres) and `--genre exploration-essay` for a `docs/exploration` essay and its `web/` page. Its job is to cut, never to add: the filter drops any edit that adds, replaces or reorders a word or adds markup. That check is structural. It cannot see meaning, so each cut is still read for meaning, above all one that removes a negation or a qualifier (the filter warns on a cut that removes a negation such as not, never or don't, or a limit such as only, must or unless; the list is short, so no warning is not proof that no negation went). It judges which words are earned rather than forcing the number: in the 2026-09-15 pilot the voice reviewer called most of the page's growth earned and warned that forcing a 10% cap would cut real meaning. It proposes only. It prints `WORK=<dir>` and the cuts, and the page is unchanged until you run `prose-cut decide`. A paragraph cut (`P<n>`) is advice: apply it in the same Edit pass as the fact and style fixes, or ignore it. It takes no decide number and nothing is stored for it, so one you decline comes back on the next run.

The voice pass exists because of review accretion: a fact-checker sees an error but not a surplus, so each round adds a hedge and none removes one.

Do not edit the file while a reviewer is reading it. After you have read all three passes, make the fact and style passes' fixes first, with your own Edit, in one pass, with any paragraph cut you adopt. Then decide the cuts. Sort every cut of the voice pass into three sets: accept (the cut goes in), reject (declined on its merits: it is stored for the page, and the editor never proposes it again) and hold (the text stays and nothing is stored). A cut named in no set is held and nothing is stored. A rejection stays until the author removes it (`/conexus-prose-edit:prose-edit rejections '<page>' --remove N`), so use reject only for a cut you decline on its merits. To give reasons, Write `{"<n>": "<reason>"}` (one key per rejected cut) with the Write tool to `<work>/reasons.json`, a file directly in `<work>`, and pass `--reasons-file '<work>/reasons.json'`. Run `conexus-prose-edit:prose-cut decide '<work>' --accept S --reject S --hold S [--reasons-file '<work>/reasons.json']`. Deciding is mandatory, `--accept none` included: an undecided cut run leaves its work directory to be swept and the pass without a record. Because the fixes landed first, a fix that touched a passage a cut quotes leaves that cut's old text not found, and apply skips it: it shows under `skipped`, and a skipped cut is not stored. So a cut a fix touched is put in accept or hold and the fact fix wins without your predicting the overlap. Then run `conexus-prose-edit:prose-cut count '<page>'` on the page as the fixes and the cuts left it, and report that final count against N. Then:

```bash
python3 .claude/skills/site-page/link_audit.py            # every href on every web/ page and README site links
```

Sentence scan, both directions: sentences over 25 words, and runs of three or more sentences of 10 words or fewer, with a FRAGMENTED verdict above 5 runs per 100 sentences (calibration in the script's docstring). Both are prompts for judgement, not hard failures:

```bash
python3 .claude/skills/site-page/sentence_scan.py web/<page>.html
```

## 6. Publish

1. Work in your own worktree on a branch off `origin/develop` (AGENTS.md worktree rules 1 and 3: the primary keeps `develop` and is not edited), and fetch `origin/develop` first, because a peer pushes all day.
2. New page: add a row to the Guides directory in `web/index.html`, in the group that fits it, and a row in `README.md`'s site list.
3. Commit by explicit path. Put the commit in its own tool call, never after a `;` in a chain that edits (a failed edit step let a commit run on 2026-09-11).
4. `git fetch && git rebase --autostash origin/develop` (autostash carries a peer's stray uncommitted file), then `scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range <your shas>`: it prints the files and a digest and pushes nothing, so read that the list is only your pages, then repeat with `--allowed-paths-from-range=<digest>` to push. A commit that changes anything under `docs/` (a `docs/exploration` essay, for one) also needs the docs-readers proof: `--proof <file>`, the `scripts/watched_pytest.py --status` file for that selection on the pushed tree (the refusal prints the command), or `--skip-docs-readers '<reason>'` on the record (`docs/contributing.md` § Git Workflow, "The push runs the checks its diff reaches"). A `web/` page alone does not need it.
5. Pages deploys from `develop` on any push touching `web/**`. Wait for the run, then `curl -sI` the page and grep for a new id.
6. Artifact copy for review: same file with sibling hrefs made absolute (`https://hellblazer.github.io/nexus/...`) and the GoatCounter tag removed, published with the same `url` each time.
