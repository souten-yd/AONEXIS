/** 枝の絵。行（data-t）と機械の絵（data-anchor）の位置を測り、その上に SVG を重ねる。
 *  測るのは、盤の中身か大きさが変わった時だけ。動くのは、進行中の線を流れる光と先端の脈だけ（transform と opacity）。 */
import { useLayoutEffect, useState, type CSSProperties, type ReactNode, type RefObject } from "react";
import { machineColor } from "../../machines/colors";
import { busyMachines, downWorry, type Board, type Track } from "./model";

interface Geo { w: number; h: number; rows: Record<string, { y: number; top: number; bottom: number }>; anchors: Record<string, { x: number; top: number; bottom: number }>; g0: number; g1: number; top: number; bot: number }

function useGeo(host: RefObject<HTMLElement | null>, key: string): Geo | null {
  const [geo, setGeo] = useState<Geo | null>(null);
  const [again, setAgain] = useState(0);
  useLayoutEffect(() => {
    const el = host.current;
    // 盤が作業と一緒に初めて出る時は、親の要素がまだ付いていない（子の effect が先）。次のコマで測り直す
    if (!el) { const id = requestAnimationFrame(() => setAgain((n) => n + 1)); return () => cancelAnimationFrame(id); }
    const measure = () => {
      const br = el.getBoundingClientRect();
      const rows: Geo["rows"] = {}, anchors: Geo["anchors"] = {};
      el.querySelectorAll<HTMLElement>("[data-t]").forEach((r) => { const b = r.getBoundingClientRect(); rows[r.dataset.t!] = { y: Math.round(b.top - br.top + b.height / 2), top: Math.round(b.top - br.top), bottom: Math.round(b.bottom - br.top) }; });
      el.querySelectorAll<HTMLElement>("[data-anchor]").forEach((a) => { const b = a.getBoundingClientRect(); anchors[a.dataset.anchor!] = { x: Math.round(b.left - br.left + b.width / 2), top: Math.round(b.top - br.top), bottom: Math.round(b.bottom - br.top) }; });
      const g = el.querySelector<HTMLElement>("[data-graph-col]")?.getBoundingClientRect();
      const last = [...el.querySelectorAll<HTMLElement>("[data-m]")].pop()?.getBoundingClientRect();      // 「いま」の線は、最後の機械の列で終わる（下の線グラフへ伸ばさない）
      const next: Geo = { w: Math.round(br.width), h: Math.round(br.height), bot: Math.round(last ? last.bottom - br.top : br.height), rows, anchors, g0: g ? Math.round(g.left - br.left) : 0, g1: g ? Math.round(g.right - br.left) : 0, top: g ? Math.round(g.bottom - br.top) : 0 };
      setGeo((prev) => (prev && JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [host, key, again]);
  return geo;
}

/** 進んでいない行（順番待ち・返事待ち・最後に見た様子）。線は破線、先は輪 */
const STILL = new Set<string>(["queued", "idle", "seen"]);
const lineKind = (t: Track) => (t.status === "done" || t.status === "gone" || t.status === "failed" ? "hb-g-done" : STILL.has(t.status) ? "hb-g-queued" : "");
const spineKind = (state: string, used: boolean, worry = true) => (state === "unreachable" && worry ? "cut" : state === "unreachable" ? "off" : state === "asleep" || state === "off" ? "off" : used ? "on" : "");

function Head({ t, x, y, color }: { t: Track; x: number; y: number; color: string }) {
  if (t.status === "running") return <g style={{ color }}><circle className="hb-halo" cx={x} cy={y} r="7" /><circle className="hb-n-run" cx={x} cy={y} r={t.trunk ? 6.5 : 5.5} /></g>;
  if (t.status === "waiting") return <g><circle className="hb-halo w" cx={x} cy={y} r="10" /><circle className="hb-n-wait" cx={x} cy={y} r="5.5" /></g>;
  if (STILL.has(t.status)) return <circle className="hb-n-ring" cx={x} cy={y} r="4.5" />;
  return null;
}
const End = ({ t, x, y }: { t: Track; x: number; y: number }) => (t.status === "failed"
  ? <g><circle className="hb-n-bad" cx={x} cy={y} r="7" /><path className="hb-n-badc" d={`M${x - 2.6} ${y - 2.6}l5.2 5.2M${x + 2.6} ${y - 2.6}l-5.2 5.2`} /></g>
  : t.status === "gone" ? <circle className="hb-n-ring" cx={x} cy={y} r="4.5" />
  : <g><circle className="hb-n-ok" cx={x} cy={y} r="7" /><path className="hb-n-okc" d={`M${x - 3} ${y + 0.3}l2.1 2.2 3.9-4.6`} /></g>);

/** PC: 時間は左から右。右の端が「いま」。 */
export function PcGraph({ host, board, layoutKey }: { host: RefObject<HTMLElement | null>; board: Board; layoutKey: string }) {
  const geo = useGeo(host, layoutKey);
  if (!geo || geo.g1 <= geo.g0) return <svg className="hb-graph" aria-hidden />;
  const x0 = geo.g0 + 26, xN = geo.g1 - 12;
  const step = (xN - x0) / Math.max(board.columns, 1);
  const X = (col: number) => x0 + col * step;
  const cw = Math.min(step * 0.92, 56);
  const slotOf = Object.fromEntries(board.lanes.map((l) => [l.machine.id, l.slot]));
  const colorOf = (t: Track) => machineColor(slotOf[t.machine]);
  const defs: ReactNode[] = [], lines: ReactNode[] = [], nodes: ReactNode[] = [], comets: ReactNode[] = [];
  let n = 0;
  const paint = (t: Track, x1: number, x2: number) => {
    if (lineKind(t)) return { className: lineKind(t) };
    const id = `hbg-${t.id.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
    defs.push(<linearGradient key={id} id={id} gradientUnits="userSpaceOnUse" x1={x1} y1="0" x2={Math.max(x2, x1 + 1)} y2="0"><stop offset="0" style={{ stopColor: colorOf(t), stopOpacity: 0.3 }} /><stop offset="1" style={{ stopColor: colorOf(t), stopOpacity: 1 }} /></linearGradient>);
    return { stroke: `url(#${id})` };
  };
  const comet = (key: string, xa: number, xb: number, y: number, color: string) => {
    if (xb - xa > 60) comets.push(<rect key={key} className="hb-comet" x={xa} y={y - 1} width="34" height="2" rx="1" style={{ "--d": `${xb - xa - 40}px`, animationDelay: `${-(n++ * 0.9)}s`, color } as CSSProperties} />);
  };
  lines.push(<line key="now" className="hb-g-now" x1={xN} y1={geo.top} x2={xN} y2={geo.bot} />);
  board.lanes.forEach((lane, i) => {
    if (!i) return;
    const a = geo.anchors[board.lanes[i - 1].machine.id], b = geo.anchors[lane.machine.id];
    if (a && b && b.top - a.bottom > 8) lines.push(<line key={`sp${i}`} className={`hb-g-spine ${spineKind(lane.machine.state, lane.tracks.length > 0, downWorry(lane.machine, busyMachines(board)))}`} x1={a.x} y1={a.bottom + 3} x2={a.x} y2={b.top - 3} />);
  });
  for (const w of board.works) {
    const t = board.tracks[w.id], row = geo.rows[w.id];
    if (!t || !row) continue;
    const y = row.y, xs = X(t.col), xe = t.endCol != null ? X(t.endCol) : xN, over = t.end != null;
    lines.push(<path key={t.id} className={`${t.trunk ? "hb-g-trunk" : ""} ${lineKind(t)}`} {...(lineKind(t) ? {} : { stroke: paint(t, xs, xe).stroke })} d={`M${xs} ${y}H${xe}`} />);
    nodes.push(<circle key={`s-${t.id}`} className="hb-n-fork" style={{ color: over ? undefined : colorOf(t) }} cx={xs} cy={y} r="3.5" />);
    if (over) nodes.push(<End key={`e-${t.id}`} t={t} x={xe} y={y} />);
    else { nodes.push(<Head key={`h-${t.id}`} t={t} x={xe} y={y} color={colorOf(t)} />); if (t.status === "running") comet(`c-${t.id}`, xs, xe, y, colorOf(t)); }
    for (const pid of w.parts) {
      const p = board.tracks[pid], pr = geo.rows[pid];
      if (!p || !pr) continue;
      const yp = pr.y, xf = X(p.col), xa = xf + cw, done = p.endCol != null;
      const xb = done ? Math.max(xa, X(p.endCol!) - cw) : xN;
      let d = `M${xf} ${y}C${xf + cw / 2} ${y} ${xf + cw / 2} ${yp} ${xa} ${yp}H${xb}`;
      if (done) d += `C${xb + cw / 2} ${yp} ${xb + cw / 2} ${y} ${xb + cw} ${y}`;
      lines.push(<path key={p.id} {...paint(p, xf, xb)} d={d} />);
      nodes.push(<circle key={`f-${p.id}`} className="hb-n-fork" style={{ color: lineKind(p) ? undefined : colorOf(p) }} cx={xf} cy={y} r="3" />);
      if (done) nodes.push(over || p.status === "failed" ? (p.status === "failed" ? <End key={`m-${p.id}`} t={p} x={xb + cw} y={y} /> : <circle key={`m-${p.id}`} className="hb-n-fork" cx={xb + cw} cy={y} r="3" />) : <End key={`m-${p.id}`} t={p} x={xb + cw} y={y} />);
      else { nodes.push(<Head key={`h-${p.id}`} t={p} x={xN} y={yp} color={colorOf(p)} />); if (p.status === "running") comet(`c-${p.id}`, xa, xN, yp, colorOf(p)); }
    }
  }
  return <svg className="hb-graph" aria-hidden data-testid="home-graph"><defs>{defs}</defs>{lines}{comets}{nodes}</svg>;
}

/** スマホ: 時間は上から下。幹は左の端、枝は機械の列へ出る。閉じた輪は戻った枝。 */
export function MobileGraph({ host, board, layoutKey, narrow }: { host: RefObject<HTMLElement | null>; board: Board; layoutKey: string; narrow: boolean }) {
  const geo = useGeo(host, `${layoutKey}:${narrow}`);
  const lanes = laneColumns(board, narrow);
  if (!geo) return <svg className="hb-graph" aria-hidden />;
  const TX = 12;
  const tracks = Object.values(board.tracks);
  const y0 = geo.top;      // 機械の板の下の端
  const fan = y0 + 34;     // 配線が列へ落ち着く高さ
  const guides: ReactNode[] = [], lines: ReactNode[] = [], nodes: ReactNode[] = [], comets: ReactNode[] = [], defs: ReactNode[] = [];
  let n = 0;
  for (const lane of board.lanes) {
    const m = lane.machine, lx = lanes.x[m.id], a = geo.anchors[m.id];
    if (lx == null || !a) continue;
    const used = tracks.filter((t) => !t.trunk && t.machine === m.id && geo.rows[t.id]);
    const end = used.length ? Math.max(...used.map((t) => geo.rows[t.id].y)) : 0;      // その機械を使う最後の行で終わる
    const live = used.some((t) => t.end == null);
    const kind = spineKind(m.state, used.length > 0, downWorry(m, busyMachines(board)));
    if (!end) continue;      // 行き先の無い線（使っていない機械）は描かない
    guides.push(<path key={m.id} className={`hb-g-guide ${kind} ${live ? "" : "idle"}`} style={{ color: machineColor(lane.slot) }} d={`M${a.x} ${y0}C${a.x} ${y0 + 20} ${lx} ${y0 + 14} ${lx} ${fan}V${end}`} />);
  }
  const slotOf = Object.fromEntries(board.lanes.map((l) => [l.machine.id, l.slot]));
  const colorOf = (t: Track) => machineColor(slotOf[t.machine]);
  const nodeX = (t: Track) => lanes.x[t.machine] ?? lanes.x[board.lanes[0]?.machine.id] ?? 38;
  for (const w of board.works) {
    const t = board.tracks[w.id], r = geo.rows[w.id];
    if (!t || !r) continue;
    const over = t.end != null;
    if (!t.trunk) { nodes.push(over ? <End key={t.id} t={t} x={nodeX(t)} y={r.y} /> : <Head key={t.id} t={t} x={nodeX(t)} y={r.y} color={colorOf(t)} />); continue; }
    const parts = w.parts.map((id) => ({ p: board.tracks[id], r: geo.rows[id] })).filter((x) => x.p && x.r);
    const lastPart = parts[parts.length - 1];
    const endY = lastPart ? lastPart.r.y + (lastPart.p.end != null ? 22 : -16) : r.y;
    const id = `hbm-${t.id.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
    if (!over) defs.push(<linearGradient key={id} id={id} gradientUnits="userSpaceOnUse" x1="0" y1={r.y} x2="0" y2={Math.max(endY, r.y + 1)}><stop offset="0" style={{ stopColor: colorOf(t), stopOpacity: 1 }} /><stop offset="1" style={{ stopColor: colorOf(t), stopOpacity: 0.35 }} /></linearGradient>);
    lines.push(<path key={t.id} className={`hb-g-trunk ${lineKind(t)}`} stroke={over ? undefined : `url(#${id})`} d={`M${TX} ${r.y}V${endY}`} />);
    nodes.push(over ? <End key={`n-${t.id}`} t={t} x={TX} y={r.y} /> : <Head key={`n-${t.id}`} t={{ ...t, status: t.status === "waiting" || t.status === "idle" || t.status === "seen" ? t.status : "running" }} x={TX} y={r.y} color={colorOf(t)} />);
    for (const { p, r: pr } of parts) {
      const x = nodeX(p), y = pr.y, gray = lineKind(p);
      lines.push(<path key={p.id} className={gray} style={gray ? undefined : { color: colorOf(p) }} stroke={gray ? undefined : "currentColor"} d={`M${TX} ${y - 16}C${TX} ${y - 5} ${TX + 5} ${y} ${TX + 15} ${y}H${x}`} />);
      if (p.end != null) {
        lines.push(<path key={`b-${p.id}`} className="hb-g-done" d={`M${x} ${y}C${x} ${y + 15} ${TX} ${y + 7} ${TX} ${y + 22}`} />);
        nodes.push(<End key={`n-${p.id}`} t={p} x={x} y={y} />);
      } else {
        nodes.push(<Head key={`n-${p.id}`} t={p} x={x} y={y} color={colorOf(p)} />);
        if (p.status === "running" && x - TX > 30) comets.push(<rect key={`c-${p.id}`} className="hb-comet" x={TX + 12} y={y - 1} width="14" height="2" rx="1" style={{ "--d": `${x - TX - 26}px`, animationDelay: `${-(n++ * 0.8)}s`, color: colorOf(p) } as CSSProperties} />);
      }
    }
  }
  return <svg className="hb-graph" aria-hidden data-testid="home-graph"><defs>{defs}</defs>{guides}{lines}{comets}{nodes}</svg>;
}

/** スマホの枝の列（機械ごとの横の位置）と、行の左の余白。使っている機械の列だけ描く（320px は間を詰める）。 */
export function laneColumns(board: Board, narrow: boolean): { x: Record<string, number>; rail: number } {
  const used = new Set(Object.values(board.tracks).filter((t) => !t.trunk).map((t) => t.machine));
  const ids = board.lanes.map((l) => l.machine.id).filter((id) => used.has(id));
  const first = narrow ? 34 : 38, pitch = narrow ? 14 : 15;
  return { x: Object.fromEntries(ids.map((id, i) => [id, first + i * pitch])), rail: first + Math.max(0, ids.length - 1) * pitch + 18 };
}
