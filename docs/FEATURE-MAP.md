# 機能の地図（機能マップ）

**このファイルは `./deck.sh feature-map` が `backend/app/feature_map.py` とコードから作る。手で編集しない**（`./deck.sh feature-map --check` と dev-check が古さを見る）。
機能を足す・探すときは、先にここで「同じ仕事をするものが既にあるか」を引く（`AGENTS.md` の「ルートマップを必ず参照」）。
画面・API・ファイル・オプション機能がどの機能にも属さない、2 つの機能が同じパスを持つ、などは `./deck.sh feature-map --check`（dev-check の 1 項目）が落とす。
関数単位の地図は作らない。同じ内容は画面（ルートマップの「機能」）と `GET /api/v1/feature-map` でも引ける。

- 機能: 39 件、画面: 31 本、API: 1236 本、ファイル: 1413 件、資料: 149 件、オプション機能: 32 件、ルートマップのルート: 250 本
- どの機能にも属さない: API 0・画面 0・ファイル 0・オプション機能 0（資料 41・backend の試験 15・E2E 41 は持ち主が決まらないだけで不合格にしない）

## 開発

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| Workflows（`workflows`） | `/workflows`<br>`/runner`<br>`/workflows/:id` | 60 | 57 | 109 | 21 | 4 | 8 |
| App Studio（`app-studio`） | `/applications` | 6 | 9 | 1 | 1 | 1 | 2 |
| Project Lab（`project-lab`） | `/project-lab`<br>`/project-lab/:project/cast`<br>`/project-lab/:project/cast/:person` | 86 | 40 | 19 | 15 | 1 | 12 |
| Terminal（`terminal`） | `/terminal` | 22 | 29 | 14 | 12 | 3 | 5 |
| Nexarch（`nexarch`） | `/commander` | 59 | 63 | 55 | 14 | 4 | 52 |
| OpenCode（`opencode`） | - | 49 | 26 | 40 | 3 | 6 | 27 |
| GitHub（`github`） | `/github` | 9 | 6 | 4 | 1 | 0 | 1 |

## AI

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| AI Assistant（`assistant`） | `/assistant` | 35 | 100 | 18 | 59 | 7 | 22 |
| コンパニオン機器（StopWatch）（`companion`） | - | 57 | 17 | 9 | 0 | 1 | 7 |
| 音声（入力・読み上げ）（`speech`） | - | 19 | 27 | 10 | 0 | 4 | 2 |
| 会話の記憶（`memory`） | - | 10 | 6 | 2 | 0 | 0 | 2 |
| Skills（`skills`） | - | 34 | 26 | 9 | 0 | 1 | 17 |
| Knowledge（`knowledge`） | `/knowledge`<br>`/knowledge/flow` | 97 | 170 | 77 | 27 | 12 | 24 |
| Patent（`patents`） | `/patents`<br>`/patents/:id` | 41 | 23 | 7 | 4 | 0 | 4 |
| Models（`models`） | `/models` | 95 | 114 | 159 | 28 | 10 | 28 |
| LLM ゲートウェイ（`llm-gateway`） | - | 153 | 43 | 21 | 0 | 5 | 53 |
| AI リソース仲介（`ai-resources`） | - | 5 | 12 | 24 | 0 | 2 | 1 |

## 情報

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| 分散の掲示板（Noesis が正本）（`board`） | - | 0 | 15 | 11 | 0 | 2 | 4 |
| News（`news`） | `/news`<br>`/news/sources`<br>`/news/read/:id` | 63 | 76 | 31 | 10 | 1 | 15 |

## 管理

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| Apps（`apps`） | `/apps` | 24 | 19 | 9 | 5 | 0 | 2 |
| Logs（`logs`） | `/logs` | 4 | 5 | 1 | 3 | 0 | 0 |
| Files（`files`） | `/files` | 27 | 14 | 11 | 8 | 0 | 3 |
| Remote（`remote`） | `/remote` | 11 | 22 | 5 | 2 | 0 | 1 |
| System（`system`） | `/system` | 5 | 11 | 18 | 1 | 0 | 1 |
| ファン・GPU 調整・電源（`hardware-tuning`） | - | 18 | 23 | 13 | 0 | 1 | 3 |
| AONEXIS の更新・保守（`self-update`） | - | 15 | 46 | 144 | 0 | 10 | 28 |
| 控えと交代（`standby`） | - | 17 | 14 | 10 | 0 | 1 | 3 |
| オプション機能の導入（`features-registry`） | - | 31 | 21 | 49 | 0 | 1 | 12 |
| Add-on（`addons`） | `/x/:addonId/:viewId/*` | 81 | 54 | 71 | 0 | 9 | 54 |
| 仕事の配り方（`distributed-work`） | - | 8 | 33 | 14 | 0 | 1 | 6 |
| ほかの機械を手元の画面で使う（`one-desk`） | - | 8 | 25 | 0 | 0 | 1 | 6 |
| Diagnostics（`diagnostics`） | `/diagnostics` | 14 | 18 | 18 | 4 | 1 | 6 |
| ルートマップ・機能マップ（`route-map`） | `/route-map` | 2 | 14 | 1 | 2 | 4 | 1 |
| Settings（`settings`） | `/settings`<br>`/settings/:section` | 7 | 40 | 0 | 31 | 0 | 1 |
| ログイン・権限・監査（`auth-access`） | `/login` | 25 | 45 | 61 | 38 | 1 | 9 |
| 通知（`alerts`） | - | 20 | 14 | 19 | 0 | 1 | 8 |
| 画面の骨組み（`shell`） | `/` | 1 | 84 | 5 | 0 | 3 | 0 |

## 基盤

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| 基盤（起動・設定・DB）（`platform-core`） | - | 2 | 29 | 5 | 0 | 7 | 3 |
| 外への取得（Web 収集）（`web-egress`） | - | 16 | 23 | 20 | 0 | 3 | 13 |

## 機能ごと

### Workflows（`workflows`）

開発。ワークフローの作成・実行・Runner・サンプル・Webhook

- 画面: `/workflows`（`frontend/src/pages/Workflows.tsx`）、`/runner`（`frontend/src/pages/WorkflowRunner.tsx`）、`/workflows/:id`（`frontend/src/pages/Workflows.tsx`）
- API（60 本）: `/hooks/{token}`（1）、`/workflow-artifacts/{artifact_id}`（1）、`/workflow-executions`（1）、`/workflow-executions/{execution_id}`（5）、`/workflow-runner`（1）、`/workflow-runner/executions`（3）、`/workflow-runner/{workflow_id}`（3）、`/workflows`（2）、`/workflows-secrets`（1）、`/workflows-secrets/{name}`（2）、`/workflows/llm-endpoints`（1）、`/workflows/model-choices`（1）、`/workflows/node-catalog`（1）、`/workflows/samples`（2）、`/workflows/scrape`（2）、`/workflows/test-node`（1）、`/workflows/{workflow_id}`（32）
- ファイル（57 件）: `backend/app/workflows/`（27）、`frontend/src/features/workflows/`（28）、`frontend/src/pages/`（2）
- 試験（backend 109 件）: `test_archive_import.py`、`test_assistant_auto_model.py`、`test_assistant_image_sources.py`、`test_aux_model_platforms.py`、`test_chat_answered_by.py`、`test_chat_asr.py`、`test_chat_hand_node_models.py`、`test_chat_memory.py`、`test_chat_persist.py`、`test_chat_queue.py`、`test_chat_resume.py`、`test_chat_text_attachments.py`、`test_chat_tools.py`、`test_chat_update_gate.py`、`test_chatflow.py`、`test_code_research.py`、`test_companion_assistant_path.py`、`test_companion_model.py`、`test_confidential_local_only.py`、`test_dedupe_parts.py`、`test_deep_research.py`、`test_dev_context.py`、`test_engine_v2.py`、`test_gateway_infer.py`、`test_git_everyday_settings.py`、`test_git_guard.py`、`test_git_peers_and_paths.py`、`test_hf_search.py`、`test_hub_expand.py`、`test_interrupted_work.py`、`test_js_render.py`、`test_knowledge_rebuild.py`、`test_knowledge_upload.py`、`test_llm_chokepoint.py`、`test_macos_ai.py`、`test_model_successors.py`、`test_news_channels.py`、`test_nexarch_in_assistant_20261220.py`、`test_node_status.py`、`test_offline_research.py`、`test_opencode_confidential_boundary.py`、`test_parallel_slots.py`、`test_parts.py`、`test_patent_pages.py`、`test_patent_tools.py`、`test_pdf_import.py`、`test_protection.py`、`test_rag_db_nodes.py`、`test_research_arrange.py`、`test_research_broad.py`、`test_research_check.py`、`test_research_citations.py`、`test_research_compare.py`、`test_research_concepts.py`、`test_research_discover.py`、`test_research_evidence_diag.py`、`test_research_evidence_share.py`、`test_research_explicit_ledger.py`、`test_research_flow.py`、`test_research_forums.py`、`test_research_gather.py`、`test_research_levels.py`、`test_research_linkage.py`、`test_research_lost_chapters.py`、`test_research_match.py`、`test_research_patterns.py`、`test_research_plan_confirm.py`、`test_research_primary_reach.py`、`test_research_quality.py`、`test_research_realrun_fixes.py`、`test_research_review_fixes.py`、`test_research_review_fixes2.py`、`test_research_rows.py`、`test_research_search_stage.py`、`test_research_sentences.py`、`test_research_tools.py`、`test_research_topic.py`、`test_research_verify.py`、`test_research_view.py`、`test_rustxng.py`、`test_rustxng_normal_lifecycle_witness.py`、`test_samplebook_chat.py`、`test_searxng_helper.py`、`test_security_small_holes.py`、`test_skill_serve.py`、`test_source_url.py`、`test_speech_engine_updates.py`、`test_speech_venv_locks.py`、`test_team_draft.py`、`test_url_save.py`、`test_validation.py`、`test_watchdog_liveness.py`、`test_web_collector.py`、`test_web_fetch_limits.py`、`test_web_robots_setting.py`、`test_workflow_artifacts.py`、`test_workflow_cache.py`、`test_workflow_dry_run.py`、`test_workflow_events.py`、`test_workflow_flow_control.py`、`test_workflow_intelligence.py`、`test_workflow_node_catalog.py`、`test_workflow_nodes_v2.py`、`test_workflow_pauses.py`、`test_workflow_queue.py`、`test_workflow_resilience.py`、`test_workflow_state.py`、`test_workflow_subflow_map.py`、`test_workflows.py`
- E2E（21 件）: `addon-v2-execution.spec.ts`、`lux-pages-b.spec.ts`、`navigation-layout.spec.ts`、`work-uses.spec.ts`、`workflow-business-event.spec.ts`、`workflow-control-nodes.spec.ts`、`workflow-data-nodes.spec.ts`、`workflow-durable-cache.spec.ts`、`workflow-durable-pause.spec.ts`、`workflow-durable-queue.spec.ts`、`workflow-durable-state.spec.ts`、`workflow-event-stream.spec.ts`、`workflow-guided-config.spec.ts`、`workflow-intelligence.spec.ts`、`workflow-large-flow.spec.ts`、`workflow-llm-skills.spec.ts`、`workflow-preview.spec.ts`、`workflow-resilience.spec.ts`、`workflow-runner.spec.ts`、`workflow-samplebook-phase6.spec.ts`、`workflow-subflow-map.spec.ts`
- 資料: `docs/PLAN-power-jobs-runtime.md`、`docs/design-workflow-dry-run-metadata.md`、`docs/design-workflow-integrated-ide.md`、`docs/design-workflow-node-catalog.md`
- ルートマップ（8 本）: `ui-api-workflows`、`wf-rag-nodes`、`llm-gw-workflows`、`mcp-research-store`、`nx-team-draft-llm`、`ext-research-search`、`ext-assistant-reply-images`、`skills-serve-workflow`

### App Studio（`app-studio`）

開発。Workflow を Flow App（アプリ）にして配る

- 画面: `/applications`（`frontend/src/pages/Applications.tsx`）
- API（6 本）: `/flow-apps/capability`（1）、`/flow-apps/{workflow_id}`（5）
- ファイル（9 件）: `backend/app/flow_app/`（4）、`backend/app/flow_app/bundle/`（1）、`backend/app/flow_app/bundle/flowapp/`（2）、`frontend/src/api/`（1）、`frontend/src/pages/`（1）
- 試験（backend 1 件）: `test_flow_app.py`
- E2E（1 件）: `lux-pages-c.spec.ts`
- 資料: `docs/design-application-builder.md`
- ルートマップ（2 本）: `ui-api-workflows`、`ext-flowapp-llm`
- オプション機能: `pyinstaller`

### Project Lab（`project-lab`）

開発。プロジェクト単位の作業場（実行・公開・チームの見た目）

