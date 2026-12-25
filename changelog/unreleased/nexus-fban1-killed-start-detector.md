### Added

- **A session start that did not finish is now reported.** When Claude Code cancelled the `session-start` hook at its
  timeout, or the hook crashed, the session started without its guidance, resume line or T1 handoff and nothing said so.
  The hook now leaves a marker under `<config>/hook-runs/` until it finishes. The next prompt of that session tells the
  user, advising `/clear` only where the session the user is in began with a startup or a clear. Once that Claude Code process is gone, a later start tells
  the model in one line. A lost start of an unattended run (`claude -p`) is told to no session. `nx doctor` has an
  "Unfinished session starts" row for the last 7 days, which counts them all. A start that stops before the hook's Python
  verb has written its marker is not noticed, and neither is a Codex session start. (nexus-fban1)
