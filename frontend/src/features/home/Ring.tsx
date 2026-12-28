/** GPU の輪: 外が GPU 使用率、内が VRAM。後ろの光が負荷に応じて脈打つ（3 段だけ。値ごとに作り直さない）。
 *  弧の伸び縮みは stroke-dashoffset。次の値が届くまでの時間（flow.ts）をかけて linear で移る（--flow）。 */
import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { metricsFlowMs } from "./flow";

export function Ring({ gpu, vram, children }: { gpu: number | null; vram: number | null; children: ReactNode }) {
  const g = gpu == null ? 0 : Math.max(0, Math.min(100, gpu));
  const v = vram == null ? 0 : Math.max(0, Math.min(100, vram));
  // 開いて最初の値が届いたときだけ、輪がすっと満ちる（PC の盤。以後は届く間隔に合わせた等速）
  const [settled, setSettled] = useState(false);
  const has = gpu != null;
  useEffect(() => {
    if (!has || settled) return;
    const t = window.setTimeout(() => setSettled(true), 1100);
    return () => window.clearTimeout(t);
  }, [has, settled]);
  return (
    <div className="hm-ring-wrap" data-testid="home-ring" data-first={settled ? undefined : ""}>
      <span className="hm-halo" aria-hidden />
      <svg className="hm-ring" style={{ "--flow": `${Math.round(metricsFlowMs())}ms` } as CSSProperties} viewBox="0 0 120 120" role="img" aria-label={`GPU 使用率 ${gpu == null ? "なし" : `${Math.round(g)}%`}・VRAM ${vram == null ? "なし" : `${Math.round(v)}%`}`}>
        {/* 目盛り（PC の盤だけ出す・静止）: 60 本 */}
        <circle className="hm-tick" cx="60" cy="60" r="58.6" pathLength="120" aria-hidden />
        <circle className="hm-trk" cx="60" cy="60" r="52" />
        <circle className="hm-arc hm-a-gpu" cx="60" cy="60" r="52" pathLength="100" style={{ "--v": g.toFixed(1) } as CSSProperties} />
        <circle className="hm-trk" cx="60" cy="60" r="41" />
        <circle className="hm-arc hm-a-vram" cx="60" cy="60" r="41" pathLength="100" style={{ "--v": v.toFixed(1) } as CSSProperties} />
      </svg>
      <div className="hm-ring-c">{children}</div>
    </div>
  );
}

export type LoadLevel = "idle" | "mid" | "busy";
/** 負荷の段（脈の速さ）。境目で行き来しないよう 5 ポイントの余裕を持たせる。 */
export function nextLevel(prev: LoadLevel, gpu: number | null): LoadLevel {
  const g = gpu ?? 0;
  const up = (t: number) => g >= t;
  const down = (t: number) => g >= t - 5;
  if (prev === "busy") return down(55) ? "busy" : up(15) ? "mid" : "idle";
  if (prev === "mid") return up(55) ? "busy" : down(15) ? "mid" : "idle";
  return up(55) ? "busy" : up(15) ? "mid" : "idle";
}
