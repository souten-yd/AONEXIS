# RunPod で Strata・Maya を動かす設計と試作（2026-12-05）

利用者の依頼: 「RunPod も、単純に GPU 3 枚とかそういうんじゃなくて、Strata とか Maya とかを使って大きなモデルを動かせるように」
「Inkling などを安い GPU で Strata で起動できるか確認」「Pod でもサーバーレスでも使えたらいい」。
調べた日: 2026-12-05。**推測の数字は入れず、公式の資料にあるものだけを書く。無いものは「未確認」。**

## 1. 結論

- **Strata は RunPod の NVIDIA の Pod で動かせる見込みが高い**: 公式の Docker イメージ（`ghcr.io/niko1221/strata:<版>-cuda13|cuda12`）があり、環境変数（FAMILY・MODEL・API_KEY）だけで起動し、重みは `/data` へ初回に取得する。RunPod の Pod は「イメージ＋環境変数＋公開ポート＋ボリューム」で作るので、台本は環境変数だけで済む。**ただし RunPod の上で動いた実績は未確認**（司令塔が実機で確かめる。§7）。
- **Maya は今は Pod を作れない**: 公式のイメージが無い（「there is no official image」。自前で作るレシピだけ docs/DOCKER.md にある）。ビルドに CUDA の開発環境と 20〜40 分が要る。自前のイメージを置く場所（レジストリ）を決めるまで、目録の行は理由つきで「使えません」にしてある。
- **Serverless は試作では対応しない**（理由は §5）。目録の行ごとに Pod／Serverless の可否と 1 行の理由（`shapes`）を持たせたので、画面は切り替えの形のまま乗る。
- 既定は使わない（設定「エンジンを使う」`engines_enabled`・既定 false）。

## 2. Strata・Maya を NVIDIA（Linux）で動かす条件（出典）

| 項目 | Strata | Maya |
|---|---|---|
| 対応 GPU | NVIDIA RTX 20/30/40/50（cuda13）、GTX 10・P100・V100（cuda12）、AMD・Intel・Apple も | NVIDIA 計算能力 7.0 以上（V100・RTX 20 以降）、1〜16 枚。Pascal は実験的 |
| CUDA・ドライバ | cuda13 イメージ: ドライバ 580 以上／cuda12: 575 以上 | CUDA 12.x。CUDA 13 は RTX 20 以降のみ（V100・Pascal は不可）。Docker レシピは `--cuda 13`（580 以上）・`--cuda 12`（575 以上） |
| 入れ方 | 公式イメージを pull（0.7〜0.9 GB ダウンロード）、または install.sh・AppImage | `git clone` → `./setup.sh`（モデルを選んで取得・ビルド 20〜40 分）。**公式イメージ無し**・自前ビルド（docs/DOCKER.md） |
| コンテナ | 動く（Linux x86-64 のホストだけ）。`--gpus all`・`--ulimit memlock=-1:-1`・`--shm-size 2g`・`--stop-timeout 120`・**コンテナのメモリ上限は付けない** | 動く（自前イメージ）。`--ulimit memlock=-1` が必須（専門家のデータを RAM に固定するため）。`maya.sh` はコンテナの中で動かず、`server.py` を設定ファイルつきで起動 |
| RAM | 公式は「全体の RAM から計画する」と書くのみ。Qwen3.8-Flash-Next は専門家の層を RAM へ（IQ3_XXS で 43 GB。RAM は専門家＋約 10 GB）。Hy4-Flash は SQ-64 で 64 GB RAM＋8 GB 以上の GPU | 「32 GB で動く。多いほど速い」。GLM-5.3-Flash Maya-XS は 64 GB RAM＋24 GB GPU。DeepSeek-V4.1-Flash Maya-XS は 128 GB の PC に全部入る |
| SSD | 取得したモデルを置く分だけ。Qwen の 2 つ目の断片（29 GB の表）と Hy4 の Engram（67.6 GB）は SSD から読む。速度の数字は公式に無い | 「速い NVMe にモデルを置く」。GLM Maya-XS 約 73 GB・Maya-S 約 100 GB・DeepSeek Maya-S 約 350 GB |
| 鍵・公開 | `API_KEY`（16 文字以上。無ければ初回に生成）。`/health` 以外は `Authorization: Bearer`。コンテナの中は全アドレスで待ち受け、`-p` が公開範囲を決める | `--api-key`（maya.sh の README。Docker の頁には鍵の記述なし＝**未確認**） |
| 口 | OpenAI 互換（ポート 8080 が既定。`PORT` で変更） | OpenAI 互換・Anthropic 互換（8080） |

