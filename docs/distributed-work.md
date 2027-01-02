# 仕事を機械へ配る（分散）

2026-12-28 利用者「MACを司令塔として、各APIサーバー側のリソースを柔軟に利用して、今推論PCで行なっている開発と同様な開発をMACから分散コンピュティング的に効率的に並行や単体など自由に切り替えて柔軟に実行できるようにしたい」
「一通りの機能を柔軟に分散して効率よく実行したい。自動で分散する方法と、手動で設定できる方法を持って」。

## 要点
- 仕事の種類ごとに「配り方」を 1 つ持つ。**自動**か、**手で決める**（この機械 / 決めた機械・1 台で / 並べて）。1 回ごとに変えることもできる。拡張機能だけは、動かす機械を選ぶ（下の「配り方」）。
- 新しい登録簿・新しい通信の道は作らない。機械はノードの登録簿（`models_mgmt/nodes.py`）、LLM は用途の割り当て（`usage_placement`）、Add-on は `addon-lending.md`、Nexarch のチームは `remote-teams.md` のまま使い、足りない「コマンドの実行を配る」だけを足す。
- 画面は 1 枚（設定 → 仕事の配り方）。どの種類が、どの機械で、なぜそこかを同じ形で見せる。
- 向きはいつも司令塔 → 相手。相手は司令塔の住所も鍵も持たない。

| 種類（kind） | 何を配るか | 実行する部品 |
|---|---|---|
| `llm` | 会話・コード・調査・ワークフローの LLM | 用途の割り当て（今ある物。ここでは読み書きの窓口だけ） |
| `addon:<id>` | 画像・音声などの生成 | `addons/remote.py`（借りる） |
| `team` | Nexarch のチームを丸ごと | `remote-teams.md` |
| `check` | 試験・確認のコマンド | **この文書**（`app/work/`） |
| `run` | ワークフロー・会話・`./deck.sh work` から頼むコマンド | **この文書**（`app/work/`） |

## 1. 配り方（`app/placement/`）
### 設定（`placement.json`。種類ごと。無ければ自動）
```
{ "check": { "mode": "auto" | "fixed", "machines": ["local", "<ノードの id>"], "spread": "auto" | "one" | "many", "wake": true } }
```
- `mode=auto`: 使える機械を全部候補にする。`fixed`: `machines` だけ（並び順 = 優先の順）。使えなければ、理由を出して待つか失敗にする。**黙って別の機械へ回さない**。
- `spread=one`: 1 台を選んで全部そこで。`many`: 分けられる仕事を候補の全部へ。`auto`: 仕事が 2 つ以上あり、送る手間より並べる得が大きいときだけ並べる。
- `wake`: 寝ている機械を起こして使ってよいか（既定はよい）。「休んでいる機械」（下の「まかせ方」）を選ぶまでの決まりで、選んだ後は見ない。ゲームをする機械（と、まだ分からない機械）は、その機械の「寝ていたら自動で起こす」が切なら、人がその機械を選んだときだけ起こす。
- 「まかせ方」（`placement.json` の `prefs`。`placement/prefs.py`、口は `GET・PUT /placement/prefs`）: `wake` = auto・ask（聞いてから）・never、`outside`（家の外の AI）= never・ask・auto。`outside` は写しを持たず、RunPod の「お任せ」と 1 日の上限、クラウドの「外部への送信」と月の上限を読み書きする。上限が無ければ auto は選べない。
- 起こしてよいかは、どの道でも `placement/wake.py` の表 1 つが決める（会話・割り当ての AI・重い仕事の裏起こし・コマンドと試験・AI チーム・借りた Add-on・Add-on の頼み・予約・控えの写し）。選ぶまでは道ごとに前の版のとおり、選んだ後は:

  | だれの頼みか | 起こすか |
  |---|---|
  | 人が待っている | 「休んでいる機械」のとおり。機械ごとの「この機械は自動で起こさない」（`power.keep_asleep`）が入なら起こさない（聞けば起こせる） |
  | 予約で動くコマンドと Add-on・控えの写し | 起こす（`never` でも `keep_asleep` でも止めない） |
  | Add-on の頼み（`compute.wake` の印・Add-on の AI） | 機械ごとの `power.auto_wake` が入のときだけ。Add-on 1 つで直近 24 時間に 4 回まで（全部の機械の合計。人の頼みの分を使い切らない） |
  | 背景（索引・ニュース・予約のワークフローの中の AI） | 起こさない |

  ゲームをする機械と、まだ分からない機械は、人が「起こす」を押したときだけ起こす。回数は機械ごとに直近 24 時間で 12 回の 1 本（`wake_tries`。起きなかった回も、人が押した回も数え、人が押した回だけは止めない）。
