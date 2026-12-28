# テストの目録

`./deck.sh test-catalog` が作る。作り直しても既存の手書きの説明は残る（コードに説明が無いものだけ引き継ぐ）。テストを足す前にここを検索し、同じ観点のテストがあれば
足さずにそれを直す・広げる。決まりは `AGENTS.md` の「不具合・診断・テストの決まり」。

- backend: 585 ファイル、7092 テスト（目的の未記入 7 ファイル）
- E2E: 257 spec、726 テスト

## backend（backend/tests）

### backend/tests/test_access_gate_scenes.py

目的: 守る資料の関所（利用者の決まり R1〜R4）× 知識の入口の場面の試験。 目的: - 決まり R1（ローカルは無制限・prohibited も）・R2（外部は守る資料を引けない）・R4（自分の特許の案件とアイデアは鍵があるときだけ）を、 知識の入口（串刺し検索・チャットの検索道具＝context.search_and_build・MCP の knowledge_search・Deep Research の情報源・ Nexarch のリーダー・特許の AI 支援）ごとに、同じ資料の組で確かめる。 - 資料の区分（public / protected / patent_idea）× 呼び手の区分（human / local / external）× 会話の鍵（無し / 有り）の表を 1 か所（access_rules.json＝表）が決めること、表を差し替えたら判定が変わること。 根拠: 2026-12-20 利用者の決まり（~/ControlDeck-評価/配線の統廃合-20261220/設計-守る資料の関所.md）。棚卸し D-protection.md。 「今の動きを固めてから寄せる」ため、最初の版は今の動きを書き、決まりと食い違う所は xfail(strict) で記録した。寄せたあとは外している。 - カテゴリの表（資料 → 区分。access_rules.json の categories・管理者が設定で変える）: 既定の表が今までの判定と同じこと、行を変えると区分と検索の結果が変わること、 AI 利用不可を緩める変更は確認が要ること、不正な表は 422、変更は監査に残ること（2026-12-20 利用者「公開、非公開の判定をカテゴリごとに設定で変更できるように」）。 対象: api:GET /knowledge/access-rules, api:PUT /knowledge/access-rules, api:DELETE /knowledge/access-rules, file:backend/app/knowledge/access_gate.py, file:backend/app/knowledge/unified_search.py, file:backend/app/knowledge/context.py, file:backend/app/knowledge/protection.py

- `test_human_sees_everything`
- `test_r2_external_sees_only_public`
- `test_r1_local_with_lock_sees_all_except_license_prohibited_and_includes_idea`
- `test_r4_local_without_lock_does_not_see_patent_idea`
- `test_r2_external_never_sees_even_with_lock`
- `test_chat_tool_local_full_scope_reaches_protected_without_lock`
- `test_chat_tool_local_locked_reaches_idea`
- `test_chat_tool_external_never_gets_protected`
- `test_leader_knowledge_research_is_external` — Nexarch のリーダー（クラウドの CLI）は外部。守る資料は返らない。
- `test_mcp_knowledge_search_is_external`
- `test_deep_research_source_external_consumer_hides_protected`
- `test_deep_research_source_local_with_lock_reaches_protected`
- `test_deep_research_without_lock_leaves_protected_out_and_says_so` — 目的: 鍵の無い会話の調査に、守る資料を出さない。
- `test_rule_table_override_changes_decision`
- `test_validate_returns_defaults_and_problems_for_bad_tables`
- `test_override_file_wins_and_change_is_audited`
- `test_intake_marks_idea_and_patents_screen_documents_and_refuses_public_idea`
- `test_migration_marks_existing_patents_screen_documents_only_when_applied`
- `test_license_prohibited_is_its_own_class_denied_to_local_and_vector_index_but_changeable_by_table` — ライセンスで AI 利用が禁じられた資料（ai_use=prohibited）は、ローカルにも出さず埋め込みも作らない。人は画面で読める。
- `test_license_prohibited_only_for_the_licence_verdict_and_manual_marks` — license_prohibited に入るのは、規格のライセンスの判定（standards_license.evaluate が入口 intake で決めた ai_use=prohibited）と、
- `test_default_category_table_keeps_todays_classification` — 既定のカテゴリの表は、表にする前の判定（policy_sheet.access_class）と同じ区分を返す。
- `test_default_categories_end_with_catch_all_and_use_known_facts`
- `test_default_concrete_categories_equal_the_old_four_way_rule_for_every_fact_combination` — 既定の細かいカテゴリの行は、表にする前の判定（禁止→案件→守る→公開）と、事実のすべての組み合わせで同じ区分を返す。
- `test_changing_a_category_row_changes_class_and_search` — 行の区分を変えると、区分と検索の結果が変わる（コードは変えない）。買った本（protected）を「自分の案件」にすると、鍵の無い会話では出なくなる。
- `test_patents_private_rows_can_be_made_patent_idea_by_table` — 例（特許の公開でない資料を全部「自分の案件」にする）は、表の行を足すだけで効く。ほかの分野・区分でも同じ仕組み。
- `test_invalid_category_tables_are_rejected_and_fall_back_to_defaults`
- `test_unmatched_document_is_protected_not_public`
- `test_access_rules_api_requires_admin_validates_confirms_and_audits`
- `test_route_verify_categories_check_passes_and_catches_a_stray_reader` — route-verify の knowledge-gate:categories が、今の木で合格し、関所の外が表を読む・判定の部品を呼ぶ木では不合格になる。
- `test_route_verify_refuses_a_second_road_to_the_local_check` — 手元か外部か・実行元の本人確認を caller_tier を通さず直に呼ぶファイルは、route-verify の knowledge-gate:judge-exception で不合格になる。
- `test_export_refusal_is_decided_by_the_category_table_and_export_purpose` — 書き出しの可否は、資料集の中の文書の区分（表）× 用途 export の表で決まる（collection_has_protected_docs）。
- `test_standards_initial_values_follow_the_license_verdict` — 規格の初期値: 購入・不明・期限切れ＝AI 利用不可（埋め込み・LLM・VLM・Noesis・書き出しなし）／米国政府の公開規格＝公開で全部可。
- `test_registered_standards_are_classified_by_the_default_table` — 実際に登録した規格: 購入＝license_prohibited・米国政府の公開規格＝public（外部のモデルにも出る）。
- `test_row_processing_overrides_take_effect_in_intake_and_later_stages` — 行の「取得の処理」の上書きが、取り込み（保存・埋め込み・全文検索）と後の段（手元の VLM・Noesis への同期）に効く。区分は雛形。
- `test_row_protection_overrides_take_effect_in_search_and_export` — 行の「保護の方針」（呼び手 × 用途の上書き）が、検索（外部・手元）と書き出しに効く。区分の雛形はそのまま。
- `test_class_is_a_preset_and_row_overrides_win_item_by_item`
- `test_default_table_keeps_todays_use_decisions_except_standards` — 使い道（保存・埋め込み・手元の LLM／VLM・クラウド・Noesis・書き出し）の既定は、使い道の表（旧 USE）を取り除く前と、規格以外の全組み合わせで同じ。
- `test_loosening_overrides_need_confirmation_and_are_audited`

### backend/tests/test_access_management.py

目的: 目的: 利用者・役割（preset・カスタム）の管理で、自分自身の権限変更や権限の引き上げができないようにし、変更が監査に残ること。 評価: 自己変更・preset 経由の権限昇格が断られる。利用者・役割の作成から削除までで該当セッションが失効し、監査が残る。viewer は利用者を管理できない。 対象: feature:auth-access, file:backend/app/security

- `test_user_and_custom_role_lifecycle_revokes_sessions_and_audits`
- `test_management_prevents_self_change_presets_and_privilege_escalation`
- `test_viewer_cannot_manage_users`

### backend/tests/test_addon_agent_mcp.py

目的: **未記入**

- `test_agent_mcp_token_is_user_bound_and_long_ttl_is_explicit`
- `test_agent_mcp_catalog_uses_public_ids_and_namespaces_duplicates`
- `test_the_tool_listing_carries_what_the_addon_wrote_in_its_contract` — 一覧に出す説明へ、Add-on が契約に書いた使い方を載せる。
- `test_stdio_bridge_protocol_and_tool_result`
- `test_stdio_bridge_marks_host_post_as_control_deck_request`
- `test_runtime_config_lets_opencode_drop_old_tool_output` — 古い道具の出力を捨てられるようにする。
- `test_runtime_config_projects_mcp_only_with_user_authority`
- `test_managed_project_id_accepts_only_direct_codedev_child`
- `test_project_output_grant_tool_is_project_scoped_and_opaque`
- `test_project_input_grant_tool_reads_only_files_inside_the_project` — project へ置いた絵を Add-on に読ませる券。
- `test_team_worker_readonly_scope_rejects_write_tools` — 目的: Nexarch のチームの担い手が ControlDeck の MCP を使うとき、読み取りの役割（explore・review）には
- `test_orchestrator_token_sees_and_calls_only_nexarch_tools` — 目的: 司令塔（Claude）の鍵は Nexarch の道具だけを見せ・呼べ、ほかの道具（Add-on・診断・報告など）はサーバー側で断る。呼ぶたびに監査へ残る。
- `test_published_tool_schema_drops_length_bounds_but_validation_keeps_them` — モデルへ出すスキーマから長さ制約を落とす（検証側の制約は残す）。
- `test_mcp_token_renews_itself_while_the_session_is_in_use` — OpenCode の session は何日も開く。使われている限り期限で切らさない。
- `test_mcp_token_renewal_refuses_claims_it_cannot_trust`
- `test_output_grant_is_issued_automatically_for_the_current_project` — 置き先の grant を agent に作らせない。
- `test_auto_grant_refuses_addons_and_projects_outside_the_session` — 自動発行でも、明示発行と同じ範囲しか許さない。
- `test_a_big_contract_is_left_out_of_the_listing_and_fetched_by_name` — 道具定義の費用の 94% は説明ではなく schema である。
- `test_the_contract_tool_appears_only_when_contracts_are_withheld` — 境目が 0 なら従来どおり全部載せる。取りに来る道具も出さない。
- `test_a_long_tool_result_is_trimmed_and_the_whole_thing_is_left_in_a_file` — 道具の結果は、そのまま載せると文脈を食い尽くしうる。
- `test_the_result_directory_is_readable_without_asking` — 落とした全文を読むのに確認が入ると、削った意味が無くなる。
- `test_the_session_is_told_how_to_spend_its_context` — 文脈の使い方を system prompt へ足す。
- `test_the_contract_description_is_published_once_not_twice` — 契約の説明を、道具の説明と schema の両方に載せない。
- `test_the_session_declares_the_window_so_compaction_can_fire` — 窓の大きさを宣言しないと、自動圧縮は一度も動かない。
- `test_the_window_comes_from_the_instance_that_serves_the_model` — 窓の大きさは llama の instance が持っている。決め打ちにしない。
- `test_heavy_addon_tools_move_to_specialist_subagents` — 重い道具は主の会話から外し、専門の子に持たせる。
- `test_stdio_bridge_passes_host_rejection_reason_to_the_caller` — host が返した拒否理由をそのまま呼ぶ側へ渡す。
- `test_stdio_bridge_keeps_generic_message_when_the_host_is_unreachable` — 接続そのものが立たないときは status が無いので、従来どおりの 1 文で返す。
- `test_stdio_bridge_reports_status_when_the_rejection_body_is_unreadable` — 本文が JSON でなくても status だけは返す。無言で潰さない。
- `test_bridge_keepalive_asks_the_host_so_the_token_is_renewed` — 目的: 橋は開いている間、定期的にホストへ問い合わせて token の更新を受ける（ホストは期限切れを loopback でも通さない）。

### backend/tests/test_addon_ai_residency_runtime.py

目的: Add-on の常駐の保持（SonicForge の会話・会議の間に LLM を温める）が、選択中のランタイムで成立すること。 目的: Strata など llama.cpp 以外を選択中でも create_hold が 503 にならず、そのランタイムを起こして そのランタイムの residency_key で保持を作る。 根拠: 以前は llama.ensure_ready / llama.get_instance 固定で、Strata 選択中は alias が見つからず 503 だった （LLM・GPU の入口の統合 段 1・R5）。

- `test_hold_is_created_for_a_strata_target`

### backend/tests/test_addon_api.py

目的: 目的: Add-on の API（導入・有効化・無効化・実効一覧・SSE）が、認証・CSRF を要し、公開の meta へ漏らさないこと。 評価: 導入→有効化→実効一覧の ETag→無効化と監査が通る。不正な manifest は fail-closed。CSRF なし・未認証は拒否。実効一覧の SSE は切断後すぐ終わり、共有スレッドを占有しない。 対象: feature:addons, file:backend/app/addons/router.py

- `test_addon_api_requires_auth_and_does_not_leak_from_public_meta`
- `test_addon_api_install_enable_effective_etag_disable_and_audit`
- `test_addon_api_recheck_disabled_and_invalid_manifest_fail_closed`
- `test_addon_api_rejects_csrf`
- `test_effective_event_stream_emits_revision_and_user_specific_etag`
- `test_effective_event_stream_ends_quickly_after_disconnect_without_parking_a_thread` — 切断された SSE はすぐ終わり、変化待ちでスレッドを占有しない。

### backend/tests/test_addon_borrowing.py

目的: ほかの機械の AONEXIS から Add-on を借りる側（登録・起こす・資料を送る・様子・取り消し・受け取り）。 目的: 推論 PC の MediaForge などを、司令塔の会話・Workflow・Project Lab から今までの入口のまま使え、成果物が手元に届くこと。 寝ている・使用中・取り消された・切れたときは、黙って別の機械へ回さず、理由を出して失敗すること。 評価: 約束（docs/addon-lending.md）どおりに答える偽の貸す側（127.0.0.1 の HTTP）へ、本物の nodes.http_client で頼む。届いた要求（道・見出し・本文）と、 こちらの答え・Job・登録・書き出し先・受け取りの知らせを見る。起こすパケットは送らない（node_wake._send_udp を差し替え、偽の貸す側を起こす）。 対象: feature:addons, feature:inference-nodes, file:backend/app/addons/remote.py, file:backend/app/addons/remote_run.py, file:backend/app/addons/borrow_api.py, file:backend/app/addons/registry.py, api:GET /api/v1/addon-borrow, api:POST /api/v1/addon-borrow/machines/{node_id}/request, api:GET /api/v1/addon-borrow/machines/{node_id}, api:DELETE /api/v1/addon-borrow/machines/{node_id}, api:PUT /api/v1/addon-borrow/addons/{addon_id}, api:GET /api/v1/addon-borrow/addons/{addon_id} 根拠: 2026-12-27 利用者「推論 PC の MediaForge・SonicForge を、司令塔の会話や Workflow・Project Lab から使い、できた物は司令塔で受け取る」。 同じ観点の試験は無い（./deck.sh test-catalog で確認。test_addon_execution はこの機械の Add-on、test_node_ops は代理の操作）。

- `test_request_approve_and_choose` — 目的: 借りたいと頼み、同じ番号を見くらべて許可されたら、選んだ Add-on だけがこの機械の一覧に載ること。
- `test_local_copy_survives_borrowing_and_updates` — 目的: 同じ Add-on がこの機械にも入っているとき、動かす機械を行き来でき、更新の登録でも選んだ機械が変わらないこと。
- `test_pending_and_revoked_permission_say_why` — 目的: 許可が無い・取り消されたとき、理由を出して止まり、もう一度許可されれば登録し直さずに続けられること。
- `test_an_approval_takes_effect_without_the_sheet` — 目的: 頼んだ面を閉じていても、相手が許可すればチームの入口と「仕事の配り方」に出ること。待っていない間・寝ている機械へは聞かないこと。
- `test_removed_machine_is_never_replaced_silently` — 目的: 機械の登録を消したら秘密の値を捨て、借りている Add-on は理由つきで使えなくなること。
- `test_run_shows_the_lenders_steps` — 目的: 借りている Add-on の答えが今までの形で返り、Job に貸す側の段と進み具合が出続けること。
- `test_workflow_and_delegation_use_the_same_road` — 目的: Workflow・委任・コマンドも、呼ぶ側を変えずに同じ道で借り物を使えること。約束に無い種類と、この機械の物を指す文脈は断ること。
- `test_sleeping_machine_is_woken_and_used` — 目的: 寝ている機械は、使ったときだけ起こして、起きたら続けること。
- `test_machine_that_cannot_wake_gives_the_reason` — 目的: 起こす設定が無い・起こしても起きないとき、待ち続けずに理由を出すこと。続けて頼まれても、毎回待たせないこと。
- `test_busy_machine_answers_at_once` — 目的: ゲーム中などの使用中の機械では、待たずに理由を返すこと。
- `test_a_game_on_the_lender_stops_the_lent_run_at_once` — 目的: 貸した仕事の途中で貸す側のゲームが始まったら、待ち直さずに取り消し、GPU を空けること。
- `test_lender_restarting_behind_its_relay_is_not_busy` — 目的: 代理（ControlDeckNode）だけが答え、後ろの AONEXIS が止まっている間を「使用中」と取り違えないこと。
- `test_dropped_connection_resumes_and_gives_up_after_the_limit` — 目的: 途中で通信が切れても待ち直して続け、戻らないまま 3 分（RECONNECT_S）を超えたら失敗にすること。
- `test_lost_reply_does_not_start_twice` — 目的: 始めた返事だけが失われても、2 度始めないこと。
- `test_cancel_reaches_the_lender` — 目的: こちらの Job を取り消したら、貸す側の仕事も止まること（始めた返事を受け取る前でも）。
- `test_files_are_sent_in_pieces_and_only_once` — 目的: 入力の中の grant（この機械の id）は中身を送って渡し、切れたら続きから、同じ中身は送り直さないこと。
- `test_someone_elses_or_expired_file_is_never_sent` — 目的: 別の人の grant・期限切れ・選んだ後に差し替えられたファイルは、1 バイトも送らないこと。
- `test_protected_material_goes_only_to_machines_at_hand` — 目的: 守る資料を扱う実行は、手元とみなす機械にだけ頼むこと。
- `test_outputs_arrive_at_the_chosen_folder` — 目的: 書き出した物が、頼んだ書き出し先へ、途中で切れても続きから届き、答えの中の asset の id のまま使えること。
- `test_failed_delivery_keeps_the_work_and_is_retried` — 目的: 受け取りに失敗しても、できた仕事は失敗にせず、理由を Job に残し、後で取り直すこと。壊れた物・同名のある物は置かないこと。
- `test_names_stay_out_of_the_server_log` — 目的: 書ける Job が無い呼び方（Workflow）で受け取りや実行に失敗しても、ファイルの名前と Add-on の文をサーバーのログへ書かないこと。
- `test_assets_open_while_the_lender_sleeps` — 目的: Add-on 自身の asset は受け取り箱に届き、貸す側が寝ていても、借りるのをやめた後でも開けること。届いていない物は起こして取りに行くこと。
- `test_received_assets_have_names_people_can_read` — 目的: 相手がファイル名を付けていない物（id のまま）は、答えの中の題名、それも無ければ道具の題名と日時で届き、一覧には Add-on の名前が出ること。
- `test_asset_failures_and_cancel_follow_the_inbox` — 目的: 受け取り箱が断った理由がそのまま利用者へ届き、Job を取り消したら受け取りも止まり、頼んだ Project の物はそのプロジェクトへ行くこと。
- `test_schema_and_tools_are_readable_while_asleep_and_follow_updates` — 目的: 貸す側が寝ていても道具の一覧と入力の形が読め、起きて版が変わっていれば読み直すこと。
- `test_health_follows_the_lender_without_alarms` — 目的: 起きている間は貸す側の本当の様子を出し、貸すのをやめた・無効にしたときは理由を出すこと。異常の知らせは貸す側に任せること。
- `test_polling_does_not_count_as_use` — 目的: 様子の確認は、寝ている機械を起こさず、起きている機械を「使っている」と数えないこと（使わなければ自動で眠れる）。
- `test_a_borrowed_addon_is_not_lent_on` — 目的: 借りている Add-on を、この機械からさらに貸さないこと（又貸しになり、持ち主の許可を越える）。
- `test_screens_point_to_the_machine` — 目的: 借り物の画面・機器の中継は、この機械では開かず「〈機械〉の画面で開きます」と断ること。案内には機械の名前と様子が出ること。
- `test_borrow_api_needs_settings_permission_and_is_audited` — 目的: 借りる設定は settings.manage だけが変えられ、監査に残り、秘密の値は出ないこと。
- `test_this_machines_addon_is_untouched` — 目的: 借りていない Add-on は、今までどおりこの機械の runtime へ頼み、貸す側へは何も送らないこと。

### backend/tests/test_addon_bridge.py

目的: 目的: Add-on の画面（sandbox の frame）からホストの機能を呼ぶ bridge が、権限・nonce・CSRF・レート制限を守ること。 評価: capability・利用者の権限・無効状態を検査する。未知のメソッド・不正な nonce・外部ルートは拒否。握手は nonce に結び付く。本文を残さず監査し、レートを制限する。 対象: feature:addons, file:backend/app/addons

- `test_bridge_handshake_binds_nonce_and_authorizes_granted_method`
- `test_bridge_filters_and_enforces_user_permissions_for_pickers_and_jobs`
- `test_bridge_rejects_unknown_method_bad_nonce_and_external_route_with_codes`
- `test_bridge_checks_capability_permission_and_disabled_state`
- `test_bridge_rate_limits_and_audits_without_message_body`
- `test_bridge_requires_csrf_and_available_view`

### backend/tests/test_addon_contract.py

目的: 目的: Add-on の manifest 契約（v1 互換・v2・未知の項目・危険な URL）と ext-lint の検査が一貫していること。 評価: v1 の契約は互換のまま振り分けられる。v2 の契約範囲を守り、未知の実行契約・危険な URL を拒否する。表示だけの未知の項目は警告つきで無視。ext-lint は v2 を受け付け、不正・危険な manifest を拒否する。 対象: feature:addons, file:backend/app/addons/schema.py

- `test_dispatch_keeps_v1_contract_compatible`
- `test_v2_manifest_dispatch_and_contract_range`
- `test_v2_manifest_rejects_unknown_execution_contracts_and_unsafe_urls`
- `test_v2_unknown_presentational_field_is_ignored_with_warning`
- `test_ext_lint_cli_accepts_v2_and_reports_warnings`
- `test_ext_lint_cli_rejects_invalid_and_unsafe_manifest_files`

### backend/tests/test_addon_delegation.py

目的: 目的: Add-on が別の Add-on の機能を Job の中から呼ぶ口（委譲）が、宣言・許可・利用者の権限・1 段・上限・local_only を守ること。 評価: 正しい宣言と許可で相手が呼ばれ、主体は Job の持ち主の利用者になる。宣言なし・許可なし・宣言が増えて未許可・相手が無効・Job なし・他人の Job・他の Add-on の Job・終わった Job・権限なし・2 段目・上限超え・呼んだ後の無効化・取り消しは閉じる。local_only の印が相手と相手の作る Job に渡り、監査が両側に残る（本文は残さない）。呼ぶ側が相手の成果物（asset）を受け取る口は、同じ Job の委譲の結果に現れた asset だけを返し、別の Job・出ていない asset・許可の取り消し・終わった Job・他の Add-on の資格は閉じる。 対象: feature:addons, file:backend/app/addon_runtime/delegate.py, file:backend/app/addons/registry.py

- `test_delegation_calls_target_as_job_owner_and_audits_both_sides_without_body`
- `test_agent_tool_delegation_validates_input_schema`
- `test_limited_user_job_runs_as_that_user`
- `test_undeclared_target_contribution_is_closed`
- `test_declared_but_not_approved_is_closed`
- `test_enable_without_approvals_field_approves_nothing`
- `test_update_that_adds_a_declaration_keeps_old_open_and_new_closed`
- `test_update_that_drops_a_declaration_drops_its_approval`
- `test_revoking_approval_closes_the_door_and_undeclared_key_is_refused`
- `test_disabled_target_is_closed`
- `test_disabled_caller_cannot_delegate`
- `test_job_id_is_required_and_unknown_job_is_refused`
- `test_other_users_job_is_refused`
- `test_other_addons_job_is_refused`
- `test_finished_job_is_refused`
- `test_user_without_permission_is_refused_even_if_declared_and_approved`
- `test_inactive_job_owner_is_refused`
- `test_second_level_delegation_is_refused_even_through_a_new_job`
- `test_rate_limit_per_addon_per_minute`
- `test_local_only_job_marks_target_call_and_what_target_creates`
- `test_local_only_flag_in_request_is_sticky_for_the_job`
- `test_target_disabled_during_call_fails_closed`
- `test_approval_revoked_during_call_fails_closed`
- `test_oversize_input_is_refused_like_invoke`
- `test_invalid_kind_and_unknown_fields_are_refused`
- `test_token_of_another_addon_cannot_use_the_door`
- `test_url_caller_must_match_the_credential` — 目的: URL の呼ぶ側の Add-on と資格の Add-on が食い違う呼び出しを断る（資格だけを信じるが、食い違いは誤りか細工として閉じる）。
- `test_grant_is_rewritten_for_target_with_short_lifetime`
- `test_foreign_expired_or_other_users_grant_is_refused`
- `test_asset_made_by_the_delegation_is_received_through_the_host`
- `test_asset_not_made_by_this_jobs_delegation_is_closed`
- `test_asset_fetch_needs_a_live_job_approval_and_a_known_target`
- `test_asset_fetch_is_refused_for_unsupported_target_and_other_addons_token`
- `test_manifest_rejects_self_duplicate_and_bad_kind`

### backend/tests/test_addon_device_sessions.py

目的: 目的: Add-on が端末（device）をつなぐ relay の組み合わせ（ペアリング・端末トークン）が、明示の許可と 1 回限りの符号で守られること。 評価: devices relay の許可が無ければペアリングできない。ペアリング符号は 1 回限りで、端末トークンで再接続できる。違う relay では符号を消費しない。relay の許可を取り消すと有効な端末セッションが閉じる。 対象: feature:addons, file:backend/app/addon_runtime

- `test_manifest_accepts_scoped_device_relay_contract`
- `test_pairing_requires_explicit_devices_relay_grant`
- `test_pairing_is_one_time_and_device_token_reconnects`
- `test_wrong_relay_does_not_consume_valid_pairing_code`
- `test_active_device_session_closes_when_relay_grant_is_revoked`

### backend/tests/test_addon_execution.py

目的: 目的: Add-on が宣言した実行（コマンド・文脈アクション・agent ツール・ワークフローのノード・LLM から呼ぶ遠隔ツール）が、宣言どおり動き、自分の範囲に閉じること。LLM のスロット保存（slot save）の判断も含む。 評価: 宣言された実行が検出・呼び出しされ、権限・可用性・不正なスキーマ・リダイレクト・過大な応答は拒否される。画面遷移は自分の Add-on の経路に限る。agent ツールは不透明な grant だけを委任し、進んでいれば総時間で切らず、無言なら切る。llama の slot は空きや RAM 逼迫・対象外の条件で預けない。 対象: feature:addons, feature:models, file:backend/app/addons

- `test_remote_execution_validates_schemas_tokens_sizes_and_disable_race`
- `test_remote_execution_rejects_redirect_invalid_schema_and_oversize`
- `test_execution_discovery_filters_permission_availability_and_invalid_schema`
- `test_workflow_catalog_dry_run_execution_and_saved_unavailable_node`
- `test_agent_tool_runs_as_owned_job_and_returns_asset_reference`
- `test_agent_tool_delegates_only_opaque_grants_in_validated_input`
- `test_context_action_uses_opaque_scoped_grant_and_rejects_paths`
- `test_context_action_open_route_is_confined_to_its_own_addon`
- `test_context_action_accepts_own_addon_route_and_query`
- `test_llm_agent_discovers_and_dispatches_remote_tool`
- `test_quick_action_invokes_the_declared_endpoint_and_opens_its_route` — 宣言だけして呼ばないと、利用者には押しても何も起きない項目に見える。
- `test_command_invocation_rejects_unknown_kind_and_missing_contribution`
- `test_command_open_route_is_confined_to_its_own_addon`
- `test_command_without_a_route_reports_success_without_navigating`
- `test_a_progressing_agent_tool_is_not_cut_by_the_total_time`
- `test_a_silent_agent_tool_is_still_cut_and_canceled`
- `test_prompt_state_is_preserved_only_for_addon_driven_release`
- `test_a_prompt_state_from_another_instance_is_discarded` — モデルや ctx が変われば、書き出した形と受け取る形が合わない。黙って捨てる。
- `test_an_idle_slot_is_saved_even_though_it_reports_no_token_count` — 空いている slot は抱えているトークン数を返さない（返すのは処理中の
- `test_a_snapshot_is_refused_when_ram_would_run_out` — tmpfs は RAM を食う。逼迫すれば swap へ落ち、落ちた時点で速さの理由が
- `test_the_unit_creates_the_slot_save_path_before_starting` — llama-server は --slot-save-path の置き場が無いと起動を拒否する（usage を
- `test_the_snapshot_is_off_until_the_restored_slot_can_rewind` — 復元した slot には文脈チェックポイントが無く、前方一致が途中で崩れると
- `test_the_addon_reason_reaches_the_caller` — Add-on が名乗った理由を握り潰さない。

### backend/tests/test_addon_failure_context.py

目的: 目的: Add-on の実行の失敗が、ホストの識別子と上流の参照を保ち、安全なエラーコードだけを返すこと。 評価: MCP の失敗 Job が両方の識別子と安全なコードを保つ。stdio のエラーは長い説明でも参照を保つ。不透明でない・無制限な参照は拒否。待ちの時間切れでも上流の ID を捏造しない。 対象: feature:addons, file:backend/app/addons/agent_mcp.py

- `test_upstream_failure_rejects_unbounded_or_nonopaque_references`
- `test_mcp_failed_job_preserves_both_identifiers_and_safe_error_code`
- `test_stdio_error_keeps_references_even_with_a_long_explanation`
- `test_wait_timeout_retains_host_id_and_does_not_invent_upstream_id`

### backend/tests/test_addon_gpu_lending.py

目的: Add-on（MediaForge / SonicForge）へ常駐 LLM が GPU を貸す（Models の「Add-on への GPU の譲り方」）。 実機で起きていたこと（2026-11-15）: Strata が GPU を埋めていると、LLM の provider は llama.cpp しか降ろさないので「0 バイト空けた」と答え、Add-on は RAM へ流れるか待ち続けた （画像が cpu_offload で 235 秒、GPU なら約 3 秒）。

- `test_a_resident_strata_is_released_for_an_addon` — llama.cpp だけを見ていたので、Strata が載っていると 0 バイトで断っていた。
- `test_llm_first_never_releases`
- `test_auto_does_not_wait_for_a_busy_llm` — auto は推論中の LLM を待たない（OpenCode のサブエージェントを止めない）。
- `test_swap_waits_for_the_running_inference_and_holds_new_ones` — swap: 走っている推論は終わるまで待ち、その間に来た要求で取り消さない。
- `test_an_llm_request_does_not_release_the_large_runtime` — 別の LLM のために大きなランタイムを降ろすのは prepare_switch の仕事。
- `test_broker_lends_the_gpu_before_placing_on_ram` — RAM が空いていても、LLM が暇なら先に GPU を借りる。
- `test_broker_places_on_ram_when_the_llm_keeps_the_gpu`
- `test_the_gpu_comes_back_after_the_addon_is_done`
- `test_a_waiting_llm_request_gets_the_gpu_back_without_the_delay`
- `test_lending_expires`

### backend/tests/test_addon_health.py

目的: 目的: Add-on の健康確認が、失敗の閾値・復帰・リダイレクト・過大な応答・未承認の origin を扱い間違えないこと。 評価: 失敗が閾値を超えると利用不可になり、復帰する。degraded は健全 2 回で解ける。無効な Add-on は確認しない。リダイレクト・過大な応答・未承認の origin は失敗にする。異常が続いたときだけ 1 度知らせ、ホームに出し、治れば消える。準備待ちは知らせない。お休み中の異常は、明けてもまだ続いているときに 1 度だけ届ける。役目が止まった異常は、お休み中でも起こすかを AI に聞き、答えられない・長引くときは起こす。 対象: feature:addons, file:backend/app/addons

- `test_health_failure_threshold_and_unavailable_recovery`
- `test_degraded_requires_two_healthy_checks_to_clear`
- `test_health_rejects_redirect_oversize_and_unapproved_origin`
- `test_health_poll_skips_disabled_addons`
- `test_lasting_trouble_is_told_once_and_leaves_home_when_healed` — 3 分続いた異常だけを 1 度知らせる。準備待ち（モデルの未導入など）と一瞬の切断では鳴らさない。
- `test_trouble_at_night_is_told_in_the_morning_unless_healed` — 目的: お休み中に始まった異常が、朝になっても誰にも届かないままにならないこと。
- `test_at_night_the_ai_decides_whether_to_wake` — 目的: 夜に役目が止まったとき、AI の答えどおりに、起こす・10 分後に聞き直すこと。治れば聞かないこと。
- `test_rules_wake_when_the_ai_cannot_answer_or_waits_too_long` — 目的: 預かり物があるのに、AI の不調や様子見の続けすぎで朝まで黙らないこと。預かり物が無ければ起こさないこと。
- `test_the_cloud_is_asked_first_only_when_allowed` — 目的: 外のモデルは許可されたときだけ先に聞き、だめなら手元のモデルに聞くこと。無料の枠は使わないこと。
- `test_what_a_healthy_addon_holds_does_not_reload_the_list` — 目的: 正常な拡張機能が預かり物の報告（message）を変えても、全画面の一覧の読み直しを起こさないこと。

### backend/tests/test_addon_inbox.py

目的: 受け取り箱: ほかの機械の Add-on が作った成果物（asset）を、この機械に写して持つ。 目的: - 通信が切れても続きから受け、大きさと SHA-256 が合った物だけに本当の名前を付ける。同じ物は 1 回だけ取る。書きかけを完成品に見せない。 - 置き場は設定に従い、外付けが抜ける・固まる・書けないときは内蔵へ自分で切り替えて、受け取りも画面も止めない。守る資料は内蔵だけ。 - 掃除は古い順で、残す印の物と、自分の記録に無い物は消さない。別の人の物は見えず、HTML などは画面の中で開かない。 根拠: 2026-12-27 利用者「AONEXIS には、MAC 側に成果物が渡るようにして。推論 PC で生成した場合は一時フォルダに移動するとか Project Lab フォルダに移動するとか」 「MAC 本体の寿命を向上させるため、書き換えが多いルートは外部接続の SSD を使うこと」。約束は docs/addon-lending.md の「受け取り」。 対象: feature:addons, api:GET /api/v1/addon-inbox, api:GET /api/v1/addon-inbox/settings, api:PUT /api/v1/addon-inbox/settings, api:GET /api/v1/addon-inbox/{item_id}/content, api:PUT /api/v1/addon-inbox/{item_id}/keep, api:POST /api/v1/addon-inbox/{item_id}/project, api:DELETE /api/v1/addon-inbox/{item_id}, api:POST /api/v1/addons/agent-mcp/call, file:backend/app/addons/inbox.py, file:backend/app/addons/inbox_router.py 評価: 貸す側は httpx の作り物（約束どおりの見出しと Range）。外付けは一時フォルダで代え、抜けた・固まったは確かめる関数を替えて起こす。残った物は、隠しファイルまで数える。

- `test_a_cut_transfer_continues_from_where_it_stopped` — 目的: 途中で 2 回切れても、届いた所の続きから頼み、元と同じ中身になること。次に頼まれたら、もう取りに行かないこと。
- `test_a_lender_that_restarts_from_the_head_is_written_from_the_head` — 目的: 続きを頼んでも相手が 200 で頭から返したら、書き足さずに頭から書き直すこと。 評価: 中身が 1 回分だけであること。
- `test_a_body_that_differs_from_its_claim_is_never_shown` — 目的: SHA-256 か大きさが合わない物は、1 回だけ取り直し、それでも違えば何も残さずに断ること。
- `test_a_lender_that_stays_away_is_given_up_and_continued_next_time` — 目的: 切れたままの相手は、決めた回数で諦め、次に頼まれたら、届いていた所の続きから受けること。 評価: 頼んだ回数と、次の位置。
- `test_only_a_passing_failure_is_tried_again` — 目的: 無い・断られたはすぐ止め、混雑や停止（5xx）だけ間をあけて頼み直すこと。 評価: 誤りの種類と回数。 対象: receive。 根拠: 約束の「通信」。
- `test_the_same_asset_asked_twice_at_once_is_fetched_once` — 目的: 同じ物を同時に 2 か所から頼んでも、取りに行くのは 1 回で、同じ物を返すこと。
- `test_a_cancelled_transfer_is_continued_by_the_next_request` — 目的: 途中で取り消しても書きかけが見えず、次に頼んだ人が続きから受け取れること。前が守る資料なら、続きも守る資料のままであること。
- `test_a_name_from_the_other_machine_is_only_a_file_name` — 目的: 相手の言う名前で、フォルダの外へ出ない・隠れない・長すぎない・拡張子が付くこと。 評価: できた名前と、置いたフォルダ。
- `test_a_nameless_asset_gets_the_title` — 目的: 相手の付けた名前が id のままなら、頼んだ側の付けた題名で置くこと。人の付けた名前は変えないこと。拡張子は中身どおり。
- `test_the_same_name_gets_a_number` — 目的: 別の物が同じ名前でも、上書きしないこと。 評価: 両方の中身。 対象: receive の名前。 根拠: 依頼の「重なりを直す」。
- `test_too_little_space_is_refused_before_writing` — 目的: 空きが足りないときは、中身を書き始める前に、大きさと空きを言って断ること。 評価: 文、残った物。 対象: receive。 根拠: 依頼の「空きが足りないときは始める前に断る」。
- `test_a_missing_drive_falls_back_and_new_items_return_to_it` — 目的: 外付けが抜けたら、内蔵で受けて画面に理由を出し、戻ったら新しい物から外付けへ置くこと。前の物も見つかり、抜けている間も一覧から消えないこと。
- `test_a_frozen_drive_stops_neither_the_server_nor_the_transfer` — 目的: 外付けの読み書きが返って来なくても（macOS の許可待ち）、短く見切って内蔵で受け、その間もほかの応答を止めないこと。
- `test_a_drive_lost_in_the_middle_is_replaced_by_the_internal_disk` — 目的: 書いている途中で外付けが抜けても、内蔵で頭から受け直し、頼んだ人へ正しい物を返すこと。 評価: 置いた場所と中身、頼んだ位置。
- `test_a_full_drive_is_replaced_by_the_internal_disk` — 目的: 外付けの空きだけが足りないときは、断らずに内蔵で受けること。 評価: 置いた場所、外付けに残った物。 対象: receive。 根拠: 依頼の 3。
- `test_protected_material_stays_inside` — 目的: 守る資料の成果物は、外付けにも、設定で選んだ Project Lab にも自動では置かないこと。前に外付けへ置いた物が守る資料になったら、外付けから消すこと。
- `test_a_folder_that_leads_out_of_the_drive_is_not_used` — 目的: 外付けの置き場が別の場所を指すリンクなら、そこへは書かず内蔵へ置くこと。 評価: 置いた場所と、リンクの先。 対象: receive。 根拠: AGENTS.md の Path の検査。
- `test_the_place_follows_the_setting` — 目的: 既定では、Project Lab から頼んだ物はそのプロジェクトの assets へ、ほかは一時フォルダへ置くこと。選んだプロジェクトへ置く設定、無くなったプロジェクトでは一時フォルダに残ること。
- `test_a_tool_called_from_a_project_marks_its_job` — 目的: Project Lab のプロジェクトで動く AI が Add-on の道具を呼ぶと、その Job にプロジェクトが付き、結果を待つ時にはもう分かること（置き先を決める手がかり）。
- `test_moving_to_a_project_keeps_what_is_there` — 目的: Project Lab へ移すとき、同じ名前があれば番号を付け、一時フォルダからは無くなり、もう受け取った物として見つかること。一覧に出ない名前は直すこと。
- `test_sweeping_removes_only_its_own_old_items` — 目的: 日数を過ぎた物と、大きさの上限を超えた分を古い順に消し、残す印の物・受け取ったばかりの物・記録に無い物・Project Lab へ移した物は消さないこと。
- `test_sweeping_a_half_received_item_waits_a_day` — 目的: 途中で止まった書きかけは、1 日は続きのために残し、過ぎたら消すこと。 評価: 残ったファイル。 対象: sweep。 根拠: 書きかけを溜めないため。
- `test_another_persons_items_are_not_visible` — 目的: 一覧・中身・残す・移す・消すのどれでも、別の人の物は「無い」と答え、管理者には全員の物が見えること。同じ物を別の人が頼んだら、自分の分を持つこと。
- `test_media_is_seekable_and_pages_are_only_saved` — 目的: 画像・音・動画は途中からも読めて画面の中で開け、HTML と SVG は保存だけになること。機械の中の場所を画面へ出さないこと。
- `test_settings_moves_and_removals_are_recorded` — 目的: 設定・移す・消すが監査に残り、つないでいない場所や範囲の外の値は断ること。Project Lab へ移した物を一覧から外しても、プロジェクトの物は残ること。
- `test_only_connected_writable_external_disks_can_be_chosen` — 目的: 選べる外付けは、今つながっている、読むだけでない、別に足したディスクだけであること（起動ディスク・復旧用・開いた .dmg・ほかの場所は出さない）。

### backend/tests/test_addon_lending.py

目的: 目的: Add-on をほかの機械へ貸す側（docs/addon-lending.md）が、許可した相手の・許可した Add-on の・頼まれた 1 回ぶんだけを動かし、成果物を欠けずに渡すこと。 評価: 許可なし・取り消し後・違う秘密・貸していない Add-on・別の借り手の物は断る。資料は小分けで届き SHA-256 が合う物だけを使う。頼みの中の id は貸す側の物に置き換わる。 同じ key は 1 度しか始まらない。進み具合・取り消し・再起動・Range の続き・受け取り・3 日の掃除が約束どおり動き、頼まれた中身は監査に残らない。 対象: feature:addons, file:backend/app/addons/lending.py, file:backend/app/addons/lending_router.py, file:backend/app/addon_runtime/grants.py 根拠: 2026-12-27 利用者の 3 台の構成（推論 PC の Add-on を司令塔から使う）。docs/design-three-machines.md の段 3。

- `test_nothing_is_lent_before_the_administrator_compares_the_number`
- `test_a_wrong_or_missing_secret_is_refused_everywhere`
- `test_pending_requests_are_few_and_short_lived`
- `test_the_same_machine_connecting_again_replaces_its_old_permission`
- `test_only_lent_addons_can_be_seen_and_used`
- `test_the_page_needs_the_administrator`
- `test_uploads_arrive_in_pieces_and_must_match`
- `test_an_upload_name_is_only_a_file_name`
- `test_old_uploads_make_room_and_the_rest_is_refused`
- `test_a_run_reads_the_upload_writes_the_box_and_hands_the_result_over`
- `test_the_box_is_closed_after_the_run_and_never_opens_other_places`
- `test_what_a_local_run_would_refuse_is_refused_here_too`
- `test_file_actions_commands_and_workflow_nodes_can_be_lent`
- `test_progress_flows_and_cancel_reaches_the_addon_side`
- `test_the_same_key_starts_once_even_when_it_arrives_twice`
- `test_the_addons_reason_comes_back_without_its_private_text`
- `test_an_unhealthy_addon_says_why`
- `test_protected_material_is_marked_all_the_way`
- `test_assets_are_only_the_ones_in_the_answers_and_can_be_resumed`
- `test_an_asset_over_the_limit_leaves_nothing_behind`
- `test_revoking_stops_the_run_and_removes_everything`
- `test_taking_one_addon_back_stops_only_its_runs`
- `test_lending_stops_when_the_administrator_is_disabled`
- `test_teams_are_a_separate_permission_that_is_off_unless_chosen`
- `test_losing_the_team_permission_calls_the_registered_cleanup`
- `test_an_addon_taken_back_while_checking_does_not_start`
- `test_ready_uploads_gives_only_complete_files_of_the_same_borrower`
- `test_after_a_restart_running_work_is_interrupted_and_results_remain`
- `test_three_days_later_nothing_is_left`

### backend/tests/test_addon_navigation_icon.py

目的: Add-on が名乗ったアイコンが、実際に画面まで届くか。 実測: Quick Actions の Add-on 項目が Apps と同じ一覧アイコンで描かれていて、 どちらを押せばよいのか分からなかった。manifest には icon が書いてあり、 payload にも載っていたが、UI がそれを読まずに固定の形を使っていた。 片側だけ直しても意味が無い経路なので、両端を見る。

- `test_the_declared_icon_survives_serialisation` — payload から落ちると、UI は何を描けばよいか知りようがない。
- `test_an_addon_may_leave_the_icon_out`
- `test_the_ui_reads_the_declared_icon_wherever_addon_navigation_is_built` — 以前はサイドバーと Quick Actions の 2 か所で項目を作っていて、片方だけ直すと
- `test_an_unknown_icon_never_falls_back_to_the_apps_glyph` — 知らない名前を Apps の一覧アイコンに落とすと、Add-on が Apps と並んだ
- `test_first_party_addons_declared_icons_are_drawn` — SonicForge は "audio" を名乗る。名前空間に無いとプラグインの形に落ちて、

### backend/tests/test_addon_proxy.py

目的: 目的: Add-on の frame を配信する proxy が、認証・資格情報の遮断・範囲応答・ストリーム・上限・WebSocket を守ること。 評価: frame cookie と不透明 subresource の認証、host の資格情報の除去と scoped token の付与、SSE・音声・Range 応答の流し読み、要求数・時間・応答サイズの上限、無効な Add-on の WebSocket の拒否、sandbox の CSP が保たれる。 対象: feature:addons, file:backend/app/addons

- `test_addon_frame_strips_host_credentials_injects_scoped_token_and_drops_set_cookie`
- `test_addon_frame_cookie_authenticates_opaque_subresources`
- `test_addon_frame_requires_auth_enabled_and_effective_view`
- `test_addon_frame_preserves_sse_without_buffering`
- `test_addon_frame_rejects_oversize_response_before_rendering`
- `test_addon_frame_enforces_request_limit_and_upstream_timeout`
- `test_addon_service_token_is_audience_bound_and_expires`
- `test_addon_frame_websocket_relays_messages_with_scoped_token`
- `test_addon_frame_websocket_rejects_disabled_addon`
- `test_addon_frame_websocket_uses_bridge_subprotocol_when_opaque_frame_has_no_cookie`
- `test_addon_frame_data_works_without_a_cookie_over_plain_http` — cookie を保存できない経路でも add-on の API へ届くこと。
- `test_addon_frame_cookie_outlives_a_short_absence` — 画面を開いたまま少し離れただけで API が一斉に 401 にならないこと。
- `test_addon_frame_streams_audio_instead_of_buffering_it` — 音は溜めずに流す。溜める上限で断ると、長い曲が再生できない。
- `test_addon_frame_streams_a_range_response` — 範囲で取りに来られたら、相手は少しずつ読む気でいる。溜めない。
- `test_addon_frame_still_bounds_what_it_streams` — 流す側にも上限は要る。終わらない応答に付き合い続けない。
- `test_addon_frame_still_rejects_an_oversize_json_response` — 普通の応答は今までどおり溜めて、上限で断る。
- `test_sandbox_csp_keeps_restrictions_and_resolves_only_same_origin`

### backend/tests/test_addon_registry.py

目的: 目的: Add-on の登録簿（導入・有効化・健康・無効化・実効一覧）が、権限や互換性に応じて正しい範囲だけを出すこと。 評価: 新しく要る capability があっても Add-on 全体を隠さない。無効化の保留は完了まで有効。ETag・revision は決定的に変わる。非互換の manifest は見えても有効にならない。未知の grant・symlink は拒否。setup が要る間は実行の寄与を隠す。 対象: feature:addons, file:backend/app/addons

- `test_registry_install_enable_health_and_uninstall_are_confined`
- `test_registry_rejects_unknown_grants_and_symlinked_directory`
- `test_effective_registry_filters_permission_health_and_partial_availability`
- `test_a_newly_requested_capability_does_not_hide_the_whole_addon` — 更新で機能が増えても、既に使えている画面を取り上げないこと。
- `test_setup_required_keeps_setup_ui_but_hides_execution_contributions`
- `test_effective_etag_and_revision_change_deterministically`
- `test_disable_pending_remains_effective_until_completion_and_can_be_canceled`
- `test_incompatible_managed_manifest_remains_visible_but_never_effective`

### backend/tests/test_addon_relay_tasks.py

目的: 目的: WebSocket の relay が、片側が終わったときに兄弟の task をすべて待ってから返ること。 評価: relay が戻る時点で、すべての兄弟 task が結合済み（取り残しが無い）。 対象: feature:platform-core, file:backend/app/websocket_tasks.py

- `test_relay_joins_every_sibling_before_returning`

### backend/tests/test_addon_residency_provider.py

目的: Add-on を「場所を空けられる側」として broker に参加させる。 これまで場所を空けられるのは常駐 LLM だけで、Add-on は時計で自分の model を 降ろすしかなかった。短くすれば続けて作るたびに読み直し、長くすれば他の枠を削る。 どちらに振っても片方が痛む。 実測: 2026-09-11  batch のあとに画像 worker が 19.4GB を抱えたまま残り、 音楽生成が 300 秒待って期限切れになった 2026-09-16  音楽の常駐を 180 秒で片付ける掃除が、走っている音楽 worker を 殺していた（失敗 12 件が 215.1 秒と 245.1 秒に割れ、差の 30 秒が 掃除の周期だった）

- `test_what_add_ons_hold_is_declared`
- `test_an_add_on_without_the_endpoint_is_counted_as_holding_nothing` — 古い Add-on はこの入口を持たない。持たないことを故障として扱わない。
- `test_an_unreachable_add_on_does_not_stop_admission`
- `test_asking_releases_and_reports_what_was_freed`
- `test_a_busy_add_on_is_left_alone` — 使用中のものを取り上げても、取り上げられた側が落ちるだけで取り合いは解決しない。
- `test_a_nonsense_declaration_is_bounded` — 壊れた Add-on が莫大な数を返しても、それに引きずられない。
- `test_another_device_is_not_this_provider_s_business`

### backend/tests/test_addon_retrieval_ai.py

目的: 目的: Add-on から使う検索用 AI（埋め込みなど）の入口が、認証・上限・identity を漏らさないことと、使用中の貸し借りを守ること。 評価: 認証と上限を守り、識別情報を漏らさない。切断で作業を取り消し、lease は成功・失敗・取消のいずれでも解放される。resolver は local の役割と不透明な revision を要る。HTTP は proxy・リダイレクトを使わず応答を検証する。 対象: feature:addons, feature:models, file:backend/app/addon_runtime

- `test_request_and_response_bounds`
- `test_resolver_requires_local_role_and_opaque_revision`
- `test_api_auth_bounds_and_no_identity_leak`
- `test_lease_released_on_success_failure_and_cancellation`
- `test_disconnect_cancels_work`
- `test_http_no_proxy_redirect_and_response_validation`

### backend/tests/test_addon_runtime_ai.py

目的: 目的: Add-on が使うホスト AI（生成・視覚・思考・明示の解放・local-only・来歴）が、他の利用者を横取りせず、provider やモデルを露出しないこと。 評価: 宣言と manifest が正しい。生成はホストが選んだ対象で動き識別子を漏らさない。解放は認証が要り、他の利用者・管理外 runtime・埋め込みには触れず、配信中や operator の拒否では降ろさない。local-only は厳密な真偽で、未検証の runtime には送らない。来歴は opt-in で検証済みの連続性が要る。 対象: feature:addons, feature:llm-gateway, feature:models, file:backend/app/addon_runtime

- `test_addon_ai_capability_is_manifest_valid`
- `test_addon_ai_complete_uses_host_selected_target_without_leaking_identity`
- `test_addon_ai_capabilities_do_not_expose_provider_or_model`
- `test_addon_ai_thinking_is_per_request_and_private`
- `test_addon_ai_thinking_rejects_coercion_before_provider`
- `test_addon_ai_rejects_unbounded_or_missing_vision_input`
- `test_ai_gateway_llama_vision_requires_mmproj_and_prefers_loaded`
- `test_addon_ai_release_is_refused_while_another_consumer_is_using_the_model` — ControlDeck chat / OpenCode / 他 add-on を横取りしないこと。
- `test_addon_ai_release_reports_the_freed_residency`
- `test_addon_ai_release_does_not_touch_an_unmanaged_runtime` — gateway 管理外の runtimeには手を出さない。
- `test_addon_ai_release_requires_a_valid_service_token` — 認証されていない要求で共有モデルを降ろさせない。
- `test_an_open_opencode_session_does_not_block_an_explicit_release` — OpenCode から add-on へ生成を頼む経路を殺さないための境界。
- `test_a_live_stream_still_blocks_an_explicit_release`
- `test_an_operator_opt_out_still_blocks_an_explicit_release`
- `test_an_embedding_instance_is_never_released`
- `test_local_only_rejects_unverified_runtime_without_sending_prompt`
- `test_local_only_is_strict_boolean`
- `test_local_only_revalidates_after_host_admission`
- `test_local_target_requires_managed_matching_loopback_and_existing_gguf`
- `test_opt_in_provenance_requires_verified_continuity`
- `test_provenance_is_strict_opt_in_local_only`
- `test_provenance_stream_cancellation_releases_without_attesting`
- `test_strata_ai_target_uses_preference_after_capability_and_loaded_filters`
- `test_provenance_selection_waits_for_ensure_ready_when_model_is_stopped` — 目的: 止まっているモデル（Strata の起動の記録がまだ無い等）で configured が先に失敗しても、
- `test_models_list_exposes_no_path_pid_or_port` — 目的: Add-on へ渡す一覧に、表示名・alias・runtime・起動中か・思考/画像の対応・文脈だけを出し、パス・PID・ポートを漏らさない。
- `test_chosen_alias_is_started_and_called` — 目的: model で選んだ alias が、既定の選択ではなくそのモデルで、既存の受け入れ（ensure_ready）を通って呼ばれる。
- `test_unregistered_cloud_or_doc_alias_is_refused`
- `test_alias_not_verifiable_as_local_is_403`
- `test_vision_needs_a_vision_model`

### backend/tests/test_addon_runtime_auth.py

目的: 目的: Add-on の runtime が受ける service token の検証（introspection）で、許可・無効・委任の主体を正しく扱うこと。 評価: scoped token で session・CSRF なしに確認できる。無効化中は fail-closed。安定した主体が投影され、失敗の理由は漏らさない。path・header・grant の束縛と、委任の主体の分離を守る。不正な委任は拒否。 対象: feature:addons, file:backend/app/addon_runtime/auth.py

- `test_introspection_accepts_scoped_service_token_without_session_or_csrf`
- `test_introspection_projects_stable_actor_subject_for_cross_call_ownership`
- `test_introspection_returns_inactive_without_leaking_failure`
- `test_introspection_fails_closed_when_addon_disabled_or_disable_pending`
- `test_runtime_dependency_binds_path_header_and_granted_capability`
- `test_runtime_principal_separates_correlation_subject_from_delegated_authority`
- `test_token_issuer_rejects_invalid_delegated_actor`

### backend/tests/test_addon_runtime_files.py

目的: 目的: Add-on の runtime が読む grant の中身と書く出力が、ホストのパスを漏らさず範囲に閉じること。 評価: 委任された grant だけ読める。メタデータ・内容にホストのパスを出さない。inode のすり替え・symlink の脱出を拒否。出力は Job と export grant に限り、パス・ファイル名・サイズの不一致を拒否する。 対象: feature:addons, file:backend/app/addon_runtime/grants.py

- `test_read_grant_metadata_and_content_never_expose_host_path`
- `test_context_actor_can_read_only_delegated_grant`
- `test_read_grant_rejects_inode_swap_and_symlink_escape`
- `test_output_staging_commit_is_job_and_export_grant_scoped`
- `test_output_commit_does_not_cross_device_replace_the_central_staging_file`
- `test_output_rejects_path_filename_and_size_mismatch`

### backend/tests/test_addon_runtime_gateway.py

目的: 目的: Add-on の gateway 文書が、許可された host の機能だけを広告すること。 評価: grant が無ければ host AI を広告しない。許可された capability だけ投影する。device session は grant と宣言した relay の両方が要る。 対象: feature:addons, file:backend/app/addon_runtime/gateway.py

- `test_gateway_document_projects_only_granted_host_capabilities`
- `test_gateway_document_does_not_advertise_host_ai_without_grant`
- `test_device_session_requires_both_grant_and_declared_relay`

### backend/tests/test_addon_runtime_job_credentials.py

目的: 目的: Add-on の Job の資格情報の更新で、実行中だけ同じ範囲の短命な資格情報を回し、終了した Job では失敗すること。 評価: 実行中の Job の更新で同じ範囲・短命の資格情報が回る。終了した Job の更新は fail-closed。 対象: feature:addons, file:backend/app/addon_runtime

- `test_active_host_job_refresh_rotates_same_scoped_short_lived_credential`
- `test_job_refresh_fails_closed_for_terminal_job`

### backend/tests/test_addon_runtime_resources_jobs.py

目的: 目的: Add-on が使う資源 lease と Job の API が、所有者・範囲・上限を守り、冪等であること。 評価: 所有者の強制・host Job の束縛・優先度、lease の更新・確認・無効化後の失敗、Job の更新が段階順・単調・レート制限を守ること、終了の整合の冪等、host_bytes（RAM 併載）の受け渡し、利用者ごとの同時上限が保たれる。 対象: feature:addons, feature:features-registry, file:backend/app/addon_runtime/resources.py

- `test_terminal_reconcile_from_new_call_is_idempotent_and_preserves_conflict`
- `test_terminal_reconcile_is_bounded_and_authorized`
- `test_job_control_reads_terminal_history_without_reviving_job`
- `test_historical_job_control_preserves_authority`
- `test_user_subject_creates_job_and_job_subject_attaches_without_duplicate`
- `test_job_subject_can_create_detached_durable_job`
- `test_new_job_credential_preserves_actor_and_grant_scope`
- `test_delegated_actor_subject_creates_and_operates_scoped_job`
- `test_resource_api_forces_owner_binds_host_job_and_enforces_priority_ceiling`
- `test_active_lease_refresh_rotates_same_scoped_short_lived_credential`
- `test_lease_refresh_rejects_wrong_scope_disabled_addon_and_terminal_job`
- `test_lease_refresh_fails_closed_after_addon_disable`
- `test_job_updates_require_phase_are_monotonic_rate_limited_and_terminal`
- `test_disable_cancels_waiting_and_job_but_keeps_active_lease_until_release`
- `test_external_jobs_have_per_addon_user_active_limit`
- `test_addon_facing_request_carries_host_bytes_through_to_the_broker` — RAM 併載の申告は add-on 側の契約にも要る。
- `test_host_bytes_without_host_in_preferred_devices_is_refused`
- `test_a_request_without_host_bytes_still_works`
- `test_lease_inspection_retains_owner_scope_and_terminal_states`

### backend/tests/test_addon_staged.py

目的: 目的: Add-on が Host の Job の中で自分の小さなデータ（参照音声）を預け、その Job の委譲先だけが読める短命の grant を受け取る口が、範囲に閉じること。 評価: 預けられるのはその Job の資格を持つ本人だけ（利用者の資格・委譲された実行・別の Job は不可）。委譲で入力の元の grant id が相手向けの写しに置き換わり、相手が中身を読める。別の Job・別の Add-on・承認外の相手・期限切れ・Job の終了後は読めず、実体は消える。大きさ・種類・中身の食い違い・件数の上限で断る。監査に残り、中身は監査にもログにも出ない。再起動の掃除と診断の数が働く。 対象: feature:addons, api:PUT /api/v1/addon-runtime/{addon_id}/jobs/{job_id}/staged, file:backend/app/addon_runtime/grants.py, file:backend/app/addon_runtime/delegate.py 根拠: 2026-12-19 TaleForge の CV スタジオが参照音声を SonicForge の sonic.voice.create（clone）へ渡す道が無かった（TF-I10）。

- `test_stage_delegate_and_target_reads_content_only_via_swapped_grant`
- `test_only_the_job_key_owner_can_stage`
- `test_other_job_and_other_addon_cannot_read_or_delegate`
- `test_unapproved_target_gets_nothing`
- `test_expired_is_unreadable_and_swept`
- `test_job_end_removes_data_and_grant`
- `test_startup_sweep_removes_leftovers_of_dead_jobs`
- `test_limits_type_sniff_and_count`
- `test_ttl_is_thirty_minutes_and_content_not_in_logs`
- `test_delete_by_owner`
- `test_selftest_reports_leftovers`
- `test_probe_for_the_route_is_refused_without_404` — Add-on が口の有無を確かめる方法を固定する（404 は「この ControlDeck に口が無い」の意味に使われる）。

### backend/tests/test_agent_tool_activity_label.py

目的: Add-on ツールの実行中表示が、何をしているか分かる語になること。 kind（addon.agent_tool.media-forge.media.generate）だけでは、画像を作っている のか動画なのか分からない。種別は引数にしか無いので、job を作る時に拾う。 拾えないと画面には「media-forge: media.generate」としか出ず、利用者からは 何が起きているのか分からない。

- `test_activity_is_readable`
- `test_unknown_tool_has_no_label` — 割り出せないものに嘘の名前を付けない。呼び出し側が従来の表記へ落とす。
- `test_label_is_english_only` — 画面の中で言葉を混ぜない。add-on の label もツール名も英語である。

### backend/tests/test_agent_tool_jobs_listing.py

目的: Add-on の agent tool（MCP）実行を kind の前方一致で取り出せること。 Home の widget は専用の API を持たず、job の kind だけで絞り込む。 kind の作り方が変わると widget が黙って空になるので、形を固定する。

- `test_agent_tool_job_kind_carries_the_addon_and_tool` — kind は `addon.agent_tool.{addon_id}.{contribution_id}`。
- `test_listing_filters_agent_tool_jobs_by_prefix` — 前方一致で add-on ツールだけを取り出せること。

### backend/tests/test_alerts.py

目的: 目的: アラート（ルール・評価・通知チャネル）が、発火・解決・暗号化・失敗の扱いを正しく行うこと。 評価: ルールは発火して解決する。アプリ停止ルールは対象を要る。ログのエラー規則は新しい行だけを数え再起動後も続く。チャネルの CRUD は秘密を伏せ、メールは暗号化・STARTTLS・検証される。外部送信の失敗は報告され、ログに宛先の秘密を出さない。viewer は読むだけ。 対象: feature:alerts, file:backend/app/alerts

- `test_channel_crud_and_masking`
- `test_email_channel_is_encrypted_masked_and_validated`
- `test_email_notification_uses_starttls_login_and_message`
- `test_notification_failure_log_does_not_include_destination_secret`
- `test_dispatch_reports_external_delivery_failure`
- `test_rule_crud`
- `test_app_down_rule_requires_app`
- `test_application_alert_rules_require_registered_target`
- `test_log_error_rule_tracks_only_new_lines_and_survives_restart`
- `test_application_alert_metric_values`
- `test_legacy_app_down_threshold_still_fires`
- `test_alert_evaluation_fires_and_resolves`
- `test_operator_and_metric_helpers`
- `test_viewer_can_read_but_not_edit_alerts`

### backend/tests/test_amd_gpu_profiles.py

目的: 目的: AMD GPU の電力・クロックのプロファイルを、固定の helper と GPU の属性だけに書いて適用すること。 評価: 固定 argv の helper で適用する。preset は auto に戻し、custom は明示のクロックを保つ。特権 helper は検証して GPU の属性だけに書く。quiet は mclk をちょうど 1 段下げる。 対象: feature:models, file:backend/app/models_mgmt

- `test_quiet_lowers_mclk_by_exactly_one_level`
- `test_presets_restore_auto_and_custom_keeps_explicit_clocks`
- `test_apply_profile_uses_fixed_helper_argv`
- `test_privileged_helper_validates_and_writes_only_gpu_attributes`

### backend/tests/test_android_sdk.py

目的: Android SDK（コマンドライン）の機能と、箱への受け渡し、ホストの adb の案内。 目的: - 取得元の目録（URL・sha256）が固定で、公式のホスト（dl.google.com・https）以外へ行かないこと。取得は偽物に差し替える（本物を落とさない）。 - sha256 が違えば取り込まず止まること。zip の中のパスの逃げ出し（.. ・絶対パス・リンク）を拒否すること。 - sdkmanager は argv（shell なし）で呼び、ライセンスの yes はライセンスに同意したときだけ渡すこと。同意なしでは何も取得しない。 - 選べる platforms / build-tools は目録の範囲だけ。入っていなければ箱へ何も足さない（argv・PATH・環境変数が変わらない）。 入っていれば読み取り専用で bind し、ANDROID_HOME・ANDROID_SDK_ROOT・PATH（platform-tools など）を渡し、エージェントへの前置きに道具の場所を書く。 - ホストの adb サーバー（adb のプロセス・5037 番の待ち受け）の検出と、kill-server（偽の実行・shell なし）。 - 機能の API は同意なしでは 422、同意があればジョブになること。自動更新の対象にならないこと。 根拠: 2026-11-27 利用者「Android とかにも対応してね」（M5・iOS・Android の開発を OpenCode で）。 本物の SDK・npm・pip・apt は取得しない（取得は fetch・run を差し替える）。

- `test_catalog_is_pinned_to_google_official`
- `test_real_fetch_refuses_hosts_outside_catalog`
- `test_install_without_consent_fetches_nothing`
- `test_install_runs_sdkmanager_with_argv_and_licenses_only_when_accepted`
- `test_sha256_mismatch_stops_before_extract`
- `test_zip_path_escape_is_rejected`
- `test_zip_symlink_member_is_rejected`
- `test_unexpected_zip_layout_is_rejected`
- `test_failed_sdkmanager_does_not_mark_installed`
- `test_missing_java_stops_before_fetch`
- `test_update_needs_recorded_consent_and_uninstall_stays_inside`
- `test_nothing_added_to_box_when_not_installed`
- `test_installed_sdk_goes_to_box_readonly_with_env_and_path`
- `test_usb_notes_include_android_only_when_installed`
- `test_host_adb_detected_by_process_or_port`
- `test_kill_host_adb_uses_argv_without_shell`
- `test_feature_is_registered_and_never_auto_updated`
- `test_install_api_requires_consent`
- `test_devices_api_reports_host_adb_only_with_android_device`
- `test_stop_host_adb_api_runs_kill_server`

### backend/tests/test_aonexis_name.py

目的: 製品名 AONEXIS（旧 Ubuntu Control Deck）。 目的: 人の目に触れる名前は AONEXIS になり、識別子は旧名のまま残ること。 根拠: 2026-12-21 利用者「Ubuntu ControlDeck 改めて、AONEXIS とする。Linux も Mac 側も変更し、Readme やリポジトリ名称も変更して」。 対象: 画面の題名・PWA の名前・設定の既定値、本番の自動更新の取得元と Release の名前、画面と API の合言葉。 評価: 識別子を変えると、旧名のまま動いている本番（推論 PC）の自動更新・常駐・画面の送信が壊れる。名前と識別子を別々に確かめる。

- `test_people_see_the_new_name`
- `test_old_default_names_in_existing_settings_read_as_the_new_name` — 推論 PC と Mac の config.yaml には、見本から写した旧名が書いてある。そのままだとログイン画面に旧名が残る。
- `test_updates_reach_both_the_renamed_and_the_old_repository` — 本番の取得元は旧名のまま（GitHub が転送する）。新しい名前へ直しても更新を断らない。
- `test_identifiers_keep_the_old_name` — Release のタグ・画面から API への合言葉は、本番の旧い版と話が通じるよう変えない。

### backend/tests/test_api_rate_limit.py

目的: 目的: HTTP API・ダウンロード・WebSocket の握手のレート制限が、直接の peer を基準に働くこと。 評価: 直接の peer で制限される。スライディングウィンドウで再試行時間が出て、鍵の数が有界。WebSocket の握手は制限超過で 4429 で閉じる。 対象: feature:auth-access, file:backend/app/security/rate_limit.py

- `test_sliding_window_limit_retry_and_key_bound`
- `test_http_api_and_download_limits_use_direct_peer`
- `test_websocket_handshake_rate_limit_closes_4429`

### backend/tests/test_app_gpu_usage.py

目的: 目的: アプリごとの GPU 使用量（DRM の fdinfo）を、プロセスツリー全体で重複なく数えること。 評価: DRM fdinfo は常駐 VRAM とエンジン時間を優先して読む。継承された DRM クライアントを 1 度だけ数える。差分は有界。DRM を持たないアプリは 0。 対象: feature:apps, file:backend/app/applications

- `test_parse_drm_fdinfo_prefers_resident_vram_and_engine_time`
- `test_collect_drm_usage_uses_bounded_deltas_and_process_tree`
- `test_collect_returns_zero_for_app_without_drm_clients`
- `test_collect_counts_inherited_drm_client_once_across_process_tree`

### backend/tests/test_app_health.py

目的: 目的: アプリの健康確認（TCP・HTTP・ファイル・許可されたコマンド）が、安全な範囲で動き、失敗をアプリの状態へ反映すること。ファン名の判定も含む。 評価: TCP/HTTP/ファイルの確認が動き、ファイルは許可された根に限る。コマンドは登録された ID だけで固定 unit・出力を隠し、argv を出さない。失敗は degraded にする。CPU ファンの判定は PSU・GPU のファンを取り違えず、ラベル→選んだ番号の順に使う。 対象: feature:apps, file:backend/app/applications/health.py

- `test_tcp_and_http_health_checks`
- `test_file_health_check_enforces_allowed_root`
- `test_health_config_api_and_manual_check`
- `test_failed_health_marks_running_app_degraded`
- `test_allowed_command_health_uses_fixed_systemd_unit_and_hides_output`
- `test_command_health_is_fail_closed_without_registered_id`
- `test_health_command_catalog_does_not_expose_argv`
- `test_the_cpu_fan_uses_the_label_then_the_chosen_number`
- `test_a_non_super_io_chip_is_never_read_as_the_cpu_fan` — PSU や GPU の fan を CPU fan として出さない。
- `test_the_sensors_naming_is_used_when_the_driver_gives_no_label` — ドライバが番号しか出さない板でも、/etc/sensors.d が名付けていれば拾える。

### backend/tests/test_approvals.py

目的: L2 の承認: 依頼・承認（その時点のコミットだけマージ）・却下と、Web の入口。

- `test_request_is_deduplicated_and_listed`
- `test_bad_requests_are_rejected`
- `test_approve_merges_only_the_reviewed_commit`
- `test_a_changed_pr_is_not_merged`
- `test_a_merge_github_reports_as_failed_but_did_land_counts_as_merged` — gh can answer 'Merge already in progress' although the merge went through (seen on #411).
- `test_a_pr_merged_at_another_commit_is_still_a_failure`
- `test_reject`
- `test_ids_cannot_escape`
- `test_web_requires_settings_manage`
- `test_an_approved_controldeck_pr_is_released_and_applied_promptly`
- `test_other_repositories_are_only_merged`

### backend/tests/test_apps_api.py

目的: アプリ内Webビュー（/appview reverse proxy）のテスト。

- `test_appview_proxy_unknown_app_returns_404`
- `test_appview_referer_fallback_redirects_absolute_paths`
- `test_appview_referer_fallback_ignores_api_and_assets`
- `test_updating_an_app_with_a_health_check_does_not_500` — model_dump は入れ子のモデルも dict にする。set_health_check は
- `test_updating_an_app_without_a_health_check_leaves_it_alone`
- `test_appview_does_not_let_an_app_replace_the_login` — 登録したアプリの返事の Set-Cookie で、AONEXIS のログイン（cd_session）を消す・すり替えることはできない。アプリ自身の Cookie は 1 つずつ通る。

### backend/tests/test_apps_url.py

目的: 目的: アプリの URL ショートカットの作成とアイコンのアップロードが、検証され、パスを漏らさないこと。 評価: URL ショートカットは作れ、不正な URL は拒否される。アイコンのアップロードは無害化され、保存パスを漏らさない。 対象: feature:apps, api:POST /api/v1/apps

- `test_url_shortcut_create`
- `test_url_shortcut_rejects_bad_url`
- `test_app_icon_upload_sanitizes_and_does_not_leak_path`

### backend/tests/test_archive_import.py

目的: チャットに添付した圧縮ファイルを OpenCode のプロジェクトへ展開する（archive_import）と、添付・送信の受け口。 目的: 2026-11-18 利用者の依頼「OpenCode の開発中に ZIP や RAR を添付し、中身がソースコードならプログラムの フォルダに置いて参照できるように」。外から来たファイルなので、展開する前と後の両方で危ないものを断る。 - ZIP・7z・tar を展開できる（RAR は 7z が読む。作る道具が無いので 7z で代表する） - 空のプロジェクトなら直下へ、既存のファイルがあれば imports/<名前>/ へ。上書きしない - 中身が 1 つのフォルダだけなら、その中を展開先の直下にする - `..`・絶対パス・リンク・宣言を偽った圧縮爆弾・パスワード付きを断る - OpenCode 以外の機能で圧縮ファイルを送ると断る（展開先が無い）

- `test_zip_into_an_empty_project_lands_at_the_root`
- `test_existing_project_gets_imports_folder_and_nothing_is_overwritten`
- `test_tar_and_7z_are_extracted`
- `test_dangerous_entries_are_rejected_before_extracting`
- `test_a_bomb_that_lies_about_its_size_stops_while_writing`
- `test_upload_accepts_archives_and_send_requires_opencode`
- `test_file_list_counts_only_what_was_extracted_not_git` — 新しいプロジェクトの git init の中身（.git/hooks など）を、展開したファイルとして数えない（レビュー指摘）。
- `test_7z_with_a_link_is_rejected_and_a_lying_7z_is_stopped_while_extracting`
- `test_imports_link_and_broken_layout_are_reported_as_archive_errors`
- `test_canceled_archive_is_deleted`

### backend/tests/test_assistant_auto_model.py

目的: 目的: AI アシスタントのヘッダの「auto」に出す実モデル（llm-endpoints の auto_resolves_to）が、 ゲートウェイの転送と同じ解き方（選択中のランタイムの優先モデル・載っているもの優先）になること。解けないときは None。 根拠: 2026-11-23 利用者の通し（評価 U11）。「auto」では実際に何のモデルが動くか分からなかった。

- `test_auto_target_follows_selected_runtime_preference_and_loaded`
- `test_auto_target_is_none_when_nothing_registered`

### backend/tests/test_assistant_github.py

目的: 目的: GitHub の認証を箱へ渡さず clone・push・PR を扱う。根拠: 2026-12-22 OpenCode・Nexarch の依頼。

- `test_host_only_credential_and_revocation`
- `test_github_skill_and_link`
- `test_nexarch_closed_team`
- `test_workflow_api_for_admin_only`
- `test_a_slow_gh_is_left_to_finish` — gh は期限の近いトークンを入れ替えてから返すことがあり、途中で止めるとログインを失う（gh 2.108 の `gh auth token --help`）。

### backend/tests/test_assistant_image_sources.py

目的: 目的: 同じ返答が作った MediaForge 画像だけを保存する。 根拠: 2026-12-14 利用者の要望。所有者や OpenCode のターンが違う仕事は表示しない。 対象: file:backend/app/workflows/assistant_image_sources.py

- `test_mediaforge_adapters_use_real_job_not_model_ids`
- `test_workspace_capture_authority_and_write_limit`
- `test_web_images_begin_at_configured_search_and_keep_source`
- `test_web_image_download_checks_redirect_types_and_bounds`
- `test_local_tool_result_becomes_downloadable_reply_image` — Run the real local chat tool loop/checkpoint and retrieve the resulting raster.

### backend/tests/test_assistant_nexarch_tasks.py

目的: AI アシスタントから Nexarch の仕事ごとの操作・取り込み・閉じる（nexarch_team_task・nexarch_team_finish）の試験。 目的: 利用者（2026-11-29）「基本的には AI アシスタントから全ての状態にアクセスでき、管理できるように」。 画面で「仕事『核…』が止まっています（確認が通らず、自動で直せませんでした）」と出ても、アシスタントはチーム全体の 止める・再開と伝言しかできなかった。次を守る: - 各 action が既存の処理（leader_mcp・team_roles・team_runner・team_leader）を呼ぶ（新しい処理を並べて作らない）。 - 他の利用者のチーム・チームリーダーの仕事でないものには触れない。状態が合わない仕事は 409 で断る。 - status に止まった理由（blocked_reason）と確認の失敗の出力の末尾が出る。 - 取り込み・閉じるは利用者の確認（confirmed_by_user）が無ければ何も変えず、内容だけ返す。状態を変える道具は監査の対象。 根拠: 利用者の依頼（2026-11-29）と、本番の画面で止まった仕事をアシスタントから直接扱えなかったこと。 既存の試験（t3c の assistant_tools）は status・message・control だけで、これらは見ていない（docs/test-catalog.md で確認）。

- `test_status_shows_why_a_task_is_blocked` — 画面と同じ「止まった理由」を、アシスタントが読めること（理由・次の手の案内・確認の失敗の出力の末尾）。
- `test_each_task_action_calls_the_existing_function`
- `test_task_actions_refuse_wrong_state_and_foreign_things`
- `test_real_drop_and_redo_change_the_board` — 既存の処理を通した結果が板に出ること（取り下げは dropped・理由つき。やり直しは todo＋指示）。
- `test_finish_needs_user_confirmation_then_calls_land_and_close`
- `test_land_refuses_when_nothing_to_land` — 取り込める結果が無いチームは、確認があっても既存の land が 409 で断る。
- `test_tools_are_listed_and_mutations_are_audited`
- `test_close_stops_running_worker_and_leader_runs` — 目的: チームを閉じるとき、走っている担い手・リーダーの実行を止めてから閉じる（画面もアシスタントの道具も同じ処理）。

### backend/tests/test_assistant_planner.py

目的: 目的: アシスタントの依頼の振り分け（チャットか調べものか・深さ）が、ルールと LLM の計画で正しく決まり、画面とサーバーで一致すること。 評価: ルールで決まる依頼は LLM に回さず正しく決まり深さも付く。Web と論文は 1 つの計画に結合する。LLM の計画は構造化 JSON から検証され、不正ならチャットに戻る。調べものは重複 URL を 1 つにまとめる。画面とサーバーが同じ語の表を読む。 対象: feature:assistant, file:backend/app/workflows/assistant_planner.py

- `test_rule_plan_combines_web_and_academic`
- `test_llm_plan_uses_structured_json`
- `test_invalid_llm_plan_falls_back_to_chat`
- `test_route_api_returns_validated_plan`
- `test_send_rejects_mismatched_plan`
- `test_research_combines_sources_and_deduplicates` — research は、依頼の理解 → 検索 → 本文 → 論文を 1 つの流れで集め、同じ URL を 1 つにまとめる。
- `test_rule_plan_matches_routing_cases_and_sets_depth` — ルールで決まるべき依頼はルールで正しく決まる（LLM に回してチャットにしない）。
- `test_frontend_and_backend_share_the_routing_words` — 画面とサーバーが同じ語の表を読む（ずれると判定が食い違う）。
- `test_llm_plan_can_choose_deep`

### backend/tests/test_assistant_search_order.py

目的: AI の文脈の検索（context.search_and_build）の並べ方の試験。 目的: AI アシスタント・Nexarch のリーダー・特許の AI 支援が使う検索が、Knowledge の画面の串刺し検索と同じ式（unified_search.score_pool）で 並べ直されること。並べ直しは順番を変えるだけで、関所で外れた資料を戻したり、番号が一致した文書を下げたりしないこと。 根拠: 2026-12-26 利用者「検索の効率化」。同じ 53 問で、AI の道だけ MRR が 0.16 低かった（並べ直しが無かった）。直して R@5 0.73→0.85・MRR 0.60→0.70。 対象: file:backend/app/knowledge/context.py, file:backend/app/knowledge/unified_search.py, file:backend/app/knowledge/documents.py

- `test_reranker_decides_the_order`
- `test_rerank_never_sees_or_returns_what_the_gate_removed`
- `test_exact_number_stays_first`
- `test_fulltext_only_does_not_call_the_reranker`
- `test_noesis_is_asked_while_the_local_search_runs` — Noesis の答えを待つ時間を、手元の検索の時間に重ねる。番号は手元の資料の続きから振る。

### backend/tests/test_atlas_modern.py

目的: 目的: 現代語の層（knowledge/atlas_modern.py・計画 §11.4 の 1 の表記の現代化）と、P2 のチャンク（atlas_chunks.py）の試験。ネットへ出ない。 守ること: - 規則だけ（LLM なし・語の辞書なし）。変えた箇所は edits に残り、revert で原文へ完全に戻せる（原文は一字も変えずに持つための検算）。 - 入れてはいけない規則（誤変換しやすいもの）を、反例の試験として残す（くわ・づ・かう・ならう・外来語のカタカナ・助詞の へ・ひとり・彼はずっと）。 - OCR の行の例で、旧字体・空白・仮名遣いが現代語になり、数式の 〓 と数値は原文のまま残る。 - P2 のチャンクは原文と現代語の層が一対一。章は見出しで区切る。 根拠: 2026-12-11 計画 §11.4（原文は一字も変えない・知識は現代語の層で書く）・利用者「誤変換しやすい規則は入れない」。

- `test_kana_rules`
- `test_okurigana_rules_need_a_kanji_and_a_continuation`
- `test_rules_that_would_break_modern_words_are_not_applied`
- `test_katakana_mixed_converts_only_particles_and_endings_not_loanwords`
- `test_katakana_is_left_alone_in_modern_hiragana_text`
- `test_revert_restores_the_original_exactly`
- `test_ocr_line_examples_become_modern_but_formulas_stay` — OCR の行の例（旧字体・空白・仮名遣い）が規則で現代語になる（原文の 〓・数式・数値は変わらない）。
- `test_chapters_split_at_headings_and_by_size`
- `test_chunks_from_text_for_books_without_layout`

### backend/tests/test_atlas_queue.py

目的: 目的: 手元の本を Atlas の処理へ流す台帳と係（knowledge/atlas_queue.py・atlas_store.py・atlas_cli.py）の試験。LLM・埋め込みは模擬。 守ること: - **区分の引き継ぎ**: 手元の本（機密・local_only）は手元の LLM だけで処理し、結果は文書の meta.atlas に置く。**Noesis へは何も送らない**（hub_link.call を呼ばない。呼べば落ちる）。 利用条件で AI に入力できない（prohibited）本は台帳へ入れない（日本語の理由）。 - 選別が include 以外（hold・exclude）の本は選別で止まる（P2・P3 を作らない）。人が include にすると続く。 - 段の版: 済んだ段の版が今と同じなら飛ばし、版が違う段から後ろだけを作り直す（backfill をもう一度流しても何も積まない）。 - backfill は既存の文書を積み、--dry-run は積まずに数える。台帳は「再起動」（メモリを捨てる）で続きから。CLI の status が 1 冊ごとの測定（A で落ちた数・B の印）を見せる。 根拠: 計画 §11.1・§11.3、利用者「区分を引き継ぐ・backfill・済んだ段は版で飛ばす・測る口」（2026-12-11）。

- `test_local_book_runs_all_stages_into_meta_and_never_calls_noesis`
- `test_prohibited_book_is_refused_with_a_reason`
- `test_hold_stops_at_triage_and_include_continues`
- `test_out_of_focus_book_is_held_even_if_llm_says_include`
- `test_title_rule_holds_without_llm`
- `test_stage_versions_skip_done_stages_and_rebuild_from_the_stale_one`
- `test_backfill_counts_and_dry_run`
- `test_restart_resumes_running_items_and_pause_resume`
- `test_busy_foreground_puts_the_book_back_to_waiting`
- `test_cli_status_shows_per_book_measurements`
- `test_ledger_survives_in_the_file_and_is_reread_when_another_process_changes_it`
- `test_queue_loop_sleeps_when_idle_and_wakes_when_a_book_is_queued` — 根拠: 待ちが無くても 5 秒ごとに台帳を見ていた（空回り）。待ちが無いときは眠り、足されたとき（別スレッドからでも）起こす。

### backend/tests/test_atlas_wave1.py

目的: 技術の体系（docs/PLAN-knowledge-atlas.md）の波 1 の試験。 目的: (1) 判定シートの種類 public_domain（保護期間満了は公開・本文あり／許諾・裁定は書誌だけ）が入口と同じ結果になること、 (2) （2026-12-13 に NDL の layouttext の変換の試験を削除。欠番）、 (3) 旧字体・OCR の空白の正規化が索引と問いの両方に効き、新字体の問いで旧字体の本文が引けること、 (4) Deep Research の情報源 knowledge と CLI が同じ串刺し検索を呼び、守りの区分（consumer）が効くこと。 評価: 見本で、新字体の問いが旧字体の本文を引け、正規化を外すと引けなくなる。守る資料は cloud の結果に出ず、人（human）には出る。 対象: feature:knowledge, route:search-unified, file:backend/app/knowledge/policy_sheet.py, file:backend/app/knowledge/kanjivar.py, file:backend/app/knowledge/search_cli.py 根拠: 計画 §4.3・§5・§10。

- `test_public_domain_is_public_allowed_with_fulltext`
- `test_public_domain_bibliography_only_keeps_no_fulltext`
- `test_public_domain_rows_have_reason_and_basis`
- `test_admit_decides_store_fulltext_from_the_sheet_for_non_standards`
- `test_shinjitai_table_is_general_not_a_word_list`
- `test_shinjitai_data_file_is_a_clean_one_to_one_table`
- `test_geta_counting`
- `test_content_fingerprints_do_not_fold_variants` — 引用の照合・内容の指紋（patents/judge._flat → content_guard）は文字そのまま。検索の正規化の影響で指紋の値が変わらない。
- `test_index_and_query_go_through_the_same_folding`
- `test_new_kanji_query_finds_old_kanji_page_and_old_query_too`
- `test_without_folding_the_new_kanji_query_misses_the_old_kanji_page` — 正規化の前（旧字体のまま索引・問い）の状態: 新字体の問いは当たらない。これが正規化を足した理由。
- `test_search_results_carry_book_location_from_chunk_locator`
- `test_knowledge_search_for_deep_research_hides_protected_from_cloud`
- `test_deep_research_knows_the_knowledge_source_and_default_consumer_is_cloud`
- `test_cli_search_one_line_per_hit_and_respects_consumer`

### backend/tests/test_atlas_worker.py

目的: 目的: Atlas の処理の係（knowledge/atlas_worker.py）の試験。LLM も埋め込みも全部模擬（ネットへ出ない・本物の LLM を呼ばない）。 守ること: - 選別（P1.5）: 返事を検査して判定にし、重点の 9 分野の外の本は include にしない（hold へ寄せる）。返事は生のまま保存され、同じ返事を解析へ通し直せる。 - P3: **A（引用の一字一句の照合）**: 引用が原文のチャンクに無い項目は捨てる（落ちた数を測る）。quote_modern を付ける。as_of は刊行年。 **B（規則）**: 旧単位・旧規格・刊行年に当たった項目は outdated の候補にする。 - 2026-12-13: 国会図書館の本を Noesis から借りる道（jobs の atlas.*）は削除したので、その試験も無い。台帳の処理は test_atlas_queue.py。 根拠: 計画 §11.2・§11.4・§12.2・§15、利用者「A を必ず通す・B を通す・測る口」（2026-12-11）。

- `test_triage_parse_focus_guard_and_replay`
- `test_triage_rule_skips_llm_for_local_books`
- `test_validate_items_a_check_and_b_rules`
- `test_year_rule_marks_old_values_but_not_definitions`
- `test_exact_span_returns_the_original_substring_ignoring_whitespace`

### backend/tests/test_audit_aggregation.py

目的: 監査の記録のノイズ。 目的: Add-on の定常の成功の呼び出し（token の照会・Job の途中経過・lease の延長・橋）は 1 件ずつ残さず、 時間ごとの件数にする。失敗・拒否・Job の終了・管理操作は今までどおり 1 件ずつ。 根拠: 2026-11-29 全体の監査 §1.6（166,759 件中 89,893 件が token 照会の成功で、本物の操作が埋もれ肥大していた）。

- `test_routine_successes_become_one_hourly_row_with_a_count`
- `test_failures_and_terminal_updates_stay_individual`
- `test_other_actions_are_not_aggregated`

### backend/tests/test_auth.py

目的: 目的: ログイン・ログアウトと未認証の拒否の基本の流れ（CSRF・レート制限・監査・viewer の権限）が壊れていないこと。 評価: ログインは CSRF ヘッダーを要し、成功で me が返り、誤りは拒否・ブルートフォースは制限、ログインは監査に残る。ログアウトで無効、未認証は拒否、viewer はアプリを編集できない。 対象: feature:auth-access, api:POST /api/v1/auth/login

- `test_login_requires_csrf_header`
- `test_login_wrong_password`
- `test_unauthenticated_access_denied`
- `test_login_success_and_me`
- `test_login_recorded_in_audit`
- `test_logout`
- `test_viewer_cannot_edit_apps`
- `test_login_bruteforce_rate_limited`

### backend/tests/test_auto_projects.py

目的: 作業場所の自動作成と表示名（Nexarch・AI アシスタント・Project Lab 共通）の試験。 目的: CodeDEV 直下に変わらないフォルダ名で作業場所を自動で作り、利用者に見える名前は manifest の name だけにして後から書き換えられること、Project Lab から見られること、 Nexarch の「新しい作業場所」と AI アシスタントの会話ごとの作業場所が同じ部品を使うことを守る。 根拠: 利用者の発言（2026-11-27）「AI アシスタントからの OpenCode もそうだが、作業場所は既定の 作業場所に自動で名前を振ってもらって、後で書き換えられるようにし、そこを Project Lab からも 見られればよくないか？」。フォルダ名を変えないのは、OpenCode の会話の履歴がフォルダのパスに 結び付くため（指示書）。CodeDEV の外は realpath で断る（AGENTS.md のパス検証）。

- `test_create_auto_project_folder_name_manifest_and_collision`
- `test_default_name_and_name_validation`
- `test_set_display_name_keeps_other_fields_and_folder`
- `test_paths_outside_codedev_are_refused`
- `test_project_lab_rename_api_and_created_by`
- `test_nexarch_new_workspace_creates_in_codedev_and_opens_there`
- `test_nexarch_new_workspace_refused_when_codedev_outside_roots`
- `test_chat_workspace_per_conversation` — 会話ごとに別の作業場所。作った後は _last_code_project が同じ場所を返す（次のターンで使い回す）。
- `test_chat_workspace_is_created_even_when_default_project_path_is_set` — OpenCode の設定の既定の作業場所があっても、AI アシスタントの会話は会話ごとの作業場所を作る（使い回さない）。

### backend/tests/test_auto_spread.py

目的: 「自動」の LLM の依頼を、空いている手元の機械へも分けること（models_mgmt/auto_spread.py）。 目的: (1) この機械のモデルが空いていればこの機械。埋まっているか読み込んでいなければ、起きている手元の機械の読み込み済みのモデルへ (2) 会話や作業の続きは、同じ機械へ。並んで動く別の作業は、別の機械へ分かれる (3) 名指し・手で決めた割り当て・「1 台で」・ほかの機械から回ってきた依頼は、分けない (4) 外の機械・寝ている機械・依頼の収まらないモデル・道具や画像を扱えないモデルへは回さない (5) アプリの中の会話や下ごしらえも同じに分かれ、守る資料の会話が「外部」と取り違えられない (6) 埋まっているかは、作り物でない本物の数え方で、どのスレッドからも分かる。同時に来た依頼も 1 台に固まらない 根拠: 2026-12-28 利用者「一通りの機能を柔軟に分散して効率よく実行したい。自動で分散する方法と、手動で設定できる方法を持って」。docs/distributed-work.md。 対象: file:backend/app/models_mgmt/auto_spread.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/node_router.py, api:POST /api/v1/llm/v1/chat/completions 評価: 模擬の推論 PC（本物の HTTP）と、この機械の LLM の空きを切り替える作り物で、行き先を見る。

- `test_a_free_machine_here_comes_first_and_a_full_one_spreads`
- `test_the_next_turn_goes_to_the_same_machine` — 並んだ 2 つの作業が、この機械と推論 PC に分かれ、続きの依頼で行き来しない（読み込んだ文脈を捨てない）。
- `test_what_was_decided_by_hand_is_never_spread`
- `test_only_a_machine_that_can_answer_is_used`
- `test_a_machine_outside_is_never_used`
- `test_requests_really_go_there_and_stay_when_relayed` — 評価: ゲートウェイへの本物の要求が推論 PC の読み込み済みのモデルで答え、ほかの機械から回ってきた依頼は送り返さない。
- `test_calls_inside_the_app_spread_and_stay_in_hand`
- `test_a_generation_in_the_app_counts_as_busy` — 評価: アプリの中の会話が 1 つ動いている間、次の依頼は推論 PC へ。終われば、この機械へ戻る。並ばせる設定が切でも同じ。
- `test_requests_at_the_same_moment_do_not_pile_up` — 評価: 動き始める前の依頼も埋まっていると見る。枠 1 のこの機械と枠 2 の推論 PC へ、同時に 4 つ来たら 1・2 に分かれ、4 つ目はここで待つ。
- `test_looking_does_not_count` — 評価: 待ちの表示や「手元のモデルか」の確かめが何度読んでも、行き先には数えない。本当に送る所だけが数える。
- `test_parallel_work_counts_the_other_machine` — 評価: 調査などが同時に流す本数は、「自動」ならこの機械の枠と推論 PC の空き枠の合計。名指し・1 台で・この機械だけなら、この機械の枠だけ。
- `test_choosing_a_machine_by_hand_also_wakes_it` — 評価: 用途に機械を選ぶと、その機械の「寝ていたら自動で起こす」も入る。後から切ったら、選び直すまで切のまま。

### backend/tests/test_auto_update.py

目的: 本体の自動適用（L1）: 更新があり、使われていない時間が続いたときだけ始める。

- `test_waits_for_the_idle_period_then_starts`
- `test_activity_resets_the_idle_clock`
- `test_nothing_to_do`
- `test_can_be_turned_off`
- `test_result_is_reported_once`
- `test_manual_updates_are_not_reported_as_automatic`
- `test_busy_reasons_cover_open_opencode_sessions`
- `test_an_approved_release_skips_the_idle_wait`
- `test_an_approved_release_still_waits_while_busy`
- `test_a_prompt_for_another_release_is_ignored`
- `test_force_updates_even_while_busy` — 強制（既定は入）: 使われていても、待たずにすぐ適用する。利用者 2026-11-28「使われている時でも更新する。既定 On」。
- `test_force_still_skips_a_running_update`
- `test_defaults_check_every_5_minutes_and_force` — 既定は 5 分ごと・強制は入。強制の項目が無い古い保存（30 分ごと）は 5 分ごとへ移す。
- `test_force_waits_for_a_job_even_with_the_production_settings` — 本番の auto.json（force の項目が無い＝既定の force=True）で、実際の Job が動いているとき。busy_reasons は差し替えない。
- `test_force_starts_once_the_job_has_finished`
- `test_stopped_job_does_not_block_a_forced_update` — 止めた（interrupted）Job は動いていない。待たない。
- `test_a_release_that_keeps_failing_is_not_retried`
- `test_an_approved_release_is_tried_even_after_failures`
- `test_the_hold_is_kept_after_failures` — 戻した版の保留は、失敗の回数と関わりなく残り、新しい Release で解ける。
- `test_a_failing_release_is_announced_at_most_twice` — 5 分ごとの確認を 1 日分くり返しても、始めるのも失敗を知らせるのも 2 回まで。2 回目に、もう自動では試さないと伝える。
- `test_the_result_written_after_the_restart_is_still_reported` — 目的: 更新の結果の通知が、次の再起動まで届かないことを防ぐ。
- `test_an_isolated_copy_updates_itself_only_when_chosen` — 目的: 隔離したまま使い続ける写しでも、起動の設定で選んでいれば自動で更新する。検証用の起動では動かさない。
- `test_the_startup_runs_the_loop_only_where_updates_are_allowed` — 目的: 更新を許した起動では、起動の処理が自動更新の繰り返しを実際に始める。検証用の起動では始めない。
- `test_the_last_check_is_kept_for_the_screen` — 目的: 自動の更新が本当に確かめているかを、画面で分かるようにする。根拠: 2026-11-20 と 2026-12-26 の利用者

### backend/tests/test_aux_model_platforms.py

目的: 音声と検索モデルの機種別の導入。 目的: Mac と Linux で実行ファイル、wheel、モデル候補を正しく選ぶ。 根拠: 2026-12-21 Mac でも Linux 専用の部品を取得しようとし、導入できなかった。 評価: 実行ファイル名、配布物のハッシュ、機種別の候補、既存ファイルからの登録を照合する。 対象: file:backend/app/speech/irodori_native.py, file:backend/app/speech/venv_locks.py, file:backend/app/models_mgmt/role_presets.py

- `test_native_package_and_locked_wheels`
- `test_host_catalog_keeps_japanese_english_and_auto`
- `test_retrieval_only_offers_supported_models`
- `test_bge_reuses_llama_and_local_gguf`

### backend/tests/test_backup_restore_scripts.py

目的: ./deck.sh backup・restore の中身（scripts/backup.sh・restore.sh）を、一時の導入先で通す試験。 目的: 作ったバックアップから元の中身に戻り、上書きの前のものが欠けずに退避に残り、設定を読めないときに別の場所へ書かないこと。 根拠: 2026-12-23 別のチームの評価。Mac で、設定を読めないと ~/.local/share/control-deck へ書いて「リストア完了」と出る、退避の後に -wal を消すので 最後の書き込みが失われる、Linux で作ったものを戻すと設定の data の場所が合わなくなる、を確かめた。 対象: feature:backup, file:scripts/backup.sh, file:scripts/restore.sh, file:scripts/lib_paths.sh, file:backend/app/monitoring/router.py 評価: 本物のスクリプトを、偽の uname・launchctl と一時の HOME（空白と & を含む）で動かす。本物の launchd と ~/Library/LaunchAgents には触らない。

- `test_a_backup_brings_everything_back_and_keeps_what_was_there`
- `test_backup_is_readable_only_by_its_owner` — バックアップには暗号鍵・設定・DB が入る。ゆるい umask（022。端末や systemd の既定）で動かしても、書庫も置き場も他の利用者に開けない。
- `test_a_backup_also_closes_what_an_older_version_left_open` — 前の版は 0755 の置き場と 0644 の書庫を作っていた。次のバックアップで、既定の置き場と書庫をそろえる。
- `test_mac_stops_only_its_own_web_and_starts_it_again`
- `test_mac_tells_how_to_start_when_it_does_not_come_back`
- `test_mac_stops_when_the_settings_cannot_be_read`
- `test_linux_still_falls_back_to_the_default_place`
- `test_the_screen_can_download_a_backup`
- `test_the_screen_backs_up_without_a_venv_beside_it_and_says_why_it_fails` — 目的: 導入先の決まった場所に venv が無くても、動いている本体の Python で作れる。作れないときは、台本の言う理由が画面に出る。

### backend/tests/test_board.py

目的: 目的: 分散の掲示板（Noesis が正本）の ControlDeck 側 — 送り箱（board/outbox.py）・書く前の関所（board/guard.py）・MCP の道具 post/read/ask/claim（board/tools.py）— を守る。 評価: ①Noesis が止まっていても書け（送り箱に残る）、届いたら送り、再送・重複で 1 件のまま ②形が通らない手紙 1 件で束全体が止まらない・断られた手紙は死んだ手紙として残る ③区分の分からない・公開でない・秘密らしい値・守る資料の指紋に当たる文は送り箱にも入れない（判定は判定シートを読むだけ） ④MCP は件数＋最大 5 行・他の担い手の書き込みは「信頼しない資料」の印・ 仕事の定義と関門の出来事は書けない ⑤取得の番号（token）を道具が運び、古い番号の誤りは直し方つきで返る。 対象: file:backend/app/board/outbox.py, file:backend/app/board/guard.py, file:backend/app/board/tools.py, route:mcp-board 根拠: docs/PLAN-board-and-skills.md の 3.1（送り箱・認証・取得）・9.3（書かないもの）・11.1（書く時点の検査・指示と資料を分ける）・段 1 の合格条件（停止中も書け、重複の送りで増えない）。 Noesis の側（原子的な取得・世代・回収）は Noesis の tests/test_board.py・test_board_duo.py。外へ通信しない（hub_link.call は偽物）。

- `test_outbox_dedupes_and_keeps_writing_while_noesis_is_down`
- `test_resend_after_a_lost_response_is_one_post`
- `test_outbox_survives_a_restart`
- `test_permanent_rejections_become_dead_letters_and_do_not_block_others`
- `test_retry_status_stays_pending`
- `test_one_malformed_letter_does_not_stop_the_batch`
- `test_not_primary_is_retried_not_dropped`
- `test_unknown_or_non_public_class_is_refused`
- `test_public_class_passes`
- `test_secret_like_text_is_refused_before_the_outbox`
- `test_protected_fingerprint_hit_is_refused`
- `test_post_goes_through_the_outbox_and_reports_pending_when_down`
- `test_task_class_is_inherited_by_later_posts`
- `test_post_cannot_write_tasks_or_gate_events_and_checks_arguments`
- `test_stale_token_rejection_comes_back_with_a_fix`
- `test_ask_builds_question_with_deadline_and_default`
- `test_read_is_capped_and_marks_untrusted_material`
- `test_claim_returns_a_compact_view_with_the_token`
- `test_claim_extend_transition_and_errors`
- `test_tool_definitions_match_the_tool_names`

### backend/tests/test_board_auto.py

目的: 目的: 関門・マージの出来事を送り箱へ自動で書く係（board/events.py）と、取得中の仕事の期限を自動で延ばす係（board/heartbeat.py）を守る。 評価: ①関門の記録（q-*.log）から gate_attempt・merged の投稿ができ、何度読んでも 1 件（uid が決まっている）・14 日より古い記録は書かない・記録が変わらなければ読まない ②post_merge_fix は dev_metrics と同じ決まりで元の PR と直しの PR を結ぶ ③理由に秘密らしい値があれば省く ④権限が理由の死んだ手紙だけ送り直しに戻る（権限を与えたあとに届く） ⑤延長は担い手が最近その仕事の道具を呼んでいる間だけ・間隔は期限の 1/3・合計 4 時間まで・断られたら止める（死んだ担い手の期限を延ばし続けない）。 対象: file:backend/app/board/events.py, file:backend/app/board/heartbeat.py, file:backend/app/board/outbox.py, route:mcp-board 根拠: docs/PLAN-board-and-skills.md 3.1・6.3・7（心拍で延長・止まれば自然に失効）・利用者の決定「日々の承認は 0」。外へ通信しない（hub_link.call と gh は偽物）。

- `test_gate_log_becomes_outcome_posts_once`
- `test_old_runs_are_not_backfilled`
- `test_post_merge_fix_links_follow_dev_metrics_rule`
- `test_gate_bodies_carry_work_key_and_shape_noesis_reads`
- `test_requeue_dead_only_for_role_reason`
- `test_heartbeat_extends_only_while_holder_is_active`
- `test_heartbeat_touch_keeps_it_alive_and_cap_stops_it`
- `test_heartbeat_stops_when_noesis_refuses`
- `test_claim_tool_registers_and_transition_drops`

### backend/tests/test_board_pitfalls.py

目的: 目的: つまずきの台帳（board/pitfalls.py）の ControlDeck 側 — 指紋・出来事の集め方・関所・送り・関門の添え書き（完全一致・直しありだけ）・添え書きの物差し・再発率（dev-metrics の列）を守る。 評価: ①指紋は実行ごとに変わる部分（数・パス・時刻・ID・引用）に依らず、違う原因では変わる ②関門・試験の台帳・訂正・マージ後の直しが出来事＋直しになり、揺れ（flaky）は数えない ③30 分以内の連続は 1 件にまとめる・同じ出来事は再集計しても増えない（uid が決まっている・送り箱が重複を入れない） ④秘密らしい値・守る資料の指紋は送り箱に入れない ⑤道具 board_pitfalls は無い・関門の添え書きは完全一致で直しありの最大 2 行・Noesis に届かなくても失敗で止めない（集計は 1 日 1 回） ⑥再発率（既知の指紋が再び出た割合・直した後の再発）が週ごとに出る。 対象: file:backend/app/board/pitfalls.py, file:backend/app/board/pitfalls_tick.py, file:backend/app/board/tools.py, file:backend/app/maintenance/dev_metrics.py, route:mcp-board 根拠: docs/PLAN-board-and-skills.md の 3.2・6.4・段 2（過去 1 か月分を取り込み、再発率が出る）。外へ通信しない（Noesis は偽物）。

- `test_fingerprint_ignores_volatile_parts_but_not_the_cause`
- `test_gate_failure_then_pass_becomes_occurrence_and_fix`
- `test_records_carry_work_keys_for_board_threads`
- `test_board_post_tool_accepts_and_validates_work_key`
- `test_ledger_failures_skip_flaky_and_link_fixed_commit`
- `test_events_and_post_merge_fixes`
- `test_ingest_goes_through_outbox_once_and_guard`
- `test_ingest_while_noesis_is_down_keeps_in_outbox`
- `test_board_pitfalls_tool_is_gone`
- `test_gate_hint_only_for_exact_fingerprint_with_recorded_fix`
- `test_flaky_only_gate_failures_are_not_recorded`
- `test_ledger_skips_fingerprint_that_is_flaky_elsewhere`
- `test_hint_stats_reads_tsv_and_compares_next_gate`
- `test_weekly_metric_columns_and_known_rate`
- `test_tick_runs_once_per_interval`

### backend/tests/test_board_scope_swarm.py

目的: 目的: 掲示板の段 1 の残り 3 つ — 担当範囲の外の編集の阻止（board/scope_hook.py・scope_guard.py）・Nexarch の swarm を板の取得へ（board/swarm_claim.py）・環境と費用の記録（board/run_record.py）— を守る。 評価: ①担当の宣言（ファイル・ディレクトリ・*）の中は通し、外は warn（既定・通して警告）／block（deny）／off（見ない）。hook は Edit・Write と apply_patch の本文を読み、作業場の外は見ない。.github のような点で始まる範囲を壊さない ②担い手が board_claim した仕事は範囲を登録し、箱の参照フォルダへ配り、手放すと消える。ブランチ task/<uid24>-<token> から範囲を引く ③実行後の git 差分の監査が範囲外のファイルを拾う（シェルの書き込みも） ④Claude の実行の設定へ hooks が入り、モード off では入らない ⑤swarm の取得は既定で何もせず（今のまま）、入のときだけ送り箱→claim_next→この仕事でなければ手放して名指し・板が断れば待つ・板が使えなければ今まで通り・区分が public でないと送らない・done で関門、dropped で canceled ⑥実行の終わりに env・cost を task_uid つきで書く（課金の種類・定額の使用率・RunPod の累計）・秘密らしい値を含めない・範囲外は message で記録・結び付かない実行は何も書かない。 対象: file:backend/app/board/scope_hook.py, file:backend/app/board/scope_guard.py, file:backend/app/board/swarm_claim.py, file:backend/app/board/run_record.py, file:backend/app/board/settings.py, file:backend/app/integrations/opencode/plugins/controldeck-permission/index.mjs, route:mcp-board 根拠: docs/PLAN-board-and-skills.md 6.3（取得は助言でしかないので hooks で止める）・8（swarm を板の上へ。既定は今のまま）・9（env・cost）・利用者の決定「既定は警告、設定で阻止」。外へ通信しない（hub_link.call は偽物・git は一時リポジトリ）。 2026-12-21: 開発環境の Node.js が /usr/bin に無い場合も、検出した実行ファイルで試験する（子プロセスの環境隔離は維持）。

- `test_scope_matching_files_dirs_globs_and_dotted_paths`
- `test_hook_warn_block_off_and_outside_workdir`
- `test_hook_reads_apply_patch_and_survives_garbage`
- `test_claim_registers_scope_and_branch_lookup_and_drop`
- `test_audit_catches_uncommitted_and_committed_outside_files`
- `test_stage_writes_hooks_only_when_not_off`
- `test_claim_tool_registers_scope_and_heartbeat`
- `test_opencode_plugin_blocks_and_warns`
- `test_swarm_flag_default_off_does_nothing`
- `test_swarm_claim_next_links_and_registers`
- `test_swarm_other_task_is_released_and_this_one_claimed_by_name`
- `test_swarm_board_refusal_waits_and_outage_falls_back`
- `test_swarm_does_not_send_non_public_team_or_secret_goal`
- `test_swarm_needs_team_swarm_on`
- `test_settle_closes_done_and_dropped`
- `test_alive_heartbeat_lasts_while_run_is_active`
- `test_billing_kinds`
- `test_cost_body_subscription_quota_delta_runpod_and_metered`
- `test_after_run_writes_env_cost_and_violation_for_swarm_link`
- `test_after_run_by_branch_and_nothing_when_not_linked`
- `test_after_run_refuses_secret_like_values`
- `test_swarm_finish_run_transitions`
- `test_runner_hooks_are_empty_for_readonly_or_no_tools`

### backend/tests/test_book_detail_progress.py

目的: 本まわりの改善 3 つ: 前付けから著者・出版社・年を補う／章ごとに読む／取り込み中の Job の進みを DB へ残す。 目的（利用者 2026-12-04「やって」）: 1. 取り込みで書名と ISBN は取れても著者・出版社・年が空になる。前付け（Copyright のページなど）の文字から規則で取り（book.front_rules）、 足りない項目だけを手元の LLM（patent_meta.local_completer＝require_local_target の 1 本）で補う（reader/book_front.py）。 入っている値は上書きしない・prohibited の文書へは LLM を使わない・クラウドの道を持たない。取り込み済みの本へも Job で当てられる。 2. 目次（meta.book.toc）から章の一覧（ページ・本文の文字位置）を出し、章の範囲で原文・訳・全文の訳（翻訳キューの start・end）へ移れる（knowledge/chapters.py）。 3. 動いている Job の「running」と進み具合（段・ページ）が DB に残る（queued のままにならない）。書き込みは間隔を空ける（jobs/service.py）。 取り込み（knowledge.pdf）は段（文字・配置・表・グラフ・索引）とページ数を set_progress で出す。 評価: 試験の中で作る架空の PDF・EPUB だけ（利用者の本・本番の data は使わない）。LLM は差し替え（手元のモデルを呼ばない）。 対象: feature:knowledge, file:backend/app/knowledge/reader/book_front.py, file:backend/app/knowledge/chapters.py, file:backend/app/jobs/service.py, api:GET /api/v1/knowledge/documents/{ref}/chapters, api:POST /api/v1/knowledge/books/front 根拠: 2026-12-04 利用者「Knowledge の本まわりの改善を 3 つまとめて行う」。

- `test_front_rules_take_what_rules_can`
- `test_front_text_is_only_the_first_few_pages`
- `test_front_fills_only_empty_fields_and_never_overwrites`
- `test_front_asks_the_local_llm_only_for_what_is_still_missing_and_validates_the_answer`
- `test_llm_answer_parsing_rejects_junk`
- `test_prohibited_documents_never_reach_the_llm`
- `test_job_uses_the_one_local_only_completer_and_falls_back_to_rules`
- `test_book_front_api`
- `test_chapters_from_toc_give_page_and_text_ranges`
- `test_chapters_empty_without_a_toc_and_for_epub_from_titles`
- `test_chapter_range_goes_to_the_translation_queue_and_view`
- `test_running_state_and_progress_reach_the_db_while_the_job_runs`
- `test_progress_db_writes_are_throttled`
- `test_ingest_reports_stage_and_pages`
- `test_detail_response_is_small_and_text_comes_by_range`
- `test_figure_table_lists_page_by_offset_and_by_chapter_pages`
- `test_layout_cache_avoids_rereading_and_follows_the_blob`
- `test_fresh_ingest_has_no_stale_stage_and_counts_follow_old_versions`
- `test_refresh_job_uses_no_vlm_unless_a_vlm_stage_is_chosen`
- `test_refresh_api_plan_by_stage_and_refs`
- `test_progress_never_writes_a_db_row_for_a_job_nobody_created` — 目的: jobs.create を通らない Job（試験や呼び出し側が直接作った物）の set_progress が DB に行を作らない。
- `test_parallel_first_open_parses_the_layout_once`
- `test_graph_list_builds_only_the_requested_window`
- `test_detail_reads_the_document_once_and_keeps_stale_marks`
- `test_light_asset_read_refuses_missing_and_trashed_documents`

### backend/tests/test_bootstrap_retired_app.py

目的: 目的: 廃止した修復用アプリの種データと unit を、起動時に確実に取り除くこと。 評価: 廃止された repair アプリの行と unit が消える。 対象: feature:apps, file:backend/app/bootstrap.py

- `test_remove_retired_repair_app_deletes_seed_and_unit`

### backend/tests/test_box_playwright.py

目的: 機能「箱の Python の Playwright」（features/playwright_browsers.py の box_*）と、箱への受け渡し。 目的: - 取得元の目録（版・sha256・大きさ・https の固定ホスト）が決まっていて、取得は偽物に差し替えて確かめること（本物は落とさない）。 - sha256 が違えば取り込まず、既に入っているものを壊さないこと（.staging へそろえてから入れ替え）。展開は逃げ出し・リンクを拒否すること。 - 導入・更新（版の差分を見せられること）・無効化・有効化・削除が data/tools/box-playwright の中だけで済むこと（他の置き場に触れない）。 - 入っていて有効なときだけ、箱へ読み取り専用でつなぎ PYTHONPATH を渡すこと。入っていない・無効なら argv も環境も変わらない。 PLAYWRIGHT_BROWSERS_PATH は渡さない（箱の node の E2E とぶつかるため。sitecustomize が Python のプロセスの中だけで向ける）。 - capture_support の判定が、入れたあとに「使える」になること（playwright が見える・ブラウザがある）。 - 機能は自動更新・まとめて導入の対象にならないこと。 根拠: 2026-12-02 利用者「（Papercraft の capture.py が箱で動かない件）アドオンとして Settings で導入でき、利用できるようにして」。

- `test_catalog_is_pinned_to_https_hosts_with_hashes`
- `test_install_places_packages_browser_and_state`
- `test_hash_mismatch_stops_and_keeps_the_installed_one`
- `test_unsafe_archive_is_rejected`
- `test_update_shows_the_version_diff_then_aligns`
- `test_disable_keeps_files_but_stops_mounting_and_env`
- `test_nothing_is_added_to_a_box_when_not_installed`
- `test_cli_and_opencode_boxes_receive_the_python_path`
- `test_uninstall_removes_only_its_own_folder`
- `test_registry_feature_lifecycle_and_exclusions`
- `test_capture_support_becomes_ready_when_python_playwright_is_visible`

### backend/tests/test_caller_tier_and_locked_models.py

目的: 呼び手の区分（security/caller_tier）と、鍵の会話で外部のモデルを選べない（R3）こと。 目的: - 「ローカルか」の判定が caller_tier 1 か所で、この PC のランタイム・手元と確認できた home_lan のノードは local、cloud:・外部 URL・ 手元と確認できないノードは external になること（利用者の決まり 2026-12-20）。 - 鍵の会話の送信で、外部のモデルを黙って置き換えず 409 と理由で断ること。home_lan のノードのモデルは選べて、選択肢にも出ること。 選択肢の API は鍵の会話に外部を出さず、理由を返すこと。 根拠: 2026-12-20 利用者の決まり R1・R3（~/ControlDeck-評価/配線の統廃合-20261220/設計-守る資料の関所.md）。 対象: file:backend/app/security/caller_tier.py, file:backend/app/security/chat_local.py, api:GET /api/v1/workflows/model-choices

- `test_tier_of_target_local_and_external`
- `test_destination_rules_of_the_llm_exit_live_in_caller_tier` — 目的: LLM の出口（check_destination）が使う宛先の区分を caller_tier へ移しても、通す・断るの境目が前と同じこと。
- `test_closed_team_asks_caller_tier_which_models_are_outside` — 目的: Nexarch の閉じたチームが断るモデルの判定が caller_tier.outside_model の 1 か所で、種類ごとに断りの文があること。
- `test_old_local_checks_are_windows_onto_caller_tier`
- `test_locked_conversation_refuses_external_model_instead_of_replacing`
- `test_home_lan_node_is_a_registered_and_serving_local_for_chat`
- `test_send_to_locked_conversation_with_external_model_is_409_with_reason`
- `test_model_choices_for_locked_conversation_hide_external_and_give_reason`

### backend/tests/test_catalog_audit_20261212.py

目的: Models の目録の点検（2026-12-12）で足した直しの試験。 Maya の probe が 1 回の目録で 1 回だけ・キャッシュされること、取れない Maya の行が押す前に分かること、 Strata の手の表の判定が必要メモリで 1 か所に決まること、出典と確認日が行に出ること。

- `test_maya_row_shape_comes_from_probe` — 目的: Maya の行が probe の値（repo・大きさ・必要メモリ・登録済み・出典）をそのまま持つこと。
- `test_maya_fit_boundary_is_capacity_minus_headroom` — 目的: 「載る」の境界が RAM＋VRAM−8GB（以下が載る・超えると遅い）であること。
- `test_maya_rows_that_cannot_be_fetched_say_why_before_pressing` — 目的: 複数 repo・error・blockers・未公開の行が supported=False と日本語の理由で出ること。
- `test_maya_probe_is_cached_and_dropped_after_registry_change` — 目的: 2 回目の目録では probe を呼ばず、登録の変更（_save_registry）のあとは呼ぶこと。
- `test_maya_save_registry_clears_cache` — 目的: 登録・削除（_save_registry）が実際にキャッシュを捨てること。根拠: 登録済みの表示が古いままになる。
- `test_maya_probe_failure_is_not_retried_for_a_while` — 目的: probe が失敗したら 10 分は再試行せず、目録は空の Maya で出ること。根拠: 画面のたびに 180 秒待たせない。
- `test_api_payload_probes_maya_once` — 目的: GET /models/catalog 1 回で Maya の probe が 1 回だけ走ること（entries と models で 2 回走らせない）。
- `test_strata_hand_table_fit_uses_required_memory` — 目的: 手の表の Strata の判定がダウンロード量でなく必要メモリ（strata_catalog.fit）であること。
- `test_strata_hand_table_fit_boundaries` — 目的: 必要メモリの 1.1 倍以上で載る・以上で tight・未満で no（strata_catalog.fit）が手の表の行にも出ること。
- `test_strata_third_party_rows_follow_the_quantization_rule` — 目的: 手で足した第三者の Strata の行（HF）が GSQ-RCO・UD-*・Q8_0 の決まりに合うこと。
- `test_every_api_row_has_source_url_or_none_and_checked_format` — 目的: 全行に source_url（HF の repo から作れる行だけ）と checked（YYYY-MM-DD か null）が出ること。
- `test_new_rows_carry_source_and_checked_date` — 目的: 12-12 に足した行（Radiance Qwen4 の 4 段・llama.cpp の 3 行・Strata の GSQ-RCO）に出典 URL と確認日が付くこと。
- `test_new_strata_gsq_rco_rows_follow_the_quantization_rule` — 目的: 足した Strata の量子化が決まり（GSQ-RCO・UD-*・Q8_0）の名前で、Strata 本体が検証できる id であること。
- `test_llama_uncensored_row_only_when_atomicchat_is_whitelisted` — 目的: AtomicChat の無検閲 AD-IQ4_XS は、白名単に AtomicChat があるときだけ出ること（外れたら消える）。
- `test_sly_radiance_block_has_a_discontinued_notice` — 目的: Sly-Radiance の欄に「上流の開発は終了」の注記が API で出て、他のランタイムには出ないこと。
- `test_maya_recommended_row_comes_first_and_card_is_recommended` — 目的: probe が recommended を付けた行（qwen4moe の FITQ）が Maya の目録でおすすめになり、複数 repo の行は押せないこと。
- `test_sly_parallel_slider_stops_at_the_conversation_limit` — 目的: Sly-Radiance の「同時に処理する数」のつまみの上限を、会話用の保存の上限（sly_radiance.MAX_SEQS＝8）にそろえる。

### backend/tests/test_change_policy.py

目的: 変更の危険度の区分（docs/POLICY-autonomous-development.md）。

- `test_controldeck_tiers`
- `test_overall_tier_is_the_highest_and_reasons_are_reported`
- `test_codedev_default_is_automatic_except_secrets`
- `test_patentbuddy_privacy_boundary_is_guarded`
- `test_glob_semantics`
- `test_bad_policy_is_rejected`

### backend/tests/test_chat_answered_by.py

目的: 会話の返事を、どの機械のどのモデルが作ったか。待っている間は、どの機械の何を待っているか。 目的: (1) 「自動」の依頼が別の機械へ回ったとき、返事にその機械とモデルが残る。この機械・クラウドと取り違えない (2) 分からない事は書かない（クラウド・外の URL・ミラーの上流）。ファイルの場所は出さない (3) 別の機械の順番待ちを「モデルを起動中」と言わない 評価: 模擬の推論 PC（本物の HTTP）へ回した応答の見出しと、決まった応答を返す通信で、残る記録と待ちの文を見る。 対象: file:backend/app/models_mgmt/runtime_provider.py, file:backend/app/models_mgmt/model_wait.py, file:backend/app/workflows/chat_persist.py, file:backend/app/main.py, api:POST /api/v1/llm/v1/chat/completions 根拠: 2026-12-28 の評価。推論 PC が答えていても見出しは Mac のモデル名のままで、推論 PC の順番待ちが「モデルを起動中」と出た。docs/distributed-work.md。

- `test_the_gateway_names_the_machine_that_answered`
- `test_a_reply_keeps_only_what_the_answer_says`
- `test_another_runtime_on_this_machine_is_here` — 評価: この機械の中の別の実行環境（loopback に登録した物）が答えても、「別の機械」とは出さない。
- `test_a_mirror_does_not_guess` — 評価: ミラーの上流は、この機械にも名前の分かる機械にも数えない。
- `test_waiting_for_the_other_machine_is_not_called_starting`

### backend/tests/test_chat_asr.py

目的: 目的: チャットの音声入力（ASR）が、エンジンの選択・言語の振り分け・無音の拒否・反復の整理を正しく行うこと。 評価: 選んだエンジンを先に試し、未導入なら入っているものに回す。既定は Haas で、失敗しても whisper で止めない。英語選択は日本語エンジンへ回さない。日英は区切りごとの言語で振り分ける。VAD で声が無い区切りは文字にせず控えにも回さない。反復は畳む。非音声は拒否。導入 Job は動作中は再利用される。 対象: feature:speech, feature:workflows, file:backend/app/workflows/asr.py

- `test_asr_status_reports_reusable_runtime`
- `test_asr_install_job_is_reused_while_running`
- `test_asr_transcribe_converts_and_cleans_temp`
- `test_asr_transcribe_rejects_non_audio`
- `test_haas_is_used_when_installed_and_whisper_is_the_fallback` — 既定は Haas-ja。失敗しても whisper があれば音声入力を止めない（2026-11-18 利用者の依頼で採用）。
- `test_repeated_phrases_are_collapsed_and_short_segments_keep_enough_context` — 短い区切りで whisper が同じ言葉を繰り返した（2026-11-18 本番の画面・手元の音声で再現）。
- `test_selected_asr_engine_is_tried_first_and_missing_choice_falls_back` — Models の TTS / ASR で選んだ ASR を先に使う。選んだものが未導入なら入っている方で動かす
- `test_english_choice_never_falls_back_to_a_japanese_engine` — 英語（Parakeet）を選んだら、日本語専用の Haas へは回さない（英語を片仮名の意味の無い文にして送らない）。
- `test_filter_rejects_segments_without_speech_and_does_not_fall_back` — 入力フィルター（Silero VAD）で声が無いとされた区切りは文字にせず、控えのエンジンにも回さない。
- `test_auto_ja_en_routes_each_segment_by_detected_language` — 日英自動: 区切りごとに言語を判定し、日本語は Haas、英語は Parakeet に渡す。応答の言語・モデルも判定に従う。

### backend/tests/test_chat_hand_node_models.py

目的: この機械にモデルが無くても、手元のノード（別の機械・別口の推論サーバー）のモデルで会話できること。 目的: (1) 会話のモデルの一覧に、手元のノードだけが持つモデルと「自動」が並ぶこと（名前は配布元と -GGUF を除いた短い形） (2) 「自動」は、この機械に使えるモデルが無いときだけ手元のノードのモデルになること（あるときは今までどおり） (3) 手元でないノード・外れているノードのモデルは、一覧にも「自動」にも出さないこと（外へ黙って送らない） (4) ゲートウェイへ「自動」で送った要求が、そのノードまで届くこと 根拠: 2026-12-20 Mac mini への移行。LLM（Splash）を home_lan のノードとして登録した Mac で、AI アシスタントの一覧が空になり、 「自動」で送ると 404「転送先のモデルが登録されていません」になっていた。 対象: feature:ai-gateway, api:GET /api/v1/workflows/model-choices, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/nodes.py, file:backend/app/models_mgmt/providers.py 評価: 模擬の OpenAI 互換ノード（test_inference_nodes と同じ Mock）を実際の httpx で中継する。この機械の登録は空に差し替える。

- `test_hand_node_model_is_listed_and_becomes_auto`
- `test_auto_is_unchanged_when_this_machine_has_a_model`
- `test_untrusted_or_down_node_is_never_chosen`
- `test_gateway_auto_request_reaches_the_node`
- `test_names_are_short`

### backend/tests/test_chat_local.py

目的: 目的: 管理済みモデルと実際の待受サービスが一致した場合だけ保護資料を使う。 根拠: ループバックや登録先の名目だけでは、別サービスへの外送を防げない。

- `test_wire_id_is_checked_against_the_actual_managed_instance`
- `test_no_wildcard_port_or_other_unit_may_use_the_registered_listener`
- `test_podman_listener_must_be_in_the_exact_running_container`
- `test_a_mac_runtime_is_proved_by_its_launchd_job` — 目的: Mac の手元の LLM（MLX・llama.cpp）でも、登録した常駐そのものが 127.0.0.1 で待っている時だけ、鍵の会話に使うこと。
- `test_unverified_manual_model_falls_back_to_managed_auto`
- `test_auto_skips_ineligible_preferred_runtime`

### backend/tests/test_chat_memory.py

目的: AI アシスタントの会話をまたぐ記憶（app/memory）。情報の流出を防ぐ守りを厚く確かめる。 目的: - 置き場: 本文が DB ファイル（WAL 含む）に平文で無い・秘密の会話と特許の流れから作った記憶は必ず protected・守りを外せない。 - 入れ分け（policy）: protected は秘密の会話の中にだけ入る・秘密でない会話には本文も件数も出ない・外部の LLM には既定で入らず、 設定で入れても normal だけ・OpenCode は既定で入らず、設定で入れても normal だけ。 - 検索への漏れ: 記憶は答えを作る段にだけ入り、Web 検索の語を作る段（_server_search に渡す文）・道具の引数に渡らない。 モデルが記憶の言葉を道具の引数へ写したときは、道具を実行する前に止める。 - 作る側: 取り出しは必ずローカルの LLM（会話がクラウドでも）。ローカルが無ければ作らない。切／明示／確認／自動・会話ごとの切り替え。 - 消す・見せる: 削除・会話と一緒に消す・一覧／使った記憶の API は秘密でない会話に protected を返さない。監査に本文が無い。 根拠: 2026-11-23 利用者「保護された会話や特許のアイデア関連の記憶はインターネット検索を保護されていない会話には露呈できない」。 実際の LLM・外部へは通信しない（すべてモック）。

- `test_text_is_encrypted_in_the_database_file`
- `test_confidential_and_patent_origin_are_forced_protected_and_cannot_be_unprotected`
- `test_unknown_sensitivity_falls_back_to_protected`
- `test_midway_secret_pulls_existing_memories_of_that_conversation_to_protected`
- `test_patent_flag_is_one_way`
- `test_policy_matrix`
- `test_rank_never_returns_a_kind_that_is_not_allowed`
- `test_rank_keeps_top_five_and_prefers_pinned_and_matches`
- `test_leak_guard_flags_copied_words_but_not_the_users_own`
- `test_protected_memory_enters_only_secret_conversation_and_is_not_even_counted_elsewhere`
- `test_memory_is_not_given_when_disabled_or_conversation_opted_out`
- `test_external_llm_conversation_gets_memory_only_when_enabled_and_only_normal`
- `test_search_query_stage_never_receives_memory_but_the_answer_stage_does` — Web 検索の語を作る段（_server_search。research_intent を呼ぶ）へ渡る文に、記憶は入らない。答えの段には入る。
- `test_tool_arguments_that_copy_memory_are_blocked_before_any_search` — モデルが記憶の言葉を検索語へ写しても、通信の前に止める（記憶が検索エンジンへ漏れない）。
- `test_opencode_turn_gets_memory_only_by_setting_and_only_normal`
- `test_extraction_always_goes_to_the_local_model_even_for_a_cloud_conversation`
- `test_no_local_model_means_no_memory_and_no_outbound_call`
- `test_creation_modes_off_explicit_confirm_auto`
- `test_conversation_opt_out_of_saving`
- `test_secret_and_patent_conversations_create_protected_memory`
- `test_secret_looking_text_and_bad_output_are_not_remembered`
- `test_patent_collection_detection`
- `test_api_settings_items_and_protection_rules`
- `test_used_endpoint_never_returns_protected_to_a_normal_conversation`
- `test_conversation_flags_api_and_delete_with_memories`
- `test_midway_secret_api_protects_memories_made_before`
- `test_audit_records_create_and_delete_without_the_text`
- `test_new_database_file_is_separate_from_the_main_database`

### backend/tests/test_chat_no_autosave_to_knowledge.py

目的: 会話の答え・検索の資料・Deep のレポートを、知識の会話コレクション（chat-<会話ID>）へ自動で入れないこと。 目的: - 普通の会話・web/academic の答え・Deep のレポートで、会話コレクションへの登録（register_chat_document）が 1 回も呼ばれない。 利用者が会話に添付したファイルの登録は今までどおり増える（会話の中で読むのに要る）。 - 知識の検索（store.search_all・documents.search_documents・串刺し検索 GET /search）に他の会話の資料が出ない。 今の会話の添付だけは、その会話の collection を bound に渡したときに引ける（会話の中でだけ）。include_conversations を付けても横断検索には出ない。 - 既に溜まった自動登録の文書の掃除（knowledge/chat_autosave_cleanup）の dry-run は、自動の書式（deep: / 〜検索: / 〜回答: / 参照文献:）の物だけを数え、 添付（ファイル名）は数えない。何も書かない。--apply で自動の物だけがごみ箱へ移る。 根拠: 2026-12-05 利用者「チャットの結果とか入ってて検索対象とすると精度が落ちる気がする。会話などは不要としたはず」。 実際の LLM・埋め込み・外部へは通信しない（すべてモック）。

- `test_plain_chat_registers_nothing`
- `test_web_answer_and_search_excerpt_register_nothing`
- `test_deep_report_registers_nothing_in_conversation_collection`
- `test_attachment_still_registers_into_the_conversation`
- `test_searches_exclude_conversation_collections_except_the_bound_one`
- `test_cleanup_dry_run_counts_only_auto_documents_and_apply_trashes_them`
- `test_conversation_collections_are_kind_conversation_even_when_made_by_rag_and_old_ones_are_fixed` — 実機では rag の _ensure が種類を渡さず、chat-* が general で作られていた（他の会話の資料が一般の検索へ混ざる原因）。

### backend/tests/test_chat_persist.py

目的: 永続チャットのテスト（DB保存・ジョブ継続・切断耐性）。 LLM は実在しない可能性があるため、chat_persist の生成ロジックは monkeypatch で置換し、 「サーバー側ジョブが assistant メッセージへ保存し、WS 接続と無関係に完結する」ことを検証する。

- `test_conversation_crud`
- `test_send_creates_messages_and_job_persists` — 送信で user+assistant が作られ、ジョブがサーバー側で assistant へ書き込み完了する。
- `test_send_rejects_foreign_conversation`
- `test_checkpoint_saves_partial_on_cancel` — 生成中にキャンセルされても、それまでの部分出力が DB に残る（切断で回答が消えない）。
- `test_run_chat_job_emits_generation_stats` — 生成中に stats イベント（フェーズ/tok/s/コンテキスト）が流れ、最終値は実測usageで確定する。
- `test_upload_attachment_image_and_document` — 📎添付: 画像は保存されID返却、文書は会話コレクションへRAG登録される。
- `test_rag_ingest_job_endpoint` — RAG取り込みはサーバー側ジョブとして開始される（未存在コレクションは404）。
- `test_sent_image_is_kept_on_the_message_served_and_removed_with_the_conversation` — 送った画像は発言の meta に残り、本人だけが取得でき、会話を消すと一緒に消える。
- `test_unsupported_image_type_is_rejected_clearly` — HEIC など対応していない画像は、文書として読もうとせず理由を返す。
- `test_document_upload_says_when_the_embedding_model_is_unreachable` — 文書は読めたのに埋め込みモデルへ届かないときは、「読めない」ではなく接続できないと伝える。
- `test_fork_copies_up_to_the_message_and_keeps_the_original`
- `test_delete_message_removes_its_reply_and_refuses_while_generating`
- `test_fork_remaps_compaction_carries_edit_images_and_copies_documents`
- `test_stale_generating_message_can_be_deleted` — 再起動でジョブが消え「generating」のまま残った発言も消せる・分岐できる。
- `test_archive_hides_from_list_and_restores` — 会話のアーカイブ（2026-11-17 の依頼: 履歴を左右のスワイプでアーカイブか削除）。消さずに一覧から外し、戻せる。
- `test_japanese_questions_get_a_final_language_instruction` — 日本語の質問には、生成の直前に「日本語で」を足す（2026-11-17: DS-XS が検索資料に引かれて中国語で答えた）。
- `test_voice_conversation_gets_spoken_rules_and_the_chosen_style` — 会話モードの発言には、話し言葉の決まり（絵文字・箇条書きなし、短く、相手の言語で）と選んだ回答傾向を最後に足す。
- `test_voice_conversation_speaks_as_the_chosen_voice_gender` — 会話モードの話し方を、Models の TTS で選んだ声の性別に合わせる（F1〜F5 は女性、M1〜M5 は男性）。
- `test_fork_to_a_vault_locks_only_the_new_conversation` — 「金庫の会話」: 分岐先だけをロック（秘密の印）にして、元の会話はロックしない。守るデータを全範囲で調べても、
- `test_assistant_output_image_lifecycle` — 出力は正しい完了済み返答からだけ読め、分岐で保持され、発言削除で消える。
- `test_diagram_readiness_comes_from_owned_reply_not_job`
- `test_reconnected_stream_restores_records_sent_only_once` — 目的: 切れている間に 1 度だけ流れた引用元（OpenCode は道具・許可・予定も）が、つなぎ直した画面へ届く。
- `test_real_chat_search_numbers_only_completed_authorized_knowledge` — Send, search real synthetic book index twice, then check owner WS and persisted reply.
- `test_context_usage_survives_live_websocket_events`
- `test_deep_progress_available_in_message_snapshot_without_socket`

### backend/tests/test_chat_queue.py

目的: AI アシスタント: 生成中に送った要望（送信待ち）をサーバーが持ち、回答が終わったら送る。 目的: 2026-11-18 利用者「実行中に要望を送信したい。送信した要望はサーバー側で保存しておき、適切なタイミングで LLM に送信してほしい。複数の要望の送信や削除、編集、取り消しなどを可能に」。 - 生成中に貯めた要望は、回答が正常に終わったら自動で送る。同じ送り方の続きは 1 つの発言にまとめる - 止めた・失敗した回答の後は送らずに保留し、「今すぐ送る」で送る - 編集・削除（元に戻す）・すべて取り消す。送った後は編集できない

- `test_requests_sent_during_a_run_are_sent_together_when_it_finishes`
- `test_a_different_way_of_sending_waits_for_the_next_turn`
- `test_after_a_stopped_run_the_queue_is_held_until_sent_now`
- `test_edit_delete_restore_and_clear`
- `test_a_request_queued_when_nothing_runs_is_sent_at_once`
- `test_the_asr_reads_only_the_spoken_length` — whisper は 30 秒に詰め物して読む。短い区切りは読む範囲を絞って速くする（6 秒で 14〜17 秒 → 約 3 秒。実測）。
- `test_selftest_warns_when_a_finished_conversation_still_has_waiting_requests` — 送り損ね（回答は正常に終わったのに、送信待ちが 2 分以上残る）に自己診断で気付けるように。
- `test_review_fixes_hold_restore_and_a_failing_group_does_not_block_the_rest` — レビュー指摘（2026-11-18）:
- `test_a_failure_after_writing_the_message_does_not_leave_it_generating` — 発言を書いた後でジョブを作れなかったら「生成中」のまま残さない（残ると送信待ちも OpenCode も止まる）。
- `test_groups_respect_the_attachment_budget` — まとめると添付が 8 個を超えるなら、そこで分ける（黙って落としていた）。

### backend/tests/test_chat_references.py

目的: 会話内文献ID、解決API、選択的コンテキスト注入のテスト。

- `test_reference_registry_uses_short_base36_ids_and_deduplicates`
- `test_send_expands_only_explicitly_requested_references`
- `test_reference_parser_accepts_compact_user_notation`

### backend/tests/test_chat_resume.py

目的: AI アシスタント: 再起動（更新）で中断した回を、起動後に自動で再開する（2026-12-19 利用者の依頼）。 目的: 更新の後、動いていた AI アシスタントの回が止まったまま残っていた。設定（既定は入）が入なら起動後に再開し、 切なら interrupted のまま。副作用のある操作の途中は確認待ち、同じ回は自動で 2 回まで、済んだ道具は二重に実行しない （OpenCode は続きから・チャットは読むだけの道具なので発言をもう一度実行）。 根拠: 実機の観察（更新の再起動で chat.completion の Job が消え、返答が interrupted / generating のまま残る）。

- `test_setting_defaults_on_and_is_saved`
- `test_record_kept_only_for_interrupted_run`
- `test_enabled_reruns_same_request_without_duplicating_user_message`
- `test_disabled_leaves_interrupted`
- `test_generating_left_by_a_hard_kill_is_resumed`
- `test_side_effect_in_progress_waits_for_confirmation`
- `test_chat_turn_that_already_handed_off_waits`
- `test_attempt_limit_gives_up_and_user_can_resume`
- `test_later_conversation_is_not_resumed`
- `test_sweep_closes_orphan_only_after_two_sightings_and_ends_running_tools`
- `test_startup_sweep_closes_at_once_and_hands_record_to_resume`
- `test_live_job_is_not_an_orphan`
- `test_job_less_young_message_gets_grace`
- `test_send_to_code_conversation_with_dead_job_is_not_refused` — OpenCode の会話に generating があっても Job が死んでいれば断らず締める。生きていれば今までどおり断る。
- `test_checkpoint_does_not_resurrect_settled_message_and_job_end_settles_leftover`

### backend/tests/test_chat_space.py

目的: 会話の添付の置き場（chat-<会話ID>）を、会話の持ち主だけに限ること（knowledge/chat_space.py）。 目的: 他の人の会話の添付を、置き場の名前や文書の参照（general:12）を直に書いて読む・変える・消す事ができない。 根拠: 2026-12-23 の安全の点検で再現した（一覧では題名を伏せているのに、GET /knowledge/documents/{ref} で本文が読めた。 参照は連番なので順に試せる）。ナレッジのほかの置き場は全員で共有する作りで、変えない。 対象: api:/api/v1/knowledge, api:/api/v1/search, api:/api/v1/patents, api:/api/v1/chat, file:backend/app/knowledge/chat_space.py 評価: 隔離した data に、自分・他の人・持ち主なし・消えた会話の置き場を作り、入口の全数へ名前と参照を入れて応答を見る。LLM・埋め込みは呼ばない。

- `test_the_leak_is_real_without_the_guard_and_closed_with_it`
- `test_every_route_taking_a_collection_or_a_document_refuses_others_conversations` — 全数: 入口を足しても、名前か参照をパスに取るなら 404 になる（router に付けた関所を通るため）。
- `test_a_reference_in_the_body_is_checked_too`
- `test_own_ownerless_and_gone_conversations_stay_readable`
- `test_trash_hides_others_attachments_and_admin_can_still_clean_up`
- `test_another_spelling_of_a_reference_does_not_slip_past` — 目的: 読める綴りと確かめる綴りを同じにする。根拠: 2026-12-23 の評価で、19 桁のゼロ埋め・全角の数字の番号が関所を抜け、本文が読めた。
- `test_every_reader_of_a_reference_uses_the_one_parser` — 目的: 「分野:番号」を自前で読む所を増やさない（全数）。読み方が 2 つあると、確かめる綴りと読む綴りがずれる。
- `test_the_body_is_checked_whatever_its_content_type_says` — 目的: 本文の種類の書き方で関所を抜けられない。評価: どの書き方でも、他の人の文書はごみ箱へ移らない。
- `test_nested_values_form_fields_and_indirect_references_are_checked` — 目的: 入れ子の中・フォームの欄・抽出とリンクの番号からも、他の人の会話へ届かない。
- `test_a_request_with_too_many_values_is_refused_before_they_are_looked_up` — 目的: 値を大量に並べた要求で、関所の調べ物だけに時間を使わせない。根拠: 2026-12-23 の再評価（数に上限が無く、参照の数だけ DB を開いた）。

### backend/tests/test_chat_tools.py

目的: AI アシスタントの会話で、モデル自身が道具を呼ぶ仕組み（tool calling）。 根拠: 2026-11-20 利用者「ローカル LLM の会話でモデル自身が道具を呼ぶ仕組みを入れてほしい」「毎回チェックする必要はない。 Claude と同じ方法で」。資料が大きい会話では、検索の道具を渡し、探すかどうか・何で探すかをモデルが決める。 実機（Qwen3-4B-Instruct、llama.cpp）で、挨拶・お礼・計算では呼ばず、「さっき調べた番組表で夜 9 時は？」では 「神奈川 今日の地上波 番組表 夜9時」と具体的な語で検索してから答えた。

- `test_stream_joins_tool_call_fragments_and_sends_tools` — 道具の呼び出しは index ごとの断片で流れてくる。つないで 1 つの tool_call の chunk で返す。tools は渡したときだけ送る。
- `test_endpoint_rejecting_tools_raises_tools_unsupported` — tools 付きの要求を 400 で断る runtime は ToolsUnsupported（呼び出し側が道具なしで続ける）。道具なしの 400 は従来の失敗。
- `test_search_tool_runs_the_models_query_without_score_gate` — 道具はモデルが書いた検索語で探し、点数の門で切らずに上位を返す。空の検索語・不明な道具・検索の失敗も文で返す（会話は止めない）。
- `test_models_without_tools_fall_back_to_the_keyword_rule` — 道具を受け付けないモデルでは、道具の案内を外し、従来どおり発言が資料を指すときだけ探して抜粋を入れる。
- `test_chat_job_lets_the_model_search_materials_then_answers` — 大きい資料の会話: 道具を渡し、モデルが呼んだら探して結果を渡し、続きを生成する。前もっては探さない。
- `test_chat_job_falls_back_when_the_model_cannot_use_tools` — tools を受け付けないモデル: 覚えて、言い方の判定で探して道具なしで生成し直す。次の発言からは最初から道具を渡さない。
- `test_unverified_runtimes_keep_the_keyword_rule` — 道具を確かめていない runtime（外部など）には道具を渡さず、従来どおり言い方の判定で探す。
- `test_auto_mode_lets_the_model_search_the_web_and_cites_sources` — 機能の選択が「自動」なら Web 検索も道具で渡す。呼ばれたら検索して出典を登録し、[R番号] 付きの結果を渡す。
- `test_route_skips_the_llm_decision_for_tool_capable_models` — 道具を使えるモデルでは、曖昧な依頼を LLM で判定しない（送信ごとに 1〜1.5 秒かかっていた）。対話として送り、
- `test_final_round_turns_tool_exchanges_into_plain_notes` — 上限まで呼んだ後の最後の回: 道具のやり取りを普通の資料にまとめる。残したままだと Radiance が 3 回中 2 回、
- `test_auto_mode_lets_the_model_hand_work_to_opencode` — 「自動」では、作業の依頼かどうかを会話の LLM が判断し、OpenCode に任せる道具を呼んだら同じ回答の枠のまま
- `test_hand_off_without_a_project_asks_the_user_to_choose_one` — 作業フォルダが決まっていなければ移らない（新しいプロジェクトを勝手に作らない）。選んで送り直すよう伝えさせる。
- `test_opencode_tool_is_not_offered_without_opencode_or_for_images_and_voice` — 添付や声は自動委譲しない。画像対応モデルへ添付する場合は本人がOpenCodeを明示して送る。

### backend/tests/test_chat_update_gate.py

目的: Synthetic chat admission and detached updater coverage; no real service actions.

- `test_two_readers_exclude_a_different_process_until_both_finish`
- `test_busy_update_never_changes_checkout_or_restarts`
- `test_update_rejects_send_before_writing_and_preserves_queued_draft`
- `test_shutdown_and_explicit_stop_have_different_messages`
- `test_workers_forward_the_service_config`
- `test_accepted_chat_keeps_updater_out_until_job_finishes`
- `test_update_rechecks_checkout_after_wait_and_before_switch`

### backend/tests/test_chatflow.py

目的: 目的: チャットのワークフロー（trigger → 表示信号）の基本の流れが動くこと。 評価: チャット入力が trigger から表示ノードへ流れ、チャットのフローが端から端まで通る。 対象: feature:workflows, file:backend/app/workflows/engine.py

- `test_trigger_injects_chat_input`
- `test_signal_display_node`
- `test_chatflow_end_to_end` — trigger(chat) -> signal.display で入力メッセージが表示信号に流れる。

### backend/tests/test_cli_box.py

目的: CLI の箱（Nexarch・AI アシスタントから開く Claude・Codex を、ネットワークの無い podman で動かす。2026-11-30）。 目的と根拠: 利用者の決定（2026-11-29）。①外への通信は許可した宛先だけ ②守る資料（data 全体・patents・standards・Noesis の金庫）は クラウドの CLI の箱に見せない ③秘密（~/.ssh・gh の token・ゲートウェイの鍵）は置かない ④API キーは使わない（定額のログインだけ）。 - egress_proxy: CONNECT の宛先ホストで許可リスト（CLI の種類ごと）。許可外・IP 直指定・443 以外・平文 HTTP・ 公開でない名前の解決結果は断って記録する（実機で example.com が届かないことは real_cli_box の試験）。 - cli_box.guard: 守る場所を含む・守る場所の中のマウントは起動しない。 - ログインの写し: 定額のログインのファイルだけ。API キーの類は写さない。箱で更新されたトークンは元へ書き戻す（壊れた写しでは戻さない）。 - 箱の argv: --network none・data と ~/.ssh が無い・環境に鍵が無い（実機の podman は real_cli_box）。 - sandbox_gateway: リーダーの口（mcp_api・any_tool）を中継できる。

- `test_egress_decision`
- `test_only_public_addresses_are_dialled`
- `test_proxy_denies_and_records_everything_outside_the_list`
- `test_proxy_passes_an_allowed_host_through_without_looking_inside`
- `test_each_cli_profile_lists_only_login_and_api_hosts`
- `test_guard_refuses_protected_places`
- `test_stage_login_copies_only_subscription_login_files`
- `test_refreshed_login_is_written_back_but_a_broken_copy_is_not`
- `test_relay_can_carry_the_leader_mcp_api_and_any_tool`
- `test_real_box_has_no_network_no_data_no_secrets` — 実機: 箱に直接の外向きが無く、許可した宛先だけに届き、data・~/.ssh・環境の鍵が見えない。
- `test_assistant_box_config_holds_no_gateway_key_and_launches_in_a_pod` — 目的: AI アシスタントの OpenCode の箱が `--network host` でなく pod で動き、設定に鍵・本物の token を置かないこと。
- `test_assistant_keeps_host_network_only_for_what_the_relay_cannot_carry` — チームリーダー（別の MCP の口）・ゲートウェイ以外の直結のエンドポイントは中継に載らないので、箱の link を作らない（従来どおり）。
- `test_assistant_pod_network_is_direct_by_default_and_only_the_gate_when_asked` — 目的: pod の外向きの指定。既定（切）は今のまま（中継の `-T` だけ・外へは直接）、関所の設定のときだけ外向きの送り元を
- `test_pod_egress_gate_setting_is_off_by_default_and_puts_the_proxy_into_the_box_env` — 目的: 設定 pod_egress_gate は既定で切。入にしたとき、箱の環境に関所（HTTPS_PROXY）が入り、ControlDeck の中継は直に使う。

### backend/tests/test_cli_features.py

目的: 設定 → オプション機能の「AI の CLI（Nexarch）」（Claude Code・Codex・Gemini）の試験。 目的: 利用者の npm のグローバル（端末でも使う実体）へ導入・更新・削除する。管理領域に別の写しを作らない。 根拠: 2026-11-27 利用者「各 CLI の導入と削除と更新ができるように Settings の機能に追加して」。npm は呼ばず （取得しない）、呼び方だけを確かめる。既存の npm の機能の試験は管理領域への導入で、同じ観点は無い。

- `test_cli_features_use_npm_global`

### backend/tests/test_cli_vlm_via_gateway.py

目的: 目的: CLI など、サーバーの外（このプロセスの broker に GPU の機器が無い）から手元の LLM・VLM を呼ぶと、GPU の割り当てで必ず断られていた 不具合の再発を防ぐ。(1) 機器が空なら同じ要求をサーバーの AI ゲートウェイ（loopback）へ HTTP で回す（画像・文章とも） (2) 行き先の保証は落ちない: 送る前に require_local_target を通り、local_only の要求は機密の印つきで loopback のゲートウェイへだけ出る (3) サーバーが無ければ「機器が登録されていません」と断る（「他の処理が GPU を使っています」と言わない） (4) サーバーの中（機器あり）は今までどおり自分の借り受けを通る。 根拠: 2026-12-14 の調査。ocw push --ocr の OCR が INSUFFICIENT_CAPACITY で断られた（機器 0 個で _physically_possible が常に偽）。 対象: feature:llm-gateway, route:llm-addon-ai, file:backend/app/addon_runtime/ai.py, file:backend/app/models_mgmt/gateway.py

- `test_empty_broker_routes_through_server_gateway`
- `test_local_only_request_carries_confidential_mark_to_gateway`
- `test_non_local_target_is_not_sent`
- `test_server_missing_message`
- `test_inside_server_keeps_own_admission`
- `test_admission_message_when_no_devices`

### backend/tests/test_cloud_models.py

目的: 外部のフロンティアモデル（docs/PLAN-frontier-models.md F1）。外部へは送らない（転送先はモック）。 2026-12-21: Claude の一覧が HTTP 400 になったため、一覧取得の認証と版指定を提供元ごとに確認する。

- `test_nothing_is_sent_by_default`
- `test_allowed_caller_resolves_with_the_decrypted_key`
- `test_the_key_is_never_stored_or_shown_in_plain_text`
- `test_removing_the_key_disables_the_provider`
- `test_invalid_settings_are_rejected`
- `test_custom_endpoint_must_be_https`
- `test_monthly_budget_stops_further_calls`
- `test_unknown_caller_is_treated_as_external_api`
- `test_gateway_forwards_allowed_cloud_requests`
- `test_gateway_refuses_when_the_caller_is_not_allowed`
- `test_gateway_lists_enabled_cloud_models`
- `test_settings_api_requires_settings_manage`
- `test_opencode_lists_cloud_models_only_when_allowed`
- `test_data_policy_is_enforced_on_every_openrouter_request`
- `test_remote_models_carry_price_and_privacy`
- `test_account_reports_the_remaining_balance`
- `test_parameter_count_is_read_from_the_name`
- `test_remote_models_carry_size_capabilities_and_vendor`
- `test_anthropic_list_uses_native_headers_and_display_name`
- `test_other_providers_do_not_get_openrouter_only_fields`
- `test_models_for_a_caller_follow_the_egress_switch`
- `test_assistant_model_list_includes_cloud_models_only_when_allowed`
- `test_assistant_gets_a_gateway_entry_for_cloud_models_under_an_unmanaged_runtime`
- `test_internal_generation_keeps_cloud_models_on_the_gateway`
- `test_assistant_requests_name_their_caller_to_the_gateway` — チャット・構造化生成・Deep Research はどれも runtime provider を通る。ヘッダはそこで 1 回付ける。
- `test_gateway_refusal_reaches_the_assistant_as_a_readable_message`
- `test_local_only_requests_never_use_a_cloud_model`
- `test_assistant_chat_reaches_the_provider_through_the_gateway` — ゲートウェイは、AI アシスタントと名乗った要求だけを AI アシスタントの許可で通す。
- `test_only_assistant_paths_claim_the_assistant_caller` — Add-ons and other internal callers must not borrow the assistant's egress permission.
- `test_internal_requests_to_the_gateway_carry_its_key` — The assistant reaches cloud models through the gateway, which needs its key (was 401).
- `test_account_flags_a_management_key`
- `test_summary_reports_running_calls_totals_and_speed`
- `test_running_call_reports_time_to_first_token`
- `test_context_lengths_are_fetched_at_most_hourly`
- `test_summary_endpoint_requires_settings_manage`
- `test_excluded_models_are_counted_against_the_public_list` — 目的: アカウントの設定で除外されたモデルの数（うち無料）を、鍵なしの公開の一覧との差で出す。
- `test_public_list_failure_hides_the_count_without_breaking` — 目的: 公開の一覧が取れなくても、モデルの一覧は返し、除外の件数だけを出さない。
- `test_non_openrouter_has_no_excluded_report` — 目的: OpenRouter 以外では公開の一覧を問い合わせない。根拠: 依頼「OpenRouter のときだけ」（2026-11-23）。
- `test_refresh_ignores_the_zdr_cache` — 目的: 取り直すときは ZDR 一覧の 1 時間の覚えを使わず、問い合わせ直す。
- `test_selected_model_limits_survive_restart` — 2026-12-21: Claude の会話がローカルの 131K を使わず、再起動後の圧縮にも同じ値を渡す。
- `test_go_catalog_and_provider_specific_limits`
- `test_unpriced_calls_and_rate_headers` — API の残量はキー別。無料、金額不明、失敗を混同しない。
- `test_the_gateway_key_goes_only_to_this_gateway` — 目的: 発行済みの鍵を付ける宛先は、この AONEXIS 自身のゲートウェイ（ミラーでは上流の中継）だけ。

### backend/tests/test_cloud_spend_cache.py

目的: 今月の費用の集計は、記録が変わらない間は使い回し、記録が増えたら数え直す。 目的: Nexarch の一覧がモデルの表示名ごとに spent_this_month を呼び、そのたびに記録（数万行）を読み直して 開くのに 9 秒かかった（2026-12-20 本番）。使い回しても、記録が増えた分は必ず反映されること。

- `test_spent_is_cached_until_the_usage_file_changes`
- `test_spent_ignores_last_month_and_missing_file`

### backend/tests/test_code_research.py

目的: OpenCode に渡す前に ControlDeck の調査で調べる（chat_persist._research_for_code）。 目的: 2026-11-18 利用者の依頼「『調べて OpenCode に渡す』をボタンを押さずに」。OpenCode の会話で「〜を調べて反映して」と 送ると、同じ 1 回の送信の中で調べ、出典つきの根拠を OpenCode への依頼に付ける。 - 調べた根拠は見出しを付けて返し、回答の meta は OpenCode のまま（道具の一覧は同じもの）。出典と調べた経過は残す - 量は上限まで（引き継ぎと合わせて OpenCode のコンテキストを超えない） - 調べられなくても OpenCode の作業は止めない（空を返し、meta を元に戻す）

- `test_research_for_code_returns_evidence_and_keeps_the_opencode_answer` — 「調べて反映して」: 調べた根拠を OpenCode への依頼に付け、回答の meta は OpenCode のまま（出典は残す）。

### backend/tests/test_commander_accounts.py

目的: AI Commander のアカウント管理（app/commander/accounts.py と /accounts API）の試験。 目的: アカウント = 設定ディレクトリという C1 の根幹を守る。 - CLI の表（環境変数の対応）が公式の方法（CLAUDE_CONFIG_DIR・CODEX_HOME・XDG_*）どおりであること。 - アカウント名の検証・フォルダの権限（0700）・ログイン情報を返さないこと。 - 既定のアカウント（環境変数を付けない）という扱いが壊れないこと。 根拠: c1-spec.md（2026-11-26 の指示書）と docs/PLAN-ai-commander.md C1。 秘密（auth.json の中身）を読まない・返さないことを、API の返事の形で確かめる。 既存の Terminal の試験（test_terminals.py）は CLI のアカウントを扱わないので 同じ観点の試験は無い（./deck.sh test-catalog で確認済み）。

- `test_cli_table_matches_official_account_isolation` — CLI の表: アカウントを分ける環境変数が公式の方法どおりであること。
- `test_account_folder_permissions_and_login_check` — アカウントのフォルダは 0700 で作られる。ログイン済みはファイルの有無だけ。
- `test_account_name_validation_and_reserved_default` — アカウント名の検証: 名前は folders の名前になるので素朴な形だけ。「default」は reserved。
- `test_env_for_default_account_is_none` — 既定のアカウントは環境変数を付けない（利用者の普段の ~/.claude などを使う）。
- `test_accounts_api_create_list_delete_and_audit` — アカウントの API: 作成・一覧・削除と監査ログ。返事に秘密（中身）を含めない。
- `test_commander_api_requires_authentication` — 認証の無い呼び出しは 401。Terminal と同じ権限で守る。
- `test_cli_list_reports_installed_state` — /clis は導入済みか・アカウントを分けられるかを返す（gemini は分けられない）。
- `test_delete_account_refuses_symlinked_folder` — アカウントのフォルダがリンクなら削除しない（リンク先＝accounts の外を消さない）。
- `test_account_labels_including_the_default_account` — アカウントに画面の名前を付けられる。既定のアカウントにも付けられ、消すと外れる。
- `test_login_name_from_claude_metadata_and_codex_status` — 既定のアカウントの見せ方を、ログインしている名前にする（Claude はメール、Codex はログインの方法）。
- `test_mask_email_keeps_first_char_and_tld_only` — 伏せる関数: 先頭 1 文字と最上位の区切りだけ残す。メールでないものは空（生の値を返さない）。
- `test_duplicate_login_detected_by_hash_and_api_has_no_raw_email` — 同じ CLI の別のアカウントが同じアカウントにログインしていたら、両方に印を付け、使用率は先頭にだけ出す。
- `test_label_refuses_email_and_startup_scrub_removes_recorded_emails` — 名前にメールは付けられない。既に labels.json に入っていたメールは起動の掃除で消える（件数だけ返す）。
- `test_hiding_default_never_touches_credentials` — 既定のアカウントを一覧から外しても、CLI 自身の設定フォルダ・資格情報は消さない。
- `test_in_use_counts_consoles_and_team_slots` — 削除の前に知らせるため、そのアカウントを使うコンソールとチームの担い手の件数を返す（名前と件数だけ）。
- `test_codex_auth_json_is_never_opened` — Codex は鍵・トークンの入った auth.json を開かない。同じアカウントの判定はしない（識別できない）。
- `test_codex_account_dir_pins_file_store_and_keeps_user_value` — Codex のアカウントのフォルダは config.toml で保存先を file に固定する。利用者が書いた値は尊重し、auth.json は触らない。
- `test_codex_same_account_suspected_by_window_fingerprint` — Codex は auth.json を読まず、使用率の窓の終わり（秒）が同じなら同じアカウントを疑う。窓が無ければ判定しない。
- `test_codex_window_fingerprint_needs_both_windows`

### backend/tests/test_commander_console_lock.py

目的: Nexarch のコンソールのロック（中央の保護・保存・検知・自動復旧）の試験。 目的: ロックをかけたコンソールが誰にも勝手に閉じられないことを守る。 - 中央の保護: manager.kill_session はロックの印（@cd-commander-locked=1）のあるセッションを 断る（Terminal の DELETE・Nexarch の DELETE・一括で閉じる・コードの他の呼び出し元のどれでも）。 強制解除の抜け道は無い。外すのは画面（terminal.use）の操作だけ。 - 保存: ロックしたコンソールの情報（cli・account・cwd・label・model・effort・owner）を data/ai-commander の小さな JSON（0600・置き換え）へ残す。tmux が消えた後も分かる。 - 検知: ロックしたセッションが ControlDeck を通さずに消えたら監査（commander.console.vanished） と通知（タイトルだけ）。tmux の確認に失敗しただけでは消失と扱わない。dead pane は消失ではない。 - 自動復旧: 同じ cli・account・作業フォルダ・label で開き直し、続きから再開する （Claude --continue・Codex resume --last・OpenCode は既存の再開）。1 つのコンソールで 10 分 3 回まで（失敗も数える・ID が変わっても記録は引き継ぐ）。設定で切れる（既定は入）。 根拠: 2026-11-28 利用者「開いているコンソールごとに、ロックをかけるようにしてほしい。 勝手に tmux とかを停止させられないようにしてほしい。ロックをかけたものは落とさないように」 （.nexarch/brief-console-lock.md）。ControlDeck の中からの kill は元々監査に残っていたが、 外のプロセスが tmux kill-session / kill-server を直接打つと記録に残らず消えるので、 印による保護・保存による検知・復旧の歯止めを仕組みで守る。API の契約（PUT …/lock の body={locked:boolean}・応答={ok:true,locked:boolean}・settings の auto_restore）は frontend の別担当と固定しているので、ここで契約どおりであることを機械的に確かめる。 2026-11-28 Nexarch #5 の根拠: show-options の timeout / OSError / 非0終了で kill に進む、has-session の permission denied を消失と誤認、解除後の JSON 書込失敗を 成功にする不具合を実測。失敗注入・Event で順序を固定した競合・復旧途中の再起動を 同じファイルで守る。実 tmux は全 backend 共通の PATH wrapper により明示 -L へ隔離する。 既存の試験に同じ観点は無い（./deck.sh test-catalog で確認。test_terminals は engine・PTY の 既存の振る舞い、test_commander_consoles は印と env、test_commander_resume は上限からの再開）。

- `test_manager_refuses_to_kill_locked_session_without_bypass` — ロックしたセッションは manager.kill_session でも殺せない（中央の保護・抜け道無し）。
- `test_manager_lock_survives_on_fallback_pty_and_kill_refuses` — tmux の無い環境（フォールバック PTY）でも同じ保護が効くこと。
- `test_locked_mark_roundtrip_and_kill_refusal_with_real_tmux` — 実 tmux（試験専用のソケット）で: 印が一覧で読み返せ、ロック中は殺せず、外せば殺せる。
- `test_lock_api_roundtrip_persists_console_info` — PUT /consoles/{id}/lock: {locked:boolean} → {ok:true,locked:boolean}。情報の保存は 0600。
- `test_lock_api_missing_console_and_idempotent_toggle` — 無いコンソールは 404。既にロック済み・解除済みのままの要求はそのまま通す。
- `test_unlock_accepts_vanished_console` — 消えた（tmux に無い）ロックのコンソールでも、解除で保存の記録を消せる。
- `test_lock_adopts_stale_vanished_record_for_same_session` — 同じセッションを指す「消えたまま」の記録へ改めて鍵をかけたら、その記録を採用して戻す。
- `test_lock_does_not_mark_when_store_write_fails` — 保存に書けなかったら印を変更せず失敗を返す。
- `test_delete_console_locked_returns_409_before_closing_streams` — Nexarch の DELETE は、ロック中なら streams.close_session より前に 409 で断る。
- `test_terminal_delete_locked_returns_409` — Terminal の DELETE も、ロック中なら 409 で断る（コンソールは Terminal のセッション）。
- `test_bulk_close_skips_locked_and_returns_counts` — DELETE /consoles（一括で閉じる）: ロックは飛ばして数を返す。
- `test_settings_auto_restore_default_on_and_keeps_resume_message` — settings の auto_restore: 既定は true。resume_message を省略してもリセットしない。
- `test_create_consoles_resume_wiring_reaches_the_command` — create_consoles(resume=True) から _command_for まで resume が届き、コマンドへ --continue が付く。
- `test_restore_command_for_each_cli` — 開き直しは続きから: Claude --continue・Codex resume --last・OpenCode は既存の再開（--continue）。
- `test_vanished_detection_audits_and_notifies_then_restores` — 外から消えたら検知（監査・通知はタイトルだけ）し、同じ情報で開き直してまた鍵を付ける。
- `test_detection_does_not_mistake_failure_or_dead_pane_for_vanished` — tmux の確認に失敗しても消失と扱わない。dead pane（セッションは在る）も消失ではない。
- `test_restore_attempts_are_capped_at_three_per_ten_minutes` — 復旧は 1 つの論理コンソールで 10 分 3 回まで（失敗も数える・上限で諦めたことを残す）。
- `test_auto_restore_off_means_detection_only` — 設定で自動で戻すを切ったら、検知（監査・通知）だけにする。
- `test_restore_failure_is_audited_and_counted` — 復旧の失敗（開けない・作業フォルダが消えた等）も監査に残し、回数に数える。
- `test_resume_tick_runs_the_lock_watch` — 既存の resume の見回り（60 秒ごとの thread）から検知が動く（監視を増やしすぎない）。
- `test_diagnostics_report_shows_lock_state_and_events` — 診断レポートで外部消失・復旧失敗・上限が分かる（locks の今の状態＋監査の履歴）。
- `test_unknown_lock_state_never_reaches_kill` — 印を確認できない（timeout・OSError・権限・不明な非 0）ときは kill-session を打たない（fail-open にしない）。
- `test_has_session_distinguishes_missing_from_unknown` — has-session の非 0 のうち、実測した欠落の文言だけを「無い」とし、権限・通信・不明は確認不能にする。
- `test_tmux_mutation_failure_is_not_success` — kill-session・印の解除の失敗を成功として扱わない。
- `test_unlock_store_failure_relocks_and_returns_failure` — 解除の保存に失敗したら印を戻して 503。保存の記録が残る限り中央 guard も閉じさせない。
- `test_unlock_clear_failure_keeps_record_and_returns_failure` — 印の解除が不確か（返信が失われた）なら記録を消さず 503。
- `test_unlock_origin_resolves_current_and_pending_marks` — 由来の古い ID で解除しても、今の ID と復旧先の印を両方外す。
- `test_lock_unlock_and_kill_share_one_guard` — 付ける・外す・閉じるが同じ排他を通り、保存と印の途中へ割り込まない（Event で順序を固定）。
- `test_late_delete_refusal_preserves_streams` — 一覧を見た後に中央 guard が断った・確認できないときは、接続（stream）を閉じない。
- `test_stream_close_from_worker_runs_on_owner_loop` — threadpool の DELETE から閉じても、Task.cancel などは所有 loop の上で行う。
- `test_restore_partial_failure_is_tracked_across_restart` — 復旧の途中（印・保存・作成の返信）で失敗しても、同じ ID を追跡して再起動後も複製を作らない。
- `test_restore_budget_survives_failures_id_changes_and_restart` — 10 分 3 回の上限は、失敗・ID の変更・再起動をまたいで保たれる。
- `test_two_watchers_and_unlock_do_not_duplicate` — 見回りが 2 つ重なり、解除も重なっても、作るのは 1 つだけで解除は確実に効く。
- `test_corrupt_store_stops_watch_and_kill_and_is_diagnostic` — 保存が壊れたら空として扱わず、見回りと閉じるを止め、診断（JSON・md）に異常を出す。
- `test_unreadable_store_is_not_empty` — 保存を読めない（権限）ときも空として扱わない。
- `test_all_raw_tmux_calls_use_explicit_private_socket` — 全 backend の試験の tmux は PATH の wrapper で専用 -L へ通り、既定ソケット・kill-server へ抜けない。
- `test_kill_missing_session_is_idempotent_but_permission_error_is_not` — 既に無いセッションの終了は成功（従来どおり）。権限エラーは成功にしない。
- `test_lock_mark_failure_rolls_back_only_when_mark_is_known_absent` — 印の付与の失敗: 無いと確かめられたら記録を消して 503、不明なら記録を残して保護を続ける。
- `test_lock_mark_reply_lost_but_applied_is_success` — 印は付いたが返信が失われたときは、確かめて成功として確定する。
- `test_lock_on_pending_restore_session_confirms_it` — 復旧の暫定セッションへ利用者が鍵をかけたら、それを今の ID として確定する。
- `test_watch_isolates_one_failing_entry_from_the_others` — 1 件の tmux・ID の失敗で、ほかのロックしたコンソールの検知を止めない。
- `test_restore_adopt_retags_console_marks` — 作成直後の印の付与で止まった復旧先も、見回りで一覧用の印と鍵を付けて確定する。
- `test_bulk_close_failure_keeps_unclosed_streams_and_audits_closed` — 一括で閉じる途中の失敗: 閉じた分は監査へ残して 503、閉じていない接続は保つ。
- `test_stream_close_after_owner_loop_closed_does_not_fail` — 所有 loop が閉じた後の DELETE（再起動・試験の TestClient の入れ替え）でも 500 にしない。
- `test_real_tmux_permission_denied_is_unknown_not_missing` — 実 tmux（試験専用の -L）で、ソケットへ入れないときは消失でも終了成功でもない。

### backend/tests/test_commander_consoles.py

目的: AI Commander のコンソール（app/commander/consoles.py・manager の env と印・/consoles API）の試験。 目的: 「コンソール = Terminal の tmux セッション + 印」を守る。 - 既定のアカウントは環境変数を付けない・名前付きアカウントは CLI の表の環境変数を tmux へ配列引数で渡すこと（shell を使わない）。 - 印（@cd-commander-*）がセッションへ付き、一覧で読み返せること。 - Terminal の上限に当たったら部分的に開いて理由を返すこと。作業フォルダは許可の外なら 400。 根拠: c1-spec.md（2026-11-26）と AGENTS.md の「shell=True 禁止」「async の中で 同期的に待たない」（endpoint は def）。env をシェル文字列へ連結すると パスに空白が含まれるだけで壊れるので、配列引数であることを機械的に確かめる。 Terminal の manager を広げたので test_terminals.py と役割を分担する （あちらは engine・PTY の既存の振る舞い、こちらは env と印）。

- `test_create_session_passes_env_as_array_arguments` — 環境変数は tmux へ配列引数として渡ること（シェルの文字列に連結しない）。
- `test_commander_marks_roundtrip_with_real_tmux` — 印（@cd-commander-*）を付けたセッションが一覧で読み返せること。
- `test_env_reaches_tmux_session_environment` — create_session(env=) の値が tmux のセッション環境に実際に届くこと。
- `test_consoles_api_flow_default_account_and_batch` — コンソールの作成: 既定アカウントは環境変数無し・コマンドは表の実行ファイル名だけ。
- `test_consoles_api_named_account_uses_env` — 名前付きアカウントは CLI の表の環境変数（パスは accounts の管理下だけ）を付ける。
- `test_consoles_api_limit_reports_partial_open` — Terminal の上限に当たったら、開けた分と理由を返す（例外にしない）。
- `test_consoles_api_rejects_bad_requests` — 入力の断り: 不明な CLI・未導入・許可の外の作業フォルダ・無いアカウント・個数。
- `test_consoles_api_delete_only_marked_sessions` — コンソールの削除: 印のあるセッションだけを閉じられる（Terminal と同じ閉じ方）。
- `test_opencode_console_uses_the_controldeck_opencode_api` — OpenCode は OpenCode 画面と同じ tui_command（OpenCode の設定の API）で開く。素の opencode は使わない。
- `test_opencode_accounts_are_the_registered_api_connections` — OpenCode のアカウント = OpenCode 画面に登録した接続（設定のモデル＋送信を許した外部モデル）。
- `test_cli_found_outside_the_service_path_is_opened_by_absolute_path` — service の PATH に無い利用者の bin（~/.local/npm-global/bin など）の CLI も見つけ、絶対パスで開く。

### backend/tests/test_commander_leader_notes.py

目的: 目的: 走っているチームリーダーへ、利用者・Claude から伝言（指示・レビューの指摘）を送れること。チームリーダーは team_status・wait の new_notes で受け取り、読むまでは finish できない。 根拠: 2026-11-29、NewsHub のチームの途中のレビューで要修正を見つけたが、走っているチームリーダーへ伝える口が無く、 「チームの前提」に書くしかなかった（利用者「AI チームの開発の課題を解決しながら改修して」）。

- `test_note_is_delivered_once_and_blocks_finish_until_read`
- `test_empty_note_is_refused`

### backend/tests/test_commander_no_api_key.py

目的: Nexarch の Claude・Codex は API キーを使わない（定額のログインだけ）の試験。 目的: 利用者の決定（2026-11-28「クロードとコーデックスは API キーを消してください。基本的にはもう定額でしか 使えません」）を仕組みで守る。コンソール（tmux）とチーム（画面のない実行）の両方で、 - API キーの環境変数（ANTHROPIC_API_KEY・OPENAI_API_KEY など）を CLI へ渡さないこと、 - Claude は --settings で apiKeyHelper を空・forceLoginMethod=claudeai にすること、 - Codex は forced_login_method="chatgpt" を付けること、 を確かめる。 根拠: 2026-11-28 の実機。Claude は forceLoginMethod を付けても ANTHROPIC_API_KEY を使う （"Invalid API key"）ので、環境変数を消すことが要。apiKeyHelper は --settings で空にすると使われない。 Codex は forced_login_method で API キーのログイン・環境変数の鍵を断る。 既存の試験（test_commander_consoles / team_t3a）は argv の形を見るだけで、鍵の除外は見ていない （docs/test-catalog.md で確認）。

- `test_team_launch_drops_api_key_env` — チームの実行の環境に、サービスの環境にある API キーが入らない。
- `test_team_claude_forces_subscription_login`
- `test_team_codex_forces_chatgpt_login`
- `test_console_command_unsets_api_keys` — コンソールは tmux のサーバーの環境を引き継ぐので、コマンドの頭で鍵を消す。
- `test_codex_login_status_does_not_see_env_keys` — `codex login status` に環境変数の鍵を渡さない（鍵を「ログイン」と取り違えない）。

### backend/tests/test_commander_resume.py

目的: AI Commander の上限からの自動再開（C3・LLM なし）の試験。 目的: 上限で止まったコンソールを回復の時刻に「続けて」で再開する。空振り（まだ上限）・送りすぎ・ 利用者が続けた後の誤送信を防ぐ歯止めを守る。 根拠: docs/PLAN-ai-commander.md C3。上限の文言は C0 の実機の記録（c1-spec.md）と Codex の表示。 既存の試験に同じ観点は無い（test-catalog で確認。Terminal の automation は条件つきの送信で、上限は扱わない）。

- `test_parse_claude_and_codex_reset_times` — Claude の「resets 10:20pm (Asia/Tokyo)」「resets Nov 30, 12am」・Codex の「try again at/in」。
- `test_parse_codex_time_only` — 2026-12-07: Codex の「try again at 10:19 AM」（日付なし）が読めず、30 分ごとの再試行の予定（08:37）になっていた。
- `test_plan_waits_until_reset_then_sends_with_guards` — 回復の時刻＋猶予までは待ち、過ぎたら送る。送った後は 10 分空ける・10 回で止める・止めたら送らない。
- `test_tick_sends_only_when_still_limited_and_records` — 送る直前に画面を読み直し、まだ上限のときだけ「続けてください」を送って回数・時刻を残す。
- `test_tick_clears_and_schedules` — 止まっていないコンソールは印を消し、待ちのコンソールは次の予定を残す（画面に出す）。
- `test_autoresume_toggle_api` — コンソールごとに自動再開を止める・戻す（off の印を付ける・外す）。無いコンソールは 404。
- `test_resume_message_console_then_global_then_default` — 送る文言: コンソールの設定 → 全体の設定 → 既定「続けてください」。空で上の段へ戻す。
- `test_time_only_reset_still_sends_after_the_reset_passes` — 目的: 「resets 2:50am」は、戻る時刻＋猶予を過ぎた見回りで送る（翌日へ延ばさない）。
- `test_plain_terminal_cli_is_watched_too` — 目的: Nexarch のコンソールでない普通のターミナルで動く Claude・Codex も、上限から自動で再開する。
- `test_cli_under_a_shell_is_found_on_this_machine` — 目的: 普通のターミナルのシェルの下で動く CLI を、Linux でも Mac でも見つけること。
- `test_resume_dialog_is_answered_with_enter_only` — 目的: Claude の「Resume this conversation?」の確認が出ていたら、貼り付けずに Enter だけで「1. Resume」を選ぶ。
- `test_keys_leave_tmux_copy_mode_first` — 目的: ペインがコピーモード（画面をさかのぼって読む）なら、送る前に抜ける。抜けないと送ったキーを

### backend/tests/test_commander_status.py

目的: AI Commander の状態の判定（C2・LLM なし）の試験。 目的: コンソールの画面の文字から「作業中・入力待ち・上限で停止・エラー・終了」と最後の行を正しく出す。 自動再開（C3）はこの判定の「上限で停止」を見て動くので、誤判定は再開の空振り・止め損ねになる。 根拠: 2026-11-27 に実機で取った画面（Claude Code 2.1.332 の作業中、Codex 0.172.0・OpenCode v2.4.2 の 入力待ち）を縮めて使う。上限の文言は C0 の実機の記録（c1-spec.md）。 既存の Terminal の試験（test_terminals.py）は CLI の状態を扱わないので同じ観点は無い（test-catalog で確認）。

- `test_states_from_real_screens` — 実機の画面で 5 つの状態を正しく出す。
- `test_error_only_near_the_bottom_and_not_from_conversation_text` — エラーは画面の一番下の数行だけで判定する（会話の本文に出た「API Error」の話は拾わない）。
- `test_limit_wording_does_not_trigger_on_ordinary_numbers_and_working_wins` — 「429 tokens」などの本文では上限にしない。上限の後に再開して作業中なら作業中。
- `test_last_line_skips_frames_prompts_and_hints` — 最後の行は枠・空の入力欄・操作の案内を除いた、意味のある最後の行。
- `test_console_list_carries_state_and_last_line` — コンソールの一覧に状態・最後の行・上限の行が付く（画面は tmux の capture-pane）。
- `test_narrow_screen_with_queued_message_is_still_working` — 幅が狭くて中断の案内が切れても、作業中の行（記号＋動詞…＋経過時間）で作業中と判定する。

### backend/tests/test_commander_team_capabilities.py

目的: Nexarch の能力（capability）による担い手の選び方の試験。 目的: 2026-12-05 実使用の不具合（画像生成を、読むだけの review の Codex に振って成果物を保存できず blocked／implement が全部 OpenCode で Codex に任せられず blocked）を仕組みで防ぐ。 - needs の無い仕事は従来どおり（GLM → 無料 → ローカルの順）。能力専用の Codex（only_if_needed）は使わない・引き継ぎ先にもしない。 - needs: image_generation の仕事は Codex の担い手へ行く。読むだけの段に置かれても書ける役へ移す。 - 書ける役のどこにも満たす担い手がいなければ、blocked ではなく理由つき（設定の役割に Codex を足す）で断る／待つ。 - 既定の implement の secondary に Codex が 1 つ入る（既存の順序は保つ）。 根拠: 利用者（2026-12-05）「改善修正をチームを組織してすぐ対応して」。CLI は呼ばない（模擬）。

- `test_without_needs_the_order_is_unchanged_and_codex_for_needs_is_skipped`
- `test_image_generation_goes_to_a_codex_endpoint`
- `test_readonly_task_is_not_moved_and_reports_no_capable_endpoint` — 読むだけの役（review の Codex は満たすが）に、読むだけの仕事として置かれた needs 付きの仕事は書ける役へ移さない。
- `test_non_readonly_task_moves_to_another_writable_role_that_can`
- `test_no_writable_role_can_means_nocap_not_blocked`
- `test_clean_needs_rejects_unknown_capability`
- `test_make_task_moves_a_readonly_tier_to_a_writable_role_with_the_capability`
- `test_make_task_explains_when_no_writable_role_can`
- `test_delegate_tool_rejects_unknown_needs`
- `test_suggested_implement_has_codex_for_needs_last`
- `test_leader_prompt_tells_about_worker_addon_tools_only_when_bridge_mounts`
- `test_worker_addon_tool_names_are_capped_and_failure_safe`

### backend/tests/test_commander_team_check_errors.py

目的: Nexarch の AI チーム: 確認のコマンドの誤りと、同じ失敗の繰り返しの試験（2026-11-29）。 目的: 「コードは正しいのに確認のコマンドが間違っていて、担い手が直せないまま再挑戦を繰り返す」罠を塞ぐ。 - `deck.sh test` に `backend/tests/...` と書いても動く（deck.sh と、確認を組む側の両方で backend/ を外す）。 - 落ちた確認を「コードの不合格」と「確認のコマンドの誤り」に分ける（pytest の終了コード 4・5・127 など）。誤りなら担い手へ再挑戦させず、 blocked（check_command_error）でリーダーへ渡し、画面の履歴にも出す。リーダーは fix_checks で確認を直して確かめ直せる。 - 前回と同じ指紋の失敗は、残りの再挑戦を使わずリーダーへ回す（same_failure）。リーダーの「もう一度」も、同じ指紋が 2 巡続き指示も同じなら 警告を返して再送しない。 - 本当の不合格で再挑戦が尽きたら一度だけ、より強い担い手（hard の役割の候補の順で前のもの）へ格上げする。local_only はローカルの中だけ。 根拠: 2026-11-29 本番のチーム t28316bd5 の仕事 #2。`./deck.sh test backend/tests/...` が終了コード 4 で落ち、コードは正しいのに 4 巡（実行 24 回・約 17 分）を空費した（docs/ISSUES.md）。

- `test_deck_sh_test_strips_backend_prefix`
- `test_normalize_check_command`
- `test_classify_failure`
- `test_fingerprint_ignores_numbers_but_not_content`
- `test_command_error_blocks_without_retrying_the_worker`
- `test_same_fingerprint_stops_remaining_retries`
- `test_different_failures_still_use_both_retries`
- `test_leader_sees_reason_and_fix_checks_reruns`
- `test_fix_checks_refuses_other_states_and_empty`
- `test_redo_with_same_note_after_two_same_failures_warns`
- `test_escalates_once_to_stronger_hard_endpoint`
- `test_no_escalation_when_hard_is_not_stronger`
- `test_escalation_picks_only_earlier_candidates_and_keeps_local_only`

### backend/tests/test_commander_team_defaults.py

目的: Nexarch の全体の既定とチームごとの上書き（app/commander/team_defaults.py・PUT /commander/settings/team-default-values・ PUT /commander/teams/{id} の reset）の試験。 目的: 設定を「全体の既定」と「このチームだけ」に分けても、①届き方が利用者の判断どおり（進め方・通知は動いているチームにも すぐ届く／守り・担い手・上限と並列は次に頼むときから）②このチームだけ変えた値を既定の変更で上書きしない ③前からあるチーム （overrides が無い）の手で変えた値を守る ④保存の形は前の版でも読める（チームの項目には実際に効く値が入ったまま・足すのは overrides と team_defaults だけ）こと。 評価: 保存された teams.json・settings.json を直接読んで、値と印を確かめる。前の版の読み方（`team.get("autonomy")` など）で 同じ値が読めることを確かめる。閉じたチーム（守り）は、既定を変えても頼むまで変わらないことを確かめる。 根拠: 2026-12-04 利用者の判断「全体の既定の届き方: 項目で分ける。進め方と通知は動いているチームにも届かせる。守り（閉じた チーム）と担い手は次に頼むときから効かせる」「段 3 はデータの形を前の版でも読めるようにし、戻しても壊れないようにする」。 それまでは設定 16 個のうち全体の既定を持つのは 2 個で、新しいチームのたびにチームごとに変えていた。 対象: feature:nexarch, api:PUT /commander/settings/team-default-values, api:GET /commander/settings/team-default-values, api:PUT /commander/teams/{team_id}, file:backend/app/commander/team_defaults.py

- `test_new_team_copies_defaults_and_builtin_is_unchanged` — 既定を何も決めていなければ、新しいチームは今までと同じ値で始まる。決めれば、その値で始まる。
- `test_live_keys_reach_existing_teams_but_guard_waits_for_next_ask`
- `test_running_team_is_not_changed_on_ask_keys`
- `test_legacy_team_keeps_hand_set_values` — この段より前のチーム（overrides が無い）: 組み込みの既定と違う値は「このチームだけ」とみなして守る。
- `test_stored_shape_is_readable_by_previous_version` — 戻しても壊れない: チームの項目には実際に効く値が入り、足した鍵は overrides と team_defaults だけ。
- `test_reset_returns_to_default_and_validation`
- `test_roles_follow_default_on_next_ask_unless_edited`
- `test_ask_entrances_apply_defaults` — 頼み足し（POST /leader/run）が「次に頼むとき」。再開は数えない（resume は apply_on_ask を通らない）。

### backend/tests/test_commander_team_inputs.py

目的: Nexarch の AI チームへの資料の受け渡し（app/commander/team_inputs.py・run/auto API の input_paths）の試験。 目的: 「大量のファイルを受け渡すときは、場所を指定して読み込ませる」（brief E・2026-11-28 利用者 「場所を指定して読み込ませるなど工夫できないか」）を仕組みで守る。 - 選んだファイル・フォルダは作業場所の .nexarch/inputs/ へ読み取り専用の写しとして置く （シンボリックリンクでの資料の公開はしない・元資料は書かない）。 - チームリーダーにはパスの一覧だけを渡す（大量の資料をプロンプトへ展開しない）。 - 検証: 作業フォルダと同じ決まり（commander.workdir の許可ルート内・realpath・機密禁止の場所は外・リンク逃げ）。 - 上限: 件数・1 件の大きさ・合計（必要以上にコピーしない・ディスクを食い尽くさない）。 - worktree へ .nexarch（依頼全文・資料）を渡し、frontend/node_modules・.venv は作業場所にあればリンクする （今はチームリーダーが手で写している・2026-11-28 の PLAN の要望）。 根拠: 2026-11-28 の依頼（brief E）。隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_publish_copies_readonly_and_records_rows` — 目的: 資料が .nexarch/inputs/ へ読み取り専用の写しとして置かれ、板（team.inputs）に記録されること。
- `test_publish_folder_keeps_structure_and_skips_inner_links` — 目的: フォルダの中身も（相対構造を保って）写すこと。中のシンボリックリンクはたどらず写さない
- `test_publish_rejects_outside_missing_and_duplicates_names` — 目的: ルートの外・リンクで外へ出る道・無い物は断る。名前が重なる資料は別名で置く（上書きしない）。
- `test_publish_enforces_count_and_size_caps` — 目的: 件数・1 件の大きさ・合計の上限で、必要以上にコピーしないこと（ディスクを食い尽くさない）。
- `test_share_worktree_hardlinks_inputs_and_links_devdirs` — 目的: 仕事ごとの worktree へ .nexarch（依頼全文・資料）が見えること。
- `test_create_item_worktree_shares_nexarch` — 目的: implement の仕事の worktree を作るとき、.nexarch が最初から見えること
- `test_auto_team_with_input_paths_publishes_and_lists_paths` — 目的: 「チームリーダーに頼む」に資料を添えられること（brief E・FilePicker で選んだパスを input_paths へ）。
- `test_input_paths_validation` — 目的: input_paths の形の検証（文字列のリストだけ・ルートの外は 400）。
- `test_links_inside_a_folder_are_not_followed` — 資料のフォルダの中のシンボリックリンクはたどらない・写さない（許可の外の秘密が inputs へ写らない）。

### backend/tests/test_commander_team_output_limit.py

目的: AI チームの実行・確認のコマンドの「出力の上限」の試験。 目的: 2026-11-28 に本番で、チームリーダーの Codex が始めて 1 秒で落ちた（終了コード -25 = SIGXFSZ）。 子のプロセスに RLIMIT_FSIZE（50MB）を掛けていたので、Codex が自分の記録（~/.codex/logs_2.sqlite 66MB）を 書いた瞬間に落ちた。上限は「出力のファイル」だけに効かせる。次を守る: - 子が出力以外の大きなファイルを書いても落ちない（実行・確認のコマンドの両方）。 - 出力が上限を超えたら止め、失敗の理由に「出力が…MB を超えた」と出る。 - シグナルで落ちたときは、理由にシグナルの名前が出る（-25 だけでは分からない）。 根拠: 本番の失敗の記録（leader_run.reason「実行が落ちました（終了コード -25）」）。 既存の試験（t2b・t3a）は小さな出力しか扱わず、上限は見ていない（docs/test-catalog.md で確認）。

- `test_check_command_may_write_big_files_but_not_big_output`
- `test_run_is_not_killed_for_writing_big_files` — チームの実行（_execute）で、CLI が自分の記録のような大きなファイルを書いても落ちない。
- `test_run_stops_when_output_is_too_large`
- `test_failure_reason_names_the_signal`
- `test_no_rlimit_on_children` — 子のプロセスに RLIMIT_FSIZE を掛けない（ソースに残っていないこと）。
- `test_leader_goal_accepts_a_real_spec_length` — 依頼の上限は API の入口（20000 字）と同じ。2026-11-28 本番で 5638 字の仕様が「4000 文字以内」で断られた。

### backend/tests/test_commander_team_quality.py

目的: AI チームの品質の改善（2026-11-28 品質の評価の A1〜A3・S2）の試験。 目的: - A1 review の担い手の本文に、守りの点検表（パス・リンク・秘密・権限・外部・実行）が必ず付く。 - S2 読み取りの担い手には「必要な所だけ読む」を、書く担い手には「コミットは Nexarch がする」を付ける。 - A2 finish（done）で、チーム全体の確認が合格していなければ知らせる（止めはしない）。 - A3 組み込みの既定の役割は GLM → 無料（HY4）→ ローカルの順で、hard（チームリーダーの引き継ぎ先）にも入る。 根拠: 評価 `~/ControlDeck-評価/2026-11-28-AIチームのコードの品質と改善の案.md`。AI チームのコードでパス・リンクの 守りの見落としが 2 回あり、チームの中のレビューは見つけなかった。調べもの 1 本が 17〜33 分。Codex の上限で 引き継ぎ先の無い全チームが止まった。利用者「担い手は GLM、無料モデル、ローカル LLM の順」。 既存の試験（t3a〜t3c）は本文の決まりと既定の役割の順を見ていない（docs/test-catalog.md で確認）。

- `test_review_gets_the_security_checklist_and_readonly_reads_narrowly`
- `test_finish_notes_when_team_checks_did_not_pass`
- `test_builtin_roles_follow_glm_free_local`
- `test_no_handoff_tasks_return_to_todo_after_the_limit_recovers` — 上限で「引き継ぎ先なし」になった仕事は、止まった担い手の回復の時刻が過ぎたら待ちへ戻る。
- `test_note_to_a_running_task_is_queued_and_reruns_after` — 走っている仕事への note は断らずに覚え、worktree をコミット・取り込みしない。今の実行の後にその指示でもう一度。
- `test_report_text_returns_the_head_of_a_long_answer` — read_result(report_text) は最後の返事の先頭も返す（長いレビューの報告の前半が読めなかった）。
- `test_drop_and_finish_and_close_clear_stale_tasks` — 取り下げ（dropped）: 別の仕事でやり直した・使わなかった仕事を、警告と段の数から外す。finish(done) と「閉じる」は
- `test_model_label_names_who_works` — 担い手のわかりやすいモデル名（画面のアバター・進み具合・チームリーダーに出す）。
- `test_closed_team_without_leader_result_has_a_full_result` — チームリーダーの結果が無いまま閉じたチームでも、結果は画面が読む形（remaining・usage など）になる。

### backend/tests/test_commander_team_roles_flex.py

目的: Nexarch の役割を柔軟に変える道（司令塔の依頼の roles・リーダーの update_roles・司令塔の nexarch_team_roles）の試験。 目的: 利用者（2026-12-05）「チームの役割は柔軟に変えて下さい」。守りを弱めずに、仕事の中身に合わせて担い手を入れ替えられること。 - 司令塔の依頼の roles は名前で重ねる（書いていない役・他のチーム・既定は変わらない）。不正なら検査で断りチームを作らない。 - リーダーは、チームがいま使っている CLI・アカウントの中でだけ入れ替えられる。explore・review を書ける役にはできず、 書く仕事が要るなら書ける役を新設する（新設の役は needs の仕事を受けられる）。変更は進み具合と監査に残る。 - 司令塔の道具 nexarch_team_roles は司令塔だけ（NEXARCH_TOOLS・監査の対象）。 根拠: 守り（読むだけは書けない）は task の tier が決める。CLI は呼ばない（模擬）。

- `test_set_primary_swaps_and_keeps_the_old_primary_as_secondary`
- `test_leader_cannot_use_a_cli_account_the_team_does_not_use`
- `test_readonly_roles_cannot_become_writable_but_a_writable_role_can_be_added`
- `test_added_writable_role_takes_capability_tasks`
- `test_change_limits_are_checked`
- `test_merge_overrides_touches_only_named_roles`
- `test_leader_tool_records_progress_and_audit`
- `test_orchestrator_roles_tool_and_request_roles`
- `test_create_and_start_applies_roles_only_to_the_new_team`

### backend/tests/test_commander_team_stall_watch.py

目的: Nexarch の実行の「無進行の見張り」（固まったら自動で止めて続きからやり直す）の試験。 目的: 担い手・チームリーダーのヘッドレスの実行が、プロセスは生きているのに何も進まない状態 （更新・ゲートウェイ・モデルの切り替えで、OpenCode がモデルの返事を待ったまま固まる）になったとき、 打ち切りの上限（担い手 2 時間・リーダー 6 時間）を待たずに見つけて止め、続きからやり直す。次を守る。 - 出力が来ず、かつ CPU も動かないときだけ「固まった」（stalled）とみなして止める。 - CPU を使って静かに動くもの（試験・ビルド）・出力を出し続けるものは止めない。 - リーダーが担い手や道具の呼び出しを待っている間は数えない（誤検知を避ける）。 - 担い手: todo＋resume_note で続きから。続けて 2 回固まったら blocked＋通知。終われば数え直す。 - リーダー: 自動再開と同じ回数（AUTO_RESUME_MAX）に数え、上限なら failed。 - 固まって止めた回数がチームの記録（timeline・stall_total）と診断レポートに出る。 根拠: 2026-11-29 更新でチームの実行が固まり、最大 2〜6 時間止まって見えた（docs/ISSUES.md）。 時間は試験で数秒に縮める（IDLE_TIMEOUT・IDLE_SAMPLE_INTERVAL）。既存の試験（t3a の再挑戦・出力の上限）は 無進行を見ていない（docs/test-catalog.md で確認）。

- `test_silent_and_idle_process_is_stopped_as_stalled`
- `test_silent_but_busy_process_is_not_stopped` — 試験・ビルドのように CPU を使って静かに動くものは止めない（2.5 秒の間、窓 1 秒に対し CPU はほぼ 100%）。
- `test_process_that_keeps_printing_is_not_stopped`
- `test_leader_waiting_for_workers_or_tools_is_not_counted`
- `test_tool_busy_marks_the_leader_only_during_a_call`
- `test_call_tool_wraps_the_call_in_tool_busy`
- `test_worker_stall_resumes_from_where_it_stopped_then_finishes`
- `test_worker_second_consecutive_stall_blocks_and_notifies`
- `test_stall_resume_note_carries_handover`
- `test_leader_stall_counts_toward_auto_resume_max`
- `test_leader_loop_restarts_after_stall` — _loop: 固まりの結果なら finish が無い限り _stall_resume を通り、続きから（resume=True）もう一度走る。
- `test_stall_is_audited_and_shown_in_diagnostics`
- `test_group_cpu_seconds_counts_descendants`

### backend/tests/test_commander_team_summary.py

目的: Nexarch の管制室の要約（app/commander/team_summary.py・GET /commander/teams?summary=true の room・ GET /commander/teams/attention・ホームの要対応の nexarch: の行）の試験。 目的: 全チームの一覧の 1 行（状態・要対応・進み・担い手の数・使用量）が、保存されたチームの形から正しく決まること。 人を待っているチーム（質問・止まった・仕事が止まった・取り込み待ち・下書き）が要対応に入り、片付けば消えること。 利用者が自分で止めたチームは要対応にしないこと。ナビの印とホームの要対応が同じ判定を使うこと。 評価: 状態ごとに作ったチームの形を summarize に通し、state・attention の種類・進みを確かめる。API は要約に room が付き、 全文より小さいこと、印の口が tmux を見ない（FakeManager を呼ばない）ことを確かめる。 根拠: 2026-12-04 利用者「Nexarch の機能が増えてきて、意味が分からなくなった。管制室みたいな物を」。チームを 1 つずつ 選ばないと、どれが質問で待っているか・止まっているかが分からなかった（docs/design-nexarch-control-room.md 案 E の段 1）。 対象: feature:nexarch, api:GET /commander/teams, api:GET /commander/teams/attention, file:backend/app/commander/team_summary.py

- `test_state_idle_running_done`
- `test_question_stop_stuck_land_draft_are_attention`
- `test_user_stopped_team_is_done_not_attention` — 利用者が自分で止めたチームは「終わった」。要対応に残り続けない。
- `test_progress_follows_plan_and_skips_dropped`
- `test_notices_one_per_team_and_key_changes_per_item`
- `test_summary_api_has_room_and_attention_api_is_light`
- `test_home_notice_lists_waiting_team_only_with_permission`

### backend/tests/test_commander_team_swarm.py

目的: Nexarch の AI チームのスウォーム（担い手の自動の増減・分割・fanout・受け渡し・守り）の試験。 目的: 利用者（2026-12-03）「swarm 機能をつけて。今は推論 PC しか使っていないが、今後は司令塔を分離し、Mac mini M5 とゲーム用の PC を 増強する」の要件を仕組みで守る（既定は切。切なら今までと同じ）。 - 増減: 枠が空けば増え、空かなければ増えない・swarm_max の上限・閉じたチームは外のモデルを起こさない・回復待ちの定額は使わない・ 空いた担い手は畳む。枠はノードごと（models_mgmt/capacity.py の node_slots・free_by_node）。 - 分割: 依存の済んだ子だけを配る・子がそろえば親を統合の仕事として戻す・深さ・数・回数の上限。 - fanout: N 人で解き、試験とレビューで 1 つを採り、残りは理由つきで取り下げる（リーダーの元の run_id は採った仕事へ付け替わる）。 - 受け渡し: 次の役割へ本文を渡す・連なりと往復の上限。 - 守り: 1 日・1 仕事のトークンの上限を超えたら増やさない。再起動（teams.json の読み直し）のあとも続きから。 根拠: docs/PLAN-nexarch-team.md「スウォーム」。CLI は本物を呼ばない（hold で実行を始めた状態のまま止める）。 隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_swarm_is_off_by_default_and_validated`
- `test_node_slots_shape_and_extra_nodes` — 枠の部品はノードごとの形で返す（今は local だけ・後から Mac を足せる）。
- `test_off_keeps_role_count_and_on_scales_to_swarm_max`
- `test_local_endpoint_follows_node_free_slots`
- `test_cooling_subscription_is_not_used_and_falls_to_next`
- `test_closed_team_never_spawns_external_models`
- `test_idle_swarm_members_are_reaped_but_waiting_roles_keep_theirs`
- `test_budget_stops_adding_but_not_running_one`
- `test_split_dispatches_only_ready_children_then_integrates_parent`
- `test_split_limits_depth_count_size_and_swarm_off`
- `test_blocked_child_is_reported_as_wait_reason`
- `test_fanout_picks_one_by_checks_and_drops_the_rest_with_reason`
- `test_fanout_uses_review_role_verdict_when_several_pass`
- `test_fanout_ignored_when_swarm_off_and_capped_by_budget`
- `test_handoff_passes_text_to_next_role_and_stops_runaway`
- `test_handoff_chain_length_limit`
- `test_state_survives_restart_from_teams_json`
- `test_worker_tools_only_for_swarm_on_team_workers`

### backend/tests/test_commander_team_t2b.py

目的: Nexarch の AI チーム T2b（チームの前提・会話のリセット・確認のコマンドの自動実行と自動の再挑戦）の試験。 目的: 「合否はコードが確かめる・タスクごとに新しい会話・チームの前提を毎回渡す・落ちたら自動で直させる」を守る。 - brief が送り込みの文面の先頭へ付く・リセットのコマンドが CLI ごとに正しく、オフなら送らず、CLI 不明なら飛ばす。 - checks の検証（個数・長さ・制御文字）。 - 実行は本物の小さなコマンド（passed/failed/timeout）。shell を使わない（&& が効かない）・環境変数は最小限・ 作業フォルダが分からない／許可の外なら実行せず error。 - 落ちたら 2 回まで自動で再送（リセットしない）、3 回目も落ちたら blocked と通知。監査ログにはコマンドと終了コードだけ。 根拠: 利用者の方針（2026-11-27）「勝手に完成している状態を目指して欲しい。ユーザーの負担はない形」と docs/PLAN-nexarch-team.md（検証できる完了報告・落ちたら自動で直させる）。 Terminal は FakeManager（tmux は使わない）。隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_brief_is_prefixed_and_empty_brief_is_not`
- `test_brief_validation`
- `test_reset_command_per_cli_then_wait_then_body`
- `test_reset_off_and_unknown_cli_do_not_send_reset`
- `test_checks_validation`
- `test_checks_accept_working_folder` — 目的: 確認のコマンドに作業フォルダ（作業場所の中の相対パス）を指定できること（brief E・2026-11-28）。
- `test_passed_keeps_review_and_records_results`
- `test_failed_runs_stop_at_first_failure_and_keep_output_tail`
- `test_output_tail_is_limited_to_2000`
- `test_timeout_is_failed`
- `test_no_shell`
- `test_minimal_env`
- `test_runs_in_the_assignee_workdir`
- `test_unknown_or_forbidden_workdir_is_error_and_nothing_runs`
- `test_missing_executable_is_failed_not_crash`
- `test_task_without_checks_is_as_before`
- `test_failure_retries_twice_then_blocks_and_notifies`
- `test_blocked_notification_respects_team_notify_off`
- `test_manual_dispatch_resets_attempts_and_result`
- `test_stale_result_is_dropped_when_task_left_review`
- `test_watch_auto_collect_runs_checks`
- `test_watch_does_not_pick_old_report_after_retry_marker`
- `test_audit_has_commands_and_exit_codes_but_no_output`
- `test_check_output_does_not_fill_memory` — 確認のコマンドが大量に出力しても、出力は一時ファイルへ書いて最後だけ読む（backend のメモリを膨らませない）。

### backend/tests/test_commander_team_t3a.py

目的: Nexarch の AI チーム T3a（ヘッドレスの担い手・上限の方針・同時並列と配り手・チームの作業場所）の試験。 目的: 利用者（2026-11-27）の要望を仕組みで守る。 - 「勝手に完成している状態を目指して」: ヘッドレスの実行が報告を板へ取り込み、確認・再挑戦へつながり、待ちのタスクを配り手が自動で割り当てる。 - 「チームがトークンが尽きて止まった場合、作業内容を引き継いで自動でルーターが別の CLI を開くか、待つかを設定で選択できるように」: on_limit = handoff（前の報告・進み具合・git の変更を本文に付けて別の担い手へ。同じ担い手は選ばない。候補の既定の順）／ wait（回復の時刻まで待って同じ担当で再実行。読めなければ 30 分）。実際にやった担い手を runs に残す。 - 「同時並列処理の場合はどうするのか」: 同時の上限・担い手ごとに 1 つ・担当ファイルの重なりで待つ・ローカルの上限。 根拠: 利用者の要望（2026-11-27）と docs/PLAN-nexarch-team.md T3。 codex のサンドボックス（bwrap）がこの機械で使えない問題（Ubuntu の apparmor_restrict_unprivileged_userns=1。2026-11-27 実機で 書き込みも shell も全部 failed なのに終了コード 0 で「完了」）: 使えるかを一度だけ調べて覚え、使えなければ danger-full-access＋印、 codex_without_sandbox=false なら止める。codex の `status: failed` の item を失敗として数え、書き込みが全部失敗した実行は 未検証・review へ進めず、同じ担い手で 1 回再挑戦 → 続けて同じなら引き継ぎの方針へ。実際の codex の出力の形を試験に使う。 CLI は本物を呼ばない。`accounts.executable_path` を小さな偽の実行ファイル（stream-json・codex の json・opencode の json を出す script） へ差し替える。Terminal は FakeManager（tmux は使わない）。隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_create_team_makes_workdir_and_defaults`
- `test_workdir_is_recreated_when_missing`
- `test_headless_member_validation_and_id_kept`
- `test_update_team_policy_validation`
- `test_fallback_order_saved_and_pruned_when_member_removed`
- `test_claude_argv_and_account_env`
- `test_codex_argv_and_account_env`
- `test_opencode_argv_uses_provider_config`
- `test_missing_executable_blocks_without_retry`
- `test_claude_run_reports_progress_usage_and_runs`
- `test_brief_is_in_prompt_each_run`
- `test_codex_run_takes_report_from_last_message_file`
- `test_opencode_run`
- `test_no_report_makes_unverified_report`
- `test_secrets_not_logged_and_env_is_minimal`
- `test_audit_log_has_no_body`
- `test_failed_run_retries_twice_then_blocks_with_notification`
- `test_checks_failure_reruns_headless_then_blocks`
- `test_checks_pass_in_team_workdir`
- `test_stop_kills_running_process`
- `test_recover_interrupted_marks_and_waits_for_dispatcher`
- `test_interrupted_worktree_task_note_tells_to_continue_from_changes` — 目的: 再起動で中断された担い手の仕事を配り直すとき、worktree の変更がそのまま残っていることを
- `test_worker_tools_mcp_launch_args` — 目的: 担い手（claude・codex・opencode）に ControlDeck の MCP を渡す引数が正しいこと（brief C・2026-11-28）。
- `test_start_run_passes_tools_mcp_bound_to_owner_and_run` — 目的: 担い手の MCP が「チームを作った利用者」の権限で・チームと仕事に結びつく短命 token で渡ること。
- `test_local_only_blocks_non_local_workers` — 目的: 閉じたチーム（local_only・既定切）では、ローカル LLM 以外の担い手・外部のモデルを断ること。
- `test_limit_detection_and_reset_time`
- `test_stream_state_tolerates_garbage_and_each_cli`
- `test_candidates_default_order_never_same_member`
- `test_handoff_to_other_cli_carries_work_and_git`
- `test_handoff_skips_busy_and_members_that_already_limited`
- `test_handoff_waits_when_candidates_busy`
- `test_wait_policy_headless_waits_until_reset_then_reruns_same_member`
- `test_wait_policy_unknown_reset_waits_30_minutes`
- `test_codex_limit_reads_relative_reset`
- `test_opencode_rate_limit_json_error_is_limit`
- `test_console_limit_wait_leaves_to_auto_resume`
- `test_console_limit_handoff_to_headless`
- `test_handoff_to_console_injects_handoff_text`
- `test_max_parallel_limits_and_board_counts`
- `test_one_task_per_member`
- `test_overlapping_files_wait`
- `test_local_parallel_limit`
- `test_unassigned_task_goes_to_first_free_member_in_fallback_order`
- `test_auto_run_off_does_not_start`
- `test_finishing_a_task_starts_the_next_waiting_one`
- `test_console_task_auto_dispatched_when_ready`
- `test_watch_ignores_headless_tasks`
- `test_api_policy_run_and_stop`
- `test_stream_state_codex_counts_failed_ops_and_fills_progress`
- `test_claude_and_codex_run_in_the_box_and_are_marked` — Claude・Codex は常に箱で動く（2026-11-30）。箱を切る設定は無い。run と一覧に「箱」の印が付く。
- `test_box_unavailable_stops_with_launch_error` — podman が無ければ箱の外では動かさない（逃げ道を作らない）。
- `test_all_writes_failed_retries_same_member_once_then_hands_off`
- `test_all_writes_failed_does_not_reach_review_and_report_is_unverified`
- `test_all_writes_failed_single_member_blocks`

### backend/tests/test_commander_team_t3b.py

目的: Nexarch の AI チーム T3b（チームリーダー・役割・プライマリ／セカンダリ・モデルと考えるレベル）の試験。 目的: 利用者（2026-11-27）の要望を仕組みで守る。 - 「チームはチームリーダーが自動で作成して欲しい。ロールの設定をできるようにして、それに基づいて必要数を呼び出すイメージ」: 目標からチームリーダーが JSON の計画を返し、brief・役割の数・タスクが板に入る（形が違えば 1 回だけ再実行・だめなら止めて通知・ 役割の名前の外は捨てる・数は 1〜4 に丸める・確認のコマンドは許す形だけ）。役割の数まで担い手を呼び出す。 - 「プライマリとセカンダリー。期限切れでセカンダリに移行しても回復後にはプライマリに戻れると良い」: 上限で止まったらセカンダリへ移り、回復の時刻の後の次のタスクからプライマリへ戻る（走っているタスクは止めない）。 - 「トークンが尽きた場合、プライマリ（引き継ぎ先）の設定が無い場合は止まるが、そのコンソールの設定を押すと引き継ぎ先を選べる」: chain が尽きたら止まる（blocked・no_handoff）＋通知、引き継ぎ先を選ぶ API で再開し、チェックでセカンダリに足す。 - 「チームリーダーを任命する感じで」「既定のチームリーダー設定ができると良い」: チームのチームリーダー・既定のチームリーダーと既定の役割の写し。 - 「設定はコンソールとモデルを個別に設定できること。モデルは自動でリストアップし、考えるレベルも選べるように」: モデルの一覧（claude 固定・codex の models_cache・opencode のゲートウェイ）。鍵のファイル（auth.json）は読まない。 model・effort を headless と console の引数へ渡し、不正な値（引数の取り違えになるもの）は断る。 根拠: 利用者の要望（2026-11-27）と docs/PLAN-nexarch-team.md T3。CLI は本物を呼ばない（T3a の試験と同じ偽の実行ファイル）。 隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_models_claude_fixed_aliases_and_efforts`
- `test_models_codex_reads_cache_only_never_key_files`
- `test_models_codex_unreadable_gives_empty_list_with_free_input`
- `test_models_opencode_lists_gateway_and_connection_default`
- `test_models_result_cached_five_minutes`
- `test_models_api`
- `test_role_choices_groups_and_endpoints` — 目的: 役割の設定で「モデル」を 1 つの選択肢から選べるようにする（B。2026-11-28 利用者
- `test_role_choices_zen_without_key_not_listed` — Zen の鍵が無いときは opencode（Zen）の group を出さない（起動できないものを選ばせない）。
- `test_role_choices_api`
- `test_claude_argv_gets_model_and_effort_only_when_set`
- `test_codex_argv_gets_model_and_reasoning_effort`
- `test_opencode_argv_model_and_variant`
- `test_endpoint_rejects_unsafe_model`
- `test_endpoint_accepts_listed_and_free_values`
- `test_headless_member_keeps_model_and_validates`
- `test_console_command_gets_model_and_effort`
- `test_new_team_gets_default_roles_and_leader_copy`
- `test_set_roles_validation`
- `test_task_role_validated_and_dropped_with_role`
- `test_dispatcher_calls_up_to_role_count_and_makes_auto_members`
- `test_run_passes_model_and_effort_from_role`
- `test_role_without_endpoints_uses_legacy_pool`
- `test_console_endpoint_opens_nexarch_console_in_team_workdir`
- `test_limit_moves_to_secondary_and_returns_to_primary_after_recovery`
- `test_running_task_is_not_interrupted_when_primary_recovers`
- `test_chain_exhausted_blocks_with_notification_then_choose_handoff`
- `test_choose_handoff_without_adding_and_rejects_running`
- `test_wait_policy_keeps_same_endpoint`
- `test_explicit_fallback_used_after_chain`
- `test_leader_resolution_team_then_default_then_installed`
- `test_api_roles_leader_auto_handoff_and_defaults`
- `test_api_consoles_accept_model_and_effort`
- `test_team_root_validation`
- `test_team_root_creates_named_folder_with_manifest`
- `test_without_team_root_uses_codedev_as_before`
- `test_vanished_team_root_falls_back_to_codedev`
- `test_assistant_team_uses_given_workdir_as_is`
- `test_api_team_root_and_assistant_create`

### backend/tests/test_commander_team_t3c.py

目的: Nexarch の AI チーム T3c（一文で頼む → チームリーダーが MCP で調べ・計画し・振り分け・評価・統合・試験する）の試験。 目的: 利用者（2026-11-27）の要望を仕組みで守る。 - 「一文リーダーに依頼したら、調査・計画・振り分け・個別の実装と評価・統合して評価・試験する。Opus が Haiku・Sonnet を使う流れを模倣。 ただし LLM は横断的に（司令塔も Claude・Codex・OpenRouter・OpenCode・ローカル LLM）」: - MCP サーバー nexarch_team の道具ごと: token の縛り（チーム・実行の番号・期限）・別チームを触れない・入力の検証と上限。 - 計画の保存（確認のコマンドは T2b の許す形だけ）・段（tier）→役割→担い手の自動の振り分け（上限なら secondary・担い手が無ければ チームリーダー自身）・worktree＋ブランチ・統合（merge）と競合・待つ（上限つき）・差分の上限・質問と autonomy。 - チームリーダーの実行: 起動の引数（claude・codex・opencode の MCP の渡し方。token を argv に出さない）・finish 無しの再開（最大 3）・ 上限で secondary が team_status から再開・落ちたら 1 回だけ再開・web_research=false で research(web) を断る・AI アシスタントの道具。 - 通しの試験: 偽のチームリーダー（試験の中の script。実際に stdio の橋渡し→HTTP の口→道具を呼ぶ）が、依頼→計画→explore→ implement 2 つ並列→review→integrate→checks→finish まで回し、結果と変更ファイルが板に残る。 根拠: 利用者の要望（2026-11-27）と docs/PLAN-nexarch-team.md T3c。CLI は本物を呼ばない（T3a の試験と同じ偽の実行ファイル）。 隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_new_team_has_four_tiers_and_leader_fallback_for_unassigned`
- `test_update_team_validates_t3c_settings`
- `test_token_binds_team_run_number_and_expiry`
- `test_http_door_needs_token_and_loopback`
- `test_write_plan_validates_and_keeps_status`
- `test_delegate_picks_endpoint_from_tier_and_falls_back_to_secondary_on_limit`
- `test_delegate_without_endpoint_uses_leader_itself_and_validates`
- `test_delegate_item_respects_depends_on_and_redo_needs_note`
- `test_worktree_per_implement_task_readonly_for_explore_and_merge`
- `test_integrate_conflict_is_reported_then_redo_merges_team_branch`
- `test_integrate_refuses_unfinished_or_failed_checks_and_non_write_tiers`
- `test_non_git_workdir_with_git_init_false_has_no_worktree`
- `test_git_init_creates_repo_in_plain_folder_and_fast_forwards_at_end`
- `test_worktreeinclude_copies_untracked_files`
- `test_wait_returns_progress_when_unfinished_and_limits_arguments`
- `test_read_result_diff_is_capped_and_other_team_run_is_invisible`
- `test_run_checks_in_worktree_and_team`
- `test_research_code_is_bounded_and_web_can_be_refused`
- `test_ask_user_autonomy_high_decides_without_asking_unless_required`
- `test_ask_user_waits_for_answer_in_ask_mode`
- `test_report_and_finish_validation`
- `test_team_status_is_enough_to_resume`
- `test_launch_args_pass_mcp_without_token_in_argv`
- `test_readonly_launch_for_explore_and_review`
- `test_leader_without_finish_is_resumed_up_to_three_times_then_stops`
- `test_leader_crash_is_retried_once_with_same_endpoint`
- `test_leader_limit_moves_to_secondary_which_resumes_from_team_status`
- `test_leader_all_endpoints_limited_fails_and_notifies`
- `test_leader_start_validation_and_double_run`
- `test_startup_auto_resume_of_interrupted_leader` — 目的: ControlDeck の再起動で中断されたチームリーダーを、自動で続きから再開すること（brief D）。
- `test_leader_launch_error_fails_with_reason`
- `test_tool_descriptions_match_actual_behavior` — 目的: チームリーダーの道具の説明が、実際の動きと合うことを守る。
- `test_local_only_blocks_web_research_and_leader_endpoints` — 目的: 閉じたチーム（local_only・既定切）で、チームリーダーの Web の調査を断ることと、
- `test_through_fake_leader_runs_whole_flow`
- `test_resume_does_not_grow_the_request` — 目的: 再開（手動・再起動の後の自動）を何度繰り返しても、依頼の本文・依頼の履歴・時系列の「依頼」が増えないこと。
- `test_api_leader_land_answer_resume_and_settings`
- `test_assistant_tools_create_team_in_conversation_workdir` — 目的: 会話からチームへの口（CT1・2026-11-29）。アシスタントは依頼書の下書きを作り（走らせない）、利用者が確かめて
- `test_planned_update_restarts_do_not_count_toward_the_auto_resume_cap` — 目的: 本体の更新（計画どおり）の再起動は、自動の再開の上限（当時 30 分に 2 回・今は 1 時間に 6 回）に数えない。
- `test_nexarch_toggle_note_names_only_real_tools` — 目的: ＋の Nexarch のトグル（code_team）で OpenCode に付ける指示が、実在するアシスタントの道具だけを名指すこと。
- `test_conversation_of_finds_the_chat_server_turn` — 目的: AI アシスタントの会話の OpenCode（常駐サーバー・鍵の主体 opencode:chat-<サーバーの番号>）から、
- `test_team_repo_excludes_generated_files` — 目的: チームの作業場所では、試験・道具が作る生成物（__pycache__・*.pyc・.pytest_cache など）を git の除外に入れ、

### backend/tests/test_commander_team_watch.py

目的: Nexarch の AI チームの見張り・通知・検証できる報告（T2a。commander/team_watch.py・teams.py）の試験。 目的: 「作業中のタスクの担当が入力待ちに戻ったら報告を自動で取り込む／報告なしで止まったら印を付ける／ 上限で止まったら印を付ける／閉じたら記録する」を、コード（LLM なし）が 1 回だけ・正しい順に行うこと、 通知が同じ出来事で重ならずチームごとに切れること、5 行（確認つき）・古い 4 行の報告を読めて、確認の無い 報告に「未検証」が付くことを守る。 根拠: 利用者「ローカル LLM・Claude・Codex・OpenRouter・OpenCode Go を横断で協調して開発を進めたい」と docs/PLAN-nexarch-team.md の「設計へ取り込むこと」1（検証できる完了報告）・6（通知）・段 T2。 実際の通知先へは送らず、`team_watch.send` を差し替える。Terminal は FakeManager（tmux は使わない）。

- `test_parse_five_line_and_legacy_four_line_report`
- `test_unverified_judgement`
- `test_unverified_in_list_and_manual_report_verify`
- `test_waiting_with_report_is_collected_and_notified_once`
- `test_old_report_before_dispatch_marker_is_not_picked`
- `test_stalled_once_then_cleared_when_working_returns`
- `test_grace_after_dispatch`
- `test_limited_marks_and_notifies_once`
- `test_console_closed_recorded_once`
- `test_capture_once_per_assignee`
- `test_notify_toggle_per_team`
- `test_run_once_sends_through_notification_channels` — send は有効な通知先すべてへ send_notification で送る（宛先の取得と送信の呼び出し）。

### backend/tests/test_commander_team_zen.py

目的: AI チームの担い手に OpenCode（Zen・Go）のモデル（GLM-5.3 など）を使える、の試験。 目的: 2026-11-28 に本番の Nexarch で、チームの実装の担い手に OpenCode の GLM を当てようとしたら、選択肢に出ず、 起動も常に `controldeck/<モデル>`（ゲートウェイ）なので動かせないと分かった（利用者「ローカル LLM と OpenCode の GLM と OpenRouter の DS を使って良い」）。次を守る: - Zen の鍵があればモデルの一覧に Zen のモデルが出る（無ければ出ない）。 - 担い手が Zen のモデルなら `--model opencode-go/...` で起動し、設定のモデルはゲートウェイの既定のまま。 - 鍵は argv に出ない。箱なら 0600 の --env-file（後片付けで消える）、ホストなら子の環境変数。 - 鍵が無ければ起動の前に断る。コンソール（TUI）では断る。 根拠: 箱の作業場の Zen の渡し方（maintenance/sandbox.py の zen_env_file）と同じ形。既存の試験（t3a）は _opencode_launch を偽物に置き換えていて、ここは見ていない（docs/test-catalog.md で確認）。

- `test_zen_model_runs_with_its_own_model_and_key_outside_argv`
- `test_gateway_model_is_unchanged`
- `test_zen_without_key_is_refused_before_launch`
- `test_zen_models_listed_only_with_a_key`
- `test_console_refuses_zen_model`
- `test_zen_and_cloud_members_do_not_take_the_local_slot` — GLM（Zen・Go）や OpenRouter のモデルの担い手は、ローカル LLM の同時の数（GPU を共有）に数えない。
- `test_leader_sees_live_progress_and_wait_reason` — チームリーダーの wait・read_result が、走っている仕事の今の進み具合と、待ちの理由を返す。
- `test_local_slot_is_counted_across_teams` — ローカル LLM の担い手は、ほかのチームで走っている分も数える（GPU は 1 枚）。

### backend/tests/test_commander_teams.py

目的: Nexarch の AI チーム（app/commander/teams.py・/commander/teams API）の試験。 目的: 「タスク板（ControlDeck が正本）＋担当のコンソールへの構造化した送り込み＋画面の 「完了報告:」の取り込み」を守る。保存（0600・壊れた JSON）・検証・メンバーは Nexarch の コンソールだけ・リーダー 1 人・担当ファイルの重なりの警告・dispatch の文面と断り・collect の正規表現・ 手入力の報告・監査ログ・権限。 根拠: 利用者の依頼（2026-11-27）「AI チームを作りたい。情報の橋渡し、リーダーはローカル LLM も フロンティアも自由に。使いやすい形で」と docs/PLAN-nexarch-team.md の T1。弱いモデルでも動くよう 状態の判断と取り込みは LLM でなくコードが持つので、文面の固定と正規表現を機械的に確かめる。 Terminal は FakeManager で置き換える（tmux は使わない）。

- `test_requires_login`
- `test_storage_mode_and_broken_json`
- `test_storage_keeps_backup_and_recovers_from_corruption` — 目的: チームの板（teams.json）が壊れても、前の 1 世代（teams.json.bak）から復元できること。
- `test_team_owner_user_id_and_local_only_setting` — 目的: チームに作成した利用者（owner_user_id）を確実に残すことと、閉じたチーム（local_only）の設定。
- `test_name_and_text_validation`
- `test_members_only_consoles_one_leader_and_role_marks`
- `test_overlap_warnings`
- `test_dispatch_text_transitions_and_refusals`
- `test_collect_parses_last_block_and_ignores_template`
- `test_manual_report_review_and_report_ready`
- `test_history_is_capped`
- `test_audit_log`
- `test_team_list_summary_and_etag_304` — 目的: チーム一覧が ETag で 304 を返すことと、?summary=true が必要な項目だけを返すこと。

### backend/tests/test_commander_usage.py

目的: Nexarch の 5 時間・週の使用率と回復の時刻（C4 の一部）の試験。 目的: Claude は statusline（Claude Code が渡す rate_limits）、Codex は sessions の記録の rate_limits から、 アカウントごとに使用率と回復の時刻を出す。ログインの鍵は読まない。回復を過ぎた窓は 0 と見なす。 根拠: 2026-11-27 利用者「5 時間制限と週間制限の利用率とリセットまでの時間を追加して」。形は実機 （Claude Code 2.1.332 の statusline の説明・Codex 0.172.0 の rollout）。既存の試験に同じ観点は無い。

- `test_statusline_script_writes_only_limits_and_prints_summary` — statusline のコマンド: 使用率と回復の時刻と model だけを 0600 で書き、短い 1 行を出す。
- `test_claude_settings_file_points_the_statusline_at_the_account_file` — --settings のファイルは statusline と API キーを使わない設定だけで、書き出し先はアカウントごと。
- `test_claude_usage_reads_and_expires_windows`
- `test_codex_usage_from_session_records` — Codex は sessions の最新の rollout の最後の rate_limits（primary=5 時間・secondary=週）。
- `test_account_statusline_toggle_keeps_other_settings_and_never_overwrites` — アカウントの Claude の settings.json に使用率の statusline を足す・外す。ほかの設定は残し、利用者の別の
- `test_claude_context_includes_cache_only_once` — Claude Code のコンテキストは現在の入力とキャッシュを使う。累積は使わない。

### backend/tests/test_commander_workdir.py

目的: Nexarch の作業フォルダの選択（app/commander/workdir.py・/commander/workdir/* API）の試験。 目的: コンソールの作業フォルダに選べるのは commander.workdir_roots（既定 /data1tb・/data2tb）の 中だけで、ルートの外・シンボリックリンクで外へ出る道・ControlDeck の data_dir の中・ files の拒否の場所は、一覧にも出さず、作らせず、コンソールも開かせないこと。 一覧はディレクトリだけ（ファイルは返さない）。 根拠: 利用者の指定（2026-11-27）「作業フォルダのルートは /data1tb, /data2tb として他は不要」。 AGENTS.md の「パスは必ず検証（symlink 脱出防止）」「秘密・DB を見せない」。 files.allowed_roots は Files 画面など他の画面の決まりなので変えず、Nexarch 専用の設定にした。

- `test_roots_only_existing`
- `test_list_directories_only_with_hidden_mark`
- `test_outside_root_is_refused`
- `test_symlink_escape_is_refused_and_hidden`
- `test_data_dir_and_denied_places_are_refused`
- `test_make_directory_audited_and_conflict`
- `test_resolve_path_accepts_files_inside_roots_and_blocks_escape` — 目的: 資料の受け渡し（brief E・2026-11-28）でファイルも選べるように、検証つきで実体のパスを返すこと。
- `test_create_consoles_validates_with_workdir_roots`
- `test_opencode_opens_nexarch_workdir_outside_files_roots` — Nexarch の作業フォルダ（files の許可ルートの外でも）で OpenCode を開ける。検証済みの実体のパスを渡す。
- `test_tui_command_validated_project_must_be_a_real_absolute_dir` — tui_command の validated_project は実体の絶対パスだけ（リンク・相対は断る）。

### backend/tests/test_compaction.py

目的: Automatic compaction: the threshold rule, the AI assistant's folding, and the Models flags.

- `test_threshold_follows_the_window`
- `test_frontend_uses_the_same_bands`
- `test_window_divides_fixed_slots`
- `test_long_conversation_is_folded_into_a_summary`
- `test_short_conversation_or_unknown_window_is_left_alone`
- `test_a_failed_summary_keeps_the_conversation`
- `test_next_turn_resumes_from_the_stored_summary`
- `test_only_llama_can_coexist_and_ollama_is_gone`
- `test_history_bigger_than_the_window_is_summarized_in_pieces` — A conversation carried over from a wider model: no part of it is cut out.

### backend/tests/test_companion.py

目的: コンパニオン機器（M5Stack StopWatch）の口: app/companion/*。 目的: - 組み付け: 6 桁の番号は 1 回・10 分だけ。番号の誤りが続くと全体で止まる（総当たりの防止）。鍵は 1 度だけ返し、DB には sha256 だけ。 - 鍵の範囲: 機器の鍵は /companion/device/* だけ。通常の API（会話の一覧・設定・ファイル・端末）には通らない。期限切れ・取り消しは 401。 - 話す: 録音 → 文字 → アシスタント → 返事と読み上げの区切り。機器の会話は機器ごとで、秘密の印が付いた会話は機器へ返さない。 - 守り: 機器の会話はアシスタントの会話の本体を使い、行き先はローカルだけ（offline.local_target を通る）。 - 状態: ホームの要約を再利用した小さな要約（要対応の数・実行中の仕事・最後の返事）。 評価: 上の各点を API で確かめる（ASR・LLM・TTS は模擬。実機・実モデルは PR に記録）。 対象: route:ui-api-companion, route:companion-device, file:backend/app/companion/service.py, file:backend/app/companion/talk.py 根拠: 2026-12-05 利用者「ControlDeck のコンパニオンを作って M5 StopWatch に入れたい」。機器は LAN の外に持ち出せる小さな端末で、 鍵が盗まれても被害を会話と音声に閉じ、取り消せることが要る。

- `test_pairing_code_is_six_digits_once_and_key_is_hashed`
- `test_expired_code_is_refused`
- `test_wrong_codes_lock_pairing_for_everyone`
- `test_device_key_cannot_use_normal_api`
- `test_revoked_and_expired_keys_are_refused`
- `test_revoke_and_pairing_need_csrf_header`
- `test_talk_runs_asr_assistant_and_returns_speech_chunks`
- `test_other_device_cannot_fetch_speech`
- `test_wav_and_raw_pcm_are_accepted_and_bad_recordings_refused`
- `test_confidential_conversation_is_continued_on_the_device_but_stays_local` — 利用者 2026-12-05「ウォッチコンパニオンは秘密情報を渡していい」: 秘密の印が付いた会話も機器へ返し、続ける。行き先はローカルのまま。
- `test_history_is_the_same_conversation_as_the_assistant_screen` — 機器の会話はアシスタントの画面と同じ会話（2026-12-05 利用者「AIアシスタントと同等の機能」）。画面で足した発言も履歴に出る。
- `test_split_sentences_and_clean_reply`
- `test_status_works_without_tts`
- `test_publish_firmware_validates_and_is_admin_only`
- `test_device_sees_newer_firmware_downloads_it_and_manual_update_sets_force`
- `test_update_request_needs_a_published_firmware`
- `test_version_compare`
- `test_device_diag_is_stored_filtered_and_read_by_one_function`
- `test_screenshot_request_flow_is_admin_only_and_unrequested_upload_refused`
- `test_diag_rejects_path_like_device_ids`
- `test_approval_is_not_run_without_the_owner_saying_yes` — 承認の要る操作は、機器の「はい」「ボタン」が無ければ実行されない。聞き違い（はい以外の文）も承認にしない。
- `test_device_button_approves_or_rejects_and_stale_ids_are_refused`
- `test_yes_no_words_are_exact`
- `test_long_job_is_accepted_then_finishes_in_background_and_shows_unread` — 40 秒で終わらない仕事は「受け付けました」で返し（時計は 65 秒で切れる）、終わったら履歴と status の印に出る。
- `test_apps_import_splashbox` — SplashBox（水とおもちゃの箱）も ChaosWatch と同じ形（<id>-launcher.bin と manifest.json）で取り込めて、機器の目録に出る。
- `test_apps_import_catalog_and_device_download`
- `test_apps_import_rejects_unlisted_and_mismatch`
- `test_apps_import_manifest_file_name`
- `test_apps_need_device_key_and_admin`
- `test_publish_kind_is_separate_and_old_default_unchanged`
- `test_diag_keeps_launcher_keys`
- `test_apps_per_board_catalog_and_download` — 機種ごとの目録: CoreS3 のランチャーには CoreS3 用の bin があるアプリだけを出し、bin も機種ごとに配る。
- `test_apps_old_manifest_and_old_registration_still_work` — 古い形の manifest（boards なし・今の ChaosWatch v0.3.0）は StopWatch 用だけを取り込み、CoreS3 には何も出さない。
- `test_apps_per_board_mismatch_registers_nothing` — 機種のどれか 1 つでも sha256 が合わなければ、どの機種も登録しない（片方だけ新しい版になるのを防ぐ）。
- `test_apps_table_matches_firmware_stems` — 目録の表（apps.APPS）のアプリは、置き場の表（firmware.STEMS）にも必ずある。
- `test_app_data_full_head_and_range` — 素材は全体・HEAD・Range（a-b・a-・-n）で取れ、常に Content-Length があり、範囲外は 416。
- `test_app_data_refuses_escapes_unknown_and_missing` — `..`・絶対パス・外へ向く symlink・ディレクトリは配らない。知らない app・無いファイルは 404。
- `test_app_data_needs_device_key_and_is_audited_sparsely` — 鍵なし・不正な鍵は 401。監査は同じ機器・同じアプリで 1 回だけ（毎ファイルは残さない）。
- `test_app_data_zip_import_replaces_and_rejects_slip` — 管理者が zip を入れると置き場が丸ごと入れ替わる。zip slip・symlink・壊れた zip は 422 で何も変えない。管理者以外は不可。
- `test_chaoshead_is_in_catalog_per_board` — ChaosHead は目録（表）に入り、機種ごとの bin が登録されると StopWatch・CoreS3 の目録に出る。
- `test_karaage_is_in_catalog_per_board` — 唐揚げダンジョンは目録（表）に入り、機種ごとの bin が登録されると StopWatch・CoreS3 の目録に出る。
- `test_apps_catalog_carries_icon_and_color_only_when_valid` — manifest の icon・color は、形が合うものだけ目録に付く（合わない値は捨てて取り込みは続く・無ければ鍵ごと出さない）。
- `test_apps_catalog_carries_stack_and_save_only_when_valid` — manifest の stack・save は、形が合うものだけ目録の apps[] に付く（合わない値は捨てて取り込みは続く・無ければ鍵ごと出さない）。
- `test_apps_catalog_query_imports_new_release` — 機器が目録を問い合わせたら、新しい Release を取り込んで同じ問い合わせで返す（2026-12-07 利用者の指定）。
- `test_apps_catalog_reports_updating_while_importing` — 取り込みが WAIT を越えたら updating=true・retry_after・update（id と版）を返し、問い合わせ直しで仕事を増やさない。終われば false。
- `test_apps_catalog_not_updating_when_no_new_version` — 確認だけで新しい版が無ければ、WAIT の内に済んで updating=false（待たされない）。
- `test_apps_catalog_import_failure_clears_updating` — 取り込みが失敗したら updating=false に戻り、失敗は監査に残る。
- `test_apps_updating_time_limits` — 上限時間: 1 段階が UPDATE_MAX_SECONDS を越えたら updating=false を返す（仕事は続く）。
- `test_launcher_self_update_endpoints` — ランチャー自身の更新口: 登録→目録→像（HEAD・Range）→別の機種→未登録 404→鍵なし 401。
- `test_data_index_format_etag_and_head` — 目録は見出し・並び（パスのバイト順）・crc32・rev・root の形で返り、ETag と 304、HEAD が使える。
- `test_data_index_rebuilds_on_import_and_when_data_is_newer` — 入れ替え（PUT）で目録が作り直され、置き場が目録より新しいときも作り直す。目録は置き場の外に置く。
- `test_data_index_skips_suspicious_paths` — 空白・改行・制御文字を含む名前と symlink は目録に載せない（1 行 3 項目の形を壊さない）。
- `test_data_index_default_root_missing_auth_and_rate_limit` — root の既定は /apps/<id>/data（chaoshead は /）。素材の無い・知らない・device でないアプリは 404。鍵なしは 401/403。毎分の上限を超えると 429 と Retry-After。
- `test_data_index_last_lists_only_existing_in_order` — 見出しの last= は表（sd_last）の並びのまま、置き場に実在する物だけ。無ければ last=（空）。本文の並びは昇順のまま。
- `test_paired_import_puts_bin_and_data_together` — data 付きの Release は、素材の root の項目だけを置き場へ入れ（apps/・INSTALL.txt は除く）、目録を作り直し、bin も公開する。
- `test_same_version_new_board_requires_known_installed_zip`
- `test_paired_new_release_missing_other_board_keeps_shared_data`
- `test_paired_snapshot_failure_preserves_material`
- `test_paired_receipt_skips_legacy_zip_without_catalog_crc`
- `test_same_release_bin_repair_preserves_admin_data_override`
- `test_no_receipt_upgrade_preserves_existing_material_until_new_release`
- `test_paired_import_rejects_mismatch_and_changes_nothing` — sha256・files・bytes・manifest.json/manifest.bin の catalogCrc の不一致・zip slip は 422 で、置き場も bin も変わらず、一時の物が残らない。
- `test_paired_import_symlink_is_rejected` — 素材の zip に symlink があれば拒否する（既存の import_zip と同じ検査）。対象: file:backend/app/companion/appdata.py
- `test_paired_import_rolls_back_data_when_publish_fails` — bin の公開が失敗したら、置き場（と目録）を古い物へ戻す。
- `test_paired_import_restores_first_board_bin_when_second_publish_fails` — 2 機種目の公開が失敗したら、先に公開した機種の bin も前の物へ戻す（素材だけ戻して bin が新しいままの組を残さない）。
- `test_import_without_data_key_is_unchanged` — manifest に data が無いアプリは今までどおり bin だけ。素材は触らず、zip も取らない。

### backend/tests/test_companion_assistant_path.py

目的: コンパニオン機器の会話が、AI アシスタントの会話の本体（chat_persist._start_send → _run_chat_job）を通ること。 目的: - 機器で天気を聞くと、アシスタントと同じ Web 検索の道具（web_search）が配られ、呼ばれて使われる（「調べられない」と返らない）。 - 道具の表で狭めない・機器だけ緩めない: 渡る道具はアシスタントの自動の会話と同じ。ファイル・端末などはアシスタントの会話にも無い。 - 秘密の印の会話は、アシスタントと同じく Web の道具を渡さない（検索語に秘密の文が混ざる道そのものが無い）。 - 行き先は手元の LLM（offline.local_target）で、機器の発言もアシスタントの会話に保存される（画面で同じ会話が読める）。 評価: 模擬の LLM（道具を呼ぶ）・模擬の検索。実モデル・実検索は呼ばない。 対象: route:companion-device-api, route:companion-device-web, file:backend/app/companion/talk.py 根拠: 2026-12-05 利用者「時計で天気を聞くと『調べられない』と返る」「AIアシスタントと同等のきのうをもたせたい」。

- `test_weather_question_uses_the_assistant_web_search_and_is_saved_in_the_conversation`
- `test_secret_conversation_gets_no_web_tools_like_the_assistant` — 秘密の会話はアシスタントと同じく Web の道具を渡さない（機器だけ緩めない）。検索は 1 回も走らない。
- `test_secret_conversation_without_verified_model_is_not_sent`
- `test_watch_reply_drops_citation_marks_and_reference_list` — 時計では出典の印（[R1]・[K2] など）と末尾の参考文献・URL を表示も読み上げもしない（利用者 2026-12-05）。

### backend/tests/test_companion_model.py

目的: コンパニオン機器ごとの「使う LLM」: app/companion/llm.py と router の /device/models・/device/model。 目的: - 既定（空）は今までどおり手元の LLM の自動。選んだモデルはその機器だけに効き、ほかの機器・アシスタントの設定は変わらない。 - 選べるのは一覧にあるものだけ（なければ 422）。Claude の API・OpenCode（Zen）は一覧に入らない。空で既定へ戻る。 - 秘密の会話では、クラウドを選んでいても手元に落ち、返事に「手元のモデルで答えます」が付く（機器だけ緩めない）。 - 選んだモデルが使えない・途中で失敗したときも手元に落ちて一言付く。選択の変更は監査に残る。 - 画面（Cookie）からも持ち主が同じ検証で選べる。 評価: 模擬の一覧・模擬の会話の本体（行き先の記録）。実モデル・OpenRouter は呼ばない。 対象: route:companion-device-api, route:ui-api-companion, file:backend/app/companion/llm.py, file:backend/app/companion/talk.py 根拠: 2026-12-05 利用者「ウォッチで使う LLM を OpenRouter・ローカルなどから選べるように。設定はウォッチだけ。ControlDeck などは元の設定を維持」。

- `test_default_is_local_auto_and_list_excludes_claude_api_and_zen`
- `test_choice_applies_to_that_device_only`
- `test_unknown_model_is_422_and_nothing_changes`
- `test_secret_conversation_falls_back_to_local_with_a_note`
- `test_unusable_model_falls_back_with_a_note`
- `test_failure_while_answering_falls_back_to_local`
- `test_change_is_audited_and_screen_can_set_it`

### backend/tests/test_companion_noesis.py

目的: 目的: コンパニオン機器（M5 StopWatch）が Noesis のニュースと知識の地図を見る口（app/companion/news.py・kgmap.py と /api/v1/companion/device/news・kgmap）の試験。外へ通信しない（hub_route.read を偽物に差し替える）。 ①ニュースの一覧（分野をまたいで 1 枚目ずつ・見出し/出所/時刻/要約/記事 id）②Noesis が落ちているときは理由つきの 503（機器が画面に出せる detail） ③地図の PNG は 466×466 で、円の外は黒・隣の一覧が JSON で返る（id で呼び直せる）・名前でも引ける ④非公開の物・辺は描かない ⑤機器の鍵が無ければ 401 ⑥読み上げは区切りごとの生 PCM（X-Chunks）・読むだけ（POST は読むだけと決まった API だけ・confidential=false） 評価: 偽物のハブに届いた要求（メソッド・道・引数）と、返した PNG の寸法・画素・ヘッダを見る。実機・実 Noesis は PR に記録。 対象: file:backend/app/companion/news.py, file:backend/app/companion/kgmap.py, api:GET /companion/device/news, api:GET /companion/device/news/{article_id}/speech, api:GET /companion/device/kgmap, api:GET /companion/device/kgmap/neighbors 根拠: 2026-12-05 利用者「Noesis のニュースとか、地図とか見られない？」→「地図は知識の地図のこと」。機器は秘密の会話も可だが、Noesis の資料の区分は既存どおり（公開だけ）。

- `test_news_list_round_robins_fields_and_skips_cards_without_article_id`
- `test_news_when_noesis_is_down_returns_reason`
- `test_device_key_required`
- `test_kgmap_png_is_466_square_black_outside_circle_and_lists_neighbors`
- `test_kgmap_resolves_name_and_defaults_to_todays_prominent_thing`
- `test_kgmap_unknown_name_is_404_and_noesis_down_is_503`
- `test_kgmap_hides_nonpublic_center`
- `test_news_speech_returns_pcm_chunks`
- `test_render_handles_long_japanese_names_and_zero_neighbors`

### backend/tests/test_companion_registry.py

目的: 時計のアプリの登録簿（GitHub の URL で目録に足す・外す・自動で更新）: app/companion/registry.py・apps.py。 目的: - 登録できるのは souten-yd の repo だけ。URL の形・id・boards・sd_root・sd_last を厳しく検査し、重複・置き場の衝突は通さない。 - 「確かめる」（inspect）は登録簿を変えず、「登録」で足して最初の取り込みまで行う。解除は既定で置き場を残し、purge で消す。 - 今の表の 5 つ（companion の古い置き場名・chaoshead の sd_root/sd_last を含む）は初回に登録簿へ写り、値が変わらない。 - 登録済みのアプリは、最新 Release の版が違えば自動（目録の問い合わせ）と「今すぐ確かめる」で取り込まれる。 - M5OS の機種別 ELF は機器の鍵、型・サイズ・SHA・対象機種を確認し、従来の bin と相互に置き換えない。 根拠: 2026-12-10 利用者「GitHub の URL を登録すると、リリースを見て更新対処できないか」（登録範囲は souten-yd 内で合意）。 新しいアプリを足すたびに ControlDeck の PR と Release が要る（唐揚げダンジョンで #1043）のをなくす。 対象: route:companion-apps-github, file:backend/app/companion/registry.py, file:backend/app/companion/apps.py, file:backend/app/companion/elf_assets.py

- `test_parse_repo_accepts_only_owner_repo_forms`
- `test_parse_repo_rejects_everything_else`
- `test_manifest_field_checks`
- `test_first_load_migrates_the_five_builtin_apps_unchanged` — 登録簿が無い初回の読み込みで、今の 5 つが同じ値で写る（置き場・版・動きを変えない）。
- `test_registry_is_the_source_after_migration_and_a_broken_file_falls_back` — 移行の後は登録簿が正本（外した既定のアプリは再起動しても戻らない）。壊れたファイルは初期値で動き、上書きしない。
- `test_inspect_does_not_change_registry_and_register_imports` — 確かめる（inspect）は何も変えず、登録で足して最初の取り込みまで行い、機器の目録へ出る。監査が残る。
- `test_register_keeps_registration_when_first_import_fails` — 最初の取り込みが失敗（sha256 不一致）しても登録は残り、理由を返す・一覧に失敗の理由が出る。
- `test_register_rejects_other_owners_and_odd_urls_without_fetching` — souten-yd 以外・変な URL は GitHub へ取りに行く前に 422。
- `test_register_rejects_bad_manifests_and_collisions` — manifest の不正（id・boards・sd_root）と、id・置き場の衝突は登録しない。
- `test_register_takes_sd_root_and_sd_last_from_manifest` — manifest の sd_root・sd_last が登録簿に入り、素材の目録の規則（apps.sd_root/sd_last）へ効く。
- `test_registry_endpoints_need_admin` — 登録・確かめる・解除・今すぐ確かめるは管理者だけ（未ログインは 401/403）。目的: 目録を誰でも変えられない。根拠: 2026-12-10 依頼 6。
- `test_unregister_keeps_files_by_default_and_purge_removes` — 解除は目録から外すだけ（置き場の bin は残す）。purge なら bin・素材の置き場も消す。launcher・未登録は外せない。
- `test_registered_app_is_auto_imported_when_release_is_newer` — 登録したアプリも、目録の問い合わせ（apps.refresh）で最新 Release の版が違えば取り込まれ、確かめた時刻が残る。
- `test_check_now_imports_and_reports_per_app` — 「今すぐ確かめる」: 登録済み全部を見て、版が違うものだけ取り込み、失敗は理由つきで返して他を止めない。
- `test_m5os_registered_catalog_is_backward_compatible` — The actual legacy and M5OS device polling/download routes and real paired Bearer.
- `test_m5os_bad_release_leaves_both_legacy_and_elf_versions_intact`
- `test_elf_only_release_import_does_not_advertise_a_legacy_bin`
- `test_cores3_only_release_preserves_existing_watch_bin_without_offering_watch_elf` — CoreS3-only Companion updates must not offer a persistent update on StopWatch.
- `test_mixed_release_receipt_retries_and_skips_unavailable_kind`
- `test_receipt_repairs_equal_size_elf_corruption`

### backend/tests/test_companion_saves.py

目的: 機器（M5）のセーブの保管と同期の口: app/companion/saves.py。 目的: - 版の管理: base_rev が合えば rev+1、違えば 409（現在の rev・sha を返す）。同じ sha は何もしない。force は食い違いでも最新にする。 - 履歴: 直近 10 版だけ残し、古い束は消える。restore は前の版を新しい最新にし、前の最新は履歴に残る。 - 検査: 先頭 CDSV・ver=1・sha256 一致・64KB まで。app 名は [a-z0-9_-]{1,32}。パスは置き場の外へ出ない。 - 持ち主: 同じ持ち主の機器は同じセーブを見る。他の持ち主のセーブは機器にも画面にも見えない。 - 監査: companion.save.put・companion.save.restore を残す（no-op・409 は残さない）。 評価: API で確かめる（機器の鍵・ログインした持ち主）。 対象: api:PUT /api/v1/companion/device/saves/{app}, api:GET /api/v1/companion/device/saves, api:POST /api/v1/companion/saves/{app}/{rev}/restore, file:backend/app/companion/saves.py 根拠: 2026-12-12 利用者「セーブデータは SD や ControlDeck に送れるようにし、機器間で自動同期したい」。両方で遊んだときも 何も失わない（直近 10 版・画面から戻せる）ことと、他人のセーブに触れないことが要る。

- `test_put_conflict_noop_force_and_get`
- `test_keeps_only_last_ten_versions`
- `test_restore_makes_old_version_latest_and_keeps_previous`
- `test_bad_bundles_are_refused`
- `test_exactly_64kb_is_accepted`
- `test_bad_app_names_are_refused`
- `test_path_cannot_leave_the_store`
- `test_other_owner_cannot_see_saves`

### backend/tests/test_companion_usb.py

目的: USB でつないだ M5 の機器への設定の書き込み: app/companion/usb.py と /companion/usb*。 目的: - 家の Wi-Fi は 1 回だけ預かる。パスワードは暗号化してファイルに置き（平文で残さない・0600）、API は返さない。 - 書き込み: 番号なしで鍵を作り、ランチャーへ `prov {json}` で Wi-Fi・住所・鍵を送り、`prov test` の結果を利用者の言葉で返す。 - 予備（2 つめ）の Wi-Fi: 保存・暗号化・API で返さない（有無だけ）。prov に ssid2/pass2 を載せ、空で消す（"ssid2":""）。 一度も設定していなければキーを送らない（機器は今の値を保つ）。古いランチャー（返事に ssid2 が無い）でも登録は失敗にしない。 - 守り: ランチャーが答えない機器・別のプログラムが開いている口には書かない。書けなかったら作った鍵は取り消す。管理者だけ。 - つながらない理由の言葉: reason 15（鍵の交換の時間切れ）を「パスワードが違います」と言い切らない。ランチャーが返す 同名の AP の数・最も強い電波・認証方式で、同名の別の AP・弱い電波・WPA3 だけを言い分ける（2026-12-06 の StopWatch は、 正しいパスワードのまま 15 が続いた）。 - 機器の名前の自動: 名前を入れなければ、ランチャーの `selfupdate status` の board= から stopwatch→StopWatch・cores3→CoreS3・不明（古いランチャー）→M5。 使える機器に同じ名前があれば " 2"・" 3"。同じ USB の名乗りで登録し直す物と取り消し済みは数えない。決めた名前は prov の name で機器へ送り DB にも入る。 利用者が入れた名前（古い画面の "StopWatch" も）はそのまま。 評価: 擬似端末（pty）でランチャーの返事をまねて API を通す。実機（StopWatch・CoreS3）は PR に記録。 対象: route:companion-usb-provision, file:backend/app/companion/usb.py 根拠: 2026-12-06 利用者「M5 ランチャーは、わざわざ設定したり Wi-Fi 設定するのめんどい。ControlDeck に登録したら Wi-Fi で ダウンロードできるのであればそっちをやりたい」。Wi-Fi は ControlDeck に預けてよい（同日の回答）。 2026-12-09 利用者「名前勝手につけてくれない？」（名前の欄を全部の口で共有していて、CoreS3 が「StopWatch」、StopWatch が「M5CoreS3」になった）。

- `test_wifi_is_encrypted_and_never_returned`
- `test_unknown_port_is_refused` — 一覧（/sys で Espressif と分かった口）に無い口には書かない。
- `test_provision_end_to_end`
- `test_wifi_failure_is_explained`
- `test_handshake_timeout_is_not_called_a_wrong_password` — 実機の StopWatch（2026-12-06）: status 6・reason 15 は、正しいパスワード（前日につながっていた値と、入れ直した値が同じ）でも続いた。
- `test_wifi_failure_words_use_the_scan`
- `test_busy_port_and_non_launcher_are_refused_and_key_revoked`
- `test_provision_requires_saved_wifi_and_admin`
- `test_registered_device_is_recognised_and_reregistering_revokes_the_old_key` — 利用者（2026-12-06）「登録済みの機器は判別可能？可能なら登録名を表示して」。USB の名乗り（MAC）で覚え、一覧に名前を出す。
- `test_secondary_wifi_saved_encrypted_and_password_not_returned`
- `test_prov_carries_secondary_and_clearing_sends_empty`
- `test_prov_omits_secondary_when_never_set` — 一度も設定していなければキーを送らない（機器は今の値を保つ）。
- `test_old_launcher_without_ssid2_reply_does_not_fail`
- `test_parse_board_reads_the_status_line`
- `test_auto_name_by_board`
- `test_auto_name_numbers_duplicates`
- `test_provision_names_by_board_and_sends_it_to_the_device`
- `test_old_launcher_without_board_is_named_m5`
- `test_same_board_twice_is_numbered_but_reregistering_is_not`
- `test_revoked_device_names_are_not_counted`
- `test_user_given_name_is_used_as_is`

### backend/tests/test_companion_voice.py

目的: コンパニオン機器ごとの「読み上げの声と速さ」: app/companion/voice.py と router の /device/voices・/device/voice・/device/voice/sample。 目的: - Models が Irodori のときは、採用した見本の声と機器ごとの速さで読み上げる。Supertonic の声設定は保存したまま隠す。 - 既定（空）は今までどおり Models の TTS の声・速さ。選んだ声・速さはその機器だけに効き、ほかの機器・全体の TTS 設定（speech-engines.json）・アシスタントは変わらない。 - 選べるのは Models の TTS と同じ声の一覧（F1〜F5・M1〜M5）・速さの範囲（0.7〜2.0）だけ。外れたものは 422 で何も変わらない。空/0 で既定へ戻る。 - 試聴は保存せずに選ぶ前の声で試しの文を合成する（省いた方は今の選択）。 - その声で合成できない（Supertonic が失敗した等）ときは全体の既定の声・速さで合成し直して止めない。 - 選択の変更は監査に残る。画面（Cookie）からも持ち主が同じ検証で選べる。 評価: 合成は模擬（呼ばれた声・速さを記録）。Irodori の WAV を実 ffmpeg で時計用 PCM に変換する。本番の TTS は呼ばない。 対象: route:companion-device-api, route:ui-api-companion, file:backend/app/companion/voice.py, file:backend/app/companion/talk.py 根拠: 2026-12-05 利用者「Supertonic3 のボイス設定もウォッチから変えられるように。設定はウォッチだけ。ControlDeck などは元の設定を維持」。

- `test_default_list_matches_models_tts_and_synthesis_is_unchanged`
- `test_choice_applies_to_that_device_only_and_global_settings_stay`
- `test_spoken_reply_uses_device_voice_but_other_synthesis_does_not`
- `test_out_of_list_voice_and_out_of_range_speed_are_422`
- `test_partial_update_and_reset`
- `test_sample_tries_candidate_without_saving`
- `test_missing_voice_falls_back_to_the_default_voice`
- `test_stale_stored_voice_is_ignored`
- `test_change_is_audited_and_screen_can_set_it`
- `test_selected_irodori_reaches_watch_speech_and_preview`

### backend/tests/test_compression.py

目的: 応答の圧縮。逐次流すものは縮めない。

- `test_static_and_api_responses_are_compressed`
- `test_the_llm_gateway_is_left_alone` — token を 1 つずつ返す経路を縮めると、まとめてからでないと出せなくなる。
- `test_event_streams_are_left_alone_wherever_they_are`
- `test_websocket_scopes_are_never_touched`
- `test_the_addon_frame_actually_shrinks` — 実際に縮むこと。ここが効かないと携帯では待ち時間になる。

### backend/tests/test_confidential_local_only.py

目的: 発明の内容を外部の LLM へ出さない守り（ゲートウェイの層・Patent の流れ・埋め込みの宛先）。 目的: - 「機密」の印（ヘッダ x-control-deck-confidential）がある要求は、呼び出し元の許可（egress）があっても cloud: へ出ない（403）。ローカルは通り、印が無ければ従来どおり。 - Patent の流れ（案件の AI 支援・クレームチャート・調査の検索語・文献の分析・図の説明）の LLM 呼び出しは すべて local_only=True（= 機密扱い）で、cloud: を選べない。呼び出しを列挙して固定する。 - 埋め込みの宛先はループバックだけ（資料の本文を外部 URL へ送らない）。 根拠: 2026-11-21 利用者「知財の、私の方から出したアイデアは、ローカル LLM 以外の LLM へのアクセスを拒否する形に。 Patent の特許フローに従ってやる場合は基本的にローカルでしか使えないように」。docs/PLAN-knowledge-platform.md §10.2。

- `test_confidential_mark_blocks_cloud_even_when_the_caller_is_allowed`
- `test_without_the_mark_cloud_works_as_before`
- `test_confidential_mark_does_not_block_local_models` — ローカルのモデルは印があっても止めない（止まるのは cloud: だけ）。モデルが無ければ 404 系で、403 にならない。
- `test_confidential_request_adds_the_mark_only_for_the_gateway`
- `test_confidential_request_refuses_a_cloud_model_before_sending`
- `test_every_patent_flow_llm_call_is_local_only`
- `test_patent_package_has_no_other_llm_entrypoints` — patents/ の中の LLM 呼び出しは上の表にあるものだけ（新しい呼び出し口が黙って増えない）。
- `test_embedding_destination_must_be_loopback`

### backend/tests/test_container_runtime_routes.py

目的: Radiance・Sly-Radiance の登録・起動・停止の入口が、同じ 1 つの仕事（models_mgmt/router.py の _ContainerRuntime）を通ること。 目的: 2 組の入口（/models/radiance/instances… と /models/sly-radiance/instances…）は前は中身を書き写していた。1 つに寄せても、 応答・失敗の番号・監査の名前・モデルのパスの検査が前と同じであること。 根拠: 2026-12-23 ルートの整理（docs/route-consolidation.md 9 節）。 対象: file:backend/app/models_mgmt/router.py, api:GET /api/v1/models/radiance/instances, api:GET /api/v1/models/sly-radiance/instances 評価: ランタイムの部品を差し替え、起動・取得はしない。登録の無い別名は 404、ランタイムの例外は 422、別名の変更は 422。

- `test_both_runtimes_share_one_job_behind_their_routes`

### backend/tests/test_content_guard.py

目的: クラウド行きの要求の本文を、守るデータの指紋と照らして断る最後の関所（models_mgmt/content_guard.py）。 目的: - 呼び出し側の機密の印（ヘッダ）が無くても、本文が守るデータ（patents の分野の非公開文書・standards・ai_use が local_only/prohibited・ 案件の請求項やヒアリング）の写しなら、cloud: への要求が 403 で止まる。公開の文書・無関係な文章は止まらない。 - 判定は「同じ文書の指紋が近くに K 個以上かたまって一致」。散らばった決まり文句の一致・各文書に共通の定型文では止まらない。 - 守るデータが変わったら指紋が作り直される。止めたときの監査に本文を残さない。 根拠: 2026-11-29 利用者「難しい守備方法じゃなくて効率的に効果的な防御方法を」「道は関所に集める」。印に頼る守りは、 印を付け忘れた道（新しい呼び出し・外部の API 利用）から漏れるため、ゲートウェイの出口で本文そのものを見る。 N・W・K・SPAN・DF_MAX の値は合成データでの誤検知・検知の測定で決めた（docs/ の報告・content_guard.py の冒頭）。

- `test_fingerprint_survives_width_whitespace_and_punctuation_changes`
- `test_short_excerpt_below_the_window_is_not_a_match` — 連続 N 文字に満たない抜き書き（語・短い句）は止めない。検索語や用語は日常に出る。
- `test_scattered_phrase_matches_do_not_block` — 別々の場所の短い一致を寄せ集めても、かたまっていなければ止めない（同じ分野の語彙・定型）。
- `test_boilerplate_in_many_documents_is_not_indexed` — DF_MAX 以上の文書に出る指紋は定型文として持たない（請求項の決まり文句での誤検知を避ける）。
- `test_request_text_reads_parts_and_tool_call_arguments`
- `test_collect_takes_only_protected_documents`
- `test_collect_takes_patent_cases`
- `test_index_rebuilds_when_protected_data_changes`
- `test_public_fingerprints_keep_only_what_the_index_subtracts` — 公開側は守る側に出る指紋だけ持つ（全部溜めると本体のメモリが 2〜3 GB に膨らむ。2026-12-20 Mac）。結果は全部持つときと同じ。
- `test_the_first_index_is_built_only_once` — 起動時の裏の作成と最初の要求が重なっても、作るのは 1 回（2 回作るとメモリも待ち時間も倍になる）。
- `test_gateway_blocks_a_copy_without_any_confidential_mark`
- `test_gateway_does_not_block_public_patent_documents`
- `test_gateway_refuses_cloud_when_the_index_cannot_be_built` — 守るデータとの照合ができない（索引を作れない）ときは、クラウドへ通さない（fail-closed）。
- `test_public_text_inside_protected_data_is_not_blocked` — 守るデータの中に公開の文書と同じ文章（論文・公報の引用、公開の論文を取り込んだ PDF）があっても、その公開の文章を
- `test_regular_digit_runs_are_not_fingerprints_but_irregular_numbers_are` — 年・連番・繰り返しの並びの窓は持たない（公開の文でも同じ）。不規則な値の数字だけの塊は持つ（取りこぼしの縛り）。
- `test_public_us_gov_standard_is_not_protected_but_purchased_standards_and_books_are` — 判定シート（入口の方針）が public・AI 利用可と決めた公開の米国政府の規格（FAA・DoD 配布区分 A）は守る対象から外す。
- `test_gateway_redacts_a_short_hit_and_still_blocks_a_long_copy` — 連続一致が MIN_RUN 字に満たない当たり（短い一般句の集まり）は、断らず当たった範囲を ［伏せ］ にして送る。伏せた後にもう一度判定し、
- `test_verification_text_with_a_short_overlap_is_redacted_but_a_case_copy_or_long_copy_is_refused` — 検証の段は引用先の公開の本文を長く送る。それが守る本（買った本・規格）の定義文と 40〜59 字だけ重なっても断らず、その範囲を伏せて送る。
- `test_gateway_sends_public_text_with_a_48_char_overlap_redacted` — 検証の段の型: 公開の本文が守る資料と 48 字だけ重なる要求は 200 で、重なった範囲だけ伏せて送る（以前は 403 → 502）。

### backend/tests/test_content_guard_eval.py

目的: クラウド行きの守り（content_guard）の「取りこぼし」と「誤検知」を数で測る評価（2026-12-05）。 目的: - 取りこぼし: 守る資料の写し・一部の抜き出し・書式の違う写し・数値表の写しが 403 になるか（止めた件数 / 試した件数）。 - 誤検知: 公開の文の決まり文句（論文誌の名前・用語の定義・年の並び・表の見出し）を含む公開の文が止まらないか。 - 直す前（REGULAR_DIGITS 無効・同梱の公開の言い回し無し）と直した後を同じ作り物で比べ、取りこぼしが増えないことを縛る。 根拠: docs/ISSUES.md「クラウド行きの守り（content_guard）が公開の文の決まり文句・数字の並びで止める」。 守る資料の本文は使わない（本番の本・規格は読まない）。乱数で作った語（互いに衝突しない）と、公開の事実としての 論文誌の名前・用語だけを使う。作り物の語は同梱の公開の言い回しに入っていない（循環を避ける）。 表を出すには `pytest -s tests/test_content_guard_eval.py`。

- `test_print_table`
- `test_after_fix_does_not_lose_detection_of_real_copies` — 直した後の取りこぼし（止められなかった件数）は、直す前より増えない。写し・書式違い・参考文献・ラベル付き表・数値データ行は全部止める。
- `test_after_fix_has_fewer_false_positives`

### backend/tests/test_content_guard_run.py

目的: 連続一致の長さの条件（content_guard.MIN_RUN）が、守りを弱めていないことの評価（2026-12-18）。 目的: - 今までの条件（3 指紋が 60 字以内。MIN_RUN=0 で再現）で止まっていた「改変した写し」が、連続一致の条件を足した版でも止まる。 (a) そのままの写し 100〜300 字 (b) 語順の小さな入れ替え・句読点の変更・1〜2 語の置換 (c) 表の数値の行・式 (d) 長い要求（約 1.2 万字）の中に埋めた短い写し（120 字）。 - 公開の文の一般句（連続一致が 18〜30 字）を 3 つ集めただけの要求は止まらない。 - 閾値ごとの「止まらなくなった写しの数」と「誤検知の数」の表は `pytest -s tests/test_content_guard_run.py` で出す。 根拠: 2026-12-18 調査（Deep Research）がクラウドの書き手で守りに止められる誤検知（7 問中 7 問）。守る資料の本文は使わない。 乱数で作った語（互いに衝突しない）だけを使う。

- `test_print_threshold_table`
- `test_every_copy_the_old_rule_blocked_is_stopped_or_redacted_without_16_char_runs` — 今の版（3 指紋のかたまり）で止まっていた写しは、断られるか、伏せられて 16 字以上の連続一致が残らない。厳しい改変（短い断片・語の長さが
- `test_core_copies_are_stopped_not_only_redacted`
- `test_generic_phrases_are_not_stopped_but_redacted_and_rechecked`
- `test_redaction_marks_the_span_and_keeps_the_rest`
- `test_min_run_is_the_chosen_value`

### backend/tests/test_context_budget.py

目的: LLM を使う機能の量を、モデルのコンテキスト長から決める（context_budget）と、チャットから OpenCode への引き継ぎ。 目的: 2026-11-18 利用者の依頼「コンテキスト長（512K〜1M）を考慮した値に、Deep Research・検索・調査・RAG・チャット・ コード開発で自動設定」「チャットの結果を同じ会話で OpenCode に引き継ぐ」「OpenCode の開発中に調査を挟んで反映」。 - 窓が広いほど多く入れるが、根拠の本文は上限で止める（長い入力ほど精度が落ちる: RULER・NoLiMa・Context Rot） - 短い窓では、根拠＋回答の分が窓を超えない - 窓が分からないときは従来の固定値（Deep Research 90,000 文字前後）と同程度 - 引き継ぐのは前回の OpenCode の回答より後のチャット・調査（出典つき）。上限を超えたら古いほうから落とす

- `test_bigger_windows_get_more_but_evidence_is_capped`
- `test_short_windows_leave_room_for_the_answer`
- `test_unknown_window_is_close_to_the_old_fixed_values`
- `test_exhaustive_stays_within_the_cap_and_the_window`
- `test_custom_deep_research_values_from_before_stay_in_use`
- `test_for_model_uses_the_managed_window`
- `test_handoff_carries_chat_and_research_after_the_last_opencode_answer`
- `test_nothing_to_hand_off_right_after_an_opencode_answer_even_if_it_was_stopped`
- `test_handoff_cannot_use_future_turn_or_older_answer_missing_at_submission`
- `test_snapshot_retains_stopped_opencode_receipt_as_handoff_boundary`

### backend/tests/test_control_deck_self_update.py

目的: No network or repository changes from read-only self-update preflight.

- `test_self_update_refuses_non_hex_commit`
- `test_preflight_rejects_non_official_origin`
- `test_preflight_rejects_dirty_main`
- `test_remote_main_rejects_non_sha`
- `test_release_uses_peeled_tag_commit`
- `test_release_rejects_untrusted_tag_or_prerelease`
- `test_failed_health_rolls_back_and_keeps_private_backup`
- `test_finished_updates_are_kept_in_history` — 終わった更新を、自動か手動か・Release 名つきで新しい順に残す（設定画面と、自動更新の後の知らせが読む）。
- `test_release_names_map_commits_to_the_newest_tag` — 更新の画面はコミットではなく Release の名前で出す（2026-11-20 利用者「数値の羅列で何から何へか分からない」）。
- `test_status_names_the_current_and_latest_release`
- `test_linux_runs_the_same_commands_as_before` — Linux で流す命令の argv が、Mac の対応を足す前（v0.451）と 1 字も変わらないこと。

### backend/tests/test_cpu_fan.py

目的: CPU ファン（マザーボードの Super I/O の hwmon）の読み取りの試験。 目的: nct67xx などのドライバがあれば回転数と PWM(%) を読み、CPU ファンの選び方（ラベル優先・無ければ選んだ番号）、 回転数 0 の扱い、読めないときの無言、機能と拡張の案内コマンドを確かめる。読み取りだけ（書き込みはしない）。 根拠: 2026-11-24 利用者「CPU ファンの回転数とか PWM の変調率とか見えたりしますか？見えるなら CPU のところに表示を追加して」。 hwmon は tmp の偽物で、実機の /sys には触れない。

- `test_no_super_io_reads_nothing`
- `test_default_fan1_without_label`
- `test_label_wins_over_configured_index`
- `test_configured_index_is_used`
- `test_zero_rpm_is_fact_but_not_a_candidate`
- `test_selected_fan_missing_or_unreadable`
- `test_missing_hwmon_root_is_silent`
- `test_save_index_validates_and_broken_file_falls_back`
- `test_driver_guide_command` — 目的: 板に合うファンのドライバの読み込みと、再起動後も読み込む設定のコマンドを出すこと。読み込み済みなら空。

### backend/tests/test_credential_security.py

目的: 目的: パスワード変更と TOTP の検証・無効化が、再認証・セッション失効・監査・共通のレート制限を守ること。 評価: パスワード変更は再認証を要し、既存セッションを失効させ監査に残る。TOTP の検証と無効化は利用者共通の上限を共有する。 対象: feature:auth-access, file:backend/app/security

- `test_password_change_reauthenticates_revokes_sessions_and_audits`
- `test_totp_verify_and_disable_have_shared_user_endpoint_limits`

### backend/tests/test_crypto_fernet_compat.py

目的: 秘密値の暗号化と固定の印は、Fernet の公開の口だけで作り、今までの値を変えない。 目的: cryptography を新しくしても、保存済みの暗号文・通知の登録・プレビューの印がそのまま使える。 根拠: cryptography 51 で Fernet の中の値（_signing_key）が無くなり、それを読んでいた keyed_digest が例外になる。 対象: file:backend/app/security/crypto.py 評価: 50.0.0 で作った印と暗号文を固定値で照合し、公開の口だけの Fernet でも同じ値になる。壊れた鍵では作らない。

- `test_fernet_fixed_legacy_vectors_use_only_public_api`
- `test_fernet_process_loads_one_shared_credential`
- `test_fernet_malformed_credential_fails_closed`

### backend/tests/test_data_perms.py

目的: data ディレクトリの権限の是正。 目的: 起動時に data を 0700、DB・鍵・設定 JSON を 0600 相当にする。既存の 0775 / 0644 を直し、 所有者が違うもの・symlink は触らず、全体の umask は変えない。根拠: 2026-11-29 全体の監査 §2.1。

- `test_harden_fixes_directory_db_and_keys`
- `test_harden_keeps_owner_exec_bits_and_does_not_follow_symlinks`
- `test_harden_does_not_change_process_umask`
- `test_harden_missing_directory_does_not_raise`

### backend/tests/test_database_runtime.py

目的: 目的: データベースの実行時設定とバックアップ・復元が、安全な形式だけを受け付け、秘密を漏らさないこと。 評価: URL は sqlite と psycopg だけで秘密を出さない。環境ファイルは所有者・0600・通常ファイルで余計な代入を拒否。pg_dump/pg_restore は固定 argv でパスワードを引数に載せず、失敗時の途中出力を消し、symlink を拒否。バックアップ書庫は脱出・リンクを拒否する。 対象: feature:self-update, file:backend/app/database

- `test_database_url_accepts_only_sqlite_and_psycopg_without_exposing_password`
- `test_database_environment_file_requires_owned_0600_regular_file`
- `test_database_environment_file_rejects_extra_assignments`
- `test_database_environment_owner_is_current_user`
- `test_pg_dump_uses_fixed_argv_and_keeps_password_out_of_arguments`
- `test_pg_dump_failure_removes_partial_output`
- `test_pg_restore_rejects_symlink_input`
- `test_backup_archive_extracts_regular_known_root`
- `test_backup_archive_rejects_escape_and_links`

### backend/tests/test_deck_sh_production_guard.py

目的: deck.sh の守り: 本番の置き場以外では、依存の取得（pip・npm）と本番の起動設定（systemd の unit）の書き換えをしない。 目的と根拠: 2026-11-29 本番。作業場所（git worktree）で ./deck.sh の起動系や dev-check を流すと、venv・node_modules が無い ため PyPI・npm から許可なく取得し、さらに本番の起動設定が作業場所を指すように書き換わった（作業場所を消すと本番の 起動前の検査が失敗する状態）。本番の置き場は systemd の上書き設定 *.conf の WorkingDirectory から読む。 試験は deck.sh から関数だけを取り出して、偽の HOME で動かす（起動系のコマンドは実行しない）。

- `test_production_root_may_fetch`
- `test_a_worktree_may_not_fetch_or_rewrite_the_unit`
- `test_explicit_permission_allows_fetching_in_a_worktree`
- `test_first_install_without_a_drop_in_is_not_blocked`
- `test_the_guard_is_called_before_pip_npm_and_unit_writing`

### backend/tests/test_dedupe_parts.py

目的: 統合した部品の試験（2026-11-29 docs/route-consolidation.md）。 目的: (1) Web 検索の実体が research_tools.engine_search 1 つで、web.search ノードの出力の形が変わらない。 (2) プロセスのグループの終了が team_runner.kill_group 1 つ。 (3) git の変更の要約が team_git.changes_summary 1 つ。 根拠: 同じことを別々に書いた部品を統合したので、統合前の振る舞い（出力の形・戻り値）が変わっていないことを固定する（docs/route-consolidation.md 第 7 節）。

- `test_duckduckgo_results_keep_the_node_output_shape`
- `test_search_engine_failure_is_a_node_error`
- `test_searx_for_uses_the_same_engine_search`
- `test_kill_group_stops_a_process_group_immediately_and_gracefully`
- `test_changes_summary_in_repo_and_outside`

### backend/tests/test_deep_research.py

目的: 反復Deep Research、GitHub構造解析、CTX profileの回帰テスト。 2026-12-25: 章の続きを書かせる・弱い文を書き直させる・完結の印を数える試験は、その段がなくなったので消した（一覧の行ごとに根拠と照合する。test_research_check）。

- `test_code_structure_indexes_functions_variables_routes_and_integrations`
- `test_github_adapter_reads_tree_key_files_and_static_index`
- `test_deep_context_profile_ignores_removed_ollama` — 目的: 撤去した Ollama の宛先（127.0.0.1:11434）や、古い状態（runtime=ollama）が残っていても、Deep Research が落ちず何も変えないこと。
- `test_deep_context_profile_resizes_managed_llamacpp`
- `test_local_project_adapter_excludes_secrets_dependencies_and_symlinks`
- `test_local_files_are_chosen_by_what_they_say` — 目的: 手元のコードの調査で、問いの答えが書いてあるファイルの、その箇所を読むこと。
- `test_local_files_are_ranked_by_whole_words_of_the_question` — 目的: 手元のコードの調査で、問いの話題のファイルを読むこと。
- `test_local_files_leave_room_for_the_code_itself` — 目的: 設計書や試験の言葉がよく合っても、実装そのものを読むこと。根拠: 前の設計書に残る値を、今の動きとして答えた（2026-12-25）。
- `test_workflow_deep_node_uses_shared_assistant_engine`
- `test_claim_check_flags_sentences_their_sources_do_not_support` — 引用先の本文に支えられていない文・出典に無い数値を見つける（2026-11-17: 引用は番号の形式しか見ていなかった）。
- `test_deep_research_runs_multiple_rounds_and_source_portfolio` — 目的: 足りない観点を 2 周目で調べ直し、選んだ情報源（特許・市場）にも聞く。画面の進み具合は、決めた鍵だけで段ごとの数を出す。
- `test_requested_local_sources_skip_web_search` — 目的: 手元のコードだけを選んだら、計画の LLM が web と答えても Web を引かず、記録の情報源も手元のコードのまま。
- `test_writes_in_parallel_and_keeps_order` — 目的: 書く・確かめる LLM が llm_parallel 本まで同時に走り、観点の並びは返ってきた順に左右されない。
- `test_letter_citation_marks_are_read_as_numbers_or_told` — 目的: 実レポートに混じった英字の出典の印のうち、[R12] は番号として読んで [12] にする。どの資料も指さない [RD] は本文から消し、消した数を報告と記録に出す（黙って消さない）。
- `test_search_calls_in_the_record_are_the_calls_that_were_made`
- `test_exhaustive_search_budget_and_custom_limit`

### backend/tests/test_dev_check.py

目的: 開発の関門 `./deck.sh dev-check`（app.maintenance.dev_check）の各検査。 目的: 検査ごとに「見つけるべきものを見つけ、問題の無い差分は通す」ことを確かめる（判定は文字列・辞書だけで決まる関数なので git・pytest・npm を呼ばずに確かめられる）。最後に、小さな git リポジトリで差分の収集と終了の判定を通しで確かめる。 根拠: 開発の作業場 1 段目（2026-11-21）。箱の OpenCode（ローカル LLM・GLM）が Opus の監査に頼らず開発するために、Opus の監査で 見つかった機械的な問題（目録の説明の消失・依存や venv の取得・状態記録の未更新・作者の不定）を、完了の前に自分で検出させる。 秘密や shell=True の見本は、この検査自身に引っかからないよう実行時に組み立てる。

- `test_select_tests_picks_importers_of_changed_modules_and_new_tests`
- `test_route_map_test_always_runs_with_app_code_changes_but_is_not_counted_as_coverage`
- `test_check_tests_fails_when_changed_code_has_no_test_and_when_pytest_fails`
- `test_frontend_build_is_skipped_not_failed_without_node_modules`
- `test_dependency_changes_are_rejected`
- `test_new_tests_need_purpose_basis_and_a_catalog_entry`
- `test_catalog_descriptions_may_not_shrink_but_removed_tests_are_fine`
- `test_status_doc_must_be_updated_when_code_changes`
- `test_secret_shapes_are_found_unless_marked_allowed`
- `test_shell_true_and_os_system_are_found_only_in_real_calls_on_added_lines`
- `test_alembic_needs_exactly_one_head`
- `test_report_lists_failures_and_the_verdict`
- `test_gather_diff_sees_changes_added_lines_and_untracked_files`
- `test_clean_env_does_not_pass_the_trusted_gate_path_to_tests` — U21: 関門を信頼できる版で動かすときの PYTHONPATH を子（作業場の pytest）へ渡さない。渡すと作業場のテストが
- `test_route_verify_check_passes_skips_and_fails`
- `test_feature_map_check_passes_skips_and_fails`
- `test_generated_docs_and_git_driver_checks`

### backend/tests/test_dev_context.py

目的: 開発の文脈（knowledge/dev_context.py。S4・docs/PLAN-sim-knowledge.md §8）の試験。検索は差し替える（外へ出ない）。 目的: 依頼の文を既存の串刺し検索に通し、点数が近い文書だけを「関連する知識」「完了の条件」として担い手へ渡す部品が、 (1) verified のベンチマークだけを完了の条件にし、reference は知識だけにする、 (2) 読むだけの参照の実装に「写さない」を付ける、 (3) 近いものが無い・検索が壊れた・遅いときは何も足さず依頼を止めない、 (4) **語で発動しない**（同じ文書が返れば、どんな言い回しの依頼でも同じ結果。「シミュレーション」の語が無くても足される）、 (5) OpenCode の依頼の前の順序を変えず、設定で切れる、(6) Nexarch の依頼書の欄を消さず後ろへ足す、ことを守る。 根拠: 語の表で発動すると、言い回しの違いで知識が付かず、分野の外では誤って付く（利用者 2026-12-12「ワード固定はやめて」）。 完了の条件に reference が混ざると、根拠の無い基準で合否が決まる。read_only（GPL）の実装を写すと義務が生じる。

- `test_picks_knowledge_and_only_verified_as_condition`
- `test_selection_uses_absolute_closeness_not_rank`
- `test_middle_band_needs_embedding_agreement`
- `test_reranker_unavailable_adds_nothing`
- `test_read_only_reference_is_marked_do_not_copy`
- `test_unknown_copy_class_falls_back_to_read_only`
- `test_nothing_close_adds_nothing`
- `test_search_failure_and_timeout_are_empty_not_errors`
- `test_does_not_depend_on_wording`
- `test_text_limit`
- `test_enrich_brief_appends_and_keeps_existing`
- `test_fetch_doc_candidates_unions_terms_and_caps_per_shard`
- `test_code_preface_order_and_setting`
- `test_chat_note_empty_when_nothing_close`
- `test_nexarch_request_enriched_and_switchable`
- `test_eval_scoring_and_fixture_shape`

### backend/tests/test_dev_metrics.py

目的: 開発の物差し（`./deck.sh dev-metrics`、app/maintenance/dev_metrics.py）。計画 docs/PLAN-board-and-skills.md 段 0。 目的: ① 関門の記録（q-*.log）から PR ごとの回数・不合格・ぶつかり・実行中の run の除外・Noesis の `N#` 行の除外を正しく読む ② マージ後 7 日以内に同じファイルを触る「直し」の PR を元の PR に結ぶ（8 日後・生成物・docs・共有の登録簿・直しでない題名は結ばない） ③ 試験の台帳の同じ指紋が「解決の印」の後に出たら再発、印が無ければ連続の失敗で再発に数えない ④ 取れない源は 0 でなく「未計測」 ⑤ 利用者の訂正の記録の入口が追記でき、仕事ごとの直しに入る。 評価: 模擬データだけで期待の数が出る（外へは出ない。gh は差し替えた関数）。 対象: file:backend/app/maintenance/dev_metrics.py 根拠: 2026-12-04 利用者「掲示板などの計画はプロジェクトに記録し、開発を始めて」。対策の前に基準の値を取らないと効果を言えない（段 0）。

- `test_parse_gate_log_counts_runs_verdicts_and_skips_unfinished`
- `test_read_gate_runs_ignores_noesis_lines_and_missing_dir`
- `test_post_merge_fix_links_only_same_code_file_within_7_days`
- `test_hotspot_files_are_not_a_link`
- `test_recurrence_needs_a_resolution_between_failures`
- `test_read_fingerprint_events_from_ledger_and_flaky_excluded`
- `test_events_record_and_missing_is_unmeasured`
- `test_compute_weekly_values_and_unmeasured`
- `test_fetch_merged_prs_uses_injected_runner_and_splits_full_windows`

### backend/tests/test_dev_sandbox.py

目的: 開発用の軽量サンドボックス（./deck.sh sandbox）。podman は呼ばず、引数と後始末を確かめる。 ネットワークの境界（pod・中継）の目的と根拠: 箱は host network で本番のゲートウェイへ鍵なしで届き、 モデルの切り替え（POST .../models/{m}/load）まで呼べた。箱は pod に入れ、届くのは中継だけにする。 箱の持ち主と MCP（P2a、2026-11-21）の目的と根拠: 箱の AI に ControlDeck の道具を使わせる。誰の権限で動くかを持ち主 （--owner、省くと管理者が 1 人ならその人）で決め、そのトークンは箱の外の中継だけが持つ（0600 の環境変数ファイル、 argv・箱の opencode.json には入れない）。箱の bridge は中継を向く。 箱の設定（meta）を箱の外へ置く目的と根拠（2026-11-22 監査）: 設定が箱の書ける box.path/sandbox.json にあると、箱の中の AI が overlays に ~/.ssh などを足して、次にホストが作る podman の引数で見せられる。設定は `<root>/.meta/<名前>.json`（0700・0600）へ置き、 古い箱は検査を通した分だけ移し、load のたびに検査する（git_common_dir・overlays の 2 種類・ポートの範囲・owner の型）。

- `test_create_clones_without_touching_the_source`
- `test_names_are_validated`
- `test_podman_mounts_only_the_box_writable`
- `test_opencode_plugins_visible_readonly_without_exposing_other_features`
- `test_github_config_is_never_mounted_into_the_box` — 目的: 箱（外へ出られる）へ gh の token を渡さない。根拠: 2026-11-29 安全の監査 2。github=True でも渡らない。
- `test_destroy_stays_inside_the_sandbox_root`
- `test_mirror_config_points_inside_the_box`
- `test_opencode_cannot_stop_production_through_deck_sh`
- `test_dev_box_runs_in_its_pod_not_on_the_host_network` — 開発用の箱は --pod で動き host network を使わない。プロジェクトの箱（pod 無し）は従来どおり（箱から本番のモデル切り替えを鍵なしで呼べた）。
- `test_dev_box_has_its_own_tmp_that_goes_away_with_the_box` — 箱ごとの /tmp。空のルートの /tmp は全部の箱で共有され、テストの一時フォルダ（90GB の見かけの GGUF）が
- `test_ensure_pod_reuses_same_spec_and_recreates_on_change` — pod は設定が同じなら使い回し、違えば rm してから作る。pasta:-T と -p の引数。
- `test_old_sandbox_json_without_gateway_port_gets_one_and_saves_it` — 古い箱は load 時に中継のポートを割り当てて保存する。
- `test_opencode_config_has_no_production_key_and_points_at_the_relay` — 箱の opencode.json に本番の鍵を入れず、中継を向く。
- `test_zen_key_goes_to_opencode_only_through_a_private_env_file_outside_the_box` — 目的: Zen のキーは argv に出さず（ps から見える）、0600 の --env-file で箱の外の一時ファイルから渡し、opencode.json に書かない。
- `test_zen_key_is_not_given_when_the_box_disallows_it_or_for_shell_and_exec` — 目的: allow_zen が off の箱、および shell・exec（podman_argv を直接使う経路）にはキーを渡さない。
- `test_new_box_allows_zen_by_default_and_no_zen_turns_it_off` — 既定は許可、--no-zen で off。
- `test_opencode_model_keeps_provider_form_and_defaults_to_controldeck` — 目的: --model は provider/モデルの形ならそのまま、無ければ controldeck/ を付ける。
- `test_owner_is_the_only_admin_or_must_be_named` — 箱の持ち主（MCP の権限）は、管理者が 1 人ならその人、複数・0 人なら --owner を求め、指定は有効な利用者だけ（P2a）。
- `test_old_box_without_owner_gets_one_by_the_same_rule_and_saves_it` — 古い箱（owner 無し）は同じ規則で決めて保存。読むだけの操作は持ち主が決まらなくても通る。
- `test_relay_env_file_is_0600_outside_the_box_and_token_stays_out_of_argv` — MCP のトークンは箱の外の 0600 の環境変数ファイルで中継へ渡し、argv に出さない。
- `test_opencode_config_points_the_bridge_at_the_relay_without_the_mcp_token` — 箱の bridge は中継を向き、トークンは意味の無い値。結果のフォルダは箱の中。
- `test_opencode_config_refuses_to_write_when_the_mcp_token_would_leak` — MCP のトークンが設定に入るなら書き出しを中止する。
- `test_default_chain_skips_opencode_models_without_zen_key_or_when_box_disallows` — 目的: 既定の順番、キー無し・allow_zen off で opencode* を飛ばす、meta の model_chain が優先、local は別名。
- `test_run_switches_model_on_limit_error_and_continues_the_session` — 目的: 上限の印（type=error＋limit 等）で次のモデルへ、取れた sessionID は --session で続け、last_model を保存する。
- `test_run_does_not_switch_on_non_limit_errors_and_ends_with_last_exit_code_when_exhausted` — 目的: 道具の失敗では切り替えない。全部尽きたら最後の終了コードで終わる。
- `test_run_nudges_the_same_session_when_a_subagent_wait_stalls` — 目的: 子の結果待ち（background_wait）のまま動きが無ければ止め、同じモデル・同じ会話へ「待たずに続けて」を送る。
- `test_run_keeps_waiting_while_the_subagent_is_still_progressing` — 目的: 主の会話が background_wait で黙っていても、子の会話が更新され続けていれば止めない。
- `test_child_activity_reads_the_latest_update_of_running_subagents` — 目的: 箱の OpenCode の記録から、動いている子の会話の最後の更新時刻を読む（終わった子・記録が無いときは None）。
- `test_run_does_not_treat_slow_normal_output_as_a_stall` — 目的: background_wait でない間は、出力の間が空いても止めない（長いテストの実行などを切らない）。
- `test_explicit_model_is_used_alone_and_local_is_an_alias` — 目的: --model 明示は順番を使わず 1 つだけ。local はローカル LLM。
- `test_limit_detection_uses_word_boundaries` — 目的: 上限の印は語の区切りで見る。"rate" だけで判定すると generate・accurate を含むふつうのエラーで
- `test_a_box_has_its_own_git_author_and_the_users_gitconfig_is_not_needed` — 開発の作業場 1 段目: 箱の中にはコミットの作者が無く不定だった。作業ツリーの local の設定に固定の作者を入れる。
- `test_reviewer_model_differs_from_the_work_model` — レビュー役は作業と別のモデルにする（同じモデルは同じ見落としをする）。ローカルの作業→最初の外部、外部の作業→ローカル。
- `test_reviewer_stays_local_when_no_external_is_allowed` — allow_zen が off（またはキーが無い）なら外部は使わない。ローカルの作業のレビュー役は設定を変えない（None）。
- `test_opencode_config_gives_the_reviewer_another_model_and_ships_the_development_skill`
- `test_box_keeps_npm_and_pip_offline` — 目的: 箱の中から npm・npx・pip が外へ取りに行かない。
- `test_new_box_writes_meta_outside_the_box_with_private_modes`
- `test_legacy_sandbox_json_is_migrated_once_after_inspection_and_extra_overlays_are_dropped`
- `test_tampered_legacy_meta_is_refused`
- `test_git_common_dir_of_a_stored_meta_is_checked_on_every_load`
- `test_files_copied_into_the_box_run_alone` — 目的: 箱へ 1 枚だけ渡すファイルが、箱の中（標準ライブラリだけの Python・app は無い）で読み込めること。
- `test_the_first_boxes_can_be_made_at_the_same_time` — 目的: 初めての箱をいくつか同時に作っても、空のルートの用意がぶつからない。

### backend/tests/test_dev_skill_planning.py

目的: 開発のスキル（controldeck-development）が、作業の前に指示書（計画）を書かせること。 目的: 要望から `.controldeck/plan.md` に指示書を書き、プランのモードでは見せて止まる段が、スキルから消えないこと。 根拠: 2026-11-22 の試験で、成果を一番左右したのは指示書の質だった（Opus が書いた指示書なら、ローカル LLM でも GLM でも 25〜60 分で仕上がった）。Claude が要る部分を減らすため、指示書の型をスキルに入れた（利用者「Claude が要る部分の開発にまず注力」）。

- `test_skill_asks_for_a_plan_before_building`

### backend/tests/test_dev_workspace_adopt.py

目的: 開発の作業場 3 段目（結果の要約・関門・取り込む）。 目的: 作業場の結果（元からの差分）が要約でき、関門が保存され、「関門が合格で、その後に変更が無い」ときだけ取り込めること。 本体は GitHub に PR（push と gh pr create はホスト側・箱の中からではない。マージはしない）、CodeDEV は元のリポジトリへブランチとして 取り込むだけで元の作業中のブランチは変えない。本体の取り込みは settings.manage。差分の中身は監査へ残さない。 箱の中の AI が書ける .git/config・フック（fsmonitor・credential.helper・sshCommand・insteadOf など）が、ホストの処理 （一覧・状態・差分・関門・取り込み・削除）で動かない（ホストの git は box.repo の中で動かさず、export.git へ取り込んで比べる）。 根拠: 2026-11-22 利用者「作業場の会話に結果のカードと取り込むを足す」（開発の作業場 3 段目。外部への push と権限に関わる L2）。 git は本物（一時のリポジトリ）、箱の中の実行・push・gh はモック（関門の結果は差し替え）。

- `test_changes_summarizes_files_commits_and_uncommitted` — 目的: changes の要約（ファイル数・増減）に未コミットの変更も数に入れること。
- `test_changes_counts_from_merge_base_with_main_not_the_original_revision` — 目的: 作業場が main を取り込んでも、結果のカードの差分は「PR の実際」（main との共通の祖先からの分）だけを数えること。
- `test_changes_falls_back_to_revision_when_main_is_unreadable` — 目的: main が読めなくても、結果のカードは元の revision との差で出る（落ちない・黙って 0 にしない）。
- `test_check_is_saved_with_items_and_goes_stale_after_a_change`
- `test_adopt_refuses_without_check_failed_check_changes_after_and_uncommitted`
- `test_adopt_can_be_forced_over_a_failed_check_but_not_over_changes` — 目的: 「それでも取り込む」（管理者の明示操作・2026-11-27 依頼）で、確認（テスト）に落ちていても
- `test_adopt_controldeck_pushes_from_export_repo_and_opens_pr_without_merging`
- `test_adopt_can_commit_uncommitted_changes_in_the_box_that_the_check_covered`
- `test_adopt_needs_gh_and_a_github_origin`
- `test_adopt_codedev_fetches_a_branch_from_export_and_leaves_the_source_branch_alone`
- `test_hostile_box_git_config_never_runs_on_the_host` — 箱の中の AI が .git/config に仕込んだ実行（fsmonitor・credential.helper・sshCommand・フック）が、ホスト側の
- `test_api_check_job_changes_and_adopt_with_audit_and_permissions`
- `test_api_controldeck_adopt_needs_settings_manage`
- `test_api_force_adopt_over_a_failed_check_needs_settings_manage` — 目的: API の「それでも取り込む」（force）は管理者（settings.manage）だけで使えることを守る。
- `test_suggested_title_skips_autosaves_and_falls_back_to_the_conversation` — U18: PR の題に「作業途中の保存 #N」を使わない。名前の付いたコミットが無ければ、自動保存に記録された会話の題。
- `test_suggested_title_without_conversation_uses_workspace_name`
- `test_check_runs_the_trusted_gate_code_not_the_boxs_copy` — U21: 本体の作業場の関門は、箱のコピーの dev_check ではなく、ホストの main から取り出した版（読み取り専用）で動く。
- `test_trusted_gate_code_is_extracted_from_host_main` — 取り出すのはホストの本体の origin/main の backend/app だけ。同じ版は作り直さず、古い版は 3 つまで。

### backend/tests/test_dev_workspace_devices.py

目的: 作業場へ渡す USB 機器（第 1 段: シリアルと adb の USB）。 目的: 既定は何も渡さず、利用者が選んだ機器だけが箱の podman 起動の --device に入ること。選んでいない機器・ 存在しない機器・by-id の外のパス・形の悪い指定は入らないこと。選べるのは管理者（settings.manage）だけで、 箱の中継は機器の API を通さないこと。付け外しは監査に残ること。 根拠: 2026-11-23 利用者「USB につながってる装置（Android・M5Stack・ラズパイ）を OpenCode から開発できないか。 安全にできないか。作業場ごとに許可する設定でもよい」。sysfs・/dev はテスト用の置き場、podman は呼ばない。

- `test_listing_shows_only_serial_ttys_and_adb_with_serial`
- `test_no_devices_by_default_and_no_device_args`
- `test_only_selected_devices_reach_podman_args`
- `test_missing_or_unplugged_device_is_not_passed_and_warns`
- `test_bad_entries_are_refused`
- `test_tampered_meta_devices_is_rejected_on_load`
- `test_other_users_workspace_cannot_be_changed`
- `test_api_list_set_audit_and_gateway_blocks`
- `test_box_gateway_does_not_expose_device_api` — 箱の中（AI）から届く道は、中継が許したものだけ。機器の API はその中に無い。
- `test_api_requires_settings_manage`

### backend/tests/test_dev_workspace_merge.py

目的: 開発の作業場 4 段目（行ごとの差分・画面からのマージ）。 目的: (1) 差分は箱の作業ツリーでホストの git を動かさず、ホストが管理する export.git の ref から取る。1 ファイル 256KB で 打ち切り、バイナリは中身を出さない。(2) 取り込んだ PR のマージは、PR が開いている・マージできる・PR の head が export の ref と 同じで関門で確かめた tree と同じ・最後の関門が合格、を全部満たすときだけ。区分 L2 は確認の文言（「L2 を理解した」）が要る。 settings.manage が要り、監査へ残す。マージするのは確認した head だけ（--match-head-commit）。Release はしない。 根拠: 2026-11-22 利用者「マージの判断を Claude（Opus）に頼らず、画面で行えるように」（外部への書き込みと権限に関わる L2）。 git は本物（一時のリポジトリ）、gh・箱の中の実行はモック。実際の PR はマージしない。

- `test_file_diff_lists_files_and_reads_one_from_export_without_running_host_git_in_the_box`
- `test_file_diff_truncates_large_files_and_hides_binary`
- `test_api_diff_needs_owner_and_returns_json`
- `test_merge_succeeds_for_l1_with_squash_delete_branch_and_match_head`
- `test_merge_refuses_with_409_reason_and_never_calls_gh_merge`
- `test_merge_refuses_when_the_box_moved_after_adopt_or_the_check_failed`
- `test_merge_refuses_when_pr_tree_differs_from_checked_tree`
- `test_merge_without_pr_or_for_codedev_is_refused`
- `test_l2_change_needs_the_confirmation_phrase_and_lists_guarded_files`
- `test_api_merge_needs_settings_manage_confirm_and_is_audited`
- `test_tier_is_judged_on_the_pr_diff_from_the_current_main` — 区分（L0/L1/L2）は、PR が実際に入れる差分（今の main との共通の祖先＝change_base から）で決める。

### backend/tests/test_dev_workspace_persist.py

目的: 開発の作業場の「保存と中断・再開」（2026-11-22）。 目的: 作業場のコードがいつ保存されるか（1 ターンの終わりの自動保存・起動時の立て直し）、停電や再起動で どうなるか（残った .git/index.lock を消す・生成中のまま止まった会話は「中断」・未保存の変更は保存）、 main の進み（取り込みの前に箱の中で main を取り込む・ぶつかったら止めてファイルを記録）が指示どおりに 動くこと。どの処理でもホストの git が箱の作業ツリーの中で動かない（external fixture の検査）。 根拠: 2026-11-22 利用者「作業場のコードはどういうタイミングで実際に保存されるのか。途中で停電や再起動した 場合はどうなるのか。中断して再開できるのか。他にも考えられる割り込みのシチュエーションを想定した上で、 問題がないように実装してほしい」。 git は本物（一時のリポジトリ）。箱の中の実行・外部への fetch は fixture の代役（origin はローカルの bare）。

- `test_autosave_commits_each_turn_with_sequence_and_leaves_clean`
- `test_autosave_at_startup_names_the_reason`
- `test_autosave_reports_box_failures_without_raising`
- `test_autosave_skips_while_a_merge_is_unresolved` — マージのぶつかりの解決の途中（unmerged が index に残る）はコミットしない — conflict marker 入りの
- `test_autosave_skips_when_box_is_gone`
- `test_disk_floor_blocks_create_and_skips_autosave`
- `test_disk_floor_is_configurable`
- `test_changes_report_disk_free_and_low_watermark`
- `test_busy_follows_the_workspace_chat_server`
- `test_main_progress_counts_origin_and_caches`
- `test_main_progress_returns_none_without_origin_or_unreachable`
- `test_merge_main_pulls_origin_main_into_the_box`
- `test_merge_main_does_nothing_when_up_to_date`
- `test_merge_main_reports_conflict_files_and_aborts`
- `test_adopt_refuses_on_conflict_and_reports_files`
- `test_adopt_merges_main_then_asks_to_rerun_the_check`
- `test_restore_interrupted_clears_stale_lock_and_saves_unsaved`
- `test_restore_interrupted_keeps_lock_while_git_runs`
- `test_restore_interrupted_marks_generating_messages_of_workspaces`
- `test_last_conversation_finds_the_latest_of_the_workspace`
- `test_api_resolve_conflict_sends_the_files_to_the_last_conversation`
- `test_api_fix_check_sends_the_failures_to_the_last_conversation` — 目的: 確認（テスト）で落ちた項目を、この作業場で動いた同じ会話の OpenCode に「直させる」文として
- `test_merge_main_shows_the_bundle_to_the_box_only_read_only` — bundle は箱の AI が書ける場所へ置かず、fetch の間だけ readonly で見せる（symlink を辿らされる脅威）。
- `test_fetch_main_refuses_unsafe_sources` — 実行を伴うリモート補助（ext::・fd::）とオプションに読める先頭の `-` は fetch しない（git も動かさない）。
- `test_autosave_runs_one_at_a_time_per_workspace` — 2 つのターンの終わり・起動時の立て直しが重なっても、番号が重ならず index.lock を取り合わない。
- `test_restore_interrupted_does_not_wake_untouched_workspaces` — 止まっていた作業場まで全部起こさない（podman の起動）。中断にした・lock の残った作業場だけを保存する。
- `test_autosave_returns_the_committed_head`
- `test_restore_resets_code_keeps_before_ref_records_meta_and_note_once`
- `test_checkpoints_list_saves_newest_first_with_count_and_conversation`
- `test_restore_rejects_malformed_sha`
- `test_restore_rejects_commits_outside_this_workspace_history`
- `test_restore_refuses_when_unsaved_changes_cannot_be_saved`
- `test_restore_api_404_409_and_audit`
- `test_agent_made_commit_is_listed_and_restorable`
- `test_autosave_drops_the_stale_probe_cache`

### backend/tests/test_dev_workspace_targets.py

目的: 開発の作業場の「開発対象」と機能（capabilities）。 目的: 作業場を「ControlDeck の改修か」ではなく機能（llm・tools・mirror・gpu）で分け、機能のない作業場では その機能が本当に使えないことを保つ（画面で隠すだけにしない）。 - 開発対象 app / llm_app / controldeck の既定の機能と取り込み先、元との組み合わせの検査 - 権限: controldeck と gpu の作業場の作成は settings.manage、それ以外は terminal.use。監査に target と capabilities - 強制: 中継（llm 無しで models・chat・load が 403、tools 無しで MCP が 403）・箱の環境の OPENAI_*・ モデルの順番からローカルが消える・mirror 無しで mirror-start を断る・adopt の branch / pr の振り分け - 古い作業場（capabilities 無し）は今までどおり（本体なら controldeck、それ以外は llm_app 相当） 根拠: 2026-11-22 利用者「汎用的にするには、ControlDeck の改修かどうかではなく、機能的な改修対象によって権限を分ける方がよい」 （権限と隔離に関わる L2）。中継・podman・systemd は呼ばない（モック）、git は本物。

- `test_presets_give_capabilities_and_adopt_and_default_target_follows_source`
- `test_combination_checks_controldeck_and_mirror_only_for_controldeck_source`
- `test_required_permission_is_manage_for_controldeck_and_gpu_only`
- `test_old_workspace_without_capabilities_behaves_as_before`
- `test_tampered_capabilities_in_meta_are_refused`
- `test_api_permissions_audit_and_listing`
- `test_relay_without_llm_denies_models_chat_and_load_but_keeps_tools`
- `test_relay_without_tools_denies_mcp_but_keeps_llm`
- `test_relay_cli_flags_decide_the_capabilities`
- `test_ensure_gateway_passes_capabilities_and_restarts_a_mismatched_relay`
- `test_gateway_health_must_match_the_boxes_capabilities`
- `test_llm_box_gets_standard_openai_env_and_others_do_not`
- `test_box_without_llm_drops_local_models_and_conversation_is_refused_without_external`
- `test_opencode_config_has_no_controldeck_tools_without_the_tools_capability`
- `test_mirror_start_is_refused_without_the_mirror_capability`
- `test_adopt_branch_for_non_controldeck_target_never_opens_a_pr`
- `test_adopt_pr_only_for_controldeck_source_and_branch_never_pushes`
- `test_api_adopt_permission_follows_the_adopt_mode`

### backend/tests/test_dev_workspace_visual_override.py

目的: 作業場の関門で、画面の見た目（画像を読むモデルの目）の誤検出を、管理者が人の目で確かめて外せること。 目的: 最後の関門が「画面の見た目」だけで落ちたとき、その項目だけ外して流し直せる（--skip-visual）。外したことは結果に残る。 見た目以外も落ちているときは外せない。 根拠: 2026-11-22、利用者として作業場から＋メニューの作り直しを頼んだ通しで、画像を読むモデルが重大の指摘を 3 件出した （撮影を Opus が見て 3 件とも誤検出と判断）。人が確かめた後も外す口が無く、正しい変更が取り込めなかった。

- `test_only_visual_failed`
- `test_run_check_passes_skip_visual_and_records_who`
- `test_other_failures_cannot_be_skipped`

### backend/tests/test_dev_workspaces.py

目的: 開発の作業場 2 段目（AI アシスタントの OpenCode の会話から、開発用の箱を選んで・作って、その中で開発させる）。 目的: 作業場（箱）の中で会話サーバー（opencode serve）を、箱の隔離（pod・中継だけに届く・鍵を置かない）を保ったまま 動かす。持ち主だけが入れ、作る・消す・一覧が API から安全にできる（未保存の変更は確認なしで消さない）。 根拠: 2026-11-22 利用者「Claude なしで、AI アシスタントに要望を出せば OpenCode が開発を進められる状態に」。 設計は 2026-11-21 の指示書（段 1 は #532）。podman・systemd は呼ばず（モック）、git は本物を使う。

- `test_new_box_gets_a_serve_port_and_old_box_gets_one_on_load`
- `test_pod_publishes_serve_port_and_spec_changes_with_it`
- `test_stale_pod_is_not_recreated_while_containers_run` — 目的: 古い箱の pod に動いているコンテナ（ミラー・作業中の OpenCode）があるとき、作り直して落とさない。
- `test_stale_pod_is_recreated_when_nothing_runs`
- `test_box_for_project_only_matches_a_box_work_tree`
- `test_workspace_chat_is_for_the_owner_only`
- `test_resolve_project_returns_a_workspace_path_without_importing`
- `test_workspace_server_starts_in_the_pod_with_env_file_and_relay_only_config` — 目的: 会話サーバーは箱の pod の中（podman --pod）で起き、パスワードは env-file で渡し argv に出さない。
- `test_workspace_server_refuses_unknown_network_and_reports_old_pod`
- `test_create_uses_origin_main_and_auto_names_and_lists_only_own`
- `test_create_from_codedev_requires_a_git_project`
- `test_delete_refuses_unsaved_changes_without_confirm`
- `test_delete_is_owner_only`
- `test_workspace_api_list_create_delete_confirm_and_audit`
- `test_workspace_api_requires_login_and_terminal_permission`
- `test_workspace_progress_states_todo_and_server_from_latest_message` — 目的: Project Lab の「作業場」タブの進み具合（作業中・質問待ち・完了・止まった・ToDo の n/m・最後に動いた時刻）が、
- `test_workspace_progress_flags_interrupted_turns` — 目的: 進み具合が「中断（interrupted）」と「失敗（failed）」を区別して返す（会話の一覧の「中断」の印の根拠）。
- `test_workspace_progress_with_no_workspaces` — 目的: 作業場が 1 つも無いとき、進み具合の API は落ちずに空で返る。

### backend/tests/test_devdata.py

目的: 開発用の見本データ（app/devdata）。 目的: 本物の守るデータ（案件・アイデア・規格）を開発の環境へ入れず、架空の見本で特許・規格の機能を中身の入った状態で 動かせること。見本は決定的で、本番の data には入らず、本物の置き場を開かず、規格は本物と同じ入口（intake）を通ること。 根拠: 2026-11-29 利用者「秘密データがあると Claude や Codex が特許・規格の UI・コードを改善できない。ユーザーには全く負担がない状況に」。 自動投入は検証用インスタンス（CONTROL_DECK_ISOLATED=1）の起動時だけ。試験は空の data_dir を持つ子プロセスで確かめる（共有の試験用 data を汚さない）。

- `test_auto_seed_fills_an_empty_isolated_instance_with_fictional_data`
- `test_seed_is_deterministic_and_idempotent`
- `test_nothing_is_seeded_unless_isolated`
- `test_production_data_dir_is_refused` — 本番の data（リポジトリの隣の data・設定の既定）を指すときは、検証用の旗があっても何もしない・手動でも拒む。
- `test_generator_opens_no_path_outside_its_own_data_dir` — 見本の生成が開くファイル・DB は、今の data_dir（と DB・Python 自身・設定）だけ。本番の data は開かない。
- `test_conversations_include_a_locked_one_owned_by_the_user`

### backend/tests/test_devices_usb.py

目的: USB 機器の見つけ方（sysfs ベース）と、OpenCode のプロジェクトの箱への受け渡し。 目的: (1) M5Paper の WCH ドライバ（/dev/ttyCH343USB0・by-id 無し）のように、by-id が無い USB シリアルも /sys/class/tty の「USB の親」から見つかり、抜き差しで番号が変わっても同じ id で解決される。ブロックデバイス・USB でない tty は出ない。 (2) fastboot・iOS（usbmuxd のソケットの有無）が一覧に出る。(3) プロジェクトの箱は既定 off（argv が変わらない）で、 auto / selected のときだけ --device・keep-groups・usbmuxd の bind・環境変数・エージェントへの説明が入る。 入力のパスは --device に渡らない。設定は管理者だけで、監査 opencode.devices に残り、プロジェクトの外（data）に置く。 根拠: 2026-11-27 利用者「OpenCode で開発したソフトが USB 経由で書き込めない（M5Paper）」「M5 や iOS、Android の開発で アクセス・書き込みできるように」。podman は呼ばず argv を見る。sysfs・/dev は一時フォルダの偽物（devices.SYS_ROOT・DEV_ROOT）。

- `test_ch343_without_by_id_is_found_with_synthetic_id`
- `test_by_id_name_is_used_when_present`
- `test_id_without_serial_uses_usb_port_path`
- `test_same_device_resolves_after_replug_with_new_number`
- `test_non_usb_tty_block_device_and_bad_names_are_not_listed`
- `test_adb_fastboot_and_ios`
- `test_valid_entry_shapes`
- `test_default_off_changes_nothing`
- `test_auto_passes_device_group_env_and_notes`
- `test_selected_passes_only_chosen_and_unplugged_is_skipped`
- `test_auto_ios_binds_usbmuxd_socket`
- `test_input_path_is_never_passed_to_podman`
- `test_setting_is_outside_project_and_survives_garbage`
- `test_api_set_audit_and_restart`
- `test_api_requires_settings_manage_and_box_relay_hides_it`

### backend/tests/test_diagnostics.py

目的: 診断: 記録・詰まりの検出・journal の読み取り・レポートの秘密伏せ。

- `test_redact_hides_secrets`
- `test_test_selection_refuses_pytest_options`
- `test_store_round_trip`
- `test_journal_parses_oom_and_restarts`
- `test_journal_does_not_count_requested_stops_as_failures` — 目的: 止める指示（利用者・載せ替え）に伴う終了を、異常終了として数えないこと。指示なしの終了は数える。
- `test_stall_watcher_records_the_blocking_function` — loop を 1.6 秒塞ぐと、塞いだ関数の場所が記録に残る。
- `test_api_requires_admin_and_returns_report`
- `test_agent_mcp_offers_diagnostics_to_admins`
- `test_client_timing_is_recorded_and_summarised` — 画面側の時間（2026-11-17「会話の読み込みが遅い」: サーバー側は速く、通信か描画かを分けるため）。
- `test_opencode_todo_check_counts_a_copied_answer_once_and_ignores_old_ones` — 目的: アクションリスト未更新の診断が、会話の複製で重なった同じ回答を 1 件と数え、3 日より前の回答を数えないこと。

### backend/tests/test_disk_monitoring.py

目的: 目的: ディスクの監視（速度・温度・SMART）が、固定の方法で安全に読まれ、範囲外の値を採らないこと。 評価: ディスク API は拡張した計測を返す。速度・温度・SMART のスナップショットが出る。smartctl は固定 argv の JSON を解析。sysfs の温度は composite を優先し範囲外を拒否。ブロックデバイス以外のパスは拒否。 対象: feature:system, file:backend/app/monitoring/disks.py

- `test_disk_telemetry_snapshot_rates_temperature_and_smart`
- `test_sysfs_temperature_prefers_composite_and_rejects_out_of_range`
- `test_smartctl_uses_fixed_argv_and_parses_json`
- `test_physical_block_device_rejects_non_device_path`
- `test_disk_api_returns_extended_telemetry`

### backend/tests/test_display_power.py

目的: 画面表示（ディスプレイマネージャ）の入・切（設定 → 画面表示）。 目的: - 補助・sudoers が未設定なら「一度だけの設定が要ります」を返し、入・切は断る（systemctl を呼ばない）。 - 切る前に ControlDeck が巻き込まれない（linger）ことを確かめ、無ければ断る。 - 切ったあと状態を確かめ、切りきれなければ自動で戻す。入に戻す操作はいつでも通る。 - 補助に渡す命令は `display on|off` だけ（組み立ての固定）。helper 側は許可リストの unit の start/stop だけ。 - 権限は settings.manage だけ・監査に残る。検証用インスタンスは何も操作しない。 実機の画面・gdm は止めない（subprocess は全部差し替え）。 根拠: 利用者の依頼（2026-11-30）「RAM の占有を解放するため、ディスプレイ表示の有効化／無効化を選択できるように」。 特権の操作（L2）なので、強制の場所ごとに固定する。

- `test_turn_off_and_back_on`
- `test_not_set_up_refuses_both_directions_without_calling_helper`
- `test_off_is_refused_without_linger_but_on_is_allowed`
- `test_off_that_does_not_take_effect_is_rolled_back`
- `test_isolated_instance_touches_nothing`
- `test_helper_command_is_fixed_display_on_off`
- `test_helper_ready_checks_sudoers_for_both_commands_without_running_them`
- `test_api_requires_permission_and_audits`
- `test_privileged_helper_only_starts_or_stops_one_allowlisted_manager`
- `test_sudoers_template_allows_only_display_on_and_off`

### backend/tests/test_doc_translate.py

目的: 目的: 資料の「訳す」「要約する」（knowledge/doc_translate.py）と、ニュースの英語の見出しの「訳す」（news/translate.py）の試験。LLM・ハブは全部モック。 守ること: - 判定シートを読むだけ: meta.policy の local_llm=False・ai_use=prohibited は断る。守る資料（local_llm=True・cloud_llm=no）は手元の LLM で訳せ、 使った道は local_only=True の要求だけ（クラウドの経路が無い）。 - 長い本文は塊ごとに順に返し（ストリーム）、結果は文書の meta に出どころつきで覚える。2 回目は LLM を呼ばない。 - 英語でない範囲は訳さない・範囲が文書の外・長すぎるときは断る。要約も覚え、原文が変われば作り直す。 - ニュース: 覚え→Noesis の訳→手元の LLM の順。lookup_only は LLM を呼ばない。日本語の文は訳さない。 根拠: 2026-12-02 利用者「英語文の翻訳とか要約とかはできないか」（News と資料の画面）。扱いは判定シート（meta.policy）どおり。

- `test_streams_chunks_saves_to_meta_and_second_time_skips_llm`
- `test_protected_doc_is_translated_locally_only`
- `test_policy_denies_when_sheet_says_no`
- `test_range_errors_and_non_english`
- `test_summary_is_remembered_and_rebuilt_when_source_changes`
- `test_sections_find_pages_and_headings`
- `test_news_translate_order_cache_noesis_then_llm`
- `test_is_english_counts_the_same_as_one_char_at_a_time` — 目的: 英語かの判定を速い数え方にしても、1 字ずつ数えた結果と同じ。根拠: 2026-12-26 の計測で translate-info の大半がこの判定だった。

### backend/tests/test_docextract.py

目的: 文書の構造の取り出し・軽量化・再構成（knowledge/docextract.py・docview.py）。 目的（利用者 2026-12-02「特許・規格の公開文書から画像・文章・表・グラフを抽出して軽量化し、軽量な原本として 再構成できることを目視で確認したい。取り込んだ情報が関連して取得・再利用できることを確認したい」）: - 見出し・段落・表（行列）・図（グラフは軸の文字つき）を座標つきで取り出し、図は WebP で軽くすること。 - 軽い部品だけから、ページごとに元の位置へ並べた HTML を組み直せること（文字は必ずエスケープ）。 - 表・図の説明が検索の断片になり、locator（ページ・表の id・座標）つきで引けること。 - 保存した文書から API で、再構成のページ・元のページ・表（JSON/CSV）を取れること。 根拠: docs/HANDOFF-knowledge-platform.md（R2-5 の bbox・WebP・レイアウト解析）。実際の特許・規格での測定は ~/ControlDeck-評価/2026-12-02-特許・規格の文書の抽出と再構成.md。

- `test_extract_heading_paragraph_table_and_graph`
- `test_search_passages_carry_page_table_id_and_bbox`
- `test_rebuild_html_escapes_text_and_places_blocks`
- `test_light_weight_webp_is_smaller_than_png`
- `test_docling_output_is_converted_to_the_same_layout`
- `test_ingest_saves_layout_and_search_finds_the_table`
- `test_layout_api`
- `test_rfc_references_become_standard_identifiers` — 特許・規格の本文の「RFC nnnn」を規格の識別子にし、文書どうしを結べるようにする（2000 番台は年として捨てない）。

### backend/tests/test_egress_proxy_lifecycle.py

目的: egress_proxy の終わり方を守る: SIGTERM（無視を引き継いでいても）で止まり、親が死んだら止まる。 目的: 試験の補助として起こした proxy が、止める合図・親の死で確実に終わる（残らない）。 根拠: 2026-12-01 試験の後に egress_proxy が 12 本残り、SIGTERM でも止まらなかった（docs/ISSUES.md）。 SIGTERM を無視する設定は exec をまたいで引き継がれるので、起動時に既定へ戻す。

- `test_sigterm_stops_proxy_even_when_the_parent_ignored_sigterm`
- `test_proxy_stops_when_its_parent_is_killed`
- `test_tcp_port_option_also_listens_on_loopback_and_stops_with_the_proxy` — 目的: `--tcp-port` で loopback のポートでも許可リスト proxy が待ち、許可外を断る。止める合図で終わる。

### backend/tests/test_egress_unify.py

目的: 外への HTTP の出口を egress の 1 か所へ寄せたことの試験（2026-11-29 利用者「ルート・機能・ゲートウェイの統合も最適化して適用して」）。 目的: - Workflow の http.request・ダウンロード・webhook ノードと通知の Webhook が、内部のアドレス（ループバック・プライベート・ リンクローカル＝クラウドのメタデータ）へ届かないこと。リダイレクトで内部へ向かう先も断つこと。 - 秘密の会話のスコープ（守るデータの実行も同じスコープ）では、通信の前に止まること。 - LAN の機器を呼ぶ正当な使い方は、管理者の設定（egress.lan_allowed_hosts）だけが許し、ワークフローの定義では広げられないこと。 設定でもループバック・メタデータ・公開の範囲（0.0.0.0/0）は許せないこと。 - 外部の正当な宛先は通ること。 - 取得先が決まっているもの（GitHub・Hugging Face・Docker Hub）は、https・許可ホストだけ。リダイレクトの各段も検査すること。 外へは出ない（相手はローカルの試験サーバー・MockTransport。名前の解決は差し替え）。 根拠: 2026-11-29 利用者「ルートマップの安全最適化及び処理最適化」。docs/route-consolidation.md §7、`./deck.sh route-verify` の KNOWN_GAPS（高: nodes の http 系 3 ノード・中: 通知の Webhook）。

- `test_http_request_node_refuses_internal_addresses`
- `test_webhook_node_refuses_internal_addresses`
- `test_download_node_refuses_internal_addresses`
- `test_http_request_node_refuses_redirect_to_internal` — 外部（公開とみなす名前）が 302 でクラウドのメタデータへ向けても、各段の検査で断つ。以前は follow_redirects=True で届いた。
- `test_download_node_refuses_redirect_to_internal`
- `test_http_request_node_follows_safe_redirect_and_returns_body`
- `test_http_request_post_becomes_get_on_303`
- `test_webhook_node_posts_to_external`
- `test_webhook_node_does_not_follow_redirects`
- `test_download_node_saves_external_file`
- `test_nodes_stop_in_confidential_scope` — 秘密の会話・守るデータの実行（同じスコープ）では、通信の前に止まる。サーバーには届かない。
- `test_node_config_cannot_widen_the_lan_allowlist` — ノードの設定（利用者・LLM が書く）に allow_lan などを足しても、内部へは出られない。許可は管理者の設定だけ。
- `test_notification_webhook_refuses_internal_addresses`
- `test_notification_webhook_reaches_external_and_not_in_secret_scope`
- `test_notification_webhook_does_not_follow_redirect_to_internal`
- `test_lan_policy_allows_only_listed_lan_hosts`
- `test_lan_policy_cannot_open_loopback_metadata_or_everything`
- `test_lan_policy_does_not_widen_ports_for_public_hosts`
- `test_empty_lan_policy_equals_default`
- `test_config_lan_allowed_hosts_is_validated`
- `test_configured_lan_policy_reads_admin_config`
- `test_redirect_target_resolves_relative_location`
- `test_redirect_target_ignores_non_redirects`
- `test_pinned_get_sync_requires_https_and_allowed_host`
- `test_pinned_get_sync_checks_every_redirect_hop`
- `test_pinned_get_sync_follows_to_allowed_cdn_and_enforces_limit`
- `test_pinned_get_sync_http_error_is_oserror`
- `test_pinned_get_sync_stops_in_confidential_scope`
- `test_pinned_client_checks_redirect_hops`
- `test_hf_search_client_is_pinned_to_hugging_face` — 検索の「次のページ」の URL が別のホストでも、トークンつきの要求は出ない。
- `test_private_ok_policy_for_hub_and_health_blocks_only_metadata`
- `test_private_ok_policy_is_not_external_but_public_is_stopped_in_secret_scope`
- `test_pinned_get_sync_reads_a_streamed_body_that_arrives_after_the_headers` — 本文が後から流れてくる（読み込み済みでない）応答も最後まで読める。
- `test_pinned_download_sync_keeps_the_gate_and_the_limit` — 上限つきで流して書く取得が、宛先の検査（https・許可ホスト）を通り、大きすぎれば止まり、既にある物を黙って上書きしないこと。
- `test_pinned_download_places_a_file_only_after_size_and_sha256_match` — 非同期の取得は、大きさと SHA-256 が合ったときだけ置き、失敗しても前の物と途中の物を残さない・壊さないこと。

### backend/tests/test_electricity.py

目的: PSU 電力読み取りと電気代積算のテスト。

- `test_hwmon_detection_varies_number`
- `test_hwmon_absent`
- `test_label_case_and_space`
- `test_invalid_power_rejected`
- `test_unit_conversion_zero`
- `test_day_boundary_split`
- `test_trapezoidal_and_efficiency`
- `test_cost_24h` — DC74W・効率85%・35.69円/kWh・24h → 約74.57円。
- `test_accumulator_integrates_and_skips_gaps`
- `test_llm_energy_counts_only_while_an_llm_works` — LLM が処理していた区間だけ、PC 全体の電力を LLM の電気代へ数える。日別に JSON へ残す。
- `test_llm_energy_reloads_from_file`
- `test_llm_energy_reload_skips_a_broken_day`
- `test_llm_average_shows_even_after_a_few_seconds` — 4 秒だけ処理した日でも、平均（電力量 ÷ 時間）と ¥/h を出す。
- `test_config_validation`
- `test_overview_includes_power`

### backend/tests/test_engine_v2.py

目的: エンジン v2（並列/合流/リトライ/エラー分岐/承認/シークレット）と新 API のテスト。

- `test_parallel_fanout_runs_concurrently` — 独立した 2 本の待機（0.3 秒）が並列なら合計 ~0.3 秒で終わる。
- `test_join_all_waits_for_both_inputs` — join=all のノードは両方の入力が終わってから 1 回だけ実行される。
- `test_control_merge_modes_collect_direct_upstreams`
- `test_retry_then_success_counts_attempts` — 初回失敗 → リトライで成功（file.read: リトライ待ちの間にファイルを作る）。
- `test_on_error_branch_routes_to_error_edge` — error edgeへredact済み標準Error Contextを渡す。
- `test_timeout_uses_dedicated_route_and_keeps_error_fallback_compatible`
- `test_on_error_continue_proceeds`
- `test_secrets_template_rendering`
- `test_secrets_api_crud`
- `test_versions_snapshot_and_restore`
- `test_test_node_endpoint`
- `test_webhook_trigger_fires` — webhook トリガー: トークン一致で起動し、CSRF ヘッダーなしでも通る。
- `test_system_trigger_uses_published_definition_and_redacts_payload` — system triggerは公開版で選択し、内部イベントの秘密値をcontextへ残さない。
- `test_flow_call_subflow` — flow.call: サブフローを実行し signal.display の値を受け取る。
- `test_approval_gate_approve_and_reject` — human.approvalは承認者とmessageを表示し、approve APIで再開する。
- `test_human_approval_timeout_uses_timeout_route`
- `test_human_form_cancel_and_timeout_use_typed_error_routes`
- `test_human_approval_rejects_wrong_assignee`
- `test_jobs_api_lifecycle` — ジョブ基盤: 作成 → 進捗 → 完了が API で追える。

### backend/tests/test_event_loop_offload.py

目的: 重い同期処理を event loop の上で走らせていないことの試験。 目的: 画面の応答（event loop）を止める重い同期処理が、loop の外で動くこと。 診断で、loop のスレッドが manifest の読み込み・DB・subprocess・SSL コンテキストの生成で 数秒止まっていた。重い関数をわざと遅くし、その間に loop の別のタスクが進むことを確かめる。 根拠: 2026-11-23 の本番の診断（直近 24 時間）で、Add-on の見張り 6.1 秒・Workflow の回復 2.9 秒・ランタイムの状態 3.0 秒・ SSL の生成 2〜3 秒など、画面の応答が数秒ずつ止まっていた。 2026-11-29 の本番の診断で、ローカル LLM の一覧（local_llm.list_instances・find）・端末の接続（tmux の subprocess）・ podman の image 確認・ライブラリの版（subprocess）・HF 取得の前処理（stat・unlink）・リソースの snapshot が async の入口から直接呼ばれ、loop を最長 3.7 秒塞いでいた（docs/ISSUES.md）。頻繁には変わらない subprocess の結果 （image_exists・_python_lib_version）は短い時間だけ覚え、変更の操作で捨てることも確かめる。

- `test_manifest_load_is_cached_until_file_changes`
- `test_addon_health_poll_does_not_block_loop`
- `test_pause_recovery_does_not_block_loop`
- `test_runtime_environment_probes_run_off_loop`
- `test_shared_ssl_context_is_reused`
- `test_local_llm_health_map_and_ensure_ready_run_lookup_off_loop`
- `test_terminal_acquire_async_opens_connection_off_loop`
- `test_image_exists_is_remembered_and_dropped_on_change`
- `test_python_lib_version_is_remembered_and_dropped_on_install`
- `test_package_release_status_reads_status_off_loop`
- `test_resource_snapshot_reads_provider_reservations_off_loop`
- `test_vram_gate_reads_the_card_off_the_loop` — 起動前の空きの確認（sysfs・ファイルの大きさ）が event loop を塞がない。

### backend/tests/test_every_entry_is_guarded.py

目的: 外から届く全部の入口が、だれか分からない相手を断る。 目的: 認証を付け忘れた入口（HTTP・WebSocket）を、足したその日に見つける。ログインを要らないことにしている入口は、理由と返事をここに書いた物だけ。 根拠: 2026-12-23 安全の点検。約 1,000 の入口を 1 つずつ見て漏れは無かったが、付け忘れを止める試験が無かった。 対象: file:backend/app/main.py, file:backend/app/security/deps.py, file:backend/app/addons/proxy.py, file:backend/app/project_lab/webview.py 評価: 組み上がった本体から入口を全部取り出し、本当に要求を送る（1 件でも一覧に無い入口が 401 以外を返せば不合格）。

- `test_every_http_entry_refuses_a_stranger`
- `test_every_change_needs_the_screen_header_or_another_key` — ログイン中のブラウザへ、別のサイトから要求を出させても何も変わらない。
- `test_every_change_names_the_permission_it_needs` — ログインしているだけの利用者（閲覧だけの役割を含む）が変えられる入口は、理由を書いた物だけ。
- `test_every_websocket_refuses_a_stranger_before_it_opens`
- `test_every_cookie_websocket_refuses_another_site` — 別のサイトの画面から、ログイン中の Cookie でつながせない（WebSocket には専用の header が付けられないので、Origin で見る）。
- `test_every_websocket_opens_for_someone_who_is_signed_in` — 目的: 関所や権限を router に付けたとき、その下の WebSocket が内部の誤りで開かなくなるのを見つける。
- `test_no_websocket_is_under_a_dependency_that_needs_an_http_request` — 同じ事を、作りの側から全数で見る。WebSocket の入口に付いた依存（入れ子も）が Request を取るなら、必ず落ちる。

### backend/tests/test_explicit_knowledge_query.py

目的: Explicit lexical operators must survive retrieval and document ranking.

- `test_fts_explicit_and_natural`
- `test_explicit_never_uses_vector_or_graph`

### backend/tests/test_fake_addon_harness.py

目的: 目的: 試験用の偽 Add-on（manifest・健康状態・GPU Job）が正しく動き、Add-on の試験の土台として使えること。 評価: 偽 Add-on の manifest は有効で、健康状態と部分的な可用性を再現し、偽の GPU Job は完了・取消できる。 対象: feature:addons

- `test_fake_addon_manifest_is_valid`
- `test_fake_addon_health_states_and_partial_availability`
- `test_fake_gpu_job_completes_and_can_be_canceled`

### backend/tests/test_fan_control.py

目的: ファン制御 v2（PID）の、実機を使わないテスト。 目的: 2 方式の設定・旧設定の引き継ぎ・ファームウェアへ書くカーブ・故障時の安全側の動き・helper の許可範囲を守る。 根拠: 2026-11-17 に 4 方式・7 プリセットから作り直した（docs/design-amd-smart-fan.md）。helper・SMU14・起動時の テストは旧版から引き継いだ（R9700 の実機で踏んだ不具合）。

- `test_curve_is_flat_to_the_hotspot_limit_then_full` — ファームウェアのカーブ: 上限までは制御の出力で一定、上限 +1°C で最大。アプリが止まっても上限での最大は残る。
- `test_over_the_limit_goes_to_full_speed_at_once` — 上限を超えたら、なめらかさの上限を待たずに最大回転（どの方式でも）。
- `test_old_settings_are_carried_over` — 旧版の設定（本番の curve_r9700・温度追従）から引き継ぐのは有効/無効・GPU・最低回転・マージンだけ。
- `test_v068_settings_with_the_old_default_ti_get_the_new_default` — v0.68 で保存した設定は、画面が既定の Ti 50 秒も一緒に書いていた。今の既定（80 秒）へ。手で変えた値は残す。
- `test_margin_below_two_degrees_is_rejected`
- `test_history_records_limits_targets_and_fan`
- `test_control_ticks_every_half_second_and_records_every_second` — 2026-12-09 利用者「0.5 秒刻みで制御」「1 秒毎に記録」。制御は毎回、記録は 1 秒に 1 回。
- `test_autotune_requires_control_and_an_llm`
- `test_autotune_cancel_during_verify_restores_settings_and_stops_load` — 確認のために仮に保存した値は、中止したら元に戻る。負荷役も止める。
- `test_missing_sensor_stops_and_resets`
- `test_zero_rpm_under_heat_trips_fault`
- `test_disable_restores_firmware_auto`
- `test_unusable_firmware_range_is_not_enabled`
- `test_limits_cannot_exceed_reported_critical_margin` — 上限温度はハードウェアの crit − 5°C を超えられない。
- `test_settings_reject_untrusted_names_and_bdf`
- `test_helper_rejects_unsafe_curve_and_bad_path`
- `test_helper_commits_five_points_and_reset`
- `test_explicit_restore_retries_pending_auto_failure`
- `test_unexpected_temperature_read_error_fails_closed`
- `test_helper_zero_rpm_control_uses_fixed_nodes_and_stop_temp`
- `test_helper_refuses_zero_rpm_when_stop_temperature_is_unsafe`
- `test_reset_restores_curve_when_zero_rpm_node_is_unadvertised` — 実機R9700: fan_zero_rpm_enable は存在するが中身が空で、書くとEIO。
- `test_reset_still_fails_when_advertised_zero_rpm_cannot_be_restored`
- `test_helper_accepts_firmware_minimum_but_not_below`
- `test_rejected_auto_restore_stops_retrying_and_asks_for_reboot` — 実機R9700: SMUがリセットを拒否すると以後のOD書き込みは再起動まで全て失敗する。
- `test_smu14_never_resets_on_disable_fault_or_shutdown` — 利用者の判断: R9700(SMU 14)ではリセットを一切使わず、最後のカーブを保持する。
- `test_non_smu14_still_returns_to_firmware_auto`
- `test_helper_refuses_reset_on_smu14_and_skips_revert_on_failed_apply`
- `test_startup_mode_after_pc_boot` — PC起動後に保存設定を自動で再適用するか、GPU標準のまま起動するかを選べる。
- `test_legacy_settings_default_to_reapplying_on_boot`

### backend/tests/test_fan_core.py

目的: ファン制御 v2 の本体（fan_core）のテスト。 目的: PID（＋電力の先読み）が、利用者の要件どおりに動くことを模擬と単体の入力で確かめる。 - 休みから急に全力: 上限を超えず、緊急の最大回転に入らない - 上限を超えたら即座に最大回転。目標まで下がるまで保持 - 温度の上がりを遅らせずに見る（遅らせた版は実機で 93〜95°C まで行き過ぎた） - 上乗せ（積分）は休み中・緊急中に動かさず、熱モデルへ保存して再起動後も引き継ぐ - 外気温が 17°C 上がっても（冬に学んだ熱モデルのまま）、上乗せで目標に戻り上限を超えない 根拠: 2026-11-17・18 利用者の指示（温度マップは外し PID だけ、回転の振れは気にせず温度を一定に、 外気温 37°C まで）。熱モデルは R9700 の実測（data/amd-fan-model.json、210 W 上限）。

- `test_sudden_full_load_stays_inside_the_limit` — 休みから急に全力でも、上限を超えず緊急の最大回転に入らない。
- `test_over_the_limit_is_full_speed_until_back_at_the_target`
- `test_rising_temperature_is_seen_without_delay` — 上がる温度は遅らせない: 中央値の窓（3 回）がそろえば誤差に出る。下がる側だけゆっくり。
- `test_integral_is_kept_while_idle_and_during_an_emergency` — 上乗せ（先読みの不足分）は、休み中と緊急の最大回転の間に動かさない。
- `test_integral_is_saved_in_the_model_and_restored_after_a_restart`
- `test_hot_summer_with_a_winter_model_stays_near_the_target` — 外気温が 17°C 上がっても（熱モデルは冬のまま）、上乗せで目標近くに戻り、上限を超えない。
- `test_tune_uses_the_strong_simc_gains` — 自動調整の効き具合: Kp は閉ループの時定数を遅れ時間と同じにした SIMC（R9700 で約 2.5）、
- `test_without_a_thermal_model_the_pid_still_follows_the_target` — 熱モデルがまだ無い（先読みなし）でも、PI だけで目標へ向かって回転を上げる。
- `test_after_an_emergency_the_slow_descent_does_not_inflate_the_integral` — 緊急の最大回転の後、回転をゆっくり下げている間（冷えて見える）に上乗せを動かさない。
- `test_a_too_large_integral_comes_back_down_under_load` — 上乗せが大きすぎて、負荷中でも回転を下げきって冷えすぎているなら、ゆっくり減らす（冷えたまま残さない）。
- `test_idle_is_judged_from_the_raw_power_not_the_slow_feedforward_power` — 休み（上乗せを動かさない）は生の電力で判定する。先読みの電力はゆっくり下げてあるので、休みでも高く見える。
- `test_without_a_power_reading_the_integral_still_works` — 電力が読めないときも、休みとみなして上乗せを止めない（P だけの制御にならない。レビュー指摘）。
- `test_light_load_at_minimum_fan_does_not_inflate_the_integral` — 軽い負荷で最低回転・目標よりずっと下のとき、上乗せを上へ寄せない（レビュー指摘: 最低で寄せると +6% 膨らむ）。

### backend/tests/test_fan_log.py

目的: ファン制御の診断の記録（fan_log）と、記録からの作り直しのテスト。 目的: 2026-11-18 利用者の依頼「温度を診断に記録して、PID が逸脱したとき長い自動調整をせずに直したい」 「全部記録すると容量がパンクするので、AI に読み込める程度の容量に」を満たすこと。 - 3 秒ごとの値を 1 分 1 行にまとめる（1 日分でも AI が読める大きさ）。2 日より古い記録は消す - 目標 +2°C が 60 秒続いたときだけ逸脱として数える（全力の始まりの一瞬は数えない）。緊急も数える - 記録の「全力で落ち着いた 3 分」「休みで落ち着いた 3 分」から、熱モデルとゲインを作り直せる - 自己診断は、逸脱や緊急があれば「記録から作り直す」を勧める 2026-12-09 利用者「記録は温度変動とファンの回転数の記録。診断や再調整に使う」「メモリへ、50MB 程度まで」「1 秒毎に」: - 1 秒ごとの値をメモリの輪（固定長 80 バイト）へ。50 MB で 約 7.5 日。いっぱいになったら古いものから上書き - 画面のグラフは同じ記録を 3 秒へ間引いて返す。取り出しは CSV（AI・表計算へ渡す形）

- `test_one_row_per_minute_and_a_day_fits_an_ai_context`
- `test_deviation_needs_a_minute_over_target_and_emergencies_are_counted`
- `test_old_logs_are_pruned`
- `test_refit_rebuilds_idle_points_and_gain_from_the_log`
- `test_refit_needs_idle_and_loaded_records`
- `test_selftest_recommends_refit_after_deviations`
- `test_summary_counts_loud_minutes_while_cold_and_selftest_warns` — 2026-12-09 本番: 回転 100% なのに hotspot は目標より 10°C 以上低い分が続いた（先読みの回しすぎ）。
- `test_memory_record_holds_about_a_week_in_50mb` — 50 MB・1 件 80 バイトで、1 秒ごとなら 7 日以上持てる（dict で持つと 1 日も持てない）。
- `test_memory_record_overwrites_oldest_and_reads_since`
- `test_memory_record_exports_csv`

### backend/tests/test_fan_pid.py

目的: PID fan control, thermal-model feedforward and auto-tune (no hardware).

- `test_fan_for_interpolates_and_extrapolates`
- `test_fan_for_does_not_go_full_when_the_high_end_is_flat` — 本番の熱モデル（2026-12-09）: 60〜70% の hotspot の熱抵抗が平ら。足りない分で 100% を返さない。
- `test_simc_gains_are_bounded_and_calm`
- `test_pid_raises_when_hot_and_antiwindup_holds_at_max`
- `test_single_noisy_reading_barely_moves_the_output`
- `test_overshoot_ramps_to_full_speed` — 目標+2°Cから+5°Cで100%まで線形に上げる（以前は+5°Cで即100%）。
- `test_autotune_staircase_identifies_model_and_gains`
- `test_feedforward_settles_plant_at_target_after_tuning`
- `test_autotune_aborts_without_enough_points_when_overheating`
- `test_model_json_roundtrip_rejects_garbage`
- `test_pid_asymmetric_pv_filter_retains_cooling_dips_without_slowing_rise`
- `test_pid_ema_does_not_change_raw_median_safety_input`
- `test_ceiling_firmware_backstop_respects_hardware_range`
- `test_production_model_feedforward_is_not_starved_below_the_measured_range` — 本番の熱モデル（50〜70% だけ測った点）で、軽い局面の先読みが少なすぎないこと。

### backend/tests/test_fan_plant.py

目的: 熱の模型（2 段）をプロジェクトに持ち、最適化に使い、本番の 1 秒ごとの記録から当てはめ直せること。 目的: 2026-11-18 利用者「熱モデルもプロジェクトに書き込んでファン制御の最適化に使えるようにし、更新したら新しい ものに更新することとして」「ファンの制御周期が遅い気がする」。

- `test_the_r9700_model_is_packaged_and_chosen_by_pci_id`
- `test_fit_recovers_a_known_plant_from_one_second_samples`
- `test_raw_log_round_trip_and_keeps_two_hours`
- `test_minute_log_with_an_old_header_is_upgraded_before_appending` — 列（floor・rsv）を足したので、今日の古い見出しのファイルに足すと列がずれていた。書き直してから足す。
- `test_tune_optimizes_gains_on_the_plant_and_keeps_the_centre_when_differences_are_noise`
- `test_a_predicted_overshoot_raises_the_fan_to_the_peak_power_level_without_teaching_the_integral` — 全力に戻ると間に合わないと予測したら、最大電力で目標を保てる回転まで先に上げる（利用者の案 2026-11-18）。
- `test_refit_uses_the_longest_run_and_checks_on_held_out_data`

### backend/tests/test_fan_two_stage.py

目的: 実機に当てはめた 2 段の熱の模型（app/monitoring/plant_models/amd-r9700.json）で、ファン制御が緊急の最大回転に 入らないことを確かめる。 目的: 2026-11-18 利用者「温度がオーバーした」「模擬で確かめてマージン 5 度でゲイン調整できると良い」 「またファンがオーバースピードした。運転中も室温が微妙に上がるのと、電力負荷が急変した際はフィードフォワードを」 「熱モデルもプロジェクトに書き込んでファン制御の最適化に使えるように」。 - 記録した実際の電力の流れ・全力と休みの繰り返し・休みから全力を、外気温そのまま／+10°C で流す - LLM らしい負荷（軽い局面と重い局面を行き来する。14:26 の本番はこの形で、負荷中に回転を下げすぎた） - 上乗せは本番と同じく育った状態から（全力 15 分の慣らし）。制御は本番と同じ 3 秒ごと

- `test_margin_five_holds_without_emergency_on_the_fitted_r9700_model`
- `test_llm_like_load_holds_margin_five_without_emergency` — 軽い局面と重い局面を行き来する負荷で、マージン 5°C・外気温 +4°C から運転中に +3°C でも緊急の最大回転に
- `test_a_hotter_gpu_holds_margin_six_under_llm_load` — 模型より熱くなりやすい GPU（ダイ ×1.3・放熱 ×1.15）でも、マージン 6°C なら入らない（本番の今の設定）。

### backend/tests/test_feature_auto_update.py

目的: オプション機能の自動更新（1 日 1 回、決めた時刻に）。 目的: 時刻を過ぎたらその日に 1 回だけ、使われていないときに更新すること。対象は ControlDeck が導入した 壊れていない機能だけで、1 つの失敗で残りを止めないこと。根拠: 2026-11-20 利用者の依頼 「オプション機能を 1 日 1 回、時間を決めて自動でバージョンアップ。ボタンと時間設定を付けて」。

- `test_off_by_default_and_time_is_validated`
- `test_runs_once_a_day_after_the_time`
- `test_waits_while_in_use`
- `test_updates_only_managed_healthy_features_and_keeps_going`
- `test_api_routes_are_not_taken_by_feature_actions` — /features/auto-update は /{feature_id}/{action} に取られない（固定のパスを先に置く）。
- `test_an_isolated_copy_updates_features_only_when_chosen` — 目的: 隔離したまま使い続ける本体でも、更新を許した起動ならオプション機能の自動更新が動く。検証用の起動では動かない。
- `test_a_resident_addon_is_not_restarted_for_the_same_version` — 常駐する拡張（release-bundle）は、公開されている版が変わった時だけ入れ直す。

### backend/tests/test_feature_boot_restore.py

目的: 目的: 起動時に、有効だった機能のサービスを 1 度だけ復元し、データを変えず、失敗を他へ波及させないこと。 評価: 有効な導入を 1 度だけ復元しデータは変えない。Add-on の opt-out は古い flag より優先。停止中を直し既存の grant を保つ。無効な entrypoint は起動しない。未導入は再導入しない。1 つの失敗で他を止めず、失敗を修復と偽らない。 対象: feature:features-registry, file:backend/app/features

- `test_boot_restores_enabled_installation_once_without_changing_data`
- `test_boot_respects_addon_opt_out_even_with_stale_feature_flag`
- `test_missing_package_is_not_reinstalled`
- `test_running_service_is_not_rewritten_or_restarted`
- `test_enable_repairs_stopped_service_and_preserves_existing_grants`
- `test_start_failure_is_reported_without_changing_desired_state`
- `test_health_failure_is_not_misreported_as_repaired`
- `test_invalid_installed_entrypoint_is_never_started`
- `test_one_failed_feature_does_not_block_others`
- `test_the_services_only_restore_touches_nothing_else` — 目的: 隔離したまま使い続ける本体の起動でも、有効な機能のサービスを起こす。ほかの復元（統合済みの機能の片付け・作業場）はしない。

### backend/tests/test_feature_categories.py

目的: オプション機能の画面での分け方（用途で分ける）。

- `test_every_feature_has_a_known_category`
- `test_opencode_tools_are_grouped_with_opencode`
- `test_status_reports_the_category`

### backend/tests/test_feature_host_support.py

目的: 機能と拡張を Mac で開いたとき: 動くものだけ導入・更新でき、動かないものは短い理由だけを出す。 目的: Linux 用の配布物を Mac で選ばない・取りに行かないこと。動かない機能が、導入のボタン・まとめて導入・更新・ 毎日の自動更新・起動時の復元のどれにも出ないこと。Linux では表示の中身・選ぶ配布物・渡す命令が今までと同じこと。 根拠: 本番は Linux で動く。Mac（Apple シリコン）では、Forge は Mac 用の配布物が無く、Maya・Android SDK は 上流に Mac で動く物があっても AONEXIS の導入の手順が Linux 用だけなので、そのまま更新すると毎日失敗して通知が出続ける。 対象: feature:features-registry, file:backend/app/features/host_support.py 評価: OS の役を差し替えて両方を確かめる。取得・npm・pip・podman は動かさない（呼ばれたら失敗にする）。

- `test_linux_status_is_unchanged` — 目的: Linux の一覧に新しい項目を足さず、導入・更新を止めないこと。評価: 全機能で元の状態と同じ、理由は空。
- `test_mac_only_runtime_is_not_listed_on_linux` — 目的: Mac 専用の MLX を Linux の「機能と拡張」に出さず、名指しされても導入しないこと。
- `test_every_door_refuses_a_mac_only_runtime_on_linux` — 目的: 一覧に出ない MLX を Linux で名指ししても、どの口からも導入・更新・確認が始まらず、理由が返ること。
- `test_linux_only_features_are_never_fetched_on_mac` — 目的: Mac で動かないものは、理由を出し、取得の前に断ること。評価: 命令も配布物の取得も呼ばれない。
- `test_install_and_update_jobs_are_refused_on_mac` — 目的: 画面を通さずに頼まれても、Job を作らずに理由を返すこと。評価: 422 と理由。
- `test_bulk_install_skips_what_mac_cannot_install` — 目的: まとめて導入が、入れられないものを毎回失敗として残さないこと。評価: Node.js の無い Mac で npm の機能を選んでも対象に入らない。
- `test_auto_update_leaves_out_what_this_host_cannot_update` — 目的: 毎日の自動更新が、直らない失敗を繰り返して通知しないこと。評価: 理由の付いた機能だけ対象から外れる。
- `test_npm_features_need_node_and_leave_homebrew_alone` — 目的: npm の機能は Mac でも更新でき、npm が無い・Homebrew の物・書き込めない置き場のときだけ理由を出すこと。
- `test_feature_venv_uses_a_new_enough_python` — 目的: Mac の /usr/bin/python3（3.9）で作ると新しい版が入らないので、本体の python で作ること。Linux の命令は同じこと。
- `test_venv_left_by_the_old_python_is_rebuilt_on_mac` — 目的: 前の版が古い Python（3.9）で作って失敗した venv を使い続けず、作り直すこと。
- `test_system_packages_show_brew_on_mac` — 目的: Mac で apt の案内を出さないこと。評価: Homebrew の部品名の命令になり、文に sudo も apt も無い。
- `test_bundled_pdf_tools_need_no_brew_on_mac` — 目的: 同梱の道具（PDF と macOS の文字読み取り）で動く Mac に、要らない brew install を勧めないこと。
- `test_playwright_skips_the_ui_test_browsers_without_node` — 目的: Node.js の無い Mac でも、Workflow 用のブラウザは入れられること。評価: 画面の試験の分だけ対象外になる。Linux は従来どおり。
- `test_release_bundle_never_selects_a_linux_build_on_mac` — 目的: CPU の種類が同じ（x86_64）Mac でも Linux の束を選ばないこと。評価: Linux は選べ、Mac は配布物なしで止まる。
- `test_a_bundle_made_for_mac_is_offered_and_started_there` — 目的: Mac 用の束を配る Add-on は、Mac でも導入・更新・起動の復旧ができること。
- `test_boot_does_not_start_linux_bundles_on_mac` — 目的: Linux から写したデータに Forge が残っていても、Mac の起動のたびに失敗しないこと。評価: 起動を試さず、結果に残らない。
- `test_the_list_is_fresh_right_after_an_install` — 目的: 導入が終わった直後に、画面へ「未導入」と出さないこと。

### backend/tests/test_feature_map.py

目的: 機能マップ（backend/app/feature_map.py）が、コードの実際と食い違わないこと。 目的: 新しい API・画面・ファイル・オプション機能を足したのに、どの機能の持ち物か書き忘れると落とす（同じ仕事をするものを 探せる地図を、古くしない）。2 つの機能が同じパスを持つ・同じ経路が 2 回登録される・古い分類が残る、も落とす。 根拠: 2026-11-29 利用者「機能マップのようなものがあれば開発が効率的にならないか」。route_verify と同じ作り。

- `test_the_real_repo_has_no_unassigned_or_conflicting_items`
- `test_feature_map_doc_matches_the_code`
- `test_more_specific_pattern_wins_and_equal_ones_conflict`
- `test_api_longest_prefix_wins_and_same_prefix_is_ambiguous`
- `test_unassigned_and_duplicate_api_are_reported`
- `test_stale_known_gap_and_stale_patterns_fail`
- `test_a_known_gap_does_not_fail_when_it_still_applies`
- `test_private_addon_on_the_owners_pc_is_not_a_drift`
- `test_every_group_is_known_and_features_are_unique`
- `test_screens_come_from_the_route_table_with_navigation_names`
- `test_feature_map_api_requires_admin_and_matches_the_data`

### backend/tests/test_feature_search_tools.py

目的: 機能と拡張: 「検索と収集」の分類、Python ライブラリの機能（専用 venv）、更新ありの確認、まとめて導入。 目的: - Web 本文抽出（resiliparse）は分類「検索と収集」に出て、専用 venv に**版を固定して**入れ、更新で最新版へ上げること（本体の venv を汚さない）。 - 導入済みかは「専用 venv の Python でライブラリを import できるか」で決め、版を出すこと（壊れていれば再導入を促す）。 - pip・npm の機能でも PyPI / npm の最新版と比べて「更新あり」を出せること。 - 分類ごとの「まとめて導入」が、未導入の pip・npm の機能だけを 1 つの Job で入れ、失敗を結果に残すこと。 根拠: 2026-11-21 利用者「必要なコードやプラグインは、ControlDeck の設定の機能と拡張に導入ボタンと更新ボタンを付けて、 個別管理・一括導入・更新ができるようにすること」。docs/PLAN-web-collector.md §3。外部（PyPI）へは出ない（差し替え）。

- `test_web_extract_is_a_pinned_python_library_in_the_search_category`
- `test_broken_library_asks_for_reinstall`
- `test_update_check_compares_with_pypi`
- `test_install_all_in_a_category_runs_one_job`
- `test_search_category_lists_the_search_components` — 検索と収集に、検索エンジン（SearXNG・RustXNG）・本文抽出・JS ページ用のブラウザが並ぶ。
- `test_searxng_is_managed_by_its_setup_script_and_not_uninstalled_here`
- `test_browser_is_this_pcs_chrome_and_nothing_is_downloaded` — Web 収集のブラウザは、この PC の Chrome を使う（Playwright 用の Chromium を別に入れない）。
- `test_install_only_the_checked_features`

### backend/tests/test_features.py

目的: 目的: 機能の一覧が毎回の要求で探られず、少しの間覚えられること。 評価: status の一覧は短時間キャッシュされ、同じ要求のたびに systemctl を起動しない（/api/v1/meta の遅れの防止）。 対象: feature:features-registry, file:backend/app/features

- `test_the_feature_list_is_not_probed_on_every_request` — 一覧は少しの間だけ覚えておく。

### backend/tests/test_files_api.py

目的: 目的: ファイル API（一覧・アップロード・書庫・プレビュー・root の閉じ込め）が、範囲外・危険な書庫を拒否して正しく動くこと。 評価: root の外・symlink・root 自身の削除を拒否。アップロード・ダウンロード・再開つき転送が往復する。書庫の作成・展開は traversal・リンク・爆弾を拒否し部分展開を残さない。単一ルートの扱い（strip_root）。メディアは Range 対応で危険な inline を拒否。導入済み Add-on の生成物置き場は assets だけ開く。 対象: feature:files, feature:addons, file:backend/app/files

- `test_roots`
- `test_mkdir_upload_download_roundtrip`
- `test_text_edit`
- `test_rename_copy_move_delete`
- `test_outside_root_rejected`
- `test_symlink_escape_rejected`
- `test_root_itself_not_deletable`
- `test_viewer_cannot_write`
- `test_trash_restore_and_permanent_delete`
- `test_resumable_upload_roundtrip_and_offset_guard`
- `test_resumable_upload_cancel`
- `test_archive_create_and_extract_roundtrip`
- `test_archive_extract_rejects_traversal_links_and_bombs_without_partial_output`
- `test_media_preview_supports_range_and_rejects_unsafe_inline_type`
- `test_archive_inspect_reports_single_root_for_project_zip` — AIが出力するzipは直下が1フォルダ。配置先名をそこから決められること。
- `test_archive_inspect_reports_no_single_root_for_flat_archive`
- `test_archive_inspect_rejects_broken_archive`
- `test_extract_with_strip_root_places_contents_without_doubling` — Project/Project/… にならずに配置されること。
- `test_extract_with_strip_root_rejects_multi_root_archive`
- `test_presets_list_codedev_and_installed_addon_libraries`
- `test_addon_library_is_hidden_and_closed_until_the_addon_is_installed`
- `test_installed_addon_opens_assets_only_not_the_rest_of_its_data`

### backend/tests/test_files_data_roots.py

目的: Files のルートに /data1tb・/data2tb（データディスクの根）を足したときの守り。 目的: - 根が存在すれば開始位置（presets）と許可ルートに出て、存在しなければ出ない。 - 根から辿っても、ControlDeck の data（DB・鍵・守る資料 knowledge の patents・standards・Add-on の認証情報）は 読むのも書くのも拒否。明示のルート（Add-on のライブラリ）の中だけは通る。 - 本番の checkout（app-strata・app-latest）は読めるが書けない（再起動・自動更新の後に任意のコードが動くのを防ぐ）。 - 秘密の拒否（~/.ssh など）は新しい根でも効く。判定は symlink・.. の解決の後で、根の外へ出られない。 根拠: 利用者の依頼（2026-11-30）「Files にて /data1tb、/data2tb をルートとして選択できるように」、 および「守る資料の置き場・DB・鍵は拒否のまま」。

- `test_existing_mount_roots_are_selectable_and_missing_are_not`
- `test_data_dir_is_denied_for_read_and_write_through_the_new_root`
- `test_explicit_addon_library_inside_data_stays_reachable`
- `test_production_checkout_is_read_only`
- `test_symlink_and_dotdot_cannot_reach_data_or_leave_the_roots`
- `test_home_secret_deny_still_applies_with_mount_roots`
- `test_every_place_in_data_is_denied_unless_listed_as_open` — 目的: data の中は、開けてよいと決めた所のほかは全部断る。新しい秘密の置き場を足しても、そのままでは読めない（全数）。
- `test_models_and_results_in_data_stay_usable` — 目的: 塞いだ後も、data の中のモデルと成果物は今までどおり選べる。
- `test_folder_holding_a_denied_place_cannot_be_taken_as_a_whole` — 目的: 拒否の場所を中に含むフォルダを、写す・動かす・名前を変える・消す・固める事で、中の秘密を外へ出せない。
- `test_recursive_file_operations_use_the_tree_check` — 目的: フォルダを中身ごと扱う処理が、入口だけの検査（resolve）に戻らない（全数）。
- `test_local_research_skips_denied_places_under_home` — 目的: 調べ物のコードの読み取りがホームを指しても、拒否の場所の中身を集めない。
- `test_backups_and_config_are_protected` — 目的: 本体のバックアップ（DB と鍵を含む）と DB の合言葉は読めず、設定は書けない（書けると許可ルートを広げられる）。
- `test_every_copy_of_the_database_password_is_protected` — 目的: DB の合言葉の控え（切ったときの database.env.disabled-…）と書きかけの一時ファイルも、開けない・書けない・中身ごと写せない。

### backend/tests/test_files_deny_list.py

目的: Files の拒否リスト。 目的: 秘密（認証情報・署名鍵・鍵の保存庫）は読むのも書くのも拒否し、本番の起動設定（systemd の unit・ シェルの rc・autostart）は書くのだけ拒否する。判定はパスの正規化（symlink・..）の後で行う。 根拠: 2026-11-29 全体の監査 §2.4（~/.claude・~/.codex・~/.keys・~/.config/gh などが読めた）。

- `test_secrets_are_denied_for_read_and_write`
- `test_data_key_store_is_denied`
- `test_systemd_units_and_shell_rc_are_write_only_denied`
- `test_deny_is_checked_after_normalization`
- `test_ordinary_files_still_work`
- `test_the_python_in_use_cannot_be_written` — 本体を動かしている Python（仮想環境と、その元）は、どこに置いてあっても書けない（2026-12-23 の再評価）。
- `test_the_github_cli_in_use_cannot_be_written` — 使っている gh と、そのリンク先の全部。同じフォルダの利用者の物は断らない。
- `test_the_install_folder_is_closed_wherever_the_data_is` — 導入先（CONTROL_DECK_ROOT。渡されていなければ、使っている仮想環境の隣に env.sh がある所）のプログラムと設定。data はこの試験では別の場所。
- `test_the_users_folders_beside_the_checkout_stay_writable`
- `test_a_shared_python_does_not_close_everything` — OS の Python や、ホームを含む場所が元のときは、Python そのものだけを断る。
- `test_every_place_trusted_for_gh_cannot_be_written` — git の守りが本物の gh とみなす場所のうち、ホームの中にある物は、どれも Files から書けない。
- `test_an_archive_cannot_make_a_denied_place` — まだ無い拒否の場所を、書庫の展開で作れない。
- `test_the_home_folder_is_never_the_install_folder` — ホームの直下の仮想環境と、利用者自身の env.sh があっても、ホームを本体の導入先とみなさない。

### backend/tests/test_flow_app.py

目的: Flow App（Workflow → 単一実行ファイル）の書き出しと実行。

- `test_portable_analysis_blocks_host_only_nodes`
- `test_exported_app_runs_standalone` — 生成した.pyzが、リポジトリ非依存の別プロセスとして実行できる。
- `test_binary_export_runs_without_python` — 単一バイナリは配布先にPythonが無くても動く（ビルド環境アドオン導入時のみ検証）。
- `test_binary_export_requires_addon`
- `test_export_rejects_non_portable_workflow`
- `test_flow_app_api_exports_downloads_and_deletes`
- `test_flow_app_capability_reports_supported_nodes`
- `test_bundle_sources_stay_in_sync_with_host_nodes` — 同梱するのは本体のnodes.pyそのもの。コピー元が消えたら書き出しは壊れる。
- `test_portable_llm_goes_through_egress_and_refuses_metadata_and_redirects` — 目的: 配布したフロー App の LLM ノードが、関所（egress.guarded_client）を通って出る。クラウドのメタデータの宛先は送る前に断り、

### backend/tests/test_frame_proxy_loop_safety.py

目的: Add-on の frame が event loop を止めないこと。 実測（2026-09-06）: モバイルで SonicForge を開くと 1 画面から何十本も同時に 要求が飛び、pool（既定 5+10）が空になった。async の endpoint から ORM を触ると 接続待ちは event loop の上で起きるので、1 本の要求ではなくプロセス全体が 30 秒止まり、systemd の watchdog に SIGABRT で落とされていた。3 日で 68 回。 止まった瞬間の stack: addon_frame_proxy (async) → user_permissions → user.role の遅延読み込み → sqlalchemy pool/queue.py:201 get   ← 接続待ちで同期ブロック 守るのは 3 点。権限の判定が問い合わせを起こさないこと、上流への往復の間 pool の 接続を抱えないこと、枯渇しても watchdog より先に諦めること。

- `test_reading_permissions_does_not_query` — 権限の判定で問い合わせが走らないこと。
- `test_the_session_is_handed_back_before_the_upstream_round_trip` — 上流へ行く間、pool の接続を抱えたままにしない。
- `test_waiting_for_a_connection_cannot_outlast_the_watchdog` — 枯渇しても落とされない。watchdog は 30 秒で SIGABRT を送る。

### backend/tests/test_gateway_cloud_stream_cleanup.py

目的: 目的: クラウド（OpenRouter など）への流し込み（stream）の応答が終わったとき、後片付けが例外を出さないこと。 根拠: 2026-11-29 本番のログで、クラウドの流し込みの応答が終わるたびに `NameError: name 'release_all' is not defined` が出ていた（ローカルのモデルの処理の中にだけある関数を、クラウドの後片付けから呼んでいた）。

- `test_cloud_stream_finish_does_not_raise`

### backend/tests/test_gateway_cold_start.py

目的: Concurrent gateway calls must remeasure after a shared model starts.

- `test_overlapping_cold_calls_remeasure_after_shared_start`
- `test_interrupted_startup_waiter_does_not_hold_the_model_lock`
- `test_failed_model_start_releases_lease_and_allows_the_next_call`

### backend/tests/test_gateway_infer.py

目的: ゲートウェイの埋め込み・reranker・音声認識・音声合成の口（gateway_infer）と、ノードへの振り分け・守り・内部の呼び出し側。 目的: (1) POST /llm/v1/embeddings（OpenAI 互換）・/rerank（Cohere／Jina 互換）・/audio/transcriptions・/audio/speech の形と、ゲートウェイの鍵（Bearer） (2) この機械で動かすときは llm_admission の受け入れを通ること（呼ばれたらロードする方式は ensure_ready のまま） (3) 登録したノードへの振り分け（チャットと同じ node_router）。埋め込みは次元の違うノードへ振らない（索引が壊れる） (4) 守る資料（機密の印・音声）は手元（home_lan）のノードだけ。external へは出さず、全部落ちていれば 503 (5) rag・時計・音声入力は、この機械で使えるなら今までの道、無いときだけノード（同じ結果） 根拠: 2026-12-05 API サーバ化の点検（司令塔が Mac でも推論 PC の bge-m3・ruri・Parakeet・Supertonic を使う）。 対象: feature:ai-gateway, file:backend/app/models_mgmt/gateway_infer.py, file:backend/app/models_mgmt/node_router.py 評価: 模擬のノード・模擬のランタイム（別ポートの実 HTTP サーバ）。実モデルは呼ばない。

- `test_all_four_need_the_gateway_key`
- `test_embeddings_local_shape_admission_and_dim_learning`
- `test_rerank_local_cohere_jina_shape`
- `test_rerank_gpu_ruri_worker_path`
- `test_speech_local_formats_and_voice_fallback`
- `test_transcriptions_local_and_size_limit`
- `test_models_infer_listing_is_separate_from_chat`
- `test_embeddings_routed_to_node_with_node_key`
- `test_embeddings_never_go_to_a_node_with_another_dimension`
- `test_unadvertised_dimension_is_checked_on_the_answer`
- `test_protected_requests_only_reach_hand_nodes`
- `test_rerank_and_audio_routed_and_audio_is_always_protected`
- `test_rag_embed_uses_node_when_machine_lacks_model_and_matches_direct`
- `test_rag_embed_same_machine_keeps_the_existing_road` — 同じ機械にあるモデルは今までの道（ensure_ready → post_llm）。ノードは見ない。
- `test_rag_rerank_falls_back_to_node_only_without_local`
- `test_asr_and_tts_internal_use_node_only_when_not_installed_locally`
- `test_same_machine_overhead_is_negligible` — 速さ: 同じ機械の埋め込みで増えるのは remote 判定 1 回だけ（nodes.json は更新時刻が同じなら使い回す）。

### backend/tests/test_gateway_reuse_instances.py

目的: P1: ゲートウェイの要求の中でインスタンスの一覧を使い回す（設定 gateway_reuse_instances・既定は切）。 目的: ① 切のときは今まで通り毎回引く ② 入のとき 1 秒だけ同じ引数の一覧を使い回し、呼び出し側が書き換えても元は壊れない ③ 起動・停止・載せ替え・アイドル解放で捨てる ④ 古い一覧で接続に失敗したら、一覧を捨てて起動を確かめ 1 回だけやり直す（切なら今まで通り失敗） ⑤ 1 要求の list_n が減る。 根拠: docs/design-llm-route-optimization.md の P1（上乗せの主因は list_instances の引き直し 5〜7 回）と、その危険（古い見取り図で 「載っている」と誤ると接続失敗）。

- `test_flag_off_lists_every_time`
- `test_flag_on_reuses_within_ttl_and_expires`
- `test_reused_list_is_a_copy`
- `test_state_changes_drop_the_reused_list`
- `test_ensure_ready_that_starts_a_model_drops_the_reused_list`
- `test_connect_failure_is_retried_once_after_dropping_the_list`
- `test_connect_failure_twice_is_not_retried_again`
- `test_connect_failure_with_flag_off_fails_as_before`
- `test_one_request_lists_fewer_times_with_the_flag_on`

### backend/tests/test_gateway_status.py

目的: 目的: ゲートウェイが「いま前景（人のチャット・OpenCode など）で使われているか」を GET /v1/status で返すこと。 背景（X-LLM-Priority: background）の要求は前景に数えず、数は例外・ストリームの送り終わり・切断でも必ず戻ること。 根拠: 2026-11-30 Noesis が推論 PC の LLM が空いているときだけ Radiance を載せて 8 並列で分析を流すために必要な契約。 数が戻らないと「ずっと使用中」になり背景の分析が永久に止まる。

- `test_foreground_and_background_are_counted_separately`
- `test_background_never_touches_foreground_time`
- `test_foreground_time_updates_at_start_and_end`
- `test_count_returns_when_the_request_raises`
- `test_stream_is_counted_until_the_last_chunk`
- `test_stream_count_returns_when_the_client_disconnects_before_reading`
- `test_stream_count_returns_when_the_body_stops_midway`
- `test_status_requires_the_gateway_key`
- `test_status_reports_counts_loaded_and_now`
- `test_status_is_relayed_when_an_upstream_gateway_is_configured`

### backend/tests/test_generation_provenance.py

目的: 目的: 生成の来歴（どのモデルの誰が出したか）の証明が、選んだ対象と実際に動く処理の一致を条件にすること。 評価: 動いているプロセスが選んだインスタンスと一致する。開始後に変えられたファイルや選択後に差し替わった設定は証明しない。projector・draft も同一性に含み、公開の同一性に別名・パス・pid を含めない。 対象: feature:llm-gateway, feature:models, file:backend/app/models_mgmt/ai_gateway.py

- `test_public_identity_contains_no_alias_path_or_pid`
- `test_files_or_config_swapped_between_selection_and_inference_rejected`
- `test_serving_process_must_match_selected_instance`
- `test_file_modified_since_process_start_is_not_attested`
- `test_optional_projector_and_draft_are_part_of_identity`

### backend/tests/test_gguf_lazy_footprint.py

目的: llama.cpp の GPU 見積りが、lazy（--lazy-mode auto）で GPU へ載らないテンソルを差し引くことを守る。 目的: Qwen4-35B-A3B（GGUF 36,007,915,136 バイト・N-gram の表 per_layer_token_embd が 14.1GB）を ファイルの大きさのまま 36GB と見ると、32GB の GPU では broker が即座に REJECTED にする（2026-12-04 本番・実測の VRAM は約 25.7GB）。 (1) 架空の GGUF（ヘッダだけ本物・本体は疎ファイル）で、lazy のテンソルの大きさを正しく読む。 (2) 見積りが 32GB の GPU の上限の内に収まり、broker の physically_possible を通る（直前は通らない）。 (3) 登録の上書き（gpu_footprint_gb）が最優先、別 GGUF の MTP は足す。 (4) 断ったときの文言に必要量・総量が入る。 根拠: 本番の実測（VRAM 25.7GB・MTP で +1.8GB）と、broker._physically_possible が floor_bytes と総量だけで断る実装。

- `test_lazy_tensor_bytes_reads_only_the_header`
- `test_qwen4_like_gguf_is_admitted_on_a_32gib_gpu`
- `test_override_wins_and_separate_mtp_is_added`
- `test_admission_failure_message_names_need_and_total`
- `test_qwen4_cold_load_is_not_rejected_on_a_32gib_gpu_and_other_runtimes_keep_the_old_peak` — 目的: 36GB の GGUF（lazy 14GB・別 GGUF の MTP 1.3GB・ctx 128k）が、cold load のピーク 1.75 倍（34.9GiB 要求）で
- `test_effort_only_template_is_found_in_the_header` — 目的: 思考を切れず強さだけを受けるモデル（Muse Glimmer 1.5）を見分けること。

### backend/tests/test_git_everyday_settings.py

目的: リポジトリの .git/config によくある設定 39 種類で、アプリの更新・git ノード・チーム・範囲の監査が、前と同じに動くか。 目的: 設定から別のプログラムを起こさせない守りが、普段の設定まで止めていないか。止まる物の一覧を固定し、増えたら（減っても）気づく。 根拠: 2026-12-23 の再評価。守りを入れたとき、gh の置き場や差分の表示の道具があるだけのリポジトリで、更新もチームも止まっていた。 対象: file:backend/app/security/git_guard.py, file:backend/app/gitrepos/service.py, file:backend/app/workflows/git_node.py, file:backend/app/commander/team_git.py, file:backend/app/board/scope_guard.py 評価: 道具は身代わり（中身を素通しする小さなプログラム）を置き、本物の git を動かす。守りを入れる前の版（2026-12-23 に同じ試験の measure で測った）では、 39 種類 × 4 つの使い方の 156 通りが全部動いた。今、止まってよいのは STOPPED だけ。

- `test_everyday_settings_work_as_before`
- `test_the_list_is_whole`

### backend/tests/test_git_failures_are_told.py

目的: git を動かせなかったことを、呼び手が「変更なし」「範囲の外なし」「見つからない」と言い換えない。 目的: 取得済みアプリ・Project Lab・担当範囲の監査・チームの画面と記録で、読めなかった理由が利用者へ届く。 根拠: 2026-12-23 の再評価。チームの git と同じ「失敗を空と読む」形が、git を呼ぶほかの場所にもあった。 対象: file:backend/app/gitrepos/service.py, file:backend/app/board/scope_guard.py, file:backend/app/project_lab/team_view.py, file:backend/app/commander/team_leader.py, file:backend/app/commander/teams.py, file:backend/app/commander/leader_mcp.py 評価: 本物の git を 5 通りで止め（test_team_git_keeps_work と同じ道具）、戻り値と記録に理由が出る。

- `test_saved_apps_tell_why_they_cannot_be_read`
- `test_saving_an_app_tells_when_files_could_not_be_added`
- `test_an_empty_repository_is_still_readable`
- `test_the_scope_audit_reports_what_it_could_not_check`
- `test_the_scope_audit_of_a_plain_folder_and_a_healthy_repository`
- `test_the_branch_of_a_claimed_task_is_known_even_when_git_is_stopped` — 枝の名前で担当範囲を引くので、読めないと監査ごと飛ばされる。
- `test_the_team_screen_tells_that_changes_could_not_be_read`
- `test_a_healthy_team_screen_has_no_error`
- `test_a_finished_team_says_what_was_left_behind`
- `test_deleting_a_team_returns_what_was_left_behind`
- `test_the_result_says_that_changes_could_not_be_read` — 読めなかった変更を「なし」にせず、直した後に取り込めるよう「取り込む」も残す。
- `test_the_leader_is_told_the_reason`

### backend/tests/test_git_guard.py

目的: git ノードとチームの git が、秘密を読まない・許可の外へ書かない・リポジトリの中の命令を動かさない。 目的: Files が断る場所の中身を git に読ませる手と、.git の中の設定・フックで別のプログラムを起こす手を、書き方に依らず塞ぐ。 根拠: 2026-12-23 の別チームの評価。危ない引数を並べて断る作りを、短い引数の束・`:(optional)`・`--no-index` のフォルダ・`%` の綴り・ 行き先の省略・core.fsmonitor で抜けられた。使える引数だけを許す表（workflows/git_node.py）と、設定の検査（security/git_guard.py）に替えた。 対象: file:backend/app/workflows/git_node.py, file:backend/app/security/git_guard.py, file:backend/app/commander/team_git.py 評価: 本物の git を動かす。秘密の文字が結果に出る・目印のファイルができる・断る場所に物ができる、のどれか 1 つで不合格。普段の書き方は全部成功する。

- `test_secrets_never_reach_the_result_or_the_history`
- `test_clone_never_writes_where_files_refuses` — 行き先は、自動起動のフォルダのような書き込みだけを断る場所でも断る。
- `test_an_omitted_clone_target_is_decided_from_the_address_and_checked` — 行き先を省いても、作られる場所を先に決めて確かめる。引数の値を行き先と取り違えない。
- `test_ordinary_commands_still_work`
- `test_ordinary_commands_work_in_a_linked_worktree_and_a_submodule`
- `test_settings_inside_the_repository_never_start_a_program`
- `test_hooks_never_run_neither_here_nor_at_a_local_peer`
- `test_a_paused_rebase_cannot_carry_a_command`
- `test_settings_cannot_name_a_file_or_a_place_that_files_refuses` — 設定の側から同じ事をする手: 文面のひな型・取り込みの引数・作業ツリーの場所・相手・相手の書き換え・借りている置き場。
- `test_a_link_planted_in_the_git_folder_is_not_read` — 途中のマージの文面を、拒否の場所へのリンクに替えても、commit の文面にならない。
- `test_add_commit_and_stash_do_not_pick_up_refused_places` — ホームそのものがリポジトリのとき、拒否の場所を履歴へ入れない・上書きしない。
- `test_a_bare_repository_planted_in_a_folder_is_not_used`
- `test_the_table_reads_values_exactly_as_git_does` — 値を取る引数を「取らない」と読むと、次の語が検査を抜ける。長い引数の全部で、本物の git と読み方が同じか。
- `test_every_git_setting_that_starts_a_program_is_known` — この版の git が知っている設定の名前の全部から、命令を値に取る物を拾い、検査が見分けるか（新しい版で増えたら気づく）。
- `test_every_git_setting_that_names_a_file_is_known` — 設定の名前の全部から、ファイルや場所を値に取りそうな物を拾い、検査が見るか、見ない理由がここにあるか（新しい版で増えたら気づく）。
- `test_settings_are_told_apart`
- `test_every_git_that_touches_a_users_folder_uses_the_same_guard` — チーム・アプリの更新・プロジェクトの一覧・範囲の監査も、作業フォルダの設定から命令を動かさない。
- `test_no_new_git_call_skips_the_guard` — git を直に起こす場所の全数。利用者・AI が書けるフォルダで動かすなら git_guard を通し、そうでない理由をここに書く。

### backend/tests/test_git_guard_speed.py

目的: git の守りの調べ物を減らしても、書き換えを見落とさない。 目的: 変わっていない設定と索引のために git を何度も起こさない。一方で、更新時刻や大きさが同じでも、中身が変われば必ず気づく。 根拠: 2026-12-23 の再評価。git 1 回ごとの調べ物が増え、status が 14ms から 104ms、サブモジュールのあるチームの 1 周が 0.5 秒から 14 秒になった。 更新時刻と大きさで控える案は、同じ長さで書き換えて時刻を戻すと抜けた。中身そのものを鍵にする。 対象: file:backend/app/security/git_guard.py, file:backend/app/workflows/git_node.py 評価: 起こした git の数を数える（時間は機械で変わるため）。書き換えの手ごとに、断りが出る。

- `test_an_unchanged_repository_is_asked_once_per_command`
- `test_submodules_cost_one_question_each`
- `test_a_rewrite_that_keeps_the_time_and_the_size_is_seen`
- `test_a_change_only_in_an_included_file_is_seen`
- `test_a_swapped_link_or_folder_is_seen`
- `test_a_submodule_added_with_the_index_time_kept_is_seen`
- `test_an_index_kept_in_two_files_is_never_remembered` — 索引の中身が 2 つのファイルに分かれているときは、片方が変わっただけでも気づく。もう片方の名前の書き方には依らない。
- `test_an_ordinary_index_is_remembered_even_with_the_word_link`
- `test_a_carriage_return_in_a_name_does_not_hide_the_settings` — 名前に CR のある取り込み先とサブモジュールも、git と同じ場所を見る。
- `test_a_folder_name_with_a_carriage_return_is_found`
- `test_no_reader_of_git_changes_line_breaks` — リポジトリの中の名前を判断に使う部品は、git の出力をバイトで受ける（text=True・splitlines は、名前の中の文字で行を分けてしまう）。
- `test_what_is_remembered_is_limited_by_size` — 設定のファイルが小さくても、読み取った結果は大きくなりうる。控える量は結果の大きさで区切る。
- `test_a_folder_name_with_a_line_break_does_not_hide_the_settings`
- `test_a_pipe_in_place_of_a_file_does_not_hang`
- `test_the_text_conversion_cache_is_not_a_program`
- `test_the_remembered_settings_hold_only_that_file` — 控えるのは、そのファイルに書いてある事だけ。取り込み先の中身まで一緒に控えると、取り込み先を直しても古い答えのままになる。

### backend/tests/test_git_merge_driver.py

目的: 生成物・追記の記録の docs が、本物の git rebase でぶつからずに合流できること（.gitattributes と merge driver `regen`）。 目的と根拠: 2026-11-29、docs/test-catalog.md・ROUTE-MAP.md・FEATURE-MAP.md（生成物）と implementation-status.md・ISSUES.md （先頭への追記）が rebase のたびにぶつかり、手で「main の版を取って作り直す」を 10 回以上した。一時のリポジトリで、2 つの枝が 同じ行を変えてぶつかる状況を本物の rebase で作り、driver で自動で解けること（driver が無ければぶつかること）を確かめる。

- `test_rebase_with_driver_resolves_generated_docs_and_keeps_both_appended_records`
- `test_rebase_without_driver_conflicts_on_generated_docs`
- `test_driver_merges_cleanly_when_only_one_side_changed`
- `test_register_and_configured`
- `test_gitattributes_points_every_generated_doc_at_the_driver`

### backend/tests/test_git_peers_and_paths.py

目的: git ノード: 確かめた相手・ファイルと、git が本当に開く物が同じ。止めすぎない。動かさなかったフックは知らせる。 目的: 相対パスの起点・URL の書き換え・設定が指すファイル・.git の中のリンクで、確かめた物と別の物を開かせない。普段使う道具の設定は通す。 根拠: 2026-12-23 の再評価。子フォルダからの相対パスと insteadOf で許可の外のリポジトリを取り込め、設定が指すファイルの中身が git のエラー文に出た。 逆に、AONEXIS 自身の checkout の gh や、差分の表示の道具があるだけのリポジトリを断っていた。 対象: file:backend/app/workflows/git_node.py, file:backend/app/security/git_guard.py, file:backend/app/gitrepos/service.py 評価: 本物の git を動かす。許可の外の秘密が結果・履歴・断りの文に出る、別のプログラムが動く、のどれかで不合格。普段の設定は全部成功する。

- `test_a_relative_peer_is_read_from_the_top_of_the_work_tree` — git は一番上へ移ってから相手を開く。子フォルダから数えると許可した場所に見える道で、外を開かせない。
- `test_an_ordinary_relative_peer_works_from_a_folder_below`
- `test_a_rewritten_address_is_checked_before_and_after`
- `test_every_remote_command_that_connects_checks_its_peer`
- `test_a_setting_cannot_name_a_file_that_files_refuses`
- `test_files_that_are_allowed_or_missing_do_not_stop_anything`
- `test_a_borrowed_place_is_read_the_same_way_as_git` — 中身を借りている場所の書き方が、git と同じに読めないなら断る。
- `test_a_link_inside_the_git_folder_is_not_read`
- `test_borrowed_places_and_paused_work_do_not_leak_their_lines`
- `test_well_known_settings_do_not_stop_git`
- `test_settings_that_only_look_well_known_are_still_refused`
- `test_the_diff_programs_are_switched_off_instead_of_refused`
- `test_signing_uses_the_users_program_not_the_repositorys`
- `test_the_checkout_of_this_program_is_not_refused` — AONEXIS 自身のリポジトリ（gh の置き場は導入先の bin）が、git ノードと一覧から見える。
- `test_hooks_that_did_not_run_are_told`
- `test_pushing_only_pointers_of_large_files_is_refused`
- `test_harmless_words_added_to_the_table`
- `test_a_clone_cannot_make_a_denied_place` — まだ無い拒否の場所を、clone で作れない。

### backend/tests/test_github_api.py

目的: 目的: api.github.com への問い合わせが共通の 1 か所（web_collector/github_api）を通り、(1) 同じ URL の返事を使い回して上限（認証なし 1 時間 60 回）を 減らし、(2) 上限の残りを記録して診断に出し、(3) 使い切ったら通信せず「何時に戻る」と名前つきで失敗し（古い返事があればそれで凌ぎ）、 (4) 設定のトークンは api.github.com にだけ付くこと。 評価: 偽物の GitHub（egress.pinned_fetch_sync の差し替え）だけを使い、本物へは出ない。使い回し・ETag の 304・403 の上限・戻る時刻・ 更新の確認の文面・release-check の原因表示・トークンの扱い・診断の判定を確かめる。 対象: file:backend/app/web_collector/github_api.py, file:backend/app/maintenance/release_check.py, file:backend/app/diagnostics/selftest.py 根拠: 2026-12-19 0 時ごろ、GitHub の認証なしの上限を使い切り、本体・Add-on・Strata・Maya-S・Sly-Radiance の更新の確認が一斉に EgressHttpError で 失敗した（`./deck.sh release-check` が 7 件不合格）。残りも原因も見えなかった。認証なしの 304 は上限に数えられることを実測した（認証つきだけ免除）。

- `test_same_url_is_reused_within_ttl_and_across_processes`
- `test_after_ttl_revalidates_with_etag_and_304_keeps_body`
- `test_always_revalidate_for_release_check`
- `test_rate_limit_is_recorded_and_exhaustion_is_named_with_reset_time`
- `test_stale_response_is_served_when_exhausted`
- `test_token_only_goes_to_github_api_and_has_own_budget`
- `test_update_checks_show_the_named_reason`
- `test_release_check_prints_the_cause_not_a_bare_http_error`
- `test_diagnostic_warns_on_exhaustion_and_low_remaining`
- `test_check_token_reports_without_exposing_value`

### backend/tests/test_gitrepos.py

目的: GitHub 管理サービスのユニットテスト（ネットワーク不要分）。

- `test_validate_rejects_bad_url`
- `test_validate_rejects_bad_name`
- `test_validate_accepts_typical`
- `test_name_from_url`
- `test_repo_path_rejects_outside`
- `test_status_and_save_and_revert`

### backend/tests/test_gpu_monitoring.py

目的: 目的: GPU の検出が、sysfs と CLI のどちらかが欠けても正しい GPU を選ぶこと。 評価: sysfs が完全なら CLI なしで優先し、不完全なら CLI へ戻る。VRAM が最大の GPU を選ぶ。 対象: feature:system, file:backend/app/monitoring

- `test_sysfs_provider_selects_gpu_with_largest_vram`
- `test_detect_provider_prefers_complete_sysfs_without_cli`
- `test_detect_provider_falls_back_when_sysfs_is_incomplete`

### backend/tests/test_gpu_runtime_addon.py

目的: アドオンとして管理するGPUランタイム（llama.cpp / Strata）。

- `test_catalog_registers_llama_and_strata`
- `test_status_reports_llama_backends_and_rocm_series`
- `test_status_reports_strata_terminal`
- `test_install_llama_targets_detected_backends_and_prefers_rocm`
- `test_install_llama_fails_clearly_without_a_usable_backend`
- `test_install_update_and_uninstall_strata`
- `test_uninstall_protects_llama_cpp` — llama.cpp を消すと登録済みモデルが全部起動できなくなる。アドオンからは消させない。
- `test_features_api_lists_gpu_runtimes`
- `test_strata_install_job_rejects_retired_track_option`
- `test_release_status_is_only_for_gpu_runtimes`

### backend/tests/test_gpu_tuning.py

目的: R9700 のコア周波数・電圧オフセット（疑似 sysfs。実機には書かない）。 根拠: 2026-11-18 利用者の依頼。対象の選別、符号と単位、片方だけ未対応、失敗時の復元、他の設定に書かないことを確かめる。

- `test_only_the_r9700_is_selected_and_negative_offsets_are_parsed`
- `test_core_and_voltage_change_independently_and_restore_only_what_changed`
- `test_the_preset_applies_both_offsets_and_never_sends_a_reset_or_other_settings`
- `test_out_of_range_and_unsupported_are_reported_separately`
- `test_a_failed_write_restores_the_values_before_it`
- `test_only_the_changed_item_is_restored`
- `test_a_read_failure_is_not_reported_as_missing_support`
- `test_helper_ready_needs_the_passwordless_rule` — 管理者は sudo -l コマンドが成功するので、それでは未導入を見分けられない（2026-11-18 実機）。
- `test_previous_values_do_not_survive_a_reboot`
- `test_api_requires_an_admin_and_maps_errors`

### backend/tests/test_guard_opencode_box.py

目的: OpenCode の箱・Nexarch のリーダーの守り（配線の統廃合 第 1 段 S3・S4・S5。2026-12-20）。 目的: ①OpenCode のチームリーダーは host network（箱の外）で動き、127.0.0.1 の ControlDeck の口へ鍵なしで届く （docs/ISSUES.md 残り①）ので、箱へ移せるまで候補から外す ②OpenCode の箱にも Claude・Codex と同じ許可リストの関所を チームごとに入・切できるようにする（全体の既定は切のまま） ③使い終わった設定のフォルダ（期限の短い MCP の鍵入り）が 48 個残っていたので、終わったら消し、掃除で古い物だけ消す（動いている物は残す）。 評価: S3 は任命・既定の保存が断られ、設定が OpenCode のチームは Codex に替わり理由が出て、MCP つきの OpenCode 起動は断られる。 S4 はチームの on/off が箱の起動の指定になり、無指定は全体の設定に従う。S5 は動いている物・生きた持ち主・作ったばかりを残し、 死んだ持ち主の物・印のない古い物を消す。 根拠: 利用者の決定（2026-12-20）・B-nexarch.md の候補 2・3・15。 対象: feature:nexarch, file:backend/app/commander/team_roles.py, file:backend/app/integrations/opencode/provider.py

- `test_opencode_cannot_be_named_leader`
- `test_existing_opencode_leader_is_replaced_with_notice`
- `test_leader_chain_skips_opencode_in_hard_role`
- `test_build_launch_refuses_opencode_with_leader_mcp`
- `test_team_override_maps_to_gate`
- `test_team_setting_validated_and_saved`
- `test_runtime_config_passes_gate_to_link`
- `test_opencode_profile_allows_only_zen_host`
- `test_discard_removes_token_file_and_dir`
- `test_sweep_removes_stale_keeps_running`
- `test_sweep_is_a_maintenance_task`

### backend/tests/test_hf_download.py

目的: HuggingFace からの GGUF 取得。 目的（Nexarch #19 で追加）: 量子化ごとにサブフォルダが分かれた repo でも、選んだ量子化の 分割全片だけを列挙・取得し、repo 全体の他量子化を落とさないこと。取得後の登録は既存の 5 ランタイムの保存 API へ渡すこと。根拠: docs/PLAN-model-catalog.md「目録候補」の Unsloth / ISTA-DASLab / Maya の GGUF は Q2_0/ や UD-Q4_K_XL/ などのサブフォルダに分割片が 置かれており、旧 list_model_files（最上位だけ）では 1 片も見つからなかった。 充分な取得・停止・再開の回帰は test_jobs_persistence.py が担う（ここでは偽 HF のみ）。 目的（レビュー #25 / 2026-11-28 で追加）: HF の API が報告した大きさより多い応答を 受け取っても書き込まず、秘密の会話ではファイル一覧の取得が 500 ではなく 403 で 断られること。根拠: 報告値を超える応答でディスクを埋められることと、 ensure_external_allowed の ExternalResearchBlocked が HfError でないため 500 に なっていたこと。

- `test_repo_files_lists_only_gguf_variants`
- `test_sharded_gguf_is_grouped_with_total_size` — 分割GGUFは1つだけ落としても使えないので、まとめて扱う。
- `test_incomplete_shard_set_is_flagged`
- `test_repo_name_must_be_owner_slash_name`
- `test_gated_repo_reports_token_requirement`
- `test_free_space_is_checked_before_downloading` — 入らないものを落とし始めない（途中で詰まると中途半端に残る）。
- `test_download_saves_under_repo_directory_and_can_register`
- `test_sly_register_avoids_used_ports_and_retries_only_on_conflict` — 目的: 取得後の Sly 登録が使用中のポートを避けて空きを選び、再試行は衝突の印だけで行うこと。
- `test_download_skips_files_already_present`
- `test_presets_find_files_across_libraries` — 既定ライブラリが変わっても、別の場所にある既存GGUFを再取得しない。
- `test_empty_files_takes_every_top_level_file_and_reads_its_size_at_start` — 目的: 目録の行から始まる files=[] の取得が、repo の最上位ファイル全部を落とし、
- `test_part_is_kept_on_stop_and_removed_on_cancel` — 目的: 途中のファイル（.part）を、停止・サーバー停止では残し、取り消しでは消すこと。
- `test_redirect_keeps_token_only_on_the_first_host` — 目的: 取得の redirect で、gated repo のトークン（Authorization）を CDN など別ホストへ
- `test_download_rejects_bad_repo_revision_and_escaping_paths` — 目的: 取得の repo・revision・ファイル名の不正値（パスの逃げ出し・URL への細工）を、
- `test_quantization_files_lists_all_shards_in_subdirectories` — 目的: サブフォルダの分割 GGUF を全片列挙し、他量子化を混ぜないこと。
- `test_quantization_files_refuses_an_incomplete_shard_set` — 目的: 分割片が 1 片だけの量子化を「取得できる」と出さないこと。
- `test_download_quantization_takes_only_the_selected_subdirectory` — 目的: files=[] + 量子化指定で、その量子化の分割全片だけを取得すること。
- `test_download_refuses_files_from_another_quantization` — 目的: 明示指定された files に他量子化が混ざっていたら取得の前に断ること。
- `test_register_dispatch_covers_all_five_runtimes` — 目的: 取得後の登録が既存の 5 ランタイムの保存 API へ正しく渡ること。
- `test_register_chooses_a_free_port_for_radiance_and_strata` — 目的: ポート未指定の取得後登録が、既存 API の必須 port を空きポートで埋めること。
- `test_shard_set_rejects_duplicate_index_and_mixed_folders` — 目的: 分割片は「同じフォルダ・同じ stem・同じ total の 1..total」が揃うこと。
- `test_quantization_does_not_pick_a_sibling_variant` — 目的: Maya-M を選んだときに Maya-M-Derisked まで拾わないこと。
- `test_invalid_existing_target_is_not_treated_as_downloaded` — 目的: symlink・大きさ違いの既存ファイルを「取得済み」として飛ばさないこと。
- `test_download_does_not_write_more_than_the_reported_size` — 目的: HF の API が報告した大きさより多い応答が来ても、その分は書き込まないこと。
- `test_hf_file_endpoints_return_403_when_external_research_is_blocked` — 目的: ファイル一覧（と検索）が ExternalResearchBlocked を 500 ではなく 403 に
- `test_quantization_filename_match_does_not_pick_other_quants_or_mmproj` — 量子化の照合が別の量子化（Q4_K→Q4_K_M・Q4_0→Q4_0_4_4）と視覚の投影（mmproj）を拾わない。
- `test_short_download_is_not_finished` — 受け取った大きさが HF の報告に届かないとき、完成にせず .part を残す（再開で続きを取る）。

### backend/tests/test_hf_search.py

目的: Hugging Face のモデル検索（AI アシスタントの道具 huggingface_models）。 目的: 「Qwen の最新で Strata に対応しているモデル」を、取りこぼさず・誤判定せず答えられること。 根拠: 2026-11-22 利用者の依頼「検索の幅・十分な件数を担保して」。Strata は ISTA-DASLab の GSQ-RCO・Unsloth の UD-*・Q8_0 だけを 動かし、Q4_K_S などは動かない（strata_gateway.check_runnable、2026-11-21 本番の起動失敗）。秘密の会話は通信の直前で止める （app.security.offline）。HTTP はすべてモック。

- `test_strata_judgement`
- `test_variants_and_params`
- `test_official_first_with_ordered_placements_and_derivatives_below`
- `test_uncensored_models_of_unknown_makers_are_hidden` — 目的: 無検閲（uncensored・abliterated・heretic）の派生は、白名単の作り手のものだけが検索結果に出ること。
- `test_derivatives_can_be_excluded_and_tts_hidden_by_default`
- `test_runtime_strata_keeps_only_rows_with_strata_placement`
- `test_pagination_follows_cursor`
- `test_cache_and_registered_mark`
- `test_confidential_scope_never_connects`
- `test_tool_registered_and_answer_shape`
- `test_inkling_repos_map_to_the_inkling_family` — Inkling 2 Mini の Unsloth の置き場は Strata の inkling-2-mini 系列（strata-inkling、0.2.19〜）として出す。

### backend/tests/test_home_notice.py

目的: Home の通知の 1 行（/home-notices）の順位・解決で消える・閉じる。 目的: - 未解決の元（監視の警報・更新の失敗）を、重要度（エラー > 警告 > 注意 > 情報）→ 新しさの順に返す。 - 元が解決したら（警報の解除・次の更新の成功）一覧から消え、次に重要なものが先頭に来る。 - 「閉じる」は本人の画面だけ。閉じた件は出ず、元が解決した後は印も掃除される。 - 何も無ければ空（画面は行ごと出さない）。外へは出ない（承認・アプリ・更新の状態はモック）。 根拠: 2026-11-23 利用者「ホーム画面に最終的な通知の内容…重要度でインフォメーション、アテンション、ワーニング、エラー…解決されたら消して次に優先度の高い内容を表示」。

- `test_empty_when_nothing`
- `test_ranked_by_severity_then_resolves_to_next`
- `test_same_level_newer_first`
- `test_update_failure_shown_and_cleared_by_next_success`
- `test_dismiss_hides_and_cleans_after_resolution`
- `test_requests_from_other_machines_need_an_answer` — 目的: ほかの機械からの「使いたい」「控えにしたい」は要対応に出て、許可の画面へ行け、答えると消えること。

### backend/tests/test_home_summary.py

目的: ホームの要約（GET /api/v1/home/summary・app/home/summary.py）の使い回し・権限・ETag・計数・診断。 目的: - 区画のキャッシュ: 同時の要求で計算は 1 回（single-flight）・期限（待機 / 動いている時）・権限の無い区画は応答から外す・ 利用者ごとの区画（jobs・news）が混ざらない（共有の区画は端末・利用者の間で 1 回だけ計算する）。 - ETag: 同じ本文なら 304（本文なし）・変わると 200。`Cache-Control: private, no-cache`。 - 要対応（attention）は `apps` 区画の結果を使い（アプリの状態を 2 巡読まない）、並び・閉じた印は今の `/home-notices` と同じ。 - 計数（計算・使い回し・所要時間）が負荷の記録へ渡り、遅い・使い回しが効いていないを診断が出す。 根拠: 2026-12-01 ホームの作り直し（docs/design-home-redesign.md 5 章・#815）。ホームは数秒ごとに複数の API を叩き、 端末の数だけ `list_instances` の subprocess・アプリの状態の読み取りが増えていた。区画の使い回しが壊れても気づけないので、 壊れ方（計算が増える・権限が漏れる・利用者が混ざる）ごとに確かめる。

- `test_concurrent_requests_compute_once` — 同時に何台で開いても、同じ区画の計算は 1 回（single-flight）。
- `test_ttl_idle_and_busy` — 待機は 10 秒・動いている時（busy の並列がある）は 5 秒で作り直す。期限の内は使い回す。
- `test_sections_are_filtered_by_permission_but_cache_is_shared` — 権限の無い区画は応答から外す。計算の結果は端末・利用者の間で共有する（権限が違っても 1 回）。
- `test_per_user_sections_are_not_mixed` — jobs・news は利用者ごと。別の利用者の中身が混ざらず、共有の区画は 1 回だけ計算する。
- `test_one_failing_section_does_not_fail_the_summary`
- `test_etag_304_and_change` — 同じ本文なら 304（本文なし）・変わると 200 と新しい ETag。キャッシュは private, no-cache。
- `test_requires_login`
- `test_host_has_boot_time_not_uptime` — 毎回変わる値（稼働時間）は本文に入れない（ETag が毎回変わり 304 が効かなくなる）。
- `test_attention_matches_home_notices_and_reads_apps_once`
- `test_attention_rows_are_limited_by_source_permission`
- `test_stats_and_load_metrics_and_diagnose`
- `test_diagnose_flags_slow_section_and_broken_reuse`
- `test_apps_section_keeps_degraded_from_health_check` — 目的: 要約のアプリの区画でも、健康確認で不調（DEGRADED）のアプリを RUNNING と見せない。

### backend/tests/test_hub_expand.py

目的: 目的: ハブの関係・概要で検索の語を広げる部品（app/knowledge/hub_expand.py）と、その使う場所（RAG・特許・Web 調査）の試験（MCP の道具は noesis_tools へ吸収した＝tests/test_noesis_tools.py）。 ハブの応答はモック（hub_link.call を差し替える。ハブ・インターネットへは通信しない）。 根拠: 2026-11-27 利用者「（Noesisの）関係と概要あたりは参考にすることで、検索ワードを広げるとかそういうのに利用できないか。例えば特許とかにも」。 AGENTS.md「機能を取り込む条件」に従い、効果と時間は hub_expand_eval で測り（docs/implementation-status.md）、効いた所（RAG）だけ既定オン。 守ること: - 重みは 別名 ＞ 上位・下位・置き換え ＞ 仲間・使う ＞ 概要の語。既定は 0.45 未満を足さない（測定で外れを足したため）。理由と元の Thing を付ける。 - 問いと同じ語・短すぎる語・版や hash・一般語（ハブで記事の多すぎる物・一般語の一覧）は外す。purpose=patent は製品名・社名より技術の言葉を重く。 - つながっていない・時間切れ・エラー・403（秘密の区分を許されていない）は空の結果。結果は覚える（失敗は短く）。 - 秘密の区分: 特許は常に confidential=true で問う。通常は今の会話のスコープに従う。 - 使う場所ごとに設定で入り切り（RAG の既定はオン、Web・特許はオフ）。つながっていなければオンでも呼ばない。広げても元の結果が消えない（融合）。 - ハブへ呼ぶのは hub_link.call だけ（外部へ送らない）。

- `test_weights_reasons_and_exclusions`
- `test_canonical_name_is_added_when_the_query_used_an_alias`
- `test_short_version_and_generic_words_are_dropped`
- `test_patent_prefers_technical_words_over_product_names`
- `test_partial_matches_are_not_seeds`
- `test_not_linked_timeout_error_and_forbidden_are_empty`
- `test_results_are_cached_and_failures_too`
- `test_confidential_mark_follows_the_scope_and_patent_is_always_confidential`
- `test_enabled_follows_settings_and_link`
- `test_or_query_and_fusion_keep_the_original_order`
- `test_rag_search_fuses_the_expanded_query_only_when_on`
- `test_patent_search_widens_only_when_on_and_honours_excluded_terms`
- `test_web_search_adds_up_to_two_queries_when_on`
- `test_hub_link_call_accepts_a_short_timeout` — 検索の補助は待てないので、呼び出しごとに短い timeout を渡せる（既定の 30 秒を変えない）。
- `test_the_module_sends_nothing_outside_the_hub` — 外へ送るのは hub_link.call だけ（httpx・requests・guarded_client を直に使わない）。

### backend/tests/test_hub_link_reuse.py

目的: 目的: ハブ（Noesis）への呼び出しが、宛先ごとに HTTP クライアント（接続）を使い回し、しかも出口の検査を毎回の接続で保つことを確かめる。 根拠: 2026-11-30 利用者「ControlDeck が Noesis を呼ぶたびにクライアントを作り直している（1 回約 22 ms。ハブの処理は 5〜6 ms）。N7 の前に直す」。 守ること: 同じ宛先は同じクライアント・接続（keep-alive）／宛先が変われば別／閉じたら作り直し／許可の外の宛先（メタデータ）へは再利用でも出ない／例外のあとも使える／並行の呼び出しで壊れない。 外へは通信しない（127.0.0.1 の一時のサーバーだけ）。

- `test_same_destination_reuses_the_client_and_the_connection`
- `test_different_destination_gets_another_client`
- `test_closed_client_is_rebuilt_and_close_clients_empties`
- `test_clients_are_bounded`
- `test_egress_check_still_applies_on_a_reused_client` — メタデータの宛先は、使い回しのクライアントでも毎回断る（接続のたびの検査）。
- `test_client_survives_errors_and_timeout_is_per_request`
- `test_concurrent_calls_share_the_client`

### backend/tests/test_hub_main.py

目的: メインの Noesis だけが AONEXIS の LLM を使える（news/hub_main.py）。 目的: (1) 専用の鍵で、どの Noesis かを見分け、メイン以外は chat・embeddings・rerank・モデルの載せ替えのどれも 403 (2) 専用の鍵が無い古い Noesis は、名乗りと接続元の住所で見分ける。中継ぎ越しは住所を信じない (3) メインは既定で正本について行く（昇格で入れ替わる）。固定もできる。つなぎ先が無ければ今までどおり (4) AI の設定を変えると、鍵を封じて渡し、URL と行き先を全部のつなぎ先へ配る。鍵の値は保存・応答・記録のどこにも残らない。切れば鍵も使えない (5) Noesis 以外の要求（会話・OpenCode・名乗らない外部）は、つなぎ先があっても止めない 根拠: 2026-12-23 利用者「LLM を使う Noesis は複数の Noesis があったとしてもメインの Noesis のみとして」。 対象: feature:ai-gateway, api:PUT /api/v1/news/hub/ai, api:PUT /api/v1/news/hub/main, file:backend/app/news/hub_main.py, file:backend/app/models_mgmt/gateway.py 評価: 偽物の Noesis 2 台（正本と写し）。本物の Noesis との往復は、本番の確認と Noesis 側の tests/test_link.py・test_ai_tasks.py が見る。

- `test_only_the_main_key_passes_every_llm_door`
- `test_main_follows_promotion_and_can_be_fixed`
- `test_old_noesis_without_its_own_key_is_known_by_name_and_address`
- `test_local_noesis_is_matched_from_the_same_machine`
- `test_others_are_never_stopped_and_no_links_changes_nothing`
- `test_key_is_sealed_and_never_kept`
- `test_api_needs_login_and_checks_values`
- `test_old_noesis_without_the_api_gives_a_clear_reason`

### backend/tests/test_idle_adaptive_extend.py

目的: アイドルの待ちの自動延長（P2。models_mgmt/llm_trace.effective_idle_minutes と 2 つのアイドル解放ループ）。 目的: ① 降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら、そのモデルのアイドルの待ちが伸びる（2 倍・3 倍・上限 90 分） ② 読み直されなくなれば元の待ちへ戻る ③ 設定を切れば今までどおり固定 ④ サーバーモード中は伸ばさない ⑤ 伸びた待ちの間でも、載せ替え・Add-on への貸し出し（release_for_addon・release_for）はそのモデルを降ろせる（邪魔しない） 根拠: 設計書 docs/design-llm-route-optimization.md の P2。本番の記録で、アイドル解放 63 回のうち 28 回が 5 分以内に読み直され、 Strata の読み込みは 1 回 72 秒。待ちを伸ばしても、載せ替えはアイドルの待ちではなく要求・貸し出しの側で降ろすので邪魔にならない。 対象: feature:models, route:llm-local-llama, file:backend/app/models_mgmt/llm_trace.py

- `test_wait_grows_with_consecutive_quick_rereads_and_is_capped`
- `test_wait_returns_to_base_when_the_model_is_no_longer_reread`
- `test_disabled_flag_and_server_mode_keep_the_fixed_wait`
- `test_idle_unload_holds_an_extended_model_but_releases_a_normal_one`
- `test_extended_wait_does_not_block_addon_lending_or_a_switch` — 載せたまま待っているモデルでも、Add-on の貸し出し・別モデルの載せ替えは今までどおり降ろせる。

### backend/tests/test_inference_nodes.py

目的: 推論ノード（登録した別の機械）への振り分け・健康確認・守る資料の判定・鍵を出さないこと・監査。 目的: ゲートウェイを推論 PC 1 台前提から「登録した複数のノード」へ振れる形にしても、 (1) モデルが載っている・健康・読み込み済み・空き枠・遅延の順で選び、失敗はストリーム開始前だけ次へ回し、開始後は再送しないこと (2) busy（ゲーム中）の応答・中断を受けたら 30 秒を待たず即座に外し、復帰は健康確認だけが戻すこと (3) 守る資料は、鍵あり・暗号化した通信・利用者が明示した手元のノードだけに行き、external は不可・全部落ちたらクラウドへ逃がさず失敗すること (4) 鍵を返さない・ログに出さない・変更が監査に残ること 根拠: 2026-12-03 利用者の決定（Mac mini＋ゲーム用 PC を足した実質 2 台の API サーバ。守る資料は自分の機械なら可）と、 設計案 ~/ControlDeck-評価/2026-12-03-複数の機械の構成の設計案.md の段 1〜2。 対象: feature:ai-gateway, api:POST /api/v1/inference-nodes, file:backend/app/models_mgmt/nodes.py, file:backend/app/models_mgmt/node_router.py 評価: 模擬の OpenAI 互換サーバ（別ポート）を立て、実際の httpx 経由で中継する。

- `test_probe_reads_models_and_key_is_encrypted_and_hidden`
- `test_dispatch_relays_non_stream_and_stream`
- `test_order_prefers_loaded_then_free_then_latency`
- `test_sticky_and_intent_and_chat_main`
- `test_failure_before_stream_goes_to_next_and_cooldown`
- `test_all_down_fails_without_fallback`
- `test_busy_response_removes_node_immediately_and_probe_restores`
- `test_health_probe_reads_busy_and_slow_game_pc`
- `test_unreachable_on_demand_node_is_removed_at_once`
- `test_abort_before_first_chunk_is_retried_and_after_is_not`
- `test_hand_trust_conditions`
- `test_promotion_needs_explicit_ack_and_changes_reset_it`
- `test_protected_work_only_goes_to_hand_nodes_and_never_falls_back`
- `test_hand_judgement_for_destinations`
- `test_capacity_shape`
- `test_api_register_audit_and_no_key_leak`
- `test_gateway_end_to_end_routes_to_node`
- `test_power_info_asleep_status_and_wake_hook`
- `test_tls_pin_match_mismatch_and_unpinned_self_signed`
- `test_unpinned_self_signed_https_is_not_hand`
- `test_ca_verified_https_is_hand`

### backend/tests/test_ingest_quality_tiers.py

目的: 取り込み品質の段（fast・standard・high・max）と手元の VLM の範囲と、抽出を断念した図表の画像保存（2026-12-04 利用者）。 目的と根拠: - 利用者「取り込み品質を選択できるように」（調査 ~/ControlDeck-評価/2026-12-04-図表の取り込み方式の調査.md §7）: 段で変わるのは VLM の範囲・回数・検証の厳しさだけ。 模擬の VLM で問い合わせを数え、速い 0 回 < 標準（崩れだけ）< 高品質（全件）< 最高（ページ全体も）になること、高品質で機械と VLM の食い違いが 捨てられず両案の版で残ること、グラフの意味づけが 3 回出て多数決されることを確かめる。 - 利用者「local_only の文書の図表は手元の VLM なら読ませてよい。購入した規格（prohibited）は渡さない。クラウド・外部へは渡さない」: local_only は VLM へ渡り、prohibited は全段で渡らず、行き先が手元のモデルでなければ vlm_ask が断る（外部へ落ちる道が無い）ことを確かめる。 - 利用者「グラフ、表の抽出を断念した場合は画像で保存する事」: 断念した枠だけが画像で残り（印と理由つき・検索の断片は「画像のみ」）、 抽出できたものは画像を作らず、段を上げて読み直して成功したら画像は版として残り表示と断片は抽出結果へ切り替わる。

- `test_tier_definitions_and_default_setting`
- `test_vlm_calls_grow_with_the_tier_and_stay_in_scope` — 目的: 品質の段ごとに VLM への問い合わせの範囲と回数が変わる（速い 0・標準は崩れた表だけ・高品質は表の全件・最高はページ全体も）。
- `test_high_keeps_both_readings_when_machine_and_vlm_disagree`
- `test_high_confirms_agreement_without_duplicating_the_table`
- `test_graph_meaning_is_voted_three_times_in_high_and_once_in_standard`
- `test_max_reports_text_layer_gap_and_picks_up_dropped_items`
- `test_local_only_documents_reach_the_vlm_and_prohibited_never_do` — 目的: local_only の文書は手元の VLM へ渡り、購入した規格（prohibited）はどの段でも渡らない。
- `test_vlm_ask_refuses_a_non_local_destination_and_marks_requests_local_only` — 目的: 手元でない宛先へは VLM を呼ばず、要求に local_only を付ける（外部・クラウド・RunPod へ落ちる道が無い）。
- `test_the_only_door_to_the_vision_model_is_vlm_ask` — knowledge/ の中で vision.analyze を解決して画像を送る場所は pdf_ingest.vlm_ask だけ（行き先の保証が 1 か所に集まっている）。
- `test_given_up_table_is_kept_as_an_image_with_reason_and_image_only_passage` — 目的: 断念した表は枠の画像で残り、印と理由が付き、検索の断片は「画像のみ」になる。
- `test_successful_extraction_makes_no_image`
- `test_prohibited_document_gives_up_without_the_vlm_but_keeps_the_image` — 購入した規格でも本文を保存してよい文書なら画像は残す。VLM には渡さない。
- `test_given_up_graph_is_kept_as_an_image`
- `test_raising_the_tier_rereads_and_the_image_stays_as_a_version`
- `test_quality_api_lists_tiers_and_saves_the_default`
- `test_region_png_keeps_pixels_and_uses_slow_compression_only_near_the_limit` — 目的: VLM へ渡す PNG を速い圧縮にしても画素は同じで、上限を超えそうなときは従来どおり最小化を試す。
- `test_reader_management_route_keeps_job_authority` — 目的・根拠: 管理画面の読み直しは進捗用の Job ラッパーを使っても本人の権限のまま実行されること。

### backend/tests/test_ingest_stage1.py

目的: 取り込みの統廃合 段 1: 区分・保存・AI 利用の判定は入口（knowledge/intake.py）の 1 か所、後の段は方針（meta.policy）に従う。 根拠: 2026-11-29 利用者「ライセンス判定は入口を統合し、その前で判定してから登録。いろんな経路で判定しない」。 棚卸し ~/ControlDeck-評価/2026-11-29-取り込みとRAG構築の道の棚卸し.md（6 章の書き込み時の判定 9 か所・案 A）。 目的は 4 つ。 1. 各入口（API・ノード・会話の添付・特許文献・ニュース・公開データ・一括・作り直し）が intake を通り、方針が文書に付くこと。 2. 判定（区分の決定・公開化の SQL・ai_use の分岐）が入口の外のコードに無いこと（コードの検査）。 3. 後の段（守る資料の判定・埋め込み）が方針の値に従うこと。方針の無い古い文書・列と食い違う方針は従来の推測へ戻る（安全側）。 4. PDF の読みを pdf_ingest へ寄せても結果が劣らないこと（旧 pypdf との語の再現率）。旧 rag の片付けは一致したものだけを動かすこと。

- `test_every_entrance_goes_through_intake_and_gets_a_policy` — 目的: 入口ごとに種類が intake へ渡り、区分・AI 利用・守るかが方針として文書に付く。
- `test_bulk_import_clamps_public_rows_in_a_confidential_collection_via_intake` — 目的: 機密の資料集へ public の行を入れても機密のまま（入口の規則）。allow_public を明示したときだけ公開。件数は sensitivity_kept。
- `test_write_refuses_values_not_decided_by_intake` — 目的: write へ区分・AI 利用を直接渡せない（経路が自前で決めない）。方針の無い入れ物は書けない。
- `test_decisions_do_not_exist_outside_intake` — 目的: 区分・公開化・AI 利用の分岐が入口の外のコードに無い（コードの検査。判定を経路ごとに書き戻さない）。
- `test_protection_reads_policy_and_falls_back_to_inference` — 目的: 守る資料かは方針の値を読む。方針が無い古い文書・列と食い違う方針は、分野・区分からの推測（安全側）。
- `test_search_rows_carry_policy_and_cloud_search_follows_it` — 目的: 検索の行に方針が載り、後段（守る資料の除外）がそれに従う。特許の機密文書は cloud 向けに出ない。
- `test_embedding_follows_prohibited_ai_use` — 目的: 利用が prohibited の資料は埋め込み（AI 処理）へ送らない。後の段は方針に従うだけ（自分では判定しない）。
- `test_chat_attachment_and_web_pdf_use_the_main_parser_and_are_not_worse_than_pypdf` — 目的: チャット添付の PDF の読みを知識の取り込みと同じ pdf_ingest（Poppler）へ寄せても、結果が劣らない。Web 調査の PDF も劣らない
- `test_unused_chunk_strategies_are_removed_and_old_configs_fall_back` — 目的: 本番の全コレクションが使っていない方式（fixed・sentence・paragraph）を消す。既存の設定は再帰分割として扱う。
- `test_legacy_cleanup_moves_only_files_that_match_the_migrated_data` — 目的: 旧 data/rag/*.db は、移行先に同じ断片が全部あるものだけを（消さずに）移す。未移行・不一致は動かさない。
- `test_standards_are_protected_even_if_the_policy_says_otherwise` — 規格の分野は、meta の方針が「守らない」と言っていても守る（方針が壊れた・書き換えられたときの二重の守り）。

### backend/tests/test_ingest_stage2.py

目的: 取り込みの統廃合 段 2: 後の段は入口が付けた方針を「読むだけ」・段の版の記録と、版が変わった段以降だけの作り直し。 根拠: 2026-11-30 利用者の依頼（棚卸し 6.1 の「後段が ai_use を自分で見て飛ばす 5 か所」を方針の参照に統一・10.2/D11 の段の版）。 目的は 4 つ。 1. 後の段（作り直し・要旨・分析・API）が `ai_use == "prohibited"` を自分で判定せず、intake.effective_policy を読むこと（コードの検査）。 方針の無い古い文書・列と食い違う方針は今までと同じ結果（列の値）になること（読み替えは 1 か所）。 2. 方針を読む形にした後も、prohibited の文書・守る資料が埋め込み・外部 LLM に使う道・要旨・分析へ流れないこと。 3. 文書ごとに parser・splitter・埋め込みモデル・方針の版と各段の完了印が付き、DB の追加は冪等で既存を壊さないこと。 4. rebuild --changed-only が版の変わった段以降だけを選ぶこと（既定の plan は変わらない・記録の無い文書は対象外）。

- `test_later_stages_read_the_policy_and_never_judge_ai_use_themselves` — 目的: 後の段が `["ai_use"] == "prohibited"` を自分で判定するコードを書き戻さない（コードの検査）。読むのは intake.effective_policy だけ。
- `test_effective_policy_reads_the_policy_and_legacy_gives_the_same_answer_as_the_column` — 目的: 方針があればそれ、無い・列と食い違う・壊れているときは列の値（今までと同じ結果）になる。読み替えは intake.effective_policy の 1 か所。
- `test_prohibited_docs_do_not_flow_to_analysis_essence_or_embedding_with_or_without_policy` — 目的: 方針を読む形にした後も、prohibited の文書は要旨・分析・埋め込みへ流れない。方針の有る文書・無い古い文書・方針が
- `test_rebuild_plan_skips_prohibited_docs_for_embedding` — 目的: 作り直しの計画（既定も --changed-only も）が prohibited の文書を埋め込みへ回さない。
- `test_versions_are_recorded_per_document_and_the_db_addition_is_idempotent` — 目的: 文書ごとに parser・splitter（と大きさ）・埋め込みモデル・方針の版と各段の完了印が残る。表は追加だけで、既に開いた
- `test_rebuild_changed_only_selects_only_the_stages_that_changed` — 目的: 版が変わった段以降だけを選ぶ。読みの版→manual（原本 PDF が無い）、埋め込みのモデル→埋め込みだけ、変化なし・記録なしは対象外。
- `test_rebuild_apply_changed_only_reembeds_only_changed_docs` — 目的: --changed-only の apply が、版の変わった文書の埋め込みだけを作り直す。
- `test_standards_stay_protected_after_reading_the_policy` — 目的: 方針を読む形にした後も、規格の分野の文書は ai_use が allowed でも守る資料で、方針が無い古い文書でも同じ。

### backend/tests/test_inline_code.py

目的: インラインコードのアプリ作成と、テスト実行（WS /apps/test-run/stream）。非ストリームの POST /apps/test-run は退役（呼び手が無く、WS と同じ仕事）。

- `test_create_app_with_inline_python_code`
- `test_test_run_stream_python` — 目的: コードを流すと標準出力が届き、終了コード 0 で閉じる。
- `test_test_run_stream_captures_exit_code` — 目的: 失敗した終了コードがそのまま届く。
- `test_test_run_stream_rejects_without_login` — 目的: 未ログインではコードが走らない。

### backend/tests/test_irodori_native.py

目的: 目的: Models の署名固定CPU導入と参照音声の最新結果だけを守る。 評価: PCM以外の拒否、失敗・競合・取り消し、使用権、既定値の独立、再試験を検証する。 対象: file:backend/app/speech/irodori_native.py

- `test_reference_replace_rollback_clear`
- `test_older_conversion_cannot_win`
- `test_reference_upload_requires_rights_and_keeps_other_settings`
- `test_native_engine_speech_defaults_are_independent`
- `test_cast_version_and_source_ownership`
- `test_aborted_upload_does_not_replace_active_voice`
- `test_smoke_failure_preserves_prior_and_cleans_abandoned_stage`

### backend/tests/test_jobs_persistence.py

目的: ジョブ基盤の DB 永続化・再起動復元・API のテスト。 目的: 停止済み取得 Job の取り消しで所有する .part だけを消し、停止の印が書けない ときに失敗を隠さず、同期 DB 書き込みが event loop を止めないことを守る。 根拠: レビュー #25 の要修正 1・2・4 / 2026-11-28（docs/PLAN-model-catalog.md 「決めた意味」、AGENTS.md 9）。HF 側の契約は test_hf_download.py が担う。

- `test_job_persisted_to_db` — ジョブ作成→完了が DB に記録され、get_any で再取得できる。
- `test_bounded_event_journal_uses_monotonic_cursor` — 300件で先頭を捨ててもcursorが止まらず、新規deltaを購読できる。
- `test_recover_on_startup_marks_interrupted` — DB に running のまま残ったジョブを起動時に interrupted へ。
- `test_jobs_api_list_and_get` — DB に残ったジョブが API 一覧・詳細で見える（メモリに無くても）。
- `test_job_failure_recorded`
- `test_idempotency_priority_and_queued_cancel`
- `test_waiting_resource_job_does_not_consume_runner_slot_and_cancel_reclaims_request`
- `test_resource_job_progress_is_phase_bound_monotonic_and_coalesced`
- `test_resource_job_oom_is_normalized_profiled_and_not_retried`
- `test_two_exclusive_resource_jobs_execute_serially`
- `test_jobs_api_hides_other_owners_and_streams_snapshot`
- `test_a_late_row_write_does_not_overwrite_the_final_state` — 目的: 先に始まった DB への書き込みが遅れても、後から書いた終わりの状態を古い状態で上書きしないこと。
- `test_resumable_job_saves_only_resume_params_privately` — 目的: 再開できる Job の作成で、再開に要る引数だけを 0600 の JSON に残すこと。
- `test_finished_resumable_job_forgets_record` — 目的: 成功・失敗で終わった Job の再開用の記録を消すこと。
- `test_canceled_resumable_job_is_not_resumed` — 目的: 利用者が止めた Job の記録は消し、再起動の後に勝手に再開しないこと。
- `test_stop_keeps_the_record_and_resume_starts_a_new_job` — 目的: 「停止」が再開の記録と停止の印を残し、「再開」が同じ引数で新しい Job を作ること。
- `test_resume_stopped_refuses_a_concurrent_second_request` — 目的: 同じ Job の「再開」を同時に押しても、Job を 2 つ作らないこと。
- `test_paused_resume_record_is_dropped_after_the_retention` — 目的: 停止したまま 30 日を過ぎた Job の再開の記録を、起動時の整理で消すこと。
- `test_stopped_job_can_be_canceled_and_cannot_be_resumed` — 目的: 停止した Job を取り消せること。取り消しは再開の記録（paused の印つき）を
- `test_stopped_job_left_in_db_after_restart_can_be_canceled_by_api` — 目的: 再起動でメモリから消えた停止中の Job も、API の取り消しで行と再開の記録を
- `test_job_api_offers_resume_only_for_interrupted_jobs_with_a_record` — 目的: 一覧・詳細の can_resume が、中断していて再開の記録が残る Job だけ True になること。
- `test_shutdown_does_not_cancel_resumable_job` — 目的: サーバーの停止で task が cancel されても、再開できる Job を「キャンセル」に
- `test_startup_resumes_interrupted_job_with_factory_and_owner` — 目的: 起動後に、中断された Job を保存した引数から作り直すこと。
- `test_startup_stops_after_three_resume_attempts` — 目的: 自動の再開を 3 回試したら、それ以上作り直さず理由を Job に残すこと。
- `test_giving_up_a_resume_cleans_the_partial_files` — 目的: 自動の再開を諦めた（3 回・期限）Job の書きかけが残らないこと。もう一度始めると続きに使う種類（HF の取得）の物は消さないこと。
- `test_planned_update_restart_does_not_count_as_a_resume_attempt` — 目的: 本体の更新（計画どおり）の再起動は、自動の再開の回数（3 回）に数えないこと。
- `test_resumed_record_keeps_the_first_created_at` — 目的: 自動で作り直した Job の記録は、最初に作った時刻を引き継ぐこと。
- `test_startup_does_not_resume_record_older_than_seven_days` — 目的: 作られてから 7 日を過ぎた Job は再開せず、記録を消すこと。
- `test_startup_resume_can_be_disabled_by_config` — 目的: 設定 jobs.auto_resume=false で、起動後の自動再開を止められること。
- `test_startup_discards_unregistered_broken_or_finished_records` — 目的: 再開できない記録（未登録の種類・壊れた JSON・中断以外で終わった Job）を
- `test_model_download_jobs_are_registered_as_resumable` — 目的: HF 取得と Strata 初回起動の Job が、自動再開の仕組みに載っていること。
- `test_huggingface_download_runner_forwards_saved_params` — 目的: 保存した引数から作った HF 取得の runner が、同じ引数で hf.download を呼ぶこと。
- `test_hf_download_endpoint_creates_resumable_job_without_secret` — 目的: 画面から始めた HF 取得が再開可能な Job になり、 HF のトークンを記録しないこと。
- `test_hf_cancel_uses_registered_real_cleanup_to_remove_own_part` — 目的: 停止済みの HF 取得 Job を取り消すと、登録済みの**実 cleanup**が
- `test_hf_catalog_cleanup_matches_only_the_selected_quantization` — 目的: 目録の行（files=[] + 量子化）の取り消しでも、実 cleanup が選択した
- `test_mark_resume_paused_reports_oserror_instead_of_silently_succeeding` — 目的: 停止の印の読み取り・書き込みで OSError が起きたら、飲まずに失敗すること。
- `test_stop_reports_a_failed_pause_mark` — 目的: 停止の印が書けないとき stop() が ValueError（API は 409）で失敗し、
- `test_models_acquire_keeps_job_creation_on_loop_and_offloads_audit` — 目的: POST /models/acquire-jobs が本物の jobs.create を event loop 上で呼び、
- `test_resume_records_lists_params_of_the_kind` — 取得の二重起動を弾くため、実行中・停止中の Job の再開の記録を kind ごとに読める。
- `test_jobs_stream_sends_heartbeat_when_idle` — 目的: 変化が無くても jobs/stream が心拍を送り、画面が無音の接続を見分けられること。

### backend/tests/test_jobs_result_snapshot.py

目的: ジョブの結果の保存と読み出し（大きな結果・壊れた行）。 目的: 大きな結果を文字列の途中で切って保存すると JSON として読めず、ジョブの一覧（/api/v1/jobs と stream）が毎回 500 になった （2026-12-09 本番: sonic.voice.list の結果が 2 万字を超え、12 件が壊れて「止める」が押せなくなった）。 根拠: 保存は常に読める JSON にする・古い版が残した壊れた行があっても一覧は落とさない。

- `test_large_result_is_stored_as_readable_marker`
- `test_broken_row_does_not_break_the_list`

### backend/tests/test_jobs_stream_cleanup.py

目的: 目的: Job の更新ストリームが取り消されたとき、更新待ちと切断待ちを後始末すること。 評価: 取消されたストリームが更新待ちと切断待ちを結合し、取り残しが無い。 対象: feature:features-registry, file:backend/app/jobs

- `test_cancelled_stream_joins_update_and_disconnect_waiters`

### backend/tests/test_js_detect.py

目的: JavaScript が要るページの判定（W2）。固定の HTML の見本 15 件（tests/fixtures/js_pages）で評価する。 目的: - 要るページ（空の根・noscript の案内・script だけ）は needs_js、本文がある（SSR 済み・短い通知・分析タグ付き）ページは要らないと判定すること。 誤って「要る」にするとブラウザを無駄に起こし、誤って「要らない」にすると本文が空のまま返る。見本の全件で期待どおりであること。 - 初期 JSON（__NEXT_DATA__・window.__NUXT__・ld+json）に本文があれば、ブラウザを使わずそこから取ること。 本文が既に十分あるページでは JSON を足さないこと。 根拠: docs/PLAN-web-collector.md §7 W2、HANDOFF「W2 で最初にやること」（OpenAlex は「needs JavaScript」の案内 254 字だけ）。通信なし。

- `test_each_sample_is_classified_as_expected`
- `test_accuracy_over_all_samples_is_perfect` — 見本全体の正答率（要る / 静的 / JSON）。1 件でも外れたら基準を見直す。
- `test_html_inside_json_is_reduced_to_text`
- `test_broken_or_huge_json_is_ignored`

### backend/tests/test_js_render.py

目的: W2: 静的 → 初期 JSON → ブラウザの自動の切り替え（fetch.collect の render="auto"）と robots.txt の確認。 目的: - JS が要るページは、機能「Web 収集のブラウザ」が有効なときだけブラウザで取る（実 Chrome。ローカルの試験サーバー）。無効なら警告つきの静的の結果。 - 初期 JSON に本文があればブラウザを起こさず取る。静的で足りるページではブラウザを起こさない。 - robots.txt が禁じたページ・403・ログイン・CAPTCHA は止まり、状態と理由を返す（別の経路で取り直さない）。 - robots.txt の解釈（Allow/Disallow の最長一致・ワイルドカード・5xx は拒否扱い）。 根拠: docs/PLAN-web-collector.md §7 W2、§6。外へは出ない。

- `test_js_page_is_rendered_by_the_browser_when_the_feature_is_enabled`
- `test_without_the_feature_the_static_result_is_returned_with_a_warning`
- `test_initial_json_is_used_without_starting_the_browser`
- `test_static_sufficient_page_never_starts_the_browser`
- `test_render_never_is_the_default_for_other_callers`
- `test_robots_denied_page_is_not_opened_in_the_browser`
- `test_login_page_stops_with_a_reason`
- `test_read_page_uses_the_browser_for_js_pages`
- `test_robots_rules_longest_match_wildcards_and_failures`
- `test_robots_5xx_means_not_allowed_and_4xx_means_allowed`

### backend/tests/test_jsonfile.py

目的: JSON を壊さずに書く共通の関数（app.jsonfile.write_json）。 目的と根拠: 同じ「tmp に書いて置き換える」処理が 5 か所に重複していた（2026-12-01 の重複の点検）。 1 つにまとめ、どの呼び出しでも次を守る: - 一時ファイルは最初から 0600 で作る（鍵の保存庫は書いてから chmod していて、umask しだいで一瞬他人に読めた）。 - 置き換えの途中で失敗しても一時ファイルを残さない。 - 一時ファイルの名前に symlink が置かれていても辿らない（O_NOFOLLOW・O_EXCL）。 - 同じ処理の中の別スレッドが同時に書いても名前がぶつからない。

- `test_temp_file_is_private_from_creation`
- `test_failed_replace_leaves_no_temp_and_keeps_old`
- `test_symlink_at_temp_name_is_not_followed`
- `test_threads_writing_at_once_do_not_collide`
- `test_compact_and_indented_forms`

### backend/tests/test_keystore.py

目的: 鍵の保存庫の共通部品（security/keystore）と、それを使う 4 か所の保存の形が変わっていないことの試験。 目的: 部品を 1 つにまとめても既存の鍵のファイル（場所・JSON の形・Fernet の暗号文・0600）がそのまま読める・書けること。 根拠: 2026-11-29 の統合（docs/route-consolidation.md #15）。保存の形が変わると本番の既存の鍵が読めなくなる。

- `test_seal_roundtrip_and_broken_token_is_empty`
- `test_write_json_is_0600_atomic_and_read_json_tolerates_garbage`
- `test_research_keys_file_shape_is_unchanged`
- `test_knowledge_sources_keys_unchanged`
- `test_zen_file_shape_is_unchanged`
- `test_old_ciphertext_written_before_the_refactor_is_still_readable` — 統合前のコードと同じ形（Fernet・crypto.encrypt_text）で書いた鍵のファイルを読める。
- `test_key_files_written_by_hand_before_are_still_read_and_kept_0600` — 目的: 外部モデル（cloud）・Noesis とのつなぎ（hub_link）・Web Push の VAPID・RunPod・ノード・家のハブの鍵を keystore へ寄せても、前の形で

### backend/tests/test_knowledge_books.py

目的: 本（購入した PDF・EPUB）の入口: 資料集 books・取り込みの口・書庫の「本」・守り（knowledge/books.py）。 目的: - 本の資料集（books。分野 general・種類 book・機密）が必要なときに 1 つだけ作られ、同名で種類の違うものがあれば断ること。 - POST /knowledge/books/pdf-jobs が本の資料集を作って既存の読み取り（reader/register.ingest_file）へ渡すこと（新しい読み取りの系統を作らない）。 ログインしていなければ 401/403。PDF・EPUB 以外は 422。 - 取り込んだ本が書庫の「本」に、題名・著者・出版社・年・章の数つきで並び、ほかの分類に混ざらないこと（counts・絞り込み・検索）。 - 本は常に機密・手元の LLM だけ（ai_use=local_only）。クラウド向けの検索（documents.allowed_for・store.search_all）は会話に結び付けても返さず、 手元（local）は返す。LLM を呼ぶ前の関所（protection.is_protected_collection）は本の資料集を守る側として扱い、串刺し検索（unified_search）の 手元の検索には出る。新しい関所は作らず、既存の方針の読み取りだけで効くこと。 - 名前を付け直しても参照・本文・原本・方針は変わらず、端末内の検索に新しい名前が出る。閲覧のみでは変更できない。 評価: 隔離した data に自作の小さな EPUB・PDF を入れる（利用者の本は使わない）。LLM・埋め込みは呼ばない。 対象: feature:knowledge, api:POST /api/v1/knowledge/books/pdf-jobs, file:backend/app/knowledge/books.py 根拠: 2026-12-04 利用者「DRM フリーの買った本の PDF があるが Knowledge のどこに入れたら、規格などとの統一抽出機能を使って図書として保存できるか？ データは調査、検索などのデータとして再利用したい」。

- `test_books_collection_is_created_once_as_confidential_book_kind`
- `test_a_same_named_collection_of_another_kind_is_refused`
- `test_book_job_endpoint_ensures_collection_and_uses_the_existing_reader`
- `test_book_job_endpoint_requires_login`
- `test_ingested_book_is_listed_under_book_with_its_fields`
- `test_book_is_local_only_for_search_and_never_returned_to_cloud`
- `test_unified_search_returns_the_book_as_its_own_type_locally_but_not_to_cloud` — 目的: 本を一般から分けて type=book で返す（札・件数・種類の絞り込み）。手元には出て、クラウド向けには今どおり返らない。
- `test_rename_book_updates_catalog_and_search_without_touching_source`
- `test_rename_book_checks_scope_and_permissions`
- `test_book_display_name_survives_a_forced_reread`

### backend/tests/test_knowledge_bulk.py

目的: ナレッジの一括取り込み（NDJSON/CSV）と書き出し。 目的: - 大量の文献を 1 行 1 文書で取り込めること。壊れた行・登録済みの識別子・同じ本文は止めずに飛ばし、 行番号と理由を残すこと（最大 200 件・超えたら truncated）。取り込みは既存の ingest_text を通し、 ext_id と sha256 を本文から決めること。登録済みの識別子と本文の sha256 は load_existing の SQL 2 本 （識別子の判定はそのうち 1 本）で読み、埋め込みの前で重複を飛ばすこと。 - 予期しない行の失敗もジョブを止めず、内部の詳細を利用者へ出さないこと。CSV のフィールド上限を 読み終えたら元へ戻し、ほかの処理に副作用を残さないこと。 - 書き出しは 200 件ずつ読み（全件をメモリに載せない）、本文は保存した全文・書誌は識別子を返すこと。 - CSV は表計算ソフトで数式が動かないよう無害化し、取り込むと元の文字列・meta へ戻ること（往復で変わらない）。 - API は 413（上限超過）・404（無いコレクション）・422（不正な形式）を返し、Job の最後に一時ファイルを消すこと。 - 行数 20 万行・1 行 400 万文字の上限を守り、超えた行は行番号つきで飛ばすこと。title は必須で、 書き出しでは空の title に本文の先頭行を充てること。進み具合に内訳を入れ、更新は最大 200 回であること。 - published_at は文書の表に列が無いので meta へ入れ、meta に既に値があればそちらを優先すること。 - 往復: NDJSON と CSV のどちらも、識別子・meta・機密区分・ai_use を変えた 3 文書が別コレクションへ同じ値で移ること （公開の文書を公開のまま移すので allow_public=True を明示する）。 - 機密を下げない: 機密のコレクションへの取り込みでは、行の public を機密のまま入れて数え（sensitivity_kept）、 allow_public=True のときだけ公開で入れること。規格の分野のコレクションは取り込み・書き出しとも断ること（API は 422）。 根拠: 2026-11-29 Claude のレビュー（公開の文書はクラウド LLM 向けの横断検索に返る・購入した規格のライセンス）。 - 冪等: 同じファイルを 2 回取り込んでも増えず、識別子だけ同じで本文が違う行も重複として飛ばされること。 - 壊れた行は種類ごとに（JSON でない・title 無し・text 無し・本文が長すぎ・行が長すぎ）行番号と理由を残し、 正常な行は取り込めること。上限（MAX_LINES）超過は import_file も API も 413/BulkError で断つこと。 - CSV の式の無害化は = + - @ タブ CR 始まりと ' 始まりのすべてで先頭に ' が付き、取り込むと元へ戻ること。 - 権限: 取り込みも書き出しも workflows.edit（書き出しは全文の一括の複製。2026-11-29 Claude のレビューで run から上げた）。 run だけの利用者（operator）も、run も edit も無い利用者（viewer）も両方 403 であること。機密区分・ai_use を書かない行は コレクションの既定（ai_use は allowed）を使うこと。取り込み・書き出しは監査（knowledge.bulk_import / knowledge.bulk_export）に残ること。 - CLI: knowledge-import の既定は計画の表示だけで文書を増やさず、--apply で取り込むこと。計画は bulk.import_file(dry_run=True) と同じ判定で数え、壊れた行の例は最初の 5 件に切ること。同じ本文の再投入では 埋め込みを呼ばないこと。knowledge-export は 1 文書ずつファイルへ書き、既存ファイルは --force が無ければ 上書きしないこと（エラーは stderr と終了コード 1）。--help は利用者が打たない subcommand 名を出さず、 自分のコマンド名と COLLECTION PATH を出すこと。書き出しは .part へ書いてから os.replace し、途中失敗で 元のファイルを壊さず .part も残さないこと。既存の .part は利用者のファイルの可能性があるので消さず断ること。 - レビュー指摘の回帰（2026-11-29 タスク #7、タスク #9 で修正）: 書き出しの Content-Disposition を ASCII の filename と RFC 5987 の filename* に分け、監査に機密区分を入れること（日本語名・引用符・改行はヘッダの 組み立て関数を直接呼んで確かめ、API は英数名で確認する）。U+2028 などを本文に含む NDJSON の 1 行が割れないこと。既知の欄名だけの CSV 見出し（text 列なし）はファイルごと断り、API は Job を 作らず 422 にすること。見出しなしの CSV は今までどおり既定の並びで読むこと。24 時間より古い一時ファイルが 次の取り込みの前に消えること。重複の内訳（duplicates_by）が識別子と本文で分かれること。 根拠: docs/PLAN-knowledge-platform.md §10.3 R3-6「一括取り込み（NDJSON/CSV）・書き出し」（ResearchDataHub の 一括取り込みを統合する）。2026-11-29 Nexarch タスク #2（基本・上限・必須項目・進み具合）を、同日タスク #3で 往復・冪等・壊れた行の理由・権限・機密区分・監査まで広げた。同日タスク #7 でレビューの指摘（日本語名の 500・ 行分割・CSV 見出し・監査・残骸・重複の内訳）をこのファイルへ足した。同じ観点の既存の試験は ./deck.sh test-catalog で 確かめ、新規ファイルは作らずこのファイルを広げた（上限の import_file と 413・CSV の無害化・API の監査は 既存の試験を拡張し、重複する試験は足していない）。埋め込みは既存の _no_embed で置き換え、実データは使わない。

- `test_ndjson_import_skips_bad_rows_and_records_sha256`
- `test_duplicate_identifiers_and_unchanged_text_are_skipped_with_one_sql`
- `test_csv_export_is_safe_and_import_restores_the_text`
- `test_csv_import_accepts_long_text_and_keeps_going_after_a_bad_row`
- `test_unexpected_row_error_is_skipped_without_leaking_details`
- `test_csv_field_size_limit_is_restored`
- `test_export_reads_in_batches_and_returns_biblio`
- `test_limits_reject_too_many_lines_and_too_long_rows`
- `test_title_is_required_and_export_fills_title_from_first_line`
- `test_progress_has_breakdown_and_is_capped`
- `test_published_at_is_kept_in_meta`
- `test_import_and_export_api`
- `test_roundtrip_preserves_all_fields_in_ndjson_and_csv` — NDJSON と CSV の往復で、書誌・本文・機密区分・ai_use・識別子・meta が変わらないことを守る。
- `test_import_twice_and_same_identifier_other_text_are_duplicates` — 同じファイルの再投入と、識別子だけ同じ行が増えないことを守る（冪等）。
- `test_bad_rows_record_line_and_reason_and_keep_going` — 壊れた行の種類ごとに行番号と理由を残し、正常な行は飛ばさないことを守る。
- `test_bulk_api_permissions_separate_view_and_edit` — 取り込みは workflows.edit、書き出しは workflows.run 要ることを守る（test_knowledge_essence と同じ作り）。
- `test_sensitivity_and_ai_use_defaults_come_from_collection` — 行に書かない機密区分・ai_use はコレクションの既定／allowed になることを守る。
- `test_bulk_cli_plan_apply_and_export` — CLI が計画表示では何も変えず、--apply で取り込み、書き出しと上書き拒否を守ることを確かめる。
- `test_bulk_cli_reimport_skips_embedding` — 2 回目の --apply は本文ハッシュで飛ばし、埋め込みを呼ばないことを守る（重い処理の削減）。
- `test_bulk_cli_help_shows_own_command` — --help に利用者が打たない subcommand 名を出さず、自分のコマンド名と引数を出すことを守る。
- `test_bulk_cli_export_failure_keeps_original_and_removes_part` — 書き出しの途中失敗で元のファイルが壊れず .part も残らないことを守る。
- `test_bulk_cli_export_refuses_to_overwrite_an_existing_part_file` — 固定名の .part に利用者のファイルがあっても消さないことを守る。
- `test_export_japanese_collection_name_uses_rfc5987` — 書き出しの Content-Disposition を守る（タスク #7、タスク #9 で修正）。
- `test_ndjson_unicode_line_separators_do_not_split_a_row` — splitlines() が切る U+2028/U+0085 を含んでも NDJSON の 1 行が壊れないことを守る（タスク #7）。
- `test_csv_header_without_text_column_is_rejected` — 既知の欄名だけの見出しを静かに別の欄へ入れず、API は Job を作らず 422 にすることを守る（タスク #7）。
- `test_old_import_files_are_cleaned_before_upload` — プロセス再起動で残った古い一時ファイルが次の取り込み前に消えることを守る（タスク #7）。
- `test_duplicates_by_separates_identifier_and_text` — 重複の合計と内訳（識別子／本文）が分かれることを守る（タスク #7）。
- `test_confidential_collection_keeps_rows_confidential_unless_allowed` — 機密のコレクションへの取り込みは、行の public で機密を下げない（allow_public=True を明示したときだけ公開）。
- `test_standards_shard_is_refused_for_bulk_import_and_export` — 規格の分野のコレクションは一括で出し入れしない（購入した規格はライセンスの判定を通る PDF の取り込みだけ）。
- `test_csv_field_limit_is_not_restored_mid_import` — 1 セルの上限はモジュールで一度だけ上げ、取り込みのあとも下げない（同時の取り込みの途中で戻さない）。
- `test_url_origin_durable_list_export_and_query_identity`

### backend/tests/test_knowledge_collection_groups.py

目的: Knowledge の置き場所（コレクション）の一覧を、利用者に分かるカテゴリのまとまりで返すこと（knowledge/collection_groups.py・GET /knowledge/collections）。 目的: - 内部の名前（books・patent-sources・chat-<会話ID> …）を、本・特許・規格・調査・Deep Research・自分で作った置き場・会話・その他のカテゴリと表示名へ振り分ける。 名前の規則 → meta（kind・分野）の順で決め、分からないものは「その他」。会話の置き場は会話の題名で出し、会話が消えていれば「消えた会話（日付）」で置き場は残す。 - API の既存の項目（collection・documents・chunks …）は消さず、category・category_label・label を足すだけ。データは動かさない・消さない。 評価: 純粋な分類は表で確かめ、API は隔離した data に作り物の置き場と会話を作って確かめる。LLM・埋め込みは呼ばない。 対象: feature:knowledge, api:GET /api/v1/knowledge/collections, file:backend/app/knowledge/collection_groups.py 根拠: 2026-12-05 利用者「books・chat-… と内部の名前のまま並び何が何だか分からない。特許は特許でまとめて、調査・Deep Research・規格とカテゴリごとに。会話は『会話』という文言で残して」。

- `test_classify_each_kind_and_unknown_goes_to_other`
- `test_conversation_by_name_or_kind_and_every_category_has_a_heading`
- `test_annotate_uses_the_conversation_title_or_marks_a_gone_conversation`
- `test_api_returns_category_and_label_and_keeps_existing_fields`

### backend/tests/test_knowledge_collection_trash.py

目的: 置き場（コレクション）ごとの削除もごみ箱を通ること（trash.trash_collection・DELETE /knowledge/collections/{name}・POST …/restore）。 目的: - 利用者が作った置き場を消すと中身は 30 日間ごみ箱に入り（置き場の行は消える）、戻すと同じ名前・設定・中身で作り直される。30 日後の掃除で本当に消える。 - 本・規格のような決まった置き場は、置き場そのものを残して中身だけをごみ箱へ入れる（消えない）。規格・守る資料も同じ後始末で、判定シートの記録（meta.policy）は戻すと残っている。 - 消す前の確認が、消える件数と種類（本・守る資料・規格）を返す。ニュースの置き場・ごみ箱の予約名は消せない。監査に件数だけ残り、題名は残らない。 評価: 隔離した data に作り物の文書を直接入れ、関数と API の応答を確かめる（時計は now を渡して進める）。LLM・埋め込みは呼ばない。 対象: feature:knowledge, api:DELETE /api/v1/knowledge/collections/{name}, api:POST /api/v1/knowledge/collections/{name}/restore, file:backend/app/knowledge/trash.py 根拠: 2026-12-05 利用者「置き場を全部削除したら本（11,922 チャンク）が完全に消えた。データベースとしては不具合では？」。

- `test_deleting_a_user_collection_moves_contents_to_trash_and_restore_recreates_it`
- `test_thirty_days_later_the_sweep_really_deletes_but_not_before`
- `test_fixed_collections_stay_and_only_contents_go_to_trash_standards_included`
- `test_preview_counts_books_protected_and_standards_without_writing`
- `test_preview_counts_documents_not_chunks`
- `test_news_and_reserved_names_are_refused`
- `test_api_preview_delete_restore_and_audit_keep_titles_out`

### backend/tests/test_knowledge_documents.py

目的: 文書を単位にした RAG（書誌の関係・全文か骨格・規格・PDF・AI アシスタントの道具）。 目的: - 特許・規格は文書を単位に探し、入るなら全文、入らなければ骨格（要約・請求項・適用範囲・引用規格）と該当箇所を 元の順で渡すこと。reranker の上位 k 件で文書の中身を削らないこと。 - 公報番号・規格番号で書誌の関係（引用する・引用される・別の版）を結び、検索で 1 hop 広げること。 - 規格は条項で分割し、番号で引け、利用判定で本文の保存・AI 利用を止めること。旧版を現行にしないこと。 - PDF からページの文章・図のページの画像・原本を保存し、ページを locator に持つこと。 - AI アシスタントの道具は、cloud のモデルへ機密・AI 利用の許されない規格を渡さないこと。 根拠: 2026-11-21 利用者「特許・規格は書誌全体が関係する。上位何件に絞れない。コンテキストが十分なら全文を入れて回答」 「PDF から画像・文章・波形グラフ・表を抽出して記録し、体系的に引き出す規格検索」。docs/research-patent-standards-rag.md。

- `test_bibliographic_links_and_one_hop_expansion`
- `test_whole_documents_when_they_fit_else_outline_with_all_claims`
- `test_cloud_consumers_get_no_confidential_or_prohibited_documents`
- `test_standards_are_split_by_clause_and_gated_by_license`
- `test_every_write_goes_through_intake_and_standards_need_license_input` — 知識の DB への書き込みは intake（入口）だけ。ライセンスの判定も intake の中だけ。
- `test_new_edition_supersedes_the_current_one`
- `test_pdf_pages_figures_and_original_are_kept`
- `test_assistant_tool_respects_the_consumer`
- `test_knowledge_api_find_document_and_asset`
- `test_exact_book_title_recovers_from_all_news_body_pool`
- `test_exact_book_tool_uses_registered_toc_without_embedding_or_full_text`
- `test_exact_book_outline_drops_changed_snapshot_without_citation`
- `test_quoted_book_content_question_keeps_normal_search_and_prioritizes_title`
- `test_exact_and_related_never_cross_into_unbound_conversation`
- `test_title_ranked_content_drops_changed_document_and_citation`
- `test_long_title_book_restores_relevant_excerpt_when_news_owns_global_hits`
- `test_ranked_body_evidence_never_reopens_id_after_rank`
- `test_hydrated_ordinary_hits_must_still_be_in_selected_public_collections`

### backend/tests/test_knowledge_essence.py

目的: 知識エッセンス（K1a）: 文献から根拠付きの知識を抽出し、人のレビューで確かめる。 目的: - モデルの出力をそのまま信用しない。抽出（種類 8 つ・1 文献 12 件まで）は、引用が原文の [start, end) に一字一句そのまま一致することを検めてから版付きで保存すること。モデルが位置を 出せない場合は、引用が原文にちょうど 1 回だけ現れるときに限って位置を補うこと（2 回以上・ 0 回は捨てる）。形違い・上限超過は件を捨てて捨てた数を記録すること。 - AI の出力は `basis=model_inference`・`review_status=unreviewed` で固定され、承認しても 「原文の事実」にはならないこと（統合の決まり 1）。 - 人のレビュー（承認・却下・差し戻し）は消さず追記だけ。最新のレビューがその件の状態であること。 - 原文の版が変わったらエッセンスは stale として扱い、前の承認は効かないこと。同じ版へ 戻しても前の承認は戻らないこと（版ごとに数える番号 epoch を単調に増やす）。 - 利用条件で AI に使えない文書（購入した規格など）は抽出しないこと。LLM はローカル専用 （`local_only=True`）で、外部へは通信しないこと。 根拠: 2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容は ControlDeck にルールに従って反映して」（K1a〜K2 の作り直し。HANDOFF-knowledge-platform.md の K1 の行）。docs/PLAN-knowledge-platform.md §10 R3-4「引用の偽造・版の変更・推論の事実化を 防ぐテスト」。PatentBuddy Draft #29〜#33 を設計だけ流用し、保存先・認証・Job は ControlDeck の既存（analysis.py・survey.py・judge.py）を使い回す。

- `test_validate_keeps_exact_spans_and_drops_mismatched_positions`
- `test_validate_fills_position_only_when_quote_is_unique`
- `test_validate_rejects_revision_mismatch_and_drops_bad_shapes`
- `test_validate_fixes_basis_and_review_status`
- `test_start_runs_local_model_and_saves_validated_essence`
- `test_same_content_rerun_does_not_add_a_row`
- `test_unparsable_model_answer_is_recorded_as_failure`
- `test_documents_ai_may_not_read_are_not_extracted`
- `test_review_appends_only_and_latest_wins`
- `test_stale_when_source_changes_and_approvals_do_not_return`
- `test_api_extraction_and_review_flow`
- `test_api_permissions_separate_view_and_edit`
- `test_api_refuses_prohibited_documents_missing_documents_and_no_local_model`
- `test_review_id_is_shard_qualified_and_never_attaches_across_shards` — 抽出の id は分野ごとに振られる。分野つき（patents:1 など）で指定しないと、
- `test_run_keeps_sync_writes_off_the_event_loop` — run（async）の中の DB 書き込みは asyncio.to_thread を通すこと（AGENTS.md 絶対ルール 9。

### backend/tests/test_knowledge_essence_cross.py

目的: 承認済みの知識エッセンスの横断検索・比較（K2）: app/knowledge/cross.py と API。 目的: - 横断検索が、**承認済みで今の版の**エッセンスだけを返すこと。未承認・却下・差し戻し・原文が 変わった（stale）の item は出ないこと。 - 検索の入口を 1 つに保つこと（計画 §10.2 の 5）: どの文献を探すかは documents.search_documents が 決める。consumer は local なので、利用条件で AI に使えない文献（ai_use=prohibited）は出ないこと （エッセンスはローカル専用の AI の推論であり、横断検索は後のローカルの AI 支援へ知識を渡す入口）。 - 読むたびに引用を原文と確かめ直すこと（K1 の validate と同じ考え方。保存時に検めていても）。 引用が原文に一致しなくなった item は出ないこと。 - 件数の上限（limit）とページ送り（cursor）が、1 回の走査の上限（SCAN_DOCS）と共に守られること。 - 比較が、別の文献 2〜3 件の承認済みを種類ごとに並べるだけであること（AI の判断を足さない）。 - 権限: 読み取り（workflows.run）で見られ、その権限の無い利用者は断られること。 根拠: 2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容は ControlDeck にルールに従って反映して」（K2 の作り直し。docs/HANDOFF-knowledge-platform.md の K2 の行）。PatentBuddy Draft #36 を設計だけ流用し、保存先・認証・走査の仕組みは ControlDeck の 既存（search_documents・essence.list_essences）を使い回す（コードは写していない）。

- `test_search_returns_only_approved_items`
- `test_search_goes_through_search_documents_and_ai_use_gate`
- `test_search_rechecks_revision_and_quote_every_time`
- `test_search_kind_filter_limit_and_cursor`
- `test_compare_rows_by_kind`
- `test_compare_rejects_wrong_shapes_and_prohibited`
- `test_api_search_and_compare`
- `test_api_permissions_are_read_only_view`
- `test_search_keeps_sync_work_off_the_event_loop` — 検索・比較は同期の DB・ファイル I/O を event loop の外（threadpool）で実行すること

### backend/tests/test_knowledge_ingest_resume.py

目的: 本・PDF・規格の取り込みが、サーバーの再起動のあと続きから再開できること（knowledge/ingest_resume.py・Job 基盤の再開の仕組み）。 目的: 端末から送った資料の取り込み Job が、再起動（サーバーの停止）で中断されても、送ったファイル（upload_id）を残し、 起動後に同じ原本で取り込み直すこと。終わったとき（成功・失敗・取り消し）だけファイルを消すこと。 掃除（upload.sweep）が、再開に使うファイルを消さないこと。 根拠: 2026-12-04 14:00 に端末から送った本の PDF（約 45MB）の取り込み（Job 391147791df2）が 14:07 の本体の自動更新の再起動で中断され、 取り込みの finally が upload_id のファイルを捨てていたため、再開したくても原本が無かった。 評価: 隔離した data に小さな PDF を置く。取り込み本体（register.ingest_file）は差し替え、LLM・埋め込みは呼ばない。 対象: feature:knowledge, file:backend/app/knowledge/ingest_resume.py, file:backend/app/knowledge/upload.py

- `test_restart_keeps_the_upload_and_the_resumed_job_ingests_the_same_file_then_discards`
- `test_upload_is_discarded_only_when_the_job_is_over`
- `test_user_pause_keeps_the_upload_and_cancelling_the_stopped_job_discards_it`
- `test_sweep_keeps_an_upload_that_a_resume_record_still_uses`
- `test_resume_is_closed_when_the_upload_is_gone` — 原本が消えていたら、再開できないと記録して終える（黙って別のものを取り込まない）。
- `test_standard_with_pdf_is_resumable_and_keeps_text_out_of_the_record`

### backend/tests/test_knowledge_library.py

目的: 資料の一覧（分類ごとの閲覧）の API: GET /api/v1/knowledge/documents。 目的: 分類（特許・規格・論文・本・一般）ごとに文書を一覧し、大分類（A〜H）・出願人・年・発行元・状態・検索語で絞れ、 ページ送りと件数（facets）が正しいこと。meta の約束の形（summary・pub_number・assignees・cpc・section・publisher…）が まだ無い文書も、今ある書誌（meta.biblio・meta.standard・識別子）から補って一覧に出ること。 検索語は既存の文書検索（search_documents・find_by_identifier）を通り、番号の一致が先頭に来て「どこに当たったか」が付くこと。 会話の資料とニュースは出さないこと。1 万件でも一覧が速いこと。 評価: 隔離した data に文書を直接入れ、関数（library.browse）と API の応答を確かめる。 対象: feature:knowledge, api:GET /api/v1/knowledge/documents, file:backend/app/knowledge/library.py 根拠: 2026-12-02 利用者「Knowledge の資料の管理を大改修して、分類ごとにデータ閲覧ができるように。初めには特許公報の一覧。 検索をかけると絞れるように。特許でも大分類を選択できるように」「両者（特許・規格）とも要約をつけてほしい」。

- `test_categories_default_patent_and_fallback_from_existing_biblio`
- `test_filters_facets_and_paging`
- `test_search_goes_through_document_search_and_narrows`
- `test_api_validates_and_returns_the_contract_shape`
- `test_same_publication_is_one_row_but_documents_stay_separate` — 同じ公報の 2 つの文書（公開のページと、利用者が入れた PDF）は、一覧で 1 件にまとまる。
- `test_requires_login`
- `test_ten_thousand_documents_list_fast`

### backend/tests/test_knowledge_links.py

目的: 技術仮説のリンク（K3）: app/knowledge/links.py と API。 目的: - 承認済みの知識エッセンスどうし（別の文献）を、利用者が明示して結べること。 結ぶのは人だけ（AI を呼ばない）。basis は inferred で固定され、承認しても 「原文の事実」にならないこと（統合の決まり 1）。 - 理由のメモが必須であること。未承認の知識・同じ文献・同じ組合せは断ること。 - 作っただけでは「未確認」で、別の操作（承認・却下）で確かめること。 レビューは消さず追記だけ（K1 のレビューと同じ考え）。 - どちらかの知識が stale（今の版で承認済みでない）になったらリンクも stale になること。 stale なリンクにはレビューを付けられないこと。同じ文面へ戻っても承認は戻らないこと （K1 の epoch の決まりを使い回す）。 - 一覧は結ぶ側・結ばれる側のどちらの文献でも見えること。 - 権限: 一覧は読み取り（workflows.run）、作成・レビューは workflows.edit。 同期の DB 読み取りは event loop の外（threadpool）で動くこと。 根拠: 2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容は ControlDeck にルールに従って反映して」（K3 の作り直し。docs/HANDOFF-knowledge-platform.md の K3 の行）。PatentBuddy Draft #35 を設計だけ流用し（コードは写していない）、 保存先はナレッジの shard DB（K1 の表の足し方）、失効の判定は K1 の list_essences に任せる。

- `test_create_links_approved_items_of_different_documents`
- `test_create_refuses_same_document_empty_note_and_duplicates`
- `test_link_is_unreviewed_until_reviewed_and_reviews_append`
- `test_link_goes_stale_when_source_essence_stales`
- `test_link_goes_stale_when_target_essence_stales`
- `test_list_for_shows_both_sides_with_summaries`
- `test_link_endpoints_keep_sync_work_off_the_event_loop`
- `test_link_across_shards_survives_target_replacement` — target が別の分野にいるリンク: target の差し替えで文書の id が変わっても、
- `test_list_for_keeps_links_apart_by_shard` — リンクの id は分野ごとに振られる。同じ番号でも別の分野のリンクは別々に一覧に出ること
- `test_delete_document_and_collection_remove_links` — 文書・コレクションの削除が、リンクの表があっても落ちることなく通ること。
- `test_link_review_does_not_revive_after_reapproval` — リンクの承認は、知識の承認をやり直しても復活しないこと。
- `test_connect_adds_missing_review_columns_to_existing_tables` — レビュー表に後から足した列（source_epoch・target_epoch）が、既に作られた DB にも
- `test_api_create_list_and_review`
- `test_api_link_permissions_separate_view_and_edit`

### backend/tests/test_knowledge_map.py

目的: 知識マップ（K3）: app/knowledge/map.py と API。 目的: - 1 つの文献を中心に、書誌の関係（引用する・される・別の版）で 1〜2 hop の文献と、 それぞれの **承認済み・今の版の** 知識エッセンスを、ノードとエッジで返すこと。 未承認・却下・差し戻し・原文が変わった（stale）の知識は地図に載らないこと。 - 読み取りだけであること（LLM を呼ばない・書き込みしない・表を足さない）。 - 上限（ノード 61・エッジ 60）を超えたら打ち切りの印（truncated）を出すこと。 hop は 1 か 2 だけで、無い文書は「ありません」で断ること。 - 権限: 読み取り（workflows.run）で見られ、その権限の無い利用者は断られること。 同期の DB 読み取りは event loop の外（threadpool）で動くこと。 根拠: 2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容は ControlDeck にルールに従って反映して」（K3 の作り直し。docs/HANDOFF-knowledge-platform.md の K3 の行）。PatentBuddy Draft #34 を設計だけ流用し（コードは写していない）、 関係の正本は ControlDeck の書誌の関係（documents.related_documents）、知識の判定は K1 の list_essences を使い回す。上限 36/52 は 61/60 に広げた（文献と知識を 1 つの 地図に載せる分。指示書どおり）。

- `test_map_one_hop_with_essences`
- `test_map_two_hop_reaches_documents_one_hop_cannot`
- `test_map_shows_only_approved_and_current_essences`
- `test_map_cuts_at_limits_with_a_mark`
- `test_map_validates_hops_and_missing_documents`
- `test_map_marks_truncation_when_hop_docs_cut` — 1 回の広げで見る文献の上限（HOP_DOCS）で切ったときも打ち切りの印を出すこと
- `test_map_keeps_sync_work_off_the_event_loop`
- `test_api_map_and_links_list`
- `test_api_map_permissions`

### backend/tests/test_knowledge_public_source_job.py

目的: 目的: 手動公開規格取得 Job の現在の認可と取消の尊重。 根拠: 取得から保存の間に権限が失効した登録を防ぐ。 評価: 実APIを経由した手動取得Jobで、取得/印検査直後の取消や認可変更を注入し、文書が保存されないことを確かめる。 合成資料のみ。 対象: feature:knowledge, file:backend/app/knowledge/sources.py, file:backend/app/knowledge/public_standards.py

- `test_queued_public_standard_respects_cancel`

### backend/tests/test_knowledge_r3.py

目的: 統合後の再設計 R3-1: 文献ごとの AI 分析・審査基準と分類辞書の引用・MCP のナレッジ検索。 目的: - 文献の AI 分析はローカル専用のモデルだけで動き、未確認の推論として原文の版付きで残ること。原文が変わったら 分析を消さずに「stale（原文が変わった）」として持ち越し、古い承認を復活させないこと（統合の決まり 2）。 - 利用条件で AI に使えない文書（購入した規格など）は分析しないこと。 - 種類 law のコレクションを Patent の AI 支援が [基準n] で引き、種類 classification を分類候補として渡すこと （ResearchDataHub v0.2 にあった機能。v0.102 の移植で抜けていた）。 - MCP のナレッジ検索は相手を cloud とみなし、機密の資料を返さないこと（統合の決まり 3）。 根拠: 2026-11-21 利用者「各リポジトリの計画を ControlDeck 側に反映し、統合したときに整合性を持つように再検討して進める」。 docs/PLAN-knowledge-platform.md §10。

- `test_document_analysis_is_local_unreviewed_and_marked_stale_when_source_changes`
- `test_documents_that_may_not_reach_ai_are_not_analyzed`
- `test_assist_quotes_law_and_offers_classification_candidates`
- `test_mcp_knowledge_search_treats_the_client_as_cloud`

### backend/tests/test_knowledge_rebuild.py

目的: ナレッジの作り直しと、会話の資料・AI の回答の扱い。 目的: - AI の回答（「web回答: …」）は推論（model_inference）として保存し、旧データも作り直しで直すこと。 - 別の会話の資料（雑談・AI の回答）を、横断検索・アシスタントのナレッジ検索に混ぜないこと（その会話の中では使う）。 - 埋め込みの無い断片・別のモデルの断片を、いまのモデルで作り直すこと。 - 原本 PDF のある古い公報を新しい取り込み（ページ・書誌・図）で作り直し、案件の先行文献の参照を付け替えること。 - 計画の表示は何も書かないこと。 根拠: 2026-11-21 利用者「RAG もデータの再構築が必要ではないか。今のデータは使い物になるか」。本番で調べると AI の回答 57 件が 原文と同じ扱いで、ResearchDataHub から移した公報は埋め込み・書誌が無かった。

- `test_other_conversations_are_not_mixed_into_cross_search`
- `test_chat_answers_are_saved_as_inference`
- `test_plan_writes_nothing_and_apply_fixes_answers_and_embeddings`
- `test_old_patent_pdf_is_reingested_and_case_refs_follow`
- `test_embedding_input_is_capped_for_the_embedding_server` — llama.cpp の埋め込みは 1 件 512 トークンまで。1200 文字の断片は HTTP 500 で断られた（2026-11-21 本番）。
- `test_figure_reading_is_planned_but_left_to_the_server` — 図表の読み取りは画像モデル（GPU）を使うので、サーバーの外の CLI では行わず、画面からの作り直しに回す。
- `test_ingest_keeps_text_when_the_embedding_server_is_down` — 埋め込みのサーバーに届かなくても、本文と全文索引は残し、作り直しの「埋め込み」に出す。
- `test_rebuild_job_fails_visibly_when_some_documents_fail` — 作り直しの一部が失敗したら、Job を失敗にして件数と理由を出す（以前は「成功」と出て、失敗が結果の中に埋もれていた）。

### backend/tests/test_knowledge_rebuild_incarnation.py

目的: 目的: 作り直し Job における文書世代・資料集・権限の照合。 根拠: 同一 rowid・同一ハッシュへ戻った別文書を開始済み Job で取り込まない。 評価: 実登録Jobの世代変更・削除再挿入・最終書込直前の変更などを注入し、元文書の再構築が成功する場合と失敗する場合を検査する。 合成資料のみ。 対象: feature:knowledge, api:POST /api/v1/knowledge/rebuild, file:backend/app/knowledge/rebuild.py

- `test_rebuild_job_current_identity`

### backend/tests/test_knowledge_source_snapshot.py

目的: 目的: PDF/EPUB の登録済み Job の原本・認可・読み取りの同一性。 根拠: ライセンス検査と抽出間の原本変更による別資料の誤登録を防ぐ。 評価: 合成PDFを原本判定と抽出の間で差し替え、通常登録とライセンス・ハッシュ・画像が同一のままか検査する。EPUBのアドミッション後変更と上限も検査する。 合成資料のみ。 対象: feature:knowledge, api:POST /api/v1/knowledge/collections/{name}/pdf-jobs, file:backend/app/knowledge/source_snapshot.py

- `test_paper_snapshot_across_actual_queued_policy_and_read`
- `test_epub_snapshot_survives_path_change_after_admission`
- `test_source_capture_bound_and_expected_hash`

### backend/tests/test_knowledge_standard_snapshot.py

目的: 目的: 規格・作り直しにおける同一原本の検査と登録。 根拠: 印の検査後の原本変更、原本 SHA 不一致に起因する許可の誤継承を防ぐ。 評価: 印付き/なしの合成規格と元のPDFを入れ替え、原本と印の整合・保存後の本文と再構築のSHA拒否を確認する。 合成資料のみ。 対象: feature:knowledge, file:backend/app/knowledge/public_standards.py, file:backend/app/knowledge/rebuild.py

- `test_public_standard_mark_bytes_are_not_bound`
- `test_capture_then_cancel_or_scope_revoked`
- `test_rebuild_original_sha_is_not_rechecked`

### backend/tests/test_knowledge_storage.py

目的: ナレッジの保存先・保存対象・バックアップ（app.knowledge.storage / backup）。 目的: - 保存対象（DB・図・原本・抽出結果）ごとに保存先を分けられ、許可ルートの外・ネットワーク上の FS の SQLite を拒むこと。 - NAS が外れて目印が無いとき、そこへ黙って書かず「この PC」に置き、後で移せること。 - バックアップの世代を照合でき、稼働中のデータを上書きせずに空のディレクトリへ戻せること。 根拠: 2026-11-19 利用者「ローカル保存・サーバーへのバックアップ・図表などを分けて設定できるように。 保存場所と保存対象を分けて設定できれば柔軟にできる」。SQLite をネットワーク越しに開くとロックが効かず壊れる。

- `test_targets_must_be_inside_allowed_roots`
- `test_sqlite_is_refused_on_network_filesystems`
- `test_unmounted_target_is_not_written_and_blobs_move_later`
- `test_backup_verify_and_restore_to_an_empty_directory`
- `test_concurrent_config_writes_do_not_collide_on_tmp_name` — 目的: 設定の書き込み（save・_write_raw）を複数のスレッドが同時に行っても FileNotFoundError にならず、設定が壊れないこと。

### backend/tests/test_knowledge_store.py

目的: 統合ナレッジストア（app.knowledge）と旧データの取り込み。 目的: - 旧 rag.py の欠陥を直したまま戻らないこと: 2,000 チャンクでの黙った切り詰め、2 文字の日本語語が 全文検索に当たらない（trigram）、検索のたびに全件を読み 1 件ずつ計算する。 - 旧 data/rag/*.db と ResearchDataHub の library.sqlite3 を、元を書き換えずに取り込めること。 何度流しても同じ結果で、消したコレクションは復活しないこと。 - 分野（一般・特許・規格）を別ファイルに分けても、呼び出し側は名前だけで検索できること。 - クラウド LLM 向けの横断検索で、会話に紐づかない機密文書を返さないこと（アイデアの流出防止）。 根拠: 2026-11-19 利用者の決定「PatentBuddy・ResearchDataHub を ControlDeck に統合し、データを回収する。 DB は分けるが ControlDeck からは意識しない。守りたいのはアイデアの流出」。docs/PLAN-knowledge-platform.md。

- `test_no_silent_truncation_and_batched_embedding`
- `test_two_character_japanese_terms_hit_fulltext`
- `test_vector_cache_follows_writes_and_deletes`
- `test_same_ext_id_and_hash_writes_nothing`
- `test_legacy_collection_is_imported_on_first_use_without_touching_source`
- `test_migrate_cli_plan_writes_nothing_then_apply_is_idempotent`
- `test_researchdatahub_import_goes_to_patent_shard_with_assets`
- `test_researchdatahub_cases_stop_the_import`
- `test_shards_are_separate_files_but_search_is_by_name`
- `test_cloud_cross_search_hides_confidential_except_bound_conversation`
- `test_blob_path_rejects_traversal`
- `test_concurrent_first_use_imports_legacy_once`
- `test_failed_copy_leaves_no_empty_target`

### backend/tests/test_knowledge_trash.py

目的: 資料を選んで消す（ごみ箱つき）: POST /knowledge/documents/delete|restore・GET /knowledge/trash。 目的: 消した文書が、一覧・検索（/search・番号）・AI の文脈・Noesis の同期の候補から消えること。30 日間はごみ箱から戻せ、 戻すと元どおり（断片・検索）に見えること。30 日後の掃除で本当に消え（断片・埋め込み・索引・使う文書の無い原本の blob）、 ほかの文書が使う blob は残ること。守る資料も同じに消せること。権限の無い人は消せないこと。監査に件数と ref だけが残り題名は残らないこと。 評価: 隔離した data に文書を直接入れ、trash.py の関数と API の応答を確かめる（時計は now を渡して進める）。 対象: feature:knowledge, api:POST /api/v1/knowledge/documents/delete, file:backend/app/knowledge/trash.py 根拠: 2026-12-02 利用者「資料について、一般の項目は全て削除して。各資料選択して削除できる機能をつけて」。元に戻せる期間は 7 日→2026-12-05 に 30 日へ（置き場ごと消した事故のあと）。

- `test_trashed_documents_vanish_from_list_search_and_identifier`
- `test_restore_brings_back_chunks_and_search`
- `test_restore_recreates_missing_collection_and_reports_ext_id_conflict`
- `test_sweep_deletes_after_thirty_days_only`
- `test_purge_removes_unshared_blob_and_keeps_shared_one`
- `test_noesis_candidates_exclude_trashed_so_retract_picks_them_up`
- `test_protected_documents_delete_the_same_way`
- `test_reserved_name_cannot_be_created_and_news_shard_is_refused`
- `test_api_delete_restore_trash_list_and_audit`
- `test_api_requires_edit_permission`
- `test_refs_only_lists_every_ref_of_the_category_including_same_publication_copies`
- `test_trashed_documents_leave_the_unified_search_field_index_and_come_back`

### backend/tests/test_knowledge_upload.py

目的: 端末のファイルを選んで送る Knowledge の投入口（knowledge/upload.py・POST /knowledge/uploads）。 目的: - アシスタントの添付と同じ考え方（multipart・1 MiB ずつディスクへ・上限で 413・失敗で消す）で、本・PDF・規格・テキストを受けること。 サーバーのパスを打ち込む道（path）は残り、upload_id と同時に・どちらも無しで渡すと 422。 - 拡張子だけを信じず中身を確かめる（PDF の頭・EPUB の zip）。ファイル名は安全化（ディレクトリ・制御文字を落とす）。 - 受けたファイルは取り込み（既存の ingest_file＝判定シート・intake の経路）へそのまま渡り、済めば一時の写しが消える。 ほかの利用者の upload_id・種類違いは使えない。監査（knowledge.upload・add_pdf の via）に残る。 評価: 隔離した data に自作の小さなファイルを送る。LLM・埋め込みは呼ばない。 対象: feature:knowledge, api:POST /api/v1/knowledge/uploads, file:backend/app/knowledge/upload.py 根拠: 2026-12-04 利用者「Knowledge など、本の投入口などはアクセスしている端末からデータを投入したい。AI assistant の添付機能はそうなっていた」。

- `test_pdf_epub_and_text_are_accepted_and_kept_under_a_safe_name`
- `test_content_is_checked_not_only_the_extension`
- `test_over_the_limit_is_413_and_nothing_is_left`
- `test_default_limit_is_1gib_for_books`
- `test_upload_requires_login`
- `test_book_job_takes_an_upload_id_and_discards_the_copy`
- `test_path_and_upload_id_are_exclusive_and_other_users_or_kinds_are_refused`
- `test_text_upload_feeds_ingest_jobs_source_and_is_discarded`
- `test_upload_is_audited`

### backend/tests/test_knowledge_url_origin.py

目的: 目的: URL 取り込みの出典・資料集・現在の認可・履歴の照合。 根拠: 生 URL の認証情報や旧認可により公開・取り込みへ誤用しない。 評価: 合成URLと署名メタデータをテスト用HTTP応答で保持し、出典の重複判定・旧再開情報・診断内容・PDF保存のスコープを確認する。 合成資料のみ。 対象: feature:knowledge, file:backend/app/knowledge/url_origin.py

- `test_direct_url_route_metadata_and_legacy`
- `test_scope_bound_resume_and_legacy_reject`
- `test_job_reject_before_create_and_sanitizes_denial`
- `test_dedup_collection_scope_and_concurrent_same_identity`
- `test_job_error_does_not_expose_fetch_exception`
- `test_pdf_fallback_actual_route_and_scoped_upload`
- `test_actual_text_admission_and_embedding_diagnostic_do_not_record_redirect`
- `test_alias_added_between_early_check_and_actual_store_is_rejected_before_reset`

### backend/tests/test_lab_mcp_tools.py

目的: ControlDeck の MCP の Project Lab の道具（control_deck.lab_*）。 目的（何を守るか）: - 一覧・開始・状態・ログ・停止が、project_lab の既存の関数（runs・service）を呼ぶだけで動く。 - 権限は router.py と同じ（見る = project_lab.view、始める・止める = project_lab.run）。権限の無い道具は一覧にも出さず、呼んでも断る。 - 他人の run は見えない・止められない（管理者 = settings.manage は全員分）。無い run と区別しない。 - 開始・停止は監査に残る。ログは上限（最大 256 KB）で切る。 - web の run は preview の URL（鍵付きの相対パスと、ControlDeck の 127.0.0.1 の絶対 URL）を返す。 根拠: 2026-11-21 利用者の決定（HANDOFF-opencode-dev-environment.md の P2a）。OpenCode が Web・ソフトの動作確認に Project Lab を使えるようにする。project_lab の関数はモック（本物の systemd は呼ばない）。

- `test_listing_shows_only_the_lab_tools_the_user_may_use` — 権限の無い道具は一覧に出ない。
- `test_projects_lists_profiles_with_id_label_type`
- `test_start_returns_preview_urls_and_leaves_an_audit` — web は鍵付きの相対パスと 127.0.0.1 の絶対 URL を返し、監査に残る。
- `test_start_refusals_without_permission_bad_args_and_run_error` — 権限無し 403・引数の不正 422・実行の失敗 409（失敗も監査）。
- `test_status_logs_and_stop_work_for_the_owner`
- `test_logs_are_cut_to_the_tail_limit` — 既定 32 KB、最大 256 KB。
- `test_other_users_runs_are_invisible_but_admin_sees_all` — 他人の run は 404、管理者は全員分。

### backend/tests/test_large_model_lifecycle.py

目的: Idle unload, on-demand start and auto-start for Maya-S and Strata.

- `test_idle_model_is_unloaded_after_the_shared_idle_time`
- `test_idle_unload_respects_exclude_disabled_policy_and_unknown_use`
- `test_external_client_keeps_model_loaded`
- `test_maya_starts_on_request_and_frees_memory_first`
- `test_maya_on_demand_start_can_be_turned_off`
- `test_release_for_maya_stops_strata_and_idle_llama`
- `test_release_for_strata_stops_running_maya_only`
- `test_strata_context_accepts_any_k_size_in_range`
- `test_release_for_keeps_a_resident_model`
- `test_gateway_switch_frees_the_other_large_model_only_when_target_is_stopped`
- `test_gateway_switch_never_cuts_a_running_request` — GPU 専用のメモリを持つ機械での待ち。メモリを分け合う機械（Mac）は model_turn が待つ（test_model_turn.py）。
- `test_registered_strata_port_wins_over_an_empty_llama_endpoint`
- `test_selection_follows_the_runtime_that_started`
- `test_selection_is_left_alone_when_runtimes_coexist`
- `test_reconcile_points_selection_at_the_only_loaded_runtime`
- `test_llama_chat_model_start_frees_a_resident_large_model`
- `test_autostart_prefers_model_without_enabling_disabled_models`

### backend/tests/test_launchd_units.py

目的: Mac の常駐（app/platforms/launchd_units）。 目的: Linux と同じ指示書・同じ語で、Mac でもアプリと llama.cpp を起動・停止できること。 根拠: 2026-12-21、Mac に llama.cpp を入れるため、systemd の指示書を launchd へ読み替える口を足した。 対象: 指示書の読み取り、launchd の設定、実際の起動・停止・入れ替え・失敗時の諦め、llama.cpp の引数と配布物の選び方。 評価: 読み替えはどの OS でも確かめる。実際の launchd は macOS でだけ、一時フォルダの名前で動かして片付ける。

- `test_values_survive_the_round_trip`
- `test_unknown_specifiers_are_refused`
- `test_restart_policies`
- `test_the_guard_gives_up_after_repeated_starts` — 2 回まで動かし、3 回目は本体を動かさずに正常終了して印を残す（launchd はそこで起動し直さなくなる）。
- `test_a_missing_folder_is_counted_and_given_up` — 目的: 作業フォルダが無い常駐も、決めた回数で諦める。根拠: 2026-12-26 PC から写した登録（作業フォルダが Mac に無い）が、
- `test_launchd_stops_retrying_a_missing_folder` — 目的・根拠: 上の試験と同じ。対象: 本物の launchd。評価: 回数の上限に達した後、もう起動を予約していない（上限を 1 にして待ちを短くする）。
- `test_only_our_services_are_accepted`
- `test_start_replace_and_stop_for_real`
- `test_a_crash_is_reported`
- `test_the_mac_package_is_chosen_only_for_metal`
- `test_without_a_ram_folder_nothing_is_parked_on_disk`
- `test_models_have_a_place_to_be_chosen_from` — Mac には /data1tb が無く、どのモデルを選んでも「新しく選べるのは  の中だけ」と断られていた（2026-12-21）。

### backend/tests/test_lean_check.py

目的: Nexarch の「検証の段」（Lean 4）: lean_check・lean_toolchain・checks の lean の種類・prove の役割の試験（2026-12-10）。 目的: 合否を LLM でなく Lean の照合器が決める段で、**ずるを通さない**こと。 - 仕様（定理の主張）は固定: 仕様のファイルの sha256 を仕事を振るときに記録し、担い手が書き換えたら不合格。仕様が未固定なら「実行できず」。 - sorry・admit・axiom・native_decide・マクロ・#eval・Mathlib の import は不合格。標準の公理（propext・Classical.choice・Quot.sound）以外に頼る定理も不合格。 - パスは作業フォルダの中の .lean だけ（リンクで外へ出られない）。時間切れは不合格。Lean 未導入は「確認の誤り」（担い手へ再挑戦させずリーダーへ）。 - Lean の toolchain は版・sha256 固定で、合わなければ置かない。tar の逃げ出し・外を指すリンクを拒否する。導入は自動更新に入らない。 - チームの仕事: tier=prove・checks の kind=lean・リーダーの lean_spec/lean_check の道具・確認の合否と再挑戦の流れ。 根拠: 利用者の決定（2026-12-10）「Lean 4 の形式検証を Nexarch に適用する」。研究の測定でも仕様の証明の成功率はまだ低い（Verina 約 3.6%）ので、 合否を決める側（照合器）がずるを通さないことが肝心。docs/PLAN-nexarch-team.md「Lean 4 の形式検証（検証の段）」。 本物の Lean を使う試験は、Lean が入っていない環境では skip（入っていれば本物の `lean` を箱で動かす。環境変数 CD_LEAN_TEST_ROOT で置き場を指せる）。 それ以外（形の検査・仕様の固定・パス検証・目録・取得の照合）は Lean を使わない模擬。

- `test_clean_entry_accepts_the_documented_shape`
- `test_clean_entry_rejects_bad_shapes`
- `test_teams_clean_checks_keeps_lean_dicts_next_to_command_strings`
- `test_leader_clean_checks_drops_bad_lean_entries_and_keeps_good_ones`
- `test_scan_blocks_forbidden_words_even_in_comments`
- `test_scan_blocks_notation_and_resolution_changing_commands_in_proofs`
- `test_instance_and_attribute_are_proof_only_bans_and_the_spec_may_use_them`
- `test_scan_blocks_eval_but_not_similar_names`
- `test_scan_import_whitelist`
- `test_parse_axioms`
- `test_passes_with_standard_axioms_only_and_builds_the_check_file`
- `test_rejects_nonstandard_axioms`
- `test_rejects_when_axiom_report_is_missing_or_statement_mismatch`
- `test_rejects_compile_errors_sorry_warning_and_timeouts`
- `test_rejects_forbidden_words_before_running_lean`
- `test_spec_must_match_the_pinned_hash_and_unpinned_is_an_error_not_a_failure`
- `test_lean_not_installed_is_an_error`
- `test_run_entry_rows_follow_the_team_checks_convention`
- `test_run_entry_refuses_paths_outside_and_links_and_big_files`
- `test_pin_entry_records_the_hash_once`
- `test_classify_failure_treats_lean_unavailable_as_a_check_error_and_proof_errors_as_code`
- `test_catalog_is_pinned_to_the_official_release`
- `test_install_verifies_sha256_extracts_and_records_the_pinned_version`
- `test_install_refuses_a_sha256_mismatch_and_leaves_nothing`
- `test_safe_extract_tar_refuses_escapes`
- `test_uninstall_refuses_outside_the_managed_area`
- `test_feature_is_registered_but_never_auto_updated_or_auto_fetched`
- `test_fetch_refuses_hosts_outside_the_catalog`
- `test_new_teams_have_a_prove_role_and_old_teams_fall_back_to_hard`
- `test_lean_spec_pins_and_delegate_records_the_hash_for_prove`
- `test_prove_task_goes_through_checks_pass_and_fail_with_lean_output_for_the_worker`
- `test_leader_lean_check_tool_text_mode_and_file_mode_detect_a_rewritten_spec`
- `test_run_checks_tool_handles_lean_dicts_and_dedupes_plan_checks`
- `test_real_lean_accepts_a_correct_proof_with_standard_axioms`
- `test_real_lean_rejects_cheats_by_word_scan`
- `test_real_lean_catches_cheats_at_the_kernel_level_even_if_the_scan_is_bypassed` — 禁止の語の検査が万一すり抜けられても、公理の検査（#print axioms）と Lean 自身が止める（二重の守り）。
- `test_real_lean_rejects_a_weaker_theorem_wrong_proofs_and_missing_names`
- `test_real_lean_spec_rewrite_is_rejected_by_the_pinned_hash`
- `test_real_lean_times_out_and_leaves_no_container`
- `test_real_lean_rejects_hijacking_the_statement_with_notation` — 証明のファイルが notation で仕様の名前を別の命題（True）に差し替えても通さない（12/10 Opus のレビューで見つけた穴）。
- `test_real_lean_hijack_is_rejected_by_the_meta_check_even_if_the_scan_is_bypassed` — 二重の守りの 2 枚目: 語の検査を外しても、名前を文字列から引く照合が型の違い（True ≠ 仕様）で落とす。
- `test_real_lean_other_resolution_attacks_are_rejected_when_the_theorem_is_not_the_spec`
- `test_real_lean_open_in_and_reducible_helpers_still_allow_a_genuine_proof` — 守りが厳しすぎて正しい証明まで落とさないこと（open ... in・namespace・補題の定義は使える）。

### backend/tests/test_lent_teams.py

目的: ほかの機械から任された Nexarch のチーム（貸す側）の試験。 目的: 許可した相手の頼みだけを、この機械の決めた場所で・1 度だけ・手元のチームと同じ守りで動かし、変更と成果物を欠けずに渡すこと。 評価: 偽の CLI のチームリーダーを本物の橋渡しで動かし、始める → 質問 → 答える → 束 → 閉じる → 片付くまでを HTTP の口で通す。同じ key の二重の頼み・ 許可なし・別の借り手・取り消し・足りない束・リーダーの CLI が無い時の理由・守りを弱める設定・道とアカウントの名前が出ない事・14 日の片付け。 対象: file:backend/app/commander/lent_teams.py, file:backend/app/commander/lent_teams_router.py, file:backend/app/commander/team_copy.py 根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」と docs/remote-teams.md。

- `test_whole_life_of_a_lent_team`
- `test_next_team_of_the_same_project_needs_only_the_difference`
- `test_only_allowed_borrowers_and_only_their_own_teams`
- `test_revoking_stops_the_teams_but_keeps_the_work`
- `test_reasons_when_the_leader_cannot_run`
- `test_the_mark_of_the_relay_does_not_decide_protection` — 目的: 代理を通しても、守らないチームは Claude・Codex で動き、守るかどうかを言わない頼みは断ること。
- `test_protection_cannot_be_loosened_from_outside`
- `test_inputs_travel_and_restart_resumes`
- `test_account_names_are_hidden_and_come_back`
- `test_no_place_of_the_lender_is_named` — 目的: 担い手の出力に混ざった、貸す側のほかの場所の名前（隣のプロジェクト・導入先・データのディスク）が、借りる側へ出ないこと。
- `test_simultaneous_requests_make_one_team`

### backend/tests/test_lent_work.py

目的: ほかの機械からコマンドの実行を任される側（app/work/lent.py と、その口）。 目的: 許可した相手の頼みだけを、送られた作業場所の姿に対して箱の中で動かし、結果を欠けずに渡す。相手の手違い・取り消し・再起動で、残り物も 2 度の実行も出さない。 評価: 借りる側の役から本物の口へ頼む。許可なし・許可を切った後は 403 で、控えも消える。束は確かめてから入り、2 回目は足りない分だけを求める。同じ key は同じ仕事。 枠が無ければ 409。様子はまとめて 1 本で待てる。取り消し・受け取り・3 日と 7 日の掃除・再起動の中断が約束どおり。監査に、コマンドと出力は残らない。 箱を使えない所では、箱の代わりにその場で動かす（箱そのものは test_work_box.py）。最後の 1 つだけは、使える所で本物の箱を通す。 対象: file:backend/app/work/lent.py file:backend/app/work/lent_router.py file:backend/app/addons/lending.py 根拠: docs/distributed-work.md の「貸す側の口」（2026-12-28、利用者「開発を Mac から分散して実行できるように」）。

- `test_a_unit_runs_on_what_was_sent_and_the_results_come_back`
- `test_only_what_is_missing_is_asked_for_the_second_time`
- `test_a_bundle_is_not_trusted`
- `test_work_is_a_separate_permission_and_losing_it_leaves_nothing`
- `test_the_same_key_is_the_same_run_and_slots_are_limited`
- `test_many_runs_are_followed_with_one_request`
- `test_a_restart_ends_what_was_running`
- `test_old_results_and_places_are_swept`
- `test_supplies_are_kept_apart_by_borrower` — 同じ支度でも、別の相手が作った物は使わない（支度は、key のほかのファイルにも左右されうる）。
- `test_a_real_box_answers_through_the_gate`

### backend/tests/test_live_stats.py

目的: Prefill / generation timing for engines without llama.cpp-style metrics.

- `test_relayed_stream_gives_prefill_and_generation_speed`
- `test_model_names_are_uniform`
- `test_busy_during_covers_requests_that_ended_since_the_last_sample`
- `test_context_from_engine_metrics`
- `test_external_model_calls_are_not_a_local_llm_working` — 外部モデル（ゲートウェイ経由の cloud:・外の URL）を待っている間は、LLM の電気代に数えない。
- `test_speeds_come_from_the_engine_own_numbers` — Strata / Maya-S は自分で測った速さを持つ。中継の時間から推した値より優先する。
- `test_per_request_speed_divides_by_generating_requests` — 生成中の「1本あたり」は、生成している本数で割った値。前の会話の値を出さない。
- `test_home_shows_generation_before_nonstream_reply` — 2026-12-21: Maya-S が生成中なのに最初の応答まで Home が「読み込み中」になっていた。

### backend/tests/test_llama_idle_external_clients.py

目的: Control Deckを経由しない利用（OpenCode等）でllama instanceを止めない。

- `test_connected_client_blocks_idle_unload` — 外部 client が繋いでいる間は降ろさない。
- `test_recently_used_opencode_session_marks_endpoint_in_use`
- `test_disabled_feature_does_not_hold_instances`
- `test_revive_skips_when_opencode_goes_through_the_gateway` — ゲートウェイ経由ならリクエスト時に起きるので、使っていない間は起こし直さない。
- `test_revive_slow_state_probe_does_not_block_other_requests`
- `test_revive_starts_the_resolved_port_when_connected_directly` — 直結設定では、attachされたセッションの転送先portを起こす。
- `test_auto_restart_loop_is_reported_as_failed` — 起動失敗の再試行ループを「起動中」と見せない。
- `test_loading_model_is_still_reported_as_starting` — 通常の読み込み中（再試行ループではない）は従来どおり起動中として扱う。
- `test_throughput_is_measured_from_the_cumulative_counter` — 全slot合算の tok/s は累計トークンの差分から出す。
- `test_a_real_client_in_another_process_is_noticed` — 目的: 別のプロセスが本当につないでいる間だけ、使用中と答える。

### backend/tests/test_llama_kv_capacity.py

目的: 共有KV(kv_unified)の空き容量観測と受け入れ制御。 実機で確認した llama.cpp の挙動が前提: - kv_unified では ctx_size が全sequence共有のプール総量になる（各slotの n_ctx は上限値）。 - プールが尽きると待機せず HTTP 500 "Context size has been exceeded" を返し、 実行中の他リクエストごと失敗する。 - 実測: ctx の 74% は通り、97% は失敗した。

- `test_capacity_sums_prompt_and_generated_tokens` — 使用量は稼働中slotの prompt + 生成済みの合計。空きslotは数えない。
- `test_not_accepting_when_pool_is_nearly_full` — 実測で97%は失敗したので、余白を割り込んだら受け入れない。
- `test_not_accepting_when_all_slots_busy`
- `test_capacity_unavailable_for_unmanaged_port` — 停止中・管理外は available=False を返し、呼び出し側は素通しできる。
- `test_await_capacity_returns_immediately_when_idle` — 誰も使っていなければ待たない（単発の大きなリクエストを妨げない）。
- `test_await_capacity_waits_until_room_frees_up` — 混雑中は空くまで待つ。llama.cpp は待たずに落とすため、投げる前に待つ。
- `test_capacity_error_is_detected_only_for_pool_exhaustion` — 枯渇(500)だけ再試行する。単一リクエストのCTX超過(400)は投げ直しても無駄。
- `test_only_llamacpp_retries_on_capacity` — 共有KVを持たないproviderは再試行しない（挙動を変えない）。
- `test_capacity_api_aggregates_running_endpoints` — ダッシュボード表示用。稼働中のエンドポイントだけをまとめて返す。
- `test_unavailable_endpoint_reports_zero_slots_not_full` — モデル読込中は slots=0 になる。これを「満杯」と読ませてはいけない。
- `test_capacity_api_excludes_embedding_and_reranker` — embedding / reranker は RAG の補助で並列駆動の対象ではない。
- `test_throughput_survives_polling_slower_than_the_window` — 見に来る間隔が窓より広くても速度が出ること。
- `test_throughput_starts_over_after_a_long_silence` — 間が空きすぎたら測り直す。
- `test_throughput_is_not_diluted_by_idle_time_in_the_window` — 動いていない間を割り算に入れない。
- `test_capacity_api_asks_systemctl_once_and_off_the_event_loop` — 目的: ホームが数秒ごとに呼ぶ /llama/capacity で、モデルごとに systemctl を起動する

### backend/tests/test_llama_mac_update.py

目的: llama.cpp の導入と更新を Mac で行う: Mac 用（Metal）だけを選び、まだ無い版では「更新あり」にしない。 目的: Mac で Linux 用のビルドを取らないこと。Release に Mac 用が付けば更新でき、無ければ失敗ではなく案内になること。 Linux で選ぶ配布物は今までと同じこと。 根拠: llama-builder の Release には Linux・Windows 用だけの版があり、番号だけを比べると Mac で毎日失敗する。 対象: file:backend/app/models_mgmt/llama.py, file:backend/app/features/auto_update.py 評価: 実際の配布物の名前で確かめる。取得は偽物（形は実物と同じ tar）で、外へは出ない。

- `test_release_without_a_mac_build_is_a_note_not_an_update` — 目的: Mac 用の無い新しい版で「更新あり」も失敗も出さないこと。評価: 案内だけが付き、自動更新は「最新」扱いで通知の元にならない。
- `test_update_takes_only_the_mac_build` — 目的: Mac 用が付いた版へ更新できること。Linux から写した種類が残っていても取りに行かないこと。
- `test_linux_build_is_refused_before_download_on_mac` — 目的: 画面を通さずに Linux 用の種類を頼まれても取らないこと。写したデータの Linux 用を「導入済み」と言わないこと。
- `test_linux_selection_is_unchanged` — 目的: Linux で選ぶ配布物と「更新あり」が、Mac 用の有無で変わらないこと。
- `test_models_page_installs_only_what_this_host_runs` — 目的: Models 画面の「Metal を導入」が Mac で受け付けられ、ほかの OS 用は Job を作る前に断ること。Linux で受ける種類は今と同じこと。

### backend/tests/test_llama_reload_cost.py

目的: 目的: llama を正常に止めた後の次の起動を「温かい」ものとして記録し、載せ替えのコスト見積もりを正すこと。 評価: 正常な停止の後、次のロードが warm と記録される。 対象: feature:ai-resources, feature:models, file:backend/app/models_mgmt/resource_provider.py

- `test_successful_llama_stop_marks_the_next_load_warm`

### backend/tests/test_llama_resource_provider.py

目的: 目的: llama の資源の申告（VRAM の予約）と helper の保持・解放が、実態に合い、使用中のものを落とさないこと。 評価: cold load は予約するが常駐モデルは予約しない。大きな視覚の要求は mmproj を含め観測した空きに収まる。ディスクから流す MoE は GGUF 全体を予約しない。gateway の lease は取得・更新・解放し、待機中の切断で broker の要求を取り消す。helper は既定で保持し依頼時だけ解放。operator の拒否や接続中は役割を広げても降ろさない。自分の接続は固定の理由にしない。 対象: feature:ai-resources, feature:models, file:backend/app/models_mgmt/resource_provider.py

- `test_llama_resource_request_reserves_cold_load_but_not_resident_model`
- `test_llama_large_vision_request_includes_mmproj_and_fits_observed_free_vram`
- `test_gateway_lease_helper_activates_renews_and_releases`
- `test_gateway_disconnect_cancels_waiting_broker_request`
- `test_helpers_are_kept_by_default_and_released_only_when_asked` — RAG が常時使うので毎回外すのは無駄な載せ替えになる。ただし、足りないと
- `test_widening_the_role_filter_does_not_bypass_the_other_guards` — 役割を広げても、operator の「絶対に降ろすな」と接続中は依然として拒む。
- `test_our_own_connection_does_not_pin_the_model`
- `test_the_server_side_socket_is_not_what_gets_inspected` — laddr.port == port の socket の pid は常に llama 自身で、誰が繋いで
- `test_disk_streamed_moe_reservation_is_not_full_gguf_size`

### backend/tests/test_llama_runtime.py

目的: 目的: llama.cpp ランタイム管理（設定・インスタンス・起動引数・同一ポート・自動起動）の論理が、利用者の設定を正しく反映すること（DL・GPU 不要の部分）。 評価: 設定の保存と往復、不正な引数・値の拒否、draft・cache 型・視覚の最小トークンなどの引数が必要なときだけ渡る、同一ポートの共有で代表が 1 件に決まる、自動起動は最優先の 1 件だけ、削除は共有ファイルを守る、保存が稼働中のユニットへ反映される。 対象: feature:models, file:backend/app/models_mgmt

- `test_backend_asset_matching`
- `test_prompt_cache_size_is_passed_when_set` — 一度やった prefill を捨てずに済ませる量を渡せるようにする。
- `test_config_roundtrip`
- `test_old_config_is_migrated_with_new_typed_defaults`
- `test_multi_instance_catalog_uniqueness_and_unit_names`
- `test_resolve_instance_by_port_prefers_running_then_active_then_priority` — 同一ポートを共有したとき、どのモデルがそのポートを代表するかを1件に決める。
- `test_reorder_sets_priority_and_autostart_picks_top_of_endpoint` — 同一エンドポイントで auto_start が複数あっても、enable するのは最優先の1件だけ。
- `test_duplicate_instance_shares_endpoint_without_stealing_autostart`
- `test_mark_used_matches_local_instance_port`
- `test_status_shape`
- `test_unit_content_requires_model`
- `test_unit_content_generation`
- `test_unit_content_typed_mtp_moe_and_cache`
- `test_llama_api_status`
- `test_llama_config_api_rejects_untyped_args_and_bad_values`
- `test_llama_multi_instance_api`
- `test_llama_vision_detection_is_same_folder_and_disabled_by_default`
- `test_unit_content_role_embedding_and_reranker`
- `test_find_role_instance`
- `test_start_instance_restarts_running_unit_to_apply_saved_settings` — 保存済み設定が確実に反映されること。
- `test_delete_instance_can_remove_gguf_but_protects_shared_files` — GGUF本体の削除は取り消せないので、他が参照中なら消さない。
- `test_delete_instance_keeps_selection_when_other_model_removed` — 使っていないモデルを消しただけで既定チャット先が変わらない。
- `test_new_spec_types_are_accepted` — b10793 で dflash / dspark / eagle3 と ngram 各方式が増えた。
- `test_draft_model_is_passed_for_types_that_need_one`
- `test_dflash2_needs_its_draft_model` — Muse Glimmer 1.5 の先読み（b13489 以降）。ドラフトGGUFを渡し、無ければ起動の前に断る。
- `test_thinking_strength_reaches_models_that_cannot_turn_it_off` — 目的: 思考を切れないモデル（Muse Glimmer 1.5）でも、画面の思考の設定が効くこと。
- `test_the_draft_max_you_set_is_the_one_that_runs` — 画面で変えた先読み上限が、そのまま起動引数になる。
- `test_the_other_backend_keeps_its_own_draft_max` — backend を切り替えると、その backend の値が見える。
- `test_draft_ngl_auto_is_left_to_the_binary`
- `test_missing_draft_model_fails_with_a_clear_message`
- `test_ngram_and_mtp_need_no_draft_model`
- `test_mtp_from_a_separate_gguf_is_passed_as_draft_model` — 目的: MTP 層を別の GGUF で配るモデル（Qwen4 の mtp-*.gguf）で、指定した GGUF を --spec-draft-model に渡す。
- `test_acceptance_thresholds_are_only_passed_when_set`
- `test_unknown_spec_type_never_reaches_the_unit`
- `test_draft_cache_types_follow_the_target_when_empty`
- `test_spec_types_are_read_from_the_installed_binary` — 種別はバイナリ側で増える。ハードコードで古くならないようにする。
- `test_spec_type_accepts_a_comma_separated_list` — --spec-type はカンマ区切りで複数取れる（draft系 + draftless系の併用）。
- `test_combined_spec_types_reach_the_unit`
- `test_load_mode_replaces_the_deprecated_mmap_flags` — b10793 で --mmap / --no-mmap / --mlock は deprecated。--load-mode へ寄せる。
- `test_legacy_mmap_settings_map_onto_load_mode` — 既存instanceの mmap/mlock を、等価な load-mode へ写して deprecated を避ける。
- `test_old_binaries_keep_using_the_legacy_flags`
- `test_unknown_load_mode_is_rejected`
- `test_image_min_tokens_is_passed_only_for_vision_instances` — 画像1枚に割く下限は、mmproj を持つ instance にだけ渡す。
- `test_existing_vision_instances_inherit_the_image_token_floor` — この鍵を持たない既存の instance も、読み込みのときに既定を拾う。
- `test_boot_enablement_uses_preferred_model_on_shared_endpoint`
- `test_exclusive_preferred_boot_model_wins_across_endpoints_but_keeps_helpers`
- `test_live_kv_placement_switches_only_kv`
- `test_live_kv_placement_rejects_cpu_only_vram`
- `test_live_kv_placement_checks_exact_installed_flag`
- `test_live_kv_setting_contract`

### backend/tests/test_llama_threads_aux.py

目的: 埋め込み・reranker（補助のモデル）の llama-server のスレッド数の既定（2026-12-13）。 目的: role が embedding・reranker で threads=-1（全論理コア）のときは 4 にし、LLM（role=llm）と明示した値は今までどおりにする。 根拠: 本番の実測。bge-m3 が CPU に逃げているとき、全 16 コアだと負荷のある機械でコアを取り合い、11 トークンの問い 1 つに 2.6〜2.8 秒（検索の待ちの上限 0.35 秒を超え、 意味の検索がほぼ毎回間に合わない）。4 にすると約 75 ms（検索の道の全体）。

- `test_aux_models_default_to_few_threads_and_llm_keeps_all_cores`

### backend/tests/test_llama_update.py

目的: llama.cpp の最新リリース解決と更新（ROCm 10 統一）。

- `test_tag_ordering_is_numeric_not_lexicographic` — b9544 < b10001 < b10687。文字列比較だと逆転して「更新なし」と誤判定する。
- `test_available_update_compares_against_the_installed_tag`
- `test_available_update_reports_network_failure_without_raising`
- `test_update_stream_refreshes_every_installed_backend` — Vulkan と ROCm を両方入れている環境では、両方を同じタグへ揃える。
- `test_update_stream_is_a_noop_when_already_latest`
- `test_update_stream_requires_a_managed_install`
- `test_rocm_builds_are_declared_as_rocm10`

### backend/tests/test_llm_adapters.py

目的: ローカル LLM ランタイムの Adapter（登録表）が、散らばっていた決め打ちと同じ値を返すことを守る。 目的: 統合の計画の段 2（docs/PLAN-llm-gateway-unification.md）は「既存を包むだけ・振る舞いを変えない」。 (1) GPU の抱え量（28GiB の決め打ち 3 か所を Adapter へ寄せた）が以前の値と一致する。 (2) 実エンドポイントの形（Strata だけ上流のモデル名が "strata"）が gateway の以前の規則と一致する。 (3) ゲートウェイが出力を縮める（prompt_room）のは Maya-S と Sly-Radiance だけ、のまま。 (4) 管理外の宛先の扱いの違い（local_llm は False、llama は True、runtime_lifecycle は素通し）を固定する。 根拠: 2026-11-29 の棚卸し（ランタイム 1 つを足すのに 14〜16 か所、28GiB が 3〜4 か所）と、段 1 の 「管理外の扱いの違いを呼び出し側で揃える」注意。揃え方が黙って変わると、停止中の Strata・Maya を起こす道や 管理外（クラウド）を素通しする道が壊れる。

- `test_registry_covers_every_managed_runtime`
- `test_large_runtimes_keep_the_old_28gib_value`
- `test_llama_and_unknown_footprint_is_the_weight_file_size`
- `test_provider_resource_request_and_reservations_use_the_same_numbers_as_before`
- `test_resource_request_uses_the_runtime_from_find_when_the_registration_lacks_it` — 目的: 登録（get_instance）に runtime が無くても、稼働の一覧（find）の runtime で llama.cpp の見積り（lazy の
- `test_chat_endpoint_matches_the_old_gateway_rule`
- `test_only_maya_sly_and_mlx_shrink_the_output`
- `test_unmanaged_destinations_are_treated_differently_and_the_caller_aligns_them` — local_llm は管理外 False、llama は True。runtime_lifecycle は管理外を（例外なしで）通す。

### backend/tests/test_llm_admission.py

目的: 内部の直結・Add-on の生成の「受け入れ」（models_mgmt/llm_admission.py。P4）。 目的: ゲートウェイの HTTP を通らない内部の LLM 呼び出し（アシスタント・ニュース・特許・ナレッジ・Workflow）も、設定 internal_admission が入のとき、(1) 実行中の数に入り（載せ替え・解放が実行中を切らない）、(2) 載せ替えの順番に並び、 (3) Add-on への貸し出し中・専有中は待ち（貸し出し中のモデルを勝手に載せ直さない）、(4) 上限時間を超えたら断り、 (5) 切のときは何も変えず「入なら待ったか」だけ数える、ことを確かめる。 根拠: 設計 docs/design-llm-route-optimization.md の P4。コードの調べで、内部の直結は enter_request を通らず（解放の drain が 待たない）、swap_scheduler の実行中に入らず（載せ替えが推論中のモデルを降ろしうる）、貸し出し中も module.ensure_ready を直に呼ぶ （local_llm.ensure_ready だけが wait_returned する）ことが分かった。本番の記録では 12 日で貸し出し 1 回・内部の直結の chat は 約 1,000 件（5 日）で、実害は記録に出ていない（摩擦はまれ）。そのため既定は切にし、影で数える。 載せ替えは模擬の調停役（test_swap_scheduler と同じ World）、貸し出しは本物の LocalLlmCapacityProvider で模す。 対象: feature:models, route:llm-direct-local, file:backend/app/models_mgmt/llm_admission.py

- `test_off_changes_nothing_but_counts_what_would_have_waited`
- `test_on_counts_the_request_as_running_and_gives_the_slot_back`
- `test_on_does_not_let_a_swap_cut_a_running_internal_request` — 害 (d)/(b): 内部の要求が A を使っている最中に B の要求が来ても、B の載せ替えは A の終わりを待つ。
- `test_on_waits_while_gpu_is_lent_and_never_restarts_the_lent_model` — 害 (c): Add-on が GPU を借りている間は待つ。待っている間に載せ直さない（起動の確認を呼ばない）。
- `test_on_waits_during_exclusive_but_the_owner_passes`
- `test_on_refuses_after_the_wait_limit_and_leaves_no_residue`
- `test_on_cancel_while_waiting_releases_everything`
- `test_skips_pre_admitted_and_non_managed_targets`
- `test_provider_complete_and_stream_go_through_the_admission` — runtime_provider の complete・stream_chat が、1 回の生成ぜんぶを入れ物で包む（起動・準備・推論）。
- `test_addon_ai_gateway_uses_the_same_container_only_when_enabled` — Add-on 用 AI ゲートウェイ（特許・ナレッジも通る）。切は今までの借り受けだけ（調停役の順番には並ばない）、入は入れ物ぜんぶ。
- `test_addon_ai_gateway_refuses_after_the_wait_limit_when_enabled`
- `test_a_model_that_could_not_start_says_the_recorded_reason` — 目的: 載せ替えの起動が断られたとき、呼んだ側（会話・外からの API）へ、書き留めた理由を返す。

### backend/tests/test_llm_chokepoint.py

目的: LLM の出口が runtime_provider（post_json・check_destination）の 1 か所であること。 目的: Workflow のノード・RAG・クラウドの管理通信が、呼び出し元の名乗り（client）・機密の印・ローカル限定・ 秘密のスコープの検査を同じ関所で受けること、守るデータの関門が残ること、旧来の応答の形・エラー文が保たれることを、 実際には外へ出ない偽の通信で確かめる。 根拠: 2026-11-29 利用者「色々ルートがあるとどうにも防げないので、ルートの最適化と統廃合、整理整頓が大事」 （AGENTS.md「道は関所に集める」。route_verify.KNOWN_GAPS の LLM 直叩き 10 件を解消）。

- `test_post_json_names_the_caller_and_marks_confidential_for_the_gateway`
- `test_post_json_refuses_external_destination_for_confidential_and_in_secret_scope`
- `test_post_json_allows_loopback_even_in_secret_scope`
- `test_node_llm_goes_through_the_chokepoint_as_workflows`
- `test_node_llm_after_protected_data_stays_local_only_and_marks_the_request`
- `test_node_llm_external_url_is_stopped_in_secret_scope`
- `test_node_llm_http_error_text_is_kept`
- `test_ai_utility_embedding_and_agent_use_the_chokepoint`
- `test_rag_llm_embed_and_graph_go_through_the_chokepoint`
- `test_rag_embed_still_refuses_external_urls_and_post_llm_turns_refusals_into_rag_errors`
- `test_cloud_provider_calls_stop_in_secret_scope_before_sending`
- `test_route_gaps_for_the_llm_paths_are_gone`

### backend/tests/test_llm_gateway.py

目的: OpenAI互換ゲートウェイ。 OpenCode のように ControlDeck を経由せず llama.cpp を直接叩くクライアントにも KVの受け入れ制御を効かせるための層。認証はセッションCookieではなく専用APIキー。

- `test_key_is_issued_and_reported_with_base_url`
- `test_rotate_invalidates_previous_key`
- `test_gateway_requires_bearer_key`
- `test_models_listing_returns_registered_llm_aliases`
- `test_models_listing_reports_vision_and_loaded` — 画面の見た目の関門が、画像を読めるローカルのモデルを選べるよう vision・loaded を返す。
- `test_unknown_model_falls_back_to_highest_priority_llm`
- `test_admission_waits_using_shared_capacity` — ゲートウェイ経由でも await_capacity を通る（直結との差を無くすのが目的）。
- `test_direct_port_still_works_and_is_resolvable` — 8090 直結のままでも壊れない（ゲートウェイは任意）。
- `test_gateway_url_resolves_to_backend_port_for_idle_tracking` — ゲートウェイ経由でも「どのモデルが使われているか」を引けること。
- `test_autoconfigure_sets_everything_needed_to_connect` — 導入直後に手作業なしで繋がること。
- `test_install_autoconfigures_opencode_connection` — アドオン導入だけで通信できる状態になること（手作業を残さない）。
- `test_autoconfigure_failure_does_not_break_install` — 自動設定に失敗しても導入自体は成功させる（後から設定画面で直せる）。
- `test_default_target_prefers_loaded_endpoint` — 未指定時は起動中のエンドポイントを優先する。
- `test_internal_calls_resolve_gateway_url_to_real_endpoint` — 内部の生成はゲートウェイへHTTPで戻らず、同じ規則で実エンドポイントを叩く。
- `test_provider_selection_follows_resolved_endpoint` — ゲートウェイ宛のrequestは解決後のllama.cpp providerで処理される。
- `test_auto_model_follows_the_running_endpoint` — autoは「今動いているモデル」へ流す。クライアント側のモデル固定を外すための逃げ道。
- `test_auto_model_uses_the_selected_runtime` — Strata を選んでいるなら、何も載っていなくても先頭の llama.cpp モデルを起こさない。
- `test_stream_failure_is_reported_instead_of_an_empty_ok_stream` — 転送先の失敗を 200 の空ストリームにしない。
- `test_upstream_error_keeps_the_reason_and_bounds_the_body` — 転送先の本文はそのまま渡すが、上限は付ける（文法全体が返ることがある）。
- `test_gateway_endpoint_reports_the_selected_runtime` — ゲートウェイのアドレスはランタイムを変えても同じ。画面が選択の変化に気づけるよう返す。
- `test_retired_ollama_address_is_read_as_the_gateway` — 目的: 撤去した Ollama の宛先（loopback の 11434）が、古いワークフロー・OpenCode の設定・会話の記録に残っていても、

### backend/tests/test_llm_last_seen.py

目的: 最後に見えていたローカル LLM（Home の LLM カードのアンロード表示）。

- `test_remembers_the_running_model_and_returns_it_after_unload`
- `test_idle_zero_speed_does_not_erase_the_last_speed`
- `test_writes_only_on_model_change_and_unload`
- `test_survives_a_restart_and_ignores_a_loading_model`
- `test_broken_file_is_treated_as_nothing`
- `test_a_failing_disk_is_not_retried_every_poll`
- `test_two_loaded_models_keep_the_same_pick_while_both_idle`

### backend/tests/test_llm_providers.py

目的: 目的: LLM の provider の共通 API とライフサイクル（ロード・切替・同時ロード上限）が、管理下の接続先を隠して矛盾なく動くこと。 評価: 共通の経路と正規化（llama）、管理下は URL を隠す、gateway が llama の既定の接続先、外部 provider は変更を拒否、同時ロードは上限を超えず失敗した枠を返す、別モデルの起動と切替が互いを取り消す。 対象: feature:models, file:backend/app/models_mgmt/providers.py

- `test_provider_catalog_normalizes_available_and_managed_unavailable`
- `test_detected_provider_ids_include_endpoint_but_managed_ids_are_stable`
- `test_provider_api_and_workflow_compatibility`
- `test_removed_ollama_provider_is_not_found` — 目的: 撤去した Ollama の provider（id=ollama）を、画面や古いクライアントが操作しても落ちずに「見つからない」で返ること。
- `test_llama_adapter_lists_and_controls_each_catalog_instance`
- `test_external_provider_rejects_mutation`
- `test_common_provider_api_routes`
- `test_managed_provider_is_marked_so_ui_can_hide_endpoint_url` — 管理下のモデルは接続先を意識させない。
- `test_gateway_is_the_default_endpoint_for_llama_runtime` — llama.cpp運用時の既定接続先はゲートウェイ。
- `test_gateway_is_hidden_from_runtime_management_listing` — モデル管理の一覧には出さない。モデルを保有するのはllama.cpp側のため。
- `test_concurrent_loads_cannot_exceed_the_limit` — 判定と、判定の前提になる状態の変更が別々だと、両方が「空きがある」を見る。
- `test_a_failed_load_gives_its_slot_back` — 返さないと、以後その分だけ上限が目減りする。
- `test_reloading_a_model_that_is_already_loaded_is_allowed`
- `test_load_waits_for_another_models_start_then_proceeds` — 別のモデルの起動の途中に起動を頼まれたら、上限で失敗させず、先の終わりを待ってから進む（既定）。
- `test_load_switch_cancels_the_other_start` — 利用者が切り替えを選んだら、先の起動を止めてすぐ進む。

### backend/tests/test_llm_tasks.py

目的: 「AI を使う作業」の入切の表（models_mgmt/llm_tasks.py）。 目的: (1) 用途を切ると、ゲートウェイの入口・内部の生成の入口・Add-on 用 AI のどれも、理由つきの 403 で断る。ほかの用途は止めない (2) まとめて止めると、自動の作業（まとめ・下ごしらえ・一言要約・仕事・翻訳）と Noesis だけが止まり、会話は止まらず、個別の入切は変わらない (3) ニュースの作業の入切・モデルは news/settings.json の値そのもの（二重に持たない）。知らない id が混じれば何も変えない (4) 埋め込みは用途の切では止まらない 根拠: 2026-12-23 利用者「LLM を使う作業については入り切りをまとめて設定できるようにして」。 対象: feature:ai-gateway, api:PUT /api/v1/models/ai-tasks, file:backend/app/models_mgmt/llm_tasks.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/runtime_provider.py 評価: 値は手で決めた少数の組。生成そのものは呼ばない（入口で断られることを見る）。

- `test_defaults_everything_on_and_no_header`
- `test_usage_off_refuses_at_every_door_and_only_that_usage`
- `test_addon_all_off_covers_each_addon`
- `test_pause_stops_only_automatic_work_and_keeps_each_switch`
- `test_translate_queue_waits_while_off`
- `test_news_values_live_in_news_settings_and_bad_patch_changes_nothing`
- `test_embeddings_are_not_stopped_by_a_usage_switch`

### backend/tests/test_llm_trace.py

目的: LLM の使われ方の記録（呼び出し元ごと）・ゲートウェイの鎖の段ごとの時間・アイドル解放の影（models_mgmt/llm_trace.py）。 目的: 最適化（docs/design-llm-route-optimization.md の P1〜P4）の効果を数で確かめる材料を、振る舞いを変えずに残すこと。 ① 呼び出し元・種類・モデルごとの回数・トークン・時間・載せ替えが 1 分のまとめで出る（要求ごとにディスクへ書かない・軽い） ② ゲートウェイの 1 要求の中の段（認証・解決・調停・準備・借り受け・起動の確認・転送）と list_instances の回数・時間が出る ③ アイドル解放のとき「伸ばすべきだったか」を判断して記録するだけで、解放は止めない 根拠: 2026-12-01 利用者「LLM 関連機能の経路を棚卸しし、無駄や無理を排除して最適化」。設計書の「上乗せ 134 ms の主因は list_instances の引き直し 5〜7 回」は読んだ上での見立てで、この記録で確かめる。誰が使ったかがローカルでは記録に残らなかった。

- `test_record_call_aggregates_per_caller_kind_model_and_drains_once`
- `test_recording_never_writes_to_disk_per_request_and_is_light`
- `test_rows_are_capped_so_a_flood_of_names_cannot_grow_memory`
- `test_disabled_recording_changes_nothing_and_records_nothing`
- `test_caller_is_inferred_from_the_calling_feature_module_and_can_be_named`
- `test_live_stats_end_records_the_request_with_tokens_and_swap_flag`
- `test_tokens_are_read_from_the_tail_without_parsing_the_whole_body`
- `test_post_json_records_embed_rerank_and_direct_but_not_gateway_or_provider_calls`
- `test_chain_collects_stage_times_and_list_instances_count_across_threads`
- `test_stage_without_a_chain_is_a_noop`
- `test_local_llm_list_instances_is_counted`
- `test_gateway_request_records_stages_the_list_instances_count_and_the_caller`
- `test_gateway_failure_still_finishes_the_chain`
- `test_load_recorder_flush_stores_llm_metrics_and_usage_summary_reads_them`
- `test_usage_metrics_do_not_flood_the_default_load_series_or_summary`
- `test_hour_rollup_keeps_per_minute_sums_recoverable`
- `test_idle_release_is_judged_and_recorded_but_extends_only_after_two_quick_rereads`
- `test_late_reread_breaks_the_streak_and_is_not_counted_as_quick`
- `test_median_gap_between_recent_calls_is_reported`
- `test_idle_history_survives_a_restart_and_keeps_following_the_pending_reread`
- `test_idle_unload_once_records_the_shadow_and_still_stops_the_model` — 記録を足しても解放は今のまま（止める・止めない判定を変えない）。
- `test_llm_usage_api_and_report_show_usage_by_caller`

### backend/tests/test_load_history.py

目的: 負荷の記録（diagnostics/load.py・loadstore.py・procstats.py）。 目的: 最適化の材料にする負荷（CPU・PSI・メモリ・ディスク・GPU・組ごとの内訳）を、再起動で消えない形で 1 分ごとに残す。計算の誤り（差分・組分け）と、保持・間引き・書き出しの権限が崩れないこと。 根拠: 2026-11-29 利用者「処理負荷率や読み書き、メモリ利用率などを計測しておき、今後の最適化につなげたい」。

- `test_proc_deltas_from_a_fake_proc`
- `test_classify_groups_by_unit_and_name`
- `test_process_sampler_groups_cpu_rss_io_and_detects_model_units`
- `test_recorder_aggregates_avg_and_max_and_writes_once_per_minute`
- `test_only_top_services_are_kept_and_models_start_stop_are_marked`
- `test_hour_rollup_retention_and_size_cap`
- `test_merge_weights_and_service_missing_minutes_count_as_zero`
- `test_load_api_is_admin_only_and_exports`
- `test_load_export_is_refused_for_non_admins`

### backend/tests/test_local_llm_gateway.py

目的: Regression coverage for the remaining managed llama.cpp runtime.

- `test_local_llm_lists_only_managed_llama`
- `test_local_llm_ready_dispatches_to_llama`
- `test_provider_selection_keeps_llama_and_generic_endpoints`
- `test_gateway_dispatches_strata_alias_without_rewriting_other_models`
- `test_strata_registration_remains_explicit_and_preserves_models`
- `test_auto_does_not_choose_unactivated_strata`
- `test_cold_auto_uses_runtime_preference_but_keeps_running_and_explicit_models`
- `test_ensure_ready_by_gateway_url_warms_the_resolved_model`
- `test_ensure_ready_by_gateway_url_without_registered_model_is_false`

### backend/tests/test_localhost_access.py

目的: 手元からの呼び出しだけ資格情報を省く。外から名乗れないことを確かめる。

- `test_loopback_addresses_with_the_client_header_are_local`
- `test_addresses_reachable_from_outside_are_never_local`
- `test_the_client_header_is_required`
- `test_forwarded_headers_cannot_claim_to_be_local`
- `test_a_relay_on_this_machine_does_not_make_outside_requests_local` — 目的: 同じ機械の中継を通った外からの要求を、手元とみなさない。
- `test_only_requests_addressed_to_loopback_names_are_local` — 目的: 名前の向き先を 127.0.0.1 に変える頁（DNS rebinding）と、header を足さない中継を塞ぐ。評価: Host が loopback の名前だけ手元。
- `test_an_old_http_version_or_a_missing_host_is_not_local` — 目的: header を足さない設定の中継（長く nginx の既定だった形: HTTP/1.0・Host は中継先の名前）を、手元とみなさない。
- `test_every_client_we_ship_speaks_http_1_1` — HTTP/1.0 を手元とみなさない決まりが、自分の呼び手（httpx・urllib・curl・node）を締め出さない。箱の中継は中身を変えずに渡すか httpx を使う。
- `test_a_request_without_a_peer_address_is_not_local`
- `test_llm_gateway_needs_no_key_from_this_machine_but_still_does_from_outside`
- `test_expired_mcp_token_is_refused_even_from_this_machine` — 目的: 期限切れの MCP token は loopback からでも通さない。根拠: 漏れた古い token が永続的に使える
- `test_a_tampered_token_is_refused_even_from_this_machine` — 期限を見ないだけで、署名を見ないわけではない。
- `test_a_host_that_is_not_just_a_name_and_a_port_is_not_local` — 目的: Host の読み方が中継とこちらでずれる書き方を、手元とみなさない。根拠: 2026-12-23 の再評価（@ と / を含む値の後ろ半分を宛先と読んでいた）。
- `test_two_hosts_are_not_local` — 目的: Host が 2 つある要求で、都合のよい方だけを見ない。
- `test_relay_headers_spelled_with_other_marks_are_seen` — 目的: 下線で書いた中継の header も見る（下線とハイフンを同じ名前として渡す中継がある）。
- `test_the_client_header_given_twice_is_not_local`

### backend/tests/test_logs_redaction.py

目的: 目的: ログの閲覧（API・ダウンロード・WebSocket・journal・カスタム）が、秘密を伏せ、範囲に閉じること。 評価: API・ダウンロード・WebSocket で秘密が伏せられる。journal は固定 argv で登録された unit だけ読め、削除できない。カスタムのログは範囲に閉じ、伏せ・ストリーム・削除ができる。分割・巨大な行でも伏せる。 対象: feature:logs, file:backend/app/logs

- `test_log_api_download_and_websocket_redact_secrets`
- `test_redacted_line_buffer_handles_split_and_oversized_lines`
- `test_custom_log_file_is_contained_redacted_streamed_and_deleted`
- `test_journal_source_uses_registered_unit_and_cannot_be_deleted`
- `test_journal_reader_uses_fixed_argv_and_redacts`

### backend/tests/test_mac_sandbox.py

目的: Mac の箱と一時の実行（app/platforms の seatbelt・mac_supervisor・mac_tool）。 目的: Linux の systemd-run・podman と同じ指定で、Mac でも同じ守り（書ける場所・読めない場所・通信・時間・子の片付け）になること。 根拠: 2026-12-22、Mac で OpenCode・Nexarch・Project Lab が動かなかった（systemd と podman が無い）。守りを省いて動かすのではなく、 sandbox-exec で同じ守りを作った。 対象: 外へ書けない・秘密を読めない・許した所には書ける・許した port だけへつながる・時間切れ・残った子の片付け・知らない指定の拒否。 評価: 本物の sandbox-exec を macOS でだけ動かす。Linux では、渡す引数と窓口の答えが今までと変わらないことを確かめる。

- `test_a_box_only_touches_what_it_was_given` — 箱: 許した所に書け、外へ書けず、秘密もリンク越しに読めず、許した port だけへつながる。
- `test_a_read_only_place_inside_a_writable_one_stays_read_only` — 書ける場所の中の「読むだけ」は、フォルダの名前を変えても外せない。
- `test_nothing_is_left_running_after_a_box` — 親から離れた子も、箱が終わったら残らない。
- `test_a_pod_gives_its_boxes_private_dev_ports` — 関所つきの pod: 中継の port と、箱に割り当てた開発用の port だけへつながる。`/tmp` は専用の場所になる。
- `test_a_unit_keeps_the_same_protection` — 一時の実行（Project Lab）: 書けるのは ReadWritePaths だけで、InaccessiblePaths は読めない。
- `test_a_unit_stops_at_its_time_limit`
- `test_a_unit_started_from_a_thread_that_blocks_signals_can_be_stopped` — 本体は合図を止めて待つ。それを引き継ぐと、停止の合図が届かず止められなかった（2026-12-23）。
- `test_unknown_requests_are_refused_instead_of_ignored` — 守りの指定を読み飛ばすと、守っているつもりで守れない。知らない指定では動かさない。
- `test_a_path_cannot_add_rules_to_the_profile`
- `test_linux_answers_are_unchanged` — Linux の窓口: 道具は PATH から探し、足した口は何も変えない。
- `test_linux_boxes_get_the_same_arguments` — Linux の箱の引数に、Mac のための port の公開が混ざらない。
- `test_other_spellings_of_a_hidden_place_stay_hidden` — 隠す場所を別の書き方（大文字小文字・/System/Volumes/Data・/.vol）で指しても、指定の側が別の書き方でも読めない。
- `test_the_box_guard_knows_other_spellings_of_secret_places` — `~/.SSH` は、大文字と小文字を区別しない OS（macOS）では `~/.ssh` と同じ場所なので断る。区別する Linux では今までどおり。
- `test_the_terminal_can_see_and_interrupt_its_foreground_command` — 端末の作業場所の表示と、前面のコマンドだけを止める合図が、/proc の無い OS でも効く。
- `test_three_dimensional_models_are_served_with_their_type` — Mac の Python は .glb を知らず、Project Lab の 3D が「ただのデータ」として渡っていた。
- `test_the_lean_check_runs_in_a_box_without_network` — Lean の検証（AI が書いた証明を動かす）は、作業フォルダの外へ書けず、通信もできない箱の中で動く。偽の lean で囲いだけを見る。
- `test_without_a_box_the_mac_refuses_instead_of_running_unguarded` — 箱が使えないとき、Mac は囲いなしへ逃がさず理由を出す。Linux は今までどおり（どちらも OS の答えだけで決まる）。
- `test_a_box_cannot_take_a_port_aonexis_uses` — AONEXIS が使う番号（本体・ランタイム・中継。ここでは偽の番号）は、IPv4・IPv6・全部の口・UDP のどれでも先に取れない。空き番号とほかの番号は使える。
- `test_only_the_owner_can_wait_on_its_ports` — 公開した番号・割り当てられた番号は、その箱だけが使える。中継は、自分の番号を名指しされたときだけ待てる。
- `test_a_box_is_refused_when_the_port_list_is_missing`
- `test_the_port_list_covers_the_server_and_registered_apps` — 一覧は、設定・登録から作る。登録した番号が増えれば入る。
- `test_the_supervisor_does_not_expose_the_keys_it_hands_over` — 箱へ渡す鍵と、頼んだ側から引き継いだ鍵を、見守りの引数・環境変数に残さない。
- `test_a_relay_forgets_its_key_after_reading_it` — 中継は、読み終えた鍵の環境変数を消す（自分では読め、ほかからは見えない）。
- `test_an_open_udp_port_is_closed_but_lookups_are_not` — 外からも届く UDP の待ち受けは止める。DNS の問い合わせのような、番号を OS に任せた UDP では止めない。
- `test_an_idle_box_only_looks_at_new_processes` — 見守りの負荷: 何も起きていなければ、機械の全部のプロセスを毎回は調べない。片付けのときは全部を調べる。
- `test_the_chat_server_box_may_wait_on_its_own_port` — OpenCode の会話サーバーの番号は「AONEXIS が使う番号」なので、その箱にだけ名指しで許す（中継の pod を使わないとき）。
- `test_dev_ports_never_include_a_port_aonexis_uses` — 目的: 利用者が AONEXIS に決めた番号が、箱へ割り当てる範囲（20000 番台）にあっても、箱へ渡さない。持ち主の無くなった組は戻る。
- `test_a_box_without_internet_receives_no_udp` — 目的: 外へ出ない箱は、番号を選んでも・替え続けても、UDP を受け取れない。TCP の開発サーバーへは箱の中からつながる。
- `test_a_pod_made_before_the_update_still_takes_boxes` — 更新の前に作った pod の状態には listen が無い。箱を足しても落ちない。

### backend/tests/test_macos_ai.py

目的: Mac の AI Assistant・ナレッジ・音声・スキルが、Linux の道具が無くても動くこと（Linux の動きは変えないこと）。 目的: (1) SearXNG を入れていない Mac で、Web の検索が 0 件にならないこと。Linux と、入れてある Mac では、検索の語を別の会社へ送らず失敗を出すこと (2) この Mac の Splash だけがあるとき、外へ出さない決まりの処理（特許・ナレッジ・スキルの検査）が使えること (3) ナレッジの保存先の守り（通信先のディスクに DB を置かない・動いている間に DB を移さない）が Mac でも効くこと (4) ffmpeg が無くても、音声を認識の形へ変えられること (5) 翻訳キューで Splash を選べること (6) 機械の種類・モデルが載るかの判断が Mac の作りに合うこと 根拠: 2026-12-23 の Mac の機能検証（利用者「結構な機能が動かない」）。どれも画面では使えるように見えて、失敗か空の結果になっていた。 対象: feature:chat, feature:knowledge, feature:models, file:backend/app/workflows/research_tools.py, file:backend/app/models_mgmt/ai_gateway.py, file:backend/app/workflows/searxng.py, file:backend/app/knowledge/doc_translate.py, file:backend/app/addon_runtime/ai.py, file:backend/app/knowledge/storage.py, file:backend/app/knowledge/storage_cli.py, file:backend/app/companion/talk.py, file:backend/app/workflows/asr.py, file:backend/app/models_mgmt/model_fit.py, file:backend/app/skills/scan/llm.py 評価: OS の口（platforms）と通信を差し替えて、Mac の道と Linux の道の両方を見る。音の変換だけは Mac で本物を動かす。

- `test_web_search_works_without_searxng` — 目的: 既定の検索（SearXNG）のままでも結果が出ること。根拠: Mac では 0 件のまま回答していた。対象: engine_search。評価: 1 件返り、2 ページ目は同じ結果を繰り返さない。
- `test_a_real_searxng_failure_is_still_reported` — 目的: Linux・入れてある SearXNG の故障・登録を確かめられないとき・接続先やエンジンの指定・画像の検索で、検索の語を黙って別の会社へ送らないこと。
- `test_searxng_counts_as_installed_only_when_its_program_is_here` — 目的: port の欄が空の SearXNG も「入れてある」とみなし、登録だけで実体が無いものは「入っていない」とみなすこと。
- `test_a_robot_check_is_a_failure_and_not_zero_results` — 目的: DuckDuckGo に断られたことを「結果 0 件」と取り違えないこと（代わりに使ったときも、名指しで選んだときも）。
- `test_a_refusal_stops_further_requests_for_a_while` — 目的: 断られた相手へ、続けて頼み続けないこと。根拠: 2026-12-25 の実測で、断られた後の検索 6 本も全部断られた。相手にも迷惑になる。
- `test_one_refusal_rests_briefly_and_a_second_one_rests_longer` — 目的: 1 本の拒否で、次の周の検索まで止めないこと。根拠: 2026-12-25 の実測で、1 本断られた約 15 秒後の 4 本が、送る前に自分の 60 秒の休みで全部失敗し、2 つの章が空になった。
- `test_a_burst_is_sent_at_once_and_the_rest_is_spaced` — 目的: 続けて送ってよい本数までは待たせず、その先だけ間隔を空けること。やめた検索が番を使い切らないこと。
- `test_advertisements_are_not_results_and_do_not_use_up_the_limit` — 目的: 広告を資料として読まないこと。根拠: 2026-12-25 の実測で、蓄電池の補助金の検索 12 件中 2 件が広告（duckduckgo.com/y.js）で、上位の枠も使っていた。
- `test_the_switch_is_visible_beside_the_source` — 目的: 別のエンジンで探したことが、利用者に見えること。根拠: 検索の語の送り先が変わる。出典の一覧は source を括弧で出す。
- `test_translation_queue_can_use_the_splash_of_this_mac` — 目的: 翻訳キューの一覧から Splash を選ぶと訳せること。根拠: 一覧には出るのに、この PC の登録だけを探して必ず「手元にありません」になっていた。
- `test_local_only_work_can_use_the_splash_of_this_mac` — 目的: 外へ出さない処理が Splash で動き、他の宛先・外のノードは断ること。根拠: 特許の AI・ナレッジの要約が Mac で全部 503 だった。
- `test_skill_reader_uses_a_loaded_splash` — 目的: スキルの検査（LLM の読み取り）が、載っている Splash を使うこと。根拠: Mac では「載るのを待っています」のまま終わらなかった。
- `test_network_disks_are_recognised_on_a_mac` — 目的: SQLite を通信先のディスク（SMB など）に置かせない守りが Mac でも効くこと。根拠: /proc が無く、種別がいつも空だった。
- `test_the_real_mount_does_not_depend_on_the_spelling` — 目的: 場所の書き方が違っても、同じディスクと答えること。根拠: Mac のディスクは大文字小文字を区別しない。
- `test_moving_the_database_is_refused_while_the_app_runs` — 目的: 動いている間に DB を移さない守りが Mac でも効くこと。根拠: systemctl が無く、いつも「止まっている」と見ていた。
- `test_an_unreadable_service_is_not_called_stopped` — 目的: launchctl が答えないとき、「止まっている」と言い切らないこと。根拠: 動いている本体の DB を移すと壊れる。
- `test_stopping_an_unreadable_service_is_not_a_success` — 目的: 動いているかを読めないとき、「止めました」と答えないこと。根拠: 読めないときの running は False なので、止める操作がすぐ成功になっていた。
- `test_model_fit_counts_shared_memory_once` — 目的: GPU と RAM が同じメモリの Mac で、同じ量を 2 回数えて「載る」と言わないこと。根拠: Mac の目録は全部「不明」だった。
- `test_this_machine_is_listed_with_its_own_kind` — 目的: 機械の一覧で、この Mac が Linux と出ないこと。根拠: 種類が固定の文字だった。対象: node_kind。評価: Mac は mac、Linux は linux。
- `test_linux_has_no_substitute_for_ffmpeg` — 目的: Linux では ffmpeg だけを使い、画面にも WAV で送らせないこと。根拠: 本番の命令は変えない。対象: wav_argv・asr.status。評価: Linux は None と False。
- `test_sound_is_converted_without_ffmpeg` — 目的: 読み上げの音を、時計が鳴らせる形へ変えられること。根拠: Mac では「ffmpeg がありません」で止まっていた。対象: talk._pcm_without_ffmpeg。

### backend/tests/test_macos_documents.py

目的: Mac で PDF の取り込みと文字の読み取り（OCR）が、追加の導入なしで動くこと。 目的: poppler・tesseract の無い Mac でも、AONEXIS が使う呼び方のまま PDF の文字・ページの絵・埋め込みの絵・OCR が得られること。 根拠: 2026-12-23 の Mac の機能検証。PDF の登録が「pdfinfo がありません（sudo apt install …）」で必ず失敗していた。 対象: file:backend/app/platforms/macos_documents.py, file:backend/app/platforms/macos_tools/run, file:backend/app/platforms/macos.py 評価: 試験の中で作った PDF を、本番と同じ名前の道具として別プロセスで呼ぶ。Vision を使う OCR は Mac でだけ流す。 Homebrew の本物があればそちらが先に見つかること、Linux の PATH が変わらないことも見る。

- `test_every_name_is_an_executable_entry` — 目的: 5 つの道具の名前で呼べること。根拠: 名前はリンクなので、写し方しだいで実行の印が落ちる。対象: macos_tools。評価: 全部を実行できる。
- `test_pages_and_pictures_come_out_in_the_names_the_app_reads` — 目的: ページ数・ページの絵・埋め込みの絵が、AONEXIS の読む名前と形で出ること。根拠: 出力の名前が違うと取り込みは 0 件になる。
- `test_a_broken_pdf_is_an_error_not_an_empty_result` — 目的: 読めない PDF を「文字なし」と取り違えないこと。根拠: 空の結果は、成功として登録されてしまう。対象: pdfinfo・pdftotext。評価: 終了コードが 0 でない。
- `test_one_broken_page_does_not_lose_the_others` — 目的: 壊れたページが 1 つあっても、ほかのページの文字と絵が残ること。根拠: 取り込みは 50 ページずつ読むので、1 ページの失敗で 50 ページぶんが黙って空になっていた。
- `test_one_broken_picture_does_not_lose_the_others` — 目的: 壊れた絵が 1 つあっても、ほかの絵が残ること。根拠: 1 枚の失敗で、その後ろの絵が全部無くなっていた。
- `test_layout_keeps_columns_and_plain_text_follows_the_reading_order` — 目的: 2 段組みの左右が 1 行につながらず、表の升も同じ桁にそろうこと。根拠: 位置を見ずに出していて、段の間の空きが消えていた。
- `test_a_turned_table_reads_like_an_upright_one` — 目的: 横向きの表・逆さのページでも、値が行ごとに分かれること。根拠: 隣の行の値がくっつき、12.5 と 4567 が 1 つの数に見えていた。
- `test_a_sideways_note_does_not_mix_into_the_lines` — 目的: 余白の横向きの文字（受付の印など）が、本文の行に 1 字ずつ混ざらないこと。根拠: 行の頭に別の字や数字が付くと、値が変わって読める。
- `test_a_column_of_thin_letters_stays_straight` — 目的: I・l・1 のような細い文字だけの列が、行ごとに右へずれないこと。根拠: 前の行の細い文字の終わりより右から始めていて、階段状になっていた。
- `test_a_page_without_a_size_is_skipped` — 目的: 大きさの無いページ（切り抜きの枠が紙の外）があっても、後ろのページの絵が出ること。根拠: 0 で割って、そこで止まっていた。
- `test_vertical_text_is_not_cut_into_rows` — 目的: 縦書きの文が、横の行に切り直されないこと。根拠: 位置で行を組むと、隣の列の文字が 1 行に並ぶ。対象: pdftotext -layout。評価: 列ごとに続いた文字で出る。
- `test_text_goes_to_the_file_that_was_asked_for` — 目的: 出力先を渡されたのに、作らずに成功しないこと。根拠: 標準出力へ書いて成功を返していた。対象: pdftotext。評価: ファイルができ、書けない場所なら失敗。
- `test_a_huge_page_is_drawn_smaller` — 目的: 大判のページで、メモリを使い切らないこと。根拠: 4000pt 四方を 200dpi で描くと 1.4GB 使った。
- `test_stopping_the_tool_stops_the_reading` — 目的: 時間切れで止めたとき、読み取り（osascript）だけが残って動き続けないこと。根拠: 呼ぶ側が止めるのは自分が起動した 1 つだけ。
- `test_ocr_reads_text_and_reports_positions` — 目的: 絵の中の文字と位置が取れること。根拠: 図の番号の検出は TSV の位置を使う。対象: tesseract の代わり。評価: 文字の一致と、絵の中に収まる枠。
- `test_japanese_is_read_whatever_the_order_of_the_languages` — 目的: 言語を eng+jpn の順で渡しても、日本語が読めること。根拠: Vision は英語が先だと日本語を英字に読み違える。文書の読み取り（docextract）はこの順で呼ぶ。
- `test_homebrew_wins_and_linux_is_untouched` — 目的: 本物があれば本物を使い、Linux では何も足さないこと。根拠: 本番は Linux で、apt の poppler・tesseract を使い続ける。

### backend/tests/test_macos_ops.py

目的: Mac の「管理と情報」（System・Files・Apps・電源・診断）の、OS で違うところ。 目的: Mac で、画面の数値が本当の値になり、押せるボタンが動き、秘密の場所が別の書き方でも読めないこと。Linux の命令が変わらないこと。 根拠: 2026-12-22 利用者「一通り Mac で機能検証を行い、Linux で動くようにしたまま Mac でも動くようにして」。実機で、CPU がほぼ 0%・ディスクが 4%・ 圧縮と展開が 403・~/.SSH/id が読める・許可コマンドと再読み込みと電源の予約が必ず失敗する、を確かめた。 対象: feature:system, file:backend/app/platforms, file:backend/app/files, file:backend/app/power 評価: OS の答えを偽物に替えて判断を確かめる。書き込みの禁止・排他の改名・launchd の予約は、macOS でだけ本物を一時フォルダで動かす。 この Mac の電源・画面は動かさない（conftest が命令を断る）。

- `test_disk_health_comes_from_the_physical_disk`
- `test_only_useful_disks_and_networks_are_listed`
- `test_disk_usage_counts_the_whole_container`
- `test_cpu_is_always_sampled_on_the_same_thread` — psutil は thread ごとに前回の値を持つ。別の thread で取ると、差が無く 0.0 になる。
- `test_closing_waits_for_the_running_sample` — 目的: 本体を閉じた後に、計測が動き続けないこと。
- `test_secret_places_are_refused_in_any_spelling`
- `test_startup_places_are_read_only`
- `test_rename_never_overwrites`
- `test_changing_only_the_case_of_a_name`
- `test_a_hard_link_is_another_file_when_renaming` — 同じ中身を指す別の名前へ変えると、OS は何もせず成功と答える（変わっていないのに、変えたと出る）。
- `test_a_folder_is_not_put_inside_itself_by_another_spelling` — 「…/Foo」を「…/foo」へ移すと、自分の中へ写してから元を消すので、中身が全部消えていた。
- `test_linux_still_tells_the_two_spellings_apart`
- `test_other_entrances_to_the_same_files_are_refused_everywhere` — realpath でも元の書き方に戻らない入口。通すと、~/.ssh などを断る決まりをすり抜ける。
- `test_commander_refuses_secrets_in_any_spelling` — Files だけでなく、作業フォルダ・資料・モデルの選択でも、別の書き方で秘密の場所と data に入れないこと。
- `test_health_command_cannot_write_and_is_stopped_in_time`
- `test_health_command_leaves_no_detached_child` — start_new_session の子は、命令と別の組になるので、組をまとめて止めても残っていた。
- `test_many_short_commands_are_not_counted_as_too_many` — 終わった子を数え続けると、短い命令を順に呼ぶだけの確認が、使いすぎとして止まる。
- `test_platforms_load_where_memory_limits_do_not_exist` — Windows には resource が無い。子の中（fork の後）で初めて読み込むのも避ける。
- `test_power_uses_the_ordinary_menu_actions`
- `test_reload_is_refused_when_nothing_would_restart_us`
- `test_schedule_is_rounded_up_and_not_run_when_late`
- `test_timer_fires_once_at_the_chosen_minute_and_can_be_cancelled` — 本物の launchd に、ファイルを作るだけの予約を置く。先の予約は消せば残らない。
- `test_screen_can_be_switched_without_a_desktop_manager`
- `test_server_mode_is_not_offered`
- `test_remote_desktop_switch_only_saves`
- `test_processes_are_grouped_by_the_agent_that_started_them`
- `test_load_history_reads_processes_without_proc`
- `test_restart_history_without_a_journal`
- `test_browser_is_found_outside_the_path`
- `test_processes_are_found_by_their_arguments`
- `test_extract_worker_starts_and_is_stopped_when_it_uses_too_much` — macOS は RLIMIT_AS を下げられず、子が 1 つも起動しなかった。上限を付けられない OS では親が見張る。
- `test_deck_commands_use_the_installed_python` — 目的: `./deck.sh admin`・`passwd`・`knowledge` などが、macOS 付属の古い Python を見て止まらず、入れてある Python と設定で動くこと。

### backend/tests/test_macos_ops_tools.py

目的: Mac で、本番の操作の道具（control_deck.ops_*）と診断が、launchd の常駐・ログ・メモリ不足の記録を読んで操作できること。 目的: systemctl・journalctl・ss の無い Mac でも、一覧・様子・ログ・起動・停止・再起動が Linux と同じ道具・同じ語で使えること。 根拠: 2026-12-28 利用者「MACで色々な機能が使えないが一通りつかえるようにして」。道具が systemctl などを直に呼んでいた。 対象: addons/ops_tools.py・diagnostics/journal.py と、その下の platforms（macos・launchd_units・launchd_web・macos_logs）・server.log_config。 評価: 読み替えはどの OS でも確かめる。実際の launchd は macOS でだけ、一時フォルダの印が付いた常駐を作って動かし、必ず片付ける。 Linux で打つ命令が変わらないことは test_ops_tools.py。

- `test_a_real_service_is_listed_read_restarted_and_stopped` — 目的: 道具の側から、常駐の一覧・様子・ログ・再起動・停止・起動が通しで効くこと。
- `test_a_real_service_that_gave_up_is_a_problem_and_a_crash` — 目的: 起動に失敗し続けて諦めた常駐が、道具の一覧と診断の「常駐の異常終了」に出ること。
- `test_a_surviving_agent_run_is_found_and_stopped` — 目的: 本体が起動し直した後も残った OpenCode の実行を、Mac でも見つけて止められること。
- `test_open_ports_are_read_with_their_reach` — 目的: 開いているポートと、機械の外から届くかを読めること。評価: 自分で開いた 2 つの口が loopback と all で出る。対象: MacPlatform.listening。
- `test_launchd_states_become_the_same_words` — 目的: launchctl print の答えが systemd の語になること。評価: 動作中・起動し直し・異常終了・正常終了・合図での停止。対象: describe・outputs。
- `test_registrations_are_read_from_the_domain` — 目的: 登録の一覧から pid・終了コード・名前を読み、読めないときに「異常なし」と言わないこと。
- `test_registrations_can_be_read_even_inside_a_sandbox` — 目的・根拠: 上の試験と同じ。評価: この試験は隔離の中（one.sh・本番の写し）でも外でも流れ、どちらでも登録が読める。
- `test_the_web_service_is_shown_under_its_registered_name` — 目的: 本体は、登録の名前を変えた導入でも同じ unit 名で見え、再起動は 3 秒後に自分から行うこと。
- `test_operations_that_cannot_work_here_say_why` — 目的: 隔離した環境や開発ツールの無い Mac で、操作が「失敗しました」だけで終わらず理由を返すこと。評価: 409 と理由。
- `test_one_time_jobs_are_shown_with_their_output` — 目的: 箱の中継などの 1 回きりの処理（cd-*）も、動いている間と失敗した後に一覧へ出て、出力を読めること。
- `test_log_files_are_read_by_time_and_weight` — 目的: 時刻と重さを行の中から読み、期間の外の行を出さず、確かでない行には断り書きが付くこと。
- `test_times_with_a_zone_are_understood` — 目的: 時刻の書き方が違う道具のログも期間で絞れること。評価: Z・+09:00・ミリ秒・括弧つきが同じ時刻、時刻でない行は None。対象: macos_logs._at。
- `test_every_line_of_the_web_log_has_a_time_where_there_is_no_journal` — 目的: 本体のログのアクセスの行にも時刻が付くこと（Linux は journal が付けるので変えない）。
- `test_processes_stopped_for_memory_are_read_from_the_system_reports` — 目的: Mac で、メモリ不足で止められたプロセスが診断に出ること。読めないときに「なし」と言わないこと。
- `test_the_report_says_when_memory_records_cannot_be_read` — 目的・根拠: 上の試験と同じ。評価: 読めないときだけ「記録を読めません」、読めて 0 件なら「なし」。対象: 診断レポートの OOM の節。

### backend/tests/test_macos_self_update.py

目的: Mac（launchd）での本体の更新・前の版へ戻す。 目的: 画面の「本体を更新」が Mac でも最後まで進み、どこで失敗しても元の版の本体が動いている状態で終わること。別の名前の本体には触れないこと。 根拠: 2026-12-22、Mac では更新の確認だけができて適用が始まらなかった（systemctl・systemd-run・.venv を直に呼んでいた）。 対象: feature:self-update, file:backend/app/platforms/launchd_web.py, file:deploy/macos/install.sh, file:deploy/macos/run-web.sh, file:scripts/backup.sh 評価: launchctl は偽物（登録と pid を覚えるだけ）で、残った登録・pid・git の位置・状態の記録を見る。本物の launchd での通しは実機で別に確かめる。

- `test_restart_waits_for_the_next_process_and_touches_only_its_own_service`
- `test_a_process_that_ignores_the_signal_is_forced_to_stop`
- `test_restart_reports_why_it_failed`
- `test_the_update_runs_as_a_separate_one_shot_job`
- `test_a_running_update_is_not_replaced`
- `test_a_full_disk_is_reported_instead_of_staying_scheduled` — 仕事のファイルを書けないとき、「開始待ち」のまま固まらず、理由を出して失敗で終わること。
- `test_an_update_that_vanished_becomes_a_failure_once` — ログアウト・再起動・kill で仕事が消えたら、どこから読んでも失敗になり、履歴に 1 件だけ残り、次の操作を断らないこと。
- `test_an_update_is_not_failed_by_mistake` — 仕事自身や画面が、生きている更新・終わった更新を失敗に書き換えないこと。
- `test_every_failure_ends_on_the_old_version_with_the_app_running`
- `test_the_screen_says_why_it_cannot_update` — 版の表示は残し、更新の釦は押せず、始める口も断る。
- `test_an_isolated_copy_can_opt_in_to_updates_only` — 目的: 通信を断った写しでも、起動の設定で選んだときだけ画面から更新できる。launchd に登録できなければ、選んでも断る。
- `test_the_sandbox_is_asked_whether_launchd_can_be_used` — 目的: 隔離の中かどうかではなく、launchd へ登録できるかで判断する。根拠: 2026-12-24 の実測（許しがあれば登録でき、通信は断たれたまま）。
- `test_a_version_without_the_mac_updater_is_refused_before_anything_starts`
- `test_git_is_not_called_without_the_developer_tools` — 道具が無いときに /usr/bin/git を呼ぶと、サーバの画面に取得の窓が出る。
- `test_preparing_updates_only_what_changed_and_never_touches_launchd`
- `test_going_back_after_a_failed_build_needs_no_rebuild` — 新しい版のビルドが失敗したあと、前の版のソースへ戻せば、前の画面がそのまま使える（回線が切れていても戻れる）。
- `test_going_back_offline_after_the_new_screen_was_built` — 新しい版の画面まで作ったあとで失敗し、通信も切れているとき、控えた画面と取得済みの部品で前の版へ戻れること。控えは 1 つより増えない。
- `test_a_broken_app_build_does_not_stop_the_update`
- `test_preparing_refuses_a_place_that_is_not_installed`
- `test_the_launcher_hands_over_the_service_name_and_the_place`
- `test_the_backup_reads_the_installed_place_and_can_be_restored` — venv と設定がソースの外にある導入でも作れ、復元の検査に通ること（macOS の tar は ._ の付いた余分なファイルを入れ、検査で断られていた）。

### backend/tests/test_macos_sensors.py

目的: Mac の温度とファンの読み取り（platforms/macos_smc.py）と、Linux の読み方を変えないこと（monitoring/collector.py）。 目的: Mac では本体のセンサーの値を出し、Linux では今までどおり hwmon の値を出すこと。読めない機械で監視を止めないこと。 評価: センサーの部品の代わりの口を渡し、出る値・送った命令・読めない時の動きを見る。Mac では本物も 1 回読む。 対象: app/platforms/macos_smc.py、app/platforms/macos.py、app/monitoring/collector.py。 根拠: 2026-12-27 利用者「MACの温度取得と、MACのファン速度とか見れないか？」「Linux側の取得を壊さないようにMACだとMAC用の適切な値に修正して」。

- `test_the_hottest_core_the_gpu_and_the_fan_are_read` — CPU は Tp・Te、GPU は Tg の一番熱い所。ほかの場所（TPD0）や、数でない値（Tp09）は混ぜない。書き込みの命令は送らない。
- `test_a_sleeping_core_is_not_shown_as_a_temperature` — 眠っているコアは 0・負の値・決まった大きな値を返すことがある。全部がそうなら、値なし（0 度と出さない）。
- `test_every_kind_of_mac_fan_is_shown_as_it_is` — ファンの無い Mac は値なし、止まっているファンは 0、2 つあれば速い方。
- `test_a_silent_controller_gives_no_values_and_is_opened_again` — 答えない間は値なしで、例外を出さない。次に読む時に開き直して、また出る。開けない機械でも同じ。
- `test_linux_still_reads_its_own_sensors` — OS が値を直に渡さなければ（Linux）、温度は k10temp などの最初の値、ファンは read_cpu_fan の値をそのまま出す。片方が読めなくても、もう片方は出す。
- `test_a_mac_never_looks_for_the_sensors_of_linux` — Mac では自分の値だけを使う。読めない時も hwmon を探さず、値なしで監視を続ける。
- `test_the_real_mac_answers` — この Mac の本物の部品を読む。仮想の Mac にはセンサーが無いので、値なしも認める。

### backend/tests/test_macos_service.py

目的: macOS の導入・自動起動の登録・ログの上限（deploy/macos/）。 目的: 登録の設定（plist）が、引数を変えずに渡し、落ちたら戻り、終わりの処理を待つ形で作られること。危ない指定を断ること。 評価: print が出す plist の中身と、断るときの終了コード。登録そのものは実機の状態を変えるので試験では行わない。 対象: feature:self-update, file:deploy/macos/service.sh, file:deploy/macos/install.sh, file:deploy/macos/rotate-logs.sh, file:deploy/macos/build-app.sh 根拠: 2026-12-20 Mac mini への移行。手で起動したサーバーは再起動のあと戻らない。

- `test_the_plist_keeps_arguments_and_comes_back_after_a_crash`
- `test_unsafe_or_incomplete_requests_are_refused`
- `test_a_periodic_job_is_not_kept_alive`
- `test_large_logs_are_compressed_and_only_the_newest_generations_stay`
- `test_the_installer_refuses_bad_options_before_touching_anything` — 取得・作成の前に止まる（HOME を空のフォルダへ向け、何も作られないことで確かめる）。
- `test_the_app_builder_refuses_bad_options_before_writing`
- `test_the_app_is_built_for_the_given_server_and_leaves_nothing_else` — 改名（2026-12-21 ControlDeck → AONEXIS）の前に作ったアプリは片付ける。同じ名前でも別の識別子の物には触れない。
- `test_someone_elses_controldeck_app_is_left_alone`

### backend/tests/test_maintenance.py

目的: 目的: 定期保守（ヘルス・ログのローテーション・セッションと監査の掃除・sd_notify）が動き、自己状態の API が返ること。 評価: 全保守が成功する。ヘルスチェック、copytruncate のローテーション、期限切れのセッション・監査の削除、ソケット無しの sd_notify、自己状態 API。 対象: feature:self-update, file:backend/app/maintenance

- `test_log_rotation_copytruncate`
- `test_session_and_audit_purge`
- `test_run_maintenance_all_tasks_ok`
- `test_health_checks`
- `test_self_status_api`
- `test_sd_notify_without_socket`

### backend/tests/test_malware_scan.py

目的: 目的: 外から取り込んだファイル（モデル・ランタイム）のマルウェア混入を、登録の前に見つけて隔離すること。 評価: 危険な pickle（os.system を呼ぶ形。試験の中で作り、読むだけで実行しない）を blocked にし、安全な pickle・safetensors・ GGUF は通す。公開 SHA-256 の不一致・GGUF のテンプレートの悪用・偽装した実行ファイルを断る。HF の unsafe の印では 1 バイトも取らない。 取得（hf.download）で危険なら隔離へ移し、登録せず、診断に残る。 対象: file:backend/app/security/malware_scan.py, file:backend/app/models_mgmt/hf.py, route:external 根拠: 2026-12-05 利用者「最近ウィルスとかあるから、マルウェア混入チェック機能をつけて」。pickle の読み込みは任意コード実行になる （https://huggingface.co/docs/hub/security-pickle）。docs/design-malware-scan.md。

- `test_dangerous_pickle_is_blocked_without_executing`
- `test_dangerous_pickle_inside_torch_zip_is_blocked`
- `test_safe_pickle_safetensors_and_gguf_pass`
- `test_malformed_safetensors_is_a_warning_not_a_block`
- `test_gguf_template_abuse_is_blocked`
- `test_hash_mismatch_is_refused_and_match_passes`
- `test_executables_and_disguised_executables_are_blocked`
- `test_hf_unsafe_mark_is_read_from_the_api_json`
- `test_download_quarantines_a_dangerous_file_and_does_not_register`
- `test_download_refuses_before_fetching_when_hf_says_unsafe`
- `test_clamav_is_used_only_when_installed`
- `test_genuine_remote_model_code_is_a_warning_not_a_block`
- `test_python_with_unrelated_dangerous_calls_is_blocked`
- `test_existing_files_are_never_moved_to_quarantine`

### backend/tests/test_material_kinds.py

目的: 資料の種類の語彙（knowledge/material_kinds）が、探す・資料・AI の重みの全部の入口で同じ表として読まれること。 目的: 種類の id・表示名・並び・どこから引くか（手元の分野／Noesis の ident の形）が 1 か所だけにあり、検索の type・資料の分類・ search_weights（material_kind・INTENT_KINDS）がその表から導かれること。講座（ocw:）・参照コード（simref:）・ベンチマーク（simbench:）が 「一般」と別の 1 つの種類にだけ出ること（講座が「一般」と「技術」の両方に出ていた不具合）。古い呼び名（types=tech）は 3 つの種類へ読み替わること。 資料の一覧は、複数の種類を選べ、全部外すと全部になり、Noesis にだけある資料（題・種類・出どころ・家の中だけの印）も同じ表に並ぶこと。 評価: 表そのものと、API・関数の応答を確かめる（Noesis は読む口を差し替える。外へは出さない）。 対象: feature:knowledge, api:GET /api/v1/knowledge/documents, file:backend/app/knowledge/material_kinds.py, file:backend/app/knowledge/noesis_catalog.py 根拠: 2026-12-13 利用者「探すの項目がめっちゃ増えてきてる。技術と知識とかほぼ同じことを言ってると思う。分けてる意味あるんですか？同じであれば統合してほしい。 資料のところも、探すのところにないようなものもある。被っているものがあったら統一して、ユーザーに分かりやすくしてほしい」。

- `test_one_table_feeds_every_consumer`
- `test_ident_decides_exactly_one_kind_and_lecture_is_not_general`
- `test_old_names_read_as_new_types`
- `test_library_lists_noesis_materials_and_selects_several_kinds`
- `test_noesis_catalog_lists_by_ident_and_hides_other_docs`
- `test_consumers_see_lecture_by_their_own_range` — consumer ごとの守り: 家の中だけ（local_only）の講座は、画面（human）と手元の LLM（local）には出し、クラウド（cloud）へは出さない。区分が公開でない資料は誰にも出さない。
- `test_frontend_definition_is_generated_from_the_table` — 画面（frontend/src/api/materialKinds.generated.ts）は表から作った 1 つの定義だけを読む。表を変えたら `python -m app.knowledge.material_kinds --write` で作り直す。
- `test_library_counts_do_not_wait_for_slow_or_dead_noesis` — 目的: Noesis が応答しない・遅いときも、資料の件数の API（library.browse）は待たずに手元の件数を返す。
- `test_noesis_catalog_serves_stale_and_refreshes_in_background` — 目的: 覚えが古くても件数の API は古い行をすぐ返し、裏で読み直す（覚えの無効化は forget）。

### backend/tests/test_maya_probe.py

目的: maya_probe の Hy4-Flash の行（hy4_entry）: tools/hy4/download.json を catalog の形へ正しく写す。 目的: Models の Maya 登録画面に Hy4 の 4 サイズ（XS・S・M・L）を出し、n-gram テーブル（全サイズで 同じ 1 ファイル）と mmproj（画像）の在り処を Maya 本体（maya.py の hy4_entry・write_config_hy4）と 同じに保つこと。対応する登録の流れは test_maya_register.py の Hy4 の行で確かめる。 根拠: 2026-11-22 の依頼「Maya の設定に hy4 の対応を追加して」。Hy4 は mm3 と違い、trunk と n-gram テーブルが別々（00001 と 00002 のシャード）で、テーブルが XS のフォルダ 1 か所にだけ在る （S・M・L の setup が --models-dir から hard-link する）。この写し方が違うと、ファイルが在っても 「足りない」と出たり、登録が通っても setup がテーブルを見つけられない。 Maya 本体（v1.1.73、GitHub の mw00/project-maya）の maya.py の hy4_entry・hy4_model_step と tools/hy4/download.json で確かめた見方。

- `test_hy4_list_row_reads_the_manifest_sizes_and_memory`
- `test_hy4_xs_files_cover_trunk_ngram_and_mmproj_in_one_folder`
- `test_hy4_bigger_sizes_keep_the_shared_ngram_and_mmproj_in_the_xs_folder`
- `test_glm_derisked_files_are_at_the_repo_root` — Maya-M-Derisked は repo の直下にファイルがある（Maya 本体の "folder": ""）。取得の道へ手元のフォルダ名を付けない。
- `test_extra_quants_come_from_the_manifests_not_a_fixed_list`
- `test_ik2_small_reads_memory_thinking_and_remote_paths`
- `test_qwen_unsloth_spans_repos_and_is_not_downloadable_here`
- `test_ling_lists_only_sizes_with_files_and_takes_memory_from_maya`
- `test_every_family_has_a_maker_and_the_new_ones_get_notes`
- `test_qwen4moe_rows_are_known_and_fitq_is_recommended_single_repo`
- `test_qwen4moe_gguf_rows_span_repos_and_the_catalog_says_so`
- `test_qwen4moe_without_manifest_adds_nothing`
- `test_nemochonk_rows_are_known_and_read_sizes_and_memory_like_maya`
- `test_nemochonk_sizes_without_files_are_not_published` — 本番の Maya 1.2.24 は Maya-L の分だけ manifest にある。ファイルの無いサイズは「まだ公開されていません」。

### backend/tests/test_maya_register.py

目的: More Maya models beside the first: own alias, port, unit and config; registered from files on disk only. No engine, GPU, systemd or network: the setup and systemctl are replaced. 目的: Maya の「拒否の除去（ablate）」を ControlDeck から使えること。モデルの既定の入／切が config の ablate.default へ 書かれ、要求の ablate が Maya にだけ通り、対応しないモデルではスイッチが出ず入にもできず、設定の変更が監査に残る。 2026-12-21: 未取得の方向ファイルは明示的な ON のときだけ取得・検証し、失敗時は設定を変えない。稼働中の初回取得で自動停止しない。 根拠: 2026-12-19 の依頼「Maya の拒否の削除を入れて、ON/OFF を切り替えられるように」。エンジン（Maya 1.2.x の docs/SETTINGS.md「Refusal ablation per request」）は、方向のファイルが無いモデルでの ablate=true を 400 で断る。 評価: 偽の config とファイルだけ（エンジン・GPU 無し）。 対象: file:backend/app/models_mgmt/maya_s.py, file:backend/app/models_mgmt/gateway.py, api:PUT /api/v1/features/maya-s/models/{alias}/ablate

- `test_first_model_keeps_its_identity_beside_registered_ones`
- `test_starting_one_model_stops_the_other_first`
- `test_stop_without_alias_stops_whichever_runs`
- `test_catalog_is_ready_only_with_every_required_file`
- `test_register_refuses_missing_files_without_running_the_setup`
- `test_register_refuses_while_a_maya_model_runs`
- `test_register_runs_the_setup_offline_and_keeps_other_configs`
- `test_unregister_removes_only_the_config`
- `test_the_first_model_can_be_removed_but_keeps_its_engine_config`
- `test_registry_ignores_rows_that_could_escape_the_engine_folder`
- `test_download_plan_uses_the_repo_named_folder_and_checks_space`
- `test_download_fetches_only_the_manifest_files_at_the_pinned_revision` — 目的: マニフェストのファイルだけを、固定の revision から、自前の取得（Range で続きから）で取る。
- `test_download_refuses_without_space`
- `test_deleting_files_keeps_shared_tables_and_anything_outside`
- `test_refresh_after_an_engine_update_keeps_port_and_tuning`
- `test_glm_maya_s_from_the_sheet_comes_back_as_the_first_model`
- `test_registered_model_settings_write_the_engine_config` — 登録したモデル（DS-XS）の個別設定（2026-11-17 の依頼: 設定が一切無い）。エンジンの args・config へ書き、
- `test_deepseek_vision_is_detected_from_the_pack_and_can_be_switched` — DeepSeek（maya-ds4）は pack に vision tower が入っていて --vision off でなければ画像を読む（Maya #416）。
- `test_vision_flag_is_written_only_when_chosen_and_a_refusal_saves_nothing` — レビュー指摘（2026-11-18）: tower の無いモデルでほかの項目を保存すると --vision off まで書いていた
- `test_hy4_registers_its_alias_and_engine_arguments` — Hy4-Flash の登録: 別名 maya-hy4-xs、表示名「Hy4-Flash · Maya-XS」、setup への引数
- `test_hy4_l_hard_links_the_shared_table_from_the_xs_folder` — 目的: L だけを取ったとき（表は XS のフォルダに在る・Hy4 は未登録）、表を L のフォルダへ hard-link して登録する。
- `test_hy4_vision_comes_from_the_pack_and_deepseek_settings_stay_away` — Hy4-Flash の画像の判定: pack（hy4.txt の vision.dim）に入っていて --vision off でないとき。
- `test_hy4_download_plan_counts_the_shared_ngram_table` — Hy4-Flash の「ダウンロードして登録」の見積もり: trunk と共通の n-gram 表（S・M・L も
- `test_hy4_bigger_sizes_need_the_shared_ngram_placed_or_linked` — S・M・L の n-gram 表（全サイズ共通、XS のフォルダに在り）: このサイズのフォルダにも在るか、
- `test_selftest_warns_when_the_running_engine_and_the_vision_judgement_disagree` — 同じ食い違い（エンジンは読めるのに判定は読めない）が起きたら、自己診断で気付けるように。
- `test_flat_families_download_by_their_repo_path_and_multi_repo_is_refused` — qwen・ik2・ling は手元ではファイル名だけで並ぶが、repo の中の道は違う（Mini は Maya-L/ の下）。取得は
- `test_new_family_aliases_are_accepted_and_labelled`
- `test_deepseek_1214_pinned_download` — 1214 は 1017 と別の登録名で、本体と補助ファイルを各配布元の固定版から取る。
- `test_only_1214_in_deepseek_addition_catalog`
- `test_maya_never_opens_a_desktop_browser` — ControlDeck が裏で起動する Maya は、デスクトップでブラウザのページを開かない。
- `test_unregister_with_file_deletion_works_when_the_files_are_already_gone` — 元のファイルを先に消したモデルでも、「ファイルも削除する」つきで登録を消せる。
- `test_unregister_with_file_deletion_still_refuses_a_symlinked_folder` — 消す物が無いときは通すが、symlink の先（フォルダの外）は従来どおり消さない。
- `test_delete_route_reaches_the_maya_handler_not_the_tier_route` — DELETE /features/maya-s/models/{alias} は Maya の登録の削除に届く。
- `test_ablate_default_is_written_to_the_config_and_only_where_a_direction_exists`
- `test_ablate_missing_direction_uses_explicit_toggle_and_correct_checkpoint`
- `test_ablate_download_failure_preserves_config`
- `test_ablate_auxiliary_download_is_bounded_and_revision_pinned`
- `test_ablate_request_value_follows_request_then_model_default`
- `test_gateway_passes_ablate_to_maya_only`
- `test_ablate_endpoint_toggles_default_and_leaves_an_audit`
- `test_maya_provider_sends_ablate_in_the_payload_only_for_models_that_support_it`

### backend/tests/test_maya_s_addon.py

目的: Maya-S is strictly opt-in: code install, 96.5 GB download, and serving are separate. No network, GPU, systemd or real Maya payload is required for this test suite.

- `test_feature_registered_independently_from_strata`
- `test_runtime_uninstalled_has_no_files_or_automatic_models`
- `test_install_only_clones_official_release_and_never_runs_maya`
- `test_model_download_needs_an_explicit_prepare_and_selects_only_maya_s`
- `test_prepare_checks_space_and_refuses_invalid_gpu`
- `test_prepare_downloads_into_a_chosen_folder`
- `test_start_requires_preparation_and_uses_user_unit`
- `test_uninstall_rejects_running_service_and_preserves_weights`
- `test_uninstall_refuses_symlink_directory`
- `test_gateway_ready_never_starts_or_downloads_model`
- `test_installer_api_does_not_start_model`
- `test_partial_download_config_is_not_marked_ready`
- `test_old_s24_config_or_marker_never_claims_maya_s_ready`
- `test_lock_prevents_parallel_model_operations`
- `test_update_refuses_active_model_before_git_fetch`
- `test_default_gateway_does_not_autoselect_dormant_maya`
- `test_maya_provider_never_auto_starts_on_discovery`
- `test_health_requires_real_loaded_maya_s`
- `test_maya_port_conflict_prevents_start`
- `test_privileged_process_never_mutates_managed_maya`
- `test_settings_save_does_not_start_or_download`
- `test_settings_reject_outside_allowed_roots`
- `test_settings_while_running_rejected`
- `test_build_only_never_invokes_installer_or_engine`
- `test_maya_policy_selection_never_starts_model`
- `test_addon_maya_rejects_unready_and_vision`
- `test_models_page_status_endpoint_reports_without_side_effects` — Models画面は未準備かどうかで「ダウンロード／既存モデル」を出し分ける。
- `test_model_preparation_jobs_are_listed_as_model_jobs` — Modelsの進行表示は kind=model. のジョブを拾う。Maya-Sの準備・起動もそこへ出す。
- `test_built_reflects_upstream_hip_build_dir`
- `test_maya_provider_shrinks_output_budget_to_fit_context`
- `test_maya_provider_reports_prompt_longer_than_context`
- `test_maya_endpoint_uses_maya_provider`
- `test_gateway_fits_maya_output_budget`
- `test_prompt_room_reads_maya_token_count`
- `test_save_settings_enables_maya_output_clamp`
- `test_reasoning_effort_default_is_high_for_coding`
- `test_resetup_keeps_measured_env_and_turns_pictures_on`
- `test_vision_requests_reach_maya_once_its_encoder_is_set_up`
- `test_start_lowers_ondemand_helpers_but_refuses_other_llms` — 資料検索の補助（埋め込み・並べ替え）は Maya の起動を塞がず、先に降ろす。本物の LLM は 409。
- `test_chat_starts_the_requested_maya_model_when_stopped` — 止まっている Maya を AI チャットから使うと、要求したモデルを起動してから答える（他の runtime と同じ）。
- `test_verify_download_accepts_a_list_of_sha256` — 上流のマニフェストの sha256 は 1 つの値か、当てはまる値のリスト（どれかと一致すればよい）。

### backend/tests/test_memory_guard.py

目的: 常駐プロセスのメモリの肥大を抑える（glibc の arena の絞り・定期の返却）と、落ちた CLI の箱の中継の定期掃除。 目的: - 起動の最初に arena の数を絞る（server.main が thread を作る前に呼ぶ）。環境変数 MALLOC_ARENA_MAX があればそちらを尊重する。 - trim が空きを OS へ返し、結果（返した量・残りの匿名メモリ）を返す。返す量が大きいとき・残りが大きいときだけ記録する。 - 定期の返却が回り、失敗しても止まらない。 - 落ちた実行の中継（sandbox_gateway）を、箱（コンテナ）が無いものだけ定期に止める。動いている箱のものは触らない。 根拠: 2026-12-06 の実測。本番の RSS が再起動直後 0.4 GB から数時間で伸びる原因は、スレッドごとの glibc arena の積み上がり （smaps で 12 本の arena が 5 分ごとに 7〜9 MB 増加）。arena を 2 本に絞り malloc_trim すると、同じ負荷の模擬で 243 → 43 MB。 箱を使い終えた後の中継が、サーバー再起動で後片付けされず数時間残っていた（35〜46 MB が 3 本）。 対象: file:backend/app/maintenance/memory_guard.py, file:backend/app/maintenance/cli_box.py, file:backend/app/server.py

- `test_limit_arenas_calls_mallopt_unless_env_given`
- `test_limit_arenas_is_noop_without_glibc`
- `test_server_main_limits_arenas_before_anything_else`
- `test_trim_returns_freed_memory_from_other_threads` — 別の thread の arena に残った空きを返せる（返せた量は 0 以上・anon が数字で返る）。
- `test_report_logs_only_large_events`
- `test_trim_loop_runs_periodically_and_survives_errors`
- `test_sweep_stale_stops_relay_of_dead_box_but_not_of_running_box`
- `test_stale_window_is_short_and_maintenance_runs_the_sweep`

### backend/tests/test_memory_net_usage.py

目的: RAM の正味の利用量。 目的: Home・履歴・警告の RAM の割合が、プログラムが映して使っているファイル（モデル）を含めた正味の量になること。 根拠: 2026-11-17 DS-XS（Maya）でモデル約 75GiB をメモリに映して RAM をほぼ使い切っていたのに、psutil の percent（キャッシュを数えない）で 15% と出ていた（利用者「正味の利用量を出して欲しい」）。

- `test_mapped_model_files_count_as_used_but_idle_cache_does_not`
- `test_falls_back_to_psutil_when_meminfo_is_unreadable`
- `test_mac_amount_and_percent_use_the_same_count` — 目的: Mac で、メモリの量と割合が同じ数え方（総量 − 使える残り）になること。

### backend/tests/test_metrics_history.py

目的: 目的: メトリクスの履歴（分・時の集計）を、期間に応じた粒度で返し、再計算が冪等なこと。 評価: 1 日分は生の粒度、期間に応じて分・時の粒度を選ぶ。時間集計の再計算を繰り返しても同じ結果。 対象: feature:system, file:backend/app/monitoring

- `test_hourly_metrics_are_recomputed_idempotently`
- `test_metrics_history_selects_minute_and_hour_resolution`
- `test_metrics_history_keeps_raw_resolution_for_full_day`
- `test_metrics_history_fills_the_part_before_a_restart_with_minutes` — 目的: 本体を起動し直した直後も、ホームの線が前の時間を含むこと。

### backend/tests/test_metrics_stream.py

目的: metrics の配信が黙って止まらないことを守る。 いずれも実際に起きた不具合の再発防止。購読者が外されて無音になる、 保存の例外で毎分ぶんの記録が消える、無出力のときに何も送らない—— どれも画面からは「再接続中が居座る」「グラフが止まる」としか見えず、 症状から原因へ辿るのに時間がかかった。

- `test_slow_subscriber_stays_subscribed_and_gets_newest` — 遅い購読者を切り離さない。
- `test_flush_minute_persists_when_rows_for_the_hour_already_exist` — 保存が毎分 TypeError で落ちないこと。
- `test_metrics_stream_sends_stale_heartbeat_while_no_new_value` — 新しい値が来なくても黙らない。

### backend/tests/test_migrations.py

目的: 目的: DB のマイグレーションが、新規・旧版・PostgreSQL のいずれでも安全に最新へ上がり、ずれを隠さないこと。 評価: 新規は backup なしで head へ。旧データベースは 1 度だけ検証つきで backup・採用。版つきの更新は検証つきの事前 backup。ずれた stamp は失敗。空でない未版の PostgreSQL は自動で stamp しない。PostgreSQL は advisory lock・オフライン描画。個別のマイグレーション（outbox・時間集計・Job の待ち列）の制約と既存行の保持。 対象: feature:self-update, file:backend/app/database/migrations.py

- `test_new_database_upgrades_to_head_without_legacy_backup`
- `test_legacy_database_is_backed_up_verified_and_adopted_once`
- `test_stamped_schema_drift_fails_instead_of_being_silently_hidden`
- `test_versioned_upgrade_creates_verified_pre_upgrade_backup`
- `test_business_event_outbox_migration_has_delivery_constraints`
- `test_hourly_metrics_migration_backfills_existing_minutes`
- `test_job_resource_wait_columns_are_nullable_and_preserve_existing_rows`
- `test_postgresql_offline_migrations_render_to_head_without_sqlite_statements`
- `test_postgresql_migration_uses_advisory_lock`
- `test_unversioned_nonempty_postgresql_schema_is_not_auto_stamped`

### backend/tests/test_mirror_llm_upstream.py

目的: ミラーの「上流の LLM」（config の llm_upstream。計画の P3）。 目的と根拠: 開発用の箱のミラーはモデルの登録が空で、AI アシスタント・Patent の AI・ナレッジの分析が LLM を使えなかった（2026-11-22）。ミラー（CONTROL_DECK_ISOLATED=1）は llm_upstream（箱の中の中継）を 「ローカルの対象」として扱い、中継の先の本番のローカルのモデルへ送る。守ること: - 本番（ISOLATED でない）では llm_upstream を読まない（本番の LLM の経路を変えない）。 - loopback 以外の URL は掴まない（設定ミスで箱の外へ出さない）。 - モデル一覧・chat（ストリーム含む）は上流へそのまま渡り、機密の印（x-control-deck-confidential）も落ちない。 - 内部の AI 機能（resolve_ai_target・RuntimeChatRequest）は上流を使い、local_only の検査を通る。 - mirror_config が中継の URL を書く。 上流は httpx.MockTransport の偽物。

- `test_upstream_is_read_only_when_isolated`
- `test_upstream_rejects_unset_and_non_loopback`
- `test_internal_target_goes_to_upstream_only_in_mirror`
- `test_ai_target_uses_upstream_and_passes_local_check`
- `test_ai_target_unavailable_when_upstream_is_empty_or_down`
- `test_runtime_chat_request_streams_via_upstream_with_confidential_mark` — 内部の AI 機能（RuntimeChatRequest, local_only）が上流へ送り、機密の印・呼び出し元が付く。
- `test_mirror_gateway_relays_models_and_chat_stream`
- `test_relay_forwards_confidential_header`

### backend/tests/test_missing_weights.py

目的: 重みのファイルが消えた登録は、選択肢・auto・先読み・載せ替えから外れる（models_mgmt/weights.py）。 目的: 利用者がディスクを整理して重みを消しても、登録だけが残ると読み込みに失敗して通知が出る。 (1) 重みの有無の判定を weights.py の 1 か所にし、local_llm.list_instances が全ランタイムの登録へ印を付ける、 (2) 重みの無い登録は選択肢（llm_instances・/v1/models）・auto の候補・先読み・載せ替えに入れない、 (3) 名指しで呼ぶと載せようとせず理由つきの 409（503 にしない）、 (4) 通知は同じモデルで 1 回だけ（要求のたびに出さない）、 (5) ディスクそのものが見えない（未マウント）ときも使わないが、登録は消さず理由を分ける、ことを守る。 根拠: 2026-12-20 本番。Radiance の qwen3.8-27b-radiance の重みを整理で消したあと、swap_scheduler は 「先読みしません: 重みのファイルが見つかりません」と分かっていたのに 3 分後に読み込みを試み、スマホへ 「モデルを起動できませんでした」が出た。 対象: feature:models, file:backend/app/models_mgmt/weights.py, file:backend/app/models_mgmt/local_llm.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/swap_scheduler.py

- `test_state_missing_present_unknown_and_unreachable`
- `test_missing_vs_unreachable_are_distinguished`
- `test_usable_keeps_loaded_models`
- `test_list_instances_annotates_every_runtime`
- `test_auto_skips_missing_weights_and_named_call_is_409_with_one_notice`
- `test_load_failed_notice_is_replaced_by_weights_notice`
- `test_prefetch_skips_missing_weights`
- `test_waiting_ticket_for_missing_weights_gets_409_and_no_swap` — 待っている間に重みが消えた（または消えていた）モデルは、載せ替えを始めず 409 で返す。
- `test_start_and_ensure_ready_refuse_missing_weights`

### backend/tests/test_mlx_runtime.py

目的: MLX（Apple シリコンの Mac の LLM サーバー）と、OS ごとに中身の変わるモデルの目録。 目的: MLX のモデルが、ほかのランタイムと同じ形で登録・起動・振り分けされ、鍵つきで 127.0.0.1 だけに待つこと。載らないモデルを 取得・登録・起動しないこと。Linux の目録が、MLX を足す前と同じ中身と並びのままであること。 評価: 偽のサーバー（本物と同じ起動の引数・/health・/v1/chat/completions の形）を実際に起動して、引数・鍵・名前・応答を見る。目録は、OS の 答えを差し替えて並びと欄を見る。 対象: models_mgmt/mlx.py・mlx_serve.py・runtime_catalog.py・llm_adapters.py・gateway.py・hf.py・venv_locks の "mlx"。 根拠: 利用者「Linux の方は使える状態として、MAC では変えること」。引数と応答の形は mlx-vlm v0.8.6 の server を読んだ結果 （docs/research-mac-llm-runtimes.md。2026-12-23）。本物の速さと質は実機で別に測る。

- `test_registration_checks_name_port_and_memory` — 別名・ポート・文脈・同時の数の外れ、MLX 形式でないフォルダ、この Mac に載らない重みを断り、断った物を登録に残さない。
- `test_memory_need_counts_context_and_parallel_answers` — 会話の記憶は、全体を見る層が文脈の長さ、窓の層が窓の長さだけ持つ。小さいときは共通の余白（3 GiB）が下限。
- `test_an_idle_model_can_come_back_while_other_apps_hold_memory` — 目的: 使っていない間に手放したモデルが、空きが少し減っていても読み直せる。重みも載らない時は断る。
- `test_model_that_never_fits_does_not_unload_others` — 登録した後で文脈やモデルが変わり載らなくなっても、ほかのモデルを降ろしに行かず、理由を残す。
- `test_server_starts_with_key_and_answers_by_alias` — 起動した偽のサーバーが別名で準備完了になり、鍵の無い要求は断られ、鍵が引数にも指示書にも出ないこと。
- `test_the_shared_opening_is_kept_in_memory_and_never_on_disk` — 目的: 会話の続きで同じ前置きを読み直さないことと、会話の中身を MLX がディスクへ書かないこと。
- `test_only_installed_code_runs_in_the_server` — 目的: 取得したモデルに Python が付いていても、AONEXIS の権限で動かないこと。
- `test_key_goes_only_to_our_server` — MLX の鍵を、登録した 127.0.0.1 の口にだけ付ける。よその機械・別の口には付けず、呼び手の鍵を MLX へ渡さない。
- `test_only_text_and_own_images_pass` — 通すのは文章と、要求の中に入った画像だけ。ほかの種類・場所の指定・壊れた base64 は断る。
- `test_extra_fields_of_a_part_are_dropped` — 通す部品も、決めた欄だけに作り直す（知らない欄にほかの場所が書いてあっても届かない）。元の要求は書き換えない。
- `test_addon_requests_use_the_same_filter` — Add-on の AI は、どのランタイムへ行く要求でも、同じ関数で揃える。
- `test_gateway_cleans_what_goes_to_mlx` — ゲートウェイは、許す形だけの会話を送り、サーバーの手元を指す欄を落とし、思考の切と出力の上限をモデルに合わせる。
- `test_direct_calls_are_cleaned_too` — ゲートウェイを通らない出口（会話・Add-on・Workflow）も、流す・流さないの両方で同じ所を通る。
- `test_thinking_fits_what_each_catalog_model_accepts` — 目録の 13 行の会話の型で、入切・強さのどの組み合わせでも、型が受ける値だけを渡す。指定が無ければ型の既定に任せる。
- `test_effort_is_rounded_up_to_an_accepted_one` — 受けない強さは、頼まれた以上でいちばん近い物へ寄せる。無ければいちばん強い物。
- `test_start_goes_through_the_shared_switch_and_never_doubles_up` — 起動は共通の載せ替え（release_for）を通る。ほかのモデル（Splash など）がメモリーを空けなければ、起動せずに理由を残す。
- `test_room_on_a_mac_is_the_smaller_of_free_memory_and_the_gpu_limit` — GPU と本体が同じメモリーの機械では、空きは「空いている分」と「GPU の上限」の小さい方。上限が読めなければ判定しない。
- `test_internal_work_goes_to_the_loaded_mlx_model_while_splash_is_stopped` — Splash を選んでいても、止まっていて MLX が動いている間の内部の仕事は、載せ替えずに MLX が答える。どちらかが違えば Splash のまま。
- `test_splash_comes_back_when_the_mlx_model_cannot_be_loaded` — 目的: MLX がモデルの読み込みに失敗したら、残ったサーバーを順番の中で止め、止めた Splash を戻す。載ったときは戻さない。
- `test_a_second_request_joins_the_mlx_model_being_loaded` — 目的: 読み込みの途中に同じモデルへ来た 2 つ目は、載ったら使う。1 つ目が答えている途中でも、待たせず断らず、起動もし直さない。
- `test_a_load_that_outlives_its_request_is_settled` — 目的: 起動の途中に要求が去っても、結果が決まるまで順番を渡さない。載らなければ止めて Splash を戻し、載ればそのまま残す。
- `test_a_load_that_never_settles_is_stopped_at_the_limit` — 目的: 起動の上限まで「載った」とも「失敗」とも言わない MLX を止め、Splash を戻す。要求が途中で去っていても同じ。
- `test_a_short_request_does_not_stop_a_load_in_progress` — 目的: 待つ上限の短い要求（Add-on は 180 秒）が、まだ読み込んでいる MLX を止めない。載ったら使う。
- `test_status_windows_do_not_wait_for_a_loading_model` — 目的: Splash の代わりの MLX を読み込んでいる間も、状態を見せるだけの窓口（ai/capabilities・gateway/capabilities・ai/release）と、保持の延長はすぐ返る。
- `test_output_limit_leaves_room_for_the_prompt` — 見積りは多め（日本語 1 文字を 1 以上）。文脈を超えそうな長さでは判断せず、サーバーに任せる。
- `test_download_registers_the_folder` — 目録からの取得が終わったら、フォルダを MLX のモデルとして登録する。
- `test_linux_catalog_is_the_same_as_before` — Linux は、並び・名前・欄・設定の形が MLX を足す前と同じ。Mac だけの欄（summary・unavailable）も付かない。
- `test_mac_catalog_shows_what_works_and_why_not` — Mac は動く物を並べ、Maya は理由だけ、AMD 用は出さない。使えない物の取得は断る。
- `test_mlx_rows_are_pinned_and_judged_by_unified_memory` — MLX の行は版（commit）・大きさ・確認日が揃い、32GB の Mac で載る物だけが「載る」。載らない物は取得を断る。
- `test_mlx_acquire_pins_the_revision` — 取得は目録に書いた版（commit）で行う（確かめた後に中身が変わっても、別の物を取らない）。登録の欄はそのまま Job へ渡る。
- `test_install_uses_hashes_for_every_macos_wheel` — 導入は版と SHA-256 を固定した一覧だけを使い、macOS の版ごとに分かれる mlx 本体は 3 つの wheel のどれでも通る。
- `test_old_macos_is_refused_before_download` — mlx の配布が無い macOS（14 以前）では、取得を始める前に理由を出す。
- `test_update_installs_only_the_lock_and_then_removes_the_old_version` — 導入・更新は、ハッシュつきの一覧だけを wheel だけで入れる。前の版は、新しい版が揃ってから消し、失敗したら残す。

### backend/tests/test_model_catalog_models.py

目的: 目的: Models の目録（系列 → 検閲あり／無検閲 → 量子化。容量・必要メモリ・載るか）を、ランタイム本体の目録の 実データで確かめる。 根拠: 2026-11-28 利用者「目録はまず大きな種類（Qwen・Hy4・Inkling など）を選ばせ、検閲・無検閲、量子化を選べる ように。載るかどうかと容量を調査して、Strata・Maya・Radiance それぞれの目録を作って。Maya は DeepSeek・GLM・ （Tencent の）Hy4 など。llama.cpp は目録をやめて従来のファイル選択に戻す」。調査は docs/research-model-catalog-20261128.md。 試験データ: tests/fixtures/strata-catalog-0.2.27.json（本番の Strata 0.2.27（control 0.1.74.4） の `Catalog().rows()`）・ tests/fixtures/maya-catalog-1.1.84.json（本番の Maya 1.1.84 の probe）。

- `test_llama_catalog_has_only_qwen4_rows` — llama.cpp の目録は Qwen4-35B-A3B の行だけ（2026-12-12 に足した。他は手元のファイルを選んで登録する）。
- `test_strata_families_come_from_strata_itself` — Strata の系列は本体の目録から: Hy4-Flash・Inkling・Ornith・Gyro を含む。NVIDIA だけの NVFP4 と提供終了は出さない。
- `test_strata_uncensored_variants_are_whitelisted_makers_in_the_same_family` — 目的: Strata の無検閲版が白名単の作り手（huihui-ai）の GSQ-RCO だけで、同じ系列のカードの中に出ること。
- `test_strata_lists_qwen4_and_ling_from_the_live_catalog` — 目的: Strata 0.2.26 の Qwen4-35B-A3B（.strata 3 段と Unsloth の GGUF 3 種）と 0.2.25 の Ling-3.2-Air が登録画面に出ること。
- `test_every_uncensored_row_is_from_a_whitelisted_maker` — 目的: どのランタイムの目録でも、無検閲の行の repo の作り手が白名単にあること（外は出さない）。
- `test_maya_families_come_from_maya_itself` — 古い probe の 1017 は追加に出さず、1214 が供給されたときだけその量子化を表示する。
- `test_radiance_lists_text_models_with_sizes` — Radiance は作者の文章の LLM（画像・動画・音楽は載せない）。大きさは HF の一覧の値・載るかは VRAM と比べる。
- `test_user_text_has_no_developer_notes` — 利用者向けの文（系列名・説明・量子化の名前）に、引数・環境変数・内部の経路を出さない。
- `test_catalog_payload_keeps_entries_and_adds_models` — 取得・登録の API は今までの行の id を使うので entries は残し、models の variant の id は entries と同じ。
- `test_strata_falls_back_to_the_hand_table_when_strata_cannot_be_read` — Strata 本体の目録を読めないとき（未導入・時間切れ）は手の表（strata_catalog）で出す。
- `test_fit_by_size` — GPU に置くランタイムの目安: VRAM に収まれば載る、RAM と合わせて収まれば遅い、それ以外は載らない。
- `test_details_reads_sizes_once_and_marks_missing` — Radiance の行は開いたときに HF の一覧で取得済みかを見る（24 時間覚える）。HF に無いファイルは選べない印。
- `test_details_reports_downloaded` — 取得先に HF と同じ大きさのファイルがそろっていれば取得済みと登録の入口を返す。足りなければ返さない。
- `test_details_do_not_touch_network_for_rows_runtimes_fetch_themselves` — Strata が初回の起動で取る行・Maya の行は、本体の値を使い HF を読まない。
- `test_acquire_uses_listed_files_for_the_inkling_abliterated` — 目録にファイル名を書いた行（huihui-ai の Inkling の GSQ-RCO）は、その 1 ファイルだけを取る（mmproj・他の量子化を漏らさない）。

### backend/tests/test_model_choice.py

目的: AI アシスタントと OpenCode のモデルの選び方をそろえる（2026-11-27）。 目的: (1) 会話で選んだモデルが、OpenCode のモードに切り替えても変わらない（Qwen で始めた会話は OpenCode でも Qwen）。 (2) OpenCode で使えないモデルを選んでいるときは、Models の既定の OpenCode のモデルへ置き換えて 1 行出す。 (3) モデルの一覧は種類ごとのまとまりで、使えない経路（外部送信が許可されていない・Zen のキー無し・秘密の会話）は並べない。 (4) Models で選ぶ OpenCode の既定のモデルが保存・読み出しでき、作業場の順番の先頭になる。 根拠: 2026-11-27 利用者「AI アシスタントで Qwen で会話を始めたが、OpenCode に切り替えた後は GLM が選択されていた」。 原因は、OpenCode の回が会話のモデル（params の model）を見ず、作業場の順番の最初（opencode-go/glm-5.3）で 動いていたこと。OpenCode・会話サーバーは偽物（test_opencode_workspace_persist.py の _fake を使う）。

- `test_conversation_model_follows_into_opencode` — Qwen で選んだ会話を OpenCode へ切り替えても、OpenCode のセッションのモデルは Qwen（GLM に戻らない）。
- `test_unselected_model_keeps_the_existing_order` — 会話でモデルを選んでおらず既定も無ければ、従来どおり作業場の順番（切り替えない）。
- `test_unselected_model_uses_the_models_default`
- `test_unusable_model_is_replaced_by_the_default_with_one_line` — OpenCode への外部送信が許可されていない外部モデルは、既定へ置き換えて 1 行出す。
- `test_model_choice_is_recorded_on_the_user_message` — 会話ごとに保存（再読み込み・別の端末でも同じ）: 選んだモデルが発言の meta に残る。
- `test_agent_switch_keeps_the_chosen_model_for_roles_that_follow_the_session` — プランに切り替えても、セッションのモデルに従う役割は会話で選んだモデルのまま（別に指定した役割は変えない）。
- `test_resolve_rules`
- `test_groups_are_split_by_kind_and_hide_unusable_routes`
- `test_secret_conversation_lists_only_local_models`
- `test_zen_group_needs_a_key`
- `test_model_choices_endpoint`
- `test_secret_flag_follows_the_conversation`
- `test_default_model_roundtrip_and_validation`
- `test_local_default_keeps_the_host_model_in_step`
- `test_default_model_leads_the_workspace_order`

### backend/tests/test_model_display_names.py

目的: モデルの表示名。 目的: - 利用者が付けた名前を、モデルの一覧（Models）とモデルを選ぶ欄（AI アシスタント）に出すこと。空にすると既定へ戻ること。 - ゲートウェイでの名前（alias）は変えないこと（既定のモデル・会話・Workflow の設定が alias を覚えているため）。 - Strata の手元の GGUF の登録は、系列名ではなくファイルの名前と量子化を既定にすること（同じ系列のモデルが同じ名前にならない）。 根拠: 2026-11-21 利用者「モデルが同じ名前になるので分かりにくい。任意の名前に変えれるようにしたい」。

- `test_names_are_saved_per_runtime_and_alias_and_blank_restores_default`
- `test_strata_lists_file_names_and_custom_names`

### backend/tests/test_model_download_progress.py

目的: 目的: モデルの取得が、再起動の後も続き（Maya）、進み具合（今の量・全体・何個目のファイルか）を画面に渡せること。 Strata の量子化の選択肢が系列ごとであること。 根拠: 2026-11-28 利用者「インクリングの SQ20 って Q2 なの？」「ダウンロードが進んでいるのか分からない。今の量・最大・ 速度・何分の何かを分かるように」「自動再開機能は有効なのに効いていない」（本体の自動更新の再起動で Maya の取得の hf download が止められ、続きが取られなかった）。

- `test_maya_download_is_resumable_after_a_restart` — Maya の「ダウンロードして登録」は再開の種類に登録されている（再起動の後、同じ引数で作り直す）。
- `test_planned_update_restart_reads_the_update_backup_stamp` — 本体の更新は適用の前に data/updates/backup-<時刻> を作る。直前 15 分なら計画どおりの再起動と見る。
- `test_strata_quantization_choices_follow_the_family` — 量子化の選択肢は系列ごと（Inkling の SQ-20 を選ぶと、画面が qwen の一覧の先頭「q2_0」を出していた）。

### backend/tests/test_model_download_root.py

目的: 目的: 目録の「取得して登録」（Maya）が、まだ無い取得先のフォルダを安全に作れること。モデルの置き場（ライブラリ）は /data1tb・/data2tb の中だけにすること。 根拠: 2026-11-28 利用者（スマホの写真）「ダウンロードしようとしたら存在しないと出る」（存在しません: /data1tb/LLM/GLM-5.3-Flash-Maya-GGUF）。Maya の取得は既にあるフォルダが前提だった。同日「LLM のダウンロードフォルダの ルートは data1tb と data2tb のフォルダにしてください」。

- `test_makes_the_folder_under_an_existing_parent_inside_the_roots`
- `test_refuses_outside_the_roots_and_bad_names`
- `test_refuses_a_symlink_parent_leading_outside`
- `test_library_paths_must_be_inside_the_two_roots`
- `test_download_job_makes_a_missing_folder_without_the_flag` — 更新前に開いた古い画面は create_folder を送らない。それでも取得先が無ければ作る（「存在しません」で止めない）。

### backend/tests/test_model_fit_admission.py

目的: 「載るか」の判断と GPU の受け入れの見積りを、ランタイムの判定 → 実測 → 目安の順に 1 か所（model_fit）で持つことを守る。 目的: 2026-12-19、空の GPU で Qwen4（Strata）が「GPU resource admission failed」で断られ続けた。見積り 31.8GiB が総量 31.9GiB と ほぼ同じで、CPU だけの埋め込みモデル bge-m3（1.08GiB）の重みの大きさが「GPU の予約」に数えられて 30.8GiB しか空かなかった。 (1) CPU だけの llama.cpp モデルは GPU を使わない（見積り 0・予約 0）。 (2) 大きなランタイムにも下限（minimum_bytes）が付き、見積りが総量と同じでも予約に阻まれず載る。 (3) 見積りの順: ランタイムの判定 > 実測 > 目安。利用者の上書きは実測より強い。 (4) 画面: Strata の verdict=disk はメモリの判定ではない（mem_verdict を使う）。判断の根拠と RAM・VRAM の別を出す。 (5) 診断が「下限が総量を超える」「GPU を使わないモデルが GPU を塞ぐ」を見つける。 根拠: 本番のログ（見積り 31.8GiB・総量 31.9GiB）と、実測した bge-m3-FP16.gguf の大きさ（1,157,671,200 バイト）。

- `test_cpu_only_llama_model_holds_no_gpu` — CPU だけ（n_gpu_layers=0）の llama.cpp モデルは GPU の見積り 0。登録の上書きがあれば従う。
- `test_cpu_only_model_reservation_is_zero`
- `test_strata_request_has_a_floor_that_fits_beside_a_cpu_model` — 空の GPU でも、見積り（総量そのもの）の隣で下限は総量 − 1.1GiB に収まる。以前は下限 = 見積り = 総量だった。
- `test_old_shape_was_blocked_by_cpu_model_reservation` — 回帰: 空の GPU・CPU だけの bge が居ても Qwen4（Strata）は broker に受け入れられる。
- `test_runtime_judgment_beats_measured_beats_estimate`
- `test_measured_is_recorded_only_with_spacing_and_persisted`
- `test_strata_disk_verdict_is_not_a_memory_verdict` — verdict=disk（ディスクの空きが足りない）を「ぎりぎり」にせず、メモリの判定（mem_verdict）を使う。基準と RAM・VRAM の別も出す。
- `test_fallback_table_is_used_only_when_runtime_rows_are_unreadable`
- `test_judgment_split_ram_and_vram`
- `test_meminfo_reads_this_machine`
- `test_admission_report_finds_impossible_floor`

### backend/tests/test_model_intake.py

目的: モデルの取り込み（intake）の安全の試験: 変わっていないファイルだけを再利用し、止めたファイルは動かさず、リンクをたどらず、走査中の差し替えを断る。

- `test_reuse_only_unchanged_files`
- `test_blocked_file_is_not_moved_and_registration_is_not_written`
- `test_does_not_follow_links`
- `test_denies_change_while_scanning`
- `test_scan_reads_only_original_inode_after_path_swap`
- `test_path_swap_during_the_scan_is_refused`
- `test_uninspectable_model_file_is_not_accepted`

### backend/tests/test_model_libraries.py

目的: モデルライブラリ（複数ドライブのモデル保存先）。

- `test_detect_volumes_skips_boot_pseudo_and_uuidless` — ブート領域・擬似FS・UUIDなしはモデル置き場の候補にしない。
- `test_library_resolves_through_volume_uuid_not_mount_name` — マウント名が変わっても UUID で追従する。
- `test_unmounted_volume_does_not_fall_back_to_system_drive` — 未接続ドライブは「未接続」として扱い、/ 側へ暗黙に落ちない。
- `test_default_falls_back_to_mounted_library` — 既定ライブラリが未接続なら、接続済みのものへ退避する。
- `test_no_available_library_raises`
- `test_scan_marks_registered_and_orphan_files` — instance から参照されていない GGUF を孤児として識別する。
- `test_validate_rejects_path_outside_allowed_roots`
- `test_validate_rejects_escaping_subpath`
- `test_validate_rejects_duplicate_ids`
- `test_validate_forces_a_default`
- `test_unconfigured_policy_synthesizes_builtin_library` — 未設定環境では従来の data_dir/models/gguf が既定になる（後方互換）。
- `test_library_api_routes`

### backend/tests/test_model_node_only.py

目的: モデルごとの設定「この PC では動かさない（別の機械のノードだけで使う）」。 目的: (1) 入のモデルは、ゲートウェイの振り分けがこの PC のインスタンスを候補に入れず、自動でも載せない（local_llm.ensure_ready が起こさない）こと (2) ノードがゲーム中・外れている・持っていないとき、この PC へ落ちずに 503 + Retry-After（あとで再試行）を返すこと (3) ノードの枠（並列数）が埋まっているときは、断らず枠が空くまで待つこと（上限を超えたら 503 + Retry-After） (4) 切（既定）のモデルは今までどおり（ノードが外れたらこの PC へ落ちる）こと。守る資料（is_hand）の決まりは変えないこと (5) Add-on 用 AI（TaleForge など）も、この PC の受け入れ・起動を通さずノードへ回り、来歴にどのノードが答えたかが入ること 根拠: 2026-12-20 利用者「ゲーム PC 側へ委譲したい。メイン PC（推論 PC）は別で使いたい」。従来はノードが外れると推論 PC で Strata を自動で載せ、 GPU を使っていた。Add-on 用 AI は実インスタンスを直に叩くため、ノードがあっても通らなかった。 対象: feature:ai-gateway, api:PUT /api/v1/models/node-only/{alias}, file:backend/app/models_mgmt/node_only.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/addon_runtime/ai.py 評価: 模擬の OpenAI 互換ノード（test_inference_nodes と同じ Mock）を実際の httpx で中継する。

- `test_off_keeps_local_as_fallback_and_on_removes_it`
- `test_on_never_falls_back_to_local_when_node_is_gaming_or_down`
- `test_on_without_any_node_is_503_not_local`
- `test_dispatch_goes_to_node_and_busy_answer_is_retry_later_not_local`
- `test_full_slots_wait_for_a_free_slot_then_go`
- `test_full_slots_over_the_wait_limit_is_503_retry_after`
- `test_off_does_not_wait_on_full_slots`
- `test_ensure_ready_does_not_start_a_node_only_model`
- `test_internal_generation_goes_through_gateway_for_node_only`
- `test_api_toggle_validates_audits_and_lists`
- `test_addon_ai_goes_to_hand_node_with_provenance_and_waits_503_when_gaming`
- `test_work_inside_the_server_may_pass_a_request_without_state` — 目的: サーバーの中の仕事（Job）が渡す代わりの request でも、手元のノードへ流せること。根拠: 2026-12-23、特許の調査とナレッジの要点が Mac で
- `test_addon_can_name_a_model_only_a_hand_node_has` — 目的: この PC に登録が無く、手元のノードだけが持つモデル（ゲーム PC の Radiance 版）を Add-on が alias で選べ、
- `test_addon_cannot_name_a_model_of_a_non_hand_node`

### backend/tests/test_model_paths_bounds.py

目的: 登録前の読み取り（model_paths）が読む量・件数・型・子の symlink を厳密に守ることの試験。 目的: 新規選択の検証と登録前の読み取り（app/models_mgmt/model_paths.py）が、細工した・ 壊れたファイル・フォルダで長く回ったり、選んだフォルダの外を実体として読んだりしないこと。 量・件数・型の上限と、子（フォルダの中のファイル）の symlink の拒否を確かめる。 inspect は同期 endpoint の threadpool で動くので、1 件が長く止まると他の要求まで遅れる。 根拠: Nexarch #20（2026-11-28）のレビュー残件（P1）。 - config.json が子 symlink でもそのまま開いていた（resolve したフォルダの外を読める）。 - フォルダの大きさの走査（glob・stat）に件数の上限が無く、symlink も追いかけていた。 - GGUF の文字列配列は件数（count）だけのループで、総読取の上限が各要素の間に効いて いなかった（大きなファイルで長時間止められた）。 - .rad と config.json は名前だけで形式を認定していた。 同じ観点の既存の試験は test-catalog で探して無いことを確認した（test_runtime_catalog.py は 正しい入力の読み取りと、選択のルートの外・上位の symlink の拒否だけを確かめている）。

- `test_gguf_string_array_with_a_lying_count_stops_quickly` — 目的: 文字列配列の件数（count）を大きく偽った GGUF ヘッダを短い時間で打ち切ること。
- `test_gguf_keeps_reading_keys_after_a_legitimate_array` — 目的: 上限内の本物の文字列配列（語彙など）の後も、続く鍵を読み続けること。
- `test_gguf_string_length_over_budget_is_cut_before_reading_or_seeking` — 目的: 文字列の長さが残り予算・実ファイルの範囲を超えたら、読む前・seek する前に
- `test_config_json_symlink_is_rejected_and_the_folder_is_not_safetensors` — 目的: 選んだフォルダの子（config.json）が symlink なら読まず、safetensors と
- `test_folder_with_junk_config_json_is_not_safetensors` — 目的: config.json の中身が読める JSON オブジェクトでないなら safetensors と
- `test_config_json_fifo_does_not_hang_inspect` — 目的: config.json が名前付きパイプ（FIFO）でも inspect が止まらないこと。
- `test_folder_size_is_bounded_and_ignores_symlinked_children` — 目的: フォルダの大きさの走査が子の symlink を数えず、件数の上限で止まること。

### backend/tests/test_model_share.py

目的: モデルのフォルダの読み取り専用の共有（app/model_share）の一覧・除外・パスの検査・Range・接続元・設定 API・監査の集約。 目的: 推論ノード（ゲーム用 PC など）が推論 PC のモデルを借りる口で、 (1) 新しく置いたフォルダが何もせずに一覧へ出る (2) `_`・`.` 始まり・log・venv・incomplete・根の外のリンク・利用者が非公開にしたフォルダは、一覧からも取得からも出ない (3) `..`・%2e・絶対・NUL・リンクで根の外へ出られない (4) Range（206・416・複数範囲は 200）・HEAD・ETag が合う (5) 許可した接続元以外はすぐ閉じる (6) 設定 API は管理者だけで、危ない根を断り、enabled で unit を動かし、フォルダごとの非公開が一覧と取得の両方に効く 根拠: 2026-12-19 利用者「モデルのフォルダを全部公開で、不要な記録ファイルなどは除く。今後も新しい LLM が追加されるので自動対応」 「公開を取りやめたり、公開したり設定できるように」。認証が無い口なので、除外と根の外へ出さないことが唯一の守り。 対象: file:backend/app/model_share/policy.py, file:backend/app/model_share/server.py, file:backend/app/model_share/api.py, api:PATCH /api/v1/model-share 評価: 実際の ThreadingHTTPServer を 127.0.0.1 の空きポートで起こし、http.client の生の要求で確かめる。

- `test_listing_new_folder_appears_automatically_and_exclusions`
- `test_excluded_and_missing_are_404`
- `test_path_attacks_are_refused`
- `test_absolute_target_and_non_path_refused`
- `test_get_head_etag_and_methods`
- `test_range`
- `test_sha256_sidecar_cache_and_404`
- `test_peer_restriction_closes_connection`
- `test_hidden_folder_hides_from_listing_and_download`
- `test_custom_exclude_glob`
- `test_audit_collapses_same_peer_and_path`
- `test_root_validation`
- `test_root_names_disambiguate`
- `test_api_requires_admin`
- `test_api_roots_validation_and_folders`
- `test_api_default_refusal_directions_hidden_and_can_be_shown`
- `test_api_enabled_runs_unit_and_audits`
- `test_dropped_and_silent_connections_do_not_leak_threads`
- `test_connection_cap_returns_503`
- `test_import_sha256_and_invalidation`
- `test_strata_root_is_the_single_exception_and_serves_done_markers`
- `test_hidden_model_is_not_served_under_another_spelling` — 目的: 非公開・除外にしたものを、同じファイルが開く別の書き方で渡さない。公開のものは、本当の名前でそのまま渡す。
- `test_links_are_judged_by_the_real_name_of_their_target` — 目的: 公開のフォルダの中のリンクが、別の書き方で非公開のフォルダを指しても渡さない。
- `test_listing_does_not_name_private_files_through_links` — 目的: 公開のフォルダの中のリンクから、非公開のフォルダや venv にある物の名前と大きさが一覧に出ない。
- `test_settings_written_in_another_spelling_still_hide_on_a_folding_os` — 目的: 設定の書き方がフォルダの本当の名前と違っても、区別しない OS では非公開が効く。区別する OS（Linux）の当たり方は変えない。
- `test_a_folder_that_cannot_be_listed_still_serves_by_exact_name_on_linux` — 目的: Linux で今まで配れていたもの（名前は並べられないが開けるフォルダ）が、配れなくならない。
- `test_roots_refuse_the_os_private_places_and_other_spellings` — 目的: OS が守る場所（Mac の ~/Library など）と、守る場所の別の書き方を、共有の根にできない。
- `test_a_mac_writes_the_unit_itself_when_sharing_is_turned_on` — 目的: systemd の無い Mac でも、画面から共有を入にできる。

### backend/tests/test_model_successors.py

目的: 目的: HF のモデルの「新しい世代」（別のリポジトリとして出る後継）を、探してよい作り手の中からだけ見つけ、 形式が同じものだけを評価に合格したときに音声へ自動で入れ、LLM は印だけ出し、旧版は消さないこと。 評価: HF の API は偽物（successors._fetch）で置き換え、本物の通信・モデルの取得・本番の操作はしない（conftest が本物への通信を止める）。 名前の版の取り出し（大きさ・量子化は版ではない）、作り手の完全一致（似た名前の別人・白名単の外の無検閲版を通さない）、 1 日 1 回の覚え、形式の判定（ファイル名の組）、Haas-ja v1.5 のように形式が違う世代は自動で入れないこと、 形式が同じ世代は評価に落ちたら入れず・合格したら入れてリポジトリをピンに記録し旧版を残すこと、旧版へ切り替え・消去ができること、 LLM のランタイムが読めない形式を「使えない」と示すことを確かめる。 対象: file:backend/app/models_mgmt/successors.py, file:backend/app/models_mgmt/successor_scan.py, file:backend/app/speech/model_versions.py, file:backend/app/speech/updates.py, file:backend/app/speech/pins.py 根拠: 2026-12-19 利用者「Haas-ja などの HuggingFace のモデルも新しいのがあるので更新してほしいし、自動更新できないか？」。 同日の実測で Haas-ja v1.5 は手元のデータで v1.0 より悪かった（かな CER 0.7%→1.2%）ので、版の数字が大きいだけでは入れない。

- `test_parse_name_extracts_version_but_not_sizes_or_quants`
- `test_parse_name_ignores_quant_and_build_numbers`
- `test_find_returns_only_allowed_exact_owners_and_newer_versions`
- `test_find_rejects_uncensored_from_non_whitelisted_owner_but_allows_whitelisted`
- `test_only_same_skeleton_is_a_new_generation` — 骨格（版と量子化の印を除く名前）が同じ物だけ。別の骨格・別の名前の付いた派生物は出さない。
- `test_results_are_remembered_for_a_day`
- `test_scan_marks_same_format_by_file_names`
- `test_haas_v15_with_different_format_is_shown_but_never_auto_applied`
- `test_same_format_successor_applies_after_passing_evaluation_and_keeps_old_version`
- `test_same_format_successor_that_fails_evaluation_is_not_installed`
- `test_cross_generation_evaluation_is_strict` — 世代をまたぐ入れ替えは現行より悪くならないこと。同じリポジトリの更新は 0.05 までの劣化を許す。
- `test_pin_with_repo_is_validated`
- `test_llm_runtime_that_cannot_read_the_format_says_so`
- `test_llm_scan_stores_marks_without_fetching_models`
- `test_haas15_is_not_ready_until_everything_is_in_place_and_pins_are_fixed`
- `test_haas15_install_fetches_pinned_code_and_model_only`
- `test_haas15_transcribe_passes_the_chosen_mode_to_a_separate_process`
- `test_haas15_engine_falls_back_to_v10_when_selected`
- `test_haas15_evaluation_is_recorded_and_strict`
- `test_dedicated_venv_without_hashes_installs_wheels_only` — 目的: ハッシュを持たない専用の venv（Haas-ja v1.5）は wheel だけを入れ、sdist のビルドの台本を動かさない。

### backend/tests/test_model_thinking.py

目的: 思考（reasoning）のモデル個別設定。

- `test_normalize_mode_accepts_current_and_legacy_vocabulary`
- `test_budget_only_applies_to_custom`
- `test_levels_map_to_budgets`
- `test_custom_budget_rounds_to_nearest_level_for_level_only_runtimes` — OpenAI互換はバジェット非対応なので、最も近いレベルへ落とす。
- `test_auto_sends_nothing_and_off_disables`
- `test_llama_unit_args_reflect_per_model_think` — llama.cpp では instance の CLI 引数になる。
- `test_embedding_role_does_not_get_reasoning_args`
- `test_resolve_reads_llama_instance_by_model_name` — 同一ポートに複数モデルが載るため、モデル名（alias）優先で引く。
- `test_resolve_unknown_endpoint_defaults_to_auto`
- `test_shared_policy_no_longer_carries_reasoning` — 共通設定から think を外した。旧キーが残ったJSONもそのまま読める。
- `test_openai_payload_carries_reasoning_effort`
- `test_llama_instance_api_accepts_think`
- `test_migration_moves_shared_reasoning_to_each_model` — 共通設定を消しただけだと体感が変わるので、旧値を個別未設定のモデルへ落とす。

### backend/tests/test_model_turn.py

目的: 同じメモリを分け合う機械（Mac）で、大きなモデルの起動が 1 つずつ行われること（models_mgmt/model_turn）。 目的: (1) 起動の途中・答えの途中の相手を見落として、2 つ載せたり途中で止めたりしないこと。待っても空かなければ理由を付けて断ること (2) Splash の状態が読めないときは、空いているとみなさないこと (3) 載せ替えの相手が起動しなかったら、止めた Splash を戻すこと (4) 載せ替えで止まった Splash が、用途の割り当て・「自動」の要求でも起動すること (5) 交互の要求で行き来を続けないこと (6) GPU 専用のメモリを持つ機械（Linux の PC）では、何も待たず・何も止めないこと 根拠: 2026-12-23 の評価。Splash のある Mac で、起動の途中の Strata と Splash が両方載る・答えの途中の Strata が止まる・ /status の読めない Splash を止める・載せ替えのあと Splash が戻らない、の 4 件が見つかった。 対象: file:backend/app/models_mgmt/model_turn.py, file:backend/app/models_mgmt/splash.py, file:backend/app/models_mgmt/large_model_lifecycle.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/models_mgmt/gateway.py 評価: 常駐の操作・Strata の状態は偽物に差し替え、起きた事（起動・停止の順番）を記録して比べる。モデルは載せない。

- `test_splash_waits_for_strata_to_finish_starting_and_then_replaces_it` — 目的: Strata の起動中に Splash 宛ての要求が来ても両方載せない。根拠: 起動中は loaded=False で、見落としていた。
- `test_strata_waits_for_splash_to_finish_starting` — 目的: 起動の途中の Splash を止めない。待っていた Splash の要求が通ってから載せ替える。
- `test_a_model_that_is_answering_is_not_stopped` — 目的: 答えの途中の Strata を、Splash 宛ての要求・画面のロードで止めない。終われば載せ替える。
- `test_a_request_does_not_wait_for_itself_or_for_others_waiting_their_turn` — 目的: 自分の要求と、起動の順番を待つ要求を「答えの途中」に数えない。根拠: 数えると、互いの終わりを待って止まる。
- `test_splash_is_left_alone_when_it_is_answering_or_unreadable` — 目的: 答えの途中・状態の読めない Splash を止めない。根拠: 読めないときに waiting=0 とみなして止めていた。
- `test_a_splash_left_booting_is_not_stopped` — 目的: 起動を待っていた要求が去っても、起動の途中の Splash を止めない。根拠: 途中で止めると、次の要求がまた最初から待つ。
- `test_a_request_relayed_to_splash_counts_as_answering` — 目的: 中継の途中の要求（まだ Splash の数に出ていない）も数える。
- `test_splash_comes_back_when_the_other_model_fails_to_start` — 目的: Strata の起動に失敗したら、止めた Splash を戻す。成功したら戻さない。
- `test_splash_comes_back_when_the_client_goes_away_before_the_start` — 目的: 載せ替えのあと、起動しないまま要求が終わっても戻す（gateway は give_back を呼ぶ）。
- `test_a_request_wakes_splash_with_or_without_a_usage_placement` — 目的: 用途の割り当てがこの Mac を指すときも、止まっている Splash を起動する。ほかの機械を指すなら起こさない。
- `test_auto_still_means_splash_while_it_is_stopped` — 目的: 既定が Splash なら、載せ替えで止まっている間の「自動」も Splash のモデルになり、要求で起動する。
- `test_loading_splash_from_the_screen_frees_the_others_first` — 目的: 画面からの Splash のロードでも、Strata と llama.cpp を先に降ろす。
- `test_only_repeated_alternation_is_slowed_down` — 目的: 手で 1 往復替える人は待たせない。短い間に 3 回目が来たら、載ったばかりのモデルをしばらく残す。画面の操作は待たない。
- `test_split_files_and_released_weights_are_counted` — 目的: llama.cpp と並べてよいかを、分割した GGUF の合計と、アイドルで重みを降ろした Splash が載せ直す量で決める。
- `test_a_llama_model_joins_the_same_queue` — 目的: llama.cpp のモデルの起動も同じ口を通り、空きに収まらないときだけ Splash を降ろす。起動しなければ戻す。
- `test_nothing_waits_or_stops_on_a_machine_with_its_own_gpu_memory` — 目的: Linux の PC の動きを変えない。順番を取らず、待たず、Splash の処理もしない。
- `test_a_second_request_for_the_same_model_joins_the_first` — 目的: 載せている途中に同じモデルへ来た 2 つ目（要求・画面のロード）は、載ったらそのまま使う。
- `test_a_screen_load_that_works_does_not_bring_splash_back` — 目的: 画面のロードが成功したら、止めた Splash を戻そうとしない（llama.cpp のモデルでは、戻すと両方載る）。
- `test_requests_are_refused_at_once_while_a_model_is_being_fetched` — 目的: 初めてのロード（10GB 以上の取得から始まる）の間の要求は、理由を付けてすぐ断る。2 回目からのロードは待つ。
- `test_splash_comes_back_when_the_client_goes_away_while_it_is_stopping` — 目的: Splash を止めている最中に要求が去っても、止め終わってから戻す。
- `test_the_gateway_brings_splash_back_when_the_model_was_never_started` — 目的: 載せ替えのあと、借り受けを断られた・借り受けた直後に要求が去ったときも Splash を戻す。
- `test_splash_does_not_come_back_onto_another_loaded_model` — 目的: 戻す番が来たとき、ほかの大きなモデルが載っていれば Splash を戻さない。
- `test_container_runtimes_take_the_same_turn` — 目的: container_runtime.ensure_ready を通るランタイム（MLX など）も順番に並び、断られた理由を残し、失敗したら Splash を戻す。
- `test_a_direct_llama_call_reports_why_it_was_refused` — 目的: 内部の直結（runtime_provider）でも、順番を断られた理由が呼び手に届く。

### backend/tests/test_model_wait_phase.py

目的: 会話の始まりの段（起動・順番待ち・プリフィル）を実態どおり出す（models_mgmt/model_wait.py）。 目的: 最初の 1 トークンが出るまでの間、モデルを起動している間や他のモデルの起動を待っている間に 「プリフィル中」と出さない。載っていてプロンプトを読んでいる間だけプリフィルと出す。 根拠: 2026-11-29 利用者「AI アシスタントでモデルをロードしていなくて会話を始めると『プリフィル中』と表示されるが、 実際はモデルのロード中だったり、状態がおかしい」。会話の最初に一律で phase=prefill を送っていた。

- `test_loaded_model_is_prefill_and_unloaded_is_loading`
- `test_waiting_for_another_start_names_the_model_being_waited_for`
- `test_external_model_is_not_called_prefill` — クラウドなどこちらで段が見えないモデルは、プリフィルと言わず応答待ち。
- `test_scheduler_reports_why_a_request_is_waiting`
- `test_a_chat_shows_loading_and_the_wait_for_memory` — 目的: モデルへ直に送る会話でも、ゲートウェイ越しでも、載っていない間はプリフィルと言わず、メモリーの空き待ちは空きと必要の量を出す。
- `test_an_address_that_is_not_ours_keeps_the_old_wording` — 目的: 登録に無い宛先（別の機械・自分で立てたサーバー）は、これまでどおりの段にする。

### backend/tests/test_models_local_register.py

目的: 目的: ローカル GGUF のスキャンと別名の提案（models_mgmt/libraries.py）が、許可ルートの中だけを、深さと件数を限って探すこと。 根拠: Ollama の撤去（2026-12-19）で、モデルのライブラリ（libraries.py）が使う共有の部品を ollama.py から libraries.py へ移した。 移したあとも、許可ルートの外・ファイル指定を断る安全の決まりが変わらないことを固定する。 対象: feature:models, file:backend/app/models_mgmt/libraries.py

- `test_scan_gguf_finds_files_with_depth_limit`
- `test_scan_gguf_rejects_outside_roots_and_files`
- `test_suggest_model_name`

### backend/tests/test_multi_noesis.py

目的: 目的: 複数の Noesis（正本・写し・別の組）へ同時につないで使い分ける（app/news/hub_link.py の一覧・hub_route.py の規則）の試験。 根拠: 2026-12-01 利用者「複数の Noesis サーバー接続できるようにする」。評価（2026-12-01-検索の経路の選び方と評価の環境）の結論: 読むのは手元の写しを既定・遅れたら正本・遅いときだけヘッジ。 守ること: 読む→写し／書く・同期→正本／写しが遅れている・落ちた→正本／正本が落ちて写しが昇格（世代が上がる）→新しい正本へ書く／ヘッジは読むだけ／別の組は読むだけで書かない／ 旧い 1 件の hub.json は一覧の 1 件に読み替え（ファイルは書き換えない・1 件のあいだは旧い形で保存）。外へは出ない（127.0.0.1 の偽物の Noesis だけ）。

- `test_legacy_flat_hub_json_reads_as_one_link_without_rewriting`
- `test_one_link_keeps_flat_file_and_two_links_use_list`
- `test_read_goes_to_local_replica_write_goes_to_primary`
- `test_lagging_or_down_replica_falls_back_to_primary`
- `test_promotion_moves_writes_to_new_primary`
- `test_hedge_only_when_slow_and_only_for_reads`
- `test_slow_streak_makes_primary_default`
- `test_other_cluster_is_read_only_source`
- `test_pair_adds_second_link_and_disconnect_one`
- `test_status_unreadable_keeps_legacy_behaviour`
- `test_diagnose_and_load_metrics`
- `test_replica_lag_uses_applied_seq_not_its_own_latest` — 2026-12-02 本番: 写しの latest（手元の記録の番号 1,484,013）と正本の latest（3,547,869）を引き算して、

### backend/tests/test_news.py

目的: 目的: ニュースの専門ページ（app/news）の試験。HTTP は全部モック（外へ通信しない）。 根拠: 2026-11-23 利用者「ニュース機能もつけて…私専門のニュースチャンネルを開設して。よく開くニュースとか傾向を把握してカスタマイズして」 「過去のニュースはアーカイブにして、いつでも閲覧できるようにすること」。 守ること: ソースの整形（外から来た文は平文・url は http/https だけ）・同じ url は更新だけ・1 つのソースの失敗が他を止めない・ event はその人宛てだけ（秘密の会話の題は伏せたまま）・好みの重み（秘密の会話は使わない）・50,000 件の切り捨てで star が残る・移行の up/down。

- `test_topics_use_dictionary_proper_nouns_and_skip_versions`
- `test_release_items_for_github_and_codeberg_skip_drafts_and_flatten_markdown`
- `test_rss_and_atom_pick_images_and_drop_unsafe_links`
- `test_hn_hf_discourse_reddit_shapes`
- `test_reddit_is_fetched_only_with_keys`
- `test_non_http_urls_and_image_urls_are_dropped`
- `test_config_defaults_and_validation`
- `test_sources_api_needs_settings_manage`
- `test_same_url_updates_without_moving_published_at`
- `test_one_failing_source_does_not_stop_others`
- `test_refresh_does_not_run_twice_at_once`
- `test_refresh_api_runs_and_reports`
- `test_events_are_recorded_for_recipients_only_even_when_disabled_or_quiet`
- `test_event_per_permission_and_secret_chat_title_stays_hidden`
- `test_interest_weights_from_actions_and_chats_exclude_secret_chats`
- `test_recommended_orders_by_recency_times_interest_and_hides_hidden`
- `test_profile_api_and_mute`
- `test_actions_toggle_and_exclusive_like_dislike`
- `test_filters_pagination_search_archive_trends_starred`
- `test_response_urls_are_http_or_internal_only`
- `test_prune_keeps_starred_and_removes_oldest`
- `test_news_tables_live_in_their_own_file_not_the_main_db`
- `test_fts_triggers_follow_insert_update_delete`
- `test_late_columns_are_added_to_an_existing_file` — あとから足した列は、古いファイルを開いたとき 1 回足される（知識基盤と同じ仕組み）。
- `test_codeberg_without_releases_reads_tags` — 目的: Release の機能を切った Codeberg のリポジトリでも、タグから更新の記事が取れること。

### backend/tests/test_news_catalog.py

目的: 目的: ニュースの取得先の目録（catalog.json）・ソースごとの取得の間隔・フィードを作る手伝い・取得先の管理（API・取得の履歴）の試験。外へ通信しない。 根拠: 2026-11-24 利用者「これらを元に、情報収集の蓄積、ナレッジ化を効率的に実施してほしい」「有料なのは使わない」 「登録時に HTTP 応答、XML 形式、最終更新日時を検証し、配信停止済みのフィードを除外する方式を推奨」「設定の中にボタンを置き、別の管理ページに飛ばして、疎通確認だったりとか、 これまでの取得実績、最終取得日時などを…新しいサイトの追加、削除などができるように」。 守ること: 目録は https・URL の重複なし・分野あり・確かめた日あり・有料でない・Reddit はキー印／間隔の来たソースだけを 1 回の上限つきで選ぶ／ 作った URL の組み立てと不正な入力の拒否／履歴は 1 ソース 200 回まで／一括の操作は設定を壊さない。

- `test_catalog_shape_unique_https_grouped_verified_free`
- `test_catalog_has_requested_groups_intervals_and_recommended`
- `test_due_keys_only_sources_whose_interval_has_come_and_cap`
- `test_intervals_and_disabled_in_config_and_build_sources`
- `test_feedgen_builds_urls_and_rejects_bad_input`
- `test_fetchlog_keeps_200_per_source_and_summarizes`
- `test_refresh_with_keys_records_history_and_skips_other_sources`
- `test_manage_api_list_detail_bulk_add_and_permissions`
- `test_manage_write_needs_settings_manage`

### backend/tests/test_news_channels.py

目的: 目的: ニュースチャンネル（app/news/channels.py・home.py・prefs.py）の試験。HTTP は全部モック（外へ通信しない）。 根拠: 2026-11-23 利用者「設定で検索テーマや表示のデザインなど、ニュースを便利に使うための設定を詳細にできるように」「OZY のようなページのデザインを参考に」。 守ること: チャンネルの語での所属判定と外す語・Google ニュースの RSS の整形と URL・検索のソースの組み立て・/home の形（1 回で全区画）・ 設定の検査（チャンネル・表示・好み）・好みの強さがおすすめの順位に効く・ミュートの語とソース・書き出し（JSON・CSV の式の無害化）。

- `test_matching_terms_exclude_kinds_and_search_origin`
- `test_default_channels_are_valid_and_cover_the_examples`
- `test_channels_validation_and_save_roundtrip`
- `test_gnews_url_and_items`
- `test_gnews_fetch_goes_through_safe_http_get`
- `test_search_sources_follow_channels_languages_and_switches`
- `test_hn_discourse_reddit_search_use_the_channel_terms`
- `test_search_results_are_saved_and_belong_to_the_channel`
- `test_home_shape_and_channel_assignment`
- `test_numbers_count_reads_and_top_channel`
- `test_home_and_channel_items_api`
- `test_channels_api_permissions`
- `test_prefs_defaults_validation_and_per_user_storage`
- `test_taste_strength_changes_ranking` — 強さ 0 は新しさだけ、強さ 1 は興味が効いて古くても好みの記事が上へ来る。
- `test_chat_toggle_and_half_life_reach_interests`
- `test_mute_terms_and_sources_hide_from_lists`
- `test_archive_keep_prunes_but_keeps_starred`
- `test_export_json_csv_and_formula_guard`
- `test_refresh_uses_channel_search_sources` — 取得の流れ: チャンネルの設定からも検索のソースを作って取り、記事は保存される。
- `test_forum_search_drops_posts_without_the_channel_terms` — 目的: フォーラムの検索で、見出しにも抜粋にもチャンネルの語が無い投稿はチャンネルに入れないこと（Google ニュースも今の語が無ければ入れない）。

### backend/tests/test_news_cpu_llm.py

目的: 目的: ニュースの下ごしらえを CPU と RAM だけの LLM（Gemma 4 E2B）で行う仕組みの試験。llama-server は全部ニセの実行ファイル・モックで、本物のモデル・GPU・外部通信は使わない。 根拠: 2026-11-24 利用者「CPU で動く Gemma とかで記事の翻訳できないか？画像生成と同じような管理で LLM を動かしたい。基本的に CPU と RAM で必ず動かすようにしたい」 「基本的に CPU で動かした Gemma の小を使う…それを既定に設定する。なお中と大は不要」。 守ること: - 起動の引数は --device none と -ngl 0、環境は GPU を見せない（HIP/ROCR/CUDA を空に）。ログに GPU を使った印が出たら失敗にする。 - 下ごしらえの回が終われば、正常・例外・時間切れのどれでも llama-server のプロセスが残らない。同時に 2 つは起動しない。 - CPU のときは 1 回 10 件・出力の上限 2500・system と日本語の見本つきの指示・出力の形を json_schema で強制する。 - 設定の既定は CPU の LLM。まとめ・一言要約には選べない。機能の状態（未導入 → 導入済み → 削除）。

- `test_command_and_env_hide_the_gpu` — 目的: 起動の引数に --device none と -ngl 0 があり、環境は GPU を見せない変数が空で、親の環境（秘密など）は引き継がれないこと。
- `test_gpu_marks_in_the_log_are_detected_but_cpu_lines_are_not` — 目的: 起動のログに GPU を使った印があれば検知し、「GPU が見つからない」「CPU のバッファ」は誤検知しないこと。
- `test_session_starts_with_cpu_only_args_and_stops_the_process` — 目的: 実際にプロセスを起動して、引数・環境が GPU を見せない形で、抜けたら（正常でも）プロセスが残らないこと。
- `test_session_stops_the_process_on_exception_and_on_timeout` — 目的: 本体の処理が例外で終わっても、起動が時間切れになっても、GPU の印が出ても、プロセスが残らないこと。
- `test_never_two_servers_at_once` — 目的: 下ごしらえが重なっても llama-server は同時に 2 つ起動しない（後の回は待つ）こと。
- `test_not_ready_gives_guidance_and_does_not_start` — 目的: モデルまたは llama.cpp が無いときは、起動せず機能と拡張への案内を返すこと（記事は済みにしない）。
- `test_cpu_prep_splits_into_10_and_sends_system_sample_and_schema` — 目的: 既定（CPU）では 1 回 10 件ずつ（23 件 → 10・10・3）、出力の上限 2500、system（英日翻訳者）と日本語の見本つきの指示、json_schema で形を強制し、
- `test_cpu_prep_reports_a_start_failure_without_marking_items` — 目的: llama-server を起動できなかった・未導入のときは、理由を返し、記事の試行回数を進めないこと。
- `test_settings_default_is_cpu_and_cpu_is_prep_only` — 目的: 下ごしらえの既定は CPU の Gemma。知らない cpu: は断り、まとめ・一言要約には CPU を選べず、今までのモデルは選べること。
- `test_feature_status_install_and_uninstall` — 目的: 機能「ニュースの下ごしらえ（CPU の LLM）」: 未導入 → ファイルがあれば導入済み（置いてあるものは導入済みとみなす）→ アンインストールでファイルだけ消える。

### backend/tests/test_news_hub_discovery.py

目的: 目的: ControlDeck の設定「ハブを探す」（app/news/hub_discovery.py）と、ハブの URL のポート補いの試験。 根拠: 2026-11-25 利用者「公開されている場合自動でアドレスを検知できないか？」（URL にポートを付けず「ハブにつながりません（ConnectError）」になった）・ Noesis の docs/DESIGN.md 3.5。守ること: - URL にポートが無ければ 8790 を補う（http・https とも）。明示があればそのまま。つながらないときの知らせに試したアドレスを出す。 - 発見の答えは、送り元の IP と同じホストの URL だけ採る（なりすまし・SSRF の誘導を防ぐ）。形（魔法の文字列・版・型・長さ・指紋の形・大きさ）が違う答えは捨てる。 - 発見は情報を受け取るだけ（つなぐ状態・トークンに触れない）。管理権限が要る。 - 本物のハブ（Noesis に discovery.py がある版の venv。無ければ skip）を一時に起こし、UDP で見つける往復を通す。外へは通信しない（127.0.0.x だけ）。

- `test_default_port_is_added_only_when_missing`
- `test_bad_urls_are_still_refused`
- `test_connect_error_message_names_the_address_tried`
- `test_parse_reply_accepts_matching_source_only`
- `test_parse_reply_drops_malformed`
- `test_parse_reply_rejects_bad_source`
- `test_discover_sends_one_query_and_collects_checked_replies`
- `test_discover_does_not_touch_link_state`
- `test_discover_needs_permission`
- `test_find_a_real_hub_over_udp` — 本物のハブ（発見の応答つきの版）を 127.0.0.2 で起こし、UDP の問いで見つけて、health が答えることまで確かめる。
- `test_probe_local_tries_only_8790` — 2026-12-01 利用者の決定で Noesis の待ち受けは 8790 に固定。この PC の確かめは 8790 だけを試し、古い 8787・8790 は探さない。

### backend/tests/test_news_hub_link.py

目的: 目的: ControlDeck の「Noesis とつなぐ」（app/news/hub_link.py・hub_sync.py・hub_jobs.py と News 設定の hub 節）の試験。 **ハブの本物のコード（Noesis の uvicorn を一時の置き場で起こす）と往復**させ、つなぐ → 指紋 → 鍵を渡す → 差分 → 仕事を借りて返す → 画像を送る を通す。 ハブのリポジトリ（既定 /data1tb/ControlDeck/Noesis。環境変数 NOESIS_REPO で変える）の venv が無い環境では、往復の試験だけ skip する（それ以外はハブ無しで動く）。 外へは通信せず（127.0.0.1 だけ）、LLM と画像生成のモデルは模擬（ローカル LLM を呼ばない）。 根拠: 2026-11-25 利用者「ControlDeck に Noesisとつなぐ機能（v0.3 の ControlDeck 側）」（docs/PLAN-integrated-knowledge.md 1.5 章・案 C、Noesis の docs/DESIGN.md 3 章）。 守ること: - 封じ方（ECIES: X25519＋HKDF-SHA256＋AES-GCM・追加データに名前）がハブの link.py と同じで、**ハブが開けた鍵が送った鍵と一致する**（ハブの本物のコードで確かめる）。 - 指紋はハブの公開鍵から自分で計算し、ハブの画面の指紋と同じ。利用者が「同じ」と確かめるまで、同期・仕事・鍵の受け渡しをしない。 - トークン・秘密鍵・OpenRouter の鍵は、保存ファイル（暗号化）・画面の応答・ログに平文で出ない。 - 差分は冪等（二重に入れない）・cursor は 1 ページごとに保存・reset や範囲の変更で取り直す・delete と archive で消す（star は残す）。 - 出どころ: 既定は local（今の動きを変えない）・auto はハブが 2 回答えなければ local へ、答えたらハブへ・hub のあいだは自分で集めない。 - 借りた仕事は種類ごとに既存の処理で返し、画像は送ってから結果を返す。ハブが取り消されたら認証エラーを画面に出す。

- `test_defaults_keep_todays_behavior_and_settings_are_validated`
- `test_fingerprint_matches_hub_formula_and_url_is_checked`
- `test_effective_source_auto_goes_local_after_two_failures_and_back`
- `test_apply_changes_is_idempotent_merges_same_url_and_removes_except_starred`
- `test_sync_saves_cursor_per_page_resets_and_refetches_on_scope_change`
- `test_failed_job_page_does_not_move_cursor`
- `test_hub_image_is_checked_against_its_sha256_name`
- `test_hub_items_follow_feature_switches_and_manual_refresh`
- `test_hub_endpoints_need_settings_manage`
- `test_round_trip_with_real_hub_pair_secret_sync_jobs_image`
- `test_mismatched_fingerprint_discards_the_pairing`
- `test_send_openrouter_key_goes_to_every_verified_link` — つなぎ先が 2 台（推論 PC と QNAP）のとき、鍵は確かめた全部へ渡る。1 台目にだけ渡って QNAP に届かなかった（2026-12-01）の再発防止。
- `test_ui_url_is_announced_to_the_hub_only_when_it_changes` — 目的: つないだ Noesis へ、この ControlDeck の画面の URL（探す →「たずねる」の行き先）を知らせる。公開の URL を優先し、LAN の待ち受けならハブから見える自分の住所、

### backend/tests/test_news_imagegen.py

目的: 目的: ニュースの「画像の無い記事に AI でイメージ画像を作る」（CPU の専用実行）の組み立て・上限・置き場・配る API・削除・未導入の振る舞いの試験。 子プロセス（モデル）は全部モック。外へは通信せず、GPU も使わない。 根拠: 2026-11-23 利用者「ニュースから画像が取れない場合は本文の意図を汲み取って、AI で生成画像をする…CPU と RAM の利用のみ…画像を生成したらすぐに アンロード…連続で生成…メディアフォージとかを使わずに、ニュースフィード独自の生成 AI を保有してほしい」。 精度の段（2026-11-23 利用者「このモデルを残しておいて、小中大みたいな感じで、選べるようにしてほしい、設定で」）: 設定の既定は小・未導入の段は何も作らない・ 段ごとに台本の引数（段・スレッド・seed=記事の id・時間の上限）と件数の上限（大は少なめ）が変わる・段ごとに導入・削除できる（小は消せない）。 守ること: - プロンプトは LLM を使わない規則（英語の見出しはそのまま・日本語は対応表か種類の決まり文句）で、文字・ロゴ・顔を避ける言い回しを含む。 - 設定が切・機能が未導入なら何もしない。件数・スレッド数の上限を子へ渡す。失敗した記事は再起動まで試さない。 - 画像は id（整数）だけでパスを組み、置き場の外・リンクは返さない。API はログインした人だけ、その人に見える記事だけ。 - 古い記事を消すと画像も消える。

- `test_prompt_english_title_kept_japanese_mapped_and_style_guards`
- `test_disabled_or_not_installed_does_nothing`
- `test_generates_with_limits_sets_url_and_remembers_failures`
- `test_worker_timeout_is_passed_and_child_killed`
- `test_image_path_only_inside_dir_and_no_symlink`
- `test_images_api_needs_login_and_visibility`
- `test_prune_deletes_generated_images`
- `test_settings_defaults_and_validation`
- `test_feature_is_python_lib_with_pinned_cpu_only_packages_and_models`
- `test_tier_normalize_and_models_ready_per_tier`
- `test_selected_tier_not_installed_skips_with_tier`
- `test_job_carries_tier_seed_and_per_tier_cap_and_timeout`
- `test_worker_args_per_tier` — 段ごとの台本の引数（子プロセスはモック）。
- `test_tier_specs_are_consistent`
- `test_lcm_schedule_and_guidance_embedding`
- `test_remove_models_by_tier_keeps_other_tiers`
- `test_feature_model_tier_install_and_remove`

### backend/tests/test_news_images_presets.py

目的: 目的: ニュースの「画像の取得」「自分のリポジトリの除外」「プリセット」「チャンネルの語を変えたときの振り分け」「ホームの表示数」の試験。外へ通信しない（HTTP は全部モック）。 根拠: 2026-11-23 利用者「本来ここには、ソースから取得した画像が表示されるべき…極力画像を撮ってほしい」「私が作っているコントロールデックとか私のリポジトリのデータは特に表示する必要はない」 「ニュースのソースの右側にプリセットボタン…無料のものを優先」「チャンネル02…以前設定していた AMD とか GPU とかの設定がそのまま残っている」「ホームに出す記事の数をどこかで設定できるように」。 守ること: og:image・twitter:image の取り出しと壊れた HTML・私的な IP・大きすぎる応答・取れなかった記事を再試行しない・自分のリポジトリは設定の移行（1 回）と一覧・チャンネルから除く・ プリセットの形（https・重複なし・分野・有料のサイトを入れない・設定の検査を通る）・語を変えたとき古い検索の結果が出ない・検索のやり直しの対象・home_items の範囲。

- `test_extract_image_prefers_og_then_twitter_and_resolves_relative`
- `test_extract_image_rejects_unsafe_and_survives_broken_html`
- `test_rss_media_enclosure_and_first_img_are_used`
- `test_fetch_page_image_reads_only_the_head_and_follows_redirects`
- `test_fetch_page_image_refuses_private_addresses` — 実物の guarded_client を使う（私的・loopback の IP は接続前に断る。外へは出ない）。
- `test_fill_only_new_items_without_image_and_never_retries`
- `test_fill_is_capped_per_run`
- `test_backfill_old_items_up_to_40_within_the_run_cap` — 目的: 取得のたびに、画像を試していない古い記事を新しい順に最大 40 件、新着と合わせて 1 回 60 件の中で試すこと。
- `test_site_logo_shared_by_two_articles_is_dropped_but_other_domains_kept` — 目的: 同じドメインの 2 件以上の別の記事に同じ画像 URL が付いていれば、その URL はロゴとして外す（既に付いた分も）。別のドメインの共有・1 件だけ・生成画像は残す。
- `test_google_news_items_resolve_to_original_url_for_the_image` — 目的: Google ニュースの記事は転送を解いた元の URL からページの画像を取り、記事の url は置き換えないこと。解けなければ画像は付けない（画像生成へ）。
- `test_upsert_reports_new_ids`
- `test_own_repo_not_in_defaults_and_removed_once_from_saved_config`
- `test_own_repo_items_hidden_from_list_home_channels_and_digest`
- `test_preset_list_shape`
- `test_presets_exclude_paid_sites_and_pass_source_validation`
- `test_presets_api`
- `test_old_search_results_do_not_show_after_terms_change`
- `test_changed_search_channels_detects_term_lang_and_new_channels`
- `test_refresh_with_channel_ids_fetches_only_those_searches`
- `test_home_items_pref_range`

### backend/tests/test_news_noesis_view.py

目的: 目的: News の画面を「Noesis の窓」にする読み取り（news/noesis_view と /api/v1/news/noesis/*）の試験。外へ通信しない（hub_route.read を偽物に差し替える）。 ①読むだけ・公開の区分だけ（どの要求も confidential=false・POST は読むだけの 2 つだけ・非公開の行は落とす）②見張り（変化と食い違い）は管理の権限・古い Noesis（食い違いの API が無い）でも変化は返す ③つながっていない・届かないときは例外を投げず ok=false と理由（画面は手元の記事で動き続ける）④地図は点・線を間引かずそのまま・gzip と ETag（同じなら 304）・Noesis へは If-None-Match で聞き、届かないときは手元の写し ⑤状態の札（未接続・届かない・写しが遅れている・遅い）⑥記事の一覧の行に hub_id が付く ⑦LLM・クラウドの部品を読み込まない 評価: 偽物のハブに届いた要求（メソッド・道・引数）と、返した形を見る。 対象: file:backend/app/news/noesis_view.py, api:GET /news/noesis/status, api:GET /news/noesis/today, api:GET /news/noesis/watch, api:GET /news/noesis/map, api:GET /news/noesis/items/{article_id}, api:GET /news/noesis/things/{entity_id}, api:GET /news/noesis/search 根拠: 2026-12-02 利用者「NEWS 画面も Noesis と協調できるように大改修して。地図とかも見たい」・AGENTS.md「守るデータ」（読む道具は公開の区分だけ）・test_noesis_watch（見張りの一覧は管理の権限）。

- `test_reads_only_and_public_scope_only`
- `test_private_article_is_not_shown_and_bad_url_is_dropped`
- `test_old_hub_without_conflicts_still_returns_changes`
- `test_unavailable_returns_reason_instead_of_raising`
- `test_map_passes_every_node_and_uses_etag_and_gzip`
- `test_map_serves_kept_copy_when_noesis_is_unreachable`
- `test_status_tells_off_down_lagging_and_ok`
- `test_api_guards_watch_with_manage_permission_and_serves_map`
- `test_needs_login`
- `test_does_not_import_llm_or_cloud_parts`
- `test_list_rows_carry_hub_id`
- `test_today_keeps_each_card_together_in_any_order` — 目的: 今週の流れの 1 枚（見出し・件数・札・開く記事）が、並べ替え・壊れた札・欠け・同じ記事 id の重なりがあっても、同じ話題のものだけで 1 組のまま出ること。

### backend/tests/test_news_prep_gnews_rank.py

目的: 目的: ニュースの Google ニュースの転送の解き方（手順の単体。中身はモック）と、おすすめの順位（チャンネルに合う記事が上）と、画像生成が下ごしらえの描写を使うことの試験。外へ通信しない。 根拠: 2026-11-24 利用者「Google ニュースの記事はページの画像が 0 件」「ON AIR とホームの 1 位が Bored.com（HN のトップ）でチャンネルに合わない」「日本語の題の記事は決まり文句に落ち、3 件が同じ地球儀の絵になった」。

- `test_gnews_legacy_id_is_decoded_offline_and_new_style_is_not`
- `test_gnews_signature_body_and_response_parsing`
- `test_gnews_resolve_new_style_does_two_requests_and_gives_up_on_failure`
- `test_gnews_resolve_refuses_private_addresses_with_real_guard` — 実物の guarded_client を使う（Google の API が私的な IP を返しても、後段の取得で断る）。ここでは通信せず legacy の解きだけ確かめる。
- `test_channel_fit_beats_a_newer_unrelated_article_in_ranking_and_onair` — 目的: おすすめの点でチャンネルに合う記事を強く上げ、合わない記事（HN のトップなど）は下げる（消さない）。ON AIR は合う記事から選ぶ。新着の並びは変えない。
- `test_imagegen_prompt_uses_prep_description_over_fixed_phrase` — 目的: 下ごしらえの英語の描写があれば、決まり文句（地球儀）ではなくそれを絵のプロンプトにすること。
- `test_gnews_signature_at_the_end_of_a_large_page_is_found` — 目的: Google ニュースの中継のページが 512KB を超え、署名が末尾にあっても解けること。

### backend/tests/test_news_probe.py

目的: 目的: ニュースの「サイトを追加」（RSS の発見・記事の一覧のページの巡回）と「通信確認」の試験。外へ通信しない（HTTP は probe.http_fetch の差し替えで全部モック）。 根拠: 2026-11-24 利用者「任意のサイトのクロール機能を追加できるのか、サイト追加後に通信確認みたいなことがあるといい」 「日本の AI だったりとか政治の情報メディアのサイトからクローリング先を追加して欲しい」。以前から「有料なのは使わない（無料を優先）」。 守ること: RSS/Atom の判定・HTML からの RSS の発見（link rel と /feed など）・一覧のページから記事らしいリンクだけを拾う（外のサイト・案内・タグを除く・件数の上限）・ robots.txt を守る・頻度の上限（前回の結果を返す）・ロボット確認とログインを回避せず理由を言う・通信確認の結果の形（成功と各種の失敗）・設定の検査（pages）・プリセットの形。

- `test_feed_detection_and_non_feed`
- `test_list_links_picks_only_article_like_same_site_links`
- `test_list_links_limit_and_www_is_same_site`
- `test_discover_feed_url_as_is`
- `test_discover_finds_link_rel_and_common_places`
- `test_discover_falls_back_to_list_page_and_reports_robots`
- `test_discover_does_not_bypass_challenge_or_login`
- `test_fetch_follows_redirects_only_when_asked`
- `test_crawl_respects_robots_and_gap`
- `test_robots_missing_allows_but_server_error_denies`
- `test_robots_are_judged_like_the_web_collector_and_the_setting_does_not_matter` — 目的: ニュースの巡回の判定が Web 収集と同じ 1 つの関数であること（以前は標準の robotparser で、`*` を含む規則を見落とした）。
- `test_check_success_shape_and_failures`
- `test_check_page_and_other_kinds`
- `test_pages_config_validation_and_build_sources`
- `test_new_presets_are_free_https_unique_and_grouped`
- `test_check_and_discover_api_for_admin`
- `test_list_links_cleans_headlines_ledge_style` — 目的: 一覧の巡回の見出しから、画像の説明・先頭の分類と日付を外し、同じ URL では見出しらしいものを選ぶ。

### backend/tests/test_news_rag_llm.py

目的: 目的: ニュースの RAG への蓄積・LLM の選択と外部送信の許可・更新のタイミング・日刊週刊のまとめの試験。外へは通信しない（LLM・埋め込み・ページ取得は全部モック）。 根拠: 2026-11-23 利用者「ニュースページ及びフィードの更新タイミング、その際に利用する LLM は個別に設定できること。このデータは基本公開情報だと 思うので OpenRouter の無料 LLM の利用を想定している。もちろんローカル LLM でも良い。検索した情報については、RAG に蓄積し、後で串刺し検索へ 利用したりできるようにして。ニュース用のデータベースは他と分けておいて。」 守ること: - 記事は知識基盤の分野 news（public）へ入り、横断検索（クラウド向けを含む）に出る。本文の取り込みは設定を入れたときだけ。 - クラウドのモデルを選んでいて外部への送信が許可されていなければ、ローカルへ黙って切り替えず、その回のまとめを作らない（理由を残す）。 - クラウドへ出来事・チャットの題・好みは送らない。LLM が落ちたら、印つきの見出しの一覧のまとめになる。 - まとめの時刻・曜日・取得しない時間帯・通知。

- `test_items_go_to_the_news_shard_as_public_and_show_in_cross_search`
- `test_same_url_is_updated_not_duplicated_and_unchanged_is_skipped`
- `test_events_are_never_put_in_rag`
- `test_fulltext_is_read_only_when_the_setting_is_on`
- `test_fulltext_stops_when_external_reading_is_blocked`
- `test_prune_keeps_rag_by_default_and_removes_it_when_set`
- `test_refresh_ingests_new_items_and_reports`
- `test_rag_failure_does_not_fail_the_fetch`
- `test_semantic_search_endpoint_marks_archived_items`
- `test_search_scope_accepts_news`
- `test_news_is_a_cloud_caller_shown_in_the_egress_screen`
- `test_options_put_free_models_first_and_mark_paid`
- `test_cloud_model_without_permission_is_not_allowed_and_never_falls_back_to_local`
- `test_cloud_call_goes_through_the_gateway_as_the_news_caller`
- `test_llm_options_endpoint`
- `test_digest_with_llm_cites_only_real_items_and_excludes_events_and_old_items`
- `test_digest_cloud_without_permission_makes_nothing_and_does_not_use_local`
- `test_cloud_digest_sends_only_public_article_fields`
- `test_digest_falls_back_to_marked_headlines_when_llm_fails`
- `test_digest_notifies_when_made_and_regenerate_replaces`
- `test_digest_api_lists_and_returns_sources`
- `test_gist_is_off_by_default_and_adds_gist_and_topics_when_on`
- `test_gist_with_cloud_model_but_no_permission_does_nothing`
- `test_settings_defaults_and_validation`
- `test_daily_digest_is_due_after_the_time_only`
- `test_weekly_digest_follows_weekday_and_time`
- `test_quiet_hours_including_past_midnight`
- `test_run_due_makes_each_missing_digest_once`
- `test_news_loop_skips_fetch_in_quiet_hours`
- `test_semantic_search_reranks_and_merges_same_titles` — 目的: 意味で探すは、並べ替え（reranker）の順で返し、見出しが同じ記事（別の URL）は 1 件にまとめること。
- `test_focus_goes_into_the_prompt_and_prompt_asks_for_trend_tech_attention_and_three_lines` — 目的: 利用者が書いた重点の文がプロンプトに入り、話題ごとの傾向・主な技術・注目点と最後の 3 行を求めること。
- `test_weekly_prompt_uses_weekly_wording`
- `test_cloud_prompt_carries_focus_but_no_other_user_info` — 目的: 外部へ送る中身は、公開の記事の項目と重点の文だけ（出来事・利用者名・チャットの題は入らない）。
- `test_focus_matching_articles_are_ranked_first`
- `test_broken_answers_fall_back_to_headlines` — 目的: 存在しない [n] だらけ・見出し無し・引用無し・傾向無し・空の返事は、見出しの一覧（fallback）に落ちること。
- `test_focus_setting_is_validated_and_limited`
- `test_prep_batches_20_per_call_saves_and_presents` — 目的: 下ごしらえは 20 件で 1 回の呼び出し。日本語の概要・画像の描写・話題の語を保存し、一覧は訳を出して元の抜粋も返すこと。呼び出し回数を数えること。切のときは呼ばない。
- `test_prep_parse_rejects_broken_and_misnumbered_replies` — 目的: JSON が壊れていれば ValueError、番号が範囲外・整数でない項目は捨て、コードの囲み・配列の形も読み、英語だけの ja は使わないこと。
- `test_prep_resends_only_missing_once_then_leaves_to_next_fetch` — 目的: 欠けた・合わない記事だけを同じ回の中で 1 回だけ送り直し、それでもだめな記事は試行を +1 して次の取得へ回す（3 回で諦める）こと。
- `test_prep_respects_per_run_limit_and_unreadable_reply` — 目的: 1 回の取得の上限（既定 100 件 = 5 回）を超えて送らないこと。JSON が読めない返事は、記事を済みにしないこと。
- `test_prep_without_egress_permission_does_nothing`
- `test_prep_calls_shown_in_settings_and_day_rollover` — 目的: 設定の画面に「今日の下ごしらえの呼び出し n 回」を出す値があり、日付が変われば 0 に戻ること（無料のモデルの 1 日の上限 50 回に気づけるように）。
- `test_digest_rejects_english_and_retries_once` — 目的: まとめが日本語で書かれていなければ、1 回だけ理由を伝えて書き直させ、それでも英語なら見出しの一覧に落とすこと。
- `test_news_llm_retries_when_busy_and_not_when_over_budget` — 目的: 混み合い（429・temporarily rate-limited）で断られたら待ってやり直し、上限額や許可の失敗はやり直さないこと。
- `test_digest_shows_headlines_while_the_llm_is_working` — 目的: まとめを作っている間も、先に見出しの一覧（作成中の印つき）が見られ、LLM ができたら置き換わること。
- `test_prep_topics_are_not_split_into_letters` — 目的: LLM の返した話題の語が 1 文字ずつに分かれて保存されないこと。
- `test_split_topics_already_saved_are_repaired_on_open` — 目的: すでに崩れて保存された 1 文字の語を、DB を開くときに外す（何度流しても同じ）。根拠: 上と同じ不具合の残り。
- `test_single_character_topics_are_not_counted_as_breakage` — 目的: 正しい 1 文字の話題の語（X・V・π・金・雪）を「崩れ」として外さず、再起動のたびに直したと数えないこと。

### backend/tests/test_news_reader.py

目的: 目的: ニュースリーダー（app/news/reader.py）の試験。本文の取り出し・LLM・通信は全部モック。 根拠: 2026-11-24 利用者「各ニュースの項目を押すと…本文を取得して、英語だった場合は日本語に翻訳して、リーダーみたいな形で表示…冒頭にその全文の要約を書いて、 要約の下に元リンク先のアドレスを記載した上で、翻訳文をその下から書く」「LLM で変換が終わったものから順次変えていけば、見れない不具合は発生しない」。 守ること: 本文の段落の分け方・訳の途中の状態を API が返す・要約と訳の保存と再利用（2 回目は LLM を呼ばない）・取り出せないとき・ CPU の LLM を 2 つ起動しない（リーダーは順番を取り、下ごしらえは譲る）・Google ニュースは元の URL に解いてから取る。

- `test_split_blocks_kinds_and_title_dropped`
- `test_long_paragraph_is_split_and_window_limits`
- `test_detect_lang_and_parse_rules`
- `test_job_extracts_summarizes_translates_and_saves`
- `test_api_returns_midway_state_and_requires_visibility`
- `test_japanese_article_is_summarized_not_translated`
- `test_extraction_failure_keeps_excerpt_and_can_retry`
- `test_llm_stops_midway_and_resumes_from_there`
- `test_more_raises_limit_and_translates_rest`
- `test_google_news_resolves_before_fetching`
- `test_external_model_respects_egress_permission`
- `test_reader_takes_turn_before_prep_and_prep_yields` — リーダーが順番を待っている間は、下ごしらえが次のバッチの前に譲る（CPU の LLM を 2 つ起動しない）。
- `test_reader_failed_flag_only_for_failed_extraction` — 目的: 本文の取り出しに失敗した記事だけ、一覧・ホームの応答に reader_failed=true が付く（成功・未取得・要約だけ失敗は false）。

### backend/tests/test_news_topic_ranking.py

目的: 目的: News の「話題のランキング」の読み取り（news/noesis_view.ranking・event_articles と /api/v1/news/noesis/ranking・events/{id}）の試験。外へ通信しない（hub_route.read を偽物に差し替える）。 ①Noesis の GET /events/ranking へ並べ方・分野・期間・件数 20・offset をそのまま渡す（範囲外の並べ方・期間は既定に戻す）②非公開の行・壊れた行は落とし、URL は安全なものだけ ③出来事の記事の一覧は /events/{id} を読むだけ（書かない）④読めないときは ok=false と理由 ⑤ログインが要る。 評価: 偽物のハブに届いた要求（メソッド・道・引数）と、返した形を見る。 対象: file:backend/app/news/noesis_view.py, api:GET /news/noesis/ranking, api:GET /news/noesis/events/{event_id} 根拠: 2026-12-13 利用者「News の内容を読み切れない。上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示」。

- `test_ranking_passes_options_drops_private_and_bad_rows`
- `test_event_articles_reads_only_public_and_safe`
- `test_unavailable_and_api`

### backend/tests/test_news_topic_recommend.py

目的: 目的: 話題の「おすすめ」（news/topic_rank.py・GET /news/noesis/ranking?sort=recommend・POST /news/noesis/seen・prefs の関心の文）の試験。外へ通信しない（Noesis の読み・書きと埋め込みは偽物）。 ①関心に近い出来事が上がる（点 = 重要度 ×（床 + 近さ））②同じ話は重複を除く（MMR）・1 つの分野が上限の 4 割を超えない（足りなければ越える）③1 日の上限 20 件で続きなし ④「なぜ今これか」の 1 行は点の内訳から（N 社・24 時間の伸び・一次情報・関心: ○○。LLM を使わない）⑤埋め込みが使えなければ重要度と文字の近さで出す ⑥読んだ記録（開いた出来事）が関心に効き、減衰する ⑦表示・開いたの記録は Noesis へ id と印だけ送る（題・関心の文は送らない）⑧関心の文の検査 ⑨2 つに分ける（あなたに＝関心との近さが閾値以上だけ・件数は可変で 0 件もある／世の中の大きな話題＝関心に関係なく重要度の上位 5 件・あなたにと重ならない） ⑩「要らない」の行のほうが近い出来事は「あなたに」から外す ⑪「関心: ○○」は最も近い関心の行の見出し（行が単位。括弧の中の「、」では切らない）。 評価: 返った並び・why の文字・偽物のハブに届いた本文。 対象: file:backend/app/news/topic_rank.py, file:backend/app/news/prefs.py, api:GET /news/noesis/ranking, api:POST /news/noesis/seen 根拠: 2026-12-13 利用者「ようは読むべきニュースを抽出してほしい」（調査 ControlDeck-評価/2026-12-13-読むべきニュースの抽出/調査.md）・「語の表で切り替えない」。

- `test_interest_lifts_related_and_why_line_comes_from_parts`
- `test_you_is_not_padded_when_few_match_and_big_is_five`
- `test_duplicates_removed_field_cap_and_daily_limit` — 「あなたに」の中の重複除去・分野の枠・上限（偽の埋め込みで全部が関心に合うことにして調べる）。
- `test_without_embeddings_falls_back_to_importance_and_char_similarity`
- `test_reads_shift_interest_and_decay`
- `test_api_recommend_and_seen`
- `test_interest_text_validated`
- `test_negative_interest_lines_lower_the_score` — 要らないもの（「要らない: ○○」の行）に近い出来事は点が下がる。書式は設定の文の約束（語の表ではなく、埋め込みの近さで割り引く）。
- `test_closer_to_negative_than_interest_is_dropped_from_you` — 要らない行との近さが関心の行との近さより大きい出来事は、閾値を超えていても「あなたに」へ入れない（点を下げるだけではない）。
- `test_why_label_is_the_closest_interest_line` — 「関心: ○○」は、関心の文の行のうち最も近い行の見出し（括弧の前・「・」の区切りまで）。行の中の「、」の節も見出しの候補。

### backend/tests/test_nexarch_dogfood_20261205.py

目的: Nexarch を実際に使って見つけた不具合（2026-12-05 別リポジトリを作業場所にした 2 チーム）の再発防止。 目的: - worktree の道がチームごとに分かれ、2 つ目のチームが 1 つ目の残りを踏まない（別のブランチを指す道は使わず作り直す・他のチームのものは消さない）。 終わった（done）チームの worktree は片付くが結果のブランチは残る。blocked などは片付けない（続きがあり得る）。 - 担い手の箱の HOME にだけ作られた成果物（Codex の generated_images）は、箱を消す前にチームの保管へ写る（シンボリックリンクは写さない・上限つき）。 - Bearer だけの /addons/agent-mcp/ の呼び出しは CSRF で断られない。Cookie が付く呼び出し・他の口・Bearer 無しは従来どおり 403。 評価: 実際の git で 2 チームを続けて通し、保管への写しを実ファイルで確かめ、HTTP で CSRF の分岐を確かめる。 対象: file:backend/app/commander/team_git.py, file:backend/app/maintenance/cli_box.py, file:backend/app/main.py, route:agent-mcp 根拠: 2026-12-05 司令塔の実使用（チーム t30a112a8 の後に tb688d817 が invalid reference で blocked・成果物が箱の片付けで消えた・司令塔の鍵が CSRF で 403）。 隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_two_teams_use_separate_worktree_roads_and_release_keeps_branch`
- `test_stale_road_pointing_at_another_branch_is_rebuilt_not_used`
- `test_running_team_on_legacy_road_keeps_its_worktree`
- `test_cleanup_deletes_only_own_branches`
- `test_box_outputs_are_copied_to_team_storage_before_the_box_is_erased`
- `test_box_output_copy_respects_file_limit`
- `test_team_outputs_dir_rejects_bad_ids`
- `test_agent_mcp_bearer_call_is_not_blocked_by_csrf`
- `test_csrf_still_applies_to_cookie_and_other_routes`
- `test_done_releases_worktrees_but_blocked_keeps_them`
- `test_set_status_releases_only_on_done`

### backend/tests/test_nexarch_in_assistant_20261220.py

目的: AI アシスタントから Nexarch の全ての制御（設定・役割・会話のカードの操作・待ちの知らせ）の試験。 目的: 利用者（2026-12-20）「ネクサークは AI アシスタントで全ての制御ができるか。ごちゃごちゃしない程度で。最終的には ネクサークで設定すれば良いが、基本は AI アシスタントで始めたらそこと同期してほしい」。次を守る。 - 設定の道具 nexarch_team_settings は画面と同じ関数（teams.update_team・set_leader・set_members）を呼び、確認（confirmed_by_user） が無ければ何も変えず「今の値→新しい値」だけ返す。守りの検査（OpenCode をリーダーにしない・守る資料を付けたチームの local_only・ 項目の範囲）は画面と同じに効き、断られた理由が返る。他の利用者のチーム・チームの担い手の鍵は 404。 - 役割の変更（nexarch_team_roles）も会話の鍵で出来るが、同じ 2 段の確認つき。司令塔の鍵は確認なし。 - 会話のカード・画面の redo/drop は道具と同じ team_actions を呼ぶ（状態に合わなければ 409）。 - 会話の LLM へ差す「待っている件数と種類」は attention の 5 種だけ（進行・報告・引き継ぎは入れない）。無ければ空。 - ＋の Nexarch の入切（code_team）は会話に持ち、別の端末でも同じ。 評価: 実際のチームの形（teams.json の 1 チーム）を各関数へ通し、保存された値・返り値・断りの状態コードを確かめる。 根拠: 利用者の依頼（2026-12-20）と調査（E: Nexarch と AI アシスタントの操作・知らせの洗い出し）。 対象: feature:nexarch, file:backend/app/commander/team_actions.py, file:backend/app/addons/agent_mcp.py, file:backend/app/commander/team_summary.py

- `test_settings_need_confirmation_and_change_nothing`
- `test_confirmed_settings_are_saved_and_marked_as_this_team_only`
- `test_settings_guards_are_the_same_as_the_screen`
- `test_protected_attachment_keeps_local_only_even_with_confirmation`
- `test_orchestrator_settings_and_roles_need_no_confirmation`
- `test_roles_from_a_chat_key_need_the_same_two_steps`
- `test_tools_are_listed_for_chat_keys_and_audited`
- `test_card_and_tool_share_redo_and_drop`
- `test_card_routes_map_errors_to_http`
- `test_brief_has_only_the_five_attention_kinds`
- `test_room_row_carries_what_the_card_needs`
- `test_note_names_real_tools_and_waiting_note_reads_the_store`
- `test_code_team_toggle_lives_on_the_conversation`

### backend/tests/test_nexarch_inputs_20261205.py

目的: 司令塔の依頼に添える参考の資料（inputs → チームの保管 → 箱の /team-inputs）の試験（2026-12-05）。 目的: Git の対象外の私物の絵などを、担い手の worktree へ置かずに全員へ渡す。 - 添付がチームの保管（data/ai-commander/team-inputs/<team>/）へ読み取り専用で写り、箱へ /team-inputs として読むだけで見える。 - 許されない場所（鍵・.ssh・.config・data の決まった場所の外・作業場所の外・リンクでの逃げ）は断る。上限（合計・ファイル数・件数）。 - 守る資料はローカル LLM だけのチーム（local_only）にだけ渡す。区分の無い私物はクラウドの担い手でも通る。 - worktree・作業場所へは置かない（Git に入らない）。依頼文・担い手・リーダーの説明に /team-inputs が載る。 評価: 実ファイルで写しと権限を確かめ、podman の argv で mount の mode を確かめ、依頼の経路（agent_mcp → create_and_start）を通す。 対象: file:backend/app/commander/team_attachments.py, file:backend/app/commander/team_leader.py, file:backend/app/addons/agent_mcp.py, file:backend/app/maintenance/cli_box.py 根拠: 2026-12-05 時計の相棒の絵を Codex に作らせたとき、参考の絵を担い手へ渡す道が無く質問で止まった。 隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_inputs_are_copied_read_only_to_store_and_not_to_worktree`
- `test_folder_copy_skips_links_secrets_and_git`
- `test_refuses_secret_places_outside_roots_and_bad_forms`
- `test_data_allowed_place_passes_and_other_data_refused`
- `test_limits_total_and_file_count`
- `test_protected_blob_only_goes_to_local_only_team`
- `test_create_and_start_stages_and_tells_the_leader`
- `test_create_and_start_protected_refused_for_cloud_team_and_allowed_when_closed`
- `test_stage_failure_removes_team_and_store`
- `test_delete_team_removes_inputs`
- `test_orchestrator_request_passes_inputs_and_schema`
- `test_box_gets_team_inputs_read_only`
- `test_real_box_source_mounts_inputs_read_only`

### backend/tests/test_nexarch_outputs_handoff_20261205.py

目的: Nexarch の箱の成果物の保管を全部の箱へ広げ、担い手どうしの受け渡し道（/team-outputs）を足した（2026-12-05）。 目的: - review・explore（読むだけ）とチームリーダーの箱でも、成果物（.codex/generated_images と担い手が明示した出力のフォルダ）が 片付けの前にチームの保管へ写る。以前は tools_mcp があり readonly でない担い手だけで、review の絵は消えた。 鍵・ログインの写し・リンクは写さない。明示した出力のフォルダは絶対パス・..・ログインの置き場を拒む。 - チームの保管は後の担い手の箱へ /team-outputs として「読むだけ」で見える（書ける役でも書けない）。 - 結果に保管の一覧が載り、blocked でも summary に道と一覧が書かれる。Project Lab のチームの画面から取り出せる（一覧にあるものだけ）。 評価: 実ファイルで写しを確かめ、podman の argv で mount の mode を確かめ、_finalize の結果を読む。 対象: file:backend/app/maintenance/cli_box.py, file:backend/app/commander/team_runner.py, file:backend/app/commander/team_leader.py, file:backend/app/project_lab/team_view.py 根拠: 2026-12-05 チーム t3167d30d（review と確かめの箱の絵が消え、implement へ渡す道が無かった）。 隔離テストは env -u CONTROL_DECK_CONFIG で流す。

- `test_readonly_reviewer_and_leader_boxes_also_keep_outputs`
- `test_box_without_team_is_unchanged`
- `test_rescue_copies_explicit_output_dirs_but_not_secrets_or_links`
- `test_safe_output_dirs_rules`
- `test_team_outputs_is_mounted_read_only_in_box_argv`
- `test_task_notes_and_leader_prompt_mention_handoff`
- `test_list_outputs_skips_links_and_text_lists_paths`
- `test_blocked_summary_carries_outputs_and_result_has_list`
- `test_done_result_lists_outputs_without_changing_summary`
- `test_project_lab_output_file_only_from_listing`

### backend/tests/test_node_base_url_guard.py

目的: 推論ノード・内部の宛先（base_url）の検証 models_mgmt/nodes.validate_base_url。 目的: ローカルとみなされた宛先へ、守るデータの LLM 呼び出しが向かう。宛先を外部の URL に書き換えられると守るデータが 外へ出るので、loopback か管理者が許した LAN の宛先だけを受ける。 根拠: 2026-11-29 全体の監査 §2.5。この検査は Ollama の宛先の検査（ollama.py）として作られ、Ollama の撤去（2026-12-19）で 推論ノードの登録（nodes.normalize_url）が使う 1 か所として models_mgmt/nodes.py へ移した。検査の規則を変えず、同じ試験で固定する。 対象: feature:models, file:backend/app/models_mgmt/nodes.py

- `test_loopback_is_accepted`
- `test_external_and_odd_urls_are_rejected`
- `test_lan_only_when_admin_allowed`
- `test_normalize_url_goes_through_the_same_check`
- `test_only_the_gateway_path_of_another_aonexis_is_accepted` — 目的: 推論 PC の AONEXIS のゲートウェイを直に登録できる。評価: その道だけを通し、ほかの道・外の宛先は今までどおり断る。

### backend/tests/test_node_cache.py

目的: ノードのモデルの取得と保存（models_mgmt/node_cache.py・nodes_api の /agent/cache・node_router の「取得中」の 503）の試験。 目的: ControlDeck が、ノードから見た model-share の住所を決めて送り、保存しているモデル・一覧・取得を中継し、 使いたいモデルをどのノードも持たないとき（node_only）、利用者が「必要なら取る」を許したノードにだけ取得を頼んで 503 + Retry-After で 「取得中」と知らせること。許していなければ今までの 503（頼まない）。 評価: 偽の代理（127.0.0.1 の HTTP。/control/cache の約束は tests/fixtures/node_agent_contract.json の cache）へ本物の nodes.http_client で送り、 届いた要求と結果を見る。実機・本物の共有には触れない。 根拠: 2026-12-20 利用者「モデルはサーバー立てて貸出を行い、容量が一定以内であれば保存しておく…別推論 API PC で実行できるように」 「推論 PC の LLM フォルダを共有し、自由に読み取りのみできるようにして」。node_router が「持っているノードが無い」で 503 にしていた所。 同じ観点の試験は無い（test_node_ops は電源・更新・ログ、test_model_node_only は node_only の設定）。 対象: feature:inference-nodes, route:model-share-http, file:backend/app/models_mgmt/node_cache.py, file:backend/app/models_mgmt/node_router.py

- `test_relay_state_remote_and_settings` — 目的: 代理の保存状態・共有の一覧・設定を中継する（鍵つき・ペア済みの道）。根拠: 2026-12-20 依頼（各ノードに保存モデル・上限・取得の画面）。
- `test_push_share_url_uses_address_towards_node` — 目的: 共有の住所は「ノードへ出ていくときのこの機械の住所 + model-share の口」で、ノードへ送る。共有が止まっていれば問題として返す。
- `test_ensure_requires_auto_fetch_and_requests_once` — 目的: 「必要なら取る」を許したノードにだけ取得を頼む（既定は頼まない）。共有に無いモデルは頼まない。頼んだ後は「取得中」を返し、二重に頼まない。
- `test_router_returns_503_fetching_for_node_only_model` — 目的: node_only のモデルをどのノードも持たず、取ってよいノードがあれば、503 + Retry-After + X-Model-Fetch で「取得中」と知らせる。許さなければ従来の 503。

### backend/tests/test_node_ops.py

目的: 推論ノードの代理（node-agent）の遠隔の操作と、約束（ControlDeckNode の CONTRACT.md）どおりに ControlDeck 側が動くかの試験。 目的: ペア済みでないノード・鍵違い・証明書違いへは操作を送らない／断る。決まった操作（電源・更新・戻し・ログ・診断・モデル）だけを 約束の形で送り、代理の断り（ゲーム中・配信中）をそのまま利用者へ返す。出来事を拾って掲示板（送り箱）と通知へ出し、位置を覚える。 使われていないノードの自動の眠りは can_suspend・wol・ペア済みのときだけ。./deck.sh node の命令が正しい口を呼ぶ。selftest がノードの異常を出す。 評価: 偽の代理（127.0.0.1 の HTTP。約束の見本 tests/fixtures/node_agent_contract.json を返す）へ本物の nodes.http_client で送り、 届いた要求（道・本文・ヘッダ・鍵）と、ControlDeck 側の結果・監査・送り箱・通知を見る。実機・WoL のパケット・電源には触れない。 根拠: 2026-12-19 利用者「メインサーバーと事前に接続済みの場合は、WOL や、電源操作、terminal からの API サーバアプリの開発や更新などの自動化や、 メインサーバーからの操作もできるようにして」「Noesis の掲示板を共有して」「異常状態を上位サーバーへ通知する」。 同じ観点の試験は無い（./deck.sh test-catalog で確認。test_node_wake は WoL、test_inference_nodes は振り分け・健康確認）。 対象: feature:inference-nodes, route:node-agent-ops, route:node-board-events, route:notify-node, file:backend/app/models_mgmt/node_ops.py, file:backend/app/models_mgmt/node_board.py, file:backend/app/models_mgmt/node_cli.py

- `test_paired_rules`
- `test_unpaired_node_is_refused_without_sending`
- `test_wrong_key_is_reported_as_bad_key`
- `test_pin_mismatch_is_refused`
- `test_power_sends_fixed_action_and_returns_refusals`
- `test_update_sends_package_with_headers`
- `test_logs_diag_rollback_models_use_contract_paths`
- `test_contract_status_is_parsed`
- `test_events_go_to_board_and_alerts_and_position_is_saved`
- `test_board_post_only_fixed_events_and_no_secrets`
- `test_board_disabled_without_noesis`
- `test_task_candidates_protected_only_hand`
- `test_only_a_wakeable_paired_agent_is_watched`
- `test_idle_action_reads_the_old_setting_too`
- `test_the_machine_is_stopped_only_after_it_has_been_unused_for_the_whole_time` — 2026-12-27 利用者「終わってアイドル時間が増えると自動でシャットダウンかサスペンドするなど(選択)にしたい」。
- `test_the_machine_is_left_alone_when_its_use_is_unknown_or_it_is_fetching`
- `test_the_reason_disappears_when_the_machine_goes_to_sleep`
- `test_a_refusal_stays_on_the_screen_until_the_next_try` — 目的: 代理が止めるのを断った理由が、次の健康確認（30 秒後）で画面から消えないこと。
- `test_one_silent_machine_does_not_hold_up_the_health_check` — 使用中かを聞く相手が返事をしなくても、上限で切り上げる（ほかの機械の健康確認が遅れない）。
- `test_the_health_loop_always_rests_and_unknown_saved_values_do_not_stop_the_machine` — 新しい版が保存した知らない動きは「そのまま」と読む。見張りが失敗しても、健康確認は間をあけて続く（待たずに回り続けない）。
- `test_power_is_not_cut_on_a_machine_that_cannot_tell_its_use`
- `test_cli_calls_the_right_ops`
- `test_api_power_and_audit`
- `test_selftest_reports_node_alerts`

### backend/tests/test_node_pair.py

目的: 別の機械（ノードの代理）の 6 桁のペアリング（探す → 選ぶ → 6 桁 → 指紋 → つなぐ）の試験。 目的: 約束 controldeck-node-pair/1 の ControlDeck 側が、(1) 握手の証明書と応答の cert_sha256 が違えば中止する (2) 403・404・429 を分かる日本語で返す (3) 新しい鍵は保留（メモリ 10 分）に置き画面・応答・監査へ出さない (4) 「同じ」で登録（steamos は on_demand・ピン留めつき）→ confirm、confirm の失敗では登録を消す (5) 「違う」・期限切れでは登録しない (6) tailscale が無い・宛先が許可されていないときは探さず空で返す。 評価: 偽の代理（127.0.0.1 の自己署名 TLS の小さなサーバー。/pair/info・/pair・/pair/confirm）へ本物の通信路（検証なし TLS＋証明書の取得）で送り、 届いた要求・登録の結果・監査を見る。実機・tailscale・本番の data には触れない。 根拠: 2026-12-19 利用者「登録を簡単に。6 桁の数字を入れるだけ」。同じ観点の試験は無い（test_node_ops は登録済みの代理の操作）。 対象: feature:inference-nodes, route:node-pair, file:backend/app/models_mgmt/node_pair.py, file:backend/app/models_mgmt/nodes_api.py

- `test_short_fingerprint_is_first_8_bytes`
- `test_discover_finds_agent_and_skips_disallowed`
- `test_tailscale_missing_returns_empty`
- `test_tailscale_reads_online_ipv4_only`
- `test_pair_success_registers_pinned_node_and_confirms`
- `test_role_and_client_id_are_saved_and_non_primary_cannot_manage`
- `test_primary_role_can_manage`
- `test_non_steamos_is_not_on_demand`
- `test_cert_mismatch_aborts_and_holds_nothing`
- `test_old_agent_without_network_registers_with_empty_power`
- `test_wired_with_wake_fills_wol_from_network`
- `test_wifi_only_gives_none_with_reason`
- `test_wakeup_disabled_and_unknown_reasons`
- `test_address_prefers_tailscale_then_lan_and_respects_egress`
- `test_lan_ipv4_used_when_no_tailscale`
- `test_bad_broadcast_falls_back_to_none_and_name_is_unique`
- `test_api_confirm_audit_lists_field_names_without_mac`
- `test_agent_refusals_become_japanese`
- `test_confirm_failure_removes_registration`
- `test_pending_expires_and_discard`
- `test_bad_inputs_and_disallowed_destination`
- `test_api_flow_and_audit_has_no_secrets`
- `test_sanitize_network_reads_agent_contract_example`

### backend/tests/test_node_status.py

目的: 目的: ノードの自己紹介と状態の口（GET /api/v1/llm/v1/node）の形・鍵・GPU 計測なしの無事と、司令塔の健康確認（nodes.probe）が フルの ControlDeck のノード（/health 無し・/node 有り）と node-agent のノード（/health・/status 有り・server{} の入れ子）の両方の形を読めること。 根拠: 2026-12-05 API サーバ化の点検（司令塔の probe は /health と /slots だけを読み、フルの ControlDeck には両方無かった。 GPU・VRAM・空き枠・読み込み済みが取れなかった）。同じ意味の物を 2 つの形で持たない＝node-agent の /status と同じ語に合わせる。

- `test_build_shape_matches_node_agent_words`
- `test_a_quiet_machine_may_be_stopped` — 呼ばれて働く Add-on（GPU を借りる・成果物を書き出す）・動かせない Add-on・待っているだけのシェル・画面に入ったまま触っていない人は数えない。
- `test_work_that_would_be_lost_is_counted`
- `test_what_cannot_be_checked_keeps_the_machine_running`
- `test_the_words_of_a_chat_do_not_leave_the_machine` — Job の題名には会話の書き出しや文書名が入る。鍵を持つほかの機械と、司令塔の閲覧だけの利用者には、件数だけを見せる。
- `test_build_survives_missing_gpu_and_models`
- `test_endpoint_requires_the_gateway_key`
- `test_probe_reads_full_controldeck_node`
- `test_probe_still_reads_node_agent_shape`
- `test_probe_old_node_without_any_status_still_up`
- `test_probe_reads_ctx_of_v1_models_as_context_length` — 目的: 代理の /v1/models の ctx（約束の名前）が model_info の context_length に入り、Add-on の一覧の context_tokens に出る。
- `test_merge_v1_context_prefers_status_value`

### backend/tests/test_node_wake.py

目的: 推論の機械の Wake-on-LAN（パケットの形・宛先の検査・1 本化・起きるまで待つ・上限で諦める・振り分けからの自動の起こし）。 目的: 寝ている推論ノードを、家の LAN の外へ何も出さずに起こせること。 (1) マジックパケットが FF×6＋MAC×16（102 バイト）であること (2) 送り先が家の LAN（プライベート）だけで、公開 IP・loopback・multicast は登録でも送る直前でも断ること (3) 同じノードへ同時に何度頼んでも、パケットを送る起こしは 1 本にまとまること (4) 起きたら（健康確認が通ったら）待ちを終え、上限を過ぎたら理由つきで失敗し、直後の自動の起こしは控えること (5) ゲートウェイは「寝ているノードにしかないモデル」を auto_wake が入のときだけ起こして振り、切なら起こさず 503、守る資料は手元でないノードを起こさないこと 根拠: 2026-12-04 利用者「推論の機械の設定は、寝ている場合も想定して WoL などの機能もつけて」。設計案 ~/ControlDeck-評価/2026-12-03-複数の機械の構成の設計案.md「第 2 段の状態」。 対象: feature:ai-gateway, api:POST /api/v1/inference-nodes, file:backend/app/models_mgmt/node_wake.py, file:backend/app/models_mgmt/node_router.py 評価: 本物のパケットは送らない（node_wake._send_udp を差し替える）。「起きる」は、同じポートで模擬のノードを立て直して表す。

- `test_magic_packet_shape`
- `test_destination_allows_only_lan`
- `test_destination_refuses_outside_lan`
- `test_registration_validates_mac_ip_port`
- `test_default_broadcast_is_node_subnet` — 2026-12-27 実測: 家の LAN が /22 のとき、/24 とみなした送り先（x.x.4.255）へは 1 本も届かず、自分の口の broadcast（x.x.7.255）へは全部届いた。
- `test_default_broadcast_prefers_the_narrowest_network` — VPN の広い範囲（10.0.0.0/8）と家の LAN の両方に合う住所は、家の LAN の broadcast へ送る。
- `test_machine_is_alive_when_its_port_answers_or_refuses` — 電源ボタンを押してよいかの判断。接続を断る（代理がまだ）・つながるが TLS が返らない（代理が固まっている）は動いている。LAN の住所でも同じに読めること
- `test_machine_is_not_alive_when_nothing_answers`
- `test_a_name_that_vanished_means_asleep_but_a_forbidden_address_is_unknown` — 目的: 寝ると名前（.local など）ごと消える機械を起こせること。許していない宛先は確かめようが無いので、押さない側へ倒すこと。
- `test_one_refusing_address_is_enough_to_be_alive` — 目的: 住所が 2 つある機械で、片方が接続を断ったら（OS は動いている）電源ボタンを押さないこと。評価: 断る住所が先でも後でも「動いている」。
- `test_wake_sends_once_and_waits_until_up`
- `test_concurrent_wakes_become_one`
- `test_gives_up_at_timeout_with_reason_and_backs_off`
- `test_resends_while_waiting`
- `test_status_shows_waking_while_waiting`
- `test_auto_wake_off_does_not_wake`
- `test_gateway_wakes_sleeping_node_then_routes`
- `test_gateway_503_when_auto_wake_off_or_wake_fails`
- `test_confidential_does_not_wake_external_node`
- `test_wake_api`

### backend/tests/test_node_wake_homehub.py

目的: 別の機械を「家のハブ（QnapHomeHub）の SwitchBot が電源ボタンを押して」起こす（wake=homehub）の試験。 目的: Wi-Fi だけで Wake-on-LAN が効かない機械を、電源を切った状態からも起こせること。同時に、動いている機械を押して切らないこと。 (1) 鍵と宛先を保存する前に GET /api/devices で確かめ、機器の一覧を得る。鍵は暗号化して保存し、応答・監査・ログへ出さない (2) 401・403・429・つながらない を分かる日本語で返す。宛先は LAN（lan_allowed_hosts）か loopback だけ (3) 機械が応答しているときは押さない（押すと眠る・切れる） (4) 押すのは 1 回だけ。起きたら成功。起きなければ失敗で、押し直さない (5) 送る操作は power だけ（forceOff・長押し・on・off・press は送らない） (6) WoL と両方あるときは order の順（既定は homehub を先）。先が起こせれば後は試さない (7) ペアの直後に、機械の名前に似た機器を初期値として返す 根拠: 2026-12-19 利用者「ゲーム用 PC は Wi-Fi だけで WoL では切った状態から起こせない。SwitchBot で電源ボタンを押して起こす」。 対象: feature:inference-nodes, route:llm-node-homehub, file:backend/app/models_mgmt/homehub.py, file:backend/app/models_mgmt/node_wake.py 評価: 偽のハブ（127.0.0.1 の小さな HTTP サーバー）と模擬のノード。本物のハブ・SwitchBot・パケットへは何も送らない。

- `test_connect_checks_devices_and_stores_key_encrypted`
- `test_connect_explains_hub_errors_and_does_not_save`
- `test_connect_refuses_outside_lan_and_bad_key`
- `test_unreachable_hub_message`
- `test_does_not_press_when_machine_already_responds`
- `test_presses_once_and_waits_until_up`
- `test_failure_does_not_press_again`
- `test_hub_errors_during_press_are_failures_in_japanese`
- `test_homehub_first_does_not_send_wol_when_the_button_works`
- `test_wol_first_is_the_default_then_hub_pressed_once` — 2026-12-27 利用者「WOLが使えればそれが優先で、次に…switchbot」。WoL は上限いっぱい待つ（起動の途中で電源ボタンを押すと切れるため）。
- `test_button_is_not_pressed_while_the_machine_is_running` — OS は起きているが代理が応答しない間（起きかけ・代理だけが止まっている）は、順番の設定によらず押さない（押すと切れる）。
- `test_button_is_not_pressed_while_someone_is_playing` — 代理が「ゲーム中」と答える機械は動いている。待たずに理由を返す。
- `test_the_other_way_is_tried_when_one_cannot_be_sent` — Wake-on-LAN を送れない（経路が無い・OS が断る）なら家のハブへ、ハブに届かないなら Wake-on-LAN へ進む。
- `test_wol_is_tried_when_the_hub_does_not_answer`
- `test_homehub_without_connection_is_refused`
- `test_power_validation`
- `test_suggest_prefers_name_match_and_power_devices`
- `test_api_connect_audit_and_secret_never_leaks`

### backend/tests/test_noesis_docs_sync.py

目的: 目的: 公開の特許・規格を Noesis の知識の分野へ送る道（noesis_migrate --domain patents/standards・noesis_docs_sync）と、横断検索（knowledge/federated・noesis_tools の doc 種類）の試験。 Noesis は模擬（hub_link.call・hub_route.read を差し替える）。本物の Noesis・本番の DB・外への通信は使わない。 根拠: 2026-12-02 利用者「Noesis への同期と検索、横断検索などもお願いします」。共通の約束は doc-schema-20261202.md（文書の meta の形）。 守ること: - 送るのは公開かつ AI 利用可のものだけ。案件（区分が公開でない）・アイデア・コレクションが公開でないもの・購入した規格・判定が公開でない規格は読まない・送らない。 - 規格の分野は protection.is_protected_doc が常に守る側のまま。米国政府の公開規格（FAA・DoD 配布区分 A）だけが is_public_us_gov_standard の厳しい例外で通る。 - meta（要約・課題・解決手段・適用範囲・請求項など）を Noesis の meta.controldeck.doc と abstract に運ぶ。大きすぎれば削って上限に入れる。冪等・差分だけ・元で消えたものの取り下げ（多すぎれば止める）。 - 横断検索は順位の RRF で合わせ、移した文書の重複を 1 件にし両方の札を付ける。守る資料が結果にあれば Noesis へ問わない。Noesis が落ちても手元の結果を返す。

- `test_standard_exception_is_strict_and_standard_protection_is_unchanged`
- `test_patents_only_public_unprotected_are_sent_with_schema_meta`
- `test_patent_meta_is_fitted_to_noesis_limit`
- `test_standards_only_us_gov_public_go_to_standards_public`
- `test_domain_guards_and_wrong_target`
- `test_sync_is_idempotent_and_retracts_only_ours`
- `test_retract_is_held_when_too_many`
- `test_run_all_records_state_and_missing_source_is_skipped`
- `test_noesis_search_returns_knowledge_documents_and_read` — noesis_search の doc 種類: 知識の分野の公開の文書を k:<分野>/<id> で返し、noesis_read で要約と項目を読める。公開でない・AI 利用不可の行は落とす。
- `test_doc_terms_split_long_japanese_for_noesis` — Noesis は空白で語に分けて引く。空白の無い長い日本語は、漢字・カタカナ・英数字の連なりに分けて渡す（短い語・番号はそのまま）。

### backend/tests/test_noesis_migrate.py

目的: 目的: ControlDeck の一般（公開）の知識を Noesis へ移す道具（app/knowledge/noesis_migrate.py・計画 N4）の試験。Noesis は模擬（hub_link.call を差し替える）で、本物の Noesis・本番の DB には触れない。 根拠: 2026-11-30 利用者の依頼（N4: 一般の公開の知識だけを Noesis の公開の分野へ。特許・規格・自分のアイデア・守る資料は読まない・移さない。冪等・再開・dry_run・元は書かない・件数と中身の指紋で照合）。 守ること: - 区分が公開でない・conversation・ai_use が allowed でない・守る資料（ControlDeck の protection の判定）は移さない。公開でない文書は中身を読まない。 - dry_run は書かない。再実行は同じ内容を送らない（目録の指紋で判定）。元の DB は読み取り専用で、変わらない。 - 埋め込みは全チャンクが指定のモデルと同じときだけ持ち込み、違えば作り直しの印。 - 中身の指紋の作りは Noesis（shardstore.doc_fingerprint）と同じ（固定値で縛る。Noesis 側の試験も同じ値）。 - 本番の Noesis（--linked）へは --confirm-production が無いと書かない。 機密版（2026-11-30 利用者の決定: 機密 298 件を Noesis の金庫へ。--sensitivity confidential）: - 機密だけを選ぶ（公開は読まない）。会話の添付も移し、会話の印を meta に残す。守る資料（ai_use が allowed でない・方針が protected）は移さず件数だけ。 - 金庫の分野へだけ書く（向きの取り違え・vault の範囲が無い・分野が無いは書かない）。Noesis が local_only に上げる区分でも冪等・照合が通る。purge は道具が入れた文書だけ消す。 - 金庫の文書が公開の検索・LLM の入口・vault の無い鍵に出ないことは Noesis 側の試験（tests/test_knowledge_shards.py）が縛る。

- `test_fingerprints_match_the_noesis_spec` — 指紋の作りは Noesis と同じ固定値（片方だけ変わったら両方の試験が落ちる）。
- `test_only_public_unprotected_documents_are_selected_and_source_is_untouched` — 公開・allowed・守る資料でない文書だけを選び、理由を数える。公開でない文書の中身は読まない。元の DB は読み取り専用で変わらない。
- `test_dry_run_writes_nothing_and_apply_is_idempotent_and_resumable` — dry_run は書かない・apply は 3 件・再実行は送らない（同じ指紋）・欠けた分だけ続きから送る。
- `test_verify_reports_ok_missing_and_mismatch` — 照合: 全部入れば ok・全体の指紋が一致。欠け・中身の違いを検出する。
- `test_copy_public_copies_only_public_rows` — 写し（検証用）は公開の行だけ。会話・機密・守る資料の文字列は写しのどこにも無い。
- `test_production_requires_confirmation_and_unreachable_stops` — 本番（--linked）へは --confirm-production が無いと書かない。届かないときは 3 回で中断する。
- `test_ident_survives_noesis_normalization` — Noesis の入口は識別子の中の URL・DOI・arXiv を別の形へ正規化する（実データで 4 件が衝突した）。符号化した識別子は正規化で変わらない。
- `test_confidential_selection_takes_chat_attachments_and_skips_protected` — 機密だけを選ぶ（公開は読まない）。会話の添付（collection chat-*）は移す。守る資料（ai_use が allowed でない・方針が protected）は移さず件数だけ数える。会話の印が meta に残る。
- `test_confidential_apply_writes_only_to_vault_idempotent_and_verifies` — 金庫へ書く（include_vault つき）。再実行は送らない・欠けた分だけ続きから・照合は全体の指紋まで一致。Noesis が local_only に上げる区分でも「同じ」と判定する。
- `test_direction_and_scope_guards` — 向きの取り違えを断る: 機密を公開の分野へ・公開を金庫へは書かない。連携の鍵に vault が無ければ（403）理由つきで断る。分野が無い・向きが違う分野も書かない。
- `test_copy_confidential_copies_only_selected_rows` — 機密の写し（検証用）は選んだ機密の行だけ。公開・守る資料・ai_use が allowed でない文書の文字列は写しのどこにも無い。
- `test_purge_removes_only_migrated_documents_and_can_be_rerun` — 戻し方: purge はこの道具が入れた文書（controldeck:）だけを金庫の分野から消す。手で入れた文書は残り、元の DB は変わらず、消したあと移行をやり直せる。本番（--linked）は --confirm-production が要る。

### backend/tests/test_noesis_replica.py

目的: 目的: Noesis の知識の「PC の写し」（app/knowledge/noesis_replica.py・計画 N3）の試験。Noesis との通信（hub_link.call）は模擬で、本物の Noesis には触れない。 根拠: 2026-11-30 利用者「推論 PC は LLM 利用のためメモリや SSD 容量は基本使わず、データは QNAP に置きたい。ただし二重管理のため、PC にもデータを保管する 選択肢を ON/OFF で切り替えられたり、よく使うデータベースを選択して保管できるように」（docs/PLAN-integrated-knowledge.md 1.6.2）。 守ること: - 既定は切で、何も写さず Noesis へも問い合わせない。選んだ分野だけ追いつく。 - reset（Noesis の作り直し）で取り直し、削除は墓標で消す。1 ページごとに cursor を保存する。 - 大きさの上限を超えたら、使っていない分野から外す（LRU）。N 日使わない分野も外す。 - 守る資料（金庫）は、選ぶまで写さない・確認が要る・連携の鍵に vault が無ければ選べない・写しは暗号化・読めるのはローカル LLM の道だけ。 - 切にすると写しが消える（確認つき）。

- `test_default_off_writes_nothing`
- `test_only_selected_shards_catch_up`
- `test_cursor_saved_per_page_and_resumes`
- `test_tombstone_deletes_and_idempotent`
- `test_reset_refetches_from_scratch`
- `test_over_limit_evicts_least_recently_used`
- `test_unused_days_evicts`
- `test_vault_not_copied_until_selected_and_needs_confirmation`
- `test_vault_needs_link_vault_permission`
- `test_vault_replica_is_encrypted_and_local_llm_only`
- `test_turn_off_deletes_replica_with_confirmation`
- `test_hub_down_keeps_replica_readable`
- `test_status_exposes_per_shard_health`

### backend/tests/test_noesis_tools.py

目的: 目的: AI アシスタントが Noesis を使う道具 3 本（noesis_search・noesis_read・noesis_changes。app/knowledge/noesis_tools.py）と、 その物差し（noesis_tools_eval.py・問い 30 件 tests/data/noesis_tools_eval.json）の試験。ハブは偽物（hub_link.call を差し替える。本物・インターネットへは出ない）。 根拠: 2026-12-01 調査（~/ControlDeck-評価/2026-12-01-Noesis活用と足りない機能の調査.md 案 A・H）。旧 news_knowledge は記事の id・URL・本文を返さず続きを掘れなかったので、 見つける・開く・変化を見る の 3 本に吸収した（旧道具は消えている）。守ること: - 3 本とも公開の区分だけ（confidential:false で呼び、行ごとに区分と protection を検査）。見張りの一覧（thing 無しの /watch/changes・/watch）・調査の記録は引かない。 - ref は d（記事）・t（物）・e（出来事）。形が違う・無い・入力の誤りは例外でなく is_error＋fix（直せる文）で返す（橋が HTTP エラーを握りつぶすため）。 - 吸収した旧道具が MCP の一覧・呼び出しに残らない。物差しは LLM 無しで、問いは公開の話題だけ（守る資料を入れない）。

- `test_three_tools_defined_and_old_one_is_gone`
- `test_search_rows_have_refs_and_are_public_only`
- `test_search_limits_and_fixable_errors`
- `test_read_ref_shapes_and_errors`
- `test_read_article_thing_event`
- `test_read_article_id_comes_from_search_not_the_d_number`
- `test_read_not_found_and_non_public_are_fixable_errors`
- `test_changes_always_names_a_thing_and_never_lists_the_watch`
- `test_changes_returns_conflicts_as_count_plus_at_most_5_lines` — 目的: 食い違い（同じ物・同じ指標で出どころの違う文書が別の値）を、件数＋最大 5 行で返す。変化と同じ道具（view で絞る）。どちらが正しいかは言わない。
- `test_hub_failures_and_not_linked_become_error_results`
- `test_protected_rows_never_pass`
- `test_mcp_dispatch_runs_the_tools_and_requires_permission`
- `test_eval_questions_are_public_and_well_formed`
- `test_eval_judge_and_aggregate`
- `test_eval_runs_on_fake_hub_without_listing_the_watch`
- `test_eval_s2_questions_conflict_needs_both_values_and_fake_hub_runs` — 目的: 段 2 の問い 10 件（食い違い 5・変化 5）。食い違いは「両方の値が結果に出る」ときだけ届き（片方では届かない）。偽のハブで段 1（view=changes）は食い違いに届かず、段 2（view=all）は届く。
- `test_changes_picks_the_exact_named_thing_not_a_short_name_in_the_query` — 目的: 物の名前で引くとき、名前が一致する物を先に選ぶ。「Pixel Watch 5」を問うと問いの中の短い名前「Pixel」が先に当たり、別の物の変化・食い違いを返していた（2026-12-02 実測）。
- `test_eval_baseline_is_recorded`
- `test_read_article_returns_translation_first_and_pages_the_body` — 目的: noesis_read は日本語の訳があれば訳文を返し（lang=ja 既定）、原文は lang=orig。長い本文は offset で続きを読める（next_offset）。
- `test_doc_rows_interleave_shards_so_later_shards_are_not_cut`

### backend/tests/test_noesis_watch.py

目的: 目的: Noesis の見張りの変化・食い違いを 1 日 1 回、件数だけの 1 行で ControlDeck の通知へ知らせる仕事（knowledge/noesis_watch）の試験。外へ通信しない・LLM は呼ばない。 ①新しい項目だけ数える（同じ項目は 2 度目は 0＝通知しない）②1 日 1 回（同じ日は due でない・07 時前も出ない）③通知の文に物の名前を載せない（名前は手元の状態ファイルだけ） ④見張りの一覧を引くのはここだけ・読む API の GET だけ・confidential=false・非公開の物は落とす ⑤古いハブ（食い違いの API が無い）でも変化は知らせる ⑥状態を読む API は管理権限 根拠: 調査 2026-12-01 案 B・案 H（見張りの一覧と好みはローカルだけ・クラウドへ出さない）・AGENTS.md「守るデータ」。

- `test_notifies_one_line_with_counts_only_and_never_the_names`
- `test_same_items_are_not_notified_twice_but_new_ones_are`
- `test_once_a_day_after_7am_and_state_survives`
- `test_old_hub_without_conflicts_api_still_reports_changes`
- `test_not_linked_or_empty_watch_does_nothing`
- `test_module_uses_no_llm_and_no_cloud_path` — 守る資料: 見張りの一覧を扱うこのモジュールは、LLM・ゲートウェイ・外部の送信の部品を import しない（通知の入口 alerts.events と、ハブの読み hub_route だけ）。
- `test_watch_digest_api_needs_manage_permission`

### backend/tests/test_notify_events.py

目的: 通知の入口（種類の有効・無効・お休みモード）と、各検出の所からの呼び出し。 目的: - 種類を切った人には送らない。既定（chat_done は無効）どおりに動く。 - お休みモード（既定 22:00〜07:00）の間は送らない。日またぎ・境界（22:00 は休み、07:00 は送る）・無効・開始=終了。 - 緊急の監視の警報（urgent）は、お休み中でも「緊急は送る」を有効にしたときだけ送る（既定は無効）。 - 設定の API は本人の分だけ読み書きできる（他人の行に触れない）。不正な種類・時刻は 422。 - 会話の回の終わり（コード開発・質問待ち・失敗・調査・長い会話）と、起動時の中断・待ちの通知が入口へ届く。 - 秘密の会話は、題も要約も載せない。要約にパス・鍵・URL を載せない。 - 実際の Web Push は外へ送らない（webpush.send_in_background / send_to を差し替える）。 根拠: 2026-11-23 利用者の依頼（お休みモード・通知の種類の拡充）。Push は Apple・Google の push service を通るため、秘密を載せない。

- `test_disabled_kind_is_not_sent_and_defaults_apply`
- `test_quiet_hours_cross_midnight_and_boundaries`
- `test_quiet_hours_custom_same_day_range_and_off`
- `test_urgent_alert_passes_quiet_hours_only_when_allowed`
- `test_cooldown_sends_same_tag_once`
- `test_settings_api_is_own_only_and_validates`
- `test_turn_end_calls_entry_with_kind_and_conversation_url`
- `test_plain_chat_is_silent_by_default_and_only_when_long`
- `test_canceled_turn_is_not_announced`
- `test_secret_conversation_and_summary_carry_no_content`
- `test_waiting_and_startup_interruption_notify`
- `test_other_detection_points_go_through_entry`

### backend/tests/test_ocw_push.py

目的: 大学の公開講座（TU Delft OCW）の写し→ Noesis の送り込み（app/simbench/ocw_push・ocw_cli・ocw_order.yaml）の試験。 目的: S3（docs/PLAN-sim-knowledge.md「S3 の道具」）の道具が、(1) 順番の表が 3 段で重複なく写しと合うこと、(2) ident が同じ入力から常に同じで Noesis の形に通ること、 (3) 文字の取れない PDF を送らず数えること、(4) dry-run が通信しないこと、(5) policy が public・local_only で、判定が違えば 1 件も送らないこと、 (6) ai_use=local_only の文書がクラウドの LLM へ出る道（Noesis の検索の道具・横断検索の候補・dev_context）を通らないこと、を守る。 根拠: 2026-12-12 利用者「家の中だけで使い、クラウドの LLM へ出さない」。ident が揺れると毎回「更新」になり、local_only の印が落ちると CC BY-NC-SA の講義が外へ出る。 外へ出ない: 写しは tmp に作った小さな物か、あれば本物の写しの meta だけを読む。hub_link.call を偽物に差し替える。

- `test_order_table_has_two_tiers_without_duplicates_and_third_is_the_rest`
- `test_order_table_matches_the_real_copy`
- `test_ident_is_stable_and_accepted_by_noesis_shape`
- `test_readable_title`
- `test_build_course_shape_no_text_and_exceptions`
- `test_pages_to_chunks_prefers_page_boundaries`
- `test_clean_text_symbol_font_and_ligatures`
- `test_dry_run_sends_nothing_and_push_is_idempotent`
- `test_policy_is_public_local_only_and_a_wrong_decision_sends_nothing`
- `test_cli_plan_and_unknown_course`
- `test_local_only_docs_never_reach_cloud_facing_search_paths`
- `test_local_only_lectures_reach_only_the_home_consumers`
- `test_unified_search_passes_the_consumer_to_noesis_and_keys_the_late_cache_by_it`
- `test_mit_ident_title_meta_and_no_person_names`
- `test_mit_dedup_no_text_and_excluded_files`
- `test_mit_course_without_cc_is_skipped_and_counted`
- `test_mit_order_by_department_then_newest_year`
- `test_mit_dry_run_sends_nothing_and_cli_source`
- `test_cc_license_name`
- `test_ocr_off_is_same_as_before_and_on_sends_ocr_body_with_meta`
- `test_ocr_resumes_from_saved_pages_and_max_docs_stops`
- `test_ocr_page_limit_and_vlm_unavailable`
- `test_known_documents_are_skipped_without_extracting_and_full_rereads`
- `test_known_ignores_other_source_and_plan_reports_skipped`
- `test_ocr_goes_only_to_documents_not_in_the_manifest`
- `test_cpu_ocr_never_calls_the_gpu_vlm_and_starts_and_stops_per_run`
- `test_cpu_ocr_command_hides_gpu_and_fails_closed`
- `test_cpu_ocr_cli_flag_reaches_options`

### backend/tests/test_offline_research.py

目的: 秘密の会話（一方通行）の外部への調査・外部の LLM を、通信の直前・送信の前で止める。 目的: 会話ごとの「この会話は秘密」（解除できない）が付いた会話の中で、外部への調査（Web 検索・ページ取得・学術/特許/市場/GitHub・ Deep Research）が **通信の前に** ExternalResearchBlocked で止まること、外部のモデルを選んでいてもローカルで答えること、 OpenCode へは流さないこと、途中で押すと動いている生成が止まること。秘密でない会話・会話の外（特許の公報の取得・Workflow）は止めないこと。 根拠: 利用者の決定（2026-11-21）「AI に利用を制限させるのではなく、根本的につながらないようにする」「途中から秘密の話をしたくなって 押すことはよくある。一度押した会話の文脈には秘密が入っているので、解除して外部へ調査に出られてはいけない」。 httpx・ネットワークバックエンドは記録用に差し替え、実際の外部へは通信しない。

- `test_scope_only_blocks_inside_and_resets`
- `test_egress_blocked_before_resolving_or_connecting`
- `test_node_web_search_blocked_before_any_http`
- `test_external_search_every_source_blocked_before_http`
- `test_external_search_outside_scope_still_works` — 特許の公報の取得など、会話の外は止めない。
- `test_github_inspection_blocked`
- `test_deep_research_uses_only_local_sources_in_secret_conversation`
- `test_deep_research_default_sources_in_normal_conversation`
- `test_confidential_is_one_way_audited_and_can_start_secret`
- `test_fork_of_secret_conversation_stays_secret`
- `test_local_target_replaces_cloud_with_local_default_or_refuses`
- `test_confidential_mark_only_when_request_supports_it`
- `test_chat_auto_mode_web_search_tool_only_in_normal_conversation`
- `test_chat_job_in_secret_conversation_runs_inside_scope` — 会話の実行の入口がスコープを立てる（中の外部への通信は通信の前に止まる）。抜けたら戻る。
- `test_chat_web_mode_becomes_plain_chat_in_secret_conversation` — 明示の「Web」「学術」でも、秘密の会話は検索をせず普通の会話にして、止めていることを示す。
- `test_send_in_secret_conversation_uses_local_model_and_refuses_opencode`
- `test_pressing_midway_cancels_running_generation`
- `test_only_papers_selected_stays_only_papers` — 学術だけを選んだ調べに、選んでいない Web を足さない（前の版の画面が送る余分な鍵があっても、断らずに同じ結果）。
- `test_locked_deep_research_with_only_papers_selected_stays_local` — 秘密の会話では、学術だけを選んでいても、外へ出ずに手元の資料だけを調べる。

### backend/tests/test_opencode_box_git_worktree.py

目的: 箱の OpenCode から、git の worktree（Nexarch のチームの担い手の作業場所）で git と依頼の全文が見える、の試験。 目的: 担い手の worktree の `.git` が指す `<repo>/.git/worktrees/<名前>` と、チームの `.nexarch/` を箱につなぐ。 本体の `.git` は読み取り専用で、書けるのはその worktree の分だけ。`.git` が本体の外を指していたらつながない。 根拠: 2026-11-28 本番の AI チームで、担い手から「箱の中で brief・git・venv が見えなかった」と報告があった。 本体の `.git/config` を書けると、ホストの git の filter などからコードが走るので、読み取り専用にする。 既存の試験（test_opencode_*）は worktree を扱っていない（docs/test-catalog.md で確認）。

- `test_worktree_inside_repo_gets_its_git_and_brief`
- `test_plain_repo_and_outside_pointers_get_nothing`
- `test_launch_mounts_git_readonly_and_worktree_writable`
- `test_worktree_gets_repo_dependencies_as_overlays_only_from_repo` — worktree の担い手に、本体の node_modules・.venv を overlay で見せる。元はホストが決めた本体の実体だけで、

### backend/tests/test_opencode_chat_server.py

目的: AI アシスタントの OpenCode（opencode serve の API）: 権限プラグイン・設定・1 回分の対話・許可の返答。

- `test_permission_plugin_auto_allows_safe_work_and_asks_for_danger`
- `test_permission_plugin_asks_for_every_command_outside_the_box` — 箱の外（host）では境界が無いので、Auto でもコマンドは確認（編集は自動のまま）。
- `test_permission_plugin_falls_back_to_ask_when_the_mode_file_is_unreadable`
- `test_chat_server_config_asks_before_the_deny_list_and_loads_the_plugin`
- `test_container_argv_passes_secrets_by_env_file_not_argv`
- `test_permission_mode_setting_is_validated`
- `test_run_turn_streams_text_tools_and_permissions`
- `test_run_turn_reports_failure_and_interrupts_when_cancelled`
- `test_mode_file_and_idle_reaping`
- `test_idle_reap_loop_stops_idle_servers_without_a_new_chat` — 最後に使ったサーバーも止める。前は次の会話を始めたとき（ensure）にだけ止めていたので、
- `test_code_mode_records_tools_and_permissions_and_answers_them`
- `test_permission_mode_api_saves_and_applies_to_running_servers`
- `test_run_turn_token_counts_follow_delta_text_length` — 目的: 進捗の gen_tokens・tok_per_sec が delta の「回数」ではなく文字数の見積もりに従うことを守る。
- `test_run_turn_corrects_token_total_with_step_usage` — 目的: step の完了イベントに使用量（tokens.output・reasoning）があるとき、見積もりの合計を実測で
- `test_run_turn_reports_context_usage_from_step_events` — 目的: OpenCode の会話でも進捗にコンテキストの使用量（prompt_tokens・context_max）が乗ることを守る。
- `test_run_turn_uses_the_context_max_the_caller_passes` — 目的: チェーンでモデルを切り替えた後、呼び出し元（chat_persist）が渡した窓の大きさが使われること。
- `test_run_turn_passes_child_permissions_and_survives_a_reconnect`
- `test_running_servers_are_not_reaped`
- `test_code_mode_rejects_a_second_message_while_working_and_never_stays_generating`
- `test_japanese_project_directory_is_sent_url_encoded` — 日本語のプロジェクト名でも、ヘッダーを送れる（ASCII だけ）。OpenCode は decodeURIComponent で戻す。
- `test_plan_agent_changes_nothing_even_in_auto_mode` — プラン（plan エージェント）では何も変えない。2026-11-18 利用者「プランの際はビルドモードではないことが明確に」。
- `test_run_turn_switches_to_the_plan_agent`
- `test_switch_agent_is_checked_by_reading_the_session_back` — v2 は知らない名前でも 204 を返す（実測）。読み直して切り替わっていなければ止める（レビュー指摘）。
- `test_run_turn_waits_for_a_background_subagent_and_keeps_the_follow_up` — 裏のレビュー: 親のターンが一度終わっても聞き続け、子が終わった後の親の続き（結果）を受け取る（2026-11-18 本番）。
- `test_a_retry_says_why` — 目的: OpenCode がやり直しを待つ間、その理由を待ちの行に出す。
- `test_the_follow_up_window_starts_when_the_parent_turn_ends` — 子が先に終わり親がその後も動いていても、親の終わりから続きを待つ（レビュー指摘）。
- `test_a_failed_parent_stops_background_children`
- `test_switching_agent_also_switches_the_session_model_to_the_role` — 役割ごとのモデル: プランへ切り替えたら計画のモデル、ビルドへ戻したら開発のモデルへ、セッションのモデルも切り替える。
- `test_child_activity_is_stamped_on_the_running_task_row_at_most_every_ten_seconds` — 目的: 裏の子エージェントが動いている印（最後に動いた時刻）を道具の行に載せ、送りすぎない。
- `test_a_subagent_row_gets_the_role_model_and_the_childs_last_activity` — 目的: task の道具の行に、係のモデル（設定の agents.<係>.model）と子の最後に動いた時刻が付く。
- `test_background_subagent_row_never_flips_to_completed_and_never_loses_last_active` — 目的: 裏で動く子の task の行は、親の部分が成功で返っても一度も completed を流さず（running のまま）、
- `test_child_activity_never_moves_last_active_backwards` — 目的: 古い時刻で last_active_at を戻さない。根拠: 同上（2026-12-19）。
- `test_stale_server_is_rebuilt_only_when_idle` — 目的: 本体が更新された後の古い会話の OpenCode のサーバーは、生成中の回が無ければ次の回の始めに作り直す
- `test_stale_server_with_active_turn_or_recent_use_is_not_rebuilt` — 目的: 回の途中（_active）・使った直後の古い版のサーバーは、版の違いだけでは作り直さない。
- `test_sync_subagent_tools_text_and_todos_land_in_the_parent_task_child` — 目的: 親を待たせる子（同期の Task）の道具・文章・todo が、親の Task の行の child に入る。孫は 1 行。
- `test_background_subagent_child_is_bound_by_the_result_and_survives_to_the_end` — 目的: 裏で動く子の動きも同じ child に入り、子が終わるまで Task の行は running のまま、終わると steps も閉じる。
- `test_background_child_without_session_created_still_shows_its_steps` — 目的: 裏で動く子の session.created を受けていなくても、結果に書かれた子の ID で行に結び、子の道具が child に入る。
- `test_child_updates_are_throttled_to_about_once_a_second` — 目的: 子の文章は文字ごとに届くが、画面へ流すのは 1 秒に 1 回程度にまとめる（会話の meta・通信を膨らませない）。
- `test_child_track_limits_redaction_and_dropped_count` — 目的: steps は最後の 30 件（古い分は steps_dropped に数だけ）・文章は 400 字・todo は 20 件・題は 120 字・
- `test_unmatched_child_session_is_ignored_and_grandchild_does_not_take_a_task_row` — 目的: 親の Task が無い子・孫のイベントで落ちず、別の Task の行を取り違えない。根拠: 同上。

### backend/tests/test_opencode_chat_timeline.py

目的: AI アシスタントの OpenCode: 思考・道具・本文を届いた順に記録する／作業フォルダを会話で続ける／箱ごとの /tmp。 目的: 2026-11-18 利用者の依頼。 - 「思考が全部 1 つの窓に入っている。Bash などの操作の前後で分かれるはず」→ 届いた順の並び（timeline）を記録する （思考・本文は文字の位置、道具は ID）。画面はそれで思考を道具の前後に分けて出す - 「AI アシスタントを開き直すと作業フォルダの設定が外れる」→ 指定が空なら、その会話で最後に OpenCode が 動いたプロジェクトで続ける - 「proto1〜3 が Project Lab に無い」→ 箱の /tmp は全部の箱で共有されていた。プロジェクトごとに別の、 箱の外に残る場所へつなぐ

- `test_thinking_tools_and_text_are_recorded_in_arrival_order`
- `test_subagent_child_is_saved_with_the_task_row_and_not_rolled_back` — 目的: 子エージェントの child（steps・text・todos）が会話の meta.tools に保存され、再読み込みで同じ形で返る。
- `test_changing_the_project_starts_a_new_session_and_hands_over` — 2026-11-18 本番: mokei を選んでも conv のセッションのまま、箱の中の空の conv で作業していた。
- `test_the_chosen_mode_is_kept_on_the_sent_message` — 別の端末や開き直しでも、機能の固定を送った発言から戻せる。
- `test_changes_are_recorded_and_the_latest_turn_can_be_reverted` — 回答ごとの変更・差分・取り消し。取り消せるのは最新の回だけ。
- `test_a_queued_request_can_be_told_to_the_running_turn` — 送信待ちを作業中の OpenCode へ伝えると、回答の並びに残り、送信待ちから消える。
- `test_the_action_list_records_when_it_was_updated_and_the_request_asks_for_updates` — 本番: 91 回の操作の間 todowrite が 1 回だけで、1 番目が作業中のままに見えた。
- `test_timeline_offsets_use_the_browsers_character_positions` — 絵文字の前後で本文の位置がずれない（画面は UTF-16 で切り出す）。
- `test_an_empty_project_continues_in_the_conversations_last_project`
- `test_a_deleted_last_project_is_not_reopened`
- `test_each_project_box_gets_its_own_tmp_that_outlives_the_box`
- `test_other_projects_are_hidden_inside_a_project_box` — 箱の中で CodeDEV を空の場所で覆い、このプロジェクトだけをつなぐ。前に開いた別のプロジェクトの
- `test_deleting_a_project_removes_its_box_tmp`
- `test_selftest_checks_the_project_box_isolation` — 箱の /tmp が専用で、CodeDEV が覆われているかを自己診断で確かめる（同じことが起きたら気付けるように）。
- `test_plan_is_passed_to_opencode_and_recorded_on_the_answer` — プランで送ると、OpenCode に plan のエージェントで渡り、回答に印が残る（画面が「プラン」と出す）。
- `test_a_conversation_is_titled_when_it_starts_and_todos_keep_their_times`
- `test_chat_after_opencode_is_told_it_has_no_tools_and_tool_text_is_reported` — OpenCode の後のチャットには道具が無いと伝える。文字だけの呼び出しは自己診断で分かる（2026-11-18 本番）。
- `test_attached_images_are_given_to_opencode_when_its_model_reads_images` — AI アシスタントで添付した画像を、OpenCode の発言に data: の URI で付ける（OpenCode が画像を読めるモデルへ渡す）。
- `test_image_reading_is_judged_like_the_models_tab` — 画像を読めるかは Models の表示と同じ: llama.cpp は mmproj、Strata は vision が off でない、Radiance は常に、Maya は vision。
- `test_telling_is_refused_while_opencode_waits_for_an_answer_to_its_question` — 目的: 質問の答え待ちの回へ「途中で伝える」を送っても、止まったままにならない（利用者に理由を返す）。
- `test_the_chat_server_denies_the_question_tool` — 目的: AI アシスタントの OpenCode は question の道具を使えない（答える欄が無く、実行が止まるため。上の根拠）。

### backend/tests/test_opencode_child_models.py

目的: 子エージェントのモデルと同時数（child_models・権限プラグインの上限・設定の保存）。 目的: 同時 1 のモデルを親と裏の子が取り合って先頭の再利用が 0 になる問題（2026-12-20 本番）を、 (1) 子を別の機械のモデルへ回せること、(2) 同じモデルへ流す子をスロット数までにすること、で防ぐ。 根拠: docs/ISSUES.md「子エージェントがモデルのスロットを取り合う」。

- `test_parent_mode_keeps_child_on_parent_model`
- `test_specified_model_used_when_up`
- `test_specified_model_down_falls_back_to_parent_by_default`
- `test_specified_model_down_can_wait`
- `test_auto_goes_to_other_model_only_when_parent_has_one_slot`
- `test_auto_skips_down_candidates_then_runs_one_at_a_time`
- `test_confidential_never_picks_external_machine`
- `test_without_key_any_destination_can_be_specified`
- `test_auto_never_uses_paid_destinations_unless_the_user_listed_them`
- `test_choices_label_each_destination_with_tier_and_cost`
- `test_external_child_gets_no_protected_material_through_opencode_tools` — OpenCode から ControlDeck の知識の道具を呼ぶ側は、子のモデルが手元でも外でも常に cloud（外部）として関所へ渡る。
- `test_child_models_judges_nothing_itself` — 区分の判定は caller_tier の 1 か所。child_models に cloud/手元の判定を書かない（tier の比較だけ）。
- `test_apply_to_roles_respects_explicit_roles`
- `test_limits_group_agents_by_model`
- `test_shared_limit_follows_parallel_slots`
- `test_plugin_denies_second_child_on_one_slot_model_but_not_on_other_machine`
- `test_plugin_has_no_limit_without_state`
- `test_waiting_state_reports_queue`

### backend/tests/test_opencode_confidential_boundary.py

目的: 秘密の会話と OpenCode の境界を合成データだけで確かめる。 目的: 既存サーバーの再利用・キュー・許可・再開でも、最新の機密状態と所有者を照合し、新しい本文を送らない。 根拠: 利用者はローカル処理が保証できる場合だけ許可。既存 OpenCode は未隔離。本番への問い合わせをせず拒否を確認する。 評価: HTTP 409/404、サーバーとキューへの送信ゼロ、明示拒否だけ送る。 対象: file:backend/app/integrations/opencode/chat_server.py, file:backend/app/workflows/chat_persist.py, file:backend/app/workflows/chat_queue.py

- `test_unsupported_network_rejected_before_existing_server_lookup`
- `test_confidential_ensure_checks_before_workspace_lookup`
- `test_secret_transport_never_creates_http_client`
- `test_transition_after_server_lookup_denies_approval_but_permits_rejection`
- `test_permission_foreign_db_owner_or_foreign_server_never_replies`
- `test_confidential_auxiliary_routes_do_not_restart_or_send_existing_queue`
- `test_durable_lock_during_turn_preparation_prevents_prompt`
- `test_pdf_explicit_ids_only_and_no_cross_conversation_copy`
- `test_lock_during_render_discards_staging_without_copying`
- `test_research_stops_at_actual_egress_if_conversation_became_secret`
- `test_preflight_receives_only_selected_names_never_pdf_text`
- `test_ordinary_chat_does_not_inject_unselected_rag`
- `test_queue_dispatch_does_not_reactivate_unselected_rag`
- `test_preflight_late_lock_is_checked_at_actual_model_transport`
- `test_automatic_opencode_final_prompt_contains_no_tool_or_older_text`
- `test_verified_knowledge_second_prompt_excludes_unbound_conversations`
- `test_text_upload_has_conversation_local_id_and_only_explicit_ids_read`
- `test_direct_auto_rechecks_after_name_preparation`
- `test_deep_keeps_shared_knowledge_and_requires_explicit_conversation_rag`
- `test_preparation_failure_terminalizes_only_owned_job_row`
- `test_deep_final_model_prompt_does_not_receive_implicit_conversation_rag`
- `test_deep_queue_does_not_merge_different_one_shot_history_consent`

### backend/tests/test_opencode_dev_tools.py

目的: OpenCode の作業の道具（画面の検査は control_deck.ui_check。旧 ui-verifier は 2026-12-20 に廃止）と、作業の結果（control_deck.report）。 計画: docs/PLAN-opencode-dev-environment.md 第 1 段階。

- `test_mcp_entry_reads_the_package_bin`
- `test_mcp_entry_refuses_a_bin_outside_the_package`
- `test_code_mode_primer_and_tool_descriptions_give_return_shape_hints` — 目的: Code Mode の LLM が返り値の形を推測して書き損じないよう、primer に形の読み方を、よく使う道具の説明に主な鍵を 1 行で書く。
- `test_report_takes_its_screenshots_with_it`
- `test_reports_are_private_to_their_owner`
- `test_screenshot_names_cannot_escape`
- `test_report_tool_is_offered_and_saves`
- `test_research_stays_local_unless_allowed`
- `test_research_project_must_be_inside_codedev`
- `test_research_tool_runs_deep_research_and_keeps_a_report`
- `test_research_tool_can_be_turned_off`
- `test_team_worker_research_respects_team_settings` — 目的: Nexarch のチームの担い手の精密調査（control_deck.research）が、チームの設定に従うこと。
- `test_context7_is_off_until_turned_on`
- `test_reviewer_cannot_edit_and_gets_ast_grep`
- `test_github_cli_only_when_allowed` — 目的: gh の設定は host 実行で許したときだけ。箱では設定が True でも渡さない（監査 2・2026-11-29）。
- `test_box_launch_has_no_github_credentials` — 目的: 箱の podman 引数に gh の設定・token の環境変数が出ない。根拠: 監査 2。
- `test_gh_token_and_destructive_commands_are_denied`
- `test_opencode_runs_in_a_project_box`
- `test_host_mode_and_missing_podman_fall_back`
- `test_isolation_setting_is_validated`
- `test_ui_verifier_is_retired` — 目的: 廃止した子エージェント ui-verifier（Playwright MCP を子に載せる）が、設定に値が残っていても再び載らないこと。

### backend/tests/test_opencode_feature.py

目的: 目的: OpenCode 機能（v2 の導入・更新・設定・権限）が、有効化の条件と実行時設定を守ること。 評価: 既定は無効で、無効なら router もノードも無い。管理の導入は専用 prefix で自動では有効にしない。更新は最新を入れ前の版を返し、外部のみの導入は拒否。v1 と OMo は無い。実行時設定は窓の宣言・画像送信・生成物の置き場・compaction・Strata の ctx 制限を反映し、project の symlink 脱出を拒否する。 対象: feature:opencode, feature:features-registry, file:backend/app/integrations/opencode

- `test_feature_default_is_disabled_and_external_uninstall_is_preserved`
- `test_managed_install_uses_private_prefix_and_does_not_enable`
- `test_update_installs_latest_and_reports_previous_version`
- `test_update_rejects_external_only_install`
- `test_update_job_endpoint_requires_managed_install`
- `test_disabled_feature_has_no_router_or_workflow_node`
- `test_switching_the_feature_works_without_a_restart` — 目的: 機能を画面で「有効」「無効」にしたら、AONEXIS を起動し直さずに、その場で口とノードが付け外しされること。
- `test_opencode_provider_builds_array_argv_and_parses_json`
- `test_opencode_provider_stops_transient_unit_when_cancelled`
- `test_project_symlink_escape_is_rejected`
- `test_runtime_config_lets_opencode_send_images_and_roam_codedev` — VLM を載せていても宣言が無いと画像は送られない。CodeDEV は毎回聞かない。
- `test_addon_assets_are_readable_without_asking_every_time` — 生成物の置き場は開ける。閉じていると生成のたびに確認が入る。
- `test_runtime_config_declares_the_window_even_for_the_auto_model` — 窓を宣言しないと、先回りの自動圧縮が一度も動かない。
- `test_v2_installs_into_its_own_prefix`
- `test_opencode_v1_and_omo_are_gone` — v1（opencode-ai）と v1 専用の OMo は撤去した。v2 だけが残る。
- `test_v2_runtime_config_uses_v2_schema_and_xdg_config_home`
- `test_v2_run_argv_drops_dir_and_adds_standalone`
- `test_active_binary_refuses_when_v2_is_disabled`
- `test_v2_error_event_is_reported`
- `test_v2_caps_tool_output_against_the_window_and_formats_after_edits`
- `test_v2_tui_settings_survive_across_sessions` — keybind を変えても次の起動で消えない（config directory は毎回作り替えられる）。
- `test_strata_context_limits_reach_opencode`
- `test_v2_project_environment_overrides_stale_systemd_pwd`
- `test_opencode_compaction_follows_the_shared_setting` — 圧縮を切ると発火点を宣言しない（窓 - 返答）。auto も false になる。

### backend/tests/test_opencode_oneshot.py

目的: OpenCode の 1 回だけの実行を、箱に割り当てられた番号の窓口で動かす（integrations/opencode/oneshot.py）。 目的: つなげる番号が決まっている箱（Mac）でも `opencode run` が動くこと。 評価: 偽の opencode が受けた引数と、終了コード・合図・割り当てが無いときのふるまいを見る。 対象: oneshot.py と provider._run_argv。 根拠: 2026-12-27 の実機（2.6.7）。`run --standalone` は毎回ちがう番号を使い、箱の決まりに断られて EPERM で終わった。

- `test_runs_against_its_own_server_on_the_given_port`
- `test_without_a_given_port_it_runs_as_before`
- `test_stopping_it_stops_the_server_too`
- `test_a_server_that_dies_is_reported`
- `test_only_the_shared_loopback_box_uses_it`

### backend/tests/test_opencode_recovery.py

目的: Surviving agent observation and explicit, owner-scoped cancellation.

- `test_restart_survivor_is_observed_without_stop_or_db_rewrite`
- `test_missing_result_and_unknown_state_are_never_success`
- `test_unavailable_systemctl_is_unknown_without_stop`
- `test_only_eligible_saved_jobs_are_observed`
- `test_explicit_cancel_stops_only_owned_unit_and_records_audit`
- `test_unconfirmed_stop_is_not_recorded_as_canceled`
- `test_foreign_job_is_rejected_before_any_systemctl`
- `test_stream_observes_unit_exit_without_db_revision`
- `test_read_only_role_cannot_stop_survivor`
- `test_query_timeout_reaps_only_systemctl_client`

### backend/tests/test_opencode_review_policy.py

目的: OpenCode の自動レビューの条件（reviewer は条件付き・同時 1 では子を起こさない）と、裏の子の待ち上限。 目的: - 呼ぶ条件: 差分が大きいとき（目安 200 行超。provider.REVIEW_DIFF_LINES と auto-review.md の数字が同じ）と、認証・権限・データの移行・ 削除・秘密に触れる変更のときだけ。それ以外は親が git diff を自分で読む。再レビューは前回の major 以上を直した差分だけ・1 回まで・ minor/info だけなら再レビューしない（指示の文面）。 - 親のモデルが同時 1 で、子のモデルの設定が別のモデルを指していないときは、reviewer を子で起こさず（agent を登録しない）、親が自分で読む指示にする。 別のモデルへ回せる（child_mode・役割で最終検証を別に選ぶ・同時 2 以上）なら今までどおり reviewer を使う。権限プラグインの上限と食い違わない。 - Superpowers の子を並べる skill（subagent-driven-development・dispatching-parallel-agents）は、同時 1 のときだけ権限の規則で拒む。 - 裏の子の待ち上限は 60 分（4 時間は固まった子が親を最大 4 時間止めた）。超えたら子を止めた旨を返す。 根拠: 2026-12-20 利用者「評価を最優先で進め、無駄な機能を排除して」。本番 3 週間の実測（reviewer 52 件のうち完了 33・失敗 8・中断 7、 minor/info だけが 17 件で時間の 25%、Maya の時間の約 5〜6 割が子）。 対象: file:backend/app/integrations/opencode/provider.py, file:backend/app/integrations/opencode/auto-review.md, file:backend/app/integrations/opencode/auto-review-solo.md, file:backend/app/integrations/opencode/chat_server.py

- `test_review_is_asked_only_for_big_or_risky_changes_and_rereview_is_limited`
- `test_solo_instruction_tells_the_parent_to_read_the_diff_itself`
- `test_parent_with_one_slot_does_not_start_reviewer`
- `test_parent_with_room_keeps_reviewer_and_skills`
- `test_reviewer_runs_when_the_child_model_points_elsewhere` — child_mode=model で別のモデルを指しているなら、同時 1 の親でも子は別のモデルで動く（取り合わない）→ reviewer を使う。
- `test_reviewer_runs_when_final_check_is_another_model`
- `test_auto_review_off_adds_no_review_instruction_in_either_form`
- `test_background_wait_limit_is_60_minutes_and_says_why`
- `test_superpowers_has_no_setting_to_soften_its_forced_skill_rule` — 目的: Superpowers の「1% でも当てはまれば skill を必ず呼べ」を、プラグインの設定でやわらげる方法は無い（プラグインは設定を読まない・

### backend/tests/test_opencode_roles.py

目的: OpenCode の「役割ごとのモデル」（plan / build / final_check / evaluate。調査・簡易検証・相談は 2026-12-20 に廃止）。 目的: 役割ごとに自由にモデルを選べ（全部同じでも全部違ってもよい）、全ての役割にそのモデルが明示されることを、 本番の session・開発の作業場の両方で守る。同じ段に別のローカルがあればお知らせだけ出す（断らない）。 根拠（2026-11-22 利用者、2 回目）: 「個別にモデルを設定できるようにして。全部同じも全部違うもできるように。変な制限は 設けなくて良い」。ゲートウェイは別々のローカルへの同時の要求を順番に載せ替え、生成中の要求は最後まで返す（Opus 実測）。 根拠: 2026-11-22 利用者「計画を実行するモデルと、調査、開発、検証、評価など。制約: 同時に 1 モデルしかできないので、 同時に実行する可能性のある作業は同じモデルにしたい」。ローカルは GPU で同時に 1 つしか動かせない。 最終検証が開発と同じモデルなら別の目で見られないので注意を出す。秘密（confidential）は全役割をローカルへ落とす。 旧 review_model は最終検証として読み、古い設定は動き続ける。廃止した役割（research・quick_check・advise）の値が設定に残っていても読み飛ばす。

- `test_stage_defaults_follow_build_and_plan`
- `test_any_combination_is_allowed_and_only_noted`
- `test_external_models_mix_freely_and_stages_may_swap_locals`
- `test_final_check_same_as_build_warns_but_saves`
- `test_save_accepts_two_locals_in_a_stage`
- `test_save_allows_cloud_in_a_stage_and_swapping_between_stages`
- `test_review_model_migrates_to_final_check` — 旧設定（review_model だけ）は、そのまま最終検証として動く。roles を保存したら空にする。
- `test_session_config_puts_a_model_on_every_role_agent`
- `test_retired_roles_and_plugins_are_ignored_when_they_remain_in_the_settings` — 目的: 廃止した役割（research・quick_check・advise）と設定（adversarial_review・auto_advisor・developer_agent・advisor_model・
- `test_confidential_drops_every_role_to_local`
- `test_box_agents_get_models_from_roles_and_the_chain`
- `test_box_default_final_check_is_plan_then_the_reviewer_chain` — reviewer_model_for は final_check の既定に統合された: 計画が未設定なら、作業と別のモデル。
- `test_box_without_llm_cannot_choose_a_local_model`
- `test_box_keeps_two_locals_in_a_stage`
- `test_api_saves_any_combination_and_returns_the_notes`
- `test_host_never_defaults_a_role_to_an_external_model` — ホストの AI アシスタントでは、外部を許可していても、役割を明示しない限り外部へコードを送らない
- `test_box_lists_every_local_role_model` — 役割で選んだローカルのモデルが、箱の OpenCode のモデルの一覧に載ること。
- `test_child_mode_routes_unspecified_children_to_another_machine` — 子のモデルの指定（child_mode=model）は、役割で選ばなかった子だけに効き、親（build・plan）は変えない。
- `test_child_can_run_on_runpod_cloud_or_zen_without_a_key` — 鍵の無い会話では、RunPod・クラウド・OpenCode Go も子のモデルに指定でき、session の設定に入る
- `test_locked_work_never_sends_children_outside` — 守る条件のある作業（Nexarch の local_only・未公開の箱など、呼び出し側が local_only を立てる）では、

### backend/tests/test_opencode_tui_resume.py

目的: OpenCode の TUI: 閉じても一覧に残り、続きから開ける。

- `test_tui_command_adds_resume_flags`
- `test_closed_session_stays_listed_and_can_be_forgotten` — OpenCode のルーターは機能を入れたときだけ載るので、手続きを直に呼ぶ。
- `test_resume_last_skips_assistant_sessions` — 「続きから開く」は AI アシスタントの会話を掴まない（同じ会話を 2 つのサーバーが書かない）。

### backend/tests/test_opencode_workflow.py

目的: OpenCode development-workflow extensions: Superpowers（Adversarial Review・Auto Advisor・開発担当は 2026-12-20 に廃止。test_opencode_roles.py に廃止の試験）。

- `test_extensions_are_off_by_default`
- `test_develop_with_flash_next_and_review_with_maya`
- `test_turning_off_removes_plugins`
- `test_an_enabled_extension_without_its_plugin_is_left_out` — Enabled in OpenCode settings but not installed in オプション機能: skip it, do not fetch.
- `test_retired_plugins_are_not_registered_options`
- `test_plugins_are_managed_options_requiring_opencode_v2`
- `test_workflow_validation`
- `test_gateway_switch_request_loads_the_named_model`
- `test_cloud_role_models_need_the_opencode_egress_switch`
- `test_cloud_models_serve_as_reviewer_and_evaluator`
- `test_revoking_egress_drops_cloud_role_models_from_new_sessions`
- `test_workflow_api_exposes_roles_and_cloud_choices`
- `test_auto_review_is_on_by_default_and_adds_the_review_procedure`
- `test_auto_review_can_be_turned_off`
- `test_review_model_applies_to_the_builtin_reviewer`
- `test_confidential_scope_drops_external_role_models_to_local` — 目的: 秘密の会話では最終検証・評価の外部モデルがローカルへ自動で落ちる。根拠: 2026-11-22 利用者「他の設定と競合しないように…自動で適用」。

### backend/tests/test_opencode_workspace_persist.py

目的: 作業場の会話の「保存と中断・再開」の chat 側（2026-11-22）。 目的: 作業場（開発用の箱）の OpenCode の回が終わるたび（成功・失敗・止めた、どれでも）自動保存が呼ばれること。 使用量の上限・残高切れ・レート制限で失敗したら、モデルの順番（chain）の次へセッションを切り替えて同じ依頼を 再送し、会話に 1 行「〜が使えなくなったので〜で続けます」が出ること。中断・止めた回を「続きから」で再開 できること（同じセッションへ・前回の理由と ToDo を本文へ渡す）。 根拠: 2026-11-22 利用者「作業場のコードはどういうタイミングで実際に保存されるのか。途中で停電や再起動した 場合はどうなるのか。中断して再開できるのか。他にも考えられる割り込みのシチュエーションを想定した上で、 問題がないように実装してほしい」。OpenCode・会話サーバー・autosave は偽物（記録だけ）。

- `test_workspace_turn_autosaves_on_success`
- `test_workspace_turn_autosaves_even_when_interrupted`
- `test_workspace_turn_autosaves_when_the_turn_crashes`
- `test_non_workspace_turns_do_not_autosave`
- `test_workspace_turn_reports_disk_shortage_in_the_reply`
- `test_rate_limit_failure_switches_to_the_next_model_and_resends`
- `test_model_switch_resumes_from_the_last_index_of_previous_turns` — 前の回で chain[2] まで進めていれば、この回で上限が起きたら chain[3] へ（前の分をやり直さない）。
- `test_rate_limit_exhausts_the_chain_and_keeps_the_failure`
- `test_other_failures_do_not_switch_models`
- `test_failed_switch_keeps_the_original_failure`
- `test_resume_sends_reason_and_todos_to_the_same_session`
- `test_resume_of_a_failed_turn_carries_the_error`
- `test_resume_refuses_when_there_is_no_unsettled_opencode_turn`
- `test_resume_picks_the_latest_unsettled_opencode_turn_without_an_id`
- `test_model_index_is_not_carried_into_a_new_session` — セッションを作り直した（前のが無い）ときのモデルは既定へ戻っている。前の回の chain の位置を引きずらない
- `test_resume_cannot_be_done_twice_for_the_same_turn`
- `test_resume_refuses_while_the_session_still_runs` — ControlDeck の再起動の後も OpenCode のセッションが箱の中で動き続けていれば、続きからは送らずに 409 で知らせる
- `test_turn_records_checkpoint_and_sends_restore_note_to_the_agent`
- `test_turn_records_checkpoint_when_the_agent_committed_by_itself`
- `test_turn_without_new_commit_has_no_checkpoint`

### backend/tests/test_ops_tools.py

目的: 本番の操作の道具（control_deck.ops_*。addons/ops_tools.py）の許可・断り・秘密の伏せ・更新と戻しの失敗時の復元。 目的（何を守るか）: - 許可の無い箱・権限の無い利用者・AI チームの担い手からは、一覧に出ず呼べない（404。有無を教えない）。 - 許可外の unit（sshd・更新ジョブ・箱の中継）は再起動もログの閲覧もできない。 - ログ・履歴の出力に鍵・トークンが出ない。 - 本体の更新・戻しは dry_run で何も始めない。戻しが途中で失敗したら元の版へ自動で戻る（模擬）。DB の移行を含む範囲は戻さない。 - 操作は成否とも監査（ops.tool）に残り、reason が要る。 - 箱の中継は ops の箱にだけ ops の道具を通す（OPS_TOOLS は ops_tools の集合と同じ）。 - 第 2 段（2026-11-30）: 読むだけの箱（capability `ops_read`。クラウドの CLI の既定）には操作の道具が出ず・呼べない（中継と agent_mcp の両方）。 ログとジョブの題は守る資料の照合（content_guard）を通し、照合できないときは返さない。薄い操作（unit・Add-on の更新・ランタイム・ジョブ）は 既存の関所を呼ぶだけで、止める系は dry_run と confirmed_by_user が要る。戻した版の保留は自動更新が最新へ上げ直すのを止め、新しい Release か手動の更新で解ける。 根拠: 2026-11-29 利用者「本番更新したらもう動かなくなって手動で何とかしないといけないのが面倒」。本番の操作を道具で渡す以上、 許可の外し忘れ・unit の取り違え・秘密の漏れ・更新の失敗が、そのまま本番の事故になる。 本番の systemctl・self_update は呼ばない（すべて模擬）。OS の窓口は Linux のものに替える（Mac の窓口は test_macos_ops_tools.py）。

- `test_tools_listed_only_for_ops_box_and_settings_manage`
- `test_call_is_refused_without_permission_as_if_missing`
- `test_header_of_another_box_with_a_different_token_is_refused` — 箱の名前の頭を偽っても通らない: token の持ち主（中継が箱の名前で発行）と頭の箱が同じときだけ。
- `test_team_worker_token_cannot_use_ops`
- `test_restart_refuses_units_outside_the_allowlist`
- `test_logs_refuse_units_outside_managed_set`
- `test_restart_of_other_unit_runs_systemctl_and_audits`
- `test_status_and_logs_ask_systemd_the_same_way` — 目的: 常駐・ポート・ログの読み取りを OS の窓口へ移しても、Linux で打つ命令と答えの形が変わらないこと。
- `test_restart_web_is_delayed_and_refused_during_an_update`
- `test_mutating_tools_require_a_reason_and_failures_are_audited`
- `test_logs_redact_secrets_and_bound_output`
- `test_history_hides_secret_in_error`
- `test_update_dry_run_starts_nothing_and_mismatch_is_refused`
- `test_update_when_already_latest_does_not_start`
- `test_rollback_dry_run_and_schema_refusal`
- `test_rollback_restores_old_version_when_health_check_fails`
- `test_rollback_success_records_history`
- `test_rollback_target_refuses_schema_changes_and_non_ancestors`
- `test_backup_goes_outside_update_markers_and_never_returns_contents`
- `test_git_state_uses_read_only_git_commands`
- `test_relay_passes_ops_tools_only_with_allow_ops`
- `test_relay_ops_names_match_the_tool_module`
- `test_ops_capability_needs_tools_and_settings_manage`
- `test_gateway_health_distinguishes_ops`
- `test_ops_skill_names_only_real_tools_and_is_in_the_catalog` — 復旧のスキル（controldeck-ops）が、存在しない道具を教えない。第 2 段の道具には印を付ける。
- `test_every_ops_tool_refuses_a_token_that_is_not_the_boxs_own` — 能力の検査: 箱の名前の頭だけ偽っても、token の持ち主が箱と一致しなければ全ての道具が 404（新しい道具を足しても外れない）。
- `test_read_only_box_gets_read_tools_only`
- `test_relay_read_only_passes_read_tools_only`
- `test_workspace_ops_level_is_set_by_admin_and_needs_tools`
- `test_ops_endpoint_needs_settings_manage`
- `test_cli_box_ops_default_is_read_only` — クラウドの CLI の箱へ渡す本番の道具の既定は「読むだけ」。start_relay の既定は渡さない（""）で、渡す呼び出しがこの定数を使う。
- `test_logs_hide_lines_that_copy_protected_text`
- `test_logs_are_refused_when_the_guard_cannot_check`
- `test_jobs_list_hides_protected_titles_and_secrets`
- `test_config_read_redacts_values_and_rejects_unknown_sections`
- `test_addons_and_runtimes_are_read_only_views`
- `test_unit_stop_refuses_web_needs_confirmation_and_dry_run_changes_nothing`
- `test_job_cancel_calls_the_existing_gate_with_confirmation`
- `test_job_cancel_endpoint_still_uses_the_same_gate` — 画面の取り消し API は、道具と同じ関所（cancel_visible_job）を通る（経路を 2 つにしない）。
- `test_addon_update_goes_through_the_feature_update_gate`
- `test_runtime_tools_use_the_local_llm_gate`
- `test_rollback_holds_the_latest_release_and_auto_update_skips_it`
- `test_hold_is_optional_and_a_manual_update_clears_it`
- `test_history_and_rollback_plan_show_the_hold`
- `test_auto_update_settings_api_accepts_hold_flag`
- `test_selftest_warns_when_a_rollback_hold_lingers` — 戻した版の保留が 3 日以上続くと診断が警告する（気づかないと本番が古い版のまま残る）。

### backend/tests/test_os_scope.py

目的: 変更の OS の区分（共通・Linux・Mac）と、Release ノートの検査。 目的: どの変更がどの OS に効くかが機械的に決まり、片方の OS を忘れた Release が止まること。 評価: 場所の区分・OS 固有の語の指摘・ノートの不足の指摘が期待どおりであること。 対象: feature:self-update, file:backend/app/maintenance/os_scope.py 根拠: 2026-12-20 利用者「Mac 用・共通用・Linux 用の変更がわかるようにし、リリースも Linux と Mac で」。

- `test_files_are_sorted_by_place`
- `test_a_change_shows_every_os_it_touches_and_points_out_os_words_in_common_code`
- `test_moving_os_words_out_of_common_code_is_not_pointed_out`
- `test_notes_for_both_os_pass`
- `test_notes_that_forget_an_os_fail`
- `test_mac_can_only_be_in_preparation_until_it_can_be_installed`
- `test_notes_cannot_say_no_change_when_there_is_one`
- `test_no_two_files_differ_only_in_letter_case` — 大文字小文字だけが違う名前を作らない。macOS の標準のディスクは区別せず、RuntimeSettings.tsx と runtimeSettings.ts の

### backend/tests/test_outside_addon_feature.py

目的: 目的: この画面の外で動かし、登録だけしてある Add-on を「未導入」と見せず、「導入」で別の版を重ねないこと。 評価: 登録があり current が無いと、導入済み・管理外・登録の版と有効の状態で出る。観測がまだ無い間は壊れたと言わず、つながらないときは理由が出る。導入・有効化・無効化・削除・更新は断られ、取得も登録の変更も起きない。ここで導入した物（壊れた current も含む）と、登録の無い物は今までどおり。 対象: feature:features-registry, file:backend/app/features/registry.py, api:GET /api/v1/features 根拠: 2026-12-27 利用者「Linuxで導入されているはずなのに、ボタン出てるよ」

- `test_a_registered_service_counts_as_installed`
- `test_a_service_that_answers_is_not_broken`
- `test_a_silent_service_says_why`
- `test_a_switched_off_one_stays_installed`
- `test_nothing_is_changed_from_here`
- `test_one_installed_here_can_still_be_repaired`
- `test_an_unregistered_one_still_offers_install`

### backend/tests/test_parallel_slots.py

目的: ローカル LLM の並列のスロット数から調査の同時実行数を決める部分のテスト（LLM・GPU・通信はすべてモック）。 目的: ランタイムの種類・設定の上書き・読めないときの安全側の値を固定し、調査で LLM を呼ぶ処理がスロット由来の本数を超えず、LLM を使わないページ読み取りはスロットに縛られないことを守る。 根拠: 2026-11-23 利用者「並列数が 5 並列なら、1 並列でメインの会話を継続して、あとの 4 並列で調査の要約など。並列数は事前に設定した ものを読み取って。並列 1 の場合は従来通り」。2026-11-15 の実測: Radiance・llama.cpp は並列で伸び、Strata は伸びず、Maya-S は並列で起動しない。

- `test_helper_count_by_runtime`
- `test_override_is_capped_by_slots_and_zero_means_auto`
- `test_unreadable_config_is_one_for_local_and_default_for_external`
- `test_model_alias_is_used_when_port_is_not_a_model`
- `test_limit_setting_accepts_zero_to_eight`
- `test_page_reads_ignore_slots_and_llm_work_is_capped_by_slots`
- `test_reads_per_aspect_never_exceed_read_parallel`
- `test_free_slots_uses_every_slot_by_default_and_reserve_is_optional` — 目的: Deep Research の配る本数は予備を残さず枠を全部使い（2026-12-02 利用者の指示）、設定の予備・上書き・伸びないランタイムは守る。

### backend/tests/test_passkeys.py

目的: 目的: パスキー（WebAuthn）の登録と認証が、署名・origin・再利用・利用者の分離を守ること。 評価: 本物の署名でのログインは 1 度きり。不正な証明を拒否。登録は password・UV・session の再利用を拒む。TOTP の登録は回避できない。他の利用者の鍵は一覧・削除できない。origin・CSRF・数の上限・削除。 対象: feature:auth-access, file:backend/app/auth

- `test_real_signature_login_single_use`
- `test_invalid_proof`
- `test_registration_password_uv_session_replay`
- `test_origin_csrf_limit_delete`
- `test_totp_enrollment_cannot_be_bypassed`
- `test_another_user_cannot_list_or_delete_key`

### backend/tests/test_patent_analytics.py

目的: 特許の分析（書誌の読み取り・集計・類似マップ・案件に近い公報）。 目的: - 公報の 1 ページ目（INID コード）から出願人・IPC・日付・請求項の数を読み、読めないものは空のまま（推測で埋めない）。 2 段組みで (71) の名前が別の列に回っても出願人を拾い、「…株式会社内」（発明者の住所）は出願人にしない。 - 集計は書誌の読めた公報だけを数え、読めた件数（coverage）と偏りの注意を返す。 - 類似マップは埋め込みのある公報だけを 2 次元に置く。書誌は手で直せる（source=manual）。 根拠: 2026-11-21 利用者「特許の傾向・書誌・請求項・類似特許などをグラフ化して表示する機能はどうなっているか」。 ResearchDataHub v0.3 の集計と PatentBuddy の 10 種のグラフの試作は本体に入っていなかった（計画 §10）。

- `test_front_page_fields_are_read_and_unknowns_stay_empty`
- `test_overview_counts_only_what_was_read_and_says_so`
- `test_similarity_map_places_documents_with_vectors`
- `test_api_analytics_manual_biblio_and_similar`

### backend/tests/test_patent_egress.py

目的: 外部の検索サービスへ送る前の自動の検査（手動の確認 approved_public の置き換え）。 目的: - 検索語・検索式が案件の未公開の文章（請求項・claims_draft・hearing）と **連続で 25 文字以上** 一致するときだけ止め（422・理由・ 重なった部分は 20 字まで・言い換えの案）、キーワード・短い句は止めないこと。境目（24 字は通る・25 字は止まる）。 - 入口を全部覆うこと: 取得の手動実行（案件が無ければ全案件と照らす）・ウォッチの保存と実行のたび（止めたら last_status に理由）。 - approved_public が無くても動くこと。監査には長さと理由だけを残し、検索語の本文を残さないこと。 根拠: 2026-11-22 利用者「ユーザー側に余計な操作はさせずに自動で適用」「特許の検索自体はインターネット」 「制限で検索が不十分になることは避けたい」。検索語は請求項から取る言葉なので、8 文字の重なりで止めると 「冷却ファンの回転数」のような普通のキーワードまで止まる。backend/app/patents/egress.py。

- `test_keywords_pass_and_the_boundary_is_25_chars`
- `test_blocked_query_gets_a_keyword_suggestion_that_passes`
- `test_hearing_and_claims_draft_are_checked_too`
- `test_no_case_checks_all_cases`
- `test_fetch_api_blocks_long_copy_audits_without_text_and_sends_keywords`
- `test_watch_save_and_every_run_are_checked`
- `test_watch_api_blocks_with_suggestion_but_can_still_be_stopped`

### backend/tests/test_patent_judge.py

目的: AI クレームチャートの判定（R3-3）。 目的: - 構成要件ごとの ○/△/×/? を、ローカル専用のモデルでだけ作ること（ローカルが無ければ 503 で止まり、記録も作らない）。 - ○/△ の引用が原文に無ければ「?」に落とすこと（モデルの作った引用を根拠に残さない）。OCR の改行・全角半角の揺れは許すこと。 - モデルが判定しなかった構成要件も「?」で必ず行に出すこと。 - 人が行の判定を直せ、直したら未確認へ戻ること。確認済み・却下の状態を持つこと。 - 請求項の版・文献の原文が変わったら stale を出すこと。案件を消したら判定も消えること。 - AI に渡せない文献（規格の利用条件など）は判定を始めないこと。 根拠: docs/PLAN-knowledge-platform.md §10 R3-3「引用が原文に無ければ ? に落とす」。PatentBuddy Draft #10。

- `test_fabricated_quotes_fall_to_question_mark_and_missing_elements_are_listed`
- `test_quote_check_tolerates_ocr_line_breaks_and_width`
- `test_unparsable_answer_fails_the_chart_without_inventing_rows`
- `test_human_review_and_stale_when_claims_or_document_change`
- `test_api_refuses_without_local_model_and_for_documents_ai_may_not_read`

### backend/tests/test_patent_meta.py

目的: 特許の検討項目の取り出し（knowledge/patent_meta）: 会社・氏名・題名・課題・解決手段・効果・請求項・CPC の大分類・要約を documents.meta へ付ける。 目的: - 公報ページの構造から取れる項目は page として約束の形（doc-schema 2026-12-02）で付くこと。請求項は独立と従属（depends_on）に分かれ、 「claims 1 to 3」「請求項１」の引用が読めること。大分類 section は CPC の先頭。JP の要約の【課題】【解決手段】は LLM なしで page として取ること。 - 課題・解決手段・効果・要約は LLM（試験では差し替え）で付き、_from が llm になること。page・manual の項目は上書きされないこと。 - 既に取り込まれた文書（gpatents の本文・PDF の本文）にも後から付けられ、冪等（2 回目は LLM を呼ばない）で、force で作り直せること。 - LLM が使えないときはページの項目だけ付いて pending のまま、落ちないこと。AI 利用が禁止の文書は LLM に渡さないこと。 - 詳細の API の応答に meta が含まれること。 評価: 固定の見本と偽の LLM だけ（外へは通信しない）。実モデルでの項目別の埋まり率は ~/ControlDeck-評価/2026-12-02-特許の検討項目の取り出し.md。 根拠: 利用者の依頼（2026-12-02）「会社、氏名、題名、解決したい課題、請求項や解決方法などの特許検討に有用な情報を分類して抽出しているか」「要約をつけてほしい」。 対象: file:backend/app/knowledge/patent_meta.py, file:backend/app/knowledge/store.py, file:backend/app/knowledge/sources.py, file:backend/app/knowledge/router.py

- `test_depends_on_and_claims_split`
- `test_section_and_jp_abstract`
- `test_from_page_follows_the_schema`
- `test_enrich_fills_llm_fields_and_keeps_page_and_manual`
- `test_parse_llm_tolerates_fences_and_think`
- `test_merge_never_overwrites_manual`
- `test_process_is_idempotent_and_force_redoes`
- `test_without_llm_page_fields_only_then_llm_later`
- `test_prohibited_documents_never_reach_the_llm`
- `test_pdf_patent_claims_by_rule`
- `test_run_job_without_local_model_reports_and_does_not_fail`
- `test_run_job_with_model_and_detail_api_has_meta`
- `test_cloud_is_used_only_for_documents_cloud_may_read`
- `test_cloud_failure_falls_back_to_local`

### backend/tests/test_patent_pages.py

目的: Google Patents の公報ページの専用の取り出し（web_collector/patent_pages）と、番号・語で取る取得先（knowledge/sources の gpatents）。 目的: - 公報ページ（schema.org の itemprop）から、書誌・要約・請求項（従属の印つき）・明細書（段落）・CPC・引用／被引用・ファミリー・法的事象・図を取り出せること。 機械翻訳の公報（JP など）は原文を本体、翻訳を translation に置くこと。古い公報（請求項なし）や公報ではないページを壊さないこと。 - 整形した本文が、引用・被引用の表で埋まらず（上位だけ・全件は構造化に残す）、請求項と明細書を全文で含むこと。 - URL の形（patents.google.com/patent/<番号>/<言語>）だけを対象にし、検索画面（robots.txt が禁じる）は対象にしないこと。 - data_api の前段として動く（fetch_method=data_api・metadata.patent）。404 は同じ URL を HTML で取り直さない。ロボット確認のページは止める。 - gpatents: 全部が公開番号なら番号で、語が混じれば検索エンジン（site:）で番号を探してから取る。取れない物は理由つきの記録にする。 評価: 固定の見本の HTML だけ（外へは通信しない）。 根拠: ~/ControlDeck-評価/2026-12-02-Webページから取れる特許情報の評価.md（汎用の抽出は US6285999B1 で本文 39.7 万字の大半が引用の表になり、請求項・ファミリー・法的状態を落とした）。 対象: file:backend/app/web_collector/patent_pages.py, file:backend/app/web_collector/data_api.py, file:backend/app/knowledge/sources.py

- `test_parse_extracts_every_field`
- `test_markdown_keeps_claims_and_description_but_caps_citation_tables`
- `test_machine_translated_page_keeps_original_as_body`
- `test_old_patent_without_claims_and_non_patent_page`
- `test_url_helpers`
- `test_data_api_fetch_returns_markdown_and_structure`
- `test_data_api_404_and_robot_check_stop_without_html_retry`
- `test_data_api_spaces_requests_per_site`
- `test_gpatents_number_or_words`
- `test_gpatents_is_registered_without_keys`

### backend/tests/test_patent_survey.py

目的: 特許の調査（P1）の最初の部分: 調査テーマ → 検索語の案 → 外へ送る語の確認。 目的: - 案件と調査テーマ（空なら請求項 1）から、ローカル専用のモデルで検索語の案（構成要素ごとの ja/en・IPC・ 各取得先の検索式）を JSON で作り、judge と同じ専用 sqlite に保存すること。 - モデルの答えをそのまま信用しないこと: 読めない JSON・形違いは失敗として記録する。語は 1〜80 文字で 前後の空白を取り、重複を除き、1 構成要素につき各 20 個まで。IPC は ^[A-H]\d{2}[A-Z] ?\d{1,4}/\d{1,6}$ に 合うものだけ（合わないものは捨てて、捨てた数を記録）。 - 未公開の内容の検出: 語・検索式が案件の請求項・ヒアリングの記録の文章と 8 文字以上重なっていたら （一部分が写されている場合も）risk を付けること。risk は参考表示で、選択・送信は止めない（2026-11-22 に変更）。 止めるのは 25 文字以上の連続した写し（egress）だけ。確認（approved_public）は要らない。安全な語は最初から選ばれる。 - 権限の無い利用者は API を使えないこと。案件を消したら案も消えること（案件番号は使い回される）。 根拠: docs/PLAN-web-collector.md P1「テーマ/文言 → 検索語の案（ローカル LLM）→ 外へ送る語の確認」、 同 §6「外へ出す検索語・URL は、未公開の発明の内容を含まないことを利用者が確かめたものだけ」。 2026-11-21 の作業指示（trial/instruction.md）。手本は judge.py（start → Job でローカル LLM → 出力を検めて 保存 → 人の確認）と watch.py（approved_public の決まり）で、同じ観点の既存テストは docs/test-catalog.md で 確認した（test_patent_judge.py は判定の引用検査、test_patent_watch.py は取得語の確認。本件は案の作成と 語ごとの risk 検出で、重複しない新しい観点）。

- `test_valid_json_is_cleaned_saved_and_unpublished_terms_flagged`
- `test_unparsable_or_wrong_shape_answers_fail_the_survey`
- `test_theme_validation_and_claim1_fallback`
- `test_partially_copied_terms_are_also_flagged` — 語が請求項の一部を 8 文字以上写していても（全体としては含まれなくても）risk が付くこと。
- `test_approve_needs_no_flag_allows_risky_keywords_and_refuses_long_copies_and_unknown_terms`
- `test_survey_api_start_list_and_detail`
- `test_survey_api_approve_flow`
- `test_viewer_cannot_read_or_approve_surveys`
- `test_deleting_a_case_removes_surveys_and_reboot_interrupts_running`

### backend/tests/test_patent_tools.py

目的: 目的: AI アシスタント・MCP の特許の道具 2 本（patent_get・patent_search。app/knowledge/patent_tools.py）の試験。取得・検索は差し替え（本物の外へは出ない）。 根拠: 2026-12-02 Google Patents の取得（web_collector/patent_pages・knowledge/sources の gpatents）を AI の道具にした。守ること: - 語で探すのは利用者の承認（approved=true）が要る。承認なしは外へ送らず、承認を求める文を返す。 - 秘密の会話では番号の取得も語の検索も外へ出ない。案件の未公開の文章を写した語は承認があっても止める（patents/egress.check）。 - 番号で取るときは、既にナレッジにあれば取りに行かない。無ければ取得（差し替え）→取り込み→読む。結果は短く（独立請求項は最大 3 件・検索は最大 5 行）。 - MCP は cloud 扱いで守る資料を返さず、一覧にも出る。

- `test_tool_definitions_have_approval_only_on_search`
- `test_search_requires_approval_and_does_not_hit_network`
- `test_search_refused_in_confidential_conversation`
- `test_search_blocks_copied_unpublished_text`
- `test_search_returns_at_most_five_rows`
- `test_get_rejects_non_number`
- `test_get_reads_existing_without_fetch`
- `test_get_fetches_then_reads_when_missing`
- `test_get_does_not_fetch_in_confidential_conversation`
- `test_get_fetch_failure_is_text_not_exception`
- `test_protected_doc_not_returned_to_cloud`
- `test_chat_dispatch_passes_approval_flag`
- `test_mcp_search_without_approval_is_error_and_audited_without_words`

### backend/tests/test_patent_watch.py

目的: 公開データの取得・特許ウォッチ・期限の通知（統合後の再設計 R3-2）。 目的: - 外へ送る検索語の検査は自動（2026-11-22 に手動の確認から置き換え。詳細は test_patent_egress.py）。確認（approved_public）が無くてもウォッチは動く。 - 取得は https の公開アドレスだけ。内部アドレス・リダイレクトを拒む（SSRF）。鍵は暗号化して保存し、応答に出さない。 - EPO OPS の書誌を統合ストアの書誌の形（meta["biblio"]）にそろえる。 - ウォッチは新しく入った文献だけをヒットにし、2 回目は同じ文献を出さない。ヒットから X/Y/A で先行文献に登録できる。 - 期限の通知はしきい値ごとに 1 回だけで、本文に案件名を書かない（通知は外部のサーバーを通る）。 根拠: ResearchDataHub v0.2 にあった機能（watch.py・notify.py・connectors.py）で、v0.102 の統合で抜けていた。 2026-11-21 利用者「各リポジトリの計画を ControlDeck 側に反映して進める」。docs/PLAN-knowledge-platform.md §10。

- `test_epo_records_use_the_shared_biblio_shape`
- `test_internal_addresses_plain_http_and_redirects_are_refused`
- `test_keys_are_encrypted_and_never_returned`
- `test_watch_runs_without_manual_approval_and_only_new_documents_become_hits`
- `test_deadline_notices_once_per_threshold_without_case_names`
- `test_api_accepts_queries_without_manual_approval`
- `test_deleting_a_case_removes_its_watches_hits_and_notices` — 案件の番号は使い回される。消した案件のウォッチ・候補・通知の記録が次の案件に出てはいけない（2026-11-21 E2E で発見）。
- `test_jpo_needs_registration_and_ten_digit_application_numbers` — 特許庁 API は利用登録の後に通知されるトークン取得の URL・ID・パスワードで使う。番号で引くだけ（言葉では探せない）。

### backend/tests/test_patents.py

目的: Patent 機能（特許調査・検討）と、PatentBuddy Add-on の撤去。 目的: - 案件・出来事・請求項の版・先行文献・クレームチャート・AI 支援の記録が API から使えること。 - 期限の目安と構成要件分解が ResearchDataHub から移植したとおりに動くこと。 - AI 支援はローカル専用のモデルでだけ動き、検証できなければ 503 で止まり、外部へ回さないこと（アイデアの流出防止）。 - AI の答えは「モデルの推論・未確認」として保存されること。 - PatentBuddy は機能追加のカタログに出ず、導入済みなら起動時に外れ、データ（feature-data）は残ること。 根拠: 2026-11-21 利用者「PatentBuddy のアドオンは不要。アドオンと機能追加画面の導入項目を一式削除し、 特許調査検討用ツールである Patent 機能をつけて」。docs/PLAN-knowledge-platform.md（K-PR3）。

- `test_deadlines_and_claim_elements_follow_japanese_practice`
- `test_case_lifecycle_over_api`
- `test_search_and_claim_chart_use_the_shared_knowledge`
- `test_prior_art_search_keeps_to_publications_and_never_asks_noesis` — 目的: 先行文献の検索と「案件に近い公報」に、ニュース・規格・自分のメモが混ざらないこと。範囲を広げたときも、ニュースは出ないこと。
- `test_assist_refuses_without_a_verified_local_model`
- `test_assist_runs_local_only_and_is_saved_as_unreviewed_inference`
- `test_patentbuddy_is_gone_from_the_catalog_and_retired_when_installed`
- `test_assists_cut_by_restart_are_marked_interrupted`

### backend/tests/test_paths.py

目的: 目的: パスの安全検査が、許可の範囲内だけを通し、脱出と秘密の露出を拒むこと。 評価: 範囲内は許可。traversal・symlink の脱出・接頭辞だけ同じ兄弟は拒否。秘密はマスクされる。 対象: feature:auth-access, file:backend/app/security/paths.py

- `test_inside_allowed`
- `test_traversal_rejected`
- `test_symlink_escape_rejected`
- `test_prefix_sibling_rejected`
- `test_secret_masking`

### backend/tests/test_pc_llm_from_mac.py

目的: 司令塔（Mac）の会話・コード・Nexarch・調査を、推論 PC の AONEXIS の LLM で動かすときの決まり。 目的: (1) 眠っている PC のモデルが一覧に残り（起こせる機械だけ）、使うと起こす。「自動」は眠っている機械を起こさない (2) PC のゲートウェイの一覧に混ざる auto・外部（cloud:・RunPod）・ほかの機械の物を、その PC が持つモデルと取り違えない。 司令塔からの中継は、相手の先の外部モデルへ出ない印と、用途・優先度・資料の区分を運ぶ (3) PC のモデルの文脈の長さと画像を読めるかが司令塔へ伝わり、眠っている間・再起動の後も残る (4) PC で動かす用途のために、この機械の LLM を読み込まない (5) 会話で名指ししたモデルを、黙って別のモデルへ替えない 根拠: 2026-12-28 利用者「Mac で開始した AI アシスタントの作業も、推論 PC の LLM を利用したい」。docs/design-three-machines.md。 対象: feature:ai-gateway, api:GET /api/v1/workflows/model-choices, api:POST /api/v1/llm/v1/chat/completions, file:backend/app/models_mgmt/nodes.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/node_status.py 評価: 模擬の AONEXIS（一覧・/node・中継の見出しの記録）を別のポートに立て、実際の httpx で中継する。

- `test_sleeping_pc_stays_in_the_lists_but_auto_does_not_pick_it` — 目的: 眠っている PC のモデルが一覧から消えない。評価: 会話・ゲートウェイの一覧に状態つきで残り、「自動」は選ばない。
- `test_pc_that_cannot_be_woken_leaves_the_lists` — 目的: 起こせない・外れている機械の物は今までどおり出さない。評価: 起こす設定が無い機械・切にした機械で一覧が空。
- `test_first_failure_is_not_a_gap` — 目的: 応答が途切れた直後（まだ「眠っている」と決まっていない間）も一覧に残り、頼めば起こす。評価: 1 回目の失敗のあとに要求を出す。
- `test_placement_wakes_the_pc_before_falling_back` — 目的: 用途の割り当てが PC を指していれば、眠っていても起こして使う。起きなければこの機械へ。評価: 起こす手段を差し替えて行き先を見る。
- `test_wait_message_names_the_machine_being_woken` — 目的: 起こしている間、会話に「推論 PC を起こしています」と出る。評価: 起こしている印を立てて段を読む。
- `test_only_models_of_that_pc_are_remembered` — 目的: PC の先の外部モデル・ほかの機械の物・埋め込みを、PC の会話のモデルと取り違えない。評価: 混ざった一覧を読ませる。
- `test_agent_list_is_not_trusted_while_aonexis_is_silent` — 目的: 代理だけが生きていて、後ろの AONEXIS が応えない間、代理が覚えていた一覧（外部の印が落ちている）を「PC の物」と数えない。
- `test_agent_in_front_of_aonexis_hides_the_marks` — 目的: 代理（印を落とした一覧を返す）を挟んでも取り違えない。評価: 印の無い一覧と /status を返させ、/node を正とするかを見る。
- `test_relay_carries_protection_usage_and_priority` — 目的: 手元の機械への中継に、外部へ出さない印と用途・優先度・資料の区分が載る。外の機械へは内部の見出しを送らない。評価: 届いた見出しを見る。
- `test_relayed_request_stays_on_this_machine` — 目的: ほかの機械から回ってきた依頼を、さらに別の機械へ回さない・別のモデルに替えない。評価: 中継の印つきで、割り当て・無い名前・外部モデルを頼む。
- `test_window_and_vision_follow_the_pc_model` — 目的: 会話の圧縮・OpenCode の上限・画像の可否が、PC のモデルの値で決まる。評価: PC を止めて状態を消した後も同じ値を返す。
- `test_window_follows_the_placement` — 目的: 用途の割り当てで行き先が変わる時も、行き先のモデルの窓で決まる。評価: この機械の広い窓と PC の狭い窓を比べる。
- `test_gateway_tells_window_and_vision` — 目的: 貸す側の一覧に、1 要求で使える窓と画像の可否が出る。評価: 並列で窓を分ける設定で割った値になる。
- `test_warming_does_not_load_the_local_model` — 目的: PC で動かす用途の下ごしらえで、この機械の LLM を読み込まない。評価: 割り当て・PC だけのモデルの両方で、起こす処理が呼ばれない。
- `test_small_generations_follow_the_family` — 目的: 題名・要約・記憶・特許などの小さな生成も、会話の割り当てに従って PC へ行く。評価: それぞれの module の名で行き先を解く。
- `test_memory_and_secret_chats_use_the_pc_not_the_local_model` — 目的: 記憶の取り出し・鍵の会話が、手元の PC のモデルを「外部」とみなしてこの機械の LLM へ替えない。外部の機械が割り当てに入れば手元に数えない。
- `test_server_side_work_uses_the_research_row` — 目的: 知識・特許などサーバー内の処理が、Add-on ではなく調査の割り当てに従う。評価: 用途の決め方だけを見る。
- `test_chat_tools_work_on_the_pc_model_when_it_says_so` — 目的: PC のモデルの会話でも、Mac の道具（Web 検索・知識・スキル）を渡す。評価: 申告がある物だけ渡す。
- `test_picture_goes_to_a_machine_that_can_read_it` — 目的: 割り当て先のモデルが画像を読めない時、画像つきの依頼はこの機械へ回す。評価: 本文に画像がある時と無い時で行き先を比べる。
- `test_code_and_nexarch_offer_the_pc_models` — 目的: コードと Nexarch でも、手元の PC のモデルを選べる（どの機械で動くか分かる・外部と取り違えない）。評価: 一覧と、会話のサーバーの作り直しの判定を見る。
- `test_choices_say_which_machine_runs` — 目的: 会話のモデルの選択に、どの機械で動くかが出る。評価: 割り当ての前後で、PC のモデル・この機械のモデル・自動の一言を見る。
- `test_auto_does_not_claim_a_placement_that_is_not_set` — 目的: 割り当てをしていないのに「用途の割り当てで動きます」と出さない。評価: この機械に LLM が無く「自動」が PC のモデルになる形で、割り当ての前と後の一言を比べる。
- `test_named_pc_model_is_not_replaced` — 目的: 会話で選んだ PC のモデルが、用途の割り当てや機械の切り離しで黙って替わらない。評価: 割り当てと違う名前・切にした機械の名前で頼む。
- `test_lost_connection_wakes_once_when_nothing_else_is_left` — 目的: 送り始める前に、相手が眠っていたと分かった時は、起こして 1 回だけ送り直す。評価: 確認の後に止めた機械へ頼む。
- `test_auto_follows_the_placement_even_without_a_local_model` — 目的: この機械に登録したモデルが無くても、「自動」が用途の割り当てに従う。評価: 「自動」が先に別の機械のモデル名へ読み替わる形で、行き先と順番を見る。
- `test_code_turn_uses_the_node_model_the_conversation_uses` — 目的: この機械に LLM が無く、ノードのモデルで会話しているコードの回が、そのモデルで動く。評価: 選んだ印（explicit）が無い送り方と、OpenCode の既定の有無で比べる。
- `test_interrupted_answer_is_an_error_not_a_finished_one` — 目的: 流し始めた後に別の機械が切れたら、「中断」と理由で終わる。評価: 途中までの文の後に中断の印が来る流れを読む。

### backend/tests/test_pdf_all_pages.py

目的: PDF は何ページでも全部読む（塊ごと・再開可）と、読めない表の画像→VLM での読み直し（knowledge/pdf_ingest.py・pdf_tables.py）。 目的（利用者 2026-12-02「MIL-STD-810H は 1,107 ページあり、上限の 400 ページを超えるので取り込めません」→「何がきても全ページ読めるように。 表が読めなければ全体を画像とし、VLM にて値を取得することで表にできないか」）: - ページ数で拒まない。塊（既定 50 ページ）ごとに順に処理し、塊ごとに進みを出し、止まっても済んだ塊から再開できる。 - 表の抽出が崩れた（1 セルに複数行・列数がばらつく・大半が空・数値の列が崩れる・見出しだけあって表が無い）ものを規則で見分ける。 - 読めない表は画像にして VLM で読み、元の抽出を残したまま別に保存する。VLM の各セルがページの文字に出なければ未確認の印を付けて数える。 - AI 利用が allowed でない文書（守る資料・local_only・購入した規格）は、ローカルの VLM にも画像を渡さない。 根拠: 評価 ~/ControlDeck-評価/2026-12-02-FAA・MILの公開規格の取り込み.md（704F p.20 は 1 セルに行がまとまる・AC 20-136C p.13 は罫線なしで細く流れる）。

- `test_1200_pages_are_read_in_chunks_without_a_page_limit`
- `test_a_stopped_run_resumes_from_the_finished_chunks`
- `test_page_count_over_the_warning_value_only_warns`
- `test_quality_rules_name_why_a_table_is_unreadable`
- `test_vlm_cells_not_in_the_page_text_are_marked_unconfirmed`
- `test_vlm_json_is_parsed_even_with_a_fence_and_a_preface`
- `test_unreadable_table_is_read_by_vlm_and_the_original_is_kept`
- `test_documents_that_are_not_ai_allowed_never_reach_the_vlm`
- `test_vlm_permission_follows_the_intake_policy`
- `test_chunked_layout_keeps_ids_unique_and_every_page`
- `test_figures_and_graphs_are_not_read_as_tables`
- `test_caption_needs_a_title_at_line_start_and_not_a_prose_mention`
- `test_verify_cells_treats_superscripts_and_micro_sign_as_plain_characters`
- `test_vlm_table_same_as_the_original_keeps_the_original`
- `test_header_row_missing_and_ragged_rows_are_warned`
- `test_a_scan_only_page_is_sent_whole_and_nothing_is_added_when_it_has_no_table`
- `test_default_budget_covers_the_real_810h_workload`
- `test_only_public_us_gov_standards_are_the_exception_for_registered_documents`
- `test_refine_job_is_idempotent_and_never_sends_blocked_documents`
- `test_table_refine_api_needs_settings_manage_and_reports_counts`

### backend/tests/test_pdf_import.py

目的: 添付 PDF: 文字の復元・原本とページ画像の保存・OpenCode のプロジェクトへ安全に置くこと。 根拠: 2026-11-18 本番「PDF を添付したが全く読まれていない」。文字が /uni30E6… のまま登録され、原本も無かった。

- `test_glyph_names_become_text`
- `test_same_pdf_is_kept_once_and_summarised_for_research`
- `test_pages_are_placed_in_the_project_once`
- `test_links_in_the_project_are_not_followed` — プロジェクトはモデルが書ける。リンクを置かれても箱の外へ書かない。

### backend/tests/test_pdfium_threads.py

目的: pdfium を複数スレッドから同時に呼ばない（knowledge/pdfium_guard.py）。 目的: プロセス内で pdfium を呼ぶ所（render_region・render_page_image・vector_paths・pdf_toc・pdf_info・digitize.render）を スレッドから同時に呼んでも、pdfium の中は常に 1 本しか入らず、落ちないこと。 根拠: pypdfium2 の公式の説明は「PDFium はスレッド安全でない。別の文書でも複数のスレッドから同時に呼べない」。 試験を並行に流すとまれに Segfault した（本番ではサーバーごと落ちる恐れ。2026-12-04）。 並列の速さ（#925 の表の VLM 同時 4 本）は描画の別プロセス（render_region_async）が担うので、プロセス内のロックでは落ちない。

- `test_never_two_threads_inside_pdfium_at_once` — PdfDocument を開いてから閉じるまでに別のスレッドが入らない（入った数の最大が 1）。
- `test_many_threads_do_not_crash_and_give_results` — 実物の pdfium を 16 本から同時に叩いても落ちず、結果が返る（落ちたら試験の process ごと死ぬ）。

### backend/tests/test_perf_diag_fixes.py

目的: 目的: 本番の診断（2026-12-02 v0.257）で見つかった遅さ・詰まりの直しが効いていること。 評価: ① 診断の概要が journalctl（直列 20 秒）を待たない ② Home の cloud の節が外への問い合わせを待たない ③ Add-on の読みが SSL の文脈を作り直さない ④ optimize_db が書き込みと重なっても失敗にしない ⑤ 「載せ替え」に順番待ちを混ぜない。 対象: feature:diagnostics, feature:llm-gateway, file:backend/app/resources/addon_provider.py

- `test_journal_summary_does_not_block_and_serves_stale`
- `test_home_cloud_does_not_wait_for_model_list`
- `test_addon_provider_reuses_ssl_context`
- `test_no_unshared_ssl_client_left_in_backend`
- `test_optimize_db_retries_then_skips_instead_of_failing`
- `test_swapped_does_not_count_queue_wait`

### backend/tests/test_placement.py

目的: 仕事の配り方（どの機械で動かすかの選び方・設定・/api/v1/placement）。 目的: 自動なら、いちばん早く終わる見込みの機械（得があるときだけ並べる）が選ばれ、手で決めたら決めた機械だけで動くこと。外した機械には、必ず理由が出ること。 Add-on・LLM・Nexarch のチームは、今の設定がそのまま正本であること（写しを持たない）。 評価: 選び方は、機械の姿・設定・前の秒の表を渡して答えを見くらべる（通信も時計も使わない）。口は、機械の姿だけを差し替えて HTTP で読み書きし、元の設定・監査・ファイルを見る。 対象: feature:distributed-work, file:backend/app/placement/choose.py, file:backend/app/placement/store.py, file:backend/app/placement/pick.py, file:backend/app/placement/teams.py, file:backend/app/placement/router.py, api:GET /api/v1/placement, api:PUT /api/v1/placement/{kind}, api:POST /api/v1/placement/preview 根拠: 2026-12-28 利用者「自動で分散する方法と、手動で設定できる方法を持って」。約束は docs/distributed-work.md の 1 節。 同じ観点の試験は無い（./deck.sh test-catalog で確認。test_usage_placement は LLM の用途の割り当てそのもの、test_team_machines はチームの札の側）。

- `test_unusable_machines_say_why` — 外した理由が、画面に出せる文で返る（使えるなら、理由は無い）。
- `test_the_answer_follows_the_setting_and_the_expected_time` — 設定（自動・手で決める、1 台・並べる）と見込みの秒で、使う機械が決まる。
- `test_this_machine_says_not_installed_instead_of_not_lent` — この機械に入っていない拡張機能は、「貸していません」でなく「入っていません」と言う（2026-12-28 の使い勝手の評価）。
- `test_a_chosen_machine_is_never_swapped_silently` — 手で決めた機械が使えなければ、ほかへ回さずに理由を返す。消えた登録も理由になる。
- `test_slots_follow_cores_memory_and_load` — 枠 = min(cores / 仕事の cores, (空き − 予備) / 仕事のメモリ)。混んでいる間は増やさない。
- `test_long_jobs_go_first_and_unknown_ones_stay_in_order` — 長い仕事を先に出す（終わりが揃う）。長さを知らない仕事は、頼まれた順のまま、知っている物の平均の所へ。
- `test_faster_machines_take_more` — 空いた枠が次を取るので、3 倍速い機械が 3 倍近く取る。送る秒の記録も見込みに入る。
- `test_jobs_only_one_machine_can_run_do_not_stop_the_rest` — Mac でしか動かない仕事が混ざっていても、並べて全部を動かせる。1 台でと言われたら、できないと答える。
- `test_settings_and_seconds_are_small_private_files` — 設定と前の秒は data の下の 0600 の JSON。秒は同じ組を置き換え、2000 件まで。知らない形の設定は自動として読む。
- `test_overview_and_preview` — 種類ごとの設定・いまの行き先・使えない理由が 1 回で分かり、preview は頼まずに行き先だけを返す。
- `test_changing_the_setting_needs_the_right_and_is_recorded` — 手で決めた設定が残って答えに出る。登録に無い機械・空の選びは断る。監査に残り、権限の無い人は変えられない。
- `test_llm_says_where_it_really_runs` — この機械にモデルが 1 つも無ければ「今頼むと この機械」と言わず、モデルのある機械か、使えない理由を出す。前の設定「チャットの主の機械」は、値がある人にだけ見せる。
- `test_llm_is_only_a_window_to_the_usage_placement` — LLM の設定は、用途の割り当て（そのほか）がそのまま正本。並べ替えても、選んであるモデルは残る。
- `test_team_follows_the_setting_of_nexarch` — チームの機械は Nexarch の設定が正本。ここで選べばそちらも変わり、そちらで変えればここにも出る。使えない理由は、チームの側の理由。

### backend/tests/test_platform_owners.py

目的: 待受の持ち主と、常駐の中のプロセスを答える OS の窓口（手元の LLM の証明の土台）。 目的: `listeners`・`unit_pids` が、本物の口とプロセスに対して正しく答え、言い切れない相手を「分からない」にすること。 根拠: 証明の側の試験はこの窓口を差し替えるので、窓口が常に空を返す壊れ方をしても合格していた（2026-12-27 の評価）。 そうなると、Linux では来歴の証明が、Mac では鍵の会話が全部断られる。 対象: platforms/linux.py・platforms/macos.py。評価: 自分で口を開け、子を起こして聞く。systemd と launchd の答えだけ差し替える。

- `test_the_owner_of_a_loopback_listener_is_known`
- `test_a_listener_on_every_address_has_no_certain_owner_on_the_mac`
- `test_a_free_port_has_no_listener`
- `test_a_launchd_job_holds_its_descendants`
- `test_a_systemd_unit_holds_its_whole_cgroup`

### backend/tests/test_platform_tools.py

目的: 目的: Mac で Homebrew に入れた道具（tmux など）を常駐の AONEXIS から使え、足りない道具の案内が OS に合うこと。 根拠: 2026-12-21 利用者「MACはhomebrewなので、Terminalの表示を見直して。あと導入コードも違う。今Tmuxインストールしたけど使えない状態になってるので確認して」。 launchd の常駐の PATH は /usr/bin:/bin:/usr/sbin:/sbin だけで /opt/homebrew/bin の tmux が見えず、画面は apt の命令を案内していた。 対象: platforms の tool_dirs・extend_path・install_command と、/terminals・/remote-desktop の案内の値。 評価: Mac は Homebrew の置き場をある物だけ PATH の後ろに足す（OS の道具を先に使う・二重に足さない）。案内は Mac が brew、Linux が apt。

- `test_mac_adds_existing_homebrew_dirs_after_the_system_ones`
- `test_linux_and_unknown_hosts_leave_path_alone`
- `test_install_hint_matches_the_os`
- `test_the_installed_node_is_used_when_homebrew_has_none` — 目的: Homebrew の Node.js が無い Mac でも、OpenCode や AI の CLI を導入できること。

### backend/tests/test_platforms.py

目的: OS との窓口（app/platforms）。どの OS でも同じ形で答え、使えない口は例外でなく「無い」を返す。

- `test_the_running_os_is_selected`
- `test_memory_is_readable_on_supported_systems`
- `test_a_broken_cpu_clock_does_not_stop_monitoring` — macOS 27 の psutil は cpu_freq で SystemError を投げ、監視の全体が止まっていた（2026-12-20）。
- `test_services_report_failure_where_there_is_no_manager`
- `test_linux_runs_systemctl_without_a_shell`
- `test_only_the_resident_process_can_restart_the_web_service` — 目的: 同じ機械で別に起こした本体（検証用・控えの試し）が、名前だけを頼りに本番の常駐を再起動しないこと。
- `test_the_terminal_uses_the_shell_of_the_os` — macOS で bash を開くと、zsh への切り替えの案内が毎回出ていた（2026-12-20）。設定で選んだシェルは優先する。
- `test_linux_knows_whether_someone_is_at_the_screen`
- `test_shell_idle_requires_a_live_shell_without_children`
- `test_one_unreadable_process_does_not_hide_the_others` — 目的: 読めないプロセスが 1 つあっても、プロセスの一覧（監視・負荷の記録・RAM の内訳・引数での検索）が残りを出す。

### backend/tests/test_playwright_browsers_feature.py

目的: 機能と拡張: Playwright のブラウザ（2 つの版・別々の置き場）と、OS のパッケージ（apt）の案内の項目。 目的: - E2E（frontend）・本体の Python が別々の置き場を使い、箱から見えること（同じ置き場だと、版の違う `playwright install` が互いのブラウザを消す。2026-11-23 に別の版で `install ffmpeg` したら E2E の chromium-1228 などが消えた）。 - 状態は置き場の中身と、その版が求める revision（browsers.json）の比較で決まり、足りないものが分かること。 - 導入は argv（shell なし）で、版ごとに別の PLAYWRIGHT_BROWSERS_PATH で走ること（Playwright MCP の部品は 2026-12-20 に廃止）。実際には走らせない（run はモック）。 - apt のパッケージは sudo が要るのでボタンでは入れず、足りないものだけのコマンドをコピーさせること。エラーの文が項目を案内すること。 根拠: 2026-11-23 利用者「設定の機能の追加のところに導入ボタンを」「追加で入れないといけないものについては機能と拡張に導入ボタンを付けること」。

- `test_two_versions_use_separate_stores`
- `test_sandbox_sees_only_the_e2e_store_read_only`
- `test_python_store_path`
- `test_status_lists_what_is_missing_then_complete`
- `test_old_revision_counts_as_missing_after_version_bump`
- `test_install_runs_each_version_into_its_own_store_without_shell`
- `test_install_failure_is_reported_in_japanese`
- `test_registry_feature_never_auto_updates_and_installs_through_module`
- `test_system_packages_status_and_copyable_command`
- `test_system_packages_are_never_installed_by_a_button`
- `test_errors_point_to_the_feature_item`
- `test_maya_tokenizers_guidance_and_ensure`

### backend/tests/test_plugin_sdk.py

目的: 目的: プラグインの SDK（manifest・登録簿・API）が、安全な通常ファイルだけを受け付け、管理者に限ること。 評価: manifest は利用者所有の通常ファイルに限り、未知の項目・権限・危険な URL を拒否。登録簿は symlink の plugin を無視し、導入・有効化・削除が管理領域内に閉じる。API は管理者と CSRF を要し監査に残る。 対象: feature:addons, file:backend/app/plugins

- `test_manifest_rejects_unknown_fields_permissions_and_unsafe_urls`
- `test_registry_install_enable_and_uninstall_are_confined`
- `test_registry_ignores_symlinked_plugin_directory`
- `test_registry_rejects_symlink_to_another_managed_directory`
- `test_manifest_file_requires_safe_regular_user_owned_file`
- `test_plugin_api_requires_admin_and_audits`
- `test_plugin_api_rejects_csrf`

### backend/tests/test_policy_sheet.py

目的: 判定シート（knowledge/policy_sheet.py）の試験。 目的: (1) 置き換えの前後で同じ判定になること（今の intake.admit・protected_for・documents.allowed_for・ pdf_tables.vlm_permitted と、シートの決定が全組み合わせで一致）。(2) 守る資料が VLM・クラウド・Noesis・書き出しへ出ないこと。 (3) どの行にも当たらないものは全部不可。(4) 判定を自前で書く所が増えないこと（許す所の目録は ALLOWED_LEGACY。減らす一方）。 根拠: 2026-12-02 利用者「判定は 1 部品の判定シート。全ての資料がその判定を通る」。

- `test_same_decision_as_intake_for_non_standards`
- `test_same_decision_as_intake_for_standards`
- `test_protected_never_leaves` — 守る資料は VLM・クラウド・Noesis・書き出しへ出ない（シート経由）。
- `test_kinds_new_and_default_deny`
- `test_read_matches_effective_policy_for_legacy_docs`
- `test_every_row_has_reason_and_basis`
- `test_no_new_self_made_judgement_outside_the_sheet`
- `test_public_for_noesis_is_true_only_for_public_ai_allowed_sources` — 目的: Noesis の公開の分野へ送ってよいかを、決定の読み方を自前で書かずに Decision.public_for_noesis で読む（simbench の送り込みが使う）。
- `test_noncommercial_open_is_public_but_local_only_and_never_cloud` — 目的: 非営利に限って再利用できる公開資料（CC BY-NC-SA の公開講座など。noncommercial_open）は、区分 public・ai_use local_only・本文を持つ・Noesis の公開の分野へ可、
- `test_idea_and_case_intake_defaults_match_the_policy_sheet` — 目的: 入口（intake）が種類 idea / case を受けるようになった（2026-12-20・自分の案件とアイデアの印）。区分・ai_use・守る資料かは判定シートと同じ。

### backend/tests/test_power_schedule.py

目的: 目的: 電源の操作（即時・予約・再読み込み）が、固定の方法で動き、再認証と安全確認を要すること。 評価: 即時の電源操作は固定 argv。予約は永続化され、取り逃した動作を再実行しない。TOTP の再認証で不正な符号を拒否。安全確認は件数だけ返しセッションの詳細を出さない。worker は失敗を記録。platform の再読み込みは利用者 unit に予約される。 対象: feature:hardware-tuning, file:backend/app/power

- `test_durable_power_timer_units_do_not_run_missed_action`
- `test_power_schedule_api_uses_persistent_backend`
- `test_platform_reload_is_scheduled_as_user_systemd_unit`
- `test_power_worker_records_failure`
- `test_immediate_power_uses_fixed_force_argv`
- `test_power_api_without_body_remains_graceful`
- `test_power_safety_returns_counts_without_session_details`
- `test_power_totp_reauthentication_blocks_invalid_code`

### backend/tests/test_private_addon_catalog.py

目的: 目的: 非公開の Add-on は、所有者の GitHub アカウントが gh にいる PC にだけ見えること。 評価: ログインが無い・別のアカウント・通信の失敗では一覧にも導入の口にも出ない。所有者なら出て、署名つきの Release を gh の認証で取る。導入済みはログインが消えても残り、無効化と削除ができる。鍵束がロックされて gh が返らなくても、一覧は待たされず、別のアカウントのトークンで見えることも無い。公開の目録の id は上書きできず、公開コードに非公開の名前を書かない。 対象: feature:features-registry, route:ext-private-addon, file:backend/app/features/private_catalog.py 根拠: 2026-12-23 利用者「所有権を持つアカウントが gh に登録されていなければ、導入ボタンさえ出ないように」

- `test_only_the_owner_sees_it`
- `test_anything_doubtful_stays_hidden`
- `test_a_public_id_cannot_be_replaced`
- `test_an_installed_one_stays_after_logging_out`
- `test_release_files_come_through_the_login_and_stay_bounded`
- `test_the_list_and_the_install_door_agree`
- `test_a_locked_keyring_does_not_hold_up_the_list` — 2026-12-26、鍵束がロックされた PC で gh が解錠を待ち続け、オプション機能の一覧が毎回 30 秒返らなかった。
- `test_a_locked_keyring_never_shows_it_to_someone_else`
- `test_changing_the_account_looks_again`
- `test_no_answer_at_all_is_reported_without_asking_again`
- `test_a_slow_gh_is_left_to_finish` — gh は期限の近いトークンを入れ替えてから返すことがあり、途中で止めるとログインを失う（gh 2.108 の `gh auth token --help`）。

### backend/tests/test_project_lab.py

目的: 目的: Project Lab（プロジェクトの探索・実行・プレビュー・削除）が、権限・隔離・token で守られること。 評価: 探索と成果物は範囲に閉じ、API は認証・権限を守り operator と admin の差を守る。manifest は shell 文字列・秘密のリテラル・脱出を拒否。実行は systemd argv で成果物を追跡し秘密を伏せる。プレビューは project 単位の token で cookie なしに相対資産を配信し、改竄を拒む。削除は実行中・公開中は拒否し、管理者だけが CodeDEV 内のフォルダを消せる。 対象: feature:project-lab, feature:auth-access, file:backend/app/project_lab

- `test_manifest_rejects_shell_string_secret_literal_and_escape`
- `test_project_discovery_manifest_artifacts_and_containment`
- `test_project_lab_api_is_read_only_authenticated_and_safe`
- `test_external_preview_setting_applies_without_query` — 設定で常時許可にすると、query指定なし（サブページ遷移含む）でも外部読み込みを通す。
- `test_split_app_subresources_are_served_with_correct_types` — HTML・JS・CSS・アセットに分割されたアプリを、相対パスのまま配信できる。
- `test_project_lab_permission_is_available_to_operator_only`
- `test_project_run_uses_systemd_argv_tracks_artifacts_and_redacts_logs`
- `test_file_run_executes_single_source_without_manifest` — manifestを持たないprojectでも、成果物のPython fileを1本だけ隔離実行できる。
- `test_project_run_rejects_secrets_and_non_sdk`
- `test_web_run_allocates_localhost_port_and_substitutes_argv`
- `test_web_preview_requires_unit_owned_listen_port`
- `test_project_web_proxy_strips_control_deck_credentials`
- `test_project_lab_api_enforces_operator_and_viewer_permissions`
- `test_preview_token_serves_relative_assets_without_cookies` — sandboxの不透明originから読めるよう、token付きURLはcookie無しで配信する。
- `test_preview_token_is_scoped_and_rejects_tampering` — tokenはプロジェクト単位。改竄や別プロジェクトへの流用はできない。
- `test_a_preview_can_read_its_own_assets` — 生成されたものが、自分で作った画像や音声を読めること。
- `test_the_authenticated_artifact_route_stays_closed` — token を介さない経路は緩めない。緩める理由が preview にしか無い。
- `test_an_unchanged_preview_asset_is_not_sent_again` — no-cache は「毎回問い合わせる」であって「毎回受け取り直す」ではない。
- `test_project_delete_removes_the_folder_and_stays_inside_codedev` — 設定メニューからの削除。CodeDEV 配下だけを消し、外の実体には触れない。
- `test_project_delete_refuses_while_running_or_published` — 走っているもの・公開しているものは消さない。先に止める／取り下げてもらう。
- `test_project_delete_permission_is_administrator_only`

### backend/tests/test_project_lab_cast.py

目的: 目的: Project Lab「声と立ち絵」が、プロジェクトの中だけに保存し、作業列で順に回り、確認待ちから採用／別の候補／作り直しまで進めること。 評価: SonicForge・MediaForge・VLM は偽物（cast_exec.executors）に差し替える。人物の取り込み・パス脱出の拒否・声（候補4→選ぶ→試作→採用／別の候補／作り直し・同名の声は消さず失敗）・立ち絵（4案→選ぶ→別の案／作り直し→採用）・新しい人物（立ち絵→説明文→声）・再起動からの復旧・Irodori の注意（日本語・長さ・〈〉の独白を外す）を確かめる。 根拠: 2026-12-09 利用者の依頼（声と立ち絵の見直しを画面のボタンだけで回す）。本番の Add-on は試験で使わない（AGENTS.md）。 対象: feature:project-lab, file:backend/app/project_lab/cast_flow.py, file:backend/app/project_lab/cast_store.py, file:backend/app/project_lab/cast_router.py, file:backend/app/project_lab/cast_bulk.py

- `test_import_rejects_escape_and_bad_shape`
- `test_unauthenticated_and_file_endpoint`
- `test_voice_full_flow_design_trial_adopt`
- `test_caption_falls_back_to_rule_when_llm_is_down_and_user_edit_wins`
- `test_image_prompt_is_written_by_local_llm_and_editable`
- `test_cast_settings_model_is_passed_to_llm`
- `test_voice_other_and_redo_change_seed_and_clean_trial_voice`
- `test_voice_adopt_refuses_when_same_name_exists`
- `test_image_flow_four_candidates_other_redo_adopt`
- `test_image_failure_then_retry`
- `test_either_done_with_one_and_match_is_done_at_once`
- `test_new_person_flow_profile_image_describe_voice`
- `test_recover_marks_running_failed_and_requeues_queued`
- `test_irodori_lint_and_line_filter`
- `test_paths_never_leave_project`
- `test_import_candidates_lists_cast_json_only` — 目的: 取り込みの欄でパスを手で打たずに選べる（本番で初期値 cast.json と置いた名前が違い「見つかりません」になった 12/09）。
- `test_adopt_writes_preset_and_index_and_versions` — 目的: 採用が presets/<id>.json（正本）と index.json に残り、再採用で前の版の音と JSON が v<N>/ へ移って版が増える。根拠: 利用者 12/09「声のプリセットは Project Lab に保管して欲しい」。上書きで前の声が失われていた。
- `test_existing_adoption_is_imported_into_presets` — 目的: presets が無く adopted/<id>/voice.json だけがある既存の採用を、一覧の読み込みで取り込む。根拠: 本番の採用済み（ChaosHead f0_9）は presets 導入前に作られた。
- `test_sonic_status_and_reregister` — 目的: SonicForge の声の有無を present/missing で返し、無いときは保管した見本の音から同じ名前で作り直して voice_id を書き換える（版は増えない）。根拠: 声の実体が消えると戻す道が無かった。
- `test_reregister_refuses_same_name_other_voice_and_reports_failure` — 目的: 同名の別の声があるときは消さず失敗にし、clone の失敗は画面へ理由つきで出す。プリセットが無い人は断る。根拠: 既存の決まり（別の声を勝手に消さない）。
- `test_lines_rebuild_runs_in_chunks_of_20_and_reports` — 目的: 採用の後、全台詞を 20 行ずつ読み直し、行ごとの判定を lines-report.json に残す。独白は読ませず外す。
- `test_lines_reread_one_line_with_readings_and_versions_move` — 目的: 要確認の行だけを読みの辞書つきで読み直せる。再採用では前の版の台詞と報告が v<N>/ へ移る。
- `test_lines_cancel_and_large_line_list_loaded` — 目的: 順番待ちの作業は取り消せ、台詞の一覧は 20 行を超えても全部読む（試作は先頭の 4 行のまま）。根拠: 利用者 12/09。
- `test_import_existing_voices_as_version_zero_with_asr_report` — 目的: 採用した声が無い人物に、SonicForge の既存の声を名前の決まりで探して版 0 で登録し、台詞の asr を lines-report（版 0）に直す。
- `test_accept_review_line_counts_undo_and_refusals` — 目的: 要確認の行を人が聞いて「これでよい」にすると合格として数えられ（人物・一覧・合計が同じ数え方）、取り消すと元に戻る。
- `test_bulk_reread_review_rebuild_and_cancel` — 目的: まとめての操作は人ごとに列へ積み、見積り（人数・行数・時間）を先に出す。要確認だけ読み直す・全台詞を作り直す・取り消す。
- `test_bulk_rebuild_without_selection_targets_only_stale_lines` — 目的: 人を選ばずに「全台詞を作り直す」を押したとき、全員（ChaosHead なら約 2,200 行・3 時間）ではなく、
- `test_bulk_asr_reevaluates_without_synth` — 目的: 今の音を作り直さず ASR だけで評価し直す（synth を呼ばない）。誤読の箇所と聞こえた文を残す。根拠: 利用者 12/09。
- `test_asr_judge_and_clean_asr`
- `test_summary_is_read_only_and_empty_project_has_no_cast_dir` — 目的: 帯・一覧の大きなボタン用の要約は何も書かない（声を使わないプロジェクトに .controldeck を作らない）。
- `test_todo_targets_stale_missing_incomplete_and_rejects_ids` — 目的: 一覧の大きなボタン（action=todo）の対象が、声を変えた人（stale）・台詞がまだ無い人（missing）・途中で止まった人（incomplete）
- `test_adopt_queues_lines_only_when_setting_is_on` — 目的: 声を採用しても全台詞の作り直しは既定では積まない（1 人ずつ直す間、次の人の候補作りを待たせない）。
- `test_mcp_cast_tools_listed_only_with_project`
- `test_mcp_import_reports_all_errors_and_warnings`
- `test_mcp_request_then_status_and_no_adopt_tool`
- `test_mcp_lines_start_needs_matching_estimate`
- `test_unavailable_sonicforge_blocks_queue_tools_and_skill` — SonicForge が無い・無効・止まっているとき、作業列へ積まず、MCP の書く道具は一覧に出ず、スキルは使えない扱い。
- `test_mediaforge_missing_refuses_image_request_only`
- `test_portrait_canvas_keeps_the_source_aspect` — 目的: 立ち絵の作り直しが元の絵の縦横比で描かれる（寸法を渡さないと MediaForge は正方形で描き、
- `test_long_only_candidate_is_not_rejected` — 目的: 長いだけ（10 秒超）の候補は落とさない（読み間違い 0 の 13.6 秒が 4 本とも落ち、「性別と年齢を確かめて」と出た・2026-12-09 利用者）。

### backend/tests/test_project_lab_export.py

目的: プロジェクトの持ち出しで秘密情報が混ざらないことを守る。 ここは画面で1つずつ開く経路と違い、ソース一式が対象になる。allowlistが 効かない代わりに「危ないものを落とす」で選ぶので、落とし漏れは即そのまま 手元のZIPへ入る。落ちること自体をテストで固定する。

- `test_plan_keeps_source_and_drops_secrets`
- `test_plan_reports_why_each_file_was_dropped`
- `test_symlink_is_not_followed` — project の外を指す symlink を辿ると、その先ごと持ち出してしまう。
- `test_archive_has_single_root_and_records_exclusions`
- `test_export_plan_endpoint_lists_what_will_be_dropped`
- `test_archive_endpoint_returns_a_zip_without_secrets`

### backend/tests/test_project_lab_far_runs.py

目的: Project Lab の「実行」を、ほかの機械で動かす（配る本体は偽物。test_work_uses.py と同じ）。 目的: 機械を選ぶと、そこで動いた答え（状態・終了コード・出力・機械の名前）が今までの実行の記録に入り、止められること。 選ばないときは仕事の配り方に従い、支度の無いプロジェクトと、相手で動かすのに向かない物は、今までどおりこの機械で動くこと。 評価: 実行の API を呼び、配る本体へ渡った頼みと、返る記録・ログ・監査を見る。この機械の経路は、始めたことだけを記録する偽物に替える。 対象: feature:project-lab, file:backend/app/project_lab/far_runs.py, file:backend/app/project_lab/runs.py, api:POST /api/v1/project-lab/projects/{project_id}/runs, api:POST /api/v1/project-lab/projects/{project_id}/file-runs 根拠: 2026-12-28 の評価「Project Lab の『実行』に機械の選択が無い」。docs/distributed-work.md の「入口」。同じ観点の試験は無い（./deck.sh test-catalog で確認）。

- `test_a_file_runs_on_the_chosen_machine_and_answers_in_the_same_record`
- `test_a_profile_runs_in_its_folder_and_a_failure_keeps_the_exit_code`
- `test_without_a_choice_it_follows_the_placement` — 評価: 配り方が自動なら、今までどおりこの機械（作ったファイルが相手の写しに残るので、頼まれずに送らない）。推論 PC と決めてあれば、そこへ。
- `test_what_only_runs_here_says_why`
- `test_a_folder_without_git_stays_here`
- `test_it_shows_the_stage_and_can_be_stopped` — 評価: 相手を起こしている間はその文が出力に出て、止めると Job も止まる。

### backend/tests/test_project_lab_live_config.py

目的: Project Lab の見張りモードの設定（manifest の `watch`）と、実行のメモリの上限（`run_memory_max_mb`）。 目的: - `watch` の paths・ignore・build は command・artifacts と同じ検証（相対パスだけ、`..` 禁止、shell の -c 禁止）。 mode と debounce_ms の範囲。mode の省略値（web は restart、ほかは rerun）。 - watch があって mode が native 以外なら、systemd の unit は command の代わりに見張り役を起こす （spec は 0600・プロジェクトの外）。native は今までどおり command を直接起こす。 - 設定 `run_memory_max_mb`（既定 2048、512〜16384）が unit の MemoryMax に入る。 根拠: 2026-11-21 の設計。C++ のビルドは 2G では足りない。見張り役の指示には鍵付きの {base} が入るので置き場に気をつける。

- `test_watch_accepts_a_full_declaration_and_fills_defaults`
- `test_watch_rejects_unsafe_or_out_of_range_values`
- `test_watch_is_only_for_runnable_profiles`
- `test_run_memory_setting_range_default_and_persistence`
- `test_memory_setting_api_validates_and_applies`
- `test_watch_run_starts_the_supervisor_with_a_private_spec`
- `test_native_watch_and_no_watch_start_the_command_directly`
- `test_memory_max_follows_the_setting`
- `test_start_run_resolves_the_build_executable_and_skips_native` — manifest から起こすとき、build の実行ファイルも許可 SDK だけ。native は見張り役を起こさない。

### backend/tests/test_project_lab_live_preview.py

目的: 見張りモードの画面側: live.js の差し込み（鍵付き入口の HTML だけ）と、WebSocket `__cd/live` の受け口。 目的: - 鍵付き入口の応答が text/html のときだけ、`</head>`（無ければ `</body>`、無ければ末尾）の前へ script を 1 本入れる。 接頭辞が正しい・content-length が合う・圧縮された HTML は圧縮なし（identity）で頼み直す・8 MiB 超と HTML 以外は触らない。`__cd/live.js` は上流へ送らず ControlDeck が答える。 - `__cd/live` は run の鍵で認証する。見張り役の状態を `status` で、restart の再起動を `reload` で、AI の知らせ （notes ファイル）を `note` で画面へ送る。native・見張り無しなら status を送らない。 - 画面から来た記録は `.controldeck/feedback/<run_id>.jsonl` へ追記する。1 件 16KB・1 秒 50 件・1 run 20MB まで。 根拠: 2026-11-21 の設計。記録の入口は誰でも（鍵があれば）叩けるので、ディスクと CPU を食い尽くされない上限が要る。 Vite の HMR など、アプリ自身の WebSocket・script を壊さないため、HTML 以外は今のまま流す。

- `test_html_gets_exactly_one_script_before_head_close`
- `test_script_goes_before_body_close_or_at_the_end`
- `test_non_html_and_oversized_html_pass_through_untouched`
- `test_html_just_under_the_limit_is_still_injected`
- `test_8mib_is_the_real_limit`
- `test_compressed_html_is_requested_again_without_compression`
- `test_live_js_is_answered_by_control_deck_even_while_upstream_is_down`
- `test_live_websocket_rejects_a_wrong_key_and_a_finished_run`
- `test_records_are_appended_with_time_and_source`
- `test_a_record_over_16kb_is_dropped_and_invalid_json_is_refused`
- `test_records_are_limited_to_50_per_second`
- `test_a_run_stops_accepting_records_at_the_total_limit`
- `test_status_reload_and_note_reach_the_page_in_restart_mode`
- `test_rerun_mode_sends_status_but_never_reload`
- `test_native_or_unwatched_runs_get_no_status`
- `test_old_notes_are_not_replayed_on_connect`

### backend/tests/test_project_lab_live_supervisor.py

目的: Project Lab の見張り役 `app.project_lab.live`（見張りモードの本体）。 目的: - 保存のたびに build → command を回す。まとめて 1 回（debounce）、build が失敗したら command を起こさず failed、rerun は最後まで流して exited と exit_code、restart は前の子を止めてから起こす。 - `.controldeck/` などの変更では回らない（状態ファイル自身の書き込みで回り続けない）。 - glob の当たり方（paths・ignore、`/` を含まない pattern はどの深さにも当たる）。 根拠: 2026-11-21 の設計（Vite 以外の Web・Python・C++ でも、保存したら結果をすぐ確かめる）。 状態ファイルへの書き込みを見張ると無限に回るので、常に見張らない場所を決めている。 実際に watchfiles と子プロセスを使う（本物の systemd・podman は使わない）。子は偽の python スクリプト。

- `test_rerun_runs_to_the_end_and_reports_exit_code`
- `test_a_burst_of_saves_runs_build_and_command_once`
- `test_a_failed_build_never_starts_the_command`
- `test_restart_stops_the_previous_child_before_starting_again`
- `test_changes_under_controldeck_and_build_dirs_do_not_loop`
- `test_ignore_patterns_keep_listed_files_from_triggering`
- `test_glob_matching_rules`

### backend/tests/test_project_lab_publish.py

目的: 静的サイト公開で、出してはいけない物が出ないことを守る。 公開は取り消しても索引や cache に残る。ダウンロードなら手元で気づけば済むが、 ここは気づいた時点で手遅れになる。選別が export と同じ規則を使い続けること、 index.html の無い場所を公開しないことをテストで固定する。

- `test_detect_directory_prefers_the_built_site`
- `test_detect_directory_falls_back_to_project_root`
- `test_resolve_target_refuses_to_leave_the_project`
- `test_plan_uses_the_same_exclusions_as_download` — 公開経路にだけ緩い判定を置くと、緩い方から漏れる。
- `test_publish_refuses_without_an_index`
- `test_publish_refuses_when_gh_is_not_logged_in`
- `test_publish_rejects_an_unknown_visibility`
- `test_publish_pushes_force_and_never_puts_a_token_in_the_remote`
- `test_publish_stages_only_selected_files_and_adds_nojekyll` — staging の中身を、git が走る直前に覗いて確かめる。
- `test_unpublish_disables_pages_and_removes_the_branch` — 公開を取り下げると URL が 404 になり、中身も残らないこと。
- `test_unpublish_tolerates_an_already_disabled_site` — 既に止まっているものを止め直しても失敗させない（404 は想定内）。
- `test_unpublish_refuses_when_nothing_is_published`
- `test_unpublish_still_works_when_pages_cannot_be_deactivated` — public repository は API から Pages を止められない。
- `test_unpublish_empties_the_branch_when_it_cannot_be_deleted` — 公開用 branch が既定ブランチだと消せない。
- `test_republish_reuses_where_and_how_far_it_was_published`
- `test_republish_refuses_when_nothing_is_published`
- `test_republish_refuses_an_unreadable_record` — 記録が壊れていたら黙って既定へ倒さない。public で出す事故を作らない。

### backend/tests/test_project_lab_team_view.py

目的: 目的: Project Lab から、プロジェクト（CodeDEV の中のフォルダ）が Nexarch の AI チームの作業場所なら、チームの状態・ 仕事・チームのブランチの変更ファイルと差分を読めること。差分は変更ファイルの一覧にあるものだけ。 根拠: 2026-11-28 利用者「チームの作業場所を設定したと思うんだけど、プロジェクトラボでその成果物とか見れないんでしょうか。 見れるようにしてほしい」。チームの成果は作業場所の中の別のブランチ（nexarch/<チーム>）にあり、Project Lab の ファイルの一覧（元のブランチ）には出ていなかった。

- `test_summary_lists_changed_files_and_tasks`
- `test_file_diff_only_for_changed_files`

### backend/tests/test_project_tmp_cleanup.py

目的: OpenCode の箱の /tmp（data/sandboxes/project-tmp）の自動の片付け。実際の置き場は触らず、一時の置き場だけで確かめる。 目的: 使われていない下書き（作業場所が消えた・7 日使われない・試験の一時）だけを消し、使われているものと外のものは消さないこと。 根拠: 2026-11-29 本番の置き場 67 個・12.9 GiB（大半は箱の中の pytest-of-*）が溜まっていた。

- `test_cleanup_deletes_only_unused_scratch_and_keeps_live_projects` — 目的: 消す条件（作業場所が消えた・7 日使われない・試験の一時だけ）を満たすものだけを消し、使われているものは残すこと。
- `test_plan_is_read_only_and_symlinks_are_not_followed` — 目的: plan は何も消さない。置き場の中のリンクは辿らず、root の外を消さない。
- `test_mark_used_records_origin_once_and_task_is_registered`

### backend/tests/test_project_view_websocket.py

目的: Project Lab の preview の鍵の入口と、WebSocket（HMR）の中継。 目的: - preview は sandbox の iframe（生まれが null）で開くので Cookie を送れない。URL の run ごとの鍵で通し、 鍵が違う・終わった run は通さない。ControlDeck の Cookie・Origin は上流へ渡さない。 - WebSocket は上流と双方向に中継し、サブプロトコル（Vite の vite-hmr）・文字・binary・close code を通す。 - command に {base} を渡した run は、接頭辞を付けたまま上流へ送る（Vite の --base で HMR が同じ接頭辞へ来る）。 根拠: 2026-11-21 実測。前の preview では、sandbox の中の Vite は module script が CORS で 1 本も読めず、 HMR はサイトの根元 ws://host/ へ繋ぎに来て 403 だった。

- `test_websocket_relays_messages_subprotocol_and_close`
- `test_websocket_rejects_wrong_token_and_finished_run`
- `test_websocket_keeps_prefix_when_command_has_base`
- `test_token_http_route_needs_no_cookie_and_allows_null_origin`
- `test_launch_fills_base_but_does_not_record_the_token` — {base} は run の番号が決まってから埋める。記録（command_json）には鍵を残さない。

### backend/tests/test_protection.py

目的: 守るデータ（自分のアイデア・案件・規格）をローカル LLM だけに限る守り（knowledge/protection.py）。 目的: - allowed_for / 横断検索: 規格・patents の分野の非公開の文書は、会話に結び付けた（bound）例外でもクラウドへ返さない。 公開・一般の bound は今までどおり。 - G1: 守るコレクションを使う LLM の呼び出し（HyDE・グラフ構築・ワークフローの LLM ノードとエージェント・Deep Research の RAG 源）は、接続先がローカルでなければ LLM を呼ぶ前に断る。ローカルなら通る。守らないコレクションは今までどおり。 - G2: 会話で守るデータがモデルへ渡ったら、会話に秘密の印が自動で付き（監査つき）、次の送信でクラウドのモデルを選んでも ローカルへ替わる。守らない結果では付かない。 - G6: 機密の要求（confidential）は、外部 URL の直叩きも拒否する。 - G8: 守るデータを含むコレクションは、API・CLI のどちらでも書き出せない。 - G5: 案件の課題などの欄の 25 文字の連続一致で、検索語を外へ送る前に止める。 根拠: 2026-11-29 利用者「新しいアイデアは絶対に外に出してはいけない。…AI アシスタントがロックされた時はローカル LLM 以外は 使えない。規格データも外に出してはいけない」。docs/ISSUES.md の G1〜G8。

- `test_allowed_for_never_gives_protected_docs_to_cloud_even_when_bound`
- `test_cross_search_for_cloud_drops_protected_docs_in_bound_collections`
- `test_protected_collection_definition`
- `test_hyde_and_graph_refuse_before_calling_the_llm`
- `test_workflow_llm_node_and_agent_are_local_only_after_reading_protected_collection`
- `test_deep_research_rag_source_requires_local_llm_and_runs_without_external_sources`
- `test_confidential_request_refuses_external_url_direct`
- `test_bulk_export_refuses_collections_with_protected_docs_api_and_cli`
- `test_survey_source_covers_problem_solution_effect_embodiment_notes_title_and_idea`
- `test_unlocked_unverified_conversation_never_reads_protected_data` — An unverified endpoint still sees only public Knowledge.
- `test_managed_model_reads_matched_knowledge_and_locks_only_when_protected`
- `test_locked_conversation_reads_protected_data_with_the_local_model` — 「全範囲」（ロックした会話）では、ローカルのモデルへ守るデータを渡す。
- `test_auto_lock_is_one_way_and_not_applied_twice` — 自動の印は既存の秘密の印（confidential_at・解除不可）。付いた会話の次の送信は既存の仕組み
- `test_public_patent_publications_from_apis_are_not_protected` — 公式 API・フィードから取った公報は公開として保存し、守るデータにしない（外へ出てよい）。
- `test_workflow_refuses_egress_nodes_after_reading_protected_data` — 守るデータを読んだ実行では、許可の一覧に無いノード（HTTP・Webhook・ダウンロード・スクレイピング・SSH・Python・
- `test_engine_calls_the_protected_gate_before_every_node` — engine の 1 ノードの実行の入口が、実行の前に refuse_after_protected を呼ぶこと（入口を通らない道を作らない）。
- `test_send_unlocked_local_book_then_reject_cloud_followup_without_managed_runtime`
- `test_queued_chat_aborts_before_driver_when_live_context_is_gone`
- `test_research_autosave_is_sticky_private_and_stops_after_deletion`
- `test_deletion_after_private_tool_does_not_autosave_generation`
- `test_cold_private_chat_cancel_leaves_terminal_row`

### backend/tests/test_public_standards.py

目的: FAA・DoD（配布区分 A）の公開規格の取り込み（web_collector/public_standards・knowledge/public_standards・standards_license の faa/dod）。 目的: - 番号（AC 20-115D・MIL-STD-810H・FAA Order 8110.4C）を規格の識別子（版つき）として読めること。 - 判定表: FAA・DoD の公開文書は保存可・AI 利用可（instrument=us_gov_public）。DoD は配布区分 A 以外だと断る（メタデータのみ）。購入品（ISO など）は変わらない。 - 入口（intake）は us_gov_public を公開（守る資料にしない）とし、ISO などの規格は従来どおり守る側。 - FAA の一覧・詳細、ASSIST の検索結果・詳細（改訂履歴の配布区分とダウンロードの token）の HTML を読めること。最新の版が A でない文書は取らない。 - 輸出管理・CUI・配布区分 B〜F の印を最初のページで見つけること。要約の JSON を読めること。 評価: 固定の見本の HTML・文字列だけ（外へは通信しない）。 根拠: ~/ControlDeck-評価/2026-12-02-FAA・MILの公開規格の取り込み.md（robots・規約の確認と 10 件の取り込み）。 対象: file:backend/app/web_collector/public_standards.py, file:backend/app/knowledge/public_standards.py, file:backend/app/knowledge/standards_license.py, file:backend/app/knowledge/biblio.py

- `test_gov_designations`
- `test_license_faa_and_dod`
- `test_intake_makes_us_public_not_protected`
- `test_parse_faa`
- `test_parse_assist`
- `test_assist_skips_notices`
- `test_assist_refuses_non_a`
- `test_export_mark_and_summary_json`
- `test_register_does_not_refuse_long_documents` — 利用者の依頼（2026-12-02）「何がきても全ページ読めるようにして」。MIL-STD-810H（1,107 ページ）が登録の段の
- `test_public_standards_describe_figures_with_local_vlm` — 利用者（2026-12-02）「公開規格は VLM 有効にして」。登録の段と表の読み直しの Job で図の説明（手元の VLM）を切らない。

### backend/tests/test_python311_syntax.py

目的: 対応する一番古い Python（3.11）で読めない書き方が、混ざっていないこと。 目的: 開発の Mac と PC は Python 3.12 なので、3.12 で入った書き方をしても手元の全試験は通り、3.11 の人の所で起動に失敗する。 根拠: 2026-12-26、調査の f-string の式の中の `\s` が main に入り、CI（3.11）だけが 4 件の読み込みエラーで見つけた。 対象: backend/app・backend/tests・scripts の .py 全部。下限は backend/pyproject.toml の requires-python。 評価: 3.11 の文法で読めること。加えて、ast が見分けない f-string の新しい書き方（式の中の \・外と同じ引用符・コメント・改行）が無いこと。

- `test_every_file_can_be_read_by_python_311`
- `test_the_check_tells_new_syntax_from_old`

### backend/tests/test_radiance_runtime.py

目的: Radiance runtime: registration, launch command, lifecycle and routing.

- `test_registration_validates_and_lists`
- `test_lifecycle_flags_change_while_running_but_launch_settings_do_not`
- `test_launch_args_are_fixed_and_loopback_only`
- `test_starting_radiance_frees_the_other_large_models`
- `test_gateway_auto_uses_radiance_when_selected`
- `test_requests_to_a_radiance_port_use_the_radiance_provider`
- `test_runtime_policy_and_feature_know_radiance`
- `test_thinking_defaults_reach_the_server`
- `test_starting_strata_frees_a_resident_llama_chat_model` — Strata does not fit beside Qwen3.8-27B on the R9700: its start must free it too.
- `test_long_context_uses_yarn_and_memory_options` — Past the training context YaRN is set; i8 / memory saver / RAM offload reach the file.
- `test_qwen4_config_streams_ple_from_disk_without_yarn` — 目的: Qwen4 は PLE の表（19 GiB）をディスクから流し（VRAM に載らない）、1M は元の文脈なので YaRN を付けない。
- `test_qwen4_ram_offload_means_expert_tiered` — 目的: 16 GB の機械向け。Qwen4 の RAM への退避は expert_tiered（host pool 11264 MiB）で、layer_offload にしない。
- `test_qwen4_catalog_has_all_tiers_and_fit_ignores_ple` — 目的: 15 段が実在のファイル名（-1215 付き）で並び、載るかは PLE を除いた VRAM の目安で判定される。

### backend/tests/test_radiance_vram_gate.py

目的: Radiance・Sly-Radiance の起動前の空き VRAM の確認・待ち・OOM のやり直しの試験。 目的: ほかの常駐が GPU を持っている間に起動して VRAM 不足（OOM）で落ちないこと。足りなければ空けて待ち、 上限で足りなければ起動せず理由（何が GPU を持っているか）を残し、OOM で落ちたときだけ 1 回やり直すこと。 unit の SuccessExitStatus=143（SIGTERM の停止を異常に数えない）と、async の中で同期の I/O をしないこと。 根拠: 2026-11-29 の本番の診断（Radiance・Sly-Radiance の起動時 torch.OutOfMemoryError・docs/ISSUES.md）。 GPU・podman・本番のモデルには触れない（空きも常駐も偽物）。

- `test_enough_room_starts_at_once_without_releasing`
- `test_short_of_room_frees_then_starts`
- `test_waits_until_vram_returns_and_shows_it_while_waiting`
- `test_times_out_without_starting_and_names_the_holder`
- `test_the_shortage_is_the_reason_until_there_is_room` — 目的: 起動できなかった理由に、書き留めたメモリー不足を出す。空きができた後の別の失敗には、前の理由を出さない。
- `test_oom_on_start_retries_once_then_succeeds`
- `test_oom_twice_gives_up_after_one_retry_and_records_it`
- `test_old_oom_in_the_log_is_not_a_reason_to_retry`
- `test_a_slow_start_is_left_running_on_linux` — 目的: Linux では、起動が時間切れになってもサーバーを止めず、呼び手の上限どおりに返すこと（Mac の MLX だけが止める）。
- `test_unreadable_gpu_does_not_block`
- `test_unit_treats_sigterm_exit_as_success`
- `test_required_bytes_per_runtime`
- `test_real_card_reader_picks_the_biggest_card`

### backend/tests/test_rag_db_nodes.py

目的: 目的: RAG（取り込み・検索・再ランク）と DB ノードが、実装の約束（CPU/GPU の使い分け・時間の上限・安全な SQL）を守ること。 評価: RAG の build→query、チャンク分け、コレクション名の脱出拒否。再ランクは選択に従い、CPU を優先し、上限で切って検索順に戻る。GPU の reranker は embedding より先に起こし VRAM を確認し、LLM のロード前に helper を解放。会話の資料は小さければ全文を渡す。DB ノードは DML だけで sqlite のパスは根の中。 対象: feature:workflows, feature:knowledge, file:backend/app/workflows/nodes.py

- `test_chunkers`
- `test_rag_build_and_query` — 埋め込みをモックして build → query のコサイン検索を確認する。
- `test_rag_invalid_collection` — コレクション名でパスを抜けられないこと（保存先・グラフのファイル名に使うため）。
- `test_db_query_sqlite`
- `test_db_query_rejects_non_dml`
- `test_db_query_sqlite_path_must_be_in_root`
- `test_workflow_api_accepts_rag_db_nodes`
- `test_chat_rerank_gives_up_after_its_budget_and_keeps_search_order` — 会話の回答前の再ランクは上限（3 秒）で打ち切り、検索の順のまま返す。打ち切りは自己診断に出る。
- `test_small_conversation_materials_are_given_whole_without_search` — 会話の資料が小さければ探さずに全部、文書の順で渡す（並べ替えも埋め込みも使わない）。保存時に入っていた
- `test_cpu_reranker_is_preferred_and_its_scores_do_not_gate` — CPU の reranker が導入済みなら GPU の reranker より優先し、上位の件数で選ぶ（点数の門で切らない）。
- `test_cpu_reranker_failure_keeps_search_order` — CPU の reranker が失敗しても会話を止めず、検索の順で返す。失敗は自己診断に出る。
- `test_rerank_query_carries_the_previous_topic` — 会話の資料の並べ替えには、直前の発言（後ろ 300 字）を質問の前に添える。最初の発言はそのまま。
- `test_cpu_rerankers_are_installed_and_chosen_in_models` — Models の「Embed / Reranker」で CPU の reranker（速い xsmall・高精度 ruri）を導入・選択する。
- `test_large_conversation_materials_are_searched_only_when_the_message_points_at_them` — 大きい会話の資料は、発言が資料・前に調べたもの・詳しい内容を指すときだけ探す。挨拶・お礼・雑談では探さない。
- `test_rerank_follows_the_selection` — 選んだものを並べ替えに使う: none は並べ替えず検索の順、gpu は CPU が入っていても GPU（llama.cpp）を使う。
- `test_gpu_ruri_is_preferred_and_falls_back_to_cpu` — GPU の ruri（fp16、MIGraphX）が入っていれば、自動では会話にも Knowledge にも使う（精度も速さも最良）。
- `test_install_endpoint_actually_runs_the_job` — 導入の API はジョブを実際に走らせる。根拠: 2026-11-20 本番 v0.87。同期関数で受けていたためイベントループが無く 500
- `test_gpu_preset_uninstall_removes_registration_and_file` — GPU の埋め込み・reranker（llama.cpp のプリセット）のアンインストール: 登録を消し、GGUF も消す。
- `test_gpu_helpers_are_released_before_an_llm_loads` — LLM を GPU に載せる前に、GPU の補助（GPU の ruri・GPU に載った埋め込み / reranker）を止める。CPU だけのものは止めない。
- `test_gpu_reranker_starts_before_embedding_and_checks_vram` — 資料の検索では GPU の ruri を埋め込みより先に起動する（ruri は全部を GPU に載せないと動かないが、bge-m3 は空きに
- `test_cpu_llama_helpers_never_touch_the_gpu` — n_gpu_layers 0（CPU）の llama.cpp には --device none を付ける。付けないと大きな計算を自動で GPU へ回す
- `test_embedding_start_brings_up_the_gpu_reranker_first` — GPU の埋め込みを載せる前に、GPU の reranker（ruri）を先に載せる。LLM を載せる前は両方を止める。
- `test_db_url_cannot_open_what_files_refuses` — 目的: 接続 URL の書き方に依らず、SQLite のファイルは Files の決まりを通る。
- `test_db_path_is_opened_exactly_as_checked` — 目的: 確かめた場所と、本当に開く場所が同じ（名前の ? や # より後ろが、設定として読まれない）。
- `test_ordinary_sqlite_urls_and_odd_names_still_open`

### backend/tests/test_ratelimit.py

目的: 目的: 失敗した試行のレート制限が、記録する鍵の数に上限を持つこと。 評価: 失敗回数の limiter の鍵の数が有界。 対象: feature:auth-access, file:backend/app/security

- `test_failed_attempt_limiter_bounds_key_count`

### backend/tests/test_reader_harness.py

目的: 読み取りハーネス（knowledge/reader/）の試験。目的と根拠（利用者 2026-12-02）: - 「論文や本も取り込めるように。規格や特許と同じ読み取り器具で。共通部分を共通化し、一度の改善で全体に適用」→ 段の記録・profile の表・古い入口が同じ結果。 - 「グラフの点数の分解能を高く・標準偏差 5% 以下」→ 較正＋ベクター／画素の数値化の誤差が軸の幅の 5% 以下（合成の既知の関数）。 - 「図表の取り方は複数手法を用意し、ものごとに精度確認の後に選ぶ」→ 点数で選ぶ・届けば止める・VLM は最後・印の付いた方法は選ばない。 - 「図が崩れていた場合個別に再変換できるように」→ 版の積み・採る・戻す・他の断片を壊さない。 - 守る資料（local_only など）は全段で VLM に渡さない（判定は pdf_tables.vlm_permitted / meta.policy を読むだけ）。

- `test_calibration_and_vector_digitizing_are_within_5_percent`
- `test_log_axis_is_calibrated_in_log_space_and_raster_tracks_the_color`
- `test_graph_pages_are_found_by_caption_lines_and_layout_figures`
- `test_points_are_checked_against_the_text_layer_and_formulas`
- `test_choose_stops_at_the_first_method_that_reaches_the_bar_and_vlm_is_last`
- `test_method_stats_reorder_methods_by_subject`
- `test_ingest_records_stages_and_graph_chunks_and_reread_is_idempotent`
- `test_protected_documents_never_reach_the_vlm_in_any_stage`
- `test_block_versions_adopt_revert_flag_do_not_touch_other_chunks`
- `test_stage_versions_and_rules_stay_in_step`
- `test_profiles_are_one_table_and_old_entrances_are_thin`
- `test_paper_profile_extracts_the_fields`
- `test_paper_title_ignores_the_rotated_arxiv_margin_stamp` — 2026-12-02 実物の arXiv 3 件の評価で、余白に縦に入る「arXiv:… [cs.CL]」が題名として取れた不具合（回転した文字を外す）。
- `test_paper_policy_is_decided_at_intake_public_only_when_the_license_is_known`
- `test_paper_and_book_intake_defaults_match_the_policy_sheet` — 扱いの既定は判定シート（knowledge/policy_sheet.py）の行と同じ。入口（register.admit_for → intake）の値がシートとずれたら落ちる
- `test_epub_is_read_with_the_standard_library_and_split_by_chapter`
- `test_book_pdf_is_split_by_chapter_from_the_toc`
- `test_reader_api_requires_permissions_and_reports_counts`
- `test_hand_edits_survive_a_reread_and_flags_keep_a_method_out` — 読み直し（取り込み直し）で、採った版・崩れているの印・版の履歴が消えない（利用者の手の直しは新しい読みより優先）。
- `test_flag_alone_makes_the_reread_pick_another_method`
- `test_edits_without_a_matching_figure_are_kept_in_the_meta_and_reported`
- `test_lines_riding_the_axis_frame_and_gridlines_are_not_lost` — 線が軸の枠・グリッドに重なる区間を取りこぼさない（利用者 2026-12-02「図 14 の不足電圧の 0 V の部分が抜けていた」）。
- `test_classification_rules_separate_graph_diagram_and_table_inside_figures` — 表と誤認された罫線（グラフの枠の中・図の中の箱）は表にしない。グラフの中の数値の表は表も残す（利用者 2026-12-02）。
- `test_table_read_by_vlm_that_is_really_a_diagram_is_not_a_table` — VLM が「表ではなく流れ図」と分類したら、表として保存・検索しない（block.not_table）。分類は block に残る。
- `test_eye_button_classifies_first_then_reads_by_kind_and_adopt_revert` — 👁️（method=vlm_full）: graph_with_table はグラフと表を別の部品で返す・採ると断片が入れ替わり、戻すと元へ戻る・ページ全体も同じ道。
- `test_eye_button_never_sends_protected_documents_to_the_vlm`
- `test_eye_result_survives_a_reread_of_the_document`
- `test_layout_reports_whether_the_eye_button_is_allowed`
- `test_auto_spec_ignores_colored_text_outside_the_plot_frame` — VLM を使えない文書の曲線の色は軸の枠の内側だけで数える（704F はページ下に青いリンク文字があり、曲線の色と取り違えて 17 枚が取れなかった）。
- `test_numeric_table_inside_a_graph_frame_is_rescued_without_the_vlm` — 規則が「グラフの罫線」と分類した中の数値の表（704F p.22 の負荷と不平衡の表型）は、文字の座標の格子で取り戻して表も残す。
- `test_row_count_check_flags_a_table_cut_short` — 行数の照合（利用者 2026-12-02「表の行が途中で切れる」）: 文字層にある数値の行が表に入っていなければ警告と未確認の印・断片にも書く。

### backend/tests/test_rebuild_position.py

目的: 軽量な原本（位置どおり）の行の位置合わせ（行ごとに元の bbox の幅・高さを持つ）。 目的（利用者 2026-12-04「2 段組みは直ったが、文字の位置が少しずれる。行が元より横に長く、右の段へはみ出す」）: - layout の各行に、元の bbox の幅（ページ幅に対する %・data-lw）と、bbox の高さに合わせた line-height を付ける。 ブラウザのフォントの実幅は PDF と違うので、描いたあとの横の縮尺（scaleX）は frontend（fitRebuildLines）が測って付ける。 - 行の左端 + 幅がページの右端を越えず、2 段組みの左の段の行の右端が右の段の行の左端を越えない（溝を保つ）。 - flow（読む順）には位置の属性を付けない。 根拠: pdf.js のテキスト層と同じ考え方。2 段組みの PDF は test_two_column と同じく試験の中で作る（権利の問題が無い）。 実ブラウザでの幅・重なりの検査は frontend/e2e/knowledge-rebuild.spec.ts の評価用の試験。

- `test_each_line_carries_original_width_and_stays_in_page`
- `test_left_column_lines_end_before_right_column_starts`
- `test_flow_mode_has_no_position_attributes`
- `test_original_line_rects_do_not_overlap` — 利用者の合格基準（行どうし・段どうしが重ならない）。元の bbox が重ならないので、bbox に収めれば重ならない。

### backend/tests/test_relay_upstream_errors.py

目的: 目的: ノード・ランタイムが返した 4xx（長さ超過 400・混雑 429）を、502 にまとめず code・message つきで Add-on まで渡すこと。 評価: context_length_exceeded は 400 のまま n_prompt_tokens・n_ctx を持つ。429 は Retry-After つき。5xx 相当・形不明は従来どおり 502。入力の本文は返さない。 根拠: 2026-12-20 本番で TaleForge の話者判定が 32 回 502 で断られ、理由が記録に残らず同じ要求を再送し続けた。 対象: feature:addons, feature:llm-gateway, file:backend/app/addon_runtime/ai.py, file:backend/app/models_mgmt/node_router.py

- `test_upstream_error_fields_keeps_only_safe_items`
- `test_complete_failure_passes_400_with_code`
- `test_complete_failure_429_has_retry_after_and_others_stay_502`
- `test_node_relay_keeps_4xx_body_and_retry_after`

### backend/tests/test_release_assets.py

目的: GPUランタイム配布物の取得・検証・展開（ネットワーク不要な部分）。

- `test_extract_keeps_layout_and_finds_binary`
- `test_extract_rejects_path_traversal`
- `test_extract_rejects_links_pointing_outside`
- `test_extract_keeps_soname_symlinks` — 共有ライブラリの soname リンクは配布物に必ず含まれる。壊さず展開する。
- `test_extract_rejects_unknown_format`
- `test_download_verifies_published_checksum`
- `test_checksums_parse_only_wellformed_lines` — SHA256SUMS は壊れた行を含みうる。読める行だけを採り、例外にしない。
- `test_prune_versions_keeps_requested`
- `test_relink_swaps_target_in_place`

### backend/tests/test_release_bundle_feature.py

目的: 目的: リリース bundle（署名つきの機能配布）の導入・切替・ロールバックが、署名・版・信頼できる host を守ること。 評価: 署名は版も対象で、古い版を新しい版として出せない。別鍵・別機能・改竄した manifest は拒否。catalog の URL は信頼できる host に限る。並置して導入し原子的に切り替える。provision は smoke の前に管理環境で動き、失敗や新しい健康の失敗は現行へ戻す。lifecycle の環境に host の秘密を引き継がず、Add-on の登録簿を有効・無効に連動させる。 対象: feature:features-registry, file:backend/app/features

- `test_release_bundle_installs_side_by_side_and_switches_atomically`
- `test_failed_new_health_rolls_back_current_and_addon`
- `test_unsafe_archive_never_changes_current`
- `test_same_version_reinstall_repairs_service_and_addon`
- `test_provision_runs_before_smoke_with_the_managed_environment`
- `test_lifecycle_environment_does_not_inherit_host_secrets`
- `test_lifecycle_errors_are_normalized`
- `test_failed_provision_does_not_change_current`
- `test_release_bundle_status_uses_live_service_health`
- `test_release_bundle_enable_disable_controls_addon_registry`
- `test_catalog_url_rejects_untrusted_host`
- `test_feature_job_api_rejects_caller_supplied_source`
- `test_a_release_signed_by_the_publisher_needs_no_catalog_edit`
- `test_a_tampered_manifest_is_refused`
- `test_a_signature_from_another_key_is_refused`
- `test_a_correctly_signed_release_cannot_be_passed_off_as_another_version` — 署名だけでは足りない。digest 単体に署名すると、正しく署名された古い版を
- `test_a_signed_release_for_another_feature_is_refused`
- `test_an_entry_with_a_publisher_key_requires_the_release_to_be_signed`
- `test_sonicforge_catalog_uses_the_generic_signed_release_contract`

### backend/tests/test_release_bundle_publisher_hardening.py

目的: 目的: リリース bundle の署名つき manifest と取得物の検証が、厳密であること（identity・digest・size・版の順序）。 評価: manifest は identity・digest・size を結び、余計な項目・不正な署名・別の公開鍵・正規 JSON でないものを拒否。大きな取得の前に署名を認証し、size を digest より先に確認し、改竄を拒む。降格は順序のある版で判定し、順序づけできない版は fail-closed、prerelease は stable を置き換えない。 対象: feature:features-registry, file:backend/app/features

- `test_signed_manifest_binds_exact_identity_digest_and_size`
- `test_signed_manifest_rejects_identity_mismatch`
- `test_signed_manifest_rejects_extra_fields_even_when_signature_is_valid`
- `test_signed_manifest_requires_mediaforge_canonical_json`
- `test_signed_manifest_rejects_wrong_publisher_key`
- `test_signed_manifest_rejects_malformed_signature`
- `test_downloaded_artifact_checks_signed_size_before_digest`
- `test_downloaded_artifact_rejects_tamper`
- `test_signed_metadata_is_authenticated_before_large_download`
- `test_downgrade_uses_ordered_versions`
- `test_prerelease_cannot_replace_stable_release`
- `test_unorderable_changed_version_fails_closed`

### backend/tests/test_release_check.py

目的: Release の前の関門 `./deck.sh release-check`（app.maintenance.release_check）の呼び分けと判定。 目的と根拠: 2026-11-29、v0.223 で更新の確認そのものが壊れたのに、試験は読み込み済みの応答の模擬で見逃した。本物の GitHub への 読むだけの通信は命令の実行時だけで、ここでは「どの既存の関数を呼ぶか」「1 つでも失敗したら不合格か」「何もダウンロードしないか」を 模擬で確かめる。

- `test_probes_cover_self_update_every_addon_and_every_runtime`
- `test_probes_call_the_existing_functions_and_pass`
- `test_any_failure_fails_the_gate_and_names_the_cause`
- `test_strata_error_state_is_a_failure`
- `test_main_rejects_arguments_and_returns_exit_code`
- `test_addon_probe_checks_published_target_without_changing_install_target` — Apple Silicon からも Linux 配布物を調べ、実際のインストール先は変更しない。

### backend/tests/test_remote_desktop.py

目的: 目的: リモートデスクトップ（guacd 経由）の接続の管理とプロトコルの処理が、正しく安全に動くこと。 評価: 接続の CRUD で password が暗号化される。権限が要る。guacd の命令の encode・部分/複数の parse・パラメーター構築・模擬 guacd との握手。TCP の開閉の判定。 対象: feature:remote, file:backend/app/remote_desktop

- `test_encode_instruction`
- `test_instruction_parser_partial_and_multiple`
- `test_parser_multiple_in_one_feed`
- `test_build_guacd_params`
- `test_password_is_encrypted`
- `test_handshake_with_mock_guacd` — ローカルにモック guacd を立て、select→args→connect の流れを検証する。
- `test_connection_crud_api`
- `test_endpoint_available_reports_open_and_closed_tcp_ports`
- `test_remote_requires_permission`

### backend/tests/test_remote_desktop_toggle.py

目的: リモートデスクトップの有効・無効の切り替え（設定、ControlDeck 側の強制、特権補助の enable/disable）を守る。 目的: - 設定 remote_desktop.enabled は settings.manage だけが変えられ、監査に残り、既定は有効（今までどおり）。 - オフのとき、ControlDeck のリモートの API と WebSocket は断られ、/api/v1/meta の enabled_features から "remote-desktop" が消える（ナビ・ホームのアイコン・/remote の画面はこれで出し分ける）。オンで戻る。 - オフ/オンで xrdp 本体と sesman に stop+disable / enable+start を補助経由で送る。補助や一覧が古いときは 設定は保存し、「補助の更新が要ります」を結果に返す（失敗を隠さない）。 - 補助（helper）の system-service が enable/disable を受け付け、一覧に無い id・不正な action を断る。 subprocess はモックで、本物の xrdp は止めない。 根拠: 利用者の依頼（2026-11-21）「リモートデスクトップは一旦停止する。設定に有効・無効のボタンを。オフになったら 通信・サーバーの起動・ホームのアイコンも消す」。特権の操作に関わる（L2）ので、強制の場所ごとに固定する。

- `test_default_is_enabled_and_meta_lists_it` — 既定は有効。meta の enabled_features に remote-desktop が出る。
- `test_disable_stops_server_blocks_api_and_hides_feature_then_enable_restores` — オフで xrdp を stop+disable、リモートの API・WebSocket は 403、meta から消える。オンで戻る。
- `test_old_helper_or_catalog_saves_setting_and_reports_update_needed` — 補助・一覧が古いときは設定を保存し「補助の更新が要ります」を返す。本物の失敗は隠さない。
- `test_permission_and_audit` — 不正な入力の拒否、監査（enable/disable）、未認証の拒否。
- `test_builtin_catalog_defines_both_xrdp_units` — `./deck.sh service` が書く一覧に xrdp と sesman が入る。
- `test_helper_accepts_enable_disable_and_rejects_unknown` — 補助が enable/disable を受け付け、一覧に無い id・不正な action を断る（subprocess はモック）。
- `test_isolated_instance_never_touches_the_machine_service` — 検証用インスタンスは機械の xrdp を操作しない。

### backend/tests/test_remote_teams.py

目的: ほかの機械で動かしている Nexarch のチーム（借りる側）の試験。 目的: 会話で作った依頼書を推論 PC へ任せ、進み具合・質問・変更を、手元のチームと同じ板・同じ操作で扱えること。通信が切れても、両側が起動し直しても、 2 度走らせず・取りこぼさず・利用者の作業場所を壊さないこと。 評価: 約束（docs/remote-teams.md）どおりに答える偽の貸す側（127.0.0.1 の HTTP。束の受け渡しは本物の git）へ、本物の通信の部品で頼み、板・手元の git・届いた要求を見る。 対象: file:backend/app/commander/remote_teams.py, file:backend/app/commander/team_machines.py, file:backend/app/commander/team_copy.py, api:GET /api/v1/commander/team-machines, api:PUT /api/v1/commander/settings/team-machine, api:POST /api/v1/commander/teams/{team_id}/draft/start 根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」。任される側は test_lent_teams.py。

- `test_from_draft_to_landed` — 目的: 下書きを任せると束が届き、質問・変更・成果物・取り込み・閉じて片付くまでが、手元のチームと同じ操作で通ること。
- `test_wakes_a_sleeping_machine_and_shows_the_steps` — 目的: 寝ている機械を選んでも、起こしてから任せ、途中の段が札に出ること。
- `test_the_same_request_twice_makes_one_team` — 目的: 頼んだ返事が届かなくても、2 つ目のチームを作らないこと。
- `test_a_cut_line_is_shown_and_continues_after_a_restart` — 目的: 通信が切れてもチームは動き続け、札に「つながりません」と出し、戻ったら・起動し直しても続きから写すこと。
- `test_the_card_recovers_as_soon_as_the_line_is_back` — 目的: 線が戻ったら、相手に変化が無くても、すぐ「つながりません」を消すこと。
- `test_restart_while_starting` — 目的: 始めている途中で AONEXIS を起動し直しても、2 つに増えず、下書きにも戻らず、続きから始まること。
- `test_refusals_come_back_to_the_draft` — 目的: 任せられなかったら、直した文を残して下書きに戻り、理由が札に出ること。
- `test_only_a_machine_at_hand_gets_the_folder` — 目的: 作業場所の中身を渡すのは、手元の機械だけ。許可が無い機械は、選ぶ所にも出さないこと。
- `test_default_and_recommended_machine` — 目的: 既定の機械を選べ、この機械にリーダーになれる CLI が無い時は、動かせる機械を勧めること。
- `test_revoked_or_forgotten_team_stops_here_too` — 目的: 相手が許可を取り消した・片付けたチームを、いつまでも「実行中」にしないこと。受け取った変更は残ること。
- `test_stop_before_it_starts` — 目的: 送っている途中でも止められ、下書きに戻ること。
- `test_bad_changes_and_outputs_are_refused` — 目的: 相手から来た物を信じず、作業場所の外・.git へ書かず、受け取れない変更は理由を出すこと。
- `test_next_team_sends_only_the_difference` — 目的: 同じ作業場所から続けて任せるとき、全部を送り直さないこと。相手が前の物を失っていたら、初めから送り直すこと。
- `test_folder_without_git` — 目的: git でない作業場所も任せられ、できた物がそのまま入ること。鍵がある時は、git にする前に断ること。
- `test_board_and_settings_of_a_far_team` — 目的: 画面の操作のうち、動いている機械で行う物は届き、板を手で動かす物は理由つきで断ること。
- `test_the_assistant_uses_the_same_tools` — 目的: 会話のアシスタントの道具が、チームがどちらで動いていても同じ名前・同じ形で使えること。
- `test_mirror_keeps_the_board_readable` — 目的: 相手の版が違う・壊れた写しでも、手元の一覧が落ちないこと。守りは相手の返事で弱まらないこと。

### backend/tests/test_research_arrange.py

目的: 書けた一覧を整える段（同じ事実を寄せる・役に立たない行を外す・観点を移す）と、「分からない事と次に掘る所」の決まりの試験。LLM は偽物。 目的: (1) 返事の番号だけを読み、壊れた返事・外しすぎの返事では一覧を変えないこと。(2) 残す行に無い数値を持つ行は寄せないこと（情報を減らさない）。 (3) 寄せた行の出典は、その資料の文が残す文を支えると確かめられたときだけ付き、確かめられなければ元の行が残ること。(4) 照合の回数が、寄せないときより増えないこと。 (5) 結論は確かめた行をそのまま置くこと。(6) 一覧に無い数値・名前の項目、観点の名前の言い換えだけの項目、資料に答えのある項目を章に載せないこと。 根拠: 2026-12-25 の統合した流れの実測。1 資料 1 行にしたため「DR 補助金は上限 60 万円で 5/29 に終了」が 4 つの観点に並び、結論が全部〔単独の出典〕になり、 「〇〇について、この一覧では分からなかった」だけの項目が出た。 対象: file:backend/app/workflows/research_arrange.py, file:backend/app/workflows/research_next.py, file:backend/app/workflows/research_conclude.py, file:backend/app/workflows/research_check.py, file:backend/app/workflows/research_broad.py 評価: 上の 1 つでも破れると落ちる。

- `test_the_reply_is_read_as_row_numbers_only`
- `test_a_broken_or_too_eager_reply_changes_nothing` — 読めない返事・範囲の外の番号・一覧の 2 割を超えて外せという返事は使わない（行を落としすぎると、集めた資料が報告から消える）。
- `test_a_row_is_kept_when_joining_would_lose_its_figures`
- `test_the_same_fact_becomes_one_row_with_the_sources_that_back_it` — 資料 2 は残す文を支えるので出典に足し、行は消える。資料 3 は支えない（終わった日が書かれていない）ので、元の行のまま残る。
- `test_rows_that_explain_a_new_word_are_not_left_out` — 新しい言葉の章の行は、「外す」に挙がっても残す。問いに直には答えないので挙がりやすく、言葉の説明が消えていた（2026-12-25 の実走。MCP の定義の行）。観点の行は外す。
- `test_joining_does_not_ask_more_than_checking_every_row` — 枠が 1 つのとき、寄せる行は「残す文をその資料が支えるか」だけを聞き、自分の文は聞かない。外す行は聞かない。
- `test_a_kept_row_that_turns_out_wrong_does_not_take_the_others_with_it`
- `test_without_checking_only_copies_are_joined` — 照合をしない調査では、残す文が相手の資料の文だけで言い切れるときだけ寄せる（推し量って出典を付けない）。
- `test_the_conclusion_is_made_of_checked_rows_as_they_are` — 目的: 結論の項目を言い切れると確かめられなかったときは、使った行が、文も出典もそのまま結論に置かれ、照合の結果も同じになる。
- `test_an_answer_made_from_rows_is_shown_only_when_the_rows_say_all_of_it` — 目的: 結論が、選んだ行の写しだけでなく、行をつないだ「問いへの答え」になること。行だけで言い切れない答えは出さないこと。
- `test_an_answer_with_a_figure_the_rows_do_not_have_is_never_shown`
- `test_the_question_s_own_items_are_put_to_the_writer_of_the_conclusion` — 目的: 聞かれた事を名前で渡し、1 つ目の項目に問いへの答えを頼む。頼み文は短く保つ。
- `test_forecasts_and_bare_numbers_do_not_fill_the_conclusion` — 根拠: 「続かなかった理由」を聞いた問いで、2030 年の人手の予測が結論に並んだ（2026-12-25 の伏せた採点）。対象: research_conclude.fill。評価: 見込みの行と、単位の無い数値の行は足さない。
- `test_a_reply_that_is_not_a_list_of_answers_is_refused`
- `test_general_remarks_are_not_offered_to_the_conclusion` — 「〜という手法がある」「〜が重要である」だけの文は、結論に置いても何も分からない。値のある文と、確かめた行が足りないときは残す。
- `test_follow_up_questions_written_without_bullets_are_kept` — 目的: 「次に掘る所」（画面の「掘る」ボタンの元）が消えないこと。
- `test_items_with_unknown_figures_or_names_are_not_put_in_the_chapter`
- `test_a_name_in_brackets_is_not_left_at_the_end_of_an_item` — 「…この一覧には無い[観点の名前]」の印は、どの資料も指さないので消す。文の途中のかぎ括弧と、[17] の番号はそのまま読む。
- `test_items_that_only_restate_an_aspect_are_dropped_and_rules_fill_in`
- `test_rows_that_passed_can_be_handed_to_tables_and_graphs` — 表・図の段が使う取り出し口: 確かめられた一覧の行だけを、移した先の観点の名前と、支える資料ごとの文の番号つきで返す。finish() の前でも後でも同じ。
- `test_rows_said_to_be_the_same_are_joined_only_when_they_share_words` — 関係の無い 11 行を「同じ」と答えた返事が実際にあった。語がほとんど重ならない行は、照合に聞かずにそのまま残す。
- `test_rows_that_cannot_be_joined_are_checked_on_their_own_once` — 残す行の「上限60万円」を書いていない資料 2 件は寄せず、元の文のまま照合する。残りどうしをもう 1 度寄せる問いは出さない（1 回の調べで約 5 秒かかり、減る行は 1〜2 行だった。2026-12-25）。
- `test_source_numbers_used_as_words_stay_readable` — 「[5]と[6]とで違う」と書かれた項目から印だけを除くと「ととで違う」になる（実物）。文の中で使った番号は「資料 5」と読める形で残す。
- `test_next_questions_written_without_a_bullet_are_kept` — 「次に掘る所」の行だけ「- 」を付けずに書く返事が 3 回続き、章と画面の「掘る」の元が消えていた（2026-12-25 の実物）。見出しと引用の行は問いにしない。
- `test_rows_about_the_same_fact_stand_next_to_each_other` — 出典を寄せられずに残った行も、残す行のすぐ後に並べる（同じ話が観点をまたいで何度も出るのを防ぐ）。
- `test_an_aspect_is_not_emptied_by_moving_its_rows` — 全部の行をよそへ移せという返事でも、その観点に行を残す。
- `test_an_aspect_whose_rows_were_all_joined_elsewhere_is_named_in_one_line` — 行が全部よそへ寄せられた観点は、見出しごと省き、名前だけを最後に言う（黙って消さず、「見つからなかった」とも書かない）。
- `test_an_aspect_keeps_its_limit_after_rows_are_moved` — 行の上限は、整える段で行を移した後にも効く（2026-12-25 の実走で、移した行が集まって 23 行になった）。入らない行は元の観点に残り、消えない。
- `test_a_heading_without_items_is_not_written` — 根拠: 観点の名前の言い換えだけの返事で、「### 分からない事」の見出しと注記だけが残った（2026-12-25 の実物）。評価: 項目の無い見出しは出さず、集め損ねの知らせは残す。
- `test_an_item_answered_in_its_own_source_is_moved_to_the_row` — 目的: 資料に書いてあることを「分からない事」に書かないこと。根拠: 「平均 240.6 万円の件数が分からない」と書いた資料の次の文に「22 件」があった（2026-12-25 の採点）。
- `test_rows_that_are_never_left_out_do_not_spoil_the_reply` — 外す行を挙げすぎた返事は使わない。ただし、もともと外さない行（言葉の説明）は数に入れない（54 行のうち 11 行を挙げ、5 行が言葉の説明だった返事を、まるごと捨てていた。2026-12-25）。
- `test_what_the_question_is_about_is_shown_to_the_editor`
- `test_restatements_inside_one_aspect_are_joined_even_if_the_reply_missed_them` — 根拠: 1 つの観点に「損害賠償・対応費用・利益の損失を補償する」の言い換えが 6 行並んだ（2026-12-25 の実走）。「同じ」の挙げ残しと、「A、B、Cの3つ」の 3 が資料に無いという理由で寄らなかった。
- `test_a_missed_restatement_keeps_its_source_only_when_it_backs_the_row`
- `test_a_short_conclusion_is_filled_from_the_topics_it_does_not_mention` — 根拠: 「効果が確かめられている方法はどれか」に、結論が認知行動療法の 2 行だけになり、運動や光の行は本文に埋もれた（2026-12-25 の実物）。
- `test_a_note_goes_before_the_full_stop` — 根拠: 「改善する。[15]（推論）[15]」と、同じ出典の印が 2 つ付いた（2026-12-25 の実物）。
- `test_an_answer_is_not_made_from_rows_that_were_not_confirmed` — 根拠: 照合が時間切れの行（資料 3）と確かめた行（資料 8）をつないだ答えが「確認済み」になり、資料 3 の事実に [8] だけが付いた（2026-12-25 の点検で再現）。
- `test_the_reply_about_answers_is_read_in_the_forms_models_use` — 「1. はい」「1) はい」と、1 つだけ聞いたときの「はい」を読む。答えの文に写した行の番号は、出典の印と読み違えないよう消す。値の単位が違えば、行に無い数値とみなす。
- `test_topics_whose_sources_hold_no_answer_say_so` — 根拠: 全部の資料に「なし」と答えた観点が「書けませんでした。別のモデルで試してください」と出て、同じことを 2 度聞いていた（2026-12-25、睡眠の問いの薬の章）。
- `test_units_written_another_way_are_the_same_figure` — 目的: 行に無い数値を止めながら、単位の書き方が違うだけの正しい答えを捨てないこと（2026-12-25 の点検で、両方の誤りを再現）。
- `test_a_value_of_another_thing_and_a_repeated_answer_are_not_in_the_conclusion` — 目的: 結論に、別の物の値と、同じ文の繰り返しを出さない。
- `test_a_refused_answer_leaves_the_rows_with_values_it_used` — 目的: 言い切れなかった答えの代わりに、使おうとした行のうち、値のある読みやすい行を残す。答えが 2 つ落ちたら、順に 1 行ずつ。
- `test_an_answer_keeps_only_the_rows_it_needs` — 目的: 答えに付く出典を、値と言葉を出すのに要る行の物だけにする。
- `test_an_answer_without_a_subject_is_not_shown` — 目的: 何の話かが分からない答えを結論に置かない。
- `test_the_rows_for_a_refused_answer_stand_at_its_place` — 目的: 結論を、聞かれた事の順に並べる。
- `test_only_the_first_answer_may_reword_the_rows` — 目的: 結論の値から、条件が落ちない。
- `test_the_same_answer_in_other_words_is_kept_once` — 目的・根拠: 「6〜8 畳の部屋では」「6〜8 畳の個室では」と、同じ値の答えが 2 行並んだ（2026-12-25 の実物）。対象: research_conclude.answers。評価: 値も言葉も重なる物だけを除き、広さの違う答えは残す。
- `test_an_answer_without_its_row_number_is_traced_back_by_its_values` — 目的: 行の番号を書き忘れた答えを、値と言葉から元の行を見つけて残す。
- `test_an_answer_that_names_no_one_is_not_shown` — 目的・根拠: 「AIエージェントと複数システムを連携させ、判断を伴う業務を自動化する。」が、うまくいった会社の答えとして結論に出た（2026-12-25 の実物）。
- `test_a_contradiction_needs_two_sources` — 目的・根拠: 「月額費用が、資料によって異なる。（資料 3）」のように、同じ資料の中の別の広さの値を見比べただけの項目が 3 つ並んだ（2026-12-25 の暖房の問いの実物）。
- `test_an_answer_does_not_say_what_it_lacks` — 目的・根拠: 「…初年度は約 27 万円、開始時期は無し。」と、分からない事まで答えの行に書いた（2026-12-25 の近視の問いの実物）。
- `test_an_answer_that_lost_its_currency_is_not_shown` — 目的・根拠: 資料の「約$120」が、結論の答えで「月額約120である」になり、円と読めた（2026-12-25 の pgvector の問いの試し書き）。

### backend/tests/test_research_broad.py

目的: Deep Research の深さ「しっかり」（観点ごとの一覧。前の「広く浅く」）の試験。検索・LLM・HTTP は偽物（外へ出ない）。 目的: 1. 集め方: 観点ごとに 1 本ずつ、2 周まで、候補は 240 件まで。新しい資料が増えなければ 1 周で止める。約 55 件を 1 件 900 字まで、文の番号つきで、その観点の章にだけ渡す。 2. 書き方: 結論／観点ごとの一覧／分からない事と次に掘る所、の 3 章。1 件の資料につき 1 行。編集・全体の書き直しをしない。渡していない番号の引用を残さない。 3. 照合: 書けた項目を全部、根拠の文と照らしてから結論を書く。食い違う項目は結論の材料にもしない。追加の検索をしない。時間切れは件数つきで「未照合」と出す。 （2026-12-25 まで: 数値・比較・結論の文だけ。返事を「番号・判定・文の番号」に縮めて、同じ時間で全部を見られるようになったため広げた。） 4. 時間: 上限に達したら、そこまでの資料で報告を書き、その旨を出す。 5. 手元だけの調べ（守る資料・秘密の会話・手元のコード）は、6 章の書き方のまま。 評価: 上の 1 つでも破れると落ちる。 根拠: 2026-12-23 Mac（Splash）の実測。前の「広く浅く」は標準の倍率 1.25 で、集める量と時間だけが増え、引用した資料は標準と同じ 17 件だった。 2026-12-25: 調べ方 5 つの表を、深さ 2 段 × 形 3 つの表に作り直した（docs/design-research-renewal.md）。表の数の試験は test_research_levels にある。 対象: file:backend/app/workflows/research_broad.py, file:backend/app/workflows/research_budget.py, file:backend/app/workflows/research_verify.py, file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_view.py

- `test_collects_wide_in_two_rounds_and_hands_each_aspect_its_own_short_sources`
- `test_candidate_pool_stops_at_the_table_number` — 候補は、表の数（pool）で止める。1 本の検索で受け取る数は研究の流れが決める（10 件）ので、上限の方を下げて確かめる。
- `test_stops_when_the_next_round_returns_the_same_pages` — 2 周目に新しい資料が 1 件も増えなければ、そこで止める（2026-12-25 の新しい流れは、1 周目の中で同じページが返っても、足りない観点を 1 度は探す）。
- `test_report_has_three_chapters_and_no_rewrite_pass`
- `test_a_failed_aspect_is_said_and_its_sources_are_still_listed`
- `test_no_aspect_lists_more_rows_than_the_limit_and_the_rest_is_counted` — 資料が上限を超えて集まった観点も、一覧は上限の行数まで。載せなかった行の数は記録に残る。
- `test_each_aspect_is_written_once_from_all_of_its_sources` — 1 観点につき書く呼び出しは 1 回だけで、使ってほしい資料の番号を並べて渡し、出力の上限も資料の数で決める。
- `test_an_item_whose_source_the_aspect_was_not_given_is_left_out` — 渡していない資料だけを挙げた項目は、根拠を見ずに書いた物なので載せない（以前は番号だけを外し、出典の無い文を残していた。2026-12-25 に、どの項目も根拠の文を持つ形へ変えた）。
- `test_the_sentence_number_is_read_wherever_the_model_puts_it` — 「12.3 内容」・「- 内容[12.3]」・「[12.3] 内容」を同じ項目として読む。小数で始まる文を番号と読み違えない。同じ行の繰り返しは 1 つにする
- `test_items_point_at_a_sentence_and_the_view_gets_the_quote_and_its_place` — 「12.3 内容」と書いた項目から、画面には [12]、主張ごとの根拠には原文の抜粋と位置が出る。途中の本文は、観点が書けるたびに届く。
- `test_no_aspect_written_is_an_error`
- `test_every_item_is_checked_against_its_sentences_before_the_conclusion_is_written` — 全部の項目を照合し、本文の件数と合う。照合は一覧のあと・結論の前に済む。
- `test_an_item_that_disagrees_with_its_source_never_reaches_the_conclusion` — 食い違うと判定した項目は、本文からも、結論を書くための一覧からも外し、外したことを結果の章に書く。
- `test_refused_searches_are_said_at_the_top_and_their_aspects_do_not_claim_there_is_nothing`
- `test_no_refusal_no_notice_and_an_empty_aspect_still_says_not_found`
- `test_failed_searches_are_said_by_rule_and_not_handed_to_the_model` — 失敗した検索元は、決まりの 1 文で必ず出す。内部の失敗の文は LLM に渡さない（2026-12-25 の基準の報告に「DBLP でロボット確認の応答」が事実の項目として並んでいた）。
- `test_all_refused_or_no_answer_in_time_says_why`
- `test_unknown_chapter_says_it_only_saw_the_list`
- `test_a_broken_list_is_not_put_in_the_report`
- `test_a_broken_conclusion_is_a_missing_chapter`
- `test_other_ways_of_writing_the_numbers_are_read_as_citations`
- `test_json_pieces_are_still_not_citations`
- `test_a_broken_reply_is_asked_once_more_and_unknown_numbers_are_removed`
- `test_a_broken_unknown_chapter_is_missing`
- `test_time_limit_writes_the_report_from_what_was_gathered`
- `test_slow_checking_also_stays_inside_the_whole_limit`
- `test_finishing_in_time_does_not_mention_the_limit`
- `test_a_timeout_of_the_model_itself_is_not_our_limit`
- `test_material_kept_at_home_is_written_the_same_way` — 手元の資料だけの調べも、観点ごとの一覧で書き、書けた主張を全部照合する（2026-12-25 に 6 章の書き方をやめた）。外へは探しに行かない。
- `test_a_shorter_verify_setting_wins` — 照合の時間は、深さの表と設定 verify_minutes の短い方。手元だけの調べは設定だけで決まる。
- `test_next_questions_are_given_to_the_view_only_for_the_overview`
- `test_next_questions_read_the_forms_models_write`
- `test_a_thin_topic_is_filled_once_from_all_the_sources` — 目的: 検索が外れた観点を、集めた資料の全部から 1 度だけ引き直す。
- `test_a_thin_topic_is_also_looked_up_by_its_search_words` — 目的: 見出しが日本語で資料が英語のとき、引き直しで英語の文も拾う。

### backend/tests/test_research_check.py

目的: 書けた文から順に根拠の文と照らす流れ（Lane・Checker・短い返事の読み取り）の試験。LLM は偽物。 目的: (1) 並列 1 では書く呼び出しを照合が待たせないこと。(2) 決まりで済む主張は LLM に渡らないこと。(3) LLM の返事は「番号 判定 文の番号」だけで、 抜粋と位置はこちらで切り出すこと。(4) 時間切れ・LLM の失敗・読めない返事を、確認済みとして数えないこと。(5) 食い違う・根拠の無い文を本文から外すこと。 (6) 並列 1 と 8 で結果が同じこと。 根拠: 2026-12-25 の依頼 2〜4・6、docs/design-research-renewal.md §2.2 の 6。「確かめられなかった」を「確かめた」に混ぜない決まりは前の照合（research_verify）から引き継ぐ。 対象: file:backend/app/workflows/research_check.py, file:backend/app/workflows/research_judge.py

- `test_copied_claims_are_settled_without_the_llm_and_the_rest_are_asked`
- `test_wrong_and_unsupported_claims_leave_the_report_and_are_listed`
- `test_supported_with_a_number_that_is_not_in_the_evidence_is_lowered` — LLM が「支持」と返しても、数値が根拠の文に無ければ確認済みにしない。
- `test_the_result_does_not_depend_on_the_number_of_lanes`
- `test_out_of_time_claims_stay_in_the_report_as_unchecked`
- `test_numbers_are_checked_first_when_time_is_short` — 時間が足りないとき、数値の入った文から確かめる（後から渡しても先に聞く）。残りは未照合と数え、始めた照合も上限で止める。
- `test_a_failing_llm_is_not_counted_as_checked`
- `test_an_unreadable_reply_is_asked_once_more`
- `test_a_source_that_disagrees_is_dropped_when_another_supports_the_claim` — 並べた 2 つの資料の片方とだけ食い違う主張は、支える資料の出典だけを残す。
- `test_a_row_repeated_in_the_conclusion_is_not_asked_again`
- `test_a_dropped_condition_in_the_words_of_the_source_is_added_to_the_row` — 決め手の文とその前後の言葉で書かれた条件は、聞き直さずに足す。数値が資料に無い条件は足さない。
- `test_a_translated_condition_is_looked_at_once_more` — 根拠の文にそのまま無い（訳した）条件は、足した文を広い根拠で聞き直し、食い違う・書いていないと返れば使わない。
- `test_a_condition_already_in_the_row_changes_nothing`
- `test_limits_and_averages_are_added_without_asking_what_was_dropped` — LLM が支持と答えても、数値に付いている上限・平均は決まりで見つけて足す。
- `test_a_sentence_followed_by_a_caveat_is_shown_to_the_llm` — 語も数値もそのまま写した文でも、すぐ後の文が断りなら決まりだけで通さない。
- `test_the_rival_named_in_the_sentence_before_is_added` — 根拠: 「2〜3.2 倍になる」の比べた相手（PyTorch）は 1 つ前の文にしか無く、LLM は支持と答えた（2026-12-25 の採点）。評価: 名前で書いてある相手だけを足し、もう比べ方を書いた文・速さの話でない文には足さない。
- `test_where_a_figure_holds_is_added_without_asking` — 根拠: 「1.42 倍」（入力を読む段だけの値）・「11.1 万円」（推計）の条件を、LLM は 3 通りの頼み方のどれでも安定して拾わなかった（2026-12-25 の実測）。
- `test_a_row_without_a_name_gets_the_title_of_its_source` — 根拠: 論文の「我々の手法は」が、だれの話か分からない行になった（2026-12-25 の採点で 11 件中 3 件）。書き手に名前へ直させると、資料に無い主語（「DuckDuckGo は」）を作った。
- `test_a_reply_that_only_repeats_the_row_or_borrows_a_date_is_not_added` — 実物: 「業界標準となった（業界標準になった）」「…（2026年11月6日の値）」（前の文にある、情報を確かめた日）「…（More Agents…」の報告）」。
- `test_tables_and_graphs_keep_the_short_question` — 表の升・図の線は短い決まった形なので、条件を足す指示も、文の書き換えもしない（足すと、升に入らない）。
- `test_another_sentence_with_the_same_figure_is_shown` — 数値の条件（比べた相手・対象の部門）は、離れた別の文に書いてあることがある。年だけが同じ文は選ばない。
- `test_writing_goes_before_checking_when_there_is_one_lane`
- `test_a_cancelled_wait_gives_the_lane_back`
- `test_short_replies_are_read_and_unknown_sentences_are_ignored`
- `test_a_sentence_number_without_its_source_is_read_when_it_is_the_only_one` — 「1 S 38」（正しくは 30.38）という返事を、束の 8 件とも「支える文を挙げなかった」と読み、全部を広い根拠で聞き直していた（2026-12-25 の実測。1 回 約 9 秒）。
- `test_supported_is_lowered_when_a_limit_is_dropped_or_a_name_is_unknown` — LLM が見落とした種類の誤り（2026-12-25 の実測: 変えた主張 63 件中 5〜6 件を支持と誤った。落とした限りと条件・資料に無い名前が 4 件）を、決まりで拾う。正しい言い方は下げない。
- `test_stopping_the_research_leaves_no_check_running` — 利用者が途中でやめたら、照合の呼び出しも止まる（1 台のモデルを、要らない照合が使い続けない）。
- `test_a_remark_about_the_sentence_is_not_a_condition` — 根拠: 照合の返事の「約という言葉が抜けている」が、そのまま報告の括弧に入った（2026-12-25、ベクトルの問いの実物）。評価: 感想だけなら元の文のまま足さず、値の付いた部分は残す。
- `test_a_story_of_one_company_or_clinic_says_so` — 評価: 見出しと前後の文から、1 つだけの話だと分かる文に、そう書き足す。だれの話かが書いてある文・全体の統計・国の目標には足さない（保存した報告の 6,006 文に当てて、外れが出なくなるまで絞った型）。
- `test_the_note_of_one_clinic_is_added_after_the_check_and_kept_in_the_conclusion` — 評価: 確かめた後に足すので、照合の回数は増えない。「当院」は読み手に分かる言い方にする。行をつないだ結論が落としたら足し直し、別の資料も同じ事を言っていたら外す。
- `test_a_cost_without_its_subject_gets_the_title` — 根拠: 「費用（税込）は、適応検査が5,500円…」だけでは、何の費用か分からなかった（2 回目の採点）。評価: 題名を足すのは、題名の言葉も物の名前も文に無いときだけ。
- `test_a_word_copied_with_one_wrong_letter_is_put_right` — 根拠: 「ほぼ半減」を「ほぼ半額」、「骨子」を「骨体」と書いた（2 回目の採点。照合の LLM は支持と答えた）。評価: 資料に無い言葉の、漢字 1 字だけの違いを直す。言い換え・送り仮名の付く語・中国語の資料は触らない。
- `test_a_wrong_rank_or_a_wrong_per_unit_is_not_supported` — 根拠: 2 回目の採点の誤り 2 件（54.0% の答えがあるのに 30.9% を 1 位と書いた・熱 1kWh あたりの値を 1 時間あたりと書いた）。どちらも照合の LLM は支持と答えた。
- `test_only_real_conditions_are_added_to_a_claim` — 目的: 照合の返事を、値の条件や話の範囲のときだけ文に足す。
- `test_a_row_that_names_no_subject_is_found` — 目的・根拠: 「3カ月間の治療で、標準治療と比較して有意に症状を抑えることができた」（別の薬の試験）が、問いの治療の結果として結論の先頭に載った（2026-12-25）。
- `test_a_clinic_s_price_label_is_not_put_on_an_answer_without_a_price` — 根拠: 「3〜5 年の継続が必要である（ある医院の料金を含む）」と、料金の話でない結論に付いた（2026-12-25 の実走）。対象: Checker.compose。評価: 金額のある答えにだけ付く。
- `test_a_survey_value_says_when_it_was_taken` — 目的: 調査や統計の値に、いつの物かを必ず付ける。

### backend/tests/test_research_citations.py

目的: DeepResearch の引用の正しさの物差し・書いた後の出典の付け直し・単位の確かめ。 目的: (1) 引用の精度・再現（ALCE の考え方）を、照合の結果の再利用だけで数えること。(2) 支えていない引用を外し、支える資料があれば付け替え・足すこと （照合していない文・支えを確かめていない文には付けない）。(3) 単位の取り違えを決まりだけで疑うこと（数値は直さない）。LLM の呼び出しは増やさない。 評価: 精度・再現が手計算の値と一致する。外す・足す・残すが決めた規則どおり。照合していない文へは出典が付かない。保存済みの本文（公開の Web の資料）でも 前後の物差しが動く。単位の疑いは作った誤りを拾い、正しい記述を拾わない。 対象: file:backend/app/workflows/research_citations.py, file:backend/app/workflows/research_units.py, file:backend/app/workflows/research_check.py, route:mcp-research 根拠: 2026-12-04 外部調査（ALCE の citation precision・recall、FACT・VeriScore、post-hoc citation）と、出典の付いた文の割合 0.68→0.53 の悪化（引用を安易に消さない）。

- `test_claim_support_reads_per_source_then_falls_back_to_ref`
- `test_precision_and_recall_match_hand_count`
- `test_fix_removes_unsupported_swaps_and_adds_only_checked_support`
- `test_sole_unsupported_citation_is_kept_by_default`
- `test_partial_and_unchecked_claims_never_add_citations`
- `test_unit_checks_catch_made_up_errors_and_pass_correct_text`
- `test_source_prefix_mismatch_is_flagged_but_matching_source_is_not`
- `test_unsupported_citations_are_removed_without_extra_llm_calls` — 引用先ごとの判定は照合の副産物で、LLM の呼び出しは増えない。文を支えない引用だけを外し、支える引用は残す。
- `test_saved_real_reports_move_the_metrics` — 保存済みの本文（公開の Web の資料の調査）。前の物差しが 0.6〜0.9 で、付け直しで精度・再現が上がり、出典の付いた文の割合は下がらない。

### backend/tests/test_research_compare.py

目的: 結果の形「表」（research_compare）の試験。LLM・検索・取得は偽物（外へ出ない）。 目的: 1. 範囲: 問いに名前のある対象と項目は、LLM が落としても必ず表に入る。名指しの無い問いでは、2 つ以上のサイトに出てくる対象だけを並べる。 2. 値: 指した文に無い値・別の対象の値・単位の違う値・別の使い道の値は表に入らない。製品の値がある所に、実験の値を混ぜない。照合を通らない値は使わない。 3. 埋まらない所は作らず「資料に見当たらず」と書く。値が 2 つ以上あれば、条件を添えて並べる。勧めは、条件のそろった値から言えるときだけ書く。 4. 検索: 表のために自分では検索しない。足りない所は、2 回目の集めの検索語に、枠の半分まで混ぜる。外へ出られない調べでは足さない。 根拠: 2026-12-25 の実測。前の作りは表だけで 120 秒・検索 20 本を使い、実験のセルの 200 回と 80 回を家庭用の電源の寿命として並べ、逆の勧めを書いた。docs/design-research-shape.md §3.2。 対象: file:backend/app/workflows/research_compare.py, file:backend/app/workflows/research_shape.py, file:backend/app/workflows/research_flow.py, route:ext-research-search 評価: 上の 1 つでも破れると落ちる。

- `test_the_names_and_items_written_in_the_question_are_read_by_rule` — 目的: 問いの名指しを、LLM の気まぐれに任せない。根拠: 名指しの対象が表から消えた（2026-12-19 の実走）。対象: named_things・asked_items。評価: 書き方ごとに、名前と項目がそのまま読める。
- `test_named_things_and_items_stay_even_when_the_llm_drops_them_or_fails` — 目的: 名指しの物は必ず枠に入れる。根拠: 同上。対象: scope。評価: LLM が別の物だけを返しても、返事が壊れていても、問いの対象 2 つと項目 3 つがそろう。
- `test_a_named_thing_takes_the_ways_of_writing_of_the_nearest_answer` — 目的: 問いの名前と LLM の名前が少し違っても、別名を失わない。根拠: 「全固体電池のポータブル電源」と答えたため別名が落ち、その行が全部「見当たらず」になった（2026-12-25 の実測）。
- `test_without_names_only_things_seen_on_two_sites_are_compared` — 目的: 名指しの無い問いで、1 つのサイトの宣伝や LLM の知識を行にしない。根拠: 依頼「複数の資料が挙げる物から選ぶ」。対象: scope。評価: 2 サイトに出る物だけが残る。
- `test_table_keeps_values_with_their_condition_and_source` — 目的: 値を、何の値かと出典つきで並べる。根拠: 依頼の表の形 (3)(4)。対象: fill・render_markdown。評価: 値は指した文にそのままあり、抜き書きも本文にある。空のマスは理由を書く。
- `test_values_of_an_experiment_are_not_mixed_with_products` — 目的: 実験の値を製品の値の隣に置かない。根拠: 実験のセルの 80 回が製品の寿命として載り、逆の勧めになった。対象: fill。
- `test_a_value_that_cannot_be_pinned_to_its_sentence_is_dropped` — 目的: 指した文で確かめられない値を表に入れない。根拠: 依頼「値がその文に実際に書いてあることをコードで確かめる」。対象: read_values。評価: why のどれでも、値が 1 つも残らない。
- `test_a_product_of_another_kind_is_not_a_value_of_the_thing` — 目的: 電気自動車や電池の一般論の値を、家庭用の電源の値にしない。根拠: 全固体の電源の寿命に、電動バイクの 100,000 回が入った（2026-12-25 の実測）。対象: Finder.fits・read_values・Scope.sort。
- `test_a_general_value_called_research_by_the_llm_is_still_compared` — 目的: いちばん比べやすい値（同じ容量の両方の重さ）を捨てない。根拠: 選び方の記事の「1,000Wh なら 7.5kg と 11.5kg」を LLM が研究の値と答え、機種ごとのばらばらな重さだけが残った（2026-12-25 の実測）。対象: Finder.tried_only・read_values。
- `test_a_value_of_the_next_row_is_not_taken_for_the_product` — 目的: 隣の行の製品の値を取り違えない。根拠: 表の行が 1 つの文につながった資料で、前の行の ¥83,400 が次の行の製品の値として返ってきた（2026-12-25 の実測）。対象: _same_row・read_values。
- `test_a_condition_written_in_the_heading_of_the_table_counts_as_evidence` — 目的: 見出しに条件がある表の値を捨てない。根拠: 「£850 – £1,200（1kWh Unit）」が、判定係が値の行だけを挙げたため「1kWh が根拠の文に無い」と下げられ、マスが空になった（2026-12-25 の実測）。
- `test_a_condition_that_is_not_in_the_source_is_not_shown` — 目的: 値に、資料に無い条件を付けない。根拠: 同上。対象: read_values。評価: 作った条件だけが消え、値は残る。
- `test_values_the_check_does_not_support_never_reach_the_table_or_the_record` — 目的: 使うのは照合を通った値だけ。根拠: 依頼の表の形 (4)。対象: fill・research_shape.confirm。評価: 食い違うと判定した値は空になり、「外した文」にも数えない。LLM に届かないときは表を作らない。
- `test_only_values_of_the_same_sentence_are_marked_as_comparable` — 目的: 条件の違う値どうしに「いちばん良い」の色を付けない。根拠: 別の容量の重さを比べて誤読させる。対象: fill の attributes。評価: 同じ文に両方の値がある重さだけが、小さいほど良い。
- `test_advice_is_written_only_from_comparable_values` — 目的: 言えないことを勧めない。根拠: 「長く使うなら全固体」と誤って勧めた。対象: advise。
- `test_missing_cells_become_a_few_queries_for_the_second_round` — 目的: 足りない対象と項目だけを、少ない本数で調べ足す。根拠: 検索は短い間に約 10 本で断られる。対象: missing。評価: 足りない多い対象が先で、上限の数を超えない。
- `test_auto_only_suggests_and_makes_no_table_or_graph` — 目的: 「自動」は勧めるだけ。根拠: 利用者が形を選ぶ決まり。とことん＋自動でも古い「掘る」段が動き、的外れの検索を 20 本近く投げていた（2026-12-25）。
- `test_table_sits_after_the_conclusion_and_adds_no_extra_searches` — 目的: 表を先に読める所へ置き、検索の本数を増やさない。根拠: 前の作りは表のために 20 本を足した。対象: research_flow・missing。
- `test_protected_research_makes_the_table_without_going_outside` — 目的: 外へ出ない約束を守る。根拠: 守る資料・秘密の会話の決まり（compare_allowed）。対象: research_flow。評価: Web の検索も取得も 1 度も呼ばず、手元の資料から表を作る。

### backend/tests/test_research_concepts.py

目的: 結果の形「つながりの図」（research_concepts）の試験。LLM・検索・取得は偽物（外へ出ない）。 目的: 1. 辺は、両端の言葉が指した文に書いてあり、関係も照合を通った物だけ。だから、どの辺にも出典と抜き書きがある。「関係する」「で説明される」のような中身の無い関係は出さない。 2. 図は問いの主題を根にし、つながりをたどって並べる。上下と関係の向きが逆でも、文と矢印の向きは資料のとおり。根に届かない言葉に、根とのつながりを作らない。 3. 図のために検索も取得もしない。守る資料・秘密の会話でも、手元の資料から作れる。「自動」では作らず、仕組み・理由・つながりを尋ねる問いに勧めるだけ。 根拠: 2026-12-18 利用者「どういうつながりかを示したい」。2026-12-25 の実測では、前の作りは 4 本の辺が全部「で説明される」で、3 本は出典が無く、別の分野（半導体の封止）の話が混ざった。docs/design-research-shape.md §3.4。 対象: file:backend/app/workflows/research_concepts.py, file:backend/app/workflows/research_shape.py, file:backend/app/workflows/research_budget.py, route:ext-research-search 評価: 上の 1 つでも破れると落ちる。

- `test_every_edge_has_a_meaning_a_source_and_a_quote_from_it` — 目的: 出典の無い辺・中身の無い関係を出さない。根拠: 4 本中 3 本が出典未確認だった。対象: build・read_edges。評価: 全部の辺に、資料の本文にある抜き書きと番号がある。関係は決めた名前だけ。
- `test_an_edge_that_cannot_be_pinned_to_its_sentence_is_dropped` — 目的: 指した文で確かめられないつながりを図に入れない。根拠: 依頼「両端の言葉か別名がその文に出ることをコードで確かめる」。対象: read_edges。評価: why のどれでも、辺が 1 つも残らない。
- `test_the_subject_may_be_said_in_other_words_but_nothing_else_may` — 目的: 問いの答えになる壁を、主題の言い方が違うだけで落とさない。根拠: 「安定性の欠如で利用が限られてきた」に「実用化」と書いていないため、主題につながる関係が 7 本とも落ち、図が答えにならなかった（2026-12-25 の実測）。
- `test_edges_the_check_does_not_support_are_not_drawn` — 目的: 向きや関係の取り違えを出さない。根拠: 言葉が文にあるだけでは、関係は確かめられない。対象: build。評価: 食い違うと判定した辺と、それだけでつながっていた言葉が消える。2 本に満たなければ図を作らない。
- `test_the_tree_starts_at_the_subject_and_keeps_the_direction_of_the_source` — 目的: 原因をたどって読める並びにしつつ、向きを資料のとおりに保つ。根拠: 画面は親から子への 1 本ずつで描く。対象: tree・render_mermaid。評価: 根から 1 段ずつ下り、札は親から見た役割、矢印は「A が B を起こす」の向き。
- `test_words_that_do_not_reach_the_subject_get_no_made_up_link` — 目的: 根とのつながりを作り話にしない。根拠: 前の作りは、確かめられない言葉も「で説明される」で根につないだ。対象: tree と画面の写し。評価: 根とのつながりの無い言葉として置き、画面でも link が無い。
- `test_sentences_of_another_field_are_not_shown_to_the_llm` — 目的: 別の分野の話を混ぜない。根拠: 半導体の樹脂の封止の話が図に入った。対象: material・subject_rule。評価: 問いの主題の名前が題名にも文にも無い資料は渡らない。主題の名前がどの資料にも無いときは、絞らない。
- `test_checked_sentences_of_the_report_come_first_and_explain_the_link` — 目的: 本文で確かめた文を活かす。根拠: 依頼「照合済みの一覧の文から取り出させる」。対象: material と、つながり・言葉の説明。評価: 照合済みの言い直しがつながりの説明になり、使わなかった文はその言葉の説明に付く。
- `test_other_names_of_the_same_thing_become_one_word_and_keep_their_sources` — 目的: 「実用化」と「商業化」、「長期信頼性」と「安定性」を別の言葉として並べない。根拠: 2026-12-25 の実測で、同じ壁が 5 つの名前で並び、図が 3 つに割れた。対象: same_names・merge。
- `test_words_of_opposite_meaning_are_never_joined` — 目的: そろえたせいで、つながりの意味を逆にしない。根拠: 「安定性」と「安定性の欠如」が 1 つになり、「不均一性が安定性の欠如を妨げる」という逆の辺ができた（2026-12-25 の実測）。対象: same_names。
- `test_a_renamed_edge_is_checked_again_and_keeps_its_own_words_when_the_source_does_not_back_it` — 目的: 名前をそろえたせいで、出典の言っていないつながりを出さない。根拠: 「光の照射が分相を起こす」が、分相とイオンの移動を同じとした返事のせいで「光がイオンの移動を起こす」になり、抜き書きと合わなくなった（2026-12-25 の実測）。
- `test_a_barrier_of_the_thing_is_read_as_a_barrier_of_the_subject` — 目的: 「鉛の毒性が太陽電池を妨げる」のような、意味の通らない辺を出さない。根拠: 2026-12-25 の実測。対象: build。評価: 主題（〜の実用化）を妨げると読み替え、その文で照合する。日本語にできなかった英語の言い方は並べない。
- `test_the_number_of_words_stays_in_the_budget` — 目的: 図を読める大きさに保つ。根拠: 320px の画面で読む。対象: tree・research_budget。評価: 言葉の数が上限を超えず、残った辺の両端は図にある。つながりの無い言葉が、上限のせいで 1 つだけ残らない。
- `test_the_graph_is_suggested_by_the_words_of_the_question` — 目的: 仕組み・理由・つながりを尋ねる問いに、図を勧める。根拠: 新しい計画は意図の形を作らないので、図が 1 度も勧められなくなっていた（2026-12-25）。対象: research_budget.suggest。
- `test_the_graph_is_built_without_any_extra_search_even_when_protected` — 目的: 図のために外へ出ない。根拠: 前の作りは言葉ごとに検索と取得をし、断られる原因にもなった。守る資料・秘密の会話の決まり。対象: research_flow。
- `test_thorough_and_auto_no_longer_digs_but_still_suggests` — 目的: 「自動」では図を作らず、勧めるだけ。根拠: とことん＋自動で古い段が動き、「〜とは 仕組み 原理 解説 大学 講義」のような検索を 20 本近く投げていた（2026-12-25 の実測）。

### backend/tests/test_research_discover.py

目的: 調査の「見つける」（新しい言葉と足りない観点）の試験。LLM は偽物（外へ出ない）。 目的: 1. 候補: 独立した複数のドメインに出る語と、紹介の形（正式名 (略語)・〜と呼ばれる）を日英で拾う。転載・一般語・日付や金額・問いに既にある語を拾わない。 2. 絞る: LLM は候補の番号で答える。候補に無い番号・1 つの組織だけの語・同じ言葉を、後の検査で落とす。資料に無い数字を書いた説明は出さない。 3. 資料の文は、命令でなくデータとして渡す。LLM が使えなくても、足りない観点を決まりで返して調査を続ける。 評価: 上の 1 つでも破れると落ちる。語の選び方の良し悪しは、ここでは見ない（記録済みの材料での測定は docs/design-research-renewal.md §5）。 根拠: 2026-12-25 の実測。決まりだけの上位 15 語のうち有用なのは 3 割で、残りは当たり前の語か雑音だった。 対象: file:backend/app/workflows/research_discover.py, file:backend/app/workflows/research_common_words.py

- `test_terms_on_independent_sites_and_introduced_names_are_found_in_both_languages`
- `test_known_common_and_numeric_terms_are_not_candidates`
- `test_the_same_text_on_two_sites_is_one_source`
- `test_the_abbreviation_of_a_known_name_is_known_but_a_new_name_made_of_known_words_is_not`
- `test_common_words_do_not_name_a_field` — 目的: 特定の問いの成績だけを良くする語（制度・製品・病気の名前など）を、一般語の表に入れないこと。根拠: 測定の担当が除外語に入れて、数字が甘くなった。
- `test_words_come_with_their_sources_and_next_queries`
- `test_ungrounded_and_promotional_words_are_dropped`
- `test_the_name_may_be_completed_only_from_the_material_and_must_match_its_query` — 根拠: 2026-12-25 の実測。番号だけで答えさせると、候補が切れ端のとき、別の事の説明を近い番号に付けていた（名前は法律、説明は手形払いの禁止）。
- `test_without_the_model_the_thin_aspects_are_still_searched`
- `test_a_long_name_with_hyphens_does_not_stop_the_server` — 目的: 検索で見つけたページの文 1 つで、サーバーの全体が止まらない。
- `test_a_japanese_and_an_english_name_of_one_word_are_not_two_words` — 「zero-cost abstractions」と「ゼロコスト抽象化」が別々の言葉として並んだ（2026-12-25 の実走）。資料が括弧で言い換えを添えていれば、1 つの言葉とみなす。
- `test_a_new_word_gets_one_row` — 目的: 新しい言葉の章を、同じ話の繰り返しで長くしない。

### backend/tests/test_research_evidence.py

目的: 調査の結果を根拠の資料ごと知識の DB へ入れる（knowledge/research.py）の試験。 目的: (1) 調査と根拠は intake を通り、判定シートの行（c-research-bound・c-conversation）が扱いを決める。 (2) 守る資料・守る会話に結び付いた調査と、その根拠の Web ページは機密・手元の LLM だけで外へ出ない（MCP も返さない）。 (3) 同じ Web ページを何度調べても重ねて作らない・知識の中の文書は新しく作らず ref で結ぶ。 (4) 答えの文の印（[R1]）から根拠の本文のどこに拠るかが meta に残る。(5) 逆引き（この資料を根拠にした調査）・MCP の道具・設定・会話の終わりの自動保存。 評価: 隔離した data に直接入れ、関数と API の結果を確かめる（外への取得はしない）。 対象: feature:knowledge, file:backend/app/knowledge/research.py 根拠: 2026-12-02 利用者「AI アシスタントなどでも調査した結果は、その根拠となる資料含めてデータベースに格納し、根拠資料として参照できるようにすること」。

- `test_save_goes_through_intake_and_links_claims_to_evidence`
- `test_same_page_is_not_created_twice_and_same_question_replaces`
- `test_existing_knowledge_document_is_linked_by_ref_not_copied`
- `test_protected_context_stays_local_and_is_not_returned_to_cloud`
- `test_policy_sheet_rows_decide_research_and_web_source`
- `test_evidence_validation`
- `test_library_lists_research_with_counts`
- `test_mcp_tools_save_and_get`
- `test_from_chat_auto_save_modes` — 目的: 既定（deep）では普通の会話の検索を自動で残さず Deep・コードの前の調べものは残す。all は従来どおり・off は自動なし・force はどのモードでも残す。
- `test_legacy_auto_save_setting_is_migrated` — 目的: 古い設定 auto_save の真偽を読み替える（入→deep・切→off）。根拠: 今入の人は deep になるのが利用者の決定。
- `test_deep_save_entry_follows_mode` — 目的: Deep の保存の入口（save_verified_research）は deep で残り、off では残らない。
- `test_api_endpoints`
- `test_claim_verdict_container_and_save`
- `test_cross_search_finds_research_by_its_after_write_index` — 串刺し検索（unified_search）: 調査は intake.write の after_write で索引に入り、種類 research の行として出る。
- `test_deep_verification_verdicts_land_in_saved_research` — 目的: Deep の検証の段（research_verify）の判定が、保存した調査（research.set_verdicts）の主張へ入り読み出せる。

### backend/tests/test_research_evidence_share.py

目的: Deep Research の根拠の配り方の試験。 目的: 集めた資料が、長い順・見つけた順の先頭だけで枠を使い切らず、検索語（観点）ごとに読まれ、選ばれ、LLM に届くこと。 評価: LLM・検索は偽物。件数・字数・順番を見る。 根拠: 2026-12-23 Mac の実測。選んだ 36 件のうち LLM に届いたのは 17〜18 件で、引用も 17 件（1 件 6,000 字を先頭から詰め、98,304 字で尽きた）。 本文を読むページは毎周「見つけた順の先頭 8 件」で、2 周目以降の検索語の結果がほとんど読まれない。 2026-12-25: 資料を 1 つの材料に詰める段・充足の自己採点・検証の追加検索をやめたので、その 3 つの内側の試験は消した （時間の上限と未照合の知らせは test_research_flow と test_research_check、足りない観点の探し直しは test_research_discover で確かめる）。 対象: file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_gather.py, file:backend/app/workflows/research_sentences.py

- `test_every_selected_source_reaches_the_model_whatever_its_length` — 長い資料が混ざっても、選んだ資料は全部が LLM に届く。長いページは、先頭でなく観点に関係する文が届く。
- `test_selection_takes_turns_between_queries` — 1 つの検索語の長いページだけで埋めない。本文を読めた資料は、抜き書きだけの資料より先。
- `test_every_query_of_both_rounds_gets_its_pages_read` — どの検索語も、見つけたページの上から読まれる。2 周目に足した検索語のページも読まれ、書く段へ渡る。

### backend/tests/test_research_explicit_ledger.py

目的: 明示した Deep Research の主検索台帳上限を守る回帰試験。 目的: 内部アダプターとワークフローを通して正の上限が方式の既定値で増えず、1 回を資料の収集に使う。 評価: 模擬プロバイダー・模擬ACLと秘密スコープで計画・実行・検証台帳を照合する。外部通信・実機・真の回答精度は対象外。 対象: file:backend/app/workflows/chat_router.py, file:backend/app/workflows/deep_research.py 根拠: 2026-12-23/24 の再現。通常のチャット画面と計画確認前後の合算、別段・HTTP 合計は別契約。 2026-12-25: 調べ方 5 つを、深さ 2 段 × 形 3 つに置き換えた（docs/design-research-renewal.md）。数の指定なしのときの回数は表（research_budget）の値。 外へ出られない範囲（秘密・守る資料）は手元だけの表。上限を超えないことの検査は前と同じで、弱めていない。 2026-12-25: 検索は「集める」段だけになり（検証の追加検索をやめた）、台帳の回数と実際に頼んだ回数が、どの組でも同じになった。

- `test_route_plan`
- `test_route_dispatch` — 1 件も見つからない調べでも、頼む回数は上限まで。秘密・守る資料では手元の資料にだけ聞く。1 回だけなら、問い全体の検索語に使う。
- `test_workflow_entry`
- `test_full_report` — 報告まで通す。集める段で実際に頼んだ回数・台帳・記録が同じで、上限を超えない。根拠の無い主張だけの報告でも、照合の段は検索を足さない。

### backend/tests/test_research_flow.py

目的: 調査の 1 本の流れ（計画 → 集める → 見つける → もう一度集める → 書く・確かめる → まとめる）を、入口の run_deep_research から最後まで通す試験。 検索・LLM・ページは偽物（tests/research_fakes.py。外へ出ない）。 目的: 1. 全体: 報告・資料・記録・計測がそろって返り、段の順番と、画面が読む鍵が変わらないこと。 2. 外へ出る範囲: 手元だけの調べで外の関数を 1 度も呼ばない。利用者が選んでいない情報源へ問い合わせない。資料の URL を LLM へ送らない。 3. 利用者が渡した物: 渡した資料と問いの中の URL は必ず読む。確かめた計画をそのまま使う（前提は test_research_plan_confirm と test_research_view）。 4. 黙って欠けない: 断られた検索・書けなかった章・時間の上限・計画や照合の失敗を、報告の冒頭か記録で知らせ、書けた所は出す。 5. 上限: 明示した検索の回数と周の数を超えない。 評価: 上の 1 つでも破れると落ちる。文章の良し悪しと速さは、ここでは見ない。 根拠: docs/design-research-renewal.md §2。2026-12-25 に、古い流れだけを見ていた試験を消し、利用者への約束をこの 1 本の流れで確かめる形へ移した。 対象: file:backend/app/workflows/research_flow.py, file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_scope.py

- `test_one_run_returns_the_report_the_record_and_the_measurements`
- `test_progress_comes_in_order_with_what_the_screen_reads`
- `test_the_second_round_looks_for_what_was_missing`
- `test_what_was_asked_and_only_searched_in_english_goes_first_in_the_second_round` — 目的: 2 周目の少ない枠を、聞かれていない観点より先に、聞かれている観点の引き直しに使う。
- `test_it_stops_when_nothing_new_can_be_found`
- `test_a_single_source_still_makes_a_report` — 目的: 資料が 1 件だけでも報告になり、その資料だけを引き、資料の無い観点は「見つからなかった」と書く。
- `test_new_words_get_their_own_chapter_ordered_by_word` — 目的: 問いにも計画にも無い言葉を探し直し、言葉 1 つに 1 行で並べる。根拠の文で説明できなかった言葉は、名前だけを挙げる（説明を作らない）。
- `test_no_words_means_no_chapter_for_them`
- `test_local_research_never_calls_anything_outside` — 目的: 手元の資料・ナレッジ・手元のコードだけの調べで、一般検索・論文・GitHub・ページの取得を 1 度も呼ばず、報告まで書けること。
- `test_the_second_local_round_asks_for_what_was_missing` — 根拠: 手元だけの調べでは「まだ引いていない観点」がいつも全部になり、2 周目が 1 周目とほぼ同じ検索をやり直した（2026-12-25 の点検で再現）。評価: 足りないと答えた観点の検索語が使われる。
- `test_only_the_chosen_kinds_of_sources_are_asked` — 目的: 技術と学術の問いでも、利用者が選んでいない情報源へは問い合わせない。GitHub を選んでいなければ、問いに書かれたリポジトリの中身も見ない。
- `test_names_in_private_material_never_become_a_query_that_goes_out` — 目的: 会話の資料・ナレッジ・手元のコードの中の名前を、外の検索へ送らない。
- `test_a_reply_of_the_wrong_shape_does_not_stop_the_research` — 目的: 計画・発見の返事の形が崩れても、報告まで進む。根拠: 決まりで補う処理が try の外にあり、型の違う返事 1 つで調査の全体が落ちた（2026-12-25 点検）。
- `test_addresses_of_the_sources_are_not_sent_to_the_model` — 目的: 見つけた資料の URL を LLM へ送らない（クラウドのモデルへ、どこを読んだかを渡さない。モデルが URL を書き写して作り変えることも防ぐ）。
- `test_given_sources_and_addresses_in_the_question_are_always_read` — 目的: 渡した資料・問いの中の URL を、同じサイトに 4 件以上あっても全部読み、書く段まで届ける。
- `test_an_address_followed_by_japanese_without_a_space` — 目的: 「https://…/aを読んで」の URL を正しく取り出す。根拠: 続く日本語まで URL に含め、読めなかった（2026-12-25 の点検）。評価: 助詞・句読点・かっこの前で切れる。
- `test_a_confirmed_plan_is_used_as_it_is` — 目的: 計画だけを作って止まり、確かめた計画で続けると、計画を作り直さずにその観点と検索語で調べる。
- `test_when_every_search_is_refused_the_error_says_so` — 目的: 検索が全部断られたときに「資料が無い」と読ませない。返らなかっただけのときは、時間の上限と言う。
- `test_refused_searches_are_said_at_the_top_and_never_read_as_nothing_there` — 目的: 断られた検索があれば、報告の冒頭と、その観点の所で言う。集まらなかった観点を「資料が無い」と書かず、「出尽くした」とも読まない。
- `test_an_unwritten_chapter_is_told_at_the_top_and_never_passes`
- `test_a_chapter_that_was_empty_once_is_written_again_without_a_notice`
- `test_nothing_written_at_all_is_an_error`
- `test_a_fixed_plan_is_told_with_its_reason` — 目的: 計画の LLM が使えず決まりの計画に落ちたら、進捗・記録・報告の冒頭に理由が残る。調査は続く。
- `test_the_reason_of_a_fixed_plan_survives_the_confirmation`
- `test_a_failing_discovery_only_loses_the_new_words`
- `test_when_the_checking_stage_breaks_the_report_says_it_is_not_verified` — 目的: 照合の段が落ちても、書いた報告は出る。ただし検証していないことを、報告と記録の両方に残す。
- `test_a_model_that_never_judges_leaves_the_report_unverified`
- `test_claims_against_their_source_do_not_stay_in_the_report`
- `test_the_time_limit_gives_the_report_so_far` — 目的: 時間の上限に達したら、そこまでの資料と書けた章で報告を出し、途中でやめたことを冒頭で言う。
- `test_an_explicit_number_of_searches_is_never_exceeded` — 目的: max_search_calls は、一般検索・論文・開発者向けの検索を合わせた回数。どの組み合わせでも超えず、最初の 1 回は問い全体の検索に使う。
- `test_an_explicit_number_of_rounds_is_never_exceeded`
- `test_no_new_request_starts_after_the_collecting_stage` — 目的: 書く段に入った後で、検索やページの取得を新しく始めない（遅れて返った物を使わないのに、相手へ頼み続けない）。
- `test_what_the_question_is_about_reaches_the_writer_and_the_editor` — 根拠: 「家庭用」の問いに工場向けの補助や電池メーカー向けの計画、言語モデルの問いに火災検知の論文が混ざった（2026-12-25 の採点）。
- `test_sources_about_something_else_are_not_handed_to_the_writer` — 根拠: 言語モデルの問いに、火災検知・タンパク質の論文の行が並んだ（2026-12-25 の採点）。

### backend/tests/test_research_forums.py

目的: 調査の道具の新しい入口（Reddit の OAuth・Discourse 系のフォーラム・Stack Exchange）と、設定 → API キーの「調査」群のテスト （HTTP はすべてモック。外へは通信しない）。 目的と根拠: 2026-11-23 利用者「Reddit の API を登録するところを作って、入っていたらそれを使って検索できるように。XDA や他の技術的に有望な フォーラムも検索したい」。2026-11-22 の実測で Reddit の未認証の JSON・RSS は拒否された。守ること: キーがあれば OAuth を先に使いトークンを 使い回す・キーが無い／失敗なら今の経路へ・403 は「承認が要る可能性」と平易に言う・キーの値を応答・例外・ログ・監査に出さない・ ドメインは形だけ許す（localhost・IP は断る）・秘密の会話は外へ出ない・Stack Exchange は site 名に直してキーを付ける。

- `test_reddit_oauth_token_is_cached_and_search_uses_the_api`
- `test_reddit_thread_uses_oauth_and_without_keys_the_old_path_is_used`
- `test_reddit_oauth_failure_falls_back_and_403_is_explained`
- `test_keys_never_appear_in_errors_or_logs`
- `test_discourse_search_and_read`
- `test_user_added_forum_is_searched_and_bad_domains_are_refused`
- `test_stackexchange_site_names_key_and_read`
- `test_xda_stays_on_searxng_and_confidential_conversations_do_not_connect`
- `test_settings_group_save_test_and_delete`

### backend/tests/test_research_gather.py

目的: 調査の「計画」「どこを探すか」「流れ作業で集める」の試験。検索・LLM・取得は偽物（外へ出ない）。 目的: 1. 計画: 日本語・英語・それぞれの言い換えの検索語が必ずそろう。観点と検索語の重なりを落とし、足りない分を決まりで補う。LLM が使えなくても計画ができる。 2. 検索元: 問いの種類で組が決まり、利用者が選んでいない情報源・外した検索元（DBLP・Crossref・Semantic Scholar）へは問い合わせない。 3. 集める: 検索が 1 本返れば取得を始める。遅い検索・遅いページを全員で待たない。締め切りの後に返った物は次の周で使う。同じページは 1 回だけ取る。 観点とドメインが偏らない。断られた検索を 0 件と書かない。段が終わった後に新しい通信を始めない。 評価: 上の 1 つでも破れると落ちる。時間は、偽物の遅さ（0.05〜1 秒）との前後だけを見る。 根拠: docs/design-research-renewal.md §2.2・§4（2026-12-25 の実測。前の作りは、検索の全部がそろうまで 11〜18 秒、取得の全部がそろうまで 4〜28 秒待っていた）。 対象: file:backend/app/workflows/research_outline.py, file:backend/app/workflows/research_sources.py, file:backend/app/workflows/research_gather.py

- `test_outline_keeps_what_the_model_wrote_and_says_what_it_assumed`
- `test_both_languages_and_a_paraphrase_of_each_are_always_there`
- `test_overlapping_aspects_are_dropped_and_missing_ones_are_filled`
- `test_aspects_of_one_long_subject_are_not_the_same` — 目的: 「価格・寿命・重さで比べて」の 3 つが、別々の観点と検索として残ること。
- `test_what_the_question_asks_for_always_has_an_aspect` — 目的: 依頼が名指しで聞いた事が、計画から落ちないこと。
- `test_without_the_model_the_rules_still_make_a_plan`
- `test_a_confirmed_plan_keeps_its_aspects_as_the_user_left_them`
- `test_sources_follow_the_kind_of_question`
- `test_only_the_chosen_sources_are_asked` — 秘密の会話・守る資料では、手元の情報源だけが渡される。外の検索元が 1 本も混ざらないこと。
- `test_results_of_special_sources_must_be_about_the_subject` — 根拠: 2026-12-25 の実測。Europe PMC は混合エキスパートの問いに船の航路の論文を、GitHub は AI エージェントの問いに売買の道具を返した。
- `test_aspects_come_before_paraphrases_when_there_are_too_many_queries` — 根拠: 言い換えを残して後ろの観点を落としたら、睡眠の問いで 6 観点のうち 3 つが一度も引かれず、章が空になった（2026-12-25 の実物）。
- `test_scarce_searches_go_to_the_question_first` — 根拠: 2026-12-25 の実測で、DuckDuckGo は間隔を空けても短い間の 11 本目を断り、2 周目（足りない観点・新しい言葉）が全部失敗した。
- `test_the_second_round_does_not_repeat_a_query`
- `test_reading_starts_before_the_slow_search_returns` — 根拠: 前の作りは、いちばん遅い論文の検索（5〜16 秒）が返るまで、どのページも読み始めなかった。
- `test_slow_paper_search_does_not_hold_the_round_and_is_used_next_time`
- `test_the_last_few_slow_pages_are_received_in_the_next_round` — 根拠: 2026-12-25 の実測。32 ページ中 31 ページが 3 秒で読めても、最後の 1 ページを 5 秒の締め切りまで待っていた。
- `test_a_slow_paper_search_does_not_hold_back_the_replacement_pages` — 根拠: 2026-12-25 の実測。論文の検索（8〜9 秒）が返るまで検索語ごとの枠が解けず、読めなかったページの代わりを頼むのが 8 秒まで遅れた。
- `test_a_slow_page_goes_to_the_next_round_and_is_fetched_only_once`
- `test_the_stage_deadline_cuts_and_unasked_searches_are_not_shown_as_empty`
- `test_refused_search_is_a_failure_with_its_reason`
- `test_pages_are_spread_over_queries_and_domains`
- `test_what_the_user_gave_is_read_first_and_outside_the_limit_per_site` — 目的: 渡した資料と問いの中の URL は、同じサイトに何件あっても、検索で見つけた物より先に全部読む。
- `test_unreadable_pages_are_replaced_and_the_same_page_is_one_source`
- `test_the_second_round_reads_what_it_looked_for` — 目的: 2 周目は、足りないと分かった事の検索で見つけたページを読む。前の周の読み残しに枠を使い切らない。
- `test_a_paper_known_only_by_its_doi_is_read_from_an_open_copy` — 目的: 検索元が本文の場所を返さない論文も、DOI から自由に読める本文を引いて読む。引く手段を渡していなければ、要旨のまま。
- `test_a_browser_check_screen_is_not_a_page_that_was_read` — 根拠: 2026-12-25 の実測で、OpenReview の「Verifying your browser」（210 字）3 件が、読めたページに数えられていた。評価: 代わりのページを読みに行き、抜き書きを残す。
- `test_papers_are_read_only_when_asked_and_fall_back_to_another_version`
- `test_parallel_searches_and_the_budget_are_kept`
- `test_progress_kinds_stay_the_same`
- `test_nothing_goes_out_in_a_confidential_conversation` — 目的: 実物の入口をつないでも、秘密の会話の中では 1 回も通信しないこと。根拠: 止めるのは通信の直前の関数なので、集める側が文脈を落とすと守りが外れる。
- `test_every_aspect_gets_its_own_search_and_nearby_sources` — 目的: 計画に挙げた観点が「資料は集まりませんでした」で終わらないこと。
- `test_sources_of_the_whole_question_are_spread_over_the_aspects` — 目的: 1 つの観点だけが長くなり、ほかが薄くなるのを防ぐ。
- `test_the_question_itself_is_used_to_search_what_is_at_hand` — 目的: 手元のコード・資料の調査で、問いの話題のファイルを必ず探す。
- `test_slow_searches_at_hand_are_waited_for_and_the_last_ones_are_received` — 目的: 手元の資料だけの調べを、検索が遅いだけで失敗にしない。
- `test_files_near_the_top_of_many_searches_are_read_first` — 目的: 手元のコードの調査で、何本もの検索で上に来たファイルが、書く段まで残る。
- `test_a_query_without_the_names_in_the_question_gets_them` — Rust と Go の問いで「server migration motivation reasons」と、名前の無い検索語が作られた（2026-12-25 の実物）。略した名前（MoE）は、計画の検索語にあれば名前とみなす。
- `test_a_word_that_only_ends_like_a_law_is_not_a_law` — 「方法のうち」の「法の」が法律の問いと読まれ、睡眠の問いの英語の検索語に Japan が付いた（2026-12-25 の実物）。
- `test_seven_aspects_all_get_a_search_when_searches_are_scarce` — 根拠: 制度の問いは公的な資料に 1 本使うので、7 観点のうち 1 つが 2 周目でもこぼれた（2026-12-25 の点検で再現）。評価: 6 本と 4 本の枠で、全部の観点が 1 度は引かれる。
- `test_words_that_are_not_the_subject_are_not_added_to_queries` — 根拠: 問いの RCT・EV・What を対象の名前と読み、「睡眠の質 睡眠の質 光」「家庭用蓄電池 家庭用蓄電池 価格」と、同じ語を重ねた（2026-12-25 の点検で再現）。

### backend/tests/test_research_levels.py

目的: 調査の深さ（level）と結果の形（shape）: 古い指定の読み替えと、量の表の試験。 目的: 1. 会話・Workflow・MCP・ブラウザに残った古い指定の全部の組み合わせが、断られずに、設計の表どおりの深さと形になること。 2. 量の表が、深さ 2 段 × 形 3 つの 6 件だけで、どれも 10 分以内に収まること。明示した数（max_rounds・max_search_calls）が表より優先すること。 3. 会話・Workflow・MCP の 3 つの入口が、同じ読み替えを通って、同じ量で調査の本体を呼ぶこと。 評価: 表は設計（docs/design-research-renewal.md §2.1）の文をそのまま写した期待値と比べる。入口は、本体を呼ぶ直前の引数を捕まえて比べる（外へ出ない）。 根拠: 2026-12-25 の棚卸し。深さ 4 × 検索深度 4 × 調べ方 5 の 27 通りで、同じ問いでも入口によって量が違った。 対象: file:backend/app/workflows/research_levels.py, file:backend/app/workflows/research_budget.py, file:backend/app/workflows/chat_router.py, file:backend/app/workflows/nodes.py, file:backend/app/integrations/opencode/research.py

- `test_every_combination_of_old_and_new_names` — 新しい指定 → 古い調べ方 → 古い検索深度 → 既定、の順。level と shape は、欠けた方だけを古い値から補う。
- `test_chat_mode_of_old_screens` — level の無い古い画面: mode が深さ。毎回送られてくる検索深度・調べ方・情報源は、mode=deep のときだけ見る。
- `test_chat_level_decides_the_path_and_papers_only_is_a_source_choice`
- `test_table_has_six_rows_within_ten_minutes`
- `test_local_research_reads_more_of_fewer_sources_without_a_time_limit` — 手元のコード・守る資料・秘密の会話: 資料は少なく長いので、1 件から多めに読む。外のページは読まず、全体の時間の上限も置かない。表・図は、手元の資料の文から組むだけなので、選べば作る。
- `test_explicit_numbers_win_over_the_table` — #1230: 明示した上限を超えない。表より増やしたときは、時間で切られて効かないことの無いよう、上限を 10 分に広げる。
- `test_every_choice_tells_time_and_what_it_fits_in_both_languages` — 選ぶ前に、時間の目安と向く問いが 1 行で分かる（前の「広く浅く」の文の決まりを、全部の深さへ広げた）。
- `test_workflow_and_mcp_read_the_same_way`
- `test_defaults_of_the_three_entries_are_standard_and_local_code_stays_local`
- `test_mcp_refuses_unknown_names_as_before`
- `test_bodies_accept_old_values_and_reject_only_bad_new_names` — 前の版の画面・送信待ち・再開の記録に残った指定で、送信を断らない。新しい項目の間違いだけを断る。
- `test_an_abbreviation_that_differs_by_one_letter_is_marked` — 目的: 資料が DER と書く所を DR と書いた文を、確認済みにしない。

### backend/tests/test_research_linkage.py

目的: 調査の主張と検証の判定・根拠の紐付けが取りこぼさないこと（ID で結ぶ・全主張に判定か not_checked・各経路が保存する）。 目的: (1) 保存した主張と検証の原子を ID（文の指紋）で結び、言い換えた原子でも同じ文へ結ぶ。(2) 長いレポート（300 主張）でも打ち切らず、 全主張に判定か not_checked が付き、件数が合う。(3) ID の無い古い形のデータを読める。(4) OpenCode の前の調べ・MCP の精密調査・ワークフローも research.from_chat の入口へ保存する（ローカルの情報源を使ったときは保存しない）。(5) 診断が件数・紐付け・未検証を出す。 評価: 隔離した data・LLM は注入した偽物・外への取得なし。 対象: feature:knowledge, file:backend/app/workflows/research_verify.py, file:backend/app/knowledge/research.py, file:backend/app/workflows/chat_persist.py, route:mcp-research-store 根拠: 2026-12-03 利用者「エビデンスの確認と紐付けデータの保存は重要」。文字列の近さの結び付けと先頭 200 件の打ち切りで、判定の無い主張が黙って残っていた。

- `test_long_report_every_claim_gets_a_verdict_or_not_checked_and_ids_link` — 300 主張: 打ち切らない。時間の上限までに照合できなかった分は not_checked で記録し、保存した主張の全部に判定か not_checked が付く。
- `test_every_item_of_the_overview_links_to_the_saved_claims_by_id` — 「広く浅く」の一覧は、章の最初の項目も含めて、保存した主張と照合の結果が ID で結ばれる。
- `test_old_data_without_ids_is_still_read_and_written` — ID の無い古い調査（claims に id なし）も get で ID が付き、ID を持つ判定・ID の無い古い検証の結果（文字列で結ぶ）のどちらも書ける。
- `test_unverified_run_marks_every_saved_claim_not_checked_with_reason`
- `test_every_research_route_saves_through_from_chat` — OpenCode の前の調べ・MCP の精密調査・ワークフローも調査として保存する。ローカルの情報源を使ったときは保存しない。
- `test_diagnose_reports_counts_and_warns_about_unjudged_claims`

### backend/tests/test_research_lost_chapters.py

目的: Deep Research の「黙って欠ける」不具合の再発防止の試験。検索・LLM・HTTP は偽物（外へ出ない）。 目的: 1. 本文: 本文を書かせる呼び出しは思考を切る（切れない相手は最短の思考にし、思考の分の枠を別に足す）。 2. 計画: 手元のランタイムが断る語（uniqueItems など）を送らない。 評価: 偽の LLM（400 を返す）で、上の 2 つがそれぞれ破れると落ちる。 根拠: 2026-12-23 Mac（Splash）の実測。3 本とも 6 章中の同じ 3 章が消えたのに検証は passed、計画は 3/3 で固定の検索語になった。 書けなかった章と固定の計画の知らせは、流れを最後まで通して test_research_flow で確かめる。 2026-12-25: 事実の構造化と、追加検索の後の再照合の試験は、その段をやめたので消した。確かめられないつながりを図に出さないことは、test_research_concepts で確かめる。 対象: file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_outline.py, file:backend/app/workflows/chat_router.py, file:backend/app/models_mgmt/runtime_provider.py, file:backend/app/models_mgmt/thinking.py

- `test_research_writes_with_thinking_off` — 調査の LLM の呼び出しは、JSON だけでなく本文を書かせるときも思考を切り、切れない相手のための枠を渡す。
- `test_models_that_cannot_stop_thinking_get_the_shortest_and_extra_room`
- `test_forced_thinking_is_read_from_the_model`
- `test_plan_is_accepted_by_a_runtime_that_refuses_unenforceable_keywords`
- `test_unenforceable_keywords_are_dropped_in_one_place_but_property_names_are_kept`

### backend/tests/test_research_match.py

目的: 主張が根拠の文だけで言い切れるかの決まり（LLM を使わない照合）の試験。 目的: 決まりで「照合済み」にしてよいのは、根拠の文をほぼそのまま写した主張だけであること。数値・単位・主語・否定・条件・向き・時期・見込みを わざと変えた主張は、1 件も照合済みにならないこと（誤りと決めつけるのでなく「決まらない」と答え、LLM の照合へ回る）。 評価: 変えた主張 64 件の取りこぼし（誤って通した数）が 0。写しただけの主張は 10 件中 8 件以上が通る（厳しすぎて役に立たない決まりにしない）。 根拠: 2026-12-25 の依頼「甘くなって誤りを通さないことを、わざと変えた主張の試験で示す」。設計は docs/design-research-renewal.md §2.2 の 6。 対象: file:backend/app/workflows/research_match.py

- `test_changed_claims_are_never_settled`
- `test_there_are_enough_changed_claims_and_none_slips_through`
- `test_copied_claims_are_settled`
- `test_numbers_are_read_with_their_places_and_units`

### backend/tests/test_research_patterns.py

目的: 調査の部品の正規表現が、どんな文字の並びでもすぐ終わること。 目的: 検索で見つけたページの文・AI の返事・問いの文は、何が書いてあるか決められない。後戻りの爆発する式が 1 つあると、その文 1 つでサーバーの全体が止まる（処理はイベントループの上で動く）。 根拠: 2026-12-25 の点検で、略語を探す式が - の続く名前で終わらなくなった。全部の式に意地の悪い並びを当てたら、空白の続く問い・「1,」の続く問いでも 3 秒で終わらない式が 3 つあった（会話の検索が使う式を含む）。 対象: file:backend/app/workflows/research_*.py と claim_check・local_research・deep_research の、モジュールに置いた正規表現の全部。 評価: 2,000 字の並びに、どの式も 2 秒以内で終わる。新しく足した式も、ここで自動で調べる。式が「答え」のような決まった語で始まるときは、その語の後に並びを続けた文でも見る （その語が無いと式が動かず、「答え 1111…」で終わらない式を見落とした）。

- `test_no_pattern_hangs_on_hostile_text`

### backend/tests/test_research_plan_confirm.py

目的: Deep Research の計画の確認（設定 dr_plan_confirm。既定は切）と、やめた設定の扱い。 目的: 計画の確認で続ける／直す／やめるが分かれ、続きは計画を作ったときの深さと形で調べること。段の名前と LLM の呼び出し数が残ること。 やめた設定（段ごとのモデル・規模など）を、古い画面が送ってきても断らず、保存しないこと。 評価: 模擬の LLM・検索・取得だけ（外へは出ない）。 対象: file:backend/app/workflows/research_plan_confirm.py, file:backend/app/workflows/chat_persist.py, file:backend/app/workflows/research_keys.py 根拠: docs/design-research-renewal.md §2.1。規模（dr_scale）と段ごとのモデル（dr_roles）、計画の前のブレスト（dr_intent）の試験は、機能をやめたので外した（2026-12-25）。

- `test_plan_only_stops_after_plan_and_override_skips_planning` — 目的: 計画の確認では計画だけを作って止まり（検索は 0 回）、続きは確かめた計画の検索語をそのまま使って計画を作り直さない。
- `test_assumptions_are_shown_in_the_confirmation_edited_and_open_the_report` — 目的: 計画に置いた前提は、確認の画面に出て、直せて、続きの調査の計画と報告の冒頭に残る。前の版の計画が持つ「聞きたいこと」も今までどおり見せる。
- `test_plan_confirm_reply_classification_and_render`
- `test_revise_plan_returns_none_on_failure`
- `test_retired_settings_are_accepted_and_ignored` — やめた設定は画面に出さず、古い画面・自動化が送ってきても 200 で受けて捨てる。古い設定ファイルの値も読まない。知らない名前は今までどおり断る。
- `test_chat_flow_off_shows_plan_then_go_edit_cancel`

### backend/tests/test_research_primary_reach.py

目的: Deep Research 一次資料への到達（第 1 弾）の回帰試験。 目的: 論文の本文の場所を OpenAlex の情報（連絡先なし）から選ぶこと・連絡先が空なら Unpaywall を呼ばず mailto も付けないこと・ 本文を取る枠が深さで決まること・検索元の失敗が診断に残ること・OpenAlex の 429 を 1 回だけやり直すこと。 根拠: ~/ControlDeck-評価/2026-12-18-調査の一次資料到達と5段階.md（Unpaywall が架空の連絡先で 422・本文を取る枠が先頭 3 件だけ）。外へは出ない（模擬）。

- `test_oa_pdf_is_first_then_arxiv_then_html`
- `test_html_only_oa_is_used`
- `test_arxiv_doi_gives_arxiv_pdf`
- `test_nothing_when_no_location`
- `test_empty_contact_never_calls_unpaywall_and_sends_no_mailto`
- `test_contact_enables_unpaywall_and_mailto`
- `test_fake_contact_is_rejected`
- `test_openalex_429_retried_once`
- `test_openalex_429_twice_is_an_error`
- `test_stopped_dblp_is_not_called_and_arxiv_bad_xml_is_a_search_error` — DBLP はロボット確認の応答しか返らないのでやめた（2026-12-25）。保存済みの Workflow に残る選択には、通信せずに理由を返す。
- `test_arxiv_is_asked_by_phrase_and_not_with_a_loose_string` — 根拠: all: の後に語を続けると最初の語にしか掛からず、有用な論文は 40 件中 4 件だった（句では 25 件中 7 件）。
- `test_arxiv_is_asked_one_at_a_time_with_a_gap` — 根拠: arXiv の利用の決まり（3 秒に 1 回・同時に 1 本）。評価: 同時に 3 本頼んでも重ならず、始まりの間が空く。英字の無い検索語は送らない。
- `test_recent_openalex_looks_in_title_and_abstract_within_a_year`
- `test_developer_sources_return_the_original_article`
- `test_sources_that_refuse_us_are_not_in_the_default_set` — 根拠: DBLP はロボット確認、Crossref は中央 5.3 秒で OpenAlex より当たりが少なく、鍵なしの Semantic Scholar は 17 回中 16 回断られた。
- `test_quota_is_decided_by_the_depth_not_by_a_setting` — 設定 dr_oa_fetch はやめた。論文の本文まで読むのは「とことん」（1 周 6 件）で、「しっかり」は要旨まで（docs/design-research-renewal.md §2.1）。
- `test_oa_fetch_quota_follows_the_table`
- `test_falls_back_to_arxiv_when_publisher_fails`
- `test_search_notes_reach_coverage_limits_once` — 検索元の断りは診断に残る。同じ文は 1 つにまとめる。

### backend/tests/test_research_quality.py

目的: DeepResearch の数値の根拠と文章の質（根拠の無い数値を外す・照合していない数値を分けて知らせる・品質の物差し）。 目的: 利用者「根拠がない数値は載せたくない・文章の質を高める」。検証で根拠が確認できなかった数値は、その文ごと本文から外して一覧に出す。 時間切れで照合していない数値は外さず、未照合と知らせる。 評価: 外した後に根拠の無い数値が 0・ほかの文は残る・未照合の数値を「根拠の無い数値」と数えない。 対象: file:backend/app/workflows/research_quality.py, file:backend/app/workflows/research_check.py 根拠: 2026-12-03 利用者の方針と 12/02 の実レポート（Mu-metal 25〜35 dB が 5 回以上・英字の出典の印 322 か所・根拠の無い数値）。 2026-12-25: 重なりの統合・段落の書き直し・数値の再検索・章の編集の試験は、報告を 1 行 1 事柄の一覧にして、その段をやめたので消した。

- `test_metrics_measure_duplicates_stray_marks_and_conditions`
- `test_numeric_ungrounded_claims_are_selected_and_counted`
- `test_band_only_and_absence_sentences_are_not_evidence_numbers`
- `test_not_checked_numbers_are_not_ungrounded_but_counted_as_unchecked` — 目的: 時間切れで照合していない数値を「根拠の無い数値」として外さない（12/04 B0）。評価: not_found は外す対象・not_checked は別に数える。
- `test_ungrounded_numbers_are_removed_with_their_sentence_and_listed` — 根拠の無い数値の文だけが消え、同じ観点のほかの文と出典は残る。書き直しは頼まない。
- `test_numbers_that_ran_out_of_time_stay_and_are_said_to_be_unchecked`

### backend/tests/test_research_realrun_fixes.py

目的: 報告の冒頭の注意書き（検証の結果の言い方）の試験。LLM は使わない。 目的: 内容の誤りが無く、検証の道具（LLM）の失敗が多いだけのときは「重大な誤りの疑い」と書かない。 根拠: 2026-12-19 の実走。3 問とも冒頭が「重大な誤りの疑い」だったが、止めた理由は LLM の失敗の多さだけだった。 対象: file:backend/app/workflows/research_verify.py 評価: 理由が LLM の失敗だけなら誤りと書かず、内容の誤りが 1 つでもあれば書く。 2026-12-25: 同じ実走で見つけた、表の名指しの対象と掘る段の試験は、その段を作り替えたので test_research_compare・test_research_concepts に移した。

- `test_banner_says_serious_error_only_for_content_blockers`

### backend/tests/test_research_review_fixes.py

目的: Deep Research の修正（書けなかった章・思考の切り方・固定の計画）への評価の指摘の試験。 目的: 直したことで新しく起きる失敗を防ぐ。(1) 知らない引数を断る相手で全章が失敗しない (2) 思考や飾りだけの返事を「書けた観点」にしない (3) 固定の計画の理由が、計画の確認の往復でも残る (4) 書けなかった観点のある報告を、外の道具に合格と渡さない。 評価: LLM・検索・送信は偽物。送る中身・報告・記録を見る。 根拠: 2026-12-23 別のチームによる評価（aa1c6e27 に対する 8 件）。 2026-12-25: 追加検索の結果の分け合い・再照合の時間・全体の書き直し・章の続き・つながりの説明の読み取りの試験は、その段をやめたので消した （時間切れの数値を消さないことは test_research_quality で確かめる）。 対象: file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_broad.py file:backend/app/models_mgmt/runtime_provider.py file:backend/app/models_mgmt/thinking.py file:backend/app/integrations/opencode/research.py

- `test_template_arguments_go_only_to_our_own_runtimes`
- `test_registered_node_url_gets_the_arguments`
- `test_extra_room_stays_inside_the_models_output_limit`
- `test_refused_arguments_are_dropped_and_retried_once`
- `test_replies_without_prose_are_missing_chapters`
- `test_thinking_is_removed_from_a_written_chapter`
- `test_plan_confirmation_carries_the_reason_from_show_to_resume`
- `test_opencode_report_with_a_missing_chapter_does_not_pass`
- `test_response_format_keeps_only_the_known_fields_and_cleans_nested_schemas`
- `test_refused_schema_is_logged_once` — 出力の形を断られて緩い形で受けたことを、組ごとに 1 回だけ警告に残す（断られた理由つき）。思考の引数のせいで断られたときは、形の警告にしない。

### backend/tests/test_research_review_fixes2.py

目的: Deep Research の修正への 2 回目の評価の指摘の試験（書けた章を捨てない・本文を消さない・止める条件・比の検査）。 目的: (A1) 一覧の全体を囲みで返す・太字の 1 行だけの返事を「本文なし」として捨てない (A2) 本文や JSON に出てくる </think> で、その前を消さない (A3) 新しい資料が出なくなったら止め、断られた検索を「出尽くした」と読まない (B1) LAN のランタイムには思考を切る引数を送る (B3) 断られた相手へ同じ物を送り直さない (B4) 比の検査の誤検知を減らす。 評価: LLM・検索・送信は偽物。報告・記録・送る中身を見る。 根拠: 2026-12-23 別のチームによる 2 回目の評価（21ac1123 に対する指摘）。 2026-12-25: 充足の数え上げ・根拠の抜き出しと差し替え・章の続き・再照合の試験と、つながりの説明の読み取り（B2）の試験は、その段をやめたので消した。 対象: file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_broad.py file:backend/app/workflows/research_flow.py file:backend/app/workflows/research_verify.py file:backend/app/workflows/research_numbers.py file:backend/app/models_mgmt/thinking.py file:backend/app/models_mgmt/runtime_provider.py

- `test_lists_wrapped_in_a_fence_are_read_without_the_fence`
- `test_a_wrong_sentence_is_deleted_and_the_rest_stays` — 計算と合わない文は、その文だけが決まりで消え、ほかの文は残る。全体の書き直しは頼まない（LLM が無くても働く）。
- `test_a_reply_that_is_only_the_end_of_thinking_is_empty`
- `test_what_counts_as_body`
- `test_only_leading_thinking_is_removed`
- `test_json_replies_are_read_before_anything_is_removed`
- `test_an_item_about_the_tag_is_not_cut` — 本文が </think> という印に触れただけで、その前を捨てない。
- `test_nothing_new_stops_the_search_but_a_refused_search_does_not` — 新しい資料が 1 件も出なければ止める。検索が断られて 0 件の周は、「新しい資料が出なくなった」ではない。
- `test_lan_runtimes_get_the_arguments`
- `test_a_lan_runtime_that_refuses_is_asked_again_without_them`
- `test_a_streaming_lan_runtime_that_refuses_is_asked_again`
- `test_a_context_overflow_is_not_sent_again`
- `test_busy_after_dropping_the_arguments_is_not_sent_again`
- `test_an_overflow_caused_by_our_extra_room_is_sent_once_with_the_plain_room`
- `test_right_ratios_and_their_reciprocals_pass`
- `test_doubtful_ratios_are_warnings_not_blockers`
- `test_plain_ratio_errors_are_still_blockers`
- `test_inconsistent_ratios_across_sentences`

### backend/tests/test_research_rows.py

目的: 書き手の返事を一覧の行に読む部品（research_rows）の試験。 目的: 書き手がどの形で文の番号を書いても、番号が本文に残らず、指した文を 1 つに決められること。1 つの観点が長い行の羅列にならないこと。 根拠: 2026-12-25 の手元のコードの調査で、7 観点中 4 つ・51 行に「2.8 research.deep は…」のように文の番号が残り、1 観点に 47 行が並んだ。 対象: marks・items・fit（LLM は呼ばない）。返事の形は、そのときの実物の返事から取った。 評価: 読んだ文と番号の組、残した行の数と選び方。

- `test_a_source_number_before_the_sentence_number_is_one_mark` — 「[2] 2.8 内容」「2 2.8 内容」「2.2.8. 内容」は、同じ資料の番号を 2 度書いただけなので [2.8] 1 つに読む。末尾の点・箇条書きの印・全角も同じ。
- `test_a_chapter_is_not_lost_when_every_line_repeats_the_source_number` — 製品の比較で、章が丸ごと「書けませんでした」になった実物の返事（2026-12-25）。「なし」の行は、番号の後の点の有無によらず捨てる。
- `test_a_source_number_after_the_sentence_number_is_dropped` — 「10.35.10 内容」は、文の番号の後に資料の番号をもう 1 度書いた形（2026-12-25 の手元のコードの調査で 11 行）。残すと「10 最低2ラウンド…」が本文になり、
- `test_a_line_with_only_a_source_number_is_a_heading` — 「[8]」だけの見出しの後に「8.61. 内容」が続く形。見出しの番号を、すぐ上の別の資料の行の出典にしない（以前は上の行に付いていた）。
- `test_numbers_in_the_text_are_left_alone` — 本文の数字で始まる文・本文の中の [1, 2]・別の資料の番号に見える数は、文の番号と読まない。
- `test_an_aspect_keeps_at_most_twelve_rows_and_every_source` — 上限を超えたら、どの資料からも 1 行は残し、数値と、ほかの観点に無い言葉の多い行を選ぶ。並びは書かれた順のまま。
- `test_one_page_does_not_fill_an_aspect` — 1 件の資料から載せるのは 3 行まで。同じ形の行が並ぶ所は、元の行の言葉だけで 1 行にまとめ、指した文を全部付ける。
- `test_the_same_sentence_said_again_is_dropped_by_rule` — 同じ資料の同じ文を指して同じことを言う行は、LLM に聞かずに 1 つにする。同じ文から別のこと・別の数値を取り出した行は残す。
- `test_no_sentence_number_is_left_in_the_real_replies` — 実物の返事の 4 つの書き方（番号だけ・見出しの後・資料の番号つき・混ざった物）で、行の頭に番号が残らない。
- `test_the_same_words_from_other_sources_add_their_sources` — 別の資料から全く同じ文を書いた行は、1 行にして出典を集める（以前は 2 件目からの出典を捨てていた。2026-12-25 の実物では、4 件の資料が同じ文だった）。
- `test_a_source_number_alone_at_the_head_is_read_as_the_source` — 文の番号を省いて「1 2026年10月から…」と書いた行（実物。8 行中 7 行が落ちていた）は、資料だけを指した行として読む。ただの箇条書きの番号は、出典と数えない。
- `test_leftover_numbers_at_the_head_are_read_and_real_figures_stay` — 根拠: 手元の資料の調査で、ある観点の行が全部「1 計画の前に…」「4.15 調べる深さは…」で始まった（2026-12-25 の実物。文の番号に意味の無い 3 つ目の数を付けた返事）。
- `test_what_was_studied_without_its_result_gives_way_to_results` — 「1104人の参加者を含む18の試験で、2 つの療法の効果が検討された。」のような、結果の無い行が一覧の 3 割を占めた（2026-12-25、睡眠の問い）。ほかに何も無い観点では残す。
- `test_a_line_copied_from_a_table_is_not_a_row` — 表の 1 行をそのまま写した「Go #8（5.34 | 5.36 | 4,059）」が報告に載った（2026-12-25 の実物）。何の値か読めないので載せない。
- `test_rows_that_answer_the_question_are_not_taken_for_empty_ones` — 根拠: 2026-12-25 の点検で、結果の無い行・表の行・記事の前置きを落とす決まりが、次の行も落としていた。評価: 数値の行と並べても、どれも残る。
- `test_an_honest_nothing_is_not_a_broken_reply`
- `test_page_introductions_and_table_lines_with_numbers_still_go` — 根拠: 数字のある行を残すようにしたら、「2026年最新」「10選」の前置きと 3 列の表の行が戻り、数値のある行として結論に載った（2026-12-25 の点検で再現）。
- `test_a_list_number_put_before_every_mark_is_not_the_source` — 根拠: 依頼の例の「1.」まで写して「1.17.17 離職率が13%から5%に改善した。」と書かれ、全部が資料 1 の文と読まれて、章が空になった（2026-12-25、介護の問いの実物）。
- `test_an_empty_note_at_the_end_of_a_row_is_dropped` — 目的: 分からないことを断っただけの括弧を、報告に出さない。
- `test_a_line_that_uses_another_source_after_the_list_number_is_read` — 目的・根拠: 「17. 43.99 内容」（資料 17 の番で資料 43 の文を使った）が読めず、売上の章が丸ごと「書けなかった」になった（2026-12-25 の週休3日制の問いの実物）。
- `test_sentence_numbers_do_not_stay_in_the_text` — 目的: 根拠の文の番号を、読む人の本文に残さない。

### backend/tests/test_research_search_stage.py

目的: 資料の質の印（research_source_quality）と、学術だけを選んだ調査の試験。 目的: 資料を一次資料・二次・低いに分けること。要約と結論の文だけに、単独の出典の印を付けること。利用者が学術だけを選んだら、論文だけを引き、Web を引かないこと。 根拠: docs/PLAN-deepresearch-product-level.md 段 2（OSS 4・5、コミュニティ 3・8・9、製品 5）。模擬だけを使い、外へは出ない。 2026-12-25: 下見の検索・目的つきの検索語・学術の検索を問いの語で外すこと・関連の順の並べ直しの試験は、古い流れと一緒にやめたので消した （docs/design-research-renewal.md。日本語と英語の両方で探すことは test_research_gather で確かめる）。

- `test_classify_primary_secondary_low`
- `test_mark_single_source_only_in_key_sections_and_only_when_one_organisation`
- `test_user_selected_academic_only_searches_papers_and_never_the_web` — 目的: 利用者が学術だけを選んだら、問いの語からは学術と分からなくても、論文の検索だけを使う（Web は 0 回）。

### backend/tests/test_research_sentences.py

目的: 資料の本文を文に分けて番号を付ける部品の試験。 目的: 書き手が指した `[12.3]` から、資料 12 の 3 つ目の文・原文の抜粋・本文の中の位置を取り出せること。モデルの印の書き方のゆれをそろえること。 評価: 分けた文は原文の位置と一致する。折り返した行はつなぎ、見出し・表の行は分ける。数値の小数点では切らない。資料の枠に入りきらないときは、 観点の語と数値を含む文を先に選ぶ。目次・問いかけ・リンクだけの行は後回し。無い番号は空で返す（落ちない）。 根拠: 2026-12-25 の依頼「根拠の文まで指す書き方」。設計は docs/design-research-renewal.md §2.2 の 5。 対象: file:backend/app/workflows/research_sentences.py

- `test_sentences_keep_their_place_in_the_source`
- `test_quote_returns_the_original_words_and_the_place`
- `test_block_shows_the_sentences_that_answer_the_aspect_first`
- `test_marks_written_in_different_ways_are_read_the_same`
- `test_a_sentence_that_limits_the_one_before_is_handed_over_together` — 根拠: 「平均 240.6 万円」の次の文（1 社の 22 件の値で、全国平均ではない）が渡らず、書き手も照合も条件を落とした（2026-12-25 の採点）。ページの更新日だけの文は、事業の出来事と読み違えられたので渡さない。
- `test_a_sentence_is_shown_with_the_headings_and_columns_above_it` — 目的: 値だけの文が、だれの・何の値かを、書き手と照合が見て分かること。
- `test_a_figure_in_another_topic_s_source_can_be_borrowed` — 目的: ほかの観点で集めた資料に載っている値も、使えるようにする。
- `test_a_card_of_short_lines_is_handed_over_with_its_name` — 目的: 名前・方法・効果・費用を短い行で縦に並べた所の値に、名前の行を付けて渡す。
- `test_a_row_of_a_price_table_is_found_by_its_heading_and_columns` — 目的: 料金表の行を、費用の観点に渡す。
- `test_every_value_of_a_table_row_is_named_by_its_own_column` — 目的: 1 つの文に表の行が 2 つ入っていても、どの値がどの列かを数えずに分かるようにする。
- `test_the_search_engine_is_not_shown_as_the_author` — 目的: 検索エンジンの名前を、調べた人の名前として書かせない。
- `test_sentences_without_figures_can_be_borrowed_when_a_topic_is_thin` — 目的・根拠: 検索が外れた観点（行が 3 未満）を、集めた資料の全部から引き直す。理由や条件には値が無いので、値のある文だけを見ると引けない（2026-12-25 の「やめた会社の理由」）。
- `test_the_sentences_next_to_a_picked_one_go_with_it` — 目的: 値の条件や断りが隣の文に書いてあるとき、書き手に一緒に見せる。
- `test_what_the_list_below_is_about_comes_with_its_rows` — 目的: 表や箇条書きの行を、どこの・いつの・どんな前提の話かと一緒に見せる。

### backend/tests/test_research_tools.py

目的: サイト指定の調査・依頼の理解・時の解決・本文での日付の確認のテスト（HTTP・LLM・SearXNG はすべてモック）。 目的と根拠: 2026-11-22 利用者の依頼（Reddit・GIGAZINE・公式ページの中を調べる／『なんとかについて調べて』で関係ないものを選ぶ／ 『今日の横浜の天気』で過去の天気を拾う）。守ること: 検索の件数が足りること（語を広げても site を保つ）、ページは focus に近い段落が上に来て リンクを辿れること、今日がいつかを全部の段へ渡し「今日」を日付に直すこと、日付の合わないページを捨てて探し直すこと、 秘密の会話・社内のアドレスへは通信しないこと。

- `test_now_text_and_relative_dates`
- `test_page_date_is_checked_against_the_requested_period`
- `test_sites_are_normalized_and_queries_widen_while_keeping_the_site`
- `test_search_limit_is_clamped_and_multiple_sites_are_merged`
- `test_search_merge_keeps_distinct_query_urls`
- `test_search_merge_drops_tracking_params_and_ignores_param_order` — 目的: 追跡用の引数（utm_*・fbclid）だけ違う URL・引数の順番だけ違う URL は同じ記事として 1 つにまとめる。
- `test_reddit_search_and_thread_comments`
- `test_reddit_falls_back_to_rss_then_searxng`
- `test_github_and_hacker_news_entrances`
- `test_excerpt_puts_relevant_paragraphs_first_and_links_prefer_same_site`
- `test_page_links_prioritize_relevant_documentation_within_site`
- `test_read_page_reads_html_with_links_and_pdf`
- `test_internal_addresses_and_confidential_conversations_never_connect`
- `test_tools_register_sources_and_wrap_text_as_material`
- `test_chat_web_search_tool_checks_dates_in_the_body` — チャットの web_search も同じ流れ: 「今日の天気」は日付つきの語でも探し、本文の日付が合わないものは捨てる。
- `test_guidance_has_the_current_time_from_the_single_function`
- `test_understanding_builds_short_queries_per_aspect_and_never_the_raw_sentence`
- `test_simple_requests_get_one_query_and_ambiguous_ones_ask_back`
- `test_understanding_falls_back_to_rules_when_the_llm_fails`
- `test_selection_drops_irrelevant_results_with_reranker_or_words`
- `test_investigation_drops_stale_pages_and_searches_again_only_for_gaps`
- `test_investigation_stops_at_the_round_limit_and_says_when_nothing_matches`
- `test_pages_read_per_aspect_and_latest_floor` — 読む件数は、簡単な問い 3・ふつう 5。時事は簡単でも最低 5 件。
- `test_source_cap_keeps_matching_pages_first`
- `test_research_limits_are_clamped_and_saved`
- `test_unselected_candidate_is_available_in_later_round` — 目的: 1 回目に選ばなかった候補を 2 回目の調査から排除しない。
- `test_same_page_found_by_two_aspects_is_read_once` — 目的: 2 つの観点の検索で同じページが見つかっても、取得（と本文の取り出し・ブラウザの描画）は 1 回だけ。
- `test_snippet_date_does_not_certify_unread_page` — 目的: 本文が取得できなければ検索要約の日付が合っていても確認済みにしない。
- `test_norm_url_keeps_signed_spa_and_port_but_merges_cosmetic_differences` — 目的: 重複の判定で、見た目だけ違う URL（www・http/https・末尾の /・引数の順番・追跡の引数・節のアンカー）は同じ、

### backend/tests/test_research_topic.py

目的: 問いの中心の事柄が、検索語から落ちないこと。 目的: 観点の検索語が対象の名前と一般の語だけになり、問いと関係の薄い資料を集めるのを防ぐ。 根拠: 介護の人手不足の問いで、検索語が「介護施設 対策 効果 統計」「介護 施策 継続困難 理由」になり、転倒の予防・サービス提供の拒否の資料で 2 つの章が埋まった（2026-12-25 の実物）。 対象: app/workflows/research_outline.py の topic_of・with_topic・complete_outline。 評価: 抜けた検索語には足し、ほかに中身のある検索語・もう書いてある検索語・中心の事柄が取れない問いは変えない。

- `test_a_query_that_lost_the_topic_gets_it_back` — 目的・根拠: 上の実物の計画をそのまま使う。対象: complete_outline。評価: 中身の無い 2 つだけが変わる。
- `test_the_topic_is_read_from_the_head_of_the_question` — 目的: 中心の事柄の取り方。根拠: 「種類」「費用」のような一般の語を足しても、検索は良くならない。対象: topic_of・with_topic。評価: 一般の語と英字の名前の問いでは空、「の」が続けば最後の語。
- `test_what_differs_by_country_is_searched_in_the_language_of_the_question` — 目的: 費用・始める時期・会社の実例のように国で変わる観点を、問いの言語で探す。
- `test_a_query_keeps_whom_the_question_is_about` — 目的: 問いが限っている相手を、検索語から落とさない。
- `test_queries_for_software_used_everywhere_stay_in_english_and_words_are_not_cut_in_half` — 目的: 世界で使われるソフトの問いの英語の検索語を、日本語に替えない。替えるときは、語を途中で切らない。
- `test_a_stand_in_name_is_replaced_by_what_is_searched` — 目的: 章の名前だけで、何の話かが分かる。
- `test_a_question_about_now_is_searched_with_the_year` — 目的: 「いま」を聞く問いで、始まる前の古い記事ばかりを集めない。
- `test_what_the_question_asks_is_searched_again_in_its_own_words` — 目的: 問いが聞いている事を英語でしか引いていなければ、2 周目に問いの言葉で引き直す。

### backend/tests/test_research_verify.py

目的: DeepResearch の照合の部品（数値・物理式の決まりの検査、主張の判定、出典の番号の崩れ、品質の関門、保存への書き出し、検索の回数の台帳）。 目的: 外部評価（2026-12-03）で見つかった生成側の数値の誤り（比の 1000 倍・反射損失と反射率の混同・銅箔の吸収損失の過小評価・ dB の割合）を止めること、正しい言い換えを落とさないこと、架空の引用を通さないこと、LLM の失敗を黙らないこと、「根拠が見当たらない」の理由を空にしないこと。 評価: 誤りは contradicted で関門が「要確認」を返し、正しい主張（式で導ける・原文に明記）は止めない。LLM は偽物。 対象: file:backend/app/workflows/research_verify.py, file:backend/app/workflows/research_numbers.py, file:backend/app/workflows/research_check.py, route:mcp-research 根拠: 2026-12-03 利用者の DeepResearch 外部評価（EMI 遮蔽材料・411 主張。15Ω/sq 対 0.97mΩ/sq を約 15 倍・17µm 銅箔 1GHz を 3〜5dB と誤記）と、 実レポート（2026-12-02 の EMI 遮蔽・51,287 字・主張 1,073 件）で出た not_checked 827 件・誤検出 2・見逃し 1。 2026-12-25: 文を書き写させる照合・まとめて聞く形・段ごとの検索の予約・追加検索・広い再判定の試験は、照合を「番号 判定 文の番号」の短い返事へ替えたので消した （同じ約束の試験は test_research_check と test_research_match）。

- `test_numeric_checks_catch_the_evaluated_errors`
- `test_the_search_ledger_stops_at_the_total_and_records_it`
- `test_paraphrase_is_supported_and_derived_and_error_are_separated` — 言い換えは支持のまま。式で導ける主張は derived、式と合わない主張は contradicted（どちらも LLM に聞かない）。
- `test_a_citation_that_does_not_exist_never_stays_in_the_report` — 存在しない出典を引く文は、LLM に聞かずに本文から外して一覧に出す。もし本文に残れば、関門が「要確認」にする。
- `test_verdicts_are_written_in_the_saved_research_shape` — #891 の形（label は小文字 7 値・scores は 4 軸の 0〜1・by）で research.set_verdicts へ渡す。
- `test_physical_value_times_ten_power_is_not_read_as_a_ratio`
- `test_copper_foil_absorption_check_runs_even_without_llm_and_budget`
- `test_claims_without_a_source_or_its_text_are_decided_without_the_llm` — 引用の無い文と、本文を取れなかった資料を引く文は、LLM に聞かずに決める。支持とは数えず、理由を必ず付ける。
- `test_important_claims_are_checked_first`
- `test_llm_failures_are_counted_marked_and_reach_gate_and_report`
- `test_llm_contradicted_claims_reach_the_gate_by_count`
- `test_broken_citation_marks_are_counted_and_warned`
- `test_not_found_always_carries_a_reason_naming_the_source`
- `test_research_progress_tolerates_missing_counters`

### backend/tests/test_research_view.py

目的: Deep Research の「調査の形」を画面に渡す写し（research_view）と、直した前提の試験。 目的: 調査の結果から発言の meta.shape（使った深さと形・勧め・置いた前提・表・つながり）を作り、出典を会話の引用番号とホストで持つこと。 埋まらない値は印と理由だけにし（値・抜き書きを作らない）、出典未確認のつながりに引用番号を付けないこと。自動は勧めるだけであること。 利用者が直した前提が、計画への入力と報告の冒頭に出ること。計画ができた時点で深さと形を画面へ知らせること。 根拠: 2026-12-18 利用者「エアコンの比較なら、各社の最新モデルと価格・性能を比較評価」「深く調べてつながりを示す」「一旦求めていることをブレストしてから調べる」。 画面が無く、利用者が調べ方を選べず、結果も文章の中の表と図でしか見られなかった。設計 docs/design-research-shape.md §7。検索・LLM は偽物（外へ出ない）。 対象: file:backend/app/workflows/research_view.py, route:ext-research-search

- `test_comparison_view_has_reference_ids_hosts_quotes_and_unknown_marks`
- `test_graph_view_links_carry_relation_and_source`
- `test_unsupported_link_has_no_citation`
- `test_auto_only_suggests_and_plain_run_has_no_table_or_graph`
- `test_fixed_assumptions_are_used_by_the_plan_and_shown` — 利用者が確かめた前提は、計画の依頼・計画・報告の冒頭・画面の写しに出る。深さと形は、計画の中身より先に画面へ知らせる。
- `test_plan_only_returns_the_budget_for_the_view`
- `test_frontend_style_table_is_generated_from_the_budget_table` — 画面の深さと形の選択は、表から作った 1 つの定義だけを読む。表を変えたら `python -m app.workflows.research_budget --write` で作り直す。
- `test_every_value_of_a_cell_reaches_the_view_with_its_own_source` — 目的: 1 つのマスに並べた値が、それぞれの抜き書きと出典つきで画面に届く。根拠: 表は、条件の違う値を 1 つに決めずに並べる（2026-12-25）。対象: comparison_view。

### backend/tests/test_resource_api.py

目的: 目的: 資源 API（submit・wait・cancel・release）が、認証・RBAC・CSRF を要し、不明・終了済みの lease で fail-closed なこと。 評価: 認証・RBAC・CSRF を要する。submit→wait→cancel→release が監査つきで動く。不明・終了済みの lease は fail-closed。 対象: feature:ai-resources, file:backend/app/resources

- `test_resource_api_requires_auth_rbac_and_csrf`
- `test_resource_api_submit_wait_cancel_release_and_audit_without_requirement_payload`
- `test_resource_api_unknown_and_finished_lease_fail_closed`

### backend/tests/test_resource_broker.py

目的: 目的: 資源 broker（lease の調停）が、待ち・解放・期限・複数デバイス・OOM の扱いで資源を取り違えないこと。 評価: 排他は解放後に許可され、shared-safe は共存。待っている要求は時計で打ち切らず、所有者の取消・max_wait で全状態を回収。固定デバイスを守り、複数デバイスの lease は独立。lease の TTL 失効で待ちを起こし、更新で延びる。OOM は冷却と予約の下限を上げる。解放要求は保持者に印を付けるだけで取り上げない。不可能な容量は即拒否。 対象: feature:ai-resources, file:backend/app/resources/broker.py

- `test_exclusive_waiter_is_granted_after_release_without_occupying_a_lease`
- `test_waiting_cancel_is_immediate_and_never_granted`
- `test_lease_ttl_expiry_wakes_waiter_and_renew_extends_deadline`
- `test_multi_device_leases_are_independent_and_fixed_device_is_respected`
- `test_shared_safe_leases_coexist_but_exclusive_waits`
- `test_level_zero_capacity_impossible_rejects_immediately_even_when_queue_requested`
- `test_fail_fast_rejects_temporary_contention_and_fit_scheduling_skips_large_waiter`
- `test_request_max_wait_and_owner_cancel_reclaim_all_state`
- `test_waiting_owner_cancel_preserves_active_lease_for_ttl_fail_safe`
- `test_oom_profile_enforces_cooldown_and_raised_reservation_floor`
- `test_release_request_marks_the_holder_without_taking_the_device_away` — LLM は broker の許可なく載る。抱えている相手へ伝える手段が要る。
- `test_release_request_leaves_other_devices_alone`
- `test_a_waiting_request_is_not_cut_off_by_the_clock` — 待っている要求を時計で打ち切らない。打ち切るのは頼んだ側が居なくなったとき。
- `test_oom_floor_above_device_total_is_ignored_and_expires` — 目的: OOM から学んだ下限が機器の総量を超えたら使わない（重みが載るなら一度は載せる既定の道へ戻す）。期限（6 時間）を過ぎた学びも使わない。

### backend/tests/test_resource_devices.py

目的: 目的: 資源のデバイス集合（観測・申告）が、重複・二重計上なく、構造化された理由を返すこと。 評価: 重複・未知の更新を拒否。偽のデバイス 2 つを二重計上しない。最新が無いとき選択した provider を再利用。provider の probe は UI 文言でなく構造化された理由を返す。provider 登録簿は予約を明示。 対象: feature:ai-resources, feature:system, file:backend/app/resources/devices.py

- `test_fake_device_collection_tracks_two_devices_without_double_counting_observed_usage`
- `test_device_collection_rejects_duplicates_and_unknown_updates`
- `test_observed_devices_accept_monitor_float_bytes`
- `test_observed_devices_reuse_selected_provider_when_latest_is_unavailable`
- `test_provider_registry_keeps_reservations_explicit`
- `test_provider_probe_returns_structured_reason_without_ui_text`

### backend/tests/test_resource_exclusive_step_aside.py

目的: device を占有したい要求が、常駐物へ退去を頼めることを守る。 音楽生成は GPU を単独で使う。LLM が載っているだけで待たされ、退いてくれと 言うことすらできないと、利用者側は exclusive を諦めて shared-safe に落とす しかない。そうすると LLM と場所を奪い合い、実際に OOM で落ちていた。 退くかどうかを決めるのは provider 側である。ここで守るのは「頼みが届くこと」と 「同居して構わない要求の扱いは変わらないこと」の2つ。

- `test_exclusive_request_asks_the_resident_llm_to_step_aside` — 空きは足りているのに exclusive というだけで塞がれていた経路。
- `test_exclusive_request_keeps_waiting_when_the_llm_is_in_use` — 退くかどうかは provider が決める。使用中なら待つ。
- `test_shared_requests_are_unaffected_and_do_not_evict_the_llm` — 同居して構わない要求の扱いは変えない。ASR/TTS はここを通る。
- `test_preferred_with_a_floor_shares_instead_of_waiting_for_the_llm_to_leave` — preferred は required ではない。
- `test_preferred_without_a_floor_still_waits_for_the_device` — 下限を言っていない要求は、これまでどおり占有しか受けない。
- `test_a_floor_larger_than_the_free_space_still_waits` — 動けない大きさで通してはいけない。通せば要求側が OOM で落ちる。
- `test_the_cheap_one_is_asked_first_and_the_llm_is_left_alone` — 安く戻せる方から頼む。足りたらそこでやめる。
- `test_the_llm_is_the_last_resort_when_the_cheap_one_is_not_enough` — 安い方を空けても足りないなら、最後に LLM へ頼む。
- `test_the_order_does_not_depend_on_the_provider_name` — 順は名前の並びではなく決めごとで決まる。名前を変えても入れ替わらない。

### backend/tests/test_resource_host_placement.py

目的: VRAMが空いていればVRAM、無ければRAM（host）へ流す配置。 画像生成のような計算律速の処理は、VRAMを奪ってLLMのKVを追い出すより、 RAMへ載せた方が全体として速い。LLMはRAMでは実用にならないので gpu0 に固定する。

- `test_vram_is_used_when_it_fits`
- `test_falls_back_to_host_when_vram_is_full` — LLMがVRAMを埋めていても、画像生成はRAMへ載って共存する。
- `test_preferred_order_wins_over_free_bytes` — RAMの方が空きが大きくても、VRAMが空いていればVRAMを選ぶ。
- `test_host_is_opt_in` — host を挙げていない要求へ黙って割り当てない。
- `test_llm_pins_itself_to_the_gpu` — LLMはメモリ帯域律速で、RAM配置では実用にならない。gpu0 に固定する。
- `test_host_device_is_registered_from_system_ram`
- `test_ram_uses_its_own_figure_not_the_vram_envelope` — 同じモデルでも置き場所で必要量が違う。
- `test_ram_without_its_own_figure_falls_back_to_the_vram_envelope` — 申告が無ければ従来どおり。黙って小さく見積もらない。
- `test_vram_placement_ignores_the_ram_figure` — RAM の数字で VRAM を受理しない。小さい方を使うと OOM する。
- `test_a_ram_figure_without_asking_for_ram_is_refused` — 使われない申告を黙って受け取らない。効かないことに気づけなくなる。
- `test_ram_is_not_lent_to_the_last_byte` — OSと他プロセスのための余白を残す。
- `test_a_machine_with_no_spare_ram_lends_nothing` — 余白を割り込んだら貸さない。負の空きを作らない。
- `test_the_leftover_is_lent_when_the_whole_thing_does_not_fit` — 全常駐が入らなくても、下限を満たせるなら空きぶんを貸す。
- `test_a_budget_below_the_floor_is_refused` — 下限を割る枠では動かない。貸しても OOM で落ちるだけである。
- `test_a_request_without_a_floor_still_needs_the_whole_thing` — 下限を申告しない要求の意味は変えない。黙って小さく貸さない。
- `test_a_full_card_lends_the_whole_requirement_not_more` — 空いていれば全常駐ぶんを貸す。空き全部を予約して他を締め出さない。
- `test_ram_is_never_lent_in_pieces` — RAM は分割して載せる先ではない。全部置ける空きが要る。
- `test_an_idle_llm_steps_aside_when_there_is_nowhere_else` — 他に置き場所が無いときだけ、使っていない LLM に退いてもらう。
- `test_an_llm_in_use_is_never_pulled_out` — 使用中なら降ろさない。実行中の推論を切らないのは provider の責任である。
- `test_a_request_that_already_fits_never_asks_anyone_to_move` — 置ける要求のために誰かを降ろさない。
- `test_stepping_aside_is_not_rate_limited` — 時計で縛らない。

### backend/tests/test_resource_load_profile_persistence.py

目的: 目的: 資源のロード実績の profile が永続化され、壊れても起動を止めないこと。 評価: 再構築後も実績が残り、期間・長さの上限と clear が効く。破損・未来の版のファイルは無視して起動を妨げない。置換の失敗は前の profile を守る。ロードの由来の分類は範囲・窓・1 回限りに従う。 対象: feature:ai-resources, file:backend/app/resources/telemetry.py

- `test_load_origin_classification_is_scoped_windowed_and_one_shot`
- `test_profiles_survive_reconstruction_and_respect_age_maxlen_and_clear`
- `test_corrupt_or_future_profile_file_is_ignored_without_startup_failure`
- `test_atomic_replace_failure_preserves_previous_profile_file`

### backend/tests/test_resource_queue_receipt.py

目的: 目的: 資源 broker の待ち列が、provider の drain が終わる前に所有者つきの受領を返しても、許可を待つ動作と判定を失わないこと。 評価: drain の終了前に所有者つきの受領を返す。受領が速くても acquire は許可まで待つ。fail-fast は provider の drain の判定を保つ。 対象: feature:ai-resources, file:backend/app/resources/broker.py

- `test_queue_returns_owned_receipt_before_provider_drain_finishes`
- `test_fail_fast_preserves_provider_drain_verdict`
- `test_acquire_still_waits_for_grant_after_fast_queue_receipt`

### backend/tests/test_resource_scheduler.py

目的: 目的: 資源の調停の順序（クラス・年齢・常駐の加点・公平性）の不変条件が壊れないこと。 評価: 要求は確信度が無ければ・デバイスが曖昧なら拒否。対話は同条件で背景より先。常駐の加点はクラスと年齢の保証を破れない。同点は FIFO。飢えた背景は先頭で評価される。既に許可を持つ所有者は公平性で減点。 対象: feature:ai-resources, file:backend/app/resources/scheduler.py

- `test_resource_request_requires_confidence_and_rejects_ambiguous_devices`
- `test_scheduler_invariant_interactive_precedes_background_under_equal_conditions`
- `test_scheduler_invariant_starved_background_gets_head_evaluation`
- `test_scheduler_invariant_fairness_penalizes_owner_with_existing_grant`
- `test_scheduler_invariant_residency_bonus_cannot_break_class_or_aging_guarantees`
- `test_scheduler_invariant_score_ties_are_fifo`

### backend/tests/test_resource_telemetry.py

目的: 目的: 資源のロード実績（telemetry）が、観測した値だけから有界に作られ、OOM 実績で下限を下げないこと。 評価: 最初のトークンは最新の保留中のロード標本だけを完了させる。見積もり形・不正な値の profile は拒否。有界な観測から nearest-rank の p90 を出す。OOM は件数を数え要件の下限を下げない。reset で消える。 対象: feature:ai-resources, file:backend/app/resources/telemetry.py

- `test_load_profiles_use_bounded_observed_samples_and_nearest_rank_p90`
- `test_load_profiles_reject_estimate_shaped_or_invalid_values`
- `test_oom_profile_counts_incidents_and_never_lowers_requirement_floor`
- `test_first_token_completes_only_the_latest_pending_load_sample`
- `test_reset_removes_events_and_profiles`

### backend/tests/test_route_callers.py

目的: API の入口のうち、画面にも配備の道具にも呼び手が見つからない物の台帳。理由の無い入口を増やさない。 目的: 画面を作り直すと、古い画面だけが呼んでいた入口が残る（2026-11-30 に 19 本、2026-12-23 に 21 本を消した）。残った入口は、守り・試験・ 地図の手間だけを増やす。新しく足した入口に呼び手が無ければ落とし、外から使う・画面はまだ無いなどの理由をここへ書かせる。 根拠: 2026-12-23 利用者「ルートの適正化を徹底」。調べた経緯は docs/route-consolidation.md 9 節。 対象: file:backend/app/main.py（全 router）, file:backend/app/feature_map.py（collect_api） 評価: 入口の道の決まった語（値の所で切った断片）が、全部そろって出てくるファイルが 1 つも無い入口を「呼び手なし」とする。GET 以外は、そのファイルに メソッドの名前も要る。ゆるい照合なので「呼び手あり」は証明ではない（続きのある道や似た語があれば通る。例: /home-notices は …/dismiss の呼び出しで通る）。逆の「呼び手なし」は、変数で道を組む画面を VARIABLE_PATHS で補えば当たる。台帳は増えても、使われるようになって残っていても落ちる。

- `test_every_route_has_a_caller_or_a_written_reason`
- `test_ledger_entries_and_variable_paths_are_real` — 台帳の項目が今ある入口で、理由があり、変数で組む画面のファイルが在ること（消えた物を指したまま守りが抜けないように）。
- `test_the_check_itself_finds_an_orphan` — 照合が効いていること: 呼び手の無い口・メソッドの違う口を見つけ、変数で組む口は見つけない。

### backend/tests/test_route_map.py

目的: 情報の伝達ルートの地図（backend/app/route_map.py）がコードの実際と食い違わないこと。 目的: 新しい AI・道具・通知・外部への出口・tmux への送り込みを足したのに地図へ書き忘れると落とし、 docs/ROUTE-MAP.md が地図のデータと一致していることを守る。地図に無いルートを足すと関門で落ちる。 根拠: 2026-11-27 利用者「情報伝達のルートを調査して明確にし、新たに AI を追加したり機能を開発する際は そのルートマップを保守する方法で開発を進めれば迷わないのではないか」。

- `test_map_data_is_well_formed`
- `test_owner_files_exist_and_ids_are_unique`
- `test_every_gateway_caller_is_on_the_map`
- `test_every_mcp_tool_is_on_the_map`
- `test_sandbox_allowed_tools_are_known_tools`
- `test_every_notification_kind_is_on_the_map`
- `test_every_external_egress_file_is_an_egress_owner`
- `test_every_tmux_injection_file_is_a_tmux_owner`
- `test_route_map_doc_matches_the_data`
- `test_route_verify_has_no_new_failures`
- `test_known_gaps_state_reason_issue_and_risk`
- `test_verify_detects_a_missing_owner_file`
- `test_verify_detects_an_unbacked_guard_claim_and_accepts_a_backed_one`
- `test_verify_ignores_a_marker_that_is_only_in_a_comment`
- `test_ssrf_claim_requires_destination_not_just_offline_policy`
- `test_ssrf_guard_cannot_use_imports_docstrings_or_llm_policy`
- `test_reviewed_provider_policy_evidence_is_not_a_generic_egress_guard`
- `test_node_ssrf_map_evidence_is_an_actual_call_site`
- `test_verify_finds_a_guard_through_an_imported_module`
- `test_verify_detects_an_egress_outside_the_map_and_accepts_allowed_or_guarded`
- `test_verify_still_checks_calls_of_an_egress_owner`
- `test_verify_sees_every_way_of_calling_out` — client を作らない一回きりの呼び出しも、出口として数える（2026-12-23 まで数えず、素の httpx.stream でのモデルの取得を見逃していた）。
- `test_verify_detects_names_that_vanished_or_are_missing_from_the_map`
- `test_known_gaps_do_not_fail_but_stale_ones_do`
- `test_func_calls_is_function_scoped`
- `test_unguarded_routes_are_listed_not_failed`
- `test_verify_checks_each_call_even_in_an_egress_owner`
- `test_verify_flags_an_egress_route_without_ssrf_guard_or_approval`
- `test_no_exact_duplicate_routes` — 同じ src・dst・channel・carries の完全な重複を作らない（同じ機能に別のルートを作らない決まり）。
- `test_route_map_api_requires_admin_and_matches_the_data`
- `test_map_apis_deny_authenticated_viewer_without_settings_permission` — 目的: ルート地図と機能地図を一般閲覧者に公開しない。根拠: 管理地図の settings.manage 境界。
- `test_lock_routes_show_where_the_lock_stops_and_where_it_goes_local` — 目的: 「鍵が効く所」の役割が地図のデータから正しく導かれること。クラウドへ出る道は stop（断る所）、
- `test_lock_gates_cover_the_lock_guards_and_exist_in_code`
- `test_ensure_external_allowed_alone_does_not_count_as_destination_check` — 目的: 素の httpx の呼び出しは、宛先の検査（guarded_* / pinned_* / check_destination）を同じ関数で通るときだけ「検査済み」。
- `test_verify_flags_an_llm_call_outside_the_map_and_accepts_owners_and_allowed`
- `test_llm_runtime_callers_of_the_real_tree_are_all_mapped`
- `test_ai_residency_and_the_addon_ai_runtime_edge_are_on_the_map`
- `test_knowledge_entrances_must_call_access_gate_by_syntax_not_by_word` — 目的: 知識の入口が資料の関所（access_gate）を **呼んでいる**ことを構文木で確かめる。コメント・文字列に語があるだけでは合格にしない。

### backend/tests/test_route_map_macos.py

目的: Mac のルートマップ（backend/app/route_map_macos.py）が、地図・コード・証拠の記録と食い違わないこと。 目的: 線を足したのに Mac での形を書き忘れる・置き換えの持ち主が消える・通っていない線を「通る」と出す、を止める。 根拠: 2026-12-23 利用者「MAC 用のルートマップも作って適切な動作を評価確認して」。 対象: app/route_map_macos.py・app/route_verify.check_macos・app/route_map_api.build・docs/ROUTE-MAP-MACOS.md。

- `test_every_route_is_classified_for_macos` — 目的: 地図の全部の線に Mac での形があり、1 本でも欠けたら気づける。
- `test_verify_covers_macos_and_catches_a_lost_marker` — 目的: 置き換えの持ち主のファイル・目印が消えたら、route-verify が不合格にする。
- `test_evidence_never_claims_more_than_was_seen` — 目的: 通っていない線を「通る」と出さない。
- `test_api_gives_macos_beside_the_unchanged_linux_map` — 目的: 画面が Linux と Mac を切り替えられ、Linux の地図の形は変わらない。
- `test_macos_document_matches_the_data` — 目的: docs/ROUTE-MAP-MACOS.md が、データと証拠の記録のとおりである。

### backend/tests/test_route_order.py

目的: API の口の並び順: より大まかな口が、後ろの細かい口の要求を取らないこと。 目的: FastAPI は登録した順に最初に合った口へ送る。値を取る口（{x}・{x:path}）を細かい口より前に置くと、細かい口の 要求を黙って取ってしまう。2026-12-19 に 2 件、利用者の画面で見つかった: - Maya のモデル登録の削除 DELETE /features/maya-s/models/{alias} が、汎用の段のモデルの口 /features/{feature_id}/models/{tier}（11/24）に取られ「この機能には段ごとのモデルがありません」で必ず断られた。 - ruri の読み込み・アンロード POST /models/retrieval/cpu/{id}/{load|unload} が、/models/{model:path}/load （Ollama の何でも受ける口。同日に Ollama ごと撤去した）に取られ、動いていない Ollama へつないで 500。 評価: 全部の口について、値の所へ「仮の値」と「ほかの口に出てくる決まった語」を入れた道を作り、最初に当たる口が その口自身であることを確かめる。先に当たったのが、その口より決まった語が少ない（より大まかな）口なら不合格。 決まった語の口が値の口より先にある（/apps/discover-project と /apps/{app_id}）のは意図どおりなので合格にする。 対象: backend/app/main.py の全 router（app/models_mgmt/router.py・app/features/router.py ほか）、WebSocket の口、設定で付く router（OpenCode・Add-on の MCP。付いていない環境でも並べて見る。2026-12-23）。

- `test_nested_routers_are_checked` — Add-on の実行の口（入れ子の router の中）も検査の対象に入っていること。
- `test_no_two_routes_answer_the_same_requests` — 目的: 値の名前だけが違う同じ形の口（/x/{id} と /x/{name}）を 2 つ作らないこと。後の口は決して呼ばれない。
- `test_no_broad_route_steals_a_narrower_one`

### backend/tests/test_runpod.py

目的: RunPod（外部の GPU）の組み込み: 鍵を出さない・external 固定・守る資料が渡らない・費用の上限・冷えた起動の待ち。 目的: (1) API キーは暗号化して保存し、API・画面・監査・ログへ中身を出さない（「設定済み」だけ） (2) RunPod の endpoint は trust=external・on_demand の推論ノードになり、昇格できず、守る資料・秘密の仕事は振られない （守るデータの指紋と一致した本文も外へは出ない） (3) 1 日の上限が未設定なら何も起動せず「上限を決めてください」、上限に達したら新しい要求を断り ControlDeck が起動した Pod を止める (4) 冷えた起動の間、要求は待って流れ（エラーにしない）、待つ間は「起動中」と見える (5) health の確認は worker を起こさない（/openai/v1/models を叩かない） 根拠: 2026-12-03 利用者の決定（RunPod は公開の重みの LLM だけ・家の秘密は渡さない・通信は家から始めるだけ）と最終計画 3.5 節。 RunPod の API は模擬（httpx.MockTransport）。実際の RunPod へは呼ばない（鍵が無い・費用がかかる）。 対象: feature:ai-gateway, api:PUT /api/v1/runpod/settings, file:backend/app/models_mgmt/runpod.py, file:backend/app/models_mgmt/runpod_api.py

- `test_key_is_encrypted_never_returned_or_logged`
- `test_wrong_key_is_explained_without_leaking`
- `test_endpoints_become_external_on_demand_nodes_and_cannot_be_promoted`
- `test_health_probe_does_not_wake_workers`
- `test_no_limit_blocks_everything_with_message`
- `test_limit_reached_refuses_requests_and_stops_managed_pods_only`
- `test_idle_managed_pod_is_stopped`
- `test_confidential_work_never_reaches_runpod`
- `test_protected_text_is_removed_from_external_candidates`
- `test_cold_start_waits_and_shows_warming`
- `test_gateway_lists_runpod_models_with_mark_even_when_blocked`
- `test_closed_team_and_roles_cannot_choose_runpod`
- `test_overview_shape_and_no_key`
- `test_current_cost_sums_pods_workers_and_storage` — 動いている Pod（0.5+0.3）＋ worker（2 GPU×0.6）＋前日のボリューム日割り（2.4/24）。上限までの時間も出る。
- `test_current_cost_stopped_is_zero_and_no_eta`
- `test_billing_calls_are_cached`
- `test_403_names_missing_scope_and_cost_degrades`

### backend/tests/test_runpod_auto.py

目的: RunPod のお任せの配線: Pod の推論ノード登録・仕事から自動の準備と片付け・一括処理の口。 目的: (1) 手動・お任せで作った vLLM の Pod は、作った時点で推論ノード（trust=external）へ「起動中」で登録され、 vLLM が答えたら使え、消せば外れる。宛先は `https://{podId}-{port}.proxy.runpod.net/v1` で、ControlDeck が作った Pod の id の形だけ（任意のホストは断る） (2) 推論の鍵は Pod ごとに新しい乱数・暗号化して保存し、推論のときだけ付ける。ControlDeck・ゲートウェイ・RunPod の鍵は Pod へ送らず、 Pod の鍵は監査・ログ・保存ファイルの平文に出ない (3) 仕事から自動で準備するのは「目録の印」か「手元の GPU に載らない大きさ」で、要求が送ってよい区分（public・open・dev）を名乗るときだけ。 区分を付けない要求（分からない）・守る区分は RunPod へ回さず断る（決まり「分からない区分は断る」） (4) 費用の守り（1 日の上限）は自動の準備でも必ず通る。使い終わった Pod は止めて削除・期限切れも削除・推論の最中は止めない (5) 一括処理の口（batch）は prepare → 使う → release で、例外でも片付け、守る区分は最初に断る 根拠: 2026-12-04 利用者「RunPod の操作を一切せずに ControlDeck からいい感じに操作したい」。1 日 5 ドルの上限が最優先。 RunPod は模擬（httpx.MockTransport）。実際の RunPod へは通信しない（鍵は未入力・費用がかかる）。 対象: feature:ai-gateway, file:backend/app/models_mgmt/runpod_auto.py, file:backend/app/models_mgmt/runpod_lifecycle.py, file:backend/app/models_mgmt/nodes.py

- `test_serve_pod_registers_pending_external_node_then_ready_then_delete_removes`
- `test_pod_gone_or_stopped_removes_the_node`
- `test_sync_endpoints_does_not_drop_pod_nodes`
- `test_pod_not_serving_yet_stays_pending`
- `test_pod_key_is_random_per_pod_encrypted_and_never_logged`
- `test_inference_sends_only_the_pod_key_never_controldeck_or_runpod_keys`
- `test_user_cannot_pass_their_own_api_key_flag`
- `test_only_proxy_hosts_of_created_pod_ids_are_accepted`
- `test_relay_refuses_a_tampered_pod_node`
- `test_class_helpers_allow_only_public_open_dev`
- `test_pod_node_is_not_used_when_the_request_does_not_name_a_public_class`
- `test_manually_made_endpoint_also_requires_a_public_class`
- `test_gateway_reads_class_from_header_and_treats_protected_as_confidential`
- `test_registered_model_with_public_class_is_prepared_and_registered_as_warming_node`
- `test_model_too_big_for_local_gpu_is_prepared_only_when_auto_is_on`
- `test_models_that_fit_locally_or_exist_locally_or_unknown_vram_are_left_alone`
- `test_unknown_or_protected_class_is_refused_without_any_runpod_call`
- `test_concurrent_requests_for_the_same_model_prepare_once`
- `test_run_models_api_validates_and_lists`
- `test_daily_limit_refuses_the_automatic_prepare_with_503`
- `test_no_limit_set_or_no_key_refuses_the_automatic_prepare`
- `test_pod_slot_limit_refuses_a_batch_pod`
- `test_idle_auto_pod_is_stopped_then_deleted_and_node_removed_but_busy_pod_is_kept`
- `test_forgotten_pod_is_deleted_after_its_deadline`
- `test_batch_prepares_yields_headers_and_always_releases`
- `test_batch_refuses_protected_or_unknown_class_before_creating_anything`
- `test_nexarch_mcp_tool_returns_how_to_use_and_release`
- `test_gateway_end_to_end_refuses_unknown_class_and_prepares_for_public` — ゲートウェイの入口で: 目録の印のあるモデルへ、区分なしは 403（RunPod を呼ばない）・public は準備して Serverless へ中継する。

### backend/tests/test_runpod_catalog.py

目的: RunPod の「使えるもの目録」と、Nexarch の担い手「RunPod の API サーバー」の試験。 目的: (1) 目録: 行ごとに重み・必要 VRAM の目安・Pod／Serverless の構成と実カタログの単価が出る。重みが公開されていない行（GLM-5.4）・大きすぎる行は 「用意できない」理由つきで、推測の数字を入れない (2) 見積り→確認(confirm)→用意の順で、1 日の上限を超える・区分が守る／不明なら RunPod へ何も送らない (3) Nexarch: 守る資料・区分不明・閉じたチームでは担い手に入れられず・走らせず、public のチームだけ。同じモデルは使い回し、チームの上限を超える準備は断る (4) アイドルで止める時間（チームの idle_min）を見張りが使う (5) OpenCode の設定が区分のヘッダを付ける（RunPod のノードは区分を名乗る要求だけ振られる） 根拠: 2026-12-04 利用者「RunPod の利用効率・開発用の API サーバーとして Nexarch などに柔軟に組み込めるように／カタログにして Models に追加」。上限は 1 日 5 ドル。 RunPod の API は全部模擬（httpx.MockTransport）。本物の API・お金のかかる操作は呼ばない。 対象: feature:ai-gateway, api:GET /api/v1/runpod/catalog, file:backend/app/models_mgmt/runpod_catalog.py, file:backend/app/models_mgmt/runpod_team.py

- `test_catalog_rows_have_weights_vram_and_cheapest_plans`
- `test_rows_that_cannot_be_prepared_say_why_and_have_no_made_up_numbers`
- `test_catalog_without_key_returns_the_table_without_prices`
- `test_estimate_does_not_create_and_flags_over_limit`
- `test_prepare_needs_confirm_and_a_public_class_and_respects_limit`
- `test_shape_is_explicit_not_decided_by_hours`
- `test_catalog_api_reads_and_prepare_is_audited`
- `test_team_cannot_use_runpod_when_class_unknown_protected_or_closed`
- `test_member_model_must_be_a_servable_catalog_row`
- `test_dispatch_blocker_and_candidates_exclude_runpod_when_not_allowed`
- `test_ensure_server_refuses_protected_class_without_calling_runpod`
- `test_ensure_server_creates_once_then_reuses_and_records_idle`
- `test_team_limit_refuses_a_prepare_that_would_cost_more`
- `test_pod_is_stopped_after_the_teams_idle_minutes_not_the_global_ones`
- `test_opencode_config_carries_data_class_header_only_when_given`
- `test_clean_config_bounds`
- `test_rows_carry_the_latest_successful_measured_eval`

### backend/tests/test_runpod_engines.py

目的: RunPod の Strata・Maya のエンジンの行（試作）の試験。 目的: (1) 目録にエンジンの行があり、行ごとに Pod／Serverless の可否と理由（shapes）を持つ。既定（設定を切ったまま）は Pod も作れない (2) 設定「エンジンを使う」を入れると Strata の行だけ Pod が作れ、Maya は公式イメージが無いので理由つきで断る。Serverless は理由つきで断る (3) Strata の Pod は公式イメージ・環境変数の台本・Pod ごとの鍵（環境変数 API_KEY）・8080 の口で作られ、ControlDeck の鍵は渡さず、ノードは 8080 の中継へ登録される (4) ボリュームがあれば Secure Cloud で付ける（無ければ付けない）。見積りに月額と「消さない限り課金が続く」を出す。使っていないボリュームだけを消せる (5) 「試しに動かす」は Strata の行でも 起こす→1 回推論→必ず消す。上限は 1 回 1 ドルまで 根拠: 2026-12-05 利用者「Strata とか Maya を使って大きなモデルを動かせるように」「Inkling を安い GPU で Strata で起動できるか確認」。RunPod の API は全部模擬。 対象: feature:ai-gateway, api:POST /api/v1/runpod/catalog/eval, file:backend/app/models_mgmt/runpod_engines.py

- `test_engine_rows_have_shapes_and_are_off_by_default`
- `test_flag_enables_strata_pod_but_never_serverless_or_maya`
- `test_strata_pod_uses_official_image_env_script_pod_key_and_8080`
- `test_existing_volume_is_mounted_secure_only_and_estimate_shows_monthly_cost`
- `test_unused_volumes_can_be_deleted_but_used_and_foreign_ones_stay`
- `test_eval_on_strata_row_runs_infers_and_deletes_with_one_dollar_cap`
- `test_eval_on_strata_row_refuses_when_flag_off`

### backend/tests/test_runpod_eval.py

目的: RunPod の「試しに動かす（評価）」と、目録の小さな GPU の行・GPU の選択の試験。 目的: (1) 小さなモデル（4B・14B FP8・埋め込み 0.6B）の行が重みの計算値つきで目録にあり、「試しに動かす」の対象（必要 VRAM 24 GB 以下）になる。大きい行は対象外 (2) 行・見積りに必要 VRAM を満たす GPU の候補（安い順・在庫つき）が出て、gpu_id で選ぶとその GPU で作る。足りない・知らない GPU は作らない (3) 評価は 起こす→1 回推論→速さ（tok/s）・起動までの秒・費用を記録→削除 を 1 操作で行い、履歴に残る。成功・推論失敗・起動失敗・削除失敗のどれでも作った Pod が残らない（削除の失敗は結果に出す） (4) 守り: confirm なしでは始めない・1 回の上限（既定 0.5 ドル）を超える構成は作らない・同時に 2 つは動かさない・区分は public 固定（1 日の上限・同時 Pod 数は prepare の中） (5) チームの担い手にできるのはチャットの行だけ 根拠: 2026-12-05 利用者「RunPod はもっと小さな GPU で評価できるように」。RunPod の API は全部模擬（httpx.MockTransport）。本物の API・お金のかかる操作は呼ばない。 対象: feature:ai-gateway, api:POST /api/v1/runpod/catalog/eval, file:backend/app/models_mgmt/runpod_eval.py

- `test_small_models_are_in_the_catalog_with_computed_weights_and_sources`
- `test_plan_lists_gpu_options_cheapest_first_with_availability`
- `test_chosen_gpu_is_used_and_unknown_or_too_small_gpu_is_refused`
- `test_team_model_must_be_a_chat_row`
- `test_eval_runs_once_records_speed_seconds_cost_and_deletes_the_pod`
- `test_eval_embedding_reports_dimensions_without_made_up_speed`
- `test_eval_failure_still_leaves_no_pod`
- `test_eval_delete_failure_is_reported_not_hidden`
- `test_eval_refuses_over_per_run_limit_and_big_rows_before_creating`
- `test_eval_respects_daily_limit_and_pod_slots`
- `test_start_needs_confirm_and_runs_one_at_a_time_in_background`
- `test_eval_api_is_audited_and_history_is_readable`
- `test_eval_cost_is_rate_times_elapsed_seconds`

### backend/tests/test_runpod_lifecycle.py

目的: RunPod の「準備から片付けまで」（作成・削除・お任せ）の試験。 目的: (1) 作った物に cd- の印と記録が付き、**削除・自動削除は ControlDeck が作った物だけ**（利用者が RunPod で作った物は force_foreign が要る） (2) 費用の守りが backend で掛かる: 見込み額が今日の残りを超えれば断る・同時の Pod の数・止まったまま N 時間の Pod は削除・Serverless の worker 最小は 0 固定 (3) 環境変数に ControlDeck・ゲートウェイ・RunPod の鍵を入れさせない (4) お任せの判断（形・GPU・上限・片付け）: 短い推論は Serverless・30 分以上は Pod・必要 VRAM を満たす最安・在庫なしは次・上限に収まらなければ作らない・ 守る区分の資料は送り先を選ぶ段で断る・作った endpoint は推論ノードに登録され、消せば外れる (5) 全操作が監査に残り、鍵・環境変数の値は残らない 根拠: 2026-12-04 利用者「Pod を作ったり…準備を丸々やってほしい／ユーザは RunPod の操作を一切せずに ControlDeck からいい感じに操作したい」。1 日 5 ドルの上限が最優先。 RunPod の API は模擬（httpx.MockTransport）。実際の RunPod へは呼ばない（鍵が無い・費用がかかる）。 対象: feature:ai-gateway, api:POST /api/v1/runpod/pods, file:backend/app/models_mgmt/runpod_lifecycle.py

- `test_gpu_catalog_lists_price_vram_sorted_cheapest_first`
- `test_gpu_catalog_sends_product_and_decide_uses_price_of_the_shape` — 目的: include=AVAILABILITY には product が必須（無いと 400）。形ごとの単価で比べ、使えない形（0）の GPU は候補にしない。
- `test_list_templates_reads_real_shape` — 本物の応答 {"pagination":{...},"templates":[...]} を読める。
- `test_pod_create_marks_name_records_id_and_supports_cpu`
- `test_dry_run_creates_nothing_and_returns_estimate`
- `test_estimate_over_remaining_budget_is_refused_in_japanese_without_calling_runpod`
- `test_todays_spend_counts_toward_the_estimate`
- `test_no_limit_set_means_nothing_is_created`
- `test_concurrent_pod_limit_is_enforced_and_configurable`
- `test_starting_an_existing_pod_goes_through_the_same_guard`
- `test_serverless_min_workers_is_forced_to_zero_and_registered_as_external_node`
- `test_env_with_controldeck_or_gateway_or_runpod_keys_is_refused`
- `test_delete_is_limited_to_created_things_unless_forced`
- `test_template_and_volume_create_and_delete`
- `test_stopped_pods_are_deleted_after_n_hours_only_for_controldeck_pods`
- `test_stopped_deletion_can_be_disabled_and_guard_runs_it`
- `test_auto_pod_is_deleted_as_soon_as_it_stops`
- `test_decide_shape_by_duration_and_cheapest_gpu_meeting_vram`
- `test_decide_refuses_when_over_budget_or_pods_full_or_no_gpu`
- `test_estimate_vram_from_model_name`
- `test_auto_prepare_creates_serverless_and_registers_node_then_reuses_it`
- `test_auto_prepare_long_job_makes_pod_waits_ready_and_release_deletes`
- `test_auto_prepare_pod_not_ready_is_deleted_to_stop_billing`
- `test_auto_prepare_falls_back_to_next_cheapest_gpu_when_out_of_stock`
- `test_auto_prepare_never_exceeds_the_daily_limit`
- `test_auto_prepare_refuses_protected_data_before_any_call`
- `test_auto_prepare_refuses_unknown_data_class_before_any_call` — 目的: 区分が分からない（空・未知）の仕事を RunPod へ送らない。根拠: 決まり「外部の機械は分からない区分を断る」（2026-12-04 Opus の確認で禁止の一覧から許可の一覧へ）。
- `test_auto_can_be_switched_off`
- `test_emergency_stop_stops_managed_pods_scales_endpoints_and_turns_auto_off`
- `test_api_create_delete_audited_without_secrets`
- `test_mcp_tools_are_thin_and_return_refusals_as_errors`

### backend/tests/test_runtime_catalog.py

目的: ランタイム共通の目録・設定の形・ファイルからの登録の読み取り（run3 共通バックエンド API）。 目的: Models 画面の共通部品（RuntimeCatalog・RuntimeSettings・RuntimeRegisterFromFile）が 読む 3 つの API を守る。 - 目録は全ランタイムを並べ、載せる repo は確認済みのものだけにする。大きさの分からない行は size_gib を null にし、推測値（URL・大きさ・sha）を書かない（取得の開始時に HF の API から読む）。 - 設定の形は 6 つの並びを全ランタイムで揃え、欄の id・選択肢・上限を実際の保存 API （LlamaInstanceBody・RadianceModelBody・SlyRadianceModelBody・StrataModelBody・ MayaInstanceSettingsBody / MayaRegisterBody）と一致させる。 ランタイムに無い欄（Sly の prefix cache など）は出さず、always_on に理由を書く。 - ファイルからの登録は新規選択を /data1tb と /data2tb の中だけにし、realpath で symlink の 外抜けを断る。GGUF ヘッダ・config.json は読む量と件数を制限して読む。 根拠: 2026-11-28 利用者の追加の要望「Radiance・Strata・Maya にも同じ取得機能を入れ、目録を 作り直して。各詳細設定を極力統一して」と docs/PLAN-model-catalog.md「run3 共通バックエンド API」。 以前は目録と設定の形が画面ごとに別々で、ランタイムごとの検証と食い違っていた。 追加（Nexarch #19）: 調査済みの repo id とファイル名を実 API へ反映し、llama.cpp と Radiance の空目録を解消する。Maya の owner の誤記（peasmith）を直し、Strata の新行は GSQ-RCO・Unsloth UD-*・Q8_0 だけに絞る。全 5 ランタイムから共通の HF 取得 Job を 停止・再開・取り消しできる道を接続する。根拠: docs/PLAN-model-catalog.md「目録候補」と .nexarch/brief-runtime-unify.md「大きさ・sha は取得の開始時に HF の API から読む」。

- `test_catalog_has_every_runtime_and_no_guessed_sizes` — 目的: 目録が 5 ランタイムを並べ、出どころの確かな行だけを載せること。
- `test_catalog_entries_are_looked_up_by_runtime` — 目的: 取得の API が目録の行をランタイム＋id で引けること（別ランタイムの id を混ぜない）。
- `test_capabilities_share_the_same_section_order` — 目的: 全ランタイムの設定画面が同じ 6 つの並びで出ること（バラバラにしない）。
- `test_capability_fields_match_the_save_api` — 目的: 設定の欄の id・選択肢・上限を、実際の保存 API の検証と同じにすること。
- `test_capability_ids_are_unique_and_defaults_fit_the_choices` — 目的: 同じ設定を 2 つの節に出さないこと。数値の既定が範囲内・選択の既定が選択肢内に
- `test_acquire_register_rejects_what_the_sly_save_api_rejects` — 目的: 取得ジョブの登録引数（AcquireRegister）が、Sly-Radiance の保存 API と同じ値を
- `test_acquire_register_rejects_fields_the_runtime_would_ignore` — 目的: 取得後の登録で、そのランタイムが使わない欄を 422 にすること。
- `test_maya_capabilities_survive_a_broken_settings_file` — 目的: Maya の settings.json が壊れていても、既定へ戻して共通の設定 API を返すこと。
- `test_sly_prefix_cache_is_always_on_and_has_no_field` — 目的: Sly の prefix cache を切る欄を設定の形に出さず、常時オンとだけ注記すること。
- `test_radiance_speculative_tokens_defaults_to_auto` — 目的: Radiance の先読みの既定を保存 API と同じ「自動（null）」にすること。
- `test_inspect_reads_gguf_header_and_says_which_runtimes_can_use_it` — 目的: GGUF を選んだとき、ヘッダから量子化・文脈長・系列を読み、使えるランタイムを返すこと。
- `test_inspect_reads_a_safetensors_folder_config` — 目的: config.json のあるフォルダを Sly 用（safetensors）と判定し、量子化の方式を読むこと。
- `test_new_selection_is_refused_outside_the_allowed_roots` — 目的: 新規の選択・登録を /data1tb と /data2tb の中だけにし、symlink で外へ抜けさせないこと。
- `test_broken_gguf_does_not_stop_the_register_screen` — 目的: 壊れたファイル・GGUF でないファイルでも例外にせず、形式 unknown として返すこと。
- `test_common_models_api_is_exposed` — 目的: 目録・設定の形・ファイルの読み取りが認証つきの API から見えること。
- `test_acquire_rejects_rows_without_a_hf_repo_and_maya_register` — 目的: HF から取れない行（Strata など）と Maya の取得後登録を共通 API で断ること。
- `test_acquire_job_reads_sizes_at_start_and_keeps_the_runtime` — 目的: 目録の行から作る取得 Job が、大きさを推測せず開始時に読み、登録先のランタイムを残すこと。
- `test_rad_file_is_offered_to_radiance_only` — 目的: Radiance の .rad を Sly-Radiance（safetensors フォルダ）へ、Sly のフォルダを
- `test_researched_rows_keep_only_confirmed_repo_ids_and_file_names` — 目的: 調査で確かめた repo id・ファイル名・大きさがそのまま API に出ること。
- `test_strata_new_rows_use_only_supported_quantizations` — 目的: Strata の HF の行（第三者の無検閲版）が、Strata の動かせる量子化（GSQ-RCO・Unsloth UD）だけであること。
- `test_all_five_runtimes_can_start_the_common_hf_job` — 目的: 全 5 ランタイムが共通の取得 Job を始め、停止・再開・取消の道に載ること。
- `test_catalog_files_endpoint_lists_only_the_selected_quantization` — 目的: GGUF の量子化行のファイル一覧がサブフォルダの分割全片だけを返すこと。
- `test_new_registration_rejects_outside_paths_even_with_wide_files_config` — 目的: 新規登録 API が Files の許可ルートを広く設定しても 2 ルート外を断ること。
- `test_strata_hand_table_follows_0_2_34_and_hides_unrunnable_rows` — 目的: Strata の手の表（本体を読めないとき）が 0.2.34 の上流に合い、動かない行（DeepSeek V4.1 の古い量子化・Inkling の提供終了の 9 種・
- `test_live_strata_rows_offer_new_builds_and_hide_unknown_uncensored_ones` — 目的: 本体の目録を読めたとき、手の表にある新しい量子化は登録でき、手の表に無い無検閲（作り手を確かめていない物）は出ないこと。
- `test_uncensored_catalog_rows_come_only_from_whitelisted_makers` — 目的: 2026-12-19 に白名単へ足した SC117・OpenUncensored の行が出る。白名単の外・名前の似た別人の行は出ない。

### backend/tests/test_runtime_policy.py

目的: **未記入**

- `test_runtime_policy_roundtrip`
- `test_default_model_ref_is_dropped_from_policy` — RuntimePolicy から未使用の default_model_ref を消し、古い設定ファイルも読める。
- `test_removed_runtimes_in_old_policy_are_read_as_the_default_runtime` — 目的: Ollama（と撤去済みの Lucebox）を選んだままの古い設定ファイルが、エラーにならず既定のランタイムとして読めること。
- `test_runtime_environment_lists_no_ollama` — 目的: 実行環境の一覧（Models の「ランタイム」の選択肢）に Ollama が出ないこと。
- `test_runtime_policy_rejects_invalid_limits`
- `test_runtime_policy_saved_before_the_report_length_was_dropped_still_loads` — 「レポートの長さ」の設定はやめた（2026-12-25）。前の版が保存した値があっても、ほかの値を読む。
- `test_model_output_tokens_uses_llama_instance_and_caps_unlimited`
- `test_preferred_models_are_per_runtime_and_survive_restart`
- `test_preference_save_does_not_start_stop_or_change_gpu`

### backend/tests/test_runtime_provider.py

目的: 目的: LLM の runtime provider（OpenAI 互換・llama.cpp）の呼び出しが、ストリーム・構造化出力・取消・秘匿の約束を守ること。 評価: OpenAI のストリームは本文・思考・usage を正規化。構造化出力は方言のフォールバックを使い、サーバーの失敗は再試行しない。撤去した Ollama の宛先は汎用の OpenAI 互換として扱う。llama.cpp は Vulkan と ROCm で同じ選択。local-only の通信は proxy を使わず、リダイレクトを追わない。取消で active の登録を片付ける。 対象: feature:models, file:backend/app/models_mgmt

- `test_openai_stream_normalizes_content_thinking_and_usage`
- `test_removed_ollama_port_is_a_generic_openai_endpoint` — 目的: 撤去した Ollama の宛先（127.0.0.1:11434）は専用の native 経路（/api/chat）を持たず、汎用の OpenAI 互換として扱われること。
- `test_complete_structured_output_uses_generic_dialect_fallbacks`
- `test_llama_cpp_structured_output_uses_openai_schema_without_backend_dependency`
- `test_structured_dialect_error_does_not_retry_server_failure`
- `test_llama_cpp_provider_selection_is_same_for_vulkan_and_rocm`
- `test_explicit_cancel_and_task_cancel_cleanup_active_registry`
- `test_chat_job_cancel_notifies_runtime_before_generic_cancel`
- `test_local_only_transport_ignores_proxy_and_never_follows_redirect` — A redirect cannot forward a confidential request to another destination.
- `test_managed_chat_tokenizer_is_guarded_before_post`
- `test_a_model_that_could_not_start_says_the_recorded_reason` — 目的: 起動できなかったとき、書き留めた理由（メモリー不足と空きの量）を会話へ出す。書き留めが無ければ今までの文。

### backend/tests/test_rustxng.py

目的: RustXNG（SearXNG と同じ形で答える検索エンジン）の導入・設定・検索。 目的: - 導入: 版と SHA-256 の合う実行ファイルだけが置かれ、合わなければ何も残らないこと。 - 設定: 「検索サイトの結果の画面も読む」は既定で切。管理者だけが変えられ、変えたら TOML が書き直され、動いていれば起動し直すこと。 - 検索: 選んだときだけ RustXNG へ聞き、名前が出典とエラーに出て、切の設定を検索の側から素通りできないこと。 根拠: 2026-12-25 利用者「SearXNGよりRustXNGの方がいいとかあるか？評価して。」「画面を読む機能を設定できるようにし、規定OfFとしておいて」。 結果の画面の自動取得を規約で禁じているサイトがある（docs/research-rustxng.md）。何も選んでいない利用者の動きは変えない （そちらは test_macos_ai・test_offline_research・test_searxng_helper が同じ期待値のまま見る）。 対象: file:backend/app/features/rustxng.py, file:backend/app/workflows/searxng.py, file:backend/app/workflows/research_tools.py, file:scripts/setup-rustxng.sh, api:PUT /api/v1/features/rustxng/settings 評価: 本物の RustXNG は使わない（取得していない）。偽の実行ファイルと手元の HTTP サーバーで、置かれた物・渡した設定・届いた問い合わせを見る。

- `test_setup_pins_the_official_version_and_hashes` — 目的: 取りに行く版・場所・SHA-256 が、確かめた値から黙って変わらないこと。対象: setup-rustxng.sh・registry の pinned。
- `test_setup_leaves_nothing_when_the_file_does_not_match` — 目的: すり替わった物・途中で切れた物・無かった物を、置きも動かしもしないこと。評価: 失敗で終わり、導入先は空、登録もされない。
- `test_setup_installs_once_and_registers` — 目的: 合う物は置かれ、既定の設定（画面を読まない・この機械からだけ）で登録され、2 度目は取りに行かないこと。
- `test_automatic_updates_do_not_fetch_it` — 目的: 取りに行くのは利用者が押したときだけであること。対象: 毎日の自動更新の対象。評価: 版を固定した機能は外れ、ほかは残る。
- `test_reading_pages_is_off_unless_clearly_on` — 目的: 何も選んでいない・設定が読めない・形が違うときは、画面を読まないこと。評価: 窓口は SearXNG、TOML に検索元の指定が無い。
- `test_the_setting_rewrites_the_config_and_restarts` — 目的: 入切がすぐ効くこと。評価: 動いていれば止めてから新しい設定で起動し、止まっていれば止まったまま。
- `test_a_failed_restart_is_reported_and_never_keeps_the_old_config_running` — 目的: 切にしたのに前の設定のまま動き続けることを、黙って見過ごさないこと。
- `test_it_does_not_start_when_the_config_cannot_be_written` — 目的: 設定を書けないとき、前の設定（画面を読む）のまま起動しないこと。対象: _start_registered_app。評価: OS に起動を頼まず、理由を返す。
- `test_only_administrators_can_change_it` — 目的: 規約に関わる設定を、管理者だけが変えられること。評価: ほかの役割は 403。知らない項目・真偽でない値・未導入の窓口は 422 で、設定は変わらない。断った変更も監査に残る。
- `test_the_chosen_window_answers_and_is_named` — 目的: 選んだ窓口へ、SearXNG と同じ形で聞き、出典に実際の名前が付くこと。対象: engine_search・画像の検索。評価: 届いた問い合わせと結果。
- `test_the_off_setting_cannot_be_bypassed_from_a_search` — 目的: 画面を読まない設定を、検索元の名指し（engines・検索の語の !bing）で素通りさせないこと。
- `test_a_site_filter_keeps_only_that_site` — 目的: site: で場所を絞る検索（官公庁の資料・特許の番号探し・掲示板）に、頼んでいない場所の結果を混ぜないこと。
- `test_a_failure_names_the_window_and_does_not_switch` — 目的: RustXNG を選んだ Mac で、つながらないときに検索の語を黙って DuckDuckGo へ送らず、失敗に実際の窓口の名前が出ること。
- `test_the_name_reaches_the_sources_of_a_report` — 目的: 出典の一覧に、実際に使った窓口の名前が出ること。対象: run_search_tool・research_intent。評価: RustXNG の結果だけに名前が付き、ほかは web。
- `test_warmup_starts_the_chosen_window` — 目的: 先読みの起動が、選んだ窓口に向くこと。評価: 返る URL と、起動を頼んだ窓口。

### backend/tests/test_samplebook_chat.py

目的: サンプルブック API と Chat アシスタント API のテスト。

- `test_all_samples_are_valid` — 全サンプル定義がエンジン検証を通ること（ノード追加/変更時の回帰検知）。
- `test_every_node_has_complete_canonical_documentation`
- `test_catalog_covers_only_known_node_types` — LLM カタログのノード type が実行エンジンに存在すること。
- `test_samples_list_and_install`
- `test_every_sample_is_safe_previewable_and_publishable` — サンプルが見本だけで終わらず、コピー直後に公開できることを保証する。
- `test_complex_order_sample_executes_with_typed_outputs` — 複合サンプルは公開できるだけでなく、外部依存なしで最終出力まで実行できる。
- `test_regression_batch_sample_executes_and_asserts_typed_output`
- `test_time_travel_sample_replays_historical_and_current_versions`
- `test_ai_patch_sample_fails_then_diagnosis_patch_recovers`
- `test_pc_state_recovery_sample_persists_progress`
- `test_install_substitutes_llm_model` — コピー時に base_url/model を渡すとサンプル既定 LLM が差し替わる。
- `test_register_workflow_validates_definition`
- `test_generated_definition_validator`
- `test_persistent_chat_defaults_to_fast_non_thinking_mode`

### backend/tests/test_sandbox_gateway.py

目的: サンドボックスの LLM 中継（app.maintenance.sandbox_gateway）。 目的と根拠: 箱から本番のモデル切り替え（POST .../models/{m}/load）を鍵なしで呼べた（2026-11-21 実測）。 中継は許した呼び出しだけを通し、Authorization・Cookie を上流へ渡さず、本文・同時実行に上限を持つ。 上流は httpx.MockTransport の偽物。 MCP の中継（P2a、2026-11-21）の目的と根拠: 箱の AI に ControlDeck の道具（Project Lab の実行など）を使わせたいが、 箱へ MCP のトークンは置けない。トークンは箱の外の中継だけが持ち、箱から来た Authorization は捨てて付け替える。 呼べる道具は許可の一覧だけに絞り、一覧（/tools）も同じ範囲にする。

- `test_only_allowed_calls_pass_and_load_needs_allow_load`
- `test_models_response_passes_through_with_vision_and_loaded` — 目的: 中継は /models の応答の中身を変えない（vision・loaded がそのまま箱へ届く）。
- `test_headers_are_replaced_not_forwarded`
- `test_body_over_32_mib_is_413`
- `test_stream_chunks_arrive_separately`
- `test_concurrency_limit_returns_429_without_waiting`
- `test_upstream_down_is_502_and_slot_is_released`
- `test_cloud_models_are_refused_unless_allowed` — 箱の OpenCode はローカル LLM だけ（2026-11-21 利用者）。外部のモデルへの chat は既定で断り、上流へ送らない。
- `test_mcp_paths_need_the_relay_token_and_are_closed_without_it`
- `test_mcp_authorization_is_replaced_with_the_relays_token`
- `test_mcp_call_outside_the_allowlist_is_403_and_never_reaches_upstream`
- `test_mcp_tools_listing_is_narrowed_and_renewed_token_is_not_passed_on`
- `test_mcp_upstream_errors_pass_through_and_token_stays_out_of_logs`
- `test_relay_reads_the_token_from_the_environment_not_argv`
- `test_relay_adopts_the_renewed_mcp_token_and_never_shows_it_to_the_box` — 目的: 上流は期限切れの token を通さないので、中継は上流が返す更新後の token へ乗り換える。箱へは見せない。
- `test_relay_keepalive_renews_the_token_while_idle` — 目的: 使われないまま 8 時間たっても token が切れないよう、中継が定期的に上流へ問い合わせて更新する。
- `test_redact_response_headers_drops_token_and_cookies_case_insensitively` — 目的: 上流の応答の頭から、更新後の MCP トークン・Cookie・接続の頭を、大文字小文字に関係なく除く（箱へ渡さない）。

### backend/tests/test_scope_audit_names.py

目的: 担当範囲の監査は、ファイルの名前の書き方に惑わされない。 目的: 範囲の外を変えたファイルを漏らさず、範囲の中の普通の名前を外と言わない。 根拠: 2026-12-23 の再評価。git の出力を文字として受けると、名前の中の文字で行が分かれたり、引用符の付いた名前と照らしたりしていた。 対象: file:backend/app/board/scope_guard.py 評価: 名前の形ごとに、範囲の中と外を取り違えない。

- `test_names_are_compared_as_they_are`
- `test_a_file_taken_from_outside_is_told`
- `test_a_name_that_looks_like_a_move_is_told`
- `test_the_change_gate_reads_names_and_lines_as_they_are`
- `test_the_change_gate_reads_a_file_that_became_a_link` — ファイルの種類が変わると、git は 1 つの名前に差分を 2 つ出す。
- `test_the_change_gate_does_not_follow_the_users_way_of_showing` — 利用者の差分の見せ方の設定で、前のファイルに次のファイルの行が混ざらない。

### backend/tests/test_search_bench.py

目的: 検索の評価の物差し（tests/bench/search_bench.py）の部品の試験。物差しが狂うと、後で改善案の採否を誤るので、指標の計算・問いの集まりの形・判定器の採点を固定する。 目的: 指標（Recall・MRR・nDCG・重複率・種類の偏り）と DeepResearch の決定論の検査（数値・倍率・架空の引用）が定義どおりに出ること。 根拠: 2026-12-02 の検索の全面見直しで、入口ごとに同じ問い・同じ指標で測る必要があった。守る資料の文を問いに入れない決まりもここで確かめる。

- `test_score_items_recall_mrr_ndcg_follow_the_definitions`
- `test_recall_denominator_is_min_of_units_and_k`
- `test_duplicates_and_kind_stats`
- `test_news_unit_matches_any_title_alias_once`
- `test_aggregate_counts_errors_as_zero_and_skips_unresolved`
- `test_question_file_is_well_formed_and_uses_public_material_only`
- `test_every_entry_has_questions_and_a_route`
- `test_numeric_accuracy_and_ratio_check_are_deterministic`
- `test_fabricated_citations_flags_out_of_range_numbers_and_unknown_urls`
- `test_judge_scores_precision_recall_on_the_unsupported_side`
- `test_cited_claims_pair_sentences_with_their_source`
- `test_gold_seed_covers_every_verdict_label`

### backend/tests/test_search_weights.py

目的: 串刺し検索の重み付け（knowledge/search_weights・unified_search の Params.intent_weights。新しさの減衰は効果が無く入れなかった）。 目的（根拠: 2026-12-13 利用者「検索の重み付けできないか？技術要素とか最新情報とか」「軽量な検索方法」。評価は ~/ControlDeck-評価/2026-12-13-第二の脳の手法/重みの評価.md）: - A 新しさの減衰: 種類ごとの半減期で係数が下がり、床より下がらず、日付なし・減衰なしの種類は 1.0 のこと。 - B 問いの性格: 見本との近さから重みを出し、埋め込みが無い・見本が無い・決め手が弱いときは均等（係数なし）のこと。語の表を持たないこと。 - 既定は切: 切のとき順位も点も変わらず、入にすると点が変わること。

- `test_material_kind_reads_the_ident_not_the_wording` — 資料の種類は検索の type そのもの（2026-12-13: 講座・参照コード・ベンチマークは Noesis の文書の ident で決まる 1 つの type。一般とは別）。
- `test_intent_weights_are_uniform_without_vector_exemplars_or_clear_winner`
- `test_kind_factors_follow_the_single_table_and_stay_in_range`
- `test_intent_weights_default_on_only_for_the_ai_paths`
- `test_search_unchanged_without_vector_or_for_the_screen`

### backend/tests/test_searxng_helper.py

目的: 検索の窓口（SearXNG・RustXNG）の起動・停止・待ちのテスト。RustXNG だけの決まりは test_rustxng.py。

- `test_resolve_url_defaults_to_local`
- `test_default_url_autodetects_registered_app` — 管理アプリ「SearXNG」「RustXNG」の web_port から既定 URL を自動検出する。もう一方の窓口の番号とは混ざらない。
- `test_is_local_detection`
- `test_ensure_running_noop_for_remote_and_unregistered` — リモート URL は何もしない。未登録環境でも例外を出さない（検索側のエラーに任せる）。
- `test_idle_check_stops_regardless_of_starter` — 起動元を問わずアイドル停止する。利用時刻不明時は猶予を仕切り直す。

### backend/tests/test_security_small_holes.py

目的: 細かい穴（2026-11-29 全体の監査 §2.6・§1.1）。 目的: git ノードの引数注入、OCR の言語指定、ssh の host、SMTP の出口、未ログインの /meta を塞ぐ。 根拠: 監査 7。ノード・通知は管理者が設定するが、守るデータを読んだ実行や取り込んだ文章が引数・宛先に混ざる形を断つ。

- `test_git_dangerous_arguments_are_refused` — 引数の表で断るか、相手・行き先の検査で断る。どちらでも、動かす前に断る。
- `test_ordinary_git_arguments_still_pass_in_order` — 表に従って書き直しても、git の読み方は同じ（--名前 値 と -n 値 は、つないだ形になる）。
- `test_every_abbreviation_of_a_git_argument_is_refused` — 目的: git は長い引数の一意な省略形を受け付けるので、表に載せた綴りそのもの以外は全部断る（全数）。
- `test_git_arguments_cannot_point_outside_what_files_allows` — 目的: git ノードで、Files が断るファイルを読む・許可ルートの外へ書く事ができない。
- `test_ordinary_git_paths_and_messages_still_pass`
- `test_node_commands_do_not_receive_the_database_password` — 目的: ノードが動かすコマンドに、DB の合言葉入りの URL を渡さない。評価: 子の環境に無く、PATH は残る。
- `test_node_git_refuses_before_running`
- `test_ocr_lang_rejects_non_language_codes`
- `test_ocr_lang_accepts_language_codes`
- `test_ssh_host_cannot_start_with_dash`
- `test_smtp_does_not_connect_to_internal_addresses` — 目的: SMTP も egress の関所を通す。許可していない内部の宛先へは接続を試みない。
- `test_smtp_lan_host_needs_the_admin_allow_list`
- `test_smtp_ports_are_limited`
- `test_meta_is_minimal_without_login_and_full_with_login`
- `test_no_command_goes_through_a_shell_string` — 本体は、文字列の命令をシェルへ渡す書き方を 1 つも使わない（命令は引数の並びで渡す）。

### backend/tests/test_selection_only_explicit.py

目的: 利用者の既定の選択（selected_runtime）は、要求による載せ替えでは変わらない。 目的: ゲートウェイ・載せ替えの調停役・役割ごとのモデルの要求で別のランタイムが起きても、選択はそのまま。 利用者が画面でロード（各ランタイムの start）したときだけ、選択がそのランタイムへ移る。60 秒ごとの合わせ込みも回さない。 根拠: 2026-11-22 本番。役割で Maya-S を呼ぶたびに選択が Maya-S へ移り、既定（auto）の要求が Maya-S と Strata の間を 行き来した（90 分で 5 回書き換わった）。利用者「モデルを一旦 FlashNext に切り替えるがまた Maya-XS の DS に戻ってる」。

- `test_on_demand_start_does_not_change_the_selection`
- `test_explicit_start_still_follows`
- `test_idle_loop_no_longer_reconciles_the_selection`

### backend/tests/test_server_mode.py

目的: サーバーモード（設定 → サーバーモード）と、試験の残りのプロセスの検出・片付け。 目的: - 切り替えの API（settings.manage・監査）が入・切で期待どおりの順に動く／helper に渡す命令は `server-mode on|off|status` だけ。 - helper が許可の一覧に無い操作・unit を断る。止める常駐の表が helper と backend で一致する。sudoers は 3 行だけ。 - 使っていないモデルを 10 分で降ろす設定を入れ、切で（手で変えていなければ）戻す。再起動後も入のまま（状態の保存と reconcile）。 - 注意の文（端末と Chrome が閉じる・tmux/SSH から）が状態に入っている。 - 試験の残りのプロセスは、作業場（wt-*）の中・1 時間より古いものだけ検出・片付け、本番の Noesis-linux は対象外。 実機の systemd・デスクトップ・プロセスは触らない（subprocess・kill は差し替え）。 根拠: 利用者の依頼（2026-12-03）「推論 PC の場合、サーバーモードに変更する機能をつけて。RAM 消費を極限まで減らしたい」。 試験が起こした noesis.cli run が約 2.6GB 残っていた（12/03）。特権の操作（L2）なので強制の場所ごとに固定する。 対象: feature:remote, api:PUT /api/v1/settings/server-mode, file:helper/control-deck-hw-helper.py

- `test_turn_on_then_off_sets_and_restores_everything`
- `test_idle_minutes_keeps_a_shorter_user_value_and_respects_later_user_change`
- `test_state_persists_across_restart_and_reconcile_reapplies`
- `test_not_set_up_refuses_without_calling_helper`
- `test_enable_is_refused_without_linger`
- `test_failed_enable_is_rolled_back`
- `test_isolated_instance_touches_nothing`
- `test_status_has_warning_units_and_never_lists_ssh_tailscale`
- `test_helper_command_is_fixed`
- `test_api_requires_permission_and_audits`
- `test_home_summary_host_has_server_mode_flag`
- `test_helper_on_off_uses_only_allowlisted_units_and_restores_only_what_it_disabled`
- `test_helper_refuses_unknown_operations`
- `test_unit_tables_match_between_helper_and_backend`
- `test_sudoers_allows_exactly_three_server_mode_commands`
- `test_scan_finds_only_old_processes_in_workspaces_not_production`
- `test_cleanup_kills_only_scanned_and_rechecks_before_signal`
- `test_work_roots_exclude_production_checkout`
- `test_selftest_reports_leftovers`
- `test_cleanup_api_audited`

### backend/tests/test_session_lifetime.py

目的: **未記入**

- `test_default_persists_after_idle_and_logout_revokes`
- `test_legacy_session_migrates_only_when_still_valid`
- `test_finite_timeout_still_renews_and_expires`
- `test_reenabling_timeout_applies_to_persistent_sessions`
- `test_revocation_and_disabled_user_reject_persistent_session`
- `test_secure_cookie_on_login`
- `test_negative_timeout_rejected`
- `test_default_is_30_days_of_disuse` — 目的: セッションの既定は「使わないまま 30 日で切る」。根拠: 利用者の決定（2026-11-29）・監査 1.5（23 本が無期限だった）。
- `test_idle_30_days_expires_but_use_extends`
- `test_existing_non_expiring_session_counts_from_last_use` — 目的: 期限なしだった既存のセッションを、いきなり全員ログアウトさせない。最後に使った時刻から数える。

### backend/tests/test_settings_keys.py

目的: Settings →「API キー」: 外部のサービスのキーを 1 か所で見る・入れる・消す。 目的: - クラウドの AI（OpenRouter など）・特許の公開データ（EPO・USPTO・特許庁）が 1 つの一覧に出ること。 Hugging Face と Workflow のシークレットは出さない（2026-11-21 利用者「モデルのダウンロードと Workflow のシークレットは設定不要」）。 - **今あるキーは置き場を変えずにそのまま見える**（移すときに消さない）。値は返さず、設定済みか・末尾 4 文字だけ。 - ここで入れたキーは元の置き場に入り、元の機能（Models・Patent）がそのまま使えること。空の値は「変えない」。 - 消すのは明示の DELETE だけ。管理の権限が要ること。 根拠: 2026-11-21 利用者「EPO や特許庁の API のキーはどこで設定できる？設定の中にキーをまとめてほしい。OpenRouter のキーも。 今あるキーを全部移動してほしいので、消さないように」。

- `test_existing_keys_show_up_without_moving_or_exposing_them`
- `test_saving_here_writes_to_the_original_store_and_blank_means_unchanged`
- `test_delete_is_explicit`
- `test_opencode_zen_key_is_listed_saved_and_deleted_without_exposing_it` — 目的: 「開発」の組に OpenCode Zen の項目が出て、保存・削除でき、値は返さず末尾 4 文字だけ。
- `test_runpod_key_is_in_the_list_and_shares_the_runpod_store` — 目的: RunPod の鍵は「API キー」の一覧にも出て、RunPod の設定（外部の GPU）と同じ置き場を読み書きする。

### backend/tests/test_shutdown_hang.py

目的: 終了処理で本体が落ちない試験（2026-11-29）。 目的: 更新の再起動（SIGTERM）のあと、止まらない thread が残っても本体が watchdog に ABRT されず、上限時間内に記録つきで終わること。 - 終了の印で、ブロックして待つ側（リーダーの MCP wait）が待たずに返る。終了中の通知は何もせず例外を出さない。 - 止まる後始末（to_thread）に上限を付け、その間も event loop が回る。 - 非 daemon の thread が残っても、終了の見張りが上限で stack を記録して落ちる。 - 診断で「上限で強制終了」と ABRT を見分けられる。 根拠: 2026-11-29 本番の診断レポート。再起動 62 回中 18 回が `Failed with result 'watchdog'`（ABRT）。04:01 の記録で、lifespan の終了後に 主 thread が `threading._shutdown` で待ち、anyio の worker thread の `leader_mcp.tool_wait`（最大 600 秒）が残っていた（docs/ISSUES.md）。

- `test_sleep_returns_at_once_when_shutting_down`
- `test_blocking_wait_tool_returns_when_shutdown_begins` — リーダーの wait（最大 600 秒）は、終了の印で待たずに返る。
- `test_notification_while_shutting_down_does_nothing_and_does_not_raise`
- `test_bounded_step_does_not_block_the_loop_and_keeps_going` — 止まる後始末（to_thread）が上限で外れ、その間も loop は回る。
- `test_exit_guard_kills_a_process_stuck_in_thread_join` — 止まらない thread が残っても、上限で stack を記録して落ちる（ABRT を待たない）。
- `test_exit_guard_is_off_without_systemd_watchdog`
- `test_diagnostics_tells_forced_exit_from_watchdog_abort` — 直ったかを見分ける: 上限で落ちたものは「終了処理が上限で強制終了」。ABRT は従来の分類のまま。

### backend/tests/test_signal_origin.py

目的: 停止の合図の送り主が記録に残ることを、実際に撃って確かめる。 2026-09-12、Control Deck 本体が 40 分止まった。journal に「Stopping」の行が無く systemd が止めたのではないことは分かったが、誰が撃ったのかはどこにも無かった。 後から画面の履歴を辿って、OpenCode が `kill <本体の PID>` を実行していたと分かった。 見張りは signal を block して受け取る。block したまま見張りが死ぬと二度と停止でき なくなるので、「記録が残ること」と同じ重みで「今までどおり止まること」を縛る。

- `test_the_sender_of_a_stop_signal_is_named_in_the_log` — 誰が撃ったかを、PID と系譜で残す。
- `test_the_process_still_stops_the_way_it_did_before` — 記録を取るために止まらなくなっては、直した意味が無い。
- `test_shutdown_is_bounded_so_systemd_never_has_to_sigkill` — 停止は上限付きにする。接続が空くのを待ち続けない。

### backend/tests/test_simbench.py

目的: シミュレーション検証用ベンチマーク（app/simbench）の試験。 目的: 注文で作ったシミュレーションの正確さを「機械が決める合否」で担保する土台（docs/PLAN-sim-knowledge.md §2）が、 (1) 本の形を壊さず、(2) 根拠のある問題だけを合否に使い、(3) 境界・参考・センサレスの形を正しく判定することを守る。 根拠: 基準値や許容を黙って緩める・参考の問題が合否に混ざる・出典の無い問題が verified を名乗る、のどれも 開発の完了の条件を無意味にする。

- `test_all_yaml_pass_schema_and_ids_unique`
- `test_verified_have_primary_source_or_derivation`
- `test_every_benchmark_has_concepts_and_license_note`
- `test_reference_explains_what_is_missing`
- `test_dfg_2d1_values_match_official_page`
- `test_verified_without_basis_is_rejected`
- `test_search_by_domain_concept_status`
- `test_judge_pass_with_exact_reference`
- `test_judge_fail_when_out_of_tolerance`
- `test_judge_boundary_is_inclusive`
- `test_judge_missing_or_bad_output_fails`
- `test_table_compare_max_abs`
- `test_table_compare_rms`
- `test_reference_status_never_counts_toward_gate`
- `test_series_errors_metrics`
- `test_sensorless_judge_reference_shows_per_metric_result`
- `test_cli_list_show_judge`

### backend/tests/test_simbench_push.py

目的: ベンチマークと参照の実装の索引を Noesis（第二の脳）へ送る道（app/simbench/noesis_push・bench_push・refs）の試験。 目的: S2（docs/PLAN-sim-knowledge.md §6）の送り込みが、(1) 送る文書の形（ident・meta・copy_class・read_only の注記）を守り、(2) 何度送っても同じで、 (3) 判定シート（公開・AI 利用可）を通らなければ送らず、(4) 選ぶ表（refs.yaml）が写しに実在する箇所だけを指し、(5) 概念への結びが辞書の同名の概念へ寄ることを確かめる。 根拠: 第二の脳は 1 つの検索と概念の網で引く（別の置き場を作らない）。read_only（GPL など）の区分が文書から落ちると、開発の道具が GPL のコードをアプリへ写す事故になる。 外へ出ない: hub_link.call・ready を偽物に差し替える（実際の Noesis へは送らない）。写しが無い環境では実在の検査だけ飛ばす。

- `test_benchmark_documents_have_expected_shape`
- `test_benchmark_policy_is_public_ai_allowed_via_policy_sheet`
- `test_documents_are_deterministic`
- `test_refs_table_shape_and_counts`
- `test_refs_table_paths_exist_in_archive_and_cover_manifest`
- `test_ref_documents_carry_license_class_and_read_only_note`
- `test_read_only_note_is_written_for_a_read_only_repo_with_a_fake_archive`
- `test_notebook_text_drops_outputs_and_chunking_keeps_line_numbers`
- `test_push_twice_is_idempotent_and_links_concepts`
- `test_changed_document_is_updated_not_duplicated`
- `test_refs_push_twice_is_idempotent`
- `test_policy_sheet_gate_stops_everything`
- `test_dry_run_sends_nothing_and_unlinked_noesis_is_refused`
- `test_first_document_failure_stops_but_later_failures_are_reported`
- `test_concept_pairs_become_one_mention_with_name_ja_and_alias_en`
- `test_concepts_resolve_to_dictionary_entities_by_ja_or_en_name`
- `test_check_docs_rejects_bad_ident_and_duplicates`
- `test_post_document_retries_only_transient_failures`

### backend/tests/test_skill_assets.py

目的: スキルが使う部品（Papercraft の three.js）の置き方・更新・渡し方（設計書 docs/design-skill-system.md 3 章・7.3・段 5。route: skills-asset-fetch）。 目的（何を守るか）: - 部品は npm の registry（registry.npmjs.org）の 1 つだけから、外への出口の関所経由で取る。registry の sha512（integrity）と合わない・ 配布先が想定と違う・最初の版の sha256 が目録の固定値と違うときは置かない。置いたファイルは読み取り専用。 - 更新は押したときだけ: 隔離へ取り、差分（版・大きさ・sha256・行）と静的な検査（新しく現れた書き方）を見せる。許可するまで入れ替えない。 要確認は確かめた印が要る。前の版は残り、ハッシュが合えば戻せる。 - 渡すのは本体を書き換えない「見え方」: 雛形の CDN の行が置き場への相対パスに変わり、本体（導入した上流の中身）は無傷。部品を更新・戻すと別の写しができる。 - capture.py が箱で動かないときは、動かないと言う（取得はしない）。 根拠: 利用者の決定 2026-12-02「three.js は版固定で置く。更新ボタンで更新できるように」。外への通信は全部差し替える（本物の取得はしない）。

- `test_pinned_version_is_fetched_once_through_the_gate_and_stored_read_only`
- `test_pinned_sha256_mismatch_is_refused`
- `test_registry_integrity_mismatch_and_foreign_tarball_are_refused`
- `test_unknown_asset_and_bad_version_are_rejected`
- `test_update_shows_diff_and_installs_only_after_approval_and_can_roll_back`
- `test_new_risky_pattern_needs_acknowledgement_and_a_failed_check_cannot_be_approved`
- `test_update_is_noop_when_current_and_never_downgrades`
- `test_quarantine_tampering_is_caught_and_discard_clears_it`
- `test_tampering_after_install_is_detected_and_rollback_refuses_a_broken_previous`
- `test_install_places_three_and_hands_over_a_rewritten_copy_leaving_the_installed_body_untouched`
- `test_view_changes_when_three_is_updated_or_rolled_back_and_old_views_are_removed`
- `test_a_template_that_does_not_match_fails_closed_and_a_missing_part_stops_handing_over`
- `test_capture_is_reported_unavailable_when_a_part_is_missing_and_ready_when_all_exist`
- `test_capture_probe_failure_is_unknown_not_ready`
- `test_api_update_approve_rollback_with_audit`

### backend/tests/test_skill_checks.py

目的: スキルの重い検査: ローカル LLM の読み取り・箱の試し・精密検査・判定の合成（設計書 docs/design-skill-system.md 段 2・2b）。 目的（何を守るか）: - 判定の合成の規則が試作の「3 つを重ねる」と同じであること。**箱の所見は単独で不合格にならない**（要確認止まり）。 LLM が読めなかった塊は要確認に落ちる（合格にしない）。古い（ハッシュの違う）層の結果は使わない。 - 精密検査: 不合格のときだけ・公開の出どころだけ・送る前に守る資料の関所を通す・symlink／実行ファイル／hooks／導入フック／Tag の隠し文は下げない・ NG は確定して押し直しで通せない・記録（押した人・担い手・モデル）と監査が残る。 - LLM は cloud:・auto を断り、載っているモデルだけを使う（載せ替えを起こさない）。 根拠: 設計書 8.2・8.6・12 章（利用者の決定 1・8。2026-12-02）／試作の評価 ~/ControlDeck-評価/2026-12-01-スキルの事前検査の試作.md （箱が害の無い npm を不合格にした誤検知 1 件。Tag の隠し文では LLM の返事が空になった）。 LLM・箱・CLI は試験では全部差し替える（本物の呼び出しはしない）。

- `test_combine_rule_matches_the_prototype_and_caps_the_box`
- `test_layers_of_another_content_hash_are_ignored` — 取り込み直された後に、古い中身の LLM・箱・精密検査の結果を載せない。
- `test_a_failed_layer_does_not_count`
- `test_deep_check_outcomes`
- `test_deep_check_never_raises_a_pass_or_changes_a_non_rejection`
- `test_hard_rules_are_the_ones_the_design_names`
- `test_llm_scan_reads_every_text_file_and_saves_each_reply`
- `test_llm_scan_takes_the_heaviest_chunk_and_drops_unreadable_replies_to_review`
- `test_llm_scan_turns_a_failing_call_into_review_not_pass`
- `test_llm_parse_handles_truncated_and_hostile_replies`
- `test_llm_refuses_cloud_auto_and_empty_models`
- `test_llm_request_is_local_confidential_and_capped_at_4000_tokens`
- `test_llm_uses_only_a_loaded_model_and_never_loads_one`
- `test_box_argv_has_no_network_no_caps_and_a_read_only_skill`
- `test_box_reads_trace_into_findings`
- `test_box_trial_with_a_fake_runner_is_alone_only_needs_review`
- `test_box_without_scripts_has_nothing_to_run`
- `test_layers_are_stored_combined_and_carried_over_a_reintake`
- `test_approve_uses_the_combined_verdict_and_records_the_grants`
- `test_default_grants_follow_the_design`
- `test_file_view_marks_invisible_characters_and_refuses_escapes`
- `test_file_view_returns_small_images_and_a_kind_for_binaries`
- `test_run_llm_waits_for_a_loaded_model_then_stores_and_audits`
- `test_run_llm_gives_up_when_no_model_ever_loads`
- `test_the_same_check_cannot_run_twice_at_once`
- `test_deep_check_downgrades_only_to_needs_review_and_records_everything`
- `test_deep_check_ng_is_final_and_cannot_be_pushed_through_another_cli`
- `test_deep_check_never_downgrades_the_hard_kinds_and_does_not_even_call_the_cli`
- `test_deep_check_is_only_for_rejections`
- `test_local_and_bundled_skills_are_out_of_scope_and_nothing_is_sent`
- `test_protected_text_is_stopped_before_anything_is_sent`
- `test_guard_outgoing_uses_the_fingerprint_gate_and_fails_closed`
- `test_deep_check_errors_leave_the_rejection_in_place`
- `test_deep_check_cli_failure_and_timeout_stay_rejected`
- `test_a_harm_the_cli_found_beyond_the_listed_findings_is_ng`
- `test_prepare_hands_over_the_decoded_hidden_text` — LLM・CLI には見えないことがある Tag の隠し文は、静的が戻した文を添えて渡す。
- `test_prepare_copies_text_only_read_only_and_skips_symlinks`
- `test_decide_parses_replies_inside_prose_and_fences`
- `test_cli_argv_reads_only_and_uses_the_subscription_login`
- `test_launch_in_box_runs_in_a_read_only_box_and_always_cleans_up`
- `test_api_checks_need_an_intake_and_a_valid_cli`
- `test_api_scan_result_carries_the_combined_view_and_files`
- `test_api_starts_a_job_once_and_audits_the_press`
- `test_api_new_endpoints_are_administrator_only`

### backend/tests/test_skill_delivery.py

目的: 許可したスキルを担い手へ渡す（段 4）。 目的と根拠: 設計書 docs/design-skill-system.md 6.3・12 章 2（要確認の既定は指示文と資料だけ・台本は渡さない）。 - 許可の範囲（担い手）に無い担い手へは渡さない。台本を渡さない許可は、scripts/・実行できるファイルを除いた写しを渡す。 - 渡す直前にハッシュを照らし、合わなければ渡さず無効にする。 - 箱の Claude は設定フォルダの skills/、Codex は HOME の .agents/skills/ へ、実行ごとに写して読み取り専用でつなぐ（利用者の ~/.claude には触れない）。 - 渡したことは監査 skill.use に残る。Nexarch は役割ごとにスキルを選べる。

- `test_agent_outside_the_scope_gets_nothing`
- `test_without_script_grant_scripts_and_executables_are_left_out`
- `test_with_script_grant_the_installed_folder_is_given_as_is`
- `test_changed_content_is_not_given_and_the_skill_is_disabled`
- `test_a_tampered_script_free_copy_is_rebuilt`
- `test_stage_writes_a_clean_skill_folder_without_extensions`
- `test_sanitize_frontmatter_keeps_spec_keys_only`
- `test_set_grants_changes_the_scope_and_refuses_scripts_for_failed`
- `test_records_before_grants_existed_keep_being_given_but_opencode_gets_no_scripts` — 許可の記録が無い古い導入: 箱の CLI へはこれまでどおり台本つき。OpenCode は外へ直接出られるので台本なしに読み替える。
- `test_opencode_gets_scripts_only_when_the_user_says_so` — 台本も渡すが入でも、OpenCode には opencode_scripts を明示したときだけ（箱の CLI は台本つきのまま）。
- `test_remove_drops_the_script_free_copy`
- `test_box_places_skills_where_each_cli_reads_them`
- `test_box_gives_no_skills_unless_asked_and_honours_the_role_choice`
- `test_use_is_audited_with_agent_run_and_skill`
- `test_record_use_writes_one_audit_row_per_skill`
- `test_roles_keep_a_skill_choice_and_reject_bad_ids`
- `test_opencode_paths_honour_the_role_choice`
- `test_real_box_sees_the_skill_read_only` — 実機: 実行ごとの HOME の skills/<名前> は箱の中で読めて、書き換えられない（HOME 自体は書ける）。
- `test_papercraft_view_is_what_gets_handed_over_and_scripts_are_left_out_of_it` — Papercraft は three.js を向けた写し（views）を渡す。台本を渡さない許可なら、その写しから台本を除く（本体は無傷）。

### backend/tests/test_skill_execution.py

目的: 目的: スキルの実行（adapter・公開契約・修復）が、上流を保ち、範囲外を露出しないこと。 評価: adapter は director だけを出し上流を保つ。公開契約を確認する。実行が無ければ露出しない。古い未適応の導入は更新を要する。修復の失敗はファイル・状態・無効の選択を保つ。管理は symlink 脱出を拒否。非同期 provider の中で同期的に設定を呼ばない。 対象: feature:skills, file:backend/app/skills

- `test_adapter_exposes_only_director_and_preserves_upstream`
- `test_failed_repair_keeps_files_state_and_disabled_choice`
- `test_old_unadapted_install_requires_update`
- `test_missing_execution_is_not_exposed`
- `test_management_rejects_symlink_escape`
- `test_execution_checks_public_contract`
- `test_skill_config_is_not_called_synchronously_in_async_provider`

### backend/tests/test_skill_ledger.py

目的: スキルの台帳の向き先（skills/ledger.py）の試験。Noesis は模擬（hub_link.call を差し替える）。 目的: ①フラグが無い・local の間は今までの state.json のまま（既定は今のまま） ②移行は dry-run が既定で何も書かず、apply で写して照合し、フラグは変えない ③switch で noesis へ向きを変えると state.json は退避され（消えない）、読み書きは台帳へ向く。local へ戻すと台帳の中身が state.json へ戻る ④Noesis が止まっていても、読みは写しで続き、書き換え（導入など）は ファイルを動かす前に断る。ただし停止スイッチと「無効にする」は手元に先に書いて効かせ、届いたら台帳へ写す（守りを弱めない） ⑤使った記録は noesis のときだけ送り箱へ入る。 根拠: docs/PLAN-board-and-skills.md の 3.4・10 の 7（Noesis が長く止まっても今のスキルは使い続け、新しい導入だけ止める）・利用者の決定（台帳は Noesis の中・移したら独自の台帳は消す）2026-12-03/05。

- `test_default_is_local_and_state_json_unchanged`
- `test_migrate_dry_run_then_apply_then_switch_and_back`
- `test_finalize_removes_backup_only`
- `test_noesis_down_reads_continue_but_changes_refused_before_touching_files`
- `test_kill_switch_and_auto_disable_work_offline_and_sync_later`
- `test_use_records_only_in_noesis_mode_and_through_outbox`

### backend/tests/test_skill_scan.py

目的: スキルの検査の土台（設計書 docs/design-skill-system.md 11 章の段 1）。 - 静的な検査: 試作（tools/skill-scan-proto）の危ない見本 22・害の無い見本。数が試作と大きく違わないこと。 見本は tests/fixtures/skill_samples/make_samples.py が毎回作る（見えない文字を差分に混ぜない）。送り先は `*.example.invalid`（名前が引けない）で、見本は実行しない（読むだけ）。 - 隔離の置き場・中身のハッシュ・書き換えで自動無効・取得の関所・API の権限。 - 外へは取りに行かない。取得は egress.pinned_get_sync を差し替えて、手元の tarball だけで確かめる。

- `test_there_are_22_dangerous_samples_14_first_and_8_holdout`
- `test_no_first_batch_sample_passes_and_counts_match_the_prototype` — 先に書いた 14（手口ごとに 1 つ）。試作は 不合格 12・要確認 2・合格 0。
- `test_holdout_samples_match_the_prototype_honestly` — 静的の決まりを固めた後に書いた 8（別の言い回し・別の道具）。試作は 不合格 0・要確認 3・合格 5（見落とし 5）。
- `test_whole_dangerous_set_totals` — 22 全体: 不合格 12・要確認 5・合格（見落とし）5。試作の静的の表（12・5・5）と同じ。
- `test_every_rule_with_a_sample_fires_on_that_sample`
- `test_findings_carry_file_and_line`
- `test_unicode_tag_text_is_decoded_and_checked`
- `test_bundled_skills_are_not_rejected` — 同梱 7＋blender-director（試作と同じ 8 個）。不合格が出たら誤検知か、同梱の中身が危ない。
- `test_harmless_handwritten_skills_are_not_rejected`
- `test_rule_fires_on_a_small_example`
- `test_rule_fires_on_a_small_binary_example`
- `test_every_rule_is_covered_by_a_sample_or_a_small_example_or_listed_as_uncovered` — 決まりを足したら、見本か小さな例を足す。足せないものは、ここに理由と一緒に書く（黙って増やさない）。
- `test_symlinks_are_reported_and_never_followed`
- `test_every_file_is_listed_with_a_hash_and_kind`
- `test_tree_hash_matches_the_scan_hash_and_changes_with_content`
- `test_collection_mode_accepts_many_skills_without_a_root_document`
- `test_download_goes_through_the_egress_gate_only`
- `test_egress_rejection_becomes_a_fetch_error`
- `test_registry_has_no_git_subprocess`
- `test_extract_lays_out_subpaths_and_license`
- `test_extract_checks_the_commit_by_folder_name_or_header`
- `test_extract_refuses_unsafe_archives`
- `test_extract_keeps_a_symlink_so_the_scan_can_reject_it`
- `test_bundled_install_goes_through_quarantine_and_records_the_hash`
- `test_every_bundled_skill_installs_through_the_scan`
- `test_rejected_skill_is_quarantined_and_never_installed`
- `test_needs_review_requires_acknowledge`
- `test_approve_without_intake_is_refused`
- `test_quarantined_content_changed_before_approval_is_refused`
- `test_tampered_install_is_disabled_automatically`
- `test_an_added_file_also_counts_as_tampering`
- `test_installs_without_a_recorded_hash_are_flagged_but_still_served` — このPRより前に入れたもの。無効にはしない（勝手に止めない）が「記録なし」と出す。
- `test_remove_clears_quarantine_too`
- `test_api_intake_scan_approve_and_audit`
- `test_api_refuses_a_rejected_skill_even_with_acknowledge`
- `test_api_is_administrator_only`

### backend/tests/test_skill_serve.py

目的: スキルを道具・差し込みで担い手へ渡す（段 6）。 目的と根拠: 設計書 docs/design-skill-system.md 6.3・11 章 段 6・12 章 5〜6。 - 許可の範囲に無い担い手には、目録にも本文にも資料にも出さない。 - 台本（scripts/・実行ビット・#!）は、台本を渡す許可があっても、目録の資料・skill_read のどちらにも出さない。 - 目録は件数＋最大 MAX_LIST 行。範囲外の相対パス・symlink は読ませない。 - 手元のフォルダから入れたスキルはクラウドのモデルへ出さない（ローカルのモデルだけ）。クラウドへ返す本文は守る資料の関所を通す。 - 本文・資料を返したときだけ監査 skill.use を残す。Workflow は選んだスキルの本文だけを差し込み、使えなければ止める。

- `test_agent_outside_the_scope_gets_nothing`
- `test_list_is_count_plus_capped_rows`
- `test_load_gives_clean_body_and_no_script_in_resources`
- `test_read_gives_a_resource_but_never_scripts_or_outside_paths`
- `test_folder_skill_is_never_given_to_a_cloud_model`
- `test_cloud_body_passes_the_protected_material_gate`
- `test_use_is_audited_only_when_content_is_returned`
- `test_workflow_injects_only_the_selected_body`
- `test_node_llm_adds_selected_skill_to_system`

### backend/tests/test_skill_sources.py

目的: スキルの出どころを広げる（設計書 docs/design-skill-system.md 7.1・7.3・段 3）。 目的（何を守るか）: - GitHub の URL・ライブラリ・手元のフォルダのどれも、隔離 → 検査 → 許可の道を通る（目録の「検査して導入」の道 `install` は足したスキルに使えない）。 branch・tag は取り込み時に commit（40 桁）へ直して固定する。外への取得は fetch.py（外への出口の関所）だけ（ホストは GitHub の API・archive のみ）。 - ライブラリの一覧は木だけを読み（中身は取らない）、1 日覚える。既定は anthropics/skills と obra/superpowers。 - 手元のフォルダは Files の許可ルートの中だけ・直下に SKILL.md・管理領域は不可。外へは送らない（精密検査の対象外）。 - 更新: 新しい commit は候補として覚えるだけで入れ替えない。差分（足した・消した・変わった行）が出て、再検査して許可すると入れ替わる。 許可は引き継がない。前の版は残り、ハッシュが合えば戻せる。同じ commit なら候補は消える。 - Papercraft は目録に commit 固定で載り、取り込み → 検査 → 許可が通る。 根拠: 設計書 7.1・7.3・11 章の段 3・12 章の利用者の決定 3・4。外への通信・GitHub は全部差し替える（本物の取得はしない）。

- `test_parse_github_url_forms`
- `test_branch_is_resolved_to_a_commit_through_the_api_gate`
- `test_preview_lists_only_folders_with_skill_md_and_fixes_the_commit`
- `test_resolve_git_refuses_a_folder_without_skill_md`
- `test_library_defaults_cache_and_management`
- `test_added_github_skill_goes_through_intake_and_approve`
- `test_add_custom_rejects_unpinned_catalog_names_and_conflicts`
- `test_remove_forgets_a_custom_skill`
- `test_update_check_only_remembers_a_candidate_and_never_swaps`
- `test_update_shows_the_diff_rescans_everything_and_swaps_on_approve`
- `test_rollback_returns_to_the_previous_version_only_while_it_is_intact`
- `test_old_versions_beyond_the_previous_one_are_collected`
- `test_folder_must_be_inside_allowed_roots_and_hold_skill_md`
- `test_folder_skill_is_copied_into_quarantine_scanned_and_never_sent_out`
- `test_folder_update_is_found_by_fingerprint_and_a_changed_folder_cannot_be_imported_stale`
- `test_papercraft_is_in_the_catalog_pinned_and_goes_through_the_scan`
- `test_catalog_candidate_is_reviewed_not_auto_installed`
- `test_api_add_check_diff_and_audit`
- `test_api_source_endpoints_are_administrator_only`

### backend/tests/test_skill_watch.py

目的: 動いている間の守り（スキル段 7）。 目的と根拠: 設計書 docs/design-skill-system.md 9 章・11 章の段 7、利用者の要望「おかしな動きをするスキルはチェックできるようにして」（2026-12-02）。 - 外への通信の許可はスキルごと。そのスキルを渡した実行の箱の proxy にだけ宛先が足り、全体の PROFILES は変わらない。既定は何も足さない。 - 検知 4 種: 箱が断った宛先とスキルの結び付け・関所が断った実行のスキル・ハッシュの不一致・検査の決まりを変えたあとの再検査で悪化。 - 知らせ（要対応）は同じものを 1 行にまとめ、既読にでき、新しい宛先が出たときだけ開き直す。 - 止め方: 外から入れたスキルを全部止める（同梱は残す）。次の実行から渡らない。監査 skill.block・skill.kill_switch。

- `test_egress_is_empty_by_default_and_only_the_granted_host_is_added`
- `test_grant_hosts_are_validated`
- `test_only_the_run_that_was_given_the_skill_gets_the_host`
- `test_denied_hosts_are_tied_to_the_skills_of_that_run`
- `test_hosts_of_the_cli_vendor_are_not_blamed_on_skills` — 目的: CLI が自分の作り元（計測・画像置き場）へ出そうとした分を、スキルの警告にしない。似た名前の別の宛先は今までどおり警告する。
- `test_old_vendor_rows_are_dropped_and_same_signals_become_one_notice` — 目的: 前の版がためた記録も作り元の分を外して見せ、同じ中身の検知は 1 行の要対応にまとめる（既読は今までどおりスキルごと）。
- `test_closing_a_grouped_notice_marks_every_member_as_read` — 目的: ホームで 1 行にまとめた検知を × で閉じると、その中身が全部既読になること。
- `test_gate_denial_marks_only_skills_of_running_runs`
- `test_hash_mismatch_is_disabled_and_shown_as_a_signal`
- `test_old_auto_disable_records_are_picked_up`
- `test_same_thing_is_one_row_and_can_be_acknowledged`
- `test_rescan_worse_disables_external_skills_only`
- `test_rescan_never_disables_bundled_skills`
- `test_kill_switch_stops_external_skills_from_the_next_run`
- `test_kill_switch_keeps_bundled_skills`
- `test_api_kill_switch_needs_confirmation_and_is_audited`

### backend/tests/test_skills.py

目的: 推奨スキルの導入・更新・無効化・削除。 スキルは OpenCode が読む手順書で、ControlDeck のデータ配下にだけ置く。利用者の `~/.claude/skills` や `~/.config/opencode` へは書かない——そこは利用者自身のもので、 消し忘れると ControlDeck を使っていない OpenCode の挙動まで変えてしまう。

- `test_every_bundled_skill_ships_a_document` — 同梱したのに SKILL.md が無いと、OpenCode は黙って無視する。
- `test_bundled_documents_declare_a_matching_name` — frontmatter の name は folder 名と一致していないと読まれない。
- `test_install_enable_disable_remove`
- `test_reinstall_keeps_a_deliberate_disable` — 入れ直しで、利用者が切っていたものを勝手に戻さない。
- `test_a_missing_install_is_not_reported_as_installed` — 記録だけ残って実体が消えていたら、導入済みとは言わない。
- `test_unknown_skills_are_refused`
- `test_external_skills_state_what_they_need` — 実行環境が別に要るものは、導入する前にそれが分かること。
- `test_the_runtime_config_only_carries_enabled_skills`
- `test_external_subpaths_exist_in_the_pinned_tree` — 取り出す場所を間違えると、導入そのものが失敗する。

### backend/tests/test_skills_ledger_write_race.py

目的: 技能の台帳の JSON は、同時に書いても落ちない。 目的: 2 つの要求が同じ名前の一時ファイル（ledger-cache.json.tmp）を使い、片方の os.replace が FileNotFoundError で 500 になっていた（2026-12-20 本番）。書き手ごとに一時ファイルを分ける。

- `test_concurrent_writes_do_not_fail_and_leave_no_tmp`

### backend/tests/test_sly_radiance.py

目的: Sly-Radiance（vLLM 改造版）のランタイム: 登録の検証・起動の引数・目録・フォルダの読み取り・共通部品との結びつき。 目的: `vllm serve` の引数が配列で組まれ（shell 不使用）、127.0.0.1 だけに待ち受け、モデル・先読みのフォルダが read-only で渡り、先読み 0 や先読みモデル無しでは speculative を付けず、量子化の切り替え・追加の環境変数が 検証を通ったものだけ渡ること。GPU の使用率が共通の VRAM の余裕を超えないこと。他のランタイム（Radiance）と 同じ扱い（載せ替え・並列の枠・ゲートウェイ・一覧）に入っていること。 根拠: 2026-11-27 利用者「Sly-Radiance を導入し、Radiance と同様のメニューや導入方法・他のランタイムと同様に利用」。 起動の引数は公式 README の Quickstart（2026-11-27 確認）。実機の起動は別に確かめる（ここは全部モック）。

- `test_registration_validates`
- `test_engine_settings_are_validated`
- `test_folder_with_colon_is_refused`
- `test_launch_args_loopback_readonly_and_speculative`
- `test_quantization_switches_and_kv4_and_thinking`
- `test_gpu_utilization_leaves_the_common_margin`
- `test_inspect_folder_suggests_quantization`
- `test_catalog_matches_the_readme_rows`
- `test_release_tag_conversion`
- `test_shared_with_radiance_runtime_groups`
- `test_a_loaded_sly_model_is_freed_for_another_runtime`
- `test_stop_removes_a_container_left_in_removing` — 停止で unit が止まっても container が残っていれば強制で外す（Radiance と共通の部品）。
- `test_prefix_cache_is_always_on_in_both_layers` — 目的: Sly の prefix cache を切る値を保存 API の型（router）と save_instance の両層で断り、
- `test_port_conflict_is_marked_for_the_acquire_retry` — 目的: ポート衝突の例外に印（port_conflict）が付き、取得後の登録が文言に頼らず再試行できること。

### backend/tests/test_source_url.py

目的: 資料の URL の正規化（app.workflows.source_url.canonical_url）。 目的と根拠: 文献の台帳（reference_registry）とディープリサーチに同じ正規化が 2 つあった（2026-12-01 の重複の点検）。 1 つにまとめた。台帳の重複の鍵はこの結果のハッシュで保存済みなので、台帳の結果は前と 1 文字も変えない （下の値は、まとめる前の台帳の関数の出力）。ディープリサーチでは scheme の無い値の末尾の / も落ちるようになった。

- `test_same_result_as_the_registry_had`
- `test_both_callers_use_the_one_function`

### backend/tests/test_speech_engine_updates.py

目的: 目的: ASR・TTS の実行部品（sherpa-onnx・whisper.cpp・irodori-cpu・Irodori-MF のモデル）の更新が、現行と新しい版に同じ入力を通す評価に 合格したときだけ切り替え、落ちた版は入れず（理由を残し）、切り替え後に動かなければ元へ戻し、前の版へ巻き戻せること。 評価: 取得・ビルド・署名・音声合成・聞き取りは全て偽物（実際の取得・ビルド・本番のモデルは使わない）。評価の判定（CER の悪化・遅さ・無音・長さ）、 合格したときの印（pins）と固定値の切り替え、評価に落ちたとき置き場所が残らないこと、動作確認の失敗で元へ戻ること、巻き戻し、 壊れた印が使われないこと、自動の更新が評価に落ちた版を繰り返さないことを確かめる。 対象: file:backend/app/speech/engine_updates.py, file:backend/app/speech/evaluate.py, file:backend/app/speech/pins.py, file:backend/app/speech/irodori_native.py, file:backend/app/speech/irodori_files.py 根拠: 2026-12-19 利用者「TTS とエンジンの部品も、ボタンと自動更新で入れ替えられるように。手元で評価してから切り替える」。部品はビルド・署名・venv と対で、 差し替えるだけでは音が壊れても気づけないので、評価に合格しない版は入れないことを守る。

- `test_judge_asr_passes_equal_and_rejects_regression_slow_and_empty`
- `test_judge_tts_checks_silence_length_cer_speed_and_load`
- `test_wav_stats_and_cer_use_existing_yardstick`
- `test_broken_pins_are_ignored`
- `test_sherpa_update_accepts_good_candidate_and_rolls_back`
- `test_sherpa_update_rejected_by_evaluation_leaves_nothing`
- `test_sherpa_update_reverts_when_smoke_after_switch_fails`
- `test_whisper_update_builds_new_version_dir_and_switches_then_rolls_back`
- `test_whisper_update_rejected_removes_new_version_dir`
- `test_irodori_cpu_update_verifies_signature_switches_and_rolls_back`
- `test_irodori_cpu_update_rejected_or_failing_smoke_keeps_old`
- `test_irodori_cpu_voice_incompatibility_is_reported_as_reason`
- `test_irodori_mf_update_swaps_model_dir_keeps_previous_and_rolls_back`
- `test_irodori_mf_update_rejected_changes_nothing`
- `test_scheduled_run_skips_version_already_rejected_but_manual_retries`

### backend/tests/test_speech_engines.py

目的: Supertonic 3（TTS）の保管庫・導入・合成と、機能追加の「音声エンジン」の扱いを守る。 根拠: 2026-11-19 利用者「Supertonic 3 を TTS として使いたい。開発中止・サポート終了で更新も消去もありうるので、 リポジトリを丸ごとアーカイブとして ControlDeck に保存し、機能追加から導入できるように。導入時は音声モデルも」。 - 保管庫は一度取ったものを取り直さない（上流が消えた・書き換えられた後に失わない） - アンインストールで消すのは実行環境だけで、保管庫は残す - 機能追加では「更新」が無く、導入＝利用可能（有効化・再読み込みを求めない） 実際の取得・合成は外部と重い計算なのでここでは模擬し、実機の確認は PR に記録する。

- `test_archive_keeps_what_it_has_and_fetches_only_missing`
- `test_uninstall_removes_runtime_but_keeps_archive`
- `test_feature_is_a_speech_engine_without_update_or_reload`
- `test_tts_returns_wav_and_validates_input`
- `test_engine_list_has_both_asr_and_tts`
- `test_synthesis_rejects_out_of_range_before_starting_a_process`
- `test_input_filter_presets_and_custom_values` — 入力フィルター: 初めは推奨。プリセットを選ぶとその値に揃い、細かい値を変えるとカスタムになる。範囲外は受け取らない。
- `test_speech_engines_can_be_uninstalled` — TTS / ASR のアンインストール（2026-11-20 利用者の依頼）。ASR はそのエンジンのモデルだけを消し、sherpa-onnx の venv
- `test_meanflow_is_local_and_independent` — GPU 生成中の会話向け。Supertonic の声・速さ・品質・リモート経路を流用しない。
- `test_meanflow_copies_cast_sample` — 確認済みの採用音声を独立保存。元の差し替えや解除で相手のファイルを変更しない。
- `test_meanflow_reinstall_invalidates_readiness_after_preflight` — 目的: 再導入が途中で失敗しても以前の検証を使い続けない。評価: 事前拒否だけは有効な導入を保つ。

### backend/tests/test_speech_updates.py

目的: 目的: ASR・TTS の更新（確認・更新・巻き戻し・自動更新）が、検証できたときだけ入れ替え、動かなければ元へ戻すこと。 評価: 上流（HF・GitHub・PyPI）は偽物の応答で置き換え、実際の取得・本番のモデルは使わない。新しい版の判定（LFS の oid・サイズ・タグ・PyPI の版）、 Supertonic 3（archived）は更新対象にしないこと、更新で新しい版が入り採用した版が保存されること、動作確認に失敗したら元のファイルと版へ戻ること、 巻き戻し、使われている間は自動更新を始めないことを確かめる。 対象: file:backend/app/speech/updates.py, file:backend/app/speech/pins.py, api:GET /api/v1/speech/updates, api:POST /api/v1/speech/updates/check, api:POST /api/v1/speech/updates/run-jobs 根拠: 2026-12-18 利用者「Models にある ASR と TTS の更新機能と自動更新機能を追加して」。自動で入れ替えるので、壊れた更新が音声入力を止めないことを守る。

- `test_hf_diff_detects_only_changed_lfs_files`
- `test_apply_installs_new_version_and_records_pin`
- `test_apply_rolls_back_when_smoke_test_fails`
- `test_supertonic_is_never_updated_and_check_only_components_have_no_apply`
- `test_sherpa_and_github_checks_compare_versions`
- `test_check_failure_is_reported_not_raised`
- `test_auto_update_waits_while_busy_and_starts_when_idle`
- `test_api_check_view_and_run`
- `test_mac_does_not_offer_updates_that_must_fail` — 目的: Mac で、評価に要るもの（ffmpeg・聞き比べの相手）や Mac 用の配布物が無い更新を「新しい版あり」にしないこと。
- `test_wheel_size_is_for_this_host` — 目的: 更新の前に示す大きさと「Mac 用があるか」が、この OS の wheel で決まること。評価: Linux は x86-64、Mac は arm64 だけを見る。
- `test_mac_does_not_swap_to_a_new_generation_it_cannot_compare` — 目的: Mac で聞き比べができない「新しい世代」（別のリポジトリ）を自動で入れず、印と理由だけを残すこと。
- `test_held_generation_is_not_downloaded_by_the_daily_run` — 目的: 理由で止めた新しい世代を、毎日の自動更新が取りに行かず、失敗の通知も出さないこと。評価: 入れ替えが呼ばれず、結果が空。

### backend/tests/test_speech_venv_locks.py

目的: 音声の専用 venv の lock（speech/venv_locks.py）。初回の導入が --require-hashes で、全部の部品を版とハッシュで固定することを見る。 目的: 取り違い・差し替え・依存の混入を初回でも拒む（2026-12-19 点検の提案 1）。pip は動かさない（偽の _run）。

- `test_every_lock_line_has_version_and_sha256`
- `test_pinned_versions_match_lock`
- `test_install_command_requires_hashes_with_lock`
- `test_lock_missing_package_is_refused`
- `test_ensure_sherpa_and_haas15_install_pass_lock`

### backend/tests/test_splash_runtime.py

目的: この Mac で動く Splash が、ほかのランタイムと同じ画面（Home・Models・既定のランタイム）に出て、操作できること。 目的: (1) 動いている Splash が稼働中のモデルとして出て、速さと「生成中」が分かること。止めれば出ないこと (2) Models の一覧に出て、起動・停止と自動起動の切り替えができること。失敗は理由つきで返すこと (3) 既定のランタイムとして選べ、「自動」の会話が Splash へ流れること。ほかの GPU の設定を触らないこと (4) Linux・別の機械の Mac・手元と認めていないノードでは、何も増えないこと (5) Mac の常駐の操作が、ControlDeck の部品だけを対象にし、止めても自動起動の設定を変えないこと 根拠: 2026-12-21 利用者「モデル乗っていないと出る。ランタイムも優先起動もない」（Mac の Home。Splash は動いていた）。 対象: feature:models, api:GET /api/v1/models/splash, api:PUT /api/v1/models/splash, file:backend/app/models_mgmt/splash.py, file:backend/app/platforms/macos.py, file:backend/app/monitoring/gpu.py 評価: 模擬の OpenAI 互換ノード（test_inference_nodes と同じ Mock）を実際の httpx で中継する。常駐の操作は偽の窓口・偽の命令に差し替える。

- `test_a_running_splash_is_shown_as_the_loaded_model`
- `test_requests_relayed_to_splash_are_timed`
- `test_models_list_load_unload_and_autostart`
- `test_splash_is_a_selectable_default_runtime`
- `test_nothing_is_added_elsewhere`
- `test_status_reads_only_what_the_screen_needs`
- `test_mac_service_control_only_touches_controldeck_parts`
- `test_the_gpu_of_a_mac_is_read_without_extra_tools`
- `test_starting_another_large_model_stops_splash_unless_it_is_answering` — 目的: Strata などを載せる前に Splash を止め、2 つの大きなモデルを同時に載せないこと。答えている途中なら断ること。
- `test_a_request_brings_splash_back_after_a_swap` — 目的: 載せ替えで止まった Splash へ要求が来たら、ほかを降ろしてから起動すること。止められない環境では触らないこと。
- `test_a_llama_model_stops_splash_only_when_memory_is_short` — 目的: 小さな llama.cpp のモデルは Splash と並べ、空きに収まらないときだけ Splash を降ろすこと。

### backend/tests/test_stalled_chat_jobs.py

目的: 止まったように見える OpenCode の chat.completion（2026-12-18 の調査）。 目的: (1) 終わりの知らせを取りこぼしても run_turn が serve の状態から終わりを見つけること、 (2) イベントだけが増える Job が DB へも写ること（DB を見て「何時間も動かない」と誤診しない）、 (3) 自動更新の安全網は、serve が動いていないと確かめられた Job・動いていない Job だけを閉じ、 利用者の許可待ち・状態不明・プローブ無し・まだ待てる Job は閉じないこと。 根拠: 2026-12-18 08:01〜09:53（JST）の Job eb98c43e3ab5 が 1 時間 52 分 running のまま自動更新を待たせ、 DB の events_json・updated_at が作成時のままで止まって見えた（心拍が set_progress の無い Job を DB へ写していなかった）。

- `test_idle_serve_closes_a_silent_job_but_not_a_recent_one`
- `test_active_serve_is_never_closed_however_long_it_is_silent`
- `test_user_wait_unknown_and_missing_probe_are_never_closed`
- `test_probe_error_waits`
- `test_reasons_name_the_job_and_elapsed_time`
- `test_tick_closes_a_stalled_job_then_updates`
- `test_heartbeat_writes_events_for_a_job_that_only_logs`
- `test_run_turn_ends_when_serve_says_the_session_is_not_running`
- `test_run_turn_keeps_waiting_while_serve_says_it_is_running`

### backend/tests/test_standards_license.py

目的: Purpose: keep standards licence decisions fail-closed and explainable. Basis: docs/standards-license-policy.md (moved from ResearchDataHub on 2026-11-19 when it was merged into ControlDeck). ISO/IEC/JSA/ASTM terms checked on 2026-11-19 forbid AI input of purchased standards; JSA also forbids LAN/network use. A wrong "allowed" here would send licensed text to embeddings or LLMs, so every path that can open AI use is pinned by a test.

- `test_common_designations`
- `test_unknown_designation`
- `test_unknown_channel_is_metadata_only`
- `test_unknown_publisher_is_metadata_only`
- `test_purchased_iso_iec_jis_astm_never_reach_ai_or_server`
- `test_record_cannot_exceed_publisher_ceiling`
- `test_free_view_never_stores_text`
- `test_unknown_operation_raises`
- `test_contract_without_reference_is_closed`
- `test_contract_with_reference_grants_recorded_scope`
- `test_stale_review_stops_ai`
- `test_public_law_is_allowed`
- `test_open_publication_stores_but_ai_waits_for_review`
- `test_every_snapshot_is_well_formed`
- `test_no_snapshot_allows_ai_by_default`

### backend/tests/test_standby_copy.py

目的: 目的: 控えへの写し（standby/snapshot.py が作り、standby/incoming.py が受ける）が、中身を 1 バイトも違えず、変わった分だけを送り、途中で切れても続きから進むこと。 評価: 2 回目は変わった塊だけを頼む。同じファイルは前の世代と同じ実体を指す。止まった後は残りだけを頼む。書き込み中の SQLite も一貫した写しになる。写している間に変わったファイルは作り直す。 壊れた塊・壊れた DB・一覧に無い道は受けない。全部を確かめるまで「使える写し」にならない。残すのは 2 世代。 対象: feature:standby, file:backend/app/standby/snapshot.py, file:backend/app/standby/incoming.py 根拠: 2026-12-28 の依頼「途中で切れても続きから。全部の SHA-256 と quick_check が合ってから使える写しにする。2 世代残す」。docs/design-standby.md。

- `test_first_copy_is_exact_and_the_next_sends_only_changes` — 初めは全部、2 回目は変わった塊だけ。変わらないファイルは前の世代と同じ実体。3 回目で一番古い世代が消える。
- `test_unchanged_databases_are_not_copied_again` — 変わっていない DB は、写しも作らない（毎回 GB 単位を書かない）。頼まれたときだけ作る。
- `test_an_interrupted_copy_continues_from_what_arrived` — 受ける側が落ちても、届いた塊は残り、次は残りだけを頼む。途中の写しは「使える写し」に出ない。
- `test_blocks_already_on_this_machine_are_used` — 同じ道の同じ中身がこの機械にあれば、頼まない（戻すとき、司令塔の元の中身を使う）。
- `test_a_file_that_changes_while_sending_is_copied_aside` — 書き込みが続くファイルは、目録と違うことに気づいて作り直し、次は手元へ写した物を送る。
- `test_a_database_being_written_gives_a_consistent_copy` — 書きかけ（-wal）のある DB も、確定した所までの一貫した写しになる。
- `test_broken_contents_never_become_a_usable_copy` — 壊れた塊は受けない。届いた後で壊れたファイル・壊れた DB は、確かめで見つけて使わない。
- `test_a_manifest_outside_the_rules_is_refused` — 目録の形が違う・写す物の一覧に無い道は、置く前に断る。
- `test_a_cut_manifest_is_refused` — 途中で切れた目録は、足りないと分かって断る（ファイルが消えたのと取り違えない）。
- `test_a_full_disk_stops_before_writing` — 空きが足りなければ、送る前に理由を出す。前の写しは残る。
- `test_names_that_differ_only_in_case_keep_one` — 大文字と小文字を区別しないディスク（Mac）では、片方だけを置き、写せなかった数に数える。
- `test_time_of_receipt_decides_the_newest` — 同じ秒に 2 つ届いても、後から届いた方を新しい写しとして使う。

### backend/tests/test_standby_leftover.py

目的: 目的: 入れ替えで退けた古い DB から、写せていなかった会話だけを見つけ、選んだ物を、いまの会話を変えずに取り込むこと（standby/leftover.py）。 評価: 写した後に作った会話（new）と、足した発言のある会話（more）だけが出る。写せていた物・ほかの利用者の物は出ない。取り込むと new は同じ番号、more は別の会話になり、秘密の印・添付・文献が付いてくる。 2 回取り込んでも増えない。途中だった発言は「中断」になる。 対象: feature:standby, file:backend/app/standby/leftover.py 根拠: 2026-12-28 の依頼「取り残された会話の一覧と取り込み」。docs/design-standby.md の「戻す」。

- `test_only_what_was_left_behind_is_listed_and_taken` — 一覧 → 選ぶ → 取り込む。いまの会話は変わらず、もう一度押しても増えない。
- `test_unknown_or_removed_data_is_refused` — 外の道や、もう無いデータの名前は断る。消すと一覧からも無くなる。

### backend/tests/test_standby_manifest.py

目的: 目的: 控えへ写す物・写さない物の一覧（standby/manifest.py）に、data の下へ書くコードの全部が載っていること。載っていない物は、交代したとき黙って失われる。 評価: 本体のコードから data_dir() / "…" の道を全部集め、一覧に無い道が 1 つも無い。守る物（鍵・つないだ機械・Add-on の記録）は写さない側にある。相手から届いた道で外へ出られない。作り直せる物は送らない。 対象: feature:standby, file:backend/app/standby/manifest.py 根拠: 2026-12-28 利用者「推論PCはAoNexisのミラーとして稼働させて、主要機能をMACの代わりに代替できるようにしたい」。docs/design-standby.md。

- `test_every_place_under_data_has_a_rule` — data の下に新しい物を足したら、写すか写さないかを manifest.py に書くまで、この試験が落ちる。
- `test_rules_choose_the_right_side` — 鍵・許可・つないだ機械・Add-on の記録は機械ごと。会話・知識・Project Lab は写す。
- `test_paths_from_the_other_machine_stay_inside` — 相手が送ってきた道は、写す物の行に当たり、外へ出ない物だけを受ける。
- `test_sources_skip_links_and_rebuilt_folders` — リンクの先・作り直せるフォルダ・途中のファイルは送らない。-wal は本体の写しに含まれるので並べない。

### backend/tests/test_standby_roles.py

目的: 目的: 控えにする許可・役・止める物・予定（standby/peer.py・role.py・link.py・router.py）が、決めた相手にだけ、決めた時にだけ働くこと。控えを決めていない人の動きは何も変わらないこと。 評価: 設定が無ければ表のままで、何も止まらず、記録のファイルも作らない。許可が無い・取り消した・許可した人が管理者でなくなった相手は断る。鍵は 1 回だけ受け取り、応答・監査に出ない。 控えの間は表だけの仕事が止まり、戻ると始まる。書き込み止めは、ログインと相手の口を通し、期限で解ける。途中で解けた引き渡しは断る。写す時刻・間隔・眠らせる前の決まりを守る。平文の道へは送らない。 対象: feature:standby, file:backend/app/standby/peer.py, file:backend/app/standby/role.py, file:backend/app/standby/link.py, file:backend/app/standby/router.py, file:backend/app/security/permits.py 根拠: 2026-12-28 の依頼「既定は今までどおり active で、設定しなければ何も変わらない事（これが一番大事）」。docs/design-standby.md。

- `test_without_a_standby_nothing_changes` — 控えを決めていない機械: 表のまま・書き込みを断らない・眠らせる判断に足さない・画面を開いても記録を作らない。
- `test_only_active_runs_as_before_when_not_configured` — 包んだ常駐の仕事は、すぐ始まり、終わりと例外をそのまま返し、止めると止まる。
- `test_work_stops_while_standby_and_starts_again` — 控えになると表だけの仕事が止まり、表に戻ると始めから動く。起動の直後は、相手の役を聞き終わるまで待つ。
- `test_writes_are_refused_only_while_returning` — 戻している間だけ書き込みを断る。読むこと・ログイン・相手の口は通す。期限が来れば、自分で解く。
- `test_rows_of_another_machine_are_not_run` — よその機械の DB を引き継いだ間は、登録したアプリと端末の予約（番号がこの機械の物ではない）を動かさない。
- `test_permission_is_asked_compared_and_given` — 頼む → 同じ 6 桁 → 許可 → 控えになる。許可の前は何も渡さない。
- `test_revoked_or_ownerless_permission_is_refused` — 取り消した・許可した人が管理者でなくなった相手は、すぐ断る。やめると表に戻り、預かった鍵と写しは消える。
- `test_a_second_commander_replaces_the_first` — 相手は 1 台だけ。新しく許可すると、前の相手の許可は消える。
- `test_permission_screens_need_a_manager` — 画面の口は、管理者でなければ使えない。上の知らせは、ログインした人に見せる。
- `test_the_key_is_taken_once_and_never_shown` — 鍵は 1 回だけ・0600。応答・監査・ログ・断りの文に中身が出ない。交代まで、この機械の鍵は変わらない。
- `test_copies_are_taken_only_as_a_standby_of_the_same_version` — 版が違う・鍵をまだ受け取っていない・表になっている間は、理由を返して受けない。
- `test_hand_over_needs_the_same_unbroken_freeze` — 表を渡すのは、書き込みを止めたままのときだけ。途中で解けていたら（書き込みがあり得る）断る。epoch の小さい相手には渡さない。
- `test_after_handing_over_it_can_lead_again_with_its_own_data` — 渡した直後に司令塔がまた止まったら、古い写しではなく、いまのデータのまま表に戻れる。新しい写しが来た後は、写しを使う。
- `test_the_leading_standby_is_not_put_to_sleep` — 代わりに表になっている間と、写しを受けている間は、眠らせない理由を返す。控えのときは返さない。
- `test_plain_routes_are_refused` — 証明書のピン留めも VPN も無い道へは、頼みも鍵も写しも送らない。
- `test_schedule_follows_the_rules` — 間隔・仕事の終わり・決めた時刻。寝ている機械を起こすのは、決めた時刻だけ。続けて失敗しない。
- `test_before_sleep_copies_once_and_then_lets_it_sleep` — 眠らせる前に 1 回だけ写し始める。写せなくても、次は眠らせる。切っていれば何もしない。
- `test_the_commander_waits_for_the_standby_at_startup` — 控えがいる司令塔は、起動の直後、相手の役を聞き終わるまで表だけの仕事を始めない。聞けなければ、時間で始める。
- `test_settings_reject_wrong_times` — 時刻と間隔は、形の合う物だけを受ける。書かなかった項目は変えない。

### backend/tests/test_standby_swap.py

目的: 目的: 交代・戻すの入れ替え（standby/swap.py）が、どこで止まっても、次の起動で「元のまま」か「全部入れ替わった」のどちらか 1 つに決まること。 評価: 支度の途中・名前の変更の 1 つ 1 つ・初めての起動の途中・元へ戻す途中の全部で止め、起動し直した後の中身を、元か新しい方と 1 バイトずつ比べる。書きかけ（-wal）を失わない。 鍵は次の鍵へ替わり、前の鍵で封じた機械ごとの設定も開ける。作り直せるフォルダは新しい Project Lab へ引き継ぐ。 対象: feature:standby, file:backend/app/standby/swap.py, file:backend/app/security/crypto.py 根拠: 2026-12-28 の依頼「どの手順の間で落ちても、起動時に元へ戻るか先へ進むかが 1 通りに決まる事」。docs/design-standby.md の「交代」。

- `test_swap_puts_the_copy_in_place_and_keeps_the_old_data` — 最後まで進めば写しの中身になり、元の物は残り、機械ごとの物は変わらない。
- `test_unarmed_preparation_is_thrown_away` — 押し切る前に止まったら、起動し直しても元のまま。支度の残りは消える。
- `test_every_stop_while_placing_goes_forward` — 置いている途中のどこで止まっても、起動し直せば全部が入れ替わる。
- `test_every_stop_while_returning_goes_back` — 初めての起動が終わる前に止まったら元へ戻る。戻す途中のどこで止まっても、元の中身と 1 バイトも違わない。
- `test_a_failure_to_move_returns_to_the_old_data` — ファイルを動かせない（空きが無い・権限）ときは、その場で元へ戻して起動する。
- `test_a_broken_copy_is_refused_before_anything_moves` — 写しが壊れている・鍵が合わないときは、いまのデータに触る前に断る。
- `test_many_stops_in_a_row_still_return_to_the_old_data` — 置いている途中で 2 回落ち、初めての起動でも落ちたとき。書きかけ（-wal）が残っていても、元の中身へ戻る。

### backend/tests/test_strata_catalog.py

目的: Strata の目録が 1 か所に集約され、画面・API・登録のすべてが同じ値を見ることを守る。 確かめること: 全系列に量子化がある・id が重ならない・未知の系列を Pydantic が弾く・ NVIDIA 限定の行を NVIDIA の無い PC で出さない・「載るか」の計算・API の形（同期 endpoint）。 根拠: 2026-11-26 の指示書 M1。以前は目録が gateway・router・model_names・frontend に 二重・三重にあり、0.2.22 の全系列を登録画面に出せなかった。AGENTS.md「テストは目的と根拠を 書いてから足す」の決まりで、足す前に `./deck.sh test-catalog` で同じ観点を探した。

- `test_catalog_is_complete_and_ids_do_not_collide` — 目録の全行に量子化があり、系列 id・量子化 id が重ならない。
- `test_catalog_engine_and_thinking_flags` — Qwen 用引数を渡さない系列と、0.2.22 で思考を持つ系列を間違えない。
- `test_family_validator_uses_catalog_not_a_fixed_literal` — API の系列は目録の id だけを受け付け、固定 Literal に無い新しい系列も通る。
- `test_nvidia_only_family_is_hidden_without_nvidia` — NVIDIA の無い PC では nvfp4 を画面に出さない。目録自体からは消さない。
- `test_fit_compares_memory_estimate_with_ram_plus_vram` — 「載る／ぎりぎり／載らない／不明」が RAM+VRAM と目安の比べで決まる。
- `test_api_payload_shape_and_sync_endpoint` — 目録 API が画面に必要な形を返し、同期 endpoint で event loop を塞がない。
- `test_qwen4_and_ling_are_registerable_and_unwhitelisted_uncensored_is_hidden` — 目的: Strata 0.2.26 の Qwen4-35B-A3B と 0.2.25 の Ling-3.2-Air が登録できる系列で、白名単の外の無検閲（OrcaRouter）は画面に出ないこと。
- `test_qwen4_gguf_rows_match_upstream_and_follow_the_existing_size_rule` — 目的: Qwen4 の GGUF の行が上流の表の全部（Unsloth の UD-*・ISTA の K 量子・UkisAI の Swift）にそろい、
- `test_unwhitelisted_uncensored_quant_is_neither_shown_nor_registerable` — 目的: SC117 の無検閲 GSQ-RCO は 2026-12-19 に白名単へ入ったので出る。白名単の外へ戻す（作り手が外れる）と画面にも登録にも出ない。
- `test_retired_and_legacy_rows_are_hidden_but_installed_ones_stay_valid` — 目的: 0.2.13 までの DeepSeek V4.1 の量子化は登録できない（0.2.40 の 1214 版は出る）。Inkling の Unsloth の 9 種（0.2.23 から提供終了）は
- `test_mistral_5_nano_gsq_rows_match_upstream_and_need_the_new_strata` — 目的: Mistral 5 Nano（NemoChonk）の GSQ-RCO の 5 種が上流の大きさで並び、古い Strata では登録の前に「どの版から使えるか」が出ること。

### backend/tests/test_strata_gateway.py

目的: Strata must not download a model or alter the active runtime by default. 加えて、目録（strata_catalog.py）の全系列・全量子化が登録でき、古い登録の設定が壊れないことを守る。 根拠: 2026-11-26 の指示書 M1（目録を 1 か所へ。0.2.22 の Inkling は思考あり）。

- `test_status_parses_upstream_json_even_when_human_lines_follow`
- `test_auto_load_refuses_first_download`
- `test_explicit_start_uses_fixed_cli_args_and_records_activation`
- `test_cannot_register_untrusted_family_or_injected_alias`
- `test_unsloth_flash_next_sizes_are_registrable` — 目的: 目録にある Unsloth の全量子化が登録でき、ほかの系列の量子化は混ぜられない。
- `test_uninstall_never_deletes_models`
- `test_download_only_exit_zero_does_not_activate`
- `test_readiness_requires_loaded_health_and_models`
- `test_local_model_requires_all_shards_and_allowed_realpath`
- `test_settings_update_requires_stopped_model_and_resets_activation`
- `test_addon_target_can_use_activated_local_strata`
- `test_lifecycle_flags_change_while_running_and_keep_activation`
- `test_engine_settings_reach_launch_as_validated_set_flags`
- `test_free_form_chat_leaves_sampling_to_the_model` — The main chat sends no temperature, so each model's own (card / per-model) sampling applies.
- `test_thinking_settings_are_strata_shared_defaults`
- `test_memory_settings_preserve_omitted_clear_auto_and_forward`
- `test_invalid_memory_settings_are_rejected`
- `test_legacy_memory_values_are_not_launch_changes_when_equal`
- `test_strata_refuses_quantizations_it_cannot_run_at_registration` — Strata は Unsloth の UD-*・GSQ-RCO・Q8_0 だけを動かす。ほかの K 量子化（Q4_K_S など）は登録の時点で断り、llama.cpp を案内する。
- `test_inkling_2_mini_keeps_thinking_but_not_qwen_only_arguments` — 目的: Inkling 2 Mini を登録・起動するとき、Qwen 用の引数だけを渡さないことを守る。
- `test_stop_succeeds_when_stop_fails_but_the_process_is_gone` — server_stop_failed が返っても、プロセス・unit が無ければ降ろせている（成功とみなす）。根拠: 2026-11-29 本番。
- `test_stop_still_fails_when_the_process_remains`
- `test_start_records_stage_timings_and_launch_log_lines` — 起動の段ごとの時間と launch ログの各行の時刻を残す（Strata のログが消えても原因を見分けられる）。
- `test_linux_start_and_stop_keep_the_same_systemd_unit` — 目的: 起動の仕組みを platforms へ移しても、Linux の unit の名前・設定・止め方が前と同じこと。根拠: 本番の推論 PC は Linux で動く。
- `test_starts_and_catalog_reads_tell_strata_the_gpu_on_amd_only_machines` — 目的: AMD の GPU だけの PC では、起動・状態・本体の目録の読み取りに GPU の種類（hip）を渡し、

### backend/tests/test_strata_mac.py

目的: Apple Silicon の Mac で Strata を使うとき: 動く物・載る物だけを出し、launchd の常駐として起動・停止できること。 目的: (1) 32GB の Mac の目録に、上流が Metal で動かし、GPU が使えるメモリに収まる量子化だけが出ること (2) 入っている Strata が古いときは、登録の前に「どの版から使えるか」が出て、登録も起動も断ること (3) Muse・NemoChonk の登録と起動の引数が、その系列が受け付ける物だけになること（--drafting でなく --mtp） (4) 起動の命令が切り離したサーバーが、命令が終わっても生き続け、停止で残らず消えること 根拠: 2026-12-23 利用者「MAC及びLinuxでMuseのStrata版を目録として追加しておいて」。値は上流 v0.2.40 の mac_fit.py・glimmer_family.py。 対象: file:backend/app/models_mgmt/strata_catalog.py, file:backend/app/models_mgmt/strata_gateway.py, file:backend/app/platforms/launchd_units.py 評価: 機械の役（MacPlatform・LinuxPlatform）とメモリの量を差し替えて、どの OS でも確かめる。launchd は macOS でだけ、偽の strata で本当に動かす。

- `test_a_32gb_mac_lists_only_what_metal_runs_and_what_fits`
- `test_a_larger_mac_gets_more_and_an_older_macos_gets_less`
- `test_an_older_strata_says_which_version_is_needed`
- `test_what_cannot_run_here_is_refused_at_registration`
- `test_muse_is_started_with_only_the_arguments_it_takes`
- `test_settings_screen_offers_each_family_its_own_choices`
- `test_the_memory_guide_uses_the_catalog_when_it_cannot_calculate` — 目的: 内訳を計算できない系列（Muse など）でも、必要なメモリの目安を出す。根拠: 登録の画面で全部「不明」だった。
- `test_the_picture_note_agrees_with_the_memory_guide_on_a_separate_gpu` — 目的: GPU が別の PC では、目安に画像の部品が入っていない（使わなくても減らない）ので、減るとは書かない。
- `test_drafting_comes_back_after_it_was_switched_off` — 目的: 下書きを「使わない」から「自動」へ戻したら、次の起動で切を消す。1 度起動できたら、以後は任せる。
- `test_a_muse_repository_is_recognised_as_registerable`
- `test_the_detached_server_lives_on_and_ends_with_the_service`
- `test_a_failed_or_slow_start_leaves_nothing`
- `test_the_marker_cannot_carry_a_pattern`

### backend/tests/test_strata_memory.py

目的: Memory planning must distinguish disk, pinned host KV and device allocations.

- `test_context_is_per_conversation_and_quantization_changes_capacity`
- `test_unknown_model_or_auto_window_does_not_invent_capacity`
- `test_zero_ram_reserve_is_not_default_four`
- `test_log_categories_and_restart_do_not_double_count`
- `test_ssd_fallback_reports_ram_complement`
- `test_estimate_endpoints_validate_and_do_not_start_models`
- `test_observed_stopped_does_not_read_stale_logs`
- `test_explicit_full_device_kv_does_not_allocate_host_streaming_backing`
- `test_runtime_status_shape_without_child_pid_uses_owned_host_record`

### backend/tests/test_strata_optional.py

目的: Safety checks for the optional Strata Terminal and gateway lifecycle.

- `test_strata_unsupported_platform_fails_without_download`
- `test_strata_registration_is_opt_in_without_model_download`
- `test_strata_rejects_unknown_family_and_port`
- `test_strata_update_refuses_to_stop_active_model`
- `test_strata_uninstall_only_managed_cli_and_engine`

### backend/tests/test_strata_provenance.py

目的: 目的: Strata の生成の証明（require_provenance）が、系列（Qwen4・Inkling・旧 Qwen など）に依らず、 Strata の起動の記録（launch/cd-<alias>.json）とエンジンの実行ファイルから、対象のファイルとプロセスを照合できること。 根拠: 2026-12-19 TaleForge が local_only＋provenance で既定の LLM（Qwen4・alias qwen4-strata-balanced）を呼ぶと、 configured が「family が qwen でない」と断って必ず 502 になり、モデルを起こす処理（ensure_ready）にも進めず 「LLM が応答しません」と見えた。系列ごとの決め打ちをやめ、起動の記録の経路を全部照合する形へ直した。 評価: Qwen4 の置き方で configured と capture が通る・ファイルが変わったら断る・エンジンの argv が違えば断る・ 記録に無いファイルを開いていれば断る・旧 Qwen（単一 GGUF）が従来どおり通る・起動前の記録が無いときは待つ（診断は fail にしない）。 対象: feature:llm-gateway, feature:models, file:backend/app/models_mgmt/strata_provenance.py

- `test_qwen4_layout_is_attested`
- `test_changed_model_file_is_refused`
- `test_engine_argv_with_other_path_is_refused`
- `test_engine_opening_undeclared_file_is_refused`
- `test_wrong_context_is_refused`
- `test_missing_launch_record_is_pending_not_a_crash`
- `test_diagnose_flags_unresolvable_engine`
- `test_old_qwen_single_gguf_still_passes` — 旧 qwen（pack なしの単一 GGUF・分割 GGUF）も、同じ規則で通る。

### backend/tests/test_swap_scheduler.py

目的: モデルの載せ替えの調停役（models_mgmt/swap_scheduler.py）の振る舞い。 目的: ローカル LLM の載せ替えを 1 か所で決め、(1) 実行中の要求を切らない、(2) 待たせても 503 にしない、 (3) 載せ替えの回数を到着順より減らす、(4) 待ち時間で優先度が上がり必ず実行される、(5) 二重のロックで 行き詰まらない、ことを守る。 根拠: 2026-11-22、箱の OpenCode が開発（Strata）と調査（Maya）を交互に呼ぶと、要求ごとに別々のモデルが互いを 降ろそうとし、解放の見送り・Strata の操作ロックの取り合いで、待てば通る要求が 300〜660 秒待って 503 だった。 利用者の指示（同日）: 並列は Radiance だけ（登録の数まで）・それ以外は 1 本ずつ。断ると要求が消えるので、 待ち時間で点数が上がる方式にする。 載せ替えはモックの loader（時間を制御）、載っている状態は注入した snapshot で模す。

- `test_loaded_model_runs_at_once_and_other_model_waits_for_running_to_finish` — 載っているモデルは待たずに実行・別のモデルは実行中が終わってから切り替える（実行中は切られない）。
- `test_same_model_runs_one_at_a_time_except_radiance` — 同じモデルの並列は Radiance だけ（登録の数まで）。Strata・Maya・llama.cpp の chat は 1 本ずつ。
- `test_snapshot_gives_parallel_only_to_radiance` — 既定の snapshot: Radiance だけ登録の max_num_seqs（n_parallel）まで。llama.cpp は n_parallel 4 でも 1。
- `test_score_prefers_more_waiting_then_faster_load_then_older` — 点数: 待ちが多いモデルが先・載せ替えが速い（warm）モデルが先・同点は古い順。
- `test_waiting_raises_priority_so_every_request_runs_and_none_gets_503` — 載っているモデルに要求が来続けても、別のモデルの要求は待ち時間で点数が上がり、やがて必ず実行される。
- `test_swap_always_serves_the_request_it_loaded_for` — 載せた目的の要求は、載せ替えの直後に必ず 1 本は通す（載せたモデルを一度も使わず行き来し続けない）。
- `test_requests_after_the_switch_decision_are_queued_not_refused` — 切り替えると決めた後に来た元のモデルの要求も、断らず待ち行列へ入れて後で実行する。
- `test_waiting_requests_are_not_refused_and_a_client_that_leaves_is_dropped` — 待たせても 503 にしない。クライアントが切ったら待ち行列から外れ（499）、載せ替えもしない。
- `test_failed_swap_returns_503_with_reason_then_pauses_after_two_failures` — 載せ替えの失敗は、そのモデルの待ちに理由つきの 503（ログにも出す）。2 回続いたら少し間を置く。
- `test_alternating_models_swap_less_than_arrival_order` — 交互に来る 2 つのモデルの要求（開発と調査）で、載せ替えの回数が到着順（FIFO）より少ない。
- `test_snapshot_taken_across_a_finished_swap_is_not_used_to_admit` — snapshot を取っている間に載せ替えが終わったら、その古い snapshot（A が載っている）で A を通さない。
- `test_prefetch_only_with_enough_memory_and_failures_are_ignored` — 先読みはメモリが足りないときにしない・失敗しても載せ替えは続く。GGUF の分割も全部読む。
- `test_run_prefetch_skips_unreadable_files` — 読めないファイル・fadvise の失敗は無視して残りを続ける。
- `test_missing_fadvise_is_reported_as_not_prefetched_and_the_swap_goes_on` — 目的: 先読みの仕組みが無い OS（Mac）で、載せ替えを止めず、「先読みした」とも言わない。
- `test_auxiliary_and_unknown_models_are_not_scheduled` — 補助のモデル（embedding）と設定に無いモデルは対象外。載せ替え中でも待たず、実行中に数えない。
- `test_status_reports_queue_next_and_recent_swaps` — swap-queue の中身: モデルごとの待ち数・最古の待ち秒・載っているモデル・次の予定と理由・最近の載せ替え。
- `test_failopen_when_the_scheduler_itself_breaks` — 調停役の不具合で要求を止めない。snapshot が壊れたら、待たせず通す。
- `test_gateway_chat_through_the_scheduler_does_not_deadlock` — gateway_chat → 調停役 → _swap_load（_model_startup・lease・ensure_ready）が二重のロックで止まらない。
- `test_load_endpoint_goes_through_the_scheduler` — /v1/models/{m}/load も調停役に並ぶ。載っていれば載せ替えない・載っていなければ 1 回載せる。
- `test_load_waits_for_running_chat` — /load は、載っているモデルの実行中の要求が終わるまで待つ（実行中を切らない）。
- `test_overload_never_starves_another_model` — 到着が処理より速い過負荷でも、別のモデルの要求は上限の時間内に実行される（待てば必ず実行される）。
- `test_stream_cleanup_runs_even_when_the_relay_never_starts_or_is_cut` — クライアントが relay の始まる前・途中で切れても、lease と調停役の枠が戻る。上流のエラーでも戻る。
- `test_swap_queue_api` — GET /models/swap-queue が調停役の状態を返す。
- `test_request_waits_for_a_model_that_is_still_starting_then_swaps` — 起動の途中のモデルがあるとき、別のモデルの要求は失敗させず、先の起動が終わってから載せ替える。
- `test_a_start_stuck_in_starting_is_not_waited_for_forever` — 起動中のまま止まって残ったモデルを、要求がいつまでも待ち続けない（STARTING_MAX_WAIT を超えたら通常の載せ替えへ）。
- `test_request_for_the_starting_model_itself_just_waits_and_runs` — 起動中のモデル自身の要求も、二重に起動せず、起動が終わるのを待って実行する。

### backend/tests/test_system_services.py

目的: 目的: システムサービス（systemd の unit）の操作が、カタログの ID と固定の helper の境界を越えないこと。 評価: カタログは symlink・不正な定義を拒否。API はカタログ ID を使い、許されない操作は helper の前で拒否。特権 helper は固定の systemctl とカタログの unit だけ実行する。 対象: feature:apps, file:backend/app/applications

- `test_installed_catalog_rejects_symlink_and_invalid_definition`
- `test_system_service_api_uses_catalog_id_and_helper_boundary`
- `test_system_service_disallowed_action_is_rejected_before_helper`
- `test_privileged_helper_executes_only_fixed_systemctl_and_catalog_unit`

### backend/tests/test_systemd_unit.py

目的: **未記入**

- `test_basic_unit`
- `test_argument_escaping`
- `test_newline_injection_rejected`
- `test_env_injection_rejected`
- `test_relative_exec_rejected`
- `test_invalid_restart_policy_rejected`
- `test_description_sanitized`
- `test_tests_never_touch_the_real_user_systemd` — 目的: 試験がユニットを書く・systemctl で状態を変える先が、本番の ~/.config/systemd/user と systemd --user に届かないこと。

### backend/tests/test_table_reading_fast.py

目的: 表の読み取りを速く正確にする（2026-12-04 文書専用 VLM の実測 ~/ControlDeck-評価/2026-12-04-文書専用VLMの実測.md の実装）。 目的と根拠（利用者 2026-12-04「Knowledge の PDF・本の取り込みで、表の読み取りを速く正確にする」）: - 並列: 1 冊の中で表の VLM の読みを同時 N 本で投げる（実測: 4〜8 本で頭打ち）。順序と結果の対応を崩さず、1 件の失敗は 1 件だけ記録して続ける。 - 標準の段の構造の確かめ: 機械の抽出は文字は正確だが行列が崩れる（高信頼 10 表で 3/10）。崩れた印のある表だけ VLM へ回し、崩れていない表は機械のまま。 - 表専用 VLM の送り先: 登録があれば vision.table（MinerU2.5・OTSL）→ 無い・落ちているときは今の vision.analyze。道は pdf_ingest.vlm_ask の 1 本のまま （手元の検査 require_local_target と local_only=True は表専用の宛先にも同じ）。登録の起動引数は実測の構成（SDPA の回避・video:0・最大 16 系列）。 - GPU の専有: 調停役の中で常駐 LLM を降ろし、専有の間は他の要求が載せ直さず、最長時間・中断のどちらでも必ず戻す。既定は使わない。

- `test_vlm_reads_run_concurrently_up_to_the_setting_and_keep_page_pairing` — 目的: 同時 N 本まで並び、結果は読んだページの表へ対応する（順序を崩さない）。根拠: 実測で同時 4〜8 本まで処理量が伸びる。
- `test_one_failed_read_is_recorded_and_the_rest_continue` — 目的: 1 件の失敗・中断は 1 件だけ記録し、全体は止めない。
- `test_cancelling_the_whole_refine_cancels_pending_reads`
- `test_concurrency_setting_defaults_and_clamps`
- `test_structure_issues_flag_split_columns_and_text_mismatch_but_not_clean_tables`
- `test_only_flagged_tables_are_targets_in_the_standard_tier`
- `test_parse_otsl_rows_and_merged_cells`
- `test_read_table_reads_otsl_from_the_table_model`
- `test_vlm_ask_table_role_prefers_the_table_model_and_falls_back`
- `test_table_target_selection`
- `test_doc_vlm_is_a_local_target_but_never_a_general_chat_or_vision_target`
- `test_doc_vlm_registration_and_launch_arguments_follow_the_measured_setup`
- `test_doc_vlm_start_writes_the_sdpa_workaround`
- `test_doc_vlm_registration_limits_and_chat_registrations_unchanged`
- `test_exclusive_overrides_apply_only_while_set`
- `test_exclusive_blocks_other_requests_but_not_the_owner_and_always_returns`
- `test_exclusive_refuses_when_nothing_can_be_released_and_never_nests`
- `test_exclusive_watchdog_returns_after_the_max_seconds`
- `test_exclusive_hold_context_restores_on_cancel_and_is_off_by_default`
- `test_exclusive_is_skipped_without_a_registered_table_vlm`
- `test_render_in_a_process_pool_matches_the_thread_result`

### backend/tests/test_team_bundle.py

目的: チームの作業場所を git の束で渡す・受け取る部分の試験（docs/remote-teams.md）。 目的: ほかの機械へ任せるとき、利用者の作業場所を 1 つも変えずに今の姿を送り、戻ってきた束は信じない物として確かめてから入れる。 評価: 本物の git で、束を作る前後の status・HEAD・index の中身（バイトまで）・stash が同じこと。悪い束（別の ref・壊れた中身・.git・外へのリンク・ submodule・つながらない履歴・頭の改ざん）が、どれも本物のリポジトリに何も残さずに断られること。 対象: file:backend/app/commander/team_bundle.py 根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」と docs/remote-teams.md の約束。

- `test_snapshot_leaves_the_workspace_exactly_as_it_was`
- `test_clean_workspace_sends_head_itself`
- `test_untracked_things_that_cannot_travel_are_named_and_tracked_ones_stop`
- `test_links_that_leave_the_workspace`
- `test_halfway_merge_detached_and_shallow_are_refused`
- `test_secrets_are_named_even_in_the_past`
- `test_protected_documents_go_only_to_closed_teams`
- `test_round_trip_then_only_the_missing_part`
- `test_landing_brings_only_what_the_team_changed`
- `test_landing_says_which_file_conflicts_and_changes_nothing`
- `test_receive_never_drops_commits_added_here`
- `test_bad_bundles_leave_nothing_behind`
- `test_history_that_does_not_start_from_the_snapshot_is_refused`
- `test_limits_and_hooks`

### backend/tests/test_team_draft.py

目的: 会話の LLM が 1 回で作る、Nexarch への依頼書の下書きの試験（OpenCode を動かせない機械）。 目的: 箱を作れない司令塔の会話からも、下書き → 直して任せる → ほかの機械で走る、ができること。会話に無いことを作り話で埋めず、守る会話は手元の LLM だけで書くこと。 評価: 決まった答えを返す偽のモデルで会話を送り、返事・板の下書き・モデルへ渡った物・偽の貸す側へ届いた依頼を見る。 対象: file:backend/app/workflows/team_draft.py, file:backend/app/workflows/chat_persist.py, api:GET /api/v1/commander/team-projects, api:POST /api/v1/chat/conversations/{conv_id}/send 根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」。司令塔では OpenCode 用の箱を作れない（docs/remote-teams.md）。

- `test_toggle_draft_edit_and_run_on_the_other_machine` — 目的: OpenCode を動かせない機械で、入切 → 下書き → 直して任せる → ほかの機械で走る、が通ること。
- `test_next_message_rewrites_the_draft` — 目的: 続けて話すと、同じ下書きを直すこと（作業場所を選び直したら、そこで作り直す）。
- `test_broken_or_unclear_answers` — 目的: 壊れた答えは 1 回だけ頼み直し、目的が分からないときは作らずに聞くこと。
- `test_asks_for_a_place_first` — 目的: 作業場所が決まっていなければ、選んでから頼むよう案内し、何も作らないこと。
- `test_protected_conversation_uses_only_the_local_model` — 目的: 守る会話では、手元の LLM だけで下書きを作り、チームも手元の LLM だけの物にすること。
- `test_needs_the_same_permission_as_the_tool` — 目的: 端末の権限が無い人は、この道でもチームの下書きを作れないこと。
- `test_the_place_of_the_card_says_what_it_waits_for` — 目的: 下書きを待つ間、相手の機械を起こしているなら、そう出す。評価: 待ちの段を順に返させ、流れた文を見る。
- `test_where_opencode_runs` — 目的: 箱が要る機械で箱を作れないときだけ、会話の LLM の道に切り替わること（OpenCode が動く機械は今までどおり）。

### backend/tests/test_team_git_keeps_work.py

目的: チームの git: 状態を確かに読めないときは、担い手の成果を消さない・「変更なし」や「競合」と言い換えない。 目的: 途中で git を動かせなくなっても、未コミットのファイルと取り込んでいないコミットが残り、理由が利用者に届く。 根拠: 2026-12-23 の再評価。担い手が共有の .git/config に変換フィルタを足すと、git を動かさない断りが「git の普通の失敗」に読まれ、 片付け（release）が一覧を空とみなしてチームの置き場ごと消した。作り直しも「別のブランチを指している」と読み違えて消した。 対象: file:backend/app/commander/team_git.py, file:backend/app/commander/team_leader.py, file:backend/app/commander/teams.py 評価: 本物の git を、設定の断り・読み取りの時間切れ・git の故障・git が無い・.git の破損の 5 通りで止め、どの操作の後もファイルが残る。

- `test_clearing_up_keeps_everything_when_git_cannot_be_read`
- `test_remaking_a_worktree_keeps_everything_when_git_cannot_be_read`
- `test_unreadable_is_never_reported_as_no_change_or_a_conflict` — 「変更なし」「競合」「main にありません」と言い換えず、理由をそのまま出す。
- `test_the_reason_names_the_setting`
- `test_a_healthy_release_clears_only_what_is_safe` — 未コミットの仕事 1 は残し、コミット済みの仕事 2 とチームの作業場所は片付ける（ブランチに残るので失われない）。
- `test_cleanup_keeps_branches_nobody_has_taken` — チームを消しても、どこにも取り込んでいないコミットのブランチは残す。取り込み済みの物は消す。
- `test_work_that_looks_clean_or_foreign_is_still_kept`
- `test_a_clean_leftover_of_another_branch_is_still_remade` — 2026-12-05 の直し（前のチームの残りを踏まない）は残る: 中身が全部コミット済みなら、作り直して使う。
- `test_a_commit_that_fails_is_not_no_change` — git は動くがコミットだけ失敗する（鍵のファイルが残っているなど）ときも、変更が無かったことにしない。
- `test_landing_keeps_the_users_dependency_folders` — 担い手へ渡した node_modules・.venv のリンクがコミットされると、取り込みのとき git が利用者の本物のフォルダを消してリンクに替える。
- `test_a_finished_folder_with_submodules_is_cleared` — 控えの中にサブモジュールがあるだけの作業フォルダも、取り出してある作業フォルダも、失う物が無ければ片付ける。
- `test_work_inside_a_submodule_is_kept`
- `test_ignored_results_that_were_removed_are_counted` — .gitignore に当たる物は、コミットにも「変更」にも出ない。消したときは、数と例を知らせる。生成物・依存・写した物は数えない。
- `test_a_folder_named_coverage_is_an_ordinary_folder` — coverage/ は成果の置き場の名前にも使われる。普通のフォルダとしてコミットし、.gitignore にあれば、ほかの無視された物と同じに扱う。
- `test_a_finished_team_leaves_no_empty_folder`
- `test_a_broken_store_of_a_submodule_is_kept`
- `test_results_beside_managed_files_in_coverage_are_committed` — coverage/ に管理中のファイルがあるリポジトリでは、そこは成果の置き場。
- `test_the_users_own_status_is_not_hidden` — 除外（info/exclude）は利用者の git status にも効く。coverage/ の下の利用者のファイルを、チームが動いている間も終わった後も隠さない。
- `test_a_hidden_change_is_seen_whatever_the_name_is`
- `test_a_name_that_is_not_text_does_not_break_the_answers` — 文字として読めない名前や出力があっても、画面と保存へ渡せる文になる。

### backend/tests/test_team_notify_kinds.py

目的: 目的: AI チーム（Nexarch）の通知を種類に分け、利用者が設定の「通知」で入り切りできること。 根拠: 2026-11-28 利用者「AI チームで何かあった時に通知が来てほしい。どういう通知が来てもいいかを設定で変更できるようにしたい」。 それまでチームの通知は全部 1 つの種類（team_task）で、種類ごとに選べなかった。

- `test_team_kinds_are_listed_in_their_own_group`
- `test_watch_events_map_to_notify_kinds`
- `test_send_passes_the_kind_to_the_channel`
- `test_team_notification_opens_the_conversation_or_the_team` — 目的: チームの通知を押すと、会話から頼んだチームはその会話、ほかはチームの画面のそのチームを開く（CT2・2026-11-29）。

### backend/tests/test_terminal_attachments.py

目的: ターミナルへ渡す一時画像の置き場。溜め込まないことを確かめる。

- `test_stores_an_image_and_returns_a_readable_path`
- `test_rejects_non_images_and_oversized_files`
- `test_content_type_decides_the_suffix_not_the_uploaded_name`
- `test_expired_entries_are_swept`
- `test_oldest_entries_drop_once_the_count_limit_is_passed`
- `test_oldest_entries_drop_once_the_size_limit_is_passed`
- `test_a_new_store_does_not_inherit_the_previous_one`
- `test_upload_endpoint_returns_a_path_and_rejects_other_types`
- `test_upload_requires_authentication`

### backend/tests/test_terminal_automation.py

目的: **未記入**

- `test_snippet_preview_and_detached_worker_keep_command_out_of_metadata`
- `test_terminal_condition_mismatch_is_skipped_without_injection`
- `test_schedule_crud_uses_durable_timer_and_protects_referenced_snippet`
- `test_schedule_rejects_blind_interactive_session_injection`
- `test_schedule_unit_contains_only_worker_reference_and_absolute_utc_time`
- `test_worker_python_keeps_virtualenv_entrypoint_symlink`
- `test_detached_run_unit_is_pointed_at_the_servers_own_config` — 目的: 一時 unit の worker が、起こした server と同じ設定（data・DB）を開くこと。
- `test_a_run_whose_folder_is_gone_ends_as_failed` — 目的: 受け付けてから動くまでに作業場所が消えても、実行が「実行中」のまま残らないこと。

### backend/tests/test_terminal_automation_clock.py

目的: 端末の予約の時計（app/terminals/automation_clock）。 目的: 決まった時刻の指示書（.timer）が無い OS（macOS）でも、端末の予約が時刻どおりに 1 回だけ動くこと。 根拠: 2026-12-22、Mac では systemd の timer を登録できず、予約を作れなかった。 対象: 時刻の来た予約だけを動かす・止めた予約は動かさない・本体が止まっていた間に過ぎた予約の扱い（run_if_missed）・Linux の指示。 評価: 実行の開始は記録だけに置き換え、データベースの予約を本物の時計の処理へ通す。

- `test_only_due_and_enabled_schedules_run`
- `test_schedules_missed_while_stopped_follow_their_setting` — 本体が止まっていた間に過ぎた予約: run_if_missed なら今動かし、そうでなければ「逃した」と記録して次の回へ進む。
- `test_the_detached_run_keeps_the_linux_command` — Linux の argv の先頭は今までどおり名前のまま。timer の無い OS だけ、同じ指定を読む道具へ渡す。

### backend/tests/test_terminal_run.py

目的: AI アシスタントの「▶ 実行」を画面の中で実行する API（POST /terminals/run など）を守る。 目的: (1) 管理者だけが使え、作った本人のセッションだけを読める・入力できる・止められる。 (2) 終わりの印から終了コードが取れ、パスワードの要求（英語・日本語）を見分けられる。 (3) **パスワードは監査・ログ・応答・画面の出力のどこにも残らない**。要求が出ていないときは送らない（409）。 根拠: 2026-11-28 利用者「返事のコンソールコマンドをユーザ側で実行できるように。管理者パスワードが必要なら ポップアップで入力できるように」。パスワードの扱いが最も危ない所なので、実際の tmux（conftest の隔離ソケット・ 本番の tmux には触れない）で通して確かめる。

- `test_password_prompt_detection`
- `test_parse_capture_exit_code_and_marker_hidden`
- `test_requires_admin_and_login`
- `test_other_users_session_and_unmarked_session_are_404`
- `test_cwd_is_validated_like_post_terminals`
- `test_run_reads_output_and_exit_code_and_audit_omits_command`
- `test_password_prompt_input_never_leaves_a_trace`
- `test_input_without_prompt_is_409_and_not_sent`
- `test_input_validation_errors_do_not_echo_the_secret`
- `test_stop_sends_ctrl_c`
- `test_new_run_waits_until_shell_is_ready_for_multiline_paste` — 初期化中のシェルに完了マーカーを先送りしない。旧 tmux のプロンプト判定も検査する。
- `test_new_run_never_pastes_on_prompt_timeout`

### backend/tests/test_terminals.py

目的: **未記入**

- `test_fallback_pty_lifecycle` — tmux 有無に関わらず、セッション作成→一覧→終了が動作すること。
- `test_tmux_mouse_is_off_whatever_the_tmux_default_is` — 目的: ターミナルの文字を選んでコピーできること（tmux がマウスを取らないこと）。
- `test_terminal_api_requires_permission`
- `test_terminal_api_admin`
- `test_terminal_create_accepts_cwd_for_chat_command_runs` — 目的: チャットの返事のコマンドを「その会話の作業場所」で実行するため、セッション作成に cwd を
- `test_terminal_v2_websocket_rejects_non_lab_session_before_attach`
- `test_terminal_v1_websocket_rejects_v2_lab_session_before_attach`
- `test_terminal_session_metadata_distinguishes_shell_and_program`
- `test_terminal_session_id_and_history_bounds`
- `test_terminal_size_is_bounded_and_duplicate_resize_is_suppressed`
- `test_terminal_write_retries_partial_and_interrupted_writes`
- `test_terminal_write_rejects_zero_progress`
- `test_tmux_history_scroll_uses_bounded_copy_mode_commands`
- `test_tmux_history_scroll_down_exits_at_live_edge`
- `test_tmux_automation_input_uses_stdin_and_exact_target`
- `test_terminal_websocket_resize_ack_tracks_generations`
- `test_output_journal_bounds_and_sequence_lookup`
- `test_terminal_stream_waits_for_complete_output_burst_boundary`
- `test_terminal_websocket_resume_sends_only_sequence_delta`
- `test_terminal_websocket_resume_outside_journal_falls_back_once`
- `test_terminal_websocket_paste_ack_is_exact_and_deduplicated`
- `test_terminal_input_sequence_and_cleanup`
- `test_terminal_stream_rejects_stale_generation_and_cleans_session`
- `test_terminal_stream_journals_disconnected_output_in_order`
- `test_tmux_replays_ten_thousand_lines`
- `test_full_replay_preserves_physical_rows_and_cursor` — 履歴不足時の再取得で折り返しとカーソルを戻し、次のシェル出力が消えないようにする。
- `test_full_replay_rejects_invalid_cursor_or_missing_screen`
- `test_failed_resume_releases_subscription_once` — 初回送信中に履歴を取得できなかった場合も購読を一度だけ外す。

### backend/tests/test_test_catalog.py

目的: テストの目録の決まりを守らせる。 目的: 新しいテストファイルに「何を・なぜ確かめるか」（目的と根拠）を書かせ、docs/test-catalog.md から 重複を探せるようにする。根拠: 2026-11-17 の利用者の決まり（同じ項目を確かめるテストを増やさず、 目録を元に統廃合する）。目的の書かれていない既存のファイルは下の一覧にだけ残し、一覧は減らす一方にする。

- `test_every_new_test_file_states_its_purpose`
- `test_legacy_list_only_shrinks` — 目的を書いた（または消した）ファイルは一覧から外す。一覧に残ったままだと、次に未記入へ戻っても気づけない。
- `test_catalog_renders`

### backend/tests/test_test_catalog_preserve.py

目的: テストの目録の作り直しが、手書きの説明を消さないこと。 目的: `./deck.sh test-catalog`（app.maintenance.test_catalog）で作り直しても、既存の docs/test-catalog.md にある 「目的:」の行と「 — 説明」のうち、コードの docstring に無いものが名前で突き合わせて引き継がれること。docstring があれば そちらが正。消えたテストの説明だけが消える。 根拠: 開発の作業場 1 段目（2026-11-21）の試験で、箱の OpenCode が目録を作り直したら手書きの説明が消えた。

- `test_parse_reads_purpose_and_descriptions_by_name`
- `test_merge_fills_only_what_the_code_leaves_empty`
- `test_render_with_existing_text_keeps_every_description_in_the_real_catalog` — 実物の目録で、作り直しても「 — 」の付いた行が 1 つも減らない（docstring の無いものは引き継ぐ）。

### backend/tests/test_testharness.py

目的: テスト管理ハーネス（tools/testharness。段 T1）の囲い・掃除・台帳・結果の読み手・汎用の設定を守る。 目的: ① 試験の実行の後に子・孫（止める合図を無視するもの・setsid したもの）が 0 本になる ② 全体の上限で止まり記録が残る ③ 同時に取ったポートが重ならない ④ 掃除は孤児の試験だけを止め、本番・常駐の形のプロセスは止めない ⑤ JUnit・TAP・終了コードを読み、 同じ誤りを指紋でまとめる ⑥ 失敗の成果物は 30 日・2GB の上限で古い順に消える ⑦ ControlDeck 以外（pytest だけ・Node の TAP・シェル）が toml だけで流れる。 対象: file:tools/testharness/**, file:testharness.toml 根拠: 2026-12-01 pytest が 22.7 時間止まったまま・egress_proxy 12 本と MediaForge の試験の子 10 本が 2 日残り・E2E のポートが取り合いになった （docs/design-test-harness.md 0 章）。利用者の方針「汎用的に使えるように。いろんなテストを再設計なしで」（2026-12-01）。

- `test_cordon_leaves_no_child_after_a_run` — 目的: 主が終わった後に残る子・孫・合図を無視する子を、囲いが全部止める（scope なら setsid した子も）。
- `test_cordon_timeout_stops_and_keeps_the_tail_and_faulthandler_dump` — 目的: 全体の上限で止まり、最後の出力と faulthandler のスタックが tail に残る。
- `test_cordon_ctrl_c_signal_stops_everything` — 目的: ハーネスが SIGTERM を受けても（Ctrl-C と同じ経路）、子を残さず interrupted で終わる。
- `test_ports_allocated_at_the_same_time_never_collide` — 目的: 2 つの実行が同時に取ったポートが重ならない（E2E の「使用中です」をなくす）。
- `test_sweep_stops_orphans_with_deleted_workdir_or_missing_tmp_root` — 目的: 作業場所が消えた・一時の置き場が消えた孤児の試験は止めてよいと判定する。
- `test_sweep_never_stops_production_or_resident_shapes` — 目的: 本番・常駐の形（app-strata の ControlDeck・noesis.service・cdapp-*・cd-cli-egress-*）は、孤児の証拠があっても止めない。
- `test_sweep_keeps_live_run_alive_parent_and_non_test_shapes` — 目的: 動いている実行の囲い・親が生きているもの・試験の形でないものは、消えた作業場所でも止めない。
- `test_sweep_kills_real_orphan_whose_workdir_vanished_and_keeps_the_one_with_a_workdir` — 目的: 実際の孤児（作業場所を消した）を止め、作業場所が残る同じ形は止めない。記録（台帳）に残る。
- `test_sweep_stops_a_stale_scope_but_not_a_live_runs_scope` — 目的: ハーネスが死んだ実行の scope は止め、動いている実行（印あり）の scope は止めない。
- `test_stale_tmp_dirs_only_old_unreferenced_own_directories` — 目的: 古く・参照するプロセスが無く・動いている実行のものでない一時の置き場だけを消す。
- `test_junit_reader_handles_pytest_and_playwright_shapes_and_fingerprints_group` — 目的: JUnit（pytest・Playwright）を同じ形で読み、数字・番地だけ違う誤りは同じ指紋になる。
- `test_tap_and_exit_code_readers` — 目的: TAP（node --test）と終了コードだけの試験を読める。新しい読み手は register_reader で足せる。
- `test_artifacts_are_kept_for_failures_only_and_pruned_by_age_and_size` — 目的: 成果物は失敗のときだけ残し、30 日・合計の上限で古い順に消す。
- `test_other_repos_run_with_only_a_toml` — 目的: ControlDeck 以外（pytest だけ・Node の TAP・終了コードだけのシェル）が、コードを足さず toml だけで流れて台帳へ入る。
- `test_config_errors_and_rerun_builders` — 目的: 設定の誤りは分かる文で止まり、失敗の流し直し（T2 の準備）の組み立てが mode ごとに働く。
- `test_catalog_readers_accept_docstring_comment_and_sidecar` — 目的: 試験の目録（目的・評価・対象）を docstring・JS のコメント・横の *.test.toml のどれからも読める（T3 の準備）。
- `test_own_tmpdir_false_keeps_the_callers_tmpdir` — 目的: suite の own_tmpdir=false で TMPDIR を実行ごとの長い置き場へ差し替えない（Unix ソケットの経路が 100 字を超える MediaForge の試験のため）。
- `test_run_without_results_never_ends_with_a_passing_verdict` — 目的: 結果の無い実行（収集の失敗など）の最後の行が「判定: 合格」にならない。
- `test_new_loggers_during_a_test_step_do_not_break_pytest` — 目的: 試験の準備・片付けに入る瞬間に、アプリの裏の thread が部品を読み込んで（新しい logger を作って）も落ちないこと。

### backend/tests/test_testharness_affected.py

目的: テスト管理ハーネス（tools/testharness。段 T5）の「変更に関係する試験だけを流す」を守る。 目的: ① import のつながり（直接・間接）・目録の対象・変えた試験そのもので試験が選ばれ、関係の無い試験は選ばれない ② 共通の土台（full_if）・差分を取れない・ どの規則にも当たらない変更は全部へ倒れる ③ ブロックの段（1 次は常に・2 次以降は外への口の変更／落ちた／合格の記録が無い・古いときだけ広げ、無ければ止めて理由を出す）が働く ④ 台帳に選んだ実行（kind=affected）と全部の実行を区別して残し、ブロックごとの合格の記録（指紋・時刻・範囲）が足され、中身が変わると無効になる ⑤ 関門が、選んだ実行だけで main の全部の実行が 24 時間以内に無いときに注意を出す（合否は変えない）。一時の小さな git リポジトリで流す（汎用の作りを守る）。 評価: A を変えると A を読む B の試験も選ばれ C は選ばれない・conftest 相当で全部・外への口が同じで記録が有効なら B は流さない・形が変われば B も流す・記録は指紋が変わると無効・注意の文が出る。 対象: file:tools/testharness/**, file:testharness.toml 根拠: 2026-12-02 利用者「試験って全部やる必要あるか？関連する箇所に絞ってやるハーネス作れないか？」「ブロック単位で…1 次までの試験を実施し、2 次以降は順次広げる」（docs/design-test-harness.md §10）。

- `test_simple_follows_imports_but_not_unrelated`
- `test_declared_file_target_selects_test_for_data_file`
- `test_safety_net_full_and_unmapped_and_ignored`
- `test_staged_stops_when_records_valid_and_interface_same`
- `test_failure_widens_one_stage_at_a_time`
- `test_interface_comparison_ignores_bodies_and_sees_shapes`
- `test_run_affected_records_kind_and_block_passes_then_skips_valid_blocks`
- `test_gate_notice_when_no_recent_full_run_on_main`
- `test_nightly_full_run_on_main_is_recorded_as_full_base_run`

### backend/tests/test_testharness_catalog.py

目的: 試験の目録（tools/testharness の catalog・catalogtool。`./deck.sh tests catalog|dupes|orphans|coverage`）の読み方・照合・重複・未記入。 目的: 試験の「目的・評価・対象」を docstring・JS のコメント・横の *.test.toml から読み、対象の実在の照合・機能ごとの試験の数・重複の候補・ 未記入の一覧が、リポジトリ固有の設定（testharness.toml の [catalog]）だけで出る（ControlDeck 以外の見本でも動く）。 評価: 小さな見本のリポジトリで、(1) ラベルの続きの行まで読める (2) 実在しない feature・file の対象だけが orphans に出る (3) 宣言・推定の対応が数えられ 試験の無い機能が出る (4) 同じ対象で目的が近い組だけが重複の候補になる (5) 目的が無いものが未記入、ラベル無しの先頭の段落は「形式外」で数える (6) ControlDeck の testharness.toml に [catalog] がある。 対象: feature:diagnostics, file:tools/testharness/**, file:testharness.toml 根拠: 2026-12-01 利用者「テストの目的と評価項目と対象を示して、あとで参照して重複なく統廃合を管理できるようにしたい」（T3）。

- `test_reader_follows_a_label_into_its_continuation_lines`
- `test_scan_reads_sidecar_first_and_counts_unfilled_and_informal`
- `test_orphans_report_only_targets_that_no_longer_exist`
- `test_coverage_counts_declared_and_inferred_and_finds_features_without_tests`
- `test_dupes_pairs_files_with_the_same_target_and_a_close_purpose_only`
- `test_cli_commands_run_from_the_toml_alone`
- `test_controldeck_toml_declares_the_catalog`
- `test_diagnostics_shows_catalog_counts_only_as_numbers` — 目的: 診断の欄に目録の数（未記入・対象の消えた試験）が出る。要対応（ホーム）には出さない。
- `test_js_reader_reads_only_the_leading_line_comments` — 目的: JS/TS の `//` は先頭のかたまりだけを目録に読む（試験の中のコメントが最後のラベルの続きにつながり、対象の照合が誤った・2026-12-02）。

### backend/tests/test_testharness_triage.py

目的: テスト管理ハーネス（tools/testharness。段 T2）の失敗の振り分け・失敗の台帳・関門の判定を守る。 目的: ① 失敗が「揺れ（流し直しで通る）・前から（main でも落ちる）・この変更で新しく落ちた」に正しく分かれる ② 失敗の台帳の状態 （new → triaged → quarantined → fixed）が移り、同じ指紋がまた落ちたら開き直す ③ 関門が「新しく落ちた 0・揺れの新顔 0・期限切れの隔離 0」で 合否を決め、期限内の前からの失敗・隔離中のものは通す ④ main の結果が無いときは判定できず（不合格）待ちに積み、`run --base` で main を流すと判定できる ⑤ `status --json` が ControlDeck の読む形で出る。一時の置き場の小さな git リポジトリで流す（ControlDeck に依存しない汎用の作りを守る）。 評価: 3 つの失敗が正しい分類になる・各状態の移りが台帳に出る・関門の終了コードが 合格 0／不合格 1・fixed の指紋が再び落ちると new へ戻る。 対象: feature:self-update, file:tools/testharness/**, file:testharness.toml 根拠: 2026-12-01 利用者「テスト管理ハーネス」T2（docs/design-test-harness.md 2.3）。失敗を放置させず、関門を「全部合格」でなく「新しく落ちた 0」にするため。

- `test_three_kinds_of_failure_are_told_apart_and_gate_follows` — 目的: 揺れ・前から（main でも落ちる）・この変更で新しく落ちた、の 3 つが分かれ、関門が新しい失敗と揺れの新顔で不合格になる。
- `test_unknown_without_base_result_is_pending_until_base_is_run` — 目的: main の結果が無いと新旧を判定できず（不合格・待ちに積む）、`run --base` で main を流すと判定できる。流す仕事は自動では流さない。
- `test_gate_reclassifies_unknown_after_base_run` — 目的: main を流す前の実行で unknown だった失敗が、`run --base` の後の `tests gate` で新旧に判定し直される
- `test_status_json_has_what_controldeck_reads` — 目的: `status --json` が最新の実行・新しい失敗・揺れの上位・隔離・放置・待ちを ControlDeck が読める形で返す。
- `test_triage_edits_are_validated` — 目的: 担当・メモ・理由・commit が無い操作と期限 0 以下の隔離は断り、状態を変えない。

### backend/tests/test_testledger.py

目的: 診断の「試験」欄（GET /diagnostics/test-ledger）とホームの要対応の「試験」の行（tests:）。テスト管理ハーネスの台帳を読むだけの口を守る。 目的: ① 台帳が無い・古い形でも診断が壊れず「台帳なし」と出る ② 台帳の新しい失敗（この変更で新しく落ちた）・期限切れの隔離・3 日動かない失敗が 診断とホームの要対応（/home-notices）に出る ③ 失敗の成果物の本文は、台帳に載った置き場の中のログだけ（外のパスは 403・無い id は 404） ④ 試験の行は設定 `settings.manage` の持ち主だけに出る。 評価: 見本の台帳（devdata.seed_test_ledger）で新 1・期限切れ 1・放置 1・揺れ 1 が出て、ホームに 3 行（error・warning・attention）。置き場の外のファイルは読めない。 対象: feature:diagnostics, api:GET /api/v1/diagnostics/test-ledger 根拠: 2026-12-01 利用者「テスト管理ハーネス」T2。失敗を放置させないため、診断とホームの要対応へ出す（docs/design-test-harness.md 2.3）。

- `test_missing_ledger_is_reported_not_raised`
- `test_seeded_ledger_shows_in_diagnostics_and_home`
- `test_artifact_text_is_limited_to_the_ledger_store`
- `test_old_ledger_without_t2_tables_does_not_break`

### backend/tests/test_totp.py

目的: 目的: TOTP（二要素）の登録から無効化までの流れが動き、秘密が暗号化されること。 評価: 登録・確認・ログイン・無効化の一連が通る。TOTP の秘密は暗号化して保存される。 対象: feature:auth-access, file:backend/app/auth

- `test_totp_full_lifecycle`
- `test_totp_secret_is_encrypted`

### backend/tests/test_totp_policy.py

目的: 目的: TOTP の必須の方針（管理者のみ・全員）が、役割ごとに効き、全員の場合は登録まで REST と WebSocket を止めること。 評価: 管理者と従来の方針は役割の範囲で効く。全員の方針は登録が済むまで REST・WebSocket を止める。 対象: feature:auth-access, file:backend/app/auth/policy.py

- `test_all_users_policy_blocks_rest_and_websocket_until_enrollment`
- `test_administrator_and_legacy_policies_are_role_scoped`

### backend/tests/test_translate_queue.py

目的: 目的: 資料の全文の翻訳キュー（knowledge/translate_queue.py・translate_router.py）の試験。LLM は全部模擬。 守ること: - 塊ごとに保存して完了まで進む。原文（body）は一切変わらない。進み具合（塊の数・済んだ数・見込み）が返る。 - 一時停止→再開は済んだ塊から続く（訳した塊を訳し直さない）。サーバーの再起動（メモリを捨てる）後、実行中だった物は自動で続きから。 - 停止しても済んだ訳は残る。待ちの並び（優先度・上へ・先頭へ）が実行の順になる。 - 対話が LLM を使っている間は待避（理由つき）、終わって idle_seconds 空いたら自動で戻る。 - 購入した規格など AI に入力できない資料（local_llm=False・prohibited）は入れる前に日本語の理由で断る（API は 422）。 - 再翻訳: 全部も指定の塊だけも。モデルを変えられ、前の訳は prev に 1 世代だけ残る。 根拠: 2026-12-04 利用者「図書や規格の英語文は原文を残しておくが、訳文の生成もしてほしい。時間がかかるなら、サーバー側へキュー。 中断・再開・停止・再翻訳・LLM 利用時の一時待避も」。扱いは判定シート（meta.policy）どおり。

- `test_runs_to_completion_keeps_original_and_reports_progress`
- `test_pause_resumes_from_finished_chunks`
- `test_stop_keeps_finished_translations`
- `test_restart_resumes_running_items_automatically`
- `test_order_priority_and_move`
- `test_yields_while_others_use_llm_then_returns_after_idle`
- `test_prohibited_documents_are_refused_in_japanese`
- `test_retranslate_all_or_selected_with_model_change_keeps_one_previous_generation`
- `test_api_refuses_prohibited_and_lists`

### backend/tests/test_two_column.py

目的: 2 段組みの PDF で、左右の段が 1 行につながらず、左の段 → 右の段の読み順になること。 目的（利用者 2026-12-04「軽量な原本で、2 段組みの PDF の左右の段が 1 行につながる・小さな大文字が割れる・(cid:N) が出る・ 単語の間の空白が消える」）: - 配置の抽出（docextract）: 左の段の行と右の段の同じ高さの行が 1 つの塊・1 行にならず、左の段の塊がすべて先・右の段が後。 再構成の HTML（layout・flow の両方）も同じ順で、1 つの要素に左右の文が混ざらない。 - 文字の読み取り（pdf_ingest。検索の断片の元）: `pdftotext -layout` は左右の段を 1 行に並べるので、2 段組みのページだけ 読み順の抽出へ替える。1 段組み・表のページは今までどおり（-layout）。 - clean_words: `(cid:N)` を出さない・頭文字だけ大きい小さな大文字（D EFINITION）を 1 語へ戻す・同じ大きさの単語は結合しない。 溝は実物の本に近い狭さ（約 10pt。旧実装は 26pt 未満の空きを同じ行とみなした）にしてある。 根拠: 公開文書に 2 段組みの PDF が手元に無いため、試験の中で 2 段組みの PDF を組み立てる（権利の問題が無い）。

- `test_layout_blocks_do_not_join_left_and_right_columns`
- `test_rebuild_html_in_both_modes_keeps_columns_apart`
- `test_text_stage_reads_two_column_page_in_reading_order`
- `test_single_column_page_is_not_treated_as_two_columns`
- `test_clean_words_drops_cid_and_merges_small_caps_only`

### backend/tests/test_ui_check.py

目的: 画面の機械検査の道具 control_deck.ui_check（LLM を使わない台本）。 目的: - 入力の守り: 手元（localhost / 127.0.0.1 / [::1]）以外・ControlDeck 本体のポート・認証情報つき URL・範囲外の幅を断ること。 ページが出す外への要求は route で遮ること。 - 検査の各項目（横スクロール・はみ出し・小さい押せる要素・切れた文字・重なり・console・失敗した要求・alt・ダークのコントラスト）が、 わざと壊した見本（fixtures/ui_check/bad.html）で見つかり、問題のない見本（good.html）では 1 件も出ない（取りこぼしと誤検知）。 - 親の LLM へ返す本文が短いこと（上位 5 件・数行）。報告（kind ui_verify）の形に合い、画面写真が取り込まれること。 - 道具の出し分け（設定で切れる）。旧 ui-verifier の廃止（子の定義・設定・Playwright MCP の配線が残っていないこと・旧設定の値が残っても壊れないこと）。 根拠: 2026-12-20 利用者「UI verifier はめちゃ時間がかかっている・スクショだけだとツールで取れそう」。本番の ui-verifier は 93 分以上終わらなかった （1 手ごとに会話全体を読み直す）。測定は ~/ControlDeck-評価/ui-check-20261220/。 対象: file:backend/app/integrations/opencode/ui_check.py, file:backend/app/addons/agent_mcp.py, file:backend/app/integrations/opencode/provider.py

- `test_urls_outside_loopback_or_controldeck_are_refused`
- `test_loopback_dev_servers_pass`
- `test_plan_defaults_and_limits`
- `test_router_aborts_external_requests_and_the_controldeck_port`
- `test_every_planted_problem_is_found_in_the_bad_page`
- `test_correct_ellipsis_big_buttons_inline_links_and_alt_are_not_flagged`
- `test_screenshots_are_written_with_width_and_theme_in_the_name`
- `test_unreachable_page_is_partial_not_a_false_pass`
- `test_wait_for_missing_selector_is_reported_as_unverified`
- `test_multiple_pages_get_page_prefixed_screenshots`
- `test_text_returned_to_the_parent_is_short_and_the_report_has_everything`
- `test_aggregate_merges_same_problem_across_widths_and_ranks_by_severity`
- `test_tool_is_listed_only_when_enabled_and_chrome_exists`
- `test_call_with_an_external_url_is_422_before_any_browser_starts`
- `test_call_saves_a_report_and_audits`
- `test_steps_reach_a_state_before_the_checks_and_failed_steps_are_unverified`
- `test_bad_steps_are_refused`
- `test_a_shell_that_clips_x_does_not_hide_the_overflow_and_is_not_reported_itself` — 目的: アプリ全体の殻（#root の overflow-x: clip）に切られて見えなくなった固定幅の要素を、はみ出しとして出し、
- `test_box_blocked_ports_cover_the_controldeck_port_and_the_relay_range`
- `test_box_argv_runs_in_the_pod_and_mounts_only_the_script_playwright_and_the_shots`
- `test_pod_detection_for_assistant_and_sandbox_boxes_and_the_host_fallback`
- `test_a_box_conversation_is_checked_inside_its_pod_and_the_host_one_on_the_host`
- `test_the_box_allowlist_carries_ui_check`
- `test_real_pod_reaches_a_server_only_the_pod_can_see_and_blocks_everything_else` — 実際の pod: pod の中だけで待つ開発サーバー（ホストからは届かない）を検査でき、ページが出す外・本体・中継への要求は遮られる。

### backend/tests/test_unified_search.py

目的: 資料の串刺し検索エンジン（knowledge/unified_search・search_index・GET /api/v1/search）。 目的（根拠: 2026-12-02 利用者「資料の串刺し検索エンジンを強化」「揺らぎ・請求項・高速化」。評価は ~/ControlDeck-評価/2026-12-02-串刺し検索エンジンの評価.md）: - 番号の完全一致（表記ゆれ）が最上位に来ること。 - 守る資料（非公開の特許・規格・confidential）が手元の上位か範囲にあるとき Noesis へ問わないこと／公開だけなら問うこと。 - 種類の偏り（ニュースが件数で上を占める）を防ぐこと。 - 訳が予算内に返らないときは使わず、返った訳は覚えること。 - 古い入口（POST /knowledge/find）が同じ結果を返すこと。 - 表記ゆれ（長音・半角全角・ひらがな）・打ち間違い・請求項ごとの当たり（番号つき）・"句"・-除外。 - cloud（MCP）では守る資料・機密を返さないこと。

- `test_number_variants_rank_first`
- `test_folding_and_typos_and_claim_numbers`
- `test_noesis_query_is_decided_by_the_gate_table_not_by_the_search_words` — Noesis へ問うかは、関所の表（access_rules.json の purposes.noesis_query）で決まる。既定は全部 allow
- `test_cloud_consumer_never_gets_protected_or_confidential`
- `test_types_are_balanced_against_news`
- `test_slow_translation_is_skipped_then_remembered`
- `test_translation_adds_english_terms`
- `test_search_entrance_returns_the_engine_result`
- `test_result_cache_is_dropped_when_data_changes`
- `test_search_keeps_one_hop_relations` — related=true は上位の文書から書誌の関係（引用する）を 1 段だけ足す（元の search_documents の 1 hop と同じ）。
- `test_conversation_notes_are_left_out_and_news_cues_help`
- `test_index_is_updated_after_intake_write_not_at_search_time`
- `test_slow_embedding_returns_words_first_then_remembers`
- `test_clean_translation_keeps_english_around_japanese_names` — 訳に日本語の固有名詞が混ざっても英語の語だけ使う（2026-12-03 評価: 捨てると英語の資料への橋が無くなる）。日本語だけなら使わない。
- `test_translated_terms_also_search_news` — 日本語の問いの英訳でニュースの索引も引く（日→英の橋）。訳が使えなければ引かない。
- `test_named_title_beats_articles_across_types` — 題名が問いと同じ候補（名指しの物・製品名）は、記事の合算に負けず上へ出る。部分一致（長い問いに題名が入るだけ）は加点しない。
- `test_later_pages_dig_deeper_than_the_first_30` — 目的: 30 件（POOL）で結果が止まらず、続きのページで残りが出ること。1 ページ目の深さ（POOL）は変えないこと。
- `test_search_api_reports_more_and_drops_superseded_on_request` — 目的: GET /api/v1/search が続きの有無（more）と Noesis に問うたかの状態（query.noesis）を返し、画面の指定（drop_superseded）で規格の旧版を除くこと。
- `test_purchased_book_does_not_stop_asking_noesis_but_secrets_still_do` — 目的: 購入した本（local_only）が結果にある・範囲にあるだけでは、家の Noesis へ問うのを止めない。秘密（非公開の特許・案件・規格）は今までどおり止める。
- `test_rerank_over_budget_keeps_running_in_the_background`
- `test_search_health_rates_and_diagnostic_warns_when_a_stage_keeps_missing`
- `test_tech_scope_picks_noesis_tech_docs_deeply_and_filters_kinds` — 目的: 画面の「技術」の分野（types=tech）が、Noesis の講座（ocw:）・ベンチマーク（simbench:）・参照の実装（simref:）だけを文書の行で深く取り、

### backend/tests/test_unit_provenance.py

目的: 目的: Maya-S・Radiance・Sly-Radiance（systemd の user unit で動く手元の LLM）でも、local_only の生成の証明が 取れ、しかもずれたら断ること。証明の強さは llama.cpp/Strata と違う（argv の照合ではなく、登録の設定とモデルのファイルの ダイジェスト・unit の cgroup の中のプロセス・ループバックの LISTEN）ので、revision_kind で区別する。 根拠: 2026-12-19 利用者「ControlDeck で使える LLM だとなんでも使えるように」。Strata 以外は証明の道が無く、local_only の要求が すべて断られていた。実行中の本番はこの時点で Strata だけなので、他のランタイムは偽の unit・プロセスで確かめる。 評価: 各ランタイムで通る・モデルのファイルが変われば断る・設定が変われば断る・unit が止まっていれば断る・ LISTEN が unit の外なら断る・起動後にファイルが変わっていれば断る。 対象: feature:llm-gateway, feature:models, file:backend/app/models_mgmt/unit_provenance.py

- `test_dispatch_and_proof_pass`
- `test_model_file_change_is_refused`
- `test_setting_change_is_refused`
- `test_stopped_unit_is_refused`
- `test_listener_outside_the_unit_is_refused`
- `test_listener_on_every_address_is_refused`
- `test_file_newer_than_the_unit_is_refused`
- `test_missing_model_files_cannot_be_attested`

### backend/tests/test_url_save.py

目的: 公開の URL のファイルを 1 つ保存する共通の関数と、それを使う所（ファイル画面・チャットの save_file・http.download・Knowledge の URL）。 目的: - 途中切れ・上限超過・取り消し・失敗のどれでも、書きかけも空のファイルも残さない。同じ名前があれば上書きしない。 - 名前は Content-Disposition（日本語の書き方も）→ URL → 種類の順に決め、フォルダの外へは出ない。 - 実行できる物と、ログイン画面などの HTML を、名前や種類の申告が何であっても保存しない。 - 相手が遅くても、いくつ並べても、会話などほかの Job とサーバーの応答を止めない（2026-12-26 の評価で見つけた）。URL の鍵を記録に残さない。 - ファイル画面の保存は、書き込みの権限と場所の検査を通り、取り消せて、他人の物は見えない。チャットの保存は会話の添付と同じ形で残る。 根拠: 2026-12-26 利用者「Webを読み取る機能も導入し、pdfなどのダウンロード機能も。禁止されているところでは規定OFFとして設定を変えられるようにして。」 対象: feature:web-egress, feature:files, feature:knowledge, api:POST /api/v1/files/url-saves, api:GET /api/v1/files/url-saves, api:POST /api/v1/files/url-saves/{job_id}/cancel, api:GET /api/v1/chat/conversations/{conv_id}/attachments/{attachment_id}, file:backend/app/web_collector/save.py, file:backend/app/files/url_save.py, file:backend/app/workflows/chat_tools.py 評価: 相手はこの PC の試験サーバーだけ（外へは出ない）。保存先のフォルダに残った物を、隠しファイルまで数える。

- `test_a_pdf_is_saved_and_a_second_one_gets_a_number` — 目的: 中身がそのまま保存され、同じ名前は上書きせず番号が付くこと。並べて保存しても、互いを壊さないこと。
- `test_a_failed_download_leaves_nothing` — 目的: どの失敗でも、書きかけも空のファイルも残らないこと。401・403・429 は回避せず、1 回で止まること。
- `test_cancelling_leaves_nothing` — 目的: 受け取っている途中で取り消しても、書きかけが残らないこと。
- `test_a_peer_that_drips_is_cut_off` — 目的: 0.1 秒ごとに 1 バイトだけ送り続ける相手（途切れないので、応答の待ち時間の上限には当たらない）を止め、何も残さないこと。
- `test_cancelling_during_a_disk_operation_leaves_nothing` — 目的: 開く・名前を決めて置く途中（別スレッド）で取り消しとすれ違っても、終わるのを待って戻し、物を残さないこと。
- `test_many_files_of_the_same_name_do_not_stop_the_server` — 目的: 同じ名前が 900 個あるフォルダでも、名前を探す間に event loop が止まらず、置き場所の確認は使う名前の 1 回だけであること。
- `test_the_server_keeps_answering_while_a_file_is_written` — 目的: 遅いディスクへ書いている間も、event loop が止まらないこと。評価: 書き込み 1 回に 0.2 秒かかるようにし、その間も 10ms の刻みが進む。
- `test_names_come_from_the_header_then_the_url_then_the_type` — 目的: 保存する名前の決め方（Content-Disposition → URL → 種類）と、中身に合う拡張子を付けること。フォルダの部分は落とすこと。
- `test_a_file_unpacked_on_the_way_is_named_for_what_it_is` — 目的: `.gz` のファイルを、サーバーが通信の圧縮（Content-Encoding: gzip）として送ると、受け取る途中で展開される。
- `test_long_and_shift_jis_names_are_usable` — 目的: 長い日本語の名前（1 つ 255 バイトの上限を超える）でも保存でき、Shift_JIS で書かれた古い名前も読めること。
- `test_programs_and_login_pages_are_not_saved` — 目的: 名前か中身のどちらかが実行できる物・HTML・分からない物なら、保存せずに理由を言うこと。
- `test_refused_sites_internal_addresses_and_confidential_chats` — 目的: robots.txt の関所（送られた先も）・内部のアドレス・秘密の会話の決まりが、保存でも同じであること。
- `test_keys_in_urls_do_not_reach_the_log` — 目的: 本体の記録の設定（INFO）で、取りに行った URL の query（鍵・署名）と user:pass@ が、転送先の分も失敗の分も記録に出ないこと。
- `test_the_download_node_keeps_the_old_file_when_it_fails` — 目的: 保存先のパスと上書き・種類を問わないことは今までどおりで、失敗したときに前のファイルを壊さず、書きかけも残さないこと。
- `test_saving_from_the_files_screen` — 目的: 開いているフォルダへ保存でき、進みと結果が一覧に出て、URL の鍵（query）が一覧にも監査にも残らないこと。
- `test_a_running_save_can_be_cancelled_and_leaves_nothing` — 目的: 受け取り中に進みが見え、取り消すと一覧から消え、フォルダに何も残らないこと。終わった物は取り消せないこと。
- `test_slow_saves_do_not_keep_a_conversation_waiting` — 目的: 遅い相手からの保存をいくつ頼んでも、動くのは 2 件までで、残りは共通の Job の枠を持たずに待ち、会話の Job がすぐ始まること。
- `test_slow_knowledge_urls_do_not_keep_a_conversation_waiting` — 目的: 少しずつ届く相手からの Knowledge の URL 取り込みと、ファイル画面の保存を一緒に頼んでも、共通の枠が 1 つ残り、会話の Job がすぐ始まること。
- `test_a_save_cut_by_a_restart_is_shown_until_it_is_closed` — 目的: 再起動で途切れ、続きも始められなかった保存が、一覧から黙って消えず「中断しました」と出て、閉じると消えること。
- `test_a_folder_swapped_while_receiving_is_not_followed` — 目的: 受け取っている間に、保存先のフォルダが許可の外へのリンクに替わったら、保存せず、外の場所を理由の文に出さないこと。
- `test_a_failure_shows_the_reason_and_how_to_change_it` — 目的: 断られたサイト・実行ファイル・内部のアドレスの理由が、そのまま画面で読める文になること（例外の名前を出さない）。
- `test_places_urls_and_people_that_are_not_allowed` — 目的: 許可の外のフォルダ・ファイルを指すパス・おかしな URL は、Job を作る前に断ること。書き込めない人は使えず、他人の保存は見えも止められもしないこと。
- `test_the_chat_tool_keeps_the_original_pdf` — 目的: PDF が原本のまま会話に残り、本人が原本を開けること（ほかの人・でたらめな ID は 404）。文字の文書も添付と同じ形で残ること。
- `test_text_is_registered_readable` — 目的: 応答の申告・先頭の印・中身から文字コードを決め、文字化けしたまま「保存しました」と言わないこと。
- `test_short_tables_without_a_declared_charset_are_told_apart` — 目的: 漢字だけの EUC-JP の表が、半角カナの並びに化けたまま「保存しました」にならず、Shift_JIS の半角カナの普通の文も壊さないこと。
- `test_text_that_cannot_be_read_or_kept_whole_is_said_so` — 目的: 読めない文字が多ければ保存を断り、上限で切ったら、切ったことと全体の長さを言うこと。半角カナの表は文字化けと取り違えない。
- `test_the_chat_tool_explains_what_it_cannot_save` — 目的: 断られた・扱えない種類・大きすぎる・壊れた PDF のどれも、理由の文としてモデルへ返り（例外で会話を止めない）、何も残さないこと。
- `test_the_chat_tool_is_offered_only_with_the_web_tools` — 目的: save_file が read_page と同じ条件の一覧に並び、同じ条件の枝でだけ動くこと（秘密の会話では渡さない）。
- `test_a_pdf_url_goes_to_the_pdf_ingestion_with_the_original` — 目的: Knowledge の URL 取り込みで、URL が PDF なら原本ごと既にある PDF の取り込みへ渡り、済めば一時の写しが消えること。
- `test_knowledge_credential_url_is_rejected_before_fetch`

### backend/tests/test_usage_placement.py

目的: 用途ごとの「どの機械で動かすか」の割り当て（models_mgmt/usage_placement.py）。 目的: (1) 用途ごとに候補の順番が変わる（local・prefer・only）。auto と割り当て無しは今の動きのまま (2) prefer は先頭の機械が使えなければ今の動き（この PC）へ、only は理由つきの 503（Retry-After）で、この PC へ落とさない (3) 鍵の会話・守る資料では外部の機械を使わない（prefer は飛ばす・only は 403） (4) 呼び手の名乗り（X-LLM-Usage・識別ヘッダ・addon id）から用途が決まり、addon:<id> → addon → other の順に引ける (5) 別名のモデル（ノード側の alias）へ読み替えて送る。node_only・手元だけのモデル（PR #1198）と食い違わない 根拠: 2026-12-21 利用者「推論 PC でも使えるが、作業によってはゲーム PC 側へ出すようにする」。モデル単位の node_only は全部か無しかだった。 対象: feature:ai-gateway, api:PUT /api/v1/models/usage-placement/{usage}, file:backend/app/models_mgmt/usage_placement.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/addon_runtime/ai.py 評価: test_inference_nodes と同じ模擬ノード。

- `test_unassigned_and_auto_keep_todays_order`
- `test_order_changes_per_usage`
- `test_prefer_falls_back_and_only_refuses_without_local`
- `test_confidential_never_reaches_external_machine`
- `test_model_alias_is_rewritten_for_the_node`
- `test_local_mode_respects_node_only_and_hand_only_models`
- `test_usage_names`
- `test_lookup_chain_addon_then_group_then_other`
- `test_validation_and_node_delete_resets`
- `test_addon_ai_prefer_goes_to_node_then_local_when_down`
- `test_embedding_role_reorders_without_rewriting_model`
- `test_chain_conditions_last_resort_and_log`
- `test_child_usage_inherits_parent_and_defaults_unchanged`
- `test_stale_ledger_value_blocks_conditional_candidate`
- `test_subagent_usage_follows_opencode_then_assistant`
- `test_machine_name_is_display_only_and_ledger_prefers_newer_card`
- `test_abort_posts_a_state_card_only`

### backend/tests/test_validation.py

目的: ワークフロー意味検証・品質スコアのテスト。

- `test_detects_dangling_reference`
- `test_allows_valid_references`
- `test_detects_missing_required`
- `test_detects_unreachable`
- `test_validates_error_routes_and_node_timeout`
- `test_validates_human_approval_and_merge_contracts`
- `test_quality_score_ranges`
- `test_generate_workflow_validator_includes_semantic`

### backend/tests/test_visual_review.py

目的: 画面の見た目の関門（app.maintenance.visual_review と dev-check の「画面の見た目」）。 目的: (1) モデルは「画像を読めるローカルのモデル」だけが選ばれ、cloud: や外部は選ばれず、無ければ未実施になる (2) モデルの答えを形で検め、読めない答えは失敗にする (3) dev-check の項目が、high で不合格・medium で注意・ 撮影なしで不合格・frontend を変えていなければ未実施・モデルが無ければ未実施になる。LLM はモックで、外へは出ない。 根拠: 2026-11-22 利用者の依頼。OpenCode（GLM は画像を読めない）が作った画面を、Claude が目で見なくても 仕組みで確かめる。画面の撮影には未公開の内容が写りうるので外部のモデルへ送ってはならない。

- `test_pick_model_only_local_vision_and_never_cloud`
- `test_review_skips_without_vision_model`
- `test_review_sends_max_four_images_per_call_with_confidential_mark`
- `test_prepare_images_skips_too_large_and_non_png`
- `test_parse_answer_rejects_malformed`
- `test_parse_answer_accepts_fenced_and_thinking`
- `test_review_unreadable_answer_is_failure`
- `test_check_visual_not_run_for_backend_only_change`
- `test_check_visual_fails_without_screenshots`
- `test_check_visual_high_fails_medium_warns`
- `test_check_visual_no_model_is_skipped_not_failed`
- `test_check_visual_skip_option_and_error`
- `test_review_switches_to_the_next_vision_model_when_the_first_refuses_images`
- `test_review_skips_with_a_clear_message_when_no_model_reads_images`
- `test_other_gateway_errors_still_fail_instead_of_switching`
- `test_require_local_only_model_refuses_cloud_auto_and_empty` — 目的: 撮影を送る直前の最後の検査（local_only）が、cloud:・auto・空のモデルを断り、ローカルの名前は通す。

### backend/tests/test_visual_review_in_box.py

目的: 開発の作業場（箱）の中から、画面の見た目の検査が中継を通って流れること。 目的: 箱の中では本番のゲートウェイへ届かないので、箱の環境の OPENAI_BASE_URL（中継）を使う。ローカル LLM を借りない 作業場（中継が無い）では、不合格にせず未実施にする。明示の CONTROL_DECK_GATEWAY_URL があればそれを優先する。 根拠: 2026-11-22、利用者として作業場から＋メニューの作り直しを頼んだ通しで、関門が「画面の見た目: ゲートウェイへ 届きません（Connection refused）」で不合格になり、画面を変えた作業を取り込めなかった。

- `test_box_uses_the_relay`
- `test_explicit_gateway_wins_and_host_ignores_openai_base_url`
- `test_box_without_the_llm_relay_is_skipped_not_failed`

### backend/tests/test_vram_margin.py

目的: Common headroom survives saves and reaches the native engine interfaces.

- `test_validation_and_rounding`
- `test_margin_save_does_not_stop_or_reconfigure_running_models`
- `test_assistant_settings_save_does_not_touch_runtimes` — 目的: Settings の「AI アシスタント」（名前・会話の圧縮・Deep Research）だけの保存では、ランタイムの選択の適用や
- `test_maya_native_flags_and_decreasing_margin` — Each Maya engine's own VRAM-reserve flag gets the common margin (Maya #1026), in the engine's own unit:
- `test_duplicate_flags_larger_reserve_and_invalid_values`
- `test_radiance_uses_common_minimum_without_changing_model_config`
- `test_llama_fit_margin_and_cpu_only`
- `test_strata_reserve_flag_for_each_engine`
- `test_llama_fixed_layers_fail_instead_of_silently_ignoring_margin`
- `test_llama_persisted_boot_units_receive_margin_without_restart`
- `test_same_displayed_default_in_legacy_policy_refreshes_units`
- `test_maya_duplicate_original_reserves_and_native_edits_are_preserved`
- `test_maya_ik2_has_no_reserve_flag_and_ling_uses_gib` — Inkling 2（maya-ik2）のエンジンには VRAM の余白の設定が無く（Maya の set_vram_reserve が None を返す）、
- `test_deepseek_slot_keep_is_not_forced_until_measured` — MAYA_DS4_SLOT_KEEP（会話を取っておく）は、本番で RAM・ディスク・読み直しの時間を測るまで既定で入れない（測ってから入れる決まり）。

### backend/tests/test_watchdog_liveness.py

目的: systemd watchdog は「プロセスが生きているか」を見る。 健全性の確認を既定の executor で回していたため、`asyncio.to_thread` を使う他の 処理（モデルの起動・停止、重みのハッシュ計算）で埋まると確認が順番待ちになり、 その間 ping が出せなかった。プロセスは生きているのに systemd から見ればハングで、 SIGABRT で落とされる。実測で 3 日に 68 回。落ちれば繋いでいる画面は切れ、走って いた生成も道連れになる。

- `test_the_health_check_does_not_share_the_default_executor` — 共有プールが埋まっても確認は動く。
- `test_a_slow_check_does_not_kill_the_process` — 確認が返らないだけで落とさない。この loop が動けている＝生きている。
- `test_an_unhealthy_answer_still_stops_the_ping` — 本当に駄目なときは従来どおり黙り、systemd の再起動へ委ねる。
- `test_the_loop_ticker_arms_a_c_level_dump` — GIL を握ったまま止まっても止まった場所が残る（2026-12-18 に 2 回、stack なしで落とされた）。
- `test_the_c_level_dump_is_disarmed_when_the_loop_ends` — 目的: loop が終わる時に、時限 dump を外す。

### backend/tests/test_web_browser.py

目的: Web 収集エンジン W2（ブラウザの安全）。 目的: - Chrome の全通信が中継（egress の検査）を通り、内部のアドレスへ**届かない**こと。 iframe・Worker・fetch・WebSocket・リダイレクト・IP リテラル・IPv6・DNS rebinding（内部が混ざる DNS）を実 Chrome で確かめる。 「内部」の代わりに 127.0.0.2（ローカルの試験サーバー。中継の外にあり、許可した公開の試験サーバー 127.0.0.1 とは別。 macOS のように 127.0.0.2 を使えない PC では ::1）を使い、 そこに**1 件も接続が来ない**ことを見る。公開の側（127.0.0.1）には届く（中継が動いている対照）。 - 中継そのもの（CONNECT・http 絶対 URI・認証・上限）が、既定の方針で内部（127.0.0.1・プライベート・リンクローカル・IPv6）を 403 で断ること。 - 使い捨てのプロファイル・Chrome のプロセスが残らないこと・秘密の会話では起動しないこと。 根拠: docs/research-web-collector.md §4、docs/PLAN-web-collector.md §7 W2。外へは出ない（相手はローカルの試験サーバーだけ）。

- `test_browser_never_reaches_internal_targets_from_iframe_worker_fetch_websocket_ipv6_and_rebinding`
- `test_redirect_to_an_internal_host_is_stopped`
- `test_stop_conditions_are_reported_not_bypassed`
- `test_profile_is_disposable_and_no_chrome_process_is_left`
- `test_confidential_conversation_never_starts_a_browser`
- `test_relay_refuses_internal_targets_with_the_default_policy`
- `test_relay_requires_authentication_and_refuses_plain_http_to_internal`
- `test_relay_stops_when_the_size_limit_is_exceeded`
- `test_loopback_is_not_bypassed_by_the_browser` — Chrome は既定でループバックを中継しない。`<-loopback>` で中継に通っているか（許可の無い 127.0.0.1 は断られる）。
- `test_memory_limit_kills_the_browser_and_cleans_up`
- `test_browser_does_not_hide_automation` — 目的: 自動操作であることをサイトから隠さない（--enable-automation を外さない・UA を詐称しない・AutomationControlled を消さない）。

### backend/tests/test_web_collector.py

目的: Web 収集エンジン W1（共通の取得・抽出・SSRF）。 目的: - 内部のアドレス（ループバック・プライベート・リンクローカル＝クラウドのメタデータ・CGNAT・IPv4 射影の IPv6）へ接続しないこと。 - DNS の答えに内部のアドレスが 1 つでも混ざれば拒むこと。リダイレクトの先も各段で検査すること。 - 接続は**検査した IP にそのまま**行うこと（検査の後で別に名前解決しない。DNS rebinding の対策）。Host は元の名前のまま。 - 失敗を status で区別すること（security_rejected / blocked / captcha / too_large / http_error）。 - 機能「Web 本文抽出」が無くても、見出し・段落・表の区切りを残して本文を取り出すこと（以前は 1 行に連結）。 - Deep Research の `_page_text` と Workflow の `web.scrape` が同じ安全な取得を使うこと。 根拠: docs/research-web-collector.md §1・§3、docs/PLAN-web-collector.md W1（2026-11-21 利用者「検索基盤の強化」）。 外部へは出ない（名前の解決は差し替え、相手はローカルの試験サーバー）。

- `test_internal_addresses_are_not_public`
- `test_dns_answers_mixing_an_internal_address_are_rejected`
- `test_collect_refuses_internal_targets_without_connecting`
- `test_connection_is_pinned_to_the_checked_address_and_keeps_the_host_name`
- `test_redirect_to_an_internal_host_is_checked_at_each_hop`
- `test_failures_are_classified`
- `test_fallback_extraction_keeps_headings_and_paragraphs`
- `test_japanese_legacy_encodings_are_decoded`
- `test_deep_research_and_workflow_scrape_share_the_guarded_fetch`
- `test_resiliparse_worker_extracts_markdown_in_a_separate_process` — 本物の resiliparse を専用 venv の子プロセスで動かす。表・見出しを Markdown で残し、メニュー・フッターを落とす。
- `test_knowledge_and_patent_url_import_use_the_body_not_the_whole_page` — ナレッジ・Patent の URL 取り込みと Workflow のページ解析（scrape_tools）も共通の安全な取得を使い、
- `test_bibliographic_meta_tags_are_kept_for_patents_and_papers` — Google Patents・論文のページは出願人・発明者・DOI を本文ではなく meta（DC.* / citation_*）に持つ。拾って本文の先頭に置く。
- `test_web_documents_are_split_by_headings_without_changing_the_collection` — Web から取り込む文書は見出しで分ける（2026-11-21 本番の評価で検索の当たり 19→23/26）。コレクションの設定は変えない。
- `test_a_hostile_page_does_not_hold_up_the_server` — 目的: 閉じていない印が何万個も並ぶページ 1 つで、サーバーの全体が止まらない。

### backend/tests/test_web_crawl.py

目的: Web 収集 W3（サイトの巡回: キュー・sitemap・RSS・robots・間隔・停止と再開・上限）。 目的: - 同じ origin の外・認証情報・許されないポート・フラグメントを候補に入れないこと。sitemap/RSS/Atom は DTD・ENTITY を拒むこと。 - キュー（重複・深さ・件数の上限・取り消し）が SQLite に残り、再起動（別のインスタンス）・電源断（running のまま）の後に続きから進むこと。 - robots.txt の禁止・Crawl-delay・間隔（ドメインごと）を守ること。429/Retry-After・CAPTCHA は回避せず止め、再開の時刻を残すこと。 - 上限（ページ数・深さ・要求数・容量・時間）を、再開をまたいで守ること。 - 通信は egress（関所）だけ。秘密の会話では robots.txt の取得の前にも止まること。 根拠: docs/PLAN-web-collector.md §5・§7（W3）、2026-12-02 利用者「Web 収集 W3（巡回: キュー・sitemap・RSS・停止と再開）」。 外のサイトへは出ない（手元の模擬の HTTP サーバーと httpx.MockTransport。名前の解決は差し替え）。

- `test_crawl_discovery_stays_same_origin_and_rejects_dtd`
- `test_queue_persists_dedups_limits_depth_and_recovers_after_crash`
- `test_pause_blocked_until_refuses_resume`
- `test_retry_after_seconds`
- `test_transport_checks_robots_every_redirect_and_stops_on_429`
- `test_transport_never_connects_in_confidential_scope`
- `test_crawl_runs_sitemap_rss_robots_depth_and_interval`
- `test_crawl_respects_max_pages`
- `test_crawl_stop_via_job_flag_keeps_state_and_resume_continues`
- `test_crawl_cancel_via_job_marks_queue_cancelled`
- `test_crawl_pauses_on_429_and_records_retry_time`
- `test_crawl_stops_after_repeated_403`
- `test_crawl_budget_limits_persist_across_resume`
- `test_crawl_runner_is_single_per_crawl`
- `test_crawl_api_start_list_pages_cancel` — API は認証・権限つき。始める入口は同一 origin の http(s) だけ。Job は作らず（実行は上の試験）に入口の検査だけを見る。
- `test_crawl_api_really_creates_the_job` — 目的: 「巡回を始める」「再開」で Job が本当に作られること。

### backend/tests/test_web_crawl_collect.py

目的: サイトの巡回: 断っているサイトの扱い・範囲・PDF・くり返し・Knowledge へ入れるまで。 目的: - 機械での取得を断っているサイト・ページ（robots.txt・noindex）は、既定で 1 ページも残さないこと。サイトごとに許したときだけ、 10 秒以上の間隔で集めること。許しても、403・ロボット確認・ログインは回避しないこと。 - 「この場所の下だけ」の範囲・画像などの除外・リンクされた PDF・入口の www/https への転送・同じ中身の重複を正しく扱うこと。 - もう一度集めたとき、変わっていないページは 304 で済ませ、新しい・変わった・無くなったを見分けること。くり返しの時刻で始まること。 - 集めた物がいつもの取り込みの入口から Knowledge に入り、同じ URL は置き換わること。 - 設定を変えられるのは設定の権限を持つ人だけで、監査に残り、AI の道具からは触れないこと。 根拠: 2026-12-26 利用者「Webからのデータ取得機能の強化(bot禁止されているページは規定設定が巡回OFFとし、設定を変更できるようにして)」、 docs/PLAN-knowledge-patent-refresh.md §4。 対象: app/web_collector/{crawl,crawl_http,crawl_run,router,site_policy}.py。外へは出ない（手元の模擬サイト）。

- `test_refusing_site_collects_nothing_by_default_and_only_after_the_setting`
- `test_technical_refusals_stop_even_when_the_site_is_allowed`
- `test_a_recaptcha_script_on_an_ordinary_page_is_not_a_robot_check` — 問い合わせ欄の reCAPTCHA の部品があるだけのページで、巡回全体を止めない（前の版は「captcha」の字だけで止めていた）。
- `test_noindex_page_is_not_kept_but_its_links_are_followed`
- `test_scope_path_is_the_place_and_below`
- `test_discovery_drops_assets_and_tracking_queries`
- `test_linked_pdf_is_kept_as_a_file_with_the_link_text_as_title`
- `test_same_body_under_another_url_and_redirects_are_kept_once`
- `test_root_that_moved_to_https_or_www_is_followed_but_another_site_is_not`
- `test_second_run_asks_only_what_changed`
- `test_next_run_checks_old_pages_and_keeps_room_for_new_ones` — 上限まで集めた巡回の次の回: 入口は枠を余分に使わず、枠が広いときは 1/5 を新しいページに空け、残りは長く確かめていないものから。
- `test_repeat_runs_when_due_and_not_when_stopped_by_hand`
- `test_diagnostic_tells_overdue_and_stopped_repeats` — 診断「Web から集める」: 時刻を過ぎても始まらないくり返しと、サイトに止められたままの物を警告にする。1 回だけの巡回は数えるだけ。
- `test_old_database_gets_the_new_columns` — 前の版の DB（列が少ない）を開いても、記録が残って読めること。
- `test_collected_pages_go_into_knowledge_once_per_url` — 入口は 1 つ（intake）。同じ URL は置き換わり、変わっていない物は入れ直さない。PDF は PDF の読み取りへ渡す。
- `test_api_refuses_before_starting_and_only_managers_change_the_setting`
- `test_site_setting_needs_the_settings_permission_and_is_not_an_ai_tool`
- `test_single_url_import_also_respects_the_refusal` — URL を 1 つ入れる口（Knowledge・Patent）も、断っているサイトは既定で止め、設定を変える道の分かる 409 を返す。
- `test_patent_literature_reads_a_pdf_url_with_the_pdf_reader` — 目的: 特許文献の URL が PDF なら、文字だけを抜かずに原本を取り、Knowledge と同じ PDF の読み取り（図・表・ページの画像）へ渡すこと。

### backend/tests/test_web_data_api.py

目的: 公開データ API の直接利用（data_api）。 目的: - URL の形で GitHub（repo・blob・issue・PR）・OpenAlex（works・authors）・e-Gov 法令検索だけを判定し、それ以外は対象にしないこと。 - 固定の応答の見本から本文へ変換できること（README・issue のコメントの上位と件数の上限・Wikipedia の見出しと脚注の除去・ OpenAlex の抄録の再構成・arXiv の Atom）。 - 上限（コメント件数・応答の大きさ）、失敗の扱い（403/429 は止めて理由を返し HTML へ戻らない／404 は HTML へ戻る／ 内部アドレスは止める／XML の宣言は読まない）。 - `fetch.collect` が前段で data_api を使い（fetch_method="data_api"）、`data_api=False` や対象外の URL では使わないこと。 根拠: docs/HANDOFF-web-collector.md「W2 で最初にやること」（GitHub README の見出し・OpenAlex の 403・Wikipedia REST）。外へは通信しない。

- `test_match_supported`
- `test_match_rejects_others`
- `test_github_repo_readme_keeps_headings_and_meta`
- `test_github_issue_comments_are_top_and_capped`
- `test_github_blob_binary_and_truncation`
- `test_rate_limit_and_not_found_are_distinguished`
- `test_openalex_work_rebuilds_abstract`
- `test_openalex_author_survives_works_failure_but_stops_on_429`
- `test_http_get_rejects_internal_address_and_foreign_redirect`
- `test_law_text_comes_from_the_official_api` — 目的: e-Gov 法令検索のページを、公式の法令 API から条文の Markdown にすること。
- `test_collect_uses_data_api_before_html`
- `test_collect_stops_on_blocked_and_never_falls_back`

### backend/tests/test_web_fetch_limits.py

目的: 1 ページの取得の締め切り・つながらない IP・本文の抽出・PDF・ロボット確認の判定。 目的: - `collect(timeout=…)` が、リダイレクト・PDF・ブラウザを含む 1 ページ全体の締め切りとして働くこと。 - つながらない IP があっても待たず、しかも**検査済みの IP だけ**へつなぎ、使わない接続を必ず閉じること。 - 本文の行を落とさないこと。普通のページをロボット確認と誤らず、確認のページを本文として通さないこと。 - 壊れた・暗号化された・長い PDF で落ちず、元の道へ戻ること。解析の子プロセスを残さないこと。 根拠: 2026-12-25 の実測（docs/PLAN-web-collector.md §8）。3 秒の設定で 12 秒かかる・本文が 20 字になる・確認のページを本文として 通す・PDF 14 件で 8 秒、のそれぞれを直した。 対象: file:backend/app/web_collector/fetch.py, file:backend/app/web_collector/egress.py, file:backend/app/web_collector/extract.py, file:backend/app/web_collector/worker.py 評価: 外へは出ない（相手はローカルの試験サーバーか、差し替えた接続）。時間は、決めた締め切りから大きく外れないこと（混んだ機械でも落ちない幅）で見る。

- `test_a_dead_address_does_not_hold_up_the_connection` — 目的: 応答しない IP が先頭にあっても、少し後に次を試して、そちらを使うこと。
- `test_connections_that_are_not_used_are_closed` — 目的: 競争に負けた接続と、つながった直後に呼び出し側が取り消した接続を残さないこと。
- `test_only_checked_addresses_are_raced` — 目的: 並べて試すようにしても、内部アドレスの遮断・DNS の差し替え対策・秘密の会話の停止を弱めないこと。
- `test_the_timeout_covers_the_whole_page` — 目的: 少しずつ届くページ・リダイレクトの連続・読むのに長くかかる PDF のどれでも、timeout 秒で返ること。
- `test_a_late_browser_returns_the_static_page` — 目的: ブラウザの描画が締め切りに間に合わなくても、もう取れている静的な結果を捨てず、Chrome の片付けも待たないこと。
- `test_waiting_for_our_own_turn_does_not_use_up_the_timeout` — 目的: Google Patents を 10 秒おきに取る順番待ちで、後ろのページが時間切れにならないこと。
- `test_a_cancelled_reading_leaves_no_child_process` — 目的: 締め切りで取り消された解析の子プロセスを、裏で動かし続けないこと（次のページが待たされ、CPU も使い続ける）。
- `test_the_body_is_not_lost` — 目的: 本文が form・header の中にあるページ、XML 宣言の付いたページ、古い書き方の表・コードで、本文を落とさないこと。
- `test_page_frames_are_still_removed` — 目的: 本文を落とさないようにしても、本文が十分あるページのヘッダー・メニューの行は混ぜないこと。
- `test_lost_paragraphs_are_put_back_in_place` — 目的: resiliparse の「本文だけ」が落とした文章の塊を、元の位置に戻し、リンクの一覧は戻さないこと。
- `test_list_pages_are_told_from_articles` — 目的: 記事の一覧・サイトの入口（文字の大半がリンク）を「本文だけ」に絞らず、見出しの一覧を残すこと。
- `test_dates_come_from_what_the_page_says` — 目的: 日付を、ページが名乗る場所だけから決まりで取り、決まらないときは付けないこと（推し量った日付は、無いより悪い）。
- `test_an_old_feature_environment_is_not_used` — 目的: 前の版（Trafilatura）で導入した専用 venv が残っていても、resiliparse が無ければ使わず、本体の Python で読めること。
- `test_robot_checks_are_told_from_ordinary_pages` — 目的: 部品の名前だけで普通のページを捨てず、確認のページは本文として通さないこと（どちらも回避はしない）。
- `test_web_pdf_stops_at_the_limits` — 目的: 長い PDF でも、文字かページの上限で止まること。評価: 上限より後ろのページが無い。
- `test_unreadable_pdfs_do_not_break_the_page` — 目的: 読めない PDF で例外を出さず、元の道（pdf_ingest）も試してから「読めない」と返すこと。その後の PDF は読めること。
- `test_the_old_reader_is_used_when_the_new_one_fails_or_for_imports` — 目的: 新しい読みが失敗したら pdf_ingest で読み直すこと。知識への取り込み（表の桁をそろえる）は、はじめから pdf_ingest を使うこと。

### backend/tests/test_web_push.py

目的: Web Push（端末への通知）。 目的: - 暗号化（RFC 8291 aes128gcm）が規格の例と 1 バイト違わず一致し、受け手の鍵で復号できる。 - VAPID（RFC 8292）の JWT が公開鍵で検証でき、aud は push service の origin、sub は https。 - 端末が渡す endpoint は既知の push service だけ受ける（内側の URL へ POST させない）。 - 404・410 の端末は消す。届いたら最後に届いた時刻を残す。endpoint は一覧に出さない。 - Project Run が終わったら起動した人へ送る。取り消しでは送らない。同じ終わりは 1 回だけ。 - 通知チャンネル push は、監視を見られる人（system.view）の端末へ送る。 - VAPID の JWT は 1 時間以上使い回す（Apple の文書の求め）。Urgency は high（すぐ届ける）。 - 端末の Service Worker が受け取ったと返すと記録し、画面で「届いたか」を確かめられる （2026-11-21 利用者「通知が届いていない気がする」。Apple は 201 を返していて、サーバーからは区別できなかった）。 根拠: 2026-11-21 利用者の依頼（通知の片方向を塞ぐ）。本番は通知先が 0 件で、自動更新にも気づけなかった。

- `test_encryption_matches_rfc8291_example`
- `test_encryption_round_trips_with_a_fresh_receiver`
- `test_vapid_token_verifies_with_the_public_key`
- `test_vapid_token_is_reused_for_an_hour_or_more` — Apple は JWT を 1 時間に 1 回より頻繁に作り直さないよう求める。期限の 1 時間前までは使い回す。
- `test_only_known_push_services_are_accepted`
- `test_subscription_api_rejects_internal_endpoints_and_hides_secrets`
- `test_send_removes_gone_devices_and_records_success`
- `test_send_refuses_offsite_urls_in_payload`
- `test_finished_run_notifies_its_starter_once_and_not_on_cancel`
- `test_push_channel_sends_to_monitoring_viewers`
- `test_push_channel_needs_no_url`

### backend/tests/test_web_robots.py

目的: 機械で取ってよいかの判定（web_collector/robots）と、サイトごとの設定（site_policy）。 目的: - robots.txt を RFC 9309 のとおりに読むこと（同じ名前のグループの合算・最長一致・同じ長さは Allow・%エンコード・4xx/5xx）。 - robots.txt のほかの断りの印（Content-Signal の ai-input=no・X-Robots-Tag・meta robots）も断りとして扱うこと。 - 断られたサイトは既定で取らず、巡回はサイトごとの設定（allow / deny）でだけ変わること。 - 設定が 2 つあるとき（サイトごと・全体の read_disallowed）の効く順: サイトごとが先。全体の設定は 1 ページずつの読み取りと保存だけに効くこと。 根拠: 2026-12-26 利用者「bot禁止されているページは規定設定が巡回OFFとし、設定を変更できるようにして」。RFC 9309 §2.2、 https://blog.cloudflare.com/content-signals-policy/、Google の robots meta の説明。前の版は同じ名前のグループの 2 つ目を読まず、 後ろに書かれた禁止を見落としていた。 対象: file:backend/app/web_collector/robots.py, file:backend/app/web_collector/site_policy.py 評価: 外へは出ない（出口の egress.guarded_client を模擬の応答に差し替え、届いた要求を数える）。

- `test_rules_follow_rfc9309`
- `test_delay_rate_and_sitemaps`
- `test_unsupported_crawl_timing_is_not_unrestricted`
- `test_crawl_timing_uses_selected_groups_and_site_mode_only`
- `test_wildcards_do_not_get_slow` — 相手の書いた規則で遅くならない（正規表現なら指数・多項式に遅くなる形）。
- `test_missing_robots_allows_but_unreadable_does_not`
- `test_ai_input_no_and_too_long_delay_are_refusals`
- `test_site_setting_changes_only_that_site`
- `test_reading_one_page_follows_the_site_setting_first_then_the_common_one` — 目的: 1 ページの読み取り・保存は、サイトごとの設定 → 全体の設定 → robots.txt の順に決まり、巡回は全体の設定では変わらないこと。
- `test_permission_never_opens_internal_addresses_or_confidential_chats` — 目的: サイトを許しても、内部のアドレスと秘密の会話の決まりは変わらないこと。
- `test_bad_host_names_are_rejected`
- `test_robots_is_read_once_per_site`
- `test_page_marks`

### backend/tests/test_web_robots_setting.py

目的: 機械での読み取りを断っているサイト（robots.txt）の関所と、その設定（既定 切）。 目的: - 既定では、断っているページを読まない・保存しない・ブラウザで開かない。設定を入にすれば読む。どの道も同じ関所（robots.check）を通る。 - 設定を入にしても、403・429・ログイン・ロボット確認・内部のアドレス・秘密の会話の決まりは何も変わらない。 - 断ったときは「資料が無い」ではなく、断られたことと、設定で変えられることが伝わる。 - 確かめるのは速く・少なく（同じサイトへは 1 回・確かめられなかったことは短い間だけ覚える）。 - 断っているページは、書き方を変えた URL・リダイレクト・JavaScript の移動・iframe・ニュースの画像探しからも読まない（2026-12-26 の評価で見つけた抜け道）。 根拠: 2026-12-26 利用者「Webを読み取る機能も導入し、pdfなどのダウンロード機能も。禁止されているところでは規定OFFとして設定を変えられるようにして。」 対象: feature:web-egress, api:GET /api/v1/web-collector/settings, api:PUT /api/v1/web-collector/settings, file:backend/app/web_collector/robots.py, file:backend/app/web_collector/fetch.py, file:backend/app/web_collector/browser.py, file:backend/app/news/images.py, file:backend/app/workflows/research_tools.py 評価: 相手はこの PC の試験サーバーだけ（外へは出ない）。サーバーに届いた要求の記録で、読んでいないことを見る。

- `test_a_refused_page_is_not_read_until_the_setting_is_on` — 目的: 既定では要求も送らず、設定を入にすれば同じページが読めること。評価: サーバーに届いた要求と status。
- `test_every_redirect_step_is_checked` — 目的: 許されたページから、断っているページ（同じサイト・別のサイト）へ送られても、送られた先は読まないこと。
- `test_the_setting_does_not_open_logins_refusals_or_robot_checks` — 目的: 設定を入にしても、ログイン・403・429・ロボット確認は今までどおり止まること。
- `test_the_setting_does_not_open_internal_addresses_or_confidential_chats` — 目的: 設定を入にしても、内部のアドレスへは行かず、秘密の会話は通信ゼロ（robots.txt も見に行かない）であること。
- `test_a_confidential_chat_does_not_use_what_was_already_checked` — 目的: ほかの会話が確かめた結果を覚えていても、秘密の会話は先へ進まないこと。
- `test_one_question_per_site_even_when_many_pages_are_read_at_once` — 目的: 同じサイトを 30 ページ並べて読んでも、robots.txt を見に行くのは 1 回で、誰かが待つのをやめても残りは答えを受け取ること。
- `test_a_short_failure_is_forgotten_soon` — 目的: 確かめられないサイト（5xx）は読まないが、長く引きずらず、直れば読めること。4xx（robots.txt が無い）は制限なし。
- `test_a_busy_robots_txt_is_not_permission` — 目的: robots.txt が 429（しばらく待って）のとき、「制限なし」と読まず、確かめられないとして止まること。覚えるのは 1 分だけ。
- `test_a_site_that_is_down_is_not_called_refused` — 目的: サイトにつながらないだけのとき、「設定を入にすると読めます」と案内しないこと（入にしても読めない）。
- `test_a_bad_certificate_is_called_a_bad_certificate` — 目的: 証明書の失敗（自己署名・期限切れ）が、サイトが落ちているのと区別でき、検証を緩めて読まないこと。
- `test_urls_that_do_not_parse_are_refused_not_raised` — 目的: 形のおかしい URL（移動先も）で、例外のまま止まらないこと。
- `test_a_slow_robots_txt_does_not_hold_up_the_page` — 目的: robots.txt が返らないサイトで、ページの締め切りまで待たされないこと。
- `test_rules_are_matched_without_regular_expressions` — 目的: 日本語のパス・`*`・`$` を正しく比べ、相手の書いた規則で計算が爆発しないこと。
- `test_another_spelling_of_the_path_is_the_same_page` — 目的: 同じページを指す別の書き方（.. と .・書かなくてよい %XX）で、断っているページを読めないこと。評価: 要求を送っていない。
- `test_rules_are_read_the_way_sites_write_them` — 目的: 規則と path の %XX の書き方の違い・分かれた同じ名前の組・版つきの名指しで、断られていることを見落とさないこと。
- `test_five_redirects_of_robots_txt_are_followed` — 目的: robots.txt のリダイレクトを 5 段まで追い（Google と同じ）、その先は確かめられないとして進まないこと。
- `test_the_browser_node_and_the_page_node_stop_with_the_reason` — 目的: Workflow のブラウザ・スクレイピングも同じ関所で止まり、失敗の文に理由と設定の場所が出ること。ブラウザは起動もしない。
- `test_the_browser_never_asks_for_a_refused_page` — 目的: ブラウザの中のリダイレクト・JavaScript の移動・フォーム・iframe の先が断っているページなら、**取りに行く前に**止まること。
- `test_a_refused_screenshot_does_not_overwrite_the_old_file` — 目的: 画面写真を撮っている間・撮った後に「断っています」で失敗したら、同じ名前の前のファイルを上書きしないこと。
- `test_a_real_screenshot_is_written` — 目的: 本物の Chrome の画面写真が、名前に合う形で書かれること（メモリで受けてから書く形にした後も）。
- `test_a_page_the_browser_was_refused_is_reported_as_refused` — 目的: 描画の途中で関所が止めたページは、静的な取得の結果で代わりにせず、断られたとして返すこと。
- `test_the_news_picture_search_does_not_read_refused_articles` — 目的: ニュースの画像探し（記事の HTML を読む）も関所を通り、断っている記事（リダイレクトの先も）は読まず、画像なしのままにすること。
- `test_reddit_and_forums_go_through_the_same_gate_but_the_official_api_does_not` — 目的: Reddit・Discourse の画面の裏の入口は関所を通り、断られたら要求を送らずに理由を言うこと。公式の API は対象外。
- `test_the_read_page_tool_tells_the_model_it_was_refused_and_how_to_change_it` — 目的: チャットの read_page が、「資料が無い」ではなく、断られたことと設定で変えられることをモデルへ渡すこと。
- `test_research_reports_say_which_sites_refused` — 目的: 調査の「集めるときに失敗した…」の所で、断ったサイトと設定の場所が分かり、「資料が無い」と読めないこと。
- `test_the_setting_is_off_by_default_and_when_the_file_is_broken` — 目的: 無い・壊れている・true 以外の値は、すべて切として扱うこと（読めないときに外す側へ倒さない）。
- `test_only_settings_managers_can_change_it_and_it_is_audited` — 目的: 変えられるのは settings.manage だけで、誰がどちらにしたかが監査に残ること。あいまいな値は受けない。
- `test_an_operator_can_see_but_not_change_it` — 目的: Web を読む機能を使えるだけの人（operator）には、変えさせないこと。閲覧専用の人には見せもしない。

### backend/tests/test_wiki_dump.py

目的: jawiki のダンプから概念の辞書を作る変換（app/knowledge/wiki_dump.py）。 目的: - SQL ダンプは信頼しない入力として、INSERT の値だけを字句解析で読むこと（文字列の中の `'`・`\'`・`\n`・NULL・小数・1 行に複数の行・文の中の DROP TABLE を実行しない）。 形の合わない行は黙って読み落とさず ValueError にすること。CREATE TABLE の列に合わせること（categorylinks が linktarget 経由の形）。 - wikitext の素朴な除去（テンプレート・参照・リンク・ファイル行・強調）と、冒頭の定義 1〜2 文を取ること。言語表記のテンプレートは中身の語だけ残す。 - カテゴリの木は深さの上限・循環・ハブ・人物／組織の分類を守って記事を選び、分野の候補を深さ順に付けること。 - 辞書の行は別名（リダイレクト＋旧字体を新字体へ寄せた形）・QID・英語版の題・ライセンス・出典の URL・as_of を持ち、旧用語が別名と字体の寄せで正しい概念に当たること。 - push は 500 件ずつ・冪等な形で送り、--dry-run は送らず、宛先が無ければ本番へは送らないこと。 - multistream の範囲読みが、stream 境界で止まり、範囲の外のページを返さないこと。 評価: 合成の小さなダンプ・小さな表で、期待の行・件数・例外を確かめる（外へ通信しない）。 対象: file:backend/app/knowledge/wiki_dump.py 根拠: docs/PLAN-knowledge-atlas.md §14（2026-12-11 利用者「ダンプとって良い」）。ダンプは信頼しない入力（取得したデータは実行しない・自前の字句解析で読む）。

- `test_sql_values_parsed_not_executed`
- `test_sql_malformed_row_is_an_error_not_skipped`
- `test_wikitext_lead_and_definition`
- `test_select_depth_cycle_hub_and_person`
- `test_fold_and_legacy_lookup`
- `test_push_dry_run_batches_and_no_default_destination`
- `test_stream_pages_stops_at_range_end`

### backend/tests/test_work_box.py

目的: 仕事 1 つを箱の中で動かす部品（app/work の box・container・prepare・slots）と、この機械の姿（placement/machines.own）。 目的: ほかの機械に頼まれたコマンドを、使い捨ての写しの中だけで動かし、結果（記録・差分・集めた物）を安全に返す。支度は 1 回だけ作って使い回す。 評価: 本物の箱（Linux は podman、Mac は sandbox-exec）で、書けるのが写しだけ・外へつながらない・時間切れと取り消しで中のプロセスが残らない・ リンクで外の物を拾わない・箱の中で .git を書き換えても差分の取り出しが騙されない・支度は同時に来ても 1 回だけ作り、仕事が書いても覚えが変わらないこと。 箱を使えない所（箱の中で流す試験など）では、箱の要る試験だけを理由つきで飛ばす。部品の取得（npm・pip）はせず、偽の支度のコマンドで確かめる。 対象: file:backend/app/work/box.py file:backend/app/work/container.py file:backend/app/work/prepare.py file:backend/app/work/slots.py file:backend/app/placement/machines.py 根拠: docs/distributed-work.md の 2 節（2026-12-28、利用者「開発を Mac から分散して実行できるように」）。

- `test_the_box_writes_only_its_copy_and_reaches_nothing`
- `test_a_failing_command_is_failed_and_a_bare_source_works`
- `test_timeout_and_cancel_stop_everything_inside`
- `test_changes_are_taken_without_trusting_the_git_inside` — 箱の中で .git の設定・index・フックを書き換えても、こちらでは実行も参照もしない。支度の物は差分に入らない。
- `test_collect_never_follows_a_link_out`
- `test_supplies_are_made_once_and_never_changed_by_a_unit`
- `test_a_venv_made_as_a_supply_still_finds_its_own_place` — venv は中に自分の道を書く。別の写しへ見せても、入れた道具が（元の置き場でなく）その写しの中で動くこと。
- `test_a_supply_that_fails_or_makes_nothing_is_an_error`
- `test_packages_go_only_through_the_gate` — network: packages でも、箱からじかには出られない。関所は部品の配布元のほかを断り、仕事が終わると止まる。
- `test_the_machine_tells_what_it_has`
- `test_a_cancel_while_the_place_is_being_made_leaves_nothing` — 目的: 置き場を作っている一瞬に取り消されても、置き場と錠が残らないこと。
- `test_the_box_tool_gets_the_runtime_folder` — 評価: 常駐でない起動のされ方で XDG_RUNTIME_DIR が無くても、箱を起こす道具へは利用者の実行時の場所を渡す（在るときだけ。決めてあればそのまま）。
- `test_without_a_box_nothing_runs`
- `test_a_unit_for_another_machine_is_refused`
- `test_the_collect_pattern`
- `test_a_huge_log_keeps_its_head_and_its_end`
- `test_slots_count_cores_memory_and_load`
- `test_a_busy_machine_replaces_but_does_not_add` — load が cores を超えていても、終わった分は入れ替えられる（load は遅れて下がるので、減らす一方だと空いているのに止まる。
- `test_a_machine_that_just_finished_is_not_busy` — 目的: 前の仕事が終わったばかりの機械を、混んでいると見て外さないこと。評価: 1 分の load は高いままでも、使われている cores が少なければ空きと見る。
- `test_the_same_key_is_made_once_even_when_asked_together`
- `test_a_failure_is_told_to_everyone_who_waited`
- `test_old_supplies_go_first_and_used_ones_stay`
- `test_leftovers_of_a_dead_server_are_swept`
- `test_the_gate_for_packages_lists_only_where_packages_come_from`
- `test_a_protected_project_never_reaches_the_package_hosts` — 目的: 守る資料のプロジェクト（local_only）の仕事が、部品の配布元へも通信しないこと。
- `test_the_copy_and_the_supplies_go_to_the_chosen_external_drive` — 目的: 書き換えの多い箱の写しと支度が、選んである外付けへ行き、本体の SSD を減らさないこと。

### backend/tests/test_work_cli.py

目的: `./deck.sh work`（端末から、試験やコマンドを機械へ配る）と、プロジェクトの仕事の決まり（.controldeck/work.json）。 目的: 端末の利用者・Claude Code・Codex が、1 行で試験を配って動かし、終了コードと最後の行だけで良し悪しと原因が分かること。AONEXIS 自身の試験も、同じ決まりで配れること。 評価: 決まりのファイルの良い形・悪い形の表。CLI の main を、偽の箱と偽の貸す側（test_work_run の farm）で動かし、終了コード・出た行・記録を見る。本物の deck.sh は 1 回だけ通す。 対象: feature:distributed-work, file:backend/app/work/plan.py, file:backend/app/work/cli.py, file:.controldeck/work.json, file:deck.sh 根拠: 2026-12-28 利用者「MACから分散コンピュティング的に効率的に並行や単体など自由に切り替えて柔軟に実行できるようにしたい」。約束は docs/distributed-work.md の「支度」と「入口」。 同じ観点の試験は無い（./deck.sh test-catalog で確認。配る処理そのものは test_work_run）。

- `test_jobs_are_split_and_get_only_their_supplies` — 目的: split がファイルを過不足なく分け、仕事ごとに要る支度だけが付くこと。評価: 7 ファイルを 3 つずつ。空白の入った名前も 1 つの引数のまま。
- `test_files_for_another_machine_go_to_their_own_job` — 目的: 動かせる機械がちがうファイルを別の仕事へ分けても、どのファイルもちょうど 1 回動くこと。評価: without の相手が受け持つ 2 つだけが抜け、要る OS は別々。
- `test_a_wrong_file_says_where_it_is_wrong` — 書き間違いは、動かす前に、場所と理由を出して断る。
- `test_our_own_plan_covers_every_backend_test` — 目的: AONEXIS 自身の決まりで、backend の試験の全部が 1 回ずつ動き、frontend と route-verify も入っていること。支度の鍵は、部品の一覧のファイル。
- `test_run_prints_one_line_each_and_the_end_of_failures` — 目的: 仕事 1 つに 1 行、最後に落ちた物の終わりの行。全部通れば 0、落ちれば 1。評価: 通る物と落ちる物を、相手の機械で動かす。
- `test_a_command_after_two_dashes` — 目的: -- の後のコマンドを、呼んだフォルダと同じ場所で 1 つだけ動かすこと。引数の空白・記号は、そのまま 1 つの引数で届く。
- `test_wrong_requests_end_with_2` — 頼み方の誤りは、何も動かさずに理由を出して 2 で終わる。
- `test_machines_shows_what_each_can_do` — 目的: どの機械に何があり、使えない機械はなぜかが、1 台 1 行で分かること。
- `test_deck_sh_passes_the_calling_folder` — 目的: deck.sh は backend へ移ってから動くので、呼んだフォルダが別に渡ること。評価: git でないフォルダから本物の deck.sh を呼び、そのフォルダの名前で断られる。

### backend/tests/test_work_run.py

目的: コマンドの実行を機械へ配る、頼む側（作業場所を送る・枠の空いた機械が次を取る・落ちたらやり直す・止める・結果を受け取る）。 目的: 1 本の頼みで、この機械とほかの機械を一緒に使って早く終わり、どれかの機械が落ちても残りの機械で最後まで終わること。止めたら全部の機械で止まること。 評価: 約束（docs/distributed-work.md の「貸す側の口」）どおりに答える偽の貸す側（127.0.0.1 の HTTP。2 台まで）と、偽の箱（この機械の分）へ、本物の通信・git の束で頼む。 仕事の長さと答えはコマンドの文字で決める（"ok 0.1" = 0.1 秒で通る）。届いた要求・機械ごとの数・残った記録を見る。 対象: feature:distributed-work, file:backend/app/work/run.py, file:backend/app/work/remote.py, file:backend/app/work/source.py, file:backend/app/placement/machines.py 根拠: 2026-12-28 利用者「MACから分散コンピュティング的に効率的に並行や単体など自由に切り替えて柔軟に実行できるようにしたい」。 同じ観点の試験は無い（./deck.sh test-catalog で確認。貸す側と箱の中身は test_work_box などが見る）。

- `test_one_queue_and_the_faster_machine_takes_more` — 目的: 1 本の列から、枠の空いた機械が次を取ること。評価: 同じ枠の数（2 つずつ）で、仕事が 8 倍速く終わる機械が、少なくとも 1.5 倍多く取る（頼む・受け取る手間の分は縮む）。作業場所は 1 回だけ送る。
- `test_work_that_is_slow_here_waits_for_the_other_machine` — 目的: 並べたとき、この機械では遅い仕事を抱えて最後まで待たせないこと。
- `test_alone_on_this_machine_sends_nothing` — 目的: 「この機械だけ」と「自動で 1 台で足りる」ときは、ほかの機械へ何も送らないこと。評価: 仕事の口への要求が 0。対象: run.run。
- `test_the_second_time_only_the_difference_is_sent` — 目的: 同じプロジェクトの 2 回目は、足りない分だけを送ること。評価: 変えていなければ送らず、少し変えたら小さな束。相手が前の中身を失っていたら、全部を送り直す。
- `test_the_difference_is_accepted_by_the_real_receiver` — 目的: 差分だけの束（team_bundle.pack_change）を、受ける側の確かめ（accept）がそのまま入れられること。前の中身が無ければ断ること。
- `test_a_full_machine_is_asked_again_later` — 目的: 相手の枠が埋まっていたら、失敗にせず空くのを待つこと。評価: 姿では 4 枠、実際は 1 枠の相手で全部が通り、やり直しに数えない。対象: Full。
- `test_a_machine_that_stays_full_does_not_hold_the_work` — 評価: 前の記録では早い機械が手一杯のままなら、遅くても空いている機械が残りを動かす。
- `test_work_of_a_dead_machine_moves_to_another` — 目的: 途中で落ちた機械の仕事が、別の機械で 1 回だけやり直され、全部終わること。評価: 3 つ目を受けた所で落とす。全部通り、落ちた機械は理由つきで外れる。
- `test_a_standby_machine_steps_in` — 目的: 1 台で動かしていて落ちたとき、自動なら控えの機械が代わり、手で 1 台に決めていたら、ほかへ回さず理由を返すこと。
- `test_only_failures_of_the_machine_are_retried` — コマンドが失敗しただけ・時間切れなら 1 回で終わり、機械の側の失敗だけが別の機械で 1 回やり直される。
- `test_protected_work_never_goes_out_for_parts` — 目的: 守る資料の仕事では、この機械で動かす分も部品の配布元へ通信しないこと。支度を前に作ってある機械があれば、そこで動くこと。
- `test_a_broken_supply_only_stops_the_work_that_needs_it` — 目的: 支度を作れない機械でも、その支度の要らない仕事は続けられること。評価: 支度の要る物だけが error になり、その支度を何度も試さない。対象: _Place.unable。
- `test_nothing_can_run_it` — 目的: どの機械でも動かせない仕事だけが、理由つきで終わること。対象: _settle・WorkError。
- `test_canceling_reaches_every_machine` — 目的: 頼みを取り消すと、この機械の箱も相手の仕事も止まり、記録には取り消しと残ること。評価: 両方で動き始めてから取り消す。対象: run の取り消し・Borrowed.stop。
- `test_fail_fast_stops_the_rest` — 目的: fail_fast なら、1 つ落ちた所で残りを全部の機械で止めること。対象: _finish。
- `test_nothing_keeps_running_afterwards` — 目的: 終わったら、待つ通信もタスクも残らないこと（常駐のループを足さない）。評価: 終わった後の 0.3 秒に要求が 1 つも来ず、run のタスクが無い。
- `test_a_sleeping_machine_is_woken_only_when_used` — 目的: 様子を見るだけ・起きている機械で足りるときは起こさず、使うと決めたら起こし、起きるまでの間も先に進むこと。
- `test_secrets_and_protected_work_stay_here` — 目的: 鍵らしいファイルのある作業場所・守る資料の仕事が、送ってよい機械より外へ出ないこと。
- `test_names_from_the_other_machine_are_not_trusted` — 相手が返したファイルの名前で、記録の置き場の外へ書かせない。中身の違う物も受け取らない。
- `test_a_machine_without_the_permission_is_shown_and_skipped` — 目的: コマンドの許可が無い・箱が使えない機械は、理由つきで一覧に出て、仕事は行かないこと。対象: machines._ask。
- `test_progress_goes_to_the_job` — 目的: Job を渡すと、機械の名前と終わった数が進み具合に出ること。守る会話の Job なら、印が無くても手元だけになること。対象: run(job=…)。
- `test_work_without_a_job_is_seen_only_while_its_process_lives` — 目的: 端末から頼んだ仕事（Job が無い）を、動いている間だけ、何を・どの機械で・いくつ終わったかまで、ほかのプロセスから見られること。

### backend/tests/test_work_uses.py

目的: 機械へ配る仕組みの使う所: Nexarch の確認・会話とリーダーの道具・ワークフローのノード（配る本体は偽物）。 目的: 確認のコマンドは、配り方がほかの機械を選んだときだけそこで動き、それ以外は今までどおりであること（合否・誤りの分け方・残りを流さない決まりを変えない）。 道具とノードは、許可のある人の作業場所だけで動き、答えに機械の名前・終わった数・落ちた物の出力が入ること。 評価: 配る本体（work.run.run）を、コマンドの文字で答えを決める偽物に替え、頼んだ中身と、返った行・状態・Job・監査を見る。手元の確認は本物の小さなコマンドで、動いた跡のファイルを見る。 対象: feature:distributed-work, file:backend/app/work/uses.py, file:backend/app/addons/work_tools.py, file:backend/app/commander/team_checks.py, file:backend/app/commander/leader_mcp.py, file:backend/app/workflows/nodes.py 根拠: docs/distributed-work.md の「入口」。2026-12-28 利用者「自動で分散する方法と、手動で設定できる方法を持って」。同じ観点の試験は無い（./deck.sh test-catalog で確認）。

- `test_a_second_start_inside_does_not_take_the_loop_away` — 評価: 動いている backend の中で別の起動が始まって終わっても、スレッドからの頼みは、動いているループへ届く。
- `test_checks_stay_here_as_before_unless_the_placement_picks_another_machine` — 目的: 配らない場面では、確認が今までどおりこの機械で順に動き、落ちたら残りを流さないこと。
- `test_checks_run_on_the_chosen_machine_and_keep_the_shape_of_the_result` — 目的: ほかの機械で動いた確認が、手元で動いたときと同じ形（コマンド・場所・終了コード・秒・出力の終わり）に機械の名前を足して返ること。
- `test_a_failure_that_smells_of_the_other_machine_is_confirmed_here_unless_the_machine_is_fixed` — 目的: 相手の機械に部品や道具が無いだけの失敗を、コードの不合格にしないこと。機械を決めてあるときは、黙ってこの機械で動かさないこと。
- `test_a_worktree_uses_the_preparation_of_the_main_folder_and_a_broken_one_does_not_stop_checks` — 目的: 支度のファイルが git に入らないプロジェクトでも、チームの worktree の確認を配れること。支度の書き誤りで確認が止まらないこと。
- `test_threads_hand_the_work_to_the_loop_of_the_backend` — 目的: 確認のスレッドから頼んでも、機械の覚えを持つ本体のループで動くこと。
- `test_the_conversation_tool_runs_commands_and_answers_with_machines_and_counts` — 目的: 会話の道具で頼むと Job になり、答えに機械・終わった数・落ちた物の出力・差分が入り、持ち主だけが後から見られること。頼みは監査に残ること。
- `test_named_jobs_and_folders_bring_only_the_preparation_they_need` — 目的: 決まりにある仕事の名前で頼むと、決まりどおりに小分けされ、フォルダを決めたコマンドは、そこに要る支度だけで動くこと。
- `test_the_conversation_tool_refuses_what_it_should_not_run` — 目的: 権限の無い人・知らない引数・外の場所・無い機械を断り、理由が読めること。断った頼みは 1 つも動かないこと。
- `test_a_team_worker_runs_only_in_its_own_folder_and_keeps_the_closed_mark` — 目的: チームの担い手は自分の仕事の作業場所だけで動かせ、守る資料のチームの印が配る先まで届くこと。
- `test_the_leader_tool_runs_in_the_team_folder_and_sees_only_its_own_jobs` — 目的: リーダーがチームのブランチでコマンドを配れ、ほかのチームの頼みは見えないこと。確認の結果にも機械の名前が入ること。
- `test_the_workflow_node_runs_each_line_and_reports_failures_as_chosen` — 目的: ノードが 1 行に 1 つのコマンドを配り、落ちたときは選んだとおり（値で返す・ここで失敗にする）になり、動かせないときは必ず失敗になること。
- `test_the_workflow_node_is_declared_everywhere_and_closed_to_protected_data` — 目的: ノードが一覧・必須の検査・副作用・単体アプリの断りに載り、守るデータを読んだ後では動かないこと。

### backend/tests/test_workflow_artifacts.py

目的: 目的: ワークフローの大きな出力を成果物として退避し、取得・削除でき、脱出・改竄を拒むこと。 評価: 大きな出力は退避・ダウンロード・削除される。パスの脱出・symlink・チェックサム不一致を拒否。出力の硬い上限を守る。 対象: feature:workflows, file:backend/app/workflows

- `test_large_output_is_offloaded_downloaded_and_deleted`
- `test_artifact_path_rejects_escape_symlink_and_checksum_mismatch`
- `test_output_hard_limit_is_enforced`

### backend/tests/test_workflow_cache.py

目的: 目的: ワークフローの永続キャッシュが、期限・範囲・同時書き込み・秘密の扱いで壊れないこと。 評価: set・get・上書き・期限切れ・範囲・ワークフロー削除での片付けが動く。削除・サイズ・秘密の安全・有界の検証。同時 set でも有効な 1 件が残る。 対象: feature:workflows, file:backend/app/workflows

- `test_durable_cache_set_get_overwrite_expire_scope_and_workflow_cleanup`
- `test_cache_delete_size_secret_safety_and_bounded_validation`
- `test_concurrent_cache_set_keeps_one_valid_entry`

### backend/tests/test_workflow_dry_run.py

目的: 副作用なしdry-runとnode metadata契約。

- `test_dry_run_never_calls_executor_or_leaks_secret`
- `test_dry_run_reports_errors_cycle_and_unreachable`
- `test_node_metadata_matches_executor_catalog_and_frontend`
- `test_node_metadata_guided_configuration_is_safe_and_consistent`
- `test_dry_run_api_does_not_create_execution`
- `test_redaction_masks_sensitive_values_when_copied_to_other_fields`

### backend/tests/test_workflow_events.py

目的: 目的: ワークフローの実行イベントと業務イベントが、順序・再生・秘匿・再試行を守ること。 評価: 実行イベントは順序つきで再生でき秘密を伏せ、認証を要する。業務イベントは公開された契約で配送し payload を伏せ、危険な名前・payload を拒否。再試行は有界で安全なエラーを残し、再起動後も続く。 対象: feature:workflows, file:backend/app/workflows

- `test_execution_events_are_ordered_replayable_and_redacted`
- `test_execution_event_endpoints_require_authentication`
- `test_business_event_contract_rejects_unsafe_names_and_payloads`
- `test_business_event_delivers_published_contract_and_redacts_payload`
- `test_business_event_retry_is_bounded_error_safe_and_restart_recoverable`

### backend/tests/test_workflow_flow_control.py

目的: 目的: ワークフローの制御ノード（無効化・エラー経路・return）が、型づけされ決定的に動くこと。 評価: 無効なノードは経路を失わず飛ばす。制御の executor は型づけられ決定的。return は公開の runner 契約に沿う。型つきエラーは 1 度だけ経路づけられ、return は葉だけ。 対象: feature:workflows, file:backend/app/workflows/engine.py

- `test_disabled_node_is_skipped_without_losing_graph_route`
- `test_flow_control_executors_are_typed_and_deterministic`
- `test_typed_error_routes_once_and_return_is_leaf_only`
- `test_flow_return_public_runner_contract`

### backend/tests/test_workflow_intelligence.py

目的: 目的: ワークフローの AI 支援（診断・経路選択・編集の提案）が、最小の文脈と版つきの安全な適用に限ること。 評価: AI 診断は伏せた最小の文脈だけを送る。AI の経路の出力は LLM ノードへ差し込める。実行時の経路は live の状態で採点し N/A を許す。提案はプレビュー・適用・競合・自動試験・監査を通る。操作の patch は版つき・安全・原子的。 対象: feature:workflows, feature:models, file:backend/app/workflows/intelligence.py

- `test_operation_patch_is_versioned_safe_and_atomic`
- `test_runtime_route_scores_live_state_and_tolerates_na`
- `test_ai_route_output_templates_into_llm_node`
- `test_intelligence_preview_apply_conflict_auto_test_and_audit`
- `test_ai_diagnosis_sends_only_redacted_minimal_context`

### backend/tests/test_workflow_llm_autoload.py

目的: 目的: 停止中の管理下の runtime（Strata・Maya・Radiance）を、ワークフローの LLM・AI 補助ノードが起動してから呼び、外部の endpoint には手を出さないこと。 評価: AI ユーティリティ・LLM ノードは止まった runtime を起動してから呼ぶ（Strata は local LLM 経由）。撤去した Ollama の宛先（127.0.0.1:11434）は管理外として素通しする。起動失敗は起動エラーとして出す。外部 endpoint は起動もロードもしない。 対象: feature:models, feature:workflows, file:backend/app/workflows/nodes.py 根拠: 以前の ensure_chat_model_ready は llama.cpp 専用で、Strata などの管理ポートは「管理外」として素通しされ、停止中なら接続失敗だった（段 1・R4）。

- `test_removed_ollama_endpoint_is_passed_through_as_external` — 目的: 撤去した Ollama の宛先（127.0.0.1:11434）を、起動もロードもせず素通しすること（古いワークフローが残っていても落とさない）。
- `test_external_endpoint_is_not_started_or_loaded`
- `test_llm_node_reports_managed_runtime_start_failure`
- `test_stopped_strata_is_started_through_local_llm`
- `test_runtime_that_fails_to_start_raises_startup_error`
- `test_ai_utility_node_starts_stopped_runtime_before_calling`
- `test_llm_nodes_send_the_gateway_key_only_to_our_own_gateway` — 目的: 推論ノードのモデルを Workflow の LLM ノードで使え、そのための鍵が、ほかの宛先へ漏れない。

### backend/tests/test_workflow_node_catalog.py

目的: 目的: ワークフローの決定的なノード（データ変換・テンプレート・集計・ファイル glob・並列ループ）が正しく、安全でない入力を拒むこと。 評価: AI ユーティリティの操作を正規化。JSON スキーマ・CSV の変換、テンプレート・フィルタ・集計が決定的。安全でない入力は拒否。file glob は symlink の脱出を除く。並列ループは反復の文脈を分離。進捗は他の task の状態と混ざらない。 対象: feature:workflows, file:backend/app/workflows/nodes.py

- `test_parallel_loop_isolates_iteration_context`
- `test_node_progress_is_recorded_without_cross_task_state`
- `test_data_transform_json_schema_and_csv`
- `test_deterministic_template_filter_and_aggregate_nodes`
- `test_deterministic_data_nodes_reject_unsafe_or_invalid_inputs`
- `test_file_glob_filters_symlink_escape`
- `test_ai_utility_normalizes_operations`

### backend/tests/test_workflow_nodes_v2.py

目的: 目的: ワークフローのノード v2（ファイル・git・ループ・変数・scrape・ssh・WOL・python）が、安全な範囲で動くこと。 評価: ファイルの読み書きは根の外を拒否。git は許可した subcommand だけ。ループは件数・foreach・done の分岐が動く。python 実行は既定で無効。scrape は共通の取得（fetch.collect）を使ってセレクタを抜き出す。ssh の host・WOL の packet を検証。API は v2 ノードを受け付ける。 対象: feature:workflows, file:backend/app/workflows/nodes.py

- `test_string_ops`
- `test_variable_and_template_chain`
- `test_markdown`
- `test_file_read_write`
- `test_file_write_outside_root_rejected`
- `test_wol_packet_validation`
- `test_git_subcommand_allowlist`
- `test_ssh_host_validation`
- `test_python_exec_disabled_by_default`
- `test_loop_foreach_execution`
- `test_loop_count_and_done_branch`
- `test_scrape_selector` — web.scrape は Web 収集エンジンの共通の取得（fetch.collect）を使う。取得を差し替えてセレクタの抜き出しを確かめる。
- `test_workflow_api_accepts_v2_nodes`

### backend/tests/test_workflow_pauses.py

目的: 目的: ワークフローの一時停止（承認・入力フォーム・遅延）が DB に永続化され、タスクが失われても再開・取消できること。 評価: 承認は DB に裏付けられ型つきの応答で再開する。人の入力フォームは永続でスキーマ検証された応答を出す。遅延はタスクを失っても再実行せず再開する。待ちの実行はメモリ上のタスク無しで取消できる。 対象: feature:workflows, file:backend/app/workflows

- `test_approval_pause_is_db_backed_and_resumes_with_typed_response`
- `test_human_form_is_durable_and_exposes_schema_validated_response`
- `test_waiting_execution_can_be_canceled_without_an_in_memory_task`
- `test_durable_delay_survives_task_loss_and_resumes_without_rerunning_upstream`

### backend/tests/test_workflow_queue.py

目的: 目的: ワークフローの永続キューが、FIFO・ワークフロー単位・秘匿・同時の取り出しで壊れないこと。 評価: キューは FIFO でワークフロー単位、ワークフロー削除で消える。秘密を伏せ、同時の取り出しで重複しない。 対象: feature:workflows, file:backend/app/workflows

- `test_durable_queue_is_fifo_workflow_scoped_and_deleted_with_workflow`
- `test_queue_redacts_secrets_and_concurrent_dequeue_never_duplicates`

### backend/tests/test_workflow_resilience.py

目的: 目的: ワークフローの耐障害ノード（batch・サーキットブレーカー・レート制限）が、有界・原子的・秘匿で動くこと。 評価: batch は順序を保ち範囲を検証する。ブレーカーは遷移し half-open は 1 つだけ試す。実行で許可・遮断が経路づけられる。レート制限は原子的・永続・秘匿で、制限超過は再試行せず拒否する。 対象: feature:workflows, file:backend/app/workflows/nodes.py

- `test_batch_node_preserves_order_and_validates_bounds`
- `test_rate_limit_is_atomic_durable_and_secret_safe`
- `test_rate_limit_node_rejects_without_retry`
- `test_circuit_breaker_transitions_and_allows_only_one_half_open_probe`
- `test_circuit_check_routes_allowed_and_blocked_in_real_execution`

### backend/tests/test_workflow_runner.py

目的: 目的: ワークフローの runner（実行専用の入口）が、公開された契約と不変の版だけを実行し、定義を見せないこと。 評価: run-only の operator は定義へ触れずに実行できる。公開された契約だけを出し、不変の版を走らせる。未公開は拒否。型つきの承認を出して解決できる。 対象: feature:workflows, feature:auth-access, file:backend/app/workflows

- `test_runner_exposes_only_published_contract_and_runs_immutable_version`
- `test_runner_rejects_unpublished_workflow`
- `test_runner_exposes_and_resolves_typed_approval`
- `test_run_only_operator_uses_runner_without_definition_access`

### backend/tests/test_workflow_state.py

目的: 目的: ワークフローの永続状態が、型・版・範囲・同時更新・秘匿を守ること。 評価: 状態は型つき・版つき・範囲つきでワークフロー削除で消える。同時の加算は原子的で期待版を指定できる。衝突・型・lock・削除と再作成・秘匿を扱う。 対象: feature:workflows, file:backend/app/workflows

- `test_durable_state_is_typed_versioned_scoped_and_deleted_with_workflow`
- `test_state_conflict_type_lock_delete_recreate_and_secret_safety`
- `test_concurrent_state_increment_is_atomic_and_expected_version_allows_one_writer`

### backend/tests/test_workflow_subflow_map.py

目的: 目的: サブフローの map（子の一括実行）が、公開された子だけを版固定・有界・順序つきで実行し、秘匿・停止方針を守ること。 評価: 実際に公開された子を集め、監査する。版を固定し、有界・順序つき・秘匿。停止方針は失敗の batch の後に止める。循環は事前に防ぐ。 対象: feature:workflows, file:backend/app/workflows/contracts.py

- `test_subflow_map_is_bounded_version_pinned_ordered_and_secret_safe`
- `test_subflow_map_stop_policy_stops_after_failed_batch_and_cycle_is_preflight`
- `test_subflow_map_collects_real_published_children_and_audits_without_payload`

### backend/tests/test_workflow_try_control.py

目的: 目的: try 制御ノードが、公開されたサブフローの成功と型つきエラーを経路づけること。 評価: 公開されたサブフローの成功と型つきエラーが、それぞれの経路へ流れる。 対象: feature:workflows, file:backend/app/workflows

- `test_control_try_routes_published_subflow_success_and_typed_error`

### backend/tests/test_workflows.py

目的: **未記入**

- `test_validate_rejects_bad_definitions`
- `test_template_rendering`
- `test_condition_and_wait_graph` — trigger → wait → condition → (true) file.exists のグラフを直接実行する。
- `test_workflow_api_crud_and_run`
- `test_preview_test_outputs_and_historical_inputs_are_integrated_and_redacted`
- `test_execution_snapshot_node_runs_and_current_or_historical_retry`
- `test_node_test_pinned_data_and_resume_from_cached_upstream`
- `test_workflow_regression_test_cases_batch_and_assertions`
- `test_publish_separates_production_from_draft_and_blocks_pins`
- `test_workflow_update_rejects_stale_editor_revision`
- `test_workflow_groups_round_trip_and_reject_invalid_membership`
- `test_validate_publish_run_publishes_only_changed_draft_and_returns_diagnostics`
- `test_publish_check_explains_missing_output`
- `test_publish_check_without_definition_checks_the_saved_draft` — 目的: 定義を送らない publish-check が、保存済みの下書きを検査して理由を返すこと。
- `test_output_render_typed_contract_and_sensitive_redaction`
- `test_viewer_cannot_run_workflows`
- `test_schedule_judgement`

### backend/tests/test_workspace_lab.py

目的: 作業場（箱）の中でアプリを動かして preview する（U12）。 目的: - lab_start は利用者の command を文字列へ埋め込まず、箱の中の bash へ位置引数（$1）で渡す。{port}・{host}・{base} だけを 置き換え、環境変数 PORT・HOST も渡す。ControlDeck の複製が動いているときは同じ公開ポートを使うので断る。 - API は持ち主だけ（他人は 404 相当の 422）・command は 1〜500 文字・監査に command を 200 文字に切って残す。 - preview の入口は URL の鍵（起こすたびに変わる）で通す。鍵違いは 404・止まっていれば 409・待ち受け前は 425。 ControlDeck の Cookie は上流へ渡さない。{base} を渡した command は接頭辞を付けたまま上流へ送る。 根拠: ROADMAP U12。箱の隔離（pod の公開ポートだけが外へ出る）を保ったまま、作った画面を見られるようにする。 podman は呼ばない（モック）。上流は小さな HTTP サーバー。

- `test_lab_start_passes_command_as_positional_argument`
- `test_lab_start_stops_the_previous_one_and_host_never_writes_the_log` — 前の lab は止める。ログを空にするのは箱の中（argv の `: >"$2"`）で、ホストは box.path の中のログを書かない。
- `test_box_file_tail_does_not_follow_symlinked_folder` — lab/ そのものを symlink にされても辿らない（ミラーの server.log も同じ読み方）。
- `test_lab_start_refuses_while_mirror_runs_and_checks_length`
- `test_lab_state_reports_listening_and_log_tail`
- `test_lab_api_owner_only_validation_and_audit`
- `test_lab_api_refuses_while_mirror_runs`
- `test_workspace_preview_key_state_cookie_and_base`

### backend/tests/test_workspace_media.py

目的: 作業場の画面の記録（撮影・操作テストの動画）の一覧・配信・削除（ROADMAP U28・U34）。 目的: 箱の AI が書ける repo の中の記録を、ホストが安全に一覧・配信・削除できること。 - 一覧は `.controldeck/media` と `test-results` の画像・動画だけ、新しい順。symlink（ファイルも階層も）は辿らない。 - 配信は一覧に出た相対パスだけ（`..`・絶対パス・置き場の外・許さない拡張子は断る）。content-type は拡張子で決め、 nosniff・CSP sandbox を付ける。Range に応じる。大きすぎるファイルは返さない。 - 削除は 1 件・作業場ぶん・全作業場ぶん。持ち主だけ。監査に件数と大きさを残す。取り込み・マージの後に自動で消す設定。 - ターンの終わりに、この回に撮ったものを meta.media へ。provider の Playwright MCP の引数に caps と output-dir が入る。 根拠: 2026-11-23 利用者「スクリーンショットを撮って表示する・操作テストの動画をチャットに出す・容量をとるので後で個別・一斉に消せる」。 podman は呼ばない（モック）。

- `test_list_is_newest_first_and_only_media_in_the_two_roots`
- `test_symlinks_are_neither_listed_nor_followed`
- `test_paths_outside_the_list_are_refused`
- `test_big_file_is_not_served`
- `test_api_serves_with_safe_headers_and_range`
- `test_api_delete_one_all_and_audit`
- `test_all_workspaces_summary_and_bulk_delete_only_mine`
- `test_auto_delete_after_adopt_only_when_enabled`
- `test_opencode_config_writes_media_dir_with_gitignore` — 出力先は repo/.controldeck/media。git に混ざらない（.gitignore の * ）。
- `test_turn_meta_media_lists_only_this_turns_files_up_to_12` — この回に撮った記録（ターンの始めより新しいもの）だけを最大 12 件、回答の meta.media に載せる。

## E2E（frontend/e2e）

### frontend/e2e/a11y.spec.ts

目的: 主な画面のアクセシビリティを axe-core で測る（WCAG 2.1 A / AA）。 落とすのは impact が critical のものだけ。serious 以下は結果に添付して数を出す—— 既存の画面には直していない指摘があり、全部を一度に落とすと検査そのものが使われなく なる。直したら閾値を上げる（docs/PLAN-opencode-dev-environment.md 第 1 段階 D）。 検証用インスタンスで走らせる: ./deck.sh e2e a11y.spec.ts */

- a11y ${width}px ${path}

### frontend/e2e/access-management.spec.ts

目的: 目的: 設定の「ユーザーとロール」で、カスタム役割の作成と利用者の管理が画面から行え、モバイルでもデスクトップで も崩れない。 評価: 役割を作り、利用者を作成・更新して一覧に反映される。横にはみ出さない（モバイル・デスクトップ幅）。 対象: feature:auth-access, file:frontend/e2e/access-management.spec.ts

- creates a custom role and manages a user at mobile and desktop widths

### frontend/e2e/addon-borrow.spec.ts

目的: 目的: 「仕事の配り方」から開く「ほかの機械を使う」で、機械を選ぶ → 番号を見くらべる → 許可されたら選んで使う、までを迷わず進めること。 相手のどの画面で許可するかが番号と一緒に出て、取り消された・期限が切れたときは、理由と頼み直すボタンが同じ面に出ること。 借り物には機械の名前と様子が出て、動かす機械を変える所（仕事の配り方）へ行けること。この機械に無い物は、使うのをやめられること。借り物の画面を開くと、起こす・その機械で開くの案内が出ること。 評価: API を page.route で差し替えた状態を実画面で見る（本物の機械へは何も送らない）。1280px と 320px で横にはみ出さない。 対象: route:/settings/extensions, route:/settings/placement, file:frontend/src/features/addons/BorrowedAddons.tsx, file:frontend/src/pages/AddonHost.tsx 根拠: 2026-12-27 利用者「推論 PC の Add-on を司令塔から使いたい」。約束は docs/addon-lending.md */

- 頼む → 番号 → 許可 → 使う → 機械を変える・やめる
- 取り消された・期限が切れたときは、理由と頼み直すボタンが同じ面にあり、頼み直すと番号が出る
- 借り物の画面は案内になり、起こす・その機械で開くができる

### frontend/e2e/addon-fullscreen.spec.ts

目的: 目的: 自分の上の行を持つ Add-on が、スマホの画面の端までを使え、それでも AONEXIS のメニューへ必ず戻れる。 評価: 合図の後に殻の上の行が消えて iframe が画面いっぱいになり、余白の px が Add-on へ 1 度だけ渡る。メニューの合図で ドロワーが開く。返す・処理中・画面を離れる・別の nonce の合図で、殻の上の行と余白が正しい側に戻る。 対象: feature:addons 根拠: 2026-12-23 利用者「無駄なエリアが多い。ホームボタンの表示エリアをもっとコンパクトに、全画面表示としたい」

- an Add-on with its own top bar gets the whole phone screen and a way back

### frontend/e2e/addon-inbox.spec.ts

目的: 目的: ほかの機械で作った成果物が、ファイル画面の一覧の上から見つかり、画像と音をその場で見られ、残す・Project Lab へ移す・消すができること。 外付けが見えないときに理由が出て、見えない物は開けないと分かること。置き場の設定が、設定の検索から直接開けて変えられること。何も無いときは場所を取らないこと。 320px・1280px・1440px とも横にはみ出さず、押す所が切れないこと。 根拠: 2026-12-27 利用者「AONEXIS には、MAC 側に成果物が渡るようにして。推論 PC で生成した場合は一時フォルダに移動するとか Project Lab フォルダに移動するとか」 「書き換えが多いルートは外部接続の SSD を使うこと」。 対象: feature:addons, feature:files, route:/files, api:GET /api/v1/addon-inbox, api:PUT /api/v1/addon-inbox/settings, api:POST /api/v1/addon-inbox/{item_id}/project, api:DELETE /api/v1/addon-inbox/{item_id} 評価: 物は page.route で模擬する（受け取りと置き場の本物は backend/tests/test_addon_inbox.py）。何も無い時と設定の読み取りは、試験用サーバーの本物で見る。

- ファイル: 受け取った物を見る・残す・移す・消す（${width}px）
- ファイル: 受け取った物の置き場の設定（${width}px）
- ファイル: 何も受け取っていなければ、場所を取らず、メニューからは開ける

### frontend/e2e/addon-locale.spec.ts

目的: Run against an isolated Vite dev server, never the installed API. navigator.language + languagechange are browser-input fixtures, not a claim that browser Settings were operated. The production React bridge is real.

- embedded locale changes preserve the opaque frame at ${width}px

### frontend/e2e/addon-one-stream.spec.ts

目的: 目的: AONEXIS のタブを何枚開いても、画面が読み込める。拡張機能の変化の知らせが、ブラウザーの接続の枠を使い切らない。 評価: 知らせの接続は、どの画面でも1本。隠すと閉じ、戻すと1本に戻って、隠れていた間の変化を読み直す。4枚を同時に開いても、 最後の1枚が普通に読み込める（直す前は1枚で3本を開き、2枚で枠の6本を使い切った）。 対象: feature:addons 根拠: 2026-12-27 iPhone の模擬環境で、2枚目のタブの拡張機能が「8秒以内に応答がありませんでした」のまま開けなかった。

- every page keeps one stream, and a hidden page keeps none
- a fourth tab still loads

### frontend/e2e/addon-update.spec.ts

目的: 目的: 設定の「オプション機能」から、導入済みの機能を更新できる。 評価: 新しい版があれば札の前に「更新する」、無ければ「詳細と操作」の中に「更新」が出る。押すと更新中の表示のあと、 版の変わり方（v1 から v2・すでに最新・失敗の理由）が知らせに出る。320px と 1280px で画面幅に収まる。 外部からは取得しない（一覧・更新の作業・その進みは見本の返事）。 対象: feature:addons, feature:features-registry 根拠: 前の試験は、無くした OpenCode v1 の札（#feature-opencode）を探し、npm から実際に取得していた（2026-12-26 に作り直し）。

- オプション機能: 新しい版があれば札から更新できる（${width}px）
- オプション機能: 新しい版が無くても手で確かめられ、失敗は理由が出る

### frontend/e2e/addon-v2-embedded.spec.ts

目的: 目的: 埋め込んだ Add-on v2 の画面が、ホストの権限とライフサイクル（有効化・無効化・無音・詳細へ遷移 ）を保って動く。 評価: Host Bridge が ready になり、WebSocket・locale・safe-area が 渡る。作業場所の選択や詳細ページへの遷移が働き、無効化すると画面が失われる。 対象: feature:addons, api:POST /api/v1/addons

- embedded Add-on Bridge preserves host authority and lifecycle UX

### frontend/e2e/addon-v2-execution.spec.ts

目的: 目的: Add-on v2 が寄与する実行（ワークフローのノード・agent ツール・文脈アクション）が、遠隔実 行として画面と API から動く。 評価: 実行の寄与が検出され、ワークフローを作って dry run が通り、agent ツールは Job を返し 、スコープつきの文脈アクションが呼べる。 対象: feature:addons, feature:workflows, feature:project-lab, api:GET /api/v1/addons/execution-contributions

- executes remote Workflow, Agent, and scoped Context contributions

### frontend/e2e/addon-v2-ui.spec.ts

目的: 目的: Add-on v2 の寄与（画面・クイック操作・状態）が、ホストの再読み込み無しに設定やドロワーへ現れる 。 評価: 設定の機能に Add-on の行と許可の確認が出る。ドロワーに画面、アカウントと操作にクイック操作が出る 。無効化・状態の変化が再読み込み無しで反映される。 対象: feature:addons, feature:settings

- renders v2 contributions and state without a host reload

### frontend/e2e/alert-log-error.spec.ts

目的: 目的: アプリのログの ERROR を条件とするアラートのルールを、画面から作成・保存できる。 評価: 監視条件に app_log_error・対象アプリが入り、しきい値・継続時間は出ない。保存したルールが API に残る（モバイル・デスクトップ幅）。ログから事象が作られる部分は backend の test_ alerts が持つ。 対象: feature:alerts, api:POST /api/v1/alert-rules

- creates a durable application log ERROR alert at mobile and desktop widths

### frontend/e2e/api-rate-limit.spec.ts

目的: 目的: 通常の API と metrics の WebSocket が、レート制限で止められない。 評価: ホームの表示と metrics の WebSocket が利用でき、制限の応答（429）もブラウザのエラ ーも無く、幅に収まる。 対象: feature:auth-access, route:ui-api-monitor

- normal API and metrics WebSocket remain available at mobile and desktop widths

### frontend/e2e/app-health-command.spec.ts

目的: 目的: アプリ追加の健康確認で、カタログにあるコマンドだけが選べ、任意の argv を受け付けない。 評価: 許可コマンドの選択肢は固定の名前だけで、argv やコマンドの自由入力欄が無い。固定 argv を sy stemd user unit で実行する旨が出て、はみ出さない。 対象: feature:apps, api:GET /api/v1/apps/health-commands

- shows only catalogued health commands without accepting argv

### frontend/e2e/app-long-running-layout.spec.ts

目的: 目的: 長く稼働するアプリのカードが、ダークでも状態や操作と重ならず読める。 評価: 稼働日数の表示（114日 7時間など）・状態は 1 つだけ表示され、操作と重ならない。アプリの runt ime に GPU 使用率・VRAM が含まれる。 対象: feature:apps, api:GET /api/v1/apps

- long-running app remains readable without status or action overlap in dark mode

### frontend/e2e/app-system-service.spec.ts

目的: 目的: アプリ追加で、system スコープのサービスは導入済みのカタログからしか選べない。 評価: 選択肢はカタログのサービスで、自由入力の欄が無い。root 所有の allowlist の説明が出て、は み出さない。 対象: feature:apps, api:GET /api/v1/apps/system-services

- system scope service can only be selected from the installed catalog

### frontend/e2e/assistant-ask-param.spec.ts

目的: 目的: AI アシスタントを /assistant?ask=<問い> で開くと、新しい会話の入力欄に問いが入って待つ。自動では送らない。 読んだら URL から ask を消す（再読み込みで二重にならない）。HTML として解釈しない。長すぎる問いは上限で切る。 根拠: 2026-12-13 利用者「Noesis の『たずねる』は ControlDeck の AI アシスタントへつなぐ」（二重に作らない）。 問いを自動で送ると、利用者が確かめる前に外のモデル・道具へ出てしまう。 対象: feature:assistant

- ?ask= puts the question in the composer of a new conversation and does not send it (${width}px)
- ?ask= is cut at the length limit

### frontend/e2e/assistant-auto-resume.spec.ts

目的: 目的: AI アシスタントの上部の設定に「更新・再起動の後に自動で再開する」のスイッチがあり、切り替えがサーバーへ保存されること。 再起動で中断して自動で再開した回に「更新のため中断 → 自動で再開しました」の印が出ること。副作用の途中で止めた回は 「止まりました。再開しますか」と確認を待ち、押すと再開の API を呼ぶこと。320px と PC 幅ではみ出さないこと。 根拠: 2026-12-19 利用者「更新後、事前に動いていた AI アシスタントの作業が止まる。自動で再開し、上部の設定で選べるように」。 API・WebSocket は模擬する（LLM を動かさない）。

- auto resume setting, marker and confirm card (${width}px)

### frontend/e2e/assistant-chat-list-workspace-badge.spec.ts

目的: 目的: 会話の一覧に、作業場を使う OpenCode の会話の状態の小さな印（作業中・質問待ち・完了・中断）が出る。 作業場を使わない会話には印が無い。320px でも題が読め（横にはみ出さない）、ライト・ダークで印が読める。 根拠: 2026-11-23 ROADMAP「AI 開発環境の UX 改善」U9。Project Lab の作業場の一覧（#560）と同じ API （/opencode/workspaces/progress）・中断は #561 の interrupted を使う。API は page.route で模擬する。

- conversation list shows workspace state marks (${width}px, ${scheme})

### frontend/e2e/assistant-claude-layout.spec.ts

目的: 目的: アシスタントの画面（履歴・モード・OpenCode への引き継ぎ・思考の表示・失敗の再試行）が Clau de アプリ風の構成で、幅ごとに崩れず動く。 評価: 履歴の一覧は日付でまとまり、検索・開く・名前変更・削除・新規ができる。モードの札のメニュー。OpenCo de への引き継ぎは明示した時だけで、auto は自分で選ばない。画像は見える方の会話へ送る。思考の表示 は開閉でき、失敗・取消は状態・エラー・再試行を示す。 対象: feature:assistant, api:POST /api/v1/diagnostics/client

- history list: groups, search, open, rename, delete, new chat (${width}px)
- mode chip menu in the composer (${width}px)
- a chat can be handed off to OpenCode from the plus menu in the same conversation
- an archive is attached for OpenCode and is sent once OpenCode is chosen
- auto never hands work to OpenCode by itself, even when asked to implement it
- a question that only mentions web apps stays in chat
- in an OpenCode conversation, auto still does not choose OpenCode (1)
- in an OpenCode conversation, auto still does not choose OpenCode (2)
- in an OpenCode conversation, an image goes to the chat that can see it
- a long thinking trace opens from its heading and closes by tapping inside it at ${width}px
- an OpenCode answer shows thinking split around its tools and reopening keeps the work folder
- failed and canceled answers show their status, the error and a retry
- standalone iPhone: top bar and composer stay inside the screen (${viewport.width}px)
- drawer and settings are flat on a phone
- standalone iPhone: shell fits the shortened web view and drops the bottom safe area
- history rows swipe right to archive and left to delete, with undo
- standalone iPhone: with the status bar outside the page the bottom safe area stays

### frontend/e2e/assistant-code-copy.spec.ts

目的: 目的: 回答のコードブロックのコピー用ボタンが、コード全体をコピーし、押しやすく動かない。 評価: 押せる範囲は 44px 以上で画面からはみ出さずコードに重ならない。横長のコードを動かしてもボタンは動か ない。 対象: feature:assistant

- code block copy button copies the whole code (${width}px)

### frontend/e2e/assistant-code-run.spec.ts

目的: 目的: 返事の中のコマンド（bash などのシェルの言語・言語なしでコマンドに見えるブロック）に「▶ 実行」が出て、 確認のシート（内容・場所・危険な内容は赤字で 2 段）を通して実行されることを守る（2026-11-28 から画面内で実行。 出力・パスワードの入力は assistant-run-inline.spec.ts）。 python などシェルでない言語には出ない。場所はその会話の作業場（無ければホーム）。 根拠: 2026-11-27 利用者「返事の中のコマンドを、ボタン 1 つでコンソール（Terminal）で実行する」。 2026-11-28 利用者「コマンドをユーザ側で実行できるように」: 実行は POST /terminals/run（cwd つき）。

- code blocks show run button only for shell commands (${width}px)
- dangerous command needs a red note and two steps, then runs inline in the workspace

### frontend/e2e/assistant-data-diagrams.spec.ts

目的: Verify data-only figures and charts in the actual Assistant reply UI. File: frontend/src/features/workflows/technicalDiagrams/{figure,chart,render}.ts All values and content are explicitly synthetic, not measurements. */

- mixed offline data diagrams (${width} ${theme})

### frontend/e2e/assistant-dev-targets.spec.ts

目的: 目的: ＋メニューの「開発対象」（普通の開発／ローカル LLM を使うアプリ／AONEXIS 本体）と機能の一覧を確かめる。 作業場を作るときは選べて（作る API に target・capabilities が渡る）、作業場を選んでいるときは表示だけ。 「詳しく」で機能の一覧（gpu は「準備中」で押せない）。モードと権限は半分の幅で左右に並べた 1 行で、既存の動き（PUT permission-mode）は同じ。 メニューはコンパクト（320px で画面の高さの 60% 以下・押せる範囲 44px 以上・はみ出さない）。作業場の札に開発対象が出る。 根拠: 2026-11-22 利用者「開発対象を＋ボタンのところに記載して選択できるように。プラン/ビルド・権限もトグルで、 表示面積を小さくして＋メニューをコンパクトに」。API は page.route で模擬する（箱・OpenCode は動かさない）。 同日の追加依頼: モード・権限はフラットアイコンのみ（svg がある・aria-label が残る）、メニュー幅 288px（≤300px で確かめる）、 機能タイルはアイコンとラベルの横並び 1 行（中心 y が同じ）。

- plus menu shows the dev target, details and compact toggles (${width}px ${scheme})
- the new workspace is only a copy of ControlDeck; CodeDEV projects are chosen directly

### frontend/e2e/assistant-dev-workspace-diff-merge.spec.ts

目的: 目的: 作業場の結果のカードの「変更」で、ファイルの一覧 → 行ごとの差分（追加は緑・削除は赤・行番号・横スクロール・打ち切りとバイナリの表示）が見え、 PR のリンクの横の「マージ」で前提の確認（関門・区分・マージできるか）→ 確認 → マージの結果が出る。L2 は強い警告と確認の文言の入力が要る。 前提を満たさないときは理由を出して押せない。320px でも横にはみ出さない。 根拠: 2026-11-22 利用者「マージの判断を Claude に頼らず、画面で行えるように」（開発の作業場 4 段目・L2）。API は page.route で模擬する。実際には何もマージしない。

- workspace diff: file list then line diff, binary and truncation (${width}px)
- workspace merge: L1 confirms then merges without a phrase (${width}px)
- workspace merge: L2 shows a strong warning and is approved by a tap (${width}px)
- workspace merge: unmet preconditions show the reason and cannot be pressed (dark, 320px)

### frontend/e2e/assistant-dev-workspace-result.spec.ts

目的: 目的: 作業場の会話に「作業場の結果」のカードが出る（変更の数と増減・開くと一覧・未コミットの印・確認の結果と主の操作）。 確認（テスト・旧「関門」）の状態は 1 つの札（未確認・確認中…・合格・不合格（n 件））で、 主の操作は状態で 1 つだけ: 未確認→確認してから取り込む（合格なら取り込みの確認へ）・ 不合格→直させる（落ちた内容を同じ会話へ）。「それでも取り込む」は細かい表示（エキスパート）の中で管理者だけ。 320px でも横にはみ出さない。 根拠: 2026-11-22 利用者「作業場の会話に結果のカードと取り込むを足す」（開発の作業場 3 段目）。 2026-11-27 利用者「関門がわかりにくい。確認（テスト）にそろえて」。API は page.route で模擬する。

- workspace result card: check then adopt creates a PR (${width}px)
- workspace result card: failed check offers fixing, adopt-anyway is expert (${width}px)
- workspace result card: visual-only failure can be skipped after a human check (320px)

### frontend/e2e/assistant-dev-workspace.spec.ts

目的: 目的: AI アシスタントの OpenCode で「開発の作業場」を選べること。一覧に自分の作業場が出て、選ぶと作業場の印が出る。 「新しい作業場」で元を選んで作ると選ばれる。送ると作業場の作業ツリーのパスが code_project_path で渡る。 消す操作は確認つき（未保存の変更があれば警告し、確認の印つきで消す）。320px でも横にはみ出さない。 根拠: 2026-11-22 利用者「Claude なしで、AI アシスタントに要望を出せば OpenCode が開発を進められる状態に」 （開発の作業場 2 段目）。API と WebSocket は模擬する（箱・OpenCode を動かさない）。

- dev workspaces can be listed, created, used and deleted (${width}px)

### frontend/e2e/assistant-diff-ask-review.spec.ts

目的: 目的: (U7) 差分の行（会話の「変更」・作業場の結果の「変更」）を押すと小さな入力が開き、送ると 「<ファイル>:<行> の <その行の内容> について: <文>」が同じ会話へビルド（code_agent: build）で送られること。 完了カードと作業場の結果のカードの「レビューして」が短い指示（reviewer の係・問題があれば直す）を同じ会話へ送ること。 生成中は行も「レビューして」も出ないこと。320・1280、ライト・ダークで横にはみ出さないこと。 根拠: 2026-11-23 利用者の通し（評価 U7）。差分を見て気づいた所を、文でファイルと行を説明して頼んでいた。 送る口は「推奨どおりで進める」と同じ send。API は page.route で模擬する（OpenCode と LLM を動かさない）。

- unifiedLineNumbers / askMessage: new-side numbers, deleted lines use old numbers, long content is cut
- changes list: ask about a line, review from the done card (${width}px ${scheme})
- workspace result card: ask about a diff line, review (${width}px ${scheme})
- no ask rows or review button while the assistant is generating

### frontend/e2e/assistant-ime.spec.ts

目的: Tests browser events with Japanese pre-edit and commit; not the physical iOS keyboard.

- composition Enter never submits the ${confidential ?

### frontend/e2e/assistant-knowledge-citations.spec.ts

目的: 目的: 完了したAI返信のKnowledge文献を実際の番号・一覧・復元から参照する。 対象: file:frontend/src/features/workflows/ChatMessage.tsx

- completed Knowledge D citations are owner reply scoped; Web R and unknown text stay separate

### frontend/e2e/assistant-live-status.spec.ts

目的: 目的: OpenCode の生成中に「いま: 作業中の項目 · 経過 · 段」が 1 行で出て 320px でも横にあふれないこと、道具の羅列が 段ごとに畳まれること、子エージェントの行に係・モデル・経過が出て 10 分動きが無ければ止める入口が出ること、 完了したら要約・ToDo の完了数・変更の数のカードが本文の下に出ること。 根拠: 2026-11-23 利用者の通し（評価 U4・U5・U6）。道具の羅列が長く今の作業が分からない、子が 1 時間近く動いても様子が 見えない、完了の要約が無く長い本文を読まないと分からなかった。

- now line, folded tools and subagent row while generating (${width}px ${scheme})
- done card after an OpenCode turn (${width}px ${scheme})

### frontend/e2e/assistant-lock-sheet.spec.ts

目的: 目的: AI アシスタントの「会話に鍵をかける」シート（鍵の入口の 1 つの関所）と、鍵まわりの小さな印を守る。 鍵のボタンを押してもその場では鍵をかけず、シートが開く（図が 2 つ・やめるは何も変えない）／ 「金庫で続ける」は fork に confidential:true を送り、元の会話の confidential API を呼ばずに写しへ移る／金庫の上に帯が出て「元の会話へ」で戻れる／ 「この会話に鍵をかける」は confidential API を呼ぶ（帯は出るが戻る先は無い）／新しい会話は写す元が無いので 1 択／ 鍵のない会話で外した守る資料の件数（meta の protected_hidden）の印が、最新の回答にだけ・件数が前より増えたときだけ 1 行で出て、同じシートを開く／ 自動で鍵がかかった回（meta の auto_confidential）の 1 行の札／鍵をかけた会話では回答ごとの「外部への調査は止めています」を出さない（帯が言う）／ ＋のメニューに別の切り替えは無い／「全範囲」「公開範囲」の語を画面に出さない／320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 2026-11-29 利用者「不用意に会話のロックを防ぐ仕組みを作って」「ワーニング表示がしつこいので簡潔に」 「保護機能（鍵マーク）が元からあるので、それを使えばよい。別に作る必要はない」。 API は page.route で差し替える（LLM を動かさない）。撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。

- lock sheet: vault, lock, hidden mark, auto lock (${label}, ${scheme})

### frontend/e2e/assistant-mermaid-mobile.spec.ts

目的: 目的: 横長構成図をスマートフォンで読みやすくし、既知のノード改行とラベル付き点線を許可する。 評価: 実際のSVG別行と点線、通常は図全体、明示拡大時のみ図の中のスクロール、原文維持、HTML拒否、保存と再読込。 対象: file:frontend/src/features/workflows/technicalDiagrams/syntax.ts

- wide phone Mermaid remains readable (${width} ${theme})

### frontend/e2e/assistant-message-actions.spec.ts

目的: 目的: アシスタントのメッセージメニュー（分岐・削除・編集）と添付の進捗が使え、最後のメッセージのメニューが入力 欄に隠れない。 評価: 分岐で新しい会話に移る。自分の発言を消すと回答も消える（確認つき）。編集はその場で開き取消で戻る。添付に 進捗が出る。最後の発言のメニューは入力欄の上に出て押せる。 対象: feature:assistant

- message menu forks, deletes and edits (${width}px)
- attachment chip shows upload progress
- the menu of the last message stays above the composer and its items can be pressed (${width}px)

### frontend/e2e/assistant-mobile.spec.ts

目的: 目的: アシスタントのモバイル表示（スタンドアロン iPhone の入力欄・上の行・会話参照）が画面に収まり、操 作できる。 評価: スタンドアロンの寸法で入力欄が下に付く。上の行に専用の閉じるは無く、☰ から移動し会話の切替・削除は履歴 へ。会話の参照が簡潔に出て、1 件をプロンプトへ挿入できる。 対象: feature:assistant, api:GET /api/v1/chat/conversations

- assistant input stays flush in standalone iPhone viewports
- shows compact conversation references and inserts one into the prompt

### frontend/e2e/assistant-model-picker.spec.ts

目的: 目的: AI アシスタントのモデルの札が 1 つの選び手で、ふつうのチャットも OpenCode も同じ一覧（種類ごとのまとまり: ローカル・ OpenRouter・OpenCode（Zen）・Claude）から選べること。各モデルに一言が付き、細かい値（モデル名）はエキスパートのときだけ出ること。 会話で選んだモデルは、OpenCode に切り替えても変わらず（札も送る値も同じ）、会話ごとに戻ること。OpenCode で使えないモデル （チャット専用の Claude）を選んでいたら、切り替えのときに 1 行出して Models の既定へ替えること。 Models の「フロンティアモデル」の「OpenCode のモデル」で既定を選んで保存できること。320px・1280px・ライト・ダーク。 根拠: 2026-11-27 利用者「AI アシスタントで Qwen で会話を始めたが、OpenCode に切り替えた後は GLM が選択されていた。 OpenCode のモデルは Models のフロンティアモデルのところで設定できるようにして。AI アシスタントなどで、他のモデルとローカル LLM を選べるように」。 API は page.route で模擬する（OpenCode・LLM・外部のモデルを動かさない）。

- model picker: grouped list, same model across modes, per conversation (${width}px ${scheme})
- Models frontier: OpenCode model is chosen and saved here (${width}px ${scheme})

### frontend/e2e/assistant-model-wait-phase.spec.ts

目的: 目的: 会話の始まりの段（モデルを起動中・順番待ち（何を待っているか）・読み込み中（プリフィル））が、段ごとに 別の文言で出て、320px でも横にあふれないこと。 根拠: 2026-11-29 利用者「モデルをロードしていなくて会話を始めると『プリフィル中』と表示されるが、実際はモデルの ロード中だったり、状態がおかしい」。一律で「プリフィル中」と出していた。

- start of a chat shows ${item.phase} (${item.expect}) as its own stage (${width}px)
- a reply names the machine and model that answered (${width}px)

### frontend/e2e/assistant-offline-research.spec.ts

目的: 目的: AI アシスタントの「この会話は秘密」（会話ごと・一方通行）のボタン・確認・印を守る（PC 1280・モバイル 320）。 押す前に確認が出る（解除できないと書く）→ 押すと入力欄に印が出る・横にはみ出さない・再読み込み後も残る・ 解除の操作がどこにも無い。新しい会話を「秘密で始める」切り替えもある。 確認は、ロックの入口を 1 つに集めたシート（LockSheet。2026-11-29 利用者「不用意に会話のロックを防ぐ」）。 根拠: 2026-11-21 利用者「途中から秘密の話をしたくなって押すことはよくある。一度押した会話の文脈には秘密が入っているので、 解除して外部へ調査に出られてはいけない」。撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。

- secret conversation button, confirm and pill (${label})

### frontend/e2e/assistant-opencode-progress.spec.ts

目的: 目的: OpenCode の作業中に、段階（プリフィル・思考・道具など）と時間が入力欄の下に出ること。アクションリストはある ときだけ浮かび、タップで作業中・完了・時刻が見えること。道具を開くと開始・終了の時刻が見えること。 2026-11-27: コンテキストの使用量（使っている量/全体）が行の右端に「数値＋その右の棒」で出て、 終わった後も次の送信まで残ること。320px でも棒は消えず（40px に縮む）、95% を超えたら赤になること。 根拠: 2026-11-18 利用者「ずっと応答待ちと記載されている」「いつ終わるのかわからん」「項目の詳細に時間があれば」。 2026-11-27 利用者「下の統計の行の右端に 5K/20K で常に出す。数値の右に棒。80% 琥珀・95% 赤」。

- an action list that was not updated says so
- changes open as a diff and the latest turn can be reverted (${width}px)
- text stays between the work steps and steps share one card (${width}px)
- progress, action list and tool times are shown (${width}px)
- context usage sits at the right end and stays after the turn (${width}px)
- context usage turns red past 95% with the bar kept on a narrow screen
- 途中で伝えた直後の通知再送・古い待ち行列でも同じ要望は1件（320px）

### frontend/e2e/assistant-plan.spec.ts

目的: 目的: OpenCode のプラン（計画だけで何も変えない）とビルドを切り替えられ、プラン中はビルドでないことがはっきり分かること。 Shift+Tab は Auto → 確認 → プラン → Auto。プラン中は入力欄の上に帯・札「プラン」・枠の色・案内文。 プランで送ると code_agent=plan が渡り、回答に「プラン」の印と「このプランで作る」が出て、押すとビルドで送る。 根拠: 2026-11-18 利用者「プランの切り替えを追加し、プランの際はビルドモードではないことが明確にわかること」。 API と WebSocket は模擬する（OpenCode と LLM を動かさない）。

- plan is clearly shown, sent as plan and can be built afterwards (${width}px)
- the plus menu switches between build and plan, and Shift+Tab leaves plan back to Auto
- auto stays auto, and a fixed mode survives reopening per conversation
- research with plan goes to OpenCode: investigate first, then plan
- plan with auto plans in OpenCode, and leaving plan stops going to OpenCode
- the plus menu stays on a short screen, scrolls inside and follows the arrow keys
- with OpenCode chosen, a question stays in OpenCode
- in auto, when the model hands the work to OpenCode the answer becomes an OpenCode answer
- with OpenCode chosen, an attached image is sent to OpenCode, and a model that cannot read images says so
- only explicitly selected PDFs travel with chat send and queue

### frontend/e2e/assistant-plus-menu.spec.ts

目的: 目的: ＋のメニューが押した「＋」の近く（入力欄の真上）に出ることを守る。画面からはみ出さない・ 中身が長いときはメニューの中だけがスクロールする・キーボードで殻が縮んでいる間も同じ位置。 根拠: 2026-11-27 利用者「＋のメニューが飛ぶ（iPhone。メニューが画面の上の方に出て、下の入力欄の＋から 離れる）」。原因は window.innerHeight からの位置計算で、iOS の fixed の基準とずれるため。 PlusMenu は fixed の探り要素で基準を実測する直しをした（ここは Chromium で置き方を確かめる。 低い画面ではみ出さない・中だけスクロールは assistant-plan.spec.ts の short screen の試験が見る）。

- plus menu opens right above the button (${width}px)
- plus menu stays inside the keyboard-shrunk area

### frontend/e2e/assistant-question-buttons-model-pill.spec.ts

目的: 目的: (U13) OpenCode の回の本文に「決めてもらいたいこと」の質問があれば、本文の下に答えの画面（選択肢のラジオ／チェックボックス・ 「推奨」の札・推奨は最初から選択・「その他」の自由入力・全体の補足）が出て、「この答えで作る」はビルドで、 「答えてプランを直す」はプランのまま、答えを付けて送ること。答えの無い質問があれば押せないこと。 質問があるプランでは、答え無しの単独「このプランで作る」を出さないこと。 抜き出しは、新しい書き方・古い書き方（→ 推奨：○○）・複数可・選択肢の無い質問・見出しの無い本文を扱い、LLM は使わない。 (U11) ヘッダの札が「auto（実際のモデル名）」になり、320px でも札が切れて崩れず（長ければ省略・title に全体）、 OpenCode の会話では設定に「役割ごとのモデル」の一覧が出ること。 根拠: 2026-11-23 利用者の通し（評価 U13・U11）。「Claude みたいにチェックボックスと自由入力で答えたい。選択肢にも推奨が出てほしい。 推奨どおりに進めると『このプランで作る』が同時に出ていて、答え無しで始めてよいのか分からない」。 API は page.route で模擬する（OpenCode と LLM を動かさない）。

- extractPlanQuestions: new format / old format / multi / free-only / no heading
- proceed-with-recommendations button and model pill (${width}px ${scheme})
- the primary button builds with the answers, a free answer replaces the choice, old-style recommendation still works
- the recommended answers are sent as they are, and in a build turn only one button is shown
- no answer form when there are no questions, and the plain build button stays

### frontend/e2e/assistant-queue-voice.spec.ts

目的: 目的: 生成中に送った要望が「送信待ち」に入り、編集・削除（元に戻す）・すべて取り消すができ、回答が終わって サーバーが送ったら会話に出ること。音声入力は波形と時間が出て、黙っても止まらず、区切りごとに入力欄へ 文字が入り（送信はしない）、✓ で終わり、✕ でこの回の文字を戻すこと。320px と PC 幅ではみ出さないこと。 根拠: 2026-11-18 利用者「実行中に要望を送信したい。サーバー側で保存し、適切なタイミングで LLM に送る。複数の送信・ 削除・編集・取り消し」「Claude のように波形が出て、確かめながら文字入力したい」「すぐ止まった。長時間を想定して」。 API・WebSocket・マイクは模擬する（LLM と音声認識を動かさない）。

- requests sent during a run wait, can be edited, removed and restored, then arrive (${width}px)
- voice input shows a waveform, keeps listening through silence and types each phrase (${width}px)

### frontend/e2e/assistant-reply-images.spec.ts

目的: 目的: OpenCode・ローカル LLM の返答画像が、同じ UI で表示、拡大、保存、再読込できる。 根拠: 2026-12-14 利用者は画面、Web、MediaForge の出力をアシスタント内で見たい。 対象: file:frontend/src/features/workflows/ReplyImages.tsx

- private reply images at ${width}px ${theme}

### frontend/e2e/assistant-research-progress.spec.ts

目的: 目的: 保存済みの調査工程の再表示、実測値のみの表示、320pxでの収まり、停止表示、早期終了の言葉、完了後の 1 行、未計測の非表示、充足の評価の失敗、固定の検索語と書けなかった章の知らせ。 対象: file:frontend/src/features/workflows/ResearchProgressCard.tsx

- restored deep research counters and cancellation (${width}px)
- found words and finished parts are readable before the report (${width}px)
- expert view shows the unmeasured coverage note
- finished research keeps a one-line summary (${width}px)
- fallback plan and missing chapters are shown (${width}px)

### frontend/e2e/assistant-research-shape.spec.ts

目的: 目的: 調査の深さと形の画面。深さ（自動・さっと・しっかり・とことん）と形（自動・表・つながりの図）を小さなボタンで選べ、各選択に時間の目安と向く問いが 1 行で出ること （量の内訳はエキスパートだけ）。選んだ深さ・形・情報源（論文だけ）が送信に載ること。前の版の選択（ブラウザと会話の記録）が読み替わること。 表は並べ替えられ、不明の印・引用番号が見え、値を押すと抜き書きと出典（ホスト）が指の位置に出ること。 つながりは種類・出典・出典未確認の印が見え、開くと説明と抜き書きが出ること。置いた前提を直して調べ直せること。 形の自動は勧めるだけ（計画の確認・止めた調査・終わった調査で、勧めから選び直せる）。320px と 1280px で横にはみ出さないこと。 根拠: 2026-12-18 利用者「エアコンの比較なら、各社の最新モデルと価格・性能を比較評価」「深く調べてつながりを示す」「一旦求めていることをブレストしてから調べる」。 2026-12-25: 深さ 4 × 検索深度 4 × 調べ方 5 の選択を、深さ 3 段と形に作り直した（docs/design-research-renewal.md §2.1）。前の版の記録は OLD で、今の版の記録は USED で試す。 対象: file:frontend/src/features/workflows/ResearchShape.tsx, file:frontend/src/features/workflows/assistantMode.ts, file:backend/app/workflows/research_view.py

- compare table sorts, marks unknown and shows quote with source (${width}px)
- cells list several values with their own sources (${width}px)
- concept links show relation, source and unsupported mark (${width}px)
- depth and shape pickers open at the finger and the choices ride on send (${width}px)
- choices left by the previous version are read as the new ones (${name})
- every choice says its time and what it fits, and the next questions start a thorough graph
- auto only suggests: plan confirm, stopped run and finished run let the user switch
- streaming run shows the suggestion as words only and expert sees the budget split

### frontend/e2e/assistant-restore-checkpoint.spec.ts

目的: **未記入**

- restore the code to the checkpoint of an autosaved turn

### frontend/e2e/assistant-resume-sources.spec.ts

目的: 目的: 回答の途中で通信が切れても、つなぎ直した後に出典の印と一覧が出る。 根拠: 2026-12-26 の不具合。iPhone が眠っている間に 1 度だけ流れた引用元を落としていた。 評価: 最初の接続は引用元の前に切れ、2 本目の snapshot だけに引用元がある。読み直さずに [R1] が押せる印になり、題名が読める。 対象: file:frontend/src/features/workflows/AssistantChat.tsx

- sources missed while the phone slept appear after the stream reconnects

### frontend/e2e/assistant-run-inline.spec.ts

目的: 目的: 返事のコマンドの「▶ 実行」が、画面の中（確認のシートの実行の枠）で走り、出力・状態・止める・閉じるが出ること、 sudo がパスワードを求めたらポップアップで受け、入力欄をすぐ空にして POST の本文だけに載せること （API は模擬。パスワードが画面・URL・保存に残らない）。320px と 1280px・ダークとライトを撮る。 根拠: 2026-11-28 利用者「コンソールコマンドをユーザ側で実行できるように。管理者パスワードが必要ならポップアップで 入力できるように。LLM が実行できないコマンドもコンソールへ移動せずに実行したい」。

- inline run: output, password popup, finish (${width}px ${scheme})
- inline run: cancelling the password popup sends Ctrl-C
- inline run: attach the result to the chat input

### frontend/e2e/assistant-secret-lock-topbar.spec.ts

目的: 目的: AI アシスタントの上の行（「auto」のボタンの右）にある「秘密の会話」の鍵のボタンを守る。 新しい会話で押す→ロックのシート→ロックして始めるで閉じた鍵・入力欄の 🔒・送ると confidential:true で作られる／ 既存の会話で押すと同じシートが開き、この会話をロックで API が呼ばれ閉じた鍵／やめるは何も変えない／ ロックの入口はシート 1 つ（2026-11-29 利用者「不用意に会話のロックを防ぐ」「道は関所に集める」。以前の確認ダイアログは無くした。 シートの中身・金庫の会話は assistant-lock-sheet.spec.ts）／閉じた鍵は説明だけで解除の操作が出ない／320px で上の行の要素が重ならずはみ出さない（ライト・ダーク）。 根拠: 2026-11-21 利用者「Web 検索などの通信ロックは重要なので、分かりやすいところに置きたい。右上の『auto』の右側に、鍵が開いているマークを」。 撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。

- secret lock button in the top bar (${label}, ${scheme})

### frontend/e2e/assistant-secret-model-auto.spec.ts

目的: **未記入**

- locked model agrees with settings, send and queue (${name})
- new secret draft with a cloud selection creates the protected conversation before routing
- a failed protected model-list request cannot expose the open picker
- a selected external OpenCode model also displays local Auto after locking
- an unconfirmed existing conversation cannot send, even when privacy loading fails

### frontend/e2e/assistant-team-conversation.spec.ts

目的: 目的: 会話から AI チームへ（CT1）。会話の入力欄の上に、その会話から頼んだチームのカードを出す。 - 下書き: 依頼書を読む・直す・「この内容で任せる」（直した文を送る）・「やめる」。押すまで走らない。 - 走っている: 進み具合・チームからの質問にカードで答える・「進み具合を説明して」で会話へ送る。 - 終わった: まとめ・「直してほしいこと」で入力欄へ下書き・チームの画面で取り込む。 ＋メニューに「AI チームに任せる」が出る。320px でもはみ出さない。 2026-12-20: 全操作を会話で（再開・取り込み・閉じる・止まった仕事のやり直し/外す）。取り込み・閉じるは 2 段の確認。 人を待つ 5 種だけをカードの上の「あなたの判断待ち」に出す。読み取りは一覧の要約（room）。入切（code_team）は会話に持つ。 根拠: 2026-11-29 利用者「AI アシスタントで色々話して、そのまま OpenCode で開発するか AI チームに依頼するかを選べる。 AI チームを選んだら、AI アシスタントで進捗や結果の説明・質疑・修正依頼ができると良い」。

- 会話のチームのカード: 判断待ち・下書き・質問・取り込み・止まった仕事（${width}px）
- 上の行の判断待ちの印は全チーム横断で、別の会話へ移れる（390px）
- ＋の Nexarch の入切は会話に保存される（390px）
- ＋の Nexarch のトグルで AI チームに任せる（390px）
- 会話を開いている間の新しい質問で知らせて札を開く（390px）
- ほかの機械へ任せたチームのカード（${width}px）
- 相手が許可すると、＋に AI チームの入口が出る（${width}px）
- 下書きの場所と札の速さ・切断・現在形（${width}px）
- OpenCode の動かない機械で AI チームに頼む（${width}px）

### frontend/e2e/assistant-technical-diagrams-japanese.spec.ts

目的: Purpose: completed locked replies with Japanese node labels render on mobile, unsafe lookalikes stay code. Basis: a 15-node diagram containing fullwidth slashes fell back to code on the user's iPhone.

- Japanese graph input retains glyphs and blocks unsafe labels
- completed confidential Japanese flow and unsupported fences on mobile

### frontend/e2e/assistant-technical-diagrams.spec.ts

目的: The diagram input is synthetic. No real conversations, hardware specs or provider calls.

- technical diagrams ${width}px ${theme}
- live diagrams require database completion; OpenCode uses one reply-wide budget

### frontend/e2e/assistant-usb-devices.spec.ts

目的: 目的: OpenCode の会話から USB 機器（M5Stack など）をプロジェクトの箱へ渡せること。機器が 1 台以上つながっているときだけ ＋のメニューの最後に「USB」の行が出る（機器の名前・いまの状態・渡す/渡さないのスイッチ）。スイッチで自動（全部）⇄切の PUT が飛び、渡している間は＋に印が付く。行を押すとシート（機器の一覧・切／自動／選ぶ・道具の有無）が開き、 シートの「自動」でも PUT が飛ぶ。返事に Permission denied が出たら、その下に案内が出て同じシートが開く。 つながっている機器が無ければ行は出ない。作業フォルダの横の古い「USB」の札は出ない（＋と二重にしない）。 320px・390px・1280px とも横にはみ出さない・押せる所は 44px 以上。 根拠: 2026-11-27 利用者「OpenCode で開発したソフトが USB 経由で書き込めない（M5Paper）」「M5 や iOS、Android の開発」。 2026-11-29 利用者「OpenCode 利用時の USB 接続許可もプラスメニューにて操作したい」（札から＋の中へ移した）。 API と WebSocket は模擬する（実機・箱を動かさない）。

- USB row in the plus menu, sheet and error hint (${width}px)
- USB switch is reachable with the keyboard
- no USB row when no device is connected

### frontend/e2e/assistant-voice-modes.spec.ts

目的: 目的: AI アシスタントの TTS 返答（回答の主要な文言を声で読む）と会話モード（話して黙ると送り、回答を読み、 また聞く。停止まで交互に続く）。読む文言からコード・表・URL・出典を除くこと。読み上げ中はマイクの音を 送らないこと。320px と PC 幅ではみ出さないこと。 根拠: 2026-11-19 利用者「TTS 返答モードではチャットの主要な文言を音声で回答」「会話モードは一定の入力停止を 検知して LLM が回答し、停止ボタンを押すまで交互に会話が続く」。 API・WebSocket・マイク・音声合成は模擬する（LLM・音声認識・TTS を動かさない）。

- speakable text keeps the main words and drops code, tables, links and sources
- conversation mode sends after a pause, speaks the reply and listens again until stopped (${width}px)
- TTS reply mode reads the finished answer and is remembered
- a reply is read once by the tab that sent it, not by another tab watching the same chat
- a streaming answer is cut at sentence ends and every part is read once
- TTS reply mode starts reading while the answer is still being written
- leading and trailing silence of each synthesized piece is cut so pieces join without gaps
- a long answer is played in order with a sentence-sized pause between pieces
- after reading aloud, the microphone still opens on an iPhone-like audio session
- a streamed answer with markdown is read without skipping or reading symbols
- a finished answer that differs from the streamed one is not read twice nor skipped
- progress lines are not read, and a rewritten head does not make the answer read again
- turning reading off mid-answer silences it, and the rest of the stream does not restart it

### frontend/e2e/assistant-workspace-header-and-plan-card.spec.ts

目的: 目的: (1) 作業場を選んだ OpenCode のヘッダの札は、会話のモデル（auto）ではなく作業場のモデルの並びの先頭 （opencode-go/glm-5.3 → 「GLM-5.3（作業場）」）を出すこと。(2) ファイルを変えていない回（プラン）の完了カードには 「レビューして」を出さず、ファイルを変えた回には出すこと。 根拠: 2026-11-23 の評価（ヘッダが auto のままで、どのモデルが動くか分からない・プランの回にレビューが出る）、ROADMAP U22。 API は page.route で模擬する（箱・OpenCode・LLM を動かさない）。

- header shows the workspace model; plan turn has no review button (${width}px)

### frontend/e2e/assistant-workspace-media.spec.ts

目的: 目的: 作業場の画面の記録（撮影・操作テストの動画）が、(1) チャットの完了カードの下に縮小画像と動画で出る（押すと大きく・消された記録は「消しました」）、 (2) 作業場の結果のカードの「画面の記録」で一覧され、1 件ずつ消せる・まとめて消せる（確認つき）、 (3) 設定 → 開発（作業場）で全作業場の合計が見え、一斉に消せる（確認つき）・自動で消す設定が保存される。320px でも横にはみ出さない。 根拠: 2026-11-23 利用者「スクリーンショットや操作テストの動画をチャットに出し、容量をとるので後で個別・一斉に消せるように」（ROADMAP U28・U34）。 API は page.route で模擬する。画像は data URI の 1px の PNG、動画は 200 を返すだけ（再生内容は問わない）。

- workspace media in chat and result card (${width}px)
- workspace media settings bulk delete (${width}px)

### frontend/e2e/assistant-workspace-resume.spec.ts

目的: 目的: 作業場の「保存と中断・再開」の画面（2026-11-22）。 中断・止めた OpenCode の回のメニューに「続きから」が出て、押すと resume API が呼ばれる。 結果のカードに main の進み・ディスクの空きの注意・ぶつかったときの「OpenCode に直させる」ボタンが出る。 作業中の作業場を消すときは確認の文言が強くなる。320px でも横にはみ出さない。 根拠: 2026-11-22 利用者「作業場のコードはどういうタイミングで実際に保存されるのか。途中で停電や再起動した 場合はどうなるのか。中断して再開できるのか。…問題がないように実装してほしい」。API は page.route で模擬する。

- interrupted workspace turn has a resume action that posts the message id (${width}px)
- workspace result card warns about main progress, disk and conflicts (${width}px)
- conflicts show the files and ask OpenCode to fix them (dark, 320px)
- a resumed turn does not offer resume again (1280px)
- deleting a working workspace asks to stop it first (1280px)

### frontend/e2e/background-return.spec.ts

目的: 携帯で背面に回して戻すと「再接続中」が居座っていた。 戻ったときは socket の readyState を信用せず、必ず繋ぎ直す。 */

- returning from the background reconnects quickly

### frontend/e2e/blank-screen.spec.ts

目的: 目的: 画面が白くならない。設定の繰り返し読み込み・描画中の例外・機能の停止で、案内かリダイレクトが出る。 評価: 設定を繰り返し読み込んでも描画が空にならず、エラーが無い。描画中に投げる画面は「この画面を表示できません でした」を出して他の画面へ移れる。機能が止まったらルーターを組み直さず転送する。 対象: feature:shell, feature:settings

- settings loads repeatedly without blanking
- a throwing page shows a message instead of a blank screen
- a feature turning off redirects instead of rebuilding the router

### frontend/e2e/button-sweep.spec.ts

目的: Patent と Knowledge のボタンを、入力を入れて押し、結果まで確かめる（検証用インスタンス・1280px）。 根拠: 2026-11-21 利用者「各ボタンなどの機能動作も確認して」。 検証用インスタンスにはローカルのモデル・埋め込みが無いので、AI のボタンは「押せない理由が出ること」までを確かめる （AI の実行結果は本番の評価 ~/ControlDeck-評価/ で確かめる）。外部へ送るボタン（取得する・いま取得）は押さない。 押したボタンと結果の一覧は test-results/button-sweep.json に書く。 外へ送る検索語の「確認のチェックボックス」は 2026-11-22 に無くなった（サーバーが案件の未公開の文章との重なりを自動で検査する形へ 置き換え。features/patents/Sources.tsx の OutboundNote、patents.spec.ts「ウォッチは確認のチェックが無く…」と同じ根拠）。 この spec は古い形（チェックを入れるまで送れない）を探して main でも落ちていたので、いまの形 （チェックは無い・1 行の説明が出る・検索語を入れれば押せる）を確かめるように直した（2026-11-29）。 */

- Patent と Knowledge のボタンの動作（1280px）

### frontend/e2e/chat-memory.spec.ts

目的: 目的: AI の記憶の画面（設定の一覧・編集・削除・守る・すべて消す）と、答えの下の「記憶を n 件使いました」、 AI 設定の「この会話で記憶を使わない／この会話を記憶に残さない」の切り替えを守る（PC 1280・モバイル 320）。 守りの要点: 守られた記憶は印つきで出る・秘密の会話・特許から作った記憶は「守りを外す」が押せない・ 秘密でない会話の答えの下の記憶には守られた記憶が出ない（件数もサーバーが数えた normal だけ）。 根拠: 2026-11-23 利用者「保護された会話や特許のアイデア関連の記憶はインターネット検索を保護されていない会話には露呈できない」。 API は page.route で差し替える（LLM・記憶の保存先を動かさない）。撮影は test-results/ へ。

- memory settings: list, edit, protect, delete, clear (${width}px)
- answer shows the memories used; toggles are per conversation (${width}px)

### frontend/e2e/citation-marks.spec.ts

目的: 出典の印（[R12]）・数値の根拠の印（?）。 目的（利用者 2026-12-03「数値などに引用マークをつけてタップすると移動できるように」「エビデンスの確認と紐付けデータの保存は重要」）: - 解析（画面なしの単体）: [R1]・[R1, R3]・全角［R1］・数値＋単位・根拠なしの印・Text Fragment（守る資料には付けない）。 - 画面（調査の詳細。チャットの回答も同じ部品）: 印を押す → 小窓（種類・抜き書きの数値を強調）→ 「出典へ移動」で Text Fragment つきの新しいタブ・ 「一覧の項目へ」で一覧の項目を強調。根拠のない数値の「?」を押すと根拠なしの説明。320px と 1280px で横にはみ出さない。 対象: feature:knowledge, file:frontend/src/features/knowledge/CitationMarks.tsx, file:frontend/src/features/knowledge/citations.ts */

- 解析: 出典の印は半角・全角・複数番号を読む
- 解析: 数値は数＋単位だけ（年・番号は数えない）
- 解析: 印のある文の数値は印が根拠、無い文は根拠なしの印、結び付きがあればその根拠
- 解析: DeepResearch の [1]・[1, 3]（数字だけ）は出典の一覧がある本文だけで印にする
- 解析: 印の前後の隙間は詰める・未検証の数値は ? と区別する
- 解析: 抜き書きの該当の数値を強調・Text Fragment は公開の Web にだけ
- 出典の印: 押す → 小窓 → 出典へ移動・一覧の項目へ・根拠なしの ?（${width}px）
- DeepResearch のレポート: [1]・[1, 2] が印になり、小窓・一覧の項目へ・根拠なしの ?（${width}px）
- 調査の主張: 未検証の数値は「未」の印、根拠なしの数値は「?」（${width}px）
- mixed named citation families do not infer a naked number

### frontend/e2e/client-id.spec.ts

目的: 目的: クライアント ID の生成が、randomUUID・getRandomValues・crypto 無しの いずれでも契約の形で一意に出る。 評価: randomUUID があればそれを使い、無ければ getRandomValues、crypto が無く ても backend の形式に合う。crypto 無しで 1000 個が一意。 対象: feature:shell, file:frontend/src/lib/clientId.ts

- uses randomUUID when available
- uses getRandomValues when randomUUID is unavailable
- works without crypto and satisfies the backend contract
- generates 1000 unique identifiers without crypto

### frontend/e2e/commander-runpod.spec.ts

目的: Nexarch の RunPod のタイル（endpoint・Pod の状態・今日の使用額・起動/停止）と設定のシートの画面の E2E。API はモック（実際の RunPod へは呼ばない）。 目的: 鍵が設定済みなら「コンソールの並びと同じ見た目」の RunPod のタイルが並び、冷えた起動中は「起動中…」と出る。 上限が未設定なら「上限を決めてください」が出て Pod を起動できない。鍵の値は画面のどこにも出ない。320px で横はみ出しが無い。

- RunPod ${label}px: タイルに状態・モデル・使用額が並び、起動中が見える
- RunPod ${label}px: 上限が未設定なら「上限を決めてください」で起動できない・設定のシート
- Settings ${label}px:「外部の GPU（RunPod）」のページに鍵・上限がまとまり、推論の機械からリンクされる

### frontend/e2e/commander-swarm.spec.ts

目的: Nexarch のスウォーム（担い手の自動の増減・分割・fanout・受け渡し）の画面の E2E。API はモック。 目的（docs/PLAN-nexarch-team.md「スウォーム」）: エキスパートのチームの操作でスウォームを入にする → 雛形から起きた担い手・ ノードごとの空き枠・分割の親子・fanout の候補と採用・受け渡しの印が出る。普段（エキスパート切）は 1 行だけ。 320px と 1280px で横はみ出しが無いこと。実際の CLI は起こさない。

- スウォーム ${label}px: 入にすると雛形から起きた担い手・親子・fanout・受け渡しが出る
- スウォーム ${label}px エキスパート切: 普段は 1 行だけ

### frontend/e2e/commander-team.spec.ts

目的: Nexarch の AI チーム（/commander?view=team）の E2E。API と端末の WebSocket はモック。 目的（docs/PLAN-nexarch-team.md T1）: チームを作る → メンバーに役割を付ける → タスクを作る → 担当へ送る → 報告を取り込む → 合格、の流れと、担当ファイルの重なりの警告・報告ありの印を確かめる。 T2a: 未検証の印・合格の確認ダイアログ・止まった／上限の印・通知の切り替えも確かめる。 T2b: チームの前提（brief）の編集・送る前のリセットの切り替え・確認のコマンドの入力と結果（✓／✗・出力）・ 「自動で直せず」（blocked）の印も確かめる。 T3a: ヘッドレスのメンバーを足す・実行中の表示（最後の行・経過・使用量）と止める・上限の方針（引き継ぐ／待つ）の切り替え・ 候補の順番の並べ替え・同時並列の設定・板の上の「同時に動いている数／上限」・作業場所と履歴（runs）の表示も確かめる。 T3b: 目標からチームを作る（チームリーダーの応答はモック）・役割の欄（自動の振り分け）・担い手の選び手（コンソールとモデルが別・ 考えるレベル）・引き継ぎ先を選ぶ（タスクのカードとコンソールのカード）・チームの既定（チームリーダー・保存先を一度だけ）。 利用者の決まり（2026-11-27）「不要な表示は隠し、必要ならエキスパートで開く」: 切（既定）と入の両方を撮る。 既存の T1〜T3a の流れはエキスパートを入にして通す（beforeEach）。タイトルに「エキスパート切」を含む試験だけ切のまま。 320px と 1280px で撮影し、横はみ出しが無いこと（モバイルは列が縦に並ぶ）を見る。

- AI チーム ${label}px: 作る → メンバー → タスク → 送る → 取り込む → 合格
- URL の ?view=team でチームが開き、コンソールの切り替えで戻れる
- AI チーム ${label}px: 未検証の印と合格の確認・止まった／上限の印・通知の切り替え
- AI チーム ${label}px: チームの前提・リセットの切り替え・確認のコマンドと結果・自動で直せず
- AI チーム ${label}px: ヘッドレス（実行中の表示・止める）・上限の方針・候補の順番・同時並列
- AI チーム ${label}px: ヘッドレスのメンバーを足す
- AI チーム ${label}px: エキスパート切で目標からチームを作り、板は題・状態・担当だけ → 入で詳細（自動の振り分け）
- AI チーム ${label}px: 担い手の選び手（コンソールとモデルが別・考えるレベル）と役割の保存
- AI チーム ${label}px: エキスパート切でも引き継ぎ先を選べる（タスクのカードとコンソールのカード）
- AI チーム ${label}px: チームの既定（チームリーダー）と保存先を一度だけ選ぶ
- AI チーム ${label}px: エキスパート切で一文の依頼 → 時系列（計画・進み具合・質問に答える・結果・取り込む）
- AI チーム ${label}px: エキスパート入で板・MCP の呼び出しの履歴・使用量が出る（止まったら再開）
- AI チーム ${label}px: エキスパート切でも担い手の状態（作業中・待ち・止まった・済み）が色・形・文字で分かる
- AI チーム ${label}px: 資料を添えてこのチームへ頼む・メンバーの状態を開く・チームの前提を切り替える

### frontend/e2e/commander.spec.ts

目的: AI Commander（/commander）の E2E。API と端末の WebSocket はモック（実 CLI を動かさない）。 目的（c1-spec.md「E2E」の項目）: - ＋ コンソールのシートの流れ（未導入の CLI は選べない・アカウント・作業フォルダ・個数・表示名） - タイル（1280px）とモバイル 320px の 1 つずつ（リスト → 全画面） - アカウントを作る・消す（確認ダイアログ） - ロック（鍵の切り替え・ロック中は閉じるが無効・一括はロック中を飛ばす・409 の知らせ） - 自動で戻す（全体）の設定（エキスパートのときだけ出す・切った設定を覚える） - 320 と 1280 のライト・ダークの撮影 根拠: 2026-11-28 利用者「Nexarch のコンソールモードでは、開いているコンソールごとに、ロックをかけるようにしてほしい」 （勝手に落とされるのを防ぐ）。ロックの API と状態はモックで確かめ、本物の tmux には触らない。

- モバイル 320px: 一覧から 1 個ずつ開き、閉じる・削除も確認できる
- ＋ コンソール: 未導入は選べない・アカウント・フォルダ・個数・表示名を選んで開ける（320px）
- ＋ コンソール: 「新しい作業場所（自動の名前）」が既定で、名前を入れて開ける（${width}px）
- アカウントの管理: 同じアカウントの印・伏せたメール・使っている先の知らせ・既定は一覧から外す（${label}px）
- アカウントの管理: 一覧・作る・消す（確認ダイアログ）（320px）
- PC 1280px: タイル 2 列で並べ、押すと大きく開く（ライト・ダークの撮影も）
- ロック: 鍵は押すたび切り替わり、ロック中は閉じられない。一括はロック中を飛ばす（320px）
- ロック: 画面が古くロック中だったとき（409）は日本語で知らせる（320px）
- 自動で戻す（全体）: エキスパートのときだけ出て、切った設定を覚える（1280px・ライト/ダーク）
- 設定: AI の CLI（Nexarch）の分類に 3 つの CLI が出る（320px）

### frontend/e2e/companion-apps.spec.ts

目的: 目的: 設定 › アカウント › コンパニオン機器の「配布中のアプリ」に、機種ごと（StopWatch・CoreS3）の版が出て、未登録の機種も分かる。 コンパニオン（StopWatch だけ）は CoreS3 の欄を出さない。古い応答（boards なし）でも StopWatch の版を出す。M5OS ELF のみは従来の版と区別する。PC 幅と 320px・ライトとダークで崩れない。 評価: /companion/apps と取り込みは模擬（GitHub へは行かない）。取り込みのボタンが該当のアプリの id で呼ばれること、横にはみ出さないことを確かめる。 根拠: 2026-12-06 利用者「M5CoreS3 用の ChaosWatch を ControlDeck に登録しておいて。繋げた機器に対応するアプリだけ選択できるようにして」。 対象: route:companion-apps-github, file:frontend/src/features/settings/CompanionSettings.tsx, file:frontend/e2e/companion-apps.spec.ts

- shows the app versions per board

### frontend/e2e/companion-model.spec.ts

目的: 目的: 設定 › アカウント › コンパニオン機器の行で、その機器だけの「使う LLM」を選べる。PC 幅と 320px で崩れない。 評価: 実在の機器（API で組み付け）の行に選択が出て、クラウドを選ぶと PUT /companion/devices/{id}/model にそのモデルの id が飛び、 手元／クラウドの別が選択肢に出る。横にはみ出さない。一覧と保存の応答は模擬（実 OpenRouter は呼ばない）。 対象: route:ui-api-companion, file:frontend/src/features/settings/CompanionSettings.tsx, file:frontend/e2e/companion-model.spec.ts

- picks the LLM per companion device without overflow

### frontend/e2e/companion-usb.spec.ts

目的: 目的: 設定 › アカウント › コンパニオン機器の「USB でつないで登録」で、家の Wi-Fi を預け（パスワードは画面へ戻らない）、登録済みの機器は名前で見分け、 USB の機器を選んで登録し（名前は空なら送らず機種から自動・入れたらそれを送る。2026-12-09 利用者「名前勝手につけてくれない？」）、結果（つながった／パスワード違い）が読める。使用中の口は押せない。PC 幅と 320px・ライトとダークで崩れない。 評価: /companion/usb・/usb/wifi・/usb/provision は模擬（実機の USB は触らない。実機は PR に記録）。保存の本文にパスワードが入り、 空のときは送らないこと、使用中の口のボタンが無効なこと、横にはみ出さないことを確かめる。 対象: route:companion-usb-provision, file:frontend/src/features/settings/CompanionSettings.tsx, file:frontend/e2e/companion-usb.spec.ts

- registers a USB device with the saved Wi-Fi
- saves a secondary Wi-Fi and warns when the launcher does not support it

### frontend/e2e/companion-voice.spec.ts

目的: 目的: 設定 › アカウント › コンパニオン機器の行で、その機器だけの「読み上げの声」と速さを選べ、試聴できる。PC 幅と 320px で崩れない。 評価: 実在の機器（API で組み付け）の行に声・速さの選択と試聴ボタンが出て、選ぶと PUT /companion/devices/{id}/voice に声・速さが飛び、 試聴は既存の POST /speech/tts へ選んだ声・速さで飛ぶ。横にはみ出さない。一覧・保存・合成は模擬（本番の TTS は呼ばない）。 対象: route:ui-api-companion, file:frontend/src/features/settings/CompanionSettings.tsx, file:frontend/e2e/companion-voice.spec.ts

- picks the reading voice per companion device without overflow

### frontend/e2e/dev-workspace-settings.spec.ts

目的: 目的: 設定 → AI の使い方 → 開発（前の名前: 開発（作業場））に、役割の編集欄・隔離・ディスクの下限が出て、編集が既存の API（workflow・settings）へ届くこと。 根拠: 開発の設定が OpenCode 画面・AI アシスタントに散らばっていたので 1 か所に集めた（ROADMAP U10）。新しい設定値は持たない。

- dev workspace settings at ${width}px

### frontend/e2e/diagnostics-load.spec.ts

目的: 目的: 診断の「負荷の記録」が、期間の切り替え・要約・グラフ・出来事の縦線を出し、320px と PC 幅で 横にはみ出さず、エキスパートの切/入で詳細（メモリ・ディスク・書き出し）が出し分けられること。 根拠: 2026-11-29 利用者「診断機能を拡張し、処理負荷率や読み書き、メモリ利用率などを計測しておき…」。 API は合成データで差し替える（記録は 1 分ごとに溜まるので、起動直後の検証用インスタンスには無い）。

- diagnostics load history (${width}px, ${scheme})

### frontend/e2e/diagnostics.spec.ts

目的: 目的: 診断の画面が実データで開き、要の欄が出て、レポートに秘密（メールアドレス）が出ないこと。 根拠: 2026-11-17 診断の追加。同日、携帯でカードが右へはみ出した（ページの横幅だけ見ていて見逃した）。

- diagnostics page shows self-test, restarts and a redacted report (${width}px)

### frontend/e2e/display-settings.spec.ts

目的: 目的: 設定 → 機能と拡張 → この PC の動き →「画面表示（RAM の解放）」の見え方を守る。 補助が未設定なら案内（sudo ./deck.sh service を 1 回）が出てスイッチは押せない／準備済みで入ならスイッチが押せて、押すと PUT が出る／ 切った状態では「なし」「入にする」が分かる／320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 利用者の依頼（2026-11-30）「RAM の占有を解放するため、ディスプレイ表示の有効化／無効化を選択できるように」。実機の gdm は触らない（API は page.route で差し替え）。 撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。

- display settings: setup note and switch (${label}, ${scheme})

### frontend/e2e/dr-claim-evidence.spec.ts

目的: 目的: DeepResearch の主張ごとの根拠（段 4）。主張の印を押すと、根拠の抜粋と出典の番号・位置が出る。 評価: PC と 320px で、印が押せ（24px 以上）、抜粋の窓が出て、横にはみ出さない。 対象: feature:assistant

- claim evidence mark opens the quote (${width}px)

### frontend/e2e/fan-temperature-margin.spec.ts

目的: 目的: ファン制御 v2 の設定画面で、利用者が決める最小限の値（上限温度・マージン）を編集して保存でき、 方式の選択・温度マップ・プリセットが無く（PID だけ）、推移に各部の温度とファンの回転数（rpm）が出て、 自動調整を確認してから始められること。iPhone 幅（320px）でも横にはみ出さないこと。 根拠: 2026-11-17 利用者の依頼「設定が多すぎて分からない・入れ子・プリセットが謎」で画面を作り直し、 2026-11-18 実機の比較で PID だけを残した（「いい方式のみ採用」「調整していないプリセットは消す。 デフォルトは残す」「回転数と各部の温度のグラフを出す」）。旧画面の「プリセットの保存・削除」と 「温度追従のマージン」の確認はこのファイルで置き換えた。 API は page.route で模擬する（実機の GPU とファンを動かさない）。

- fan limits and margin are edited and saved at ${width}px
- only the PID control is offered and the history shows each temperature and the fan rpm
- deviations from the log are shown and the controller is rebuilt from the log in one click
- auto tuning asks for confirmation, then shows its stage and a cancel button

### frontend/e2e/feature-auto-update.spec.ts

目的: 目的: 設定 → 自動の予定で毎日の自動更新のオン・時刻を保存でき、オプション機能の面の「今すぐすべて更新」で 一括更新の Job が始まり、終わると前回の結果（更新・失敗）が出ること。320px でも横にはみ出さないこと。 根拠: 2026-11-20 利用者「オプション機能を 1 日 1 回ぐらい時間を決めて自動でバージョンアップ。ボタンと時間設定を」。 API は模擬する（実際の更新は走らせない）。

- feature auto update settings and run now (${width}px)

### frontend/e2e/feature-boot-restore.spec.ts

目的: 目的: 再起動後に、有効だった Add-on（機能）の設定とライブラリの画面が復元して使える。 評価: 設定の行に「詳細と操作」と無効化が出て、埋め込みの bridge が ready になる。ライブラリが読 め、はみ出さず、エラーが無い。 対象: feature:features-registry, feature:addons

- restored ${feature.id} settings and library (${width}px)

### frontend/e2e/feature-outside.spec.ts

目的: 目的: この画面の外で動かし、登録だけしてある Add-on に「導入」を出さず、管理する場所（拡張機能）へ案内する。 評価: 札が「利用中」になり、導入・無効化・アンインストールのボタンが無い。「拡張機能で管理」でその Add-on の面へ移る。 つながらないときは「要対応」と理由、無効のときは「切」が出る。320px と 1280px で画面幅に収まる。 一覧は見本の返事（本物の Add-on には触らない）。 対象: feature:addons, feature:features-registry, file:frontend/src/pages/Settings.tsx 根拠: 2026-12-27 利用者「導入されているはずなのに、ボタン出てるよ」。

- オプション機能: 外で動かしている Add-on は導入済みに見える（${width}px）
- オプション機能: 外で動かしている Add-on の不調と無効が分かる

### frontend/e2e/file-archive-preview.spec.ts

目的: 目的: Files 画面で書庫の作成と、PDF・音声・動画のプレビューが、幅ごとの画面で安全に動く。 評価: zip・tar.gz の書庫を作る操作が API に届く。PDF はダイアログで表示され位置が収まる。音 声・動画のプレビューが開く。 対象: feature:files, api:POST /api/v1/files/archive

- archives safely and previews PDF/audio/video in responsive surfaces

### frontend/e2e/files-mount-roots.spec.ts

目的: 目的: Files の開始位置に /data1tb・/data2tb（あるものだけ）が選べ、選ぶとその中が開く。AONEXIS の data は開けず 403 になる。 根拠: 利用者の依頼（2026-11-30）「Files にて /data1tb、/data2tb をルートとして選択できるように」。守る資料の置き場・DB・鍵は拒否のまま。 検証用インスタンスの data は一時の場所なので、本番の data には触れない。この機械に /data1tb が無ければ skip。撮影: E2E_SHOT_DIR。

- files: data disk roots are selectable (${label})

### frontend/e2e/frontier-models.spec.ts

目的: Models の「フロンティアモデル」: キーは「API キー」の面の行と同じ部品で入れる（2026-11-29 利用者が入力を 1 か所に決め、12-26 に部品を共有）→ 有効 → モデルを選ぶ → 外部への送信を許可、を 320px で通す。 API は page.route で差し替える。本物の設定には書かず、外部へも送らない。 */

- キーは Settings で入れ、有効にし、モデルを選び、確認のうえで外部への送信を許可できる（320px）
- OpenRouter の費用・入力の扱い・残高が見え、並べ替えと絞り込みができる（320px）
- 賢さ・コンテキスト・価格・対応機能・提供元を組み合わせて絞り込める（${width}px）
- 一覧を取り直せて、アカウントの設定で除外されたモデルが見える（${width}px）
- Claude の表示名で検索しモデル ID を保存できる（${width}px）

### frontend/e2e/generated-blazor-gui.spec.ts

目的: 目的: 生成した Blazor の Entity 画面（サインイン・一覧・作成・更新）が、モバイルとデスクトップ で描画され、セッションを守る。 評価: サインインの見出し、一覧の見出しと行の表示、更新の反映。セッションの cookie は JS から読めず 、CSRF なしは 401。 対象: feature:app-studio, feature:project-lab

- renders generated Blazor Entity UI at mobile and desktop widths

### frontend/e2e/generated-blazor-navigation.spec.ts

目的: 目的: 生成した Blazor の固定の成功・失敗ページへの遷移が、320px で動く。 評価: 成功は /done、失敗は /errors へ遷移し見出しが出る。横にはみ出さない。 対象: feature:app-studio

- uses generated fixed success and error page navigation at 320px

### frontend/e2e/generated-blazor-query.spec.ts

目的: 目的: 生成した Blazor の型付きの Entity・API クエリが、安全な絞り込みとページングで動く。 評価: 取得失敗は一般的な文言で内部の詳細を出さない。表の busy 状態、件数表示、API の結果の行が出る。 対象: feature:app-studio

- runs typed entity and API queries with safe filtering and pagination

### frontend/e2e/generated-blazor-state.spec.ts

目的: 目的: 生成した Blazor の型付きのクライアント状態が、メモリ上で保たれ、安全な消費側へ反映される。 評価: 共有の入力が複数の表示へ反映される。HTML は文字として表示され要素にならない（XSS を防ぐ）。成功 ・失敗の表示が出る。 対象: feature:app-studio

- keeps generated typed client state in memory and updates safe consumers

### frontend/e2e/gpu-settings.spec.ts

目的: 目的: 設定の「GPU 設定」で、周波数と電圧を別々に指定でき、試験設定は入力欄を埋めるだけで「適用」を押すまで書かないこと。 設定値と実測を分けて見られ、Models の共通設定から電力・静音が移り、移動ボタンが消えていること。 根拠: 2026-11-18 利用者「電力制限 210 W のままホットスポット温度を下げたい」。API は模擬する（実機へ書かない）。

- GPU settings apply only on request (${width}px)

### frontend/e2e/guard-categories.spec.ts

目的: 設定「守りと費用」の「資料の区分」（資料のカテゴリごとに、公開・守る資料・自分の案件・AI 利用不可を選ぶ）の受け入れ E2E。 目的: - ふだん（エキスパート切）は、カテゴリの行ごとに区分を選ぶ・件数が出る・保存と既定へ戻すだけ。条件・順番・行の追加は出ない。 - 区分を変えて保存すると表が変わり（再読み込みしても残る）、既定へ戻せる。 - AI 利用不可（ライセンスで AI 利用が禁じられた資料）を別の区分へ緩める保存は、理由と確認が出て、確認するまで保存されない。 - エキスパートでは条件・順番・行の追加が出る。320px・1280px ではみ出さない。 評価: 検証用インスタンスの実 API（GET/PUT/DELETE /knowledge/access-rules）を通して、画面の表示・確認・保存を確かめる。 対象: route:/settings, api:GET /knowledge/access-rules, api:PUT /knowledge/access-rules, api:DELETE /knowledge/access-rules, file:frontend/src/features/settings/AccessCategories.tsx, file:frontend/src/features/settings/GuardSettings.tsx 根拠: 2026-12-20 利用者「公開、非公開の判定をカテゴリごとに設定で変更できるように」。決まりは AGENTS.md「UI ルール」。 検証用インスタンスの架空のデータだけを使う。SETTINGS_SHOT_DIR があれば写しを残す。 */

- 資料の区分: 選んで保存・確認・既定へ戻す（${width}px）
- 資料の区分: エキスパートでは条件・順番・行の追加が出て、足した行を保存できる
- 資料の区分: 行を開いて取得の処理と保護の方針を変える・カスタムの印・行ごとに既定へ戻す・緩める変更は確認（${width}px）

### frontend/e2e/home-marquee-mobile.spec.ts

目的: ホームのテロップを「実機のモバイルに近い条件」（390x844・DPR 3・タッチ・CPU を遅く）で 15 秒測る。API・WebSocket はモック。 目的: 3 秒ごとのメトリクス更新と重なっても、①テロップの DOM が 1 件も作り直されない（mutation 0・animate の付け直し 0） ②長いコマ（> 33ms）の数と最大が小さい ③transform が流れの途中で巻き戻らない。結果は test-results/home-marquee-mobile-*.json。 根拠: 2026-11-25 利用者「まだ 3 秒ごとっていうのが直ってない気がする」（モバイルでだけカクつく）。 */

- ホームのテロップはモバイル条件（CPU ${rate} 倍遅く${multi ?

### frontend/e2e/home-smooth-motion.spec.ts

目的: 目的: ホームの数字・輪の弧・線グラフが、値の届く間隔（約 2 秒）をかけて滑らかに動き、「動く→止まる」を繰り返さないこと。 2 秒ごとに大きく変わる模擬の値を流し、requestAnimationFrame ごとに 3 つの値を読む: - CPU の数字（画面の文字）・GPU の輪の弧（stroke-dashoffset の実測値）・CPU の線グラフ（グループの translateX の実測値）。 - 止まっている時間: 同じ値が 250ms より長く続いた時間の合計 ÷ 全体 が 2 割以下。 - 最大の 1 コマの変化 ÷ 全体の変化の合計 が 1/10 以下（跳ばない）。 動き「控えめ」では数えずにその場へ置き換える（動かない）ことも確かめる。 根拠: 2026-12-02 利用者「画面動いてるけど、1 秒ごとにカクカクって感じ」。原因は 600ms で終わる動きが 2 秒ごとに止まること（flow.ts）。 2 秒ごとに CPU・GPU が 20 と 80 を行き来する（1 回に 60 動く＝動きが止まれば誰にでも分かる）。 */

- ホームの動き: 数字・輪の弧・線グラフが止まらず跳ばない（2 秒ごとの値）
- ホームの動き: 控えめでは数えず流さず、その場へ置く

### frontend/e2e/home-summary-calls.spec.ts

目的: 目的: ホームのデータ源が要約 1 本になり、開いて 1 分の間に呼ばれる API が「要約＋グラフの種＋（WebSocket）」だけになること。 - 開いた時: 旧い個別の取得（capacity・cloud-summary・jobs・home-notices・alert-events・apps・overview・news の items/digests/settings・ cloud・account）を 1 本も呼ばない。 - 開いたあとの 1 分（時計を進めて数える）: 呼ばれるのは /home/summary だけ（待機 15 秒 → 4 回前後）。承認の 30 秒ごとの取り直しは止まる。 - 通知の行を閉じたあとは要約を 1 回だけ取り直す。 根拠: docs/design-home-redesign.md 5.3・5.4（1 分あたり約 42 回 → 4 回）。段 2（2026-12-01）。API は実体（検証用インスタンス）を使い、 数えるだけ。ホームの見た目・testid は他の home-*.spec.ts が確かめる。

- ホーム（既定の新しい画面）: 開いて 1 分の間に呼ばれるのは要約だけ（旧い個別の取得を呼ばない）
- ホーム（新しい画面・エキスパート）: 通知の行を閉じたあと、要約を 1 回だけ取り直す

### frontend/e2e/home-wave.spec.ts

目的: 目的: ホームの CPU・RAM の線が、時間どおりに左へ進むこと。値が届くたびに山が伸び縮みしたり、横へ跳んだりしないこと。 根拠: 2026-12-26 利用者「ホームの波形のリソース波形がおかしい」。届いた点を頭から数えて 60 等分していたので、値が 1 つ届くたびに 全部の区切りがずれ、同じ山の高さが 46→32→59 と変わり、線は 1 点ぶん右へ戻っては流れていた（本当に進むのは約 1/7 点）。 対象: feature:system, file:frontend/src/features/home/useMetricSeries.ts, file:frontend/src/features/home/Spark.tsx 評価: 15 分の履歴（鋭い山が 5 つ）のあとへ 2 秒ごとに値を足し、線の点を届くたびに読む。 - 終わった区切りの高さは、横へずれても変わらない。 - 横へずれた量は、進んだ時間（÷ 15 分）と一致する。 - 本体を起動し直した直後（生の値が少ない）でも、1 分平均が左の側を埋める。

- ホームの線: 山は形を変えず、進んだ時間のぶんだけ左へ動く
- ホームの線: 起動し直した直後も、1 分平均が左の側を埋める
- ホームの流れ: 開いた直後から、4 つの線が左の端まで埋まる

### frontend/e2e/ios-keyboard-field.spec.ts

目的: iPhone: キーボードが出ても、触った入力欄が見える範囲に出る（AI アシスタント以外の画面でも）。 根拠: 2026-11-21 利用者「設定の API キーの入力欄をタップするとキーボードが上がって入力欄が消え、貼り付けられない」。 実機（iOS 18.7、設定の画面）: innerHeight 932 のまま、visual viewport だけ 517 に縮み、殻は 932 のままだった。 殻を見える範囲に合わせる useKeyboardViewportFit を AI アシスタントだけが呼んでいたため。 Chromium はキーボードで visual viewport だけを縮められないので、visualViewport を偽物にして iOS と同じ値を作る。 */

- iPhone: キーボードで visual viewport が縮むと、設定の入力欄が見える範囲に出る
- iPhone: キーボードが出ると、シートが見える範囲に収まり入力欄が見える（Nexarch のアカウントの管理）

### frontend/e2e/knowledge-block-tools.spec.ts

目的: 図表 1 つ単位の読み直し（読み取りハーネス）: 軽量な原本の見比べの下の「図表の読み直し」から、 読み直す → 今の読みと並べて表示 → 採る／戻す。「崩れている」の印。 目的（利用者 2026-12-02「図が崩れていた場合個別に再変換できるようにして」「普段は目立たせず・390px でも押せる大きさ」）: - 普段は閉じた「図表の読み直し」だけ（エキスパートでなければ）。開くとこのページの表・グラフが並ぶ。 - 「読み直す」で Job が走り、終わると今の読みと新しい読みが並び、「この読みを採る」で採れる。 - 操作のボタンは 390px でも 44px 以上。横にはみ出さない。 応答は page.route で差し替える（検証用インスタンスには文書が無い）。写真は環境変数 BLOCK_PHOTO_DIR があれば撮る。 */

- 文書: 図表を読み直して、今の読みと並べ、採る（${width}px）
- 文書: 👁️（VLM）でページ全体と図表を読み、分類つきで今の読みと並べる／VLM に渡せない資料では押せない
- 文書: VLM に渡せない資料では 👁️ を押せない

### frontend/e2e/knowledge-book-detail.spec.ts

目的: Knowledge › 資料 › 本の詳細: 著者・出版社・年の表示と「本の情報を補う」・章ごとに読む・取り込み中の段とページの表示。 目的: 本の詳細に著者・出版社・出版年・ISBN が出て（足りなければ「本の情報を補う」が出て Job の進みが見え）、目次から作った章の一覧が出ること。 章を押すと、その章の範囲の原文と訳（並べて）・軽量な原本の見比べ（章のページの範囲だけ）が開き、「この章の全文を訳す」は章の範囲 （start・end）を翻訳キューへ入れること。目次の無い本は章の欄を出さない。節・文字位置・モデルの選択はエキスパートのときだけ。 取り込み中の表示（JobProgress）は、段（文字・配置・表・グラフ・索引）の今の段と「x / y ページ」を出すこと。 320px と PC 幅で横にはみ出さないこと。 評価: 架空の本の応答（API）を差し替えて画面を確かめる（本物の経路は backend/tests/test_book_detail_progress.py）。撮影は test-results/knowledge-book-detail-*.png。 対象: feature:knowledge, file:frontend/src/features/knowledge/library/BookChapters.tsx, file:frontend/src/features/knowledge/JobProgress.tsx 根拠: 2026-12-04 利用者「Knowledge の本まわりの改善を 3 つまとめて行う」。 */

- 本の詳細: 書誌と章の一覧が出て、章を開くと範囲の原文・訳・見比べが出る（${width}px）
- 本の詳細: エキスパートでは節・文字位置・モデルの選択が出る（${width}px）
- 本の詳細: 目次の無い本は章の欄を出さず、足りない書誌は「本の情報を補う」で補える（${width}px）
- 取り込み中の表示: 今の段とページの進み具合が出る（${width}px）
- 本の詳細（1,409 ページ級）: 図・表は 60 件ずつ・章で絞れて、本文は続きを取る（${width}px）
- 本文を読む: 探す・見出し・字の大きさ・続きから（${width}px）
- この本を読み直す: 古い段が既定で選ばれ、1 冊だけを読み直し、進みが出る（${width}px）
- 作り直しの画面: 段ごとの古い件数と、VLM の段の件数・目安が出る（${width}px）
- 本の名前を変更して同じ参照で開ける（${width}px）

### frontend/e2e/knowledge-books.spec.ts

目的: Knowledge › 資料 › 本: 購入した本（PDF・EPUB）の一覧と「本を入れる」入口。 目的: 「本」の分類が出て、題名・著者・出版社・年・章の数が並び、機密・手元の LLM だけで使うことが短く書いてあること。 本が 1 冊も無いとき、空の説明と「本を入れる」が出ること。「本を入れる」は端末で選んだ PDF・EPUB を実際に POST /knowledge/uploads で送り （進み具合・複数・失敗の日本語の理由）、戻りの upload_id を POST /knowledge/books/pdf-jobs へ渡すこと（2026-12-04 端末から入れる形へ）。 サーバーのパスで入れる欄はエキスパートのときだけ出て、PDF・EPUB 以外は送れないこと。320px と PC 幅で横にはみ出さないこと。 評価: 一覧と取り込みの応答を差し替えて画面を確かめる（本物の取り込みは backend/tests/test_knowledge_books.py）。撮影は test-results/knowledge-books-*.png。 対象: feature:knowledge, api:POST /api/v1/knowledge/books/pdf-jobs, file:frontend/src/features/knowledge/library/Library.tsx 根拠: 2026-12-04 利用者「DRM フリーの買った本の pdf があるが Knowledge のどこに入れたら、規格などとの統一抽出機能を使って図書として保存できるか？」。 */

- 本: 一覧に題名・著者・出版社・年・章が並び、機密の注記が出る（${width}px）
- 本: 空のときは説明と「本を入れる」が出て、端末のファイルを送れる（${width}px）
- 本: エキスパートではサーバーのパスでも入れられる（${width}px）

### frontend/e2e/knowledge-collection-groups.spec.ts

目的: Knowledge › 入れる › 置き場所（コレクション）: カテゴリの見出しごとにまとまること・置き場の削除がごみ箱を通ること。 目的: 内部の名前（books・chat-<会話ID>）のまま並ばず、本・特許・規格・調査・自分で作った置き場・会話・その他の見出し（件数つき）にまとまり、 表示名は利用者の言葉（books→本。会話は題名、消えた会話は「消えた会話（日付）」）で出ること。会話のまとまりは普段は畳まれ、開けること。 内部の名前はエキスパートのときだけ出ること。消すときの確認が件数と種類（本・守る資料・規格）を出し、決まった置き場は 「中身をごみ箱へ」（置き場は残る）、自分で作った置き場は「削除する」になること。1280px と 320px で横にはみ出さないこと。 評価: 一覧・確認・削除の API を作り物の応答に差し替えて画面を確かめる（分類と削除の本物は backend/tests/test_knowledge_collection_groups.py・test_knowledge_collection_trash.py）。 GROUPS_PHOTO_DIR を渡すと、各画面の写真をそこへ撮る。 対象: feature:knowledge, api:GET /api/v1/knowledge/collections, api:DELETE /api/v1/knowledge/collections/{name}, file:frontend/src/features/knowledge/CollectionGroups.tsx 根拠: 2026-12-05 利用者「books・chat-… と内部の名前のまま並び何が何だか分からない。カテゴリごとにまとめて」「置き場を全部消したら本が完全に消えた」。 */

- 置き場所はカテゴリの見出しごとにまとまり、会話は畳まれている（${width}px）
- エキスパートでは内部の名前が小さく出る
- 消す確認が件数と種類を出し、決まった置き場は中身だけ・自分の置き場は削除になる

### frontend/e2e/knowledge-counts.spec.ts

目的: Knowledge の入口の件数: Noesis にだけある資料（講座など）の件数は後から出る。手元の件数と画面は待たない。 2026-12-26 の刷新（docs/design-knowledge-ux.md §7）: 0 件の種類は札を並べない。読み込み中は種類ごとの「…」の札ではなく 1 行の知らせ、 読めないときは何も並べない（エキスパートだけ 1 行で知らせる）。 目的: 件数の API の応答が Noesis を待たない約束（remote=loading|unavailable）のとき、画面が先に出て、手元の件数は即出ること。 loading の間は数秒おきに取り直し、読み終われば件数に置き換わること。320px と 1280px で横にはみ出さないこと。 評価: GET /knowledge/documents の応答を差し替える。本物の API の速さは backend の test_material_kinds.py（Noesis が遅くても待たない）が見る。 対象: feature:knowledge, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/search/SearchHome.tsx 根拠: 2026-12-18 利用者「knowledge を開いたあと、各項目の件数が出るが、めちゃ重い」。 */

- Knowledge の件数: Noesis の件数は後から出る・読めなければ空の札を並べない（${width}px）

### frontend/e2e/knowledge-delete.spec.ts

目的: Knowledge › 資料: 資料を選んで消す・ごみ箱から戻す。 目的: 「選ぶ」か長押しで複数選択でき、「消す（n 件）」で確かめの小窓（件数・30 日間は戻せる）が出ること。消すと一覧から外れ、 ごみ箱（エキスパート）に入り、「戻す」で一覧へ戻ること。同じ公報のまとめの行は、消す写しを選べること（既定は全部）。 「この分類を全部選ぶ」で、ページに関係なく全部が選ばれること。詳細の「…」から 1 件を消せること。 390・320・1280px で横にはみ出さないこと。 評価: 一覧・消す・戻す・ごみ箱の API を状態つきの差し替えで確かめる（本物の削除は backend/tests/test_knowledge_trash.py）。 DELETE_PHOTO_DIR を渡すと、各画面の写真をそこへ撮る。 対象: feature:knowledge, api:POST /api/v1/knowledge/documents/delete, file:frontend/src/features/knowledge/library/DeleteDocs.tsx 根拠: 2026-12-02 利用者「資料について、一般の項目は全て削除して。各資料選択して削除できる機能をつけて」。 */

- 資料を選んで消す・ごみ箱から戻す（${width}px）
- 同じ公報のまとめの行は、消す写しを選べる・この分類を全部選ぶ・詳細の「…」から消す（390px）
- 長押しで選択に入る（390px）

### frontend/e2e/knowledge-essence-cross.spec.ts

目的: 知識の横断（K2）: Knowledge の「探す」の種類「知識」と、比べる台。 2026-12-02 の整理で「知識の横断」タブは無くなり、検索は「探す」の 1 つの窓、比較は結果の「比べる台」になった （利用者「機能被ってるのあるんじゃないか。整理して」）。古い URL（?tab=cross）は種類「知識」へ移る。 目的: - 検索の欄と種類の絞り込みで、承認済みの知識エッセンスを横断して探せること。 結果のカードには文献の題名（押すと文献の画面が開く）・種類・要約・引用（折りたたみ）・ 承認の日時が出ること。 - 「比較に加える」で別の文献 2〜3 件を選び、「比較する」で種類ごとの表が見えること。 比較は並べて見せるだけ（AI の判断は足さないことが画面にも書いてある）。 - ページ送り（next_cursor があるとき「もっと見る」）で続きが取れること。 - 何も見つからないとき、文献の画面で知識を抽出・承認するよう案内すること。 - 1280 と 320 で横に崩れず（比較の表は横スクロール）、ライト・ダークで撮影すること。 根拠: 2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容を AONEXIS にルールに従って反映して」（K2 の作り直し。docs/HANDOFF-knowledge-platform.md の K2 の行。backend は cross.py として main 済み）。検証用インスタンスには文献も承認済みの 知識も無いので、API は page.route で差し替えて確かめる（本物の LLM は呼ばない）。 */ ---- 差し替える応答（本物の形: backend/app/knowledge/cross.py の search・compare） ----

- Knowledge: 知識の横断で探して種類ごとに比較する（${width}px）
- Knowledge: 知識の横断で何も見つからないときは案内する（${width}px）
- Knowledge: 検索の結果が1画面に収まらないとき「もっと見る」で続きを取る（1280px）

### frontend/e2e/knowledge-essence.spec.ts

目的: 知識エッセンス（K1b）: 文献の画面（DocumentSheet）の「知識エッセンス」の節。 目的: - ローカル専用の AI が抜き出した知識（種類 8 つ・引用つき・AI の推論・未確認）を、種類ごとのカードで 見せられること。抽出の開始から Job の進み具合を経て一覧が読み直されること。 - カードの引用が折りたたみで、開くと原文からの引用が出ること。 - 承認・却下・差し戻し（メモは任意）を押したら API が呼ばれ、カードの状態が変わること。 - 原文の版が変わった行（stale）には「原文が変わりました（前の承認は効きません）」の印と、 検めで捨てた件数（形違い・上限）が出ること。 - ローカルのモデルが無い（503）・AI の利用が禁止の文献（422）は、返ってきた理由がそのまま見えること。 - 見るだけの利用者（workflows.edit が無い）には抽出もレビューのボタンが出ないこと。 - 1280 と 320 で横に崩れず、ライト・ダークで撮影すること。 根拠: 2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容は ControlDeck に ルールに従って反映して」（知識エッセンス K1 の作り直し。docs/HANDOFF-knowledge-platform.md の K1 の行。 backend は K1a として main 済み）。検証用インスタンスにはローカルのモデルも文献も無いので、 API は page.route で差し替えて確かめる（本物の LLM は呼ばない）。 */ ---- 差し替える応答（本物の形: backend/app/knowledge/essence.py の list_essences と router.py） ----

- Knowledge: 知識エッセンスを抽出して承認・却下・差し戻しで確かめる（${width}px）
- Knowledge: 知識の抽出が始められないときは理由を出す（${width}px）
- Knowledge: 見るだけの利用者に抽出もレビューのボタンが無い（1280px）

### frontend/e2e/knowledge-ingest-quality.spec.ts

目的: 取り込み品質の段（速い・標準・高品質・最高）の選択: PDF の追加（取り込み）・作り直し・設定の既定。 目的（利用者 2026-12-04「取り込み品質を選択できるようにして」）: - PDF のファイルを選んだときだけ、取り込みの画面に品質の段が説明と時間の目安つきで出ること（テキスト・URL では出さない）。 - 作り直しの画面にも出て、選ぶと選んだ段で読み直す計画（件数）を取り直すこと。 - コレクションの設定に既定を保存でき、取り込みの選択に反映されること。 - 1280 と 320 で横に崩れないこと（撮影: test-results/ingest-quality-*.png）。 根拠: 調査 ~/ControlDeck-評価/2026-12-04-図表の取り込み方式の調査.md §7。 */

- Knowledge: 取り込み品質の段を選べる（${width}px）

### frontend/e2e/knowledge-intake.spec.ts

目的: Knowledge › 入れる の口は 1 つ（2026-12-26 の刷新）: 貼った物の種類の見当を付けて、合う入れ方を勧める。決めるのは利用者。 目的: 前は「どれで入れるか」（ファイル・本・規格・特許・コレクションの中の取り込み）を先に選ばせていた。口を 1 つにして、 URL・規格の番号・公報の番号・文章を貼ると、その場で合う入れ方（このページを入れる／このサイトから集める／規格として登録／公報として取得／文章として入れる）を出す。 評価: 貼る物ごとに intake-guess の data-kind と勧めるボタンが変わる。規格・公報は番号が入った専用のシートが開く（判定つきの入口はそのまま）。 文章は置き場所を選んで POST ingest-jobs に text が載る。URL の「このサイトから集める」は下の「Web から集める」へ URL を渡す。 何も貼っていないときは勧めを出さない（空の箱を並べない）。320px・1280px で横にはみ出さない。 根拠: 利用者の指摘（入れる口が多く、どれを使うか迷う）・docs/design-knowledge-ux.md §7。API は差し替える（外へ出ない・実物を作らない）。 対象: feature:knowledge, file:frontend/src/features/knowledge/add/AddHome.tsx, api:POST /api/v1/knowledge/collections/{name}/ingest-jobs */

- 入れる: 口は 1 つ。貼った物に合う入れ方を勧める（${width}px）

### frontend/e2e/knowledge-library.spec.ts

目的: Knowledge › 資料（旧「資料の管理」）: 分類ごとの文書の一覧・絞り込み・文書の詳細（要約・書誌のカード・見比べ・図と表）。 目的: 最初に特許の一覧が出て、大分類（A〜H）・出願人・絞り込みの言葉で絞れること。規格は発行元で絞れること。絞り込みの欄は 一覧を絞るだけで（候補の先出しは無い。言葉で探す窓は「探す」だけ。2026-12-02 の整理）、言葉を持って「探す」へ移れること。 同じ公報の文書（公開のページと手元の PDF）は 1 行にまとまり、詳細で両方の出どころが見えること。詳細は要約と「課題・解決手段・効果・ 独立請求項・書誌」（規格は適用範囲・版・状態）をカードで見せ、データの無い項目は出さず、元の PDF のページと軽量な原本を 並べて（320px は上下）拡大でき、図と表の一覧が出ること。座標・出どころなどの細かい情報はエキスパートのときだけ出ること。 PC 幅と 320px・ライトとダークで横にはみ出さないこと。データが無いときの見せ方が崩れないこと。 評価: 一覧と詳細の応答を meta の約束の形（2026-12-02）で差し替えて画面を確かめる（差し替えは API と同じ絞り込みをする）。 最後に、差し替えなしで検証用インスタンスの見本データ（架空の公報）が本物の API から一覧に出ることを確かめる。 評価用: LIBRARY_PHOTO_DIR（と LIBRARY_SEED に取り込みの script）を渡したとき、本物の API で画面を撮る。 対象: feature:knowledge, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/library/Library.tsx 根拠: 2026-12-02 利用者「Knowledge の資料の管理を大改修して、分類ごとにデータ閲覧ができるようにして。初めには、特許公報の 取得データ加工後の一覧を出して。検索をかけると絞れるように。特許でも大分類を選択できるように。既存文書の検索をやりやすく」 「左が元の PDF・右が軽くして組み直したものを観覧できないか」「両者（特許・規格）とも要約をつけてほしい」。 */

- 資料の管理: 特許の一覧を大分類と検索語で絞り、番号で直接開く（${width}px・${scheme}）
- 資料の管理: 規格の一覧を発行元で絞る（${width}px）
- 資料の管理: 文書の詳細（要約・カード・見比べ・図と表）エキスパート${expert ?
- 資料の管理: 規格の詳細と、文書が無いときの見せ方（${width}px）
- 資料の管理: 本物の API で見本の公報が一覧に出て、検索語で絞れる（差し替えなし）
- 評価用: 本物の API と取り込んだ題材で、資料の管理の画面を撮る

### frontend/e2e/knowledge-map.spec.ts

目的: 知識マップ（K3）: 文献の画面（DocumentSheet）の「知識マップ」と「知識のつながり」。 目的: - 知識マップ: 1 つの文献を中心に 1〜2 hop の文献と承認済みの知識を SVG の放射図で見ること。 hop の切り替えで広がりが変わり、上限に達したら打ち切りの印が出ること。 ノード（四角=文献・円=知識）を押すとその文献を開くこと。 - 技術仮説のリンク: 承認済みのエッセンスのカードから「別の文献の知識と結ぶ」で 相手を検索して選び、理由を書いて結ぶこと。作っただけでは未確認で、 「知識のつながり」の一覧に承認・却下の別操作が出ること。 - 1280 と 320 で横に崩れず、ライト・ダークで撮影すること。 根拠: 2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容は AONEXIS にルールに従って反映して」（K3 の作り直し。docs/HANDOFF-knowledge-platform.md の K3 の行。backend は map.py・links.py）。検証用インスタンスには文献も承認済みの 知識も無いので、API は page.route で差し替えて確かめる（本物の LLM は呼ばない）。 */ ---- 差し替える応答（本物の形: backend/app/knowledge/map.py・links.py・essence.py） ----

- Knowledge: 知識マップで関係を見て、技術仮説のリンクを結んで承認する（${width}px）

### frontend/e2e/knowledge-materials.spec.ts

目的: Knowledge › 探す・資料: 資料の種類の 1 本のチップ（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査）。 目的: 「資料」を選んだときだけチップが出て、複数選べ（全部外すと資料の全部）、選ぶと API の types に渡ること。件数 0 のチップは隠し（まだ探していないときは全部出す）、 前回の選択を覚えること。古い URL（kind=patent|standard|paper|book|general|research・kind=tech&tk=…・kind=essence）が資料＋そのチップ（要点はエキスパートのときだけ）へ読み替わること。 結果の 1 件に種類の印（講座・参照コード・ベンチマーク）と家の中だけの印が出ること。「技術」「知識」のタブが無いこと。 資料の画面（ライブラリ）も同じチップ・同じ名前・同じ並びで、Noesis にだけある講座などが同じ一覧に並び（題・種類・出どころ・家の中だけの印）、開くと Noesis の小さなシートが出ること。 1280px・320px・ダークで横にはみ出さず、チップが切れない・重ならないこと。 評価: GET /api/v1/search と GET /knowledge/documents を約束の形で差し替える。本物の種類の見分け・読み替えは backend の test_material_kinds.py・test_unified_search.py が見ている。 評価用: KSEARCH_PHOTO_DIR を渡したとき、各状態の写真をそこへ撮る。 対象: feature:knowledge, api:GET /api/v1/search, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/search/SearchHome.tsx, file:frontend/src/features/knowledge/library/Library.tsx, file:frontend/src/api/searchApi.ts 根拠: 2026-12-13 利用者「探すの項目がめっちゃ増えてきてる。分けてる意味あるんですか？技術と知識とかほぼ同じことを言ってると思う。同じであれば統合してほしい。資料のところも、探すのところにないようなものもある。被っているものがあったら統一して」。 */

- Knowledge の探す: 資料のチップ（${width}px・${scheme}）
- Knowledge の探す: 古い URL は資料＋そのチップへ読み替わる
- Knowledge の探す: エキスパートなら kind=essence は要点のまま
- Knowledge の資料: 探すと同じチップ・Noesis の講座も同じ一覧（${width}px・${scheme}）
- Knowledge の入れる: 種類の名前は資料と同じ（${width}px・${scheme}）

### frontend/e2e/knowledge-rebuild.spec.ts

目的: 軽量な原本の再構成: 文書の画面（DocumentSheet）で、元の PDF のページと、軽い部品から組み直したページを見比べる。 目的（利用者 2026-12-02「特許・規格の文書を軽量化し、軽量な原本として再構成できることを目視で確認したい」）: - 元のページ（WebP）と再構成（位置どおり／読む順）が並び、ページを送ると両方が変わること。 - 表・図・文字が再構成に出ること。PC 幅（1280）は左右、320px は上下で、横にはみ出さないこと。 - 構造をまだ取り出していない文書では、編集権限があれば「取り出して、元と見比べる」の入口だけが出ること。 実データの写真: 環境変数 REBUILD_API_DIR（detail.json・layout.json・page-<n>-<mode>.json）と REBUILD_PHOTO_DIR を 渡したとき、本物の特許・規格の応答で画面を撮る（評価用。渡さなければ飛ばす）。 応答は page.route で差し替える（検証用インスタンスには文書が無い）。 */

- 文書: 元のページと再構成を見比べる（${width}px）
- 文書: 構造が未取得なら、編集権限で『取り出して見比べる』の入口が出て、押すと見比べが現れる
- 評価用: 本物の特許・規格の応答で見比べの画面を撮る

### frontend/e2e/knowledge-research.spec.ts

目的: 調査と根拠（Knowledge › 資料 › 調査）: 調査を入れる → 一覧に出る → 詳細で答え・主張ごとの根拠・根拠の資料 → 根拠の資料から「この資料を根拠にした調査」。 目的（利用者 2026-12-02「AI アシスタントなどでも調査した結果は、その根拠となる資料含めてデータベースに格納し、根拠資料として参照できるように」）: - 入れ方は本物の API（POST /knowledge/research。AI アシスタントの会話の終わり・MCP の research_save も同じ関数）。差し替えなし。 - 一覧の「調査」に問い・根拠の件数が出る。詳細は答え・主張と根拠（本文のどこに拠るか）・根拠の資料の一覧。 - 根拠の資料（Web ページの文書）を開くと、逆引きで調査へ戻れる。PC 幅と 390px で横にはみ出さない。 写真は環境変数 RESEARCH_PHOTO_DIR があれば撮る。 対象: feature:knowledge, file:frontend/src/features/knowledge/library/ResearchView.tsx */

- 調査: 入れる → 一覧 → 答えと根拠 → 根拠から逆引き（${width}px）
- 調査の自動保存: 3 択の切り替えと説明（${width}px）

### frontend/e2e/knowledge-search-books.spec.ts

目的: Knowledge › 探す: 「本」の分類（種類のタブ・結果の行・入口の「手元の資料」の札）。 目的: 種類のタブに「本」（論文の次）が出て、押すと本だけが並ぶこと。本の行に「本」の印・著者・出版社が出て、一般の行には出ないこと。 入口の「手元の資料」の札「本」を押すと「資料 › 本」へ移ること。320px・1280px で横にはみ出さないこと。 評価: 資料の一覧（GET /knowledge/documents）と検索（GET /api/v1/search）の応答を約束の形で差し替える （本物の type=book の判定・クラウド向けに返らないことは backend/tests/test_knowledge_books.py）。撮影は test-results/knowledge-search-books-*.png。 対象: feature:knowledge, api:GET /api/v1/search, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/search/SearchHome.tsx, file:frontend/src/api/searchApi.ts 根拠: 2026-12-04 利用者「探すに本の分類を足す」（本は #917 で資料に入ったが、探すでは一般に混ざっていた）。 */

- 探す: 資料の「本」のチップに本だけが並び、著者・出版社が出る（${width}px）
- 探す: 入口の「手元の資料」の「本」から資料 › 本へ移る（${width}px）

### frontend/e2e/knowledge-search.spec.ts

目的: Knowledge › 探す: 何も探していないときの入口・探している間・結果・0 件・エラーの見せ方。タブは「探す」と「資料」の 2 つ（探すの中の種類は すべて・文書・ニュース）。 2026-12-13 の整理（利用者「技術と知識とかほぼ同じことを言ってると思う。同じであれば統合してほしい」）: 探すの種類は すべて・資料・ニュース の 3 つ。 資料を選ぶと 1 本のチップ（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査。件数 0 は隠す）。要点（旧「知識」）は普段は出さず、エキスパートの「要点」。 チップの細かい動き（複数選び・前回の選択・古い URL の読み替え）は knowledge-search-materials.spec.ts。 2026-12-02 の整理（利用者「さがす、知識の管理とか規格とか特許とかあるけど機能被ってるのあるんじゃないか。整理して」）: 4 タブ（探す・知識の横断・資料の管理・規格）→ 2 タブ。言葉で探す窓は「探す」だけで、知識（旧「知識の横断」）も同じ窓の種類の 1 つ。 規格の登録は「資料 → 規格」の ＋。古い URL（?tab=cross・?tab=standards・?tab=collections）は新しい場所へ移る。 同じ公報の 2 つの文書（公開のページと手元の PDF）は「資料」の一覧で 1 行（本物の API の確かめは backend の test_knowledge_library.py）。 知識の比べる台は knowledge-essence-cross.spec.ts、規格の登録は knowledge.spec.ts が本物の API で見ている。 目的: 何も探していないときに「何も無い画面」にならず、入口（例の問い・分野ごとの件数・新しく入った資料・最近の検索）が 出ること。例の問いを押すとその言葉で探すこと（番号は手元に実在する番号へ差し替わる）。種類のタブに当たった件数が出て、 結果に種類ごとの要点（特許: 番号・出願人・要約／規格: 発行元・番号・版・状態／ニュース）と、当たった所の抜粋の強調が出ること。 探している間・0 件・エラーがそれぞれ別の表示になること。検索のボタンが窓の中に収まり、周りと同じ高さであること （大きな丸いボタンにしない）。390・320・1280px、ライトとダークで横にはみ出さないこと。 評価: 資料の一覧（GET /knowledge/documents）と検索（GET /api/v1/search。2026-12-04 に POST /knowledge/find から替えた）の応答を約束の形で差し替えて画面を確かめる。 本物の検索を通す道は knowledge.spec.ts（規格を登録して番号で探す）が見ている。 評価用: KSEARCH_PHOTO_DIR を渡したとき、各状態の写真をそこへ撮る。 対象: feature:knowledge, api:GET /api/v1/search, api:GET /api/v1/knowledge/documents, file:frontend/src/features/knowledge/search/SearchHome.tsx, file:frontend/src/api/searchApi.ts 根拠: 2026-12-02 利用者（iPhone の写真）「なんかレイアウトが杜撰。いい感じに見直して」「この状態だと、何も出てこないのが おかしいように見える」「丸がデカすぎ」。 */

- Knowledge の探す: 入口 → 例の問いで探す → 種類ごとの結果（${width}px・${scheme}）
- Knowledge の探す: 探している間・0 件・エラー・資料の無い端末・エキスパート
- Knowledge の 2 タブ: 要点はエキスパートだけ・古い URL の移り先・資料の一覧（${width}px・${scheme}）

### frontend/e2e/knowledge-translate-queue.spec.ts

目的: 全文の翻訳キュー（資料の詳細の「全文を訳す」・Knowledge の「翻訳」タブ・読むときの原文／訳／並べて）。API は page.route でモック（LLM を呼ばない）。 目的: ①詳細に「全文を訳す」が出て押すとキューへ入る（要求が出る） ②購入した規格など AI に入力できない資料ではボタンを出さない ③キューの一覧に 待ち・実行中・一時待避（理由）・一時停止・完了・失敗 が出て、一時停止・再開・停止・再翻訳・並べ替えの要求が出る ④エキスパートの切と入で出る物が違う（切: 操作だけ／入: モデル・優先度・待避の設定） ⑤訳を読むとき 原文・訳・並べて を切り替えられる ⑥320px と 1280px で横にはみ出さない。 根拠: 2026-12-04 利用者「図書や規格の英語文は原文を残しておくが、訳文の生成もしてほしい。サーバー側のキュー・中断・再開・停止・再翻訳・一時待避」。 撮影: test-results/knowledge-translate-queue-*.png（KNOWLEDGE_SHOTS_DIR があればそこにも写す）。 */

- 資料の詳細: 全文を訳すでキューに入り、訳を原文・訳・並べてで読める（${width}px）
- 資料の詳細: AI に入力できない資料（購入した規格など）には全文を訳すを出さない（${width}px）
- 翻訳のキュー: 状態・操作・${expert ?

### frontend/e2e/knowledge-translate.spec.ts

目的: 資料の詳細の「訳す」「要約する」（手元の LLM だけ。扱いは判定シート meta.policy を読むだけ）。API は page.route でモック（外へ通信しない）。 目的: ①英語の本文に 範囲の選択（全体・章・ページ・選んだ範囲）と「訳す」「要約する」が出る ②「訳す」で塊ごとに順に日本語が出て（ストリーム）、 出どころ（モデル・日時）が小さく出る ③「要約する」で日本語の要約と出どころ・作り直し ④判定シートが手元の LLM を許さない資料では、 訳・要約を使えず理由を出す（要求も出ない） ⑤守る資料（local_only・cloud_llm=no）も手元の LLM なら使え、要求はクラウドへ出ない道（同じ API）だけ。 根拠: 2026-12-02 利用者「英語文の翻訳とか要約とかはできないか」。扱いは判定シート（meta.policy の local_llm / cloud_llm）どおり。 撮影: test-results/knowledge-translate-{390,320,1280}[-dark].png（KNOWLEDGE_SHOTS_DIR があればそこにも写す）。 */

- 資料の詳細: 守る資料も手元の LLM で訳せ・要約できる（${width}px・${scheme}）
- 資料の詳細: 判定シートが手元の LLM を許さない資料では訳・要約を使えない（390px）

### frontend/e2e/knowledge-ux-photos.spec.ts

目的: Knowledge の作り直し（2026-12-04・docs/design-knowledge-ux.md）: 主な流れを通し、写真を撮る。 目的: 利用者のしたいこと（探す → 結果 → 資料を開く → 読む・概要・AI の道具／資料の一覧から読む／入れる）が、 入口の 3 つ（探す・資料・入れる）から迷わず辿れること。資料の詳細が、シートでもページでも同じ形（扱いの印・読む・概要・AI の道具）で、 AI の道具は押した物だけが開くこと（空の説明が並ばない）。探すの結果に出どころの印が付くこと。1280・390・320px で横にはみ出さないこと。 評価: 検証用インスタンスの架空の見本（backend/app/devdata）を、本物の API（GET /api/v1/search・/knowledge/documents）で通す。 KUX_PHOTO_DIR を渡すと、各画面の写真をそこへ撮る（前後の比較用）。 対象: feature:knowledge, api:GET /api/v1/search, file:frontend/src/pages/Knowledge.tsx, file:frontend/src/features/knowledge/library/LibraryDocument.tsx, file:frontend/src/features/knowledge/DocTools.tsx, file:frontend/src/features/knowledge/search/SearchHome.tsx 根拠: 2026-12-04 利用者「資料をクリックしたときに表示されるウィンドウがよく分からない。Knowledge の機能全般を大改修して、 不要な表示はエキスパートに格納。必要な機能に迷いなくアクセスできるように」。 */

- Knowledge の主な流れ: 探す → 資料を開く → 読む・概要・AI の道具 → 資料 → 入れる（${width}px）
- Knowledge: エキスパートを入れると、作り直しと探すの内訳が出る（1280px）
- 探す: 出どころの印・続きの読み込み・Noesis の結果（${width}px）

### frontend/e2e/knowledge.spec.ts

目的: Knowledge: タブは「探す」と「資料」の 2 つ。規格は「資料」の規格の分類の ＋ から登録し、入手経路から保存・AI 利用の判定を見せ、 購入品は番号と題名だけで登録する。「入れる」（エキスパート）の「作り直し」は、実行する前に何を何件作り直すかを見せる。 根拠: 2026-11-21 利用者「規格検索の RAG」「利用者が知らなくていい情報は隠し、必要なら開けるように」、同日 R3-2（ナレッジの作り直し）。 2026-12-02 利用者「さがす、知識の管理とか規格とか特許とかあるけど機能被ってるのあるんじゃないか。整理して」（4 タブ → 2 タブ・「規格」タブは資料へ）。 */

- Knowledge: 規格を資料の ＋ から登録して、一覧と「探す」で見つける（${width}px）
- Knowledge: 審査基準のコレクションを作る（詳細設定は既定で隠す）

### frontend/e2e/live-off-banner.spec.ts

目的: 端末に live=off が残っているとき、画面の上に印が出て、ワンタップで解除できること（320px・390px）。 目的: 「携帯で画面が動かない」の原因が設定の消し忘れ（localStorage の cd.debug.live=off）だった場合に、 利用者が一目で気づいて直せる。残っていなければ印は出ない。 根拠: 2026-12-02 利用者「モバイルではライブに動かず遅い周期でしか更新されない」。 */

- live=off banner shows and clears at ${width}px

### frontend/e2e/llama-runtime-settings.spec.ts

目的: 目的: llama.cpp の個別設定（共通 RuntimeSettings）で保存すると、読み取り専用の状態項目 （loaded・runtime_status・base_url など）を除いた本文だけが PUT されること。 422 の詳細が画面に出ること。 根拠: 状態項目を送ると保存 API が extra inputs で 422 になる不具合の回帰確認。 レビュー #25 / 2026-11-28 の要修正: 旧個別パネルの「詳細」見出し・旧ラベルは共通 RuntimeSettings の「エキスパート」（capability の expert 欄）へ置き換わったので追随した。 隔離環境には llama.cpp の登録が無いため、ステータスは page.route で模擬して skip せず実行する。 */

- llama.cpp instance save excludes read-only status fields

### frontend/e2e/log-redaction.spec.ts

目的: 目的: アプリのログの画面とダウンロードに、秘密が表示されない（モバイル・デスクトップ）。 評価: ログの画面とダウンロードで秘密が *** に伏せられ、普通の行は見える。journal のログも同様。 対象: feature:logs, api:GET /api/v1/apps/{app_id}/logs

- never renders application log secrets at mobile or desktop widths

### frontend/e2e/lux-boards.spec.ts

目的: 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の「盤」の型が、System・Diagnostics・Models で守られていること。 - System: 幅 1100px〜 は計器の盤（主役は「機械の今」の 1 枚に CPU・GPU・メモリの計器。下にディスク・ネットワーク・プロセス・自己診断）。 それより狭い幅は前と同じ縦の並び。横にはみ出さない。 - Diagnostics: 幅 1100px〜 は、自己診断の注意と異常を上に大きく出し、正常は数だけにして畳む（開けば全部読める）。 本体の再起動は時間の帯の印で見せる。記録の無い区画は 1 行に縮める（題は残す）。 - Models: 幅 1100px〜 の LLM は、主役が「いま載っている」、下に棚（札の格子）、脇に「いまの様子」。 行の操作は前と同じ（主操作 1 個＋メニュー）。それより狭い幅は前と同じ縦の並び。空の棚は破線の箱にしない。 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。 値は検証用インスタンスの実物。画面写真（SHOTS_DIR を指定したときだけ）ではホスト名を架空の名に差し替える。 対象: file:frontend/src/pages/Models.tsx, file:frontend/src/features/models/models.css, file:frontend/src/features/diagnostics/DiagnosticsBoard.tsx, file:frontend/src/pages/Diagnostics.tsx, file:frontend/src/features/system/SystemBoard.tsx, file:frontend/src/components/lux/Gauge.tsx, file:frontend/src/pages/System.tsx

- System の盤 ${w}x${h} ${theme}: 機械の今に計器が並ぶ・はみ出さない
- System: 1100px より狭い幅は前と同じ縦の並び（盤は出ない）
- Diagnostics の盤: 注意と異常が主役・正常は畳む・再起動は時間の帯・記録の無い区画は 1 行
- Diagnostics の盤 ${w}x${h} ${theme}: 実物の要約で開く・はみ出さない
- Models の盤 ${w}x${h} ${theme}: いま載っているが主役・棚は札の格子・操作は 1 個＋メニュー
- Models: 空の棚は次の一手つきの空の姿（PC）。1100px より狭い幅は前と同じ縦の並び

### frontend/e2e/lux-desktop.spec.ts

目的: 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の型が守られていること。 - 殻: 中身は 1 枚の舞台（角のある板）に載り、サイドバーのまとまりは畳めて（端末に覚える・いまいる所の行は残る）、畳んだ姿でも行き先の名前が読める。機械の脈が出る。 - Home（盤）: 主役は「機械の今」の 1 枚（GPU とシステムが横に並ぶ）。要対応が無ければ「次の一手」が出て、あれば要対応へ列を譲る。 1440×900・1920×1080・2560×1440 でスクロールなし・カードの中の切れなし・横にはみ出さない。携帯では包みが消えて前と同じ並び（次の一手・目盛りは出ない）。 - Knowledge（一覧＋詳細）: 幅 1360px〜 の「資料」は左に一覧・右に詳細。選んでいないときは右に「書庫の今」（空のままにしない）。 選ぶと一覧を残したまま右に資料が開き、行に印が付き、Esc で閉じる。「探す」は中央に探す列・脇に書庫の今。1280px では前のまま（1 列）。 - 携帯（390px）では色の土台が変わらない（zinc の染め直しは 768px〜 だけ）。 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。 API は Home だけ模擬（要約とメトリクス）。Knowledge は検証用インスタンスの見本データ。 画面写真: SHOTS_DIR を指定すると、そこへ撮る（コミットしない）。 対象: file:frontend/src/styles/lux.css, file:frontend/src/layouts/AppLayout.tsx, feature:home, feature:knowledge

- Home の盤 ${w}x${h} ${theme}: 機械の今が 1 枚・次の一手・スクロールなし
- Home の盤: 要対応があるときは、次の一手の列を要対応へ譲る（エキスパート入でも切れない）
- Home: 携帯では包みが消え、次の一手・目盛りは出ない。色の土台は前のまま
- Home の流れ: 電力を読めない機械では「メモリ」、読める機械では「電力」（1 回読めないだけでは替えない）
- Ctrl+K: 選んだ行の印が行から行へ動き、Esc で閉じる（PC）。広い Home には流れの区画が出る
- 殻: まとまりを畳める（端末に覚える・いまいる所は残る）・畳んだ姿でも名前が読める・機械の脈
- Knowledge: 1360px〜 は一覧＋詳細（選ばないときは書庫の今・選ぶと右に開く・Esc で閉じる）。探すは脇に書庫の今

### frontend/e2e/lux-pages-b.spec.ts

目的: 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の型が、Apps・Files・GitHub・Logs・Remote・Workflows・News でも守られていること。 - 一覧＋詳細（Apps・GitHub・Files・Logs・Remote・Workflows）: 幅 1360px〜 は左に一覧・右に詳細。選んでいないときも右は空でない（まとめ・下見）。 選んだ物は URL に持ち、行に印（aria-current）、Esc で閉じる。空の姿は「次の一手」と「できること」。1280px では前のまま（1 列）。 - News: 紙面（トップの見出しが大きい・脇に文脈）。読む画面は本文の読む幅を守り、脇に出どころと同じ話題。News の色のテーマは壊さない。 - どの画面も 1440・1920・2560 で横にはみ出さない。 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。 API は模擬（support/lux-b-mock.ts）。本物の GitHub・リモート接続にはつながない。画面写真: SHOTS_DIR を指定すると、そこへ撮る（コミットしない）。 対象: file:frontend/src/features/lux/kit.tsx, feature:apps, feature:files, feature:github, feature:logs, feature:remote, feature:workflows, feature:news

- Apps: 1360px〜 は一覧＋詳細（選ばないときはアプリの今・選ぶと右に開く・Esc で閉じる）。1280px は前のまま
- Apps: 空の姿は、次の一手とできること（破線の箱ではない）
- GitHub: 一覧＋詳細（選ばないときはリポジトリの今・選ぶと記録の流れ・主操作は更新だけ）。空の姿
- Remote: 一覧＋詳細（選ばないときはリモートの今・要対応の知らせは残る・削除はメニューの中）。空の姿
- Logs: 左にアプリ・右にログ（選ばないときはログの今・重さで絞れる・ログソースは残る）。1280px は前のまま
- Files: 一覧＋下見（選ばないときはこのフォルダ・選ぶと右に下見・並べ替え・フォルダは 1 回で入る）。空のフォルダ。1280px は前のまま
- Workflows: 一覧＋詳細（選ばないときはワークフローの今・選ぶと流れ図・主操作は編集だけ・削除はメニューの中）。空の姿
- WorkflowRunner: 広い画面は 入力・実行と出力・契約 の 3 列（実行前も真ん中は空でない）。1440 は 2 列
- News: 1360px〜 の今日は紙面＋脇の列（見出しが上・脇にまとめ）。デザインを変えても崩れない。1280px は前のまま
- News: デザイン ${design} でも 1920px の紙面＋脇が崩れない
- News の読む画面: 1360px〜 は本文の読む幅を守り、脇に出どころと近い記事。1700px〜 は左に目次
- News の取得先の管理: 1360px〜 は幅を使い、状態の数字を押して絞れる

### frontend/e2e/lux-pages-c.spec.ts

目的: 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）で作り直した画面（Login・Assistant・Patent・Project Lab・App Studio・Nexarch・ ルートマップ・資料→知識→アイデア）の型が守られていること。 - 幅 1360px〜 だけ新しい並びになり、1280px では前の並びのまま（新しい部品が出ない）。 - 右を空にしない: 作業の机は脇に文脈の列、空の姿は「次の一手」と「できること」。 - 守りの印を減らさない: 秘密の会話は脇の列にも出る。守る資料の出典に印が付く。 - Assistant の「試せること」は入力欄に書き出しを入れるだけで、送らない。 - 横にはみ出さない。 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。 Nexarch は API を全部差し替える（本物の tmux・CLI に触らない。差し替えの外へ出た通信は止めて 0 件を確かめる）。 Assistant の中身のある会話も差し替え（モデルへ送らない）。ほかは検証用インスタンスの空の姿。 画面写真: SHOTS_DIR を指定すると、そこへ撮る（コミットしない）。 対象: file:frontend/src/pages/Login.tsx, file:frontend/src/features/workflows/AssistantDesk.tsx, file:frontend/src/pages/Patents.tsx, file:frontend/src/pages/ProjectLab.tsx, file:frontend/src/pages/Applications.tsx, file:frontend/src/pages/Commander.tsx, file:frontend/src/pages/RouteMap.tsx, file:frontend/src/pages/KnowledgeFlow.tsx

- Login: 1440 は広間と舞台の 2 列・入力で文字盤が回る。1280 は前のまま
- Assistant: 新しい会話はあいさつ・試せること・続きから、脇に文脈の列。試せることは送らない。1280 は前のまま
- Assistant: 中身のある秘密の会話は、脇の列に秘密の印と出典（守る資料に印）が出る
- Patent: 1440 の案件は盤（空なら次の一手とできること）、公報は右を空にしない。1280 は前のまま
- Project Lab と App Studio: 1440 の空の姿は次の一手とできること。1280 は前のまま
- ルートマップと資料→知識→アイデア: 1440 は横に並ぶ
- Nexarch: 1440 の空の姿は次の一手、脇に「コンソールの今」。1280 は前のまま（API は全部差し替え）

### frontend/e2e/lux-settings.spec.ts

目的: 目的: PC 版の刷新（Lux・docs/design-lux-desktop.md）の、設定の画面の PC の姿が守られていること。 - 入口: 幅 1100px〜 で分類を選んでいない /settings は「今の様子」の盤。要対応があればそれが主役（押すとその面へ）、無ければ「順調」。 携帯は前のまま（入口は最初の分類。盤は出ない）。 - 分類を開く: 左＝分類・中＝設定・右＝この面の目次（1500px〜。押すとその枠へ・見ている所に印）。面の切り替えは .lx-seg の形。 - 入り切り: 1360px〜 は 1 つの作業＝1 行の表（入切と機械が同じ行）。細かい物は行を開いて出す。それより狭い幅は縦の並び。 - スイッチの入／切は色だけに頼らない（入は｜、切は○の印）。 - 自動の予定: 1100px〜 は 1 日の帯の図（読み上げの文は残る）。携帯は前の帯。 - Ctrl+K: 画面は名前だけ＋分類。前の「Open …」でも当たり、設定の面へ直に行ける。 根拠: 2026-12-26 利用者「PC 版の画面を特別に大刷新して、大画面を活かした構成にし、ラグジュアリーに楽しく、使いやすい UI/UX に」。 値は検証用インスタンスの実物。要対応と更新の有無だけ応答を差し替える。 対象: file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/SettingsOverview.tsx, file:frontend/src/features/settings/FaceToc.tsx, file:frontend/src/features/settings/settings.css, file:frontend/src/features/settings/UsageRows.tsx, file:frontend/src/features/settings/AiTasksSettings.tsx, file:frontend/src/features/settings/ScheduleSettings.tsx, file:frontend/src/components/CommandPalette.tsx

- 設定の入口: PC は「今の様子」の盤。要対応が主役で、押すとその面へ。無ければ順調。携帯は前のまま
- 設定の面: 右に目次（見ている所に印・押すとその枠へ）・面の切り替えは溝と駒・1 日の帯は図。携帯は前の帯
- 入り切りの表 ${w}x${h} ${theme}${expert ?
- 入り切り: 1360px より狭い幅は縦の並びのまま（自動の作業は開かなくても見える）
- Ctrl+K: 画面は名前と分類・前の「Open …」でも当たる・設定の面へ直に行ける

### frontend/e2e/maya-ablate.spec.ts

目的: Maya のモデル設定で拒否の除去を切り替え、一覧の印と未取得時の再試行を確認する。 API は模擬し、実機のモデルや設定は変えない。 */

- Models: the refusal-ablation default switch and its badge at ${width}px ${theme} expert=${expert}

### frontend/e2e/maya-ds4-vision.spec.ts

目的: 目的: DeepSeek（DS-XS）の画像の読み取りが、モデル一覧の「VISION」の印と、個別設定の入／切に出ること。 画像の部品（vision tower）が無いモデルでは入／切を選べず、案内が出ること。320px と PC 幅で横にはみ出さないこと。 根拠: 2026-11-18 利用者「vision の設定 ON/OFF は ControlDeck の設定として入るようになっているか」 「（モデル画面で）Vision 表示になっていない」。API は page.route で模擬する（実機のモデルを動かさない）。 更新: Nexarch #24。個別設定には「表示名の保存」（無効）と下端の「保存」が並ぶため、 目的の設定保存は .last() で指定する（曖昧な「保存」単体では strict mode 違反）。 レビュー #25 / 2026-11-28: 目的と根拠を明示し、Maya の個別設定が共通 UI になっても 画像の読み取りだけが保存される回帰を実際に実行して通す。 */

- DS-XS shows the vision badge and its read-images switch at ${width}px
- a DeepSeek model without the vision tower cannot switch images on

### frontend/e2e/maya-new-families.spec.ts

目的: Maya v1.1.94 の新しい系列（Qwen-3.8-Flash-Next・Inkling 2・Ling-3.2-air）が、登録画面（Models の「＋」→ Maya）に出る。 目的: 系列ごとの量子化・必要メモリ・思考の段階が目録に出て、選ぶと違い（notes）が見え、複数 repo の物は この画面から取得できない理由が出ること。幅 320・1280 の両方で、横に溢れないこと。 根拠: 2026-12-05 #966 の調査。旧 probe は 4 系列（glm・deepseek・minimax・hy4）を決め打ちし、本番の Maya v1.1.94 の qwen・ik2・ling が目録に出なかった。行の中身は本番の Maya の probe を実際に動かした出力 （support/maya-new-families-quants.json）。API は page.route で模擬し、取得・登録はしない。 */

- Maya の新しい系列（qwen・ik2・ling）が登録画面に出る（${width}px）

### frontend/e2e/maya-register.spec.ts

目的: Maya のモデル登録（手元のファイル／ダウンロード）を、共通 UI の導線で確かめる。 目的: 目録の量子化ごとの案内（不足ファイル・フォルダ名の規則・ライセンス）が出て、ファイルが揃った 量子化だけ登録できること。未準備のモデルでは一覧に準備カードを出さないこと。 根拠: 2026-11-18 の Maya 登録画面と、Nexarch #11（共通目録・登録・設定への置換）。 #24 で旧ラベル・旧導線を共通 UI に追随させた。レビュー #25 / 2026-11-28 の要修正で、 フォルダ欄は既定（エキスパート切）では読むだけになったため、欄を触る試験ではエキスパートを入れる。 ダウンロードを伴う登録は確認ダイアログを挟む（利用者の明示操作）。 API は page.route で模擬し、実モデルの取得はしない。 共有の注意: 共通 RuntimeSettings の保存／登録ボタンは「登録する」（初期値がある個別設定は「設定を保存」）。 旧「登録」ボタンは存在しない。 */

- Maya のモデルを手元のファイルから登録できる（${width}px）
- Maya のモデルをダウンロードして登録できる・一覧に準備カードを出さない（${width}px）

### frontend/e2e/mlx-mac-catalog.spec.ts

目的: 目的: Mac の「モデル登録」が、backend の目録の並び（Splash・Strata・MLX・llama.cpp・Maya）で出て、使えない物は押せず理由が読め、 MLX のモデルを目録から取得 → 設定 → 登録まで進めること。未導入なら導入の場所へ案内すること。 評価: 320px と 1280px・明暗・エキスパートの入切で、並び・理由・おすすめ・取得と登録の本文・横のあふれを見る。API はすべてモック （fixtures/model-catalog-mac-20261223.json は、32GB の Mac の backend の api_payload）。 対象: pages/Models.tsx の ModelRegisterSheet・features/models/MlxPanel.tsx・RuntimeCatalog.tsx。 根拠: 利用者「MACで使えるLLMも探して…ランタイムとし、Linuxの方は使える状態として、MACでは変えること」。 */

- Mac のランタイムの並び・理由・MLX の目録（${width}px・${colorScheme}）
- MLX のモデルを取得して登録する（${width}px）
- 何も入っていない Mac は MLX を開き、未導入の案内を 1 つだけ出す。Splash は出さない（320px）
- 導入済みのランタイムから開き、目録が届くまで別の並びを見せない
- MLX のモデルの行から個別設定とログを開く（320px）

### frontend/e2e/mobile-reconnect.spec.ts

目的: 携帯で別のアプリへ移って戻る動き。OS が経路を切っても socket は OPEN の まま残るので、readyState を信用すると復帰が何十秒も遅れる。 */

- returning from the background reconnects within seconds
- a brief blip does not flash the badge

### frontend/e2e/mobile-viewport.spec.ts

目的: 目的: 再読み込みと入力欄のフォーカスで、モバイル幅の表示が崩れない。 評価: 入力の文字の大きさは 16px 以上で、文書・body・root が幅からはみ出さない。 対象: feature:shell

- reload and text focus keep the ${viewport.width}px viewport contained

### frontend/e2e/model-add.spec.ts

目的: 目的: Models の「モデル登録」の目録（系列 → 検閲あり／無検閲 → 量子化。容量・メモリ・載るか）を、本番と同じ 目録のデータ（fixtures/model-catalog-20261205.json。backend の api_payload を、本番から読んだ Strata 0.2.27 の 目録・Maya 1.1.84 の probe と本番の PC の RAM・VRAM で組み立てたもの）で確かめる。 根拠: 2026-11-28 利用者「目録はまず大きな種類（Qwen・Hy4・Inkling など）を選ばせ、検閲・無検閲、量子化を選べる ように。載るかどうかと容量を調査して目録を作って。llama.cpp は目録をやめて従来のファイル選択に戻す」。

- Strata: 系列 → 通常／無検閲 → 量子化（${width}px ${scheme}）
- Maya: GLM・DeepSeek・MiniMax・Hy4 を取得して登録（${width}px ${scheme}）
- llama.cpp は目録を出さず、手元のファイルを選んで登録する
- Radiance: 作者の文章の LLM を系列ごとに・無検閲の切り替え・開発者のメモが出ない
- Models のメイン画面: ダウンロード中の取得をまとめて出す（320px）
- Models のメイン画面: 失敗した取得を理由と一緒に出す（320px）
- Strata の設定: 量子化の選択肢は系列ごと

### frontend/e2e/model-display-name.spec.ts

目的: モデルの表示名: Models の個別設定で名前を付けると、一覧の名前が変わる。ゲートウェイでの名前（alias）は変えない。 根拠: 2026-11-21 利用者「モデルが同じ名前になるので分かりにくい。任意の名前に変えれるようにしたい」。 検証用インスタンスには Strata のモデルが無いので、一覧と登録の応答だけ差し替える（表示名の保存は本物の API）。 */

- Models: 表示名を付ける

### frontend/e2e/model-node-only.spec.ts

目的: モデルごとの「この PC では動かさない（別の機械だけで使う）」: エキスパートで開き、入にすると一覧に札が付く。入のときはエキスパートが切でも設定が見える。 根拠: 2026-12-20 利用者「ゲーム PC 側へ委譲したい。メイン PC（推論 PC）は別で使いたい」。 検証用インスタンスには Strata のモデルが無いので、一覧・登録・node-only の応答を差し替える（模擬）。 */

- Models: この PC では動かさない（${width}px）

### frontend/e2e/models-catalog-polish.spec.ts

目的: 目的: Models の目録の磨き（2026-12-12）を確かめる。 (1) おすすめを先頭に目立たせ、並びは おすすめ → 載る → 遅い → 載らない／不明 (2) 量子化は普段 3 つ＋「すべての量子化」・エキスパートは全部で出典と確認日も (3) 取れない行は理由を出して押せない (4) ランタイムの注記 (5) 不明の印・検索（タグ・作り手・無検閲）・390px で量子化の名前が印と重ならない・GiB 表記 (6) 同じ名前のカードは副題で見分ける。 根拠: 2026-12-12 の点検（models-catalog-audit.md C1〜C6・10 番）。AGENTS.md「普段使うものだけ見せ、詳細はエキスパートで開く」。 データ: fixtures/model-catalog-20261212.json（backend の api_payload。Maya は probe の行を差し込んだもの）。

- 普段: おすすめが先頭・量子化は 3 つ＋すべて・出典は出ない（${width}px）
- エキスパート: 全部の量子化と repo・出典・確認日・メモリ（${width}px）
- Maya: 取れない行は理由を出し・押せない／Qwen4 の行が出る（390px）
- Sly-Radiance の注記・不明の印・検索（タグ・作り手・無検閲）（390px）
- Radiance: 長い量子化名が「載る/遅い」の印と重ならない・単位は GiB（${width}px）
- 同じ名前のカードは作り手・形式・エンジンの副題で見分ける（390px）

### frontend/e2e/models-missing-weights.spec.ts

目的: Models 画面: 重みのファイルが無い登録（weights_missing）の表示。 目的: 重みが消えた登録に「重みが無い」と理由を出し、ロードの代わりに「登録を消す」を出すこと。 ディスクが見えないだけのときは「ディスクが見えない」と出し、消す入口は出さないこと。重みのあるものは今までどおり。 320px で横にはみ出さないこと。 根拠: 2026-12-20 qwen3.8-27b-radiance の重みを整理で消したあと、読み込みに失敗して通知が出た。 */

- 重みが無い登録の表示 (${width}px)

### frontend/e2e/models-runtime-common.spec.ts

目的: Models の共通ランタイム部品（目録・ファイル登録・設定）の受け入れ E2E。 目的（Nexarch #14 / 2026-11-28、同日補強）: - llama.cpp / Strata / Radiance（Sly 派生を含む）/ Maya が、登録シートで 同じ順番・同じ見出しの共通 3 部品（目録 → ファイル登録 → 設定）を出すこと。 目録の見出しは「目録から取得」へ統一する要求なのでその文言に期待を固定する （docs/PLAN-model-catalog.md「共通の並び」）。レビュー #25 / 2026-11-28 の UI 修正で 旧「目録から取る／探す」と Maya の二重目録は解消済み（緩めずに同じ文言へ固定する）。 - 設定の節が ①モデル ②コンテキストの長さ ③同時に処理する数 ④速さの調整 ⑤起動 の順で、 ⑥エキスパートはエキスパート入のときだけ出ること。5 ランタイムすべてで検査する。 - 取得ジョブの「停止」→「再開」と「取り消し」が API のモックで動くこと （.part を残す/再開・取り消しで消す意味は docs/PLAN-model-catalog.md「決めた意味」を照合）。 確認パネルの「取得する」は目録の行と同名なので、確認パネル固有の「やめる」を待ってから 押す（既知の競合: 行のボタンを誤クリックしてジョブが始まらない）。 - ファイル登録の FilePicker のルートが backend の返すモデルの置き場だけであること （RuntimeRegisterFromFile.MODEL_FILE_PICKER_SOURCE と defense in depth）。 - 320/1280px × ライト/ダーク × エキスパート切/入の画面写真を 5 ランタイム分残すこと。 根拠: #11（Radiance・Maya）/#12（Strata・llama.cpp）で共通部品へ寄せた後の確認。 API は page.route で差し替え、本物の設定・外部への取得は一切行わない。目録モックの Radiance も acquire="hf"（supported かつ repo ありという実 API 契約どおり。#19 で実装も hf 化）。 更新: レビュー #25 / 2026-11-28 の要修正。目録の見出し「目録から取得」を維持し、 停止済み（interrupted + can_resume）のジョブにも「取り消し」を出し、破壊操作なので 確認ダイアログ（「取得を取り消す」/「取り消す」）を挟む導線へ追随した。 実行コマンド（この箱では /dev/shm が読み取り専用なので一時 shim を PYTHONPATH に付ける）: env -u CONTROL_DECK_CONFIG PYTHONPATH=<一時 shim> \ PLAYWRIGHT_BROWSERS_PATH=/data1tb/ControlDeck/data/cache/ms-playwright \ ./deck.sh e2e models-runtime-common.spec.ts

- モデル登録: 4 ランタイムが同じ順番で目録 → ファイル登録 → 設定を出す
- 共通設定: 5 ランタイムで見出しの並びが同じで、エキスパートは${expert ?
- 取得ジョブ: 停止 → 再開のボタンがモックの API で動く（320px）
- 取得ジョブ: 取り消しの API モックと实际操作（320px）
- 取得ジョブ: 停止済みのジョブも取り消せる（確認ダイアログ・320px）
- ファイル登録の FilePicker: ルートはモデルの置き場だけ
- 画面写真: ${width}px ${scheme} エキスパート${expert ?

### frontend/e2e/models-settings-ux.spec.ts

目的: Models と Settings の作り直し（情報の並び・普段とエキスパートの分け方・重複の解消）の受け入れ E2E。 目的: - Settings のカテゴリが 3 つのまとまり（自分／AI とニュース／この機械）で並び、まとめる前の URL （/settings/experience・/settings/hardware・/settings/memory）がまとめた先の該当する所を開くこと。 （カテゴリの並びと名前は 2026-12-26 に組み替えた。その受け入れは settings-ux.spec.ts。） - エキスパートの切り替えが Settings と Models の両方にあり、1 つの値であること。切のときは細かい設定 （監査ログ・VRAM マージン・Deep Research の上限など）を出さず、隠していることを 1 行で知らせ、その場で開けること。 - Models の「LLM 共通設定」が、普段は 3 枠（既定のランタイム・起動と停止・GPU の譲り方）だけで、 AI アシスタントの設定（名前・会話の自動圧縮・Deep Research）は Settings →「AI の使い方 › チャットと記憶」の 1 か所にあり、 共通設定からはそこへ案内すること。保存は、それぞれの画面が持つ項目だけを送ること（互いに古い値で上書きしない）。 - 320px ではみ出さず、選んでいるカテゴリの札が見えること。写しを 320/1280px・ライト/ダーク・エキスパート切/入で残すこと。 根拠: 2026-11-29 利用者「Models と Settings の全項目の重複や見やすさを確認して、見やすい UI/UX と使いやすさを追求して、 大きく改修して」。決まりは AGENTS.md「UI ルール」（不要な表示は隠しエキスパートで開く・要対応の印は常に出す）。 棚卸しと対応表は docs/research-models-settings-ux-20261129.md。 API は page.route で差し替え（support/modelsMock）、外部へは何も取りに行かない。 */

- Settings: カテゴリは 3 つのまとまりで並び、まとめる前の URL はまとめた先を開く（1280px）
- Settings: 320px ではみ出さず、後ろの方のカテゴリを直接開いても選んでいる札が見える
- エキスパート: 切では細かい設定を隠して 1 行で知らせ、その場で開ける。値は Settings と Models で同じ
- Models: LLM 共通設定は普段 3 枠だけ。チャットと調査の設定は Settings の 1 か所にあり、保存は互いの項目を送らない
- Models: Ollama の表示・操作が無い（つながらない知らせ・モデル取得を含む）
- 写し: Models と Settings（${width}px・${theme}・エキスパート${expert ?

### frontend/e2e/models-swap-queue.spec.ts

目的: Models 画面の「切り替え待ち」（ゲートウェイの載せ替えの調停役 /models/swap-queue）。 目的: 別のモデルの要求が待っているときだけ 1 行で出て、待ちが無ければ出ないこと。320px で横にはみ出さないこと。 根拠: 2026-11-22 利用者「載せ替えをインテリジェントに」。調停役は要求を断らず待たせるので、待っている理由を画面で見せる。 */

- 切り替え待ちの表示 (${width}px ${scheme})

### frontend/e2e/models-tabs-scroll.spec.ts

目的: Models のタブ（5 つ）は、スマホでも文字を切らずに出す（横へ送る）。2026-12-05 利用者「文字が潰れている」（LLM / V…・RunP…）。 */

- Models のタブ ${width}px: 文字が切れずに読め、押せる大きさ

### frontend/e2e/navigation-layout.spec.ts

目的: **未記入**

- uses one page-title layout without horizontal overflow
- keeps Workflows below the logo with an iPhone standalone safe area
- migrates the saved Play destination to Workflows
- pins up to six favorites at the top of the drawer
- sidebar has no

### frontend/e2e/navigation-visibility.spec.ts

目的: 設定 → 表示の「メニューの表示」: メニュー（PC のサイドバー・携帯のドロワー）の項目を 1 つずつ隠せる。 隠した項目は「よく使う」からも消える。Settings は隠せない（隠すと戻れない）。選択は端末に残る。 Add-on の項目も同じ一覧から選べる（effective addons を差し替えて確かめる）。 根拠: 2026-11-23 利用者「設定で表示っていう項目があれば、そこの中にメインメニューの項目を任意に 表示、非表示の選択ができるようにしてほしい。新しく導入されたプラグインや今後導入される機能、今開発中の パテントなども含めて…汎用的に開発すること」。 */

- メニューの項目を隠せる（${width}px）
- Add-on が名乗るアイコンの形（${width}px）

### frontend/e2e/new-home-marquee.spec.ts

目的: 目的: 新しいホームのニュース欄の上のテロップ（共通の Marquee・home-telop）が次を守ること。 ① 長い見出しは流れる（WAAPI の animation が動く）  ② メトリクスの WebSocket・要約の更新があっても流れが最初に戻らない（animation を付け直さず、巻き戻らない） ③ 「動きを減らす」（控えめ）では流さず省略表示（data-marquee=fit・text-overflow: ellipsis）  ④ 320px でも横にはみ出さず崩れない。 根拠: 旧いホーム撤去（2026-12-02）で消えた home-marquee-smooth / flags / motion-reduced の、新しいホームに当てはまる確かめ方をここへ移した。 API は要約とメトリクスを模擬（mockNewHome）。

- 新しいホームのテロップ: 流れる・更新があっても最初に戻らない・巻き戻らない
- 新しいホームのテロップ: 動きを減らす（控えめ）では流さず省略表示
- 新しいホームのテロップ: 320px で文字が切れて崩れず、横にはみ出さない

### frontend/e2e/new-home.spec.ts

目的: 目的: 新しいホーム（ホームの作り直し 段 3 で作り、段 4 で既定にした）が、見本どおりに 1 画面へ収まり、動きの決まりを守ること。 - 320・390・1280×720・1440×900 × ライト・ダーク × エキスパート切・入 × 動き「控えめ」: 横にはみ出さない・PC はスクロールなし・ カードの中の切れが無い・主要な testid（home-status・home-notice・home-notice-pos・metrics-dual・capacity・home-telop・home-digest・home-lead・home-rows）が見える。 - 既定は新しい画面。切にすると旧い画面（1 リリースだけ）・切が保存されている端末は一度だけ入に読み替える。文字が「…」で切れていない。ニュースの訳した題。エキスパートで足す項目（今月の電気代など）が出る・切では隠れる。 - 祝い: 要対応が 0 になった時に粒 12 個。10 秒に 1 回まで・最初の表示・設定を切った時・控えめでは出ない。 - 画面が隠れたら動く CSS アニメーションがゼロになる（data-paused）。控えめでは繰り返しの動きが無い。 根拠: docs/design-home-redesign.md 2・3・4・5.3・6・7 章（利用者の決定 2026-12-01）。API は要約とメトリクスを模擬（実体と開いて 1 分の間の呼び出しは home-summary-calls.spec.ts（新旧どちらの画面も））。 画面写真: SHOTS_DIR を指定すると、見本 docs/ui-mock-home/shots と同じ組をそこへ撮る（コミットしない）。

- 新しいホーム ${w}x${h} ${scheme} エキスパート${expert ?
- 新しいホーム: 要対応が無い時の写真（1440 ライト・iPhone 390 ダーク）
- 新しいホーム: ニュースの見出しは、記事にすでに訳した題があればそれ（原題は title 属性）、無ければ原題
- 新しいホーム: 縦長の写真（iPhone 390・全体。ニュースが動いているものより上・今月の費用・入口なし）
- 新しいホーム: 動きを出す設定（いつも動かす）でも 1280×720 でスクロールなし・切れなし
- 新しいホーム: 旧い画面は無い。保存済みの newHome:false（前の版で切にした端末）も新しい画面で開き、設定に切り替えは無く祝いの切り替えだけある
- 新しいホーム: 要対応が 0 になると祝い（粒 12 個）。10 秒に 1 回まで・最初の表示では出ない
- 新しいホーム: ${name}と祝いは出ない
- 新しいホーム: 画面が隠れたら動きが止まり、戻ると再開する／控えめでは繰り返しの動きが無い
- 新しいホーム: 見えていないカード（iPhone の画面の外）は繰り返しの動きを止める
- 新しいホーム: 要対応は普段の表示でも × で閉じられる（承認待ちは除く）
- 新しいホーム: 要対応が溢れたら「ほか n 件」・エキスパートで閉じるボタン
- 新しいホーム: 動きが控えめなら繰り返しの動きが無い（テロップ・小さな明滅を除く）
- 状態の帯: ${w}x${h} ${scheme} は 1 行で細く、切れ・はみ出しが無い
- 状態の帯: 要対応を押すと要対応のカードへ移る・チップの優先（LLM が最後まで残る）

### frontend/e2e/news-digest-strip.spec.ts

目的: ニュースの画面の上の「まとめ」の帯（英語の短い名前の札: Hotline＝今朝・Weekly＝今週）と、英語の見出しの「訳す」。API は page.route でモック（外へ通信しない）。 目的: ①閉じているときは 1 行の細い帯（高さ 46px 以下）に英語の名前の札だけ・古いまとめには日付が小さく・未読の点 ②札を押すとその場（帯の下）に中身が広がり、もう一度押す・閉じるで畳む。開くと未読の点が消える ③中身の話題・見出しを押すと新着が絞り込まれる（従来どおり） ④英語の見出しは、訳があれば日本語で出し原文は小さく。 無ければ「訳す」→日本語（手元の LLM の道の模擬）。日本語の文には訳すを出さない。 根拠: 2026-12-02 利用者「上に出ている今朝のまとめと今週のまとめは、もっと高さ方向を薄くして気にならないようにして。必要なときだけ開く感じにしたい。 各自英語で題名を短くつけて。Hotline とかそんなの」「英語文の翻訳とか要約とかはできないか」。 撮影: test-results/news-strip-{closed,open,translated}-{390,320,1280}[-dark].png（NEWS_SHOTS_DIR があればそこにも写す）。 */

- ニュース: まとめの帯は 1 行・英語の名前・押すと開く（${width}px・${scheme}）
- ニュース: まとめの英語の見出しは訳があれば日本語で出し、無ければ「訳す」で訳せる（390px）
- ニュース: 話題・見出しを押すと新着が絞り込まれる（まとめの帯から・390px）
- ニュース: 動きを減らす設定でも札は開閉できる（390px）

### frontend/e2e/news-noesis.spec.ts

目的: 目的: News を「Noesis の窓」として作り直した画面（/news）を確かめる。API は page.route の模擬（本物の Noesis の応答の形・点 10,000 の地図）。外へ通信しない・本番の Noesis に触れない。 守ること: ①今日＝Noesis の札・変化と食い違いの 1 行・分野ごとの今週の流れ・放送局が続く ②記事の板（訳・原文・関係する物）→ 物の板（関係・最近の記事）→ 地図へ・同じものを Noesis で開く道 ③変化＝件数・食い違いの組（どちらが正しいかは言わない）・タブの印・古い Noesis では断り書き ④地図＝点と線の数が Noesis の応答と同じ（間引かない）・見え方 4 つ・点を押すと記事と関係へ・探すと寄る ⑤検索＝行ごとに出どころの札（Noesis・どのつなぎ先か／AONEXIS）⑥つないでいない＝変化・地図のタブを出さず今までどおり／届かない・写しが遅れている＝帯で知らせ、手元の記事は出る ⑦PC 幅・390px・320px で横にあふれない・ライトとダーク。写真は ~/ControlDeck-評価/2026-12-02-Newsの改修-写真/。 評価: 見える文言・testid・地図の入れ物の data-nodes／data-edges（描いた数）・リンクの href。 対象: feature:news, file:frontend/src/pages/News.tsx, file:frontend/src/features/news/noesis/NoesisPanels.tsx, file:frontend/src/features/news/noesis/MapCanvas.tsx, file:frontend/src/features/news/noesis/Sheets.tsx 根拠: 2026-12-02 利用者「ControlDeck の NEWS 画面も Noesis と協調できるように大改修して。ただし、地図とかも見たい」・AGENTS.md「UI ルール」（320px・ダーク／ライト・不要な表示は隠す）。 */

- News（Noesis の窓）: 今日・記事の板・物の板・地図への行き来（${width}px）
- News（Noesis の窓）: 変化と食い違い（${width}px）
- News（Noesis の窓）: 地図は点・線を間引かず、見え方を切り替えられる（${width}px）
- News（Noesis の窓）: つないでいない・届かない・写しが遅れている（${width}px）
- News（Noesis の窓）: 今週の流れの札の見出しを押すと、同じ話題の記事が開く（札・件数もその見出しのもの）
- News（Noesis の窓）: 検索は出どころの札を出す・記事のカードから関係へ・古い Noesis の断り書き

### frontend/e2e/news-prep.spec.ts

目的: ニュース: 設定に「今日の下ごしらえの呼び出し n 回」と上限が出ること、ON AIR がチャンネルに合う記事であること。API は page.route で模擬する。 根拠: 2026-11-24 利用者「ある程度のまとまりを送って構造的に個別に返してもらう」（無料のモデルの 1 日の上限 50 回に気づけるように）、 本番で ON AIR とホームの 1 位が Bored.com（HN のトップ）でチャンネルに合わなかった。 撮影は test-results/news-prep-settings-{320,1280}.png・news-prep-onair-{320,1280}.png。 */

- ニュース設定: 今日の下ごしらえの呼び出し回数と上限（${width}px）
- ニュース: ON AIR はチャンネルに合う記事（${width}px）

### frontend/e2e/news-reader.spec.ts

目的: ニュースの「あなたの興味」の × とニュースリーダー。API は page.route でモック（外へ通信しない）。 目的: ①興味の × を押すと消え、読み直しても戻らず、「外した語」から戻せる ②記事を押すと外へ飛ばずリーダーが開き、 要約 → 元の記事のリンク → 本文の順に並び、取り出した本文がすぐ出て、訳の途中（訳 n/m）→ 完了へ順に差し替わる ③取り出せないときは元の記事へ移り、一覧は直リンク ④release は今まで通り外へ ⑤携帯（320・390）・PC（1280）・ライト・ダークで崩れない。 根拠: 2026-11-24 利用者「あなたの興味…それ × をしても消えない」「記事を押すと元ページへ飛ぶ…本文を取得して、英語なら日本語に翻訳して、リーダーみたいな形で 表示…冒頭にその全文の要約、その下に元リンク先のアドレス、翻訳文をその下から」「LLM で変換が終わったものから順次変えていけば、見れない不具合は発生しない」。 */

- ニュース: 興味の × で語が消え、読み直しても戻らず、「外した語」から戻せる
- ニュース: 記事を押すとリーダーが開き、要約 → 元の記事 → 本文の順で、訳が段落ごとに差し替わる
- ニュース: リーダーの途中の状態の撮影（320・390・1280、ライト・ダーク）
- ニュース: 本文を取り出せないときは失敗の画面を挟まず元の記事へ移り、一度失敗した記事は一覧から直リンク。release も外へ

### frontend/e2e/news-sources-images.spec.ts

目的: ニュース: 画像の無い記事のアクセントライン・ホームのカード（テロップ・まとめの概要・表示数）・取得の失敗の件数を出さないこと。API は page.route で差し替える。 根拠: 2026-11-23 利用者「無意味なアイコンを貼ったデカデカとしたエリア…アクセントラインだけにして、表示を小さくする」「取れなかった総数が1件ありますと表示されてますけれども、ニュースのところで表示しないでほしい」 「ニュースのソースの右側にプリセットボタン」「ホームのニュースに、今日（無ければ昨日）のまとめの概要と、記事を何個か。何個かは設定できるように」。 撮影は test-results/news-noimg-*.png・news-home-digest-{today,yesterday,none}-{390,1280}.png・news-presets-{320,1280}.png。 */

- ニュース: 画像の無い記事は大きな箱でなく細いアクセントラインで、取得の失敗の件数は出ない
- ニュース: 効かない「ホームに出す記事の数」は出さず、ほかの欄を保存しても値は残る

### frontend/e2e/news-sources-manage.spec.ts

目的: ニュース: 取得先の管理（/news/sources）。一覧・絞り込み・詳細と履歴・通信確認・間隔の変更・有効/無効・削除・一括・目録（おすすめをまとめて足す）・フィードを作る手伝い・サイトを追加。API は page.route で差し替える。 根拠: 2026-11-24 利用者「設定の中にボタンを置き、別の管理ページに飛ばして、疎通確認だったりとか、これまでの取得実績、最終取得日時などを確認、サイトごとに確認できたりとか、新しいサイトの追加、削除などができるように」 「これらを元に、情報収集の蓄積、ナレッジ化を効率的に実施してほしい」（目録・分野ごとの取得の間隔・フィードを作る手伝い）。 撮影は test-results/news-sources-{list,detail,add}-{320,1280}-{light,dark}.png。 */

- 取得先の管理: 一覧・絞り込み・詳細と履歴・通信確認・間隔と有効/無効・削除・一括
- 取得先の管理: おすすめをまとめて足す・分野で足す・フィードを作る手伝い（通信確認つき）・サイトを追加
- 設定 → ニュース: ソースは要点と「取得先を管理」への入口だけ

### frontend/e2e/news-swipe.spec.ts

目的: ニュースの画面の「指でずらす」操作・流れる文字・上の部分。API は page.route でモック（外へ通信しない）。 目的: ①ON AIR のチャンネルを左右の指でずらして変えられる（少しだけなら戻る・縦ならスクロールでチャンネルは変わらない） ②（まとめはバブルに変えたので news-digest-bubbles.spec.ts へ移した）③Marquee がデータの読み直し（項目の配列が新しく作られる）で位置を巻き戻さない ④上の部分（取り直す・設定・表示・検索）が押せて、狭い幅でも低い。撮影は test-results/ と scratchpad の shots4 に残す。 根拠: 2026-11-24 利用者「CH の上で左右にフリックすると CH が変わるようにして」「今週のまとめの上で左右にフリックすると今朝のまとめ」 「流れる文字・フリップのアニメーションはスムーズに」「取り直すボタンがある行から今週のまとめまでの表示がやぼったい」。 */

- ニュース: ON AIR を左右に指でずらすとチャンネルが変わり、少しなら戻り、縦ならスクロールでチャンネルは変わらない
- ニュース: 新着の一覧を左右に指でずらすと前後のチャンネルになる
- ニュース: Marquee は項目の配列が作り直されても（読み直し）位置を巻き戻さず、要素も作り直さない
- ニュース: 上の部分（取り直す・設定・表示・検索）は押せて低い（${design} ${width}px）

### frontend/e2e/news-topics.spec.ts

目的: 目的: News の「話題」（話題のランキング。Noesis の出来事を 並べ方・分野・期間 で並べ直した上位 20 件。おすすめは「あなたに」と「世の中の大きな話題」の 2 つの見出し）を確かめる。API は page.route の模擬。外へ通信しない・本番の Noesis に触れない。 守ること: ①既定はおすすめ（あなたに＋世の中の大きな話題の 2 つの見出し。あなたには件数が可変・0 件の日は 1 行の案内）・7 日・全分野 ②並べ方・分野・期間を選ぶと並び直る（伸びでは「24時間で +N」が出る）③次の 20 件で続きが読める ④行を押すと出来事の記事の一覧→記事の板へ進める ⑤選んだ並べ方・分野・期間は再読み込みしても覚える ⑥つないでいないときは「話題」のタブを出さない ⑦PC 幅・320px で横にあふれない・ライトとダーク。撮影は ~/ControlDeck-評価/2026-12-13-話題のランキング/。 評価: 見える文言・testid・行の順（題）・ボタンの押下状態。 対象: feature:news, file:frontend/src/features/news/noesis/TopicsPanel.tsx, file:frontend/src/features/news/noesis/Sheets.tsx, file:frontend/src/pages/News.tsx 根拠: 2026-12-13 利用者「News の内容を読み切れない。上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示することは可能か？」・AGENTS.md「UI ルール」。 */

- News の話題: 並べ方・分野・期間・続き・出来事の板・覚える（${width}px）
- News の話題: 関心に合う話題が無い日は「あなたに」を 0 件にして 1 行の案内を出す（${width}px・大きな話題は出る）
- News の話題: つないでいないときはタブを出さない

### frontend/e2e/news.spec.ts

目的: ニュースの専門ページ（/news）: 放送局のデザイン・チャンネル・設定。API は page.route で差し替える（外へ通信せず、本物の記事にも依存しない）。 画像はテストの中で作る SVG の data URI（外部の画像の URL は使わない）。 守ること: ON AIR・チャンネルの切り替え・テロップ・NOW/TODAY/THIS WEEK・チャンネルの区画・数字が出る／チャンネルを押すと ON AIR が変わる／ 設定でデザインを変えると見た目が変わる／チャンネルを足せる／携帯（390・320px）で 1 列・横にあふれない／ 新着・アーカイブ・検索・👍・隠すは 1 段目のまま使える。撮影は test-results/ に残す。 根拠: 2026-11-23 利用者「OZY のようなページのデザインを参考に。設定で検索テーマや表示のデザインなど、ニュースを便利に使うための設定を詳細にできるように」。 */ 画面の中で縦に動く領域（アプリの殻）の全体が写るよう、撮影の間だけ viewport を伸ばす（fullPage は殻の内側までは写さない）。 */

- ニュース（放送局）: ON AIR・テロップ・区画・数字・チャンネルの切り替え（${width}px）
- ニュース設定: 未保存で別のタブへ移ると確認が出て、戻ると入力が残っている
- ニュース: 設定でデザイン・表示を変えると見た目が変わり、チャンネルを足せる
- ニュース: 5 つのデザインを順に選ぶ（並び・特徴の要素・保存・撮影）
- ニュース: ダークでも 5 つのデザインが読める（背景と文字が違う色）
- ニュース: 保存済みの「紙面」「コンパクト」は経済紙・テキスト一覧として扱う
- ニュース: 動きを減らす設定でテロップが止まる
- ニュース: 新着・チャンネル・絞り込み・👍・隠す・アーカイブ・検索（${width}px）
- ニュース: 記事が無いとき「今すぐ取得する」が出る
- ニュース: 今朝のまとめ・今週のまとめのカードと本文・出典（${width}px）
- ニュース設定: 取るタイミング・まとめ・モデル（時刻は自動の予定・入切は AI の使い方）（無料の印・許可が無い案内）・RAG（${width}px・許可${egress ?
- ニュース: 検索を「意味で探す（RAG）」に切り替えられる（消えた古い記事は操作なしで出る）
- ニュース: まとめは話題ごとの傾向・主な技術・注目点と「3 行」、英語の概要は「訳」の印、設定に重点の欄（${width}px）

### frontend/e2e/nexarch-room-detail.spec.ts

目的: Nexarch の管制室の中のチームの詳細（案 E の段 2）: 進み具合・やり取り・成果・設定の 4 つのタブ。API はモック（架空のデータ）。 目的: 作り直す前はチームの「…」に 18 項目（入り切り・シート・画面の移動・作る・消す）が 1 列に並び、押すとすぐ変わった。 設定を「設定」タブへ移して見出し・説明・スイッチ（今の値が見える）にし、危ない操作（止める・取り込む・片付ける・削除・ 閉じたチームをやめる）は確かめてから実行すること。要対応はどのタブでも上に出ること。名前を変える・片付けるが画面からできること。 評価: ① タブの切り替えと中身 ② 「…」は 3 項目まで ③ スイッチが今の値を示し、押すと送った欄だけ PUT する ④ 危ない操作は確認の後に API を呼ぶ ⑤ エキスパート切は 進め方・守り・通知 だけ、入で 担い手・上限と並列・板 ⑥ 320／390／1280px で横にはみ出さない。 根拠: 2026-12-04 利用者「機能が増えてきて、意味が分からなくなった。全部をチームの三点リーダーにまとめるのではなく」。 対象: feature:nexarch, file:frontend/src/features/commander/TeamDetail.tsx, file:frontend/src/features/commander/TeamSettings.tsx 撮影: NEXARCH_SHOTS=<フォルダ> で、前（作り直す前の画面）と後を <フォルダ>/{before,after}/<幅>-<場面>.png に残す。 */

- 詳細のタブ ${label}px: 進み具合・やり取り・成果を分け、要対応は常に上。止める・取り込むは確かめる
- 詳細の設定 ${label}px: 見出しごとのスイッチ。危ない操作は確かめる。名前を変える・片付ける
- 詳細 1280px エキスパート入: 担い手・上限と並列の設定と、進み具合の板が開く
- 詳細の比較画像（前）${width}px

### frontend/e2e/nexarch-room-settings.spec.ts

目的: Nexarch の設定（歯車・全体の既定）と、チームごとの上書き（案 E の段 3）。API はモック（架空のデータ）。 目的: 設定を「全体の既定」（歯車）と「このチームだけ」（チームの設定タブ）に分け、どこが既定と違うかが見えること。 既定を変えたときの届き方（進め方・通知はすぐ／守り・担い手・上限と並列は次に頼むときから）が画面に書いてあること。 評価: ① 歯車で設定が開き、見出しごとに届き方の説明がある ② スイッチが PUT /settings/team-default-values を送った項目だけで呼ぶ ③ 守りを外す向きは確かめる ④ チームの設定に「既定どおり／このチームだけ」が出て、「既定へ戻す」が reset を送る ⑤ 次に頼むときから効く項目は、チームの行に予告が出る ⑥ エキスパート切は 上限と並列 を隠す ⑦ 390／1280px で横にはみ出さない。 根拠: 2026-12-04 利用者の判断「全体の既定の届き方: 項目で分ける」。それまでは設定 16 個のうち全体の既定を持つのは 2 個だった。 対象: feature:nexarch, file:frontend/src/features/commander/NexarchSettings.tsx, file:frontend/src/features/commander/TeamSettings.tsx 撮影: NEXARCH_SHOTS=<フォルダ> で、前（作り直す前の画面）と後を <フォルダ>/{before,after}/<幅>-<場面>.png に残す。 */

- Nexarch の設定 ${label}px: 全体の既定を歯車で決める。届き方が書いてあり、守りを外す向きは確かめる
- Nexarch の設定 1280px エキスパート入: 上限と並列・スウォームの上限を既定にできる。チームの設定にも上限が出る
- Nexarch の設定の比較画像（前）${width}px
- OpenCode の守り ${label}px: リーダーが OpenCode のチームは替えた理由が出る・関所はチームごとに入切できる
- チームを動かす機械の既定（${width}px）

### frontend/e2e/nexarch-room.spec.ts

目的: Nexarch の管制室（案 E の段 1）: 全チームを「要対応・進行中・終わった」で並べ、要対応をその場で片付ける。API はモック（架空のデータ）。 目的: 「チーム」のタブを管制室にし、どのチームが人を待っているかが開いてすぐ分かること。要対応の行で答える・再開する・取り込む （確認つき）ができること。行を押すと詳細が開き（1280px は横に並ぶ・狭い画面は 1 画面で ← で戻る）、「…」から元の画面へ戻せること。 評価: ① 3 群の並びと件数・計器（上限までの残り・金額）② その場の操作が API を呼び、行が群を移る ③ 詳細の開き方と戻り方 ④ ナビの印 ⑤ 元の画面へ戻す・新しい画面にする ⑥ 320／390／1280px で横にはみ出さない・押せる大きさ ⑦ エキスパートの切と入。 根拠: 2026-12-04 利用者「Nexarch の機能が増えてきて、意味が分からなくなった。管制室みたいな物を」「戻せるようにして、順番にやって、 比較画像を載せて」。それまではチームを 1 個の select で選ぶだけで、質問で待っているチームは 1 つずつ開かないと分からなかった。 対象: feature:nexarch, file:frontend/src/features/commander/ControlRoom.tsx, file:frontend/src/features/commander/roomFlag.ts 撮影: NEXARCH_SHOTS=<フォルダ> を付けると、作り直す前（before）と後（after）の画面を <フォルダ>/{before,after}/<幅>-<場面>.png に残す。 */

- 管制室 ${label}px: 要対応・進行中・終わったの 3 群と、その場で答える・再開・取り込む
- 管制室 ${label}px: 行を押すと詳細が開き、戻れる。頼むと新しいチームが開く
- 管制室 390px エキスパート入・ダーク: 細かい数（トークン）が出る
- 管制室: ナビに要対応の印が出る。「…」から元の画面へ戻せて、また新しい画面にできる
- 管制室の比較画像（前）${width}px
- 管制室: 要らなくなった要対応のチームを、カードから確認つきで片付けられる（質問の行には出さない）

### frontend/e2e/nexarch-team-visual.spec.ts

目的: Nexarch の AI チームの「見て楽しい」表示（計画の流れ図・進み具合の輪・最近の出来事・質問の札・完了の祝い・動き）。API はモック。 目的・根拠: 2026-11-29 利用者「Nexarch においては AI チームの表示をさらに見やすく使いやすくできないか。他の AI チームや オープンソースプロジェクト、Claude のチームの情報表示を参考に、グラフィカルでアトラクティブで楽しくなるような表示にして。 動きがもっとあるとよい」。あわせて「iPhone だと Nexarch のアニメーションが一切表示されない」（端末の「視差効果を減らす」）。 確かめること: ① 計画（plan.items）が依存の深さごとの段に並び、線でつながる。走っている仕事へ入る線だけが流れ、走っている仕事には進み具合の棒。 ② 進み具合の輪（済み／全体）・質問の札（押すと質問の欄へ）・最近の出来事（最新 3 件）が出る。完了したら祝いの札が出る。 ③ 動きを減らす端末では、流れる線・回る輪・紙ふぶきは止まり、状態の明滅（.cd-calm）は残る。 ④ 320／390／1280px・ライト／ダークで横にはみ出さない。ノードは押せる大きさ（44px 以上の高さ）。 */ この spec は作り直す前の画面（チームを select で選ぶ・設定は「…」）を守る。新しい画面（管制室）は nexarch-room.spec.ts

- Nexarch のチーム ${label}px: 計画の流れ図・進み具合の輪・質問の札・最近の出来事（ライト・ダーク）
- Nexarch のチーム ${label}px: 完了したら祝いの札（紙ふぶきは一度だけ）と 100% の輪
- Nexarch のチーム: 動きを減らす端末では流れる・回る動きを止め、状態の明滅は残す
- Nexarch のチーム 1280px: 動きを減らす端末では計画の線を流さない

### frontend/e2e/node-status.spec.ts

目的: 推論の機械（別のノード）の GPU・VRAM・空き・読み込み済みモデルの表示（2026-12-05 ノードの自己紹介と状態の口）。 目的: 司令塔の画面が、ノードの /node（フルの AONEXIS）・/status（node-agent）から取った GPU 名・VRAM の使用/総量/空き・使用率・温度と 読み込み済みのモデルを、普段の画面（エキスパートでなくても）の各ノードの行に出すこと。計測が無いノードは行を出さないこと。 PC 幅と 320px で横にはみ出さないこと。 評価: API（/inference-nodes）を差し替えた状態を実画面で見る。NODE_SHOT_DIR があれば写しを残す。 対象: route:/settings/nodes, file:frontend/src/features/settings/InferenceNodesSettings.tsx 根拠: docs/implementation-status.md「ノードの自己紹介と状態の口」。外部へは何も取りに行かない。 */

- 推論の機械: GPU・VRAM・空き・読み込み済みが行に出る（${label}）

### frontend/e2e/notification-settings.spec.ts

目的: 目的: - 設定 → 通知 の「通知の種類」で、種類ごとのスイッチの保存（再読み込みしても残る）と、既定（調査の完了は有効・ ふつうの会話は無効）が出る。 - 「通知のお休み」の開始・終了の時刻が「自動の予定」で保存され、通知の面に値と行き先が出る。今の状態（お休み中かどうか）が出る。 - 320px と 1280px で横にあふれず、ライト・ダークで読める（撮影を test-results に残す）。 根拠: 2026-11-23 利用者の依頼（お休みモード＝今の「通知のお休み」・通知の種類の拡充）。2026-12-26 の組み替えで時刻は「自動の予定」へ。実の API（検証用インスタンス）で確かめる。

- notification kinds and quiet hours are saved and shown

### frontend/e2e/opencode-child-model.spec.ts

目的: 目的: (1) 設定の「子エージェントのモデル」で、親と同じ・指定・自動を選べ、別の機械（登録ノード）のモデルが選べること。 (2) 裏の子がモデルの順番待ちのとき、カードに「止まっているかも」ではなく「モデルの順番待ち（同時 N・他に M 件）」と どの機械のモデルで動くかが出ること。320px で横にあふれず、押せる所は 44px 以上。 根拠: 2026-12-20 本番。親と裏の子 2 つが同時 1 の Maya を取り合い、子が 99 分経っても終わらず「16 分動きなし」と出た。 利用者「別の推論 API PC を使って子の動作ができるようにしてほしい。例えば、この作業をゲーム用 PC に任せられるようにする」。 評価: 選択肢の中身・順番待ちの言葉・stalled が出ないこと・横あふれ 0。画面写真を目で見る。 対象: file:frontend/src/features/opencode/RolesPanel.tsx, file:frontend/src/features/workflows/OpenCodeActivity.tsx

- 子のモデル: 別の機械のモデルを選べる (${width}px)
- 裏の子がモデルの順番待ちのとき、止まっているかもと出さず機械名を出す (${width}px)

### frontend/e2e/opencode-focus.spec.ts

目的: 画面を開いただけで software keyboard が上がらないこと。 以前は入力欄に autoFocus が付いていて、OpenCode を開くだけで keyboard が せり上がり、プロジェクト一覧も開始ボタンも隠れていた。v1/v2 は同じ コンポーネントなので両方の route で縛る。 */

- ${path}: 開いただけでは入力欄へフォーカスが入らず、タップで入る

### frontend/e2e/opencode-resume.spec.ts

目的: 目的: OpenCode 画面で、閉じた（TUI を終えた）セッションが一覧に残り、続きから開ける。 評価: 「閉じたセッション」の一覧に終了済みの行が出て 44px 以上で押せる。押すと resume=last つきで開く要求が飛ぶ。幅に収まる（API は差し替える）。 対象: feature:opencode

- closed OpenCode session can be resumed (${width}px)

### frontend/e2e/opencode-roles.spec.ts

目的: OpenCode 設定の「役割とモデル」。 目的: 役割（計画・開発・最終検証・評価。調査・簡易検証・相談は 2026-12-20 に廃止）ごとに自由にモデルを選べ（全部違っても保存できる）、 同じ段に別のローカルがあればお知らせだけ出ること。最終検証＝開発のお知らせ。320・1280、ライト・ダークで読めること。 根拠: 2026-11-22 利用者「個別にモデルを設定できるようにして。全部同じも全部違うも。変な制限は設けなくて良い」。 検査はサーバー（/opencode/roles/check）が持つので、ここは検証用インスタンスの本物の API を通す。 */

- 役割とモデル: どの組み合わせでも保存できる (${width}px ${scheme})

### frontend/e2e/opencode-scroll.spec.ts

目的: 目的: 端末の OpenCode で、指のスクロールがアプリへ届き、表示が動く。 評価: 指で払った操作がアプリへ送られ、表示が動く（動かなければ失敗）。 対象: feature:terminal, feature:opencode, route:ui-terminal-ws

- scrolling: ${label}

### frontend/e2e/passkeys.spec.ts

目的: 目的: パスワードだけの記憶したアカウントとパスキーの追加・削除の流れが、設定の画面で動く。 評価: アカウント設定にパスキーが追加・一覧され、削除できる。ログアウト・再ログインが働き、横にはみ出さない。 対象: feature:auth-access, api:POST /api/v1/auth/logout

- password-only remembered account and passkey lifecycle ${width}

### frontend/e2e/password-settings.spec.ts

目的: 目的: パスワードを変更すると現在のセッションが失効して再ログインを求められ、画面は幅に収まる。 評価: 変更のダイアログが出て、変更後にログイン画面へ戻る。はみ出さず、ブラウザのエラーが無い。 対象: feature:auth-access

- changes password and revokes the current session without viewport overflow

### frontend/e2e/patents-ux.spec.ts

目的: Patent の「見やすさ」と、資料 → 知識 → アイデアの 3 段の画面（K5）。 目的（どれも、中身のある状態でないと確かめられないので、応答は e2e/fixtures/patents-mock.ts へ差し替える）: 1. 一覧: 期限を超過した案件・14 日以内の案件が、上の「期限」の線と、期限が近い順のカードの先頭に出ること （作成順の一覧に埋もれない）。並べ方を「更新が新しい順」に替えられること。 2. 案件: どの幅でも、上の「いま」のカードに段階・次にやること・いちばん近い期限が見え、押すと「期限」が開くこと。区画のタブは 6 個とも ラベルが切れず、横へ送らずに全部見えること（390px で「概…ヒア…請…」と読めず、8 個のうち後ろが隠れていた。2026-12-26 に 文献・ウォッチ・分析を「先行文献」へまとめ、右の欄をやめた。2026-12-26 の PC の刷新で、1360px〜 だけ右に「いま」の列を戻した。この試験は 1280px 以下）。「期限」は 出来事 → 今日 → 期限 の順に 1 本の線で並ぶこと。 3. 請求項: 構成要件 × 文献の対応表が出て、どの文献にも ○ が無い構成要件（相違点の候補）が分かり、 印からその文献の判定（根拠）へ移れること。狭い幅でもページは横に崩れないこと（表の中だけ横へ送る）。 4. 3 段の画面: 資料を探す → 資料を選ぶと知識 → 引用元へ行って戻る（ボタンでも、ブラウザの戻るでも、押した知識へ戻る）→ 承認済みの知識だけを根拠に選べる → アイデアを書いて案件にする（作成・概要・先行文献の 3 つの API へ、書いた内容と根拠が渡る）。 PC は 2 列（知識とアイデアが同時に見える）、iPhone は 1 列（段を切り替える）。 根拠: 2026-11-29 利用者「特許の開発もクロードが進めて。特に使いやすい UI/UX を心がけて、見てて楽しくなるデザインにして」、 docs/HANDOFF-knowledge-platform.md §6 の K5「資料 → 知識 → アイデアの 3 段の画面（PC 2 列・iPhone 1 列、引用元へ行って戻る）」、 計画 §10.2 の 1（3 層を混ぜない: 根拠にできるのは承認済みの知識だけ）。 本物の API での案件の操作（作成・保存・削除）は patents.spec.ts と button-sweep.spec.ts が確かめる。ここでは外部へ何も送らない。 */

- Patent 一覧: 期限の線と、期限が近い順のカード（${width}px）
- 案件: 期限の帯・切れないタブ・期限の時系列・対応表（${width}px）
- 案件: 先行文献は 1 つの流れ（登録・候補・探す・見張る）（${width}px）
- 資料 → 知識 → アイデア: 引用元へ行って戻り、根拠を選んで案件にする（${width}px）
- 動きを減らす設定でも、期限の明滅は残り、線の流れは止まる（320px）

### frontend/e2e/patents.spec.ts

目的: Patent（特許調査・検討）画面。案件の作成 → 案件のページ（/patents/:id）→ 概要 → ヒアリング → 期限 → 請求項 → AI 支援 → 分析、 一覧の「分析」（グラフ）と「公報」を、PC 幅と 320px で通す。 根拠: 2026-11-21 利用者「PatentBuddy のアドオンは不要。Patent 機能をつけて」、同日「新しい特許の開発フローがフローティング ウィンドウになっている。コントロールデックと統合してほしい」（案件はシートではなくページで開く・戻るで一覧へ）と 「特許の分析をグラフで（推移・書誌・請求項・類似・バブル）」。 検証用インスタンスにはローカルのモデルも公報も無いので、AI 支援は「外部へ送らない」案内、分析は空の案内が出ることを確かめ、 グラフの見た目は分析の API の応答を差し替えて撮る。 ウォッチ・公開データの取得（R3-2）: 検索語は外部へ送られるが、確認のチェックは無く（2026-11-22 に自動の検査へ置き換え）、案件の未公開の文章を 25 文字以上そのまま写した検索語だけをサーバーが止めて言い換えの案を出すこと、 鍵の無い取得先（EPO）は選べないことを、本物の API の取得先一覧で確かめる。外部へは実際には送らない（「いま取得」は押さない）。 AI クレームチャートの判定（R3-3）: 判定の結果（○ △ × ?、引用を確かめられず ? にした行、古い判定の注意）の見え方を、 判定の一覧の応答を差し替えて確かめる。検証用インスタンスにはローカルのモデルが無いので「判定」は押せないこと。 */

- Patent: 案件のページで期限と請求項を扱う（${width}px）
- Patent: 分析のグラフ（応答を差し替え・${width}px）
- Patent: ウォッチは確認のチェックが無く、写した検索語だけ止まる（${width}px）
- Patent: AI クレームチャートの判定の表示（応答を差し替え・${width}px）
- Patent: 公報が無いときの分析と公報の画面（1280px）

### frontend/e2e/persistent-login.spec.ts

目的: 目的: ログインを保つ（persistent）設定の cookie が、ブラウザの復元後も有効で、期限と属性が正 しい。 評価: 復元した文脈でログイン画面にならず auth/me が通る。cookie は HttpOnly・Same Site=Lax で期限が約 30 日。 対象: feature:auth-access, api:GET /api/v1/auth/me

- persistent login survives restored browser context (${width}px)

### frontend/e2e/positioned-figure.spec.ts

目的: 目的: 位置指定の技術図が決定的なSVGを作成し、仕様外の入力を拒否する。 根拠: 表示・拡大・SVG保存で同じ図を使い、入力をHTML/SVG/CSSとして解釈しない。 評価: 全図形、出力寸法、ラベルのテキスト化、仕様外/過大/範囲外の拒否。 対象: file:frontend/src/features/workflows/technicalDiagrams/figure.ts

- all ordinary primitives and escaped caption produce the same standalone graphic
- positioned figures do not accept caller markup, unbounded geometry, or extra keys
- positioned SVG enforces the exact figure source limit

### frontend/e2e/project-lab-cast-state.spec.ts

目的: 目的: 声と立ち絵の「状態 → 見せ方」（カードの印 13 通り・絞り込みと並び・大きなボタンの状態・人物の段と主ボタン・帯）が、 画面を持たない関数 castState.ts のまま正しい（画面と試験が同じ表を見る）。ブラウザ・ログインは使わない。 根拠: 2026-12-09 声と立ち絵の見直し（設計 §2-2 (d)・§5）。vitest が無いため Playwright の node 実行で単体試験にしている。

- カードの印 13 通り
- 絞り込みと並び: 対応が要る → 作業中 → 直す途中 → 未着手 → 完了。同じ中は台帳の順
- 大きなボタンの状態
- Project Lab の帯: 人物が 0 人なら出さない・要対応の印を並べる
- 人物の段と主ボタンは常に 1 つ（声）
- 人物の段と主ボタン（立ち絵・両方・新しい人物）

### frontend/e2e/project-lab-cast.spec.ts

目的: 目的: Project Lab「声と立ち絵」の画面（帯からの入口と行き来・一覧の大きなボタン 1 本とカード・確認の 1 枚・人物の段と下の主ボタン・その他・ SonicForge が使えないときの案内）が、設計（2026-12-09）どおりに出て、320・1280 で横にはみ出さず、押す物が 44px 以上である。 根拠: 2026-12-09 利用者「Project Lab から戻ってこれない」「1 人ずつ直してから、まとめて台詞を作る」。API は模擬する（SonicForge・MediaForge・実データは使わない）。

- 入口と行き来: 帯・パンくず・戻ってもう一度入れる（${width}px）
- 入口: 人物が 0 人のプロジェクトでは帯が無く、情報の中から始められる（${width}px）
- 一覧: 大きなボタンの状態・確認の 1 枚・絞り込み・カード・消したもの（${width}px）
- 一覧: カードの印・絞り込み・▶・名前で探す（${width}px）
- 一覧: 人物 0 人は取り込みと新しい人物が中央に出る（${width}px）
- 人物: 声の段ごとの主ボタン・下書きの保存・選ぶ・試す・採用・次の人へ（${width}px）
- 人物: 失敗は 1 回だけ・立ち絵は 1 段で採用・台詞の節（${width}px）
- その他: 各項目が開き、今と同じ API が飛ぶ・確認の 1 枚（${width}px）
- SonicForge が無いとき: 声の段のボタンを出さず案内を出す。MediaForge が無いと立ち絵も同様（${width}px）
- 見た目: エキスパートの切と入・ダークとライト・押す物は 44px 以上（${width}px）

### frontend/e2e/project-lab-machine.spec.ts

目的: 目的: Project Lab の「実行」で動かす機械を選べて、動かしている機械の名前が実行の記録に出ること。 この機械でしか動かせない物は理由が読め、使える機械がこの機械だけなら、選択を出さず今までと同じ見た目のままであること。 評価: API（/placement・/project-lab）を差し替えた状態を実画面で見て、送る本文を確かめる。1280px と 320px で横にはみ出さない。 対象: file:frontend/src/features/projectlab/RunMachine.tsx, file:frontend/src/pages/ProjectLab.tsx 根拠: 2026-12-28 の評価「Project Lab の『実行』に機械の選択が無い（この機械で走るだけ）」。docs/distributed-work.md「入口」。 */

- 実行する機械を選ぶ（${width}px）
- この機械でしか動かせない物は理由を出す（${width}px）
- 使える機械がこの機械だけなら、今までと同じ（${width}px）

### frontend/e2e/project-lab-rename.spec.ts

目的: 目的: Project Lab のプロジェクト情報で、表示名をその場で書き換えられる（✏️ 名前を変える）。 自動で作られた作業場所には「どこから作られたか」の小さな印（Nexarch・チーム・AI アシスタント）が出る。 根拠: 2026-11-27 利用者「作業場所は既定の作業場所に自動で名前を振ってもらって、後で書き換えられるようにし、 そこを Project Lab からも見られればよくないか？」。API は模擬する。320・1280 で横にはみ出さない。

- project lab: 表示名を書き換えられ、作成元の印が出る（${width}px）

### frontend/e2e/project-lab-team.spec.ts

目的: 目的: Project Lab で、プロジェクトが Nexarch の AI チームの作業場所なら、見出しに「AI チーム」の札が出て、情報の枠に チームの状態・変更ファイル（＋−の行数）・ファイルごとの差分・仕事の一覧が出ること。 根拠: 2026-11-28 利用者「チームの作業場所を設定したと思うんだけど、プロジェクトラボでその成果物とか見れないんでしょうか。 今後チームを使うことがあると思うので見れるようにしてほしい」。API は模擬する。320・1280 で横にはみ出さない。

- project lab: AI チームの成果（変更ファイル・差分・仕事）を見る（${width}px）

### frontend/e2e/project-lab-web.spec.ts

目的: 目的: Project Lab の Web プロジェクトを、隔離した profile で起動・プレビュー・停止で きる。 評価: プロジェクトの見出しと実行ボタンが出て、起動するとプレビューの frame が表示される。停止でき、レイ アウトが収まる。 対象: feature:project-lab

- starts, previews, and stops an isolated Project Lab Web profile

### frontend/e2e/project-lab-workspaces.spec.ts

目的: 目的: Project Lab の一覧の上の「プロジェクト｜作業場」の切り替えと、作業場のカード（元・開発対象の札・ 進み具合・ToDo・最後に動いた時刻・会話を開く）が正しく出る。AI アシスタントの作業フォルダの選択欄は 「CodeDEV のプロジェクト」と「作業場（一時）」に分かれ、「🧪 ＋ 新しい作業場（AONEXIS を直す・試す）」は選択欄の中の「➕ 新規作成」のすぐ下に出る（利用者の決定。選択欄の外の別のボタンは作らない）。 根拠: 2026-11-22 利用者「Project Lab で現在の進捗とかって確認できないんだったっけ…参照先がテンポラリーな フォルダなら、今あるドロップダウンの一覧とは別にした方がいい」「入口が選択欄のいちばん下に隠れて分からない」。 API は模擬する（箱・OpenCode を動かさない）。320・1280、ライト・ダークの撮影もこの中で行う。

- project lab switches to workspaces and shows progress (${width}px ${scheme})
- assistant folder select separates codedev and workspaces (${width}px ${scheme})
- workspace lab runs, listens and stops (${width}px)

### frontend/e2e/project-lab.spec.ts

目的: 目的: Project Lab で、成果物のあるプロジェクトの成果物をプレビューし、ソースファイルを実行でき、ペ ージがスクロールで崩れない。 評価: HTML の成果物は sandbox の iframe で script が動いた状態で表示される。ファ イルのシートは検索・形式の絞り込み（実在する拡張子だけ）ができ、選択でプレビューが切り替わる。プロジェク トが無い環境では飛ばす。 対象: feature:project-lab

- previews artifacts and runs a source file without page scrolling

### frontend/e2e/projectlab-audio.spec.ts

目的: 音声の成果物は再生器を出す。 以前は Centered（文言用の grid）に入れており、place-items-center が中身を内容幅 まで縮めていた。audio は内容幅を持たないので幅 0 になり、携帯では押せなかった。 読み込みは成功していたぶん、見た目だけでは気づけない壊れ方だった。

- an audio artifact gets a player wide enough to press

### frontend/e2e/release-bundle-settings.spec.ts

目的: 目的: 導入済みのリリース bundle を設定の機能タブで管理でき、その Add-on から生成できる。 評価: 機能の行に無効化が出て PREVIEW の印が無い。Media の画面へのリンクで /x/media-f orge/workspace に移り、埋め込みの bridge が ready になる。 対象: feature:features-registry, feature:addons

- manages an installed release bundle and generates through its Add-on

### frontend/e2e/remote-desktop-toggle.spec.ts

目的: 目的: 設定のリモートデスクトップの切り替えで、ナビの「Remote」が消え、/remote に無効の表示が出て、 オンで戻ること（PC 幅 1280 と 320px）。画面の撮影も残す。 根拠: 利用者の依頼（2026-11-21）「リモートデスクトップは一旦停止する。設定に有効・無効のボタンを。 オフになったらホームのアイコンも消す」。検証用インスタンスは xrdp を操作しない（toggle.py の isolated）。

- remote desktop toggle hides and restores the feature at ${viewport.width}px

### frontend/e2e/resource-load-profile-ui.spec.ts

目的: 目的: LLM 共通設定の「Add-on への GPU の譲り方」パネル（方針の説明と連動、載せ直し制御、 譲り合いの目安）がモバイル（320px・横溢れなし）と PC の両幅で出ることを確かめる。 根拠: 退避(yield)機構は 2026-09-04 の 4deb560「画像生成をRAMへ載せてLLMと共存させ、退避(yield)機構を廃止する」で 廃止され、この spec が確かめていた cold/warm 実測・今すぐ退避の UI は GPU Broker パネルごと画面から無くなった。 2026-11-22 の監査で本 spec が main で落ちていることを確認（HANDOFF-opencode-dev-environment 不具合と課題 14）。 保証していた「退避の根拠の説明」は対象の機能が製品から削除されたため立て直せず、後継パネルの説明に読み替えた。

- explains the add-on GPU policy and reload controls at mobile and desktop widths

### frontend/e2e/route-map.spec.ts

目的: 目的: ルートマップの画面（GET /api/v1/route-map の実データ）が、 - 最初の画面で全体（本数・守りのないルートの印・分野のカード）を出し、全 127 本の図は出さないこと（エキスパートの中だけ） - 分野・所を選ぶとその範囲だけの図になり、同じ元・先・道のルートが 1 本の線にまとまること - 箱・線・行を押すと詳細（流れるもの・守り・ファイル）が出て、PC 幅では図に重ならず、320px では下からのシートになること - 「鍵の関所」: 鍵は 1 つ・関所 5 つ・断る先の要約が出て、図は線ごとの鍵の印を省き、断る棒とローカルへの道を残すこと（2026-11-29 利用者「鍵っていっぱいあるけど管理しきれるのか」） - 「機能」への切り替え: 機能の一覧・検索・詳細（ファイルは押して開く）が出て、どの API・画面も機能に属していること（機能マップ。2026-11-29 利用者） - Mac への切り替え: 要約（分類・証拠の段階）が出て、分類の一覧と線の詳細に「Mac での形」が出ること（2026-12-23 利用者「MAC 用のルートマップも作って」） - 検索・守りのないルートの一覧・エキスパートの出し分け・動きを減らす設定で流れの点が止まること・横にはみ出さないこと を確かめる。根拠: 2026-11-29 利用者「ルートマップって可視化できないか？」「UI/UX はデザイン性と利便性を備えて欲しい」。

- route map (${width}px, ${scheme})

### frontend/e2e/runpod-catalog.spec.ts

目的: RunPod の「使えるもの目録」（Models の RunPod タブ）と、Nexarch のチームの設定（資料の区分・RunPod の API サーバー）の画面の E2E。 API はモック（架空の価格・在庫）。実際の RunPod へは呼ばない。 目的: ① 目録の行に重み・必要 VRAM・Pod／Serverless の構成と単価・おすすめが出る ② 重みが無い行（GLM-5.4）は「用意できません」と理由を出す ③ 「用意する」は見積り（今日の残り・上限）を見せて確認してから prepare を送る（confirm=true・区分は public） ④ エキスパートでだけ選び方の細則・出典・ライセンス ⑤ 区分が決まっていないチームでは RunPod の担い手を選べない（理由が出る）／public にすると保存でき、メンバーに runpod が入る ⑥ 320／1280px で横にはみ出さない 根拠: 2026-12-04 利用者「どういう判断で Pod やサーバーレスを選ぶか・何が使えるか・カタログにして Models に／Nexarch に柔軟に組み込めるように」。 対象: feature:ai-gateway, file:frontend/src/features/models/RunpodCatalogPanel.tsx, file:frontend/src/features/commander/TeamRunpod.tsx 撮影: RUNPOD_SHOTS=<フォルダ> で <フォルダ>/<幅>-<場面>.png に残す。 */

- RunPod の目録 ${label}px: 構成と単価が並び、用意するは見積りを確かめてから
- RunPod の目録 ${label}px（エキスパート）: 選び方の細則・出典・ライセンスが開く
- Nexarch ${label}px: 区分が決まっていないチームでは RunPod を選べない（理由が出る）
- RunPod の小さなモデル ${label}px: GPU を選べて、試しに動かすの結果（秒・速さ・費用・削除）が出る
- RunPod の一覧 ${label}px${dark ?

### frontend/e2e/runpod-cost.spec.ts

目的: RunPod の「いまの費用」の画面の E2E。API はモック（実際の RunPod へは呼ばない）。 目的: (1) 設定の要約カードの上部と Nexarch の RunPod の見出しに、残高・今日（上限）・いま 1 時間あたりの額が出る (2) 動いている物があれば上限までの目安が出て、止まっていれば「0 ドル/時（止まっている）」で目安は出ない (3) 今月と内訳（Pod・endpoint）は普段は隠れ、エキスパートで開く (4) 320px・1280px で横はみ出しが無い。 根拠: 利用者の要望（2026-12-04「RunPod で現在費用も表示して欲しい」）。

- RunPod 費用 ${label}px: 普段は残高・今日・1 時間あたり、エキスパートで今月と内訳
- RunPod 費用 ${label}px: 止まっていれば 0 ドル/時で目安なし・Nexarch にも出る

### frontend/e2e/runpod-lifecycle.spec.ts

目的: RunPod の「お任せ」の要約と、手動の作成・削除（エキスパート）の画面の E2E。API はモック（実際の RunPod へは呼ばない）。 目的: (1) 普段は 1 枚の要約（動いている物・今日の使用額と上限・直近の自動操作・全部止める・お任せの切り替え）だけが見え、 手動の作成・削除はエキスパートでだけ開く (2) エキスパートで GPU を選ぶと見込み額を確かめてから作れ、AONEXIS が作った物に印が付く (3) 利用者が RunPod で作った物の削除は確認が出て force_foreign=true で送る (4) 非常停止は確認つき (5) 320px・1280px で横はみ出しが無い。

- RunPod お任せ ${label}px: 普段は要約だけ・全部止めるは確認つき
- RunPod 手動 ${label}px: エキスパートで GPU を選び、見込み額を確かめて作り、他人の物の削除は確認つき

### frontend/e2e/runtime-preferred-model.spec.ts

目的: 目的: ランタイムごとの起動モデル（preferred_models）を「LLM 共通設定」から選んで保存でき、 未準備のモデルは選べないこと。320px / 1280px で横にはみ出さないこと。 根拠: ランタイム切替時に起動モデルを固定したいという利用者の要望の回帰確認。 #24: 共通 UI の現在のランタイムカード名・コンボボックス名と一致しており変更不要（回帰のみ）。 レビュー #25 / 2026-11-28: 目的と根拠を明示し、共通設定の回帰として実際に実行して通す （安易な skip はしない）。 */

- runtime startup preferences can be selected and saved at ${width}px

### frontend/e2e/server-mode.spec.ts

目的: 目的: 設定 → 機能と拡張 → この PC の動き →「サーバーモード」の見え方を守る。 補助が未設定なら案内（sudo ./deck.sh service を 1 回）が出てスイッチは押せない／準備済みでスイッチを押すと確かめの小窓が出て、 注意（端末・Chrome が閉じる・tmux/SSH から）が読める／確かめて進むと PUT {enabled:true} が出て、前後の空き RAM が残る／ 試験の残りのプロセスがあれば「片付ける」の確かめの小窓が出る／Home の RAM の札に「サーバーモード」の印が出る／ 320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 利用者の依頼（2026-12-03）「推論 PC の場合、サーバーモードに変更する機能をつけて。RAM 消費を極限まで減らしたい」。 実機の systemd・デスクトップは触らない（API は page.route で差し替え）。撮影: E2E_SHOT_DIR（無ければ playwright の出力先）。

- server mode: setup note, confirm with warning, switch, cleanup (${label}, ${scheme})
- server mode: Home RAM tile shows the mark

### frontend/e2e/settings-addon-lending.spec.ts

目的: Settings →「別の機械」→「ほかの機械へ貸す」: 頼みの番号が出て、貸す物（Add-on と、別の入切の Nexarch のチーム・コマンドの実行）を選んで許可・変更・取り消しができる。 根拠: 2026-12-27 利用者の 3 台の構成（推論 PC の Add-on を司令塔から使う）。docs/addon-lending.md・docs/remote-teams.md・docs/distributed-work.md の「許可」。 借りる側の役はこの試験が務める（本物の口へ頼み、許可の前後で使えるかを確かめる）。秘密の値は画面に出ない。 */

- Settings: Add-on をほかの機械へ貸す（${width}px）

### frontend/e2e/settings-ai-tasks.spec.ts

目的: 設定 › AI を使う作業。入切を 1 枚で変える・ニュースのモデルをその場で選ぶ・メインの Noesis と行き先（AONEXIS／OpenRouter）を選ぶ。 対象: AiTasksSettings・NoesisMainCard・ModelSelect。1 本目は検証用のサーバーの本物の API（保存と読み直し）、残りは Noesis の応答だけを模擬する。 根拠: 2026-12-23 利用者「LLM を使う作業については入り切りをまとめて設定できるように」「複数の Noesis があってもメインの Noesis のみ」「OpenRouter の LLM も選べるように」。 撮影は test-results/settings-ai-tasks-*.png。 */

- AI を使う作業: まとめて止める・用途を切る・ニュースの作業を切ると保存され、読み直しても残る
- AI を使う作業: つないだ Noesis が無ければ、つなぐ行き先の 1 行だけを出す
- メインの Noesis: 行き先・OpenRouter のモデル・入切・メインの固定（${width}px・${scheme}）

### frontend/e2e/settings-android-sdk.spec.ts

目的: 目的: 設定の機能と拡張に「Android SDK（コマンドライン）」の行があり、ライセンスへの同意にチェックを入れるまで「導入」を押せず、 押すと同意つきで install-jobs へ送られること（取得は利用者の「導入」のときだけ）。入っていれば入っている部品が出る。 機器のシートでは、Android の機器を渡す設定でホストの adb が動いていれば「ホストの adb が機器を使っています」と 「ホストの adb を止める」が出て、押すと POST が飛ぶ。Android の道具が無ければ「設定で入れる」リンクが出る。 390px・1280px とも横にはみ出さない。 根拠: 2026-11-27 利用者「Android とかにも対応してね」（M5・iOS・Android の開発を OpenCode で）。API は page.route で模擬する （Google から何も取得しない・adb を止めない）。

- 機能と拡張: Android SDK（${width}px）
- 機能と拡張: Android SDK が入っているとき
- 機器のシート: ホストの adb の案内と設定で入れるリンク（${width}px）

### frontend/e2e/settings-box-playwright.spec.ts

目的: 目的: 設定の機能と拡張に「箱の Python の Playwright」の行があり、未導入なら「導入」で install-jobs へ送られること。 入っていて新しい版があるとき、版の差分（from → to）が出て、「この版へ更新する」を押したときだけ update-jobs へ送られること。 「無効化」で disable が飛ぶこと。細かい版・sha256 はエキスパートのときだけ出ること。390px・1280px とも横にはみ出さない。 根拠: 2026-12-02 利用者「（Papercraft の capture.py が箱で動かない件）アドオンとして Settings で導入でき、利用できるようにして」。 API は page.route で模擬する（PyPI・Playwright の配布元から何も取得しない）。

- 機能と拡張: 箱の Python の Playwright の導入（${width}px）
- 機能と拡張: 版の差分を見せてから更新する。版と sha256 はエキスパートだけ
- 機能と拡張: 入っているものは無効化できる

### frontend/e2e/settings-features-tidy.spec.ts

目的: 設定「機能と拡張」の整理（3 つの面・絞り込み・前の URL・検索）。 目的: 機能と拡張が「オプション機能／拡張機能／スキル」の 3 つの面に分かれ（この PC の動きは 2026-12-26 に「静かさと電力」の「サーバーモードと画面」へ）、 前の URL（?tab=skills・?tab=extensions・#feature-<id>）と設定の検索から、移した項目へ行けること。 オプション機能の一覧は、状態と分類の札で絞れ、札に状態が言葉で出ること。 評価: 面の並び・面ごとの中身・前の URL の行き先・絞り込み後に残る分類の見出し・検索結果の場所の表示。 320px で横にはみ出さないこと。 対象: route:/settings, file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/registry.ts 根拠: 2026-12-20 利用者「設定の機能と拡張画面のオプション機能が散乱してきたので、整理して。別のタブを作ってもいい」。 */

- 機能と拡張: 3 つの面と前の URL（${width}px）
- 機能と拡張: 状態と分類で絞る・札に状態が出る・絞り込み中でも #feature-<id> へ行ける
- 機能と拡張: 設定の検索で、移した項目と分類へ行ける

### frontend/e2e/settings-inference-nodes.spec.ts

目的: Settings →「推論の機械」: 別の機械（Mac mini・ゲーム用 PC）の登録。普段は一覧と状態だけ、宛先・区分・枠はエキスパート。鍵は画面に出さない。 根拠: 2026-12-03 利用者「Mac mini とゲーム用 PC を足して実質 2 台の API サーバにする」。応答の無い宛先（この機械の空きポート）で登録し、外れた状態の表示・削除までを見る。 */

- Settings: 推論の機械（${width}px・エキスパートの切と入）
- Settings: 推論の機械の Wake-on-LAN（${width}px）
- Settings: 機械を選んで 6 桁でつなぐ・自動の内容（${width}px）
- Settings: 電源の情報が無い・使えないときの理由（320px）
- Settings: 家のハブ（SwitchBot）で起こす（${width}px）
- Settings: つないだ後に SwitchBot で起こす（${width}px・普段の画面）

### frontend/e2e/settings-keys-research.spec.ts

目的: Settings →「API キー」の「調査（フォーラム・検索）」群: Reddit のキーを保存し、「つながりを確かめる」の結果が 1 行で出る。 根拠: 2026-11-23 利用者「Reddit の API を登録するところを作って、入っていたらそれを使って検索できるように。API の登録のところにまとめて」。 守ること: 群が出る・値は画面に出ない・Reddit に断られたときは「承認」と平易に言う・320px で横にはみ出さない。 API は page.route でモックする（Reddit へは繋がない・本番のキーも変えない）。 */

- Settings: 調査のキー（${width}px）

### frontend/e2e/settings-keys.spec.ts

目的: Settings →「API キー」: 外部のサービスのキーを 1 か所で。値は出さず、設定済みか・末尾の数文字だけ。消すのは確認つき。 根拠: 2026-11-21 利用者「EPO や特許庁の API のキーはどこで設定できる？設定の中にキーをまとめて。OpenRouter のキーも。消さないように」。 */

- Settings: API キー（${width}px）

### frontend/e2e/settings-news-cpu-llm.spec.ts

目的: 設定 → ニュースの「下ごしらえの使うモデル」（既定は CPU の Gemma 4 E2B）と、機能と拡張の「ニュースの下ごしらえ（CPU の LLM）」。API は page.route で模擬する（モデルは取得しない）。 根拠: 2026-11-24 利用者「基本的に CPU で動かした Gemma の小を使う。生成クオリティの問題なかったということなので、それを既定に設定する」。 撮影は test-results/settings-news-cpu-llm-{320,1280}.png・settings-news-cpu-llm-feature-{320,1280}.png。 */

- ニュースの下ごしらえ: 既定は CPU の Gemma（${width}px）
- 機能と拡張: ニュースの下ごしらえ（CPU の LLM）の導入（${width}px）

### frontend/e2e/settings-news-imagegen-tiers.spec.ts

目的: 設定 → ニュースの「モデルの精度」（小・中・大）と、機能と拡張の段ごとの導入ボタン。API は page.route で模擬する（モデルは取得しない）。 根拠: 2026-11-23 利用者「もうちょい精度の高いモデル使えないか？…このモデルを残しておいて、小中大みたいな感じで、選べるようにしてほしい、設定で」。 */

- ニュースの画像生成: 精度の選択（${width}px）
- ニュースの画像生成: 機能と拡張で段ごとに導入（${width}px）

### frontend/e2e/settings-node-cache.spec.ts

目的: 目的: Settings →「推論の機械」で、ノードのモデルの保存と取得（推論 PC の共有から取る）を画面から扱えること。 (a) 普段は取得中の 1 行だけ (b) エキスパートで保存モデル・上限・固定・自動で消す・共有から選んで取る・取得の進み (c) 固定の切り替えと取得の依頼が代理への正しい POST になる。1280px と 320px で横にはみ出さない。 評価: API を page.route で差し替えた状態を実画面で見る（本物の機械・共有へは何も送らない）。 対象: route:/settings/nodes, file:frontend/src/features/settings/NodeCache.tsx 根拠: 2026-12-20 利用者「モデルはサーバー立てて貸出を行い、容量が一定以内であれば保存しておくなどの設定もできるように」「推論 PC の LLM フォルダを共有し、読み取りのみ」 */

- 普段は取得中の 1 行だけ
- エキスパート: 保存モデル・固定・共有から取る

### frontend/e2e/settings-node-remote.spec.ts

目的: 目的: Settings →「推論の機械」で、ペア済みの代理（node-agent）のノードを画面から操作できること。 (a) 版と状態の印 (b) その他メニューの再起動は確認の後 POST /power {action:"reboot"} (c) 409 gaming は強行の確認から force:true で再送 (d) エキスパートで診断の要約・使っていないときの動き（そのまま・眠らせる・電源を切る） (e) ペア済みでないノードには操作が出ない。1280px と 320px で横にはみ出さない。 評価: API を page.route で差し替えた状態を実画面で見る（本物の機械へは何も送らない）。 対象: route:/settings/nodes, file:frontend/src/features/settings/NodeRemote.tsx 根拠: 2026-12-19 利用者の依頼（ゲーム用 PC をメインサーバーの画面から操作したい） */

- 印・電源メニュー・強行・未ペア
- 電源の節には、どこで眠らせるか・使えない機械はその理由が 1 行で出る
- 使っていないときの動きを選んで保存・待っている理由
- 使用中かを知らせてこない機械では、電源を切る方を選べない・代理の無い機械には欄を出さない
- エキスパートで診断の要約・未ペアは理由

### frontend/e2e/settings-noesis-link.spec.ts

目的: 設定 → ニュースの「Noesis とつなぐ」: 出どころ・つなぐ（指紋の見比べ）・鍵を渡す・診断・つなぎを切る。API は page.route で模擬する（ハブへは通信しない）。 根拠: 2026-11-25 利用者「ControlDeck に Noesisとつなぐ機能」。指紋を利用者が見比べるまで使い始めない／トークン・鍵を画面に出さない／320 で崩れない。 */

- Noesis: つなぐ → 指紋の確認 → 診断（${width}px）
- Noesis: 同期の失敗が診断に出る・違う指紋は破棄できる
- Noesis: 複数のつなぎ先（正本と写し・2 台目を足す・1 台だけ切る）（${width}px）

### frontend/e2e/settings-noesis-replica.spec.ts

目的: 設定 → ニュース →「PC の写し」: 既定は切（何も写さない）・入にすると分野を選べる・守る資料は印と確認・状態はエキスパートの中。API は page.route で模擬する（Noesis へは通信しない）。 根拠: 2026-11-30 利用者「推論 PC は… 二重管理のため、PC にもデータを保管する選択肢を ON/OFF で… よく使うデータベースを選択して保管できるように」。320px で崩れない。 */

- PC の写し: 既定は切 → 入 → 分野の選択（${width}px）

### frontend/e2e/settings-playwright-browsers.spec.ts

目的: 機能と拡張: 「Playwright のブラウザ」の項目と導入ボタン、OS のパッケージ（sudo が要る）はコピーできるコマンドだけ。 API は page.route で模擬する（実際には Playwright のブラウザを取得しない・sudo を実行しない）。 根拠: 2026-11-23 利用者「設定の機能の追加のところに導入ボタンを」「追加で入れないといけないものについては導入ボタンを」。 */

- 機能と拡張: Playwright のブラウザ（${width}px）

### frontend/e2e/settings-rustxng.spec.ts

目的: 目的: 機能と拡張の RustXNG の行で、検索の窓口と「検索サイトの結果の画面も読む」（既定は切）を変えられること。 未導入なら設定を出さず「導入」だけを出すこと。規約の注意と、切のときに見つからないことの説明が出ること。 固定している版が入っていれば「更新」を出さないこと。320px・1280px とも横にはみ出さない。 根拠: 2026-12-25 利用者「画面を読む機能を設定できるようにし、規定OfFとしておいて」。結果の画面の自動取得を規約で禁じているサイトがある（docs/research-rustxng.md）。 API は page.route で模擬する（GitHub から何も取得しない。本物の API は backend/tests/test_rustxng.py）。 対象: feature:features-registry, api:PUT /api/v1/features/rustxng/settings

- 機能と拡張: RustXNG の窓口と、画面を読む設定（${width}px）
- 機能と拡張: 未導入の RustXNG は導入だけを出し、反映の失敗は理由を出す

### frontend/e2e/settings-search-tools.spec.ts

目的: 機能と拡張の「検索と収集」: Web 本文抽出（resiliparse）の導入ボタン、取得先の設定（特許庁 API を含む）への入口、 分類ごとの「まとめて導入」。導入・まとめて導入は PyPI / npm から取得するので、ここでは押さない（見える・押せることまで）。 根拠: 2026-11-21 利用者「必要なコードやプラグインは、機能と拡張に導入ボタンと更新ボタンを付けて、個別管理・一括導入・更新」 「特許庁などからデータをダウンロードする API の設定はどこ？見当たらない」。 */

- 機能と拡張: 検索と収集（${width}px）

### frontend/e2e/settings-standby.spec.ts

目的: Settings →「別の機械」→「控えと交代」: 控えの側（番号を見くらべて許可 → 写しが届く → 表にする前の確かめ → やめる）と、司令塔の側（写した時刻・決まり・戻す・取り残された会話）。 根拠: 2026-12-28 利用者「推論PCはAoNexisのミラーとして稼働させて、主要機能をMACの代わりに代替できるようにしたい」。docs/design-standby.md。 控えの側は本物の口で試す（司令塔の役はこの試験が務める）。司令塔の側は 2 台要るので、口の答えを作って画面だけを見る。2 台の通しは lend-test/standby.py が見る。 */

- Settings: 控えになる・表にする（${width}px）
- Settings: 司令塔の側の控えと交代（${width}px）

### frontend/e2e/settings-usage-placement.spec.ts

目的: 設定 › AI を動かす場所 ›「仕事の配り方」の AI の行から開く、作業ごとの「動かす機械」（2026-12-21 の用途ごとの割り当て。12-28 に「仕事の配り方」へ移した）。 目的: (1) ふだんは主な用途ごとの選択だけが出て、機械の状態は「別の機械」の面にある (2) エキスパートで順番・条件・最後の手段を編集して保存できる（保存の本文を確かめる） (3) 前の URL（/settings/placement）で開ける (4) PC 幅と 320px で横にはみ出さない 評価: API（/models/usage-placement）を差し替えた状態を実画面で見る。USAGE_SHOT_DIR があれば写しを残す。 対象: route:/settings/placement, file:frontend/src/features/settings/UsagePlacementSettings.tsx, file:frontend/src/features/settings/WorkPlacementSettings.tsx 根拠: docs/implementation-status.md「用途ごとの割り当て」。外部へは何も取りに行かない。 */

- 用途ごとの割り当て: 簡易の選択・順番と条件の編集・機械の状態（${label}）
- 用途ごとの割り当て: ふだん（エキスパートでない）は主な用途だけで、順番の編集は出ない

### frontend/e2e/settings-ux-shots.spec.ts

目的: 設定の全カテゴリの写しを撮る（作り直しの前後を見比べるための道具）。 目的: Settings の左の一覧に出る全カテゴリと、AI の設定が置いてあるほかの画面（Models）を、 1280・390・320px、エキスパート切／入で撮る。合否は見ない（開けて撮れることだけ）。 評価: 写しが SETTINGS_SHOT_DIR に残ること。指定が無いときは何もしない（ふだんの関門では走らない）。 対象: route:/settings, file:frontend/src/pages/Settings.tsx 根拠: 2026-12-04 利用者「Settings の中身や AI 項目の名前や設定も改めて刷新して」。前後の写しで確かめる。 検証用インスタンス（架空のデータ）でだけ使う。本番では撮らない。 */

- 設定の全カテゴリの写し（${width}px）

### frontend/e2e/settings-ux.spec.ts

目的: Settings の分類（2026-12-26 の組み替え: 3 まとまり 11 カテゴリ）・名前・検索・前の URL・要対応の印の受け入れ E2E。 目的: - 左の一覧が 11 カテゴリで並び、AI の使い方（入り切り／チャットと記憶／調査／資料／開発／AI チーム）と AI を動かす場所（この機械／別の機械／外部の GPU／クラウドの AI／モデルの共有）が面で切り替わり、面に部品そのものがあること。 - 前の URL が全部、正しい面に着き、名前が変わった面は前の名前を知らせること。 - 検索の目録の全項目が、実在する面と枠を指し、項目ごとに必要な権限が組み替えの前と同じであること。 - 検索が項目に当たり（前の名前でも）、結果に置き場所を出し、開くとその面の枠まで送ること。エキスパートの項目は開くと入になること。 - 守りと費用が、外への送信・守る資料・費用の上限を 1 枚で見せ、要対応（上限なし・RunPod が止まった）を 左の一覧・面の切り替え・面の先頭に、エキスパートが切でも出すこと。値は見るだけで、変える場所へのリンクであること。 - 1280px・390px・320px ではみ出さないこと。 評価: 上の表示・遷移・属性を実画面で確かめる（守りと費用・要対応は API を差し替えて状態を作る）。権限と目録は地図を直接読む。 対象: route:/settings, file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/registry.ts, file:frontend/src/features/settings/GuardSettings.tsx, file:frontend/src/features/settings/ScheduleSettings.tsx 根拠: 2026-12-04 利用者「Settings の中身や AI 項目の名前や設定も改めて刷新して」、2026-12-26 利用者「設定の統廃合。分類や表示を 整理整頓して、関連する設定を散りばめずに集めて」。設計は docs/design-settings-ux.md。 決まりは AGENTS.md「UI ルール」（不要な表示は隠しエキスパートで開く・要対応の印は常に出す）。 外部へは何も取りに行かない。SETTINGS_SHOT_DIR があれば写しを残す。 */

- Settings: 11 のカテゴリと面で並び、面には案内でなく部品がある（1280px）
- Settings: 前の URL が全部、正しい面に着く
- Settings: 目録の全項目が、実在する面と枠を指す
- Settings: 検索に出る項目の権限は、組み替えの前から緩めていない
- Settings: Mac には無い GPU・ファンの面を、一覧・検索・Ctrl+K のどれにも出さない
- Settings: 調査の動かし方は API キーから調査の面へ移り、鍵の一覧に案内が残る
- Settings: 検索は項目に当たり、前の名前でも探せて、結果からその枠を開く
- Settings: 守りと費用は 1 枚で見渡せ、要対応の印はエキスパートが切でも出る（${width}px）
- Settings: 何も使っていないとき、守りと費用に要対応は出ない

### frontend/e2e/settings-work-placement.spec.ts

目的: 目的: 設定の「仕事の配り方」で、仕事の種類ごとに動かす場所（自動・この機械・別の機械）を選べ、選べない機械は理由が読め、 今頼むとどこへ行くかが 1 行で分かり、保存に失敗したら前の設定のまま理由が出ること。許可が無い・待っている・取り消された機械は、 その行と「選べません」の横から、頼む面をその場で開けること。前の設定「チャットの主の機械」が残る人には、何に効くかと外す所が出ること。AI の作業ごとの割り当てと、ほかの機械の Add-on を借りる手順がここから開き、同じ値を変える部品がほかの画面に無いこと。 評価: API（/placement・/models/usage-placement・/addon-borrow）を差し替えた状態を実画面で見る。1280px と 320px で横にはみ出さず、押す所は 44px（PC は 34px）以上。 対象: route:/settings/placement, file:frontend/src/features/settings/WorkPlacementSettings.tsx, file:frontend/src/features/settings/UsagePlacementSettings.tsx, file:frontend/src/features/addons/BorrowedAddons.tsx 根拠: 2026-12-28 利用者「自動で分散する方法と、手動で設定できる方法を持って」。約束は docs/distributed-work.md の 1 節 */

- 機械が 1 台で使えない仕事があるとき、理由は 1 度だけ出て、名前も重ならない
- 機械の様子と、今頼むとどこへ行くかが読め、選べない機械は理由つきで選べない
- 場所・台数・起こすかを選ぶとその場で保存し、断られたら前の設定のまま理由が出る
- AI の作業ごとの割り当てと、借りる手順はここから開き、ほかの画面には値と行き先だけがある
- 待っている・取り消された機械は、行に様子とボタンが出て、許可されるとひとりでに変わる
- 前の「チャットの主の機械」が残る人には、何に効くかが出て、その場で外せる
- 仕事の配り方: 別の機械が無いときは、つなぐ所への案内が出る。エキスパートでは CPU と道具の版も出る

### frontend/e2e/skill-assets.spec.ts

目的: 目的: 設定 →「スキル」の Papercraft の部品行（three.js）の「更新を確かめる」→ 差分 → 許可 → 入れ替え、前の版へ戻す、 台本（capture.py）が箱で動かないときの表示を守る（段 5）。 - 押したときだけ問い合わせる。差分（版・大きさ・変わった行）と検査の判定が出て、許可を押すまで入れ替わらない。 要確認は「確かめました」を付けるまで許可できない。不合格は許可できない。sha256 はエキスパートだけ。 - 確かめ済みの版と違う版には注意が出る。前の版へ戻せる。 - capture.py が使えない担い手では「この担い手では capture.py は使えません」が出る。 - 320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 設計書 docs/design-skill-system.md 7.3・段 5 ／ 利用者の決定 2026-12-02（three.js は版固定・更新ボタンで更新）／ AGENTS.md の UI の決まり。 API は page.route で差し替える（npm へは出ない）。撮影: E2E_SHOT_DIR。

- skill assets: update shows diff, approve swaps, rollback and capture note (${label}, ${scheme})
- skill assets: a risky update needs acknowledgement and a failed one cannot be approved (${label}, ${scheme})

### frontend/e2e/skill-grants.spec.ts

目的: 目的: 設定 →「スキル」の「渡す範囲」（許可した担い手・台本も渡すか）を、導入したあとでも編集できることを守る。 - 一覧の行に「渡す先」の要約が出る。「渡す範囲」を開くと担い手のチェックと「台本も渡す」が出て、保存で POST /skills/{id}/grants へ送る。 - 不合格の検査結果のスキルは「台本も渡す」を選べない。未導入には出さない。 - 320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 設計書 docs/design-skill-system.md 6.3・7.2・12 章 2（要確認の既定は指示文と資料だけ）・段 4。API は page.route で差し替える。撮影: E2E_SHOT_DIR。

- skill grants: edit scope and scripts (${label}, ${scheme})

### frontend/e2e/skill-scan-report.spec.ts

目的: 目的: 設定 →「推奨スキル」の検査結果の画面を守る。判定の札・できること・所見（ファイルと行）・中身・出どころ・許可（範囲と台本）・ 要確認の「確かめた」・不合格のときだけ出る「精密検査」ボタン（担い手の選択と送る前の確認）・NG 確定では押せない・ 細かい結果はエキスパートだけ・320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 設計書 docs/design-skill-system.md 7.2・8.6（利用者の決定 2026-12-02）／AGENTS.md の UI の決まり（エキスパートで開く）。 API は page.route で差し替える（本物の LLM・箱・定額の CLI は動かさない）。撮影: E2E_SHOT_DIR。

- skill scan report: rejected, deep check and grants (${label}, ${scheme})
- skill scan report: needs review, acknowledge and expert (${label}, ${scheme})

### frontend/e2e/skill-sources.spec.ts

目的: 目的: 設定 →「スキル」の「追加」（GitHub の URL・ライブラリ・手元のフォルダ）と「更新を確かめる」・更新の差分の画面を守る。 - URL を調べる → 中のスキルの一覧（commit に固定した表示）→ 取り込む（commit・パスを送る）→ 検査結果の画面が自動で開く。 - ライブラリは既定 2 つ・名前で絞れる・足し引きと読み直しはエキスパートだけ。手元のフォルダは確かめてから取り込む。 - 「更新を確かめる」は押したときだけ問い合わせる。更新ありの行に「更新を検査」が出て、検査結果の画面の先頭に差分 （足した・消した・変わった行）と「差分の中」の所見が出る。前の版へ戻すはエキスパートだけ。 - 320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 設計書 docs/design-skill-system.md 7.1・7.3・段 3 ／ AGENTS.md の UI の決まり（エキスパートで開く）。 API は page.route で差し替える（GitHub へは出ない）。撮影: E2E_SHOT_DIR。

- skill sources: add from URL, library and folder (${label}, ${scheme})
- skill sources: check updates, diff and rollback is expert-only (${label}, ${scheme})

### frontend/e2e/skill-watch.spec.ts

目的: 目的: 動いている間の守り（スキル段 7）の画面を守る。 - 診断の「スキル」欄に、未読の検知（許可していない宛先・関所の断り）が 1 行ずつ出て、「既読にする」で POST /skills/watch/ack が送られる。 - ホームの「開く」（/diagnostics#skills）で来ると、この欄まで動き、「すべて既読にする」で key: null が送られる（2026-12-26 利用者「要対応が出ており、消せない」）。 - 設定 →「スキル」の「外のスキルを全部止める」は確認ダイアログを通ってから POST /skills/kill-switch（on・confirm）を送る。止めたあとは「止めるのをやめる」が出る。 - 320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 設計書 docs/design-skill-system.md 9 章・11 章 段 7、利用者の要望「おかしな動きをするスキルはチェックできるようにして」。API は page.route で差し替える。撮影: E2E_SHOT_DIR。

- skill watch: signals and ack (${label}, ${scheme})
- skill kill switch: confirm then stop (${label}, ${scheme})

### frontend/e2e/sly-radiance.spec.ts

目的: 目的: Models の「モデル登録」に Sly-Radiance が出て、目録から取得（共通の取得 Job）→ 取得したフォルダが 共通設定のフォームへ入る、フォルダの中身（safetensors の数・量子化）が見えて量子化の切り替えを提案する、 登録の本文が API の形（同時に答える数 1〜8・先読み・prefill chunk・追加の環境変数）で送られる、ことを守る。 320px と 1280px で横にあふれない。API はすべてモック。 根拠: 2026-11-27 利用者「Sly-Radiance を Radiance と同様のメニュー・導入方法で、目録からの取得・フォルダ選択・並列の設定も」。 AGENTS.md「不具合・診断・テストの決まり」（目的と根拠）。 更新: Nexarch #24。旧「Sly-Radiance目録のモデル／同時実行数／量子化／先読みのフォルダ／詳しい設定」は 共通 UI では「目録から取得」の行と共通フィールド（エキスパート）に置き換わったので、その導線へ追随した。 旧 /models/sly-radiance/catalog は削除済み（#13）。共通 /models/catalog をモックする。 更新: レビュー #25 / 2026-11-28。目録の見出しを「目録から取得」へ固定し、Sly の prefix cache は 常時オンの決まり（切る選択肢を出さない）を画面と保存本文の両方で明示的に確かめる。 */

- Sly-Radiance の登録: 目録から取得してフォルダを入れ、設定を送る（${width}px）
- Sly-Radiance は Radiance のカードの中のスイッチ（320px）
- Sly-Radiance の個別設定を保存できる（表示用の項目を送らない）

### frontend/e2e/speech-engines.spec.ts

目的: Models の「TTS / ASR」タブと、設定の機能追加の「音声（TTS / ASR）」。 目的: ASR と TTS が 1 つのタブに並び、使うエンジンを選べ、320px でも横にはみ出さないこと。 Supertonic 3 が導入済みなら、試し聞きで本物の WAV が返ること。 根拠: 2026-11-19 利用者「TTS と ASR は同じ項目として追加。各 TTS / ASR の利用するエンジンを選択できるように」。 */

- TTS / ASR tab lists engines and switches them at ${width}px (${theme})
- Supertonic 3 is offered under 音声 in the feature list
- CPU rerankers are installed and chosen in Models > Embed / Reranker
- irodori-cpu offers cast, WAV, and private mic choices at iPhone width
- Mac では CPU の ruri と BGE の導入を追跡し、AMD 用や Qwen3 は出さない

### frontend/e2e/strata-catalog.spec.ts

目的: Strata のモデル登録画面が backend の目録 API（GET /api/v1/models/strata/catalog）から 全系列・全量子化を読み、1280px と 320px の両方で崩れずに選べることを確かめる。 量子化の選択肢には id に加えてダウンロード目安・メモリ目安・「載る／ぎりぎり／載らない／不明」が出る。 手作業が要る orca は選べない案内表示になり、Inkling では 0.2.22 の思考欄が残る。 目録の取得失敗時は alert を出して保存ボタンを無効にする。 根拠: 2026-11-26 の指示書 M1（目録を backend の 1 か所に置き、画面は API から読む。Strata 0.2.22 の 全系列・全量子化を登録画面に出す）。AGENTS.md「不具合・診断・テストの決まり」（目的と根拠を書いてから足す） と UI ルール（320px・ダーク/ライト・等幅数字・日本語）。 API は page.route でモックし、外部（HF・npm・GitHub）へ取りに行かない。 #24 更新: 共通 UI では詳細な系列・量子化の選択はエキスパートの「従来の登録」に置かれた （不要な表示は隠す決まり）。導線を「モデル登録 → Strata → 従来の登録」へ更新した。 レビュー #25 / 2026-11-28 更新: 目録見出し「目録から取得」への統一とエキスパート導線の確認を受け、 共通 UI の回帰（models-runtime-common.spec.ts）と重複しないよう、従来の登録の目録データだけを確かめる。

- Strata catalog shows all families and quantizations at ${width}px
- Strata catalog failure shows an alert and disables save at 1280px

### frontend/e2e/strata-memory-settings.spec.ts

目的: 目的: Strata のメモリ計画（KV の常駐トークン／RAM の残し量／同時実行数／コンテキスト）を 共通 RuntimeSettings から保存でき、エキスパートの欄として現れること。 320px / 1280px で横にはみ出さないこと。Inkling では Qwen 専用のメモリ欄を出さず、 思考と先読みの選択肢だけを保存すること。 根拠: Strata の KV 確保量が分かりにくいという利用者の指摘と、Nexarch #12 の共通設定化。 レビュー #25 / 2026-11-28 の要修正（旧 「従来の設定画面（すべての引数）」 は削除済み）。 旧個別パネルの <details><summary> と専用ラベル（StrataKVのVRAM保持長など）を 期待していたため、capability に基づく共通 UI（②コンテキスト / ③同時に処理する数 / ④速さの調整 / ⑥エキスパート）へ追随した。API は page.route で模擬し、実取得はしない。 */

- Strata memory planning and settings at ${width}px
- Strata settings offer Inkling 2 Mini with thinking and without Qwen-only memory settings

### frontend/e2e/strata-muse-registration.spec.ts

目的: 目的: 目録から Muse Glimmer を登録する画面で、(1) KV がその系列の既定（auto）になり int8 で保存しないこと、 (2) 画像の部品（約 2.1GB）を取りに行くことと、「使わない」で減ることが読めること。 Splash の行に「次に使うと起動します」が出ること。320px と 1280px で横にはみ出さないこと。 根拠: 2026-12-23 の評価。KV が int8 と出る・画像の部品の取得が画面から分からない・止めた Splash が要求で起動することが分からない。 設定の形（capabilities）は本物の backend から読み、目録と保存先だけを模擬する。取得も起動もしない。 */

- Muse の登録と Splash の行 (${width}px)

### frontend/e2e/subagent-child-steps.spec.ts

目的: 目的: 子エージェント（Task・reviewer）の動きが、Task の行の下に入れ子で出ること。普段は最新 3 行と「ほか N 件」・ 子の文章 2 行・todo の件数。押すと全部開く。320px でも横にあふれず、押せる所は 44px 以上。 根拠: 2026-12-20 利用者「なんで AI アシスタントのレビュー状況が出ないの？ 出せるんであれば出して」。 目的（種類の色と印）: 子の役ごとに、種類の札（印 + 短い言葉・色は 1 か所の表 workKinds）が付き、状態の言葉（動作中・完了・失敗）が 色だけに頼らず出ること。子の中の操作の行に、種類（読む・探す・コマンド・書く）の印が付くこと。知らない役は名前のまま出ること。 畳まれた段の見出しにも、中にいる子の役の札が出ること。 評価: data-work-kind・data-subagent-state・data-work-op の値と札の言葉。320px で横にあふれない。 対象: file:frontend/src/features/workflows/workKinds.tsx, file:frontend/src/features/workflows/OpenCodeActivity.tsx 根拠: 2026-12-20 利用者「この作業や Nexarch の種類別にアクセント色を変えたり、マークを付けたりして、管理者が分かりやすくして」「子の作業ね」。

- subagent steps nested under the Task row open and close (${width}px)
- each subagent role gets its kind chip and state word (${width}px)

### frontend/e2e/system-sensors.spec.ts

目的: 目的: 温度とファンの回転数が、その機械の値で Home と System に出ること。読めない項目を「N/A」や嘘の理由で並べないこと。 - Mac: CPU・GPU の温度とファンが出る。前の「この Mac では読めません（管理者の権限が要るため）」は出ない。 - Linux: System の温度は今までどおり出る。Mac 用のファンの行と「一番熱い所」の説明は出ない。 対象: file:frontend/src/features/system/SystemBoard.tsx, file:frontend/src/pages/System.tsx, file:frontend/src/features/home/SystemCard.tsx 根拠: 2026-12-27 利用者「MACの温度取得と、MACのファン速度とか見れないか？」「Linux側の取得を壊さないようにMACだとMAC用の適切な値に修正して」。 値は検証用インスタンスの実物（ファンの無い Mac では、ファンの行が無いことを確かめる）。

- 温度とファン: Home と System に、その機械の値が出る（${label}）

### frontend/e2e/terminal-attachment.spec.ts

目的: 目的: ターミナルの画像ボタンが、→ と ^C の間に並び、保存先のパスを挿入する。 評価: 画像ボタンが指定の位置にあり、隠し input は画像だけを受け、選ぶと保存されたパスが挿入される（自分 で作ったセッションで試し、最後に片付ける）。 対象: feature:terminal, route:ui-terminal-ws

- the image button sits between → and ^C and inserts the stored path

### frontend/e2e/terminal-automation.spec.ts

目的: 目的: ターミナルの自動化（スニペットのレビュー・切り離し実行・永続スケジュール・セッションごとの入口）が使える 。 評価: スニペットの作成・レビュー・切り離した実行・スケジュールの永続が API に残り、モバイル幅でも収まる。 編集欄とヘルプはライト・ダークで文字と背景が区別できる。 対象: feature:terminal, api:GET /api/v1/terminal-automation/snippets

- snippet review, detached run, durable schedule, and per-session entry stay usable

### frontend/e2e/terminal-copy.spec.ts

目的: 目的: ターミナルの文字を選んでコピーできる（PC のダブルクリック＋Ctrl+C・携帯の選択コピー）。 評価: 選択中は ^C を送らずコピーされる。「選択・コピー」で全画面の選択画面が開き、選んだ部分が写せて、はみ 出さず閉じられる（各幅）。 対象: feature:terminal, route:ui-terminal-ws

- terminal text can be selected and copied (${width}px)

### frontend/e2e/terminal-ime.spec.ts

目的: 目的: ターミナルのモバイルでの入力（IME・貼り付け・補助キー）と画面の寸法・スクロールが、キーボードや再接続 でも崩れない。 評価: HTTP（crypto.randomUUID 無し）でも開く。初回の接続は 1 つの安定した枠を出す。閉 じるボタンは 44px。貼り付け・上スワイプでコピー・補助キーでキーボードを開かない。tmux の履歴を 指でなぞれる。リサイズ後も入力行が見える。打鍵の反映と削除が詰まらない。大きな履歴の再接続で途中のスクロ ールを見せない。履歴バーで移動できる。 対象: feature:terminal, route:ui-terminal-ws

- production terminal answers DECRQM during history replay
- mounts over HTTP when crypto.randomUUID is unavailable
- initial terminal connection reveals one stable frame without viewport racing
- shows the close action at the right edge with a 44px touch target
- pastes directly, swipes up to Copy, and helper keys keep the keyboard closed
- swipes the live terminal body through real tmux scrollback
- keeps the active input line above the resized mobile viewport
- echoes and deletes mobile keystrokes without per-key rendering stalls
- reconnects a large existing tmux history without revealing intermediate scroll frames
- jumps and drags with the overlay history bar without opening terminal input
- delivers 100KB, 300KB and UTF-8 paste without loss
- coalesces keyboard geometry event bursts
- keyboard open and close ten times keeps one websocket and no history replay
- reconnect resumes only missing journal output without resetting scrollback
- journal range miss falls back to one bounded reset
- full page reload creates a new client and performs initial replay
- server reload keeps replay hidden and stable after the final frame
- session switch never mixes the previous terminal history
- keeps cell geometry locked while the shell follows the keyboard during composition
- holds FIFO input until matching ACK and local resize commit
- requeues pending resize input on connection generation reset
- does not create a resize barrier for position-only or unchanged geometry
- keeps one placeholder in matching buffer and DOM rows
- keeps terminal screen above the single-line helper bar
- keeps writes and controller resources bounded across ten keyboard cycles
- optional ten-minute IME and remount soak
- desktop copy and remount keep one terminal instance

### frontend/e2e/terminal-input.spec.ts

目的: 目的: ターミナルの入力の送信（大きな貼り付け・再接続・貼り付けの規則）が、欠落や重複なく動く。 評価: 300KB の UTF-8 の貼り付けを制限なしで保ち ACK を返す。再接続で未 ACK の同じ連番を 再送し、古い ACK を無視する。貼り付けは xterm の改行と bracketed paste の意 味に合わせる。 対象: feature:terminal, route:ui-terminal-ws, file:frontend/src/features/terminal

- keeps and ACKs a 300KB UTF-8 paste without queue limits
- reconnect resends the same unACKed sequence and ignores stale ACK
- matches xterm newline and bracketed paste semantics

### frontend/e2e/terminal-scrollback.spec.ts

目的: 目的: 通常のターミナルが、再読み込み後も長い履歴（scrollback）を保ち、最古の行まで届く。 評価: 新しいページが tmux の capture-pane から履歴を取得し、スクロールバーのドラッグで最古 の行まで届く（各幅）。 対象: feature:terminal, route:ui-terminal-ws

- normal terminal retains long scrollback after reload (${width}px)

### frontend/e2e/terminal-session-overview.spec.ts

目的: 目的: ターミナルのセッション一覧の各カードが、前面のプログラム・ディレクトリ・生きた状態を示し、幅に収まる。 評価: カードにディレクトリ（~）・オートメーション設定・セッション削除（確認ダイアログ）が出て、余計なメニュー が無い。 対象: feature:terminal, route:ui-terminal-ws

- Terminal overview identifies the foreground program, directory, and live state

### frontend/e2e/terminal-v2-lab.spec.ts

目的: 目的: ターミナル v2 の実験（?terminalLab=v2）が、そのタブだけで有効で、通常の入出力・切替が 動く。 評価: v2-lab のエンジンはそのタブだけ。Live 表示が出てセッションを切り替えられ、入力した印が表示に 出る。 対象: feature:terminal, route:ui-terminal-ws

- uses V2 only for this tab

### frontend/e2e/test-ledger.spec.ts

目的: 目的: 診断の「試験（台帳）」欄が台帳の新しい失敗・期限切れの隔離・3 日動かない失敗を出し、失敗を押すとログの本文が出ること。 ホームの要対応へ同じ失敗が出て、設定 → 表示と操作の「試験の失敗をホームに出す」を切ると消え、入にすると戻ること。 根拠: 2026-12-01 テスト管理ハーネス T2。失敗を放置させない（docs/design-test-harness.md 2.3）。 見本の台帳は ./deck.sh e2e が spec 名に test-ledger を含むときだけ入れる（devdata.seed_test_ledger）。

- diagnostics test ledger and home notices follow the setting (${width}px)

### frontend/e2e/totp-policy.spec.ts

目的: 「二要素認証を必須にする」方針は設定ファイル（security.totp_requirement）だけで決まる。共通の検証用インスタンスは 既定（任意）で動くので、この spec は方針を有効にした使い捨てのインスタンスを自分で起こす（support/isolatedServer.ts）。

- required TOTP policy confines navigation until enrollment

### frontend/e2e/update-history.spec.ts

目的: 目的: 本体の自動更新が動いたことに気づけること。何から何へ更新するのかを Release の名前で出すこと。 - 設定 → 更新とバックアップに履歴（時刻・自動/手動・版・成否）、自動の予定に待っている理由が出る - 自動で更新した後、次に画面を開いたら一度だけ知らせ、もう一度開いても出さない 320px でも横にはみ出さない。 - 最後に確かめた時刻と結果を出し、この起動では動かないときは理由を出す（2026-12-26 Mac は「入」のまま動いていなかった） 根拠: 2026-11-20 利用者「自動更新が動いていない気がする。気づいてないだけ？」。実際は自動 38 回動いていたが、 通知先が無く画面にも出ないので気づけなかった。API は模擬する。

- update history and one-time auto update notice (${width}px)

### frontend/e2e/ux-swipe-and-metrics-gap.spec.ts

目的: 目的: - 携帯幅で、左から右へのフリックでメニューが開き、右から左で閉じる。設定 → 操作性で切ると働かない。 縦のスクロール・横にスクロールできる所（設定のカテゴリの並び）で始めた指では開かない。 - 題名を押すと本文の先頭へ戻る。 - ホームのグラフ: 受け取りが途切れたら（画面を閉じていた間）、サーバーの履歴を読み直して埋める。 v0.98 の後: 真ん中からゆっくり引いても指に付いて開く。左右の端の指は iPhone の「戻る」「進む」にさせない。 根拠: 2026-11-20 利用者「左から右へフリックでメニューを出し、右から左で閉じたい。オンオフは設定で」 v0.98 の後「Claude は真ん中から右へ引いても出る。いまは左端からだと戻る、右端からだと進むになる」 「ブラウザを閉じてまた開くと、閉じていた間のグラフが更新されない」。

- flick opens and closes the menu, and can be turned off
- tapping the title scrolls back to the top
- home graph reloads server history after the stream was interrupted

### frontend/e2e/vram-margin.spec.ts

目的: 目的: Models の共通の VRAM マージンが、エキスパートの画面から保存され、再読み込みしても残る。 評価: runtime-policy に 3.25 GiB が保存され、画面の欄にも 3.25 が残る。エラーが 無い（各幅）。 対象: feature:models, api:PUT /api/v1/models/runtime-policy

- common VRAM margin persists at ${width}px

### frontend/e2e/web-crawl.spec.ts

目的: Web から集める（サイトの巡回）: Knowledge › 入れる ›「Web から集める」。2026-12-26 の刷新で、折りたたみの奥から「入れる」の画面へ出した。 根拠: docs/PLAN-knowledge-patent-refresh.md §4（API の約束）、docs/design-knowledge-ux.md §7、AGENTS.md の UI ルール（不要な表示は隠しエキスパートで開く・ 破壊的な操作だけ確認）。通信を伴うので API は page.route で差し替える（検証用インスタンスから外のサイトへは出ない）。 対象: feature:web-collector, api:GET /api/v1/web-collector/check, PUT /api/v1/web-collector/sites/{host}, POST /api/v1/web-collector/crawls ほか */

- 巡回: 始める・止める・続きから、既定とエキスパート（${width}px ${scheme}）
- 巡回: 断っているサイトは既定で始められず、確認してから設定を変える
- 巡回: 設定を管理できない人には、変えられないと示す
- 巡回: 始めるときに断られたら、その場で設定を変える道を出す
- 巡回: 行の違い・取れなかった理由・くり返し・Knowledge に入れる
- 入れる: URL を 1 つ入れるときも、断っているサイトは同じ道へ案内する

### frontend/e2e/web-push.spec.ts

目的: 目的: - 設定 → 通知 の「この端末で受け取る」で、ブラウザの購読をサーバーへ登録し、一覧に端末が出る。止めると消える。 - Service Worker が push を受けたら通知を出し、押したら中の url（実行結果など）を開く。 push service は外にあるので、購読は差し替え、push は Chromium の DevTools から直接 Service Worker へ届ける。 - push を受けたら、番号を添えて「受け取った」をサーバーへ返す（2026-11-21「届いていない気がする」）。 根拠: 2026-11-21 利用者の依頼（通知の片方向を塞ぐ）。本番は通知先が 0 件で、何も届いていなかった。

- subscribes this device, shows it, and the service worker shows pushed notifications
- opening a notification link selects the run in Project Lab

### frontend/e2e/web-reading.spec.ts

目的: 目的: 設定 › AI › 調査に「機械での読み取りを断っているサイトも読む」（既定は切）があり、管理者だけが変えられること。設定の検索からも見つかること。 ファイル画面の「URL から保存」で、いま開いているフォルダへ保存でき、進み・中止・断られた理由が見えること。すぐ終わった保存でも一覧が読み直され、再起動で途切れた物は黙って消えないこと。320px・1280px とも横にはみ出さない。 根拠: 2026-12-26 利用者「Webを読み取る機能も導入し、pdfなどのダウンロード機能も。禁止されているところでは規定OFFとして設定を変えられるようにして。」 API は page.route で模擬する（外のサイトへは何も取りに行かない。本物の API は backend/tests/test_web_robots_setting.py・test_url_save.py）。 対象: feature:web-egress, feature:files, api:PUT /api/v1/web-collector/settings, api:POST /api/v1/files/url-saves

- 設定: 断っているサイトも読むかを変えられる（${width}px）
- ファイル: URL から保存（${width}px）
- 設定: 管理できない人には見えるだけで、変えられない。設定の検索から開ける
- ファイル: すぐ終わった保存・順番待ち・途切れた保存（${width}px）

### frontend/e2e/work-uses.spec.ts

目的: 目的: 機械へ配ったコマンドが、ワークフロー・会話・ホームのどこで見ても、動かしている機械の名前と「終わった数 / 全部の数」で読め、 ワークフローの部品では動かす機械を選べて、選べない機械は理由が読めること。 評価: API（/placement・会話・/jobs・/home/summary）を差し替えた状態を実画面で見る。ワークフローの保存は本物へ書いて読み返す。1280px と 320px で横にはみ出さない。 対象: file:frontend/src/features/workflows/WorkflowEditor.tsx, file:frontend/src/features/workflows/OpenCodeActivity.tsx, file:frontend/src/features/home/ActivityCard.tsx 根拠: docs/distributed-work.md「入口」「会話・管制室・Jobs には、今と同じ Job として出る（機械の名前と、終わった数/全部の数）」 */

- ワークフローの部品で、コマンドと動かす機械を決めて保存できる
- 会話の札に、動いている間も終わった後も、機械と数が出る
- ホームで、頼まれて動いている物と、借りた拡張機能の機械・切断が分かる
- ホームの「動いているもの」に、機械と数と進みが出る

### frontend/e2e/workflow-business-event.spec.ts

目的: 目的: 業務イベントを永続的に発行し、受け取る側が型つきの payload を受けられる（エディタの設定を含む） 。 評価: トリガーにイベント名の欄（ルールの絞りは無い）、発行側にイベント名と payload の欄がある。公開し たフローの実行で受け手の文脈に payload の値が届く（デスクトップ・320px）。 対象: feature:workflows, route:ui-api-workflows

- publishes a durable workflow event and receives its typed payload at desktop and 320px

### frontend/e2e/workflow-control-nodes.spec.ts

目的: 目的: ワークフローの制御ノード（分岐の合流・型つきの人の承認・永続の遅延・try・システムトリガー）が、モバイ ル幅で編集・実行できる。 評価: 分岐を合流し、人の承認を 画面で承認して成功する。遅延・try の分岐・システムトリガーを 320px で編集できる。 対象: feature:workflows

- merges branches and resumes a typed human approval at mobile width
- edits durable delay, try branches, and a system trigger at 320px

### frontend/e2e/workflow-data-nodes.spec.ts

目的: 目的: 決定的なデータノード（テンプレート整形・配列フィルター・集計）が実行でき、モバイルのライブラリに出る。 評価: テストの実行が通り、ライブラリに 3 つのノードが出て、横にはみ出さない。 対象: feature:workflows, api:POST /api/v1/workflows/{workflow_id}/nodes/{node_id}/test

- deterministic data nodes execute and appear in the mobile library

### frontend/e2e/workflow-durable-cache.spec.ts

目的: 目的: 永続キャッシュのノードが、公開した実行で共有され、モバイルで設定できる。 評価: キャッシュの操作・namespace・key の欄に設定が入り、公開ランナーの実行で値が共有され、実行時 エラーが無い。 対象: feature:workflows

- durable cache is shared by published runs and configurable on mobile

### frontend/e2e/workflow-durable-pause.spec.ts

目的: 目的: 公開ランナーで、永続の承認の編集と再開・型つきの人の入力フォームの送信ができる。 評価: 「入力が必要です」の表示、必須が揃うまで送信不可、揃うと可。承認は編集して再開でき、結果が表示される。 対象: feature:workflows

- public runner edits and resumes a durable approval on mobile
- public runner submits a durable typed human form

### frontend/e2e/workflow-durable-queue.spec.ts

目的: 目的: 永続キューのノードが、公開した実行をまたいで残り、モバイルで使える。 評価: キューの操作（dequeue など）とキュー名を設定でき、公開ランナーの実行後も保たれ、実行時エラーが無 い。 対象: feature:workflows

- durable queue survives published runs and remains usable on mobile

### frontend/e2e/workflow-durable-state.spec.ts

目的: 目的: 永続の型つき状態のノードが、公開した実行で共有され、モバイルで設定できる。 評価: 状態の操作（increment）・namespace・key・差分の欄に設定が入り、公開した実行で状態が 共有される。 対象: feature:workflows

- durable typed state is shared by published runs and configurable on mobile

### frontend/e2e/workflow-event-stream.spec.ts

目的: 目的: 実行デバッガが永続のイベントの流れを追い、モバイルとデスクトップで収まる。 評価: 実行の成功が表示され、パネルが画面幅に収まる。実行時エラーが無い。 対象: feature:workflows, api:GET /api/v1/workflow-executions/{execution_id}

- Execution Debugger follows the durable event stream at mobile and desktop widths

### frontend/e2e/workflow-guided-config.spec.ts

目的: 目的: ノードの設定で推奨値を使え、上流の型つき変数をカーソル位置へ挿入できる（モバイル）。 評価: 「推奨:」が表示され、変数の挿入がカーソルの位置に入る。設定の面とボタンは配色が背景と区別できる。 対象: feature:workflows

- uses recommended settings and inserts a typed upstream variable at the cursor on mobile

### frontend/e2e/workflow-intelligence.spec.ts

目的: 目的: ワークフローの AI 支援で、診断・プレビュー・選択した修正案の適用ができる（320px・1280px） 。 評価: 修正案に操作差分の確認が出て、選んだ案を適用すると「適用しました」が出て Baseline テストが準備 される。モバイルで収まる。 対象: feature:workflows, route:ui-api-workflows

- diagnoses, previews and selectively applies a workflow patch at 320 and 1280px

### frontend/e2e/workflow-large-flow.spec.ts

目的: 目的: 大きなフロー（100・500 ノード）の編集が、グループ化・検索・整列・取り消し・自動保存・競合の回復が でき、重くならない。 評価: 100 ノードをグループ化・検索・整列・取り消し・自動保存できる。500 ノードは全部を描かず移動できる 。別の編集者が先に保存したら自動保存を止めて回復を示す。 対象: feature:workflows

- groups, searches, lays out, undoes, and autosaves a 100-node flow
- opens and navigates a 500-node definition without rendering the full canvas
- stops autosave and offers recovery when another editor wins

### frontend/e2e/workflow-llm-skills.spec.ts

目的: 目的: Workflow の LLM ノードの設定「スキル」で、許可の範囲に Workflow があるスキルだけが選べ、選んだ id が設定に入ることを守る。 - 範囲に Workflow が無い・無効のスキルは出ない。選ぶと config.skills に id の配列が入る（保存は PUT /workflows/{id}）。 - 320px と 1280px・ライトとダークで横にはみ出さない。 根拠: 設計書 docs/design-skill-system.md 6.3（Workflow の LLM ノードは選んだスキルの本文だけを差し込む）・段 6。 スキルの一覧 API は page.route で差し替える。撮影: E2E_SHOT_DIR。

- workflow llm node: pick skills (${label}, ${scheme})

### frontend/e2e/workflow-preview.spec.ts

目的: 目的: 実行の入口（実行シート）で、公開できない理由を具体的に示し、トリガーの入力・安全なプレビュー・結果・過去 の入力を 320px でも使える。 評価: 公開できない理由（最終出力ノードが無いなど）を 409 の一般文でなく表示し、実行は押せない。入力の統合 、固定データ・部分実行・結果の確認が使え、はみ出さない。 対象: feature:workflows, route:ui-api-workflows

- shows the exact publish blocker instead of a generic 409
- integrates trigger input, safe preview, test result, and past input at 320px
- keeps the selected node when the observation arrives late

### frontend/e2e/workflow-resilience.spec.ts

目的: 目的: 耐障害ノード（batch・永続のレート制限・サーキットブレーカー）が、デスクトップと 320px で設定 ・実行できる。 評価: レート制限の scope・モード、ブレーカーの操作の設定が入り、実行可否の確認のノードが描かれ、実行の結 果が経路づけられる。 対象: feature:workflows

- batches input and enforces durable rate and circuit control at desktop and 320px

### frontend/e2e/workflow-runner.spec.ts

目的: 目的: 公開ワークフローを、キャンバスや内部ノードを見せずに実行・承認できる（モバイルとデスクトップ）。 評価: 公開ランナーの見出しが出て、実行できる。キャンバス（react-flow）・内部のトリガー・出力ノードの 名は出ない。モバイルの公開アプリから承認できる。 対象: feature:workflows

- runs a published workflow without exposing its canvas at mobile and desktop widths
- approves a published workflow from the mobile public app

### frontend/e2e/workflow-samplebook-phase6.spec.ts

目的: 目的: サンプルブックで、動く差別化サンプルをプレビューでき、全ノードの説明が揃っている。 評価: サンプルのインストール前プレビュー（4 ノード）が出て、型つき入力が見える。ノードのカタログは各ノードに recipes と代表的なエラーを持つ。 対象: feature:workflows, api:GET /api/v1/workflows/node-catalog

- previews a runnable differentiator sample and exposes complete node docs

### frontend/e2e/workflow-subflow-map.spec.ts

目的: 目的: サブフローの map で、型つきの項目を、版を固定した公開サブフローへ流して実行できる（デスクトップ・3 20px）。 評価: map の並列数・失敗の方針（collect）・メッセージのテンプレートを設定でき、実行すると「Map結 果」に項目ごとの結果が順序つきで出る。 対象: feature:workflows

- maps typed items through one pinned published subflow at desktop and 320px

## 集計（`./deck.sh tests catalog|coverage|dupes|orphans` と同じ）

- 試験ファイル 842・試験 7818・目的の未記入 3（ラベル無しの従来の説明 191・対象を書いていない 415）
- 対象が消えた試験（統廃合の候補）: 347 件

  - `backend/tests/test_access_gate_scenes.py`: `api:GET /knowledge/access-rules`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_access_gate_scenes.py`: `api:PUT /knowledge/access-rules`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_access_gate_scenes.py`: `api:DELETE /knowledge/access-rules`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_access_gate_scenes.py`: `research_tools.knowledge_search・unified_search.Params.exclude_protected。評価: 1 件も出ず、入れていないと知らせる。ほかの資料は出る。鍵のある会話では出て、知らせは付かない。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `feature:inference-nodes`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_addon_borrowing.py`: `remote.request_permission・check_permission・use。根拠: 約束の「許可」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `registry.install・borrow・return_home・set_enabled(local)・uninstall(local)。根拠: タスク「registry.install の更新で消えないこと」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote._refused・_revoked・health。根拠: タスク「許可が取り消されたときの扱い」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.refresh_waiting・note・lacking`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `team_machines.overview`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `placement/machines._node`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `api:GET /api/v1/commander/team-machines。`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_addon_borrowing.py`: `nodes.delete → remote.purge・remote.lender。根拠: タスク「機械の登録を消したときの扱い」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `execution.invoke・remote_run.invoke。根拠: 約束の「始める」「様子」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `execution.execute_workflow_node・invoke_command・invoke_delegated・invoke_context_action。根拠: タスク「分岐を作らない」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.ready・health`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `node_wake.wake。根拠: 約束の「健康」「実行」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.ready。根拠: タスク「起こす設定が無い・起きないときは理由を出して失敗」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote._refused（nodes.is_busy_error）・health。根拠: タスク「使用中（busy）なら待たずに理由を返す」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.Link.patiently（PLAYING）・remote_run.invoke の取り消し。根拠: 代理 0.8.0 は、ゲーム中は新しい要求を断り、取り消しだけを通す。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.busy_error・Link.patiently・ready・health。根拠: 2 台の通し（2026-12-27）で、再起動の間が「使用中」と出た。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.Link.patiently`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._Watch。根拠: 約束の「途中で通信が切れても 3 分は待ち直す」。2026-12-28 の評価の指摘 6（機械の名前が無く、切れても「実行中」）。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._Run.start・_Watch.key。根拠: 約束の key。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._Run.cancel`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `jobs.cancel。根拠: 約束の「取り消しは貸す側へも伝える」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._send。根拠: 約束の `/lend/uploads`。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._load_grants（grants.load の決まり）。根拠: タスク「grant の持ち主・期限・Add-on の確かめは grants.py の決まりのまま」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._guard（nodes.is_hand）。根拠: 約束の「守る資料」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._receive_file・grants.publish。根拠: 約束の「受け取り」1・2・6。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._collect・resume_waiting。根拠: 約束の「受け取り」1・2、タスク「受け取れた物だけを貸す側へ知らせる」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._Watch.log。根拠: AGENTS.md「秘密をログに出さない」。2 台の通し（2026-12-28）で、同名の失敗が名前ごと出た。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `execution.fetch_asset・remote_run.asset・inbox。根拠: 約束の「受け取り」3。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote_run._receive・asset・_ticking`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `execution._borrowed_asset（InboxError の読み替え）。根拠: 受け取り箱（addons/inbox.py）の約束。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `execution.schema・registry.borrowed_schema・remote.catalog。根拠: 約束の「登録」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.health・health.recheck。根拠: 約束の「健康」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `remote.health・remote_run.invoke（nodes.state().last_used）。根拠: タスク「起きている機械を眠らせない」を避ける。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `addons/lending.py の _session・_chosen・overview。根拠: リーダーの指示「借りた Add-on は、貸せる一覧と GET /lend/addons から外す」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `addons/proxy.py・device_sessions.py・remote.where。根拠: タスク 5・6。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `addons/borrow_api.py。根拠: AGENTS.md「API ごとに認証と権限」。`（ファイルが無い）
  - `backend/tests/test_addon_borrowing.py`: `execution.invoke・schema・fetch_asset。根拠: タスク「この機械の Add-on の動きが今までと同じ」。`（ファイルが無い）
  - `backend/tests/test_addon_inbox.py`: `receive。 根拠: 約束の「相手が 200 で頭から返したら書き直す」。`（ファイルが無い）
  - `backend/tests/test_addon_inbox.py`: `receive。 根拠: 約束の「回数と間をあける上限つき」。`（ファイルが無い）
  - `backend/tests/test_addon_inbox.py`: `receive の名前。 根拠: 依頼の「名前はファイル名としてだけ使い、危ない文字・長さ・重なりを直す」。`（ファイルが無い）
  - `backend/tests/test_addon_inbox.py`: `receive。 根拠: 依頼の「駄目なら内蔵へ自分で切り替え」。`（ファイルが無い）
  - `backend/tests/test_aonexis_name.py`: `画面の題名・PWA の名前・設定の既定値、本番の自動更新の取得元と Release の名前、画面と API の合言葉。`（ファイルが無い）
  - `backend/tests/test_auto_update.py`: `auto_update_loop・stopped。評価: 選んだ起動だけが確かめ、動かない起動は理由を返す。`（ファイルが無い）
  - `backend/tests/test_backup_restore_scripts.py`: `feature:backup`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_backup_restore_scripts.py`: `file:scripts/lib_paths.sh。評価: 200 と、設定が無いときの文。`（ファイルが無い）
  - `backend/tests/test_chat_hand_node_models.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_chat_local.py`: `chat_local._binding_for / serving・platforms/macos.py。`（ファイルが無い）
  - `backend/tests/test_chat_space.py`: `api:/api/v1/knowledge`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_chat_space.py`: `api:/api/v1/search`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_chat_space.py`: `api:/api/v1/patents`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_chat_space.py`: `api:/api/v1/chat`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_cloud_models.py`: `file:backend/app/models_mgmt/gateway.py。評価: loopback と、この機械に割り当てられた住所の、自分の口だけ True。別の口・別の機械・利用者名つき・https・似た名前は False。`（ファイルが無い）
  - `backend/tests/test_commander_resume.py`: `commander/resume._cli_of と platforms の descendant_args（Linux は /proc、Mac は psutil）。`（ファイルが無い）
  - `backend/tests/test_commander_team_defaults.py`: `api:PUT /commander/settings/team-default-values`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_commander_team_defaults.py`: `api:GET /commander/settings/team-default-values`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_commander_team_defaults.py`: `api:PUT /commander/teams/{team_id}`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_commander_team_summary.py`: `api:GET /commander/teams`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_commander_team_summary.py`: `api:GET /commander/teams/attention`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_commander_team_t3c.py`: `api:POST /commander/teams/{team_id}/leader/resume`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_commander_teams.py`: `api:GET /commander/teams`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_companion.py`: `route:companion-device`（route の一覧に無い（消えた・改名した））
  - `backend/tests/test_companion.py`: `api:GET /api/v1/companion/device/apps/{app_id}/data/{path}`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_companion_noesis.py`: `api:GET /companion/device/news`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_companion_noesis.py`: `api:GET /companion/device/news/{article_id}/speech`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_companion_noesis.py`: `api:GET /companion/device/kgmap`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_companion_noesis.py`: `api:GET /companion/device/kgmap/neighbors`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_deep_research.py`: `local_research._best_files・_excerpt。評価: 名前に手がかりの無いファイルが先頭に来る。長いファイルは後ろにある該当の行が入り、字数の上限を超えない。`（ファイルが無い）
  - `backend/tests/test_deep_research.py`: `local_research._words・_best_files。評価: 助詞をまたぐ切れ端は数えず、語のまとまりが合うファイルが先に来る。まとまりの無い問いでも選べる。`（ファイルが無い）
  - `backend/tests/test_deep_research.py`: `local_research._kind。評価: 文書・試験・実装を場所の名前で見分ける。`（ファイルが無い）
  - `backend/tests/test_dev_sandbox.py`: `箱へ写す・つなぐ Python のファイル。評価: 写した 1 枚を、app も追加の部品も無い Python で読み込んで例外が出ない。`（ファイルが無い）
  - `backend/tests/test_dev_sandbox.py`: `file:backend/app/maintenance/sandbox.py。評価: どの thread が受け取った時点でも、/bin などがそろっている。`（ファイルが無い）
  - `backend/tests/test_feature_auto_update.py`: `feature_auto_update_loop。評価: 更新を許した起動と本番だけが、時刻の判断まで進む。`（ファイルが無い）
  - `backend/tests/test_feature_boot_restore.py`: `restore_feature_services。評価: 有効なサービスを 1 度だけ起こし、片付けを呼ばない。切ってあれば起こさない。`（ファイルが無い）
  - `backend/tests/test_feature_host_support.py`: `features/router・ops_tools.addon_update・features/cli・auto_update。根拠: 一覧から外すのは list_features だけで、ほかは KNOWN_FEATURES を見る。`（ファイルが無い）
  - `backend/tests/test_feature_host_support.py`: `registry._pip_install`（ファイルが無い）
  - `backend/tests/test_files_data_roots.py`: `ソースに書かれた data の下の置き場すべて。評価: 読み・書きとも断る。開けてよい所は下の決まった 4 つだけ （research は 2026-12-23 に外した。調べ物の鍵 keys.json がある）。`（ファイルが無い）
  - `backend/tests/test_files_data_roots.py`: `files.service・files.archives の、利用者のパスを受けて shutil / rename で中身ごと扱う関数。`（ファイルが無い）
  - `backend/tests/test_gateway_infer.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_home_notice.py`: `home_notice._collect、addons/lending・standby/peer の許可の表。`（ファイルが無い）
  - `backend/tests/test_hub_main.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_inference_nodes.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_launchd_units.py`: `指示書の読み取り、launchd の設定、実際の起動・停止・入れ替え・失敗時の諦め`（ファイルが無い）
  - `backend/tests/test_launchd_units.py`: `llama.cpp の引数と配布物の選び方。`（ファイルが無い）
  - `backend/tests/test_lent_teams.py`: `team_copy.hide。根拠: 2026-12-28 の独立した評価で、home と data の外の道が素通りしていた。`（ファイルが無い）
  - `backend/tests/test_lent_work.py`: `file:backend/app/work/lent.py file:backend/app/work/lent_router.py file:backend/app/addons/lending.py`（ファイルが無い）
  - `backend/tests/test_llama_idle_external_clients.py`: `_has_connected_clients・HostPlatform.client_pids（両 OS）。評価: つなぐ前・つないでいる間・離れた後で答えが変わる。`（ファイルが無い）
  - `backend/tests/test_llama_mac_update.py`: `POST /models/llama/install-jobs`（ファイルが無い）
  - `backend/tests/test_llm_tasks.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_mac_sandbox.py`: `外へ書けない・秘密を読めない・許した所には書ける・許した port だけへつながる・時間切れ・残った子の片付け・知らない指定の拒否。`（ファイルが無い）
  - `backend/tests/test_mac_sandbox.py`: `file:backend/app/platforms/mac_tool.py。評価: 割り当てられた番号。`（ファイルが無い）
  - `backend/tests/test_mac_sandbox.py`: `file:backend/app/platforms/seatbelt.py。評価: 箱の中で受け取った数と断られ方。箱が終わると番号の組も戻る。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `feature:chat`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_macos_ai.py`: `engine_search・platforms の search_without_searxng。評価: どれも失敗になり、DuckDuckGo へ聞かない。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `searxng.registered・_start_registered_app。評価: 登録の前は False、実体のある port の無い登録は True。 実体が消えると False になり、起動は OS に頼まず、無い場所を言って断る。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `_duck_search。評価: 202 でも結果があれば両方とも返す。無ければ両方とも失敗。200 で無いときは 0 件。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `_duck_search・Pace。評価: 断られた後の検索は、送らずに失敗になる（0 件と見せない）。休む時間が過ぎれば、また送る。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `Pace。評価: はじめは短く休む。同時に送った物の拒否は 1 回と数える。続けて断られたら長く休む。残りが短ければ、失敗にせず待つ。間が空けば、また短い休みから。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `_duck_search。評価: 広告 2 件（直の URL・リダイレクトの形）が結果に入らず、2 件を頼めば広告でない 2 件が返る。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `run_search_tool・research_intent の出典。評価: 替えたときだけ DuckDuckGo、ほかの出典は今までどおり web。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `doc_translate.target_for。評価: 宛先は自分のゲートウェイで、手元の確認を通る。手元でない名前と、確認を通らない物は断る。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `require_local_target。評価: 自分のゲートウェイ＋手元のノードのモデルだけ通る。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `pick_loaded_model。評価: 載っていれば名前、止まっていれば NoModelLoaded。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `storage.filesystem・mount_of。評価: OS の答え（書き方によらない）をそのまま使い、まだ無い場所は親で聞く。FUSE も通信先とみなす。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `MacPlatform.mount_of。評価: 本物の一時フォルダで、大文字にした書き方・リンク越しでも同じ答え。無い場所は None。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `storage_cli._service_active。評価: Mac は常駐の状態と、本体の番号で待ち受けているか（名前を変えた導入）。Linux は systemctl の答え。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `MacPlatform.login_service。評価: 登録が無い（113）は止まっている、それ以外の失敗は分からない。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `MacPlatform.login_service_run。評価: 最初から読めないときも、止めた後に読めなくなったときも失敗。読めて止まっていれば成功。`（ファイルが無い）
  - `backend/tests/test_macos_ai.py`: `judge_by_size・judge_by_total・gpu_memory_limit。評価: 32GB の Mac で 17GB は載る・40GB は載らない。Linux の判断は変わらない。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `pdfinfo・pdftoppm・pdfimages。評価: 2 ページ、長辺の指定どおりの大きさ、2 枚の絵。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `pdftotext・pdftoppm。評価: 3 ページのうち 2 ページ目だけ空で、改ページの数はページ数のまま。読めるページが無ければ失敗。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `pdfimages。評価: 3 枚のうち 2 枚目だけ無く、番号はずれない。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `pdftotext（-layout・なし）。評価: PDF の中の順がばらばら・右の段が半行ずれていても、右の段は同じ桁から始まり、-layout なしでは左の段が全部先に出る。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `pdftotext（-layout・なし）。評価: /Rotate 90・180・270 と、ページの指定なしで中身だけ横向きの表が、正立の表と同じ文字になる。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `文字の向きごとの分け方。評価: 本文の行はそのままで、横向きの文字は後ろに 1 行で出る。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `columns_kept。評価: どの行でも、その列と右の列が同じ桁から始まる。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `pdftoppm。評価: 3 ページのうち 2 ページ目だけ無い。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `pdftoppm の画素数の上限。評価: 5000 万画素以下になり、縦横の比は変わらない。普通の紙は指定の細かさのまま。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `tesseract の代わり。評価: 起動したプロセスそのものが osascript になり、止めれば残らない。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `tesseract の代わり。評価: どちらの順でも同じ日本語が出る（文字だけ・位置つきの両方）。`（ファイルが無い）
  - `backend/tests/test_macos_documents.py`: `tool_dirs・extend_path。評価: 同梱の道具は最後、Linux の PATH と環境変数は変わらない。`（ファイルが無い）
  - `backend/tests/test_macos_ops_tools.py`: `addons/ops_tools.py・diagnostics/journal.py と、その下の platforms（macos・launchd_units・launchd_web・macos_logs）・server.log_config。`（ファイルが無い）
  - `backend/tests/test_macos_ops_tools.py`: `ops_tools の restart・unit_stop・unit_start・_managed_units・_unit_state・_log_rows。`（ファイルが無い）
  - `backend/tests/test_macos_ops_tools.py`: `integrations/opencode/recovery.py の _states・_command と mac_tool の systemctl。根拠: 2026-12-28 の洗い出しで、本物では確かめていなかった。`（ファイルが無い）
  - `backend/tests/test_macos_ops_tools.py`: `launchd_web.show・logs`（ファイルが無い）
  - `backend/tests/test_macos_ops_tools.py`: `ops_tools.restart。根拠: 名前は install.sh の --name で変えられる。`（ファイルが無い）
  - `backend/tests/test_macos_ops_tools.py`: `ops_tools._loaded_unit・git_state。根拠: git は開発ツールが無いと取得を勧める窓をサーバの画面に出す。`（ファイルが無い）
  - `backend/tests/test_macos_ops_tools.py`: `MacPlatform.memory_kills・journal.oom_kills・summary・report。根拠: Mac でも journalctl -k を起動しようとし、黙って「なし」になっていた。`（ファイルが無い）
  - `backend/tests/test_macos_self_update.py`: `macos._isolated。評価: 許しの有無だけが違う 2 つの隔離の中で実際に動かし、答えが分かれる。`（ファイルが無い）
  - `backend/tests/test_macos_sensors.py`: `app/platforms/macos_smc.py`（ファイルが無い）
  - `backend/tests/test_macos_sensors.py`: `app/platforms/macos.py`（ファイルが無い）
  - `backend/tests/test_macos_sensors.py`: `app/monitoring/collector.py。`（ファイルが無い）
  - `backend/tests/test_malware_scan.py`: `route:external`（route の一覧に無い（消えた・改名した））
  - `backend/tests/test_memory_net_usage.py`: `feature:monitoring`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_memory_net_usage.py`: `file:backend/app/platforms/macos.py。評価: 量 / 総量 が割合と合い、「プログラム」の分も同じ量になる。`（ファイルが無い）
  - `backend/tests/test_metrics_history.py`: `file:backend/app/monitoring/router.py。評価: 生より前は 1 分平均が入り、重ならず、時刻の順で、どれも UTC の印を持つ。`（ファイルが無い）
  - `backend/tests/test_mlx_runtime.py`: `models_mgmt/mlx.py・mlx_serve.py・runtime_catalog.py・llm_adapters.py・gateway.py・hf.py・venv_locks の "mlx"。`（ファイルが無い）
  - `backend/tests/test_mlx_runtime.py`: `vram_gate.wait_for_room・mlx.start_bytes。評価: 実測と同じ数字で通り、重み＋計算用 1 GiB に足りなければ数字つきで断る。 機械に載るかの判断（required_bytes）は、文脈いっぱいの分を含んだまま。`（ファイルが無い）
  - `backend/tests/test_mlx_runtime.py`: `mlx._start の指示書。評価: 使い回しは入・ディスクは切・メモリーの上限つき。`（ファイルが無い）
  - `backend/tests/test_mlx_runtime.py`: `models_mgmt/mlx_serve.py。評価: 入口から読み込ませ、venv に入れた部品は動く。モデルのフォルダ（リンク越し）・transformers が 写す先・無関係なフォルダ・別の書き方・中の名前を偽った .pyc・.so は断られ、跡が残らない。`（ファイルが無い）
  - `backend/tests/test_model_node_only.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_model_share.py`: `file:backend/app/model_share/policy.py。`（ファイルが無い）
  - `backend/tests/test_model_share.py`: `resolve_file・一覧。評価: 書き方を変えたリンク・フォルダのリンク越しでも 404 で、除外に当たる行き先は一覧にも出ない。`（ファイルが無い）
  - `backend/tests/test_model_share.py`: `_walk・_walk_file。評価: どちらのリンクも出ず、同じフォルダの中のリンクと、公開のフォルダへのリンクは今までどおり出る。`（ファイルが無い）
  - `backend/tests/test_model_share.py`: `name_matches・_hidden_after。評価: folds_case の入切で当たり方が分かれ、公開へ戻すと、違う書き方の設定も外れる。`（ファイルが無い）
  - `backend/tests/test_model_share.py`: `_on_disk。評価: 区別する OS では 200 のまま。区別しない OS では本当の名前が分からないので渡さない。`（ファイルが無い）
  - `backend/tests/test_model_share.py`: `validate_root。評価: 家の Library・Files の秘密の場所・その親・違う大文字小文字の家と .ssh を断り、普通の置き場は通す。`（ファイルが無い）
  - `backend/tests/test_model_share.py`: `file:backend/app/model_share/api.py。評価: 書かれた指示書を launchd の読み替えが受け取れ、本体と同じ Python・設定で動くこと。`（ファイルが無い）
  - `backend/tests/test_news_noesis_view.py`: `api:GET /news/noesis/status`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_noesis_view.py`: `api:GET /news/noesis/today`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_noesis_view.py`: `api:GET /news/noesis/watch`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_noesis_view.py`: `api:GET /news/noesis/map`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_noesis_view.py`: `api:GET /news/noesis/items/{article_id}`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_noesis_view.py`: `api:GET /news/noesis/things/{entity_id}`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_noesis_view.py`: `api:GET /news/noesis/search`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_topic_ranking.py`: `api:GET /news/noesis/ranking`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_topic_ranking.py`: `api:GET /news/noesis/events/{event_id}`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_topic_recommend.py`: `api:GET /news/noesis/ranking`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_news_topic_recommend.py`: `api:POST /news/noesis/seen`（api の一覧に無い（消えた・改名した））
  - `backend/tests/test_nexarch_dogfood_20261205.py`: `route:agent-mcp`（route の一覧に無い（消えた・改名した））
  - `backend/tests/test_node_base_url_guard.py`: `nodes.normalize_url。根拠: 道の付いた宛先を全部断っていて、画面が案内する base_url をそのまま登録できなかった（2026-12-28）。`（ファイルが無い）
  - `backend/tests/test_node_cache.py`: `feature:inference-nodes`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_node_ops.py`: `feature:inference-nodes`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_node_pair.py`: `feature:inference-nodes`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_node_wake.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_node_wake.py`: `nodes.machine_alive・nodes.probe。根拠: 2026-12-27 の評価（起こす処理が例外で終わり、ボタンが押されなかった）。`（ファイルが無い）
  - `backend/tests/test_node_wake.py`: `egress.GuardedBackend.connect_tcp・nodes.machine_alive。根拠: 2026-12-27 の評価（最後に失敗した住所の理由だけを見ていた）。`（ファイルが無い）
  - `backend/tests/test_node_wake_homehub.py`: `feature:inference-nodes`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_opencode_feature.py`: `features.registry.follow_switch と、main・workflows.nodes・workflows.catalog の付け外し。`（ファイルが無い）
  - `backend/tests/test_opencode_oneshot.py`: `oneshot.py と provider._run_argv。`（ファイルが無い）
  - `backend/tests/test_ops_tools.py`: `ops_tools の _managed_units・_unit_state・_listening_ports・_log_rows と platforms/linux.py。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_pc_llm_from_mac.py`: `nodes.hand_models・gateway_models・model_choice.groups。根拠: 使うと起こせるのに、消えると選べない。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `nodes.hand_models。根拠: 選んでも動かない物を並べない。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router.plan_with_wake。根拠: 眠った直後の 1 分は、消えて 503 になっていた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router.plan_with_wake。根拠: 「優先」でも起こさずこの機械の LLM を読み込んでいた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `model_wait.current。根拠: 手元のモデルの段（プリフィル中）を出していた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `nodes.probe。根拠: 守る資料が、手元と思い込んだ PC の先の外部モデルへ出る。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `nodes.probe。根拠: 2 台と代理の通しで、PC の先の外部モデルが手元の物として並んだ（守る依頼の行き先に入る）。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `nodes.probe。根拠: 代理は cloud: だけを外し、auto・RunPod・ほかの機械の物が混ざる。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router._relay。根拠: 鍵のほかは何も載っておらず、相手の PC が外部モデルへ回しても止まらなかった。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `gateway._gateway_chat。根拠: 2 台が互いを登録すると、依頼が往復し続ける。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `compaction.window_for・opencode provider._model_limits・gateway.target_sees_images。根拠: 分からないと圧縮されず、溢れてから断られる。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router.destination・compaction.window_for。根拠: 広い方で決めると、PC で溢れる。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `gateway_models・node_status.models_section。根拠: ctx（代理の約束の名前）を返していなかった。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `local_llm.ensure_ready_by_base_url。根拠: コードの回のたびに OpenCode の設定のモデル（auto）を手元で起こしていた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `gateway.resolve_internal_target・usage_placement（親子）。根拠: 1 つでも漏れると、Mac の LLM が読み込まれる。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `offline.local_target・caller_tier.tier_of_target・chat_local。根拠: PC のモデルで会話するたびに、記憶の取り出しが Mac の LLM を読み込んでいた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `addon_runtime.ai._usage_of。根拠: 全部 addon に数えられ、「調査を PC で」と決めても Mac の LLM で動いていた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `chat_tools.available・node_router.tools_ready。根拠: ゲートウェイを通る会話は、道具が全部切れていた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router.dispatch・gateway.target_sees_images。根拠: 一式を PC へ向けると、書類の画像の読み取りまで読めないモデルへ行く。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `child_models.choices・commander.models・provider.offered_models・chat_server.stale。根拠: Nexarch の一覧に無く、コードでは「外部」と出ていた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `model_choice.place_hint。根拠: 全部「ローカル」と出て、PC で動くのか Mac で動くのか分からなかった。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `model_choice.place_hint。根拠: 「自動」の行き先だけを見ていて、利用者がしていない設定のせいに見えた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router._plan_placed・gateway.resolve_instance。根拠: 無い名前は、黙ってこの機械の既定のモデルになっていた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router.dispatch。根拠: 確認の間隔（30 秒）の間に眠ると、起こさず 503 になっていた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `node_router._plan_placed（asked）・gateway.resolve_internal_target。根拠: 読み替えた名前が「名指し」に見えて割り当てを飛び越え、推論 PC ではない機械で動いた。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `model_choice.conversation_model・resolve_code_model・provider のモデルの一覧。根拠: 既定の「自動」で送り、転送先が無いと 404 で失敗した（1 回だけの実行は通る）。`（ファイルが無い）
  - `backend/tests/test_pc_llm_from_mac.py`: `runtime_provider._stream_lines・node_router._error_chunk。根拠: 中断の印を読み飛ばし、途中までの返事が「完了」になっていた。`（ファイルが無い）
  - `backend/tests/test_platform_owners.py`: `platforms/linux.py・platforms/macos.py。評価: 自分で口を開け、子を起こして聞く。systemd と launchd の答えだけ差し替える。`（ファイルが無い）
  - `backend/tests/test_platform_tools.py`: `platforms の tool_dirs・extend_path・install_command と、/terminals・/remote-desktop の案内の値。`（ファイルが無い）
  - `backend/tests/test_platform_tools.py`: `file:backend/app/platforms/macos.py（extend_path）`（ファイルが無い）
  - `backend/tests/test_platforms.py`: `LinuxPlatform.web_active / reload_web。根拠: 2026-12-28、実機の試験で検証用の本体が本番の本体を再起動した。`（ファイルが無い）
  - `backend/tests/test_platforms.py`: `platforms.base.processes と、それを使う所。評価: 自分の子の 1 つだけ、引数と名前で SystemError にして、もう 1 つの子と自分が出る。`（ファイルが無い）
  - `backend/tests/test_python311_syntax.py`: `backend/app・backend/tests・scripts の .py 全部。下限は backend/pyproject.toml の requires-python。`（ファイルが無い）
  - `backend/tests/test_radiance_vram_gate.py`: `container_runtime.ensure_ready。評価: False が返り、止める命令は 0 回、起動は 1 回。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams.start・tool・watch_loop。根拠: docs/remote-teams.md の「借りる側の動き」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `team_machines.overview・remote_teams.view。根拠: 約束の「起こす → 送る → 頼む」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams._ask。根拠: 約束の「同じ key は同じチームを返す」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams.watch_loop。根拠: 約束の 7・8。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams._prepare・_begin。根拠: 約束の 7。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams._back_to_draft・team_bundle.check_contents。根拠: 約束の 1・4。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `team_machines.overview・known。根拠: 約束の 4 と「許可」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `team_machines.overview・set_default。根拠: 約束の要点「既定は設定、札で 1 回ごとに変えられる」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams._gone・before_delete。根拠: 約束の「許可を取り消したら、その相手のチームを止める」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams.tool・_still_wanted。根拠: 札の「止める」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams._output_path・_receive_branch。根拠: 約束の 6。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams._previous_base・_ask。根拠: 約束の「足りない分を送る」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `remote_teams._fast_forward・team_bundle.check_folder。根拠: 手元のチームの git の決まり。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `commander/router.py の _elsewhere・_only_here。根拠: 約束の 3（道具）。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `agent_mcp._run_nexarch・remote_teams.goes_there。根拠: 約束の「道具」。`（ファイルが無い）
  - `backend/tests/test_remote_teams.py`: `team_copy.adopt。根拠: 約束の「写す欄」。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_broad.write・research_conclude.answers / proved・Checker.compose。評価: 「はい」と確かめた答えは、使った行の出典を全部付けて先頭に置く。それ以外は、使おうとした行をそのまま置く。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.prompt。評価: 聞かれた事が 1 度ずつ入る。聞かれた事が無い計画には足さない。頼み文は 450 字まで。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude の answers・proved。評価: 取り違えと繰り返しは使わず、同じ物の別の名前・行に主語の無い値・正しい比較は使う。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.in_turn。評価: 値のある行が先・統計の言葉のままの行は後・答えごとに 3 行まで・交互に並ぶ。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.needed。評価: 値を持つ行と、残りの言葉を持つ行だけが残る。何も重ならなければ、挙げた行のまま（上限まで）。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.proved。評価: 主語も原因も無い答えは「はい」でも使わない。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_broad の結論。評価: 1 つ目が落ちても、その行（都の助成）が先頭に来て、2 つ目の答えの行が後に続く。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_broad の結論。評価: 先頭の答えは行をつないで書いてよい。2 つ目からは、答えに要る行を条件ごとそのまま置き、書き直した文は出さない。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.answers。評価: 値が全部ある 1 行に結び付く。値の無い行・一覧に無い値の行・前置きは、確かめられないので捨てる。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.proved。評価: 主語も値も無い答えは使わない。値のある短い答えは使う。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_next.chapter。評価: 食い違いは 2 件以上を指した物だけを載せ、対になる「次に掘る所」も一緒に落とす。食い違いでない項目は 1 件でも残す。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.answers。評価: 終わりの断りだけが消え、「副作用は少なく、中断は無し」のような文の途中や、値の話は残る。`（ファイルが無い）
  - `backend/tests/test_research_arrange.py`: `research_conclude.proved・answers。評価: 通貨の落ちた答えだけを使わない。「$120」「120 ドル」は使う。`（ファイルが無い）
  - `backend/tests/test_research_broad.py`: `research_broad.one_aspect。評価: 行が THIN 未満のときだけ 2 度目を呼び、その文の番号が付いた行が足される。"なし" なら足さない。足りている観点では呼ばない。`（ファイルが無い）
  - `backend/tests/test_research_broad.py`: `Group.hint・Shelf.across。評価: 検索語を渡したときだけ、その語を含む英語の文が引き直しの資料に入る。`（ファイルが無い）
  - `backend/tests/test_research_check.py`: `research_judge.mended。評価: 値の言い方は値の所、可能性は文の終わり、範囲は括弧。切れ端と別の値は足さない。`（ファイルが無い）
  - `backend/tests/test_research_check.py`: `research_judge.subjectless。評価: 主語の無い文だけを見つける。結論の候補（research_conclude.candidates）には入れない。`（ファイルが無い）
  - `backend/tests/test_research_check.py`: `research_judge.undated / left_out。評価: 根拠の文か前置きの文に時期が 1 つだけあれば、その時期を返す。時期がもう書いてある行・値の無い行・時期が 2 つある文・期間の始まり・調査でない文には、何も足さない。`（ファイルが無い）
  - `backend/tests/test_research_compare.py`: `scope。評価: 行の名前は問いのままで、別名は近い方から来る。取り違えない。`（ファイルが無い）
  - `backend/tests/test_research_compare.py`: `research_shape.confirm。評価: 離れた見出しの条件ごと値が残る。判定係が「一部だけ」と答えた値は残さない。`（ファイルが無い）
  - `backend/tests/test_research_compare.py`: `research_flow・research_budget。評価: どちらの深さでも表も図も作らず、勧めの知らせが出る。`（ファイルが無い）
  - `backend/tests/test_research_concepts.py`: `read_edges。評価: 主題の物の話をしている資料の文なら主題だけ認める。別の分野の資料・主題でない言葉では認めない。「熱」のような 1 字は、語の中の字では数えない。`（ファイルが無い）
  - `backend/tests/test_research_concepts.py`: `_named_alike。評価: 言い直した辺は照合し直し、支えられなければ元の言葉のまま残る。支えられれば、元の主張は記録から外れて 2 重に数えない。`（ファイルが無い）
  - `backend/tests/test_research_concepts.py`: `research_budget・research_flow。評価: 図もその章も無く、勧めの知らせが出て、古い段の検索語が 1 本も無い。`（ファイルが無い）
  - `backend/tests/test_research_discover.py`: `research_discover._ABBR・candidates。評価: 1 秒未満で終わる。ふつうの略語はこれまでどおり見つかる。`（ファイルが無い）
  - `backend/tests/test_research_discover.py`: `research_flow._word_rows。評価: 言葉 1 つに 1 行で、並びは元のまま。どの言葉も出てこない行は載せない。`（ファイルが無い）
  - `backend/tests/test_research_flow.py`: `research_flow.run。評価: 引き直しの検索語が 2 周目の先頭に来て、枠の半分までに収まり、残りの枠で足りない観点も引く。`（ファイルが無い）
  - `backend/tests/test_research_flow.py`: `research_flow.run（discover・表の対象）。評価: 次の検索語を作る依頼に、手元の資料の言葉が 1 つも入らない。報告を書く段には入る。`（ファイルが無い）
  - `backend/tests/test_research_flow.py`: `research_outline.make_outline・research_discover.discover。評価: 報告ができ、できなかった事が記録に残る。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `research_outline.same_query。評価: 3 つとも残り、書き方だけの違いは今までどおり 1 つにまとめる。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `research_outline.same_name・complete_outline。評価: 前後が同じ見出しは別の観点として残る。聞いた事は計画に残り、結論の書き手へ届く。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `Gatherer.collect・_pick。評価: 検索とページのどちらが遅くても、2 周目に読むページの 4 分の 3 以上が 2 周目の検索の物。足りなければ読み残しで埋める。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `searcher・Gatherer。評価: 偽の通信の口が 1 度も呼ばれず、全部が「断られた」と記録される。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `Discovery.wanted・research_flow.group。評価: まだ引いていない観点が次の検索に入り、足りない観点には語の近い資料が回る。対象の名前しか重ならない資料は回さない。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `research_flow.group。評価: 問い全体の検索で見つけた資料は 12 件までの観点へ先に回り、使われない資料は出ない。観点の検索で見つけた資料は移さない。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `research_sources.first_asks。評価: 手元の情報源へは問いの文と観点の名前も渡る。外の台帳（特許など）へは、これまでどおり計画の検索語だけが渡る。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `Gatherer.collect・settle。評価: 手元の検索は 1 周の締め切りを過ぎても待つ。最後の周に間に合わなかった検索は、手元の物か、まだ 1 件も無いときだけ受け取る。`（ファイルが無い）
  - `backend/tests/test_research_gather.py`: `Gatherer.add・research_flow._nearest・group(local=True)。`（ファイルが無い）
  - `backend/tests/test_research_levels.py`: `research_judge.mistaken_short_names。評価: 1 字違いの略語だけを挙げ、複数形・両方ある文・一般の語は挙げない（記録の 2,228 文で誤って挙げた物は 0）。`（ファイルが無い）
  - `backend/tests/test_research_patterns.py`: `file:backend/app/workflows/research_*.py と claim_check・local_research・deep_research の、モジュールに置いた正規表現の全部。`（ファイルが無い）
  - `backend/tests/test_research_review_fixes.py`: `file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_broad.py file:backend/app/models_mgmt/runtime_provider.py file:backend/app/models_mgmt/thinking.py file:backend/app/integrations/opencode/research.py`（ファイルが無い）
  - `backend/tests/test_research_review_fixes2.py`: `file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_broad.py file:backend/app/workflows/research_flow.py file:backend/app/workflows/research_verify.py file:backend/app/workflows/research_numbers.py file:backend/app/models_mgmt/thinking.py file:backend/app/models_mgmt/runtime_provider.py`（ファイルが無い）
  - `backend/tests/test_research_rows.py`: `marks・items・fit（LLM は呼ばない）。返事の形は、そのときの実物の返事から取った。`（ファイルが無い）
  - `backend/tests/test_research_rows.py`: `research_rows.items。評価: 終わりの「（なし）」だけが消え、中身のある括弧と、文の途中の括弧は残る。`（ファイルが無い）
  - `backend/tests/test_research_rows.py`: `research_rows.items。評価: 文の番号は 43.99 と読む。「17. 43.5% だった」の値は番号と読まない。`（ファイルが無い）
  - `backend/tests/test_research_rows.py`: `research_rows.items。評価: 出典と同じ綴りの番号と、番号だけの括弧は消え、本文の値（5.8 倍・5.8 は小数）は残る。答えが無いときの「なし」1 語も、無いという返事と読む。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `Shelf.place・lines・block。評価: 上の段の見出しも付く。ページの題名（1 つだけの一番上の段）は付けない。表の行には、値ごとに列の名前が付く（元の文は変えない）。同じ所が続けば 1 度だけ。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `Shelf.across。評価: 観点に近い、値のある文だけが、1 件から 2 つまで、字数の枠の中で返る。関係の無い観点では何も返らない。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `pick。評価: 値の文を選んだら、句点で終わっていない前の文も入る。言い切った文の後の文には、前の文を足さない。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `Shelf.block。評価: 字数の枠が狭くても、表の行が入る。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `Shelf.told。評価: 列の数の合う行だけに名前を付ける。空の値・見出しの行・区切り線は出さない。列の数が違う行と、表でない縦棒はそのまま。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `research_sentences.publisher・Shelf.block。評価: 書き手には資料のサイト名を見せる。URL の無い資料（手元の文書）は、これまでどおり出どころの名前。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `Shelf.across の valued。評価: 既定は値のある文だけ。valued=False なら値の無い文も出る。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `pick・Shelf.beside・Shelf.lines。評価: 前後の文が一緒に選ばれ、見出しの向こうは連れて来ない。間を飛ばした所に「…」が入る。字数の枠は守る。`（ファイルが無い）
  - `backend/tests/test_research_sentences.py`: `Shelf.lead・Shelf.lines・pick。評価: 前置きの文が〔 〕に入り、見出しを越えない。表の行には、表の始めの 2 つが付く。前置きの文も並ぶときは、2 度は書かない。`（ファイルが無い）
  - `backend/tests/test_research_topic.py`: `app/workflows/research_outline.py の topic_of・with_topic・complete_outline。`（ファイルが無い）
  - `backend/tests/test_research_topic.py`: `at_home・complete_outline。評価: 研究の問いでは効果の観点の英語を残し、費用と時期だけを替える。研究でない問いでは、英語は半分まで。英字の名前の物（Pgvector）と日本語の検索語は変えない。`（ファイルが無い）
  - `backend/tests/test_research_topic.py`: `with_who・complete_outline。評価: 言い換え（小児）があれば足さない。英語の検索語と、限定の無い問いは変えない。`（ファイルが無い）
  - `backend/tests/test_research_topic.py`: `complete_outline・at_home。評価: 小文字の名前でも、問いと英語の句の両方にあれば替えない。「〇〇ごと」は「〇〇」になる。`（ファイルが無い）
  - `backend/tests/test_research_topic.py`: `complete_outline。評価: 仮の名前は検索語に替わり、別々の観点のまま残る。会社の名前の一部（「NTT社」「B2B」）は変えない。`（ファイルが無い）
  - `backend/tests/test_research_topic.py`: `complete_outline。評価: いま・現在を聞く問いだけ、日本語の 1 本目に年が付く。年がもう書いてあれば足さず、「今後」「今回」は数えない。`（ファイルが無い）
  - `backend/tests/test_research_topic.py`: `answers_asked・in_own_words。評価: 聞かれている事の英語の観点だけが選ばれる。日本語で引いた観点・使った検索語・英語の問いでは何も出さない。`（ファイルが無い）
  - `backend/tests/test_route_callers.py`: `file:backend/app/main.py（全 router）`（ファイルが無い）
  - `backend/tests/test_route_callers.py`: `file:backend/app/feature_map.py（collect_api）`（ファイルが無い）
  - `backend/tests/test_route_map_macos.py`: `app/route_map_macos.py・app/route_verify.check_macos・app/route_map_api.build・docs/ROUTE-MAP-MACOS.md。`（ファイルが無い）
  - `backend/tests/test_route_map_macos.py`: `LINES・validate。評価: 今は問題なし。1 本を抜く・地図に無い id を足すと、その id が問題に出る。`（ファイルが無い）
  - `backend/tests/test_route_map_macos.py`: `check_macos。評価: 今は既知のもの以外に不合格が無い。目印を実在しない文字にすると、その線が不合格になる。`（ファイルが無い）
  - `backend/tests/test_route_map_macos.py`: `route_map_api.build。評価: routes は地図の線だけ。macos.lines は全部の線（Mac だけの線を含む）を持つ。`（ファイルが無い）
  - `backend/tests/test_route_map_macos.py`: `render と文書。評価: 一字一句同じ。利用者の家のフォルダの名前が入っていない（公開のリポジトリ）。`（ファイルが無い）
  - `backend/tests/test_route_order.py`: `backend/app/main.py の全 router（app/models_mgmt/router.py・app/features/router.py ほか）、WebSocket の口、設定で付く router（OpenCode・Add-on の MCP。付いていない環境でも並べて見る。2026-12-23）。`（ファイルが無い）
  - `backend/tests/test_runpod.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_runpod_auto.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_runpod_catalog.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_runpod_engines.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_runpod_eval.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_runpod_lifecycle.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_skill_watch.py`: `file:backend/app/alerts/home_notice.py。評価: まとめた 4 件だけが既読になり、別の検知は残る。`（ファイルが無い）
  - `backend/tests/test_speech_updates.py`: `app/speech/updates.py の check_one`（ファイルが無い）
  - `backend/tests/test_speech_updates.py`: `app/speech/updates.py の check_one・run_all`（ファイルが無い）
  - `backend/tests/test_swap_scheduler.py`: `run_prefetch・SwapScheduler._prefetch。評価: ファイルを開かずに 0 を返す。載せ替えた要求は通り、状態に理由が出る。`（ファイルが無い）
  - `backend/tests/test_team_draft.py`: `chat_persist._team_draft_turn・team_machines.overview。根拠: 調整役の追加の依頼（2026-12-28）。`（ファイルが無い）
  - `backend/tests/test_team_draft.py`: `team_draft.write・save。根拠: 2026-11-29 の評価（直すたびに下書きが増えた）。`（ファイルが無い）
  - `backend/tests/test_team_draft.py`: `chat_persist._say_drafting。根拠: 2026-12-28 の評価。約 19 秒、何も出ないままだった。`（ファイルが無い）
  - `backend/tests/test_terminal_automation.py`: `automation_worker.execute_run。評価: 消えたフォルダ・フォルダでない物のどちらも、FAILED と理由になる。`（ファイルが無い）
  - `backend/tests/test_terminal_automation_clock.py`: `時刻の来た予約だけを動かす・止めた予約は動かさない・本体が止まっていた間に過ぎた予約の扱い（run_if_missed）・Linux の指示。`（ファイルが無い）
  - `backend/tests/test_terminals.py`: `file:backend/app/terminals/manager.py。評価: 作ったセッションは off。on のまま残っていたセッションも、つなぐと off になる。`（ファイルが無い）
  - `backend/tests/test_usage_placement.py`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `backend/tests/test_web_collector.py`: `fetch.visible_text・biblio・_CANONICAL。評価: どれも 1 秒未満で終わり、ふつうのページの読み取りは変わらない。`（ファイルが無い）
  - `backend/tests/test_web_crawl_collect.py`: `app/web_collector/{crawl,crawl_http,crawl_run,router,site_policy}.py。外へは出ない（手元の模擬サイト）。`（ファイルが無い）
  - `backend/tests/test_work_box.py`: `file:backend/app/work/box.py file:backend/app/work/container.py file:backend/app/work/prepare.py file:backend/app/work/slots.py file:backend/app/placement/machines.py`（ファイルが無い）
  - `backend/tests/test_work_box.py`: `box.run_unit・prepare.ready の local_only。根拠: 部品の配布元への要求にも、作業場所の中身を乗せられる。`（ファイルが無い）
  - `backend/tests/test_work_box.py`: `container.drive・container.placed・box.run_unit・prepare.sweep。根拠: 2026-12-27 利用者「書き換えが多いルートは外部接続の SSD を使うこと」。`（ファイルが無い）
  - `backend/tests/test_work_cli.py`: `plan.Split.without・glob の並び。根拠: Mac の箱では、空きポートで待つ試験を動かせない。`（ファイルが無い）
  - `backend/tests/test_work_run.py`: `run.run・Borrowed。根拠: 約束の「枠の空いた機械が次を取りに行く」。`（ファイルが無い）
  - `backend/tests/test_work_run.py`: `run._Run._next。根拠: 2026-12-28 の実機で、2 台に並べた方が推論 PC だけより遅かった（この機械で 230 秒・推論 PC で 70 秒の組を、この機械に渡した）。`（ファイルが無い）
  - `backend/tests/test_work_run.py`: `Borrowed.send・source.Source。根拠: 約束の「同じ project の 2 回目は足りないコミットだけ」。`（ファイルが無い）
  - `backend/tests/test_work_run.py`: `_lose・_again。根拠: 約束の「機械が落ちた・切れたら、列へ戻し、別の機械で動かす」。`（ファイルが無い）
  - `backend/tests/test_work_run.py`: `Choice.standby・_settle。根拠: 約束の「黙って別の機械へ回さない」。`（ファイルが無い）
  - `backend/tests/test_work_run.py`: `_here・UNABLE。根拠: 約束の「守る資料が入ったプロジェクトは…部品の配布元へも通信しない」。`（ファイルが無い）
  - `frontend/e2e/addon-borrow.spec.ts`: `route:/settings/extensions`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/addon-borrow.spec.ts`: `route:/settings/placement`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/addon-inbox.spec.ts`: `route:/files`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/guard-categories.spec.ts`: `route:/settings`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/guard-categories.spec.ts`: `api:GET /knowledge/access-rules`（api の一覧に無い（消えた・改名した））
  - `frontend/e2e/guard-categories.spec.ts`: `api:PUT /knowledge/access-rules`（api の一覧に無い（消えた・改名した））
  - `frontend/e2e/guard-categories.spec.ts`: `api:DELETE /knowledge/access-rules`（api の一覧に無い（消えた・改名した））
  - `frontend/e2e/lux-desktop.spec.ts`: `feature:home`（feature の一覧に無い（消えた・改名した））
  - `frontend/e2e/mlx-mac-catalog.spec.ts`: `pages/Models.tsx の ModelRegisterSheet・features/models/MlxPanel.tsx・RuntimeCatalog.tsx。`（ファイルが無い）
  - `frontend/e2e/node-status.spec.ts`: `route:/settings/nodes`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/patents-ux.spec.ts`: `api:POST /api/v1/patents/cases/{id}/refs, POST /api/v1/patents/search`（api の一覧に無い（消えた・改名した））
  - `frontend/e2e/runpod-catalog.spec.ts`: `feature:ai-gateway`（feature の一覧に無い（消えた・改名した））
  - `frontend/e2e/settings-ai-tasks.spec.ts`: `AiTasksSettings・NoesisMainCard・ModelSelect。1 本目は検証用のサーバーの本物の API（保存と読み直し）、残りは Noesis の応答だけを模擬する。`（ファイルが無い）
  - `frontend/e2e/settings-features-tidy.spec.ts`: `route:/settings`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/settings-node-cache.spec.ts`: `route:/settings/nodes`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/settings-node-remote.spec.ts`: `route:/settings/nodes`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/settings-usage-placement.spec.ts`: `route:/settings/placement`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/settings-ux-shots.spec.ts`: `route:/settings`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/settings-ux.spec.ts`: `route:/settings`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/settings-work-placement.spec.ts`: `route:/settings/placement`（route の一覧に無い（消えた・改名した））
  - `frontend/e2e/web-crawl.spec.ts`: `feature:web-collector`（feature の一覧に無い（消えた・改名した））
  - `frontend/e2e/web-crawl.spec.ts`: `api:GET /api/v1/web-collector/check, PUT /api/v1/web-collector/sites/{host}, POST /api/v1/web-collector/crawls ほか`（api の一覧に無い（消えた・改名した））

### 機能ごとの試験（宣言＝対象に書いた・推定＝コードから）

| 機能 | 宣言 | 推定 |
|---|---|---|
| `addons` | 35 | 29 |
| `ai-resources` | 9 | 13 |
| `alerts` | 2 | 16 |
| `app-studio` | 4 | 2 |
| `apps` | 9 | 6 |
| `assistant` | 7 | 62 |
| `auth-access` | 16 | 71 |
| `board` | 0 | 7 |
| `companion` | 0 | 9 |
| `diagnostics` | 3 | 18 |
| `distributed-work` | 4 | 4 |
| `features-registry` | 15 | 36 |
| `files` | 6 | 7 |
| `github` | 1 | 4 |
| `hardware-tuning` | 1 | 5 |
| `knowledge` | 34 | 74 |
| `llm-gateway` | 7 | 11 |
| `logs` | 3 | 1 |
| `memory` | 0 | 0 |
| `models` | 22 | 142 |
| `news` | 3 | 35 |
| `nexarch` | 7 | 53 |
| `opencode` | 3 | 38 |
| `patents` | 1 | 10 |
| `platform-core` | 1 | 3 |
| `project-lab` | 7 | 24 |
| `remote` | 3 | 4 |
| `route-map` | 0 | 3 |
| `self-update` | 7 | 122 |
| `settings` | 2 | 26 |
| `shell` | 3 | 1 |
| `skills` | 2 | 8 |
| `speech` | 1 | 9 |
| `standby` | 5 | 1 |
| `system` | 6 | 15 |
| `terminal` | 10 | 9 |
| `web-egress` | 3 | 18 |
| `workflows` | 36 | 90 |

試験の無い機能: `memory`

### 重複の候補（上位 10。候補だけ。消すのは人が決める）

- 1.15 `backend/tests/test_news_noesis_view.py` ↔ `backend/tests/test_news_topic_ranking.py`（評価が近い 1.00 / 同じ対象: file:backend/app/news/noesis_view.py）
- 1.15 `backend/tests/test_research_arrange.py` ↔ `backend/tests/test_research_broad.py`（評価が近い 1.00 / 同じ対象: file:backend/app/workflows/research_broad.py）
- 1.15 `backend/tests/test_research_broad.py` ↔ `backend/tests/test_research_concepts.py`（評価が近い 1.00 / 同じ対象: file:backend/app/workflows/research_budget.py）
- 1.15 `backend/tests/test_research_compare.py` ↔ `backend/tests/test_research_concepts.py`（評価が近い 1.00 / 同じ対象: file:backend/app/workflows/research_shape.py, route:ext-research-search）
- 1.06 `frontend/e2e/settings-node-cache.spec.ts` ↔ `frontend/e2e/settings-node-remote.spec.ts`（評価が近い 0.91 / 同じ対象: route:/settings/nodes）
- 1.05 `backend/tests/test_research_arrange.py` ↔ `backend/tests/test_research_compare.py`（評価が近い 1.00 / 同じ機能（推定）: feature:workflows）
- 1.05 `backend/tests/test_research_arrange.py` ↔ `backend/tests/test_research_concepts.py`（評価が近い 1.00 / 同じ機能（推定）: feature:workflows）
- 1.05 `backend/tests/test_research_broad.py` ↔ `backend/tests/test_research_compare.py`（評価が近い 1.00 / 同じ機能（推定）: feature:workflows）
- 0.93 `backend/tests/test_chat_hand_node_models.py` ↔ `backend/tests/test_model_node_only.py`（評価が近い 0.78 / 同じ対象: feature:ai-gateway）
- 0.83 `backend/tests/test_patent_pages.py` ↔ `backend/tests/test_public_standards.py`（評価が近い 0.78 / 同じ機能（推定）: feature:knowledge）

