### Fixed

- **`nx doctor --check-resources` warns on any orphan multiprocessing tracker and names the pids.** The row printed a green check for any count under 100, so two leaked processes six days old read as healthy. Any orphan is now `[!]` with the first ten pids (and how many more) and the reap command; zero stays green and 1000 and up stays urgent (8.8.0 shakedown).
