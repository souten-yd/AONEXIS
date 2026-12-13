/** 資料の詳細の「AI の道具」: 訳す・要約する／知識を抜き出す／つながりを見る／AI に分析させる。
 *
 *  2026-12-04 の作り直し（docs/design-knowledge-ux.md。利用者「資料をクリックしたときに表示されるウィンドウがよく分からない」）:
 *  前は、知識エッセンス・知識マップ・知識のつながり・訳す・全文を訳す が、空の説明つきで縦に並んでいた。
 *  ここでは道具を「名前 + 何のためかの 1 行」の行にまとめ、押したものだけを開く（開くまで中身を読みに行かない）。
 *  使えない道具（AI に入力できない資料の訳・抽出・分析、本文の無い資料の訳）は行ごと出さない。
 *  中身は既存の部品（DocTranslate・FullTranslate・EssenceSection・KnowledgeMap・LinkSection）をそのまま使う。 */
import { lazy, Suspense, useState, type ReactNode } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { knowledgeApi, type DocumentDetail } from "../../api/knowledge";
import { IconChevronRight, IconTrash } from "../../components/icons";
import { IconButton, secondaryButtonClass } from "../../components/ui";
import { useAuth, useToasts } from "../../stores";
import { DocTranslate } from "./DocTranslate";
import { EssenceSection } from "./EssenceSection";
import { FullTranslate } from "./FullTranslate";
import { KnowledgeMap } from "./KnowledgeMap";
import { LinkSection } from "./LinkSection";

const MarkdownMessage = lazy(() => import("../workflows/MarkdownMessage"));
export type ToolId = "translate" | "essence" | "links" | "analysis";
/* 中の部品は自分でカードの枠を持つ物がある（訳す・全文を訳す）。道具の欄の中では枠を外して 1 段にする */
const flat = "[&>section]:rounded-none [&>section]:border-0 [&>section]:bg-transparent [&>section]:p-0 [&>section]:shadow-none";

