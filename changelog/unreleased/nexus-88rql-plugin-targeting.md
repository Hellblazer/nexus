### Changed

- **A fix round in the orchestration skill reruns its reds and the tests its own diff selects, not the whole affected set.** Review Gate step 4 now says the full affected run, and any full suite the project requires, comes once on the final tree before the push or merge, and a fix after it needs another. Measured over 506 reviewed items: 159 h of top-level test runs sat between review rounds.
