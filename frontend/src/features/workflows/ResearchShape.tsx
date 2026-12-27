/** 調査の深さと形の画面（設計: docs/design-research-renewal.md §2.1・docs/design-research-shape.md §7）。
 *
 * - 深さ・形の選択（入力欄の下の小さなボタン。メニューの各行に、時間の目安と向く問い。量の内訳はエキスパート）
 * - 報告の上の帯（使った深さと形・勧め・置いた前提を直して調べ直す・次に掘る所）
 * - 表: 並べ替え・不明の印・出典（引用番号とホスト）・抜き書き
 * - つながりの図: つながりの種類・出典・抜き書き・各層の事実
 * - 計画の確認の帯（形を選んで進める・やめる）
 *
 * 表・図・前提はサーバーが作った発言の meta.shape を読むだけで、報告の Markdown を読み直して組み立てない。
 * メニューと抜き書きは、押した指の位置に付けて出す（操作の手本は Claude アプリ）。 */
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { webUrl } from "../../api/machine";
import { createPortal } from "react-dom";
import { RESEARCH_AMOUNTS, RESEARCH_LEVELS, RESEARCH_SHAPES } from "../../api/researchStyles.generated";
import { useExpert } from "../../components/ExpertSwitch";
import { oldChoice, validDepth, type ResearchDepth } from "./assistantMode";
import type { DeepPlanCard, ResearchProgress, ResearchShape, ShapeCell, ShapeChoice, ShapeComparison, ShapeGraph, ShapeValue } from "./chatState";

export type ResearchLevelId = Exclude<ResearchDepth, "auto">;
export type ResearchShapeId = (typeof RESEARCH_SHAPES)[number]["id"];
export const validShape = (value: unknown): ResearchShapeId | undefined => RESEARCH_SHAPES.find((shape) => shape.id === value)?.id;
const nameOf = (list: readonly { id: string; label: string }[], id: string) => list.find((item) => item.id === id)?.label ?? "自動";
export const levelName = (level: string) => nameOf(RESEARCH_LEVELS, level);
/** 深さに結果の形を添える（「しっかり・表」）。 */
const choiceName = (level: string, shape: string) => `${levelName(level)}${shape === "auto" ? "" : `・${nameOf(RESEARCH_SHAPES, shape)}`}`;
/** 使った深さと形・勧める形。前の版の記録（調べ方 style・reason と、勧めの前の名前）は読み替える。 */
function chosen(raw?: ShapeChoice | null): { level: ResearchLevelId; shape: ResearchShapeId; suggested: "" | "table" | "graph" } {
  const old = oldChoice(raw?.style);
  const level = validDepth(raw?.level);
  const suggested = raw?.suggested || (raw?.reason === "suggested" ? "table" : raw?.reason === "suggested_dig" ? "graph" : "");
  return { level: level && level !== "auto" ? level : old.level, shape: validShape(raw?.shape) ?? old.shape,
    suggested: suggested === "table" || suggested === "compare" ? "table" : suggested === "graph" || suggested === "dig" ? "graph" : "" };
}
const SUGGEST_REASON = { table: "複数の対象を並べて比べる問いです。", graph: "仕組み・原理を問う問いです。" };
const SKIPPED: Record<string, string> = {
  protected: "守る資料・秘密の会話のため、外へ探しに行く段は動かしていません。",
  no_web: "情報源に Web が無いため、外へ探しに行く段は動かしていません。",
  no_evidence: "確かめられる資料が見つからず、作れませんでした。",
  no_entities: "並べる対象を確かめられず、表を作れませんでした。",
};

// ---- 指の位置に付けて出す面 ----

type Point = { x: number; y: number };
export const pointOf = (event: { clientX: number; clientY: number; currentTarget: Element }): Point => {
  // キーボードで押したとき（座標 0,0）は、ボタンの中央に出す
  if (event.clientX || event.clientY) return { x: event.clientX, y: event.clientY };
  const rect = event.currentTarget.getBoundingClientRect();
  return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
};

/** 見えている範囲（position:fixed の座標）。iPhone の WebView は innerHeight と fixed の基準がずれ、殻が縮むことがある
 *  （PlusMenu と同じ測り方: fixed の探り要素と、cd-keyboard-fit の --cd-app-top / --cd-app-height）。 */
function visibleArea() {
  const probe = document.createElement("div");
  probe.style.cssText = "position:fixed;inset:0;visibility:hidden;pointer-events:none";
  document.body.appendChild(probe);
  const rect = probe.getBoundingClientRect();
  probe.remove();
  const root = document.documentElement;
  const fit = root.classList.contains("cd-keyboard-fit");
  const appTop = fit ? parseFloat(root.style.getPropertyValue("--cd-app-top")) || 0 : 0;
  const appHeight = fit ? parseFloat(root.style.getPropertyValue("--cd-app-height")) || rect.height - appTop : rect.height;
  // offsetX/Y: client 座標（指・要素の rect）から fixed の left/top へ直す量
  return { top: appTop, bottom: Math.min(rect.height, appTop + appHeight), width: rect.width, offsetX: rect.left, offsetY: rect.top };
}

