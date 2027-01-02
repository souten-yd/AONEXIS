"""機能の地図（機能マップ）。機能ごとに「画面・API・backend のモジュール・試験・資料・ルートマップのルート・オプション機能」を 1 か所で引く。

目的: 開発者・AI が「この機能はどこにあるか・同じ仕事をするものが既にあるか」を探し、重複を作らないようにする。
ルートマップ（route_map.py）が「情報の流れ」の地図なのに対し、これは「機能の置き場」の地図。

作り方（手で並べない）: 結びつきは**コードから**作る。
- 画面: frontend/src/App.tsx の route 表 → ページのファイル（navigation.tsx の名前・まとまりを添える）
- API: FastAPI に登録された実際の経路（メソッド・パス・実装のファイル）
- backend のモジュール・frontend のファイル: ファイルの置き場所（FEATURES の `code`）
- 試験: backend は import しているモジュールの持ち主、E2E は開く画面の持ち主
- ルートマップ: route_map.ROUTES の owner（ファイル）の持ち主
- オプション機能: features/registry.FEATURES の id（FEATURES の `addons`）
人が書くのは、機能の区切り（FEATURES: 名前・まとまり・どの置き場・どのパスが属するか）だけ。分類は既存のものを再利用する
（まとまり = navigation.tsx の NAV_GROUPS、ルート = ルートマップの owner）。関数単位の地図は作らない（大きすぎ・変化が速い）。

ずれの検査（`./deck.sh feature-map --check`・dev-check の 1 項目）: どの機能にも属さない API・画面・ファイル・オプション機能、
2 つの機能が同じパスを持つ、同じ経路が 2 回登録されている、古くなった分類（もう何にも当たらない指定）、生成物の古さを落とす。
既知の例外は KNOWN_GAPS（route_verify.KNOWN_GAPS と同じ作り。直ったら消す。残っていると不合格）。

作り直し: `./deck.sh feature-map`（docs/FEATURE-MAP.md を書き直す。手で編集しない）。
根拠: 2026-11-29 利用者「ルートマップがすごく分かりやすいので、機能マップのようなものがあれば開発が効率的にならないか」。
"""
from __future__ import annotations

import inspect
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app import route_map

REPO = route_map.REPO
DOC = REPO / "docs" / "FEATURE-MAP.md"
API_PREFIX = "/api/v1"
# /api/v1 の外に在る経路のうち、機能に結ぶもの
OUTSIDE_API = ("/appview", "/addon-frame", "/project-view")

# まとまり。navigation.tsx の NAV_GROUPS（dev・ai・info・system）をそのまま使い、画面を持たない土台だけ core を足す。
GROUPS = {"dev": "開発", "ai": "AI", "info": "情報", "system": "管理", "core": "基盤"}


@dataclass(frozen=True)
class Feature:
    id: str
    label: str
    group: str
    summary: str
    api: tuple[str, ...] = ()      # /api/v1 より後の経路の前方一致（区切りは / 単位。長い方が勝つ）
    code: tuple[str, ...] = ()     # リポジトリからの相対パスの glob（backend・frontend。`**` は階層をまたぐ。具体的な方が勝つ）
    docs: tuple[str, ...] = ()     # docs/ の glob
    addons: tuple[str, ...] = ()   # features/registry.FEATURES の id（glob）


def _f(id: str, label: str, group: str, summary: str, *, api=(), code=(), docs=(), addons=()) -> Feature:
    return Feature(id, label, group, summary, tuple(api), tuple(code), tuple(docs), tuple(addons))


_B = "backend/app/"
_F = "frontend/src/"
_AW = _F + "features/workflows/"

