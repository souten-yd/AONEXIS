/** ホーム（docs/design-home-three-machines.md・見本 docs/ui-mock-home-machines/）。
 *  上から: ひとこと（待っている事）→ 盤（機械が列・作業が枝）→ 帯（AI・常駐・ニュース）。ここまでが、PC ではスクロールなしの 1 画面。
 *  細かい計器（GPU とモデル・システム・流れ・動いているもの・次の一手）は、ふだんは出さず、機械を開いた時かエキスパートで下に出す。
 *  スマホ（幅 639px まで）は、スクロールせずに全部が見える 1 画面（board/Dense.tsx）。帯とニュースのカードは、下の 1 行に畳む。
 *  データは要約 1 本（useHomeSummary）とメトリクスの WebSocket だけ。新しい取得は増やさない。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useHomeApprovalsSync } from "../../api/homeSummary";
import { ExpertSwitch, useExpert } from "../../components/ExpertSwitch";
import { PageHeader } from "../../components/PageHeader";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { countRender } from "../../lib/debugFlags";
import { useMetrics } from "../../stores";
import { ActivityCard } from "./ActivityCard";
import { AttentionCard } from "./AttentionCard";
import { MobileBoard, PcBoard } from "./board/Board";
import { Dense, DenseTodo } from "./board/Dense";
import { Fleet, Starts } from "./board/Fleet";
import { Lead, useLead } from "./board/Lead";
import { Strip } from "./board/Strip";
import { capBoard } from "./board/model";
import { useBoard, useMinute } from "./board/useBoard";
import { FlowCard } from "./FlowCard";
import { GpuCard } from "./GpuCard";
import { NewsCard } from "./NewsCard";
import { NextCard } from "./NextCard";
import { SystemCard } from "./SystemCard";
import { usePauseWhenHidden } from "./useHomeLive";
import "./home.css";
import "./board/board.css";
import "./board/dense.css";

/** PC の盤（機械が横の列）にする幅。それより狭い画面は、縦の枝。 */
export const BOARD_QUERY = "(min-width: 1024px)";
/** スマホの 1 画面（スクロールせずに全部が見える形。board/Dense.tsx）にする幅。 */
export const DENSE_QUERY = "(max-width: 639px)";

function LiveState() {
  const status = useMetrics((s) => s.status);
  return <span className="inline-flex items-center gap-1.5 text-[11px] text-zinc-500" data-testid="live-state"><i className={`cd-calm h-1.5 w-1.5 rounded-full ${status === "live" ? "bg-emerald-500 animate-pulse" : "bg-amber-500"}`} />{status === "live" ? "ライブ" : "接続中"}</span>;
}

/** 数字で始まる時だけ、前に空きを入れる（「機械は 3 分前の値」「作業は少し前の値」） */
const sp = (t: string) => (/^\d/.test(t) ? ` ${t}` : t);

