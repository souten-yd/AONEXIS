# テスト管理ハーネスの設計（失敗を放置しない・目的で重複を管理する）

2026-12-01 利用者「テスト管理ハーネスみたいなの作れる？失敗しても放置が多いのでなんとかならないかな。テストの目的と評価項目と対象を示して、あとで参照して重複なく統廃合を管理できるようにしたい。結果の集約と、失敗したログなどの管理もする感じ。必要な機能を抽出して、良い他のプロジェクトがあれば参考にして有用なものだけを実装」。

## 0. いま起きている問題（2026-12-01 に実際にあったこと）

| 問題 | 実例 |
|---|---|
| 失敗の放置 | AONEXIS の E2E で main でも落ちる試験が 5 件 → 直した後も 23 件以上（端末・ワークフロー・アプリの組み立て）が落ちたまま。毎回「main でも落ちるか」を手で比べていた |
| 止まった試験の放置 | pytest が 22.7 時間止まったまま。試験の補助（egress_proxy）12 本・MediaForge の試験の子 10 本・待ちの loop が 2 日残った。止める合図を無視するものもあった |
| ポートの取り合い | 検証用インスタンスのポートが使用中で E2E が起きない（並べて走らせると毎回） |
| 「本当に自分の変更のせいか」の判定が手作業 | 全体で落ちる → 単独で流す → main で流す、を毎回人（Claude）が行った |
| 目録はあるが使い切れない | `docs/test-catalog.md`（3,534 件・目的の未記入 92 ファイル）。対象（どの機能・道）と評価の項目が無く、重複・抜けが分からない |
| 結果とログが残らない | 結果は端末の出力だけ。失敗の画面写真・trace は次の実行で上書き |

## 1. 参考にした仕組みと、取り入れるもの

| 仕組み | 取り入れる | 取り入れない |
|---|---|---|
| pytest-timeout・Playwright の timeout | 1 件ごと・全体の時間の上限 | — |
| pytest-rerunfailures・Playwright の retries | 失敗だけ 1 回流し直して「揺れ（flaky）」を見分ける | 黙って通すための自動の流し直し（揺れは記録して直す対象にする） |
| Google の flaky の扱い・Trunk Flaky Tests・BuildPulse | 揺れの率を数え、隔離（quarantine）には**期限**と担当を付ける。期限切れは要対応 | 期限の無い skip |
| JUnit XML（pytest `--junitxml`・Playwright の junit reporter） | 結果の共通の形。どの試験の道具からも同じ形で取り込む | — |
| Allure・ReportPortal | 試験の札（機能・対象・重さ）、実行の履歴、失敗の自動の分類（同じ誤りの文はまとめる） | Allure の重い報告の画面・ReportPortal のサーバー（Java・ES。重い） |
| TestRail・Kiwi TCMS（試験の管理） | 目的・評価の項目・対象を試験ごとに持ち、機能との対応表を作る | 手で書く試験の管理の画面（コードの docstring を正にする） |
| systemd の cgroup（`systemd-run --user --scope`） | 試験の実行をまとめて囲み、終わったら子孫を全部止める（止める合図を無視するものも） | — |

## 2. 作るもの（AONEXIS の中に。ほかのリポジトリも同じ道具で）

### 2.1 実行の囲い（`./deck.sh tests run …`）
- 試験（pytest・Playwright・Noesis の `hub.sh check/e2e`・MediaForge・SonicForge）を**同じ入口**から流す。リポジトリごとの差は `testharness.toml`（流し方・JUnit の出し方・成果物の置き場）に書く。
- **囲い**: `systemd-run --user --scope --unit=cdtest-<id>` で起こし、終わったら（成功・失敗・時間切れ・Ctrl-C）scope ごと止める → 子孫が残らない。止める合図を無視するものも SIGKILL まで。
- **時間の上限**: 1 件（pytest-timeout・Playwright の timeout）・全体（既定 60 分）。上限を超えたら、何で止まっていたか（スタック・最後の出力）を記録して止める。
- **ポートの自動の割り当て**: 空いた番号を取って環境変数で渡す（`CONTROL_DECK_E2E_PORT`・`NOESIS_E2E_PORT` など）。
- **残り物の掃除**: 実行の前に、前の実行の scope・`/tmp/cd-test-*`・親を失った試験のプロセス（作業場所が消えた・親が systemd）を見つけて止め、記録する。

