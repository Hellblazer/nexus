### Changed

- **A red pytest-gate run now reports the storage-touch value.** The ratchet printed its value line only after every earlier step passed, so a red run left it unreported. A new `--red-run` step runs only when the verdict step failed, prints `storage_touch value=` when every shard uploaded its report (a red shard now uploads too) or `storage_touch_partial value=` as a lower bound when one did not, writes no history, and cannot fail the job. The ratchet still fails only past the alarm line, in the gate step.
