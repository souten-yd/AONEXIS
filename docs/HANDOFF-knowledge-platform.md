# 引き継ぎ — 統合ナレッジ基盤・Patent・規格検索

この文書だけを読めば、別の AI・開発者がまっさらな状態から開発を続けられるように書く。
**進捗が動いたら必ず更新する**（`AGENTS.md`「引き継ぎ資料の決まり」）。更新日と、誰が・何を終えたかを §9 の作業記録に追記する。

- 計画（何を・なぜ・どの順で）: `docs/PLAN-knowledge-platform.md`
- 調査と方式の評価（特許・規格の RAG をどう作るか）: `docs/research-patent-standards-rag.md`
- 規格の利用可否（保存・AI 利用）の判断: `docs/standards-license-policy.md`
- 規約の原本: `AGENTS.md`、引き継ぎの入口: `CLAUDE.md`

最終更新: 2026-11-29 Nexarch タスク #5（文書）で R3-6 の一括取り込み・書き出しと CLI の完了を反映 — 前回は 2026-11-22 K3（知識マップ・技術仮説のリンク）を追加（K1a・K1b・K2・K3 完了、GLM-5.3、開発の箱の OpenCode）

## Knowledge・Patent の刷新（2026-12-26）

計画・測った数字・画面と裏の約束は `docs/PLAN-knowledge-patent-refresh.md`。要点:

- 「作り直し」の 3 つの計画（読み直し・作り直し・表の磨き直し）は、直す候補になった文書の meta だけを読む（写しで 1 回 5〜9 秒 → 0.2〜0.5 秒）。ニュースの 20 万件を Python で開かない。
- 特許の検索と「案件に近い公報」は串刺し検索（`unified_search`）の公報・論文の欄を使う（前はニュースや規格が半分混ざった）。
- AI の文脈の検索（`context.search_and_build`）は、関所と版の確認を済ませた行を、串刺し検索と同じ式 `unified_search.score_pool` で並べ直す。順番だけを変え、行は足さない・戻さない。
- URL から入れる口は、サイトの断りを確かめて（409 `robots_denied`）、PDF は PDF のまま読み取りへ渡す。題と URL を残し、同じ URL は置き換える。Web から集める仕組みは `docs/HANDOFF-web-collector.md` §0。
- 読み取り: 本の目次・翻訳の区切りを覚えて使い回し、画像だけのページの読み直しを省いた（150 ページの PDF で約 14% 短縮）。

## 画面の作り直し（2026-12-04）

Knowledge の画面を作り直した。**画面を触る前に `docs/design-knowledge-ux.md` を読む**（入口は 探す・資料・入れる。資料の詳細はシートもページも `library/LibraryDocument.tsx` の 1 部品で、区画は 読む／概要／AI の道具。道具を足すときは `DocTools.tsx` の行に足し、空の欄を並べない。画面の検索は `GET /api/v1/search`・模擬は `e2e/support/searchMock.ts`）。未対応は同文書の §6。

## 全文の翻訳キュー（2026-12-04）

資料の英語の全文を日本語に訳すサーバー側のキュー。コードは `backend/app/knowledge/translate_queue.py`（台帳・実行・待避）・`translate_router.py`（API）・訳し方は従来どおり `doc_translate.py`。画面は `frontend/src/features/knowledge/FullTranslate.tsx`（資料の詳細）・`TranslateQueue.tsx`（Knowledge の「翻訳」タブ）。
状態・再起動の再開・対話への道譲り（既定 60 秒空き）・再翻訳の履歴（`prev` 1 世代）・守り（判定シート。規格など AI 不可は 422）の仕様は `docs/implementation-status.md` の同日の項。**未実装**: 公開の資料をクラウドで訳す選択（`cloud.CALLERS` へ呼び出し元を足す設計が要る）。実機（本物の LLM・待避）の確認は利用者待ち。

## 端末のファイルから入れる（2026-12-04）

資料の投入口（本・PDF・規格の PDF・テキスト）は、サーバーのパスを打つ形から「アクセスしている端末のファイルを選んで送る」形へ。`POST /knowledge/uploads`（`knowledge/upload.py`・上限 config `knowledge.max_upload_mb` 既定 1024）→ `upload_id` を各取り込みの path の代わりに渡す。画面は共通部品 `features/knowledge/UploadQueue.tsx`（選ぶ・ドラッグ＆ドロップ・％・複数・失敗の理由）。パスの欄はエキスパートだけ。残り: 特許文献の画面は元から無し（API は対応）。前段の nginx/Caddy を置くなら body 上限を 1 GiB 超に。

## 本の入口（2026-12-04）

資料 › 本 から DRM の無い PDF・EPUB を入れる（`POST /knowledge/books/pdf-jobs`・`knowledge/books.py`・資料集 `books`）。読み取りは reader の統一系統、方針は常に機密・local_only（クラウドへは出ない）。書庫の本の欄は `library.py`（meta.book）。詳細は `docs/implementation-status.md` の同日の節。残り: 実物の本での所要時間・章の分け方の確認、本の詳細画面（目次表示）は未着手。

## 1. 目的と利用者の決定（時系列）

| 日付 | 利用者の発言・決定 |
|---|---|
| 2026-11-19 | ControlDeck の RAG を強化し、ResearchDataHub（RDH）と連携したい。特許の DB は分けたいが ControlDeck からは意識しない。PatentBuddy で作っていた PDF・図表の抽出を一般 RAG にも |
| 2026-11-19 | DB 分割は「1 インスタンス・分野ごとのファイル」でよい。後で分けたくなるかも |
| 2026-11-19 | 横断検索したい。守りたいのは**アイデアの流出だけ** |
| 2026-11-19 | 規格の利用可否の判断方法・コード・説明を調べられるように残す（→ `standards-license-policy.md`） |
| 2026-11-19 | **すべて ControlDeck に統合**。PatentBuddy・RDH のデータを回収し、使わなくなったリポジトリは閉じる |
| 2026-11-19 | 保存先（ローカル・サーバーのバックアップ・図表）と保存対象を分けて設定できるように。当面は Linux 単体で検証 |
| 2026-11-21 | PatentBuddy Add-on は不要。機能追加画面の導入項目も一式削除し、本体に **Patent 機能**を |
| 2026-11-21 | 特許・規格は書誌全体が関係する → GraphRAG が要るのでは。文脈がすべて重要なので上位 k 件に絞れない。コンテキストが十分なら**書誌の全文を投入して回答**も。Web・フォーラム・公式を調べて方式を評価・採用 |
| 2026-11-21 | 引き継ぎ資料を完備し、進捗ごとに更新することをルールに（本書） |
| 2026-11-21 | UX: 利用者が知らなくてよい情報は隠し、必要なら開けるように。ControlDeck のデザインと統一。Patent は左上の ☰ に項目を |
| 2026-11-21 | 発明は**音声で長時間話して入力**し、AI が本質・請求項に分解する**ヒアリング**を |
| 2026-11-21 | 規格検索システム = PDF から文章・画像・波形グラフ・表を抽出して記録し、体系的（グラフ的）に引き出す RAG。AI アシスタントと接続 |
| 2026-11-21 | テスト・評価の後にマージとリリースを許可。本番（この PC）へ反映まで |

ControlDeck 本体は「関門を通せばマージと Release を毎回尋ねない」常設の承認がある（`docs/POLICY-autonomous-development.md`）。
ただし本番データの変更・外部からの取得（pip・npm・モデル）・本番モデルの停止は、その都度の了承が要る。

