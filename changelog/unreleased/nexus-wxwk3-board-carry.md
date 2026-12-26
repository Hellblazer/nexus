### Fixed

- **An item a restarted session carried on its board is no longer scored as dropped.** The continuation judge
  is now sent the seat's board entry as it stood when the scored window ended, redacted and capped, and counts an
  item still listed there as held. Each record says where that copy came from (`board_source`) and whether a
  later write the scorer cannot read superseded it (`board_stale`), and `--rescore` redoes records made before
  this scorer version (nexus-wxwk3).
