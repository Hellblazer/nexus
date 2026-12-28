### Fixed

- **`nx command-context continuation` keeps what it finished and can be given a time budget** (nexus-od6ju.2). git, gh and
  bd run side by side. With `NX_CONTINUATION_BUDGET_S` set (and `NX_CONTINUATION_DEADLINE`, the wall-clock moment the
  output is wanted by, so that a slow startup comes out of the budget), a child is started only if the budget can pay for
  it, a section that ran out of time says so, the command exits inside the budget, and stderr records when it began, each
  child and each section's time (command names and numbers only). With `NX_CONTINUATION_FOR=checkpoint` it computes only
  what the compaction checkpoint keeps, prints each section as soon as it finishes, lets `bd` have the rest of the budget,
  and writes nothing under `continuations/`. Its git reads take no optional lock, so one cut off for time leaves no
  `index.lock`. A cut-off git, gh or bd is killed without first reading the process table, which on a loaded Mac could
  take longer than the bound it had just passed. Without the variables the output is unchanged.
- **A `nx command-context continuation` that starts late still reports the working state** (nexus-od6ju.2). Its git reads
  take milliseconds, so they now get a short bound of their own (1.5 s each, 3 s in all) that the caller's deadline does
  not take away.
