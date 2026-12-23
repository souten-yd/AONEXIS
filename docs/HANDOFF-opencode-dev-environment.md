# 引き継ぎ: OpenCode で全ての開発ができるようにする（開発用サンドボックス 第 2 段階）

最終更新: 2026-11-21（Opus、P1 完了）。全体の順番は `docs/ROADMAP.md`、計画と方式の評価は `docs/PLAN-opencode-dev-environment.md` の「開発用サンドボックス 第 2 段階」。
この文書だけで、まっさらな AI が続きを始められるように書く。進捗が動いたら、同じ PR の中で「作業一覧」と「作業記録」を直す。

## GitHub の連携（2026-12-22）

管理者が OpenCode 設定 → 開発ワークフロー → GitHub 連携（箱の中継）をオンにして保存する。Git とログイン済みの gh が必要。
起動済みの会話サーバーは作り直した後に有効になる。切ると既存の中継も次の要求から拒否する。ホスト用の github_cli と箱用の github_box は別で、どちらも初期値はオフ。
OpenCode の標準ゲートウェイを使う箱が対象。通信制限を有効にした OpenCode や、開発用の別の作業場には付けない。
Nexarch は管理者が作成した公開区分（public・open・dev）の開いたチームで、書き込み可能な OpenCode・Claude・Codex 担当に付く。共有 worktree の本体 .git は引き続き読み取り専用。

箱の gh は http_unix_socket、Git は git-remote-https を使い、同じホスト中継に届く。GitHub のログイン情報はホストだけで読み、箱には渡さない。
許可した箱のプログラムはアカウントの権限で非公開リポジトリや GitHub API を操作できる。信用できる作業だけに使う。スキルやコマンド禁止規則は API 全体の権限制限にはならない。
ホストは github.com の Git 通信、api.github.com と uploads.github.com の API のみ中継する。認証管理・秘密管理の一部の経路は拒否し、外部への転送を追わない。Git LFS・Enterprise・転送先での資産取得は未対応。

## 目的と利用者の決定（時系列）

- 2026-11-21: 「Claude や Codex を使わなくても、ローカル LLM と OpenRouter などの API を使って、ControlDeck の拡張機能や別の新しいソフトを開発したい」。新しいコードは podman の箱と OpenCode でかなりできるが、**ControlDeck 本体の機能の開発が課題**。
  - 想定: リポジトリの写しで開発 → 動作確認はホストの ControlDeck の API で評価 → LLM ランタイムは箱で開発しても、モデルと GPU はホストのものを使う（モデルのフォルダに届く必要がある）→ 更新で本体へ入れる。
  - 「私の方法も、Web で見つけた方法もフラットに評価して」「既存のコードを流用し、車輪の再発明・同じコードの重複をしない」。
- 2026-11-21: Project Lab の preview（鍵付きの入口と WebSocket の中継、#494）を使い、**利用者が箱の作業中の画面を見て触り、その操作と気づきを記録して改善に使えるように**。「HMR をうまく使えないか」。
- 2026-11-21: OpenCode からの Web・ソフトの動作確認に **Project Lab を使えるように**。
- 2026-11-21: 本番のモデルは**いつでも止めてよい**。開発役は **OpenRouter（残高 3 ドル）に切り替えてよい**。止まったらローカル GPU かフロンティアで続ける。予算の都合で **Fable は使わない**（画面の設計も Opus と Sonnet）。
- 2026-11-21: ばらばらの計画を 1 つにまとめる（`docs/ROADMAP.md`）。**まずこの仕事（OpenCode で全ての開発）を優先**し、引き継ぎ文書を PR・マージしてから次へ進む。使いにくい点・限られる点は正直に書き、対策を示す。

## いまの状態

- 計画: 確定（`PLAN-opencode-dev-environment.md` 第 2 段階、`ROADMAP.md`）。
- P1（安全）: 完了（実機で確認）。箱ごとの pod と中継。箱の開発役のモデルは順番方式で実装済み（実機の確認待ち）。次は P2a。
- 作業場の「保存と中断・再開」のルール: 実装・単体テスト・E2E 済み（2026-11-22。実機の再起動・停電相当・本番のモデルでの確認は Opus が行う）。
- P2〜P6: 未着手。

## 作業場の保存と中断・再開のルール（2026-11-22 実装）

利用者「作業場のコードはどういうタイミングで実際に保存されるのか。途中で停電や再起動した場合はどうなるのか。中断して再開できるのか」。実装は `maintenance/workspaces.py`（autosave・restore_interrupted・main_progress・merge_main）と `workflows/chat_persist.py`（ターンの終わりの呼び出し・モデルの切り替え・resume）と `integrations/opencode/chat_server.py`（switch_model）。

| 場面 | 何が起きるか |
|---|---|
| いつ保存されるか | OpenCode の回が終わるたび（成功・失敗・止めた、どれでも）に箱の中でコミット。変更が無ければしない。メッセージ「作業途中の保存 #n（会話 <id> のターン）」。取り込みは今までどおり 1 つの PR（squash・本文に保存の回数） |
| ディスクの空き | 下限（設定 `workspace_min_free_gib`・既定 15 GiB）を下回ると自動保存を飛ばして会話に「ディスクの空きが少ないので保存できません（残り n GiB）」。新しい作業場も断る。下限の 2 倍未満はカードに注意 |
| ControlDeck の再起動・停電 | 起動時に 1 回裏で: ① 残った `.git/index.lock` を箱の中に git の process が無ければ消す ② 生成中のまま止まった作業場の会話を「中断（ControlDeck の再起動）」にする ③ 中断にした会話の作業場と lock が残っていた作業場だけ、未保存の変更を保存する（止まっている箱を全部は起こさない）。別スレッドで動かし、サービスの起動復旧を待たせない。同じ作業場の保存は 1 つずつ |
| 中断した回の続き | 中断・止めた・失敗した回のメニュー「続きから」で同じ OpenCode セッションへ（同じ回の二重の再開は 409）「前回は中断されました（理由）。git log・git status と ToDo を確かめて、残りを続けてください」を送る。セッションが無ければ新規で前回の ToDo を渡す |
| モデルが使えなくなった | 上限・残高切れ・レート制限で失敗したら、順番（chain）の次のモデルで同じ依頼を続ける（会話に 1 行） |
| main が進んでいた | カードに「元の main が n 件進んでいます」（export.git で数える・10 分キャッシュ）。取り込むとき箱の中で main を取り込み、ぶつかったら merge を中止して「OpenCode に直させる」ボタン（bundle は export.git の隣へ作り、fetch の間だけ箱へ readonly で見せて必ず消す。取り込んだ main は箱の中の `refs/controldeck/main` に残り、OpenCode にはそれを merge させる。取得元は `ext::`・`-` 始まりを拒む） |
| 作業中に消すとき | 「OpenCode が今も作業中です。止めてから消してください」（一覧に「・OpenCode が作業中」の印） |


