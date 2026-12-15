/** 回答・レポート・調査の出典の印（[R12]）と数値の根拠の印。押すと根拠の小窓（スマホは下からのシート、PC は中央の小さな窓）。
 *  部品は 1 つ: チャット（MarkdownMessage の remark 変換）と調査の画面（CitedText）が同じ印・同じ小窓・同じ移動を使う。
 *  - 小窓: 出典の題名・種類・原文の抜き書き（該当の数値を強調）・「出典へ移動」・「一覧の項目へ」。
 *  - 出典へ移動: 知識の資料なら資料の画面の該当箇所（抜き書きに印）、Web は Text Fragment つきで新しいタブ、Noesis の記事は記事の画面。
 *  - 守る資料の抜き書きは URL に入れない（Text Fragment は公開の Web にだけ。扱いの判定はサーバーの policy_sheet が付けた protected を読むだけ）。 */
import { createContext, lazy, Suspense, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { BottomSheet } from "../../components/ui";
import { annotate, citedRanges, highlightParts, textFragmentUrl, type CiteKind, type CiteSource, type Seg } from "./citations";

const DocumentSheet = lazy(() => import("./DocumentSheet").then((m) => ({ default: m.DocumentSheet })));

export const KIND_LABEL: Record<CiteKind, string> = { web: "Web", paper: "論文", patent: "特許", standard: "規格", news: "ニュース", doc: "資料" };

interface Ctx {
  has: (id: string) => boolean;
  /** 根拠のない数値に ? を出すか */
  numbers: boolean;
  /** 本文の [1]・[1, 3]（数字だけ）も印にするか */
  numeric: boolean;
  openCite: (ids: string[], near: string[]) => void;
  openNoCite: (num: string, unchecked?: boolean, ids?: string[]) => void;
}
const CitationContext = createContext<Ctx | null>(null);
export const useCitations = () => useContext(CitationContext);

type Sheet = { ids: string[]; near: string[] } | { none: string; unchecked?: boolean; ids?: string[] };

/** 出典の一覧（sources）を持つ範囲。印は、この範囲の中でだけ押せる。 */
export function CitationProvider({ sources, onJumpList, numbers = true, numeric = true, children }: {
  sources: CiteSource[];
  numbers?: boolean;
  /** [1]・[1, 3] の数字を、一覧の n 番目の出典として印にする（DeepResearch の本文）。出典の一覧がある範囲だけ。 */
  numeric?: boolean;
  /** 下の出典の一覧の項目へ移動（スクロールして一瞬強調）。無ければボタンを出さない。 */
  onJumpList?: (id: string) => void;
  children: ReactNode;
}) {
  const byId = useMemo(() => new Map(sources.map((s) => [s.id.toUpperCase(), s])), [sources]);
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [doc, setDoc] = useState<{ docRef: string; quote: string; at?: number } | null>(null);
  const navigate = useNavigate();
  const byN = useMemo(() => new Map(sources.flatMap((s, i) => s.numericIndex === false ? [] : [[s.n ?? i + 1, s] as const])), [sources]);
  const lookup = useCallback((id: string): CiteSource | undefined => byId.get(id.toUpperCase()) ?? (numeric && /^\d+$/.test(id) ? byN.get(Number(id)) : undefined), [byId, byN, numeric]);
  const has = useCallback((id: string) => lookup(id) !== undefined, [lookup]);
  const ctx = useMemo<Ctx>(() => ({
    has, numbers, numeric,
    openCite: (ids, near) => setSheet({ ids, near }),
    openNoCite: (num, unchecked, ids) => setSheet({ none: num, unchecked, ids }),
  }), [has, numbers, numeric]);
  const go = (src: CiteSource, near: string[]) => {
    setSheet(null);
    if (src.docRef) { setDoc({ docRef: src.docRef, quote: src.excerpt ?? "", at: src.at }); return; }
    if (src.kind === "news" && src.noesisRef && /^\d+$/.test(src.noesisRef)) { navigate(`/news/read/${src.noesisRef}`); return; }
    const url = textFragmentUrl(src, near);
    if (url) window.open(url, "_blank", "noopener,noreferrer");
  };
  const canGo = (s: CiteSource) => Boolean(s.docRef || s.url || (s.kind === "news" && s.noesisRef && /^\d+$/.test(s.noesisRef)));
  const cards = (ids: string[], near: string[]) => (
    ids.map((id) => {
      const s = lookup(id);
      if (!s) return null;
      return (
        <section key={id} className="rounded-xl border border-zinc-200 p-3 text-sm dark:border-zinc-700" data-testid="cite-card">
          <p className="flex flex-wrap items-center gap-1.5">
            <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] font-medium dark:bg-zinc-800" data-testid="cite-kind">{KIND_LABEL[s.kind]}</span>
            <span className="num font-mono text-xs text-zinc-500">{s.id}</span>
            {s.protectedDoc && <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] text-amber-800 dark:bg-amber-500/20 dark:text-amber-200">守る資料</span>}
          </p>
          <p className="mt-1 font-medium leading-snug [overflow-wrap:anywhere]">{s.title || s.url || s.id}</p>
          {s.excerpt ? (
            <blockquote className="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap border-l-2 border-zinc-300 pl-2 text-xs leading-relaxed text-zinc-700 [overflow-wrap:anywhere] dark:border-zinc-600 dark:text-zinc-300" data-testid="cite-excerpt">
              {highlightParts(s.excerpt, near).map((p, i) => p.hit
                ? <mark key={i} className="rounded bg-amber-200 px-0.5 text-zinc-900 dark:bg-amber-400/80">{p.s}</mark> : <span key={i}>{p.s}</span>)}
            </blockquote>
          ) : <p className="mt-2 text-xs text-zinc-500">原文の抜き書きは保存されていません。</p>}
          <div className="mt-2 flex flex-wrap gap-2">
            {canGo(s) && (
              <button type="button" data-testid="cite-go" onClick={() => go(s, near)}
                className="min-h-11 rounded-lg bg-accent-600 px-3 text-sm font-medium text-white hover:bg-accent-700">出典へ移動</button>
            )}
            {onJumpList && (
              <button type="button" data-testid="cite-list" onClick={() => { setSheet(null); window.setTimeout(() => onJumpList(s.id), 80); }}
                className="min-h-11 rounded-lg border border-zinc-300 px-3 text-sm hover:bg-zinc-50 dark:border-zinc-600 dark:hover:bg-zinc-800">一覧の項目へ</button>
            )}
          </div>
        </section>
      );
    })
  );
  return (
    <CitationContext.Provider value={ctx}>
      {children}
      {sheet && "near" in sheet && (
        <BottomSheet title={`出典 ${sheet.ids.join(", ")}`} onClose={() => setSheet(null)}>
          <div className="space-y-3 pb-3" data-testid="cite-sheet">
            {cards(sheet.ids, sheet.near)}
          </div>
        </BottomSheet>
      )}
      {sheet && "none" in sheet && (
        <BottomSheet title={sheet.unchecked ? "未検証の数値" : "根拠なしの数値"} onClose={() => setSheet(null)}>
          <div className="space-y-3 pb-3">
            <p className="text-sm leading-relaxed" data-testid={sheet.unchecked ? "cite-unchecked" : "cite-none"}>
              <span className="num font-semibold">{sheet.none}</span>{sheet.unchecked
                ? " はまだ確かめていません。下の出典は結び付いていますが、数値が出典の通りかは検証されていません。"
                : " の根拠は見つかっていません。この数値は、出典で確かめられていません。"}
            </p>
            {sheet.unchecked && sheet.ids && cards(sheet.ids, [sheet.none])}
          </div>
        </BottomSheet>
      )}
      {doc && <Suspense fallback={null}><DocumentSheet docRef={doc.docRef} focus={{ quote: doc.quote, at: doc.at }} onClose={() => setDoc(null)} /></Suspense>}
    </CitationContext.Provider>
  );
}

