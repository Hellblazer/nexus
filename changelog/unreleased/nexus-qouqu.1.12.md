### Added

- **`engine_qualification.py evidence` checks what a qualification record's files say.** Run it by hand when reviewing a record: it reads the stage verdicts, ties every engine-booting run to the recorded engine and modules, checks each referenced file and the search budgets, and reports what it could not examine. With `--addendum` it also checks the runs made after publication, as `addendum.json` committed beside the manifest pins them, including their unfiltered module maps. The promotion job does not run it (nexus-qouqu.1.12).
- **Signed PostgreSQL bundle inventories after engine-service-v1.0.4 also bind `plpgsql`.** A qualification run for such a tag has to measure it with the other loaded modules (nexus-qouqu.1.12).