export function FingerPopover({ at, onClose, label, role = "dialog", width = 288, children }: {
  at: Point; onClose: () => void; label: string; role?: "dialog" | "menu"; width?: number; children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number; maxHeight: number; width: number } | null>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useLayoutEffect(() => {
    const area = visibleArea();
    const w = Math.min(width, area.width - 16);
    const room = area.bottom - area.top - 16;
    const height = Math.min(ref.current?.offsetHeight ?? 0, room);
    const x = at.x - area.offsetX, y = at.y - area.offsetY;
    // 指の下に入れば下、入らなければ上。どちらにも入らなければ見えている範囲に収めて中をスクロールする
    let top = y + 14 + height <= area.bottom - 8 ? y + 14 : y - 14 - height;
    top = Math.max(area.top + 8, Math.min(top, area.bottom - 8 - height));
    const left = Math.max(8, Math.min(x - w / 2, area.width - w - 8));
    setPos({ left, top, maxHeight: room, width: w });
  }, [at.x, at.y, width]);
  useEffect(() => {
    const onClose = () => closeRef.current();
    const outside = (event: Event) => { if (!ref.current?.contains(event.target as Node)) onClose(); };
    const key = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("pointerdown", outside, true);
    // 開いた直後のスクロール（押した所が見える位置へ動く分）では閉じない
    const opened = performance.now();
    const scrolled = (event: Event) => { if (performance.now() - opened > 300) outside(event); };
    window.addEventListener("scroll", scrolled, true);
    window.addEventListener("keydown", key);
    window.addEventListener("resize", onClose);
    window.visualViewport?.addEventListener("resize", onClose);
    ref.current?.querySelector<HTMLElement>("[data-autofocus]")?.focus({ preventScroll: true });
    return () => {
      window.removeEventListener("pointerdown", outside, true);
      window.removeEventListener("scroll", scrolled, true);
      window.removeEventListener("keydown", key);
      window.removeEventListener("resize", onClose);
      window.visualViewport?.removeEventListener("resize", onClose);
    };
  }, []);
  return createPortal(
    <div ref={ref} role={role} aria-label={label} data-finger-popover
      style={{ position: "fixed", left: pos?.left ?? 0, top: pos?.top ?? 0, width: pos?.width ?? width, maxWidth: "calc(100vw - 16px)", maxHeight: pos?.maxHeight, visibility: pos ? "visible" : "hidden" }}
      className="z-[70] overflow-y-auto overscroll-contain rounded-2xl border border-zinc-200 bg-white p-1.5 text-sm text-zinc-800 shadow-xl dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100">
      {children}
    </div>, document.body);
}

// ---- 深さ・形の選択 ----

interface Choice<T extends string> { id: T; name: string; note: string; detail?: string }
const japanese = () => navigator.language.toLowerCase().startsWith("ja");
/** 形の選び先。detail は、いまの深さでの量（エキスパートの表示）。 */
export const shapeChoices = (level: ResearchLevelId): Choice<ResearchShapeId>[] => RESEARCH_SHAPES.map((item) =>
  ({ id: item.id, name: item.label, note: japanese() ? item.note : item.noteEn, detail: RESEARCH_AMOUNTS[`${level}/${item.id}`] }));
/** 深さの選び先。now: 自動のとき、いまの問いで選ばれる深さ（分かるときだけ）。 */
export const depthChoices = (now: string | undefined, shape: ResearchShapeId): Choice<ResearchDepth>[] => [
  { id: "auto", name: now ? `自動（${levelName(now)}）` : "自動", note: "問いを読んで、さっとかしっかりを選びます" },
  ...RESEARCH_LEVELS.map((item) => ({ id: item.id, name: item.label, note: japanese() ? item.note : item.noteEn, detail: RESEARCH_AMOUNTS[`${item.id}/${shape}`] })),
];

/** 1 つを選ぶボタンとメニュー（調べる深さ・結果の形）。各行に、時間の目安と向く問いを 1 行で出す。
 *  more: メニューの下に足す行（押すとメニューを閉じる）。 */
