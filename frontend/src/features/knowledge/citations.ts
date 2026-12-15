/** 回答・レポート・調査の本文にある出典の印（[R12]・[R1, R3]・全角［R1］）と、数値（数＋単位）の解析。
 *  画面の部品（CitationMarks.tsx）と Markdown の変換（remarkCitations）が同じ解析を使う。画面に依存しない純関数だけ。
 *
 *  数値の扱い: 数値が入った文に出典の印があれば、その印が数値の根拠。印が無い文の数値は、根拠の結び付き（fallbackIds。調査の claims）が
 *  あればその根拠の印、無ければ「根拠なし」の印（?）を数値の直後に出す。 */

export type CiteKind = "web" | "paper" | "patent" | "standard" | "news" | "doc";

/** 出典 1 件（チャットの参照文献・調査の根拠の資料のどちらからも作る）。 */
export interface CiteSource {
  /** 本文の印と同じ番号（R12）。調査の根拠の id（e1）でも引ける。 */
  id: string;
  title: string;
  kind: CiteKind;
  url?: string;
  /** 原文の抜き書き */
  excerpt?: string;
  /** 知識の資料（DocumentSheet で開く） */
  docRef?: string;
  noesisRef?: string;
  /** 守る資料（Text Fragment を付けない・抜き書きを URL に入れない） */
  protectedDoc?: boolean;
  /** 抜き書きの、資料本文の中の位置（調査の claims の at） */
  at?: number;
  /** 出典の一覧の中の位置（1 始まり）。DeepResearch の本文の [1]・[1, 3] はこの位置で引く。 */
  n?: number;
  numericIndex?: boolean; // explicit D references never become plain [1] ordinals
}

export type Seg =
  | { t: "text"; s: string }
  | { t: "cite"; ids: string[]; near: string[]; raw: string }
  | { t: "nocite"; num: string; unchecked?: boolean; ids?: string[] };

const ID = "(?:R[0-9A-Za-z]{1,6}|D[1-9][0-9]{0,2})";
/** [R12]・[R1, R3]・[R1、R3]・［R1］。2 つ目以降の R は省ける（[R1, 3]）。 */
const CITE_SRC = citeSrc(false);
/** numeric=true は DeepResearch の [1]・[1, 3]（数字だけ）も印にする。出典の一覧がある本文でだけ使う。 */
function citeSrc(numeric: boolean): string {
  const num = numeric ? `|\\d{1,3}(?:\\s*[,、，・]\\s*\\d{1,3})*` : "";
  return `[\\[［]\\s*(${ID}(?:\\s*[,、，・]\\s*(?:${ID}|\\d{1,3}))*${num})\\s*[\\]］]`;
}
export const CITE_RE = new RegExp(CITE_SRC, "g");

/** 数＋単位。年・月・日・個などは数えない（数値の主張でないことが多い）。長い単位を先に。 */
const UNITS = [
  "パーセント", "万円", "億円", "兆円", "ドル", "dBm", "dB", "µm", "μm", "nm", "mm", "cm", "km", "kg", "mg", "GHz", "MHz", "kHz", "Hz",
  "kWh", "mAh", "Wh", "kW", "mW", "W", "kV", "mV", "V", "mA", "A", "ppm", "ms", "GB", "MB", "TB", "bps", "fps", "rpm", "kPa", "MPa", "Pa",
  "mL", "m", "L", "g", "%", "％", "℃", "°C", "円", "倍", "件", "人", "台", "秒", "分間", "時間", "tok/s",
];
const NUM_SRC = `(?<![\\w.])[+\\-−]?\\d[\\d,]*(?:\\.\\d+)?\\s?(?:${UNITS.map((u) => u.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")).join("|")})(?![A-Za-z])`;

export function numberMatches(text: string): { index: number; text: string }[] {
  const out: { index: number; text: string }[] = [];
  for (const m of text.matchAll(new RegExp(NUM_SRC, "g"))) out.push({ index: m.index ?? 0, text: m[0] });
  return out;
}

