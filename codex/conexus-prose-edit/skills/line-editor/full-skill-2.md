Part 2 of 2 of line-editor
This part ends with the line `End of skill line-editor`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

## Output

Reply with exactly one fenced json block and nothing else, before or after it.

- `brief_sha`: the id on the last line of the brief file, copied exactly. It shows you read the file to its end.
- `voice_card`: the voice card (the approved one, unchanged, when the brief gives one).
- `note`: the editor's note, at most one paragraph, on global issues.
- `paragraphs`: `action` is cut, move, merge or split; `paragraphs` names them by their first words in double quotes; `advice` says what to do.
- `edits`: `old` and `new` as above; `reason` is one line.
- `queries`: `anchor` is exact text from the document; `text` is the question.

```json
{
  "brief_sha": "3f2a9c10b7de",
  "voice_card": "First person plural, plain register. Refrain: the closing line of each section. Deliberate density: the unexplained SQL in section 2.",
  "note": "The second half restates the first. Two cuts and one paragraph proposal address it.",
  "paragraphs": [
    {"n": 1, "action": "cut", "paragraphs": "the paragraph opening \"In summary\"", "advice": "It restates the section above it."}
  ],
  "edits": [
    {"n": 1, "old": "It should be noted that the queue drains in order.", "new": "The queue drains in order.", "reason": "The filler opener hedges a fact the text states."},
    {"n": 2, "old": "the report the worker writes to the session directory when it exits", "new": "the report that the worker writes to the session directory when it exits", "reason": "optional word: the restored \"that\" marks where the clause starts."}
  ],
  "queries": [
    {"n": 1, "anchor": "studies show", "text": "Which study? The text should name it."},
    {"n": 2, "anchor": "session record write path", "text": "noun stack: what does this path do with session records?"}
  ]
}
```


End of skill line-editor