FEATURES: tuple[Feature, ...] = (
    # ---------------------------------------------------------------- 開発
    _f("workflows", "Workflows", "dev", "ワークフローの作成・実行・Runner・サンプル・Webhook",
       api=["/workflows", "/workflow-executions", "/workflow-artifacts", "/workflows-secrets", "/workflow-runner", "/hooks"],
       code=[_B + "workflows/**", _F + "pages/Workflows.tsx", _F + "pages/WorkflowRunner.tsx", _AW + "**"],
       docs=["design-workflow-*.md", "PLAN-power-jobs-runtime.md"]),
    _f("app-studio", "App Studio", "dev", "Workflow を Flow App（アプリ）にして配る",
       api=["/flow-apps"], code=[_B + "flow_app/**", _F + "pages/Applications.tsx", _F + "api/flowApp.ts"],
       docs=["design-application-builder.md"], addons=["pyinstaller"]),
    _f("project-lab", "Project Lab", "dev", "プロジェクト単位の作業場（実行・公開・チームの見た目）",
       api=["/project-lab", "/project-view"], code=[_B + "project_lab/**", _F + "pages/ProjectLab.tsx", _F + "features/projectlab/**", _F + "api/projectLab.ts", _F + "api/projectCast.ts"],
       docs=["design-workflow-runner-project-lab.md"]),
    _f("terminal", "Terminal", "dev", "Web ターミナル（tmux）と端末の自動化",
       api=["/terminals", "/terminal-automation"], code=[_B + "terminals/**", _F + "pages/Terminal.tsx", _F + "features/terminal/**", _F + "api/terminalAutomation.ts"],
       docs=["design-terminal-*.md", "terminal-scrollback-*.md"]),
    _f("nexarch", "Nexarch", "dev", "AI Commander・チーム（CLI の担い手を束ねる）",
       api=["/commander"], code=[_B + "commander/**", _F + "pages/Commander.tsx", _F + "features/commander/**", _F + "api/commander.ts"],
       docs=["*ai-commander*.md", "remote-teams.md", "PLAN-nexarch-team.md", "HANDOFF-nexarch-devx.md"], addons=["claude-code", "codex-cli", "gemini-cli", "lean-toolchain"]),
    _f("opencode", "OpenCode", "dev", "OpenCode v2（コーディングエージェント）とその周辺（プラグイン・MCP・開発環境）",
       api=["/opencode"], code=[_B + "integrations/**", _F + "features/opencode/**"],
       docs=["*opencode*.md", "design-opencode-feature.md", "design-device-dev.md"], addons=["opencode-*", "context7-mcp", "ast-grep", "android-sdk", "box-playwright"]),
    _f("github", "GitHub", "dev", "Git リポジトリの一覧・操作", api=["/gitrepos"],
       code=[_B + "gitrepos/**", _F + "pages/GitHub.tsx", _F + "features/github/**"]),
    # ---------------------------------------------------------------- AI
    _f("assistant", "AI Assistant", "ai", "AI との会話・調査（Deep Research）・コードモード・会話の鍵",
       api=["/chat"],
       code=[_B + "workflows/chat_*.py", _B + "workflows/assistant_planner.py", _B + "workflows/deep_research.py", _B + "workflows/local_research.py",
             _B + "workflows/github_research.py", _B + "workflows/code_structure.py", _B + "workflows/external_search.py", _B + "workflows/research_*.py",
             _B + "workflows/searxng.py", _B + "workflows/reference_registry.py", _B + "workflows/source_url.py", _B + "workflows/claim_check.py", _B + "workflows/routing_bench.py",
             _B + "workflows/runtime_route.py", _B + "workflows/scrape_tools.py", _B + "schemas/assistant.py", _F + "api/researchStyles.generated.ts",
             _F + "pages/Assistant.tsx", _AW + "Assistant*", _AW + "Chat*", _AW + "Conversation*", _AW + "Dev*", _AW + "Diff*", _AW + "Info*",
             _AW + "Markdown*", _AW + "Memory*", _AW + "Message*", _AW + "Mode*", _AW + "Model*", _AW + "OpenCode*", _AW + "Plan*", _AW + "Plus*",
             _AW + "ProjectUsb.tsx", _AW + "Queued*", _AW + "Restore*", _AW + "RunCommand*", _AW + "Todo*", _AW + "Workspace*", _AW + "assistant*",
             _AW + "chat*", _AW + "technicalDiagrams/**", _AW + "routingWords.json", _AW + "workspaceTargets.ts"],
       docs=["design-ai-chat-*.md", "design-chat-memory.md", "design-context-budget.md", "design-deep-research-engine.md", "design-parallel-roles.md",
             "design-model-runtime-assistant.md"]),
    _f("companion", "コンパニオン機器（StopWatch）", "ai", "M5Stack StopWatch などの小さな機器から声でアシスタントへ。組み付け・機器の鍵・話す・状態",
       api=["/companion"],
       code=[_B + "companion/**", _F + "features/settings/CompanionSettings.tsx"],
       docs=["design-companion-stopwatch.md"]),
    _f("speech", "音声（入力・読み上げ）", "ai", "音声入力（ASR）と読み上げ（TTS・Supertonic・Irodori MeanFlow CPU・irodori-cpu）",
       api=["/speech", "/chat/asr"],
       code=[_B + "speech/**", _B + "workflows/asr*.py", _B + "workflows/voice_style.py", _F + "api/speech.ts", _F + "features/models/SpeechEnginesPanel.tsx", _F + "features/models/ReferenceRecorder.tsx",
             _AW + "speakable.ts", _AW + "useAssistantAsr.ts", _AW + "useAssistantTts.ts"],
       docs=["speech-input-filter.md", "irodori-cpu.md", "plan-tts-*.md"], addons=["supertonic-3"]),
    _f("memory", "会話の記憶", "ai", "AI の長期記憶（保存・方針）", api=["/memory"],
       code=[_B + "memory/**", _F + "features/settings/MemorySettings.tsx"]),
    _f("skills", "Skills", "ai", "AI に渡す技能（同梱・登録）", api=["/skills"], code=[_B + "skills/**", _F + "features/settings/RecommendedSkills.tsx", _F + "features/settings/AddSkill.tsx", _F + "features/settings/SkillScanReport.tsx", _F + "features/settings/SkillAssets.tsx"],
       docs=["design-skill-system.md"]),
    _f("knowledge", "Knowledge", "ai", "知識の保管庫（検索・本文・関連・規格・守るデータ）",
       api=["/knowledge", "/search"],
       code=[_B + "knowledge/**", _B + "simbench/**", _B + "devdata/**", _B + "workflows/knowledge_router.py", _B + "workflows/rag*.py", _B + "workflows/cpu_reranker*.py", _B + "workflows/chunkers.py",
             _B + "workflows/pdf_import.py", _B + "workflows/archive_import.py", _F + "pages/Knowledge.tsx", _F + "pages/KnowledgeFlow.tsx",
             _F + "features/knowledge/**", _F + "api/knowledge.ts", _F + "api/searchApi.ts", _F + "api/materialKinds*.ts"],
       docs=["*knowledge*.md", "*atlas*.md", "*sim-knowledge*.md", "reranker-evaluation.md", "standards-license-policy.md", "research-patent-standards-rag.md", "design-rag-*.md"]),
    _f("patents", "Patent", "ai", "特許の案件・検索・分析・先行文献", api=["/patents"],
       code=[_B + "patents/**", _F + "pages/Patents.tsx", _F + "pages/PatentCase.tsx", _F + "features/patents/**", _F + "api/patents.ts"]),
    _f("models", "Models", "ai", "ローカル LLM の登録・起動・設定（llama・Strata・Radiance・Maya など）とモデルの取得",
       api=["/models"],
       code=[_B + "models_mgmt/**", _B + "schemas/models.py", _F + "pages/Models.tsx", _F + "features/models/**", _F + "api/models.ts", _F + "api/aiMap.ts"],
       docs=["*model*.md", "design-llama-multi-instance.md", "design-local-llm-runtimes.md", "design-maya-s-optional-addon.md", "strata-r9700-acceptance.md",
             "design-llm-runtime-chat-contract.md", "design-opencode-extended-stack.md"],
       addons=["llama-cpp", "maya-s", "radiance", "sly-radiance", "strata", "mlx"]),
    _f("llm-gateway", "LLM ゲートウェイ", "ai", "LLM の出口の関所（ゲートウェイ・外部モデル・鍵の関所・本文の照合）",
       api=["/llm", "/models/providers", "/models/cloud", "/models/cloud-usage", "/models/cloud-summary", "/models/llm-gateway", "/models/embedding-endpoints", "/inference-nodes", "/link", "/model-share", "/runpod"],
       code=[_B + "link/**", _B + "models_mgmt/gateway.py", _B + "models_mgmt/runtime_provider.py", _B + "models_mgmt/provider_adapters.py", _B + "models_mgmt/providers.py",
             _B + "models_mgmt/ai_gateway.py", _B + "models_mgmt/cloud.py", _B + "models_mgmt/content_guard.py", _B + "models_mgmt/strata_gateway.py",
             _B + "models_mgmt/nodes.py", _B + "models_mgmt/model_turn.py", _B + "models_mgmt/nodes_api.py", _B + "models_mgmt/node_pair.py", _B + "models_mgmt/node_cache.py", _B + "models_mgmt/node_router.py", _B + "models_mgmt/runpod.py", _B + "models_mgmt/runpod_api.py", _B + "models_mgmt/runpod_lifecycle.py", _B + "models_mgmt/runpod_auto.py", _B + "latency_stats.py",
             _F + "api/runpod.ts", _F + "features/settings/RunpodSettings.tsx", _F + "features/settings/RunpodLifecycle.tsx",
             _F + "api/inferenceNodes.ts", _F + "api/link.ts", _F + "features/settings/NodeCache.tsx", _F + "features/settings/InferenceNodesSettings.tsx", _F + "api/modelShare.ts", _F + "features/settings/ModelShareSettings.tsx", _B + "model_share/__init__.py", _B + "model_share/__main__.py", _B + "model_share/api.py", _B + "model_share/auditlog.py", _B + "model_share/hashcache.py", _B + "model_share/policy.py", _B + "model_share/server.py", _B + "model_share/settings.py", _F + "api/cloudModels.ts", _F + "features/models/FrontierModelsPanel.tsx"],
       docs=["PLAN-llm-gateway-unification.md", "design-llm-route-optimization.md", "PLAN-frontier-models.md", "design-addon-ai-gateway.md", "design-generic-ai-media-gateway.md"]),
    _f("ai-resources", "AI リソース仲介", "ai", "GPU・メモリの貸し借り（Resource Broker・スケジューラ）", api=["/resources"],
       code=[_B + "resources/**"], docs=["design-ai-resource-broker.md", "models-vram-margin.md"]),
    # ---------------------------------------------------------------- 情報
    _f("board", "分散の掲示板（Noesis が正本）", "info", "各機械の送り箱（手元の SQLite・再送・重複の除去）・書く前の関所（判定シートを読むだけ）・MCP の道具 board_post/read/ask/claim・つまずきの台帳（出来事の指紋・1 日 1 回の送り・関門の添え書き・再発率と添え書きの効果。board/pitfalls.py）。板の正本は Noesis",
       code=[_B + "board/**"], docs=["PLAN-board-and-skills.md", "HANDOFF-board-and-skills.md"]),
    _f("news", "News", "info", "ニュースの収集・要約・読み上げ・ハブ連携・Noesis の窓（変化と食い違い・知識の地図）", api=["/news"],
       code=[_B + "news/**", _F + "pages/News.tsx", _F + "pages/NewsReader.tsx", _F + "pages/NewsSources.tsx", _F + "features/news/**", _F + "api/news.ts", _F + "api/aiTasks.ts", _F + "api/newsNoesis.ts",
             _F + "styles/news.css"],
       docs=["design-news-channel.md"], addons=["news-*"]),
    # ---------------------------------------------------------------- 管理
    _f("apps", "Apps", "system", "登録アプリの起動・停止・ヘルス・システムサービス", api=["/apps", "/appview"],
       code=[_B + "applications/**", _F + "pages/Apps.tsx", _F + "features/apps/**", _B + "schemas/apps.py"]),
    _f("logs", "Logs", "system", "アプリのログの閲覧", api=["/apps/{app_id}/log-sources", "/apps/{app_id}/logs"],
       code=[_B + "logs/**", _F + "pages/Logs.tsx", _F + "features/logs/**"]),
    _f("files", "Files", "system", "ファイルの閲覧・編集・アーカイブ", api=["/files"],
       code=[_B + "files/**", _F + "pages/Files.tsx", _F + "features/files/**"]),
    _f("remote", "Remote", "system", "リモートデスクトップ（guacd）・画面表示の入・切・サーバーモード", api=["/remote", "/settings/remote-desktop", "/settings/display", "/settings/server-mode"],
       code=[_B + "remote_desktop/**", _B + "display_power/**", _B + "server_mode/**", _F + "features/settings/DisplaySettings.tsx", _F + "features/settings/ServerModeSettings.tsx", _F + "pages/Remote.tsx", _F + "features/remote/**", _F + "features/settings/RemoteDesktopSettings.tsx"]),
    _f("system", "System", "system", "機械の状態（CPU・GPU・ディスク・ネットワーク・プロセス）",
       api=["/system/overview", "/system/disk", "/system/network", "/system/processes", "/system/metrics"],
       code=[_B + "monitoring/**", _F + "pages/System.tsx", _F + "features/system/**", _F + "hooks/useMetricsStream.ts", _F + "features/settings/GpuSettings.tsx"]),
    _f("hardware-tuning", "ファン・GPU 調整・電源", "system", "ファン制御・GPU の周波数調整・電源の予約・再起動・停止",
       api=["/system/fan-control", "/system/cpu-fan", "/system/gpu-tuning", "/system/power", "/system/reboot", "/system/shutdown"],
       code=[_B + "monitoring/fan_*.py", _B + "monitoring/cpu_fan.py", _B + "monitoring/gpu_tuning*.py", _B + "monitoring/electricity.py",
             _B + "monitoring/psu.py", _B + "power/**", _B + "maintenance/fan_plant_fit.py", _F + "features/settings/CpuFanSettings.tsx",
             _F + "features/settings/FanCharts.tsx", _F + "features/settings/FanControlSettings.tsx"],
       docs=["design-amd-smart-fan.md"], addons=["system-nct6775"]),
    _f("self-update", "AONEXIS の更新・保守", "system", "本体の更新・バックアップ・watchdog・承認・開発の関門（dev-check・サンドボックス）",
       api=["/system/control-deck-update", "/system/self-status", "/system/backup", "/system/backups", "/system/platform", "/system/approvals"],
       code=[_B + "maintenance/**", _B + "database/**", _F + "features/approvals/**", _F + "features/settings/UpdateHistory.tsx", _F + "features/settings/ExternalBackup.tsx",
             _B + "datahome.py", _B + "sqlite_sync.py", _B + "sqlite_look.py"],
       docs=["development-release-policy.md", "POLICY-autonomous-development.md", "runbook-service-hangs.md", "feature-boot-restore-*.md", "ROADMAP.md",
             "implementation-status.md", "requirements.md", "ISSUES.md", "test-catalog.md", "design-test-harness.md"]),
    _f("standby", "控えと交代", "system", "もう 1 台の AONEXIS を控え（ミラー）にして写しを送り、止まったら交代し、直ったら戻す",
       api=["/standby"], code=[_B + "standby/**", _F + "features/standby/**", _F + "api/standby.ts"], docs=["design-standby.md"]),
    _f("features-registry", "オプション機能の導入", "system", "オプション機能（CLI・ランタイム・ライブラリ）の導入・更新・自動更新と、Job 基盤",
       api=["/features", "/jobs"], code=[_B + "features/**", _B + "jobs/**", _F + "features/settings/FeatureAutoUpdate.tsx"],
       docs=["design-release-bundle-features.md"], addons=["system-zstd", "system-gh"]),
    _f("addons", "Add-on", "system", "Add-on の実行環境・契約・Add-on 用の API・プラグイン",
       api=["/addons", "/addon-borrow", "/addon-inbox", "/addon-lending", "/addon-runtime", "/addon-frame", "/plugins"],
       code=[_B + "addons/**", _B + "addon_runtime/**", _B + "plugins/**", _F + "features/addons/**", _F + "pages/AddonHost.tsx", _F + "api/addon*.ts"],
       docs=["addon-*.md", "design-addon-platform-v2.md", "plugin-sdk.md", "PLAN-agent-production-tools.md"], addons=["media-forge", "sonic-forge", "tale-forge"]),
    _f("distributed-work", "仕事の配り方", "system", "仕事（LLM・Add-on・Nexarch のチーム・コマンド）をどの機械で動かすかと、コマンドの実行をほかの機械へ配る・並べる",
       api=["/placement"], code=[_B + "placement/**", _B + "work/**", _B + "external_drive.py", _B + "addons/work_tools.py", _F + "api/placement.ts", _F + "features/placement/**", _F + "features/settings/WorkPlacementSettings.tsx"],
       docs=["distributed-work.md"]),
    _f("one-desk", "ほかの機械を手元の画面で使う", "system", "ほかの機械のファイル・プロジェクト・会話・端末を、手元の画面でそのまま使う（相手の画面の API を、許可した道だけ通す）。機械の間でファイルとフォルダを写す",
       api=["/at"], code=[_B + "addons/desk.py", _B + "addons/desk_started.py", _B + "addons/desk_marks.py", _B + "addons/desk_seen.py", _B + "http_body.py", _B + "addons/at.py", _B + "addons/desk_copy*.py", _B + "addons/desk_tree.py", _B + "addons/desk_grants.py", _B + "addons/screen.py", _B + "addons/machine_tools.py", _B + "files/tree.py", _F + "features/desk/**",
                          _F + "api/machine.ts", _F + "api/queryClient.ts", _F + "features/machines/**"], docs=["one-desk.md"]),
    _f("diagnostics", "Diagnostics", "system", "不調の診断・負荷の履歴・自己診断", api=["/diagnostics"],
       code=[_B + "diagnostics/**", _F + "pages/Diagnostics.tsx", _F + "features/diagnostics/**"], docs=["diagnostics.md"]),
    _f("route-map", "ルートマップ・機能マップ", "system", "情報の流れの地図と、機能の置き場の地図（コードから作る）", api=["/route-map", "/feature-map"],
       code=[_B + "route_map*.py", _B + "route_verify.py", _B + "feature_map*.py", _F + "pages/RouteMap.tsx", _F + "features/routemap/**"],
       docs=["ROUTE-MAP.md", "ROUTE-MAP-MACOS.md", "FEATURE-MAP.md", "route-consolidation.md"]),
    _f("settings", "Settings", "system", "設定画面と、鍵・トークンの保管", api=["/settings"],
       code=[_B + "settings_keys.py", _F + "pages/Settings.tsx", _F + "features/settings/**", _F + "stores/**"]),
    _f("auth-access", "ログイン・権限・監査", "system", "ログイン・2 要素・パスキー・ユーザーと役割・監査ログ・セキュリティの共通部品",
       api=["/auth", "/users", "/roles", "/audit", "/openapi.json"],
       code=[_B + "auth/**", _B + "access/**", _B + "audit/**", _B + "security/**", _B + "schemas/auth.py", _B + "schemas/access.py", _B + "schemas/passkeys.py",
             _F + "pages/Login.tsx", _F + "features/auth/**", _F + "api/passkeys.ts", _F + "api/hosts.ts"],
       docs=["security-model.md"]),
    _f("alerts", "通知", "system", "通知の種類・ルール・チャンネル・Web Push・ホームの知らせ",
       api=["/alert-channels", "/alert-rules", "/notification-settings", "/push", "/home-notices"],
       code=[_B + "alerts/**", _F + "features/alerts/**"], docs=["design-notification-kinds.md"]),
    # ---------------------------------------------------------------- 基盤
    _f("shell", "画面の骨組み", "system", "Home・ナビゲーション・共通部品（ui・icons・hooks）・API クライアント・ホームの要約（GET /home/summary）",
       api=["/home"],
       code=[_B + "home/**", _F + "pages/Home.tsx", _F + "features/home/**", _F + "features/lux/**", _F + "components/**", _F + "hooks/**", _F + "layouts/**", _F + "lib/**", _F + "styles/**", _F + "constants/**", _F + "types/**",
             _F + "api/client.ts", _F + "api/hooks.ts", _F + "api/homeSummary.ts", _F + "main.tsx", _F + "App.tsx", _F + "navigation*.tsx", _F + "vite-env.d.ts"],
       docs=["ui-ux-guidelines.md", "mobile-layout.md", "design-home-redesign.md"]),
    _f("platform-core", "基盤（起動・設定・DB）", "core", "アプリの起動・設定・DB モデル・共通の API（health・meta）・CLI",
       api=["/health", "/meta", "/"],
       code=[_B + "main.py", _B + "parts.py", _B + "server.py", _B + "guarded.py", _B + "bootstrap.py", _B + "cli.py", _B + "config.py", _B + "elapsed.py", _B + "http_tls.py", _B + "jsonfile.py", _B + "platforms/**", _B + "websocket_tasks.py", _B + "__init__.py",
             _B + "models/**", _B + "schemas/__init__.py", _B + "schemas/terminal_automation.py", _B + "schemas/commander.py", _B + "schemas/project_lab.py"],
       docs=["architecture.md", "design-one-code.md", "implementation-plan.md", "PLAN-integrated-knowledge.md", "HANDOFF-ai-commander.md", "research-model-catalog-*.md", "research-models-*.md"]),
    _f("web-egress", "外への取得（Web 収集）", "core", "外への HTTP の関所（egress・SSRF の守り）と Web の取得・抽出・サイトの巡回",
       api=["/web-collector"],
       code=[_B + "web_collector/**", _F + "api/webCollector.ts", _F + "features/knowledge/web/**", _F + "features/settings/WebReadingSettings.tsx"], docs=["PLAN-web-collector.md", "HANDOFF-web-collector.md", "research-web-collector.md"],
       addons=["web-*", "searxng", "rustxng", "playwright-browsers", "system-ocr"]),
)


