/** ⑤ 動いているもの: Add-on の道具のジョブ（光の流れる棒）・クラウドの呼び出し（生成中は 4 本の棒）・順番待ち（3 つの点）・
 *  直前に終わったもの 1 件・稼働中アプリの札（失敗は赤枠）。進み率が API に無いジョブは、経過時間と光の棒で出す。 */
import { useMemo, useRef } from "react";
import { selectApps, selectCloud, selectJobs, useHomeSummary, type HomeSummary } from "../../api/homeSummary";
import { LENT_KIND, splitAgentToolKind, workProgressText, WORK_JOB_KIND, type AgentToolJob, type BorrowedProgress, type WorkProgress } from "../../api/addonTools";
import { useExpert } from "../../components/ExpertSwitch";
import { formatUptime } from "../../lib/format";
import { Count } from "./Count";
import { HomeIcon, type HomeIconName } from "./icons";
import { Dots, Eq, HomeCard, StatusDot, type DotTone } from "./parts";
import { useFitCount } from "./useHomeLive";

type Job = AgentToolJob & { progress?: WorkProgress & BorrowedProgress };
/** 仕事の名前と、その下の 1 行の頭（Add-on の名前と借りている機械か、動かしている機械と「終わった数 / 全部の数」か、頼んできた機械）。 */
const jobText = (j: Job) => {
  if (j.kind === WORK_JOB_KIND) return { title: j.title, sub: workProgressText(j.progress) };
  if (j.kind === LENT_KIND) return { title: j.title, sub: j.progress?.status ?? "" };
  const { addon, tool } = splitAgentToolKind(j.kind);
  return { title: tool || j.title, sub: [addon, j.progress?.machine].filter(Boolean).join(" · ") };
};
const iconOf = (kind: string): HomeIconName => (/image|picture|3d|trellis|画像/i.test(kind) ? "image" : /music|audio|sonic|sound|voice/i.test(kind) ? "music" : "bolt");
const ago = (t: number) => { const s = Math.max(0, Date.now() / 1000 - t); return s < 60 ? "たった今" : s < 3600 ? `${Math.round(s / 60)} 分前` : `${Math.floor(s / 3600)} 時間前`; };

const selectAddons = (s: HomeSummary) => s.sections.addons;
const addonTone = (state: string): DotTone => (state === "healthy" ? "ok" : state === "enabling" || state === "setup_required" || state === "degraded" || state === "installed_disabled" ? "wait" : "err");

interface Row { key: string; kind: "run" | "wait" | "done" | "fail"; icon: HomeIconName; title: string; sub: string; pct?: number | null; eq?: boolean; hide?: boolean; lost?: boolean }

