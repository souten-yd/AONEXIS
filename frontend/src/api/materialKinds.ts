/** 資料の種類の語彙（探す・資料・入れるが同じ表を読む）。表は backend の knowledge/material_kinds.py の 1 か所にあり、
 *  ここは生成された定義（materialKinds.generated.ts）から導くだけ。読み替えの表を画面で持たない（2026-12-13）。 */
import { MATERIAL_KINDS, NEWS_LABEL, NEWS_TYPES } from "./materialKinds.generated";

export type MaterialKind = (typeof MATERIAL_KINDS)[number]["id"];
export type NewsType = (typeof NEWS_TYPES)[number];
/** チップの並び（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査） */
export const MATERIALS: ReadonlyArray<readonly [MaterialKind, string]> = MATERIAL_KINDS.map((k) => [k.id, k.label] as const);
export const MATERIAL_IDS: readonly MaterialKind[] = MATERIAL_KINDS.map((k) => k.id);
export const MATERIAL_LABEL: Record<string, string> = Object.fromEntries(MATERIALS);
/** 手元に文書が無く、Noesis にだけある種類（講座・参照コード・ベンチマーク） */
export const NOESIS_ONLY: readonly MaterialKind[] = MATERIAL_KINDS.filter((k) => k.source === "noesis").map((k) => k.id);
export { NEWS_LABEL, NEWS_TYPES };

export const isMaterial = (value: string | null | undefined): value is MaterialKind => MATERIAL_IDS.includes(value as MaterialKind);
/** 「a,b,c」の並びを、表の順の種類の配列へ（知らない語は落とす・重複は 1 つ）。 */
export function parseMaterials(value: string | null | undefined): MaterialKind[] {
  const set = new Set((value ?? "").split(",").map((s) => s.trim()));
  return MATERIAL_IDS.filter((id) => set.has(id));
}
/** 選びを入れ替える（表の順を保つ）。 */
export function toggleMaterial(current: readonly MaterialKind[], id: MaterialKind): MaterialKind[] {
  return MATERIAL_IDS.filter((k) => (k === id ? !current.includes(id) : current.includes(k)));
}