## 開発対象と機能（2026-11-22）

作業場は「ControlDeck の改修か」ではなく**機能**で分ける。meta の `capabilities`: `llm`（ローカル LLM を借りる）・`tools`（ControlDeck の道具＝MCP）・`mirror`（ControlDeck の複製）・`gpu`（P4 未実装）。開発対象 preset: `app`（tools・branch）、`llm_app`（llm・tools・branch）、`controldeck`（llm・tools・mirror・pr。元が本体のときだけ）。強制は中継の起動引数（`--allow-llm`/`--allow-tools`）、`model_chain`、箱の環境、`mirror_start`、`adopt` で行い、画面は選ぶだけ。作成権限は controldeck と gpu が settings.manage。実装は `maintenance/workspaces.py`（PRESETS・plan・required_permission）と `sandbox.py`（Sandbox.capabilities）。

**作るアプリがローカル LLM を使う標準の変数**: `llm` のある箱の中には `OPENAI_BASE_URL`（`http://127.0.0.1:<中継のポート>/api/v1/llm/v1`）と `OPENAI_API_KEY=sandbox`（意味の無い値。本物は渡さない）が入る。作るアプリは OpenAI 互換の標準の書き方でそのまま呼べばよい（ControlDeck 専用の書き方は不要）。`llm` が無い箱は中継が 403 を返す。

## 実機で確かめた事実（2026-11-21、podman 4.9.3）

- 今の箱は `podman run --network host`（`sandbox.py::container_argv`）。箱の 127.0.0.1 はホストと同じ。
- ゲートウェイ（`models_mgmt/gateway.py::_authorize`）は loopback＋`x-requested-with: ControlDeck` なら鍵を見ない。**箱から本番のモデル一覧・chat・モデル切り替え（`/load`）を鍵なしで呼べた。**
- `opencode_config` は本番のゲートウェイ鍵を、箱のホームの `opencode.json` に平文で書いていた。
- `--network pasta`: 箱からホストへは届かない（127.0.0.1・LAN の IP とも）。インターネットには出られる。
- `pasta:--map-gw`: ホストへ届くが、本番からは送り元が 127.0.0.1 に見え、鍵なしで通る。
- `podman pod create --userns=keep-id --network pasta:-T,<ポート> -p 127.0.0.1:<ポート>:<ポート>`: pod の中は互いに 127.0.0.1 で届き、ホストへは `-T` で許したポートだけ、ホストからは `-p` のポートだけ見える。uid は 1000 のまま。
- ControlDeck は `0.0.0.0:8765` で待ち受けている。
- 本番のゲートウェイには OpenRouter の 2 モデル（`cloud:openrouter/deepseek/deepseek-v4.1-flash-1017`、`cloud:openrouter/qwen/qwen4-max`）が登録済み。
- Project Lab に「利用者の操作を検知・記録する仕組み」はまだ無い（全ブランチ・作業ツリーを探した）。あるのは preview の鍵付きの入口と WebSocket の中継（HMR）。要素を選ぶ処理は Workflow の `ScrapeViewer.tsx` の `PICKER_SCRIPT`（`cssPath`）にある。
- Project Lab の実行（`project_lab/runs.py::_launch`）: systemd の一時ユニット、書けるのはプロジェクトだけ、メモリ 2GB、CPU 200%、同時 3 本、対象は CodeDEV の中だけ。LLM による評価は未実装（`llmEvaluation: False`）。ControlDeck の MCP に実行の道具は無い（ファイルの受け渡しの許可だけ）。
- （P2a 前の事実）箱の OpenCode には ControlDeck の MCP を載せていなかった。P2a で、中継経由の bridge として載せた（`sandbox.py::opencode_config`）。

## CLI の箱（Nexarch の Claude・Codex と AI アシスタントの OpenCode。2026-11-30、第 3 段）

利用者の決定（2026-11-29、memory nexarch-no-sandbox-claude-codex の改定）: Nexarch・AI アシスタントから開く Claude・Codex・OpenCode は箱で動かす。①外への通信は許可した宛先だけ ②守る資料（knowledge の patents・standards、Noesis の金庫、data 全体）はクラウドの CLI の箱に見せない ③秘密（ゲートウェイの鍵・鍵の保存庫・Cookie・gh の token・~/.ssh）は置かない ④本番の操作は ControlDeck の道具（ops）で渡す（「本番モード」は作らない）。**ターミナル（tmux）は制限しない**（ターミナルから開いた Claude・Codex は箱の外のまま）。実装は `maintenance/cli_box.py`・`egress_proxy.py`・`box_forward.py`・`commander/team_runner.py`（`_build_boxed`）、AI アシスタントは `integrations/opencode/provider.py`（`_BOX_LINKS`・`_launch`）。

**方式の比較（実機 podman 4.9.3 + pasta、外向きを塞ぐ手段）**

| 方式 | 結果 | 採否 |
|---|---|---|
| pasta の経路オプション（`--no-copy-routes --no-copy-addrs --no-map-gw`） | podman が付け直し、箱から 1.1.1.1:443・LAN のルーターへ届いた | 不可（外向きを塞げない） |
| 箱の中で既定経路を消す | 箱は root でなく CAP_NET_ADMIN が無い | 不可 |
| iptables・nftables で出口を絞る | rootless では触れない | 不可 |
| **`--network none` ＋ Unix ソケット**（箱の中の `box_forward` が 127.0.0.1 のポートをソケットへ橋渡し） | 直接の外向きが無い（1.1.1.1・LAN・ホストの 127.0.0.1:8765 すべて届かない）。外へは許可リスト proxy のソケット 1 本だけ | **採用（Claude・Codex）** |
| pod（pasta）＋中継の `-T` 1 ポート | ホストへは中継 1 ポートだけ。外へは直接出られる | AI アシスタントの OpenCode に採用（Zen・Go の API へ直接つなぐ・会話サーバーをホストから呼ぶため。守る資料・秘密は元々見えない） |

