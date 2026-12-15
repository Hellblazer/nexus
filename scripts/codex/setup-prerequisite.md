## Codex: the CLI has to exist before this skill can run

The nexus server of the Codex plugin is the `nx-mcp-codex` command of the conexus CLI. With no CLI installed that server never starts, the tools below do not exist, and this skill cannot install the CLI for the user. When `mcp__nexus__setup_status` is not among your tools and the user has not installed Nexus, tell them to run this in a terminal, then start a new Codex session and run `$conexus:setup` again. Do not run it yourself.

```
uv tool install conexus --python 3.12
nx self install
```

