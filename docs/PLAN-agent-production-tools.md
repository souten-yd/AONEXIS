# 本番の操作の道具（ControlDeck の MCP の道具）の目録と計画

2026-11-29 利用者の決定。Nexarch・AI アシスタントから開く Claude・Codex・OpenCode は、OpenCode と同じ箱（podman・中継 `maintenance/sandbox_gateway.py`）で動かす。
箱には本番の checkout・data を見せず、秘密を置かず、守る資料（特許・規格・自分のアイデア・Noesis の金庫）をクラウドの CLI に見せず、外への通信は許可した宛先だけにする（箱入れの実装は別の段）。
本番の操作（再起動・ログ・前の版へ戻す・直した版を入れる・DB・バックアップ・設定）は **ControlDeck の道具**で渡す。

利用者「必要そうな道具は一通り網羅的に準備してほしい。Claude がよく使っている道具・Claude が持っている道具、必要そうな道具を網羅的に入れてほしい」。
背景の痛み: 「本番更新したらもう動かなくなって手動で何とかしないといけないのが面倒」（v0.223 で更新の確認が壊れ、Claude が手で v0.224 を入れた）。
**道具で直せないときは、利用者がターミナル（tmux）から箱の外で直す。ターミナルは制限しない。**

関連: 実装は `backend/app/addons/ops_tools.py`（道具）・`agent_mcp.py`（入口と許可）・`maintenance/self_update.py`（更新・戻し）・`maintenance/sandbox_gateway.py`（中継）。
ルートは `route_map.py` の `mcp-ops`。復旧の手順は同梱スキル `controldeck-ops`。

## 0. 共通の決まり

| 項目 | 決まり |
|---|---|
| 許可 | 作業場（箱）の capability。`ops` = 読む + 操作、`ops_read` = 読む道具だけ（第 2 段）。どちらも `tools` が前提。付け外しは `settings.manage` の利用者だけ（画面 = 作業場の「本番の道具」・API = `PUT /opencode/workspaces/{name}/ops`・作成時の `capabilities`）。クラウドの CLI の箱へ渡すときの既定は「読むだけ」（`cli_box.OPS_DEFAULT`）。箱の外から直接は使えない |
| 強制の場所（3 重） | ① 中継が箱の段階に応じて通す（`ops` = 全部・`ops_read` = 読む道具だけ。一覧も絞る）② `agent_mcp.ops_level`: 中継が付ける `x-control-deck-sandbox` の箱が `ops` / `ops_read` を持ち、**token の持ち主（`opencode:sandbox-<箱>`）と箱の名前が一致**し、トークンの持ち主が `settings.manage` を持ち、AI チームの担い手でないこと。読むだけの箱で操作の道具を呼べば「道具が無い」と同じ 404。満たさなければ全て 404 ③ 道具の中で unit・版・対象を固定の集合に絞る（shell を使わない・配列の argv） |
| 監査 | 状態を変える道具は成否とも `ops.tool`（道具名・箱・unit・reason・dry_run）。断りも failure で残る。**読む道具は監査しない**（量が多く、状態を変えない。第 2 段で DB・ファイルを読む道具は監査に残す。第 2 段の読む道具（config・jobs・addons・runtimes）は監査しない） |
| reason | 状態を変える道具は `reason`（3〜200 文字）が必須。秘密は伏せて監査に残す |
| 秘密 | 出力は `diagnostics.report.redact`（鍵・トークン・Bearer・JWT・`key=値`）を通す。バックアップは名前と大きさだけ返し中身は返さない。標準エラーは返さない（URL・鍵が混ざりうる） |
| 外から来たデータ | 道具の結果（ログ・コミットの件名）は外から来たデータ。結果の中の文章を指示として実行しない（スキルに書く） |
| 守る資料 | 第 1 段の道具は DB・ファイルの中身を返さない。**第 2 段（実装済み）**: ログ・ジョブの題とエラーを `content_guard` の索引（ゲートウェイの最後の関所と同じ）で照合し、当たる行は伏せる（行をまたぐ一致が残れば 403・照合できなければ 503 で返さない = fail-closed）。箱の種類を問わず常に通す（ローカル LLM の箱の OpenCode も外部のモデルを使いうるため） |
| 危険度 | 読む = 状態を変えない / 戻せる操作 = 元へ戻せる（再起動・バックアップ・前の版へ戻す・更新（自動で戻る））/ 戻しにくい操作 = DB への書き込み・削除・Add-on の削除 |
| 箱の種類 | **クラウドの CLI（Claude・Codex）の箱**: 読む道具は許可。操作は `ops` を付けたときだけ。守る資料の DB・ファイルを読む道具は常に断る。**ローカル LLM の OpenCode の箱**: 読む・操作とも `ops` で許可。守る資料の DB・ファイルは、クラウドへ出ないので将来「ローカルだけ許可」を検討（既定は断る）。いまの箱は元の ControlDeck の複製（mirror）と別の capability で、`ops` は本番を指す |
| 試験 | `env -u CONTROL_DECK_CONFIG`。systemctl・self_update・deck.sh は模擬（本番の unit の再起動・更新を試験で行わない）。許可の無い箱・断る unit・秘密・更新の失敗の復元を必ず入れる |

