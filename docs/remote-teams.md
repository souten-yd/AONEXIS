# Nexarch のチームをほかの機械で動かす

司令塔（Mac）の会話で決めた仕事を、推論 PC の Nexarch（Claude・Codex・OpenCode の担い手）に任せ、結果を司令塔の作業場所へ戻す。
`addon-lending.md` の「貸す・借りる」と同じ許可・同じ通信の道を使う。言葉: **貸す側** = チームを動かす機械、**借りる側** = 頼む機械（司令塔）。

## 要点
- 利用者が見るチームは、いつも司令塔の 1 つの板（`teams.json`）。ほかの機械で動くチームは、その記録に `machine`（ノードの id）と `remote`（貸す側のチームの id・受け取った版）を持つだけ。会話の札・管制室・Project Lab は、同じ記録を同じ画面で見せる。
- ファイルは git で渡す。司令塔が作業場所の今の姿を 1 つの束（git bundle）にして送り、チームのブランチを束で受け取る。取り込み（元のブランチへ）は、司令塔でいつもと同じ確かめをしてから行う。
- チームを動かす機械は選べる: **この機械**・**〈推論 PC〉**。既定を設定に置き、依頼書の札で 1 回ごとに変えられる。
- 貸す側は、頼まれたチームを自分の許す場所の中にだけ作る。借りる側から場所の名前は受けない。

## 許可
- 借りる側の許可に `teams`（既定は切）を足す。Add-on を貸す許可とは別に選ぶ。画面には「この機械の Claude・Codex のログインと計算の力を使い、頼まれた仕事のためにコマンドを動かします」と出す。
- `GET /lend/borrowers/me` と `GET /lend/addons` の応答に `teams: true|false` を足す。許可が無いのに頼むと 403 `lend_not_allowed`。

## 通信（`/api/v1/llm/v1/lend/teams…`。見出しの秘密の値・失敗の形は `addon-lending.md` と同じ）
| 口 | 中身 |
|---|---|
| `GET /lend/teams/choices` | 使えるリーダーと担い手（今の `model-choices` と同じ形の `choices`）・動かせるか（`ready`、だめなら `reason`）・守る会話のチームを受けられるか（だめなら `closed_reason`） |
| `POST /lend/teams` | `{key, name, text, project: {id, name}, bundle: upload_id, base: コミット, branch: 元のブランチの名前, inputs: [{upload_id, name}], leader, roles, settings, local_only, data_class}` → 201 `{team, revision, head, outputs, state}`（様子と同じ形）。同じ `key` は同じチームを 200 で返す。`bundle` が空なら、前に受けた物に `base` がある |
| `GET /lend/teams/{team}?after=&wait=` | `state`（下の「写す欄」）と `revision`・`head`（チームのブランチの先頭。まだ無ければ空）・`outputs`（`{file, path, size, sha256}` の並び）。変わるまで最大 25 秒待つ |
| `POST /lend/teams/{team}/tool` | `{name, arguments, key}`。今の Nexarch の道具（message・control・task・roles・settings・finish の close）を、借りる側のチームにだけ動かす。`land` は受けない（取り込みは借りる側でする）。同じ `key` は 1 度だけ行い、前の答えを返す。守りの設定（自走度の上げ方・外への通信・`local_only` など）は外から変えられない |
| `POST /lend/teams/{team}/bundle` | `{have: コミット}` → `have` から `head` までの束を作り `{file, size, sha256, head, ref}`。`have` を知らなければ、任された時の `base` から作る |
| `GET /lend/teams/{team}/files/{file}` | 束・チームの保管の成果物。`Range`・`X-Content-SHA256` は asset と同じ |
| `POST /lend/teams/{team}/received` | 閉じたチームで、受け取りが済んだ（貸す側は片付けてよい） |
- 送る束と資料は `/lend/uploads` で先に送る（続きから・同じ中身は送り直さない）。
- 断る理由の `code`: 許可が無い 403 `lend_not_allowed`・知らないチームやファイル 404 `team_not_found`／`file_not_found`・動かせない 409 `team_not_ready`・多すぎる 409 `too_many_teams`・前のコミットが無い 409 `bundle_incomplete`（借りる側は初めからの束を送り直す）・束が使えない 409 `bundle_failed`・変更が無い 409 `no_changes`・動いている 409 `team_running`・使えない操作 422 `tool_not_allowed`・チームの側が断った `team_refused`（文はそのまま見せる）。

### 写す欄
`name`・`leader_run`・`leader_runs`・`plan`・`tasks`・`timeline`・`questions`・`requests`・`result`・`usage`・`limits`・`last_team_checks`・`roles`・`members`・`leader`・設定の欄・`git` のブランチの名前。貸す側の道・アカウントの名前・箱の情報は出さない（道は「（作業場所）」に、アカウントは別名に置き換える。計画・確かめ・上限の欄が無いと、管制室と Project Lab の画面が手元のチームと同じに見えないので足した）。

