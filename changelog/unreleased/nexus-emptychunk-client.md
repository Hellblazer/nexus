### Fixed

- **Markdown with an empty heading now indexes instead of being left with zero chunks.** The chunker emitted a "" chunk for a heading with no text or body (`### `), and the embedder rejects empty strings with a 400, so the whole manifest write failed. The markdown chunker (sections and the byte-cap and token-window splits) and the code chunker's byte-cap split no longer emit blank chunks, and chunk indexes stay contiguous (nexus-emptychunk-client).
