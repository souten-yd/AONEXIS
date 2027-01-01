# 問題の台帳（根本的な問題・急ぎの問題・解決できない問題）

利用者の決まり（2026-11-28）。「根本的な問題、急いで直さないといけない問題、解決できない問題は、経緯と状況、対処方法を記録しておき、クロードが責任を持って直して」。決まりの本文は `AGENTS.md`「問題の台帳」。

- 1 件 1 節。見出しは `[状態] 題（種類）`。状態は **未対応**・**対応中**・**解決**・**解決できない（回避あり）**。種類は 根本・急ぎ・解決できない。
- 各節に「経緯（いつ・何で分かったか）」「状況（今どうなっているか・影響）」「対処（直した PR／回避／次の手）」「担当」を書く。
- 解決したら消さずに状態を「解決」にし、直した PR を書く（同じことが起きたときに辿れるように）。
- 秘密値・利用者の個人情報は書かない。

---

## [対応中] Mistral 5 Flash の高速化 第 2 段の中身が失われた（急ぎ・2027-01-02）
- 経緯　利用者が Mistral 5 Flash を起こすと、毎回 CMake の「ソースが無い」で止まった。v0.477（#1293）のパッチに、新しく足した 3 つのファイルが入っていなかった。
- 状況　v0.475 のパッチへ戻して起動は直した。第 2 段の速さ（記録では生成 16.5 → 約 23 tok/s、読み込み 253 → 約 330 tok/s）と、写しが失敗したときに KV の控えを捨てる直しは無い。`nc_ram_tier.hpp` と `nc_iq2xxs_avx512.cpp` の中身は、作業の置き場・会話の記録・git のどこにも残っていない。
- 対処（次の手）　第 2 段をやり直すときは、#1293 のパッチの `nc_engine.cu` を土台に、先読みの輪だけを移す（既定で使わない RAM の層と AVX-512 は入れない）。公開の前に、固定した版を取得する所から製品の `build()` で組み立てる。抜けは試験が見つける。
- 担当　Claude。

## [未対応] サーバーを 1 つの住所だけで待たせると、手元の口を呼ぶ機能が届かない（根本・2026-12-28）
- 経緯　実機の 2 台で「6 桁でつなぐ」を試したとき、Mac の側を Tailscale の住所 1 つだけで待たせたら、この機械の AI をほかの機械へ貸す所が失敗した。
- 状況　本体が自分の口を呼ぶ所（約 12 か所）は `127.0.0.1` と決めている。既定（`0.0.0.0`）と、今の 2 台の設定では起きない。`server.host` に `127.0.0.1` 以外の 1 つの住所を書いたときだけ起きる。
- 対処（次の手）　自分の口の住所を 1 つの関数へまとめ、待っている住所から決める。それまでは `server.host` を `0.0.0.0` か `127.0.0.1` にする（見せる範囲は、OS のファイアウォールか Tailscale の側で絞る）。
## [解決] 交代した後に、控えの向きを入れ替えられない・2 台とも表になる道がある（急ぎ・2026-12-31）
- 経緯　司令塔を推論 PC から Mac へ移すリハーサル（写しの 2 台）で見つけた。
- 状況　(1) 交代の後、前の司令塔を新しい表の控えにしようとすると 409 `has_standby` で断られ、「控えをやめる」も断られる。(2) 前の司令塔が控えになるとき番号（epoch）を合わせないので、そこで「いまのデータのまま表にする」と相手と同じ番号になり、2 台とも表のまま動く。(3) Project Lab は丸ごと入れ替わるので、片方だけにあるプロジェクトは、戻す・交代のときに退けられる（消えはしない）。本番の交代はまだしていないので、影響は出ていない。
- 追加で分かった道　(4) 2 台の管理者の名前が違うと、交代のときに司令塔への許可の持ち主が居なくなり、起きた司令塔は新しい表の役を聞けず、2 台とも表のままになる。
- 対処　(1) `approve` は、自分が表のときだけ断る。(2) `compare` は、控えになるとき番号も合わせる。「いまのデータのまま表にする」は、相手が控えなのを確かめ、確かめられなければ危険を読んだ印が要る。(3) プロジェクトは既定で写さず、写しに無ければ触らない。(4) 司令塔への許可は、同じ名前の管理者が居なければ、次の DB の管理者へ付ける。試験は test_standby_{roles,swap,copy,manifest}.py・settings-standby.spec.ts。直しを外すと落ちる事も確かめた。決まりは `design-standby.md`。
- 担当　Claude。

## [未対応] Python 3.11 では `asyncio.wait_for` が取り消しを飲み込むことがある（根本・2026-12-28）
- 経緯　PR #1274 の CI（3.11）が 40 分の上限まで終わらなかった。待っていた物がちょうど終わった瞬間に取り消すと、3.11 の `wait_for` は取り消しを捨てて結果を返す。繰り返しの中で待つ物は、そのまま回り続け、片付けが終わらない。3.12 以降では起きない。
- 状況　仕事の配り方・チームの受け取り・控えの役の待ちは `asyncio.timeout` に替えた（v0.467）。前からある `wait_for` は約 90 か所。利用者の 2 台は 3.12 なので、影響は出ていない。
- 対処（次の手）　取り消される繰り返しの中の `wait_for`（`resources/broker.py`・`models_mgmt/{resource_provider,swap_scheduler}.py`・`knowledge/atlas_queue.py`・`monitoring/router.py` など）から替える。新しく書くときは `asyncio.timeout` を使う。
- 担当　Claude。

## [解決できない（回避あり）] 差分だけを送る試験が、2 台へ配った回で 1 度だけ落ちた（2026-12-28）
- 経緯　`test_work_run.py::test_the_second_time_only_the_difference_is_sent` が、推論 PC の箱の中（同時に 16 個）で 1 度だけ落ちた。試しの後片付けで記録ごと消したので、どの確かめで落ちたかは分からない。
- 状況　同じ組み合わせの繰り返しで、Linux 436 回・Mac 278 回は落ちなかった。製品の動きの不具合は見つかっていない。
- 対処　次に落ちたら、記録（`data/work/runs/<回>/<仕事>/log.txt`）から直す。
- 担当　Claude。

## [未対応] main でも落ちる画面の試験が 35 件ある（根本・2026-12-24）
- 経緯　PR #1228 で画面の全試験を流し、落ちた spec を origin/main（v0.455）の作業ツリーでも並べて流した。同じ 35 件が main でも落ちた。PR の変更は原因ではない。
- 状況　製品の不具合か、試験が古いだけかは、下に書いた物のほかはまだ分けていない。
  - Models の画面（一覧に「まだモデルがありません」と出て、模擬したモデルが並ばない）: `maya-ablate` 8・`maya-ds4-vision` 3・`models-missing-weights` 2・`mlx-mac-catalog` 2・`models-runtime-common` 1・`sly-radiance`（165 行目）1
  - Project Lab と地図: `project-lab-workspaces`（59 行目）4・`route-map` 4
  - 端末: `terminal-ime`（395・558 行目）2
  - アシスタント: `assistant-plan` 2・`assistant-mobile` 1・`assistant-data-diagrams` 1
  - その他: `addon-update` 1・`home-smooth-motion` 1
  - ほかに、全体を並行して流したときだけ落ち、単独では合格したもの: `assistant-claude-layout`（211 行目）・`knowledge-ingest-quality`・`knowledge-library` 2・`project-lab`（34 行目）。`test-ledger` 2 は見本のデータが spec を指定したときだけ入る作りのため、全体では必ず落ちる。main だけで 1 回落ちたもの: `project-lab-workspaces`（166 行目）
- 2026-12-26 に直したもの: `knowledge-block-tools` 1（知らせが同時に 2 つ出る前提だった。画面は 1 つずつ出す作り）・`knowledge-library` の「本物の API」1（先に流れた試験の資料しだいで落ちた。公報だけを見る）・`commander`（590 行目）1（改名の後も「ControlDeck は…」の文を待っていた）・`project-lab`（34 行目）（先に流れた試験の残した空の企画があると、飛ばす条件に当たらなかった）・`assistant-dev-workspace-result`（77 行目）と `settings-inference-nodes`（89 行目）（押した直後に、要求が届くのを待たず記録を見ていた。10 回に 1〜5 回落ちる揺れ）。
- 対処（次の手）　件数の多い Models の 17 件から、画面と模擬のどちらが古いかを見る。画面の全試験を main でも定期に流し、結果を試験の台帳へ残す（いまは main の結果が無く、関門が新旧を判定できない）。
- 担当　Claude（試験の棚卸し）。

## [解決できない（回避あり）] 画面の試験の中で `/models/runtime-environment` が 1 回だけ 500 を返した（2026-12-26）
- 経緯　v0.460 の候補の画面の全試験で、`model-node-only`（320px）が 1 件落ちた。模擬の元になる本物の応答が 500 だった。
- 状況　原因は特定できていない。同じ試験の繰り返し 185 件・同じ並びの流し直し・この API への同時 400 回では、どれも再現しなかった。本番の 4 日分の記録にも、この API の 500 は無い。モデルの処理は v0.459 から変わっていない。検証用インスタンスの記録は後始末で消えるため、例外の中身が残らなかった。
- 対処　`./deck.sh e2e` が不合格で終わり、サーバーに例外があれば、`frontend/test-results/server-errors.log` へ残す。次に起きたら、その例外から直す。
- 担当　Claude。

## [解決] CI の backend の試験が、終わり近くで Python ごと落ちることがある（根本・2026-12-27）
- 経緯　12/26 に 2 回、12/27 に 1 回、`python -m pytest` が終了コード 139（segfault）で落ちた（run 51897616254・51922142728・52055692524）。試験の不合格ではない。
- 状況　3 回目で core の stack が残り、落ちた所は `faulthandler_thread` → `dump_frame` だった。`watchdog._loop_ticker` が毎秒かけ直す 20 秒の時限 dump を、loop が終わる時に外していなかった。試験では loop が何度も始まって終わるので、残った dump が 20 秒後の別の試験の最中に動き、GIL を取らずに実行中の frame を読んで落ちた。
- 対処　loop が終わる時に時限 dump を外す。試験 `test_the_c_level_dump_is_disarmed_when_the_loop_ends`（直す前は不合格）。loop が本当に 20 秒止まった時の書き出しは今までどおり残る。その時の書き出し自体が落ちる見込みは残っている。
- 続き（2027-01-01）　時限の書き出しは、落ちるだけでなく**読み終わらない**こともあった。全体試験の途中で CPU 100% のまま止まり、sample で見ると、書き出しの thread が動いている thread の frame を読み続け、次の拍（かけ直し）が GIL を握ったまま待っていた。本番でも本体ごと固まり得るので、時限の書き出しをやめた。代わりは下の「本体が GIL を握ったまま止まり」。
- 担当　Claude。

## [未対応] 時計の配布物の試験が、時刻の刻みをまたぐと落ちる（2026-12-24）
- 経緯　v0.456 の候補を Mac で検証したとき、`test_companion.py::test_paired_new_release_missing_other_board_keeps_shared_data[stopwatch]` が 409 で 1 回落ちた。流し直すと合格した。
- 状況　試験が作る zip に今の時刻が 2 秒刻みで入り、同じ中身でも刻みをまたぐと sha256 が変わる。製品の不具合ではない。
- 対処（次の手）　`ZipInfo` で時刻を固定する。
- 担当　Claude。

