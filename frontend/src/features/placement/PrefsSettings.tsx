/** 設定 ›「まかせ方」（docs/design-one-computer.md の 3 節・8.2）。どこで・どのモデルで動かすかは、おまかせ。人が決めるのは 2 つだけ:
 *  休んでいる機械を起こすか・家の外の AI を使うか（好みは、判断の口が入る段で足す）。保存のボタンは無く、選ぶとすぐ効く。
 *  その下に、前に決めた指定（自分で決めた物）と、前からある細かい面への入口（くわしく）。
 *  - まだ選んでいない間は、前の版のとおりに動いている。休んでいる機械は、初めて開いた時に 1 回だけ聞く（選ぶまで、どれも押されていない）。
 *  - 変えられるのは設定を管理できる人。ほかの人には、いまの決まりが見えるだけ。 */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../../api/client";
import { OUTSIDE_LABEL, WAKE_LABEL, usePrefs, useSavePrefs, type OutsidePref, type PlacementPrefs, type WakePref } from "../../api/placement";
import { Skeleton } from "../../components/ui";
import { useAuth } from "../../stores";
import { WAKE_DAILY_LIMIT } from "../machines/mood";
import { DETAIL_LABEL, SETTINGS_CATEGORIES, facesOf } from "../settings/registry";
import { settingsCardClass, settingsHintClass } from "../settings/primitives";
import { Pins } from "./Pins";

const WAKES: WakePref[] = ["auto", "ask", "never"];
const OUTSIDES: OutsidePref[] = ["never", "ask", "auto"];
/** 選んだ時に、何が起きるか（1 文）。 */
const WAKE_NOW: Record<WakePref, string> = {
  auto: "要る時に、休んでいる機械を起こして使います。",
  ask: "起こす前に、頼んだその場で聞きます。答えるまで、何も起こしません。",
  never: "起きている機械だけで動かします。「起こす」を押した時は、起こします。",
};
const OUTSIDE_NOW: Record<OutsidePref, string> = {
  never: "家の外の AI へは、何も送りません。",
  ask: "送る前に、頼んだその場で聞きます。答えるまで、何も送りません。",
  auto: "決めた上限の中で、聞かずに使います。",
};
const link = "font-semibold text-accent-700 underline underline-offset-2 dark:text-accent-300";

/** 3 つから 1 つ。同じ幅で並べ、押す所は 44px。value が null の間は、どれも押されていない（まだ選んでいない）。 */
function Seg<T extends string>({ label, options, labels, value, onChange, disabled, mark }: {
  label: string; options: T[]; labels: Record<T, string>; value: T | null; onChange: (value: T) => void; disabled?: boolean; mark?: T;
}) {
  return (
    <div role="group" aria-label={label} className="grid auto-cols-fr grid-flow-col gap-1 rounded-xl bg-zinc-100 p-1 dark:bg-zinc-800">
      {options.map((id) => (
        <button key={id} type="button" aria-pressed={value === id} disabled={disabled} onClick={() => { if (value !== id) onChange(id); }}
          className={`relative min-h-11 rounded-lg px-1.5 text-[13px] font-semibold leading-tight transition-colors disabled:cursor-not-allowed ${value === id
            ? "bg-white text-zinc-900 shadow-sm ring-1 ring-zinc-200 dark:bg-zinc-950 dark:text-zinc-50 dark:ring-zinc-700"
            : `text-zinc-600 dark:text-zinc-300 ${disabled ? "opacity-60" : "hover:text-zinc-900 dark:hover:text-zinc-50"}`}`}>
          {labels[id]}{mark === id && <span className="block text-[10px] font-medium text-accent-700 dark:text-accent-300">おすすめ</span>}
        </button>
      ))}
    </div>
  );
}

