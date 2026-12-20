/** 待ち時間の表示（編んだ星。2026-12-21 利用者「C、D をくるくる回したりしてローディング画面などに」「会話の待ちとかにも」）。
 *
 * 90 度回すと同じ形に重なるので、どこで繰り返しても継ぎ目が出ない。色は意味で分ける: blue = 通信・読み込み・道具、violet = AI が考えている。
 * 動きを控えめにしているとき（lib/motion.ts）は回さず、ゆっくり明滅させる。止めると、待っているのか固まったのかが分からない。 */
import { memo, useId } from "react";
import "./loader.css";

const RIBBON = "M-3 -173C-36 -125 -67 -70 -82 -15Q-88 6 -90 24L-50 46Q-44 30 -34 10C-22 -32 4 -90 36 -135C31 -150 24 -164 17 -175C12 -184 2 -183 -3 -173Z";
const FOLD = "M36 -135C45 -114 53 -90 58 -58C37 -68 18 -75 -10 -80C4 -100 20 -120 36 -135Z";
type Tone = "blue" | "violet";
const TONES: Record<Tone, { ribbons: [string, string][]; fold: string; shade: string }> = {
  blue: { ribbons: [["#45dcff", "#30aef0"], ["#1d78ff", "#0d55e6"], ["#1d78ff", "#0d55e6"], ["#45dcff", "#30aef0"]], fold: "#0640cc", shade: "#02218a" },
  violet: { ribbons: [["#b273ff", "#8c50e6"], ["#a864ff", "#7f42e0"], ["#9a4dff", "#7432dc"], ["#c49aff", "#a077ea"]], fold: "#4f189f", shade: "#35107a" },
};

export const Loader = memo(function Loader({ size = 24, tone = "blue", motion = "step", className = "" }: {
  size?: number; tone?: Tone; /** step = 90 度ずつカチッと、breathe = 縮んで広がる、turn = 一定の速さ */ motion?: "step" | "breathe" | "turn"; className?: string;
}) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const { ribbons, fold, shade } = TONES[tone];
  const ribbon = (n: number, over = false) => (
    <g key={`${n}${over}`} transform={`rotate(${n * 90})`} clipPath={over ? `url(#${id}k)` : undefined}><path d={RIBBON} fill={`url(#${id}${n})`} /></g>
  );
  return (
    <svg aria-hidden viewBox="-190 -190 380 380" width={size} height={size} className={`cd-loader cd-loader-${motion} cd-calm shrink-0 ${className}`}>
      <defs>
        {ribbons.map(([from, to], n) => (
          <linearGradient key={n} id={`${id}${n}`} gradientUnits="userSpaceOnUse" x1="-62" y1="-2" x2="-40" y2="-62">
            <stop offset="0" stopColor={to} /><stop offset="1" stopColor={from} />
          </linearGradient>
        ))}
        <linearGradient id={`${id}s`} gradientUnits="userSpaceOnUse" x1="14" y1="-84" x2="46" y2="-122">
          <stop offset="0" stopColor={shade} /><stop offset="1" stopColor={shade} stopOpacity="0" />
        </linearGradient>
        <clipPath id={`${id}k`}><path d="M-200 -200H200V-25H-200Z" /></clipPath>
      </defs>
      <g className="cd-loader-body">
        {[0, 1, 2, 3].map((n) => (
          <g key={n} transform={`rotate(${n * 90})`}><path d={FOLD} fill={fold} /><path d={FOLD} fill={`url(#${id}s)`} /></g>
        ))}
        {/* 帯は互い違いに重なる: 3 → 2 → 1 → 0 と描き、最後に 3 の上半分をもう一度重ねて輪を閉じる */}
        {[3, 2, 1, 0].map((n) => ribbon(n))}{ribbon(3, true)}
      </g>
    </svg>
  );
});

/** 画面（または枠）いっぱいの待ち表示。すぐ終わる読み込みでは出さない（少し遅れて現れる）。 */
export function LoadingView({ label = "読み込み中", full = false }: { label?: string; full?: boolean }) {
  return (
    <div role="status" className={`cd-loading-view grid place-content-center justify-items-center gap-4 text-sm text-zinc-500 dark:text-zinc-400 ${full ? "h-dvh" : "min-h-[40dvh] p-6"}`}>
      <Loader size={full ? 72 : 48} />
      <span>{label}</span>
    </div>
  );
}
