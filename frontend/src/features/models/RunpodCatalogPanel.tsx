/** RunPod の「使えるもの目録」（Models の RunPod タブ）。用途ごとに、動かせる公開の重み × 必要な VRAM × 適した GPU（実カタログの単価）× Pod か Serverless か。
 *  普段は 1 行の説明と行ごとのカードだけ。選び方の細則・出典・ライセンス・版はエキスパートで開く。
 *  「この構成で用意する」は見積り（今日の残り・1 日の上限）を見せて確認してから。守り（区分・上限）は backend が掛ける。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useToasts } from "../../stores";
import { BottomSheet, Skeleton, primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { useExpert } from "../../components/ExpertSwitch";
import {
  estimateRunpodCatalog, fetchRunpodCatalog, fetchRunpodEvals, prepareRunpodCatalog, runpodCatalogKey, runpodEvalsKey, runpodKey, runpodOverviewKey, saveRunpodSettings,
  startRunpodEval, type CatalogEstimate, type CatalogGpuOption, type CatalogPlan, type CatalogRow, type EvalRecord, type RunpodCatalog,
} from "../../api/runpod";
import { nodesKey } from "../../api/inferenceNodes";

const usd = (n: number | null | undefined) => (n == null ? "未確認" : `${n.toFixed(2)} ドル`);
const SHAPE_LABEL = { pod: "Pod", serverless: "サーバーレス" } as const;
type Shape = keyof typeof SHAPE_LABEL;

const AVAIL: Record<string, string> = { HIGH: "在庫 多", MEDIUM: "在庫 中", LOW: "在庫 少", NONE: "在庫 なし" };
export function GpuSelect({ options, value, onChange, id }: { options: CatalogGpuOption[]; value: string; onChange: (v: string) => void; id: string }) {
  if (!options.length) return null;
  return (
    <>
      <label htmlFor={id} className="mt-3 block text-xs font-medium">GPU（必要な VRAM を満たす候補。既定は最安）</label>
      <select id={id} data-catalog-gpu value={value} onChange={(e) => onChange(e.target.value)}
        className="min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900">
        {options.map((o, i) => <option key={o.gpu_id} value={o.gpu_id}>{o.name} ×{o.count}・{o.rate_per_hr.toFixed(2)} ドル/時間・{AVAIL[o.availability] ?? "在庫 未確認"}{i === 0 ? "（最安）" : ""}</option>)}
      </select>
    </>
  );
}

function PrepareSheet({ row, shape, onClose }: { row: CatalogRow; shape: Shape; onClose: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [hours, setHours] = useState(String(row.plans[shape]?.hours ?? (shape === "pod" ? 2 : 0.5)));
  const [est, setEst] = useState<CatalogEstimate | null>(null);
  const options = row.plans[shape]?.options ?? [];
  const [gpu, setGpu] = useState(options[0]?.gpu_id ?? "");
  const body = { entry_id: row.id, shape, hours: Number(hours) || undefined, gpu_id: gpu || undefined };
  const check = useMutation({ mutationFn: () => estimateRunpodCatalog(body), onSuccess: setEst, onError: (e) => { setEst(null); show(e instanceof Error ? e.message : "見積れませんでした", "error"); } });
  const prepare = useMutation({
    mutationFn: () => prepareRunpodCatalog({ ...body, data_class: "public", confirm: true }),
    onSuccess: () => { show("用意しました。使い終わったら AONEXIS が止めます"); qc.invalidateQueries({ queryKey: runpodOverviewKey }); qc.invalidateQueries({ queryKey: nodesKey }); qc.invalidateQueries({ queryKey: runpodCatalogKey }); onClose(); },
    onError: (e) => show(e instanceof Error ? e.message : "用意できませんでした", "error"),
  });
  return (
    <BottomSheet title="この構成で用意する" onClose={onClose}>
      <p className="text-sm font-medium break-words">{row.title}・{SHAPE_LABEL[shape]}</p>
      <p className="mt-1 text-xs text-zinc-500 break-all">{row.model}</p>
      <GpuSelect id="cat-gpu" options={options} value={gpu} onChange={(v) => { setGpu(v); setEst(null); }} />
      <label htmlFor="cat-hours" className="mt-3 block text-xs font-medium">使う時間の見込み（時間）</label>
      <input id="cat-hours" inputMode="decimal" value={hours} onChange={(e) => { setHours(e.target.value); setEst(null); }}
        className="min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900" />
      <button type="button" className={`mt-3 w-full ${secondaryButtonClass}`} disabled={check.isPending} onClick={() => check.mutate()}>見積りを確かめる</button>
      {est && (
        <div data-catalog-estimate className="mt-3 rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-800">
          {est.ok ? (<>
            <p className="text-sm font-semibold">見込み {usd(est.est_usd)}</p>
            <p className="mt-1 break-words">{est.gpu} ×{est.count}・{usd(est.rate_per_hr)}/時間・{est.hours} 時間（Pod は起動の 15 分を含む）</p>
            <p className="mt-1">今日の残り {usd(est.remaining_usd)}（1 日の上限 {usd(est.limit_usd)}・使用済み {usd(est.spent_usd)}）</p>
            <p className="mt-1 text-zinc-500">送るのは公開の資料だけです。守る資料・区分が分からない仕事は RunPod へ送りません。</p>
          </>) : <p className="text-amber-700 dark:text-amber-300">{est.reason}</p>}
        </div>
      )}
      <button type="button" data-catalog-prepare className={`mt-3 w-full ${primaryButtonClass}`} disabled={!est?.ok || prepare.isPending} onClick={() => prepare.mutate()}>
        {prepare.isPending ? "用意しています（数分かかることがあります）" : "確認して用意する"}
      </button>
    </BottomSheet>
  );
}

const fmt = (n: number | null | undefined, d = 1) => (n == null ? "未計測" : n.toFixed(d));

function EvalResult({ rec }: { rec: EvalRecord }) {
  return (
    <div data-eval-result={rec.ok ? "ok" : "ng"} className="rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-800">
      <p className="font-semibold">{rec.ok ? "動きました" : "うまくいきませんでした"}・{rec.title}</p>
      {rec.error && <p className="mt-1 break-words text-amber-700 dark:text-amber-300">{rec.error}</p>}
      <p className="mt-1 break-words">{rec.gpu ? `${rec.gpu} ×${rec.count}・` : ""}起動まで {fmt(rec.startup_s)} 秒・推論 {fmt(rec.infer_s, 2)} 秒
        {rec.kind === "embedding" ? `・${rec.dims ?? "?"} 次元` : `・${fmt(rec.tok_s)} トークン/秒`}</p>
      <p className="mt-1">かかった費用の目安 {rec.cost_usd.toFixed(3)} ドル（上限 {rec.max_usd} ドル）・Pod は{rec.deleted ? "削除しました" : "削除できていません（期限切れの掃除が消します）"}</p>
    </div>
  );
}

function EvalSheet({ row, onClose }: { row: CatalogRow; onClose: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const options = row.plans.pod?.options ?? [];
  const [gpu, setGpu] = useState(options[0]?.gpu_id ?? "");
  const picked = options.find((o) => o.gpu_id === gpu) ?? options[0];
  const { data } = useQuery({ queryKey: runpodEvalsKey, queryFn: fetchRunpodEvals, refetchInterval: (q) => (q.state.data?.running ? 3000 : false) });
  const start = useMutation({
    mutationFn: () => startRunpodEval({ entry_id: row.id, gpu_id: gpu || undefined, confirm: true }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: runpodEvalsKey }); },
    onError: (e) => show(e instanceof Error ? e.message : "始められませんでした", "error"),
  });
  const running = data?.running?.entry_id === row.id;
  const last = data?.history.find((h) => h.entry_id === row.id);
  return (
    <BottomSheet title="試しに動かす" onClose={onClose}>
      <p className="text-sm font-medium break-words">{row.title}</p>
      <p className="mt-1 break-words text-xs text-zinc-500">最小の構成で Pod を起こし、1 回だけ推論して、速さ・起動までの秒・費用を記録して、Pod を止めて消します。送るのは決まった短い文だけ（公開の区分）です。</p>
      <GpuSelect id="eval-gpu" options={options} value={gpu} onChange={setGpu} />
      <p data-eval-cost className="mt-2 text-xs">1 回の上限 0.5 ドル（見込み {picked ? `${(picked.rate_per_hr * 0.5).toFixed(2)} ドル＝単価 × 30 分` : "未確認"}）。上限を超える GPU は作りません。失敗しても必ず消します。</p>
      <button type="button" data-eval-start className={`mt-3 w-full ${primaryButtonClass}`} disabled={running || start.isPending || !!data?.running} onClick={() => start.mutate()}>
        {running ? "実行中です（数分かかります）" : "確認して試す"}
      </button>
      {last && !running && <div className="mt-3"><EvalResult rec={last} /></div>}
    </BottomSheet>
  );
}

function EvalHistory({ items }: { items: EvalRecord[] }) {
  if (!items.length) return null;
  return (
    <section data-eval-history className="mb-3 rounded-2xl border border-zinc-200 p-3 dark:border-zinc-800">
      <h4 className="text-xs font-semibold">試しに動かした履歴</h4>
      <ul className="mt-2 grid gap-2">
        {items.slice(0, 5).map((h) => <li key={`${h.at}-${h.pod_id}`}><p className="mb-1 text-[11px] text-zinc-500">{new Date(h.at * 1000).toLocaleString("ja-JP")}</p><EvalResult rec={h} /></li>)}
      </ul>
    </section>
  );
}

/** 一覧の 1 行ぶんの値（選んだ形で決まる）。費用・性能・容量・名前の並べ替えもこの値で行う。 */
interface Line { row: CatalogRow; plan?: CatalogPlan; ok: boolean; reason: string; note: string; cost: number | null; tokS: number | null; scale: number | null; size: number | null }
const SORTS = { cost: "費用", perf: "性能", size: "容量", name: "名前" } as const;
type SortKey = keyof typeof SORTS;

