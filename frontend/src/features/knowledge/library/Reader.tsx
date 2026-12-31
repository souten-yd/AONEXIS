/** 資料の本文を読む（資料の詳細 › 読む › 本文）。2026-12-26 の刷新で、読むことを主役にした（docs/design-knowledge-ux.md §7）。
 *
 *  前は、カードの中の等幅の箱（高さ 60〜75vh の中だけが送れる）に本文を流していた。枠をやめ、読み物の形にした:
 *  - 行の長さは 42rem まで、字の大きさは 4 段（この端末に覚える）。
 *  - 道具の帯（上に付いて残る）: 文書の中を探す（件数・前へ・次へ）／見出しへ移る（本文から見出しを拾えたときだけ）／続きから読む（前に読んだ所を覚えている）。
 *  - 詳細は本文の冒頭（20,000 字）しか持たないので、続きは範囲で取る（60,000 字ずつ。「続きを読む」）。探す・続きからは、要る所まで読み込む。
 *  - 出典の印から来たとき（focus）は、その抜き書きの前後だけを出して印を付ける（前と同じ）。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { knowledgeApi, type DocumentDetail } from "../../../api/knowledge";
import { IconChevronLeft, IconChevronRight, IconSearch, IconX } from "../../../components/icons";

const SIZES = ["text-[14px] leading-[1.85]", "text-[15px] leading-[1.9]", "text-[17px] leading-[1.9]", "text-[19px] leading-[1.9]"];
const SIZE_KEY = "controldeck.reader.size";
const POS_KEY = "controldeck.reader.positions";
const MAX_FIND = 500;         // 当たりを数える上限（それ以上は「500 件以上」）
const LOAD_ALL_LIMIT = 3_000_000;   // 「全部読み込む」で取る上限（字）
const RESUME_MIN = 1500;      // これより先まで読んでいたら「続きから読む」を出す

function readSize(): number { try { const n = Number(localStorage.getItem(SIZE_KEY)); return Number.isInteger(n) && n >= 0 && n < SIZES.length ? n : 1; } catch { return 1; } }
type Positions = Record<string, { o: number; t: number }>;
function readPositions(): Positions { try { return JSON.parse(localStorage.getItem(POS_KEY) ?? "{}") as Positions; } catch { return {}; } }
function savePosition(ref: string, offset: number) {
  try {
    const all = readPositions();
    if (offset < RESUME_MIN) delete all[ref]; else all[ref] = { o: offset, t: Date.now() };
    const kept = Object.entries(all).sort((a, b) => b[1].t - a[1].t).slice(0, 60);      // 新しい 60 件だけ覚える
    localStorage.setItem(POS_KEY, JSON.stringify(Object.fromEntries(kept)));
  } catch { /* 覚えられない環境 */ }
}

