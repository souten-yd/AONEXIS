/** 作業が 1 つも無い時のホーム: 機械そのものを主役にする（空の図を出さない）。
 *  機械ごとの枠。頭（絵・名前・様子）の高さは全部の機械でそろえ、その下は値に使う。
 *  - この機械: GPU・CPU・メモリ・通信を、大きい数字と直近 4 分の線で。温度とファンも。
 *  - 動いているほかの機械: GPU と VRAM を大きい数字と太い帯で、モデル・何に使われているか・写し・いつから。
 *  - 切れている機械: 枠を狭くして、最後に話せた時刻と起こし方だけ。
 *  下に、作業を始める入口（今ある行き先）。値は要約とメトリクスの WebSocket だけ。 */
import type { CSSProperties, ReactNode } from "react";
import { Link } from "react-router-dom";
import { formatBps } from "../../../lib/format";
import { niceMax } from "../../../components/lux/Gauge";
import { useAuth } from "../../../stores";
import { machineShape } from "../../machines/colors";
import { MachineIcon } from "../../machines/MachineIcon";
import { WakeButton, moodOf } from "../../machines/MachineParts";
import { useFlowSeries } from "../FlowCard";
import { HomeIcon, type HomeIconName } from "../icons";
import { Spark } from "../Spark";
import { HereFacts, Meter, ownVram, standbyText } from "./Board";
import { agoText, busyMachines, canWake, downWorry, wakeAct, ROLE_LABEL, sinceText, spanText, stateText, type Board, type HomeMachine, type HomeStandby } from "./model";

const GB = 1024 ** 3;
const isUp = (m: HomeMachine) => m.state === "ready" || m.state === "working" || m.state === "gaming";
const Stat = ({ k, v, u, sub, children }: { k: string; v: ReactNode; u?: string; sub?: string; children?: ReactNode }) => (
  <div className="hf-stat"><p><span>{k}</span>{sub && <span className="num">{sub}</span>}</p><b className="num">{v}{u && <small>{u}</small>}</b>{children}</div>
);
const Bar = ({ ratio }: { ratio: number }) => <i className="hf-bar"><b style={{ transform: `scaleX(${Math.max(0, Math.min(1, ratio)).toFixed(3)})` }} /></i>;

/** この機械: 大きい数字と直近 4 分の線（GPU・CPU・メモリ・通信）。 */
function HereStats({ own }: { own: boolean }) {
  const s = useFlowSeries();
  const { m, key, xs, shift } = s;
  if (!m) return null;
  const gpu = m.gpu?.utilization_percent;
  const temps = [m.gpu?.temperature_c != null ? `GPU ${Math.round(m.gpu.temperature_c)}°C` : "", m.cpu.temperature_c != null ? `CPU ${Math.round(m.cpu.temperature_c)}°C` : "",
    m.gpu?.fan_rpm != null ? `ファン ${Math.round(m.gpu.fan_rpm / 10) * 10} rpm` : m.cpu.fan_rpm != null ? `ファン ${Math.round(m.cpu.fan_rpm)} rpm` : ""].filter(Boolean);
  const vram = own && m.gpu?.vram_used_bytes != null && m.gpu.vram_total_bytes ? `VRAM ${Math.round(m.gpu.vram_used_bytes / GB)}/${Math.round(m.gpu.vram_total_bytes / GB)} GB` : "";
  return <>
    <div className="hf-stats" data-testid="home-traces">
      {gpu != null && <Stat k="GPU" v={Math.round(gpu)} u="%" sub={vram}><Spark still values={s.gpu} xs={xs} shift={shift} tone="gpu" flowKey={key} label="GPU 使用率の推移" /></Stat>}
      <Stat k="CPU" v={Math.round(m.cpu.percent)} u="%"><Spark still values={s.cpu} xs={xs} shift={shift} tone="cpu" flowKey={key} label="CPU 使用率の推移" /></Stat>
      <Stat k={vram ? "RAM" : "メモリ"} v={Math.round(m.memory.percent)} u="%" sub={`${Math.round(m.memory.used / GB)}/${Math.round(m.memory.total / GB)} GB`}><Spark still values={s.mem} xs={xs} shift={shift} tone="ram" flowKey={key} label="メモリ使用率の推移" /></Stat>
      <Stat k="通信" v={`↓ ${formatBps(m.io.net_rx_bps)}`} sub={`↑ ${formatBps(m.io.net_tx_bps)}`}><Spark still values={s.net} xs={xs} shift={shift} tone="net" flowKey={key} label="通信の速さの推移" max={niceMax(s.net, 100_000)} /></Stat>
    </div>
    {temps.length > 0 && <p className="hf-note num">{temps.join("　")}</p>}
  </>;
}

