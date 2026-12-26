### Fixed

- **The class-A report no longer drops as a `timeout` when its run was only waiting in the lab queue.** The job's 600 s bound now counts from the reporter's first line; the time before it has its own cap (1800 s, `NX_CLASS_A_QUEUE_WAIT_S`), and a command that has not started by then is mailed as `deferred`. A push that was not judged (deferred, superseded, gave up behind another job, unverified remote run, aborted) is scanned by the next class-A job of the repository, from whichever worktree it starts, which mails that push what it finds (nexus-2jomg.2).