出典: Strata https://github.com/Niko1221/Strata ・ https://github.com/Niko1221/Strata/blob/main/docs/DOCKER.md ・ https://github.com/Niko1221/Strata/blob/main/docs/MODELS.md ／ Maya https://github.com/mw00/project-maya ・ https://github.com/mw00/project-maya/blob/main/docs/DOCKER.md ・ https://github.com/mw00/project-maya/blob/main/docs/MODELS.md

`--access local|lan|cloudflare|tailscale` は手元の `strata launch` の道具で、**Pod の中では使わない**（Docker イメージは `-p` と環境変数で公開を決める）。外への口は RunPod の中継（`https://{podId}-8080.proxy.runpod.net`）だけで、Pod ごとの乱数の鍵（`API_KEY`）つき。AONEXIS・ゲートウェイの鍵は渡さない（vLLM の Pod と同じ道）。

## 3. RunPod の側の条件（出典）

- Pod の価格（公式の価格ページ・時間あたり、Secure／Community）: RTX 3090 0.50／0.22、RTX 4090 0.89／0.34、L4 0.69／0.44、A40 0.59／0.35、L40S 1.09／0.79、RTX 5090 1.39／0.69、A100 80GB 2.09／1.19、H100 PCIe 2.89／1.99、RTX PRO 6000 2.69／1.69（A4000 は価格ページに載っていない。実際の単価は AONEXIS が GET /v2/catalog/gpus で読む）。https://www.runpod.io/pricing
- 保管の課金: コンテナのディスク 0.10 ドル／GB・月（動いている間だけ。止めると無料）、ネットワークボリューム 0.07 ドル／GB・月（1 TB 未満。1 TB 超は 0.05）。Pod を消してもボリュームは残り、**消さない限り課金が続く**。https://docs.runpod.io/pods/pricing
- ボリュームの制約: Pod は **Secure Cloud だけ**・作る時に付ける（後から付け外し不可）・ボリュームのあるデータセンターの GPU だけが選べる・Pod では `/workspace` が既定の位置（作る時に変えられる）。https://docs.runpod.io/serverless/storage/network-volumes ※ここから、**重みを置くと Community の安い単価は使えない**（Secure の単価になる）。
- Serverless の課金: 1 秒単位。冷えた起動は「worker が始まってから仕事を取るまで」を課金（handler の中でモデルを取る・読む時間も含む）。イメージの pull は課金なし。待機（アイドル）既定 5 秒も課金。時間単価（VRAM の段別）: 16 GB 0.58、24 GB（L4・A5000・3090）0.75、24 GB（4090）1.34、32 GB（5090）1.89、48 GB 1.22〜1.89、80 GB（A100）2.99・（H100）5.89。https://docs.runpod.io/serverless/pricing ・ https://www.runpod.io/pricing
- 台本: Pod は「イメージ・環境変数・公開ポート（`8080/http`）・開始のコマンド（上書きしなければイメージの既定）」で作る。HTTP のポートは `https://{podId}-{port}.proxy.runpod.net` で公開される（AONEXIS の今の vLLM の道と同じ）。

## 4. 目録の行と必要な構成（Strata・Maya は GPU 1 枚＋RAM＋ボリューム）

エンジンの行は `engine`（vllm｜strata｜maya）・`vram_gb`（GPU の目安）・`ram_gb`・`disk_gb`・`volume_gb` を持つ。数字は公式の表（重みの大きさ・GPU の目安）と、公式に無い欄の保守的な見積り（RAM・ディスク・ボリュームの大きさ。目録の notes に明記）。

