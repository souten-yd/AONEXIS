# LLM の経路の棚卸し・評価・最適化の設計（2026-12-01）

利用者（2026-12-01）「LLM 関連機能では、ゲートウェイを通らない経路があったり、Add-on 用のゲートウェイがあるが、ゲートウェイは通らなくていいのか。関連機能をすべて抽出し、無駄や無理を排除し、最適化できないか。モデルの載せ替え、Add-on 連携など、無駄な時間が発生していないか。有用性がある提案だけ採用して」。

この文書は**評価と設計だけ**（コードは変えていない）。`docs/PLAN-llm-gateway-unification.md`（2026-11-29。段 0〜7。段 1・2 は実装済み）の**段 0（計測）を実データで埋め、段 3 以降を「数で効果が出るものだけ」に絞り直す**位置づけ。測定の本文は `~/ControlDeck-評価/2026-12-01-LLMの経路の棚卸しと評価.md`、測定の台本は `tools/llm-route-eval/`。

## 0. 結論（先に）

- **「全部をゲートウェイの HTTP に通す」は採らない**。実測で、ゲートウェイを通すと 1 要求あたり **約 134 ms** 遅くなる（載っているモデルへの 1 トークンの要求で 170.5 ms 対 36.0 ms・12 組の中央値）。一方、ゲートウェイを通らない内部の直結の chat は、ローカルの chat 全体の **約 0.8%**（10 日で約 200 件 / 26,412 件）しかなく、外部（クラウド）への生成は **100% ゲートウェイを通っている**（4,389 件）。安全の関所（守る資料の検査）は、内部の直結でも `runtime_provider.check_destination` を通る。通す先を HTTP に揃えても、安全は増えず遅くなる。
- **採るのは 4 つ**: ① ゲートウェイの上乗せを削る（インスタンス一覧の使い回し。見込み −約 100 ms/要求）、② 載せたまま待つ時間を使われ方に合わせる（アイドル解放の直後の読み直しが 10 日で 36 回・33.7 分）、③ ローカルの使用を呼び出し元ごとに記録する（いまは誰が使ったか記録に残らない）、④ 内部の直結も「載せ替えの調停と GPU の借り受け」だけは同じ関数を通す（HTTP は通さない。効果は速さではなく取り合いの解消。フラグ付き・影で比べてから）。
- **採らないのは 5 つ**: 全部を HTTP ゲートウェイへ／Add-on 用 AI ゲートウェイの経路の統合（10 日で生成の呼び出し 0 件・契約を変えると Add-on の作り直し）／補助（埋め込み）の停止の見直し（10 日で 14.2 分・ほぼ背景）／埋め込み・rerank を GPU の借り受けに通す／載せ替えの調停の点数の作り直し（#829 の後の数を見てから）。

## 1. 棚卸し（LLM・埋め込み・reranker・画像/音声の AI を呼ぶ経路）

入口は 7 系統・呼び出し元は 27。列の意味: **関所**＝守る資料の検査（`check_destination`＝機密・ローカル専用は cloud: と loopback 以外を断つ／`content_guard`＝本文の指紋の照合。クラウド行きだけ）、**調停**＝載せ替えの調停役（`swap_scheduler`）、**借受**＝GPU の借り受け（`resources/broker` の lease）、**計測**＝`live_stats`（速さ・処理中）と使用の記録。

### A. ゲートウェイの HTTP（`/api/v1/llm/v1/chat/completions`・`models_mgmt/gateway.py`）

| 呼び出し元 | 宛先 | 関所 | 調停 | 借受 | 載せ替え | 計測 | ルート |
|---|---|---|---|---|---|---|---|
| OpenCode（run・TUI・チャット。runtime config が URL と識別ヘッダを持つ） | ローカル全ランタイム／cloud: | 機密の印で cloud: を 403・`content_guard` | あり | あり | 起こす | live_stats・cloud は usage | `llm-gw-opencode` |
| 箱の OpenCode（`maintenance/sandbox_gateway.py` の中継 → 本番のゲートウェイ） | 同上（cloud は中継の許可しだい） | 同上 | あり | あり | 起こす | 同上 | `sbx-*`・`llm-gw-opencode` |
| 外部クライアント・Noesis（PC の常駐）など（鍵か loopback＋`x-requested-with`） | 同上 | 同上 | あり | あり | 起こす | 同上 | `llm-gw-api` |
| 画面の関門（`maintenance/visual_review.py`） | ローカル（画像を読めるモデル） | 機密の印 | あり | あり | 起こす | live_stats | `llm-visual-review` |
| 内部の機能が `cloud:` を選んだとき（アシスタント・ニュース・Workflow。`resolve_internal_target` がゲートウェイ自身へ戻す） | 外部 LLM | `check_destination`＋ゲートウェイの 403・`content_guard`・上限額 | 不要 | 不要 | なし | usage（cloud-usage.jsonl） | `llm-cloud` |

