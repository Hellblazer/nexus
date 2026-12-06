### Fixed

- **The router's row probe no longer wraps its limit negative.** A bound of `Integer.MAX_VALUE` made `LIMIT -2147483648`; the limit now saturates, and a stored route bound above the router's own 1,000,000 ceiling is refused (nexus-enew7).
- **The ef-diagnosis of a red canary has its own run clock, refuses a wide page that is not nearest first, and also reads an index the engine rebuilt at other parameters (nexus-enew7).**
