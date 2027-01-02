/** スマホの 1 画面のホーム（幅 639px まで。docs/design-home-three-machines.md「3. 置き方」）。スクロールせずに、
 *  待っている事 → 機械ごとの様子 → 動いている作業と分岐 → 始める入口 → 常駐とニュース が全部見える。
 *  - 高さは画面に合わせる: 作業の行は入るだけ出し、あふれた分は「ほか n」（押すと全部。その時だけスクロール）。
 *  - 作業が無い時は空の枠を出さない: 機械を横長の行に広げ、余った高さはニュースの見出しに使う。
 *  - 詳しい値は、機械を押すとシート（今ある MachineDetail と計器のカード）。ほかは今ある画面へ。
 *  値は要約とメトリクスの WebSocket だけ（新しい取得は無い）。言葉・数え方・部品は盤（Board.tsx・Strip.tsx・Fleet.tsx）と同じ物を使う。 */
import { useRef, useState, type CSSProperties } from "react";
import { Link } from "react-router-dom";
import { selectCloud, selectNews, selectRuntimes, useAttentionSelect, useHomeSummary, type HomeNotice } from "../../../api/homeSummary";
import { DEFAULT_PREFS, relativeTime, useNewsAction } from "../../../api/news";
import { BottomSheet } from "../../../components/ui";
import { useAuth, useMetrics } from "../../../stores";
import { machineShape } from "../../machines/colors";
import { MachineIcon } from "../../machines/MachineIcon";
import { WakeButton } from "../../machines/MachineParts";
import { ArticleLink } from "../../news/ArticleLink";
import { digestSummary, NewsTelop } from "../../news/NewsHomeCard";
import { newsRootProps } from "../../news/newsTheme";
import { GpuCard } from "../GpuCard";
import { HomeIcon } from "../icons";
import { Headline } from "../NewsCard";
import { SystemCard } from "../SystemCard";
import { useRowsFit } from "../useHomeLive";
import { HereMeters, MachineDetail, Meta, Meters, Right, rowClass, rowLabel, standbyText } from "./Board";
import { Starts } from "./Fleet";
import { noticeAct } from "./Lead";
import { moodOf } from "../../machines/mood";
import { wakeAct, busyMachines, canWake, downWorry, pickRows, ROLE_LABEL, sinceText, stateShort, stateText, type Board, type HomeMachine, type HomeStandby, type Lane, type LeadView } from "./model";
import { aiRows, Old, Pips, useAppsState } from "./Strip";

const ROW = 44;
const isUp = (m: HomeMachine) => m.state === "ready" || m.state === "working" || m.state === "gaming";
const deg = (v: number | null | undefined) => (v == null ? "" : `${Math.round(v)}°C`);

/** この機械の温度（メトリクスの WebSocket。GPU が無ければ CPU） */
function HereTemp({ fallback }: { fallback: string }) {
  const t = useMetrics((s) => s.latest?.gpu?.temperature_c ?? s.latest?.cpu.temperature_c);
  return <>{deg(t) || fallback}</>;
}

/** 待っている事のうち、ひとことに出ていない物（最大 4 つ。2 列）。多い時・一覧でしか出来ない事（閉じる）がある時は、最後の枠が一覧の開け閉め。 */
export function DenseTodo({ lead, onToggleList }: { lead: LeadView; onToggleList: () => void }) {
  const data = useHomeSummary(useAttentionSelect()).data;
  const items = (data?.items ?? []).filter((n) => n.title !== lead.ask);
  const toggle = Boolean(lead.list) || items.length > 4;
  if (!items.length && !toggle) return null;
  const shown = items.slice(0, toggle ? 3 : 4), rest = (data?.total ?? items.length) - (data?.items.length ?? 0) + items.length - shown.length;
  const kind = (n: HomeNotice) => (n.key.startsWith("approval:") ? "許可" : n.level === "error" ? "エラー" : n.level === "info" ? "情報" : "注意");
  return (
    <ul className="hd-todo" aria-label="待っている事" data-testid="home-todo">
      {shown.map((n) => <li key={n.key}><Link to={n.to} className="hd-chip" data-level={n.level} aria-label={`${kind(n)}: ${n.title}（${noticeAct(n)}）`}>
        <span className="hd-lv"><HomeIcon name={n.level === "error" ? "close" : "alert"} strokeWidth={2.4} />{kind(n)}</span><b>{n.title}</b></Link></li>)}
      {toggle && <li><button type="button" className="hd-chip more" onClick={onToggleList} data-testid="home-status-list" aria-expanded={false}>{rest > 0 ? `ほか ${rest} 件` : "一覧で見る"}<HomeIcon name="chev" /></button></li>}
    </ul>
  );
}

