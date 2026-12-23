# ルートの重複の洗い出しと統廃合の案（2026-11-29）

利用者の決まり（2026-11-29）「同じ機能なのに別のルートが発生しないようにすること。現在無駄なルートがある場合は統廃合処理を実施すること」。
1〜6 節は 2026-11-29 に**調べた結果と案**（その時点の行番号のまま）。実施した物は 7〜9 節にある。今も残る物は 9 節の終わりの表だけ。
地図の正本は `backend/app/route_map.py`、画面は「ルートマップ」（`/route-map`、Diagnostics から開く。エキスパートで「同じ元・先・道のルートの組」を一覧できる）。

## 見方

- 判定: **書き分けだけ**＝地図が機能の束・種類・呼び出し元ごとに行を分けているだけで、コードの上では同じ関数・同じ出口・同じ守りを通る。**実装の重複**＝別々のコードが同じことを独自に書いている。
- 危険度: 統廃合で壊すおそれ（低・中・高）。外部への出口・鍵・秘密の印に触れるものは高め。
- 地図の `src・dst・channel` が同じ組は、基準のコミット（origin/main 60977bad）で **15 組・52 本**（依頼の文面は 16 組）。完全な重複（`src・dst・channel・carries` が同じ）は **0 本**。以後増えたら `backend/tests/test_route_map.py::test_no_exact_duplicate_routes` が落とす。

## 1. 同じ `src・dst・channel` の 15 組