export default function NewHomePage() {
  useEffect(() => countRender("NewHomePage"));
  useHomeApprovalsSync();           // 殻の承認の 30 秒ごとの取り直しを、ホームを開いている間は要約の値で代える
  const root = useRef<HTMLDivElement>(null);
  usePauseWhenHidden(root);         // 画面が隠れたら CSS の動きを全部止める
  const pc = useMediaQuery(BOARD_QUERY);
  const phone = useMediaQuery(DENSE_QUERY);
  const narrow = useMediaQuery("(max-width: 359px)");
  const expert = useExpert();
  const now = useMinute();
  const { board, standby, running, health, ready } = useBoard(now);
  const { lead, total, loaded } = useLead(board, running, standby, health);
  const notes = [health.behind ? { k: "miss", t: `新しい様子を読めていません（${health.behind}）` } : null,
    health.missMachines && !health.staleMachines ? { k: "miss", t: "機械の様子を読めませんでした" } : null, health.staleMachines ? { k: "stale", t: `機械は${sp(health.staleMachines)}` } : null,
    health.missWork ? { k: "miss", t: "作業の様子を読めませんでした" } : null, health.staleWork ? { k: "stale", t: `作業は${sp(health.staleWork)}` } : null,
    health.staleAttention ? { k: "stale", t: `要対応は${sp(health.staleAttention)}` } : null].filter((n): n is { k: string; t: string } => n !== null);
  const empty = Object.keys(board.tracks).length === 0;      // 作業が 1 つも無い時は、機械そのものを主役にする
  const [openId, setOpenId] = useState<string | null>(null);
  // 作業が多い時は、機械ごとに上限を決めて「ほか n」（押すとその機械だけ開く）。1 画面を大きく超えないため
  const [more, setMore] = useState<ReadonlySet<string>>(() => new Set());
  const count = Object.keys(board.tracks).length, lanesUsed = board.lanes.filter((l) => l.tracks.length).length;
  const cap = count <= (pc ? 9 : 10) ? 0 : pc ? Math.max(2, Math.floor(9 / Math.max(1, lanesUsed))) : Math.max(3, Math.floor(10 / Math.max(1, lanesUsed)));
  const capped = useMemo(() => (cap ? capBoard(board, cap, more) : { board, hidden: {} as Record<string, number>, failed: {} as Record<string, number> }), [board, cap, more]);
  const onMore = (id: string) => setMore((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const moreProps = { hidden: capped.hidden, hiddenFailed: capped.failed, more, onMore };
  const [listOpen, setListOpen] = useState(false);
  const here = board.lanes.find((l) => l.machine.here)?.machine.id ?? null;
  const showList = total > 0 && (expert || listOpen);      // 一覧は、待っている物がある時だけ（エキスパートはいつも開く）
  const showHere = expert || (!phone && openId !== null && openId === here);      // スマホの 1 画面では、開いた機械の計器はシートの中
  return (
    <div className="hm" ref={root} data-testid="new-home">
      <PageHeader title="Home" className="mb-0" actions={<><LiveState /><ExpertSwitch /></>} />
      <div className="hb" data-view={pc ? "pc" : phone ? "dense" : "mobile"} data-tone={lead.tone} data-machines={board.lanes.length} data-active={board.active ? "1" : "0"} data-empty={empty ? "1" : undefined} data-testid="home-grid">
        <Lead lead={lead} total={total} loaded={loaded} board={board} listOpen={listOpen} listBelow={phone && !showList && loaded} onToggleList={() => setListOpen((v) => !v)} />
        {notes.length > 0 && <p className="hb-health" data-testid="home-health">{notes.map((n) => <span key={n.t} data-kind={n.k}>{n.t}</span>)}</p>}
        {phone && !showList && loaded && <DenseTodo lead={lead} onToggleList={() => setListOpen((v) => !v)} />}
        {showList && <div className="hm-home hb-detail hb-list" data-state="attention" data-testid="home-attention-wrap"><AttentionCard /></div>}
        {!ready ? <section className="hb-skel" aria-hidden data-testid="home-skeleton"><i /><i /><i /></section>
          : phone ? <Dense board={board} standby={standby} now={now} running={running} expert={expert} stale={health.stale} openId={openId} onOpen={setOpenId} />
          : empty ? <Fleet board={board} standby={standby} now={now} openId={openId} onOpen={setOpenId} />
          : pc ? <PcBoard board={capped.board} standby={standby} now={now} openId={openId} onOpen={setOpenId} {...moreProps} />
          : <MobileBoard board={capped.board} standby={standby} now={now} openId={openId} onOpen={setOpenId} narrow={narrow} {...moreProps} />}
        {ready && pc && !empty && count <= 3 && <Starts />}
        {ready && (!phone || expert) && <Strip board={board} pc={pc} stale={health.stale} />}
        {(showHere || expert || (!pc && !phone)) && (
          <div className="hm-home hb-detail" data-state="attention" data-testid="home-detail">
            {showHere && <><GpuCard /><SystemCard /></>}
            {expert && <FlowCard />}
            {((!pc && !phone) || expert) && <NewsCard />}
            {expert && <ActivityCard />}
            {expert && <NextCard />}
          </div>
        )}
      </div>
    </div>
  );
}