### B. 内部の直結（`runtime_provider`。ゲートウェイの HTTP へ戻らず実ポートを叩く）

| 呼び出し元 | 呼び方 | 宛先 | 関所 | 調停 | 借受 | 載せ替え | 計測 |
|---|---|---|---|---|---|---|---|
| AI アシスタントの会話（`workflows/chat_router.py`・`chat_persist.py`） | `provider_for_request` → `stream_chat` | 選択中のローカル | `check_destination` | **なし** | **なし** | 起こす（provider の `_prepare`。llama.cpp は `prepare_switch`、Strata・Maya・Radiance は各 `ensure_ready`） | live_stats |
| 会話の圧縮・要約（`chat_compaction.py`） | `complete` | 同上 | 同上 | なし | なし | 起こす | live_stats |
| RAG の生成（`workflows/rag.py`・`rag_graph.py`） | `post_llm` → `post_json` | 同上 | 同上 | なし | なし | llama.cpp だけ起こす（`llama.ensure_ready_by_base_url`） | **なし**（`post_json` は live_stats を呼ばない） |
| Workflow の LLM・judge・agent ノード（`workflows/nodes.py`） | `_llm_post` → `post_json`（Ollama は native `/api/chat`） | 設定の base_url | 同上（守るデータを読んだ実行は機密の印） | なし | なし | 起こす（`ensure_managed_runtime_ready`） | なし |
| ニュースの要約・一言・分類・ハブから借りた仕事（`news/llm.py`・`hub_jobs.py`） | `provider_for_request` → `complete` | 選択中のローカル／cloud: | 同上＋`check_allowed` | なし | なし | llama.cpp だけ起こす | live_stats |
| 特許（`patents/judge.py`・`service.py`・`survey.py`） | `RuntimeChatRequest(confidential/local_only)` | ローカルだけ | `check_destination`（loopback 限定） | なし | なし | 起こす | live_stats |
| ナレッジ（`knowledge/analysis.py`・`essence.py`・`pdf_ingest.py`） | 同上 | ローカルだけ | 同上 | なし | なし | 起こす | live_stats |
| Deep Research・調査の道具（`workflows/deep_research.py`・`research_tools.py`） | アシスタントと同じ出口 | 選択中のローカル | 同上 | なし | なし | 起こす | live_stats |

### C. 埋め込み・rerank

| 呼び出し元 | 呼び方 | 宛先 | 関所 | 調停・借受 | 載せ替え | 計測 |
|---|---|---|---|---|---|---|
| RAG の取り込み・検索、ナレッジ（`workflows/rag.py` の `embed`・`knowledge/context.py`）、ニュースの同期 | `post_llm` → `/embeddings` | llama.cpp の bge-m3（8094・GPU） | `require_loopback_embed`＋`check_destination` | なし | 補助を起動（大きな LLM を載せる前には止められる） | なし |
| Workflow の AI 補助ノード（embedding・rerank・judge） | `_llm_post` | 設定の base_url | `check_destination` | なし | 起動 | なし |
| rerank（`workflows/rag.py` の `_rerank`） | `cpu_reranker.score`（子プロセス。CPU か GPU の ruri）／llama.cpp の `/rerank` | CPU・GPU | ローカルだけ（外へ出る道が無い） | なし | GPU の ruri は LLM を載せる前に止められる | `rerank_stats`（回数・時間） |

### D. Add-on 用 AI ゲートウェイ（`/api/v1/addon-runtime/{id}/ai/*`・ローカル専用）

| 呼び出し元 | 呼び方 | 宛先 | 関所 | 調停 | 借受 | 計測 |
|---|---|---|---|---|---|---|
| Add-on の生成（`addon_runtime/ai.py` の `complete`・`stream`） | `resolve_ai_target` → `provider_for_base_url` | 選択中のローカル | Add-on のトークン・`require_local_target`（ローカルだけ） | **なし** | あり（`gateway._acquire_gateway_lease` を借りる） | live_stats |
| Add-on の埋め込み・rerank（`addon_runtime/retrieval_ai.py`） | `/v1/embeddings`・`/rerank` | llama.cpp の補助 | 同上 | なし | あり | なし |
| Add-on の常駐の保持（`addon_runtime/ai_residency.py`） | hold の作成・更新 | 選択中のランタイム | 同上 | — | residency hold | — |

### E. GPU の貸し借り（LLM ではなく GPU そのもの）

