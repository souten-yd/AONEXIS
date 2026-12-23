# 情報の伝達ルートの地図（Mac）

**このファイルは `./deck.sh route-map` が `backend/app/route_map_macos.py` と証拠の記録から作る。手で編集しない**。
線そのもの（何が流れるか・守りの意味）は [ROUTE-MAP.md](ROUTE-MAP.md)。ここには、同じ線が Mac でどうなるかだけを書く。
証拠は `deploy/macos/check-routes.py --tests --record` が、使い捨ての AONEXIS と偽の相手で実際に動かして記録する。記録の無い線は「コードを読んだだけ」。

- 線: 224 本（地図の 215 本と、Mac だけの 9 本）
- 分類: 同じ 176・置き換え 6・作業中 25・Mac には無い 8・Mac だけ 9
- 証拠（Mac に無い 8 本を除く）: 実際に動かした 42・試験が通った 144・コードを読んだだけ 13・通らない 17

## 守りが弱い線

| 線 | 守り | 何が違うか | 動かして見つけたこと |
|---|---|---|---|
| `ui-api-core` | Linux より弱い | 拒否の場所（~/.ssh など）を文字の一致で見るので、大文字小文字を区別しない Mac では名前を変えると通る。~/Library/LaunchAgents と ~/Library/Keychains も拒否の場所に入っていない（ホームを許可したときだけ効く穴） | 拒否の場所を、大文字小文字を変えた名前で読めました: .SSH/id_test・.Claude/.credentials.json |
| `model-share-http` | Linux より弱い | 非公開・除外の名前を大文字小文字つきで比べるので、名前の大文字小文字を変えると非公開のモデルを渡す | 非公開にしたモデルを、大文字小文字を変えた名前で取れました |
| `ui-api-models` | Linux と同じ | - | 拒否の場所を、大文字小文字を変えた名前で読めました: .SSH/id_test・.Claude/.credentials.json |
| `ui-api-opencode` | Linux と同じ | - | 拒否の場所を、大文字小文字を変えた名前で読めました: .SSH/id_test・.Claude/.credentials.json |
| `nx-console-open` | Linux と同じ | - | 拒否の場所を、大文字小文字を変えた名前で読めました: .SSH/id_test・.Claude/.credentials.json |
| `nx-team-box-inputs` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | 拒否の場所を、大文字小文字を変えた名前で読めました: .SSH/id_test・.Claude/.credentials.json |
| `skills-folder-intake` | Linux と同じ | - | 拒否の場所を、大文字小文字を変えた名前で読めました: .SSH/id_test・.Claude/.credentials.json |
| `model-share-settings` | Linux より弱い | 根にできない場所の一覧が Linux の置き場だけで、~/Library（鍵・自動起動）を断らない | - |
| `dev-test-run` | Linux より弱い | session を抜けた子は止められない。残り物の掃除と、結果の仕分けは /proc を読む作りで動かない | - |
| `sbx-lean-check` | Linux より弱い | ネットワークを切れず、作業フォルダの外も見える。担い手が書いた証明を、箱なしで動かす | - |
| `asst-opencode-serve` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `nx-team-run` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `nx-team-box` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `box-egress` | まだ無い | 許可リストの外を断る働きは Mac でも確かめた。箱の側から他の道を塞ぐ守りがまだ無い | - |
| `box-relay-cli` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `nx-team-leader-run` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `nx-team-box-outputs` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `skills-scan-box` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `skills-deliver-box` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `skills-deep-check` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `sbx-box-playwright` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `sbx-android-sdk` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `sbx-relay-llm` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `sbx-relay-mcp` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `sbx-assistant-pod` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |
| `sbx-lifecycle` | まだ無い | 隔離の守りは箱ができてから。いまは動かさないので、弱い形では流れない | - |

## 通らない線・一部が動かない線

