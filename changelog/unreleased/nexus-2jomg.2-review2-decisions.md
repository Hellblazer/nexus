### Changed

- The bounded-subprocess lint is reclassed from class A to class U and blocks again: a new capture+timeout `subprocess` call fails CI's blocking lint job. The shape is an unbounded hang of a user's session on Windows (RDR-258 Phase 1 review 2, nexus-2jomg.2).
