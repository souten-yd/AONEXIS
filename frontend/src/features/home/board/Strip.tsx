/** 盤の下の帯（枠で囲まず線で分ける）: AI（どの機械のどのモデルか・速さ・並列・文脈・外部の AI の実行中と残高）・常駐アプリと Add-on（落ちた物だけ目立つ）・
 *  ニュースの先頭（PC。スマホは下のニュースのカード）・この機械の線（広い PC）。値は要約とメトリクスの WebSocket だけ。 */
import { Link } from "react-router-dom";
import { selectHealth, selectAddons, selectApps, selectCloud, selectNews, selectRuntimes, useHomeSummary, type HomeSections } from "../../../api/homeSummary";
import { relativeTime, useNewsAction } from "../../../api/news";
import { useIsMac } from "../../../api/hooks";
import { useExpert } from "../../../components/ExpertSwitch";
import { formatBps } from "../../../lib/format";
import { useMetrics } from "../../../stores";
import { ArticleLink } from "../../news/ArticleLink";
import { machineColor } from "../../machines/colors";
import { Headline } from "../NewsCard";
import type { Board } from "./model";

const GB = 1024 ** 3;
const ADDON_BAD = (state: string) => !["healthy", "enabling", "setup_required", "degraded", "installed_disabled"].includes(state);
/** 区画が前の値の時の小さい印 */
export const Old = ({ on }: { on: boolean }) => (on ? <small className="hb-old" data-testid="home-old">前の値</small> : null);

/** どの機械にどのモデルが載っているか（帯の AI と、スマホの機械の板が同じ行を使う）。この機械は、手元のモデルの細かい値（速さ・並列・文脈）。 */
export function aiRows(board: Board, rt: HomeSections["runtimes"]) {
  const many = board.lanes.length > 1;
  const local = rt?.endpoints ?? [];
  const hereLane = board.lanes.find((l) => l.machine.here);
  const here = local.map((e) => ({ key: `e:${e.id}`, id: e.running_alias, machine: hereLane?.machine.id ?? "", slot: hereLane?.slot, at: many ? hereLane?.machine.name ?? "" : "",
    tps: e.busy > 0 && (e.tokens_per_second || e.tokens_per_second_single) ? Math.round(e.tokens_per_second || e.tokens_per_second_single) : 0, slots: `並列 ${e.busy}/${e.slots}`,
    ctx: e.ctx_total ? `文脈 ${Math.round((e.timed_by_controldeck ? e.ctx_active ?? e.ctx_used : e.ctx_used) / 1024)}k/${Math.round(e.ctx_total / 1024)}k` : "" }));
  const others = board.lanes.filter((l) => !l.machine.here || !local.length).flatMap((l) => l.machine.models.map((x) => ({ key: `${l.machine.id}:${x.id}`, id: x.id, machine: l.machine.id, slot: l.slot, at: many ? l.machine.name : "",
    tps: x.tps ? Math.round(x.tps) : 0, slots: l.machine.slots.total ? `並列 ${l.machine.slots.busy}/${l.machine.slots.total}` : "", ctx: "" })));
  return [...here, ...others].map((r) => ({ ...r, right: [r.tps ? `${r.tps} tok/s` : "", r.slots, r.ctx].filter(Boolean).join("　") }));
}

