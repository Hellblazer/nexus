### Fixed

- **A freshly booted engine no longer reads `no_snapshot` for up to ten minutes after its first pass publishes the required sets.** The pass wrote the sets at its end but the engine's own read half kept the set it had read at boot, so the partitioned search decided `no_snapshot` until the sweep's next tick. The pass now refreshes the read half right after a publish that wrote. A pass that publishes nothing logs `event=pci_required_set_not_published` with the reason (`gate2_not_held`, `no_qualifying_collection` or `no_leaf_processed`) (nexus-w47y6.9).