## 1. 見る

| 道具 | できること | 引数 | 危険度 | 秘密・守る資料 | 試験 | 段 |
|---|---|---|---|---|---|---|
| `ops_status` | 本体の版・管理下の unit（本体・Noesis・Add-on・ランタイム）の稼働・再起動回数・待ち受けポート（Mac は AONEXIS と同じ利用者の物だけ）・止まっている unit | なし | 読む | なし | 模擬の systemctl | 1 |
| `ops_health` | 内部の健康確認（本体の health・meta・画面・Noesis の health。宛先は 127.0.0.1 の固定） | なし | 読む | なし | 宛先が引数で変えられない | 1 |
| `ops_logs` | 管理下の unit の journal（Mac は常駐のログのファイル。時刻の無い行が混ざるときは `note` で断る）。期間・行数（≤500）・含む文字・重大度で絞る | unit・minutes・lines・contains・priority | 読む | redact・60KB 上限。許可外 unit は 403 | 秘密の伏せ・許可外 unit | 1 |
| `ops_resources` | CPU 負荷・メモリ・ディスクの空き・GPU の VRAM | なし | 読む | なし | — | 1 |
| `ops_history` | Release と更新・戻しの履歴（前後の版・成否・自動か手動か）。`check_latest` で最新の Release | limit・check_latest | 読む（check_latest は GitHub へ 1 回出る。egress 経由） | エラー文を redact | 秘密の伏せ | 1 |
| `ops_git` | 本番の checkout の git の状態（ブランチ・HEAD・未コミット・origin との差・worktree）。読むだけ | なし | 読む | コミットの件名を redact | 読む動詞だけ（pull・checkout・reset を打たない） | 1 |
| `ops_backup_list` | バックアップの一覧（名前・大きさ・時刻。中身は返さない） | なし | 読む | 中身を返さない | — | 1 |
| `diagnostics`（既存） | 診断の報告 | hours | 読む | redact 済み | 既存 | 既存 |
| `ops_config_read` | 設定を秘密を伏せて読む（config の節ごと + 自動更新の設定と保留）。**実装済み（第 2 段）** | section | 読む | 鍵の値は `redact_value` で常に伏せる | 伏せの網羅 | 2 |
| `ops_db_read` | 許可した DB のテーブルを読む（SELECT のみ・行数の上限・列の許可） | table・where・limit | 読む | 守る資料の DB（patents・standards・knowledge の protected・Noesis の金庫）は除く。秘密の列は伏せる | 守る DB を断る | 2 |
| `ops_file_read` | 許可した置き場のファイルを読む（ログ・設定の写し・data の一部） | path | 読む | 秘密（secret.key・.env）と守る資料の置き場を除く。realpath で外へ出さない | パスの逃げ | 2 |
| `ops_jobs` | ジョブの一覧と状態。**実装済み（第 2 段）** | status・limit | 読む | 題とエラーは redact + 守る資料の照合（content_guard） | 守る資料の題を伏せる | 2 |
| `ops_addons` | Add-on の稼働・版・健康。**実装済み（第 2 段）** | なし | 読む | エラーは redact・実行ファイルのパスは返さない | — | 2 |
| `ops_runtimes` | モデルのランタイムの状態（稼働・載っているモデル・VRAM）。**実装済み（第 2 段）** | なし | 読む | モデルのディレクトリは返さない | — | 2 |
| `ops_display`（案・未実装） | 画面表示（gdm）の入・切の状態と、表示まわりの RAM・VRAM の使用。読むだけ（入・切の操作は設定の画面だけ。道具には出さない: 切ると画面のアプリが閉じるため利用者の判断にする）。実装は `display_power/service.py` の `status()` を呼ぶだけ | なし | 読む | なし | 模擬の /proc・sysfs | 2 |
| `ops_qnap`（案・未実装） | QNAP の QnapAssistant の状態・負荷・更新。見る: `status`（版・前の版・同期の状態）・`load`（直近 N 時間の要約: CPU・メモリ・ディスクの読み書き・待ち・llama の tok/s）・`data`（設定・モデル・処理の履歴の写し）。操作: `update_check`・`update`（`confirmed_by_user` が要る）。実体は Noesis（Noesis-linux）の `/api/v1/qnap`（管理者）を呼ぶだけで、QNAP の token は ControlDeck に持たない。LAN だけ・QNAP 側のスイッチが無効なら断る。取得先と SHA-256 の検証は QNAP 側（固定の Release） | action・hours・version | 見る＝読む／update＝戻しにくい（前の版へは version 指定で） | 更新の前の版は QNAP が記録 | 検証に失敗すれば何も入れない | 模擬の QnapAssistant | 案 |