| 呼び出し元 | 呼び方 | 中身 |
|---|---|---|
| MediaForge・SonicForge（画像・3D・音楽・効果音） | `/addon-runtime/{id}/resources/*` → `resources/broker` | 生成の前に GPU を借りる。LLM が退く（`step_aside`）・終わったら載せ直す（`addon_gpu.restore`） |
| AONEXIS の Job（`jobs/service.py` の `_admit_resource`） | `broker.submit` | 同じ仲介 |
| エージェントの道具（MCP の画像・音声の生成。`addons/agent_mcp.py` → Add-on） | Add-on の Job | Add-on 側が上の道で GPU を借りる |

### F. 本体の子プロセスの独自ランタイム（GPU を使わない・ゲートウェイの外）

| 機能 | 中身 | 関所・計測 |
|---|---|---|
| ニュースの下ごしらえ（`news/cpu_llm.py`） | CPU 専用の llama-server を一時のポートで起動して直接叩く | 127.0.0.1 だけ。調停・借受・計測は通らない（GPU を使わないので取り合いは起きない） |
| 音声入力（`workflows/asr.py`。whisper.cpp・Parakeet・sherpa） | 子プロセス | ローカルだけ |
| 読み上げ（`speech/supertonic.py`） | 子プロセス | ローカルだけ |
| CPU の reranker（`workflows/cpu_reranker.py`） | 子プロセス（worker） | ローカルだけ |

### G. LLM の利用ではないもの

- ファンの調律の負荷（`monitoring/fan_tune.py`。llama を直接叩く・負荷の発生が目的）、生成した App の実行器（`flow_app/bundle/flowapp/runner.py`。別プロセス・設定の base_url）、外部プロバイダの管理の通信（モデル一覧・残高。`llm-cloud-egress`）。

### ルートマップと実コードの食い違い

`./deck.sh route-verify` は合格（検査は「ゲートウェイの呼び出し元・MCP・通知・外部の出口」が対象で、**loopback の LLM の呼び出しは検査の外**）。そのうえで、読んで分かった食い違いは次のとおり。どれも「守りが欠けている」ではなく「地図から読み取れない」。

| # | 食い違い | 直し方（段 0 でまとめて） |
|---|---|---|
| 1 | `news/cpu_llm.py`（CPU の LLM の子プロセス）・`workflows/rag_graph.py`・`monitoring/fan_tune.py` は、どのルートの owner にも出てこない | `llm-direct-local` の owner に rag_graph を足す。cpu_llm は 1 本のルート（news → 一時の llama-server・loopback）を足す。fan_tune は備考に「LLM の利用ではない」と書く |
| 2 | Add-on の埋め込み・rerank（`addon_runtime/retrieval_ai.py`）と常駐の保持（`ai_residency.py`）が `llm-addon-ai` の owner に無い | owner に足す |
| 3 | Add-on 用 AI ゲートウェイからローカルのランタイムへの先（`ai_gateway` → llama・Strata・Radiance…）の辺が地図に無い。地図では Add-on の AI がどのランタイムへ行くか読めない | `ai_gateway → runtime_provider` の 1 本を足す（実際に `provider_for_base_url` を使う） |
| 4 | `llm-local-strata / -maya / -radiance / -sly` は元がゲートウェイだけ。内部の直結も同じランタイムへ行く（`llm-direct-local` の備考に文で書いてあるだけ） | `llm-direct-local` の先を「ローカルのランタイム全部」と読めるように、備考ではなく先のノードをまとめる |
| 5 | `llm-gw-assistant / -workflows / -news` は道が `gateway` のままだが、ローカルの要求はゲートウェイを通らない（先のノードは `runtime_provider` に直してある） | 道の名前を実態（内部の直結）に合わせるか、備考の先頭に書く |
| 6 | 画面の関門の識別ヘッダ `visual-review` は `cloud.CALLERS` に無い（api 扱い） | 案 ③（呼び出し元ごとの記録）で、記録用の名乗りと外部送信の許可の単位を分ける |

## 2. 実測（本番の記録の写し。2026-11-22〜12-01 の 9.9 日）

出どころ: 本体の journal（httpx の送信の行と uvicorn の受け口の行）・箱の中継の journal・`data/diagnostics/load.sqlite3`（11-29 15:26 からの 55 時間ぶんだけ）・`cloud-usage.jsonl`。数え方と限界は評価の本文に書いた。

