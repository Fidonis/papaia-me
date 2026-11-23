# Traceability of the MUSS criteria

Every MUSS criterion of papaia Me has one row: the criterion, how it is proven
and the tests that prove it. The criteria are those of the frozen requirement
list of Me, in the wording of the change list; criteria the module
specification adds to a MUSS requirement (ME-03-A5, ME-04-A4, ME-06-A6,
ME-06-A7, ME-07-A8, ME-12-A5, ME-27-A4) have a row as well.

`tests/test_traceability.py` checks this table: every MUSS requirement has its
criteria, no cell is empty, every named test exists, and every test tagged with
a criterion (`@pytest.mark.concept("ME-..-A.")`) is named in that criterion's
row.

## How a criterion is proven

| Proof | Meaning |
| --- | --- |
| Module test | The named tests of this repository prove the criterion against stand-ins; they run in CI with `make test`. |
| Module test + joint test | The named tests prove the area's side. The part that needs the real modules or the full stack (named in the note) is proven only in the joint full-stack test, run against the integration stack outside this repository. |
| Joint test | Proven only in the joint full-stack test. Tests of this repository are named where they cover a part. |
| Release evidence | Proven by an artefact made at release time (tag, image, run list, branch protection); the check of this repository is named where there is one. |
| Open | Not proven yet; the note says what is missing. |

Some module tests need PostgreSQL (`PREFS_TEST_POSTGRES`) and are skipped
without it.

## Criteria

