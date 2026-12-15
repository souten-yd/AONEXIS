/** A bounded, data-only chart grammar. No input strings are used as markup or attributes. */
type Axis = { label: string; unit?: string };
type Point = [number | string, number];
export type Chart = {
  type: "line" | "bar" | "scatter";
  title?: string;
  x: Axis;
  y: Axis;
  series: { name: string; points: Point[] }[];
};

const fail = (): never => { throw new Error("グラフのJSONまたは数値の範囲が不正です"); };
function obj(v: unknown, keys: string[]): Record<string, unknown> {
  if (!v || typeof v !== "object" || Array.isArray(v) || Object.keys(v).some(k => !keys.includes(k))) return fail();
  return v as Record<string, unknown>;
}
function label(v: unknown, limit: number): string {
  if (typeof v !== "string" || !v.trim() || [...v].length > limit || /[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069\ud800-\udfff\ufffe\uffff]/u.test(v)) return fail();
  return v.trim();
}
function num(v: unknown): number {
  if (typeof v !== "number" || !Number.isFinite(v) || Math.abs(v) > 1e100 || (v !== 0 && Math.abs(v) < 1e-100)) return fail();
  return v;
}
function axis(v: unknown): Axis {
  const a = obj(v, ["label", "unit"]);
  return { label: label(a.label, 18), unit: a.unit === undefined ? undefined : label(a.unit, 10) };
}
export function parseChart(source: string): Chart {
  if (source.length > 12000) return fail();
  const c = obj(JSON.parse(source) as unknown, ["type", "title", "x", "y", "series"]);
  if (c.type !== "bar" && c.type !== "line" && c.type !== "scatter") return fail();
  if (!Array.isArray(c.series) || !c.series.length || c.series.length > 5) return fail();
  const type = c.type;
  const series = c.series.map(value => {
    const s = obj(value, ["name", "points"]);
    if (!Array.isArray(s.points) || !s.points.length || s.points.length > (type === "bar" ? 12 : 200)) return fail();
    const points = s.points.map((p): Point => {
      if (!Array.isArray(p) || p.length !== 2) return fail();
      return [type === "bar" && typeof p[0] === "string" ? label(p[0], 18) : num(p[0]), num(p[1])];
    });
    return { name: label(s.name, 18), points };
  });
  if (new Set(series.map(s => s.name)).size !== series.length) return fail();
  if (type === "bar") {
    const keys = series[0].points.map(p => p[0]);
    if (new Set(keys).size !== keys.length || keys.some(k => typeof k !== typeof keys[0])
      || series.some(s => s.points.length !== keys.length || s.points.some((p, i) => p[0] !== keys[i]))) return fail();
  }
  return { type, title: c.title === undefined ? undefined : label(c.title, 36), x: axis(c.x), y: axis(c.y), series };
}