| 項目 | 数 |
|---|---|
| ゲートウェイが受けた chat | 30,828 件（200 が 30,599・503 が 142・403 が 64・500 が 12・502 が 6・400 が 5） |
| うち外部（OpenRouter）へ | 4,389 件（外部への生成はすべてゲートウェイ経由） |
| ローカルのランタイムへ届いた chat（管理ポート・2xx） | 26,412 件（Radiance 22,625・Strata 2,504・Sly 1,064・Maya 136 ほか） |
| **ゲートウェイを通らない内部の直結の chat（差し引き）** | **約 200 件＝ローカルの chat の約 0.8%**（日に 3〜50 件） |
| 埋め込み（bge-m3）— すべて直結 | 2,635 件 |
| ニュースの CPU の LLM（一時のポート）— 直結 | 427 件 |
| Add-on 用 AI ゲートウェイ | `ai/capabilities` 36 件・**`ai/complete`・`stream` 0 件**・GPU の借り受け 1 件（貸し 1 回・載せ直し 1 回） |
| **ゲートウェイの上乗せ**（載っている Radiance へ 1 トークン・12 組を交互に） | **経由 170.5 ms・直結 36.0 ms・差 134 ms**（最小どうしの差 130 ms） |
| モデルの読み込み（空の状態から） | 65 回・合計 54.7 分・中央 67 秒（Radiance 4 秒・Strata 72 秒・Sly 81 秒・Maya 73〜213 秒） |
| 別のモデルへの載せ替え | 29 回・合計 40.9 分・中央 74 秒。待たされた要求 42 件・待ちの最長は中央 100 秒・最大 427 秒 |
| 載せ替えの往復（A→B の後 10 分以内に B→A） | 29 回のうち 19 回（11-22 と 11-28 に集中。箱の OpenCode が 2 つのモデルを交互に呼んだ） |
| 載せ替えの失敗 | 19 回・待ち 36.7 分。待っていた要求への 503 は 91 件（うち 76 件が 11-29。69 件は「起動の失敗が続いた」後の間を置く間の断り） |
| **アイドル解放（30 分）→ 同じモデルの読み直し** | LLM の解放 63 回のうち、**5 分以内に読み直し 28 回・30 分以内 36 回（読み直しの時間 33.7 分）** |
| 補助（埋め込み）の停止 → 起動し直し | 117 回（LLM を載せる前の停止 66・アイドル 51）・起動待ちは中央 4 秒・合計 14.2 分 |
| 本体の再起動 | 127 回（開発の反映。再起動のたびに調停役・借り受けの状態は初めから） |

読み取れること:

1. **通らない経路は「数」では小さい**（0.8%）。大半は OpenCode・箱・Noesis がゲートウェイを通って使っている。通らない経路の問題は、数ではなく「調停と借り受けが効かない」こと（内部の直結は実行中の数に数えられず、載せ替えの順番にも並ばない）。ただし記録の上で、それが原因と特定できる失敗は 10 日で「解放を見送り（推論中）」3 回しか無い。
2. **ゲートウェイは遅い（+134 ms）**。内訳は、コードを読むかぎり「インスタンスの一覧（`local_llm.list_instances`。インスタンスごとに `systemctl show` を引く。`GET /v1/models` の実測で 1 回 13〜14 ms）」を 1 要求の中で 5〜7 回引き直していること（宛先の解決・調停役の見取り図・`prepare_switch`・`resource_request`・`reservations`・`ensure_ready`・最初のトークンの記録）と、載っているモデルにも毎回 `GET /v1/models` で起動の確認をしていること。**これは読んだ上での見立てで、段ごとの時間はまだ測っていない**（段 1 の最初に測る）。
3. **アイドル解放が使われ方と噛み合っていない**。背景の利用（30 分強の周期で来るまとまった要求）に対して、解放の待ち時間がちょうど 30 分なので、「使う → 30 分で降ろす → 1〜7 分後にまた載せる」を繰り返している。載せたまま待つ間の GPU の電力は、負荷の記録の 1 分（VRAM 28.8 GB を抱えて待機）で 13 W だった。
4. **Add-on の連携の往復は、この期間ほぼ起きていない**（生成 0・GPU の貸し 1 回）。無駄を測れるほどの量が無い。
5. **誰が使ったかが記録に残らない**。ローカルの使用は呼び出し元（`x-control-deck-client`）ごとに保存されておらず、上の「0.8%」も差し引きでしか出せない。クラウドだけ `cloud-usage.jsonl` に呼び出し元がある。

## 3. 案と比較