| # | 組（元 → 先・道） | 本数 | 判定 | コードの根拠 | 統廃合の案 | 危険度 |
|---|---|---|---|---|---|---|
| 1 | frontend → backend・api | 6 | 書き分けだけ | `ui-api-core/-models/-features/-monitor` は機能ごとの束（`nx-console-lock` と `nx-team-handoff-choose` は Nexarch の同じ router に足した操作）。全て FastAPI の router＋`require_permission` を通る。独自の経路は無い | 束の単位のまま。`nx-*` 2 本は `commander/router.py` の API として `ui-api-*` 側へ寄せる案はあるが、Nexarch の分野の図が見づらくなるので現状維持を推す | 低 |
| 2 | assistant → opencode・api | 2 | 書き分けだけ | `asst-opencode-serve`（`chat_server.py`）と `asst-opencode-model`（`model_choice.py`）。後者は前者が使うモデル指定の部品 | 1 本にまとめて owner に `model_choice.py` を足す | 低 |
| 3 | mcp_bridge → mcp・mcp | 2 | 書き分けだけ | `mcp-transport` と `nx-team-worker-mcp` は同じ `addons/agent_mcp.py` の入口。後者は橋（`addon_mcp_bridge.py`）の使い手の違い | 現状維持（担い手ごとの守りの違いを書く行として意味がある） | 低 |
| 4 | mcp → backend・mcp | 3 | 書き分けだけ | `mcp-report/-diagnostics/-contract` は道具ごと。道具の名前の対応表（`tools`）が試験の突き合わせの単位 | 現状維持（道具 1 つ＝1 行が試験の単位） | 低 |
| 5 | mcp → addons・mcp | 2 | 書き分けだけ | `mcp-project-grants` と `mcp-addon-tools`。どちらも `addons/execution.py` | 現状維持 | 低 |
| 6 | backend → console・tmux | 7 | 書き分けだけ（出口は 1 つ） | 送り込みは全て `terminals/manager.py:703 inject_input`（`commander/resume.py:237`・`teams.py:933,935`・`team_checks.py:426`・`terminals/run.py:119,177,201`・`automation_worker.py:82`）。7 行は「いつ・誰が送るか」の違い。試験 `test_every_tmux_injection_file_is_a_tmux_owner` が出口を固定している | 現状維持。7 行を 1 本にすると「再開・チーム・引き継ぎ・再挑戦」の守りの違いが消える | 低 |
| 7 | console → backend・tmux | 2 | 書き分けだけ | 読み取りは全て `manager.capture_text`（`status.py`・`team_watch.py`・`resume.py`・`consoles.py`・`teams.py`）。`nx-console-vanish-watch` は存在確認 | 現状維持 | 低 |
| 8 | backend → workdir・subprocess | 6 | **一部が実装の重複** | CLI の実行は `team_runner._execute`（`team_runner.py:751`）をリーダー（`team_leader.py:170`）も使うので共通。重複は (a) git の呼び出し: `team_git.run`（`team_git.py:51`、hooks 無効・gpgsign 無効つき）に対し `team_runner.git_changes`（`team_runner.py:1271`）が独自に `subprocess.run(["git", ...])`、(b) プロセスの強制終了: `team_checks._kill_group`（`team_checks.py:151`）と `team_runner._kill`（`team_runner.py:712`）、(c) 確認コマンドの実行 `team_checks.py:129` は Popen を独自に持つ | `git_changes` を `team_git.run` 経由に直す。`_kill_group` と `_kill` を 1 つの関数へ。地図は現状維持 | 中（Nexarch の核。試験あり） |
| 9 | backend → board・file | 3 | 書き分けだけ | いずれも `teams.json` の読み書き（`commander/teams.py`）。分け方は「割り当て・自動再開・保存」 | `nx-team-board` に `nx-team-dispatcher`/`nx-team-auto-resume` の owner を足して 1 本にする案（保存先は同じ 1 つ）。ただし他の担い手が Nexarch を触っていないので急がない | 低 |
| 10 | backend → workdir・file | 2 | 書き分けだけ | `nx-team-root`（作業場所の作成）と `nx-team-inputs`（資料の渡し）。別の操作 | 現状維持 | 低 |
| 11 | models_mgmt → hf・egress | 2 | **実装の重複（出口の不揃い）** | `ext-hf-search`（`hf_search.py:246,376` の素の `httpx.AsyncClient(follow_redirects=True)`）と、同じ Hugging Face へ出る `hf.py:90 _client`（`guarded_transport`・リダイレクトを追わない）。`ext-hf-catalog-details` は `hf_search` の部品を使う（同じ）。`hf_search.py:211` は `ensure_external_allowed` だけで、内部アドレスの検査（`guarded_transport`）が無い | `hf_search` の HTTP クライアントを `hf._client` に統一。2 本は 1 本にまとめる | 中（固定ホストなので悪用は難しいが出口の統一になる） |
| 12 | backend → news_hub・egress | 2 | 書き分けだけ | `ext-news-hub-link` と `ext-hub-key-seal`。後者は「鍵を封じて渡す」唯一の道で、守り（`approval`）が違うので別行が妥当。どちらも `hub_link._client`（`hub_link.py:172`） | 現状維持（秘密が外へ出る唯一の道を目立たせる） | 低 |
| 13 | backend → notify_core・notify | 4 | 書き分けだけ | 通知は全て `alerts/events.notify_event`（`events.py:196`）。種類（`kinds`）と呼び出し元の違いの行。試験が `events.KINDS` と突き合わせる | 現状維持。通知は地図の外にも独自の送信が無い（下の 4 を参照） | 低 |
| 14 | sandbox_box → host_usb・file | 2 | 書き分けだけ | `sbx-usb-devices` と `sbx-usb-muxd`。`maintenance/devices.py` と `integrations/opencode/usb.py` を共有。渡すものが違う（USB 機器と usbmuxd のソケット） | 現状維持（守りの説明が別） | 低 |
| 15 | backend → secret_store・file | 7 | **一部が実装の重複** | 暗号化の部品は 1 つ（`security/crypto.py` の `encrypt_text`/`decrypt_text`）。ただし「JSON の鍵の保存庫」の書き方が各所にコピーされている: `workflows/research_keys.py:50-86` と `knowledge/sources.py:58-100` は**ほぼ同じコード**（`_load`・`secret`・`set_keys`・tmp に書き 0600 で replace）、`integrations/opencode/zen.py:30-70`・`models_mgmt/hf.py:50-80`（gateway の設定ファイルに同居）・`news/hub_link.py:113`・`models_mgmt/cloud.py:93,135-194` も同じ型。`workflows/research_keys.py` の `secret/hint` と `zen.py` の `get/hint` も同じ | 小さな共通部品（`security/keystore.py`：名前つきの鍵を `encrypt_text` で保存・読む・末尾 4 文字のヒント・0600 の原子的な書き込み）を作り、`research_keys`・`knowledge/sources`・`zen`・`hf` の 4 つから移す。cloud・hub・VAPID は形が違う（複数の項目・鍵ペア）ので次の段。AGENTS.md の「鍵は `secretbox` / `settings_keys`」と書いてあるが、その名前の実装は無い（実際は `security/crypto`）ので、部品を作ったら AGENTS.md の名前を直す | 高（鍵に触れる。移行で既存の保存ファイルを読めること・0600・暗号文の互換を試験で固定してから） |

## 2. 同じ先・同じ道の束（元が違うので別の組になっているもの）

依頼にあった束を、コードの上で同じかどうか確かめた。

### 2.1 web への egress 5 本

