/** ① いまの状態: 「すべて順調／要対応 n 件」の一言と、LLM・ジョブ・アプリ・電力・今日の電気代・稼働時間。
 *  要対応が 0 になった時・ジョブが成功で終わった時に、丸が弾んで小さな祝い（最初の表示・失敗では出さない）。 */
import { useEffect, useLayoutEffect, useRef } from "react";
import { selectApps, useAttentionSelect, selectCloud, selectHost, selectJobs, selectRuntimes, useHomeSummary } from "../../api/homeSummary";
import { useIsMac } from "../../api/hooks";
import { useMetrics } from "../../stores";
import { useUxPrefs } from "../../stores/uxPrefs";
import { formatUptime } from "../../lib/format";
import { Count } from "./Count";
import { celebrate } from "./celebrate";
import { HomeIcon } from "./icons";
import { StatusDot, type DotTone } from "./parts";

export function StatusBand({ state }: { state: "attention" | "ok" | "idle" | "loading" }) {
  const attention = useHomeSummary(useAttentionSelect()).data;
  const runtimes = useHomeSummary(selectRuntimes).data;
  const jobs = useHomeSummary(selectJobs).data;
  const cloud = useHomeSummary(selectCloud).data;
  const apps = useHomeSummary(selectApps).data;
  const host = useHomeSummary(selectHost).data;
  const mac = useIsMac();      // 電力を読めない
  const power = useMetrics((s) => s.latest?.power);
  const uptimeLive = useMetrics((s) => s.latest?.uptime_seconds);
  const cheer = useUxPrefs((s) => s.homeCelebrate);
  const orb = useRef<HTMLDivElement>(null);
  const burst = useRef<HTMLSpanElement>(null);

  const n = attention?.total ?? 0;
  const endpoints = runtimes?.endpoints ?? [];
  const busy = endpoints.some((e) => e.busy > 0);
  const llm: { tone: DotTone; text: string } = busy ? { tone: "busy", text: "生成中" } : endpoints.length ? { tone: "ok", text: "待機中" } : { tone: "idle", text: "未ロード" };
  const jobCount = (jobs?.running ?? 0) + (cloud?.running?.length ?? 0);
  const watts = power ? (power.available && power.output_power_w != null ? power.output_power_w : power.total_watts_estimated) : null;
  const uptime = uptimeLive ?? (host?.boot_time ? Date.now() / 1000 - host.boot_time : null);

  // 要対応が > 0 から 0 になった時（最初の表示では出さない）
  const prevN = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (attention === undefined) return;
    const was = prevN.current;
    prevN.current = n;
    if (was !== undefined && was > 0 && n === 0) celebrate(orb.current, burst.current, cheer);
  }, [n, attention, cheer]);
  // ジョブが成功で終わった時（失敗・中断では出さない）
  const running = useRef<Set<string> | undefined>(undefined);
  useEffect(() => {
    if (!jobs) return;
    const now = new Set(jobs.items.filter((j) => j.status === "running" || j.status === "queued").map((j) => j.id));
    const before = running.current;
    running.current = now;
    if (!before) return;
    const done = jobs.items.some((j) => before.has(j.id) && j.status === "succeeded");
    if (done) celebrate(orb.current, burst.current, cheer);
  }, [jobs, cheer]);

  const head = state === "loading" ? "読み込み中" : n > 0 ? `要対応 ${n}` : "順調";
  const hint = state === "loading" ? "" : n > 0 ? `要対応 ${n} 件。押すと要対応のカードへ移ります` : busy ? "すべて順調・ローカル LLM が生成しています" : "すべて順調";
  const goAttention = () => {
    const el = document.querySelector<HTMLElement>("[data-testid=home-attention]");
    if (!el || getComputedStyle(el).display === "none") return;
    el.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "nearest" });
  };

  // 右のチップ: 入りきらない物を後ろから省く（優先 LLM > ジョブ > アプリ > 電力 > 電気代 > 稼働）。省いた物は下のカードに同じ値がある。
  const track = useRef<HTMLUListElement>(null);
  useLayoutEffect(() => {
    const el = track.current;
    if (!el) return;
    let raf = 0;
    const fit = () => {
      const chips = [...el.children] as HTMLElement[];
      for (const c of chips) c.hidden = false;
      for (let k = chips.length - 1; k > 0 && el.scrollWidth > el.clientWidth; k--) chips[k].hidden = true;
    };
    const again = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(fit); };
    fit();
    const ro = new ResizeObserver(again);
    ro.observe(el);
    return () => { ro.disconnect(); cancelAnimationFrame(raf); };
  });
  return (
    <section className="hm-card hm-hero" style={{ "--i": 0 } as React.CSSProperties} aria-label="いまの状態" data-testid="home-status">
      <button type="button" className="hm-hero-btn" onClick={goAttention} title={hint} aria-label={hint || head} data-testid="home-status-btn">
        <span className="hm-orb" ref={orb} aria-hidden>
          <span className="hm-orb-ring" />
          <HomeIcon name="check" className="hm-orb-ok" />
          <span className="hm-orb-n" />
          <span className="hm-burst" ref={burst} data-testid="home-burst" />
        </span>
        <span className="hm-hero-h" data-testid="home-status-head" role="status">{head}</span>
      </button>
      <ul className="hm-chips" ref={track} aria-label="要約">
        <li className="hm-chip" title="ローカル LLM"><StatusDot tone={llm.tone} /><b>{llm.text}</b></li>
        <li className="hm-chip"><b className="num"><Count value={jobCount} /></b><span className="k">ジョブ</span></li>
        <li className="hm-chip"><b className="num"><Count value={apps?.running} /></b><span className="k">アプリ</span></li>
        {!mac && <li className="hm-chip"><b className="num"><Count value={watts == null ? null : Math.round(watts)} /></b><span className="k">W</span></li>}
        {!mac && <li className="hm-chip" title="今日の電気代"><span className="k">約</span><b className="num"><Count value={power?.today_cost_yen == null ? null : Math.round(power.today_cost_yen)} /></b><span className="k">円</span></li>}
        <li className="hm-chip" title="稼働時間"><span className="k">稼働</span><b className="num">{uptime == null ? "—" : formatUptime(uptime)}</b></li>
      </ul>
    </section>
  );
}
