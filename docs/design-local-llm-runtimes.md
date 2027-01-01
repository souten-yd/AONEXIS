# ControlDeckローカルLLMランタイム設計（2026-11-12）

> **撤去（2026-12-19）**: Ollama のランタイムは AONEXIS から撤去した（本番で未使用・登録モデル 0 件）。この文書の Ollama の記述は設計当時の履歴で、いまのコードにはない。古い設定（選択中のランタイムが Ollama）は既定のランタイム（llama.cpp）へ読み替える。

## 概要と実装境界

ControlDeck標準のモデル管理は **llama.cpp** を維持する（Ollama は 2026-12-19 に撤去した）。
Luceboxは利用不能のため機能、選択肢、API、Provider、ゲートウェイから撤去した。
Strataは独立した**オプトインのTerminal型ランタイム**として `設定 → オプション機能` に追加する。
インストールだけで既定LLMや推論の実行先、モデル設定が切り替わることはない。

| 機能 | Ollama | llama.cpp | Strata |
|---|---|---|---|
| インストール | 外部サービスとして扱う | GPUランタイム機能 | オプション機能 `strata` |
| モデル管理 | Ollama API | AONEXIS alias/endpoint | ControlDeckで明示登録、初回起動はジョブ経由 |
| 推論経路 | 既存provider | `/api/v1/llm/v1` | 初回起動後は共通ゲートウェイ `/api/v1/llm/v1` からループバックのStrataへ接続 |
| 自動起動 | 既存設定 | 既存設定 | 初回起動の明示操作後は登録モデルのオンデマンド再起動が可能 |
| 更新 | Ollama自身の管理 | `llama-builder` | `strata update --yes` |
| 削除 | 既存方式 | モデル管理画面 | ControlDeck管理CLI/engineのみ、モデルは保持 |

Strata導入先は `data_dir()/runtimes/strata/home` を仮想ホームとして使う。
公式インストーラーはGitHub `Niko1221/Strata` の固定URLから明示的な導入ジョブで取得する。
CLIおよびエンジンの実行はモデルの手動取得・起動と分離する。
データライブラリ `data_dir()/models/strata` はアンインストール時にも削除しない。

## 既存LLMの維持

- `models_mgmt/local_llm.py` はllama.cppとユーザーが明示登録したStrataモデルだけを列挙する。既存のmodel alias、ポート、共有KV受入制御、オンデマンド起動を維持する。
- GPUリソース管理は登録済みのllama.cpp / Strataを共通のリソース対象とする。Strataは分割重みのため現状は保守的なVRAM予約量を使用する。
- `models_mgmt/runtime_policy.py` の既定モデル・排他ポリシーは変更しない。旧Lucebox選択の読み込み時だけOllamaへ安全に退避する。
- Strataの導入・更新・削除でOllama/llama.cppを停止、更新、削除、切り替えない。
- Strataのモデル登録はユーザー明示操作でのみ作成する。初回起動（大容量ダウンロードあり）は`POST /models/strata/instances/{alias}/start-jobs`で開始する。初回成功前、ゲートウェイからの暗黙モデル取得を禁止する。初回成功後のみ登録モデルのオンデマンド再起動を認める。
- ゲートウェイはStrata別名を上流model id `strata` へ変換し、認証、GPU broker、監査・停止ルールを維持する。Strataの上流サーバーはlocalhost限定とし、LANポートを追加しない。

## Strata の OS ごとの違い（2026-12-23）

違いは `app/platforms` の 4 つの口だけに置く。機能の側は OS を見分けない。

| | Linux（x86_64） | Mac（Apple Silicon・macOS 15 以降） |
| --- | --- | --- |
| 使えるか（`supports_strata`） | x86_64 | Apple Silicon かつ macOS 15 以降 |
| 起動と停止（`launch_service`・`end_service`） | `systemd-run --user`（oneshot・RemainAfterExit） | launchd の一時的な登録。`strata launch` が切り離したサーバーがいる間だけ居続け、サーバーが消えれば自分も終わる |
| 生死と持ち主（`service_alive`・`service_owns`） | unit の状態と cgroup | サーバーの引数（`launch-cd-<alias>`）と、その子孫 |
| 目録に出す物 | GPU と RAM の合計で判定し、載らない物も「載らない」と出す | 上流が Metal で動かし、載る物だけ。NVIDIA・Vulkan 専用の量子化は出さない |
| メモリの判定 | 必要メモリ ≦ RAM＋VRAM | GPU に置く量が、GPU が無理なく使える量まで「載る」、上流の上限（物理の 75%、または 7GB か 15〜30% を残した量）まで「ぎりぎり」、SSD から読める系列は RAM まで「遅い」 |