## 1.5 取り込みの統廃合（2026-11-30 段 1・段 2 済み・次は段 3）

棚卸しと案 A: `~/ControlDeck-評価/2026-11-29-取り込みとRAG構築の道の棚卸し.md`。段 1（入口の方針・判定の集約・PDF の 1 系統化・使っていない分割の削除・旧 rag の片付けの道具）は `docs/implementation-status.md` の同名の節。
- 知識の DB への書き込みと区分・AI 利用の判定は `knowledge/intake.py` だけ。文書の `meta.policy`（kind・sensitivity・ai_use・protected・store_fulltext）を後の段が読む。新しい経路は `intake.admit(kind=…)` を使い、自分で区分を決めない（`test_ingest_stage1.py` がコードで検査）。
- 残り（段 2 以降）: 既存の文書へ方針を埋め戻す（今は方針の無い古い文書は従来の推測で守っている＝安全側。13,227 ニュース・293 会話・特許 1 件。件数と中身を照合してから）、段ごとの版と再処理の一般化、削除の増分、news.sqlite3 の二重（Noesis 正本）、全文検索 3 方式、HTML の取り出しの集約、essence・rag_graph と Noesis の抽出の統合。
- **判定シート（2026-12-02・部品と試験まで）**: 資料の扱いの判定は `knowledge/policy_sheet.py` の 1 部品（決まりの表 CLASSIFY/PROTECT/USE・`decide(Facts)→Decision`・`read(doc)`）。**次の作業＝置き換え**: 読み取りハーネス（feat/reader-harness）と串刺し検索（feat/unified-search）が main に入った後、origin/main を取り込んで、intake.admit を `policy_sheet.decide` 呼びにし、protection／documents.allowed_for／pdf_tables.vlm_permitted／federated／noesis_migrate.classify を Decision を読む薄い関数にする。`tests/test_policy_sheet.py` の `OUTSIDE_KNOWN` を空へ近づける。
- **段 2（済み）**: 後の段（rebuild・essence・analysis・router の 8 か所）は `intake.effective_policy(doc)` で方針を読むだけ（`["ai_use"] == "prohibited"` の自前の分岐は試験 `test_ingest_stage2.py` がコードで禁止）。方針の無い古い文書・列と食い違う方針の読み替え（legacy）はこの関数 1 か所。文書ごとの段の版は `doc_stages` 表（`knowledge/stages.py`・追加の表だけ・開くたびに冪等に作る）に parser／splitter（と大きさ）／埋め込みモデル／方針の版と各段の完了印を持ち、`python -m app.knowledge.rebuild --changed-only [--apply]` が「版が変わった段以降だけ」を選ぶ（読み・分割が古い PDF は原本から取り込み直し・埋め込みのモデルが違うものは埋め込みだけ・原本の無いものと方針の版違いは manual に出すだけ）。既定（--changed-only なし）の振る舞いは変えていない。読み・分割の結果を変える修正をしたら `stages.PARSER_VER`／`SPLITTER_VER` を 1 上げる。
- **分割の使われ方の一覧（段 3 で 2 種類に絞る前の材料。絞るのは検索の品質を測ってから＝今回は絞らない・D4）**:

  | 分割 | 実装 | どこで使われるか | 記録される名前 |
  |---|---|---|---|
  | ページ印つきの段落（1200 字） | `knowledge/ingest.py paragraph_chunks` | PDF・テキストの取り込み（`ingest_pdf`/`ingest_text`、一般・特許）、ニュース（`news/rag.py`）、公開データの取得（`knowledge/sources.py`）、開発用の見本 | text/pdf + paragraph |
  | 条項（最大 2400 字） | `knowledge/ingest.py clause_chunks` | 規格の登録（`knowledge/standards.py` が `clauses=True`）・規格の作り直し | clause |
  | 再帰（既定・800 字／100 重なり） | `workflows/chunkers.py recursive_chunks` | `rag.add_document` の既定＝画面・API・ワークフローの `rag.build`・チャット添付・会話の資料（本番の 59 コレクションは全てこれ） | recursive |
  | Markdown 見出し | `chunkers.markdown_chunks` | Web・特許文献の URL 取り込み（`knowledge_router`・`patents/router.py` が文書ごとに指定） | markdown |
  | 親子 | `chunkers.parent_child_chunks` | コレクションの設定でだけ（本番では使われていない） | parent_child |
  | 請求項の分割 | `textproc.split_claims` | 特許の請求項の表示・分析（索引の分割ではない） | （記録しない） |
  | 根拠の抜粋 | `workflows/research_tools.split_passages`（700／1400 字） | Web 調査の抜粋の選び出し（保存しない・RAG の索引ではない） | （記録しない） |
  | 会話の圧縮 | `workflows/chat_compaction._chunks` | 会話の要約（RAG ではない） | （記録しない） |

  索引に入る分割は上の 5 つ。段 3 の候補は「段落（ページ印・paragraph）＋条項（clause）」と「再帰＋親子」の 2 系統に寄せること（paragraph と recursive の差は大きさと重なりだけで、検索の品質の差を測ってから）。
- 旧 `data/rag/*.db`（47 個）は未削除。`python -m app.knowledge.migrate --verify-legacy` で一致を確かめ、利用者の了承の後に `--clean-legacy --backup-dir` で移す。

## 2. いまの状態（2026-11-21）

- PR **#473** をマージ（`7a5a647`）、**ControlDeck v0.102** として Release（2026-11-21）。worktree `/data1tb/ControlDeck/knowledge-platform` は以後の作業用。
- 本番: `/data1tb/ControlDeck/app-strata`（main。正式 Release に追従）。**v0.102 を適用済み**（2026-11-21、利用者の指示で設定画面の更新と同じ経路から。監査に記録）。
- 旧データの取り込み済み（`./deck.sh knowledge-migrate --apply`、2026-11-21）: 旧 RAG 47 コレクション・187 文書・1,213 断片・1,213 ベクトル、ResearchDataHub の公報 1 件（原本・図 14 点はハッシュ一致、注釈 2）。旧 `data/rag/` は不変のまま残し、取り込み前の写しは `data/backups/knowledge-integration-20261121/`。
- PatentBuddy は起動時に片付いた（`data/features/patent-buddy/.retired`、データは `data/feature-data/patent-buddy` に残る）。
- 実装済み（PR #473）:
  - `backend/app/knowledge/`: 統合ナレッジストア（分野別 SQLite・2-gram 全文・RAM 行列のベクトル・RRF・機密区分）、旧データの取り込み、保存先の設定・バックアップ、規格の利用判定。
  - `backend/app/workflows/rag.py`: 既存の呼び出し口。中身は store へ。
  - `backend/app/patents/` と `frontend/src/pages/Patents.tsx`（`/patents`）: 案件・期限・請求項の版と構成要件・先行文献・クレームチャート・ローカル専用 AI 支援・公報の取り込み。
  - PatentBuddy をカタログから外し、導入済みなら起動時に片付ける（`features/registry.py` `RETIRED_FEATURES`）。
- 進行中（このラウンド R2）: §6 の一覧。

## 3. 構成とファイル地図

