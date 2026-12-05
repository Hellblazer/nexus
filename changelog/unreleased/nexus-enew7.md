### Added

- **A red recall canary that the REINDEX did not cure can now be remedied, behind one choice point that ships off (nexus-enew7).** `PciRedRemedyPolicy.REMEDY` is `NONE`, today's behaviour (`red_unfixed` and no further rebuilds). `REBUILD` rebuilds the index once at higher `m`/`ef_construction` (32, 200) and records them in the anchor's `build`; `EXACT_ROUTE` records an `exact_route` in the anchor so the router searches that collection exactly up to 50,000 rows, and records `red_unfixed` with a reason (`rebuild_exhausted`, `too_large_for_exact`) when it cannot. Measured at 110,000 rows of 1024 dimensions on synthetic data: the planner uses the (32,200) index, the rebuild takes 286 s (2.8 times today's build) with no size cost, and an exact search takes 0.9 s against 16 to 20 ms for HNSW, so a collection of that size is the rebuild's case. The synthetic data reads green even at today's parameters, so this measures cost, not efficacy on the production query ring.

### Fixed

- **The router's row probe no longer wraps its limit negative.** A bound of `Integer.MAX_VALUE` made `LIMIT -2147483648`; the limit now saturates, and a stored route bound above the router's own 1,000,000 ceiling is refused (nexus-enew7).
- **The ef-diagnosis of a red canary has its own run clock, refuses a wide page that is not nearest first, and also reads an index the engine rebuilt at other parameters (nexus-enew7).**
