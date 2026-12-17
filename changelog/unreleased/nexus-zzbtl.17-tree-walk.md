### Fixed

- **The Service CI tree verdict no longer reads "not found" after a release back-merge.** The same-`service/`-tree walk of
  `nexus.ci_service_verdict` now follows first parents. A plain `rev-list` walked into main's side of the 8.10.2 back-merge,
  met main's older `service/` tree and stopped before the develop commit with the green Java job. Every develop sha after the
  merge then read not-found in the picks gate's cut point, engine Step 2 and the go-freeze report (nexus-zzbtl.17).