| 行 | エンジン・量子化 | 取得 | GPU | RAM | ボリューム | 1 時間（GPU のみ・Secure／Community） | 今の vLLM（GPU 何枚） |
|---|---|---|---|---|---|---|---|
| Inkling-2-Mini SQ-15 | Strata | 14.3 GB | 16 GB 級（A4000 など） | 32 GB（見積り） | 30 GB＝月 2.10 ドル | 単価は実カタログで確認（16 GB 級は価格ページに無い） | 比較対象なし（手元の本番は R9700 で SQ-20） |
| Inkling-2-Mini SQ-20 | Strata | 19.4 GB | 24 GB 級（3090・4090・L4・A5000） | 32 GB（見積り） | 40 GB＝月 2.80 ドル | 3090 0.50／0.22・4090 0.89／0.34 | 同上 |
| Qwen3.8-Flash-Next IQ3_XXS | Strata | 66〜76 GB | 12〜24 GB（5070 12 GB で 62 tok/s の実測が公式にある） | 64 GB（専門家 43 GB＋約 10 GB） | 100 GB＝月 7.00 ドル | 4090 0.89／0.34 | FP8 で重み約 125 GB 級なら A100 80 GB ×2＝4.18／2.38 |
| GLM-5.3-Flash Maya-XS | Maya | 73.4 GB | 24 GB | 64 GB | 100 GB＝月 7.00 ドル | 4090 0.89／0.34 | FP8 の重み 314 GB（目録）→ 必要 VRAM 約 380 GB。H100 80 GB ×5＝14.45／9.95（自動の準備は最大 4 枚なので H200・B200 級 4 枚が要る） |
| DeepSeek-V4.1-Flash Maya-XS | Maya | 277 GB | 24 GB | 128 GB | 320 GB＝月 22.40 ドル | 4090 級＋RAM 128 GB のホスト（RunPod にその型があるかは未確認） | FP8 で約 750 GB 級 → H100 80 GB ×10 級＝約 29／20（自動の準備の対象外） |

読み方: Strata・Maya は **GPU 1 枚の単価（約 0.9 ドル／時間）で 100 B 級を動かせる**ので、今の「GPU 何枚」の方式より桁が 1 つ安い。ただし速さは vLLM の全部 VRAM に載せる方式より遅い（Strata の公式の実測: Qwen3.8-Flash-Next Q2_0 が 94 tok/s・IQ3_XXS が 62 tok/s〔RTX 5070 12 GB・64 GB RAM〕。Maya の GLM-5.3-Flash は 1 枚の RTX PRO 6000 で 81 tok/s〔利用者の報告〕）。1 枚の 24 GB 級での速さは公式に数字が無く未確認。
vLLM 側の枚数・単価は、目録の重み（HF のメタデータから計算した値）と RunPod の価格ページの単価からの見積り（H200・B200 の Pod 単価は取得できていないので、H100 での換算）。

### ボリュームの損得
- 重みを毎回取り直す: Qwen の 76 GB を 100 MB/s と仮定して約 13 分（Pod 課金 0.89 ドル／時間で約 0.2 ドル／回）。ボリューム 100 GB の月額 7 ドルは、月に約 35 回以上起動するなら取り直しより安い。**回数が少ないうちは、ボリュームなしで毎回取る方が安い**（ただし取得は外部通信の時間と速さ次第で、未測定）。
- ボリュームを付けると Secure の単価（4090 で 0.89 ドル）になり、Community の 0.34 ドルは使えない。
- AONEXIS は、同名のボリューム（`cd-models-strata`）があれば使い、無ければ付けずに毎回取得する。ボリュームの自動作成はしない（データセンターの選択が要るため。作る操作は既存の `POST /runpod/volumes`）。

## 5. Serverless の可否

