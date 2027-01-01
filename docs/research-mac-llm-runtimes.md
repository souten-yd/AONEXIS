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
実測ではない。どれもログインなしで取れ、モデルに Python は入っていない。版（commit）は `runtime_catalog.py` が固定する。確認日 2027-01-01。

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
| Gemma 4 E2B | `lmstudio-community/gemma-4-E2B-it-MLX-4bit` | 4bit | 4,372,360,872 | 7.0 | Apache-2.0 | いちばん小さい部類の会話・画像 |
| Qwen4-35B-A3B | `lmstudio-community/Qwen4-35B-A3B-MLX-4bit` | 4bit | 32,173,180,700 | 32.9 | Apache-2.0 | 会話・コードの MoE（有効 3B）。48GB 以上の Mac 向け |
| Granite 4.2 3B | `ibm-granite/granite-4.2-3b-q4-mlx` | 4bit | 2,066,182,986 | 5.4 | Apache-2.0 | 小さい常駐向け。道具・要約・思考の強さを選べる。文章だけ |
| Qwen3.5-2B | `lmstudio-community/Qwen3.5-2B-MLX-4bit` | 4bit | 1,749,091,164 | 4.6 | Apache-2.0 | いちばん軽い画像つき。短い会話・画像の説明 |
| MiniCPM5-15B-A2.5B | `openbmb/MiniCPM5-15B-A2.5B-MLX` | 4bit | 9,230,959,146 | 11.6 | Apache-2.0 | 道具・コード・考える仕事の MoE（有効 2.5B）。文章だけ |
| Mellum2.1 12B A2.5B Thinking | `mlx-community/Mellum2.1-12B-A2.5B-Thinking-6bit` | 6bit | 9,880,304,125 | 12.2 | Apache-2.0 | コード用の小さい MoE（有効 2.5B）。思考つき・文章だけ |
| Gemma 4 31B | `lmstudio-community/gemma-4-31B-it-MLX-4bit` | 4bit | 18,444,444,812 | 23.9 | Apache-2.0 | 会話・画像の大きい版。48GB 以上の Mac 向け |
| Qwen3.8-27B | `lmstudio-community/Qwen3.8-27B-MLX-8bit` | 8bit | 29,528,178,639 | 30.5 | Apache-2.0 | コード・長い仕事・画像の高精度版。48GB 以上の Mac 向け |
| Qwen4-35B-A3B | `lmstudio-community/Qwen4-35B-A3B-MLX-6bit` | 6bit | 46,047,005,219 | 45.8 | Apache-2.0 | 会話・コードの MoE（有効 3B）の高精度版。64GB 以上の Mac 向け |
| Qwen4-35B-A3B 無検閲 | `AtomicChat/Qwen4-35B-A3B-Uncensored-MLX-AD-3bit` | AD-3bit | 26,971,174,768 | 28.1 | Apache-2.0 | 無検閲の会話・コードの MoE。48GB 以上の Mac 向け |

- 32GB に載らない: Qwen4-35B-A3B の 4bit は 48GB 以上の Mac 向け。同じモデルの小さい版も、文章だけの 3bit（22.7 GiB）で上限を超える。この Mac では、今までどおり Splash の GGUF 版を使う。
- Muse Glimmer 1.5 の oQ4e（19.2 GiB）と Gemma 4 31B（26.9 GiB）は、余白を足すと上限を超えるので載せない。
- 無検閲の MLX 版は、作り手が白名単（`uncensored_whitelist.py`）にある AtomicChat の 1 件だけ（48GB 以上の Mac 向け。2027-01-01）。
- LFM2.5-8B-A1B は 2027-01-01 に外した。mlx-vlm 0.8.6 は、専門家の選び方が元の実装（sigmoid）と違う softmax のままで、質が落ちている恐れがある。上流の修正（PR #2505）が入った版を固定したら戻す。
- repo に Python のファイルがある物（LFM3-1.7B・LFM3-VL-2B・Ternary Bonsai 2.5）は、軽くて魅力があるが載せない。「モデルに Python は入っていない」という今の決まりに合わない。
- mlx-vlm は 0.8.6・mlx は 0.33.0 が最新のまま（2027-01-01）。既存の行の版・大きさも上流と一致した。Mistral 5 Nano と Hy4.1 の MLX 版は、この版では読めない。
- 「向き」は、モデルの公開の説明・会話のテンプレート（道具・思考）・`config.json`（画像）から書いた。AONEXIS で質を比べた結果ではない。

## ほかのランタイム

| ランタイム | Mac での扱い |
|---|---|
| Splash | 手元にある本体で、目録から取得したモデルと手元のモデルを使う正式なランタイム（2027-01-01。下の節）。既定は変えない |
| Strata | 目録は 0.2.48 に合わせた（下の節）。使えるかは `features/host_support.py` の答えに従う |
| llama.cpp | そのまま（Metal） |
| Maya | 出すが選べない。Metal 版は試験的で、128GB 級のメモリーが要る |
| Radiance・Sly-Radiance | 出さない。AMD の GPU 用 |