export function ChoicePicker<T extends string>({ kind, label, title, value, choices, onChange, recommended, more, large }: {
  kind: "depth" | "shape"; label: string; title: string; value: T; choices: Choice<T>[]; onChange: (id: T) => void;
  recommended?: string; more?: { name: string; note: string; onSelect: () => void }; large?: boolean;
}) {
  const [at, setAt] = useState<Point | null>(null);
  const expert = useExpert();
  const current = choices.find((choice) => choice.id === value) ?? choices[0];
  const pick = (action: () => void) => { setAt(null); action(); };
  const row = "flex min-h-11 w-full items-start gap-2 rounded-xl px-2.5 py-2 text-left transition-colors hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/50 dark:hover:bg-white/[0.06]";
  return (
    <>
      <button type="button" data-research-choice={kind} data-value={value} aria-haspopup="menu" aria-expanded={!!at}
        aria-label={`${title}: ${current.name}（押すと選べます）`} onClick={(event) => setAt(at ? null : pointOf(event))}
        className={`flex min-w-0 items-center gap-0.5 whitespace-nowrap rounded-lg border border-zinc-300 bg-white text-zinc-700 outline-none focus-visible:border-accent-500 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 ${large ? "min-h-11 px-2.5 text-xs" : "h-7 px-1.5 text-[11px]"}`}>
        <span className="shrink-0 text-zinc-500">{label}</span>
        <span className="min-w-0 truncate font-medium">{current.name}</span>
        <span aria-hidden className="shrink-0 text-zinc-400">▾</span>
      </button>
      {at && (
        <FingerPopover at={at} onClose={() => setAt(null)} label={`${title}の選択`} role="menu" width={320}>
          {choices.map((choice) => {
            const on = choice.id === current.id;
            return (
              <button key={choice.id} type="button" role="menuitemradio" aria-checked={on} data-choice={choice.id} {...(on ? { "data-autofocus": true } : {})}
                onClick={() => pick(() => onChange(choice.id))} className={`${row} ${on ? "bg-accent-50 dark:bg-accent-950/40" : ""}`}>
                <span aria-hidden className={`mt-0.5 w-4 shrink-0 text-accent-600 dark:text-accent-400 ${on ? "" : "invisible"}`}>✓</span>
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-center gap-x-1.5 font-medium leading-5">{choice.name}
                    {recommended === choice.id && <span className="rounded bg-accent-100 px-1 text-[10px] font-semibold text-accent-700 dark:bg-accent-950/60 dark:text-accent-300">おすすめ</span>}
                  </span>
                  <span data-choice-note className="block text-xs leading-4 text-zinc-600 dark:text-zinc-300">{choice.note}</span>
                  {expert && choice.detail && <span data-choice-detail className="mt-0.5 block text-[11px] leading-4 text-zinc-500 dark:text-zinc-400">{choice.detail}</span>}
                </span>
              </button>
            );
          })}
          {more && (
            <button type="button" role="menuitem" data-choice-more onClick={() => pick(more.onSelect)} className={`${row} mt-1 border-t border-zinc-200 dark:border-zinc-700`}>
              <span aria-hidden className="w-4 shrink-0" />
              <span className="min-w-0 flex-1">
                <span className="block font-medium leading-5">{more.name}</span>
                <span className="block text-xs leading-4 text-zinc-600 dark:text-zinc-300">{more.note}</span>
              </span>
            </button>
          )}
        </FingerPopover>
      )}
    </>
  );
}

// ---- 進捗の中の深さと形（計画ができた時点の知らせ） ----

/** level が空なら、調べる深さは今の選択（自動ならサーバーの既定）のまま。 */
export type Rerun = (opts: { query?: string; level?: ResearchLevelId; shape?: ResearchShapeId; assumptions?: string[] }) => void;

function SuggestLine({ suggested, onPick, action = "で調べ直す", waiting }: { suggested: "" | "table" | "graph"; onPick?: () => void; action?: string; waiting?: boolean }) {
  if (!suggested) return null;
  const name = nameOf(RESEARCH_SHAPES, suggested);
  return (
    <p data-shape-suggest={suggested} className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs leading-5 text-zinc-700 dark:text-zinc-200">
      <span className="min-w-0">{SUGGEST_REASON[suggested]}「{name}」が向いています。{waiting ? "止めるか、終わった後に調べ直せます。" : ""}</span>
      {onPick && (
        <button type="button" onClick={onPick}
          className="min-h-9 shrink-0 rounded-lg border border-accent-300 px-2.5 text-xs font-medium text-accent-700 hover:bg-accent-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:border-accent-700 dark:text-accent-300 dark:hover:bg-accent-950/40">
          「{name}」{action}
        </button>
      )}
    </p>
  );
}

/** 進捗カードの中の 1 行。調査の途中は勧めを言葉で見せ、止めた後は調べ直すボタンを出す。 */
export function LiveChoiceLine({ events = [], streaming, onRerun }: { events?: readonly ResearchProgress[]; streaming?: boolean; onRerun?: Rerun }) {
  const raw = [...events].reverse().find((event) => event.phase === "style")?.details?.style as ShapeChoice | undefined;
  if (!raw || (typeof raw.level !== "string" && typeof raw.style !== "string")) return null;
  const { level, shape, suggested } = chosen(raw);
  return (
    <div data-research-live={`${level}/${shape}`} className="mt-1 text-[11px] text-zinc-600 dark:text-zinc-300">
      <span>深さ: <span className="font-medium">{choiceName(level, shape)}</span></span>
      <SuggestLine suggested={suggested} waiting={streaming} onPick={!streaming && onRerun && suggested ? () => onRerun({ level, shape: suggested }) : undefined} />
    </div>
  );
}

// ---- 報告の上の帯（深さと形・勧め・前提） ----

