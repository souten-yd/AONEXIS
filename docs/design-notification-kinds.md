# 通知の種類とお休みモード（2026-11-23）

すべての通知は `backend/app/alerts/events.py::notify_event(kind, ...)` を通る。判断の順: ① 利用者ごとの種類の有効・無効 → ② お休みモード → ③ `webpush`。設定は `data_dir/push/notify-prefs.json`（利用者 ID ごと・上書きした値だけ）。画面は 設定 → 通知。API は `GET/PUT /api/v1/notification-settings`（本人の分だけ）。

## お休みモード
既定は有効・22:00〜07:00（サーバーの地域の時刻、日またぎ可。開始を含み終了を含まない）。休み中の通知は送らず捨てる。緊急の監視の警報（app_down・app_health_failed・gpu_temp_c・cpu_temp_c）は「お休み中も送る」を有効にしたときだけ通す（既定は無効。2026-11-23 利用者「お休み中の通知は届かないようにしてほしい」）。拡張機能の停止（`service_not_running`・`service_unreachable`）も緊急に含める（2026-12-26）。

### 夜に拡張機能の役目が止まったとき（2026-12-26 利用者「夜に止まった場合は、LLM（フロンティア/ローカル）に判断を求めて」）
設定 → 通知 の「お休み中の緊急の知らせ」は 3 択: **AI が判断して、必要なら起こす**（既定）／いつも送る／送らない。AI が見るのは拡張機能の停止だけで、監視の警報は「いつも送る」を選んだときだけ夜に届く。

1. 3 分続いた停止の知らせがお休みで届かなかったら、`addons/night_judge.py::ask` が「起こす」か「様子を見る」かを LLM に聞く。再起動や設定の変更はさせない（落ちたプログラムは systemd／launchd が起こし直す）。
2. 順番は、外のモデル（Models → 外部への送信 で「夜の異常の判断」を入にしたとき。`:free` は使わない）→ 手元の既定のモデル。いま使える AI と、最後の判断に使ったモデルは、同じ設定の下に出る（`GET /notification-settings/judge`）。
3. **外のモデルへ渡すのは、型で縛った区分だけ**（`addons/night_contract.py::NightFacts`。2026-12-28）: 異常の種類（つながらない／役目が止まったと伝えてきた）・預かり物の有無・止まっている長さの区分・起きるまでの長さの区分・聞き直した回数。拡張機能の名前と health の `message` は渡さない（自由な文なので、氏名・金額・資料の名前・URL・鍵が混ざらない保証が無い。長さを切っても守りにならない）。欄を足すときも、文を入れられる欄は作らない（試験が見張る）。
4. **手元のモデルには、拡張機能が health で伝えた文も渡す**（`local_only`。この機械と、手元と確かめた機械だけ）。文の中の指示には従わせない。
5. **外への道はサーバーの中だけ**: `night_judge` が `cloud.chat_once` を直に呼ぶ。この許可は `cloud.INTERNAL_CALLERS` にあり、ゲートウェイの見出し（`x-control-deck-client: alerts`）で名乗った要求は 403。ミラーは中継へ渡す前に断り、自分も外へは聞かない。送る直前に、異常が続いているか・拡張機能が有効か・任せている人がいるか・外部への送信の許可・使うモデル・月の上限・用途の切を確かめ直し、だめなら手元のモデルへ移る。
6. 答えは `{"decision": "wake" | "wait", "reason": 理由の語}` だけを受け取る。語は `night_contract.REASONS` の表にある物だけで、通知と画面に出す日本語もこの表の文。形が少しでも違えば、次のモデルか決まりへ進む。
7. 預かり物があるとき（拡張機能が**正常なときの health の `message`** で伝えていた、または `service_not_running` を自分で伝えてきた）は、様子見なら 10 分後に聞き直し、止まって 30 分で必ず起こす。どのモデルも答えられないときも起こす。預かり物が無ければ 1 回だけ聞き、朝に知らせる。30 分は治るまで通しで数え（理由が入れ替わっても戻さない）、返事を待っている途中でも打ち切る。預かり物の有無（拡張機能の id だけ）は `push/addon-holding.json` に残し、AONEXIS を起動し直しても忘れない。
8. 起こす通知は 1 人ずつ届いたかを見て、届かなければ 1 分おきに送り直す（AI には聞き直さない）。1 時間以内にもう一度止まったときも、お休み中の人の分は同じように判断する。
9. 答えと理由は通知とホームの要対応に添える。ログと `push/night-judge.json`（最後の判断）には、理由の語・モデル・時刻だけを残す。

