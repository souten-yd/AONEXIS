# Knowledge・Patent の刷新（2026-12-26〜）

利用者の依頼（2026-12-26）: 「knowledge 及び Patent 機能に関して Opus リーダーが検索の効率化や Web からのデータ取得機能の強化（bot 禁止されているページは既定設定が巡回 OFF とし、設定を変更できるようにして）、読み取り機能や UI/UX の無理無駄や効率や使いやすさ・みやすさを刷新して」。

## 1. 噛み砕いた要望

- 言い直し: 資料を「探す・集める・読む・使う」の 4 つを、待たされず、迷わず、余計な物を見ずにできるようにする。Web から集める力を強くし、bot を断っているサイトは初めから集めない。ただし持ち主がサイトごとに変えられる。
- 言外の要求: 今ある機能・データを失わない／重い処理が他の画面を巻き込まない／集めた物がそのまま使える（Knowledge に入る）／同じ仕事の場所が 1 つ。
- 前提:
  - 「bot 禁止」は robots.txt の拒否（取れない・5xx も拒否扱い）と、ページの `noindex`／`none` の印。設定で変えられるのはこの**意思表示**だけ。
  - ログイン・CAPTCHA・401/403・429 は**技術的な遮断**なので、設定にかかわらず回避しない。User-Agent も詐称しない。
  - 許可したサイトは間隔を広げ（10 秒以上）、同じサイトの中だけ・上限つき。AI（MCP・エージェント・LLM）からは変えられない。変更は監査に残す。
- 採らなかった案: 巡回を全サイトまとめて許すスイッチ（1 回の操作でたくさんのページを続けて取る道の全部に効き、取り返しがつきにくい。サイトごとの許可なら 1 回の操作で足りる）。
- 同じ日の別の依頼（「Web を読み取る機能…禁止されているところでは規定 OFF として設定を変えられるように」）で、1 ページずつの読み取りと保存には全体の設定（`read_disallowed`）が先に入った。判定を 1 か所にまとめ、**サイトごとの設定 → 全体の設定 → robots.txt** の順に決める。巡回が従うのはサイトごとの設定だけ。

## 2. 測って分かったこと（写しのデータ・隔離した検証用）

| 所 | 今 | 原因 |
|---|---|---|
| `GET /knowledge/reader/refresh` | 8〜9 秒 | ニュースの分野の全文書の meta まで Python で読んで解釈（PDF は 0 件） |
| `GET /knowledge/rebuild` | 3〜9 秒 | 同上 |
| `GET /knowledge/tables/refine` | 5 秒 | 同上。3 つは「作り直し」の画面で同時に呼ばれ、GIL を持つので他の画面も止まる |
| `GET /knowledge/access-rules` | 0.8〜1 秒 | 要調査 |
| 大きい本の `figures`・`graphs`・`layout` | 0.8MB・1.6MB・1 秒 | 本 1 冊分を 1 度に返す |
| 特許の検索・「案件に近い公報」 | 上位の半分がニュース・規格・メモ | 分野で絞っていない |
| 巡回した PDF | 本文を落としてから「対象外」で捨てる | 種類の判定が取得の後 |
| 巡回の結果 | Knowledge に入れる道が無い | 未実装（W3 の残り） |
| robots の判定 | 3 か所（robots.py・crawl_http.py・news/probe.py） | 解析器も扱いも別 |

## 3. 分担

| 班 | 担い手 | 範囲 |
|---|---|---|
| 率いる・検索・Web の取得・関門 | Opus | `web_collector/{robots,site_policy,crawl*,router}.py`・`news/probe.py`・`knowledge/{context,rebuild,table_refine}.py`・`knowledge/reader/refresh.py`・`patents/{service,router,watch}.py`・ルートマップ・診断 |
| 読み取り | Sonnet | `knowledge/reader/*`（refresh を除く）・`figures`/`graphs`/`layout` の返し方・PDF の読みの重複 |
| 画面 | Fable | `frontend/src/{pages,features}` の Knowledge・Patent |

## 4. API の約束（画面と裏の間）

### Web の取得（`/api/v1/web-collector`）

- `GET /check?url=` → `{url, host, allowed, robots: "allowed"|"denied"|"unknown", reason, crawl_delay, mode: "default"|"allow"|"deny"}`。始める前に、巡回してよいかを見る。
- `GET /sites` → `[{host, mode: "allow"|"deny", updated_at, by}]`（既定と違うサイトだけ）
- `PUT /sites/{host}` `{mode: "default"|"allow"|"deny"}`（`settings.manage`・監査）。`allow`＝robots.txt が断っていても取る、`deny`＝いつも取らない。巡回・1 ページの読み取り・保存の全部に効く。
- `POST /crawls` に追加: `scope: "path"|"site"`（既定 path＝指定した場所の下だけ）、`repeat_hours: 0|24|168|720`（0＝1 回だけ）、`collection: ""`（入れておくと、集めた物を終わりに自動で Knowledge へ）。
  - 断られているサイトは **409** `{detail: {code: "robots_denied", host, message}}` で始めない（空の巡回を残さない）。