function AiCell({ board, stale }: { board: Board; stale: string[] }) {
  const expert = useExpert();
  const rt = useHomeSummary(selectRuntimes).data;
  const cloud = useHomeSummary(selectCloud).data;
  const failed = rt?.failed ?? [];
  const rows = aiRows(board, rt);
  const account = cloud?.account && cloud.account.supported ? cloud.account : null;
  const last = rt?.last_local;
  const lostAi = useHomeSummary(selectHealth).data?.errors.includes("runtimes") ?? false;
  return (
    <div className="hb-cell" data-testid="home-ai">
      <div className="hb-cap"><span>AI<Old on={stale.includes("runtimes") || stale.includes("cloud")} /></span><span><Link to="/settings/ai-map">早見表 ›</Link><Link to="/models?tab=llm">モデル ›</Link></span></div>
      <ul className="hb-rows">
        {rows.slice(0, 4).map((r) => <li key={r.key}><span><i className="hb-mdot" style={{ background: machineColor(r.slot) }} /><code>{r.id}</code>{r.at && <span className="at">{r.at}</span>}</span><span className="r num">{r.right}</span></li>)}
        {failed.slice(0, 1).map((f) => <li key={`f:${f.alias}`} className="bad"><span>{f.alias} の起動に失敗{failed.length > 1 ? `　ほか ${failed.length - 1}` : ""}</span><Link className="r" to="/models?tab=llm">開く ›</Link></li>)}
        {lostAi && <li className="quiet" data-lost="1"><span>モデルの様子を読めませんでした</span></li>}
        {!lostAi && rows.length === 0 && failed.length === 0 && <li className="quiet"><span>{last ? <>最後は <code>{last.running_alias}</code>。呼ばれると載ります</> : "モデルは載っていません"}</span></li>}
        {(cloud?.running?.length ?? 0) > 0 && <li data-testid="home-cloud-running"><span>{cloud!.running[0].provider === "openrouter" ? "OpenRouter" : cloud!.running[0].provider}<span className="at">{cloud!.running[0].caller_label || cloud!.running[0].caller}</span></span><span className="r num">実行中 {cloud!.running.length}</span></li>}
        {expert && account?.balance != null && <li data-testid="home-cloud-balance"><span>OpenRouter の残高</span><span className="r num">${account.balance.toFixed(2)}</span></li>}
      </ul>
    </div>
  );
}

/** 読めなかった区画: その場所だけに出す（全体は止めない） */
const Lost = ({ title, testId }: { title: string; testId: string }) => <div className="hb-cell" data-testid={testId} data-lost="1"><div className="hb-cap"><span>{title}</span></div><ul className="hb-rows"><li className="quiet"><span>読めませんでした</span></li></ul></div>;

/** 常駐アプリと Add-on の様子（帯と、スマホの 1 画面の下の行が同じ数え方を使う）。
 *  動いていると言えるのは、動いているアプリ（不調を除く）と healthy の Add-on だけ。設定待ち・不調・切は分けて数える。 */
export function useAppsState() {
  const apps = useHomeSummary(selectApps).data;
  const addons = useHomeSummary(selectAddons).data;
  const lost = useHomeSummary(selectHealth).data?.errors.some((e) => e === "apps" || e === "addons") ?? false;
  if (!apps && !addons) return { known: false as const, lost };
  const failedApps = (apps?.items ?? []).filter((a) => a.status === "FAILED");
  const badAddons = (addons?.items ?? []).filter((a) => ADDON_BAD(a.state));
  const list = addons?.items ?? [];
  const setup = list.filter((a) => a.state === "setup_required").length, off = list.filter((a) => a.state === "installed_disabled").length;
  const weak = list.filter((a) => a.state === "degraded").length + ((apps as { degraded?: number } | undefined)?.degraded ?? 0);
  const ok = Math.max(0, (apps?.running ?? 0) - ((apps as { degraded?: number } | undefined)?.degraded ?? 0)) + list.filter((a) => a.state === "healthy" || a.state === "enabling").length;
  const others = [setup ? `設定待ち ${setup}` : "", weak ? `不調 ${weak}` : "", off ? `切 ${off}` : ""].filter(Boolean).join("・");
  const bad = [...failedApps.map((a) => ({ key: `a${a.id}`, name: a.name, to: `/logs?app=${a.id}&stream=stderr` })), ...badAddons.map((a) => ({ key: `d${a.id}`, name: a.name, to: "/addons" }))];
  const text = ok === 0 ? "動いている物はありません" : bad.length ? `ほか ${ok} 個は動いています` : others ? `${ok} 個が動いています` : "すべて動いています";
  const counts = [apps ? `アプリ ${apps.running}` : "", addons?.items.length ? `Add-on ${addons.items.length}` : ""].filter(Boolean).join("・");
  return { known: true as const, lost, ok, bad, others, text, counts };
}
/** 動いている数の点（落ちた物は形の違う赤い点） */
export const Pips = ({ ok, bad }: { ok: number; bad: { key: string }[] }) => <span className="hb-pips" aria-hidden>{Array.from({ length: Math.min(ok, 12) }, (_, i) => <i key={i} />)}{bad.map((b) => <i key={b.key} className="bad" />)}</span>;

