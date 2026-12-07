---
name: conexus-plugin-authoring
description: Use when creating, editing or retiring a skill of the conexus plugin in the nexus repository, or checking one before committing, and you need the repository's own structure checks, registry and routing steps.
effort: low
---

# Authoring a conexus Plugin Skill (nexus repository)

The generic method (frontmatter, skill types, cross-references, promoting a memory file) is the shipped `/conexus:writing-nx-skills`
skill. This skill holds the steps that only work in a nexus checkout, which the shipped one cannot name: the structure test, the
registry, the routing table and the SessionStart text.

## Skill types and what the structure test requires

**Agent-delegating skills** (the majority) invoke an agent through the Agent tool. CI-enforced required sections
(`tests/test_plugin_structure.py` fails without them):
- an **Agent Invocation** heading (or a **Relay Template** heading), cross-referencing `RELAY_TEMPLATE.md`
- `## Success Criteria`
- `## Agent-Specific PRODUCE` (the T1/T2/T3 outputs)
- a mention of `scratch` (the T1 acknowledgment)

Also expected: `## When This Skill Activates`. A hybrid skill that does direct work and also dispatches agents is agent-delegating and
needs all four.

**Standalone skills** are the names in `_STANDALONE_SKILLS` (`tests/test_plugin_structure.py:35`, in
[tests/test_plugin_structure.py](https://github.com/Hellblazer/nexus/blob/main/tests/test_plugin_structure.py)); the set is longer than
a handful (it includes nexus, serena-code-nav, cli-controller, brainstorming-gate, orchestration and others), so read it there.
`## When This Skill Activates` is expected, and no test checks it. `## Success Criteria` is optional for a pure reference.

**Discipline skills** (brainstorming-gate) carry a `<HARD-GATE>` block and a red flags list (brainstorming-gate has no rationalization table).

Agent-delegating skills cross-reference the one relay template and never inline it:
```markdown
## Agent Invocation

Use the Agent tool with standardized relay format.
See [${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md) for required fields and examples.
```

## Registry integration

After creating a skill, update [conexus/registry.yaml](https://github.com/Hellblazer/nexus/blob/main/conexus/registry.yaml):
- Agent-delegating: under `agents:` (model, slash_command and triggers, plus `skill` where the agent has one, and an entry in `model_summary`)
- Standalone: under `standalone_skills:` with tools and triggers
- RDR: under `rdr_skills:` with slash_command and triggers
- If the slash command differs from the skill name: add to `naming_aliases`

## Routing a new skill

Add it to [conexus/skills/orchestration/reference.md](https://github.com/Hellblazer/nexus/blob/main/conexus/skills/orchestration/reference.md)
§ Skill Routing so it is discoverable. The SessionStart text (`GUIDANCE_IMPERATIVE` in
[src/nexus/session_start_guidance.py](https://github.com/Hellblazer/nexus/blob/main/src/nexus/session_start_guidance.py), PyPI wheel) names
only the situations and the handful of skills and agents that answer them; it is not a menu. Add a skill there only when it answers a
situation the imperative already lists, and mind its byte budget
([tests/test_session_start_guidance.py](https://github.com/Hellblazer/nexus/blob/main/tests/test_session_start_guidance.py),
[tests/hooks/test_session_start_combined_budget.py](https://github.com/Hellblazer/nexus/blob/main/tests/hooks/test_session_start_combined_budget.py)).
Wrapper skills that only dispatch an agent the model already dispatches directly do not earn a place: the six that did (code-review,
debugging, development, test-validation, query, using-nx-skills) were retired with zero model loads in 30 days.

## Quality checklist

**CI-enforced (tests break):**
- [ ] Frontmatter has `name`, `description` and `effort`, only these three fields
- [ ] Description starts with "Use when"
- [ ] Description has none of the CI-checked keywords: `Triggers:`, `user says`, `workflow`, `process:` (the literal `BAD_KEYWORDS` list in
  `test_every_skill_frontmatter_is_valid`; don't over-scrub prose that merely mentions a step count)
- [ ] No YAML comments in frontmatter
- [ ] Agent-delegating: an **Agent Invocation** heading (or Relay Template heading), an `## Agent-Specific PRODUCE` section, and `scratch`
  mentioned somewhere
- [ ] A `## Success Criteria` section
- [ ] All `../../resources/agent-shared/` cross-references resolve to existing files

**Convention (not CI-enforced, expected):**
- [ ] `effort` matches the skill type (low = reference, medium = workflow, high = analysis)
- [ ] Added to [conexus/registry.yaml](https://github.com/Hellblazer/nexus/blob/main/conexus/registry.yaml) (including `model_summary` for agent skills)
- [ ] Named in the orchestration skill's `reference.md` § Skill Routing

## Verify before committing

From the checkout, [tests/test_plugin_structure.py](https://github.com/Hellblazer/nexus/blob/main/tests/test_plugin_structure.py)
checks structure; run it for the skill you touched:
```bash
uv run pytest tests/test_plugin_structure.py -k "skill_name" -v
```
For behavioural testing follow the shipped skill's TDD-for-documentation method: pressure scenarios, a baseline without the skill, then
compliance with it. A shipped skill also keeps inside its context budget (`tests/fixtures/context-budgets.txt`,
`python3 scripts/context_budgets.py check`).
