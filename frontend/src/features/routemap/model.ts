/** ルートマップの型と、検索・まとめ・配置の計算（描画から分けて持つ）。データは GET /api/v1/route-map（backend/app/route_map.py が正本）。
 *
 * 図の考え方（2026-11-29 作り直し）: 127 本を 1 枚に描くと読めないので、図はいつも「選んだ範囲」だけを描く。
 * - 同じ元・先・道のルートは 1 本の太い線（束）にまとめ、本数を札で出す。
 * - 配置は層（左＝上流、右＝下流）。層をまたぐ線は途中の層に通り道（dummy）を取り、箱の裏を通さない。
 * - 箱の高さは出入りの線の数に比例させ、線の付け根を縦にずらす（1 点に積み重ねない）。 */

export interface RmNode { id: string; label: string }
export interface RmRoute {
  id: string; src: string; dst: string; channel: string; carries: string; guards: string[]; owner: string[];
  area: string; notes: string; callers: string[]; tools: string[]; kinds: string[];
}
export interface RmLabel { id: string; label: string }
export interface RouteMapData {
  nodes: RmNode[]; routes: RmRoute[]; channels: RmLabel[]; guards: RmLabel[]; areas: RmLabel[];
  unguarded: string[]; shared: { src: string; dst: string; channel: string; routes: string[] }[];
  /** 鍵（会話の秘密の印）が効く所。分類と役割は backend/app/route_map.py（LOCK_GUARDS・LOCK_ROLES・lock_routes）が決める */
  lock?: { guards: RmLabel[]; roles: RmLabel[]; routes: LockRoute[]; gates?: LockGate[] };
  /** 動いている OS（切り替えの既定）と、Mac での形・証拠 */
  os?: string; macos?: MacMap;
  /** Mac の見方のときだけ入る（macView が付ける）。ルートの id → Mac での形 */
  mac?: Record<string, MacLine>;
}
/** 1 本の線の Mac での形（正本は backend/app/route_map_macos.py）。evidence は道具が記録したもの */
export interface MacLine {
  kind: string; how: string; owner: string[]; guard: string; guard_note: string; screen_note: string;
  evidence: { level: string; how: string; date: string; problems: string[]; guards: { ok: boolean; how: string }[] };
}
export interface MacMap { kinds: RmLabel[]; levels: RmLabel[]; guard_states: RmLabel[]; nodes: RmNode[]; only: RmRoute[]; lines: Record<string, MacLine> }
export const macWeak = (l: MacLine) => l.guard !== "same" || l.evidence.guards.some((g) => !g.ok);
export const macBroken = (l: MacLine) => l.evidence.level === "failed" || l.evidence.problems.length > 0;
/** Mac の地図: Mac だけの線を足し、Mac に無い線を図と数から除く（無い線は「Mac には無い」の一覧で見る）。 */
export function macView(data: RouteMapData): RouteMapData {
  const mac = data.macos;
  if (!mac) return data;
  const routes = [...data.routes, ...mac.only].filter((r) => mac.lines[r.id]?.kind !== "absent");
  const ids = new Set(routes.map((r) => r.id));
  const used = new Set(routes.flatMap((r) => [r.src, r.dst]));
  return {
    ...data, routes, mac: mac.lines, nodes: [...data.nodes, ...mac.nodes].filter((n) => used.has(n.id)), unguarded: routes.filter((r) => !r.guards.length).map((r) => r.id),
    shared: data.shared.map((g) => ({ ...g, routes: g.routes.filter((id) => ids.has(id)) })).filter((g) => g.routes.length > 1),
  };
}
/** 鍵の関所（効かせる所）。鍵は会話の 1 つで、効かせるのはこの数か所（backend の route_map.LOCK_GATES が正本） */
export interface LockGate { id: string; label: string; what: string; guards: string[]; owner: string[] }
/** role: stop = 外へ出る道で断る、local = ローカル LLM だけ、keep = 外へ出さない、local_path = ローカル LLM へ続く道（鍵の守りは持たない） */
export interface LockRoute { id: string; role: string; guards: string[] }
const lockCache = new WeakMap<RouteMapData, Map<string, LockRoute>>();
export function lockIndex(data: RouteMapData): Map<string, LockRoute> {
  let map = lockCache.get(data);
  if (!map) { map = new Map((data.lock?.routes ?? []).map((r) => [r.id, r])); lockCache.set(data, map); }
  return map;
}
/** 鍵の守りを持つルートか（local_path は図に添えるだけの道なので含めない）。 */
export const isLocked = (lock: Map<string, LockRoute>, id: string) => (lock.get(id)?.guards.length ?? 0) > 0;

