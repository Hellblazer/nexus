### Fixed

- **The subagent git guard's `target` mode judges `git clone` and `git init` by the path they write.** A clone or init
  into a scratch directory, run from the main checkout, is allowed when every word is literal and the path is outside
  every repository; one aimed at the main checkout from another directory is now denied (nexus-h0krx.1).
