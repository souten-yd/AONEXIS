/** Apps の PC の姿（幅 1360px〜・一覧＋詳細。docs/design-lux-desktop.md 4.2）。
 *  左: アプリの一覧（状態で絞る）。右: 選んだアプリの今（数字・設定・ログの末尾）。選んでいないときは「アプリの今」（まとめ）。
 *  操作は主操作 1 個＋メニュー。破壊的な操作（強制停止・削除）はメニューの中で、確認は前のまま。 */
import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { useAppAction } from "../../api/hooks";
import { useAuth, useToasts } from "../../stores";
import { formatBytes, formatUptime } from "../../lib/format";
import { DropdownMenu, StatusBadge } from "../../components/ui";
import { IconChevronRight, IconDots, IconGrid, IconLogs, IconPlus, IconChart, IconSearch } from "../../components/icons";
import type { ManagedApp } from "../../types";
import { appFacts, canRunSystemdAction, formatStartedAt } from "./appView";
import { EmptyStage, Lamp, Meter, NextList, SectionH, useEscape, type Tone } from "../lux/kit";

export interface AppsDeskProps {
  apps: ManagedApp[];
  selectedId: number | null;
  onSelect: (id: number | null) => void;
  onAdd: () => void;
  onEdit: (app: ManagedApp) => void;
  onDelete: (app: ManagedApp) => void;
  onWeb: (app: ManagedApp) => void;
  hasWeb: (app: ManagedApp) => boolean;
  primaryAction: (app: ManagedApp) => { label: string; icon: React.ReactNode; action: string; perm: string } | null;
}

const tone = (app: ManagedApp): Tone => {
  const st = app.runtime.status;
  if (app.application_type === "url_shortcut") return "accent";
  if (st === "RUNNING") return "ok";
  if (st === "FAILED") return "err";
  if (st === "DEGRADED" || st === "STARTING" || st === "STOPPING" || st === "RESTARTING") return "warn";
  return "off";
};
const needsCare = (app: ManagedApp) => app.runtime.status === "FAILED" || app.runtime.status === "DEGRADED" || app.env_warnings.length > 0 || app.runtime.health?.ok === false;
type Filter = "all" | "run" | "stop" | "care";

const Avatar = ({ app, lg }: { app: ManagedApp; lg?: boolean }) => (
  <span className="lb-mark" data-size={lg ? "lg" : undefined}>{app.icon_path ? <img src={app.icon_path} alt="" /> : app.name[0]}</span>
);

