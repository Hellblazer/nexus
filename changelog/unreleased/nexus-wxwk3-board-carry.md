### Fixed

- **An item a restarted session wrote onto its board is no longer scored as dropped.** When the new session
  wrote its board entry inside the scored window, the continuation judge is now sent that text, redacted and
  capped, counts an item listed there as held and quotes the line it relied on. No other copy of the entry is
  sent, and neither is one a later `nx memory put` superseded. Each record says whether a board was sent
  (`board_sent`, with its hash and length), and `--rescore` redoes records made before this scorer version
  (nexus-wxwk3).