function AssumptionEditor({ initial, onSubmit, onCancel }: { initial: string[]; onSubmit: (items: string[]) => void; onCancel: () => void }) {
  const [items, setItems] = useState<string[]>(initial.length ? initial : [""]);
  const cleaned = items.map((x) => x.trim()).filter(Boolean);
  const changed = cleaned.join("\n") !== initial.join("\n");
  return (
    <form data-assumption-editor className="mt-2 space-y-1.5" onSubmit={(event) => { event.preventDefault(); if (cleaned.length && changed) onSubmit(cleaned); }}>
      {items.map((item, i) => (
        <div key={i} className="flex min-w-0 items-center gap-1">
          <input value={item} maxLength={200} aria-label={`前提 ${i + 1}`} onChange={(event) => setItems(items.map((x, j) => (j === i ? event.target.value : x)))}
            className="min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 py-2 text-base outline-none focus:border-accent-500 dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm" />
          <button type="button" aria-label={`前提 ${i + 1} を外す`} onClick={() => setItems(items.filter((_, j) => j !== i))}
            className="grid h-11 w-9 shrink-0 place-items-center rounded-lg text-zinc-500 hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:hover:bg-zinc-800">✕</button>
        </div>
      ))}
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        {items.length < 5 && (
          <button type="button" onClick={() => setItems([...items, ""])} className="min-h-9 rounded-lg px-2 text-xs text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">＋ 前提を足す</button>
        )}
        <span className="flex-1" />
        <button type="button" onClick={onCancel} className="min-h-9 rounded-lg px-2.5 text-xs text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">やめる</button>
        <button type="submit" disabled={!cleaned.length || !changed}
          className="min-h-9 rounded-lg bg-accent-600 px-3 text-xs font-medium text-white hover:bg-accent-700 disabled:bg-zinc-200 disabled:text-zinc-400 dark:disabled:bg-zinc-800 dark:disabled:text-zinc-600">この前提で調べ直す</button>
      </div>
      <p className="text-[11px] leading-4 text-zinc-500">同じ問いを、直した前提でもう一度調べます（数分かかります）。</p>
    </form>
  );
}

export function ShapeStrip({ shape, onRerun }: { shape: ResearchShape; onRerun?: Rerun }) {
  const expert = useExpert();
  const [editing, setEditing] = useState(false);
  const used = chosen(shape);
  const made = Boolean(shape.comparison || shape.graph);
  const skipped = used.shape === "table" && !shape.comparison ? shape.skipped?.compare
    : (used.shape === "graph" || (used.level === "thorough" && used.shape === "auto")) && !shape.graph ? shape.skipped?.dig : "";
  return (
    <section aria-label="調べた深さと形" data-research-shape={`${used.level}/${used.shape}`} className="my-1 w-full min-w-0 max-w-xl rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        <span className="text-zinc-500">深さ</span>
        <span className="font-semibold">{choiceName(used.level, used.shape)}</span>
        {shape.assumptions.length > 0 && <span className="text-zinc-500">· 置いた前提 {shape.assumptions.length} 件</span>}
        <span className="flex-1" />
        {shape.assumptions.length > 0 && onRerun && !editing && (
          <button type="button" data-assumption-edit onClick={() => setEditing(true)}
            className="min-h-9 shrink-0 rounded-lg border border-zinc-300 px-2.5 text-xs font-medium text-zinc-700 hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:border-zinc-600 dark:text-zinc-200 dark:hover:bg-zinc-800">
            前提を直して調べ直す
          </button>
        )}
      </div>
      {expert && shape.detail && <p data-shape-detail className="mt-0.5 text-[11px] text-zinc-500">{shape.detail}</p>}
      {skipped && <p data-shape-skipped className="mt-1 text-xs text-amber-700 dark:text-amber-300">{SKIPPED[skipped] ?? "この形の段は完了できませんでした。"}{expert ? `（${skipped}）` : ""}</p>}
      {!made && used.suggested && <SuggestLine suggested={used.suggested} onPick={onRerun ? () => onRerun({ query: shape.query, level: used.level, shape: used.suggested || "auto" }) : undefined} />}
      {onRerun && !!shape.next?.length && (
        <details data-shape-next className="mt-1.5 border-t border-zinc-200 pt-0.5 dark:border-zinc-700">
          <summary className="min-h-11 cursor-pointer content-center text-xs text-zinc-600 dark:text-zinc-300">次に掘る所 {shape.next.length} 件（選ぶと「{choiceName("thorough", "graph")}」で調べます）</summary>
          <ul className="mt-0.5">
            {shape.next.map((question) => (
              <li key={question}>
                <button type="button" data-dig-next onClick={() => onRerun({ query: question, level: "thorough", shape: "graph" })}
                  className="min-h-11 w-full rounded-lg px-1.5 py-1.5 text-left text-xs leading-5 text-accent-700 [overflow-wrap:anywhere] hover:bg-accent-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:text-accent-300 dark:hover:bg-accent-950/40">{question}</button>
              </li>
            ))}
          </ul>
        </details>
      )}
      {editing && onRerun && (
        <AssumptionEditor initial={shape.assumptions} onCancel={() => setEditing(false)}
          onSubmit={(items) => { setEditing(false); onRerun({ query: shape.query, level: used.level, shape: used.shape, assumptions: items }); }} />
      )}
    </section>
  );
}

