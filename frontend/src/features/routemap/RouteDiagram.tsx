/** ルートの図（SVG・自前）。選んだ範囲のルートだけを描く。
 * 線＝束（同じ元・先・道のルート。太さと札で本数）、色＝道、赤い「!」と点線＝守りの無いルート、箱＝ノード（高さ＝出入りの多さ）。
 * 押す・乗せると、つながる線と箱だけ濃くなり、流れの向きに点が動く（動きを減らす設定では出さない）。 */
import { useEffect, useMemo, useRef, useState } from "react";
import {
  bundleKey, bundleRoutes, channelColor, COMPACT, layoutGraph, lockIndex, MINI, WIDE, wrapLabel,
  type Bundle, type RmRoute, type RouteMapData, type Selection,
} from "./model";

/** 要素の幅を測る（図は実寸で描く。拡大縮小で字が小さくならないように）。 */
export function useWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setWidth(Math.floor(el.clientWidth));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

/** 鍵の印（SVG の中で使う。中心が原点、大きさ約 9px）。 */
export function LockGlyph({ className = "" }: { className?: string }) {
  return (
    <g className={className} aria-hidden>
      <path d="M-2.2,-0.6 v-1.5 a2.2,2.2 0 0 1 4.4,0 v1.5" fill="none" strokeWidth={1.4} stroke="currentColor" />
      <rect x={-3.6} y={-0.8} width={7.2} height={5.4} rx={1.3} fill="currentColor" />
    </g>
  );
}

/** カードに載せる小さな図（名前なし・押せない）。分野の形をひと目で見せる。 */
export function MiniDiagram({ routes, className = "" }: { routes: RmRoute[]; className?: string }) {
  const layout = useMemo(() => layoutGraph(bundleRoutes(routes), { ...MINI, width: 10 }), [routes]);
  return (
    <svg viewBox={`0 0 ${layout.width} ${layout.height}`} aria-hidden preserveAspectRatio="none" className={className}>
      <g fill="none" strokeLinecap="round">
        {layout.edges.map((e) => (
          <path key={e.bundle.key} d={e.d} vectorEffect="non-scaling-stroke" strokeWidth={e.bundle.unguarded ? 2 : 1.4} style={{ stroke: e.bundle.unguarded ? "var(--rm-alert)" : channelColor(e.bundle.channel) }} opacity={0.85} />
        ))}
      </g>
      {layout.nodes.map((n) => <rect key={n.id} x={n.x + 4} y={n.y} width={n.w - 8} height={n.h} rx={1.5} className="fill-zinc-400 dark:fill-zinc-500" />)}
    </svg>
  );
}

