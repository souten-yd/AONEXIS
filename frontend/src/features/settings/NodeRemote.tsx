/** 推論の機械の「代理（node-agent）」の遠隔操作（2026-12-19 利用者の依頼）。
 *  普段: 状態の印（版・ゲーム中・配信中・電源の操作中・要対応）と、その他メニュー（眠らせる・再起動・電源を切る）だけ。
 *  エキスパート: 診断の要約・ログ・更新と戻す・モデルの管理。重い表示は開いたときだけ取る。 */
import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ConfirmDialog, DropdownMenu } from "../../components/ui";
import { useToasts } from "../../stores";
import {
  type InferenceNode, type NodeDiag, type NodeLogSource, type PowerAction, NodeOpError,
  fetchNodeDiag, fetchNodeLogs, fetchNodeModels, nodeDiagKey, nodeLogsKey, nodeModelOp, nodeModelsKey, nodesKey, powerNode, rollbackNodeAgent, updateNodeAgent,
} from "../../api/inferenceNodes";
import { NodeCachePanel } from "./NodeCache";
import { settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

const btn = "min-h-10 whitespace-nowrap rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";
const chip = "rounded-full px-2 py-0.5 text-[11px] font-normal tabular-nums";
const errMsg = (e: unknown, fallback = "操作できませんでした") => (e instanceof Error ? e.message : fallback);

/** 電源を操作できる相手か（ペア済みで応答している代理か、電源を任せてくれた AONEXIS）。 */
export const isRemoteReady = (n: InferenceNode) => !!n.remote?.lent_power || (!!n.remote?.paired && !!n.remote.agent);
/** 電源を任されていても、相手の OS が許していなくてできない操作（無ければ空）。 */
export const refusedPower = (n: InferenceNode) => (n.remote?.lent_power
  ? ([["can_suspend", "眠らせる"], ["can_poweroff", "電源を切る"]] as const).filter(([key]) => n.agent_power?.[key] === false).map(([, label]) => `「${label}」`).join("") : "");
/** 設定・モデル・電源・更新をしてよい鍵か（役割が primary か不明のとき）。 */
export const canManage = (n: InferenceNode) => n.remote?.can_manage !== false;
/** 相手の機械から見た、この AONEXIS の役割（相手の機械の役割に読めないよう、主語を付ける）。 */
const ROLE: Record<string, string> = { primary: "この AONEXIS が司令塔", controller: "この AONEXIS は司令塔の候補", user: "この AONEXIS は使うだけ" };

const POWER: Record<PowerAction, { menu: string; title: string; message: string; done: string; confirm: string }> = {
  suspend: { menu: "眠らせる", title: "眠らせますか", message: "スリープさせます。起こすには Wake-on-LAN が要ります。", done: "眠らせています", confirm: "眠らせる" },
  reboot: { menu: "再起動", title: "再起動しますか", message: "機械を再起動します。動いている推論は中断されます。", done: "再起動しています", confirm: "再起動する" },
  poweroff: { menu: "電源を切る", title: "電源を切りますか", message: "機械の電源を切ります。再び使うには手で（または Wake-on-LAN で）起こす必要があります。", done: "電源を切っています", confirm: "電源を切る" },
};

/** 名前の横に出す印。要対応（alerts）は普段も出す。 */
export function RemoteMarks({ node }: { node: InferenceNode }) {
  const r = node.remote;
  if (!r?.paired || !r.agent) return null;
  const reason = node.busy_reason;
  return (
    <span className="ml-2 inline-flex flex-wrap items-center gap-1 align-middle" data-testid={`remote-marks-${node.id}`}>
      {reason === "gaming" && <span className={`${chip} bg-amber-500/15 text-amber-700 dark:text-amber-300`}>ゲーム中</span>}
      {reason === "streaming" && <span className={`${chip} bg-amber-500/15 text-amber-700 dark:text-amber-300`}>配信中</span>}
      {reason === "power" && <span className={`${chip} bg-sky-500/15 text-sky-700 dark:text-sky-300`}>電源の操作中</span>}
      {r.role && <span className={`${chip} bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300`} data-testid={`remote-role-${node.id}`}>{ROLE[r.role] ?? `この AONEXIS の役割: ${r.role}`}</span>}
      {r.agent_version && <span className={`${chip} bg-zinc-100 font-mono text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300`}>代理 {r.agent_version}</span>}
      {r.alerts > 0 && <span className={`${chip} bg-red-500/15 text-red-700 dark:text-red-300`}>要対応 {r.alerts}</span>}
    </span>
  );
}

/** その他メニュー（眠らせる・再起動・電源を切る）。確認つき。ゲーム中（409）は強行の確認、配信中は理由だけ。 */
export function RemotePowerMenu({ node, onChanged }: { node: InferenceNode; onChanged: () => void }) {
  const show = useToasts((s) => s.show);
  const [pending, setPending] = useState<PowerAction | null>(null);
  const [force, setForce] = useState<{ action: PowerAction; reason: string } | null>(null);
  const [blocked, setBlocked] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: ({ action, force: f }: { action: PowerAction; force: boolean }) => powerNode(node.id, action, f),
    onSuccess: (_d, v) => { setPending(null); setForce(null); onChanged(); show(`${node.name}: ${POWER[v.action].done}`); },
    onError: (e, v) => {
      setPending(null);
      const code = e instanceof NodeOpError ? e.code : "";
      if (e instanceof NodeOpError && e.status === 409 && (code === "gaming" || (!code && /ゲーム/.test(e.message)))) { setForce({ action: v.action, reason: e.message }); return; }
      if (code === "streaming") { setBlocked(e instanceof Error ? e.message : "配信中のため操作できません"); return; }
      setForce(null);
      show(errMsg(e), "error");
    },
  });
  if (["asleep", "waking", "disabled"].includes(node.status)) return null;
  if (!canManage(node)) return <span className="max-w-full text-xs text-zinc-500" data-testid={`power-disabled-${node.id}`}>電源の操作は使えません（{ROLE[node.remote?.role ?? ""] ?? "この AONEXIS は司令塔ではありません"}）</span>;
  const caps = node.agent_power;     // 6 桁でつないだとき代理が申告した能力。false と分かっている操作は出さない（unknown・無いときは出す）
  const can = (a: PowerAction) => !(a === "reboot" && node.remote?.lent_power) && (!caps || caps[a === "suspend" ? "can_suspend" : a === "reboot" ? "can_reboot" : "can_poweroff"] !== false);
  const items = (["suspend", "reboot", "poweroff"] as PowerAction[]).filter(can).map((a) => ({ label: POWER[a].menu, danger: true, onSelect: () => setPending(a) }));
  if (items.length === 0) return node.remote?.lent_power ? <span className="max-w-full text-xs text-zinc-500" data-testid={`power-disabled-${node.id}`}>電源の操作は使えません（相手の OS が許していません）</span> : null;
  return (
    <>
      <DropdownMenu ariaLabel={`${node.name} のその他の操作`} trigger="⋯" items={items} />
      {pending && (
        <ConfirmDialog title={POWER[pending].title} message={`${node.name}: ${POWER[pending].message}`} confirmLabel={POWER[pending].confirm}
          busy={run.isPending} onConfirm={() => run.mutate({ action: pending, force: false })} onClose={() => setPending(null)} />
      )}
      {force && (
        <ConfirmDialog title="ゲーム中です。強行しますか" message={`${force.reason || "ゲーム中です"}。続けると遊んでいる内容が失われることがあります。`}
          confirmLabel="強行する" busy={run.isPending} onConfirm={() => run.mutate({ action: force.action, force: true })} onClose={() => setForce(null)} />
      )}
      {blocked && (
        <ConfirmDialog title="配信中のため操作できません" message={blocked} confirmLabel="閉じる" cancelLabel="やめる" danger={false} onConfirm={() => setBlocked(null)} onClose={() => setBlocked(null)} />
      )}
    </>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-lg border border-zinc-100 dark:border-zinc-800">
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)} className="flex min-h-10 w-full items-center justify-between px-2.5 text-left text-xs font-medium">
        <span>{title}</span><span aria-hidden>{open ? "−" : "+"}</span>
      </button>
      {open && <div className="border-t border-zinc-100 px-2.5 py-2 dark:border-zinc-800">{children}</div>}
    </div>
  );
}

