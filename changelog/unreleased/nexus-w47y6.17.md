### Changed

- **A `search_fanout_exhausted` resend waits the longer of the backoff ladder's next step (2 s on a first refusal) and the response's `Retry-After`.** 8.10.5 waited the `Retry-After` alone. When every collection of a combined search fails with the statement timeout or the fan-out cut, the `SearchFanoutExhausted` it raises now names the call's failed collections in `collections` and `collection_count`; a single response still carries the engine's own figures (nexus-w47y6.17).