/** 押せる大きさは 24px 以上（見た目の印は小さく、押せる枠だけ広げる）。 */
const hit = "relative -mr-0.5 ml-0.5 inline-flex h-6 min-w-6 -my-1.5 items-center justify-center align-baseline focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/50 rounded";

export function CiteMark({ ids, near }: { ids: string[]; near: string[] }) {
  const c = useCitations();
  if (!c) return <span>[{ids.join(", ")}]</span>;
  return (
    <button type="button" data-testid="cite-mark" aria-label={`出典 ${ids.join(", ")}`} className={hit} onClick={() => c.openCite(ids, near)}>
      <span className="num -translate-y-1 rounded bg-accent-100 px-1 text-[10px] font-semibold leading-4 text-accent-700 dark:bg-accent-950/60 dark:text-accent-300">{ids.join(",")}</span>
    </button>
  );
}

export function NoCiteMark({ num, unchecked, ids }: { num: string; unchecked?: boolean; ids?: string[] }) {
  const c = useCitations();
  if (!c) return null;
  if (unchecked) {
    return (
      <button type="button" data-testid="unchecked-mark" aria-label={`未検証 ${num}`} className={hit} onClick={() => c.openNoCite(num, true, ids)}>
        <span aria-hidden className="-translate-y-1 rounded border border-dashed border-zinc-400 px-[3px] text-[9px] font-semibold leading-[14px] text-zinc-500 dark:border-zinc-500 dark:text-zinc-400">未</span>
      </button>
    );
  }
  return (
    <button type="button" data-testid="nocite-mark" aria-label={`根拠なし ${num}`} className={hit} onClick={() => c.openNoCite(num)}>
      <span aria-hidden className="-translate-y-1 rounded-full bg-zinc-200 px-[5px] text-[9px] font-semibold leading-4 text-zinc-500 dark:bg-zinc-700 dark:text-zinc-400">?</span>
    </button>
  );
}