### 2.2 結果の台帳（SQLite `data/testharness/results.sqlite3`）
- 実行（run）: リポジトリ・commit・ブランチ・誰が（Claude のセッション・Sonnet・人）・始まり・時間・件数・終わり方。
- 試験の結果（case）: 試験の id（ファイル::名前）・結果（合格・失敗・飛ばし・揺れ）・時間・誤りの文の要約と指紋（同じ誤りをまとめる）。
- 成果物: 失敗のログ（最後の 200 行）・Playwright の trace・画面写真へのパス。**失敗のものだけ**残し、30 日・合計 2GB の上限で古い順に消す。
- JUnit XML から取り込む（試験の道具に依らない）。

### 2.3 失敗の振り分け（自動・放置させない）
実行で落ちた試験ごとに、自動で次を行い、結果を「失敗の台帳」の 1 行にする。
1. **流し直し 1 回**（単独で）→ 通れば「揺れ」。
2. **main と比べる**: 同じ試験の main での最新の結果（台帳）を見る。main でも落ちる → 「前から（main でも）」。main で通る → **「この変更で新しく落ちた」**。main の結果が古い・無いときは、暇なときに main で流す仕事を積む。
3. 同じ誤りの指紋の失敗をまとめる（1 つの原因で 20 件落ちたら 1 行）。

失敗の台帳の状態: `new`（新しい）→ `triaged`（原因が分かった・担当あり）→ `quarantined`（隔離。**期限つき・既定 7 日**）→ `fixed`（直した PR）。
- **放置させない仕組み**: 新しい失敗・期限切れの隔離・3 日動かない失敗は AONEXIS の要対応に出す。Claude のセッションの始まりにも「直していない失敗 N 件」を出す（`docs/ISSUES.md` と同じ「Claude が責任を持って直す」の決まり）。
- **関門の判定**: マージの関門は「全部合格」ではなく「**新しく落ちた試験が 0**・揺れの新顔が 0」。前からの失敗は台帳にあり期限内なら通す（関門を形だけにしないため、期限切れの隔離があると不合格）。

### 2.4 試験の目録（目的・評価の項目・対象）
- 試験の docstring（pytest）・コメント（Playwright）に、決まった形で書く:
  ```
  目的: …（何を確かめるか。1 文）
  評価: …（合格の条件。箇条で）
  対象: feature:<機能の id>, route:<ルートの id>, api:<METHOD /path>
  根拠: …（いつ・何で必要になったか）
  ```
- 対象は `feature_map`・`route_map` の id と照らす（存在しない id は不合格）。
- 目録（`docs/test-catalog.md`）に、機能 → 試験 の対応表・試験の無い機能・**重複の候補**（同じ対象で目的の文が近い試験の組。語の重なり）を足す。重複の候補は統廃合の手がかり（自動では消さない）。
- 新しい試験で目的・対象が無いものは関門で不合格（いまの未記入 92 ファイルは段で埋める）。

### 2.5 見る所
- `./deck.sh tests report`（端末）: 最新の実行・新しい失敗・揺れの上位・遅い試験の上位・期限の近い隔離。
- AONEXIS の画面（診断 → 試験）: 同じ中身。失敗を押すとログ・trace・画面写真。
- 毎日の要約を `~/ControlDeck-評価/` には書かない（台帳と画面で十分）。

## 3. 段

| 段 | 中身 |
|---|---|
| T1 | 実行の囲い（scope・時間の上限・ポート・残り物の掃除）＋結果の台帳（JUnit の取り込み）＋`tests run/report`。AONEXIS の pytest と E2E |
| T2 | 失敗の振り分け（流し直し・main と比べる・指紋）＋失敗の台帳＋要対応＋関門の判定 |
| T3（済み） | 目録の形（目的・評価・対象）・対象の照合・機能との対応表・重複の候補・未記入の解消 |
| T4（済み） | Noesis・MediaForge・SonicForge を同じ入口に（`testharness.toml`。§9）。画面は診断の「試験（台帳）」欄のまま |
| T5 | 変更に関係する試験だけを流す（§10。ブロックの段・合格の記録・毎晩の全部） |
| — | 直す: egress_proxy が試験の後に残る・止める合図を無視する／MediaForge の IPC の試験の子が残る（T1 の囲いで残らなくなるが、元も直す） |

