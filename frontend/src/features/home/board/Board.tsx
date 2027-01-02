/** 盤: 機械が図の列を兼ねる（docs/design-home-three-machines.md）。PC は機械が横の列・時間が左から右、スマホは機械 3 台の板から配線が降りて縦の枝になる。
 *  描き直すのは要約の中身が変わった時だけ。2 秒ごとの細かい値は、この機械の計器（HereMeters・HereFacts）だけが受ける。 */
import { useRef, type CSSProperties, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useIsMac } from "../../../api/hooks";
import { selectHost, useHomeSummary } from "../../../api/homeSummary";
import { formatBps, formatUptime } from "../../../lib/format";
import { useAuth, useMetrics } from "../../../stores";
import { machineShape } from "../../machines/colors";
import { MachineIcon } from "../../machines/MachineIcon";
import { WakeButton, moodOf } from "../../machines/MachineParts";
import { HomeIcon, type HomeIconName } from "../icons";
import { laneColumns, MobileGraph, PcGraph } from "./Graph";
import { agoText, busyMachines, canWake, downWorry, wakeAct, stateShort, ROLE_LABEL, sinceText, spanText, trackMeta, type Board, type HomeMachine, type HomeStandby, type Track } from "./model";
import { BigTraces } from "./Traces";

const GB = 1024 ** 3;
const KIND_ICON: Record<string, HomeIconName> = { chat: "chat", team: "team", code: "code", command: "term", terminal: "term", media: "image", tool: "bolt", workflow: "bolt", lent: "cloud", part: "branch" };
const gbOf = (mb: number) => Math.round(mb / 1024);

export function Meter({ label, ratio, text }: { label: string; ratio: number; text: string }) {
  return <div className="hb-meter"><span>{label}</span><i><b style={{ transform: `scaleX(${Math.max(0, Math.min(1, ratio)).toFixed(3)})` }} /></i><span className="num">{text}</span></div>;
}
/** GPU のメモリが別にある機械か。共用の機械（Mac）は、GPU が RAM の全部を「自分のメモリ」と言うので、VRAM を出さず「メモリ」1 段にする（同じ物を 2 重に出さない）。 */
export const ownVram = (m: Pick<HomeMachine, "kind">) => m.kind !== "mac";
/** 要約の値（ほかの機械。5 に丸めてある）。値が無い行は出さない。full は CPU とメモリも。 */
export function Meters({ m, full }: { m: HomeMachine; full?: boolean }) {
  const vram = ownVram(m) && m.gpu?.vram_total_mb ? <Meter label="VRAM" ratio={(m.gpu.vram_used_mb ?? 0) / m.gpu.vram_total_mb} text={`${gbOf(m.gpu.vram_used_mb ?? 0)}/${gbOf(m.gpu.vram_total_mb)} GB`} /> : null;
  const mem = m.memory?.total_mb ? <Meter label={vram ? "RAM" : "メモリ"} ratio={m.memory.used_mb / m.memory.total_mb} text={`${gbOf(m.memory.used_mb)}/${gbOf(m.memory.total_mb)} GB`} /> : null;
  return <>
    {m.gpu?.busy != null && <Meter label="GPU" ratio={m.gpu.busy / 100} text={`${Math.round(m.gpu.busy)}%`} />}
    {vram}
    {mem}
    {full && m.cpu != null && <Meter label="CPU" ratio={m.cpu / 100} text={`${Math.round(m.cpu)}%`} />}
  </>;
}
/** この機械の値（メトリクスの WebSocket。届くまでは要約の値） */
export function HereMeters({ m, full }: { m: HomeMachine; full?: boolean }) {
  const gpu = useMetrics((s) => s.latest?.gpu);
  const mem = useMetrics((s) => s.latest?.memory);
  const cpu = useMetrics((s) => s.latest?.cpu.percent);
  if (!gpu && !mem) return <Meters m={m} full={full} />;
  const vram = ownVram(m) && gpu?.vram_used_bytes != null && gpu.vram_total_bytes ? <Meter label="VRAM" ratio={gpu.vram_used_bytes / gpu.vram_total_bytes} text={`${Math.round(gpu.vram_used_bytes / GB)}/${Math.round(gpu.vram_total_bytes / GB)} GB`} /> : null;
  return <>
    {gpu?.utilization_percent != null && <Meter label="GPU" ratio={gpu.utilization_percent / 100} text={`${Math.round(gpu.utilization_percent)}%`} />}
    {vram}
    {mem ? <Meter label={vram ? "RAM" : "メモリ"} ratio={mem.percent / 100} text={`${Math.round(mem.used / GB)}/${Math.round(mem.total / GB)} GB`} /> : null}
    {full && cpu != null && <Meter label="CPU" ratio={cpu / 100} text={`${Math.round(cpu)}%`} />}
  </>;
}
const tileLoad = (m: HomeMachine) => (m.gpu?.busy ?? m.cpu ?? 0) / 100;
function HereBar({ m }: { m: HomeMachine }) {
  const live = useMetrics((s) => s.latest?.gpu?.utilization_percent ?? s.latest?.cpu.percent);
  return <b style={{ transform: `scaleX(${Math.max(0, Math.min(1, (live ?? tileLoad(m) * 100) / 100)).toFixed(2)})` }} />;
}