function renderSegs(segs: Seg[]): ReactNode[] {
  return segs.map((g, i) => g.t === "text" ? <span key={i}>{g.s}</span>
    : g.t === "cite" ? <CiteMark key={i} ids={g.ids} near={g.near} /> : <NoCiteMark key={i} num={g.num} unchecked={g.unchecked} ids={g.ids} />);
}

/** 調査の画面などの文字（Markdown でない文）。根拠の結び付き（fallbackIds）があれば、印の無い数値にもその根拠の印を付ける。 */
export function CitedText({ text, fallbackIds, unchecked }: { text: string; fallbackIds?: string[]; unchecked?: boolean }) {
  const c = useCitations();
  if (!c) return <>{text}</>;
  return <>{renderSegs(annotate(text, { numbers: true, known: c.has, fallbackIds, numeric: c.numeric, unchecked }))}</>;
}

// ---- Markdown の変換（remark）。MarkdownMessage が使う ----

interface MNode { type: string; value?: string; children?: MNode[]; data?: Record<string, unknown> }
const SKIP = new Set(["code", "inlineCode", "math", "inlineMath", "link", "linkReference", "definition", "html", "image"]);
const BLOCK = new Set(["paragraph", "heading", "tableRow"]);

function collectText(node: MNode, out: MNode[]) {
  if (node.type === "text") { out.push(node); return; }
  if (SKIP.has(node.type) || !node.children) return;
  for (const ch of node.children) collectText(ch, out);
}

function toNodes(segs: Seg[]): MNode[] {
  return segs.map((g): MNode => {
    if (g.t === "text") return { type: "text", value: g.s };
    if (g.t === "cite") return { type: "citeMark", children: [{ type: "text", value: g.raw || g.ids.join(",") }], data: { hName: "cite-mark", hProperties: { dataIds: g.ids.join(","), dataNear: g.near.join("|") } } };
    return { type: "nociteMark", children: [{ type: "text", value: "?" }], data: { hName: "nocite-mark", hProperties: { dataNum: g.num, ...(g.unchecked ? { dataUnchecked: "1", dataIds: (g.ids ?? []).join(",") } : {}) } } };
  });
}

/** react-markdown の remarkPlugins へ。本文の [R12] を印にし、(出典のある回答で) 根拠のない数値に ? を付ける。 */
export function remarkCitations(opt: { known: (id: string) => boolean; numbers: boolean; numeric?: boolean }) {
  const walk = (node: MNode) => {
    if (!node.children || SKIP.has(node.type)) return;
    if (BLOCK.has(node.type)) {
      const texts: MNode[] = [];
      collectText(node, texts);
      const joined = texts.map((t) => t.value ?? "").join("\u0000");
      const ranges = citedRanges(joined, opt.known, opt.numeric);
      let off = 0;
      const replace = new Map<MNode, MNode[]>();
      for (const t of texts) {
        const base = off;
        off += (t.value ?? "").length + 1;
        const segs = annotate(t.value ?? "", {
          numbers: opt.numbers, known: opt.known, numeric: opt.numeric,
          numberCited: (i) => ranges.some(([a, b]) => base + i >= a && base + i < b),
        });
        if (segs.length > 1 || segs[0]?.t !== "text") replace.set(t, toNodes(segs));
      }
      const apply = (n: MNode) => {
        if (!n.children || SKIP.has(n.type)) return;
        n.children = n.children.flatMap((ch) => replace.get(ch) ?? (apply(ch), [ch]));
      };
      apply(node);
      return;
    }
    for (const ch of node.children) walk(ch);
  };
  return () => (tree: MNode) => walk(tree);
}

/** 「一覧の項目へ」: 下の出典の一覧を開き、項目へスクロールして一瞬強調する。 */
export function flashListItem(root: HTMLElement | null, id: string) {
  if (!root) return;
  const details = root.closest("details") ?? root.querySelector("details");
  if (details) details.open = true;
  const item = (root.querySelector(`[data-cite-id="${CSS.escape(id.toUpperCase())}"]`) as HTMLElement | null);
  if (!item) return;
  item.scrollIntoView({ block: "center", behavior: "smooth" });
  item.classList.add("cite-flash");
  window.setTimeout(() => item.classList.remove("cite-flash"), 1800);
}