- 「聞いてから」は、起こさず・送らずに `needs_ask` を返し、`placement/asks.py` の台帳に問いを残す（`GET /placement/asks`・`POST /placement/asks/{id}` `{yes}`。10 分で消える）。HTTP は 409 `detail={code, message, ask}`、Job と実行は失敗の文。起こす「はい」は「起こす」を押したのと同じで、頼み直すと待って進む。送る「はい」は同じ頼みの 1 回だけ（回の印の無い呼び手は 30 分の間の同じ所から）。この機械で続けられる頼み（代わりに答える会話・重い仕事の裏起こし・自動の試験）は止めずに続け、問いだけ残す。人の待っていない仕事は聞かず、起こさず、送らず、手元で続ける。
- `addon:<id>`・`llm` は、それぞれの今の設定が正本。placement は読み書きの窓口で、写しを持たない。
- `llm` の自動: 1 つの依頼は分けられないので、**依頼ごと**に分ける（`models_mgmt/auto_spread.py`）。この機械のモデルが読み込み済みで空いていればこの機械。埋まっているか、まだ読み込んでいなければ、起きている手元の機械の読み込み済みのモデルへ（会話と背景の仕事では、寝ている機械は起こさない）。会話や作業の続きは同じ機械へ送り、読み込んだ文脈を捨てない。埋まっているかは、アプリの中の会話や下ごしらえも含めて数え、行き先を決めたばかりの依頼も埋まっていると見る（同時に来た依頼を 1 台に固めない）。調査のように同時に何本も流す仕事は、この機械の枠と、ほかの機械の空き枠の合計まで並べる。`spread: one` なら、この機械だけで順番を待つ。名指し・用途ごとの割り当て・機械を決めたときは、これまでどおりその決まりだけに従う。機械を選ぶと、その機械の「寝ていたら自動で起こす」も入る（後から機械の設定で切れる）。
- `llm` の重い仕事（`auto_spread.HEAVY` = 調査・OpenCode・子エージェント・AI チーム・人が始めたワークフロー）で、この機械の枠が埋まっているか文脈が収まらないとき: 起きている機械の、まだ読み込んでいないモデルも使う。寝ている手元の機械を、上の表が許せば**裏で起こし**、その依頼はこの機械で進める（待たせない）。起きたら次の依頼から使う。背景の仕事（`X-LLM-Priority: background`。予定・出来事で始まったワークフローも。webhook は入れない）では起こさない。ゲーム中の機械・ゲームをする機械（`nodes.games`）・起こすのに失敗したばかりの機械（`node_wake.backing_off`）は起こさない。
- `llm` の `unavailable`（選んだモデルの機械が使えないとき。`placement.json` の `llm` に持つ）: `here`（既定）= この機械の既定のモデルで答える。この機械のモデルも使えない（メモリーが足りず今は載らないと分かっている・依頼が収まらない・画像を読めない・モデルが無い）ときは、起きている手元の別の機械（読み込み済みで空きのある物。ゲーム中・外の機械は使わない。`spread=one` なら回さない。守る資料の依頼は回さない。まだ読み込んでいないモデルを読み込ませるのは、この機械では答えられないときだけ）。回す先が無く、足りないのがメモリーだけなら、今までどおりこの機械で空きを待つ。`refuse` = 断る（前の動き）。`here_api` = `here` に加えて、名乗らない外からの API の名指しも替える（既定では、外からの API は今までどおり 503）。
  - 使えない = 落ちている・切にしてある・つながらない・起こせない・起こすのに失敗・ゲーム中・途中で切れた（振り分けが `node_router.MachineDown` で知らせる失敗だけ。設定の食い違い・枠の満杯・RunPod の上限の 409/503 は代わりにしない）。背景の仕事は代わりにせず、503 と「次の回に回します」で返す。起こせる機械は先に起こして待ち（待ちの行に「あと約 N 秒」と「この機械で今すぐ答える」。`POST /chat/answer-here {node, message}` は、自分の会話のその返事の待ちだけを抜く。内部の依頼は見出し `X-Control-Deck-Turn` で回を名乗る。値は起動ごとの鍵で署名し、外から来た見出しは捨てる）、起きなければこの機械。
  - **黙って替えない**: 返事の来歴（`meta.answered`）は実際の機械とモデル、`note` に「○○ が使えないので、この機械の △△ で答えました」（別の機械が答えた回は、その機械の名前）。HTTP は見出し `X-Control-Deck-Stand-In: <機械>;<down|gaming|skipped>` と、返事の `model`。振り分けの記録にも残る。
  - 会話の選択は書き換えない。次の発言は、選んだモデルを先に試す。落ちていると分かっている機械は待たない（健康確認と `backing_off` に従う）。
  - 替えない場面（理由つきで断る）: 用途の割り当ての最後の手段が `wait`・`refuse`（こちらが優先）、文脈がこの機械のモデルの窓に収まらない（会話は、選んだ機械がいま使えない回は、送る前の圧縮が小さい方の窓で畳むので、ふつうは収まる。`node_router.standing`）、画像をこの機械のモデルが読めない、この機械に動かせるモデルが無い（どれも、受けられる別の機械が起きていれば、そこが答える）。どこも答えられないときの失敗には、使えない機械とその理由、この機械にあと何 GiB 要るかを入れる（`node_router.nothing_left`）。守る資料の依頼は、この機械か手元の機械へ替えるだけで、クラウドや手元でない機械へは逃がさない。
  - この機械のモデルがまだ読み込まれていなければ、いつもの「呼ばれたらロード」とメモリの受け入れ検査を通る（足りなければ、その理由で断る）。
  - 決める所は 1 つ（`node_router.will_stand`・`stand_in`。`gateway._gateway_chat` から）。会話・調査・ワークフロー・OpenCode・音声・題付けは、みなここを通る。Add-on 用 AI（`addon_runtime/ai.py`）は別の道で、まだ替えない。