// ---- 比べる（表） ----

const numberOf = (cell: ShapeCell | undefined): number | null => {
  if (!cell || cell.unknown) return null;
  const match = /-?\d+(?:\.\d+)?/.exec(cell.value.replace(/[,，]/g, ""));
  return match ? Number(match[0]) : null;
};
/** 値の無いマスに出す言葉。前の版の記録は、理由（note）があっても「不明」と出す長い文なので、短い物だけを使う。 */
const noteOf = (cell: ShapeCell | undefined) => (cell?.unknown && cell.note === "資料に見当たらず" ? cell.note : "不明");
const CiteLink = ({ cite }: { cite: { ref: string; host: string; url: string } }) => (webUrl(cite.url) ? (
  <a href={cite.url} target="_blank" rel="noreferrer" className="inline-flex min-h-9 max-w-full items-center gap-1 text-xs text-accent-600 hover:underline dark:text-accent-400">
    {cite.ref && <span className="shrink-0 rounded bg-accent-100 px-1 font-mono text-[10px] font-semibold text-accent-700 dark:bg-accent-950/60 dark:text-accent-300">{cite.ref}</span>}
    <span className="min-w-0 truncate">{cite.host || cite.url}</span>
  </a>
) : cite.ref ? <span className="font-mono text-xs text-zinc-500">[{cite.ref}]</span> : null);
const withUnit = (cell: ShapeValue) => (cell.unit && !cell.value.endsWith(cell.unit) ? `${cell.value}${cell.unit}` : cell.value);
const Quote = ({ text }: { text: string }) => (text ? (
  <blockquote className="mt-1 border-l-2 border-zinc-300 pl-2 text-xs leading-5 text-zinc-600 [overflow-wrap:anywhere] dark:border-zinc-600 dark:text-zinc-300">「{text}」</blockquote>
) : null);

