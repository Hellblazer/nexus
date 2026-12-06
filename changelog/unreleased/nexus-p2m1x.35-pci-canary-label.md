### Fixed

- **The PCI red remedy's after-reindex canary now measures an id-keyed index instead of reading UNMEASURED (RDR-229 P4.0).** After a REINDEX of an index keyed by collection id, the canary named the collection by the reindex's internal `#id:<id>` key, which is no registry label, so every run failed as an unregistered collection and the red remedy never ran. It now names the collection by the registry label the reconciler's pass read for that id; an id with no label read that pass is skipped and logged, and its next scheduled canary run measures it (nexus-p2m1x.35).