function lineOf(row: CatalogRow, shape: Shape): Line {
  const plan = row.plans[shape];
  // 形ごとの可否と理由は backend（runpod_engines.shape_support）の shapes が正。無い古い応答だけ plan から決める。
  const sup = row.shapes?.[shape];
  const ok = !!row.serve && (sup ? sup.ok : true) && !!plan?.ok;
  const reason = !row.serve ? `用意できません: ${row.serve_note}`
    : sup && !sup.ok ? `${SHAPE_LABEL[shape]}は使えません: ${sup.reason}`
      : ok ? "" : `${SHAPE_LABEL[shape]}では用意できません: ${plan?.reason ?? "価格・在庫が未確認"}`;
  const note = ok && sup?.reason ? sup.reason : "";
  return { row, plan, ok, reason, note, cost: ok ? plan!.rate_per_hr ?? null : null, tokS: row.measured?.tok_s ?? null, scale: row.active_b ?? row.params_b ?? null, size: row.weights_gb };
}
/** null は昇順でも降順でも最後。性能は「実測の tok/s がある行」を先、無い行は規模（B）。 */
function compareLines(key: SortKey, dir: 1 | -1) {
  const num = (x: number | null, y: number | null) => (x == null && y == null ? 0 : x == null ? 1 : y == null ? -1 : (x - y) * dir);
  return (x: Line, y: Line): number => {
    const r = key === "name" ? x.row.title.localeCompare(y.row.title, "ja") * dir
      : key === "cost" ? num(x.cost, y.cost) : key === "size" ? num(x.size, y.size)
        : (x.tokS != null) !== (y.tokS != null) ? (x.tokS != null ? -1 : 1) : x.tokS != null ? num(x.tokS, y.tokS) : num(x.scale, y.scale);
    return r || x.row.title.localeCompare(y.row.title, "ja");
  };
}

