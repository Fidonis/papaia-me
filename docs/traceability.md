# Traceability of the MUSS criteria

Every MUSS criterion of papaia Me has one row: the criterion, how it is proven,
the tests that prove it and the passing runs of the release candidate that show
it. The criteria are those of the frozen requirement list of Me, in the wording
of the change list; criteria the module specification adds to a MUSS
requirement (ME-03-A5, ME-04-A4, ME-06-A6, ME-06-A7, ME-07-A8, ME-12-A5,
ME-27-A4) have a row as well.
The form of the criterion names and the other references (`MF`, `PLT`) are
explained in [Requirement references](requirement-ids.md).

`make check-traceability` (part of `make lint`, `scripts/check_traceability.py`)
checks this page, and `tests/test_traceability.py` checks the check: every MUSS
requirement has its criteria, no row is open, every named test exists, every
test tagged with a criterion (`@pytest.mark.concept("ME-..-A.")`) is named in
that criterion's row, every row cites a passing run or one of the three markers
below, every cited case is a passed case of the cited joint run, and no line
holds a path, a URL or an address.

## How a criterion is proven

| Proof | Meaning |
| --- | --- |
| Module test | The named tests of this repository prove the criterion against stand-ins; they run in CI with `make test`. |
| Module test + joint test | The named tests prove the area's side. The part that needs the real modules or the full stack (named in the note) is proven in a joint test with the real modules. |
| Joint test | Proven only in a joint test with the real modules. Tests of this repository are named where they cover a part. |
| Release evidence | Proven by an artefact made at release time (tag, image, run list, branch protection); the check of this repository is named where there is one. |
| Not in 0.1.0 | Not part of release 0.1.0 by decision of the owner of the suite (ME-13-A1 and ME-13-A3 only); the note says why. |

Some module tests need PostgreSQL (`PREFS_TEST_POSTGRES`); the CI job
"PostgreSQL store tests and backup check" runs them and fails on a skip.

## Runs on the release candidate

The column "Runs" of a row cites what shows the proof passing on the release
candidate:

| Entry | Meaning |
| --- | --- |
| `ci:<run id>` | The module CI run below; it ran the named tests. A row that names tests cites it. |
| `joint:<case>` | A case of the joint run of core, Me and Connect below; it passed on the release candidates. |
| stack part: release-candidate joint run | The stack part of the row needs the assistant or Flow in the stack, or is not a case of the joint run of core, Me and Connect. It is proven in the joint run of the release candidate with all modules, which follows the release of Me; the release of Me does not wait for it. |
| release-day evidence (owner step) | Release evidence shown on the release day: the published image, the tag, the run list of the release commit and the branch protection applied when the repository becomes public. The rules and their tests are cited now. |
| deferred until Studio and Data are released | The part that needs papaia Studio or papaia Data (see below). |

No other entry is accepted, and a row without one fails the check.

Release 0.1.0 appears before papaia Studio and papaia Data are released. The
part of a criterion that needs one of them is deferred until their release and
then proven in the joint test with both modules; the note of such a row says
"Deferred until Studio and Data are released", and the release notes of 0.1.0
(`CHANGELOG.md`) name the same criteria.

### Module CI run

The CI of this repository on the release candidate, a push to the milestone
branch.

| Field | Value |
| --- | --- |
| Run id | `52406209879` |
| Event | push to `releases/0.5.0` |
| Commit | `79ec481c2f27eb836e2fd3b82b7642c9f6841894` |
| Date | 2026-12-28 |

| Job | Result |
| --- | --- |
| Lint and repository checks | passed |
| Tests | passed |
| PostgreSQL store tests and backup check | passed |
| Design check (kit pk-conform --design) | passed |
| Secret scan (full history) | passed |
| Dependency vulnerability scan | passed |
| Image build | passed |
| DCO, Conventional Commits and PR title | skipped: runs for pull requests only |

Every job that runs on a push passed; the run list of the release commit is
release-day evidence (ME-29-A1).

### Joint run

The joint run of the platform core, papaia Me and papaia Connect on their
release candidates: installed together with the real installer, with real
sign-in and real calls between them, then backed up, restored, partly switched
off and upgraded. It is the release gate of Me.

| Field | Value |
| --- | --- |
| Run id | `joint-cme-20261127T063650Z` |
| Protocol | `joint-cme-20261127-0736` |
| Date | 2026-11-27 |
| Duration | 552 s |
| Result | passed: 27 passed, 0 failed, 0 skipped, 0 open; 2 cases struck (see below) |
| Report sha256 | `ccc7c505d54bd176fb45d9ef2a7b0d28ec387050721498795aafa6fd48c5a2a6` |
| Bill of materials sha256 | `d5a0c9f0dccf1c55f28cf0ee0c7dd8ca2765ae79a71775af14225823fd9e22b8` |
| papaia | `319bc35862e75373b0938db32c2cc33ffec53f9d` (1.10.0-rc.1) |
| papaia-me | `3e5f49044e379901ff7d041e96fbcf4792e061d1` |
| papaia-connect | `120b4e7c9cd7b279ea1468840140b5b6efe1c414` |

The report is kept by the release team; its sha256 above identifies it. The
core candidate pins the Me image built from `3e5f490`
(`sha256:9046995b0f0ceed7b5daab95284724a603afd0574b877f66679a8320b992c0a3`).
The module CI run above is of `79ec481`, the release candidate of
0.5.0. It follows `3e5f490` with the fixed packages of the base image (zlib
since 0.1.1, glibc and util-linux since 0.2.1, shadow since 0.3.0), the
license notice in the image, the names of the connection registry
`papaia-connect`, the additions of 0.2.0 (multiline text, the page "Konto"
and mail without the link of Mein Bereich), the additions of 0.3.0 (tiles from
the catalog, guidance, the person's own operations, the tasks of add-ons,
connections and data as lists, the shared cookie domain), the additions of
0.4.0 (the page "Meine Dokumente"), the additions of 0.5.0 (the memory of the
platform on the page "Gedächtnis" and the search in "Meine Dokumente") and the
files of the kit release v0.6.0, whose module tests run in it. The joint run
does not include "Meine Dokumente" and the memory of the platform; their module
tests run against stand-ins of the search server and of the memory. The upgrade
cases start from an earlier pre-release of the core (1.10.0-rc.0) and upgrade to
the candidate.

The cited run tested commit `3e5f490` of this repository and commit `120b4e7`
of papaia-connect, before the registry was renamed from papaia-connections to
papaia-connect (the cases keep the names of that run). Release 0.1.0 finds the
registry by the new names (catalog entry `connect`, audience
`papaia-connect`, the variables `ME_CONNECT_*`) and binds the files of the
kit release v0.1.0; the module tests of the CI run above cover this, and the
joint run of the next core release candidate installs the images of both
releases.

Struck in this run, each with its reason in the report:
`connections-mandate-ends` (a mandate started and ended by the person needs
Flow as a real, declared caller of the registry) and `deletion-replay`
(deletes records of modules that are not part of this run). Both run in the
joint run of the release candidate with all modules.

#### Cases of the joint run

