/** 細い線のグラフ。新しい値は「本当に進んだぶんだけ横へ流れて」入る（線の形は変形させず、グループを translateX。次の値が届くまでの時間をかけて linear。flow.ts）。
 *  控えめ・画面が隠れている・見えていないカードでは流さない。 */
import { useLayoutEffect, useMemo, useRef } from "react";
import { prefersReducedMotion } from "../../lib/motion";
import { metricsFlowMs } from "./flow";

export function Spark({ values, xs, shift, tone, flowKey, label }: { values: (number | null)[]; /** 点の横の位置（0〜100）。無ければ等間隔 */ xs?: number[]; /** 新しい値 1 つで左へ進む量（横 100 のうち）。無ければ 1 点ぶん */ shift?: number; tone: "cpu" | "ram"; flowKey: string; label: string }) {
  const g = useRef<SVGGElement>(null);
  const seen = useRef<string | null>(null);
  const anim = useRef<Animation | null>(null);
  const { line, area, step } = useMemo(() => {
    const n = Math.max(2, values.length);
    const stepX = 100 / (n - 1);
    const pts = values.flatMap((v, i) => (v == null ? [] : [[xs?.[i] ?? i * stepX, 28 - (Math.max(0, Math.min(100, v)) / 100) * 25] as const]));
    const d = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(2)} ${y.toFixed(2)}`).join("");
    return { line: d, area: d ? `${d}L${pts[pts.length - 1][0].toFixed(2)} 30L${pts[0][0].toFixed(2)} 30Z` : "", step: shift ?? stepX };
  }, [values, xs, shift]);
  useLayoutEffect(() => {
    const el = g.current;
    const first = seen.current === null;
    const changed = seen.current !== flowKey;
    seen.current = flowKey;
    if (!el || first || !changed || !step || prefersReducedMotion() || document.hidden || !el.animate) return;
    if (el.closest('[data-inview="0"]')) return;
    // 前の流れが残っていれば、いま見えている位置から続ける（跳ばない）。速さは 1 コマ ÷ 届く間隔で一定。
    const ms = metricsFlowMs();
    const rest = Math.max(0, new DOMMatrixReadOnly(getComputedStyle(el).transform).m41);
    const from = Math.min(rest + step, step * 2);
    anim.current?.cancel();
    anim.current = el.animate([{ transform: `translateX(${from}px)` }, { transform: "translateX(0)" }], { duration: ms * (from / step), easing: "linear" });
  }, [flowKey, step]);
  return (
    <svg className={`hm-spark ${tone}`} viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label={label}>
      <g ref={g}><path className="area" d={area} /><path className="line" d={line} /></g>
    </svg>
  );
}
