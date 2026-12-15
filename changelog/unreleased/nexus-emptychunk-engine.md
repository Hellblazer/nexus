### Fixed

- **A manifest write with an empty-text chunk is now a 400 naming the chunk, not a bare 500.** `write_many` and the other combined writes refuse a chunk that must be embedded and has empty or blank text before any embedding call, naming its index in `chunks` and its chash. A CCE upstream 4xx (Voyage's "Input cannot contain empty strings" was the case seen) answers 422 carrying Voyage's message, and an upstream auth failure answers 502, as `/v1/vectors` already did (nexus-emptychunk-engine).
