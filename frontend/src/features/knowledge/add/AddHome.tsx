/** Knowledge ›「入れる」の口（2026-12-26 の刷新。docs/design-knowledge-ux.md §7）。
 *
 *  前は「種類を選ぶ → 置き場所を選ぶ → 取り込みのタブ」の 3 手だった。口を 1 つにした: 貼る（URL・番号・文章）・落とす・選ぶ（ファイル）。
 *  貼った物を判定して、勧める入れ方を 1 つ出す（URL → このページを入れる／このサイトから集める、規格番号 → 規格として登録、
 *  公報番号 → 公報として取得、それ以外 → 文章として入れる）。勧めるだけで、押すまで入れない（規格は利用条件の判定・本は守る資料になるため）。
 *  置き場所は横の選択（前回を覚える）。品質・GPU の専有・サーバーのパスなど細かい指定は、置き場所のシートの「取り込み」（下の入口）。
 *  本・規格・特許は「種類から入れる」の札からも入れる（前の 4 行の入口を残す）。 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../api/client";
import { knowledgeApi, type LibraryCategory } from "../../../api/knowledge";
import { MATERIAL_LABEL } from "../../../api/materialKinds";
import { primaryButtonClass, secondaryButtonClass } from "../../../components/ui";
import { useToasts } from "../../../stores";
import { FetchSheet } from "../../patents/Sources";
import type { Collection } from "../collections";
import { JobProgress } from "../JobProgress";
import { UploadQueue } from "../UploadQueue";
import { AddBookSheet } from "../library/AddBookSheet";
import { AddStandardSheet } from "../library/AddStandardSheet";
import { rememberCollection, rememberedCollection } from "../web/WebCollect";
import { RobotsDeniedNote } from "../web/RobotsDeniedNote";
import { robotsDenied } from "../../../api/webCollector";

export type Guess = { kind: "url"; value: string } | { kind: "standard"; value: string } | { kind: "patent"; value: string } | { kind: "text"; value: string } | null;
const STANDARD = /^(ISO|IEC|JIS|ASTM|EN|IEEE|ANSI|DIN|BS|SAE|UL|MIL|RTCA|DO|AC|ARP|ITU|ETSI|NIST|[A-Z]{2,6}-STD)[\s\-/]*[A-Z]{0,3}[\s\-]*[0-9０-９]/;
const PATENT = /^(特開|特表|特許|特願|再表|再公表|実開|実登|(WO|JP|US|EP|CN|KR|DE|GB|FR)[\s\-]?[0-9０-９]{4})/;
/** 貼った物の種類の見当（勧めるためだけに使う。決めるのは利用者）。 */
export function guessIntake(text: string): Guess {
  const t = text.trim();
  if (!t) return null;
  const single = !t.includes("\n") && t.length <= 80;
  if (single && /^https?:\/\/[^\s/]+\.[^\s]+$/i.test(t)) { try { return { kind: "url", value: new URL(t).href }; } catch { /* 文章として扱う */ } }
  if (single && STANDARD.test(t.toUpperCase())) return { kind: "standard", value: t };
  if (single && PATENT.test(t.toUpperCase())) return { kind: "patent", value: t };
  return { kind: "text", value: t };
}

const GUESS_LINE: Record<NonNullable<Guess>["kind"], string> = {
  url: "Web ページの URL のようです。", standard: "規格の番号のようです。", patent: "公報の番号のようです。", text: "文章として入れられます。",
};
const field = "w-full min-w-0 rounded-xl border border-zinc-300 bg-white px-3 py-2 text-base sm:text-sm dark:border-zinc-700 dark:bg-zinc-900";
const quiet = "min-h-11 rounded-lg px-2 text-sm text-accent-700 underline-offset-2 hover:underline dark:text-accent-300";