export function DocTools({ doc, onOpen, initial = null }: {
  doc: DocumentDetail;
  /** つながりの図・リンクから別の資料を開く */
  onOpen: (ref: string) => void;
  initial?: ToolId | null;
}) {
  const can = useAuth((s) => s.can);
  const editable = can("workflows.edit");
  // いくつでも開ける（知識のカードから結んで、つながりで確かめる、のように 2 つを行き来するため）
  const [open, setOpen] = useState<ReadonlySet<ToolId>>(new Set(initial ? [initial] : []));
  const toggle = (id: ToolId) => setOpen((cur) => { const next = new Set(cur); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const aiOk = doc.ai_use !== "prohibited";
  const analyses = doc.annotations.filter((a) => !a.kind.startsWith("figure_description"));
  const kinds = Object.keys(doc.analysis_kinds ?? {}).length;
  const tools: { id: ToolId; title: string; hint: string; body: ReactNode; mark?: string }[] = [];
  if (aiOk && editable && doc.text) tools.push({
    id: "translate", title: "訳す・要約する", hint: "全体か選んだ範囲を、日本語に訳す・短くまとめる",
    body: <div className={`space-y-5 ${flat}`}><DocTranslate doc={doc} /><FullTranslate docRef={doc.ref} /></div>,
  });
  if (aiOk) tools.push({
    id: "essence", title: "要点を抜き出す", hint: "課題・原理・効果などを抜き出す。確かめて承認すると、この資料の要点として残る（エキスパートの「探す」の「要点」にも出る）",
    body: <div className="[&>section>h3]:hidden"><EssenceSection key={doc.ref} docRef={doc.ref} aiUse={doc.ai_use} /></div>,
  });
  tools.push({
    id: "links", title: "つながりを見る", hint: "関係する文献と、承認した知識の結び付きを図で見る（AI は使いません）",
    body: <div className="space-y-5"><KnowledgeMap docRef={doc.ref} onOpen={onOpen} /><LinkSection docRef={doc.ref} onOpen={onOpen} /></div>,
  });
  if (aiOk && (analyses.length > 0 || (editable && kinds > 0))) tools.push({
    id: "analysis", title: "AI に分析させる", hint: "要約や請求項の確認を作らせる（AI の推論。確かめてから使う）",
    mark: analyses.length > 0 ? `${analyses.length} 件` : undefined,
    body: <Analyses doc={doc} editable={editable} />,
  });
  return (
    <div className="space-y-2" data-testid="doc-tools">
      <p className="text-xs leading-relaxed text-zinc-500 dark:text-zinc-400" data-testid="doc-tools-note">
        {aiOk ? "AI を使う道具は、この PC のモデルだけで動きます（クラウドへは出しません）。" : "この資料は利用条件により AI に入力できません。使えるのは、AI を使わない道具だけです。"}
      </p>
      <div role="list" className="divide-y divide-zinc-100 overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-sm dark:divide-zinc-800 dark:border-zinc-800 dark:bg-zinc-900">
        {tools.map((t) => (
          <div role="listitem" key={t.id}>
            <button type="button" aria-expanded={open.has(t.id)} data-testid={`doc-tool-${t.id}`} onClick={() => toggle(t.id)}
              className="flex min-h-14 w-full items-center gap-3 px-4 py-2.5 text-left hover:bg-zinc-50 focus-visible:bg-zinc-50 dark:hover:bg-zinc-800/50 dark:focus-visible:bg-zinc-800/50">
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-2 text-sm font-medium">{t.title}{t.mark && <span className="num rounded-full bg-zinc-100 px-2 py-px text-[11px] font-normal text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{t.mark}</span>}</span>
                <span className="mt-0.5 block text-xs leading-snug text-zinc-500 dark:text-zinc-400">{t.hint}</span>
              </span>
              <IconChevronRight aria-hidden className={`shrink-0 text-zinc-400 transition-transform ${open.has(t.id) ? "rotate-90" : ""}`} />
            </button>
            {open.has(t.id) && <div className="border-t border-zinc-100 px-4 py-4 dark:border-zinc-800" data-testid={`doc-tool-panel-${t.id}`}>{t.body}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}

/** AI の分析（要約・請求項の確認など）。作る・確かめる・消す。 */
function Analyses({ doc, editable }: { doc: DocumentDetail; editable: boolean }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const refresh = () => qc.invalidateQueries({ queryKey: ["knowledge-doc", doc.ref] });
  const analyze = useMutation({
    mutationFn: (kind: string) => knowledgeApi.analyze(doc.ref, kind),
    onSuccess: () => { show("ローカルの AI が読んでいます。終わったらここに出ます"); setTimeout(refresh, 15_000); },
    onError: (e) => show(e instanceof Error ? e.message : String(e), "error"),
  });
  const review = useMutation({ mutationFn: ({ id, status }: { id: number; status: string }) => knowledgeApi.reviewAnnotation(doc.ref, id, status), onSuccess: refresh });
  const remove = useMutation({ mutationFn: (id: number) => knowledgeApi.removeAnnotation(doc.ref, id), onSuccess: refresh });
  const analyses = doc.annotations.filter((a) => !a.kind.startsWith("figure_description"));
  return (
    <div className="space-y-2" data-testid="doc-analyses">
      {analyses.map((a) => (
        <details key={a.id} className="rounded-xl bg-zinc-50 p-3 text-sm dark:bg-zinc-800/50">
          <summary className="flex cursor-pointer items-center gap-2 text-xs">
            <span className="flex-1 font-semibold">{doc.analysis_kinds?.[a.kind] ?? a.kind}</span>
            {a.stale && <span className="rounded-full bg-amber-100 px-2 py-0.5 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200">原文が変わった</span>}
            <span className="text-zinc-500">{a.review_status === "checked" ? "確認済み" : a.review_status === "rejected" ? "不採用" : "未確認"}</span>
          </summary>
          <div className="prose prose-sm mt-2 max-w-none dark:prose-invert"><Suspense fallback={null}><MarkdownMessage text={a.content} /></Suspense></div>
          {editable && (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button className={secondaryButtonClass} onClick={() => review.mutate({ id: a.id, status: "checked" })}>確認済みにする</button>
              <button className={secondaryButtonClass} onClick={() => review.mutate({ id: a.id, status: "rejected" })}>不採用</button>
              <IconButton label="分析を削除" onClick={() => remove.mutate(a.id)}><IconTrash /></IconButton>
            </div>
          )}
        </details>
      ))}
      {editable && (
        <div className="flex flex-wrap gap-2">
          {Object.entries(doc.analysis_kinds ?? {}).map(([k, label]) => (
            <button key={k} className={secondaryButtonClass} disabled={analyze.isPending} onClick={() => analyze.mutate(k)}>{label}を作る</button>
          ))}
        </div>
      )}
    </div>
  );
}