| Case | Result | Correlation id |
| --- | --- | --- |
| `install-setup` | passed | `01a21bb8-9569-726a-8d88-b9d2e6ddfe19` |
| `install-me` | passed | `01a21bb8-d941-765e-880f-40fd5f4b7385` |
| `install-start` | passed | `01a21bb8-f27e-7cfd-a419-9b0d46654381` |
| `install-healthy` | passed | `01a21bba-243c-7878-8b26-943e98572ad6` |
| `me-sign-in` | passed | `01a21bba-3436-77f8-a8e5-15ee0f6e07db` |
| `me-no-rights-refused` | passed | `01a21bba-3791-71ce-bb9a-13e3a5636fd5` |
| `pairings-confirmed` | passed | `01a21bb8-eb71-7bb1-8b91-ccf0a6b07208` |
| `me-prefs-write-approved` | passed | `01a21bb8-eed8-73a6-8dff-1cc679775683` |
| `me-connections-delete-approved` | passed | `01a21bb8-f0b9-7192-ba4e-101708e15e96` |
| `rs-host-bounds` | passed | `01a21bba-226d-749b-a763-a2a1a6df8d56` |
| `me-prefs-assigned` | passed | `01a21bba-3ae2-7aba-8a6e-58bb8a0b1a1a` |
| `me-prefs-saves` | passed | `01a21bba-29ee-7dff-9317-111ec784cc11` |
| `me-prefs-foreign-write` | passed | `01a21bba-3272-79cc-98dd-3e29ceaaf637` |
| `me-prefs-unpaired-refused` | passed | `01a21bba-3ae2-7aba-8a6e-58bb8a0b1a1a` |
| `me-audit-assigned` | passed | `01a21bba-3ae2-7aba-8a6e-58bb8a0b1a1a` |
| `me-audit-unpaired-refused` | passed | `01a21bba-3ae2-7aba-8a6e-58bb8a0b1a1a` |
| `me-connections-reads-granted` | passed | `01a21bba-3ae2-7aba-8a6e-58bb8a0b1a1a` |
| `me-connections-not-yet-paired` | passed | `01a21bba-3ae2-7aba-8a6e-58bb8a0b1a1a` |
| `backup` | passed | `01a21bba-43ca-7223-832e-fec234673396` |
| `restore-me` | passed | `01a21bba-f93e-7eec-843a-46a172b540d0` |
| `restore-connections` | passed | `01a21bbb-898a-76ca-a929-e9a8f9d20c44` |
| `me-prefs-after-restore` | passed | `01a21bbc-1b5b-7036-86cc-80b35d0f30c2` |
| `uninstall-connections` | passed | `01a21bbc-277f-762c-b6fe-e0123f09a50d` |
| `me-consistent-without-connections` | passed | `01a21bbc-42c9-78bb-a5b7-c0ca4d4195c2` |
| `upgrade-released-core` | passed | `01a21bbd-9513-7f9b-b1d7-f9a9a89a7ec3` |
| `upgrade-enable-modules` | passed | `01a21bbf-5427-7564-9e5d-33e264557545` |
| `up-host-bounds` | passed | `01a21bc0-dcae-7bb6-a393-20fde2cf388b` |

## Criteria

