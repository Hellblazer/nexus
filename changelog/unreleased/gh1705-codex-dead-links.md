### Fixed

- **The Codex plugin's shared relay template and three sibling files no longer link to an `agents/developer.md` that the Codex package does not ship.** The link now points to `skills/developer/SKILL.md`, and a test fails the build when any relative Markdown link in a Codex package does not resolve inside it (GH-1705).
