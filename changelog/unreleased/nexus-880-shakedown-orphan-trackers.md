### Fixed

- **`nx doctor --check-resources` warns on any orphan multiprocessing tracker of yours and names the owner and the pids.** The row printed a green check for any count under 100, so two leaked processes six days old read as healthy. Any orphan is now `[!]` with the first ten pids (and how many more) and a copy-ready `kill -TERM` for those pids; zero stays green and 1000 and up stays urgent. The census counts only your own processes, and the row no longer prints a pattern-matching `kill` pipeline or the system-wide sweep (8.8.0 shakedown).
