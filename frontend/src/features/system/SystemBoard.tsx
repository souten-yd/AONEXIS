/** System の PC の盤（Lux・docs/design-lux-desktop.md の「盤」）。
 *  主役は「機械の今」の 1 枚（CPU・GPU・メモリ・電力の計器）。下にディスク・ネットワーク・プロセス・自己診断・ホスト。
 *  値は System の画面が前から読んでいる物だけ（新しい取得は無い）。線はメトリクスの WebSocket が手元にためている点から描く。 */
import { useMemo, type CSSProperties, type ReactNode } from "react";
import { Cores, Gauge, niceMax, Trace } from "../../components/lux/Gauge";
import { Skeleton } from "../../components/ui";
import { formatBps, formatBytes, formatUptime } from "../../lib/format";
import { useMetrics } from "../../stores";
import type { HostInfo, MetricsSnapshot } from "../../types";
import { CHECK_LABELS, type DiskInfo, type NetInfo, type ProcInfo, type SelfStatus } from "./types";
import "./system.css";

const GB = 1024 ** 3;
const deg = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(0)}°C`);

export function SystemBoard({ host, m, disks, nets, procs, self, mac }: {
  host: HostInfo | undefined; m: MetricsSnapshot | null; disks: DiskInfo[] | undefined; nets: NetInfo[] | undefined;
  procs: ProcInfo[] | undefined; self: SelfStatus | undefined; mac: boolean;
}) {
  const history = useMetrics((s) => s.history);
  const series = useMemo(() => ({
    cpu: history.map((h) => h.cpu.percent),
    gpu: history.map((h) => h.gpu?.utilization_percent ?? 0),
    ram: history.map((h) => h.memory.percent),
    pow: history.map((h) => (h.power?.available && h.power.output_power_w != null ? h.power.output_power_w : h.power?.total_watts_estimated) ?? 0),
    rx: history.map((h) => h.io.net_rx_bps), tx: history.map((h) => h.io.net_tx_bps),
  }), [history]);
  const p = m?.power;
  const psu = p?.available === true && p.output_power_w != null;
  const watts = p ? (psu ? p.output_power_w : p.total_watts_estimated) : null;
  const vram = m?.gpu?.vram_used_bytes != null && m.gpu.vram_total_bytes ? (m.gpu.vram_used_bytes / m.gpu.vram_total_bytes) * 100 : null;
  const mem = m?.memory;
  const memParts = mem ? [
    { k: "プログラム", v: mem.used_by_programs ?? mem.used - (mem.mapped_files ?? 0), tone: "ram" },
    { k: "モデルなど（映したファイル）", v: mem.mapped_files ?? 0, tone: "metal" },
    { k: "キャッシュ", v: mem.idle_cache ?? 0, tone: "dim" },
  ].filter((x) => x.v > 0) : [];
  const procTop = Math.max(1, ...(procs ?? []).map((x) => x.cpu_percent));
  const netMax = niceMax([...series.rx, ...series.tx], 100_000);
  const bad = self ? Object.values(self.checks).filter((c) => !c.ok).length : 0;

  return (
    <div className="lx-board sy" data-testid="system-board">
      {/* 主役: 機械の今 */}
      <section className="lx-panel sy-hero lx-enter" data-hero aria-label="機械の今">
        <header className="sy-host">
          {host ? <>
            <b data-testid="system-hostname">{host.hostname}</b>
            <span>{host.os}</span><span>{host.kernel}</span>
            <span className="sy-up">稼働 <b className="num">{formatUptime(host.uptime_seconds)}</b></span>
          </> : <Skeleton className="h-5 w-80" />}
        </header>
        <div className="sy-dials">
          <Dial title="CPU" sub={m ? `${m.cpu.cores} コア` : ""}>
            <Gauge value={m?.cpu.percent} label="CPU" />
            <dl className="sy-facts">
              {!(mac && m?.cpu.temperature_c == null) && <Fact k="温度" v={deg(m?.cpu.temperature_c)} />}
              {mac && m?.cpu.fan_rpm != null && <Fact k="ファン" v={`${m.cpu.fan_rpm.toLocaleString()} 回転/分`} />}
              {!(mac && !m?.cpu.freq_mhz) && <Fact k="クロック" v={m?.cpu.freq_mhz ? `${(m.cpu.freq_mhz / 1000).toFixed(2)} GHz` : "—"} />}
              <Fact k="ロード" v={m ? m.cpu.load.map((l) => l.toFixed(1)).join(" / ") : "—"} />
            </dl>
            <Trace values={series.cpu} label="CPU 使用率の推移" />
            {m && <Cores values={m.cpu.per_cpu} label={`コアごとの使用率（${m.cpu.per_cpu.length} 本）`} />}
          </Dial>
          <Dial title="GPU" sub={m?.gpu?.name ?? ""}>
            <Gauge value={m?.gpu?.utilization_percent} label="GPU" inner={vram} />
            <dl className="sy-facts">
              <Fact k="VRAM" v={m?.gpu?.vram_used_bytes != null && m.gpu.vram_total_bytes ? `${(m.gpu.vram_used_bytes / GB).toFixed(1)} / ${(m.gpu.vram_total_bytes / GB).toFixed(0)} GB` : "—"} tone="ram" />
              {!(mac && m?.gpu?.temperature_c == null) && <Fact k="温度" v={`${deg(m?.gpu?.temperature_c)}${m?.gpu?.hotspot_c != null ? `（最高 ${m.gpu.hotspot_c.toFixed(0)}°）` : ""}`} />}
              {!mac && <Fact k="電力" v={m?.gpu?.power_watts != null ? `${m.gpu.power_watts.toFixed(0)} W${m.gpu.power_cap_watts ? ` / ${m.gpu.power_cap_watts.toFixed(0)} W` : ""}` : "—"} />}
            </dl>
            <Trace values={series.gpu} label="GPU 使用率の推移" />
            {mac && m?.gpu?.temperature_c != null && <p className="sy-note">温度は、CPU と GPU それぞれの一番熱い所の値です。</p>}
          </Dial>
          <Dial title="メモリ" sub={mem ? `${(mem.total / GB).toFixed(0)} GB` : ""}>
            <Gauge value={mem?.percent} label="RAM" tone="ram" />
            <dl className="sy-facts">
              <Fact k="使用" v={mem ? `${(mem.used / GB).toFixed(1)} / ${(mem.total / GB).toFixed(0)} GB` : "—"} />
              <Fact k="空き" v={mem ? `${(mem.available / GB).toFixed(1)} GB` : "—"} />
              <Fact k="スワップ" v={mem ? (mem.swap_total ? `${(mem.swap_used / GB).toFixed(1)} / ${(mem.swap_total / GB).toFixed(0)} GB` : "なし") : "—"} />
            </dl>
            <Trace values={series.ram} label="メモリ使用率の推移" tone="ram" />
            {mem && memParts.length > 0 && <>
              <div className="lx-parts" role="img" aria-label={`内訳: ${memParts.map((x) => `${x.k} ${(x.v / GB).toFixed(0)} GB`).join("、")}`}>
                {memParts.map((x) => <i key={x.k} data-tone={x.tone} style={{ "--w": (x.v / mem.total).toFixed(4) } as CSSProperties} />)}
              </div>
              <p className="sy-keys">{memParts.map((x) => <span key={x.k} className="lx-key" data-tone={x.tone}>{x.k} {(x.v / GB).toFixed(0)} GB</span>)}</p>
            </>}
          </Dial>
          {!mac && (
            <Dial title="電力" sub={psu ? "電源の実測" : "推定"}>
              <div className="sy-watts"><b className="num">{watts == null ? "—" : Math.round(watts)}</b><small>W</small></div>
              <dl className="sy-facts">
                <Fact k="今日" v={p?.today_cost_yen == null ? "—" : `約 ${Math.round(p.today_cost_yen).toLocaleString()} 円`} />
                <Fact k="今月" v={p?.month_cost_yen == null ? "—" : `約 ${Math.round(p.month_cost_yen).toLocaleString()} 円`} />
                <Fact k="今月の量" v={p?.month_energy_kwh == null ? "—" : `${p.month_energy_kwh.toFixed(1)} kWh`} />
              </dl>
              <Trace values={series.pow} max={niceMax(series.pow, 100)} label="消費電力の推移" tone="metal" />
              {p && <p className="sy-note num">¥{p.price_per_kwh_yen}/kWh{psu && p.vrm_temperature_c != null ? ` · 電源 ${p.vrm_temperature_c}°` : ""}{psu && p.case_temperature_c != null ? ` · ケース ${p.case_temperature_c}°` : ""}</p>}
            </Dial>
          )}
        </div>
      </section>

      {/* ディスク */}
      <Part title="ディスク" span={7} index={1} extra={!mac && disks?.[0]?.io_wait_percent != null ? `IO 待ち ${disks[0].io_wait_percent.toFixed(1)}%` : undefined}>
        {!disks ? <Skeleton className="h-24" /> : (
          <ul className="sy-disks">
            {disks.map((d) => (
              <li key={d.mountpoint}>
                <div className="sy-disk-h">
                  <b className="font-mono">{d.mountpoint}</b>
                  <span className="sy-dim font-mono">{d.physical_device ?? d.device}</span>
                  <span className="num sy-disk-n"><b>{d.percent.toFixed(0)}</b>%</span>
                </div>
                <div className="lx-bar" data-tone={d.percent >= 90 ? "err" : d.percent >= 80 ? "warn" : undefined}><i style={{ "--p": (d.percent / 100).toFixed(3) } as CSSProperties} /></div>
                <p className="sy-disk-f num">
                  <span>{formatBytes(d.used)} / {formatBytes(d.total)}</span>
                  <span>読 {d.read_bps != null ? formatBps(d.read_bps) : "—"}</span>
                  <span>書 {d.write_bps != null ? formatBps(d.write_bps) : "—"}</span>
                  {!mac && <span title={d.temperature_sensor ?? undefined}>{deg(d.temperature_c)}</span>}
                  <span className="lx-tag" data-tone={d.smart_status === "failed" ? "err" : d.smart_status === "passed" ? "ok" : undefined}>
                    SMART {d.smart_status === "passed" ? "正常" : d.smart_status === "failed" ? "異常" : d.smart_status === "unknown" ? "不明" : "なし"}
                  </span>
                </p>
              </li>
            ))}
          </ul>
        )}
      </Part>

      {/* ネットワーク */}
      <Part title="ネットワーク" span={5} index={2}>
        <div className="sy-net">
          <div className="lx-stat"><span className="k">受信</span><span className="v">↓ {m ? formatBps(m.io.net_rx_bps) : "—"}</span></div>
          <div className="lx-stat"><span className="k">送信</span><span className="v">↑ {m ? formatBps(m.io.net_tx_bps) : "—"}</span></div>
        </div>
        <div className="sy-net-g"><Trace values={series.rx} max={netMax} label="受信の速さの推移" tone="ok" /><Trace values={series.tx} max={netMax} label="送信の速さの推移" tone="metal" /></div>
        {!nets ? <Skeleton className="h-16" /> : (
          <ul className="sy-ifs">
            {nets.map((n) => (
              <li key={n.interface}>
                <span className="lx-key" data-tone={n.is_up ? "ok" : "dim"} aria-label={n.is_up ? "アップ" : "ダウン"} />
                <b className="font-mono">{n.interface}</b>
                <span className="sy-dim font-mono sy-ips">{n.ips.join(", ") || "—"}</span>
                <span className="num sy-dim">↓{formatBytes(n.bytes_recv)} ↑{formatBytes(n.bytes_sent)}</span>
              </li>
            ))}
          </ul>
        )}
      </Part>

      {/* 上位プロセス */}
      <Part title="上位プロセス（CPU）" span={7} index={3}>
        {!procs ? <Skeleton className="h-24" /> : (
          <table className="sy-procs">
            <thead><tr><th>名前</th><th>PID</th><th className="r">RAM</th><th className="r">CPU</th><th aria-hidden /></tr></thead>
            <tbody>
              {procs.map((x) => (
                <tr key={x.pid}>
                  <td className="n">{x.name}</td>
                  <td className="num sy-dim">{x.pid}</td>
                  <td className="num r">{formatBytes(x.memory_bytes)}</td>
                  <td className="num r">{x.cpu_percent.toFixed(0)}%</td>
                  <td className="b"><div className="lx-bar"><i style={{ "--p": (x.cpu_percent / procTop).toFixed(3) } as CSSProperties} /></div></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Part>

      {/* 自己診断とホスト */}
      <Part title="AONEXIS 自己診断" span={5} index={4} extra={self ? (bad ? `${bad} 件に問題` : "すべて正常") : undefined} extraTone={bad ? "err" : "ok"}>
        {!self ? <Skeleton className="h-20" /> : (
          <ul className="sy-checks">
            {!mac && <li><span className="lx-key" data-tone={self.watchdog_enabled ? "ok" : "warn"} /><b>systemd ウォッチドッグ</b><span className="sy-dim">{self.watchdog_enabled ? "有効（ハング時自動再起動）" : "無効（./deck.sh service で有効化）"}</span></li>}
            {Object.entries(self.checks).map(([key, c]) => (
              <li key={key}><span className="lx-key" data-tone={c.ok ? "ok" : "err"} /><b>{CHECK_LABELS[key] ?? key}</b><span className="sy-dim">{c.detail}</span></li>
            ))}
          </ul>
        )}
        {self && <p className="sy-note">自己メンテナンス（ログローテーション / セッション整理 / DB 最適化）: {self.maintenance.last_run_at ? `最終実行 ${new Date(self.maintenance.last_run_at).toLocaleString("ja-JP")}` : "起動 5 分後に初回実行されます"}</p>}
        {host && (
          <dl className="lx-dl sy-hostdl">
            <dt>起動時刻</dt><dd>{new Date(host.boot_time).toLocaleString("ja-JP")}</dd>
            <dt>タイムゾーン</dt><dd>{host.timezone}</dd>
          </dl>
        )}
      </Part>
    </div>
  );
}

function Dial({ title, sub, children }: { title: string; sub: string; children: ReactNode }) {
  return (
    <div className="sy-dial">
      <p className="sy-dial-h"><span className="lx-eyebrow">{title}</span><span className="sy-dim">{sub}</span></p>
      {children}
    </div>
  );
}

function Fact({ k, v, tone }: { k: string; v: string; tone?: string }) {
  return <div><dt className={tone ? "lx-key" : undefined} data-tone={tone}>{k}</dt><dd className="num">{v}</dd></div>;
}

function Part({ title, span, index, extra, extraTone, children }: { title: string; span: 5 | 7; index: number; extra?: string; extraTone?: "ok" | "err"; children: ReactNode }) {
  return (
    <section className={`lx-section lx-span-${span} lx-enter`} style={{ "--i": index } as CSSProperties}>
      <header className="lx-section-h"><h2>{title}</h2>{extra && <span className="lx-section-x">{extraTone ? <span className="lx-tag" data-tone={extraTone}>{extra}</span> : extra}</span>}</header>
      {children}
    </section>
  );
}