## 借りる側の動き
1. 会話で依頼書の下書きを作る（今と同じ）。札に「動かす機械」を出し、選べない機械は理由を添えて選べなくする。下書きの間は何も送らない。
   - OpenCode を動かせない機械（箱を作れない）では、会話の LLM が 1 回の生成で下書きを作る（道具なし。壊れた答えは 1 回だけ頼み直す。分からない欄は空のままにするか、会話で聞く）。口は会話の送信の `mode: "chat"` ＋ `code_team`、作れるかは `GET /commander/team-machines` の `opencode` と機械の一覧、作業場所は `GET /commander/team-projects` から選ぶ。読むのは会話の文だけ（添付の中身は読まない）。始まった後の操作は札でする。
2. 「この内容で任せる」で始める: 寝ていれば起こす → 今の姿を束にする → 足りない分を送る → 頼む。途中の段（起こしています・送っています 12/40 MB・始まりました）を札に出す。姿は、起こす前・押した時の物を送る（待つ間に変わった物を混ぜない）。始まらなかったら下書きへ戻し、直した文と理由（`draft.error`・`draft.machine`）を残す。リーダーと担い手の既定は貸す側の設定を使い、始まってから変えられる（使える物は機械ごとに違うため）。
3. 今の姿の作り方: 作業場所の git に、別の index（`GIT_INDEX_FILE`）で書き込んだコミットを作り、`refs/nexarch/<チーム>/base` に置く。利用者のブランチ・index・作業中のファイルは変えない。`.gitignore` は守る。未コミットの変更も含むことを札に書く。git でないフォルダは、秘密が無いのを確かめてから git にする。取り込みでは、任せた時からの変更だけを元のブランチへ入れる（書きかけの分を二重に入れない）。
4. 守る物: 鍵・設定・秘密の置き場、守る資料は送らない（今の `team_inputs` の判定を使い、あれば名前を出して止める）。守る会話・守るプロジェクトのチームは `local_only` にする。守る会話でなくても、作業場所をそのまま送るので、頼めるのは手元の機械（`home_lan`）だけにする。
5. 見張り: チームが動いている間だけ `GET …?after=&wait=25` を続ける。`head` が変わったら束を受け取り、`refs/heads/nexarch/<チーム>` へ入れる。差分・変更の一覧・取り込みは、手元のブランチを今の部品で読む。
6. 束は信じない: 大きさの上限・`git bundle verify`・`fsck` つきで、決まった 1 つの ref だけを受ける。フックは動かさない（束にフックは入らないが、`core.hooksPath` を空にして実行する）。
7. 通信が切れても、チームは貸す側で動き続ける。札は「つながりません（最後に見たのは 3 分前）」にして、戻ったら続きから写す。その間に押した操作は、寝ていれば起こして待ち、起きているはずなら 15 秒で「もう一度押してください」と断る。借りる側の AONEXIS を起動し直しても、記録から見張りを続ける。
8. 手元の配る処理・見張り・再開・起動時の「中断」の印は、`machine` を持つチームに触らない。

## 貸す側の動き
- 場所: 今のチームの置き場の下の `.lent/<借りる側>/<プロジェクト>/<key>/`（チームごとの写し。同じプロジェクトの 2 つのチームが、作業中のファイルを取り合わないため）。受けたコミットは `data/ai-commander/lent/` の倉庫に貯め、次からは足りないコミットだけを受ける。続きの依頼は同じ写しの上で走る。
- 束は、大きさの上限・`git bundle verify`・`fsck` つきで受ける。リンクで場所の外を指す物・`.git` という名前の物・submodule は断る（借りる側は、git に入っている物なら始める前に理由を出し、入っていない物なら外して札に書く）。フックと、束から来た git の設定は使わない。
- 始め方は、今の「作業場所を選んで頼む」と同じ `team_leader.create_and_start`。持ち主は許可した管理者、記録に `lent_to`（借りる側の id）を付ける。リーダーと担い手の決まり（OpenCode はリーダーにできない・箱の外で動かさない・`local_only`）は同じ関数が見る。
- 動いているチームは `in_use` に出す（自動で眠らせない）。質問を待って止まっているチームは「待っている質問 N 件」とし、眠るのを 30 分だけ止める。起きたら続きから。
- 許可を取り消したら、その相手のチームを止める。作ったファイルは 14 日残してから片付ける。
- 監査に残す: 誰が・どのチームを・始めた/止めた/閉じた。依頼の文と差分は残さない。

## まだしないこと
- Git LFS の実体・submodule・作業場所の外へのリンクは送らない（あれば札に書く）。
- 動いているチームを途中で別の機械へ移すこと。