拡張機能を作る人へ: 止まると困る物を預かっている間は、`status: healthy` に `message`（例「実行中の処理 3 件・期限まで 2 時間」）を付ける。外の LLM へは渡らないが、Push の中継とホームには出うるので、金額・名前・鍵は書かない。

採点（18 場面）: 手元の既定のモデルと外の小型モデルで測った結果は `implementation-status.md`。

続いている拡張機能の異常は捨てない（2026-12-26）。知らせは 1 件の異常に 1 回だけなので、休み中に捨てると朝になっても届かなかった。休み中だった人には、明けてもまだ治っていなければ 1 回だけ届ける（`addons/health.py::_watch`）。途中で治れば届けない。

## 種類
| 種類 | いつ | 既定 | 検出の場所 |
|---|---|---|---|
| code_done | OpenCode の回の完了 | 有効 | `workflows/chat_persist.py` の chat.completion ジョブの終わり → `alerts/chat_events.announce_turn` |
| code_question | 質問待ち・プランの「決めてもらいたいこと」 | 有効 | `on_tool`（question が running）、`announce_turn`（plan の答え） |
| code_permission | 許可待ち | 有効 | `on_permission`（pending） |
| code_failed | OpenCode の回の失敗 | 有効 | `announce_turn(failed=True)` |
| code_interrupted | 再起動で中断 | 有効 | `jobs/service.py::recover_on_startup`（#561） |
| research_done | 調査（web・academic・deep・research）の完了・失敗 | 有効 | `announce_turn` |
| chat_done | 60 秒以上かかった会話の答え | 無効 | `announce_turn` |
| workspace_gate | 作業場の関門の合格・不合格 | 有効 | `integrations/opencode/router.py` の関門ジョブ |
| workspace_adopted | 取り込み・マージ | 有効 | 同 adopt・merge |
| workspace_disk | 空きが少なくて保存できない | 有効（1 時間に 1 回） | `chat_persist.autosave_turn` |
| team_task | Nexarch の AI チームのタスクの報告・停止 | 有効 | `commander/team_watch.py::tick`（60 秒ごとの見張り） |
| project_run | Project Lab の実行の終わり | 有効 | `project_lab/runs.py::_announce_finished` |
| media_done | 画像・音楽・3D などの生成・編集の完了・失敗 | 有効 | `addons/execution.py::create_agent_tool_job` |
| model_error | モデルの起動の失敗（管理者・10 分に 1 回） | 有効 | `models_mgmt/gateway.py` |
| addon_alert | 拡張機能につながらない・拡張機能が伝えてきた異常が 3 分続いた（管理者・治るまで 1 回。お休み中なら明けてから） | 有効 | `addons/health.py::_watch` |
| update | 更新・承認待ち | 有効 | `maintenance/auto_update.notify`（通知チャンネル push 経由） |
| alert | 監視の警報 | 有効 | `alerts/engine.py`（通知チャンネル push 経由） |
| patent_watch | 特許の期限（件数だけ） | 有効 | `patents/watch.py`（通知チャンネル push 経由） |

update・alert・patent_watch は従来どおり、通知チャンネル「この AONEXIS の通知」（push）を選んだときだけ届く。

## 載せない物
会話の本文の全文・パス・鍵・URL は載せない（題は会話の題、本文は 1 行の要約。`one_line` が伏せる）。秘密の会話は題も要約も載せず「秘密の会話」とだけ出す（Push は Apple・Google の push service を通る）。特許の画面（Patent）の AI 作業は会話の通知を出さない。

## 入れなかった案
- 特定の「特許の会話」だけを見分ける印は会話に無いため、秘密の会話の判定（`confidential_at`）に任せた。