| ルート | コード | 判定 |
|---|---|---|
| `nx-team-leader-research-web` | `commander/leader_mcp.py:588-599` が `research_tools.read_page` / `search_web` を呼ぶだけ | **書き分けだけ**（`ext-research-search` と同じ関数・同じ出口） |
| `ext-research-search` | `workflows/research_tools.py:129-170`（`guarded_client`＋自前のリダイレクト 3 段）、`external_search.py`、`nodes.py` | 基準の実装 A |
| `ext-web-collector` | `web_collector/fetch.py:179-190`（`guarded_client`＋自前のリダイレクト 5 段）、`robots.py:78-86`、`data_api.py:128-135` | 実装 B。A と**別実装**（リダイレクトの追い方・User-Agent・上限が各自） |
| `ext-news-sources` | `news/images.py:86-90`・`probe.py:89-123`・`gnews.py:149`。`guarded_client` は使うがリダイレクトの追い方は各ファイル | 実装 C・D（さらに別のコピー） |
| `ext-knowledge-sources` | `knowledge/sources.py:126`。`guarded_client` で 1 回取得（リダイレクトは追わない） | 出口は共通。追い方は無し |

- **実装の重複**: 出口（`guarded_client`・内部アドレスの検査）は共通だが、「リダイレクトを追うループ」が少なくとも **6 か所にコピー**（`research_tools._get`・`web_collector/fetch.py`・`data_api.py`・`robots.py`・`news/images.py`・`news/probe.py`）。上限の段数も 3〜5 でばらばら。
- 案: `web_collector/egress.py` に `get_following_redirects(client, url, *, max_hops, ...)`（各段で出口を通す・認証ヘッダーは別ホストへ付けない）を 1 つ作り、6 か所から使う。ルートは 5 本のまま（元・守りが違う）。`nx-team-leader-research-web` だけは `ext-research-search` と同じ実装なので、`ext-research-search` の owner に `commander/leader_mcp.py` を足して 1 本にする案もある。
- 危険度: 中（SSRF の検査の要。各段の検査を落とさない試験 `test_web_collector_*` を先に確認）。

### 2.2 gateway への 8 本

`llm-gw-opencode/-assistant/-workflows/-news/-api`（呼び出し元の識別 `callers`）・`llm-internal-features`・`llm-visual-review`・`ext-news-hub-llm`。

- ゲートウェイの受け口は 1 つ（`models_mgmt/gateway.py` の `/v1/chat/completions`）で、呼び出し元は `x-control-deck-client` で見分ける。`runtime_provider` 経由の呼び出し（`llm-internal-features`）と OpenCode・箱の中継は共通の部品を使う。`ext-news-hub-llm` は `news/hub_jobs.py` が `news/llm.py`（`runtime_provider`）を使うので `llm-gw-news` と**同じ道**（書き分けだけ）。→ `llm-gw-news` の owner に `hub_jobs.py` があるので、`ext-news-hub-llm` は `llm-gw-news` へ統合できる（危険度 低。ただし「ハブから借りた仕事は外部送信の許可が無ければ借りない」の説明は備考へ移す）。
- **実装の重複（地図の外）**: ゲートウェイへ送る OpenAI 互換の呼び出しを、`runtime_provider` を使わず**独自の `httpx` で書いている**所がある。

| 場所 | 内容 | 判定 |
|---|---|---|
| `workflows/nodes.py:1149,1161,1272,1406`（LLM ノード・judge・rerank・agent の道具ループ） | `base_url`・`api_key` を設定から取り、`/chat/completions` を独自に POST。識別ヘッダー無し→ゲートウェイでは `api` 扱い。再試行・response_format の候補（`response_format_candidates`）もノード内に実装 | 実装の重複（Workflow の LLM ノードは `llm-gw-workflows` と地図に書いてあるが、呼び出し元の識別は付いていない可能性。要確認） |
| `workflows/rag.py:190,477,551` | `rag.py:551` は `gateway.client_headers(base_url, ASSISTANT_CLIENT)` を付ける（正しい）。`477`・`190` は独自 | 部分的に重複 |
| `workflows/rag_graph.py:71` | 独自の POST。識別ヘッダー無し・`sk-no-key` | 実装の重複 |
| `flow_app/bundle/flowapp/runner.py:78` | 生成した App の実行器。独自（App は別プロセスなので意図的な面もある） | 要確認 |
| `news/cpu_llm.py:304` | CPU の llama.cpp を news が自前で起動して直接叩く（ゲートウェイを通らない）。ローカル専用で `127.0.0.1` | 別系統（意図的。ただしゲートウェイの GPU の受け入れ制御・使用の記録を通らない） |
| `monitoring/fan_tune.py:94` | ファンの調律用の負荷として llama を直接叩く | 意図的（負荷の発生が目的で LLM の利用ではない） |