## 4. 確かめ方
- 残り物: わざと止まる試験・合図を無視する子を作り、囲いの後に 0 本であること。
- 振り分け: main で落ちる試験・揺れる試験・この変更で落ちる試験の 3 つを作り、正しく分かれること。
- 関門: 新しい失敗 1 件で不合格・前からの失敗（期限内）だけなら合格・期限切れの隔離で不合格。

## 5. 汎用の作り（2026-12-01 利用者「汎用的に使えるようにして。いろんなテストを再設計なしでできるようにして」）

道具は AONEXIS に依存しない。

- **置き場**: `tools/testharness/`（Python の標準ライブラリだけ・ControlDeck の `app` を import しない・pip しない）。CLI は `python -m testharness …`（`PYTHONPATH=<道具の置き場>`）か `python <道具の置き場> …`。`./deck.sh tests …` は ControlDeck の `testharness.toml` を渡して呼ぶ薄い包み。Noesis・MediaForge・SonicForge・新しいプロジェクトは、コードを写さず `python /path/to/ControlDeck/tools/testharness run --config ./testharness.toml` で同じ道具を呼ぶ。
- **リポジトリごとの設定 `testharness.toml`**: 試験の種類（`[suite.<名前>]`）を宣言するだけ。キー: `command`（配列。`{python}` `{root}` `{out}` `{tmp}` `{run_id}` `{case_timeout}` が置き換わる）・`cwd`・`env`（`unset = […]` で外す・ほかのキーは追加）・`result`（`junit:<glob>`・`tap[:<glob>]`・`exit-code`）・`timeout`（分）・`ports`（空いた番号を入れる環境変数の名前）・`artifacts`（失敗のとき集める glob）・`strip_prefix`・`dump_on_timeout`・`rerun`（`mode = ids|grep|whole`。T2 で使う）・`sweep.match`（掃除の対象にしてよい形の追加）。全体は `[harness]`（`repo`・`store`・`timeout`・`case_timeout`・`scope_prefix`・`tmp_prefix`・`protect`・`env_path_keys`）と `[[sweep.shape]]`。書式の正は `tools/testharness/testharness/config.py` の冒頭。AONEXIS の backend（pytest）・e2e（Playwright）は `testharness.toml` の 2 つの suite で、コードに埋め込まない。
- **結果の読み手は差し替えられる**（`readers.py`）: JUnit XML・TAP・終了コードの 3 つ。JUnit なら pytest・Playwright・jest（jest-junit）・vitest・go（go-junit-report）・cargo-nextest がそのまま読める。新しい形式は `register_reader(名前, 関数)` を 1 つ足すだけ。
- **台帳の置き場は設定**: `[harness] store`、既定は `~/.local/share/testharness/<リポジトリ名>/`（AONEXIS の data_dir に固定しない）。
- **目録（目的・評価・対象）の読み手の口**（`catalog.py`。T3 で使用中）: Python の docstring・JS/TS のコメント・横の `*.test.toml` を `CatalogEntry` へ。`register_catalog_reader(拡張子, 関数)` で足せる。
- **確かめ方**: AONEXIS 以外の見本（pytest だけ・Node の `node --test`（TAP）・終了コードだけのシェル）を、一時の置き場の小さなリポジトリに toml だけで流す試験（`backend/tests/test_testharness.py`）。

## 6. T1 の実装の状況（2026-12-01）

実装済み（`feat/test-harness-t1`）:

