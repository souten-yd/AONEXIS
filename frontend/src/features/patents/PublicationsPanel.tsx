/** /patents の「公報」: Knowledge の「資料 › 特許」と同じ一覧（同じ部品 Library。種類を特許に固定）。
 *  2026-12-26 の刷新: 前は検索するまで空白で、「資料 › 特許」と別の一覧だった。開いた時点で一覧が出て、絞り込み・選んで消すも同じ。
 *  入れる操作は「公報を入れる」1 つにまとめた（公開データから取得／本文・URL を貼る。取得先のキーはその中）。 */
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../../stores";
import { BottomSheet, primaryButtonClass } from "../../components/ui";
import { IconChevronRight, IconPlus } from "../../components/icons";
import { DocumentSheet } from "../knowledge/DocumentSheet";
import { Library } from "../knowledge/library/Library";
import { LiteratureSheet } from "./LiteratureSheet";
import { FetchSheet } from "./Sources";

type Adding = "menu" | "fetch" | "paste" | null;

export function PublicationsPanel({ adding, onAdding }: { adding: Adding; onAdding: (next: Adding) => void }) {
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
  return (
    <div data-testid="patent-publications">
      <Library fixed categories={["patent"]} onCategories={() => {}} onOpen={setOpen}
        onManage={() => onAdding("menu")} onSearchAll={(q) => navigate(`/knowledge?q=${encodeURIComponent(q)}`)}
        emptyText="公報はまだありません。「公報を入れる」で公開データから取得するか、本文・URL を貼って取り込むと、ここに並びます。"
        actions={can("workflows.edit") && (
          <button type="button" className={`${primaryButtonClass} shrink-0 !px-3`} onClick={() => onAdding("menu")} data-testid="patent-add">
            <IconPlus aria-hidden /><span className="max-[379px]:sr-only">公報を入れる</span>
          </button>
        )} />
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