interface TileProps { lane: Lane; worry: boolean; now: number; wide: boolean; onOpen: (id: string) => void; /** 動いているのに、盤に作業が無い（何に使われているかを出す） */ idle: boolean; /** 控えの写しの様子 */ copy: string; model: { id: string; more: number; tps: number; slots: string } | null }
/** 機械 1 台: 名前・様子・温度・GPU とメモリ・載っているモデルと速さ。押すとシート。wide = 作業が無い時の横長の行（CPU も・その場で起こせる）。 */
function Tile({ lane, worry, now, wide, onOpen, idle, copy, model }: TileProps) {
  const m = lane.machine, up = isUp(m), label = wide ? stateText(m, worry) : stateShort(m, worry), since = sinceText(m, now);
  const manage = useAuth((s) => s.can)("settings.manage");
  const temp = deg(m.gpu?.temp);
  // 何に使われているか: 動いているのに作業の行が無い機械では必ず出す（横長の行では、いつも）
  const uses = (wide || idle) && m.uses.length ? m.uses.join("・") : "";
  // 小さな 1 行: いつから・心配な時の訳・写しの時刻（横長の行だけ）
  const note = [!up ? since || (worry ? m.reason : "") : since, wide ? copy : ""].filter(Boolean).join("　");
  return (
    <div className="hd-tile" data-m-slot={lane.slot || undefined} data-state={m.state} data-mood={moodOf(m.state, m.rest)} data-worry={worry ? "1" : undefined}>
      <button type="button" className="hd-t-main" aria-haspopup="dialog" onClick={() => onOpen(m.id)} data-testid={`home-machine-${m.id}`} aria-label={`${m.name}（${label}）。押すと詳しい値を開きます`}>
        <span className="hd-t-ico"><MachineIcon shape={machineShape(m)} state={m.state} size={wide ? 40 : 24} /></span>
        <span className="hd-t-name hb-mname">{m.name}{wide && ROLE_LABEL[m.role] && <small>{ROLE_LABEL[m.role]}</small>}</span>
        <span className="hd-t-state hb-mstate"><i className="hb-dot" /><span>{label}</span>{up && <span className="hd-t-temp num">{m.here ? <HereTemp fallback={temp} /> : temp}</span>}</span>
        {up && <span className="hd-t-meters">{m.here ? <HereMeters m={m} full={wide} /> : <Meters m={m} full={wide} />}</span>}
        {model && <span className="hd-t-model"><code title={model.id}>{model.id}</code>{model.more > 0 && <span className="num">+{model.more}</span>}</span>}
        {model && (model.tps > 0 || model.slots) && <span className="hd-t-tps num">{model.tps > 0 && <span>{model.tps} tok/s</span>}{model.slots && <span className="hd-t-slots">{model.slots}</span>}</span>}
        {uses && <span className="hd-t-note uses" data-testid="home-uses">{uses}</span>}
        {note && <span className="hd-t-note">{note}</span>}
      </button>
      {wide && manage && canWake(m) && <WakeButton id={m.id} label={wakeAct(m)} className="hb-btn" />}
    </div>
  );
}

