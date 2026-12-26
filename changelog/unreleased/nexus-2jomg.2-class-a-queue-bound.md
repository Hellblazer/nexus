### Fixed

- **The class-A report no longer drops as a `timeout` when its run was only waiting in the lab queue.** The time lab-run takes to give the run its grant no longer counts against the job's 600 s bound; it has its own cap (1800 s, `NX_CLASS_A_QUEUE_WAIT_S`), and a run still queued then is mailed as `deferred`, with nothing judged (nexus-2jomg.2).
