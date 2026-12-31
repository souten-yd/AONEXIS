# 情報の伝達ルートの地図（Mac）

**このファイルは `./deck.sh route-map` が `backend/app/route_map_macos.py` と証拠の記録から作る。手で編集しない**。
線そのもの（何が流れるか・守りの意味）は [ROUTE-MAP.md](ROUTE-MAP.md)。ここには、同じ線が Mac でどうなるかだけを書く。
証拠は `deploy/macos/check-routes.py --tests --record` が、使い捨ての AONEXIS と偽の相手で実際に動かして記録する。記録の無い線は「コードを読んだだけ」。

- 線: 260 本（地図の 250 本と、Mac だけの 10 本）
- 分類: 同じ 206・置き換え 30・作業中 0・Mac には無い 14・Mac だけ 10
- 証拠（Mac に無い 14 本を除く）: 実際に動かした 65・試験が通った 141・コードを読んだだけ 40・通らない 0

## 守りが弱い線

| 線 | 守り | 何が違うか | 動かして見つけたこと |
|---|---|---|---|
| `work-box` | Linux より弱い | 支度は、読み取り専用で重ねる代わりに、中身を共有した写し（APFS の clone）で渡す。下の「Mac の箱」のとおり | - |
| `asst-opencode-serve` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `mcp-lab` | Linux より弱い | CPU の上限（Linux は 200%）は効かない。下の「Mac の箱」のとおり | - |
| `nx-team-run` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `nx-team-box` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `box-egress` | Linux より弱い | proxy の口は 127.0.0.1 にあり、ほかの担い手・作業場の箱からはつなげない。箱の外のアプリと Project Lab の実行からは使えるが、許可リストの外へは出られない。下の「Mac の箱」のとおり | - |
| `dev-test-run` | Linux より弱い | session を抜けた子は止められない | - |
| `box-relay-cli` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `nx-team-leader-run` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `nx-team-box-outputs` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `nx-team-box-inputs` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `skills-deliver-box` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `skills-deep-check` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `ext-app-health` | Linux より弱い | メモリ（256MB）と子の数（64）は 0.1 秒ごとに見て、超えた後で止める。見る間に親と離れた子は残りうる（書き込みはできない） | - |
| `sbx-lean-check` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `sbx-relay-llm` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `sbx-relay-mcp` | Linux より弱い | 下の「Mac の箱」のとおり | - |
| `sbx-assistant-pod` | Linux より弱い | 外（インターネット）へ直に出られるのは Linux と同じ。下の「Mac の箱」のとおり | - |
| `sbx-lifecycle` | Linux より弱い | 下の「Mac の箱」のとおり | - |

**Mac の箱**（`backend/app/platforms/seatbelt.py`・`mac_supervisor.py`）: 書ける場所・読めない場所・つなげる相手は、Linux と同じく OS が断る。弱いのは次の 5 つ。メモリと子の数は 0.5 秒ごとに見て、超えた後で止める。127.0.0.1 はこの Mac と共有で、箱が待つ口はほかのアプリからも見える（AONEXIS が使う番号を箱が取ることはできない）。0.0.0.0 などで外へ待つ箱は、見つけてから止める。同じ利用者のほかのプロセスの引数と環境変数を、箱の中から読める。ほかの箱のものも読める（どちらも macOS に断る手段が無いので、AONEXIS の側が鍵をそこに残さない）。

## 通らない線・一部が動かない線

| 線 | 証拠 | 動かない所 |
|---|---|---|
| `ui-api-core` | 実際に動かした | Logs に systemd の journal は出ない（アプリの stdout・stderr は読める） |
| `ui-api-monitor` | 実際に動かした | ファンの操作は使えない（macOS が受け持つ） |
| `llm-visual-review` | 試験が通った | 作業場の箱の中では Chrome を動かせないので、箱の中で撮った絵は関門に渡せない |
| `mcp-ui-check` | 試験が通った | 箱の中の開発サーバーの画面は調べられない（箱で Chrome を安全に動かせないので断る）。箱の外の手元の URL は使える |
| `mcp-diagnostics` | 実際に動かした | 本体が再起動した理由は分からない（起動した時刻だけを出す） |
| `mcp-ops` | 試験が通った | ほかの利用者（システムなど）が開いたポートは見えない。ログの重さは行の中の語（ERROR など）で見分け、回した後の古いログ（.gz）は読まない |
| `dev-test-run` | 試験が通った | 残り物の掃除と結果の仕分けは /proc を読む作りで動かない（その試験は Mac では飛ばす） |
| `nx-team-lent` | コードを読んだだけ | 本体が隔離の中で動いているとき（常駐の起動の仕方）は箱を作れず、チームを受けられない。理由を返す |
| `nx-automation-inject` | 実際に動かした | 本体が止まっている間は予約が走らない（「逃したら後で実行」なら、次に起動したときに走る） |
| `ext-private-addon` | コードを読んだだけ | 目録の platforms に macos-arm64 を書いた Add-on だけ。ほかは「Linux 用だけが公開されています」と断る |
| `sbx-lean-check` | 実際に動かした | Mac 用の Lean を AONEXIS から導入できないので、普通は「Lean が入っていません」で止まる |
| `sbx-lifecycle` | 実際に動かした | AONEXIS 本体の作業場では、箱の中で Chrome を動かせないので、画面の試験は通らない |

## 置き換えと Mac だけの線の図

```mermaid
flowchart LR
  frontend["画面（frontend / React）"]
  backend["backend（FastAPI）"]
  workdir["作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中）"]
  inference_nodes["推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い）"]
  host_systemd["systemd・Podman・ホストの CLI"]
  gateway["LLM ゲートウェイ（/api/v1/llm/v1）"]
  llama["llama.cpp"]
  model_files["モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体）"]
  assistant["AI アシスタント（チャット）"]
  opencode["OpenCode（serve・実行）"]
  mcp["AONEXIS の MCP サーバー"]
  workflows["Workflow エンジン・Project Lab"]
  cli_box["CLI の箱（Nexarch の Claude・Codex。ネットワークなし）"]
  egress_proxy["外向きの許可リスト proxy（egress_proxy。CLI の種類ごと）"]
  test_harness["テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests）"]
  terminal["Terminal（tmux・PTY）"]
  github["GitHub"]
  skill_store["導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered）"]
  web["公開インターネット（Web・学術・フォーラム）"]
  sandbox_box["箱の OpenCode（sandbox）"]
  notify_core["通知の入口（notify_event）"]
  sandbox_relay["箱の中継（sandbox_gateway）"]
  mac_app["AONEXIS.app（窓とメニューバー）"]
  launchd["launchd（Mac の常駐の管理）"]
  mac_host["この Mac（電源・ログ・計測）"]
  splash["Splash（Mac の LLM サーバー）"]
  mlx["MLX（mlx-vlm のサーバー）"]
  frontend -->|"ui-api-core"| backend
  frontend -->|"ui-api-monitor"| backend
  backend -->|"work-box"| workdir
  inference_nodes -->|"power-lend"| host_systemd
  gateway -->|"llm-local-llama"| llama
  frontend -->|"model-share-settings"| model_files
  assistant -->|"asst-opencode-serve"| opencode
  mcp -->|"mcp-lab"| workflows
  mcp -->|"mcp-diagnostics"| backend
  mcp -->|"mcp-ops"| host_systemd
  backend -->|"nx-team-run"| workdir
  backend -->|"nx-team-box"| cli_box
  cli_box -->|"box-egress"| egress_proxy
  test_harness -->|"dev-test-run"| host_systemd
  cli_box -->|"box-relay-cli"| mcp
  backend -->|"nx-team-leader-run"| workdir
  backend -->|"nx-team-box-outputs"| workdir
  backend -->|"nx-team-box-inputs"| workdir
  backend -->|"nx-automation-inject"| terminal
  backend -->|"ext-runtime-fetch"| github
  skill_store -->|"skills-deliver-box"| cli_box
  backend -->|"skills-deep-check"| cli_box
  backend -->|"ext-app-health"| web
  backend -->|"ext-release-update"| github
  backend -->|"sbx-lean-check"| sandbox_box
  backend -->|"notify-update"| notify_core
  sandbox_box -->|"sbx-relay-llm"| sandbox_relay
  sandbox_box -->|"sbx-relay-mcp"| mcp
  sandbox_box -->|"sbx-assistant-pod"| sandbox_relay
  backend -->|"sbx-lifecycle"| host_systemd
  mac_app -->|"mac-app-window"| frontend
  mac_app -->|"mac-app-menu"| launchd
  launchd -->|"mac-autostart"| backend
  launchd -->|"mac-awake"| mac_host
  launchd -->|"mac-log-rotate"| mac_host
  mac_host -->|"mac-host-state"| backend
  backend -->|"mac-launchd-units"| launchd
  backend -->|"mac-splash-control"| launchd
  gateway -->|"mac-splash-inference"| splash
  gateway -->|"mac-mlx-inference"| mlx
```