| # | 案 | 効果（数） | 手間 | 危険 | 測り方 | 判断 |
|---|---|---|---|---|---|---|
| P1 | **ゲートウェイの鎖の中でインスタンスの一覧を使い回す**（1 要求の中は 1 回・調停役の見取り図と同じ 1 秒の使い回し。状態が変わる操作〔起動・停止〕で捨てる）。載っているモデルの起動の確認も同じ見取り図で省く | 見込み −約 100 ms/要求（134 → 30 ms 前後）。10 日で 3 万件なので合計 約 50 分、最初のトークンまでが毎回 0.1 秒早くなる。P4 の前提 | 小（gateway・local_llm・resource_provider） | 中: 古い見取り図で「載っている」と誤ると接続失敗になる。起動・停止・アイドル解放で必ず捨て、接続失敗は 1 回だけ引き直してやり直す | `tools/llm-route-eval/measure_overhead_live.py`（前後）・鎖の段ごとの時間 | **採る**（先に段ごとの時間を測り、見立てが外れたら採らない） |
| P2 | **載せたまま待つ時間を使われ方に合わせる**: アイドルで降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら、そのモデルの待ち時間を伸ばす（上限つき・使われなくなれば戻す）。Add-on が GPU を借りたいときは今までどおり退く | 10 日で読み直し 34〜36 回・31〜34 分を無くす。Strata は 1 回 72 秒、待つのはほぼ背景の仕事 | 小（`large_model_lifecycle` のアイドルの判定だけ） | 低: 載せたままの時間が増える（待機 13 W・RAM 約 20 GB を抱える）。Strata の更新は載っていると失敗する（memory）ので、更新の前に降ろす今の手順は変えない | `analyze_swaps.py` の「アイドル解放 → 読み直し」を前後で | **採る**（上限は利用者に決めてもらう） |
| P3 | **ローカルの使用を呼び出し元ごとに記録**: ゲートウェイと内部の直結の両方で、呼び出し元・モデル・待ち（調停・借り受け・起動）・所要を 1 行（本文は残さない） | 速さへの効果は無い。経路の評価が差し引きでなく直接できるようになり、P1・P2・P4 の効果の確認に要る | 小 | 低: 書き込みが増える（負荷の記録と同じまとめ書きにする） | 記録そのもの | **採る**（診断を足す決まり） |
| P4 | **内部の直結も、載せ替えの調停と GPU の借り受けは同じ関数を通す**（既存の計画の段 4・5。HTTP は通さず、`gateway_chat` の「調停 → 起動の直列 → 借り受け → 起動の確認」を 1 つの入れ物に切り出して、ゲートウェイ・Add-on・内部が同じものを呼ぶ） | 速さは増えない（P1 の後で +30 ms 前後の見込み）。効果は取り合いの解消: 内部の要求が実行中の数に入り、載せ替えの順番に並ぶ。記録で特定できた害は 10 日で 3 回 | 中〜大（中核を触る） | 高: `gateway_chat`・`_acquire_gateway_lease` は事故の跡が詰まっている。設定のフラグで切り替え・影で比べる | P3 の記録で「内部の要求が載せ替えで断られた・実行中に降ろされた」数 | **条件つきで採る**: P3 を先に入れて 2 週間数え、害が月に数回より多ければ進める。少なければ見送る |
| P5 | 全部をゲートウェイの HTTP へ統一 | 安全は増えない（関所は既に通る・クラウドは 100% 経由）。**1 要求 +134 ms**、内部の 1 会話（RAG・圧縮・生成で数回）で +0.3〜0.5 秒 | 大 | 高（応答の形・ストリーム・取り消し・思考の扱いが変わる） | — | **採らない** |
| P6 | Add-on 用 AI ゲートウェイを本体のゲートウェイへ統合 | 10 日で生成の呼び出し 0 件。統合しても減る時間が無い | 大（契約を変えると MediaForge・SonicForge の作り直しと Release） | 高 | — | **採らない**（契約面は変えない。中の借り受けは P4 を進めるなら同じ入れ物を使う） |
| P7 | 補助（埋め込み・GPU の reranker）を LLM の読み込みの前に止めない／bge-m3 を CPU へ | 10 日で 14.2 分（1 回 中央 4 秒・ほぼ背景のニュースの同期） | 中 | 中: 止めないと大きなモデルで OOM（2026-11-20 に利用者と決めた「順番に頼らない方法」） | — | **採らない**（会話の最初の検索が 4〜10 秒遅れるのが気になるなら、CPU の埋め込みを別に評価する） |
| P8 | 埋め込み・rerank も GPU の借り受けに通す | 取り合いの記録なし（「lease が返らず待った」0 回） | 中 | 中 | — | **採らない** |
| P9 | 載せ替えの調停の点数を作り直す（往復を減らす） | 往復 19 回は 2 日に集中。失敗 19 回・503 91 件の大半は起動の失敗（#829 で起動前に空き VRAM を待つよう直したばかり） | 中 | 中 | `analyze_swaps.py` を #829 の後の 1〜2 週間で | **いまは採らない**（#829 の後の数を見てから。見込みの秒が既定値 60 秒のままの載せ替えが 94 回中 42 回あるのは、本体の再起動で実測が消えるため。実測を保存するだけの小さな直しは P3 と一緒に入れる） |
| P10 | ニュースの CPU の LLM・音声・CPU の reranker をゲートウェイへ | GPU を使わないので取り合いが無い | — | — | — | **採らない**（地図に書くだけ） |

