### Changed

- **Close overrides carry a `kind:`, and only real overrides count toward the 20% trigger.** The rdr-close skill records `fixed-not-rerun` (every finding fixed, critic not run again), `accepted-gap` or `critic-wrong` on the `*-close-override-*` record; a record with no kind reads as `unclassified`. `nx rdr preamble rdr-audit` reports each kind separately and, above 20% of closes in 30 days counting only `accepted-gap` and `critic-wrong`, flags the critic prompt for tuning (RDR-069). The unenforced "degrades to advisory mode" sentence is gone from the skill.