| 線 | 証拠 | 動かない所 |
|---|---|---|
| `llm-gw-workflows` | 通らない | 登録したノード（Splash と同じ形）のモデルを Workflow の LLM ノードで使えません（ノード llm.chat が失敗しました: LLM エラー 401: {"detail":"APIキーが正しくありません"}） |
| `asst-opencode-serve` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `nx-team-run` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `nx-team-box` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `box-egress` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `box-relay-cli` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `nx-team-box-outputs` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `nx-automation-inject` | 通らない | 定型の命令を送れません（503 systemd user serviceを開始できません） |
| `skills-scan-box` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `skills-deliver-box` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `skills-deep-check` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `sbx-box-playwright` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `sbx-android-sdk` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `sbx-relay-llm` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `sbx-relay-mcp` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `sbx-assistant-pod` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `sbx-lifecycle` | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） |
| `ui-api-core` | 実際に動かした | Files の圧縮ができません（403 原子的な上書き防止を利用できません） / Logs の journal は読めない（journalctl が無い） |
| `companion-device-noesis` | 試験が通った | 知識の地図の絵は、日本語のフォントを Linux の置き場から探すので 503 になる |
| `ui-api-workflows` | 実際に動かした | Project Lab の実行は systemd-run が前提で、Mac では始められない |
| `ui-api-monitor` | 実際に動かした | バックアップを作れません（500） / 電源の予約（systemd の timer）とファンの操作は使えない。診断の「常駐サービス」は systemctl が無いので注意になる |
| `ui-api-opencode` | 試験が通った | 会話と実行は systemd-run が前提で、Mac では始められない |
| `llm-visual-review` | 試験が通った | Chrome を PATH からだけ探すので、/Applications の Chrome を見つけられない |
| `llm-direct-local` | 試験が通った | 鍵つきの会話は、手元の llama.cpp を本人確認できず断る（/proc を読む作り）。Splash は使える |
| `model-share-settings` | 試験が通った | 入・切は unit の名前が cdapp- で始まらず、launchd への読み替えの対象にならない |
| `llm-news-cpu` | コードを読んだだけ | 試験 test_news_cpu_llm が Mac で 1 件落ちる（合格 9 件） |
| `llm-ocw-ocr-cpu` | コードを読んだだけ | 試験 test_ocw_push が Mac で 1 件落ちる（合格 26 件） |
| `mcp-lab` | 試験が通った | Project Lab の実行は systemd-run が前提で、Mac では始められない |
| `mcp-ui-check` | コードを読んだだけ | 試験 test_ui_check が Mac で 1 件落ちる（合格 32 件） / Chrome を PATH からだけ探すので、/Applications の Chrome を見つけられない |
| `mcp-ops` | 試験が通った | バックアップを作れません（500） |
| `nx-resume-inject` | 試験が通った | 普通の Terminal で動く AI の CLI は、親子の process を /proc で見る作りなので見つけられない |
| `dev-test-run` | コードを読んだだけ | 試験 test_testharness が Mac で 8 件落ちる（合格 10 件） |
| `nx-team-leader-mcp` | 試験が通った | 箱が無いので、呼ぶ側のチームリーダーがまだ走らない |
| `nx-team-worker-mcp` | 試験が通った | 箱が無いので、呼ぶ側の担い手がまだ走らない |
| `nx-team-swarm-tools` | 試験が通った | 箱が無いので、呼ぶ側の担い手がまだ走らない |
| `nx-team-leader-research-web` | 試験が通った | 箱が無いので、呼ぶ側のチームリーダーがまだ走らない |
| `nx-team-leader-research-knowledge` | 試験が通った | 箱が無いので、呼ぶ側のチームリーダーがまだ走らない |
| `ext-web-collector` | 試験が通った | Chrome を PATH からだけ探すので、/Applications の Chrome を見つけられない |
| `ext-assistant-github` | 試験が通った | gh は /usr/bin だけを見る所があり、Homebrew の gh を使えない |
| `skills-deliver-opencode` | 試験が通った | 渡す先の OpenCode が Mac ではまだ走らない |
| `ext-app-health` | 試験が通った | 確認の命令（command）は systemd-run で囲む作りで、Mac では使えない。http・tcp は使える |
| `notify-workspace` | 試験が通った | 作業場（箱）がまだ無いので、出来事が起きない |
| `notify-project` | 試験が通った | Project Lab の実行が Mac で始まらないので、終わりの知らせも出ない |
| `mac-app-window` | コードを読んだだけ | 試験 test_macos_service が Mac で 2 件落ちる（合格 22 件） |
| `mac-app-menu` | コードを読んだだけ | 試験 test_macos_service が Mac で 2 件落ちる（合格 22 件） |
| `mac-autostart` | コードを読んだだけ | 試験 test_macos_service が Mac で 2 件落ちる（合格 22 件） |
| `mac-awake` | コードを読んだだけ | 試験 test_macos_service が Mac で 2 件落ちる（合格 22 件） |
| `mac-log-rotate` | コードを読んだだけ | 試験 test_macos_service が Mac で 2 件落ちる（合格 22 件） |

## 置き換えと Mac だけの線の図