@dataclass(frozen=True)
class Gap:
    reason: str
    issue: str  # 直す担当の課題


# 既知の例外。キーは (対象, 検査の名前)。直ったら消す（残っていると不合格になる。route_verify.KNOWN_GAPS と同じ作り）。
KNOWN_GAPS: dict[tuple[str, str], Gap] = {}


@dataclass
class Finding:
    target: str
    check: str
    ok: bool
    detail: str
    known: bool = False
    gap: Gap | None = None


# ------------------------------------------------------------------ glob（`**` は階層をまたぐ・`*` は 1 階層の中）

@lru_cache(maxsize=None)
def _regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def glob_match(pattern: str, path: str) -> bool:
    return bool(_regex(pattern).match(path))


def specificity(pattern: str) -> int:
    """ワイルドカードでない文字の数。多いほど具体的（`backend/app/workflows/chat_*.py` は `backend/app/workflows/**` に勝つ）。"""
    return len(pattern.replace("*", ""))


def owners(path: str, field_name: str = "code") -> list[Feature]:
    """ファイルの持ち主。最も具体的な指定が勝つ。同じ具体さで複数の機能が当たったら、その全部（= 衝突）を返す。"""
    best, found = -1, []
    for feature in FEATURES:
        for pattern in getattr(feature, field_name):
            if glob_match(pattern, path):
                spec = specificity(pattern)
                if spec > best:
                    best, found = spec, [feature]
                elif spec == best and feature not in found:
                    found.append(feature)
    return found


