# 診断の一覧

異常を見つけたら、同じものを次に見つけられるようにここへ足す（決まりは `AGENTS.md` の
「不具合・診断・テストの決まり」）。仕組みは `backend/app/diagnostics/`、画面は「診断」、
AI へは MCP の道具 `control_deck.diagnostics` と「AI 用レポートをコピー」。

## 常駐の記録（`recorder.py`、軽いものだけ）

| 何を見つけるか | どう見るか | きっかけ（根拠） |
|---|---|---|
| 警告・エラー | WARNING 以上のログを traceback つきで記録（同じ内容は 1 分 20 件まで） | 落ちた後に手掛かりが journal に埋もれる |
| Deep Research の欠け（書けなかった章・固定の計画）と、断られた出力の形 | 上の「警告・エラー」に、書けなかった章の題と理由（`deep_research`）、途中で終わった章、計画を作れず固定の検索語にした理由、充足の評価に失敗した理由、LLM が JSON Schema を 4xx で断り形を緩めて送り直したこと（`runtime_provider`。同じ相手・形・理由は 1 回）が出る。問いの本文は入れない | 2026-12-23 Mac の実測: 6 章中 3 章が空のまま検証を通り、計画は schema の `uniqueItems` を断られて毎回固定になっていたが、どこにも出ていなかった |
| 応答の詰まり（画面が遅い） | event loop が 1 秒以上返らないとき、loop の外の thread から塞いでいた関数の stack を撮る | 2026-11-17 会話履歴の読み込みが遅い。複数の API が同時に返る＝loop が塞がれていた |
| 遅い API | 要求ごとの所要時間、2 秒以上を記録、API ごとの p50/p95 | 同上 |
| 画面側の時間（携帯で遅い） | AI アシスタントを開いてから一覧・会話の取得・描画までの時間と、その間の API の時間（往復・待ち・大きさ）を画面から送る（`lib/clientTiming.ts`、`POST /diagnostics/client`）。レポートの「画面側の時間」に p50/p95 | 2026-11-17 会話の読み込みが遅い。サーバー側は 2 秒未満・詰まり 0 で、通信か描画かを分けられなかった |
| 画面の寸法（iPhone で上下が切れる） | 開いたとき・寸法が変わったときに、報告される高さ（innerHeight・visualViewport）、画面の実寸、Safe Area、殻と入力欄の位置を送る。レポートの「画面の寸法」に新しい順 | 2026-11-17 ホーム画面アプリで下が切れる。「100vh が縮む」前提の修正（#428）で直らず、実機の値で原因が分かった（WebView 自体が 59 短くなる。screen 932 / inner 873） |
| メモリ不足の前触れ | 30 秒ごとに空き・swap・VRAM・RSS 上位と unit。空きが少ないときの上位を記録 | 2026-11-16 Strata が 65〜67GB で OOM、何が重なったかが残っていなかった |
| Nexarch の実行の固まり（出力も CPU も動かず止めた） | 担い手・リーダーの実行が 30 分出力せず CPU も動かないとき止めて続きからやり直し、監査 `commander.team.stalled`・チームの `stall_total`・timeline に残す。診断レポートの「Nexarch の固まり」 | 2026-11-29 更新でチームの実行が固まり、打ち切りの 2〜6 時間まで止まって見えた |
| Strata の起動の段ごとの時間 | 起動のたびに、段（準備・launch・確認・仕上げ）の秒・launch ログの各行が出た時刻・メモリの空き（開始と終了）・失敗時のログの末尾を `data/runtimes/strata/start-timings.jsonl`（最新 100 件）へ。`GET /models/strata/start-timings`、診断レポートの「Strata の起動の段ごとの時間」。調停役が起動中のモデルを待っている間は `swap_scheduler` の status の `waiting_for_start` | 2026-11-29 launch が 37 分かかったが、Strata のログが消えて何を待ったか分からなかった |
| チームの板（teams.json）の破損からの復元 | 読み込みのときに teams.json が壊れていたら 1 世代前の teams.json.bak から復元（両方壊れていたら空として扱う）。復元・喪失を `teams_store_recovered` として記録し、WARNING ログも出す（レポートの「警告・エラー」へ出る） | 2026-11-28 利用者「PC の再起動や更新のときに、途中から再開できるように。データが消えないか心配」。tmp → os.replace は原子だが、壊れたときに前の状態へ戻れる根拠を残す |
| 取り込んだファイルのマルウェア検査 | 取得の後・登録の前に毎回、形・ハッシュ・ClamAV（あれば）を検査し、結果を `data/security/malware-scan.jsonl`（最新 300 件）へ。危険なら隔離（`<ライブラリ>/.quarantine/`）して登録しない。自己診断「マルウェア検査」（30 日以内に隔離があれば warn）・`GET /diagnostics/malware-scan`・診断レポートの「マルウェア検査」（最後の検査・見つかった物） | 2026-12-05 利用者「最近ウィルスとかあるから、マルウェア混入チェック機能をつけて」。設計は `docs/design-malware-scan.md` |

