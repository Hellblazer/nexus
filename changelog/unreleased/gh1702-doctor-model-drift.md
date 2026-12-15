### Fixed

- **`nx doctor --check-search` no longer reports `model_drift` for every collection on a local bge install.** The expected model now follows the install's embedding posture (bge-768 locally, Voyage on the voyage profile and in cloud mode), and a `c<id>` collection with no content type is not judged (GH #1702).