```
backend/app/knowledge/
  store.py             分野別 SQLite（general / patents / standards / news。news はニュースの記事＝公開情報、2026-11-23 追加）。collections・documents・bodies・chunks・
                       chunks_fts（2-gram）・vectors・blobs・document_assets・annotations・legacy_imports
  textproc.py          日本語 2-gram・規格番号の正規化・請求項の分割（RDH から移植）
  migrate.py           旧 data/rag/*.db（初回利用時にも）・RDH の library.sqlite3 の取り込み
  storage.py           保存先（target）と保存対象（category）の設定 data_dir/knowledge-storage.json
  backup.py            バックアップの世代・照合・空の場所への復元・blobs の移し替え・DB の移動
  storage_cli.py       ./deck.sh knowledge-storage
  standards_license.py 規格の保存・AI 利用の判定（fail-closed）
backend/app/patents/
  domain.py            段階・期限の目安・構成要件分解・AI 支援の指示文（RDH patents.py から移植）
  store.py             案件など（patents.sqlite3 に同居）
  service.py           横断検索・クレームチャート・ローカル専用 AI 支援（Jobs）
  judge.py             AI クレームチャートの判定（R3-3。patent_charts 表。引用が原文に無い ○/△ は ?）
  router.py            /api/v1/patents
backend/app/workflows/rag.py, rag_graph.py, chat_tools.py, chat_persist.py   既存の RAG と AI アシスタント
frontend/src/pages/Patents.tsx, api/patents.ts, navigation.tsx（ナビ: AI → Patent）
```

data_dir 配下: `knowledge/{general,patents,standards}.sqlite3`、`knowledge/graphs/`、`knowledge/blobs/ab/<sha256>`、`knowledge-storage.json`。
旧 `data/rag/*.db` は消していない。回収前のスナップショットは `data/backups/knowledge-integration-20261119/`（MANIFEST.json に SHA-256）。

## 4. 守ること（設計の不変条件）

1. 呼び出し側に DB（分野）を選ばせない。ID は `分野:番号`。ファイルをまたぐ JOIN・トランザクションを作らない（後で分けられるように）。
2. SQLite はネットワーク上の FS に置かない（`storage.validate`）。NAS は目印（`.controldeck-knowledge`）が一致するときだけ使う。
3. 機密区分: 既定は confidential。cloud LLM 向けの横断検索では会話外の confidential を返さない（`store.search_all`）。公開にするのは公式経路の公開資料か利用者が明示したものだけ。
4. 特許案件・ヒアリングの内容は **ローカル専用のモデル**（`ai_gateway.require_local_target`）でだけ処理。検証できなければ止める。クラウドへ回さない。
5. AI の出力は `basis=model_inference`・`review_status=unreviewed` で保存し、原文の事実と混ぜない。
6. 規格の本文は `standards_license.evaluate` が許すときだけ保存・埋め込み・LLM 入力。購入した ISO/IEC/JIS/ASTM は既定でメタデータのみ。
7. async の中で同期の SQLite・ファイル I/O をしない（`asyncio.to_thread`）。起動時に重い処理をしない。
8. UI: ControlDeck の部品（`components/ui.tsx` の BottomSheet・SegmentedTabs・EmptyState・IconButton、`PageHeader`）を使う。主操作 1 つ＋その他は奥へ。利用者が知らなくてよい情報（内部 ID・分野名・モデル名・スコア）は既定で隠し、「詳細」で開ける。

## 5. 開発・検証の手順（環境の落とし穴）

- 本番の worktree（`app-strata`）で作業しない。開発は `git worktree add` した別ディレクトリで。
- シェルには `CONTROL_DECK_CONFIG` が本番を指して入っている。テストは必ず `env -u CONTROL_DECK_CONFIG` を付ける。
- Python: `/data1tb/ControlDeck/runtime-lifecycle/.venv/bin/python`（requirements が同じなら流用。`./deck.sh test` は空の venv を作って PyPI に行くことがある）。
  - 集中: `cd backend && env -u CONTROL_DECK_CONFIG <venv>/bin/python -m pytest -q -p no:cacheprovider tests/test_knowledge_store.py tests/test_patents.py ...`
  - 全体: 同じ形で `tests/` 全部（約 2 分半）。毎回 1 件ほど入れ替わって落ちる既知の不安定なテストがある（`test_workflow_events`・`test_workflow_cache` など）。単独で通るか確かめる。
- テスト目録: `env -u CONTROL_DECK_CONFIG <venv>/bin/python -m app.maintenance.test_catalog`。テストを足す前に `docs/test-catalog.md` で同じ観点を探す。テストファイル冒頭に目的と根拠を書く。
- Frontend: worktree に `node_modules` が無ければ、`package-lock.json` が同じことを確かめて `runtime-lifecycle/frontend/node_modules` へ symlink（コミットしない）。`npm run build`。
- 画面: `env -u CONTROL_DECK_CONFIG ./deck.sh e2e patents.spec.ts`（ポート 18765 の使い捨てインスタンス）。PC 幅と 320px。
- マージ: `gh pr merge` は自動許可判定に止められることがある。止められたら利用者に「マージ許可」をもらう。Release は `gh release create ControlDeck_v0.NNN -R souten-yd/ControlDeck --target <sha> --title "ControlDeck v0.NNN" --notes-file ~/<file>.md`。本番は更新機能で入る（手で merge・再起動しない）。
- 外部からの取得（pip の Pillow・Docling、モデル）は利用者の了承が要る。調べるための Web 閲覧・検索は不要。

## 6. このラウンド（R2, 2026-11-21〜）の作業一覧

状態: ☐ 未着手 / ◐ 途中 / ☑ 済み

| # | 作業 | 状態 |
|---|---|---|
| R2-0 | 本書と引き継ぎの決まり（AGENTS.md） | ☑ |
| R2-1 | 特許・規格の RAG の方式を Web・コミュニティ・公式で調べて評価し採用（`research-patent-standards-rag.md`） | ☑ 文書単位・全文か骨格・確定した書誌グラフ・節分割・図表の説明 |
| R2-2 | 文書単位の検索と「全文を入れる」回答（コンテキストの長さに合わせる。入らなければ節単位） | ☑ `documents.py`・`context.py`。Patent の AI 支援・アシスタントの道具が使う |
| R2-3 | 書誌の関係グラフ（引用・引用規格・ファミリー・分類・版の置き換え）と検索での 1 hop 拡張 | ◐ 番号の関係（引用する・される・別の版）と 1 hop は済み。ファミリー・分類（IPC）は未 |
| R2-4 | 規格検索: 規格番号・版の索引、条項単位の分割、利用判定の適用、規格の画面 | ☑ Knowledge →「規格の管理」。登録前に判定と理由（既定で隠す）、旧版の自動判定 |
| R2-5 | PDF の取り込み: ページごとの文章（座標）・埋め込み画像・OCR・ページ画像、図・表・グラフを VLM で記述（未確認の推論） | ☑ ページ単位・OCR・図のページ画像（WebP）・埋め込み画像・VLM の説明に加え、2026-12-02 に座標つきの構造（見出し・段落・表の行列・図とグラフの軸の文字）の取り出し・図の WebP 化・軽い部品からの再構成（元のページと見比べる画面）を `knowledge/docextract.py`・`docview.py` で足した（pypdfium2・pdfplumber・Pillow。Docling は比較のみで本体に入れない） |
| R2-6 | AI アシスタントからナレッジ横断の検索（道具）。cloud なら機密を除く | ☑ `chat_tools.search_knowledge`（ローカル判定は local-only 契約と同じ） |
| R2-7 | 発明の音声ヒアリング（長時間の音声 → 文字 → ローカル AI が本質・構成要件・請求項案・追加質問に分解） | ☑ Patent → ヒアリング（話す）。区切りごとに保存、AI 支援「ヒアリングの分析」 |
| R2-8 | Patent 画面の UX 見直し（詳細を隠す・ControlDeck と統一）と API の実動作確認 | ☑ 文書の表示（DocumentSheet）・根拠は折りたたみ・内部情報は「詳細」。実 PDF（特開2026-116114）で取り込み・番号一致・骨格を確認 |
| R2-9 | テスト・評価 → マージ → Release → 本番へ反映 → 旧データの取り込み | ☑ v0.102、本番適用・取り込み・照合済み |

