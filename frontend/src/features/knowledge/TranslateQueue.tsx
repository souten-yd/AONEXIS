/** 全文の翻訳キューの一覧（Knowledge の「翻訳」タブ）。進み具合・状態・一時停止・再開・停止・再翻訳・並べ替え。
 *  既定（エキスパート切）に出すのは毎回使う操作と、待避・失敗の理由だけ。優先度・モデル・設定・塊の指定はエキスパートの中。
 *  資料の扱い（購入した規格は入れない）は backend の判定シートが決める。ここは見せて操作するだけ。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { translateQueueApi, type TranslateItem, type TranslateState } from "../../api/knowledge";
import { useAuth } from "../../stores";
import { useExpert } from "../../components/ExpertSwitch";

const btn = "min-h-9 rounded-lg border border-zinc-300 px-3 text-sm hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-800";
const TONE: Record<TranslateState, string> = {
  queued: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300",
  running: "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-200",
  paused: "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200",
  yielded: "bg-sky-100 text-sky-800 dark:bg-sky-900/40 dark:text-sky-200",
  stopped: "bg-zinc-200 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400",
  done: "bg-accent-600/15 text-accent-700 dark:text-accent-300",
  failed: "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-200",
};

export function eta(sec: number | null): string {
  if (sec == null) return "";
  if (sec < 90) return `あと約 ${Math.max(1, sec)} 秒`;
  if (sec < 5400) return `あと約 ${Math.round(sec / 60)} 分`;
  return `あと約 ${(sec / 3600).toFixed(1)} 時間`;
}

export function useTranslateQueue(enabled = true) {
  return useQuery({
    queryKey: ["translate-queue"], queryFn: translateQueueApi.list, enabled,
    refetchInterval: (q) => (q.state.data?.items.some((i) => ["queued", "running", "yielded"].includes(i.state)) ? 3000 : 15000),
  });
}

export function StateBadge({ item }: { item: Pick<TranslateItem, "state" | "state_label"> }) {
  return <span data-testid="tq-state" data-state={item.state} className={`rounded-full px-2 py-0.5 text-xs font-medium ${TONE[item.state]}`}>{item.state_label}</span>;
}

export function Progress({ item }: { item: TranslateItem }) {
  const pct = item.chunks_total ? Math.round((item.chunks_done / item.chunks_total) * 100) : 100;
  return (
    <div>
      <div className="h-1.5 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-800" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full rounded-full bg-accent-600 transition-all" style={{ width: `${pct}%` }} />
      </div>
      <p className="num mt-1 text-xs text-zinc-500">{item.chunks_done} / {item.chunks_total} 塊{item.eta_seconds != null && item.chunks_todo > 0 ? ` ・ ${eta(item.eta_seconds)}` : ""}</p>
    </div>
  );
}

function Row({ item, models, onOpen }: { item: TranslateItem; models: string[]; onOpen?: (ref: string) => void }) {
  const qc = useQueryClient();
  const expert = useExpert();
  const can = useAuth((s) => s.can)("workflows.edit");
  const [error, setError] = useState("");
  const [redo, setRedo] = useState(false);
  const [chunks, setChunks] = useState("");
  const [model, setModel] = useState("");
  const done = () => { setError(""); void qc.invalidateQueries({ queryKey: ["translate-queue"] }); void qc.invalidateQueries({ queryKey: ["translate-info", item.ref] }); };
  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));
  const run = useMutation({ mutationFn: (fn: () => Promise<unknown>) => fn(), onSuccess: done, onError: fail });
  const act = (fn: () => Promise<unknown>) => run.mutate(fn);
  const st = item.state;
  const active = st === "queued" || st === "running" || st === "yielded" || st === "paused";
  const parse = (): number[] | null => {
    const nums = chunks.split(/[ ,、]+/).map((x) => Number(x)).filter((x) => Number.isInteger(x) && x > 0);
    return nums.length ? nums : null;
  };
  return (
    <li className="rounded-2xl border border-zinc-200 bg-white p-3 shadow-sm dark:border-zinc-800 dark:bg-zinc-900" data-testid="tq-item" data-ref={item.ref}>
      <div className="flex flex-wrap items-center gap-2">
        <StateBadge item={item} />
        <button type="button" className="min-w-0 flex-1 truncate text-left text-sm font-medium hover:underline [overflow-wrap:anywhere]" title={item.title}
          onClick={() => onOpen?.(item.ref)}>{item.title}</button>
      </div>
      <div className="mt-2"><Progress item={item} /></div>
      {st === "yielded" && item.wait_reason && <p className="mt-1 text-xs text-sky-700 dark:text-sky-300" data-testid="tq-reason">{item.wait_reason}</p>}
      {st === "failed" && item.error && <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">{item.error}</p>}
      {item.note && st !== "yielded" && <p className="mt-1 text-xs text-zinc-500">{item.note}</p>}
      {error && <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">{error}</p>}
      {can && (
        <div className="mt-2 flex flex-wrap gap-2">
          {(st === "queued" || st === "running" || st === "yielded") && <button type="button" className={btn} disabled={run.isPending} onClick={() => act(() => translateQueueApi.op(item.id, "pause"))}>一時停止</button>}
          {(st === "paused" || st === "stopped" || st === "failed") && <button type="button" className={btn} disabled={run.isPending} onClick={() => act(() => translateQueueApi.op(item.id, "resume"))}>再開</button>}
          {active && <button type="button" className={btn} disabled={run.isPending} onClick={() => act(() => translateQueueApi.op(item.id, "stop"))}>停止</button>}
          {st === "queued" && <button type="button" className={btn} aria-label="先頭へ" title="先頭へ" disabled={run.isPending} onClick={() => act(() => translateQueueApi.move(item.id, "top"))}>先頭へ</button>}
          {st === "queued" && <button type="button" className={btn} aria-label="1 つ上へ" disabled={run.isPending} onClick={() => act(() => translateQueueApi.move(item.id, "up"))}>↑</button>}
          {st === "queued" && <button type="button" className={btn} aria-label="1 つ下へ" disabled={run.isPending} onClick={() => act(() => translateQueueApi.move(item.id, "down"))}>↓</button>}
          {(st === "done" || st === "stopped" || st === "failed" || st === "paused") && <button type="button" className={btn} onClick={() => setRedo((v) => !v)}>再翻訳</button>}
          {(st === "done" || st === "stopped" || st === "failed") && <button type="button" className={btn} disabled={run.isPending} onClick={() => act(() => translateQueueApi.remove(item.id))}>一覧から外す</button>}
        </div>
      )}
      {redo && can && (
        <div className="mt-2 space-y-2 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/50" data-testid="tq-redo">
          <p className="text-xs text-zinc-500">前の訳は 1 世代だけ履歴に残ります。</p>
          {expert && (
            <div className="flex flex-wrap items-center gap-2">
              <label className="text-xs text-zinc-500" htmlFor={`tq-chunks-${item.id}`}>塊の番号（空欄は全部）</label>
              <input id={`tq-chunks-${item.id}`} value={chunks} onChange={(e) => setChunks(e.target.value)} placeholder="例: 3, 4" className="min-h-9 w-32 rounded-lg border border-zinc-300 bg-transparent px-2 text-sm dark:border-zinc-700" />
              <label className="text-xs text-zinc-500" htmlFor={`tq-model-${item.id}`}>モデル</label>
              <select id={`tq-model-${item.id}`} value={model} onChange={(e) => setModel(e.target.value)} className="min-h-9 min-w-0 max-w-full rounded-lg border border-zinc-300 bg-transparent px-2 text-sm dark:border-zinc-700">
                <option value="">今のまま{item.model ? `（${item.model}）` : ""}</option>
                {models.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            </div>
          )}
          <button type="button" className={btn} disabled={run.isPending} data-testid="tq-redo-go"
            onClick={() => { act(() => translateQueueApi.retranslate(item.id, expert ? parse() : null, expert && model ? model : null)); setRedo(false); }}>訳し直す</button>
        </div>
      )}
      {expert && (
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[11px] text-zinc-400" data-testid="tq-expert">
          <dt>モデル</dt><dd>{item.last_model || item.model || "既定"}</dd>
          <dt>優先度</dt>
          <dd>{can ? (
            <select aria-label="優先度" value={item.priority} onChange={(e) => act(() => translateQueueApi.priority(item.id, Number(e.target.value)))} className="rounded border border-zinc-300 bg-transparent text-[11px] dark:border-zinc-700">
              {[-5, 0, 5].map((p) => <option key={p} value={p}>{p === 0 ? "ふつう" : p > 0 ? "高い" : "低い"}（{p}）</option>)}
            </select>
          ) : item.priority}</dd>
          <dt>範囲</dt><dd className="num">{item.start.toLocaleString()}–{item.end.toLocaleString()} 文字</dd>
          <dt>更新</dt><dd className="num">{item.updated_at.slice(0, 16).replace("T", " ")}</dd>
        </dl>
      )}
    </li>
  );
}

export function TranslateQueue({ onOpen }: { onOpen?: (ref: string) => void }) {
  const expert = useExpert();
  const q = useTranslateQueue();
  const models = useQuery({ queryKey: ["translate-models"], queryFn: translateQueueApi.models, enabled: expert });
  const items = q.data?.items ?? [];
  const names = (models.data?.models ?? []).map((m) => m.alias);
  return (
    <section aria-label="翻訳のキュー" data-testid="translate-queue">
      <p className="mb-3 text-sm text-zinc-500">英語の資料を、この PC のモデルで全文日本語に訳します（原文はそのまま残ります）。対話でモデルを使い始めると、いまの塊を終えたところで待避し、終わって少し経つと自動で戻ります。</p>
      {items.length === 0 ? (
        <p className="rounded-2xl border border-dashed border-zinc-300 p-6 text-center text-sm text-zinc-500 dark:border-zinc-700">キューは空です。資料の詳細の「全文を訳す」から入れます。</p>
      ) : (
        <ul className="space-y-3">{items.map((i) => <Row key={i.id} item={i} models={names} onOpen={onOpen} />)}</ul>
      )}
      {expert && <TranslateQueueSettings />}
    </section>
  );
}

/** 待避の設定（対話がモデルを使う間は翻訳を待たせる・戻るまでの空き時間・既定のモデル）。翻訳のキューと 設定 › AI の使い方 › 資料 で同じ部品。 */
export function TranslateQueueSettings() {
  const qc = useQueryClient();
  const canManage = useAuth((s) => s.can)("settings.manage");
  const st = useTranslateQueue().data?.status;
  const models = useQuery({ queryKey: ["translate-models"], queryFn: translateQueueApi.models });
  const save = useMutation({ mutationFn: translateQueueApi.settings, onSuccess: () => qc.invalidateQueries({ queryKey: ["translate-queue"] }) });
  const names = (models.data?.models ?? []).map((m) => m.alias);
  if (!st) return null;
  return (
        <div className="space-y-2 rounded-2xl border border-zinc-200 p-3 text-sm dark:border-zinc-800" data-testid="tq-settings">
          <h3 className="text-xs font-semibold text-zinc-500">待避の設定</h3>
          <p className="text-xs text-zinc-500">いまモデルを使っている対話: <span className="num">{st.others_active}</span> 件{st.quiet_seconds != null && st.others_active === 0 ? `（${Math.round(st.quiet_seconds)} 秒前まで使用）` : ""}</p>
          <label className="flex min-h-9 items-center gap-2"><input type="checkbox" checked={st.settings.yield_enabled} disabled={!canManage} onChange={(e) => save.mutate({ yield_enabled: e.target.checked })} />対話が使っている間は待避する</label>
          <label className="flex flex-wrap items-center gap-2">戻るまでの空き時間
            <input type="number" min={0} max={3600} defaultValue={st.settings.idle_seconds} disabled={!canManage} key={st.settings.idle_seconds}
              onBlur={(e) => { const v = Number(e.target.value); if (Number.isFinite(v) && v !== st.settings.idle_seconds) save.mutate({ idle_seconds: v }); }}
              className="num min-h-9 w-20 rounded-lg border border-zinc-300 bg-transparent px-2 dark:border-zinc-700" aria-label="空き時間（秒）" /> 秒</label>
          <label className="flex flex-wrap items-center gap-2">既定のモデル
            <select value={st.settings.default_model} disabled={!canManage} onChange={(e) => save.mutate({ default_model: e.target.value })} className="min-h-9 min-w-0 max-w-full rounded-lg border border-zinc-300 bg-transparent px-2 dark:border-zinc-700">
              <option value="">Models の選択</option>{names.map((m) => <option key={m} value={m}>{m}</option>)}
            </select></label>
        </div>
  );
}