const Fact = ({ k, children }: { k: string; children: ReactNode }) => <div className="hb-kv"><span>{k}</span><span className="num">{children}</span></div>;

/** 開いたこの機械の細かい値: 温度とファン・CPU・メモリ・通信・電力・稼働。 */
export function HereFacts() {
  const m = useMetrics((s) => s.latest);
  const boot = useHomeSummary(selectHost).data?.boot_time;
  const mac = useIsMac();
  if (!m) return null;
  const p = m.power;
  const watts = p ? (p.available && p.output_power_w != null ? p.output_power_w : p.total_watts_estimated) : null;
  const temps = [m.gpu?.temperature_c != null ? `GPU ${Math.round(m.gpu.temperature_c)}°C` : "", m.cpu.temperature_c != null ? `CPU ${Math.round(m.cpu.temperature_c)}°C` : ""].filter(Boolean).join("　");
  const fans = [m.gpu?.fan_rpm != null ? `GPU ${Math.round(m.gpu.fan_rpm / 10) * 10}` : "", m.cpu.fan_rpm != null ? `CPU ${Math.round(m.cpu.fan_rpm)}` : ""].filter(Boolean).join("　");
  const uptime = m.uptime_seconds ?? (boot ? Date.now() / 1000 - boot : null);
  return <>
    {temps && <Fact k="温度">{temps}</Fact>}
    {fans && <Fact k="ファン">{fans} rpm</Fact>}
    <Fact k="CPU">{Math.round(m.cpu.percent)}%</Fact>
    <Fact k="メモリ">{Math.round(m.memory.used / GB)}/{Math.round(m.memory.total / GB)} GB</Fact>
    <Fact k="通信">↓ {formatBps(m.io.net_rx_bps)}　↑ {formatBps(m.io.net_tx_bps)}</Fact>
    {!mac && watts != null && <Fact k="電力">{Math.round(watts)} W{p?.today_cost_yen != null ? `　今日 約 ${Math.round(p.today_cost_yen)} 円` : ""}</Fact>}
    {uptime != null && <Fact k="稼働">{formatUptime(uptime)}</Fact>}
  </>;
}

export const standbyText = (s: HomeStandby | null, now: number) => (!s || s.state === "none" ? "" : s.state === "late" ? "写しが遅れています" : s.copied_at ? `写し ${agoText(s.copied_at, now)}` : "");
export const modelLine = (m: HomeMachine) => { const x = m.models[0]; return x ? { id: x.id, rest: [m.models.length > 1 ? `ほか ${m.models.length - 1}` : "", m.slots.total ? `並列 ${m.slots.busy}/${m.slots.total}` : ""].filter(Boolean).join("　") } : null; };