const colors = ["#075bb5", "#9c3b08", "#087050", "#792d98", "#a22149"];
const escapes: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" };
const xml = (s: string) => s.replace(/[&<>"']/g, m => escapes[m]);
const tick = (v: number) => String(Number(v.toPrecision(4)));
const coord = (v: number) => v.toFixed(2);
function domain(values: number[], zero: boolean): [number, number] {
  const lo = Math.min(...values, ...(zero ? [0] : []));
  const hi = Math.max(...values, ...(zero ? [0] : []));
  if (lo !== hi) return [lo, hi];
  const pad = Math.abs(lo) * 0.1 || 1;
  return [lo - pad, hi + pad];
}
export function renderChart(source: string): string {
  const c = parseChart(source);
  const parts: string[] = [];
  const left = 80, right = 306, top = 60, bottom = 230;
  const ys = c.series.flatMap(s => s.points.map(p => p[1]));
  const bar = c.type === "bar";
  const [y0, y1] = domain(ys, bar);
  const [x0, x1] = bar ? [0, 1] : domain(c.series.flatMap(s => s.points.map(p => Number(p[0]))), false);
  const x = (v: number) => left + (right - left) * ((v - x0) / (x1 - x0));
  const y = (v: number) => bottom - (bottom - top) * ((v - y0) / (y1 - y0));
  const text = (xx: number, yy: number, value: string, anchor = "middle", bold = false) =>
    parts.push(`<text x="${coord(xx)}" y="${coord(yy)}" text-anchor="${anchor}"${bold ? ' font-weight="bold"' : ""}>${xml(value)}</text>`);
  const line = (xx: number, yy: number, xx2: number, yy2: number, stroke = "#64748b") =>
    parts.push(`<line x1="${coord(xx)}" y1="${coord(yy)}" x2="${coord(xx2)}" y2="${coord(yy2)}" stroke="${stroke}"/>`);
  const rect = (xx: number, yy: number, w: number, h: number, fill: string) =>
    parts.push(`<rect x="${coord(xx)}" y="${coord(yy)}" width="${coord(w)}" height="${coord(h)}" fill="${fill}"/>`);
  const axisTitle = (a: Axis) => a.unit ? `${a.label} [${a.unit}]` : a.label;
  const heading = c.title ?? "グラフ";
  const height = 302 + c.series.length * 20;
  parts.push(`<svg xmlns="http://www.w3.org/2000/svg" role="img" viewBox="0 0 320 ${height}"><title>${xml(heading)}</title><desc>${xml(`${axisTitle(c.x)} / ${axisTitle(c.y)}; ${c.series.map(s => s.name).join(", ")}`)}</desc>`);
  rect(0, 0, 320, height, "#ffffff");
  const titleChars = [...heading];
  text(12, 17, titleChars.slice(0, 20).join(""), "start", true);
  if (titleChars.length > 20) text(12, 33, titleChars.slice(20).join(""), "start", true);
  text(12, 52, c.y.label, "start");
  if (c.y.unit) text(310, 52, `[${c.y.unit}]`, "end");
  for (let i = 0; i <= 4; i++) {
    const v = y0 + (y1 - y0) * i / 4;
    line(left, y(v), right, y(v), "#cbd5e1");
    text(left - 6, y(v) + 4, tick(v), "end");
  }
  line(left, top, left, bottom);
  line(left, bottom, right, bottom);
  if (bar && y0 < 0 && y1 > 0) line(left, y(0), right, y(0));
  if (!bar) for (let i = 0; i <= 3; i++) {
    const v = x0 + (x1 - x0) * i / 3;
    text(x(v) - (i === 3 ? 1 : 0), 252, tick(v), i === 3 ? "end" : i === 0 ? "start" : "middle");
  }
  const group = (right - left) / c.series[0].points.length;
  if (bar) {
    // Numbered category keys stay legible at phone width; full names are drawn below the plot.
    c.series[0].points.forEach((_, i) => text(left + group * (i + 0.5), 251, String(i + 1)));
  }
  text(310, 271, c.x.label, "end");
  if (c.x.unit) text(310, 286, `[${c.x.unit}]`, "end");
  c.series.forEach((s, si) => {
    const color = colors[si];
    if (bar) {
      const width = group * 0.8 / c.series.length;
      s.points.forEach((p, i) => rect(left + group * (i + 0.1) + si * width, Math.min(y(0), y(p[1])), width, Math.abs(y(p[1]) - y(0)), color));
    } else {
      const xy = s.points.map(p => [coord(x(Number(p[0]))), coord(y(p[1]))]);
      if (c.type === "line" && xy.length > 1) parts.push(`<polyline points="${xy.map(p => p.join(",")).join(" ")}" fill="none" stroke="${color}" stroke-width="2"/>`);
      for (const [cx, cy] of xy) parts.push(`<circle cx="${cx}" cy="${cy}" r="${c.type === "line" ? 2 : 3}" fill="${color}"/>`);
    }
    rect(12, 292 + si * 20, 14, 12, color);
    text(33, 303 + si * 20, s.name, "start");
  });
  if (bar) {
    const offset = height;
    c.series[0].points.forEach((p, i) => text(12, offset + 14 + i * 18, `${i + 1}. ${p[0]}`, "start"));
    const h = height + 18 * c.series[0].points.length;
    parts[0] = parts[0].replace(`320 ${height}`, `320 ${h}`);
    parts[1] = parts[1].replace(`height="${coord(height)}"`, `height="${coord(h)}"`);
  }
  return parts.join("") + "</svg>";
}
