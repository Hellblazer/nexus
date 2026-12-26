### Fixed

- **An item a restarted session wrote onto its board is no longer scored as dropped.** The continuation judge is
  now sent the sections of the board entry that the new session added or changed inside the scored window. An item
  listed there can be held, on a quote of that text which the scorer checks; a quote that is not there takes the
  verdict back. Nothing is sent when the entry may have been written over by a command or a delete, or when there
  is no earlier copy to compare with. Records say what was sent and which rows rest on it, and `--rescore` redoes
  records made before this scorer version (nexus-wxwk3).
