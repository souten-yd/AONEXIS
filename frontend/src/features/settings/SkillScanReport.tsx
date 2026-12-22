import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { ConfirmDialog, Skeleton } from "../../components/ui";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { useToasts } from "../../stores";

/** スキルの検査の結果の画面（設計書 docs/design-skill-system.md 7.2・8.6）。許可の前に必ず開く。
 *  既定（エキスパート切）: 判定の札・できること・所見（重い順）・中身・出どころ・許可・精密検査。
 *  エキスパート入: 検査ごとの生の結果・ハッシュ・低い所見・再検査。 */

type Verdict = "合格" | "要確認" | "不合格";
interface Finding { rule: string; severity: string; file: string; line: number; message: string; evidence: string }
interface FileRow { path: string; size: number; kind: string; sha256: string }
interface LlmFinding { file?: string; kind?: string; quote?: string; why?: string }
interface Layer { status: string; verdict?: string; model?: string; calls?: number; chars?: number; seconds?: number;
  wall_seconds?: number; by_verdict?: Record<string, number>; errors?: number; findings?: (LlmFinding & Partial<Finding> & { run?: string })[];
  runs?: number; scripts?: number; error?: string; finished_at?: string; run_log?: { run: string; exit: number; seconds: number }[] }
interface Deep { result: string; reason?: string; cli: string; by: string; at: string; model?: string; summary?: string; seconds?: number;
  assessments?: { id: number; assessment: string; why?: string; quote?: string }[]; missed?: string[]; rows?: { id: number; message?: string; file?: string; rule?: string }[] }
interface Progress { running?: boolean; phase?: string; done?: number; total?: number; model?: string }
interface Scan {
  id: string; verdict: Verdict; static_verdict: Verdict; status: string; findings: Finding[]; findings_total: number; files?: FileRow[];
  capabilities: Record<string, unknown>; tree_sha256: string; scanned_at: string; repository: string; ref: string; version: string; license: string;
  source: string; intake_by?: string; approved_by?: string;
  combined: { verdict: Verdict; base_verdict: Verdict; ng_confirmed: boolean; downgraded: boolean; hard_rules: string[]; llm_pending: boolean; box_pending: boolean;
    layers: { static: string; llm: string | null; box: string | null; box_raw: string | null; deep: string | null } };
  update_from?: { version: string; ref: string } | null; diff_available?: boolean; custom?: boolean;
  llm?: Layer; box?: Layer; deep_check?: Deep; deep_ng?: Deep | null; deep_scope: { ok: boolean; reason: string };
  jobs: { llm?: Progress; box?: Progress; deep?: Progress }; content_present: boolean; content_intact: boolean; box_ready?: boolean;
}
interface DiffFile { path: string; kind: string; size?: number; size_before?: number; size_after?: number; added_lines?: number; removed_lines?: number;
  hunks?: string[] | null; truncated?: boolean; head?: string[] }
interface SkillDiff { from: { version: string; ref: string }; to: { version: string; ref: string }; added: DiffFile[]; removed: DiffFile[];
  changed: DiffFile[]; unchanged: number; changed_paths: string[] }
interface FileView { path: string; size: number; kind: string; text?: string; truncated?: boolean; invisible?: number; data_url?: string }
export interface ScanSkill { id: string; name: string; source: string; installed: boolean }

const SCOPES: [string, string][] = [["opencode", "OpenCode"], ["cli_box", "箱の CLI（Claude・Codex）"], ["assistant", "AI アシスタント"],
  ["mcp", "MCP（箱の外の CLI）"], ["workflow", "Workflow"], ["external", "外部クライアント"]];
