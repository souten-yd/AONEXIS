/** Knowledge のページ。入口は利用者のしたいことの 3 つ（2026-12-04 の作り直し・2026-12-26 の刷新。docs/design-knowledge-ux.md）:
 *  - 探す（features/knowledge/search）: 言葉で探す窓はここだけ。すべて・資料・ニュース（資料は 1 本のチップで種類を選ぶ）と Noesis。何も探していないときは入口。
 *  - 資料（features/knowledge/library）: 種類（探すと同じチップ）ごとの一覧から選んで読む。資料の詳細（読む・概要・要点・AI の道具）。整理（選んで消す・ごみ箱）もここ。
 *  - 入れる: 口は 1 つ（features/knowledge/add/AddHome。貼る・落とす・選ぶ）→ Web から集める（features/knowledge/web/WebCollect）→ 置き場所（コレクション）の管理。作り直しはエキスパート。
 *  - 翻訳: 全文の翻訳のキューに何かあるときだけ出す（進み具合・要対応）。
 *  旧 URL は移す: ?tab=cross → 探すのエキスパートの「要点」（切なら資料）、?tab=standards → 資料の規格、?tab=collections&view=manage → 入れる。
 *  資料の種類は ?cat=（カンマ区切りで複数・無し／all は全部）。語彙は api/materialKinds.ts の 1 か所。 */
