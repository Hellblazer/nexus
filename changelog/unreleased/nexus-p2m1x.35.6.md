### Changed

- The tenant export registry now declares the collection registry's key as `(tenant_id, collection_id)`, the key RDR-229 P4.1 step 5 leaves, and the import still computes `collection_id`, so a backup taken before P3.1 restores as before. The export reads the registry on its name key until step 5 has run on the store, so nothing on the wire changes.