## 同じ（206 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `ui-browser` | 利用者（ブラウザ・iPhone） → 画面（frontend / React） | - | Linux と同じ | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `ui-api-route-maps` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `ui-api-models` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_runtime_catalog（29 件）・test_model_catalog_models（17 件）・test_model_fit_admission（11 件）・test_llama_runtime（50 件） | 2026-12-23 |
| `ui-api-features` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 実際に動かした | 機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た | 2026-12-23 |
| `ui-api-chat` | 画面（frontend / React） → AI アシスタント（チャット） | - | Linux と同じ | 実際に動かした | 会話を作って送り、偽の LLM の返事が会話に入ることを見た | 2026-12-23 |
| `ui-api-companion` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_companion_registry（46 件）・test_companion_model（7 件） | 2026-12-23 |
| `companion-device-api` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） → AI アシスタント（チャット） | - | Linux と同じ | 試験が通った | 試験 test_companion_assistant_path（4 件）・test_companion_model（7 件） | 2026-12-23 |
| `companion-apps-github` | backend（FastAPI） → GitHub | - | Linux と同じ | 試験が通った | 試験 test_companion_registry（46 件） | 2026-12-23 |
| `companion-device-llm` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_companion_model（7 件）・test_companion_assistant_path（4 件） | 2026-12-23 |
| `companion-device-web` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_companion_assistant_path（4 件） | 2026-12-23 |
| `companion-device-noesis` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） → Noesis | - | Linux と同じ | 試験が通った | 試験 test_news_noesis_view（16 件） | 2026-12-23 |
| `ui-api-workflows` | 画面（frontend / React） → Workflow エンジン・Project Lab | - | Linux と同じ | 実際に動かした | ファイルのノードを持つ Workflow を作って公開し、流して、ファイルに書かれることを見た | 2026-12-23 |
| `ui-api-knowledge` | 画面（frontend / React） → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | 資料集に文書を入れ、串刺し検索で見つかることと、区分の表を読めることを見た | 2026-12-23 |
| `asst-knowledge-tools` | AI アシスタント（チャット） → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_knowledge_documents（34 件）・test_protection（28 件）・test_chat_tools（13 件） | 2026-12-23 |
| `asst-memory` | AI アシスタント（チャット） → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_chat_memory（30 件）・test_protection（28 件） | 2026-12-23 |
| `news-knowledge-write` | ニュース機能 → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_news_rag_llm（48 件）・test_ingest_stage1（11 件） | 2026-12-23 |
| `wf-rag-nodes` | Workflow エンジン・Project Lab → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_protection（28 件）・test_workflow_nodes_v2（13 件） | 2026-12-23 |
| `search-unified` | 画面（frontend / React） → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | 資料集に文書を入れ、串刺し検索で見つかることと、区分の表を読めることを見た | 2026-12-23 |
| `knowledge-access-categories` | 画面（frontend / React） → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | 資料集に文書を入れ、串刺し検索で見つかることと、区分の表を読めることを見た | 2026-12-23 |
| `llm-search-translate` | ナレッジ・特許・規格 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_unified_search（22 件） | 2026-12-23 |
| `ui-api-news` | 画面（frontend / React） → ニュース機能 | - | Linux と同じ | 実際に動かした | 機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た | 2026-12-23 |
| `knowledge-atlas-llm` | ナレッジ・特許・規格 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_atlas_queue（12 件）・test_atlas_worker（5 件） | 2026-12-23 |
| `ui-api-translate` | 画面（frontend / React） → ニュース機能 | - | Linux と同じ | 試験が通った | 試験 test_doc_translate（7 件）・test_translate_queue（9 件） | 2026-12-23 |
| `ui-api-opencode` | 画面（frontend / React） → OpenCode（serve・実行） | - | Linux と同じ | 実際に動かした | OpenCode の実行（analyze）を箱で動かし、結果が Job に入った。秘密と、AONEXIS・LLM の直の口は断られた | 2026-12-23 |
| `ui-api-keys` | 画面（frontend / React） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `ui-terminal-ws` | 画面（frontend / React） → Terminal（tmux・PTY） | - | Linux と同じ | 実際に動かした | tmux のセッションを作り、WebSocket で打った命令の出力が戻って、閉じられることを見た | 2026-12-23 |
| `llm-gw-opencode` | OpenCode（serve・実行） → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 試験が通った | 試験 test_llm_gateway（21 件）・test_opencode_child_models（16 件・飛ばし 2） | 2026-12-23 |
| `llm-gw-assistant` | AI アシスタント（チャット） → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 実際に動かした | 会話を作って送り、偽の LLM の返事が会話に入ることを見た | 2026-12-23 |
| `llm-gw-workflows` | Workflow エンジン・Project Lab → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 実際に動かした | LLM のノードを持つ Workflow を流し、偽の LLM の返事がファイルに書かれた | 2026-12-23 |
| `llm-gw-news` | ニュース機能 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_news_rag_llm（48 件）・test_news_hub_link（11 件・飛ばし 2） | 2026-12-23 |
| `llm-gw-alerts` | Add-on（外部アプリ） → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | コードを読んだだけ | - | - |
| `llm-gw-api` | 利用者（ブラウザ・iPhone） → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 実際に動かした | 127.0.0.1 の偽の推論サーバーを Mac のノードとして登録し、ゲートウェイの要求がノードの鍵つきで届いて返事が戻った。印も鍵も無い要求は断った | 2026-12-23 |
| `llm-internal-features` | ナレッジ・特許・規格 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_knowledge_essence（15 件）・test_patent_judge（5 件）・test_runtime_provider（19 件） | 2026-12-23 |
| `llm-visual-review` | backend（FastAPI） → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 試験が通った | 試験 test_visual_review（21 件） | 2026-12-23 |
| `llm-addon-ai` | Add-on（外部アプリ） → Add-on 用 AI ゲートウェイ（ローカル専用） | - | Linux と同じ | 試験が通った | 試験 test_addon_runtime_ai（60 件）・test_addon_retrieval_ai（6 件）・test_generation_provenance（12 件） | 2026-12-23 |
| `project-lab-cast-addons` | Workflow エンジン・Project Lab → Add-on（外部アプリ） | - | Linux と同じ | 試験が通った | 試験 test_project_lab_cast（40 件） | 2026-12-23 |
| `addon-inbox` | Add-on（外部アプリ） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `ui-addon-inbox` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `addon-borrow` | Add-on（外部アプリ） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | コードを読んだだけ | - | - |
| `ui-addon-borrow` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `work-run` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | コードを読んだだけ | - | - |
| `desk-copy` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | コードを読んだだけ | - | - |
| `desk-copy-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `ui-desk-copy` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `desk-far` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | コードを読んだだけ | - | - |
| `ui-placement` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `addon-delegation` | Add-on（外部アプリ） → Add-on（外部アプリ） | - | Linux と同じ | 試験が通った | 試験 test_addon_delegation（34 件） | 2026-12-23 |
| `addon-lending` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → Add-on（外部アプリ） | - | Linux と同じ | コードを読んだだけ | - | - |
| `work-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `desk-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `addon-lending-admin` | 画面（frontend / React） → Add-on（外部アプリ） | - | Linux と同じ | コードを読んだだけ | - | - |
| `link-window` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `link-pair` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `link-join` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | コードを読んだだけ | - | - |
| `link-back` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `standby-send` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | コードを読んだだけ | - | - |
| `standby-receive` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `standby-admin` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `project-lab-cast-llm` | Workflow エンジン・Project Lab → Add-on 用 AI ゲートウェイ（ローカル専用） | - | Linux と同じ | 試験が通った | 試験 test_project_lab_cast（40 件） | 2026-12-23 |
| `llm-addon-ai-runtime` | Add-on 用 AI ゲートウェイ（ローカル専用） → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_addon_runtime_ai（60 件）・test_splash_runtime（11 件） | 2026-12-23 |
| `llm-direct-local` | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） → ローカルの LLM ランタイム全部（llama.cpp・Strata・Maya・Radiance・Sly-Radiance。内部の直結の宛先） | - | Linux と同じ | 試験が通った | 試験 test_llm_admission（12 件）・test_confidential_local_only（13 件）・test_chat_local（5 件） | 2026-12-23 |
| `llm-steamos-node` | LLM ゲートウェイ（/api/v1/llm/v1） → ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | - | Linux と同じ | 試験が通った | 試験 test_node_status（8 件）・test_node_base_url_guard（16 件） | 2026-12-23 |
| `node-agent-dist` | GitHub → ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | - | Linux と同じ | コードを読んだだけ | - | - |
| `node-agent-ops` | backend（FastAPI） → ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | - | Linux と同じ | 試験が通った | 試験 test_node_ops（16 件） | 2026-12-23 |
| `node-pair` | 画面（frontend / React） → ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | - | Linux と同じ | 試験が通った | 試験 test_node_pair（25 件） | 2026-12-23 |
| `node-board-events` | backend（FastAPI） → Noesis | - | Linux と同じ | 試験が通った | 試験 test_node_ops（16 件）・test_board（29 件） | 2026-12-23 |
| `llm-node-gateway` | LLM ゲートウェイ（/api/v1/llm/v1） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | 実際に動かした | 127.0.0.1 の偽の推論サーバーを Mac のノードとして登録し、ゲートウェイの要求がノードの鍵つきで届いて返事が戻った。印も鍵も無い要求は断った | 2026-12-23 |
| `llm-gw-infer` | LLM ゲートウェイ（/api/v1/llm/v1） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | 試験が通った | 試験 test_gateway_infer（20 件） | 2026-12-23 |
| `llm-node-egress` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | 実際に動かした | 127.0.0.1 の偽の推論サーバーを Mac のノードとして登録し、ゲートウェイの要求がノードの鍵つきで届いて返事が戻った。印も鍵も無い要求は断った | 2026-12-23 |
| `model-share-http` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | - | Linux と同じ | 実際に動かした | 共有のサーバーを 127.0.0.1 に立て、公開したモデルを取れて、正しい名前の非公開のモデル・根の外・リンクの逃げを断ることを見た | 2026-12-23 |
| `node-model-fetch` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | - | Linux と同じ | 試験が通った | 試験 test_node_cache（4 件）・test_model_node_only（14 件） | 2026-12-23 |
| `llm-node-wake` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | 試験が通った | 試験 test_node_wake（28 件） | 2026-12-23 |
| `llm-node-homehub` | backend（FastAPI） → 家のハブ（QnapHomeHub。LAN の http。SwitchBot が機械の電源ボタンを押す。鍵 hh_… は機器と操作を絞った物） | - | Linux と同じ | 試験が通った | 試験 test_node_wake_homehub（16 件） | 2026-12-23 |
| `llm-node-registry` | 画面（frontend / React） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | 実際に動かした | 127.0.0.1 の偽の推論サーバーを Mac のノードとして登録し、ゲートウェイの要求がノードの鍵つきで届いて返事が戻った。印も鍵も無い要求は断った | 2026-12-23 |
| `runpod-inference` | LLM ゲートウェイ（/api/v1/llm/v1） → RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | - | Linux と同じ | 試験が通った | 試験 test_runpod（17 件）・test_runpod_engines（7 件） | 2026-12-23 |
| `runpod-auto` | LLM ゲートウェイ（/api/v1/llm/v1） → RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | - | Linux と同じ | 試験が通った | 試験 test_runpod_auto（28 件） | 2026-12-23 |
| `runpod-egress` | backend（FastAPI） → RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | - | Linux と同じ | 試験が通った | 試験 test_runpod_lifecycle（31 件）・test_runpod（17 件） | 2026-12-23 |
| `runpod-catalog` | 画面（frontend / React） → RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | - | Linux と同じ | 試験が通った | 試験 test_runpod_catalog（17 件） | 2026-12-23 |
| `nexarch-runpod-server` | backend（FastAPI） → RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | - | Linux と同じ | 試験が通った | 試験 test_runpod（17 件） | 2026-12-23 |
| `runpod-settings` | 画面（frontend / React） → RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | - | Linux と同じ | 試験が通った | 試験 test_runpod（17 件）・test_settings_keys（5 件） | 2026-12-23 |
| `runpod-lifecycle` | AONEXIS の MCP サーバー → RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | - | Linux と同じ | 試験が通った | 試験 test_runpod_lifecycle（31 件） | 2026-12-23 |
| `llm-cloud` | LLM ゲートウェイ（/api/v1/llm/v1） → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_cloud_models（61 件）・test_content_guard（19 件）・test_gateway_cloud_stream_cleanup（1 件） | 2026-12-23 |
| `llm-cloud-egress` | backend（FastAPI） → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_cloud_models（61 件）・test_cloud_spend_cache（2 件） | 2026-12-23 |
| `llm-provider-egress` | backend（FastAPI） → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_runtime_provider（19 件）・test_protection（28 件） | 2026-12-23 |
| `llm-news-cpu` | ニュース機能 → CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ） | - | Linux と同じ | 試験が通った | 試験 test_news_cpu_llm（10 件） | 2026-12-23 |
| `llm-ocw-ocr-cpu` | ニュース機能 → CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ） | - | Linux と同じ | 試験が通った | 試験 test_ocw_push（27 件・飛ばし 1） | 2026-12-23 |
| `llm-trace-record` | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） → 負荷の記録（data/diagnostics/load.sqlite3。1 分ごとのまとめ書き） | - | Linux と同じ | 試験が通った | 試験 test_llm_trace（22 件）・test_load_history（9 件） | 2026-12-23 |
| `asst-opencode-tui` | OpenCode の TUI（tmux） → Terminal（tmux・PTY） | - | Linux と同じ | 試験が通った | 試験 test_opencode_tui_resume（3 件） | 2026-12-23 |
| `asst-run-inline` | AI アシスタント（チャット） → Terminal（tmux・PTY） | - | Linux と同じ | 実際に動かした | 返事の命令を実行して出力と終了コードが戻ること、走っている命令を「止める」で止められることを見た | 2026-12-23 |
| `asst-runtime-config` | backend（FastAPI） → OpenCode（serve・実行） | - | Linux と同じ | 試験が通った | 試験 test_opencode_workflow（16 件）・test_assistant_github（7 件） | 2026-12-23 |
| `asst-mcp-bridge` | OpenCode（serve・実行） → MCP の橋（stdio） | - | Linux と同じ | 試験が通った | 試験 test_addon_agent_mcp（30 件） | 2026-12-23 |
| `asst-reports` | OpenCode（serve・実行） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_opencode_dev_tools（21 件） | 2026-12-23 |
| `asst-zen-key` | 鍵の保存（暗号化・0600） → 箱の OpenCode（sandbox） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_zen（9 件） | 2026-12-23 |
| `mcp-transport` | MCP の橋（stdio） → AONEXIS の MCP サーバー | - | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-23 |
| `mcp-work` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `mcp-machine-files` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `mcp-report` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_opencode_dev_tools（21 件） | 2026-12-23 |
| `mcp-ui-check` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_ui_check（43 件・飛ばし 1） | 2026-12-23 |
| `mcp-research` | AONEXIS の MCP サーバー → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | コードを読んだだけ | - | - |
| `mcp-knowledge` | AONEXIS の MCP サーバー → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-23 |
| `mcp-noesis` | AONEXIS の MCP サーバー → Noesis | - | Linux と同じ | 試験が通った | 試験 test_noesis_tools（20 件） | 2026-12-23 |
| `mcp-board` | AONEXIS の MCP サーバー → Noesis | - | Linux と同じ | 試験が通った | 試験 test_board（29 件）・test_board_auto（9 件） | 2026-12-23 |
| `mcp-patent` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_patent_tools（13 件） | 2026-12-23 |
| `mcp-research-store` | AONEXIS の MCP サーバー → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_research_evidence（15 件） | 2026-12-23 |
| `sbx-ops-level` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_dev_workspace_persist（43 件） | 2026-12-23 |
| `mcp-contract` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_addon_agent_mcp（30 件） | 2026-12-23 |
| `mcp-project-grants` | AONEXIS の MCP サーバー → Add-on（外部アプリ） | - | Linux と同じ | 試験が通った | 試験 test_addon_agent_mcp（30 件）・test_addon_execution（35 件） | 2026-12-23 |
| `mcp-project-cast` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_project_lab_cast（40 件） | 2026-12-23 |
| `mcp-addon-tools` | AONEXIS の MCP サーバー → Add-on（外部アプリ） | - | Linux と同じ | 試験が通った | 試験 test_addon_agent_mcp（30 件）・test_addon_execution（35 件） | 2026-12-23 |
| `nx-console-open` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 実際に動かした | 偽の Claude のアカウントとコンソールを作り、画面を読み、鍵をかけると閉じられない（409）・許した場所の外では開けないことを見た | 2026-12-23 |
| `nx-console-read` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） → backend（FastAPI） | - | Linux と同じ | 実際に動かした | 偽の Claude のアカウントとコンソールを作り、画面を読み、鍵をかけると閉じられない（409）・許した場所の外では開けないことを見た | 2026-12-23 |
| `nx-console-lock` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 実際に動かした | 偽の Claude のアカウントとコンソールを作り、画面を読み、鍵をかけると閉じられない（409）・許した場所の外では開けないことを見た | 2026-12-23 |
| `nx-console-lock-store` | backend（FastAPI） → ロックの保存（console-locks.json・0600） | - | Linux と同じ | 実際に動かした | 偽の Claude のアカウントとコンソールを作り、画面を読み、鍵をかけると閉じられない（409）・許した場所の外では開けないことを見た | 2026-12-23 |
| `nx-console-vanish-watch` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） → backend（FastAPI） | - | Linux と同じ | 実際に動かした | 鍵をかけたコンソールの tmux を外から消すと、見回りが気づいて続きから（--continue）開き直した | 2026-12-23 |
| `nx-console-restore` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 実際に動かした | 鍵をかけたコンソールの tmux を外から消すと、見回りが気づいて続きから（--continue）開き直した | 2026-12-23 |
| `nx-resume-inject` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 試験が通った | 試験 test_commander_resume（12 件） | 2026-12-28 |
| `nx-team-inject` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 実際に動かした | チームの板に仕事を作り、担当のコンソールへ文が届き、報告の後に確認の命令が作業フォルダで走って合格が板に出た。板は 0600 | 2026-12-23 |
| `nx-team-checks` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | - | Linux と同じ | 実際に動かした | チームの板に仕事を作り、担当のコンソールへ文が届き、報告の後に確認の命令が作業フォルダで走って合格が板に出た。板は 0600 | 2026-12-23 |
| `nx-team-retry-inject` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t2b（27 件） | 2026-12-23 |
| `nx-team-zen` | 鍵の保存（暗号化・0600） → OpenCode（serve・実行） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_zen（9 件） | 2026-12-23 |
| `skills-ledger` | backend（FastAPI） → Noesis | - | Linux と同じ | 試験が通った | 試験 test_skill_ledger（6 件）・test_skills_ledger_write_race（1 件） | 2026-12-23 |
| `skills-watch-egress` | 外向きの許可リスト proxy（egress_proxy。CLI の種類ごと） → 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | - | Linux と同じ | 試験が通った | 試験 test_skill_watch（13 件） | 2026-12-23 |
| `skills-watch-gate` | LLM ゲートウェイ（/api/v1/llm/v1） → 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | - | Linux と同じ | 試験が通った | 試験 test_skill_watch（13 件）・test_content_guard（19 件） | 2026-12-23 |
| `skills-watch-ui` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_skill_watch（13 件） | 2026-12-23 |
| `dev-test-ledger-read` | テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_testledger（4 件） | 2026-12-23 |
| `nx-team-git` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3b（44 件） | 2026-12-23 |
| `nx-team-handoff-inject` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3b（44 件） | 2026-12-23 |
| `nx-team-leader-mcp` | MCP の橋（stdio） → チームの板（teams.json） | - | Linux と同じ | 実際に動かした | 偽の Claude のリーダーが箱の中から、中継ごしに計画を書き、登録資料を調べ、偽の Codex へ仕事を振って待ち、終わりにした。リーダーは作業フォルダへ書けなかった | 2026-12-23 |
| `nx-team-worker-mcp` | MCP の橋（stdio） → AONEXIS の MCP サーバー | - | Linux と同じ | 実際に動かした | 偽の Claude・Codex・OpenCode を箱の中で動かし、作業フォルダへ書けて、中継ごしの道具（OpenCode はモデルも）に届き、添えた資料・チームの保管・許したスキルが読むだけで見えた。秘密・ほかのプロジェクト・LaunchAgents・AONEXIS と LLM の直の口は断られ、Claude と Codex は外へ直に出られず、proxy が許可リストの外を 403 で断って記録した | 2026-12-23 |
| `nx-team-swarm-tools` | MCP の橋（stdio） → チームの板（teams.json） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_swarm（18 件） | 2026-12-23 |
| `nx-team-swarm-capacity` | backend（FastAPI） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_swarm（18 件） | 2026-12-23 |
| `nx-team-leader-research-web` | MCP の橋（stdio） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3c（41 件） | 2026-12-23 |
| `nx-team-leader-research-knowledge` | MCP の橋（stdio） → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | 偽の Claude のリーダーが箱の中から、中継ごしに計画を書き、登録資料を調べ、偽の Codex へ仕事を振って待ち、終わりにした。リーダーは作業フォルダへ書けなかった | 2026-12-23 |
| `nx-team-worktree-merge` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3c（41 件） | 2026-12-23 |
| `nx-team-assistant-request` | AONEXIS の MCP サーバー → チームの板（teams.json） | - | Linux と同じ | 試験が通った | 試験 test_assistant_nexarch_tasks（8 件） | 2026-12-23 |
| `nx-team-remote` | backend（FastAPI） → 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | - | Linux と同じ | コードを読んだだけ | - | - |
| `nx-team-lent` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `nx-team-machines` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `nx-team-draft-llm` | Workflow エンジン・Project Lab → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | コードを読んだだけ | - | - |
| `nx-team-conversation-card` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_summary（7 件） | 2026-12-23 |
| `nx-team-models` | CLI アカウントのフォルダ（ログインの鍵が入る） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3b（44 件） | 2026-12-23 |
| `nx-team-role-console` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_roles_flex（9 件） | 2026-12-23 |
| `nx-team-handoff-choose` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_roles_flex（9 件） | 2026-12-23 |
| `nx-team-root` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | - | Linux と同じ | 試験が通った | 試験 test_commander_teams（13 件）・test_commander_team_defaults（8 件） | 2026-12-23 |
| `nx-team-inputs` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_inputs（9 件） | 2026-12-23 |
| `ws-auto-project` | backend（FastAPI） → CodeDEV（作業場所の置き場。Project Lab・OpenCode・Nexarch が共有） | - | Linux と同じ | 試験が通った | 試験 test_auto_projects（9 件） | 2026-12-23 |
| `nx-team-board` | backend（FastAPI） → チームの板（teams.json） | - | Linux と同じ | 実際に動かした | チームの板に仕事を作り、担当のコンソールへ文が届き、報告の後に確認の命令が作業フォルダで走って合格が板に出た。板は 0600 | 2026-12-23 |
| `nx-team-watch` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） → チームの板（teams.json） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_watch（12 件） | 2026-12-23 |
| `nx-claude-usage` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） → 使用率のファイル（usage・Codex の記録） | - | Linux と同じ | 実際に動かした | statusline へ使用率を渡すと、使用率と回復の時刻だけを 0600 のファイルに書いた | 2026-12-23 |
| `nx-codex-usage` | 使用率のファイル（usage・Codex の記録） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_commander_usage（6 件） | 2026-12-23 |
| `nx-accounts` | backend（FastAPI） → CLI アカウントのフォルダ（ログインの鍵が入る） | - | Linux と同じ | 実際に動かした | 偽の Claude のアカウントとコンソールを作り、画面を読み、鍵をかけると閉じられない（409）・許した場所の外では開けないことを見た | 2026-12-23 |
| `ext-flowapp-llm` | Workflow エンジン・Project Lab → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_flow_app（8 件・飛ばし 1） | 2026-12-23 |
| `ext-research-search` | Workflow エンジン・Project Lab → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_offline_research（20 件）・test_research_forums（9 件）・test_egress_unify（63 件） | 2026-12-23 |
| `ext-assistant-reply-images` | AI アシスタント（チャット） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_assistant_image_sources（5 件） | 2026-12-23 |
| `ext-web-collector` | backend（FastAPI） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | コードを読んだだけ | - | - |
| `ext-assistant-github` | OpenCode（serve・実行） → GitHub | - | Linux と同じ | 試験が通った | 試験 test_assistant_github（7 件） | 2026-12-23 |
| `ext-github-research` | Workflow エンジン・Project Lab → GitHub | - | Linux と同じ | 試験が通った | 試験 test_offline_research（20 件）・test_github_api（10 件） | 2026-12-23 |
| `ext-hf-search` | モデル管理 → Hugging Face | - | Linux と同じ | 試験が通った | 試験 test_hf_search（11 件） | 2026-12-23 |
| `ext-hf-catalog-details` | モデル管理 → Hugging Face | - | Linux と同じ | 試験が通った | 試験 test_model_catalog_models（17 件） | 2026-12-23 |
| `ext-hf-download` | backend（FastAPI） → Hugging Face | - | Linux と同じ | 試験が通った | 試験 test_hf_download（27 件）・test_malware_scan（24 件） | 2026-12-23 |
| `skills-fetch` | backend（FastAPI） → GitHub | - | Linux と同じ | 試験が通った | 試験 test_skill_sources（19 件） | 2026-12-23 |
| `skills-source-api` | backend（FastAPI） → GitHub | - | Linux と同じ | 試験が通った | 試験 test_skill_sources（19 件） | 2026-12-23 |
| `skills-asset-fetch` | backend（FastAPI） → PyPI・npm | - | Linux と同じ | 試験が通った | 試験 test_skill_assets（15 件） | 2026-12-23 |
| `skills-folder-intake` | backend（FastAPI） → スキルの隔離の置き場（data/skills/quarantine。許可までスキルの置き場へ入れない） | - | Linux と同じ | 実際に動かした | 許した場所のフォルダのスキルを隔離の置き場へ取り込み、静的な検査の判定が出た。外のフォルダは断った | 2026-12-23 |
| `skills-scan-llm` | backend（FastAPI） → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 試験が通った | 試験 test_skill_checks（73 件） | 2026-12-23 |
| `skills-deliver-opencode` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → 箱の OpenCode（sandbox） | - | Linux と同じ | 試験が通った | 試験 test_skill_delivery（18 件・飛ばし 1） | 2026-12-23 |
| `skills-serve-assistant` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → AI アシスタント（チャット） | - | Linux と同じ | 試験が通った | 試験 test_skill_serve（9 件） | 2026-12-23 |
| `skills-serve-mcp` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → AONEXIS の MCP サーバー | - | Linux と同じ | 試験が通った | 試験 test_skill_serve（9 件） | 2026-12-23 |
| `skills-serve-workflow` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → Workflow エンジン・Project Lab | - | Linux と同じ | 試験が通った | 試験 test_skill_serve（9 件） | 2026-12-23 |
| `ext-news-sources` | ニュース機能 → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_news_probe（16 件）・test_news_channels（20 件） | 2026-12-23 |
| `ext-knowledge-sources` | ナレッジ・特許・規格 → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_public_standards（17 件）・test_patent_egress（7 件） | 2026-12-23 |
| `ext-package-updates` | backend（FastAPI） → PyPI・npm | - | Linux と同じ | コードを読んだだけ | - | - |
| `ext-private-addon` | backend（FastAPI） → GitHub | - | Linux と同じ | コードを読んだだけ | - | - |
| `sbx-host-adb-stop` | 画面（frontend / React） → systemd・Podman・ホストの CLI | - | Linux と同じ | 試験が通った | 試験 test_dev_workspace_devices（10 件） | 2026-12-23 |
| `ext-feature-install` | backend（FastAPI） → PyPI・npm | - | Linux と同じ | 試験が通った | 試験 test_features（1 件）・test_cli_features（1 件） | 2026-12-23 |
| `ext-news-hub-link` | backend（FastAPI） → Noesis | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件・飛ばし 2）・test_news_hub_discovery（32 件・飛ばし 1） | 2026-12-23 |
| `ext-hub-expand` | ナレッジ・特許・規格 → Noesis | - | Linux と同じ | 試験が通った | 試験 test_hub_expand（15 件） | 2026-12-23 |
| `ext-hub-key-seal` | backend（FastAPI） → Noesis | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件・飛ばし 2） | 2026-12-23 |
| `llm-gw-noesis` | Noesis → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件・飛ばし 2）・test_gateway_status（10 件） | 2026-12-23 |
| `ext-news-hub-llm` | Noesis → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件・飛ばし 2） | 2026-12-23 |
| `ext-git-service` | backend（FastAPI） → GitHub | - | Linux と同じ | 試験が通った | 試験 test_gitrepos（6 件） | 2026-12-23 |
| `notify-assistant` | AI アシスタント（チャット） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_notify_events（18 件） | 2026-12-23 |
| `notify-team` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_team_notify_kinds（4 件）・test_commander_team_watch（12 件） | 2026-12-23 |
| `notify-commander` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_commander_resume（12 件） | 2026-12-28 |
| `notify-workspace` | OpenCode（serve・実行） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_dev_workspace_persist（43 件） | 2026-12-23 |
| `notify-project` | Workflow エンジン・Project Lab → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_project_lab_live_preview（16 件） | 2026-12-23 |
| `notify-media` | Add-on（外部アプリ） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_addon_execution（35 件） | 2026-12-23 |
| `notify-news` | ニュース機能 → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_news_rag_llm（48 件） | 2026-12-23 |
| `notify-disk` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | コードを読んだだけ | - | - |
| `notify-backup` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | コードを読んだだけ | - | - |
| `notify-model` | LLM ゲートウェイ（/api/v1/llm/v1） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_local_llm_gateway（9 件） | 2026-12-23 |
| `notify-node` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | コードを読んだだけ | - | - |
| `notify-addon` | Add-on（外部アプリ） → 通知の入口（notify_event） | - | Linux と同じ | コードを読んだだけ | - | - |
| `notify-alert` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_alerts（14 件） | 2026-12-23 |
| `notify-noesis-watch` | Noesis → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_noesis_watch（7 件） | 2026-12-23 |
| `notify-patent` | ナレッジ・特許・規格 → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_patent_watch（8 件） | 2026-12-23 |
| `notify-webpush` | 通知の入口（notify_event） → Web Push（Apple・Google の push service） | - | Linux と同じ | 試験が通った | 試験 test_web_push（11 件）・test_notify_events（18 件） | 2026-12-23 |
| `notify-channels` | backend（FastAPI） → Discord・Slack・メール | - | Linux と同じ | 試験が通った | 試験 test_notify_events（18 件）・test_alerts（14 件） | 2026-12-23 |
| `sec-cloud-keys` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 試験が通った | 試験 test_cloud_models（61 件）・test_keystore（6 件） | 2026-12-23 |
| `sec-research-keys` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `sec-gateway-key` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `sec-hub-token` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件・飛ばし 2） | 2026-12-23 |
| `sec-vapid` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `sec-sessions` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `sec-mcp-token` | backend（FastAPI） → MCP の橋（stdio） | - | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-23 |
| `sec-cli-login` | CLI アカウントのフォルダ（ログインの鍵が入る） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 試験が通った | 試験 test_commander_accounts（19 件） | 2026-12-23 |

## 置き換え（30 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `ui-api-core` | 画面（frontend / React） → backend（FastAPI） | Apps の起動・停止は launchd（com.controldeck.unit.*）。Files の拒否の場所は、大文字小文字と濁点の書き方をそろえて比べ、Mac の鍵束・ログイン時に動く場所・ブラウザやメールの中身も加える<br>`backend/app/platforms/launchd_units.py` | Linux と同じ | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `ui-api-monitor` | 画面（frontend / React） → backend（FastAPI） | CPU・メモリ・GPU・温度は psutil と ioreg から読む。電源の予約と、診断の常駐サービスは launchd から<br>`backend/app/platforms/macos.py` | Linux と同じ | 実際に動かした | 機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た | 2026-12-23 |
| `work-box` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | 写しと箱の /tmp だけに書ける箱。別の名前（/aonexis-work）でつなぐ仕組みは無いので、実際の場所を伝え、支度の venv の中の道も書き直す<br>`backend/app/platforms/mac_tool.py` | Linux より弱い | コードを読んだだけ | - | - |
| `power-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → systemd・Podman・ホストの CLI | 眠らせるのは pmset、電源を切るのは System Events（初回だけ、この Mac の画面で許可が要る）<br>`backend/app/platforms/macos.py` | Linux と同じ | コードを読んだだけ | - | - |
| `llm-local-llama` | LLM ゲートウェイ（/api/v1/llm/v1） → llama.cpp | systemd の unit の代わりに launchd で llama-server（Metal）を起動・停止する<br>`backend/app/platforms/launchd_units.py` | Linux と同じ | 試験が通った | 試験 test_llama_runtime（50 件）・test_local_llm_gateway（9 件） | 2026-12-23 |
| `model-share-settings` | 画面（frontend / React） → モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | 入・切は launchd の起動・停止。指示書は、入にするときに本体が書く。設定の画面は同じ<br>`backend/app/platforms/launchd_units.py` | Linux と同じ | 実際に動かした | モデルの共有を入にすると launchd で起動して一覧を返し、切にすると止まることを見た | 2026-12-23 |
| `asst-opencode-serve` | AI アシスタント（チャット） → OpenCode（serve・実行） | OpenCode の会話のサーバーを sandbox-exec の箱で起こす。箱が作れないときは、箱なしで動かさずに断る<br>`backend/app/integrations/opencode/chat_server.py` | Linux より弱い | 実際に動かした | 偽の `opencode serve` を箱で起こし、会話の返事が画面側へ流れた。箱からは中継の 1 つの口だけで道具とモデルに届き、許していない口は 403、AONEXIS と LLM の直の口・秘密・ほかのプロジェクトは断られた。止めると箱も中継も消えた。外（インターネット）へは直に出られる作りのまま（Linux と同じ） | 2026-12-23 |
| `mcp-lab` | AONEXIS の MCP サーバー → Workflow エンジン・Project Lab | Project Lab の実行を sandbox-exec の箱で動かす。プロジェクトの中だけに書ける<br>`backend/app/project_lab/run_box.py` | Linux より弱い | 実際に動かした | 1 ファイルの実行でログと終わりが返り、プロジェクトの中へは書けて、秘密・~/.ssh・外への書き込みは断られた。Web の実行は preview が開き、止めると開かなくなった | 2026-12-23 |
| `mcp-diagnostics` | AONEXIS の MCP サーバー → backend（FastAPI） | journal の代わりに、常駐の異常終了は launchd の状態から、メモリ不足で止められたプロセスは OS の記録（JetsamEvent）から読む<br>`backend/app/platforms/macos.py` | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-28 |
| `mcp-ops` | AONEXIS の MCP サーバー → systemd・Podman・ホストの CLI | 常駐の一覧・様子・起動・停止・再起動は launchd、ログは常駐の出力のファイル、ポートはプロセスごとの待受から読む。本体の再起動は、自分に終了の合図を送って launchd に起こさせる<br>`backend/app/platforms/macos.py` | Linux と同じ | 試験が通った | 試験 test_ops_tools（77 件）・test_macos_ops_tools（21 件） | 2026-12-28 |
| `nx-team-run` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | Claude・Codex・OpenCode を sandbox-exec の箱で動かす。箱が作れないときは断る<br>`backend/app/commander/team_runner.py` | Linux より弱い | 実際に動かした | 偽の Claude・Codex・OpenCode を箱の中で動かし、作業フォルダへ書けて、中継ごしの道具（OpenCode はモデルも）に届き、添えた資料・チームの保管・許したスキルが読むだけで見えた。秘密・ほかのプロジェクト・LaunchAgents・AONEXIS と LLM の直の口は断られ、Claude と Codex は外へ直に出られず、proxy が許可リストの外を 403 で断って記録した | 2026-12-23 |
| `nx-team-box` | backend（FastAPI） → CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | 担い手の箱。作業フォルダだけに書けて、外へは許可リストの proxy だけ<br>`backend/app/maintenance/cli_box.py` | Linux より弱い | 実際に動かした | 偽の Claude・Codex・OpenCode を箱の中で動かし、作業フォルダへ書けて、中継ごしの道具（OpenCode はモデルも）に届き、添えた資料・チームの保管・許したスキルが読むだけで見えた。秘密・ほかのプロジェクト・LaunchAgents・AONEXIS と LLM の直の口は断られ、Claude と Codex は外へ直に出られず、proxy が許可リストの外を 403 で断って記録した | 2026-12-23 |
| `box-egress` | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） → 外向きの許可リスト proxy（egress_proxy。CLI の種類ごと） | 箱の外向きの通信を許可リストだけに絞る proxy。proxy は箱の外で動き、箱の中の口は実行ごとに空いた番号を使う<br>`backend/app/maintenance/cli_box.py` | Linux より弱い | 試験が通った | 試験 test_mac_sandbox（36 件）・test_egress_proxy_lifecycle（3 件） | 2026-12-23 |
| `dev-test-run` | テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests） → systemd・Podman・ホストの CLI | systemd の scope の代わりに、別の session で流して終わりに process group ごと止める<br>`tools/testharness/testharness/cordon.py` | Linux より弱い | 試験が通った | 試験 test_testharness（10 件・飛ばし 13） | 2026-12-23 |
| `box-relay-cli` | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） → AONEXIS の MCP サーバー | 箱の外の中継が、許した口だけを通す。箱の中には本物のトークンを置かない<br>`backend/app/maintenance/cli_box.py` | Linux より弱い | 実際に動かした | 偽の Claude・Codex・OpenCode を箱の中で動かし、作業フォルダへ書けて、中継ごしの道具（OpenCode はモデルも）に届き、添えた資料・チームの保管・許したスキルが読むだけで見えた。秘密・ほかのプロジェクト・LaunchAgents・AONEXIS と LLM の直の口は断られ、Claude と Codex は外へ直に出られず、proxy が許可リストの外を 403 で断って記録した | 2026-12-23 |
| `nx-team-leader-run` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | チームリーダーを、読むだけの箱の Claude・Codex で動かす<br>`backend/app/commander/team_runner.py` | Linux より弱い | 実際に動かした | 偽の Claude のリーダーが箱の中から、中継ごしに計画を書き、登録資料を調べ、偽の Codex へ仕事を振って待ち、終わりにした。リーダーは作業フォルダへ書けなかった | 2026-12-23 |
| `nx-team-box-outputs` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | チームの保管を、箱へ読むだけで見せる。別の名前（/team-outputs）でつなぐ仕組みは無いので、実際の場所を伝える<br>`backend/app/platforms/mac_tool.py` | Linux より弱い | 実際に動かした | 偽の Claude・Codex・OpenCode を箱の中で動かし、作業フォルダへ書けて、中継ごしの道具（OpenCode はモデルも）に届き、添えた資料・チームの保管・許したスキルが読むだけで見えた。秘密・ほかのプロジェクト・LaunchAgents・AONEXIS と LLM の直の口は断られ、Claude と Codex は外へ直に出られず、proxy が許可リストの外を 403 で断って記録した | 2026-12-23 |
| `nx-team-box-inputs` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | 添えた資料の写しを、箱へ読むだけで見せる。別の名前（/team-inputs）でつなぐ仕組みは無いので、実際の場所を伝える<br>`backend/app/platforms/mac_tool.py` | Linux より弱い | 実際に動かした | 偽の Claude・Codex・OpenCode を箱の中で動かし、作業フォルダへ書けて、中継ごしの道具（OpenCode はモデルも）に届き、添えた資料・チームの保管・許したスキルが読むだけで見えた。秘密・ほかのプロジェクト・LaunchAgents・AONEXIS と LLM の直の口は断られ、Claude と Codex は外へ直に出られず、proxy が許可リストの外を 403 で断って記録した | 2026-12-23 |
| `nx-automation-inject` | backend（FastAPI） → Terminal（tmux・PTY） | 予約は本体が 1 秒ごとに時刻を見て、時刻が来たら同じ送る係を動かす。送る係は本体の外で動く<br>`backend/app/terminals/automation_clock.py` | Linux と同じ | 実際に動かした | 定型の命令を登録して実行し、対象の Terminal に届くことを見た。3 秒後の予約も時刻どおりに走り、出力が読めた | 2026-12-23 |
| `ext-runtime-fetch` | backend（FastAPI） → GitHub | llama.cpp は macOS arm64（Metal）の配布物を取る。相手・ハッシュの照合は同じ<br>`backend/app/models_mgmt/llama.py` | Linux と同じ | 試験が通った | 試験 test_release_assets（9 件） | 2026-12-23 |
| `skills-deliver-box` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | 許したスキルの写しを、箱の Claude・Codex へ読むだけで見せる<br>`backend/app/maintenance/cli_box.py` | Linux より弱い | 実際に動かした | 偽の Claude・Codex・OpenCode を箱の中で動かし、作業フォルダへ書けて、中継ごしの道具（OpenCode はモデルも）に届き、添えた資料・チームの保管・許したスキルが読むだけで見えた。秘密・ほかのプロジェクト・LaunchAgents・AONEXIS と LLM の直の口は断られ、Claude と Codex は外へ直に出られず、proxy が許可リストの外を 403 で断って記録した | 2026-12-23 |
| `skills-deep-check` | backend（FastAPI） → CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | 精密検査の Claude・Codex を、読むだけの箱で動かす。箱が作れないときは断る<br>`backend/app/skills/deep_check.py` | Linux より弱い | 実際に動かした | 偽の Claude と Codex を、精密検査と同じ箱（読むだけ・道具なし・外へは許可リストだけ）で起こし、返事を受け取った。公開のスキルを取って判定までは動かしていない | 2026-12-23 |
| `ext-app-health` | backend（FastAPI） → 公開インターネット（Web・学術・フォーラム） | http・tcp は同じ。確認の命令（command）は sandbox-exec で、どこにも書けない形で動かす<br>`backend/app/platforms/macos.py` | Linux より弱い | 実際に動かした | 管理者が許した命令は書けない場所で動いて成否が出て、書こうとした命令は失敗、長い命令は時間切れで止まった。URL の確認は 200 で合格 | 2026-12-23 |
| `ext-release-update` | backend（FastAPI） → GitHub | Release の確認と取得は同じ。入れ替えと再起動は launchd の一度きりの仕事で行う<br>`backend/app/platforms/launchd_web.py` | Linux と同じ | 試験が通った | 試験 test_release_check（6 件）・test_github_api（10 件）・test_macos_self_update（38 件） | 2026-12-23 |
| `sbx-lean-check` | backend（FastAPI） → 箱の OpenCode（sandbox） | 証明の照合を、通信の無い sandbox-exec の箱で動かす。箱が作れないときは、箱なしで動かさずに断る<br>`backend/app/commander/lean_check.py` | Linux より弱い | 実際に動かした | 偽の Lean を箱で動かして照合が通った。箱からは秘密・AONEXIS の口・作業フォルダの外への書き込みが断られた。本物の Lean は動かしていない | 2026-12-23 |
| `notify-update` | backend（FastAPI） → 通知の入口（notify_event） | 本体の更新（launchd での入れ替え）の結果を同じ形で知らせる<br>`backend/app/platforms/launchd_web.py` | Linux と同じ | 試験が通った | 試験 test_auto_update（45 件）・test_macos_self_update（38 件） | 2026-12-23 |
| `sbx-relay-llm` | 箱の OpenCode（sandbox） → 箱の中継（sandbox_gateway） | 箱から届くのは中継の 1 つの口だけ。中継は箱の外で動く<br>`backend/app/maintenance/sandbox_gateway.py` | Linux より弱い | 実際に動かした | git のプロジェクトから作業場を作り、箱の中で直してコミットし、アプリを動かして preview を開き、関門を通していない間は取り込みを断り、管理者の「それでも取り込む」で元のリポジトリの別のブランチへ入れ、消した。箱からは中継のモデルの一覧と道具の一覧だけが通り、利用者の一覧とモデルの切り替えは 403、秘密・元のフォルダ・AONEXIS の直の口・外への通信は断られた。AONEXIS 本体の作業場（複製・PR）と、関門の合格は確かめていない | 2026-12-23 |
| `sbx-relay-mcp` | 箱の OpenCode（sandbox） → AONEXIS の MCP サーバー | 箱から届くのは中継の 1 つの口だけ。トークンは箱の外の中継だけが持つ<br>`backend/app/maintenance/sandbox_gateway.py` | Linux より弱い | 実際に動かした | git のプロジェクトから作業場を作り、箱の中で直してコミットし、アプリを動かして preview を開き、関門を通していない間は取り込みを断り、管理者の「それでも取り込む」で元のリポジトリの別のブランチへ入れ、消した。箱からは中継のモデルの一覧と道具の一覧だけが通り、利用者の一覧とモデルの切り替えは 403、秘密・元のフォルダ・AONEXIS の直の口・外への通信は断られた。AONEXIS 本体の作業場（複製・PR）と、関門の合格は確かめていない | 2026-12-23 |
| `sbx-assistant-pod` | 箱の OpenCode（sandbox） → 箱の中継（sandbox_gateway） | AI アシスタントの OpenCode の箱。Linux の pod の代わりに、つなげる番号を中継の 1 つだけに絞る<br>`backend/app/platforms/mac_tool.py` | Linux より弱い | 実際に動かした | 偽の `opencode serve` を箱で起こし、会話の返事が画面側へ流れた。箱からは中継の 1 つの口だけで道具とモデルに届き、許していない口は 403、AONEXIS と LLM の直の口・秘密・ほかのプロジェクトは断られた。止めると箱も中継も消えた。外（インターネット）へは直に出られる作りのまま（Linux と同じ） | 2026-12-23 |
| `sbx-lifecycle` | backend（FastAPI） → systemd・Podman・ホストの CLI | 作業場を sandbox-exec の箱で動かす。止めると、箱の中の全部のプロセスを止める<br>`backend/app/maintenance/sandbox.py` | Linux より弱い | 実際に動かした | git のプロジェクトから作業場を作り、箱の中で直してコミットし、アプリを動かして preview を開き、関門を通していない間は取り込みを断り、管理者の「それでも取り込む」で元のリポジトリの別のブランチへ入れ、消した。箱からは中継のモデルの一覧と道具の一覧だけが通り、利用者の一覧とモデルの切り替えは 403、秘密・元のフォルダ・AONEXIS の直の口・外への通信は断られた。AONEXIS 本体の作業場（複製・PR）と、関門の合格は確かめていない | 2026-12-23 |