- 系列と量子化の正は `models_mgmt/strata_catalog.py`。Mac の値は `metal_gb`（None は Mac で動かない）、版が要る物は `since`。
- 入っている Strata が古い系列は、理由「Strata を vX.Y.Z 以降へ更新すると使えます」を付けて出し、登録と起動を断る。
- 起動時に Strata は、足りない部品（系列のエンジン・画像の部品）を署名つきの配布元から取る。明示の起動操作のときだけ起きる。
- Mac では、同じメモリに大きなモデルを 2 つ載せない。決まりは `models_mgmt/model_turn.py` の 1 か所に置き、どのランタイムの起動もそこを通す（GPU 専用のメモリを持つ機械では何もしない。broker と swap_scheduler が決める）。
  - 起動は 1 つずつ。ほかの起動が終わるまで待ち（300 秒まで）、過ぎたら理由を付けて断る。Strata の初めてのロード（モデルの取得から始まる）の間は、待たずにすぐ断る。
  - 順番が来たら、頼まれたモデルを先の要求が載せていないかを見直す（`loaded_meanwhile()`）。載っていれば何も降ろさずに使う。
  - 答えている途中のモデルは止めない。答え終わるまで待ち（60 秒まで）、過ぎたら断る。Splash の状態が読めないときも止めずに断る。
  - 載せ替えの相手が起動しなければ、止めた Splash と、既定のランタイムのモデル（MLX など）を戻す。要求が途中で去ったときも同じ（自分が止めた物だけを戻す）。要求による Splash とほかの行き来は、10 分の間に 3 回目からは、載ってから 60 秒は次を待たせる（1 往復までは待たせない）。
  - 起動に失敗したモデル（`container_runtime.ensure_ready` を通る物）は、理由を残して 5 分覚える（`note_failure()`）。その間の要求では、ほかのモデルが載っていれば降ろす前に断る（`refuse_after_failure()`）。画面の「ロード」と、登録を直した後は断らない。
  - 止まったモデルへ要求が来れば、ほかを降ろして起動する（登録の「呼ばれたら起動」が入のとき。Models で手で止めたときも。どのランタイムも同じ）。「アイドルで止めない」が入の Splash は、載せ替えでは止めずに断る。
  - 新しいランタイム: `container_runtime.ensure_ready` を通るものは何も足さない。独自の起動の口を持つものは、その口を `model_turn.starting()` で包み、中で `release_for` を呼ぶ。
- AMD の GPU だけの PC では、起動・状態・目録の読み取りに `STRATA_ENGINE_BACKEND=hip` を渡す（`strata.launch_env()`）。渡さないと Strata が目録の行ごとに `rocminfo` を呼び直し、100 秒を超える。導入と更新には渡さない（GPU を替えたときの Strata の確認が飛ばされるため）。
- Strata の Muse・NemoChonk は、下書きを「使わない」で起動すると、導入済みモデルの設定（系列と量子化ごとに 1 つ）に切が残り、何も言わない起動や `--mtp auto` では戻らない。切って起動したモデルを `drafting-off.json` に覚え、次に「自動」で起動するときだけ `--mtp on` を渡して消す（登録を消して入れ直しても戻る）。

## Mac の常駐のランタイム（MLX・Splash）

モデル 1 件が常駐 1 つ。登録・起動・停止・待ち方・鍵・ログは `container_runtime.py` の共通の部品を使い、`PROCESS_RUNTIMES` の一覧で扱う。違う所だけを各ファイルが持つ。

| 項目 | MLX（`mlx.py`） | Splash（`splash.py`） |
| --- | --- | --- |
| 本体 | AONEXIS が導入する（設定 › 機能と拡張） | 導入しない。導入先（`CONTROL_DECK_ROOT`、無ければ data_dir）の `runtimes/splash-<版>/` のうち、部品の揃った新しい版を使う |
| モデル | 目録から取得、または手元のフォルダ | 目録から取得（下の節）、または手元の物。Splash の記録（`runtimes/splash-data/models/.resolved`）にあり、重みが `models/hf` に揃っている物は、画面の「登録」1 回で登録する |
| LoRA | なし | `models/lora/<名前>/`。最初の値は、Splash で最後に使った組み合わせ |
| 登録と鍵 | `data/runtimes/mlx/` | `data/runtimes/splash/`（`models.json`・`server.key` 0600・`logs/`・`tmp/`） |
| 起動の引数 | `launch_args()` | `launch_args()`。ポート・メモリーの上限・同時の数・重みを降ろすまで・SSD に置く量と書く量・表のメモリー・文章だけ・LoRA。どれも個別設定の値 |
| 見積り | 重み＋文脈＋同時の数（載せた後は実測） | いつも「メモリーの上限」。実測は使わない（`measures_memory = False`。重みを降ろして待つ間の少ない値を覚えないため） |
| 選べる上限 | — | GPU が使える量と「全メモリー − 常駐の取り分」の小さい方まで（`most_bytes()`）。「自動」は選べない |
| 上限の初めの値 | — | 12 GB（`DEFAULT_MAX_MEMORY`。実測は `research-mac-llm-runtimes.md`）。目録にあるモデルは、目録の勧める値 |
| 文脈の長さ | 登録の値 | 動いているサーバーの `/status` から聞く |

