# Test results

25 December 2026, `python -m pytest -n 6`: **242 passed**, none failed or skipped, 47 s.

Gemini is replaced by a stand-in here, so these tests don't show how the live service behaves. Live runs are in the
[evaluation](evaluation.md#with-gemini).

Browser tests in the frontend repository, `npm run test:e2e`: **37 passed**, 48 s with the build. They use the real site,
API, workers and an empty database in Chrome, without Gemini.

<details><summary><code>tests/test_accounts.py</code>: 19 passed</summary>

- `test_an_address_has_one_account`
- `test_bad_sign_ups[n@example.com-n@example.com]`
- `test_bad_sign_ups[new@example.com-Password1]`
- `test_bad_sign_ups[new@example.com-short]`
- `test_bad_sign_ups[one-a long test phrase]`
- `test_documents_from_before_accounts_go_to_the_first_one`
- `test_every_route_needs_a_session`
- `test_expired_session`
- `test_guessing_is_stopped`
- `test_new_password_ends_all_sessions`
- `test_same_file_in_two_accounts`
- `test_search_stays_within_the_account[hybrid]`
- `test_search_stays_within_the_account[keyword]`
- `test_search_stays_within_the_account[semantic]`
- `test_secrets_are_not_stored`
- `test_sign_up_can_be_limited_and_turned_off`
- `test_sign_up_log_in_and_log_out`
- `test_users_only_see_their_own_documents`
- `test_wrong_password_and_unknown_address_look_the_same`

</details>

<details><summary><code>tests/test_api.py</code>: 44 passed</summary>

- `test_a_browser_can_upload_with_a_ticket`
- `test_a_clash_with_a_worker_asks_to_try_again[correct]`
- `test_a_clash_with_a_worker_asks_to_try_again[delete]`
- `test_a_corrected_supplier_is_suggested_next_time`
- `test_a_poor_scan_is_read_again`
- `test_a_shop_receipt_needs_no_customer`
- `test_approve`
- `test_bad_corrections_are_refused[body0]`
- `test_bad_corrections_are_refused[body1]`
- `test_bad_corrections_are_refused[body2]`
- `test_bad_corrections_are_refused[body3]`
- `test_bad_corrections_are_refused[body4]`
- `test_bad_files_do_not_affect_good_ones`
- `test_choosing_a_date_reading`
- `test_clear_invoices_never_reach_gemini`
- `test_correcting_a_value_revalidates_and_keeps_history`
- `test_corrupted_pdf_fails_with_a_reason_and_can_be_reprocessed`
- `test_crosscheck_pdf_with_pdf`
- `test_crosscheck_pdf_with_spreadsheet`
- `test_documents_can_be_listed_by_several_statuses`
- `test_duplicate_invoice_is_flagged_and_cleared_when_the_other_is_deleted`
- `test_every_format_from_upload_to_result`
- `test_excel_files_from_upload_to_result`
- `test_export_has_every_invoice`
- `test_gemini_daily_quota`
- `test_gemini_fills_a_gap`
- `test_gemini_minute_limit`
- `test_gemini_outage_keeps_the_rule_results`
- `test_indexing_does_not_wait_for_an_invoice_that_is_being_edited`
- `test_job_of_a_dead_worker_is_taken_over_and_counted_once`
- `test_later_parts_of_a_sheet_keep_their_row_numbers`
- `test_one_failing_batch_loses_only_its_pages`
- `test_oversized_request_is_cut_off[False]`
- `test_oversized_request_is_cut_off[True]`
- `test_page_text_image_and_download`
- `test_possible_duplicate_is_cleared_when_the_other_changes_or_is_gone`
- `test_progress_and_history`
- `test_register_listing_a_pdf_invoice_is_not_a_duplicate`
- `test_reprocessing_one_of_two_copies_flags_only_one`
- `test_requests_need_the_api_key[]`
- `test_requests_need_the_api_key[wrong]`
- `test_results_of_an_old_run_are_dropped`
- `test_same_file_is_not_processed_twice`
- `test_upload_size_limit`

</details>

<details><summary><code>tests/test_extraction.py</code>: 83 passed</summary>

- `test_a_letter_is_not_an_invoice`
- `test_a_quote_may_come_from_another_reading`
- `test_ambiguous_date_is_not_guessed`
- `test_ambiguous_date_keeps_both_readings`
- `test_amounts[$ 194,76-True-194.76]`
- `test_amounts[(45.00)-False--45.00]`
- `test_amounts[-3.10-False--3.10]`
- `test_amounts[1 234,50-True-1234.50]`
- `test_amounts[1,234.50-False-1234.50]`
- `test_amounts[1.234,50-False-1234.50]`
- `test_amounts[1.234-False-1.234]`
- `test_amounts[1.234-True-1234]`
- `test_amounts[12,34,567.00-False-1234567.00]`
- `test_amounts[250.00 EUR-False-250.00]`
- `test_amounts[USD 5-False-5]`
- `test_amounts[\xa31,200-False-1200]`
- `test_amounts_that_add_up_count_more`
- `test_an_address_is_not_taken_for_a_lost_name`
- `test_an_unclear_date_without_a_label_is_asked`
- `test_an_unknown_table_does_not_turn_titles_into_companies`
- `test_columns_at_different_heights_are_not_mixed`
- `test_currency`
- `test_date_next_to_the_time_of_sale`
- `test_dates[03/14/2026]`
- `test_dates[14 March 2026]`
- `test_dates[14-Mar-26]`
- `test_dates[14.03.2026]`
- `test_dates[14/03/2026]`
- `test_dates[2026-03-14]`
- `test_dates[Mar 14, 2026]`
- `test_llm_disagreement_lowers_confidence_but_keeps_the_rule_value`
- `test_llm_does_not_settle_an_ambiguous_date`
- `test_llm_failures[response0-12]`
- `test_llm_failures[response1-8.5]`
- `test_llm_failures[response2-30]`
- `test_llm_failures[response3-None]`
- `test_llm_failures[response4-5]`
- `test_llm_fills_gaps_when_the_quote_is_in_the_document`
- `test_llm_inventions_are_rejected[fields0]`
- `test_llm_inventions_are_rejected[fields1]`
- `test_llm_inventions_are_rejected[fields2]`
- `test_llm_inventions_are_rejected[fields3]`
- `test_llm_on_a_scan_never_removes_the_need_for_review`
- `test_llm_request_and_response`
- `test_llm_value_seen_only_in_the_image_needs_review`
- `test_long_pdf_is_split_into_invoices`
- `test_missing_values_stay_missing`
- `test_name_over_two_lines_and_pieces_of_a_logo`
- `test_not_amounts[(5.00]`
- `test_not_amounts[1,2,3]`
- `test_not_amounts[10%]`
- `test_not_amounts[12/05/2026]`
- `test_not_amounts[INV-20]`
- `test_not_amounts[]`
- `test_not_amounts[abc]`
- `test_order_of_day_and_month`
- `test_readings_that_differ_go_to_review`
- `test_reads_a_complete_invoice`
- `test_reads_a_scan`
- `test_receipt_with_registration_number_and_day_first_country`
- `test_register_with_one_row_per_invoice`
- `test_register_with_one_row_per_line_item`
- `test_registers_with_other_titles[rows0-expected0]`
- `test_registers_with_other_titles[rows1-expected1]`
- `test_registers_with_other_titles[rows2-expected2]`
- `test_registers_with_other_titles[rows3-expected3]`
- `test_registers_with_other_titles[rows4-expected4]`
- `test_repeated_number_in_a_register_stays_two_invoices`
- `test_rows_without_any_number_stay_apart`
- `test_sheet_laid_out_like_an_invoice`
- `test_supplier_of_an_enlarged_scan`
- `test_table_continues_on_the_next_page`
- `test_the_country_settles_the_date_of_a_quote`
- `test_the_value_most_readings_agree_on_wins`
- `test_with_an_image_gemini_confirms_or_replaces_what_was_read_from_a_poor_scan`
- `test_without_an_image_the_rules_keep_a_confident_value`
- `test_wordings_of_the_total[lines0-105.00]`
- `test_wordings_of_the_total[lines1-105.00]`
- `test_wordings_of_the_total[lines2-24.50]`
- `test_wordings_of_the_total[lines3-52.45]`
- `test_wordings_of_the_total[lines4-96.90]`
- `test_wordings_of_the_total[lines5-95.48]`
- `test_wordings_of_the_total[lines6-16.20]`

</details>

<details><summary><code>tests/test_reading.py</code>: 50 passed</summary>

- `test_blank_page_is_not_an_error`
- `test_capital_i_read_as_l[l5000-l5000]`
- `test_capital_i_read_as_l[lamp-lamp]`
- `test_capital_i_read_as_l[lbs-lbs]`
- `test_capital_i_read_as_l[lnvoice-Invoice]`
- `test_capital_i_read_as_l[lronbridge-Ironbridge]`
- `test_capital_i_read_as_l[ltrs-ltrs]`
- `test_corrupted_and_encrypted_pdfs`
- `test_csv_encodings_and_delimiters[No;Name;Total\n1;Caf\xe9;1,50\n]`
- `test_csv_encodings_and_delimiters[\xef\xbb\xbfNo;Name;Total\n1;Caf\xc3\xa9;1,50\n]`
- `test_csv_encodings_and_delimiters[\xff\xfeN\x00o\x00\t\x00N\x00a\x00m\x00e\x00\t\x00T\x00o\x00t\x00a\x00l\x00\n\x001\x00\t\x00C\x00a\x00f\x00\xe9\x00\t\x001\x00,\x005\x000\x00\n\x00]`
- `test_csv_quoted_newline`
- `test_detects_images[JPEG]`
- `test_detects_images[PNG]`
- `test_detects_images[TIFF]`
- `test_detects_kind_from_content[a.csv-a,b\n1,2\n-csv]`
- `test_detects_kind_from_content[a.pdf-data0-pdf]`
- `test_detects_kind_from_content[wrong-extension.jpg-data1-pdf]`
- `test_digital_pdf_is_read_without_ocr`
- `test_formulas_saved_without_results`
- `test_formulas_that_are_not_understood_stay_empty[="5"]`
- `test_formulas_that_are_not_understood_stay_empty[=(1]`
- `test_formulas_that_are_not_understood_stay_empty[=1/0]`
- `test_formulas_that_are_not_understood_stay_empty[=2^3]`
- `test_formulas_that_are_not_understood_stay_empty[=A1+1]`
- `test_formulas_that_are_not_understood_stay_empty[=B1]`
- `test_formulas_that_are_not_understood_stay_empty[=Other!B1]`
- `test_formulas_that_are_not_understood_stay_empty[=VLOOKUP(1,B1:B2,1)]`
- `test_formulas_that_are_not_understood_stay_empty[formula8]`
- `test_layout_survives_storage`
- `test_multi_page_tiff`
- `test_page_preview`
- `test_poor_images_are_still_read[blurred]`
- `test_poor_images_are_still_read[low-resolution]`
- `test_poor_images_are_still_read[noisy]`
- `test_poor_images_are_still_read[sideways]`
- `test_poor_images_are_still_read[skewed]`
- `test_reads_only_requested_pages`
- `test_rejects_unsupported_files[empty.pdf-]`
- `test_rejects_unsupported_files[fake.pdf-not a pdf at all]`
- `test_rejects_unsupported_files[page.html-<html>]`
- `test_rejects_unsupported_files[prog.csv-MZ\x00\x00binary]`
- `test_rejects_zip_bomb`
- `test_rejects_zip_that_is_not_a_workbook`
- `test_scanned_pdf_uses_ocr`
- `test_spreadsheet_limits_and_corruption`
- `test_truncated_image`
- `test_word_boxes_point_at_the_original_image`
- `test_xls`
- `test_xlsx_with_several_sheets`

</details>

<details><summary><code>tests/test_search.py</code>: 18 passed</summary>

- `test_a_cut_off_count_is_marked`
- `test_corrected_values_are_searchable`
- `test_filters`
- `test_hybrid_puts_exact_matches_first`
- `test_keyword_search`
- `test_odd_queries_are_safe["]`
- `test_odd_queries_are_safe[%]`
- `test_odd_queries_are_safe['; DROP TABLE invoices; --]`
- `test_odd_queries_are_safe[( & | !]`
- `test_odd_queries_are_safe[\\]`
- `test_odd_queries_are_safe[q4]`
- `test_pages_without_an_invoice_are_found`
- `test_semantic_search_finds_meaning[electric wiring-K-103]`
- `test_semantic_search_finds_meaning[fish-K-102]`
- `test_semantic_search_finds_meaning[furniture for sitting-K-101]`
- `test_semantic_search_finds_meaning[website hosting-K-104]`
- `test_semantic_search_in_pdfs`
- `test_snippet_marks_the_match`

</details>

<details><summary><code>tests/test_validation.py</code>: 26 passed</summary>

- `test_a_total_with_nothing_to_check_it_against_is_flagged`
- `test_ambiguous_date_names_both_readings`
- `test_correct_invoice_passes`
- `test_credit_note_is_not_an_error`
- `test_crosscheck_compares_line_items`
- `test_crosscheck_does_not_pair_consecutive_invoices_with_different_totals`
- `test_crosscheck_does_not_pair_different_invoices_of_one_supplier`
- `test_crosscheck_ignores_columns_a_register_does_not_have`
- `test_crosscheck_is_fast_enough_for_large_files`
- `test_crosscheck_matches_a_misread_number`
- `test_crosscheck_reports_every_invoice_once`
- `test_discount_and_shipping_are_part_of_the_total`
- `test_keys`
- `test_line_amounts_may_include_tax`
- `test_problems_are_flagged_for_review[changes0-missing_field]`
- `test_problems_are_flagged_for_review[changes1-missing_field]`
- `test_problems_are_flagged_for_review[changes10-low_confidence]`
- `test_problems_are_flagged_for_review[changes2-total_mismatch]`
- `test_problems_are_flagged_for_review[changes3-negative_amount]`
- `test_problems_are_flagged_for_review[changes4-unusual_tax]`
- `test_problems_are_flagged_for_review[changes5-future_date]`
- `test_problems_are_flagged_for_review[changes6-old_date]`
- `test_problems_are_flagged_for_review[changes7-line_sum_mismatch]`
- `test_problems_are_flagged_for_review[changes8-line_mismatch]`
- `test_problems_are_flagged_for_review[changes9-line_amount_missing]`
- `test_rounding_is_tolerated`

</details>

<details><summary><code>tests/test_worker.py</code>: 2 passed</summary>

- `test_workers_do_not_outlive_their_parent`
- `test_workers_stop_after_several_signals`

</details>

<details><summary><code>e2e/accounts.spec.ts</code>: 5 passed</summary>

- sign up, log out, log in again
- sign-up explains what is wrong
- a link in the login address can't lead to another site
- another account sees nothing of mine
- an ended session leads to the login page and back

</details>

<details><summary><code>e2e/compare.spec.ts</code>: 3 passed</summary>

- PDF against Excel
- PDF against PDF, and earlier checks
- only documents that were read can be chosen

</details>

<details><summary><code>e2e/documents.spec.ts</code>: 9 passed</summary>

- every format is uploaded and read
- unreadable files are refused with a reason, the rest goes on
- the same file is not taken twice
- the status tabs count and list the same documents
- a waiting document is counted and listed under Processing
- reprocess and delete
- the original and the complete JSON can be downloaded
- a document that doesn't exist
- the pages fit on a phone

</details>

<details><summary><code>e2e/review.spec.ts</code>: 15 passed</summary>

- a clear invoice is valid and its values are marked on the page
- a wrong total is explained, corrected and checked again
- amounts with a comma are never changed in silence
- a wrong entry is explained in plain words
- a missing value stays empty, and the invoice can be approved as it is
- an unclear date is asked, not guessed
- line items can be added and removed
- a duplicate is flagged until the other copy is gone
- a possible duplicate is flagged until the other copy is gone
- reprocessing one of two copies leaves one of them flagged
- moving through many invoices
- an invoice number beyond the last one shows the last one
- a spreadsheet shows the cell of each value, also in later parts
- reviewing only what needs review, past the first hundred
- a document without an invoice says so

</details>

<details><summary><code>e2e/search.spec.ts</code>: 5 passed</summary>

- words, numbers and meaning
- filters
- results over several pages
- a count that was cut off says so
- a page that belongs to no invoice opens on that page

</details>