**外向きの許可リスト**（`egress_proxy.py`・箱の外で動く共有の 1 本・CLI の種類ごと）: `CONNECT host:443` の宛先ホストで判定。Claude: api.anthropic.com・claude.ai・platform.claude.com・console.anthropic.com。Codex: api.openai.com・chatgpt.com・auth.openai.com。OpenCode: opencode.ai。許可外・IP 直指定・443 以外・平文 HTTP は 403 で断り、`data/sandboxes/.egress/denied.jsonl`（0600）に記録。名前の解決結果が公開アドレスだけのときだけ通す。計測・エラー送信（statsig など）は許可せず、箱の環境で出させない（`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` など）。実機で、Claude は 3 つの許可先だけで動き、断られたのは mcp-proxy.anthropic.com、Codex は oaiusercontent.com（ファイル保管）と ab.chatgpt.com（計測）だった（どちらも本来の作業に不要）。GitHub は許可していない（箱の中で push・fetch しない。取り込みは今までどおりホスト側）。

**箱の中身（Claude・Codex）**
- 見えるもの: 作業場の写し（チームの worktree。読み取りの担い手＝explore・review は**読み取り専用**）・git の worktree 用の場所（worktree の分だけ書ける）・CLI 自身（npm の prefix、読み取り）・依存（元の venv・node_modules は overlay の読み取り）・この実行の HOME（`data/sandboxes/.cli/<id>/home`。ログインの写しだけ。終わりに消す）・実行ごとの `/tmp`・ホストの `/usr`・`/etc`・`/opt`（読み取り）。
- 見えないもの: data 全体（`.cli/<id>` の道の空の親だけ）・~/.ssh・~/.config/gh・~/.claude・~/.codex（箱の HOME は別）・他の作業場・ゲートウェイの鍵。マウントは `cli_box.guard` が起動前に検査し、守る場所を含む・守る場所の中なら起動しない（`files._deny_roots` と data を再利用）。
- 環境: PATH・HOME・LANG・プロキシ・CLI の設定フォルダだけ。API キーの環境変数は渡さない（`accounts.API_KEY_ENV`）。Claude は `forceLoginMethod=claudeai`、Codex は `forced_login_method="chatgpt"`（定額のログインだけ）。
- ログイン: 定額のログインのファイルだけを実行ごとの HOME へ写す（Claude: `.credentials.json` と最小の `.claude.json`、Codex: `auth.json`）。箱の中でトークンが更新されたら、終わりに元へ書き戻す（壊れた写しでは戻さない）。
- ControlDeck の道具: 実行ごとの中継（`sandbox_gateway --uds`。担い手は `MCP_ALLOWED_TOOLS` だけ、チームリーダーは `--mcp-api /api/v1/commander/leader-mcp --any-tool`）。本物の token は箱の外の中継だけが持ち、箱の橋渡しには偽の値（`box`）を渡す。ops の道具は作業場に `ops` を付けた箱だけ（既存の仕組み。AI チームの担い手には付けない）。
- codex は自身の bwrap がこの機械で使えないので、箱の中で `-s danger-full-access`（箱が隔離）。チームの「サンドボックスなし」設定（`codex_without_sandbox`）と画面のメニューは廃止し、箱の印（`boxed`）に置き換えた。**箱を切る設定は無い**。

**AI アシスタントの OpenCode（監査 2）**: `--network host` をやめ、設定フォルダごとの pod（pasta `-T <中継のポート>`、会話サーバーは serve のポートだけ `-p`）と中継（`sandbox_gateway --allow-llm --allow-tools --any-tool`）で動かす。箱の設定にはゲートウェイの鍵も本物の MCP token も置かない（baseURL は中継、token は `box`）。実機で、ホストの 127.0.0.1:8765 へ届かないこと・中継へ届くことを確認。中継に載らないもの（チームリーダーの別の MCP の口・ゲートウェイ以外の直結のエンドポイント・ターミナルの TUI）は従来の host network のまま（残り）。

**実機の確認（2026-11-30）**: Claude（定額のログイン）が箱の中でログインし、作業場に `hello.txt` を作って `DONE` と返した。Codex（ChatGPT のログイン）が箱の中で `codex.txt` を作って `DONE` と返した。`dev-check` の合格とあわせて、チームの実運用（長い実行・試験を流す変更）は本番で評価する。

**開発への影響**: 箱の中の Claude・Codex は既定では GitHub・npm・PyPI へ出られない（取り込みは今までどおり作業場の写し→PR）。ControlDeck の開発は元の venv・node_modules を読み取りで共有するので、試験・ビルドは箱の中で流せる。無進行の見張り（IdleWatch）は箱の中の CPU を数えられない（出力が止まって 30 分たつと止める。長い無言の試験は注意。残り）。

## ファイル地図

| 場所 | 役割 |
|---|---|
| `backend/app/maintenance/sandbox.py` | 箱（作成・pod・ミラー・箱の中の OpenCode の設定・CLI）。`container_argv` は OpenCode のプロジェクトの箱（`integrations/opencode/provider.py`）と共有 |
| `backend/app/maintenance/sandbox_gateway.py` | （P1 で新設）箱の外で動く中継。箱からホストへの唯一の口 |
| `backend/app/models_mgmt/gateway.py` | LLM ゲートウェイ（OpenAI 互換、`/api/v1/llm/v1`）。`resolve_instance`・外部 API への送信 |
| `backend/app/models_mgmt/cloud.py` | 外部プロバイダ（OpenRouter など）、呼び出し元ごとの送信の許可、費用・残高・月の上限 |
| `backend/app/project_lab/runs.py`・`webview.py`・`router.py` | Project Lab の実行・preview の中継（鍵付きの入口・WS）・API |
| `backend/app/addons/agent_mcp.py` | ControlDeck の MCP（`control_deck.report`・`research` など）。P2a で `lab_*` の実行の道具を足した（箱へは中継が許可の道具だけ通す） |
| `backend/app/resources/router.py`・`addon_runtime/resources.py`・`models_mgmt/resource_provider.py` | GPU の broker と貸し出し（P4 で `sandbox:<名前>` を足す） |
| `backend/app/models_mgmt/radiance.py` | podman に GPU を渡す実例（`--device /dev/kfd --device /dev/dri --group-add keep-groups`） |
| `backend/app/models_mgmt/runtime_provider.py` | ランタイムの共通部分（P5 の `dev:` 登録で使う） |
| `frontend/src/features/workflows/ScrapeViewer.tsx` | 要素を選ぶ処理（P2 で部品として切り出す） |
| `backend/app/maintenance/self_update.py` | 本番の更新（正式 Release だけ取り込む） |

