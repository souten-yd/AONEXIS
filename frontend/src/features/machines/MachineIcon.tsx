/** 機械の小さい絵（小箱・塔・ゲーム機）と色の番号。ホームの機械の区画と、設定の AI の早見表で同じ物を使う。
 *  色は styles/machines.css の --m-1..（1＝この機械、2＝控え、3＝ゲーム PC、4＝そのほか）。絵は線だけで、色は currentColor。 */
import "../../styles/machines.css";

export type MachineRole = "command" | "standby" | "gaming" | "node";
export type MachineShape = "mini" | "tower" | "console";

/** 役から絵を決める。役が分からないときは並びの順（1 台目＝小箱、2 台目＝塔、3 台目＝ゲーム機、あとは塔）。 */
export function machineShape(role: MachineRole | null | undefined, index = 0): MachineShape {
  if (role === "command") return "mini";
  if (role === "gaming") return "console";
  if (role === "standby" || role === "node") return "tower";
  return index === 0 ? "mini" : index === 2 ? "console" : "tower";
}

/** 役から色の番号（--m-N の N）を決める。 */
export function machineTone(role: MachineRole | null | undefined, index = 0): 1 | 2 | 3 | 4 {
  if (role === "command") return 1;
  if (role === "standby") return 2;
  if (role === "gaming") return 3;
  if (role === "node") return 4;
  return index === 0 ? 1 : index === 1 ? 2 : index === 2 ? 3 : 4;
}

export function MachineIcon({ shape, size = 16, className }: { shape: MachineShape; size?: number; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden className={className} data-machine-shape={shape}>
      {shape === "mini" && <><rect x="3" y="8" width="18" height="8.5" rx="2.6" /><path d="M7 12.3h.01M7.5 19.5h9" /></>}
      {shape === "tower" && <><rect x="6.5" y="2.5" width="11" height="19" rx="2.2" /><path d="M10 6.5h4M10 9.8h4M12 16.8h.01" /></>}
      {shape === "console" && <><path d="M7.2 7h9.6a4.4 4.4 0 0 1 4.3 3.5l1 4.6a2.6 2.6 0 0 1-4.5 2.3L15.6 15H8.4l-2 2.4a2.6 2.6 0 0 1-4.5-2.3l1-4.6A4.4 4.4 0 0 1 7.2 7z" /><path d="M7.5 9.8v3M6 11.3h3M15.6 11.3h.01M17.8 11.3h.01" /></>}
    </svg>
  );
}
