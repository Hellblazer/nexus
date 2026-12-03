# Desktop surface checks

Maintainer checks for the Claude Desktop surfaces described in [Desktop deployment](../desktop-deployment.md). The user guide holds install, update and uninstall; this page holds what a maintainer runs after a change.

## Plugin hook gate

`tests/e2e/hook-surface-shakeout` is the plugin-hook gate. It replaces an earlier sandbox upgrade shakeout that walked an old conexus through hook install, upgrade, drift detection and `nx hooks update`.

## Cowork bidirectional sentinel (manual)

The host-side substrate round-trip is regression-tested by `tests/test_cowork_sdk_bridge.py` (a `memory_put` is visible to a later `memory_get` against the same T2, both directions). The cross-process SDK bridge itself can only be confirmed by hand, because it needs a running Claude Desktop and a Cowork session. Run this recipe after any change to the storage substrate, the SDK transport wiring, or the MCP server entry points:

1. **Host writes, VM reads.** In the host CLI (or host Claude Code):
   ```bash
   nx memory put -p _cowork_test -t host-to-vm "sentinel from host $(date +%s)"
   ```
   Open a Cowork session on the same host and ask it to call `memory_get` for `project="_cowork_test", title="host-to-vm"`. It must return the sentinel payload.

2. **VM writes, host reads.** In the Cowork session, ask it to call `memory_put` with `project="_cowork_test", title="vm-to-host", content="sentinel from vm"`. Back on the host:
   ```bash
   nx memory get -p _cowork_test -t vm-to-host    # must show "sentinel from vm"
   ```

3. **Cleanup.**
   ```bash
   nx memory delete -p _cowork_test -t host-to-vm
   nx memory delete -p _cowork_test -t vm-to-host
   ```

Both directions resolving the sentinel confirms the bridge shares one T2 with the host. A failure on step 1 points at the SDK transport (the VM never reached the host service); a failure on step 2 points at write-attribution or a stale read in the shared substrate. Start with `nx daemon service status`, then `nx memory list -p _cowork_test`.

## Validation of the Desktop surface

No automated or manual end-to-end check of the Desktop surface exists. A new check has to start from what a first run does today, which is nothing beyond `nx init` having provisioned the service.

## The embedding-mode error

The error a GUI-launched `.mcpb` raises when it resolves a local embedder against Voyage-registered collections is `this install's current query-side embedding mode (<mode>) cannot serve N of the targeted collection(s)`. It is a named error that reaches the chat text; no log search is needed. A log search for `collection_dimension_mismatch_skipped` or `search_all_collections_dimension_skipped` finds nothing on a service-backed install, because those events belonged to the retired Chroma-era test doubles. The user-facing remedies are in the [failure modes](../desktop-deployment.md#failure-modes) section.
