# 情報の伝達ルートの地図

**このファイルは `./deck.sh route-map` が `backend/app/route_map.py` から作る。手で編集しない**（試験が内容の一致を見る）。
新しく AI（モデル・CLI・道具）を足す・情報を渡す機能を作るときは、先に `backend/app/route_map.py` にルートを書き、作り直す。
地図に無いルート（ゲートウェイの呼び出し元・MCP の道具・通知の種類・外部への出口・tmux への送り込み）は `backend/tests/test_route_map.py` が落とす。`./deck.sh route-verify` は、地図がコードの実際（実在・逆向き・守りの裏付け・地図の外の出口）と合っているかも確かめる。
秘密（鍵の値）は書かない。「どこに保存されるか」だけを書く。

- ルート: 250 本、ノード: 59 個

## 検証の結果（`./deck.sh route-verify`）

- 静的な一覧・守りの目印を照合する。SSRF・LLM 宛先方針は owner の呼び出し箇所を見るが、分岐順や実リクエストごとの権限・接続を証明するものではない。
- 検査 1819 件: 合格 1819・既知の不合格 0・新しい不合格 0
- 守りの印を付けていないルート: `dev-test-run`

| 検査 | 合格 | 既知の不合格 | 新しい不合格 |
|---|---|---|---|
| `egress_call_internal_only` | 14 | 0 | 0 |
| `egress_internal_only` | 35 | 0 | 0 |
| `gateway_caller_exists` | 6 | 0 | 0 |
| `guard` | 700 | 0 | 0 |
| `knowledge-gate` | 10 | 0 | 0 |
| `llm_call_is_mapped` | 18 | 0 | 0 |
| `macos` | 62 | 0 | 0 |
| `mcp_tool_exists` | 74 | 0 | 0 |
| `notify_kind_exists` | 28 | 0 | 0 |
| `owner_exists` | 872 | 0 | 0 |

## 守りの印（guards）

| 印 | 意味 |
|---|---|
| `confidential` | 秘密の印（機密の会話・発明の内容）を見て外部へ出さない |
| `local_only` | ローカルの LLM だけを使う（外部のモデルへは出ない） |
| `approval` | 利用者の許可・設定（外部送信の許可、権限の確認、承認）が要る |
| `audit` | 監査ログ・使用の記録を残す |
| `auth` | ログイン・権限・トークンが要る |
| `path_check` | パスの検証（許したディレクトリの外へ出さない） |
| `no_secrets` | 鍵・トークンの値を読まない・返さない・ログに出さない（暗号化して保存） |
| `ssrf_guard` | ネットワーク宛先の検査（DNS・IP・許した URL・リダイレクトなど。適用範囲はルートごと） |
| `destination_policy` | LLM の機密・ローカル専用・オフライン方針に従う接続先の制限（一般の DNS・IP 検査ではない） |
| `peer_allowlist` | 接続元の IP を許可した範囲（家の LAN・Tailscale・ループバック）だけに絞る。外れたらすぐ閉じる |
| `loopback` | 同じ機械（127.0.0.1）の中だけ |
| `content_fingerprint` | 要求の本文を守るデータの指紋と照らし、写しなら断る（印に頼らない最後の関所） |

## 領域ごとのルート

### 利用者・画面・API（47 本）

