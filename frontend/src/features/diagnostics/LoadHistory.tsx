/** 診断の「負荷の記録」: CPU・PSI（詰まり）・メモリ・ディスク・GPU の推移と、組ごとの内訳、出来事の縦線。
 * 記録はサーバーが 1 分ごとに SQLite へ残している（backend/app/diagnostics/load.py）。外部のグラフ部品は使わず
 * SVG で描く（ファン制御のグラフと同じ作り）。普段は要約と CPU・詰まりだけ、残りはエキスパートで開く。 */
import { Fragment, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { SegmentedTabs, Skeleton } from "../../components/ui";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";

type Pair = [number, number];
interface Point { ts: number; v: Record<string, Pair> }
interface LoadEvent { ts: number; kind: string; label: string; detail: Record<string, unknown> }
interface Series { bucket: number; since: number; until: number; points: Point[]; events: LoadEvent[] }
interface Metric { avg: number; p95: number; max: number }
interface Summary {
  hours: number; minutes: number; metrics: Record<string, Metric>;
  busy_hours: { ts: number; psi_avg: number; psi_max: number }[];
  groups: { group: string; cpu_avg: number; cpu_max: number; rss_gb_avg: number | null; wr_bps_avg: number | null }[];
  top_services: { service: string; cpu_avg: number }[]; db_mb: number;
}

const RANGES = [["1", "1時間"], ["24", "24時間"], ["168", "7日"], ["720", "30日"]] as const;
const GROUP_LABEL: Record<string, string> = { controldeck: "AONEXIS 本体", llm: "LLM ランタイム", opencode: "OpenCode", noesis: "Noesis", newshub: "Noesis（改名前の記録）", browser: "ブラウザ", addon: "Add-on", other: "その他" };
const EVENT_LABEL: Record<string, string> = { restart: "本体の起動", model_start: "モデル起動", model_stop: "モデル停止", job: "Job" };
// 色は種類に付ける（並びでは変えない）。ライト/ダークの両方で読める組
const COLORS = ["stroke-[#2a78d6] dark:stroke-[#3987e5]", "stroke-[#eb6834] dark:stroke-[#d95926]", "stroke-[#1baf7a] dark:stroke-[#199e70]", "stroke-[#9a5fd1] dark:stroke-[#b07be0]"];
const SWATCH = ["bg-[#2a78d6] dark:bg-[#3987e5]", "bg-[#eb6834] dark:bg-[#d95926]", "bg-[#1baf7a] dark:bg-[#199e70]", "bg-[#9a5fd1] dark:bg-[#b07be0]"];
const EVENT_STROKE: Record<string, string> = { restart: "stroke-red-500", model_start: "stroke-emerald-500", model_stop: "stroke-amber-500", job: "stroke-sky-500" };

const num = (v: number | undefined, digits = 1) => (v === undefined ? "-" : v.toFixed(digits));
const bytes = (v: number) => (v >= 2 ** 30 ? `${(v / 2 ** 30).toFixed(1)} GiB/s` : v >= 2 ** 20 ? `${(v / 2 ** 20).toFixed(1)} MiB/s` : `${(v / 1024).toFixed(0)} KiB/s`);

export interface Line { key: string; label: string; scale?: number }

function clock(ts: number, hours: number) {
  const d = new Date(ts * 1000);
  return hours >= 24 ? d.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })
    : d.toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });
}

const W = 320;
const H = 96;
const L = 30;
const R = 314;

