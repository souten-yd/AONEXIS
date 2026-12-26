/** Lux の計器（PC の盤用。見た目は styles/lux.css の .lx-gauge・.lx-trace・.lx-cores）。
 *  素の SVG と CSS だけで描く（ライブラリなし）。動きは値が変わったときの 1 回の移りだけで、待機中は止まっている。 */
import type { CSSProperties, ReactNode } from "react";

/** 弧の計器（270°）。value は 0〜100。null は「読めない」（弧を出さず、数字は —）。 */
export function Gauge({ value, label, tone = "accent", unit = "%", inner, children }: {
  value: number | null | undefined; label: string; tone?: "accent" | "ram" | "ok" | "metal"; unit?: string;
  /** 内側の細い弧（0〜100）。GPU の VRAM など、もう 1 つの割合 */
  inner?: number | null;
  /** 数字の下の小さな 1 行 */
  children?: ReactNode;
}) {
  const v = value == null || !Number.isFinite(value) ? null : Math.max(0, Math.min(100, value));
  const i = inner == null || !Number.isFinite(inner) ? null : Math.max(0, Math.min(100, inner));
  return (
    <div className="lx-gauge" data-tone={tone} data-hot={v != null && v >= 90 ? "" : undefined}>
      <svg viewBox="0 0 120 120" role="img" aria-label={`${label} ${v == null ? "読めません" : `${Math.round(v)}${unit}`}`}>
        <g transform="rotate(135 60 60)">
          <path className="k" d="M117 60A57 57 0 1 1 60 3" pathLength="270.9" />
          <circle className="t" cx="60" cy="60" r="50" pathLength="100" />
          {v != null && <circle className="v" cx="60" cy="60" r="50" pathLength="100" style={{ "--v": (v * 0.75).toFixed(2) } as CSSProperties} />}
          {inner !== undefined && <circle className="t in" cx="60" cy="60" r="42" pathLength="100" />}
          {i != null && <circle className="v in" cx="60" cy="60" r="42" pathLength="100" style={{ "--v": (i * 0.75).toFixed(2) } as CSSProperties} />}
        </g>
      </svg>
      <div className="lx-gauge-c">
        <b>{v == null ? "—" : Math.round(v)}<small>{unit}</small></b>
        <span>{label}</span>
        {children && <em>{children}</em>}
      </div>
    </div>
  );
}

/** 細い線のグラフ（静止。値の配列をそのまま描く）。max を省くと 100。 */
export function Trace({ values, max = 100, label, tone = "accent" }: { values: number[]; max?: number; label: string; tone?: "accent" | "ram" | "ok" | "metal" }) {
  const n = Math.max(2, values.length);
  const pts = values.map((v, i) => `${i ? "L" : "M"}${((i * 100) / (n - 1)).toFixed(2)} ${(28 - (Math.max(0, Math.min(max, v)) / (max || 1)) * 25).toFixed(2)}`).join("");
  return (
    <svg className="lx-trace" data-tone={tone} viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label={label}>
      {pts && <><path className="a" d={`${pts}L100 30L0 30Z`} /><path className="l" d={pts} /></>}
    </svg>
  );
}

/** コアごとの縦の棒 */
export function Cores({ values, label }: { values: number[]; label: string }) {
  return (
    <div className="lx-cores" role="img" aria-label={label}>
      {values.map((c, i) => <i key={i} title={`コア ${i}: ${Math.round(c)}%`} data-hot={c >= 90 ? "" : undefined} style={{ "--p": (Math.max(3, Math.min(100, c)) / 100).toFixed(3) } as CSSProperties} />)}
    </div>
  );
}

/** 線の上端: 見えている点の最大を、きりのよい値へ切り上げる */
export function niceMax(values: number[], floor: number): number {
  const top = Math.max(floor, ...values);
  const unit = 10 ** Math.floor(Math.log10(top));
  return Math.ceil(top / unit) * unit;
}
