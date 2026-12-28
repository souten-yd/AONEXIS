/** /patents の「公報」: Knowledge の「資料 › 特許」と同じ一覧（同じ部品 Library。種類を特許に固定）。
 *  2026-12-26 の刷新: 前は検索するまで空白で、「資料 › 特許」と別の一覧だった。開いた時点で一覧が出て、絞り込み・選んで消すも同じ。
 *  入れる操作は「公報を入れる」1 つにまとめた（公開データから取得／本文・URL を貼る。取得先のキーはその中）。 */
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { patentsApi } from "../../api/patents";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../../stores";
import { BottomSheet, primaryButtonClass } from "../../components/ui";
import { IconChevronRight, IconPlus } from "../../components/icons";
import { DocumentSheet } from "../knowledge/DocumentSheet";
import { Library } from "../knowledge/library/Library";
import { LibraryDocument } from "../knowledge/library/LibraryDocument";
import { LiteratureSheet } from "./LiteratureSheet";
import { FetchSheet } from "./Sources";

type Adding = "menu" | "fetch" | "paste" | null;

export function PublicationsPanel({ adding, onAdding, split = false, docRef = null, onDoc, onAnalysis }: {
  adding: Adding; onAdding: (next: Adding) => void;
  /** PC（1360px〜）の一覧＋詳細: 左に一覧、右に選んだ公報（?doc=）。選んでいなければ「公報の今」 */
  split?: boolean; docRef?: string | null; onDoc?: (ref: string | null) => void; onAnalysis?: () => void;
}) {
  const can = useAuth((s) => s.can);
  const navigate = useNavigate();
  const [open, setOpen] = useState<string | null>(null);
  const row = "flex min-h-16 w-full items-center gap-3 px-1 py-2 text-left hover:bg-zinc-50 dark:hover:bg-zinc-800/50";
  const item = (title: string, hint: string) => (
    <>
      <span className="min-w-0 flex-1"><span className="block text-sm font-medium">{title}</span><span className="mt-0.5 block text-xs leading-snug text-zinc-500 dark:text-zinc-400">{hint}</span></span>
      <IconChevronRight aria-hidden className="shrink-0 text-zinc-400" />
    </>
  );
  useEffect(() => {      // 一覧＋詳細では、Esc で詳細を閉じる（入力中・シートが開いている間は何もしない）
    if (!split || !docRef) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || document.querySelector(".cd-overlay") || (e.target instanceof HTMLElement && e.target.closest("input, textarea, select, [contenteditable]"))) return;
      onDoc?.(null);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [split, docRef]);
  const library = (
    <Library fixed categories={["patent"]} onCategories={() => {}} onOpen={split && onDoc ? onDoc : setOpen} currentRef={split ? docRef : null}
      onManage={() => onAdding("menu")} onSearchAll={(q) => navigate(`/knowledge?q=${encodeURIComponent(q)}`)}
      emptyText="公報はまだありません。「公報を入れる」で公開データから取得するか、本文・URL を貼って取り込むと、ここに並びます。"
      actions={can("workflows.edit") && (
        <button type="button" className={`${primaryButtonClass} shrink-0 !px-3`} onClick={() => onAdding("menu")} data-testid="patent-add">
          <IconPlus aria-hidden /><span className="max-[379px]:sr-only">公報を入れる</span>
        </button>
      )} />
  );
  return (
    <div data-testid="patent-publications" className={split ? "lx-split flex-1" : undefined}>
      {split ? (
        <>
          <div className="lx-split-list">{library}</div>
          <div className="lx-split-detail" data-testid="patent-doc-detail">
            {docRef ? <LibraryDocument key={docRef} docRef={docRef} onBack={() => onDoc?.(null)} onOpen={(ref) => onDoc?.(ref)} />
              : <PublicationsOverview canAdd={can("workflows.edit")} onAdd={() => onAdding("menu")} onAnalysis={onAnalysis} />}
          </div>
        </>
      ) : library}
      {open && <DocumentSheet docRef={open} onClose={() => setOpen(null)} />}
      {adding === "menu" && (
        <BottomSheet title="公報を入れる" onClose={() => onAdding(null)}>
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800" data-testid="patent-add-menu">
            <li><button type="button" className={row} onClick={() => onAdding("fetch")}>{item("公開データから取得", "検索語で、特許庁などの公開データから公報・論文を取得します")}</button></li>
            <li><button type="button" className={row} onClick={() => onAdding("paste")}>{item("本文・URL を貼って取り込む", "手元の公報・論文の本文か、公報のページの URL から取り込みます")}</button></li>
          </ul>
          {can("settings.manage") && (
            // キーは Settings の「API キー」にまとめた（2026-11-21 利用者「キーを設定の中にまとめて」）
            <Link to="/settings/keys" className="mt-2 inline-flex min-h-11 items-center text-sm text-accent-700 underline-offset-2 hover:underline dark:text-accent-300">取得先のキー（Settings）</Link>
          )}
        </BottomSheet>
      )}
      {adding === "paste" && <LiteratureSheet onClose={() => onAdding(null)} />}
      {adding === "fetch" && <FetchSheet onClose={() => onAdding(null)} />}
    </div>
  );
}