- 画面: `/project-lab`（`frontend/src/pages/ProjectLab.tsx`）、`/project-lab/:project/cast`（`frontend/src/features/projectlab/cast/CastPage.tsx`）、`/project-lab/:project/cast/:person`（`frontend/src/features/projectlab/cast/CastPage.tsx`）
- API（86 本）: `/project-lab/preview`（1）、`/project-lab/projects`（60）、`/project-lab/runs`（4）、`/project-lab/settings`（2）、`/project-view/r`（7）、`/project-view/w`（6）、`/project-view/{run_id}`（6）
- ファイル（40 件）: `backend/app/project_lab/`（20）、`frontend/src/api/`（2）、`frontend/src/features/projectlab/`（5）、`frontend/src/features/projectlab/cast/`（12）、`frontend/src/pages/`（1）
- 試験（backend 19 件）: `test_git_failures_are_told.py`、`test_irodori_native.py`、`test_lab_mcp_tools.py`、`test_machine_tools.py`、`test_nexarch_in_assistant_20261220.py`、`test_nexarch_outputs_handoff_20261205.py`、`test_owned_shells_and_teams.py`、`test_parts.py`、`test_project_lab.py`、`test_project_lab_cast.py`、`test_project_lab_export.py`、`test_project_lab_live_config.py`、`test_project_lab_live_preview.py`、`test_project_lab_live_supervisor.py`、`test_project_lab_publish.py`、`test_project_lab_run_box.py`、`test_project_lab_team_view.py`、`test_project_view_websocket.py`、`test_workspace_lab.py`
- E2E（15 件）: `addon-v2-execution.spec.ts`、`desk-copy.spec.ts`、`lux-pages-c.spec.ts`、`one-desk.spec.ts`、`project-lab-cast-state.spec.ts`、`project-lab-cast.spec.ts`、`project-lab-machine.spec.ts`、`project-lab-rename.spec.ts`、`project-lab-team.spec.ts`、`project-lab-web.spec.ts`、`project-lab-workspaces.spec.ts`、`project-lab.spec.ts`、`projectlab-audio.spec.ts`、`settings-standby.spec.ts`、`web-push.spec.ts`
- 資料: `docs/design-workflow-runner-project-lab.md`
- ルートマップ（12 本）: `ui-api-workflows`、`project-lab-cast-addons`、`addon-inbox`、`work-run`、`desk-far`、`project-lab-cast-llm`、`mcp-lab`、`mcp-project-cast`、`nx-team-box-outputs`、`nx-team-assistant-request`、`ws-auto-project`、`notify-project`

### Terminal（`terminal`）

開発。Web ターミナル（tmux）と端末の自動化

- 画面: `/terminal`（`frontend/src/pages/Terminal.tsx`）
- API（22 本）: `/terminal-automation/preview`（1）、`/terminal-automation/runs`（3）、`/terminal-automation/schedules`（5）、`/terminal-automation/snippets`（4）、`/terminals`（2）、`/terminals/attachments`（2）、`/terminals/run`（4）、`/terminals/{session_id}`（1）
- ファイル（29 件）: `backend/app/terminals/`（12）、`frontend/src/api/`（1）、`frontend/src/features/terminal/`（7）、`frontend/src/features/terminal/controllers/`（7）、`frontend/src/features/terminal/v2/`（1）、`frontend/src/pages/`（1）
- 試験（backend 14 件）: `test_commander_console_lock.py`、`test_commander_consoles.py`、`test_commander_resume.py`、`test_desk_seen.py`、`test_home_work.py`、`test_node_status.py`、`test_owned_shells_and_teams.py`、`test_terminal_activity.py`、`test_terminal_attachments.py`、`test_terminal_automation.py`、`test_terminal_automation_clock.py`、`test_terminal_run.py`、`test_terminals.py`、`test_terminals_unreadable.py`
- E2E（12 件）: `background-return.spec.ts`、`mobile-reconnect.spec.ts`、`one-desk-shell.spec.ts`、`opencode-scroll.spec.ts`、`terminal-attachment.spec.ts`、`terminal-automation.spec.ts`、`terminal-copy.spec.ts`、`terminal-ime.spec.ts`、`terminal-input.spec.ts`、`terminal-scrollback.spec.ts`、`terminal-session-overview.spec.ts`、`terminal-v2-lab.spec.ts`
- 資料: `docs/design-terminal-mobile-history.md`、`docs/design-terminal-v2.md`、`docs/terminal-scrollback-20261013.md`
- ルートマップ（5 本）: `ui-terminal-ws`、`asst-run-inline`、`nx-console-read`、`nx-console-lock`、`nx-automation-inject`

### Nexarch（`nexarch`）

開発。AI Commander・チーム（CLI の担い手を束ねる）

- 画面: `/commander`（`frontend/src/pages/Commander.tsx`）
- API（59 本）: `/commander/accounts`（6）、`/commander/clis`（1）、`/commander/consoles`（7）、`/commander/leader-mcp`（2）、`/commander/model-choices`（1）、`/commander/models`（1）、`/commander/settings`（6）、`/commander/team-machines`（1）、`/commander/team-projects`（1）、`/commander/teams`（30）、`/commander/workdir`（3）
- ファイル（63 件）: `backend/app/commander/`（34）、`frontend/src/api/`（1）、`frontend/src/features/commander/`（27）、`frontend/src/pages/`（1）
- 試験（backend 55 件）: `test_assistant_github.py`、`test_assistant_nexarch_tasks.py`、`test_board_cli_events.py`、`test_board_delivery.py`、`test_board_scope_swarm.py`、`test_box_limits.py`、`test_commander_accounts.py`、`test_commander_console_lock.py`、`test_commander_consoles.py`、`test_commander_leader_notes.py`、`test_commander_no_api_key.py`、`test_commander_resume.py`、`test_commander_status.py`、`test_commander_team_capabilities.py`、`test_commander_team_check_errors.py`、`test_commander_team_defaults.py`、`test_commander_team_inputs.py`、`test_commander_team_output_limit.py`、`test_commander_team_quality.py`、`test_commander_team_roles_flex.py`、`test_commander_team_stall_watch.py`、`test_commander_team_summary.py`、`test_commander_team_swarm.py`、`test_commander_team_t2b.py`、`test_commander_team_t3c.py`、`test_commander_team_watch.py`、`test_commander_team_zen.py`、`test_commander_teams.py`、`test_commander_usage.py`、`test_commander_workdir.py`、`test_dedupe_parts.py`、`test_files_moved_stores.py`、`test_git_everyday_settings.py`、`test_git_failures_are_told.py`、`test_guard_opencode_box.py`、`test_home_work.py`、`test_lean_check.py`、`test_lent_teams.py`、`test_lent_work.py`、`test_nexarch_dogfood_20261205.py`、`test_nexarch_in_assistant_20261220.py`、`test_nexarch_inputs_20261205.py`、`test_nexarch_outputs_handoff_20261205.py`、`test_owned_shells_and_teams.py`、`test_project_lab_team_view.py`、`test_remote_teams.py`、`test_runpod.py`、`test_runpod_catalog.py`、`test_shutdown_hang.py`、`test_skill_checks.py`、`test_team_bundle.py`、`test_team_draft.py`、`test_team_git_keeps_work.py`、`test_team_notify_kinds.py`、`test_terminal_activity.py`
- E2E（14 件）: `commander-far-consoles.spec.ts`、`commander-runpod.spec.ts`、`commander-swarm.spec.ts`、`commander-team.spec.ts`、`commander.spec.ts`、`ios-keyboard-field.spec.ts`、`lux-pages-c.spec.ts`、`nexarch-room-detail.spec.ts`、`nexarch-room-settings.spec.ts`、`nexarch-room.spec.ts`、`nexarch-team-visual.spec.ts`、`one-desk-shell.spec.ts`、`runpod-catalog.spec.ts`、`runpod-cost.spec.ts`
- 資料: `docs/HANDOFF-nexarch-devx.md`、`docs/PLAN-ai-commander.md`、`docs/PLAN-nexarch-team.md`、`docs/remote-teams.md`
- ルートマップ（52 本）: `work-run`、`work-lend`、`nexarch-runpod-server`、`nx-console-open`、`nx-console-read`、`nx-console-lock`、`nx-console-lock-store`、`nx-console-vanish-watch`、`nx-console-restore`、`nx-resume-inject`、`nx-team-inject`、`nx-team-checks`、`nx-team-retry-inject`、`nx-team-run`、`nx-team-zen`、`nx-team-box`、`box-relay-cli`、`nx-team-git`、`nx-team-handoff-inject`、`nx-team-leader-run`、`nx-team-leader-mcp`、`nx-team-worker-mcp`、`nx-team-swarm-tools`、`nx-team-swarm-capacity`、`nx-team-leader-research-web`、`nx-team-leader-research-knowledge`、`nx-team-worktree-merge`、`nx-team-box-outputs`、`nx-team-box-inputs`、`nx-team-assistant-request`、`nx-team-remote`、`nx-team-lent`、`nx-team-machines`、`nx-team-draft-llm`、`nx-team-conversation-card`、`nx-team-models`、`nx-team-role-console`、`nx-team-handoff-choose`、`nx-team-root`、`nx-team-inputs`、`ws-auto-project`、`nx-team-board`、`nx-team-watch`、`nx-claude-usage`、`nx-codex-usage`、`nx-accounts`、`ext-assistant-github`、`skills-deliver-box`、`sbx-lean-check`、`notify-team`、`notify-commander`、`sec-cli-login`
- オプション機能: `claude-code`、`codex-cli`、`gemini-cli`、`lean-toolchain`

### OpenCode（`opencode`）

開発。OpenCode v2（コーディングエージェント）とその周辺（プラグイン・MCP・開発環境）

- API（49 本）: `/opencode/default-model`（2）、`/opencode/devices`（2）、`/opencode/projects`（6）、`/opencode/reports`（4）、`/opencode/roles`（1）、`/opencode/run`（1）、`/opencode/sessions`（3）、`/opencode/settings`（1）、`/opencode/status`（1）、`/opencode/workflow`（2）、`/opencode/workspaces`（24）、`/opencode/workspaces-media`（2）
- ファイル（26 件）: `backend/app/integrations/`（2）、`backend/app/integrations/opencode/`（20）、`frontend/src/features/opencode/`（4）
- 試験（backend 40 件）: `test_addon_agent_mcp.py`、`test_assistant_github.py`、`test_auto_projects.py`、`test_box_limits.py`、`test_cli_box.py`、`test_commander_consoles.py`、`test_commander_team_t3b.py`、`test_commander_workdir.py`、`test_desk_marks.py`、`test_dev_context.py`、`test_dev_sandbox.py`、`test_dev_workspace_persist.py`、`test_dev_workspace_targets.py`、`test_dev_workspaces.py`、`test_devices_usb.py`、`test_every_entry_is_guarded.py`、`test_llama_idle_external_clients.py`、`test_macos_ops_tools.py`、`test_model_choice.py`、`test_opencode_box_git_worktree.py`、`test_opencode_chat_server.py`、`test_opencode_chat_timeline.py`、`test_opencode_dev_tools.py`、`test_opencode_feature.py`、`test_opencode_oneshot.py`、`test_opencode_recovery.py`、`test_opencode_review_policy.py`、`test_opencode_roles.py`、`test_opencode_tui_resume.py`、`test_opencode_workflow.py`、`test_opencode_workspace_persist.py`、`test_pc_llm_from_mac.py`、`test_placement_prefs.py`、`test_project_lab_run_box.py`、`test_route_order.py`、`test_runpod_catalog.py`、`test_skills.py`、`test_stalled_chat_jobs.py`、`test_team_draft.py`、`test_workspace_media.py`
- E2E（3 件）: `opencode-focus.spec.ts`、`opencode-resume.spec.ts`、`opencode-roles.spec.ts`
- 資料: `docs/HANDOFF-opencode-dev-environment.md`、`docs/PLAN-opencode-dev-environment.md`、`docs/design-device-dev.md`、`docs/design-opencode-feature.md`、`docs/opencode-recovery-20260923.md`、`docs/opencode-revive-nonblocking-20260923.md`
- ルートマップ（27 本）: `ui-api-opencode`、`llm-gw-opencode`、`asst-opencode-serve`、`asst-opencode-tui`、`asst-runtime-config`、`asst-mcp-bridge`、`asst-reports`、`asst-zen-key`、`mcp-report`、`mcp-ui-check`、`sbx-ops-level`、`nx-team-zen`、`nx-team-leader-mcp`、`nx-team-worker-mcp`、`nx-team-root`、`ws-auto-project`、`ext-assistant-github`、`skills-deliver-opencode`、`sbx-box-playwright`、`sbx-android-sdk`、`sbx-host-adb-stop`、`notify-workspace`、`sbx-assistant-pod`、`sbx-usb-devices`、`sbx-usb-muxd`、`sec-research-keys`、`sec-mcp-token`
- オプション機能: `android-sdk`、`ast-grep`、`box-playwright`、`context7-mcp`、`opencode-superpowers`、`opencode-v2`

### GitHub（`github`）

開発。Git リポジトリの一覧・操作

