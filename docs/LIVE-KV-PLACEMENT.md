# ローカル推論の KV キャッシュ配置
対象は生成中に更新する KV。モデル重み、再利用用の退避キャッシュ、KV の量子化やコンテキスト上限とは別。新規設定も既存設定も既定は自動で、実行中プロセスは変更しない。明示指定の適用は次のモデル起動時。

| ランタイム | 設定の意味 |
| --- | --- |
| llama.cpp | 自動は引数なし。RAM は `--no-kv-offload`、VRAM 優先は `--kv-offload`。後者は GPU に載る層の配置に従うため全層 VRAM の保証ではない。CPU 専用で VRAM 優先は保存不可。 |
| Strata | Qwen の常駐トークン設定などは別物。Inkling のホスト退避は一部の層とバックエンドに限られ、現行の HIP で有効とは確認できないため一律の RAM 切り替えは追加しない。 |
| Maya | 一部のモデルに新しいトークンを VRAM、長い履歴を RAM 側に置くハイブリッド方式がある。系列・同時実行数で異なるため、全 KV の RAM 切り替えとしては扱わない。 |
| Radiance | 既存の RAM への重みオフロード、追い出された prefix KV の RAM 保持は使用中の KV 配置とは別。 |
| Sly-Radiance | 上流 vLLM の CPU 退避は GPU と CPU の併用であり、搭載版の対応を確認するまで切り替えを表示しない。 |
| Ollama | 既存の KV 形式の選択は量子化。使用中の KV を製品側からモデル別に RAM へ強制する対応は未確認。 |

参照: [llama.cpp server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)、[vLLM KV Offloading](https://docs.vllm.ai/en/latest/features/kv_offloading_usage/)。