import { lazy, Suspense, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../stores";
import { EmptyState, IconButton, SegmentedTabs, Skeleton } from "../components/ui";
import { IconPlus } from "../components/icons";
import { PageHeader } from "../components/PageHeader";
import { SearchHome } from "../features/knowledge/search/SearchHome";
import { WebCollect } from "../features/knowledge/web/WebCollect";
import { AddHome } from "../features/knowledge/add/AddHome";
import { CollectionSheet, CreateSheet } from "../features/knowledge/CollectionSheet";
import { useCollections } from "../features/knowledge/collections";
import { RebuildSheet } from "../features/knowledge/RebuildSheet";
import { ExpertSwitch, useExpert } from "../components/ExpertSwitch";
import { CollectionGroups } from "../features/knowledge/CollectionGroups";
import { DeleteCollection } from "../features/knowledge/DeleteCollection";
import { TrashSheet } from "../features/knowledge/library/DeleteDocs";
import { Library } from "../features/knowledge/library/Library";
import { LibraryDocument } from "../features/knowledge/library/LibraryDocument";
import { TranslateQueue, useTranslateQueue } from "../features/knowledge/TranslateQueue";
import { useMediaQuery } from "../hooks/useMediaQuery";
import type { LibraryCategory } from "../api/knowledge";
import { parseMaterials } from "../api/materialKinds";

/** 書庫の今（PC の脇の列・一覧＋詳細のまとめ）。携帯では使わないので、最初に読む JS に入れない。 */
const KnowledgeOverview = lazy(() => import("../features/knowledge/KnowledgeOverview").then((m) => ({ default: m.KnowledgeOverview })));

type Tab = "find" | "collections" | "add" | "translate";
/** ?cat= の読み書き。無し・all は資料の全部（最初に開くと全部の種類を並べる。特許だけから始めると、ほかの種類を見るのに 2 回押していた 2026-12-13）・複数はカンマ区切り。 */
const readCategories = (value: string | null): LibraryCategory[] => (value === null || value === "all" ? [] : parseMaterials(value));
const writeCategories = (cats: readonly LibraryCategory[]): string | null => (cats.join(",") || null);

const MODE_LABEL: Record<string, string> = { vector: "ベクトル", fulltext: "全文", hybrid: "ハイブリッド" };

export default function KnowledgePage() {
  const qc = useQueryClient();
  const can = useAuth((s) => s.can);
  const [creating, setCreating] = useState(false);
  const [openName, setOpenName] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  // 開いている場所（タブ・分類・文書）は URL に持つ（戻るボタンで一覧へ戻れる・番号から直接開ける）
  const [params, setParams] = useSearchParams();
  const rawTab = params.get("tab");
  const legacyManage = rawTab === "collections" && params.get("view") === "manage";
  const tab: Tab = rawTab === "add" || legacyManage ? "add" : rawTab === "collections" || rawTab === "standards" ? "collections" : rawTab === "translate" ? "translate" : "find";
  const categories: LibraryCategory[] = rawTab === "standards" ? ["standard"] : readCategories(params.get("cat"));
  const docRef = tab === "collections" ? params.get("doc") : null;
  const manage = tab === "add";
  const expert = useExpert();
  const patch = (next: Record<string, string | null>, replace = false) => setParams((prev) => {
    const out = new URLSearchParams(prev);
    for (const [key, value] of Object.entries(next)) { if (value) out.set(key, value); else out.delete(key); }
    return out;
  }, { replace });
  const setTab = (next: Tab) => patch({ tab: next === "find" ? null : next, doc: null, view: null, field: null, sub: null, concept: null, koma: null, bid: null, ev: null }, true);
  const [rebuilding, setRebuilding] = useState(false);
  const [trashOpen, setTrashOpen] = useState(false);
  const [addTo, setAddTo] = useState<string | null>(null);   // 「入れる」の「ファイル・テキスト・URL」: この置き場所の取り込みを開く
  const queue = useTranslateQueue();   // 翻訳のキューに何か入っているときだけ「翻訳」タブを出す
  // 旧タブの URL（ブックマーク・ほかの画面のリンク）を新しい場所へ書き換える
  useEffect(() => {
    if (rawTab === "cross") patch({ tab: null, kind: "essence" }, true);   // 探す側が、エキスパートなら「要点」・切なら資料へ読み替える
    else if (rawTab === "standards") patch({ tab: "collections", cat: "standard" }, true);
    else if (legacyManage) patch({ tab: "add", view: null, cat: null }, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rawTab, legacyManage]);

  const { data: cols, isLoading } = useCollections();
  const [collect, setCollect] = useState<{ url: string; n: number } | undefined>(() => { const u = params.get("collect"); return u ? { url: u, n: 1 } : undefined; });   // 口で「このサイトから集める」を押した URL
  // 規格の資料集は「資料」の規格の分類（＋ の登録）だけで扱う（登録は判定つきの入口 1 本。ここには出さない）
  const managed = (cols ?? []).filter((c) => c.shard !== "standards");
  // 置き場所の一覧（カテゴリごと）には規格の置き場も出す（操作は「中身を全部ごみ箱へ」。置き場は残る）。
  // ニュース（分野 news）は Noesis の取得が自動で管理する置き場なので出さない（2026-12-05 利用者「私が消せないように一覧に表示しないで」）
  const shown = (cols ?? []).filter((c) => c.shard !== "news");

  // PC の姿（docs/design-lux-desktop.md）: 「探す」は作業の机（中央に探す列・脇に書庫の今）、「資料」は一覧＋詳細（幅 1360px〜）。それより狭い幅は前のまま。
  const pc = useMediaQuery("(min-width: 1360px)");
  const split = pc && tab === "collections";
  const browse = (c: LibraryCategory) => patch({ tab: "collections", cat: writeCategories([c]), doc: null, view: null });
  useEffect(() => {      // 一覧＋詳細では、Esc で詳細を閉じる（入力中・シートが開いている間は何もしない）
    if (!split || !docRef) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || document.querySelector(".cd-overlay") || (e.target instanceof HTMLElement && e.target.closest("input, textarea, select, [contenteditable]"))) return;
      patch({ doc: null });
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [split, docRef]);
  const tabs = (!docRef || split) && (
    <SegmentedTabs className={`lx-seg ${pc ? "w-fit min-w-80" : "mx-auto mb-4 max-w-3xl"}`} value={tab} onChange={setTab} ariaLabel="Knowledge の入口"
      tabs={([["find", "探す"], ["collections", "資料"], ["add", "入れる"], ...(queue.data?.items.length ? [["translate", `翻訳 ${queue.data.items.length}`]] : [])]) as unknown as readonly (readonly [Tab, string])[]} />
  );
  const library = (
    <Library categories={categories} onCategories={(c) => patch({ cat: writeCategories(c) }, true)} currentRef={split ? docRef : null}
      onSearchAll={(q) => patch({ tab: null, q, kind: null, cat: null })}
      onOpen={(ref) => patch({ doc: ref })} onManage={() => setTab("add")} />
  );
  const document_ = docRef && <LibraryDocument key={docRef} docRef={docRef} backLabel={split ? "閉じる" : undefined} onBack={() => patch({ doc: null })} onOpen={(ref) => patch({ doc: ref })} />;
  const body = (
    <>
      {tab === "translate" ? (
        <TranslateQueue onOpen={(ref) => patch({ tab: "collections", doc: ref })} />
      ) : tab === "find" ? (
        <SearchHome onBrowse={browse} />
      ) : docRef ? document_ : tab === "collections" ? library : null}

      {manage && (
        <AddHome canEdit={can("workflows.edit")} collections={managed.filter((c) => c.category !== "conversation")}
          onOpenCollection={(name) => { setAddTo(name); }} onCreate={() => setCreating(true)}
          onCollect={(url) => { setCollect((c) => ({ url, n: (c?.n ?? 0) + 1 })); document.getElementById("web-collect")?.scrollIntoView({ block: "start", behavior: "smooth" }); }}
          onBrowse={browse} />
      )}
      {manage && <WebCollect preset={collect} />}
      {manage && (
        <section aria-label="置き場所" className="mt-8 space-y-2" data-testid="knowledge-collections">
          <div className="flex min-h-11 items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">置き場所<span className="ml-1 text-xs font-normal text-zinc-500">（コレクション）</span></h2>
            <span className="flex items-center">
              {expert && <button className="min-h-11 rounded-xl px-3 text-sm text-accent-700 hover:bg-accent-600/10 dark:text-accent-300" onClick={() => setTrashOpen(true)}>ごみ箱</button>}
              {expert && can("settings.manage") && (
                <button className="min-h-11 rounded-xl px-3 text-sm text-accent-700 hover:bg-accent-600/10 dark:text-accent-300" onClick={() => setRebuilding(true)}>作り直し</button>
              )}
              {can("workflows.edit") && <IconButton variant="primary" label="コレクション作成" onClick={() => setCreating(true)}><IconPlus /></IconButton>}
            </span>
          </div>
          {isLoading ? <Skeleton className="h-24" /> : shown.length === 0 ? (
            <EmptyState>置き場所がまだありません。＋ で作ると、ファイル・テキスト・URL を入れられます。</EmptyState>
          ) : (
        <CollectionGroups items={shown} expert={expert} canEdit={can("workflows.edit")} modeLabel={MODE_LABEL}
          onOpen={(name) => setOpenName(name)} onDelete={(name) => setDeleting(name)} />
          )}
        </section>
      )}
    </>
  );

  return (
    <div data-testid="knowledge-page" data-layout={split ? "split" : pc && tab === "find" ? "desk" : "column"}
      className={pc ? (split ? "flex h-full min-h-0 flex-col" : "") : `mx-auto p-4 md:p-6 ${tab === "collections" ? "max-w-6xl" : "max-w-3xl"}`}>
      <PageHeader title="Knowledge" actions={<ExpertSwitch />} />
      {pc ? (
        <>
          {/* 入口の切り替えは、画面の上の細い帯に左寄せで置く（どの入口でも同じ位置） */}
          {tabs && <div className="flex shrink-0 items-center border-b border-zinc-200/70 px-[var(--lx-pad)] py-2.5 dark:border-white/[0.07]">{tabs}</div>}
          {split ? (
            <div className="lx-split flex-1" data-testid="knowledge-split">
              <div className="lx-split-list">{library}</div>
              <div className="lx-split-detail" data-testid="knowledge-detail">
                {document_ || <Suspense fallback={null}><KnowledgeOverview variant="detail" onBrowse={(c) => patch({ cat: writeCategories([c]) }, true)} onOpen={(ref) => patch({ doc: ref })} onAdd={() => setTab("add")} /></Suspense>}
              </div>
            </div>
          ) : tab === "find" ? (
            <div className="lx-desk" data-side="">
              <div className="lx-desk-main !max-w-[49rem]">{body}</div>
              <aside className="lx-desk-side" aria-label="書庫の今"><Suspense fallback={null}><KnowledgeOverview variant="side" onBrowse={browse} onAdd={() => setTab("add")} /></Suspense></aside>
            </div>
          ) : (
            <div className={`mx-auto p-6 ${tab === "collections" ? "max-w-6xl" : "max-w-3xl"}`}>{body}</div>
          )}
        </>
      ) : <>{tabs}{body}</>}

      {addTo && <CollectionSheet name={addTo} initialTab="add" onClose={() => setAddTo(null)} />}
      {trashOpen && <TrashSheet onClose={() => { setTrashOpen(false); qc.invalidateQueries({ queryKey: ["knowledge"] }); }} />}
      {rebuilding && <RebuildSheet onClose={() => setRebuilding(false)} />}
      {creating && <CreateSheet onClose={() => setCreating(false)} onDone={() => qc.invalidateQueries({ queryKey: ["knowledge"] })} />}
      {openName && <CollectionSheet name={openName} onClose={() => setOpenName(null)} />}
      {deleting && <DeleteCollection name={deleting} label={shown.find((c) => c.collection === deleting)?.label || deleting} onClose={() => setDeleting(null)} />}
    </div>
  );
}