- 案: `runtime_provider`（`RuntimeChatRequest` と `generate`）に `nodes.py`・`rag.py`・`rag_graph.py` の呼び出しを寄せる。`x-control-deck-client` を必ず付け、使用の記録・外部送信の許可（`egress` の判定）を通す。危険度: 高（Workflow・RAG の動作に直結。応答の形・ストリーム・再試行が変わるので、ノード単位の試験と実際のゲートウェイでの確認が要る）。

### 2.3 tmux への送り込み 7 本・secret_store 7 本・notify 11 本

- tmux 7 本: 1 の #6 のとおり出口は `inject_input` 1 つ。**書き分けだけ**。
- notify: 出口は `notify_event` 1 つ。**書き分けだけ**（種類ごとの行）。通知の送信が地図の外で独自に書かれている所は無い（`alerts/notify.py` は通知チャンネルの送信で、`push` は `notify_event` へ戻す）。
- secret_store 7 本: 暗号化は `security/crypto` 1 つ（**共通**）。保存庫の型がコピー（#15）。

## 3. 地図の外で同じことをしている所（grep の結果）

`backend/app` の `httpx` の直接使用を調べた（`rg "httpx\.(Async)?Client|httpx\.(get|post|stream)"`）。ローカル（`127.0.0.1`）のランタイム・Add-on との通信は除き、**外部へ出るもの**だけを挙げる。

### 3.1 外部へ出るのに内部アドレスの検査（`guarded_client`）を通らない

| ファイル・行 | 宛先 | 守り | 問題 | 案 | 危険度 |
|---|---|---|---|---|---|
| `workflows/nodes.py:148` `node_http_request`（Workflow の `http.request` ノード） | 利用者・LLM が決める任意の URL（`follow_redirects=True`） | なし（`ensure_external_allowed` も無い） | 内部アドレスへ出られる（SSRF）。秘密の会話の外部遮断も効かない | `guarded_client`＋リダイレクトの共通部品に置き換え、`ensure_external_allowed` を付ける。ローカルのサービスを意図して叩く用途（箱・LAN）が既存の Workflow にあるか確認し、許す宛先は `Policy.allow_networks` で明示 | 高 |
| `workflows/nodes.py:1379`（agent の道具 `http.request` が上と同じノードを呼ぶ） | LLM が決める URL | なし | **LLM が決めた URL へ出る**。プロンプトインジェクションで内部へ出られる | 上と同じ | 高 |
| `workflows/nodes.py:294`（webhook ノード） | 利用者の URL | なし | 同上 | 同上 | 中 |
| `workflows/nodes.py:1763`（ダウンロードのノード、500MB まで） | 任意の URL（`follow_redirects=True`） | パスの検査のみ | 同上 | 同上 | 高 |
| `workflows/nodes.py:2137,2149`（Web 検索ノード: SearXNG・DuckDuckGo） | `ensure_external_allowed("Web 検索")` は通る | 秘密の遮断あり。内部アドレスの検査は無い（DuckDuckGo は固定ホスト、SearXNG はローカルが主） | ほぼ問題なし。DuckDuckGo の取得が `research_tools.search_web` と**別実装** | `research_tools.search_web` に寄せる（Web 検索の実装を 1 つに） | 中 |
| `alerts/notify.py:50`（通知チャンネルの Discord・Slack・Webhook） | 利用者が登録した URL | `approval`・暗号化した保存。ただし宛先の検査は `http(s)` で始まるかだけ（`alerts/router.py:105`） | 登録の URL が内部アドレスでも出られる（管理者だけが登録できるので影響は小さい） | `guarded_client`＋内部アドレスの拒否（LAN の Webhook を使う利用者がいるなら許可の設定を足す） | 中 |
| `workflows/external_search.py:23-28`（arXiv・特許・市場の API） | 固定ホスト | `ensure_external_allowed` のみ | `ext-research-search` の owner なのに `research_tools` の `guarded_client` を使わず独自 | `research_tools._get` に統一 | 中 |
| `workflows/github_research.py:118` | `api.github.com`（固定） | `ensure_external_allowed` のみ | 同上 | 同上 | 低 |
| `models_mgmt/hf_search.py:246,376` | Hugging Face | `ensure_external_allowed` のみ | #11 のとおり `hf._client` と二重 | `hf._client` に統一 | 中 |
| `workflows/asr.py:316`・`workflows/cpu_reranker.py:416`・`news/cpu_llm.py:143` | モデルの重みの取得（固定 URL・sha256 で検証） | 検証あり・外部送信の許可の判定が弱い | モデル取得が 3 か所と `models_mgmt/hf.py` の 4 系統。内容は sha256 で検証しているので害は小さい | 「検証つきダウンロード」の共通部品を 1 つに | 低 |
| `features/release_bundle.py`・`features/android_sdk.py`・`maintenance/self_update.py` | GitHub・Google の配布・自分自身 | 各自 | 配布物の取得が機能ごとに別実装 | 共通の「検証つき取得」部品へ（上と同じ） | 低 |

