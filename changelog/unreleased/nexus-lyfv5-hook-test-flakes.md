### Fixed

- **A killed setup run that nothing collects no longer reads as running.** On Linux, where the parent of a killed setup run or build never collects it (a container whose pid 1 does not reap, for example), `setup_status` said `running` and the lock was not reclaimed for up to 10 minutes (the run) or an hour (the build). It now reads as `interrupted`, and `setup` starts again (nexus-lyfv5).
- A process whose name is not valid UTF-8 no longer breaks reading its state from `/proc` on Linux: asking whether it was running raised `UnicodeDecodeError`, and the process listing used when `ps` is absent left it out (nexus-lyfv5).
