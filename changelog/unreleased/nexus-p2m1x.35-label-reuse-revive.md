### Fixed

- **A re-embed back to a retired source works again after step 5 (nexus-p2m1x.35).** Starting a job whose target is a retired collection that names the job's source (A to B, then B back to A) answered 400 `requires model_version`, because the revive upsert carried no model and, from step 5, registers a new row. It now carries the retired row's own model and version, so an emptied A is registered again; with `keep_source` and chunks still in A it answers the 409 `label_held_by_retired_content`.