## [解決] ターミナルで復元が終わらない（共通・2026-12-22）
- 経緯　iPhone で接続後に Live と表示されたまま操作できず、配信用のビルドを WebKit で調べて requestMode の ReferenceError を再現した。Linux と Mac の旧版で該当する配信ファイルは同一だった。
- 状況　[上流の報告 #5800](https://github.com/xtermjs/xterm.js/issues/5800) と同じく、xterm 6.0.0 の ESM を Vite 5 で再圧縮するとモード照会の処理が止まる。加えて、接続先が出力履歴を作り直した際に古い番号が残る。
- 対処　同梱の CommonJS 版を利用し、全履歴の再取得時だけ出力番号を初期化。配信用の画面でモード照会・番号のリセットと入力を検査する。上流版へ切り替えるときも両方の試験を通す。
- 担当　ターミナル。PR #1212 で、履歴とカーソルの復元、再取得に失敗したときの購読解除も修正。

## [解決] シェルの初期化中に完了の印が入力として読み取られる（根本・2026-12-22）
- 経緯　Ubuntu の CI で判明。起動に時間のかかる設定を使って両 OS で再現した。
- 状況　実行用シェルが複数行の貼り付けを受け取れるようになる前に送ると、対話コマンドが次の行を読んでしまう。
- 対処　PR #1212 で新規の実行時に準備を確認し、確認できなければ送信せず後片付けを行う。
- 担当　ターミナル。

## [解決] Mac でコマンド停止後に完了の表示が出ない（根本・2026-12-22）
- 経緯　v0.448 で停止後の終了コード 130 を受け取れない。子プロセスの有無を Linux の方法だけで調べていた。
- 状況　Mac のシェルには割り込みが届いても、待機に戻ったことを確認できなかった。
- 対処　PR #1212 で OS の窓口に移し、Mac では psutil で生存と子プロセスを確認。状態が読めないときは完了の印を送らない。
- 担当　ターミナル・OS 対応。

## [解決] Apple Silicon の公開前確認が Linux ARM64 用の配布物を探す（根本・2026-12-22）
- 経緯　v0.448 でも Media・Sonic・Tale Forge の 3 件で再現。
- 状況　公開前の収録物の検査に検査機の CPU 種別を使っていた。現行の配布形式は Linux x86_64 用。
- 対処　PR #1212 で公開前確認の対象を配布仕様に合わせ、署名対象のマニフェストと署名ファイルの有無も確認。導入時は実行機との一致と署名の検証を引き続き要求する。
- 担当　更新・保守。

## [解決] 子に頼む仕組みが本番で効かず、時間だけ取っていた（根本・2026-12-20）
- 経緯: 利用者が ui-verifier の遅さを指摘。棚卸し（~/ControlDeck-評価/ の F-subagents、本番の OpenCode の DB の 11/29〜12/20）で、子 reviewer 52 件のうち完了 33・失敗 8・中断 7、完了のうち minor/info だけの 17 件が時間の 25%、Maya の時間の約 5〜6 割が子、ui-verifier は 9 件中失敗 6・中央値 39 分、Auto Advisor の自動判定は 472 回すべて UnsupportedModelError で助言 0 件、Adversarial Review・調査・簡易検証・開発担当はほぼ 0 件。
- 対処（feat/ui-check-tool）: ui-verifier を廃止し、機械で判定できる画面の検査は `control_deck.ui_check`（LLM なし・数秒）へ。Auto Advisor・Adversarial Review・調査/簡易検証/開発担当を廃止。reviewer は大きい・重要な変更だけ・同時 1 では子を起こさない。裏の子の待ち上限を 60 分へ。
- 残り: playwright-mcp のオプション項目と playwright_browsers の mcp の置き場（未使用）。本番の自動更新後に、設定ファイルに残る旧の値が読み捨てられることを実機で見る。
- 担当: Claude。

## [対応中] 親と裏の子がモデルのスロットを取り合い、毎回読み直した（根本・急ぎ・2026-12-20）
- 現象: AI アシスタント（OpenCode v2）で親が reviewer・ui-verifier を裏で 2 つ動かした。モデルは同時 1 の Maya（DeepSeek）。20 分で要求 11 回、会話が替わるたびにプレフィックスの再利用が 0 になり 3.5〜4.5 万トークンを毎回読み直した（1 回 70〜90 秒。maya-deepseek-1214-ud-iq1_s-hip.log の「prompt N tokens = 0 reused」は 477 件）。子は 99 分経っても終わらず「16 分動きなし」と出た。
- 原因（確かめた事実）: (1) OpenCode v2 の subagent は常に裏で動き、同時数を決める設定が無い（実行ファイルの定義で確認。`subagent_join` は別物）。(2) ControlDeck はモデルのスロット数を子の起動に使っていなかった（調査の並列だけが parallel_slots を使っていた）。(3) Maya の DeepSeek エンジンは会話を 1 つしか持たず、別の会話に取られると 0 から読み直す。`MAYA_DS4_SLOT_KEEP=1`（Maya 1.2.30 に実装済み・既定は切）で会話を取っておけるが、使っていなかった。(4) 子の「N 分動きなし」は順番待ちと見分けがつかなかった。
- 対処（fix/subagent-slot-contention）: `child_models.py`（子のモデルの選び方＝親と同じ・指定・自動、別の機械のモデルへ回す。秘密の会話は手元のモデルだけ）／権限プラグインが、同じモデルへ流す子をスロット数までに断る（`MAYA_DS4_SLOT_KEEP=1` は本番で RAM・ディスク・読み直しの時間を測るまで既定にしない。Opus の判断・測ってから入れる決まり）／順番待ちの子には「モデルの順番待ち（同時 N・他に M 件）」と機械名を出す／agent-notes に「子を起こしたら結果が届くまで要求を出さない」を追記。
- 確かめていないこと: 本番での通し（GPU を別の仕事が使っているため実測していない。SLOT_KEEP の効果の数字は Maya の文書の値で、本番は未測定）。親が子の待ち中に出す確認の要求は、助言（agent-notes）で減らす作りで、強制はしていない。SLOT_KEEP の実測（Bot1 の作業が終わって GPU が空いてから）。

## [解決] 子エージェントの「N 分動きがありません［止める］」が出たり消えたりした（2026-12-19）
- **症状**: 背景の Task（reviewer）の行で警告が点滅した（利用者のスマホ）。
- **原因**: last_active_at が、裏で動き出した時点で未設定・画面と保存側の重ね方が古い値で上書きできた、の 2 点。状態（running/completed）の行き来は backend では起きていなかった。本番のイベントの並びでの再現は未確認。
- **対処**: backend は起点を入れ・戻さない、画面は mergeTool で戻さない。ボタンは「会話ごと止める」。
- **残り**: 子だけを止める道（子セッションの interrupt を呼ぶ経路）は未実装。
- **担当**: Claude

## [解決] 更新・再起動のあと、動いていた AI アシスタントの回が止まったまま残った（急ぎ・2026-12-19）
- 症状: 更新の再起動の後、アシスタントの返答が「中断」または「生成中」のまま。続きを始める所が無かった。
- 原因: chat.completion の Job はメモリ上で再開の仕組み（jobs の resume=）が無い。OpenCode の回に手動の「続きから」があるだけ。
- 直し: workflows/chat_resume.py（起動後の自動再開・設定 GET/PUT /chat/auto-resume・副作用の途中は確認待ち・2 回まで）。docs/implementation-status.md 参照。
- 残り: 実機の更新を通した確認（本番の再起動で実際に再開するか）は未実施。

## [未対応] モデルの共有は認証なし（接続元の絞りだけ）・hash の初回計算が遅い（根本・2026-12-19）
- 経緯: 利用者の決定（2026-12-19）で、公開の重みだけを出す前提で認証を付けない。守りは allowed_peers・除外・パスの検査・リンクを辿らない作り。
- 状況: LAN・Tailscale に入れる機械は誰でも、公開中のフォルダを全部読める。Tailscale の ACL・家の LAN の信頼が前提。根に守る資料（特許・規格・鍵）を入れると漏れる（根の追加は / ・ホーム・~/.ssh・ControlDeck の data と config を断るだけで、中身は見ない）。refusal-directions は既定で非公開。
- 対処・次の手: 根には公開してよい重みだけを置く。必要になったら Bearer の鍵（ゲートウェイと同じ作り）を足す。sha256 は初回に ./deck.sh model-share hash（36GB で数分）。大きなファイルを読むと page cache が増えるが、unit の MemoryMax は回収できる分なので影響は小さい。
- 担当: Claude

## [対応中] 別の機械の 6 桁ペアリング: 実機と画面の確認が残っている（2026-12-19）
- 経緯: 利用者「登録を簡単に。6 桁の数字を入れるだけ」で、ControlDeck 側（探す・6 桁・指紋・登録・confirm・役割）を作った。代理側は別の担い手が同時に作っているので、偽の代理（自己署名 TLS）の試験だけで確かめた。
- 状況: 実機の代理との通し・実画面（E2E は書いたが未実行）・vite build（共有 node_modules に mermaid が無い）が未確認。cert_sha256 の短い形の大文字・コロン区切りは約束の文面（先頭 8 バイト・コロン区切り）からの推測で、代理の表示と合うかは実機で見る。
- 対処（次の手）: 代理が出来たら実機で 6 桁を通し、指紋の表示を見比べる。E2E を `./deck.sh e2e` で流す。
- 担当: Claude
## [解決] 空の GPU で Qwen4・Maya がどれも載らず、5 分ごとに 503 になった（急ぎ・2026-12-19）
- 経緯: 2026-12-19 13:54 から本番で「GPU resource admission failed: expired / waiting（held_by_other_owner）。見積り 31.8 GiB、GPU の総量 31.9 GiB」。rocm-smi は使用 57MB・0%。同じ Qwen4 は 10:43 には 176 秒で載っていた。
- 原因（確かめた）: (1) Strata・Maya などの大きなランタイムの要求には下限（minimum_bytes）が無く、下限 = 見積り。見積りは「総量 − 観測した使用量 − headroom」で頭打ちにするので、GPU が空のときに作った要求は総量そのもの（31.8GiB）になる。他のモデルが載っている間に作った要求は小さくなるので 10:43 は通った。(2) CPU だけの埋め込みモデル（embed-bge-m3・`--device none`・07:22 から常駐）の重みのファイル 1.08GiB が「GPU の予約」に数えられ、空きが 30.78GiB（< 31.8）しか無いと見えた。(3) 見積りの元が画面の判断（Strata 本体の判定）と別の決め打ち（28GiB）だった。
- 対処: `model_fit.py` に「ランタイムの判定 → 実測 → 目安」の順を 1 か所で持ち、受け入れと画面が同じ順を使う。CPU だけの llama.cpp モデルは GPU の見積り 0・予約 0。大きなランタイムにも下限（実測か 28GiB の小さい方）を付け、見積りが総量と同じでも一度は載せてみる。載っている間の GPU の使用量（1 モデルだけのとき）を実測として `data/llm-gpu-measured.json` に覚える。診断「GPU の受け入れ」（下限が総量を超える・GPU を使わないモデルの予約・残った lease）を追加。画面は Strata の verdict=disk を「ぎりぎり」にしていたのを、メモリの判定（mem_verdict）に直し、根拠・RAM と VRAM の別・新しい版ありを出す。試験 `test_model_fit_admission.py`。
- 次の手: 本番へ入ったら診断「GPU の受け入れ」を見る。貸し出し（lease）が返らずに残る道は、lease の期限 30 秒で自然に消えるので証拠は見つからなかった（検知だけ足した）。Maya が応答中で退かない場合の 5 分の待ちは別の話で、今回は未確認。
## [未対応] 2026-12-19 のルートマップの安全点検で見つけた弱い所（根本・2026-12-19）
- 経緯: 2026-12-19 の「ルートマップを最新化して、安全性を確認して」で、当日の変更（PR #1138〜#1148）と外への出口・鍵の効く所を読んだ。守るデータが外へ出る穴・権限の境界を破る穴は見つからなかった。下は弱い所（重大度は低〜中）。
- 直したもの（同じ PR）:
  - 口の並び順の試験 `test_route_order.py` が入れ子の router の中を開いておらず、Add-on の実行の口など約 100 の口が検査の外だった（907→1009 口）。中まで開くようにし、外れていないことの試験を足した。開いた後も取り違えは見つからなかった。
  - Haas-ja v1.5 の専用 venv の pip が、版は固定でもハッシュも wheel の限定も無く、sdist ならビルドの台本が動く状態だった。`--only-binary=:all:` にした（試験 `test_model_successors.py::test_dedicated_venv_without_hashes_installs_wheels_only`）。
- 残り（提案。設計の判断が要る）:
  1. （解決・2026-12-19）Haas-ja v1.5 の venv と sherpa-onnx の初回の venv を、依存も含む全部の版とハッシュの lock（`speech/venv_locks.py`。CPython 3.12・linux x86_64 の wheel・PyPI の JSON の sha256）で `pip install --require-hashes --only-binary=:all: --no-deps -r` にした。試験 `test_speech_venv_locks.py`。版を上げるときは `scripts/gen_venv_lock.py` で行を作り、固定の版と一緒に直す。
     - 残り（低）: (a) 更新で採った sherpa の版（asr-sherpa の上書き）は、更新のときは上流の表のハッシュで入れるが、あとで venv を作り直すと lock に無い版は wheel だけ・ハッシュ無しへ落ちる。(b) 同じ形の未対応: `speech/supertonic.py`（RUNTIME_PACKAGES の初回の PyPI 道はハッシュ無し。保管庫の `--no-index` 道が主）、`workflows/cpu_reranker.py`（RUNTIME_PACKAGES・GPU_RUNTIME_PACKAGES・変換用の BUILD_TORCH・BUILD_PACKAGES はハッシュ無し・--only-binary 無し）、`models_mgmt/maya_s.py`（tokenizers==0.23.3 を venv へ直 pip）、`speech/irodori.py`（uv==0.13.13 は --only-binary のみ・ハッシュ無し。本体は `uv sync --frozen` で uv.lock）、`features/registry.py`（kind=pip は版固定でない `pip install --upgrade`）。
  2. （低）`asr._fetch_files` と `haas15.ready()` は、置き場に同じ大きさのファイルがあれば SHA-256 を照合しない（途中で入れ替わったファイルを見逃す）。初回の導入の後は大きさだけで足りるが、導入の再開のときだけでもハッシュを照合する案。
  3. （低）預かり物（staged）の 1 Job 4 件・合計 512 MB の数え方が、鍵の外で数えてから書くので、同時の PUT で少し超えうる（中身の境界は破れない）。
  4. （低）生成の証明（Maya-S・Radiance・Sly-Radiance の `unit_provenance`）は、モデルのフォルダの直下のファイルだけを数え、下の階層（Maya の dspark/ など）は数えない。種類の名前 `host_unit_file_metadata_v1` のとおり中身のハッシュではなくメタデータ。
  5. （決定・2026-12-19 利用者「起こして良い。ゲートウェイに任せる」）Add-on が `model` で止まっているモデルを名指ししたら、今のとおり起こす。載せ替えの順番はゲートウェイの受け入れに任せる（対応しない）。
  6. （低）新しい世代の自動の入れ替えの照合の根は HF の API が返す LFS の oid（初めて見る物の信頼）。LFS でない小さなファイルは大きさだけ。評価（judge_asr）に通らなければ入らないので害は限られる。
- 担当: Claude

## [解決] Deep Research の調べ方（比べる・掘る・検証）が、実走で名指しの対象を落とし・浅く・誤りと誤報した（根本・2026-12-19）
- 経緯: 2026-12-19 の実走（本番 v0.409・書き手は OpenRouter の DeepSeek）。比べる: 問い「Qdrant・Milvus・Weaviate・pgvector など」の表が Qdrant・LanceDB・Marqo・Vald になった。掘る: 1 段・2 概念・出典が PR TIMES・日経・株探だけ。3 問とも冒頭が「検証で重大な誤りの疑い」。
- 原因: (1) 洗い出しは LLM が検索結果から選ぶだけで、問いの名指しを必ず入れる決まりが無く、埋まり具合が 2 枠未満の行は名指しでも「疎な行」として外した（統計も外した後の数だったので原因が見えなかった）。(2) 持ち主の公式ページと、洗い出しで拾った無関係の arXiv 論文・GitHub が同じ重み 4 で、原典の 2 枠を論文が使い切り、公式ページを読まずに空になった（Weaviate は arXiv だけ読んでいた）。保存済みの表の枠は空ではなく、外れた行の枠が空だった。(3) 掘る既定が 1 段（dr_dig_depth 既定 1）、検索が一般の Web に絞られず（ニュースが上位）、報道を避ける採点も無かった。評価の台本は engines を渡さず、chat_router と検索の道が違っていた。(4) 検証の LLM の返事枠が 700 で、思考を切れない DeepSeek は思考で枠を使い切り空の返事になり、やり直しも同じ枠で空。LLM なしの判定に落ちた主張が 2 割を超え、blocker `llm_fallback_many` だけで「重大な誤りの疑い」と書かれた（内容の誤りの blocker は 0 件）。
- 対処: 名指し（scope の named・問いに実在を機械で確認・括弧の並びの規則でも拾う）を必ず行に入れ、疎でも外さず、埋まらない枠と外した行に理由（note・「表から外した対象」）を残す。持ち主の場所を重み 5 にして先に読む（path つきは前方一致）。掘る既定を 2 段・6 概念、一般の Web に絞り、英語の学術用語の検索と報道の後回しを足した。照合の枠を 8000・やり直しで 2 倍にし、冒頭の文は内容の誤りの blocker があるときだけ「重大な誤り」と書く。試験 `test_research_realrun_fixes.py`。
- 次の手: 本番の設定 dr_dig_depth・dr_dig_concepts に利用者が保存した値があれば既定より優先される。画面は不明の枠の note をまだ表示していない。
- 担当: Claude

## [解決] Add-on が持つデータ（参照音声）を委譲先へ渡す道が無い（急ぎ・2026-12-19）
- 経緯: TaleForge の CV スタジオで参照音声から声を作るには、SonicForge の `sonic.voice.create`（clone）へ `reference_grant` を渡す必要がある。TaleForge は自分の録音を持つだけで、Host の grant を作る口が無かった（TaleForge 側 TF-I10）。
- 対処: `PUT /addon-runtime/{caller}/jobs/{job_id}/staged`。Job の鍵を持つ本人が預け、Job に閉じた read grant を受け取る。委譲の `grant_ids` で相手向けの写しにし、入力の元の id を写しの id へ置き換える。Job の終わり・30 分・起動時に掃除。詳細は implementation-status「Job に閉じた小さな入力を預ける口」。
- 次の手: 実 Host で TaleForge→SonicForge の通し（TaleForge が PUT・`grant_ids` と `reference_grant` に同じ id を渡す）。
- 担当: Claude

## [解決] Strata の既定モデル（Qwen4 など）で local_only＋provenance が必ず 502 になる（急ぎ・2026-12-19）
- 経緯: TaleForge が local_only かつ provenance 必須で ai.inference を呼ぶと、既定の LLM（qwen4-strata-balanced）で必ず 502（利用者には「LLM が応答しません」）。
- 原因: `strata_provenance.configured` が `family != 'qwen'` を断る（Qwen4・Inkling・Unsloth など旧 qwen 以外は全て）。かつ `ai.py` が admission・ensure_ready より前に configured を呼ぶため、止まったモデルが起こされなかった。
- 対処: 対象のファイルとエンジンを、系列の決め打ちをやめて Strata の起動の記録（launch/cd-<alias>.json）と engine-component.json（components/engine と shapes/<shape>/engine）から解決。capture は起動の記録が宣言した各パスと実行中の argv の一致、記録に無いパスを開いていないこと、ループバックの LISTEN、unit の cgroup を確かめる。起動の記録がまだ無い・古いときは、ensure_ready の後で構成を取り直す。診断「生成の証明（Strata）」を追加。
- 次の手: 初回起動前のモデルでは、一度起動するまで記録が無い（起動後に取れる。診断は警告にしない）。
- 担当: Claude

## [対応中] 本体が GIL を握ったまま止まり、stack を残さず watchdog に ABRT される（根本・2026-12-19）
- 経緯: 2026-12-18 23:27:33 と 23:38:24 に `control-deck-web` が `Watchdog timeout (limit 30s)` で ABRT。終了処理中ではなく稼働中。
- 分かったこと: 23:27 は 12 秒で動くはずの Python の見張り（`_stall_watcher`）が 24.3 秒後にやっと記録し、stack は出なかった。23:38 は見張りの記録も出ていない。見張りの thread が GIL を取れなかった＝主 thread が C の処理の中で GIL を握ったまま止まっていた、と見る。どちらも直前に USB（cdc_acm）の抜き差しがあったが、抜き差しは他にも 10 回あって落ちていないので原因とは決めない。
- 手当て（診断。2027-01-01 に入れ替え）: 本体の起動の最初に `faulthandler.enable` を呼ぶ（`watchdog.dump_on_abort`）。systemd の `WatchdogSec`（30 秒）と番人は SIGABRT を送るので、その signal を受けた所で、GIL が取れなくても全 thread の stack が journal に残る。これまでは enable していなかったので、ABRT されても何も出なかった。前の手当て（20 秒の時限の書き出しを毎拍かけ直す）は、書き出しが終わらずに本体を固めることがあると分かったので外した。別のプロセスから採る形は、これで足りるので足していない。
- 確かめ: 本体と同じ入口で起こしたプロセスを、GIL を握ったまま止めて SIGABRT を送り、塞いだ関数の名前が出ること（`test_a_process_stuck_with_the_gil_leaves_its_stack_when_it_is_aborted`。Mac で実測）。本物の systemd の下では未確認。Mac には落とす側が居ない（launchd は見張らない）ので、固まったら人が `kill -ABRT <番号>` を送ると同じ記録がログに残る。
- 次: 次の停止で journal の `Fatal Python error: Aborted` の後の stack を読み、塞いでいる処理を直す。
- 関連（同じ夜の観察）: Deep Research の比べる表の段の LLM 呼び出しに時間の上限がなかった → 下の「[解決] Deep Research の LLM 呼び出しに時間の上限がなかった」で解決。

## [解決] Deep Research の LLM 呼び出しに時間の上限がなかった（2026-12-18）
- 経緯: 比べる表の段（research_compare）などの LLM 呼び出し（research_llm.call_json）に時間の上限が無く、ControlDeck の中継が止まると長く待った。
- 対処: call_json の 1 回ごとに `asyncio.wait_for`（既定 `LLM_CALL_TIMEOUT` 600 秒。思考つきで最大 24,000 トークン＝手元の Qwen4 で約 340 秒かかるので、正常な長い返事を切らない値）。超えたら、その 1 回を失敗として既存の再試行（最大 3 回）・打ち切り（None）に乗せ、理由を errors に残す。調査全体は止まらず、表の欄が「不明」になるだけ。compare・dig・brainstorm・concepts の全段に効く。試験は応答しない偽の LLM。
- 担当: Claude

## [未対応] main でも落ちる既存の試験の失敗 6 件（急ぎ・2026-12-18）
- **経緯**: 2026-12-18、委譲の口（feat/addon-delegation）の関門で、main と同じ失敗が 6 件あることを `tests run --base` で確かめた。どれも 12/16 以降の main に入った変更か環境による。
- **状況**: `test_samplebook_chat::test_regression_batch_sample_executes_and_asserts_typed_output`（KeyError: 'batches'・隔離が期限切れ → 2026-12-25 まで延長）、`test_table_reading_fast` 3 件（Sly-Radiance のモデル登録の検査で model.safetensors を通さない）、`test_companion_usb` 1 件（IndexError）、`test_test_catalog`（`test_model_intake.py` に docstring が無い）。関門の新旧の判定では既存として扱われるが、毎回の関門の読み違いの元になる。
- **次の手**: 1 件ずつ原因を調べて直す（担い手に回す）。直したら `tests fixed`。
- **担当**: Claude

## [未対応] intake.admit が判定シート（policy_sheet.decide）を呼ばず、規格以外の本文の保存の可否だけ呼んでいる（根本・2026-12-11）
- **経緯**: 技術の体系（docs/PLAN-knowledge-atlas.md）の棚卸し（§1.2）で分かった。種類 `public_domain` を判定シートへ足す際、AGENTS.md の「判定は判定シート 1 枚」と入口の実装がずれていることを確かめた。
- **状況**: `intake.admit` は区分（`_decide_sensitivity`）・守る資料か（`protected_for`）・AI 利用を自前の規則（`KIND_RULES`・`KIND_AI_USE_DEFAULT`）で決め、`meta.policy`（v1）に書く。判定シートの `decide`（v2）は呼ばない。後の段は `policy_sheet.read` が v1 を「古い」と見て legacy に読み替える。2 か所の表（`KIND_RULES` と `policy_sheet.KINDS`・`CLASSIFY`）は `test_policy_sheet` の全組み合わせの一致の試験で同じ結果であることだけを守っている。
- **今回の対処（波 1）**: 新しい種類 `public_domain` を両方の表へ足し、一致の試験を通した。規格以外の本文の保存の可否（`store_fulltext`）だけは `admit` が `policy_sheet.decide` の事実（種類・書誌だけか）から決める道を足した。置き換えそのもの（区分・AI 利用・meta.policy v2 の書き込みを `decide` に一本化する）は未着手。
- **次の手**: `admit` が `Facts` を作って `decide` を呼び、`Decision.to_policy()` を `meta.policy` に書く。`KIND_RULES`・`protected_for` を消し、`test_policy_sheet` の「今の intake との一致」は不要になる代わりに表の行ごとの試験にする。既存の文書の meta.policy（v1）の読み替え（移行）も要る。
- **担当**: Claude

## [対応済み] SonicForge 0.7.0: 音楽の int8 の道が optimum 欠けで必ず落ちる（根本・2026-12-07）
- **経緯**: ChaosHead の音の班が SonicForge（127.0.0.1:9140）を直に呼んで music.generate を試した（GPU は Radiance が約 30.7GB を使用中）。job は `worker_failed`「No module named 'optimum'」で失敗した。
- **原因**: `worker_packs/acestep/worker.py` は、枠（broker の許可、または実測の空き）が `FULL_RESIDENCY_BYTES`（20GiB）に届かないと int8 と offload の道へ落ちる。この道は `from optimum.quanto import ...`（80 行・113 行）を使う。一方、music-rocm の venv（`data/feature-data/sonic-forge/runtime-state/music-rocm`）には optimum-quanto が入っていない。requirements に無いのに、health は music を ok と報告する。
- **状況**: GPU に空きが無いときの「遅くても作れる道」が実際には無い。broker が全部を貸せたときだけ作れる。同じ条件の TTS は HIP OOM で落ちる（これは別の現象）。
- **対処（次の手）**: music の requirements に optimum-quanto を足して runtime を作り直す。または、int8 の道に入る前に import を確かめ、無ければ理由つきで断る。試験は「int8 の道を選んだとき import が通ること」。直す時期は司令塔が決める。
- **担当**: Claude（記録: ChaosHead 音の班）
- **対応（2026-12-08）**: 修正は SonicForge #69（1667fed・0.8.0〜）。本番は 0.9.0 の小声の不具合のため 0.7 系なので、同じ修正を 0.7.2 へ移して Release し、本番へ入れた。music の runtime を整え直し、optimum-quanto 0.2.7 が torch 2.10.0+rocm7.2.1 で import できることを確かめた。worker は欠けていれば理由つきで断り、setup の smoke import が整備の時点で気づく。GPU が埋まった状態で int8 の道から実際に曲を作る確認は未実施。

## [対応済み] Nexarch: 役割の割り当てが能力を見ず、画像生成が blocked になる（2026-12-05）
- **経緯**: 時計の相棒の絵を Codex の画像生成で作るチームを 4 回走らせた。書ける implement は全部 OpenCode・Codex は読むだけの review だけ。1〜3 回目は review の Codex が絵を作ったが書ける箱から見えず blocked、4 回目は「implement は全部 OpenCode で委譲できない」と blocked（司令塔が手で roles を直して再開）。
- **原因**: 担い手の選びが段（役）だけで、仕事が要る能力を持たなかった。既定の implement に Codex が無かった。
- **対処**: 仕事の `needs` と CLI の能力の表（`team_roles.CAPABILITIES`）で担い手を選ぶ。書ける他の役へ移す／無ければ理由つきで断る。既定の implement の secondary に Codex（`only_if_needed`）。リーダーの説明に needs と「同じ担い手が保存・コミットまで」。箱の成果物の保管は別の修正（#990 系）。
- **追加（同日）**: 役割を柔軟に変える道（司令塔の依頼の roles・リーダーの update_roles・司令塔の nexarch_team_roles）。読むだけの役は書ける役にせず新設で扱う。
- **試験**: `backend/tests/test_commander_team_capabilities.py`・`test_commander_team_roles_flex.py`。
- **担当**: Claude
## [対応済み] 司令塔の依頼から参考の資料を担い手へ渡す道が無い（2026-12-05）
- **起きたこと**: 時計の相棒の絵を Codex に作らせたとき、利用者の参考の絵（Git の対象外）を担い手の worktree へ渡せず、担い手が「参照の PNG がありません」と質問で止まった。司令塔が手で各 worktree に置いた。
- **原因**: `create_and_start` の `input_paths` は画面の道（作業場所の .nexarch/inputs＝worktree に置く）で、司令塔の依頼（agent_mcp の `_run_nexarch`）からは渡せなかった。Git の外の私物を全員へ見せる保管も無かった。
- **対処**: 依頼に `inputs`・`local_only`。チームの保管 `team-inputs` へ写し、箱へ `/team-inputs` で読むだけに見せる。許す場所・鍵の拒否・上限・守る資料は local_only のチームだけ。
- **試験**: `backend/tests/test_nexarch_inputs_20261205.py`。

## [対応済み] 箱の成果物が review・リーダーの箱で消える・担い手どうしに受け渡す道が無い（2026-12-05）
- **起きたこと**: チーム t3167d30d で絵を作ったのは review（読むだけ）の Codex とリーダーの確かめの箱で、#990 の保管の対象外のため絵が箱の片付けで消え、書く役（implement）にも渡せなかった。利用者は「Project Lab から見える場所で作業するから残るはず」と考えていたが、Codex の画像生成は既定で箱の HOME（`$CODEX_HOME/generated_images`）へ保存し、作業場所には書かない。
- **原因**: `team_runner.build_launch` が `tools_mcp and not readonly` のときだけ `run.keep_to` を渡していた（readonly と mcp のリーダーが対象外）。保管を後の担い手へ見せる道も無かった。
- **対処**: `outputs_for` で全部のチームの箱に保管の道を渡す・保管を `/team-outputs` へ読み取り専用で見せる・担い手とリーダーへの指示に書く・結果と blocked の summary に一覧・Project Lab のチームの画面に一覧と取り出し。
- **試験**: `backend/tests/test_nexarch_outputs_handoff_20261205.py`。

---

## [対応済み] Nexarch の実使用で見つけた 3 件: worktree の道がチームで混ざる・箱の成果物が消える・司令塔の鍵が CSRF で 403（2026-12-05）
- **起きたこと**: 別リポジトリ（ControlDeckWatchCompanion）を作業場所にして司令塔が 2 チームを続けて動かした。①1 つ目（t30a112a8）が終わった後も `.nexarch-wt/team`・`.nexarch-wt/5` が残り、2 つ目（tb688d817）が同じ道を使って前のブランチを指し、担い手への委任が invalid reference で失敗、blocked で止まった。②2 つ目の担い手（Codex）が箱の home（`data/sandboxes/.cli/<id>/home/.codex/generated_images/`）に作った画像と ZIP が、箱の片付けで全部消えた（`landed: false`）。③司令塔の鍵（Bearer）で `/api/v1/addons/agent-mcp/call` を呼ぶと `X-Requested-With` が無く CSRF で 403。
- **原因**: ①`team_git` の worktree の道が `.nexarch-wt/team`・`.nexarch-wt/<n>` でチームに依らず、`is_dir()` だけで使い回していた（別のブランチを指していても使う）。完了したチームの worktree を片付ける所も無く、`cleanup` はチームを消すときだけで、しかも `.nexarch-wt/` の全部（他のチームのものも）を消していた。②`cli_box.Run.cleanup` が実行のたびに箱の dir を丸ごと消し、成果物の保管が無かった。③`main.py` の CSRF の除外が hooks・llm・addon-runtime・companion/device だけで、Bearer だけの agent-mcp が入っていなかった。
- **対処**: ①道を `.nexarch-wt/<チーム id>/{team,<n>}` に。別の場所でそのブランチを出している実在の worktree（旧い道で動いているチーム）はそのまま使い、同じ道が別のブランチを指していたらその worktree だけ作り直す。完了（done・「完了にする」）で `team_git.release`（自分の worktree だけ消す・ブランチは結果として残す）。blocked・stopped・failed は続きがあり得るので消さない。`cleanup` も自分のチームのブランチだけに。②箱を消す直前に `Run.rescue_outputs` が `~/.codex/generated_images` をチームの保管 `data/ai-commander/team-outputs/<チーム id>/task<N>-<run>/` へ写す（担い手の実行・シンボリックリンクは写さない・512MB/500 件の上限・ログインは写さない）。結果に `outputs_dir` を載せ、チームを消すとき保管も消す。箱は実行ごとに使い捨てなので「blocked の間は箱を消さない」にはせず、保管へ写してから消す形にした（箱に鍵・ログインの写しが入るので残さない）。③`/api/v1/addons/agent-mcp/` で Authorization が Bearer かつ Cookie が無いときだけ CSRF の対象外（Cookie が付く・他の口・Bearer 無しは従来どおり 403）。
- **試験**: `backend/tests/test_nexarch_dogfood_20261205.py`。
- **担当**: Claude

## [対応中] 全体実行でだけ揺れる試験の束 その 2（2026-12-05）
- **経緯**: #967 の続き。台帳に残る揺れを根本原因ごとに束ねた。
- **束 A（早期に直っていた・閉じた）**: #35・#36・#37（`test_web_crawl`）は `asyncio.sleep` 全体を差し替えて裏の処理の待ち（30 秒など）まで数えていたのが原因。#860 の `crawl_http._sleep` の継ぎ目と `jobs.is_shutting_down` の固定で直っていた。#3・#33・#38・#39・#42・#44・#47・#48・#52・#34 は作業中ブランチの一時の失敗で、main の単独と全体実行で合格。#27・#31（e2e）は main で 7 件全合格。
- **束 B（試験の順序・合図の取り違え）**: #4 は `test_terminal_acquire_async_opens_connection_off_loop` が同じ鍵へ世代 1・2 を同時に出し、先に付く方を OS の眠りの順に任せていた（世代 2 が先だと世代 1 の attach が `stale connection generation`）。1 本目の open が済むまで 2 本目を返さない合図（Event）で終わる順を固定。#7 は `test_durable_delay_...` が `recover_paused_workflows_once()` の戻り値 == 1 を見ていたが、セッションの回復の周期が先に拾う・前の試験の再開待ちを一緒に拾うと 0 や 2 になる。数えずに「この実行が再開され承認待ちへ進む」ことだけを見る。
- **束 C（待ちの固定・共有の状態）**: #50 `systemd-run` の scope が立つまでの固定 1.5 秒待ち → 立つまで最大 20 秒ポーリング。#40 `watch.tick` の「通知は 1 日 1 回」の印（`patent_meta.notices_day`）と使い回された案件番号の送信済み記録が前の試験の残りで、最初の tick が 0 件 → 試験の前に空ける。#45 `monkeypatch.setattr(maya_s.subprocess, "run", ...)` が標準の subprocess を全スレッドで差し替え、裏のスレッドの subprocess.run まで偽物になる → 差し替えを試験のスレッドだけに効かせる代理（`_ThreadScopedSubprocess`）。
- **束 D（製品）**: #51 `workflows/state.py` の `operate` は同じキーへの CAS で 7 回・約 140ms で諦め、全体実行の負荷で運の悪い 1 本が「競合しました」で落ちた → 30 回・乱数つきの待ちへ。
- **#56・#7・#5（原因を特定）**: 診断（`engine.recovery_state` を event loop ごとに記録）つきの全体実行で、セッションの `pause_recovery_loop` が `fake_sleep`（`tests/test_news_rag_llm.py:499`）の CancelledError で死んでいたと特定した。`test_news_rag_llm` の 2 つの試験が `monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)` で asyncio モジュールそのものをプロセス全体で差し替え、試験の間にセッションの常駐の周期の `asyncio.sleep(1)` が fake_sleep（0 以外なら CancelledError）に当たって周期が静かに終わった。以後の全体実行では delay・承認の期限を誰も拾わず、`test_pc_state_recovery_sample_persists_progress` が WAITING のまま落ち、その取り残しを #7 の `test_durable_delay_...` が拾って件数が 2 になった（#5 の outputs 欠けも同じ連鎖の疑い）。直し: 差し替えを対象モジュールの `asyncio` 名だけ（sleep だけ違う代理）に閉じる `_patch_module_sleep`。製品側は、内側の取り消しで周期が死なないよう `pause_recovery_loop` が `task.cancelling()` で区別するようにし、生死の記録を残す。同じ型（asyncio.sleep の全体差し替え）の `test_opencode_chat_server` は他の待ちを素通しするので残した。#9 は 409 の理由（detail）を assert の文に残す。
- **未再現（そのまま・閉じていない）**: #43（`test_swap_scheduler` の「載っていないのに実行」。CPU を 8 本回しても出ない。12/03 以降スケジューラは変更なし）・#46（試験名が今は存在しない。未ログインの試験が認証を通ってファイルを探した形で、認証の大域の状態の残りを疑う）・#49（`test_opencode_recovery` の `recovery._command` の AsyncMock が背景の復旧の task から呼ばれ unpack で落ちた形）。
- **担当**: Claude。

## [対応中] 全体実行でだけ揺れる試験の束（2026-12-05）
- **経緯**: 試験の台帳 #56〜#59 が全体実行（`./deck.sh test`）でだけ落ちた（単独は合格）。
- **束 1（固定の一時ファイル名）= #57 解決**: `app/knowledge/storage.py` の `save`・`_write_raw` が固定の `knowledge-storage.tmp` へ書いて rename しており、`store_root(LOCAL)` → `init_target` が複数のスレッドから同時に走ると一方の rename が FileNotFoundError になった。呼び出しごとに別名の一時ファイル＋書き込みの直列化（`_atomic_write`）へ直した。製品の不具合。試験: `test_concurrent_config_writes_do_not_collide_on_tmp_name`。
- **束 2（大域の状態の持ち越し）= #58・#59 解決**: `test_multi_noesis`・`test_news_hub_link`・`test_news_noesis_view` などが `data_dir/news/hub.json` に Noesis のつなぎ先を 2 件のまま残し（全体実行で `links=2` を実測）、後の `test_noesis_tools` の `hub_route.read` が「2 台」と見て、遅いとき 2 台目へも投げ（hedge）て偽ハブの呼び出しが 1 回多くなった。`conftest.py` の autouse fixture `_isolate_noesis_links` で hub.json と `hub_route` の統計を試験ごとに元へ戻す。試験側の問題。
- **束 3（待ちの短さ）= #56 対策済み・原因は未確定**: `control.delay` の再開は `pause_recovery_loop`（1 秒周期）に頼り、試験の待ちは約 5 秒だった。30 秒（時間で数える）へ延ばした。ただし 30 秒でも WAITING のまま落ちた全体実行が 1 回あり（同時に `test_workflow_pauses` の durable delay も、取り残された実行を拾って `2 == 1` で落ちた）、回復の周期が止まっていたと見る（`_running` に古い実行が残る、または `asyncio.to_thread` の既定のスレッドが埋まっている疑い。未証明）。再現できていない（5 回中 1 回）。次に出たら、待ちの超過時にスレッドの dump を取って特定する。
- **担当**: Claude。

## [対応中] クラウド行きの守り（content_guard）が公開の文の決まり文句・数字の並びで止める（誤検知・根本）（2026-12-05）
- **経緯**: DeepResearch の物差しの基準値（15 問・出典はすべて Web の公開資料）を OpenRouter の審判で採点したら、7 問（パワー半導体・LLC・EMC・SSCG・シールド材・チップレット・ローカル LLM の推論サーバー）が 403 で止まり 0 点になった。手元で同じ判定をかけると、本 1 冊（ai_use=local_only）と規格 4 件の指紋と一致していた。レポート側の一致箇所は「IEEE Transactions on Power Electronics」「junction field-effect transistor」・Y コンデンサの一般的な説明・表の数字の並び（2021〜2033）など、公開の文の決まり文句。
- **状況**: 守りは fail-closed のとおり正しく働いている（漏れではない）。ただ、公開の資料から作ったレポート・調査を外の AI へ送れない場面がある（物差しの採点・公開の話題の DeepResearch の外部モデルでの仕上げなど）。`build_index` の public（公開の文書の指紋を除く）は手元の Knowledge の公開文書だけで、Web の決まり文句・数字の並びは除けていない。
- **対処の案**（守りの変更なので Opus が設計し、誤検知と取りこぼしの両方を `tests/test_content_guard_eval.py` で測ってから入れる）: ① 窓の大半が数字・記号の指紋を持たない ② 英語の一般的な言い回し（論文誌の名前・用語の定義）を公開の指紋として足す（例: 手元の公開の論文・Web の抜粋の指紋） ③ K（かたまりの数）を窓の言語・字種で変える。どれも「守る資料の写しを確実に止める」を下げないこと。
- **回避**: 物差しの採点は手元の審判（maya-glm-m）で行う。
- **対処（2026-12-05・fix/content-guard-fp）**: ① 窓（16 字）の中の長い数字の並び（8 桁以上）が**規則的**（等差・連番・年の並び・同じ数字の繰り返し。桁が増えてもよい）なら指紋にしない（`REGULAR_DIGITS`・窓の中身だけで決まるので写しが同じ窓を共有する保証は変わらない。不規則な値の窓は持つ） ② 同梱の公開の言い回し（`content_guard_public.py`: IEEE 系の論文誌名・主な学会誌・頻出の技術用語。外部取得なし）の全ての窓＋参考文献の前後の定型（", vol" など）を、`build_index` が差し引く。③（K を字種で変える案）は採らない: かたまりの条件を緩めると取りこぼしに直結し、①②で測定上は足りた。測定は `tests/test_content_guard_eval.py`（作り物の守る資料 5 件・公開の問い合わせ 20 件ずつ。`pytest -s` で表）:

| シナリオ | 直す前 | 規則的な数字の除外のみ | 言い回しのみ | 直した後 |
|---|---|---|---|---|
| 取りこぼし側（止めた件数/試した件数・多いほど良い） | | | | |
| 写し 300 字・100 字・書式違い・語替えの言い換え・参考文献入り・ラベル付き数値表・数値と単位の行 | 全て全件 | 全て全件 | 全て全件 | 全て全件 |
| 数字だけの表の写し（前後の語を含まない） | 5/5 | 5/5 | 5/5 | 5/5 |
| 誤検知側（誤って止めた件数/20・少ないほど良い） | | | | |
| 論文誌（同梱の一覧にある） | 20 | 20 | 0 | 0 |
| 論文誌（一覧に無い） | 20 | 20 | 20 | 20 |
| 用語の定義 | 20 | 20 | 0 | 0 |
| 年の並び・数字の表 | 20 | 0 | 20 | 0 |
| 表の見出し・数字の並び／無関係な文章 | 0 | 0 | 0 | 0 |
| 全部入り | 20 | 20 | 20 | 2 |

  - **取りこぼしは増えない**: 数字だけの表（不規則な値）の写しも止まる。止まらなくなるのは、規則的な数字の並び（年・連番）だけの塊の写しで、これは公開の文と区別できない。
  - **残る誤検知**: 同梱の一覧に無い論文誌・用語（上表「一覧に無い」）は止まる。一覧は `content_guard_public.py` の定数に足して育てる。「全部入り」の残り 2/20 は、参考文献の「論文誌名 + vol. 番号」が作り物の守る資料の番号と偶然同じになり、同じ文書の窓が 3 個かたまったもの（言い回しの端の窓は番号に依存するため）。公開の文書（Knowledge の公開分）の指紋の差し引きは従来どおり。
- **担当**: Claude。

## [対応中] OpenCode の pod へ台本つきで渡したスキルは、外への通信の許可リストが効かない（2026-12-02）
- **経緯**: スキル段 7（#847）で、箱の Claude・Codex はスキルを渡した実行ごとに専用の proxy（許可した宛先だけ）を通すようにした。OpenCode（AI アシスタント・作業場）の pod は pasta `-T <中継>` の構えで、**インターネットへ直接出られる**（2026-12-02 に同じ設定の使い捨て pod から 1.1.1.1:443 へつながることを確かめた）。これは意図した構え（HANDOFF-opencode-dev-environment の方式の比較: Zen・Go の API へ直接つなぐため。守る資料・秘密は pod に見せない）。
- **状況**: OpenCode へ**台本つき**で渡したスキルは、許可していない宛先へも出られ、断った宛先の検知も効かない。守る資料・秘密は pod に無いので漏れる物は限られる。要確認のスキルは既定で台本を渡さない（台本なしなら害は小さい）。
- **対処の案**: ① OpenCode へは、合格のスキルでも台本を渡さない既定にする（利用者が明示したときだけ） ② OpenCode の pod も egress_proxy を通す構えへ（Zen・Go の宛先を許可リストに入れる。会話の遅れと設定の手間を測ってから） ③ このまま（守る資料・秘密が無いので受け入れる）。利用者に選んでもらう。
- **対処（2026-12-02・feat/opencode-skill-scripts）**:
  - ① 済み: OpenCode へは、許可の「台本も渡す」が入でも、スキルごとの `grants.opencode_scripts` を利用者が明示したものにだけ台本を渡す（既定・既存の記録は台本なし。箱の Claude・Codex は今どおり）。画面（Settings → スキルの渡す範囲）に「OpenCode にも台本を渡す」。
  - ② 実機評価と影の実装: pasta `-T <中継>,-o 127.0.0.1` で pod の外向き（TCP・UDP・LAN）が塞がり、-T と -p は生きる。関所経由の遅れは見えない。AI アシスタントの OpenCode の pod は設定 `pod_egress_gate`（既定は切）で、外向きを関所（egress_proxy の opencode の許可リスト）だけにできる。評価は `~/ControlDeck-評価/2026-12-02-OpenCodeの箱を関所に通す評価.md`。
  - ③ 本物の OpenCode v2.4.3 と Zen 無料枠の実機確認（2026-12-02・評価の追記）: 関所経由の会話 4 回・直 2 回すべて成功。開始〜応答は直 2.6〜3.5 秒・関所 3.1〜5.4 秒でモデルの揺れの範囲。関所は opencode.ai 以外（models.opencode.ai・models.dev・npm・git・任意サイト・IP 直指定）を断り記録する。直し: gate のとき `OPENCODE_DISABLE_MODELS_FETCH=1`（モデル一覧の取得が毎回 3 回断られていた）。未確認: bun が NO_PROXY で中継へ直に行くか（curl は確認済み・本体につないだ実会話は未）、開発の作業場の pod（未対応）。
  - 残り（利用者の判断）: 本物の OpenCode と Zen の会話・webfetch を使う作業で止まる物を使い捨ての環境で確かめてから `pod_egress_gate` を入にする。開発の作業場（`sandbox.ensure_pod`）の pod は未対応。
- **担当**: Claude。

## [対応済み] 複数の Noesis の役割が読めない（つなぎの鍵 scope=link は /replication/status を 403）（根本）（2026-12-01）
- **経緯**: 複数の Noesis への対応（feat/multi-noesis）の実機の確認で、本番のつなぎの鍵で `/replication/status` を呼ぶと 403（Noesis の `peer_user` は scope=peer だけを通す）。`/health` は版と platform を返すが役割・世代・cluster_id は返さない。
- **状況**: ControlDeck は役割が読めないつなぎ先を「単独（従来どおり 1 台の正本）」として扱うので、1 台の運用は壊れない。2 台（正本と写し）の使い分け・昇格の追従は、役割が読めるまで働かない。
- **対処**: 次の手は Noesis 側で、scope=link の鍵にも `GET /replication/status`（読むだけ・中身なし）を許す（または `/health` に role・epoch・cluster_id・latest を足す）。入ったら ControlDeck は変更なしで働く（`news/hub_route.probe`）。
- **担当**: Claude（Noesis のリポジトリ）。
- **結果（2026-12-02）**: Noesis 0.2.8（R3・#138）で scope=link にも `GET /replication/status` を許した（読むだけ・役割・世代・cluster_id・latest・platform・version）。

## [対応済み・一部残り] main でも落ちる E2E（端末・ワークフロー・アプリの組み立て・ログ）（根本）（2026-12-01）
- **経緯**: ホームの作り直し 段 4（#824）の全体の E2E で 45 件落ちた。そのうち 6 つの spec を origin/main でも流し、同じ 23 件が落ちると分かった。2026-12-01（fix/e2e-main-failures）に、負荷の低いとき（load 1 前後）に対象 39 spec・98 件を 1 回流して顔ぶれを固め（43 件落ち・6 件 skip・49 件合格）、spec ごとに切り分けた。
- **原因と直し（不具合 3 / 環境 9 / 古さ 多数 / 撤去済みの機能 6 / 負荷・時間待ち 1）**:
  - **不具合（画面・backend を直した）**:
    - `totp-policy`: TOTP を必須にされた利用者が有効化すると、設定の画面が「有効化までの専用の見た目」から通常の設定へ切り替わって `TotpSettings` が作り直され、**1 回しか出ないリカバリーコードの表示が消えた**（state が作り直しで失われる）。コードの置き場を component の外（zustand）へ出した。
    - 実行シート（`RunSheet`）の「公開して実行」は `POST /workflows/{id}/publish-check` へ `{}` を送るが、backend は本文の `definition` が必須で**常に 422**。「公開できない問題があります」の予告が一度も出なかった（実行を押すまで分からない）。`definition` を省略可（省略時は保存済みの下書きを検査）にした（backend/tests/test_workflows.py に試験を足した）。
    - 一時 unit の worker（`terminal-automation` の「今すぐ実行」）が、起こした server の設定を引き継がず、既定の設定（本番の data・DB）を開いていた。検証用インスタンスでは run が見つからず QUEUED のまま残り、本番の同じ番号の run を読む。`systemd-run --setenv` で `CONTROL_DECK_CONFIG`・`CONTROL_DECK_ISOLATED` を渡す（backend/tests/test_terminal_automation.py に試験を足した）。スケジュールの timer unit は同じ形のまま（残り ③）。
  - **環境（試験の前提が検証用インスタンスに無い）**: `alert-log-error`・`log-redaction`（data_dir が既定の本番の置き場。`support/dataDir.ts` がサーバーの設定から探す。追加ログは Files の許可ルートの中へ）、`app-long-running-layout`（本番の既存アプリに頼っていた。試験の中で作る）、`addon-v2-embedded`・`addon-v2-execution`（Project Lab のプロジェクトが 0 件・ファイル選択の根が本番と違う）、`totp-policy`（必須の方針は設定ファイルだけで決まる。`support/isolatedServer.ts` で方針を有効にした使い捨てのインスタンスを spec が自分で起こす）、`workflow-control-nodes`（`/home/user/ControlDeck/...` の固定パス）、`terminal-automation`（作業ディレクトリ `~` が許可ルート外）、`workflow-samplebook-phase6`（62 番目の `code.agent` は OpenCode の機能が有効なときだけ登録される）。
  - **古さ（意図した画面の変更に試験が追い付いていなかった）**: `addon-v2-embedded`（「未保存」→「処理中」、16f1e195）、`assistant-claude-layout`（Safe Area の下を、画面が起動後 300ms・1 秒・2.5 秒に合わせ直してインラインの値を外す。値を styleSheet でも持つ。診断の最初の計測は入力欄の無いログイン直後のものが先に届く）、`terminal-ime`・`terminal-v2-lab`（headless Chromium が WebGL を出せる機械では xterm が WebGL に切り替わり `.xterm-rows` が無くなる。WebGL の文脈を作らせない）、`workflow-*`（#186 のワークフロー UI 刷新: 実行は「実行」→ 実行シート、デバッグは「実行の様子」、メニューは「診断レポート」「実行履歴」「公開する」、検索はツールバー（xl 以上）か More の「検索」、狭い画面のサンプルブックは Workflow menu、表示専用モードの文言と描く数）、`workflow-resilience`（ラベルの「操作」が重複）、`assistant-team-conversation`（読み直しは 15 秒おき・待ちは 15 秒で境目。25 秒へ）。
  - **撤去済みの機能（直せない・利用者に確認）**: `application-builder-auto-app`・`-build`・`-phase-a`・`-workspace`（2 件）・`application-project-delete` の 6 件は、旧 Application Builder（`/api/v1/application-projects`・`/application-builder/capabilities`・プロジェクト画面）を #186（2026-08-13）で削除したのに残っている。画面も API も無いので試験だけ直せない。**2026-12-01 Claude の判断で試験ごと削除した**（機能が撤去済みで、確かめる対象が無い。skip ではなく削除）。
  - **負荷・時間待ち**: `workflow-resilience` は、レート制限の窓 0.3 秒の中で 2 回目を押す前提で、画面の速さ次第で窓を外れた。窓を 3 秒・遮断の回復を 8 秒にして、速さに依らず観測できるようにした（遮断の回復は時間そのものを待つので、待ちは残る）。`assistant-team-conversation` の境目（読み直し 15 秒と待ち 15 秒）も負荷で表に出た。
- **残り**:
  - ① 上の撤去済み 6 件（試験ごと削除してよいかを利用者へ）。`workflow-preview` の「確認・テスト」パネル（テストケースの保存・過去実行の入力の読込）も UI ごと無くなったので、その部分は新しい実行シートの流れの確認へ置き換えた（回帰ケースの保存の確認は無くなった）。
  - ② `terminal-ime` の 2 件（「swipes the live terminal body through real tmux scrollback」「jumps and drags with the overlay history bar」）。tmux の永続セッション（`persistent`）の履歴は server（tmux）が持ち、xterm の `baseY` は 1 前後のまま増えない。試験は xterm の buffer（`baseY`・`writeForTest`）で履歴の長さを前提にしており、永続セッションの履歴バー（`serverHistoryTotal`）と合わない。シェルで出力させる直し方も試したが `baseY` が増えず、server の履歴の長さ（`aria-valuemax`）で測り直す必要がある。未了。
  - ③ `./deck.sh e2e` の検証用インスタンスは、機械の tmux を本番と共有し、`terminal.max_sessions`（既定 10）に本番のセッションが数えられる。本番に 8〜9 個あると、端末の spec が新規セッションを作れず落ちる。`cmd_e2e` の設定へ `terminal: {max_sessions: 100}` を足す（ハーネス側の担当）。
  - ④ スケジュールの timer unit の worker も同じ環境の引き継ぎが無い（本番では同じ設定のため害なし）。
- **担当**: Claude（fix/e2e-main-failures）。
## [対応済み・一部残り] 試験の補助（egress_proxy）が試験の後に残り、SIGTERM でも止まらない（根本）（2026-12-01）
- **経緯**: 2026-12-01 の整理で、pytest が 22.7 時間止まったまま・`app.maintenance.egress_proxy` 12 本・MediaForge の試験の子 10 本・待ちの loop が 2 日残っていた。止める合図を無視するものもあった。
- **根本**: ① `egress_proxy` は親が死んでも見張る仕組みが無かった。② 開発環境（Claude の Bash）は SIGHUP・SIGINT・SIGTERM を**ブロックしたまま**子を起こす（`/proc/self/status` の SigBlk が 0x4003）。シグナルのブロック・無視は exec をまたいで引き継がれるので、子は SIGTERM を受けられない。③ conftest の `/tmp/cd-test-*` が消されず 172 個たまっていた。
- **直し**: `app/maintenance/procguard.py`（起動時に止める合図のブロック・無視を解く）・`egress_proxy` が SIGTERM・SIGINT・SIGHUP で閉じて終わる（詰まっても 3 秒で `os._exit`）・親が systemd でないときは親の pid を 1 秒ごとに見て終わる。試験の後始末（`test_cli_box` の `proxy.terminate()` の後に wait）。試験 `test_egress_proxy_lifecycle.py`。全体の防ぎ: `./deck.sh tests run`（`tools/testharness`。scope で囲み、終わりに全部止め、残り物を掃除）・conftest が全部通ったら一時の置き場を消す。
- **診断**: `./deck.sh tests report` の「残り物の掃除で止めたもの」に「実行の後に残っていた（囲いが止めた）」が出れば、同じことが起きたと分かる。
- **残り**: MediaForge の試験の子は別のリポジトリ（ControlDeckMediaForge）で直す（子を起こす fixture の後始末・親が死んだら止まる）。囲いは scope の中の子を止めるので、MediaForge を `testharness.toml` で流せば残らない（段 T4）。
- **担当**: Claude（feat/test-harness-t1）。

## [未対応] main でも落ちる E2E（端末・ワークフロー・アプリの組み立て・ログ）（根本）（2026-12-01）
- **経緯**: ホームの作り直し 段 4（#824）の全体の E2E で 45 件落ちた。そのうち 6 つの spec（alert-log-error・application-builder-build・log-redaction・terminal-ime・workflow-control-nodes・workflow-data-nodes）を **origin/main でも流し、同じ 23 件が落ちる**（7 件合格）ことを確かめた（段 4 の変更とは無関係）。
- **状況**: ほかに workflow-*・application-builder-*・addon-*・app-long-running-layout・terminal-automation・terminal-v2-lab・totp-policy・assistant-claude-layout・assistant-team-conversation も落ちる（main での再現は totp-policy・assistant-claude-layout の 390px のみ確認）。マシンの負荷（同時に別の試験が走っていた・load 3.2〜3.6）が効いている可能性もあるが、未切り分け。
- **対処**: 未。負荷の低いときに main で全体を 1 回流して顔ぶれを固め、spec ごとに古さか不具合かを分けて直す（#822 と同じ進め方）。
- **担当**: Claude。

## [対応済み・一部残り] main でも落ちる E2E が 5 件ある（根本）（2026-12-01）
- **経緯**: ホームの作り直し 段 2（#819）のレビューで、全体の E2E の失敗を main（v0.238 の後）と比べて分かった。ホームの変更とは無関係。
- **原因（5 件とも試験の古さ。画面・backend の不具合ではなかった）**:
  - `persistent-login`（2 件）: セッションの期限を 365 日から 30 日（`session_timeout_minutes` 既定）へ意図して変えた（#793 安全の直し）のに、試験が 364〜366 日を期待していた。29〜31 日へ直した。
  - `blank-screen`: OpenCode は v2 だけで `/opencode` は `/opencode-v2` への転送になった（664e05d3）。試験は旧 feature `opencode` を切って `/opencode` を直接開いていた。切る feature を `opencode-v2` に、検証用インスタンスでは v2 が未導入でサーバーが直接の読み込みを 404 にするので、"/" を読んでから画面の中で移る形にし、転送が起きたこと（replaceState）も確かめる。
  - `workflow-runner`: 承認の表示が「担当」から「承認者」へ変わった（フォームだけ「担当」）。試験の文言を直した。
  - `addon-v2-ui`: 原因が 2 つ。① Add-on の項目名は英語を優先する決まり（5c9f75f2）なのに、試験が日本語の「テスト拡張」を探していた。② command palette は宣言された endpoint を実行し、route が無ければ通知だけを出す（同コミット）のに、試験は旧仕様の遷移を期待していた。さらに **偽の Add-on サービスの 9130 は、いまは本番の MediaForge（mediaforge-core）が使っている**ため、試験は偽サービスではなく MediaForge へ繋がり 502 になっていた（`/health` が通るだけで「起動している」と判定していた）。
- **直し**: `./deck.sh e2e` が偽サービス（`tools/fake-addon`・`FAKE_ADDON_PORT`）を空きポートで起こして終了時に落とし、`CONTROL_DECK_E2E_FAKE_ADDON_URL` で渡す。`e2e/support/fakeAddon.ts` が宛先・manifest の base_url の差し替え・偽サービスの形の確認を持つ。
- **残り（2026-12-01 に上の節 fix/e2e-main-failures で解決: 「未保存」→「処理中」・Project Lab のプロジェクトの用意・ファイル選択の根）**: 偽サービスがまともに動くようになって、同じ偽サービスを使う `addon-v2-embedded.spec.ts`（「未保存」の表示）と `addon-v2-execution.spec.ts`（「拡張機能のコンテキストアクション」のボタン）が別の理由で落ちると分かった（以前は MediaForge へ繋がっていた）。試験か画面の古さか未調査。
- **担当**: Claude（fix/e2e-known-five）。

## [対応済み・一部残り] Nexarch・AI アシスタントの CLI が箱の外・host network で動いていた（監査 2・根本・急ぎ）（2026-11-30）
- **経緯**: 2026-11-29 の全体の監査（指摘 2）と利用者の決定（Claude・Codex・OpenCode を箱で。外への通信は許可した宛先だけ・守る資料と秘密は見せない）。
- **状況**: Nexarch の担い手・リーダーの Claude・Codex は箱の外（`danger-full-access`）、AI アシスタントの OpenCode の箱は `--network host`（本番のゲートウェイへ鍵なしで届く）だった。
- **対処**: `feat/cli-box`。Claude・Codex は `--network none` の箱＋許可リスト proxy＋実行ごとの中継（`maintenance/cli_box.py`）。AI アシスタントの OpenCode は pod＋中継。詳細は `docs/HANDOFF-opencode-dev-environment.md`「CLI の箱」。
- **残り**: ① チームリーダーが OpenCode のとき・ゲートウェイ以外の直結のエンドポイント・ターミナルの TUI は host network のまま（中継に載らない／ターミナルは制限しない決定）。② IdleWatch が箱の中の CPU を数えられない（出力が止まって 30 分で止める）。③ 箱の中の git は `.git` が読み取りなのでコミットはホスト側。④ AI アシスタントの OpenCode の箱は外へ直接出られる（Zen・Go の API のため。Claude・Codex のような許可リスト化は未了）。
- **2026-12-20 追記（配線の統廃合 第 1 段 S3・S4・S5・fix/guard-opencode-box）**:
  - 残り①のうちチームリーダー: **OpenCode を候補から外した**（利用者の決定）。任命・既定の保存は断り、設定が OpenCode の既存のチームは実行時に Codex（無ければ Claude）へ替えて、画面（チーム・チームの既定）に理由を出す。`build_launch` も MCP つきの OpenCode を断る（最後の砦）。リーダーの引き継ぎ先（hard 役の chain）からも外す。
  - 残り④: 関所の部品（`egress_proxy` の opencode の許可リスト・`cli_box.start_assistant(gate=)`）は既にあった。**チームごとの入・切**（チーム設定 `opencode_egress`: 全体に従う／on／off）と全体の `pod_egress_gate`（**既定は切のまま**）に分けた。試す 1 チームを on にする。入にすると外へ出られるのは opencode.ai（Zen・Go）だけ。
  - 設定フォルダの鍵: `runtime-config-v2-team-*`（期限の短い MCP の鍵入り）を、終わったら消す（起動に失敗した経路も）。掃除 `sweep_opencode_configs`（起動後 5 分と 1 時間ごと）と `./deck.sh opencode-cleanup [--dry-run] [--all-stale]`。動いている実行の物（このプロセスの使用中・生きた持ち主・作って 10 分以内・印なしは 7 時間以内）は残す。
  - **次の段（設計だけ。未実装）— リーダーの MCP を中継に載せて OpenCode のリーダーを箱の中へ**:
    1. いまリーダーの MCP は `extra_mcp`（`nexarch_team`＝`addon_mcp_bridge.py` を stdio で起動し `CONTROL_DECK_ADDON_MCP_URL/TOKEN` を渡す）で、`provider._runtime_config` の `not extra_mcp` 条件のため中継（link）が作られず `_launch` が `--network host` になる。
    2. 直す形: `extra_mcp` があっても link を作る。中継は `cli_box.start_assistant` の `sandbox_gateway --allow-tools --any-tool`（Claude・Codex のリーダーが使う any_tool 中継と同じ）で、リーダーの MCP の token（`leader_mcp.issue_token`）は中継の env-file にだけ置く。設定の `nexarch_team` は URL を中継（`link.box_base("/api/v1/commander/leader-mcp")`）へ・token は偽の値（"box"）にする（cli_box の Claude・Codex と同じ）。中継は `/api/v1/commander/leader-mcp` を通す許可の追加が要る（`sandbox_gateway` の許可の道）。
    3. `_launch` の中継の判定を「ゲートウェイ宛か」ではなく「中継に載る口だけか」に変え、載らないもの（ゲートウェイ以外の直結のエンドポイント）だけ host に残す。Zen・Go のモデルは `opencode.ai` へ直結なので、関所（上の `opencode_egress` を on）と組み合わせる。
    4. 試験: リーダーを OpenCode にした実行の argv に `--network host` が無いこと・箱の中から 127.0.0.1 の ControlDeck の口（8765 など）へ届かないこと（実機 podman）・`test_commander_team_t3c` の launch 試験。通ったら `LEADER_BLOCKED_CLIS` を空にして候補へ戻す。
    5. 危険: 中継の許可を広げるので、中継は leader-mcp の 1 本だけ・チームの token だけにする。
- **担当**: Claude。

## [対応済み・一部残り] 秘密・本番の起動設定・セッションの守りが薄かった（全体の監査 2〜7・根本・急ぎ）（2026-11-29）
- **経緯**: 2026-11-29 の全体の監査（`~/ControlDeck-評価/2026-11-29-全体の機能と経路と安全の監査.md`）。
- **状況**: AI アシスタント用の箱が gh の token を読めた・Files が ~/.claude・~/.keys（署名鍵）などを読め systemd の unit へ書けた・Ollama の base_url が無検証・data が 0775／DB が 0644・期限切れの MCP token が loopback で通った・セッションが期限なし・git/OCR/SMTP/`/meta` の細かい穴・監査の 96% が定常ノイズ。
- **対処**: 第 1 陣（`fix/security-batch1`）で上の全部を直した（詳細は implementation-status「安全の直し（第 1 陣）」）。
- **残り**: ① opencode の `auth.json` は箱から見える（assistant の箱は Go/Zen の認証をこれに頼っている可能性。実機で確かめて env 渡しへ切り替えてから隠す）② TOTP の必須化・アカウントの整理（利用者に確認）③ ゲートウェイの loopback 鍵なし（呼び出し元ごとの token）・箱の pod 化（LLM の入口の統合と箱入れの段）。
- **担当**: Claude。

## [対応済み・一部残り] async の入口から同期の I/O・subprocess を直接呼び、event loop が最長 3.7 秒塞がれていた（根本・急ぎ）（2026-11-29）
- **経緯**: 2026-11-29 の本番の診断（stall の記録）。止まった場所は `config.data_dir`（mkdir）← `maya_s.installed`（3 回・最長 3.7 秒）、`maya_s._registry`・`local_llm.list_instances`（`resource_provider.reservations` 経由を含む）、`features/registry._python_lib_version`（subprocess）← `package_updates.release_status`、`terminals/manager.open_connection`（subprocess）← `terminal_ws`、`container_runtime.image_exists`（podman）← `sly_radiance.installed`、`hf._download_file`・`maya_s._fetch_files`（stat・unlink・書き込み）など。画面の遅さ（`/commander/teams` p50 1.1 秒・スマホの AI アシスタントを開くと p95 5.5 秒）は、`list_teams` 自体は約 15 ms（実データの写し 1.4 MB で計測）で、**loop が塞がれて要求が待たされる**のが主因。
- **根本**: 絶対のルール 9 のとおり「async の関数の中で同期の I/O・subprocess を呼ばない」。葉の関数の個別の高速化ではなく、呼び出しの元を thread へ出した。
- **対処（対応済み）**:
  - 呼び出しの元を `asyncio.to_thread` へ: `local_llm`（health・health_map・ensure_ready・ensure_ready_by_base_url・await_capacity の find / list_instances / instance_for_port / runtime_of）、`providers`（maya_s・radiance の installed・llm_instances・list_instances）、`provider_adapters`（find・list_instances・get_instance）、`strata_gateway.health`、`runtime_route.runtime_snapshot`、`ai_residency.create_hold`、`resources/broker.snapshot`（provider.reservations）、`addons/execution` の discover と `addons/router` の execution-contributions、各ランタイムの `available_update`、`features/router.release_status`・`package_updates.release_status`（registry.status）、`terminals/stream.acquire_async`（tmux の open_connection だけ thread。stream の登録は loop 上）、`hf._download_file`・`hf.download` の前処理と書き込み・`maya_s._fetch_files` の mkdir・unlink。
  - 頻繁には変わらない subprocess の結果は短い時間だけ覚え、変更の操作で捨てる: `container_runtime.image_exists`（15 秒・pull / remove_image で捨てる）、`features/registry._python_lib_version`（30 秒・install / install_model_tier / update / uninstall で捨てる）。
  - 画面: 会話のチーム一覧の取得間隔を 8 秒から 15 秒へ（他の画面と同じ queryKey を共有する取得の間隔にそろえた）。
  - 試験: `test_event_loop_offload.py`（遅い処理を偽物にしても loop が塞がれない・覚え書きが変更で捨てられる）。
- **残る課題**: `config.data_dir`・`maya_s.root`・`addons/registry._root`・`applications/systemd._systemctl_scope` などの葉は同期のまま（呼び出しの元が同期の関数のため、その元の async 呼び出し側で thread へ出す方針）。`maya_s.installed` を loop 上で呼ぶ経路が他にも残っていないかは、診断の stall の記録で見て順に直す。`/commander/teams` は 1.4 MB 前後の全量を返す形を変えていない（画面が timeline・runs を読むため。絞るなら画面の側の読み方と一緒に別件で）。本番の再計測（直後の stall の件数）は未。
- **担当**: Claude（fix/loop-blocking）。
## [対応済み] 更新の再起動のあと、終了処理が詰まって watchdog に ABRT される（根本・急ぎ）（2026-11-29）
- 経緯: 本番の診断レポート。本体の再起動 72 時間 62 回のうち「終了処理の詰まり（watchdog）」18 回（`Main process exited, code=dumped, status=6/ABRT` / `Failed with result 'watchdog'`）。更新の SIGTERM のあと、`control_deck.watchdog: event loop が 12.x 秒応答していない` が出て落ちる。ほかに 14:32 の SIGKILL（stop の timeout）と、`team_watch: ... cannot schedule new futures after interpreter shutdown`。
- 原因（04:01 の記録）: `Cancel 3 running task(s), timeout graceful shutdown exceeded`→`Application shutdown complete` のあと、全 thread の stack で、主 thread は `threading._shutdown`（止まらない thread の join）で待っていた。待たせていたのは anyio の worker thread で走る同期 API `leader_mcp.call` → `tool_wait`（リーダーの MCP `wait`。最大 600 秒 `time.sleep` で待つ）。lifespan は終わっているのでプロセスが落ちず、event loop も ping（watchdog_loop は取り消し済み）も無いまま、`WatchdogSec=30` で ABRT された。「event loop を塞ぐ」のではなく「loop が閉じたあとの join」。通知の RuntimeError も同じ終了中に to_thread を投げていた。
- 直し:
  - `app/maintenance/shutdown.py`（新）: 終了の印（`jobs_service.begin_shutdown()` で立つ）。ブロックして待つ側は `shutdown.sleep` と `is_shutting_down()` で早く戻る（`tool_wait`・`tool_wait_answer`）。
  - 終了の見張り `start_exit_guard`（本番＝WATCHDOG_USEC ありのときだけ）: 終了の間は watchdog へ ping を送り続け、25 秒で超えたら全 thread の stack を記録して `os._exit(0)`。ABRT・SIGKILL に任せず、記録つきで確実に落ちる（uvicorn の graceful 30 秒 + 25 秒 < 既定の stop 90 秒）。
  - lifespan の終了を 1 手ずつ上限 8 秒に（`shutdown.bounded`: 電気代・負荷の保存・SearXNG・ファン。常駐 task の取り消しは同時に待つ）。止まっても先へ進み、loop は塞がない。
  - `team_watch.send`・`run_once` は終了中は何もしない（例外を出さない）。
  - stall watcher は終了中は専用の文で記録する。
- 見分け方（直ったか）: 診断の「本体の再起動」で、`終了処理の詰まり（watchdog）` が 0 になること。上限で落とした場合は `終了処理が上限で強制終了`（本体の log の「強制終了する」から分類。`diagnostics/journal.py`）。後者が出るなら、まだ止まる処理が残っている（stack が journal に残る）ので、そこを直す。
- 残り: 担い手の CLI（nexarch-run の daemon thread・別プロセスグループ）は終了時に止めない（再起動後に `recover_interrupted` が回収する）。
- 試験: `backend/tests/test_shutdown_hang.py`。
- 担当: Claude



## [対応済み・一部残り] 診断の「異常終了」の水増し・試験が本番の systemd を汚す・語の崩れの誤検知・箱の下書きの溜まり（2026-11-29）
- **経緯**: 2026-11-29 の本番の診断。管理下の常駐の異常終了（cd-opencode-chat ×7・sly-test ×7・bge-m3 ×6・radiance ×4 ほか）、`1 文字の崩れを N 件直しました` の繰り返し、箱の下書き 67 個・12.9 GiB、アクションリスト未更新 2 件。journal（読むだけ）で 1 件ずつ分けた。
- **正常の停止を failed と数えていた**: 止める指示（Stopping）の直後の `exit 143/1`（podman run が SIGTERM で返す値）と、読み込み中の llama-server が SIGTERM に応じず SIGKILL になる `'timeout'`。diagnostics/journal.py が指示のない終了だけを異常とし、`requested_stop`（と `stop_timeout`）の印を付ける。レポート・画面は数えない。
- **本当の異常**: ①Radiance・Sly-Radiance の起動時の VRAM 不足（`torch.OutOfMemoryError`・`startup failed with out of memory`。他の常駐が GPU を持っている間に起動）②`cdapp-1.service`・`cdapp-2.service` の `209/STDOUT`（下記の試験の残骸）③Strata `launch` の `exit 6`（11-26 に 2 回のみ・ログなし・再現なし）。
- **試験が本番の `~/.config/systemd/user` に cdapp-1/2.service を書き、起動していた**（根本）: 一時ディレクトリが消えた後は stdout の出力先が無く 209/STDOUT で failed のまま残り、本番の同じ番号のアプリのユニットを上書きしうる。直し: `CONTROL_DECK_USER_UNIT_DIR`（試験の隔離）と conftest の `systemctl`・`systemd-run` の wrapper（状態を変える命令は何もしない）。試験 `test_tests_never_touch_the_real_user_systemd`。本番の cdapp-1・2 の残骸は本番に手を出さない決まりのため未削除（登録されているアプリは 6・7・8 だけ）。
- **語の崩れ**: 1 文字の語を全部「崩れ」とみなして外していたが、LLM・ハブが付ける 1 文字の語（X・V・π・金・雪）は正しい語で、再取り込みのたびに戻り、再起動のたびに「直した」と数えていた。割れた語の連なり（英数字 2 つ以上・日本語 3 つ以上）だけ外す（`news/db.strip_split_runs`）。割れる元の本体の不具合は 2026-11-25 に直した prep.py・gist.py の引数の展開で、その後の新しい崩れは見つからなかった。Noesis 側の一度きりの修復（db.py）も同じ考え方だが一度しか流れず、いまのハブの DB に 1 文字の語は無いので触っていない。
- **箱の下書き**: `maintenance/project_tmp.py`（`clean_project_tmp`・1 時間ごと）。使用中は触らない・1 日未満は触らない・作業場所が消えたら消す・7 日使われなければ消す・1 日以上なら箱の中の `pytest-of-*` だけ消す。`project_tmp_dir` が `.origin`・`.last-used` を残す。
- **アクションリスト**: 判定（開いた項目があり最後の更新から 20 回以上の操作）は本当の不具合を見ている（11-26 の M5Paper の回答: 90 回の書き込み・未完 8）。誤検知ではないが、会話の複製で同じ回答が 2 件と数えられ、3 日たっても出続けた。1 件と数え、72 時間より前は数えない。
- **残り（他の担い手の領域）**: ①bge-m3 の停止が 20 秒で終わらない（起動直後の llama-server が SIGTERM に応じない。`models_mgmt/llama.py` の TimeoutStopSec か停止の順序）②③は 2026-12-01 に対応済み（下の節）。
- 担当: Claude。

## [対応済み] Radiance・Sly-Radiance が、ほかの常駐が GPU を持つ間に起動して VRAM 不足（OOM）で落ちた（2026-12-01）
- 症状: `torch.OutOfMemoryError`・`startup failed with out of memory`（本番の診断・radiance ×4）。原因: 起動の前に空き VRAM を見ていなかった。既存の `release_for` は大きなモデルと llama.cpp の LLM だけを降ろし、GPU の補助（埋め込み・reranker）・止めた直後に VRAM が戻るまでの時間・Add-on は見ていなかった。
- 直し（`models_mgmt/vram_gate.py`・`container_runtime.ensure_ready`。呼ばれたらロードする方式は変えない）:
  - 起動の前に、要る量（Radiance: .rad の大きさ＋余白、Sly-Radiance: vLLM が求める `使用率 × カード全体`）と sysfs の空きを比べる。読めない環境は今までどおり確かめずに起動する。
  - 足りなければ、既存の仕組み（`release_gpu_helpers`・`release_for`）で空け、戻るまで 120 秒まで待つ。待つ間はモデルの一覧に `vram_wait`（「VRAM の空きを待っています」）が付く。足りないまま起動しない。
  - 上限で足りなければ起動せず、何が GPU を持っているかを 1 行（`vram_problem`・warning ログ）で残す。起動したのに OOM で落ちたときは、1 回だけ空けて止め直してやり直し、だめなら同じく理由を残す。前回の OOM の行は数えない（起動前のログの位置から後ろだけ見る）。
  - unit に `SuccessExitStatus=143`（SIGTERM で止めたときを異常に数えない）。
- 試験: `backend/tests/test_radiance_vram_gate.py`・`test_event_loop_offload.py`（偽物の GPU の空き・偽物の常駐）。
- 残り: 「要対応」（Home の通知）への載せ替えは `models_mgmt` の外（`alerts/home_notice.py`）なので未接続。いまは一覧の `vram_problem` と warning ログ。実機（本番）では未確認。
- 担当: Claude

## [対応済み] 作業場所で deck.sh を流すと、許可なく PyPI・npm から取得し、本番の起動設定まで書き換えた（2026-11-29）
- 症状: git worktree（wt-*）は venv・node_modules を持たない。そこで `./deck.sh test`・`dev-check`・（引数なしの）`./deck.sh`（既定は start）を流すと、`ensure_venv` が PyPI から pip、`ensure_frontend_deps` が npm ci で取得した（利用者の許可の要る外部からの取得）。さらに start は `install_web_unit` で本番の起動設定（`~/.config/systemd/user/control-deck-web.service`）をその作業場所へ書き換え、作業場所を消したあと、本番の再起動で起動前の検査（ExecStartPre）が失敗する状態になった。Claude が見つけて unit を app-strata に戻し、daemon-reload・起動前の検査が通ることを確認した（本番は止めていない）。
- 直し: `deck.sh` の `production_root`（systemd の上書き設定の WorkingDirectory）と `require_production_root`。本番の置き場以外では pip・npm の取得と unit の書き換えを断り、既存のものを symlink するよう案内する。外部からの取得を利用者が認めたときだけ `CONTROL_DECK_ALLOW_FETCH=1`。試験 `test_deck_sh_production_guard.py`。
- 運用: 作業場所を作ったら最初に `ln -s /data1tb/ControlDeck/runtime-lifecycle/.venv .venv`（node_modules も既存へ symlink）。担い手への指示にも書く（メモリ sandbox-test-venv）。

## [判断] OS で外への通信を 1 か所に絞る（カーネルのファイアウォール＋出口の中継）は今は採らない（2026-11-29）
- 案: ControlDeck 本体のプロセスはインターネットへの接続を OS で拒否し、外向きは小さな出口の中継だけに許す（Stripe の Smokescreen と同じ考え）。
- 実測: ControlDeck は user unit で動くため、systemd の `IPAddressDeny=`/`IPAddressAllow=` は効かない（設定しても LAN へ通った）。実現には sudo でのファイアウォールの設定が要る。
- 判断（利用者と合意）: 今は過剰。本命の道（守るデータがクラウドの LLM へ流れる）は、会話の範囲とロック・関所と route-verify・ゲートウェイでの中身の照合で塞いでいる。OS の層が足すのはライブラリの内部の通信と任意のコードの実行への守りで、外部の CLI（Claude・Codex・OpenCode Zen）の通信は暗号化されていて中継でも中身を止められない。費用（sudo の設定・許可の保守・部品が 1 つ増える）に見合わない。
- 見直す条件: 外部の Add-on・他人のコードが増えたとき／route-verify の KNOWN_GAPS が 0 にできないとき／Noesis（QNAP）側ではコンテナのネットワークの設定で安く絞れるので採る価値がある。

## [対応済み・一部残り] 守るデータ（自分のアイデア・案件・規格）がクラウド・書き出しへ出る経路（根本・急ぎ）（2026-11-29）
- **経緯**: 2026-11-29 利用者の決定「新しいアイデアは絶対に外に出してはいけない。インターネットや API から取ってきたデータは外に出ても大丈夫。AI アシスタントがロックされた時はローカル LLM 以外は使えない。規格データも外に出してはいけない」。担い手の調査で経路が見つかった。
- **決まり**: 守るデータ（patents の分野の非公開の文書・案件、standards の分野の全文書、ai_use が local_only / prohibited の文書）は、ローカル LLM へは承認なしで使ってよく、それ以外（クラウドの LLM・会話に結び付けた例外・書き出し）はすべて拒否。判定は `backend/app/knowledge/protection.py` の 1 か所。
- **対処（対応済み）**:
  - G1: 守るコレクションを使う LLM の呼び出しは、ローカルでなければ実行前に断る（`protection.require_local_for`）。`workflows/rag.py` の HyDE・multi_query、`rag_graph.build_graph`、ワークフローの `node_llm`・エージェントの rag_query（`nodes.ctx_protected` の印）、Deep Research の RAG 源（`chat_router._deep_search`。外部の情報源は止めるスコープの中で動かす）。
  - G2: 会話で守るデータがローカルのモデルへ渡ったら、既存の秘密の印（`Conversation.confidential_at`・解除不可）を自動で付け、監査（`conversation.auto_confidential`）に残し、その実行の残りも秘密のスコープにして OpenCode へ引き継がない（`chat_persist._auto_confidential`・`offline.enter_confidential`）。次の送信は既存の仕組みでローカルへ替わる。
  - G3: `documents.allowed_for` と `store.search_all` で、守るデータは bound（会話に結び付けた）でもクラウドへ返さない。
  - G5: `patents/survey._unpublished_source` が課題・解決手段・効果・実施形態・メモ・技術分野・名称・アイデアの答えも突合する（`patents/egress.py` の 25 文字の連続一致をそのまま使う）。
  - G6: `RuntimeChatRequest.confidential=True` は loopback 以外の接続先を拒否（`runtime_provider._prepare`）。秘密スコープの `chat_search` は `offline.local_target` で置換する。
  - G8: 一括書き出し（API・CLI）は standards、または patents の非公開の文書を含むコレクションをコレクションごと断る（`bulk.refuse_export`）。ローカルのバックアップ（`knowledge/backup.py`）は今のまま。
  - 試験: `backend/tests/test_protection.py`。
- **残る課題**:
  - G4: Nexarch・OpenCode の Zen / Claude / Codex の担い手はゲートウェイを通らないので、作業場所へのファイルのコピーは内容を判定できない。
  - G7: ミラーモードの `require_local_target`。
  - G3 の残り: 会話へ添付した規格の PDF は一般の会話コレクションに入るので、規格と判定できない。
  - ワークフローの印は「同じ実行の中のノードの出力」を見る過剰な守りで、LLM 以外のノード（http.request など）から守るデータを外へ送る経路は塞いでいない。`require_local_target` は GGUF のローカルだけを通すので、Strata など GGUF でないローカルのランタイムは守るデータの LLM としては断られる（守る側に倒した）。
  - 画面: 自動の印の通知は会話の実行ログ（`auto_confidential`）と秘密の印の表示（既存）で出る。専用の文の表示は未実装。
- **担当**: Claude


## [対応済み] チームを閉じても走っている担い手の実行が止まらなかった（急ぎ）（2026-11-29）
- 経緯: 2026-11-29 本番のチーム t28316bd5 で、チームを閉じる（POST /teams/{id}/close）と、仕事 #10 のヘッドレスの実行（箱の podman）が止まらず動き続けた。手で /tasks/10/stop して止めた。
- 原因: `team_leader.close` はリーダーが走っていると 409 で断るだけで、担い手の実行（`team_runner._active`）を止める処理が無かった。画面の「止める」（`/leader/stop`）だけが `stop_team` を呼んでいた。
- 直し: `close` が、既存の `stop`（リーダー）と `team_runner.stop_team`（担い手）を使って走っている実行を止め、終わるまで待ってから閉じる（`team_runner.stop_team_and_wait`）。止まらなければ 409。画面とアシスタントの道具（`nexarch_team_finish` の close）は同じ `team_leader.close` を通る。試験 `test_close_stops_running_worker_and_leader_runs`。
- 担当: Claude。

## [対応済み] アシスタントの会話の始まりが常に「プリフィル中」・Models の tok/s が実態とずれる・Maya-M-Derisked の取得が 404（2026-11-29）
- **会話の始まりの段**: 原因は、`chat_persist` が最初の 1 トークンまでを一律 `phase=prefill`（「モデルの準備とプロンプトの読み込み」）で送っていたこと。ゲートウェイは起動・順番待ちの間は応答を返さないので、画面はモデルの起動中・他モデルの起動待ちでも「プリフィル中」のままだった。直し: `models_mgmt/model_wait.py` が 1 秒ごとに「起動中（loading）／順番待ち（queued。待つ相手の名前つき）／読み込み中（prefill）／応答待ち（外のモデル）」を判定して stats に送る（`SwapScheduler.wait_state` が待ちの理由を返す）。画面（`ChatMessage.tsx`）は段ごとの文言で出す。試験 `test_model_wait_phase.py`・`e2e/assistant-model-wait-phase.spec.ts`。
- **tok/s**: (1) llama.cpp の速さは累計の差分を「窓（45 秒）の最古の点」で割っていたので、止まっている間が薄めて実際の 1/3〜1/10 に見えた（前処理 1,000 が 100 台）。動いた間隔だけで割り、動いていない間は直前の値を残す（画面は「前回」）。1 本あたりは「生成している slot」で割る（前処理中の slot で割ると遅く出た）。(2) Strata / Maya-S は、中継の時間から推した値（プロンプト全体 ÷ 最初の文字まで、流れた塊の数 ÷ 時間）でなく、エンジンの `/metrics` の自分の値（`live.tok_s`・`decode_tok_s`・`prompt_read ÷ prompt_ms`）を使う（キャッシュ読みで前処理が大きく、先読みで生成が小さく出ていた）。(3) 「1本あたり」に前の会話の値が出ていた・前処理中に「0.0 tok/s」や前の値が現在の値に見えた点を、`live_stats.snapshot` と `CapacityWidget` で直した。試験 `test_live_stats.py`・`test_llama_kv_capacity.py`。残り: Radiance の前処理は ControlDeck の中継の時間の推定のまま（エンジンが値を持たない）。
- **Maya-M-Derisked の 404**: 上流の repo（`peasantsmith/GLM-5.3-Flash-Maya-M-Derisked-IQ2_S-GGUF`）は存在し、ファイルは repo の直下にある（2026-11-29 に HF の一覧で確認）。Maya 本体の `maya.py` もこの項目だけ `"folder": ""` と宣言している。`maya_probe.glm_entry` が空を「無い」と読んで手元のフォルダ名 `Maya-M-Derisked/` を repo の中の道に付け、存在しない `Maya-M-Derisked/…gguf` を取りに行っていた（目録の URL・ファイル名の誤りではなく、写し方の誤り）。直し: repo 内のフォルダ（空もそのまま）と手元のフォルダ名を分け、空なら repo の根をモデルのフォルダにする。試験 `test_glm_derisked_files_are_at_the_repo_root`。

## [対応済み] Maya の取得が「SHA-256 が一致しません」で失敗する（正しいファイルでも）（2026-11-29）
- 症状: GLM Maya-M の取得が、検証の段で `GLM-5.3-Flash-Maya-M-IQ2_S-00001-of-00003.gguf の SHA-256 が一致しません。消して取り直してください` で失敗した。
- 原因: 上流の Maya のマニフェストは、このファイルの sha256 を 2 つの値のリストで持つ（どれかと一致すればよい。Maya 本体の `tools/maya_import.py` も同じ扱い）。`maya_s._verify_download` は文字列とだけ比べていたので、リストだと中身によらず必ず不一致だった。手元のファイルは 1 つ目の値と一致（Claude が sha256sum で確認）。
- 直し: `_allowed_sha256` で 1 つの値もリストも「当てはまる値の集合」にして比べる。不一致の文に手元の値の先頭と上流の値の数を出す（照合の誤りとファイルの破損を見分ける）。試験 `test_verify_download_accepts_a_list_of_sha256`。

## [対応済み] モデルの起動が長く待つ・起動中に別のモデルを起動すると失敗する（根本・急ぎ）
- **経緯**: 2026-11-29 利用者「Inkling mini がずっと起動処理中で、Qwen FN の起動が失敗した」。
- **状況（本番のログ）**:
  - 11:03 に Inkling mini を新しく登録して起動した。Strata の `launch` は 11:04:17 に始まったが、エンジンが動いたのは 11:41:28 だった（37 分、その間の CPU は 1 分半）。何を待っていたかは、Strata のログが止めたときに消えていて分からない。
  - 同じ条件で 11:47 に起動し直すと 40 秒で準備できた（再現しない）。
  - そのとき、この PC のメモリの空きは 13GB（91GB 中）だった。Strata には、メモリが足りないときに読み込みを待つ「memory guard」がある。ほかの作業（E2E・AI チーム・Claude の評価）が多く動いていた。
  - 起動の途中（Inkling の起動の Job が走っている間）に Qwen FN を起動すると、「同時ロード上限は 1 件です」で 0.3 秒で失敗した。ゲートウェイの調停役は、起動中のモデルを「載っていない」と数えて Qwen FN を起こそうとし、失敗の 503 を繰り返した（Claude の評価の下書きの要求）。
  - Strata の停止が「server_stop_failed」を返すことがある（プロセスは消えていた）。
- **対処（fix/model-start-concurrency）**:
  1. 起動中のモデルを調停役が「載せている途中」と数え、ほかのモデルの要求は失敗させずに待たせる（起動の Job の終わりまで）。
  2. 利用者が起動中に別のモデルの起動を押したら、断らずに「いまの起動を取り消して切り替える」か「終わってから切り替える」を選べるようにする。
  3. Strata の起動の段ごとの時間（待ち・読み込み・調整）を ControlDeck 側でも残す（Strata のログが消えても分かるように）。
  4. 停止の「server_stop_failed」は、プロセスが消えていれば成功として扱う。
- **直した内容**:
  1. 起動中を「載せている途中」と数える。調停役の snapshot に `starting`（Strata の `runtime_status` が STARTING/LOADING、または `provider_adapters` の起動の予約中）を足し、起動中のモデルがあるあいだは別のモデルの載せ替えを始めずに待つ（失敗・cooldown の数え直しをしない）。待つ間の状態は status の `queue[].waiting_for_start`・`next.waiting_for_start` とログ。
  2. 利用者の起動操作（Strata の start-jobs）は `?on_conflict=wait|switch`。既定 wait は先の起動の終わりを待ってから載せ替える（Job の進捗に「○○の起動が終わるのを待っています」）。switch は先の起動の unit を止めて（`cancel_start`。起動が持つ操作ロックを待たない）すぐ切り替える。画面からの選択ボタンは未実装（API まで）。
  3. `strata_start_trace.py`: 起動の段ごとの秒・launch ログの各行の時刻・メモリの空き・失敗時のログ末尾を `data/runtimes/strata/start-timings.jsonl` へ。`GET /models/strata/start-timings` と診断レポート。
  4. `strata_gateway.stop_instance`: 停止が失敗（`server_stop_failed`）でも、稼働一覧と user unit に残っていなければ成功とみなす（警告ログつき）。
- **残り**: 起動が 37 分かかった本当の原因は、次に起きたときに段ごとの記録で見る（再現しない）。画面に wait/switch の選択が無い。Strata の launch の内部の段（待ち・読み込み・調整）はログの各行の時刻から読む。
- **担当**: Claude

## [対応済み] 更新でチームの実行が固まると最大 2〜6 時間止まって見えた（根本・急ぎ）
- **経緯**: 2026-11-29。ControlDeck・ゲートウェイ・モデルの更新や切り替えのとき、OpenCode が（モデルの）返事を待ったまま固まり、プロセスは生きているので `recover_interrupted` にも当たらず、打ち切り（担い手 `RUN_TIMEOUT` 2 時間・リーダー `LEADER_TIMEOUT` 6 時間）まで「実行中」のまま止まって見えた。
- **対処（feat/nexarch-stall-watch）**: `team_runner._execute` に無進行の見張り（`IdleWatch`）を足した。出力の行が `IDLE_TIMEOUT`（30 分）来ず、かつその窓の中で、実行のプロセスのグループと子孫（/proc）の CPU 時間の増えが窓の 1%（`IDLE_CPU_RATIO`・30 分で 18 CPU 秒）に満たないときだけ「固まった」とみなして止める（結果 `stalled: True`。`timed_out` とは別）。試験・ビルドなど CPU を使って静かに動くものは止めない。リーダーが担い手や道具の呼び出し（MCP の待ち）を待っている間は数えない。
  - 担い手: タスクを todo＋`resume_note`（引き継ぎ）に戻し、履歴とチームの timeline に残す。続けて 2 回固まったら blocked＋通知。終われば数え直す。
  - リーダー: 再起動の自動再開と同じ道・同じ上限（1 時間 6 回）で続きから再開し、`auto_resume_log` に `stalled` の印を残す。上限なら failed＋通知。
  - 画面: 実行中のタスクのカードに「N 分 出力なし」（2 分から控えめ・15 分を超えたら黄色で常に表示）。
  - 診断: 監査 `commander.team.stalled` と診断レポートの「Nexarch の固まり」、チームの `stall_total`。
- **残り**: 時間・しきい値は定数（設定画面からは変えられない）。固まった原因そのもの（更新でモデルの接続が切れたまま返らない）は OpenCode 側の挙動で、こちらでは検知して続きからやり直すだけ。
- **担当**: Claude

## [解決] クラウドの流し込みの応答が終わるたびに NameError（急ぎ）
- **経緯**: 2026-11-29 本番のログで、上の調査中に見つけた。クラウド（OpenRouter など）への流し込み（stream）の後片付け `finish` が、ローカルのモデルの処理の中にだけある `release_all` を呼んでいた（#552 の調停役の導入のとき）。
- **対処**: v0.214 でクラウドの後片付けから外した（クラウドには GPU の lease・枠が無い）。試験 `test_gateway_cloud_stream_cleanup.py`（修正前は NameError で落ちることを確かめた）。
- **残り**: 定義の無い名前の呼び出しは、静的な検査（pyflakes・ruff の F821）で止められるが、試験の環境に入っておらず関門でも走っていない。入れるには外部からの取得（pip）が要るので、利用者に確かめる。
- **担当**: Claude

## [解決] Hy4 の L の「ダウンロードして登録」が登録の段で失敗し、画面に失敗が出なかった（急ぎ）
- **経緯**: 2026-11-29 利用者「Hy4 が登録されたと出るが一覧に表示されない」。v0.201 の取得で L の本体（89.5GB）と共通の n-gram 表（63.4GB・XS のフォルダ）は続きから取り終えたが、登録で「先に Maya-XS を登録するか、表を L のフォルダへ置いて」と断って失敗した。「ダウンロード中」の欄は失敗した Job を黙って消し、利用者は失敗を知らなかった。
- **対処**: v0.204。表が取得先の XS のフォルダに在れば、L のフォルダへ hard-link して登録する（Maya 本体の setup と同じ置き方・同じディスクで容量は増えない・取得先の外は置かない・別のディスクなら断る）。「ダウンロード中」の上に、直近 24 時間に失敗した取得・登録を理由と一緒に出す（閉じられる）。
- **担当**: Claude

## [解決] CLI の 5 時間の上限が戻っても、自動で再開しなかった（根本・急ぎ）
- **経緯**: 2026-11-29、利用者「CLI で起動している Codex などのトークンの制限、5 時間制限などが解除されたら自動再開する機能があるが効いていなかった」。監査ログに自動再開を送った記録（`commander.console.autoresume`）が一度も無かった。
- **原因**: (1) Claude の「resets 2:50am」のような時刻だけの文言を「1 分前より前なら翌日」と読んでいた。送るのは戻る時刻＋猶予 1 分で、そのときに読み直すと翌日へ延び、一度も送れなかった。(2) 見回りは Nexarch のコンソールだけを見ていて、普通のターミナル（`cdterm-*`）で起動した Claude・Codex は対象外だった（上限に当たったのはこちら）。
- **対処**: v0.201。時刻だけの文言は 12 時間より前なら翌日、近い過去は「もう戻った」と読む。普通のターミナルで動く AI の CLI（claude・codex・gemini・opencode。Codex は node なのでシェルの子の cmdline で見分ける）も見回る。止めるときはそのセッションに `@cd-commander-autoresume=off`。試験 `test_commander_resume.py`。（追記）v0.200 の後、普通のターミナルの Claude に 4 回送っても「Resume this conversation?」の確認の画面のまま進まなかった（貼り付けと Enter がまとめて届き、選べない）。v0.202 で、確認の画面では Enter だけを送って「1. Resume」を選ぶ。この Claude（Nexarch の開発のセッション）は 3:21 に自動で再開できた。（追記 2）v0.202 でも、Enter を毎分送って確認の画面が消えなかった。ペインが tmux のコピーモード（画面をさかのぼって読む）のままで、送ったキーをコピーモードが受け取っていた。v0.203 で、送る前にコピーモードを抜ける（`manager._leave_copy_mode`。貼り付け・Enter の両方）。
## [解決] Maya の取得が、自動の再開でも続きから取れていなかった（根本・急ぎ）
- **経緯**: 2026-11-29、利用者「自動再開機能の不具合は直った？」で本番を確かめた。v0.192 で取得を「再開できる Job」にしたが、Hy4-Flash の Maya の取得先に、同じファイルの途中の断片（`.cache/huggingface/download/*/<etag>.<乱数>.incomplete`）が 12 個・81GB 残り、取得し終えたファイルは 0。再開の記録も 23:46 に消えていた。
- **原因**: (1) 取得に使っていた hf の CLI（huggingface_hub 2.4.0）は、途中のファイルをプロセスごとに新しい名前で `wb` で開き、続きから取らない（上流 PR #4228）。再起動のたびに 0 から取り直していた。v0.192 では本番で続きから取れるかを確かめていなかった。(2) Job の自動の再開は 3 回までで、本体の更新の再起動も数えていた。Release が続いて上限に達した。
- **対処**: v0.201。Maya の取得を自前の取得（`hf._download_file`・`.part` を残して Range で続きから・大きさの検証）へ替えた。取得は非同期で走らせ、停止・取り消しが効く（停止・再起動は `.part` を残し、取り消しだけ消す）。hf の CLI が残した続きから取れない断片は、次の取得の始めに片付ける。本体の更新の再起動は Job の再開の回数に数えない（`app/maintenance/restarts.py`。AI チームと共通）。
- **担当**: Claude

## [解決] チームの画面が開くと落ちる（React #310・急ぎ）
- **経緯**: 2026-11-29、チームリーダーへの伝言の E2E を書いたときに、`commander-team.spec.ts` の 27 件中 9 件が main でも落ちると分かった。#731（v0.195）で `TeamView` の早い return の後に `useNavigate()` を置き、読み込み中とそうでないときでフックの数が変わった。
- **状況**: v0.195〜v0.198 の本番で、AI チームの画面が「この画面を表示できませんでした」になり得た。eslint の設定（`eslint.config.*`）が無く、`react-hooks/rules-of-hooks` で止まらなかった。#731 では `commander-team.spec.ts` を流していなかった。
- **対処**: v0.199 でフックを早い return の前へ移した（27 件合格）。（次）eslint の設定を足し、関門で rules-of-hooks を止める。画面のファイルを変えたら、その画面の E2E を流す。
- **担当**: Claude

## [対応中] 走っているチームリーダーへ伝える口が無い（根本）
- **経緯**: 2026-11-29、NewsHub のチームの途中のレビューで要修正（旧行の指紋で主張が落ちる）を見つけたが、走っているチームリーダーへ伝える口が無く、「チームの前提」に書くしかなかった。
- **対処**: v0.199 で `POST /commander/teams/{id}/leader/note` と画面の「チームリーダーに伝える」。チームリーダーは `team_status`・`wait` の `new_notes` で受け取り、読むまで `finish` できない。
- **担当**: Claude

## [対応中] AI チームの調べもの（explore）が遅い（根本・急ぎ）
- **経緯**: 2026-11-28、本番の AI チーム 3 つで、ローカル LLM の調べもの 1 本が 17〜33 分かかった（入力 8〜12 万トークン）。利用者「サーチに時間がかかりすぎじゃない？」。
- **状況**: 動いているローカル LLM は Strata の `qwen-flash-next`（UD-IQ4_XS・**parallel=1**）。「ローカルは同時に 1 つ」の制限が**チームごと**（`teams.local_parallel`・`team_dispatch.blocker`）なので、3 チームの調べものが 1 枚の GPU の 1 枠に並んで互いに待った。Strata は同時の数を増やしても速くならない（実測の記録あり）。比べると Codex のレビューは 40万〜200万トークンを 1〜3 分。
- **対処**:
  1. （済み・設定）3 チームと既定の explore の第 1 を OpenRouter の DeepSeek Flash、予備をローカル LLM にした（本番の Nexarch の設定。2026-11-28）。
  2. （済み・#710）ローカル LLM の同時の数を**チームをまたいで**数える（GPU は 1 枚。`team_dispatch._local_running`）。
  3. （済み・#714 devx S2）調べものの道具の説明に「読むのは必要な範囲だけ（ファイル全体を読み込まない）」を書いた。
  4. （次）ControlDeck の検索（research・knowledge）を担い手に渡して全文の読み込みを減らす（`docs/PLAN-nexarch-team.md` の C）。調べものの速い形（S1）を測ってから入れる。
- **担当**: Claude

## [解決] 本番の更新を AI から動かせない（解決できない → 自動の強制更新で解決）
- **経緯**: 2026-11-28、直しの Release（v0.173〜v0.176）を出しても、本番に入るのは利用者が設定の画面の更新ボタンを押したときか、10 分使われていないときだけだった。Claude が本番の更新の API を呼ぶことは、Claude Code の権限の仕組みで断られた（破壊的・望まれない操作の扱い）。
- **状況**: 直しが本番に届くまで、利用者の操作を待つ。その間、AI チームは古い版の不具合（GLM がローカルの枠を待つなど）のまま動く。
- **対処**: #710（v0.177）。本体の自動の更新を 5 分ごと・使われているときでも適用（既定は入）にした（利用者 2026-11-28「強制的に更新して良い」）。それまでの回避: 直しをまとめて 1 つの Release にする。Release のたびに「更新ボタンをお願いします」と伝える。自動の更新（使われていない時間）にも任せる。利用者が許可の設定を変えれば、Claude から更新を動かせる。
- **担当**: Claude（まとめて出す）・利用者（ボタン）

## [解決] 更新・再起動で、走っている AI チームが中断される（根本）
- **経緯**: 2026-11-28、本番の更新のたびに本体が再起動し、走っていたチームリーダー・担い手が「中断」になった。再開は手動だった。利用者「結構再起動とかされちゃうので、更新された時とかにデータが消えないか心配」。
- **状況**: データ（`data/ai-commander/teams.json`・worktree）は消えない。中断されたチームリーダーは手で「再開」、担い手の仕事は最初からやり直しになる。
- **対処**: #714（v0.179）。起動のときに自動で再開する（30 分に 2 回まで・止めたチームは再開しない）・担い手の仕事を worktree の続きから・teams.json の 1 世代のバックアップ。本番で v0.179 の更新の再起動のあと、ランタイムのチームが自動で再開したのを確かめた（「再起動があったので自動で再開します（30 分で 2 回のうち 1 回目）」）。
- **担当**: Claude（AI チームの成果を確かめて取り込む）

## [解決] 試験 `test_news_catalog.py::test_fetchlog_keeps_200_per_source_and_summarizes` が UTC の朝に落ちる（急ぎ）
- **経緯**: 2026-11-28 の全体テストで落ちた。main でも同じく落ちる。
- **状況**: 試験は「今から 300 分前までの記録」を作って「今日の棒」を見るが、UTC の 0〜5 時は記録の大半が前の日に入るので、今日の棒が空になる。日付の境目で落ちる試験で、本体の不具合ではない。全体テストの関門が時間帯で不合格になる。
- **対処**: #710。試験の「今」を UTC 12 時に固定し、`week_bars(now=)` に渡す。正しくは UTC 0 時 51 分より前に流すと落ちていた（記録は今から 300〜51 分前）。
- **担当**: Claude

## [対応中] AI チームのチームリーダーから、担い手の中が見えない・指示が届かない（根本）
- **経緯**: 2026-11-28、チームリーダーから要望が続いた。実行中の進み具合が空・待ちの理由が無い（v0.175 で直した）。担い手の OpenCode の中で何を待っているか（中のレビュー役の返事など）が MCP から見えない（未）。担当の付け替え・調べものの停止の道具が無い（未）。
- **状況**: チームリーダーは待つしかなく、待ちが長いと止まる（「開発機能を磨く」は blocked で終わった）。
- **対処**: （済み・#715）長い報告の前半が読めない → `read_result(report_text)` で先頭 8000 字と末尾。走っている仕事への note が 409 で届かない → 覚えて、今の実行の後にその指示でもう一度（走っている worktree はコミット・取り込みしない）。（次）仕事の停止・担当の付け替え・担い手の OpenCode の中の状態（最後の出来事）を道具に。
- **担当**: Claude

## [解決] 箱の担い手から worktree の git と依頼の全文が見えなかった（根本）
- **経緯**: 2026-11-28、担い手から「箱の中で brief・git・venv が見えなかった」。
- **対処**: #708（v0.176）。本体の `.git` を読み取り専用・その worktree の分だけ書ける・`.nexarch/` を読み取り専用でつないだ。依存（node_modules・.venv）を worktree へリンクするのは AI チーム「開発機能を磨く」の E。

## [解決] AI チームの配り手が GLM の担い手をローカル LLM と数えた（急ぎ）
- **経緯**: 2026-11-28、GLM の実装がローカル LLM の調べものの終わりを待たされた。
- **対処**: #707（v0.175）。モデルで判定する。

## [解決] チームリーダーの Codex が 1 秒で落ちた（SIGXFSZ）・依頼が 4000 字まで（急ぎ）
- **経緯**: 2026-11-28、本番の AI チームを動かしてすぐ。
- **対処**: #706（v0.174）。出力のファイルだけを見張る。依頼は 20000 字まで。

## [解決] AI チームの担い手に OpenCode の GLM を選べなかった（急ぎ）
- **経緯**: 2026-11-28。
- **対処**: #705（v0.173）。

## [解決] チームリーダーの担い手が全部上限で止まる（急ぎ）
- **経緯**: 2026-11-28、3 チームのチームリーダー（Codex）が同時に 5 時間の上限（99%）に当たり、引き継ぎ先（hard の役割）が空だったので全部止まった。
- **状況**: 回復まで約 2 時間。チームリーダーの引き継ぎ先は hard の役割の chain だけで、既定が空だった。
- **対処**: （済み・設定）3 チームと既定の hard を GLM（予備は Claude Sonnet）にして再開した。（済み・#714 devx A3）既定の役割に、チームリーダーの引き継ぎ先（GLM → 無料 → ローカル）を最初から入れた。本番で、Codex と GLM が上限に当たったチームリーダーが HY4 Flash（無料）へ自動で引き継いで続けたのを確かめた（2026-11-28）。
- **担当**: Claude

## [解決] 箱の担い手が worktree で `npm run build` できない（急ぎ）
- **経緯**: 2026-11-28、ランタイムのチームの画面の担い手（#9）が、箱の中でビルドできずに止まった。担い手の worktree に `node_modules` が無く、あっても箱から見えない作りだった。
- **対処**: devx のブランチ（`provider._worktree_dependency_overlays`）。本体のリポジトリの `frontend/node_modules`・`.venv` の実体を、本体の同じパスへ overlay でつなぐ（元はホストが決め、元は書き換えない。worktree の中のリンクは箱から書き換えられるので信じない）。worktree からは相対のリンクで指す（`team_inputs.share_worktree`）。本物の箱で `npm run build` が通り、元の `node_modules` に書かれないことを確かめた。
- **担当**: Claude

## [解決] 上限が回復しても「引き継ぎ先なし」で止まった仕事が動き出さない（根本）
- **経緯**: 2026-11-28、ランタイムのチームのレビュー 2 件（#7・#8）が、Codex と GLM の上限で引き継ぎ先が尽き（no_handoff）止まった。上限は 30 分ほどで回復したが、仕事は止まったまま。
- **状況**: no_handoff の仕事は、画面の「引き継ぎ先を選ぶ」か、チームリーダーの振り直しを待つ。利用者には「チームが止まっているように見える」。
- **対処**: （済み・設定）レビュー役の予備を GLM → HY4 → ローカルに広げた。devx のブランチ（`team_dispatch.requeue_recovered`）: 配り手の見回りで、一度上限で止まった担い手の回復の時刻が過ぎたら no_handoff の仕事を待ちへ戻す（上限に当たっていない担い手を理由には戻さない）。
- **担当**: Claude

## [解決] チームの画面が「止まった・抜けている・終わったのに 0」に見える（根本）
- **経緯**: 2026-11-28、利用者「今走っている AI チームのプロジェクトがすべて、止まっているか、抜けているか、例えば結合テスト 0 になっているのに開発が終わっているか、エラーで止まっている」（スマホの写真 3 枚）。
- **状況**: 仕事は壊れていなかった。別の仕事でやり直した仕事・使わなかった仕事（レビューが止まりチームリーダーが自分で評価した等）を「取り下げ」にする方法が無く、赤い警告と段の数に残り続けた。チームリーダーが完了しても、要約は残りの段（「統合を進めています」）を言った。Claude が引き取って仕上げたチームは「止まった」のまま残った。
- **対処**: #716。仕事の状態に `dropped`（取り下げ）。チームリーダーの道具 `drop_task`。finish(done) は残りの待ち・止まった仕事を取り下げる。`POST /teams/{id}/close`（完了にして閉じる）。画面は取り下げを段の数・警告・板に入れず、チームリーダーが完了して走っている担い手がいなければ「完了しました」。
- **担当**: Claude

## [解決] 「開発機能を磨く」を開くと画面が落ちる（急ぎ）
- **経緯**: 2026-11-28、利用者「Nexarch の開発機能を磨くを押すとエラーの画面に遷移する」（TypeError: i.remaining.length）。
- **状況**: Claude が足した「完了にして閉じる」が、チームリーダーの結果が無いチーム（Claude が引き取ったもの）で、結果を `{landed}` だけで作っていた。画面は結果に `remaining` がある前提で読んで落ちた。
- **対処**: #719。閉じるは画面が読む形の結果を必ず作る（`teams.result_shape`）。一覧でも欠けた項目を補い、本番に残った欠けたデータも直る。画面も欠けで落ちない。
- **担当**: Claude

## [未対応] 試験 `test_dev_sandbox.py::test_run_nudges_the_same_session_when_a_subagent_wait_stalls` が全体実行でだけ落ちることがある（急ぎではない）
- **経緯**: 2026-11-28、AI アシスタントの「その場で実行」（#720）の全体テストで 1 回落ちた。単独では 2 回とも通る。
- **状況**: 時間に左右される試験と見ている（ほかの試験の負荷で待ちが延びる）。本体の不具合ではない見込み。関門の全体テストが時々不合格になる。
- **対処（次）**: 試験の待ちを、壁時計ではなく偽の時計で進める形に直す。
- **担当**: Claude

## [未対応] モデルの取得・登録の細かな守り（P3。2026-11-28 ランタイムの共通化のレビュー）
- **状況**:
  - 取得先のライブラリのルートが /data1tb・/data2tb の中か確かめていない（管理者の設定値を信じている）。
  - 取得・停止・取り消しは `workflows.edit` で足り、管理者に限らない。
  - `strata_create_instance` の新規選択の検証は、正規化したパスを保存していない（確かめた後の差し替えの余地）。
  - Maya の register-jobs は新規選択の検証を通らない。
  - 同じ名前のファイルが別のフォルダにあると、取得先で衝突する（サブフォルダを落として保存するため）。
- **対処（次）**: 順に直す。急ぎではない（管理者の操作に限られる）。
- **担当**: Claude

## [未対応] 試験 `test_maya_register.py::test_hy4_bigger_sizes_need_the_shared_ngram_placed_or_linked` が全体実行でだけ落ちることがある（急ぎではない）
- **経緯**: 2026-11-28、目録の Maya の取得の直し（#726）の全体テストで 1 回落ちた。単独では 2 回とも通り、main でも通る。
- **状況**: ほかの試験の状態（Maya のフォルダ・覚え）に左右される見込み。本体の不具合ではない見込み。
- **対処（次）**: 試験の前提（Maya の置き場・probe）を試験の中で固める。
- **担当**: Claude

## [解決（回避）] AI チームの作業場所の依存（.venv）を外へのリンクにすると、箱から見えない（根本）
- **経緯**: 2026-11-28、NewsHub のチーム（CodeDEV/NewsHub-measurement）。Claude が作業場所の `.venv` と `frontend/node_modules` を元のリポジトリへのリンクにしたところ、箱（podman）の中からリンク先が見えず、チームリーダーが「試験の Python の環境が壊れている」と利用者に質問した。
- **状況**: 箱は作業場所だけをつなぐので、外を指すリンクはたどれない。ホストが自動でリンク先をつなぐ作りにすると、箱の中の AI が作ったリンク（例: 鍵のフォルダ）までつないでしまうので採らない。
- **対処**: チームの作業場所には、依存を外へのリンクで置かない。venv はその作業場所の中に作る（今回はチームが `./hub.sh setup` で作り直した。利用者が取得を了承）。git の worktree の担い手は、従来どおり本体の依存を overlay で見る（`provider._worktree_dependency_overlays`）。
- **担当**: Claude

## [対応済み] 確認のコマンドの誤りで、担い手が直せないまま再挑戦を繰り返す（根本・急ぎ）
- **経緯**: 2026-11-29、本番のチーム t28316bd5 の仕事 #2。リーダーが書いた確認が `env -u CONTROL_DECK_CONFIG ./deck.sh test backend/tests/...` だった。`deck.sh test` は `backend/` へ cd してから pytest を呼ぶので、`backend/tests/...` は「ERROR: file or directory not found」（pytest の終了コード 4＝使い方の誤り）。**コードは正しかった**のに、担い手（HY4 Flash）は確認のコマンドを変えられず、「自動で再挑戦 2 回 → blocked → リーダーが『もう一度』」を 4 巡（実行 24 回・約 17 分）繰り返した。モデルの能力ではなく仕組みの問題。
- **原因**: (1) `deck.sh test` が `backend/` を前置きした引数を受けられなかった。(2) 確認の失敗を、コードの不合格と確認のコマンドの誤りに分けていなかった（どちらも担い手へ再挑戦させた）。(3) 前回と同じ失敗かを見ず、同じ指示で再送を重ねられた。(4) 担い手が確認のコマンドを変えられないのに、リーダーにも確認を直す道具がなかった。
- **対処**:
  - `deck.sh test` は引数の先頭の `backend/`（`./backend/` も）を外す。確認を組む側（`teams.normalize_check_command`。`teams.clean_checks`・リーダーの `clean_checks`/`valid_check`・実行時）でも同じに揃える。
  - `team_checks.classify_failure`: 終了コード 126・127、pytest/deck.sh 系の 4・5、出力の「file or directory not found」「command not found」、コマンド自身の「<実行ファイル>: ... No such file or directory」は「確認のコマンドの誤り」。担い手へ再挑戦させず blocked（`blocked_reason=check_command_error`）でリーダーへ渡し、履歴に「確認のコマンドの誤り（コードの不合格ではない）」と出す。
  - リーダーの新しい道具 `fix_checks`（確認の誤り・同じ失敗の繰り返しで止まった仕事／確認待ちの仕事だけ）で確認を直して確かめ直せる。`team_status`・`wait` の結果に `blocked_reason`・`blocked_note`・`checks_result.kind` を添える。
  - 失敗の指紋（`team_checks.fingerprint`: コマンド・終了コード・出力の末尾の数字を除いた要点）が前回と同じなら、残りの再挑戦を使わず blocked（`same_failure`）。リーダーの「もう一度」（`delegate` の note）も、同じ指紋が 2 巡続き指示も前回と同じなら、「同じ失敗が続いています。指示か確認を変えてください」を返し再送しない。
  - 本当の不合格（指紋が違う）で再挑戦が尽きたら、一度だけ hard の役割の候補の順で今の担い手より前のもの（載っていなければ最初の使える候補）へ格上げ（`_stronger_member`）。`local_only` はローカルの候補だけ・回復待ちの候補は使わない。
- **試験**: `backend/tests/test_commander_team_check_errors.py`。
- **担当**: Claude

## [対応中] 外部スキルの取得が外への出口の関所とルートマップを通っていない・取り込む前の検査が無い（根本）
- **経緯**: 2026-12-01、スキルの仕組みの設計（`docs/design-skill-system.md`）の棚卸しで分かった。`backend/app/skills/registry.py` の `_clone_git` は `git fetch` を subprocess で直に呼び、`web_collector/egress`（`pinned_client`）を通らない。ルートマップにスキルの取得・担い手への渡しのルートが無い。取り込みの検査は「symlink が無い・SKILL.md がある・commit が一致」だけで、置いた後の書き換えも分からない（中身のハッシュを覚えていない）。
- **状況**: いま外から取るのは目録に固定した 1 本（blender-skills・commit 固定）だけで、利用者が URL を足す口は無いので、直ちに害は無い。利用者が自由にスキルを足せるようにする前に直す必要がある。
- **対処**: 設計書の段 1（取得を `pinned_client` へ・隔離の置き場・静的な検査・ハッシュの記録・ルートを地図へ）。検査の試作と比較は `tools/skill-scan-proto/`・`~/ControlDeck-評価/2026-12-01-スキルの事前検査の試作.md`。
- **段 1 の対応（2026-12-02）**: `_clone_git`（git の subprocess）をやめ、`skills/fetch.py` が GitHub の commit 固定の tarball を `egress.pinned_get_sync`（宛先は github.com → codeload.github.com だけ・リダイレクトの各段を検査・上限 80MB）で取る。ルート `skills-fetch` を地図へ載せた（`./deck.sh route-verify` 合格）。取り込んだものは隔離の置き場（`<data>/skills/quarantine/`）へ置き、静的な検査（`skills/scan/`）の後で管理者が許可するまでスキルの置き場へ入れない。導入後は中身のハッシュ（全ファイルのパス＋SHA-256）を記録し、`enabled_paths` が渡す前に照らして、合わなければ自動で無効にする。試験は `backend/tests/test_skill_scan.py`。
- **残り**: ローカル LLM の読み取り・箱での試し（段 2）、書庫の中の検査（段 2）、利用者が足す URL・フォルダ（段 3）、導入済みの再検査（段 7）。このPR より前に入れたものはハッシュの記録が無く「記録なし」と出る（無効にはしない。入れ直すと記録される）。
- **担当**: Claude


## [対応済み] 自動更新（強制）が動いている Job を待たず、端末から送った本の取り込みが再起動で消えた（急ぎ）
- **起きたこと**: 2026-12-04 14:00 に端末から送った本の PDF（45MB）の取り込み Job が、14:06 の自動更新の再起動（v0.283）で中断され、送ったファイルも捨てられていて再開できなかった。
- **原因**: 本番の `updates/auto.json` に `force` の項目が無く、既定の `force=True`（2026-11-28 利用者「使われている時でも更新する。既定 On」）が効いた。`auto_update.tick` の force の枝は `busy_reasons`（Job を見る）より前で更新を始めるので、実行中の Job を見ていなかった。取り込みの finally は再開の有無にかかわらず `upload.discard` していた。
- **対処**: 強制でも Job（queued・running）がある間は待つ（`auto_update.job_reasons`）。本・PDF・規格（PDF）の取り込みを Job 基盤の再開に載せ（`knowledge/ingest_resume.py`）、端末から送ったファイルは終わるまで消さない。

## [対応済み] Nexarch のチームリーダーが担い手の Add-on の道具（MediaForge など）を知らず、「道具が無い」と終わる（根本）
- **経緯**: 2026-12-09、ChaosDiving の素材生成の試験 1 回目。「MediaForge で画像を生成する」依頼をリーダー（Codex）が受け、自分の道具一覧（`LEADER_TOOLS`＝Nexarch の MCP と読むだけ）に無いことから「道具が無い・呼べない」と記録し、担い手に呼ばせずに終わった。依頼文に「担い手に実際に呼ばせて」と書いた 2 回目は、担い手（OpenCode）の Code Mode から `tools.controldeck_addons.media_sprite_generate` を呼べて成功した。
- **原因**: 書ける担い手の会話には ControlDeck の MCP（`controldeck_addons`＝Add-on の道具。`team_runner.tools_mcp_for`）が付くが、リーダーへ渡す説明（`team_leader.PROMPT`）にそのことが書かれていなかった。リーダーは自分の一覧だけを世界の全部と見なす。
- **対処**: `team_leader.worker_tools_note` が、橋が実際に渡るとき（`tools_mcp_for` が非 None＝作成者あり・MCP の口あり）に限り、リーダーの説明へ「書ける担い手には Add-on の道具が付く・無くても担い手に呼ばせる・explore／review は書く道具を断られる」と、道具の名前（最大 12 件）を足す。橋が無いときは何も足さない（コンテキストを増やさない）。
- **試験**: `backend/tests/test_commander_team_capabilities.py`（`test_leader_prompt_tells_about_worker_addon_tools_only_when_bridge_mounts`・`test_worker_addon_tool_names_are_capped_and_failure_safe`）。
- **担当**: Claude

## [対応済み] 長い OpenCode の回が自動更新を何時間も待たせる・DB では「止まった Job」に見える（誤診を含む）
- **経緯**: 2026-12-18、Job `eb98c43e3ab5`（chat.completion・「OpenCode: Go」）が running のまま残り、自動更新（v0.396〜0.399）が「実行中の Job」で待った。DB の `events_json` は作成時のまま・`updated_at` も動かず、「11 時間止まった」と見えた。2026-11-17 にも同じ型（queued で 2 時間）があった。
- **調べた結果**: (1) **DB の時刻は UTC、journalctl は JST**。Job の作成 `2026-12-17 23:01 UTC` は 12/18 08:01 JST で、実際に止まっていたのは 08:18〜09:53 JST の約 1 時間半（待ちのログは 08:18 に始まる）。11 時間ではない。(2) ControlDeck 本体は再起動していない（main PID 827070 が 12/18 09:54 の更新まで同じ）。23:01 の Noesis 再起動・メモリ不足は JST 12/17 の出来事で、この Job（08:01 JST 開始）より前。(3) Job は実際に動いていた（イベント約 13000 件・生成 52000 トークン）。終わりの 7 分前から shell の道具（chromium の取得）が返らず、その間イベントが無かった。interrupt でその道具が failed になり Job が閉じた。(4) DB が「空・動かない」に見えたのは、`job.log` だけを呼ぶ Job（OpenCode のチャット）は `set_progress` を呼ばず、心拍（15 秒）が `control.heartbeat_at` しか更新しなかったため。実行中は `events_json`・`updated_at` が作成時のままになる。
- **原因**: 「送信が失敗した」「再起動で消えた」ではなく、(a) 長い（1 時間以上の）回・返らない道具が正当に自動更新を待たせる、(b) 終わりの知らせを取りこぼしても `run_turn` は接続が生きている限り `__tick` で待ち続け、`reconcile`（serve の動いているセッションとの突き合わせ）は裏の子を待つときと再接続のときしか呼ばれない、(c) DB から止まりが見分けられず、待ちの理由が「実行中の Job」だけで何が待たせているか分からない。
- **対処**: `jobs/service.py` の心拍が、イベントが増えていれば DB へ全部写す（`db_event_sequence`）。`chat_server.run_turn` はイベントが 5 分無く serve が動いていると言わなければ終えて閉じる（`SILENT_RECONCILE_SECONDS`）。`auto_update.reap_stalled_chat_jobs`（安全網）: 更新を判断する各回に、serve が「動いていない」と答え 10 分以上イベントが無い chat.completion だけを閉じる。serve が「動いている」と答える回は、どれだけ無音でも閉じない・interrupt もしない（利用者の会話を止めない）。許可・質問の答え待ち・状態不明・プローブの無い Job・他の種類の Job も閉じない。待ちの理由は Job の名前・経過・最後の動きからの時間つき。診断「止まったように見える Job」（1 時間以上イベントなしで要対応）。
- **試験**: `backend/tests/test_stalled_chat_jobs.py`。
- **残る危険**: 動いているが返らない道具（今回の取得）は自動では止めず、更新は待ち続ける（診断の「要対応」と待ちの理由の経過で人が気づく）。
- **担当**: Claude

## [対応済み] GitHub API の認証なし上限（1 時間 60 回）を使い切り、更新の確認が一斉に失敗した（急ぎ）
- **経緯**: 2026-12-19 0 時ごろ、`./deck.sh release-check` が 7 件不合格（本体の更新の確認・Add-on media-forge/sonic-forge/tale-forge の Release・Strata/Maya-S/Sly-Radiance の更新の確認がいずれも EgressHttpError）。`api.github.com/rate_limit` は remaining 0/60 で、約 3 分後に戻った。
- **状況**: 本番の自動更新・Add-on の確認・ランタイムの確認・v0.405 の音声（ASR・TTS）の更新の確認が同じ 60 回を分け合っていた。使い切ると更新の確認が黙って失敗し、利用者には「更新なし」と見えうる。残りも原因も、どこにも出なかった。
- **調べた結果**: GitHub の文書は「304 は上限に数えない」のは **認証つきの場合だけ**。認証なしで実測すると 304 でも remaining が 1 減った。よって ETag だけでは認証なしの節約にならない。
- **対処**: api.github.com への問い合わせを `web_collector/github_api.get_sync` の 1 か所へ（本体・Add-on・Strata・Maya-S・Sly-Radiance・音声・スキル取得・Companion）。同じ URL の返事をディスクで使い回す（認証なし 10 分）・ETag で再確認・残りと戻る時刻を記録・使い切ったら通信せず「GitHub の問い合わせの上限に当たりました。HH:MM に戻ります」と名前つきで失敗（古い返事があれば 6 時間まで凌ぐ）・設定「GitHub のトークン（任意）」があれば Authorization（上限 5000）。release-check は使い回しをせず原因を表示。診断「GitHub の問い合わせの上限」。
- **残り**: async の経路（llama の release_assets・ニュース・調査・data_api）は未統合（使い回しは各自。残りの記録に載らない）。
- **試験**: `backend/tests/test_github_api.py`。
- **担当**: Claude

## [対応済み] Job が無いのに発言が generating のまま残り、画面が生成中のまま・OpenCode の会話へ送れなくなる（根本・急ぎ）
- **経緯**: 2026-12-19〜20 本番。発言 `8d8c2717bf094c91`（job `1d20f8feade6`・22:15 開始）と `67a31ef4a0f34ea7`（job `ae5241fe4bc2`・23:25 開始）が generating のまま残り、「OpenCode が作業中です。終わるか止めてから送ってください」で送れず、子エージェントの行も running のままだった。
- **調べた結果（journal・DB・状態ファイル）**: (1) 1 件目: 22:42:32 に watchdog が再起動し、22:42:38 に `recover_on_startup` が「1 件の実行中ジョブを interrupted としてマーク」した。**Job の行だけを interrupted にし、発言（ChatMessage）は触らない**。再開の記録（chat_resume）は v0.422 から作られるため、v0.421 で始めた回には無く、以後の再起動（22:44・22:51・23:12）でも誰も締めなかった。(2) 23:11:13 に reap_idle が使われていない serve（8064bc0d88e7）を止めた（`_active` が空）。(3) 2 件目（23:25 開始）はこの本体の再起動（23:12）より後の回で、本体は 00:05 までそのまま動いており、DB の job 行は heartbeat で更新され続けた（`chat_servers/8064bc0d88e7.json` の last_used も 00:04 に更新）。つまり 2 件目は「Job が消えた」のではなく、serve が 23:25〜26 に起こし直された後の回が **イベントも終わりの知らせも来ないまま動き続けた**可能性が高い。run_turn の黙っている間の確認（reconcile）は `ChatServerError` を握り潰して戻るだけで、serve に届かなくなっても永久に待った。断定はできない（その時の serve の内部は残っていない）。(4) 手で canceled にした発言が generating に戻っていた: 生きた Job の途中保存（checkpoint）が status を無条件に generating で書き戻す。
- **原因（直したもの）**: ① 起動時の回復が Job の行しか直さず、発言が孤立する。見張りが無い。② `ensure()` の版の違いの作り直しが、`_busy()`（発言の meta の server_key を見る）だけで判定しており、回の途中・始まる直前（ensure から run_turn の間は meta にも `_active` にも出ない）に作り直せた。応答しない serve もすぐ作り直した。③ run_turn の reconcile が届かない状態を数えず、永久に待つ。④ checkpoint が締められた発言を生成中へ戻す。⑤ Job の終わり方のどれかで発言の確定が漏れても、最後の砦が無い。
- **対処**: `chat_persist.settle_orphans`（Job が生きていない generating を interrupted にし、running の道具・待ちの許可も終わらせる）。`chat_resume.sweep_orphans`＋`orphan_watch_loop`（起動時と 60 秒おき。定期は 2 回続けて孤立したものだけ締める。再開の記録があれば自動再開の流れ `_handle` へ渡す＝設定・確認待ち・回数の上限はそのまま）。送信の断り（「作業中です」）は Job が死んでいれば締めて送れる（生きていれば従来どおり 409）。WS の購読は Job が無く generating なら締めて interrupted を返す（画面が完了と読み違えない）。`run()` が Job の終わり（例外・キャンセル・戻り）で発言が generating なら確定（`_settle_after_job`）。checkpoint は締められた発言を戻さない。`ensure()` は回の途中（`_active`）・直近 120 秒に使われた serve を版の違いで作り直さず、応答しない serve も回の途中なら 3 回確かめ直す。run_turn は serve に 3 回続けて届かなければ failed で終える。診断「孤立した生成中の発言」を追加。
- **試験**: `backend/tests/test_chat_resume.py`（孤立の見張り・起動時・生きた Job・猶予・送信の断り・Job の終わりの確定）、`test_opencode_chat_server.py`（回の途中は作り直さない）。
- **残る危険**: 2 件目の「動き続けた回」の真因は断定できていない。run_turn が届かなさを検知して終える安全網を足したが、serve に届くのに終わりが来ない型は従来の reconcile（5 分）のまま。
- **担当**: Claude

## [対応中] 守る資料の関所（段 A 済み・段 B が残り）（2026-12-20）
- **経緯**: 配線の統廃合の棚卸し（D-protection）で、守る資料の判定が約 12 か所・「ローカルか」が 7〜8 通りに散っていた。段 A で `access_gate`・`caller_tier`・`access_rules.json` に集めた（docs/PROTECTED-KNOWLEDGE-ROUTES.md）。
- **残り（段 B）**: ① `intake.KIND_RULES`・`protected_for` を判定シートへ一本化（K2）② `prohibited` の埋め込みの作り直し ③ Noesis の金庫（`include_vault`）をローカルへ ④ 規則の表の画面 ⑤ `knowledge/hub_expand` が守る資料集の問いを語の広げのため Noesis へ送る（本文でなく問い。検索語は検査しない決まりなので緊急ではない）⑥ 本番の既存文書へ印を付ける移行（`./deck.sh access-gate-migrate --apply`）⑦ Deep Research が守る資料を読んだ会話へ自動で鍵を付ける（今は実行の残りを秘密のスコープにするまで）⑧ 特許の画面の取り込みが付ける `patent_idea` の範囲（公報・論文を全部「自分の案件」にしてよいか、利用者の確認）。
- **担当**: Claude

## [対応済み] 登録だけの Add-on がオプション機能で未導入に見え、「導入」で別の版が重なる（2026-12-27）
- **経緯**: 自前の常駐を `./deck.sh register` のように拡張機能へ登録して使っている Add-on に、設定の「オプション機能」が「導入」を出していた（2026-12-27 利用者「導入されているはずなのに、ボタン出てるよ」）。
- **原因**: release-bundle の導入済みの判定が、この画面から入れた置き場（`data/features/<id>/current`）だけを見ていた。拡張機能の登録は見ていない。
- **押したときに起きたはずのこと**: 配布の版を取得し、同じ口の別サービスを作る。導入後の応答の確認は既に動いている方が答えて合格になり、登録が配布の版で上書きされる（実際には押していない）。
- **対処**: 登録があり `current` が無い物は「この画面の外で動かしています」として導入済みに数える（`registry._outside_addon`）。導入・有効化・無効化・更新・削除はここでは断り、「拡張機能」の面へ案内する。`current` が壊れているだけの物は、今までどおり再導入で直せる。
- **診断を足さない理由**: 入口で断るので同じことは起きない。つながらないときは今までどおり「要対応」と理由が出る。
- **試験**: `backend/tests/test_outside_addon_feature.py`・`frontend/e2e/feature-outside.spec.ts`。
- **担当**: Claude
