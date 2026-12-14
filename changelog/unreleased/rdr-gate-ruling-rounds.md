### Changed

- **`nx rdr preamble rdr-verdict ... --ruling <ref>` marks a gate round that reviews a design change the user ruled.** The record carries `ruling: <ref>`, the round is round 1 (the any-Critical rounds apply again), the next round's `prior:` entry keeps the mark, and the audit's gate-loop lines list ruling rounds apart and count rounds only since the last one, so a ruling no longer reads as a cap overrun.
