/** 本の詳細: 章ごとに読む（目次 meta.book.toc から。backend/app/knowledge/chapters.py）。
 *  章を押すと、その範囲の原文・訳（Reader）と、軽量な原本と元のページの見比べ（RebuildView の範囲つき）へ移る。
 *  章ごとの「この章を訳す」は翻訳キューへ範囲（本文の文字位置）で入れる（全文の訳と同じキュー・同じ手元のモデル）。
 *  既定に出すのは章の一覧・章の読み・訳すボタンだけ。節の表示・文字位置・モデルと優先度はエキスパートの中。
 *  購入した本は手元の LLM だけ。クラウドへ出す経路はここに無い。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { knowledgeApi, translateQueueApi, type BookChapter } from "../../../api/knowledge";
import { useAuth } from "../../../stores";
import { Skeleton } from "../../../components/ui";
import { Reader } from "../FullTranslate";
import { RebuildView } from "../RebuildView";
import { Progress, StateBadge, useTranslateQueue } from "../TranslateQueue";

const card = "rounded-2xl border border-zinc-200 bg-white p-4 shadow-sm dark:border-zinc-800 dark:bg-zinc-900";
const heading = "mb-2 text-xs font-semibold text-zinc-500";
const btn = "min-h-11 rounded-lg border border-zinc-300 px-3 text-sm hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-800";

const pageLabel = (c: BookChapter) => (c.first == null ? "" : c.first === c.last ? `p.${c.first}` : `p.${c.first}–${c.last}`);

export function BookChapters({ docRef, hasOriginal, expert }: { docRef: string; hasOriginal: boolean; expert: boolean }) {
  const { data, isLoading, isError } = useQuery({ queryKey: ["knowledge-chapters", docRef], queryFn: () => knowledgeApi.chapters(docRef), staleTime: 60_000 });
  const [open, setOpen] = useState<number | null>(null);
  const [sections, setSections] = useState(false);
  const [headingQuery, setHeadingQuery] = useState("");
  // エキスパートを切り替えた後に、隠した節が自動で開き直さないようにする。
  useEffect(() => { if (!expert) { setSections(false); setOpen(null); } }, [expert]);
  if (isLoading) return <Skeleton className="h-24" />;
  if (isError) return null;
  const all = data?.chapters ?? [];
  if (all.length === 0) return null;                                  // 目次の無い本は章の欄を出さない
  const top = Math.min(...all.map((c) => c.level));
  // 既に表示できる目次だけを絞る。本文・別資料・新しい検索 API へは送らない。
  const candidates = expert && sections ? all : all.filter((c) => c.level === top);
  const normalize = (v: string) => v.normalize("NFKC").trim().toLocaleLowerCase();
  const needle = normalize(headingQuery);
  const shown = needle ? candidates.filter((c) => normalize(c.title).includes(needle)) : candidates;
  const current = shown.find((c) => c.i === open) ?? null;
  return (
    <section className={card} data-testid="book-chapters" aria-label="章ごとに読む">
      <h3 className={heading}>章ごとに読む<span className="num ml-2 font-normal">{shown.length} 件</span></h3>
      <label className="mb-2 block text-xs text-zinc-500">表示中の見出しを絞る
        <input type="search" value={headingQuery} onChange={(e) => { setHeadingQuery(e.target.value); setOpen(null); }} placeholder="章・節の名称"
          className="mt-1 block min-h-11 w-full min-w-0 rounded-lg border border-zinc-300 bg-transparent px-3 text-sm dark:border-zinc-700" />
      </label>
      {needle && shown.length === 0 && <p className="my-2 text-xs text-zinc-500" role="status">一致する見出しはありません。</p>}
      {expert && all.some((c) => c.level > top) && (
        <label className="mb-2 flex min-h-11 items-center gap-2 text-xs text-zinc-500">
          <input type="checkbox" checked={sections} onChange={(e) => { setSections(e.target.checked); setOpen(null); }} />節も表示する
        </label>
      )}
      <ol className="divide-y divide-zinc-100 dark:divide-zinc-800">
        {shown.map((c) => (
          <li key={c.i}>
            <button type="button" onClick={() => setOpen(open === c.i ? null : c.i)} aria-expanded={open === c.i} data-testid="book-chapter"
              style={{ paddingLeft: `${(c.level - top) * 1.25}rem` }}
              className={`flex min-h-11 w-full items-center gap-2 py-1.5 text-left text-sm hover:bg-zinc-50 dark:hover:bg-zinc-800/50 ${open === c.i ? "font-semibold text-accent-700 dark:text-accent-300" : ""}`}>
              <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{c.title}</span>
              <span className="num shrink-0 text-xs text-zinc-500">{pageLabel(c)}</span>
              <span aria-hidden className="shrink-0 text-xs text-zinc-400">{open === c.i ? "閉じる" : "読む ›"}</span>
            </button>
            {open === c.i && current && (
              <ChapterBody key={c.i} docRef={docRef} chapter={current} hasOriginal={hasOriginal} expert={expert} />
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

function ChapterBody({ docRef, chapter, hasOriginal, expert }: { docRef: string; chapter: BookChapter; hasOriginal: boolean; expert: boolean }) {
  const qc = useQueryClient();
  const can = useAuth((s) => s.can)("workflows.edit");
  const range = { start: chapter.start, end: chapter.end };
  const info = useQuery({ queryKey: ["translate-info", docRef], queryFn: () => translateQueueApi.info(docRef) });
  const queue = useTranslateQueue(true);
  const models = useQuery({ queryKey: ["translate-models"], queryFn: translateQueueApi.models, enabled: expert });
  const [model, setModel] = useState("");
  const [error, setError] = useState("");
  const [showText, setShowText] = useState(true);
  const view = useQuery({ queryKey: ["translation-view-n", docRef, range.start, range.end], queryFn: () => translateQueueApi.view(docRef, 0, 1, range), retry: false });
  const mine = (queue.data?.items ?? []).find((i) => i.ref === docRef && i.start === range.start && i.end === range.end && ["queued", "running", "yielded", "paused", "failed"].includes(i.state));
  const add = useMutation({
    mutationFn: () => translateQueueApi.add(docRef, { start: range.start, end: range.end, model: model || undefined }),
    onSuccess: () => { setError(""); void qc.invalidateQueries({ queryKey: ["translate-queue"] }); void qc.invalidateQueries({ queryKey: ["translation-view-n", docRef] }); },
    onError: (e) => setError(e instanceof Error ? e.message : String(e)),
  });
  const d = info.data;
  const canTranslate = Boolean(d?.allowed && d.english);
  const total = view.data?.n ?? 0;
  const translated = view.data?.translated ?? 0;
  return (
    <div className="mb-3 space-y-3 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/40" data-testid="book-chapter-body">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={btn} aria-expanded={showText} onClick={() => setShowText((v) => !v)}>{showText ? "本文をたたむ" : "本文を読む"}</button>
        {canTranslate && can && !mine && (
          <button type="button" className={btn} data-testid="chapter-translate" disabled={add.isPending || (total > 0 && translated >= total)} onClick={() => add.mutate()}>
            {total > 0 && translated >= total ? "この章は訳し終えています" : translated > 0 ? "この章の続きを訳す" : "この章の全文を訳す"}
          </button>
        )}
        {canTranslate && total > 0 && <span className="num text-xs text-zinc-500">訳済み {translated} / {total} 塊</span>}
        {expert && canTranslate && can && !mine && (
          <select aria-label="モデル" value={model} onChange={(e) => setModel(e.target.value)} className="min-h-11 min-w-0 max-w-full rounded-lg border border-zinc-300 bg-transparent px-2 text-sm dark:border-zinc-700">
            <option value="">モデル: Models の選択</option>
            {(models.data?.models ?? []).map((m) => <option key={m.alias} value={m.alias}>{m.alias}</option>)}
          </select>
        )}
      </div>
      {mine && (
        <div data-testid="chapter-translate-live">
          <div className="mb-1 flex items-center gap-2"><StateBadge item={mine} /><span className="text-xs text-zinc-500">{mine.state === "yielded" ? mine.wait_reason : "翻訳のキューで進んでいます"}</span></div>
          <Progress item={mine} />
          {mine.state === "failed" && mine.error && <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">{mine.error}</p>}
        </div>
      )}
      {error && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      {d && !d.allowed && d.reason && <p className="text-xs text-zinc-500">{d.reason}</p>}
      {expert && <p className="num text-[11px] text-zinc-400">本文の位置 {chapter.start.toLocaleString()}–{chapter.end.toLocaleString()}（{chapter.chars.toLocaleString()} 文字）</p>}
      {showText && <Reader docRef={docRef} range={range} className="" />}
      {chapter.first != null && chapter.last != null && (
        <details>
          <summary className="flex min-h-11 cursor-pointer items-center text-sm font-medium">軽量な原本と元のページの見比べ<span className="num ml-2 text-xs font-normal text-zinc-500">{pageLabel(chapter)}</span></summary>
          <RebuildView docRef={docRef} hasOriginal={hasOriginal} showInfo={expert} zoomable={false} initialPage={chapter.first} range={[chapter.first, chapter.last]} className="mt-2" />
        </details>
      )}
    </div>
  );
}