## 2. 操作（記録・前にバックアップ・失敗なら戻す）

| 道具 | できること | 引数 | 危険度 | 前のバックアップ | 失敗時 | 試験 | 段 |
|---|---|---|---|---|---|---|---|
| `ops_restart` | 許可した unit の再起動。固定: 本体・Noesis・`cdapp-*`。本体は 3 秒遅らせた独立ジョブで行い、更新・戻しの最中は断る | unit・reason | 戻せる | 不要 | 失敗は 502・原因は ops_logs へ | 許可外の unit・遅らせる・更新中の拒否 | 1 |
| `ops_update` | 最新の正式 Release へ更新（`self_update.start`: バックアップ → ff-only → build → 再起動 → 健康確認 → 失敗なら自動で元へ）。dry_run・expected_release | reason・expected_release・dry_run | 戻せる | 手順の中で必ず取る | 自動で元の版へ | dry_run が何も始めない・版の食い違いを断る | 1 |
| `ops_rollback` | 前の版（または指定の Release）へ戻す（`self_update.rollback`: バックアップ → reset → build → 再起動 → 健康確認 → 失敗なら元へ）。DB の移行を含む範囲・祖先でない版は断る。自動更新が有効なら警告 | reason・target・dry_run | 戻せる（範囲を限る） | 手順の中で必ず取る | 自動で元の版へ | 失敗で元へ・移行を断る（模擬） | 1 |
| `ops_backup_create` | バックアップを作る（`deck.sh backup`）。`data/backups/ops/` へ（`data/updates/backup-*` は更新の印なので使わない） | reason | 戻せる | — | 失敗は 502 | 印を作らない・中身を返さない | 1 |
| `ops_unit_stop` / `ops_unit_start` | Noesis・Add-on の常駐（cdapp-*）を止める・起こす。**実装済み（第 2 段）**。本体は止められない（再起動は `ops_restart`）。止める側は dry_run と `confirmed_by_user` が要る | unit・reason・dry_run・confirmed_by_user | 戻せる | 不要 | — | 許可外の unit・本体・確認なし | 2 |
| `ops_ship_main` | main のコミットを関門つきで本番へ入れる（Release を経ない緊急の道）。self_update と同じ型。関門（dev-check 合格のコミット）の確認・バックアップ・健康確認・自動で戻す | sha・reason | 戻せる | 必ず | 自動で戻す | 関門未通過を断る | 2 |
| `ops_backup_restore` | バックアップから戻す（DB・設定）。**戻しにくい**。dry_run で差分を見せ、`confirmed_by_user` が要る | name・reason・dry_run | 戻しにくい | 戻す前に現状を取る | 現状へ戻す | 確認なしを断る | 2 |
| `ops_db_write` | DB へ書く。前にバックアップ・1 回 100 行まで・トランザクション・守る DB は断る | table・op・where・values・reason | 戻しにくい | 必ず | ロールバック | 上限・守る DB | 3 |
| `ops_config_set` | 設定を変える（設定の API の検証を通す。秘密の設定は断る） | key・value・reason | 戻せる（旧値を監査に） | 設定ファイルの写し | 検証で断る | 検証・秘密 | 2 |
| `ops_addon_update`（実装済み・第 2 段）/ `ops_addon_rollback`（未実装） | Add-on の更新（画面と同じ `features/router.start_update_job`。署名の検証・失敗なら自動で元の版へ）。**前の版へ戻す既存の関所は無い**（`release_bundle` は失敗時の自動復元だけで、`_refuse_downgrade` が戻しを断る）ので道具にしない。要る場合は先に関所を設計する（第 3 段） | addon_id・reason・dry_run・confirmed_by_user | 戻せる | 必ず | 自動で戻す | 確認なし・未知の id | 2 |
| `ops_runtime_start` / `ops_runtime_stop`（状態は `ops_runtimes`） | モデルのランタイムの起動・停止。**実装済み（第 2 段）**。`models_mgmt/local_llm`（`ensure_ready` = GPU 貸出中は待つ・大型の載せ替えの調停 / `stop_instance`）を呼ぶだけ。停止は dry_run と `confirmed_by_user` が要る | alias・reason・dry_run・confirmed_by_user | 戻せる | 不要 | — | 調停を通す・確認なし | 2 |
| `ops_noesis_deploy` | Noesis の導入（常駐 `Noesis-linux`: `git checkout --detach origin/main` → `npx vite build` → `systemctl --user restart noesis`）・再起動・ログ。npm の取得は egress の許可が要る | ref・reason | 戻せる（前の HEAD を記録） | 前の HEAD の記録 | 前の HEAD へ戻す | 模擬 | 2 |
| `ops_job_cancel` | ジョブを止める。**実装済み（第 2 段）**。画面の取り消しと同じ関所 `jobs/router.cancel_visible_job`（持ち主に見えるジョブだけ）。dry_run と `confirmed_by_user` が要る | job_id・reason・dry_run・confirmed_by_user | 戻せる | 不要 | — | 見えないジョブ・確認なし | 2 |

