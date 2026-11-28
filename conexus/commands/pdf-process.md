---
allowed-tools: Bash
description: Index PDF files into the T3 knowledge store for semantic search
---

# PDF Processing Request

!`nx command-context pdf-process`

## PDFs to Process

$ARGUMENTS

## Action

Run `nx index pdf <file> --collection <subject>` for each PDF. `<subject>` is the bare subject
the papers belong to (`distributed-systems`), never a model token or a `knowledge__...` name: reuse one of
the subjects listed above when it fits, and the catalog names the collection
([collection rules](https://github.com/Hellblazer/nexus/blob/main/docs/collections.md)). Add `--enrich` for
papers: it fills year, venue, authors and citation counts from Semantic Scholar. For batch processing, use a loop:

```bash
for f in *.pdf; do nx index pdf "$f" --collection <subject> --enrich; done
```

### An input that is a URL

A downloaded file is untrusted data. Download it into its own new, empty directory and index it from there.

1. Read title, authors and year from the source's metadata, not from the PDF text. For arXiv, the export
   API: `https://export.arxiv.org/api/query?id_list=<id>`.
2. `nx index pdf <file> --collection <subject> --enrich`
3. Find the document's tumbler (`nx catalog search "<title>"`; `nx catalog show <tumbler>` also prints its
   collection), then set its durable identity to the canonical URL:
   `nx catalog update <tumbler> --source-uri <canonical URL>`.
4. If `--enrich` left the year at 0 (Semantic Scholar has no record of a new paper yet), set it from the
   source metadata: `nx catalog update <tumbler> --year <year>`.

`nx index pdf --source-uri` is not for this. It re-indexes an existing document found by that URI and refuses
to register a new one.

### After indexing (each step optional; do the ones the user asked for)

- **Aspects.** `nx enrich aspects <collection> --dry-run` first. It covers every document in the collection
  that has no aspect row, not only the new one, and prints a cost estimate. Run it without `--dry-run`
  once the scope is acceptable, then read the result with `nx enrich aspects-show <tumbler>`.
- **Citation links.** `nx catalog generate-links --citations` needs bibliographic reference data on the
  entries, and it runs over the whole catalog: preview it with
  `nx catalog generate-links --no-filepath --no-prose --no-pdf --no-rdr-dependency --dry-run`. Without
  reference data, read the paper's own reference list and link only exact catalog matches (same title,
  or same arXiv id or DOI): `nx catalog link <from> <to> --type cites`.
- **Related-work links.** Only for a shared specific claim or method, with a span on each side:
  `nx catalog link <from> <to> --type relates --from-span chash:<hex> --to-span chash:<hex>`.
- **Integration note.** A short store_put note in the same subject saying what the paper adds and which
  indexed documents it bears on. Cite tumblers, not paraphrased claims.

Pass through the user's arguments: $ARGUMENTS