/** 見出しらしい行（「1 適用範囲」「3.1 試験の環境」「第 2 章 …」「【課題】」「# 題」）。level は字下げの深さ。 */
export function headingOf(line: string): { level: number; title: string } | null {
  const t = line.trim();
  if (!t || t.length > 60) return null;
  let m = /^(#{1,4})\s+(.+)$/.exec(t);
  if (m) return { level: m[1].length, title: m[2] };
  if (/^第\s*[0-9０-９一二三四五六七八九十百]+\s*[章編部]/.test(t)) return { level: 1, title: t };
  if (/^第\s*[0-9０-９一二三四五六七八九十百]+\s*[節条項]/.test(t)) return { level: 2, title: t };
  if (/^【[^】]{1,30}】$/.test(t)) return { level: 1, title: t.slice(1, -1) };
  m = /^(\d{1,2}(?:\.\d{1,2}){0,3})[\s　]+(\S.*)$/.exec(t);
  if (m && !/[。．.,、]$/.test(t) && !/^\d+$/.test(m[2])) return { level: m[1].split(".").length, title: t };
  return null;
}

interface Line { text: string; start: number; heading: { level: number; title: string } | null }

export function Reader({ doc, focus }: { doc: DocumentDetail; focus?: { quote: string; at?: number } }) {
  const [more, setMore] = useState<string[]>([]);
  const [next, setNext] = useState<number | null>(doc.text_truncated ? doc.text.length : null);
  const [busy, setBusy] = useState(false);
  const [size, setSize] = useState(readSize);
  const [find, setFind] = useState("");
  const [headingQuery, setHeadingQuery] = useState("");
  const [at, setAt] = useState(0);
  const [resume, setResume] = useState<number | null>(() => { const o = readPositions()[doc.ref]?.o ?? 0; return o >= RESUME_MIN ? o : null; });
  const [jump, setJump] = useState<number | null>(null);      // 読み込みを待って移る先（字の位置）
  const root = useRef<HTMLDivElement | null>(null);
  const tools = useRef<HTMLDivElement | null>(null);
  const mark = useRef<HTMLElement | null>(null);
  const total = doc.text_chars ?? doc.text.length;
  const text = more.length ? doc.text + more.join("") : doc.text;
  const state = useRef({ next, text });
  state.current = { next, text };

  // 出典の印から来たとき: 抜き書きの前後だけ（前と同じ）
  const q = focus?.quote.trim() ?? "";
  const hitAt = !q || !doc.text ? -1 : (focus?.at !== undefined && focus.at >= 0 && doc.text.slice(focus.at, focus.at + q.length) === q ? focus.at : doc.text.indexOf(q));
  useEffect(() => { if (hitAt >= 0) mark.current?.scrollIntoView({ block: "center" }); }, [hitAt, doc.ref]);

  /** 続きを 1 回分（60,000 字）取る。until を渡すと、その位置（字）が入るまで（か、上限まで）続けて取る。 */
  const load = async (until?: number) => {
    setBusy(true);
    try {
      for (let guard = 0; guard < 80; guard += 1) {
        const from = state.current.next;
        if (from == null) break;
        const r = await knowledgeApi.textRange(doc.ref, from);
        state.current = { next: r.next, text: state.current.text + r.text };
        setMore((m) => [...m, r.text]); setNext(r.next);
        if (until === undefined || state.current.text.length > until || state.current.text.length >= LOAD_ALL_LIMIT) break;
      }
    } finally { setBusy(false); }
  };

  const lines = useMemo<Line[]>(() => {
    let start = 0;
    return text.split("\n").map((t) => { const line = { text: t, start, heading: headingOf(t) }; start += t.length + 1; return line; });
  }, [text]);
  const toc = useMemo(() => { const h = lines.filter((l) => l.heading); return h.length >= 3 ? h : []; }, [lines]);
  const minLevel = toc.length ? Math.min(...toc.map((l) => l.heading!.level)) : 1;
  // 既に本文から拾った見出し候補だけを端末内で絞る。検索語を送信したり、続きを取得したりしない。
  const headingNeedle = headingQuery.normalize("NFKC").trim().toLocaleLowerCase();
  const shownToc = useMemo(() => headingNeedle
    ? toc.filter((l) => l.heading!.title.normalize("NFKC").toLocaleLowerCase().includes(headingNeedle))
    : toc, [toc, headingNeedle]);

  // 文書の中を探す: 読み込んだ範囲の当たり（大文字・小文字は区別しない）
  const needle = find.trim().toLowerCase();
  const matches = useMemo(() => {
    if (!needle) return [] as number[];
    const hay = text.toLowerCase();
    const out: number[] = [];
    for (let i = hay.indexOf(needle); i >= 0 && out.length <= MAX_FIND; i = hay.indexOf(needle, i + needle.length)) out.push(i);
    return out;
  }, [text, needle]);
  const current = matches.length ? Math.min(at, matches.length - 1) : -1;
  useEffect(() => setAt(0), [needle]);
  useEffect(() => {
    if (current >= 0) root.current?.querySelector("[data-find-current]")?.scrollIntoView({ block: "center" });
  }, [current, needle, matches.length]);

  /** 字の位置の行へ移る（その行が読み込まれていること）。 */
  const scrollToOffset = (offset: number) => {
    const els = root.current?.querySelectorAll<HTMLElement>("[data-o]");
    if (!els?.length) return;
    let lo = 0, hi = els.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (Number(els[mid].dataset.o) <= offset) lo = mid; else hi = mid - 1; }
    // 見出し候補欄で道具の帯が折り返しても、移動先を帯の背後へ隠さない。
    if (tools.current) {
      const top = Number.parseFloat(getComputedStyle(tools.current).top) || 0;
      els[lo].style.scrollMarginTop = `${top + tools.current.offsetHeight + 8}px`;
    }
    els[lo].scrollIntoView({ block: "start" });
  };
  useEffect(() => {      // 読み込みが済んだら、待っていた所へ移る
    if (jump == null || busy) return;
    if (text.length > jump || next == null) { scrollToOffset(jump); setJump(null); }
  }, [jump, busy, text.length, next]); // eslint-disable-line react-hooks/exhaustive-deps
  const goTo = (offset: number) => { setJump(offset); if (text.length <= offset && next != null) void load(offset); };

  // 読んでいる所を覚える（上に見えている行の字の位置）。どの入れ物が送られても拾えるよう capture で聞く
  useEffect(() => {
    if (hitAt >= 0) return;
    let timer = 0;
    const onScroll = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        const els = root.current?.querySelectorAll<HTMLElement>("[data-o]");
        if (!els?.length || !root.current?.isConnected) return;
        let lo = 0, hi = els.length - 1;
        while (lo < hi) { const mid = (lo + hi) >> 1; if (els[mid].getBoundingClientRect().bottom > 130) hi = mid; else lo = mid + 1; }
        if (els[lo].getBoundingClientRect().bottom > 130) savePosition(doc.ref, Number(els[lo].dataset.o));
      }, 400);
    };
    window.addEventListener("scroll", onScroll, true);
    return () => { window.removeEventListener("scroll", onScroll, true); window.clearTimeout(timer); };
  }, [doc.ref, hitAt]);

  const setFont = (n: number) => { const v = Math.max(0, Math.min(SIZES.length - 1, n)); setSize(v); try { localStorage.setItem(SIZE_KEY, String(v)); } catch { /* 覚えられない環境 */ } };
  const tool = "grid h-11 w-11 shrink-0 place-items-center rounded-lg text-zinc-600 hover:bg-zinc-100 disabled:opacity-40 dark:text-zinc-300 dark:hover:bg-zinc-800";
  const prose = `mx-auto max-w-[42rem] whitespace-pre-wrap text-zinc-800 [overflow-wrap:anywhere] dark:text-zinc-200 ${SIZES[size]}`;

  if (hitAt >= 0) {
    return (
      <section data-testid="doc-body" className="space-y-2">
        <p className="mx-auto max-w-[42rem] text-xs text-zinc-500">出典の所の前後を出しています（本文 <span className="num">{total.toLocaleString()}</span> 文字）。</p>
        <div data-testid="doc-focus-body" className={prose}>
          {doc.text.slice(Math.max(0, hitAt - 1500), hitAt)}
          <mark ref={mark} className="rounded bg-amber-200 px-0.5 text-zinc-900 dark:bg-amber-400/80">{doc.text.slice(hitAt, hitAt + q.length)}</mark>
          {doc.text.slice(hitAt + q.length, hitAt + q.length + 1500)}
        </div>
      </section>
    );
  }

  // 当たりを行ごとに分ける
  let mi = 0;
  const renderLine = (line: Line) => {
    const end = line.start + line.text.length;
    while (mi < matches.length && matches[mi] < line.start) mi += 1;
    if (mi >= matches.length || matches[mi] >= end) return line.text;
    const parts: React.ReactNode[] = [];
    let pos = line.start;
    while (mi < matches.length && matches[mi] < end) {
      const m = matches[mi];
      const stop = Math.min(m + needle.length, end);
      parts.push(text.slice(pos, m), <mark key={m} data-find-current={mi === current ? "" : undefined}
        className={`rounded-sm px-0.5 text-inherit ${mi === current ? "bg-amber-400 text-zinc-900 ring-2 ring-amber-500" : "bg-amber-200/70 dark:bg-amber-400/30"}`}>{text.slice(m, stop)}</mark>);
      pos = stop; mi += 1;
    }
    parts.push(text.slice(pos, end));
    return parts;
  };

  return (
    <section data-testid="doc-body" ref={root} className="space-y-3">
      <div ref={tools} data-testid="reader-tools" className={`sticky z-[9] mx-auto flex max-w-[42rem] flex-wrap items-center gap-x-1 gap-y-1 rounded-xl border border-zinc-200 bg-white/95 px-1.5 py-1 shadow-sm backdrop-blur dark:border-zinc-700 dark:bg-zinc-900/95 top-12`}>
        <label className="flex min-h-11 min-w-[9rem] flex-1 items-center gap-1.5 pl-1.5">
          <span aria-hidden className="shrink-0 text-zinc-400"><IconSearch /></span>
          <input type="search" value={find} onChange={(e) => { setFind(e.target.value); setHeadingQuery(""); }} placeholder="文書の中を探す" aria-label="文書の中を探す" enterKeyHint="search" data-testid="reader-find"
            onKeyDown={(e) => { if (e.key === "Enter" && matches.length) { e.preventDefault(); setAt((current + (e.shiftKey ? matches.length - 1 : 1)) % matches.length); } }}
            className="min-w-0 flex-1 bg-transparent py-2 text-base outline-none placeholder:text-zinc-400 sm:text-sm [&::-webkit-search-cancel-button]:hidden" />
        </label>
        {needle && (
          <>
            <span className="num shrink-0 px-1 text-xs text-zinc-500" aria-live="polite" data-testid="reader-find-count">
              {matches.length === 0 ? "0 件" : `${current + 1} / ${matches.length > MAX_FIND ? `${MAX_FIND} 件以上` : matches.length}`}</span>
            <button type="button" className={tool} aria-label="前の当たりへ" disabled={matches.length < 2} onClick={() => setAt((current + matches.length - 1) % matches.length)}><IconChevronLeft className="rotate-90" /></button>
            <button type="button" className={tool} aria-label="次の当たりへ" disabled={matches.length < 2} onClick={() => setAt((current + 1) % matches.length)}><IconChevronRight className="rotate-90" /></button>
            <button type="button" className={tool} aria-label="探すのをやめる" onClick={() => setFind("")}><IconX /></button>
          </>
        )}
        {!needle && (
          <span className="flex shrink-0 items-center" role="group" aria-label="字の大きさ">
            <button type="button" className={`${tool} text-xs`} aria-label="字を小さく" disabled={size === 0} onClick={() => setFont(size - 1)}>A</button>
            <button type="button" className={`${tool} text-lg`} aria-label="字を大きく" disabled={size === SIZES.length - 1} onClick={() => setFont(size + 1)}>A</button>
          </span>
        )}
        {!needle && toc.length > 0 && (
          <div className="flex min-w-0 basis-full flex-wrap items-end gap-x-1 border-t border-zinc-100 px-1.5 pt-1 dark:border-zinc-800">
            <label className="min-w-0 flex-1 text-xs text-zinc-500">
              読込済み本文の見出し候補を絞る
              <input type="search" value={headingQuery} onChange={(e) => setHeadingQuery(e.target.value)}
                placeholder="見出しの名称・番号" data-testid="reader-heading-filter"
                className="mt-1 block min-h-11 w-full min-w-0 rounded-lg border border-zinc-200 bg-transparent px-2 text-base dark:border-zinc-700 sm:text-sm" />
            </label>
            <select aria-label="見出しへ移る" data-testid="reader-toc" value="" disabled={!shownToc.length}
              onChange={(e) => {
                const selected = shownToc.find((l) => String(l.start) === e.target.value);
                if (selected) scrollToOffset(selected.start);
              }}
              className="min-h-11 w-28 max-w-[45%] min-w-0 shrink-0 rounded-lg border-0 bg-transparent px-1 text-sm text-zinc-700 hover:bg-zinc-100 disabled:opacity-50 dark:text-zinc-200 dark:hover:bg-zinc-800">
              <option value="">見出し候補 {shownToc.length} / {toc.length}</option>
              {shownToc.map((l) => <option key={l.start} value={l.start}>{"　".repeat(Math.min(3, l.heading!.level - minLevel))}{l.heading!.title}</option>)}
            </select>
            {shownToc.length === 0 && <p className="basis-full pb-1 text-xs text-zinc-500" role="status">一致する見出し候補はありません。</p>}
          </div>
        )}
      </div>
      {needle && next != null && (
        <p className="mx-auto flex max-w-[42rem] flex-wrap items-center gap-x-2 text-xs text-zinc-500">読み込んだ範囲（{text.length.toLocaleString()} / {total.toLocaleString()} 文字）から探しています。
          <button type="button" className="min-h-9 text-accent-700 underline-offset-2 hover:underline disabled:opacity-50 dark:text-accent-300" disabled={busy} onClick={() => void load(LOAD_ALL_LIMIT)} data-testid="reader-load-all">{busy ? "読み込み中…" : "全部読み込んで探す"}</button>
        </p>
      )}
      {resume !== null && !needle && (
        <p className="mx-auto flex max-w-[42rem] flex-wrap items-center gap-2" data-testid="reader-resume">
          <button type="button" className="inline-flex min-h-11 items-center gap-1 rounded-xl border border-accent-500/50 bg-accent-50 px-3 text-sm font-medium text-accent-800 hover:bg-accent-100 disabled:opacity-50 dark:border-accent-400/40 dark:bg-accent-500/10 dark:text-accent-200"
            disabled={busy} onClick={() => { goTo(resume); setResume(null); }}>続きから読む<span className="num text-xs font-normal">（{Math.min(99, Math.round((resume / Math.max(1, total)) * 100))}% の所）</span></button>
          <button type="button" className="min-h-11 px-2 text-xs text-zinc-500 underline-offset-2 hover:underline" onClick={() => { savePosition(doc.ref, 0); setResume(null); }}>はじめから</button>
        </p>
      )}
      <div className={prose} data-testid="reader-text">
        {lines.map((line) => line.text.trim() === "" ? <span key={line.start} data-o={line.start} className="block h-[0.9em]" />
          : line.heading ? <span key={line.start} data-o={line.start} role="heading" aria-level={Math.min(6, 2 + line.heading.level)} className={`block scroll-mt-28 font-semibold text-zinc-950 dark:text-white ${line.heading.level <= minLevel ? "mt-[1.2em] text-[1.1em]" : "mt-[0.6em]"}`}>{renderLine(line)}</span>
          : <span key={line.start} data-o={line.start} className="block scroll-mt-28">{renderLine(line)}</span>)}
      </div>
      <p className="num mx-auto max-w-[42rem] text-xs text-zinc-400">本文 {total.toLocaleString()} 文字</p>
      {next != null && (
        <button type="button" data-testid="body-more" disabled={busy} onClick={() => void load()}
          className="mx-auto block min-h-11 w-full max-w-[42rem] rounded-lg border border-zinc-300 text-sm hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-800">続きを読む（{text.length.toLocaleString()} / {total.toLocaleString()} 文字）</button>
      )}
    </section>
  );
}
