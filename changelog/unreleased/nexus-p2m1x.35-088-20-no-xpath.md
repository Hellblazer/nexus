### Fixed

- **The engine no longer refuses to start on a local store that still had rows in the retired aspect queue.** Once the queue's id stamp finished, every start stopped in a schema check that asked the bundled Postgres for a function it was built without, and the engine exited with code 2 on every boot after. The check now counts the rows that lack an id with a plain query, and a fresh install, which has no queue, passes it as before. Nothing already applied changes.
