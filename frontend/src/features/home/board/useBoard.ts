/** 盤の元を要約から読む。machines・work の区画が無い本体（古い版・権限が無い）でも崩れないよう、今ある区画（モデル・仕事）から 1 台の盤を作る。
 *  新しい取得は無い（要約 1 本の select だけ）。中身が変わらなければ同じ物を返すので、盤は描き直さない。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { selectHealth, selectJobs, selectMachines, selectRuntimes, selectWork, useHomeSummary, type HomeSections } from "../../../api/homeSummary";
import { LENT_KIND, splitAgentToolKind, workProgressText, WORK_JOB_KIND, type AgentToolJob, type BorrowedProgress, type WorkProgress } from "../../../api/addonTools";
import { useIsMac } from "../../../api/hooks";
import { machineSlots } from "../../machines/colors";
import { agoText, buildBoard, roleOf, type Board, type HomeMachine, type HomeStandby, type HomeWork, type WorkStatus } from "./model";

export const HERE_ID = "local";
const DAY = 86_400;
type Job = AgentToolJob & { progress?: WorkProgress & BorrowedProgress };
const JOB_STATUS: Record<string, WorkStatus> = { running: "running", queued: "queued", succeeded: "done", failed: "failed" };

/** 仕事の区画（jobs）から作業の行を作る（work の区画が無いとき）。終わった物は 24 時間以内・6 件まで。 */
export function workFromJobs(jobs: HomeSections["jobs"], now: number): HomeWork[] {
  const out: HomeWork[] = [];
  let done = 0;
  for (const j of (jobs?.items ?? []) as Job[]) {
    const status = JOB_STATUS[j.status];
    if (!status) continue;
    const over = status === "done" || status === "failed";
    if (over && (done >= 6 || (j.finished_at ?? 0) < now - DAY)) continue;
    if (over) done += 1;
    const tool = j.kind === WORK_JOB_KIND || j.kind === LENT_KIND ? "" : splitAgentToolKind(j.kind).tool;
    const lost = status === "running" && j.progress?.lost;
    const text = lost ? j.progress?.status ?? "切断中" : j.kind === WORK_JOB_KIND ? workProgressText(j.progress) : j.kind === LENT_KIND ? j.progress?.status ?? "" : j.progress?.machine ?? "";
    out.push({ id: `job:${j.id}`, kind: j.kind === WORK_JOB_KIND ? "workflow" : j.kind === LENT_KIND ? "lent" : "tool", title: tool || j.title, status, machine: HERE_ID, model: null,
      started_at: j.created_at ?? null, finished_at: j.finished_at ?? null, branch: null, to: "/apps", parts: [],
      progress: j.progress?.total ? { done: j.progress.completed ?? 0, total: j.progress.total, text } : text ? { done: null, total: null, text } : null });
  }
  return out;
}

/** この機械 1 台（machines の区画が無いとき）。細かい値はメトリクスの WebSocket が足す。 */
export function hereFromRuntimes(rt: HomeSections["runtimes"], mac: boolean, working: boolean): HomeMachine {
  const eps = rt?.endpoints ?? [];
  const busy = eps.reduce((n, e) => n + e.busy, 0);
  return { id: HERE_ID, name: "この機械", here: true, role: "node", kind: mac ? "mac" : "linux", state: busy > 0 || working ? "working" : "ready", reason: "", can_wake: false,
    gpu: null, cpu: null, memory: null, models: eps.map((e) => ({ id: e.running_alias, runtime: e.runtime ?? null, tps: e.tokens_per_second || null })),
    slots: { total: eps.reduce((n, e) => n + e.slots, 0), busy }, uses: [], game: null, seen_at: null, since: null };
}

/** 1 分ごとに進む時計（「18 分」などの言葉のため。取得はしない）。 */
export function useMinute(): number {
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));
  useEffect(() => {
    const t = window.setInterval(() => { if (!document.hidden) setNow(Math.floor(Date.now() / 1000)); }, 60_000);
    return () => window.clearInterval(t);
  }, []);
  return now;
}