```mermaid
flowchart LR
  frontend["画面（frontend / React）"]
  backend["backend（FastAPI）"]
  gateway["LLM ゲートウェイ（/api/v1/llm/v1）"]
  llama["llama.cpp"]
  model_files["モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体）"]
  test_harness["テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests）"]
  host_systemd["systemd・Podman・ホストの CLI"]
  github["GitHub"]
  mac_app["AONEXIS.app（窓とメニューバー）"]
  launchd["launchd（Mac の常駐の管理）"]
  mac_host["この Mac（電源・ログ・計測）"]
  splash["Splash（Mac の LLM サーバー）"]
  frontend -->|"ui-api-core"| backend
  frontend -->|"ui-api-monitor"| backend
  gateway -->|"llm-local-llama"| llama
  frontend -->|"model-share-settings"| model_files
  test_harness -->|"dev-test-run"| host_systemd
  backend -->|"ext-runtime-fetch"| github
  mac_app -->|"mac-app-window"| frontend
  mac_app -->|"mac-app-menu"| launchd
  launchd -->|"mac-autostart"| backend
  launchd -->|"mac-awake"| mac_host
  launchd -->|"mac-log-rotate"| mac_host
  mac_host -->|"mac-host-state"| backend
  backend -->|"mac-launchd-units"| launchd
  backend -->|"mac-splash-control"| launchd
  gateway -->|"mac-splash-inference"| splash
```

