### Fixed

- **The compaction checkpoint keeps the working state that arrived when `nx command-context continuation` is cut off**
  (nexus-od6ju.3). `nx` already line-buffered what the command printed, but the checkpoint only said the working state was
  incomplete; the note now names the sections present and missing. The hook also gives the command a time budget, a
  deadline and checkpoint mode. The PreCompact probe line in `hook.log` records the load, how long the command took to
  start and to run, the time it was given, what the hook had already spent, its per-section timings and each command it
  ran with its exit code. The background-work read moved alongside the other checks so that it stays inside the hook's
  budget.
- **On Windows the compaction hook gets control back when its time limit on `nx` expires** (nexus-od6ju.3). Ending an
  installed `nx` there ended its launcher only, and the hook then waited for the `python.exe` behind it, which still held
  the output pipes. The hook now ends the whole process tree and bounds the read that follows.
- **The other hook probes of `nx` end at their time limit on Windows too** (nexus-od6ju.3): the settings-command check,
  and the version checks of the version-lockstep hook and its action. Ending the tree now happens inside the limit the
  hook asked for, and what a command had written is kept when something still holds its output.