- 画面: `/github`（`frontend/src/pages/GitHub.tsx`）
- API（9 本）: `/gitrepos`（2）、`/gitrepos/auth-status`（1）、`/gitrepos/login-terminal`（1）、`/gitrepos/{repo_id}`（5）
- ファイル（6 件）: `backend/app/gitrepos/`（3）、`frontend/src/features/github/`（2）、`frontend/src/pages/`（1）
- 試験（backend 4 件）: `test_git_everyday_settings.py`、`test_git_failures_are_told.py`、`test_git_peers_and_paths.py`、`test_gitrepos.py`
- E2E（1 件）: `lux-pages-b.spec.ts`
- ルートマップ（1 本）: `ext-git-service`

### AI Assistant（`assistant`）

AI。AI との会話・調査（Deep Research）・コードモード・会話の鍵

- 画面: `/assistant`（`frontend/src/pages/Assistant.tsx`）
- API（35 本）: `/chat/answer-here`（1）、`/chat/auto-resume`（2）、`/chat/conversations`（27）、`/chat/opencode`（2）、`/chat/register-workflow`（1）、`/chat/route`（1）、`/chat/searxng-warmup`（1）
- ファイル（100 件）: `backend/app/schemas/`（1）、`backend/app/workflows/`（56）、`frontend/src/api/`（1）、`frontend/src/features/workflows/`（34）、`frontend/src/features/workflows/technicalDiagrams/`（7）、`frontend/src/pages/`（1）
- 試験（backend 18 件）: `test_archive_import.py`、`test_assistant_planner.py`、`test_auto_projects.py`、`test_chat_memory.py`、`test_chat_no_autosave_to_knowledge.py`、`test_chat_persist.py`、`test_chat_queue.py`、`test_chat_references.py`、`test_code_research.py`、`test_companion_assistant_path.py`、`test_context_budget.py`、`test_deep_research.py`、`test_parts.py`、`test_research_concepts.py`、`test_research_gather.py`、`test_research_linkage.py`、`test_searxng_helper.py`、`test_source_url.py`
- E2E（59 件）: `assistant-anywhere.spec.ts`、`assistant-ask-param.spec.ts`、`assistant-attachment-retention.spec.ts`、`assistant-auto-resume.spec.ts`、`assistant-chat-list-workspace-badge.spec.ts`、`assistant-claude-layout.spec.ts`、`assistant-code-copy.spec.ts`、`assistant-code-run.spec.ts`、`assistant-data-diagrams.spec.ts`、`assistant-dev-targets.spec.ts`、`assistant-dev-workspace-diff-merge.spec.ts`、`assistant-dev-workspace-result.spec.ts`、`assistant-dev-workspace.spec.ts`、`assistant-diff-ask-review.spec.ts`、`assistant-ime.spec.ts`、`assistant-knowledge-citations.spec.ts`、`assistant-live-status.spec.ts`、`assistant-lock-sheet.spec.ts`、`assistant-mermaid-mobile.spec.ts`、`assistant-message-actions.spec.ts`、`assistant-missing-conversation.spec.ts`、`assistant-mobile.spec.ts`、`assistant-model-picker.spec.ts`、`assistant-model-wait-phase.spec.ts`、`assistant-offline-research.spec.ts`、`assistant-opencode-progress.spec.ts`、`assistant-plan.spec.ts`、`assistant-plus-menu.spec.ts`、`assistant-question-buttons-model-pill.spec.ts`、`assistant-queue-voice.spec.ts`、`assistant-reply-images.spec.ts`、`assistant-research-progress.spec.ts`、`assistant-research-shape.spec.ts`、`assistant-restore-checkpoint.spec.ts`、`assistant-resume-sources.spec.ts`、`assistant-run-inline.spec.ts`、`assistant-secret-lock-topbar.spec.ts`、`assistant-secret-model-auto.spec.ts`、`assistant-team-conversation.spec.ts`、`assistant-technical-diagrams-japanese.spec.ts`、`assistant-technical-diagrams.spec.ts`、`assistant-usb-devices.spec.ts`、`assistant-voice-modes.spec.ts`、`assistant-workspace-header-and-plan-card.spec.ts`、`assistant-workspace-media.spec.ts`、`assistant-workspace-resume.spec.ts`、`chat-memory.spec.ts`、`citation-marks.spec.ts`、`desk-copy.spec.ts`、`dr-claim-evidence.spec.ts`、`lux-pages-c.spec.ts`、`one-desk-make.spec.ts`、`one-desk-shell.spec.ts`、`one-desk.spec.ts`、`opencode-child-model.spec.ts`、`project-lab-workspaces.spec.ts`、`settings-android-sdk.spec.ts`、`subagent-child-steps.spec.ts`、`work-uses.spec.ts`
- 資料: `docs/design-ai-chat-auto-mode-asr.md`、`docs/design-ai-chat-reference-registry.md`、`docs/design-chat-memory.md`、`docs/design-context-budget.md`、`docs/design-deep-research-engine.md`、`docs/design-model-runtime-assistant.md`、`docs/design-parallel-roles.md`
- ルートマップ（22 本）: `ui-api-chat`、`companion-device-web`、`asst-knowledge-tools`、`asst-memory`、`search-unified`、`llm-gw-assistant`、`ui-desk-copy`、`asst-opencode-serve`、`mcp-research`、`mcp-patent`、`mcp-research-store`、`nx-team-leader-research-web`、`nx-team-draft-llm`、`ws-auto-project`、`ext-research-search`、`ext-assistant-reply-images`、`ext-github-research`、`skills-serve-assistant`、`ext-hub-expand`、`notify-assistant`、`notify-workspace`、`sec-research-keys`

### コンパニオン機器（StopWatch）（`companion`）

AI。M5Stack StopWatch などの小さな機器から声でアシスタントへ。組み付け・機器の鍵・話す・状態

- API（57 本）: `/companion/apps`（7）、`/companion/device`（31）、`/companion/devices`（8）、`/companion/firmware`（2）、`/companion/models`（1）、`/companion/pairing-codes`（1）、`/companion/saves`（3）、`/companion/usb`（3）、`/companion/voices`（1）
- ファイル（17 件）: `backend/app/companion/`（16）、`frontend/src/features/settings/`（1）
- 試験（backend 9 件）: `test_companion.py`、`test_companion_assistant_path.py`、`test_companion_model.py`、`test_companion_noesis.py`、`test_companion_registry.py`、`test_companion_saves.py`、`test_companion_usb.py`、`test_companion_voice.py`、`test_every_entry_is_guarded.py`
- 資料: `docs/design-companion-stopwatch.md`
- ルートマップ（7 本）: `ui-api-companion`、`companion-usb-provision`、`companion-device-api`、`companion-apps-github`、`companion-device-llm`、`companion-device-web`、`companion-device-noesis`

### 音声（入力・読み上げ）（`speech`）

AI。音声入力（ASR）と読み上げ（TTS・Supertonic・Irodori MeanFlow CPU・irodori-cpu）

- API（19 本）: `/chat/asr`（3）、`/speech/engines`（5）、`/speech/tts`（1）、`/speech/updates`（7）、`/speech/{voice_engine}`（3）
- ファイル（27 件）: `backend/app/speech/`（18）、`backend/app/workflows/`（3）、`frontend/src/api/`（1）、`frontend/src/features/models/`（2）、`frontend/src/features/workflows/`（3）
- 試験（backend 10 件）: `test_aux_model_platforms.py`、`test_chat_asr.py`、`test_chat_queue.py`、`test_companion_voice.py`、`test_irodori_native.py`、`test_model_successors.py`、`test_speech_engine_updates.py`、`test_speech_engines.py`、`test_speech_updates.py`、`test_speech_venv_locks.py`
- 資料: `docs/irodori-cpu.md`、`docs/plan-tts-engine-swap.md`、`docs/plan-tts-latency.md`、`docs/speech-input-filter.md`
- ルートマップ（2 本）: `ui-api-chat`、`ext-runtime-fetch`
- オプション機能: `supertonic-3`

### 会話の記憶（`memory`）

AI。AI の長期記憶（保存・方針）

- API（10 本）: `/memory/conversations`（2）、`/memory/items`（5）、`/memory/settings`（2）、`/memory/used`（1）
- ファイル（6 件）: `backend/app/memory/`（5）、`frontend/src/features/settings/`（1）
- 試験（backend 2 件）: `test_sqlite_locks.py`、`test_sqlite_sync.py`
- ルートマップ（2 本）: `ui-api-knowledge`、`asst-memory`

### Skills（`skills`）

AI。AI に渡す技能（同梱・登録）

- API（34 本）: `/skills`（1）、`/skills/check-updates`（1）、`/skills/custom`（1）、`/skills/kill-switch`（1）、`/skills/ledger`（4）、`/skills/libraries`（4）、`/skills/sources`（2）、`/skills/watch`（3）、`/skills/{skill_id}`（17）
- ファイル（26 件）: `backend/app/skills/`（16）、`backend/app/skills/scan/`（6）、`frontend/src/features/settings/`（4）
- 試験（backend 9 件）: `test_skill_assets.py`、`test_skill_checks.py`、`test_skill_execution.py`、`test_skill_ledger.py`、`test_skill_scan.py`、`test_skill_serve.py`、`test_skill_sources.py`、`test_skills.py`、`test_skills_ledger_write_race.py`
- 資料: `docs/design-skill-system.md`
- ルートマップ（17 本）: `skills-ledger`、`skills-watch-egress`、`skills-watch-gate`、`skills-watch-ui`、`skills-fetch`、`skills-source-api`、`skills-asset-fetch`、`skills-folder-intake`、`skills-scan-llm`、`skills-scan-box`、`skills-deliver-box`、`skills-deliver-opencode`、`skills-serve-assistant`、`skills-serve-mcp`、`skills-serve-workflow`、`skills-deep-check`、`sbx-box-playwright`

### Knowledge（`knowledge`）

AI。知識の保管庫（検索・本文・関連・規格・守るデータ）

- 画面: `/knowledge`（`frontend/src/pages/Knowledge.tsx`）、`/knowledge/flow`（`frontend/src/pages/KnowledgeFlow.tsx`）
- API（97 本）: `/knowledge/access-rules`（3）、`/knowledge/assets`（1）、`/knowledge/books`（4）、`/knowledge/collections`（16）、`/knowledge/defaults`（1）、`/knowledge/documents`（34）、`/knowledge/essences`（4）、`/knowledge/ingest`（3）、`/knowledge/links`（1）、`/knowledge/patent-fields`（2）、`/knowledge/reader`（2）、`/knowledge/rebuild`（2）、`/knowledge/research`（4）、`/knowledge/standards`（4）、`/knowledge/tables`（2）、`/knowledge/translate-queue`（10）、`/knowledge/translate-queue-settings`（1）、`/knowledge/trash`（1）、`/knowledge/uploads`（1）、`/search`（1）
- ファイル（170 件）: `backend/app/devdata/`（4）、`backend/app/knowledge/`（79）、`backend/app/knowledge/reader/`（18）、`backend/app/simbench/`（11）、`backend/app/workflows/`（9）、`frontend/src/api/`（4）、`frontend/src/features/knowledge/`（31）、`frontend/src/features/knowledge/add/`（1）、`frontend/src/features/knowledge/library/`（9）、`frontend/src/features/knowledge/search/`（2）、`frontend/src/pages/`（2）
- 試験（backend 77 件）: `test_access_gate_scenes.py`、`test_assistant_search_order.py`、`test_atlas_modern.py`、`test_atlas_queue.py`、`test_atlas_wave1.py`、`test_atlas_worker.py`、`test_book_detail_progress.py`、`test_chat_no_autosave_to_knowledge.py`、`test_chat_space.py`、`test_content_guard.py`、`test_dev_context.py`、`test_devdata.py`、`test_doc_translate.py`、`test_docextract.py`、`test_explicit_knowledge_query.py`、`test_files_moved_stores.py`、`test_hub_expand.py`、`test_ingest_quality_tiers.py`、`test_ingest_stage1.py`、`test_ingest_stage2.py`、`test_knowledge_books.py`、`test_knowledge_bulk.py`、`test_knowledge_collection_groups.py`、`test_knowledge_collection_trash.py`、`test_knowledge_documents.py`、`test_knowledge_essence.py`、`test_knowledge_essence_cross.py`、`test_knowledge_ingest_resume.py`、`test_knowledge_library.py`、`test_knowledge_links.py`、`test_knowledge_map.py`、`test_knowledge_r3.py`、`test_knowledge_rebuild.py`、`test_knowledge_storage.py`、`test_knowledge_store.py`、`test_knowledge_trash.py`、`test_knowledge_upload.py`、`test_llm_chokepoint.py`、`test_material_kinds.py`、`test_multi_noesis.py`、`test_nexarch_inputs_20261205.py`、`test_noesis_docs_sync.py`、`test_noesis_migrate.py`、`test_noesis_replica.py`、`test_noesis_tools.py`、`test_ocw_push.py`、`test_patent_analytics.py`、`test_patent_meta.py`、`test_patent_pages.py`、`test_patent_tools.py`、`test_patent_watch.py`、`test_patents.py`、`test_pdf_all_pages.py`、`test_pdfium_threads.py`、`test_policy_sheet.py`、`test_protection.py`、`test_public_standards.py`、`test_reader_harness.py`、`test_rebuild_position.py`、`test_research_evidence.py`、`test_research_linkage.py`、`test_research_verify.py`、`test_search_weights.py`、`test_settings_keys.py`、`test_simbench.py`、`test_simbench_push.py`、`test_sqlite_locks.py`、`test_sqlite_snapshot.py`、`test_sqlite_sync.py`、`test_standards_license.py`、`test_testledger.py`、`test_translate_queue.py`、`test_two_column.py`、`test_unified_search.py`、`test_web_crawl_collect.py`、`test_web_fetch_limits.py`、`test_wiki_dump.py`
- E2E（27 件）: `button-sweep.spec.ts`、`citation-marks.spec.ts`、`knowledge-block-tools.spec.ts`、`knowledge-book-detail.spec.ts`、`knowledge-books.spec.ts`、`knowledge-collection-groups.spec.ts`、`knowledge-counts.spec.ts`、`knowledge-delete.spec.ts`、`knowledge-essence-cross.spec.ts`、`knowledge-essence.spec.ts`、`knowledge-ingest-quality.spec.ts`、`knowledge-intake.spec.ts`、`knowledge-library.spec.ts`、`knowledge-map.spec.ts`、`knowledge-materials.spec.ts`、`knowledge-rebuild.spec.ts`、`knowledge-research.spec.ts`、`knowledge-search-books.spec.ts`、`knowledge-search.spec.ts`、`knowledge-translate-queue.spec.ts`、`knowledge-translate.spec.ts`、`knowledge-ux-photos.spec.ts`、`knowledge.spec.ts`、`lux-desktop.spec.ts`、`lux-pages-c.spec.ts`、`patents-ux.spec.ts`、`web-crawl.spec.ts`
- 資料: `docs/HANDOFF-knowledge-atlas.md`、`docs/HANDOFF-knowledge-platform.md`、`docs/PLAN-knowledge-atlas.md`、`docs/PLAN-knowledge-patent-refresh.md`、`docs/PLAN-knowledge-platform.md`、`docs/PLAN-sim-knowledge.md`、`docs/design-knowledge-ux.md`、`docs/design-rag-multimodel-attachments.md`、`docs/reranker-evaluation.md`、`docs/research-patent-standards-rag.md`、`docs/research-sim-knowledge.md`、`docs/standards-license-policy.md`
- ルートマップ（24 本）: `ui-api-knowledge`、`asst-knowledge-tools`、`news-knowledge-write`、`wf-rag-nodes`、`search-unified`、`knowledge-access-categories`、`llm-search-translate`、`knowledge-atlas-llm`、`ui-api-translate`、`llm-gw-assistant`、`llm-internal-features`、`llm-direct-local`、`llm-ocw-ocr-cpu`、`mcp-knowledge`、`mcp-noesis`、`mcp-patent`、`mcp-research-store`、`nx-team-leader-research-knowledge`、`ext-runtime-fetch`、`ext-knowledge-sources`、`ext-news-hub-link`、`ext-hub-expand`、`notify-noesis-watch`、`sec-research-keys`