### R3（2026-11-21〜、統合後の再設計。詳細は計画 §10）

| # | 作業 | 状態 |
|---|---|---|
| R3-0 | 両リポジトリの計画の棚卸しと整合性の決まり（計画 §10.1・10.2） | ☑ |
| R3-1 | 文献ごとの AI 分析・分類辞書と審査基準・MCP の読み取りの道具 | ☑ `knowledge/analysis.py`、コレクションの種類（law・classification）、`agent_mcp` の `control_deck.knowledge_search`（cloud 扱い） |
| R3-2 | 収集元・検索語の自動検査（2026-11-22 に手動の承認から置き換え。`patents/egress.py`: 未公開の文章と 25 字以上連続で一致する塊だけ止め、言い換えの案を返す）・特許ウォッチ・期限の通知 | ☑ backend（`knowledge/sources.py`・`patents/watch.py`）と画面（案件の「ウォッチ」、公報タブの「公開データを取得」「取得先の設定」）。EPO・USPTO の鍵は利用者が登録 |
| R3-3 | AI クレームチャートの判定（`patents/judge.py`・`ClaimJudge.tsx`。○△×?、引用の実在確認で ? に落とす、人の行ごとの修正と確認済み、請求項・原文の版で stale） | ☑ 実装（本番での評価は `~/ControlDeck-評価/`） |
| R3-4 | 知識エッセンス（抽出・レビュー）。PatentBuddy の K1a〜K2（#29〜#33）を作り直す。段 K1 | ☑ K1a・K1b・K2（横断検索・比較）完了 |
| R3-5 | 知識マップ・横断比較・Idea Canvas。PatentBuddy の K3〜K5・3 段の画面（#34〜#38、#23 の関係の保存）を作り直す。段 K2〜K5 | ◐ 横断比較（K2）・知識マップ・技術仮説のリンク（K3）・3 段の画面（K5。2026-11-29）は済み。Idea Canvas（K4。根拠を版つきで固定して保存する API）は未 |
| R3-6 | 集計・一括取り込み/書き出し・保存先の画面・PDF の精度 | ◐ 集計（特許の分析）を前倒し: 書誌の読み取り（1 ページ目の OCR）・`/api/v1/patents/analytics`・類似マップ・案件に近い公報・書誌の手直し。画面は R3-UI。**一括取り込み・書き出しと CLI は 2026-11-29 に実装済み**: `POST /api/v1/knowledge/collections/{name}/import`（`workflows.edit`）・`GET .../export`（`workflows.edit`。全文の一括の複製なので 2026-11-29 Claude のレビューで run から上げた）、`./deck.sh knowledge-import` / `knowledge-export`、上限（64 MiB・20 万行など）・本文 SHA-256 と識別子による重複判定・壊れた行（行番号と理由を最大 200 件）・CSV 無害化・監査 `knowledge.bulk_import/export`。**守り（Claude のレビュー）**: 機密のコレクションでは行の public を機密のまま入れる（`allow_public` を明示したときだけ公開）・規格の分野は一括で出し入れしない・行の解析はスレッド。詳細と試験件数は `docs/implementation-status.md` の同日節。**残り**: 集計画面・保存先の画面・PDF の精度 |
| R3-UI | Patent を ControlDeck のページとして作り直す・分析のダッシュボード | ☑ `/patents`（案件・分析・公報）、`/patents/:id`（左に節、右に次の期限・次にやること）。Fable が作成し Claude が確認 |


### PatentBuddy の未反映の内容の反映（2026-11-21 利用者「PatentBuddy の開いている PR は閉じてよい。開発した内容は ControlDeck にルールに従って反映して」）

PatentBuddy の Draft PR #10・#23・#24・#29〜#40 は 2026-11-21 に閉じた（書き込みなし。PR とブランチは残っていて参照できる）。
#10（AI クレームチャート）・#24（公報の取得）は ControlDeck に実装済み（R3-3・R3-2）。残りを次の順で **作り直す**（PB の PR をそのままマージしない）。

**持ち込まないもの**: PB 独自の認証（qlk_・qle_ のトークン、Unix ソケットの scope）、RDH の SQLite（document_analyses）を保存先にすること、Add-on の Host 改変（addon_host・addon_jobs・generation_contract の複製）、PC 側の vector_cache（2GiB）、素の JavaScript の画面、ソース文字列の grep で済ませるテスト。
**合わせるもの**: ControlDeck の権限（RBAC）と監査、ナレッジの保存先（knowledge のストア。文献の分析 R3-1 の隣）、検索の入口は `knowledge/documents.search_documents` 1 つ（計画 §10.2 の 5）、3 層（原文・知識・アイデア）、`basis=model_inference`・`review_status=unreviewed` の固定、引用は原文の版（revision）と Unicode の位置で持ち、版が変われば stale、人の判断は追記だけ（epoch は単調増加）、React の部品・`docs/ui-ux-guidelines.md`、挙動を確かめるテスト（目的と根拠）。
**LLM**: 抽出・比較・Idea Canvas の AI は **ローカル専用**（`local_only=True` と機密の印。2026-11-21 利用者「Patent の特許フローはローカルでしか使えないように」）。Idea Canvas は利用者の発明そのもの。

| 段 | 内容（PB の PR） | ControlDeck での作り方 | 状態 |
|---|---|---|---|
| K1 | 知識エッセンス: 抽出の契約（8 種: 課題・原因・原理・作用機構・実装・効果・制約・応用、1 文献 12 件まで、引用 1200 字まで）・ローカル AI での生成・検めて保存（引用が原文のその位置に 1 回だけあること、版の一致）・人のレビュー（承認・却下・差し戻し、追記だけ、版が変われば stale で旧承認は戻らない）・文献の画面のカード（#29〜#33） | `knowledge/essence.py`（契約と検め）・Job でローカル AI（`knowledge/analysis.py` の呼び方を使い回す）・ナレッジのストアに表を足す・API は `/api/v1/knowledge/documents/{id}/essences`（見る・始める・レビュー）・文献の画面（DocumentSheet）にカードとレビューの操作 | ☑ K1a・K1b |
| K2 | 承認済みのエッセンスの横断検索と、別文献 2〜3 件の比較（#36） | 検索は `search_documents` を通し、承認済みのエッセンスだけを返す（版と引用を再照合）。比較は並べて見せるだけ（AI の判断を足さない） | ☑ `knowledge/cross.py`・Knowledge の「知識の横断」タブ |
| K3 | 知識マップ（1〜2 hop、読み取りだけ）と技術仮説のリンク（承認済みの知識の間に `basis=inferred` で明示登録 → 別の操作で承認）。#23 の関係の保存（根拠つきのノード・エッジ、版で stale）を最小限（#34・#35・#23） | ナレッジのストアに関係の表（R2-3 の書誌の関係と同じ置き場に寄せる）。上限（ノード 61・エッジ 60）と打ち切りの表示 | ☑ `knowledge/map.py`・`knowledge/links.py` |
| K4 | Idea Canvas: 利用者が自分の言葉で発明の仮説を書き、根拠（承認済みのエッセンス 0〜3 件）を固定して版で保存。AI は作らない・保存しない・出願しない（#37） | ローカル専用。保存時に根拠の版と承認を再照合。アイデアから特許の案件を作る導線 | ☐ |
| K5 | 資料 → 知識 → アイデアの 3 段の画面（PC 2 列・iPhone 1 列、引用元へ行って戻る）（#38） | Patent / Knowledge の React の画面として作り直す | ☑ `/knowledge/flow`（`features/knowledge/FlowBoard.tsx`・`FlowIdea.tsx`・`FlowEntry.tsx`。2026-11-29）。3 段目は K4 の API が無いので、Patent の案件（作成・概要・先行文献 A）へ書く。K4 ができたら `FlowIdea.tsx` の保存先を替える |
| K6 | 容量の表示・図の候補の位置・PNG/WebP の圧縮（#40 の一部）。Knowledge Atlas（#39）は K3 の後で要否を決める | R3-6 にまとめる。公報の取得（EPO・USPTO）は ControlDeck の `knowledge/sources.py` を使い、PB の取得は持ち込まない | ☐ |