### 3.2 ゲートウェイを通らず LLM を呼ぶ

2.2 の表のとおり: `workflows/nodes.py`（4 か所）・`workflows/rag.py:190,477`・`workflows/rag_graph.py:71`・`flow_app/bundle/flowapp/runner.py:78`・`news/cpu_llm.py:304`（意図的）・`monitoring/fan_tune.py:94`（意図的）。
`maintenance/visual_review.py:208` は `x-control-deck-client: visual-review` を付けてゲートウェイを通る（`llm-visual-review`。正しい）。

### 3.3 独自に鍵を保存する

#15 のとおり、保存の部品（`encrypt_text`）は共通だが、保存庫の型が `research_keys.py`・`knowledge/sources.py`・`zen.py`・`hf.py`・`cloud.py`・`hub_link.py`・`webpush.py` に各自ある。平文で鍵を保存している所は見つからなかった（`encrypt_text` を通さず `0o600` で書くのは `news/*` の設定・使用記録・パスワードファイル等で、鍵ではない）。

### 3.4 通知の送信

`notify_event` を通らずに通知を出す所は見つからなかった（`alerts/notify.py` の `push` も `notify_event` へ戻る）。通知チャンネル（Discord・Slack・メール）は `alerts/notify.py` 1 か所。

## 4. 実装の重複の一覧（要約）と提案する順序

8 本とも実施した（1・3・5・8 は 8 節、4・6・7 は 7 節、4 の残りは 9 節、2 は 2026-12 のはじめまでに `runtime_provider.post_json` へ寄せ、`tests/test_llm_chokepoint.py` が再発を落とす）。

| 優先 | 重複 | 案 | 危険度 |
|---|---|---|---|
| 1 | Workflow の `http.request`・ダウンロード・webhook（`nodes.py`）が内部アドレスの検査を通らない（LLM の道具からも呼べる） | `guarded_client` へ。まず「ルートの重複」ではなく安全の問題として直す | 高 |
| 2 | LLM 呼び出しの独自コピー（`nodes.py`・`rag.py`・`rag_graph.py`） | `runtime_provider` へ寄せ、識別ヘッダーと使用の記録を通す | 高 |
| 3 | リダイレクトを追うループが 6 か所 | `egress` に 1 つの部品 | 中 |
| 4 | 鍵の保存庫の型が 4〜7 か所（`research_keys`≒`knowledge/sources`） | `security/keystore.py`（小さな部品）へ。AGENTS.md の名前も直す | 高（鍵） |
| 5 | Hugging Face の HTTP クライアントが 2 系統（`hf._client` と `hf_search`） | `hf._client` に統一。ルートも 1 本に | 中 |
| 6 | Web 検索の実装が 2 系統（`research_tools.search_web` と `nodes.py` の DuckDuckGo・SearXNG） | `research_tools` に寄せる | 中 |
| 7 | git・プロセス終了の独自呼び出し（`team_runner`・`team_checks` と `team_git`） | `team_git.run`・共通の kill へ | 中 |
| 8 | 通知チャンネルの宛先の検査 | `guarded_client` とあわせて | 中 |

## 5. 地図の上でまとめられるもの（書き分けだけの重複）

地図の行を減らしても `test_route_map.py` の突き合わせは壊れない候補:

- `ext-news-hub-llm` → `llm-gw-news`（同じ道・同じ owner の `hub_jobs.py`）
- `asst-opencode-model` → `asst-opencode-serve`
- `nx-team-leader-research-web` → `ext-research-search`（owner に `leader_mcp.py` を足す）
- `nx-team-dispatcher`・`nx-team-auto-resume` → `nx-team-board`（`teams.json` の同じ保存）

今回は route_map.py の既存の行を変えていない（別の担い手が `feat/protect-ideas-standards` で同じファイルに機密のルートを足している最中で、競合を避けるため）。取り込みの後でまとめる。

## 6. 再発の防止

- `test_no_exact_duplicate_routes`（新規）: `src・dst・channel・carries` が同じルートを増やすと落ちる。
- 画面のルートマップ（エキスパート）で「同じ元・先・道のルートの組」を一覧し、新しい組が増えたら見直す。
- 新しい出口を作るときは `web_collector/egress` の `guarded_client`、LLM は `runtime_provider`（ゲートウェイ）、通知は `notify_event`、鍵は `security/crypto`（将来 `keystore`）を使う（AGENTS.md の同日の決まり）。

## 7. 実施した統廃合（2026-11-29 feat/dedupe-parts）

### やったこと