const ENGINE_LABEL: Record<string, string> = { strata: "Strata", maya: "Maya" };
function EngineLine({ row }: { row: CatalogRow }) {
  if (!row.engine || row.engine === "vllm") return null;
  return (
    <p data-catalog-engine className="text-[11px] text-zinc-600 dark:text-zinc-300">
      エンジン: {ENGINE_LABEL[row.engine]}（GPU 1 枚＋RAM {row.ram_gb ?? "?"} GB＋ディスク {row.disk_gb ?? "?"} GB）・ボリューム {row.volume_gb ?? "?"} GB は月 {row.volume_usd_month ?? "?"} ドル（Pod を消しても残る）
    </p>
  );
}
const gbText = (n: number | null | undefined) => (n == null ? "—" : `約 ${n} GB`);
function Cells({ l }: { l: Line }) {
  const m = l.row.measured;
  return {
    size: <><span data-cell="weights">重み {gbText(l.row.weights_gb)}</span><span className="block text-[11px] text-zinc-500" data-cell="vram">VRAM {gbText(l.row.vram_need_gb)}</span></>,
    cost: l.ok ? <><b data-cell="rate">{l.plan!.rate_per_hr!.toFixed(2)} ドル/時間</b><span className="block whitespace-nowrap text-[11px] text-zinc-500">{l.plan!.hours} 時間で約 {l.plan!.est_usd!.toFixed(2)} ドル</span></> : <span data-cell="rate">—</span>,
    perf: m?.tok_s != null ? <><b data-cell="perf">{m.tok_s.toFixed(1)} tok/s</b><span className="block text-[11px] text-zinc-500">実測</span></>
      : m?.dims != null ? <><b data-cell="perf">{m.dims} 次元</b><span className="block text-[11px] text-zinc-500">実測</span></>
        : l.scale != null ? <><span data-cell="perf">—</span><span className="block text-[11px] text-zinc-500">{l.row.active_b != null ? `有効 ${l.row.active_b}B` : `${l.row.params_b}B`}</span></> : <span data-cell="perf">—</span>,
    gpu: l.ok ? <span data-cell="gpu" className="break-words">{l.plan!.gpu} ×{l.plan!.count}</span> : <span data-cell="gpu">—</span>,
  };
}
type RowActions = { shape: Shape; expert: boolean; uses: Record<string, string>; onPrepare: () => void; onEval: () => void };

