### Fixed

- The board's fact check (`release_tag_check`) reads a bare engine version of a later series, such as `1.0.1`, and `engine tag v1.0.1` as the engine's tag. A version that follows another word, such as `pgvector 1.0.0`, is not read as one. A wait on an engine tag is called possibly over only when its GitHub release is out; while it is a draft, or `gh` cannot say, the note says so. (nexus-lyfv5)
- The release gate counts an engine tag as published only when its GitHub release exists and is not a draft, so a held or failed candidate tag no longer fails the pin check or anchors the data-effect range. It names each newer tag it passes over. (nexus-lyfv5)
