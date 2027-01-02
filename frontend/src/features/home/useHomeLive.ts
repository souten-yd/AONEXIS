/** ホームの「生きた動き」を止める・合わせるための小さな hooks。 */
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { prefersReducedMotion } from "../../lib/motion";

/** 画面が隠れたら、入れ物に data-paused="1" を付ける（CSS の動きを全部止める）。戻ったら外す。 */
export function usePauseWhenHidden(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const apply = () => { if (ref.current) ref.current.dataset.paused = document.hidden ? "1" : "0"; };
    apply();
    document.addEventListener("visibilitychange", apply);
    return () => document.removeEventListener("visibilitychange", apply);
  }, [ref]);
}

/** 高さが決まっている入れ物（PC の 1 画面）で、行が何本入るか。決まっていない（縦に流れる）ときは max。
 *  あふれた分は呼ぶ側が「ほか n 件」にする（カードの中はスクロールさせない）。 */
export function useFitCount(ref: RefObject<HTMLElement | null>, rowPx: number, gapPx: number, max: number, reservePx = 0, active = true): number {
  const [n, setN] = useState(max);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!active || !el || typeof ResizeObserver === "undefined") return;
    const measure = () => {
      // PC の 12 列の格子（高さ固定）のときだけ高さから決める。縦に流れる配置は max まで出す
      const grid = el.closest<HTMLElement>(".hm-home");
      const fixed = grid ? getComputedStyle(grid).gridTemplateColumns.split(" ").length === 12 : false;
      if (!fixed) { setN(max); return; }
      const h = el.clientHeight - reservePx;
      const row = (el.firstElementChild as HTMLElement | null)?.offsetHeight || rowPx;   // 先頭の行の実際の高さ（折り返し・狭い配置で変わる）。無ければ見積り
      setN(Math.max(1, Math.min(max, Math.floor((h + gapPx) / (row + gapPx)))));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    if (el.parentElement) ro.observe(el.parentElement);
    return () => ro.disconnect();
  }, [ref, rowPx, gapPx, max, reservePx, active]);
  return n;
}

/** 余った高さを使う一覧（スマホの 1 画面）で、高さ rowPx の行が何本入るか。入れ物の高さは中身で変わらない物（flex: 1 1 0・overflow: hidden）。
 *  on が偽の間は測らない（全部出す時）。あふれた分は呼ぶ側が「ほか n」にする。 */
export function useRowsFit(ref: RefObject<HTMLElement | null>, rowPx: number, on = true): number {
  const [n, setN] = useState(2);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!on || !el || typeof ResizeObserver === "undefined") return;
    const measure = () => setN(Math.max(1, Math.floor((el.clientHeight + 0.5) / rowPx)));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref, rowPx, on]);
  return n;
}

/** 一覧から消えた行を 240ms だけ「抜ける」状態で残す（右へ抜けて、残りが詰まる）。控えめでは残さない。 */
export function useLeaving<T extends { key: string }>(items: T[]): { item: T; leaving: boolean }[] {
  const prev = useRef<T[]>(items);
  const [gone, setGone] = useState<T[]>([]);
  useEffect(() => {
    const keys = new Set(items.map((i) => i.key));
    const removed = prev.current.filter((p) => !keys.has(p.key));
    prev.current = items;
    if (!removed.length || prefersReducedMotion() || document.hidden) return;
    setGone((g) => [...g, ...removed]);
    const t = window.setTimeout(() => setGone((g) => g.filter((x) => !removed.includes(x))), 240);
    return () => window.clearTimeout(t);
  }, [items]);
  const shown = items.map((item) => ({ item, leaving: false }));
  for (const g of gone) if (!items.some((i) => i.key === g.key)) shown.push({ item: g, leaving: true });
  return shown;
}
