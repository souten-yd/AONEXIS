/** News の中の知識の地図。Noesis の地図 API（GET /things/map/overview → /news/noesis/map）の点・線を**そのまま全部**、Noesis の画面と同じ見た目で描く。
 *
 *  - **点の数・位置・大きさ・色は Noesis と同じ**: 位置は Noesis が夜に計算して保存した座標（銀河＝x・y／恒星系＝mx・my／天の川＝銀河の座標を帯へ写す）、
 *    半径は関係の数の段（degreeTiers・上位 20 は約 5 倍で強い光・名前を常に出す／残りは 20 段階の半径と明るさ。夜の座標が無い点は空きへ置く）、色はまとまりごとの Nebula のパレット（星座は種類ごと）、背景・線・光・名前の色も同じ値（mapLayout.ts と下の themeOf）。
 *    丸の画面上の大きさも同じ式（重ならない倍率 m・拡大では √ でゆっくり大きく）。
 *  - **描画は Canvas 2D**（Noesis は sigma.js＝WebGL）。AONEXIS に新しい依存を足さず（外から取得しない・束が増えない）、同じ式で描き直した。
 *    点 1 万は色ごとに 1 本の path にまとめて塗る。線は世界の座標の Path2D を覚え、カメラが動くときは変換だけ変える（Noesis の 12/02 の軽量化と同じ考え）。
 *    点が 4,000 を超える地図は、動かしている間は線と名前を描かない（止まったら描く。Noesis の BIG_N と同じ）。
 *  - 操作: 1 本指で動かす・2 本指（ホイール）で拡大・点を押すと選ぶ（つながる点と線を明るく、線は関係の型の色）。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { REL_COLOR, THING_COLOR, THING_COLOR_DARK, type MapEdge, type MapNode, type MapOverview } from "../../../api/newsNoesis";
import { CLUSTER_DARK, CLUSTER_LIGHT, NO_CLUSTER, fallbackImportance, layoutMilkyway, layoutOverview, placeNear, radiusOf, scatterOutside, separateCircles, countOverlaps, makeFreeSpace, sizeCap, degreeTiers, tierDim, tierRadius, RADIUS_MAX, TOP_GLOW, type Pos } from "./mapLayout";

export type MapPreset = "銀河" | "星座" | "恒星系" | "天の川";
interface Cfg { nodeScale: number; edgeAlpha: number; labels: number; color: "cluster" | "kind"; glow: boolean; layout: "galaxy" | "meteor" | "milkyway" }
/** Noesis の KnowledgeMap.tsx の BUILTIN と同じ値。 */
const GALAXY: Cfg = { nodeScale: 1, edgeAlpha: 0.22, labels: 0.5, color: "cluster", glow: true, layout: "galaxy" };
export const PRESETS: Record<MapPreset, Cfg> = {
  "銀河": GALAXY, "星座": { nodeScale: 1.15, edgeAlpha: 0.35, labels: 0.85, color: "kind", glow: false, layout: "galaxy" },
  "恒星系": { ...GALAXY, layout: "meteor" }, "天の川": { ...GALAXY, edgeAlpha: 0.04, layout: "milkyway" },
};
export const PRESET_NOTE: Record<MapPreset, string> = { "銀河": "大事なものが中心に。まとまりごとの色", "星座": "線の色で関係の種類を読む", "恒星系": "つながりの多いものが中心、周りに集まる", "天の川": "帯のように広く散らばる" };
const BIG_N = 4000, MAX_RATIO = 1.5, MIN_RATIO = 0.02, BIG_LABELS = 16, SELECT_COLOR = "#f59e0b", MOVE_IDLE_MS = 140, EDGE_DRAW_MAX = 60000;
const themeOf = (dark: boolean) => (dark
  ? { label: "#aeb4d6", dimNode: "#1a1c3a", dimEdge: 0.04, bg: "#0b0b1e", edge: "150,165,215", dark }
  : { label: "#4a5070", dimNode: "#e1e3ee", dimEdge: 0.06, bg: "#f3f4f8", edge: "90,100,135", dark });
const mix = (fg: string, a: number, bg: string) => {
  const f = [1, 3, 5].map((i) => parseInt(fg.slice(i, i + 2), 16)), b = [1, 3, 5].map((i) => parseInt(bg.slice(i, i + 2), 16));
  return `#${f.map((v, i) => Math.round(b[i] + (v - b[i]) * a).toString(16).padStart(2, "0")).join("")}`;
};
const tierCache = new Map<string, string>();
/** 段の明るさ（20 段階）。色×段×背景ごとに 1 度だけ混ぜる。 */
const tierColor = (hex: string, tier: number, bg: string) => { const key = `${hex}|${tier}|${bg}`; let v = tierCache.get(key); if (!v) { v = mix(hex, tierDim(tier, -1), bg); tierCache.set(key, v); } return v; };
const rgba = (hex: string, a: number) => { const v = parseInt(hex.slice(1), 16); return `rgba(${(v >> 16) & 255},${(v >> 8) & 255},${v & 255},${a})`; };