def owner_of(path: str, field_name: str = "code") -> Feature | None:
    found = owners(path, field_name)
    return found[0] if found else None


def api_owners(path: str) -> list[Feature]:
    """/api/v1 の後の経路の持ち主。長い前方一致が勝つ（区切りは / 単位）。"""
    best, found = -1, []
    for feature in FEATURES:
        for prefix in feature.api:
            if path == prefix or (prefix != "/" and path.startswith(prefix + "/")):
                if len(prefix) > best:
                    best, found = len(prefix), [feature]
                elif len(prefix) == best and feature not in found:
                    found.append(feature)
    return found


# ------------------------------------------------------------------ コードから集める

SKIP_DIRS = {"__pycache__", "node_modules", ".pytest_cache"}


def _walk(root: Path, suffixes: tuple[str, ...]) -> list[str]:
    out = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in suffixes and not (set(path.relative_to(REPO).parts) & SKIP_DIRS):
            out.append(path.relative_to(REPO).as_posix())
    return out


def backend_files() -> list[str]:
    return _walk(REPO / "backend" / "app", (".py",))


def frontend_files() -> list[str]:
    return _walk(REPO / "frontend" / "src", (".ts", ".tsx", ".css", ".json"))


def doc_files() -> list[str]:
    return [f"docs/{p.name}" for p in sorted((REPO / "docs").glob("*")) if p.is_file()]