/** Match a single explicit family for shorthand; mixed families leave a plain number literal. */
function citationParts(inner: string, numeric: boolean): { ids: string[]; ambiguous: string[] } {
  const parts = inner.split(/[,、，・]/).map(p => p.trim().toUpperCase()).filter(Boolean);
  const bare = numeric && /^\d/.test(parts[0] ?? "");
  const families = new Set(parts.filter(p => /^[DR]/.test(p)).map(p => p[0]));
  const mixed = families.size > 1;
  const prefix = parts[0]?.startsWith("D") ? "D" : "R";
  const ids: string[] = [], ambiguous: string[] = [];
  for (const p of parts) {
    if (!/^\d/.test(p) || bare) ids.push(p);
    else if (mixed) ambiguous.push(p);
    else ids.push(`${prefix}${p}`);
  }
  return { ids: [...new Set(ids)], ambiguous };
}

export function parseCitationIds(inner: string, numeric = false): string[] {
  return citationParts(inner, numeric).ids;
}

/** 本文中の印の一覧（位置つき）。 */
export function citationMatches(text: string, numeric = false): { index: number; end: number; raw: string; ids: string[]; ambiguous: string[] }[] {
  return Array.from(text.matchAll(new RegExp(citeSrc(numeric), "g")), m => {
    const index = m.index ?? 0;
    return { index, end: index + m[0].length, raw: m[0], ...citationParts(m[1], numeric) };
  });
}

/** 文の切れ目（終わりの位置の並び）。句点・？！・改行・「. 」のあとに続く印は、前の文に付ける（「…です。[R1]」）。 */
export function sentenceEnds(text: string, numeric = false): number[] {
  const ends: number[] = [];
  const stop = /[。．！？!?]|\n|(?<!\d)\.(?=\s|$)/g;
  const tail = new RegExp(`^(?:\\s*${citeSrc(numeric)})+`);
  let from = 0;
  for (const m of text.matchAll(stop)) {
    const at = (m.index ?? 0) + m[0].length;
    if (at < from) continue;
    const after = tail.exec(text.slice(at));
    from = at + (after ? after[0].length : 0);
    ends.push(from);
  }
  if (from < text.length) ends.push(text.length);
  return ends;
}

export interface AnnotateOptions {
  /** 数値に印を出すか（出典のある回答・調査だけ）。 */
  numbers: boolean;
  /** 本文中の番号のうち、出典として引けるもの。引けない番号の印は文字のまま。 */
  known: (id: string) => boolean;
  /** 印の無い文の数値の根拠（調査の claims）。あればその印、無ければ「根拠なし」の印。 */
  fallbackIds?: string[];
  /** この本文の外（同じ文の別の部分）に出典の印がある数値の位置か。 */
  numberCited?: (index: number) => boolean;
  /** [1]・[1, 3] の数字だけの印も読む */
  numeric?: boolean;
  /** 根拠はあるが、まだ確かめていない（not_checked）主張の本文。数値には ? でなく「未検証」の印を出す。 */
  unchecked?: boolean;
}

/** 本文（1 つのひとまとまり）を、文字・出典の印・根拠なしの印に分ける。 */
export function annotate(text: string, opt: AnnotateOptions): Seg[] {
  const cites = citationMatches(text, opt.numeric);
  const nums = opt.numbers ? numberMatches(text) : [];
  const ends = sentenceEnds(text, opt.numeric);
  const events: { at: number; end: number; kind: "cite" | "num"; ids?: string[]; ambiguous?: string[]; raw: string }[] = [];
  for (const c of cites) events.push({ at: c.index, end: c.end, kind: "cite", ids: c.ids, ambiguous: c.ambiguous, raw: c.raw });
  const sentenceOf = (pos: number) => { const i = ends.findIndex((e) => pos < e); return i < 0 ? ends.length - 1 : i; };
  const hasCite = new Set(cites.filter((c) => c.ids.some(opt.known)).map((c) => sentenceOf(c.index)));
  for (const n of nums) {
    if (!hasCite.has(sentenceOf(n.index)) && !opt.numberCited?.(n.index)) events.push({ at: n.index, end: n.index + n.text.length, kind: "num", raw: n.text });
  }
  events.sort((a, b) => a.at - b.at);
  const out: Seg[] = [];
  let pos = 0;
  let tight = false;   // 印の直後: 句読点の前の隙間は詰める
  const push = (s: string) => {
    if (tight) s = s.replace(/^\s+(?=[。、．，.,;:!?！？）)」』】])/, "");
    tight = false;
    if (s) out.push({ t: "text", s });
  };
  for (const ev of events) {
    if (ev.at < pos) continue;
    if (ev.kind === "cite") {
      const ids = (ev.ids ?? []).filter(opt.known);
      if (ids.length === 0) continue;               // 引けない印は文字のまま
      push(text.slice(pos, ev.at).replace(/(?<=[\u3000-\u9fff）」』】])[ \t]+$/, ""));
      const si = sentenceOf(ev.at);
      const start = si === 0 ? 0 : ends[si - 1];
      const near = numberMatches(text.slice(start, ev.at)).map((n) => n.text);
      out.push({ t: "cite", ids, near, raw: ev.raw });
      if (ev.ambiguous?.length) out.push({ t: "text", s: ` [${ev.ambiguous.join(", ")}]` });
      pos = ev.end;
      tight = true;
    } else {
      push(text.slice(pos, ev.end));
      pos = ev.end;
      const ids = (opt.fallbackIds ?? []).filter(opt.known);
      if (opt.unchecked) out.push({ t: "nocite", num: ev.raw, unchecked: true, ids });
      else if (ids.length) out.push({ t: "cite", ids, near: [ev.raw], raw: "" });
      else out.push({ t: "nocite", num: ev.raw });
      tight = true;
    }
  }
  push(text.slice(pos));
  return out;
}

