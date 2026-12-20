# 公開アプリ（Workflow Runner）/ Project Lab 詳細実装仕様

最終更新: 2026-07-19

実装状況: Runner完了。Project Lab core discovery／manifest／artifact browser／durable CLI・test run完了。Web proxyとLLM評価は後続Phase。

## 1. 目的と境界

公開済みワークフローを、編集キャンバスやノード定義を見せずに入力・承認・結果確認だけで運用できる「公開アプリ」を提供する。あわせて `~/CodeDEV` の開発成果物を自動検出し、CLI、Web、HTML、画像・グラフ、構造化データ、ログ、エラーを同じ画面で実行・評価する「Project Lab」を段階導入する。

公開アプリは編集画面の表示切替ではなく、公開版だけを読む専用APIをセキュリティ境界とする。Project LabはOpenCode optional featureに依存しないコア機能とし、OpenCodeは必要な場合だけAI修正・評価を行う追加能力として統合する。

Project Labは場当たり的な実行器にはせず、Application Builderのbuild/live preview/artifact評価面を兼ねる。共通IR、決定的generator、target capability、build isolationは `docs/design-application-builder.md` を正とする。

## 2. コード監査

| 機能 | 現在の実装 | 実装場所 | 問題 | 方針 |
|---|---|---|---|---|
| 公開版固定 | `WorkflowVersion` と `published_at`、通常runは公開版を選択 | `backend/app/workflows/engine.py`, `router.py` | versionのinput/output schemaが空のまま | 公開時に契約を生成・固定して改修 |
| 実行一覧・詳細 | 入力、出力、context、definition/runtime snapshotを返す | `GET /workflow-executions*` | `workflows.run`だけで内部定義を取得可能 | 内部定義APIはedit権限へ締め、run権限にはランナー専用最小APIを追加 |
| 入力フォーム | trigger `config.inputs` から13型を描画 | `PreviewWorkspace.tsx`, `nodeTypes.ts` | draftテスト用UIに閉じている | 共通ランタイム部品へ抽出して再利用 |
| 型付き出力 | `signal.display` / `output.render` をoutput contract化 | `_final_outputs`, `PreviewWorkspace.tsx` | source node IDを含み、公開前の想定schemaが固定されない | ランナー応答から内部IDを除去し公開schemaを表示 |
| 承認 | `human.approval` とメモリ待機、approve API | workflow engine/router | 編集詳細APIを見ないと操作しにくい | ランナー用承認操作と最小pending情報を追加。永続pauseは別Phase |
| CodeDEV検出 | `~/CodeDEV` を列挙・import | `integrations/opencode/provider.py` | OpenCode有効時にしか使えず、成果物評価と混在 | generic discoveryをProject Labへ切り出しOpenCodeから再利用 |
| コード実行 | インラインPython/shellのWebSocketテスト | `applications/testrun.py` | 一時コード用、切断で終了、プロジェクト成果物・履歴なし | Project Runモデルとsystemd user transient unitへ置換 |
| Web表示 | managed appのlocalhost portを同一origin proxy | `applications/webview.py` | ManagedApplicationに限定 | run IDに紐づくlocalhostだけをproxyしcookieを除去 |
| 成果物表示 | workflow typed outputとapp iframeが個別 | workflow preview / Apps | HTML・CSV・画像・ログの統合評価面がない | artifact catalogとrendererを共有 |
| プロセス分離 | OpenCodeは`systemd-run --user` | `integrations/opencode/provider.py` | Project Lab向けprofile、制限、永続状態がない | 配列argv、固定cwd、timeout/resource limit、audit付きで再利用 |

READMEの記述だけでなく、上記は実コード・API・UI導線・テストの存在を確認した結果である。

## 3. 公開アプリ（Workflow Runner）

### 3.1 公開アプリ契約

公開時にtrigger inputからJSON Schemaを生成し、元の表示順・placeholder・sample等は `x-control-deck-fields` に保持する。`output.render`、`signal.display`、`flow.return`からoutput schemaを生成する。テンプレート値、node ID、接続、設定値、secret値は契約に含めない。