def _walk_routes(routes, prefix: str, sink: list[tuple[str, str, str]]) -> None:
    for route in routes:
        if hasattr(route, "original_router"):
            _walk_routes(route.original_router.routes, prefix + (route.include_context.prefix or ""), sink)
        elif hasattr(route, "endpoint"):
            try:
                rel = Path(inspect.getsourcefile(route.endpoint) or "").resolve().relative_to(REPO).as_posix()
            except (ValueError, TypeError):
                continue  # リポジトリの外（FastAPI 自身の /openapi.json など）
            for method in sorted(getattr(route, "methods", None) or ()):
                if method != "HEAD":
                    sink.append((method, prefix + route.path, rel))
        elif hasattr(route, "routes"):
            _walk_routes(route.routes, prefix, sink)


def collect_api() -> list[dict]:
    """FastAPI に登録された実際の経路（メソッド・パス・実装のファイル）。同じ（メソッド・パス）が複数あれば `count` に数を持つ。
    環境の設定で付く道（OpenCode など）は、付いていなくても地図に載せる。"""
    from app.main import app

    found: list[tuple[str, str, str]] = []
    _walk_routes(app.routes, "", found)
    have = {(m, p) for m, p, _ in found}
    for module in ("app.integrations.opencode.router", "app.addons.agent_mcp"):
        try:
            router = __import__(module, fromlist=["router"]).router
        except Exception:  # noqa: BLE001 - 読めない道は地図に載せられないだけ
            continue
        extra: list[tuple[str, str, str]] = []
        _walk_routes(router.routes, API_PREFIX, extra)
        found += [row for row in extra if (row[0], row[1]) not in have]
    rows: dict[tuple[str, str], dict] = {}
    for method, path, rel in found:
        if path.startswith(API_PREFIX + "/"):
            short = path[len(API_PREFIX):]
        elif path.startswith(OUTSIDE_API):
            short = path
        else:
            continue
        row = rows.setdefault((method, short), {"method": method, "path": short, "file": rel, "count": 0})
        row["count"] += 1
    return sorted(rows.values(), key=lambda r: (r["path"], r["method"]))