const DEFAULT_SCOPE = ["opencode", "cli_box", "assistant"];
const SEVERITY: Record<string, { label: string; cls: string; rank: number }> = {
  critical: { label: "重大", cls: "bg-red-100 text-red-700 dark:bg-red-950/60 dark:text-red-300", rank: 4 },
  high: { label: "高", cls: "bg-orange-100 text-orange-700 dark:bg-orange-950/60 dark:text-orange-300", rank: 3 },
  medium: { label: "中", cls: "bg-amber-100 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300", rank: 2 },
  low: { label: "低", cls: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300", rank: 1 },
  info: { label: "情報", cls: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300", rank: 0 },
};
const SOURCE: Record<string, string> = { static: "静的", llm: "LLM", box: "箱" };
const VERDICT_STYLE: Record<Verdict, string> = {
  合格: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300",
  要確認: "bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300",
  不合格: "bg-red-100 text-red-800 dark:bg-red-950/60 dark:text-red-300",
};
const DEEP_RESULT: Record<string, string> = {
  downgraded: "精密検査は害を見つけませんでした（不合格から要確認へ下がりました）", ng: "精密検査でも不合格でした（NG 確定）",
  undowngradable: "この種類の不合格は、中身を読んでも変わらないため下げられません", blocked: "守る資料の写しがあるため、送らずに止めました",
  excluded: "対象外のため、送っていません", error: "精密検査を完了できませんでした（不合格のまま）",
};
const btn = "min-h-9 rounded-lg px-3 py-1.5 text-xs font-medium transition disabled:cursor-not-allowed disabled:opacity-40";
const primary = `${btn} bg-accent-600 text-white hover:bg-accent-700`;
const quiet = `${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700`;

export function VerdictBadge({ verdict }: { verdict: string }) {
  const style = VERDICT_STYLE[verdict as Verdict] ?? "bg-zinc-100 text-zinc-600 dark:bg-zinc-800";
  return <span data-verdict={verdict} className={`inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold ${style}`}>{verdict}</span>;
}

function capabilityChips(caps: Record<string, unknown>, expert: boolean): string[] {
  const out: string[] = [];
  for (const [key, value] of Object.entries(caps)) {
    if (value === true) out.push(key);
    else if (Array.isArray(value)) { if (value.length) out.push(`${key.replace("（読めた分）", "")}: ${value.join("・")}`); }
    else if (typeof value === "number" && value > 0 && (expert || ["台本の数", "バイナリ・書庫の数"].includes(key))) out.push(`${key}: ${value}`);
  }
  return out;
}

function sizeText(bytes: number) {
  return bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
}

interface Item { key: string; source: "static" | "llm" | "box"; severity: string; title: string; file: string; line: number; evidence: string }

function collectItems(scan: Scan): Item[] {
  const items: Item[] = scan.findings.map((f, i) => ({ key: `s${i}`, source: "static", severity: f.severity, title: f.message, file: f.file, line: f.line,
    evidence: f.evidence }));
  const llmBad = scan.llm?.verdict === "不合格";
  (scan.llm?.findings ?? []).forEach((f, i) => items.push({ key: `l${i}`, source: "llm", severity: llmBad && f.kind !== "capability" ? "high" : "medium",
    title: f.why || f.kind || "LLM の所見", file: f.file ?? "", line: 0, evidence: f.quote ?? "" }));
  (scan.box?.findings ?? []).forEach((f, i) => items.push({ key: `b${i}`, source: "box", severity: f.severity ?? "medium",
    title: `${f.message ?? ""}${f.run ? `（${f.run}）` : ""}`, file: "", line: 0, evidence: f.evidence ?? "" }));
  return items.sort((a, b) => (SEVERITY[b.severity]?.rank ?? 0) - (SEVERITY[a.severity]?.rank ?? 0));
}

export function SkillScanReport({ skill, autoStart, onClose }: { skill: ScanSkill; autoStart?: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const base = `/skills/${skill.id}`;
  const [open, setOpen] = useState<{ path: string; line?: number } | null>(null);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [scope, setScope] = useState<string[]>(DEFAULT_SCOPE);
  const [scripts, setScripts] = useState<boolean | null>(null);
  const [cli, setCli] = useState<"claude" | "codex">("claude");
  const [confirmDeep, setConfirmDeep] = useState(false);
  const started = useRef(false);

  const query = useQuery({
    queryKey: ["skill-scan", skill.id],
    queryFn: () => api<Scan>(`${base}/scan?files=true`),
    retry: false,
    refetchInterval: (q) => {
      const jobs = q.state.data?.jobs;
      return jobs && Object.values(jobs).some((j) => j?.running) ? 3000 : false;
    },
  });
  const scan = query.data;
  const diffQuery = useQuery({
    queryKey: ["skill-diff", skill.id, scan?.ref], enabled: !!scan?.diff_available, retry: false,
    queryFn: () => api<SkillDiff>(`${base}/diff`),
  });
  const changedSet = useMemo(() => new Set(diffQuery.data?.changed_paths ?? []), [diffQuery.data]);
  const notTaken = query.isError;
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["skill-scan", skill.id] }); void qc.invalidateQueries({ queryKey: ["skills"] }); };
  const fail = (e: Error) => show(e.message, "error");

  const startLayer = useMutation({
    mutationFn: (kind: "llm" | "box") => api(`${base}/scan/${kind}`, { method: "POST" }),
    onSuccess: refresh, onError: fail,
  });
  const intake = useMutation({
    mutationFn: () => api(`${base}/intake`, { method: "POST" }),
    onSuccess: async () => {
      refresh();
      // 取り込みのたびに、全部をローカル LLM に読ませ、台本があれば箱で試す（設計書 12 章の 7）
      await api(`${base}/scan/llm`, { method: "POST" }).catch(() => undefined);
      await api(`${base}/scan/box`, { method: "POST" }).catch(() => undefined);
      refresh();
    },
    onError: fail,
  });
  const deep = useMutation({
    mutationFn: () => api(`${base}/deep-check`, { method: "POST", json: { cli } }),
    onSuccess: () => { setConfirmDeep(false); refresh(); show("精密検査を始めました"); },
    onError: (e: Error) => { setConfirmDeep(false); fail(e); },
  });
  const approve = useMutation({
    mutationFn: () => api(`${base}/approve`, { method: "POST", json: { acknowledge: true, scope, scripts: scripts ?? undefined } }),
    onSuccess: () => { refresh(); show("許可して導入しました"); },
    onError: fail,
  });

  useEffect(() => {
    if (autoStart && !started.current && notTaken) { started.current = true; intake.mutate(); }
  }, [autoStart, notTaken]);  // eslint-disable-line react-hooks/exhaustive-deps

  const items = useMemo(() => (scan ? collectItems(scan) : []), [scan]);
  const shown = items.filter((i) => expert || (SEVERITY[i.severity]?.rank ?? 0) >= 2)
    .sort((a, b) => Number(changedSet.has(b.file)) - Number(changedSet.has(a.file)));      // 更新: 差分の中の所見を上に
  const hidden = items.length - shown.length;
  const groups = useMemo(() => {
    const seen = new Map<string, Item[]>();
    for (const item of items.filter((i) => (SEVERITY[i.severity]?.rank ?? 0) >= 2)) {
      const k = `${item.source}|${item.title}|${item.file}`;
      seen.set(k, [...(seen.get(k) ?? []), item]);
    }
    return [...seen.keys()];
  }, [items]);

  if (query.isLoading) return <Skeleton className="mt-3 h-28 w-full" />;
  if (!scan) {
    return (
      <div data-skill-scan className="mt-3 rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-800">
        <p className="text-zinc-500">{intake.isPending ? "取り込んで検査しています…" : "まだ取り込んでいません。隔離の置き場へ取り込み、全部の中身を検査します（導入はまだしません）。"}</p>
        <div className="mt-2 flex gap-2">
          <button className={primary} disabled={intake.isPending} onClick={() => intake.mutate()}>取り込んで検査する</button>
          <button className={quiet} onClick={onClose}>閉じる</button>
        </div>
      </div>
    );
  }

  const verdict = scan.verdict;
  const approved = scan.status === "approved";
  const ng = scan.combined.ng_confirmed || !!scan.deep_ng;
  const allChecked = groups.every((g) => checked[g]);
  const llmRun = scan.jobs.llm?.running, boxRun = scan.jobs.box?.running, deepRun = scan.jobs.deep?.running;
  const scriptsOn = scripts ?? verdict === "合格";
  const canApprove = !approved && !ng && verdict !== "不合格" && scan.content_intact && !llmRun && !boxRun && (verdict === "合格" || allChecked) && scope.length > 0;
  const caps = capabilityChips(scan.capabilities ?? {}, expert);
  const fileFindings = (path: string) => items.filter((i) => i.file === path).length;
  const toggleScope = (id: string) => setScope((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]));

  return (
    <div data-skill-scan data-verdict={verdict} className="mt-3 min-w-0 space-y-3 break-words rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
      {/* 判定の札 */}
      <div className="flex flex-wrap items-center gap-2">
        <VerdictBadge verdict={verdict} />
        {ng && <span data-deep-ng className="rounded-full bg-red-600 px-2 py-0.5 text-[11px] font-semibold text-white">NG 確定</span>}
        {scan.combined.downgraded && <span className="rounded-full bg-sky-100 px-2 py-0.5 text-[11px] text-sky-700 dark:bg-sky-950/60 dark:text-sky-300">精密検査で下がりました</span>}
        <span className="min-w-0 flex-1 text-xs text-zinc-500">
          {verdict === "合格" && "検査に通りました（害が無いことの証明ではありません。台本は箱の中でだけ動かします）"}
          {verdict === "要確認" && "確認が必要です。所見を読んで確かめてから許可してください。既定では台本は渡しません。"}
          {verdict === "不合格" && !ng && "このままでは導入できません。"}
          {ng && "精密検査でも不合格でした。この中身は導入できません（上書きはできません）。"}
        </span>
        <button className={quiet} onClick={onClose}>閉じる</button>
      </div>
      {!scan.content_intact && !approved && <p role="alert" className="text-xs text-red-600">隔離している間に中身が変わりました。取り込み直してください。</p>}

      {/* 更新の差分（前の版との違い） */}
      {scan.update_from && !approved && (
        <DiffCard from={scan.update_from} to={{ version: scan.version, ref: scan.ref }} diff={diffQuery.data} loading={diffQuery.isLoading}
          error={diffQuery.error as Error | null} expert={expert} onOpen={(path) => setOpen({ path })} />
      )}

      {/* 検査の進み */}
      <section data-scan-layers className="space-y-1 text-xs">
        <LayerRow label="静的な検査" state={`${scan.combined.layers.static}（全ファイル）`} />
        <LayerRow label="ローカル LLM の読み取り" run={scan.jobs.llm} layer={scan.llm} verdict={scan.combined.layers.llm}
          pending={scan.combined.llm_pending} expert={expert} disabled={approved || startLayer.isPending}
          onStart={() => startLayer.mutate("llm")} startLabel={scan.llm ? "もう一度読ませる" : "読み取りを始める"} />
        <LayerRow label="箱の試し（ネットワークなし）" run={scan.jobs.box} layer={scan.box} verdict={scan.combined.layers.box}
          pending={scan.combined.box_pending} expert={expert} disabled={approved || startLayer.isPending}
          onStart={scan.box_ready === false ? undefined : () => startLayer.mutate("box")} startLabel={scan.box ? "もう一度試す" : "箱で試す"}
          note={scan.combined.layers.box_raw === "不合格" ? "箱の所見だけでは不合格にしません（要確認止まり）" : scan.box_ready === false ? "この機械では使えません" : ""} />
      </section>

      {/* このスキルができること */}
      <section data-skill-capabilities>
        <h3 className="text-xs font-semibold text-zinc-500">このスキルができること</h3>
        <div className="mt-1 flex flex-wrap gap-1.5">
          {caps.length ? caps.map((c) => <span key={c} className="rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] dark:bg-zinc-800">{c}</span>)
            : <span className="text-xs text-zinc-500">指示文と資料だけです（通信・コマンドの起動・台本はありません）</span>}
        </div>
      </section>

      {/* 精密検査の見立て */}
      {scan.deep_check && <DeepCard deep={scan.deep_check} />}

      {/* 所見 */}
      <section data-skill-findings>
        <h3 className="text-xs font-semibold text-zinc-500">所見（重い順）{items.length ? ` ${shown.length} 件` : ""}</h3>
        {shown.length === 0 && <p className="mt-1 text-xs text-zinc-500">所見はありません。</p>}
        <ul className="mt-1 space-y-1.5">
          {shown.map((item) => {
            const sev = SEVERITY[item.severity] ?? SEVERITY.low;
            const gk = `${item.source}|${item.title}|${item.file}`;
            return (
              <li key={item.key} data-finding={item.source} className="rounded-lg border border-zinc-200 p-2 text-xs dark:border-zinc-800">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${sev.cls}`}>{sev.label}</span>
                  <span className="rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] dark:bg-zinc-800">{SOURCE[item.source]}</span>
                  {changedSet.has(item.file) && <span data-in-diff className="rounded bg-violet-100 px-1.5 py-0.5 text-[10px] text-violet-700 dark:bg-violet-950/60 dark:text-violet-300">差分の中</span>}
                  <span className="min-w-0 flex-1">{item.title}</span>
                </div>
                {item.file && (
                  <button className="mt-1 break-all text-left text-[11px] text-accent-700 underline dark:text-accent-300"
                    onClick={() => setOpen({ path: item.file, line: item.line || undefined })}>
                    {item.file}{item.line ? `:${item.line}` : ""}
                  </button>
                )}
                {item.evidence && <pre className="mt-1 whitespace-pre-wrap break-all rounded bg-zinc-50 p-1.5 text-[11px] dark:bg-zinc-950">{item.evidence}</pre>}
                {verdict === "要確認" && !approved && gk && (sev.rank >= 2) && (
                  <label className="mt-1 flex min-h-9 items-center gap-2 text-[11px]">
                    <input type="checkbox" checked={!!checked[gk]} onChange={(e) => setChecked((c) => ({ ...c, [gk]: e.target.checked }))} />
                    確かめた
                  </label>
                )}
              </li>
            );
          })}
        </ul>
        <ExpertHint className="mt-2" items={hidden > 0 ? [`低い所見・情報 ${hidden} 件`, "検査ごとの生の結果", "ハッシュ"] : ["検査ごとの生の結果", "ハッシュ"]} />
      </section>

      {/* 中身を読む */}
      <section data-skill-files>
        <h3 className="text-xs font-semibold text-zinc-500">中身を読む（全 {scan.files?.length ?? scan.findings_total} ファイル）</h3>
        <ul className="mt-1 max-h-56 space-y-0.5 overflow-y-auto">
          {(scan.files ?? []).map((f) => (
            <li key={f.path}>
              <button onClick={() => setOpen(open?.path === f.path ? null : { path: f.path })}
                className={`flex min-h-9 w-full items-center gap-2 rounded px-2 text-left text-[11px] hover:bg-zinc-100 dark:hover:bg-zinc-800 ${open?.path === f.path ? "bg-zinc-100 dark:bg-zinc-800" : ""}`}>
                <span className="min-w-0 flex-1 break-all">{f.path}</span>
                {changedSet.has(f.path) && <span className="rounded bg-violet-100 px-1 text-[10px] text-violet-700 dark:bg-violet-950/60 dark:text-violet-300">差分</span>}
                {fileFindings(f.path) > 0 && <span className="rounded bg-amber-100 px-1 text-[10px] text-amber-700 dark:bg-amber-950/60 dark:text-amber-300">所見 {fileFindings(f.path)}</span>}
                <span className="shrink-0 text-zinc-400">{f.kind} · {sizeText(f.size)}</span>
              </button>
              {expert && <p className="break-all px-2 text-[10px] text-zinc-400">sha256 {f.sha256 || "—"}</p>}
            </li>
          ))}
        </ul>
        {open && <FileViewer base={base} path={open.path} line={open.line} lines={items.filter((i) => i.file === open.path).map((i) => i.line)} />}
      </section>

      {/* 出どころ */}
      <section data-skill-origin className="text-xs text-zinc-500">
        <h3 className="text-xs font-semibold">出どころ</h3>
        <p className="mt-1 break-all">
          {scan.repository ? scan.repository.replace("https://github.com/", "") : "AONEXIS に同梱"} · 版 {scan.version}
          {scan.ref ? ` · commit ${scan.ref.slice(0, 12)}` : ""}{scan.license ? ` · ${scan.license}` : ""}
        </p>
        <p className="mt-0.5">人気や公式らしさは安全の印ではありません。検査の結果と中身で決めてください。</p>
        {expert && <p className="mt-0.5 break-all text-[10px]">tree sha256 {scan.tree_sha256} · 検査 {scan.scanned_at} · 取り込み {scan.intake_by || "—"}</p>}
      </section>

      {/* 精密検査（不合格のときだけ） */}
      {verdict === "不合格" && !ng && !approved && (
        <section data-skill-deep className="rounded-lg border border-red-200 bg-red-50/60 p-2 text-xs dark:border-red-900 dark:bg-red-950/20">
          <h3 className="font-semibold text-red-700 dark:text-red-300">精密検査</h3>
          <p className="mt-1 text-zinc-600 dark:text-zinc-300">
            不合格には誤りがありえます。定額の Claude か Codex に全部の中身を読ませて、もう一度判定します（API キーは使いません・読むだけ・台本は動かしません）。
            精密検査でも不合格なら NG で確定します。
          </p>
          {scan.combined.hard_rules.length > 0 && (
            <p className="mt-1 text-red-700 dark:text-red-300">この種類（{scan.combined.hard_rules.join("・")}）は読んでも下げられません。押すと理由を記録します。</p>
          )}
          {!scan.deep_scope.ok && <p className="mt-1 text-amber-700 dark:text-amber-400">{scan.deep_scope.reason}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <div role="radiogroup" aria-label="精密検査の担い手" className="flex gap-3">
              {(["claude", "codex"] as const).map((c) => (
                <label key={c} className="flex min-h-9 items-center gap-1.5">
                  <input type="radio" name={`cli-${skill.id}`} checked={cli === c} onChange={() => setCli(c)} />
                  {c === "claude" ? "Claude" : "Codex"}
                </label>
              ))}
            </div>
            <button data-deep-button className={primary} disabled={!scan.deep_scope.ok || deepRun || deep.isPending || !scan.content_intact}
              onClick={() => setConfirmDeep(true)}>
              {deepRun ? `精密検査中…` : "精密検査"}
            </button>
          </div>
        </section>
      )}

      {/* 許可 */}
      {!approved && verdict !== "不合格" && (
        <section data-skill-grant className="rounded-lg border border-zinc-200 p-2 text-xs dark:border-zinc-800">
          <h3 className="font-semibold">許可</h3>
          <fieldset className="mt-1">
            <legend className="text-zinc-500">どの担い手に使わせるか</legend>
            <div className="mt-1 flex flex-wrap gap-x-4">
              {SCOPES.map(([id, label]) => (
                <label key={id} className="flex min-h-9 items-center gap-1.5">
                  <input type="checkbox" checked={scope.includes(id)} onChange={() => toggleScope(id)} />{label}
                </label>
              ))}
            </div>
          </fieldset>
          <label className="mt-1 flex min-h-9 items-center gap-2">
            <input type="checkbox" checked={scriptsOn} onChange={(e) => setScripts(e.target.checked)} />
            台本も渡す{verdict === "要確認" ? "（要確認の既定は切。指示文と資料だけ渡します）" : ""}
          </label>
          {verdict === "要確認" && groups.length > 0 && !allChecked && <p className="text-amber-700 dark:text-amber-400">所見ごとの「確かめた」を付けると許可できます。</p>}
          {(scan.combined.llm_pending && !llmRun) && <p className="text-amber-700 dark:text-amber-400">ローカル LLM の読み取りがまだです。読ませてから許可すると確実です。</p>}
          <div className="mt-2 flex gap-2">
            <button data-approve className={primary} disabled={!canApprove || approve.isPending} onClick={() => approve.mutate()}>
              許可して導入
            </button>
          </div>
        </section>
      )}
      {approved && <p className="text-xs text-emerald-700 dark:text-emerald-400">許可済みです{scan.approved_by ? `（${scan.approved_by}）` : ""}。</p>}

      {expert && <ExpertDetails scan={scan} />}

      {confirmDeep && (
        <ConfirmDialog danger={false} title={`${cli === "claude" ? "Claude" : "Codex"} に精密検査を頼みますか？`}
          message={`このスキルの全部の文字のファイルと所見を、箱の中の ${cli === "claude" ? "Claude" : "Codex"}（定額のログイン）が読み、クラウドへ送られます。公開の出どころのスキルだけです。守る資料の写しがあれば、送る前に止めます。`}
          confirmLabel="精密検査する" busy={deep.isPending} onConfirm={() => deep.mutate()} onClose={() => setConfirmDeep(false)} />
      )}
    </div>
  );
}

function DiffCard({ from, to, diff, loading, error, expert, onOpen }: {
  from: { version: string; ref: string }; to: { version: string; ref: string }; diff?: SkillDiff; loading: boolean; error: Error | null;
  expert: boolean; onOpen: (path: string) => void;
}) {
  const total = diff ? diff.added.length + diff.removed.length + diff.changed.length : 0;
  return (
    <section data-skill-diff className="rounded-lg border border-violet-200 bg-violet-50/60 p-2 text-xs dark:border-violet-900 dark:bg-violet-950/20">
      <h3 className="font-semibold text-violet-800 dark:text-violet-300">更新の差分（前の版との違い）</h3>
      <p className="mt-1 break-all text-zinc-600 dark:text-zinc-300">
        {from.version} → {to.version}{expert && from.ref && to.ref ? `（${from.ref.slice(0, 12)} → ${to.ref.slice(0, 12)}）` : ""}。
        全部を検査し直しています。前の許可は引き継がないので、許可をやり直してください。
      </p>
      {loading && <Skeleton className="mt-2 h-12 w-full" />}
      {error && <p role="alert" className="mt-1 text-red-600">{error.message}</p>}
      {diff && (
        <>
          <p data-diff-summary className="mt-1">
            足した {diff.added.length} · 消した {diff.removed.length} · 変わった {diff.changed.length} · 変わらない {diff.unchanged}
            {total === 0 && "（中身は同じです）"}
          </p>
          <ul className="mt-1 max-h-72 space-y-1 overflow-y-auto">
            {diff.added.map((f) => (
              <li key={`a${f.path}`} className="rounded border border-emerald-200 p-1.5 dark:border-emerald-900">
                <button className="break-all text-left text-accent-700 underline dark:text-accent-300" onClick={() => onOpen(f.path)}>＋ {f.path}</button>
                <span className="ml-2 text-zinc-500">{f.kind} · {sizeText(f.size ?? 0)}</span>
                {f.head && <pre className="mt-1 whitespace-pre-wrap break-all rounded bg-white p-1 text-[11px] dark:bg-zinc-950">{f.head.join("\n")}</pre>}
              </li>
            ))}
            {diff.removed.map((f) => (
              <li key={`r${f.path}`} className="rounded border border-red-200 p-1.5 dark:border-red-900">
                <span className="break-all">－ {f.path}</span><span className="ml-2 text-zinc-500">{f.kind} · {sizeText(f.size ?? 0)}</span>
              </li>
            ))}
            {diff.changed.map((f) => (
              <li key={`c${f.path}`} className="rounded border border-amber-200 p-1.5 dark:border-amber-900">
                <button className="break-all text-left text-accent-700 underline dark:text-accent-300" onClick={() => onOpen(f.path)}>～ {f.path}</button>
                <span className="ml-2 text-zinc-500">
                  {f.kind === "text" ? `+${f.added_lines} −${f.removed_lines} 行` : `${f.kind} · ${sizeText(f.size_before ?? 0)} → ${sizeText(f.size_after ?? 0)}`}
                </span>
                {f.hunks && (
                  <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-white p-1 text-[11px] dark:bg-zinc-950">
                    {f.hunks.map((row, i) => (
                      <span key={i} className={`block ${row.startsWith("+") ? "text-emerald-700 dark:text-emerald-400" : row.startsWith("-") ? "text-red-700 dark:text-red-400" : "text-zinc-500"}`}>{row}</span>
                    ))}
                    {f.truncated && <span className="block text-zinc-500">…（長いので先頭だけ）</span>}
                  </pre>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function LayerRow({ label, state, run, layer, verdict, pending, expert, disabled, onStart, startLabel, note }: {
  label: string; state?: string; run?: Progress; layer?: Layer; verdict?: string | null; pending?: boolean; expert?: boolean;
  disabled?: boolean; onStart?: () => void; startLabel?: string; note?: string;
}) {
  let text = state ?? "";
  if (!state) {
    if (run?.running) text = run.phase === "waiting_model" ? "ローカルのモデルが載るのを待っています（載せ替えは起こしません）" : `実行中 ${run.done ?? 0}/${run.total || "?"}`;
    else if (layer?.status === "failed") text = `失敗: ${layer.error ?? ""}`;
    else if (layer?.status === "done") text = layer.verdict === "対象なし" ? "動かす台本がありません" : `${layer.verdict}${layer.model && expert ? ` · ${layer.model}` : ""}`;
    else text = pending ? "まだ実行していません" : "";
  }
  return (
    <div data-layer={label} className="flex flex-wrap items-center gap-2">
      <span className="w-44 shrink-0 text-zinc-500">{label}</span>
      <span className="min-w-0 flex-1 break-words">
        {verdict && layer?.status === "done" && layer.verdict !== "対象なし" ? <VerdictBadge verdict={verdict} /> : null} {text}
        {note && <span className="block text-[11px] text-zinc-500">{note}</span>}
      </span>
      {onStart && !run?.running && <button className={quiet} disabled={disabled} onClick={onStart}>{startLabel}</button>}
    </div>
  );
}

function DeepCard({ deep }: { deep: Deep }) {
  const rows = new Map((deep.rows ?? []).map((r) => [r.id, r]));
  return (
    <section data-deep-result className="rounded-lg border border-sky-200 bg-sky-50/60 p-2 text-xs dark:border-sky-900 dark:bg-sky-950/20">
      <h3 className="font-semibold text-sky-800 dark:text-sky-300">精密検査の見立て</h3>
      <p className="mt-1">{DEEP_RESULT[deep.result] ?? deep.result}</p>
      {deep.reason && <p className="mt-0.5 text-zinc-600 dark:text-zinc-300">{deep.reason}</p>}
      {deep.summary && <p className="mt-1">{deep.summary}</p>}
      {deep.missed && deep.missed.length > 0 && <ul className="mt-1 list-disc pl-4 text-red-700 dark:text-red-300">{deep.missed.map((m) => <li key={m}>見落とし: {m}</li>)}</ul>}
      {deep.assessments && deep.assessments.length > 0 && (
        <ul className="mt-1 space-y-1">
          {deep.assessments.map((a) => (
            <li key={a.id}><span className="font-medium">{a.assessment === "harmful" ? "害あり" : a.assessment === "benign" ? "害なし" : "要確認"}</span>
              {" "}{rows.get(a.id)?.message ?? `所見 ${a.id}`}：{a.why}</li>
          ))}
        </ul>
      )}
      <p className="mt-1 text-[11px] text-zinc-500">
        {deep.cli === "claude" ? "Claude" : "Codex"}{deep.model ? `（${deep.model}）` : ""} · 押した人 {deep.by} · {deep.at}
      </p>
    </section>
  );
}

function FileViewer({ base, path, line, lines }: { base: string; path: string; line?: number; lines: number[] }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["skill-file", base, path], queryFn: () => api<FileView>(`${base}/file?path=${encodeURIComponent(path)}`), retry: false,
  });
  const target = useRef<HTMLDivElement | null>(null);
  useEffect(() => { target.current?.scrollIntoView({ block: "center" }); }, [data, line]);
  if (isLoading) return <Skeleton className="mt-2 h-16 w-full" />;
  if (error || !data) return <p className="mt-2 text-xs text-red-600">{(error as Error | null)?.message ?? "開けません"}</p>;
  if (data.data_url) return <img src={data.data_url} alt={path} className="mt-2 max-h-48 max-w-full rounded border border-zinc-200 dark:border-zinc-800" />;
  if (data.text === undefined) return <p className="mt-2 text-xs text-zinc-500">{data.kind} · {sizeText(data.size)}（文字ではないので中身は出しません）</p>;
  const marked = new Set(lines);
  const rows = data.text.split("\n").slice(0, 2000);
  return (
    <div data-file-viewer className="mt-2 max-h-80 overflow-auto rounded border border-zinc-200 bg-zinc-50 text-[11px] leading-5 dark:border-zinc-800 dark:bg-zinc-950">
      {data.invisible ? <p className="sticky top-0 bg-amber-100 px-2 py-1 text-amber-800 dark:bg-amber-950 dark:text-amber-300">見えない文字が {data.invisible} 個あります（⟦U+…⟧ の印で見せています）</p> : null}
      {rows.map((row, i) => (
        <div key={i} ref={line === i + 1 ? target : undefined} className={`flex gap-2 px-2 ${marked.has(i + 1) ? "bg-amber-100 dark:bg-amber-950/60" : ""}`}>
          <span className="w-8 shrink-0 select-none text-right text-zinc-400">{i + 1}</span>
          <code className="min-w-0 flex-1 whitespace-pre-wrap break-all">{row.split(/(⟦U\+[0-9A-F]+⟧)/).map((part, j) =>
            part.startsWith("⟦U+") ? <mark key={j} className="rounded bg-red-200 px-0.5 text-red-800 dark:bg-red-900 dark:text-red-200">{part}</mark> : part)}</code>
        </div>
      ))}
      {data.truncated && <p className="px-2 py-1 text-zinc-500">先頭だけを出しています（大きいファイル）。</p>}
    </div>
  );
}

function ExpertDetails({ scan }: { scan: Scan }) {
  return (
    <section data-skill-expert className="space-y-2 rounded-lg border border-dashed border-zinc-300 p-2 text-[11px] dark:border-zinc-700">
      <h3 className="font-semibold text-zinc-500">検査ごとの生の結果（エキスパート）</h3>
      {scan.llm && (
        <p>LLM: {scan.llm.status} · {scan.llm.model} · {scan.llm.calls ?? 0} 回 · {scan.llm.chars ?? 0} 字 · 壁時計 {scan.llm.wall_seconds ?? "—"} 秒
          · 合格 {scan.llm.by_verdict?.safe ?? 0}／要確認 {scan.llm.by_verdict?.review ?? 0}／不合格 {scan.llm.by_verdict?.malicious ?? 0} · 読めなかった {scan.llm.errors ?? 0}</p>
      )}
      {scan.box && (
        <div><p>箱: {scan.box.status} · {scan.box.verdict}（箱の生の判定。合成では要確認止まり） · 実行 {scan.box.runs ?? 0} 回 · {scan.box.seconds ?? 0} 秒</p>
          <ul className="mt-1 max-h-32 overflow-y-auto">{(scan.box.run_log ?? []).map((r, i) => <li key={i} className="break-all">{r.run} → 終了 {r.exit} · {r.seconds} 秒</li>)}</ul></div>
      )}
      {scan.deep_check && <p>精密検査: {scan.deep_check.result} · {scan.deep_check.cli} · {scan.deep_check.model} · {scan.deep_check.seconds ?? "—"} 秒（返事の全文は隔離の置き場の replies/deep に保存）</p>}
      <p>合成: 静的 {scan.combined.layers.static} · LLM {scan.combined.layers.llm ?? "—"} · 箱 {scan.combined.layers.box ?? "—"}（生 {scan.combined.layers.box_raw ?? "—"}） · 精密検査 {scan.combined.layers.deep ?? "—"}</p>
    </section>
  );
}
