/** ④ 要対応: 警報・失敗アプリ・更新の失敗・承認待ちを 1 つの一覧に（重要度順）。各行に操作 1 個。無ければ「要対応はありません」。
 *  色だけで伝えない（札の文字と形）。解決した行は右へ抜けて、残りが詰まる。PC は高さに入るだけ出し、あふれは「ほか n 件」。
 *  testid: home-notice = 先頭の行、home-notice-pos = 件数の札。 */
import { useMemo, useRef } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { refreshHomeSummary, useAttentionSelect, useHomeSummary, type HomeNotice, type NoticeLevel } from "../../api/homeSummary";
import { useExpert } from "../../components/ExpertSwitch";
import { HomeIcon } from "./icons";
import { HomeCard } from "./parts";
import { useFitCount, useLeaving } from "./useHomeLive";

const LEVEL: Record<NoticeLevel, { label: string; tone: "err" | "warn" | "info" }> = {
  error: { label: "エラー", tone: "err" }, warning: { label: "警告", tone: "warn" }, attention: { label: "注意", tone: "warn" }, info: { label: "情報", tone: "info" },
};
const kindOf = (n: HomeNotice) => (n.key.startsWith("approval:") ? { label: "承認", act: "確認", primary: true } : n.key.startsWith("app:") ? { label: LEVEL[n.level].label, act: "ログ", primary: false } : n.key.startsWith("tests:") ? { label: LEVEL[n.level].label, act: "試験", primary: false } : { label: LEVEL[n.level].label, act: "開く", primary: false });

export function AttentionCard() {
  const expert = useExpert();
  const qc = useQueryClient();
  const { data } = useHomeSummary(useAttentionSelect());
  const dismiss = useMutation({
    mutationFn: (key: string) => api("/home-notices/dismiss", { method: "POST", json: { key } }),
    onSuccess: () => refreshHomeSummary(qc),
  });
  const list = useRef<HTMLUListElement>(null);
  const items = useMemo(() => data?.items ?? [], [data]);
  const total = data?.total ?? items.length;
  const fit = useFitCount(list, 62, 8, 6, 22, items.length > 0);
  const shown = useLeaving(useMemo(() => items.slice(0, fit), [items, fit]));
  const rest = Math.max(0, total - Math.min(items.length, fit));
  return (
    <HomeCard title="要対応" titleId="h-att" index={3} className="hm-att" testId="home-attention"
      extra={<span className={`hm-count num ${total === 0 ? "zero" : ""}`} data-testid="home-notice-pos" aria-label={`要対応 ${total} 件`}>{total}</span>}>
      {items.length === 0 && shown.length === 0 ? (
        data ? (
          <div className="hm-att-empty" data-testid="home-attention-empty">
            <span className="hm-ok-mark"><HomeIcon name="check" /></span>
            <b>要対応はありません</b><span>警報・失敗・承認待ちはここに出ます</span>
          </div>
        ) : <p className="hm-empty">読み込み中</p>
      ) : (
        <>
          <ul className="hm-att-list" ref={list}>
            {shown.map(({ item: n, leaving }, i) => {
              const lv = LEVEL[n.level], kd = kindOf(n);
              return (
                <li key={n.key} className={`hm-att-row ${lv.tone === "warn" ? "" : lv.tone} ${leaving ? "leave" : ""}`} data-level={n.level} data-testid={i === 0 && !leaving ? "home-notice" : "home-notice-row"}
                  role={n.level === "error" ? "alert" : undefined}>
                  <span className="hm-lv"><HomeIcon name={n.level === "error" ? "close" : "alert"} className="" strokeWidth={2.4} />{kd.label}</span>
                  <div className="hm-att-t"><b title={n.title}>{n.title}</b>{n.message && n.message !== n.title && <span title={n.message}>{n.message}</span>}</div>
                  <div className="hm-act-btns">
                    <Link to={n.to} className={`hm-act-btn ${kd.primary ? "primary" : ""}`}>{kd.act}</Link>
                    {(expert || !n.key.startsWith("approval:")) && <button type="button" className="hm-x-btn" aria-label={`「${n.title}」を閉じる（既読にする）`} disabled={dismiss.isPending} onClick={() => dismiss.mutate(n.key)}><HomeIcon name="close" /></button>}
                  </div>
                </li>
              );
            })}
          </ul>
          {rest > 0 && <p className="hm-att-more num" data-testid="home-attention-more">ほか {rest} 件</p>}
        </>
      )}
    </HomeCard>
  );
}