- `addon:<id>` は、入っている機械でだけ動くので、「自動」は無い。1 台にしか無ければそこで動き、2 台にあるときは動かす機械を選ぶ（登録は同時に 1 台ぶん。機械ごとに版と設定が違い、できた物の再現が変わるため、黙って替えない）。
- 試験・確認のコマンド（`check`）の機械は、チームごとではなく、この設定 1 つに従う。自動で配るのは `.controldeck/work.json` のあるプロジェクトだけ。コマンドは別々の写しで動くので、前のコマンドが作ったファイルは見えない。

- `run` の設定は、Add-on が「重い計算をする機械を起こしてほしい」と頼んだときに、どの機械を起こすかにも使う（`design-addon-platform-v2.md` 9.6）。

### 機械の姿（`placement/machines.py`）
`{id, name, here, os: "linux"|"mac", arch, awake, wakeable, wake_s, cores, load, memory_free_gb, memory_total_gb, slots: {total, busy}, tools: {python: "3.12.x", node: "26.x", …}, allows: {work, teams, addons: […]}, hand, reason}`
- 相手の姿は `GET /lend/work/machine`（下）から。30 秒の覚え。寝ている間は、最後に見た os・cores・tools を使う。
- この機械は自分で測る。数え方は貸す側と同じ関数。

### 選び方（`placement/choose.py`。通信も時計も持たない関数）
1. 使えない機械を外す: 許可が無い・必要な物が無い（os・tools・メモリ）・守る資料なのに手元でない・寝ていて起こせない。外した理由は必ず返す。
2. 残りを「全部が終わるまでの見込み」で比べる: 空き枠が無ければ待つ時間、寝ていれば起こす時間（`wake_s`）、送る時間、前に同じ仕事にかかった秒（下の記録）。1 台で頼んだときも、並べたときも、同じ見込みで選ぶ。1 台を選んだ後に混んでも、ほかへは移らずに空くのを待つ。
3. 並べるときは、先に全部を割り振らない。仕事を 1 本の列に置き、**枠の空いた機械が次を取りに行く**（速い機械が自然に多く取る）。長い仕事から先に出す。長さは前の記録、無ければ頼まれた順。空くのを待ってでも速い機械で動かす方が早く終わる仕事は、そちらに残す。手一杯だと断り続ける機械は、断られ続けた長さだけまだ空かないと見るので、空いている機械がいつまでも待つことは無い。
4. 枠の数 = `min(floor(cores / 仕事の cores), floor((空きメモリ − 予備) / 仕事の memory_gb))`。1 分の load が cores を超え、いまも cores の 7 割より多く使われている間は増やさない（1 分の平均だけで見ると、前の仕事が終わったばかりの空いている機械を外してしまう。直近 1 分に動いていた数までは入れ替え、何も動いていなければ 1 つは動かす）。司令塔は画面の応答を守るため、cores の半分まで（`placement.json` の `local_share` で変えられる）。
- 記録: `(プロジェクト, 仕事の名前, 機械) → 直近の秒` を 2000 件まで。

