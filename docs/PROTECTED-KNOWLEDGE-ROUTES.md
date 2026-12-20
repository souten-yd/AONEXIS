# 守る資料の関所（knowledge の出口は 1 か所）

2026-12-20 に書き直した。以前の版（2026-12-15・鍵つき会話から Noesis の金庫を読む設計と静的レビュー）は、下の「次の段」へ移した。
設計と棚卸しは利用者の手元（`~/ControlDeck-評価/配線の統廃合-20261220/`）。

## 利用者の決まり（2026-12-20）

| # | 決まり |
|---|---|
| R1 | ローカルの LLM（この PC と home_lan の推論の機械）は資料を無制限に引ける。**ただし規格のライセンスの判定が AI 利用を禁じた資料（`ai_use=prohibited`）は別の区分 `license_prohibited` で、ローカルにも出さない**（利用者 2026-12-20 の変更。後から契約で許されたら表で変える） |
| R2 | 外部のモデル（`cloud:`・RunPod などの VPS・手元と確認できない機械・クラウドの CLI の担い手）は守る資料を引けない |
| R3 | 鍵の会話は外部のモデルに切り替えられない。黙って置き換えず、選べないようにして理由を出す。送られても断る（409） |
| R4 | 自分の特許の案件とアイデアだけは、会話に鍵があるときだけ検索できる |
| R5 | 判定は knowledge の関所 1 か所。規則は表（データ）で持つ。**検索語は検査しない**（守るのは Noesis・knowledge から出ていく中身） |

## 形

```
呼び手 ── caller_tier ──┐
資料   ── classify ─────┼─→ access_gate.decide ─→ access_rules.json の表 ─→ 出す / 出さない / 読んだら鍵 / 鍵が要る
会話の鍵 ───────────────┘
```

- **呼び手の区分**（`security/caller_tier.py`・唯一の源）: `tier_of_target(base_url, model)` は `local`（この PC のランタイム・`nodes.is_hand` の home_lan のノード）か `external`（`cloud:`・RunPod・手元と確認できない機械・外部 URL・解決できないもの）。`tier_of_actor` は人（human）・Nexarch のクラウドの CLI・MCP の外部の呼び手（external）。「ローカルか」の旧い判定（`context.is_local_model`・`protection.is_local_endpoint`・`offline._is_local`・`chat_local.registered`）はこれを呼ぶ窓口。
- **資料の区分**（`access_gate.classify`・表は `access_rules.json` の `categories`＝カテゴリの表。下の「カテゴリの表」）: `license_prohibited`（規格のライセンスの判定 `standards_license.evaluate` が AI 利用を禁じた資料と、利用者が資料ごとに手で付けた「AI 利用不可」）・`public`（守らない）・`protected`（規格・local_only の本・`ai_use` が local_only / prohibited・他人の未公開の特許文書）・`patent_idea`（自分の案件とアイデア。入口が `meta.policy.patent_idea` の印を付ける。種類 `idea` / `case` と、特許の画面から入れた公開でない資料）。
- **規則の表**（`knowledge/access_rules.json`・管理者の上書きは `data/knowledge/access_rules.json`）:

  | 区分 | human | local | external |
  |---|---|---|---|
  | public | allow | allow | allow |
  | protected | allow | allow_and_lock | deny |
  | patent_idea | allow | require_lock | deny |
  | license_prohibited | allow（人が画面で読むだけ） | deny | deny |

  `allow_and_lock` は出して、読んだ会話に鍵を付ける。`require_lock` は鍵のある会話だけに出す。用途（`llm_context`・`vector_index`・`noesis_query`・`export`・`store`・`fts`）ごとの上書き（`vector_index` も license_prohibited は deny＝埋め込みを作らない。ライセンスの判定を用途に写す `decide_license`）がある（`noesis_query` は既定で全部 allow）。起動時に検査し（知らない値・欠けた列は既定へ戻して警告）、`save_override` で変えたら監査（`knowledge.access_rules.change`）に残す。表の画面は下の「カテゴリの表」と同じ設定の画面（守りと費用›資料の区分）。