/** エキスパート: 代理の詳細（行を開くと）。paired でない代理は理由だけ出す。 */
export function RemoteExpert({ node }: { node: InferenceNode }) {
  const r = node.remote;
  if (!r || typeof r.lent_power === "boolean") return null;      // 代理の無い AONEXIS
  if (!r.paired) return <p className="text-xs text-zinc-500" data-testid={`remote-unpaired-${node.id}`}>代理の操作: 使えません（{r.reason || "ペアしていません"}）</p>;
  if (!r.agent) return <p className="text-xs text-zinc-500">代理の操作: 代理が応答していません{r.reason ? `（${r.reason}）` : ""}</p>;
  return (
    <div className="space-y-1.5" data-testid={`remote-expert-${node.id}`}>
      <p className="text-xs font-semibold text-zinc-700 dark:text-zinc-300">代理（node-agent）</p>
      <Section title="診断"><DiagPanel node={node} /></Section>
      <Section title="ログ"><LogsPanel node={node} /></Section>
      {canManage(node)
        ? <>
            <Section title="更新と戻す"><UpdatePanel node={node} /></Section>
            <Section title="モデル"><ModelsPanel node={node} /></Section>
            <Section title="モデルの保存と取得（共有から）"><NodeCachePanel node={node} /></Section>
          </>
        : <p className="text-xs text-amber-700 dark:text-amber-300" data-testid={`manage-disabled-${node.id}`}>更新・モデルの操作は使えません: {r.manage_reason || "この AONEXIS は司令塔ではありません"}</p>}
    </div>
  );
}

