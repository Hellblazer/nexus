### Added

- **A reviewer's Nexus write is advisory under Codex and attributable to the reviewer.** Codex 0.177.4 has no per-role tool restriction (a role file ignores `disabled_tools`, and the same setting in a profile also removes the tools from the parent), so the two review profiles and the `nx codex review-brief` brief carry the rule: change no file, make no Nexus write, the parent stores every record. A write that breaks the rule is stamped with the child thread's own identity, not its parent's (nexus-c6t9v.2.18).
