### Fixed

- The board's fact check (`release_tag_check`) reads a bare engine version of any major, such as `1.0.1`, and `engine tag v1.0.1` as the engine's tag; it no longer looks either up as a client tag or skips it. (nexus-lyfv5)
- The release gate counts an engine tag as published only when its GitHub release exists and is not a draft, so a held or failed candidate tag no longer fails the pin check or anchors the data-effect range. (nexus-lyfv5)