const mb = (v?: number | null) => (typeof v === "number" ? `${(v / 1024).toFixed(1)} GB` : "-");
const Row = ({ k, children }: { k: string; children: ReactNode }) => (
  <div className="flex flex-wrap gap-x-2 py-0.5"><dt className="w-28 shrink-0 text-zinc-500">{k}</dt><dd className="min-w-0 flex-1 break-words tabular-nums">{children}</dd></div>
);

function DiagPanel({ node }: { node: InferenceNode }) {
  const q = useQuery({ queryKey: nodeDiagKey(node.id), queryFn: () => fetchNodeDiag(node.id) });
  if (q.isError) return <p className="text-xs text-red-600">診断を取れませんでした: {errMsg(q.error)}</p>;
  if (!q.data) return <p className={settingsHintClass}>読み込み中…</p>;
  const d: NodeDiag = q.data.diag;
  const rs = d.restarts, g = d.gpu, m = d.memory;
  const warnings = d.warnings ?? [];
  const recent = d.errors?.recent ?? [];
  return (
    <div className="text-xs" data-testid={`diag-${node.id}`}>
      <dl>
        <Row k="版">{d.current ?? d.version ?? "-"}</Row>
        <Row k="最後に正常だった版">{d.lkg || "-"}</Row>
        <Row k="悪い版">{d.bad_versions && d.bad_versions.length > 0 ? d.bad_versions.join(", ") : "なし"}</Row>
        <Row k="24 時間">再起動 {rs?.starts_24h ?? 0} 回・異常終了 {rs?.crashes_24h ?? 0} 回</Row>
        <Row k="子の状態">{d.child?.state ?? "-"}{d.child?.loaded ? `・読み込み済み ${d.child.loaded.join(", ") || "なし"}` : ""}{d.child?.last_error ? `・${d.child.last_error}` : ""}</Row>
        {g && <Row k="GPU">{[g.vendor, `VRAM ${mb(g.vram_used_mb)}/${mb(g.vram_total_mb)}`, typeof g.busy_percent === "number" ? `使用率 ${g.busy_percent}%` : null, typeof g.temp_c === "number" ? `${Math.round(g.temp_c)}℃` : null].filter(Boolean).join("・")}</Row>}
        {m && <Row k="メモリ">空き {mb(m.available_mb)} / {mb(m.total_mb)}・代理 RSS {typeof m.core_rss_kb === "number" ? `${(m.core_rss_kb / 1024).toFixed(0)} MB` : "-"}</Row>}
        {(d.disk ?? []).map((x) => <Row key={x.path} k="ディスク"><span className="font-mono">{x.path}</span> 空き {x.free_gb.toFixed(0)}/{x.total_gb.toFixed(0)} GB</Row>)}
        {d.clock && <Row k="時刻">{typeof d.clock.time === "number" ? new Date(d.clock.time * 1000).toLocaleString() : "-"}・同期 {d.clock.ntp_synced === true ? "済み" : d.clock.ntp_synced === false ? "されていません" : "不明"}</Row>}
        {d.cert?.not_after && <Row k="証明書の期限">{d.cert.not_after}</Row>}
        {d.gaming && <Row k={d.reason === "streaming" ? "配信" : "ゲーム"}>{d.game?.name || d.game?.app_id || (d.reason === "streaming" ? "配信中" : "ゲーム中")}</Row>}
      </dl>
      {warnings.length > 0 && <ul className="mt-1 list-disc pl-4 text-amber-700 dark:text-amber-300">{warnings.map((w, i) => <li key={i} className="break-words">{w}</li>)}</ul>}
      {recent.length > 0 && (
        <div className="mt-1"><p className="text-zinc-500">最近の異常</p>
          <ul className="font-mono text-[11px]">{recent.slice(-5).reverse().map((e, i) => <li key={i} className="break-all">{String(e.at ?? "")} {e.kind}</li>)}</ul></div>
      )}
      {q.data.alerts.length > 0 && (
        <div className="mt-1"><p className="text-red-600">要対応</p>
          <ul className="list-disc pl-4">{q.data.alerts.map((a, i) => <li key={i} className="break-words">{a.text}</li>)}</ul></div>
      )}
    </div>
  );
}