def _app_components(text: str) -> dict[str, str]:
    """App.tsx の import から、コンポーネント名 → ファイル（リポジトリからの相対）。"""
    found: dict[str, str] = {}
    for name, rel in re.findall(r"""const\s+(\w+)\s*=\s*lazy(?:Page)?(?:<[^>]*>)?\(\s*(?:async\s*)?\(\)\s*=>\s*import\("([^"]+)"\)""", text):
        found[name] = rel
    for name, rel in re.findall(r"""import\s+(\w+)\s+from\s+"([^"]+)\"""", text):
        found.setdefault(name, rel)
    out = {}
    for name, rel in found.items():
        if not rel.startswith("."):
            continue
        base = str((REPO / "frontend" / "src" / rel).resolve())
        for suffix in (".tsx", ".ts", "/index.tsx"):
            if Path(base + suffix).exists():
                out[name] = Path(base + suffix).relative_to(REPO).as_posix()
                break
    return out


def collect_screens() -> list[dict]:
    """画面（App.tsx の route 表）。パス・ページのファイル。ナビゲーションの名前とまとまり（navigation.tsx）を添える。"""
    text = (REPO / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    files = _app_components(text)
    nav: dict[str, tuple[str, str]] = {}
    nav_text = (REPO / "frontend" / "src" / "navigation.tsx").read_text(encoding="utf-8")
    for to, group, label in re.findall(r"""\{\s*to:\s*"([^"]+)",\s*group:\s*"(\w+)",\s*label:\s*([^,]+),""", nav_text):
        nav[to] = (group, label.strip().strip('"'))
    screens: list[dict] = []
    for line in text.splitlines():
        match = re.search(r"""path:\s*"([^"]+)",\s*element:\s*(.*)""", line)
        index = re.search(r"""index:\s*true,\s*element:\s*(.*)""", line)
        if not match and not index:
            continue
        path = "/" if index else match.group(1)
        rest = index.group(1) if index else match.group(2)
        if path in ("*",):
            continue
        component = next((c for c in re.findall(r"<([A-Z]\w*)", rest) if c in files), "")
        if not component:
            continue  # 別の画面への転送（Navigate・Redirect）だけ
        full = path if path.startswith("/") else "/" + path
        group, label = nav.get(full, ("", ""))
        screens.append({"path": full, "file": files[component], "group": group, "label": label})
    return screens


def collect_registry() -> list[str]:
    from app.features.registry import FEATURES as REGISTRY

    # 持ち主の PC にだけ現れる非公開の拡張機能（private_catalog.py）は数えない。公開のこの地図に名前を書けないので、
    # 数えると持ち主の画面でだけ「機能マップにずれ」と出る
    return sorted(name for name, spec in REGISTRY.items() if not spec.get("private_repo"))


def _test_features(text: str) -> dict[str, int]:
    """backend の試験が触る機能（import しているモジュールの持ち主ごとの参照数）。"""
    counts: dict[str, int] = {}
    for dotted in re.findall(r"\bapp\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)", text):
        parts = dotted.split(".")
        owner = None
        while parts and owner is None:
            base = "backend/app/" + "/".join(parts)
            for candidate in (base + ".py", base + "/__init__.py"):
                if (REPO / candidate).exists():
                    owner = owner_of(candidate)
                    break
            parts = parts[:-1]
        if owner is not None:
            counts[owner.id] = counts.get(owner.id, 0) + 1
    return counts


def _screen_regex(path: str) -> re.Pattern:
    body = re.sub(r"\\:\w+", "[^/]+", re.escape(path))
    return re.compile("^" + body.replace(r"\*", ".*") + "$")


def collect_tests(screens: list[dict]) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str], list[str]]:
    """機能ごとの試験（backend・E2E）と、持ち主が決まらなかった試験。"""
    backend: dict[str, list[str]] = {}
    unmatched_b: list[str] = []
    for path in sorted((REPO / "backend" / "tests").glob("test_*.py")):
        counts = _test_features(path.read_text(encoding="utf-8", errors="replace"))
        if len(counts) > 1:
            counts.pop("platform-core", None)
        if not counts:
            unmatched_b.append(path.name)
            continue
        top = max(counts.values())
        for fid, n in counts.items():
            if n * 2 >= top:
                backend.setdefault(fid, []).append(path.name)
    patterns = [(_screen_regex(s["path"]), s) for s in screens]
    e2e: dict[str, list[str]] = {}
    unmatched_e: list[str] = []
    for path in sorted((REPO / "frontend" / "e2e").glob("*.spec.ts")):
        text = path.read_text(encoding="utf-8", errors="replace")
        hit: set[str] = set()
        for url in re.findall(r"""(?:goto|openPage|visit)\(\s*[`"']([^`"'?#$]*)""", text):
            url = url if url.startswith("/") else "/" + url
            for regex, screen in patterns:
                if regex.match(url.rstrip("/") or "/"):
                    owner = owner_of(screen["file"])
                    if owner and owner.id != "shell":
                        hit.add(owner.id)
                    break
        if not hit:
            hit = {f.id for f in FEATURES if f.id != "shell" and path.name.startswith(f.id + "-")}
        if not hit:
            unmatched_e.append(path.name)
        for fid in hit:
            e2e.setdefault(fid, []).append(path.name)
    return backend, e2e, unmatched_b, unmatched_e


def route_map_routes() -> dict[str, list[dict]]:
    """ルートマップのルートの持ち主（owner のファイルから）。"""
    out: dict[str, list[dict]] = {}
    for route in route_map.ROUTES:
        ids = {o.id for o in (owner_of(p) for p in route.owner) if o}
        for fid in sorted(ids):
            out.setdefault(fid, []).append({"id": route.id, "area": route.area, "label": route.carries})
    return out


# ------------------------------------------------------------------ 組み立てと検査

