### Fixed

- **The engine's host-wide identity listing no longer grows with every dead process, and costs one statement.** `GET /v1/identity/bindings?host=` leaves out a lapsed holder already recorded gone (`include_gone=1` returns it), and reads records and aliases in one select instead of two statements a row. A lookup by pid from this client still includes those rows. `nx identity show --all` no longer lists them. An engine with this change also spares an installed older client's SessionStart sweep one `gone` call per such row (nexus-fban1).