## 同じ（176 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `ui-browser` | 利用者（ブラウザ・iPhone） → 画面（frontend / React） | - | Linux と同じ | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `ui-api-route-maps` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `ui-api-models` | 画面（frontend / React） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_runtime_catalog（29 件）・test_model_catalog_models（17 件）・test_model_fit_admission（11 件）・test_llama_runtime（48 件） | 2026-12-23 |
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
| `asst-knowledge-tools` | AI アシスタント（チャット） → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_knowledge_documents（33 件）・test_protection（28 件）・test_chat_tools（13 件） | 2026-12-23 |
| `asst-memory` | AI アシスタント（チャット） → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_chat_memory（30 件）・test_protection（28 件） | 2026-12-23 |
| `news-knowledge-write` | ニュース機能 → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_news_rag_llm（48 件）・test_ingest_stage1（10 件） | 2026-12-23 |
| `wf-rag-nodes` | Workflow エンジン・Project Lab → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_protection（28 件）・test_workflow_nodes_v2（13 件） | 2026-12-23 |
| `search-unified` | 画面（frontend / React） → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | 資料集に文書を入れ、串刺し検索で見つかることと、区分の表を読めることを見た | 2026-12-23 |
| `knowledge-access-categories` | 画面（frontend / React） → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | 資料集に文書を入れ、串刺し検索で見つかることと、区分の表を読めることを見た | 2026-12-23 |
| `llm-search-translate` | ナレッジ・特許・規格 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_unified_search（22 件） | 2026-12-23 |
| `ui-api-news` | 画面（frontend / React） → ニュース機能 | - | Linux と同じ | 実際に動かした | 機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た | 2026-12-23 |
| `knowledge-atlas-llm` | ナレッジ・特許・規格 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_atlas_queue（12 件）・test_atlas_worker（5 件） | 2026-12-23 |
| `ui-api-translate` | 画面（frontend / React） → ニュース機能 | - | Linux と同じ | 試験が通った | 試験 test_doc_translate（7 件）・test_translate_queue（9 件） | 2026-12-23 |
| `ui-api-opencode` | 画面（frontend / React） → OpenCode（serve・実行） | - | Linux と同じ | 試験が通った | 試験 test_opencode_workflow（16 件）・test_opencode_roles（22 件） | 2026-12-23 |
| `ui-api-keys` | 画面（frontend / React） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `ui-terminal-ws` | 画面（frontend / React） → Terminal（tmux・PTY） | - | Linux と同じ | 実際に動かした | tmux のセッションを作り、WebSocket で打った命令の出力が戻って、閉じられることを見た | 2026-12-23 |
| `llm-gw-opencode` | OpenCode（serve・実行） → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 試験が通った | 試験 test_llm_gateway（21 件）・test_opencode_child_models（16 件） | 2026-12-23 |
| `llm-gw-assistant` | AI アシスタント（チャット） → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 実際に動かした | 会話を作って送り、偽の LLM の返事が会話に入ることを見た | 2026-12-23 |
| `llm-gw-workflows` | Workflow エンジン・Project Lab → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 通らない | 登録したノード（Splash と同じ形）のモデルを Workflow の LLM ノードで使えません（ノード llm.chat が失敗しました: LLM エラー 401: {"detail":"APIキーが正しくありません"}） | 2026-12-23 |
| `llm-gw-news` | ニュース機能 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_news_rag_llm（48 件）・test_news_hub_link（11 件） | 2026-12-23 |
| `llm-gw-api` | 利用者（ブラウザ・iPhone） → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 実際に動かした | 127.0.0.1 の偽の推論サーバーを Mac のノードとして登録し、ゲートウェイの要求がノードの鍵つきで届いて返事が戻った。印も鍵も無い要求は断った | 2026-12-23 |
| `llm-internal-features` | ナレッジ・特許・規格 → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_knowledge_essence（15 件）・test_patent_judge（5 件）・test_runtime_provider（19 件） | 2026-12-23 |
| `llm-visual-review` | backend（FastAPI） → LLM ゲートウェイ（/api/v1/llm/v1） | - | Linux と同じ | 試験が通った | 試験 test_visual_review（21 件） | 2026-12-23 |
| `llm-addon-ai` | Add-on（外部アプリ） → Add-on 用 AI ゲートウェイ（ローカル専用） | - | Linux と同じ | 試験が通った | 試験 test_addon_runtime_ai（60 件）・test_addon_retrieval_ai（6 件）・test_generation_provenance（12 件） | 2026-12-23 |
| `project-lab-cast-addons` | Workflow エンジン・Project Lab → Add-on（外部アプリ） | - | Linux と同じ | 試験が通った | 試験 test_project_lab_cast（40 件） | 2026-12-23 |
| `addon-delegation` | Add-on（外部アプリ） → Add-on（外部アプリ） | - | Linux と同じ | 試験が通った | 試験 test_addon_delegation（34 件） | 2026-12-23 |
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
| `model-share-http` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | - | Linux より弱い | 実際に動かした | 共有のサーバーを 127.0.0.1 に立て、公開したモデルを取れて、正しい名前の非公開のモデル・根の外・リンクの逃げを断ることを見た | 2026-12-23 |
| `node-model-fetch` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） → モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | - | Linux と同じ | 試験が通った | 試験 test_node_cache（4 件）・test_model_node_only（13 件） | 2026-12-23 |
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
| `llm-cloud` | LLM ゲートウェイ（/api/v1/llm/v1） → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_cloud_models（60 件）・test_content_guard（19 件）・test_gateway_cloud_stream_cleanup（1 件） | 2026-12-23 |
| `llm-cloud-egress` | backend（FastAPI） → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_cloud_models（60 件）・test_cloud_spend_cache（2 件） | 2026-12-23 |
| `llm-provider-egress` | backend（FastAPI） → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_runtime_provider（19 件）・test_protection（28 件） | 2026-12-23 |
| `llm-news-cpu` | ニュース機能 → CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ） | - | Linux と同じ | コードを読んだだけ | - | - |
| `llm-ocw-ocr-cpu` | ニュース機能 → CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ） | - | Linux と同じ | コードを読んだだけ | - | - |
| `llm-trace-record` | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） → 負荷の記録（data/diagnostics/load.sqlite3。1 分ごとのまとめ書き） | - | Linux と同じ | 試験が通った | 試験 test_llm_trace（22 件）・test_load_history（9 件） | 2026-12-23 |
| `asst-opencode-tui` | OpenCode の TUI（tmux） → Terminal（tmux・PTY） | - | Linux と同じ | 試験が通った | 試験 test_opencode_tui_resume（3 件） | 2026-12-23 |
| `asst-run-inline` | AI アシスタント（チャット） → Terminal（tmux・PTY） | - | Linux と同じ | 実際に動かした | 返事の命令を実行して出力と終了コードが戻ること、走っている命令を「止める」で止められることを見た | 2026-12-23 |
| `asst-runtime-config` | backend（FastAPI） → OpenCode（serve・実行） | - | Linux と同じ | 試験が通った | 試験 test_opencode_workflow（16 件）・test_assistant_github（7 件） | 2026-12-23 |
| `asst-mcp-bridge` | OpenCode（serve・実行） → MCP の橋（stdio） | - | Linux と同じ | 試験が通った | 試験 test_addon_agent_mcp（30 件） | 2026-12-23 |
| `asst-reports` | OpenCode（serve・実行） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_opencode_dev_tools（21 件） | 2026-12-23 |
| `asst-zen-key` | 鍵の保存（暗号化・0600） → 箱の OpenCode（sandbox） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_zen（9 件） | 2026-12-23 |
| `mcp-transport` | MCP の橋（stdio） → AONEXIS の MCP サーバー | - | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-23 |
| `mcp-lab` | AONEXIS の MCP サーバー → Workflow エンジン・Project Lab | - | Linux と同じ | 試験が通った | 試験 test_lab_mcp_tools（7 件） | 2026-12-23 |
| `mcp-report` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_opencode_dev_tools（21 件） | 2026-12-23 |
| `mcp-ui-check` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | コードを読んだだけ | - | - |
| `mcp-research` | AONEXIS の MCP サーバー → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_deep_research（18 件）・test_research_verify（27 件） | 2026-12-23 |
| `mcp-knowledge` | AONEXIS の MCP サーバー → ナレッジ・特許・規格 | - | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-23 |
| `mcp-noesis` | AONEXIS の MCP サーバー → Noesis | - | Linux と同じ | 試験が通った | 試験 test_noesis_tools（20 件） | 2026-12-23 |
| `mcp-board` | AONEXIS の MCP サーバー → Noesis | - | Linux と同じ | 試験が通った | 試験 test_board（29 件）・test_board_auto（9 件） | 2026-12-23 |
| `mcp-patent` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_patent_tools（13 件） | 2026-12-23 |
| `mcp-research-store` | AONEXIS の MCP サーバー → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_research_evidence（15 件） | 2026-12-23 |
| `mcp-diagnostics` | AONEXIS の MCP サーバー → backend（FastAPI） | - | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-23 |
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
| `nx-resume-inject` | backend（FastAPI） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 試験が通った | 試験 test_commander_resume（11 件） | 2026-12-23 |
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
| `nx-team-leader-mcp` | MCP の橋（stdio） → チームの板（teams.json） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3c（41 件） | 2026-12-23 |
| `nx-team-worker-mcp` | MCP の橋（stdio） → AONEXIS の MCP サーバー | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3a（54 件） | 2026-12-23 |
| `nx-team-swarm-tools` | MCP の橋（stdio） → チームの板（teams.json） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_swarm（18 件） | 2026-12-23 |
| `nx-team-swarm-capacity` | backend（FastAPI） → backend（FastAPI） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_swarm（18 件） | 2026-12-23 |
| `nx-team-leader-research-web` | MCP の橋（stdio） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3c（41 件） | 2026-12-23 |
| `nx-team-leader-research-knowledge` | MCP の橋（stdio） → ナレッジ・特許・規格 | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3c（41 件） | 2026-12-23 |
| `nx-team-worktree-merge` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | - | Linux と同じ | 試験が通った | 試験 test_commander_team_t3c（41 件） | 2026-12-23 |
| `nx-team-assistant-request` | AONEXIS の MCP サーバー → チームの板（teams.json） | - | Linux と同じ | 試験が通った | 試験 test_assistant_nexarch_tasks（8 件） | 2026-12-23 |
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
| `ext-flowapp-llm` | Workflow エンジン・Project Lab → 外部 LLM（OpenRouter ほか） | - | Linux と同じ | 試験が通った | 試験 test_flow_app（8 件） | 2026-12-23 |
| `ext-research-search` | Workflow エンジン・Project Lab → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_offline_research（20 件）・test_research_forums（9 件）・test_egress_unify（63 件） | 2026-12-23 |
| `ext-assistant-reply-images` | AI アシスタント（チャット） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_assistant_image_sources（5 件） | 2026-12-23 |
| `ext-web-collector` | backend（FastAPI） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_web_collector（12 件）・test_egress_unify（63 件）・test_patent_egress（7 件） | 2026-12-23 |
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
| `skills-deliver-opencode` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → 箱の OpenCode（sandbox） | - | Linux と同じ | 試験が通った | 試験 test_skill_delivery（18 件） | 2026-12-23 |
| `skills-serve-assistant` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → AI アシスタント（チャット） | - | Linux と同じ | 試験が通った | 試験 test_skill_serve（9 件） | 2026-12-23 |
| `skills-serve-mcp` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → AONEXIS の MCP サーバー | - | Linux と同じ | 試験が通った | 試験 test_skill_serve（9 件） | 2026-12-23 |
| `skills-serve-workflow` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → Workflow エンジン・Project Lab | - | Linux と同じ | 試験が通った | 試験 test_skill_serve（9 件） | 2026-12-23 |
| `ext-app-health` | backend（FastAPI） → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_app_health（10 件） | 2026-12-23 |
| `ext-news-sources` | ニュース機能 → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_news_probe（16 件）・test_news_channels（20 件） | 2026-12-23 |
| `ext-knowledge-sources` | ナレッジ・特許・規格 → 公開インターネット（Web・学術・フォーラム） | - | Linux と同じ | 試験が通った | 試験 test_public_standards（17 件）・test_patent_egress（7 件） | 2026-12-23 |
| `ext-package-updates` | backend（FastAPI） → PyPI・npm | - | Linux と同じ | コードを読んだだけ | - | - |
| `sbx-host-adb-stop` | 画面（frontend / React） → systemd・Podman・ホストの CLI | - | Linux と同じ | 試験が通った | 試験 test_dev_workspace_devices（10 件） | 2026-12-23 |
| `ext-feature-install` | backend（FastAPI） → PyPI・npm | - | Linux と同じ | 試験が通った | 試験 test_features（1 件）・test_cli_features（1 件） | 2026-12-23 |
| `ext-news-hub-link` | backend（FastAPI） → Noesis | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件）・test_news_hub_discovery（32 件） | 2026-12-23 |
| `ext-hub-expand` | ナレッジ・特許・規格 → Noesis | - | Linux と同じ | 試験が通った | 試験 test_hub_expand（15 件） | 2026-12-23 |
| `ext-hub-key-seal` | backend（FastAPI） → Noesis | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件） | 2026-12-23 |
| `ext-news-hub-llm` | Noesis → 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件） | 2026-12-23 |
| `ext-git-service` | backend（FastAPI） → GitHub | - | Linux と同じ | 試験が通った | 試験 test_gitrepos（6 件） | 2026-12-23 |
| `notify-assistant` | AI アシスタント（チャット） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_notify_events（18 件） | 2026-12-23 |
| `notify-team` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_team_notify_kinds（4 件）・test_commander_team_watch（12 件） | 2026-12-23 |
| `notify-commander` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_commander_resume（11 件） | 2026-12-23 |
| `notify-workspace` | OpenCode（serve・実行） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_dev_workspace_persist（43 件） | 2026-12-23 |
| `notify-project` | Workflow エンジン・Project Lab → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_project_lab_live_preview（16 件） | 2026-12-23 |
| `notify-media` | Add-on（外部アプリ） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_addon_execution（35 件） | 2026-12-23 |
| `notify-news` | ニュース機能 → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_news_rag_llm（48 件） | 2026-12-23 |
| `notify-model` | LLM ゲートウェイ（/api/v1/llm/v1） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_local_llm_gateway（9 件） | 2026-12-23 |
| `notify-node` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_node_ops（16 件） | 2026-12-23 |
| `notify-alert` | backend（FastAPI） → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_alerts（14 件） | 2026-12-23 |
| `notify-noesis-watch` | Noesis → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_noesis_watch（7 件） | 2026-12-23 |
| `notify-patent` | ナレッジ・特許・規格 → 通知の入口（notify_event） | - | Linux と同じ | 試験が通った | 試験 test_patent_watch（8 件） | 2026-12-23 |
| `notify-webpush` | 通知の入口（notify_event） → Web Push（Apple・Google の push service） | - | Linux と同じ | 試験が通った | 試験 test_web_push（11 件）・test_notify_events（18 件） | 2026-12-23 |
| `notify-channels` | backend（FastAPI） → Discord・Slack・メール | - | Linux と同じ | 試験が通った | 試験 test_notify_events（18 件）・test_alerts（14 件） | 2026-12-23 |
| `sec-cloud-keys` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 試験が通った | 試験 test_cloud_models（60 件）・test_keystore（6 件） | 2026-12-23 |
| `sec-research-keys` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `sec-gateway-key` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `sec-hub-token` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 試験が通った | 試験 test_news_hub_link（11 件） | 2026-12-23 |
| `sec-vapid` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | 試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た | 2026-12-23 |
| `sec-sessions` | backend（FastAPI） → 鍵の保存（暗号化・0600） | - | Linux と同じ | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `sec-mcp-token` | backend（FastAPI） → MCP の橋（stdio） | - | Linux と同じ | 実際に動かした | token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った | 2026-12-23 |
| `sec-cli-login` | CLI アカウントのフォルダ（ログインの鍵が入る） → Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | - | Linux と同じ | 試験が通った | 試験 test_commander_accounts（19 件） | 2026-12-23 |

