### Fixed

- **A fresh install with no worker libraries finishes the P4.1 collection-name drop on its own.** The drop move joins the moves the engine finishes over an empty registry without the data-move libraries (as the name-key drop does), so an empty install drops the name columns without a library bundle. A refusal from the drop's own completion check (a CHECK not yet validated, an id twin not yet built) leaves the move open and is retried with backoff.