- どちらも 127.0.0.1 だけで待ち、鍵を求める。鍵は小さな入口（`mlx_serve.py`・`splash_serve.py`）がファイルから読んで環境変数で渡すので、引数・常駐の指示書・ログ・画面の API に出ない。Splash は `--offline` で動かし、Hugging Face へ接続させない。
- 別名は、別の機械（切の物も）のモデルと重ねない（`container_runtime.register` → `local_llm.taken_elsewhere`）。名前だけで振り分けるので、同じ名前だと取り違える。Splash が勧める名前は `suggested_alias()` の 1 か所で決める。
- 常駐の状態を読めないときは、動いているとみなす（`process_running()`）。「登録が無い」は `launchctl print` の終了コード 113 だけで、ほかの失敗は「読めない」。
- 止まっているモデルの `/status` へは問い合わせない。健康確認の失敗も残らない。
- Splash は会話の記憶を SSD にも置く（個別設定で「使わない」にできる）。鍵の会話（chat_local）は、「使わない」にした登録だけを使う。
- 前の形（推論ノードとして登録した、この Mac の中の Splash）は、起動時に `splash.adopt_node()` が 1 度だけ登録へ移し、ノードの登録を消す。本体かモデルが見つからない間と、前の形の常駐 `com.controldeck.llm` が動いている・状態を読めない・自動起動が入の間は移さず、次の起動でまた試す。前のモデル名（配布元/名前:量子化）での要求は、その登録につなぐ（`local_llm.answers_to`）。
- Linux では、どちらも一覧・目録・既定のランタイムに出ない。

### Splash のモデルの取得（`splash_catalog.py`）

画面・Job・停止と再開・照合・検査は MLX と同じ（`POST /models/acquire-jobs` → `model.hf_download` → `hf.fetch`）。違うのは置き場と、最後の準備だけ。

1. **確かめる**: 名前・ポート・上限が登録できない値なら、取る前に断る。同じ行の取得が進行中・停止中でも断る（同じ repo の別の量子化は並べて取れる）。前の版の途中の置き場を消し、これから取る総量が空きに入るかを 1 回見る。
2. **取る**: 手元に無いファイルだけを `models/hf/.aonexis/<行の id>@<版>/` へ取り、大きさ・sha256・マルウェアを確かめる。同じ repo に同じ blob があれば取らない。ほかの repo の同じ中身は、sha256 を確かめてから固いリンクで使う。合わなければ使わずに取る（元のファイルは動かさず、権限も変えない）。
3. **置く**: `hub/models--<repo>/` の `blobs` へ移し、`snapshots/<版>/` に相対リンクを作る。`refs/main` は最後で、もうあれば動かさない。
4. **準備**: Splash の `models.py … prepare --json-progress` を、通信なし・版の指定つきで 1 回動かす。環境変数は `part_env()`。取り消すと、このプロセスを終わらせる。
5. **登録**: 名前・空いているポート・勧める上限が入った設定の画面へ進む。

- **Splash が動いていても待たない・起動も断らない**: 2027-01-01 に本物の 1.9.0 で、会話に答えている最中に版つきの `prepare` を動かした（置き場は写し）。1〜2 秒で成功し、会話は途切れず、前の組み立ては消えず、版つき・版なしのどちらでも起動し直せた。順番は Splash 自身の鍵がつける。
- **版の指定**: Splash は、通信なしで版を言わないと、前に入れた版を使い続ける（`refs/main` を変えても同じ）。そこで準備も起動も `--revision`・`--draft-revision` を付ける。モデルの名前は `配布元/名前:量子化@版` になる。選択のリンクが版ごとに分かれるので、前の版の組み立ては置き換わらず、消えない。
- **残る物**: 前の版の重みはディスクに残る（消す画面は無い）。準備の途中で取り消すと、`blobs` へ移した物は残り、次の取得で使う。
- **断る場合**: メモリーに載らない・本体の版が古い・再開の記録と目録の版が違う・大きさや中身が違う（隔離する）。
- **本物で確かめる手順**（画面からの取得はまだ。試験は偽の repo と偽の準備）: ① 小さい Ternary Bonsai（11.1 GB）を取得し、途中で停止 → 再開。② Splash が答えている間に終わらせ、会話が途切れないこと（準備だけは上のとおり確認済み）。③ `.selections`・`.resolved` に新しい組み立てが増え、前の UD-Q4_K_XL と LoRA つきの組み立てが残ること。④ 登録 → ロード → 会話。⑤ 前の登録もロードできること。⑥ 使える残りの量と速さを測り、目録の勧める上限を直す。

