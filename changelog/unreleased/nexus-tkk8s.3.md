### Fixed

- **A resumed session is given the handoff it wrote and never read.** With `restart_continuation_check` on,
  `claude --resume` now applies an unconsumed continuation after the restart check's rules and a transcript check,
  and records it as used (nexus-tkk8s.3). Only the session that wrote the file gets it, a `cat` of it after `/clear`
  counts as read, a newer handoff replaces an older one even when it has expired or changed, and one that cannot be
  applied is reported once. A fresh start with no restart prompt is told, after its identity is bound, that the file is
  there. Before, only a restart launched with a nonce read it, so a reboot followed by a resume left it to expire.
- **The restart scorer no longer counts a resume as a restart.** A receipt written by a resume is skipped.
