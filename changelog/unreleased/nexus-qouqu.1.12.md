### Added

- **`engine_qualification.py evidence` checks what a qualification record's files say.** Run it by hand when reviewing a record: it reads the stage verdicts, ties every engine-booting run to the recorded engine and modules, checks each referenced file and the search budgets, and reports what it could not examine. With `--addendum` it also checks the runs made after publication, including their unfiltered module maps. The promotion job does not run it (nexus-qouqu.1.12).