function Buttons({ l, shape, onPrepare, onEval }: { l: Line; shape: Shape; onPrepare: () => void; onEval: () => void }) {
  const evalOk = l.row.eval_ok && !!l.row.plans.pod?.ok && (l.row.shapes?.pod.ok ?? true);
  return (
    <div className="flex min-w-0 flex-wrap gap-2">
      {l.row.eval_ok && <button type="button" data-catalog-eval disabled={!evalOk} onClick={onEval} title="最小の Pod で 1 回だけ動かして測り、必ず消します"
        className="min-h-11 min-w-[7rem] flex-1 rounded-xl border border-zinc-300 px-3 text-xs font-medium disabled:opacity-40 dark:border-zinc-700">試しに動かす</button>}
      <button type="button" data-catalog-go={shape} disabled={!l.ok} onClick={onPrepare}
        className="min-h-11 min-w-[7rem] flex-1 rounded-xl bg-accent-600 px-3 text-xs font-medium text-white disabled:opacity-40">用意する</button>
    </div>
  );
}

function Detail({ l, uses, shape }: { l: Line; uses: Record<string, string>; shape: Shape }) {
  const r = l.row;
  const options = l.plan?.options ?? [];
  return (
    <dl data-catalog-detail className="grid min-w-0 gap-0.5 text-[11px] text-zinc-500">
      <div className="break-all">{r.model || "重みは未公開"}・用途: {r.use.map((u) => uses[u] ?? u).join("・")}</div>
      <div>ライセンス: {r.license || "未確認"}・量子化: {r.quant || "-"}・総 {r.params_b ?? "?"}B／有効 {r.active_b ?? "-"}B</div>
      {options.length > 0 && <div className="break-words">{SHAPE_LABEL[shape]}の GPU 候補: {options.map((o) => `${o.name}×${o.count} ${o.rate_per_hr.toFixed(2)} ドル/時間（${AVAIL[o.availability] ?? "在庫 未確認"}）`).join(" ／ ")}（選ぶのは「用意する」「試しに動かす」の中）</div>}
      {r.notes && <div className="break-words">{r.notes}</div>}
      <div className="break-all">出典: <a className="underline" href={r.source} target="_blank" rel="noreferrer">{r.source}</a></div>
    </dl>
  );
}