## 4. 段に分けた実装と切り替えの計画

| 段 | 中身 | 切り替え方 | 合格の条件 | 戻し方 |
|---|---|---|---|---|
| 0 | ルートマップの食い違い 6 件を直す（地図だけ） | — | `route-verify`・`feature-map --check` 合格 | revert |
| 1 | **P3 記録**: 呼び出し元・モデル・待ち・所要の 1 行。鎖の段ごとの時間（解決・調停・借り受け・起動の確認・転送・返却）。載せ替えの実測の保存 | 足すだけ（振る舞いは変えない） | 記録の書き込みで上乗せが 1 ms 未満。1 週間ぶんで経路ごとの数が出る | 設定で記録を切る |
| 2 | **P1 一覧の使い回し** | 設定のフラグ（既定は切）。入れた要求と入れない要求を割合で混ぜ、段 1 の記録で比べる | 上乗せの中央値が 50 ms 以下・接続失敗と 503 が増えない・既存の試験（冷間の同時要求・載せ替え）合格 | フラグを切る |
| 3 | **P2 待ち時間の調整** | 設定（既定は今の 30 分固定）。まず「伸ばすと判断したか」を記録するだけ（影）、1 週間で読み直しがどれだけ減るはずかを数えてから有効に | 影の数で読み直しが半分以下になる見込み・Add-on への貸し出しと Strata の更新が今までどおり通る | 設定を固定へ戻す |
| 4 | **P4 入れ物の切り出し**（段 1 の数で害が確かめられたときだけ） | ① 中身を移すだけでゲートウェイが新しい入れ物を使う（振る舞い同じ・試験で固定）② 内部の直結はフラグで、呼び出し元を 1 つずつ（ニュース → ナレッジ → Workflow → アシスタントの順。背景から） | 全呼び出し元が新しい道で動く（棚卸しの表の B・D を 1 行ずつ確かめる）・内部の要求の待ちが悪化しない・断りが増えない | 呼び出し元ごとのフラグを切る |

- **影の比べ方**: LLM の生成は同じ要求を二重に流すと GPU を倍使うので、二重には流さない。**判断だけを影で出す**（新しい道なら「待つ・載せ替える・断る」のどれになったかを記録し、実際は旧い道で実行する）。P1 は割合で混ぜる。
- **網羅性の確かめ**: 棚卸しの表（A〜F の 27 の呼び出し元）を点検表にし、各行を検証用インスタンス（`./deck.sh e2e`・見本データ）で 1 回ずつ動かして段 1 の記録に出ることを確かめる。本番では実データで同じ表を埋める。
- **変えないもの**: 「呼ばれたらロードする」方式・Add-on との契約面・`release_on_request` の解放量の式・守る資料の関所（`check_destination`・`content_guard`・`knowledge/protection`）。

### 実装の状況（2026-12-01）

- 段 0・段 1 は実装した（`feat/llm-route-s01`。`docs/implementation-status.md` 参照）。記録の置き場は負荷の記録（`load.sqlite3` の `llm.*` 指標）、読み出しは `GET /diagnostics/llm-usage`。段 2 以降は、段 1 の数（`llm.stage.list_n`・`llm.stage.pre_total`・`llm.idle.*`）を 1 週間見てから判断する。

### 実装の状況（2026-12-02・段 2 = P1）

- 実装した（`feat/llm-route-p1`）。設定 `RuntimePolicy.gateway_reuse_instances`（`model-runtime-policy.json`・**既定は切**）。入のとき `local_llm.list_instances` が同じ引数の結果を 1 秒（調停役の見取り図と同じ）使い回す（呼び出し側が書き換えても元は壊れないよう写しを返す）。**捨てる**: `local_llm.invalidate_instances()` を、起動・停止（`start_instance`・`stop_instance`・`ensure_ready` が起動したとき）・調停役の載せ替え（`swap_scheduler.invalidate_snapshot`）・アイドル解放（llama・大きなランタイム）・Add-on への貸し出し（`release_on_request`）で呼ぶ。**接続の失敗**はゲートウェイの転送（ストリーム・非ストリーム）で 1 回だけ、一覧を捨てて起動を確かめ（`ensure_ready`）てやり直す（切なら今まで通りそのまま失敗）。
- 測定（`tools/llm-route-eval/measure_p1_reuse.py`・本番へ要求を投げない差し替え環境・一覧 1 回 19 ms）と判定は `~/ControlDeck-評価/2026-12-02-LLM経路P1の測定.md`。段 1 の鎖で、要求ごとに使い回しを捨てた場合の上乗せは 切 39.9 → 入 20.5 ms（list_n 2 → 1）。本番の 134 ms（list_n 5〜7）は差し替え環境では再現できないので、合格条件（中央値 50 ms 以下）の最終判定は本番で入にして `measure_overhead_live.py` と `/diagnostics/llm-usage` の `list_n`・`pre_total` で見る。
- 副産物の修正: ゲートウェイの非ストリーム転送で、転送先へ接続できないと、変数名の重なり（`upstream`）で本来の `ConnectError` が `AttributeError` に化けていた。

