/** いちばん上の 1 文: 待っている事 → つながらない機械 → 進んでいる作業 → 静か。待っている事が 2 件以上なら、押すと一覧が開く。
 *  要対応が 0 になった時・作業が終わった時に、印が弾んで小さな祝い（最初の表示・失敗では出さない。celebrate.ts）。 */
import { useEffect, useMemo, useRef } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../api/client";
import { refreshHomeSummary, selectCloud, selectHealth, useAttentionSelect, useHomeSummary, type HomeNotice } from "../../../api/homeSummary";
import { useAuth } from "../../../stores";
import { useUxPrefs } from "../../../stores/uxPrefs";
import { celebrate } from "../celebrate";
import { HomeIcon } from "../icons";
import { leadOf, type Board, type HomeStandby, type LeadView } from "./model";

export const noticeAct = (n: HomeNotice) => (n.key.startsWith("approval:") ? "確認" : n.key.startsWith("app:") ? "ログ" : n.key.startsWith("tests:") ? "試験" : "開く");

const selectArrived = () => true;

export function useLead(board: Board, running: number, standby: HomeStandby | null = null, miss: { missWork?: boolean; missMachines?: boolean } = {}): { lead: LeadView; total: number; loaded: boolean } {
  const attention = useHomeSummary(useAttentionSelect());
  const arrived = useHomeSummary(selectArrived);          // 要約そのものが届いたか（要対応の区画が抜けていても、読み込み中のままにしない）
  const missAttention = useHomeSummary(selectHealth).data?.errors.includes("attention") ?? false;
  const cloud = useHomeSummary(selectCloud).data?.running?.length ?? 0;
  const failed = arrived.data === undefined && (arrived.isError || arrived.failureCount > 0 || arrived.errorUpdatedAt > 0);      // 1 度でも失敗したら、届くまで読み込み中に戻さない（取り直しが始まると、isError と failureCount は元に戻る）
  const can = useAuth((s) => s.can);
  const startTo = can("workflows.run") ? "/assistant" : "/news";
  return useMemo(() => {
    const items = (attention.data?.items ?? []).map((n) => ({ title: n.title, to: n.to, act: noticeAct(n), key: n.key }));
    const total = attention.data?.total ?? 0;
    const lead = leadOf({ attention: items, attentionTotal: total, board, running, startTo, standby, cloud, missWork: miss.missWork, missMachines: miss.missMachines, missAttention, failed });
    return { lead, total, loaded: arrived.data !== undefined || failed };
  }, [attention.data, arrived.data, failed, missAttention, cloud, board, running, startTo, standby, miss.missWork, miss.missMachines]);
}

export function Lead({ lead, total, loaded, board, listOpen, listBelow, onToggleList }: { /** 一覧の入口が、下の「待っている事」の枠にある（スマホの 1 画面） */ listBelow?: boolean; lead: LeadView; total: number; loaded: boolean; board: Board; listOpen: boolean; onToggleList: () => void }) {
  const cheer = useUxPrefs((s) => s.homeCelebrate);
  const orb = useRef<HTMLSpanElement>(null);
  const burst = useRef<HTMLSpanElement>(null);
  // 要対応が > 0 から 0 になった時（最初の表示では出さない）
  const prevN = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (!loaded) return;
    const was = prevN.current;
    prevN.current = total;
    if (was !== undefined && was > 0 && total === 0) celebrate(orb.current, burst.current, cheer);
  }, [total, loaded, cheer]);
  // 動いていた作業が成功で終わった時（失敗では出さない）
  const active = useRef<Set<string> | undefined>(undefined);
  useEffect(() => {
    const tracks = Object.values(board.tracks);
    const now = new Set(tracks.filter((t) => t.end == null).map((t) => t.id));
    const before = active.current;
    active.current = now;
    if (before && tracks.some((t) => before.has(t.id) && t.status === "done")) celebrate(orb.current, burst.current, cheer);
  }, [board, cheer]);
  const a = lead.action;
  const qc = useQueryClient();
  const dismiss = useMutation({ mutationFn: (key: string) => api("/home-notices/dismiss", { method: "POST", json: { key } }), onSuccess: () => refreshHomeSummary(qc) });
  const toggle = (label: string, cls: string, testId: string) => <button type="button" className={cls} aria-expanded={listOpen} onClick={onToggleList} data-testid={testId}>{listOpen ? "閉じる" : label}</button>;
  return (
    <section className="hb-lead" data-tone={lead.tone} aria-label="いまの状態" data-testid="home-status">
      <span className="hb-orb hm-orb" ref={orb} aria-hidden>{lead.tone === "wait" ? <b className="num">{lead.count || total || "?"}</b> : lead.tone === "warn" ? <b>!</b> : <HomeIcon name="check" />}<span className="hm-burst" ref={burst} data-testid="home-burst" /></span>
      <h2 role="status" data-testid="home-status-head">{loaded ? lead.title : "読み込み中"}</h2>
      <p>{loaded && lead.ask && <b data-testid="home-status-ask">{lead.ask}</b>}{loaded && <span>{lead.sub}</span>}</p>
      {loaded && (a || lead.list || lead.dismiss) && <span className="hb-lead-acts">
        {lead.list && !listBelow && toggle(lead.list, "hb-btn", "home-status-list")}
        {a && (a.to ? <Link className="hb-btn pri" to={a.to} data-testid="home-status-btn">{a.label}</Link> : toggle(a.label, "hb-btn pri", "home-status-btn"))}
        {lead.dismiss && <button type="button" className="hb-btn hb-x" aria-label={`「${lead.dismiss.title}」を閉じる（既読にする）`} disabled={dismiss.isPending} onClick={() => dismiss.mutate(lead.dismiss!.key)} data-testid="home-status-dismiss"><HomeIcon name="close" /></button>}
      </span>}
    </section>
  );
}