## Strataオプション管理

1. `GET /api/v1/features` はオプションランタイム `strata` と導入済み/未導入を返す。
2. `POST /api/v1/features/strata/install-jobs` はユーザーの明示操作でのみ取得・導入を行い、ジョブ進捗を返す。
3. `POST /api/v1/features/strata/update-jobs` はStrata自身の署名済み更新機能を使う。稼働中モデルは無断停止しない。
4. `POST /api/v1/features/strata/uninstall` は状態を確認し、管理済みCLI/engineのみ削除する。ユーザーのモデル、Ollamaやllama.cppは保持する。
5. `GET /api/v1/features/strata/release-status` で公開リリースとの差分を確認する。通信失敗は状態エラーとして表示する。

## Strataモデル管理とゲートウェイ

1. `GET /api/v1/models/strata/instances`：導入状態と管理登録モデルを表示。
2. `POST /api/v1/models/strata/instances`：固定のfamily/quant/context/portで登録。任意URL、任意CLI引数、未検証モデルを拒否する。
3. `POST /api/v1/models/strata/instances/{alias}/start-jobs`：明示初回ダウンロード/ロード。モデル取得に必要な時間をHTTPリクエストで保持しない。
4. `POST /api/v1/models/strata/instances/{alias}/stop`：管理モデルを停止する。
5. `POST /api/v1/models/strata/instances/{alias}/delete`：登録情報だけ削除し、モデルファイルは必ず残す。
6. `/api/v1/llm/v1/models` と `/api/v1/llm/v1/chat/completions` から登録Strata別名を選択し、上流のOpenAI互換モデル `strata` にルーティングする。
7. 対応モデル/量子化は現時点のサーバー側allowlistに限定し、Strata側カタログ更新に追従する際はPRでテストする。

## ControlDeck本体の手動更新

- 管理者が`設定 → ControlDeck本体の更新`からGitHubのmainを確認して操作する。
- sourceがGit cloneのmainでoriginが公式かつ作業ツリーがcleanの場合だけfast-forwardする。
- Webサービスとは別のsystemd user unitへ明示ジョブを起動し、依存更新、frontend build、サービス再起動を行う。
- 更新が失敗した場合は保存した旧コミットへ戻すことを試み、結果は`data_dir()/updates/control-deck.json`に記録する。
- 起動時の自動Git更新や自動npm buildは**新設しない**。API権限は`settings.manage`に限定し監査ログへ記録する。

## 安全性とテスト

- インストール対象のURL/コミット/実行ファイルはユーザー指定の任意値を受け付けない。
- 明示操作以外ではモデル重みを取得しない、稼働LLMを停止しない。
- 確認項目：既存Ollama/llama.cppのテスト、Strata管理操作、旧Lucebox経路の非存在、
  本体更新のロールバック、端末/モバイルUI、権限・CSRF・監査。

## Sly-Radiance（2026-11-27）

- 位置づけ: Radiance（`stilldeadcode/radiance`、YAML の設定）とは別物。イメージの entrypoint が vLLM なので、登録の値を `vllm serve` の引数（配列）と `RADIANCE_*` の環境変数に組む（`sly_radiance.serve_args` / `launch_args`）。公式 README の Quickstart の形（W4A8 MXFP4・DFlash2 の先読み・R4D_HYBRID の attention・FULL_DECODE_ONLY の CUDA graph）。
- 共通部品: `container_runtime.py`（podman・イメージ・GPU を渡す `podman run`・systemd unit・lock・health・ready・登録の検証）。Radiance と Sly-Radiance の両方がこれを使い、コンテナで GPU を占有するランタイムの集合は `CONTAINER_RUNTIMES` に 1 つ。
- 並列: `--max-num-seqs` は 1〜8（8 × (先読み 7 + 1) = 64 の検証トークンが `RADIANCE_MXFP4_DECODE_MAX_M=128` の中）。CUDA graph のサイズは同時数 × (先読み + 1) から 8 刻みで作る。並列の枠（`parallel_slots`）は Radiance と同じく登録の値を使う。公式の実測は 1 本 約 154 tok/s、8 本同時で合計 480 tok/s（本機での実測は未）。
- GPU の取り合い: Radiance・Strata・Maya と同時には載らない（Radiance と同じ決まり）。メモリの使用率は共通の VRAM の余裕（`vram_margin_mib`）を引いた値に抑える。
- 画像: 起動で画像を無効にしている（`--limit-mm-per-prompt.image 0`）ので vision は使えない。
- 未確認: 実機の起動・並列の測定・kv4・`reasoning_effort: none`・`/tokenize` の形。