| 統合したもの | 前 → 共通の部品 | 保存・振る舞い |
|---|---|---|
| 鍵の保存庫の型（#15） | `research_keys`・`knowledge/sources`・`integrations/opencode/zen`・`models_mgmt/hf` の各自の「読む・暗号化・0600 で原子的に書く・壊れた鍵は未設定・末尾 4 文字」→ `security/keystore.py`（`seal`/`unseal`/`tail_hint`/`read_json`/`write_json`/`NamedKeys`）。暗号は従来どおり `security/crypto` | ファイルの場所・JSON の形・Fernet の暗号文・0600・tmp→replace は不変。`tests/test_keystore.py` で各ファイルの形と「統合前の形で書いた暗号文が読める」ことを固定 |
| Web 検索の 2 系統（#6） | `nodes.py` の SearXNG・DuckDuckGo の取得と解析 → `research_tools.engine_search`。`node_web_search` は入力の整形と出力（results・urls・count・text・first_url）だけ、`searx_for` も同じ関数を呼ぶ | 出力の形は不変。DuckDuckGo だけ `guarded_client` 経由（固定ホスト・内部アドレスを検査）に変わった。SearXNG はローカルのインスタンスを使うので従来どおり通常の httpx |
| チームの git の二重・プロセスの終了の二重（#7・#8） | `team_runner.git_changes` の独自 `subprocess.run(git)` → `team_git.changes_summary`（`team_git.run` 経由。hooks 無効・gpgsign 無効）。`team_runner._kill` と `team_checks._kill_group` → `team_runner.kill_group(proc, grace)`（grace=0 は即 SIGKILL） | 戻り値・上限（3000 文字）は不変。グループを撃てないとき本体だけ kill する挙動は確認コマンド側の従来どおり |
| 地図の書き分けだけの重複（第 5 節） | `asst-opencode-model` → `asst-opencode-serve`、`nx-team-dispatcher`・`nx-team-auto-resume` → `nx-team-board`、`sec-source-keys` → `sec-research-keys`（owner に keystore・zen・hf を足した） | ルート 4 本減。`route-verify` の新しい不合格 0 |

### やらなかったこと（理由）

- `ext-news-hub-llm` → `llm-gw-news`、`nx-team-leader-research-web` → `ext-research-search`: 元ノード（`news_hub`・`mcp_bridge`）が違うので、まとめると元が嘘になる。
- cloud・hub・VAPID の鍵の保存庫: 複数の項目・鍵ペアで形が違う（次の段。2026-12-23 に読み書きの部品だけ寄せた。9 節）。`hf.py` は gateway の設定ファイルに同居する形のまま、暗号の呼び出しだけ keystore に寄せた。AGENTS.md の「`secretbox` / `settings_keys`」という名前は実体が無いので、keystore へ直す（下記）。
- `hf_search` の HTTP クライアント統一・egress・LLM 呼び出しの統合: 別の担い手（egress-unify）と `feat/protect-ideas-standards` の担当。
- `nx-*`・`mcp-*` など、守りの違いを書く行は意味があるので残した。

## 8. 出口の統合の実施結果（2026-11-29 `feat/egress-unify`）

利用者「ルートマップの安全最適化及び処理最適化」「ルート・機能・ゲートウェイの統合なども必要であれば最適化して適用して」。4 の優先 1・3・5・8 と、3.1 の外部へ出る取得の大半を `web_collector/egress.py` の 1 か所へ寄せた。

