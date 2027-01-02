# Add-on をほかの機械へ貸す・借りる

`design-three-machines.md` の段 3・4。MediaForge・SonicForge のような Add-on を推論 PC の AONEXIS で動かしたまま、司令塔（Mac）の会話・Workflow・Project Lab から同じように使い、成果物を司令塔で受け取る。

言葉: **貸す側** = Add-on が動いている機械（推論 PC）。**借りる側** = 頼む機械（司令塔）。**貸し出し** = 1 回の実行。

## 決まり
- 向きはいつも借りる側 → 貸す側。貸す側は、借りる側の住所も鍵も持たない。成果物も借りる側が取りに行く。
- Add-on の側は 1 行も変えない。GPU の順番待ち・Job・委任・資料の受け渡しは、貸す側の AONEXIS の中で閉じる。
- 借りる側では、今ある入口（`addons/execution.py` の `invoke`・`schema`・`fetch_asset`、`addons/health.py` の `fetch_health`）で宛先だけを替える。会話・Workflow・Project Lab・エージェントの道具の側に「借り物か」の分岐を作らない。
- 黙って別の機械へ回さない。貸す側が起きない・断ったときは、理由を出して失敗にする。
- 借りる側に同じ Add-on が入っているときは、どちらで実行するかを利用者が選ぶ（`machine`。空 = この機械）。

## 許可
1. 借りる側が、つないである機械（ノード）へ「借りたい」と頼む。貸す側は待ちの行を作り、秘密の値と 6 桁の確認の番号を返す。
2. 両方の画面に同じ番号が出る。貸す側の管理者が、番号を見くらべ、貸す Add-on を選んで許可する。
3. それからの要求は、ゲートウェイの鍵に加えて秘密の値（見出し `X-Control-Deck-Lend`）が要る。貸す側はハッシュだけを持つ。同じ機械の中の別のプロセスも、これが無ければ使えない。
- 貸し出しは許可した管理者の権限で動く（その人が無効になれば止まる）。貸す Add-on・許可はいつでも取り消せ、取り消すと動いている貸し出しも止まる。
- 待ちの行は 10 分で消える。1 つの鍵（ゲートウェイの鍵）につき 1 件、全部で 5 件まで。待ちがあるうちの次の頼みは 429 `too_many_pending`。
- Add-on とは別に選ぶ許可がある。どれも初めは切: `teams`（Nexarch のチーム。`remote-teams.md`）・`work`（コマンドの実行。`distributed-work.md`）・`desk`（この機械のファイル・プロジェクト・会話を、そのまま使わせる。`one-desk.md`）・`shell`（端末と CLI も使わせる。`desk` と一緒のときだけ。`one-desk.md`）・`power`（眠らせる・電源を切る。`connect-machines.md`）。許す・変える（`POST /addon-lending/{id}/approve`・`PUT /addon-lending/{id}`）の本文は `{addons, teams, work, desk, shell, power}` で、書かなかった物は切になる（変えるときの `shell` だけは、書かなければ前のまま）。
- 6 桁でつないだ機械（`docs/connect-machines.md`）は、つないだ時に許可まで済んでいる。借りる側は、登録する前に `PUT /lend/borrowers/me` で確定してもらい、やめたら `DELETE /lend/borrowers/me` で知らせる。`PUT` の本文 `{known: [印]}` は、前の許可を知っている印（`lending.proof`）で、答えにも `known`（貸す側も知っている印）が入る。つなぎ直しで消えるのは、この印が合った前の許可（と、確定されたまま 1 度も使われなかった、同じ `instance_id` の許可）だけで、新しい許可が初めて使われた時に消える。`instance_id` を名乗るだけの別の機械がつないでも、前の許可は消えない。1 回つなぐと、逆向きの許可も同じ時に入る（選んだとき。渡す口は `POST /lend/back`）。取り消しは、向きごとに、使わせている側でする。

## 通信（すべてゲートウェイの下。`/api/v1/llm/v1/lend/…`）
代理（ControlDeckNode）は本文を `/v1/lend/*` では 8 MiB まで（ほかは 64 MiB まで）メモリに溜めてから渡し、同時の中継は 128 本まで（超えると 503 `relay_full`。待てば通る）で、`Authorization` を捨てて同じ機械からの要求に直す。だから、大きい物は小分けで送り、許可は専用の見出しで見る。WebSocket は通らない。

