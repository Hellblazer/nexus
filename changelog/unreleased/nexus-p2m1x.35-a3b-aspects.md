### Changed

- **The aspect, highlight and pipeline writers name a collection by its id alone, and the two renames move rows by id (RDR-229 P4.1 step 0, A3b, nexus-p2m1x.35).** While the name column exists the W-B trigger fills it from the id, so no writer names it ahead of its removal; a highlight with no collection still writes the name `''` where the column is NOT NULL. An aspect upsert or import with a blank collection is now refused `400` (`collection required`) instead of failing `23502` as a `500`.