/** ほかの機械: 要約の値（5 に丸めてある）。値の無い物は出さない。 */
function ThereStats({ m }: { m: HomeMachine }) {
  const g = m.gpu;
  const big = [
    g?.busy != null ? <Stat key="g" k="GPU" v={Math.round(g.busy)} u="%" sub={g.temp != null ? `${Math.round(g.temp)}°C` : ""}><Bar ratio={g.busy / 100} /></Stat> : null,
    ownVram(m) && g?.vram_total_mb ? <Stat key="v" k="VRAM" v={Math.round((g.vram_used_mb ?? 0) / 1024)} u={` / ${Math.round(g.vram_total_mb / 1024)} GB`}><Bar ratio={(g.vram_used_mb ?? 0) / g.vram_total_mb} /></Stat> : null,
  ].filter(Boolean);
  const small = m.cpu != null || m.memory?.total_mb;
  if (!big.length && !small) return null;
  return <>
    {big.length > 0 && <div className="hf-stats">{big}</div>}
    {small && <div className="hf-meters">
      {m.cpu != null && <Meter label="CPU" ratio={m.cpu / 100} text={`${Math.round(m.cpu)}%`} />}
      {m.memory?.total_mb ? <Meter label={ownVram(m) && g?.vram_total_mb ? "RAM" : "メモリ"} ratio={m.memory.used_mb / m.memory.total_mb} text={`${Math.round(m.memory.used_mb / 1024)}/${Math.round(m.memory.total_mb / 1024)} GB`} /> : null}
    </div>}
  </>;
}

function Card({ m, slot, worry, standby, now, open, onOpen }: { m: HomeMachine; slot: number; worry: boolean; standby: HomeStandby | null; now: number; open: boolean; onOpen: (id: string | null) => void }) {
  const up = isUp(m);
  const manage = useAuth((s) => s.can)("settings.manage");      // 起こす・機械の設定は、設定を変えられる人だけ
  const copy = m.role === "standby" ? standbyText(standby, now) : "";
  const reason = m.reason && !(m.state === "unreachable" && !worry) ? m.reason : "";
  // いつから: 動いている・空いている機械は起きてからの時間、ほかは様子に添える 1 行
  const since = up && !m.here && m.since != null && m.state !== "gaming" ? `起きてから ${spanText(now - m.since)}` : sinceText(m, now);
  const seen = !up && m.seen_at && m.state !== "unreachable" ? `最後に見たのは ${agoText(m.seen_at, now)}` : "";
  return (
    <article className={`hf-card ${up || m.here ? "" : "down"}`} data-m-slot={slot || undefined} data-state={m.state} data-mood={moodOf(m.state, m.rest)} data-worry={worry ? "1" : undefined} data-testid={m.here ? undefined : `home-machine-${m.id}`}>
      <header className="hf-head">
        <span className="hf-draw"><MachineIcon shape={machineShape(m)} state={m.state} size={64} /></span>
        <h3 className="hf-name">{m.here ? <button type="button" aria-expanded={open} onClick={() => onOpen(open ? null : m.id)} data-testid={`home-machine-${m.id}`} aria-label={`${m.name}。押すと${open ? "閉じます" : "詳しい値を開きます"}`}>{m.name}</button> : <span>{m.name}</span>}{ROLE_LABEL[m.role] && <small>{ROLE_LABEL[m.role]}</small>}</h3>
        <p className="hf-state"><i className="hb-dot" /><span>{stateText(m, worry)}</span></p>
      </header>
      {m.uses.length > 0 && <ul className="hf-uses" data-testid="home-uses">{m.uses.map((u) => <li key={u}>{u}</li>)}</ul>}
      {reason && <p className="hf-note">{reason}</p>}
      {m.here ? <HereStats own={ownVram(m)} /> : up ? <ThereStats m={m} /> : null}
      {m.models.length > 0 && <ul className="hf-models">{m.models.slice(0, 3).map((x) => <li key={x.id}><code>{x.id}</code>{x.tps ? <span className="num">{Math.round(x.tps)} tok/s</span> : null}</li>)}
        {(m.models.length > 3 || m.slots.total > 0) && <li className="r">{[m.models.length > 3 ? `ほか ${m.models.length - 3}` : "", m.slots.total ? `並列 ${m.slots.busy}/${m.slots.total}` : ""].filter(Boolean).join("　")}</li>}</ul>}
      {(since || copy || seen) && <p className="hf-note">{[since, seen, copy].filter(Boolean).join("　")}</p>}
      {m.here && open && <div className="hf-facts" data-testid="home-machine-detail"><HereFacts /></div>}
      <div className="hf-acts">
        {manage && canWake(m) && <WakeButton id={m.id} label={wakeAct(m)} className="hb-btn" />}
        {m.here ? <><Link className="hb-btn" to="/system">システム</Link><Link className="hb-btn" to="/models?tab=llm">モデル</Link></>
          : up ? <Link className="hb-btn" to={`/files?on=${encodeURIComponent(m.id)}`}>この機械を開く</Link>
          : manage && !canWake(m) && m.state !== "waking" ? <Link className="hb-btn" to="/settings/nodes">機械の設定</Link> : null}
      </div>
    </article>
  );
}