- **優先 1**（Workflow の `http.request`・ダウンロード・webhook）: `egress.guarded_client` へ。内部アドレスの拒否・リダイレクトの各段の検査・秘密の会話のスコープでの停止。LAN の機器を呼ぶ正当な使い方は **管理者の設定 `egress.lan_allowed_hosts`**（`config.yaml`。IP・CIDR・名前）だけが許す。ワークフローの定義（利用者・LLM が書ける）では広げられない。ループバック・リンクローカル（メタデータ）・公開の範囲は設定しても通らない。
- **優先 3**（リダイレクトのループ）: 判定 `egress.redirect_target` / `redirect_location` を 1 つにし、`research_tools`・`web_collector/fetch`・`data_api`・`robots`・`news/images`・`news/probe`・`models_mgmt/hf` の 7 か所が使う（各段の検査は各呼び出し側が引き続き行う）。
- **優先 5**（HF の 2 系統）: `hf_search` は `hf._client(follow=True)`（= `egress.pinned_client(HF_HOSTS)`）へ。Ollama 画面の HF 検索（`ollama.hf_search`）の重複実装は `hf.search_models` へ寄せて消した。
- **優先 8**（通知）: `alerts/notify.send_notification` の Webhook を `guarded_client` へ。
- **固定ホストの取得**: `egress.pinned_get_sync` / `pinned_stream_sync`（同期。urlopen の代わり）と `pinned_client`（非同期のダウンロード）。https・許可ホスト（`GITHUB_API`・`GITHUB_DOWNLOAD`・`HF_HOSTS`・`PYPI_HOSTS`・`DOCKER_HUB`）だけ、**リダイレクトの各段も検査**、接続は検査済みの IP に固定。対象: `release_bundle`（`_bounded_get`・`_download`。以前は最後の URL だけ検査）・`self_update`・`maya_s`・`strata`・`radiance`・`sly_radiance`・`release_assets`・`asr`・`cpu_reranker`・`supertonic`。
- **LAN・同じ機械への接続**（Noesis・管理アプリのヘルスチェック）: `egress.guarded_sync_client(policy=PRIVATE_OK_POLICY)`。LAN・ループバックは通し、クラウドのメタデータ（169.254.x.x）へは出ない。
- 当時の残り（`route_verify.KNOWN_GAPS` の 13 件。2026-12-23 に 0 件になった。9 節）: LLM の base_url を叩く `nodes.py` の LLM 系・`rag.py`・`rag_graph.py`・`flow_app runner`・`cloud.py`・`runtime_provider.py`（優先 2。別の担い手の作業中）と、`llm-visual-review` の `local_only`・`sbx-relay-mcp` の `no_secrets`（静的に証明できない主張）。

## 9. 入口の整理と、残りの統合（2026-12-23 `refactor/route-cleanup`）

利用者（2026-12-23）「ルートの適正化を徹底」。6 節までが情報の伝達ルートだったのに対し、ここでは HTTP と WebSocket の入口も全部数えた。

### 9.1 数

| | 前 | 後 |
|---|---|---|
| 既定の構成の入口（道の数。WebSocket 13 を含む） | 1079 | 1058 |
| 同（メソッドごと） | 1104 | 1083 |
| 同じメソッド・同じ形の道が 2 つある組 | 0 | 0 |
| 先に登録された道に隠れて届かない入口 | 0 | 0 |
| 決まった語の数が同じで、特定の値のときだけ重なる組（害なし） | 2 | 2 |
| 呼び手が見つからない入口（下の台帳の照合。外との約束の 115 本を除く） | 67 | 53 |
| `route_verify.KNOWN_GAPS`（既知の不合格） | 5 | 0 |

- 数え方は `include_router` を全部開いた後の実物（OpenCode を有効にした構成は、Add-on の MCP と OpenCode の分が増える）。
- 画面の router（React）は、重複・入口の無い画面とも 0。`/opencode` → `/opencode-v2` の転送は、保存された URL のために残す。
- 消した 21 本のうち 7 本は、似た語が画面にあって照合では「呼び手あり」に見えた。画面のコードを 1 本ずつ読んで決めた。

### 9.2 消した入口（21 本）

画面・Service Worker・配備の道具・試験以外の呼び手が無く、同じ仕事の口がほかにあるか、画面からもう届かない物だけ。画面用の API は `X-Requested-With` と Cookie のセッションが要るので、外の機械が直接使っていることはまず無い。

| 入口 | 今の口 |
|---|---|
| `GET /models/providers`・`GET /models/providers/{id}/health` | `/models/cloud-summary`・各ランタイムの状態 |
| `DELETE /models/providers/{pid}/models/{id}`・`GET`/`PUT` `…/config` | `/models/llama/instances/{alias}/…`・各ランタイムの口 |
| `POST /models/llama/switch`・`/start`・`/stop`・`GET`/`PUT` `/models/llama/instance` | `/models/llama/instances/{alias}/…`（名前つき。1 件だけだったころの互換の口） |
| `GET /models/llama/endpoints/{id}/capacity` | `GET /models/llama/capacity` |
| `GET /inference-nodes/homehub` | `/inference-nodes` の応答に入っている |
| `POST /knowledge/collections/{name}/graph` | `…/graph-jobs`（同じ仕事をジョブで行う） |
| `GET /knowledge/material-kinds` | 画面の語彙は同じ表から作る生成物（`material_kinds.py`）で、API では読まない |
| `POST /knowledge/research/{ref}/verdicts` | `workflows/research_verify` が `research.set_verdicts` を直接呼ぶ |
| `DELETE /knowledge/documents/{ref}` | 一括の削除（同じ `trash.trash`） |
| `PUT /project-lab/projects/{id}/cast/people/{pid}/voice/readings` | `…/voice/retrial`（読みを渡して試作をやり直す） |
| `POST /files/upload` | `/files/uploads`（分割。小さいファイルも同じ） |
| `POST /skills/{id}/check-update` | `/skills/check-updates` |
| `GET /alert-events`・`POST /alert-events/dismiss` | ホームの要約と `/home-notices`。解決済みを含む履歴を読む口は無くなった（DB には残る。画面からは 2026-12-01 から届かなかった） |