/** 区画の様子: miss = 読めなかった、stale = 前の値（「3 分前の値」「少し前の値」。新しければ空） */
export interface BoardHealth { missWork: boolean; missMachines: boolean; staleWork: string; staleMachines: string; staleAttention: string; /** 帯の区画で、前の値の物（区画名） */ stale: string[]; /** 取り直しに失敗し続けている時の、手元の値の古さ */ behind: string }
export interface BoardData { board: Board; standby: HomeStandby | null; running: number; waiting: number; ready: boolean; slots: Record<string, number>; health: BoardHealth }

/** 画面が見えているのに、新しい値が 45 秒以上届いていないか（失敗の応答・返らない応答・端末がオフラインのどれでも）。
 *  隠れている間は取り直さないので数えない。見える所へ戻った直後は、取り直しが届くまで 8 秒待つ。値が変わった時だけ描き直す。 */
const BEHIND_MS = 45_000, BACK_MS = 8_000;
function useBehind(updatedAt: number): boolean {
  const [behind, setBehind] = useState(false);
  useEffect(() => {
    let shown = document.hidden ? 0 : Date.now();
    const check = () => { const t = Date.now(); setBehind(!document.hidden && updatedAt > 0 && t - updatedAt >= BEHIND_MS && t - shown >= BACK_MS); };
    const onShow = () => { shown = document.hidden ? 0 : Date.now(); check(); };
    check();
    const timer = window.setInterval(() => { if (!document.hidden) check(); }, 5_000);
    document.addEventListener("visibilitychange", onShow);
    return () => { window.clearInterval(timer); document.removeEventListener("visibilitychange", onShow); };
  }, [updatedAt]);
  return behind;
}

export function useBoard(now: number): BoardData {
  const machines = useHomeSummary(selectMachines);
  const work = useHomeSummary(selectWork).data;
  const rt = useHomeSummary(selectRuntimes).data;
  const jobs = useHomeSummary(selectJobs).data;
  const mac = useIsMac();
  const health = useHomeSummary(selectHealth).data;
  const late = useBehind(machines.dataUpdatedAt);
  // 機械の区画が読めなかった時に残す、前の画面の値（古い印を付けて出す）
  const kept = useRef<{ data: NonNullable<typeof machines.data>; at: number } | null>(null);
  if (machines.data?.items?.length) kept.current = { data: machines.data, at: Math.floor(Date.now() / 1000) };
  return useMemo(() => {
    const missWork = Boolean(health?.errors.includes("work")), missMachines = Boolean(health?.errors.includes("machines"));
    const old = (name: string, at?: number) => (at && now - at >= 60 ? `${agoText(at, now)}の値` : at ? "少し前の値" : health?.stale.includes(name) ? "少し前の値" : "");
    // 作業の区画が読めなかった時は、jobs から作り直さない（会話が入らず「静かです」と嘘になる）。区画そのものが無い古い本体だけ作り直す
    const items = missWork ? [] : work?.items ?? workFromJobs(jobs, now);
    const active = items.filter((w) => w.status === "running").length;
    const source = machines.data?.items?.length ? machines.data : missMachines ? kept.current?.data : undefined;
    // 役が付いていなくても、控えの相手（写しの元）は司令塔。1 台だけの時は役を言わない
    const raw = source?.items ?? [hereFromRuntimes(rt, mac, active > 0)];
    const list = raw.map((m) => { const role = raw.length === 1 ? "node" : roleOf(m, source?.standby); return role === m.role ? m : { ...m, role }; });
    const slots = machineSlots(list);
    const at = Math.floor(machines.dataUpdatedAt / 1000), t = Math.floor(Date.now() / 1000);
    const behind = late ? (t - at >= 60 ? `${agoText(at, t)}の値` : "少し前の値") : "";
    return { board: buildBoard(list, items, slots, now), standby: source?.standby ?? null, slots, ready: machines.data !== undefined,
      running: missWork ? 0 : work?.running ?? active, waiting: work?.waiting ?? items.filter((w) => w.status === "waiting").length,
      health: { missWork, missMachines, behind, stale: health?.stale ?? [], staleAttention: health?.stale.includes("attention") ? old("attention", health.staleAt.attention) : "", staleWork: health?.stale.includes("work") ? old("work", health.staleAt.work) : "",
        staleMachines: missMachines && kept.current && source ? old("machines", kept.current.at) : health?.stale.includes("machines") ? old("machines", health.staleAt.machines) : "" } };
  }, [machines.data, late, machines.dataUpdatedAt, work, rt, jobs, mac, now, health]);
}
