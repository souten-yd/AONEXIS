/** いちばん上の 1 文: 待っている事 → つながらない機械 → 進んでいる作業 → 静か。待っている事が 2 件以上なら、押すと一覧が開く。
 *  要対応が 0 になった時・作業が終わった時に、印が弾んで小さな祝い（最初の表示・失敗では出さない。celebrate.ts）。 */
import { useEffect, useMemo, useRef } from "react";
import { Link } from "react-router-dom";
import { useAttentionSelect, useHomeSummary, type HomeNotice } from "../../../api/homeSummary";
import { useAuth } from "../../../stores";
import { useUxPrefs } from "../../../stores/uxPrefs";
import { celebrate } from "../celebrate";
import { HomeIcon } from "../icons";
import { leadOf, type Board, type HomeStandby, type LeadView } from "./model";

export const noticeAct = (n: HomeNotice) => (n.key.startsWith("approval:") ? "確認" : n.key.startsWith("app:") ? "ログ" : n.key.startsWith("tests:") ? "試験" : "開く");

export function useLead(board: Board, running: number, standby: HomeStandby | null = null, miss: { missWork?: boolean; missMachines?: boolean } = {}): { lead: LeadView; total: number; loaded: boolean } {
  const attention = useHomeSummary(useAttentionSelect());
  const can = useAuth((s) => s.can);
  const startTo = can("workflows.run") ? "/assistant" : "/news";
  return useMemo(() => {
    const items = (attention.data?.items ?? []).map((n) => ({ title: n.title, to: n.to, act: noticeAct(n) }));
    const total = attention.data?.total ?? 0;
    return { lead: leadOf({ attention: items, attentionTotal: total, board, running, startTo, standby, missWork: miss.missWork, missMachines: miss.missMachines }), total, loaded: attention.data !== undefined };
  }, [attention.data, board, running, startTo, standby, miss.missWork, miss.missMachines]);
}

export function Lead({ lead, total, loaded, board, listOpen, onToggleList }: { lead: LeadView; total: number; loaded: boolean; board: Board; listOpen: boolean; onToggleList: () => void }) {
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
  return (
    <section className="hb-lead" data-tone={lead.tone} aria-label="いまの状態" data-testid="home-status">
      <span className="hb-orb hm-orb" ref={orb} aria-hidden>{lead.tone === "wait" ? <b className="num">{total || "?"}</b> : lead.tone === "warn" ? <b>!</b> : <HomeIcon name="check" />}<span className="hm-burst" ref={burst} data-testid="home-burst" /></span>
      <h2 role="status" data-testid="home-status-head">{loaded ? lead.title : "読み込み中"}</h2>
      <p>{loaded && lead.ask && <b data-testid="home-status-ask">{lead.ask}</b>}{loaded && <span>{lead.sub}</span>}</p>
      {loaded && a && (a.to ? <Link className="hb-btn pri" to={a.to} data-testid="home-status-btn">{a.label}</Link>
        : <button type="button" className="hb-btn pri" aria-expanded={listOpen} onClick={onToggleList} data-testid="home-status-btn">{listOpen ? "閉じる" : a.label}</button>)}
    </section>
  );
}