### Patent（`patents`）

AI。特許の案件・検索・分析・先行文献

- 画面: `/patents`（`frontend/src/pages/Patents.tsx`）、`/patents/:id`（`frontend/src/pages/PatentCase.tsx`）
- API（41 本）: `/patents/analytics`（3）、`/patents/cases`（31）、`/patents/documents`（1）、`/patents/literature`（2）、`/patents/meta`（1）、`/patents/search`（1）、`/patents/sources`（2）
- ファイル（23 件）: `backend/app/patents/`（10）、`frontend/src/api/`（1）、`frontend/src/features/patents/`（10）、`frontend/src/pages/`（2）
- 試験（backend 7 件）: `test_patent_analytics.py`、`test_patent_egress.py`、`test_patent_judge.py`、`test_patent_survey.py`、`test_patent_tools.py`、`test_patent_watch.py`、`test_patents.py`
- E2E（4 件）: `button-sweep.spec.ts`、`lux-pages-c.spec.ts`、`patents-ux.spec.ts`、`patents.spec.ts`
- ルートマップ（4 本）: `ui-api-knowledge`、`llm-internal-features`、`ext-hub-expand`、`notify-patent`

### Models（`models`）

AI。ローカル LLM の登録・起動・設定（llama・Strata・Radiance・Maya など）とモデルの取得

- 画面: `/models`（`frontend/src/pages/Models.tsx`）
- API（95 本）: `/models/acquire-jobs`（1）、`/models/ai-map`（1）、`/models/ai-tasks`（2）、`/models/catalog`（3）、`/models/display-names`（1）、`/models/hf`（5）、`/models/instances`（1）、`/models/libraries`（3）、`/models/llama`（19）、`/models/machine-name`（1）、`/models/mlx`（7）、`/models/node-only`（2）、`/models/radiance`（7）、`/models/register`（2）、`/models/retrieval`（6）、`/models/runtime-environment`（1）、`/models/runtime-policy`（1）、`/models/settings`（1）、`/models/sly-radiance`（8）、`/models/splash`（7）、`/models/storage`（1）、`/models/strata`（10）、`/models/successors`（2）、`/models/swap-queue`（1）、`/models/usage-placement`（2）
- ファイル（114 件）: `backend/app/models_mgmt/`（81）、`backend/app/models_mgmt/strata_flash/`（2）、`backend/app/schemas/`（1）、`frontend/src/api/`（2）、`frontend/src/features/models/`（27）、`frontend/src/pages/`（1）
- 試験（backend 159 件）: `test_addon_gpu_lending.py`、`test_addon_retrieval_ai.py`、`test_addon_runtime_ai.py`、`test_ai_map.py`、`test_amd_gpu_profiles.py`、`test_assistant_anywhere.py`、`test_assistant_auto_model.py`、`test_auto_spread.py`、`test_auto_update.py`、`test_aux_model_platforms.py`、`test_caller_tier_and_locked_models.py`、`test_catalog_audit_20261212.py`、`test_chat_answered_by.py`、`test_chat_hand_node_models.py`、`test_chat_local.py`、`test_cli_vlm_via_gateway.py`、`test_cloud_models.py`、`test_cloud_spend_cache.py`、`test_commander_team_swarm.py`、`test_commander_team_t3b.py`、`test_commander_team_zen.py`、`test_compaction.py`、`test_confidential_local_only.py`、`test_container_runtime_routes.py`、`test_content_guard.py`、`test_content_guard_eval.py`、`test_content_guard_run.py`、`test_context_budget.py`、`test_desk_seen.py`、`test_event_loop_offload.py`、`test_every_entry_is_guarded.py`、`test_feature_auto_update.py`、`test_gateway_cloud_stream_cleanup.py`、`test_gateway_hold.py`、`test_gateway_infer.py`、`test_gateway_status.py`、`test_generation_provenance.py`、`test_gguf_lazy_footprint.py`、`test_gpu_runtime_addon.py`、`test_guard.py`、`test_hf_download.py`、`test_hf_search.py`、`test_home_machines.py`、`test_home_summary.py`、`test_home_work.py`、`test_hub_main.py`、`test_idle_adaptive_extend.py`、`test_inference_nodes.py`、`test_jobs_persistence.py`、`test_large_model_lifecycle.py`、`test_launchd_units.py`、`test_lent_work.py`、`test_link_back.py`、`test_link_join.py`、`test_link_offer.py`、`test_live_stats.py`、`test_llama_idle_external_clients.py`、`test_llama_kv_capacity.py`、`test_llama_mac_update.py`、`test_llama_reload_cost.py`、`test_llama_resource_provider.py`、`test_llama_runtime.py`、`test_llama_threads_aux.py`、`test_llama_update.py`、`test_llm_adapters.py`、`test_llm_admission.py`、`test_llm_chokepoint.py`、`test_llm_gateway.py`、`test_llm_last_seen.py`、`test_llm_providers.py`、`test_llm_tasks.py`、`test_llm_trace.py`、`test_local_llm_gateway.py`、`test_machine_tools.py`、`test_malware_scan.py`、`test_maya_probe.py`、`test_maya_register.py`、`test_maya_s_addon.py`、`test_memory_pressure.py`、`test_mirror_llm_upstream.py`、`test_missing_weights.py`、`test_mlx_runtime.py`、`test_model_catalog_models.py`、`test_model_display_names.py`、`test_model_download_progress.py`、`test_model_download_root.py`、`test_model_fit_admission.py`、`test_model_intake.py`、`test_model_libraries.py`、`test_model_node_only.py`、`test_model_paths_bounds.py`、`test_model_successors.py`、`test_model_thinking.py`、`test_model_turn.py`、`test_model_wait_phase.py`、`test_models_local_register.py`、`test_news_hub_link.py`、`test_node_address.py`、`test_node_base_url_guard.py`、`test_node_cache.py`、`test_node_ops.py`、`test_node_pair.py`、`test_node_status.py`、`test_node_wake_homehub.py`、`test_notify_events.py`、`test_opencode_child_models.py`、`test_opencode_confidential_boundary.py`、`test_opencode_workflow.py`、`test_ops_tools.py`、`test_parallel_slots.py`、`test_pc_llm_from_mac.py`、`test_perf_diag_fixes.py`、`test_placement.py`、`test_placement_prefs.py`、`test_playwright_browsers_feature.py`、`test_radiance_runtime.py`、`test_radiance_vram_gate.py`、`test_relay_upstream_errors.py`、`test_release_assets.py`、`test_release_check.py`、`test_research_lost_chapters.py`、`test_research_review_fixes.py`、`test_research_review_fixes2.py`、`test_runpod.py`、`test_runpod_auto.py`、`test_runpod_catalog.py`、`test_runpod_engines.py`、`test_runpod_eval.py`、`test_runpod_lifecycle.py`、`test_runtime_catalog.py`、`test_runtime_policy.py`、`test_runtime_provider.py`、`test_selection_only_explicit.py`、`test_server_mode.py`、`test_settings_keys.py`、`test_silent_machine.py`、`test_skill_checks.py`、`test_sly_radiance.py`、`test_splash_catalog.py`、`test_splash_runtime.py`、`test_standby_reverse.py`、`test_standby_roles.py`、`test_strata_catalog.py`、`test_strata_gateway.py`、`test_strata_mac.py`、`test_strata_memory.py`、`test_strata_optional.py`、`test_strata_provenance.py`、`test_swap_scheduler.py`、`test_table_reading_fast.py`、`test_team_draft.py`、`test_terminal_activity.py`、`test_unit_provenance.py`、`test_usage_placement.py`、`test_vram_margin.py`、`test_wake_answers.py`、`test_wake_rules.py`、`test_workflow_intelligence.py`、`test_workflow_llm_autoload.py`
- E2E（28 件）: `assistant-model-picker.spec.ts`、`frontier-models.spec.ts`、`llama-runtime-settings.spec.ts`、`maya-ablate.spec.ts`、`maya-ds4-vision.spec.ts`、`maya-new-families.spec.ts`、`maya-register.spec.ts`、`mlx-mac-catalog.spec.ts`、`model-add.spec.ts`、`model-display-name.spec.ts`、`model-node-only.spec.ts`、`models-catalog-polish.spec.ts`、`models-missing-weights.spec.ts`、`models-runtime-common.spec.ts`、`models-settings-ux.spec.ts`、`models-swap-queue.spec.ts`、`models-tabs-scroll.spec.ts`、`resource-load-profile-ui.spec.ts`、`runpod-catalog.spec.ts`、`runtime-preferred-model.spec.ts`、`sly-radiance.spec.ts`、`speech-engines.spec.ts`、`splash-runtime.spec.ts`、`strata-catalog.spec.ts`、`strata-memory-settings.spec.ts`、`strata-mistral-flash.spec.ts`、`strata-muse-registration.spec.ts`、`vram-margin.spec.ts`
- 資料: `docs/HANDOFF-model-catalog.md`、`docs/HANDOVER-model-management-v2.md`、`docs/PLAN-model-catalog.md`、`docs/design-llama-multi-instance.md`、`docs/design-llm-runtime-chat-contract.md`、`docs/design-local-llm-runtimes.md`、`docs/design-maya-s-optional-addon.md`、`docs/design-model-management-v2.md`、`docs/design-opencode-extended-stack.md`、`docs/strata-r9700-acceptance.md`
- ルートマップ（28 本）: `ui-api-models`、`llm-addon-ai`、`addon-borrow`、`power-lend`、`llm-direct-local`、`llm-local-llama`、`llm-local-strata`、`llm-local-maya`、`llm-local-radiance`、`llm-local-sly`、`node-agent-ops`、`node-board-events`、`llm-node-gateway`、`llm-gw-infer`、`llm-node-wake`、`llm-node-homehub`、`runpod-catalog`、`nexarch-runpod-server`、`llm-trace-record`、`nx-team-swarm-capacity`、`nx-team-remote`、`ext-hf-search`、`ext-hf-catalog-details`、`ext-hf-download`、`ext-runtime-fetch`、`ext-release-update`、`notify-node`、`sec-research-keys`
- オプション機能: `llama-cpp`、`maya-s`、`mlx`、`radiance`、`sly-radiance`、`strata`