/** 抜き書きを、強調する数値の前後に分ける（<mark> にする所）。 */
export function highlightParts(excerpt: string, near: string[]): { s: string; hit: boolean }[] {
  const pats = near.map((n) => {
    const m = /^([+\-−]?\d[\d,]*(?:\.\d+)?)\s?(.*)$/.exec(n.trim());
    if (!m) return "";
    const esc = (t: string) => t.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
    return `${esc(m[1])}\\s?${esc(m[2])}`;
  }).filter(Boolean);
  if (!pats.length) return [{ s: excerpt, hit: false }];
  const re = new RegExp(`(?<![\\d.])(${pats.join("|")})`, "g");
  const out: { s: string; hit: boolean }[] = [];
  let pos = 0;
  for (const m of excerpt.matchAll(re)) {
    const at = m.index ?? 0;
    if (at > pos) out.push({ s: excerpt.slice(pos, at), hit: false });
    out.push({ s: m[0], hit: true });
    pos = at + m[0].length;
  }
  if (pos < excerpt.length) out.push({ s: excerpt.slice(pos), hit: false });
  return out.length ? out : [{ s: excerpt, hit: false }];
}

/** 公開の Web のページへ、抜き書きの該当箇所へ飛ぶ URL（Text Fragment）を付ける。守る資料・Web 以外・URL が無いものには付けない。 */
export function textFragmentUrl(src: CiteSource, near: string[]): string | null {
  if (!src.url || !/^https?:\/\//i.test(src.url)) return null;
  if (src.protectedDoc || !["web", "paper", "news"].includes(src.kind)) return src.url;
  const body = (src.excerpt ?? "").replace(/\s+/g, " ").trim();
  if (!body) return src.url;
  let phrase = "";
  for (const n of near) {
    const i = body.indexOf(n.trim());
    if (i >= 0) { phrase = body.slice(Math.max(0, i - 12), i + n.trim().length + 12); break; }
  }
  if (!phrase) phrase = body.slice(0, 40);
  phrase = phrase.trim().slice(0, 60);
  if (!phrase || src.url.includes("#:~:text=")) return src.url;
  const base = src.url.split("#")[0];
  return `${base}#:~:text=${encodeURIComponent(phrase).replace(/-/g, "%2D")}`;
}

/** 数値の入った 1 つのまとまり（段落・見出し・表の行）で、出典の印が付いた文の範囲。本文を分けた部品（太字など）をまたいで判定する。 */
export function citedRanges(joined: string, known: (id: string) => boolean, numeric = false): [number, number][] {
  const ends = sentenceEnds(joined, numeric);
  const cites = citationMatches(joined, numeric).filter((c) => c.ids.some(known));
  const out: [number, number][] = [];
  let start = 0;
  for (const e of ends) {
    if (cites.some((c) => c.index >= start && c.index < e)) out.push([start, e]);
    start = e;
  }
  return out;
}