## 負荷の記録（`load.py`・`loadstore.py`・`procstats.py`、長く残す）

「今後の最適化につなげたい」（2026-11-29 利用者）ための常時の計測。新しい集め係は作らず、既存の
`MetricsCollector`（2 秒ごと）の標本に /proc の指標を足し、1 分ごとに平均・最大へ集計して
`data/diagnostics/load.sqlite3`（SQLite・WAL）へまとめ書きする（1 分 1 回・1 行は zlib で約 1.5KB）。
保持は設定 `monitoring.load_minute_retention_days`（既定 14 日）・`load_hour_retention_days`（180 日）・
`load_max_mb`（200MB。超えたら古い 1 分の行から間引く）・`load_history`（切るなら false）。
終わった 1 時間は 1 時間の行へ畳む（1 分の行を消しても 30 日・180 日の表示は 1 時間の行で出る）。
指標の名前は平らな文字列（`cpu.percent` など）で、足すときは `load.py` の `_sample` に `add(名前, 値)` を 1 行足すだけ。
取れない環境（PSI が無い・権限が無い）の指標は出さない（None を溜めない）。

| 指標 | 内容 | 間隔 | 保持 |
|---|---|---|---|
| `cpu.percent` / `cpu.core_max` / `cpu.iowait` | 全体・コアごとの最大・iowait（%）。/proc/stat の差分 | 2 秒 | 1 分 14 日・1 時間 180 日 |
| `cpu.load1/5/15` / `cpu.freq_mhz` / `cpu.temp_c` | load average・周波数・温度（collector の値） | 2 秒 | 同上 |
| `psi.cpu_some/full` / `psi.io_some/full` / `psi.mem_some/full` | /proc/pressure の avg10（詰まりの度合い、%） | 2 秒 | 同上 |
| `mem.used_pct` / `mem.used_gb` / `mem.available_gb` / `mem.swap_used_gb` | 既存 `net_memory`（正味）・available・swap | 2 秒 | 同上 |
| `mem.swap_in_bps` / `mem.swap_out_bps` / `mem.major_faults_ps` | /proc/vmstat の差分（byte/秒・回/秒） | 2 秒 | 同上 |
| `disk.<dev>.rd_bps/wr_bps/r_iops/w_iops/busy_pct/await_ms` | /proc/diskstats の差分（物理ディスク全体だけ）。io が無い間は await を出さない | 2 秒 | 同上 |
| `disk.total.*` / `net.rx_bps` / `net.tx_bps` | collector の合計 | 2 秒 | 同上 |
| `disk.mount.<名前>.free_gb` / `used_pct` | `/`・`/data1tb`・`/data2tb`・`/data`（同じデバイスは 1 度だけ） | 30 秒 | 同上 |
| `gpu.util` / `vram_used_gb` / `vram_pct` / `temp_c` / `hotspot_c` / `power_w` / `clock_mhz` | 既存の GPU provider の値（取れるものだけ） | 2 秒 | 同上 |
| `grp.<組>.cpu/rss_gb/rd_bps/wr_bps` | 組（controldeck・llm・opencode・noesis・browser・addon・other）ごと。CPU は 1 コア = 100%。/proc/<pid>/stat・io・cgroup だけ（コマンドラインは読まない） | 10 秒 | 同上 |
| `svc.<サービス>.cpu/rss_gb/rd_bps/wr_bps` | systemd の unit（無ければプロセス名）ごと。1 分ごとに CPU 上位 8・RSS 上位 8 だけ残す（1 時間の行では、載っていない分は 0 として平均） | 10 秒 | 同上 |
| `app.loop_lag_ms` / `app.loop_stalls` / `app.slow_requests` | event loop の遅れ・1 秒以上の詰まりの回数・2 秒以上の遅い要求の数（1 分あたり） | 2 秒 / 1 分 | 同上 |
| `app.llm_busy` / `app.llm_tps` | ゲートウェイの LLM の同時要求数・生成中の合計 tok/s（`live_stats.activity()`。生成中だけ平均する） | 2 秒 | 同上 |
| `home.<区画>.computes` / `.reused` / `.compute_ms` | ホームの要約の区画ごとの、計算した回数・使い回した回数（1 分の合計）・計算 1 回の所要 ms（平均・最大）。区画は runtimes・apps・attention・jobs・cloud・news・addons・host。読まれた区画だけ出る | 要求ごと / 1 分 | 同上 |
| `self.cpu_pct` / `self.write_kb` | 計測自身の CPU（thread 時間 ÷ 経過、%）と 1 分の書き込み | 1 分 | 同上 |
| 出来事（`events` 表） | `restart`（本体の起動）・`model_start` / `model_stop`（LLM の unit の出現と消失）・`job`（20 秒以上かかった Job。始まりの時刻） | 起きたとき | 180 日 |