- `./deck.sh tests run [--suite backend|e2e|all] [--timeout 分] [--case-timeout 秒] [-- 試験の引数]`・`sweep [--dry-run]`・`report [--run id]`・`suites`。
- **囲い**: `systemd-run --user --scope --collect --unit=cdtest-<run_id>` で起こし、どの終わり方でも最後に scope の中を SIGTERM → 10 秒 → SIGKILL で全部止める（`cordon.py`）。使えない環境（`TESTHARNESS_CORDON=pgroup` でも強制）は setsid のプロセスグループ＋killpg。ハーネスの SIGTERM・SIGINT・SIGHUP は「中断」として扱い、囲いを止めてから終わる。主のプロセスには `PR_SET_PDEATHSIG`（ハーネスが SIGKILL されても道連れ）。ハーネス自身が SIGKILL されて scope が残る場合は、次の実行の前の掃除が止める（実行中の印 `live/` の持ち主が死んだ scope）。
- **時間の上限**: 全体（既定 60 分）。pytest には `-o faulthandler_timeout=<秒>`（既定 300）。全体の上限では、止める前に SIGABRT を送って faulthandler に全スレッドのスタックを出させ（core は作らない）、最後の出力 200 行を成果物へ残す。pytest-timeout など新しい依存は入れていない。
- **ポート**: `ports = ["CONTROL_DECK_E2E_PORT"]` で空き番号を取り、予約の印（O_EXCL）で同時の実行と重ならない。`./deck.sh e2e` を単独で流すときも、18765 が使用中なら空きを自動で選ぶ。
- **掃除**（実行の前と `tests sweep`）: 判定は `sweep.classify()` の 1 か所。止めてよいのは「守りに当たらず（systemd の `.service`・`protect` のフォルダの下・動いている実行・ハーネス自身でない）・試験の形で・親が systemd に替わっていて・孤児の証拠（作業場所が消えた／`/tmp/<tmp_prefix>*` の置き場が消えた／試験用ソケットが /tmp の下）がある」ものだけ。前の実行の scope と、古い `/tmp/cd-test-*`（参照するプロセスが無く 6 時間以上前）も消す。止めたものは台帳の sweeps と `tests report` に出る。
- **台帳**（SQLite）: runs・cases（id・結果・時間・誤りの要約・指紋）・artifacts・sweeps。失敗のときだけ最後の 200 行・結果の XML・Playwright の trace/画面写真（JUnit の ATTACHMENT と `artifacts` の glob）を `<store>/artifacts/<run_id>/` へ写し、30 日・合計 2GB で古い順に消す。誰が＝環境変数 `CD_TEST_ACTOR`（`TESTHARNESS_ACTOR` でも可）。
- **元の不具合**: `egress_proxy` は SIGTERM・SIGINT・SIGHUP で確実に終わり（起動時に親から引き継いだ「無視」「ブロック」を解く）、親が systemd でないときは親の pid を 1 秒ごとに見て、親が死んだら終わる。試験の `proxy.terminate()` の後に wait を足した。conftest は全部通ったら一時の置き場を消す。

実測で分かったこと: この開発環境（Claude の Bash）は SIGHUP・SIGINT・SIGTERM を**ブロックしたまま**子を起こす（`/proc/self/status` の SigBlk）。ブロックは exec をまたいで子へ引き継がれるので、ここから起こした試験の補助は SIGTERM を受けられず、親の pytest が止まっても残っていた。これが「SIGTERM で止まらない」の根本。囲いは子の起動直後に既定へ戻す。

T1 でやっていないこと: 失敗の振り分け（流し直し・main との比較。`rerun` は設定の形と組み立てだけ）・失敗の台帳（T2）・目録の照合（T3）・Noesis・MediaForge・SonicForge の `testharness.toml`・画面（T4）。MediaForge の試験の子の元の不具合は別のリポジトリ（報告の「MediaForge で直すこと」）。

## 7. T2 の実装の状況（2026-12-01）

実装済み（`feat/test-harness-t2`）。道具（`tools/testharness/testharness/triage.py`・`cli.py`・`ledger.py`）は汎用のまま（標準ライブラリだけ・AONEXIS の `app` を import しない）。

**振り分けの規則**（`tests run` の終わりに自動。失敗した試験ごと）:
1. **流し直し 1 回**: 失敗した試験だけを suite の `rerun` で 1 回流す（`ids`＝pytest の node id へ直して引数・`grep`＝`--grep`・無指定＝丸ごと）。通れば `flaky`（揺れ）。流し直しの実行は台帳に `kind=rerun` で残り、最新の実行には数えない。
2. **main と比べる**（`[harness] base_branch`・既定 main）: 同じ試験の main の最新の結果（台帳。`kind=run|base` の main の実行）。落ちる→`pre_existing`（前から）／通る・main の全部の実行に無い（足された試験）→`new_here`（この変更で新しく落ちた）／無い・古い（`base_stale_days`＝3 日）・絞り込みの実行にしか無い→`unknown`。現在のブランチが main のときの失敗は `pre_existing`。
3. `unknown` の suite は **main で流す仕事を `pending` へ積む**（自動では流さない）。`tests run --base [--suite 名]` が `origin/<base>`（無ければ `<base>`）を一時の git worktree へ取り出して流し、結果を `kind=base`・branch=main で台帳へ残す（振り分けはしない。`base_links` の置き場は symlink で借り、終わりに symlink を先に外してから worktree を消す＝借りた置き場の中身を消さない）。流した後は `tests gate` で判定し直す。
4. 指紋（`suite:指紋`。誤りの文が無ければ試験 id から）ごとに失敗の台帳 1 行（20 件が同じ誤りなら 1 行）。