- `GET /crawls` の各行に追加: `scope, repeat_hours, next_run_at, collection, mode, changes: {new, changed, same}, files（PDF の数）, imported, skipped: {理由: 件数}`
- `PATCH /crawls/{id}` `{repeat_hours?, collection?}`、`DELETE /crawls/{id}`（記録と本文を消す。Knowledge に入れた物は残る）
- `GET /crawls/{id}/pages` の各行に追加: `kind: "page"|"pdf", change: "new"|"changed"|"same", knowledge_ref`
- `GET /crawls/{id}/skipped` → `[{url, status, http_status}]`（取れなかった・対象外の理由）
- `POST /crawls/{id}/import` `{collection, urls?: string[]}` → `{job_id}`（urls を省くと、まだ入れていない物の全部）

- `/check` の `robots: "unknown"`（robots.txt が 401・403・429・5xx・不通で確かめられない）は `allowed: false` で返す。拒否と同じ扱いで、サイトごとに変えられる。
- `GET/PUT /settings` `{read_disallowed}`: 1 ページずつの読み取りと保存の、全体の設定。巡回には効かない。
- URL を 1 つ入れる口（`POST /knowledge/collections/{c}/ingest-jobs`・Patent の取り込み）は、1 ページの読み取りの判定（`robots.check`）で、断られていれば 409 を返す。つながらない・内部のアドレスなどは、続く取得が理由を言う。
- くり返しの巡回では、枠の 1/5 を 2 回目から新しいページに空ける（前に集めた物の確かめ直しだけで枠が終わらないように）。

### Patent（`/api/v1/patents`）

- `POST /search` は公報と論文だけを返す。各行に `kind: "patent"|"paper"`。
- `GET /cases/{id}/similar` も同じ範囲。各行に `kind`。

### Knowledge

- `GET /knowledge/documents/{ref}/figures`・`graphs` には、1 度に返す量の上限（`offset`・`limit`）が前からあった。足していない。

## 5. 完了の条件

- 上の表の遅い API が 0.5 秒以内。検索の質（`./deck.sh bench search`）が下がらない。
- bot を断っているサイトは既定で 1 ページも取らない・設定で変えると取れる・技術的な遮断は設定にかかわらず止まる、を試験で示す。
- 画面: 320・390・1280px、明暗、キーボードで使える。今ある機能がどこかから必ず辿れる（減らすのは場所であって機能ではない）。
- 試験（backend・E2E）・route-verify・build・os-scope、文書（この計画・`design-knowledge-ux.md`・HANDOFF 2 つ・implementation-status）。

## 6. 結果（2026-12-26。写しのデータ・サーバー経由。本番の値は公開の後に測る）

| 所 | 前 | 後 |
|---|---|---|
| `GET /knowledge/reader/refresh` | 8〜9 秒 | 0.47〜0.51 秒 |
| `GET /knowledge/tables/refine` | 4.9 秒 | 0.45〜0.51 秒 |
| `GET /knowledge/rebuild` | 2.8〜9 秒 | 0.21〜0.23 秒（単体。埋め込みのモデルを替えた直後は全件が対象になり 1.3〜5.6 秒） |
| `GET /knowledge/access-rules` | 0.8〜1 秒 | 0.57 秒（計画の 0.5 秒に届いていない。画面を開いた時の 1 回だけなので見送り） |
| AI の文脈の検索（53 問） | R@5 0.732・MRR 0.595・p50 658ms・p95 884ms | R@5 0.849・MRR 0.697・p50 756ms・p95 1,219ms（見つからなくなった問い 0） |
| 150 ページの PDF の取り込み | 19 秒 | 16 秒 |
| 巡回（docs.python.org・4 ページ） | Knowledge へ入れる道が無い | 4 件が入り、検索できた。2 回目は 304 で「同じ」 |
| 断っているサイト（reddit.com） | 始まって 0 ページ | 始めない（409 `robots_denied`） |

残した点: ニュースの本文を Knowledge と Noesis の両方で持っている（1.65GB。消すかは利用者の判断）・`reader/blocks.py` の `pdftotext` の直呼び・検索の `total` が旧版の規格を除く前の数。