失敗の本文は `{"detail": {"code": "…", "message": "…"}}`。code は英小文字と `_`。

| 口 | 中身 |
|---|---|
| `POST /lend/borrowers` `{name, instance_id}` | 借りたいと頼む（秘密の値は要らない）。201 `{borrower_id, secret, code, state: "pending", expires_in}` |
| `GET /lend/borrowers/me` | `{state: "pending"\|"approved", code, addons: [id], lender: {name, version}}`。取り消された・知らない値は 403 `lend_not_approved` |
| `GET /lend/addons` | `{revision, addons: [{id, name, version, state, manifest, health, schema_paths}]}`。貸している物だけ。`manifest` は AddonManifestV2 のまま、`health` は AddonHealthReport のまま（無ければ null） |
| `GET /lend/addons/{addon}/schema?path=` | manifest の `agent_tools[].schema_path`・`workflow_executors[].input_schema_path/output_schema_path` にある path だけ。中身は JSON Schema |
| `POST /lend/uploads` `{name, size, sha256}` | 渡す資料。201 `{upload_id, received, ahead}`（ahead は、返事を待たずに送ってよい数）。1 つ 1 GiB まで（ファイルを使わせる許可 `desk` がある相手だけ 8 GiB。`one-desk.md`）。同じ借り手の同じ中身がもうあれば `received == size` を返す（送り直さない）。途中まで届いていれば、その長さを返すので続きから送る |
| `PUT /lend/uploads/{upload}?offset=N` | 本文は 4 MiB まで。`{received}`。offset が今の長さと違えば 409 `upload_offset`（`detail` の中に `received`）。最後まで届いたら SHA-256 を確かめ、違えば 422 `upload_checksum` で捨てる |
| `POST /lend/runs` | 始める。下の節 |
| `GET /lend/runs/{run}?after=R&wait=S` | 様子。`revision > R` になるか S 秒（25 まで）たつまで待って返す。終わった貸し出しは、`after` に関わらずすぐ返す |
| `POST /lend/runs/{run}/cancel` | 取り消す（終わっていれば何もしない）。答えは様子と同じ形 |
| `GET /lend/runs/{run}/files/{file}` | 書き出した物の中身。`Range`・`ETag: "<sha256>"`・`X-Content-SHA256`・`X-File-Name`（URL 符号化）・`Content-Type`。借りる側は `Accept-Encoding: identity` で頼み、圧縮（`Content-Encoding`）の付いた答えは開かずに断る（`lender_invalid_response`。小さな答えが、開くと際限なく膨らむ） |
| `GET /lend/assets/{addon}/{asset}` | Add-on が作った asset の中身。見出しと `Range` は同じ。取れるのは、その借り手の貸し出しの答えに出てきた asset だけ |
| `POST /lend/runs/{run}/received` `{files: [id], assets: [id]}` | 受け取ったと知らせる。答えは `{"remaining": N}`（まだ受け取っていない数）。貸す側は渡す箱の写しを消す（Add-on 自身の保管は消さない） |

### 始める
```
{ "addon": "media-forge", "kind": "agent_tools", "contribution": "media.generate",
  "payload": { "input": {…}, "correlation": {"job_id": "…"} },
  "key": "<借りる側の Job・起動ごとの印・通し番号>",
  "uploads": { "grant:<借りる側の id>": "<upload_id>" },
  "exports": [ "grant:<借りる側の id>" ],
  "local_only": false }
```
- 202 で `GET /lend/runs/{run}` と同じ形。同じ借り手の同じ `key` は、2 度始めずに前の貸し出しを返す（返事だけが失われたときのため）。
- `kind` は `agent_tools`・`workflow_executors`・`commands`・`context_actions`。
- `payload` の中で `uploads`・`exports` のキーと同じ文字列は、貸す側で作った grant の id に置き換える（どの深さでも）。`exports` は、貸す側の「渡す箱」に作った空のフォルダへの書き出しの許可になる。
- grant の id は `grant:<uuid>`。資料の名前に `../` などの道が入っていれば 422 `invalid_name`。
- `context_actions` は、資料（file）を渡す物だけ。
- `payload.correlation.job_id` は、貸す側の Job の id に置き換える。
- 代理が付ける `X-Control-Deck-Confidential: 1` か `local_only: true` なら、守る資料として扱う（`local_only`）。

