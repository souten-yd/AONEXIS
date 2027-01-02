/** 設定の入口「今の様子」（PC・1100px〜。分類を選んでいないときの盤）。
 *  要対応があればそれが主役、無ければ「順調」。下に、AI・予定・更新のいまの値と行き先を並べる。
 *  ここは見るだけ（値を変える部品は置かない）。取得は各面と同じ読み取りを使い回し、開いたときだけ・権限の無い物は読まない。 */
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useAiTasks, useNoesisMain } from "../../api/aiTasks";
import { fetchNodes, nodesKey } from "../../api/inferenceNodes";
import { useAuth } from "../../stores";
import { MACHINE, ROUTES } from "../news/NoesisMainCard";
import { versionName, type ControlDeckUpdateStatus } from "./AppAutoUpdate";
import { useBand } from "./ScheduleSettings";
import { SETTINGS_CATEGORIES, placeLabel, type FaceId } from "./registry";
import { usePrefs } from "../../api/placement";
import { prefsLine } from "../placement/PrefsSettings";

const whereOf = (face: FaceId) => {
  const category = SETTINGS_CATEGORIES.find((c) => c.id === face || c.faces?.some((f) => f.id === face));
  return category ? placeLabel(category, category.faces?.find((f) => f.id === face)).split(" › ").slice(1).join(" › ") : "設定";
};

/** いまの値 1 行。押すと、変える面が開く。 */
function Row({ to, label, value, tone, testId }: { to: string; label: string; value: ReactNode; tone?: "warn" | "ok"; testId?: string }) {
  return (
    <li>
      <Link to={to} className="so-row" data-testid={testId}>
        <span className="k">{label}</span>
        <span className="v" data-tone={tone}>{value}</span>
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden><path d="m9 6 6 6-6 6" /></svg>
      </Link>
    </li>
  );
}

function Section({ title, i, children }: { title: string; i: number; children: ReactNode }) {
  return (
    <section className="lx-section lx-enter" style={{ "--i": i } as React.CSSProperties} aria-label={title}>
      <header className="lx-section-h"><h3>{title}</h3></header>
      <ul className="so-rows">{children}</ul>
    </section>
  );
}

/** AI の入り切り（設定を管理できる人・ワークフローを動かせる人）。 */
function AiRows({ manage }: { manage: boolean }) {
  const tasks = useAiTasks().data;
  const nodes = useQuery({ queryKey: nodesKey, queryFn: fetchNodes, enabled: manage, staleTime: 15_000 }).data;
  const noesis = useNoesisMain().data;
  const prefs = usePrefs().data;
  if (!tasks) return <li className="so-wait" role="status">読み込んでいます…</li>;
  const off = tasks.usages.filter((u) => !u.enabled);
  const tasksOff = tasks.usages.filter((u) => u.enabled).flatMap((u) => u.tasks).filter((t) => !t.enabled);
  const local = nodes?.local;
  return <>
    {prefs && <Row to="/settings/prefs" testId="so-prefs" label="まかせ方" tone={manage && !prefs.chosen.wake ? "warn" : undefined} value={prefsLine(prefs)} />}
    {manage && <Row to="/settings/ai-map" testId="so-ai-map" label="AI の早見表" value="どの作業が、どのモデル・どこで動くか" />}
    <Row to="/settings/aitasks" testId="so-auto" label="自動で動く作業" tone={tasks.paused ? "warn" : "ok"} value={tasks.paused ? "まとめて止めています" : "動かしています"} />
    <Row to="/settings/aitasks" testId="so-usages" label="AI を使う作業" tone={off.length ? "warn" : undefined}
      value={off.length ? `${off.length} 個を切にしています（${off.slice(0, 3).map((u) => u.label).join("・")}${off.length > 3 ? " ほか" : ""}）` : `${tasks.usages.length} 個とも入`} />
    {tasksOff.length > 0 && <Row to="/settings/aitasks" label="止めている自動の作業" tone="warn" value={tasksOff.slice(0, 3).map((t) => t.label).join("・") + (tasksOff.length > 3 ? " ほか" : "")} />}
    {local && <Row to="/settings/models" label="この機械の枠の空き" value={<span className="num">{Math.max(0, local.slots_total - local.slots_busy)} / {local.slots_total}</span>} />}
    {noesis?.main && <Row to="/settings/aitasks" testId="so-noesis" label="メインの Noesis" tone={noesis.ai?.paused ? "warn" : undefined}
      value={`${MACHINE[noesis.main.platform] ?? "Noesis"}・${noesis.ai ? (noesis.ai.paused ? "AI は切" : ROUTES.find((r) => r.id === noesis.ai!.route)?.title ?? "") : "AI の設定は読めません"}`} />}
  </>;
}

