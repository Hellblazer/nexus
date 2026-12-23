### Added

- **`nx dt path <tumbler|uuid>` prints the file path of a DEVONthink record.** An agent that needs to see pages of an indexed PDF
  can open that file and give its reader a page range. On macOS, `search`, `query` and the document-level scoped searches add one
  line naming the command to a hit on a PDF kept in DEVONthink. Under Claude Code the command refuses a record DEVONthink excludes
  from AI and a sensitive document. The `devonthink-index` command names the route. (nexus-1gmnm)
- **Under Claude Code, `nx dt index` no longer names the file of an excluded or sensitive record in what its own process prints or
  logs.** While it processes such a record, log events and output are dropped, and the record then shows as its UUID with an
  outcome or an exception class. `--dry-run` leaves its path out. What a child process writes to a file descriptor itself is
  outside this. (nexus-1gmnm)