調べた結果（公式の資料）:
- Queue 型の worker は handler（`runpod.serverless.start`）方式で、Strata のような常駐サーバーをそのまま載せる形ではない。
- Load balancing 型は自前の HTTP サーバーを `https://ENDPOINT_ID.api.runpod.ai/<パス>` で公開でき、`/ping`（200＝健康・204＝起動中）と `PORT`・`PORT_HEALTH`（既定 80）を持つ必要がある。Strata は `/health` が 8080 なので、`/ping` を返し `PORT` を合わせる薄い包みの自前イメージが要る（イメージを置くレジストリが要る）。処理の上限は 1 要求 5.5 分・ペイロード 30 MB。
- 冷えた起動は「worker 開始〜仕事を取るまで」を課金し、取得とモデルの読み込みを含む。ボリュームは `/runpod-volume` に付き、重みを置けば再取得は避けられるが、**数十 GB の読み込みが冷えるたび（最小 0 の worker）に課金**される。待ち時間の公式の数字は無い（未確認）。
- AONEXIS の現在の Serverless 経路は Queue 型の vLLM worker（`/v2/<id>/openai/v1`）だけで、Load balancing 型の宛先（`ENDPOINT_ID.api.runpod.ai`）は egress の許可に無い。

判断: **試作では Pod のみ**。Serverless は、小さい行（Inkling SQ-15・SQ-20 の 14〜19 GB）なら成り立つ可能性はあるが、(1) 自前の worker イメージ、(2) Load balancing 型の宛先の許可と登録、(3) 実測の冷えた時間、が揃っていない。目録の行にはその 1 行の理由を出す。実測で冷えた起動が許容できると分かったら、Load balancing 型を `create_endpoint` の別の形として足す（次の段）。

## 6. 試作の中身（コード）

- `runpod_engines.py`: 起動の台本（Strata: 公式イメージ・FAMILY/MODEL/CONTEXT/PARALLEL・Pod ごとの `API_KEY`・8080・`/data`・必要 RAM）と、行ごとの Pod／Serverless の可否と理由（`shape_support`）。
- `runpod_catalog.py`: 目録に Strata・Maya の行 5 つ（Inkling SQ-15・SQ-20、Qwen3.8-Flash-Next IQ3_XXS、GLM-5.3-Flash Maya-XS、DeepSeek-V4.1-Flash Maya-XS）。行に `engine`・`shapes`・`volume_usd_month`、見積りにボリュームの月額と「消さない限り課金が続く」。目録の先頭に `volumes`（作ったボリュームの一覧・月額の合計・使っていない分）。
- `runpod_lifecycle.py`: `create_pod(engine_spec=…)`、`prepare(row=…)`（ボリュームがあれば Secure だけで選び、データセンターを固定して付ける・なければ付けない）、`delete_unused_volumes`（`POST /runpod/volumes/cleanup-unused`・confirm 必須・AONEXIS が作り、どの Pod にも付いていないものだけ）。
- `runpod_eval.py`: 「試しに動かす」を Strata の行でも使える（取得 25 GB 以下の行だけ）。起こす→準備ができるまで待つ（最大 25〜30 分）→1 回推論（Qwen 用の引数を渡さない・Strata が名乗るモデル名を使う）→**必ず消す**。1 回の上限は 1 ドル（既定も最大も）。
- 守りは今と同じ（`prepare` の中: 区分は public・open・dev だけ・1 日の上限・同時 Pod 数・チームの上限、外の GPU へ送る要求は守る資料の照合を通る）。画面は目録の行に「エンジン・RAM・ディスク・ボリュームの月額・使えない形の理由」を足し、設定に「エンジンを使う」のスイッチを足しただけ。

## 7. 実機で確かめる手順と見込みの費用（司令塔・1 日 5 ドルの範囲）

準備: Models の RunPod の設定で API キー・1 日の上限（5 ドル）を確かめ、「エンジンを使う」を入れる。ボリュームは作らない（最初は取り直しで足りる）。