export default function AppsDesk(p: AppsDeskProps) {
  const { apps, selectedId, onSelect } = p;
  const can = useAuth((s) => s.can);
  const [filter, setFilter] = useState<Filter>("all");
  const [q, setQ] = useState("");
  const selected = apps.find((a) => a.id === selectedId) ?? null;
  useEscape(selected != null, () => onSelect(null));
  const counts = useMemo(() => ({
    all: apps.length,
    run: apps.filter((a) => a.runtime.status === "RUNNING").length,
    stop: apps.filter((a) => a.application_type !== "url_shortcut" && a.runtime.status !== "RUNNING").length,
    care: apps.filter(needsCare).length,
  }), [apps]);
  const shown = apps.filter((a) => (filter === "all" || (filter === "run" ? a.runtime.status === "RUNNING" : filter === "care" ? needsCare(a) : a.application_type !== "url_shortcut" && a.runtime.status !== "RUNNING"))
    && (!q.trim() || a.name.toLowerCase().includes(q.trim().toLowerCase())));

  if (apps.length === 0) {
    return (
      <EmptyStage testid="apps-empty" mark={<IconGrid />} title="登録されたアプリはありません"
        desc="この PC で動かしているサーバーやスクリプトを登録すると、起動・停止・ログ・使っている資源をここから見られます。"
        actions={can("apps.edit") && <button className="lx-btn" data-primary="" onClick={p.onAdd}><IconPlus />最初のアプリを追加</button>}
        can={["起動・停止・再起動と、PC の起動時の自動起動", "CPU・メモリ・GPU の使い方と、待ち受けているポート", "Web の画面を持つアプリは、この中でそのまま開けます"]}
        ghost={[{ t: "Web サーバー", s: "稼働 3日 4時間 · CPU 2% · RAM 310 MB", tone: "ok" }, { t: "夜間の集計", s: "停止中 · 毎朝 6:00 に起動", tone: "off" }, { t: "画像の変換", s: "稼働 12分 · GPU 41%", tone: "ok" }, { t: "社内の資料", s: "リンク", tone: "accent" }]} />
    );
  }
  const chips: [Filter, string, number][] = [["all", "すべて", counts.all], ["run", "稼働中", counts.run], ["stop", "停止", counts.stop], ...(counts.care ? [["care", "要対応", counts.care] as [Filter, string, number]] : [])];
  return (
    <div className="lx-split flex-1" data-testid="apps-split">
      <div className="lx-split-list" data-testid="apps-list">
        {apps.length > 7 && (
          <div className="lb-list-h"><label className="lb-field"><IconSearch /><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="名前で絞る" aria-label="アプリを名前で絞る" /></label></div>
        )}
        <div className="lb-chips" role="group" aria-label="状態で絞る">
          {chips.map(([id, label, n]) => <button key={id} type="button" className="lb-chip" aria-pressed={filter === id} onClick={() => setFilter(id)}>{label}<small>{n}</small></button>)}
        </div>
        <ul className="grid gap-1">
          {shown.map((app, i) => {
            const st = app.runtime.status; const run = st === "RUNNING";
            return (
              <li key={app.id}>
                <div role="button" tabIndex={0} data-app-card className="lx-row lb-row lx-enter" style={{ "--i": Math.min(i, 8) } as React.CSSProperties}
                  aria-current={app.id === selectedId ? "true" : undefined} aria-label={`${app.name} の詳細`}
                  onClick={() => onSelect(app.id)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(app.id); } }}>
                  <Avatar app={app} />
                  <span className="lb-row-main">
                    <span className="lb-row-t">{app.name}</span>
                    <span className="lb-row-s">
                      {run ? `稼働 ${formatUptime(app.runtime.uptime_seconds)}` : app.application_type === "url_shortcut" ? (app.url ?? "リンク") : app.auto_start ? "自動起動あり" : "手動で起動"}
                      {run && app.runtime.cpu_percent != null && ` · CPU ${app.runtime.cpu_percent.toFixed(0)}%`}
                      {run && app.runtime.memory_bytes != null && ` · RAM ${formatBytes(app.runtime.memory_bytes)}`}
                    </span>
                  </span>
                  {needsCare(app) && <span className="lx-tag" data-tone={st === "FAILED" ? "err" : "warn"}>要対応</span>}
                  <span className="flex flex-none items-center gap-2"><Lamp tone={tone(app)} /><StatusBadgeText app={app} /></span>
                </div>
              </li>
            );
          })}
          {shown.length === 0 && <li className="px-3 py-6 text-sm text-zinc-500">当てはまるアプリはありません。</li>}
        </ul>
      </div>
      <div className="lx-split-detail" data-testid="apps-detail">
        {selected ? <AppPane key={selected.id} app={selected} {...p} /> : <AppsOverview {...p} counts={counts} />}
      </div>
    </div>
  );
}

/** 一覧の右端の状態の言葉（灯の隣。色だけで伝えない）。 */
const STATUS_WORD: Record<string, string> = { RUNNING: "稼働中", STOPPED: "停止", FAILED: "失敗", DEGRADED: "不調", STARTING: "起動中", STOPPING: "停止中", RESTARTING: "再起動中", UNKNOWN: "不明" };
const StatusBadgeText = ({ app }: { app: ManagedApp }) => (
  <span className="w-[4.2em] text-[11.5px] text-zinc-500">{app.application_type === "url_shortcut" ? "リンク" : STATUS_WORD[app.runtime.status] ?? app.runtime.status}</span>
);

