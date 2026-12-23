/** LLM の共通方針（runtime-policy）の型と、画面をまたいで使う小さな計算。
 *  Models の「LLM 共通設定」と、Settings →「AI アシスタント」（名前・会話の自動圧縮・Deep Research）の両方が使う
 *  （2026-11-29: モデルの動かし方ではない設定を Settings へ移したため、型を 1 か所へ出した）。 */
export interface CompactionPolicy { enabled: boolean; mode: "auto" | "percent"; percent: number; max_tokens: number }

/** 会話を畳み始めるプロンプトの大きさ。backend の app/models_mgmt/compaction.py と同じ式。 */
export const COMPACTION_BANDS: Array<[number, number]> = [[32768, 70], [131072, 75], [262144, 80]];
export function compactionThreshold(window: number, c: CompactionPolicy): number | null {
  if (!c.enabled || window <= 0) return null;
  let value: number;
  if (c.mode === "percent") value = Math.floor((window * c.percent) / 100);
  else {
    const percent = COMPACTION_BANDS.find(([limit]) => window <= limit)?.[1] ?? 85;
    value = Math.floor((window * percent) / 100);
    if (c.max_tokens) value = Math.min(value, c.max_tokens);
  }
  return value > 0 ? Math.max(2048, value) : null;
}
export const DEFAULT_COMPACTION: CompactionPolicy = { enabled: true, mode: "auto", percent: 80, max_tokens: 262144 };

/** AONEXISが常駐管理するローカルLLMランタイム。 */
export type LocalRuntime = "llama.cpp" | "strata" | "maya-s" | "radiance" | "sly-radiance" | "mlx" | "splash";
export const RUNTIME_LABEL: Record<string, string> = {
  "llama.cpp": "llama.cpp", strata: "Strata", "maya-s": "Maya", radiance: "Radiance", "sly-radiance": "Sly-Radiance",
  mlx: "MLX", splash: "Splash",
};
export interface AddonGpuPolicy {
  mode: "auto" | "swap" | "llm_first";
  restore: boolean;
  restore_delay_sec: number;
  max_lend_sec: number;
}
export interface SwapSchedulerPolicy { aging_seconds: number; prefetch: boolean }
export const DEFAULT_SWAP_SCHEDULER: SwapSchedulerPolicy = { aging_seconds: 30, prefetch: true };
export const DEFAULT_ADDON_GPU: AddonGpuPolicy = { mode: "auto", restore: true, restore_delay_sec: 15, max_lend_sec: 1800 };
/** 降ろした LLM を載せ直すのにかかる時間の実測（R9700）。会話の KV は llama.cpp 以外は失う。 */
export const RELOAD_SECONDS: Record<string, string> = {
  "llama.cpp": "約10秒（会話の KV も戻る）", radiance: "約15秒＋読み直し", "sly-radiance": "約4〜6分（初回は約10分）", strata: "約50〜120秒＋読み直し", "maya-s": "約60秒以上＋読み直し",
};
export interface RuntimePolicy {
  selected_runtime: LocalRuntime;
  selected_backend: "rocm" | "vulkan" | "metal" | "";
  coexistence: "exclusive" | "coexist";
  idle_unload_enabled: boolean;
  idle_unload_minutes: number;
  max_loaded_models: number;
  vram_margin_gib: number;
  gateway_only: boolean;
  drain_timeout_sec: number;
  preferred_models?: Partial<Record<LocalRuntime, string>>;
  assistant_name: string;
  chat: { timeout_seconds: number };
  deep_research: {
    auto_from_context?: boolean;
    evidence_context_chars: number;
    max_report_tokens: number;
    timeout_seconds: number;
  };
  compaction: CompactionPolicy;
  addon_gpu?: AddonGpuPolicy;
  swap_scheduler?: SwapSchedulerPolicy;
  amd_gpu: {
    enabled: boolean;
    profile: "quiet" | "balanced" | "full" | "custom";
    power_limit_watts: number;
    memory_clock_mode: "auto" | "minimum" | "limit";
    memory_clock_level: number;
    core_clock_mode: "auto" | "limit";
    core_clock_level: number;
  };
}
export interface RuntimeEnvironment {
  platform: string;
  gpu: string;
  runtimes: Array<{
    id: string; runtime: LocalRuntime; backend: string; label: string;
    available: boolean; installed: boolean; selected: boolean; running?: boolean;
    /** ホスト環境との不一致など、選ぶ前に伝えるべき注意。空なら問題なし。 */
    warning?: string;
    /** 導入・更新を担当するアドオンのid。未導入時の導線に使う。 */
    addon_id?: string;
    experimental?: boolean;
    /** 他のモデルと同時にロードできるか。Strata / Maya-S / Radiance は GPU を占有するので false。 */
    coexist?: boolean;
  }>;
  policy: RuntimePolicy;
  startup_models?: Array<{ runtime: LocalRuntime; alias: string; name: string; ready: boolean }>;
  /** チャットモデルごとの 1 リクエストの窓（会話の自動圧縮のプレビュー用） */
  compaction_windows?: Array<{ alias: string; runtime: string; name: string; window: number }>;
  context_budgets?: Array<{
    alias: string; name: string; window: number; output_tokens: number;
    research_evidence_chars: number; research_report_tokens: number; research_max_sources: number;
    search_pages: number; investigate_calls: number; rag_top_k: number; rag_chars: number; handoff_chars: number;
  }>;
  addon_gpu_state?: { lending: boolean; lent: Array<{ runtime: string; alias: string }>; waiting_llm_requests: number };
  amd_gpu: null | {
    bdf: string;
    vram_bytes: number;
    power: { current_watts: number; min_watts: number; max_watts: number; default_watts: number };
    memory: { supported: boolean; performance_level: string; levels: Array<{ level: number; mhz: number; current: boolean }> };
    core: { supported: boolean; levels: Array<{ level: number; mhz: number; current: boolean }> };
    helper_installed: boolean;
    presets: Record<"quiet" | "balanced" | "full", { power_limit_watts: number; memory_clock_mode: "auto" | "limit"; memory_clock_level: number; core_clock_mode: "auto"; core_clock_level: number }>;
  };
}