export interface MapPick { id: number; name: string; type: string; article_count: number; degree: number; neighbors: { id: number; name: string; rel: string }[] }
interface World {
  n: number; shown: number; ids: Int32Array; x: Float32Array; y: Float32Array; r: Float32Array; imp: Float32Array; tier: Int8Array; top: Int16Array; topIdx: Int32Array; core: Float32Array; iso: Uint8Array; cc: Int32Array; nodes: MapNode[];
  index: Map<number, number>; es: Int32Array; et: Int32Array; edges: MapEdge[]; adj: Map<number, number[]>; byImp: Int32Array; forced: Set<number>; glow: Int32Array; link: number;
  bbox: { x0: number; y0: number; x1: number; y1: number }; rank: Map<number, number>;
}

/** 応答 → 描く世界（位置・半径・色の番号）。Noesis の buildWorld・draw と同じ手順。 */
function buildWorld(o: MapOverview, cfg: Cfg): World {
  const meteor = cfg.layout === "meteor";
  const X = (n: MapNode) => (meteor ? n.mx : n.x), Y = (n: MapNode) => (meteor ? n.my : n.y), I = (n: MapNode) => (meteor ? n.mimportance : n.importance);
  const ns = o.nodes, iso = o.isolated ?? [], all = new Map<number, Pos>();
  const adjN = new Map<number, number[]>();
  for (const e of o.edges) { (adjN.get(e.source) ?? adjN.set(e.source, []).get(e.source)!).push(e.target); (adjN.get(e.target) ?? adjN.set(e.target, []).get(e.target)!).push(e.source); }
  const saved = ns.filter((n) => typeof X(n) === "number" && typeof Y(n) === "number");
  let reach = 200;
  if (saved.length > 0) {
    for (const n of saved) all.set(n.id, { x: X(n)!, y: Y(n)! });
    const tt0 = degreeTiers(ns.map((n) => n.degree), ns.map((n) => n.id)), rOf = (i: number) => (tt0.top[i] >= 0 ? RADIUS_MAX : tierRadius(tt0.tier[i], -1));
    const place = makeFreeSpace(ns.flatMap((n, i) => (all.has(n.id) ? [{ ...all.get(n.id)!, r: rOf(i) }] : [])));
    ns.map((_n, i) => i).filter((i) => !all.has(ns[i].id)).sort((a, b) => ns[b].degree - ns[a].degree || ns[a].id - ns[b].id)
      .forEach((i) => { const n = ns[i]; all.set(n.id, place(placeNear(n.id, adjN.get(n.id) ?? [], all), rOf(i))); });      // 夜のあとに増えた点は、つながる点の近くの空いた場所へ（Noesis と同じ）
    for (const p of all.values()) reach = Math.max(reach, Math.hypot(p.x, p.y));
  } else {
    const lay = layoutOverview(ns.map((n) => ({ id: n.id, community: n.community, degree: n.degree })));
    for (const [id, p] of lay.pos) all.set(id, p);
    for (const c of lay.centers.values()) reach = Math.max(reach, Math.hypot(c.x, c.y) + c.r);
  }
  let maxDeg = 0;
  for (const n of ns) if (n.degree > maxDeg) maxDeg = n.degree;
  const imps = ns.map((n) => { const v = I(n); return typeof v === "number" ? v : fallbackImportance(n.degree, maxDeg); });
  const cap = sizeCap(imps);
  const coreOf = new Map<number, number>();
  let link = 0;
  if (cfg.layout === "milkyway") {
    const band = layoutMilkyway(ns.map((n, i) => ({ id: n.id, x: all.get(n.id)!.x, y: all.get(n.id)!.y, r: radiusOf(imps[i], cap), importance: imps[i] })));
    reach = 200;
    for (const [id, p] of band.pos) { all.set(id, p); reach = Math.max(reach, Math.hypot(p.x, p.y)); }
    for (const [id, c] of band.core) coreOf.set(id, c);
    link = band.scale * 0.9;
  }
  for (const [id, p] of scatterOutside(iso.map((n) => n.id), reach)) all.set(id, p);
  const nodes = [...ns, ...iso], n = nodes.length, shown = ns.length;
  const w: World = { n, shown, ids: new Int32Array(n), x: new Float32Array(n), y: new Float32Array(n), r: new Float32Array(n), imp: new Float32Array(n), tier: new Int8Array(n), top: new Int16Array(n).fill(-1), topIdx: new Int32Array(0), core: new Float32Array(n), iso: new Uint8Array(n), cc: new Int32Array(n),
    nodes, index: new Map(), es: new Int32Array(0), et: new Int32Array(0), edges: [], adj: new Map(), byImp: new Int32Array(0), forced: new Set(), glow: new Int32Array(0), link, bbox: { x0: -100, y0: -100, x1: 100, y1: 100 },
    rank: new Map([...(o.communities ?? [])].sort((a, b) => b.size - a.size).map((c, i) => [c.id, i])) };
  nodes.forEach((nd, i) => {
    const p = all.get(nd.id) ?? { x: 0, y: 0 }, isIso = i >= shown, imp = isIso ? 0 : imps[i];
    w.ids[i] = nd.id; w.x[i] = p.x; w.y[i] = p.y; w.imp[i] = imp; w.r[i] = radiusOf(imp, cap); w.core[i] = coreOf.get(nd.id) ?? 1; w.iso[i] = isIso ? 1 : 0; w.cc[i] = nd.community || 0;
    w.index.set(nd.id, i);
  });
  // 関係の数の段と主役（上位 20）: 半径は段の式（Noesis と同じ）。孤立した点は段なし（重要度 0 の半径）
  const tt = degreeTiers(ns.map((n) => n.degree), ns.map((n) => n.id));
  for (let i = 0; i < shown; i += 1) { w.tier[i] = tt.tier[i]; w.top[i] = tt.top[i]; w.r[i] = tierRadius(tt.tier[i], tt.top[i]); }
  w.topIdx = Int32Array.from(Array.from({ length: shown }, (_, i) => i).filter((i) => w.top[i] >= 0).sort((a, b) => w.top[a] - w.top[b]));
  {      // 丸が重ならないことの保証（Noesis の separateGraph と同じ）。夜の座標が無い点（つながる点の近くへ置いた点）が原点や互いに重なって輪に詰まるのを離す。主役はふつうの半径で全体を整え、主役どうしだけ下で離す
    const discs = Array.from({ length: shown }, (_, i) => ({ x: w.x[i], y: w.y[i], r: w.top[i] >= 0 ? RADIUS_MAX : w.r[i] }));
    if (countOverlaps(discs, 0) > 0) separateCircles(discs);      // 夜の配置は保証済み・足した点は空きへ置いたので、残りがあるときだけ
    for (let i = 0; i < shown; i += 1) { w.x[i] = discs[i].x; w.y[i] = discs[i].y; }
    if (w.topIdx.length > 1) {
      const big = Array.from(w.topIdx, (i) => ({ x: w.x[i], y: w.y[i], r: w.r[i] * 0.5 }));
      separateCircles(big, 0, 40, 0);
      w.topIdx.forEach((i, j) => { w.x[i] = big[j].x; w.y[i] = big[j].y; });
    }
  }
  const edges = o.edges.filter((e) => w.index.has(e.source) && w.index.has(e.target));
  w.edges = edges; w.es = new Int32Array(edges.length); w.et = new Int32Array(edges.length);
  edges.forEach((e, k) => {
    const s = w.index.get(e.source)!, t = w.index.get(e.target)!;
    w.es[k] = s; w.et[k] = t;
    (w.adj.get(s) ?? w.adj.set(s, []).get(s)!).push(k); (w.adj.get(t) ?? w.adj.set(t, []).get(t)!).push(k);
  });
  for (let i = 0; i < shown; i += 1) {      // まとまりに入らなかった点は、つながる点のまとまりの色（Noesis と同じ決め方）
    if (w.cc[i]) continue;
    let best = -w.ids[i], bd = nodes[i].degree;
    for (const k of w.adj.get(i) ?? []) {
      const j = w.es[k] === i ? w.et[k] : w.es[k], nb = nodes[j];
      if (nb.community) { if (best < 0 || nb.degree > bd) { best = nb.community; bd = nb.degree; } } else if (best < 0 && nb.degree > bd) { best = -nb.id; bd = nb.degree; }
    }
    w.cc[i] = best;
  }
  const order = Array.from({ length: shown }, (_, i) => i).sort((a, b) => w.imp[b] - w.imp[a] || w.ids[a] - w.ids[b]);
  w.byImp = Int32Array.from(order);
  w.forced = new Set([...order.slice(0, Math.round(BIG_LABELS * cfg.labels)), ...w.topIdx]);      // 主役（関係の数の上位 20）の名前はいつも出す
  if (cfg.layout === "milkyway") {
    const g = order.map((i) => [i, w.imp[i] * (0.3 + 0.7 * w.core[i])] as [number, number]).sort((a, b) => b[1] - a[1] || w.ids[a[0]] - w.ids[b[0]]);
    w.glow = Int32Array.from(g.slice(0, Math.min(220, Math.ceil(shown * 0.05))).filter(([, v]) => v > 0).map(([i]) => i));
  } else w.glow = Int32Array.from(order.slice(0, Math.min(100, Math.ceil(shown * 0.1))).filter((i) => w.imp[i] > 0));
  // 最初に見える範囲: 中心から 97% の点が入る範囲（遠くの少数の点で全体が小さくならない）
  const rs = Array.from({ length: shown }, (_, i) => Math.hypot(w.x[i], w.y[i])).sort((a, b) => a - b), lim = rs.length > 30 ? rs[Math.floor(rs.length * 0.97)] : Infinity;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (let i = 0; i < shown; i += 1) { if (Math.hypot(w.x[i], w.y[i]) > lim) continue; x0 = Math.min(x0, w.x[i]); x1 = Math.max(x1, w.x[i]); y0 = Math.min(y0, w.y[i]); y1 = Math.max(y1, w.y[i]); }
  if (Number.isFinite(x0)) w.bbox = { x0: x0 - 20, y0: y0 - 20, x1: x1 + 20, y1: y1 + 20 };
  return w;
}