### 口（`/api/v1/placement`）
| 口 | 中身 |
|---|---|
| `GET /placement` | `{machines: […], kinds: [{kind, label, setting, now: {machine(s), why}, choices: [{machine, ok, reason}], old_main?}]}`。機械の `permission` は none・pending・lapsed（番号の期限切れ）・approved・revoked・llm_only（AONEXIS が無く LLM だけを貸す機械。貸し借りの口 `/lend/*` が無いので、頼むボタンを出さず「LLM だけ使えます」と出す。頼んだことの無い起きている機械へ、何も変えない頼みで 10 分に 1 回まで確かめ、寝ている間は最後の覚えで出す）。許可を待っている間だけ、読むたびに相手へ聞き直す（3 秒に 1 回まで。答えを待つのは 0.5 秒までで、遅い相手の答えは次に読んだときに出る。寝ている機械へは聞かない）。`old_main` は前の設定「チャットの主の機械」が残っているときだけ |
| `PUT /placement/{kind}` | 設定を変える（`settings.manage`・監査）。`addon:<id>` と `llm` は元の設定へ渡す（`llm` の `spread`・`unavailable` だけは `placement.json`） |
| `POST /placement/preview` `{kind, count, needs}` | 今頼んだらどこへ行くか（何も始めない） |

## 2. コマンドの実行を配る（`app/work/`）
### 仕事 1 つ（unit）
```
{ "id": "a1", "name": "backend の試験 3/8", "command": "python -m pytest -q tests/test_a.py tests/test_b.py",
  "cwd": "backend", "env": {"CI": "1"}, "timeout": 900,
  "needs": {"os": "" | "linux" | "mac", "tools": ["node"], "cores": 1, "memory_gb": 1.5},
  "collect": ["dist/**"], "changes": false, "network": "none" | "packages" }
```
- `command` は shlex で割った引数列として動かす（shell を通さない。パイプ・`&&` は使えない。今の確認のコマンドと同じ決まり）。
- 動く場所は、いつも箱の中（`maintenance/sandbox.container_argv`）。書けるのは作業場所の写しと箱の `/tmp` だけ。**外への通信は無し**が既定。`packages` は部品の配布元だけ（`egress_proxy` の新しい profile）。箱が作れない機械では動かさない。
- `env` は名前が `[A-Z][A-Z0-9_]*` で、`LD_`・`DYLD_`・`PATH`・`HOME`・`PYTHON…`・`NODE_OPTIONS`・`GIT_…` は断る。秘密は送らない。
- `changes: true` なら、終わった後の作業場所の差分を `changes.patch`（`git diff --binary`）として返す。元の作業場所へは自動で当てない。
- `collect` は作業場所の中だけ（リンクで外へ出る物は拾わない）。合計 1 GB まで。

### 支度（prepare）
試験には部品（`node_modules`・venv）が要る。相手の機械で 1 回だけ作り、使い回す。
```
"prepare": [ {"command": "npm ci", "cwd": "frontend", "key": ["frontend/package-lock.json"], "keep": ["frontend/node_modules"], "network": "packages", "timeout": 900} ]
```
- 覚えの鍵 = sha256（command・cwd・env・keep・network・`key` のファイルの中身・元のリポジトリの場所・os・arch・tools の版）。同じなら作り直さず、`keep` を Mac は APFS の clone、Linux は読み取り専用に書き込みを重ねて見せる。
- 箱の写しと支度は、受け取り箱の設定で選んだ外付けに置く（書き換えが多く、作り直せるため）。守る資料・外付けが見えない・リンクを置けない形式（exFAT など）のときは内蔵。送られてきた作業場所と結果は、いつも内蔵。
- 覚えは機械ごとに 20 GB・30 日まで、古い順に消す。同じ鍵を同時に作らない（後から来た仕事は待つ）。
- 支度と仕事の決まりは、プロジェクトの `.controldeck/work.json` に置ける:
```
{ "prepare": [ … ], "jobs": { "backend": { "command": "python -m pytest -q {files}", "cwd": "backend", "split": {"glob": "tests/test_*.py", "size": 12}, "needs": {…} }, "frontend": {…} } }
```
  `{files}` は split で分けたファイル（cwd からの道）に置き換わる。無ければ、分けない 1 つの仕事。支度に `name`、仕事に `uses`（要る支度の名前。無ければ全部）を書ける。`split.glob` は並びでも書け、`without` は、その名前の仕事が受け持つファイルを除く。