/** 1 行 = 1 件。PC は表の行、スマホはカード（項目は 2 列で詰める）。 */
function CardRow({ l, a, open, toggle }: { l: Line; a: RowActions; open: boolean; toggle: () => void }) {
  const c = Cells({ l });
  return (
    <li data-catalog-row={l.row.id} data-catalog-ok={l.ok ? "1" : "0"} className={`min-w-0 rounded-2xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-zinc-900 ${l.ok ? "" : "opacity-60"}`}>
      <h4 className="min-w-0 break-words text-sm font-semibold">{l.row.title}</h4>
      <p className="text-[11px] text-zinc-500">{l.row.use.map((u) => a.uses[u] ?? u).join("・")}</p>
      <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-2 text-xs">
        <div className="min-w-0"><p className="text-[10px] text-zinc-500">容量</p>{c.size}</div>
        <div className="min-w-0"><p className="text-[10px] text-zinc-500">費用</p>{c.cost}</div>
        <div className="min-w-0"><p className="text-[10px] text-zinc-500">性能</p>{c.perf}</div>
        <div className="min-w-0"><p className="text-[10px] text-zinc-500">GPU（最安）</p>{c.gpu}</div>
      </div>
      <div className="mt-2"><EngineLine row={l.row} /></div>
      {l.reason && <p data-catalog-unavailable className="mt-2 break-words text-xs text-zinc-600 dark:text-zinc-300">{l.reason}</p>}
      {l.note && <p data-catalog-note className="mt-1 break-words text-[11px] text-zinc-500">{l.note}</p>}
      <div className="mt-2"><Buttons l={l} shape={a.shape} onPrepare={a.onPrepare} onEval={a.onEval} /></div>
      <button type="button" data-catalog-open aria-expanded={open} onClick={toggle} className="mt-1 min-h-11 text-xs text-zinc-500 underline">{open ? "閉じる" : "細かい内容"}</button>
      {open && <Detail l={l} uses={a.uses} shape={a.shape} />}
    </li>
  );
}

function TableRows({ lines, a, openIds, toggle }: { lines: Line[]; a: (l: Line) => RowActions; openIds: Set<string>; toggle: (id: string) => void }) {
  return (
    <div className="overflow-x-auto rounded-2xl border border-zinc-200 dark:border-zinc-800">
      <table data-catalog-table className="w-full min-w-0 table-fixed text-left text-xs">
        <thead className="bg-zinc-50 text-[11px] text-zinc-500 dark:bg-zinc-800/60">
          <tr><th className="w-[23%] p-2">名前・用途</th><th className="w-[13%] p-2">容量</th><th className="w-[19%] p-2">費用</th><th className="w-[11%] p-2">性能</th><th className="w-[13%] p-2">GPU（最安）</th><th className="w-[21%] p-2">操作</th></tr>
        </thead>
        {lines.map((l) => {
          const act = a(l);
          const c = Cells({ l });
          const open = openIds.has(l.row.id);
          return (
            <tbody key={l.row.id} data-catalog-row={l.row.id} data-catalog-ok={l.ok ? "1" : "0"} className="border-t border-zinc-200 align-top dark:border-zinc-800">
              <tr className={l.ok ? "" : "opacity-60"}>
                <td className="min-w-0 p-2"><b className="break-words text-sm">{l.row.title}</b><span className="block text-[11px] text-zinc-500">{l.row.use.map((u) => act.uses[u] ?? u).join("・")}</span>
                  <button type="button" data-catalog-open aria-expanded={open} onClick={() => toggle(l.row.id)} className="min-h-11 text-[11px] text-zinc-500 underline">{open ? "閉じる" : "細かい内容"}</button></td>
                <td className="p-2">{c.size}</td><td className="p-2">{c.cost}</td><td className="p-2">{c.perf}</td><td className="p-2">{c.gpu}</td>
                <td className="p-2"><Buttons l={l} shape={act.shape} onPrepare={act.onPrepare} onEval={act.onEval} /></td>
              </tr>
              {(l.reason || l.note || l.row.engine !== "vllm" && l.row.engine || open) && <tr className={l.ok ? "" : "opacity-80"}><td colSpan={6} className="min-w-0 px-2 pb-2">
                <EngineLine row={l.row} />
                {l.note && <p data-catalog-note className="break-words text-[11px] text-zinc-500">{l.note}</p>}
                {l.reason && <p data-catalog-unavailable className="break-words text-xs text-zinc-600 dark:text-zinc-300">{l.reason}</p>}
                {open && <Detail l={l} uses={act.uses} shape={act.shape} />}</td></tr>}
            </tbody>
          );
        })}
      </table>
    </div>
  );
}