function useDark(): boolean {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  useEffect(() => {
    const ob = new MutationObserver(() => setDark(document.documentElement.classList.contains("dark")));
    ob.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => ob.disconnect();
  }, []);
  return dark;
}

export interface MapStat { nodes: number; edges: number; isolated: number; drawn: number; labels: number; ms: number; ratio: number; preset: MapPreset; selected: number | null; hits: number }

export default function MapCanvas({ data, preset, showIsolated = false, query = "", focusId = null, onPick, onStat }: {
  data: MapOverview; preset: MapPreset; showIsolated?: boolean; query?: string; focusId?: number | null; onPick: (pick: MapPick | null) => void; onStat?: (s: MapStat) => void;
}) {
  const dark = useDark();
  const box = useRef<HTMLDivElement>(null), canvas = useRef<HTMLCanvasElement>(null);
  const cfg = PRESETS[preset];
  const world = useMemo(() => buildWorld(data, cfg), [data, cfg]);
  const cam = useRef({ cx: 0, cy: 0, ratio: 1 });      // 見ている中心（世界の座標）と倍率（1＝全体・小さいほど拡大。Noesis の camera.ratio と同じ向き）
  const view = useRef({ w: 0, h: 0, k0: 1, m: 0.6 });
  const sel = useRef<number | null>(null);
  const hits = useRef<Set<number> | null>(null);
  const moving = useRef(false), moveTimer = useRef(0), raf = useRef(0), edgePath = useRef<Path2D | null>(null), stat = useRef<MapStat | null>(null);
  const live = useRef({ world, cfg, dark, showIsolated, preset, onPick, onStat });
  live.current = { world, cfg, dark, showIsolated, preset, onPick, onStat };

  const schedule = () => { if (!raf.current) raf.current = requestAnimationFrame(() => { raf.current = 0; draw(); }); };
  const fit = () => {
    const host = box.current;
    if (!host) return;
    const { world: w, cfg: c } = live.current, b = w.bbox, vw = host.clientWidth, vh = host.clientHeight;
    const base = Math.max(1e-4, Math.min((vw - 24) / (b.x1 - b.x0), (vh - 24) / (b.y1 - b.y0)));
    view.current = { w: vw, h: vh, k0: base * Math.max(1, c.nodeScale), m: Math.min(1.1, Math.max(0.05, base / Math.sqrt(MAX_RATIO))) };      // 丸が重ならない最大の倍率（Noesis の autoFit と同じ式）
    cam.current = { cx: (b.x0 + b.x1) / 2, cy: (b.y0 + b.y1) / 2, ratio: 1 };
  };
  const colorOf = (i: number): string => {
    const { world: w, cfg: c, dark: d } = live.current;
    if (w.iso[i]) return d ? NO_CLUSTER.dark : NO_CLUSTER.light;
    if (c.color === "kind") return (d ? THING_COLOR_DARK : THING_COLOR)[w.nodes[i].type] ?? (d ? THING_COLOR_DARK.other : THING_COLOR.other);
    const cc = w.cc[i];
    if (!cc) return d ? NO_CLUSTER.dark : NO_CLUSTER.light;
    const pal = d ? CLUSTER_DARK : CLUSTER_LIGHT;
    return pal[(w.rank.get(cc) ?? Math.abs(cc) * 5) % pal.length];
  };

  function draw() {
    const cv = canvas.current, host = box.current;
    if (!cv || !host) return;
    const t0 = performance.now();
    const { world: w, cfg: c, dark: d, showIsolated: showIso } = live.current, th = themeOf(d);
    const dpr = Math.min(2, window.devicePixelRatio || 1), vw = host.clientWidth, vh = host.clientHeight;
    if (vw !== view.current.w || vh !== view.current.h) { const keep = cam.current; fit(); if (stat.current) cam.current = keep; }
    if (cv.width !== Math.round(vw * dpr) || cv.height !== Math.round(vh * dpr)) { cv.width = Math.round(vw * dpr); cv.height = Math.round(vh * dpr); }
    const ctx = cv.getContext("2d");
    if (!ctx) return;
    const { k0, m } = view.current, { cx, cy, ratio } = cam.current, k = k0 / ratio, ox = vw / 2 - cx * k, oy = vh / 2 - cy * k, grow = (m * c.nodeScale) / Math.sqrt(ratio);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = th.bg;
    ctx.fillRect(0, 0, vw, vh);
    const heavy = w.shown > BIG_N, still = !(heavy && moving.current), focus = sel.current, hit = hits.current;
    const near = new Set<number>();
    if (focus !== null) { near.add(focus); for (const e of w.adj.get(focus) ?? []) near.add(w.es[e] === focus ? w.et[e] : w.es[e]); }
    // 線: 1 色の灰青・半透明・細い（画面で 0.8px）。世界の座標の Path2D を覚え、カメラが動くときは変換だけ変える
    let drawnEdges = 0;
    if (still) {
      if (!edgePath.current) {
        const p = new Path2D();
        for (let e = 0; e < w.es.length && e < EDGE_DRAW_MAX; e += 1) {
          const s = w.es[e], t = w.et[e];
          if (w.link > 0 && Math.hypot(w.x[s] - w.x[t], w.y[s] - w.y[t]) > w.link) continue;      // 天の川: 近い点どうしの線だけ
          p.moveTo(w.x[s], w.y[s]); p.lineTo(w.x[t], w.y[t]);
        }
        edgePath.current = p;
      }
      ctx.setTransform(dpr * k, 0, 0, dpr * k, dpr * ox, dpr * oy);
      ctx.lineWidth = 0.8 / k;
      ctx.strokeStyle = `rgba(${th.edge},${focus !== null || hit ? th.dimEdge : c.edgeAlpha})`;
      ctx.stroke(edgePath.current);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      drawnEdges = w.es.length;
      if (focus !== null) for (const e of w.adj.get(focus) ?? []) {      // 選んだ点の線は関係の型の色
        const s = w.es[e], t = w.et[e];
        ctx.strokeStyle = mix(REL_COLOR[w.edges[e].type] ?? REL_COLOR.other, 0.9, th.bg);
        ctx.lineWidth = (0.55 + Math.min(w.edges[e].evidence_count, 12) * 0.04) * 1.8;
        ctx.beginPath(); ctx.moveTo(w.x[s] * k + ox, w.y[s] * k + oy); ctx.lineTo(w.x[t] * k + ox, w.y[t] * k + oy); ctx.stroke();
      }
    }
    // 光: 重要な点のうしろにやわらかい円（ダークは加算）
    if (c.glow) {
      ctx.globalCompositeOperation = d ? "lighter" : "source-over";
      for (let g = 0; g < w.glow.length; g += 1) {
        const i = w.glow[g];
        if (focus !== null && !near.has(i)) continue;
        const px = w.x[i] * k + ox, py = w.y[i] * k + oy;
        if (px < -60 || py < -60 || px > vw + 60 || py > vh + 60) continue;
        const r = w.r[i] * grow * 3.2 + 5, col = colorOf(i), gr = ctx.createRadialGradient(px, py, 0, px, py, r);
        gr.addColorStop(0, rgba(col, d ? 0.26 : 0.2)); gr.addColorStop(1, rgba(col, 0));
        ctx.fillStyle = gr;
        ctx.fillRect(px - r, py - r, 2 * r, 2 * r);
      }
      ctx.globalCompositeOperation = "source-over";
    }
    // 主役の強い光（プリセットの「光らせる」に関わらず）
    ctx.globalCompositeOperation = d ? "lighter" : "source-over";
    for (let g = 0; g < w.topIdx.length; g += 1) {
      const i = w.topIdx[g];
      if (focus !== null && !near.has(i)) continue;
      const px = w.x[i] * k + ox, py = w.y[i] * k + oy, r = w.r[i] * grow * TOP_GLOW.radius + 8;
      if (px < -r || py < -r || px > vw + r || py > vh + r) continue;
      const col = colorOf(i), gr = ctx.createRadialGradient(px, py, 0, px, py, r), al = d ? TOP_GLOW.alpha : TOP_GLOW.alphaLight;
      gr.addColorStop(0, rgba(col, al)); gr.addColorStop(0.3, rgba(col, al * 0.45)); gr.addColorStop(1, rgba(col, 0));
      ctx.fillStyle = gr;
      ctx.fillRect(px - r, py - r, 2 * r, 2 * r);
    }
    ctx.globalCompositeOperation = "source-over";
    // 主役の丸は、ほかの点の後ろ（大きな丸が他を覆わない）。選んだ・一致した点は下の top で前に出す
    for (let g = 0; g < w.topIdx.length; g += 1) {
      const i = w.topIdx[g];
      if ((focus !== null && !near.has(i)) || (hit && focus === null && !hit.has(i)) || i === focus || (hit && hit.has(i))) continue;
      const px = w.x[i] * k + ox, py = w.y[i] * k + oy, r = w.r[i] * grow;
      if (px < -r || py < -r || px > vw + r || py > vh + r) continue;
      ctx.fillStyle = colorOf(i);
      ctx.beginPath(); ctx.arc(px, py, r, 0, 6.2832); ctx.fill();
    }
    // 点: 色ごとに 1 本の path にまとめて塗る
    const buckets = new Map<string, Path2D>(), top: number[] = [];
    let drawn = 0;
    const milky = c.layout === "milkyway";
    for (let i = 0; i < w.n; i += 1) {
      if (w.iso[i] && !showIso) continue;
      const px = w.x[i] * k + ox, py = w.y[i] * k + oy;
      let r = w.r[i] * grow;
      if (px < -r || py < -r || px > vw + r || py > vh + r) continue;
      drawn += 1;
      let col: string;
      if ((focus !== null && !near.has(i)) || (hit && focus === null && !hit.has(i))) col = th.dimNode;
      else if (i === focus || (hit && hit.has(i))) { top.push(i); continue; }
      else if (w.top[i] >= 0) continue;      // 主役は上で描いた
      else { col = colorOf(i); if (milky && w.core[i] < 1) col = mix(col, Math.round((0.42 + 0.58 * w.core[i]) * 8) / 8, th.bg); if (!w.iso[i]) col = tierColor(col, w.tier[i], th.bg); }
      let p = buckets.get(col);
      if (!p) { p = new Path2D(); buckets.set(col, p); }
      if (r < 1.2) { r = Math.max(0.6, r); p.rect(px - r, py - r, 2 * r, 2 * r); } else { p.moveTo(px + r, py); p.arc(px, py, r, 0, 6.2832); }
    }
    const dim = buckets.get(th.dimNode);
    if (dim) { ctx.fillStyle = th.dimNode; ctx.fill(dim); }
    for (const [col, p] of buckets) if (col !== th.dimNode) { ctx.fillStyle = col; ctx.fill(p); }
    for (const i of top) {
      const px = w.x[i] * k + ox, py = w.y[i] * k + oy, r = w.r[i] * grow * 1.5 + (i === focus ? 1 : 0);
      ctx.fillStyle = i === focus ? SELECT_COLOR : colorOf(i);
      ctx.beginPath(); ctx.arc(px, py, r, 0, 6.2832); ctx.fill();
    }
    // 名前: 重要度の大きい点はいつも、ほかは大きな点から順に、重ならないよう格子で間引く（拡大するほど細かく）
    let labels = 0;
    if (still) {
      const lb = c.labels, threshold = 9 - 7 * lb + (heavy ? 3 : 0), cell = 120 / Math.sqrt((0.4 + 0.6 * lb) * (heavy ? 0.5 : 1)), used = new Set<number>();
      ctx.font = "11px system-ui, sans-serif";
      ctx.fillStyle = th.label;
      ctx.textBaseline = "middle";
      const put = (i: number, force: boolean) => {
        const px = w.x[i] * k + ox, py = w.y[i] * k + oy;
        if (px < 0 || py < 0 || px > vw || py > vh) return;
        const r = w.r[i] * grow, key = Math.floor(px / cell) * 4096 + Math.floor(py / (cell / 4));
        if (!force && (r < threshold || used.has(key))) return;
        used.add(key);
        ctx.fillText(w.nodes[i].name, px + r + 3, py);
        labels += 1;
      };
      if (focus !== null) {
        const nb = [...near].filter((i) => i !== focus).sort((a, b) => w.imp[b] - w.imp[a]).slice(0, 3);
        for (const i of [focus, ...nb]) put(i, true);
      } else if (hit) { let nlab = 0; for (const i of w.byImp) { if (hit.has(i)) { put(i, true); nlab += 1; if (nlab >= 12) break; } } }
      else {
        for (const i of w.forced) put(i, true);
        const scan = Math.min(w.byImp.length, 1500);
        for (let q = 0; q < scan; q += 1) { const i = w.byImp[q]; if (!w.forced.has(i)) put(i, false); }
      }
    }
    const s: MapStat = { nodes: w.shown, edges: w.es.length, isolated: w.n - w.shown, drawn, labels, ms: Math.round((performance.now() - t0) * 10) / 10, ratio, preset: live.current.preset, selected: focus === null ? null : w.ids[focus], hits: hit?.size ?? 0 };
    stat.current = s;
    host.dataset.ready = "true"; host.dataset.nodes = String(w.shown); host.dataset.edges = String(drawnEdges); host.dataset.labels = String(labels);
    live.current.onStat?.(s);
  }

  const pickAt = (px: number, py: number): number | null => {
    const { world: w, showIsolated: showIso, cfg: c } = live.current, { k0, m } = view.current, { cx, cy, ratio } = cam.current, k = k0 / ratio, ox = view.current.w / 2 - cx * k, oy = view.current.h / 2 - cy * k;
    let best: number | null = null, bd = Infinity;
    for (let i = 0; i < w.n; i += 1) {
      if (w.iso[i] && !showIso) continue;
      const dx = w.x[i] * k + ox - px, dy = w.y[i] * k + oy - py, dist = Math.hypot(dx, dy), reach = Math.max(14, (w.r[i] * m * c.nodeScale) / Math.sqrt(ratio) + 6);
      if (dist <= reach && dist < bd) { bd = dist; best = i; }
    }
    return best;
  };
  const select = (i: number | null, center = false) => {
    const { world: w } = live.current;
    sel.current = i;
    if (i === null) live.current.onPick(null);
    else {
      const nd = w.nodes[i];
      const nb = (w.adj.get(i) ?? []).map((e) => { const j = w.es[e] === i ? w.et[e] : w.es[e]; return { id: w.ids[j], name: w.nodes[j].name, rel: w.edges[e].type, imp: w.imp[j] }; })
        .sort((a, b) => b.imp - a.imp).slice(0, 8).map(({ id, name, rel }) => ({ id, name, rel }));
      live.current.onPick({ id: nd.id, name: nd.name, type: nd.type, article_count: nd.article_count, degree: nd.degree, neighbors: nb });
      if (center) cam.current = { cx: w.x[i], cy: w.y[i], ratio: Math.min(cam.current.ratio, 0.35) };
    }
    schedule();
  };
  const zoomAt = (px: number, py: number, factor: number) => {
    const { k0 } = view.current, c = cam.current, k = k0 / c.ratio, wx = c.cx + (px - view.current.w / 2) / k, wy = c.cy + (py - view.current.h / 2) / k;
    const ratio = Math.min(MAX_RATIO, Math.max(MIN_RATIO, c.ratio * factor)), k2 = k0 / ratio;
    cam.current = { cx: wx - (px - view.current.w / 2) / k2, cy: wy - (py - view.current.h / 2) / k2, ratio };
    touch();
  };
  const touch = () => {
    moving.current = true;
    window.clearTimeout(moveTimer.current);
    moveTimer.current = window.setTimeout(() => { moving.current = false; schedule(); }, MOVE_IDLE_MS);
    schedule();
  };

  // 世界が変わった（データ・見え方）: 線の束を捨て、全体へ合わせて描く
  useEffect(() => {
    edgePath.current = null; sel.current = null; stat.current = null;
    live.current.onPick(null);
    fit();
    schedule();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [world]);
  useEffect(() => { schedule(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [dark, showIsolated]);
  // 地図で探す: 名前の一致を強調し（ほかは薄く）、一致が入る範囲へ寄る
  useEffect(() => {
    const q = query.trim().toLowerCase(), w = world;
    if (!q) { hits.current = null; schedule(); return; }
    const found = new Set<number>();
    for (let i = 0; i < w.shown; i += 1) if (w.nodes[i].name.toLowerCase().includes(q)) found.add(i);
    hits.current = found;
    if (found.size > 0) {
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const i of found) { x0 = Math.min(x0, w.x[i]); x1 = Math.max(x1, w.x[i]); y0 = Math.min(y0, w.y[i]); y1 = Math.max(y1, w.y[i]); }
      const { k0, w: vw, h: vh } = view.current, need = Math.max((x1 - x0 + 80) / Math.max(1, vw / k0), (y1 - y0 + 80) / Math.max(1, vh / k0));
      cam.current = { cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, ratio: Math.min(1, Math.max(0.08, need)) };
    }
    sel.current = null;
    schedule();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, world]);
  useEffect(() => {
    if (focusId === null) return;
    const i = world.index.get(focusId);
    if (i !== undefined) select(i, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusId, world]);

  // 指・マウス・ホイール（1 本指で動かす・2 本指で拡大・押すと選ぶ）
  useEffect(() => {
    const host = box.current;
    if (!host) return;
    const pts = new Map<number, { x: number; y: number }>();
    let down: { x: number; y: number; moved: boolean } | null = null, pinch = 0;
    const at = (e: PointerEvent | WheelEvent) => { const r = host.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
    const onDown = (e: PointerEvent) => {
      host.setPointerCapture?.(e.pointerId);
      pts.set(e.pointerId, at(e));
      if (pts.size === 1) down = { ...at(e), moved: false };
      else if (pts.size === 2) { const [a, b] = [...pts.values()]; pinch = Math.hypot(a.x - b.x, a.y - b.y); if (down) down.moved = true; }
    };
    const onMove = (e: PointerEvent) => {
      const p = at(e), prev = pts.get(e.pointerId);
      if (!prev) { if (e.pointerType === "mouse") host.style.cursor = pickAt(p.x, p.y) !== null ? "pointer" : "grab"; return; }
      pts.set(e.pointerId, p);
      if (pts.size === 2) {
        const [a, b] = [...pts.values()], dist = Math.hypot(a.x - b.x, a.y - b.y);
        if (pinch > 0 && dist > 0) zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, pinch / dist);
        pinch = dist;
        return;
      }
      if (!down) return;
      if (!down.moved && Math.hypot(p.x - down.x, p.y - down.y) < 5) return;
      down.moved = true;
      const k = view.current.k0 / cam.current.ratio;
      cam.current = { ...cam.current, cx: cam.current.cx - (p.x - prev.x) / k, cy: cam.current.cy - (p.y - prev.y) / k };
      touch();
    };
    const onUp = (e: PointerEvent) => {
      const p = at(e), had = pts.delete(e.pointerId);
      if (had && pts.size === 0 && down && !down.moved) select(pickAt(p.x, p.y));
      if (pts.size === 0) down = null;
      pinch = 0;
    };
    const onWheel = (e: WheelEvent) => { e.preventDefault(); const p = at(e); zoomAt(p.x, p.y, Math.exp(Math.max(-1, Math.min(1, e.deltaY / 240)))); };
    host.addEventListener("pointerdown", onDown); host.addEventListener("pointermove", onMove); host.addEventListener("pointerup", onUp); host.addEventListener("pointercancel", onUp);
    host.addEventListener("wheel", onWheel, { passive: false });
    const ro = new ResizeObserver(() => schedule());
    ro.observe(host);
    const api = host as unknown as { __map?: unknown };
    api.__map = { stat: () => stat.current, tap: (id: number) => { const i = live.current.world.index.get(id); if (i !== undefined) select(i, true); }, zoom: (f: number) => zoomAt(view.current.w / 2, view.current.h / 2, f),
      fit: () => { fit(); schedule(); }, redraw: () => { draw(); return stat.current; } };
    return () => {
      host.removeEventListener("pointerdown", onDown); host.removeEventListener("pointermove", onMove); host.removeEventListener("pointerup", onUp); host.removeEventListener("pointercancel", onUp);
      host.removeEventListener("wheel", onWheel); ro.disconnect(); cancelAnimationFrame(raf.current); raf.current = 0; window.clearTimeout(moveTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div ref={box} className="nn-map-stage" data-testid="noesis-map" role="img" aria-label={`知識の地図（${preset}）。点 ${world.shown.toLocaleString()}・線 ${world.es.length.toLocaleString()}`}>
      <canvas ref={canvas} />
      <div className="nn-map-zoom" role="group" aria-label="地図の拡大">
        <button type="button" aria-label="拡大" onClick={() => zoomAt(view.current.w / 2, view.current.h / 2, 0.6)}>＋</button>
        <button type="button" aria-label="縮小" onClick={() => zoomAt(view.current.w / 2, view.current.h / 2, 1 / 0.6)}>−</button>
        <button type="button" aria-label="全体を見る" onClick={() => { fit(); select(null); }}>
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" /></svg>
        </button>
      </div>
    </div>
  );
}
