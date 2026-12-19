import type { Page } from "@playwright/test";

/** Models の画面を「ランタイムが 3 つ・モデルが 4 つ登録済み」の状態にする差し替え（外部へは何も取りに行かない）。
 *  検証用インスタンスにはランタイムもモデルも無いため、一覧と共通設定を確かめる spec はこれを使う。
 *  保存（runtime-policy の PUT）は受け取った値を policy へ重ねて返し、送られた本文を puts に残す。 */
export async function mockModelsWorld(page: Page): Promise<{ puts: Record<string, unknown>[] }> {
  const puts: Record<string, unknown>[] = [];
  let policy: Record<string, unknown> | null = null;
  let last: Record<string, unknown> = {};
  const models: Record<string, unknown[]> = {
    strata: [
      { id: "qwen-q4ks", name: "Strata", size_bytes: 111_769_915_520, loaded: true,
        details: { runtime: "strata", display_name: "Qwen3.8-Flash 122B", quantization: "Q4_K_S", port: 8097, vision_enabled: true } },
      { id: "qwen-iq3s", name: "Strata", size_bytes: 78_000_000_000, loaded: false,
        details: { runtime: "strata", display_name: "Qwen3.8-Flash 122B（軽い版）", quantization: "UD-IQ3_S", port: 8098 } },
    ],
    "llama.cpp": [
      { id: "gemma-27b", name: "llama.cpp", size_bytes: 17_400_000_000, loaded: false,
        details: { runtime: "llama.cpp", display_name: "Gemma 4 27B", quantization: "Q4_K_M", port: 8080, backend_label: "ROCm 10" } },
    ],
    radiance: [
      { id: "radiance-main", name: "Radiance", size_bytes: 52_000_000_000, loaded: false,
        details: { runtime: "radiance", display_name: "Inkling 2 Mini", quantization: "bf16", port: 8200, update_available: true } },
    ],
    "maya-s": [], "sly-radiance": [],
  };
  for (const [runtime, list] of Object.entries(models)) {
    await page.route(`**/api/v1/models/providers/${runtime}/models`, (route) => route.fulfill({ json: list }));
  }
  const aliases = [
    { runtime: "strata", alias: "qwen-q4ks", name: "Qwen3.8-Flash 122B", window: 262144 },
    { runtime: "strata", alias: "qwen-iq3s", name: "Qwen3.8-Flash 122B（軽い版）", window: 131072 },
    { runtime: "llama.cpp", alias: "gemma-27b", name: "Gemma 4 27B", window: 32768 },
  ];
  await page.route("**/api/v1/models/runtime-environment", async (route) => {
    const snapshot = await (await route.fetch()).json();
    policy ??= { ...snapshot.policy, selected_runtime: "strata", selected_backend: "", assistant_name: "AIアシスタント" };
    snapshot.policy = policy;
    snapshot.runtimes = [
      { id: "strata", runtime: "strata", backend: "", label: "Strata", installed: true, available: true, selected: true, running: true, coexist: false },
      { id: "llama-rocm", runtime: "llama.cpp", backend: "rocm", label: "llama.cpp / ROCm 10", installed: true, available: true, selected: false },
      { id: "radiance", runtime: "radiance", backend: "", label: "Radiance", installed: true, available: true, selected: false, experimental: true },
    ];
    snapshot.startup_models = aliases.filter((a) => a.runtime === "strata").map((a) => ({ runtime: a.runtime, alias: a.alias, name: a.name, ready: true }));
    snapshot.compaction_windows = aliases;
    snapshot.context_budgets = aliases.map((a) => ({
      alias: a.alias, name: a.name, window: a.window, output_tokens: Math.round(a.window / 10),
      research_evidence_chars: Math.min(390000, a.window * 2), research_report_tokens: Math.min(32768, a.window / 4), research_max_sources: 12,
      search_pages: 8, investigate_calls: 6, rag_top_k: 6, rag_chars: 24000, handoff_chars: 48000,
    }));
    last = snapshot;
    await route.fulfill({ json: snapshot });
  });
  await page.route("**/api/v1/models/runtime-policy", async (route) => {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    puts.push(body);
    policy = { ...(policy ?? {}), ...body };
    await route.fulfill({ json: { ...last, policy } });
  });
  return { puts };
}
