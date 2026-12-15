export const DIAGRAM_SOURCE_MAX = { mermaid: 4096, wavedrom: 4096, figure: 8192, chart: 12000 } as const;
export type DiagramKind = keyof typeof DIAGRAM_SOURCE_MAX;
export const isDiagramKind = (kind: string): kind is DiagramKind =>
  Object.prototype.hasOwnProperty.call(DIAGRAM_SOURCE_MAX, kind);
export interface WaveSignal { name: string; wave: string; data?: string[] }
export interface WaveInput { signal: WaveSignal[] }

export const MAX_DIAGRAM_REPLY = 80000;
export const MAX_DIAGRAMS_PER_REPLY = 4;
const DIAGRAM_OPEN = /^ {0,3}(`{3,8}|~{3,8})[ \t]*(mermaid|wavedrom|figure|chart)[ \t]*\r?$/i;

export function diagramFenceCount(text: string): number {
  // The Markdown pre-node may begin mid-line (for example immediately after a
  // list marker). Match the actual whole opening line both here and at render.
  return (text.match(new RegExp(DIAGRAM_OPEN.source, "gmi"))?.length ?? 0);
}
const LABEL = /^[\p{L}\p{N} _.+\-/%:、。・（）()]{1,64}$/u;
const suspicious = /(?:https?:|data:|javascript:|\/\/|www\.)/i;
const safeLabel = (text: unknown): text is string => typeof text === "string" && LABEL.test(text) && !suspicious.test(text);
// Flowchart labels are reconstructed inside quotes. Admit only specific
// Japanese punctuation, and check URL-like spellings after compatibility
// normalization as well. Pass the original glyphs to the renderer.
const FLOW_LABEL = /^[\p{L}\p{N} _.+\-/%:、。・（）()／％：，．−–—「」『』]{1,64}$/u;
const safeFlowLabel = (text: unknown): text is string => typeof text === "string" &&
  FLOW_LABEL.test(text) && !suspicious.test(text.normalize("NFKC"));
const id = "[A-Za-z][A-Za-z0-9_]{0,23}";
const endpoint = new RegExp(`^(${id})(?:\\["([^"]+)"\\]|\\("([^"]+)"\\)|\\{"([^"]+)"\\})?$`);
const reserved = /^(?:end|subgraph|direction|click|link|style|linkstyle|class|classdef|graph|flowchart)$/i;

// Accept only these exact spellings as line breaks in already-quoted node
// labels; only the code below can introduce Mermaid's plain SVG \n escape.
const NODE_BREAK = /<br>|<br\/>|<br \/>/;
export function flowRenderSource(source: string): string | null {
  if (source.length > DIAGRAM_SOURCE_MAX.mermaid) return null;
  const rows = source.trim().split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (rows.length < 2 || rows.length > 34 || !/^flowchart (LR|RL|TB|TD|BT)$/.test(rows[0])) return null;
  const nodes = new Set<string>();
  const out = [rows[0]];
  function node(raw: string): string | null {
    const m = endpoint.exec(raw.trim());
    if (!m || reserved.test(m[1])) return null;
    nodes.add(m[1]);
    const label = m[2] ?? m[3] ?? m[4];
    if (label === undefined) return m[1];
    const parts = label.split(NODE_BREAK);
    const plain = parts.length === 1 ? parts : parts.map(part => part.trim());
    if (plain.length > 4 || !plain.every(safeFlowLabel) || plain.join("").length > 64) return null;
    // This is one trusted escape, not Markdown, HTML or a literal user backslash.
    const rendered = plain.join("\\n");
    if (m[2] !== undefined) return `${m[1]}["${rendered}"]`;
    if (m[3] !== undefined) return `${m[1]}("${rendered}")`;
    return `${m[1]}{"${rendered}"}`;
  }
  let edges = 0;
  for (const line of rows.slice(1)) {
    // Admit only these two operator tokens; an unrecognized expression is
    // never forwarded. A > is not allowed in any accepted plain label.
    const pieces = line.split(/[ \t]+(-->|-\.->)[ \t]*/);
    const left = node(pieces[0]);
    if (!left) return null;
    if (pieces.length === 1) {
      if (!/["\]})]$/.test(line)) return null;
      out.push(left);
      continue;
    }
    if (pieces.length !== 3 || ++edges > 24) return null;
    const caption = /^\|(?:"([^"|]+)"|([^"|]+))\|[ \t]*(.+)$/.exec(pieces[2]);
    const label = caption ? caption[1] ?? caption[2] : null;
    const target = node(caption ? caption[3] : pieces[2]);
    if (!target || (caption && !safeFlowLabel(label))) return null;
    out.push(`${left} ${pieces[1]} ${label === null ? "" : `|"${label}"|`}${target}`);
  }
  if (nodes.size === 0 || nodes.size > 18) return null;
  const canonical = out.join("\n");
  return canonical.length <= DIAGRAM_SOURCE_MAX.mermaid ? canonical : null;
}

export const validFlow = (source: string): boolean => flowRenderSource(source) !== null;

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) &&
    Object.getPrototypeOf(value) === Object.prototype;
}

export function parseWave(source: string): WaveInput | null {
  if (source.length > DIAGRAM_SOURCE_MAX.wavedrom) return null;
  try {
    const root: unknown = JSON.parse(source);
    if (!record(root) || Object.keys(root).length !== 1 || !Object.prototype.hasOwnProperty.call(root, "signal") ||
        !Array.isArray(root.signal) || root.signal.length < 1 || root.signal.length > 8) return null;
    const signal: WaveSignal[] = [];
    for (const lane of root.signal) {
      if (!record(lane) || !Object.keys(lane).every(key => ["name", "wave", "data"].includes(key)) ||
          !safeLabel(lane.name) || typeof lane.wave !== "string" ||
          !/^[01pPnN=xz23456789hHlL][01.pPnN=xz23456789hHlL]{0,39}$/.test(lane.wave) ||
          (lane.data !== undefined && (!Array.isArray(lane.data) || lane.data.length > 16 ||
                                        !lane.data.every(safeLabel)))) return null;
      signal.push({ name: lane.name, wave: lane.wave, ...(lane.data ? { data: [...lane.data] as string[] } : {}) });
    }
    return { signal };
  } catch { return null; }
}

/** Match a closed top-level fence as well as the Markdown parser's code node. */
export function closedDiagramFence(text: string, start: number, end: number, kind: DiagramKind, remaining: number): boolean {
  if (remaining <= 0 || text.length > MAX_DIAGRAM_REPLY || end <= start || end - start > DIAGRAM_SOURCE_MAX[kind] + 80) return false;
  const lineStart = start > 0 ? text.lastIndexOf("\n", start - 1) + 1 : 0;
  if (!/^ {0,3}$/.test(text.slice(lineStart, start))) return false;
  const raw = text.slice(lineStart, end);
  const lines = raw.split(/\r?\n/);
  const open = DIAGRAM_OPEN.exec(lines[0]);
  if (!open || open[2].toLowerCase() !== kind || lines.length < 3) return false;
  const close = /^ {0,3}(`{3,16}|~{3,16})[ \t]*$/.exec(lines[lines.length - 1]);
  if (!close || close[1][0] !== open[1][0] || close[1].length < open[1].length) return false;
  return diagramFenceCount(text.slice(0, lineStart)) < remaining;
}
