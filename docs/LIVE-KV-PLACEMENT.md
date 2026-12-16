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

## Maya Qwen4 MoE on HIP (verified build only)

The Qwen4 MoE instance setting is for **live KV pages**. With the verified
`maya-qwen4moe 0.1.0-dev+v1.2.19` HIP binary it writes only the Maya config's
`MAYA_Q4_GPU_KV_RAM`: absent for Auto (engine default), `0` for VRAM, `1`
for pinned host RAM read by the GPU. The adapter does not set weight
placement, disk caches, or KV precision. Changing its memory demand can still
affect the engine's automatic weight placement on larger models.

The setting is not exposed for a missing engine, CPU/CUDA/SYCL, older
or unverified versions, Hy4, or any other family. Existing overrides
can be cleared without a supported binary. Detection reads the version and feature markers from the managed binary;
it does not certify byte identity with the tested binary or execute it.
After a downgrade, an explicit ControlDeck override blocks startup until
it is reset to Auto; pre-existing hand-written Maya settings are left alone.
If the config also sets the upstream explicit VRAM context limit, placement
selection is disabled rather than silently combining two policies.

Verification: upstream f8cbd3e0, deterministic q4tiny-full fixture
(SHA256 f500cde749faf0360ef8a0cdd72ead75999988b4f708dbbd848a276e94bb34eb),
host planner and 32-lane emulation passed. A separate gfx1201 HIP build
ran each mode on R9700 with the same q8 format, 512 positions, the same
six output tokens and 3 MiB of model weights in VRAM. RAM mode reported
pinned KV pages. This is a tiny fixture, not a speed or capacity benchmark
for Qwen4-35B. No new engine or model was installed into production.