function AppsCell({ stale }: { stale: string[] }) {
  const a = useAppsState();
  if (!a.known) return a.lost ? <Lost title="常駐と Add-on" testId="home-apps" /> : null;
  const { bad } = a;
  return (
    <div className="hb-cell" data-testid="home-apps">
      <div className="hb-cap"><span>常駐と Add-on<Old on={stale.includes("apps") || stale.includes("addons")} /></span><span><Link to="/apps">アプリ ›</Link></span></div>
      <ul className="hb-rows">
        {bad.slice(0, 2).map((b, i) => <li key={b.key} className="bad" data-testid="home-app-failed"><span>{b.name} が止まりました{i === 1 && bad.length > 2 ? `　ほか ${bad.length - 2}` : ""}</span><Link className="r" to={b.to}>開く ›</Link></li>)}
        <li><span><Pips ok={a.ok} bad={bad} />{a.text}</span></li>
        {a.others && <li className="quiet" data-testid="home-apps-others"><span>{a.others}</span></li>}
        <li className="quiet"><span>{a.counts}</span></li>
      </ul>
    </div>
  );
}

function NewsCell({ stale }: { stale: string[] }) {
  const news = useHomeSummary(selectNews).data;
  const act = useNewsAction();
  const items = (news?.items ?? []).filter((i) => !i.state.hide).slice(0, 3);
  const lost = useHomeSummary(selectHealth).data?.errors.includes("news");
  if (!news) return lost ? <Lost title="ニュース" testId="home-news-brief" /> : null;
  return (
    <div className="hb-cell hb-news" data-testid="home-news-brief">
      <div className="hb-cap"><span>ニュース<Old on={stale.includes("news")} /></span><span><Link to="/news">開く ›</Link></span></div>
      <ul className="hb-rows">
        {items.map((i, n) => <li key={i.id}><span className={n === 0 ? "first" : ""}><ArticleLink item={i} onOpen={() => act.mutate({ id: i.id, action: "open" })}><Headline item={i} /></ArticleLink></span><span className="r num">{relativeTime(i.published_at)}</span></li>)}
        {items.length === 0 && <li className="quiet"><span>まだ記事がありません</span></li>}
      </ul>
    </div>
  );
}

function LinesCell({ name }: { name: string }) {
  const m = useMetrics((s) => s.latest);
  const mac = useIsMac();
  if (!m) return null;
  const p = m.power;
  const watts = p ? (p.available && p.output_power_w != null ? p.output_power_w : p.total_watts_estimated) : null;
  return (
    <div className="hb-cell hb-x4" data-testid="home-lines">
      <div className="hb-cap"><span>{name}</span><span><Link to="/system">システム ›</Link></span></div>
      <ul className="hb-rows">
        <li><span>通信</span><span className="r num">↓ {formatBps(m.io.net_rx_bps)}　↑ {formatBps(m.io.net_tx_bps)}</span></li>
        <li><span>ディスク</span><span className="r num">読 {formatBps(m.io.disk_read_bps)}　書 {formatBps(m.io.disk_write_bps)}</span></li>
        {!mac && watts != null ? <li><span>電力</span><span className="r num">{Math.round(watts)} W{p?.today_cost_yen != null ? `　今日 約 ${Math.round(p.today_cost_yen)} 円` : ""}</span></li>
          : <li><span>メモリ</span><span className="r num">{Math.round(m.memory.used / GB)}/{Math.round(m.memory.total / GB)} GB</span></li>}
      </ul>
    </div>
  );
}

export function Strip({ board, pc, stale = [] }: { board: Board; pc: boolean; stale?: string[] }) {
  const here = board.lanes.find((l) => l.machine.here)?.machine.name ?? "この機械";
  return (
    <section className="hb-strip" aria-label="AI・常駐・ニュース" data-testid="home-strip">
      <AiCell board={board} stale={stale} />
      <AppsCell stale={stale} />
      {pc && <NewsCell stale={stale} />}
      {pc && <LinesCell name={here} />}
    </section>
  );
}