/** 押して開いた機械の中身（PC は機械の欄の中、スマホは板の下）。 */
export function MachineDetail({ m, standby, now, full }: { m: HomeMachine; standby: HomeStandby | null; now: number; full: boolean }) {
  const model = modelLine(m);
  const copy = m.role === "standby" ? standbyText(standby, now) : "";
  const manage = useAuth((s) => s.can)("settings.manage");
  return (
    <div className="hb-open" data-testid="home-machine-detail" data-state={m.state} data-mood={moodOf(m.state, m.rest)}>
      {full && ROLE_LABEL[m.role] && <Fact k="役">{ROLE_LABEL[m.role]}</Fact>}
      {m.reason && <Fact k="様子">{m.reason}</Fact>}
      {full && <div className="hb-meters">{m.here ? <HereMeters m={m} /> : <Meters m={m} />}</div>}
      {m.here ? <HereFacts /> : <>
        {m.gpu?.temp != null && <Fact k="温度">GPU {Math.round(m.gpu.temp)}°C</Fact>}
        {m.cpu != null && <Fact k="CPU">{Math.round(m.cpu)}%</Fact>}
        {ownVram(m) && m.gpu?.vram_total_mb && m.memory ? <Fact k="RAM">{gbOf(m.memory.used_mb)}/{gbOf(m.memory.total_mb)} GB</Fact> : null}
      </>}
      {full && model && <Fact k="モデル"><code>{model.id}</code>{model.rest ? `　${model.rest}` : ""}</Fact>}
      {m.uses.length > 0 && <Fact k="いまの仕事">{m.uses.join("・")}</Fact>}
      {full && copy && <Fact k="控え">{copy}</Fact>}
      <div className="hb-open-acts">
        {manage && canWake(m) && <WakeButton id={m.id} label={wakeAct(m)} className="hb-btn pri" />}
        {m.here ? <><Link className="hb-btn" to="/system">システム</Link><Link className="hb-btn" to="/models?tab=llm">モデル</Link>{full && <Link className="hb-btn" to="/settings/ai-map">早見表</Link>}</>
          : m.state === "ready" || m.state === "working" ? <Link className="hb-btn" to={`/files?on=${encodeURIComponent(m.id)}`}>この機械を開く</Link> : null}
      </div>
    </div>
  );
}

/** 様子の短い言葉 */
const WAS: Record<string, string> = { running: "進行中", waiting: "質問待ち", queued: "順番待ち", idle: "返事待ち", done: "完了", failed: "失敗", gone: "終わった" };
export function Right({ t }: { t: Track }) {
  if (t.status === "waiting") return <span className="hb-chip">質問</span>;
  if (t.status === "done") return <span className="hb-pg ok"><HomeIcon name="check" />{t.part ? "合流" : "完了"}</span>;
  if (t.status === "failed") return <span className="hb-pg bad">失敗</span>;
  if (t.status === "queued") return <span className="hb-pg q">待機</span>;
  if (t.status === "idle") return <span className="hb-pg q">返事待ち</span>;
  if (t.status === "gone") return <span className="hb-pg q">終わった</span>;
  if (t.status === "seen") return <span className="hb-pg q">{t.was === "running" ? "動いていた" : WAS[t.was]}</span>;
  const p = t.progress;
  if (p?.total) return <span className="hb-pg"><span className="num">{p.done ?? 0}/{p.total}</span><i><b style={{ transform: `scaleX(${Math.min(1, (p.done ?? 0) / p.total).toFixed(3)})` }} /></i></span>;
  return null;
}
export function Meta({ t, now, machine, short }: { t: Track; now: number; machine?: string; short?: boolean }) {
  const x = trackMeta(t, now, machine);
  return <span className="hb-meta">{x.machine && <span>{x.machine}</span>}{x.model && !(short && x.branch) && <code>{x.model}</code>}{x.branch && <code>{x.branch}</code>}<span>{x.tail}</span></span>;
}
export const rowClass = (t: Track) => `${t.trunk ? "trunk" : ""} ${t.solo ? "solo" : ""} ${t.status}`;
export const rowLabel = (t: Track) => `${t.title}（${t.status === "seen" ? "最後に見た時は" : ""}${WAS[t.was]}）`;

export interface BoardProps { board: Board; standby: HomeStandby | null; now: number; openId: string | null; onOpen: (id: string | null) => void;
  /** 機械ごとの隠した行の数・開いている機械・開け閉め（作業が多い時） */ hidden?: Record<string, number>; hiddenFailed?: Record<string, number>; more?: ReadonlySet<string>; onMore?: (id: string) => void }
/** 「ほか n」: 押すと、その機械の行を全部出す（開いていれば畳む）。 */
function More({ id, n, failed = 0, open, onMore, name }: { id: string; n: number; failed?: number; open: boolean; onMore?: (id: string) => void; name?: string }) {
  if (!n && !open) return null;
  return <button type="button" className="hb-more" aria-expanded={open} onClick={() => onMore?.(id)} data-testid="home-more">{name ? `${name}　` : ""}{open ? "畳む" : `ほか ${n}${failed ? `（失敗 ${failed}）` : ""}`}</button>;
}
const layoutKeyOf = (board: Board, openId: string | null) => `${board.lanes.map((l) => `${l.machine.id}:${l.machine.state}:${l.tracks.join(",")}`).join("|")}#${board.columns}#${openId ?? ""}`;

