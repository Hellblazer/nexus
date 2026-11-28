### Fixed

- **Compaction checkpoint reads bead ids of any repo prefix.** The post-compact pointer check matched only `nexus-` ids; it now reads the in-progress section's bd rows, else the board entry's `ref:` lines (nexus-sby49).

- **No person, decision id or bead id in text a user reads.** The mailbox sender legend and the `mailbox` and `orchestration` skills dropped their JDR citations; the memory gate's missing-count error now says to report the count to "the project maintainer" instead of naming a person, and two `nx doctor` details and the retired `NX_T1_ISOLATED` error drop their attribution; the `rewrite-metadata`, `audit-membership` and `taxonomy project` help, the `mailbox_send` tool description and the hooks' routing README dropped bead and finding ids (nexus-sby49).
