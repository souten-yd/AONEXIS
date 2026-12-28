/** 設定 › 予定と通知 › 自動の予定（2026-12-26）。決まった時刻に動くもの・止まるものを 1 か所で変える。
 *  上の帯は 0〜24 時の見取り図。下の行は、行ごとに前と同じ権限で出し分ける（面そのものは誰でも開ける）。 */
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useAiTasks } from "../../api/aiTasks";
import { useNewsSettings, useSaveNewsSettings, type NewsRuntimeSettings } from "../../api/news";
import { getSpeechUpdates } from "../../api/speech";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { useAuth, useToasts } from "../../stores";
import { QuietHours, type NotificationView } from "../alerts/QuietHours";
import { AppAutoUpdate } from "./AppAutoUpdate";
import { FeatureAutoUpdate } from "./FeatureAutoUpdate";
import { SpeechAutoUpdate } from "./SpeechAutoUpdate";
import { AiTaskSwitch } from "./UsageRows";
import { SettingsCard, SwitchRow, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

interface Span { label: string; start: string; end: string }
interface Point { label: string; time: string }

const minutes = (hhmm: string) => { const [h, m] = hhmm.split(":").map(Number); return (h || 0) * 60 + (m || 0); };
const pct = (hhmm: string) => (minutes(hhmm) / 1440) * 100;

/** 1 日の帯。止まる時間は帯、始まる時刻は印。見た目は見取り図で、読み上げには文を渡す。 */
function DayBand({ spans, points }: { spans: Span[]; points: Point[] }) {
  const rows = [...spans.map((s) => s.label), ...points.map((p) => p.label)];
  const pc = useMediaQuery("(min-width: 1100px)");
  const text = [...spans.map((s) => `${s.label}は ${s.start} から ${s.end} まで`), ...points.map((p) => `${p.label}は ${p.time}`)].join("、");
  return (
    <SettingsCard title="1 日の流れ" testId="schedule-band" description="時刻はサーバーの時計です。切にしたものは出ません。">
      <p className="sr-only" data-testid="schedule-band-text">{text || "時刻を決めた予定はありません。"}</p>
      {rows.length === 0 ? <p className={settingsHintClass} aria-hidden>時刻を決めた予定はありません。</p> : pc ? <DayChart spans={spans} points={points} /> : (
        <div aria-hidden className="space-y-1.5 text-[11px]">
          {spans.map((s) => (
            <div key={s.label} className="flex items-center gap-2">
              <span className="w-32 shrink-0 truncate text-zinc-500">{s.label}</span>
              <span className="relative h-2.5 min-w-0 flex-1 rounded-full bg-zinc-100 dark:bg-zinc-800">
                {/* 日をまたぐ時間帯は 2 本に分ける */}
                {(minutes(s.start) <= minutes(s.end) ? [[s.start, s.end]] : [[s.start, "24:00"], ["00:00", s.end]]).map(([a, b]) => (
                  <span key={a} className="absolute inset-y-0 rounded-full bg-accent-600/60" style={{ left: `${pct(a)}%`, width: `${pct(b) - pct(a)}%` }} />
                ))}
              </span>
            </div>
          ))}
          {points.map((p) => (
            <div key={p.label} className="flex items-center gap-2">
              <span className="w-32 shrink-0 truncate text-zinc-500">{p.label}</span>
              <span className="relative h-2.5 min-w-0 flex-1 rounded-full bg-zinc-100 dark:bg-zinc-800">
                <span className="absolute top-0 h-2.5 w-2.5 -translate-x-1/2 rounded-full bg-accent-600" style={{ left: `${pct(p.time)}%` }} />
              </span>
            </div>
          ))}
          <div className="flex gap-2"><span className="w-32 shrink-0" /><span className="num flex min-w-0 flex-1 justify-between text-zinc-400">{[0, 6, 12, 18, 24].map((h) => <span key={h}>{h}</span>)}</span></div>
        </div>
      )}
    </SettingsCard>
  );
}

const hhmm = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

/** PC の 1 日の帯: 夜と昼の地の上に、止まる時間は帯・始まる時刻は印・いまの時刻は縦の線。名前は行ごとに左へ置き、重なっても読める。
 *  見取り図なので読み上げには渡さない（文は DayBand の sr-only）。いまの時刻はこの端末の時計で、開いたときの位置のまま（動かし続けない）。 */
function DayChart({ spans, points }: { spans: Span[]; points: Point[] }) {
  const [now] = useState(() => { const d = new Date(); return d.getHours() * 60 + d.getMinutes(); });
  const next = [...points.map((p) => ({ label: p.label, time: p.time, verb: "" })), ...spans.map((s) => ({ label: s.label, time: s.start, verb: "が始まる" }))]
    .map((e) => ({ ...e, wait: (minutes(e.time) - now + 1440) % 1440 })).sort((a, b) => a.wait - b.wait)[0];
  return (
    <div aria-hidden className="st-day" data-testid="schedule-chart">
      {next && <p className="st-day-next"><span className="lx-eyebrow">次</span><b className="num">{next.time}</b>{next.label}{next.verb}
        <small>{next.wait < 60 ? `あと ${next.wait} 分` : `あと ${Math.floor(next.wait / 60)} 時間 ${next.wait % 60} 分`}</small></p>}
      <div className="st-day-chart" style={{ "--now": now / 1440 } as React.CSSProperties}>
        <div className="st-day-axis"><span />{[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => <i key={h} className="num" style={{ "--x": h / 24 } as React.CSSProperties}>{h}</i>)}<span /></div>
        {spans.map((s) => (
          <div key={s.label} className="st-day-row" data-kind="span">
            <span className="n">{s.label}</span>
            <span className="t">
              {/* 日をまたぐ時間帯は 2 本に分ける */}
              {(minutes(s.start) <= minutes(s.end) ? [[s.start, s.end]] : [[s.start, "24:00"], ["00:00", s.end]]).map(([a, b]) => (
                <i key={a} className="bar" style={{ "--a": pct(a) / 100, "--b": pct(b) / 100 } as React.CSSProperties} />
              ))}
            </span>
            <span className="v num">{s.start}–{s.end}</span>
          </div>
        ))}
        {points.map((p) => (
          <div key={p.label} className="st-day-row" data-kind="point">
            <span className="n">{p.label}</span>
            <span className="t"><i className="dot" style={{ "--a": pct(p.time) / 100 } as React.CSSProperties} /></span>
            <span className="v num">{p.time}</span>
          </div>
        ))}
        <div className="st-day-now"><span /><span className="t"><i><b className="num">いま {hhmm(now)}</b></i></span><span /></div>
      </div>
      <p className="st-day-key"><span data-k="span">止まる時間</span><span data-k="point">始まる時刻</span><span data-k="night">夜（18〜6 時）</span></p>
    </div>
  );
}

/** ニュースの取得しない時間帯・日刊と週刊の時刻。押した・欄を離れたところで保存する。見るのは誰でも、変えるのは管理権限。 */
function NewsSchedule() {
  const { data } = useNewsSettings();
  const save = useSaveNewsSettings();
  const paused = useAiTasks().data?.paused ?? false;
  const toast = useToasts((s) => s.show);
  const canEdit = useAuth((s) => s.can)("settings.manage");
  const [draft, setDraft] = useState<NewsRuntimeSettings | null>(null);
  useEffect(() => { if (data) setDraft(data.settings); }, [data]);
  if (!data || !draft) return null;
  const dis = !canEdit;
  const commit = (patch: Partial<NewsRuntimeSettings>) => {
    const next = { ...data.settings, ...patch };
    setDraft(next);
    if (JSON.stringify(next) === JSON.stringify(data.settings)) return;
    save.mutate(next, { onSuccess: () => toast("保存しました", "success"), onError: (e) => toast(e instanceof Error ? e.message : "保存できませんでした", "error") });
  };
  const time = (aria: string, value: string, set: (v: string) => NewsRuntimeSettings) => (
    <input type="time" aria-label={aria} value={value} disabled={dis} className={`${settingsInputClass} mt-1`}
      onChange={(e) => setDraft(set(e.target.value))} onBlur={() => { if (value) commit({ quiet: draft.quiet, digest_daily: draft.digest_daily, digest_weekly: draft.digest_weekly }); }} />
  );
  const label = "block text-xs text-zinc-500 dark:text-zinc-400";
  return <>
    <SettingsCard title="ニュースを取得しない時間帯" testId="schedule-news-quiet">
      <SwitchRow label="取得しない時間帯を決める" hint="この間は記事を取りに行きません（まとめの時刻には影響しません）" ariaLabel="取得しない時間帯を決める" checked={draft.quiet.enabled} disabled={dis}
        onChange={(on) => commit({ quiet: { ...draft.quiet, enabled: on } })} />
      {draft.quiet.enabled && (
        <div className="mt-3 grid grid-cols-2 gap-2">
          <label className={label}>開始{time("取得しない時間帯の開始", draft.quiet.start, (v) => ({ ...draft, quiet: { ...draft.quiet, start: v } }))}</label>
          <label className={label}>終わり{time("取得しない時間帯の終わり", draft.quiet.end, (v) => ({ ...draft, quiet: { ...draft.quiet, end: v } }))}</label>
        </div>
      )}
    </SettingsCard>
    <SettingsCard title="日刊・週刊のまとめ" testId="schedule-digest"
      description={paused ? "自動で動く作業をまとめて止めているので、時刻になっても作りません。" : "決めた時刻に、ニュースのまとめを作ります。重点とモデルは、ニュースの面と AI の使い方で変えます。"}>
      <AiTaskSwitch taskId="news_digest_daily" />
      {draft.digest_daily.enabled && <label className={`${label} mt-2`}>日刊の時刻{time("日刊の時刻", draft.digest_daily.time, (v) => ({ ...draft, digest_daily: { ...draft.digest_daily, time: v } }))}</label>}
      <div className="mt-3"><AiTaskSwitch taskId="news_digest_weekly" /></div>
      {draft.digest_weekly.enabled && <div className="mt-2 grid grid-cols-2 gap-2">
        <label className={label}>週刊の曜日
          <select aria-label="週刊の曜日" value={draft.digest_weekly.weekday} disabled={dis} onChange={(e) => commit({ digest_weekly: { ...draft.digest_weekly, weekday: Number(e.target.value) } })} className={`${settingsSelectClass} mt-1 w-full`}>
            {data.weekdays.map((w, i) => <option key={w} value={i}>{w}曜日</option>)}</select></label>
        <label className={label}>週刊の時刻{time("週刊の時刻", draft.digest_weekly.time, (v) => ({ ...draft, digest_weekly: { ...draft.digest_weekly, time: v } }))}</label>
      </div>}
    </SettingsCard>
  </>;
}

/** 帯に出す時刻。それぞれの行と同じ読み取りで、権限の無い物は読まない。 */
export function useBand(manage: boolean, notify: boolean) {
  const news = useNewsSettings().data?.settings;
  const paused = useAiTasks().data?.paused ?? false;
  const feature = useQuery({ queryKey: ["feature-auto-update"], queryFn: () => api<{ enabled: boolean; time: string }>("/features/auto-update"), enabled: manage }).data;
  const speech = useQuery({ queryKey: ["speech-updates"], queryFn: getSpeechUpdates, enabled: manage }).data?.auto;
  const notice = useQuery({ queryKey: ["notification-settings"], queryFn: () => api<NotificationView>("/notification-settings"), enabled: notify }).data?.quiet;
  const spans: Span[] = [];
  const points: Point[] = [];
  if (notice?.enabled) spans.push({ label: "通知のお休み", start: notice.start, end: notice.end });
  if (news?.quiet.enabled) spans.push({ label: "ニュースを取得しない", start: news.quiet.start, end: news.quiet.end });
  if (news?.digest_daily.enabled && !paused) points.push({ label: "日刊のまとめ", time: news.digest_daily.time });
  if (news?.digest_weekly.enabled && !paused) points.push({ label: "週刊のまとめ（曜日あり）", time: news.digest_weekly.time });
  if (feature?.enabled) points.push({ label: "オプション機能の更新", time: feature.time });
  if (speech?.enabled) points.push({ label: "音声モデルの更新", time: speech.time });
  return { spans, points };
}

export function ScheduleSettings() {
  const can = useAuth((s) => s.can);
  const manage = can("settings.manage");
  const notify = can("system.view");
  const band = useBand(manage, notify);
  return (
    <div className="space-y-4" data-testid="schedule">
      <DayBand {...band} />
      {manage && <>
        <AppAutoUpdate />
        <SettingsCard title="オプション機能の自動更新" testId="schedule-feature-update"
          description="導入した機能を、この時刻を過ぎたら 1 日 1 回まとめて更新します。使っている間は待ち、空いたら始めます。"><FeatureAutoUpdate mode="schedule" /></SettingsCard>
        <SpeechAutoUpdate />
      </>}
      <NewsSchedule />
      {notify && <QuietHours />}
    </div>
  );
}