def build(*, api: list[dict] | None = None) -> dict:
    api = collect_api() if api is None else api
    screens = collect_screens()
    registry = collect_registry()
    bfiles, ffiles = backend_files(), frontend_files()
    rows = {f.id: {"id": f.id, "label": f.label, "group": f.group, "summary": f.summary, "screens": [], "api": [], "files": [], "tests": [],
                   "e2e": [], "docs": [], "routes": [], "addons": []} for f in FEATURES}
    problems: list[Finding] = []

    def add(target: str, check: str, detail: str) -> None:
        problems.append(Finding(target, check, False, detail))

    ids = [f.id for f in FEATURES]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        add(dup, "feature_duplicate", "機能の id が重複しています")
    for feature in FEATURES:
        if feature.group not in GROUPS:
            add(feature.id, "group", f"まとまり {feature.group} は GROUPS にありません")

    for row in api:
        found = api_owners(row["path"])
        entry = f"{row['method']} {row['path']}"
        if not found:
            add(entry, "api_unassigned", f"どの機能にも属さない API です（実装 {row['file']}）。FEATURES のどれかの api に経路を足す")
            continue
        if len(found) > 1:
            add(entry, "api_ambiguous", "2 つの機能が同じ長さで同じパスを持っています: " + "・".join(f.id for f in found))
            continue
        if row["count"] > 1:
            add(entry, "api_duplicate", f"同じメソッド・パスが {row['count']} 回登録されています（後ろの登録は効かない）")
        rows[found[0].id]["api"].append({"method": row["method"], "path": row["path"], "file": row["file"]})

    for screen in screens:
        found = owners(screen["file"])
        if not found:
            add(screen["path"], "screen_unassigned", f"どの機能にも属さない画面です（{screen['file']}）")
        elif len(found) > 1:
            add(screen["path"], "screen_ambiguous", "2 つの機能が同じ画面のファイルを持っています: " + "・".join(f.id for f in found))
        else:
            rows[found[0].id]["screens"].append(screen)
            if screen["group"] and screen["group"] != found[0].group:
                add(screen["path"], "nav_group", f"ナビゲーションのまとまり（{screen['group']}）と機能 {found[0].id} のまとまり（{found[0].group}）が違います")

    for path in bfiles + ffiles:
        found = owners(path)
        if not found:
            add(path, "file_unassigned", "どの機能にも属さないファイルです（FEATURES の code に足す）")
        elif len(found) > 1:
            add(path, "file_conflict", "2 つの機能が同じ具体さでこのファイルを持っています: " + "・".join(f.id for f in found))
        else:
            rows[found[0].id]["files"].append(path)

    for name in registry:
        hits = [(specificity(p), f) for f in FEATURES for p in f.addons if glob_match(p, name)]
        best = max((s for s, _ in hits), default=-1)
        found = sorted({f.id for s, f in hits if s == best})
        if not found:
            add(name, "addon_unassigned", "どの機能にも属さないオプション機能です（FEATURES の addons に足す）")
        elif len(found) > 1:
            add(name, "addon_ambiguous", "2 つの機能が同じオプション機能を持っています: " + "・".join(found))
        else:
            rows[found[0]]["addons"].append(name)

    docs = doc_files()
    unassigned_docs = []
    for doc in docs:
        found = owners(doc.removeprefix("docs/"), "docs")
        if len(found) == 1:
            rows[found[0].id]["docs"].append(doc)
        elif len(found) > 1:
            add(doc, "doc_ambiguous", "2 つの機能が同じ資料を持っています: " + "・".join(f.id for f in found))
        else:
            unassigned_docs.append(doc)

    tests_b, tests_e, un_b, un_e = collect_tests(screens)
    for fid, names in tests_b.items():
        rows[fid]["tests"] = [f"backend/tests/{n}" for n in names]
    for fid, names in tests_e.items():
        rows[fid]["e2e"] = [f"frontend/e2e/{n}" for n in names]
    for fid, items in route_map_routes().items():
        rows[fid]["routes"] = items

    # 古くなった分類（何にも当たらない指定）
    api_paths = {r["path"] for r in api}
    all_files = set(bfiles) | set(ffiles)
    doc_names = [d.removeprefix("docs/") for d in docs]
    for feature in FEATURES:
        for prefix in feature.api:
            if prefix != "/" and not any(p == prefix or p.startswith(prefix + "/") for p in api_paths):
                add(f"{feature.id}:{prefix}", "stale_api", "この経路に当たる API がありません（古い指定。消す）")
        for pattern in feature.code:
            if not any(glob_match(pattern, p) for p in all_files):
                add(f"{feature.id}:{pattern}", "stale_code", "このパターンに当たるファイルがありません（古い指定。消す）")
        for pattern in feature.docs:
            if not any(glob_match(pattern, d) for d in doc_names):
                add(f"{feature.id}:{pattern}", "stale_docs", "このパターンに当たる資料がありません（古い指定。消す）")
        for pattern in feature.addons:
            if not any(glob_match(pattern, n) for n in registry):
                add(f"{feature.id}:{pattern}", "stale_addons", "このパターンに当たるオプション機能がありません（古い指定。消す）")

    findings = _apply_known(problems)
    features = []
    for row in rows.values():
        for key in ("files", "tests", "e2e", "docs", "addons"):
            row[key] = sorted(set(row[key]))
        row["api"].sort(key=lambda r: (r["path"], r["method"]))
        features.append(row)
    return {
        "features": features,
        "groups": [{"id": k, "label": v} for k, v in GROUPS.items()],
        "stats": {"features": len(features), "api": len(api), "screens": len(screens), "files": len(bfiles) + len(ffiles),
                  "docs": len(docs), "addons": len(registry), "routes": len(route_map.ROUTES)},
        "unassigned": {
            "api": [f.target for f in findings if f.check == "api_unassigned"],
            "screens": [f.target for f in findings if f.check == "screen_unassigned"],
            "files": [f.target for f in findings if f.check == "file_unassigned"],
            "addons": [f.target for f in findings if f.check == "addon_unassigned"],
            "docs": unassigned_docs, "tests": un_b, "e2e": un_e,
        },
        "problems": [{"target": f.target, "check": f.check, "detail": f.detail, "known": f.known,
                      "reason": f.gap.reason if f.gap else ""} for f in findings],
    }


def _apply_known(findings: list[Finding], known: dict | None = None) -> list[Finding]:
    known = KNOWN_GAPS if known is None else known
    seen = set()
    for f in findings:
        key = (f.target, f.check)
        if key in known:
            f.known, f.gap = True, known[key]
            seen.add(key)
    for key in known:
        if key not in seen:
            findings.append(Finding(key[0], key[1], False, "KNOWN_GAPS に残っているが、もう不合格ではありません（直ったので KNOWN_GAPS から消してください）"))
    return findings


