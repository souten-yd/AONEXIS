/** 作業が 1 つも無い時のホーム: 機械そのものを主役にする（空の図を出さない）。
 *  機械ごとに、絵・様子・GPU と VRAM と CPU とメモリ・載っているモデル・何に使われているか・写しの時刻・起こす。この機械は直近の線も。
 *  下に、最初の作業を始める入口（今ある行き先）。値は要約とメトリクスの WebSocket だけ。 */
import { Link } from "react-router-dom";
import { formatBps } from "../../../lib/format";
import { niceMax } from "../../../components/lux/Gauge";
import { useAuth } from "../../../stores";
import { machineShape } from "../../machines/colors";
import { MachineIcon } from "../../machines/MachineIcon";
import { WakeButton } from "../../machines/MachineParts";
import { useFlowSeries } from "../FlowCard";
import { HomeIcon, type HomeIconName } from "../icons";
import { Spark } from "../Spark";
import { HereFacts, HereMeters, Meters, standbyText } from "./Board";
import { busyMachines, downWorry, ROLE_LABEL, sinceText, stateText, type Board, type HomeMachine, type HomeStandby } from "./model";

/** この機械の直近の線（GPU が読めなければメモリ）と通信。 */
function HereTraces() {
  const s = useFlowSeries();
  const { m, key, xs, shift } = s;
  if (!m) return null;
  const gpu = m.gpu?.utilization_percent != null;
  return (
    <div className="hf-traces" data-testid="home-traces">
      <div className="hf-trace"><p><span>{gpu ? "GPU" : "メモリ"}（4 分）</span><span className="num">{Math.round(gpu ? m.gpu!.utilization_percent! : m.memory.percent)}%</span></p>
        <Spark values={gpu ? s.gpu : s.mem} xs={xs} shift={shift} tone={gpu ? "gpu" : "ram"} flowKey={key} label={gpu ? "GPU 使用率の推移" : "メモリ使用率の推移"} /></div>
      <div className="hf-trace"><p><span>通信（4 分）</span><span className="num">↓ {formatBps(m.io.net_rx_bps)}</span></p>
        <Spark values={s.net} xs={xs} shift={shift} tone="net" flowKey={key} label="通信の速さの推移" max={niceMax(s.net, 100_000)} /></div>
    </div>
  );
}

function Card({ m, slot, worry, standby, now, open, onOpen }: { m: HomeMachine; slot: number; worry: boolean; standby: HomeStandby | null; now: number; open: boolean; onOpen: (id: string | null) => void }) {
  const since = sinceText(m, now);
  const copy = m.role === "standby" && m.state !== "unreachable" ? standbyText(standby, now) : "";
  const reason = m.reason && !(m.state === "unreachable" && !worry) ? m.reason : "";
  const up = m.state === "ready" || m.state === "working" || m.state === "gaming";
  return (
    <article className="hf-card" data-m-slot={slot || undefined} data-state={m.state} data-worry={worry ? "1" : undefined} data-testid={m.here ? undefined : `home-machine-${m.id}`}>
      <div className="hf-stage"><MachineIcon shape={machineShape(m)} state={m.state} size={96} /></div>
      <h3 className="hf-name">{m.here ? <button type="button" aria-expanded={open} onClick={() => onOpen(open ? null : m.id)} data-testid={`home-machine-${m.id}`} aria-label={`${m.name}。押すと${open ? "閉じます" : "詳しい値を開きます"}`}>{m.name}</button> : m.name}{ROLE_LABEL[m.role] && <small>{ROLE_LABEL[m.role]}</small>}</h3>
      <p className="hf-state"><i className="hb-dot" />{stateText(m, worry)}{since && <span>{since}</span>}</p>
      {reason && <p className="hf-note">{reason}</p>}
      {m.uses.length > 0 && <ul className="hf-uses" data-testid="home-uses">{m.uses.map((u) => <li key={u}>{u}</li>)}</ul>}
      <div className="hf-meters">{m.here ? <HereMeters m={m} full /> : <Meters m={m} full />}</div>
      {m.models.length > 0 && <ul className="hf-models">{m.models.slice(0, 3).map((x) => <li key={x.id}><code>{x.id}</code>{x.tps ? <span className="num">{Math.round(x.tps)} tok/s</span> : null}</li>)}
        {(m.models.length > 3 || m.slots.total > 0) && <li className="r">{[m.models.length > 3 ? `ほか ${m.models.length - 3}` : "", m.slots.total ? `並列 ${m.slots.busy}/${m.slots.total}` : ""].filter(Boolean).join("　")}</li>}</ul>}
      {copy && <p className="hf-note">{copy}</p>}
      {m.here && open && <div className="hf-facts" data-testid="home-machine-detail"><HereFacts /></div>}
      {m.here && <HereTraces />}
      <div className="hf-acts">
        {!m.here && !up && m.state !== "waking" && m.can_wake && <WakeButton id={m.id} label="起こす" className="hb-btn" />}
        {m.here ? <><Link className="hb-btn" to="/system">システム</Link><Link className="hb-btn" to="/models?tab=llm">モデル</Link></>
          : up ? <Link className="hb-btn" to={`/files?on=${encodeURIComponent(m.id)}`}>この機械を開く</Link> : null}
      </div>
    </article>
  );
}

/** 最初の作業を始める入口（今ある画面へ）。 */
function Starts() {
  const can = useAuth((s) => s.can);
  const rows: { to: string; icon: HomeIconName; title: string; sub: string }[] = [{ to: "/assistant", icon: "chat", title: "AI に聞く", sub: "対話・検索・調査" }];
  if (can("application_builder.view")) rows.push({ to: "/applications", icon: "code", title: "開発を始める", sub: "アプリを作る・直す" });
  if (can("terminal.use")) rows.push({ to: "/commander", icon: "team", title: "チームに頼む", sub: "分けて進める" });
  if (can("workflows.run")) rows.push({ to: "/knowledge", icon: "book", title: "資料を探す", sub: "手元の資料から" });
  if (can("terminal.use")) rows.push({ to: "/terminal", icon: "term", title: "ターミナル", sub: "シェルを開く" });
  return (
    <nav className="hf-starts" aria-label="作業を始める" data-testid="home-starts">
      {rows.slice(0, 4).map((r) => <Link key={r.to} to={r.to} className="hf-start"><span className="hf-start-ico"><HomeIcon name={r.icon} /></span><span className="hf-start-t"><b>{r.title}</b><span>{r.sub}</span></span><HomeIcon name="chev" className="hf-start-go" /></Link>)}
    </nav>
  );
}

export function Fleet({ board, standby, now, openId, onOpen }: { board: Board; standby: HomeStandby | null; now: number; openId: string | null; onOpen: (id: string | null) => void }) {
  const busy = busyMachines(board);
  return (
    <section className="hf" aria-label="機械" data-testid="home-board" data-count={board.lanes.length}>
      <div className="hf-cards" data-testid="home-fleet">{board.lanes.map((l) => <Card key={l.machine.id} m={l.machine} slot={l.slot} worry={downWorry(l.machine, busy)} standby={standby} now={now} open={openId === l.machine.id} onOpen={onOpen} />)}</div>
      <Starts />
    </section>
  );
}
