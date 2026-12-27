/** ファイル画面の「URL から保存」。取るのはサーバーの Job なので、画面を閉じても続く（backend/app/files/url_save.py）。
 *  保存しない物（robots.txt で断っているサイト・ログイン画面・実行ファイルなど）の理由は、サーバーの文をそのまま見せる。 */
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMachine } from "../../api/machine";
import { BottomSheet } from "../../components/ui";
import { formatBytes } from "../../lib/format";
import { useToasts } from "../../stores";

interface UrlSave {
  id: string; source: string; status: "queued" | "running" | "succeeded" | "failed" | "interrupted";
  completed: number; total: number; error: string; name: string; path: string;
}

const key = ["file-url-saves"];
const running = (item: UrlSave) => item.status === "queued" || item.status === "running";
/** 行の見出し。保存した名前、まだなら URL の終わりの名前（狭い画面では URL の頭しか見えず、どれか分からない）。 */
function title(item: UrlSave): string {
  const last = item.source.split("/").slice(3).pop() || item.source;
  try { return item.name || decodeURIComponent(last); } catch { return last; }
}
const closed = new Set<string>();          // 閉じた結果（サーバーは終わった物を 10 分のあいだ返す）

export function UrlSaveDialog({ directory, onClose }: { directory: string; onClose: () => void }) {
  const qc = useQueryClient();
  const { api } = useMachine();
  const [url, setUrl] = useState("");
  const start = useMutation({
    mutationFn: () => api<{ job_id: string }>("/files/url-saves", { method: "POST", json: { url: url.trim(), directory } }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: key }); onClose(); },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (url.trim() && !start.isPending) start.mutate();
  };
  return (
    <BottomSheet title="URL から保存" onClose={onClose}>
      <form onSubmit={submit}>
        <label className="block text-sm">
          <span className="mb-1 block text-xs text-zinc-500 dark:text-zinc-400">ファイルの URL</span>
          <input type="url" inputMode="url" autoComplete="off" autoFocus required value={url} onChange={(event) => setUrl(event.target.value)}
            placeholder="https://example.com/資料.pdf"
            className="min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 font-mono text-base outline-none focus:border-accent-500 dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm" />
        </label>
        <p className="mt-2 break-all text-xs text-zinc-500 dark:text-zinc-400">保存先: {directory}</p>
        <p className="mt-1 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
          PDF・文書・画像・音声・動画・zip などを 500MB まで。同じ名前があれば番号を付けます。実行ファイルと、ログインが要るページは保存しません。
        </p>
        {start.isError && <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-400">{start.error instanceof Error ? start.error.message : "始められませんでした"}</p>}
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="min-h-11 rounded-xl px-4 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800">キャンセル</button>
          <button type="submit" disabled={start.isPending || !url.trim()} className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">保存する</button>
        </div>
      </form>
    </BottomSheet>
  );
}

/** 動いている保存の進みと、最近の結果。保存できたら onSaved（一覧の読み直し）。 */
export function UrlSaveList({ onSaved }: { onSaved: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((state) => state.show);
  const { api } = useMachine();
  const [, redraw] = useState(0);
  const { data = [] } = useQuery({
    queryKey: key, queryFn: () => api<UrlSave[]>("/files/url-saves"),
    refetchInterval: (query) => (query.state.data?.some(running) ? 1000 : false),
  });
  const cancel = useMutation({
    mutationFn: (id: string) => api(`/files/url-saves/${id}/cancel`, { method: "POST" }),
    onError: (error) => show(error instanceof Error ? error.message : "中止できませんでした", "error"),
    onSettled: () => qc.invalidateQueries({ queryKey: key }),
  });
  // 保存できた物ごとに 1 回だけ一覧を読み直す（小さなファイルは、最初の問い合わせの時にはもう終わっている）
  const told = useRef(new Set<string>());
  useEffect(() => {
    const fresh = data.filter((item) => item.status === "succeeded" && !told.current.has(item.id));
    fresh.forEach((item) => told.current.add(item.id));
    if (fresh.length > 0) onSaved();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  const items = data.filter((item) => running(item) || !closed.has(item.id));
  if (items.length === 0) return null;
  return (
    <div className="mb-3 max-h-[45dvh] shrink-0 overflow-y-auto rounded-xl border border-zinc-200 bg-white text-xs dark:border-zinc-800 dark:bg-zinc-900">
    <ul aria-label="URL からの保存" className="divide-y divide-zinc-100 dark:divide-zinc-800">
      {items.map((item) => {
        const percent = item.total ? Math.min(100, Math.round((item.completed / item.total) * 100)) : null;
        return (
          <li key={item.id} data-status={item.status} className="flex items-start gap-2 px-3 py-1">
            <div className="min-w-0 flex-1 py-2" role={running(item) ? undefined : "status"}>
              <p className="truncate text-sm" title={item.source}>{title(item)}</p>
              {running(item) ? <>
                <p className="num mt-0.5 text-zinc-500 dark:text-zinc-400">
                  {item.status === "queued" ? "順番を待っています（同時に 2 件まで）" : item.completed ? `${formatBytes(item.completed)}${item.total ? ` / ${formatBytes(item.total)}（${percent}%）` : ""}` : "つないでいます"}
                </p>
                {percent !== null && (
                  <div role="progressbar" aria-label="受け取った量" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100} className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
                    <div className="h-full bg-accent-500 transition-[width]" style={{ width: `${percent}%` }} />
                  </div>
                )}
              </> : item.status === "succeeded"
                ? <p className="mt-0.5 break-all text-zinc-500 dark:text-zinc-400">保存しました: {item.path}</p>
                : <p className="mt-0.5 break-words text-red-600 dark:text-red-400">{item.error || "保存できませんでした"}</p>}
            </div>
            {running(item)
              ? <button type="button" onClick={() => cancel.mutate(item.id)} disabled={cancel.isPending} className="min-h-11 shrink-0 rounded-lg px-2 text-red-600 hover:bg-red-50 disabled:opacity-40 dark:text-red-400 dark:hover:bg-red-950/30">中止</button>
              : <button type="button" onClick={() => { closed.add(item.id); redraw((n) => n + 1); if (item.status === "interrupted") cancel.mutate(item.id); }} className="min-h-11 shrink-0 rounded-lg px-2 text-zinc-500 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-800">閉じる</button>}
          </li>
        );
      })}
    </ul>
    {items.some(running) && <p className="border-t border-zinc-100 px-3 py-2 text-zinc-500 dark:border-zinc-800 dark:text-zinc-400">サーバーが受け取っています。画面を閉じても続きます。</p>}
    </div>
  );
}