- AONEXIS 自身の決まりは、どの機械でも動く `backend` と、Linux の箱だけで動く `backend-linux`（空きポートで偽の相手を立てる・箱を起こす試験）に分けてある。Mac の箱は、決まった番号でしか待ち受けられないため。**そういう試験を足したら `backend-linux` の一覧へ足す**。どちらの箱でも動かない物（本物の箱・Chrome・外の名前解決・この機械のプロセスを見る物）は `--deselect` で名指しし、機械の上でそのまま流す。

### 貸す側の口（`/api/v1/llm/v1/lend/work…`。見出しの秘密の値・失敗の形は `addon-lending.md` と同じ）
借りる側の許可に `work`（既定は切）を足す。画面には「この機械の計算の力で、頼まれたコマンドを箱の中で動かします」と出す。`GET /lend/borrowers/me`・`GET /lend/addons` の応答に `work: true|false` を足す。許可が無ければ 403 `lend_not_allowed`。

| 口 | 中身 |
|---|---|
| `GET /lend/work/machine` | 1 節の機械の姿（自分の分。`id`・`name`・`here`・`awake` は無し）と `ready`・`reason`（箱が使えないなど） |
| `POST /lend/work/trees` `{key, project: {id, name}, base, have}` | 作業場所を用意する。`base` のコミットをもう持っていれば 200 `{tree, ready: true}`。無ければ `{tree, ready: false, have: 持っているコミット か ""}` |
| `POST /lend/work/trees/{tree}/bundle` `{upload_id}` | `/lend/uploads` で送った束を確かめて入れる（`team_bundle` の部品。束は信じない）。200 `{ready: true}` |
| `POST /lend/work/runs` `{key, tree, unit, prepare, local_only}` | 仕事を 1 つ始める。202 `{run, state, …}`。同じ `key` は同じ run を返す。枠が無ければ 409 `work_full`（`retry_after`） |
| `GET /lend/work/runs/{run}?after=&wait=` | `{run, revision, state: "preparing"|"running"|"passed"|"failed"|"error"|"canceled", exit_code, seconds, tail（最後の 8 KB）, files: [{id, name, size, sha256}], error: {code, message}}`。変わるまで最大 25 秒待つ |
| `GET /lend/work/runs?after=&wait=` | 自分の動いている run をまとめて（たくさん並べるとき、待つ要求を 1 本で済ませる） |
| `POST /lend/work/runs/{run}/cancel` | 止める（子のプロセスごと） |
| `GET /lend/work/runs/{run}/files/{file}` | 全部の記録（`log.txt`）・`changes.patch`・collect の物。`Range`・`X-Content-SHA256` は asset と同じ |
| `POST /lend/work/runs/{run}/received` | 受け取った（片付けてよい） |
- `failed` = コマンドが 0 以外で終わった（答え）。`error` = 動かせなかった（箱・支度・時間切れ・再起動での中断。`code` で分ける: `work_box`・`work_needs`（OS か道具が合わない）・`work_source`（写しを作れない）・`work_prepare`・`work_protected`・`work_timeout`・`interrupted`）。passed・failed でも、拾いきれなかった物などの断り書きがあれば `error` の `code` を空にして添える。
- 断り方: 404 `tree_not_found`・`run_not_found`・`file_not_found`、409 `tree_not_ready`・`bundle_incomplete`・`run_not_finished`、410 `already_received`、422 `bundle_refused`。trees の `key` は英数字 64 字まで。様子の `detail` は支度中の一言。一覧は `{revision, runs}` で、受け取っていない物の全部（`after` は空でもよい）。
- 作業場所は run ごとの使い捨て（`tree` から `git worktree` ではなく、objects を共有した clone）。終わったら消す。tree は最後に使ってから 7 日。
- 動いている間は `in_use` に出す（自動で眠らせない）。GPU は渡さない。
- 1 台で同時に動かす数は、貸す側が自分の機械の姿で決める（借りる側の数え間違いで溢れない）。
- 監査: 誰が・どのプロジェクトの・仕事の名前・結果。コマンドの出力は残さない。

