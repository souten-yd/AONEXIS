/** 1 台だけで使う人の盤: 余った高さに、その機械の線（GPU・メモリ・通信）を大きく出す。
 *  値はメトリクスの WebSocket が手元にためている点だけ（新しい取得は無い）。 */
import { useMemo } from "react";
import { niceMax } from "../../../components/lux/Gauge";
import { formatBps } from "../../../lib/format";
import { METRICS_GAP_MS, useMetrics } from "../../../stores";
import { Spark } from "../Spark";

const SPAN_MS = 119 * 2000;

export function BigTraces() {
  const history = useMetrics((s) => s.history);
  const m = history[history.length - 1];
  const s = useMemo(() => {
    const pts = history.map((h) => ({ t: Date.parse(h.timestamp), gpu: h.gpu?.utilization_percent ?? null, mem: h.memory.percent, net: h.io.net_rx_bps + h.io.net_tx_bps }));
    const now = pts[pts.length - 1]?.t ?? 0;
    const step = pts.length > 1 ? now - pts[pts.length - 2].t : 0;
    return { xs: pts.map((p) => 100 - ((now - p.t) / SPAN_MS) * 100), shift: step > METRICS_GAP_MS ? 0 : (step / SPAN_MS) * 100, gpu: pts.map((p) => p.gpu), mem: pts.map((p) => p.mem), net: pts.map((p) => p.net) };
  }, [history]);
  if (!m) return null;
  const key = m.timestamp;
  const hasGpu = m.gpu?.utilization_percent != null;
  return (
    <div className="hb-traces" data-testid="home-traces">
      {hasGpu && <div className="hb-trace"><p><span>GPU</span><b className="num">{Math.round(m.gpu!.utilization_percent!)}<small>%</small></b>{m.gpu?.temperature_c != null && <span className="num">{Math.round(m.gpu.temperature_c)}°C</span>}</p>
        <Spark values={s.gpu} xs={s.xs} shift={s.shift} tone="gpu" flowKey={key} label="GPU 使用率の推移" /></div>}
      <div className="hb-trace"><p><span>メモリ</span><b className="num">{Math.round(m.memory.percent)}<small>%</small></b><span className="num">{Math.round(m.memory.used / 1024 ** 3)}/{Math.round(m.memory.total / 1024 ** 3)} GB</span></p>
        <Spark values={s.mem} xs={s.xs} shift={s.shift} tone="ram" flowKey={key} label="メモリ使用率の推移" /></div>
      <div className="hb-trace"><p><span>通信</span><b className="num">↓ {formatBps(m.io.net_rx_bps)}</b><span className="num">↑ {formatBps(m.io.net_tx_bps)}</span></p>
        <Spark values={s.net} xs={s.xs} shift={s.shift} tone="net" flowKey={key} label="通信の速さの推移" max={niceMax(s.net, 100_000)} /></div>
    </div>
  );
}