function useWide() {
  const q = "(min-width: 900px)";
  const [wide, setWide] = useState(() => typeof window !== "undefined" && window.matchMedia(q).matches);
  useEffect(() => { const m = window.matchMedia(q); const f = () => setWide(m.matches); m.addEventListener("change", f); f(); return () => m.removeEventListener("change", f); }, []);
  return wide;
}

export function RunpodCatalogPanel() {
  const expert = useExpert();
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const { data, isLoading, error } = useQuery({ queryKey: runpodCatalogKey, queryFn: fetchRunpodCatalog, staleTime: 60_000 });
  const [use, setUse] = useState("all");
  const [shape, setShape] = useState<Shape>("pod");
  const [sortKey, setSortKey] = useState<SortKey>("cost");
  const [dir, setDir] = useState<1 | -1>(1);
  const [openIds, setOpenIds] = useState<Set<string>>(new Set());
  const wide = useWide();
  const [sheet, setSheet] = useState<{ row: CatalogRow; shape: Shape } | null>(null);
  const [evalRow, setEvalRow] = useState<CatalogRow | null>(null);
  const evals = useQuery({ queryKey: runpodEvalsKey, queryFn: fetchRunpodEvals, refetchInterval: (q) => (q.state.data?.running ? 3000 : false) });
  const limit5 = useMutation({
    mutationFn: () => saveRunpodSettings({ daily_limit_usd: 5 }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: runpodCatalogKey }); qc.invalidateQueries({ queryKey: runpodKey }); show("1 日の上限を 5 ドルにしました"); },
    onError: (e) => show(e instanceof Error ? e.message : "変えられませんでした", "error"),
  });
  if (isLoading) return <Skeleton className="h-40 w-full" />;
  if (error || !data) return <p className="text-sm text-red-600">目録を読めませんでした</p>;
  const cat: RunpodCatalog = data;
  const lines = cat.rows.filter((r) => use === "all" || r.use.includes(use)).map((r) => lineOf(r, shape)).sort((x, y) => (x.ok === y.ok ? compareLines(sortKey, dir)(x, y) : x.ok ? -1 : 1));
  const toggle = (id: string) => setOpenIds((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const actions = (l: Line): RowActions => ({ shape, expert, uses: cat.uses, onPrepare: () => setSheet({ row: l.row, shape }), onEval: () => setEvalRow(l.row) });
  const isOpen = (id: string) => expert || openIds.has(id);
  return (
    <div data-runpod-catalog className="min-w-0">
      <section className="mb-3 rounded-2xl border border-zinc-200 p-3 text-sm dark:border-zinc-800">
        <p data-catalog-oneline className="break-words">{cat.guide.one_line}</p>
        <p className="mt-1 text-xs text-zinc-600 dark:text-zinc-300">
          今日 {usd(cat.spend_today)}{cat.daily_limit_usd ? ` / 1 日の上限 ${usd(cat.daily_limit_usd)}（残り ${usd(cat.remaining_usd)}）` : "・1 日の上限が未設定です"}
        </p>
        {!cat.daily_limit_usd && cat.key_set && (
          <button type="button" className={`mt-2 ${secondaryButtonClass}`} disabled={limit5.isPending} onClick={() => limit5.mutate()}>1 日の上限を 5 ドルにする</button>
        )}
        {cat.live_note && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">{cat.live_note}</p>}
        {expert && (
          <div data-catalog-guide className="mt-3 border-t border-zinc-200 pt-2 text-xs dark:border-zinc-800">
            <h4 className="font-semibold">選び方の決まり</h4>
            <ul className="mt-1 grid gap-1.5">
              {cat.guide.rules.map((r) => <li key={r.when} className="break-words"><b>{r.choose === "none" ? "RunPod へ送らない" : SHAPE_LABEL[r.choose]}</b>: {r.when}<br /><span className="text-zinc-500">{r.why}</span></li>)}
            </ul>
            <ul className="mt-2 grid list-disc gap-1 pl-4 text-zinc-600 dark:text-zinc-300">
              {cat.guide.details.map((d) => <li key={d} className="break-words">{d}</li>)}
            </ul>
            <p className="mt-2 break-all text-[11px] text-zinc-500">目録の版 {cat.version}・出典: {Object.values(cat.guide.sources).join(" ・ ")}</p>
          </div>
        )}
      </section>
      <div data-catalog-controls className="mb-3 flex min-w-0 flex-wrap items-center gap-2">
        <div role="group" aria-label="形" className="flex rounded-full bg-zinc-100 p-0.5 dark:bg-zinc-800">
          {(["pod", "serverless"] as const).map((k) => (
            <button key={k} type="button" data-catalog-shape={k} aria-pressed={shape === k} onClick={() => setShape(k)}
              className={`min-h-11 rounded-full px-4 text-xs font-medium ${shape === k ? "bg-accent-600 text-white" : ""}`}>{k === "pod" ? "Pod" : "サーバーレス"}</button>
          ))}
        </div>
        <label className="flex shrink-0 items-center gap-1 text-xs">並べ替え
          <select data-catalog-sort value={sortKey} onChange={(e) => setSortKey(e.target.value as SortKey)} className="min-h-11 rounded-xl border border-zinc-300 bg-white px-2 text-xs dark:border-zinc-700 dark:bg-zinc-900">
            {Object.entries(SORTS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <button type="button" data-catalog-dir aria-label={dir === 1 ? "昇順（押すと降順）" : "降順（押すと昇順）"} onClick={() => setDir((d) => (d === 1 ? -1 : 1))}
          className="min-h-11 shrink-0 whitespace-nowrap rounded-xl border border-zinc-300 px-2 text-xs dark:border-zinc-700">{dir === 1 ? "昇順↑" : "降順↓"}</button>
      </div>
      <div className="mb-3 flex flex-wrap gap-2" role="group" aria-label="用途で絞る">
        {[["all", "すべて"], ...Object.entries(cat.uses)].map(([id, label]) => (
          <button key={id} type="button" aria-pressed={use === id} onClick={() => setUse(id)}
            className={`min-h-11 rounded-full px-3 text-xs font-medium ${use === id ? "bg-accent-600 text-white" : "bg-zinc-100 dark:bg-zinc-800"}`}>{label}</button>
        ))}
      </div>
      {evals.data?.running && <p data-eval-running className="mb-3 rounded-xl bg-accent-50 p-2 text-xs dark:bg-accent-900/20">試しに動かしています: {evals.data.running.title}（数分かかります。終わると Pod は自動で消えます）</p>}
      <EvalHistory items={evals.data?.history ?? []} />
      {wide
        ? <TableRows lines={lines} a={actions} openIds={expert ? new Set(lines.map((l) => l.row.id)) : openIds} toggle={toggle} />
        : <ul data-catalog-list className="grid gap-3">{lines.map((l) => <CardRow key={l.row.id} l={l} a={actions(l)} open={isOpen(l.row.id)} toggle={() => toggle(l.row.id)} />)}</ul>}
      {evalRow && <EvalSheet row={evalRow} onClose={() => setEvalRow(null)} />}
      {sheet && <PrepareSheet row={sheet.row} shape={sheet.shape} onClose={() => setSheet(null)} />}
    </div>
  );
}