## 作業中（0 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|

## Mac には無い（14 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `companion-usb-provision` | backend（FastAPI） → ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | USB の口を Linux の /sys から探す作りで、Mac の口（/dev/cu.*）をまだ探せない | - | - | - | - |
| `llm-local-strata` | LLM ゲートウェイ（/api/v1/llm/v1） → Strata | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `llm-local-maya` | LLM ゲートウェイ（/api/v1/llm/v1） → Maya | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `llm-local-radiance` | LLM ゲートウェイ（/api/v1/llm/v1） → Radiance | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `llm-local-sly` | LLM ゲートウェイ（/api/v1/llm/v1） → Sly-Radiance | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `skills-scan-box` | backend（FastAPI） → スキルの試しの箱（検査用の使い捨て。ネットワークなし・おとりの秘密だけ・読み取り専用のスキル） | 台本の通信とファイルの読み書きを strace で見る作りで、Mac に strace が無い | - | - | - | - |
| `ext-android-sdk` | backend（FastAPI） → Google の公式配布（dl.google.com。Android SDK の cmdline-tools と sdkmanager の取得先） | AONEXIS の導入の手順と取る物が Linux 用だけ | - | - | - | - |
| `ext-lean-toolchain` | backend（FastAPI） → GitHub | 取る物が Linux 用だけ | - | - | - | - |
| `ext-box-playwright` | backend（FastAPI） → PyPI・npm | 取る物が Linux 用だけで、Mac の箱の中では Chrome を安全に動かせない | - | - | - | - |
| `sbx-box-playwright` | 箱の OpenCode（sandbox） → backend（FastAPI） | 箱へ渡す Playwright を導入できない（Linux 用だけ）。Mac の箱の中では Chrome を安全に動かせない | - | - | - | - |
| `sbx-android-sdk` | 箱の OpenCode（sandbox） → backend（FastAPI） | 箱へ渡す Android SDK を導入できない（Linux 用だけ） | - | - | - | - |
| `sys-server-mode` | 画面（frontend / React） → systemd・Podman・ホストの CLI | Linux のデスクトップ（gdm）を止めてメモリを空ける働き。Mac の画面は止められない | - | - | - | - |
| `sbx-usb-devices` | 箱の OpenCode（sandbox） → ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | USB の機器を Linux の /sys から探し、podman の --device で渡す作り。Mac の箱には渡す口が無く、頼まれても断る | - | - | - | - |
| `sbx-usb-muxd` | 箱の OpenCode（sandbox） → ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | Linux の usbmuxd のソケットを箱へ渡す線。Mac では iPhone の開発を Xcode が直接行う | - | - | - | - |