### 様子
```
{ "run_id": "…", "job_id": "…", "revision": 7,
  "state": "queued"|"running"|"succeeded"|"failed"|"canceled",
  "phase": "generating", "wait_reason": "…", "progress": {"status": "…", "completed": 3, "total": 10},
  "output": {…},                                   // succeeded のとき。Add-on の答えのまま
  "error": {"code": "…", "message": "…"},          // failed のとき
  "files": [ {"id","export","asset_id","name","size","sha256","content_type"} ],
  "assets": [ {"id","content_type": null} ] }
```
- `files` は書き出しの許可を通って確定した物。`export` は頼んだときの借りる側の grant の id、`asset_id` は答えの中に出てくる `asset:<uuid>`。
- `assets` は答えの中に現れた Add-on 自身の asset（`asset_…`）。大きさと SHA-256 は取りに来たときに決まる。
- 失敗・取り消しでは `files` は空で、渡す箱も消える。
- `error.code` は Add-on と貸す側の code のまま。貸す側が人の都合で受けられないとき（ゲーム中など）は、`detail` に `reason` が付く。
- 貸す側が再起動したら、動いていた貸し出しは `failed`・`interrupted`。停止の合図（SIGTERM）が届いた後の失敗も、Add-on が先に失敗した形（`upstream_error` など）にせず `interrupted` にする（`maintenance/shutdown.is_stopping`）。終わった物の記録と渡す箱は残る。
- 渡す箱は、受け取りの知らせで消す。知らせが無くても 3 日で消す。
- 受け取っていない物がある間（終わってから 6 時間まで）は「使われている」と答え、自動で止まらない。

## 借りる側
- **登録**: 目録（manifest）と schema を読んで、この機械の Add-on として登録する。貸す側が寝ていても、道具の一覧と入力の形が読める。起きるたびに版を見くらべ、変わっていれば読み直す。Host の権限（`host_capabilities`）は、借りるときに宣言されていた分だけを持ち、読み直しでは増やさない（後から足された分は、この機械の管理者が承認するまで承認待ち。消えた分は外す。理由は docs/one-desk.md「借りた Add-on の画面」の Host Bridge）。
- **健康**: 貸す側が起きていれば本当の様子。寝ていて起こせる機械なら「使える（使うと起こします）」。起こせない・応答しないなら「使えない」。
- **実行**: 寝ていれば起こす → 資料を送る → 始める → 様子を待つ → 受け取る。Job には「起こしています」「資料を送っています」「（貸す側の段）」「受け取っています」と出す。取り消しは貸す側へも伝える。途中で通信が切れても 3 分は待ち直す。
- **取り消し**（`addons/stops.py`。借りた Add-on・コマンドと試験・機械の間の写し・ほかの機械の Nexarch のチームで同じ）: 伝えるためだけには、眠っている機械を起こさず、起こしてよいかも聞かない。先に控えへ書いてから伝え、届かなければ、相手が次に答えた時（30 秒おきの健康確認）に伝える。控えは `data/addon-borrow.json` の `stops` にあり、本体を起動し直しても残る。残すのは種類・印（`key`）・相手の id だけで、頼んだ中身は書かない。200 件・30 日まで（越えたら古い物から捨てる）。機械の登録か許可を消したら捨てる。伝わった時のほかに捨てるのは、相手が「もう無い・許していない」と答えた時（`stops.GONE` の code）だけで、知らない失敗では残す。断り続ける相手へは、15 秒から倍に、1 時間まで間を空けて聞く（使用中は、次の健康確認でまた聞く）。控えを書けない時（ディスクの一杯など）は、その場で 1 回だけ直接伝える。始めた返事を受け取る前にやめた物は、同じ `key` と決して始められない中身で聞き、相手が知っていれば止める（知らなければ断られるだけ。遅れて届くことがあるので、もう 1 回だけ聞く）。やめた写しをもう一度始めたら、前の控えは捨てる。
- **守る資料**: `local_only` の実行は、手元とみなす機械（`nodes.is_hand`）にだけ頼む。

