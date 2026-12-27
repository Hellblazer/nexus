### Changed

- The bounded-subprocess lint is reclassed from class A to class U and blocks again: a new capture+timeout `subprocess` call fails CI's blocking lint job. The shape is an unbounded hang of a user's session on Windows (RDR-258 Phase 1 review 2, nexus-2jomg.2).
- The config-dir lint no longer counts function-local `from nexus.config import nexus_config_dir` imports: the total and its line of 88 are gone, since it counted only sites the lint calls safe. A module-level by-value import and an unexempted `setattr` of `nexus_config_dir` still fail (RDR-258 Phase 1 review 2, nexus-2jomg.2).
