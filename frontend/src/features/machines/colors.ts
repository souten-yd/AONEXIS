/** 機械ごとの色の番号（styles/machines.css の --m-1..）。ホームの盤と AI の早見表が同じ決め方を使う。
 *  1 = この機械、2 = 控え（role "standby"）、3 = ゲーム（role "gaming"）、ほかは並び順に空いている番号（4 台目からは 4〜6 を回す）。
 *  役が分からない一覧（id だけ）でも、手元 → 2 台目 → 3 台目の順に 1・2・3 になる。 */
export interface MachineColorKey { id: string; here?: boolean; role?: string | null }

export const MACHINE_SLOTS = 6;
const HERE_IDS = new Set(["", "local"]);
const isHere = (m: MachineColorKey) => m.here === true || HERE_IDS.has(m.id);

/** 機械の id → 色の番号（1〜6）。同じ並びなら、いつも同じ答え。 */
export function machineSlots(machines: MachineColorKey[]): Record<string, number> {
  const out: Record<string, number> = {};
  const used = new Set<number>();
  const take = (m: MachineColorKey | undefined, slot: number) => { if (m && !(m.id in out) && !used.has(slot)) { out[m.id] = slot; used.add(slot); } };
  take(machines.find(isHere), 1);
  take(machines.find((m) => !isHere(m) && m.role === "standby"), 2);
  take(machines.find((m) => !isHere(m) && m.role === "gaming"), 3);
  let spare = 4;
  for (const m of machines) {
    if (m.id in out) continue;
    const free = [2, 3].find((s) => !used.has(s) && !isHere(m));
    const slot = free ?? (isHere(m) ? 1 : 4 + ((spare++ - 4) % (MACHINE_SLOTS - 3)));
    out[m.id] = slot; used.add(slot);
  }
  return out;
}

/** CSS の色（var(--m-n)）。番号が無ければ灰色。 */
export const machineColor = (slot: number | undefined): string => (slot && slot >= 1 && slot <= MACHINE_SLOTS ? `var(--m-${slot})` : "var(--m-gray)");

/** 機械の絵の形。役と OS から決める（形の欄が届けばそれを使う）。 */
export type MachineShape = "mini" | "tower" | "game";
export const machineShape = (m: { kind?: string | null; role?: string | null; shape?: string | null }): MachineShape =>
  (m.shape === "mini" || m.shape === "tower" || m.shape === "game" ? m.shape : m.role === "gaming" ? "game" : m.kind === "mac" ? "mini" : "tower");