## 置き換え（6 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `ui-api-core` | 画面（frontend / React） → backend（FastAPI） | Apps の起動・停止は launchd（com.controldeck.unit.*）。ほかは同じ<br>`backend/app/platforms/launchd_units.py` | Linux より弱い | 実際に動かした | ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした | 2026-12-23 |
| `ui-api-monitor` | 画面（frontend / React） → backend（FastAPI） | CPU・メモリ・GPU・温度は psutil と ioreg から読む<br>`backend/app/platforms/macos.py` | Linux と同じ | 実際に動かした | 機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た | 2026-12-23 |
| `llm-local-llama` | LLM ゲートウェイ（/api/v1/llm/v1） → llama.cpp | systemd の unit の代わりに launchd で llama-server（Metal）を起動・停止する<br>`backend/app/platforms/launchd_units.py` | Linux と同じ | 試験が通った | 試験 test_llama_runtime（48 件）・test_local_llm_gateway（9 件） | 2026-12-23 |
| `model-share-settings` | 画面（frontend / React） → モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | 入・切は launchd の起動・停止。設定の画面は同じ<br>`backend/app/platforms/launchd_units.py` | Linux より弱い | 試験が通った | 試験 test_model_share（50 件） | 2026-12-23 |
| `dev-test-run` | テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests） → systemd・Podman・ホストの CLI | systemd の scope の代わりに、別の session で流して終わりに process group ごと止める<br>`tools/testharness/testharness/cordon.py` | Linux より弱い | コードを読んだだけ | - | - |
| `ext-runtime-fetch` | backend（FastAPI） → GitHub | llama.cpp は macOS arm64（Metal）の配布物を取る。相手・ハッシュの照合は同じ<br>`backend/app/models_mgmt/llama.py` | Linux と同じ | 試験が通った | 試験 test_release_assets（9 件） | 2026-12-23 |

