/** ⑧ 流れ（広い PC の盤だけ）: GPU・電力（読めない機械ではメモリ）・通信・ディスクのここ数分の線と、CPU のコアごとの今。
 *  値はメトリクスの WebSocket が手元にためている点（useMetrics の history）。開く前の分は、開いたときに履歴を 1 回だけ読んで埋める。
 *  1700px 未満・背の低い窓では描かない（部品ごと出さない）。 */
import { useMemo } from "react";
import type { CSSProperties } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { formatBps } from "../../lib/format";
import { niceMax } from "../../components/lux/Gauge";
import { METRICS_GAP_MS, useAuth, useMetrics } from "../../stores";
import { HomeCard } from "./parts";
import { Spark } from "./Spark";

/** 線の横幅が表す時間: 手元にためる 120 点 × 2 秒 */
const FLOW_MS = 119 * 2000;
export const FLOW_QUERY = "(min-width: 1700px) and (min-height: 980px)";

export function FlowCard() {
  const on = useMediaQuery(FLOW_QUERY);
  return on ? <Flow /> : null;
}

/** /system/metrics/history の生の値。電力とディスクは、起動し直す前の分（1 分平均）には無い。 */
interface Past { timestamp: string; cpu_percent?: number | null; memory_percent: number | null; gpu_percent: number | null; net_rx_bps: number | null; net_tx_bps: number | null; disk_bps?: number; power_watts?: number | null }

/** 線の元（GPU・電力・メモリ・通信・ディスク）。1 台だけの盤の大きな線（board/Traces.tsx）も同じ物を使う（取得は合わせて 1 回）。 */
export function useFlowSeries() {
  const history = useMetrics((s) => s.history);
  const gapEpoch = useMetrics((s) => s.gapEpoch);
  const can = useAuth((s) => s.can);
  const m = history[history.length - 1];
  const key = m?.timestamp ?? "";
  // 線の幅は 4 分。読まないと、開いてから 4 分のあいだ左側が空く
  const { data: past } = useQuery({
    queryKey: ["metrics-history", "flow", gapEpoch],
    enabled: can("system.view"),
    queryFn: () => api<{ samples: Past[] }>("/system/metrics/history?minutes=5"),
    staleTime: Infinity,
    placeholderData: keepPreviousData,
    refetchOnWindowFocus: false,
  });
  // 横は時刻で決める（点の数で割ると、開いて数分は値が届くたびに線全体が縮む）
  const series = useMemo(() => {
    const live = history.map((h) => ({
      t: Date.parse(h.timestamp),
      gpu: h.gpu?.utilization_percent ?? 0,
      pow: (h.power?.available && h.power.output_power_w != null ? h.power.output_power_w : h.power?.total_watts_estimated) ?? 0,
      mem: h.memory.percent,
      cpu: h.cpu.percent as number | null,
      net: h.io.net_rx_bps + h.io.net_tx_bps,
      disk: h.io.disk_read_bps + h.io.disk_write_bps,
    }));
    const now = live[live.length - 1]?.t ?? 0;
    const before = (past?.samples ?? [])
      .map((p) => ({ t: Date.parse(p.timestamp), gpu: p.gpu_percent ?? 0, pow: p.power_watts ?? null, mem: p.memory_percent, cpu: p.cpu_percent ?? null, net: (p.net_rx_bps ?? 0) + (p.net_tx_bps ?? 0), disk: p.disk_bps ?? null }))
      .filter((p) => live.length > 0 && p.t < live[0].t && p.t >= now - FLOW_MS);
    const all = [...before, ...live];
    const step = all.length > 1 ? now - all[all.length - 2].t : 0;
    return {
      xs: all.map((p) => 100 - ((now - p.t) / FLOW_MS) * 100),
      shift: step > METRICS_GAP_MS ? 0 : (step / FLOW_MS) * 100,      // 途切れたあとは流さず、その場で描く
      gpu: all.map((p) => p.gpu), pow: all.map((p) => p.pow), mem: all.map((p) => p.mem), cpu: all.map((p) => p.cpu), net: all.map((p) => p.net), disk: all.map((p) => p.disk),
    };
  }, [history, past]);
  return { ...series, m, key, count: history.length };
}

function Flow() {
  const s = useFlowSeries();
  const { m, key } = s;
  const { xs, shift } = s;
  const watts = s.pow[s.pow.length - 1];
  // 電力を 1 度も読めていない機械（Mac など）では、枠をメモリに使う。1 回読めないだけでは替えない
  const noPower = s.count > 0 && !s.pow.some((w) => w != null && w > 0);
  const cores = m?.cpu.per_cpu ?? [];
  return (
    <HomeCard title="流れ" titleId="h-flow" index={4} className="hm-flow" testId="home-flow">
      <div className="hm-traces">
        <Trace k="GPU" v={m?.gpu?.utilization_percent != null ? `${Math.round(m.gpu.utilization_percent)}` : "—"} u="%" sub={m?.gpu?.temperature_c != null ? `${Math.round(m.gpu.temperature_c)}°C` : ""}>
          <Spark values={s.gpu} xs={xs} shift={shift} tone="gpu" flowKey={key} label="GPU 使用率の推移" />
        </Trace>
        {noPower ? (
          <Trace k="メモリ" v={m ? `${Math.round(m.memory.percent)}` : "—"} u="%" sub={m ? `${Math.round(m.memory.used / 1024 ** 3)} / ${Math.round(m.memory.total / 1024 ** 3)} GB` : ""}>
            <Spark values={s.mem} xs={xs} shift={shift} tone="ram" flowKey={key} label="メモリ使用率の推移" />
          </Trace>
        ) : (
          <Trace k="電力" v={watts ? `${Math.round(watts)}` : "—"} u="W" sub={m?.gpu?.power_watts != null ? `GPU ${Math.round(m.gpu.power_watts)} W` : ""}>
            <Spark values={s.pow} xs={xs} shift={shift} tone="pow" flowKey={key} label="消費電力の推移" max={niceMax(known(s.pow), 100)} />
          </Trace>
        )}
        <Trace k="通信" v={m ? `↓ ${formatBps(m.io.net_rx_bps)}` : "—"} sub={m ? `↑ ${formatBps(m.io.net_tx_bps)}` : ""}>
          <Spark values={s.net} xs={xs} shift={shift} tone="net" flowKey={key} label="通信の速さの推移" max={niceMax(s.net, 100_000)} />
        </Trace>
        <Trace k="ディスク" v={m ? `読 ${formatBps(m.io.disk_read_bps)}` : "—"} sub={m ? `書 ${formatBps(m.io.disk_write_bps)}` : ""}>
          <Spark values={s.disk} xs={xs} shift={shift} tone="disk" flowKey={key} label="ディスクの読み書きの推移" max={niceMax(known(s.disk), 1_000_000)} />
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

const known = (values: (number | null)[]) => values.filter((v): v is number => v != null);

function Trace({ k, v, u, sub, children }: { k: string; v: string; u?: string; sub: string; children: React.ReactNode }) {
  return (
    <div className="hm-trace">
      <p className="hm-trace-h"><span className="k">{k}</span><b className="num">{v}{u && <small>{u}</small>}</b><span className="num s">{sub}</span></p>
      {children}
    </div>
  );
}