### 実装の状況（2026-12-04・段 3 = P2）

- 利用者の許可（「他の要望があったら載せ替えればよいので問題ないと判断した」）を受けて、影から実際の延長へ進めた（`feat/llm-route-p2`）。設定 `RuntimePolicy.idle_adaptive_extend`（**既定は入**）・`idle_extend_max_minutes`（既定 90）。`llm_trace.effective_idle_minutes(alias, policy)` が、直近の解放が続けて 15 分以内に読み直されていた回数 streak から、待ちを 2 回で 2 倍・3 回以上で 3 倍（上限 90 分。基本の待ちが上限より長ければ基本のまま）にする。次の解放の後に 15 分以内の読み直しが無ければ streak が切れて基本の待ちへ戻る。サーバーモード中は伸ばさない。llama.cpp のアイドルの loop と Maya・Strata・Radiance・Sly の `idle_unload_once` が使う。
- 載せ替え（`prepare_switch`・`release_for`）・Add-on への貸し出し（`release_for_addon`・`release_on_request`）・Strata の更新前の解放は、アイドルの待ちを見ずに降ろすので変わらない（試験 `test_idle_adaptive_extend.py`）。
- 見込み（`tools/llm-route-eval/simulate_p2.py`・本番の journal の写し 11-22〜12-04・解放 76 回）: 30 分以内の読み直し 36 回・33.7 分のうち、**28 回・26.0 分が消える**。代わりに載せたまま余計に待つ時間が合計 4.9 時間（13 W として約 63 Wh）。確かめは実装後の `llm.idle.reread_*`（診断 `/diagnostics/llm-usage` の `idle`）で。

## 5. ルートマップとの対応（変える経路の id）

| 段 | ルート | 変え方 |
|---|---|---|
| 0 | `llm-direct-local` | owner に `workflows/rag_graph.py` を足す。先を「ローカルのランタイム全部」と読める形に |
| 0 | `llm-addon-ai` | owner に `addon_runtime/retrieval_ai.py`・`ai_residency.py` を足す |
| 0 | （新）Add-on 用 AI ゲートウェイ → 内部の直結 | 1 本足す |
| 0 | （新）ニュース → CPU の LLM（一時の llama-server） | 1 本足す（loopback・local_only） |
| 0 | `llm-gw-assistant`・`llm-gw-workflows`・`llm-gw-news` | 備考（または道の名前）を実態に合わせる |
| 1 | `llm-gw-api`・`llm-visual-review` | 記録用の名乗りを備考に書く |
| 2・3 | `llm-local-llama`・`-strata`・`-maya`・`-radiance`・`-sly` | 道は変えない。備考に使い回しと待ち時間の調整を書く |
| 4 | `llm-direct-local`・`llm-addon-ai`・`llm-internal-features` | 「調停・借り受けを通る」と書き、守りの印は変えない |

## 6. 利用者に決めてほしいこと

1. **載せたまま待つ時間の上限**（P2）。案: 自動で伸ばす上限 90 分。待機の電力は約 13 W・RAM 約 20 GB を抱えたまま。もっと単純に「30 分 → 45 分へ固定で伸ばす」でも、記録の上では読み直しの大半（5 分以内の 28 回）が消える。
2. **P4（内部の直結を調停・借り受けに通す）を進める条件**。提案は「段 1 の記録を 2 週間取り、害が月に数回より多ければ進める」。数が少なくても揃えたい（作りの一貫性を優先）なら、そう決めてほしい。
3. **P7 を見直すか**（会話の最初の検索が、補助の起動し直しで 4〜10 秒遅れることがある）。気になるなら埋め込みを CPU に置く評価を別に行う。

## 7. P4 の調べと実装（2026-12-04）

利用者（2026-12-04）「ゲートウェイを通らない内部の呼び出しは待ちなどできるのか？アドオンとの協調動作や載せ替え動作などに影響がないか確認して、問題あれば修正して」。

### 7.1 調べ（コードと本番の記録。読むだけ）