### LLM ゲートウェイ（`llm-gateway`）

AI。LLM の出口の関所（ゲートウェイ・外部モデル・鍵の関所・本文の照合）

- API（153 本）: `/inference-nodes`（2）、`/inference-nodes/capacity`（1）、`/inference-nodes/homehub`（3）、`/inference-nodes/pair`（5）、`/inference-nodes/settings`（1）、`/inference-nodes/{node_id}`（15）、`/link/info`（1）、`/link/pair`（1）、`/link/window`（3）、`/llm/v1`（74）、`/model-share`（2）、`/model-share/folders`（1）、`/models/cloud`（5）、`/models/cloud-summary`（1）、`/models/cloud-usage`（1）、`/models/embedding-endpoints`（1）、`/models/llm-gateway`（2）、`/models/providers`（3）、`/runpod`（1）、`/runpod/auto`（2）、`/runpod/catalog`（5）、`/runpod/emergency-stop`（1）、`/runpod/endpoints`（4）、`/runpod/gpus`（1）、`/runpod/overview`（1）、`/runpod/pods`（4）、`/runpod/run-models`（2）、`/runpod/settings`（1）、`/runpod/sync`（1）、`/runpod/templates`（3）、`/runpod/verify`（1）、`/runpod/volumes`（4）
- ファイル（43 件）: `backend/app/`（1）、`backend/app/link/`（5）、`backend/app/model_share/`（8）、`backend/app/models_mgmt/`（18）、`frontend/src/api/`（5）、`frontend/src/features/models/`（1）、`frontend/src/features/settings/`（5）
- 試験（backend 21 件）: `test_addon_ai_residency_runtime.py`、`test_assistant_image_sources.py`、`test_chat_persist.py`、`test_chat_tools.py`、`test_cli_vlm_via_gateway.py`、`test_companion_assistant_path.py`、`test_confidential_local_only.py`、`test_generation_provenance.py`、`test_link_back.py`、`test_link_join.py`、`test_link_offer.py`、`test_live_stats.py`、`test_llm_admission.py`、`test_mirror_llm_upstream.py`、`test_model_node_only.py`、`test_model_share.py`、`test_no_global_clock.py`、`test_relay_upstream_errors.py`、`test_strata_provenance.py`、`test_unit_provenance.py`、`test_usage_placement.py`
- 資料: `docs/PLAN-frontier-models.md`、`docs/PLAN-llm-gateway-unification.md`、`docs/design-addon-ai-gateway.md`、`docs/design-generic-ai-media-gateway.md`、`docs/design-llm-route-optimization.md`
- ルートマップ（53 本）: `llm-search-translate`、`llm-gw-opencode`、`llm-gw-api`、`llm-internal-features`、`llm-addon-ai`、`addon-borrow`、`work-run`、`desk-copy`、`desk-far`、`addon-lending`、`link-window`、`link-pair`、`link-join`、`link-back`、`power-lend`、`standby-send`、`standby-receive`、`llm-addon-ai-runtime`、`llm-direct-local`、`llm-local-llama`、`llm-local-strata`、`llm-local-maya`、`llm-steamos-node`、`node-agent-ops`、`node-pair`、`llm-node-gateway`、`llm-gw-infer`、`llm-node-egress`、`model-share-http`、`node-model-fetch`、`model-share-settings`、`llm-node-wake`、`llm-node-homehub`、`llm-node-registry`、`runpod-inference`、`runpod-auto`、`runpod-egress`、`runpod-catalog`、`nexarch-runpod-server`、`runpod-settings`、`runpod-lifecycle`、`llm-cloud`、`llm-cloud-egress`、`llm-provider-egress`、`mcp-ops`、`skills-watch-gate`、`nx-team-remote`、`nx-team-lent`、`skills-deep-check`、`llm-gw-noesis`、`notify-model`、`sec-cloud-keys`、`sec-gateway-key`

### AI リソース仲介（`ai-resources`）

AI。GPU・メモリの貸し借り（Resource Broker・スケジューラ）

- API（5 本）: `/resources`（1）、`/resources/leases`（1）、`/resources/requests`（3）
- ファイル（12 件）: `backend/app/resources/`（12）
- 試験（backend 24 件）: `test_addon_gpu_lending.py`、`test_addon_residency_provider.py`、`test_event_loop_offload.py`、`test_gateway_cold_start.py`、`test_gateway_reuse_instances.py`、`test_gguf_lazy_footprint.py`、`test_jobs_persistence.py`、`test_llama_reload_cost.py`、`test_llama_resource_provider.py`、`test_llm_admission.py`、`test_llm_trace.py`、`test_model_fit_admission.py`、`test_model_turn.py`、`test_perf_diag_fixes.py`、`test_resource_api.py`、`test_resource_broker.py`、`test_resource_devices.py`、`test_resource_exclusive_step_aside.py`、`test_resource_host_placement.py`、`test_resource_load_profile_persistence.py`、`test_resource_queue_receipt.py`、`test_resource_scheduler.py`、`test_resource_telemetry.py`、`test_splash_catalog.py`
- 資料: `docs/design-ai-resource-broker.md`、`docs/models-vram-margin.md`
- ルートマップ（1 本）: `ui-api-models`

### 分散の掲示板（Noesis が正本）（`board`）

情報。各機械の送り箱（手元の SQLite・再送・重複の除去）・書く前の関所（判定シートを読むだけ）・MCP の道具 board_post/read/ask/claim・つまずきの台帳（出来事の指紋・1 日 1 回の送り・関門の添え書き・再発率と添え書きの効果。board/pitfalls.py）。板の正本は Noesis

- ファイル（15 件）: `backend/app/board/`（15）
- 試験（backend 11 件）: `test_board.py`、`test_board_auto.py`、`test_board_delivery.py`、`test_board_pitfalls.py`、`test_desk_seen.py`、`test_git_everyday_settings.py`、`test_git_failures_are_told.py`、`test_node_ops.py`、`test_skill_ledger.py`、`test_sqlite_locks.py`、`test_sqlite_sync.py`
- 資料: `docs/HANDOFF-board-and-skills.md`、`docs/PLAN-board-and-skills.md`
- ルートマップ（4 本）: `node-board-events`、`mcp-board`、`skills-ledger`、`ext-news-hub-link`

### News（`news`）

情報。ニュースの収集・要約・読み上げ・ハブ連携・Noesis の窓（変化と食い違い・知識の地図）

- 画面: `/news`（`frontend/src/pages/News.tsx`）、`/news/sources`（`frontend/src/pages/NewsSources.tsx`）、`/news/read/:id`（`frontend/src/pages/NewsReader.tsx`）
- API（63 本）: `/news/archive`（1）、`/news/channels`（2）、`/news/digests`（3）、`/news/export`（1）、`/news/home`（1）、`/news/hub`（19）、`/news/images`（2）、`/news/items`（5）、`/news/llm-options`（1）、`/news/noesis`（10）、`/news/prefs`（2）、`/news/presets`（1）、`/news/profile`（1）、`/news/refresh`（1）、`/news/semantic`（1）、`/news/settings`（2）、`/news/sources`（9）、`/news/translate`（1）
- ファイル（76 件）: `backend/app/news/`（38）、`frontend/src/api/`（3）、`frontend/src/features/news/`（25）、`frontend/src/features/news/noesis/`（6）、`frontend/src/pages/`（3）、`frontend/src/styles/`（1）
- 試験（backend 31 件）: `test_board.py`、`test_board_auto.py`、`test_board_delivery.py`、`test_board_pitfalls.py`、`test_companion_noesis.py`、`test_hub_link_reuse.py`、`test_hub_main.py`、`test_llama_mac_update.py`、`test_multi_noesis.py`、`test_news.py`、`test_news_catalog.py`、`test_news_channels.py`、`test_news_cpu_llm.py`、`test_news_hub_discovery.py`、`test_news_hub_link.py`、`test_news_imagegen.py`、`test_news_images_presets.py`、`test_news_noesis_view.py`、`test_news_prep_gnews_rank.py`、`test_news_probe.py`、`test_news_rag_llm.py`、`test_news_reader.py`、`test_news_topic_ranking.py`、`test_news_topic_recommend.py`、`test_noesis_docs_sync.py`、`test_noesis_migrate.py`、`test_noesis_watch.py`、`test_simbench_push.py`、`test_skill_ledger.py`、`test_sqlite_locks.py`、`test_sqlite_sync.py`
- E2E（10 件）: `lux-pages-b.spec.ts`、`news-digest-strip.spec.ts`、`news-noesis.spec.ts`、`news-prep.spec.ts`、`news-reader.spec.ts`、`news-sources-images.spec.ts`、`news-sources-manage.spec.ts`、`news-swipe.spec.ts`、`news-topics.spec.ts`、`news.spec.ts`
- 資料: `docs/design-news-channel.md`
- ルートマップ（15 本）: `companion-device-noesis`、`news-knowledge-write`、`ui-api-news`、`ui-api-translate`、`llm-gw-news`、`llm-news-cpu`、`ext-hf-download`、`ext-news-sources`、`ext-news-hub-link`、`ext-hub-expand`、`ext-hub-key-seal`、`llm-gw-noesis`、`ext-news-hub-llm`、`notify-news`、`sec-hub-token`
- オプション機能: `news-cpu-llm`、`news-imagegen`

### Apps（`apps`）

管理。登録アプリの起動・停止・ヘルス・システムサービス

- 画面: `/apps`（`frontend/src/pages/Apps.tsx`）
- API（24 本）: `/apps`（2）、`/apps/discover-project`（1）、`/apps/health-commands`（1）、`/apps/python-interpreters`（1）、`/apps/system-services`（1）、`/apps/{app_id}`（12）、`/appview/{app_id}`（6）
- ファイル（19 件）: `backend/app/applications/`（10）、`backend/app/schemas/`（1）、`frontend/src/features/apps/`（7）、`frontend/src/pages/`（1）
- 試験（backend 9 件）: `test_app_gpu_usage.py`、`test_app_health.py`、`test_bootstrap_retired_app.py`、`test_generation_provenance.py`、`test_home_summary.py`、`test_macos_ops_tools.py`、`test_remote_desktop_toggle.py`、`test_system_services.py`、`test_systemd_unit.py`
- E2E（5 件）: `app-health-command.spec.ts`、`app-long-running-layout.spec.ts`、`app-system-service.spec.ts`、`lux-pages-b.spec.ts`、`totp-policy.spec.ts`
- ルートマップ（2 本）: `ui-api-core`、`ext-app-health`

### Logs（`logs`）

管理。アプリのログの閲覧

- 画面: `/logs`（`frontend/src/pages/Logs.tsx`）
- API（4 本）: `/apps/{app_id}`（4）
- ファイル（5 件）: `backend/app/logs/`（3）、`frontend/src/features/logs/`（1）、`frontend/src/pages/`（1）
- 試験（backend 1 件）: `test_logs_redaction.py`
- E2E（3 件）: `log-redaction.spec.ts`、`lux-desktop.spec.ts`、`lux-pages-b.spec.ts`

### Files（`files`）

管理。ファイルの閲覧・編集・アーカイブ

- 画面: `/files`（`frontend/src/pages/Files.tsx`）
- API（27 本）: `/files`（1）、`/files/archive`（2）、`/files/copy`（1）、`/files/directory`（1）、`/files/download`（1）、`/files/extract`（1）、`/files/list`（1）、`/files/move`（1）、`/files/presets`（1）、`/files/preview`（1）、`/files/rename`（1）、`/files/roots`（1）、`/files/text`（2）、`/files/trash`（4）、`/files/uploads`（5）、`/files/url-saves`（3）
- ファイル（14 件）: `backend/app/files/`（5）、`frontend/src/features/files/`（8）、`frontend/src/pages/`（1）
- 試験（backend 11 件）: `test_compression.py`、`test_egress_unify.py`、`test_files_api.py`、`test_files_data_roots.py`、`test_files_deny_list.py`、`test_files_moved_stores.py`、`test_files_tree.py`、`test_git_everyday_settings.py`、`test_leftovers_and_room.py`、`test_macos_ops.py`、`test_skill_sources.py`
- E2E（8 件）: `addon-inbox.spec.ts`、`desk-copy.spec.ts`、`file-archive-preview.spec.ts`、`files-mount-roots.spec.ts`、`lux-pages-b.spec.ts`、`one-desk-make.spec.ts`、`one-desk.spec.ts`、`web-reading.spec.ts`
- ルートマップ（3 本）: `ui-api-core`、`ext-web-collector`、`skills-folder-intake`

### Remote（`remote`）

管理。リモートデスクトップ（guacd）・画面表示の入・切・サーバーモード

