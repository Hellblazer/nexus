
## Step 4 (Codex): write the servers into the user's Codex config

Codex shows the model an agent plugin's tools only up to a shared budget, and times a tool call out at 300 seconds. The Nexus servers in the user's own `~/.codex/config.toml` have neither limit. This is the one step that runs a shell command, because the nexus server cannot write that file. The command writes `~/.codex/config.toml`, which is outside the project, so Codex will ask the user for approval to run it: say so before you run it. Run it only when `nx` is on the user's PATH and the nexus server answered above.

1. Run `nx codex install-servers --dry-run` and show the user what it says.
2. Ask the user whether to write it. The command writes only between two marker lines, backs the file up first, and refuses a file that does not parse. `nx upgrade` keeps the block current afterwards.
3. On yes, run `nx codex install-servers`, then tell the user to start a new Codex session. On no, say that the plugin's own servers keep working and that `nx codex install-servers` does it later.
