import { cloudCost } from "../../api/cloudModels";
/** ③ システム: CPU・RAM の数字とグラフ・温度・ファン・消費電力・今日の電気代・今月の電気代（2026-12-01 利用者「月の累計費用を出して」で既定に戻した）。
 *  通信の速さ（↓↑、2026-12-01 利用者「ダウンロードスピードとかも出して」で普段の表示へ）。
 *  エキスパートで外部 AI の今月の費用・PSU の VRM/ケース温度・単価と効率。 */
import { selectCloud, selectHost, useHomeSummary } from "../../api/homeSummary";
import { useIsMac } from "../../api/hooks";
import { useMetrics } from "../../stores";
import { useExpert } from "../../components/ExpertSwitch";
import { formatBps } from "../../lib/format";
import { Count } from "./Count";
import { HomeIcon } from "./icons";
import { HomeCard } from "./parts";
import { Spark } from "./Spark";
import { useMetricSeries } from "./useMetricSeries";

const GB = 1024 ** 3;

export function SystemCard() {
  const expert = useExpert();
  const mac = useIsMac();      // 電力を読めないので、電力と電気代は出さない（0 円と見せない）
  const m = useMetrics((s) => s.latest);
  const series = useMetricSeries();
  const ai = useHomeSummary(selectCloud).data?.month;      // 外部の AI（OpenRouter など）の今月の合計。要約にあるものをそのまま出す
  const serverMode = useHomeSummary(selectHost).data?.server_mode === true;      // 推論 PC のサーバーモード（デスクトップを止めて RAM を空けている）
  const p = m?.power;
  const psu = p?.available === true && p.output_power_w != null;
  const watts = p ? (psu ? p.output_power_w : p.total_watts_estimated) : null;
  const mappedGb = (m?.memory.mapped_files ?? 0) / GB;
  return (
    <HomeCard title="システム" titleId="h-sys" to="/system" moreLabel="System" index={2} className="hm-sys" testId="home-system">
      <div className="hm-tiles" data-testid="metrics-dual">
        <div className="hm-tile" data-testid="home-tile-cpu">
          <p className="hm-tile-h"><span className="hm-sw cpu" />CPU<b className="num">{m ? <><Count value={Math.round(m.cpu.percent)} />%</> : "—"}</b></p>
          <Spark values={series.cpu} xs={series.xs} shift={series.step} tone="cpu" flowKey={series.lastTs} label="CPU 使用率の推移" />
          <p className="hm-tile-f num">
            <span>{m?.cpu.temperature_c != null ? <><Count value={Math.round(m.cpu.temperature_c)} />°C</> : ""}</span>
            {m?.cpu.fan_rpm != null && <span className="hm-fan"><HomeIcon name="fan" className="hm-spin slow" />{Math.round(m.cpu.fan_rpm)} rpm</span>}
          </p>
        </div>
        <div className="hm-tile" data-testid="home-tile-ram">
          <p className="hm-tile-h"><span className="hm-sw ram" />RAM<b className="num">{m ? <><Count value={Math.round(m.memory.percent)} />%</> : "—"}</b></p>
          <Spark values={series.ram} xs={series.xs} shift={series.step} tone="ram" flowKey={series.lastTs} label="RAM 使用率の推移" />
          <p className="hm-tile-f num">
            <span data-testid="capacity">{m ? `${(m.memory.used / GB).toFixed(0)} / ${(m.memory.total / GB).toFixed(0)} GB` : ""}</span>
            {serverMode && <span data-testid="home-server-mode" className="rounded-full bg-accent-600/15 px-2 text-accent-700 dark:text-accent-300">サーバーモード</span>}
            {expert && mappedGb > 4 && <span>モデル {mappedGb.toFixed(0)}</span>}
          </p>
        </div>
      </div>
      <div className="hm-power">
        {!mac && <>
        <span className="hm-p-ico"><HomeIcon name="bolt" /></span>
        <div><span className="k">{psu ? "消費電力" : "推定電力"}</span><b className="num">{watts == null ? "—" : <><Count value={Math.round(watts)} /> <small>W</small></>}</b></div>
        <div><span className="k">今日</span><b className="num">{p?.today_cost_yen == null ? "—" : <>約 <Count value={Math.round(p.today_cost_yen)} /> <small>円</small></>}</b></div>
        <div data-testid="home-month-cost"><span className="k">今月</span><b className="num">{p?.month_cost_yen == null ? "—" : <>約 {Math.round(p.month_cost_yen).toLocaleString()} <small>円</small></>}</b></div>
        </>}
        {m && <div data-testid="home-net-speed"><span className="k">通信</span><b className="num hm-net">↓ {formatBps(m.io.net_rx_bps)} <small>↑ {formatBps(m.io.net_tx_bps)}</small></b></div>}
        {expert && ai && ai.calls > 0 && <div data-testid="home-ai-month-cost"><span className="k">AI の費用 今月</span><b className="num">{cloudCost(ai, "$" + ai.cost_usd.toFixed(ai.cost_usd < 10 ? 2 : 1))}</b></div>}
      </div>
      {expert && !mac && p && m && (
        <p className="hm-foot num">
          {psu && p.vrm_temperature_c != null && <span>VRM {p.vrm_temperature_c}° ケース {p.case_temperature_c ?? "—"}°</span>}
          <span>¥{p.price_per_kwh_yen}/kWh · η{Math.round(p.psu_efficiency * 100)}%</span>
        </p>
      )}
    </HomeCard>
  );
}