function Work({ board, now, running, fit }: { board: Board; now: number; running: number; fit: boolean }) {
  const cloud = useHomeSummary(selectCloud).data?.running?.length ?? 0;      // 機械の外の AI で、いま実行中の数
  const list = useRef<HTMLDivElement>(null);
  const [all, setAll] = useState(false);
  const open = all || !fit;
  const n = useRowsFit(list, ROW, !open);
  const total = board.works.reduce((c, w) => c + 1 + w.parts.length, 0);
  const pick = open ? { ids: board.works.flatMap((w) => [w.id, ...w.parts]), hidden: 0, failed: 0 } : pickRows(board, n);
  const many = board.lanes.length > 1;
  const name = Object.fromEntries(board.lanes.map((l) => [l.machine.id, l.machine.name])), slot = Object.fromEntries(board.lanes.map((l) => [l.machine.id, l.slot]));
  const tracks = Object.values(board.tracks), tops = tracks.filter((t) => !t.part);
  const count = (status: string) => tops.filter((t) => t.status === status).length;
  const asks = tracks.filter((t) => t.status === "waiting" && !(t.trunk && tracks.some((p) => p.part && p.work === t.id && p.status === "waiting"))).length;
  const counts: [string, number, string?][] = [["進行", Math.max(running, count("running"))], ["待機", count("queued")], ["質問", asks, "wait"], ["失敗", tracks.filter((t) => t.status === "failed").length, "bad"], ["入力待ち", count("idle")],
    ["完了", board.active ? 0 : count("done")], ["外の AI", cloud]];
  return (
    <section className="hd-work" data-all={open ? "1" : undefined} aria-label="作業">
      <header className="hd-cap">
        <h3>作業</h3>
        <span className="hd-counts num" data-testid="home-work-counts">{counts.filter(([, c]) => c > 0).map(([k, c, tone]) => <span key={k} data-tone={tone} data-testid={k === "外の AI" ? "home-cloud-running" : undefined}>{k} <b>{c}</b></span>)}</span>
        {fit && total > n && <button type="button" className="hd-more" aria-expanded={all} onClick={() => setAll((v) => !v)} data-testid="home-more">{all ? "畳む" : `ほか ${pick.hidden}${pick.failed ? `（失敗 ${pick.failed}）` : ""}`}<HomeIcon name="chev" /></button>}
      </header>
      <div className="hd-rows" ref={list}>
        {pick.ids.map((id) => { const t = board.tracks[id]; return (
          <Link key={id} to={t.to} className={`hd-row ${rowClass(t)} ${t.part ? "part" : ""}`} data-m-slot={slot[t.machine] || undefined} data-t={id} data-testid="home-track" aria-label={rowLabel(t)}>
            <span className="hb-tt"><b>{t.title}</b><Meta t={t} now={now} machine={many ? name[t.machine] : ""} short /></span><Right t={t} />
          </Link>
        ); })}
      </div>
    </section>
  );
}

