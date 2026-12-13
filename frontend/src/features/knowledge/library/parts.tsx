/** 資料の一覧と文書の詳細で共通に使う小さな部品（分類の札・大分類の札・状態の札・検索語の強調）。 */
import type { ReactNode } from "react";
import { STATUS_LABEL, type LibraryCategory } from "../../../api/knowledge";
import { MATERIALS, MATERIAL_LABEL } from "../../../api/materialKinds";

/** 資料の種類（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査）。探す・資料・入れるが同じ表を読む（api/materialKinds.ts）。 */
export const CATEGORIES: ReadonlyArray<readonly [LibraryCategory, string]> = MATERIALS;
export const CATEGORY_LABEL: Record<string, string> = MATERIAL_LABEL;
/** 大分類（CPC/IPC のセクション）の名前。サーバーの一覧（sections）が届く前にも札を描けるように持つ。 */
export const SECTION_NAME: Record<string, string> = {
  A: "生活必需品", B: "処理操作・運輸", C: "化学・冶金", D: "繊維・紙", E: "固定構造物", F: "機械工学・照明・加熱", G: "物理学", H: "電気",
};
/* 赤は破壊的な操作と重大なエラーだけに使う決まりなので、8 色は赤を避けて選ぶ。 */
const SECTION_TONE: Record<string, string> = {
  A: "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200",
  B: "bg-lime-100 text-lime-800 dark:bg-lime-500/20 dark:text-lime-200",
  C: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200",
  D: "bg-teal-100 text-teal-800 dark:bg-teal-500/20 dark:text-teal-200",
  E: "bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-200",
  F: "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200",
  G: "bg-violet-100 text-violet-800 dark:bg-violet-500/20 dark:text-violet-200",
  H: "bg-fuchsia-100 text-fuchsia-800 dark:bg-fuchsia-500/20 dark:text-fuchsia-200",
};
const CATEGORY_TONE: Record<string, string> = {
  patent: "bg-accent-600/15 text-accent-700 dark:text-accent-300",
  standard: "bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-200",
  paper: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200",
  book: "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200",
  research: "bg-violet-100 text-violet-800 dark:bg-violet-500/20 dark:text-violet-200",
  general: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300",
  lecture: "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200",
  code_ref: "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200",
  benchmark: "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200",
};

/** 大分類の札（A〜H の 1 文字）。分類の無い文書は薄い「–」。 */
export function SectionBadge({ section, withName = false }: { section?: string; withName?: boolean }) {
  const name = section ? SECTION_NAME[section] : "";
  if (!section || !name) {
    return <span aria-label="大分類なし" className="grid h-6 w-6 shrink-0 place-items-center rounded-md bg-zinc-100 text-xs text-zinc-400 dark:bg-zinc-800">–</span>;
  }
  return (
    <span title={`${section} ${name}`} aria-label={`大分類 ${section} ${name}`}
      className={`inline-flex h-6 shrink-0 items-center gap-1 rounded-md text-xs font-bold ${withName ? "px-2" : "w-6 justify-center"} ${SECTION_TONE[section]}`}>
      {section}{withName && <span className="font-medium">{name}</span>}
    </span>
  );
}

export function CategoryBadge({ category }: { category: string }) {
  return <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${CATEGORY_TONE[category] ?? CATEGORY_TONE.general}`}>{CATEGORY_LABEL[category] ?? category}</span>;
}

/** 規格の状態。現行は緑、廃止・旧版は目立たせて注意を促す（赤は使わない）。 */
export function StatusBadge({ status }: { status?: string }) {
  if (!status || status === "unknown") return <span className="text-xs text-zinc-400">—</span>;
  const tone = status === "current" ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200"
    : "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200";
  return <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${tone}`}>{STATUS_LABEL[status] ?? status}</span>;
}

/** 検索語に当たった所を強調する（大文字・小文字は区別しない）。 */
export function Highlight({ text, query }: { text: string; query: string }): ReactNode {
  const terms = query.trim().split(/\s+/).map((t) => t.replace(/^"|"$/g, "")).filter((t) => t && !t.startsWith("-") && t.toLowerCase() !== "or");
  if (terms.length === 0) return text;
  const pattern = new RegExp(`(${terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
  return text.split(pattern).map((part, i) => i % 2 === 1
    ? <mark key={i} className="rounded-sm bg-amber-200/70 px-0.5 text-inherit dark:bg-amber-400/30">{part}</mark> : part);
}
