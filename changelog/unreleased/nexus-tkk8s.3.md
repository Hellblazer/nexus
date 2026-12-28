### Fixed

- **A resumed session is given the handoff it never read.** With `restart_continuation_check` on, `claude --resume`
  now applies the unconsumed continuation of its identity after the restart check's rules and a transcript check,
  records it as used, and otherwise says once why it was not used (nexus-tkk8s.3). A fresh start with no restart
  prompt is told the file is there. Before, only a restart launched with a nonce read it, so a reboot followed by
  a resume left it to expire.
