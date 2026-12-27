/** 受け取り箱（ほかの機械の Add-on が作った成果物）の、ファイル画面の一覧の上に出す 1 行。
 *  物があるか、外付けが使えないときだけ出す。中身と設定は InboxSheet（押したときに読む）。サーバーは backend/app/addons/inbox.py。 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";

export interface InboxItem {
  id: string; addon_id: string; addon_name?: string; name: string; size: number; content_type: string; created_at: number;
  keep: boolean; local_only: boolean; project_id: string; where: "internal" | "external" | "project"; viewable: boolean; available: boolean;
}
interface InboxPage { items: InboxItem[]; count: number; temp_bytes: number; keep_days: number; max_gb: number; notice: string }

export const inboxKey = ["addon-inbox"];
export const useInbox = () => useQuery({ queryKey: inboxKey, queryFn: () => api<InboxPage>("/addon-inbox"), retry: false });

export function InboxNotice({ text }: { text: string }) {
  return <p role="status" className="rounded-xl bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">{text}</p>;
}

export function InboxBar({ onOpen }: { onOpen: () => void }) {
  const { data } = useInbox();
  if (!data || (data.count === 0 && !data.notice)) return null;
  return (
    <div className="mb-3 shrink-0 space-y-2" data-testid="inbox-bar">
      <button type="button" onClick={onOpen}
        className="flex min-h-11 w-full items-center gap-2 rounded-xl border border-zinc-200 bg-white px-3 text-left text-sm hover:border-zinc-300 dark:border-zinc-800 dark:bg-zinc-900 dark:hover:border-zinc-700">
        <span className="shrink-0 font-medium">受け取った物 <span className="num">{data.count}</span> 件</span>
        <span className="min-w-0 flex-1 truncate text-xs text-zinc-500 dark:text-zinc-400">{data.items[0]?.name}</span>
        <span aria-hidden className="shrink-0 text-zinc-400">›</span>
      </button>
      {data.notice && <InboxNotice text={data.notice} />}
    </div>
  );
}
