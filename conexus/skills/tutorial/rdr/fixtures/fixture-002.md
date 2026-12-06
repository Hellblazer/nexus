---
title: "Where greet reads its greeting from (fixture)"
id: RDR-002
type: Feature
status: draft
priority: medium
author: tutorial fixture
reviewed-by: self
created: 2026-12-06
accepted_date:
related_issues: []
---

# RDR-002: Where greet reads its greeting from (fixture)

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.

## Problem Statement

`greet` prints a fixed greeting. A team that wants its own wording has to edit the program. The decision is where `greet` should read its greeting from: a file the user keeps, or an environment variable.

### Enumerated gaps to close

#### Gap 1: The greeting cannot be changed without editing the program

A user who wants a different greeting has no way to set one. The fix is to read the greeting from outside the program, and the open question is from where.

## Context

### Background

`greet` is a small command-line program in the practice repository. It builds one greeting for a name it is given and prints it. Two users have asked to set their own greeting text.

### Technical Environment

`greet` is a single Python 3 script with no dependencies. It runs on a developer laptop from a shell. It ships beside one vendored helper, `vendor/split_lines`, which splits text into lines and is not changed by this decision.

## Research Findings

### Investigation

Read `greet` and the vendored helper. The program has one function that builds the greeting and one line that prints it. Reading a file or an environment variable would each be a change of a few lines in that one function. Neither has been tried yet.

### Key Discoveries

- **✅ Documented** (source reading) — `greet` builds its greeting in one function, so the change is local to that function.
  *Source: the `greet` program in the practice repository*

### Critical Assumptions

- [ ] Users keep a greeting file in a known place — **Status**: Unverified
  — **Method**: Docs Only

**Method definitions**:

- **Spike**: behavior verified by running code.
- **Docs Only**: based on reading alone (insufficient for a load-bearing assumption).

## Proposed Solution

### Approach

Read the greeting from a file. The file is a plain text file with the greeting on its first line. When the file is missing, `greet` falls back to its built-in greeting.

### Technical Design

`greet` opens the greeting file named by its first argument, reads the first line, and prints it. `greet` cuts every greeting at 40 characters so a long line cannot wrap on a narrow terminal. A missing or empty file selects the built-in greeting, and `greet` prints no error.

## Alternatives Considered

### Alternative 1: Read the greeting from an environment variable

**Description**: `greet` reads the variable `GREETING` and prints it.

**Pros**:

- No file to keep and no path to find.
- One line of code.

**Cons**:

- A greeting set in one shell does not follow the user to another.
- A long greeting is awkward to type.

**Reason for rejection**: The greeting is text the user wants to keep, and a file keeps it.

## Trade-offs

### Consequences

A file gives users a place to keep a greeting that lasts. It adds one thing for `greet` to look for, and one way for the greeting to be missing.

### Risks and Mitigations

- **Risk**: The greeting file is missing.
  **Mitigation**: `greet` falls back to the built-in greeting.

### Failure Modes

A file with only blank lines reads as empty, and `greet` prints the built-in greeting. The user sees the old text and may not know why.

## Implementation Plan

### Prerequisites

- [ ] The greeting file format is agreed: first line only.

### Step 1: Read the greeting from a file

Change the greeting function to read the first line of the file named by the first argument, and keep the built-in greeting as the fallback. `greet` cuts every greeting at 40 characters, then prints it. Add a test with a long line and a missing file.

## Test Plan

- **Scenario**: A greeting file with a short first line — **Verify**: `greet` prints that line.
- **Scenario**: A missing file — **Verify**: `greet` prints the built-in greeting.

## Finalization Gate

### Contradiction Check

No contradictions found between research findings, design principles, and proposed solution.

### Assumption Verification

The one load-bearing assumption, that users keep a greeting file, rests on reading alone. It will be checked with two users before the change ships.

### Scope Verification

The Step 1 change and its test are in scope and run during implementation.

### Proportionality

The document is sized for a change of a few lines.

## Revision History

- Drafted. This is a fixture copy of the toy decision, with the limit stated one way.