**進め方**: 段ごとに PR。実装は開発用の箱の OpenCode（`docs/HANDOFF-opencode-dev-environment.md`。モデルの順番は GLM-5.3 → 無料の高性能 → ローカル）に任せ、Claude（Opus）が指示書・監査・実機の確認・マージを持つ。箱に渡すのは PatentBuddy と ControlDeck のコードだけで、利用者の発明の内容（案件のデータ）は渡さない。PB の diff は `gh pr diff <番号> -R souten-yd/PatentBuddy` で読む。

## 7. 未決事項（利用者に確認すること）

- QNAP 上の QnapLibrary に実データがあるか（あれば閉じる前に回収）。
- 公式経路の公開公報を承認なしで cloud LLM に渡してよいか（いまは機密扱い、手動で公開にできる）。
- 規格の組織契約・書面許諾の有無（あれば規格の本文を AI に使える）。
- Pillow（WebP 保存）・Docling（レイアウト解析）の導入（外部からの取得）。
- PatentBuddy・ResearchDataHub リポジトリを閉じる時期（`PLAN-knowledge-platform.md` §6）。PatentBuddy の Draft PR は 2026-11-21 に閉じた（利用者の指示。書き込みなし）。リポジトリの Archive は反映（K1〜K6）が済んでから。

## 8. 外部の状態

- `qnaplibrary.service`（RDH v0.5.10、**利用者のサービス**（`systemctl --user`）。システムのサービスではない）は 2026-11-21 に利用者の指示で停止・自動起動を無効にした（ポート 17871 も閉じた。データ `/data1tb/ResearchDataHub/data` は残す）。それまでこの PC で稼働していた。中身は ControlDeck へ取り込み・照合済み。**最終的に削除する**（利用者合意 2026-11-21）。手順: 停止・無効化（データは残す）→ リポジトリを Archive → データとアプリを削除。削除の前に利用者に確認する。QNAP 上の QnapLibrary に実データがあるかは未確認。
- `cdapp-feature-patent-buddy.service` は v0.102 で停止・撤去済み。
- `/data1tb/ResearchDataHub-standards-license`: RDH 側に書いた規格判定のローカルブランチ（未 push）。ControlDeck へ移したので不要。
- GitHub: souten-yd/PatentBuddy（Draft PR #10・#23・#24・#29〜#40 は 2026-11-21 に閉じた。ブランチは残す）、souten-yd/ResearchDataHub。Archive は反映の後。

## 9. 作業記録（新しい順に追記）

- **2026-12-04 2 段組みの左右が 1 行につながる不具合（fix/two-column-layout）**: 2 段組みの PDF の左右の段が 1 行につながる不具合（2026-12-04 利用者）。原因は 2 つ: (1) 配置（docextract）は語の隙間が max(2.6×字の大きさ, 20pt) を超えないと行を割らず、狭い溝（約 10〜15pt）の本では左右の段の同じ高さの行が 1 つの Seg・塊になった。(2) 文字の読み取り（pdf_ingest）は `pdftotext -layout` で、これは左右の段を 1 行に並べるため、検索の断片（chunks）も文をまたいで壊れていた（検索の質に影響あり）。直し: `docextract.find_gutter`（ページ中ほどの、どの行もまたがない縦の帯）で溝を見つけ、溝をまたぐ語の無い行は溝で割る（既存の `_columns` が左の段→右の段に並べる）。`pdf_ingest.is_two_column`（-layout の文字で、左右の両側に 20 字以上ある行の大半が同じ桁に空きを持つ）が真のページだけ `pdftotext`（-layout なし＝読み順）へ替える。語の切れ目は字の大きさに比例（`x_tolerance_ratio=0.15`・脚注で空白が消えない）、`clean_words` が `(cid:N)` を出さず（写像は分からないので推測の置き換えはしない）・頭文字だけ大きい小さな大文字（D EFINITION）を 1 語へ戻す。STAGE_VERSIONS: text 2→3・layout 1→2・chunks 1→2（既存資料は `POST /knowledge/reader/refresh` の stages に text・layout・chunks を指定すると読み直しの対象。既定の段は表とグラフのまま）。試験: `backend/tests/test_two_column.py`（公開の 2 段組み PDF が手元に無いため試験内で組み立てる）。
- **2026-12-04 表の読み取りを速く正確に（feat/table-reading-fast）**: 並列（`pdf_tables.refine_pages` の `concurrency`・既定 4）・標準の段の構造の確かめ（`structure_issues`）・表専用 VLM（`vision.table`・Sly-Radiance の `doc_vlm=table`・MinerU2.5・OTSL）・GPU を専有する一括モード（`reader/exclusive.py`・調停役の `begin_exclusive`）。実測は `~/ControlDeck-評価/2026-12-04-文書専用VLMの実測.md`。**本番での登録は未**: MinerU2.5 の重み（`/data2tb/LLM/MinerU2.5-2509-1.2B`）を Sly-Radiance の `doc_vlm=table`・util 0.5・16 系列・context 16384 で登録する。登録のとき、Sly-Radiance の像の版（既定の固定は 1.13.4。実測は 1.15.6）を確かめる。残り: 機械の抽出（docextract）の塊をまたぐ並列は未（table_base が前の塊に依存）・MinerU の CUDA graph は未確認（専有の util 0.85 でも eager）・グラフは今の送り先のまま。
- **2026-12-04 取り込み品質の段・手元の VLM の範囲・断念した図表の画像（feat/ingest-quality-tiers）**: `knowledge/reader/tiers.py`（速い・標準・高品質・最高。既定は設定。文書の `meta.reader.quality`）と `reader/giveup.py`（抽出を断念した図表を枠の画像で残す）を足した。`ai_use=local_only` の文書の図表は手元の VLM にだけ渡す（判定シート `u-local-only`・行き先の保証は `pdf_ingest.vlm_ask` の 1 か所）。購入した規格（prohibited）は全段で渡さない。高品質以上は機械と VLM の両方で読み、食い違いは `block.versions`（auto の版）に両案を残して `block.compare` に印。次の手: ①文書専用の小型 VLM（PaddleOCR-VL 0.9B・MinerU2.5 1.2B・dots.ocr 3B・olmOCR-2 7B）の AMD での動作確認と、自前の表 30〜50 件の単体測定（調査 §8。取得は利用者の許可が要る）②最高の段の「文字層との欠落率」の実データでの確認 ③実物の規格・論文・特許での段ごとの時間の測定。詳細は `docs/implementation-status.md` 2026-12-04。

