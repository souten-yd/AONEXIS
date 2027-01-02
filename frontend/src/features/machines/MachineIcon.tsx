/** 機械の線画（小箱・塔・ゲームの塔）。大きさと様子を受け取る。色は currentColor か、親の --m（styles/machines.css）。
 *  様子は色でなく形と明るさで: 動く = 灯が点き脈打つ、空き = 灯が点く、寝る・切 = 灯が消え薄い、ゲーム中 = 面を塗る、つながらない = 破線。
 *  16px でも読めるよう、24px 未満では中の細い線を省く。 */
import type { MachineShape } from "./colors";

export type MachineIconState = "ready" | "working" | "gaming" | "asleep" | "waking" | "unreachable" | "off";

export function MachineIcon({ shape, state = "ready", size = 48, className = "", title }: {
  shape: MachineShape; state?: MachineIconState; size?: number; className?: string; title?: string;
}) {
  const small = size < 24;
  const dim = state === "asleep" || state === "off";
  const lit = state === "working" || state === "ready" || state === "gaming" || state === "waking";
  const sw = small ? 3.2 : size < 40 ? 2 : 1.5;
  const body = shape === "mini" ? <rect x="5" y="16" width="38" height="16" rx="5" />
    : shape === "game" ? <rect x="12" y="5" width="24" height="38" rx="3.5" />
      : <rect x="14" y="5" width="20" height="38" rx="3.5" />;
  const led = shape === "mini" ? [36.5, 24] : shape === "game" ? [24, 16.5] : [24, 37];
  return (
    <svg viewBox="0 0 48 48" width={size} height={size} role={title ? "img" : undefined} aria-label={title} aria-hidden={title ? undefined : true}
      className={`mc-icon ${className}`} data-shape={shape} data-state={state} fill="none" stroke="currentColor" strokeWidth={sw}
      strokeLinecap="round" strokeLinejoin="round" strokeDasharray={state === "unreachable" ? (small ? "5 4" : "3 3.5") : undefined}
      style={{ color: "var(--m, currentColor)", opacity: dim ? 0.5 : undefined, flex: "none" }}>
      <g fill={state === "gaming" ? "color-mix(in srgb, var(--m, currentColor) 22%, transparent)" : "none"}>{body}</g>
      {!small && shape === "mini" && <path d="M13 36.5h22" />}
      {!small && shape === "tower" && <><path d="M18.5 11.5h11" /><rect x="18.5" y="18" width="11" height="4.5" rx="1" /><rect x="18.5" y="25.5" width="11" height="4.5" rx="1" /></>}
      {shape === "game" && <><circle cx="24" cy="16.5" r={small ? 5 : 6} /><circle cx="24" cy="31.5" r={small ? 5 : 6} /></>}
      {small && shape === "tower" && <path d="M19.5 14h9" />}
      {!small && <circle className={state === "working" || state === "waking" ? "mc-led on" : "mc-led"} cx={led[0]} cy={led[1]} r="1.8" stroke="none"
        fill={lit ? "var(--m, currentColor)" : "none"} />}
      {!small && !lit && <circle cx={led[0]} cy={led[1]} r="1.5" strokeWidth="1" />}
    </svg>
  );
}