内部の呼び出しは 2 種類ある。**特許・ナレッジ**（`patents/*`・`knowledge/*`）は `addon_runtime/ai._complete_with_host_admission`（Add-on 用 AI ゲートウェイの関数）を通り、借り受け（`_acquire_gateway_lease`＝`enter_request`・貸し出し中の待ち・broker）は受けている。**アシスタント・ニュース・Workflow・RAG・Deep Research** は `runtime_provider` の `complete`・`stream_chat`・`post_json` を直に呼び、何も受けていない。

| 観点 | 特許・ナレッジ（host admission） | アシスタント・ニュース・Workflow・RAG（直結） | 起きうる害 | 記録で実際に起きた回数 |
|---|---|---|---|---|
| (a) 実行中の数（`enter_request`） | 数える | **数えない** | 解放の drain（`release_on_request`・専有の `begin_exclusive`）が推論の終わりを待たない。`prepare_switch` の `_wait_idle_requests` も見ない | 0（`drain_timeout`・専有 0 回） |
| (b) 載せ替えの順番（`swap_scheduler`） | **並ばない** | **並ばない** | 調停役は実行中 0 と見て、推論中のモデルを降ろせる（Maya・Strata・Radiance の停止は接続を見ない） | 0（載せ替え 12 回のうち、直前 10 分に直結の呼び出しが終わっていたものは 0。ただし中断した呼び出しは記録に残らない） |
| (c) 貸し出し中・専有中 | 待つ（`enter_request`・`local_llm.ensure_ready` の `wait_returned`） | **待たない**。`_prepare` が各ランタイムの `ensure_ready` を直に呼ぶ（`wait_returned` するのは `local_llm.ensure_ready` だけ）ので、貸し出し中に貸したモデルを載せ直し、Add-on の隣へ載って両方 OOM になりうる | 貸し出しは 12 日で 1 回（11-25 21:12〜21:21）で、その間の chat 0 件。専有 0 回 |
| (d) 推論中のアイドル解放・載せ替え | アイドル解放は接続を見て守られる（`_client_connected`・`_has_connected_clients`）。載せ替え・`prepare_switch` は守られない | 同じ | アイドル解放 0。「解放を見送り（推論中）」3 回（11-22・調停役の導入前） |

量: 直結の chat は 5 日で addon 521（Add-on 用 AI ゲートウェイ）・news 446・assistant 32、ゲートウェイは 10,854 件。実害の記録は 0 件で、害は「起きうる」止まり（摩擦はまれ）。だが (c) は貸したモデルを載せ直す形で、起きれば両方落ちる。

### 7.2 直したこと（フラグ付き・既定は切）

- `models_mgmt/llm_admission.py`（新）: `gateway_chat` の「調停 → 起動の直列 → 借り受け → 起動の確認」を `admit()`（と `admitted()`）に**移しただけ**で、部品（`_model_startup`・`_acquire_gateway_lease`・`_release_gateway_lease`・`swap_scheduler`）は gateway.py に残して呼ぶ。ゲートウェイは常にこれを使う（振る舞いは移す前と同じ）。
- 設定 `RuntimePolicy.internal_admission`（既定 **切**）・`internal_admission_max_wait_sec`（既定 600）。
  - 切: 内部の直結・Add-on は今までのまま。**入なら待ったか**だけを `llm.admit.shadow.{total,lending,hold,swap,cut_risk}` に数える（`/diagnostics/llm-usage` の `admit`）。
  - 入: `runtime_provider.complete`・`stream_chat`・`post_json`（chat/completions）が 1 回の生成ぜんぶを `admit` で包む（実行中の数・調停役の順番・貸し出し中/専有中の待ち）。上限（`internal_admission_max_wait_sec`。調停の順番待ちと借り受けの待ちの合計・モデルを載せる時間は含めない）を超えたら `RuntimeProviderError` で断り（`llm.admit.refused`）、取り消し（呼び出し元の cancel）で全部返す。Add-on 用 AI ゲートウェイの生成（特許・ナレッジも）は、入のとき `_acquire_gateway_lease` の代わりに `admit` を使い調停役の順番にも並ぶ（`pre_admitted` で中の provider の二重を避ける）。
  - 対象外: 埋め込み・rerank（P8）、CPU の LLM・Ollama・外部・補助（`role != llm`）・ゲートウェイ宛。
- 変えていない: `gateway_chat`・`_acquire_gateway_lease`・`swap_scheduler`・`release_on_request` の解放量の申告。

### 7.3 入れる手順

影の数（`llm.admit.shadow.lending|hold|swap|cut_risk`）を 1〜2 週間見て、入にしても待ちが増えないこと・`cut_risk` の有無を確かめてから、本番で `internal_admission` を入にする（呼び出し元を絞る段階は設計 §4 段 4 のとおり背景のニュースから、は今回は一括のフラグ。必要なら分ける）。