/** 下の行: 常駐と Add-on（落ちた物は名前で）・ニュース（流れる 1 行）。roomy = 作業が無い時。余った高さに見出しを入れるだけ並べる。 */
function Foot({ roomy, telop, stale }: { roomy: boolean; telop: boolean; stale: string[] }) {
  const a = useAppsState();
  const news = useHomeSummary(selectNews).data;
  const act = useNewsAction();
  const list = useRef<HTMLUListElement>(null);
  const n = useRowsFit(list, ROW, roomy);
  const items = (news?.items ?? []).filter((i) => !i.state.hide);
  const bad = a.known ? a.bad : [];
  // 流れる 1 行は、まとめがあればまとめ、無ければ見出し。見出しを上に並べている時（roomy）に、同じ見出しを下でも流さない
  const digest = digestSummary([news?.digests.daily]);
  const line = telop && Boolean(news) && (Boolean(digest) || !roomy || items.length === 0);
  return (
    <section className="hd-foot" data-roomy={roomy ? "1" : undefined} aria-label="常駐とニュース" data-testid="home-foot">
      {roomy && items.length > 0 && <>
        <header className="hd-cap"><h3>ニュース<Old on={stale.includes("news")} /></h3>{!line && <Link to="/news" className="hd-more go">開く<HomeIcon name="chev" /></Link>}</header>
        <ul className="hd-heads" ref={list} data-testid="home-heads">
          {items.slice(0, Math.min(n, 6)).map((i) => <li key={i.id}><ArticleLink item={i} className="hd-head" onOpen={() => act.mutate({ id: i.id, action: "open" })}><b><Headline item={i} /></b><span className="num">{i.source}　{relativeTime(i.published_at)}</span></ArticleLink></li>)}
        </ul>
      </>}
      <div className="hd-bar">
        {a.known ? <Link to={bad[0]?.to ?? "/addons"} className="hd-cell hd-apps" data-bad={bad.length ? "1" : undefined} data-testid="home-apps" aria-label={`常駐と Add-on: ${bad.length ? `${bad[0].name} が止まりました。` : ""}${a.text}`}>
          <span className="hd-k">常駐と Add-on<Old on={stale.includes("apps") || stale.includes("addons")} /><Pips ok={a.ok} bad={bad} /></span>
          {bad.length ? <span className="hd-v bad" data-testid="home-app-failed"><HomeIcon name="alert" strokeWidth={2.2} />{bad[0].name} が止まりました{bad.length > 1 ? `　ほか ${bad.length - 1}` : ""}</span>
            : <span className="hd-v">{a.text}{a.others ? `　${a.others}` : ""}</span>}
        </Link> : a.lost ? <span className="hd-cell hd-apps" data-testid="home-apps" data-lost="1"><span className="hd-k">常駐と Add-on</span><span className="hd-v">読めませんでした</span></span> : null}
        {line && <Link to="/news" className="hd-cell hd-news hm-news" data-testid="home-news-line" aria-label="ニュースを開く">
          <span className="hd-k">{digest?.label ?? "ニュース"}<Old on={stale.includes("news")} /><HomeIcon name="chev" /></span>
          <span {...newsRootProps({ ...DEFAULT_PREFS.display, design: "text" })} className="nw nwh"><NewsTelop pauseMs={2500} /></span>
          <span className="hd-v hd-news-none">{items[0] ? <Headline item={items[0]} /> : "まだ記事がありません"}</span>
        </Link>}
      </div>
    </section>
  );
}

export interface DenseProps { board: Board; standby: HomeStandby | null; now: number; running: number; expert: boolean; stale: string[]; openId: string | null; onOpen: (id: string | null) => void }

export function Dense({ board, standby, now, running, expert, stale, openId, onOpen }: DenseProps) {
  const rt = useHomeSummary(selectRuntimes).data;
  const busy = busyMachines(board);
  const empty = Object.keys(board.tracks).length === 0;
  const ai = aiRows(board, rt);
  const modelOf = (id: string) => { const rows = ai.filter((r) => r.machine === id); return rows[0] ? { id: rows[0].id, more: rows.length - 1, tps: rows[0].tps, slots: rows[0].slots } : null; };
  const open = board.lanes.find((l) => l.machine.id === openId);
  const count = board.lanes.length;
  return <>
    <section className="hd-board" data-empty={empty ? "1" : undefined} aria-label="機械と作業" data-testid="home-board">
      <div className="hd-machines" data-layout={empty ? "rows" : count >= 4 ? "grid" : "cols"} style={{ "--m-count": count } as CSSProperties} data-testid="home-tiles">
        {board.lanes.map((l) => { const m = l.machine; return <Tile key={m.id} lane={l} worry={downWorry(m, busy, standby)} now={now} wide={empty} onOpen={onOpen} model={modelOf(m.id)}
          idle={m.state === "working" && !busy.has(m.id)} copy={m.role === "standby" && m.state !== "unreachable" ? standbyText(standby, now) : ""} />; })}
      </div>
      {!empty && <Work board={board} now={now} running={running} fit={!expert} />}
    </section>
    <Starts dense />
    <Foot roomy={empty && !expert} telop={!expert} stale={stale} />
    {open && <BottomSheet title={open.machine.name} onClose={() => onOpen(null)}>
      <div className="hm hd-sheet" data-m-slot={open.slot || undefined} data-state={open.machine.state}>
        <MachineDetail m={open.machine} standby={standby} now={now} full />
        {open.machine.here && !expert && <div className="hm-home hb-detail" data-state="attention"><GpuCard /><SystemCard /></div>}
      </div>
    </BottomSheet>}
  </>;
}
