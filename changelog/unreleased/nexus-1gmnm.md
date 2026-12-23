### Added

- **`nx dt path <tumbler|uuid>` prints the file path of a DEVONthink record.** An agent that needs to see pages of an indexed PDF
  can open that file and give its reader a page range. On macOS, `search`, `query` and the document-level scoped searches add one
  line naming the command to a hit on a PDF kept in DEVONthink. Under Claude Code the command refuses a record DEVONthink excludes
  from AI and a sensitive document. The `devonthink-index` command names the route. (nexus-1gmnm)
- **Under Claude Code, `nx dt index` no longer names the file of an excluded or sensitive record in what its own process prints or
  logs.** While it processes such a record, logging is off and standard output and error go to the null device; the record then
  shows as its UUID with an outcome or an exception class. Still shown, because they name no file: an external-embedder refusal
  and its remedy, page-gap numbers, the kind of a MinerU stop and its remedy, a failed catalog stamp, page coverage not checked,
  and where sensitive routing sent the text. Its other lines are not, the stripped-text warning and the `--force` hint among them.
  The run-end summary of degraded or unextracted page numbers lists it too, by UUID. `--dry-run` leaves its path out. A process
  that was already running, such as a MinerU server, is outside this. (nexus-1gmnm)
- **When `nx dt capture` creates a record and indexing it then fails, the recovery note keeps the flags.** It says to give `nx dt
  index` the same indexing flags, and adds `--dt-content` for a web capture. The old note dropped `--sensitive` and
  `--collection`. (nexus-1gmnm)