export function ActivityCard() {
  const expert = useExpert();
  const jobs = useHomeSummary(selectJobs).data;
  const cloud = useHomeSummary(selectCloud).data;
  const apps = useHomeSummary(selectApps).data;
  const addons = useHomeSummary(selectAddons).data;
  const list = useRef<HTMLUListElement>(null);
  const rows = useMemo<Row[]>(() => {
    const out: Row[] = [];
    const items = (jobs?.items ?? []) as Job[];
    for (const j of items) {
      if (j.status !== "running" && j.status !== "queued") continue;
      const { title, sub } = jobText(j);
      const total = j.progress?.total, done = j.progress?.completed;
      const pct = total && done != null ? Math.round((done / total) * 100) : null;
      const elapsed = j.created_at ? formatUptime(Date.now() / 1000 - j.created_at) : "";
      const lost = j.status === "running" && j.progress?.lost;
      out.push({ key: `job:${j.id}`, kind: lost || j.status === "queued" ? "wait" : "run", icon: iconOf(j.kind), title, pct, lost,
        sub: lost ? j.progress?.status ?? "" : `${sub}${j.status === "queued" ? " · 順番待ち" : elapsed ? ` · 経過 ${elapsed}` : ""}` });
    }
    for (const [i, c] of (cloud?.running ?? []).entries()) {
      out.push({ key: `cloud:${i}:${c.model}`, kind: "run", icon: "cloud", title: c.caller_label || c.caller, sub: `${c.provider} · ${c.phase === "waiting" ? "応答待ち" : `${c.tokens.toLocaleString()} tok`}`, eq: c.phase === "generate" });
    }
    const last = items.find((j) => j.status === "succeeded" || j.status === "failed");
    if (last) {
      const { title, sub } = jobText(last);
      out.push({ key: `last:${last.id}`, kind: last.status === "failed" ? "fail" : "done", icon: last.status === "failed" ? "alert" : "check", title, sub: `${sub}${last.finished_at ? ` · ${ago(last.finished_at)}` : ""}`, hide: true });
    }
    return out;
  }, [jobs, cloud]);
  const fit = useFitCount(list, 44, 2, 12);
  const visible = rows.slice(0, fit);
  const appItems = [...(apps?.items ?? [])].sort((a, b) => Number(b.status === "FAILED") - Number(a.status === "FAILED") || Number(b.status === "RUNNING") - Number(a.status === "RUNNING"));
  const chips = appItems.filter((a) => a.status === "RUNNING" || a.status === "FAILED");
  return (
    <HomeCard title="動いているもの" titleId="h-act" to="/apps" moreLabel="Apps" index={4} className="hm-act" testId="home-activity">
      <ul className="hm-jobs" ref={list} data-testid="home-jobs">
        {visible.length === 0 && <li className="hm-empty">動いている仕事はありません<span className="hm-blank-x">画像・音・調査などの仕事と、外部の AI の呼び出しが、進み具合つきでここに並びます。</span></li>}
        {visible.map((r) => (
          <li key={r.key} className={`hm-job ${r.kind} ${r.hide ? "hm-opt-h" : ""}`} data-testid="home-job">
            <span className={`hm-j-ico ${r.kind === "done" ? "ok" : ""}`}><HomeIcon name={r.icon} /></span>
            <div className="hm-j-t"><b title={r.title}>{r.title}</b><span title={r.sub}>{r.sub}</span></div>
            {r.kind === "run" && !r.eq ? <div className="hm-j-bar"><i className={r.pct == null ? "ind" : ""} style={r.pct == null ? undefined : ({ "--p": (r.pct / 100).toFixed(3) } as React.CSSProperties)} /></div>
              : r.eq ? <Eq small /> : r.kind === "wait" ? <Dots /> : <span />}
            <span className="num hm-j-p">{r.kind === "run" ? (r.eq ? "生成中" : r.pct != null ? <><Count value={r.pct} />%</> : "実行中") : r.kind === "wait" ? (r.lost ? "切断中" : "待機") : r.kind === "fail" ? "失敗" : "完了"}</span>
          </li>
        ))}
      </ul>
      <div className="hm-apps" data-testid="home-apps">
        <span className="k">アプリ</span>
        {chips.slice(0, 5).map((a, i) => (
          <span key={a.id} className={`hm-app ${a.status === "FAILED" ? "bad" : ""} ${i >= 3 ? "hm-opt-w" : ""}`} title={expert && a.started_at ? `稼働 ${formatUptime((Date.now() - Date.parse(a.started_at)) / 1000)}` : undefined}>
            <i />{a.name}{a.status === "FAILED" && <span className="sr-only">（失敗）</span>}{expert && a.started_at && a.status === "RUNNING" && <small className="num">{formatUptime((Date.now() - Date.parse(a.started_at)) / 1000)}</small>}
          </span>
        ))}
        {chips.length > 5 && <span className="hm-app-more num">+{chips.length - 5}</span>}
        {chips.length === 0 && <span className="hm-empty">なし</span>}
      </div>
      {addons && addons.items.length > 0 && (
        <div className="hm-addons" data-testid="home-addons">
          <span className="k">Add-on</span>
          {addons.items.map((a) => <span key={a.id} className="hm-ad" title={`${a.name}: ${a.state}`}><StatusDot tone={addonTone(a.state)} />{a.name}</span>)}
        </div>
      )}
    </HomeCard>
  );
}