/** 折れ線 1 枚。lines は最大 4 本、max を渡すと縦軸の上限を固定する（%）。出来事は縦線で重ねる。 */
export function LoadChart({ title, unit, points, events, lines, hours, since, until, max }: {
  title: string; unit: string; points: Point[]; events: LoadEvent[]; lines: Line[]; hours: number; since: number; until: number; max?: number;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const data = useMemo(() => lines.map((line) => points.map((p) => {
    const pair = p.v[line.key];
    return pair ? { t: p.ts, avg: pair[0] * (line.scale ?? 1), peak: pair[1] * (line.scale ?? 1) } : null;
  })), [points, lines]);
  const top = max ?? Math.max(1, ...data.flat().map((d) => d?.peak ?? 0));
  const ceil = max ?? (() => { const mag = 10 ** Math.floor(Math.log10(top)); return Math.ceil(top / mag * 2) / 2 * mag; })();
  const span = until - since || 1;
  const x = (t: number) => L + (R - L) * ((t - since) / span);
  const y = (v: number) => H - 14 - (H - 22) * Math.min(1, v / (ceil || 1));
  const hasData = data.some((row) => row.some(Boolean));
  const hoverPoint = hover === null ? null : points.reduce((best, p) => (Math.abs(p.ts - hover) < Math.abs(best.ts - hover) ? p : best), points[0]);
  return (
    <figure className="min-w-0">
      <figcaption className="mb-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs">
        <span className="font-medium">{title}</span>
        {lines.map((line, i) => (
          <span key={line.key} className="flex items-center gap-1 text-zinc-500">
            <span className={`inline-block h-2 w-2 rounded-sm ${SWATCH[i]}`} />{line.label}
            {hoverPoint?.v[line.key] && <span className="tabular-nums text-zinc-900 dark:text-zinc-100">{num(hoverPoint.v[line.key][0] * (line.scale ?? 1), ceil < 10 ? 2 : 1)}{unit}</span>}
          </span>
        ))}
        {hoverPoint && <span className="ml-auto tabular-nums text-zinc-500">{clock(hoverPoint.ts, hours)}</span>}
      </figcaption>
      {!hasData ? <p className="rounded-lg bg-zinc-50 p-3 text-xs text-zinc-500 dark:bg-zinc-800/50">この期間の記録はありません（取れない環境の項目です）</p> : (
        <svg viewBox={`0 0 ${W} ${H}`} className="block w-full touch-pan-y select-none" role="img" aria-label={`${title}の推移`}
          onPointerMove={(e) => { const r = e.currentTarget.getBoundingClientRect(); setHover(since + span * Math.min(1, Math.max(0, ((e.clientX - r.left) / r.width * W - L) / (R - L)))); }}
          onPointerLeave={() => setHover(null)}>
          {[0, 0.5, 1].map((f) => (
            <g key={f}>
              <line x1={L} x2={R} y1={y(ceil * f)} y2={y(ceil * f)} className="stroke-zinc-200 dark:stroke-zinc-800" strokeWidth="0.5" />
              <text x={L - 3} y={y(ceil * f) + 3} textAnchor="end" className="fill-zinc-500" fontSize="8">{ceil * f >= 100 ? Math.round(ceil * f) : +(ceil * f).toFixed(1)}</text>
            </g>
          ))}
          {events.filter((e) => e.ts >= since && e.ts <= until).map((e, i) => (
            <line key={i} x1={x(e.ts)} x2={x(e.ts)} y1={4} y2={H - 14} className={EVENT_STROKE[e.kind] ?? "stroke-zinc-400"} strokeWidth="0.8" strokeDasharray="2 2">
              <title>{`${EVENT_LABEL[e.kind] ?? e.kind}: ${e.label}（${clock(e.ts, hours)}）`}</title>
            </line>
          ))}
          {data.map((row, i) => {
            // 記録が途切れた所（再起動など）で線を切る
            const gap = (points[1] ? points[1].ts - points[0].ts : 60) * 3;
            const segs: string[][] = [[]];
            row.forEach((d, j) => {
              const prev = row[j - 1];
              if (!d || (prev && d.t - prev.t > gap)) { if (segs[segs.length - 1].length) segs.push([]); }
              if (d) segs[segs.length - 1].push(`${x(d.t).toFixed(1)},${y(d.avg).toFixed(1)}`);
            });
            return segs.filter((s) => s.length).map((s, k) => (
              <polyline key={`${i}-${k}`} points={s.join(" ")} fill="none" strokeWidth="1.4" strokeLinejoin="round" className={COLORS[i]} />
            ));
          })}
          {hoverPoint && <line x1={x(hoverPoint.ts)} x2={x(hoverPoint.ts)} y1={4} y2={H - 14} className="stroke-zinc-400" strokeWidth="0.6" />}
          <text x={L} y={H} fontSize="8" className="fill-zinc-500">{clock(since, hours)}</text>
          <text x={R} y={H} fontSize="8" textAnchor="end" className="fill-zinc-500">{clock(until, hours)}</text>
        </svg>
      )}
    </figure>
  );
}

function Stat({ label, value, sub, warn }: { label: string; value: string; sub?: string; warn?: boolean }) {
  return (
    <div className="min-w-0 rounded-xl bg-zinc-50 px-3 py-2 dark:bg-zinc-800/50">
      <p className="truncate text-[11px] text-zinc-500">{label}</p>
      <p className={`text-base font-semibold tabular-nums ${warn ? "text-amber-600 dark:text-amber-400" : ""}`}>{value}</p>
      {sub && <p className="truncate text-[11px] tabular-nums text-zinc-500">{sub}</p>}
    </div>
  );
}

export function LoadHistory() {
  const expert = useExpert();
  const [hours, setHours] = useState<"1" | "24" | "168" | "720">("24");
  const h = Number(hours);
  const { data, error, isFetching } = useQuery({
    queryKey: ["diagnostics-load", hours],
    queryFn: () => api<Series>(`/diagnostics/load?hours=${hours}`),
    staleTime: 60_000, refetchOnWindowFocus: false,
  });
  const { data: sum } = useQuery({
    queryKey: ["diagnostics-load-summary", hours],
    queryFn: () => api<Summary>(`/diagnostics/load/summary?hours=${hours}`),
    staleTime: 60_000, refetchOnWindowFocus: false,
  });
  const m = sum?.metrics ?? {};
  const disks = useMemo(() => Array.from(new Set(Object.keys(m).filter((k) => /^disk\.(nvme|sd|vd|mmcblk)/.test(k)).map((k) => k.split(".")[1]))), [m]);
  const mounts = Object.keys(m).filter((k) => k.startsWith("disk.mount.") && k.endsWith(".free_gb")).map((k) => k.slice(11, -8));
  const exportUrl = (format: "csv" | "json", step: "minute" | "hour") => `/api/v1/diagnostics/load/export?hours=${hours}&format=${format}&step=${step}`;
  const chart = (props: Omit<Parameters<typeof LoadChart>[0], "points" | "events" | "hours" | "since" | "until">) =>
    data && <LoadChart {...props} points={data.points} events={data.events} hours={h} since={data.since} until={data.until} />;

  return (
    <section data-testid="load-history" className="min-w-0 overflow-hidden rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 lg:col-span-2">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold">負荷の記録</h2>
        <span className="text-[11px] text-zinc-500">1 分ごとに残しています{isFetching ? "（更新中…）" : ""}</span>
        <SegmentedTabs className="ml-auto" value={hours} onChange={(v) => setHours(v as typeof hours)} tabs={RANGES} ariaLabel="期間" />
      </div>
      {error && !data ? <p role="alert" className="text-xs text-red-600 dark:text-red-400">読み込めませんでした: {error instanceof Error ? error.message : String(error)}</p>
        : !data ? <Skeleton className="h-40" /> : data.points.length === 0 ? (
          <p className="text-xs text-zinc-500">まだ記録がありません（本体の起動から 1 分後に始まります）。</p>
        ) : (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Stat label="CPU（平均 / 最大）" value={`${num(m["cpu.percent"]?.avg, 0)}%`} sub={`最大 ${num(m["cpu.percent"]?.max, 0)}%`} />
              <Stat label="詰まり PSI（最大）" value={`${num(Math.max(m["psi.cpu_some"]?.max ?? 0, m["psi.io_some"]?.max ?? 0, m["psi.mem_some"]?.max ?? 0), 0)}%`}
                sub={m["psi.mem_full"] ? `メモリ full 最大 ${num(m["psi.mem_full"].max, 0)}%` : "取れない環境です"}
                warn={(m["psi.mem_full"]?.max ?? 0) >= 10 || (m["psi.io_some"]?.max ?? 0) >= 40} />
              <Stat label="メモリ（正味）" value={`${num(m["mem.used_pct"]?.avg, 0)}%`} sub={`最大 ${num(m["mem.used_pct"]?.max, 0)}% · swap ${num(m["mem.swap_used_gb"]?.max, 1)} GiB`} />
              <Stat label="GPU" value={m["gpu.util"] ? `${num(m["gpu.util"].avg, 0)}%` : "-"} sub={m["gpu.vram_pct"] ? `VRAM 最大 ${num(m["gpu.vram_pct"].max, 0)}%` : "取れない環境です"} />
            </div>
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {chart({ title: "CPU 使用率", unit: "%", max: 100, lines: [{ key: "cpu.percent", label: "全体" }, { key: "cpu.core_max", label: "コア最大" }, { key: "cpu.iowait", label: "iowait" }] })}
              {chart({ title: "詰まり（PSI avg10）", unit: "%", lines: [{ key: "psi.cpu_some", label: "CPU" }, { key: "psi.io_some", label: "I/O" }, { key: "psi.mem_some", label: "メモリ" }, { key: "psi.mem_full", label: "メモリ full" }] })}
              {expert && <>
                {chart({ title: "メモリ", unit: " GiB", lines: [{ key: "mem.used_gb", label: "正味の使用" }, { key: "mem.available_gb", label: "available" }, { key: "mem.swap_used_gb", label: "swap" }] })}
                {chart({ title: "swap の入れ替わり", unit: " MiB/s", lines: [{ key: "mem.swap_in_bps", label: "swap in", scale: 1 / 2 ** 20 }, { key: "mem.swap_out_bps", label: "swap out", scale: 1 / 2 ** 20 }] })}
                {chart({ title: "major page fault（ディスクからの読み戻し）", unit: " /s", lines: [{ key: "mem.major_faults_ps", label: "回/秒" }] })}
                {disks.map((d) => (
                  <Fragment key={d}>
                    {chart({ title: `ディスク ${d} の速さ`, unit: " MiB/s", lines: [{ key: `disk.${d}.rd_bps`, label: "読み", scale: 1 / 2 ** 20 }, { key: `disk.${d}.wr_bps`, label: "書き", scale: 1 / 2 ** 20 }] })}
                    {chart({ title: `ディスク ${d} の混み具合`, unit: "%", max: 100, lines: [{ key: `disk.${d}.busy_pct`, label: "busy" }] })}
                    {chart({ title: `ディスク ${d} の平均待ち時間`, unit: " ms", lines: [{ key: `disk.${d}.await_ms`, label: "待ち" }] })}
                  </Fragment>
                ))}
                {chart({ title: "GPU", unit: "", max: 100, lines: [{ key: "gpu.util", label: "使用率 %" }, { key: "gpu.vram_pct", label: "VRAM %" }, { key: "gpu.temp_c", label: "温度 °C" }] })}
                {chart({ title: "GPU の電力・クロック", unit: "", lines: [{ key: "gpu.power_w", label: "電力 W" }, { key: "gpu.clock_mhz", label: "クロック MHz" }] })}
                {chart({ title: "event loop の遅れ", unit: " ms", lines: [{ key: "app.loop_lag_ms", label: "遅れ" }] })}
                {chart({ title: "LLM（生成中の速さ）", unit: " tok/s", lines: [{ key: "app.llm_tps", label: "tok/s" }, { key: "app.llm_busy", label: "同時要求" }] })}
              </>}
            </div>
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-500">
              縦線:
              {Object.entries(EVENT_LABEL).map(([k, label]) => <span key={k} className="flex items-center gap-1"><svg width="10" height="10" aria-hidden><line x1="5" x2="5" y1="0" y2="10" strokeWidth="1.5" strokeDasharray="2 2" className={EVENT_STROKE[k]} /></svg>{label}</span>)}
              <span>（{data.events.length} 件）</span>
            </p>
            {sum && sum.busy_hours.length > 0 && (
              <p className="text-xs text-zinc-600 dark:text-zinc-300">
                詰まりの多かった時間帯: {sum.busy_hours.map((b) => `${new Date(b.ts * 1000).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit" })}時（平均 ${b.psi_avg}%）`).join("、")}
              </p>
            )}
            {sum && sum.groups.length > 0 && (
              <div>
                <h3 className="mb-1 text-xs font-medium">負荷の上位（組ごと）</h3>
                <ul className="space-y-0.5 text-xs">
                  {sum.groups.slice(0, expert ? 7 : 3).map((g) => (
                    <li key={g.group} className="flex flex-wrap gap-x-3">
                      <span className="w-32 shrink-0 font-medium">{GROUP_LABEL[g.group] ?? g.group}</span>
                      <span className="tabular-nums">CPU {num(g.cpu_avg, 0)}%（最大 {num(g.cpu_max, 0)}%）</span>
                      <span className="tabular-nums text-zinc-500">RSS {num(g.rss_gb_avg ?? undefined, 1)} GiB · 書き {bytes(g.wr_bps_avg ?? 0)}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {expert && sum && (
              <div className="space-y-3 border-t border-zinc-100 pt-3 text-xs dark:border-zinc-800">
                {sum.top_services.length > 0 && <p>サービス上位（CPU 平均）: {sum.top_services.map((s) => `${s.service} ${s.cpu_avg}%`).join("、")}</p>}
                {mounts.length > 0 && <p>空き: {mounts.map((n) => `/${n === "root" ? "" : n} ${num(m[`disk.mount.${n}.free_gb`]?.avg, 0)} GiB（使用 ${num(m[`disk.mount.${n}.used_pct`]?.avg, 0)}%）`).join("、")}</p>}
                {data.events.length > 0 && (
                  <details><summary className="min-h-11 cursor-pointer py-2">出来事（新しい順 {Math.min(20, data.events.length)} 件）</summary>
                    <ul className="space-y-0.5">
                      {data.events.slice(-20).reverse().map((e, i) => <li key={i} className="break-all"><span className="tabular-nums text-zinc-500">{clock(e.ts, 24)}</span> {EVENT_LABEL[e.kind] ?? e.kind}: {e.label}</li>)}
                    </ul>
                  </details>
                )}
                <p className="text-zinc-500">計測自体: CPU {num(m["self.cpu_pct"]?.avg, 3)}%・書き込み {num(m["self.write_kb"]?.avg, 1)} KB/分・記録の大きさ {sum.db_mb} MB（{sum.minutes} 分ぶん）</p>
                <div className="flex flex-wrap gap-2">
                  {([["csv", "minute", "CSV（1 分）"], ["csv", "hour", "CSV（1 時間）"], ["json", "minute", "JSON（1 分）"]] as const).map(([f, s, label]) => (
                    <a key={label} href={exportUrl(f, s)} download className="flex min-h-11 items-center rounded-xl border border-zinc-300 px-3 text-sm font-medium hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-800">{label}で書き出す</a>
                  ))}
                </div>
              </div>
            )}
            <ExpertHint items={["メモリ・ディスク・GPU のグラフ", "サービスごとの内訳", "出来事の一覧", "CSV / JSON の書き出し"]} />
          </div>
        )}
    </section>
  );
}