## Mac だけ（10 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `mac-app-window` | AONEXIS.app（窓とメニューバー） → 画面（frontend / React） | 画面の操作・表示（同じ Web の画面を窓に出す。ログインも同じ）<br>`deploy/macos/app/WebScreen.swift`<br>`deploy/macos/build-app.sh` | Linux と同じ | 試験が通った | 試験 test_macos_service（24 件） | 2026-12-23 |
| `mac-app-menu` | AONEXIS.app（窓とメニューバー） → launchd（Mac の常駐の管理） | 本体と LLM の起動・停止・再起動・ログイン時の自動起動の入切（決まった名前の常駐だけ）<br>`deploy/macos/app/Services.swift` | Linux と同じ | 試験が通った | 試験 test_macos_service（24 件） | 2026-12-23 |
| `mac-autostart` | launchd（Mac の常駐の管理） → backend（FastAPI） | ログイン時の AONEXIS の起動と、落ちたときの起動し直し<br>`deploy/macos/service.sh`<br>`deploy/macos/run-web.sh`<br>`deploy/macos/install.sh` | Linux と同じ | 試験が通った | 試験 test_macos_service（24 件） | 2026-12-23 |
| `mac-awake` | launchd（Mac の常駐の管理） → この Mac（電源・ログ・計測） | caffeinate でスリープを防ぐ（電源につないでいる間）<br>`deploy/macos/install.sh` | Linux と同じ | 試験が通った | 試験 test_macos_service（24 件） | 2026-12-23 |
| `mac-log-rotate` | launchd（Mac の常駐の管理） → この Mac（電源・ログ・計測） | 1 時間ごとにログを圧縮し、古い世代を消す<br>`deploy/macos/rotate-logs.sh` | Linux と同じ | 試験が通った | 試験 test_macos_service（24 件） | 2026-12-23 |
| `mac-host-state` | この Mac（電源・ログ・計測） → backend（FastAPI） | メモリ・CPU・GPU の値（psutil・ioreg。読むだけ）<br>`backend/app/platforms/macos.py` | Linux と同じ | 実際に動かした | 機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た | 2026-12-23 |
| `mac-launchd-units` | backend（FastAPI） → launchd（Mac の常駐の管理） | アプリ・llama.cpp・MLX の常駐の登録・起動・停止（置き場所の印が付いた com.controldeck.unit.* だけ）<br>`backend/app/platforms/launchd_units.py` | Linux と同じ | 実際に動かした | アプリを登録して起動すると launchd に自分の印の常駐が増え、動いている状態になり、停止で消えることを見た | 2026-12-23 |
| `mac-splash-control` | backend（FastAPI） → launchd（Mac の常駐の管理） | Splash の起動・停止・自動起動（com.controldeck.llm だけ）<br>`backend/app/models_mgmt/splash.py`<br>`backend/app/platforms/macos.py` | Linux と同じ | 試験が通った | 試験 test_splash_runtime（11 件） | 2026-12-23 |
| `mac-splash-inference` | LLM ゲートウェイ（/api/v1/llm/v1） → Splash（Mac の LLM サーバー） | ゲートウェイから 127.0.0.1 の Splash への要求（推論ノードの登録として扱う）<br>`backend/app/models_mgmt/splash.py`<br>`backend/app/models_mgmt/node_router.py` | Linux と同じ | 試験が通った | 試験 test_splash_runtime（11 件） | 2026-12-23 |
| `mac-mlx-inference` | LLM ゲートウェイ（/api/v1/llm/v1） → MLX（mlx-vlm のサーバー） | ゲートウェイから 127.0.0.1 の MLX のサーバーへの要求（登録ごとの常駐。サーバーだけが知る鍵を付ける。外の画像の URL は断る）<br>`backend/app/models_mgmt/mlx.py`<br>`backend/app/models_mgmt/mlx_serve.py` | Linux と同じ | コードを読んだだけ | - | - |
