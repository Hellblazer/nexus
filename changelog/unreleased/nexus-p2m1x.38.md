### Changed

- **`nx catalog import` refuses a recovery bundle of format 2 or older.** Those bundles record collections by name only; format 3 (conexus 8.5.9) carries each collection's registry row. The refusal is one message and exit 1, before the command connects to anything: it says to re-export from the install that wrote the bundle, and names conexus 8.25.x as the last release line that imports the old format. A format 3 bundle is unaffected (nexus-p2m1x.38, RDR-229 P4.4).
