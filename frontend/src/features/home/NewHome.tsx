/** 新しいホーム（ホームの作り直し 段 3・4・docs/design-home-redesign.md・見本 docs/ui-mock-home/）。
 *  データは useHomeSummary（要約 1 本）とメトリクスの WebSocket・グラフの種だけ。新しい取得は増やさない。
 *  段 4 で既定にした（旧い Dashboard.tsx と切り替えは消した。保存済みの newHome:false は読まず新しいホームで開く）。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { filterAttention, selectRuntimes, useHomeApprovalsSync, useHomeSummary, type HomeSummary } from "../../api/homeSummary";
import { useUxPrefs } from "../../stores/uxPrefs";
import { ExpertSwitch } from "../../components/ExpertSwitch";
import { PageHeader } from "../../components/PageHeader";
import { countRender } from "../../lib/debugFlags";
import { useMetrics } from "../../stores";
import { ActivityCard } from "./ActivityCard";
import { AttentionCard } from "./AttentionCard";
import { FlowCard } from "./FlowCard";
import { GpuCard } from "./GpuCard";
import { NewsCard } from "./NewsCard";
import { NextCard } from "./NextCard";
import { StatusBand } from "./StatusBand";
import { SystemCard } from "./SystemCard";
import { usePauseWhenHidden } from "./useHomeLive";
import "./home.css";

/** 時間帯（PC の盤の地の階調と、ひとことに使う）。開いたときに 1 回だけ決める */
export function daypart(hour = new Date().getHours()): "morning" | "day" | "dusk" | "night" {
  return hour >= 5 && hour < 10 ? "morning" : hour >= 10 && hour < 16 ? "day" : hour >= 16 && hour < 19 ? "dusk" : "night";
}

const selectStateFor = (showTests: boolean) => (s: HomeSummary) => {
  if (!s.sections.attention && !s.sections.runtimes) return "loading";
  if ((filterAttention(s.sections.attention, showTests)?.total ?? 0) > 0) return "attention";
  return (selectRuntimes(s)?.endpoints ?? []).some((e) => e.busy > 0) ? "ok" : "idle";
};

function LiveState() {
  const status = useMetrics((s) => s.status);
  return <span className="inline-flex items-center gap-1.5 text-[11px] text-zinc-500" data-testid="live-state"><i className={`cd-calm h-1.5 w-1.5 rounded-full ${status === "live" ? "bg-emerald-500 animate-pulse" : "bg-amber-500"}`} />{status === "live" ? "ライブ" : "接続中"}</span>;
}

export default function NewHomePage() {
  useEffect(() => countRender("NewHomePage"));
  useHomeApprovalsSync();           // 殻の承認の 30 秒ごとの取り直しを、ホームを開いている間は要約の値で代える
  const root = useRef<HTMLDivElement>(null);
  usePauseWhenHidden(root);         // 画面が隠れたら CSS の動きを全部止める（数字の rAF は Count が止める・取得は要約が止める）
  const [part] = useState(() => daypart());
  const showTests = useUxPrefs((s) => s.homeTestFailures);
  const state = useHomeSummary(useMemo(() => selectStateFor(showTests), [showTests])).data ?? "loading";
  return (
    <div className="hm" ref={root} data-testid="new-home" data-daypart={part}>
      <PageHeader title="Home" className="mb-0" actions={<><LiveState /><ExpertSwitch /></>} />
      <div className="hm-home" data-state={state === "loading" ? "idle" : state} data-testid="home-grid">
        <StatusBand state={state as "attention" | "ok" | "idle" | "loading"} />
        {/* 機械の今（GPU とシステム）は、PC では 1 枚の主役の盤にまとめる。それより狭い幅では包みは消え（display: contents）、前と同じ 2 枚のカード */}
        <div className="hm-deck" data-testid="home-deck"><GpuCard /><SystemCard /></div>
        <FlowCard />
        <AttentionCard />
        <NewsCard />
        <ActivityCard />
        <NextCard />
      </div>
    </div>
  );
}