**失敗の台帳**（同じ SQLite の表 `failures`）: 状態 `new`→`triaged`（担当・メモ）→`quarantined`（期限つき・既定 7 日・理由必須・0 日以下は断る）→`fixed`（直した commit）。fixed の指紋がまた落ちたら `new` へ開き直す（`reopen_count`）。CLI: `tests failures [--open]`・`tests triage <id> --owner … --note …`・`tests quarantine <id> --days N --reason …`・`tests fixed <id> --commit …`。

**関門の判定**（`tests run` の最後の行と終了コード。`tests gate` で判定し直し）: 「この変更で新しく落ちた 0・判定できない（main の結果なし）0・揺れの新顔（未 triage の揺れ）0・期限切れの隔離 0」なら `判定: 合格`（終了 0）。前からの失敗・期限内の隔離・triage 済みの揺れは通す（失敗した試験があっても 0）。それ以外は `判定: 不合格（理由）`（終了 1）。時間切れ 124・中断 130・実行の失敗（収集の失敗など）は従来どおり。**main の結果が無いと判定できず不合格にする**（新旧を推測で通さない）→ 報告に出る `tests run --base` を流す。

**要約**: `tests status [--json]`（最新の実行・新しい失敗・揺れの上位・期限の近い／切れた隔離・3 日動かない失敗・main の待ち）。

**AONEXIS**:
- 診断の「試験（台帳）」欄（`GET /diagnostics/test-ledger`・管理者）。台帳の置き場は設定 `testharness_store`（既定 `~/.local/share/testharness/ControlDeck/`。AONEXIS の data_dir ではない）を **読み取り専用**で開く（`diagnostics/testledger.py`。道具の `triage.status` を使い、台帳の更新時刻が変わるか 15 秒で作り直す）。失敗を押すとログ・trace・画面写真のパス。ログの本文は `GET /diagnostics/test-ledger/artifacts/<id>` が、台帳に載り成果物の置き場の下にあるファイルだけ返す（外は 403）。要対応（新しい失敗・期限切れ・放置）は既定で出し、揺れの上位・期限の近い隔離・main の待ちはエキスパート。
- ホームの要対応（`tests:` の行）: 「この変更で新しく落ちた」（エラー）・「期限切れの隔離」（警告）・「3 日動かない失敗」（注意）を、診断と同じ台帳から `home_notice._collect` が足す（settings.manage の持ち主だけ・要約の attention 区画のキャッシュに乗る）。**出す・出さないは端末ごとの設定**（設定 → 表示と操作 → 新しいホーム「試験の失敗をホームに出す」・既定は入）で、画面が `tests:` の行と件数を外す。
- 検証用インスタンス（`./deck.sh e2e`）は `testharness_store` を作業場所へ向け、spec 名に `test-ledger` を含めて流すときだけ見本の台帳（`devdata.seed_test_ledger`）を入れる（ほかの spec のホームの要対応を増やさないため）。

**やっていないこと・限界**: Claude のセッションの始まりに「直していない失敗 N 件」を出す仕組み（T3 以降）。`tests run --base` の E2E は worktree に node_modules が要る（`base_links` で借りる）ため実機で未確認。流し直しは backend が pytest の node id（ファイルが見つからない id はそのまま渡す）。目録（T3）・Noesis・MediaForge・SonicForge の toml・専用画面（T4）は未着手。

## 8. T3 の実装の状況（2026-12-02）

実装済み（`feat/test-harness-t3`）。道具は汎用のまま（標準ライブラリだけ）。リポジトリ固有のことは `testharness.toml` の `[catalog]` だけ。