- 画面: `/remote`（`frontend/src/pages/Remote.tsx`）
- API（11 本）: `/remote/connections`（3）、`/remote/status`（1）、`/settings/display`（2）、`/settings/remote-desktop`（2）、`/settings/server-mode`（3）
- ファイル（22 件）: `backend/app/display_power/`（3）、`backend/app/remote_desktop/`（7）、`backend/app/server_mode/`（4）、`frontend/src/features/remote/`（4）、`frontend/src/features/settings/`（3）、`frontend/src/pages/`（1）
- 試験（backend 5 件）: `test_display_power.py`、`test_platforms.py`、`test_remote_desktop.py`、`test_remote_desktop_toggle.py`、`test_server_mode.py`
- E2E（2 件）: `lux-pages-b.spec.ts`、`remote-desktop-toggle.spec.ts`
- ルートマップ（1 本）: `sys-server-mode`

### System（`system`）

管理。機械の状態（CPU・GPU・ディスク・ネットワーク・プロセス）

- 画面: `/system`（`frontend/src/pages/System.tsx`）
- API（5 本）: `/system/disk`（1）、`/system/metrics`（1）、`/system/network`（1）、`/system/overview`（1）、`/system/processes`（1）
- ファイル（11 件）: `backend/app/monitoring/`（5）、`frontend/src/features/settings/`（1）、`frontend/src/features/system/`（3）、`frontend/src/hooks/`（1）、`frontend/src/pages/`（1）
- 試験（backend 18 件）: `test_cpu_fan.py`、`test_disk_monitoring.py`、`test_electricity.py`、`test_fan_control.py`、`test_fan_core.py`、`test_fan_log.py`、`test_fan_pid.py`、`test_fan_plant.py`、`test_fan_two_stage.py`、`test_gpu_monitoring.py`、`test_gpu_tuning.py`、`test_macos_sensors.py`、`test_memory_net_usage.py`、`test_metrics_history.py`、`test_metrics_stream.py`、`test_node_status.py`、`test_platforms.py`、`test_resource_devices.py`
- E2E（1 件）: `system-sensors.spec.ts`
- ルートマップ（1 本）: `ui-api-monitor`

### ファン・GPU 調整・電源（`hardware-tuning`）

管理。ファン制御・GPU の周波数調整・電源の予約・再起動・停止

- API（18 本）: `/system/cpu-fan`（2）、`/system/fan-control`（7）、`/system/gpu-tuning`（3）、`/system/power`（4）、`/system/reboot`（1）、`/system/shutdown`（1）
- ファイル（23 件）: `backend/app/maintenance/`（1）、`backend/app/monitoring/`（12）、`backend/app/power/`（7）、`frontend/src/features/settings/`（3）
- 試験（backend 13 件）: `test_electricity.py`、`test_fan_control.py`、`test_fan_core.py`、`test_fan_plant.py`、`test_fan_two_stage.py`、`test_link_offer.py`、`test_node_address.py`、`test_node_status.py`、`test_placement_prefs.py`、`test_power_outside.py`、`test_power_policy.py`、`test_power_schedule.py`、`test_terminal_activity.py`
- 資料: `docs/design-amd-smart-fan.md`
- ルートマップ（3 本）: `ui-api-monitor`、`link-pair`、`power-lend`
- オプション機能: `system-nct6775`

### AONEXIS の更新・保守（`self-update`）

管理。本体の更新・バックアップ・watchdog・承認・開発の関門（dev-check・サンドボックス）

- API（15 本）: `/system/approvals`（2）、`/system/backup`（1）、`/system/backups`（5）、`/system/control-deck-update`（5）、`/system/platform`（1）、`/system/self-status`（1）
- ファイル（46 件）: `backend/app/`（3）、`backend/app/database/`（7）、`backend/app/maintenance/`（33）、`frontend/src/features/approvals/`（1）、`frontend/src/features/settings/`（2）
- 試験（backend 144 件）: `test_access_management.py`、`test_addon_inbox.py`、`test_alerts.py`、`test_android_sdk.py`、`test_aonexis_name.py`、`test_approvals.py`、`test_apps_api.py`、`test_assistant_github.py`、`test_assistant_image_sources.py`、`test_audit_aggregation.py`、`test_auth.py`、`test_auto_projects.py`、`test_auto_update.py`、`test_backup_external.py`、`test_board_auto.py`、`test_board_delivery.py`、`test_board_pitfalls.py`、`test_bootstrap_retired_app.py`、`test_box_limits.py`、`test_box_playwright.py`、`test_change_policy.py`、`test_chat_memory.py`、`test_chat_persist.py`、`test_chat_queue.py`、`test_chat_update_gate.py`、`test_cli_box.py`、`test_commander_team_t2b.py`、`test_commander_team_t3c.py`、`test_commander_teams.py`、`test_commander_workdir.py`、`test_companion_assistant_path.py`、`test_companion_model.py`、`test_companion_noesis.py`、`test_companion_saves.py`、`test_companion_usb.py`、`test_companion_voice.py`、`test_container_runtime_routes.py`、`test_context_budget.py`、`test_control_deck_self_update.py`、`test_credential_security.py`、`test_database_runtime.py`、`test_desk_marks.py`、`test_desk_seen.py`、`test_dev_check.py`、`test_dev_metrics.py`、`test_dev_workspace_adopt.py`、`test_dev_workspace_devices.py`、`test_dev_workspace_merge.py`、`test_dev_workspace_persist.py`、`test_dev_workspace_targets.py`、`test_dev_workspace_visual_override.py`、`test_dev_workspaces.py`、`test_devices_usb.py`、`test_egress_proxy_lifecycle.py`、`test_fan_plant.py`、`test_feature_auto_update.py`、`test_files_api.py`、`test_files_moved_stores.py`、`test_frame_proxy_loop_safety.py`、`test_git_merge_driver.py`、`test_github_api.py`、`test_guard.py`、`test_guard_opencode_box.py`、`test_home_notice.py`、`test_home_summary.py`、`test_home_work.py`、`test_interrupted_work.py`、`test_jobs_persistence.py`、`test_knowledge_upload.py`、`test_lab_mcp_tools.py`、`test_leftovers_and_room.py`、`test_mac_sandbox.py`、`test_machine_tools.py`、`test_macos_ops_tools.py`、`test_macos_self_update.py`、`test_maintenance.py`、`test_memory_guard.py`、`test_migrations.py`、`test_mirror_llm_upstream.py`、`test_model_download_progress.py`、`test_move_command.py`、`test_nexarch_dogfood_20261205.py`、`test_nexarch_inputs_20261205.py`、`test_nexarch_outputs_handoff_20261205.py`、`test_node_pair.py`、`test_node_status.py`、`test_notify_events.py`、`test_opencode_box_git_worktree.py`、`test_opencode_oneshot.py`、`test_opencode_recovery.py`、`test_opencode_workspace_persist.py`、`test_ops_tools.py`、`test_os_scope.py`、`test_owned_shells_and_teams.py`、`test_parts.py`、`test_perf_diag_fixes.py`、`test_placement_prefs.py`、`test_project_lab.py`、`test_project_lab_run_box.py`、`test_project_tmp_cleanup.py`、`test_project_view_websocket.py`、`test_release_check.py`、`test_remote_desktop_toggle.py`、`test_runpod.py`、`test_runpod_lifecycle.py`、`test_rustxng.py`、`test_sandbox_gateway.py`、`test_scope_audit_names.py`、`test_session_lifetime.py`、`test_shutdown_hang.py`、`test_signal_origin.py`、`test_skill_checks.py`、`test_skill_delivery.py`、`test_skill_scan.py`、`test_skill_serve.py`、`test_skill_watch.py`、`test_sqlite_locks.py`、`test_sqlite_sync.py`、`test_stalled_chat_jobs.py`、`test_standby_leftover.py`、`test_terminal_activity.py`、`test_terminal_automation_clock.py`、`test_test_catalog.py`、`test_test_catalog_preserve.py`、`test_testharness.py`、`test_testledger.py`、`test_totp_policy.py`、`test_ui_check.py`、`test_visual_review.py`、`test_visual_review_in_box.py`、`test_wake_answers.py`、`test_watchdog_liveness.py`、`test_web_robots_setting.py`、`test_work_box.py`、`test_workflow_artifacts.py`、`test_workflow_cache.py`、`test_workflow_events.py`、`test_workflow_pauses.py`、`test_workflow_queue.py`、`test_workflow_resilience.py`、`test_workflow_runner.py`、`test_workflow_state.py`、`test_workspace_lab.py`、`test_workspace_media.py`
- 資料: `docs/ISSUES.md`、`docs/POLICY-autonomous-development.md`、`docs/ROADMAP.md`、`docs/design-test-harness.md`、`docs/development-release-policy.md`、`docs/feature-boot-restore-20261018.md`、`docs/implementation-status.md`、`docs/requirements.md`、`docs/runbook-service-hangs.md`、`docs/test-catalog.md`
- ルートマップ（28 本）: `llm-visual-review`、`work-box`、`mcp-ops`、`sbx-ops-level`、`nx-team-box`、`box-egress`、`skills-watch-egress`、`box-relay-cli`、`nx-team-box-outputs`、`nx-team-box-inputs`、`ext-assistant-github`、`skills-scan-box`、`skills-deliver-box`、`skills-deep-check`、`ext-release-update`、`sbx-lean-check`、`sbx-box-playwright`、`sbx-android-sdk`、`sbx-host-adb-stop`、`notify-disk`、`notify-backup`、`notify-update`、`sbx-relay-llm`、`sbx-relay-mcp`、`sbx-assistant-pod`、`sbx-lifecycle`、`sbx-usb-devices`、`sbx-usb-muxd`

### 控えと交代（`standby`）

管理。もう 1 台の AONEXIS を控え（ミラー）にして写しを送り、止まったら交代し、直ったら戻す

- API（17 本）: `/standby`（1）、`/standby/banner`（1）、`/standby/copy`（1）、`/standby/kept`（3）、`/standby/look`（1）、`/standby/peer`（1）、`/standby/request`（1）、`/standby/requests`（2）、`/standby/resume`（1）、`/standby/return`（1）、`/standby/reverse`（2）、`/standby/settings`（1）、`/standby/takeover`（1）
- ファイル（14 件）: `backend/app/standby/`（11）、`frontend/src/api/`（1）、`frontend/src/features/standby/`（2）
- 試験（backend 10 件）: `test_backup_external.py`、`test_home_notice.py`、`test_node_status.py`、`test_sqlite_locks.py`、`test_standby_copy.py`、`test_standby_manifest.py`、`test_standby_reverse.py`、`test_standby_roles.py`、`test_standby_swap.py`、`test_watchdog_liveness.py`
- 資料: `docs/design-standby.md`
- ルートマップ（3 本）: `standby-send`、`standby-receive`、`standby-admin`

### オプション機能の導入（`features-registry`）

管理。オプション機能（CLI・ランタイム・ライブラリ）の導入・更新・自動更新と、Job 基盤

- API（31 本）: `/features`（1）、`/features/auto-update`（3）、`/features/install-all-jobs`（1）、`/features/maya-s`（14）、`/features/rustxng`（1）、`/features/{feature_id}`（6）、`/jobs`（1）、`/jobs/{job_id}`（4）
- ファイル（21 件）: `backend/app/features/`（17）、`backend/app/jobs/`（3）、`frontend/src/features/settings/`（1）
- 試験（backend 49 件）: `test_addon_runtime_resources_jobs.py`、`test_agent_tool_jobs_listing.py`、`test_android_sdk.py`、`test_auto_update.py`、`test_box_playwright.py`、`test_chat_queue.py`、`test_chat_update_gate.py`、`test_cli_features.py`、`test_cpu_fan.py`、`test_desk_seen.py`、`test_event_loop_offload.py`、`test_feature_auto_update.py`、`test_feature_boot_restore.py`、`test_feature_categories.py`、`test_feature_host_support.py`、`test_feature_keep_running.py`、`test_feature_map.py`、`test_feature_search_tools.py`、`test_features.py`、`test_flow_app.py`、`test_home_work.py`、`test_interrupted_work.py`、`test_jobs_persistence.py`、`test_jobs_result_snapshot.py`、`test_jobs_stream_cleanup.py`、`test_knowledge_upload.py`、`test_llama_idle_external_clients.py`、`test_llama_mac_update.py`、`test_model_download_progress.py`、`test_news_imagegen.py`、`test_node_status.py`、`test_opencode_feature.py`、`test_opencode_recovery.py`、`test_ops_tools.py`、`test_outside_addon_feature.py`、`test_part_env.py`、`test_placement_prefs.py`、`test_playwright_browsers_feature.py`、`test_private_addon_catalog.py`、`test_release_bundle_feature.py`、`test_release_bundle_publisher_hardening.py`、`test_release_check.py`、`test_rustxng.py`、`test_rustxng_normal_lifecycle_witness.py`、`test_stalled_chat_jobs.py`、`test_team_draft.py`、`test_url_save.py`、`test_wake_answers.py`、`test_web_fetch_limits.py`
- 資料: `docs/design-release-bundle-features.md`
- ルートマップ（12 本）: `ui-api-models`、`ui-api-features`、`ext-package-updates`、`ext-release-update`、`ext-private-addon`、`ext-android-sdk`、`ext-lean-toolchain`、`sbx-lean-check`、`ext-box-playwright`、`sbx-box-playwright`、`sbx-android-sdk`、`ext-feature-install`
- オプション機能: `system-gh`、`system-zstd`

