/** Positioned figures accept JSON geometry only. The caller runs output through safeSvg. */
type Value = Record<string, unknown>;
type Color = "ink" | "muted" | "blue" | "green" | "amber" | "red" | "white" | "none";
type Paint = { fill: Color; stroke: Color };
type Element =
  | ({ type: "rect"; x: number; y: number; width: number; height: number } & Paint)
  | ({ type: "ellipse"; cx: number; cy: number; rx: number; ry: number } & Paint)
  | ({ type: "circle"; cx: number; cy: number; r: number } & Paint)
  | { type: "line" | "arrow"; x1: number; y1: number; x2: number; y2: number; stroke: Color }
  | { type: "text"; x: number; y: number; text: string; color: Color; size: "small" | "medium" | "large"; align: "start" | "middle" | "end" };
type Figure = { title: string; width: number; height: number; elements: Element[] };

const COLORS: Record<Color, string> = {
  ink: "#172554", muted: "#64748b", blue: "#2563eb", green: "#047857", amber: "#b45309",
  red: "#b91c1c", white: "#ffffff", none: "none",
};
const MAX_SOURCE = 8192;
const MAX_ELEMENTS = 72;

function invalid(): never {
  throw new Error("invalid positioned figure");
}
function record(value: unknown): Value {
  if (!value || typeof value !== "object" || Array.isArray(value)) return invalid();
  return value as Value;
}
function keys(value: Value, allowed: string[]): void {
  for (const key of Object.keys(value)) if (!allowed.includes(key)) invalid();
}
function numeric(value: unknown, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value < min || value > max) return invalid();
  return value;
}
function dimension(value: unknown, fallback: number): number {
  const n = numeric(value === undefined ? fallback : value, 160, 1600);
  if (!Number.isInteger(n)) invalid();
  return n;
}
function label(value: unknown, limit: number): string {
  if (typeof value !== "string" || !value.trim() || value.length > limit) return invalid();
  for (const char of value) {
    const point = char.codePointAt(0)!;
    // Plain, single-line XML characters; surrogate halves are not valid XML.
    if (point < 32 || (point >= 0x7f && point <= 0x9f) ||
        (point >= 0xd800 && point <= 0xdfff) || point === 0xfffe || point === 0xffff) invalid();
  }
  return value;
}
function enumValue<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  if (value === undefined) return fallback;
  if (typeof value !== "string" || !allowed.includes(value as T)) return invalid();
  return value as T;
}
function paint(value: unknown, fallback: Color, allowNone = true): Color {
  const color = enumValue(value, Object.keys(COLORS) as Color[], fallback);
  if (!allowNone && color === "none") invalid();
  return color;
}
function shapePaint(obj: Value): Paint {
  const fill = paint(obj.fill, "white");
  const stroke = paint(obj.stroke, "ink");
  if (fill === "none" && stroke === "none") invalid();
  return { fill, stroke };
}

function parseElement(value: unknown, width: number, height: number): Element {
  const obj = record(value);
  const x = (v: unknown) => numeric(v, 0, width);
  const y = (v: unknown) => numeric(v, 0, height);
  switch (obj.type) {
    case "rect": {
      keys(obj, ["type", "x", "y", "width", "height", "fill", "stroke"]);
      const left = x(obj.x), top = y(obj.y);
      return { type: "rect", x: left, y: top, width: numeric(obj.width, 1, width - left),
        height: numeric(obj.height, 1, height - top), ...shapePaint(obj) };
    }
    case "ellipse": {
      keys(obj, ["type", "cx", "cy", "rx", "ry", "fill", "stroke"]);
      const cx = x(obj.cx), cy = y(obj.cy);
      return { type: "ellipse", cx, cy, rx: numeric(obj.rx, 1, Math.min(cx, width - cx)),
        ry: numeric(obj.ry, 1, Math.min(cy, height - cy)), ...shapePaint(obj) };
    }
    case "circle": {
      keys(obj, ["type", "cx", "cy", "r", "fill", "stroke"]);
      const cx = x(obj.cx), cy = y(obj.cy);
      return { type: "circle", cx, cy, r: numeric(obj.r, 1, Math.min(cx, width - cx, cy, height - cy)), ...shapePaint(obj) };
    }
    case "line":
    case "arrow": {
      keys(obj, ["type", "x1", "y1", "x2", "y2", "stroke"]);
      const x1 = x(obj.x1), y1 = y(obj.y1), x2 = x(obj.x2), y2 = y(obj.y2);
      if (Math.hypot(x2 - x1, y2 - y1) < (obj.type === "arrow" ? 8 : 1)) invalid();
      return { type: obj.type, x1, y1, x2, y2, stroke: paint(obj.stroke, "ink", false) };
    }
    case "text":
      keys(obj, ["type", "x", "y", "text", "color", "size", "align"]);
      return { type: "text", x: x(obj.x), y: y(obj.y), text: label(obj.text, 100),
        color: paint(obj.color, "ink", false), size: enumValue(obj.size, ["small", "medium", "large"], "medium"),
        align: enumValue(obj.align, ["start", "middle", "end"], "start") };
    default:
      return invalid();
  }
}

