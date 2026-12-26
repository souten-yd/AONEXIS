/** ⑧ 流れ（広い PC の盤だけ）: GPU・電力・通信・ディスクのここ数分の線と、CPU のコアごとの今。
 *  値はメトリクスの WebSocket が手元にためている点（useMetrics の history）だけ。新しい取得は無い。
 *  1700px 未満・背の低い窓では描かない（部品ごと出さない）。 */
import { useMemo } from "react";
import type { CSSProperties } from "react";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { formatBps } from "../../lib/format";
import { useMetrics } from "../../stores";
import { HomeCard } from "./parts";
import { Spark } from "./Spark";

export const FLOW_QUERY = "(min-width: 1700px) and (min-height: 980px)";

/** 線の上端: 見えている点の最大を、きりのよい値へ切り上げる（線が天井に張り付かない・小さな揺れで跳ねない） */
export function niceMax(values: number[], floor: number): number {
  const top = Math.max(floor, ...values);
  const unit = 10 ** Math.floor(Math.log10(top));
  return Math.ceil(top / unit) * unit;
}

export function FlowCard() {
  const on = useMediaQuery(FLOW_QUERY);
  return on ? <Flow /> : null;
}

function Flow() {
  const history = useMetrics((s) => s.history);
  const m = history[history.length - 1];
  const key = m?.timestamp ?? "";
  const s = useMemo(() => ({
    gpu: history.map((h) => h.gpu?.utilization_percent ?? 0),
    pow: history.map((h) => (h.power?.available && h.power.output_power_w != null ? h.power.output_power_w : h.power?.total_watts_estimated) ?? 0),
    net: history.map((h) => h.io.net_rx_bps + h.io.net_tx_bps),
    disk: history.map((h) => h.io.disk_read_bps + h.io.disk_write_bps),
  }), [history]);
  const watts = s.pow[s.pow.length - 1];
  const cores = m?.cpu.per_cpu ?? [];
  return (
    <HomeCard title="流れ" titleId="h-flow" index={4} className="hm-flow" testId="home-flow">
      <div className="hm-traces">
        <Trace k="GPU" v={m?.gpu?.utilization_percent != null ? `${Math.round(m.gpu.utilization_percent)}` : "—"} u="%" sub={m?.gpu?.temperature_c != null ? `${Math.round(m.gpu.temperature_c)}°C` : ""}>
          <Spark values={s.gpu} tone="gpu" flowKey={key} label="GPU 使用率の推移" />
        </Trace>
        <Trace k="電力" v={watts ? `${Math.round(watts)}` : "—"} u="W" sub={m?.gpu?.power_watts != null ? `GPU ${Math.round(m.gpu.power_watts)} W` : ""}>
          <Spark values={s.pow} tone="pow" flowKey={key} label="消費電力の推移" max={niceMax(s.pow, 100)} />
        </Trace>
        <Trace k="通信" v={m ? `↓ ${formatBps(m.io.net_rx_bps)}` : "—"} sub={m ? `↑ ${formatBps(m.io.net_tx_bps)}` : ""}>
          <Spark values={s.net} tone="net" flowKey={key} label="通信の速さの推移" max={niceMax(s.net, 100_000)} />
        </Trace>
        <Trace k="ディスク" v={m ? `読 ${formatBps(m.io.disk_read_bps)}` : "—"} sub={m ? `書 ${formatBps(m.io.disk_write_bps)}` : ""}>
          <Spark values={s.disk} tone="disk" flowKey={key} label="ディスクの読み書きの推移" max={niceMax(s.disk, 1_000_000)} />
        </Trace>
      </div>
      {cores.length > 0 && (
        <div className="hm-cores" role="img" aria-label={`CPU のコアごとの使用率（${cores.length} 本）。いちばん高いコアは ${Math.round(Math.max(...cores))}%`} data-testid="home-cores">
          <span className="k">コア <b className="num">{cores.length}</b></span>
          <div className="hm-cores-g">{cores.map((c, i) => <i key={i} className={c >= 90 ? "hot" : ""} style={{ "--p": (Math.max(3, Math.min(100, c)) / 100).toFixed(3) } as CSSProperties} />)}</div>
        </div>
      )}
    </HomeCard>
  );
}

function Trace({ k, v, u, sub, children }: { k: string; v: string; u?: string; sub: string; children: React.ReactNode }) {
  return (
    <div className="hm-trace">
      <p className="hm-trace-h"><span className="k">{k}</span><b className="num">{v}{u && <small>{u}</small>}</b><span className="num s">{sub}</span></p>
      {children}
    </div>
  );
}
