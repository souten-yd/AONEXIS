# Mac（Apple シリコン）の LLM のランタイムとモデル

2026-12-23 に、ソース・公式の文書・PyPI・Hugging Face の API を読んで調べた記録。導入と小さなモデルの取得は確かめた（下の「取得の記録」）。**実機での速さと質はまだ測っていない**。
機械は M6・32GB・macOS 27.3。GPU が使えるメモリーの上限は RAM の 2/3（21.3 GiB）で数える（`platforms/macos.py` の `gpu_memory_limit`）。

## MLX のサーバー: mlx-vlm 0.8.6 にした

| | mlx-lm 0.32.2 | **mlx-vlm 0.8.6** | omlx 0.8.8 |
|---|---|---|---|
| ライセンス | MIT | MIT | Apache-2.0 |
| 流す応答・道具の呼び出し | ある | ある | ある |
| JSON の指定（`response_format`） | 無い | ある | ある |
| 鍵 | 無い | ある | ある |
| 画像 | 無い | ある | ある |
| 新しい形（Qwen4・Inkling-2） | 無い | ある | mlx-vlm などに頼る |
| 入れ方 | PyPI の wheel | PyPI の wheel だけで揃う（69 個・242,175,762 バイト） | PyPI に無い。git の依存がある |
| 段階 | 安定 | 更新が多い | Alpha |

- mlx-lm は、鍵と JSON の指定が無く、目録に載せたいモデルの形も足りない。
- omlx は連続バッチと SSD の控えが魅力だが、版と SHA-256 で固定して入れられない。PyPI に出たら見直す。
- mlx-vlm の気をつける点と、AONEXIS の側の守り:
  - 既定で 0.0.0.0 に待ち、どこからの画面も許す → 必ず `--host 127.0.0.1` と鍵で起動する。鍵は引数にも常駐の指示書にも書かない。
  - 起動と違う名前のモデルを頼まれると、別のモデルを読みに行く → 別名のフォルダを作業場所に置き、別名で起動する。外への取得は `HF_HUB_OFFLINE` で止める。
  - 会話の中の URL や手元のファイルの場所を代わりに読みに行く → 通す形を `models_mgmt/media_parts.py` の 1 か所で決める（文章と、要求の中に入った画像だけ。音声・動画は受けない）。ゲートウェイ・会話・Add-on のどの出口も通る。
  - mlx の配布は macOS 15 以降向けだけ → 14 以前では、取得の前に断る。
  - モデルに同梱の Python は、既定のまま動かさない。
  - 思考の入切と強さは、モデルごとに受ける値が違い、外れるとエラーになる（Qwen3.8 は low・medium・xhigh、Qwen4 は low・high・xhigh、Muse Glimmer は low から xhigh）→ 会話の型を読み、頼まれた以上でいちばん近い強さに寄せる。入切の口が無いモデルの「切」は、型に none があれば none、無ければ low。
  - 思考の指定が無いと、サーバーは「切」とみなす → 「おまかせ」では、会話の型が持つ既定（Qwen は入、Gemma 4 は切）を AONEXIS が書いて渡す。
  - プロンプトと出力の上限の合計が文脈を超えると断る → 出力の上限をゲートウェイが縮める。

## 32GB の Mac 向けのモデル

大きさは Hugging Face の API（`?blobs=true`）の全ファイルの合計。「要る量」は、重み＋（3 GiB の余白か、文脈 32,768 の会話の記憶（KV・16bit）＋計算用 1 GiB の大きい方）を、同じ版の `config.json` から計算した値で、
実測ではない。どれもログインなしで取れ、モデルに Python は入っていない。版（commit）は `runtime_catalog.py` が固定する。確認日 2026-12-23。

