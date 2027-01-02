/** 1 台だけで使う人の盤: 余った高さに、その機械の線（GPU・メモリ・通信）を大きく出す。
 *  値はメトリクスの WebSocket が手元にためている点。開く前の分は、流れの区画（FlowCard）と同じ履歴の 1 回の読み込みで埋める。 */
import { niceMax } from "../../../components/lux/Gauge";
import { formatBps } from "../../../lib/format";
import { useFlowSeries } from "../FlowCard";
import { Spark } from "../Spark";

export function BigTraces() {
  const s = useFlowSeries();
  const { m, key, xs, shift } = s;
  if (!m) return null;
  const hasGpu = m.gpu?.utilization_percent != null;
  return (
    <div className="hb-traces" data-testid="home-traces">
      {hasGpu && <div className="hb-trace"><p><span>GPU</span><b className="num">{Math.round(m.gpu!.utilization_percent!)}<small>%</small></b>{m.gpu?.temperature_c != null && <span className="num">{Math.round(m.gpu.temperature_c)}°C</span>}</p>
        <Spark still values={s.gpu} xs={xs} shift={shift} tone="gpu" flowKey={key} label="GPU 使用率の推移" /></div>}
      <div className="hb-trace"><p><span>メモリ</span><b className="num">{Math.round(m.memory.percent)}<small>%</small></b><span className="num">{Math.round(m.memory.used / 1024 ** 3)}/{Math.round(m.memory.total / 1024 ** 3)} GB</span></p>
        <Spark still values={s.mem} xs={xs} shift={shift} tone="ram" flowKey={key} label="メモリ使用率の推移" /></div>
      <div className="hb-trace"><p><span>通信</span><b className="num">↓ {formatBps(m.io.net_rx_bps)}</b><span className="num">↑ {formatBps(m.io.net_tx_bps)}</span></p>
        <Spark still values={s.net} xs={xs} shift={shift} tone="net" flowKey={key} label="通信の速さの推移" max={niceMax(s.net, 100_000)} /></div>
    </div>
  );
}