### どこから使えるか（借りた物も、この機械に入れた物と同じ名前・同じ口）
| 使う所 | 入口 |
|---|---|
| 画面・ワークフロー・Skill | 今までどおり（`addons/execution.py`） |
| AI アシスタントのコードの作業・端末の OpenCode・Nexarch の担い手 | 道具の口（`/api/v1/addons/agent-mcp`） |
| Claude Code・Codex など、MCP に対応した道具 | `claude mcp add aonexis -- <AONEXIS の置き場>/deck.sh addon mcp`（codex も同じ形） |
| 端末 | `./deck.sh addon list` / `show <道具>` / `run <道具> --json '{…}' --save .`（`--save` は、できた物の写しをそのフォルダにも置く） |

- どれも、この機械の AONEXIS（ハブ）だけに話す。相手の住所・鍵・起こし方・順番待ち・受け取りはハブが持つので、使う側は、どの機械で動くかを知らなくてよい。
- 答えの `received` に、この機械に届いたファイルの名前と場所が入る。プロジェクトのフォルダで頼めば、そのプロジェクトの `assets/` に届く。
- 端末の口は、その OS の利用者が data を読めることが鍵の代わり。使えるのは Add-on の道具と、プロジェクトの資料の受け渡しだけ（本体の操作の道具は出さない）。

### 速さ（ハブとハブの間）
- 1 台につき接続の束は 1 つ（`nodes.http_client`）。モデル・Add-on・ファイル・画面のどれで頼んでも同じ束を通り、続けて使う間はつなぎ直さない。住所・証明書のピン・許した宛先のどれかが変われば、新しい束で確かめ直す。
- 資料は 4 MiB ずつ、返事を待たずに 3 つ先まで送る（`POST /uploads` の答えの `ahead`。無い相手へは 1 つずつ）。先に着いた続きは、前が届くまで貸す側で待つ。
- 縮まない中身（画像・音・動画・モデル・PDF など）は縮め直さない（`security/compression.py`）。
- 実測（Wi-Fi の Mac と有線の推論 PC、Tailscale。回線そのものは、受け 約 105・送り 約 72 MB/秒）:

| すること | 前 | 後 |
|---|---|---|
| 200 MB の資料を送る（転送だけ） | 3.8 秒 | 3.1 秒 |
| 200 MB の資料を渡して、相手の Add-on が読み終わる | 6.5 秒 | 3.6 秒 |
| 相手の 300 MB のファイルを読む（作る時間を少し含む） | 5.6 秒 | 3.5 秒 |
| 200 MB の成果物を受け取る | 2.7 秒 | 2.4〜2.8 秒（回線の上限に近い） |
| 小さい道具を 1 回呼ぶ | 0.07 秒 | 0.07 秒 |

## 受け取り
1. 途中の名前（`.part`）で書き、大きさと SHA-256 が合ってから本当の名前にする。切れたら続きから取る。
2. 書き出した物（`files`）は、頼んだ書き出し先へ置き、この機械の asset として同じ id で登録する。だから答えの中の `asset:<uuid>` はそのまま使える。
3. Add-on 自身の asset は「受け取り箱」に写し（相手が名前を付けていなければ、答えの中の題名か「道具の題名＋日時」の名前にする）、`fetch_asset` はまずここを見る。貸す側が寝ていても開ける。
4. 置き場は設定で選ぶ。**一時フォルダ / ProjectLab のフォルダ / 頼んだ場所に合わせる（既定）**。「頼んだ場所」が分からない物は一時フォルダへ。
5. 一時フォルダは古い順に消す（既定 14 日・20 GB。「残す」印の物は消さない）。外付けが選べるときは外付けに置き、見えないときは内蔵へ自分で切り替えて画面に出す。守る資料の成果物は、暗号化されていない外付けへ置かない。ProjectLab のフォルダへも自動では置かない（プロジェクトの中は開発の AI が読めるため。手では移せる）。
6. 受け取ったら貸す側へ知らせる。
7. 貸す側は `Content-Length`（206 なら `Content-Range`）と `X-Content-SHA256` を必ず付け、本文を圧縮しない。続きの要求にも同じ `X-Content-SHA256` を付けて 206 を返す。無い応答・圧縮した応答は `asset_unverified` で断る。

## 借りた Add-on の画面
借りている Add-on の画面は、司令塔の `/x/<Add-on>/<画面>` にそのまま出る（司令塔のログインだけ。「ファイルを使わせる」の許可も要る）。約束は `docs/one-desk.md` の「借りた Add-on の画面」。機器の中継は、今までどおり動かしている機械の画面で使う。

## まだしないこと
- 貸す側の画面から直接作った物を、司令塔へ自動で写すこと。
