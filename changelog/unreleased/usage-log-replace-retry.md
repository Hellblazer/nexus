### Fixed

- The `nx brief` usage log's rotation (`brief.log` to `brief.log.1`) now retries `os.replace` on Windows through `replace_with_retry` when a scanner or indexer holds the fresh `.1` file. The append swallows every error, so the refused rotation was a silent no-rotation; seen as `test_a_full_file_rotates_to_dot_one_and_the_new_line_is_recorded` failing in Windows rehearsal run 46867197156. The retry budget is about 0.75 s (the hook runs inside SessionStart); the never-raise contract is unchanged.