/** 公報の今（PC の一覧＋詳細で、何も選んでいないときの右）。分析と同じ集計（/patents/analytics）を読むだけ。 */
function PublicationsOverview({ canAdd, onAdd, onAnalysis }: { canAdd: boolean; onAdd: () => void; onAnalysis?: () => void }) {
  const { data } = useQuery({ queryKey: ["patents-analytics"], queryFn: patentsApi.analytics, staleTime: 30_000 });
  const n = data?.documents ?? 0;
  const years = data?.by_year ?? [];
  const yearTop = Math.max(1, ...years.map((y) => y.count));
  const rank = (rows: { key: string; count: number }[]) => { const top = Math.max(1, ...rows.map((r) => r.count)); return rows.slice(0, 6).map((r) => ({ ...r, p: r.count / top })); };
  if (data && n === 0) {
    return (
      <div className="lx-empty" data-testid="patent-docs-overview">
        <span className="lx-empty-mark"><IconPlus /></span>
        <p className="lx-empty-t">公報はまだありません</p>
        <p className="lx-empty-d">公開データから取得するか、手元の公報・論文の本文や URL を貼って取り込むと、左に並びます。選ぶと、ここで本文・概要・要点を読めます。</p>
        {canAdd && <div className="lx-empty-acts"><button type="button" className="lx-btn" data-primary="" onClick={onAdd}>公報を入れる</button></div>}
        <ul className="lx-empty-can">
          <li>番号・出願人・言葉で絞り込めます</li>
          <li>取り込んだ公報から、年ごとの件数・出願人・IPC の分析ができます</li>
          <li>案件の「先行文献」から、請求項と照らして登録できます</li>
        </ul>
      </div>
    );
  }
  return (
    <div className="pt-overview" data-testid="patent-docs-overview">
      <div className="pt-overview-main">
        <div className="lx-stat lx-enter" data-size="lg"><span className="k">公報の今</span><span className="v">{n}<small>件の公報</small></span>
          <span className="s">左の一覧から選ぶと、ここに本文・概要・要点が開きます。Esc で閉じます。</span></div>
        {years.length > 0 && (
          <section className="lx-section lx-enter" style={{ "--i": 1 } as React.CSSProperties}>
            <div className="lx-section-h"><h2>年ごとの件数</h2>{onAnalysis && <button type="button" className="lx-section-x lx-more" onClick={onAnalysis}>分析を開く<IconChevronRight /></button>}</div>
            <ol className="pt-years" aria-label={`年ごとの件数: ${years.map((y) => `${y.key}年 ${y.count}件`).join("、")}`}>
              {years.slice(-16).map((y) => <li key={y.key} title={`${y.key} 年: ${y.count} 件`}><i style={{ "--p": y.count / yearTop } as React.CSSProperties} /><span className="num">{y.key.slice(-2)}</span></li>)}
            </ol>
          </section>
        )}
        <section className="lx-section lx-enter" style={{ "--i": 3 } as React.CSSProperties}>
          <div className="lx-section-h"><h2>次の一手</h2></div>
          <div className="pt-next">
            {canAdd && <button type="button" className="lx-row" onClick={onAdd}><IconPlus aria-hidden /><span><b>公報を入れる</b><small>公開データから取得・本文や URL を貼る</small></span><IconChevronRight aria-hidden /></button>}
            {onAnalysis && <button type="button" className="lx-row" onClick={onAnalysis}><IconChevronRight aria-hidden /><span><b>分析を見る</b><small>出願人 × IPC・出願人 × 年・似た公報の地図</small></span><IconChevronRight aria-hidden /></button>}
          </div>
        </section>
      </div>
      <div className="pt-overview-side">
        {[["出願人", data?.applicants ?? []], ["IPC サブクラス", data?.ipc_subclasses ?? []]].map(([title, rows], k) => (rows as { key: string; count: number }[]).length > 0 && (
          <section key={title as string} className="lx-section lx-enter" style={{ "--i": 2 + k } as React.CSSProperties}>
            <div className="lx-section-h"><h2>{title as string}</h2></div>
            <ol className="pt-rank">
              {rank(rows as { key: string; count: number }[]).map((r) => (
                <li key={r.key} title={`${r.key}: ${r.count} 件`}><span className="truncate">{r.key}</span><span className="lx-bar"><i style={{ "--p": r.p } as React.CSSProperties} /></span><span className="num">{r.count}</span></li>
              ))}
            </ol>
          </section>
        ))}
        {data && !data.applicants.length && !data.ipc_subclasses.length && (
          <section className="lx-section"><div className="lx-section-h"><h2>書誌</h2></div>
            <p className="pt-none">公開年・出願人・IPC がまだ読めていません。「分析」の「書誌を読み直す」で読めると、ここに内訳が出ます。</p></section>
        )}
      </div>
    </div>
  );
}