## 役割とモデル（2026-11-22）

（2026-11-22 追記）モデルを選ぶ場所は設定シートの「既定のモデル」と役割の表（7 役割。相談＝`advise` が Auto Advisor の相談先）だけ。開発担当（developer）は「開発」と同じモデル。古い `developer_model`・`advisor_model` は読むときに roles へ移す（`provider._migrate_role_models`）。

段の順（計画 → 作る（調査・簡易検証は作るモデルの子エージェント）→ 確かめる（最終検証・評価））で、役割ごとにモデルを持てる。どの役割にもどのモデルでも選べる（2026-11-22 利用者「変な制限は設けなくて良い」）。同じモデルが続けば載せ替えは起きず、別のローカルはゲートウェイが順番に載せ替える（生成中の要求は最後まで返り、割り込んだ要求は待つ。実測）。全ての役割の agent にモデルを明示する（空だと子は呼んだ側のモデルを引き継ぐ）。決まりは `backend/app/integrations/opencode/roles.py`、本番の session は `provider._workflow`、作業場は `sandbox.box_roles`（箱の meta の `roles`、無ければ既定: 最終検証は計画 → `reviewer_model_for` → 開発と同じ）。作業場では `llm` が無い箱はローカルを選べない（無視して既定へ）。

## 守ること

- 箱に秘密を置かない（ゲートウェイの鍵・Cookie・利用者のトークン）。鍵が要るなら箱の外の中継が付ける。
- 箱からホストへの口は中継だけ。新しい道（MCP・Project Lab・GPU の申し込み）も中継に許可のパスとして足す。中継を通らない道を作らない。
- OpenCode のプロジェクトの箱（AI アシスタント用）の振る舞いは、意図して変えるとき以外は変えない（`container_argv` の既定はそのまま）。
- GPU のリセットを箱からさせない（SMU14）。VRAM を分ける仕組みは無いので、GPU は broker で借りたときだけ渡す。
- 記録（P2）は利用者がオンにしたときだけ。入力の値は既定で伏せ、パスワードは残さない。外部のモデルで読むときは呼び出し元ごとの送信の許可に従う。
- テストは `env -u CONTROL_DECK_CONFIG`（外さないと本番 data に書く）。
- `AGENTS.md` の規約（shell=True 禁止、秘密をログに出さない、パス検証、監査）。

## 開発と検証の手順（環境の落とし穴）

- 本番は `/data1tb/ControlDeck/app-strata`（main）。ここでブランチを切らない（自動更新が止まる）。作業は別の作業ツリーで（`git -C /data1tb/ControlDeck/app-strata worktree add -b <ブランチ> <場所> origin/main`）。
- backend のテスト: `cd backend && env -u CONTROL_DECK_CONFIG /data1tb/ControlDeck/app-strata/.venv/bin/python -m pytest -q -p no:cacheprovider`。全体で落ちる既知のフレーキーがある（メモ: 全体実行でだけ落ちる 4+1 件）。main でも落ちるかで切り分ける。
- 箱の中で `./deck.sh test` を流すと、空の venv を作って PyPI へ取りに行き止まる。元の venv の python で pytest を直接流す。
- 箱の node_modules は podman の `:O`（一時的な重ね合わせ）。`sandbox exec` の中の `npm install` は終わると消える。依存を足したら同じ exec の中で build まで行う。
- `./deck.sh sandbox` は本番の設定で動く（箱は本番 data の `sandboxes/` の下に作る）。試しの箱は確かめたら `destroy` する。
- podman 4.9 の既定のネットワークは slirp4netns。pasta は明示する。`host.containers.internal` は podman 5.3 以降が前提なので使わない。
- 画面の E2E は `./deck.sh e2e`（ポート 18765 の検証用インスタンス）。

## 作業一覧と状態