### 9.3 1 つに寄せた物

| 同じ仕事 | 前 | 後 |
|---|---|---|
| 資料の取り込み | `…/documents` と `…/ingest-jobs` が別々に読み取り・検査 | `knowledge_router._ingest_body`。同期のファイル読みで本体が止まるのも直った |
| Radiance と Sly-Radiance の入口 7 本ずつ | 同じ形の写し | `models_mgmt/router._ContainerRuntime`（道・応答・監査の名前は同じ） |
| 手元か外かの判定 | `runtime_provider`・`chat_persist`・`companion/talk`・`memory`・`commander/teams` が各自に `chat_local`・`offline`・接頭辞を見る | `security/caller_tier`（`outside_model`・`hand_url`・`leaves_machine`・`require_local_choice` など） |
| 検査つきのダウンロード | Android SDK・Lean・Playwright・Release bundle・持ち歩く機器のアプリ・音声認識・読み上げ・並べ替えの 8 か所 | `web_collector/download.py`（ホストの固定・各段の検査・大きさ・SHA-256・失敗したら残さない） |
| 鍵の保存庫の残り | `cloud`・`hub_link`・`webpush` が各自に一時ファイルと 0600、`runpod`・`nodes`・`homehub`・`cloud` が各自に復号の失敗を握る | `security/keystore` の `write_json`・`unseal`。保存の場所・形・暗号文は同じ。`cloud` は書いてから 0600 にしていたので、書いている間は他の利用者に読める瞬間があった |

`KNOWN_GAPS` の 5 件（`knowledge-gate:judge-exception`）は、判定を `caller_tier` へ移して消した。例外の表を広げて消したのではない（試験 `test_access_gate_scenes` が、窓口の外の判定が 0 件であることと、入れると見つかることの両方を見る）。

### 9.4 Mac 版の地図で直した誤り

- `mcp-ops` に「バックアップを作れません（500）」が残っていた。直った後に、同じ確認を使うもう 1 本（`ui-api-monitor`）の記録だけを取り直していたため。動かし直して消した。
- `llm-news-cpu`・`llm-ocw-ocr-cpu`・`dev-test-run` の「試験が落ちる」は、試験を機種で分ける前の記録。流し直した。`dev-test-run` は飛ばした試験の数も出すようにし、動かない所を書いた。
- `route-check --only <線> --record` は、その線の分だけを書く。同じ確認を使うほかの線は、別に取り直す。

### 9.5 残した物と理由

- **外との約束（115 本）**: Add-on の実行部品と画面の中継・管理アプリの中継・持ち歩く機器・OpenAI 互換・webhook・MCP・GPU の順番。相手がこのリポジトリの外にいる。
- **呼び手が見つからない 53 本**: 1 本ずつの理由は `backend/tests/test_route_callers.py` の `UNCALLED`。多くは、ほかに同じ仕事の口が無い物（Hugging Face の鍵を入れる・セーブの控えを戻す・RunPod の置き場を消す）。画面を作るか消すかは利用者が決める。
- **まだ寄せていない重複**:

| 重複 | 寄せない理由 | 案 | 危険度 |
|---|---|---|---|
| `models_mgmt/hf`・`news/cpu_llm`・`release_assets` のダウンロード | 途中から続ける・進み具合を出す・配布の目録から選ぶ、と形が違う | `download.py` に「続きから」を足してから移す。`cpu_llm` の宛先の検査は「安全の点検」の側で付ける | 中 |
| `companion/usb`・`noesis_replica` の鍵の読み書き | 復号の失敗を「無い」にしてよいか（Wi-Fi の設定・写しの正しさ）が場所で違う | 失敗の扱いを決めてから `keystore` へ | 高 |
| SHA-256 を数えるだけの小さな関数 | 数行で、読み方（ファイル・fd・メモリ）が違う | 触るときに `download.py` の物へ | 低 |

### 9.6 再発の防止

- `test_route_order.py`: 同じ形の道・隠れた道・決まった語の数が同じ重なり（今の 2 組だけ許す）。WebSocket と、OpenCode を有効にしたときだけ付く入口も見る。
- `test_route_callers.py`: 呼び手の見つからない入口が増えると落ちる。台帳に残った古い項目でも落ちる。似た語があれば「呼び手あり」になる、ゆるい照合。
- `test_access_gate_scenes.py`: 手元か外かの判定・実行元の確認を、`caller_tier` を通さずに呼ぶと落ちる。