export type Selection = { kind: "node"; id: string } | { kind: "bundle"; key: string } | { kind: "route"; id: string } | null;

/** 守りの印の 1 文字（小さな丸に出す。意味は詳細の文）。 */
export const GUARD_GLYPH: Record<string, string> = {
  confidential: "秘", local_only: "地", approval: "許", audit: "記", auth: "認",
  path_check: "径", no_secrets: "鍵", ssrf_guard: "出", loopback: "内", content_fingerprint: "照",
};

/** 道（channel）の色。値は styles/index.css の --rm-*（ライト/ダークの組）。線・見本・帯で同じ色を使う。 */
export const channelColor = (channel: string): string => `var(--rm-${channel}, var(--rm-other))`;

/** 括弧の前までの短い名前。全文は title と詳細に出す。 */
export function shortLabel(label: string, max = 14): string {
  const head = label.split(/[（(]/)[0].trim() || label;
  return head.length > max ? `${head.slice(0, max - 1)}…` : head;
}

const unit = (ch: string) => (ch.charCodeAt(0) < 0x2000 ? 0.58 : 1);
/** 箱の中の名前を 2 行までに折る（全角 1・半角 0.58 の幅で数える。切れ目は空白・中黒を優先）。 */
export function wrapLabel(label: string, maxUnits: number): string[] {
  const text = label.split(/[（(]/)[0].trim() || label;
  const take = (s: string): number => {
    let w = 0;
    for (let i = 0; i < s.length; i++) { w += unit(s[i]); if (w > maxUnits) return i; }
    return s.length;
  };
  const n = take(text);
  if (n >= text.length) return [text];
  let cut = n;
  for (let i = n; i > n * 0.45; i--) if (" ・/".includes(text[i] ?? "") || text[i - 1] === "・") { cut = i; break; }
  const first = text.slice(0, cut).trim();
  let rest = text.slice(cut).trim();
  const m = take(rest);
  if (m < rest.length) rest = `${rest.slice(0, Math.max(1, m - 1))}…`;
  return [first, rest];
}

/** 検索: 空白区切りの語をすべて含むルート（id・流れるもの・備考・ファイル・ノード名・呼び出し元・道具・通知の種類）。 */
export function searchRoutes(data: RouteMapData, q: string): RmRoute[] {
  const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return data.routes;
  const label = new Map(data.nodes.map((n) => [n.id, n.label]));
  return data.routes.filter((r) => {
    const hay = [r.id, r.carries, r.notes, r.src, r.dst, label.get(r.src), label.get(r.dst), ...r.owner, ...r.callers, ...r.tools, ...r.kinds]
      .join("\n").toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** 束: 同じ元・先・道のルートをまとめた 1 本の線。 */
export interface Bundle {
  key: string; src: string; dst: string; channel: string; routes: RmRoute[]; unguarded: number;
  /** 鍵の守りを持つルートの数と、そのうち「ここで断る」（外へ出る道）の数 */
  lock: number; stop: number;
}
export const bundleKey = (r: Pick<RmRoute, "src" | "dst" | "channel">) => `${r.src}>${r.dst}#${r.channel}`;
export function bundleRoutes(routes: RmRoute[], lock?: Map<string, LockRoute>): Bundle[] {
  const map = new Map<string, Bundle>();
  for (const r of routes) {
    const key = bundleKey(r);
    let b = map.get(key);
    if (!b) { b = { key, src: r.src, dst: r.dst, channel: r.channel, routes: [], unguarded: 0, lock: 0, stop: 0 }; map.set(key, b); }
    b.routes.push(r);
    if (!r.guards.length) b.unguarded += 1;
    if (lock && isLocked(lock, r.id)) { b.lock += 1; if (lock.get(r.id)!.role === "stop") b.stop += 1; }
  }
  return [...map.values()];
}

/** ノードごとの本数（出入りの合計）の多い順。 */
export function degreeRank(routes: RmRoute[]): { id: string; count: number; unguarded: number }[] {
  const map = new Map<string, { id: string; count: number; unguarded: number }>();
  const bump = (id: string, r: RmRoute) => {
    const e = map.get(id) ?? { id, count: 0, unguarded: 0 };
    e.count += 1;
    if (!r.guards.length) e.unguarded += 1;
    map.set(id, e);
  };
  for (const r of routes) { bump(r.src, r); if (r.dst !== r.src) bump(r.dst, r); }
  return [...map.values()].sort((a, b) => b.count - a.count);
}

/** 道ごとの本数（地図の道の順）。0 本の道は除く。 */
export function channelMix(routes: RmRoute[], channels: RmLabel[]): { id: string; label: string; count: number }[] {
  const count = new Map<string, number>();
  for (const r of routes) count.set(r.channel, (count.get(r.channel) ?? 0) + 1);
  return channels.map((c) => ({ ...c, count: count.get(c.id) ?? 0 })).filter((c) => c.count > 0);
}

// ---------------------------------------------------------------- 配置

export interface LayoutOptions {
  /** 使える幅（px）。層が多くて収まらないときは図の幅がこれを超える（呼び出し側で横へ送る）。 */
  width: number;
  boxW: [min: number, max: number];
  minH: number; portGap: number; vGap: number;
  /** 層の間（線の通る幅）: 最小・ほしい幅・最大。箱の幅より先に確保する */
  gapX: [min: number, want: number, max: number]; pad: number;
}
export const WIDE: Omit<LayoutOptions, "width"> = { boxW: [84, 160], minH: 38, portGap: 9, vGap: 14, gapX: [32, 84, 200], pad: 10 };
export const COMPACT: Omit<LayoutOptions, "width"> = { boxW: [70, 92], minH: 34, portGap: 8, vGap: 10, gapX: [20, 26, 64], pad: 6 };
export const MINI: Omit<LayoutOptions, "width"> = { boxW: [14, 14], minH: 5, portGap: 2.2, vGap: 3, gapX: [34, 34, 34], pad: 2 };

export interface LNode { id: string; layer: number; x: number; y: number; w: number; h: number; count: number; unguarded: number; lock: number }
export interface LEdge {
  bundle: Bundle; d: string; width: number;
  /** 矢じりの先（先のノードの縁）と向き（+1 = 右向き） */
  arrow: { x: number; y: number; dir: 1 | -1 };
  /** 本数・守りなしの札を置く点（線が散らばっている側） */
  badge: { x: number; y: number };
  /** 線の描いた向きと情報の流れが逆（右から左へ戻る線） */
  reverse: boolean;
  /** 同じ箱の中で完結する道の輪（箱の内側に描くので、箱より後に重ねる） */
  loop?: boolean;
}
export interface GraphLayout { nodes: LNode[]; edges: LEdge[]; width: number; height: number; layers: number }

interface Box { id: string; layer: number; dummy: boolean; x: number; y: number; w: number; h: number; left: Port[]; right: Port[] }
interface Port { bundle: Bundle; other: string }
interface Wire { a: string; b: string; bundles: Bundle[]; path: string[] }

const avg = (xs: number[]) => xs.reduce((s, x) => s + x, 0) / xs.length;

/** 層の配置。束（同じ元・先・道）を辺にして、左から右へ流れるように並べる。 */
export function layoutGraph(bundles: Bundle[], opt: LayoutOptions): GraphLayout {
  const ids: string[] = [];
  const known = new Set<string>();
  const add = (id: string) => { if (!known.has(id)) { known.add(id); ids.push(id); } };
  for (const b of bundles) { add(b.src); add(b.dst); }
  if (!ids.length) return { nodes: [], edges: [], width: opt.width, height: 0, layers: 0 };
  const live = bundles.filter((b) => b.src !== b.dst);
  const sets = () => new Map<string, Set<string>>(ids.map((id) => [id, new Set<string>()]));
  const out = sets(), inn = sets();
  for (const b of live) { out.get(b.src)!.add(b.dst); inn.get(b.dst)!.add(b.src); }

  // 1. 輪を切る（深さ優先で、たどっている途中のノードへ戻る辺を逆向きに扱う）
  const starts = [...ids].sort((p, q) => (inn.get(p)!.size ? 1 : 0) - (inn.get(q)!.size ? 1 : 0)
    || (out.get(q)!.size - inn.get(q)!.size) - (out.get(p)!.size - inn.get(p)!.size));
  const state = new Map<string, 1 | 2>();
  const flipped = new Set<string>();
  const post: string[] = [];
  const found: string[] = [];
  const visit = (u: string) => {
    state.set(u, 1); found.push(u);
    for (const v of out.get(u)!) {
      const s = state.get(v);
      if (s === 1) flipped.add(`${u}>${v}`); else if (!s) visit(v);
    }
    state.set(u, 2); post.push(u);
  };
  for (const s of starts) if (!state.has(s)) visit(s);
  const succ = sets(), pred = sets();
  const ends = (b: Bundle): [string, string] => (flipped.has(`${b.src}>${b.dst}`) ? [b.dst, b.src] : [b.src, b.dst]);
  for (const b of live) { const [a, c] = ends(b); succ.get(a)!.add(c); pred.get(c)!.add(a); }

  // 2. 層: 上流からの最長の道のり。上流を持たないノードは下流の直前へ寄せる（線を短く）
  const topo = post.slice().reverse();
  const layer = new Map<string, number>();
  for (const u of topo) layer.set(u, Math.max(0, ...[...pred.get(u)!].map((p) => (layer.get(p) ?? 0) + 1)));
  for (const u of post) if (!pred.get(u)!.size && succ.get(u)!.size) layer.set(u, Math.min(...[...succ.get(u)!].map((s) => layer.get(s)!)) - 1);
  const layers = Math.max(...layer.values()) + 1;

  // 3. 線（同じ 2 ノードの束をまとめて通す）と、層をまたぐ所の通り道
  const boxes = new Map<string, Box>();
  const cols: Box[][] = Array.from({ length: layers }, () => []);
  const mk = (id: string, l: number, dummy: boolean) => {
    const box: Box = { id, layer: l, dummy, x: 0, y: 0, w: 0, h: 0, left: [], right: [] };
    boxes.set(id, box); cols[l].push(box);
    return box;
  };
  for (const id of found) mk(id, layer.get(id)!, false);
  const wires = new Map<string, Wire>();
  for (const b of live) {
    const [a, c] = ends(b);
    const key = `${a}|${c}`;
    let w = wires.get(key);
    if (!w) {
      const path = [a];
      for (let l = layer.get(a)! + 1; l < layer.get(c)!; l++) path.push(mk(`~${key}~${l}`, l, true).id);
      path.push(c);
      w = { a, b: c, bundles: [], path };
      wires.set(key, w);
    }
    w.bundles.push(b);
  }
  for (const w of wires.values()) {
    for (let i = 0; i + 1 < w.path.length; i++) {
      for (const bundle of w.bundles) {
        boxes.get(w.path[i])!.right.push({ bundle, other: w.path[i + 1] });
        boxes.get(w.path[i + 1])!.left.push({ bundle, other: w.path[i] });
      }
    }
  }

  // 4. 層の中の順: 隣の層のつながる相手の位置の平均で並べ直す（交差を減らす）
  const pos = new Map<string, number>();
  const reindex = (col: Box[]) => col.forEach((b, i) => pos.set(b.id, i));
  cols.forEach(reindex);
  const sortBy = (col: Box[], side: "left" | "right") => {
    const key = new Map(col.map((b, i) => [b.id, b[side].length ? avg(b[side].map((p) => pos.get(p.other)!)) : i]));
    col.sort((p, q) => key.get(p.id)! - key.get(q.id)!);
    reindex(col);
  };
  for (let it = 0; it < 4; it++) {
    for (let l = 1; l < layers; l++) sortBy(cols[l], "left");
    for (let l = layers - 2; l >= 0; l--) sortBy(cols[l], "right");
  }

  // 5. 大きさと位置
  const inner = opt.width - opt.pad * 2;
  const boxW = Math.max(opt.boxW[0], Math.min(opt.boxW[1], layers > 1 ? (inner - (layers - 1) * opt.gapX[1]) / layers : opt.boxW[1]));
  const gapX = layers > 1 ? Math.max(opt.gapX[0], Math.min(opt.gapX[2], (inner - layers * boxW) / (layers - 1))) : 0;
  const used = layers * boxW + (layers - 1) * gapX;
  const x0 = opt.pad + Math.max(0, (inner - used) / 2);
  for (const b of boxes.values()) {
    b.w = boxW; b.x = x0 + b.layer * (boxW + gapX);
    const ports = Math.max(b.left.length, b.right.length);
    // 相手の多い箱（要所）は、相手の並ぶ高さに近づくまで縦に伸ばす。線が横向きに近くなり、箱の脇で束にならない
    const fan = Math.max(new Set(b.left.map((p) => p.other)).size, new Set(b.right.map((p) => p.other)).size);
    b.h = b.dummy ? Math.max(3, ports * opt.portGap)
      : Math.max(opt.minH, ports * opt.portGap + 12, fan >= 6 ? fan * (opt.minH + opt.vGap) * 0.9 : 0);
  }
  const gap = (p: Box, q: Box) => (p.dummy || q.dummy ? opt.vGap * 0.6 : opt.vGap);
  for (const col of cols) { let y = 0; col.forEach((b, i) => { if (i) y += gap(col[i - 1], b); b.y = y; y += b.h; }); }
  const tall = Math.max(...cols.map((col) => (col.length ? col[col.length - 1].y + col[col.length - 1].h : 0)));
  for (const col of cols) { if (!col.length) continue; const off = (tall - (col[col.length - 1].y + col[col.length - 1].h)) / 2; col.forEach((b) => { b.y += off; }); }
  const cy = (id: string) => { const b = boxes.get(id)!; return b.y + b.h / 2; };
  const relax = (col: Box[]) => {
    const want = col.map((b) => { const ns = [...b.left, ...b.right]; return ns.length ? avg(ns.map((p) => cy(p.other))) - b.h / 2 : b.y; });
    let bottom = -Infinity;
    col.forEach((b, i) => { b.y = Math.max(want[i], i ? bottom + gap(col[i - 1], b) : -Infinity); bottom = b.y + b.h; });
    const shift = avg(col.map((b, i) => want[i] - b.y));   // 上から詰めた分の片寄りを戻す
    col.forEach((b) => { b.y += shift; });
  };
  for (let it = 0; it < 3; it++) {
    for (let l = 1; l < layers; l++) relax(cols[l]);
    for (let l = layers - 2; l >= 0; l--) relax(cols[l]);
  }
  const top = Math.min(...[...boxes.values()].map((b) => b.y));
  for (const b of boxes.values()) b.y += opt.pad - top;
  const height = Math.max(...[...boxes.values()].map((b) => b.y + b.h)) + opt.pad;

  // 6. 線の付け根（相手の高さの順に縦へ並べる）
  const portY = new Map<string, number>();
  for (const b of boxes.values()) {
    for (const side of ["left", "right"] as const) {
      const list = b.dummy ? b[side] : [...b[side]].sort((p, q) => cy(p.other) - cy(q.other) || (p.bundle.key < q.bundle.key ? -1 : 1));
      const step = Math.min(b.dummy ? opt.portGap : opt.minH + opt.vGap, (b.h - (b.dummy ? 0 : 12)) / Math.max(1, list.length));
      list.forEach((p, i) => portY.set(`${b.id}|${side}|${p.bundle.key}`, b.y + b.h / 2 + (i - (list.length - 1) / 2) * step));
    }
  }

  // 7. 線
  const edges: LEdge[] = [];
  const maxW = Math.max(1.2, opt.portGap - 2.5);
  const placed: { x: number; y: number }[] = [];
  for (const w of wires.values()) {
    const first = boxes.get(w.a)!, last = boxes.get(w.b)!;
    const nearA = first.left.length + first.right.length <= last.left.length + last.right.length;
    for (const bundle of w.bundles) {
      const pts: { x: number; y: number }[] = [];   // 2 点ずつ（出る点・入る点）
      w.path.forEach((id, i) => {
        const box = boxes.get(id)!;
        if (i > 0) pts.push({ x: box.x, y: portY.get(`${id}|left|${bundle.key}`)! });
        if (i < w.path.length - 1) pts.push({ x: box.x + box.w, y: portY.get(`${id}|right|${bundle.key}`)! });
      });
      let d = `M${pts[0].x.toFixed(1)},${pts[0].y.toFixed(1)}`;
      for (let i = 1; i < pts.length; i++) {
        const p = pts[i - 1], q = pts[i];
        if (i % 2 === 0) { d += ` L${q.x.toFixed(1)},${q.y.toFixed(1)}`; continue; }   // 通り道の箱の中はまっすぐ
        const dx = (q.x - p.x) / 2;
        d += ` C${(p.x + dx).toFixed(1)},${p.y.toFixed(1)} ${(q.x - dx).toFixed(1)},${q.y.toFixed(1)} ${q.x.toFixed(1)},${q.y.toFixed(1)}`;
      }
      const forward = bundle.src === w.a;
      const start = pts[0], end = pts[pts.length - 1];
      const [p, q] = nearA ? [pts[0], pts[1]] : [pts[pts.length - 2], pts[pts.length - 1]];
      const at = (t: number) => {
        const u = 1 - t, dx = (q.x - p.x) / 2;
        return {
          x: u * u * u * p.x + 3 * u * u * t * (p.x + dx) + 3 * u * t * t * (q.x - dx) + t * t * t * q.x,
          y: u * u * u * p.y + 3 * u * u * t * p.y + 3 * u * t * t * q.y + t * t * t * q.y,
        };
      };
      // 札は線が散らばっている側に置き、先に置いた札と重なるなら線に沿ってずらす
      let badge = at(nearA ? 0.3 : 0.7);
      if (bundle.routes.length > 1 || bundle.unguarded || bundle.lock) {
        const room = (c: { x: number; y: number }) => Math.min(Infinity, ...placed.map((o) => Math.max(Math.abs(o.x - c.x) / 19, Math.abs(o.y - c.y) / 17)));
        const tries = (nearA ? [0.3, 0.5, 0.7, 0.22, 0.78] : [0.7, 0.5, 0.3, 0.78, 0.22]).map(at);
        badge = tries.find((c) => room(c) >= 1) ?? tries.reduce((best, c) => (room(c) > room(best) ? c : best));
        placed.push(badge);
      }
      edges.push({
        bundle, d, width: Math.min(maxW, 1.6 + (bundle.routes.length - 1) * 0.8), reverse: !forward,
        arrow: forward ? { x: end.x, y: end.y, dir: 1 } : { x: start.x, y: start.y, dir: -1 }, badge,
      });
    }
  }

  // 8. 同じ箱の中で完結する道（元と先が同じ）は、箱の上の縁から内側へ垂らした小さな輪で描く（外へ出すと隣の箱・線と重なる）。配置の辺（live）からは外すが、図から落とさない
  //    （2026-12-13: Nexarch の分野で 41 本と数えて 40 本しか描かず、E2E の「まとめても本数は落とさない」が落ちていた）
  const loops = new Map<string, number>();
  for (const bundle of bundles) {
    if (bundle.src !== bundle.dst) continue;
    const box = boxes.get(bundle.src);
    if (!box) continue;
    const k = loops.get(bundle.src) ?? 0;
    loops.set(bundle.src, k + 1);
    const x1 = box.x + box.w - 10 - k * 20, x0 = x1 - 14, y = box.y, h = Math.min(12, Math.max(6, box.h / 3));
    const d = `M${x1.toFixed(1)},${y.toFixed(1)} C${(x1 + 5).toFixed(1)},${(y + h).toFixed(1)} ${(x0 - 5).toFixed(1)},${(y + h).toFixed(1)} ${x0.toFixed(1)},${y.toFixed(1)}`;
    edges.push({ bundle, d, width: Math.min(maxW, 1.6 + (bundle.routes.length - 1) * 0.8), reverse: false, loop: true,
      arrow: { x: x0, y, dir: -1 }, badge: { x: (x0 + x1) / 2, y: y + h + 7 } });
  }

  const stat = new Map<string, { count: number; unguarded: number; lock: number }>();
  for (const b of bundles) {
    for (const id of b.src === b.dst ? [b.src] : [b.src, b.dst]) {
      const s = stat.get(id) ?? { count: 0, unguarded: 0, lock: 0 };
      s.count += b.routes.length; s.unguarded += b.unguarded; s.lock += b.lock;
      stat.set(id, s);
    }
  }
  const nodes: LNode[] = [...boxes.values()].filter((b) => !b.dummy)
    .map((b) => ({ id: b.id, layer: b.layer, x: b.x, y: b.y, w: b.w, h: b.h, ...stat.get(b.id)! }));
  return { nodes, edges, width: Math.max(opt.width, x0 + used + opt.pad), height, layers };
}