| 段 | 項目 | 状態 | PR |
|---|---|---|---|
| 計画 | 方式の評価・段階・全体計画・この引き継ぎ | 完了 | 本 PR |
| P1 | 箱ごとの pod（pasta、`-T` は中継のポートだけ、`-p` はミラーのポート） | 完了 | 本 PR |
| P1 | 中継 `sandbox_gateway.py`（許可: モデル一覧・chat・許可した箱だけ `/load`。鍵・Cookie を渡さない。32 MiB・同時 4・ストリーム。外部のモデルは既定で断る） | 完了 | 本 PR |
| P1 | `opencode_config` から本番の鍵を外し、中継を向ける | 完了 | 本 PR |
| P1 | 実機: 箱から本番へ直接届かない・許可外は 403・箱の OpenCode が中継越しに会話できる | 完了（`implementation-status.md` 2026-11-21） | 本 PR |
| P1 | 箱の開発役のモデルは順番（`DEFAULT_MODEL_CHAIN`: Go の GLM-5.3 → Zen の無料 2 つ → ローカル LLM。`--run` は上限・残高切れ・レート制限で次へ、`models` で変更。根拠: 利用者 2026-11-21「GLM を使い切り、無料で高性能なものを順次」） | 実装済み（実機の確認待ち） | 本 PR |
| 開発の作業場 1 段目 | 関門 `./deck.sh dev-check`・開発のスキル `controldeck-development`・レビュー役を別のモデルに（作業がローカルなら最初の外部、外部ならローカル）・目録の道具が手書きの説明を残す／venv を作らない・箱の git の作者 | 実装・単体テスト済み（実機の箱でのレビュー役の動作は未確認） | 本 PR |
| 開発の作業場 2 段目 | AI アシスタントの OpenCode の会話から作業場（箱）を選ぶ・作る・消す。箱の中で `opencode serve`（serve_port・pod の公開）・作業場の API・画面・持ち主の確認 | 実装・単体テスト・E2E 済み（実機の箱での会話は未確認。秘密の会話の network none は段 2 の別作業） | 本 PR |
| 開発の作業場 3 段目 | 作業場の結果のカード（差分の要約・関門を Job で・取り込む）。本体は GitHub に PR（マージしない・settings.manage）、CodeDEV は元のリポジトリへ ws/<名前> のブランチ | 実装・単体テスト・E2E 済み（実機の push・gh・箱の中の関門は未確認）。安全: ホストでは box.repo の中で git を動かさない（箱の中で調べ、export.git へ fetch して比べる・push する）。設定（meta）は箱の外 `<sandboxes>/.meta/` へ移し、古い箱は検査して移す | 本 PR |
| 開発の作業場 4 段目 | 行ごとの差分（export.git から・256KB で打ち切り）と、結果のカードの「マージ」（settings.manage。前提・区分 L0/L1/L2・L2 は確認の文言。`gh pr merge --squash --delete-branch --match-head-commit`。Release はしない） | 実装・単体テスト・E2E 済み（実機の `gh pr merge` は未確認・モック） | 本 PR |
| 開発の作業場 5 段目 | Project Lab へ「プロジェクト｜作業場」の切り替えと作業場のカード（進み具合の API を 1 本: 会話の meta と会話サーバーから。変更の数は U2 の `changes`）。AI アシスタントの選択欄は「➕ 新規作成」のすぐ下に「🧪 ＋ 新しい作業場」（利用者の決定。外のボタンは作らない）、その下に optgroup「CodeDEV のプロジェクト」「作業場（一時）」（値 `__ws_new__` は不変） | 実装・単体テスト・E2E 済み（実機の箱での会話サーバーは未確認・meta と状態ファイルで代用） | 本 PR |
| 保存と中断・再開 | ターンの終わりの自動保存・起動時の立て直し（index.lock・生成中のまま・未保存）・続きから・ディスクの下限・main の進みと取り込み前の merge（ぶつかりは OpenCode に直させる）・モデルの切り替わりの 1 行・作業中の削除の確認 | 実装・単体テスト・E2E 済み（実機の再起動・停電・本番のモデルでの確認は Opus が行う） | 本 PR |
| P2a | ControlDeck の MCP に Project Lab の実行の道具（開始・状態・ログ・停止・preview の URL）。中継で箱にも見せる | 実装・単体テスト済み（実機は未確認）。`lab_projects/run_start/run_status/run_logs/run_stop`、中継に MCP の 2 パスと許可の道具、箱の持ち主 `--owner`、環境変数ファイル、箱の bridge | 本 PR |
| P2b | 箱の作業ツリーを Project Lab の run として開く。podman の `--cgroups=split` で preview のポートの確認が通るか実機で | 未着手 | — |
| P2c | 見張りモード（Vite 以外にも）。manifest の `watch`（paths・ignore・build・mode: restart/rerun/native・debounce）、見張り役 `live.py`（watchfiles → build → command を unit の中で）、鍵付き入口の HTML への `live.js` 差し込み、WS `__cd/live`（status・reload・note、画面の記録を `.controldeck/feedback/<run_id>.jsonl` へ）、AI の知らせは `.controldeck/live/<run_id>.notes` に 1 行書く。実行のメモリ上限は設定 `run_memory_max_mb`。Vite は native（HMR はアプリ自身）で、記録だけ使う | 実装済み（単体テスト 43 件）。実機（systemd・Vite・iPhone・C++）は未確認 | — |
| P2d | 実行の結果・ログ・成果物の差分・撮影・気づきを `control_deck.report` で評価として出す | 未着手 | — |
| P2e | 記録中の表示・気づきボタン（スマホは長押しで要素を選ぶ）・評価の画面（Opus と Sonnet） | 未着手 | — |
| P3 | ミラーの LLM 要求を中継経由でホストへ | 実装・単体テスト済み（実機は未確認）。`mirror_config` が `llm_upstream`（箱の中の中継）を書き、ミラー（ISOLATED）のゲートウェイと内部の AI 機能が上流へ送る。中継は機密の印を通す | 本 PR |
| P4 | GPU の貸し出し（`sandbox gpu <名前> acquire/release`、broker の `sandbox:<名前>`、期限切れで回収） | 未着手 | — |
| P5 | 箱のランタイムを `dev:<箱>/<モデル>` で本番のゲートウェイへ一時登録し評価 | 未着手 | — |
| P6 | 試運転: W2 の最初の項目（`HANDOFF-web-collector.md`）を箱の OpenCode にやらせ、PR → Release まで | 未着手 | — |

## Claude が要る部分を減らす: 画面の見た目（2026-11-22）

- 課題: OpenCode の GLM は画像を読めないので、作った画面の見た目は Claude（Opus）が目で見ていた。
- 仕組み: `./deck.sh ui-review <png...> [--spec 説明]`（`app/maintenance/visual_review.py`）が、E2E の撮影を本番のゲートウェイの「画像を読めるローカルのモデル」へ送り、`{"issues":[{severity,where,what,fix}],"summary"}` を返させる。cloud: は使わない（機密の印も付ける）。モデルが無ければ「未実施」。1 回 4 枚まで、縮めず、4 MB 超は飛ばして記録。
- 関門: `dev-check` の「画面の見た目」。frontend を変えたとき、`frontend/test-results/**/*.png`（frontend の変更より新しいもの）が無ければ不合格、high で不合格、medium は注意、モデルが無ければ未実施。`--skip-visual` で外せる（報告に「外した」と出る）。
- 使い方: 画面を変えたら E2E で 320 と 1280、ライト・ダークを撮り、dev-check を通す（スキル `controldeck-development`）。
- 限界: モデルの目は Opus より粗い。high を見落とす・過剰に挙げることがある。最終の見た目の判断（デザインの良し悪し）は人・Opus。