- **目録の形**: 試験ファイル 1 つが 1 行。ファイル先頭の docstring（Python）・先頭のコメント（JS/TS）・横の `<名前>.test.toml`（`purpose`・`evaluation`・`targets`・`basis`）から `目的:`・`評価:`・`対象:`・`根拠:` を読む（`catalog.py`。ラベルの次の行から空行・次のラベルまでは同じ項目の続き。横の toml が先）。ラベルの無い従来の説明（先頭の段落）は「形式外」の目的として数え、何も無いものが「未記入」。関数の docstring にあるラベルも足す。対象は `feature:<id>`・`route:<id>`・`api:<METHOD /path>`・`file:<パス>`（パスだけでも可）。
- **照合の元**: `[catalog] ids_command` が JSON（`{"ids": {kind: [...]}, "inferred": {"feature:<id>": [試験のパス]}}`）を出す。AONEXIS は `backend/app/maintenance/test_ids.py`（feature_map・route_map・FastAPI の経路。推定は feature_map がコードから作る機能ごとの試験）。一覧の無い kind は照合しない（「照合できなかった対象」として数える）。他のリポジトリは `tests` の glob だけでも目録・未記入・重複が使え、`ids_command` を足すと照合・対応表が使える。
- **コマンド**（`./deck.sh tests …`・`python -m testharness …`）: `catalog [--filter 語] [--target feature:x] [--unfilled] [--informal] [--long] [--json]`・`orphans [--strict]`（対象が消えた試験＝統廃合の候補）・`dupes [--top N]`（重複の候補。同じ宣言の対象なら目的の文の近さのしきい値を 0.6 倍、推定の機能が同じなら 0.7 倍に緩め、評価の文が近いときも候補。文字の 2 つ組の Jaccard。候補だけで消すのは人）・`coverage [--missing]`（機能ごとの宣言・推定の試験の数・試験の無い機能）。
- **既存の目録との統合**: `./deck.sh test-catalog`（`docs/test-catalog.md`。手書きの説明の引き継ぎ・dev-check の検査はそのまま）の末尾に「集計」の節（未記入・対象の消えた試験・機能ごとの試験・重複の上位 10）を、同じ読み手の集計で載せる。別の仕組みは作らない。
- **新しい試験の関門**: dev-check の「新しいテスト」は従来から目的・根拠が無いと不合格。T3 で、評価・対象が無いと**警告**（合格のまま）を足した。既存の未記入は `test_test_catalog.py` の一覧で減らす一方。
- **診断**: `GET /diagnostics/test-catalog`（目的の未記入・対象の消えた試験などの数。10 分使い回し）を診断の「試験」欄のエキスパートに 1 行で出す。要対応（ホーム）には出さない。
- **やっていないこと**: 既存の試験への対象の一括記入（未記入・対象なしは段で減らす）・Noesis・MediaForge・SonicForge の toml（T4）・目録の専用画面（T4）・重複の候補の自動統合。

## 9. T4 の実装の状況（2026-12-02）

実装済み（`feat/test-harness-t4`・各リポジトリは `feat/testharness-toml`）。**道具の本体は AONEXIS の `tools/testharness/` のまま**。各リポジトリは `testharness.toml` と薄い呼び出し口だけを持つ（コードは写さない）。

| リポジトリ | 呼び出し口 | suite | 備考 |
|---|---|---|---|
| Noesis | `./hub.sh tests …` | backend（pytest・JUnit）・e2e（`hub.sh e2e` ＋ Playwright の junit） | e2e は `NOESIS_E2E_NO_INSTALL=1` で `npm ci` をせず、`frontend/node_modules` の `cp -a` の写しを使う（常駐の node_modules を空にしない）。ポートは `NOESIS_E2E_PORT` へ自動 |
| MediaForge | `./mf.sh tests …` | backend（pytest）・node（`node --test` の TAP） | GPU を使う試験は無い。時間待ちの 3 件は台帳で `quarantine`（期限つき・理由つき） |
| SonicForge | `./sf.sh tests …` | backend（pytest） | GPU を使う試験は無い |