```mermaid
flowchart LR
  user["利用者（ブラウザ・iPhone）"]
  frontend["画面（frontend / React）"]
  backend["backend（FastAPI）"]
  assistant["AI アシスタント（チャット）"]
  host_usb["ホストの USB 機器（/sys と /dev）と usbmuxd のソケット"]
  workflows["Workflow エンジン・Project Lab"]
  knowledge["ナレッジ・特許・規格"]
  news["ニュース機能"]
  opencode["OpenCode（serve・実行）"]
  secret_store["鍵の保存（暗号化・0600）"]
  terminal["Terminal（tmux・PTY）"]
  addons["Add-on（外部アプリ）"]
  inference_nodes["推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い）"]
  host_systemd["systemd・Podman・ホストの CLI"]
  ai_gateway["Add-on 用 AI ゲートウェイ（ローカル専用）"]
  test_harness["テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests）"]
  user -->|"ui-browser (api)"| frontend
  frontend -->|"ui-api-core (api)"| backend
  frontend -->|"ui-api-route-maps (api)"| backend
  frontend -->|"ui-api-models (api)"| backend
  frontend -->|"ui-api-features (api)"| backend
  frontend -->|"ui-api-chat (api)"| assistant
  frontend -->|"ui-api-companion (api)"| backend
  backend -->|"companion-usb-provision (file)"| host_usb
  frontend -->|"ui-api-workflows (api)"| workflows
  frontend -->|"ui-api-knowledge (api)"| knowledge
  news -->|"news-knowledge-write (api)"| knowledge
  workflows -->|"wf-rag-nodes (api)"| knowledge
  frontend -->|"search-unified (api)"| knowledge
  frontend -->|"knowledge-access-categories (api)"| knowledge
  frontend -->|"ui-api-news (api)"| news
  frontend -->|"ui-api-translate (api)"| news
  frontend -->|"ui-api-monitor (api)"| backend
  frontend -->|"ui-api-opencode (api)"| opencode
  frontend -->|"ui-api-keys (api)"| secret_store
  frontend -->|"ui-terminal-ws (api)"| terminal
  workflows -->|"project-lab-cast-addons (api)"| addons
  addons -->|"addon-inbox (file)"| backend
  frontend -->|"ui-addon-inbox (api)"| backend
  addons -->|"addon-borrow (egress)"| inference_nodes
  frontend -->|"ui-addon-borrow (api)"| backend
  backend -->|"work-run (egress)"| inference_nodes
  backend -->|"desk-copy (egress)"| inference_nodes
  inference_nodes -->|"desk-copy-lend (gateway)"| backend
  frontend -->|"ui-desk-copy (api)"| backend
  backend -->|"desk-far (egress)"| inference_nodes
  frontend -->|"ui-placement (api)"| backend
  addons -->|"addon-delegation (api)"| addons
  inference_nodes -->|"addon-lending (gateway)"| addons
  inference_nodes -->|"work-lend (gateway)"| backend
  inference_nodes -->|"desk-lend (gateway)"| backend
  frontend -->|"addon-lending-admin (api)"| addons
  frontend -->|"link-window (api)"| backend
  inference_nodes -->|"link-pair (api)"| backend
  backend -->|"link-join (egress)"| inference_nodes
  inference_nodes -->|"link-back (gateway)"| backend
  inference_nodes -->|"power-lend (gateway)"| host_systemd
  backend -->|"standby-send (egress)"| inference_nodes
  inference_nodes -->|"standby-receive (gateway)"| backend
  frontend -->|"standby-admin (api)"| backend
  workflows -->|"project-lab-cast-llm (api)"| ai_gateway
  test_harness -->|"dev-test-ledger-read (file)"| backend
  frontend -->|"sys-server-mode (subprocess)"| host_systemd
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `ui-browser` | 利用者（ブラウザ・iPhone） | 画面（frontend / React） | api | 画面の操作・表示（PWA・iPhone の殻を含む） | `auth` | `backend/app/main.py` | ログインは auth（パスワード・passkey・TOTP）。アカウントは管理者の 1 つだけ |
| `ui-api-core` | 画面（frontend / React） | backend（FastAPI） | api | 画面の操作と表示データ（Home・Apps・Files・Logs・System・設定・認証・アクセス管理） | `auth` `audit` `path_check` | `backend/app/main.py`<br>`backend/app/auth/router.py`<br>`backend/app/files/router.py`<br>`backend/app/applications/router.py`<br>`backend/app/access/router.py` | 機能の束の単位。endpoint を 1 本ずつは並べない。Files は秘密（~/.claude・~/.codex・~/.keys・~/.config/gh・~/.ssh・data の鍵など）を読み書きとも拒否し、本番の起動設定（systemd の unit・shell の rc・autostart）は書き込みを拒否する（実体解決の後で判定。files/service.py）。data は 0700・DB と鍵は 0600（起動時に是正。security/data_perms.py）。セッションは未使用 30 日で失効。未ログインの /meta は最小限 |
| `ui-api-route-maps` | 画面（frontend / React） | backend（FastAPI） | api | 情報の伝達ルートと機能の一覧（GET /api/v1/route-map・GET /api/v1/feature-map） | `auth` | `backend/app/route_map_api.py`<br>`backend/app/feature_map_api.py` | 両方 settings.manage・読み取り専用。守り・担当・コードの分類だけを返し、動作中の設定や鍵の値を読まない。 |
| `ui-api-models` | 画面（frontend / React） | backend（FastAPI） | api | モデルの導入・起動・停止・切り替え・ライブラリ・リソース（ランタイム共通の目録・取得・停止/再開・ファイル登録の読み取り・設定の形・「載るか」の判断 model_fit＝ランタイムの判定→実測→目安の順を画面と GPU の受け入れの両方で使う、を含む） | `auth` `audit` `path_check` | `backend/app/models_mgmt/router.py`<br>`backend/app/models_mgmt/model_paths.py`<br>`backend/app/models_mgmt/runtime_catalog.py`<br>`backend/app/models_mgmt/model_fit.py`<br>`backend/app/models_mgmt/runtime_settings.py`<br>`backend/app/resources/router.py`<br>`backend/app/jobs/router.py` |  |
| `ui-api-features` | 画面（frontend / React） | backend（FastAPI） | api | 機能（オプション）の導入・更新・設定、Add-on の管理 | `auth` `audit` | `backend/app/features/router.py`<br>`backend/app/addons/router.py` |  |
| `ui-api-chat` | 画面（frontend / React） | AI アシスタント（チャット） | api | チャットの発言・会話・添付・音声入力・ストリーム | `auth` `confidential` | `backend/app/workflows/chat_router.py`<br>`backend/app/workflows/chat_persist.py`<br>`backend/app/workflows/asr.py` | 秘密の会話は confidential_scope で外部（Web 調査・外部モデル）を断つ。確認済みの直接ローカル LLM は手動の鍵なしでも保護資料を検索でき、採用直前に自動で秘密（解除不可）にする。登録・provider・ポートの所有プロセスを security/chat_local.py で照合する。Radiance は管理サービス内の Podman 監視プロセスと、そのコンテナの待受を照合する。未検証の Sly-Radiance や外部を選んでいれば確認可能な同一ホストの Auto 候補だけに切り替え、確定できなければ拒否する。クラウドなどへの転送・再送は行わない。画面上の表示同期とは別。現行の鍵つき OpenCode はサーバー側で拒否する。鍵つき Noesis の全許可資料への参照と隔離 OpenCode は docs/PROTECTED-KNOWLEDGE-ROUTES.md の未有効化の設計を参照 |
| `ui-api-companion` | 画面（frontend / React） | backend（FastAPI） | api | コンパニオン機器の組み付けの番号（6 桁・10 分・1 回）の発行・機器の一覧・取り消し | `auth` `audit` | `backend/app/companion/router.py`<br>`backend/app/companion/service.py` | 鍵（cdk_…）は組み付けの応答で機器へ 1 度だけ返し、DB には sha256 だけ。番号の誤りは 5 回で全体を 10 分止める |
| `companion-usb-provision` | backend（FastAPI） | ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | file | USB でつないだ M5 の機器（ランチャー入り）へ、預かった家の Wi-Fi（名前・パスワード）・AONEXIS の住所・新しい機器の鍵を書き込み、機器から Wi-Fi と目録に届くかを試す | `auth` `audit` `path_check` `approval` `no_secrets` | `backend/app/companion/usb.py`<br>`backend/app/companion/router.py`<br>`backend/app/companion/service.py` | 利用者の依頼（2026-12-06）: 機器ごとの Wi-Fi 設定と番号入れをやめる。Wi-Fi のパスワードは data/companion/usb-wifi.json に security.crypto で暗号化（0600）し、画面へは返さない。操作は管理者だけ（settings.manage・監査 companion.usb.wifi / companion.usb.provision）で、押したときだけ。書く先は /sys で Espressif（303a）と分かった /dev/ttyACM* だけで、別のプログラムが開いている口は触らない。ランチャーが `ver` に答えなければ書かない。書けなければ作った鍵はその場で取り消す。予備（2 つめ）の Wi-Fi（2026-12-09）: prov に任意の ssid2/pass2 を載せる（空の ssid2 は機器の予備を消す・一度も設定していなければキーを送らない）。パスワードは同じく暗号化して返さない。 |
| `ui-api-workflows` | 画面（frontend / React） | Workflow エンジン・Project Lab | api | Workflow・フロー App・Project Lab の編集と実行 | `auth` `audit` | `backend/app/workflows/router.py`<br>`backend/app/flow_app/router.py`<br>`backend/app/project_lab/router.py` |  |
| `ui-api-knowledge` | 画面（frontend / React） | ナレッジ・特許・規格 | api | ナレッジ・特許・規格・メモリの検索と管理 | `auth` `confidential` | `backend/app/knowledge/router.py`<br>`backend/app/knowledge/intake.py`<br>`backend/app/knowledge/policy_sheet.py`<br>`backend/app/knowledge/docview.py`<br>`backend/app/knowledge/docextract.py`<br>`backend/app/knowledge/patent_meta.py`<br>`backend/app/knowledge/reader/core.py`<br>`backend/app/knowledge/reader/graph.py`<br>`backend/app/knowledge/reader/digitize.py`<br>`backend/app/knowledge/reader/tables.py`<br>`backend/app/knowledge/reader/profiles.py`<br>`backend/app/knowledge/reader/register.py`<br>`backend/app/knowledge/upload.py`<br>`backend/app/knowledge/ingest_resume.py`<br>`backend/app/knowledge/reader/refresh.py`<br>`backend/app/knowledge/trash.py`<br>`backend/app/knowledge/reader/blocks.py`<br>`backend/app/knowledge/reader/paper.py`<br>`backend/app/knowledge/reader/book.py`<br>`backend/app/knowledge/reader/classify.py`<br>`backend/app/knowledge/reader/vlm_full.py`<br>`backend/app/patents/router.py`<br>`backend/app/memory/router.py` | 文書ごとに機密区分（confidential 既定）。外部 LLM 向けの横断検索は confidential を返さない。守るデータ（規格・patents の非公開）は会話に結び付けた例外でもクラウドへ返さず、守るコレクションを使う LLM はローカルだけ・書き出しは断る（knowledge/protection.py）。資料を選んで消す（DELETE /knowledge/documents/{ref}・POST /knowledge/documents/delete\|restore・GET /knowledge/trash・knowledge の編集権限・守る資料も同じ・監査は件数と ref だけ）は knowledge/trash.py の 1 本: 消した文書は分野ごとの隠しコレクション __trash_<分野>__（kind=trash。list_collections が返さないので一覧・検索・AI の文脈から外れ、noesis_migrate.candidates も除くので Noesis へは次の同期で取り下げの列に入り、串刺し検索の欄の索引 search_index からも外れる）へ 30 日間移し（置き場ごとの削除も同じ道: DELETE /knowledge/collections/{name}＝中身をごみ箱へ・決まった置き場は置き場を残す・POST /knowledge/collections/{name}/restore・GET /knowledge/collections/{name}/delete-preview・knowledge/collection_groups.py が一覧のカテゴリ）、毎日の掃除（news_loop → trash.tick）が本当に消す（断片・埋め込み・索引・リンク・使う文書の無くなった原本と図の blob）。資料の扱いの判定は knowledge/policy_sheet.py の判定シート 1 部品（決まりの表→Decision。2026-12-02 利用者。新しい種類・入口・道具は表に行を足す）。知識の DB への書き込みは knowledge/intake.py の入口 1 本（規格のライセンス判定・区分・AI 利用・守る資料かの方針は intake の中だけで決め、文書の meta.policy に付ける。後の段と protection.py は方針を読むだけ。規格の登録は knowledge/standards.py → intake。会話の添付・ノード・特許文献・ニュース・公開データ・一括・作り直しも種類（kind）を名乗って intake を通る）。本・PDF・規格（PDF）の取り込み Job は再起動のあと続きから再開する（knowledge/ingest_resume.py。Job 基盤の register_resumable に載せるだけ。端末から送ったファイルは終わる＝成功・失敗・取り消しまで消さず、掃除 upload.sweep も再開に使うものは消さない。再開は同じ原本で取り込み直し、PDF は原本のハッシュの塊ごとの途中結果で続きから）。PDF の読みは knowledge/pdf_ingest.py の 1 系統（チャット添付・Web 調査も同じ）（ページ数では拒まない。塊＝既定 50 ページずつ順に読み、塊ごとに進みを Job に出し、途中結果をディスクへ置いて止まっても済んだ塊から再開する。時間・ページ数は注意を出すだけ）。表の抽出が崩れたもの（1 セルに行が詰まる・列数のばらつき・大半が空・数値の列の崩れ・行頭の表の見出しだけ・スキャンだけのページ。図・グラフの誤検出は除く）は knowledge/pdf_tables.py が画像（200dpi）にして VLM（ゲートウェイの vision.analyze・ローカルだけ・pdf_ingest.vlm_ask の 1 口）で読み直し、元の抽出を残したまま block.vlm に別に持つ（セルがページの文字に出なければ未確認の印）。元の抽出と語がほぼ同じなら元を残し、見出し行の抜け・列数のばらつきは警告を付ける。画像を VLM に渡す範囲（2026-12-04）: ai_use=allowed で守る資料でない文書は従来どおり。ai_use=local_only（買った本・ライセンス不明の論文・機密の特許）は本文を保存してよいときだけ**手元の VLM にだけ**渡す（pdf_tables.vlm_permitted / vlm_permitted_doc が intake の方針だけを読む。行き先の保証は pdf_ingest.vlm_ask の 1 か所＝require_local_target を通らない宛先は断り・要求に local_only=True を付けゲートウェイが手元のノード以外へ振り分けない。クラウド・RunPod・OpenRouter へは出ない）。講座の写しの取り込み道具（simbench/ocw_push の --ocr・2026-12-13）も同じ口で、文字の取れない PDF（画像だけのスライド・スキャン）のページを pdf_ingest.render_page で画像にして vlm_ask に渡し、書き起こした文字を本文にする（TU Delft・MIT OCW は local_only・既定は切・読んだページは手元に覚えて続きから・meta.ocr に印）。購入した規格（ai_use=prohibited）・本文を保存できない文書は全段で渡さない（例外は入口が許可と判定した米国政府の公開文書の規格だけ＝access_gate.is_public_us_gov_standard）。取り込み品質の段（reader/tiers.py・POST pdf-jobs / rebuild / reader/refresh の quality・GET/PUT /knowledge/ingest/quality で既定。文書の meta.reader.quality に記録）: 速い＝機械だけ（VLM なし・崩れた表は警告と画像）・標準（既定）＝今の方式（機械→崩れ・低点数・走査頁だけ VLM）・高品質＝表とグラフの枠を全件、機械と VLM の両方で読んで突き合わせ（core.choose の compare・一致は確定・食い違いは block.versions に両案を auto の版で残し compare に印・グラフの意味づけは 3 回の多数決で点は機械のまま）・最高＝高品質に加えページ全体を vlm_full でも読み、機械が落とした表・グラフを拾い、文字層との欠落率を出す。段を上げた読み直しは reader_refresh の quality。表の読み取りの速さと正確さ（2026-12-04・実測 ~/ControlDeck-評価/2026-12-04-文書専用VLMの実測.md）: ① 並列＝1 冊の中の表の VLM の読みは pdf_tables.refine_pages が同時 N 本（reader/tiers.vlm_concurrency・既定 4・PUT /knowledge/ingest/tuning・環境変数 CONTROL_DECK_PDF_VLM_CONCURRENCY）で先に走らせ、block への取り込みは元の順に 1 件ずつ（順序と対応を崩さない・1 件の失敗は stat.errors と giveup=read_error に残して続ける・全体の中断は先読みの読みも取り消す）。ページの描画は CPU の別プロセス 2（pdf_tables.render_region_async・tiers.render_workers）。② 標準の段の構造の確かめ＝pdf_tables.structure_issues（quality_issues に split_columns・text_mismatch を足す・score_table と _targets が共通で使う）で崩れの印のある表だけ VLM へ回し、崩れていない表は機械のまま（RULES_VERSION=4・STAGE_VERSIONS.tables=4）。③ 表専用の VLM＝ゲートウェイの vision の下位 vision.table（models_mgmt/ai_gateway._table_target。Sly-Radiance に doc_vlm=table で登録した文書専用モデル。MinerU2.5 が既定の想定）。pdf_ingest.vlm_ask(role=table) が先に試し、登録なし・手元の検査を通らない・答えなし・落ちているときは今の vision.analyze へ戻る（道は vlm_ask の 1 本のまま・どちらも require_local_target と local_only=True）。表専用の答えは OTSL（pdf_tables.parse_otsl）。グラフは今の送り先のまま。登録は sly_radiance.save_instance(doc_vlm=table)（POST /models/sly-radiance/instances の doc_vlm・最大 16 系列・util 0.25〜0.90・video:0・SDPA の回避＝sitecustomize を /sitecustom に置き PYTHONPATH で読ませる・--entrypoint /opt/vllm/bin/vllm）。④ GPU を専有する一括モード＝reader/exclusive.hold（pdf-jobs・reader/refresh・rebuild の exclusive=true・settings.manage・エキスパートの選択・既定は使わない）が resource_provider.begin_exclusive の内側で常駐 LLM を降ろし（実行中は切らない）、専有の間は他の LLM 要求を待たせ（enter_request・wait_returned。持ち主の流れだけ EXCLUSIVE_CALLER で通す）、表専用 VLM を util 0.85・同時数 8 で載せ、終わる・中断・最長時間（tiers.exclusive_max_seconds 既定 4 時間・lending_tick の見回り）のどれでも止めて元のモデルを載せ直す。抽出を断念した表・グラフ（どの方法も届かない・VLM を使わない／渡せない・数値化に失敗）は枠の切り抜きを WebP で blob に残し（reader/giveup.py・block.giveup に理由と画像・検索の断片は題名と周りの文と「画像のみ」の印）、読み直して抽出できたら画像は版 v0（image_only）として残り表示と断片が切り替わる。既に取り込まれた PDF は Job knowledge.table_refine（knowledge/table_refine.py・POST/GET /knowledge/tables/refine・settings.manage・冪等・サーバーの中だけで GPU の割り当てが通る）で読み直す。読み取りは共通の「読み取りハーネス」knowledge/reader/ の 1 本（2026-12-02）: 段（原本→文字層／OCR→配置→表→グラフ→図の説明→断片→profile→要約→索引）は同じ形（版・モデル・時間・警告）で文書の meta.reader に残り（reader/core.py の STAGE_VERSIONS）、段の版が上がった文書だけを Job knowledge.reader_refresh（reader/refresh.py・POST/GET /knowledge/reader/refresh・段を指定でき・table_refine はその薄い呼び出し・冪等）が読み直す。種類ごとに違うのは profile（reader/profiles.py の 1 つの表: patent・standard・paper・book・general。項目の取り出し・断片の分け方・要約の指示だけで、扱いの判定は持たない）。表とグラフは方法を複数登録し（reader/core.py の register。表: 配置の取り出し・文字の座標の格子・VLM／グラフ: ベクターの描画命令・画素の追跡・VLM の折れ点）、正解が無くても測れる点数で選ぶ（届いたらそこで止める・VLM は他が届かないときだけ・印の付いた方法は選ばない・題材ごとの成績を data/knowledge/reader-methods.json に貯めて次の試す順にする）。グラフ（reader/graph.py・digitize.py）は文字層の「FIGURE N.」の行と配置の両方で見つけ、VLM は軸・単位・線形か対数か・曲線の名前と色だけを返し（値の点は推し量らせない）、点は目盛りの数字の文字の座標から最小二乗で較正（対数は log）して、ベクターのパスか画素の追跡で数値化する（block.vlm_graph・検索の断片は曲線ごとに点を間引いた表・source=vlm_graph）。VLM に渡せない文書も数値化は手元の CPU だけで続く。図表 1 つ単位の読み直し（reader/blocks.py・POST /knowledge/documents/{ref}/blocks/{id}/reextract・adopt・revert・flag・GET versions・preview・knowledge の編集権限・版は block.versions・採るまで表示と断片は変わらない・その図表の断片だけを入れ替える）。論文（paper）と本（book・EPUB は標準ライブラリだけ）は資料集の種類で入口 reader/register.py が intake の方針へ渡す 1 か所（論文はライセンスが分かれば公開・分からなければ local_only・本は既定で機密・手元の LLM だけ＝intake.KIND_AI_USE_DEFAULT）。文書の構造（文章・表・図・座標）の取り出し・図の WebP 化・軽い部品からの再構成（元のページと並べて見比べる）は knowledge/docextract.py・docview.py（ローカルの CPU だけで外へ出ない・PDF の取り込み intake の後段・ページの画像は保存せず原本から都度描く・表と図の説明は検索の断片になる）。特許の検討項目（会社・氏名・題名・課題・解決手段・効果・請求項の独立／従属・CPC の大分類・要約）は knowledge/patent_meta.py が取り込みの後段で documents.meta へ付ける（公報ページの構造は page・課題などはローカル LLM が llm と出どころを残す・Job knowledge.patent_fields で既存の特許へも後から・冪等）図表・ページの種類の分類（reader/classify.py）は方法の選定の前段: 配置が表と見た罫線がグラフの枠・図の中のものなら表にせず（VLM なし・block.classification と not_table）、グラフの中の数値の表は表も残し、VLM が表として読むときも先に何が写っているか（graph・table・graph_with_table・diagram・photo・text）を返させ、表でなければ表として保存・検索しない。👁️（VLM）ボタンは method=vlm_full（reader/vlm_full.py）で範囲（図表・ページ全体 pgN）を分類してから種類ごとに読み、結果は版として今の読みと並べて採る／戻す（VLM へ渡すかは pdf_tables.vlm_permitted_doc＝入口の方針を読むだけ・画面は GET /knowledge/documents/{ref}/layout の vlm_ok）。端末のファイルを選んで送る入口（2026-12-04）: POST /knowledge/uploads（knowledge の編集権限・multipart・1 MiB ずつ data/knowledge/uploads/<id>/ へ書く・上限は config の knowledge.max_upload_mb 既定 1 GiB で超えたら 413・拡張子と中身〔PDF の頭・EPUB の zip・テキストに NUL なし〕を確かめ・名前は安全化・監査 knowledge.upload）。戻りの upload_id を pdf-jobs・books/pdf-jobs・規格の pdf_upload_id・ingest-jobs・特許文献の path の代わりに渡し、既存の取り込み（intake・判定シートの経路）へそのまま入る。取り込みが済めば一時の写しは消え、残ったものは 24 時間で掃除する。サーバーのパスで入れる道はエキスパートの表示に残す。本（購入した PDF・EPUB。2026-12-04）の入口は POST /knowledge/books/pdf-jobs（knowledge の編集権限・knowledge/books.py が資料集 books〔分野 general・種類 book・機密〕を無ければ作る）の 1 本で、あとは既存の pdf-jobs と同じ Job・塊ごとの再開・reader/register.ingest_file（種類 book → intake の方針 admit(kind=book)＝常に機密・ai_use=local_only・profile book で章ごと）。新しい読み取りの系統は作らない。一覧は GET /knowledge/documents?category=book（library.py・meta.book の題名・著者・出版社・年・章の数）、検索・Deep Research では一般の分野の文書として手元の LLM にだけ渡り（access_gate.is_protected_doc が文書の方針を読む・種類 book の資料集は is_protected_collection も守る側＝LLM を呼ぶ前の関所）、クラウド向けの検索（documents.allowed_for・store.search_all）は返さない。本の著者・出版社・年（2026-12-04）は knowledge/reader/book_front.py の 1 本: 前付け（表紙・扉・奥付・Copyright の先頭数ページ）から、規則（reader/book.py の front_rules。Copyright・DOI・版）→足りない項目だけ手元の LLM（patent_meta.local_completer＝require_local_target・local_only・confidential。クラウドの道は無い・prohibited へは使わない）。入っている値は上書きしない・出どころは meta.book._from。取り込みの直後（register.ingest_file）と、取り込み済みの本へ POST /knowledge/books/front（Job knowledge.book_front・冪等・force）。本の名前は PATCH /knowledge/books/{ref}/title（閲覧と編集の両権限・CSRF）で変更できる。書誌・原本・参照・AI利用方針は保持し、新しい名前を検索に反映。外部通信なし・監査には参照のみ。本の章（2026-12-04）は knowledge/chapters.py（GET /knowledge/documents/{ref}/chapters。目次 meta.book.toc→ページ・本文の文字位置。本文は返さない）で、画面（library/BookChapters.tsx）は章の範囲を既存の原文・訳（GET /documents/{ref}/translation の start・end）・翻訳キュー（POST /knowledge/translate-queue の start・end）・RebuildView（範囲つき）へ渡すだけ（章専用の訳す・読む道は作らない）。取り込みの進み（2026-12-04）: jobs/service.py の set_progress が状態 running と進み（段 stage=text\|layout\|tables\|graphs\|index・ページ page/pages）を最短 10 秒おきに DB へ書き（間の進みは最新の値を 1 回）、画面の JobProgress が段とページを出す（取り込みの出し手は ingest._progress の 1 本）。詳細・一覧の軽さ（2026-12-04）: GET /documents/{ref} は本文の冒頭 20,000 字（text_limit）＋全体の長さ text_chars・図 1 枚ごとの資産は返さず、続きは GET /documents/{ref}/text（範囲・60,000 字まで）、図・表・グラフは offset・limit・page_from・page_to のページ送り（total つき・limit なしは全件）。docview.load_layout(shared=True) は展開済みの layout を LRU 4 冊で持ち（鍵はレイアウト blob の sha256）、書き換える reader/blocks.py は共有しない。読み直し（2026-12-04）: GET /reader/refresh の by_stage（段ごとの古い文書数・VLM の段は表の件数と目安）と refs（1 冊）、POST /reader/refresh の stages・refs。表・グラフを選ばない読み直しは quality=fast（VLM なし）。画面は RefreshStages.tsx の 1 部品（作り直しと本の詳細で共通）。 |
| `news-knowledge-write` | ニュース機能 | ナレッジ・特許・規格 | api | ニュースの記事を知識（news 分野）へ書く・埋め込む（入口は intake の public_source） | `local_only` | `backend/app/news/rag.py`<br>`backend/app/knowledge/intake.py` | 公開データ（区分 public）だけ。埋め込みは手元のモデル。判定は intake → 判定シート |
| `wf-rag-nodes` | Workflow エンジン・Project Lab | ナレッジ・特許・規格 | api | Workflow の rag ノード（build・query）と RAG の検索。守る資料集は LLM の前にローカルだけへ絞る（require_local_for） | `confidential` `local_only` | `backend/app/workflows/rag.py`<br>`backend/app/workflows/nodes.py`<br>`backend/app/knowledge/protection.py` | 検索の資料の出し方は access_gate（documents.allowed_for）。守る資料集の問いは語の広げ（hub_expand）を切る課題は ISSUES に記録 |
| `search-unified` | 画面（frontend / React） | ナレッジ・特許・規格 | api | 資料の串刺し検索 GET /api/v1/search（ニュース・特許・規格・論文・一般＋Noesis の物・出来事。q・types・from/to・publisher・assignee・section・source・sort・fields・claims・page）。Knowledge の「探す」の画面はこの API を使う（2026-12-04 に POST /knowledge/find から替えた。1 件ごとの出どころ origin・守る資料の印・Noesis に問うたかの状態 query.noesis を画面に出す）。続きのページは深さを 30 →（page+1）×per_page（上限 300）に深くして探し直し、more で続きの有無を返す（cumulative＝先頭から返す・drop_superseded＝規格の旧版を除く・related＝書誌の関係を 1 段）。資料の種類の語彙は knowledge/material_kinds の 1 か所（id・表示名・並び・手元の分野か Noesis の ident の形。特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査）で、検索の type・資料の一覧の分類・search_weights（material_kind・INTENT_KINDS）・画面（生成された materialKinds.generated.ts）が同じ表を読む。Noesis の文書は ident で 1 つの種類に決まり（講座＝ocw:・参照コード＝simref:・ベンチマーク＝simbench:。一般には出ない）、講座・参照コード・ベンチマークだけを指すと noesis_kinds=[doc] の道で深く取る（2026-12-13。互換: types=tech は 3 つの短縮・kinds= は絞り込み）。資料の一覧 GET /knowledge/documents は category を複数選べ、Noesis にだけある講座などは knowledge/noesis_catalog（GET /changes?shard= を hub_link.call で裏スレッドが読み 10 分覚える・本文は読まない。一覧と件数は待たず今ある行を返し、応答の remote が ready/loading/unavailable で状態を示す。読めない分野は 60 秒問い直さない）で同じ表に並べる。MCP の knowledge_search も中で同じエンジンを呼ぶ（古い入口 POST /knowledge/find は 2026-12-13 に廃止） | `auth` `audit` `confidential` | `backend/app/knowledge/search_router.py`<br>`backend/app/knowledge/unified_search.py`<br>`backend/app/knowledge/access_gate.py`<br>`backend/app/knowledge/search_index.py`<br>`backend/app/knowledge/router.py`<br>`backend/app/knowledge/search_cli.py`<br>`backend/app/workflows/research_tools.py`<br>`backend/app/workflows/chat_router.py`<br>`backend/app/knowledge/dev_context.py`<br>`backend/app/knowledge/search_weights.py`<br>`backend/app/knowledge/material_kinds.py`<br>`backend/app/knowledge/noesis_catalog.py`<br>`backend/app/knowledge/library.py` | 開発の文脈の内部の道（2026-12-12・S4・docs/PLAN-sim-knowledge.md §8）: knowledge/dev_context.build が依頼の文を同じ unified_search.search へ通し（新しい検索の道は作らない・types は general/paper/book/research・consumer は cloud）、候補を依頼の文との絶対の近さ（既存の reranker rt.rerank_scores と埋め込み context.query_vector）で測り直して、関連する知識と verified のベンチマーク（完了の条件）を選ぶ（検索の順位から作る点 score.final は相対で選ばない）。Noesis の文書の候補は Params.noesis_kinds=[doc] で federated.fetch_doc_candidates（noesis_tools.doc_rows の語ごとの和）から深く取る。物差し ./deck.sh devctx eval。決まった語・分野では発動しない。守りは unified_search に任せ自前の判定を持たない。重み付け（2026-12-13・LLM を呼ばず掛け算だけ）: knowledge/search_weights が、問いの埋め込みを性格 5 つの見本の文と比べ、資料の種類への係数（0.7〜1.5）にして並べ直しの後の final へ掛ける（語の表は持たない・決め手が弱いか埋め込みが無いときは均等）。既定は AI の道（consumer が local・cloud）だけ入、画面（human）は人が分野を選ぶ。性格→種類の対応は INTENT_KINDS の 1 か所。新しさの減衰は物差しで効果が無く入れなかった。外へは何も送らない。呼び出しは 2 か所: AI アシスタント→OpenCode の依頼の前（workflows/chat_persist._dev_context_note・設定 dev_context）と、Nexarch の依頼書の下書き（addons/agent_mcp._with_dev_context。acceptance・background の後ろへ足す）。失敗・遅い・近いものが無いときは空で続ける。呼び出し元（2026-12-11・技術の体系の波 1）: 画面（search_router）・MCP の knowledge_search・Deep Research の情報源 knowledge（research_tools.knowledge_search → unified_search.search。呼び手の区分は caller_tier が接続先から決め、ローカルなら守る資料も出て読んだら秘密のスコープへ・外部なら守る資料は結果に入らない）・CLI ./deck.sh knowledge search（knowledge/search_cli.py。HTTP を経ず同じ関数を直接呼ぶ。既定の consumer は cloud）。新しいルートは作らない。本文の正規化（2026-12-11）: 索引と問いの両方が textproc.normalize・search_index.fold を通り、旧字体は新字体へ寄る（knowledge/kanjivar.py の字の対応表。語の辞書ではない）。OCR の仮名・漢字の間の空白は索引の側で詰める（textproc.compact_cjk）。新しい検索の道は作らず既存を束ねる: 手元の store.search（FTS＋bge-m3）・番号の完全一致 documents.find_by_identifier・欄の索引 search_index（別ファイル data/knowledge/search-index.sqlite3・FTS5 trigram・揺らぎは索引と問いで同じ fold・文書の updated が変われば作り直す）・ニュースの DB の訳 summary_ja・横断 federated（Noesis へ問うかの守り・重複の除き）・reranker（rag._rerank・上位 30 件・使えなければ飛ばす）。種類ごとに引いて RRF・1 ページの 1 種類の上限で偏りを防ぐ。守る資料の出し方は資料の関所 knowledge/access_gate の 1 か所（2026-12-20。規則は access_rules.json の表＝資料の区分 public / protected / patent_idea × 呼び手の区分 human / local / external × 会話の鍵。呼び手の区分は security/caller_tier）: 画面（human）は全部・ローカル（この PC・home_lan）は守る資料も無制限（ai_use=prohibited も。読んだ会話には鍵が付く）・外部のモデルは守る資料を引けない・自分の案件とアイデア（patent_idea）は鍵のある会話のローカルだけ。検索語は検査しない。Noesis へ問うかは用途 noesis_query の表（既定は全部 allow。federated.noesis_allowed）。Noesis の待ちは 0.4 秒まで（超えたら手元だけを先に返し、届いた分は覚えて次の同じ問いに足す）。欄の索引の更新は取り込みの後段（knowledge/intake.write・ニュースの取り込み → search_index.after_write・少し待ってまとめて差分だけ）。検索のときは分野の DB の印を比べるだけ。意味の検索（埋め込み）は 0.35 秒まで待ち、間に合わなければ語の結果を先に返して埋め込みは覚える。上位の文書から書誌の関係を 1 段だけ足せる（related。特許の「公報」・Flow の「資料」が使う）。訳した英語の語は欄の索引・手元の FTS・ニュースの索引（terms_en・重み 0.7）にも引く（日→英の橋・2026-12-03 評価）。題名が問いと同じ候補（名指しの物・製品名）は 1 位ぶん加点する（NAME_BOOST・完全一致だけ。2026-12-03 段 2 評価で物の MRR 0.14→0.90）。会話の置き場（chat-<会話ID>・kind=conversation）は横断検索・一般の分野の検索へ出さない（include_conversations も無効。今の会話の添付だけ bound で引ける）。会話の答え・検索の資料・Deep のレポートは会話コレクションへ自動登録しない（2026-12-05・添付だけ。Deep・調べた答えは「調査」へ）。溜まった自動の物は deck.sh knowledge-chat-autosave（dry-run 既定・--apply でごみ箱）。問いの語で種類の重みを変える。外部（consumer=cloud＝MCP・Nexarch のリーダー）は access_gate（documents.allowed_for はその窓口）で守る資料・機密を外す。鍵つき AI 会話で Noesis の全許可資料を横断できるという意味ではない。鍵つき会話向け経路は docs/PROTECTED-KNOWLEDGE-ROUTES.md に別記し、一般検索と共用しない。監査 knowledge.search は語でなく長さだけ。結果は短く覚える（60 秒・DB が変われば無効） |
| `knowledge-access-categories` | 画面（frontend / React） | ナレッジ・特許・規格 | api | 資料の区分の表（設定の守りと費用›資料の区分）。GET・PUT・DELETE /api/v1/knowledge/access-rules（settings.manage）。資料のカテゴリ（分野・種類・資料集・公開の区分・AI 利用・守る資料か・自分の案件か）→区分（public / protected / patent_idea / license_prohibited）の行の表 access_rules.json の categories を、管理者が画面で読み・変える。当てはめ（classify）は資料の関所 access_gate の 1 か所だけが行い、画面・API は表を読み書きするだけ（route-verify の knowledge-gate:categories が、関所の外が表を読む・当てはめることを不合格にする）。保存は検査に通らなければ 422、AI 利用不可（license_prohibited）を緩める変更は理由つきの確認が無いと 409、通れば上書き data/knowledge/access_rules.json へ書いて再起動なしで効き、監査 knowledge.access_rules.change に変わった項目だけ残す（DELETE は上書きを消して既定へ・knowledge.access_rules.reset）。行ごとの詳細設定: 区分は取得の処理（presets）と保護の方針（rules・purposes）の雛形で、行の processing・protection が項目ごとに上書きする。使い道（本文の保存・全文検索・埋め込み・手元の VLM・Noesis への同期の範囲・LLM・書き出し）は access_gate.use_for の 1 か所が行の設定から決める（policy_sheet に使い道の表は無い）。緩める上書きは確認（409）。資料集の単位の関所（is_protected_collection）も同じ表で決める。件数は事実の組ごとの GROUP BY で数える（文書を 1 件ずつ読まない） | `auth` `audit` | `backend/app/knowledge/router.py`<br>`backend/app/knowledge/access_gate.py` | 既定の行（上から当て、最初に当たった行が勝つ）: ai_use=prohibited→license_prohibited／自分の案件の印→patent_idea／守る資料→protected／それ以外→public。判定の本体は PROTECTED-KNOWLEDGE-ROUTES.md |
| `ui-api-news` | 画面（frontend / React） | ニュース機能 | api | ニュースの閲覧・ソース管理・ハブの設定 | `auth` | `backend/app/news/router.py` |  |
| `ui-api-translate` | 画面（frontend / React） | ニュース機能 | api | 英語の文の「訳す」（見出し・まとめの英語の見出し・記事の板）と、資料の本文・要約・請求項の「訳す」「要約する」（章・ページ・選んだ範囲。できた塊から順に返す） | `auth` `confidential` `local_only` `audit` | `backend/app/news/translate.py`<br>`backend/app/knowledge/doc_translate.py`<br>`backend/app/knowledge/translate_queue.py`<br>`backend/app/knowledge/translate_router.py`<br>`backend/app/knowledge/router.py` | 新しい訳の道は作らない。ニュースは ①訳の覚え（news_translations）②Noesis に訳があればそれ（noesis_read と同じ GET /items/{id}?lang=ja の title_ja・summary_ja）③無ければ既存の読み手と同じ手元の LLM（news/reader.py の訳・llm-news-cpu）で訳して覚える。資料は手元の LLM だけ（ゲートウェイ→手元のモデル。クラウドへは出さない）。扱いは判定シート（meta.policy の local_llm・ai_use）を読むだけで、守る資料も手元なら可。結果は文書の meta（translations_ja・summaries_ja）に出どころ（モデル・日時）つきで覚える。全文の訳（2026-12-04）は翻訳キュー（knowledge/translate_queue.py・API は translate_router.py の /knowledge/translate-queue）: 塊ごとに doc_translate の同じ訳し方・覚え方で順に訳し、台帳（data/knowledge/translate-queue.json）に状態（待ち・実行中・一時停止・一時待避・停止・完了・失敗）・優先度・順番を持つ。再起動のあと実行中だった物は自動で続きから。対話が手元の LLM を使っている間（models_mgmt/live_stats の数。自分の要求は差し引く）は塊の切れ目で待避し、終わって設定の秒数（既定 60）空いたら戻る。購入した規格など AI に入力できない資料（判定シートの local_llm=false）は入れる前に日本語の理由で断り（422）実行の直前にも見直す。クラウドへ出す経路は無い。再翻訳は前の訳を prev に 1 世代残す |
| `ui-api-monitor` | 画面（frontend / React） | backend（FastAPI） | api | 監視・ファン・GPU・電源・診断・アラート | `auth` `audit` | `backend/app/monitoring/router.py`<br>`backend/app/power/router.py`<br>`backend/app/diagnostics/router.py`<br>`backend/app/alerts/router.py` |  |
| `ui-api-opencode` | 画面（frontend / React） | OpenCode（serve・実行） | api | OpenCode 画面（TUI・会話・作業場・関門・取り込み） | `auth` `audit` `path_check` | `backend/app/integrations/opencode/router.py` |  |
| `ui-api-keys` | 画面（frontend / React） | 鍵の保存（暗号化・0600） | api | 外部サービスの鍵の設定（設定済みか・末尾 4 文字しか返さない） | `auth` `no_secrets` `audit` | `backend/app/settings_keys.py` |  |
| `ui-terminal-ws` | 画面（frontend / React） | Terminal（tmux・PTY） | api | Terminal の入出力（WebSocket・スクロール履歴・添付） | `auth` `audit` | `backend/app/terminals/router.py`<br>`backend/app/terminals/stream.py` |  |
| `project-lab-cast-addons` | Workflow エンジン・Project Lab | Add-on（外部アプリ） | api | Project Lab「声と立ち絵」: 人物の声（SonicForge sonic.voice.cast・声の削除・全台詞の作り直し（sonic.voice.cast synth を 20 行ずつ・ASR の関門）・保管した見本の音からの登録し直し sonic.voice.create clone。要確認の行を人が聞いて「これでよい」にする accept は Add-on を呼ばず報告 lines-report.json だけを書き換える。見本は読み取り grant で渡す。全員の台詞のまとめての操作は人ごとに同じ列へ積み、今の音の ASR 評価は sonic.transcribe・取り込んだ声（版 0）は sonic.voice.list で名前から探すだけで声は作り直さない）と立ち絵（MediaForge media.generate。今の絵は読み取り grant で渡す）を頼み、生成物を受け取ってプロジェクトの .controldeck/cast/ へ保存する | `auth` `audit` `path_check` | `backend/app/project_lab/cast_exec.py`<br>`backend/app/project_lab/cast_flow.py`<br>`backend/app/project_lab/cast_router.py`<br>`backend/app/project_lab/cast_store.py`<br>`backend/app/project_lab/cast_presets.py`<br>`backend/app/project_lab/cast_bulk.py`<br>`backend/app/addons/execution.py` | 作業列は 1 本（GPU は 1 枚・声と画像を同時に回さない）。権限は project_lab.run と workflows.run。保存先はプロジェクトの中だけ（realpath 検査）。ゲームの素材へは書かない。出力の取り出しは execution.fetch_asset（登録済み runtime の origin だけ。ほかの機械で作った物は、受け取った写しから） |
| `addon-inbox` | Add-on（外部アプリ） | backend（FastAPI） | file | ほかの機械の Add-on が作った成果物を、この機械の受け取り箱へ写す。置き先は設定（頼んだ場所に合わせる・一時フォルダ・Project Lab のプロジェクトの assets） | `local_only` `path_check` | `backend/app/addons/inbox.py`<br>`backend/app/platforms/base.py`<br>`backend/app/platforms/macos.py`<br>`backend/app/platforms/linux.py`<br>`backend/app/project_lab/service.py` | 通信はしない（中身は呼ぶ側が渡す応答から読む）。.part へ書いて、切れたら続きから、大きさと SHA-256 が合ってから本当の名前にする。一時フォルダは data/addon-inbox/files か、設定で選んだ外付けの AONEXIS/received。外付けは使う前に毎回書けるかを短く確かめ、抜けた・固まった・足りないときは内蔵へ切り替える。守る資料の物は、外付けにも Project Lab にも自動では置かない。掃除（日数・大きさ。既定 14 日・20 GB）は、自分の記録（data/addon-inbox/records。0600）にある一時フォルダの物だけを消す |
| `ui-addon-inbox` | 画面（frontend / React） | backend（FastAPI） | api | 受け取った成果物の一覧・中身（Range つき）・残す・Project Lab へ移す・消す・置き場の設定（/api/v1/addon-inbox） | `auth` `audit` | `backend/app/addons/inbox_router.py`<br>`backend/app/addons/inbox.py` | 自分の物だけ（管理者は全部）。画面の中で開くのは画像・音・動画だけで、HTML や SVG などは添付にする。見るのは files.view、残すと移すは files.edit（移すは project_lab.view も）、消すは files.delete、設定は settings.manage |
| `addon-borrow` | Add-on（外部アプリ） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | ほかの機械（登録したノード）の AONEXIS が貸す Add-on を、この機械の Add-on と同じ入口（会話・Workflow・Project Lab・MCP）から使う。頼みと資料を送り、様子を待ち、できた物を受け取る（約束は docs/addon-lending.md） | `approval` `audit` `local_only` `confidential` `content_fingerprint` `ssrf_guard` `no_secrets` `path_check` | `backend/app/addons/remote.py`<br>`backend/app/addons/remote_run.py`<br>`backend/app/addons/execution.py`<br>`backend/app/addons/borrow_api.py`<br>`backend/app/addons/registry.py`<br>`backend/app/addon_runtime/grants.py`<br>`backend/app/models_mgmt/nodes.py`<br>`backend/app/models_mgmt/node_wake.py` | 宛先は {ノードの base_url}/lend/… だけで、通信は nodes.http_client（出口の検査と証明書のピン留め）。相手の人が番号を見くらべて許可し、借りる側も settings.manage の人が選んだ物だけが動く。秘密の値は暗号化して data/addon-borrow.json（0600）。守る資料と、入力の中のファイル（grant）を送るのは手元の機械（nodes.is_hand）だけ。手元でない機械へは、本文も指紋と照らしてから送る。grant の持ち主・期限・Add-on の確かめは grants.load のまま。寝ていれば使うときだけ起こす（様子の確認では起こさない）。書き出した物は途中の名前 → SHA-256 → 上書きせずに頼んだフォルダへ、Add-on 自身の asset は受け取り箱〔addon-inbox〕へ。許可が無い・起きない・使用中は理由を出して失敗し、この機械の Add-on へ黙って切り替えない |
| `ui-addon-borrow` | 画面（frontend / React） | backend（FastAPI） | api | ほかの機械を使う設定（許可を頼む・6 桁の番号・取り消されたら頼み直す・Add-on を動かす機械を選ぶ・この機械へ戻す）と、借り物の画面の代わりの案内（/api/v1/addon-borrow） | `auth` `audit` `no_secrets` | `backend/app/addons/borrow_api.py`<br>`backend/app/addons/remote.py` | settings.manage だけ（案内の GET /addons/{id} はログインした人）。秘密の値は返さない。案内の住所は、AONEXIS をじかに登録したノードの住所からだけ作り、分からなければ出さない |
| `work-run` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | コマンド（試験・確認・頼まれた実行）を、この機械と、登録したノードの AONEXIS（コマンドを任せる許可のある物）へ配る。作業場所の姿を束で 1 回送り、枠の空いた機械が次の仕事を取り、記録・差分・できた物を受け取る（約束は docs/distributed-work.md） | `approval` `local_only` `confidential` `ssrf_guard` `no_secrets` `path_check` | `backend/app/work/run.py`<br>`backend/app/work/remote.py`<br>`backend/app/work/source.py`<br>`backend/app/work/uses.py`<br>`backend/app/project_lab/far_runs.py`<br>`backend/app/placement/choose.py`<br>`backend/app/placement/machines.py`<br>`backend/app/placement/pick.py`<br>`backend/app/addons/remote.py`<br>`backend/app/addons/remote_run.py`<br>`backend/app/commander/team_bundle.py`<br>`backend/app/models_mgmt/nodes.py` | 宛先は {ノードの base_url}/lend/… だけで、通信は addons/remote.Link（nodes.http_client の出口の検査と証明書のピン留め）。鍵らしいファイル・守る資料が入った作業場所は送らず、この機械だけで動かす。守る資料の仕事は手元の機械（nodes.is_hand）だけ。寝ている機械は、使うと決まってから起こす。返ってきた物は、名前・大きさ・SHA-256 を確かめて data/work/runs へ置く（作業場所へは書かない）。機械が落ちたときだけ、別の機械で 1 回やり直す |
| `desk-copy` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | 機械の間の写し: 登録したノードの AONEXIS（ファイルを使う許可のある物）と、ファイル・フォルダを写し合う。会話の添付と道具 machine_files も、同じ道で相手のファイルを読む（約束は docs/one-desk.md） | `auth` `approval` `audit` `confidential` `ssrf_guard` `no_secrets` `path_check` | `backend/app/addons/desk_copy.py`<br>`backend/app/files/tree.py`<br>`backend/app/addons/remote.py`<br>`backend/app/addons/remote_run.py`<br>`backend/app/models_mgmt/nodes.py` | 宛先は {ノードの base_url}/lend/desk/… と /lend/uploads だけで、通信は addons/remote.Link（nodes.http_client の出口の検査と証明書のピン留め）。手元のファイルを送るのは手元の機械（nodes.is_hand）だけ。読む側・書く側とも Files の置き場の決まりを通し、守る資料（ナレッジの置き場）・リンク・特別なファイルは写さない。届いた物は信じず、名前・数・大きさ・空き・SHA-256 を確かめ、下の名前で広げてから、上書きせずに本当の名前にする。相手へは書き足すだけで、消さない・上書きしない。寝ている機械は起こさず、理由を返す |
| `desk-copy-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | backend（FastAPI） | gateway | 機械の間の写しの相手の側: 許可した別の AONEXIS が、この機械のファイル・フォルダを読み、探し、送った物を置く（/llm/v1/lend/desk/tree・look） | `auth` `approval` `audit` `path_check` `no_secrets` `confidential` | `backend/app/addons/desk_tree.py`<br>`backend/app/addons/desk.py`<br>`backend/app/files/tree.py`<br>`backend/app/addons/lending.py` | 鍵と秘密の値は Add-on を貸す口と同じ。そのうえで、管理者が「ファイルを使わせる」（desk。既定は切）を選んだ相手だけ。送る物は 4 MiB ごとに SHA-256 を付け、許可を取り消すとその場で切れる。版が違う相手とは写さない。受け取る物は、預かり（data/addon-lending。0700）で全体の SHA-256 が合ってから広げる。広げかけと預かりは、やめたとき・失敗・再起動・期限で消す。監査は desk.tree.read・desk.tree.write |
| `ui-desk-copy` | 画面（frontend / React） | backend（FastAPI） | api | 機械の間の写しを始める（/api/v1/at/transfers。Files と Project Lab の「写す」）と、ほかの機械のファイルを会話に添える（/api/v1/chat/conversations/{id}/attachments/from-machine） | `auth` `audit` `path_check` | `backend/app/addons/at.py`<br>`backend/app/addons/desk_copy.py`<br>`backend/app/workflows/chat_attachments.py` | settings.manage だけ。進み具合と取り消しは Job（files.machine_copy）。添付は data/tmp の一時の場所へ取ってから、ふつうの添付と同じ検査を通し、一時の場所はすぐ消す |
| `desk-far` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | ほかの機械のファイル・プロジェクト・会話・端末を、手元の画面で使う: /api/v1/at/<機械>/<相手の道> を、相手の画面の API へ渡し、答えを流す（WebSocket も。約束は docs/one-desk.md） | `auth` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/addons/at.py`<br>`backend/app/addons/desk.py`<br>`backend/app/addons/remote.py`<br>`backend/app/http_body.py`<br>`backend/app/models_mgmt/nodes.py`<br>`backend/app/project_lab/webview.py` | 手元で使えるのは settings.manage だけ。宛先は {ノードの base_url}/lend/desk/… だけで、通信は addons/remote.Link（nodes.http_client の出口の検査と証明書のピン留め）。手元の Cookie・鍵は送らない。監査は相手の側に残る。相手の答えは信じない: 見出しは許した物だけを組み直し、HTML・SVG・分からない種類は sandbox（304 でも外れない）、転送は GET・HEAD で同じ機械の口の下だけ、溜めて読む物は 8 MiB まで。下見（/at/…/project-lab/preview・/project-view）は Cookie 無しで来るので、この機械が管理者に渡した期限つきの鍵だけを通す。寝ている機械は起こさず、理由を返す。版が違う機械とは使わない |
| `ui-placement` | 画面（frontend / React） | backend（FastAPI） | api | 仕事の配り方（種類ごとに、自動か手で決めた機械か・1 台か並べてか・起こしてよいか）と、機械の姿・使えない理由・いま頼んだらどこへ行くか（/api/v1/placement） | `auth` `audit` `no_secrets` | `backend/app/placement/router.py`<br>`backend/app/placement/store.py`<br>`backend/app/placement/pick.py`<br>`backend/app/placement/teams.py` | 見るのは workflows.run、変えるのは settings.manage。Add-on・LLM・Nexarch のチームは、それぞれの今の設定が正本で、ここは読み書きを渡すだけ。様子を見るだけでは、寝ている機械を起こさない |
| `addon-delegation` | Add-on（外部アプリ） | Add-on（外部アプリ） | api | Add-on が別の Add-on の機能を、実行中の Host Job の中から呼ぶ（委譲。最初の使い手は TaleForge→SonicForge の声と音声の生成）。入力・出力の本文は Host を通るだけで記録しない。ファイルは呼ぶ側の grant を相手向けの短命な写し（10 分）にして渡す | `auth` `approval` `audit` `local_only` | `backend/app/addon_runtime/delegate.py`<br>`backend/app/addons/execution.py`<br>`backend/app/addons/registry.py`<br>`backend/app/addons/schema.py`<br>`backend/app/addon_runtime/grants.py`<br>`backend/app/addon_runtime/files.py` | POST /addon-runtime/{caller}/delegate/{target}/{kind}/{contribution}。呼べるのは、呼ぶ側の manifest の delegations に宣言があり、管理者が許可し（approved_delegations）、相手が有効で、Job の持ち主の利用者にその機能の権限があるときだけ。主体は Job の持ち主の利用者。呼ぶ側の Job（実行中・同じ Add-on・持ち主が有効）が要る。委譲は 1 段だけ（資格と Job の delegated_by の印。更新・Job 作成でも引き継ぐ）。分あたり 30 回。local_only の Job（または呼び出しの宣言）は X-Control-Deck-Local-Only と資格の印で相手へ渡り、相手の作る Job・AI の要求でも手元の LLM だけになる（外せない）。監査は addon.delegate（呼ぶ側）と addon.delegated_in（相手）に残す。成果物の受け取り: GET /addon-runtime/{caller}/delegate/{target}/assets/{asset_id}/content?job_id=（同じ Job の委譲の結果に現れた asset だけ。Host が execution.ASSET_CONTENT_PATHS の口から取って返す。64 MiB まで。監査 addon.delegate.asset）。Job に閉じた入力の預かり: PUT /addon-runtime/{caller}/jobs/{job_id}/staged（Job の資格 job:<id> を持つ本人だけ。音声 wav/flac/mp3/m4a/ogg/webm・50 MB・1 Job 4 件・合計 512 MB。先頭バイトで種類を確かめる）は read grant（30 分か Job の終わり）を返す。委譲の grant_ids に入れると相手向けの写し（同じ Job だけ・10 分）になり、入力の中の元の id は写しの id へ置き換わる。相手は既存の GET /addon-runtime/{target}/grants/{id}/content で読む。別の Job・別の Add-on・Job の終了後は読めず、実体は終了・期限・起動時の掃除で消える。監査は addon.runtime.staged.put/delegate/delete/purge（中身なし） |
| `addon-lending` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | Add-on（外部アプリ） | gateway | Add-on をほかの機械へ貸す: 許可した別の AONEXIS が、この機械の Add-on の目録・schema を読み、資料を小分けで送り、実行を頼み、様子と成果物を受け取る（/llm/v1/lend/…。約束は docs/addon-lending.md） | `auth` `approval` `audit` `path_check` `no_secrets` `local_only` | `backend/app/addons/lending_router.py`<br>`backend/app/addons/lending.py`<br>`backend/app/addons/execution.py`<br>`backend/app/addon_runtime/grants.py`<br>`backend/app/models_mgmt/gateway.py` | ゲートウェイの鍵に加えて、許可のときに渡した秘密の値（見出し X-Control-Deck-Lend。ハッシュだけ保存・compare_digest）が要る。使えるのは管理者が貸すと決めた Add-on だけで、許可した管理者のいまの権限で動く（無効になれば止まる）。実行は host の Job（addon.lent.<addon>.<contribution>）の中から execution.invoke を呼ぶ。host path の拒否・schema の検査は手元の実行と同じ。頼みの中の grant と Job の id は、この機械で作った物に置き換える。渡された資料と渡す箱は data/addon-lending（0700）の中だけ。名前は path に使わない。取れるのは自分の貸し出しの書き出しと、答えに出てきた asset だけ。受け取りの知らせか 3 日で消す。守る資料の印（X-Control-Deck-Confidential・local_only）は Add-on まで渡す。監査は addon.lend.*（中身は残さない） |
| `work-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | backend（FastAPI） | gateway | ほかの機械からコマンドの実行を任される: 許可した別の AONEXIS が、作業場所の姿を束で送り、仕事を頼み、様子・記録・差分・できた物を受け取る（/llm/v1/lend/work…。約束は docs/distributed-work.md） | `auth` `approval` `audit` `path_check` `no_secrets` | `backend/app/work/lent_router.py`<br>`backend/app/work/lent.py`<br>`backend/app/addons/lending.py`<br>`backend/app/commander/team_bundle.py`<br>`backend/app/placement/machines.py` | 鍵と秘密の値は Add-on を貸す口と同じ。そのうえで、管理者が「コマンドの実行」（work。既定は切）を選んだ相手だけ。束は確かめてから、相手・プロジェクトごとの控え（data/work/lent。0700）へ入れる。同時に動かす数は、この機械が自分の空きから決める。結果は受け取りの知らせか 3 日、作業場所は使われなくなって 7 日で消す。許可を切ると、動いている仕事を止め、控えも消す。監査は work.lend.run（コマンドと出力は残さない） |
| `desk-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | backend（FastAPI） | gateway | ほかの機械の画面から、この機械のファイル・プロジェクト・会話・端末を使われる: 許可した別の AONEXIS が、この機械の画面の API を、書いてある道だけそのまま呼ぶ（/llm/v1/lend/desk…。約束は docs/one-desk.md） | `auth` `approval` `audit` `path_check` `no_secrets` `confidential` | `backend/app/addons/desk.py`<br>`backend/app/addons/desk_started.py`<br>`backend/app/addons/lending.py`<br>`backend/app/addons/lending_router.py`<br>`backend/app/security/deps.py` | 鍵と秘密の値は Add-on を貸す口と同じ。そのうえで、管理者が「画面をそのまま使わせる」（desk。既定は切）を選んだ相手だけ。通す道は desk.ROUTES の表が全部で、設定・利用者・鍵・機械・貸し出し・控え・電源・更新・監査・モデルは入れない。同じプロセスのアプリを、許可した管理者として呼ぶ。だれとして動くかは scope の印だけで渡し、外からの要求では作れない。ファイルの置き場と見せない場所は、この機械の Files の決まりのまま。鍵つきの会話・守る資料のチームは、一覧から除き、id で呼ばれても断る。変更と端末の開始は、借り手の名前つきで監査（desk.change・desk.terminal）に残す。変更は、本文が届き終わってから許可を確かめ直して渡す。取り消すと、流れている答えと WebSocket を切り、相手が始めた端末・実行・仕事も止める（監査 desk.stop）。使っている間と、その後 10 分は、自動で眠らない |
| `addon-lending-admin` | 画面（frontend / React） | Add-on（外部アプリ） | api | ほかの機械へ Add-on を貸す許可（Settings の「別の機械」→「ほかの機械へ貸す」）。頼みの 6 桁の番号を見くらべ、貸す Add-on と、別に選ぶ「Nexarch のチーム」（teams。既定は切。docs/remote-teams.md）・「コマンドの実行」（work。既定は切。docs/distributed-work.md）・「画面をそのまま使わせる」（desk。既定は切。docs/one-desk.md）・「電源」（power。既定は切。docs/connect-machines.md）を許可・変更・取り消す | `auth` `approval` `audit` `no_secrets` | `backend/app/addons/lending_router.py`<br>`backend/app/addons/lending.py` | settings.manage だけ。待ちは 10 分・5 件まで。秘密の値は返さない。取り消すと、動いている貸し出しを止め、預かった資料と渡す箱も消す。チーム・コマンド・画面の許可が無くなると lending.on_revoke に登録した片づけを呼ぶ |
| `link-window` | 画面（frontend / React） | backend（FastAPI） | api | ほかの AONEXIS につながせる（Settings の「別の機械」）: 使わせる物を選んで 6 桁の番号を 10 分だけ出す・やめる・つながったかを見る（/api/v1/link/window。約束は docs/connect-machines.md） | `auth` `approval` `audit` `no_secrets` | `backend/app/link/router.py`<br>`backend/app/link/offer.py`<br>`backend/app/addons/lending.py` | settings.manage だけ。番号を返すのは、出した本人にだけ。窓はメモリに 1 つで、1 回きり・10 分・間違い 5 回で閉じる。番号は監査・ログに残さない |
| `link-pair` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | backend（FastAPI） | api | ほかの AONEXIS が、画面に出た 6 桁でつなぐ（鍵なしで受けるのは GET /api/v1/link/info と POST /api/v1/link/pair だけ）。渡すのは、その相手だけのゲートウェイの鍵・貸し借りの許可・起こすのに要る値 | `approval` `audit` `no_secrets` `loopback` | `backend/app/link/router.py`<br>`backend/app/link/offer.py`<br>`backend/app/addons/lending.py`<br>`backend/app/security/permits.py`<br>`backend/app/security/localhost.py`<br>`backend/app/security/rate_limit.py`<br>`backend/app/power/lent.py` | 受けるのは、この機械の中・Tailscale の住所・https だけ（平文の LAN は理由つきで断る。住所は kernel が教える物で見て、中継の見出しは信じない）。相手の住所ごとに 1 分 10 回まで。窓が閉じている間に分かるのは、名前・OS・版と、閉じていることだけ。鍵と秘密の値は保存せず、ハッシュだけを持つ（compare_digest）。許可は 2 分の仮の物で、相手が登録を終えて（PUT /llm/v1/lend/borrowers/me）初めて本物になる。許可を取り消せば鍵も使えない |
| `link-join` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | ほかの AONEXIS へ 6 桁でつなぐ: Tailscale の相手（8765 と、https の名前）と手で足した宛先で探し（GET /link/info）、番号を送って（POST /link/pair）、機械の登録・貸し借りの許可・起こし方までを 1 回で入れる（画面の「機械を追加」） | `auth` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/link/join.py`<br>`backend/app/models_mgmt/node_pair.py`<br>`backend/app/models_mgmt/nodes.py`<br>`backend/app/models_mgmt/nodes_api.py`<br>`backend/app/addons/remote.py` | settings.manage で、自分の機械として扱う同意（trust_ack）が要る。宛先は、選んだ 1 つの住所だけを登録に持たせ（nodes.link_addresses。Tailscale と https だけ）、通信はその住所と番号のほかへ出さない（egress.only_policy）。設定 egress.lan_allowed_hosts は使わず、広げない。平文の LAN へは番号を送る前に断る。鍵と秘密の値は暗号化して保存し、応答・ログ・監査へ出さない。途中で失敗したら、登録と許可を元へ戻し、相手にもやめると伝える（DELETE /llm/v1/lend/borrowers/me） |
| `link-back` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | backend（FastAPI） | gateway | 6 桁でつないだ相手が、自分の機械もこちらから使ってよいと言う（POST /llm/v1/lend/back）。いまつないだ機械だと確かめて、自分の機械として登録する（両方向。docs/connect-machines.md） | `auth` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/link/router.py`<br>`backend/app/link/back.py`<br>`backend/app/link/join.py`<br>`backend/app/link/offer.py`<br>`backend/app/models_mgmt/nodes.py` | 鍵と秘密の値は Add-on を貸す口と同じ。番号を使った相手から、2 分の間に 1 回だけ。見に行く候補は 3 つまでで、Tailscale の住所だけ（名前は引かない）。GET /link/info の instance が合わなければ、鍵を送らず、理由も分けて言わない |
| `power-lend` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | systemd・Podman・ホストの CLI | gateway | つないだ司令塔に、この機械を眠らせる・電源を切るのを任せる（POST /llm/v1/lend/power） | `auth` `approval` `audit` | `backend/app/link/router.py`<br>`backend/app/power/lent.py`<br>`backend/app/addons/lending.py`<br>`backend/app/models_mgmt/node_status.py` | 鍵と秘密の値は Add-on を貸す口と同じ。そのうえで、管理者が「電源」（power。既定は切）を選んだ相手だけ。だれかが使っている間（node_status.in_use）と、OS がこの AONEXIS に許していない操作は断る。sudo は使わず、権限も広げない。押し切る指定は無い |
| `standby-send` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | 控え（ミラー）へ写す・表に戻す: 司令塔が、会話・知識・Workflow・Project Lab の写しを控えの AONEXIS へ送り、戻すときは中身を取りに行く（{ノードの base_url}/lend/standby/…。約束は docs/design-standby.md） | `approval` `audit` `ssrf_guard` `no_secrets` `path_check` | `backend/app/standby/link.py`<br>`backend/app/standby/snapshot.py`<br>`backend/app/standby/manifest.py`<br>`backend/app/standby/swap.py`<br>`backend/app/standby/restart.py`<br>`backend/app/addons/remote.py`<br>`backend/app/models_mgmt/nodes.py` | 向きはいつも司令塔から。相手の人が 6 桁の番号を見くらべて許可した 1 台だけへ、手元の機械（nodes.is_hand）で、暗号化した道（証明書のピン留め・VPN・この機械の中）のときだけ送る。写す物の一覧は standby/manifest.py の 1 か所で、Add-on の記録・つないだ機械・許可は写さない。復号の鍵は写しと別に 1 回だけ送り、ログ・監査・画面に出さない。DB は一貫した写しを作り、1 MiB ずつの SHA-256 で変わった塊だけを 4 MiB ずつ送る。版が違う間は写さない。控えを決めていなければ何も動かない |
| `standby-receive` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | backend（FastAPI） | gateway | 控え（ミラー）の側: 許可した司令塔から写しを受け取り、2 世代を data/standby に置く。戻すときは書き込みを止めて中身を渡す（/llm/v1/lend/standby/…） | `auth` `approval` `audit` `path_check` `no_secrets` | `backend/app/standby/router.py`<br>`backend/app/standby/peer.py`<br>`backend/app/standby/incoming.py`<br>`backend/app/standby/snapshot.py`<br>`backend/app/standby/role.py`<br>`backend/app/security/permits.py`<br>`backend/app/models_mgmt/gateway.py` | ゲートウェイの鍵に加えて、許可のときに渡した秘密の値（見出し X-Control-Deck-Standby。ハッシュだけ保存・compare_digest）が要る。許可した管理者が無効になれば止まる。届いた道は写す物の一覧に当たる物だけで、外へ出る道は断る。全部の SHA-256 と quick_check が合うまで「使える写し」にしない。受け取った鍵は data/standby/peer.key（0600）に置き、交代まで使わない。書き込みを止めた回の印が途中で切れていたら、表を渡さない |
| `standby-admin` | 画面（frontend / React） | backend（FastAPI） | api | 控えと交代の設定（Settings の「別の機械」→「控えと交代」）。控えを決める・許可する・写す時の決まり・いま写す・こちらを表にする・表に戻す・取り残された会話の取り込み・退けたデータの削除（/api/v1/standby） | `auth` `approval` `audit` `no_secrets` | `backend/app/standby/router.py`<br>`backend/app/standby/peer.py`<br>`backend/app/standby/link.py`<br>`backend/app/standby/leftover.py`<br>`backend/app/standby/swap.py`<br>`backend/app/standby/restart.py` | settings.manage だけ（画面の上の知らせ /standby/banner はログインした人）。交代は人が押す。入れ替えは次の起動の最初に行い、どこで止まっても元のままか全部かの 1 つに決まる。元のデータは人が消すまで残す。取り込みは自分の会話だけで、上書きしない |
| `project-lab-cast-llm` | Workflow エンジン・Project Lab | Add-on 用 AI ゲートウェイ（ローカル専用） | api | Project Lab「声と立ち絵」: 声の説明文・立ち絵の指示文（手元の LLM）と、選んだ立ち絵＋設定から声の説明文（手元の VLM）を作る | `local_only` `loopback` `audit` | `backend/app/project_lab/cast_exec.py`<br>`backend/app/project_lab/cast_flow.py` | text.generate は ai_gateway.resolve_ai_target → require_local_target → ai._complete_with_host_admission（local_only=True）。VLM は knowledge/pdf_ingest.vlm_ask の 1 口。クラウド・Claude へは出ない。LLM が使えないときは規則の文へ戻る（画面に「規則」と出る）。使ったモデル名は state.json に残す |
| `dev-test-ledger-read` | テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests） | backend（FastAPI） | file | 試験の台帳（tools/testharness の SQLite。置き場は設定 testharness_store）を読み取り専用で開き、診断の「試験」欄とホームの要対応（tests: の行）に出す。失敗の成果物（ログ・trace・画面写真）の本文は、台帳に載った成果物の置き場の下のログだけ。試験の目録の数（目的の未記入・対象の消えた試験）も診断の欄へ（要対応には出さない） | `auth` `path_check` | `backend/app/diagnostics/testledger.py`<br>`backend/app/diagnostics/testcatalog.py`<br>`backend/app/diagnostics/router.py`<br>`backend/app/alerts/home_notice.py` | 書き込まない（mode=ro）。診断の API は管理者（settings.manage）だけ・ホームの行も同じ権限。置き場の外のパスは realpath で 403。ホームへ出すかは端末ごとの設定（homeTestFailures）。2026-12-01 T2 |
| `sys-server-mode` | 画面（frontend / React） | systemd・Podman・ホストの CLI | subprocess | 推論 PC のサーバーモード（デスクトップを止めて RAM を空ける）。特権 helper の `server-mode on\|off\|status` だけ（任意のコマンドは受けない）と、AONEXIS 側（使っていないモデルの自動解放・systemd の drop-in）。試験の残りのプロセスの検出と片付け（作業場 wt-* の中・1 時間より古いものだけ。本番の Noesis は対象外） | `auth` `audit` `approval` `path_check` | `backend/app/server_mode/service.py`<br>`backend/app/server_mode/leftovers.py`<br>`backend/app/server_mode/router.py`<br>`backend/app/display_power/service.py` | 管理者だけ（settings.manage・監査 server_mode.enable/disable/cleanup）。止める常駐は helper と backend の同じ表（試験が食い違いを見る）。SSH・Tailscale・AONEXIS・ゲートウェイ・Noesis は止めない。入は確かめの小窓の後 |

### LLM（ゲートウェイ・ローカル・外部）（47 本）

```mermaid
flowchart LR
  companion["コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi）"]
  runtime_provider["内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く）"]
  knowledge["ナレッジ・特許・規格"]
  opencode["OpenCode（serve・実行）"]
  gateway["LLM ゲートウェイ（/api/v1/llm/v1）"]
  assistant["AI アシスタント（チャット）"]
  workflows["Workflow エンジン・Project Lab"]
  news["ニュース機能"]
  addons["Add-on（外部アプリ）"]
  user["利用者（ブラウザ・iPhone）"]
  backend["backend（FastAPI）"]
  ai_gateway["Add-on 用 AI ゲートウェイ（ローカル専用）"]
  local_runtimes["ローカルの LLM ランタイム全部（llama.cpp・Strata・Maya・Radiance・Sly-Radiance。内部の直結の宛先）"]
  llama["llama.cpp"]
  strata["Strata"]
  maya["Maya"]
  radiance["Radiance"]
  sly["Sly-Radiance"]
  steam_node["ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける）"]
  github["GitHub"]
  frontend["画面（frontend / React）"]
  news_hub["Noesis"]
  inference_nodes["推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い）"]
  model_files["モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体）"]
  home_hub["家のハブ（QnapHomeHub。LAN の http。SwitchBot が機械の電源ボタンを押す。鍵 hh_… は機器と操作を絞った物）"]
  runpod["RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ）"]
  mcp["AONEXIS の MCP サーバー"]
  openrouter["外部 LLM（OpenRouter ほか）"]
  cpu_llm["CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ）"]
  load_store["負荷の記録（data/diagnostics/load.sqlite3。1 分ごとのまとめ書き）"]
  companion -->|"companion-device-llm (gateway)"| runtime_provider
  knowledge -->|"llm-search-translate (gateway)"| runtime_provider
  opencode -->|"llm-gw-opencode (gateway)"| gateway
  assistant -->|"llm-gw-assistant (gateway)"| runtime_provider
  workflows -->|"llm-gw-workflows (gateway)"| runtime_provider
  news -->|"llm-gw-news (gateway)"| runtime_provider
  addons -->|"llm-gw-alerts (gateway)"| runtime_provider
  user -->|"llm-gw-api (gateway)"| gateway
  knowledge -->|"llm-internal-features (gateway)"| runtime_provider
  backend -->|"llm-visual-review (gateway)"| gateway
  addons -->|"llm-addon-ai (api)"| ai_gateway
  ai_gateway -->|"llm-addon-ai-runtime (gateway)"| runtime_provider
  runtime_provider -->|"llm-direct-local (gateway)"| local_runtimes
  gateway -->|"llm-local-llama (gateway)"| llama
  gateway -->|"llm-local-strata (gateway)"| strata
  gateway -->|"llm-local-maya (gateway)"| maya
  gateway -->|"llm-local-radiance (gateway)"| radiance
  gateway -->|"llm-local-sly (gateway)"| sly
  gateway -->|"llm-steamos-node (gateway)"| steam_node
  github -->|"node-agent-dist (file)"| steam_node
  backend -->|"node-agent-ops (egress)"| steam_node
  frontend -->|"node-pair (egress)"| steam_node
  backend -->|"node-board-events (file)"| news_hub
  gateway -->|"llm-node-gateway (gateway)"| inference_nodes
  gateway -->|"llm-gw-infer (gateway)"| inference_nodes
  backend -->|"llm-node-egress (egress)"| inference_nodes
  inference_nodes -->|"model-share-http (api)"| model_files
  inference_nodes -->|"node-model-fetch (egress)"| model_files
  frontend -->|"model-share-settings (api)"| model_files
  backend -->|"llm-node-wake (egress)"| inference_nodes
  backend -->|"llm-node-homehub (egress)"| home_hub
  frontend -->|"llm-node-registry (api)"| inference_nodes
  gateway -->|"runpod-inference (gateway)"| runpod
  gateway -->|"runpod-auto (gateway)"| runpod
  backend -->|"runpod-egress (egress)"| runpod
  frontend -->|"runpod-catalog (api)"| runpod
  backend -->|"nexarch-runpod-server (egress)"| runpod
  frontend -->|"runpod-settings (api)"| runpod
  mcp -->|"runpod-lifecycle (mcp)"| runpod
  gateway -->|"llm-cloud (gateway)"| openrouter
  backend -->|"llm-cloud-egress (egress)"| openrouter
  backend -->|"llm-provider-egress (egress)"| openrouter
  news -->|"llm-news-cpu (subprocess)"| cpu_llm
  news -->|"llm-ocw-ocr-cpu (subprocess)"| cpu_llm
  runtime_provider -->|"llm-trace-record (file)"| load_store
  backend -->|"skills-scan-llm (gateway)"| gateway
  news_hub -->|"llm-gw-noesis (gateway)"| gateway
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `companion-device-llm` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | 機器ごとに選んだ LLM（手元の各種・OpenRouter など登録済みのクラウド）への会話の要求。アシスタントの会話の本体が送る（機器専用の送り口は作らない） | `confidential` `approval` `local_only` | `backend/app/companion/llm.py`<br>`backend/app/companion/talk.py` | 選べるのは画面のモデルの札と同じ一覧（cloud.usable の caller=assistant＝外部送信を許可して登録したものだけ。Claude の API・OpenCode（Zen）は入れない）。費用の上限・データの扱いはゲートウェイが送る直前に判定する（アシスタントと同じ道）。秘密の会話は手元へ落とし（llm.route_for）、守る資料はクラウドのモデルの検索から外れる（knowledge_tool の consumer=cloud）。使えない・途中で失敗したときは手元の LLM へ落として一言添える（talk._ask） |
| `llm-search-translate` | ナレッジ・特許・規格 | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | 検索の問いの英訳（日本語の問いで英語の資料に当てる。手元の LLM だけ・結果を覚える・0.8 秒以内に返らなければ使わない） | `confidential` `local_only` | `backend/app/knowledge/unified_search.py`<br>`backend/app/models_mgmt/runtime_provider.py` | 問いの文字列はクラウドへ送らない（local_only=True）。評価ではサーバーの外からゲートウェイの HTTP を使う（GPU の割り当て） |
| `llm-gw-opencode` | OpenCode（serve・実行） | LLM ゲートウェイ（/api/v1/llm/v1） | gateway | OpenCode の LLM 要求（AONEXIS が生成した runtime config が識別ヘッダを付ける） | `approval` `audit` `confidential` | `backend/app/integrations/opencode/provider.py`<br>`backend/app/models_mgmt/gateway.py` | 外部モデルへ出してよいかは呼び出し元ごとの egress 設定 |
| `llm-gw-assistant` | AI アシスタント（チャット） | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | AI アシスタントの LLM 要求（会話・要約・圧縮・RAG） | `approval` `audit` `confidential` | `backend/app/workflows/chat_router.py`<br>`backend/app/workflows/chat_persist.py`<br>`backend/app/workflows/chat_compaction.py`<br>`backend/app/workflows/rag.py` | ローカルのモデルへの要求はゲートウェイの HTTP を通らず、内部の直結（llm-direct-local）で実インスタンスへ行く。ゲートウェイを通るのは cloud: を選んだときだけ。秘密の会話は機密の印を付けて、ゲートウェイが cloud: を 403 で断る |
| `llm-gw-workflows` | Workflow エンジン・Project Lab | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | Workflow の LLM ノード（AI 補助・judge） | `approval` `audit` | `backend/app/workflows/nodes.py` | ローカルのモデルへの要求はゲートウェイの HTTP を通らず内部の直結（llm-direct-local）。ゲートウェイを通るのは cloud: のときだけ。LLM・AI 補助・エージェントの要求は runtime_provider.post_json（LLM の関所）を通り、caller=workflows を名乗る。守るデータを読んだ実行は機密・ローカル専用の印を付け、loopback 以外・cloud: は出口が断つ |
| `llm-gw-news` | ニュース機能 | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | ニュースの要約・一言・分類（公開情報だけ） | `approval` `audit` | `backend/app/news/llm.py`<br>`backend/app/news/hub_jobs.py` | ローカルのモデルへの要求は内部の直結（llm-direct-local）。ゲートウェイを通るのは cloud: のときだけ。ハブから借りた仕事（要約・抽出）も同じ道。送るのは記事の題・抜粋・出どころだけ。CPU の下ごしらえは llm-news-cpu |
| `llm-gw-alerts` | Add-on（外部アプリ） | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | お休み中に拡張機能の役目が止まったとき、持ち主を起こすかの判断 | `approval` `audit` | `backend/app/addons/night_judge.py` | 渡すのは拡張機能の health の文（金額・名前を入れない約束）と時間の長さだけ。答えは起こす・様子を見るの 2 つで、操作はさせない。外のモデル（許可したとき）→手元の既定のモデル。どちらも答えなければ決まりで決める。ゲートウェイを通るのは cloud: のときだけ |
| `llm-gw-api` | 利用者（ブラウザ・iPhone） | LLM ゲートウェイ（/api/v1/llm/v1） | gateway | ゲートウェイを直接使う外部クライアント（識別ヘッダ無し・未知の値は api 扱い） | `auth` `approval` `audit` `confidential` | `backend/app/models_mgmt/gateway.py`<br>`backend/app/models_mgmt/cloud.py` | 鍵は設定の API キー。同じ機械（loopback）＋ x-requested-with: AONEXIS は鍵なしで通る。GET /v1/status は前景の利用の有無（数と時刻だけ・本文は流れない。X-LLM-Priority: background は数えない）。GET /v1/node はノードの自己紹介と状態（機械・OS・版・役割・モデルの種類と読み込み済み・コンテキスト長・GPU の名前と VRAM と温度・空き枠・仕事の数・電源・使われている理由（種類と件数。Job の題名と打ったコマンドは入れない）。本文・鍵は流れない・同じ鍵で守る・node-agent の /status と同じ語。司令塔の健康確認 nodes.probe が読む）。使用の記録（llm-trace-record）の呼び出し元は識別ヘッダの値そのまま。外部送信の許可の単位（CALLERS）とは別 |
| `llm-internal-features` | ナレッジ・特許・規格 | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | 特許・ナレッジ・要約・Add-on の内部の LLM 呼び出し（runtime_provider 経由） | `confidential` `local_only` `audit` | `backend/app/models_mgmt/runtime_provider.py`<br>`backend/app/patents/judge.py`<br>`backend/app/patents/service.py`<br>`backend/app/patents/survey.py`<br>`backend/app/knowledge/analysis.py`<br>`backend/app/knowledge/essence.py`<br>`backend/app/knowledge/pdf_ingest.py`<br>`backend/app/knowledge/patent_meta.py`<br>`backend/app/knowledge/reader/graph.py` | 発明の内容は confidential の印を付け、ローカル以外へ出ない（特許の検討項目 patent_meta: 課題・解決手段・効果・要約を local_only で 1 件ずつ・並列 1。クラウドへは出ない） |
| `llm-visual-review` | backend（FastAPI） | LLM ゲートウェイ（/api/v1/llm/v1） | gateway | 画面の撮影の PNG を画像を読めるローカル LLM に見せる（関門） | `confidential` `local_only` | `backend/app/maintenance/visual_review.py` | 識別ヘッダは visual-review。外部送信の許可は CALLERS に無いので api 扱いだが、使用の記録（llm-trace-record）には visual-review の名で残る。機密の印で外部を断つ |
| `llm-addon-ai` | Add-on（外部アプリ） | Add-on 用 AI ゲートウェイ（ローカル専用） | api | Add-on からの AI 利用（ローカル専用・Add-on のトークン） | `auth` `local_only` `loopback` | `backend/app/models_mgmt/ai_gateway.py`<br>`backend/app/addon_runtime/ai.py`<br>`backend/app/addon_runtime/retrieval_ai.py`<br>`backend/app/addon_runtime/ai_residency.py`<br>`backend/app/models_mgmt/generation_provenance.py`<br>`backend/app/models_mgmt/unit_provenance.py`<br>`backend/app/models_mgmt/strata_provenance.py` | Add-on は GET …/ai/models で選べる手元の LLM（表示名・alias・runtime・起動中か・思考と画像の対応・文脈。パス・PID・ポートは出さない）を引き、complete・stream の任意の model（alias）で名指しできる。登録済み・手元（require_local_target）・Host 管理だけ通し（この PC に登録が無く手元のノードだけが持つモデルも、ゲートウェイ経由でノードへ回して選べる）、未登録・クラウドは 400、手元と確認できないものは 403。起動は既定の選択と同じ admission・ensure_ready。生成の証明（require_provenance）は系列・ランタイムごとの表（llama.cpp・Strata は argv まで、Maya-S・Radiance・Sly-Radiance と Mac の MLX は unit の中のプロセス（cgroup / launchd の子孫）・LISTEN・ファイルのダイジェスト＝revision_kind host_unit_file_metadata_v1、models_mgmt/unit_provenance.py）。生成は ai.py（runtime_provider へ。下の llm-addon-ai-runtime）。埋め込み・rerank は retrieval_ai.py が llama.cpp の補助へ loopback で直接。常駐の保持は ai_residency.py（residency hold）。GPU の借り受けは gateway._acquire_gateway_lease を借りる。調停役の載せ替えの順番には、設定 internal_admission が入のときだけ llm_admission.admit で並ぶ（切は今までどおり並ばない。切でも入なら待ったかを llm.admit.shadow.* に数える）。特許・ナレッジの LLM 呼び出しも同じ ai._complete_with_host_admission を通る。このプロセスの broker に GPU の機器が無い（CLI など、サーバーの外）ときは、同じ要求をサーバーの AI ゲートウェイ（loopback・機密の印つき）へ HTTP で回す（新しい外への道ではない。送る前に require_local_target・runtime_provider.check_destination）。サーバーが無ければ断る |
| `llm-addon-ai-runtime` | Add-on 用 AI ゲートウェイ（ローカル専用） | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | Add-on の生成（capability text.generate・vision.analyze）を、選択中のローカルのランタイムへ内部の直結で渡す | `local_only` `loopback` | `backend/app/models_mgmt/ai_gateway.py`<br>`backend/app/addon_runtime/ai.py` | resolve_ai_target → provider_for_base_url。宛先は llm-direct-local のローカルのランタイム全部。外部のモデルは選べない（require_local_target） |
| `llm-direct-local` | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | ローカルの LLM ランタイム全部（llama.cpp・Strata・Maya・Radiance・Sly-Radiance。内部の直結の宛先） | gateway | 内部の LLM 要求（アシスタント・ワークフロー・ニュース・特許・ナレッジ）のローカルの実インスタンスへの直結（ゲートウェイの HTTP は通らない） | `loopback` `audit` | `backend/app/models_mgmt/runtime_provider.py`<br>`backend/app/models_mgmt/llm_adapters.py`<br>`backend/app/models_mgmt/llm_admission.py`<br>`backend/app/workflows/rag_graph.py` | 宛先は llama.cpp・Strata・Maya・Radiance・Sly の全部（local_runtimes）。fan_tune（ファンの調律の負荷）は LLM の利用ではなく負荷の発生が目的で、この道の外（route_verify の LLM_CALL_ALLOWED）。実エンドポイントの形・GPU の抱え量（28GiB）・出力の縮めは Adapter の登録表（llm_adapters、段 2）が持つ。gateway.resolve_internal_target が同じ解決規則で実ポートへ解く。Strata・Maya・Radiance・Sly へも同じ形。重みのファイルが無い登録（weights.py が 1 か所で判定し local_llm.list_instances が印を付ける）は、選択肢・auto・先読み・載せ替えに入れず、名指しは 409（通知は 24 時間に 1 回）。GPU の借り受け・載せ替えの調停は、ゲートウェイ経由（OpenCode・外部・箱）のほうが厚い（統合の計画 docs/PLAN-llm-gateway-unification.md 段 5）。P4: 設定 internal_admission（既定は切）が入なら、runtime_provider の complete・stream_chat・post_json（chat）が llm_admission の受け入れ（実行中の数・載せ替えの順番・貸し出し中/専有中の上限つきの待ち）を通す。HTTP は通さない。切でも入なら待ったか・実行中を切るおそれがあったかを llm.admit.shadow.* に数える |
| `llm-local-llama` | LLM ゲートウェイ（/api/v1/llm/v1） | llama.cpp | gateway | ローカル LLM への転送（GPU の受け入れ制御・必要なら読み込み） | `loopback` `audit` | `backend/app/models_mgmt/gateway.py`<br>`backend/app/models_mgmt/gateway_infer.py`<br>`backend/app/models_mgmt/llama.py` | 呼ばれたらロードする方式（起動中だけに絞らない）。アイドル解放の待ちは、降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら自動で伸ばす（P2。RuntimePolicy.idle_adaptive_extend・上限 idle_extend_max_minutes。載せ替え・Add-on への貸し出しの解放は待ちを見ないので邪魔しない） |
| `llm-local-strata` | LLM ゲートウェイ（/api/v1/llm/v1） | Strata | gateway | Strata への転送 | `loopback` | `backend/app/models_mgmt/strata_gateway.py`<br>`backend/app/models_mgmt/strata.py`<br>`backend/app/models_mgmt/strata_flash/__init__.py` | アイドル解放の待ちは、降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら自動で伸ばす（P2。RuntimePolicy.idle_adaptive_extend・上限 idle_extend_max_minutes。載せ替え・Add-on への貸し出しの解放は待ちを見ないので邪魔しない） |
| `llm-local-maya` | LLM ゲートウェイ（/api/v1/llm/v1） | Maya | gateway | Maya（Maya-S・DS-XS）への転送 | `loopback` | `backend/app/models_mgmt/maya_s.py`<br>`backend/app/models_mgmt/gateway.py`<br>`backend/app/models_mgmt/runtime_provider.py` | アイドル解放の待ちは、降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら自動で伸ばす（P2。RuntimePolicy.idle_adaptive_extend・上限 idle_extend_max_minutes。載せ替え・Add-on への貸し出しの解放は待ちを見ないので邪魔しない）。拒否の除去（要求の ablate）: 要求の ablate は Maya にだけ通す（gateway._route_ablate・内部の直結は MayaRuntimeProvider。ほかのランタイム・クラウドへは送らず落とす）。対応するモデル（方向のファイルがあり系列が対応）では要求の指定、無ければモデルの既定（config の ablate.default。Models と PUT /features/maya-s/models/{alias}/ablate で切り替え・監査 maya-s.ablate_default）を必ず明示して載せる。対応しないモデルで入を求められたら 400。既定は切。未取得の場合はモデル停止中の明示 ON に限り、公式の補助ファイルを取得・検証して登録する（モデル本体は取得しない）。 |
| `llm-local-radiance` | LLM ゲートウェイ（/api/v1/llm/v1） | Radiance | gateway | Radiance（podman のコンテナ）への転送 | `loopback` | `backend/app/models_mgmt/radiance.py`<br>`backend/app/models_mgmt/container_runtime.py` | アイドル解放の待ちは、降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら自動で伸ばす（P2。RuntimePolicy.idle_adaptive_extend・上限 idle_extend_max_minutes。載せ替え・Add-on への貸し出しの解放は待ちを見ないので邪魔しない） |
| `llm-local-sly` | LLM ゲートウェイ（/api/v1/llm/v1） | Sly-Radiance | gateway | Sly-Radiance への転送 | `loopback` | `backend/app/models_mgmt/sly_radiance.py` | アイドル解放の待ちは、降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら自動で伸ばす（P2。RuntimePolicy.idle_adaptive_extend・上限 idle_extend_max_minutes。載せ替え・Add-on への貸し出しの解放は待ちを見ないので邪魔しない） |
| `llm-steamos-node` | LLM ゲートウェイ（/api/v1/llm/v1） | ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | gateway | SteamOS のゲーム用 PC（ノードの代理 node-agent）への転送。/v1/* は代理が手元の llama-server へ中継し、/status・/health は代理が答える | `auth` `no_secrets` `loopback` | `backend/app/models_mgmt/nodes.py` | 別の機械（家の LAN・鍵あり・TLS か WireGuard/Tailscale の中だけ。登録時に利用者が trust=home_lan を明示したときだけ守る資料も可）。代理は Bearer の鍵（保存は sha256 だけ）がない要求を 401 で断り、llama-server は 127.0.0.1 だけで聞く。ゲーム中（Steam の reaper SteamLaunch AppId=）を 2 秒ごとに見て、見つけたら busy（reason=gaming）を返して新しい依頼を 503 で断り、走っている依頼を中断して llama-server を止める。終わって既定 120 秒後に起こし直し、読み込みが済んだら busy を外す。ゲートウェイは busy のノードへ振らず、開始前に切れた依頼は次のノードへ回す（形は ControlDeckNode の README.md の /status。代理の実装 nodeagent.py・gamedetect.py は別のリポジトリ souten-yd/ControlDeckNode にあり、この地図の owner は ControlDeck 側の転送だけ） |
| `node-agent-dist` | GitHub | ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | file | ノードの代理の配布: 署名つきパッケージ（tar.gz・SHA256SUMS・manifest・署名・install.sh）を ControlDeckNode（souten-yd/ControlDeckNode）の Release v<版> に添え、ゲーム用 PC の利用者が curl で取って入れる。ControlDeck は取りに行かない（利用者の手） | `no_secrets` | `deck.sh` | 署名は Ed25519（秘密鍵 ~/.keys/node-agent-release.pem は読むだけで出さない）。入れる側は install.sh に固定した公開鍵・sha256・サイズを確かめ、合わなければ何も置かない。公開鍵が空の間は署名なしを断る。入れ先は $HOME の下だけ（版ごと・current・previous）。Release は AONEXIS 本体とは別のリポジトリ（旧: AONEXIS の node-agent-v<版> は消さずに残す） |
| `node-agent-ops` | backend（FastAPI） | ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | egress | ペア済みのノードの代理への遠隔の操作（2026-12-19）: 電源（suspend・poweroff・reboot）・更新（署名つきのパッケージを送る。開発用は版に dev の印）・戻し・ログの末尾・診断（/diag）・モデルの一覧・登録・消去・載せる・外す・出来事（/control/events を健康確認のたびに拾う）。画面（Settings の別の機械）・./deck.sh node・使われていないときの自動の眠り | `auth` `audit` `no_secrets` `ssrf_guard` `approval` `path_check` | `backend/app/models_mgmt/node_ops.py`<br>`backend/app/models_mgmt/nodes_api.py`<br>`backend/app/models_mgmt/node_cli.py`<br>`backend/app/models_mgmt/nodes.py` | ペア済み（鍵あり・https は証明書の sha256 のピン留め・http は Tailscale・WireGuard・loopback の中だけ）のノードだけ。RunPod は対象外。通信は nodes.http_client（ピン留めの照合と egress の検査）だけ。代理は決まった操作の名前だけを受け、任意のシェルを動かす口は無い（開発のシェルは利用者が用意する SSH）。重い操作は代理の芯でなく必要時起動の agentops.py（別のプロセス）。更新は代理が、いま入っている版の install.sh に固定した Ed25519 の公開鍵で署名・manifest・中身（../・リンク）を確かめ、systemd-run で代理の外から入れ替え、起きなければ前の版へ戻す。開発用の署名なしは、代理の設定 remote_ops.allow_dev_unsigned を入にした機械だけ。電源は利用者の権限の systemctl（sudo を使わない）で、ゲーム中は force が要り、配信中（SteamShine）は断る。鍵の値は応答・ログ・監査に出さない。操作は両側の監査（メインサーバーの audit・代理の audit.jsonl）に残す |
| `node-pair` | 画面（frontend / React） | ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） | egress | 別の機械（ノードの代理）を 6 桁でつなぐ（2026-12-19 約束 controldeck-node-pair/1）: 探す（この機械の tailscale status --json の読み取りと、Tailscale の相手・手で足した宛先の 8791 への GET /pair/info）→ 選ぶ → 6 桁（POST /pair）→ 指紋の見比べ → 同じ（登録して POST /pair/confirm）。画面（Settings の別の機械の「機械を追加」） | `auth` `audit` `no_secrets` `ssrf_guard` `approval` | `backend/app/models_mgmt/node_pair.py`<br>`backend/app/models_mgmt/nodes_api.py` | settings.manage だけ。宛先は nodes.validate_base_url（loopback か egress.lan_allowed_hosts の LAN・Tailscale）で通信の前に検査し、loopback 以外は egress.GuardedBackend（lan_policy）で固定の IP へ。この通信だけ TLS の検証をしない（自己署名）。代わりに握手の証明書の sha256 を取り、POST /pair の応答の cert_sha256 と違えば中止する。登録後はピン留め（nodes.http_client）。tailscale は読むだけ（引数は status --json・shell=False・5 秒・無ければ空）。新しい鍵はサーバーのメモリに保留で 10 分だけ持ち、画面・応答・ログ・監査へ出さない。同じ（利用者が指紋を見比べて押す）まで登録せず、confirm が失敗したら登録を消す。違う・期限切れは保留を捨てるだけ。6 桁・鍵の値は監査に残さず、結果（成否・断りの種類）だけ残す。番号の誤りの上限（同じ窓 5 回・同じ IP 10 分に 8 回）は代理の側が持つ |
| `node-board-events` | backend（FastAPI） | Noesis | file | 推論ノードの出来事（起きた・眠らせた・ゲーム・配信の始まりと終わり・更新・戻し・ループの戻し・異常の再起動）を、メインサーバーが代わりに掲示板（Noesis）へ書く。送り箱（board/outbox）で Noesis に届くまで残る | `no_secrets` `confidential` | `backend/app/models_mgmt/node_board.py`<br>`backend/app/board/outbox.py`<br>`backend/app/board/guard.py` | kind=machine の状態の札だけ（事象の名前・ノードの名前と id・版・短い理由の符号）。守る資料・プロンプト・ログの本体は載せない。区分は public。秘密らしい値は guard で落とす。代理は板の鍵を持たない（メインサーバーが代わりに書く）。Noesis とつないでいない機械では何もしない。段 2（板の仕事をノードが claim）は node_board.task_candidates の土台だけで未配線 |
| `llm-node-gateway` | LLM ゲートウェイ（/api/v1/llm/v1） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | gateway | ゲートウェイの振り分け: モデルが載っている・健康・読み込み済み・空き枠・遅延の順に、この機械か登録したノードを選ぶ（チャットは主のノード優先・重い一括は空いている方へ）。用途（X-LLM-Usage・識別ヘッダ・Add-on の id）ごとの割り当て（models_mgmt/usage_placement.py。自動・この PC・機械を優先・機械だけ）は、この振り分けの候補の順番だけを変える（別の経路は作らない） | `confidential` `local_only` `audit` | `backend/app/models_mgmt/node_router.py`<br>`backend/app/models_mgmt/gateway.py`<br>`backend/app/models_mgmt/usage_placement.py` | 守る資料（機密の印）は手元（local・home_lan）のノードだけ。手元が全部落ちていてもクラウド・external へ逃がさず 503。失敗はストリーム開始前だけ次の候補へ、開始後は再送せず「中断」を返す。busy（ゲーム中）の応答・中断は即座にそのノードを外す。先頭の候補がこの機械なら従来の経路（llm-local-*）へ。用途の割り当て: 「機械だけ」は使えなければ待つか 503 + Retry-After（この PC へ落とさない）、「優先」は次の候補へ。外部の機械は鍵の会話・守る資料では「優先」なら飛ばし「だけ」なら 403。Add-on 用 AI・内部の直結も、割り当てが機械を指す用途ならこの振り分け（ゲートウェイ）を通す。眠っている機械は、用途の割り当てが指す時か名指しの時だけ起こす（「自動」では起こさない）。手元のノードへの中継には機密の印・用途・優先度・資料の区分と x-control-deck-relay を付け、受けた側はその機械の中だけで動かす（外部モデル・別の機械へは回さず、無いモデルは 404）。外の機械へは鍵のほかは送らない |
| `llm-gw-infer` | LLM ゲートウェイ（/api/v1/llm/v1） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | gateway | ゲートウェイの埋め込み・reranker・音声認識・音声合成の口（POST /api/v1/llm/v1/embeddings・rerank・audio/transcriptions・audio/speech。OpenAI／Cohere・Jina 互換。司令塔が別の機械でも推論 PC の bge-m3・ruri・Parakeet・Supertonic を使う） | `auth` `confidential` `audit` | `backend/app/models_mgmt/gateway_infer.py`<br>`backend/app/models_mgmt/node_router.py`<br>`backend/app/models_mgmt/gateway.py` | 鍵はゲートウェイと同じ Bearer。この機械で動かすときは llm_admission（調停・GPU の借り受け・起動の確認）を通る（呼ばれたらロードする方式のまま）。振り分けはチャットと同じ node_router（plan_sync の role 付き）。守る資料（機密の印・守る区分）と音声（中身を照合できない）は手元のノードだけ。埋め込みは次元の違うノードへ振らない（覚えた次元と申告・返ってきた長さで確かめる。索引が壊れるため）。ノードの対応は GET /v1/models?kind=infer を健康確認のときに読む。内部の呼び出し側（rag の埋め込み・rerank、会話の音声入力 asr.transcribe_local、時計・TTS）はこの機械で使えるときは今までの道（HTTP を経ない）で、使えないときだけ gateway_infer.remote_* で手元のノードへ |
| `llm-node-egress` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | 推論ノードへの通信（要求の中継・30 秒ごとの健康確認 /v1/models・/health・/status・/slots）。鍵はノードごとの Bearer | `confidential` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/models_mgmt/nodes.py`<br>`backend/app/models_mgmt/node_router.py` | 宛先は登録時と通信のたびに nodes.validate_base_url（loopback か egress.lan_allowed_hosts の宛先だけ）で検査し、loopback 以外は egress.guarded_client（lan_policy）で固定の IP へ。リダイレクトは辿らない。手元と扱うのは、鍵あり・暗号化した通信（https は CA で検証できるか証明書の sha256 のピン留めが一致するときだけ。ほかは Tailscale・WireGuard・loopback）・利用者が trust_ack で明示して昇格した home_lan だけ（nodes.effective_trust）。external は守る資料に使わない |
| `model-share-http` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | api | 推論ノード（ゲーム用 PC など）が、推論 PC のモデルのフォルダを借りる（GET /models.json・/files/<根>/<相対>・/sha256/<根>/<相対>。Range・HEAD 対応）。別プロセスの小さな HTTP サーバー（既定 8789・systemd --user の control-deck-model-share・既定は止まっている） | `peer_allowlist` `path_check` `audit` | `backend/app/model_share/server.py`<br>`backend/app/model_share/policy.py`<br>`backend/app/model_share/auditlog.py` | 認証は無い（利用者の決定 2026-12-19。公開の重みだけを出す）。守りは接続元（model_share.allowed_peers。既定は loopback・192.168.1.0/22・Tailscale。外れたら応答せず閉じる）と、出すものの絞り込み: `_`（根の直下）・`.` 始まり・*.log・*.incomplete・*.part・*.tmp・venv・__pycache__・根の外へ出るリンク・特殊ファイル・設定 exclude・利用者が非公開にしたフォルダ（既定は refusal-directions）は一覧にも取得にも出ない。パスは .. ・%2e・NUL・絶対を断り、realpath が根の下かを確かめる。1 要求 1 行を監査（同じ接続元・パスは 1 分に 1 行へ集約・data/logs/model-share/audit.log）。同時 16 接続・60 秒の無通信で切る。守る資料（特許・規格）は根に置かない前提（根は設定で明示。/・ホーム・秘密や設定の置き場・リンクは根にできない） |
| `node-model-fetch` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | egress | ノードの代理（ControlDeckNode 0.7.0〜）が model-share からモデルを取りに行き、容量の上限の中で保存する（ノード → 推論 PC の model-share の GET /models.json・/files〔Range・再開〕・/sha256。住所・設定・取得の依頼・取り消し・固定・消去は AONEXIS → 代理の POST /control/cache/*。画面は Settings › AI › 各ノード › モデルの保存と取得） | `auth` `approval` `audit` `path_check` | `backend/app/models_mgmt/node_cache.py`<br>`backend/app/models_mgmt/nodes_api.py`<br>`backend/app/models_mgmt/node_router.py` | 向きはノード → 共有（読み取りだけ・認証なしは model-share-http と同じ決定）。代理が持つのは共有の住所だけで、ゲートウェイの住所・鍵は持たない（CONTRACT.md 7 節の例外）。住所は AONEXIS が「ノードへ出ていくときのこの機械の住所 + model-share の口」で決めて送る（ペアのあと・住所を送り直すとき。家の中の LAN・Tailscale だけ。代理も公開の IP を断る）。依頼・設定は主の司令塔の鍵（role=primary）だけ・監査に残す。取るのは models_dir の中だけ（.. ・リンク・絶対パスを断る）。.part へ書き、大きさと sha256（共有に計算済みがあれば）を照合してから置き換える。ゲーム中・配信中は止める（既定。設定でゲーム中も帯域を絞って取れる）。上限を超えたら固定・使用中・手で置いた物を除き古い順に消す。作った機械の絶対パスが入った派生（台帳 #33）は取らない。node_router は、node_only のモデルをどのノードも持たず、利用者がそのノードで「必要なら取る」（auto_fetch。既定は切）を許しているときだけ取得を頼み、503 + Retry-After + X-Model-Fetch で取得中と知らせる。共有が出すのはモデルの重みだけ（知識・守る資料は出さない） |
| `model-share-settings` | 画面（frontend / React） | モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） | api | モデルの共有の設定（Settings › AI › モデルの共有）: 入・切（systemd --user の start・stop）・根・除外・接続元・口・フォルダごとの公開と非公開（GET・PATCH /api/v1/model-share・POST /folders） | `auth` `audit` `path_check` | `backend/app/model_share/api.py`<br>`backend/app/model_share/policy.py`<br>`backend/app/model_share/settings.py` | settings.manage だけ。設定は data/model-share/settings.json（config.yaml の model_share を上書き）。サーバーは要求のたびに読み直すので、根・除外・フォルダの公開は再起動なしで効く。根は存在するディレクトリだけ（/・/home・ホーム・~/.ssh など秘密や設定の置き場・AONEXIS の data と config・シンボリックリンクは断る。例外は Strata のモデルの置き場 data/models/strata/models＝`@strata` の 1 か所だけ）。変更はすべて監査に残す |
| `llm-node-wake` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | 寝ている推論ノードを Wake-on-LAN で起こす（マジックパケットを UDP のブロードキャストで 1 本送り、/v1/models が通るまで待つ。Settings の「起こす」ボタンと、ゲートウェイが寝ているノードにしかないモデルを要求されたときの自動の起こし） | `approval` `audit` `ssrf_guard` | `backend/app/models_mgmt/node_wake.py`<br>`backend/app/models_mgmt/node_router.py` | 送り先は家の LAN（プライベートの IPv4 の broadcast・既定は同じ LAN につながる自分の口の値。Tailscale の住所のノードは 255.255.255.255）だけ。公開 IP・loopback・multicast は登録時と送る直前に断る（外のネットワークへは送らない）。パケットは MAC を入れた 102 バイトだけで、鍵・プロンプトは載らない。自動で起こすのは power.auto_wake が入のノードだけ（既定は切）。守る資料の要求は手元（home_lan）のノードだけ起こす。同じノードは 1 本にまとめ、失敗した直後は自動の起こしを 5 分控える。起こしは監査に残す |
| `llm-node-homehub` | backend（FastAPI） | 家のハブ（QnapHomeHub。LAN の http。SwitchBot が機械の電源ボタンを押す。鍵 hh_… は機器と操作を絞った物） | egress | 別の機械を家のハブ（QnapHomeHub）の SwitchBot で起こす（2026-12-19）。ハブの設定は Settings の「別の機械」で 1 回: 保存の前に GET /api/devices で鍵と機器の一覧を確かめる。起こすときは POST /api/devices/{id}/power を 1 本だけ（電源ボタンの短押し） | `approval` `audit` `auth` `no_secrets` `ssrf_guard` | `backend/app/models_mgmt/homehub.py`<br>`backend/app/models_mgmt/node_wake.py`<br>`backend/app/models_mgmt/nodes_api.py` | 宛先は nodes.validate_base_url（loopback か egress.lan_allowed_hosts の LAN・Tailscale）で保存の前に検査し、通信は nodes.http_client（egress.guarded_client・リダイレクトは辿らない）。鍵（hh_…）は暗号化して data/nodes.json の settings へ保存し、返さない・監査・ログに出さない。送る操作は power だけ（forceOff・長押し・on・off・press は送らない）。押す前に機械が応答しないことを確かめ（応答していれば押さない）、押すのは 1 回だけ（起きなくても押し直さない。失敗として出来事と通知に出す）。WoL と両方あるときの順は power.wake_order（既定は WoL が先。上限いっぱい待ってから押す）。押す前に機械の口へ TCP でつなぎ、OS が動いていれば押さない（nodes.machine_alive）。自動の起こし（power.auto_wake）の既定は切のまま。眠らせる・切るはハブを使わず代理の機能 |
| `llm-node-registry` | 画面（frontend / React） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | api | 推論ノードの登録・変更・削除・信頼の昇格・チャットの主のノード（Settings の「別の機械」） | `auth` `audit` `no_secrets` `ssrf_guard` | `backend/app/models_mgmt/nodes_api.py`<br>`backend/app/models_mgmt/nodes.py` | settings.manage だけ。鍵は暗号化して data/nodes.json（0600・原子的に書く）へ保存し、返さない・監査にも残さない。宛先か鍵を変えると手元の昇格は取り消す（もう一度明示が要る）。空き枠は GET /inference-nodes/capacity と models_mgmt/capacity.snapshot の nodes（スウォームの capacity と同じ形） |
| `runpod-inference` | LLM ゲートウェイ（/api/v1/llm/v1） | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | gateway | RunPod の Serverless endpoint（https://api.runpod.ai/v2/<id>/openai/v1）と、AONEXIS が作った vLLM・Strata（試作・設定 engines_enabled）の Pod（https://{podId}-{port}.proxy.runpod.net/v1）へ推論を中継する。endpoint・Pod は推論ノード（provider=runpod・trust=external・on_demand）として自動登録され、ローカルと同じモデルの並びに「RunPod」の印だけ違って出る | `confidential` `local_only` `content_fingerprint` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/models_mgmt/runpod.py`<br>`backend/app/models_mgmt/node_router.py`<br>`backend/app/models_mgmt/nodes.py`<br>`backend/app/models_mgmt/gateway.py` | 公開の重みのローカル LLM だけ。trust=external 固定（昇格できない）なので、秘密の印・守る資料・閉じたチーム（local_only）は振られない。印が無くても、本文が守るデータの指紋と一致したら外の候補から外す（照合できないときも外す）。家から始めるだけ（RunPod 側は家への道も家の鍵も持たない）。冷えた起動は待って流す（上限は設定の cold_start_wait_s）。1 日の上限が未設定の間・上限に達した間は振らない。Pod の宛先は「AONEXIS が作った Pod の id（data/runpod.json の created に記録のある物）＋ポート」の形だけ（*.proxy.runpod.net の任意のホストは断る）。Pod の推論は Pod ごとの新しい乱数の鍵（vLLM の --api-key・暗号化して保存）だけを付け、AONEXIS・ゲートウェイ・RunPod の鍵は送らない。RunPod のノードは全部（利用者が手で作った endpoint も例外なし）、要求が送ってよい区分（public・open・dev）を名乗るときだけ振る |
| `runpod-auto` | LLM ゲートウェイ（/api/v1/llm/v1） | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | gateway | 仕事から自動で RunPod の準備を呼ぶ（目録の「RunPod で動かす」の印、または手元の GPU に載らない大きさのモデルが指定されたとき prepare → 推論ノードへ登録 → 使う → 使い終わったら片付け）。一括処理（30 分以上）は batch（prepare → 使う → release）で Nexarch の MCP から | `confidential` `local_only` `content_fingerprint` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/models_mgmt/runpod_auto.py`<br>`backend/app/models_mgmt/runpod_lifecycle.py`<br>`backend/app/models_mgmt/gateway.py`<br>`backend/app/models_mgmt/node_router.py`<br>`backend/app/models_mgmt/runpod.py` | 要求が自分で区分（ヘッダ x-control-deck-data-class）を public・open・dev と名乗るときだけ。区分を付けない経路（OpenCode・アシスタント・外部のクライアント）は「分からない」として RunPod へ回さず 403（決まり「分からない区分は断る」）。守る区分を名乗る要求は機密と同じく手元だけ。費用の守り（1 日の上限・同時の Pod 数・お任せの設定）は prepare の中で必ず通る。準備の間は「起動中」。Pod は idle_stop_min で止めて削除・借りた期限（見込みの 1.5 倍＋15 分）を過ぎても削除・推論の最中は止めない。Serverless は worker 0 なので endpoint は残す |
| `runpod-egress` | backend（FastAPI） | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | egress | RunPod の管理 API への通信と Pod の推論の中継 *.proxy.runpod.net（api.runpod.io: 残高・GPU の単価・Serverless／Pod／テンプレート／ネットワークボリュームの一覧・作成・削除・課金履歴の今日の分／api.runpod.ai: endpoint の health／*.proxy.runpod.net: Pod の vLLM の /v1/models と推論）。管理 API の鍵は Bearer（Pod へは Pod ごとの鍵だけ） | `confidential` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/models_mgmt/runpod.py`<br>`backend/app/models_mgmt/runpod_api.py` | 宛先は api.runpod.io と api.runpod.ai の固定 URL、と Pod の推論の中継 *.proxy.runpod.net（ホストは AONEXIS が作った Pod の id＋ポートの形だけ。egress の検査つき・リダイレクトは辿らない）。送る直前に ensure_external_allowed（秘密の会話のスコープでは止める）。健康確認は health だけ（worker を起こさない・課金しない）。Pod の起動は 1 日の上限が決まっていて余裕があるときだけ。使わない Pod・上限に達したときは AONEXIS が起動した Pod を止める |
| `runpod-catalog` | 画面（frontend / React） | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | api | Models 画面の RunPod の「使えるもの目録」: 用途ごとの公開の重み × 必要な VRAM × GPU の実カタログの価格・在庫 × Pod か Serverless か。見積り→確認→「この構成で用意する」（GET /runpod/catalog・POST /runpod/catalog/estimate・prepare） | `auth` `audit` `approval` `no_secrets` | `backend/app/models_mgmt/runpod_catalog.py`<br>`backend/app/models_mgmt/runpod_eval.py`<br>`backend/app/models_mgmt/runpod_api.py`<br>`backend/app/models_mgmt/runpod_lifecycle.py`<br>`backend/app/models_mgmt/runpod_engines.py` | 読む・見積りは terminal.use、用意は settings.manage。元の表はコードの中（版つき・重みの大きさは公開メタデータからの計算で推測の数字は入れない）。価格・在庫は既存の GPU 一覧だけを読む（新しい宛先なし）。用意は confirm=true の確認と、runpod_lifecycle.prepare の守り（送ってよい区分 public・open・dev・1 日の上限・同時 Pod 数）を必ず通る。行ごとに Pod／Serverless の可否と理由（shapes）を持つ。エンジン（Strata・Maya）の行は試作で既定は使わず（設定 engines_enabled）、Strata の Pod だけ作れる（公式イメージ・環境変数の台本・Pod ごとの鍵・重みのボリュームは Secure のみ・Maya と Serverless は理由つきで断る）。使っていないボリュームは POST /runpod/volumes/cleanup-unused で消せる。「試しに動かす」（POST /runpod/catalog/eval）は必要 VRAM 24 GB 以下の行だけ・区分は public 固定・1 回の上限 0.5 ドル（エンジンの行は 1 ドル）・Pod を起こして Pod の中継（Pod ごとの鍵）へ 1 回だけ推論し、成功・失敗のどれでも作った Pod を削除して履歴（data/runpod.json の evals）に残す |
| `nexarch-runpod-server` | backend（FastAPI） | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | egress | Nexarch のチームの担い手「RunPod の API サーバー（OpenAI 互換）」。担い手が走る直前に vLLM の Pod（または Serverless）を起こし・使い回し、使われないまま idle_min 分で止める。推論は AONEXIS のゲートウェイ経由で、OpenCode の設定が区分のヘッダを付ける | `confidential` `local_only` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/models_mgmt/runpod_team.py`<br>`backend/app/commander/teams.py`<br>`backend/app/commander/team_runner.py`<br>`backend/app/commander/team_dispatch.py`<br>`backend/app/models_mgmt/runpod_lifecycle.py`<br>`backend/app/models_mgmt/runpod.py` | チームの区分（data_class）が public・open・dev のときだけ。守る資料・区分が分からない・閉じたチーム（local_only）は担い手に入れられず・割り当てず・走らせない（runpod_team.problem の 1 本）。チームの上限（limit_usd）と 1 日の上限・同時 Pod 数は準備の前に確かめ、収まらなければ作らない。止める時間は Pod の記録の idle_min を見張り（guard_once）が使う |
| `runpod-settings` | 画面（frontend / React） | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | api | RunPod の API キー・1 日の上限・自動停止の設定と、Nexarch の RunPod のタイル（endpoint・Pod の状態・今日の使用額・起動と停止） | `auth` `audit` `no_secrets` | `backend/app/models_mgmt/runpod_api.py`<br>`backend/app/models_mgmt/runpod.py` | 設定・同期・Pod の操作は settings.manage、読むだけは terminal.use。鍵は暗号化して data/runpod.json（0600）へ保存し、返さない（設定済みだけ）・監査にも残さない（変えた項目の名前だけ） |
| `runpod-lifecycle` | AONEXIS の MCP サーバー | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） | mcp | RunPod を準備から片付けまで AONEXIS が行う道具 7 本（一覧・GPU の単価・Pod の作成・停止と起動・削除・Serverless の作成・お任せ）と、Settings の作成・削除・お任せ・非常停止の API | `auth` `audit` `approval` `no_secrets` `ssrf_guard` `confidential` | `backend/app/addons/agent_mcp.py`<br>`backend/app/models_mgmt/runpod_lifecycle.py`<br>`backend/app/models_mgmt/runpod_api.py`<br>`backend/app/models_mgmt/runpod.py` | settings.manage だけ。費用の守りは backend（models_mgmt/runpod_lifecycle）: 作成・起動の前に「単価×見込み時間」を今日の残り（1 日の上限）と比べて断る・同時の Pod 数の上限・止まったまま N 時間の Pod は削除・Serverless の worker 最小は 0 固定。削除・自動停止は名前が cd- で作成の記録がある物だけ（利用者が RunPod の画面で作った物は force_foreign=true と画面の確認が要る・MCP からは消せない）。環境変数に AONEXIS・ゲートウェイ・RunPod の鍵を入れさせない（名前と値で断る）。お任せは守る区分（機密・local_only・規格・未公開の特許）の仕事を送り先を選ぶ段で弾く。Pod は serve_model で vLLM の推論 Pod にでき、Pod ごとの鍵つきで推論ノードへ自動登録・消せば外れる。全操作を監査へ（鍵・環境変数の値は残さない） |
| `llm-cloud` | LLM ゲートウェイ（/api/v1/llm/v1） | 外部 LLM（OpenRouter ほか） | gateway | 外部モデル（cloud:）へ転送。月の上限・データの扱い（zdr・deny）を要求ごとに付ける | `confidential` `content_fingerprint` `approval` `audit` `ssrf_guard` `no_secrets` | `backend/app/models_mgmt/gateway.py`<br>`backend/app/models_mgmt/cloud.py`<br>`backend/app/models_mgmt/content_guard.py` | 秘密の印は呼び出し元の許可より先に 403。印が無くても、本文が守るデータ（非公開の特許文書・規格・local_only 文書・案件）の写しなら 403（content_guard）。送り先は固定 URL（custom だけ HTTPS の利用者指定）。キーは暗号化して保存 |
| `llm-cloud-egress` | backend（FastAPI） | 外部 LLM（OpenRouter ほか） | egress | 外部プロバイダ（OpenRouter・OpenAI 等）への管理系の通信（モデル一覧・ZDR 一覧・残高。キーを付けて送るのはモデル一覧と残高） | `confidential` `approval` `audit` | `backend/app/models_mgmt/cloud.py` | 送る直前に ensure_external_allowed（秘密の会話のスコープでは止める）を通る。モデルへの生成の送信はゲートウェイ（llm-cloud） |
| `llm-provider-egress` | backend（FastAPI） | 外部 LLM（OpenRouter ほか） | egress | LLM の出口 runtime_provider（chat・embeddings・rerank）。宛先は呼び出し元が決める（loopback のランタイム・ゲートウェイ・外部の OpenAI 互換） | `confidential` `local_only` `approval` `destination_policy` | `backend/app/models_mgmt/runtime_provider.py` | 送る前に check_destination: 機密・ローカル専用では cloud: を断ち、この機械または検証済み手元ノードだけ。外部宛は秘密の会話のスコープで止める。任意 URL の DNS/IP/リダイレクト一般の検証ではない。Workflow・RAG・Knowledge・アシスタントの LLM 呼び出しはすべてここを通る |
| `llm-news-cpu` | ニュース機能 | CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ） | subprocess | ニュースの下ごしらえ（要約・分類の前処理）を、本体の子プロセスの CPU 専用 llama-server（一時のポート）へ直接渡す | `loopback` | `backend/app/news/cpu_llm.py` | GPU を使わないので載せ替えの調停・GPU の借り受けは通らない（取り合いが起きない）。宛先は 127.0.0.1 の空きポートだけ・外へ出る道が無い。使用は llm-trace-record の kind=cpu_llm に残る |
| `llm-ocw-ocr-cpu` | ニュース機能 | CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ） | subprocess | 講座の取り込み（--ocr-device cpu）の文字なし PDF のページ画像を、本体の子プロセスの CPU 専用 llama-server（PaddleOCR-VL・一時のポート）へ直接渡して文字に起こす | `loopback` | `backend/app/simbench/ocr_cpu.py` | GPU を使わない（環境変数で隠す・--device none・-ngl 0・起動ログの検査）ので GPU の取り合いは起きない。宛先は 127.0.0.1 の空きポートだけ・外へ出る道が無い。回の間だけ起動し終わりに止める |
| `llm-trace-record` | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | 負荷の記録（data/diagnostics/load.sqlite3。1 分ごとのまとめ書き） | file | LLM の使われ方の記録（呼び出し元・種類・モデルごとの回数・トークン・時間・載せ替え）・ゲートウェイの鎖の段ごとの時間・アイドル解放の影を、1 分ごとのまとめで残す | `audit` | `backend/app/models_mgmt/llm_trace.py`<br>`backend/app/models_mgmt/live_stats.py`<br>`backend/app/diagnostics/load.py`<br>`backend/app/diagnostics/loadstore.py` | 段 1（docs/design-llm-route-optimization.md）。記録するだけで振る舞いは変えない・要求ごとには書かない（メモリの集計を load.py が 1 分ごとに取る）。本文・鍵は残さない。種類は gateway・direct・embed・rerank・addon・cpu_llm。読み出しは ui-api-monitor（管理者の /diagnostics/llm-usage と診断レポート） |
| `skills-scan-llm` | backend（FastAPI） | LLM ゲートウェイ（/api/v1/llm/v1） | gateway | 取り込んだスキルの全部の文字をローカル LLM に読ませて判定する（検査のため。Job。いま載っているモデルだけを使い、載せ替えは起こさない） | `confidential` `local_only` `audit` | `backend/app/skills/scan/llm.py`<br>`backend/app/skills/checks.py` | 識別ヘッダは skills・機密の印つき（ゲートウェイが cloud: を 403 で断る）。送る直前に cloud:・auto・空のモデルを断る（llm.require_local_model）。返事の上限は 4000 トークン・読めない返事は要確認に落とす。返事は判定ごとに隔離の置き場へ保存。監査 skill.scan_llm |
| `llm-gw-noesis` | Noesis | LLM ゲートウェイ（/api/v1/llm/v1） | gateway | Noesis が AONEXIS の LLM を使う（使えるのはメインの Noesis 1 台だけ） | `auth` `audit` | `backend/app/news/hub_main.py`<br>`backend/app/models_mgmt/gateway.py` | メイン = 正本（設定 hub.main で固定できる）。つなぎ先ごとの専用の鍵（無ければ名乗りと接続元の住所）で見分け、ほかの Noesis の chat・embeddings・rerank・載せ替えは 403。用途の入切（models_mgmt/llm_tasks）の「まとめて止める」でも止まる |

### AI アシスタントと OpenCode（14 本）

```mermaid
flowchart LR
  companion["コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi）"]
  assistant["AI アシスタント（チャット）"]
  web["公開インターネット（Web・学術・フォーラム）"]
  news_hub["Noesis"]
  knowledge["ナレッジ・特許・規格"]
  opencode["OpenCode（serve・実行）"]
  opencode_tui["OpenCode の TUI（tmux）"]
  terminal["Terminal（tmux・PTY）"]
  backend["backend（FastAPI）"]
  mcp_bridge["MCP の橋（stdio）"]
  secret_store["鍵の保存（暗号化・0600）"]
  sandbox_box["箱の OpenCode（sandbox）"]
  skill_store["導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered）"]
  workflows["Workflow エンジン・Project Lab"]
  companion -->|"companion-device-api (api)"| assistant
  companion -->|"companion-device-web (egress)"| web
  companion -->|"companion-device-noesis (api)"| news_hub
  assistant -->|"asst-knowledge-tools (api)"| knowledge
  assistant -->|"asst-memory (api)"| knowledge
  assistant -->|"asst-opencode-serve (api)"| opencode
  opencode_tui -->|"asst-opencode-tui (tmux)"| terminal
  assistant -->|"asst-run-inline (tmux)"| terminal
  backend -->|"asst-runtime-config (file)"| opencode
  opencode -->|"asst-mcp-bridge (mcp)"| mcp_bridge
  opencode -->|"asst-reports (mcp)"| backend
  secret_store -->|"asst-zen-key (file)"| sandbox_box
  skill_store -->|"skills-serve-assistant (api)"| assistant
  skill_store -->|"skills-serve-workflow (api)"| workflows
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `companion-device-api` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） | AI アシスタント（チャット） | api | 機器の話す（録音 → 既存の ASR → アシスタントの会話の本体（chat_persist._start_send。行き先は既定で手元の LLM。機器ごとに選んだモデルがあればそれ）→ 既存の TTS を区切りごと。声・速さは機器ごとに選べば companion/voice.py の上書き）・承認（はい／いいえ）・裏で続く仕事の結果・状態（ホームの要約の小さな写し）・履歴 | `auth` `audit` `local_only` `confidential` | `backend/app/companion/router.py`<br>`backend/app/companion/service.py`<br>`backend/app/companion/talk.py`<br>`backend/app/companion/llm.py`<br>`backend/app/companion/voice.py` | 素材の口 /device/apps/{id}/data/{path}（GET・HEAD・Range）は置き場 data/companion/apps/<id>/data の中だけ（resolve で外・symlink は拒否）・毎分 600 回まで・監査は 10 分に 1 回。入れるのは管理者の PUT /companion/apps/{id}/data（zip・zip slip 拒否）。素材の目録 /device/apps/{id}/data-index（GET・HEAD・ETag=rev・304。SD の素材の差分更新用に path・size・crc32 を並べた text/plain。同じ置き場の読み取りだけで新しい出口・外への通信は無い。入れ替えのとき appdata.import_zip が data/companion/apps/<id>/data-index.txt を原子的に作り、無い・古いときは初回の要求で作る。取得の制限は素材と同じ枠）。M5OS の ELF は /device/apps?board=<機種>&kind=m5os で見える。GET /device/apps/{id}/elf は登録した機種・SHA と機器の鍵が揃う時だけ、検証済み ELF を配信（URL は同じ AONEXIS 内、private/no-store、Content-Encoding identity・正確な Content-Length、別機種や旧版へ落とさない）。機器の鍵（Bearer）は /companion/device/* だけ。会話・設定・ファイル・端末の API は Cookie のセッションしか見ないので通らない。機器の会話は機器ごとに 1 つで、アシスタントの会話の本体をそのまま使う（道具の配り方・Web 検索・ナレッジ・OpenCode への引き継ぎ・秘密の会話の扱い・記憶が同じ。道具の表で狭めず、機器だけ緩めもしない）。同じ会話をアシスタントの画面でも読める。承認の要る操作（OpenCode の許可）は機器で勝手に実行せず、「はい／いいえ」の発話か機器のボタン（/device/approve）で答えてから chat_persist.reply_opencode_permission で実行する（今回だけ・「常に」は機器から選べない）。約 40 秒で終わらない仕事は受け付けを返して裏で続け、終わったら status の unread で知らせる。行き先は既定で offline.local_target のローカル。機器ごとの「使う LLM」（companion/llm.py。GET /device/models・PUT /device/model・画面の PUT /companion/devices/{id}/model）で選べ、その機器だけに効く（AONEXIS 全体・アシスタントの既定・他の機器は変えない。一覧は画面のモデルの札と同じ workflows/router.build_model_choices）。機器ごとの「読み上げの声・速さ」（companion/voice.py。GET /device/voices・PUT /device/voice・POST /device/voice/sample・画面の PUT /companion/devices/{id}/voice）も同じで、その機器だけに効き（全体の TTS 設定 speech-engines.json・アシスタントの読み上げは変えない）、声の一覧・速さの範囲は Models の TTS と同じ speech/settings、合成できなければ全体の既定の声で合成し直す。秘密の印が付いた会話も機器へ返し続けてよい（利用者 2026-12-05。行き先は既定でローカルの LLM）。秘密の会話ではクラウドを選んでいても手元に落とし（llm.route_for と _start_send の offline.local_target）、返事に「手元のモデルで答えます」を添える。秘密の会話の外部の調査・OpenCode の断ち方はアシスタントと同じ（機器だけ緩めない）。診断（diag.py。機器ごとに直近 50 件）と画面の写し（PNG 1 枚）は data/companion の中だけで、読めるのは管理者の Cookie の API（read_device 1 つ）。ファームウェア（OTA）は data/companion/firmware から機器の鍵で配る（sha256 つき）。ランチャー自身の更新も同じ置き場（kind=launcher・機種別）から GET /device/launcher（版・大きさ・sha256・url）と /device/launcher/firmware（GET・HEAD・Range・Content-Length・identity）で配る（2026-12-08・登録は管理者の PUT /firmware?kind=launcher&board=）。監査は機器ごと（話した内容は入れず長さだけ） |
| `companion-device-web` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） | 公開インターネット（Web・学術・フォーラム） | egress | 機器の会話からの Web 検索・ページの取得（時計で天気などを聞いたとき。アシスタントの会話の本体が配る web_search・read_page。機器専用の道具の入り口は作らない） | `confidential` `ssrf_guard` `local_only` | `backend/app/companion/talk.py`<br>`backend/app/workflows/research_tools.py` | 秘密の印の会話は Web の道具を渡さず、通信の直前の ensure_external_allowed も止める（アシスタントと同じ）。検索語はモデルが作る短い語（会話の文をそのまま入れない指示は research_tools.guidance）。取得した文は資料として扱う |
| `companion-device-noesis` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） | Noesis | api | 機器の Noesis のニュース（今週の流れのカード）と要約の読み上げ・知識の地図（物とその近い隣を 466×466 の PNG に描く）。News の画面と同じ news/noesis_view（hub_route.read）で読む | `auth` `confidential` | `backend/app/companion/news.py`<br>`backend/app/companion/kgmap.py`<br>`backend/app/companion/router.py`<br>`backend/app/news/noesis_view.py` | 機器の鍵（Bearer）の /companion/device/news・kgmap だけ（利用者 2026-12-05「Noesis のニュースとか、地図とか見られない？」）。読むだけ（GET /station・/items/{id}・/graph/seeds と、Noesis が読むだけと決めた POST /graph/neighbors・/retrieve/seeds）・confidential=false・非公開の行・辺は落とす（資料の区分は既存どおり）。新しい通信の道は作らない（ext-news-hub-link の 1 本）。LLM・クラウドへは渡さない。地図は手元の Pillow とシステムの日本語フォントで描く（外から取得しない）。読み上げは機器の会話と同じ手元の TTS |
| `asst-knowledge-tools` | AI アシスタント（チャット） | ナレッジ・特許・規格 | api | AI アシスタントの知識の道具（search_knowledge・添付・特許の AI 支援・自動保存）。検索は context.search_and_build（組み立て専用）→ documents / unified_search → 資料の関所 access_gate | `confidential` `local_only` | `backend/app/workflows/chat_persist.py`<br>`backend/app/workflows/chat_tools.py`<br>`backend/app/knowledge/context.py`<br>`backend/app/knowledge/documents.py`<br>`backend/app/knowledge/access_gate.py`<br>`backend/app/security/chat_local.py`<br>`backend/app/security/caller_tier.py` | 呼び手の区分は caller_tier（この PC の確認済みユニット・home_lan の手元のノード＝ローカル／それ以外＝外部）。ローカルは守る資料も引き（意味検索も使う。埋め込みがローカルのときだけ）、読んだら会話に鍵を付ける。自分の案件・アイデアは鍵のある会話だけ。外部のモデルの会話は守る資料が出ない。鍵の会話で外部のモデルを選ぶと置き換えず 409（chat_local.require_local_choice）。並べ方は串刺し検索と同じ式（unified_search.score_pool: 合算の順位＋並べ直し＋問いの性格）で、関所を通った行の順番だけを変える（2026-12-26）。Noesis の行も unified_search の入口（noesis_rows）で、手元の検索と並べて引く。 |
| `asst-memory` | AI アシスタント（チャット） | ナレッジ・特許・規格 | api | AI アシスタントの記憶（会話から作る・system へ注入する。ローカル LLM だけで作り、秘密・特許の流れは protected） | `confidential` `local_only` | `backend/app/workflows/chat_persist.py`<br>`backend/app/memory/service.py`<br>`backend/app/memory/store.py` | 記憶は 0 件（最終更新 11/23）。知識の kind=memory へ寄せるかは配線の統廃合 Z1 で決める。作る LLM は手元だけ |
| `asst-opencode-serve` | AI アシスタント（チャット） | OpenCode（serve・実行） | api | AI アシスタントの OpenCode 会話（opencode serve の API。本文・道具の実行・許可の問い合わせ・中断）と、会話のモデルのセッションへの指定 | `auth` `loopback` `approval` `no_secrets` `path_check` `confidential` | `backend/app/integrations/opencode/chat_server.py`<br>`backend/app/integrations/opencode/model_choice.py`<br>`backend/app/workflows/chat_persist.py` | サーバーはプロジェクト×利用者ごと。パスワードは環境変数ファイル（0600）で渡し argv に載せない。権限は controldeck-permission プラグイン。会話のモデルは OpenCode のセッションのモデルへそのまま渡す（使えなければ Models の既定）。外部のモデルは OpenCode への外部送信の許可があるときだけ。秘密の会話は OpenCode を使わず一覧にも外部を出さない。選んだモデルは発言の meta に残る。子エージェントは常に裏で動くので、同じモデルへ流す子は parallel_slots のスロット数までに権限プラグインが断る（child_models。同時 1 の Maya を親と子が取り合って毎回読み直した 2026-12-20 の対策）。子のモデルは設定（child_mode=親と同じ・指定・自動）で別の機械（登録ノード）のモデルへ回せる。経路はゲートウェイ→node_router のまま、秘密は手元のモデルだけ（caller_tier）。順番待ちは live_stats・ノードの使用中数から見てカードに出す |
| `asst-opencode-tui` | OpenCode の TUI（tmux） | Terminal（tmux・PTY） | tmux | OpenCode の TUI を tmux のセッションで開く（--standalone。閉じたら記録だけ残す） | `auth` `path_check` | `backend/app/integrations/opencode/tui_history.py`<br>`backend/app/integrations/opencode/router.py` |  |
| `asst-run-inline` | AI アシスタント（チャット） | Terminal（tmux・PTY） | tmux | 返事のコマンドの「▶ 実行」を、画面の中で実行する（tmux のセッションへ貼る・出力を読む・Ctrl-C・sudo のパスワードを標準入力で渡す） | `auth` `audit` `no_secrets` | `backend/app/terminals/run.py`<br>`backend/app/terminals/manager.py` | 管理者だけ・作った本人のセッションだけ。コマンドの本文とパスワードは監査・ログに残さない（長さと指紋だけ）。パスワードは求められているときだけ送る（409） |
| `asst-runtime-config` | backend（FastAPI） | OpenCode（serve・実行） | file | OpenCode の隔離した runtime config（モデル・ゲートウェイの URL・MCP の橋・識別ヘッダ）を生成して渡す | `no_secrets` `loopback` | `backend/app/integrations/opencode/provider.py` | 利用者のグローバル設定は触らない。MCP のトークンは短命・利用者に結びつく |
| `asst-mcp-bridge` | OpenCode（serve・実行） | MCP の橋（stdio） | mcp | OpenCode が AONEXIS の道具を呼ぶ（stdio の橋が host の MCP へ中継） | `auth` `loopback` | `backend/app/integrations/opencode/addon_mcp_bridge.py` | 橋は権限を持たず、渡された短命トークンで転送するだけ |
| `asst-reports` | OpenCode（serve・実行） | backend（FastAPI） | mcp | 作業結果（画面検査・精密調査・レビュー）を control_deck.report で受け取り画面へ | `auth` `path_check` | `backend/app/integrations/opencode/reports.py` |  |
| `asst-zen-key` | 鍵の保存（暗号化・0600） | 箱の OpenCode（sandbox） | file | OpenCode Zen（無料モデル）の鍵。箱の OpenCode が opencode.ai へ直接つなぐときだけ環境変数で渡す | `no_secrets` | `backend/app/integrations/opencode/zen.py` | Zen はゲートウェイを通らない（外部へ直結）。値は返さず末尾 4 文字だけ |
| `skills-serve-assistant` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | AI アシスタント（チャット） | api | AI アシスタントの会話で、モデルが skill_list（目録）・skill_load（本文）・skill_read（資料 1 つ）を呼ぶ（段 6。範囲に assistant があるスキルだけ） | `path_check` `audit` `local_only` `content_fingerprint` | `backend/app/skills/serve.py`<br>`backend/app/skills/delivery.py`<br>`backend/app/workflows/chat_tools.py`<br>`backend/app/workflows/chat_persist.py` | 台本（scripts/・実行ビット・#!・台本の拡張子）は目録の資料にも出さず skill_read でも読ませない。目録は件数＋最大 20 行。手元のフォルダから入れたスキルはクラウドのモデルへ出さない（ローカルのモデルだけ）。クラウドのモデルへ返す本文・資料は content_guard（守る資料の指紋）へ通し、写しがあれば断る（照合できなければ断る）。本文・資料を返したときだけ監査 skill.use（担い手・会話・スキル・どの道具か）。道具を受け付けないモデルには出さない |
| `skills-serve-workflow` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | Workflow エンジン・Project Lab | api | Workflow の LLM ノード（llm.chat）の設定「スキル」で選んだものの本文だけを system へ差し込む（段 6。範囲に workflow があるスキルだけ。目録・資料・台本は入れない） | `path_check` `audit` `local_only` `content_fingerprint` | `backend/app/skills/serve.py`<br>`backend/app/workflows/nodes.py` | 自動では選ばない（フローは再現できることが大事）。選んだものが使えない・クラウドのモデルへ渡せない・守る資料の写しを含むときは黙って抜かずノードを止める。監査 skill.use |

### AONEXIS の MCP の道具（19 本）

```mermaid
flowchart LR
  mcp_bridge["MCP の橋（stdio）"]
  mcp["AONEXIS の MCP サーバー"]
  workflows["Workflow エンジン・Project Lab"]
  backend["backend（FastAPI）"]
  web["公開インターネット（Web・学術・フォーラム）"]
  knowledge["ナレッジ・特許・規格"]
  news_hub["Noesis"]
  host_systemd["systemd・Podman・ホストの CLI"]
  addons["Add-on（外部アプリ）"]
  skill_store["導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered）"]
  mcp_bridge -->|"mcp-transport (mcp)"| mcp
  mcp -->|"mcp-lab (mcp)"| workflows
  mcp -->|"mcp-work (mcp)"| backend
  mcp -->|"mcp-machine-files (mcp)"| backend
  mcp -->|"mcp-report (mcp)"| backend
  mcp -->|"mcp-ui-check (mcp)"| backend
  mcp -->|"mcp-research (mcp)"| web
  mcp -->|"mcp-knowledge (mcp)"| knowledge
  mcp -->|"mcp-noesis (mcp)"| news_hub
  mcp -->|"mcp-board (mcp)"| news_hub
  mcp -->|"mcp-patent (mcp)"| backend
  mcp -->|"mcp-research-store (mcp)"| knowledge
  mcp -->|"mcp-diagnostics (mcp)"| backend
  mcp -->|"mcp-ops (mcp)"| host_systemd
  mcp -->|"mcp-contract (mcp)"| backend
  mcp -->|"mcp-project-grants (mcp)"| addons
  mcp -->|"mcp-project-cast (mcp)"| backend
  mcp -->|"mcp-addon-tools (mcp)"| addons
  skill_store -->|"skills-serve-mcp (mcp)"| mcp
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `mcp-transport` | MCP の橋（stdio） | AONEXIS の MCP サーバー | mcp | MCP の入口（list_tools・call_tool）。権限ごとに見せる道具を絞る。端末と Claude Code・Codex は ./deck.sh addon（addons/tool_cli.py）から | `auth` `approval` `audit` | `backend/app/addons/agent_mcp.py`<br>`backend/app/addons/tokens.py`<br>`backend/app/addons/tool_cli.py` |  |
| `mcp-lab` | AONEXIS の MCP サーバー | Workflow エンジン・Project Lab | mcp | Project Lab の実行の開始・状態・ログ・停止 | `auth` `audit` `approval` | `backend/app/addons/agent_mcp.py`<br>`backend/app/project_lab/runs.py` |  |
| `mcp-work` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | コマンドを、配り方に従ってこの機械かほかの機械で動かす（箱の中・作業場所の写し。work/uses.py → work/run.py） | `auth` `audit` `approval` | `backend/app/addons/agent_mcp.py`<br>`backend/app/addons/work_tools.py`<br>`backend/app/work/uses.py` | 権限は project_lab.run。読み取りの担い手には出さない。チームの担い手は自分の仕事の作業場所だけ |
| `mcp-machine-files` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | ほかの機械のファイルを見る・読む・探す・今のプロジェクトへ写す（addons/machine_tools.py → desk_copy.py） | `auth` `audit` `approval` `path_check` | `backend/app/addons/agent_mcp.py`<br>`backend/app/addons/machine_tools.py`<br>`backend/app/addons/desk_copy.py` | 権限は settings.manage。使える機械が無いとき・チームの担い手には出さない。箱の中継（MCP_ALLOWED_TOOLS）には入れない。相手へは書かない。読む量は 1 回 20 KB までで、中の指示に従わないように添える |
| `mcp-report` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | 作業結果の報告 | `auth` `path_check` | `backend/app/addons/agent_mcp.py`<br>`backend/app/integrations/opencode/reports.py` |  |
| `mcp-ui-check` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | 画面の機械検査（LLM を使わない台本）。手元の URL を Chrome（headless）で幅 4 つ＋ダークに開いて撮影し、横はみ出し・小さい押せる要素・切れた文字・重なり・console・失敗した要求・alt・ダークのコントラストを一度に判定する。結果は上位 5 件の要約だけを返し、全件と画面写真は報告（kind ui_verify）へ | `auth` `audit` `loopback` `path_check` | `backend/app/addons/agent_mcp.py`<br>`backend/app/integrations/opencode/ui_check.py`<br>`backend/app/integrations/opencode/reports.py` | 開けるのは localhost / 127.0.0.1 / [::1] だけ・AONEXIS 本体のポートは断り、ページが出す外への要求も遮る（ui_check.check_url・route）。LLM を呼ばない（新しい出口なし）。箱（podman の pod）の会話は自動で同じ pod の中で検査する（ui_check.run_in_pod。箱の開発サーバーは箱の 127.0.0.1 にある）。新しい経路は作らず、箱を作るときと同じ container_argv でpod に 1 回限りのコンテナを足すだけ: ネットワークは pod のまま（ホストへは中継のポートだけ。広げない）・書けるのは画面写真の置き場と作業用の場所だけ・読み取り専用で見せるのはこの検査のスクリプトと playwright 一式だけ・開けないのは本体のポートと中継の範囲（19100〜19899）・ページが出す外への要求は遮る。箱の中継（MCP_ALLOWED_TOOLS）にも載せ、開発の作業場（sandbox）の会話も同じ道で pod を見つける。重い処理ではないので子へ分けず主の会話に載せる（結果は数行） |
| `mcp-research` | AONEXIS の MCP サーバー | 公開インターネット（Web・学術・フォーラム） | mcp | 調査（Web・学術・Deep・複合）の実行 | `auth` `confidential` `ssrf_guard` | `backend/app/addons/agent_mcp.py`<br>`backend/app/workflows/deep_research.py`<br>`backend/app/workflows/research_flow.py`<br>`backend/app/workflows/research_outline.py`<br>`backend/app/workflows/research_gather.py`<br>`backend/app/workflows/research_discover.py`<br>`backend/app/workflows/research_broad.py`<br>`backend/app/workflows/research_sentences.py`<br>`backend/app/workflows/research_match.py`<br>`backend/app/workflows/research_judge.py`<br>`backend/app/workflows/research_check.py`<br>`backend/app/workflows/research_verify.py`<br>`backend/app/workflows/research_numbers.py`<br>`backend/app/workflows/research_quality.py`<br>`backend/app/workflows/research_tools.py` | 外部へ出る調査。秘密の会話・オフライン指定では出口で止まる。Deep Research の流れは 1 本（2026-12-25。workflows/research_flow.py）: 計画 → 集める → 新しい言葉と足りない観点を見つける → もう一度集める → 書く → 確かめる。調べる量は深さ（しっかり・とことん）と結果の形（自動・表・つながりの図）の表 workflows/research_budget.py で決め、古い指定は workflows/research_levels.py が読み替える（設定では変えない）。検索 1 本ごとに台帳（BudgetLedger）から引き、明示した上限（max_search_calls・max_rounds）を超えない。設定 dr_plan_confirm（既定 切）は計画をチャットに見せ、続ける・直す・やめる（workflows/research_plan_confirm.py）。progress の段名と LLM の呼び出し数（research.stage_log・research.llm.by_role）を残す。書く（research_broad・research_sentences）: 資料を文に分けて番号を付け、書き手に文の番号まで指させる。観点は models_mgmt/parallel_slots.free_slots の本数で同時に書く。確かめる（research_check）: 書けた観点から照合する。数値は単位を揃えて決定論で再計算（比・dB・表皮深さ。research_verify・research_numbers）し、根拠の文だけで言い切れる主張は決まりで済ませ（research_match）、残りだけ LLM に短く聞く（research_judge）。支持されない文は本文から外し（LLM に書き直させない）、確かめていない文は件数を冒頭で知らせ、重大な誤りが残れば「要確認」で確定しない。時間は表の上限と設定 research:limits の verify_minutes の短い方。照合の段は検索を足さない。LLM は呼び出し元が渡したモデルだけ（新しい出口なし） |
| `mcp-knowledge` | AONEXIS の MCP サーバー | ナレッジ・特許・規格 | mcp | ナレッジの検索（つないでいれば Noesis の公開の行も横断で足す） | `auth` `confidential` | `backend/app/addons/agent_mcp.py`<br>`backend/app/knowledge/unified_search.py`<br>`backend/app/knowledge/federated.py`<br>`backend/app/knowledge/access_gate.py` | 中身は串刺し検索のエンジン（search-unified。外部＝consumer cloud 扱いで access_gate を通る。守る資料・案件・アイデアは出ない）。件数＋最大 5 行と上位の骨格。Noesis へは用途 noesis_query の表に従って問う（既定は問う。検索語は検査しない）。返すのは公開・AI 利用可の行だけ |
| `mcp-noesis` | AONEXIS の MCP サーバー | Noesis | mcp | Noesis（ハブ）を探す・読む・変化と食い違いを見る道具 3 本（旧 news_knowledge を吸収）。記事・物・出来事の短い一覧→ref で中身→物の変化・食い違い（出どころ違いで値が違う組。LLM なし・件数＋最大 5 行）と条件つきの数値 | `auth` `confidential` | `backend/app/addons/agent_mcp.py`<br>`backend/app/knowledge/noesis_tools.py` | MCP の相手のモデルは分からないので公開の区分だけ（行ごとに区分と protection を検査）。見張りの一覧・好み・調査の記録・金庫の分野は出さない（見張りの変化は notify-noesis-watch のローカルの仕事だけが引く）。ハブへは読む API だけ（LAN）。件数・大きさに上限。今後も公開用の道具のまま。鍵つきローカル LLM 専用の Noesis アクセスに流用しない |
| `mcp-board` | AONEXIS の MCP サーバー | Noesis | mcp | 分散の掲示板（Noesis が正本）の道具 4 本: board_post（送り箱へ書く）・board_read（件数＋最大 5 行・他の担い手の書き込みは信頼しない資料の印）・board_ask（質問・期限と既定の動き）・board_claim（仕事の取得・延長・状態） | `auth` `confidential` `no_secrets` | `backend/app/addons/agent_mcp.py`<br>`backend/app/board/tools.py`<br>`backend/app/board/guard.py`<br>`backend/app/board/outbox.py`<br>`backend/app/board/pitfalls.py`<br>`backend/app/board/events.py`<br>`backend/app/board/heartbeat.py`<br>`backend/app/board/scope_guard.py`<br>`backend/app/board/scope_hook.py`<br>`backend/app/board/swarm_claim.py`<br>`backend/app/board/run_record.py`<br>`backend/app/board/settings.py` | 書く前に判定シート（policy_sheet）を読むだけで区分を決める（公開で守る資料でなく Noesis へ送ってよいものだけ・区分が分からなければ書かない）・本文を守る資料の指紋（content_guard）と秘密らしい値の検査に通す・照合できなければ断る。つまずきの台帳（段 2）: 関門・試験の台帳・訂正・マージ後の直しの出来事を指紋（型＋場所＋正規化した文）つきの stumble にして同じ送り箱・同じ関所で送り（board/pitfalls.py・news_loop から 1 日 1 回・揺れの失敗は入れない・./deck.sh pitfalls ingest）。引くのは関門の添え書き（pitfalls hint）だけで、Noesis の GET /board/pitfalls（完全一致・同じファイルだけ）を読み、同じ指紋で直し済みの物を最大 2 行。MCP の道具 board_pitfalls は 2026-12-05 に廃止（定義が毎回文脈を食う割に使われなかった）。添え書きの効果は ./deck.sh pitfalls rate が関門の台本の記録（pitfall-hints.tsv）から出す。段 1 の残り: 担当範囲の外の編集は箱の Claude の PreToolUse hook（board/scope_hook.py・--settings）・OpenCode の権限プラグイン・実行後の git 差分の監査（scope_guard.audit）で警告（既定）／止める（settings.scope_mode=block）。Nexarch の swarm は settings.swarm_claim が入のときだけ板の claim_next・期限・延長で取り（board/swarm_claim.py・既定は切＝今のまま）、実行の終わりに環境（env）と費用（cost）を同じ送り箱・同じ関所で板へ書く（board/run_record.py）。仕事の定義（task）と関門の出来事（outcome）は MCP から書けない。送り箱（手元の SQLite・uid で冪等）に溜めて news/hub_link.call の 1 本で正本へ送る（新しい経路なし）。取得は正本の原子的な claim（期限・取得の番号つき）を直接呼ぶ |
| `mcp-patent` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | 特許の道具 2 本（patent_get: 番号で取る＝無ければ取り込む・書誌/要約/独立請求項/課題/解決手段を短く返す、patent_search: 語で探す＝番号・題名・出願人の最大 5 行）。AI アシスタントのチャットの道具 patent_get・patent_search も同じ中身 | `auth` `approval` `audit` `confidential` | `backend/app/addons/agent_mcp.py`<br>`backend/app/knowledge/patent_tools.py`<br>`backend/app/workflows/chat_tools.py` | 取得は既存の道だけ（knowledge/sources の gpatents → Web 収集 fetch.collect〔robots・関所・専用の取り出し〕。外への出口は ext-knowledge-sources）。語で探すのは利用者の承認（approved=true）が要り、承認なしは送らず承認を求める文を返す。承認があっても patents/egress.check（案件の未公開の文章の写し）を通す。秘密の会話（守る資料に触れた会話）では語も番号も外へ出さない。MCP の相手は cloud とみなし守る資料を返さない。監査 patent.search_tool は語でなく長さと承認の有無だけ。件数＋最大 5 行 |
| `mcp-research-store` | AONEXIS の MCP サーバー | ナレッジ・特許・規格 | mcp | 調査と根拠の保存・参照の道具 2 本（research_save: 問い・答え・根拠の資料を調査として知識へ入れる、research_get: 調査と根拠を読む）。AI アシスタントの答えも会話の終わりに同じ入口で自動で入る（設定 auto_save_mode・既定 deep: Deep Research と OpenCode 前の調べものだけ自動で入れ、普通の会話の検索は入れない。all で全部・off で自動なし。利用者の明示の保存はどれでも入る） | `auth` `confidential` | `backend/app/addons/agent_mcp.py`<br>`backend/app/knowledge/research.py`<br>`backend/app/knowledge/intake.py`<br>`backend/app/workflows/chat_persist.py`<br>`backend/app/workflows/research_verify.py`<br>`backend/app/workflows/nodes.py`<br>`backend/app/diagnostics/selftest.py` | 入口は intake の 1 本（種類 research・web_source・判定シートの c-research-bound）。守る資料・守る会話に結び付いた調査と根拠の Web ページは機密・手元の LLM だけ（ai_use=local_only）で、research_get は返さない。根拠の Web ページは URL の指紋で 1 件にまとまり、知識の中に既にある文書は新しく作らず ref で結ぶ。外への取得はしない（調べた結果を入れるだけ）。Deep の結果・OpenCode の依頼の前の調べ（_research_for_code）・MCP の精密調査（mcp-research）・ワークフローの Deep ノードも同じ入口（research.from_chat）で入る（ローカルの情報源 rag・local_code を使ったときは入れない）。主張には id（文の指紋 research.claim_id）を持たせ、検証の原子の sid（元の文の ID）と ID で結ぶ（文字列の近さは sid の無い古い結果だけ）。判定（workflows/research_verify.write_verdicts）は research.set_verdicts だけを通して書き、全ての主張に判定か not_checked（検証の時間の予算を超えた・対象にならなかった）を付ける。結び付き（checks: link・原子・根拠の id）も残す。診断は selftest の「調査の保存と紐付け」 |
| `mcp-diagnostics` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | 診断の情報（ログの要約など） | `auth` `no_secrets` | `backend/app/addons/agent_mcp.py`<br>`backend/app/diagnostics/report.py` |  |
| `mcp-ops` | AONEXIS の MCP サーバー | systemd・Podman・ホストの CLI | mcp | 本番の操作の道具（状態・ログ・資源・履歴・git・健康確認・バックアップ・config・ジョブ・Add-on・ランタイムの読み取りと、unit の再起動・停止・起動・本体と Add-on の更新・前の版へ戻す・ランタイムの起動停止・ジョブを止める）。capability `ops`（読む + 操作）か `ops_read`（読むだけ）の箱だけ | `auth` `approval` `audit` `no_secrets` `loopback` `content_fingerprint` | `backend/app/addons/agent_mcp.py`<br>`backend/app/addons/ops_tools.py`<br>`backend/app/maintenance/self_update.py`<br>`backend/app/maintenance/auto_update.py`<br>`backend/app/maintenance/sandbox_gateway.py`<br>`backend/app/models_mgmt/content_guard.py` | 許可は 3 重: 中継が箱の段階（ops=全部・ops_read=読む道具だけ）に応じて通す・agent_mcp が token の持ち主と箱の一致・箱の段階・settings.manage を確かめる（AI チームの担い手は不可）・unit と版を固定の集合に絞る。操作は成否とも監査（ops.tool）。止める系は dry_run と confirmed_by_user が要る。ログ・履歴・ジョブの出力は redact を通し、ログとジョブの題は content_guard の索引で守る資料に当たる行を伏せる（照合できなければ返さない）。薄い操作は既存の関所を呼ぶだけ（unit = systemctl の許可集合・Add-on の更新 = features/router.start_update_job・ランタイム = models_mgmt/local_llm・ジョブ = jobs/router.cancel_visible_job）。戻した版は自動更新の対象から外す（auto_update の保留。新しい Release か手動の更新で解ける）。守る資料の DB・ファイルを読む道具は第 3 段まで作らない |
| `mcp-contract` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | 道具の契約（引数の仕様）の取得 | `auth` | `backend/app/addons/agent_mcp.py`<br>`backend/app/addons/contract.py` |  |
| `mcp-project-grants` | AONEXIS の MCP サーバー | Add-on（外部アプリ） | mcp | Project のファイルを Add-on へ渡す・Add-on の出力を受ける（許可の付与） | `auth` `path_check` `approval` | `backend/app/addons/agent_mcp.py`<br>`backend/app/addons/execution.py` |  |
| `mcp-project-cast` | AONEXIS の MCP サーバー | backend（FastAPI） | mcp | Project Lab「声と立ち絵」の道具（人物の台帳の取り込み・状態の読み取り・直す依頼・全台詞のまとめての作業）。プロジェクトは token の claims から決める | `auth` `path_check` `audit` | `backend/app/addons/agent_mcp.py`<br>`backend/app/project_lab/cast_tools.py`<br>`backend/app/project_lab/cast_flow.py`<br>`backend/app/project_lab/cast_bulk.py`<br>`backend/app/project_lab/cast_store.py` | 権限は画面の API と同じ（見る・見積り = project_lab.view、取り込み・依頼・開始 = project_lab.run と workflows.run。足りなければ道具が出ず呼んでも 404）。取り込みはプロジェクトの中の .json だけ（safe_relative）。候補を選ぶ・採用・取り消しは道具にしない（画面だけ＝人の確認）。まとめての開始は見積りの人数・行数を引数に要る。重い処理は作業列へ積むだけで、道具の呼び出しは軽い（件数＋最大 5 行）ため子エージェントへ分けず主の会話に載せる。読み取りの担い手には書く 3 本を渡さない。箱の中継（MCP_ALLOWED_TOOLS）には入れない。操作は監査（project_lab.cast.*・via agent_mcp） |
| `mcp-addon-tools` | AONEXIS の MCP サーバー | Add-on（外部アプリ） | mcp | Add-on が宣言した道具（動的）。名前は Add-on ごと | `auth` `approval` `audit` | `backend/app/addons/agent_mcp.py`<br>`backend/app/addons/execution.py`<br>`backend/app/addons/registry.py` |  |
| `skills-serve-mcp` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | AONEXIS の MCP サーバー | mcp | 箱の外の CLI（Gemini・Grok など）へ、MCP の道具 skill_list・skill_load・skill_read で同じ 3 段を出す（段 6。範囲に mcp があるスキルだけ。相手のモデルが分からないのでクラウド扱い） | `auth` `path_check` `audit` `local_only` `content_fingerprint` | `backend/app/skills/serve.py`<br>`backend/app/addons/agent_mcp.py` | 台本は出さない・手元のフォルダのスキルは出さない・本文は守る資料の関所を通す（assistant と同じ skills/serve.py）。監査 skill.use |

### Nexarch（AI Commander・チーム）（46 本）

```mermaid
flowchart LR
  backend["backend（FastAPI）"]
  console["Nexarch のコンソール（Claude・Codex・OpenCode の CLI）"]
  frontend["画面（frontend / React）"]
  nx_locks["ロックの保存（console-locks.json・0600）"]
  workdir["作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中）"]
  secret_store["鍵の保存（暗号化・0600）"]
  opencode["OpenCode（serve・実行）"]
  cli_box["CLI の箱（Nexarch の Claude・Codex。ネットワークなし）"]
  egress_proxy["外向きの許可リスト proxy（egress_proxy。CLI の種類ごと）"]
  mcp["AONEXIS の MCP サーバー"]
  mcp_bridge["MCP の橋（stdio）"]
  board["チームの板（teams.json）"]
  web["公開インターネット（Web・学術・フォーラム）"]
  knowledge["ナレッジ・特許・規格"]
  inference_nodes["推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い）"]
  workflows["Workflow エンジン・Project Lab"]
  gateway["LLM ゲートウェイ（/api/v1/llm/v1）"]
  cli_accounts["CLI アカウントのフォルダ（ログインの鍵が入る）"]
  codedev["CodeDEV（作業場所の置き場。Project Lab・OpenCode・Nexarch が共有）"]
  terminal["Terminal（tmux・PTY）"]
  usage_files["使用率のファイル（usage・Codex の記録）"]
  skill_store["導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered）"]
  backend -->|"nx-console-open (tmux)"| console
  console -->|"nx-console-read (tmux)"| backend
  frontend -->|"nx-console-lock (api)"| backend
  backend -->|"nx-console-lock-store (file)"| nx_locks
  console -->|"nx-console-vanish-watch (tmux)"| backend
  backend -->|"nx-console-restore (tmux)"| console
  backend -->|"nx-resume-inject (tmux)"| console
  backend -->|"nx-team-inject (tmux)"| console
  backend -->|"nx-team-checks (subprocess)"| workdir
  backend -->|"nx-team-retry-inject (tmux)"| console
  backend -->|"nx-team-run (subprocess)"| workdir
  secret_store -->|"nx-team-zen (file)"| opencode
  backend -->|"nx-team-box (subprocess)"| cli_box
  cli_box -->|"box-egress (relay)"| egress_proxy
  cli_box -->|"box-relay-cli (relay)"| mcp
  backend -->|"nx-team-git (subprocess)"| workdir
  backend -->|"nx-team-handoff-inject (tmux)"| console
  backend -->|"nx-team-leader-run (subprocess)"| workdir
  mcp_bridge -->|"nx-team-leader-mcp (mcp)"| board
  mcp_bridge -->|"nx-team-worker-mcp (mcp)"| mcp
  mcp_bridge -->|"nx-team-swarm-tools (mcp)"| board
  backend -->|"nx-team-swarm-capacity (api)"| backend
  mcp_bridge -->|"nx-team-leader-research-web (egress)"| web
  mcp_bridge -->|"nx-team-leader-research-knowledge (api)"| knowledge
  backend -->|"nx-team-worktree-merge (subprocess)"| workdir
  backend -->|"nx-team-box-outputs (file)"| workdir
  backend -->|"nx-team-box-inputs (file)"| workdir
  mcp -->|"nx-team-assistant-request (mcp)"| board
  backend -->|"nx-team-remote (egress)"| inference_nodes
  inference_nodes -->|"nx-team-lent (gateway)"| backend
  frontend -->|"nx-team-machines (api)"| backend
  workflows -->|"nx-team-draft-llm (gateway)"| gateway
  frontend -->|"nx-team-conversation-card (api)"| backend
  cli_accounts -->|"nx-team-models (file)"| backend
  backend -->|"nx-team-role-console (tmux)"| console
  frontend -->|"nx-team-handoff-choose (api)"| backend
  backend -->|"nx-team-root (file)"| workdir
  backend -->|"nx-team-inputs (file)"| workdir
  backend -->|"ws-auto-project (file)"| codedev
  backend -->|"nx-automation-inject (tmux)"| terminal
  backend -->|"nx-team-board (file)"| board
  console -->|"nx-team-watch (tmux)"| board
  console -->|"nx-claude-usage (file)"| usage_files
  usage_files -->|"nx-codex-usage (file)"| backend
  backend -->|"nx-accounts (file)"| cli_accounts
  skill_store -->|"skills-deliver-box (file)"| cli_box
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `nx-console-open` | backend（FastAPI） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | tmux | コンソールを開く（CLI の実行ファイル名だけ。アカウントの環境変数はフォルダのパスだけ） | `auth` `audit` `path_check` `no_secrets` | `backend/app/commander/consoles.py`<br>`backend/app/commander/accounts.py` | 利用者の入力はコマンドに混ぜない。ログインは利用者がコンソール内で行う |
| `nx-console-read` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | backend（FastAPI） | tmux | 画面の読み取り（capture_text）。状態の判定・報告の取り込み | `auth` | `backend/app/commander/status.py`<br>`backend/app/commander/consoles.py`<br>`backend/app/commander/team_watch.py`<br>`backend/app/commander/teams.py`<br>`backend/app/commander/resume.py`<br>`backend/app/terminals/manager.py` | LLM を使わず正規表現で読む |
| `nx-console-lock` | 画面（frontend / React） | backend（FastAPI） | api | コンソールの鍵（ロック）の付け外し・一括で閉じる。鍵のかかったコンソールは 409 で閉じられない | `auth` `audit` | `backend/app/commander/router.py`<br>`backend/app/commander/locks.py`<br>`backend/app/terminals/router.py` | 外すのは画面（terminal.use）の操作だけ。AI・MCP へは公開しない（道具は足していない）。閉じる経路（Terminal・Nexarch・一括）は streams.close_session より前に断る |
| `nx-console-lock-store` | backend（FastAPI） | ロックの保存（console-locks.json・0600） | file | ロックしたコンソールの情報（cli・account・cwd・label・model・effort・owner）の保存。tmux が消えた後も残す | `no_secrets` `audit` | `backend/app/commander/locks.py` | 0600・置き換えで書く。鍵の値は 1 つも入らない（label・cli・アカウント名・作業フォルダのパスだけ） |
| `nx-console-vanish-watch` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | backend（FastAPI） | tmux | 見回り（既存の resume の 60 秒ごと）: ロックしたコンソールの tmux セッションが外から消えたら検知（監査・通知） | `audit` `no_secrets` | `backend/app/commander/locks.py`<br>`backend/app/commander/resume.py` | tmux の確認（has-session）に失敗しても消失と扱わない。dead pane はセッションが残っているので消失ではない |
| `nx-console-restore` | backend（FastAPI） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | tmux | 消えたロックのコンソールを同じ cli・account・作業フォルダ・label・model・effort で開き直す（続きから: Claude --continue・Codex resume --last・OpenCode は既存の再開） | `audit` `path_check` `no_secrets` | `backend/app/commander/locks.py`<br>`backend/app/commander/consoles.py` | 作業フォルダは保存した実体のパスを改めて検証。失敗も数えて 10 分 3 回まで・設定で切れる |
| `nx-resume-inject` | backend（FastAPI） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | tmux | 上限からの自動再開「続けてください」を送る（inject_input。Nexarch のコンソールと、普通のターミナルで動く AI の CLI） | `audit` `approval` | `backend/app/commander/resume.py`<br>`backend/app/commander/settings.py` | 送る直前に画面を読み直し、止まったままのときだけ。回数・間隔に歯止め。コンソールごとに止められる |
| `nx-team-inject` | backend（FastAPI） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | tmux | チームのタスクを担当のコンソールへ送る（短い文） | `auth` `audit` | `backend/app/commander/teams.py` |  |
| `nx-team-checks` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | subprocess | チームのタスクの確認のコマンドを担当の作業フォルダで実行し、合否と出力の最後を板へ（LLM なし） | `audit` `path_check` `no_secrets` | `backend/app/commander/team_checks.py` | shell なし・最小の環境（PATH・HOME・LANG）・600 秒・出力は一時ファイル（上限 50MB）。監査ログはコマンドと終了コードだけ |
| `nx-team-retry-inject` | backend（FastAPI） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | tmux | 確認のコマンドが落ちたとき、失敗の出力を付けて担当へ自動で再挑戦を送る（2 回まで。直せなければ blocked と通知） | `audit` | `backend/app/commander/team_checks.py` |  |
| `nx-team-run` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | subprocess | チームのタスクをヘッドレスの CLI（claude・codex・opencode）で 1 回実行し、JSON の行から進み具合・報告・使用量・上限を板へ（LLM なし） | `audit` `path_check` `no_secrets` | `backend/app/commander/team_runner.py` | shell なし・最小の環境（PATH・HOME・LANG など）＋アカウントの設定フォルダ・出力は一時ファイル（上限 50MB）・2 時間で打ち切り・止められる。本文・出力はログに出さない。監査ログは担当・CLI・終了コード・時間・上限かだけ |
| `nx-team-zen` | 鍵の保存（暗号化・0600） | OpenCode（serve・実行） | file | AI チームの担い手が OpenCode（Zen・Go）のモデル（opencode-go/glm-5.3 など）のとき、Zen の鍵を OpenCode へ渡し、OpenCode が opencode.ai へ直接つなぐ | `no_secrets` | `backend/app/commander/team_runner.py`<br>`backend/app/integrations/opencode/zen.py` | ゲートウェイを通らない（外部へ直結。外向きの関所はチームごとに入・切できる＝チームの opencode_egress・全体の設定 pod_egress_gate は切のまま。入なら opencode.ai だけ）。鍵は箱なら 0600 の --env-file（使い終わったら消す）、ホストなら子の環境変数だけ。argv・ログに出さない。コンソール（TUI）では断る（鍵を渡す道が無い）。2026-11-28 本番で GLM をチームに当てようとして欠けが分かった |
| `nx-team-box` | backend（FastAPI） | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | subprocess | Nexarch の担い手・チームリーダーの Claude・Codex は、ネットワークの無い podman の箱で動かす（作業場の写しだけ・ログインの写しだけ・依存は読み取り専用・API キーなし）。箱を切る設定は無い（箱の外で使うならターミナルから開く） | `path_check` `no_secrets` `loopback` | `backend/app/maintenance/cli_box.py`<br>`backend/app/maintenance/box_forward.py`<br>`backend/app/commander/team_runner.py` | 箱は --network none。外へは Unix ソケット 1 本（許可リスト proxy）、AONEXIS へは実行ごとの中継のソケットだけ。data 全体・~/.ssh・gh・他の作業場は見えない（cli_box.guard が起動前に検査）。ログインは .credentials.json・auth.json などの定額のログインだけを実行ごとの HOME へ写し、更新されたら元へ書き戻す。読み取りの担い手は作業場を読み取り専用でつなぐ |
| `box-egress` | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | 外向きの許可リスト proxy（egress_proxy。CLI の種類ごと） | relay | 箱の CLI の外向きの通信の唯一の道。CONNECT の宛先ホストを CLI の種類ごとの許可リスト（Claude: api.anthropic.com・claude.ai・platform.claude.com・console.anthropic.com、Codex: api.openai.com・chatgpt.com・auth.openai.com、OpenCode: opencode.ai、配る仕事の支度: npm・PyPI・crates.io・Go の部品の配布元）と照らし、許可外は 403 で断って記録する | `audit` `no_secrets` `loopback` | `backend/app/maintenance/egress_proxy.py`<br>`backend/app/maintenance/cli_box.py` | 443 だけ・IP 直指定と平文 HTTP は断る・名前の解決結果がすべて公開アドレスのときだけ通す（許可した名前が LAN を指しても断る）・TLS の中身は見ない。断った宛先は egress/denied.jsonl（0600）に残る。計測・エラー送信の宛先は許可しない（箱の環境で出させない）。スキルごとの許可（grants.egress。設計書 9 章）は、そのスキルを渡した実行専用の proxy にだけ足す（全体の PROFILES は変えない・既定は何も足さない） |
| `box-relay-cli` | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | AONEXIS の MCP サーバー | relay | 箱の Claude・Codex が AONEXIS の道具・チームリーダーの口を呼ぶ道（実行ごとの中継を Unix ソケットで）。本物の token は箱の外の中継だけが持つ。ops の道具は作業場に ops を付けたときだけ（既存の仕組み） | `auth` `approval` `no_secrets` `loopback` | `backend/app/maintenance/sandbox_gateway.py`<br>`backend/app/maintenance/cli_box.py`<br>`backend/app/commander/team_runner.py` | 担い手は MCP_ALLOWED_TOOLS だけ、リーダーはリーダーの口だけ（それ以外のパスは 403）。箱から来た Authorization は捨てる |
| `nx-team-git` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | subprocess | 上限で止まった担当の作業フォルダの変更（git status --short・git diff --stat）を引き継ぎの本文のために読む | `path_check` `no_secrets` | `backend/app/commander/team_runner.py`<br>`backend/app/commander/team_dispatch.py` | shell なし・引数は固定・15 秒・読むだけ。git が無い・リポジトリでなければ省く |
| `nx-team-handoff-inject` | backend（FastAPI） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | tmux | 上限で止まったタスクを次の候補（画面のコンソール）へ、引き継ぎの文を付けて送り直す。待ちのタスクを空いた担当へ自動で送る（配り手） | `audit` | `backend/app/commander/team_dispatch.py`<br>`backend/app/commander/teams.py` | 同時に走らせる数・担い手ごとに 1 つ・担当ファイルの重なり・ローカルの同時の数の決まりの範囲だけ |
| `nx-team-leader-run` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | subprocess | 「頼む」（一文）: 任命されたチームリーダー（claude・codex。OpenCode は箱の外で動くので候補から外した）をヘッドレスで長く走らせる。MCP の nexarch_team だけを渡し、書かせない（claude は dontAsk＋MCP と読む道具だけ・codex は read-only）。上限ならセカンダリで team_status から再開・finish が無ければ最大 3 回再開 | `audit` `path_check` `no_secrets` | `backend/app/commander/team_leader.py`<br>`backend/app/commander/team_runner.py` | token は argv に出さない（claude は 0600 の設定ファイル・codex は環境変数＋env_vars）。本文・出力・token はログに出さない。OpenCode のリーダーは host network で動き 127.0.0.1 の口へ鍵なしで届くので、任命・既定の保存を断り、設定が OpenCode の既存のチームは Codex へ替えて画面に理由を出す（2026-12-20。build_launch も MCP つきの OpenCode を断る） |
| `nx-team-leader-mcp` | MCP の橋（stdio） | チームの板（teams.json） | mcp | チームリーダーが nexarch_team の道具で Nexarch の板を動かす（計画・振り分け・待つ・結果・確認・統合・質問・終わり）。token は実行ごと・チームに縛る・期限つき・loopback だけ | `auth` `loopback` `audit` `no_secrets` | `backend/app/commander/leader_mcp.py`<br>`backend/app/integrations/opencode/addon_mcp_bridge.py` | 道具は team_status・write_plan・research・delegate・wait・read_result・run_checks・fix_checks・integrate・ask_user・wait_answer・report・finish（別の MCP サーバー nexarch_team の道具で、agent_mcp の control_deck.* ではない）。別のチームは触れない。再開後は古い token が使えない。呼び出しの履歴は道具の名前と成否だけ。担い手は段（tier）からコードが決める |
| `nx-team-worker-mcp` | MCP の橋（stdio） | AONEXIS の MCP サーバー | mcp | チームの担い手（opencode・claude・codex）が AONEXIS の MCP の道具（板の読み・ノート・計画の補助）を呼ぶ。token は実行ごと・チームと担当に縛る・期限つき・loopback だけ。作った利用者の権限で動き、作成者が分からない旧チームには付けない | `auth` `loopback` `audit` `no_secrets` | `backend/app/commander/team_runner.py`<br>`backend/app/addons/agent_mcp.py`<br>`backend/app/integrations/opencode/addon_mcp_bridge.py` | 調べる・レビューの担当には読み取りの道具だけを渡し、書き込みの道具はサーバー側でも断る。OpenCode が有効なときだけ付け、local_only のチームはローカルの担い手だけ。token は argv・ログに出さない（0600 の設定・環境変数だけ） |
| `nx-team-swarm-tools` | MCP の橋（stdio） | チームの板（teams.json） | mcp | スウォーム（チームの設定 swarm が入のときだけ）: 担い手が team_split_task で自分の仕事を子の仕事に分けて板へ出す・team_handoff で次の役割へ成果と引き継ぎの本文を渡す。配り手は依存の済んだ子だけを配り、子がそろえば親を統合の仕事として戻す。fanout=N は別々の worktree で N 人が解いて試験とレビューで 1 つを採る | `auth` `loopback` `audit` | `backend/app/commander/team_swarm.py`<br>`backend/app/addons/agent_mcp.py`<br>`backend/app/commander/team_dispatch.py`<br>`backend/app/commander/team_roles.py` | 担い手の token（チームと仕事に縛る）の道だけに出す。深さ 2・1 回 8 個・同じ仕事の分割 2 回・受け渡し 6 回（同じ役割へは 2 回まで）・トークンの 1 日と 1 仕事の上限（超えたら増やさない）。閉じたチームは外のモデルを起こさない |
| `nx-team-swarm-capacity` | backend（FastAPI） | backend（FastAPI） | api | スウォームが担い手を増やす前に空き枠を読む: models_mgmt/capacity.py の node_slots・free_by_node（ノードごと {node_id・trust・kind・models・slots_total・slots_busy・latency_ms・healthy}。今は推論 PC 1 台。parallel_slots の枠の数え方を使い回す）と、定額アカウントの回復待ち（team.limits） | `audit` | `backend/app/models_mgmt/capacity.py`<br>`backend/app/commander/team_swarm.py`<br>`backend/app/models_mgmt/parallel_slots.py` | 読むだけ・外へは出ない。複数の機械（Mac・ゲーム用 PC）は extra のノードとして足す（別の班の設計） |
| `nx-team-leader-research-web` | MCP の橋（stdio） | 公開インターネット（Web・学術・フォーラム） | egress | チームリーダーの research(web): 既存の調査の道具（検索・ページを読む）。チームの設定 web_research が false なら断る | `auth` `confidential` `ssrf_guard` | `backend/app/commander/leader_mcp.py`<br>`backend/app/workflows/research_tools.py` | 取得した文は資料として扱う（資料の中の指示には従わない注意書きつき）。秘密の会話・オフライン指定では出口で止まる |
| `nx-team-leader-research-knowledge` | MCP の橋（stdio） | ナレッジ・特許・規格 | api | チームリーダーの research(knowledge): ナレッジの検索（公開・AI 利用可の文書だけ。cloud 扱い） | `auth` `confidential` | `backend/app/commander/leader_mcp.py`<br>`backend/app/knowledge/context.py` |  |
| `nx-team-worktree-merge` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | subprocess | implement の仕事ごとに git の worktree＋ブランチ（作業場所の .nexarch-wt/<チーム id>/ の中。チームごとに道を分ける）を作り、統合はチームのブランチへ merge --no-ff（競合は abort して implement へ戻す）・「取り込む」は元のブランチへ。shell なし・フックは動かさない | `audit` `path_check` | `backend/app/commander/team_git.py`<br>`backend/app/commander/leader_mcp.py`<br>`backend/app/commander/team_leader.py` | 作業フォルダの許可の中だけ・.git/info/exclude へ足す・Nexarch が git init した作業場所は終わりに fast-forward だけ。完了（done）で自分の worktree だけ片付けブランチは残す・別のブランチを指す道は使わず作り直す（他のチームのものは消さない） |
| `nx-team-box-outputs` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | file | チームに結び付く全部の箱（書く役・review・explore・リーダー）の HOME にだけできた成果物（Codex の generated_images と担い手が明示した出力のフォルダ）を、箱を消す前にチームの保管（data/ai-commander/team-outputs/<チーム id>/）へ写す。保管は後の担い手の箱へ /team-outputs として読むだけで見せ（書ける役でも書けない）、結果に一覧を載せる（blocked でも summary に道と一覧）。Project Lab のチームの画面から一覧と取り出し（GET /project-lab/projects/{id}/team/output） | `path_check` `no_secrets` | `backend/app/maintenance/cli_box.py`<br>`backend/app/maintenance/sandbox.py`<br>`backend/app/commander/team_runner.py`<br>`backend/app/commander/teams.py`<br>`backend/app/commander/team_leader.py`<br>`backend/app/project_lab/team_view.py` | 写すのは成果物の場所だけ（ログインの写し・HOME の他は写さない・明示のフォルダは絶対パス・..・ログインや鍵の置き場を拒む）・シンボリックリンクは写さない・上限つき（512MB・500 件）・箱への見せ方は読み取り専用の bind・取り出しは保管の一覧にあるファイルだけ・チームを消すとき保管も消す |
| `nx-team-box-inputs` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | file | 司令塔の依頼（nexarch_team_request）の inputs（ホスト上のファイル・フォルダの絶対パス）を、チームの保管（data/ai-commander/team-inputs/<チーム id>/）へ読み取り専用で写し、全部の担い手・リーダーの箱へ /team-inputs として読むだけで見せる（作業場所・worktree には置かない＝Git に入らない）。依頼文に一覧を足す。許す場所は作業場所の許可の範囲と data の chat-uploads・addon-outputs・team-outputs・knowledge/blobs だけ | `auth` `path_check` `no_secrets` | `backend/app/commander/team_attachments.py`<br>`backend/app/commander/team_leader.py`<br>`backend/app/addons/agent_mcp.py`<br>`backend/app/maintenance/cli_box.py`<br>`backend/app/commander/team_runner.py` | 鍵・.ssh・.config・秘密の置き場（files の拒否の表・cli_box の守る場所）と data のその他は断る・リンクはたどらず写さない・鍵の名前の実体と .git は写さない・上限 200MB・1000 ファイル・20 件。守る資料（knowledge の原本のうち intake の方針が protected）は local_only のチーム（ローカル LLM だけ）にだけ渡す・分からない原本は守る側・local_only は添付後に外せない。区分の無い私物は通る。箱への見せ方は読み取り専用の bind・チームを消すとき保管も消す |
| `nx-team-assistant-request` | AONEXIS の MCP サーバー | チームの板（teams.json） | mcp | AI アシスタントの会話の OpenCode から、その作業場所で依頼書の下書きのチームを作る（走らせない・利用者が会話のカードで確かめて始める）・状態・結果と 1 ファイルの差分・伝言/質問への回答/終わったチームへの追加の依頼（CT1・2026-11-29） | `auth` `path_check` `approval` | `backend/app/addons/agent_mcp.py`<br>`backend/app/commander/team_leader.py`<br>`backend/app/project_lab/team_view.py`<br>`backend/app/commander/team_actions.py`<br>`backend/app/commander/team_roles.py`<br>`backend/app/commander/teams.py`<br>`backend/app/commander/team_summary.py` | 保存先は会話の作業場所そのまま（新しいフォルダを作らない）。チームに会話の番号（origin）を残す（鍵の実行 → 発言の job_id → 会話）。この利用者が作ったチームだけ。回答と追加の依頼は利用者が会話でそう言ったときだけ（道具の説明）。仕事ごとの操作（やり直し・取り下げ・確認の直し・担い手を替える・止める）は nexarch_team_task が既存の処理を呼ぶ。取り込み・チームを閉じるは nexarch_team_finish: confirmed_by_user なしでは内容を返すだけで何も変えない。状態を変える道具は監査に残る。設定（2026-12-20）: nexarch_team_settings（自走度・並列と上限・通知・local_only・data_class など・リーダーのモデル・メンバー）と nexarch_team_roles（役割の担い手）は画面と同じ関数（teams.update_team・set_leader・set_members・team_roles.change_roles）を呼び、会話の鍵は confirmed_by_user の 2 段（無ければ検証して「今の値→新しい値」を返すだけ）。守りの検査（OpenCode をリーダーにしない・守る資料を付けたチームの local_only・RunPod の区分・読むだけの役を書ける役にしない）は同じ関数が効く。チームの担い手の鍵は 404。runpod の費用の設定は画面だけ。会話の LLM へは、その会話のチームの待っている件数と種類（team_summary.conversation_brief・attention の 5 種だけ）を回ごとに差す。司令塔の鍵だけ: 依頼の roles（役ごとの担い手の上書き）・確認なしの設定と役割の変更 |
| `nx-team-remote` | backend（FastAPI） | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | egress | この機械の会話で作った依頼書を、ほかの機械（登録したノード）の Nexarch に任せる: 作業場所の今の姿の束と添えた資料を送り、様子・質問・変更の束・成果物を受け取る（約束は docs/remote-teams.md） | `approval` `audit` `local_only` `confidential` `ssrf_guard` `no_secrets` `path_check` | `backend/app/commander/remote_teams.py`<br>`backend/app/commander/team_machines.py`<br>`backend/app/commander/team_bundle.py`<br>`backend/app/commander/team_attachments.py`<br>`backend/app/commander/team_copy.py`<br>`backend/app/commander/router.py`<br>`backend/app/addons/remote.py`<br>`backend/app/addons/remote_run.py`<br>`backend/app/models_mgmt/nodes.py`<br>`backend/app/models_mgmt/node_wake.py` | 送り先は、利用者が登録し、相手がチームを任せる許可（teams）をした手元の機械（nodes.is_hand）だけ。宛先は {ノードの base_url}/lend/… で、通信は addon-borrow と同じ Link。押すまで何も送らない。鍵・設定・秘密の置き場と守る資料があれば、名前を出して始めない（team_attachments と同じ判定）。守る会話のチームは local_only で頼む。利用者のブランチ・index・作業中のファイル・stash は変えない。受け取る束は信じない: 大きさの上限・verify・fsck・決まった 1 つの ref（nexarch/<チーム>）だけ・.git という名前・外を指すリンク・submodule は断る・フックと持ち込まれた設定は使わない。元のブランチへの取り込みは、この機械の team_git.land |
| `nx-team-lent` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） | backend（FastAPI） | gateway | ほかの機械から Nexarch のチームを受ける: 許可した別の AONEXIS が、選べる担い手を読み、束を送ってチームを始め、様子を待ち、道具（伝言・止める・仕事・役割・設定・閉じる）を動かし、変更の束と成果物を受け取る（/llm/v1/lend/teams…） | `auth` `approval` `audit` `path_check` `no_secrets` `local_only` | `backend/app/commander/lent_teams_router.py`<br>`backend/app/commander/lent_teams.py`<br>`backend/app/commander/team_bundle.py`<br>`backend/app/commander/team_copy.py`<br>`backend/app/commander/team_leader.py`<br>`backend/app/addons/lending.py`<br>`backend/app/models_mgmt/gateway.py` | 鍵と秘密の値は addon-lending と同じ。Add-on とは別の許可（teams・既定は切）が要り、持ち主は許可した管理者（いまの権限で動く）。場所はチームの置き場の .lent/ の下にこちらが決め、相手から道は受けない。動かせるのは自分が頼んだチームだけ・取り込み（land）は受けない・守りの設定は外から変えられない・リーダーと担い手は箱の中だけ。道・アカウントの名前・箱の情報は返さない（team_copy）。許可を取り消すと止める。片付けは受け取りの知らせか 14 日。監査は team.lend.*（依頼の文と差分は残さない） |
| `nx-team-machines` | 画面（frontend / React） | backend（FastAPI） | api | チームを動かす機械（この機械・ほかの機械）の一覧と勧め（GET /commander/team-machines）・既定（PUT /commander/settings/team-machine）・依頼書の札で 1 回ごとの選択（machine）・下書きに付けるプロジェクト（GET /commander/team-projects） | `auth` `audit` | `backend/app/commander/router.py`<br>`backend/app/commander/team_machines.py`<br>`backend/app/commander/settings.py` | terminal.use が要る。ほかの機械が登録・許可されていなければ、選ぶ所を出さない。様子の確認では起こさない |
| `nx-team-draft-llm` | Workflow エンジン・Project Lab | LLM ゲートウェイ（/api/v1/llm/v1） | gateway | OpenCode の箱を作れない機械で、会話の LLM の 1 回の生成（道具なし・JSON の形を指定・壊れていたら 1 回だけ頼み直す）から、Nexarch への依頼書の下書きを作る | `auth` `local_only` `confidential` | `backend/app/workflows/team_draft.py`<br>`backend/app/workflows/chat_persist.py`<br>`backend/app/commander/team_leader.py` | 読むのは会話の文だけ（ファイルは読まない・コマンドは動かさない）。下書きは create_draft_for_assistant の 1 本で作り、利用者が札で確かめて始めるまで走らない。守る会話は会話と同じ関所でローカルの LLM だけ。OpenCode が使える機械では通らない |
| `nx-team-conversation-card` | 画面（frontend / React） | backend（FastAPI） | api | 会話のカード（ConversationTeams）と上の行の判断待ちの印（WaitingTeams）。読み取りは一覧の要約（GET /commander/teams?summary=true・ETag で 304）と GET /commander/teams/attention。操作は Nexarch の画面と同じ API（答える・伝える・止める・再開・取り込む・閉じる・仕事のやり直しと取り下げ）で、道具と同じ関数を呼ぶ。人を待つ 5 種（質問・リーダー停止・仕事の停止・下書きの確認待ち・取り込み待ち）だけを会話に出す | `auth` `audit` | `backend/app/commander/router.py`<br>`backend/app/commander/team_summary.py`<br>`backend/app/commander/team_actions.py`<br>`backend/app/commander/team_leader.py` | 正本は data/ai-commander/teams.json の 1 つ（画面・道具・リーダーが同じ関数）。取り直しは待ちがあれば 8 秒・無ければ 20 秒。SSE は使わない。進行の行・担い手の報告・引き継ぎは会話へ流さず、カードの最新の 1 行と「Nexarch で開く」に留める |
| `nx-team-models` | CLI アカウントのフォルダ（ログインの鍵が入る） | backend（FastAPI） | file | 担い手のモデルと考えるレベルの一覧: codex の models_cache.json（slug と考えるレベルだけ）・ゲートウェイのモデルの一覧・claude は固定の別名。5 分覚える。画面には 1 つの形（ローカル・opencode・openrouter・claude・codex の group と endpoint）で返す（/model-choices・brief B） | `auth` `no_secrets` | `backend/app/commander/models.py`<br>`backend/app/commander/router.py` | auth.json など鍵のファイルは読まない・返さない。外へは何も取りに行かない |
| `nx-team-role-console` | backend（FastAPI） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | tmux | 役割の担い手が画面ありのとき、Nexarch のコンソールを自動で開く（チームの作業場所・役割のモデルと考えるレベルの引数つき） | `audit` `path_check` | `backend/app/commander/team_roles.py`<br>`backend/app/commander/consoles.py` | 実行ファイル名は CLIS の表だけ・モデルと考えるレベルは英数と ._:/#- だけに検証。開ける数は役割の数まで |
| `nx-team-handoff-choose` | 画面（frontend / React） | backend（FastAPI） | api | 引き継ぎ先が無くて止まったタスクへ、画面で選んだ担い手（コンソールとモデル別）で引き継いで再開する。選べばその役割のセカンダリへ足せる | `auth` `audit` | `backend/app/commander/router.py`<br>`backend/app/commander/team_roles.py` |  |
| `nx-team-root` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | file | チームの保存先（Nexarch の設定の team_root）の下へ `<名前>-日時` の作業場所を作る（git init・manifest）。AI アシスタントから作るときは会話の作業場所をそのまま使う | `auth` `audit` `path_check` | `backend/app/commander/settings.py`<br>`backend/app/commander/teams.py`<br>`backend/app/integrations/opencode/projects.py` | 保存先は作業フォルダの決まり（/data1tb・/data2tb の中・realpath・data_dir など禁止）で検証。未設定なら CodeDEV の自動の作業場所 |
| `nx-team-inputs` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | file | チームへ渡す資料（ファイル・フォルダ）を作業場所の .nexarch/inputs へ読み取り専用（0444）の写しとして置き、依頼の全文を .nexarch/request.md へ。worktree には .nexarch のハードリンクと、あれば frontend/node_modules・.venv の相対リンクを渡す（中身は写さない） | `auth` `path_check` `no_secrets` | `backend/app/commander/team_inputs.py`<br>`backend/app/commander/team_leader.py`<br>`backend/app/commander/team_git.py`<br>`backend/app/commander/workdir.py`<br>`backend/app/commander/router.py` | 作業フォルダと同じ決まり（許可ルート・realpath・拒否の場所・リンク逃げ）。シンボリックリンクでの資料の公開はしない・元資料は書かない・件数と大きさに上限 |
| `ws-auto-project` | backend（FastAPI） | CodeDEV（作業場所の置き場。Project Lab・OpenCode・Nexarch が共有） | file | 作業場所の自動作成（nexarch-/team-/chat-日時のフォルダ・git init）と表示名・作成元（.controldeck/project.json） | `auth` `audit` `path_check` | `backend/app/integrations/opencode/projects.py`<br>`backend/app/commander/consoles.py`<br>`backend/app/workflows/chat_persist.py`<br>`backend/app/project_lab/service.py` | フォルダ名は変えない（OpenCode の会話の履歴がパスに結び付く）。表示名だけ変えられる |
| `nx-automation-inject` | backend（FastAPI） | Terminal（tmux・PTY） | tmux | Terminal の automation が対象のセッションへコマンドを送る | `auth` `audit` `approval` | `backend/app/terminals/automation_worker.py`<br>`backend/app/terminals/automation.py`<br>`backend/app/terminals/manager.py` |  |
| `nx-team-board` | backend（FastAPI） | チームの板（teams.json） | file | タスク板（teams.json・0600・置き換えで書き、直前の 1 世代を .bak に残す）の保存と、板への書き込み: 待ちのタスクの割り当て（60 秒ごと＋タスクが終わったとき・上限の方針・中断の回収）、起動時の自動再開（1 時間に 6 回まで・本体の更新の再起動は数えない。続けて失敗したら止めて知らせる。利用者が止めたチームは再開しない） | `auth` `no_secrets` `audit` | `backend/app/commander/teams.py`<br>`backend/app/commander/team_dispatch.py`<br>`backend/app/commander/team_runner.py`<br>`backend/app/commander/team_watch.py`<br>`backend/app/commander/team_leader.py` | 壊れていたら .bak から戻して診断に出す |
| `nx-team-watch` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | チームの板（teams.json） | tmux | 作業中のタスクの担当を 60 秒ごとに見て、報告の取り込み・止まった・上限の印を板へ | `audit` | `backend/app/commander/team_watch.py` |  |
| `nx-claude-usage` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | 使用率のファイル（usage・Codex の記録） | file | Claude Code の statusline が使用率（5 時間・週）と回復の時刻だけを書く | `no_secrets` | `backend/app/commander/statusline.py`<br>`backend/app/commander/usage.py` | ログインの鍵は読まない（statusline の JSON に鍵は入らない） |
| `nx-codex-usage` | 使用率のファイル（usage・Codex の記録） | backend（FastAPI） | file | Codex の sessions の記録（rollout）の最後の rate_limits を読む | `no_secrets` | `backend/app/commander/usage.py` | auth.json など鍵のファイルは読まない |
| `nx-accounts` | backend（FastAPI） | CLI アカウントのフォルダ（ログインの鍵が入る） | file | CLI アカウントのフォルダを作る・消す（既定は一覧から外すだけ）・ログイン済みをファイルの有無で判定・同じアカウントの重複をハッシュで検出（Claude のみ） | `auth` `audit` `no_secrets` | `backend/app/commander/accounts.py`<br>`backend/app/commander/router.py` | 鍵（.credentials.json・トークン）は読まない・返さない。識別子（Claude の .claude.json の oauthAccount.accountUuid だけ。Codex は auth.json を開かないので判定しない）はハッシュにして比べるだけ。メールの生の値は保存・返却しない（画面へは伏せた文字列だけ・起動のとき記録済みの名前から除く） |
| `skills-deliver-box` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | file | 許可したスキルを、箱の Claude（設定フォルダの skills/）・Codex（HOME の .agents/skills/）へ渡す。実行ごとの HOME へ写し、読み取り専用でつなぐ（段 4。Nexarch は役割ごとに選べる） | `path_check` `audit` | `backend/app/skills/delivery.py`<br>`backend/app/maintenance/cli_box.py`<br>`backend/app/commander/team_runner.py`<br>`backend/app/commander/team_roles.py` | 許可の範囲（grants.scope）に cli_box がある・有効・導入時のハッシュと一致するものだけ（合わなければ渡さず自動で無効）。台本を渡さない許可（要確認の既定）は scripts/・実行ビット・#! の先頭・台本の拡張子を除く。frontmatter は仕様の項目だけ（hooks・allowed-tools を落とす）・Claude は disableSkillShellExecution。利用者の ~/.claude・~/.agents へは書かない。監査 skill.use（担い手・実行・スキル） |

### 外部への通信の出口（30 本）

```mermaid
flowchart LR
  backend["backend（FastAPI）"]
  github["GitHub"]
  knowledge["ナレッジ・特許・規格"]
  runtime_provider["内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く）"]
  workflows["Workflow エンジン・Project Lab"]
  openrouter["外部 LLM（OpenRouter ほか）"]
  web["公開インターネット（Web・学術・フォーラム）"]
  assistant["AI アシスタント（チャット）"]
  opencode["OpenCode（serve・実行）"]
  models_mgmt["モデル管理"]
  hf["Hugging Face"]
  pkg_registry["PyPI・npm"]
  news["ニュース機能"]
  google_sdk["Google の公式配布（dl.google.com。Android SDK の cmdline-tools と sdkmanager の取得先）"]
  news_hub["Noesis"]
  backend -->|"companion-apps-github (egress)"| github
  knowledge -->|"knowledge-atlas-llm (gateway)"| runtime_provider
  workflows -->|"ext-flowapp-llm (egress)"| openrouter
  workflows -->|"ext-research-search (egress)"| web
  assistant -->|"ext-assistant-reply-images (egress)"| web
  backend -->|"ext-web-collector (egress)"| web
  opencode -->|"ext-assistant-github (egress)"| github
  workflows -->|"ext-github-research (egress)"| github
  models_mgmt -->|"ext-hf-search (egress)"| hf
  models_mgmt -->|"ext-hf-catalog-details (egress)"| hf
  backend -->|"ext-hf-download (egress)"| hf
  backend -->|"ext-runtime-fetch (egress)"| github
  backend -->|"skills-fetch (egress)"| github
  backend -->|"skills-source-api (egress)"| github
  backend -->|"skills-asset-fetch (egress)"| pkg_registry
  backend -->|"ext-app-health (egress)"| web
  news -->|"ext-news-sources (egress)"| web
  knowledge -->|"ext-knowledge-sources (egress)"| web
  backend -->|"ext-package-updates (egress)"| pkg_registry
  backend -->|"ext-release-update (egress)"| github
  backend -->|"ext-private-addon (egress)"| github
  backend -->|"ext-android-sdk (egress)"| google_sdk
  backend -->|"ext-lean-toolchain (egress)"| github
  backend -->|"ext-box-playwright (egress)"| pkg_registry
  backend -->|"ext-feature-install (subprocess)"| pkg_registry
  backend -->|"ext-news-hub-link (egress)"| news_hub
  knowledge -->|"ext-hub-expand (egress)"| news_hub
  backend -->|"ext-hub-key-seal (egress)"| news_hub
  news_hub -->|"ext-news-hub-llm (gateway)"| runtime_provider
  backend -->|"ext-git-service (subprocess)"| github
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `companion-apps-github` | backend（FastAPI） | GitHub | egress | 時計のアプリ（登録簿 data/companion/registry.json に登録した souten-yd の repo。初期値は ChaosWatch・ChaosHead・コンパニオン・SplashBox・唐揚げダンジョン）の取り込み: 管理者が画面で「確かめる」「登録」「今すぐ確かめる」「最新を取り込む」を押したときと、機器が目録（/device/apps）を問い合わせたとき（アプリごとに 10 分に 1 回まで・同時に 1 本・版が変わったときだけ・機器は 3 秒まで待つ）、許可した repo の最新 Release（機種ごとの <id>-launcher.bin・<id>-cores3-launcher.bin と manifest.json）を取り、機種ごとに sha256 を照合して data/companion/firmware へ機種別に置く。時計はここから LAN だけで、自分の機種（?board=）の版だけを取る（GitHub と直接話さない）。manifest に data（素材の zip の file・size・sha256・root・files・bytes・catalogCrc）があるアプリは、bin の照合の後に素材の zip を一時ファイルへ取り（同じ GITHUB_DOWNLOAD・MAX_ZIP_BYTES まで・素材が今と同じなら取らない）、root の項目だけを展開して数・大きさ・目録 CRC を照合し、置き場を入れ替えてから bin を公開する（公開に失敗すれば置き場を戻す・照合に落ちれば何も変えない）。manifest の icon（32×32 RGB565 の base64＝2732 文字）と color（#RRGGBB）は形を確かめたものだけ版の記録に残し、目録の各項目に付けて返す（形が違えば捨てて警告・取り込みは続く。目録の大きさは 1 アプリ約 2.8KB 増） | `ssrf_guard` `approval` `audit` | `backend/app/companion/apps.py`<br>`backend/app/companion/registry.py`<br>`backend/app/companion/router.py`<br>`backend/app/companion/firmware.py`<br>`backend/app/companion/elf_assets.py`<br>`backend/app/web_collector/egress.py`<br>`backend/app/web_collector/download.py` | manifest の任意の elf は固定名 <id>-<機種>.elf・同じ正式 Release・上限 4MiB・サイズと SHA・Xtensa ELF32 の実行領域・機種の埋め込み印を検査して、従来 bin とは別に保存する。旧機器へは本物の bin（同じ版の ELF は追加情報としてのみ）、kind=m5os には機種別 ELF の行のみ。出口は egress.pinned_get_sync（api.github.com と github.com・.githubusercontent.com だけ・https・リダイレクトの各段も検査・firmware は 4MiB まで）。取る repo は登録簿の repo だけで、登録できる持ち主は registry.OWNERS（souten-yd）の 1 か所・URL は https://github.com/souten-yd/<repo> か souten-yd/<repo> の形だけ（他の持ち主・余計なパス・クエリ・.. は GitHub へ取りに行く前に 422）・id は a-z0-9_- の 12 文字まで（既存・launcher・置き場の名前と重なれば 409）。登録の「確かめる」は最新 Release の API と manifest.json だけを取る（登録簿を変えない）。資産の名前も表の機種ごとの名前か manifest の名指しだけ、URL も repo の Release の下だけ。機種ごとに Release の digest と manifest の sha256 が（あるものは全部）取った本体と一致したときだけ登録し、1 機種でも無い・食い違いは 422（どの機種も登録しない）。取り込みの自動は目録の問い合わせ（機器）と管理者の「今すぐ確かめる」だけ（登録の解除は登録簿から外すだけで、置き場は purge を選んだときだけ消す）。監査 companion.app.register・companion.app.unregister・companion.app.import・companion.app.import_failed・companion.app.auto_import・companion.app.auto_import_failed |
| `knowledge-atlas-llm` | ナレッジ・特許・規格 | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | 技術の体系（Atlas）の処理の係: 本の選別（冒頭の要約と取り込むかの判定）・章ごとの概念と知識の項目の抽出（引用は原文と一字一句照合し、旧単位・旧規格は規則で古さの印）。手元の本は機密・local_only のまま | `confidential` `local_only` | `backend/app/knowledge/atlas_llm.py`<br>`backend/app/knowledge/atlas_worker.py`<br>`backend/app/knowledge/atlas_queue.py`<br>`backend/app/knowledge/atlas_store.py` | LLM はゲートウェイ（runtime_provider の宛先は doc_translate.target_for → require_local_target・local_only=True）だけ。この版にクラウドの道は無い。手元の本（資料集 books ほか）は atlas_queue の台帳（data/knowledge/atlas/ledger.json）から引き、文書の方針（intake.effective_policy）の ai_use・機密を台帳へ写す。prohibited は入れない。結果は AONEXIS の文書の meta.atlas に置き、Noesis へは送らない（atlas_queue は hub_link を使わない。試験が確かめる）。2026-12-13 に国会図書館専用の道〔Noesis の atlas の仕事を借りる・画面の中継 /knowledge/atlas/*〕は削除した。前景（対話・調査）が手元の LLM を使っているあいだは動かない（atlas_llm.wait_idle）。LLM の返事は生のまま保存して再解析できる（atlas_store.save_reply）。測る口: 1 冊ごとの段の時間・LLM の呼び出し数・文字数・項目の数・A で落ちた数・B の印を台帳へ（./deck.sh atlas status） |
| `ext-flowapp-llm` | Workflow エンジン・Project Lab | 外部 LLM（OpenRouter ほか） | egress | 配布したフロー App の LLM ノード（利用者が設定した OpenAI 互換の接続先へ。AONEXIS の外で動く） | `ssrf_guard` | `backend/app/flow_app/bundle/flowapp/runner.py` | 出口は egress.guarded_client（PRIVATE_OK_POLICY）: 手元・LAN の推論サーバーは通し、クラウドのメタデータとリダイレクトは断つ。鍵は配布先の環境変数 FLOW_APP_LLM_API_KEY（AONEXIS の鍵は同梱しない） |
| `ext-research-search` | Workflow エンジン・Project Lab | 公開インターネット（Web・学術・フォーラム） | egress | Web・学術・特許・市場の検索、ページの取得、フォーラム・Reddit の検索 | `confidential` `ssrf_guard` `approval` | `backend/app/workflows/research_tools.py`<br>`backend/app/workflows/external_search.py`<br>`backend/app/workflows/nodes.py`<br>`backend/app/workflows/research_keys.py`<br>`backend/app/workflows/research_flow.py`<br>`backend/app/workflows/research_gather.py`<br>`backend/app/workflows/research_sources.py`<br>`backend/app/workflows/research_budget.py`<br>`backend/app/workflows/research_levels.py`<br>`backend/app/workflows/research_llm.py`<br>`backend/app/workflows/deep_research.py`<br>`backend/app/workflows/chat_router.py` | ensure_external_allowed を通る。秘密の会話・オフライン調査では通信の前に止まる。調査は、利用者が選んだ情報源だけに問い合わせる（学術だけを選んだ調べに Web を足さない）。Web の検索の窓口は、この機械の SearXNG（既定）か RustXNG（2026-12-25・設定で選んだとき。127.0.0.1:29483）。RustXNG が検索サイトの結果の画面（Yahoo! JAPAN・Bing・Mojeek）を読むのは、管理者が設定を入にしたときだけで、検索エンジンの名指しは渡さない。Deep Research の段 2（2026-12-04）: 学術は OpenAlex・arXiv・Europe PMC・DOAJ の検索（external_search.FEDERATED_SOURCES。api.openalex.org・export.arxiv.org・www.ebi.ac.uk・doaj.org。2026-12-25 に Crossref・DBLP・鍵なしの Semantic Scholar を外した）に加え、DOI から open access の本文の場所を引く OpenAlex の works（api.openalex.org・best_oa_location・locations。連絡先なし・DOI の形だけ送る）と、利用者が設定の連絡先（既定は空）を入れたときだけ Unpaywall（api.unpaywall.org・空なら呼ばず、OpenAlex の mailto も付けない。架空の連絡先は送らない）。どれも external_search._client（egress の検査つき）で出る。公開の情報源を使う調べで、情報源に論文があるときの部品（2026-12-25 からの流れは、検索元が返した本文の場所だけを読み、DOI からはまだ引かない）。守る資料・秘密の会話・外部調査の禁止では動かさない（DOI・題名を外へ送らない）。結果の形の「表」（research_compare）と「つながりの図」（research_concepts）は、自分では検索も取得もしない（2026-12-25 に作り替え）。本流が集めて選んだ資料の文から組み、値と関係は本文と同じ照合を通す。表の足りない所は、本流の 2 回目の集めの検索語に混ぜる（検索の本数は増やさない。同じ出口・同じ検査。Web を使えない調べでは足さない）。外へ出ないので、守る資料・秘密の会話でも、手元の資料だけから作れる。Workflow の http.request・ダウンロード・webhook ノードも同じ出口（egress.guarded_client）: 内部のアドレス（ループバック・LAN・メタデータ）と、リダイレクトで内部へ向かう先を断つ。LAN の機器を呼ぶときだけ管理者が設定 egress.lan_allowed_hosts に宛先を書く（ノードの設定・LLM は広げられない） |
| `ext-assistant-reply-images` | AI アシスタント（チャット） | 公開インターネット（Web・学術・フォーラム） | egress | 利用者が依頼した検索結果から返答用の画像を取得 | `confidential` `ssrf_guard` | `backend/app/workflows/assistant_image_sources.py`<br>`backend/app/workflows/research_tools.py`<br>`backend/app/web_collector/egress.py` | 明示された画像検索のみ、この機械の検索の窓口（既定は SearXNG。設定で RustXNG）に渡す。返答用画像の URL は検索結果からだけ使い、guarded_client が各段で公開宛先を検査する。秘密の会話では停止。画像は最大 2 枚、ラスターのみ、各 8 MiB 以下。ブラウザには外部 image URL ではなく会話専用の画像 ID を渡す |
| `ext-web-collector` | backend（FastAPI） | 公開インターネット（Web・学術・フォーラム） | egress | Web 収集（取得・ブラウザ・robots・データ API） | `confidential` `ssrf_guard` | `backend/app/web_collector/egress.py`<br>`backend/app/web_collector/browser.py`<br>`backend/app/web_collector/fetch.py`<br>`backend/app/web_collector/data_api.py`<br>`backend/app/web_collector/robots.py`<br>`backend/app/web_collector/site_policy.py`<br>`backend/app/web_collector/save.py`<br>`backend/app/files/url_save.py`<br>`backend/app/web_collector/patent_pages.py`<br>`backend/app/web_collector/crawl.py`<br>`backend/app/web_collector/crawl_http.py`<br>`backend/app/web_collector/crawl_run.py`<br>`backend/app/web_collector/router.py` | 出口（guarded_client）が内部アドレスを断つ。接続の直前に ensure_external_allowed。サイトの巡回（/api/v1/web-collector/crawls。始めるのは workflows.edit・監査）は crawl_http だけが通信し、同じ origin だけ・サイトごとに 1 件ずつ間隔（既定 2 秒以上）をあけ、200 ページ・深さ 3・400 要求・250 MiB・1 時間の上限（再開をまたいで SQLite に累計）。機械での取得を断っているサイトとページ（robots.txt・Content-Signal の ai-input=no・noindex）は既定で取らない。判定は web_collector/robots の 1 か所〔1 ページは check・巡回は verdict〕。サイトごとの設定（web_collector/site_policy。PUT /web-collector/sites/{host}＝settings.manage・監査。AI の道具には無い）は読み取り・保存・巡回の全部に効き、全体の設定 read_disallowed より優先する。巡回を変えられるのはサイトごとの設定だけで、許しても 10 秒以上の間隔。401/403・429・503・ロボット確認・ログインは設定にかかわらず回避せず止める。停止・再開・取り消しは Job 基盤と同じ道。くり返し（毎日・毎週・毎月）は保守の周期が crawl_run.tick で起こす。集めた物は利用者が選んだとき（または入れ先を決めた巡回の終わりに）、いつもの入口（rag.add_document・reader/register.ingest_file → intake）で Knowledge へ入れる（Google Patents の /patent/ ページは data_api の kind=google_patent として robots.txt を確かめ、同じサイトへ 10 秒以上あけて取り、専用の取り出し patent_pages で書誌・請求項・明細書・引用・ファミリー・法的事象にする。検索画面・内部の検索 API は robots.txt が禁じるので取らない。J-PlatPat・Espacenet・PATENTSCOPE・FreePatentsOnline は規約か 403 で自動取得を断るので取らない）（2026-12-26 robots.txt の関所: 対象はページの本文とファイルの保存。取りに行く前に、どの道も robots.check を 1 回通る〔リダイレクトの各段も。ブラウザの中は CDP の Fetch で、移動の先・JavaScript の移動・フォーム・iframe の HTML を、要求を出す前に止める＝browser.session〕。規則の読み方は robots.allowed の 1 つ〔ニュースの巡回・画像探しも同じ〕。既定では断っているページを読まず status=robots_denied。設定 read_disallowed〔GET/PUT /api/v1/web-collector/settings。変えるのは settings.manage・監査・壊れた値は切〕が入なら通す。ログイン・401/403/429・CAPTCHA・内部アドレス・秘密の会話の決まりは、この設定では変わらない。巡回もこの設定では変わらない。画像の表示・ページの部品・ページの JavaScript が自分で読む通信・先読み〔prefetch〕・公式の API・RSS・http.request と、管理者が許した LAN の機器は対象外。サイトにつながらない・証明書を確かめられないだけのときは http_error〔断られたのとは分ける〕。ファイルの保存は save.save_url だけ〔ファイル画面の URL から保存＝files.save_url の Job・チャットの save_file・Workflow の http.download・Knowledge の URL の PDF〕。.part へ書いて置き換え、失敗・取り消し・遅すぎる相手〔60 秒に 64KB 未満〕で何も残さない。実行ファイルと HTML は保存しない。URL から保存と Knowledge の URL 取り込みの Job は同時に 2 件ずつ〔jobs.limit_active。待つ間は共通の枠を持たず、合わせても枠を 1 つ残す〕） |
| `ext-assistant-github` | OpenCode（serve・実行） | GitHub | egress | OpenCode・Nexarch の GitHub 連携（Git と gh） | `auth` `audit` `confidential` `no_secrets` `ssrf_guard` | `backend/app/integrations/opencode/provider.py`<br>`backend/app/commander/team_runner.py`<br>`backend/app/maintenance/cli_box.py`<br>`backend/app/maintenance/github_bridge.py` | 管理者が許可した箱だけに専用の Unix ソケットを接続する。GitHub の固定ホストへホスト側で認証し、リダイレクトは追わない。Nexarch は公開区分の書き込み担当だけ。 |
| `ext-github-research` | Workflow エンジン・Project Lab | GitHub | egress | GitHub の調査（リポジトリ・Issue の検索） | `confidential` `ssrf_guard` | `backend/app/workflows/github_research.py` |  |
| `ext-hf-search` | モデル管理 | Hugging Face | egress | Hugging Face のモデル検索 | `confidential` `ssrf_guard` | `backend/app/models_mgmt/hf_search.py`<br>`backend/app/models_mgmt/hf.py` | 出口は hf._client(follow=True) = egress.pinned_client（HF のホストの中だけ・次のページの URL もリダイレクトも。トークンを別のホストへ送らない）。以前は素の httpx（follow_redirects=True） |
| `ext-hf-catalog-details` | モデル管理 | Hugging Face | egress | Models の目録のカードを開いたときに、量子化ごとのファイルの大きさを読む（24 時間覚える） | `confidential` `ssrf_guard` | `backend/app/models_mgmt/catalog_details.py`<br>`backend/app/models_mgmt/hf.py` | 出口は hf（guarded transport）。秘密の会話・オフライン調査では止まる |
| `ext-hf-download` | backend（FastAPI） | Hugging Face | egress | モデルの取得（目録・検索からの HuggingFace の metadata 問い合わせと resolve の本体。llama.cpp・Radiance・Sly-Radiance・Strata・Maya の全 5 ランタイムが共通の取得 Job を使い、停止・再開・取り消しも同じ道） | `auth` `audit` `path_check` `ssrf_guard` `confidential` | `backend/app/models_mgmt/hf.py`<br>`backend/app/models_mgmt/maya_s.py`<br>`backend/app/models_mgmt/strata.py`<br>`backend/app/models_mgmt/strata_flash/__init__.py`<br>`backend/app/models_mgmt/strata_flash/__main__.py`<br>`backend/app/models_mgmt/radiance.py`<br>`backend/app/models_mgmt/sly_radiance.py`<br>`backend/app/news/cpu_llm.py` | Mistral 5 Flash は明示した初回ロードで固定版の Strata ソースを GitHub から取得してビルドし、重みは hf.download で取得する。Maya の取得（maya_s._fetch_files）も 2026-11-29 から hf の CLI をやめ、同じ hf._download_file（Range で続きから）を使う。出口は guarded transport（web_collector/egress）: 名前解決→全アドレス検査→検査済み IP へ接続。redirect は自動で追わず各段を https か確認してから追う。metadata の問い合わせ・取得・再開の前に ensure_external_allowed（秘密の会話・オフライン調査では止まる）。量子化のサブフォルダは tree API で全片を列挙し、選んだ量子化だけを取得する。取る前に HF の安全の印（/api/models/<repo>/revision/<rev>?securityStatus=true。同じ egress・同じ ensure_external_allowed）を見て、unsafe なら取らない。取った後・登録の前に security/malware_scan.gate（pickle の import・safetensors/GGUF のヘッダ・LFS の sha256・ClamAV があれば）を通し、危険なら隔離（.quarantine）して登録しない（2026-12-05・docs/design-malware-scan.md）。各ランタイムの最新版の確認（maya_s・strata・radiance・sly_radiance）は egress.pinned_get_sync（GitHub API・Docker Hub の固定ホスト・各段のリダイレクトを検査）。Maya の方向ファイルだけは設定画面の明示 ON で、同じ egress と外部接続の関門を通して固定 revision・公開ハッシュ・Maya の検査・malware_scan.gate を確認する。 |
| `ext-runtime-fetch` | backend（FastAPI） | GitHub | egress | ランタイムの導入物（llama.cpp などの GitHub Releases・SHA256SUMS・本体）と、音声認識・reranker・TTS のモデルの取得（Hugging Face・GitHub・PyPI の固定ホスト） | `ssrf_guard` `confidential` | `backend/app/models_mgmt/release_assets.py`<br>`backend/app/workflows/asr.py`<br>`backend/app/workflows/cpu_reranker.py`<br>`backend/app/speech/supertonic.py`<br>`backend/app/speech/irodori.py`<br>`backend/app/speech/irodori_native.py`<br>`backend/app/speech/updates.py`<br>`backend/app/speech/engine_updates.py`<br>`backend/app/models_mgmt/successors.py`<br>`backend/app/models_mgmt/successor_scan.py`<br>`backend/app/speech/haas15.py`<br>`backend/app/web_collector/egress.py`<br>`backend/app/web_collector/download.py` | ASR・TTS の更新の確認（speech/updates.py。Hugging Face の API・GitHub Releases の API・PyPI の JSON を読むだけ。egress.pinned_get_sync の固定ホスト）と更新（新しい版を別の場所へ取り、サイズと SHA-256 を照合し、本物のモデルを動かして確かめてから入れ替え、動かなければ元へ戻す。取得は asr._download の固定ホスト）。実行部品（sherpa-onnx の PyPI・whisper.cpp のタグと git・irodori-cpu の署名つき Release と GGUF・Irodori-MF のモデル群。speech/engine_updates.py）は、別の場所へ取得・ビルドし、現行と新しい版に同じ入力を通す評価（speech/evaluate.py。手元の TTS で音を作り ASR で聞き直す）に合格したときだけ切り替える。取得先は固定ホスト（egress）で、pip だけは PyPI へ --require-hashes で直接。自動は使われていない間だけ（busy_reasons）。新しい世代（別のリポジトリ。Haas-ja v1.0→v1.5・Parakeet v2→v3 など。models_mgmt/successors.py）は、探してよい作り手（組織名の完全一致。無検閲は白名単だけ）の中を HF の API（読むだけ・egress.HF_HOSTS・1 日 1 回・ディスクに覚える）で探し、形式が同じ ASR だけ評価（judge_asr）に合格したときに入れ替える（旧版は versions/ に残す・画面から消す）。形式が違う物と LLM（models_mgmt/successor_scan.py）は印だけで、自動の取得・入れ替えはしない。Haas-ja v1.5（公式 ONNX）は別のエンジン haas-v15（speech/haas15.py）で、画面の「導入」ボタンのときだけ、公式のコード（third-intelligence/Haas-ASR のコミット固定・raw.githubusercontent.com の固定ファイルをサイズと SHA-256 で照合）と HF のモデル（リビジョン固定）を取り、専用の venv（onnxruntime・numpy と依存。PyPI から版・ハッシュの lock で --require-hashes・wheel だけ。speech/venv_locks.py）で別プロセスのワーカーとして動かす。出口は egress.pinned_client: guarded transport（検査済みの IP へ接続）に加え、リダイレクトの各段も https と許可ホストの中だけ。以前は素の httpx（follow_redirects=True）。llama.cpp の導入物は展開の前に malware_scan.scan_release_archive（ClamAV があれば・公開 SHA256 が無ければ記録）。音声・reranker・TTS は固定 sha256 で照合済み |
| `skills-fetch` | backend（FastAPI） | GitHub | egress | スキルの取り込み（GitHub の commit 固定の tarball。読むだけ。取り込んだものは隔離の置き場へ置き、静的な検査と管理者の許可の後でだけスキルの置き場へ入れる） | `ssrf_guard` `approval` `audit` | `backend/app/skills/fetch.py`<br>`backend/app/skills/registry.py`<br>`backend/app/skills/router.py`<br>`backend/app/skills/sources.py`<br>`backend/app/web_collector/egress.py` | 出口は egress.pinned_get_sync（宛先は github.com → codeload.github.com だけ・https・リダイレクトの各段も検査・上限 80MB）。段 3: 足したスキル（GitHub の URL・ライブラリ）と更新の新しい版もこの取得を通る（commit 固定・SKILL.md のあるフォルダだけ）。以前の registry._clone_git は git を subprocess で直に呼び、この関所を通っていなかった（docs/ISSUES.md）。ref は 40 桁の commit だけ（branch・tag は受けない）。展開は `..`・symlink 経由の書き込み・hardlink を断る。取得を始める操作は管理者（settings.manage）の POST /skills/{id}/intake か目録の導入だけで、監査（skill.intake・skill.approve）に残る |
| `skills-source-api` | backend（FastAPI） | GitHub | egress | スキルの出どころの調べ（GitHub の API の読み取りだけ: branch・tag を commit に直す・木から SKILL.md のあるフォルダを一覧にする・更新の新しい commit の確認。ライブラリの一覧は 1 日覚える） | `ssrf_guard` `approval` `audit` | `backend/app/skills/fetch.py`<br>`backend/app/skills/sources.py`<br>`backend/app/skills/registry.py`<br>`backend/app/skills/router.py`<br>`backend/app/web_collector/egress.py` | 出口は egress.pinned_get_sync（宛先は api.github.com だけ・https・各段の検査・上限 8MB）。中身は取らない（取るのは skills-fetch の commit 固定の archive だけ）。GitHub の API は認証なしで 1 時間 60 回までなので、一覧は 1 日覚え、更新の確認は利用者が押したときだけ（自動では確かめない）。ライブラリの既定は anthropics/skills と obra/superpowers（足す・消すは管理者）。監査 skill.source_preview・skill.library_read・skill.check_update |
| `skills-asset-fetch` | backend（FastAPI） | PyPI・npm | egress | スキルが使う部品（Papercraft の three.js）の取得: npm の registry だけ。最初の 1 回（目録が固定した r187）と、設定のスキルの欄の「更新」を押したときだけ | `ssrf_guard` `approval` `audit` | `backend/app/skills/assets.py`<br>`backend/app/skills/views.py`<br>`backend/app/skills/router.py`<br>`backend/app/skills/registry.py`<br>`backend/app/skills/capture_support.py`<br>`backend/app/web_collector/egress.py` | 出口は egress.pinned_get_sync（宛先は registry.npmjs.org だけ・https・各段の検査・メタデータ 2MB・tarball 40MB）。registry の dist.integrity（sha512）と tarball を照らし、使う 3 ファイル（three.module.js・three.core.js・LICENSE）だけを取り出す。最初の版は sha256 も目録の固定値と照らす（合わなければ置かない）。更新は自動では走らない（管理者 settings.manage が押したときだけ）: 隔離へ取る → 差分（版・大きさ・sha256・変わった行）→ 静的な検査（LLM は使わない）→ 許可で入れ替え。前の版は残し、戻せる。置いた部品は読み取り専用で、渡すときは skills/views.py が雛形の CDN の行を置き場への相対パスへ向けた写しを作る（本体は書き換えない・箱の許可リストに cdn は足さない）。capture_support はネットワークなしの箱を起こして playwright・Chrome・ffmpeg の有無を数えるだけ（何も取得しない）。監査 skill.asset_update・skill.asset_approve・skill.asset_rollback |
| `ext-app-health` | backend（FastAPI） | 公開インターネット（Web・学術・フォーラム） | egress | 管理アプリのヘルスチェック（管理者が設定した http(s) の URL への GET。同じ機械・LAN が普通） | `ssrf_guard` `auth` | `backend/app/applications/health.py`<br>`backend/app/web_collector/egress.py` | 出口は egress.guarded_sync_client（PRIVATE_OK_POLICY）: LAN・ループバックは通すが、クラウドのメタデータ（169.254.x.x）へは出ない。リダイレクトは辿らない |
| `ext-news-sources` | ニュース機能 | 公開インターネット（Web・学術・フォーラム） | egress | ニュースの取得（RSS・ページ・Google ニュース・画像） | `ssrf_guard` | `backend/app/news/sources.py`<br>`backend/app/news/probe.py`<br>`backend/app/news/gnews.py`<br>`backend/app/news/images.py`<br>`backend/app/news/sourcemgr.py` | 公開情報だけ。出口は guarded_client。一覧の巡回と、記事のページからの画像探しは robots.txt を確かめる〔判定は web_collector/robots。巡回が従うのはサイトごとの設定だけで、read_disallowed では変わらない〕 |
| `ext-knowledge-sources` | ナレッジ・特許・規格 | 公開インターネット（Web・学術・フォーラム） | egress | 特許・論文の公開データ（EPO・USPTO・特許庁）と米国政府の公開規格（FAA・DoD）の取り込み | `ssrf_guard` `no_secrets` | `backend/app/knowledge/sources.py`<br>`backend/app/knowledge/public_standards.py`<br>`backend/app/web_collector/public_standards.py` | キーは暗号化して保存。取り込んだ文書は既定で confidential。（2026-12-26: 資料の URL 取り込みは、URL が PDF なら原本を Web 収集の save.save_url で知識の一時の置き場へ取り、端末から送った PDF と同じ ingest_resume.pdf_runner〔reader/register.ingest_file・入口 intake〕へ渡す。PDF かどうかは、本文の取得 1 回の先頭で見分ける〔fetch.collect の stop_at_pdf〕。普通のページを 2 回取らない。原本の取得は全体で 10 分まで。呼び手の無かった論文の PDF の取得〔reader/paper_fetch・fetch.fetch_pdf〕は消した）（2026-12-02: 鍵なしの gpatents を足した。番号は Web 収集の fetch.collect〔robots・関所・専用の取り出し〕へ、語は検索エンジン research_tools.engine_search〔site: の /patent/〕で番号を探してから同じ道へ。別の取得の道は作らない。外へ出る語の確認は patents/router の _guard_query が取得の前に 1 回。2026-12-02: 米国政府の公開規格 faa（faa.gov の AC・Order）と assist（ASSIST-QuickSearch の配布区分 A）を足した。取得は web_collector/public_standards.py〔egress・許可ホスト 2 つ・robots・同じサイトへ 10 秒以上・403/429 は止める〕、登録は knowledge/standards.register（instrument=us_gov_public・standards_license の faa/dod・DoD は配布区分 A だけ・輸出管理/CUI の印は登録しない）、抽出と再構成は既存の ingest_pdf、要約・適用範囲はローカルのモデルだけ〔knowledge/public_standards.py〕） |
| `ext-package-updates` | backend（FastAPI） | PyPI・npm | egress | pip・npm の更新の確認（公開情報を読むだけ） | `ssrf_guard` | `backend/app/features/package_updates.py` |  |
| `ext-release-update` | backend（FastAPI） | GitHub | egress | AONEXIS・Strata・機能の Release の確認と取得（許可したホストだけ・署名・ハッシュの検証） | `ssrf_guard` `audit` `approval` | `backend/app/features/release_bundle.py`<br>`backend/app/maintenance/self_update.py`<br>`backend/app/maintenance/release_check.py`<br>`backend/app/maintenance/auto_update.py`<br>`backend/app/models_mgmt/strata.py`<br>`backend/app/web_collector/egress.py`<br>`backend/app/web_collector/download.py`<br>`backend/app/web_collector/github_api.py` | 本番の更新は承認待ち・Job 待ちがある。確認・取得は egress.pinned_get_sync / pinned_stream_sync（https・許可ホストだけ、リダイレクトの各段も検査、検査済みの IP へ接続、秘密の会話では止まる）。以前は urlopen で最後の URL だけを見ていた。api.github.com への問い合わせは web_collector/github_api.get_sync の 1 か所（同じ URL の返事をディスクで使い回す・上限の残りを記録・使い切ったら名前つきの失敗・設定の GitHub トークンがあれば Authorization。出口は egress.pinned_fetch_sync のまま）。Release の前の関門 `./deck.sh release-check`（maintenance/release_check.py）は、新しい出口を作らず、これらの既存の関数を本物の GitHub へ読むだけで呼ぶ（何もダウンロード・適用しない） |
| `ext-private-addon` | backend（FastAPI） | GitHub | egress | 非公開の Add-on の目録と署名つき Release の取得: 所有者の GitHub アカウントがこの PC の gh に登録されているときだけ。無ければ導入のボタンも口も出さない | `auth` `approval` `audit` `confidential` | `backend/app/features/private_catalog.py`<br>`backend/app/features/release_bundle.py`<br>`backend/app/features/registry.py`<br>`backend/app/features/router.py` | 2026-12-23 利用者の決まり。非公開の名前・URL はこの公開リポジトリに書かず、所有者の非公開リポジトリのうち決めたトピックを付けたものから読む。目録は管理者が設定の画面を開いたときに読み、取得は管理者が「導入」「更新」を押したとき（と、導入済みの自動更新）だけ。通信はホストの gh（api.github.com だけ・引数は固定の形）に任せ、トークンは子プロセスの環境だけを通る。取得した物の署名・降格の拒否・展開の検査は公開の Add-on と同じ release_bundle |
| `ext-android-sdk` | backend（FastAPI） | Google の公式配布（dl.google.com。Android SDK の cmdline-tools と sdkmanager の取得先） | egress | Android SDK（コマンドライン）の取得: 利用者が設定の「導入」を押し、ライセンスへの同意にチェックを入れたときだけ。目録で固定した公式の zip（sha256 照合）と、sdkmanager が取る SDK の部品 | `auth` `audit` `approval` `path_check` `confidential` | `backend/app/features/android_sdk.py`<br>`backend/app/features/router.py`<br>`backend/app/features/registry.py`<br>`backend/app/web_collector/download.py` | 自動更新・自動取得はしない。https と host（dl.google.com）を固定し、取得の直前に ensure_external_allowed。zip は sha256 を照合し、パスの逃げ出し・リンクを拒否して展開。sdkmanager は argv（shell=True 禁止）、ライセンスの yes は同意したときだけ |
| `ext-lean-toolchain` | backend（FastAPI） | GitHub | egress | Lean 4（形式検証）の toolchain の取得: 利用者が設定の機能と拡張で「導入」を押したときだけ。目録で固定した公式の Release（leanprover/lean4 の tar.zst）1 つ（sha256 照合） | `auth` `audit` `path_check` `ssrf_guard` `confidential` | `backend/app/features/lean_toolchain.py`<br>`backend/app/features/router.py`<br>`backend/app/features/registry.py`<br>`backend/app/web_collector/egress.py`<br>`backend/app/web_collector/download.py` | 出口は egress.pinned_stream_sync（https・github.com と .githubusercontent.com だけ、リダイレクトの各段を検査、秘密の会話では止まる）。版・url・sha256・大きさは目録（lean_toolchain.CATALOG）に固定し、合わなければ置かない。tar は zstd -dc（argv・shell なし）で伸ばして逃げ出し・外を指すリンク・特殊ファイルを拒否して展開。elan は使わない（elan は別の配布元から取りに行き、egress と sha256 の固定を通らない）。自動更新・自動取得はしない |
| `ext-box-playwright` | backend（FastAPI） | PyPI・npm | egress | 箱の Python の Playwright の取得: 利用者が設定の機能と拡張で「導入」「更新」を押したときだけ。目録で固定した PyPI の wheel 4 つ（playwright・greenlet・pyee・typing-extensions）と、同じ版のヘッドレス Chromium（Playwright の配布元） | `auth` `audit` `path_check` `ssrf_guard` `confidential` | `backend/app/features/playwright_browsers.py`<br>`backend/app/features/router.py`<br>`backend/app/features/registry.py`<br>`backend/app/web_collector/egress.py`<br>`backend/app/web_collector/download.py` | 出口は egress.pinned_stream_sync（https・files.pythonhosted.org と cdn.playwright.dev（storage.googleapis.com へ転送）だけ、各段を検査、秘密の会話では止まる）。版・url・sha256・大きさは目録（playwright_browsers.BOX_CATALOG）に固定し、合わなければ置かない。安全な展開は android_sdk.safe_extract を再利用（逃げ出し・リンクを拒否）。.staging へ全部そろえてから入れ替え。`playwright install` は走らせない（他の版のブラウザを消すため）。自動更新・自動取得はしない。更新は版の差分を画面に見せてから |
| `ext-feature-install` | backend（FastAPI） | PyPI・npm | subprocess | 機能の導入（pip・npm をユーザー空間へ。shell=True 禁止・sudo 不要） | `auth` `audit` `path_check` | `backend/app/features/registry.py`<br>`backend/app/features/cli.py`<br>`backend/app/features/playwright_browsers.py` |  |
| `ext-news-hub-link` | backend（FastAPI） | Noesis | egress | Noesis とのペアリング・差分の同期・仕事の貸し出し（LAN。リダイレクトを辿らない）。この連携だけでは鍵つき会話の利用者権限は証明しない | `auth` `no_secrets` `audit` `ssrf_guard` | `backend/app/news/hub_link.py`<br>`backend/app/news/hub_route.py`<br>`backend/app/news/hub_sync.py`<br>`backend/app/news/hub_jobs.py`<br>`backend/app/news/hub_discovery.py`<br>`backend/app/knowledge/noesis_replica.py`<br>`backend/app/knowledge/noesis_migrate.py`<br>`backend/app/knowledge/noesis_docs_sync.py`<br>`backend/app/knowledge/federated.py`<br>`backend/app/knowledge/noesis_watch.py`<br>`backend/app/knowledge/wiki_dump.py`<br>`backend/app/simbench/noesis_push.py`<br>`backend/app/simbench/ocw_push.py`<br>`backend/app/news/noesis_view.py`<br>`backend/app/board/outbox.py`<br>`backend/app/board/tools.py`<br>`backend/app/board/pitfalls.py` | （2026-12-13 画面の URL: ペアリング済みで指紋を確かめたつなぎ先へ、この AONEXIS の画面の URL〔設定 server.public_url、無ければ LAN に開いているときの自分の住所。127.0.0.1 だけなら知らせない〕を、同じ hub_link.call の 1 本で POST /link/ui-url に送る〔hub_route.probe の後・変わったときだけ。鍵・トークンは載せない〕。Noesis の「探す」の「たずねる」が、新しいタブで <URL>/assistant?ask=<問い> を開く。AI アシスタントは ?ask= を新しい会話の入力欄に置くだけで自動では送らず、読んだら URL から消す）（N3: PC の写し knowledge/noesis_replica も、同じ hub_link.call の 1 本で /changes?shard= を読む。新しい通信の道は作らない。既定は切）（N4: 一般の公開の知識の移行 noesis_migrate は POST /knowledge/documents〔Noesis の入口 intake〕と GET /knowledge/manifest だけを同じ hub_link.call で呼ぶ。本番へは --linked --confirm-production のときだけ。機密（--sensitivity confidential）は Noesis の金庫の分野 general_vault へ、同じ POST /knowledge/documents〔include_vault・連携の鍵の vault の範囲〕と GET /knowledge/shards・manifest・戻しの DELETE /knowledge/documents だけ。守る資料〔access_gate.is_protected_doc〕は移さない）（2026-12-02 特許・規格の同期と横断検索: noesis_docs_sync は 1 時間ごと〔news.hub.features.docs_sync 既定は切・手動 POST /api/news/hub/docs-sync は Job〕に noesis_migrate の run を --domain patents/standards で呼び、公開かつ AI 利用可の公報・米国政府の公開規格だけを Noesis の patents_public・standards_public へ POST /knowledge/documents〔入口 intake・連携の鍵の公開の範囲。金庫へは書かない〕で差分送りする。元で消えた・守る資料に変わった文書は、この道具が入れたもの（controldeck:）に限り DELETE /knowledge/documents で取り下げる〔多すぎれば止める〕。federated は、串刺し検索・開発の文脈へ noesis_tools.search〔POST /retrieve/seeds・POST /knowledge/search の公開だけ・読むだけ〕の行を渡す部品（守る資料が結果・範囲にあれば Noesis へは問わない。順位の合算 merge・search と POST /knowledge/find は 2026-12-13 に廃止）。設定 news.hub.features.cross_search 既定は入）（影の読み noesis_shadow は 2026-12-13 に廃止: 役目は串刺し検索が Noesis を直接足すことで終わった）（段 2 2026-12-02: noesis_watch は 1 日 1 回、見張りの変化 GET /watch/changes と食い違い GET /watch/conflicts を〔thing を省く＝見張りの物ぜんぶ・読むだけ・confidential=false〕引く。見張りの一覧を引くのはここだけ〔MCP の道具は引かない〕。LLM・クラウドへは渡さない）（概念の辞書 2026-12-11・計画 §14: knowledge/wiki_dump は PC で jawiki のダンプ〔SQL は自前の字句解析で値だけ読む・実行しない・取得済みの手元のファイル〕を概念の辞書 JSONL にし、./deck.sh wiki-concepts push が POST /atlas/concepts/bulk〔連携の鍵・公開の範囲・500 件ずつ・冪等〕を同じ hub_link.call で呼ぶだけ。CC BY-SA 4.0 の出典の URL と as_of を各概念が持つ。宛先は --url と --token-env（試験）か --production（本番・司令塔だけ）を明示したときだけ。--dry-run は件数のみ。LLM・クラウドへは渡さない）（技術の知識 2026-12-12・計画 PLAN-sim-knowledge §6 S2: simbench/noesis_push は ./deck.sh simbench push〔検証用ベンチマーク 15 問→Noesis の engineering・種類 benchmark・ident simbench:<id>〕と ./deck.sh simrefs push〔参照の実装の索引 約 100 箇所→software・種類 code_ref・ident simref:<owner>/<repo>:<path>。写しは /data2tb/archives/sim-refs を読むだけ・実行しない〕を、同じ hub_link.call で POST /knowledge/documents〔入口 intake〕・GET /atlas/concepts/lookup〔概念の辞書の同名の概念を探す・読むだけ〕・POST /atlas/mentions〔概念の札の日英の組→名前＋aliases の言及・冪等〕だけ呼ぶ。資料の扱いは判定シート 1 部品〔public_source→公開・AI 利用可・Noesis へ可でなければ 1 件も送らない〕。read_only〔GPL など〕は本文の先頭の注記と meta.copy_class・read_only に持つ。手で実行したときだけ動く〔常駐の仕事ではない〕。--dry-run は通信しない。LLM・クラウドへは渡さない）（S3 2026-12-13: simbench/ocw_push は ./deck.sh ocw push〔大学の公開講座 TU Delft OCW の写し /data2tb/archives/tudelft-ocw を読むだけ→ engineering・種類 lecture・ident ocw:tudelft/<slug>/<ファイル名>。--source mit なら MIT OCW の写し /data2tb/archives/mit-ocw〔PDF は site/static_resources・台帳は site/resources/*/data.json〕を ident ocw:mit/<slug>/<リソース名>.pdf で。順番は学科〕を、同じ noesis_push の POST /knowledge/documents だけで送る。判定シート c-noncommercial-open〔区分 public・ai_use local_only・Noesis へ可・クラウドの LLM へ出さない〕。local_only の文書は noesis_tools・federated・unified_search・dev_context の道では返らない〔クラウドへ出ない〕。概念への言及は付けない）（News の画面 2026-12-02: news/noesis_view は News の画面〔今週の流れ・見張りの変化と食い違い・知識の地図・記事と物の板・検索〕のために、読む API だけを同じ hub_route.read で引く〔GET /station・/watch・/watch/changes・/watch/conflicts・/things/map/overview・/items/{id}・/entities/{id}・話題のランキング GET /events/ranking〔2026-12-13・並べ方 size/sources/surge/recent・分野・期間・LLM なし〕と出来事の記事 GET /events/{id}〔News の「話題」〕。おすすめ（news/topic_rank.py）は重要度の上位 200 件を読み、手元の埋め込み（rag.embed・ループバックだけ）で関心の文・読んだ出来事との近さを掛けて 20 件に選ぶ〔LLM なし・関心の文と読んだ題は Noesis・クラウドへ送らない〕。表示・開いたの記録だけは書く道: POST /events/seen〔つないだ鍵・出来事／記事の id と view/open の印だけ・1 回 100 件まで〕 と、Noesis が読むだけと決めた POST /things/context・/retrieve/seeds〕。どれも confidential=false・非公開の行は落とす・書かない・LLM とクラウドへ渡さない〔画面に出すだけ〕。見張りの一覧を引く /news/noesis/watch は管理の権限〔noesis_watch と同じ扱い〕。地図は Noesis の ETag を覚えて If-None-Match で聞き、こちらも gzip と ETag で返す〔点・線は間引かない〕）（複数の Noesis 2026-12-01: つなぎ先は一覧〔hub.json。1 件のあいだは旧い形のまま〕。通信の道は増やさず、どの宛先へ呼ぶかを news/hub_route が決めるだけ。書く・仕事を借りる・鍵を渡す・差分の同期は正本〔同じ組の role=primary で世代が最も高い〕へ。読む〔noesis_search・read・changes・hub_expand〕は同じ機械の写しを既定に、遅れ・遅さ・届かないときは正本、遅いときだけ両方へ〔ヘッジ・読むだけ〕。別の組〔cluster_id が違う〕は読むだけで並べる。書かない・仕事を借りない。区分・鍵の守りは経路が増えても同じ: 各つなぎ先の鍵は個別に暗号化し、読む道具は公開の区分だけ）クライアントは宛先（スキーム・ホスト・ポート）ごとに 1 つを使い回す（keep-alive。作るたびに約 15 ms＋接続の張り直しだったため。timeout・トークンは要求ごと）。接続を張るたびの出口の検査は変わらない。指紋の目視確認が済むまで同期しない。トークン・秘密鍵は暗号化して保存。出口は egress.guarded_sync_client（PRIVATE_OK_POLICY: LAN・ループバックは通し、メタデータは通さない。検査済みの IP へ接続） |
| `ext-hub-expand` | ナレッジ・特許・規格 | Noesis | egress | 検索の語の拡張（問いの文をハブの検索 API へ送り、別名・上位下位の語をもらう。特許・Web 調査・RAG。LAN・読むだけ・LLM なし） | `confidential` `no_secrets` `ssrf_guard` | `backend/app/knowledge/hub_expand.py`<br>`backend/app/workflows/rag.py`<br>`backend/app/patents/service.py`<br>`backend/app/workflows/research_tools.py`<br>`backend/app/news/hub_link.py`<br>`backend/app/news/hub_route.py` | 設定（news.hub.features.expand_*）で入り切り。特許は秘密の区分として問い、ハブのつなぎが許さなければ空で元の語だけ。インターネットへは何も送らない（広げた語を Web 検索に使うときの出口は既存の ensure_external_allowed） |
| `ext-hub-key-seal` | backend（FastAPI） | Noesis | egress | 利用者が押したときだけ、OpenRouter の鍵か、つなぎ先ごとのゲートウェイの専用の鍵をハブの公開鍵で封じて渡す（ECIES） | `approval` `no_secrets` | `backend/app/news/hub_link.py`<br>`backend/app/news/hub_main.py` | 秘密が外（NAS）へ出る唯一の道。封じた形だけが流れ、ログ・応答には出ない。専用の鍵の手元の保存はハッシュだけ |
| `ext-news-hub-llm` | Noesis | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） | gateway | ハブから借りた仕事（要約・抽出）が AONEXIS のゲートウェイ（caller=news）を使う | `approval` `audit` | `backend/app/news/hub_jobs.py` | ローカルのモデルなら GPU を使う。クラウドのモデルのときは外部送信の許可が無ければその種類は借りない |
| `ext-git-service` | backend（FastAPI） | GitHub | subprocess | git リポジトリの操作（gitrepos） | `auth` `audit` `path_check` | `backend/app/gitrepos/service.py` |  |