export function PcBoard({ board, standby, now, openId, onOpen, hidden = {}, hiddenFailed = {}, more, onMore }: BoardProps) {
  const host = useRef<HTMLElement>(null);
  const manage = useAuth((s) => s.can)("settings.manage");
  const one = board.lanes.length === 1;
  const busy = busyMachines(board);
  const few = Object.keys(board.tracks).length <= 3;      // 作業が少ない時は、列を畳まず、盤の高さを中身に合わせる
  return (
    <section className={`hb-board ${one ? "one" : ""} ${few && !one ? "few" : ""}`} ref={host} aria-label="機械と作業" data-testid="home-board">
      <div className="hb-axis"><span>{one ? "この機械" : "機械"}</span><span className="hb-ax-g" data-graph-col>{board.oldest != null && <span>{agoText(board.oldest, now)}</span>}</span><span className="hb-ax-now">いま</span></div>
      {board.lanes.map((lane) => {
        const m = lane.machine, open = openId === m.id, fold = !one && !few && !open && lane.tracks.length === 0;
        const worry = downWorry(m, busy, standby), extra = hidden[m.id] ?? 0, opened = Boolean(more?.has(m.id)), label = stateShort(m, worry), uses = m.state === "working" && !busy.has(m.id) ? m.uses.join("・") : "";
        const since = sinceText(m, now), model = modelLine(m), copy = m.role === "standby" && m.state !== "unreachable" ? standbyText(standby, now) : "";
        return (
          <div key={m.id} className={`hb-lane ${fold ? "fold" : ""}`} data-m={m.id} data-m-slot={lane.slot || undefined} data-state={m.state} data-mood={moodOf(m.state, m.rest)} data-worry={worry ? "1" : undefined} style={{ "--n": Math.max(lane.tracks.length + (extra || opened ? 0.6 : 0), 1) } as CSSProperties} data-testid="home-lane">
            <div className="hb-mhead">
              <button type="button" className="hb-mbtn" aria-expanded={open} onClick={() => onOpen(open ? null : m.id)} data-testid={`home-machine-${m.id}`}
                aria-label={`${m.name}（${label}）。押すと${open ? "閉じます" : "詳しい値を開きます"}`}>
                <span data-anchor={m.id} className="hb-mdraw"><MachineIcon shape={machineShape(m)} state={m.state} size={fold ? 28 : one ? 64 : 48} /></span>
                <span className="hb-mname">{m.name}{ROLE_LABEL[m.role] && <small>{ROLE_LABEL[m.role]}</small>}</span>
                <span className="hb-mstate"><i className="hb-dot" />{label}{fold && (uses || since) ? <span className="hb-since">{uses || since}</span> : null}</span>
              </button>
              {!fold && <div className="hb-mmeta">
                {since && <div className="hb-mline">{since}</div>}
                {uses && <div className="hb-mline hb-uses" data-testid="home-uses">{uses}</div>}
                {m.here ? <HereMeters m={m} /> : <Meters m={m} />}
                {model && <div className="hb-mline"><code>{model.id}</code>{model.rest ? `　${model.rest}` : ""}</div>}
                {copy && <div className="hb-mline">{copy}</div>}
              </div>}
              {!open && manage && canWake(m) && <WakeButton id={m.id} label={wakeAct(m)} className="hb-btn" />}
              {open && <MachineDetail m={m} standby={standby} now={now} full={false} />}
            </div>
            <div />
            <ul className="hb-tracks">
              {lane.tracks.map((id) => { const t = board.tracks[id]; return (
                <li key={id} className={`hb-trk ${rowClass(t)}`} data-t={id} data-testid="home-track">
                  <Link to={t.to} aria-label={rowLabel(t)}><HomeIcon name={KIND_ICON[t.kind] ?? "bolt"} className="hb-ic" /><span className="hb-tt"><b title={t.title}>{t.title}</b><Meta t={t} now={now} /></span><Right t={t} /></Link>
                </li>
              ); })}
              {(extra > 0 || opened) && <li className="hb-more-row"><More id={m.id} n={extra} failed={hiddenFailed[m.id]} open={opened} onMore={onMore} /></li>}
            </ul>
          </div>
        );
      })}
      {one && <BigTraces />}
      <PcGraph host={host} board={board} layoutKey={layoutKeyOf(board, openId)} />
    </section>
  );
}