- 道具の場所は環境変数 `TESTHARNESS_TOOL`（既定: 常駐の AONEXIS の `tools/testharness`）。python は各リポジトリの `.venv`（AONEXIS の `deck.sh tests` と同じく venv を作らない・PyPI へ取りに行かない）。
- 台帳は `~/.local/share/testharness/<リポジトリ名>/`（Noesis・MediaForge・SonicForge・AONEXIS で別）。
- **本体の直し**: 結果が無い実行（収集の失敗・時間切れ・中断）で、最後の行が `判定: 合格` と出ていた（終了コードは 1）。結果の無い実行では `判定: 不合格（実行が最後まで終わっていません…）` を出す。
- 診断の「試験（台帳）」欄は `testharness_store` を 1 つだけ読む（既定 AONEXIS の台帳）。ほかのリポジトリの台帳は、その置き場を `testharness_store` に指定すれば同じ欄で読める（複数を同時に並べる画面は未実装）。


## 10. T5: 変更に関係する試験だけを流す（2026-12-02）

利用者「試験って全部やる必要あるか？関連する箇所に絞ってやるハーネス作れないか？」「テスト範囲をブロック単位で明記し、いつ・どの範囲でテストして OK だったかを記録する。変更範囲に該当する 1 次までの試験を実施し、2 次以降は評価範囲に収まっていなければ順次広げる。これで最小になる」。
道具は汎用（`tools/testharness/testharness/affected.py`・標準ライブラリだけ）。リポジトリ固有のことは `testharness.toml` の `[affected]`・各 suite の `tests`（その suite の試験ファイルの glob）。

### 10.1 使い方
- `./deck.sh tests affected [--explain|--json] [--base main] [--files a b] [--strategy staged|simple]`: 流さずに選び方だけ。段・ブロック・理由・止めた理由が出る。
- `./deck.sh tests run --affected [--base main]`: 選んだ試験だけを suite ごとに流す（台帳の kind=`affected`）。**落ちたら (b) で使う側を 1 段ずつ広げて流す**。共通の土台・解析できない変更は全部を流す（kind=`run`）。
  （`--base` は単独だと従来どおり「main を流して台帳の main の結果を作る」。`--affected` と組むと差分の基準の ref。）
- `./deck.sh tests run --full --nightly`: **毎晩の全部の実行**。`origin/main` を一時の worktree へ取り出して全部流し、kind=`base`・branch=main・full=1 で台帳へ残す（失敗の振り分け・ブロックの合格の記録・関門もする）。
  systemd の user timer の案（設置は Opus）:
  ```
  # ~/.config/systemd/user/controldeck-tests-nightly.service
  [Service] Type=oneshot; WorkingDirectory=/data1tb/ControlDeck/runtime-lifecycle; ExecStart=/data1tb/ControlDeck/runtime-lifecycle/deck.sh tests run --full --nightly --timeout 90
  # controldeck-tests-nightly.timer
  [Timer] OnCalendar=*-*-* 03:30:00; Persistent=true; RandomizedDelaySec=600   [Install] WantedBy=timers.target
  ```
  Release の前にも同じ口（`tests run --full --nightly`）で全部を流して記録を新しくする。**ローカル LLM の静かな時間（利用者の指定）と重なる夜は時刻をずらす**。

### 10.2 選び方（方式は toml の `strategy`。評価の結果、AONEXIS の既定は simple＋推定なし。§10.5）
- **ブロック**: 機能かモジュールの単位。`[[affected.block]] id/paths` と `map_command` の `blocks`（AONEXIS は feature_map の `FEATURES.code`＝`feature:<id>`）で切る。当たらないコードは `module:<フォルダ>`。試験側のファイル（試験・conftest）は入れない。目録の「対象」の `feature:` はこの単位。
- **1 次（常に流す）**: 変えたブロックを直接確かめる試験（目録の対象 `feature:`・`route:`・`api:`・`file:`／機能の地図の推定／変えたブロックのファイルを import している試験）・変えた試験ファイルそのもの・`always`。ブロックの外のファイル（データ・試験の補助）は、読む試験を import の逆向きで全部。
- **2 次以降**: 前の段のブロックを使う側のブロック（import の逆向きを 1 段ずつ）の試験。広げる条件（どれにも当たらなければその段で止め、止めた理由を `--explain` に出す）:
  - (a) 変更が外への口に及ぶ（Python は ast で公開の関数・クラスの引数・戻り・デコレータ＝API の経路・クラスの属性＝DB の表と設定の項目、JS/TS は `export` の形が前と違う／ファイルを消した／コード以外の形式）→ 使う側を全部。
  - (b) 1 次で落ちた → 使う側を全部（`run --affected` が実行中に 1 段ずつ、落ちなくなるまで）。
  - (c) その段のブロックの合格の記録が無い・指紋が違う・古い（`record_max_age_days`、既定 7 日）→ そのブロックだけ。