## Splash の目録（2027-01-01・Splash 1.9.0〜1.9.3）

表は `splash_catalog.py`。版（commit）・大きさ・sha256 は Hugging Face の API、重みの内訳は GGUF の頭の部分から読んだ。先読み（DFlash2）も同じように固定し、どのモデルも先読みつき・文章だけで入れる。

| モデル | Splash での名前 | 版 | 取得の合計（バイト。先読みを含む） | 重み / うち専門家の層 / 先読み（GiB） | 勧めるメモリーの上限・32GB の Mac | ライセンス | メモ |
|---|---|---|---:|---|---|---|---|
| Qwen4-35B-A3B（おすすめ） | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M` | `e1bd2361e113` | 35,974,915,440 | 22.03 / 19.28 / 0.74 | 12 GB・載る | Apache-2.0 | 公式: 24GB の M6 で 57〜72 tok/s |
| Qwen4-35B-A3B | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q2_K_XL` | `e1bd2361e113` | 28,472,124,784 | 15.04 / 12.78 / 0.74 | 12 GB・載る | Apache-2.0 | ほかのアプリと並べて使う軽い版 |
| Qwen4-35B-A3B | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL` | `e1bd2361e113` | 37,407,139,184 | 23.36 / 20.44 / 0.74 | 12 GB・載る | Apache-2.0 | 2026-12-28 に量子化し直された版。実測は、この前の版 |
| Qwen3.8-27B | `unsloth/Qwen3.8-27B-GGUF:UD-IQ4_XS` | `4af51b3542f7` | 18,201,730,399 | 13.36 / 0 / 3.58 | 20 GB・ぎりぎり | Apache-2.0 | 32GB に載る範囲で精度が高い版 |
| Qwen3.8-27B | `unsloth/Qwen3.8-27B-GGUF:UD-IQ3_XXS` | `4af51b3542f7` | 14,783,679,839 | 10.17 / 0 / 3.58 | 18 GB・ぎりぎり | Apache-2.0 | 公式: 24GB の M6 で 43.5 tok/s |
| Qwen3.6-35B-A3B | `unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q2_K_XL` | `a483e9e6cbd5` | 13,343,143,323 | 11.44 / 9.8 / 0.98 | 12 GB・載る | Apache-2.0 | 公式: 24GB の M6 で 145 tok/s |
| Inkling-2-Mini | `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M` | `8078d149286e` | 17,600,521,535 | 15.46 / 13.76 / 0.92 | 12 GB・載る | Apache-2.0 | 公式の目安は 36GB の Mac |
| Ternary Bonsai 2.5 27B | `prism-ml/Ternary-Bonsai-2.5-27B-GGUF:PQ2_0` | `28a7093cc25b` | 11,102,173,983 | 6.74 / 0 / 3.58 | 16 GB・ぎりぎり | Apache-2.0 | 密な 27B でいちばん小さい |
| Muse Glimmer 1.5 | `meta-models/Muse-Glimmer-1.5-30B-GGUF:INT4-Q4_K` | `916bf4e6737f` | 21,230,603,037 | 14.6 / 0 / 5.16 | 24 GB・載らない | Apache-2.0 |  |
| NemoChonk Nano 95B | `unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF:UD-IQ2_XXS` | `230bd63684ec` | 27,879,707,490 | 24.9 / 21.7 / 1.04 | 12 GB・載る | Mistral の独自のライセンス（mistral-5-ecosystem-open-weight-license） | 公式: 24GB の M6 で 50〜60 tok/s。中国語の長文で堂々巡りする例がある |
| Qwen4-35B-A3B 無検閲 | `SC117/Qwen4-35B-A3B-abliterated-UD-GGUF:UD-Q4_K_M` | `b54d403283ee` | 35,974,915,440 | 22.03 / 19.28 / 0.74 | 12 GB・載る | Apache-2.0 | 主力の版と同じ構造 |
| Inkling-2-Mini 無検閲 | `AtomicChat/Inkling-2-Mini-Uncensored-GGUF:AD-Q4_K` | `4b457daad93c` | 17,515,536,703 | 15.38 / 13.76 / 0.92 | 12 GB・載る | Apache-2.0 |  |

- **勧める上限の決め方**: 全部を載せる密なモデルは、重み＋先読み＋3 GiB（会話の記憶と作業領域の目安）が入る大きさ。MoE は、載らない専門家の層を SSD から読めるので、既定の 12 GB から。48GB 以上の Mac では、MoE も全部がメモリーに載る大きさ（Qwen4 は 32 GB）を勧める。32GB の Mac で選べるのは 20 GB まで。
- **載る・ぎりぎり・載らない**: 起動の入口と同じく、上限に常駐の取り分（32GB の Mac で 4 GiB）を足した空きが要る。それが全メモリーの 6 割を超えると「ぎりぎり」、選べる上限を超えると「載らない」。行に「空きが N GB 要る」と出す。今の空きではなく、機械の大きさで決まる。
- **実測したのは 1 件だけ**: 手元にある Qwen4-35B-A3B UD-Q4_K_XL の、目録より前の版（`3260a77d6f04`）。32GB の Mac・常駐あり・Splash 1.9.0・思考入り。ほかの 11 件と、この行の新しい版は測っていない（載るかは計算、速さは公式の値）。

| 上限 | 起動 | 短い返事 / 14,000 トークンの要約（tok/s） | 使える残りの最小 | OS の圧迫 |
|---|---:|---|---:|---:|
| **12 GB（既定）** | 5 秒 | 36 / 32 | 8.7 GiB | 0 |
| 16 GB | 7 秒 | 55 / 37 | 5.0 GiB | 0 |
| 20 GB | 5 秒 | 64 / 44 | 2.6 GiB（余裕が小さい） | 0 |

どの上限でも文脈は 73,713 トークン、14,000 トークンの読み込みは約 7 秒。止めるとすぐ返る。常駐を守るのを優先し、空きが少ないときでも載る 12 GB を既定にした。

- **1.9.3 と 1.9.0**（同じモデル・12 GB・各 2 回・2027-01-01）: 14,000 トークンの読み込みは毎秒 約 1,970 → 約 2,930、700 トークンのコードを書く速さは毎秒 35〜38 → 42〜44。残りの最小はどちらも 7.3 GiB 以上。1.9.3 で使った置き場を、そのまま 1.9.0 でも使えた（戻せる）。
- **NemoChonk** は Splash 1.9.3 以上が要る。古い本体では、取得と登録の前に断る。
- **Muse Glimmer 1.5** は密なモデルで、32GB の Mac では会話の記憶の場所が残らない。「載らない」と出し、取得は断る。軽い先読み（INT4）を使えば載る計算だが、今の起動の引数には無い。
- **手元の UD-Q4_K_XL** は、2026-12-28 に量子化し直される前の版。新しい版は別のモデルとして並び、前の版と登録は残る。
- **画像**: 画像の部品（mmproj）はどの行にもあるが、取らない。

## Strata の目録（2027-01-01・v0.2.48）

32GB の Mac に載るのは Qwen4 の 2〜4bit・Muse Glimmer・Inkling-2-Mini。最初に試すなら Qwen4 の `gsq-rco-q3_k`（20.4 GB・上流の推奨）か、軽い `ud-iq2_xs`（17.2 GB）。

- **足した**: Qwen4 の UD-IQ2_XS・UD-Q2_K_XL、Mac での IQ2_S（3 行）と Mistral 5 Nano の GSQ-RCO、Hy4.1-Flash の 11 行（一番小さい物でも 48 GB で、32GB の Mac には出ない）。
- **直した**: Unsloth が差し替えた 3 行の大きさ。Mistral 5 Nano は macOS 26 から。
- **出さなくした**: Hy4 4.0 の 5 行（上流が「手元にある物だけ」にした）。入れてある物は動く。
- **Mac では 0.2.48 を求める**（Qwen4 の IQ2_S）: 0.2.45 は 24〜32GB の Mac で起動時に落ち、0.2.46 は下書きで失敗する報告がある。
- **載せない**: Qwen3.8-Flash-Next を SSD から読んで動かす形。32GB の M4 で毎秒 9〜14 トークンという公式の実測があるが、メモリーをほぼ使い切るので、常駐のある Mac では勧められない。
- Mac に置く量は、上流の式から計算した推定。この Mac では動かしていない。

## 取得の記録（2026-12-23・使い捨てのサーバーから AONEXIS の導入と取得の機能で）

- **MLX の導入**: mlx-vlm 0.8.6・mlx 0.33.0 と、合わせて 69 個。約 50 秒、入れた後は 1.0 GB。SHA-256 の一覧に合わない物は入らない。
- **Qwen3.5-4B 4bit**（revision `32f3e8ecf654…`）: 11 ファイル・3,061,131,350 バイト（使わない `.gitattributes` は取らない）。約 9 分。途中（約 406 MB）で止め、同じ所から再開して揃った。全ファイルが Hugging Face の記録と一致し、`model.safetensors` の SHA-256 は `5fb9acd0246866381cf8c5c354c6db1019f6498eec4ccb4f5edcc71ffeacb2db`。

## 実機で確かめること

1. `mlx-community/Qwen3.5-4B-MLX-4bit` で、起動・会話・流す応答・道具・JSON・画像・思考の入切・停止・解放。
2. 速さと、実際のメモリーの量。目録の「要る量」を実測で直す。
3. Splash との載せ替え（MLX を使うと Splash が止まり、Splash を頼むと戻る）。偽のサーバーでは、読み込みに失敗したら Splash が戻ることまで確かめた。
4. Splash の目録からの取得（手順は `design-local-llm-runtimes.md` の「Splash のモデルの取得」の最後）。
5. そのあと `lmstudio-community/Muse-Glimmer-1.5-30B-MLX-4bit`（17,404,967,633 バイト）。