公開契約はimmutable `WorkflowVersion`へ保存する。draftを保存してもランナー表示と実行は変化せず、再公開時だけ切り替わる。

### 3.2 専用API

- `GET /workflow-runner`: 公開済みアプリのID、公開名、説明、version、公開日時、input/output概要、副作用区分だけを返す。
- `GET /workflow-runner/{id}`: 公開版の入力・出力契約を返す。definition、node、edge、config、runtime snapshotは返さない。
- `POST /workflow-runner/{id}/runs`: 公開版だけを入力検証後に実行し監査記録する。
- `GET /workflow-runner/{id}/runs`: 当該ワークフローの最近の実行を返す。
- `GET /workflow-runner/executions/{id}`: 状態、時刻、redact済み入力、内部source IDなしの型付き最終出力、承認待ちだけを返す。
- `POST /workflow-runner/executions/{id}/cancel`: 実行を停止する。
- `POST /workflow-runner/executions/{id}/approval`: 公開された承認メッセージに対する承認・却下。

全APIは `workflows.run` を必須とする。既存の編集・デバッグAPIは後方互換のため残すが、ランナーUIは一切呼ばない。

### 3.3 UI

ユーザー向けの最上位入口は`Workflows`へ統合する。`workflows.edit`利用者には編集一覧、`workflows.run`だけの利用者には公開済み一覧を表示する。各項目の`Open App`から、選択済み公開アプリだけを表示する互換route `/runner?workflow={id}`へ移る。workflow未指定の`/runner`は`/workflows`へ戻す。公開実行面にキャンバス、ノード名、実行経路は表示しない。

エディタは作成・確認・デバッグ、公開アプリは日常実行という責務を保つ。エディタの主操作`Run`は、差分があれば保存・公開検証・公開を行ってから実行し、差分がなければ公開versionを増やさず実行する。進捗と結果はエディタ内debug panelへ表示する。ワークフロー一覧の`Open App`は既存公開版だけを開き、編集中draftを暗黙更新しない。選択は `/runner?workflow={id}` に保持し、リロード後も復元する。

実行面には公開version、入力フォーム、想定出力、副作用、実行ボタン、最近の実行、typed output、失敗概要、承認/却下、cancelをまとめる。入力値は実行後も保持し、過去実行の入力読込を可能にする。主要操作は2ステップ以内、touch targetは44px、Safe Areaを適用する。

## 4. Project Lab

### 4.1 自動検出

固定root `~/CodeDEV` を `Path.expanduser().resolve()` し、その直下のプロジェクトを列挙する。symlinkを追跡した結果がroot外なら拒否する。次を読み取り専用で検出する。

- Python: `pyproject.toml`, `requirements*.txt`, `*.py`, FastAPI/Flask/Streamlit/Gradio候補
- Node/Web: `package.json`, Vite/Next等のscripts、静的 `index.html`
- 成果物: HTML、PNG/JPEG/WebP/SVG、CSV/TSV、JSON、Markdown、PDF、audio/video、log/text
- Git: branch、dirty、最終更新（秘密ファイル内容は読まない）

自動検出は実行候補を提示するだけで、プロジェクトを自動実行しない。

### 4.2 明示的manifest

任意の `.controldeck/project.json` に表示名、説明、profileを定義できる。profileは `cli`、`web`、`static_html`、`test`、`artifact`。commandは文字列でなくargv配列、cwdはproject内相対パス、environmentは許可された非秘密値のみ、secretは名前参照、artifactはproject内globとする。

### 4.3 実行と隔離

実行はWebサーバーの子プロセスとして保持せず、`systemd-run --user` transient serviceで起動する。`shell=True`は禁止。解決済み実行ファイル、引数配列、project内cwdを検証し、時間、出力、ファイルサイズ、CPU/メモリ、同時実行数を制限する。起動・停止・失敗はauditへ記録し、stdout/stderrのsecret候補をredactする。