- **import のつながり**: Python は ast（`import`・相対 import・`importlib`／`monkeypatch.setattr("a.b.c", …)` のようなモジュール名の文字列も辺）。親パッケージの `__init__`・conftest も読む側とみなす。JS/TS は相対 import と `js_alias`。パスを文字列で持つファイル（ソース・データを開く試験）も「読む」辺。`strategy = "simple"` なら段を作らず、この辺の逆向きの全部（import の和）を選ぶ。
- **安全の網**: `full_if`（conftest・依存の定義・設定・DB の土台・画面の組み立ての設定）を変えたら全部／差分を取れない・`map_command` の失敗・どの規則にも当たらない変更（`unmapped = "full"`）は全部へ倒す／`ignore`（docs など）は何も選ばない。ハーネス自身（`tools/testharness`）は全部にせず、ハーネスの試験が `対象: file:tools/testharness/**` で選ばれる（toml で `full_if` に足せば全部になる）。

### 10.3 ブロックの合格の記録（台帳 `block_passes`）
実行（全部でも選んだ実行でも）が終わるたびに、ブロックごとに「いつ（passed_at）・中身の指紋（ブロックの全ファイルの `(パス, sha256)` の合成の sha256）・流した試験の範囲（scope）・どの実行か」を足す。記録するのは、そのブロックを直接確かめる試験（その suite の分）が**全部流れて 1 つも落ちなかった**ときだけ（試験の無いブロックは全部の実行が全部通ったとき。scope は空）。
中身が前回の合格から変わっていないブロックは (c) に当たらない＝使う側として流さない（1 次は常に流す）。記録は指紋が違えば無効（ブランチをまたいでも中身で判定）。`kind=affected` の実行は「選んだ実行」、`run`／`base` の full=1 は「全部の実行」と台帳で区別する。

### 10.4 関門
`tests run` の最後に、選んだ実行（kind=affected）が含まれ、main の全部の実行（kind=run/base・full=1・完了）が `full_max_age_hours`（24）以内に無ければ「注意: …」の行を出す（合否は変えない。最後の行は従来どおり `判定: 合格|不合格`）。

### 10.5 評価（採否の根拠）
`~/ControlDeck-評価/2026-12-02-関係する試験だけを流す評価.md`。台帳の過去の失敗（直近 2 週間＝実際は 12/01 21:24 以降の 1.5 日分）で、その実行の commit の差分から選び方が失敗した試験を選べたか（見逃し）と、選んだ数・時間を比べた。
評価できた実行は 12 件（失敗した試験 21 件。ほかは未コミットの変更で流した実行で差分が取れない）。結果:

| 方式 | 見逃し | 全部へ倒れた | 選んだ試験（平均） | 時間（全部の実行のみ） |
|---|---|---|---|---|
| simple（import の和＋機能の推定） | 0/21 | 4/10 | 76% | 88% |
| simple・推定なし（既定） | 0/21 | 4/10 | 72% | 87% |
| staged・記録なし（最大） | 0/21 | 4/10 | 97% | 100% |
| staged・記録あり（推定あり） | 0/21 | 4/10 | 97% | 100% |
| staged・記録あり・推定なし | 0/21 | 4/10 | 77% | 88% |

見逃しはどの方式も 0 だが、**この AONEXIS では選んだ割合が高く（約 7〜10 割）、短くなる時間は 1 割余り**。理由: 試験の多くが `app` 全体を通す統合の試験で、conftest・共通のモジュールの変更が頻繁（4/10 が全部へ倒れた）。staged は段 1 の機能の推定・対象の試験が広く、記録が有効でも simple より選ぶ数が減らなかった。
記録（`block_passes`）は毎晩の全部の実行で厚くなるほど効くので、設置後の台帳でもう一度測る。**見逃しが 2% 以下（0/21。標本が小さい）なので関門に使ってよいが、時間の短縮が小さいので「関門の既定」にする前に毎晩の全部の実行を設置し、1〜2 週間後に再評価する**。