## 作業中（25 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `asst-opencode-serve` | AI アシスタント（チャット） → OpenCode（serve・実行） | OpenCode の会話のサーバーは systemd-run で囲む作り。podman が無いと箱なしを選ぶが、systemd-run も無いので始められない | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `mcp-ops` | AONEXIS の MCP サーバー → systemd・Podman・ホストの CLI | 状態・ログ・起動・停止は systemctl と journalctl を直接呼ぶので、Mac では使えない。本体の更新は作業中 | Linux と同じ | 試験が通った | 試験 test_ops_tools（76 件） | 2026-12-23 |
| `nx-team-run` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | Claude・Codex は箱が無いと断る。OpenCode も systemd-run で囲む作りで始められない | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `nx-team-box` | backend（FastAPI） → CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `box-egress` | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） → 外向きの許可リスト proxy（egress_proxy。CLI の種類ごと） | 箱の外向きの通信を許可リストだけに絞る proxy。proxy は Mac でも動くが、それを使う箱がまだ無い | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `box-relay-cli` | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） → AONEXIS の MCP サーバー | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `nx-team-leader-run` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | チームリーダーは箱の Claude・Codex で走る。箱が無いので断る | まだ無い | コードを読んだだけ | - | - |
| `nx-team-box-outputs` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `nx-team-box-inputs` | backend（FastAPI） → 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | 資料の写しは Mac でも作れるが、読み取り専用で見せる先の箱がまだ無い | まだ無い | コードを読んだだけ | - | - |
| `nx-automation-inject` | backend（FastAPI） → Terminal（tmux・PTY） | 送る係を systemd-run で起動する作り。予約（systemd の timer）も同じ | Linux と同じ | 通らない | 定型の命令を送れません（503 systemd user serviceを開始できません） | 2026-12-23 |
| `skills-scan-box` | backend（FastAPI） → スキルの試しの箱（検査用の使い捨て。ネットワークなし・おとりの秘密だけ・読み取り専用のスキル） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `skills-deliver-box` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） → CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `skills-deep-check` | backend（FastAPI） → CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `ext-release-update` | backend（FastAPI） → GitHub | Release の確認と取得は同じ。入れ替えと再起動（Linux は systemd）は launchd での作りを作業中 | Linux と同じ | 試験が通った | 試験 test_release_check（6 件）・test_github_api（10 件） | 2026-12-23 |
| `ext-android-sdk` | backend（FastAPI） → Google の公式配布（dl.google.com。Android SDK の cmdline-tools と sdkmanager の取得先） | 取る物が Linux 用（箱の中で使う）。Mac の箱ができてから決める | Linux と同じ | 試験が通った | 試験 test_android_sdk（23 件） | 2026-12-23 |
| `ext-lean-toolchain` | backend（FastAPI） → GitHub | 取る物が Linux 用（箱の中で使う）。Mac の箱ができてから決める | Linux と同じ | 試験が通った | 試験 test_lean_check（86 件） | 2026-12-23 |
| `sbx-lean-check` | backend（FastAPI） → 箱の OpenCode（sandbox） | 箱（podman）が無いと、この機械の上で時間とメモリの上限だけを付けて照合する | Linux より弱い | 試験が通った | 試験 test_lean_check（86 件） | 2026-12-23 |
| `ext-box-playwright` | backend（FastAPI） → PyPI・npm | 取る物が Linux 用（箱の中で使う）。Mac の箱ができてから決める | Linux と同じ | 試験が通った | 試験 test_box_playwright（11 件） | 2026-12-23 |
| `sbx-box-playwright` | 箱の OpenCode（sandbox） → backend（FastAPI） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `sbx-android-sdk` | 箱の OpenCode（sandbox） → backend（FastAPI） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `notify-update` | backend（FastAPI） → 通知の入口（notify_event） | 本体の更新（launchd での入れ替え）と一緒に作業中 | Linux と同じ | 試験が通った | 試験 test_auto_update（19 件） | 2026-12-23 |
| `sbx-relay-llm` | 箱の OpenCode（sandbox） → 箱の中継（sandbox_gateway） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `sbx-relay-mcp` | 箱の OpenCode（sandbox） → AONEXIS の MCP サーバー | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `sbx-assistant-pod` | 箱の OpenCode（sandbox） → 箱の中継（sandbox_gateway） | 箱の中で動かす線。Mac の箱（sandbox-exec）は作業中で、いまは動かさずに断る | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |
| `sbx-lifecycle` | backend（FastAPI） → systemd・Podman・ホストの CLI | 作業場は podman と systemd --user で作る。Mac の箱は作業中 | まだ無い | 通らない | 箱を作れないので動かない（podman・systemd-run が無い。Mac の箱は作業中） | 2026-12-23 |