- API（管理者だけ）: `GET /diagnostics/load?hours=&prefix=`（折れ線用。点は最大約 300 に畳む）、`/load/summary`（平均・p95・最大・詰まりの多い時間帯・組の上位）、`/load/export?hours=&format=csv|json&step=minute|hour`（監査 `diagnostics.load_export`）。
- 画面: 診断の「負荷の記録」（1 時間・24 時間・7 日・30 日）。普段は要約 4 つと CPU・PSI のグラフ・組の上位 3 つ。メモリ・ディスク・GPU のグラフ、サービスごとの内訳、出来事の一覧、書き出し、計測自体の負荷はエキスパートで開く。出来事は縦線。
- LLM の使われ方（2026-12-01・`models_mgmt/llm_trace.py`）: 呼び出し元ごとの回数・トークン・時間・待ち・載せ替え、ゲートウェイの鎖の段ごとの時間（p50・p95）と 1 要求の中の `list_instances` の回数、アイドル解放の影（伸ばすべきだったか・解放の後の読み直し）を負荷の記録の `llm.*` に 1 分ごとのまとめで残す。読み出しは `GET /diagnostics/llm-usage?hours=` と診断レポートの「LLM の使われ方」。`llm.` は既定のグラフには出さない（`/diagnostics/load?prefix=llm.`）。
- レポート: 直近 24 時間の要約（各項目の平均・p95・最大、詰まりの多い時間帯、負荷の上位の組・サービス、計測自体）が「負荷の記録」の節に入る。MCP の `control_deck.diagnostics` は同じレポートを返すのでそのまま読める。
- 見方: PSI の `some` は「待たされたタスクがある時間の割合」、`full` は「全タスクが止まった割合」。メモリの `full` が上がる・`io_some` が長く高い・swap out が続くときは詰まっている。CPU 使用率が低いのに遅いときは PSI と iowait を見る。
- 計測の負荷（2026-11-29 実測）: 計測自身の CPU 0.13〜0.16%、書き込み 8〜16KB/分。詳細は `implementation-status.md`。`self.cpu_pct` / `self.write_kb` で常時見える。

## journal から抜き出すもの（`journal.py`、開いたときに読む）

| 何を見つけるか | どう見るか | きっかけ |
|---|---|---|
| 本体の再起動と理由 | systemd の記録（watchdog / 終了処理の詰まり / OOM / 異常終了 / 更新 / 手動）。止める指示の後の watchdog は「終了処理の詰まり」 | watchdog に落とされた回数と理由が分からなかった。2026-11-17 の 5 回はすべて終了処理の詰まりだった |
| 常駐の異常終了 | control-deck-* / cdapp-* / cd-* の Failed / OOM / Watchdog | 並べ替えのモデルが 2 日で 51 回落ちていたのに誰も気づかなかった |
| OOM で強制終了されたプロセス | カーネルの OOM killer の記録（プロセス・RSS・unit） | 2026-11-16 Strata の OOM |
| Mac での同じ 3 つ | journal の代わりに、再起動は本体が残した起動の時刻だけ（理由は分からない）、常駐の異常終了は launchd の状態（諦めた印・起動し直した回数と終了コード）、メモリ不足は OS の記録 `/Library/Logs/DiagnosticReports/JetsamEvent-*.ips` から（機械全体の不足だけ。記録を読めない利用者では「この機械では記録を読めません」と出す） | 2026-12-28 Mac でも `journalctl -k` を起動しようとし、黙って「なし」になっていた。隔離の中の本体では `launchctl list` も失敗し、異常の検査が空だった |

