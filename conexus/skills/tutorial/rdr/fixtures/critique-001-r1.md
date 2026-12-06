# Fixture critique, round 1, for RDR 001

This is a fixture. No critic ran for it. The tutorial ships it so that the free path can show how a gate reads a critique. It is not a judgement of your draft.

## Critique Summary

The draft states `greet`'s greeting limit two ways, and the two statements disagree. One assumption rests on reading alone. The rest of the draft holds together.

## Critical Issues

### Issue: The draft states the greeting limit two ways
- **Location**: Proposed Solution / Technical Design and Implementation Plan / Step 1
- **Problem**: The Technical Design says `greet` cuts every greeting at 40 characters. The Implementation Plan says it cuts at 80. The two cannot both hold, and the Finalization Gate's Contradiction Check says there is none.
- **Impact**: A builder who follows the plan writes code that contradicts the design, and the test the plan asks for passes against one of the two numbers only.
- **Recommendation**: Read the limit from `greet`'s own source, state it once, and make the other site cite it.
- **Sites**: Technical Design, line 72: "cuts every greeting at 40 characters"; Implementation Plan, line 115: "cuts every greeting at 80 characters"
- **Ship-blocker**: yes
- **Class**: BLOCKS-PLANNING

## Significant Issues

### Issue: The one load-bearing assumption rests on reading alone
- **Location**: Research Findings / Critical Assumptions
- **Problem**: That users keep a greeting file in a known place is marked Docs Only, and no user has been asked.
- **Impact**: If users do not keep a file, the chosen design adds a step nobody takes.
- **Recommendation**: Ask two users before the change ships, or record that the assumption is accepted.
- **Ship-blocker**: no
- **Class**: DISCOVER-AT-IMPLEMENTATION

## Verdict

- **outcome**: blocked
- **critical_count**: 1
- **significant_count**: 1
- **ship_blockers**: 1