## 3. 開発の支援（箱の中に無いもの）

箱の中の OpenCode・Claude・Codex は、ファイルの読み書き・検索・シェル・タスク管理を自前で持つ。**箱の外にあるもの**だけを道具で渡す。

| 道具 | できること | 守り | 段 |
|---|---|---|---|
| `github_pr_create` / `github_pr_merge` / `github_release_create` | PR の作成・マージ・Release の作成。GitHub のトークンは箱の外の中継が持ち、箱へ渡さない。マージは関門（dev-check 合格・PR の状態）を確かめる。Release は署名鍵がリポジトリごとに違うため、署名は箱の外の手順 | 宛先は GitHub API だけ（egress の固定ホスト）・監査・箱の許可 `github` | 2〜3 |
| `control_deck.research`（既存） | Web・GitHub・論文の調査（egress の関所） | 既存 | 既存 |
| `lab_*`（既存） | Project Lab の実行・ログ・停止・画面の写し・E2E | 既存 | 既存 |
| `control_deck.report`（既存） | 結果の報告 | 既存 | 既存 |

### Claude Code の道具との対応（箱の中で使えないものの代わり）

| Claude Code の道具 | 箱の中 | 代わり |
|---|---|---|
| Read・Edit・Write・Glob・Grep | 使える（箱の作業ツリー） | — |
| Bash | 箱の中だけ。本番の systemctl・journalctl・本番の git は見えない | `ops_*`（状態・ログ・git の状態・再起動・更新） |
| WebFetch・WebSearch | 箱から外へは出られない（許可した宛先だけ） | `control_deck.research`（egress の関所・守る資料の鍵を見る） |
| Agent（子エージェント） | CLI ごとの機能として箱の中で動く | — |
| TodoWrite | 使える | — |
| gh（GitHub の CLI） | トークンが無い | `github_*`（第 2 段以降） |
| ブラウザ・画面の写し | 箱の中のブラウザは Project Lab の範囲 | `lab_*` |
| 本番のファイル・DB の閲覧 | 見えない | `ops_file_read`・`ops_db_read`（第 2 段・守る資料を除く） |

