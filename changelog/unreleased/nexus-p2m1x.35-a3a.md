### Added

- **A BEFORE INSERT OR UPDATE trigger on each of the 15 tables that carry a collection name column sets the name from the registry by id (RDR-229 P4.1 step 0, A3a, nexus-p2m1x.35).** `vectors-090-1` to `-15` create `nexus.<table>_name_from_id()` and `trg_<table>_name_from_id`, so a writer can write the collection id only, ahead of the name column's removal. A row written with its name is left alone; an id with no registry row leaves the name as written. The retired aspect queue's trigger is guarded as its CHECK was. No row of any table is read or written at boot.
