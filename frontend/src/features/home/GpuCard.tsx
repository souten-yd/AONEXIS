/** ② GPU とモデル: 外の輪が GPU 使用率・内の輪が VRAM。載っているモデル・生成中/待機・速さ・並列・VRAM・コンテキスト・温度とファン。
 *  数字はメトリクスの WebSocket（2 秒）と要約（5〜15 秒）。間は数え上げで補間する。 */
import { useRef } from "react";
import { selectRuntimes, useHomeSummary } from "../../api/homeSummary";
import { useMetrics } from "../../stores";
import { useExpert } from "../../components/ExpertSwitch";
import { Count } from "./Count";
import { HomeIcon } from "./icons";
import { Eq, HomeCard, Meter, StatusDot } from "./parts";
import { nextLevel, Ring, type LoadLevel } from "./Ring";

const GB = 1024 ** 3;
const k = (n: number) => `${Math.round(n / 1024)}k`;
const PHASE: Record<string, string> = { prefill: "読み込み中", think: "思考中", generate: "生成中" };
const RUNTIME: Record<string, string> = { strata: "Strata", maya: "Maya", radiance: "Radiance", mlx: "MLX", splash: "Splash" };

export function GpuCard() {
  const expert = useExpert();
  const gpu = useMetrics((s) => s.latest?.gpu);
  const loaded = useMetrics((s) => s.latest !== null);
  const rt = useHomeSummary(selectRuntimes).data;
  const level = useRef<LoadLevel>("idle");
  const gpuPct = gpu?.utilization_percent ?? null;
  level.current = nextLevel(level.current, gpuPct);
  const vramPct = gpu?.vram_used_bytes != null && gpu.vram_total_bytes ? (gpu.vram_used_bytes / gpu.vram_total_bytes) * 100 : null;

  const endpoints = rt?.endpoints ?? [];
  const live = [...endpoints].sort((a, b) => b.busy - a.busy)[0];
  const failed = rt?.failed?.[0];
  const last = rt?.last_local;
  const item = live ?? last ?? null;
  const busy = !!live && live.busy > 0;
  const chip = busy ? PHASE[live!.phase] ?? "生成中" : live ? "待機中" : failed ? "起動失敗" : last ? "アンロード" : "未ロード";
  const used = item ? (item.timed_by_controldeck ? item.ctx_active : item.ctx_used) : null;
  const total = item?.ctx_total ?? 0;
  const decode = item ? (item.tokens_per_second || item.tokens_per_second_single || 0) : 0;
  const name = (live?.runtime === "splash" ? live.label : live?.running_alias) ?? (failed ? failed.alias : last?.running_alias) ?? "モデルは載っていません";
  const meta = live ? [RUNTIME[live.runtime ?? ""] ?? live.runtime ?? "llama.cpp", live.ctx_total ? k(live.ctx_total) : ""].filter(Boolean).join(" · ") : failed ? failed.error : last ? "最後に動いていたモデル" : "呼ばれると自動で載ります";

  return (
    <HomeCard title="GPU とモデル" titleId="h-gpu" to="/models?tab=llm" moreLabel="Models" index={1} className="hm-gpu" testId="home-gpu" data-load={level.current}>
      <div className="hm-gpu-body">
        <Ring gpu={gpuPct} vram={vramPct}>
          <span className="hm-big num">{gpu ? <><Count value={gpuPct == null ? null : Math.round(gpuPct)} /><small>%</small></> : loaded ? "N/A" : "—"}</span>
          <span className="hm-lbl">GPU</span>
        </Ring>
        <div className="hm-gpu-info">
          <div className="hm-model">
            <StatusDot tone={busy ? "busy" : live ? "ok" : failed ? "err" : "idle"} />
            <div className="hm-model-n"><b title={name}>{name}</b><span title={live ? `${meta} · ポート ${live.port}` : meta}>{meta}</span></div>
            <span className={`hm-chip ${busy ? "busy" : failed && !live ? "err" : ""}`} data-testid="home-model-state">{busy && <Eq />}<span>{chip}</span></span>
          </div>
          <div className="hm-stats">
            <div><span className="k">速さ</span><b className="num">{live ? <Count value={decode} dec={1} own /> : "—"} <small>tok/s</small></b></div>
            <div><span className="k">並列</span><b className="num">{live ? <><Count value={live.busy} own /><small> / {live.slots}</small></> : "—"}</b></div>
            <div><span className="k">VRAM</span><b className="num">{gpu?.vram_used_bytes != null ? <><Count value={gpu.vram_used_bytes / GB} dec={1} /><small> / {Math.round((gpu.vram_total_bytes ?? 0) / GB)} GB</small></> : "N/A"}</b></div>
          </div>
          {total > 0 && used != null && <Meter label="コンテキスト" ratio={used / total} text={`${Math.round(used / 1024)}k`} testId="home-ctx" />}
          <div className="hm-foot num" data-testid="home-gpu-foot">
            {/* 狭い幅で項目が中途半端に折り返さないよう、まとまりごとに行を分ける（2026-12-02 iPhone で崩れて見えた） */}
            <span className="hm-foot-row">
              {gpu?.temperature_c != null && <span><Count value={Math.round(gpu.temperature_c)} />°C</span>}
              {gpu?.fan_rpm != null && <span className="hm-fan"><HomeIcon name="fan" className="hm-spin" /><Count value={Math.round(gpu.fan_rpm / 10) * 10} /> rpm</span>}
            </span>
            {expert && live && (
              <span className="hm-foot-row hm-foot-x" data-testid="home-gpu-foot-expert">
                {live.prefill_tokens_per_second > 0 && <span>前処理 {Math.round(live.prefill_tokens_per_second).toLocaleString()} tok/s</span>}
                {rt?.power?.enabled && rt.power.today_yen != null && <span title="LLM が処理していた間の電力量から出した、今日の電気代">LLM の電気代 今日 約 {rt.power.today_yen.toFixed(0)} 円</span>}
              </span>
            )}
            {expert && failed && <span className="hm-foot-row hm-gpu-err" title={failed.error}>{failed.alias}: {failed.error}</span>}
          </div>
        </div>
      </div>
    </HomeCard>
  );
}