1. 目録の「Inkling-2-Mini（Strata SQ-15）」の「試しに動かす」を、安い 16 GB 級（RTX A4000 など。GPU の候補は最安順）で確認 → 実行。見込み: イメージ pull 約 1.3 GB＋取得 約 15 GB＋読み込み＋推論で **15〜25 分・約 0.1〜0.4 ドル**（単価 0.3〜0.9 ドル／時間として）。上限 1 ドルで必ず止まって消える。
2. 動いたら「Inkling-2-Mini（Strata SQ-20）」を 24 GB 級（3090・4090・L4）で同様に。見込み 20〜30 分・約 0.1〜0.5 ドル。手元の本番と同じ量子化なので、返答の質・速さ（tok/s）を手元と並べる。
3. 結果（起動までの秒・tok/s・費用・Pod が消えていること・RunPod の画面に残りが無いこと）を履歴と RunPod の課金履歴で突き合わせる。
4. うまく動けば、Qwen3.8-Flash-Next IQ3_XXS（取得 76 GB・RAM 64 GB のホストが要る）を、ボリューム 100 GB（月 7 ドル）を 1 つ作って 2 回起動し、1 回目（取得）と 2 回目（ボリュームから）の起動秒を比べる。見込み 各 30〜60 分・0.5〜1 ドル×2＋ボリューム。
5. 終わったら `POST /runpod/volumes/cleanup-unused`（画面の「使っていないボリュームを消す」）でボリュームを消す。

合計の見込み: 手順 1〜2 で 1 ドル未満、手順 4 まで含めて 3 ドル前後（1 日の上限 5 ドルの範囲）。

## 8. 未確認の点（実機で確かめる・直す）

1. **RunPod の Pod 作成の API の項目名**: 今の実装（`image`・`disk`・`mounts.network`・`cmd`）と、今回足した `minRAMPerGPU`・`dataCenterIds` は、公式の OpenAPI（https://rest.runpod.io/v1/openapi.json）をこの環境から読めず確かめられていない。実際の項目名は `imageName`・`containerDiskInGb`・`networkVolumeId`・`dockerStartCmd` 系の可能性がある。**最初の実機の試行で 400 が返ったら、ここを直す**（本物の鍵を使う司令塔が仕様を取得して合わせる）。
2. RunPod の Pod が `--ulimit memlock=-1`・`--shm-size`・`--stop-timeout` を許すか（Strata の公式の推奨）。RunPod では docker run の引数を渡せない。memlock が足りないと専門家の RAM への固定に失敗する可能性。
3. RunPod のホストのドライバ（cuda13 イメージは 580 以上）。足りなければ `latest-cuda12`（575 以上）に切り替える。許す CUDA の版の指定（`allowedCudaVersions`）は未使用。
4. Pod の RAM の大きさ（GPU 1 枚あたり）。64 GB・128 GB を満たす型が安い GPU にあるか、実カタログに RAM の欄が無く、`minRAMPerGPU` で絞る想定。
5. Strata の Docker イメージの実際の起動（環境変数だけで起動するか・`/v1/models` が Bearer で答えるか・モデル名の形）、ghcr.io からの pull の速さ。
6. 24 GB 以下の GPU での速さ（公式に数字が無い）。Inkling の最小の RAM（公式に無く、32 GB は保守的な見積り）。
7. Maya の API キー（Docker の頁に記述なし）。Maya の自前イメージの置き場所と、ビルドを誰がいつ行うか。DeepSeek-V4.1-Flash Maya-XS の RAM 128 GB を満たす RunPod の型。
8. Serverless の冷えた起動の実測。Load balancing 型の宛先の許可。
9. 手元の本番の Inkling の起動の記録（`data/runtimes/strata/home/.local/share/strata/install/strata-inkling-2-mini-*.json`）は、この環境から見つからず読めていない（量子化・RAM の実測の参考にできていない）。
10. 取得の速さ・Hugging Face の取得の可否（Strata が内部で取得するモデルの置き場）。AONEXIS は取得をしない（Pod の中で Strata が行う）。
11. 価格は変わる。H200・B200 の Pod 単価・A4000 の単価は取得できていない。
