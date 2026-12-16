# Codex hook schemas

Copies of `codex-rs/hooks/schema/generated/*.json` at openai/codex tag `rust-v0.177.4` (re-serialized with sorted keys).
`tests/test_codex_hook_adapter.py` validates every adapter response against the `*.command.output.schema.json` of its event,
and the hook payload fixtures against the `*.command.input.schema.json`. The schemas cannot express the parser's semantic rules
(`codex-rs/hooks/src/engine/output_parser.rs`), so the same test file ports those rules; `tests/test_codex_hook_parser_live.py`
runs the real Codex binary against them. Update all three together when the Codex floor moves.