- **2026-12-02 Knowledge の整理**: タブを 探す・資料 の 2 つにした（知識の横断は探すの種類「知識」と比べる台、規格の登録は資料の規格の ＋、古い URL は移す）。探すは入口つきに作り直し、検索の呼び出しは `frontend/src/api/searchApi.ts` の 1 か所（串刺し検索 `GET /api/v1/search` へ差し替える所）。同じ公報の 2 つの文書は一覧で 1 件にまとめる（`library.merge_same`・表示だけ）。詳しくは `docs/implementation-status.md` の同日の節。
- **2026-12-02 資料の管理の改修**: 「資料の管理」を分類ごとの文書の一覧（特許が最初・大分類 A〜H・出願人・年・発行元・検索・ページ送り）と全幅の詳細（要約・課題／解決手段／効果・独立請求項・書誌・見比べ・図と表）へ作り直した。API は `GET /knowledge/documents`（`knowledge/library.py`。検索は search_documents の 1 本）。コレクションの管理は「取り込みと設定」の中。meta の形は 2026-12-02 の約束（summary・pub_number・assignees・cpc・section・publisher・doc_number…）で、無い項目は biblio・standard・識別子で補う。**次の手**: T3（特許）・T2（FAA・MIL）の meta が入ったら実データで確かめる。Knowledge を開いたときの最初のタブは「探す」のまま（「資料の管理」を最初にするなら `pages/Knowledge.tsx` の tab の既定値 1 か所）。

- **2026-12-02 文書の構造の取り出し・軽量化・再構成（feat/doc-extract-rebuild）**: `knowledge/docextract.py`（pypdfium2＋pdfplumber＋Pillow。文字の無いページは Tesseract の TSV の座標。表は罫線から行列、図は埋め込み画像・線の固まり・罫線の図〔RFC の +--+〕を切り出して WebP、グラフは軸の文字つき、見出しは文書全体の本文の大きさで判定、ヘッダー・フッターは furniture、2 段組は谷で左右に分ける）・`knowledge/docview.py`（レイアウト JSON と図の WebP を blob に保存〔asset role=layout・layout_figure〕・再構成の HTML〔位置どおり／読む順〕・元のページを原本から都度描く）。`ingest_pdf` が取り込みの一部として実行し、表と図の説明を検索の断片（locator に page・kind・id・bbox）にする。API は `/knowledge/documents/{ref}/layout|pages/{n}/rebuilt|pages/{n}/original.webp|tables|figures`、画面は文書の詳細の「軽量な原本と元のページの見比べ」（`RebuildView.tsx`）。`stages.PARSER_VER["pdf"]` を 2 へ（既存の PDF は `rebuild --changed-only` で作り直し対象に出る）。`biblio` に RFC の識別子を追加。Docling は別の venv で比べた（`docextract.from_docling` が出力を同じ形へ変換する。本体の依存には入れない）。評価と写真は `~/ControlDeck-評価/2026-12-02-特許・規格の文書の抽出と再構成.md`。既知の限界: 罫線の無い表は取れない（Docling が強い）・OCR のページの見出しは大きな行だけ・数式は文字の断片になる・OCR は pdf_ingest と二重に走る。

- **2026-11-30 N3（PC の写し）**: `backend/app/knowledge/noesis_replica.py` を追加（既定は切・分野を選ぶ・`/changes?shard=` で追いつく・上限と LRU・金庫は暗号化＋ローカル LLM だけ）。設定は News の「PC の写し」。読み出しの切り替え（N7）は未着手で、つなぎ口は `readable_shards`・`get_document`・`list_documents`。詳細は `docs/implementation-status.md` の 2026-11-30。

- 2026-11-29 Claude（画面だけ。backend は変えていない）: Patent の画面の磨き込みと K5。
  一覧に全案件の期限の線と期限が近い順のカード、案件に切れないタブ・期限の帯・出来事 → 今日 → 期限の時系列、請求項に構成要件 × 文献の対応表。
  K5 は `/knowledge/flow`: 資料（串刺し検索 `GET /search`。2026-12-13 に `/knowledge/find` から替えた）→ 知識（文献ごとの essences か `/knowledge/essences/search`。承認済みだけ根拠にできる）→
  引用元（本文の `[start, end)` に印。合わなければ本文から探し、無ければ引用だけ出す）→ アイデア（利用者の言葉。AI は書かない）。
  **足りない API（提案）**: (1) K4 の Idea Canvas（アイデアの版・根拠 0〜3 件の版と承認の再照合・アイデアから案件へ）。いまは案件の概要と先行文献 A の
  関連のメモに書くだけで、根拠の版は固定されない。(2) 言葉なしで承認済みの知識を新しい順に返す入口（いまの検索は言葉が要るので、3 段の画面は検索から始まる）。
  (3) 引用の前後だけを返す入口（`GET /knowledge/documents/{ref}` は画面で読める範囲までなので、長い資料の後ろの引用は位置を示せない）。
  (4) 案件の一覧に、段階の総数・先行文献の数・未確認の AI 支援の数（カードに出すには 1 件ずつ取りに行く必要がある）。
  試験は `frontend/e2e/patents-ux.spec.ts`（模擬のデータ `e2e/fixtures/patents-mock.ts`）。
- 2026-11-29 Nexarch タスク #5（文書）: 一括取り込み・書き出しの内容を `docs/implementation-status.md` の同日節に文書化（API 2 つ・CLI 2 つ・上限・同じ文書の判定・壊れた行の扱い・`published_at` を meta へ・CSV の無害化・監査・権限・試験件数・未確認事項を実装済み／未実装に分けて記載）。この文書の R3-6 に完了と残り（集計画面・保存先の画面・PDF の精度）を反映。`./deck.sh route-map` と `./deck.sh test-catalog` を再生成し、差分なし（外への通信ルートの増加なし）を確認。試験: `tests/test_knowledge_bulk.py` 22 passed、knowledge 系 `tests/test_knowledge*.py` 106 passed、`tests/test_route_map.py` 9 passed。

- 2026-11-27 ハブの関係・概要で検索の語を広げる（`knowledge/hub_expand.py`・`hub_expand_eval.py`）。RAG は既定オン（言い方の違いで Recall@10 +0.08）。**特許の検索への拡張は実装済みだが既定オフ**: ハブ（ニュース中心）が特許・半導体の語を持たず、無関係な語が足されて下がった。ハブに技術文書・特許の Things が入ったら `hub_expand_eval build/run` で測り直し、`news.hub.features.expand_patent` を再判断する。画面（先行文献の検索）に「広げた語」（理由つき・× で外せる）を出す。

- 2026-11-25: 統合ナレッジ基盤（ControlDeck × Noesis）の計画と採否を `docs/PLAN-integrated-knowledge.md` に書いた（棚卸しの結果: Deep Research・GitHub 調査・Web 調査の結果は保存されていない、arXiv・GitHub・HF の構造化は無い）。実装は Noesis の完成の後。