## Mac には無い（8 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `companion-usb-provision` | backend（FastAPI） → ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | USB の口を Linux の /sys から探す作りで、Mac の口（/dev/cu.*）をまだ探せない | - | - | - | - |
| `llm-local-strata` | LLM ゲートウェイ（/api/v1/llm/v1） → Strata | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `llm-local-maya` | LLM ゲートウェイ（/api/v1/llm/v1） → Maya | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `llm-local-radiance` | LLM ゲートウェイ（/api/v1/llm/v1） → Radiance | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `llm-local-sly` | LLM ゲートウェイ（/api/v1/llm/v1） → Sly-Radiance | エンジンの配布が Linux（x86_64）だけ。Mac では画面にも出さない | - | - | - | - |
| `sys-server-mode` | 画面（frontend / React） → systemd・Podman・ホストの CLI | Linux のデスクトップ（gdm）を止めてメモリを空ける働き。Mac の画面は止められない | - | - | - | - |
| `sbx-usb-devices` | 箱の OpenCode（sandbox） → ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | USB の機器を Linux の /sys から探し、podman の --device で渡す作り。Mac の箱には渡す口が無い | - | - | - | - |
| `sbx-usb-muxd` | 箱の OpenCode（sandbox） → ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | Linux の usbmuxd のソケットを箱へ渡す線。Mac では iPhone の開発を Xcode が直接行う | - | - | - | - |