| モデル | repo | 量子化 | 大きさ（バイト） | 要る量（GiB） | ライセンス | 向き |
|---|---|---|---:|---:|---|---|
| Qwen3.5-9B（おすすめ） | `lmstudio-community/Qwen3.5-9B-MLX-4bit` | 4bit | 5,977,082,681 | 8.5 | Apache-2.0 | 会話・画像・道具。ほかのアプリと並べて使える大きさ |
| Qwen3.8-27B（おすすめ） | `lmstudio-community/Qwen3.8-27B-MLX-4bit` | 4bit | 16,081,501,977 | 18.0 | Apache-2.0 | コード・長い仕事・画像。32GB ではほかの大きなアプリを閉じて使う |
| Qwen3.5-4B（おすすめ） | `mlx-community/Qwen3.5-4B-MLX-4bit` | 4bit | 3,061,132,920 | 5.8 | Apache-2.0 | 小さく軽い。短い会話・要約・画像 |
| Muse Glimmer 1.5 | `lmstudio-community/Muse-Glimmer-1.5-30B-MLX-4bit` | 4bit | 17,404,967,633 | 19.2 | Apache-2.0 | 道具・コード・画像。32GB でぎりぎりの大きさ |
| Inkling-2-Mini | `lmstudio-community/Inkling-2-Mini-MLX-4bit` | 4bit | 17,292,386,884 | 20.1 | Apache-2.0 | 会話・画像の MoE。32GB でぎりぎりの大きさ |
| Gemma 4 26B A4B | `lmstudio-community/gemma-4-26B-A4B-it-QAT-MLX-4bit` | 4bit（QAT） | 15,641,263,625 | 17.5 | Apache-2.0 | 会話・画像の MoE（有効 4B） |
| gpt-oss-20b | `mlx-community/gpt-oss-20b-MXFP4-Q8` | MXFP4 | 12,104,218,243 | 14.2 | Apache-2.0 | 道具・考える仕事。文章だけ |
| Ministral 3 14B | `mlx-community/Ministral-3-14B-Instruct-2512-4bit` | 4bit | 8,458,567,190 | 13.8 | Apache-2.0 | 会話・道具・画像。思考なし |
| Gemma 4 12B | `lmstudio-community/gemma-4-12B-it-MLX-4bit` | 4bit | 6,773,394,640 | 9.6 | Apache-2.0 | 会話・画像 |
| Gemma 4 E4B | `lmstudio-community/gemma-4-E4B-it-MLX-4bit` | 4bit | 6,861,844,944 | 9.4 | Apache-2.0 | 小さめの会話・画像 |
| LFM2.5-8B-A1B | `mlx-community/LFM2.5-8B-A1B-MLX-4bit` | 4bit | 4,782,228,614 | 7.4 | LFM Open License v1.0（商用に条件あり） | 小さい MoE（有効 1B）。道具・文章だけ |
| Gemma 4 E2B | `lmstudio-community/gemma-4-E2B-it-MLX-4bit` | 4bit | 4,372,360,872 | 7.0 | Apache-2.0 | いちばん小さい部類の会話・画像 |
| Qwen4-35B-A3B | `lmstudio-community/Qwen4-35B-A3B-MLX-4bit` | 4bit | 32,173,180,700 | 32.9 | Apache-2.0 | 会話・コードの MoE（有効 3B）。48GB 以上の Mac 向け |

- 32GB に載らない: Qwen4-35B-A3B の 4bit は 48GB 以上の Mac 向け。同じモデルの小さい版も、文章だけの 3bit（22.7 GiB）で上限を超える。この Mac では、今までどおり Splash の GGUF 版を使う。
- Muse Glimmer 1.5 の oQ4e（19.2 GiB）と Gemma 4 31B（26.9 GiB）は、余白を足すと上限を超えるので載せない。
- 無検閲の MLX 版は載せない。作り手が、無検閲を許す白名単（`uncensored_whitelist.py`）に無いため。
- 「向き」は、モデルの公開の説明・会話のテンプレート（道具・思考）・`config.json`（画像）から書いた。AONEXIS で質を比べた結果ではない。

## ほかのランタイム

| ランタイム | Mac での扱い |
|---|---|
| Splash | 手元にある本体とモデルを登録して使う正式なランタイム（2027-01-01）。既定は変えない |
| Strata | 別の作業で対応中。使えるかは `features/host_support.py` の答えに従う |
| llama.cpp | そのまま（Metal） |
| Maya | 出すが選べない。Metal 版は試験的で、128GB 級のメモリーが要る |
| Radiance・Sly-Radiance | 出さない。AMD の GPU 用 |

## 取得の記録（2026-12-23・使い捨てのサーバーから AONEXIS の導入と取得の機能で）

- **MLX の導入**: mlx-vlm 0.8.6・mlx 0.33.0 と、合わせて 69 個。約 50 秒、入れた後は 1.0 GB。SHA-256 の一覧に合わない物は入らない。
- **Qwen3.5-4B 4bit**（revision `32f3e8ecf654…`）: 11 ファイル・3,061,131,350 バイト（使わない `.gitattributes` は取らない）。約 9 分。途中（約 406 MB）で止め、同じ所から再開して揃った。全ファイルが Hugging Face の記録と一致し、`model.safetensors` の SHA-256 は `5fb9acd0246866381cf8c5c354c6db1019f6498eec4ccb4f5edcc71ffeacb2db`。

## 実機で確かめること

1. `mlx-community/Qwen3.5-4B-MLX-4bit` で、起動・会話・流す応答・道具・JSON・画像・思考の入切・停止・解放。
2. 速さと、実際のメモリーの量。目録の「要る量」を実測で直す。
3. Splash との載せ替え（MLX を使うと Splash が止まり、Splash を頼むと戻る）。偽のサーバーでは、読み込みに失敗したら Splash が戻ることまで確かめた。
4. そのあと `lmstudio-community/Muse-Glimmer-1.5-30B-MLX-4bit`（17,404,967,633 バイト）。