| Criterion | Proof | Tests | Note |
| --- | --- | --- | --- |
| ME-01-A1 | Module test + joint test | `tests/test_shell_pages.py::test_overview_shows_a_tile_per_visible_module_and_greys_the_others`<br>`tests/test_wiring.py::test_studio_and_data_appear_with_their_settings_and_my_data`<br>`tests/test_names.py::test_tile_card_navigation_and_data_page_use_the_catalog_name` | Real Assistant, Flow, Studio and Data: joint test. |
| ME-01-A2 | Module test | `tests/test_shell_pages.py::test_me_01_a2_a_module_removed_and_rendered_again_leaves_me_and_the_rest_unchanged`<br>`tests/test_shell_pages.py::test_a_module_left_out_of_the_catalog_disappears_without_restart`<br>`tests/test_wiring.py::test_without_assistant_in_the_registry_its_pages_are_gone_and_the_rest_works` | Catalog and registry rendered anew while the area runs. |
| ME-01-A3 | Module test + joint test | `tests/test_shell_pages.py::test_search_finds_a_group_by_its_title`<br>`tests/test_modules.py::test_search_finds_titles_and_hints_of_all_modules` | A group of the real Studio: joint test. |
| ME-02-A1 | Module test + joint test | `tests/test_modules.py::test_save_puts_the_whole_group_with_if_match`<br>`tests/test_platform_settings.py::test_a_change_in_me_is_what_flow_reads_without_a_new_sign_in` | The value read back in each real module: joint test. |
| ME-02-A2 | Module test | `tests/test_modules.py::test_conflict_412_shows_a_clear_message_and_reloads`<br>`tests/test_platform_settings.py::test_the_second_window_gets_a_conflict_and_the_first_value_stays` |  |
| ME-02-A3 | Module test | `tests/test_modules.py::test_invalid_input_is_not_sent_and_errors_are_linked`<br>`tests/test_modules.py::test_module_422_errors_are_shown_per_field_from_the_catalogue`<br>`tests/test_platform_settings.py::test_a_value_out_of_bounds_is_refused_and_named` |  |
| ME-02-A4 | Module test | `tests/test_modules.py::test_reset_writes_the_declared_defaults`<br>`tests/test_modules.py::test_undo_writes_the_previous_values_back`<br>`tests/test_platform_settings.py::test_reset_writes_the_defaults_and_undo_brings_the_values_back` |  |
| ME-03-A1 | Module test + joint test | `tests/test_memory.py::test_the_list_shows_each_entry_with_text_label_origin_and_expiry`<br>`tests/test_memory.py::test_an_empty_memory_shows_the_modules_hint` | Entries made through a conversation with the real assistant: joint test. |
| ME-03-A2 | Module test | `tests/test_memory.py::test_300_entries_are_reached_page_by_page`<br>`tests/test_memory.py::test_the_search_finds_exactly_the_entry_with_the_word`<br>`tests/test_memory.py::test_a_search_of_one_character_is_refused_before_the_module`<br>`tests/test_memory.py::test_a_page_token_outside_its_form_is_refused` |  |
| ME-03-A3 | Module test + joint test | `tests/test_memory.py::test_markup_in_an_entry_is_shown_as_plain_text`<br>`tests/test_render.py::test_security_headers` | Browser console without a CSP violation: joint test. |
| ME-03-A4 | Module test | `tests/test_memory.py::test_another_person_sees_none_of_annas_entries` |  |
| ME-03-A5 | Module test | `tests/test_memory.py::test_the_list_shows_each_entry_with_text_label_origin_and_expiry` | Criterion of the module specification: the label as a sentence. |
| ME-04-A1 | Module test + joint test | `tests/test_memory.py::test_a_correction_is_stored_and_used_by_the_assistant`<br>`tests/test_memory.py::test_the_export_shows_the_corrected_wording_and_no_deleted_entry`<br>`tests/test_memory.py::test_the_receipt_of_a_correction_says_changed`<br>`tests/test_memory.py::test_a_correction_of_an_entry_changed_meanwhile_writes_nothing`<br>`tests/test_memory.py::test_a_correction_is_checked_before_it_reaches_the_module`<br>`tests/test_memory.py::test_a_locked_entry_is_only_deleted` | The answer of the real assistant uses the new wording: joint test. |
| ME-04-A2 | Module test | `tests/test_memory.py::test_a_refused_correction_names_the_reason_and_keeps_the_old_wording` |  |
| ME-04-A3 | Joint test | `tests/test_memory.py::test_a_correction_is_stored_and_used_by_the_assistant` | The audit row is written by the assistant; read there in the joint test. |
| ME-04-A4 | Module test | `tests/test_memory.py::test_the_receipt_of_a_correction_says_changed`<br>`tests/test_states.py::test_a_v2_write_is_taken_back_with_the_modules_undo_token` | Criterion of the module specification: receipt with undo. |
| ME-05-A1 | Module test + joint test | `tests/test_memory.py::test_deleting_one_entry_asks_first_and_names_it`<br>`tests/test_memory.py::test_a_confirmed_deletion_is_gone_from_list_and_assistant`<br>`tests/test_memory.py::test_the_export_shows_the_corrected_wording_and_no_deleted_entry` | The answer of the real assistant without the entry: joint test. |
| ME-05-A2 | Module test | `tests/test_memory.py::test_deleting_everything_needs_a_fresh_sign_in_first`<br>`tests/test_memory.py::test_after_a_fresh_sign_in_everything_is_deleted_with_a_receipt`<br>`tests/test_memory.py::test_a_new_entry_in_between_asks_again_with_the_new_number`<br>`tests/test_memory.py::test_the_modules_own_check_of_the_sign_in_is_the_control` |  |
| ME-05-A3 | Module test | `tests/test_memory.py::test_cancelling_deletes_nothing` |  |
| ME-05-A4 | Joint test | — | Restore of the stack from a backup; the assistant applies its erasure journal again. |
| ME-06-A1 | Module test + joint test | `tests/test_reminders.py::test_the_list_shows_text_next_time_with_weekday_repetition_and_state` | Reminders created by talking to the real assistant: joint test. |
| ME-06-A2 | Module test + joint test | `tests/test_reminders.py::test_a_new_time_is_what_the_assistant_delivers`<br>`tests/test_reminders.py::test_a_time_in_the_past_is_refused_before_the_module`<br>`tests/test_reminders.py::test_the_edit_form_holds_the_current_values`<br>`tests/test_reminders.py::test_a_change_of_a_reminder_changed_meanwhile_writes_nothing` | Delivery within 3 to 5 minutes over the preferred channel: joint test. |
| ME-06-A3 | Module test + joint test | `tests/test_reminders.py::test_cancelling_asks_first_and_names_every_future_date`<br>`tests/test_reminders.py::test_a_cancelled_reminder_leaves_planned_and_is_not_delivered`<br>`tests/test_reminders.py::test_restoring_brings_a_cancelled_reminder_back_to_planned`<br>`tests/test_reminders.py::test_an_action_the_state_does_not_allow_is_not_sent` | Nothing delivered at the next due time: joint test. |
| ME-06-A4 | Module test | `tests/test_reminders.py::test_a_reminder_on_arrival_shows_its_occasion_instead_of_a_time` |  |
| ME-06-A5 | Module test | `tests/test_reminders.py::test_a_delivered_reminder_waits_with_time_channel_and_late_sentence`<br>`tests/test_reminders.py::test_a_delivered_reminder_is_done_or_comes_again_in_an_hour` |  |
| ME-06-A6 | Module test | `tests/test_reminders.py::test_restoring_brings_a_cancelled_reminder_back_to_planned` | Criterion of the module specification: restore after cancelling. |
| ME-06-A7 | Module test | `tests/test_reminders.py::test_a_held_reminder_warns_and_leads_to_the_authorisations` | Criterion of the module specification: held for a missing authorisation. |
| ME-07-A1 | Module test | `tests/test_notifications.py::test_the_page_shows_one_group_with_the_five_fields`<br>`tests/test_notifications.py::test_values_are_stored_exactly` |  |
| ME-07-A2 | Open | — | The render step of the core refuses two declarations with the role `reachability`; no test of the area's side yet. |
| ME-07-A3 | Joint test | `tests/test_prefs.py::test_notify_accounts_read_exactly_the_notification_fields_and_time_zone` | Delivery of a Flow notice and an assistant reminder by mail. |
| ME-07-A4 | Joint test | `tests/test_prefs.py::test_notify_accounts_read_exactly_the_notification_fields_and_time_zone` | Delivery of both in the chat. |
| ME-07-A5 | Joint test | `tests/test_notifications.py::test_quiet_hours_off_keep_their_times_and_days`<br>`tests/test_prefs.py::test_quiet_hours_may_run_over_midnight_and_be_switched_off` | Nothing delivered during quiet hours, both afterwards. |
| ME-07-A6 | Joint test | `tests/test_notifications.py::test_the_page_shows_one_group_with_the_five_fields` | Fallback to the chat after the deadline. |
| ME-07-A7 | Module test | `tests/test_notifications.py::test_a7_a_switched_off_channel_cannot_be_chosen`<br>`tests/test_notifications.py::test_a7_a_chosen_channel_that_is_switched_off_shows_the_hint_and_the_effective_channel`<br>`tests/test_notifications.py::test_a7_without_a_fallback_the_hint_names_my_tasks_and_reminders`<br>`tests/test_notifications.py::test_a7_a_form_that_chooses_a_switched_off_channel_is_refused_before_sending`<br>`tests/test_notifications.py::test_a7_a_switch_between_reading_and_saving_is_refused_by_the_store`<br>`tests/test_notifications.py::test_a7_leaving_a_switched_off_channel_saves`<br>`tests/test_notifications.py::test_a7_a_stored_switched_off_channel_does_not_block_other_fields`<br>`tests/test_notifications.py::test_a7_a_missing_channel_is_only_kept_when_its_stored_value_is_switched_off`<br>`tests/test_notifications.py::test_a7_a_refused_save_reads_the_channel_states_once`<br>`tests/test_prefs_channels.py::test_a7_the_person_reads_the_switched_off_channel_and_the_effective_one`<br>`tests/test_prefs_channels.py::test_a7_without_an_enabled_fallback_nothing_is_delivered_through_a_channel`<br>`tests/test_prefs_channels.py::test_a7_choosing_a_switched_off_channel_is_refused`<br>`tests/test_prefs_channels.py::test_a7_a_kept_choice_does_not_block_other_changes` | Operator setting `PREFS_DISABLED_CHANNELS`, set by stand-in in the tests. |
| ME-07-A8 | Open | — | Criterion of the module specification: test message; needs a sender outside the area. |
| ME-09-A1 | Module test + joint test | `tests/test_data.py::test_summary_shows_categories_with_counts_purpose_and_retention`<br>`tests/test_names.py::test_services_without_single_view_read_service_dash_data_and_a_sentence` | Counts against the test data of the real modules: joint test. |
| ME-09-A2 | Module test + joint test | `tests/test_data.py::test_services_without_overview_are_named_with_the_way_to_information`<br>`tests/test_privacy_docs.py::test_core_services_without_overview_are_requests_in_the_table` | Comparison with the services running in the stack: joint test. |
| ME-09-A3 | Module test | `tests/test_data.py::test_module_down_marks_the_overview_incomplete`<br>`tests/test_data_erase.py::test_a_stopped_module_is_named_and_offers_nothing` |  |
| ME-10-A1 | Module test | `tests/test_data.py::test_export_is_a_streamed_zip_with_one_json_per_module`<br>`tests/test_data.py::test_build_archive_names_the_services_that_are_not_connected` |  |
| ME-10-A2 | Module test + joint test | `tests/test_rights.py::test_export_contains_only_the_own_data`<br>`tests/test_separation.py::test_no_page_search_or_export_shows_a_marker_of_another_person` | Marker words of B in the real modules: joint test. |
| ME-10-A3 | Module test + joint test | `tests/test_data.py::test_nothing_of_the_export_is_stored`<br>`tests/test_separation.py::test_a_full_run_leaves_no_content_on_disk_or_in_any_log` | File system of the running container: joint test. |
| ME-10-A4 | Module test | `tests/test_data.py::test_oversized_module_export_is_left_out_and_said_so`<br>`tests/test_data.py::test_a_deeply_nested_export_marks_that_module_invalid_and_the_rest_is_kept` |  |
| ME-10-A5 | Joint test | — | Format descriptions live in the module repositories; the export files are validated against them in the joint test. |
| ME-11-A1 | Module test | `tests/test_data_erase.py::test_the_module_page_shows_the_form_of_deletion_per_category`<br>`tests/test_data_erase.py::test_the_overview_leads_to_the_page_of_each_module` |  |
| ME-11-A2 | Module test | `tests/test_data_erase.py::test_deleting_a_category_asks_first_and_shows_the_count`<br>`tests/test_data_erase.py::test_a_deletion_answers_a_receipt_per_module_and_the_journal_holds_it`<br>`tests/test_data_erase.py::test_an_old_sign_in_asks_for_a_fresh_one_and_sends_nothing`<br>`tests/test_data_erase.py::test_the_receipt_is_shown_once`<br>`tests/test_data_erase.py::test_the_modules_own_check_of_the_sign_in_is_the_control` |  |
| ME-11-A3 | Module test | `tests/test_data_erase.py::test_a_request_is_registered_and_the_text_is_prepared`<br>`tests/test_data_erase.py::test_without_a_route_in_the_module_the_request_is_guided_and_nothing_is_sent`<br>`tests/test_data_erase.py::test_a_correction_is_requested_the_same_way` |  |
| ME-11-A4 | Module test + joint test | `tests/test_data_erase.py::test_without_a_contact_the_page_says_so` | The warning of the installer's check: joint test. |
| ME-12-A1 | Module test | `tests/test_connections.py::test_each_catalog_connection_is_a_card_of_the_same_build` |  |
| ME-12-A2 | Module test + joint test | `tests/test_connections.py::test_probe_add_on_appears_and_disappears_with_the_catalog` | Installation of a real add-on: joint test. |
| ME-12-A3 | Module test + joint test | `tests/test_connections.py::test_probe_add_on_appears_and_disappears_with_the_catalog` | Removal of a real add-on: joint test. |
| ME-12-A4 | Module test | `tests/test_connections.py::test_no_access_shows_the_card_without_any_names_of_the_system` |  |
| ME-12-A5 | Module test | `tests/test_connections.py::test_each_catalog_connection_is_a_card_of_the_same_build` | Criterion of the module specification: no technical names. |
| ME-13-A1 | Open | — | Accounts are kept by the connection register; the module specification ranks ME-13 as SOLL. No test in this repository. |
| ME-13-A2 | Open | — | As ME-13-A1. |
| ME-13-A3 | Open | — | As ME-13-A1. |
| ME-13-A4 | Open | — | As ME-13-A1. |
| ME-14-A1 | Module test + joint test | `tests/test_delegations.py::test_the_page_lists_each_purpose_per_module_with_grant_last_use_and_end` | Scheduled run and deputy held by the real Flow: joint test. |
| ME-14-A2 | Module test + joint test | `tests/test_delegations.py::test_revocation_without_fresh_sign_in_stops_a_waiting_run_within_300_s` | The assistant's next order fails without access in the target system: joint test. |
| ME-14-A3 | Joint test | — | Flow ends the scheduled run in the person's name. |
| ME-14-A4 | Module test | `tests/test_delegations.py::test_me_14_a4_each_connected_system_names_its_service_identities_as_information`<br>`tests/test_delegations.py::test_me_14_a4_without_delegations_the_services_still_show_beside_the_empty_state`<br>`tests/test_delegations.py::test_me_14_a4_without_a_service_identity_in_the_catalog_there_is_no_such_section`<br>`tests/test_delegations.py::test_me_14_a4_the_services_read_in_english`<br>`tests/test_delegations.py::test_me_14_a4_service_identities_are_read_from_the_catalog_entries_only` |  |
| ME-14-A5 | Module test | `tests/test_delegations.py::test_grant_and_renew_lead_to_the_holders_grant_page_with_return_to`<br>`tests/test_delegations.py::test_revocation_without_fresh_sign_in_stops_a_waiting_run_within_300_s` |  |
| ME-15-A1 | Module test | `tests/test_connections.py::test_rights_are_shown_without_content`<br>`tests/test_connections.py::test_rights_follow_the_answer_and_nothing_else` |  |
| ME-15-A2 | Module test | `tests/test_connections.py::test_a_withdrawn_right_shows_on_the_next_load` |  |
| ME-15-A3 | Module test + joint test | `tests/test_connections.py::test_rights_are_asked_with_the_persons_token_for_exactly_that_connection` | The person in the log of the target system: joint test. |
| ME-15-A4 | Module test | `tests/test_connections.py::test_a_connection_without_rights_information_says_so` |  |
| ME-17-A1 | Module test + joint test | `tests/test_contract_v2.py::test_a_new_module_appears_without_a_restart` | The add-on uses the changed value: joint test. |
| ME-17-A2 | Open | `tests/test_registry.py::test_unknown_field_type_makes_the_group_read_only` | Read-only group is tested; the link into the add-on and the other groups staying usable are not. |
| ME-18-A1 | Module test | `tests/test_contract_v2.py::test_the_v2_schema_is_the_kits_and_the_repo_keeps_no_copy`<br>`tests/test_contract_v2.py::test_every_valid_kit_declaration_is_read_and_served` | Schema and contract text live in the kit; the area keeps no copy. |
| ME-18-A2 | Module test | `tests/test_contract_v2.py::test_every_invalid_kit_declaration_is_refused_at_its_place`<br>`tests/test_contract_v2.py::test_a_refused_declaration_names_file_and_place_and_leaves_the_others`<br>`tests/test_contract_v2.py::test_an_invalid_registry_file_keeps_the_last_valid_state` |  |
| ME-18-A3 | Module test | `tests/test_contract_v2.py::test_v1_and_v2_modules_are_served_side_by_side`<br>`tests/test_contract_v2.py::test_a_v2_module_is_read_with_its_collections`<br>`tests/test_contract_v2.py::test_an_item_is_created_in_a_v2_collection_from_its_page`<br>`tests/test_contract_v2.py::test_the_eight_level_scale_has_a_title_from_the_kit` |  |
| ME-18-A4 | Module test | `tests/test_contract_v2.py::test_a_newer_generation_is_shown_read_only_with_its_reason` |  |
| ME-18-A5 | Module test | `tests/test_contract_v2.py::test_runtime_entries_follow_the_kit_vectors`<br>`tests/test_contract_v2.py::test_a_widening_runtime_entry_makes_the_group_read_only` |  |
| ME-19-A1 | Module test | `tests/test_acceptance.py::test_module_check_passes_against_a_module_that_keeps_the_contract`<br>`tests/test_acceptance.py::test_module_check_fails_when_a_stale_version_is_not_refused`<br>`tests/test_acceptance.py::test_module_check_fails_without_a_fresh_sign_in`<br>`tests/test_acceptance.py::test_module_check_cli_ends_with_failed_and_never_prints_the_token` |  |
| ME-19-A2 | Joint test | — | The check program against Assistant, Flow, Studio, Data and the register. |
| ME-19-A3 | Joint test | — | A step of the CI of each module repository; its green run is the evidence. |
| ME-20-A1 | Module test + joint test | `tests/test_wiring.py::test_studio_and_data_appear_with_their_settings_and_my_data` | Comparison with the settings pages of the real Studio and Data: joint test. |
| ME-20-A2 | Module test + joint test | `tests/test_wiring.py::test_studio_and_data_appear_with_their_settings_and_my_data` | An app in Studio and a saved analysis in Data: joint test. |
| ME-22-A1 | Release evidence | — | `docker pull` of the image pinned in the core on a host without a local build. |
| ME-22-A2 | Release evidence | `tests/test_check_release.py::test_a_tag_with_its_changelog_section_passes`<br>`tests/test_check_release.py::test_a_tag_without_the_license_list_fails`<br>`tests/test_check_release.py::test_a_tag_without_a_changelog_section_fails` | The tag itself is made at release time. |
| ME-22-A3 | Module test | `tests/test_check_release.py::test_the_release_runs_only_for_version_tags`<br>`tests/test_check_release.py::test_every_release_job_is_guarded_by_the_tag_ref`<br>`tests/test_check_release.py::test_ci_never_publishes` | The registry history is release evidence. |
| ME-23-A1 | Open | — | Check of the contract generation and ADR number against the core's pinned contract text: not yet in this repository. |
| ME-23-A2 | Joint test | — | Fresh installation from the integration state. |
| ME-24-A1 | Module test + joint test | `tests/test_wiring.py::test_with_assistant_in_the_registry_its_groups_show` | The real assistant: joint test. |
| ME-24-A2 | Module test + joint test | `tests/test_transport.py::test_the_module_context_always_checks_certificate_and_name`<br>`tests/test_transport.py::test_plain_http_is_used_only_when_declared_and_never_under_kritis` | Capture in the module network under `kritis`: joint test. |
| ME-24-A3 | Module test | `tests/test_wiring.py::test_without_assistant_in_the_registry_its_pages_are_gone_and_the_rest_works` |  |
| ME-25-A1 | Open | — | One contract generation across the core's contract text, the Flow and Studio manifests and this repository's docs: not yet checked here. |
| ME-25-A2 | Joint test | — | `addon install` of Flow and Studio. |
| ME-26-A1 | Module test | `tests/test_wiring.py::test_the_check_passes_on_the_files_of_this_repository`<br>`tests/test_wiring.py::test_the_check_fails_on_an_unknown_and_on_a_missing_variable`<br>`tests/test_wiring.py::test_the_check_takes_the_core_files_with_the_contract_of_the_image` |  |
| ME-26-A2 | Module test + joint test | `tests/test_wiring.py::test_the_core_environment_starts_without_a_note_on_variables`<br>`tests/test_wiring.py::test_create_app_reads_the_environment_once_and_reports_it` | Start with the values the installer wrote: joint test. |
| ME-27-A1 | Module test + joint test | `tests/test_wiring.py::test_no_service_of_the_compose_file_publishes_a_host_port` | List of running containers: joint test. |
| ME-27-A2 | Module test + joint test | `tests/test_wiring.py::test_direct_port_access_is_a_separate_file_bound_to_the_loopback` | Call from a second host: joint test. |
| ME-27-A3 | Module test + joint test | `tests/test_render.py::test_security_headers`<br>`tests/test_session_logout.py::test_session_cookie_is_httponly_secure_samesite_and_no_token_in_the_url` | Headers and cookies as the proxy delivers them: joint test. |
| ME-27-A4 | Module test | `tests/test_modules.py::test_save_needs_csrf`<br>`tests/test_session_logout.py::test_a_writing_request_from_another_origin_is_refused`<br>`tests/test_session_logout.py::test_the_csrf_token_is_still_required_from_the_own_origin` | Criterion of the module specification: CSRF token per session. |
| ME-28-A1 | Joint test | — | The user menus of Manager, Assistant, Flow, Studio, Data and the chat. |
| ME-28-A2 | Module test | `tests/test_shell_pages.py::test_switcher_lists_exactly_the_visible_modules` |  |
| ME-28-A3 | Module test + joint test | `tests/test_wiring.py::test_the_address_of_the_area_comes_from_the_catalog` | Links of the other modules after the new render: joint test. |
| ME-28-A4 | Module test + joint test | `tests/test_wiring.py::test_a_stopped_calling_module_gets_no_dead_link`<br>`tests/test_wiring.py::test_the_account_menu_of_the_area_without_a_catalog_has_no_dead_link` | No dead link in the other modules: joint test. |
| ME-29-A1 | Release evidence | — | Run list of all CI jobs for the commit pinned for acceptance. |
| ME-29-A2 | Open | `tests/test_check_golden.py::test_an_altered_copy_fails_the_run`<br>`tests/test_check_golden.py::test_the_pin_is_checked_against_the_pinned_commit_not_the_checkout` | Flow and assistant records are checked against pinned states; the core's records are not yet among them. |
| ME-29-A3 | Module test | `tests/test_check_golden.py::test_the_copies_of_this_repository_match_their_pins` | The pin names the Flow state pinned for acceptance. |
| ME-29-A4 | Release evidence | — | Branch protection setting of the repository. |
| ME-30-A1 | Module test + joint test | `tests/test_exchange.py::test_each_issued_token_has_one_audience_lives_at_most_300_s_and_names_me` | Exchange at the shared realm for every installed module: joint test. |
| ME-30-A2 | Module test + joint test | `tests/test_exchange.py::test_two_audiences_or_an_unregistered_one_are_refused_before_any_request`<br>`tests/test_exchange.py::test_the_realm_stand_in_refuses_a_request_with_two_audiences` | Refusal by the real sign-in service: joint test. |
| ME-30-A3 | Joint test | `tests/test_exchange.py::test_each_module_gets_a_token_with_exactly_its_own_audience` | The assistant refuses a token exchanged for Flow. |
| ME-30-A4 | Joint test | — | Client setting "full scope" off at the realm. |
| ME-30-A5 | Joint test | — | The same person in all modules. |
| ME-31-A1 | Module test | `tests/test_acceptance.py::test_me_suite_passes_in_a_stub_stack`<br>`tests/test_acceptance.py::test_me_suite_fails_when_a_module_breaks_its_answers`<br>`tests/test_acceptance.py::test_me_suite_fails_with_a_wrong_password`<br>`tests/test_acceptance.py::test_me_suite_fails_when_the_area_does_not_answer` |  |
| ME-31-A2 | Joint test | — | The suite in the integration stack after a new installation and after the upgrade. |
| ME-32-A1 | Module test | `tests/test_separation.py::test_no_page_search_or_export_shows_a_marker_of_another_person` |  |
| ME-32-A2 | Module test | `tests/test_separation.py::test_an_entry_of_another_person_is_not_found_like_an_unknown_one`<br>`tests/test_separation.py::test_an_unknown_address_answers_not_found_for_reading_too` |  |
| ME-32-A3 | Module test | `tests/test_separation.py::test_a_parameter_or_header_naming_another_person_changes_nothing` |  |
| ME-32-A4 | Module test | `tests/test_separation.py::test_the_next_person_in_the_same_browser_finds_nothing_of_the_one_before` |  |
| ME-33-A1 | Module test | `tests/test_fresh_login.py::test_me_33_a1_stale_sign_in_leads_through_a_fresh_one_and_runs_once`<br>`tests/test_fresh_login.py::test_me_33_a1_the_memory_export_holds_only_the_memory` |  |
| ME-33-A2 | Module test + joint test | `tests/test_fresh_login.py::test_me_33_a2_a_module_refusing_a_stale_token_is_not_bypassed`<br>`tests/test_fresh_login.py::test_me_33_a2_the_fresh_sign_in_reaches_the_module_token`<br>`tests/test_data_erase.py::test_the_modules_own_check_of_the_sign_in_is_the_control` | The real module API refuses: joint test. |
| ME-33-A3 | Module test | `tests/test_fresh_login.py::test_me_33_a3_cancel_on_the_interstitial_page_returns_to_the_start`<br>`tests/test_fresh_login.py::test_me_33_a3_cancel_at_the_provider_changes_nothing` |  |
| ME-34-A1 | Module test | `tests/test_separation.py::test_an_administrator_sees_only_her_own_records`<br>`tests/test_separation.py::test_no_address_lets_anyone_choose_another_person`<br>`tests/test_activity.py::test_unknown_or_bad_parameters_are_refused` |  |
| ME-34-A2 | Module test | `tests/test_separation.py::test_a_session_the_administration_took_over_is_refused_and_audited`<br>`tests/test_separation.py::test_a_refresh_that_names_an_acting_identity_ends_the_session` |  |
| ME-34-A3 | Joint test | — | The module APIs for memory and reminders with the administrator's own token. |
| ME-34-A4 | Module test | `tests/test_separation.py::test_the_operations_guide_names_the_remaining_ways` |  |
| ME-35-A1 | Module test + joint test | `tests/test_activity.py::test_no_token_value_or_period_reaches_the_logs`<br>`tests/test_separation.py::test_a_full_run_leaves_no_content_on_disk_or_in_any_log` | Search of the log after the suite of ME-31: joint test. |
| ME-35-A2 | Module test + joint test | `tests/test_activity.py::test_own_writes_appear_newest_first_with_their_reference`<br>`tests/test_data_erase.py::test_a_malformed_request_form_is_refused`<br>`tests/test_data_erase.py::test_a_malformed_erase_form_is_refused` | The row in each module's log: joint test. |
| ME-35-A3 | Module test | `tests/test_privacy_docs.py::test_no_metric_and_no_per_person_route_exists` |  |
| ME-35-A4 | Open | — | The operations guide does not yet name purpose, fields and retention of the access log. |
| ME-36-A1 | Module test + joint test | `tests/test_separation.py::test_the_container_runs_read_only_without_a_volume`<br>`tests/test_privacy_docs.py::test_storage_matches_the_compose_file` | Settings of the running container: joint test. |
| ME-36-A2 | Joint test | — | Restart of the area after the suite; all values come from the modules. |
| ME-36-A3 | Module test | `tests/test_separation.py::test_pages_with_personal_data_forbid_every_cache` |  |
| ME-37-A1 | Module test | `tests/test_privacy_docs.py::test_rights_per_module_and_category_have_no_empty_cell`<br>`tests/test_privacy_docs.py::test_rights_table_covers_articles_15_to_21` |  |
| ME-37-A2 | Joint test | — | Every row of the rights table that names the area, run once at the stack. |
| ME-37-A3 | Open | — | No draft entry for the record of processing activities in this repository yet. |
| ME-40-A1 | Module test + joint test | `tests/test_shell_pages.py::test_texts_of_the_area_use_the_glossary_words`<br>`tests/test_wording.py::test_no_text_of_this_repository_uses_the_replaced_display_name` | Manager, modules and the core's docs: joint test. |
| ME-40-A2 | Module test | `tests/test_shell_pages.py::test_frame_words_are_those_of_the_glossary`<br>`tests/test_shell_pages.py::test_texts_of_the_area_use_the_glossary_words` |  |
| ME-40-A3 | Module test | `tests/test_shell_pages.py::test_english_pages_show_no_german_text_and_german_pages_no_english`<br>`tests/test_i18n.py::test_every_message_has_a_german_translation` |  |
| ME-41-A1 | Module test | `tests/test_shell_pages.py::test_the_area_keeps_no_copy_of_the_design_values`<br>`tests/test_a11y.py::test_focus_is_visible_in_the_stylesheet` |  |
| ME-41-A2 | Joint test | — | Side by side with the Manager, light and dark, with the image comparison checklist. |
| ME-41-A3 | Module test + joint test | `tests/test_shell_pages.py::test_appearance_sidebar_and_language_are_set_through_the_kit_forms` | Switching the scheme in the Manager: joint test. |
| ME-42-A1 | Module test + joint test | `tests/test_a11y.py::test_every_page_passes_the_automated_checks`<br>`tests/test_a11y.py::test_signed_out_and_error_pages_pass_too`<br>`tests/test_a11y_baseline.py::test_every_page_type_has_the_baseline_structure` | Browser run of the automated check: joint test. |
| ME-42-A2 | Module test + joint test | `tests/test_a11y_baseline.py::test_w3_steps_of_the_area_with_the_keyboard`<br>`tests/test_a11y_baseline.py::test_after_an_error_the_focus_is_on_the_error_summary` | The suite of ME-31 by keyboard only: joint test. |
| ME-42-A3 | Module test + joint test | `tests/test_a11y_baseline.py::test_navigation_becomes_a_drawer_on_small_screens_without_script`<br>`tests/test_kit_forms.py::test_only_kit_classes_and_no_script_of_their_own` | 320 px at 200 % zoom in the browser: joint test. |
| ME-42-A4 | Module test | `tests/test_a11y.py::test_pages_work_without_script`<br>`tests/test_kit_forms.py::test_save_and_delete_with_confirmation_work_without_script` |  |
| ME-42-A5 | Module test | `tests/test_a11y_baseline.py::test_channel_order_changes_with_buttons_and_the_keyboard`<br>`tests/test_kit_forms.py::test_ordered_choice_moves_with_symbol_buttons_and_keeps_their_names` |  |
| ME-43-A1 | Module test | `tests/test_states.py::test_module_down_page_shows_partial_state_others_work`<br>`tests/test_kit_pages.py::test_an_unreachable_module_is_an_unavailable_card_within_five_seconds` |  |
| ME-43-A2 | Module test | `tests/test_states.py::test_an_invalid_answer_is_an_error_without_partial_content` |  |
| ME-43-A3 | Module test | `tests/test_states.py::test_a_sign_in_service_that_is_down_shows_a_page_not_a_loop` |  |
| ME-44-A1 | Joint test | — | New installation on an empty host following the public guide. |
| ME-44-A2 | Joint test | — | The installer's check reports readiness, module counts and the privacy contact. |
| ME-44-A3 | Joint test | — | Public guide of the core: activate, address, deactivate. |
| ME-45-A1 | Module test + joint test | `tests/test_prefs_migrations.py::test_upgrade_from_release_0_1_0_keeps_preferences` | Upgrade of a running installation with test persons: joint test. |
| ME-45-A2 | Module test + joint test | `tests/test_prefs_migrations.py::test_second_upgrade_to_the_same_version_changes_nothing` | Second upgrade and the suite of ME-31: joint test. |
| ME-45-A3 | Module test + joint test | `tests/test_check_backup.py::test_operations_guide_names_state_restart_and_one_instance` | Upgrade of the area alone signs everyone out: joint test. |
| ME-46-A1 | Module test + joint test | `tests/test_prefs_migrations.py::test_restore_of_an_older_state_keeps_its_preferences`<br>`tests/test_prefs_migrations.py::test_restore_of_a_dump_from_release_0_1_0_is_upgraded_at_start` | Backup, deletion of the stack with its volumes, restore: joint test. |
| ME-46-A2 | Module test + joint test | `tests/test_check_backup.py::test_items_are_the_registry_and_the_logical_dump_of_prefs_db`<br>`tests/test_check_backup.py::test_a_volume_of_me_web_is_refused`<br>`tests/test_check_backup.py::test_me_web_is_declared_without_state_and_has_no_volume` | Registry rendered anew after the restore: joint test. |
| ME-46-A3 | Module test | `tests/test_check_backup.py::test_operations_guide_names_state_restart_and_one_instance` |  |
