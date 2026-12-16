## Codex: the CLI has to exist before this skill can run

If setup or setup_status says "hook review pending", relay the review steps even if the service is ready.
For a working installation, stop there. Report any other setup errors separately. Only the user can
approve hooks in Codex. Never edit hook approvals or run setup again to clear that warning.

The nexus server of the Codex plugin is the `nx-mcp-codex` command of the conexus CLI. With no CLI installed that server never starts, the tools below do not exist, and this skill cannot install the CLI for the user. When `mcp__nexus__setup_status` is not among your tools and the user has not installed Nexus, tell them to run this in a terminal, then start a new Codex session and run `$conexus:setup` again. Do not run it yourself.

```
uv tool install conexus --python 3.12
nx self install
```

If `nx` already works in the user's terminal but the nexus tools are missing here, the cause may be different: Codex starts the plugin's servers with its own `PATH`, and if the Codex app does not see your `PATH`, it will not find the directory `nx` lives in (`~/.local/bin` for a `uv tool` install). Do not tell that user to install the CLI. Tell them to run `nx codex install-servers` in a terminal, which writes the servers into `~/.codex/config.toml` with absolute paths, and then to start a new Codex session.