- 2026-11-22 GLM-5.3（開発の箱の OpenCode、K3）: 知識マップ・技術仮説のリンク。
  `backend/app/knowledge/map.py`（読み取りだけ。`GET /knowledge/documents/{ref}/map?hops=1|2`。
  1〜2 hop の文献を related_documents で広げ、承認済み・今の版のエッセンスをノードとエッジで
  返す。上限 61/60・1 文献 8 件、超えたら truncated。LLM なし）と `links.py`（承認済みの
  エッセンスどうしを利用者が明示して結ぶ。basis=inferred 固定・理由必須・作成は未確認で
  承認・却下は別操作・追記だけ。どちらかが失効したらリンクも stale、stale にはレビューを
  付けられない。判定は K1 の list_essences に任せる）。store.py に `_carry_links`・
  `_delete_link_rows`（文書の差し替え・削除でリンクの付け直し・削除）を足した。
  画面は DocumentSheet に「知識マップ」（SVG 手書きの放射図）と「知識のつながり」、
  エッセンスのカードに「別の文献の知識と結ぶ」（相手は K2 の横断検索から選ぶ）。
  テスト `test_knowledge_map.py`（9）・`test_knowledge_links.py`（14）+ knowledge 系回帰 57、
  E2E `knowledge-map.spec.ts`（2 passed。1280/320・ライト/ダーク、API 差し替え）+ 回帰 13。
  レビュー役（別のモデル）の critical 1・major 4・minor 3 を直し（削除の SQL バインド・
  分野違いの同番号・削除で他分野に残る target のリンク・メモ未送信・SVG のはみ出し・
  レビューの epoch・HOP_DOCS の印・try の位置）、再レビューの major（レビュー表に後から
  足した列の ALTER 移行が無く列の無い DB で 500）も直した。詳細は implementation-status
  の同日の行。
  PatentBuddy #34/#35/#23 から変えた点は implementation-status の 2026-11-22 の行に。
  撮影 PNG の目視は未確認（このモデルは画像を読めない）。

- 2026-11-22 GLM-5.3（開発の箱の OpenCode、K2）: 承認済みの知識エッセンスの横断検索・比較。
  `backend/app/knowledge/cross.py`（新規）+ router に `POST /knowledge/essences/search`・`/compare`
  （読み取りだけ。権限は既存の閲覧 workflows.run）。検索は search_documents（consumer=local。prohibited
  の文献は出ない）→ K1 の list_essences（版・レビューの判定を使い回す）→ 引用を原文ともう一度突き合わせ
  （合わないものは出さない）。1 回の走査 40 文献・応答 50 件・続きは next_cursor。比較は別の文献 2〜3 件を
  種類ごとの表に並べるだけ。画面は Knowledge の「知識の横断」タブ（`features/knowledge/EssenceCross.tsx`）:
  検索 + 種類の絞り込み → カード（文献への導線・引用の折りたたみ・承認の日時）→ 比較に加える（2〜3 件）→
  種類ごとの表（320px は横スクロール）。何も承認されていないときの案内。E2E
  `knowledge-essence-cross.spec.ts`（5 passed。1280/320・ライト/ダーク・API 差し替え）と knowledge・
  patents 系の回帰（backend 40・E2E 8）。レビュー役（別のモデル）を 2 回通し、major 1 件
  （ページ送りで文献の途中を切ると残りが永久に出ない）を含む指摘を直して再レビューで合格。

- 2026-11-22 GLM-5.3（開発の箱の OpenCode、K1b）: 知識エッセンスの画面。`frontend/src/features/knowledge/EssenceSection.tsx`
  （DocumentSheet の「知識エッセンス」の節）・API を `api/knowledge.ts` に追加・Job の進捗表示を `features/knowledge/JobProgress.tsx`
  へ移して共用。抽出の開始（ローカルのモデルが無い 503・利用条件 422 は理由をそのまま表示）→ 種類ごとのカード（要約・
  AI の推論（未確認）・引用の折りたたみ・前回のレビュー）→ 承認・却下・差し戻し（メモ任意）→ stale の印・捨てた件数・
  見るだけの利用者への出し分け。E2E `knowledge-essence.spec.ts`（5 passed、1280/320・ライト/ダーク、API は差し替え）と
  knowledge・patents の回帰（17 passed）。本物のローカルモデルでの抽出と撮影 PNG の目視は未確認（検証用インスタンスに
  モデルが無い・このモデルは画像を読めない）。

- 2026-11-21 Claude: 利用者「各ボタンなどの機能動作も確認して」。`frontend/e2e/button-sweep.spec.ts`（Patent・Knowledge のボタンを入力を入れて押し、結果まで確かめる。押した一覧は test-results/button-sweep.json）。
  見つけて直した不具合 2 件: (1) 埋め込みのサーバーに届かないと資料の取り込みが丸ごと失敗していた → 本文と全文索引は残し、埋め込みは「作り直し」で後から（`rag.add_document` の embedded/embed_error）。
  (2) 作り直しで一部が失敗しても Job が「成功」と出ていた → `rebuild.apply_job` が失敗の件数と理由を出して Job を失敗にする。
  本番の画面での確認は Chrome 拡張がつながらず未実施（利用者が Chrome をつなぐと選択）。v0.106 の判定の本番評価は `~/ControlDeck-評価/2026-11-21-AIクレームチャートの判定.md`（近い公報 ○3△1・遠い論文 ×1△3、引用 7 件すべて原文にあり）。

- 2026-11-21 Claude: R3-3 AI クレームチャートの判定。請求項 N × 1 件の文献を構成要件ごとに ○△×? で判定（ローカル専用・Jobs・`patent_charts`）。
  ○/△ は原文からの引用が必須で、NFKC・空白と句読点を落とした原文に引用が無ければ「?」に落とす（「…」の省略は前後の塊がそれぞれあれば可、6 文字未満は根拠にしない）。
  人が行ごとに判定を直す（human_verdict、直すと未確認へ戻る）・確認済み/不採用。請求項の版・原文の版（analysis.revision）が変わると stale。
  文献が予算に入らなければ骨格＋請求項に当たった箇所を渡し、引用の照合は常に全文で行う。AI に渡せない文献（規格など）は 422。
  ついでに Patent の入力欄の幅の不具合（`input` の w-full が w-28 に勝ち、「クレームチャートを作る」が縦に潰れていた）を `inputBase` で直した。
  テスト `tests/test_patent_judge.py`（5）、全体 1894 passed、E2E patents 9（判定の表示は応答を差し替え、PC 幅・320px）。
  決まりを追加（#501）: 評価は本番で行い、結果を `~/ControlDeck-評価/` に日本語で残す（AGENTS.md「評価は本番で」）。

- 2026-11-21 Claude: v0.104 を本番へ適用し、`./deck.sh knowledge-rebuild --apply` を実行（利用者の了承済み、事前の写しは `data/backups/knowledge-before-rebuild-20261121/`）。AI の回答 65 件を推論に、公報を原本から作り直し（書誌・ページ・図のページ 12）。ただし埋め込みが「1 件 512 トークンまで」で断られ（日本語 1200 文字の断片）、図表の読み取りは CLI がサーバーの外で GPU の順番待ちを通れず動かなかった。埋め込みに送る文字を 600 で切る・図表の読み取りは画面の「作り直し」（サーバーの中）だけにする修正を入れた。**本番では、作り直しの画面から図表の読み取りを 1 回実行する必要がある。**

