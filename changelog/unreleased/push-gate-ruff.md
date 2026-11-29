### Added

- **The push gate runs ruff on the `src/` Python files a push changes (Sam, 2026-11-28).** `scripts/push_check_gate.py` gains a `ruff` check that lints the changed `src/**/*.py` files with the ruff version `.github/workflows/ci.yml` pins and the pushed `[tool.ruff]` config, and refuses on any finding or on a ruff crash; `--skip-ruff '<reason>'` overrides it on the record. The develop red on `608cd7f0fe` was a `PLC0415` only CI's ruff job caught.