const minutesOf = (hhmm: string) => { const [h, m] = hhmm.split(":").map(Number); return (h || 0) * 60 + (m || 0); };

/** 次に動く・止まる予定（近い順に 4 つ）。帯と同じ読み取り（features/settings/ScheduleSettings.tsx の useBand）。 */
function NextRows({ manage, notify }: { manage: boolean; notify: boolean }) {
  const band = useBand(manage, notify);
  const now = new Date();
  const at = now.getHours() * 60 + now.getMinutes();
  const events = [
    ...band.points.map((p) => ({ label: p.label, time: p.time })),
    ...band.spans.map((s) => ({ label: `${s.label}（${s.end} まで）`, time: s.start })),
  ].map((e) => ({ ...e, wait: (minutesOf(e.time) - at + 1440) % 1440 })).sort((a, b) => a.wait - b.wait).slice(0, 4);
  if (events.length === 0) return <Row to="/settings/schedule" label="時刻を決めた予定" value="ありません" />;
  return <>{events.map((e) => <Row key={e.label} to="/settings/schedule" label={e.label}
    value={<span className="num">{e.time}<small>{e.wait < 60 ? `あと ${e.wait} 分` : `あと ${Math.floor(e.wait / 60)} 時間`}</small></span>} />)}</>;
}

function UpdateRows() {
  const { data } = useQuery({ queryKey: ["control-deck-update"], queryFn: () => api<ControlDeckUpdateStatus>("/system/control-deck-update"), retry: false, staleTime: 60_000 });
  if (!data) return <li className="so-wait" role="status">読み込んでいます…</li>;
  return <>
    <Row to="/settings/system" testId="so-version" label="本体の版" value={<span className="num">{versionName(data.current_release_tag, data.current_sha)}</span>} />
    <Row to="/settings/system" testId="so-update" label="更新" tone={data.error ? undefined : data.update_available ? "warn" : "ok"}
      value={data.error ? "確かめられませんでした" : data.update_available ? `新しい版があります（${versionName(data.release_tag, data.remote_sha)}）` : "最新です"} />
  </>;
}

export default function SettingsOverview({ attention }: { attention: Partial<Record<FaceId, string[]>> }) {
  const can = useAuth((s) => s.can);
  const manage = can("settings.manage");
  const runs = can("workflows.run");
  // 同じ理由が「守りと費用」と元の面の両方に出る。元の面（より近い場所）を残す
  const seen = new Map<string, FaceId>();
  for (const [face, reasons] of Object.entries(attention) as [FaceId, string[]][])
    for (const reason of reasons) if (!seen.has(reason) || seen.get(reason) === "guard") seen.set(reason, face);
  const needs = [...seen].map(([reason, face]) => ({ reason, face }));
  return (
    <div className="so" data-testid="settings-overview">
      <section className="lx-panel so-hero lx-enter" data-hero data-state={needs.length ? "attention" : "calm"} aria-labelledby="so-h">
        <p className="lx-eyebrow">今の様子</p>
        {needs.length > 0 ? <>
          <h2 id="so-h" className="so-title" data-testid="so-verdict"><span className="num">要対応 {needs.length} 件</span></h2>
          <ul className="so-needs">
            {needs.map((n) => (
              <li key={`${n.face}-${n.reason}`}>
                <Link to={`/settings/${n.face}`} data-testid="so-need">
                  <span className="lx-tag" data-tone="warn">要対応</span>
                  <span className="t">{n.reason}</span>
                  <span className="w">{whereOf(n.face)} ›</span>
                </Link>
              </li>
            ))}
          </ul>
        </> : <>
          <h2 id="so-h" className="so-title" data-testid="so-verdict">順調</h2>
          <p className="so-lead">{manage ? "確かめてほしい設定はありません。" : "あなたの設定に、確かめてほしい所はありません。"}左の分類か、上の検索（<kbd className="lx-kbd">/</kbd>）から設定を開けます。</p>
        </>}
      </section>
      <div className="so-grid">
        {(manage || runs) && <Section title="AI" i={1}><AiRows manage={manage} /></Section>}
        <Section title="次の予定" i={2}><NextRows manage={manage} notify={can("system.view")} /></Section>
        {manage && <Section title="更新" i={3}><UpdateRows /></Section>}
      </div>
    </div>
  );
}