export function AddHome({ canEdit, collections, onOpenCollection, onCreate, onBrowse, onCollect }: {
  canEdit: boolean;
  /** 入れられる置き場所（規格・ニュースを除く） */
  collections: Collection[];
  /** 置き場所のシートの「取り込み」を開く（細かい指定） */
  onOpenCollection: (name: string) => void;
  onCreate: () => void;
  onBrowse: (category: LibraryCategory) => void;
  /** 「このサイトから集める」: 下の「Web から集める」へ URL を渡す */
  onCollect: (url: string) => void;
}) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [source, setSource] = useState("");
  const [picked, setPicked] = useState(rememberedCollection());
  const [asBook, setAsBook] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [denied, setDenied] = useState<{ message: string; url: string } | null>(null);   // URL を入れようとして、サイトが bot を断っていた
  const [sheet, setSheet] = useState<{ kind: "book" } | { kind: "standard"; value: string } | { kind: "patent"; value: string } | null>(null);
  const names = collections.map((c) => c.collection);
  const collection = names.includes(picked) ? picked : names[0] ?? "";
  const label = (name: string) => collections.find((c) => c.collection === name)?.label || name;
  const guess = guessIntake(text);
  const refresh = () => { for (const key of ["knowledge", "knowledge-library", "knowledge-search-overview"]) void qc.invalidateQueries({ queryKey: [key] }); };
  const choose = (name: string) => { setPicked(name); rememberCollection(name); };
  const ingest = useMutation({
    mutationFn: (body: { url?: string; text?: string }) =>
      api<{ job_id: string }>(`/knowledge/collections/${encodeURIComponent(collection)}/ingest-jobs`, { method: "POST", json: { source: source.trim(), text: body.text ?? "", url: body.url ?? "", path: "" } }),
    onMutate: () => setDenied(null),
    onSuccess: ({ job_id }) => { rememberCollection(collection); setJobId(job_id); },
    onError: (e, body) => {
      const d = robotsDenied(e);
      if (d && body.url) setDenied({ message: d.message, url: body.url });
      else show(e instanceof Error ? e.message : "取り込みを始められませんでした", "error");
    },
  });
  const busy = ingest.isPending || jobId !== null;
  const needsPlace = !collection;
  const asText = () => ingest.mutate({ text: text.trim() });

  if (!canEdit) {
    return <section aria-label="資料を入れる" data-testid="knowledge-add"><p className="text-sm text-zinc-500">資料を入れる権限がありません。</p></section>;
  }
  return (
    <section aria-label="資料を入れる" data-testid="knowledge-add" className="space-y-3">
      <div data-testid="add-file" className="space-y-3 rounded-2xl border border-zinc-200 bg-white p-3 shadow-sm sm:p-4 dark:border-zinc-800 dark:bg-zinc-900">
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={text.includes("\n") || text.length > 120 ? 6 : 2} aria-label="入れる物（URL・番号・文章）" data-testid="intake-text"
          placeholder="URL・公報や規格の番号・文章を貼る" className={`${field} resize-y`} />
        {guess && (
          <div className="space-y-2 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/50" data-testid="intake-guess" data-kind={guess.kind}>
            <p className="text-sm text-zinc-700 dark:text-zinc-200">{GUESS_LINE[guess.kind]}</p>
            {(guess.kind === "url" || guess.kind === "text") && needsPlace ? (
              <p className="flex flex-wrap items-center gap-2 text-sm text-zinc-500">入れる先の置き場所がまだありません。
                <button type="button" className={secondaryButtonClass} onClick={onCreate}>置き場所を作る</button></p>
            ) : (
              <div className="flex flex-wrap items-center gap-2">
                {guess.kind === "url" && <button type="button" className={primaryButtonClass} disabled={busy} data-testid="intake-go" onClick={() => ingest.mutate({ url: guess.value })}>このページを入れる</button>}
                {guess.kind === "url" && <button type="button" className={secondaryButtonClass} data-testid="intake-collect" onClick={() => { onCollect(guess.value); setText(""); }}>このサイトから集める</button>}
                {guess.kind === "standard" && <button type="button" className={primaryButtonClass} data-testid="intake-go" onClick={() => setSheet({ kind: "standard", value: guess.value })}>規格として登録する</button>}
                {guess.kind === "patent" && <button type="button" className={primaryButtonClass} data-testid="intake-go" onClick={() => setSheet({ kind: "patent", value: guess.value })}>公報として取得する</button>}
                {guess.kind === "text" && <button type="button" className={primaryButtonClass} disabled={busy} data-testid="intake-go" onClick={asText}>文章として入れる</button>}
                {(guess.kind === "standard" || guess.kind === "patent") && !needsPlace && <button type="button" className={quiet} disabled={busy} data-testid="intake-as-text" onClick={asText}>文章として入れる</button>}
              </div>
            )}
            {(guess.kind === "url" || guess.kind === "text") && !needsPlace && (
              <input value={source} onChange={(e) => setSource(e.target.value)} placeholder="出典名（任意）" aria-label="出典名（任意）" className={field} />
            )}
          </div>
        )}
        {denied && guess?.kind === "url" && guess.value === denied.url && <RobotsDeniedNote message={denied.message} url={denied.url} onOpen={() => { onCollect(denied.url); setDenied(null); }} />}
        {jobId && (
          <JobProgress jobId={jobId} onFinished={(job) => {
            setJobId(null);
            if (job.status === "succeeded") {
              const r = job.result as { added_chunks?: number; embedded?: boolean; pdf?: { embedded?: boolean } } | undefined;
              show((r?.embedded ?? r?.pdf?.embedded) === false ? "入れました（埋め込みのサーバーに届かず、意味の検索はまだ使えません。「作り直し」で付けられます）" : `「${label(collection)}」に入れました`);
              setText(""); setSource(""); refresh();
            } else show(job.error || "取り込みに失敗しました", "error");
          }} />
        )}
        <UploadQueue plain accept=".pdf,.epub,.md,.markdown,.txt" disabled={needsPlace && !asBook}
          hint="PDF・EPUB・テキスト（.md・.txt）。複数まとめて選べます"
          start={(up) => up.kind === "epub" || (asBook && up.kind === "pdf") ? knowledgeApi.addBook({ upload_id: up.upload_id }, "")
            : up.kind === "text" ? knowledgeApi.addText(collection, { upload_id: up.upload_id, source: up.name })
            : knowledgeApi.addPdf(collection, { upload_id: up.upload_id }, "")}
          onFinished={({ ok, failed }) => { if (ok > 0) { show(failed ? `${ok} 件を取り込みました（${failed} 件は失敗）` : `${ok} 件を取り込みました`); refresh(); } }} />
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-zinc-100 pt-2 text-sm dark:border-zinc-800">
          {needsPlace ? (
            <span className="flex flex-wrap items-center gap-2 text-zinc-500">置き場所がまだありません。<button type="button" className={quiet} onClick={onCreate}>置き場所を作る</button></span>
          ) : (
            <label className="flex min-w-0 items-center gap-2 text-xs text-zinc-500">置き場所
              <select value={collection} onChange={(e) => choose(e.target.value)} data-testid="intake-collection" aria-label="入れる先の置き場所"
                className="min-h-11 min-w-0 max-w-[14rem] rounded-xl border border-zinc-300 bg-white px-2 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100">
                {collections.map((c) => <option key={c.collection} value={c.collection}>{c.label || c.collection}</option>)}
              </select>
            </label>
          )}
          <label className="flex min-h-11 items-center gap-2 text-xs text-zinc-600 dark:text-zinc-300">
            <input type="checkbox" className="h-4 w-4 accent-accent-600" checked={asBook} onChange={(e) => setAsBook(e.target.checked)} data-testid="intake-as-book" />
            PDF を本として入れる（章ごとに読む・守る資料）
          </label>
          {!needsPlace && <button type="button" className={`${quiet} !text-xs sm:ml-auto`} data-testid="intake-detail" onClick={() => onOpenCollection(collection)}>細かく指定して入れる</button>}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2" data-testid="add-kinds">
        <span className="text-xs text-zinc-500">種類から入れる</span>
        <button type="button" className={`${secondaryButtonClass} !px-3`} data-testid="add-book" title="DRM の無い PDF・EPUB。章ごとに読めます。守る資料として保存し、手元の AI だけで使います" onClick={() => setSheet({ kind: "book" })}>{MATERIAL_LABEL.book}</button>
        <button type="button" className={`${secondaryButtonClass} !px-3`} data-testid="add-standard" title="番号と入手のしかたから、本文を保存できるか・AI に使えるかを判定して登録します" onClick={() => setSheet({ kind: "standard", value: "" })}>{MATERIAL_LABEL.standard}</button>
        <Link to="/patents?tab=docs" className={`${secondaryButtonClass} !px-3`} data-testid="add-patent" title="Patent の「公報」で取得すると、「資料 › 特許」に並びます">{MATERIAL_LABEL.patent}</Link>
        <button type="button" className={`${quiet} ml-auto !text-xs`} onClick={() => onBrowse("general")}>入れた資料を見る ›</button>
      </div>

      {sheet?.kind === "book" && <AddBookSheet onClose={() => setSheet(null)} />}
      {sheet?.kind === "standard" && <AddStandardSheet initialDesignation={sheet.value} onClose={() => setSheet(null)} />}
      {sheet?.kind === "patent" && <FetchSheet initialQuery={sheet.value} onClose={() => setSheet(null)} />}
    </section>
  );
}