- **判定は関所 1 か所**（2026-12-20 利用者「一箇所のゲートウェイにて全ての判定を行う」）: `standards_license`（`evaluate`・`allowed`・365 日の期限）は access_gate の中の部品（`license_decision`・`decide_license`）。「守る資料か・ローカルか・出してよいか」の旧い窓口（`protection.*`・`documents.allowed_for`・`intake.protected_for`）は access_gate へ移し、呼び出しは `access_gate.*` に替えた（`protection.py` は名前の再公開だけ）。外部のモデルを断る判定は `access_gate.refuse_external_model`、Nexarch の添付は `attachments_refused`、RunPod の区分の語は `class_of_name`。`route-verify` の `knowledge-gate:judge` が、関所・`caller_tier` 以外でこれらの名前を呼ぶと不合格にする。関所の外に残るもの（実行元の本人確認など）は `route_verify.KNOWN_GAPS` に理由つき。
- **関所**（`knowledge/access_gate.py`）: `decide(doc, tier=, locked=, purpose=, bound=)` と `filter_hits(...)`。`documents.allowed_for`・`context` の `exclude_protected`・`protection.is_protected_doc`・`federated.noesis_allowed`・`noesis_tools.doc_visible`・`store.search_all`・`unified_search` の権限の段・RunPod の区分の語（`class_of_name`）・`team_attachments` の分野は、すべてこの関所を読む。
- **鍵**（`workflows/chat_persist.py`）: 会話の `confidential_at` が唯一の鍵。`locked_scope(True)` で、会話に結び付かない本人の作業（特許の画面・案件の判定・知識の横断）は鍵のある扱いにする。守る資料を読んだら自動で鍵を付ける（既存）。

## カテゴリの表（資料 → 区分・設定で変える・2026-12-20）

利用者「公開、非公開の判定をカテゴリごとに設定で変更できるようにし、一箇所のゲートウェイに集約」。区分を決める if を持たず、表の行を上から当てる。

- 行 = `id`・`label`・`when`（事実の条件。全部当たると当たり）・`class`・`why`・`basis`。**最初に当たった行が勝つ**。最後の行は条件なし（どれにも当たらない資料を受ける）。どの行にも当たらなければ `protected`（守る側）。
- `when` の事実: `shard`（分野 general / patents / standards / news）・`kind`（入口が付けた種類 idea / case / book など。方針 `meta.policy.kind`）・`collection`（資料集の名前）・`sensitivity`（public / confidential）・`ai_use`（allowed / local_only / prohibited）・`protected`（入口の判定シートが決めた守る資料か）・`patent_idea`（自分の案件・アイデアの印）。値は 1 つ・配列（どれか）・`{"not": 値}`。
- **既定の行**（カテゴリの単位。規格を除き、今までの判定と事実の全組み合わせで同じ結果になる。試験で確かめる）:

  | # | id | カテゴリ（条件） | 区分 | 行の上書き |
  |---|---|---|---|---|
  | 1 | license-prohibited | 購入した規格・ライセンスで AI 利用が禁じられた資料（不明・確認の期限切れを含む。`ai_use = prohibited`） | license_prohibited | |
  | 2 | own-idea-case | 自分のアイデア・案件（種類 idea・case） | patent_idea | 手元の VLM 入 |
  | 3 | patent-screen-private | 特許の画面の文献（公開でない。案件の印） | patent_idea | |
  | 4 | standards-us-gov | 公開の規格（米国政府の著作物。FAA・DoD など。`us_gov_open`） | public | |
  | 5 | standards-allowed-other | 規格（AI 利用可だが米国政府の公開文書でない） | protected | |
  | 6 | standards-other | 規格（その他。AI 利用が手元だけ） | protected | 手元の VLM 入 |
  | 7 | noncommercial-open | 非営利の公開資料（公開講座など） | protected | 手元の VLM 入・Noesis 公開の分野へ・Noesis から問える |
  | 8 | research-bound | 守る側に結び付いた調査と根拠 | protected | 手元の VLM 入 |
  | 9 | research-record | 調査（会話の答えの記録） | public | Noesis へ同期しない |
  | 10 | conversation-public | 会話の資料（公開） | public | Noesis へ同期しない |
  | 11 | patents-in-private-collection | 特許の公開の文書（公開でない資料集の中） | public | Noesis へ同期しない |
  | 12 | patent-screen-public | 特許の画面の文献（公開） | public | |
  | 13 | books-local-only | 買った本・手元の AI だけの資料（`ai_use = local_only`） | protected | 手元の VLM 入 |
  | 14 | patents-private-other | 特許の分野のその他の公開でない資料 | protected | |
  | 15 | patents-public-other | 特許の分野の公開の資料 | public | |
  | 16 | general-private | 一般の資料（公開でない・AI 利用可） | public | |
  | 17 | general-public | 一般の資料（公開） | public | |
  | 18 | news | ニュース | public | |
  | 19 | protected-other | 守る資料（その他） | protected | |
  | 20 | public | それ以外（条件なし） | public | |

  守る側の行は `protected = true`、公開の行は `protected = false` を条件に含め、入口の判定シートの結果と食い違わない。件数 0 の行も画面に出す。