## 不具合と課題の一覧（開発中に見つけたもの）

見つけたら、ここに足して優先度を付ける。直したら状態と PR を書く。

| # | 内容 | 影響 | 優先 | 状態 |
|---|---|---|---|---|
| 1 | AI アシスタントの OpenCode の「プロジェクトの箱」（`provider.py` が `container_argv` を pod 無しで使う）は今も `--network host`。箱の中から本番のゲートウェイへ鍵なしで届き、`/load` も呼べる | 開発用の箱と同じ穴。ただしこちらはゲートウェイを使うのが本来の用途 | 中 | 未着手。P1 の中継（許可のパスを絞る）をプロジェクトの箱にも使うかを決める |
| 2 | （済み: 9 を参照）本番 data の `sandboxes/` に、過去の作業の箱が約 30 個残っている（`cite`・`diag`・`vp`〜`vp6` など）。OpenCode のプロジェクトの箱の一時フォルダ（`project-tmp` など）も同じ場所 | ディスクと見通し。古い箱は中継のポートを割り当て直す | 低 | 未着手。中身（未 push のコミット）を確かめてから片付ける。`sandbox list` に最終使用日と未 push の有無を出す |
| 3 | `opencode_config` は `provider._config_payload` を通すので、鍵が未発行だと本番に鍵を新しく作る（設定ファイルには入れない） | 副作用だけ | 低 | 未着手 |
| 4 | backend の全体テストで、回ごとに顔ぶれの変わるフレーキー。2026-11-22 の保存と中断・再開の開発では 3 回連続で `test_patents.py::test_search_and_claim_chart_use_the_shared_knowledge` が選択テストの中でだけ落ちた（単独では合格・順序依存。開発した領域とは無関係） | 判定が揺れる | 低 | 既知（メモ） |
| 5 | OpenCode Zen の無料モデル（`opencode/deepseek-v4.1-flash-free` など。保存・学習なしと公式に明記）は「OpenCode の中からしか使えず、他の道具は 403」（opencode.ai/docs/console/harnesses）。ControlDeck のゲートウェイを通せず、箱の OpenCode から opencode.ai へ直接繋ぎ、Console の API キー（`OPENCODE_API_KEY`）を箱へ渡すことになる | 「箱に秘密を置かない」と衝突。コードが外部へ出る（ControlDeck は公開リポジトリなので本体の開発なら影響は小さい。特許などの未公開情報は不可） | 中 | 登録欄を用意（設定 → API キー →「開発」、`sandbox new --no-zen` / `zen <名前> on|off`、`opencode --model opencode/deepseek-v4.1-flash-free`）。利用者がキーを登録したら箱で使える（Console のアカウント作成と、無料の範囲だけのキーが要る） |
| 6 | 中継のログに httpx の INFO（要求の URL）が 1 行ずつ重なる | 見た目だけ | 低 | 未着手 |
| 7 | （済み: 使っている 1 個以外の 12 個を無効化・セッション取り消し・監査あり、2026-11-21）本番の DB に管理者のアカウントが 13 個ある。ほとんどは過去の E2E・試験の使い捨て（`codex-*`・`e2e-*`・`mf-e2e`・`strata-acceptance-*`・`pb-analysis-test-*` など）。`sandbox new` は管理者が複数だと `--owner` を求める | 使い捨ての管理者が残るのは安全上よくない。E2E が本番に向いていた頃の名残 | 高 | 利用者の判断待ち（無効化か削除）。持ち主は `--owner souten` で指定して進める |
| 8 | MCP の `lab_*` の道具は本番の ControlDeck の中にあるので、本番が更新されるまで箱から見えない | 実機の通し確認が本番の更新待ち | 中 | v0.116 で確認済み（箱から 7 道具・lab_projects が動く） |
| 9 | `data/sandboxes` が見かけ 372GB（実際は約 3.4GB）。pytest の一時フォルダの 90GB の見かけの GGUF が、箱の共有 /tmp・プロジェクトの一時フォルダ・ホストの /tmp に溜まっていた | バックアップや容量の表示で巨大に見える | 高 | 直した（`tmp_path_retention_policy = "failed"`、箱ごとの /tmp）。古い箱 28 個も利用者の許可で消した（未 push の 2 件は `data/backups/sandbox-patches-20261121/`） |
| 10 | 検証用インスタンス（`./deck.sh e2e`）でターミナルと携帯の E2E が 22 件落ちる（main でも同じ顔ぶれ） | 画面の変更の確認でターミナル系が見られない | 中 | 未着手。ターミナルの実体（tmux）が検証用インスタンスで動くか調べる |
| 14 | E2E `model-provider-common`・`resource-load-profile-ui` が main でも落ちる（「閉じる」のボタンが 2 つで strict mode 違反・要素が見つからない） | モデル管理の画面の確認が E2E でできない | 中 | 直した（2026-11-22）。前者は画面shell刷新 ad73f23（☰ サイドバー）の「サイドバーを閉じる」が `name: '閉じる'` の部分一致で増えての strict 違反 → 閉じるを sheet の dialog で絞る。後者は退避(yield)機構の廃止 4deb560 で確かめる UI 自体が画面から無くなっていた → 後継の「Add-on への GPU の譲り方」パネルの表示・連動に読み替え（弱める保証の理由は implementation-status と spec 先頭に記載） |
| 15 | 検証中に見つけた別の既存 E2E 落ち（main・差分と無関係）: `llama-runtime-settings`（LLM 共通設定の summary「Deep Research」が「コンテキストに合わせた量」追加で 2 当たり＋GPU Broker による管理・最低常駐時間・drain 上限などの欄が 4deb560 で削除済み）と `frontier-models`（プロバイダカードの「API キー」欄が見つからない） | モデル管理・フロンティア画面の確認が E2E でできない | 中 | 未着手（2026-11-22、14 の検証中に見つける。14 の PR のスコープ外として切り出した） |
| 16 | E2E `assistant-plan`（4 件）・`assistant-claude-layout`（1 件）が main でも落ちる（`code_project` が空・作業フォルダが `__folder__` のまま） | 作業フォルダ・プランの E2E が確認に使えない | 中 | 直した（2026-11-23、Q3）。原因は作業場の一覧 `/opencode/workspaces` を模擬していなかったこと（画面は両方の一覧が届くまでフォルダ指定を名前に直さない）。spec に page.route を足した |
| 11 | AI アシスタントの OpenCode の会話サーバー（箱）が、使われなくなっても止まらない（次の会話を始めたときだけ止めていた） | host network・gh の設定が見える箱が何時間も残る | 高 | 直した（5 分おきの `idle_reap_loop`） |
| 12 | 「この会話は秘密」（`confidential_at`）の段 2。AI アシスタントの OpenCode は「プロジェクト×利用者」で 1 つの箱（host network）を会話の間で共有しているので、箱の中の webfetch・curl・パッケージ取得は止まらない。段 1 は ControlDeck の中の取得・検索と外部の LLM だけで、秘密の会話の OpenCode は「次の版で対応します」と断っている | 秘密の会話では OpenCode を使えない | 高 | 未着手。秘密の会話は専用の `--network none` の箱へ移し、ゲートウェイと MCP へは Unix ソケットの中継だけにする。OpenCode の会話の記録（ディスク）から同じ session を続ける。MCP のトークンに秘密の印を入れる（課題 1 の中継の設計と合わせる） |
| 13 | 箱の OpenCode の試験で Opus の監査が見つけた機械的な問題: (1) `test-catalog` を流すと目録の手書きの説明が消える (2) `./deck.sh test-catalog` が venv を作って PyPI へ取りに行く (3) 箱に git の利用者名が無い (4) 子のレビュー役は同じモデルで、これらに気づかなかった | Opus の監査が要る。外部取得の禁止に反する | 高 | 直した（開発の作業場 1 段目: 説明の引き継ぎ・既存 venv の利用・箱の git の作者・別モデルのレビュー役と `dev-check`）。実機の箱での通しは未確認 |
| 14 | 箱の設定 `sandbox.json`（source・git_common_dir・overlays・ポート・owner・origin）が箱の書ける `box.path` の中にあり、箱の AI が overlays に `~/.ssh` などを足すと、次にホストが作る podman の引数で見せられた。ホストの git を box.repo の中で動かすと `.git/config`（fsmonitor・credential.helper・sshCommand・insteadOf）・フックもホストの権限で動く（2026-11-22 の監査） | 箱の隔離を破れる。L2・安全 | 最高 | 直した（開発の作業場 3 段目の同じ PR）: meta は箱の外 `<sandboxes>/.meta/<名前>.json`（0700・0600）、古い箱は検査して移す、load のたびに検査（git_common_dir・overlays は 2 種類だけ・ポート範囲・型）。ホストでは box.repo の中で git を動かさず、箱の中で調べ、export.git へ fetch して比べる・push する。実機の podman での通しは未確認 |
| 16 | ローカル LLM の載せ替えに調停役が無く、箱の OpenCode が開発（Strata の qwen-flash-next）と調査（Maya-S の maya-deepseek-xs）を交互に呼ぶと、別々のモデルが互いを降ろそうとし、解放の見送り・Strata の操作ロックの取り合いで、待てば通る要求が 300〜660 秒待って 503・500 になった（理由もログに無かった） | 開発が止まる | 高 | 調停役 `models_mgmt/swap_scheduler.py`（2026-11-22、ブランチ feat/gateway-swap-scheduler）で直した。待たせて 503 にせず、載せ替えは実行中が 0 のときに 1 回だけ。**本番での確認が残る**: 交互の要求・長い生成中の割り込み・同時の 3 モデル。Strata・Maya・Radiance の読み込みの実測は load_profiles に記録されない（llama.cpp だけ）ので、見込みは調停役が自分で測った載せ替えの所要時間（無ければ 60 秒） |
| 17 | 作業場の結果のカードが、未コミットの変更があるのに「0 ファイル +0 −0・未コミット」と出る（U2）。取り込んだ main の分まで数えて PR の 10 ファイルが 17 ファイルと出る（U16）（2026-11-22 の通し） | 変更の見当が付かず、マージの判断に困る | 中 | 直した（2026-11-22）: `workspaces.changes` が未コミットの分も箱の中の git で数え（表示「N ファイル +A −R（うち未コミット M）」）、起点を元の revision から今の main との merge-base（`change_base`）に変えた。ホストの origin/main が古いと main の新しい分が混ざる。実機の箱での通しは未確認 |