### Add-on（`addons`）

管理。Add-on の実行環境・契約・Add-on 用の API・プラグイン

- 画面: `/x/:addonId/:viewId/*`（`frontend/src/pages/AddonHost.tsx`）
- API（81 本）: `/addon-borrow`（1）、`/addon-borrow/addons`（3）、`/addon-borrow/machines`（3）、`/addon-frame/{addon_id}`（6）、`/addon-inbox`（1）、`/addon-inbox/settings`（2）、`/addon-inbox/{item_id}`（4）、`/addon-lending`（1）、`/addon-lending/{borrower_id}`（3）、`/addon-runtime/token`（1）、`/addon-runtime/{addon_id}`（33）、`/addons`（2）、`/addons/agent-mcp`（2）、`/addons/effective`（2）、`/addons/execution-contributions`（1）、`/addons/{addon_id}`（13）、`/plugins`（2）、`/plugins/{plugin_id}`（1）
- ファイル（54 件）: `backend/app/addon_runtime/`（15）、`backend/app/addons/`（23）、`backend/app/plugins/`（5）、`frontend/src/api/`（4）、`frontend/src/features/addons/`（6）、`frontend/src/pages/`（1）
- 試験（backend 71 件）: `test_addon_agent_mcp.py`、`test_addon_ai_residency_runtime.py`、`test_addon_api.py`、`test_addon_borrowing.py`、`test_addon_bridge.py`、`test_addon_contract.py`、`test_addon_delegation.py`、`test_addon_device_sessions.py`、`test_addon_execution.py`、`test_addon_failure_context.py`、`test_addon_health.py`、`test_addon_inbox.py`、`test_addon_lending.py`、`test_addon_navigation_icon.py`、`test_addon_proxy.py`、`test_addon_registry.py`、`test_addon_retrieval_ai.py`、`test_addon_runtime_ai.py`、`test_addon_runtime_auth.py`、`test_addon_runtime_files.py`、`test_addon_runtime_gateway.py`、`test_addon_runtime_resources_jobs.py`、`test_addon_screen.py`、`test_addon_staged.py`、`test_addon_tool_cli.py`、`test_addon_wants.py`、`test_agent_tool_activity_label.py`、`test_agent_tool_jobs_listing.py`、`test_body_limit.py`、`test_commander_team_swarm.py`、`test_commander_team_t3a.py`、`test_commander_team_t3c.py`、`test_desk.py`、`test_desk_copy.py`、`test_desk_hostile.py`、`test_desk_marks.py`、`test_desk_seen.py`、`test_desk_shell.py`、`test_event_loop_offload.py`、`test_every_entry_is_guarded.py`、`test_fake_addon_harness.py`、`test_feature_host_support.py`、`test_files_api.py`、`test_frame_proxy_loop_safety.py`、`test_home_notice.py`、`test_home_work.py`、`test_lab_mcp_tools.py`、`test_lent_teams.py`、`test_lent_work.py`、`test_link_back.py`、`test_link_join.py`、`test_link_offer.py`、`test_llm_admission.py`、`test_localhost_access.py`、`test_machine_tools.py`、`test_macos_ops_tools.py`、`test_nexarch_in_assistant_20261220.py`、`test_opencode_dev_tools.py`、`test_outside_addon_feature.py`、`test_parts.py`、`test_patent_tools.py`、`test_plugin_sdk.py`、`test_project_lab_cast.py`、`test_relay_upstream_errors.py`、`test_remote_teams.py`、`test_route_order.py`、`test_runpod_lifecycle.py`、`test_standby_reverse.py`、`test_standby_roles.py`、`test_ui_check.py`、`test_wake_answers.py`
- 資料: `docs/PLAN-agent-production-tools.md`、`docs/addon-agent-tool-writing.md`、`docs/addon-failure-job-context-20260923.md`、`docs/addon-lending.md`、`docs/addon-local-only-ai.md`、`docs/addon-local-retrieval-ai.md`、`docs/addon-ux-guidelines.md`、`docs/design-addon-platform-v2.md`、`docs/plugin-sdk.md`
- ルートマップ（54 本）: `ui-api-features`、`llm-gw-alerts`、`llm-addon-ai`、`project-lab-cast-addons`、`addon-inbox`、`ui-addon-inbox`、`addon-borrow`、`ui-addon-borrow`、`work-run`、`desk-copy`、`desk-copy-lend`、`desk-far`、`addon-delegation`、`addon-lending`、`work-lend`、`desk-lend`、`addon-lending-admin`、`link-window`、`link-pair`、`link-join`、`power-lend`、`standby-send`、`llm-addon-ai-runtime`、`llm-node-wake`、`runpod-lifecycle`、`mcp-transport`、`mcp-lab`、`mcp-work`、`mcp-machine-files`、`mcp-report`、`mcp-ui-check`、`mcp-research`、`mcp-knowledge`、`mcp-noesis`、`mcp-board`、`mcp-patent`、`mcp-research-store`、`mcp-diagnostics`、`mcp-ops`、`mcp-contract`、`mcp-project-grants`、`mcp-project-cast`、`mcp-addon-tools`、`nx-team-worker-mcp`、`nx-team-swarm-tools`、`nx-team-box-inputs`、`nx-team-assistant-request`、`nx-team-remote`、`nx-team-lent`、`skills-serve-mcp`、`notify-media`、`notify-node`、`notify-addon`、`sec-mcp-token`
- オプション機能: `media-forge`、`sonic-forge`、`tale-forge`

### 仕事の配り方（`distributed-work`）

管理。仕事（LLM・Add-on・Nexarch のチーム・コマンド）をどの機械で動かすかと、コマンドの実行をほかの機械へ配る・並べる

- API（8 本）: `/placement`（1）、`/placement/asks`（2）、`/placement/pins`（1）、`/placement/prefs`（2）、`/placement/preview`（1）、`/placement/{kind}`（1）
- ファイル（33 件）: `backend/app/`（1）、`backend/app/addons/`（1）、`backend/app/placement/`（11）、`backend/app/work/`（14）、`frontend/src/api/`（1）、`frontend/src/features/placement/`（4）、`frontend/src/features/settings/`（1）
- 試験（backend 14 件）: `test_auto_spread.py`、`test_box_limits.py`、`test_home_work.py`、`test_lent_work.py`、`test_placement.py`、`test_placement_prefs.py`、`test_project_lab_far_runs.py`、`test_project_lab_run_box.py`、`test_wake_answers.py`、`test_wake_rules.py`、`test_work_box.py`、`test_work_cli.py`、`test_work_run.py`、`test_work_uses.py`
- 資料: `docs/distributed-work.md`
- ルートマップ（6 本）: `work-run`、`ui-placement`、`work-lend`、`work-box`、`llm-node-wake`、`mcp-work`

### ほかの機械を手元の画面で使う（`one-desk`）

管理。ほかの機械のファイル・プロジェクト・会話・端末を、手元の画面でそのまま使う（相手の画面の API を、許可した道だけ通す）。機械の間でファイルとフォルダを写す

- API（8 本）: `/at`（1）、`/at/transfers`（1）、`/at/{machine}`（6）
- ファイル（25 件）: `backend/app/`（1）、`backend/app/addons/`（10）、`backend/app/files/`（1）、`frontend/src/api/`（2）、`frontend/src/features/desk/`（3）、`frontend/src/features/machines/`（8）
- 資料: `docs/one-desk.md`
- ルートマップ（6 本）: `desk-copy`、`desk-copy-lend`、`ui-desk-copy`、`desk-far`、`desk-lend`、`mcp-machine-files`

### Diagnostics（`diagnostics`）

管理。不調の診断・負荷の履歴・自己診断

- 画面: `/diagnostics`（`frontend/src/pages/Diagnostics.tsx`）
- API（14 本）: `/diagnostics/client`（1）、`/diagnostics/llm-usage`（1）、`/diagnostics/load`（3）、`/diagnostics/malware-scan`（1）、`/diagnostics/report`（1）、`/diagnostics/selftest`（1）、`/diagnostics/skills`（1）、`/diagnostics/summary`（1）、`/diagnostics/test-catalog`（1）、`/diagnostics/test-ledger`（2）、`/diagnostics/tests`（1）
- ファイル（18 件）: `backend/app/diagnostics/`（12）、`frontend/src/features/diagnostics/`（5）、`frontend/src/pages/`（1）
- 試験（backend 18 件）: `test_box_limits.py`、`test_chat_queue.py`、`test_commander_team_stall_watch.py`、`test_commander_teams.py`、`test_diagnostics.py`、`test_fan_log.py`、`test_github_api.py`、`test_home_summary.py`、`test_llm_trace.py`、`test_load_history.py`、`test_macos_ops_tools.py`、`test_node_ops.py`、`test_perf_diag_fixes.py`、`test_platforms.py`、`test_server_mode.py`、`test_shutdown_hang.py`、`test_sqlite_locks.py`、`test_testledger.py`
- E2E（4 件）: `diagnostics-load.spec.ts`、`diagnostics.spec.ts`、`skill-watch.spec.ts`、`test-ledger.spec.ts`
- 資料: `docs/diagnostics.md`
- ルートマップ（6 本）: `ui-api-monitor`、`llm-trace-record`、`mcp-research-store`、`mcp-diagnostics`、`skills-watch-ui`、`dev-test-ledger-read`

### ルートマップ・機能マップ（`route-map`）

管理。情報の流れの地図と、機能の置き場の地図（コードから作る）

- 画面: `/route-map`（`frontend/src/pages/RouteMap.tsx`）
- API（2 本）: `/feature-map`（1）、`/route-map`（1）
- ファイル（14 件）: `backend/app/`（6）、`frontend/src/features/routemap/`（7）、`frontend/src/pages/`（1）
- 試験（backend 1 件）: `test_feature_map.py`
- E2E（2 件）: `lux-pages-c.spec.ts`、`route-map.spec.ts`
- 資料: `docs/FEATURE-MAP.md`、`docs/ROUTE-MAP-MACOS.md`、`docs/ROUTE-MAP.md`、`docs/route-consolidation.md`
- ルートマップ（1 本）: `ui-api-route-maps`

### Settings（`settings`）

管理。設定画面と、鍵・トークンの保管

- 画面: `/settings`（`frontend/src/pages/Settings.tsx`）、`/settings/:section`（`frontend/src/pages/Settings.tsx`）
- API（7 本）: `/settings/hosts`（3）、`/settings/keys`（4）
- ファイル（40 件）: `backend/app/`（1）、`frontend/src/features/settings/`（34）、`frontend/src/pages/`（1）、`frontend/src/stores/`（4）
- E2E（31 件）: `addon-v2-ui.spec.ts`、`blank-screen.spec.ts`、`dev-workspace-settings.spec.ts`、`live-off-banner.spec.ts`、`models-settings-ux.spec.ts`、`navigation-layout.spec.ts`、`placement-prefs.spec.ts`、`settings-addon-lending.spec.ts`、`settings-ai-map.spec.ts`、`settings-ai-tasks.spec.ts`、`settings-box-playwright.spec.ts`、`settings-features-tidy.spec.ts`、`settings-inference-nodes.spec.ts`、`settings-keys-research.spec.ts`、`settings-keys.spec.ts`、`settings-known-hosts.spec.ts`、`settings-link.spec.ts`、`settings-news-cpu-llm.spec.ts`、`settings-news-imagegen-tiers.spec.ts`、`settings-node-cache.spec.ts`、`settings-node-remote.spec.ts`、`settings-noesis-link.spec.ts`、`settings-noesis-replica.spec.ts`、`settings-playwright-browsers.spec.ts`、`settings-rustxng.spec.ts`、`settings-search-tools.spec.ts`、`settings-usage-placement.spec.ts`、`settings-ux-shots.spec.ts`、`settings-ux.spec.ts`、`settings-work-placement.spec.ts`、`web-reading.spec.ts`
- ルートマップ（1 本）: `ui-api-keys`

### ログイン・権限・監査（`auth-access`）

管理。ログイン・2 要素・パスキー・ユーザーと役割・監査ログ・セキュリティの共通部品