function LogsPanel({ node }: { node: InferenceNode }) {
  const [source, setSource] = useState<NodeLogSource>("agent");
  const q = useQuery({ queryKey: nodeLogsKey(node.id, source, 100), queryFn: () => fetchNodeLogs(node.id, source, 100) });
  return (
    <div className="space-y-1.5">
      <select aria-label="ログの種類" className={settingsSelectClass} value={source} onChange={(e) => setSource(e.target.value as NodeLogSource)}>
        {(["agent", "server", "audit", "events", "starts"] as NodeLogSource[]).map((s) => <option key={s} value={s}>{s}</option>)}
      </select>
      {q.isError ? <p className="text-xs text-red-600">{errMsg(q.error, "ログを取れませんでした")}</p>
        : <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-zinc-50 p-2 font-mono text-[11px] dark:bg-zinc-900">{q.data ? (q.data.lines.join("\n") || "（空）") : "読み込み中…"}</pre>}
    </div>
  );
}

function UpdatePanel({ node }: { node: InferenceNode }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const [version, setVersion] = useState("");
  const [dev, setDev] = useState(false);
  const [allowBad, setAllowBad] = useState(false);
  const [confirm, setConfirm] = useState<"update" | "rollback" | null>(null);
  const after = () => { setConfirm(null); qc.invalidateQueries({ queryKey: nodesKey }); qc.invalidateQueries({ queryKey: nodeDiagKey(node.id) }); };
  const update = useMutation({
    mutationFn: () => updateNodeAgent(node.id, { ...(version.trim() ? { version: version.trim() } : {}), ...(dev ? { dev: true } : {}), ...(allowBad ? { allow_bad: true } : {}) }),
    onSuccess: (r) => { after(); show(`更新を依頼しました${r.sent_version ? `（${r.sent_version}）` : ""}`); },
    onError: (e) => { setConfirm(null); show(errMsg(e), "error"); },
  });
  const rollback = useMutation({
    mutationFn: () => rollbackNodeAgent(node.id),
    onSuccess: () => { after(); show("前の版へ戻すよう依頼しました"); },
    onError: (e) => { setConfirm(null); show(errMsg(e), "error"); },
  });
  return (
    <div className="space-y-2 text-xs">
      <label className="block">版の指定（空なら最新）
        <input className={`${settingsInputClass} mt-1`} value={version} onChange={(e) => setVersion(e.target.value)} placeholder="例 0.12.3" />
      </label>
      <label className="flex min-h-10 items-center gap-2"><input type="checkbox" checked={dev} onChange={(e) => setDev(e.target.checked)} />開発用の更新</label>
      <label className="flex min-h-10 items-center gap-2"><input type="checkbox" checked={allowBad} onChange={(e) => setAllowBad(e.target.checked)} />悪い版でも入れる</label>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} onClick={() => setConfirm("update")}>代理を更新</button>
        <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} onClick={() => setConfirm("rollback")}>前の版へ戻す</button>
      </div>
      {confirm === "update" && <ConfirmDialog title="代理を更新しますか" message={`${node.name} の代理を${version.trim() ? ` ${version.trim()} に` : "最新に"}更新します。代理が再起動します。`} confirmLabel="更新する" danger={false} busy={update.isPending} onConfirm={() => update.mutate()} onClose={() => setConfirm(null)} />}
      {confirm === "rollback" && <ConfirmDialog title="前の版へ戻しますか" message={`${node.name} の代理を前の版へ戻します。代理が再起動します。`} confirmLabel="戻す" busy={rollback.isPending} onConfirm={() => rollback.mutate()} onClose={() => setConfirm(null)} />}
    </div>
  );
}