Web profileはControlDeckが割り当てたlocalhost portだけをrun ID経由でproxyし、AONEXIS session cookieを転送しない。static HTMLは認証済み配信、path containment、CSPとsandbox iframeを使う。ネイティブGUIを直接埋め込まず、Matplotlib等はheadless backendで画像/HTML artifactへ保存する。ネイティブGUIが必須な成果物は既存リモートデスクトップへの明示導線とする。

### 4.4 評価画面

Project Labはプロジェクト概要、実行profile、console、Web preview、artifact、エラーのタブを持つ。HTML/Webを大きく表示し、画像・グラフgallery、CSV table、JSON tree、Markdown、PDF、downloadを型別表示する。実行終了コード、経過時間、エラー位置、生成/変更artifactを同じrun snapshotへ保存する。

LLM評価は任意操作とし、ソース、ログ、artifact metadata、テスト結果をredact・サイズ制限してローカルLLMへ渡す。結果は評価根拠、問題、改善案、関連ファイル、再現手順を返す。OpenCode利用可能時だけ差分提案・適用前previewを追加する。

### 4.5 Core API（実装済み）

- `GET /project-lab/projects`: CodeDEV直下のproject summary。本文previewは生成しない。
- `GET /project-lab/projects/{id}`: manifest、technology、Git、artifact metadata、実装済みcapabilityを返す。
- `GET /project-lab/projects/{id}/previews/{path}`: 選択されたJSON/CSV/text系だけを遅延解析し、redact済みpreviewを返す。
- `GET /project-lab/projects/{id}/artifacts/{path}`: 認証済みraw artifactをinline配信し、`download=true`で保存する。

全APIは`project_lab.view`を要求する。summary/detailで全artifact本文をReact stateやAPI payloadへ載せず、選択時だけ256KiB以下のtext、JSON、最大200行の表を解析する。binaryと巨大fileはstreaming responseまたはdownloadを使う。

### 4.6 Durable run API（実装済み）

- `POST /project-lab/projects/{id}/runs`: manifestの`cli` / `test` / `web` profileを明示起動する。
- `GET /project-lab/runs?project_id={id}`: DBへ永続化した最近のrunと生成・変更artifactを返す。
- `GET /project-lab/runs/{run_id}`: systemdの現在状態を再取得してrun snapshotを返す。
- `GET /project-lab/runs/{run_id}/logs`: journalを最大1MiB、2000行まで取得し秘密候補を伏せ字化する。
- `POST /project-lab/runs/{run_id}/cancel`: transient unitを停止しartifact差分を確定する。

起動は`systemd-run --user`へ配列argvを渡し、`shell=True`やshell文字列を使用しない。実行fileはPython、Node、npm系、.NET、CMake/CTest、Make/Ninjaの許可SDKへ限定する。cwdとproject相対実行fileはresolve後にproject包含を検証する。`NoNewPrivileges`、`PrivateTmp`、read-only system/home、projectだけの書込、2GiB、128 task、CPU 200%、timeoutを設定し、全体3件・同一project 1件へ制限する。

Secret値をargv、unit environment、DB、ログへ載せないため、`secret_refs`を持つprofileはcredential分離が完成するまで明示的に拒否する。非秘密environmentもAPIには名前だけを返す。run終了時には開始前後のartifact metadataを比較し、created/modified、size、SHA-256だけをDBへ保存する。巨大artifact本文は従来のartifact storage（project file）から配信する。

### 4.7 Web live preview（実装済み）

Web profileではcommand argv内の`{host}`を`127.0.0.1`、`{port}`を空きloopback portへ置換し、同じ値を`HOST`/`PORT`、Flask、Streamlit用の非秘密environmentとしても渡す。生portはUIへ公開せず、`previewUrl`だけを返す。