/** 1 つの設定の行。PC は左に問い・右に選択、スマートフォンは問いの下に選択。 */
function Pref({ id, title, hint, first, unchosen, more, children }: { id: string; title: string; hint: React.ReactNode; first?: boolean; unchosen?: boolean; more?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div data-pref={id} data-first-time={first ? "" : undefined}
      className={`grid gap-x-7 gap-y-3 px-4 py-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] md:items-center md:px-5 md:py-5 ${first ? "bg-accent-50/70 dark:bg-accent-600/10" : ""}`}>
      <div className="min-w-0">
        {first && <p className="mb-1 text-xs font-semibold text-accent-700 dark:text-accent-300">はじめに、1 つだけ決めてください</p>}
        <h3 className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[15px] font-semibold">{title}
          {unchosen && <span data-pref-unchosen className="rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] font-normal text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">まだ選んでいません（前のとおりに動いています）</span>}</h3>
        <p className={`mt-1 ${settingsHintClass}`}>{hint}</p>
        {more}
      </div>
      <div className="min-w-0 space-y-2">{children}</div>
    </div>
  );
}

export function PrefsSettings() {
  const can = useAuth((s) => s.can);
  const manage = can("settings.manage");
  const { data, isError, refetch } = usePrefs();
  const save = useSavePrefs();
  // 選んだ直後は、保存の返事を待たずに選んだ方を見せる（断られたら元へ戻り、訳を出す）
  const sent = save.isPending ? save.variables : undefined;
  const refusal = save.error instanceof ApiError ? save.error.detail as { code?: string; message?: string; where?: string } | undefined : undefined;
  const failedOn = save.isError ? (save.variables?.outside !== undefined ? "outside" : "wake") : "";
  const [saved, setSaved] = useState("");
  useEffect(() => {
    if (!saved) return;
    const timer = window.setTimeout(() => setSaved(""), 2500);
    return () => window.clearTimeout(timer);
  }, [saved]);
  const details = facesOf(SETTINGS_CATEGORIES.find((category) => category.id === "prefs")!, can).filter((face) => face.detail);

  if (isError) return <p role="alert" className="text-sm">読み込めませんでした。<button type="button" className="min-h-11 px-2 underline" onClick={() => void refetch()}>もう一度読む</button></p>;
  if (!data) return <Skeleton className="h-56 rounded-2xl" />;
  const choose = (body: { wake?: WakePref; outside?: OutsidePref }) => save.mutate(body, { onSuccess: () => setSaved(body.wake ? "wake" : "outside") });
  const wake: WakePref | null = sent?.wake ?? (data.chosen.wake ? data.wake : null);
  const outside = sent?.outside ?? data.outside;
  const count = data.outside_available ? 2 : 1;
  const error = (on: string) => failedOn === on && (
    <p role="alert" className="text-xs leading-relaxed text-amber-800 dark:text-amber-300" data-pref-refused>
      {refusal?.code === "prefs_refused" ? refusal.message : `変えられませんでした。前のままです。${save.error instanceof Error ? save.error.message : ""}`}
      {refusal?.where && <Link to={refusal.where} className={`ml-1 inline-flex min-h-11 items-center ${link}`}>その設定を開く</Link>}
    </p>
  );
  const done = (on: string) => saved === on && !save.isPending && <span role="status" className="text-xs font-medium text-emerald-700 dark:text-emerald-400">変えました</span>;

  return (
    <div className="space-y-5" data-testid="prefs">
      <p className="max-w-[44em] text-sm leading-relaxed text-zinc-600 dark:text-zinc-300" data-prefs-lead>
        どこで・どのモデルで動かすかは、こちらで決めます。決めるのは、この {count} つだけです。前に決めた細かい設定は、下にそのまま残っています。
      </p>
      {!manage && <p role="note" className="rounded-xl border border-dashed border-zinc-300 px-3 py-2 text-xs leading-relaxed text-zinc-600 dark:border-zinc-700 dark:text-zinc-300" data-prefs-readonly>
        いまの決まりを見られます。変えるには、設定を管理する権限が要ります。</p>}
      <section className={`${settingsCardClass} divide-y divide-zinc-100 overflow-hidden !p-0 dark:divide-zinc-800`} aria-label="まかせ方の設定">
        <Pref id="wake" title="休んでいる機械" first={manage && !data.chosen.wake}
          hint="人が頼んだ仕事で、休んでいる機械を起こすか。"
          more={<details className="mt-1 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400" data-pref-rules>
            <summary className="-ml-1 inline-flex min-h-11 cursor-pointer items-center rounded-lg px-1 font-semibold text-zinc-600 dark:text-zinc-300"><svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2.4" aria-hidden className="mr-1 transition-transform [details[open]_&]:rotate-90"><path d="m9 6 6 6-6 6" /></svg>どれを選んでも同じ決まり</summary>
            <ul className="list-disc space-y-1 pb-1 pl-5">
              <li>「起こす」を押した時は、必ず起こします。予約した仕事と、控えへの写しも起こします（ゲームをする機械を除く）。</li>
              <li>起こすのは、機械ごとに 24 時間で {WAKE_DAILY_LIMIT} 回まで（機械を傷めないため）。超えた分は、人の頼みなら聞きます。</li>
              <li>ゲームをする機械は最後に使い、ほかの機械では足りない時だけ起こします。ゲーム中は使いません。ゲームをする機械か分からない間は、起こすのを控えます。</li>
            </ul>
          </details>}>
          <Seg label="休んでいる機械" options={WAKES} labels={WAKE_LABEL} value={wake} disabled={!manage || save.isPending} mark={data.chosen.wake ? undefined : "auto"} onChange={(value) => choose({ wake: value })} />
          <p className={settingsHintClass} data-pref-now>
            {wake ? WAKE_NOW[wake] : `まだ選んでいません。選ぶまでは、前のとおりに動きます（いまは「${WAKE_LABEL[data.wake]}」に近い動きです）。`} {done("wake")}
          </p>
          {error("wake")}
        </Pref>
        {data.outside_available && (
          <Pref id="outside" title="家の外の AI" unchosen={!data.chosen.outside && !sent?.outside}
            hint="外の GPU と、クラウドの AI を使うか。守る資料は、どれを選んでも外へ出しません。"
            more={<Link to={data.outside_limit.where} data-pref-limit className="-ml-1 mt-0.5 inline-flex min-h-11 items-center gap-1 rounded-lg px-1 text-xs font-semibold text-accent-700 hover:underline dark:text-accent-300">
              {data.outside_limit.set ? "上限額を見る" : "上限額を決める（「上限まで自動」に要ります）"}
              <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden><path d="m9 6 6 6-6 6" /></svg></Link>}>
            <Seg label="家の外の AI" options={OUTSIDES} labels={OUTSIDE_LABEL} value={outside} disabled={!manage || save.isPending} onChange={(value) => choose({ outside: value })} />
            <p className={settingsHintClass} data-pref-now>
              {OUTSIDE_NOW[outside]} {done("outside")}
            </p>
            {error("outside")}
          </Pref>
        )}
      </section>
      {manage && <Pins />}
      {details.length > 0 && (
        <section className={`${settingsCardClass} overflow-hidden !p-0`} data-testid="prefs-details" aria-labelledby="prefs-details-title">
          <header className="px-4 pb-3 pt-4 md:px-5">
            <h3 id="prefs-details-title" className="text-sm font-semibold">{DETAIL_LABEL}</h3>
            <p className={`mt-1 ${settingsHintClass}`}>前からある細かい設定です。ふだんは開かなくて大丈夫です。</p>
          </header>
          <ul className="divide-y divide-zinc-100 border-t border-zinc-100 dark:divide-zinc-800 dark:border-zinc-800">
            {details.map((face) => (
              <li key={face.id}>
                <Link to={`/settings/${face.id}`} className="flex min-h-[3.25rem] items-center gap-3 px-4 py-2.5 hover:bg-zinc-50 dark:hover:bg-zinc-800/60 md:px-5">
                  <span className="min-w-0 flex-1"><span className="block text-sm font-semibold">{face.label}</span><span className={`block ${settingsHintClass}`}>{face.summary}</span></span>
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden className="shrink-0 text-zinc-400"><path d="m9 6 6 6-6 6" /></svg>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}
      {!manage && <p className={settingsHintClass} data-prefs-more>前に決めた指定（自分で決めた物）と細かい設定は、設定を管理できる人が見られます。</p>}
    </div>
  );
}

/** ほかの画面に出す、いまの決まりの 1 行（「休んでいる機械: 自動で起こす」）。 */
export const prefsLine = (prefs: PlacementPrefs) => [
  `休んでいる機械: ${prefs.chosen.wake ? WAKE_LABEL[prefs.wake] : "まだ選んでいません"}`,
  ...(prefs.outside_available ? [`家の外の AI: ${OUTSIDE_LABEL[prefs.outside]}`] : []),
].join("・");