export function RouteDiagram({ data, routes, selection, onSelect, focus, testId, lockMarks = true }: {
  data: RouteMapData; routes: RmRoute[]; selection: Selection; onSelect: (s: Selection) => void;
  /** この図の中心にしたノード（色を変える） */
  focus?: string; testId?: string;
  /** 線・箱ごとの鍵の印を出すか。鍵の図は要約の関所 5 つで示すので false（断る棒・ローカルへの道は残す） */
  lockMarks?: boolean;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<Selection>(null);
  const compact = width > 0 && width < 520;
  const names = useMemo(() => new Map(data.nodes.map((n) => [n.id, n.label])), [data]);
  const bundles = useMemo(() => bundleRoutes(routes, lockIndex(data)), [routes, data]);
  const layout = useMemo(() => (width ? layoutGraph(bundles, { ...(compact ? COMPACT : WIDE), width }) : null), [bundles, width, compact]);

  // 濃くする範囲: 選んだもの（無ければ乗せているもの）とつながる線・箱
  const lit = selection ?? hover;
  const { litBundles, litNodes } = useMemo(() => {
    const lb = new Set<string>(), ln = new Set<string>();
    const take = (b: Bundle) => { lb.add(b.key); ln.add(b.src); ln.add(b.dst); };
    if (lit?.kind === "node") { ln.add(lit.id); bundles.filter((b) => b.src === lit.id || b.dst === lit.id).forEach(take); }
    else if (lit?.kind === "bundle") bundles.filter((b) => b.key === lit.key).forEach(take);
    else if (lit?.kind === "route") { const r = routes.find((x) => x.id === lit.id); if (r) bundles.filter((b) => b.key === bundleKey(r)).forEach(take); }
    return { litBundles: lb, litNodes: ln };
  }, [lit, bundles, routes]);
  const dim = litNodes.size > 0;
  const mouse = (e: React.PointerEvent) => e.pointerType === "mouse";
  const pick = (b: Bundle): Selection => (b.routes.length === 1 ? { kind: "route", id: b.routes[0].id } : { kind: "bundle", key: b.key });
  const font = compact ? 10.5 : 12;

  return (
    <div ref={ref} className="min-h-24 w-full overflow-x-auto overscroll-x-contain">
      {layout && layout.width > width + 1 && <p data-testid="route-diagram-scroll" className="sticky left-0 mb-1 px-1 text-[11px] text-zinc-500">層が多い図です。横へ送ると続きがあります →</p>}
      {layout && (
        <svg width={layout.width} height={layout.height} role="group" aria-label="ルートの図" data-testid={testId} data-layers={layout.layers}
          className="rm-fade block select-none" onClick={() => onSelect(null)}>
          <g fill="none" strokeLinecap="round">
            {layout.edges.map((e) => {
              const on = litBundles.has(e.bundle.key);
              const color = channelColor(e.bundle.channel);
              const allOpen = e.bundle.unguarded === e.bundle.routes.length;
              return (
                <g key={e.bundle.key} opacity={dim ? (on ? 1 : 0.12) : 0.8} className="transition-opacity duration-200">
                  <path d={e.d} strokeWidth={e.width + (on ? 1.2 : 0)} strokeDasharray={allOpen ? "6 4" : undefined} style={{ stroke: color }} />
                  {on && <path d={e.d} strokeWidth={Math.max(1.4, e.width * 0.45)} className={`rm-flow stroke-white dark:stroke-zinc-950 ${e.reverse ? "rm-flow-rev" : ""}`} />}
                  <path d={`M${e.arrow.x},${e.arrow.y} l${-7 * e.arrow.dir},${-4.2 - e.width / 2} v${8.4 + e.width} z`} style={{ fill: color }} stroke="none" />
                  {/* 鍵をかけた会話・守るデータがここで断られる道（外へ出る道）: 先の箱の手前に関所の棒 */}
                  {e.bundle.stop > 0 && <path data-lock-stop d={`M${e.arrow.x - 11 * e.arrow.dir},${e.arrow.y - 7} v14`} strokeWidth={3.2} className="stroke-zinc-900 dark:stroke-zinc-50" />}
                </g>
              );
            })}
          </g>
          {/* 押せる範囲（線より太い透明の帯）。箱より下・線より上 */}
          <g fill="none">
            {layout.edges.map((e) => (
              <path key={e.bundle.key} d={e.d} strokeWidth={compact ? 14 : 11} stroke="transparent" pointerEvents="stroke" className="cursor-pointer"
                data-bundle={e.bundle.key} data-count={e.bundle.routes.length}
                onPointerEnter={(ev) => mouse(ev) && setHover({ kind: "bundle", key: e.bundle.key })} onPointerLeave={() => setHover(null)}
                onClick={(ev) => { ev.stopPropagation(); onSelect(pick(e.bundle)); }}>
                <title>{e.bundle.routes.length === 1 ? `${e.bundle.routes[0].id}: ${e.bundle.routes[0].carries}` : `${e.bundle.routes.length} 本: ${e.bundle.routes.map((r) => r.id).join("・")}`}</title>
              </path>
            ))}
          </g>
          {layout.edges.map((e) => {
            const n = e.bundle.routes.length;
            if (n === 1 && !e.bundle.unguarded && !(lockMarks && e.bundle.lock)) return null;
            const on = litBundles.has(e.bundle.key);
            const locked = lockMarks && e.bundle.lock > 0;
            const text = e.bundle.unguarded ? (n > 1 ? `!${n}` : "!") : String(n);   // 守りなしを含む束は赤い札（内訳は詳細に出す）
            const label = n === 1 && locked ? "" : text;
            const w = Math.max(16, label.length * 6.4 + 9 + (locked ? (label ? 10 : 0) : 0));
            const tx = locked && label ? 5 : 0;
            return (
              <g key={e.bundle.key} pointerEvents="none" opacity={dim && !on ? 0.15 : 1} className="transition-opacity duration-200" transform={`translate(${e.badge.x} ${e.badge.y})`}>
                {e.bundle.unguarded
                  ? <rect x={-w / 2} y={-8} width={w} height={16} rx={8} style={{ fill: "var(--rm-alert)" }} className="cd-calm rm-alert" />
                  : <rect x={-w / 2} y={-8} width={w} height={16} rx={8} strokeWidth={1.5} style={{ stroke: channelColor(e.bundle.channel) }} className="fill-white dark:fill-zinc-900" />}
                {locked && <g data-lock-mark transform={`translate(${label ? -w / 2 + 8 : 0} -0.6)`}><LockGlyph className="text-zinc-800 dark:text-zinc-100" /></g>}
                {label && <text x={tx} y={3.8} textAnchor="middle" fontSize={10.5} fontWeight={700} className={e.bundle.unguarded ? "fill-white" : "fill-zinc-700 dark:fill-zinc-200"}>{label}</text>}
              </g>
            );
          })}
          {layout.nodes.map((n) => {
            const label = names.get(n.id) ?? n.id;
            const lines = wrapLabel(label, (n.w - 12) / font);
            const selected = selection?.kind === "node" && selection.id === n.id;
            const centre = focus === n.id;
            const on = litNodes.has(n.id);
            const box = selected ? "fill-accent-50 stroke-accent-600 dark:fill-accent-950 dark:stroke-accent-400"
              : centre ? "fill-zinc-800 stroke-zinc-800 dark:fill-zinc-100 dark:stroke-zinc-100"
              : "fill-white stroke-zinc-300 dark:fill-zinc-900 dark:stroke-zinc-600";
            const ink = centre && !selected ? "fill-white dark:fill-zinc-900" : "fill-zinc-800 dark:fill-zinc-100";
            return (
              <g key={n.id} transform={`translate(${n.x} ${n.y})`} role="button" tabIndex={0} data-node={n.id} aria-label={`${label}（${n.count} 本）`} aria-pressed={selected}
                opacity={dim && !on ? 0.3 : 1} className="cursor-pointer outline-none transition-opacity duration-200 focus-visible:[&>rect]:stroke-accent-600 focus-visible:[&>rect]:stroke-2"
                onPointerEnter={(ev) => mouse(ev) && setHover({ kind: "node", id: n.id })} onPointerLeave={() => setHover(null)}
                onClick={(ev) => { ev.stopPropagation(); onSelect({ kind: "node", id: n.id }); }}
                onKeyDown={(ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelect({ kind: "node", id: n.id }); } }}>
                <title>{label}</title>
                <rect width={n.w} height={n.h} rx={9} strokeWidth={selected ? 2 : 1.2} className={box} />
                {lines.map((line, i) => (
                  <text key={i} x={n.w / 2} y={n.h / 2 + font * 0.36 + (i - (lines.length - 1) / 2) * (font + 2)} textAnchor="middle" fontSize={font} fontWeight={centre ? 700 : 500} className={ink}>{line}</text>
                ))}
                {lockMarks && n.lock > 0 && (
                  <g data-lock-node transform="translate(4 3)">
                    <circle r={7.5} className={centre && !selected ? "fill-zinc-800 stroke-zinc-500 dark:fill-zinc-100 dark:stroke-zinc-400" : "fill-white stroke-zinc-300 dark:fill-zinc-900 dark:stroke-zinc-600"} strokeWidth={1.2} />
                    <g transform="translate(0 -0.8) scale(0.92)"><LockGlyph className={centre && !selected ? "text-white dark:text-zinc-900" : "text-zinc-700 dark:text-zinc-200"} /></g>
                  </g>
                )}
                {n.unguarded > 0 && <circle cx={n.w - 3} cy={3} r={4.5} style={{ fill: "var(--rm-alert)" }} className="stroke-white dark:stroke-zinc-900" strokeWidth={1.5} />}
              </g>
            );
          })}
          {/* 同じ箱の中で完結する道の輪は、箱の内側に描くので箱の後に重ねる（押す範囲・札は上の共通の分にある） */}
          <g fill="none" strokeLinecap="round" pointerEvents="none">
            {layout.edges.filter((e) => e.loop).map((e) => {
              const on = litBundles.has(e.bundle.key);
              return (
                <g key={`loop-${e.bundle.key}`} data-loop={e.bundle.key} opacity={dim && !on ? 0.15 : 1}>
                  <path d={e.d} strokeWidth={e.width + (on ? 1.2 : 0)} style={{ stroke: channelColor(e.bundle.channel) }} />
                  <path d={`M${e.arrow.x},${e.arrow.y} l${-7 * e.arrow.dir},${-4.2 - e.width / 2} v${8.4 + e.width} z`} style={{ fill: channelColor(e.bundle.channel) }} stroke="none" />
                </g>
              );
            })}
          </g>
        </svg>
      )}
    </div>
  );
}