- 画面: `/login`（`frontend/src/pages/Login.tsx`）
- API（25 本）: `/audit`（1）、`/auth/login`（3）、`/auth/logout`（1）、`/auth/me`（1）、`/auth/passkeys`（4）、`/auth/password`（1）、`/auth/sessions`（2）、`/auth/totp`（3）、`/openapi.json`（1）、`/roles`（2）、`/roles/permissions`（1）、`/roles/{role_id}`（2）、`/users`（2）、`/users/{user_id}`（1）
- ファイル（45 件）: `backend/app/access/`（2）、`backend/app/audit/`（3）、`backend/app/auth/`（5）、`backend/app/schemas/`（3）、`backend/app/security/`（23）、`frontend/src/api/`（2）、`frontend/src/features/auth/`（6）、`frontend/src/pages/`（1）
- 試験（backend 61 件）: `test_access_management.py`、`test_api_rate_limit.py`、`test_audit_aggregation.py`、`test_auth.py`、`test_body_limit.py`、`test_caller_tier_and_locked_models.py`、`test_chat_hand_node_models.py`、`test_chat_memory.py`、`test_companion_assistant_path.py`、`test_companion_noesis.py`、`test_compression.py`、`test_credential_security.py`、`test_crypto_fernet_compat.py`、`test_data_perms.py`、`test_datahome.py`、`test_dev_workspace_targets.py`、`test_files_api.py`、`test_files_deny_list.py`、`test_frame_proxy_loop_safety.py`、`test_git_guard.py`、`test_git_guard_speed.py`、`test_git_peers_and_paths.py`、`test_hf_search.py`、`test_home_notice.py`、`test_hub_main.py`、`test_inference_nodes.py`、`test_jsonfile.py`、`test_keystore.py`、`test_knowledge_upload.py`、`test_known_hosts.py`、`test_link_back.py`、`test_link_join.py`、`test_link_offer.py`、`test_llm_chokepoint.py`、`test_log_keys.py`、`test_model_intake.py`、`test_move_command.py`、`test_multi_noesis.py`、`test_offline_research.py`、`test_owned_shells_and_teams.py`、`test_passkeys.py`、`test_patent_tools.py`、`test_paths.py`、`test_project_lab.py`、`test_research_evidence_diag.py`、`test_research_forums.py`、`test_route_map.py`、`test_session_lifetime.py`、`test_standby_roles.py`、`test_standby_swap.py`、`test_team_draft.py`、`test_team_git_keeps_work.py`、`test_totp.py`、`test_totp_policy.py`、`test_web_browser.py`、`test_web_crawl.py`、`test_web_fetch_limits.py`、`test_web_push.py`、`test_web_robots.py`、`test_web_robots_setting.py`、`test_workflow_runner.py`
- E2E（38 件）: `access-management.spec.ts`、`addon-fullscreen.spec.ts`、`addon-one-stream.spec.ts`、`addon-v2-embedded.spec.ts`、`addon-v2-execution.spec.ts`、`addon-v2-ui.spec.ts`、`alert-log-error.spec.ts`、`api-rate-limit.spec.ts`、`app-health-command.spec.ts`、`app-long-running-layout.spec.ts`、`app-system-service.spec.ts`、`companion-apps.spec.ts`、`companion-model.spec.ts`、`companion-usb.spec.ts`、`companion-voice.spec.ts`、`external-backup.spec.ts`、`file-archive-preview.spec.ts`、`log-redaction.spec.ts`、`lux-pages-c.spec.ts`、`mobile-viewport.spec.ts`、`models-missing-weights.spec.ts`、`models-swap-queue.spec.ts`、`passkeys.spec.ts`、`password-settings.spec.ts`、`persistent-login.spec.ts`、`project-lab.spec.ts`、`release-bundle-settings.spec.ts`、`remote-desktop-toggle.spec.ts`、`resource-load-profile-ui.spec.ts`、`totp-policy.spec.ts`、`workflow-business-event.spec.ts`、`workflow-data-nodes.spec.ts`、`workflow-durable-cache.spec.ts`、`workflow-durable-pause.spec.ts`、`workflow-durable-queue.spec.ts`、`workflow-durable-state.spec.ts`、`workflow-resilience.spec.ts`、`workflow-subflow-map.spec.ts`
- 資料: `docs/security-model.md`
- ルートマップ（9 本）: `ui-api-core`、`asst-knowledge-tools`、`desk-lend`、`link-pair`、`standby-receive`、`sec-cloud-keys`、`sec-research-keys`、`sec-gateway-key`、`sec-sessions`

### 通知（`alerts`）

管理。通知の種類・ルール・チャンネル・Web Push・ホームの知らせ

- API（20 本）: `/alert-channels`（2）、`/alert-channels/{channel_id}`（2）、`/alert-rules`（2）、`/alert-rules/{rule_id}`（2）、`/home-notices`（1）、`/home-notices/dismiss`（1）、`/notification-settings`（2）、`/push/public-key`（1）、`/push/receipts`（1）、`/push/subscriptions`（5）、`/push/test`（1）
- ファイル（14 件）: `backend/app/alerts/`（9）、`frontend/src/features/alerts/`（5）
- 試験（backend 19 件）: `test_addon_health.py`、`test_alerts.py`、`test_commander_team_summary.py`、`test_commander_team_watch.py`、`test_egress_unify.py`、`test_home_notice.py`、`test_leftovers_and_room.py`、`test_lent_teams.py`、`test_lent_work.py`、`test_missing_weights.py`、`test_node_ops.py`、`test_noesis_watch.py`、`test_notify_events.py`、`test_security_small_holes.py`、`test_shutdown_hang.py`、`test_team_notify_kinds.py`、`test_testledger.py`、`test_watchdog_liveness.py`、`test_web_push.py`
- 資料: `docs/design-notification-kinds.md`
- ルートマップ（8 本）: `ui-api-monitor`、`skills-watch-ui`、`dev-test-ledger-read`、`notify-assistant`、`notify-alert`、`notify-webpush`、`notify-channels`、`sec-vapid`

### 画面の骨組み（`shell`）

管理。Home・ナビゲーション・共通部品（ui・icons・hooks）・API クライアント・ホームの要約（GET /home/summary）

- 画面: `/`（`frontend/src/pages/Home.tsx`）
- API（1 本）: `/home/summary`（1）
- ファイル（84 件）: `backend/app/home/`（5）、`frontend/src/`（5）、`frontend/src/api/`（3）、`frontend/src/components/`（13）、`frontend/src/components/lux/`（1）、`frontend/src/constants/`（1）、`frontend/src/features/home/`（18）、`frontend/src/features/home/board/`（11）、`frontend/src/features/lux/`（3）、`frontend/src/hooks/`（4）、`frontend/src/layouts/`（2）、`frontend/src/lib/`（12）、`frontend/src/pages/`（1）、`frontend/src/styles/`（4）、`frontend/src/types/`（1）
- 試験（backend 5 件）: `test_desk_seen.py`、`test_home_summary.py`、`test_home_work.py`、`test_owned_shells_and_teams.py`、`test_server_mode.py`
- 資料: `docs/design-home-redesign.md`、`docs/mobile-layout.md`、`docs/ui-ux-guidelines.md`

### 基盤（起動・設定・DB）（`platform-core`）

基盤。アプリの起動・設定・DB モデル・共通の API（health・meta）・CLI

- API（2 本）: `/health`（1）、`/meta`（1）
- ファイル（29 件）: `backend/app/`（12）、`backend/app/models/`（1）、`backend/app/platforms/`（12）、`backend/app/schemas/`（4）
- 試験（backend 5 件）: `test_addon_relay_tasks.py`、`test_elapsed.py`、`test_macos_documents.py`、`test_platform_owners.py`、`test_platform_tools.py`
- 資料: `docs/HANDOFF-ai-commander.md`、`docs/PLAN-integrated-knowledge.md`、`docs/architecture.md`、`docs/design-one-code.md`、`docs/implementation-plan.md`、`docs/research-model-catalog-20261128.md`、`docs/research-models-settings-ux-20261129.md`
- ルートマップ（3 本）: `ui-browser`、`ui-api-core`、`addon-inbox`

### 外への取得（Web 収集）（`web-egress`）

基盤。外への HTTP の関所（egress・SSRF の守り）と Web の取得・抽出・サイトの巡回

- API（16 本）: `/web-collector/check`（1）、`/web-collector/crawls`（11）、`/web-collector/settings`（2）、`/web-collector/sites`（2）
- ファイル（23 件）: `backend/app/web_collector/`（19）、`frontend/src/api/`（1）、`frontend/src/features/knowledge/web/`（2）、`frontend/src/features/settings/`（1）
- 試験（backend 20 件）: `test_egress_unify.py`、`test_github_api.py`、`test_hf_search.py`、`test_js_detect.py`、`test_js_render.py`、`test_link_join.py`、`test_news_probe.py`、`test_node_wake.py`、`test_patent_pages.py`、`test_research_tools.py`、`test_security_small_holes.py`、`test_sqlite_locks.py`、`test_web_browser.py`、`test_web_collector.py`、`test_web_crawl.py`、`test_web_crawl_collect.py`、`test_web_data_api.py`、`test_web_fetch_limits.py`、`test_web_robots.py`、`test_web_robots_setting.py`
- 資料: `docs/HANDOFF-web-collector.md`、`docs/PLAN-web-collector.md`、`docs/research-web-collector.md`
- ルートマップ（13 本）: `companion-apps-github`、`ext-assistant-reply-images`、`ext-web-collector`、`ext-runtime-fetch`、`skills-fetch`、`skills-source-api`、`skills-asset-fetch`、`ext-app-health`、`ext-knowledge-sources`、`ext-release-update`、`ext-android-sdk`、`ext-lean-toolchain`、`ext-box-playwright`
- オプション機能: `playwright-browsers`、`rustxng`、`searxng`、`system-ocr`、`web-browser`、`web-extract`

## 持ち主が決まらないもの（不合格にはしない）

- 資料（41）: `docs/HANDOFF-remaining-work-20261204.md`、`docs/LIVE-KV-PLACEMENT.md`、`docs/LOCAL-MODEL-REGISTRATION.md`、`docs/PLAN-assistant-generated-images.md`、`docs/PLAN-board-and-skills-discussion.md`、`docs/PLAN-deepresearch-product-level.md`、`docs/PLAN-mac-command-server.md`、`docs/PLAN-source-catalog.md`、`docs/PLAN-three-machines.md`、`docs/PROTECTED-KNOWLEDGE-ROUTES.md`、`docs/connect-machines.md`、`docs/design-ai-map.md`、`docs/design-board-and-cli.md`、`docs/design-deep-research-stage-progress.md`、`docs/design-display-power.md`、`docs/design-home-three-machines.md`、`docs/design-lux-desktop.md`、`docs/design-mac-memory-and-storage.md`、`docs/design-machine-roles.md`、`docs/design-malware-scan.md`、`docs/design-nexarch-control-room.md`、`docs/design-one-computer.md`、`docs/design-power-and-handover.md`、`docs/design-remote-dev.md`、`docs/design-research-quality-evaluation.md`、`docs/design-research-renewal.md`、`docs/design-research-shape.md`、`docs/design-resilience-and-security.md`、`docs/design-runpod-strata-maya.md`、`docs/design-server-mode.md`、`docs/design-settings-ux.md`、`docs/design-skill-ledger.md`、`docs/design-three-machines.md`、`docs/features-overview.md`、`docs/motherboard-sensors.md`、`docs/project-lab-cast.md`、`docs/research-mac-llm-runtimes.md`、`docs/research-rustxng.md`、`docs/setup-and-operations.md`、`docs/setup-gaming-pc.md`、`docs/speech-engine-updates.md`
- backend の試験（`app.` を import していない）（15）: `test_addon_runtime_job_credentials.py`、`test_apps_url.py`、`test_backup_restore_scripts.py`、`test_deck_sh_production_guard.py`、`test_dev_skill_planning.py`、`test_inline_code.py`、`test_macos_service.py`、`test_python311_syntax.py`、`test_route_callers.py`、`test_route_map_macos.py`、`test_search_bench.py`、`test_testharness_affected.py`、`test_testharness_catalog.py`、`test_testharness_triage.py`、`test_workflow_try_control.py`
- E2E（画面を開かず、名前でも決まらない）（41）: `a11y.spec.ts`、`addon-borrow.spec.ts`、`addon-borrowed-screen.spec.ts`、`addon-locale.spec.ts`、`addon-update.spec.ts`、`client-id.spec.ts`、`display-settings.spec.ts`、`fan-temperature-margin.spec.ts`、`feature-auto-update.spec.ts`、`feature-boot-restore.spec.ts`、`feature-outside.spec.ts`、`feature-resident.spec.ts`、`generated-blazor-gui.spec.ts`、`generated-blazor-navigation.spec.ts`、`generated-blazor-query.spec.ts`、`generated-blazor-state.spec.ts`、`gpu-settings.spec.ts`、`guard-categories.spec.ts`、`home-board.spec.ts`、`home-dense-mobile.spec.ts`、`home-far-work.spec.ts`、`home-marquee-mobile.spec.ts`、`home-smooth-motion.spec.ts`、`home-summary-calls.spec.ts`、`home-wave.spec.ts`、`lux-boards.spec.ts`、`lux-settings.spec.ts`、`navigation-visibility.spec.ts`、`new-home-marquee.spec.ts`、`new-home.spec.ts`、`node-status.spec.ts`、`notification-settings.spec.ts`、`positioned-figure.spec.ts`、`runpod-lifecycle.spec.ts`、`server-mode.spec.ts`、`skill-assets.spec.ts`、`skill-grants.spec.ts`、`skill-scan-report.spec.ts`、`skill-sources.spec.ts`、`update-history.spec.ts`、`ux-swipe-and-metrics-gap.spec.ts`