export function ComparisonTable({ table }: { table: ShapeComparison }) {
  const expert = useExpert();
  const [sort, setSort] = useState<{ attr: string; desc: boolean } | null>(null);
  const [open, setOpen] = useState<{ at: Point; row: string; attr: string } | null>(null);
  const sortId = useId();
  const attrs = table.attributes;
  /** 項目ごとのいちばん良い値（大きいほど良い・小さいほど良いの項目で、数が 2 つ以上あるとき）。 */
  const best = useMemo(() => {
    const out = new Map<string, number>();
    for (const a of attrs) {
      if (a.compare !== "higher_better" && a.compare !== "lower_better") continue;
      const values = table.rows.map((r) => numberOf(r.cells[a.name])).filter((v): v is number => v !== null);
      if (values.length >= 2 && new Set(values).size > 1) out.set(a.name, a.compare === "higher_better" ? Math.max(...values) : Math.min(...values));
    }
    return out;
  }, [attrs, table.rows]);
  const rows = useMemo(() => {
    if (!sort) return table.rows;
    const text = attrs.find((a) => a.name === sort.attr)?.compare === "text";
    return [...table.rows].sort((x, y) => {
      const a = x.cells[sort.attr], b = y.cells[sort.attr];
      const ua = !a || a.unknown, ub = !b || b.unknown;
      if (ua || ub) return Number(ua) - Number(ub);     // 不明はいつも最後
      const na = text ? null : numberOf(a), nb = text ? null : numberOf(b);
      const order = na !== null && nb !== null ? na - nb : a.value.localeCompare(b.value, "ja");
      return sort.desc ? -order : order;
    });
  }, [sort, table.rows, attrs]);
  /** 見出しを押すたびに: 良い順（小さいほど良い項目は小さい順）→ 逆 → 元の順。 */
  const cycle = (name: string) => {
    const first = attrs.find((a) => a.name === name)?.compare !== "lower_better" && attrs.find((a) => a.name === name)?.compare !== "text";
    setSort((cur) => (cur?.attr !== name ? { attr: name, desc: first } : cur.desc === first ? { attr: name, desc: !first } : null));
  };
  const picked = open ? { row: table.rows.find((r) => r.name === open.row), attr: attrs.find((a) => a.name === open.attr) } : null;
  const cell = picked?.row?.cells[open!.attr];
  return (
    <section aria-label="比べる（表）" data-research-table className="my-2 min-w-0 max-w-full">
      <div className="mb-1 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        <span className="text-zinc-500">対象 {table.rows.length} · 項目 {attrs.length}</span>
        {table.unknown > 0 && (
          <span data-table-unknown title="資料の本文で確かめられなかった値は、作らずに空けています"
            className="rounded border border-dashed border-zinc-400 px-1 text-[11px] text-zinc-600 dark:border-zinc-500 dark:text-zinc-300">不明 {table.unknown}/{table.total}</span>
        )}
        <span className="flex-1" />
        <label htmlFor={sortId} className="text-zinc-500">並べ替え</label>
        <select id={sortId} value={sort ? `${sort.attr}\n${sort.desc ? "d" : "a"}` : ""}
          onChange={(event) => { const [attr, dir] = event.target.value.split("\n"); setSort(attr ? { attr, desc: dir === "d" } : null); }}
          className="h-9 max-w-[11rem] rounded-lg border border-zinc-300 bg-white px-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900">
          <option value="">元の順</option>
          {attrs.flatMap((a) => (a.compare === "text"
            ? [<option key={a.name} value={`${a.name}\na`}>{a.name}</option>]
            : [<option key={`${a.name}d`} value={`${a.name}\nd`}>{a.name}（大きい順）</option>, <option key={`${a.name}a`} value={`${a.name}\na`}>{a.name}（小さい順）</option>]))}
        </select>
      </div>
      <div data-table-scroll className="max-w-full overflow-x-auto rounded-xl border border-zinc-200 dark:border-zinc-700">
        <table className="w-max min-w-full border-collapse text-left text-xs">
          <thead>
            <tr className="bg-zinc-50 dark:bg-zinc-800/60">
              <th scope="col" className="sticky left-0 z-10 max-w-[7.5rem] bg-zinc-50 px-2 py-1 font-semibold dark:bg-zinc-800">対象</th>
              {attrs.map((a) => {
                const on = sort?.attr === a.name;
                return (
                  <th key={a.name} scope="col" aria-sort={on ? (sort!.desc ? "descending" : "ascending") : "none"} className="p-0 font-semibold">
                    <button type="button" onClick={() => cycle(a.name)} title="押すと並べ替えます"
                      className="flex min-h-11 w-full items-center gap-1 whitespace-nowrap px-2 text-left hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent-500/50 dark:hover:bg-zinc-700/60">
                      <span>{a.name}{a.unit ? <span className="font-normal text-zinc-500">（{a.unit}）</span> : null}</span>
                      <span aria-hidden className={`text-[10px] ${on ? "text-accent-600 dark:text-accent-400" : "text-zinc-300 dark:text-zinc-600"}`}>{on ? (sort!.desc ? "▼" : "▲") : "↕"}</span>
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.name} data-table-row={row.name} className="border-t border-zinc-200 dark:border-zinc-700">
                <th scope="row" className="sticky left-0 z-10 max-w-[7.5rem] bg-white px-2 py-1 align-middle font-medium [overflow-wrap:anywhere] dark:bg-zinc-900">{row.name}</th>
                {attrs.map((a) => {
                  const c = row.cells[a.name];
                  const unknown = !c || c.unknown;
                  const top = !unknown && best.has(a.name) && numberOf(c) === best.get(a.name);
                  return (
                    <td key={a.name} className="p-0 align-middle">
                      <button type="button" data-table-cell={unknown ? "unknown" : "known"}
                        aria-label={unknown ? `${row.name} の ${a.name}: ${noteOf(c)}` : `${row.name} の ${a.name}: ${c.value}${c.unit}（押すと抜き書きと出典）`}
                        onClick={(event) => setOpen({ at: pointOf(event), row: row.name, attr: a.name })}
                        className="flex min-h-11 w-full max-w-[14rem] items-center gap-1 px-2 py-1 text-left hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent-500/50 dark:hover:bg-zinc-800">
                        {unknown ? (
                          <span className="rounded border border-dashed border-zinc-300 px-1 text-zinc-400 dark:border-zinc-600 dark:text-zinc-500">{noteOf(c)}</span>
                        ) : (
                          <>
                            <span className={`min-w-0 [overflow-wrap:anywhere] ${top ? "font-semibold text-accent-700 dark:text-accent-300" : ""}`}>{c.value}{c.unit && !c.value.endsWith(c.unit) ? <span className="ml-0.5 font-normal text-zinc-500">{c.unit}</span> : null}
                              {c.more?.map((other, i) => <span key={i} data-cell-more className="block font-normal text-zinc-600 dark:text-zinc-300">{withUnit(other)}</span>)}</span>
                            {top && <span className="sr-only">（この項目でいちばん良い値）</span>}
                            {c.ref && <span className="shrink-0 rounded bg-accent-100 px-1 font-mono text-[10px] font-semibold leading-4 text-accent-700 dark:bg-accent-950/60 dark:text-accent-300">{c.ref}</span>}
                          </>
                        )}
                      </button>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-1 text-[11px] leading-4 text-zinc-500">値を押すと、抜き書きと出典が出ます。{best.size > 0 ? "色の付いた値は、その項目でいちばん良い値です。" : ""}</p>
      {open && picked?.row && picked.attr && (
        <FingerPopover at={open.at} onClose={() => setOpen(null)} label={`${open.row} の ${open.attr}`}>
          <div data-cell-detail className="px-2 py-1.5">
            <p className="text-xs text-zinc-500">{open.row} · {open.attr}</p>
            {!cell || cell.unknown ? (
              <p className="mt-1 text-sm leading-6">{noteOf(cell)}<span className="mt-1 block text-xs leading-5 text-zinc-500">資料の本文で確かめられませんでした。値は作らずに空けています。</span></p>
            ) : (
              <>
                {[cell, ...(cell.more ?? [])].map((one, i) => (
                  <div key={i} className={i ? "mt-2 border-t border-zinc-200 pt-1.5 dark:border-zinc-700" : ""}>
                    <p className="mt-0.5 text-base font-semibold [overflow-wrap:anywhere]">{one.value}{one.unit && !one.value.endsWith(one.unit) ? <span className="ml-1 text-sm font-normal text-zinc-500">{one.unit}</span> : null}</p>
                    {one.as_of && <p className="text-xs text-zinc-500">時点: {one.as_of}</p>}
                    <Quote text={one.quote} />
                    <div className="mt-1"><CiteLink cite={one} /></div>
                  </div>
                ))}
                {expert && <p className="text-[11px] text-zinc-500">比べ方: {picked.attr.compare}</p>}
              </>
            )}
          </div>
        </FingerPopover>
      )}
    </section>
  );
}

// ---- 根っこまで（つながり） ----

type GraphNode = ShapeGraph["nodes"][number];

function ConceptRow({ node, kids, childrenOf }: { node: GraphNode; kids: GraphNode[]; childrenOf: (name: string) => GraphNode[] }) {
  const [open, setOpen] = useState(false);
  const link = node.link;
  // つながりの無い言葉（根までたどれなかった固まりの中心）は、札も「出典未確認」も出さない
  const dashed = !!link && !link.supported;
  return (
    <li data-concept={node.name} className="min-w-0">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}
        className="flex min-h-11 w-full min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 rounded-lg px-1.5 py-1 text-left hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/50 dark:hover:bg-zinc-800">
        {link && (
          <span data-concept-relation={link.relation} className={`shrink-0 rounded-full border px-1.5 text-[11px] leading-5 ${dashed ? "border-dashed border-zinc-400 text-zinc-500 dark:border-zinc-500" : "border-accent-300 text-accent-700 dark:border-accent-700 dark:text-accent-300"}`}>{link.label} ↓</span>
        )}
        <span className="min-w-0 text-sm font-medium [overflow-wrap:anywhere]">{node.name}</span>
        {link?.supported && link.ref && <span className="shrink-0 rounded bg-accent-100 px-1 font-mono text-[10px] font-semibold leading-4 text-accent-700 dark:bg-accent-950/60 dark:text-accent-300">{link.ref}</span>}
        {link?.supported && link.host && <span className="min-w-0 truncate text-[11px] text-zinc-500">{link.host}</span>}
        {dashed && <span data-concept-unsupported className="shrink-0 text-[11px] text-zinc-500">出典未確認</span>}
        <span aria-hidden className="ml-auto shrink-0 text-[10px] text-zinc-400">{open ? "▲" : "▼"}</span>
      </button>
      {open && (
        <div data-concept-detail className="mb-1 ml-1.5 min-w-0 space-y-1.5 rounded-lg bg-zinc-50 px-2.5 py-2 text-xs leading-5 dark:bg-zinc-800/50">
          {link && (
            <div>
              <p className="font-medium">{link.sentence}</p>
              {link.explanation && <p className="text-zinc-700 dark:text-zinc-200">{link.explanation}</p>}
              {link.supported ? <><Quote text={link.quote} /><CiteLink cite={link} /></>
                : <p className="text-zinc-500">このつながりは、根拠となる抜き書きを資料の本文で確かめられませんでした。</p>}
            </div>
          )}
          {node.facts.map((fact, i) => (
            <div key={i} data-concept-fact={fact.kind}>
              <p><span className="mr-1 rounded bg-zinc-200 px-1 text-[10px] text-zinc-600 dark:bg-zinc-700 dark:text-zinc-300">{fact.label}</span>{fact.text}</p>
              <Quote text={fact.quote} />
              <CiteLink cite={fact} />
            </div>
          ))}
        </div>
      )}
      {kids.length > 0 && (
        <ul className="ml-3 min-w-0 border-l border-zinc-200 pl-1.5 dark:border-zinc-700">
          {kids.map((kid) => <ConceptRow key={kid.name} node={kid} kids={childrenOf(kid.name)} childrenOf={childrenOf} />)}
        </ul>
      )}
    </li>
  );
}

export function ConceptGraph({ graph }: { graph: ShapeGraph }) {
  const names = new Set(graph.nodes.map((n) => n.name));
  const childrenOf = (name: string) => graph.nodes.filter((n) => n.parent === name);
  // 親が図に無い概念（親が落ちた 2 段目）は、根の下に置いて失わない
  const top = graph.nodes.filter((n) => n.parent === graph.root || !names.has(n.parent));
  const unsupported = graph.nodes.filter((n) => n.link && !n.link.supported).length;
  return (
    <section aria-label="つながり" data-research-graph className="my-2 min-w-0 max-w-2xl rounded-xl border border-zinc-200 px-2 py-2 dark:border-zinc-700">
      <p className="px-1.5 text-sm font-semibold [overflow-wrap:anywhere]">{graph.root}</p>
      <ul className="ml-1.5 mt-0.5 min-w-0 border-l border-zinc-200 pl-1.5 dark:border-zinc-700">
        {top.map((node) => <ConceptRow key={node.name} node={node} kids={childrenOf(node.name)} childrenOf={childrenOf} />)}
      </ul>
      <p className="mt-1 px-1.5 text-[11px] leading-4 text-zinc-500">
        上から下へつながりをたどります。札は、上の言葉から見た、下の言葉の役割です。押すと、説明・抜き書き・出典が開きます。
        {unsupported > 0 ? ` 点線の札（${unsupported} 件）は、出典を確かめられなかったつながりです。` : ""}
      </p>
    </section>
  );
}

// ---- 報告の本文の中へ、表とつながりをその場で差し込む ----

export type ShapeSegment = { kind: "md"; text: string } | { kind: "table" } | { kind: "graph" };
const TABLE_HEAD = "## 比べる（表）";
const GRAPH_HEAD = "## 根っこまで（つながり）";
const GRAPH_LISTS = "### つなぎ目の説明";

/** 報告の Markdown を、表（Markdown の表の所）とつながり（つなぎ目・各層の箇条書きの所）で区切る。
 *  節が見つからなければ区切らない（表・図は本文の後ろに出す）。Mermaid の図と用途別のおすすめは本文のまま。 */
export function splitShape(text: string, shape: ResearchShape | undefined): ShapeSegment[] {
  const cuts: { from: number; to: number; kind: "table" | "graph" }[] = [];
  if (shape?.comparison) {
    const head = text.indexOf(TABLE_HEAD);
    const match = head >= 0 ? /\n\n((?:\|[^\n]*(?:\n|$))+)/.exec(text.slice(head)) : null;
    if (match && match.index === TABLE_HEAD.length) cuts.push({ from: head + match.index + 2, to: head + match.index + match[0].length, kind: "table" });
  }
  if (shape?.graph) {
    const head = text.indexOf(GRAPH_HEAD);
    const lists = head >= 0 ? text.indexOf(GRAPH_LISTS, head) : -1;
    if (lists >= 0) {
      const next = text.indexOf("\n## ", lists);
      cuts.push({ from: lists, to: next >= 0 ? next + 1 : text.length, kind: "graph" });
    }
  }
  cuts.sort((a, b) => a.from - b.from);
  const out: ShapeSegment[] = [];
  let at = 0;
  for (const cut of cuts) {
    if (cut.from < at) continue;
    if (cut.from > at) out.push({ kind: "md", text: text.slice(at, cut.from) });
    out.push({ kind: cut.kind });
    at = cut.to;
  }
  if (at < text.length) out.push({ kind: "md", text: text.slice(at) });
  if (shape?.comparison && !cuts.some((c) => c.kind === "table")) out.push({ kind: "table" });
  if (shape?.graph && !cuts.some((c) => c.kind === "graph")) out.push({ kind: "graph" });
  return out;
}

// ---- 計画の確認（形を選んで進める） ----

export function PlanConfirmBar({ plan, onGo, onCancel }: { plan: DeepPlanCard; onGo: (shape: ResearchShapeId) => void; onCancel: () => void }) {
  const expert = useExpert();
  // 深さは計画のまま。形だけは、計画を読んでから選び直せる（勧めは印で見せるだけ）
  const planned = chosen(plan.style);
  const [shape, setShape] = useState<ResearchShapeId>(planned.shape);
  return (
    <section aria-label="計画の確認" data-plan-confirm className="my-1 w-full min-w-0 max-w-xl rounded-xl border border-accent-200 bg-accent-50/40 px-3 py-2 dark:border-accent-800 dark:bg-accent-950/20">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1.5">
        <span className="text-xs"><span className="text-zinc-500">深さ </span><span className="font-semibold">{levelName(planned.level)}</span></span>
        <ChoicePicker kind="shape" label="形" title="結果の形" value={shape} choices={shapeChoices(planned.level)} onChange={setShape} recommended={planned.suggested || undefined} large />
        <span className="ml-auto flex items-center gap-x-2">
          <button type="button" onClick={onCancel} className="min-h-11 rounded-lg px-3 text-xs text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">やめる</button>
          <button type="button" data-plan-go onClick={() => onGo(shape)}
            className="min-h-11 rounded-lg bg-accent-600 px-3.5 text-sm font-medium text-white hover:bg-accent-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40">この計画で進める</button>
        </span>
      </div>
      {planned.suggested && shape !== planned.suggested && <SuggestLine suggested={planned.suggested} action="にする" onPick={() => setShape(planned.suggested || "auto")} />}
      <p className="mt-1 text-[11px] leading-4 text-zinc-500">計画や前提を直すときは、直す内容を入力欄に書いて送ってください。</p>
      {expert && plan.plan?.shape && <p className="text-[11px] text-zinc-500">計画が読んだ問いの形: {plan.plan.shape}</p>}
    </section>
  );
}