| Criterion | Proof | Tests | Runs | Note |
| --- | --- | --- | --- | --- |
| ME-01-A1 | Module test + joint test | `tests/test_shell_pages.py::test_overview_shows_a_tile_per_visible_module_and_greys_the_others`<br>`tests/test_wiring.py::test_studio_and_data_appear_with_their_settings_and_my_data`<br>`tests/test_names.py::test_tile_card_navigation_and_data_page_use_the_catalog_name` | `ci:52406209879`<br>stack part: release-candidate joint run<br>deferred until Studio and Data are released | Real Assistant, Flow, Studio and Data: joint test. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-01-A2 | Module test | `tests/test_shell_pages.py::test_me_01_a2_a_module_removed_and_rendered_again_leaves_me_and_the_rest_unchanged`<br>`tests/test_shell_pages.py::test_a_module_left_out_of_the_catalog_disappears_without_restart`<br>`tests/test_wiring.py::test_without_assistant_in_the_registry_its_pages_are_gone_and_the_rest_works` | `ci:52406209879` | Catalog and registry rendered anew while the area runs. |
| ME-01-A3 | Module test + joint test | `tests/test_wiring.py::test_me_01_a3_a_word_only_in_a_studio_group_title_leads_to_that_group`<br>`tests/test_shell_pages.py::test_search_finds_a_group_by_its_title`<br>`tests/test_modules.py::test_search_finds_titles_and_hints_of_all_modules` | `ci:52406209879`<br>deferred until Studio and Data are released | A group of the real Studio: joint test. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-02-A1 | Module test + joint test | `tests/test_modules.py::test_save_puts_the_whole_group_with_if_match`<br>`tests/test_platform_settings.py::test_a_change_in_me_is_what_flow_reads_without_a_new_sign_in` | `ci:52406209879`<br>stack part: release-candidate joint run<br>deferred until Studio and Data are released | The value read back in each real module: joint test. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-02-A2 | Module test | `tests/test_modules.py::test_conflict_412_shows_a_clear_message_and_reloads`<br>`tests/test_platform_settings.py::test_the_second_window_gets_a_conflict_and_the_first_value_stays` | `ci:52406209879` |  |
| ME-02-A3 | Module test | `tests/test_modules.py::test_invalid_input_is_not_sent_and_errors_are_linked`<br>`tests/test_modules.py::test_module_422_errors_are_shown_per_field_from_the_catalogue`<br>`tests/test_platform_settings.py::test_a_value_out_of_bounds_is_refused_and_named` | `ci:52406209879` |  |
| ME-02-A4 | Module test | `tests/test_modules.py::test_reset_writes_the_declared_defaults`<br>`tests/test_modules.py::test_undo_writes_the_previous_values_back`<br>`tests/test_platform_settings.py::test_reset_writes_the_defaults_and_undo_brings_the_values_back` | `ci:52406209879` |  |
| ME-03-A1 | Module test + joint test | `tests/test_memory.py::test_the_list_shows_each_entry_with_text_label_origin_and_expiry`<br>`tests/test_memory.py::test_an_empty_memory_shows_the_modules_hint` | `ci:52406209879`<br>stack part: release-candidate joint run | Entries made through a conversation with the real assistant: joint test. |
| ME-03-A2 | Module test | `tests/test_memory.py::test_300_entries_are_reached_page_by_page`<br>`tests/test_memory.py::test_the_search_finds_exactly_the_entry_with_the_word`<br>`tests/test_memory.py::test_a_search_of_one_character_is_refused_before_the_module`<br>`tests/test_memory.py::test_a_page_token_outside_its_form_is_refused` | `ci:52406209879` |  |
| ME-03-A3 | Module test + joint test | `tests/test_memory.py::test_markup_in_an_entry_is_shown_as_plain_text`<br>`tests/test_render.py::test_security_headers` | `ci:52406209879`<br>stack part: release-candidate joint run | Browser console without a CSP violation: joint test. |
| ME-03-A4 | Module test | `tests/test_memory.py::test_another_person_sees_none_of_annas_entries` | `ci:52406209879` |  |
| ME-03-A5 | Module test | `tests/test_memory.py::test_the_list_shows_each_entry_with_text_label_origin_and_expiry` | `ci:52406209879` | Criterion of the module specification: the label as a sentence. |
| ME-04-A1 | Module test + joint test | `tests/test_memory.py::test_a_correction_is_stored_and_used_by_the_assistant`<br>`tests/test_memory.py::test_the_export_shows_the_corrected_wording_and_no_deleted_entry`<br>`tests/test_memory.py::test_the_receipt_of_a_correction_says_changed`<br>`tests/test_memory.py::test_a_correction_of_an_entry_changed_meanwhile_writes_nothing`<br>`tests/test_memory.py::test_a_correction_is_checked_before_it_reaches_the_module`<br>`tests/test_memory.py::test_a_locked_entry_is_only_deleted` | `ci:52406209879`<br>stack part: release-candidate joint run | The answer of the real assistant uses the new wording: joint test. |
| ME-04-A2 | Module test | `tests/test_memory.py::test_a_refused_correction_names_the_reason_and_keeps_the_old_wording` | `ci:52406209879` |  |
| ME-04-A3 | Joint test | `tests/test_memory.py::test_a_correction_is_stored_and_used_by_the_assistant` | `ci:52406209879`<br>stack part: release-candidate joint run | The audit row is written by the assistant; read there in the joint test. |
| ME-04-A4 | Module test | `tests/test_memory.py::test_the_receipt_of_a_correction_says_changed`<br>`tests/test_states.py::test_a_v2_write_is_taken_back_with_the_modules_undo_token` | `ci:52406209879` | Criterion of the module specification: receipt with undo. |
| ME-05-A1 | Module test + joint test | `tests/test_memory.py::test_deleting_one_entry_asks_first_and_names_it`<br>`tests/test_memory.py::test_a_confirmed_deletion_is_gone_from_list_and_assistant`<br>`tests/test_memory.py::test_the_export_shows_the_corrected_wording_and_no_deleted_entry` | `ci:52406209879`<br>stack part: release-candidate joint run | The answer of the real assistant without the entry: joint test. |
| ME-05-A2 | Module test | `tests/test_memory.py::test_deleting_everything_needs_a_fresh_sign_in_first`<br>`tests/test_memory.py::test_after_a_fresh_sign_in_everything_is_deleted_with_a_receipt`<br>`tests/test_memory.py::test_a_new_entry_in_between_asks_again_with_the_new_number`<br>`tests/test_memory.py::test_the_modules_own_check_of_the_sign_in_is_the_control` | `ci:52406209879` |  |
| ME-05-A3 | Module test | `tests/test_memory.py::test_cancelling_deletes_nothing` | `ci:52406209879` |  |
| ME-05-A4 | Joint test | — | stack part: release-candidate joint run | Restore of the stack from a backup; the assistant applies its erasure journal again. |
| ME-06-A1 | Module test + joint test | `tests/test_reminders.py::test_the_list_shows_text_next_time_with_weekday_repetition_and_state` | `ci:52406209879`<br>stack part: release-candidate joint run | Reminders created by talking to the real assistant: joint test. |
| ME-06-A2 | Module test + joint test | `tests/test_reminders.py::test_a_new_time_is_what_the_assistant_delivers`<br>`tests/test_reminders.py::test_a_time_in_the_past_is_refused_before_the_module`<br>`tests/test_reminders.py::test_the_edit_form_holds_the_current_values`<br>`tests/test_reminders.py::test_a_change_of_a_reminder_changed_meanwhile_writes_nothing` | `ci:52406209879`<br>stack part: release-candidate joint run | Delivery within 3 to 5 minutes over the preferred channel: joint test. |
| ME-06-A3 | Module test + joint test | `tests/test_reminders.py::test_cancelling_asks_first_and_names_every_future_date`<br>`tests/test_reminders.py::test_a_cancelled_reminder_leaves_planned_and_is_not_delivered`<br>`tests/test_reminders.py::test_a_reminder_changed_after_its_dialog_was_shown_is_not_cancelled`<br>`tests/test_reminders.py::test_restoring_brings_a_cancelled_reminder_back_to_planned`<br>`tests/test_reminders.py::test_an_action_the_state_does_not_allow_is_not_sent` | `ci:52406209879`<br>stack part: release-candidate joint run | Nothing delivered at the next due time: joint test. |
| ME-06-A4 | Module test | `tests/test_reminders.py::test_a_reminder_on_arrival_shows_its_occasion_instead_of_a_time` | `ci:52406209879` |  |
| ME-06-A5 | Module test | `tests/test_reminders.py::test_a_delivered_reminder_waits_with_time_channel_and_late_sentence`<br>`tests/test_reminders.py::test_a_delivered_reminder_is_done_or_comes_again_in_an_hour` | `ci:52406209879` |  |
| ME-06-A6 | Module test | `tests/test_reminders.py::test_restoring_brings_a_cancelled_reminder_back_to_planned` | `ci:52406209879` | Criterion of the module specification: restore after cancelling. |
| ME-06-A7 | Module test | `tests/test_reminders.py::test_a_held_reminder_warns_and_leads_to_the_authorisations` | `ci:52406209879` | Criterion of the module specification: held for a missing authorisation. |
| ME-07-A1 | Module test | `tests/test_notifications.py::test_the_page_shows_one_group_with_the_five_fields`<br>`tests/test_notifications.py::test_values_are_stored_exactly` | `ci:52406209879` |  |
| ME-07-A2 | Module test + joint test | `tests/test_contract_v2.py::test_two_reachability_declarations_stop_the_render_naming_both_modules`<br>`tests/test_contract_v2.py::test_a_registry_with_two_reachability_declarations_keeps_the_last_valid_state`<br>`tests/test_contract_v2.py::test_one_reachability_declaration_is_read` | `ci:52406209879`<br>stack part: release-candidate joint run | The area refuses such a registry with a message naming both modules and keeps its last valid state. The core's render step itself: joint test. |
| ME-07-A3 | Joint test | `tests/test_prefs.py::test_notify_accounts_read_exactly_the_notification_fields_and_time_zone` | `ci:52406209879`<br>stack part: release-candidate joint run | Delivery of a Flow notice and an assistant reminder by mail. |
| ME-07-A4 | Joint test | `tests/test_prefs.py::test_notify_accounts_read_exactly_the_notification_fields_and_time_zone` | `ci:52406209879`<br>stack part: release-candidate joint run | Delivery of both in the chat. |
| ME-07-A5 | Joint test | `tests/test_notifications.py::test_quiet_hours_off_keep_their_times_and_days`<br>`tests/test_prefs.py::test_quiet_hours_may_run_over_midnight_and_be_switched_off` | `ci:52406209879`<br>stack part: release-candidate joint run | Nothing delivered during quiet hours, both afterwards. |
| ME-07-A6 | Joint test | `tests/test_notifications.py::test_the_page_shows_one_group_with_the_five_fields` | `ci:52406209879`<br>stack part: release-candidate joint run | Fallback to the chat after the deadline. |
| ME-07-A7 | Module test | `tests/test_notifications.py::test_a7_a_switched_off_channel_cannot_be_chosen`<br>`tests/test_notifications.py::test_a7_a_chosen_channel_that_is_switched_off_shows_the_hint_and_the_effective_channel`<br>`tests/test_notifications.py::test_a7_without_a_fallback_the_hint_names_my_tasks_and_reminders`<br>`tests/test_notifications.py::test_a7_a_form_that_chooses_a_switched_off_channel_is_refused_before_sending`<br>`tests/test_notifications.py::test_a7_a_switch_between_reading_and_saving_is_refused_by_the_store`<br>`tests/test_notifications.py::test_a7_leaving_a_switched_off_channel_saves`<br>`tests/test_notifications.py::test_a7_a_stored_switched_off_channel_does_not_block_other_fields`<br>`tests/test_notifications.py::test_a7_a_missing_channel_is_only_kept_when_its_stored_value_is_switched_off`<br>`tests/test_notifications.py::test_a7_a_refused_save_reads_the_channel_states_once`<br>`tests/test_prefs_channels.py::test_a7_the_person_reads_the_switched_off_channel_and_the_effective_one`<br>`tests/test_prefs_channels.py::test_a7_without_an_enabled_fallback_nothing_is_delivered_through_a_channel`<br>`tests/test_prefs_channels.py::test_a7_choosing_a_switched_off_channel_is_refused`<br>`tests/test_prefs_channels.py::test_a7_a_kept_choice_does_not_block_other_changes` | `ci:52406209879` | Operator setting `PREFS_DISABLED_CHANNELS`, set by stand-in in the tests. |
| ME-07-A8 | Module test + joint test | `tests/test_prefs_channel_test.py::test_a_verified_address_gets_exactly_one_text_mail`<br>`tests/test_prefs_channel_test.py::test_the_address_comes_from_the_token_never_from_the_request`<br>`tests/test_prefs_channel_test.py::test_without_a_verified_address_nothing_is_sent`<br>`tests/test_prefs_channel_test.py::test_the_fourth_call_within_ten_minutes_is_refused_and_sends_nothing`<br>`tests/test_prefs_channel_test.py::test_quiet_hours_now_do_not_hold_the_test_mail_back`<br>`tests/test_prefs_channel_test.py::test_every_call_leaves_one_row_without_address_subject_or_text`<br>`tests/test_notifications.py::test_a8_the_mail_button_shows_only_when_the_channel_is_enabled`<br>`tests/test_notifications.py::test_a8_the_chat_button_shows_only_with_the_assistant_and_the_channel_on`<br>`tests/test_notifications.py::test_a8_the_mail_test_goes_through_prefs_with_the_persons_token`<br>`tests/test_notifications.py::test_a8_the_chat_test_calls_the_assistant_never_prefs`<br>`tests/test_notifications.py::test_a8_the_limit_is_shown_at_the_channel`<br>`tests/test_notifications.py::test_a8_a_relay_that_does_not_answer_is_shown_at_the_mail_channel`<br>`tests/test_notifications.py::test_a8_an_assistant_that_does_not_answer_is_shown_at_the_chat_channel`<br>`tests/test_notifications.py::test_a8_each_button_use_leaves_one_audit_row_without_content` | `ci:52406209879`<br>stack part: release-candidate joint run | Criterion of the module specification. Module tests: the buttons, the mail from `prefs` to the verified address through an SMTP sink, the limit of 3 per 10 minutes in `prefs-db`, the messages at the channel and the audit rows; the chat route of the assistant is a stand-in here and is proven by the assistant's own module tests (papaia-assist, `tests/api/test_channel_test.py` at `e025e68`). Arrival within 60 s in the test mailbox and in the chat (relay of the core, assistant route): joint test. |
| ME-09-A1 | Module test + joint test | `tests/test_data.py::test_summary_shows_categories_with_counts_purpose_and_retention`<br>`tests/test_purpose_retention.py::test_every_category_of_every_connected_module_states_purpose_and_retention`<br>`tests/test_purpose_retention.py::test_a_summary_without_purpose_or_retention_fails_the_contract`<br>`tests/test_purpose_retention.py::test_meine_daten_shows_the_recorded_purpose_and_retention`<br>`tests/test_names.py::test_services_without_single_view_read_service_dash_data_and_a_sentence` | `ci:52406209879`<br>stack part: release-candidate joint run | Counts against the test data of the real modules: joint test. |
| ME-09-A2 | Module test + joint test | `tests/test_data.py::test_services_without_overview_are_named_with_the_way_to_information`<br>`tests/test_privacy_docs.py::test_core_services_without_overview_are_requests_in_the_table` | `ci:52406209879`<br>stack part: release-candidate joint run | Comparison with the services running in the stack: joint test. |
| ME-09-A3 | Module test | `tests/test_data.py::test_module_down_marks_the_overview_incomplete`<br>`tests/test_data_erase.py::test_a_stopped_module_is_named_and_offers_nothing` | `ci:52406209879` |  |
| ME-10-A1 | Module test | `tests/test_data.py::test_export_is_a_streamed_zip_with_one_json_per_module`<br>`tests/test_data.py::test_build_archive_names_the_services_that_are_not_connected` | `ci:52406209879` |  |
| ME-10-A2 | Module test + joint test | `tests/test_rights.py::test_export_contains_only_the_own_data`<br>`tests/test_separation.py::test_no_page_search_or_export_shows_a_marker_of_another_person` | `ci:52406209879`<br>stack part: release-candidate joint run | Marker words of B in the real modules: joint test. |
| ME-10-A3 | Module test + joint test | `tests/test_data.py::test_nothing_of_the_export_is_stored`<br>`tests/test_separation.py::test_a_full_run_leaves_no_content_on_disk_or_in_any_log` | `ci:52406209879`<br>stack part: release-candidate joint run | File system of the running container: joint test. |
| ME-10-A4 | Module test | `tests/test_data.py::test_oversized_module_export_is_left_out_and_said_so`<br>`tests/test_data.py::test_a_deeply_nested_export_marks_that_module_invalid_and_the_rest_is_kept` | `ci:52406209879` |  |
| ME-10-A5 | Module test + joint test | `tests/test_data.py::test_the_index_of_the_archive_follows_its_format_description`<br>`tests/test_data.py::test_the_format_description_of_the_index_refuses_what_it_does_not_name`<br>`tests/test_fresh_login.py::test_the_memory_export_follows_its_format_description` | `ci:52406209879`<br>stack part: release-candidate joint run | The area's own files are described in `docs/schemas/`. The `<module>.json` files against the schemas in the module repositories: joint test. |
| ME-11-A1 | Module test | `tests/test_data_erase.py::test_the_module_page_shows_the_form_of_deletion_per_category`<br>`tests/test_data_erase.py::test_the_overview_leads_to_the_page_of_each_module`<br>`tests/test_data_erase.py::test_the_overview_shows_one_accessible_table_per_module`<br>`tests/test_data_erase.py::test_every_module_on_my_data_is_closed_until_opened`<br>`tests/test_data_erase.py::test_business_records_show_only_kind_count_and_purpose`<br>`tests/test_data_erase.py::test_business_records_offer_neither_correction_nor_deletion`<br>`tests/test_data_erase.py::test_business_records_link_into_the_module_when_the_catalog_names_it`<br>`tests/test_data_erase.py::test_the_link_into_the_module_honours_a_new_tab`<br>`tests/test_data_erase.py::test_values_that_differ_between_categories_are_columns`<br>`tests/test_data_erase.py::test_the_page_of_business_records_offers_neither_correction_nor_deletion`<br>`tests/test_data_erase.py::test_the_module_page_keeps_columns_only_for_what_differs` | `ci:52406209879` |  |
| ME-11-A2 | Module test | `tests/test_data_erase.py::test_deleting_a_category_asks_first_and_shows_the_count`<br>`tests/test_data_erase.py::test_a_deletion_answers_a_receipt_per_module_and_the_journal_holds_it`<br>`tests/test_data_erase.py::test_an_old_sign_in_asks_for_a_fresh_one_and_sends_nothing`<br>`tests/test_data_erase.py::test_the_receipt_is_shown_once`<br>`tests/test_data_erase.py::test_the_modules_own_check_of_the_sign_in_is_the_control` | `ci:52406209879` |  |
| ME-11-A3 | Module test | `tests/test_data_erase.py::test_a_request_is_registered_and_the_text_is_prepared`<br>`tests/test_data_erase.py::test_without_a_route_in_the_module_the_request_is_guided_and_nothing_is_sent`<br>`tests/test_data_erase.py::test_a_correction_is_requested_the_same_way` | `ci:52406209879` |  |
| ME-11-A4 | Module test + joint test | `tests/test_data_erase.py::test_without_a_contact_the_page_says_so` | `ci:52406209879`<br>stack part: release-candidate joint run | The warning of the installer's check: joint test. |
| ME-12-A1 | Module test | `tests/test_connections.py::test_each_catalog_connection_is_a_card_of_the_same_build` | `ci:52406209879` |  |
| ME-12-A2 | Module test + joint test | `tests/test_connections.py::test_probe_add_on_appears_and_disappears_with_the_catalog` | `ci:52406209879`<br>stack part: release-candidate joint run | Installation of a real add-on: joint test. |
| ME-12-A3 | Module test + joint test | `tests/test_connections.py::test_probe_add_on_appears_and_disappears_with_the_catalog` | `ci:52406209879`<br>stack part: release-candidate joint run | Removal of a real add-on: joint test. |
| ME-12-A4 | Module test | `tests/test_connections.py::test_no_access_shows_the_card_without_any_names_of_the_system` | `ci:52406209879` |  |
| ME-12-A5 | Module test | `tests/test_connections.py::test_each_catalog_connection_is_a_card_of_the_same_build` | `ci:52406209879` | Criterion of the module specification: no technical names. |
| ME-13-A1 | Not in 0.1.0 | — | — | Adding an account is done at the connection registry, not in this area: not part of Me 0.1.0. |
| ME-13-A2 | Module test + joint test | `tests/test_registry_mandates.py::test_me_13_a2_the_page_shows_each_account_its_modules_and_the_last_uses`<br>`tests/test_registry_mandates.py::test_me_13_a2_after_ending_the_row_is_gone_with_a_status_and_one_audit_row`<br>`tests/test_registry_mandates.py::test_me_13_a2_after_ending_module_x_its_use_fails_and_module_y_keeps_working` | `ci:52406209879`<br>`joint:me-connections-reads-granted`<br>`joint:me-connections-delete-approved`<br>stack part: release-candidate joint run | Me holds the reading and ending access to the real registry in the joint run. The page with the accounts of the real registry and the refused use by the real module after the end (page case `P31-me-lists-and-ends`): joint test. |
| ME-13-A3 | Not in 0.1.0 | — | — | Deleting an account is done at the connection registry, not in this area: not part of Me 0.1.0. |
| ME-13-A4 | Module test + joint test | `tests/test_registry_mandates.py::test_me_13_a4_ben_sees_neither_annas_accounts_nor_her_uses`<br>`tests/test_registry_mandates.py::test_me_13_a4_ben_cannot_end_annas_delegation` | `ci:52406209879`<br>`joint:me-connections-reads-granted`<br>stack part: release-candidate joint run | Me holds the reading access to the real registry in the joint run. The registry's own separation of persons on the page (page case `P31-me-foreign-person`): joint test. |
| ME-14-A1 | Module test + joint test | `tests/test_delegations.py::test_the_page_lists_each_purpose_per_module_with_grant_last_use_and_end`<br>`tests/test_purpose_retention.py::test_the_area_asks_each_holder_where_its_real_declaration_and_routes_say` | `ci:52406209879`<br>stack part: release-candidate joint run | Scheduled run and deputy held by the real Flow: joint test. |
| ME-14-A2 | Module test + joint test | `tests/test_delegations.py::test_revocation_without_fresh_sign_in_stops_a_waiting_run_within_300_s`<br>`tests/test_purpose_retention.py::test_flow_lists_the_delegation_it_holds_for_the_person`<br>`tests/test_purpose_retention.py::test_flow_delegation_is_revoked_per_purpose_without_a_fresh_sign_in`<br>`tests/test_purpose_retention.py::test_another_persons_delegation_is_refused_and_audited`<br>`tests/test_purpose_retention.py::test_the_assistants_delegation_is_withdrawn_per_purpose` | `ci:52406209879`<br>stack part: release-candidate joint run | The assistant's next order fails without access in the target system: joint test. |
| ME-14-A3 | Joint test | — | stack part: release-candidate joint run | Flow ends the scheduled run in the person's name. |
| ME-14-A4 | Module test | `tests/test_delegations.py::test_me_14_a4_each_connected_system_names_its_service_identities_as_information`<br>`tests/test_delegations.py::test_me_14_a4_without_delegations_the_services_still_show_beside_the_empty_state`<br>`tests/test_delegations.py::test_me_14_a4_without_a_service_identity_in_the_catalog_there_is_no_such_section`<br>`tests/test_delegations.py::test_me_14_a4_the_services_read_in_english`<br>`tests/test_delegations.py::test_me_14_a4_service_identities_are_read_from_the_catalog_entries_only` | `ci:52406209879` |  |
| ME-14-A5 | Module test | `tests/test_delegations.py::test_grant_and_renew_lead_to_the_holders_grant_page_with_return_to`<br>`tests/test_delegations.py::test_revocation_without_fresh_sign_in_stops_a_waiting_run_within_300_s`<br>`tests/test_purpose_retention.py::test_flow_delegation_is_revoked_per_purpose_without_a_fresh_sign_in` | `ci:52406209879` |  |
| ME-15-A1 | Module test | `tests/test_connections.py::test_rights_are_shown_without_content`<br>`tests/test_connections.py::test_rights_follow_the_answer_and_nothing_else` | `ci:52406209879` |  |
| ME-15-A2 | Module test | `tests/test_connections.py::test_a_withdrawn_right_shows_on_the_next_load` | `ci:52406209879` |  |
| ME-15-A3 | Module test + joint test | `tests/test_connections.py::test_rights_are_asked_with_the_persons_token_for_exactly_that_connection` | `ci:52406209879`<br>stack part: release-candidate joint run | The person in the log of the target system: joint test. |
| ME-15-A4 | Module test | `tests/test_connections.py::test_a_connection_without_rights_information_says_so` | `ci:52406209879` |  |
| ME-17-A1 | Module test + joint test | `tests/test_contract_v2.py::test_a_new_module_appears_without_a_restart` | `ci:52406209879`<br>stack part: release-candidate joint run | The add-on uses the changed value: joint test. |
| ME-17-A2 | Module test | `tests/test_shell_pages.py::test_an_unknown_field_type_shows_the_group_read_only_with_a_link_into_the_add_on`<br>`tests/test_shell_pages.py::test_without_a_surface_of_the_module_the_note_names_it_without_a_link`<br>`tests/test_registry.py::test_unknown_field_type_makes_the_group_read_only` | `ci:52406209879` | Contract version 2 refuses an unknown type by schema (ME-18-A2); the case is a version 1 declaration or a newer generation. |
| ME-18-A1 | Module test | `tests/test_contract_v2.py::test_the_v2_schema_is_the_kits_and_the_repo_keeps_no_copy`<br>`tests/test_contract_v2.py::test_every_valid_kit_declaration_is_read_and_served` | `ci:52406209879` | Schema and contract text live in the kit; the area keeps no copy. |
| ME-18-A2 | Module test | `tests/test_contract_v2.py::test_every_invalid_kit_declaration_is_refused_at_its_place`<br>`tests/test_contract_v2.py::test_a_refused_declaration_names_file_and_place_and_leaves_the_others`<br>`tests/test_contract_v2.py::test_an_invalid_registry_file_keeps_the_last_valid_state` | `ci:52406209879` |  |
| ME-18-A3 | Module test | `tests/test_contract_v2.py::test_v1_and_v2_modules_are_served_side_by_side`<br>`tests/test_contract_v2.py::test_a_v2_module_is_read_with_its_collections`<br>`tests/test_contract_v2.py::test_an_item_is_created_in_a_v2_collection_from_its_page`<br>`tests/test_contract_v2.py::test_the_eight_level_scale_has_a_title_from_the_kit` | `ci:52406209879` |  |
| ME-18-A4 | Module test | `tests/test_contract_v2.py::test_a_newer_generation_is_shown_read_only_with_its_reason` | `ci:52406209879` |  |
| ME-18-A5 | Module test | `tests/test_contract_v2.py::test_runtime_entries_follow_the_kit_vectors`<br>`tests/test_contract_v2.py::test_a_widening_runtime_entry_makes_the_group_read_only` | `ci:52406209879` |  |
| ME-19-A1 | Module test | `tests/test_acceptance.py::test_module_check_passes_against_a_module_that_keeps_the_contract`<br>`tests/test_acceptance.py::test_module_check_fails_when_a_stale_version_is_not_refused`<br>`tests/test_acceptance.py::test_module_check_fails_without_a_fresh_sign_in`<br>`tests/test_acceptance.py::test_module_check_cli_ends_with_failed_and_never_prints_the_token` | `ci:52406209879` |  |
| ME-19-A2 | Joint test | — | stack part: release-candidate joint run<br>deferred until Studio and Data are released | The check program against Assistant, Flow, Studio, Data and the register. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-19-A3 | Joint test | — | stack part: release-candidate joint run | A step of the CI of each module repository; its green run is the evidence. |
| ME-20-A1 | Module test + joint test | `tests/test_wiring.py::test_studio_and_data_appear_with_their_settings_and_my_data` | `ci:52406209879`<br>deferred until Studio and Data are released | Comparison with the settings pages of the real Studio and Data: joint test. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-20-A2 | Module test + joint test | `tests/test_wiring.py::test_studio_and_data_appear_with_their_settings_and_my_data` | `ci:52406209879`<br>deferred until Studio and Data are released | An app in Studio and a saved analysis in Data: joint test. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-22-A1 | Release evidence | `tests/test_check_release.py::test_the_release_builds_both_architectures_with_sbom`<br>`tests/test_check_release.py::test_the_release_signs_and_verifies_by_digest`<br>`tests/test_check_release.py::test_the_signatures_go_to_the_repository_the_core_reads`<br>`tests/test_release_dry_run.py::test_the_dry_run_takes_the_release_steps_in_order` | `ci:52406209879`<br>release-day evidence (owner step) | `docker pull` of the image pinned in the core on a host without a local build. The release workflow and its dry run are tested now; the pull of the published image is shown on the release day. |
| ME-22-A2 | Release evidence | `tests/test_first_release.py::test_the_tag_of_the_current_release_passes_the_release_check`<br>`tests/test_check_release.py::test_a_tag_with_its_changelog_section_passes`<br>`tests/test_check_release.py::test_a_tag_without_the_license_list_fails`<br>`tests/test_check_release.py::test_a_tag_without_a_changelog_section_fails` | `ci:52406209879`<br>release-day evidence (owner step) | The tag itself is made at release time; the release check of the tag is tested now. |
| ME-22-A3 | Module test | `tests/test_check_release.py::test_the_release_runs_only_for_version_tags`<br>`tests/test_check_release.py::test_every_release_job_is_guarded_by_the_tag_ref`<br>`tests/test_check_release.py::test_ci_never_publishes` | `ci:52406209879` | The registry history is release evidence. |
| ME-23-A1 | Module test + joint test | `tests/test_check_contract.py::test_this_repository_names_one_generation_and_one_record`<br>`tests/test_check_contract.py::test_the_docs_name_the_record_the_generation_and_the_pinned_state`<br>`tests/test_check_contract.py::test_an_old_reference_to_the_contract_fails_the_run`<br>`tests/test_check_contract.py::test_another_record_number_in_the_docs_fails_the_run`<br>`tests/test_check_contract.py::test_a_record_copy_of_another_number_fails_the_run`<br>`tests/test_check_contract.py::test_two_generations_for_the_area_in_the_core_text_fail_the_run`<br>`tests/test_check_contract.py::test_the_cores_table_at_the_pinned_commit_agrees_with_the_record` | `ci:52406209879`<br>stack part: release-candidate joint run | `make check-contract` against the pinned copy of papaia ADR 0020 (`tests/golden/core/`); with `CORE=<checkout>` also against the core's `ADDON_API` at the pinned commit. The docs of `papaia-assist`: joint test. |
| ME-23-A2 | Joint test | — | `joint:install-setup`<br>`joint:install-me`<br>`joint:install-start`<br>`joint:install-healthy`<br>`joint:me-sign-in` | Fresh installation from the integration state with the profile `me`: installed, started and ready without a manual step, sign-in works (joint run). |
| ME-24-A1 | Module test + joint test | `tests/test_wiring.py::test_with_assistant_in_the_registry_its_groups_show` | `ci:52406209879`<br>stack part: release-candidate joint run | The real assistant: joint test. |
| ME-24-A2 | Module test + joint test | `tests/test_transport.py::test_the_module_context_always_checks_certificate_and_name`<br>`tests/test_transport.py::test_plain_http_is_used_only_when_declared_and_never_under_kritis` | `ci:52406209879`<br>stack part: release-candidate joint run | Capture in the module network under `kritis`: joint test. |
| ME-24-A3 | Module test | `tests/test_wiring.py::test_without_assistant_in_the_registry_its_pages_are_gone_and_the_rest_works` | `ci:52406209879` |  |
| ME-25-A1 | Module test + joint test | `tests/test_check_contract.py::test_this_repository_names_one_generation_and_one_record`<br>`tests/test_check_contract.py::test_the_docs_naming_another_generation_fail_the_run`<br>`tests/test_check_contract.py::test_a_manifest_naming_another_generation_fails_the_run`<br>`tests/test_check_contract.py::test_a_manifest_requiring_a_lower_generation_fails_the_run`<br>`tests/test_check_contract.py::test_a_record_naming_another_generation_fails_the_run`<br>`tests/test_check_contract.py::test_a_core_table_naming_another_generation_or_record_fails_the_run`<br>`tests/test_check_contract.py::test_the_cores_table_at_the_pinned_commit_agrees_with_the_record` | `ci:52406209879`<br>stack part: release-candidate joint run | Core text, Flow and Assist manifests and these docs name one generation. Studio's manifest: joint test. |
| ME-25-A2 | Joint test | — | stack part: release-candidate joint run<br>deferred until Studio and Data are released | `addon install` of Flow and Studio. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-26-A1 | Module test | `tests/test_wiring.py::test_the_check_passes_on_the_files_of_this_repository`<br>`tests/test_wiring.py::test_the_check_fails_on_an_unknown_and_on_a_missing_variable`<br>`tests/test_wiring.py::test_the_check_takes_the_core_files_with_the_contract_of_the_image` | `ci:52406209879` |  |
| ME-26-A2 | Module test + joint test | `tests/test_wiring.py::test_the_core_environment_starts_without_a_note_on_variables`<br>`tests/test_wiring.py::test_create_app_reads_the_environment_once_and_reports_it` | `ci:52406209879`<br>`joint:install-setup`<br>`joint:install-me`<br>`joint:install-start`<br>`joint:install-healthy`<br>`joint:me-sign-in`<br>stack part: release-candidate joint run | Start with the values the installer wrote: joint test (installed, started, ready, sign-in). The start log of the area with all modules installed: joint run of the release candidate. |
| ME-27-A1 | Module test + joint test | `tests/test_wiring.py::test_no_service_of_the_compose_file_publishes_a_host_port` | `ci:52406209879`<br>stack part: release-candidate joint run | List of running containers: joint test. |
| ME-27-A2 | Module test + joint test | `tests/test_wiring.py::test_direct_port_access_is_a_separate_file_bound_to_the_loopback` | `ci:52406209879`<br>stack part: release-candidate joint run | Call from a second host: joint test. |
| ME-27-A3 | Module test + joint test | `tests/test_headers.py::test_every_page_carries_the_security_headers`<br>`tests/test_headers.py::test_every_cookie_of_the_area_is_secure_samesite_and_httponly`<br>`tests/test_headers.py::test_the_header_check_fails_on_inline_script_and_on_foreign_frames`<br>`tests/test_headers.py::test_the_cookie_check_fails_on_each_missing_attribute`<br>`tests/test_render.py::test_security_headers`<br>`tests/test_session_logout.py::test_session_cookie_is_httponly_secure_samesite_and_no_token_in_the_url` | `ci:52406209879`<br>stack part: release-candidate joint run | Every page of `ui/pages.yaml`. Headers and cookies as the edge proxy delivers them: joint test. |
| ME-27-A4 | Module test | `tests/test_modules.py::test_save_needs_csrf`<br>`tests/test_session_logout.py::test_a_writing_request_from_another_origin_is_refused`<br>`tests/test_session_logout.py::test_the_csrf_token_is_still_required_from_the_own_origin` | `ci:52406209879` | Criterion of the module specification: CSRF token per session. |
| ME-28-A1 | Joint test | — | stack part: release-candidate joint run<br>deferred until Studio and Data are released | The user menus of Manager, Assistant, Flow, Studio, Data and the chat. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-28-A2 | Module test | `tests/test_shell_pages.py::test_switcher_lists_exactly_the_visible_modules` | `ci:52406209879` |  |
| ME-28-A3 | Module test + joint test | `tests/test_wiring.py::test_the_address_of_the_area_comes_from_the_catalog` | `ci:52406209879`<br>stack part: release-candidate joint run | Links of the other modules after the new render: joint test. |
| ME-28-A4 | Module test + joint test | `tests/test_wiring.py::test_a_stopped_calling_module_gets_no_dead_link`<br>`tests/test_wiring.py::test_the_account_menu_of_the_area_without_a_catalog_has_no_dead_link` | `ci:52406209879`<br>stack part: release-candidate joint run | No dead link in the other modules: joint test. |
| ME-29-A1 | Release evidence | `tests/test_branch_rules.py::test_the_branch_rules_require_every_job_a_pull_request_runs` | release-day evidence (owner step) | Run list of all CI jobs for the commit pinned for acceptance, shown on the release day. `.github/branch-rules.yml` names every job a pull request runs; its test was added after the cited module CI run and runs in the CI of the release commit. The cited run is not green as a whole (see above). |
| ME-29-A2 | Module test | `tests/test_check_golden.py::test_the_records_of_flow_assistant_and_core_are_pinned_to_fixed_states`<br>`tests/test_check_golden.py::test_an_altered_copy_of_the_cores_records_fails_the_run`<br>`tests/test_check_golden.py::test_an_altered_copy_fails_the_run`<br>`tests/test_check_golden.py::test_the_pin_is_checked_against_the_pinned_commit_not_the_checkout` | `ci:52406209879` | `make check-golden` runs in the CI job lint. |
| ME-29-A3 | Module test | `tests/test_check_golden.py::test_the_copies_of_this_repository_match_their_pins`<br>`tests/test_check_golden.py::test_the_copy_of_flows_manifest_is_its_add_on_manifest_of_the_pinned_state`<br>`tests/test_check_golden.py::test_copies_of_two_states_of_one_module_fail_the_run` | `ci:52406209879` | All Flow copies come from one commit, the head of Flow's `releases/0.1.0` when they were taken. |
| ME-29-A4 | Release evidence | `tests/test_branch_rules.py::test_the_branch_rules_require_every_job_a_pull_request_runs` | release-day evidence (owner step) | Branch protection setting of the repository: `.github/branch-rules.yml` holds the rules (pull request or merge queue, squash, every job of a pull request required); the repository settings apply them when the repository becomes public on the release day. The test was added after the cited module CI run. |
| ME-30-A1 | Module test + joint test | `tests/test_exchange.py::test_each_issued_token_has_one_audience_lives_at_most_300_s_and_names_me` | `ci:52406209879`<br>`joint:me-sign-in`<br>`joint:me-prefs-saves`<br>`joint:me-connections-reads-granted`<br>stack part: release-candidate joint run | Exchange at the shared realm for every installed module: joint test. Preference store and connection registry in the joint run; the assistant and Flow in the joint run of the release candidate. |
| ME-30-A2 | Module test + joint test | `tests/test_exchange.py::test_two_audiences_or_an_unregistered_one_are_refused_before_any_request`<br>`tests/test_exchange.py::test_the_realm_stand_in_refuses_a_request_with_two_audiences` | `ci:52406209879`<br>stack part: release-candidate joint run | Refusal by the real sign-in service: joint test. |
| ME-30-A3 | Joint test | `tests/test_exchange.py::test_each_module_gets_a_token_with_exactly_its_own_audience` | `ci:52406209879`<br>stack part: release-candidate joint run | The assistant refuses a token exchanged for Flow. |
| ME-30-A4 | Joint test | — | stack part: release-candidate joint run | Client setting "full scope" off at the realm. |
| ME-30-A5 | Joint test | — | stack part: release-candidate joint run<br>deferred until Studio and Data are released | The same person in all modules. Deferred until Studio and Data are released: their part is proven then in the joint test with both modules (release notes of 0.1.0). |
| ME-31-A1 | Module test | `tests/test_acceptance.py::test_me_suite_passes_in_a_stub_stack`<br>`tests/test_acceptance.py::test_me_suite_fails_when_a_module_breaks_its_answers`<br>`tests/test_acceptance.py::test_me_suite_fails_with_a_wrong_password`<br>`tests/test_acceptance.py::test_me_suite_fails_when_the_area_does_not_answer` | `ci:52406209879` |  |
| ME-31-A2 | Joint test | — | stack part: release-candidate joint run | The suite in the integration stack after a new installation and after the upgrade. |
| ME-32-A1 | Module test | `tests/test_separation.py::test_no_page_search_or_export_shows_a_marker_of_another_person` | `ci:52406209879` |  |
| ME-32-A2 | Module test | `tests/test_separation.py::test_an_entry_of_another_person_is_not_found_like_an_unknown_one`<br>`tests/test_separation.py::test_an_unknown_address_answers_not_found_for_reading_too` | `ci:52406209879` |  |
| ME-32-A3 | Module test | `tests/test_separation.py::test_a_parameter_or_header_naming_another_person_changes_nothing` | `ci:52406209879` |  |
| ME-32-A4 | Module test | `tests/test_separation.py::test_the_next_person_in_the_same_browser_finds_nothing_of_the_one_before` | `ci:52406209879` |  |
| ME-33-A1 | Module test | `tests/test_fresh_login.py::test_me_33_a1_stale_sign_in_leads_through_a_fresh_one_and_runs_once`<br>`tests/test_fresh_login.py::test_me_33_a1_the_memory_export_holds_only_the_memory` | `ci:52406209879` |  |
| ME-33-A2 | Module test + joint test | `tests/test_fresh_login.py::test_me_33_a2_a_module_refusing_a_stale_token_is_not_bypassed`<br>`tests/test_fresh_login.py::test_me_33_a2_the_fresh_sign_in_reaches_the_module_token`<br>`tests/test_data_erase.py::test_the_modules_own_check_of_the_sign_in_is_the_control` | `ci:52406209879`<br>stack part: release-candidate joint run | The real module API refuses: joint test. |
| ME-33-A3 | Module test | `tests/test_fresh_login.py::test_me_33_a3_cancel_on_the_interstitial_page_returns_to_the_start`<br>`tests/test_fresh_login.py::test_me_33_a3_cancel_at_the_provider_changes_nothing` | `ci:52406209879` |  |
| ME-34-A1 | Module test | `tests/test_separation.py::test_an_administrator_sees_only_her_own_records`<br>`tests/test_separation.py::test_no_address_lets_anyone_choose_another_person`<br>`tests/test_activity.py::test_unknown_or_bad_parameters_are_refused` | `ci:52406209879` |  |
| ME-34-A2 | Module test | `tests/test_separation.py::test_a_session_the_administration_took_over_is_refused_and_audited`<br>`tests/test_separation.py::test_a_refresh_that_names_an_acting_identity_ends_the_session` | `ci:52406209879` |  |
| ME-34-A3 | Joint test | — | stack part: release-candidate joint run | The module APIs for memory and reminders with the administrator's own token. |
| ME-34-A4 | Module test | `tests/test_separation.py::test_the_operations_guide_names_the_remaining_ways` | `ci:52406209879` |  |
| ME-35-A1 | Module test + joint test | `tests/test_activity.py::test_no_token_value_or_period_reaches_the_logs`<br>`tests/test_separation.py::test_a_full_run_leaves_no_content_on_disk_or_in_any_log` | `ci:52406209879`<br>stack part: release-candidate joint run | Search of the log after the suite of ME-31: joint test. |
| ME-35-A2 | Module test + joint test | `tests/test_activity.py::test_own_writes_appear_newest_first_with_their_reference`<br>`tests/test_data_erase.py::test_a_malformed_request_form_is_refused`<br>`tests/test_data_erase.py::test_a_malformed_erase_form_is_refused` | `ci:52406209879`<br>stack part: release-candidate joint run | The row in each module's log: joint test. |
| ME-35-A3 | Module test | `tests/test_privacy_docs.py::test_no_metric_and_no_per_person_route_exists` | `ci:52406209879` |  |
| ME-35-A4 | Module test | `tests/test_privacy_docs.py::test_the_operations_guide_names_purpose_fields_and_retention_of_the_access_log` | `ci:52406209879` | `docs/betrieb-installation-upgrade-sicherung.md`; the fields are compared with the rows the code writes. |
| ME-36-A1 | Module test + joint test | `tests/test_separation.py::test_the_container_runs_read_only_without_a_volume`<br>`tests/test_privacy_docs.py::test_storage_matches_the_compose_file` | `ci:52406209879`<br>stack part: release-candidate joint run | Settings of the running container: joint test. |
| ME-36-A2 | Joint test | — | stack part: release-candidate joint run | Restart of the area after the suite; all values come from the modules. |
| ME-36-A3 | Module test | `tests/test_separation.py::test_pages_with_personal_data_forbid_every_cache` | `ci:52406209879` |  |
| ME-37-A1 | Module test | `tests/test_privacy_docs.py::test_rights_per_module_and_category_have_no_empty_cell`<br>`tests/test_privacy_docs.py::test_rights_table_covers_articles_15_to_21` | `ci:52406209879` |  |
| ME-37-A2 | Joint test | — | stack part: release-candidate joint run | Every row of the rights table that names the area, run once at the stack. |
| ME-37-A3 | Module test | `tests/test_privacy_docs.py::test_the_draft_record_of_processing_names_purpose_storage_and_log_fields` | `ci:52406209879` | Section 5 of `docs/privacy/mein-bereich.md`. |
| ME-40-A1 | Module test + joint test | `tests/test_shell_pages.py::test_texts_of_the_area_use_the_glossary_words`<br>`tests/test_wording.py::test_no_text_of_this_repository_uses_the_replaced_display_name` | `ci:52406209879`<br>stack part: release-candidate joint run | Manager, modules and the core's docs: joint test. |
| ME-40-A2 | Module test | `tests/test_shell_pages.py::test_frame_words_are_those_of_the_glossary`<br>`tests/test_shell_pages.py::test_texts_of_the_area_use_the_glossary_words` | `ci:52406209879` |  |
| ME-40-A3 | Module test | `tests/test_shell_pages.py::test_english_pages_show_no_german_text_and_german_pages_no_english`<br>`tests/test_i18n.py::test_every_message_has_a_german_translation` | `ci:52406209879` |  |
| ME-41-A1 | Module test | `tests/test_shell_pages.py::test_the_area_keeps_no_copy_of_the_design_values`<br>`tests/test_a11y.py::test_focus_is_visible_in_the_stylesheet` | `ci:52406209879` |  |
| ME-41-A2 | Joint test | — | stack part: release-candidate joint run | Side by side with the Manager, light and dark, with the image comparison checklist. |
| ME-41-A3 | Module test + joint test | `tests/test_shell_pages.py::test_appearance_sidebar_and_language_are_set_through_the_kit_forms` | `ci:52406209879`<br>stack part: release-candidate joint run | Switching the scheme in the Manager: joint test. |
| ME-42-A1 | Module test + joint test | `tests/test_a11y.py::test_every_page_passes_the_automated_checks`<br>`tests/test_a11y.py::test_signed_out_and_error_pages_pass_too`<br>`tests/test_a11y_baseline.py::test_every_page_type_has_the_baseline_structure` | `ci:52406209879`<br>stack part: release-candidate joint run | Browser run of the automated check: joint test. |
| ME-42-A2 | Module test + joint test | `tests/test_a11y_baseline.py::test_w3_steps_of_the_area_with_the_keyboard`<br>`tests/test_a11y_baseline.py::test_after_an_error_the_focus_is_on_the_error_summary` | `ci:52406209879`<br>stack part: release-candidate joint run | The suite of ME-31 by keyboard only: joint test. |
| ME-42-A3 | Module test + joint test | `tests/test_a11y_baseline.py::test_navigation_becomes_a_drawer_on_small_screens_without_script`<br>`tests/test_kit_forms.py::test_only_kit_classes_and_no_script_of_their_own` | `ci:52406209879`<br>stack part: release-candidate joint run | 320 px at 200 % zoom in the browser: joint test. |
| ME-42-A4 | Module test | `tests/test_a11y.py::test_pages_work_without_script`<br>`tests/test_kit_forms.py::test_save_and_delete_with_confirmation_work_without_script` | `ci:52406209879` |  |
| ME-42-A5 | Module test | `tests/test_a11y_baseline.py::test_channel_order_changes_with_buttons_and_the_keyboard`<br>`tests/test_kit_forms.py::test_ordered_choice_moves_with_symbol_buttons_and_keeps_their_names` | `ci:52406209879` |  |
| ME-43-A1 | Module test | `tests/test_states.py::test_module_down_page_shows_partial_state_others_work`<br>`tests/test_kit_pages.py::test_an_unreachable_module_is_an_unavailable_card_within_five_seconds` | `ci:52406209879` |  |
| ME-43-A2 | Module test | `tests/test_states.py::test_an_invalid_answer_is_an_error_without_partial_content` | `ci:52406209879` |  |
| ME-43-A3 | Module test | `tests/test_states.py::test_a_sign_in_service_that_is_down_shows_a_page_not_a_loop` | `ci:52406209879` |  |
| ME-44-A1 | Joint test | — | `joint:install-setup`<br>`joint:install-me`<br>`joint:install-start`<br>`joint:install-healthy`<br>`joint:me-sign-in`<br>stack part: release-candidate joint run | New installation on an empty host following the public guide: installed, started, ready and signed in (joint run). The overview with all active modules: joint run of the release candidate. |
| ME-44-A2 | Joint test | — | `joint:install-healthy`<br>stack part: release-candidate joint run | The installer's check reports readiness (joint run); module counts and the privacy contact with all modules installed: joint run of the release candidate. |
| ME-44-A3 | Joint test | — | stack part: release-candidate joint run | Public guide of the core: activate, address, deactivate. |
| ME-45-A1 | Module test + joint test | `tests/test_prefs_migrations.py::test_upgrade_from_before_schema_versioning_keeps_preferences` | `ci:52406209879`<br>`joint:upgrade-released-core`<br>`joint:upgrade-enable-modules`<br>stack part: release-candidate joint run | Upgrade of a running installation with test persons: joint test. Upgrade of the core from a pre-release to the candidate with Me and the registry enabled afterwards (joint run); the upgrade from the released version with the test persons of all modules: joint run of the release candidate. |
| ME-45-A2 | Module test + joint test | `tests/test_prefs_migrations.py::test_second_upgrade_to_the_same_version_changes_nothing` | `ci:52406209879`<br>stack part: release-candidate joint run | Second upgrade and the suite of ME-31: joint test. |
| ME-45-A3 | Module test + joint test | `tests/test_check_backup.py::test_operations_guide_names_state_restart_and_one_instance` | `ci:52406209879`<br>stack part: release-candidate joint run | Upgrade of the area alone signs everyone out: joint test. |
| ME-46-A1 | Module test + joint test | `tests/test_prefs_migrations.py::test_restore_of_an_older_state_keeps_its_preferences`<br>`tests/test_prefs_migrations.py::test_restore_of_a_dump_from_before_schema_versioning_is_upgraded_at_start` | `ci:52406209879`<br>`joint:backup`<br>`joint:restore-me`<br>`joint:restore-connections`<br>`joint:me-prefs-after-restore`<br>stack part: release-candidate joint run | Backup, deletion of the stack with its volumes, restore: joint test. Backup and restore of Me and the registry with the stored preferences read back (joint run); the values of all modules: joint run of the release candidate. |
| ME-46-A2 | Module test + joint test | `tests/test_check_backup.py::test_items_are_the_registry_and_the_logical_dump_of_prefs_db`<br>`tests/test_check_backup.py::test_a_volume_of_me_web_is_refused`<br>`tests/test_check_backup.py::test_me_web_is_declared_without_state_and_has_no_volume` | `ci:52406209879`<br>`joint:backup`<br>`joint:restore-me`<br>`joint:me-prefs-after-restore`<br>stack part: release-candidate joint run | Registry rendered anew after the restore: joint test. Backup and restore of Me with the area working afterwards (joint run); the contents of the backup with all modules: joint run of the release candidate. |
| ME-46-A3 | Module test | `tests/test_check_backup.py::test_operations_guide_names_state_restart_and_one_instance` | `ci:52406209879` |  |