- 2026-11-21 Claude: R3-2 の画面と Patent の作り直し（Fable）を合わせた。本番の RAG を調べ、AI の回答 57 件が原文扱い・別の会話の資料が横断検索に混ざる・公報に埋め込みと書誌が無いことを見つけ、会話の資料は会話の中だけ、AI の回答は推論、`./deck.sh knowledge-rebuild`（作り直し）を作った。案件を消してもウォッチ・候補・通知の記録が残り、番号の使い回しで次の案件に出る不具合を直した（Fable が E2E で発見）。結果は日本語で書く決まりを AGENTS.md に追加。全体 1887 passed、E2E 14 passed。

- 2026-11-21 Claude: v0.103（#498）を Release・本番へ適用。R3-2 の backend（EPO OPS・USPTO ODP・OpenAlex・RSS・GDELT の取得、検索語の公開確認、ウォッチ、期限の通知は案件名なし）をブランチ `feat/knowledge-r3-2`（worktree `/data1tb/ControlDeck/knowledge-r3-2`）に。全体 1882 passed。SQLite の表の有無を接続ごとに確かめるよう変えた（inode は使い回される）。Patent の画面は Fable が `feat/knowledge-r3`（worktree knowledge-platform）で作業中、終わったら r3-2 に載せて 1 つの PR にする。

- 2026-11-21 Claude: 利用者「特許の開発フローが浮いた窓になっている。ControlDeck と統合した UI/UX に」「グラフで傾向・書誌・請求項・類似特許を見る機能はどうなっているか（Fable を使ってよい）」。確認すると、RDH の集計画面は未移植、PB の 10 種のグラフは ChatGPT の会話内で作った試作で、アプリには無かった。書誌の読み取り（JP 公報の INID、1 ページ目の書誌が画像なら OCR。実公報で出願人・IPC・日付・請求項の数を取得）と分析の API を作った（`patents/analytics.py`、テスト `test_patent_analytics.py`）。画面は Fable の子エージェントに frontend だけを任せた。PR #498（R3-1）はマージ待ち（自動許可の判定で止まった）。

- 2026-11-21 Claude: R3-1。文献ごとの AI 分析（要約・請求項の確認、ローカル専用、原文が変わったら stale として持ち越す）、審査基準・分類辞書のコレクションと AI 支援への引用、MCP のナレッジ検索（cloud 扱い）、資料の作成画面で詳細設定を隠した。全体 1869 passed（落ちた 1 件は既知の不安定なテスト）、E2E knowledge・patents 通過。

- 2026-11-21 Claude: R3 を開始。RDH・PB の計画を棚卸しし、統合の決まり（3 層・根拠の版・外部へ出る 4 経路・ローカル専用・検索の入口は 1 つ）を計画 §10 に書いた。RDH main にあって未移植だったもの（ウォッチ・期限の通知・分類辞書・審査基準・文献ごとの分析）を見つけた。

- 2026-11-21 Claude: v0.102 を本番へ適用（自動更新が 40 分ほど適用しなかったため、利用者の指示で更新の経路を直接呼んだ）。PatentBuddy の自動撤去を確認。旧データを取り込み、件数とハッシュを照合。起動直後に Add-on の health 取得の失敗が 1 回（撤去の最中、再発なし）。

- 2026-11-21 Claude: 画面（Knowledge の探す・資料の管理・規格の管理、文書の表示、Patent のヒアリング）。E2E `patents`・`knowledge`（1280/320）通過。実 PDF で本文冒頭の番号を自分の番号とする・要約の切り出しを直した。

- 2026-11-21 Claude: R2 の backend（文書単位の検索・全文か骨格・書誌の関係・規格・PDF の取り込み・アシスタントの道具・ヒアリングの記録と分析）。テスト `test_knowledge_documents.py` ほか 87 件通過。schema の覚え書きをファイルの inode で持つよう直した（ファイルが置き換わると表が作られない不具合）。

- 2026-11-21 Claude: 方式を調査して採用（research-patent-standards-rag.md）。
- 2026-11-21 Claude: 本書を作成。R2 を開始。PR #473 に Patent 画面・PatentBuddy 撤去・保存先の設定まで入っている（全体テスト 1859 passed、E2E patents 通過）。
- 2026-11-19 Claude: 統合ストア・旧データの取り込み・規格の判定・保存先の設定（PR #473）。本番データの複製で取り込みのリハーサル成功。
- **2026-12-02 読み取りハーネスの共通化（feat/reader-harness）**: PDF・EPUB の読みを `knowledge/reader/` の 1 本に。段（原本→文字層／OCR→配置→表→グラフ→図の説明→断片→profile→要約→索引）は同じ形（版・モデル・時間・警告）で meta.reader に残り、版（`core.STAGE_VERSIONS`）が上がった文書だけを Job `knowledge.reader_refresh`（`POST /knowledge/reader/refresh`・段を指定・`include_local` で VLM を渡せない文書も VLM なしの方法で）が読み直す（`table_refine` はその薄い呼び出し）。種類ごとの違いは `profiles.py` の表だけ（patent・standard・paper・book・general）。図表の読み方は方法を複数登録し（`core.register`）、正解が無くても測れる点数で選ぶ。グラフは VLM に軸・色・題だけ返させ、点は文字層の目盛りで較正して数値化（`digitize.py`。ベクター／画素。合成 52 曲線で最大誤差 0.74%・704F 実物で標準偏差 0.2〜0.6%）。図表 1 つ単位の読み直し・採る・戻す・印は `reader/blocks.py` と画面「図表の読み直し」。論文・本（EPUB は標準ライブラリだけ）は資料集の種類 paper・book で入口 `reader/register.py`（扱いの判定は intake の 1 か所。判定シートへ置き換えるのはここだけ）。評価は `~/ControlDeck-評価/2026-12-02-読み取りハーネスの共通化.md`。本番の 11 規格・12 特許の読み直しはマージ後に Job で流す。
- **2026-12-01 N4 機密版（feat/migrate-vault）**: 一般の分野の機密 298 件（チャット添付 249・papers 49・守る資料 0）を Noesis の金庫 `general_vault` へ移す道具を足した（`noesis_migrate --sensitivity confidential`・`purge`）。写しで 298 件を移し、照合（件数・中身の指紋・埋め込み 1,601・全体の指紋）が一致、再実行の差分 0。**本番は未実行**。落とし穴: ①連携の鍵に vault を持たせるには、つなぐ前に Noesis の設定 `link.allow_vault`（画面に項目が無い。管理者のログインで `PUT /api/v1/news/settings`。設定は丸ごと置き換えなので GET してから）②金庫の分野 `general_vault` は管理者が `POST /api/v1/knowledge/shards` で足す ③Noesis の金庫は ai_use を local_only に上げる（照合の期待値も local_only）④`CONTROL_DECK_CONFIG` を差し替えると既定の埋め込みのモデル名が読めず全件「作り直し」の印になる（`--embed-model embed-bge-m3` を明示）。
- **2026-11-30 N4・N7 の土台**: `knowledge/noesis_migrate.py`（一般の公開の知識を Noesis へ。plan/apply/verify/copy-public。本番は `--linked --confirm-production`）と `knowledge/noesis_shadow.py`（影の読み。2026-12-13 に廃止）。本番の general は公開 0 件で、移す中身はまだ無い。N7 の本体（読みの切り替え）は、Noesis の検索に語の OR・順位付けが入ってから（評価 `~/ControlDeck-評価/2026-11-30-N4の写しでの移行と影の読み.md`）。落とし穴: Noesis の入口は識別子の中の URL・DOI を正規化して別の名前にする（識別子は `/ : @` を符号化）。