### 頼む側（`app/work/run.py`）
```
async def run(project: Path, units: list[Unit], *, prepare=(), kind="run", machines=None, spread=None, local_only=False, fail_fast=False, on_change=None, job=None) -> Report
```
1. 作業場所の今の姿（未コミットの変更も）を 1 つのコミットにする（`team_bundle.snapshot`）。git でないフォルダ・送ってはいけない物（鍵・守る資料）があれば、この機械だけで動かすか、名前を出して止める。
2. `placement` で候補を決め、寝ている機械は使うと決まってから起こす。起きるのを待つ間も、起きている機械は先に進む。
3. 機械ごとに、束を 1 回だけ送る。送るのは履歴なしの 1 コミットで、同じ project の 2 回目からは、前に送った物との差分だけ。`prepare` は、全部の仕事に同じ並びか、仕事の id → 支度。`machines=[]` は、その 1 回だけ自動。
4. 列から取って動かす。**この機械の分も、同じ箱・同じ部品（`work/box.py`）で動かす**。
5. 機械が落ちた・切れた（ほかにも機械があれば 1 分、無ければ 3 分つながらない）ら、その機械の仕事を列へ戻し、別の機械で動かす。1 つの仕事は 2 回まで。コマンドが失敗しただけのときは、やり直さない。
6. 途中で残りを止める（`fail_fast`）・取り消しは、動いている全部の機械へ伝える。
7. 結果: 仕事ごとの機械・秒・終了コード・記録の場所と、全体の「かかった時間・1 台でやったときの見込み」。

### 入口
- `./deck.sh work machines` / `./deck.sh work run [--on auto|here|<機械>] [--spread one|many] [仕事の名前…]` / `./deck.sh work run -- <コマンド>`（ほかに `--with`・`--timeout`・`--fail-fast`・`--json`。分けた 1 つだけは `backend.3`）。別のプロセスで動くので Job にはならないが、記録から読んで、ホームの「動いているもの」に出す（管理者だけ）。端末の Claude Code・Codex からも使える。結果は 1 行ずつ、最後に落ちた物の終わりの行。終了コードは、全部通れば 0。
- エージェントの道具 `work_run`・`work_status`（会話・Nexarch のリーダー）。`work_run` の引数は `commands`（コマンドの並び）か `jobs`（`work.json` の仕事の名前）のどちらかと、`cwd`・`on`・`spread`・`timeout`・`changes`（変えたファイルを受け取るか）。
- Nexarch の確認のコマンド: チームの「試験をする機械」の選び。種類 `check` の配り方に従う。自動のとき、ほかの機械で道具や部品が足りずに動かせなかった確認は、この機械で動かし直す。
- ワークフローのノード「コマンドを機械で動かす」（`work.run`）。
- Project Lab の「実行」（`project_lab/far_runs.py`）: 機械を選んだときと、「頼まれたコマンド」を 1 台に決めてあるときだけ、ほかの機械で動かす。作ったファイルは相手の写しに残るので、自動では送らない。待ち受けるサーバー・監視・環境変数・プロジェクトの中の実行環境を使う物は、理由を出してこの機械で動かす。
- 会話・管制室・Jobs には、今と同じ Job として出る（機械の名前と、終わった数/全部の数）。

## 3. 代理（ControlDeckNode）
- `/v1/lend/*` はそのまま中継する。代理は、コマンドを動かす口を自分では持たない（代理の AGENTS.md の決まり）。だから、AONEXIS の入っていないゲーム PC は LLM だけを担う。
- 上流へは HTTP/1.1 で話す（AONEXIS は 1.0 の要求を手元とみなさない）。

## 4. 守ること
- 箱の外でコマンドを動かさない。箱が作れなければ断る（この機械でも、相手でも）。
- 許可は 3 つ（Add-on・チーム・コマンド）を別々に選ぶ。取り消したら、動いている物を止める。
- 守る資料が入ったプロジェクトは `local_only`。手元とみなす機械（`nodes.is_hand`）だけで、部品の配布元へも通信しない（`work_protected`。前に作った支度の覚えは使う）。
- 相手から来た物（束・ファイル・文字）は信じない: 大きさの上限・道の確かめ・制御文字を除く。
- 応答を守る: 数える・送る・束を作るのはスレッドで。配る処理は、仕事が無い間は何も動かさない（常駐のループを足さない）。

## 5. まだしないこと
- 動いている仕事を途中で別の機械へ移すこと。
- 1 つの仕事を複数の機械にまたがらせること（モデルの分割など）。
- GPU の要るコマンドを配ること。