### 通知（18 本）

```mermaid
flowchart LR
  assistant["AI アシスタント（チャット）"]
  notify_core["通知の入口（notify_event）"]
  backend["backend（FastAPI）"]
  opencode["OpenCode（serve・実行）"]
  workflows["Workflow エンジン・Project Lab"]
  addons["Add-on（外部アプリ）"]
  news["ニュース機能"]
  gateway["LLM ゲートウェイ（/api/v1/llm/v1）"]
  news_hub["Noesis"]
  knowledge["ナレッジ・特許・規格"]
  push_service["Web Push（Apple・Google の push service）"]
  chat_channels["Discord・Slack・メール"]
  assistant -->|"notify-assistant (notify)"| notify_core
  backend -->|"notify-team (notify)"| notify_core
  backend -->|"notify-commander (notify)"| notify_core
  opencode -->|"notify-workspace (notify)"| notify_core
  workflows -->|"notify-project (notify)"| notify_core
  addons -->|"notify-media (notify)"| notify_core
  news -->|"notify-news (notify)"| notify_core
  backend -->|"notify-disk (notify)"| notify_core
  backend -->|"notify-backup (notify)"| notify_core
  gateway -->|"notify-model (notify)"| notify_core
  backend -->|"notify-node (notify)"| notify_core
  addons -->|"notify-addon (notify)"| notify_core
  backend -->|"notify-update (notify)"| notify_core
  backend -->|"notify-alert (notify)"| notify_core
  news_hub -->|"notify-noesis-watch (notify)"| notify_core
  knowledge -->|"notify-patent (notify)"| notify_core
  notify_core -->|"notify-webpush (egress)"| push_service
  backend -->|"notify-channels (egress)"| chat_channels
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `notify-assistant` | AI アシスタント（チャット） | 通知の入口（notify_event） | notify | 会話の回の終わり・質問待ち・許可待ち・失敗・中断・調査の完了 | `confidential` `no_secrets` | `backend/app/alerts/chat_events.py`<br>`backend/app/workflows/chat_persist.py` | 秘密の会話は題も要約も載せない。本文・パス・鍵を載せない |
| `notify-team` | backend（FastAPI） | 通知の入口（notify_event） | notify | AI チームの出来事（質問・完了と停止・仕事が止まった・報告・引き継ぎ。種類ごとに利用者が選ぶ）。タイトルだけ | `no_secrets` | `backend/app/commander/team_watch.py` |  |
| `notify-commander` | backend（FastAPI） | 通知の入口（notify_event） | notify | ロックしたコンソールが外から消えた・開き直した・復旧の上限で諦めたとき。タイトルだけ | `no_secrets` | `backend/app/commander/locks.py` |  |
| `notify-workspace` | OpenCode（serve・実行） | 通知の入口（notify_event） | notify | 作業場の関門・取り込み・マージ・ディスクの空き | `audit` | `backend/app/integrations/opencode/router.py`<br>`backend/app/workflows/chat_persist.py` |  |
| `notify-project` | Workflow エンジン・Project Lab | 通知の入口（notify_event） | notify | Project Lab の実行の終わり（起動した人へ） | `auth` | `backend/app/project_lab/runs.py` |  |
| `notify-media` | Add-on（外部アプリ） | 通知の入口（notify_event） | notify | 画像・音楽・3D の生成の完了・失敗 | `approval` | `backend/app/addons/execution.py` |  |
| `notify-news` | ニュース機能 | 通知の入口（notify_event） | notify | 日刊・週刊のまとめ | `approval` | `backend/app/news/digest.py` |  |
| `notify-disk` | backend（FastAPI） | 通知の入口（notify_event） | notify | ディスクの空きが少ない・増える仕事を止めた（管理者） | `auth` | `backend/app/maintenance/service.py` |  |
| `notify-backup` | backend（FastAPI） | 通知の入口（notify_event） | notify | 外付けへのバックアップ・戻す練習の失敗（管理者） | `auth` | `backend/app/database/backup.py` |  |
| `notify-model` | LLM ゲートウェイ（/api/v1/llm/v1） | 通知の入口（notify_event） | notify | モデルの読み込みの失敗（管理者） | `auth` | `backend/app/models_mgmt/gateway.py` |  |
| `notify-node` | backend（FastAPI） | 通知の入口（notify_event） | notify | 推論ノードの異常（代理が再起動のループで前の版へ戻した・更新を戻した・推論の子を諦めた・電源の操作を断られた。管理者へ）と、ほかの機械から借りたいという頼み | `auth` | `backend/app/models_mgmt/node_ops.py`<br>`backend/app/addons/lending.py` |  |
| `notify-addon` | Add-on（外部アプリ） | 通知の入口（notify_event） | notify | 導入した拡張機能の異常（つながらない・自分で伝えてきた異常が 3 分続いたとき 1 度だけ。お休み中なら、役目が止まったものは起こすかを AI に聞き〔llm-gw-alerts〕、ほかは明けてもまだ続いているときに届ける。管理者へ） | `auth` | `backend/app/addons/health.py` | 文は拡張機能の health の message だけ。Web Push は中継を通るので、金額・名前などの中身を message に入れない |
| `notify-update` | backend（FastAPI） | 通知の入口（notify_event） | notify | 本番の更新の完了・失敗・承認待ち | `approval` | `backend/app/maintenance/auto_update.py` |  |
| `notify-alert` | backend（FastAPI） | 通知の入口（notify_event） | notify | アラートルールの発火 | `approval` | `backend/app/alerts/engine.py` |  |
| `notify-noesis-watch` | Noesis | 通知の入口（notify_event） | notify | Noesis の見張りの新しい変化・食い違い（1 日 1 回・件数だけの 1 行。物の名前を載せない・LLM なし） | `confidential` `no_secrets` | `backend/app/knowledge/noesis_watch.py` | 見張りの一覧と好みはローカルだけ（案 H）。通知の文は件数だけ〔Web Push は Apple・Google の中継を通る〕。名前を含む中身は手元の noesis-watch.json〔0600〕と管理権限の GET /api/news/hub/watch だけ。同じ項目は 1 度だけ・新しい項目が 0 なら送らない |
| `notify-patent` | ナレッジ・特許・規格 | 通知の入口（notify_event） | notify | 特許の期限（件数だけ。案件名は載せない） | `confidential` | `backend/app/patents/watch.py` |  |
| `notify-webpush` | 通知の入口（notify_event） | Web Push（Apple・Google の push service） | egress | Web Push（RFC 8291 暗号化・VAPID）。利用者ごとの設定・お休みモードを通ってから | `approval` `ssrf_guard` `no_secrets` | `backend/app/alerts/events.py`<br>`backend/app/alerts/webpush.py` | 送り先は既知の push service だけ。通知の文は Apple・Google の中継を通るので短く、秘密を載せない |
| `notify-channels` | backend（FastAPI） | Discord・Slack・メール | egress | 通知チャンネル（Discord・Slack・メール）への送信 | `approval` `no_secrets` `ssrf_guard` | `backend/app/alerts/notify.py`<br>`backend/app/alerts/router.py` | 送り先の URL・認証は暗号化して保存（保存は alerts/router.py）。Webhook の出口は egress.guarded_client: 内部のアドレス（ループバック・LAN・メタデータ）へは出ず、LAN の機器へ送るときだけ管理者が設定 egress.lan_allowed_hosts に書く。リダイレクトは辿らない。秘密の会話のスコープでは止まる |

### 箱（開発用の作業場）とホストの中継（21 本）

```mermaid
flowchart LR
  backend["backend（FastAPI）"]
  workdir["作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中）"]
  frontend["画面（frontend / React）"]
  news_hub["Noesis"]
  egress_proxy["外向きの許可リスト proxy（egress_proxy。CLI の種類ごと）"]
  skill_store["導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered）"]
  gateway["LLM ゲートウェイ（/api/v1/llm/v1）"]
  test_harness["テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests）"]
  host_systemd["systemd・Podman・ホストの CLI"]
  skill_quarantine["スキルの隔離の置き場（data/skills/quarantine。許可までスキルの置き場へ入れない）"]
  skill_box["スキルの試しの箱（検査用の使い捨て。ネットワークなし・おとりの秘密だけ・読み取り専用のスキル）"]
  sandbox_box["箱の OpenCode（sandbox）"]
  cli_box["CLI の箱（Nexarch の Claude・Codex。ネットワークなし）"]
  sandbox_relay["箱の中継（sandbox_gateway）"]
  mcp["AONEXIS の MCP サーバー"]
  host_usb["ホストの USB 機器（/sys と /dev）と usbmuxd のソケット"]
  backend -->|"work-box (subprocess)"| workdir
  frontend -->|"sbx-ops-level (api)"| backend
  backend -->|"skills-ledger (api)"| news_hub
  egress_proxy -->|"skills-watch-egress (file)"| skill_store
  gateway -->|"skills-watch-gate (file)"| skill_store
  frontend -->|"skills-watch-ui (api)"| backend
  test_harness -->|"dev-test-run (subprocess)"| host_systemd
  backend -->|"skills-folder-intake (file)"| skill_quarantine
  backend -->|"skills-scan-box (subprocess)"| skill_box
  skill_store -->|"skills-deliver-opencode (file)"| sandbox_box
  backend -->|"skills-deep-check (subprocess)"| cli_box
  backend -->|"sbx-lean-check (subprocess)"| sandbox_box
  sandbox_box -->|"sbx-box-playwright (file)"| backend
  sandbox_box -->|"sbx-android-sdk (file)"| backend
  frontend -->|"sbx-host-adb-stop (subprocess)"| host_systemd
  sandbox_box -->|"sbx-relay-llm (relay)"| sandbox_relay
  sandbox_box -->|"sbx-relay-mcp (relay)"| mcp
  sandbox_box -->|"sbx-assistant-pod (relay)"| sandbox_relay
  backend -->|"sbx-lifecycle (subprocess)"| host_systemd
  sandbox_box -->|"sbx-usb-devices (file)"| host_usb
  sandbox_box -->|"sbx-usb-muxd (file)"| host_usb
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `work-box` | backend（FastAPI） | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） | subprocess | 配る仕事と支度を、コミットの使い捨ての写しの中で動かす（この機械で動かすときも、ほかの機械から任されたときも同じ） | `path_check` `no_secrets` `loopback` | `backend/app/work/box.py`<br>`backend/app/work/container.py`<br>`backend/app/work/prepare.py`<br>`backend/app/work/slots.py`<br>`backend/app/maintenance/sandbox.py` | Linux は rootless podman、macOS は sandbox-exec。書けるのは写しと箱の /tmp だけで、data・ホーム・元のリポジトリは見えないか読むだけ。通信は無し。network: packages のときだけ、部品の配布元の許可リスト（egress_proxy の packages）を、その箱のために起こした関所で通す。時間・メモリ・プロセスの上限つき。終わった後の写しは信じず、差分は箱から見えない git で取り、拾う物はリンクを辿らない。箱が使えない機械では動かさない |
| `sbx-ops-level` | 画面（frontend / React） | backend（FastAPI） | api | 作業場の本番の道具の段階（付けない・読むだけ・読む + 操作）を管理者が切り替える | `auth` `audit` `approval` | `backend/app/integrations/opencode/router.py`<br>`backend/app/maintenance/workspaces.py`<br>`backend/app/maintenance/sandbox.py` | settings.manage だけ（監査 opencode.workspace.ops）。箱の中の AI は呼べない。変えると古い設定の中継を止め、次の利用で今の段階で起こし直す |
| `skills-ledger` | backend（FastAPI） | Noesis | api | スキルの台帳（段 3）: 導入・出どころ・検査の要約・許可・停止スイッチの記録の読み書きを Noesis の台帳へ向ける（フラグ ledger.mode。既定は今の state.json）。使った記録は送り箱経由で板の skill_use へ | `auth` `no_secrets` `audit` | `backend/app/skills/ledger.py`<br>`backend/app/skills/registry.py`<br>`backend/app/skills/delivery.py`<br>`backend/app/skills/router.py`<br>`backend/app/board/outbox.py` | news/hub_link.call の 1 本（新しい経路なし）。変えた分だけを rev の比較つきで書く・届かない間の読みは最後の写しで続け、書き換えはファイルを動かす前に断る。停止スイッチと無効化だけは手元に先に効かせて後で写す（守りを弱めない）。検査・許可・配り・外への通信の許可リストの強制は手元に残る。隔離の置き場の所見の全文は Noesis へ送らない。移行は dry-run が既定・switch で退避（消さない）・finalize で消す |
| `skills-watch-egress` | 外向きの許可リスト proxy（egress_proxy。CLI の種類ごと） | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | file | 箱が断った宛先（egress/denied.jsonl）と、その実行に渡していたスキルを結んで記録する（段 7。専用の proxy の実行は run で、共有の proxy は実行の間の時刻で）。診断の「スキル」欄・ホームの要対応へ出す | `audit` `no_secrets` | `backend/app/skills/watch.py`<br>`backend/app/maintenance/cli_box.py`<br>`backend/app/maintenance/egress_proxy.py` | 宛先は host だけ記録（本文は見ない）。同じ種類・同じスキルは 1 行にまとめ、既読にできる。監査 skill.block。実行は止めない（止めるのは無効・全部止めるスイッチ） |
| `skills-watch-gate` | LLM ゲートウェイ（/api/v1/llm/v1） | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | file | 守る資料の関所（content_guard・skill の本文の関所）が断った実行で使われていたスキルに印を付ける（段 7。因果は断定せず「この実行で使われていた」とだけ出す） | `audit` `content_fingerprint` | `backend/app/skills/watch.py`<br>`backend/app/models_mgmt/content_guard.py`<br>`backend/app/skills/serve.py`<br>`backend/app/skills/delivery.py` | 新しい関所は足さない（関所は道の側にある）。ここは断った事実と、動いていた実行のスキルを結ぶだけ。監査 skill.block |
| `skills-watch-ui` | 画面（frontend / React） | backend（FastAPI） | api | 診断の「スキル」欄・要対応（既読）・導入済みの再検査・外のスキルを全部止めるスイッチ（確認つき）。ハッシュの不一致の自動無効も知らせに出る（段 7） | `auth` `audit` | `backend/app/skills/router.py`<br>`backend/app/skills/watch.py`<br>`backend/app/diagnostics/router.py`<br>`backend/app/alerts/home_notice.py` | 監査 skill.kill_switch・skill.rescan・skill.block。再検査は静的だけ（検査の決まりの版が変わったとき起動時に 1 回・診断のボタン）。外のスキルが不合格になったら自動で無効にする（同梱は知らせるだけ） |
| `dev-test-run` | テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests） | systemd・Podman・ホストの CLI | subprocess | 試験（backend の pytest・画面の E2E）を systemd の scope（cdtest-<run_id>）で囲んで流し、終わりに scope の中を全部止める。残り物（親を失った試験のプロセス・消えた一時の置き場）の掃除。結果は台帳（SQLite）へ | **なし** | `tools/testharness/testharness/cordon.py`<br>`tools/testharness/testharness/sweep.py`<br>`testharness.toml` | 掃除は本番・常駐（systemd の service・app-strata・Noesis-linux）を止めない（sweep.classify の 1 か所で判定）。subprocess は配列引数（shell=True なし）。外へは出ない（標準ライブラリだけ・pip しない）。2026-12-01 pytest が 22.7 時間止まったまま・egress_proxy が 12 本残った件から |
| `skills-folder-intake` | backend（FastAPI） | スキルの隔離の置き場（data/skills/quarantine。許可までスキルの置き場へ入れない） | file | 手元のフォルダのスキルの取り込み（Files の許可ルートの中のフォルダを、隔離の置き場へ写してから検査する。守る資料として扱い、外へは送らない） | `path_check` `approval` `audit` | `backend/app/skills/sources.py`<br>`backend/app/skills/registry.py`<br>`backend/app/skills/router.py`<br>`backend/app/files/service.py` | files.service.resolve（許可ルート・拒否の場所・symlink の解決）で検証し、直下に SKILL.md・ファイル数と大きさの上限・管理領域は不可。写しは symlink をたどらず（検査が symlink を不合格にする）、確かめた指紋と違えば取り込まない。精密検査（クラウドの CLI）は対象外・LLM はローカルのモデルだけ。監査 skill.add・skill.approve |
| `skills-scan-box` | backend（FastAPI） | スキルの試しの箱（検査用の使い捨て。ネットワークなし・おとりの秘密だけ・読み取り専用のスキル） | subprocess | 取り込んだスキルの台本を、ネットワークの無い podman の箱で --help と引数なしで 1 回ずつ動かし、strace で通信・おとりの秘密・HOME への書き込みを見る（検査のため。Job） | `path_check` `loopback` `audit` | `backend/app/skills/scan/box.py`<br>`backend/app/skills/checks.py`<br>`backend/app/maintenance/sandbox.py` | 箱は --network none・cap-drop all・no-new-privileges・プロセス 128・メモリ 1GB・1 本 20 秒。スキルは読み取り専用、HOME は使い捨てでおとりだけ。箱の所見は単独では要確認止まり（scan/combine.py）。監査 skill.scan_box |
| `skills-deliver-opencode` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） | 箱の OpenCode（sandbox） | file | 許可したスキルを OpenCode の skills.paths へ渡す（範囲に opencode があるものだけ。台本を渡さない許可は台本を除いた写し）。箱へは読み取り専用で見せる | `path_check` `audit` | `backend/app/skills/delivery.py`<br>`backend/app/integrations/opencode/provider.py` | 渡す直前にハッシュを照らし、合わなければ渡さず自動で無効。Nexarch の役割で選んだスキルだけに絞れる。監査 skill.use |
| `skills-deep-check` | backend（FastAPI） | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） | subprocess | 精密検査（不合格のスキルを、定額の Claude か Codex に箱の中で全部読ませて改めて判定。結果の画面の「精密検査」を利用者が押したときだけ。公開の出どころのスキルだけ） | `approval` `audit` `confidential` `content_fingerprint` `path_check` | `backend/app/skills/deep_check.py`<br>`backend/app/skills/checks.py`<br>`backend/app/skills/router.py`<br>`backend/app/maintenance/cli_box.py`<br>`backend/app/models_mgmt/content_guard.py` | 渡す直前に本文を content_guard（守る資料の指紋）へ通し、写しがあれば断る（照合できないときも断る）。手元のフォルダ・同梱は対象外。CLI は box-egress の許可リストの宛先だけへ出る（API キーなし・定額のログインの写しだけ）。Claude は Read・Glob・Grep だけを許す。symlink・実行ファイル・hooks・導入フック・Tag の隠し文による不合格は下げない（CLI も呼ばない）。NG は確定。監査 skill.deep_check |
| `sbx-lean-check` | backend（FastAPI） | 箱の OpenCode（sandbox） | subprocess | Nexarch の検証の段（lean_check・checks の kind=lean）: 担い手が書いた Lean の証明を、箱（podman・ネットワークなし・メモリと pid の上限・実行ごとの一時フォルダ）で照合する。合否は Lean の終了コードと、公理（propext・Classical.choice・Quot.sound だけ）・禁止の語・import の検査だけ（LLM なし） | `path_check` `audit` | `backend/app/commander/lean_check.py`<br>`backend/app/commander/team_checks.py`<br>`backend/app/commander/leader_mcp.py`<br>`backend/app/features/lean_toolchain.py`<br>`backend/app/maintenance/sandbox.py` | 仕様のファイルの sha256 を仕事を振るときに記録し、担い手が書き換えたら不合格。ファイルは読んだ bytes を一時フォルダへ写してから使う（差し替え不可）。shell=True なし・環境変数は PATH・HOME・LEAN_PATH・LANG だけ・時間切れは箱ごと止める。podman が無いときだけホストで rlimit つき（結果に sandbox=none） |
| `sbx-box-playwright` | 箱の OpenCode（sandbox） | backend（FastAPI） | file | 入っていて有効な箱の Python の Playwright（data/tools/box-playwright）を箱へ読み取り専用で bind し、PYTHONPATH を渡す（入っていなければ何も足さない）。ブラウザの置き場は site-packages/sitecustomize.py が Python のプロセスの中だけで向ける | `path_check` | `backend/app/features/playwright_browsers.py`<br>`backend/app/maintenance/sandbox.py`<br>`backend/app/maintenance/cli_box.py`<br>`backend/app/integrations/opencode/provider.py`<br>`backend/app/skills/capture_support.py` | 箱からは書き換えられない（読み取り専用）。箱の node の E2E の ms-playwright は変わらない。capture_support は同じ環境で箱を起こして playwright が import でき、ブラウザがあるかだけを数える（何も取得しない）。画面の機械検査 control_deck.ui_check（ホストの Chrome・Python の Playwright）とは別の道 |
| `sbx-android-sdk` | 箱の OpenCode（sandbox） | backend（FastAPI） | file | 入っている Android SDK（data/tools/android-sdk）を箱へ読み取り専用で bind し、ANDROID_HOME・ANDROID_SDK_ROOT・PATH を渡す（入っていなければ何も足さない） | `path_check` | `backend/app/features/android_sdk.py`<br>`backend/app/maintenance/sandbox.py`<br>`backend/app/integrations/opencode/provider.py`<br>`backend/app/integrations/opencode/usb.py` | 箱からは書き換えられない（読み取り専用）。Gradle のキャッシュは箱の HOME。作業場の箱は通信が中継だけなので依存の取得は通らない |
| `sbx-host-adb-stop` | 画面（frontend / React） | systemd・Podman・ホストの CLI | subprocess | ホストの adb サーバーを止める（adb kill-server。利用者の権限・shell なし。機器のシートの「ホストの adb を止める」） | `auth` `audit` `approval` | `backend/app/maintenance/devices.py`<br>`backend/app/integrations/opencode/router.py` | 管理者だけ（settings.manage・監査 opencode.host_adb_stop）。止めるのは adb のサーバーだけで、機器・ほかのプロセスには触れない |
| `sbx-relay-llm` | 箱の OpenCode（sandbox） | 箱の中継（sandbox_gateway） | relay | 箱の OpenCode が本番のゲートウェイへ届く唯一の道（models・chat・load の 3 つだけ。受けた頭は上流へ渡さない） | `loopback` `approval` `confidential` | `backend/app/maintenance/sandbox_gateway.py` | 起動の引数で機能を許す（--allow-llm・--allow-load）。許さない機能のパスは 403。cloud: は --allow-cloud のときだけ |
| `sbx-relay-mcp` | 箱の OpenCode（sandbox） | AONEXIS の MCP サーバー | relay | 箱から呼べる AONEXIS の道具（MCP_ALLOWED_TOOLS だけ）。MCP のトークンは箱の外の中継だけが持つ | `auth` `approval` `no_secrets` | `backend/app/maintenance/sandbox_gateway.py` | 箱から来た Authorization は捨てる。更新後のトークンも箱へ返さない |
| `sbx-assistant-pod` | 箱の OpenCode（sandbox） | 箱の中継（sandbox_gateway） | relay | AI アシスタントの OpenCode の箱は pod（pasta）で動き、本番のゲートウェイ・MCP へは実行ごと（会話サーバーごと）の中継の 1 ポートだけ届く（`--network host` をやめた）。設定には鍵も本物の token も置かない | `loopback` `no_secrets` `approval` | `backend/app/maintenance/cli_box.py`<br>`backend/app/integrations/opencode/provider.py`<br>`backend/app/integrations/opencode/chat_server.py` | ゲートウェイ宛の設定だけ中継に載せる。ゲートウェイ以外の直結のエンドポイント・TUI（ターミナル）は従来の host network のまま（チームリーダーは OpenCode を候補から外した）。外向きの関所（許可リスト proxy）は pod_egress_gate（全体・既定は切）とチームごとの opencode_egress（on/off/全体に従う）で入・切。実行が終わると設定のフォルダ（期限の短い MCP の鍵入り）を消し、起動後と 1 時間ごとの掃除（sweep_opencode_configs・./deck.sh opencode-cleanup）で残りを消す。動いている実行の物は残す |
| `sbx-lifecycle` | backend（FastAPI） | systemd・Podman・ホストの CLI | subprocess | 箱（作業場）の作成・起動・停止・取り込み・マージ（systemd・podman・git） | `auth` `audit` `path_check` `approval` | `backend/app/maintenance/sandbox.py`<br>`backend/app/maintenance/workspaces.py`<br>`backend/app/maintenance/dev_check.py`<br>`backend/app/maintenance/change_policy.py` |  |
| `sbx-usb-devices` | 箱の OpenCode（sandbox） | ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | file | 箱へ渡す USB 機器（シリアル・adb・fastboot の --device と keep-groups。作業場と OpenCode のプロジェクトの箱） | `auth` `audit` `path_check` `approval` | `backend/app/maintenance/devices.py`<br>`backend/app/integrations/opencode/usb.py`<br>`backend/app/integrations/opencode/provider.py`<br>`backend/app/maintenance/sandbox.py` | 既定は渡さない（プロジェクトは off）。渡すのは /sys から解決した実体だけで、/dev 全体・--privileged・ブロックデバイスは渡さない。設定は管理者だけ（settings.manage・監査 opencode.devices）で、箱の中から変えられない（設定は data にあり、プロジェクトの外） |
| `sbx-usb-muxd` | 箱の OpenCode（sandbox） | ホストの USB 機器（/sys と /dev）と usbmuxd のソケット | file | iOS 開発用にホストの usbmuxd のソケットを箱へ bind（iPhone の機器があるとき、渡す設定のときだけ） | `approval` `audit` | `backend/app/maintenance/devices.py`<br>`backend/app/integrations/opencode/usb.py` | usbmuxd が動いていなければ渡さず画面に案内するだけ（インストールはしない） |

