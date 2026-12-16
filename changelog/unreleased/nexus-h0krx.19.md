### Changed

- **The subagent git guard lets `hash-object -w`, `merge-tree --write-tree` and `stash create` pass from the main checkout.** They add unreferenced objects to the object store and never touch the checkout's tree, index, HEAD or a ref (Sam's ruling on RDR-260 ask `rdr260-object-writers`). The two-operand `merge-tree a b` passes too. `write-tree`, `stash store`, `stash push`, `update-ref`, `commit-tree` and the other writing forms stay denied, and a command that makes the new object reachable is judged as its own command (nexus-h0krx.19).
