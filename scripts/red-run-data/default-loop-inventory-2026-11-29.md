# Default-loop census, pin and ledger inventory (RDR-258 Phase 0 step 4)

Written 2026-11-29 for nexus-2jomg.1, on the amendment of T2 `nexus/sam-ruling-process-fixes-2026-11-29` (ruling 6); round 2 after the two reviews of fc86875ecc. No test has moved. Each batch that moves tests into the class_a report job is Sam's decision (Phase 1 step 7).

## Population

- **census**: every test that carries `pytest.mark.census`, on the test, its class or its file (`pytest -m census --collect-only` at develop d648d81369: 293 test cases, 130 test functions in 16 files; a grep for the marker finds a 17th file, `tests/scripts/test_meta_tests.py`, which only quotes it inside fixture strings).
- **red**: every named pytest test that `scripts/red_run_report.py` labels accounting by a rule other than the job name (`accounting:meta-msg`, `meta-file`, `fix-table-edit`) on the committed extraction `scripts/red-run-data/red-run-extraction-2026-09-23_2026-11-23.jsonl.gz` (sha256 fea0c1e4c83f4845c079e4b934a16f6191baa41263f699a686ef98899c7379ed; the red rows were derived from that file). Any venue: default-loop shards, the Windows set, the integration and write-seam jobs; the venue column says which. Items labelled accounting only because they ran in a lint-bucket job are in the lint bucket, not here. Parametrized cases are collapsed to their function; "reds" is the number of distinct red runs naming the function.
- **deleted**: 3 rows name a file or function that no longer exists at d648d81369. They are listed with class "deleted" and counted nowhere else.

## Classes

