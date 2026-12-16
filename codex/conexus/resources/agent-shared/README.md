# Shared Agent Resources

This directory contains shared resources used across multiple agents.

## Files

- **CONTEXT_PROTOCOL.md**: Standard context exchange protocol for agent relays, context recovery, and knowledge management. All agents should reference this for consistent behavior.
- **RELAY_TEMPLATE.md**: Canonical relay format with full template, extended template, and optional fields reference. Used by skills and the main conversation when dispatching agents. Agents themselves do not construct relays (orchestration stays with the caller by convention; nested Agent dispatch is technically supported and ledgered) — they output "Recommended Next Step" blocks that the caller uses to construct the next dispatch.
- **ERROR_HANDLING.md**: T1/T2/T3 error patterns, TTL guard documentation, common failure modes and recovery steps.
- **MAINTENANCE.md**: Agent maintenance procedures, consistency checks, and guidance on adding new agents.

## Usage Pattern

All 10 agents reference this shared Context Protocol using the form below. `<plugin-root>` in the block stands for the plugin-root variable, spelled exactly as [skills/developer/SKILL.md](../../skills/developer/SKILL.md) spells it on its "This agent follows the Shared Context Protocol" line (copy that line's link target). This file is opened with `Read`, which does not substitute the variable, so it is not written out here.

```markdown
## Context Protocol

This agent follows the [Shared Context Protocol](<plugin-root>/resources/agent-shared/CONTEXT_PROTOCOL.md).

### Agent-Specific PRODUCE
- [Agent-specific artifacts this agent produces]
```

This directory moved out of `agents/` to [`conexus/resources/agent-shared/`](https://github.com/Hellblazer/nexus/tree/main/conexus/resources/agent-shared) at
an earlier release — as a subdirectory of `agents/`, it and its five reference
documents were listed as dispatchable `conexus:_shared:*` entries alongside
the real agents, with no way to invoke them meaningfully.

This approach reduces maintenance burden and ensures consistency across all agents.

## Error Handling

See [ERROR_HANDLING.md](./ERROR_HANDLING.md) for common error handling patterns.

## Maintenance

See [MAINTENANCE.md](./MAINTENANCE.md) for agent maintenance procedures, consistency checks, and guidance on adding new agents.