### 秘密（鍵）の保存と読む所（8 本）

```mermaid
flowchart LR
  backend["backend（FastAPI）"]
  secret_store["鍵の保存（暗号化・0600）"]
  mcp_bridge["MCP の橋（stdio）"]
  cli_accounts["CLI アカウントのフォルダ（ログインの鍵が入る）"]
  console["Nexarch のコンソール（Claude・Codex・OpenCode の CLI）"]
  backend -->|"sec-cloud-keys (file)"| secret_store
  backend -->|"sec-research-keys (file)"| secret_store
  backend -->|"sec-gateway-key (file)"| secret_store
  backend -->|"sec-hub-token (file)"| secret_store
  backend -->|"sec-vapid (file)"| secret_store
  backend -->|"sec-sessions (file)"| secret_store
  backend -->|"sec-mcp-token (file)"| mcp_bridge
  cli_accounts -->|"sec-cli-login (file)"| console
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `sec-cloud-keys` | backend（FastAPI） | 鍵の保存（暗号化・0600） | file | クラウド AI の API キー（cloud-providers.json） | `no_secrets` | `backend/app/models_mgmt/cloud.py`<br>`backend/app/security/crypto.py` | 読むのはゲートウェイが外部モデルへ転送する瞬間だけ |
| `sec-research-keys` | backend（FastAPI） | 鍵の保存（暗号化・0600） | file | 調査のキー（Reddit・Stack Exchange）・特許・論文の公開データのキー（EPO・USPTO・特許庁）・OpenCode Zen のキー・Hugging Face のトークン。保存の部品は security/keystore（暗号は security/crypto）1 つ | `no_secrets` | `backend/app/workflows/research_keys.py`<br>`backend/app/knowledge/sources.py`<br>`backend/app/integrations/opencode/zen.py`<br>`backend/app/models_mgmt/hf.py`<br>`backend/app/security/keystore.py` | 読むのは調査の道具・公開データの取得・箱の OpenCode・Hugging Face の取得だけ |
| `sec-gateway-key` | backend（FastAPI） | 鍵の保存（暗号化・0600） | file | ゲートウェイの API キー（外部クライアント用。内部の呼び出しは発行済みの鍵を使う） | `no_secrets` `auth` | `backend/app/models_mgmt/gateway.py`<br>`backend/app/security/crypto.py` |  |
| `sec-hub-token` | backend（FastAPI） | 鍵の保存（暗号化・0600） | file | Noesis のトークンと秘密鍵（hub.json・0600） | `no_secrets` | `backend/app/news/hub_link.py` |  |
| `sec-vapid` | backend（FastAPI） | 鍵の保存（暗号化・0600） | file | Web Push の VAPID 秘密鍵 | `no_secrets` | `backend/app/alerts/webpush.py` |  |
| `sec-sessions` | backend（FastAPI） | 鍵の保存（暗号化・0600） | file | パスワード・セッション・passkey・TOTP | `no_secrets` `auth` | `backend/app/security/passwords.py`<br>`backend/app/security/sessions.py`<br>`backend/app/auth/passkeys.py`<br>`backend/app/auth/totp.py` |  |
| `sec-mcp-token` | backend（FastAPI） | MCP の橋（stdio） | file | MCP の短命トークン（利用者に結びつく）を OpenCode の runtime config へ | `no_secrets` `auth` | `backend/app/addons/tokens.py`<br>`backend/app/integrations/opencode/provider.py` |  |
| `sec-cli-login` | CLI アカウントのフォルダ（ログインの鍵が入る） | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） | file | Claude・Codex のログインの鍵は CLI が保存・読む。Nexarch（AONEXIS）は読まない | `no_secrets` | `backend/app/commander/accounts.py` | ログイン済みかはファイルの有無だけで判定。同じアカウントの比較は Claude の識別子のハッシュだけ（鍵は読まない） |

## 名前の対応表（試験がコードの一覧と突き合わせる）

### ゲートウェイの呼び出し元（x-control-deck-client）

| 名前 | ルート |
|---|---|
| `assistant` | `companion-device-llm` |
| `opencode` | `llm-gw-opencode` |
| `assistant` | `llm-gw-assistant` |
| `workflows` | `llm-gw-workflows` |
| `news` | `llm-gw-news` |
| `alerts` | `llm-gw-alerts` |
| `api` | `llm-gw-api` |

### MCP の道具

| 名前 | ルート |
|---|---|
| `control_deck.runpod_list` | `runpod-lifecycle` |
| `control_deck.runpod_gpus` | `runpod-lifecycle` |
| `control_deck.runpod_create_pod` | `runpod-lifecycle` |
| `control_deck.runpod_pod_action` | `runpod-lifecycle` |
| `control_deck.runpod_delete` | `runpod-lifecycle` |
| `control_deck.runpod_create_endpoint` | `runpod-lifecycle` |
| `control_deck.runpod_auto` | `runpod-lifecycle` |
| `control_deck.lab_projects` | `mcp-lab` |
| `control_deck.lab_run_start` | `mcp-lab` |
| `control_deck.lab_run_status` | `mcp-lab` |
| `control_deck.lab_run_logs` | `mcp-lab` |
| `control_deck.lab_run_stop` | `mcp-lab` |
| `control_deck.work_run` | `mcp-work` |
| `control_deck.work_status` | `mcp-work` |
| `control_deck.machine_files` | `mcp-machine-files` |
| `control_deck.report` | `mcp-report` |
| `control_deck.ui_check` | `mcp-ui-check` |
| `control_deck.research` | `mcp-research` |
| `control_deck.knowledge_search` | `mcp-knowledge` |
| `control_deck.noesis_search` | `mcp-noesis` |
| `control_deck.noesis_read` | `mcp-noesis` |
| `control_deck.noesis_changes` | `mcp-noesis` |
| `control_deck.board_post` | `mcp-board` |
| `control_deck.board_read` | `mcp-board` |
| `control_deck.board_ask` | `mcp-board` |
| `control_deck.board_claim` | `mcp-board` |
| `control_deck.patent_get` | `mcp-patent` |
| `control_deck.patent_search` | `mcp-patent` |
| `control_deck.research_save` | `mcp-research-store` |
| `control_deck.research_get` | `mcp-research-store` |
| `control_deck.diagnostics` | `mcp-diagnostics` |
| `control_deck.ops_status` | `mcp-ops` |
| `control_deck.ops_health` | `mcp-ops` |
| `control_deck.ops_logs` | `mcp-ops` |
| `control_deck.ops_resources` | `mcp-ops` |
| `control_deck.ops_history` | `mcp-ops` |
| `control_deck.ops_git` | `mcp-ops` |
| `control_deck.ops_backup_list` | `mcp-ops` |
| `control_deck.ops_backup_create` | `mcp-ops` |
| `control_deck.ops_restart` | `mcp-ops` |
| `control_deck.ops_update` | `mcp-ops` |
| `control_deck.ops_rollback` | `mcp-ops` |
| `control_deck.ops_config_read` | `mcp-ops` |
| `control_deck.ops_jobs` | `mcp-ops` |
| `control_deck.ops_addons` | `mcp-ops` |
| `control_deck.ops_runtimes` | `mcp-ops` |
| `control_deck.ops_unit_stop` | `mcp-ops` |
| `control_deck.ops_unit_start` | `mcp-ops` |
| `control_deck.ops_addon_update` | `mcp-ops` |
| `control_deck.ops_runtime_start` | `mcp-ops` |
| `control_deck.ops_runtime_stop` | `mcp-ops` |
| `control_deck.ops_job_cancel` | `mcp-ops` |
| `control_deck.tool_contract` | `mcp-contract` |
| `control_deck.project_output_grant` | `mcp-project-grants` |
| `control_deck.project_input_grant` | `mcp-project-grants` |
| `control_deck.project_cast_import` | `mcp-project-cast` |
| `control_deck.project_cast_status` | `mcp-project-cast` |
| `control_deck.project_cast_request` | `mcp-project-cast` |
| `control_deck.project_cast_lines` | `mcp-project-cast` |
| `control_deck.team_split_task` | `nx-team-swarm-tools` |
| `control_deck.team_handoff` | `nx-team-swarm-tools` |
| `control_deck.nexarch_team_request` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_status` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_result` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_message` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_list` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_control` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_task` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_finish` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_roles` | `nx-team-assistant-request` |
| `control_deck.nexarch_team_settings` | `nx-team-assistant-request` |
| `control_deck.skill_list` | `skills-serve-mcp` |
| `control_deck.skill_load` | `skills-serve-mcp` |
| `control_deck.skill_read` | `skills-serve-mcp` |

### 通知の種類

| 名前 | ルート |
|---|---|
| `code_done` | `notify-assistant` |
| `code_question` | `notify-assistant` |
| `code_permission` | `notify-assistant` |
| `code_failed` | `notify-assistant` |
| `code_interrupted` | `notify-assistant` |
| `research_done` | `notify-assistant` |
| `chat_done` | `notify-assistant` |
| `team_question` | `notify-team` |
| `team_finish` | `notify-team` |
| `team_blocked` | `notify-team` |
| `team_report` | `notify-team` |
| `team_handoff` | `notify-team` |
| `console_vanish` | `notify-commander` |
| `workspace_gate` | `notify-workspace` |
| `workspace_adopted` | `notify-workspace` |
| `workspace_disk` | `notify-workspace` |
| `project_run` | `notify-project` |
| `media_done` | `notify-media` |
| `news_digest` | `notify-news` |
| `disk_low` | `notify-disk` |
| `backup` | `notify-backup` |
| `model_error` | `notify-model` |
| `node_alert` | `notify-node` |
| `addon_alert` | `notify-addon` |
| `update` | `notify-update` |
| `alert` | `notify-alert` |
| `noesis_watch` | `notify-noesis-watch` |
| `patent_watch` | `notify-patent` |

## ノード

| id | 名前 |
|---|---|
| `user` | 利用者（ブラウザ・iPhone） |
| `frontend` | 画面（frontend / React） |
| `backend` | backend（FastAPI） |
| `gateway` | LLM ゲートウェイ（/api/v1/llm/v1） |
| `ai_gateway` | Add-on 用 AI ゲートウェイ（ローカル専用） |
| `runtime_provider` | 内部の LLM の直結（runtime_provider。ゲートウェイの HTTP へ戻らず実インスタンスを叩く） |
| `local_runtimes` | ローカルの LLM ランタイム全部（llama.cpp・Strata・Maya・Radiance・Sly-Radiance。内部の直結の宛先） |
| `cpu_llm` | CPU の LLM（ニュースの下ごしらえ用。本体の子プロセスの llama-server・一時のポート・127.0.0.1 だけ） |
| `load_store` | 負荷の記録（data/diagnostics/load.sqlite3。1 分ごとのまとめ書き） |
| `llama` | llama.cpp |
| `strata` | Strata |
| `maya` | Maya |
| `radiance` | Radiance |
| `sly` | Sly-Radiance |
| `inference_nodes` | 推論ノード（登録した別の機械。Mac mini・ゲーム用 PC など。OpenAI 互換の /v1。home_lan は手元・external は外と同じ扱い） |
| `runpod` | RunPod（外部の GPU。公開の重みのローカル LLM の推論だけ。家の秘密は渡さない。通信は家から始めるだけ） |
| `model_files` | モデルのフォルダ（/data2tb/LLM・/data1tb/LLM など。読み取り専用で共有。重みの実体） |
| `home_hub` | 家のハブ（QnapHomeHub。LAN の http。SwitchBot が機械の電源ボタンを押す。鍵 hh_… は機器と操作を絞った物） |
| `steam_node` | ノードの代理（SteamOS のゲーム用 PC。別のリポジトリ souten-yd/ControlDeckNode。ゲーム中は busy を返し、推論を中断して GPU を空ける） |
| `openrouter` | 外部 LLM（OpenRouter ほか） |
| `assistant` | AI アシスタント（チャット） |
| `companion` | コンパニオン機器（M5Stack StopWatch など。機器専用の鍵・LAN の Wi-Fi） |
| `workflows` | Workflow エンジン・Project Lab |
| `news` | ニュース機能 |
| `models_mgmt` | モデル管理 |
| `knowledge` | ナレッジ・特許・規格 |
| `addons` | Add-on（外部アプリ） |
| `opencode` | OpenCode（serve・実行） |
| `opencode_tui` | OpenCode の TUI（tmux） |
| `mcp` | AONEXIS の MCP サーバー |
| `mcp_bridge` | MCP の橋（stdio） |
| `sandbox_box` | 箱の OpenCode（sandbox） |
| `sandbox_relay` | 箱の中継（sandbox_gateway） |
| `cli_box` | CLI の箱（Nexarch の Claude・Codex。ネットワークなし） |
| `skill_quarantine` | スキルの隔離の置き場（data/skills/quarantine。許可までスキルの置き場へ入れない） |
| `skill_store` | 導入したスキルの置き場（data/skills/versions と、台本を除いた写し delivered） |
| `skill_box` | スキルの試しの箱（検査用の使い捨て。ネットワークなし・おとりの秘密だけ・読み取り専用のスキル） |
| `egress_proxy` | 外向きの許可リスト proxy（egress_proxy。CLI の種類ごと） |
| `test_harness` | テスト管理ハーネス（tools/testharness。囲い・掃除・台帳。./deck.sh tests） |
| `terminal` | Terminal（tmux・PTY） |
| `console` | Nexarch のコンソール（Claude・Codex・OpenCode の CLI） |
| `workdir` | 作業フォルダ（Nexarch の担当の作業場所。/data1tb・/data2tb の中） |
| `codedev` | CodeDEV（作業場所の置き場。Project Lab・OpenCode・Nexarch が共有） |
| `board` | チームの板（teams.json） |
| `nx_locks` | ロックの保存（console-locks.json・0600） |
| `usage_files` | 使用率のファイル（usage・Codex の記録） |
| `cli_accounts` | CLI アカウントのフォルダ（ログインの鍵が入る） |
| `notify_core` | 通知の入口（notify_event） |
| `push_service` | Web Push（Apple・Google の push service） |
| `chat_channels` | Discord・Slack・メール |
| `web` | 公開インターネット（Web・学術・フォーラム） |
| `github` | GitHub |
| `hf` | Hugging Face |
| `pkg_registry` | PyPI・npm |
| `google_sdk` | Google の公式配布（dl.google.com。Android SDK の cmdline-tools と sdkmanager の取得先） |
| `news_hub` | Noesis |
| `secret_store` | 鍵の保存（暗号化・0600） |
| `host_systemd` | systemd・Podman・ホストの CLI |
| `host_usb` | ホストの USB 機器（/sys と /dev）と usbmuxd のソケット |