function parseFigure(source: string): Figure {
  if (!source || source.length > MAX_SOURCE) return invalid();
  let decoded: unknown;
  try { decoded = JSON.parse(source) as unknown; } catch { return invalid(); }
  const obj = record(decoded);
  keys(obj, ["title", "width", "height", "elements"]);
  const width = dimension(obj.width, 960), height = dimension(obj.height, 540);
  if (!Array.isArray(obj.elements) || obj.elements.length < 1 || obj.elements.length > MAX_ELEMENTS) return invalid();
  return { title: obj.title === undefined ? "技術図" : label(obj.title, 120), width, height,
    elements: obj.elements.map((e: unknown) => parseElement(e, width, height)) };
}
function xml(value: string): string {
  return value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&apos;");
}
function n(value: number): string {
  return String(Math.round(value * 1000) / 1000);
}
function draw(element: Element, width: number, height: number): string {
  switch (element.type) {
    case "rect":
      return `<rect x="${n(element.x)}" y="${n(element.y)}" width="${n(element.width)}" height="${n(element.height)}" fill="${COLORS[element.fill]}" stroke="${COLORS[element.stroke]}" stroke-width="2"/>`;
    case "ellipse":
      return `<ellipse cx="${n(element.cx)}" cy="${n(element.cy)}" rx="${n(element.rx)}" ry="${n(element.ry)}" fill="${COLORS[element.fill]}" stroke="${COLORS[element.stroke]}" stroke-width="2"/>`;
    case "circle":
      return `<circle cx="${n(element.cx)}" cy="${n(element.cy)}" r="${n(element.r)}" fill="${COLORS[element.fill]}" stroke="${COLORS[element.stroke]}" stroke-width="2"/>`;
    case "line":
    case "arrow": {
      const { x1, y1, x2, y2 } = element;
      const color = COLORS[element.stroke];
      const line = `<line x1="${n(x1)}" y1="${n(y1)}" x2="${n(x2)}" y2="${n(y2)}" stroke="${color}" stroke-width="2"/>`;
      if (element.type === "line") return line;
      const length = Math.hypot(x2 - x1, y2 - y1);
      const ux = (x2 - x1) / length, uy = (y2 - y1) / length;
      const head = Math.min(15, length * 0.65), half = head * 0.38;
      const point = (x: number, y: number) => `${n(Math.max(0, Math.min(x, width)))},${n(Math.max(0, Math.min(y, height)))}`;
      const points = [point(x2, y2), point(x2 - ux * head - uy * half, y2 - uy * head + ux * half),
        point(x2 - ux * head + uy * half, y2 - uy * head - ux * half)].join(" ");
      return `${line}<polygon points="${points}" fill="${color}"/>`;
    }
    case "text": {
      const sizes = { small: 14, medium: 20, large: 28 };
      return `<text x="${n(element.x)}" y="${n(element.y)}" fill="${COLORS[element.color]}" font-size="${sizes[element.size]}" text-anchor="${element.align}">${xml(element.text)}</text>`;
    }
  }
}

/** Deterministic standalone SVG; no ambient browser state, styles, IDs or URI input. */
export function renderFigure(source: string): string {
  const { title, width, height, elements } = parseFigure(source);
  return `<svg xmlns="http://www.w3.org/2000/svg" class="cd-positioned-figure" role="img" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><title>${xml(title)}</title>${elements.map(element => draw(element, width, height)).join("")}</svg>`;
}
