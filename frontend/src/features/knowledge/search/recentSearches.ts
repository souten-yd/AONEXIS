/** 最近の検索（この端末に覚える。「探す」の入口に出し、タップでもう一度探す）。 */
import { useSyncExternalStore } from "react";
import { parseMaterials, type MaterialKind } from "../../../api/materialKinds";

const KEY = "control-deck:knowledge-search-recent";
const MAX = 6;
const listeners = new Set<() => void>();
const EMPTY: string[] = [];
let memory: string[] = [];
let cachedRaw: string | null = null;
let cached: string[] = [];

function read(): string[] {
  let raw: string | null;
  try { raw = localStorage.getItem(KEY); } catch { return memory; }
  if (raw === cachedRaw) return cached;   // 同じ中身なら同じ配列を返す（useSyncExternalStore の決まり）
  cachedRaw = raw;
  try {
    const parsed: unknown = JSON.parse(raw ?? "[]");
    cached = Array.isArray(parsed) ? parsed.filter((q): q is string => typeof q === "string" && q.trim() !== "").slice(0, MAX) : [];
  } catch { cached = []; }
  return cached;
}
function write(next: string[]) {
  memory = next;
  try { localStorage.setItem(KEY, JSON.stringify(next)); } catch { /* 保存できない端末はこの画面の間だけ */ }
  listeners.forEach((l) => l());
}
export function rememberSearch(query: string) {
  const q = query.trim();
  if (q) write([q, ...read().filter((x) => x !== q)].slice(0, MAX));
}
export function forgetSearch(query: string) { write(read().filter((x) => x !== query)); }
export function clearSearches() { write([]); }
export function useRecentSearches(): string[] {
  return useSyncExternalStore((l) => { listeners.add(l); return () => { listeners.delete(l); }; }, read, () => EMPTY);
}

/** 「資料」のチップで最後に選んだ種類（この端末に覚える。空＝資料の全部）。語彙は api/materialKinds.ts。 */
const KINDS_KEY = "control-deck:knowledge-search-material-kinds";
export function rememberedKinds(): MaterialKind[] {
  try { return parseMaterials(localStorage.getItem(KINDS_KEY)); } catch { return []; }
}
export function rememberKinds(kinds: readonly MaterialKind[]) {
  try { localStorage.setItem(KINDS_KEY, kinds.join(",")); } catch { /* 保存できない端末はこの画面の間だけ */ }
}