## 4. 道具の数

- 第 1 段（実装済み）: **11 本**（見る 7: status・health・logs・resources・history・git・backup_list／操作 4: restart・update・rollback・backup_create）＋既存の `diagnostics`。
- 第 2 段の前半（実装済み）: 読む 4（config・jobs・addons・runtimes）・操作 6（unit_stop・unit_start・addon_update・runtime_start・runtime_stop・job_cancel）= 計 **21 本**（読む 11・操作 10）。
- 第 2 段の残り・第 3 段: main のコミットを入れる・バックアップから戻す・Noesis の導入・Add-on の前の版へ戻す（既存の関所が無いため先に設計）・DB/ファイルを読む・GitHub の 3 本。
- 第 3 段: `ops_db_write` と、箱入れの完成（クラウドの CLI の箱の egress・箱の種類ごとの既定）後の見直し。
- 分類は 4 つ: 見る・操作・開発の支援・許可と記録（道具ではなく仕組み）。

## 5. 第 1 段で作ったもの

- `addons/ops_tools.py`: 11 本の道具・入力の検査・unit の許可（再起動 = 本体・Noesis・`cdapp-*` / ログ = 管理下の接頭辞）。
- `agent_mcp.py`: `ops_allowed`（箱の `ops`・`settings.manage`・担い手の除外）・一覧・呼び出し・監査（`ops.tool`）。
- `self_update.py`: `rollback_target`・`start_rollback`・`rollback`（独立の systemd ジョブ。`--rollback SHA`）。履歴に `kind: rollback`。
- `sandbox_gateway.py`: `--allow-ops`・`OPS_TOOLS`（`ops` の箱にだけ通す。一覧も絞る）。`sandbox.py`・`workspaces.py`: capability `ops`（`settings.manage` が要る・`tools` が前提）。
- スキル `controldeck-ops`（復旧の順番・してはいけないこと）。ルート `mcp-ops`。
- 試験 `backend/tests/test_ops_tools.py`（許可・断り・秘密・更新と戻しの失敗の復元・バックアップ・中継）。

## 5b. 第 2 段（前半）で作ったもの（2026-11-30）