/** 作業を始める入口（今ある画面へ）。静かな時と、作業が少なくて下が空く時に出す。dense = スマホの 1 画面（絵と短い名前の 1 段。全部の入口）。 */
export function Starts({ dense }: { dense?: boolean } = {}) {
  const can = useAuth((s) => s.can);
  const rows: { to: string; icon: HomeIconName; title: string; short: string; sub: string }[] = [{ to: "/assistant", icon: "chat", title: "AI に聞く", short: "AI に聞く", sub: "対話・検索・調査" }];
  if (can("application_builder.view")) rows.push({ to: "/applications", icon: "code", title: "開発を始める", short: "開発", sub: "アプリを作る・直す" });
  if (can("terminal.use")) rows.push({ to: "/commander", icon: "team", title: "チームに頼む", short: "チーム", sub: "分けて進める" });
  if (can("workflows.run")) rows.push({ to: "/knowledge", icon: "book", title: "資料を探す", short: "資料", sub: "手元の資料から" });
  if (can("terminal.use")) rows.push({ to: "/terminal", icon: "term", title: "ターミナル", short: "端末", sub: "シェルを開く" });
  if (dense) return (
    <nav className="hd-starts" aria-label="作業を始める" data-testid="home-starts" style={{ "--n": rows.length } as CSSProperties}>
      {rows.map((r) => <Link key={r.to} to={r.to} className="hd-start" aria-label={r.title}><HomeIcon name={r.icon} /><b>{r.short}</b></Link>)}
    </nav>
  );
  return (
    <nav className="hf-starts" aria-label="作業を始める" data-testid="home-starts">
      {rows.slice(0, 4).map((r) => <Link key={r.to} to={r.to} className="hf-start"><span className="hf-start-ico"><HomeIcon name={r.icon} /></span><span className="hf-start-t"><b>{r.title}</b><span>{r.sub}</span></span><HomeIcon name="chev" className="hf-start-go" /></Link>)}
    </nav>
  );
}

export function Fleet({ board, standby, now, openId, onOpen }: { board: Board; standby: HomeStandby | null; now: number; openId: string | null; onOpen: (id: string | null) => void }) {
  const busy = busyMachines(board);
  const ms = board.lanes.map((l) => l.machine);
  // 枠の幅: この機械を広く、切れている機械は狭く（4 台までは 1 段。それより多ければ折り返す）
  const cols = ms.length <= 4 ? ms.map((m) => (m.here && ms.length > 1 ? "minmax(0, 2.3fr)" : isUp(m) || m.here ? "minmax(0, 2fr)" : "minmax(190px, 1.15fr)")).join(" ") : undefined;
  return (
    <section className="hf" aria-label="機械" data-testid="home-board" data-count={ms.length}>
      <div className="hf-cards" data-testid="home-fleet" style={cols ? ({ "--hf-cols": cols } as CSSProperties) : undefined}>{board.lanes.map((l) => <Card key={l.machine.id} m={l.machine} slot={l.slot} worry={downWorry(l.machine, busy, standby)} standby={standby} now={now} open={openId === l.machine.id} onOpen={onOpen} />)}</div>
      <Starts />
    </section>
  );
}
