### Changed

- **A tenant restore names each table the backup file does not carry (nexus-p2m1x.35).** Opening an import adds one note per table the engine exports that is missing from the file ("the file carries no table X; the restore writes none of its rows"), in the open response and the session status. The restore still proceeds: a file written by an older engine lacks every table added since, and nothing in the file says which tables its engine exported, so a missing table is named rather than refused. Before this, a backup missing a whole table restored with no sign of it.