## 未決事項

- P1: 中継に `/load` を既定で許すか。今は `--allow-load` を付けた箱だけ（chat は要求に応じて自動でモデルを載せるので、開発役は困らない）。
- P2b: 箱の開発サーバーを Project Lab の run にしたとき、`web_preview_ready`（ユニットのプロセスがポートを使っているか）が podman のコンテナでも通るか。通らなければ、確認の仕方を箱の run 用に足す。
- P2c: 実機で確かめること: unit の中の見張り役の起動（PYTHONPATH・python の場所）、restart で preview が繋がり直して reload が届くか、Vite を native で動かしたときの記録、iOS Safari で戻ったときの読み込み直し、C++ の cmake build + ctest（build は 1 つの argv だけ。configure は最初に一度手で）、node_modules の多い tree の inotify の上限。
- P4: 借りる時間の上限・VRAM の上限の既定。

## 外部の状態

- OpenRouter: 本番に鍵が登録済み、残高 3 ドル（利用者の言）。データ方針 deny。
- GitHub: `souten-yd/ControlDeck`。マージと正式 Release は常設の承認あり。

## Claude が要る部分を減らす: マージの判断（2026-11-22）

- 目的: マージの判断を Claude（Opus）に頼らず、利用者が結果のカードで行う。実装済み（開発の作業場 4 段目、詳細は implementation-status.md の同日の項）。
- できること: 「変更」で行ごとの差分（export.git から）、PR のリンクの横の「マージ」（settings.manage）。前提（PR が開いている・マージできる・PR の head が関門で確かめた tree と同じ・関門が合格）を満たすときだけ。L2 は確認の文言「L2 を理解した」。`gh pr merge --squash --delete-branch --match-head-commit`。Release はしない。
- 残り: 実機で本物の PR をマージして確かめる（利用者）。Release を画面から出す仕組みは未着手（今は案内だけ）。