`/project-view/{run_id}/{path}`は、runが実行中であり、systemdの`MainPID`またはその子processが割当portをTCP LISTENしている場合だけ`127.0.0.1`へproxyする。任意host/portの指定、終了runへの接続、別processが偶然使用するportへの接続を拒否する。requestのCookie、Authorization、CSRF tokenを上流へ転送せず、応答のSet-Cookieも破棄する。request bodyは16MiB、接続/読取timeoutを制限し、redirectと絶対path resourceはrun prefixを維持する。

iframeは`allow-same-origin`を付けないsandboxとし、script、form、downloadだけを明示許可する。これにより未信頼の開発成果物がControlDeck parent DOMやsessionへ到達することを防ぐ。

#### 鍵付きの入口と WebSocket（2026-11-21）

sandbox の中のページは生まれが `null` になり、Cookie を送れず、`Referrer-Policy: same-origin` のため Referer も付かない。実測では、Vite の dev server は module script が CORS で 1 本も読めず、HMR はサイトの根元 `ws://host/` へ繋ぎに来て 403 だった。そこで:

- `previewUrl` は `/project-view/r/{run_id}/{token}/`。token は run ごとの HMAC（`security.crypto.keyed_digest`、DB に控えを持たない）で、run が動いていて割当 port を LISTEN している間だけ通す。Cookie は受け取らず、応答に `Access-Control-Allow-Origin: *` を付ける（中のページの module script・fetch のため。AONEXIS の資格情報はこの入口に無いので漏れない）。
- 同じ接頭辞で WebSocket を受け、上流の `ws://127.0.0.1:{port}` へ双方向に中継する。サブプロトコル（Vite は `vite-hmr`。無いと握手に応じない）は上流が選んだものを返す。文字・binary・close code を通す。Cookie・Origin は渡さず、Host は接続先（Vite の Host 検査を通る）。ping/pong は区間ごとに返るので中継しない。上限は 16MiB。
- command の `{base}` は鍵付きの接頭辞に置き換わり（`CONTROL_DECK_PREVIEW_BASE` にも入る）、`{base}` を含む run は接頭辞を付けたまま上流へ送る。Vite は `--base {base}` を渡すと、資産も HMR も同じ接頭辞へ来るので設定ゼロで動く。記録（`command_json`）には `{base}` のまま残し、鍵は書かない。run のログには dev server が出す URL として鍵が出る（ログを読める人は preview を開ける人と同じ）。
- 例: `"command": ["npx", "vite", "--port", "{port}", "--host", "{host}", "--strictPort", "--base", "{base}"]`
- `{base}` を使わない dev server で絶対 path の資産を読むものは、sandbox の中では読めない（前と同じ）。Cookie の入口 `/project-view/{run_id}/` は残している。

### 4.8 見張りモード（ライブ確認。2026-11-21）

保存のたびに、AI も利用者も作り直された結果をすぐ確かめる。profile に任意の `watch` を書く。

- `paths`（既定 `["**/*"]`）・`ignore`: project 直下からの相対 glob。`/` を含まない pattern はどの深さにも当たる。`.controldeck/`・`.git/`・`node_modules/`・`__pycache__/`・`build/` は常に見張らない。
- `build`: argv（任意。shell 禁止、実行ファイルは許可 SDK だけ）。1 つの argv だけ。configure など前段は最初に一度手で行う。
- `mode`: `restart`（build してから command を起こし直す。web の省略値）、`rerun`（build してから command を最後まで流し直す。ほかの省略値）、`native`（見張らない。Vite の HMR など。画面の記録だけ使う）。
- `debounce_ms`: 100〜5000、既定 400。

restart / rerun の run は、unit の中で command の代わりに見張り役（`python -m app.project_lab.live`）が動く。状態は `.controldeck/live/<run_id>.jsonl`（`phase`: idle / building / running / exited / failed）。画面には鍵付き入口の HTML だけに live.js が入り、再読み込み・状態・AI の知らせ（`.controldeck/live/<run_id>.notes` に 1 行書く）を受け、「記録」を入れると操作と気づきが `.controldeck/feedback/<run_id>.jsonl` に溜まる（入力は値を送らず長さだけ）。実行のメモリ上限は Project Lab の設定 `run_memory_max_mb`（既定 2048、512〜16384）。