## 自己診断（`selftest.py`、押したときだけ）

DB の quick_check、ディスク、メモリ、詰まり、失敗した unit、ローカル LLM、画面の build、必要なコマンド、
メトリクス収集。backend のテストもここから流せる（本番のデータと機械全体の常駐に触らない設定）。

| 何を見つけるか | どう見るか | きっかけ |
|---|---|---|
| 試験の残りのプロセスがある | 作業場（wt-*）の中で起動から 1 時間より古い noesis.cli run・pytest を数と RAM で出す（本番の Noesis は対象外）。片付けは設定 → サーバーモード | 2026-12-03 試験が起こした noesis.cli run が約 2.6GB 残っていた |
| 調査の主張と判定・根拠の紐付けが抜けている | 調査の件数・主張の数・根拠のある主張・ID のある主張・判定の内訳（7 値＋未検証 not_checked）・未判定の数を出し、判定の付かない主張・ID の無い主張・主張 0 件の調査を警告（`knowledge/research.diagnose`） | 2026-12-03 利用者「エビデンスの確認と紐付けデータの保存は重要」。文字列の近さの結び付けと先頭 200 件の打ち切りで判定の無い主張が黙って残った |
| 生成の証明（require_provenance）を取れない Strata の登録モデルがある | 有効な登録ごとに、Strata の起動の記録（launch/cd-<alias>.json）から対象のファイル・エンジンを解決できるかを読むだけで確かめ、解決できないものを警告（selftest「生成の証明（Strata）」。未起動は警告にしない） | 2026-12-19 TaleForge の local_only＋provenance が、旧 qwen 以外の系列（Qwen4 ほか）では常に 502 になり「LLM が応答しません」と見えた |
| Strata 本体の目録を読めず、手の表へ戻っている | 直近の読み取りの失敗の理由（時間切れ・命令の失敗・形の違い）が残っていれば警告（selftest「Strata の目録」。読み直しはしない） | 2026-12-26 Strata が目録の行ごとに `rocminfo` を呼び直し（続けて呼ぶと 1 回約 1 秒）、読み取りが 90 秒で時間切れになっていた。画面には手の表が出るので気づけなかった |
| GPU の受け入れが永久に通らない形になっている（下限が総量を超える・GPU を使わないモデルの予約が GPU を塞ぐ・載っていないモデルの lease が残る） | 登録の各モデルの要求を作り、下限と総量・CPU だけのモデルの予約を読むだけで比べる（selftest「GPU の受け入れ」） | 2026-12-19 空の GPU で Qwen4・Maya が「GPU resource admission failed」で 5 分ごとに 503（見積り 31.8GiB・総量 31.9GiB・bge-m3 の 1.08GiB の予約） |
| 表に、資料の文に無い値・別の対象の値が入る | 偽物の資料と返事で、値の検査（research_compare.read_values）を毎回確かめる。指した文に無い値か別の対象の値が残れば不合格（selftest「表の値の検査」。外へ出ない） | 2026-12-18 LLM が値を書くと作り話が表に入る危険があるため、検査を関門にした。2026-12-25 抜き書きの照合から、文の番号と値の検査に替えた（実験のセルの 80 回を製品の寿命として載せた） |
| つながりの図に、資料の文に無い言葉・中身の無い関係が入る／深さと形の表が 10 分を超える | 偽物の資料と返事で、関係の検査（research_concepts.read_edges）と、深さ 2 段 × 形 3 つの表（research_budget.TABLE）がどれも 10 分以内で、照合と形の段で使い切らないことを毎回確かめる。どちらかが崩れれば不合格（selftest「つながりの図の検査と予算」。外へ出ない） | 2026-12-18 LLM が概念のつながりを書くと作り話が図に入る危険。2026-12-25 出典の無いつながりは、印を付けて残すのをやめ、図に出さない |
| gh が GitHub のログインを返さない（鍵束がロックされている） | 直近に尋ねて返らなかったら警告（selftest「GitHub のログイン（gh）」。gh は動かさない）。画面が待つのは 2 秒までで、今選ばれているアカウントで代える。gh は止めずに裏で待たせ、遅れて届いた答えは 10 分使い回す | 2026-12-26 鍵束がロックされた PC で、オプション機能の一覧が開くたびに 30 秒返らなかった |
| 音声入力が選んだエンジンで動いていない・フィルターが働いていない | 選んだ ASR（Models の TTS / ASR）が未導入で別のエンジンが使われている（英語は日本語のエンジンへ回さない）、失敗して控えへ回った、入力フィルター（声の判定）が未導入。捨てた区切りの数も出す | 2026-11-19 ASR のエンジンを選べるようにした。選んだのに黙って別のものが動くと気づけない |
| 会話の資料の再ランクが遅い | AI アシスタントの回答前の再ランク（会話の資料）が 3 秒の上限で打ち切られた回数と最長の秒数 | 2026-11-20 本番: GPU が埋まり reranker が CPU で動き、挨拶 1 つで思考の開始まで 23 秒（再ランク 22.6 秒）かかった |
| 音声合成の失敗・Supertonic 3 の保管庫の欠け | 直近の合成の失敗と、保管庫（`data/archives/supertonic-3`）のソース・重み・wheel がサイズどおり揃っているか | 2026-11-19 上流が開発終了。保管庫が唯一の入手元になるので、欠けたら気づけるようにする |
| 音声モデルの更新の失敗・新しい版の確認の失敗 | 自動更新（`speech/updates.py`）の直近の失敗（元の版へ戻した）、上流への確認の失敗、新しい版があるのに放置、確認が 3 日以上前、新しい版が手元の評価に落ちて入れていない（理由つき・`speech/evaluate.py`）。保存した結果を読むだけで外へ問い合わせない | 2026-12-18 ASR・TTS の更新と自動更新を足した。自動で入れ替えるので、失敗して戻したことに気づけるようにする |
| 戻した版の保留が長く続いている | `auto_update.get_hold()`（前の版へ戻したとき、そのときの最新 Release を自動更新から外す印）が 3 日以上残っていたら警告。解く方法（`ops_update` か更新の画面から手動の更新・新しい Release）を出す | 2026-11-30 前の版へ戻した後に自動更新が最新へ上げ直すのを止める保留を足した。解かないと本番が古い版のまま残る |
| ファン制御が冷えているのに高回転（先読みの回しすぎ） | 自己診断「ファン制御」が直近 24 時間の 1 分記録から、回転 80% 以上なのにどのセンサーも目標より 5°C 以上低い分（緊急を除く）を数え、5 分以上なら warn（「記録から作り直す」を勧める）。細かく見るときは 1 秒ごとのメモリの記録 `GET /system/fan-control/record`（CSV、約 7.5 日） | 2026-12-08〜09 R9700 本番: 熱モデルの高い回転の点が平らで先読みが 100% を出し、hotspot 69〜78°C（目標 89°C）でも全開で回った |
| ホームの要約の区画が遅い・使い回しが効いていない | `GET /home/summary` の区画（`app/home/summary.py`）の計算が 1 秒を超えた、または 1 分の計算回数が（鍵の数 × 使い回しの時間から決まる）上限を超えた。メモリの計数だけを見る（計算は足さない）。負荷の記録にも `home.<区画>.computes` / `.reused` / `.compute_ms` が 1 分ごとに残る | 2026-12-01 ホームの作り直し: 端末の数だけ重い読み取り（`list_instances` 4 回・アプリの状態 2 巡）が増え、イベントループも止めていた（#817）。使い回しが壊れても気づけない |

## 足すとき

1. 常に見張っても軽いか？ → 軽ければ `recorder.py` に、重ければ `selftest.py` の検査にする。
2. 記録には「何が・いつ・どれだけ・原因の手掛かり（stack・unit・値）」を入れる。秘密は入れない
   （レポートで伏せるが、そもそも記録しない）。
3. `report.py` の Markdown と画面に出す。上の表に 1 行足す。
4. `tests/test_diagnostics.py` に、その異常を作って記録されることを確かめるテストを足す（目録で重複を確認）。