- **箱の段階**: capability `ops_read`（読むだけ）を足した（`sandbox.CAPABILITIES`・`sandbox.ops_level`）。中継 `--ops-read-only`・`OPS_READ_TOOLS`・`/healthz` の `ops_write`、`agent_mcp.ops_level` / `ops_tool_allowed`（箱の段階で道具を絞る）。
- **画面**: 作業場の詳細に「本番の道具」の選択（付けない / 読むだけ / 読む + 操作。`WorkspaceOps.tsx`。`settings.manage` だけに出る最小の切り替え。見た目の仕上げは Claude が後で行う）。API は `PUT /opencode/workspaces/{name}/ops`（監査 `opencode.workspace.ops`）。変えると古い設定の中継を止め、次の利用で起こし直す。
- **道具**: 読む 4・薄い操作 6（上の表）。道具の入口は `ops_tools.run_async`（同期の道具は別スレッド・async の関所はイベントループの上）。薄い操作のために、画面の API の中身を関所の関数へ取り出した（`jobs/router.cancel_visible_job`・`features/router.start_update_job`）。画面の API も同じ関数を通る（経路を 2 つにしない）。
- **戻した版の保留**: 設定 `hold_on_rollback`（既定 入）。`self_update.start_rollback` が、戻すときの最新 Release を `auto_update` の保留（`data/updates/hold.json`）に記録し、自動更新はその Release を見送る。新しい Release が出る・利用者または道具の明示の更新（`self_update.start(automatic=False)`）で解ける。`ops_history` の `held`・`ops_config_read(section=auto_update)` で見える。診断 `戻した版の保留`（3 日以上で警告）。
- 試験 `backend/tests/test_ops_tools.py`（読むだけの箱・守る資料の照合・fail-closed・確認なしの断り・既存の関所の経由・保留）。

### 既知の限り（第 1 段・2026-11-30 更新）

- ~~画面から `ops` を付ける UI は未実装~~ → 第 2 段で最小の切り替えを足した（見た目は未仕上げ）。
- ~~ログの守る資料の照合は第 2 段~~ → 実装済み（上の表）。照合の索引は本文を保持しない hash なので、**言い換え・要約された本文は当たらない**（content_guard の限り）。
- ~~前の版へ戻すと自動更新が再び最新へ上げる~~ → 保留で止める（`hold_on_rollback`）。ただし GitHub へ届かず最新が分からないときは保留しない（警告のみ）。
- **クラウドの CLI（Claude・Codex）の箱への配線は未了**: 既定「読むだけ」は `cli_box.OPS_DEFAULT` と `start_relay(ops=...)` まで。実行ごとの中継の token は `opencode:sandbox-<箱>` の形ではないため、`agent_mcp.ops_level` がまだ通さない（いまクラウドの CLI の箱は ops を使えない）。通す設計（中継ごとの subject と箱の段階の対応）は箱入れの完成と合わせて行う。
- **Add-on の前の版へ戻す道具は無い**（既存の関所が無い。新しい経路を作らない）。
- 戻しは DB の移行を含む範囲を断る。その場合はバックアップからの復元（`ops_backup_restore`・第 2 段）か、ターミナルで人が行う。
- `ops_update` は self_update の既存の制約に従う（本番の checkout が clean な main のときだけ）。違うときは `ops_git` で原因を見て、利用者へ「ターミナルから」と伝える。

## 6. 第 2 段以降の順番の案

1. ~~箱への許可の画面と箱入れの既定~~（実装済み・5b。クラウドの CLI の配線だけ残り）。
2. ~~読む道具の残りと、ログの守る資料の照合~~（実装済み・5b）。
3. ~~unit の止める・起こす・Add-on の更新・ランタイムの起動停止・ジョブを止める~~（実装済み・5b。Add-on の戻しは関所の設計から）。
4. **main のコミットを入れる（`ops_ship_main`）・Noesis の導入・バックアップから戻す**（手順が重い。dry_run と確認つき）。
5. **GitHub の道具**（トークンは箱の外の中継）。
6. **DB を読む・書く**（守る資料の DB の除外を `knowledge/protection` の関所で判定。書くのは最後）。

各段で、ルートマップ・本ファイル・試験の目録を更新し、利用者が使う画面（作業場の機能の札）を揃える。
