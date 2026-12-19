<!-- hard-stops -->
- The user restarts the engine, never you. Do not set `NX_DATA_MOVE_SLEEP_MS` for the user, and do not run `uv tool upgrade
  conexus` or `uv tool install --force conexus` to upgrade: use `nx upgrade`. Never run the pin's `nx guided-upgrade
  --service-url ...` or aim it at a managed endpoint.
- Never accept a `retire_keys_sweep` residue: a standing one defers the sweep. Give the user the counts (`nx t3 retire-keys
  --tenant T`) and what accepting each loses; the decision is theirs, never a pasted command, and never answer on their behalf.
- Never drop or weaken a chash length CHECK constraint to force an upsert; report it instead.
<!-- /hard-stops -->