function AppsOverview({ apps, counts, onSelect, onAdd, hasWeb, onWeb }: AppsDeskProps & { counts: Record<Filter, number> }) {
  const can = useAuth((s) => s.can);
  const running = apps.filter((a) => a.runtime.status === "RUNNING");
  const byMem = [...running].filter((a) => a.runtime.memory_bytes != null).sort((a, b) => (b.runtime.memory_bytes ?? 0) - (a.runtime.memory_bytes ?? 0)).slice(0, 6);
  const maxMem = Math.max(1, ...byMem.map((a) => a.runtime.memory_bytes ?? 0));
  const byCpu = [...running].filter((a) => a.runtime.cpu_percent != null).sort((a, b) => (b.runtime.cpu_percent ?? 0) - (a.runtime.cpu_percent ?? 0)).slice(0, 6);
  const care = apps.filter(needsCare);
  const web = apps.filter(hasWeb);
  const pick = (app: ManagedApp) => <button type="button" className="hover:text-accent-700 dark:hover:text-accent-300" onClick={() => onSelect(app.id)}>{app.name}</button>;
  return (
    <div className="lb-pane lb-wide lx-enter" data-testid="apps-overview">
      <div className="lb-head">
        <div className="lx-stat" data-size="lg">
          <span className="k">アプリの今</span>
          <span className="v">{counts.run}<small>/ {counts.all} 件が稼働中</small></span>
        </div>
      </div>
      <p className="max-w-[44em] text-[13.5px] leading-7 text-zinc-600 dark:text-zinc-400">左の一覧から選ぶと、ここにそのアプリの今（数字・設定・ログの末尾）が並びます。</p>
      {care.length > 0 && (
        <section className="lx-section" aria-label="要対応" data-testid="apps-care">
          <SectionH>要対応</SectionH>
          <ul className="grid gap-2">
            {care.map((a) => (
              <li key={a.id}>
                <button type="button" className="lb-note flex w-full items-center gap-3 text-left" data-tone={a.runtime.status === "FAILED" ? "err" : undefined} onClick={() => onSelect(a.id)}>
                  <b className="font-semibold">{a.name}</b>
                  <span className="min-w-0 flex-1 truncate">{a.runtime.status === "FAILED" ? "起動に失敗しています" : a.runtime.health?.ok === false ? `確認が異常: ${a.runtime.health.message}` : a.env_warnings[0] ?? "不調です"}</span>
                  <IconChevronRight />
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className="lb-cols" data-even="">
        <section className="lx-section" aria-label="メモリの使い方">
          <SectionH more={<Link className="lx-more" to="/system">System<IconChevronRight /></Link>}>メモリ</SectionH>
          {byMem.length ? byMem.map((a) => <Meter key={a.id} name={pick(a)} p={(a.runtime.memory_bytes ?? 0) / maxMem} value={formatBytes(a.runtime.memory_bytes)} />)
            : <p className="text-[12.5px] leading-6 text-zinc-500">動いているアプリがあると、使っているメモリの多い順に並びます。</p>}
        </section>
        <section className="lx-section" aria-label="CPU の使い方">
          <SectionH>CPU</SectionH>
          {byCpu.length ? byCpu.map((a) => <Meter key={a.id} name={pick(a)} p={(a.runtime.cpu_percent ?? 0) / 100} value={`${(a.runtime.cpu_percent ?? 0).toFixed(0)}%`} />)
            : <p className="text-[12.5px] leading-6 text-zinc-500">動いているアプリがあると、CPU を使っている順に並びます。</p>}
        </section>
        <section className="lx-section" aria-label="Web の画面">
          <SectionH>Web の画面</SectionH>
          {web.length ? (
            <div className="lb-next">
              {web.map((a) => (
                <button key={a.id} type="button" onClick={() => onWeb(a)} aria-label={`${a.name} を Web で開く`}>
                  <span className="lb-next-i">↗</span>
                  <span className="min-w-0"><span className="lb-next-t">{a.name}</span><span className="lb-next-d num">ポート {a.web_port ?? (a.runtime.listening_ports ?? []).join(", ")}</span></span>
                  <IconChevronRight className="lb-next-go" />
                </button>
              ))}
            </div>
          ) : <p className="text-[12.5px] leading-6 text-zinc-500">ポートを待ち受けているアプリは、ここからこの画面の中で開けます。</p>}
        </section>
        <section className="lx-section" aria-label="次の一手">
          <SectionH>次の一手</SectionH>
          <NextList label="次の一手" items={[
            ...(can("apps.edit") ? [{ icon: <IconPlus />, title: "アプリを追加", desc: "サーバー・スクリプト・リンクを登録", onClick: onAdd }] : []),
            { icon: <IconLogs />, title: "ログを見る", desc: "流れるログを、アプリを並べて追う", to: "/logs" },
            { icon: <IconChart />, title: "機械の今を見る", desc: "CPU・メモリ・GPU の全体", to: "/system" },
          ]} />
        </section>
      </div>
      <p className="flex items-center gap-2 text-[11.5px] text-zinc-500"><kbd className="lx-kbd">Esc</kbd>詳細を閉じる</p>
    </div>
  );
}

function AppPane({ app, onSelect, onEdit, onDelete, onWeb, hasWeb, primaryAction }: AppsDeskProps & { app: ManagedApp }) {
  const can = useAuth((s) => s.can);
  const action = useAppAction();
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const isUrl = app.application_type === "url_shortcut";
  const run = app.runtime.status === "RUNNING";
  const primary = primaryAction(app);
  const showPrimary = primary != null && can(primary.perm);
  const facts = appFacts(app).filter(([k]) => !["状態", "稼働時間", "CPU", "RAM", "GPU", "VRAM"].includes(k));
  const tail = useQuery({
    queryKey: ["app-log-tail", app.id],
    queryFn: () => api<{ lines: string[] }>(`/apps/${app.id}/logs?lines=60`),
    enabled: !isUrl && can("logs.view"), refetchInterval: run ? 5000 : false, retry: false,
  });
  const healthCheck = async () => {
    try {
      const result = await api<{ ok: boolean; message: string }>(`/apps/${app.id}/health-check`, { method: "POST" });
      show(result.ok ? `ヘルスチェック正常: ${result.message}` : `ヘルスチェック異常: ${result.message}`, result.ok ? "success" : "error");
      qc.invalidateQueries({ queryKey: ["apps"] });
    } catch (e) { show(e instanceof Error ? e.message : "ヘルスチェックに失敗しました", "error"); }
  };
  const stat = (k: string, v: React.ReactNode, s?: string) => <div className="lx-stat"><span className="k">{k}</span><span className="v">{v}</span>{s && <span className="s">{s}</span>}</div>;
  const none = <span className="text-zinc-500">—</span>;
  return (
    <article className="lb-pane lb-wide lx-enter" aria-label={`${app.name} の詳細`} data-testid="app-pane">
      <header className="lb-head">
        <Avatar app={app} lg />
        <div className="lb-head-main">
          <h2 className="lb-title">{app.name}</h2>
          <p className="lb-sub"><StatusBadge status={app.runtime.status} />{run && <span>{formatStartedAt(app.runtime.started_at)}</span>}{app.description && <span className="truncate">{app.description}</span>}</p>
        </div>
        <div className="lb-acts">
          {isUrl && app.url && <a className="lx-btn" data-primary="" href={app.url} target="_blank" rel="noopener noreferrer" aria-label={`${app.name} を開く`}>開く ↗</a>}
          {hasWeb(app) && <button className="lx-btn" onClick={() => onWeb(app)} aria-label={`${app.name} を Web で開く`}>Web ↗</button>}
          {primary && showPrimary && (
            <button className="lx-btn" data-primary={primary.action === "stop" ? undefined : ""} onClick={() => action.mutate({ id: app.id, action: primary.action })} aria-label={`${app.name} を${primary.label}`}>{primary.icon}{primary.label}</button>
          )}
          <DropdownMenu ariaLabel={`${app.name} のメニュー`} trigger={<IconDots />} items={[
            ...(!isUrl && can("apps.start") && canRunSystemdAction(app, "restart") ? [{ label: "再起動", onSelect: () => action.mutate({ id: app.id, action: "restart" }) }] : []),
            ...(!isUrl && app.health_check.type !== "none" ? [{ label: "ヘルスチェック", onSelect: () => void healthCheck() }] : []),
            ...(can("apps.edit") ? [{ label: "設定を編集", onSelect: () => onEdit(app) }] : []),
            ...(can("apps.stop") && run && canRunSystemdAction(app, "kill") ? [{ label: "強制停止", danger: true, onSelect: () => action.mutate({ id: app.id, action: "kill" }) }] : []),
            ...(can("apps.delete") ? [{ label: "削除", danger: true, onSelect: () => onDelete(app) }] : []),
            { label: "詳細を閉じる", onSelect: () => onSelect(null) },
          ]} />
        </div>
      </header>
      {app.env_warnings.length > 0 && <div className="lb-note">{app.env_warnings.map((w) => <p key={w}>{w}</p>)}</div>}
      {app.runtime.health && !app.runtime.health.ok && <div className="lb-note" data-tone="err">確認が異常です: {app.runtime.health.message}</div>}
      {!isUrl && (
        <div className="lb-stats">
          {stat("稼働時間", run ? formatUptime(app.runtime.uptime_seconds) : none)}
          {stat("CPU", app.runtime.cpu_percent != null ? <>{app.runtime.cpu_percent.toFixed(1)}<small>%</small></> : none)}
          {stat("RAM", app.runtime.memory_bytes != null ? formatBytes(app.runtime.memory_bytes) : none)}
          {stat("GPU", app.runtime.gpu_percent != null ? <>{app.runtime.gpu_percent.toFixed(1)}<small>%</small></> : none)}
          {stat("VRAM", app.runtime.vram_bytes != null ? formatBytes(app.runtime.vram_bytes) : none)}
          {stat("再起動", <>{app.runtime.restart_count}<small>回</small></>)}
        </div>
      )}
      <div className="lb-cols">
        <section className="lx-section" aria-label="設定">
          <SectionH more={can("apps.edit") && <button type="button" className="lx-more" onClick={() => onEdit(app)}>編集<IconChevronRight /></button>}>設定</SectionH>
          <dl className="lx-dl">{facts.map(([k, v]) => <div key={k} className="contents"><dt>{k}</dt><dd className="num">{v}</dd></div>)}</dl>
        </section>
        {!isUrl && (
          <section className="lx-section" aria-label="ログの末尾">
            <SectionH more={<Link className="lx-more" to={`/logs?app=${app.id}`}>ログを開く<IconChevronRight /></Link>}>ログの末尾</SectionH>
            {!can("logs.view") ? <p className="text-[12.5px] text-zinc-500">ログを見る権限がありません。</p>
              : tail.data?.lines.length ? <LogTail lines={tail.data.lines} />
              : <p className="text-[12.5px] leading-6 text-zinc-500">{tail.isLoading ? "読み込み中…" : "まだログがありません。起動すると、ここに末尾の 60 行が流れます。"}</p>}
          </section>
        )}
      </div>
    </article>
  );
}

function LogTail({ lines }: { lines: string[] }) {
  return (
    <pre className="lb-term" role="log" aria-label="ログの末尾" tabIndex={0} ref={(el) => { if (el) el.scrollTop = el.scrollHeight; }}>
      {lines.map((l, i) => <span key={i} className={/\b(ERROR|CRITICAL|FATAL|Traceback)\b/.test(l) ? "e" : /\b(WARN|WARNING)\b/.test(l) ? "w" : undefined}>{l}{"\n"}</span>)}
    </pre>
  );
}
