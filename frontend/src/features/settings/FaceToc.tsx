/** 設定の面の目次（PC の広い幅だけ。pages/Settings.tsx の右の列）。
 *  面の中身は部品ごとに作りが違うので、目次は描かれたカードの題（h3）から作る。遅れて届くカードも拾い、見ている所に印を付ける。
 *  目次は案内だけで、値は持たない。見た目は settings.css の .st-toc。 */
import { useEffect, useRef, useState, type RefObject } from "react";

interface Entry { el: HTMLElement; text: string }

const titleOf = (h: HTMLElement) => (h.textContent ?? "").replace(/エキスパート$/, "").replace(/要対応$/, "").trim();
/** カードの中のカード（入れ子）の題は拾わない。 */
const collect = (root: HTMLElement): Entry[] => [...root.querySelectorAll<HTMLElement>("h3")]
  .filter((h) => h.offsetParent !== null && !h.closest(".st-card")?.parentElement?.closest(".st-card"))
  .map((el) => ({ el, text: titleOf(el) })).filter((e) => e.text !== "");

export function FaceToc({ root, face }: { root: RefObject<HTMLElement>; face: string }) {
  const [items, setItems] = useState<Entry[]>([]);
  const [current, setCurrent] = useState(0);
  // 目次で選んだ枠は、自分で画面を送るまで「見ている所」のままにする（面の終わりの枠は上まで届かないので、位置だけでは決まらない）
  const pinned = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const el = root.current;
    if (!el) return;
    let frame = 0;
    let list: Entry[] = [];
    const mark = () => {
      let at = 0;
      list.forEach((e, i) => { if (e.el.getBoundingClientRect().top < 150) at = i; });
      const pin = list.findIndex((e) => e.el === pinned.current);
      if (pin >= 0) at = pin;
      setCurrent(at);
    };
    const refresh = () => {
      frame = 0;
      const next = collect(el);
      if (next.length !== list.length || next.some((e, i) => e.el !== list[i].el || e.text !== list[i].text)) { list = next; setItems(next); }
      mark();
    };
    const queue = () => { if (!frame) frame = requestAnimationFrame(refresh); };
    refresh();
    const seen = new MutationObserver(queue);
    seen.observe(el, { childList: true, subtree: true });
    document.addEventListener("scroll", queue, { capture: true, passive: true });
    const release = () => { pinned.current = null; };
    for (const type of ["wheel", "touchmove", "keydown"] as const) window.addEventListener(type, release, { passive: true });
    return () => { seen.disconnect(); document.removeEventListener("scroll", queue, { capture: true });
      for (const type of ["wheel", "touchmove", "keydown"] as const) window.removeEventListener(type, release); if (frame) cancelAnimationFrame(frame); };
  }, [root, face]);
  const go = (e: Entry) => {
    pinned.current = e.el;
    setCurrent(items.indexOf(e));
    const calm = document.documentElement.dataset.motion === "reduce" || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    (e.el.closest<HTMLElement>("section") ?? e.el).scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
  };
  return (
    <aside className="st-toc" aria-label="この面の目次" data-testid="settings-toc">
      {items.length > 1 && <>
        <p className="lx-eyebrow">この面</p>
        <ol>
          {items.map((e, i) => (
            <li key={`${i}-${e.text}`}><button type="button" aria-current={i === current ? "location" : undefined} onClick={() => go(e)}>{e.text}</button></li>
          ))}
        </ol>
      </>}
    </aside>
  );
}