def failures(data: dict) -> list[dict]:
    return [p for p in data["problems"] if not p["known"]]


# ------------------------------------------------------------------ 文書

def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _dirs(files: list[str]) -> str:
    """ファイルの一覧を、同じ階層ごとにまとめた短い表記にする（`backend/app/news/`（43）など）。"""
    groups: dict[str, int] = {}
    for path in files:
        parent = path.rpartition("/")[0] + "/"
        groups[parent] = groups.get(parent, 0) + 1
    return "、".join(f"`{d}`（{n}）" for d, n in sorted(groups.items()))


def render(data: dict | None = None) -> str:
    data = build() if data is None else data
    stats, un = data["stats"], data["unassigned"]
    lines = [
        "# 機能の地図（機能マップ）",
        "",
        "**このファイルは `./deck.sh feature-map` が `backend/app/feature_map.py` とコードから作る。手で編集しない**（`./deck.sh feature-map --check` と dev-check が古さを見る）。",
        "機能を足す・探すときは、先にここで「同じ仕事をするものが既にあるか」を引く（`AGENTS.md` の「ルートマップを必ず参照」）。",
        "画面・API・ファイル・オプション機能がどの機能にも属さない、2 つの機能が同じパスを持つ、などは `./deck.sh feature-map --check`（dev-check の 1 項目）が落とす。",
        "関数単位の地図は作らない。同じ内容は画面（ルートマップの「機能」）と `GET /api/v1/feature-map` でも引ける。",
        "",
        f"- 機能: {stats['features']} 件、画面: {stats['screens']} 本、API: {stats['api']} 本、ファイル: {stats['files']} 件、資料: {stats['docs']} 件、"
        f"オプション機能: {stats['addons']} 件、ルートマップのルート: {stats['routes']} 本",
        f"- どの機能にも属さない: API {len(un['api'])}・画面 {len(un['screens'])}・ファイル {len(un['files'])}・オプション機能 {len(un['addons'])}"
        f"（資料 {len(un['docs'])}・backend の試験 {len(un['tests'])}・E2E {len(un['e2e'])} は持ち主が決まらないだけで不合格にしない）",
        "",
    ]
    known = [p for p in data["problems"] if p["known"]]
    if known:
        lines += ["既知の例外（`feature_map.KNOWN_GAPS`。直ったら消す）:", ""]
        lines += [f"- `{p['target']}` {p['check']}: {p['reason']}" for p in known]
        lines.append("")
    for group in data["groups"]:
        rows = [f for f in data["features"] if f["group"] == group["id"]]
        if not rows:
            continue
        lines += [f"## {group['label']}", "", "| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |", "|---|---|---|---|---|---|---|---|"]
        for f in rows:
            screens = "<br>".join(f"`{s['path']}`" for s in f["screens"]) or "-"
            lines.append(f"| {_cell(f['label'])}（`{f['id']}`） | {screens} | {len(f['api'])} | {len(f['files'])} | {len(f['tests'])} | {len(f['e2e'])} | {len(f['docs'])} | {len(f['routes'])} |")
        lines.append("")
    lines += ["## 機能ごと", ""]
    for f in data["features"]:
        lines += [f"### {f['label']}（`{f['id']}`）", "", f"{GROUPS[f['group']]}。{f['summary']}", ""]
        if f["screens"]:
            lines.append("- 画面: " + "、".join(f"`{s['path']}`（`{s['file']}`）" for s in f["screens"]))
        if f["api"]:
            grouped: dict[str, int] = {}
            for row in f["api"]:
                key = "/".join(row["path"].split("/")[:3]) or "/"
                grouped[key] = grouped.get(key, 0) + 1
            lines.append(f"- API（{len(f['api'])} 本）: " + "、".join(f"`{k}`（{n}）" for k, n in sorted(grouped.items())))
        if f["files"]:
            lines.append(f"- ファイル（{len(f['files'])} 件）: " + _dirs(f["files"]))
        if f["tests"]:
            lines.append(f"- 試験（backend {len(f['tests'])} 件）: " + "、".join(f"`{Path(t).name}`" for t in f["tests"]))
        if f["e2e"]:
            lines.append(f"- E2E（{len(f['e2e'])} 件）: " + "、".join(f"`{Path(t).name}`" for t in f["e2e"]))
        if f["docs"]:
            lines.append("- 資料: " + "、".join(f"`{d}`" for d in f["docs"]))
        if f["routes"]:
            lines.append(f"- ルートマップ（{len(f['routes'])} 本）: " + "、".join(f"`{r['id']}`" for r in f["routes"]))
        if f["addons"]:
            lines.append("- オプション機能: " + "、".join(f"`{a}`" for a in f["addons"]))
        lines.append("")
    lines += ["## 持ち主が決まらないもの（不合格にはしない）", ""]
    for key, title in (("docs", "資料"), ("tests", "backend の試験（`app.` を import していない）"), ("e2e", "E2E（画面を開かず、名前でも決まらない）")):
        items = un[key]
        lines.append(f"- {title}（{len(items)}）: " + ("、".join(f"`{i}`" for i in items) or "なし"))
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    data = build()
    if "--check" in argv:
        bad = failures(data)
        for p in bad:
            print(f"不合格 {p['check']} {p['target']}: {p['detail']}")
        for p in data["problems"]:
            if p["known"]:
                print(f"既知 {p['check']} {p['target']}: {p['reason']}")
        stale = (not DOC.exists()) or DOC.read_text(encoding="utf-8") != render(data)
        if stale:
            print("不合格 doc_stale docs/FEATURE-MAP.md: 生成物が古い（`./deck.sh feature-map` で作り直す）")
        stats = data["stats"]
        known_n = len([p for p in data["problems"] if p["known"]])
        print(f"機能 {stats['features']} 件 / API {stats['api']} 本 / 既知の例外 {known_n} 件 / 新しい不合格 {len(bad) + int(stale)} 件")
        ok = not bad and not stale
        print("合格" if ok else "不合格")
        return 0 if ok else 1
    DOC.write_text(render(data), encoding="utf-8")
    print(f"wrote {DOC.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
