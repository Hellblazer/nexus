# After indexing a PDF

Each step is optional: do only the ones the user asked for. `nx catalog show <tumbler>` prints the
document's full collection name; use it wherever `<collection>` appears below, never the bare subject.

## Aspects

Indexing into a knowledge collection already queues aspect extraction for the new document. Check first:
`nx enrich aspects-show <tumbler>`. Run the batch only when no row appears.

1. `nx enrich aspects <collection> --dry-run`. It covers every document in the collection that has no
   aspect row, not only the new one, and prints a cost estimate. When its count is larger than the
   documents just indexed, ask the user before going on.
2. `nx enrich aspects <collection>`. The real run costs more than the estimate: it also verifies a 5%
   sample (`--validate-sample 0` skips that).
3. `nx enrich aspects-show <tumbler>`.

## Citation links

`nx catalog generate-links` runs several generators over the whole catalog, and every generator is on by
default, so name the one you want. Preview, then run:

```bash
nx catalog generate-links --no-filepath --no-prose --no-pdf --no-rdr-dependency --dry-run
nx catalog generate-links --no-filepath --no-prose --no-pdf --no-rdr-dependency
```

The run acts on the whole catalog's citation data, not only the new paper, and only works where entries
carry bibliographic reference data. Without it, read the paper's own reference list and link only exact
catalog matches (same title, or same arXiv id or DOI): `nx catalog link <from> <to> --type cites`.

## Related-work links

Only for a shared specific claim or method, with a chunk span on each side:
`nx catalog link <from> <to> --type relates --from-span chash:<hex> --to-span chash:<hex>`.
The hash is the `id` of a hit from `nx search "<the claim>" --corpus <collection> --json`. A chash span
holds only while its chunk's text is unchanged: re-chunking breaks it, so check the links after a re-index.

## Integration note

A short note in the same subject saying what the paper adds and which indexed documents it bears on; cite
tumblers, not paraphrased claims. The note comes in on stdin:

```bash
nx store put - --title "<paper title>: integration" --collection <subject> --tags integration <<'EOF'
<the note>
EOF
```
