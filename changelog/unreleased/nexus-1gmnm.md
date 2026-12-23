### Added

- **`nx dt path <tumbler|uuid>` prints the file path of a DEVONthink record.** An agent that needs to see pages of an indexed PDF
  can read that path with a page range. On macOS a `search` or `query` hit on a PDF kept in DEVONthink carries one line naming
  the command. Under Claude Code the command refuses a record DEVONthink excludes from AI and a sensitive document, and
  `nx dt index --dry-run` leaves their paths out. The `devonthink-index` command names the route. (nexus-1gmnm)