export function MobileBoard({ board, standby, now, openId, onOpen, narrow, hidden = {}, hiddenFailed = {}, more, onMore }: BoardProps & { narrow: boolean }) {
  const host = useRef<HTMLElement>(null);
  const many = board.lanes.length > 1;
  const open = board.lanes.find((l) => l.machine.id === openId)?.machine;
  const name = Object.fromEntries(board.lanes.map((l) => [l.machine.id, l.machine.name]));
  const rail = laneColumns(board, narrow).rail;
  const busy = busyMachines(board);
  const idle = board.lanes.filter((l) => l.machine.state === "working" && !busy.has(l.machine.id) && l.machine.uses.length > 0);
  return (
    <section className="hb-mboard" ref={host} aria-label="機械と作業" data-testid="home-board" style={{ "--railw": `${rail}px` } as CSSProperties}>
      <div className={`hb-mtiles ${many ? "" : "one"} ${board.lanes.length >= 5 ? "dense" : ""}`} style={{ "--m-count": board.lanes.length } as CSSProperties} data-graph-col>
        {board.lanes.map((lane) => { const m = lane.machine; return (
          <button key={m.id} type="button" className="hb-mt" data-m-slot={lane.slot || undefined} data-state={m.state} data-mood={moodOf(m.state, m.rest)} aria-expanded={openId === m.id} onClick={() => onOpen(openId === m.id ? null : m.id)}
            data-worry={downWorry(m, busy, standby) ? "1" : undefined}
            data-testid={`home-machine-${m.id}`} aria-label={`${m.name}（${stateShort(m, downWorry(m, busy, standby))}）。押すと${openId === m.id ? "閉じます" : "詳しい値を開きます"}`}>
            <span data-anchor={m.id} className="hb-mdraw"><MachineIcon shape={machineShape(m)} state={m.state} size={many ? 34 : 44} /></span>
            <span className="hb-mname">{m.name}</span>
            <span className="hb-mstate"><i className="hb-dot" />{stateShort(m, downWorry(m, busy, standby))}</span>
            <span className="hb-bar">{m.here ? <HereBar m={m} /> : <b style={{ transform: `scaleX(${Math.min(1, tileLoad(m)).toFixed(2)})` }} />}</span>
          </button>
        ); })}
        {open && <div data-m-slot={board.lanes.find((l) => l.machine.id === open.id)?.slot || undefined}><MachineDetail m={open} standby={standby} now={now} full /></div>}
      </div>
      {idle.length > 0 && <ul className="hb-muses" data-testid="home-uses">{idle.map((l) => <li key={l.machine.id} data-m-slot={l.slot || undefined}><i className="hb-dot" /><b>{l.machine.name}</b><span>{l.machine.uses.join("・")}</span></li>)}</ul>}
      <div className="hb-mwork">
        {board.works.flatMap((w) => [w.id, ...w.parts]).map((id) => { const t = board.tracks[id]; return (
          <Link key={id} to={t.to} className={`hb-row ${rowClass(t)}`} data-t={id} data-testid="home-track" aria-label={rowLabel(t)}>
            <span className="hb-tt"><b>{t.title}</b><Meta t={t} now={now} machine={many ? name[t.machine] : ""} short /></span><Right t={t} />
          </Link>
        ); })}
      </div>
      {board.lanes.some((l) => hidden[l.machine.id] || more?.has(l.machine.id)) && <div className="hb-mmore">{board.lanes.map((l) => <More key={l.machine.id} id={l.machine.id} n={hidden[l.machine.id] ?? 0} failed={hiddenFailed[l.machine.id]} open={Boolean(more?.has(l.machine.id))} onMore={onMore} name={many ? l.machine.name : ""} />)}</div>}
      {!many && <BigTraces />}
      <MobileGraph host={host} board={board} layoutKey={layoutKeyOf(board, openId)} narrow={narrow} />
    </section>
  );
}
export { spanText };
