### Added

- **`nx dt path <tumbler|uuid>` prints the file path of a DEVONthink record.** An agent that needs to see pages of an indexed PDF
  can open that file and give its reader a page range. On macOS, `search`, `query` and the document-level scoped searches add one
  line naming the command to a hit on a PDF kept in DEVONthink. Under Claude Code the command refuses a record DEVONthink excludes
  from AI and a sensitive document. The `devonthink-index` command names the route. (nexus-1gmnm)
- **Under Claude Code, `nx dt index` no longer names the file of an excluded or sensitive record.** Its own lines, its errors, the
  indexer's log events and the exclusion-flag warnings carried the path or the file name. Those records now show as their UUID, and
  `--dry-run` leaves their paths out. (nexus-1gmnm)