- **行ごとの詳細設定（取得の処理と保護の方針。2026-12-20）**: 区分は詳しい値の雛形、行はそれを項目ごとに上書きする。上書きのある行は画面に「カスタム」と出る。
  - **取得の処理**: `presets`（区分ごとの雛形）を行の `processing` が上書き。項目は `store_fulltext`（本文を保存。ライセンス・書誌だけの資料では保存を強制できない＝事実との AND）・`fts`（全文検索へ入れる）・`embed`（埋め込みを作る）・`local_vlm`（手元の VLM で図表を読む）・`noesis_sync`（`no` / `auto`＝公開の区分で公開の分野か金庫へ / `public` / `vault`）・`noesis_query`。本文を保存しないなら埋め込み・VLM・全文検索はできない。
  - **保護の方針**: 区分の表（`rules`・`purposes`＝呼び手 human / local / external × 用途 llm_context・vector_index・noesis_query・export・store・fts）を、行の `protection` が項目ごとに上書き。扱いは allow（出す）・allow_and_lock（出して鍵）・require_lock（鍵があるときだけ）・deny（出さない）。
  - 使い道（Decision の embed・local_vlm・local_llm・cloud_llm・noesis_sync・noesis_query・export）は `access_gate.use_for` の 1 か所が、当たった行の設定から決める（`policy_sheet` の USE の表は廃止）。読む所: 取り込み（`intake.admit` → `Admission.use`・`embed_allowed`・`fts_allowed`）・手元の VLM（`pdf_tables.vlm_permitted*`）・Noesis への移行（`noesis_migrate.classify` の `noesis_sync_off`）・検索（`decide`）・書き出し（`collection_has_protected_docs`）。
  - 規約や秘密に関わる緩め方（守る資料を外部へ出す・AI 利用不可を緩める・守る行の埋め込み／VLM／Noesis 同期を入にする・守る区分から公開へ）は、保存のとき理由を出して確認（409）。止めはしない。変わった項目だけ監査に残る（`categories.<id>.processing.<項目>`・`.protection.<用途>.<呼び手>`）。
  - 規格の初期値: 購入・不明・期限切れ＝AI 利用不可（本文の保存と全文検索は規約が許す範囲のまま。埋め込み・LLM・VLM・Noesis・書き出しなし）／米国政府の公開規格（判定が allowed・保存可）＝公開で全部可（クラウドの LLM・Noesis の公開の分野・書き出しも）／AI 利用可だが米国政府でない規格＝守る資料。

- 変えるのは設定›守りと費用›「資料の区分」（管理者）。ふだんは行ごとの区分の選択、条件・順番・行の追加はエキスパート。API は `GET / PUT / DELETE /knowledge/access-rules`。保存は検査（知らない事実・値・区分・id の重なり・最後が条件なしでない）に通らなければ 422、**AI 利用不可（license_prohibited）を緩める変更は理由つきの確認が無いと 409**（禁止はしない。利用者が決める）。通れば `data/knowledge/access_rules.json` へ書き、再起動なしで効き、監査 `knowledge.access_rules.change` に変わった項目だけ残す。`DELETE` は上書きを消して既定へ（`knowledge.access_rules.reset`）。壊れた上書きは起動時に警告して既定の表で動く（行だけ落とすと後ろの行で公開に倒す抜けになるため、表ごと戻す）。
- 資料集の単位の関所（`is_protected_collection`。LLM を呼ぶ前の断り）も同じ表で決める。書き出しを断る `collection_has_protected_docs` も、資料集の文書の区分を `classify` で決め、用途 `export` の表（外部）が deny の区分の文書が 1 件でもあれば断る（2026-12-20 に表へ寄せた。変わった点: 一般の分野の local_only / prohibited だけの資料集も断る・文書の無い規格の資料集は断らない）。
- route-verify: `knowledge-gate:categories`（既定の表の形・policy_sheet に区分を決める表を戻さない・関所の外が表のファイルを読まない）。`match_category` などの判定の名前を関所の外で呼ぶと `knowledge-gate:judge` が不合格にする。

