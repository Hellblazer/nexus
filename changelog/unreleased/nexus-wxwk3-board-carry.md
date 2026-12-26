### Fixed

- **An item a restarted session wrote onto its board is no longer scored as dropped.** The continuation judge is
  now sent the sections of the board entry that the new session added or changed inside the scored window. An item
  listed there can be held, when the judge names the verdict it would have had otherwise and quotes words of that
  text which the scorer finds; if it cannot, the item gets that other verdict. Nothing is sent when the entry may
  have been written over by a command or a delete, or when there is no earlier copy to compare with. Records say
  what was sent and which rows rest on it, and `--rescore` redoes records made before this scorer version
  (nexus-wxwk3).