function ModelsPanel({ node }: { node: InferenceNode }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const q = useQuery({ queryKey: nodeModelsKey(node.id), queryFn: () => fetchNodeModels(node.id) });
  const [del, setDel] = useState<string | null>(null);
  const [file, setFile] = useState("");
  const [alias, setAlias] = useState("");
  const op = useMutation({
    mutationFn: (v: { op: "add" | "remove" | "load" | "unload"; body: Parameters<typeof nodeModelOp>[2]; done: string }) => nodeModelOp(node.id, v.op, v.body),
    onSuccess: (_d, v) => { setDel(null); qc.invalidateQueries({ queryKey: nodeModelsKey(node.id) }); qc.invalidateQueries({ queryKey: nodesKey }); show(v.done); },
    onError: (e) => { setDel(null); show(errMsg(e), "error"); },
  });
  if (q.isError) return <p className="text-xs text-red-600">{errMsg(q.error, "モデルの一覧を取れませんでした")}</p>;
  if (!q.data) return <p className={settingsHintClass}>読み込み中…</p>;
  return (
    <div className="space-y-2 text-xs">
      {q.data.disk && <p className="tabular-nums text-zinc-500">ディスクの空き {q.data.disk.free_gb.toFixed(0)}/{q.data.disk.total_gb.toFixed(0)} GB</p>}
      <ul className="space-y-1.5">
        {q.data.models.map((m) => (
          <li key={m.id} className="rounded-lg border border-zinc-100 p-2 dark:border-zinc-800">
            <p className="break-all font-mono text-[11px]">{m.id}{m.loaded && <span className={`${chip} ml-1 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300`}>載っています</span>}</p>
            <p className="tabular-nums text-zinc-500">{[m.quant, typeof m.size_mb === "number" ? mb(m.size_mb) : null, m.ctx ? `ctx ${m.ctx}` : null, m.fits_vram === false ? "VRAM に収まりません" : null].filter(Boolean).join("・")}</p>
            <div className="mt-1 flex flex-wrap gap-2">
              {m.loaded
                ? <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={op.isPending} onClick={() => op.mutate({ op: "unload", body: { model: m.id }, done: `${m.id} を外しました` })}>外す</button>
                : <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={op.isPending} onClick={() => op.mutate({ op: "load", body: { model: m.id }, done: `${m.id} を載せています` })}>載せる</button>}
              <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={op.isPending} onClick={() => op.mutate({ op: "remove", body: { model: m.id }, done: `${m.id} の登録を外しました` })}>登録を外す</button>
              <button type="button" className={`${btn} bg-zinc-100 text-red-600 dark:bg-zinc-800`} disabled={op.isPending} onClick={() => setDel(m.id)}>ファイルも消す</button>
            </div>
          </li>
        ))}
        {q.data.models.length === 0 && <li className="text-zinc-500">モデルはありません。</li>}
      </ul>
      <div className="space-y-1.5">
        <input aria-label="追加するモデルのファイル" className={settingsInputClass} placeholder="ファイル名（登録する）" value={file} onChange={(e) => setFile(e.target.value)} />
        <input aria-label="追加するモデルの名前" className={settingsInputClass} placeholder="名前（任意）" value={alias} onChange={(e) => setAlias(e.target.value)} />
        <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={!file.trim() || op.isPending}
          onClick={() => op.mutate({ op: "add", body: { file: file.trim(), ...(alias.trim() ? { alias: alias.trim() } : {}) }, done: "モデルを登録しました" })}>登録する</button>
      </div>
      {del && <ConfirmDialog title="ファイルも消しますか" message={`${del} の登録を外し、機械の上のファイルも消します。元に戻せません。`} confirmLabel="消す" busy={op.isPending}
        onConfirm={() => op.mutate({ op: "remove", body: { model: del, delete_file: true }, done: `${del} を消しました` })} onClose={() => setDel(null)} />}
    </div>
  );
}