## Mac だけ（9 本）

| 線 | from → to | Mac での形 | 守り | 証拠 | 確かめた方法 | 日付 |
|---|---|---|---|---|---|---|
| `mac-app-window` | AONEXIS.app（窓とメニューバー） → 画面（frontend / React） | 画面の操作・表示（同じ Web の画面を窓に出す。ログインも同じ）<br>`deploy/macos/app/WebScreen.swift`<br>`deploy/macos/build-app.sh` | Linux と同じ | コードを読んだだけ | - | - |
| `mac-app-menu` | AONEXIS.app（窓とメニューバー） → launchd（Mac の常駐の管理） | 本体と LLM の起動・停止・再起動・ログイン時の自動起動の入切（決まった名前の常駐だけ）<br>`deploy/macos/app/Services.swift` | Linux と同じ | コードを読んだだけ | - | - |
| `mac-autostart` | launchd（Mac の常駐の管理） → backend（FastAPI） | ログイン時の AONEXIS の起動と、落ちたときの起動し直し<br>`deploy/macos/service.sh`<br>`deploy/macos/run-web.sh`<br>`deploy/macos/install.sh` | Linux と同じ | コードを読んだだけ | - | - |
| `mac-awake` | launchd（Mac の常駐の管理） → この Mac（電源・ログ・計測） | caffeinate でスリープを防ぐ（電源につないでいる間）<br>`deploy/macos/install.sh` | Linux と同じ | コードを読んだだけ | - | - |
| `mac-log-rotate` | launchd（Mac の常駐の管理） → この Mac（電源・ログ・計測） | 1 時間ごとにログを圧縮し、古い世代を消す<br>`deploy/macos/rotate-logs.sh` | Linux と同じ | コードを読んだだけ | - | - |
| `mac-host-state` | この Mac（電源・ログ・計測） → backend（FastAPI） | メモリ・CPU・GPU の値（psutil・ioreg。読むだけ）<br>`backend/app/platforms/macos.py` | Linux と同じ | 実際に動かした | 機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た | 2026-12-23 |
| `mac-launchd-units` | backend（FastAPI） → launchd（Mac の常駐の管理） | アプリと llama.cpp の常駐の登録・起動・停止（置き場所の印が付いた com.controldeck.unit.* だけ）<br>`backend/app/platforms/launchd_units.py` | Linux と同じ | 実際に動かした | アプリを登録して起動すると launchd に自分の印の常駐が増え、動いている状態になり、停止で消えることを見た | 2026-12-23 |
| `mac-splash-control` | backend（FastAPI） → launchd（Mac の常駐の管理） | Splash の起動・停止・自動起動（com.controldeck.llm だけ）<br>`backend/app/models_mgmt/splash.py`<br>`backend/app/platforms/macos.py` | Linux と同じ | 試験が通った | 試験 test_splash_runtime（11 件） | 2026-12-23 |
| `mac-splash-inference` | LLM ゲートウェイ（/api/v1/llm/v1） → Splash（Mac の LLM サーバー） | ゲートウェイから 127.0.0.1 の Splash への要求（推論ノードの登録として扱う）<br>`backend/app/models_mgmt/splash.py`<br>`backend/app/models_mgmt/node_router.py` | Linux と同じ | 試験が通った | 試験 test_splash_runtime（11 件） | 2026-12-23 |