manifest の例（`.controldeck/project.json` の profiles の要素）:

```json
// Python の Web サーバー（保存で起こし直す。preview の鍵付き入口へ繋がると画面が読み込み直される）
{"id": "web", "label": "Web", "type": "web", "command": ["python3", "app.py", "--port", "{port}"],
 "watch": {"paths": ["**/*.py", "templates/**"], "mode": "restart"}}

// Python のテスト（保存で最後まで流し直す。結果は状態ファイルと journal）
{"id": "tests", "label": "pytest", "type": "test", "command": ["pytest", "-q"],
 "watch": {"paths": ["**/*.py"], "ignore": ["docs/**"], "mode": "rerun", "debounce_ms": 600}}

// C++（cmake でビルドしてから ctest を流し直す。configure は最初に一度 `cmake -S . -B build`。メモリは設定で増やす）
{"id": "cpp", "label": "ctest", "type": "test", "command": ["ctest", "--test-dir", "build", "--output-on-failure"],
 "watch": {"paths": ["src/**", "tests/**", "CMakeLists.txt"], "build": ["cmake", "--build", "build", "--parallel"], "mode": "rerun"}}

// Vite（HMR はアプリ自身。見張り役は使わず、画面の記録だけ使う）
{"id": "dev", "label": "Vite", "type": "web",
 "command": ["npx", "vite", "--port", "{port}", "--host", "{host}", "--strictPort", "--base", "{base}"],
 "watch": {"mode": "native"}}
```

## 4.1 プロジェクトの削除

置き場（CodeDEV）へフォルダを置けば自動で並ぶ一方、消す手段が画面に無かった。
プロジェクト情報（ⓘ）のメニュー最下部へ、線で区切って「プロジェクトを削除」を置く。
破壊的操作なので確認ダイアログを挟む。

- 権限は `project_lab.delete`。`apps.delete` / `files.delete` と同じ扱いで、preset では
  administrator だけに付く（operator には配らない）。
- 境界の検証は既存の `resolve_project` に任せる。CodeDEV の外・symlink 脱出・
  `..`・先頭 `.` はそこで弾かれる。その上で root 自身でないことだけ追加で確かめる。
- CodeDEV 直下が symlink の場合は link だけを外し、指す先には触れない。
- 先に 2 つを断る。**実行中**（走っている systemd unit が消えたフォルダを掴んだまま
  残り、ログも成果物も宙に浮く）と、**公開中**（ここで消すと GitHub 側の Pages と
  branch だけが残り、画面からは取り下げられなくなる）。どちらも 409 で理由を返す。
- 監査ログへ `project_lab.project.delete` を記録する。

## 5. 実装順

1. 公開schema固定、専用Runner API/UI、入力・出力・承認・履歴、PC/390/320 E2E。
2. Project Lab core discovery、manifest schema、read-only artifact browser。**完了**
3. durable ProjectRun/ProjectArtifact migration、systemd CLI/test、log/cancel/error。**完了**
4. Web proxy/static HTML/graph renderer、artifact差分。**Web proxyとartifact差分完了**
5. LLM評価、OpenCode patch preview、回帰評価。

各段階を独立PRとし、既存workflow/app/OpenCode APIを壊さない。

## 6. 完了判定

- run-only権限の通信応答にworkflow definition、node、edge、config、runtime/secret値が含まれない。
- draft変更は再公開までRunnerへ反映されず、実行も公開版を使う。
- 320pxで公開アプリ選択→入力→実行→typed output/承認が操作できる。
- CodeDEV外path、symlink escape、文字列shell command、任意proxy portを拒否する。
- CLI/Web/static/artifact/errorの各E2E、backend全test、frontend build、実サービスで確認する。
- `docs/implementation-status.md`、README、API/運用説明を更新する。
