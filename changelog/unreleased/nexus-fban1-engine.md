### Fixed

- **The engine's host-wide identity listing no longer grows with every dead process, and costs one statement.** `GET /v1/identity/bindings?host=` without a `pid` leaves out a lapsed holder already recorded gone (`include_gone=1` returns it), and reads records and aliases in one select instead of two statements a row. A lookup by `pid` returns what it did, for every client. `nx identity show --all` no longer lists those holders. An installed older client's SessionStart sweep also stops sending one `gone` call for each of them (nexus-fban1).
