"""情報の伝達ルートの、Mac での形。地図の正本は route_map.py のまま、同じ id に「Mac ではどうなるか」だけを足す。

- LINES は route_map.ROUTES の全部の id を必ず 1 行ずつ持つ。書き忘れ・消し忘れは validate() と `./deck.sh route-verify` が落とす
  （「書いていなければ同じ」にすると、足した線を Mac で見ていないことに気づけないため）。
- ONLY は Mac だけにある線。形は route_map.Route と同じ。
- 証拠（実際に動かした・試験が通った）は手で書かない。`deploy/macos/check-routes.py --tests --record` が route_map_macos_evidence.json へ書き、
  ここで読む。記録の無い線は「コードを読んだだけ」。
- 文書 docs/ROUTE-MAP-MACOS.md は `./deck.sh route-map` が一緒に作る。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app import route_map
from app.route_map import Node, Route

DOC = route_map.REPO / "docs" / "ROUTE-MAP-MACOS.md"
EVIDENCE = Path(__file__).with_name("route_map_macos_evidence.json")

KINDS = {
    "same": "同じ",
    "replaced": "置き換え",
    "wip": "作業中",
    "absent": "Mac には無い",
    "only": "Mac だけ",
}
GUARD_STATES = {"same": "Linux と同じ", "weaker": "Linux より弱い", "none": "まだ無い"}
LEVELS = {
    "ran": "実際に動かした",
    "tested": "試験が通った",
    "read": "コードを読んだだけ",
    "failed": "通らない",
}


@dataclass(frozen=True)
class Line:
    """1 本の線の Mac での形。

    how: 置き換え・作業中は Mac での仕組み、Mac に無い線はその理由。
    owner・marker: 置き換えを受け持つファイルと、その中に必ずある目印（消えたら検証が落ちる）。
    guard: 守りが Linux と同じだけ効くか（GUARD_STATES）。違うなら guard_note に、何が違うか。
    gap: コードを読んで分かった、Mac で働かない所。
    screen: Mac に無い線について、画面がどうするか（理由を出す・出さない）を決めている所と、その目印。無いのは、理由を出せていない線。
    screen_note: 画面で利用者に見えること。
    tests: この線を見ている試験のファイル（backend/tests の名前）。
    """
    kind: str
    how: str = ""
    owner: tuple[str, ...] = ()
    marker: str = ""
    guard: str = "same"
    guard_note: str = ""
    gap: str = ""
    screen: tuple[str, str] | None = None
    screen_note: str = ""
    tests: tuple[str, ...] = ()


_TOOL = "backend/app/platforms/mac_tool.py"
_BOX_WEAK = ("書ける場所・読めない場所・つなげる相手は、Linux と同じく OS が断る。弱いのは次の 5 つ。メモリと子の数は 0.5 秒ごとに見て、超えた後で止める。"
             "127.0.0.1 はこの Mac と共有で、箱が待つ口はほかのアプリからも見える（AONEXIS が使う番号を箱が取ることはできない）。"
             "0.0.0.0 などで外へ待つ箱は、見つけてから止める。同じ利用者のほかのプロセスの引数と環境変数を、箱の中から読める。ほかの箱のものも読める"
             "（どちらも macOS に断る手段が無いので、AONEXIS の側が鍵をそこに残さない）")


def _same(*tests: str, gap: str = "") -> Line:
    return Line("same", tests=tuple(f"test_{t}" for t in tests), gap=gap)


def _box(how: str, *tests: str, guard_note: str = "", gap: str = "", owner: str = _TOOL, marker: str = "_podman_run") -> Line:
    """箱（podman と systemd の隔離）で守る線。Mac では sandbox-exec の箱で動かす。弱い所は全部の線で同じなので、ここに 1 度だけ書く。"""
    return Line("replaced", how, (owner,), marker, "weaker", guard_note + _BOX_WEAK,
                tests=tuple(f"test_{t}" for t in ("mac_sandbox", *tests)), gap=gap)


_UNITS = "backend/app/platforms/launchd_units.py"
_MAC = "backend/app/platforms/macos.py"
_NO_INSTALL = {"screen": ("backend/app/features/host_support.py", "Mac では使えません"), "screen_note": "機能と拡張に「Mac では使えません」と出て、導入のボタンは出ない"}
_LINUX_ENGINE = "エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない"
_POLICY = "backend/app/models_mgmt/runtime_policy.py"
_HIDDEN = "入っていないので、選ぶ所に出ない"
_USB_HIDDEN = {"screen": ("frontend/src/features/workflows/ProjectUsb.tsx", "devices.length"), "screen_note": "機器が 1 台も見つからないので、選ぶ所に出ない"}

LINES: dict[str, Line] = {
    # ---- 画面・API
    "ui-browser": _same("route_map", "security_small_holes"),
    "ui-api-core": Line("replaced", "Apps の起動・停止は launchd（com.controldeck.unit.*）。Files の拒否の場所は、大文字小文字と濁点の書き方をそろえて比べ、Mac の鍵束・ログイン時に動く場所・"
                        "ブラウザやメールの中身も加える", (_UNITS,), "bootstrap", tests=("test_app_health", "test_macos_ops"),
                        gap="Logs に systemd の journal は出ない（アプリの stdout・stderr は読める）"),
    "ui-api-route-maps": _same("route_map", "feature_map"),
    "ui-api-models": _same("runtime_catalog", "model_catalog_models", "model_fit_admission", "llama_runtime"),
    "ui-api-features": _same("features", "feature_categories", "addon_registry"),
    "ui-api-chat": _same("chat_tools", "chat_queue", "chat_memory"),
    "ui-api-companion": _same("companion_registry", "companion_model"),
    "companion-usb-provision": Line("absent", "USB の口を Linux の /sys から探す作りで、Mac の口（/dev/cu.*）をまだ探せない",
                                    screen=("frontend/src/features/settings/CompanionSettings.tsx", "この機械では USB から登録できません"),
                                    screen_note="「この機械では USB から登録できません（番号で登録してください）」と出る"),
    "companion-device-api": _same("companion_assistant_path", "companion_model"),
    "companion-apps-github": _same("companion_registry"),
    "companion-device-llm": _same("companion_model", "companion_assistant_path"),
    "companion-device-web": _same("companion_assistant_path"),
    "companion-device-noesis": _same("news_noesis_view"),
    "ui-api-workflows": _same("workflows", "workflow_nodes_v2", "flow_app"),
    "ui-api-knowledge": _same("knowledge_upload", "knowledge_documents", "knowledge_trash"),
    "asst-knowledge-tools": _same("knowledge_documents", "protection", "chat_tools"),
    "asst-memory": _same("chat_memory", "protection"),
    "news-knowledge-write": _same("news_rag_llm", "ingest_stage1"),
    "wf-rag-nodes": _same("protection", "workflow_nodes_v2"),
    "search-unified": _same("unified_search", "access_gate_scenes"),
    "knowledge-access-categories": _same("access_gate_scenes", "policy_sheet"),
    "llm-search-translate": _same("unified_search"),
    "ui-api-news": _same("news_noesis_view", "news_images_presets"),
    "knowledge-atlas-llm": _same("atlas_queue", "atlas_worker"),
    "ui-api-translate": _same("doc_translate", "translate_queue"),
    "ui-api-monitor": Line("replaced", "CPU・メモリ・GPU・温度は psutil と ioreg から読む。電源の予約と、診断の常駐サービスは launchd から", (_MAC,), "ioreg",
                           tests=("test_metrics_stream", "test_metrics_history", "test_alerts", "test_macos_ops"), gap="ファンの操作は使えない（macOS が受け持つ）"),
    "ui-api-opencode": _same("opencode_workflow", "opencode_roles"),
    "ui-api-keys": _same("settings_keys", "keystore"),
    "ui-terminal-ws": _same("event_loop_offload"),
    # ---- LLM
    "llm-gw-opencode": _same("llm_gateway", "opencode_child_models"),
    "llm-gw-assistant": _same("chat_memory", "offline_research", "opencode_confidential_boundary"),
    "llm-gw-workflows": _same("workflows", "workflow_llm_autoload"),
    "llm-gw-news": _same("news_rag_llm", "news_hub_link"),
    "llm-gw-alerts": _same("addon_health"),
    "llm-gw-noesis": _same("news_hub_link", "gateway_status"),
    "llm-gw-api": _same("local_llm_gateway", "gateway_status", "cloud_models"),
    "llm-internal-features": _same("knowledge_essence", "patent_judge", "runtime_provider"),
    "llm-visual-review": _same("visual_review", gap="作業場の箱の中では Chrome を動かせないので、箱の中で撮った絵は関門に渡せない"),
    "llm-addon-ai": _same("addon_runtime_ai", "addon_retrieval_ai", "generation_provenance"),
    "project-lab-cast-addons": _same("project_lab_cast"),
    "addon-inbox": _same("addon_inbox"),
    "ui-addon-inbox": _same("addon_inbox"),
    "addon-borrow": _same("addon_borrowing"),
    "ui-addon-borrow": _same("addon_borrowing"),
    "work-run": _same("work_run"),
    "desk-copy": _same("desk_copy", "files_tree"),
    "desk-copy-lend": _same("desk_copy", "files_tree"),
    "ui-desk-copy": _same("desk_copy"),
    "ui-placement": _same("placement"),
    "addon-delegation": _same("addon_delegation"),
    "addon-lending": _same("addon_lending"),
    "work-lend": _same("lent_work"),
    "desk-lend": _same("desk"),
    "desk-far": _same("desk"),
    "work-box": _box("写しと箱の /tmp だけに書ける箱。別の名前（/aonexis-work）でつなぐ仕組みは無いので、実際の場所を伝え、支度の venv の中の道も書き直す", "work_box", marker="renamed[target] = source",
                     guard_note="支度は、読み取り専用で重ねる代わりに、中身を共有した写し（APFS の clone）で渡す。"),
    "addon-lending-admin": _same("addon_lending"),
    "link-window": _same("link_offer"),
    "link-pair": _same("link_offer"),
    "link-join": _same("link_join"),
    "link-back": _same("link_back"),
    "power-lend": Line("replaced", "眠らせるのは pmset、電源を切るのは System Events（初回だけ、この Mac の画面で許可が要る）", (_MAC,), "sleepnow",
                       tests=("test_link_offer",)),
    "standby-send": _same("standby_copy", "standby_roles"),
    "standby-receive": _same("standby_copy", "standby_roles"),
    "standby-admin": _same("standby_roles", "standby_swap", "standby_leftover"),
    "project-lab-cast-llm": _same("project_lab_cast"),
    "llm-addon-ai-runtime": _same("addon_runtime_ai", "splash_runtime"),
    "llm-direct-local": _same("llm_admission", "confidential_local_only", "chat_local"),
    "llm-local-llama": Line("replaced", "systemd の unit の代わりに launchd で llama-server（Metal）を起動・停止する", (_UNITS,), "bootout",
                            tests=("test_llama_runtime", "test_local_llm_gateway")),
    "llm-local-strata": Line("absent", _LINUX_ENGINE, screen=(_POLICY, "if strata_installed:"), screen_note=_HIDDEN),
    "llm-local-maya": Line("absent", _LINUX_ENGINE, screen=(_POLICY, 'if maya_state["installed"]:'), screen_note=_HIDDEN),
    "llm-local-radiance": Line("absent", _LINUX_ENGINE, screen=(_POLICY, "module.installed"), screen_note=_HIDDEN),
    "llm-local-sly": Line("absent", _LINUX_ENGINE, screen=(_POLICY, "module.installed"), screen_note=_HIDDEN),
    "llm-steamos-node": _same("node_status", "node_base_url_guard"),
    "node-agent-dist": _same(),
    "node-agent-ops": _same("node_ops"),
    "node-pair": _same("node_pair"),
    "node-board-events": _same("node_ops", "board"),
    "llm-node-gateway": _same("inference_nodes", "chat_hand_node_models"),
    "llm-gw-infer": _same("gateway_infer"),
    "llm-node-egress": _same("inference_nodes", "node_base_url_guard"),
    "model-share-http": _same("model_share"),
    "node-model-fetch": _same("node_cache", "model_node_only"),
    "model-share-settings": Line("replaced", "入・切は launchd の起動・停止。指示書は、入にするときに本体が書く。設定の画面は同じ", (_UNITS,), "bootstrap",
                                 tests=("test_model_share",)),
    "llm-node-wake": _same("node_wake"),
    "llm-node-homehub": _same("node_wake_homehub"),
    "llm-node-registry": _same("inference_nodes", "node_base_url_guard"),
    "runpod-inference": _same("runpod", "runpod_engines"),
    "runpod-auto": _same("runpod_auto"),
    "runpod-egress": _same("runpod_lifecycle", "runpod"),
    "runpod-catalog": _same("runpod_catalog"),
    "nexarch-runpod-server": _same("runpod"),
    "runpod-settings": _same("runpod", "settings_keys"),
    "runpod-lifecycle": _same("runpod_lifecycle"),
    "llm-cloud": _same("cloud_models", "content_guard", "gateway_cloud_stream_cleanup"),
    "llm-cloud-egress": _same("cloud_models", "cloud_spend_cache"),
    "llm-provider-egress": _same("runtime_provider", "protection"),
    "llm-news-cpu": _same("news_cpu_llm"),
    "llm-ocw-ocr-cpu": _same("ocw_push"),
    "llm-trace-record": _same("llm_trace", "load_history"),
    # ---- AI アシスタント
    "asst-opencode-serve": _box("OpenCode の会話のサーバーを sandbox-exec の箱で起こす。箱が作れないときは、箱なしで動かさずに断る", "opencode_chat_server", "guard_opencode_box", owner="backend/app/integrations/opencode/chat_server.py", marker="host.tool("),
    "asst-opencode-tui": _same("opencode_tui_resume"),
    "asst-run-inline": _same("terminal_run"),
    "asst-runtime-config": _same("opencode_workflow", "assistant_github"),
    "asst-mcp-bridge": _same("addon_agent_mcp"),
    "asst-reports": _same("opencode_dev_tools"),
    "asst-zen-key": _same("commander_team_zen"),
    # ---- MCP
    "mcp-transport": _same("addon_agent_mcp"),
    "mcp-lab": _box("Project Lab の実行を sandbox-exec の箱で動かす。プロジェクトの中だけに書ける", "lab_mcp_tools", "project_lab", owner="backend/app/project_lab/run_box.py", marker="host.unit_hides", guard_note="CPU の上限（Linux は 200%）は効かない。"),
    "mcp-work": _same("work_uses"),
    "mcp-machine-files": _same("machine_tools"),
    "mcp-report": _same("opencode_dev_tools"),
    "mcp-ui-check": _same("ui_check", gap="箱の中の開発サーバーの画面は調べられない（箱で Chrome を安全に動かせないので断る）。箱の外の手元の URL は使える"),
    "mcp-research": _same("deep_research", "research_flow", "research_verify"),
    "mcp-knowledge": _same("unified_search", "access_gate_scenes"),
    "mcp-noesis": _same("noesis_tools"),
    "mcp-board": _same("board", "board_auto"),
    "mcp-patent": _same("patent_tools"),
    "mcp-research-store": _same("research_evidence"),
    "mcp-diagnostics": Line("replaced", "journal の代わりに、常駐の異常終了は launchd の状態から、メモリ不足で止められたプロセスは OS の記録（JetsamEvent）から読む", (_MAC,), "def memory_kills",
                            tests=("test_diagnostics", "test_macos_ops_tools"), gap="本体が再起動した理由は分からない（起動した時刻だけを出す）"),
    "mcp-ops": Line("replaced", "常駐の一覧・様子・起動・停止・再起動は launchd、ログは常駐の出力のファイル、ポートはプロセスごとの待受から読む。本体の再起動は、自分に終了の合図を送って launchd に起こさせる",
                    (_MAC,), "def unit_log", guard_note="道具の段階（許可・操作）・伏せ・監査は同じ", tests=("test_ops_tools", "test_macos_ops_tools"),
                    gap="ほかの利用者（システムなど）が開いたポートは見えない。ログの重さは行の中の語（ERROR など）で見分け、回した後の古いログ（.gz）は読まない"),
    "sbx-ops-level": _same("dev_workspace_persist"),
    "mcp-contract": _same("addon_agent_mcp"),
    "mcp-project-grants": _same("addon_agent_mcp", "addon_execution"),
    "mcp-project-cast": _same("project_lab_cast"),
    "mcp-addon-tools": _same("addon_agent_mcp", "addon_execution"),
    # ---- Nexarch
    "nx-console-open": _same("commander_accounts", "commander_no_api_key"),
    "nx-console-read": _same("commander_status", "commander_team_watch"),
    "nx-console-lock": _same("commander_team_output_limit"),
    "nx-console-lock-store": _same(),
    "nx-console-vanish-watch": _same("commander_resume"),
    "nx-console-restore": _same("commander_resume"),
    "nx-resume-inject": _same("commander_resume"),
    "nx-team-inject": _same("commander_teams"),
    "nx-team-checks": _same("commander_team_t2b"),
    "nx-team-retry-inject": _same("commander_team_t2b"),
    "nx-team-run": _box("Claude・Codex・OpenCode を sandbox-exec の箱で動かす。箱が作れないときは断る", "commander_team_t3a", "cli_box", owner="backend/app/commander/team_runner.py", marker="host.tool("),
    "nx-team-zen": _same("commander_team_zen"),
    "nx-team-box": _box("担い手の箱。作業フォルダだけに書けて、外へは許可リストの proxy だけ", "cli_box", owner="backend/app/maintenance/cli_box.py", marker="shared_loopback"),
    "box-egress": _box("箱の外向きの通信を許可リストだけに絞る proxy。proxy は箱の外で動き、箱の中の口は実行ごとに空いた番号を使う", "egress_proxy_lifecycle", owner="backend/app/maintenance/cli_box.py", marker="shared_loopback", guard_note="proxy の口は 127.0.0.1 にあり、ほかの担い手・作業場の箱からはつなげない。箱の外のアプリと Project Lab の実行からは使えるが、許可リストの外へは出られない。"),
    "skills-ledger": _same("skill_ledger", "skills_ledger_write_race"),
    "skills-watch-egress": _same("skill_watch"),
    "skills-watch-gate": _same("skill_watch", "content_guard"),
    "skills-watch-ui": _same("skill_watch"),
    "dev-test-run": Line("replaced", "systemd の scope の代わりに、別の session で流して終わりに process group ごと止める",
                         ("tools/testharness/testharness/cordon.py",), "killpg", guard="weaker",
                         guard_note="session を抜けた子は止められない", tests=("test_testharness",),
                         gap="残り物の掃除と結果の仕分けは /proc を読む作りで動かない（その試験は Mac では飛ばす）"),
    "dev-test-ledger-read": _same("testledger"),
    "box-relay-cli": _box("箱の外の中継が、許した口だけを通す。箱の中には本物のトークンを置かない", "cli_box", "sandbox_gateway", owner="backend/app/maintenance/cli_box.py", marker="shared_loopback"),
    "nx-team-git": _same("commander_team_t3b"),
    "nx-team-handoff-inject": _same("commander_team_t3b"),
    "nx-team-leader-run": _box("チームリーダーを、読むだけの箱の Claude・Codex で動かす", "commander_team_t3c", owner="backend/app/commander/team_runner.py", marker="host.tool("),
    "nx-team-leader-mcp": _same("commander_team_t3c"),
    "nx-team-worker-mcp": _same("commander_team_t3a"),
    "nx-team-swarm-tools": _same("commander_team_swarm"),
    "nx-team-swarm-capacity": _same("commander_team_swarm"),
    "nx-team-leader-research-web": _same("commander_team_t3c"),
    "nx-team-leader-research-knowledge": _same("commander_team_t3c"),
    "nx-team-worktree-merge": _same("commander_team_t3c"),
    "nx-team-box-outputs": _box("チームの保管を、箱へ読むだけで見せる。別の名前（/team-outputs）でつなぐ仕組みは無いので、実際の場所を伝える", "cli_box", marker="renamed[target] = source"),
    "nx-team-box-inputs": _box("添えた資料の写しを、箱へ読むだけで見せる。別の名前（/team-inputs）でつなぐ仕組みは無いので、実際の場所を伝える", "commander_team_inputs", marker="renamed[target] = source"),
    "nx-team-assistant-request": _same("assistant_nexarch_tasks"),
    "nx-team-remote": _same("remote_teams", "team_bundle"),
    "nx-team-lent": _same("lent_teams", "team_bundle", gap="本体が隔離の中で動いているとき（常駐の起動の仕方）は箱を作れず、チームを受けられない。理由を返す"),
    "nx-team-machines": _same("remote_teams"),
    "nx-team-draft-llm": _same("team_draft"),
    "nx-team-conversation-card": _same("commander_team_summary"),
    "nx-team-models": _same("commander_team_t3b"),
    "nx-team-role-console": _same("commander_team_roles_flex"),
    "nx-team-handoff-choose": _same("commander_team_roles_flex"),
    "nx-team-root": _same("commander_teams", "commander_team_defaults"),
    "nx-team-inputs": _same("commander_team_inputs"),
    "ws-auto-project": _same("auto_projects"),
    "nx-automation-inject": Line("replaced", "予約は本体が 1 秒ごとに時刻を見て、時刻が来たら同じ送る係を動かす。送る係は本体の外で動く",
                                 ("backend/app/terminals/automation_clock.py",), "schedule_clock_loop", tests=("test_terminal_automation", "test_terminal_automation_clock"),
                                 gap="本体が止まっている間は予約が走らない（「逃したら後で実行」なら、次に起動したときに走る）"),
    "nx-team-board": _same("commander_teams"),
    "nx-team-watch": _same("commander_team_watch"),
    "nx-claude-usage": _same("commander_usage"),
    "nx-codex-usage": _same("commander_usage"),
    "nx-accounts": _same("commander_accounts"),
    # ---- 外部
    "ext-flowapp-llm": _same("flow_app"),
    "ext-research-search": _same("offline_research", "research_forums", "egress_unify"),
    "ext-assistant-reply-images": _same("assistant_image_sources"),
    "ext-web-collector": _same("web_collector", "egress_unify", "patent_egress", "web_robots_setting", "url_save"),
    "ext-assistant-github": _same("assistant_github"),
    "ext-github-research": _same("offline_research", "github_api"),
    "ext-hf-search": _same("hf_search"),
    "ext-hf-catalog-details": _same("model_catalog_models"),
    "ext-hf-download": _same("hf_download", "malware_scan", "splash_catalog"),
    "ext-runtime-fetch": Line("replaced", "llama.cpp は macOS arm64（Metal）の配布物を取る。相手・ハッシュの照合は同じ",
                              ("backend/app/models_mgmt/llama.py",), "metal", tests=("test_release_assets",)),
    "skills-fetch": _same("skill_sources"),
    "skills-source-api": _same("skill_sources"),
    "skills-asset-fetch": _same("skill_assets"),
    "skills-folder-intake": _same("skill_sources", "skill_scan"),
    "skills-scan-llm": _same("skill_checks"),
    "skills-scan-box": Line("absent", "台本の通信とファイルの読み書きを strace で見る作りで、Mac に strace が無い",
                            screen=("frontend/src/features/settings/SkillScanReport.tsx", "box_ready === false"), screen_note="「箱で試す」が出ず、「この機械では使えません」と出る"),
    "skills-deliver-box": _box("許したスキルの写しを、箱の Claude・Codex へ読むだけで見せる", "skill_delivery", owner="backend/app/maintenance/cli_box.py", marker="shared_loopback"),
    "skills-deliver-opencode": _same("skill_delivery"),
    "skills-serve-assistant": _same("skill_serve"),
    "skills-serve-mcp": _same("skill_serve"),
    "skills-serve-workflow": _same("skill_serve"),
    "skills-deep-check": _box("精密検査の Claude・Codex を、読むだけの箱で動かす。箱が作れないときは断る", "skill_checks", owner="backend/app/skills/deep_check.py", marker="host.tool("),
    "ext-app-health": Line("replaced", "http・tcp は同じ。確認の命令（command）は sandbox-exec で、どこにも書けない形で動かす", (_MAC,), "def run_confined", "weaker",
                           "メモリ（256MB）と子の数（64）は 0.1 秒ごとに見て、超えた後で止める。見る間に親と離れた子は残りうる（書き込みはできない）", tests=("test_app_health", "test_macos_ops")),
    "ext-news-sources": _same("news_probe", "news_channels"),
    "ext-knowledge-sources": _same("public_standards", "patent_egress"),
    "ext-package-updates": _same(),
    "ext-release-update": Line("replaced", "Release の確認と取得は同じ。入れ替えと再起動は launchd の一度きりの仕事で行う", ("backend/app/platforms/launchd_web.py",), "def start_job",
                               guard_note="相手の固定・署名・ハッシュの照合は Linux と同じ", tests=("test_release_check", "test_github_api", "test_macos_self_update")),
    "ext-private-addon": _same("private_addon_catalog", "feature_host_support", "launchd_units",
                               gap="目録の platforms に macos-arm64 を書いた Add-on だけ。ほかは「Linux 用だけが公開されています」と断る"),
    "ext-android-sdk": Line("absent", "AONEXIS の導入の手順と取る物が Linux 用だけ", screen=("backend/app/features/host_support.py", '"android-sdk": _NOT_YET'),
                            screen_note="機能と拡張に「AONEXIS からの導入は、まだ Mac に対応していません」と出る"),
    "ext-lean-toolchain": Line("absent", "取る物が Linux 用だけ", **_NO_INSTALL),
    "sbx-lean-check": _box("証明の照合を、通信の無い sandbox-exec の箱で動かす。箱が作れないときは、箱なしで動かさずに断る", "lean_check", owner="backend/app/commander/lean_check.py", marker="sandbox.no_box", gap="Mac 用の Lean を AONEXIS から導入できないので、普通は「Lean が入っていません」で止まる"),
    "ext-box-playwright": Line("absent", "取る物が Linux 用だけで、Mac の箱の中では Chrome を安全に動かせない", **_NO_INSTALL),
    "sbx-box-playwright": Line("absent", "箱へ渡す Playwright を導入できない（Linux 用だけ）。Mac の箱の中では Chrome を安全に動かせない", **_NO_INSTALL),
    "sbx-android-sdk": Line("absent", "箱へ渡す Android SDK を導入できない（Linux 用だけ）", screen=("backend/app/features/host_support.py", '"android-sdk": _NOT_YET'),
                            screen_note="機能と拡張に「AONEXIS からの導入は、まだ Mac に対応していません」と出る"),
    "ext-feature-install": _same("features", "cli_features"),
    "ext-news-hub-link": _same("news_hub_link", "news_hub_discovery"),
    "ext-hub-expand": _same("hub_expand"),
    "ext-hub-key-seal": _same("news_hub_link"),
    "ext-news-hub-llm": _same("news_hub_link"),
    "ext-git-service": _same("gitrepos"),
    # ---- 通知
    "notify-assistant": _same("notify_events"),
    "notify-team": _same("team_notify_kinds", "commander_team_watch"),
    "notify-commander": _same("commander_resume"),
    "notify-workspace": _same("dev_workspace_persist"),
    "notify-project": _same("project_lab_live_preview"),
    "notify-media": _same("addon_execution"),
    "notify-news": _same("news_rag_llm"),
    "notify-disk": _same("leftovers_and_room"),
    "notify-backup": _same("backup_external"),
    "notify-model": _same("local_llm_gateway"),
    "notify-node": _same("node_ops", "addon_lending", "standby_roles"),
    "notify-addon": _same("addon_health"),
    "notify-update": Line("replaced", "本体の更新（launchd での入れ替え）の結果を同じ形で知らせる", ("backend/app/platforms/launchd_web.py",), "def start_job",
                          tests=("test_auto_update", "test_macos_self_update")),
    "notify-alert": _same("alerts"),
    "notify-noesis-watch": _same("noesis_watch"),
    "notify-patent": _same("patent_watch"),
    "notify-webpush": _same("web_push", "notify_events"),
    "notify-channels": _same("notify_events", "alerts"),
    # ---- 箱・機械
    "sbx-relay-llm": _box("箱から届くのは中継の 1 つの口だけ。中継は箱の外で動く", "sandbox_gateway", owner="backend/app/maintenance/sandbox_gateway.py", marker="def _deny"),
    "sbx-relay-mcp": _box("箱から届くのは中継の 1 つの口だけ。トークンは箱の外の中継だけが持つ", "sandbox_gateway", owner="backend/app/maintenance/sandbox_gateway.py", marker="MCP_TOKEN_ENV"),
    "sbx-assistant-pod": _box("AI アシスタントの OpenCode の箱。Linux の pod の代わりに、つなげる番号を中継の 1 つだけに絞る", "guard_opencode_box", marker="def _network", guard_note="外（インターネット）へ直に出られるのは Linux と同じ。"),
    "sbx-lifecycle": _box("作業場を sandbox-exec の箱で動かす。止めると、箱の中の全部のプロセスを止める", "dev_sandbox", "dev_workspaces", "dev_workspace_adopt", "workspace_lab", owner="backend/app/maintenance/sandbox.py", marker="host.shared_loopback", gap="AONEXIS 本体の作業場では、箱の中で Chrome を動かせないので、画面の試験は通らない"),
    "sbx-usb-devices": Line("absent", "USB の機器を Linux の /sys から探し、podman の --device で渡す作り。Mac の箱には渡す口が無く、頼まれても断る", **_USB_HIDDEN),
    "sbx-usb-muxd": Line("absent", "Linux の usbmuxd のソケットを箱へ渡す線。Mac では iPhone の開発を Xcode が直接行う", **_USB_HIDDEN),
    "sbx-host-adb-stop": _same("dev_workspace_devices"),
    "sys-server-mode": Line("absent", "Linux のデスクトップ（gdm）を止めてメモリを空ける働き。Mac の画面は止められない",
                            screen=("backend/app/server_mode/service.py", "ディスプレイマネージャ（gdm など）が見つかりません"), screen_note="理由（画面を止める仕組みが見つからない）が出て、入にできない"),
    # ---- 秘密の保存
    "sec-cloud-keys": _same("cloud_models", "keystore"),
    "sec-research-keys": _same("keystore", "settings_keys"),
    "sec-gateway-key": _same("llm_gateway"),
    "sec-hub-token": _same("news_hub_link"),
    "sec-vapid": _same("web_push"),
    "sec-sessions": _same("totp", "passkeys"),
    "sec-mcp-token": _same("addon_agent_mcp"),
    "sec-cli-login": _same("commander_accounts"),
}

NODES = (
    Node("launchd", "launchd（Mac の常駐の管理）"),
    Node("mac_app", "AONEXIS.app（窓とメニューバー）"),
    Node("mac_host", "この Mac（電源・ログ・計測）"),
    Node("splash", "Splash（Mac の LLM サーバー）"),
    Node("mlx", "MLX（mlx-vlm のサーバー）"),
)

_SERVICE = "deploy/macos/service.sh"
ONLY: tuple[tuple[Route, Line], ...] = (
    (Route("mac-app-window", "mac_app", "frontend", "api", "画面の操作・表示（同じ Web の画面を窓に出す。ログインも同じ）", ("auth", "loopback"),
           ("deploy/macos/app/WebScreen.swift", "deploy/macos/build-app.sh"), "ui"), Line("only", tests=("test_macos_service",))),
    (Route("mac-app-menu", "mac_app", "launchd", "subprocess", "本体とスリープ防止の起動・停止・再起動・ログイン時の自動起動の入切（決まった名前の常駐だけ）", (),
           ("deploy/macos/app/Services.swift",), "ui"), Line("only", tests=("test_macos_service",))),
    (Route("mac-autostart", "launchd", "backend", "subprocess", "ログイン時の AONEXIS の起動と、落ちたときの起動し直し", ("loopback",),
           (_SERVICE, "deploy/macos/run-web.sh", "deploy/macos/install.sh"), "ui"), Line("only", tests=("test_macos_service",))),
    (Route("mac-awake", "launchd", "mac_host", "subprocess", "caffeinate でスリープを防ぐ（電源につないでいる間）", (), ("deploy/macos/install.sh",), "ui"),
     Line("only", tests=("test_macos_service",))),
    (Route("mac-log-rotate", "launchd", "mac_host", "file", "1 時間ごとにログを圧縮し、古い世代を消す", (), ("deploy/macos/rotate-logs.sh",), "ui"),
     Line("only", tests=("test_macos_service",))),
    (Route("mac-host-state", "mac_host", "backend", "subprocess", "メモリ・CPU・GPU の値（psutil・ioreg。読むだけ）", (), (_MAC,), "ui"), Line("only")),
    (Route("mac-launchd-units", "backend", "launchd", "subprocess", "アプリ・llama.cpp・MLX・Splash の常駐の登録・起動・停止（置き場所の印が付いた com.controldeck.unit.* だけ）",
           ("no_secrets",), (_UNITS,), "ui"), Line("only")),
    (Route("mac-splash-inference", "gateway", "splash", "gateway",
           "ゲートウェイから 127.0.0.1 の Splash への要求（登録ごとの常駐。サーバーだけが知る鍵を付ける）",
           ("loopback", "local_only"), ("backend/app/models_mgmt/splash.py", "backend/app/models_mgmt/splash_serve.py"), "llm"),
     Line("only", tests=("test_splash_runtime",))),
    (Route("mac-splash-prepare", "backend", "splash", "subprocess",
           "目録から取ったモデルの準備（Splash の models.py prepare を 1 回。通信なし・版を指定。Splash が答えている間でもよい）",
           ("path_check", "no_secrets"), ("backend/app/models_mgmt/splash_catalog.py",), "llm"),
     Line("only", tests=("test_splash_catalog",))),
    (Route("mac-mlx-inference", "gateway", "mlx", "gateway",
           "ゲートウェイから 127.0.0.1 の MLX のサーバーへの要求（登録ごとの常駐。サーバーだけが知る鍵を付ける。外の画像の URL は断る）",
           ("loopback", "local_only"), ("backend/app/models_mgmt/mlx.py", "backend/app/models_mgmt/mlx_serve.py"), "llm"),
     Line("only", tests=("test_mlx_runtime",))),
)


# ------------------------------------------------------------------ 証拠

def load_evidence() -> dict:
    try:
        return json.loads(EVIDENCE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"routes": {}, "tests": {}}


def save_evidence(found: dict[str, dict], tests: dict[str, dict] | None, *, today: str, partial: bool) -> None:
    """check-routes.py が見たことを書く。partial（1 本だけ流した）なら、流した線だけを入れ替える。"""
    data = load_evidence()
    if not partial:
        data["routes"] = {}
        if tests is not None:
            data["tests"] = {}
    data["routes"].update({rid: {**row, "date": today} for rid, row in found.items()})
    data["tests"].update({name: {**row, "date": today} for name, row in (tests or {}).items()})
    EVIDENCE.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def evidence(route_id: str, line: Line, data: dict | None = None) -> dict:
    """1 本の線の証拠: 段階・方法・日付・問題（動かして見つけたもの → 落ちた試験 → コードで見つけたもの）・守りの確認。"""
    data = load_evidence() if data is None else data
    row = data["routes"].get(route_id) or {}
    tests = {name: data["tests"][name] for name in line.tests if name in data["tests"]}
    problems = [*(row.get("problems") or []),
                *(f"試験 {name} が Mac で {len(t['failed'])} 件落ちる（合格 {t['passed']} 件）" for name, t in tests.items() if t["failed"])]
    if line.gap:
        problems.append(line.gap)
    out = {"level": "read", "how": "", "date": "", "problems": problems, "guards": row.get("guards") or []}
    passed = [name for name in line.tests if tests.get(name, {}).get("passed") and not tests[name]["failed"]]
    if row.get("level"):
        out.update(level=row["level"], how=row["how"], date=row["date"])
    elif passed and len(passed) == len(line.tests):
        out.update(level="tested", how="試験 " + "・".join(f"{n}（{tests[n]['passed']} 件{'・飛ばし ' + str(tests[n]['skipped']) if tests[n].get('skipped') else ''}）" for n in passed), date=max(tests[n]["date"] for n in passed))
    return out


def lines() -> list[tuple[Route, Line]]:
    """地図の順の全部の線（Mac だけの線は最後）。"""
    return [(route, LINES[route.id]) for route in route_map.ROUTES] + list(ONLY)


# ------------------------------------------------------------------ 検査

def validate() -> list[str]:
    problems: list[str] = []
    ids = [r.id for r in route_map.ROUTES]
    problems += [f"Mac での形が書かれていません: {i}（route_map_macos.LINES に足す）" for i in ids if i not in LINES]
    problems += [f"地図に無い線の Mac の形です: {i}（LINES から消す）" for i in LINES if i not in ids]
    nodes = {n.id for n in (*route_map.NODES, *NODES)}
    for route, line in ONLY:
        if route.id in ids or line.kind != "only":
            problems.append(f"{route.id}: Mac だけの線の書き方が違います")
        problems += [f"{route.id}: ノードが無い: {end}" for end in (route.src, route.dst) if end not in nodes]
        problems += [f"{route.id}: guards が不明です: {g}" for g in route.guards if g not in route_map.GUARDS]
        if route.channel not in route_map.CHANNELS or route.area not in route_map.AREAS:
            problems.append(f"{route.id}: channel か area が不明です")
    for rid, line in LINES.items():
        if line.kind not in KINDS or line.kind == "only" or line.guard not in GUARD_STATES:
            problems.append(f"{rid}: 分類か守りの値が不明です")
        if line.kind in ("replaced", "wip", "absent") and not line.how:
            problems.append(f"{rid}: Mac での仕組み（か、無い理由）がありません")
        if line.kind == "replaced" and not (line.owner and line.marker):
            problems.append(f"{rid}: 置き換えの持ち主と目印がありません")
        if line.kind == "absent" and not line.screen_note:
            problems.append(f"{rid}: 画面で利用者に何が見えるかがありません")
        if line.guard != "same" and not line.guard_note:
            problems.append(f"{rid}: 守りの違いの説明がありません")
    return problems


# ------------------------------------------------------------------ 文書

def _owners(paths) -> str:
    return "<br>".join(f"`{p}`" for p in paths)


def summary() -> dict:
    data = load_evidence()
    kinds, levels = dict.fromkeys(KINDS, 0), dict.fromkeys(LEVELS, 0)
    broken, weak = [], []
    for route, line in lines():
        seen = evidence(route.id, line, data)
        kinds[line.kind] += 1
        levels[seen["level"]] += line.kind != "absent"
        if line.kind != "absent" and (seen["level"] == "failed" or seen["problems"]):
            broken.append((route.id, seen))
        failed = [g["how"] for g in seen["guards"] if not g["ok"]]
        if failed or line.guard != "same":
            weak.append((route.id, line, failed))
    broken.sort(key=lambda item: item[1]["level"] != "failed")
    weak.sort(key=lambda item: (not item[2], item[1].guard != "weaker"))
    return {"kinds": kinds, "levels": levels, "broken": broken, "weak": weak}


def render() -> str:
    cell = route_map._cell  # noqa: SLF001 - 同じ文書の書き方を使う
    nodes = {n.id: n for n in (*route_map.NODES, *NODES)}
    data, total = load_evidence(), summary()
    out = [
        "# 情報の伝達ルートの地図（Mac）",
        "",
        "**このファイルは `./deck.sh route-map` が `backend/app/route_map_macos.py` と証拠の記録から作る。手で編集しない**。",
        "線そのもの（何が流れるか・守りの意味）は [ROUTE-MAP.md](ROUTE-MAP.md)。ここには、同じ線が Mac でどうなるかだけを書く。",
        "証拠は `deploy/macos/check-routes.py --tests --record` が、使い捨ての AONEXIS と偽の相手で実際に動かして記録する。記録の無い線は「コードを読んだだけ」。",
        "",
        f"- 線: {len(LINES) + len(ONLY)} 本（地図の {len(LINES)} 本と、Mac だけの {len(ONLY)} 本）",
        "- 分類: " + "・".join(f"{KINDS[k]} {n}" for k, n in total["kinds"].items()),
        f"- 証拠（Mac に無い {total['kinds']['absent']} 本を除く）: " + "・".join(f"{LEVELS[k]} {n}" for k, n in total["levels"].items()),
        "",
        "## 守りが弱い線",
        "",
        "| 線 | 守り | 何が違うか | 動かして見つけたこと |",
        "|---|---|---|---|",
    ]
    out += [f"| `{rid}` | {GUARD_STATES[line.guard]} | {cell(line.guard_note.replace(_BOX_WEAK, '下の「Mac の箱」のとおり')) or '-'} | {cell(' / '.join(failed)) or '-'} |"
            for rid, line, failed in total["weak"]]
    out += ["", f"**Mac の箱**（`backend/app/platforms/seatbelt.py`・`mac_supervisor.py`）: {_BOX_WEAK}。"]
    out += ["", "## 通らない線・一部が動かない線", "", "| 線 | 証拠 | 動かない所 |", "|---|---|---|"]
    for rid, seen in total["broken"]:
        text = " / ".join([*([seen["how"]] if seen["level"] == "failed" else []), *seen["problems"]])
        out.append(f"| `{rid}` | {LEVELS[seen['level']]} | {cell(text)} |")
    swapped = [(route, line) for route, line in lines() if line.kind in ("replaced", "only")]
    used = list(dict.fromkeys(end for route, _ in swapped for end in (route.src, route.dst)))
    out += ["", "## 置き換えと Mac だけの線の図", "", "```mermaid", "flowchart LR"]
    out += [f'  {n}["{route_map._label(nodes[n].label)}"]' for n in used]  # noqa: SLF001
    out += [f'  {route.src} -->|"{route.id}"| {route.dst}' for route, _ in swapped]
    out += ["```", ""]
    for kind, title in KINDS.items():
        rows = [(route, line) for route, line in lines() if line.kind == kind]
        out += [f"## {title}（{len(rows)} 本）", "", "| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |", "|---|---|---|---|---|---|---|"]
        for route, line in rows:
            seen = evidence(route.id, line, data)
            how = line.how or (route.carries if kind == "only" else "")
            shape = "<br>".join(x for x in (cell(how), _owners(line.owner or (route.owner if kind == "only" else ()))) if x) or "-"
            level = "-" if kind == "absent" else LEVELS[seen["level"]]
            out.append(f"| `{route.id}` | {cell(nodes[route.src].label)} → {cell(nodes[route.dst].label)} | {shape} | "
                       f"{'-' if kind == 'absent' else GUARD_STATES[line.guard]} | {level} | {cell(seen['how']) or '-'} | {seen['date'] or '-'} |")
        out.append("")
    return "\n".join(out)