## 入口と守り

| 入口 | 通る道 | 呼び手の区分 |
|---|---|---|
| Knowledge 画面の検索 | `unified_search` | human |
| チャットの `search_knowledge`・添付 | `chat_tools.run_knowledge` → `context.search_and_build` → `documents` / `unified_search.noesis_section` → `access_gate` | モデルの接続先（`chat_local.registered` が確認済みのローカル＝local、ほかは external） |
| Deep Research の情報源 | `research_tools.knowledge_search` → `unified_search` | `caller_tier.tier_of_target` |
| MCP の `knowledge_search`・`noesis_*` | `unified_search` / `noesis_tools` | external |
| Nexarch のリーダー・`dev_context` | `context.search_and_build` / `unified_search` | external |
| 特許の AI 支援・案件の判定・知識の横断 | `documents` / `context`（`locked_scope(True)`） | local（答えを作るのは `local_only` の LLM だけ） |
| workflows の rag | `rag.search` → `documents` | `require_local_for`（守る資料集は LLM の前にローカルだけへ） |

`./deck.sh route-verify` は、入口のファイルが `access_gate` を構文木で呼んでいること、知識の取り出しが `consumer` を名乗ることを確かめる。

## 鍵の会話と外部モデル（R3）

- 選択肢（`GET /workflows/model-choices?secret=true`）は手元のモデルだけを返し、`secret_reason`（理由）と `hidden_external`（外した数）を付ける。画面は理由を選択肢の近くに出す。
- 送信・`/chat/route`・実行は `chat_local.require_local_choice`: 外部（`cloud:`・外部 URL・手元と確認できない機械）は **置き換えず 409** と理由。`auto` と解決できない名前はローカルの中だけで選ぶ。home_lan のノードのモデルは選べる。
- OpenCode（code モード）は鍵の会話で従来どおり 409。Nexarch の閉じたチームは外部の CLI・`cloud:`・RunPod を断る（`teams.local_model_problem`）。

## 移行（既存の文書へ印を付ける）

`./deck.sh access-gate-migrate`（確認だけ）・`./deck.sh access-gate-migrate --apply`（印を付ける・冪等）。対象は特許の画面の資料集 `patent-literature` の公開でない文書。

## 次の段（段 B）

- `intake` の `KIND_RULES`・`protected_for` を判定シートへ一本化（`ISSUES.md` K2）。
- `ai_use=prohibited` の埋め込みの作り直し（既存の文書の埋め込みを作る作業が要る）。
- Noesis の金庫（`include_vault`）をローカルへ開く。本人の権限を Noesis 側で確かめる承認済みの非公開接続・暗号化された写しの認可は、以前の設計（下）を引き継ぐ。

### 以前の設計から引き継ぐ制約（Noesis の金庫を開くとき）

Noesis の連携鍵の金庫の範囲は、ControlDeck 利用者個人の閲覧権限とは別。LAN や既存のペアリングだけを経路の証明にしない。私有接続には固定した相手・暗号化・認証が要る。検索・参照用の最小権限だけ。会話全文や添付は送らない。抜粋・引用・キャッシュは利用者・会話・資料の権限に束ね、外部 LLM・通常会話・公開 MCP・共通キャッシュへ流さない。本人の権限が確認できない・接続が未検証のときは、使えないことを明示し、公開 Web や外部 LLM で埋め合わせない。

現在のコード上の関所は `knowledge/access_gate.py`・`knowledge/access_rules.json`・`security/caller_tier.py`・`workflows/chat_persist.py`・`security/chat_local.py`・`security/offline.py`・`models_mgmt/runtime_provider.py`・`models_mgmt/content_guard.py`・`news/hub_link.py`。