The class is the one test of RDR-258 element (a), as written: U if the check guards a failure a user can receive, else A. A row is U when its docstring or bead names a user-visible failure its regression produces. That puts the user surface (CLI and MCP registration, the MCP wire schema, dead verbs in release artifacts), the migration and collection-schema checks, the HTTP T2 store contract tests, and the no-automatic-trigger scans (the backup, retire-keys, catalog TTL check and manifest check scans: a regression starts an operation on a user's data) in U. A is repository shape, source scans for internal structure, process and CI text, and the self-tests of a check. The vw594 writer-order tests are A (they read the writer source); three of them (the producer and ordering scans) are marked late batch because they pin a data-integrity order. Sam rules any row he reads the other way.

**P** is not a class. It marks a test that is a product behaviour test, listed because the red label or the marker caught it. Of the 87 red P rows, 76 failed through the storage-touch guard (`StorageTouchError`) or the tenant-leak guard, which Phase 1 step 1 already handles; the other 11 are genuine behaviour reds (timing, a hook, a missing row, a SQL plan, a recorded dispatch, a Windows privilege). Moving a P test into a report job would stop running a behaviour test, so a P row is never a candidate.

## Batch column

- `keeps blocking`: class U or P.
- `candidate`: class A and movable by re-marking `lint` plus `class_a` on the test or its class (on the file only when every test in it is class A). The report job never fails on a finding, so a moved test only warns.
- `candidate; needs a docs-reader EXCLUDED entry`: the test reads docs/, so `scripts/select_docs_reader_tests.py` must also list it in `EXCLUDED`, or `test-docs-readers` and the push gate keep it blocking.
- `not movable by re-mark (Windows set)`: the Windows leg runs with default `addopts` and `--require-passed`, so a `lint` mark would deselect the test there and fail the floor. It moves only with a change to that leg.
- `Phase 1 step 1 / step 3, not step 7`: the check is demoted by that step.
- `late batch`: class A but pins a data-integrity order; propose it after the others.
- `batch 1`: the proposed first batch.
- `deleted`: the file or function is gone.
A test that is re-marked also leaves the pre-push meta-test selection, which runs `(lint or census) and not class_a`.

## Counts

Live rows only (deleted rows excluded). "Candidates" counts class-A rows marked candidate, batch 1 or late batch.

| set | tests (functions) | A | U | P | candidates |
| --- | --- | --- | --- | --- | --- |
| census-marked | 130 | 110 | 19 | 1 | 110 |
| red, any venue | 123 | 27 | 9 | 87 | 21 |
| red, ran in a default-loop shard | 112 | 25 | 9 | 78 | 20 |
| union (both sets once) | 245 | 132 | 25 | 88 | 126 |

## First batch (proposed, Sam decides)

Three checks: the CliRunner output invariant (`tests/test_cli_runner_output_invariant.py`, 27 reds; its three sibling tripwire self-tests of the scan are neither marked nor red, so not rows; they stay blocking in test-lint as the detector's kill-control), the TMPDIR-override scan (`test_every_tmpdir_override_in_the_tests_goes_through_the_helper_or_is_exempt_with_a_reason`, that method only, 20 reds), and the client-version call-site census (`test_every_http_call_site_is_a_sender_or_a_named_non_sender`, 7 reds).

Out of the first batch, with the reason (the figures are from the review of fc86875ecc, T2 nexus/critique-fc86875ecc-nexus-2jomg.1-2026-11-29):
- **The flock allowlist** (`tests/daemon/test_lifecycle_gate.py`, 18 reds): the daemon-lifecycle standing gate; 9 of its 18 reds were fixed in `src/`, so the Phase 0 step 3 hand check of them is not done; it runs on the Windows set, which a re-mark does not move.
- **`tests/test_retire_keys_no_trigger.py`** (15 reds): class U by purpose (nothing may start the operation on its own); 14 of the 15 reds were one false positive in the file this one was split from, since fixed.
- **`tests/test_workflow_run_pipefail_lint.py`** (6 reds): a masked pipe disarmed the one lint-bucket enforcement on 2026-08-23, and a lint on pipefail is what finds that kind of loss. Candidate, not first.

## Inventory

Columns: file (relative to tests/), source (c = census-marked, r = red), cases (collected cases of the function, or distinct red cases), reds (distinct red runs), venue of the reds, class, batch.

| file | test | src | cases | reds | venue | class | batch | what it checks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| catalog/test_collection_scoped_tables_schema_parity.py | test_every_collection_scoped_table_is_registered_or_excluded | r | 1 | 2 | shard | U | keeps blocking | every schema column that holds a collection name is registered for rename re-homing or documented as excluded; a miss lets a rename merge collections |
| catalog/test_fake_catalog_handler_route_census.py | test_every_catalog_handler_route_is_faked_or_excluded | r | 1 | 2 | shard | A | candidate | each Java catalog route has a branch in the test fake or a reasoned exclusion |
| catalog/test_http_catalog_client.py | TestFactorySeam::test_no_production_bypass_of_factory | r | 1 | 2 | shard | A | candidate | no src file constructs HttpCatalogClient outside factory.py |
| catalog/test_recovery_bundle_dchash.py | test_a_bundle_with_only_good_spans_refuses_nothing | r | 1 | 1 | shard | P | keeps blocking | a bundle with only good spans refuses nothing |
| catalog/test_recovery_bundle_dchash.py | test_a_link_with_a_malformed_dchash_span_is_refused_and_the_others_import | r | 1 | 1 | shard | P | keeps blocking | a link with a malformed dchash span is refused and the others import |
| catalog/test_recovery_bundle_dchash.py | test_a_malformed_to_span_is_refused_too_and_names_that_span | r | 1 | 1 | shard | P | keeps blocking | a malformed to span is refused too and names that span |
| catalog/test_recovery_bundle_dchash.py | test_the_imported_log_carries_the_refused_count | r | 1 | 1 | shard | P | keeps blocking | the imported log carries the refused count |
| daemon/test_lifecycle_gate.py | test_flock_acquire_sites_are_allowlisted | r | 1 | 18 | other,shard,windows | A | not movable by re-mark (Windows set) | a flock acquire outside the vetted module list fails (daemon lifecycle standing gate) |
| db/test_http_combined_query_integration.py | test_append_and_import_seams_stamp_collection | r | 1 | 1 | write-seam | P | keeps blocking | append and import seams stamp the collection (engine answered 422) |
| db/test_http_t2_store_parity.py | test_contract_covers_all_store_pairs | c | 1 |  |  | A | candidate | The frozen contract and the live HTTP pair list must enumerate the same nine stores — neither side may drift a store in or out unnoticed. |
| db/test_http_t2_store_parity.py | test_dying_allowlist_has_no_stale_entries | c | 7 |  |  | A | candidate | The allowlist must not outlive the methods it excuses. |
| db/test_http_t2_store_parity.py | test_every_http_method_is_accounted_for | c | 9 |  |  | U | keeps blocking | THE ENUMERATION GATE (nexus-tdkg1.1, after critique). |
| db/test_http_t2_store_parity.py | test_exclusions_are_real_contract_methods | c | 1 |  |  | A | candidate | exclusions are real contract methods |
| db/test_http_t2_store_parity.py | test_http_store_covers_contract | c | 9 |  |  | U | keeps blocking | Every contract public method (minus documented exclusions) exists on the HTTP store — a method the CLI/MCP can call must not vanish in servi |
| db/test_http_t2_store_parity.py | test_http_store_matches_contract_return_shapes | c | 9 |  |  | U | keeps blocking | The HTTP twin's RETURN SHAPE matches the frozen contract (nexus-b8a5a). |
| db/test_http_t2_store_parity.py | test_removing_a_supplemental_method_is_detected | c | 48 |  |  | A | candidate | removing a supplemental method is detected |
| db/test_http_t2_store_parity.py | test_shared_method_param_prefix_matches | c | 9 |  |  | U | keeps blocking | For methods on BOTH the contract and the HTTP store, the HTTP signature's shared parameter prefix must match the contract (HTTP may add trai |
| db/test_http_t2_store_parity.py | test_supplemental_contract_is_not_empty | c | 1 |  |  | A | candidate | supplemental contract is not empty |
| db/test_http_t2_store_parity.py | test_supplemental_is_service_mode_only | c | 9 |  |  | A | candidate | supplemental is service mode only |
| db/test_l9hd8_aspect_sql_service_integration.py | TestRLSIsolation::test_other_tenant_gets_no_matches | r | 1 | 2 | integration | P | keeps blocking | Tenant B operator_filter must return no matches for tenant A's rows. |
| db/test_write_seam_gate_integration.py | test_nul_bytes_sanitized_server_side | r | 1 | 2 | write-seam | P | keeps blocking | the server strips NUL bytes from a stored chunk |
| db/test_write_seam_gate_integration.py | test_on_conflict_idempotency | r | 1 | 2 | write-seam | P | keeps blocking | re-upserting a chash updates the row, no duplicate |
| e2e/benchmark-corpus/test_benchmark_corpus.py | test_snapshot_at_the_pin_matches_the_pinned_count_and_digest | r | 1 | 1 | integration | A | candidate | benchmark corpus snapshot at its pin matches the pinned count and digest (needs git history) |
| hooks/test_hook_launcher_cwd_real_windows.py | TestRealWindows::test_the_walk_finds_the_uv_entries | r | 1 | 17 | windows | A | not movable by re-mark (Windows set) | count pin of the uv hook entries the Windows walk finds |
| hooks/test_session_context.py | TestRunHookResultContract::test_payload_is_accepted_and_ignored | r | 1 | 1 | shard | deleted | deleted | payload is accepted and ignored |
| hooks/test_session_start_combined_budget.py | test_sessionstart_bounded_components_under_budget | r | 1 | 4 | shard,windows | A | not movable by re-mark (Windows set) | the bytes SessionStart injects stay under the combined budget |
| hooks/test_t2_prefix_scan.py | test_get_call_timeout_is_clamped_to_the_remaining_scan_budget | r | 1 | 2 | windows | P | keeps blocking | a degraded /v1/memory/get cannot burn the full scan timeout |
| integration/test_rdr193_reconcile_parity.py | test_a_partial_walk_commit_touches_no_unvisited_row | r | 1 | 1 | integration | P | keeps blocking | a partial reconcile walk touches no row it did not visit |
| integration/test_rdr193_reconcile_parity.py | test_the_hook_leaves_what_the_client_path_left | r | 1 | 1 | integration | P | keeps blocking | the reconcile hook leaves the catalog as the client path did |
| lua_runtime/test_runtime_origin.py | test_no_function_under_src_takes_script_source_except_the_workers_chain | c | 1 |  |  | A | candidate | no function under src takes script source except the workers chain |
| lua_runtime/test_runtime_origin.py | test_only_run_scripts_chain_calls_the_supervisor | c | 1 |  |  | A | candidate | only run scripts chain calls the supervisor |
| lua_runtime/test_runtime_origin.py | test_the_public_names_of_the_package_take_no_source | c | 1 |  |  | A | candidate | The package's exports are the run path a caller sees (run_script, the errors). |
| lua_runtime/test_runtime_origin.py | test_the_scan_sees_a_planted_function_and_a_planted_import | c | 1 |  |  | A | candidate | The guard goes red on the thing it guards against. |
| lua_runtime/test_runtime_origin.py | test_the_supervise_scan_sees_a_planted_wrapper | c | 1 |  |  | A | candidate | A convenience wrapper that hands caller text to supervise goes red. |
| scripts/test_ci_install_ripgrep.py | test_a_checksum_mismatch_is_never_installed_and_apt_is_tried | c | 1 |  |  | A | candidate | a checksum mismatch is never installed and apt is tried |
| scripts/test_ci_install_ripgrep.py | test_an_rg_already_on_path_is_used_and_nothing_is_fetched | c | 1 |  |  | A | candidate | an rg already on path is used and nothing is fetched |
| scripts/test_ci_install_ripgrep.py | test_apt_is_retried_then_the_step_fails_loud | c | 1 |  |  | A | candidate | apt is retried then the step fails loud |
| scripts/test_ci_install_ripgrep.py | test_every_workflow_ripgrep_install_goes_through_the_script | c | 1 |  |  | A | candidate | every workflow ripgrep install goes through the script |
| scripts/test_ci_install_ripgrep.py | test_the_pinned_release_is_installed_when_apt_is_down | c | 1 |  |  | A | candidate | the pinned release is installed when apt is down |
| scripts/test_e2e_python_resolver.py | test_no_host_side_e2e_script_calls_a_bare_python3 | c | 1 |  |  | A | candidate | no host side e2e script calls a bare python3 |
| scripts/test_hook_harness_launcher_form.py | test_a_cli_run_where_the_launcher_found_no_cli_fails | c | 1 |  |  | A | candidate | a cli run where the launcher found no cli fails |
| scripts/test_hook_harness_launcher_form.py | test_a_command_absent_by_nobodys_design_is_not_ok | c | 1 |  |  | A | candidate | There is no "command not found (non-blocking)" branch any more. |
| scripts/test_hook_harness_launcher_form.py | test_a_launcher_entry_and_a_direct_entry_for_one_verb_share_a_label | c | 1 |  |  | A | candidate | a launcher entry and a direct entry for one verb share a label |
| scripts/test_hook_harness_launcher_form.py | test_a_no_cli_run_where_the_launcher_was_silent_fails | c | 1 |  |  | A | candidate | a no cli run where the launcher was silent fails |
| scripts/test_hook_harness_launcher_form.py | test_a_path_without_uv_fails_the_gate_instead_of_passing_it | c | 1 |  |  | A | candidate | a path without uv fails the gate instead of passing it |
| scripts/test_hook_harness_launcher_form.py | test_a_server_launcher_entry_is_labelled_by_its_program | c | 1 |  |  | A | candidate | a server launcher entry is labelled by its program |
| scripts/test_hook_harness_launcher_form.py | test_an_entry_whose_command_cannot_start_is_a_failure | c | 1 |  |  | A | candidate | an entry whose command cannot start is a failure |
| scripts/test_hook_harness_launcher_form.py | test_driven_env_has_uv_alone_an_empty_tools_dir_and_the_cli_first | c | 1 |  |  | A | candidate | driven env has uv alone an empty tools dir and the cli first |
| scripts/test_hook_harness_launcher_form.py | test_fewer_started_than_the_floor_fails_even_with_no_failures | c | 1 |  |  | A | candidate | fewer started than the floor fails even with no failures |
| scripts/test_hook_harness_launcher_form.py | test_one_fired_launcher_entry_marks_only_itself | c | 1 |  |  | A | candidate | one fired launcher entry marks only itself |
| scripts/test_hook_harness_launcher_form.py | test_run_sh_passes_the_negative_control_its_own_floor | c | 1 |  |  | A | candidate | run sh passes the negative control its own floor |
| scripts/test_hook_harness_launcher_form.py | test_run_sh_stages_launch_drops_by_label_and_wraps_the_launcher | c | 1 |  |  | A | candidate | run sh stages launch drops by label and wraps the launcher |
| scripts/test_hook_harness_launcher_form.py | test_server_argv_is_what_the_manifest_runs_with_the_root_substituted | c | 1 |  |  | A | candidate | server argv is what the manifest runs with the root substituted |
| scripts/test_hook_harness_launcher_form.py | test_server_argv_refuses_a_server_that_does_not_go_through_the_launcher | c | 1 |  |  | A | candidate | server argv refuses a server that does not go through the launcher |
| scripts/test_hook_harness_launcher_form.py | test_staging_drops_exactly_the_two_wheel_mutating_entries_and_shims_the_rest | c | 1 |  |  | A | candidate | staging drops exactly the two wheel mutating entries and shims the rest |
| scripts/test_hook_harness_launcher_form.py | test_staging_refuses_when_the_drop_rule_matches_nothing | c | 1 |  |  | A | candidate | staging refuses when the drop rule matches nothing |
| scripts/test_hook_harness_launcher_form.py | test_the_census_gives_each_launcher_entry_its_own_label | c | 1 |  |  | A | candidate | the census gives each launcher entry its own label |
| scripts/test_hook_harness_launcher_form.py | test_the_declared_roster_is_one_row_per_launcher_verb | c | 1 |  |  | A | candidate | the declared roster is one row per launcher verb |
| scripts/test_hook_harness_launcher_form.py | test_the_default_floor_is_the_manifests_command_entry_count | c | 1 |  |  | A | candidate | A floor below the manifest lets entries go unrun; above it fails always. |
| scripts/test_hook_harness_launcher_form.py | test_the_harness_exclusions_and_silent_set_match_real_entries | c | 1 |  |  | A | candidate | A set that matches nothing is the vacuity this census exists to prevent. |
| scripts/test_hook_harness_launcher_form.py | test_the_mcp_override_still_names_the_tee_that_wraps_the_launcher | c | 1 |  |  | A | candidate | the mcp override still names the tee that wraps the launcher |
| scripts/test_hook_harness_launcher_form.py | test_the_tee_child_is_the_launcher_form_of_the_manifest | c | 1 |  |  | A | candidate | the tee child is the launcher form of the manifest |
| scripts/test_hook_harness_launcher_form.py | test_uv_exiting_2_is_still_a_blocking_failure | c | 1 |  |  | A | candidate | uv exiting 2 is still a blocking failure |
| scripts/test_release_skill_fast_lane.py | test_back_merge_and_cherry_pick_mechanics_are_given | c | 1 |  |  | A | candidate | back merge and cherry pick mechanics are given |
| scripts/test_release_skill_fast_lane.py | test_base_tag_machinery_is_checked_not_named_by_version | c | 1 |  |  | A | candidate | base tag machinery is checked not named by version |
| scripts/test_release_skill_fast_lane.py | test_eligibility_verdict_and_non_passes_are_stated | c | 1 |  |  | A | candidate | eligibility verdict and non passes are stated |
| scripts/test_release_skill_fast_lane.py | test_engine_floor_check_precedes_the_pr_and_closes_the_lane | c | 1 |  |  | A | candidate | engine floor check precedes the pr and closes the lane |
| scripts/test_release_skill_fast_lane.py | test_every_named_script_and_e2e_path_exists | c | 1 |  |  | A | candidate | every named script and e2e path exists |
| scripts/test_release_skill_fast_lane.py | test_no_hand_unit_suite_and_the_pr_opens_before_the_battery | c | 1 |  |  | A | candidate | no hand unit suite and the pr opens before the battery |
| scripts/test_release_skill_fast_lane.py | test_publish_uses_the_prebuilt_branch_and_rechecks_the_pr_head | c | 1 |  |  | A | candidate | publish uses the prebuilt branch and rechecks the pr head |
| scripts/test_release_skill_fast_lane.py | test_section_branches_off_the_tag_not_develop | c | 1 |  |  | A | candidate | section branches off the tag not develop |
| scripts/test_release_skill_fast_lane.py | test_section_does_not_name_the_retired_channel | c | 1 |  |  | A | candidate | section does not name the retired channel |
| scripts/test_release_skill_fast_lane.py | test_section_exists_and_is_not_trivial | c | 1 |  |  | A | candidate | section exists and is not trivial |
| scripts/test_release_skill_fast_lane.py | test_section_names_the_machinery | c | 1 |  |  | A | candidate | section names the machinery |
| scripts/test_release_skill_fast_lane.py | test_section_states_the_decisions_of_record | c | 1 |  |  | A | candidate | section states the decisions of record |
| scripts/test_release_skill_fast_lane.py | test_skill_outside_the_section_does_not_point_at_the_retired_channel | c | 1 |  |  | A | candidate | skill outside the section does not point at the retired channel |
| scripts/test_release_skill_fast_lane.py | test_step_11c_stays_in_the_lane | c | 1 |  |  | A | candidate | step 11c stays in the lane |
| scripts/test_release_skill_fast_lane.py | test_the_releaser_is_sam | c | 1 |  |  | A | candidate | the releaser is sam |
| test_bc7ps_routing_uses_live_listing.py | test_routing_modules_never_call_the_bare_listing | r | 1 | 2 | shard | A | candidate | routing modules list collections only through the live-listing helpers |
| test_catalog_ttl_check_no_trigger.py | test_nothing_in_the_repository_names_the_routes_but_the_engine_classes_and_their_tests | r | 1 | 3 | shard | U | keeps blocking | a source scan: only the engine classes and their tests name the check routes (no automatic trigger) |
| test_changelog_validate_precondition_lint.py | test_real_changelog_zero_violations_and_full_allowlist_consumption | r | 1 | 2 | shard | U | keeps blocking | no Liquibase VALIDATE CONSTRAINT without a precondition guard (the failure class that broke engine upgrades) |
| test_chunker_span_text_contract.py | test_note_pieces_windowed_split_has_no_overlap_claim | r | 1 | 1 | shard | P | keeps blocking | note pieces windowed split has no overlap claim |
| test_ci_release_ledger_gate.py | test_fanin_passes_on_main_pr_when_release_ledger_succeeds | r | 1 | 1 | shard | A | candidate | pytest-gate fan-in script passes a main PR when the release ledger gate succeeded (fixture-driven bash) |
| test_ci_release_ledger_gate.py | test_fanin_requires_release_ledger_success_on_main_pr | r | 1 | 1 | shard | A | candidate | the fan-in fails a main PR when the release ledger gate is skipped, failed or cancelled |
| test_ci_release_ledger_gate.py | test_fanin_still_fails_on_genuine_release_ledger_failure_off_main_pr | r | 1 | 1 | shard | A | candidate | the fan-in still fails a develop PR on a real ledger failure |
| test_ci_release_ledger_gate.py | test_fanin_tolerates_release_ledger_skip_off_main_pr | r | 1 | 1 | shard | A | candidate | the fan-in tolerates a skipped ledger gate off a main PR |
| test_cli_registration.py | test_all_command_modules_registered | cr | 1 | 6 | shard | U | keeps blocking | every command module in commands/ is registered in cli.py |
| test_cli_registration.py | test_catalog_mcp_tools_registered | c | 1 |  |  | U | keeps blocking | every expected MCP tool is registered on the catalog server |
| test_cli_registration.py | test_cli_import_enables_line_buffered_stdio | c | 1 |  |  | P | keeps blocking | importing the CLI line-buffers stdout (issue 370) |
| test_cli_registration.py | test_mcp_hooks_registered | c | 1 |  |  | U | keeps blocking | post-store hooks sit in their declared chains after install_default_hooks |
| test_cli_registration.py | test_nexus_mcp_tools_registered | c | 1 |  |  | U | keeps blocking | every expected MCP tool is registered on the nexus server |
| test_cli_registration.py | test_taxonomy_subcommands_exist | c | 1 |  |  | U | keeps blocking | the 12 taxonomy subcommands are registered |
| test_cli_runner_output_invariant.py | test_no_json_loads_on_result_output | r | 1 | 27 | shard | A | batch 1 | no test JSON-parses CliRunner result.output (stdout and stderr mixed) |
| test_doctor_cmd.py | TestCheckQuotas::test_local_mode_exits_zero_even_without_cloud | r | 1 | 1 | shard | P | keeps blocking | Local mode (``NX_LOCAL=1``) doesn't need cloud — the limits are reference-only in that context. |
| test_doctor_cmd.py | test_default_sweep_never_sends_the_edge_probe | r | 2 | 1 | shard | P | keeps blocking | default sweep never sends the edge probe |
| test_doctor_index_run_census_rows.py | test_the_default_sweep_on_an_engine_without_the_flags_says_what_is_known | r | 1 | 2 | shard | P | keeps blocking | the default sweep on an engine without the flags says what is known |
| test_doctor_index_run_census_rows.py | test_the_default_sweep_reads_the_three_rows_from_the_routes_without_a_walk | r | 1 | 2 | shard | P | keeps blocking | the default sweep reads the three rows from the routes without a walk |
| test_doctor_index_run_census_rows.py | test_the_default_sweep_with_unanswered_routes_is_not_checked_and_no_walk | r | 1 | 2 | shard | P | keeps blocking | the default sweep with unanswered routes is not checked and no walk |
| test_doctor_one_catalog_walk.py | test_a_default_doctor_run_does_not_walk_the_catalog | r | 1 | 2 | shard | P | keeps blocking | a default doctor run does not walk the catalog |
| test_enrich_aspects_backend_gate.py | test_dry_run_is_not_gated_on_a_backend_and_names_its_cost_basis | r | 1 | 1 | shard | P | keeps blocking | --dry-run makes no LLM call, so a box with no backend can still ask what a run would cost; the cost line says what its figure is. |
| test_enrich_aspects_backend_gate.py | test_explicit_cli_backend_with_claude_on_path_passes_the_gate | r | 1 | 1 | shard | P | keeps blocking | explicit cli backend with claude on path passes the gate |
| test_enrich_aspects_backend_gate.py | test_explicit_cli_backend_with_no_claude_on_path_is_refused | r | 1 | 1 | shard | P | keeps blocking | NX_LLM_BACKEND=cli resolves to "cli" whatever is on PATH, so the real resolver passed this gate and every document then failed at  |
| test_enrich_aspects_backend_gate.py | test_no_llm_backend_stops_before_extracting_and_exits_nonzero | r | 1 | 1 | shard | P | keeps blocking | no llm backend stops before extracting and exits nonzero |
| test_enrich_aspects_identity_key.py | test_gap_fill_selects_the_title_only_notes_without_rows | r | 1 | 1 | shard | P | keeps blocking | gap fill selects the title only notes without rows |
| test_enrich_aspects_identity_key.py | test_missing_reports_exactly_what_the_gap_fill_would_dispatch | r | 1 | 1 | shard | P | keeps blocking | missing reports exactly what the gap fill would dispatch |
| test_enrich_aspects_identity_key.py | test_the_extraction_verb_refuses_the_same_unknown_collection | r | 1 | 1 | shard | P | keeps blocking | the extraction verb refuses the same unknown collection |
| test_hooks.py | TestGuidanceByteBudgetIntegration::test_session_start_output_under_byte_budget_with_imperative_first | r | 1 | 3 | shard | A | candidate | the session-start output stays under its byte budget |
| test_hooks.py | TestGuidanceByteBudgetIntegration::test_session_start_output_with_stale_note_under_honest_budget | r | 1 | 3 | shard | A | candidate | the session-start output with the stale note stays under its budget |
| test_install_source.py | test_generation_pinned_source_does_not_claim_the_pin_sticks | r | 1 | 3 | windows | P | keeps blocking | a pinned install source does not claim the pin sticks (Windows symlink privilege missing) |
| test_install_source.py | test_generation_unpinned_source_upgrades_normally | r | 1 | 3 | windows | P | keeps blocking | an unpinned install source upgrades normally (Windows symlink privilege missing) |
| test_kmo9h_catalog_gate_census.py | test_is_initialized_census_is_closed | c | 1 |  |  | A | candidate | is initialized census is closed |
| test_kmo9h_catalog_gate_census.py | test_raw_catalog_construction_census_is_closed | c | 1 |  |  | A | candidate | raw catalog construction census is closed |
| test_livec_census_sql.py | test_livec_census_manifest_probe_is_an_index_condition_under_rls | r | 1 | 1 | shard | P | keeps blocking | the live(c) census SQL reaches its chash index as an Index Cond under RLS |
| test_llm_backend.py | TestClaudeDispatchFront::test_a_tool_grant_without_claude_says_which_operator_needs_it | r | 1 | 4 | shard | P | keeps blocking | a tool grant without claude says which operator needs it |
| test_llm_backend.py | TestClaudeDispatchFront::test_tool_grant_still_spawns_the_cli_under_an_api_setting | r | 1 | 4 | shard | P | keeps blocking | tool grant still spawns the cli under an api setting |
| test_llm_backend.py | TestProbeSites::test_all_five_call_sites_exist | r | 1 | 3 | shard | A | candidate | count pin of the five backend-probe call sites |
| test_llm_backend_cli_identity.py | test_cli_path_is_byte_identical_to_the_pre_move_recording | r | 1 | 2 | shard | P | keeps blocking | the CLI dispatch path replays the pre-move recording byte for byte |
| test_manifest_check_no_trigger.py | test_nothing_in_the_repository_names_the_routes_but_the_engine_classes_and_their_tests | r | 1 | 3 | shard | U | keeps blocking | a source scan: only the engine classes and their tests name the check routes (no automatic trigger) |
| test_mcp_knowledge_scope.py | test_per_id_routing_to_the_bare_name_still_fans_out | r | 1 | 2 | shard | P | keeps blocking | A list aligned 1:1 with ids routes per id; "knowledge" as one of those targets must mean the whole scope, not the placeholder. |
| test_mcp_knowledge_scope.py | test_store_get_many_with_the_default_hydrates_across_collections | r | 1 | 2 | shard | P | keeps blocking | store get many with the default hydrates across collections |
| test_mcp_server.py | test_query_corpus_routing_matches_search | r | 1 | 1 | shard | P | keeps blocking | ``query()`` must resolve a corpus argument identically to ``search()`` -- via the shared ``_resolve_corpus_target`` helper, not a  |
| test_mcp_wire_snapshot.py | test_live_registries_match_committed_snapshot | r | 1 | 4 | shard | U | keeps blocking | the MCP wire schema of both servers equals the committed snapshot |
| test_mode_declarations_are_explicit.py | test_mode_declarations_census_skips_loud_under_real_pytest_split_shard | r | 1 | 4 | shard | A | Phase 1 step 3, not step 7 | the mode census skips loudly under a real pytest-split shard |
| test_mode_declarations_are_explicit.py | test_mode_lint_exclude_nodeids_all_resolve | r | 1 | 4 | shard | A | Phase 1 step 3, not step 7 | every excluded node id in the mode lint still names a test |
| test_mode_string_site_census.py | test_every_mode_string_site_is_on_the_reviewed_list | r | 1 | 5 | shard | A | candidate | census of client sites that decide from the engine mode string equals the reviewed list |
| test_nx_backup_pin.py | test_a_planted_caller_is_found | c | 28 |  |  | U | keeps blocking | a planted caller is found |
| test_nx_backup_pin.py | test_nothing_but_the_cli_verb_reaches_the_backup_entry_point | cr | 1 | 1 | shard | U | keeps blocking | a source scan: nothing but the nx backup verb calls the backup entry point |
| test_nx_backup_pin.py | test_text_that_only_suggests_the_verb_is_not_a_caller | c | 9 |  |  | U | keeps blocking | text that only suggests the verb is not a caller |
| test_nx_backup_pin.py | test_the_files_the_scan_trusts_still_exist | c | 1 |  |  | U | keeps blocking | the files the scan trusts still exist |
| test_pdf_skipped_record_doctor.py | test_the_sweep_completes_when_get_pdf_config_raises_a_runtime_error | r | 1 | 2 | shard | P | keeps blocking | the sweep completes when get pdf config raises a runtime error |
| test_pdf_skipped_record_doctor.py | test_the_sweep_survives_a_corrupt_record | r | 12 | 2 | shard | P | keeps blocking | the sweep survives a corrupt record |
| test_pdf_stack_entry_points.py | test_index_repo_exits_69_over_held_pdfs_and_names_the_command | r | 1 | 3 | shard | P | keeps blocking | index repo exits 69 over held pdfs and names the command |
| test_pdf_stack_entry_points.py | test_index_repo_without_held_pdfs_is_unchanged | r | 1 | 3 | shard | P | keeps blocking | index repo without held pdfs is unchanged |
| test_pipeline_stages.py | test_streaming_metadata_has_all_batch_fields | r | 1 | 1 | shard | P | keeps blocking | streamed batch metadata carries every batch field |
| test_quarantine_nightly_workflow.py | test_a_dispatch_checks_out_the_branch_it_was_dispatched_on_and_later_jobs_the_same_revision | c | 1 |  |  | A | candidate | a dispatch checks out the branch it was dispatched on and later jobs the same revision |
| test_quarantine_nightly_workflow.py | test_an_empty_registry_builds_nothing_and_starts_no_job_after_the_first | c | 1 |  |  | A | candidate | an empty registry builds nothing and starts no job after the first |
| test_quarantine_nightly_workflow.py | test_an_entry_under_tests_integration_can_run_on_the_pytest_pass | c | 1 |  |  | A | candidate | The pass clears addopts (so `integration` is not deselected) and sets the write opt-in ci.yml's integration jobs set. |
| test_quarantine_nightly_workflow.py | test_each_pool_job_probes_its_host_binaries_before_anything_else | c | 1 |  |  | A | candidate | each pool job probes its host binaries before anything else |
| test_quarantine_nightly_workflow.py | test_every_java_pass_goes_through_classify_and_nothing_masks_its_exit | c | 1 |  |  | A | candidate | every java pass goes through classify and nothing masks its exit |
| test_quarantine_nightly_workflow.py | test_every_pytest_pass_goes_through_classify_and_nothing_masks_its_exit | c | 1 |  |  | A | candidate | every pytest pass goes through classify and nothing masks its exit |
| test_quarantine_nightly_workflow.py | test_has_a_concurrency_group_and_read_only_permissions | c | 1 |  |  | A | candidate | has a concurrency group and read only permissions |
| test_quarantine_nightly_workflow.py | test_java_runs_on_the_service_ci_pool_class_with_the_pool_off_fallback | c | 1 |  |  | A | candidate | java runs on the service ci pool class with the pool off fallback |
| test_quarantine_nightly_workflow.py | test_pool_jobs_skip_the_actions_cache_for_home_paths_and_prime_with_persistent_home | c | 1 |  |  | A | candidate | pool jobs skip the actions cache for home paths and prime with persistent home |
| test_quarantine_nightly_workflow.py | test_pytest_runs_on_the_pytest_pool_class_with_the_pool_off_fallback | c | 1 |  |  | A | candidate | pytest runs on the pytest pool class with the pool off fallback |
| test_quarantine_nightly_workflow.py | test_the_java_job_does_not_save_a_partial_maven_cache | c | 1 |  |  | A | candidate | the java job does not save a partial maven cache |
| test_quarantine_nightly_workflow.py | test_the_java_job_names_its_run_like_service_ci | c | 1 |  |  | A | candidate | the java job names its run like service ci |
| test_quarantine_nightly_workflow.py | test_the_jobs_are_the_four_the_design_names | c | 1 |  |  | A | candidate | the jobs are the four the design names |
| test_quarantine_nightly_workflow.py | test_the_light_jobs_are_hosted_and_no_job_names_a_billed_premium_runner | c | 1 |  |  | A | candidate | the light jobs are hosted and no job names a billed premium runner |
| test_quarantine_nightly_workflow.py | test_the_pass_count_is_one_env_var_above_one | c | 1 |  |  | A | candidate | the pass count is one env var above one |
| test_quarantine_nightly_workflow.py | test_the_passes_upload_their_junit_for_the_report | c | 1 |  |  | A | candidate | the passes upload their junit for the report |
| test_quarantine_nightly_workflow.py | test_the_pytest_job_arms_the_engine_substrate | c | 1 |  |  | A | candidate | the pytest job arms the engine substrate |
| test_quarantine_nightly_workflow.py | test_the_report_runs_whatever_the_passes_did_and_demands_every_test_was_examined | c | 1 |  |  | A | candidate | the report runs whatever the passes did and demands every test was examined |
| test_quarantine_nightly_workflow.py | test_the_workflow_never_changes_the_repo | c | 1 |  |  | A | candidate | the workflow never changes the repo |
| test_quarantine_nightly_workflow.py | test_triggers_are_schedule_and_dispatch_only | c | 1 |  |  | A | candidate | triggers are schedule and dispatch only |
| test_query_taxonomy_requests.py | test_query_makes_no_per_topic_requests | r | 1 | 1 | shard | P | keeps blocking | the MCP query tool makes no per-topic taxonomy requests |
| test_query_taxonomy_requests.py | test_query_reads_chunk_counts_from_the_hits_and_makes_no_manifest_read_of_its_own | r | 1 | 1 | shard | P | keeps blocking | query reads chunk counts from the hits, not a manifest read |
| test_rdr147_option1_generation.py | test_a_branch_that_entered_but_merged_nothing_still_skips_generation | r | 1 | 1 | shard | P | keeps blocking | a branch that entered but merged nothing still skips generation |
| test_rdr147_option1_generation.py | test_a_branch_whose_keys_are_not_parallel_to_its_items_fails_the_repair_instead_of_naming_a_short_key_list | r | 1 | 1 | shard | P | keeps blocking | ``_Resolution.keys`` is parallel to ``items`` by construction; if they ever diverge the zip must raise (the repair then reports `` |
| test_rdr147_option1_generation.py | test_a_covered_answer_from_an_entered_join_carries_no_generated_on_join | r | 1 | 1 | shard | P | keeps blocking | a covered answer from an entered join carries no generated on join |
| test_rdr147_option1_generation.py | test_a_join_the_reduction_input_did_not_take_is_not_a_merge_and_still_skips_generation | r | 1 | 1 | shard | P | keeps blocking | a join the reduction input did not take is not a merge and still skips generation |
| test_rdr147_option1_generation.py | test_a_trace_false_option1_answer_is_recorded_as_an_answer_not_a_non_answer | r | 1 | 1 | shard | P | keeps blocking | a trace false option1 answer is recorded as an answer not a non answer |
| test_rdr147_option1_generation.py | test_a_traced_option1_answer_row_is_recorded_with_the_notice_and_classed_an_answer | r | 1 | 1 | shard | P | keeps blocking | a traced option1 answer row is recorded with the notice and classed an answer |
| test_rdr147_option1_generation.py | test_an_entered_join_with_an_uncovered_final_ledger_generates_and_the_ledger_is_left_as_the_recheck_found_it | r | 1 | 1 | shard | P | keeps blocking | an entered join with an uncovered final ledger generates and the ledger is left as the recheck found it |
| test_rdr147_option1_generation.py | test_joined_keys_are_those_of_the_merged_items_not_of_every_resolved_key | r | 1 | 1 | shard | P | keeps blocking | joined keys are those of the merged items not of every resolved key |
| test_rdr147_option1_generation.py | test_nx_answer_a_covered_entered_join_carries_the_notice_without_the_unconfirmed_clause_and_grows_as_before | r | 1 | 1 | shard | P | keeps blocking | Every answer from a run that merged a join says so; the clause is for an uncovered ledger only. |
| test_rdr147_option1_generation.py | test_nx_answer_a_partial_answer_from_a_merged_join_opens_with_the_join_line_then_the_insufficient_evidence_notice | r | 1 | 1 | shard | P | keeps blocking | nx answer a partial answer from a merged join opens with the join line then the insufficient evidence notice |
| test_rdr147_option1_generation.py | test_nx_answer_a_run_with_no_merged_join_carries_no_notice | r | 2 | 1 | shard | P | keeps blocking | nx answer a run with no merged join carries no notice |
| test_rdr147_option1_generation.py | test_nx_answer_option1_whose_generation_returns_nothing_is_a_failure_with_no_notice | r | 1 | 1 | shard | P | keeps blocking | nx answer option1 whose generation returns nothing is a failure with no notice |
| test_rdr147_option1_generation.py | test_nx_answer_returns_the_answer_with_the_notice_and_does_not_grow_it | r | 1 | 1 | shard | P | keeps blocking | nx answer returns the answer with the notice and does not grow it |
| test_rdr147_option1_generation.py | test_nx_answer_text_mode_opens_with_the_notice | r | 1 | 1 | shard | P | keeps blocking | nx answer text mode opens with the notice |
| test_rdr147_option1_generation.py | test_one_record_named_by_two_anchors_is_one_record_in_the_notice | r | 1 | 1 | shard | P | keeps blocking | one record named by two anchors is one record in the notice |
| test_rdr147_option1_generation.py | test_the_branch_did_not_enter_so_an_uncovered_ledger_still_skips_generation | r | 1 | 1 | shard | P | keeps blocking | the branch did not enter so an uncovered ledger still skips generation |
| test_rdr147_option1_generation.py | test_the_run_summary_of_an_option1_run_records_skip_generation_false | r | 1 | 1 | shard | P | keeps blocking | the run summary of an option1 run records skip generation false |
| test_rdr147_option1_generation.py | test_the_wire_carries_generated_on_join_true_and_the_merged_keys | r | 1 | 1 | shard | P | keeps blocking | the wire carries generated on join true and the merged keys |
| test_rdr147_option1_generation.py | test_two_merged_items_of_one_key_name_the_key_once | r | 1 | 1 | shard | P | keeps blocking | two merged items of one key name the key once |
| test_rdr229_p29_norow.py | TestTheSharedHelper::test_an_unresolvable_service_endpoint_is_unreadable_too | r | 1 | 1 | shard | P | keeps blocking | A box with no resolvable service (Windows CI, a hook before the engine is up) raises ServiceEndpointUnresolvableError, a sibling o |
| test_rdr250_pool_filter_log.py | test_a_call_that_cannot_be_described_leaves_the_verdict_where_it_was | r | 1 | 1 | shard | P | keeps blocking | a call that cannot be described leaves the verdict where it was |
| test_rdr250_pool_filter_log.py | test_a_model_supplied_usage_or_runner_key_is_replaced_by_the_runners_own | r | 1 | 1 | shard | P | keeps blocking | a model supplied usage or runner key is replaced by the runners own |
| test_rdr250_pool_filter_log.py | test_a_raised_call_is_logged_with_its_error_class_and_no_reply_hash | r | 1 | 1 | shard | P | keeps blocking | a raised call is logged with its error class and no reply hash |
| test_rdr250_pool_filter_log.py | test_a_record_the_ledger_would_not_accept_is_counted_never_logged_by_its_id_and_never_a_reject_or_an_empty | r | 8 | 1 | shard | P | keeps blocking | a record the ledger would not accept is counted never logged by its id and never a reject or an empty |
| test_rdr250_pool_filter_log.py | test_a_refused_unparsed_or_timed_out_call_names_its_cause_in_the_log_and_the_reason | r | 2 | 1 | shard | P | keeps blocking | The usage the runner recorded for the step rides on the exception, so a failed call still shows what it cost. |
| test_rdr250_pool_filter_log.py | test_a_reply_whose_call_reported_no_usage_has_null_token_counts | r | 1 | 1 | shard | P | keeps blocking | a reply whose call reported no usage has null token counts |
| test_rdr250_pool_filter_log.py | test_a_supports_record_beside_a_ghost_keeps_only_the_matched_pair_and_counts_the_ghost | r | 1 | 1 | shard | P | keeps blocking | a supports record beside a ghost keeps only the matched pair and counts the ghost |
| test_rdr250_pool_filter_log.py | test_identical_evidence_hashes_the_same_whatever_the_call_cost_or_ok | r | 1 | 1 | shard | P | keeps blocking | identical evidence hashes the same whatever the call cost or ok |
| test_rdr250_pool_filter_log.py | test_the_calls_usage_reaches_the_filter_log_and_no_other_reader_sees_a_difference | r | 1 | 1 | shard | P | keeps blocking | the calls usage reaches the filter log and no other reader sees a difference |
| test_rdr250_pool_filter_log.py | test_the_hashes_are_stable_for_identical_input_and_move_when_the_input_does | r | 1 | 1 | shard | P | keeps blocking | the hashes are stable for identical input and move when the input does |
| test_rdr250_pool_filter_log.py | test_with_the_switch_off_the_runner_attaches_nothing_to_the_reply | r | 1 | 1 | shard | P | keeps blocking | with the switch off the runner attaches nothing to the reply |
| test_rdr250_pool_filter_log.py | test_with_the_switch_off_there_is_no_filter_event_log_or_summary_field | r | 1 | 1 | shard | P | keeps blocking | with the switch off there is no filter event log or summary field |
| test_rdr250_pool_filter_log.py | test_with_the_switch_on_each_filter_call_is_one_event_and_one_log_entry_of_hashes_ids_and_a_parse_outcome | r | 1 | 1 | shard | P | keeps blocking | with the switch on each filter call is one event and one log entry of hashes ids and a parse outcome |
| test_rdr250_pool_filter_model.py | test_the_marker_changes_no_verdict | r | 1 | 1 | shard | P | keeps blocking | the marker changes no verdict |
| test_rdr250_pool_filter_model.py | test_the_pool_filters_calls_stay_out_of_the_cost_mean_the_boundarys_calls_are_admitted_on | r | 1 | 1 | shard | P | keeps blocking | The mean the boundary admits its own calls on is the check tier's price after the filter ran, while the filter's cost is still cou |
| test_rdr250_pool_filter_model.py | test_the_tier_kill_switch_sends_the_pool_filter_bare | r | 1 | 1 | shard | P | keeps blocking | the tier kill switch sends the pool filter bare |
| test_rdr250_pool_filter_model.py | test_with_the_switch_off_no_assessment_call_carries_a_model_or_the_marker | r | 1 | 1 | shard | P | keeps blocking | with the switch off no assessment call carries a model or the marker |
| test_rdr250_pool_filter_model.py | test_with_the_switch_on_only_the_pool_filter_calls_carry_the_pool_filter_model | r | 1 | 1 | shard | P | keeps blocking | with the switch on only the pool filter calls carry the pool filter model |
| test_rdr_close_tripwire.py | test_closed_rdrs_have_post_mortems | r | 1 | 2 | shard | A | candidate; needs a docs-reader EXCLUDED entry | every status:closed RDR has a post-mortem (grandfather list aside) |
| test_reference_only_null_content_safety.py | TestMcpRenderNoneContentSafety::test_search_tool_renders_reference_only_row_without_crashing | r | 1 | 1 | shard | P | keeps blocking | mcp/core.py's search-tool per-row snippet render (``r.content[:200]``). |
| test_rehearsal_seed_coverage_lint.py | test_hop_row_dml_changesets_equal_declared_rehearsal_seed_coverage | r | 1 | 1 | shard | deleted | deleted | row-DML changesets of the upgrade hop equal the rehearsal seed coverage (file since removed) |
| test_release_artifact_verb_rot.py | test_no_release_artifact_names_a_dead_verb | r | 1 | 7 | shard | A | batch 2 (Sam 2026-12-11; class corrected from U to the A that check-classes.md already gives it) | no release skill, e2e script or workflow step names an nx verb the live CLI lacks |
| test_retire_keys_no_trigger.py | TestNoAutomaticTrigger::test_nexus_service_and_main_never_invoke_the_operations_or_schedule_them | c | 1 |  |  | U | keeps blocking | nexus service and main never invoke the operations or schedule them |
| test_retire_keys_no_trigger.py | TestNoAutomaticTrigger::test_nothing_in_the_repository_names_the_routes_but_the_verb_the_engine_and_their_tests | cr | 1 | 15 | shard | U | keeps blocking | a source scan: only the verb, the engine and their tests name the retire-keys routes (no automatic trigger) |
| test_retire_keys_no_trigger.py | TestNoAutomaticTrigger::test_only_the_verb_and_the_rung_call_the_client_and_the_rung_never_touches_the_constraints | c | 1 |  |  | U | keeps blocking | only the verb and the rung call the client and the rung never touches the constraints |
| test_retire_keys_no_trigger.py | TestNoAutomaticTrigger::test_the_engines_main_sources_name_the_classes_only_where_they_are_built_and_bound | c | 1 |  |  | U | keeps blocking | the engines main sources name the classes only where they are built and bound |
| test_retire_keys_no_trigger.py | TestNoAutomaticTrigger::test_the_path_listings_hold_only_path_entries | c | 1 |  |  | U | keeps blocking | the path listings hold only path entries |
| test_retire_keys_no_trigger.py | TestNoAutomaticTrigger::test_the_scan_lists_tracked_files_only_never_untracked_or_ignored_ones | c | 1 |  |  | U | keeps blocking | A run's status file named the verb and turned this gate red (RDR-236; again for an ``aff.json`` in the repo root, which no ignore rule cover |
| test_service_mode_cli_real_client.py | test_collection_reembed_cross_model_rejected_service_mode | r | 1 | 1 | shard | deleted | deleted | collection reembed cross model rejected service mode |
| test_storage_touch_guard_report.py | test_an_internal_error_is_counted_and_swallowed | r | 1 | 3 | shard | A | Phase 1 step 1, not step 7 | self-test of the storage-touch guard: an internal error is counted, not raised |
| test_tmp_root.py | TestChildEnvWithTmpdir::test_every_tmpdir_override_in_the_tests_goes_through_the_helper_or_is_exempt_with_a_reason | cr | 1 | 20 | shard | A | batch 1 | every TMPDIR override in tests goes through child_env_with_tmpdir or has a reasoned exemption |
| test_upgrade_auto_single_instance.py | test_a_plain_unattended_upgrade_waits_for_the_holder_and_then_runs | r | 1 | 4 | shard | P | keeps blocking | a plain unattended upgrade waits for the holder and then runs |
| test_upgrade_auto_single_instance.py | test_a_plain_upgrade_with_the_env_refuses_the_walk_and_holds_the_lock | r | 1 | 4 | shard | P | keeps blocking | a plain upgrade with the env refuses the walk and holds the lock |
| test_upgrade_auto_single_instance.py | test_the_same_plain_upgrade_without_the_env_walks_and_takes_no_lock | r | 1 | 4 | shard | P | keeps blocking | the same plain upgrade without the env walks and takes no lock |
| test_upgrade_auto_single_instance.py | test_the_signal_does_not_leak_out_of_a_command | r | 1 | 4 | shard | P | keeps blocking | the signal does not leak out of a command |
| test_vw594_fence_coverage_gate.py | test_allowlist_has_no_stale_entries | c | 1 |  |  | A | candidate | Every allowlist entry must correspond to a fire_batch( site that actually exists right now — a stale entry (function renamed / moved / no lo |
| test_vw594_fence_coverage_gate.py | test_allowlist_is_non_vacuous | c | 1 |  |  | A | candidate | The allowlist itself must not be empty, and every reason must be a specific, non-empty string — a bare catch-all entry would be the exact va |
| test_vw594_fence_coverage_gate.py | test_cross_function_entries_are_the_documented_minimum | c | 1 |  |  | A | candidate | Exactly the two ChunkBatcher flush-grain closures use cross-function coverage (their begin fires from a sibling on_batch_begin callback, not |
| test_vw594_fence_coverage_gate.py | test_cross_function_entries_call_the_owner_write_before_fire_batch | c | 1 |  |  | A | candidate | cross function entries call the owner write before fire batch |
| test_vw594_fence_coverage_gate.py | test_every_deferred_flush_write_carries_no_stamp_and_the_batcher_is_wired_to_the_stamp | c | 1 |  |  | A | candidate | every deferred flush write carries no stamp and the batcher is wired to the stamp |
| test_vw594_fence_coverage_gate.py | test_every_fire_batch_producer_is_fenced | c | 1 |  |  | A | candidate | Every fire_batch( call site under src/nexus/ is accounted for in _ALLOWLIST. |
| test_vw594_fence_coverage_gate.py | test_every_multi_batch_writer_caller_passes_a_content_hash | c | 1 |  |  | A | candidate | every multi batch writer caller passes a content hash |
| test_vw594_fence_coverage_gate.py | test_every_writer_path_stamps_complete_after_its_hooks | c | 1 |  |  | A | candidate | every writer path stamps complete after its hooks |
| test_vw594_fence_coverage_gate.py | test_note_producers_begin_the_fence_in_put_note_before_the_write | c | 1 |  |  | A | late batch | note producers begin the fence in put note before the write |
| test_vw594_fence_coverage_gate.py | test_note_producers_call_put_note | c | 5 |  |  | A | late batch | Each note producer writes its note through ``put_note`` (RDR-223 P2.2 nexus-z0o2p.12, P2.6 nexus-z0o2p.16, P2.7 nexus-z0o2p.17, P2.8 nexus-z |
| test_vw594_fence_coverage_gate.py | test_note_producers_write_before_they_fire | c | 5 |  |  | A | late batch | note producers write before they fire |
| test_vw594_fence_coverage_gate.py | test_owner_write_entries_are_exactly_the_rdr223_cross_function_entries | c | 1 |  |  | A | candidate | The entries checked above are the cross-function entries that are owner-write callers (the ChunkBatcher closures are cross-function by anoth |
| test_vw594_fence_coverage_gate.py | test_owner_write_leg_kill_control_flags_a_fire_batch_ahead_of_the_write | c | 1 |  |  | A | candidate | The scanner passes a write-then-hook body, and flags a hook-then-write body, a body with no write, and an ungated nested-helper call ahead o |
| test_vw594_fence_coverage_gate.py | test_same_function_allowlist_entries_are_proven | c | 1 |  |  | A | candidate | For every allowlist entry claiming SAME-FUNCTION coverage (same_function=True), independently verify via AST that the named function really  |
| test_vw594_fence_coverage_gate.py | test_stamp_path_checker_kill_control_flags_each_defect | c | 1 |  |  | A | candidate | stamp path checker kill control flags each defect |
| test_vw594_fence_coverage_gate.py | test_the_flush_wiring_leg_is_red_when_the_flush_stamps_with_its_write_or_is_not_wired | c | 5 |  |  | A | candidate | the flush wiring leg is red when the flush stamps with its write or is not wired |
| test_vw594_fence_coverage_gate.py | test_the_note_writer_and_the_import_writer_defer_their_stamp_by_construction | c | 1 |  |  | A | candidate | put_note hands the stamp to stamp_note (the write passes stamp=False, which write_note turns into a write_one_request with no content hash), |
| test_vw594_fence_coverage_gate.py | test_the_oversize_writer_passes_the_deferral_through_and_never_stamps_a_deferred_write | c | 1 |  |  | A | candidate | the oversize writer passes the deferral through and never stamps a deferred write |
| test_vw594_fence_coverage_gate.py | test_the_stamp_last_gate_is_red_when_the_real_source_loses_a_stamp_a_deferral_or_the_order | cr | 23 | 4 | shard | A | candidate | mutates the real writer source in memory and requires the stamp-last gate to go red |
| test_vw594_fence_coverage_gate.py | test_the_stamp_last_gate_lists_every_writer_path | c | 1 |  |  | A | candidate | the stamp last gate lists every writer path |
| test_vw594_fence_coverage_gate.py | test_the_streaming_pdf_pipeline_stamps_after_its_post_pass | c | 1 |  |  | A | candidate | The streaming PDF path (the one D2 started from) stamps through ``writer.complete()`` after its metadata post-pass and ``fire_document``; pi |
| test_vw594_fence_coverage_gate.py | test_unfenced_writer_allowlist_entries_are_real_and_reasoned | c | 1 |  |  | A | candidate | unfenced writer allowlist entries are real and reasoned |
| test_vw594_fence_coverage_gate.py | test_writer_leg_is_non_vacuous | c | 1 |  |  | A | candidate | The scan must actually see the writer's own construction site (``write_document`` builds a ``MultiBatchDocumentWriter``), or a renamed calla |
| test_vw594_fence_coverage_gate.py | test_writer_leg_kill_control_flags_the_omissions | c | 1 |  |  | A | candidate | The scanner flags a missing content_hash, a literal None and a **kwargs spread, and passes a real value. |
| test_wbfpw18_t3_gc_wire.py | test_an_index_path_prune_against_an_engine_that_names_no_siblings_keeps_the_two_derived_names | r | 1 | 2 | shard | P | keeps blocking | an index path prune against an engine that names no siblings keeps the two derived names |
| test_wbfpw18_t3_gc_wire.py | test_an_index_path_prune_asks_the_engine_once_and_reaches_every_sibling_it_names | r | 1 | 2 | shard | P | keeps blocking | an index path prune asks the engine once and reaches every sibling it names |
| test_web_install_size_rows.py | test_the_installers_state_the_default_size_the_slim_size_and_that_they_are_measured | c | 2 |  |  | A | candidate | the installers state the default size the slim size and that they are measured |
| test_web_install_size_rows.py | test_the_web_census_looked_at_every_place_it_names | c | 1 |  |  | A | candidate | the web census looked at every place it names |
| test_web_install_size_rows.py | test_the_web_page_shows_the_default_sizes_the_slim_flag_and_the_macos_floor | cr | 1 | 1 | shard | A | candidate | web/index.html carries the current default install sizes |
| test_web_install_size_rows.py | test_the_windows_installer_says_windows_was_not_measured_in_its_menu_and_its_help | c | 1 |  |  | A | candidate | the windows installer says windows was not measured in its menu and its help |
| test_windows_release_legs_workflow.py | test_the_windows_job_runs_the_whole_set_in_one_pytest_with_a_junit_floor | r | 1 | 1 | shard | A | candidate | the Windows release job runs one pytest over the set with a pass floor |
| test_workflow_run_pipefail_lint.py | test_detector_flags_a_bare_pipe_and_clears_a_guarded_one | c | 1 |  |  | A | candidate, not batch 1 | detector flags a bare pipe and clears a guarded one |
| test_workflow_run_pipefail_lint.py | test_every_piping_run_block_sets_pipefail | cr | 1 | 6 | shard | A | candidate, not batch 1 | every piping run: block in a workflow sets pipefail |
| test_workflow_run_pipefail_lint.py | test_the_sweep_is_not_vacuous | c | 1 |  |  | A | candidate, not batch 1 | the sweep is not vacuous |
| test_z0o2p24_client_version_header.py | test_every_http_call_site_is_a_sender_or_a_named_non_sender | cr | 1 | 7 | shard | A | batch 1 | every engine-facing HTTP call site sends the client-version header or is named a non-sender |
| test_z0o2p_note_writer_landing.py | TestEveryProducerUsesTheSharedHelpers::test_no_other_source_function_calls_put_note | r | 1 | 3 | shard | A | candidate | the four note producers are the only callers of put_note |
| upgrade/test_manifest_section_labels_rung.py | test_a_reader_with_no_tombstoned_read_is_not_applicable | r | 1 | 2 | shard | P | keeps blocking | a reader with no tombstoned read is not applicable |