## 調査の記録（2026-11-21）

外部の調査は検索結果の要約が中心。採用する前に原典を確かめる。

- ROCm＋podman: `--device /dev/kfd --device /dev/dri --group-add keep-groups`（Red Hat AI Inference の手順、ROCm の docker-containers の文書）。VRAM を分ける仕組み（MIG 相当）は無く、コンテナはデバイスの隔離だけ（ROCm 公式）。AMD の CDI（`amd-ctk cdi generate`）は Instinct 向けの文書しかなく、gfx1201 では未確認なので使わない。
- 隔離の方式: gVisor の GPU は NVIDIA だけ（gvisor.dev）、Firecracker は GPU を渡せない（issue #849）、Docker Sandboxes の Linux での GPU は未対応（docs.docker.com/ai/sandboxes）。
- 権限の絞り方: タスクごとの短命・単一用途の資格情報、鍵は箱の外で付ける（コミュニティの記事）。
- Vite: `import.meta.hot.send` / `server.ws.on(event, (data, client))` / `server.ws.send` / `import.meta.hot.on`、組み込みのイベント `vite:error` など、`transformIndexHtml`、`apply: 'serve'`（vite.dev/guide/api-hmr、api-plugin）。プロキシが WS を通せないと Vite は直結しに行く（vite.dev/config/server-options）。
- iOS Safari: 背景に回ると WebSocket が閉じ、復帰後に繋ぎ直せないことがある（bugs.webkit.org 308073、247943）。
- OpenRouter: 累計購入が 10 ドル未満なら `:free` は 1 分 20 回・1 日 50 回、超えると 429、残高が負なら 402（openrouter.ai/docs/api-reference/limits）。ZDR・deny で提供元が絞られる（openrouter.ai/docs/guides/features/zdr）。DeepSeek のキャッシュは自動、Qwen は明示の `cache_control`、同じ提供元へ固定（sticky routing）（openrouter.ai/docs/guides/features/prompt-caching）。
- OpenCode とローカル LLM: edit の引数が JSON になる（opencode PR #21713）、約 40k トークンを超えると呼び出しを繰り返す（llama.cpp #19513）、ループ（llama.cpp #20164）。v2 の圧縮の既定は auto・keep.tokens 15000・buffer 15%、`agents.compaction.model` で要約のモデルを分けられる（opencode.ai/v2/docs/compaction）。
- 指して AI に直させる道具: Vercel Toolbar の「Copy for Agents」（URL・ビューポート・要素の位置・コンポーネント木を構造化して渡す）、Stagewise、React Grab（ソースの位置つきの文脈）、Agentation（MCP で双方向、ただしライセンスが PolyForm Shield でデスクトップだけ）。採り入れる工夫: 選んだ要素にセレクタ・ソースの位置・ビューポート・URL を付ける、気づきに AI が返事や解決を返せる、操作・コンソール・失敗した通信・撮影を 1 組にする、スマホは長押しで選ぶ。

## 作業記録

- 2026-11-22（OpenCode、E2E 直し）: 不具合と課題 14 の 2 spec を修正（`閉じる` の dialog スコープ化、yield 廃止を受けた resource-load を Add-on 譲り方パネルへ書き換え）。`./deck.sh e2e` は箱では venv 構築で使えないため、`cmd_e2e` と同じ手順を既存 venv で手動再現して流した。関係 E2E で別の main 落ち 2 件を見つけ 15 に記録。レビュー役 minor 3 件直して dev-check 合格。
- 2026-11-21（Opus）: P1 を Sonnet が実装、Opus が差分を読み「外部のモデルを既定で断る」を足し、テストと実機で確かめた。OpenCode Zen の無料モデルの条件を調べた（不具合と課題の 5）。
- 2026-11-21（Sonnet、開発の作業場 1 段目）: `dev-check`・スキル `controldeck-development`・別モデルのレビュー役・目録の道具の修正・箱の git の作者を実装（設計は Opus）。自分の差分に `dev-check` を流して確かめた。
- 2026-11-21（Opus）: ルール（Opus が司令塔）の確認。既存の箱・ミラー・ゲートウェイ・broker・Project Lab の調査（Haiku）と外部の調査（Sonnet）。pasta と pod を実機で確かめ、P1 の設計を決めた。P1 の実装を Sonnet に回した。全体計画 `ROADMAP.md` とこの引き継ぎを書いた。
- 2026-11-21（Sonnet、P2a）: MCP に `control_deck.lab_*` 5 道具、中継に MCP の 2 パス（トークンは箱の外・許可の道具だけ）、箱の持ち主 `--owner` と環境変数ファイル、箱の bridge を実装。単体テストは通った。実機（箱の OpenCode から lab_run_start → preview の URL）は未確認。

- 2026-11-22 作業場からの「取り込む → マージ」を実機で確認した（Opus）。この 1 行は、その確認で作業場から入れたもの。

### 秘密の会話: OpenCodeはまだ実行しない

会話とジョブの入口に加え、OpenCodeの起動・サーバー再利用・送信・イベント受信も、すでに機密スコープのときは閉じる。未対応のネットワーク指定（例: `none`）は、既存サーバーの検索・再利用や旧起動ルートより前で拒否する。設定画面の「ローカル」表示や、選んだモデル名、ループバックURLそのものは隔離の証明ではない。

既存の常駐箱は gateway/通常のモデルチェーンを使い、Zen、MCP、外向き中継が存在し得る。CLI向けの `--network none` も汎用ソケット中継を追加する。Linuxの合成試験では一時的なネットワーク名前空間を子プロセスまで継承し、外側の合成ループバック待受への到達を拒否でき、UNIX socketpairだけが通った。これは現行OpenCode・LLMの本番構成を証明するものではない。

将来の新経路は、外向きネットワークのない専用実行環境と、同じ隔離内で実行するモデルか外向き不能と検証した推論専用IPCが必要。既存のゲートウェイ、Zen、プロキシ、MCP、プラグイン、ユーザー資格、ホストソケット、他の作業場を持ち込まない。機密会話専用で所有者を固定し、本文・履歴・添付・ツール結果を初回・再開・再実行ともに隔離確認後だけ渡す。今回はその実行経路を有効にしない。
