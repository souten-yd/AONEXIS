/** News の「Noesis の窓」の区画: つながりの札・今週の流れ（分野ごと）・変化と食い違い・検索の結果（出どころの札）・地図の入れ物。
 *  既定に出すのは毎回使うものと要対応の印だけ。経路の数字・孤立した点・描画の時間はエキスパートの中。 */
import { lazy, Suspense, useEffect, useState, type CSSProperties } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../../../api/client";
import { BottomSheet } from "../../../components/ui";
import { useExpert } from "../../../components/ExpertSwitch";
import { relativeTime } from "../../../api/news";
import { noesisUrl, noesisUsable, THING_COLOR, THING_LABEL, REL_LABEL, useNoesisMap, useNoesisSearch, useNoesisToday, useNoesisWatch,
  type ChangeLine, type NoesisStatus, type NoesisWatch, type TodayField, type WatchThing } from "../../../api/newsNoesis";
import { day, OpenInNoesis, ThingChip, useNoesisOpen } from "./Sheets";
import type { MapPick, MapPreset, MapStat } from "./MapCanvas";

const MapCanvas = lazy(() => import("./MapCanvas"));
const Chev = () => <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="m9 6 6 6-6 6" /></svg>;
const failText = (reason: string, message: string) => (reason === "unreachable" ? "Noesis に届きません。つながると、ここに戻ります。" : message);

/* ---- つながりの札と、その中身 ---- */
export function NoesisChip({ status }: { status?: NoesisStatus }) {
  const [open, setOpen] = useState(false);
  const expert = useExpert();
  if (!status) return null;
  if (status.state === "off") return <Link to="/settings/news?tab=hub" className="nn-chip" data-state="off" data-testid="noesis-chip" title={status.detail}><i /><span>Noesis 未接続</span></Link>;
  const text = status.state === "ok" ? `Noesis・${status.read_role || "接続"}` : status.label;
  return (
    <>
      <button type="button" className="nn-chip" data-state={status.state} data-testid="noesis-chip" aria-haspopup="dialog" onClick={() => setOpen(true)} title={status.detail}><i /><span>{text}</span></button>
      {open && (
        <BottomSheet title="Noesis とのつながり" onClose={() => setOpen(false)}>
          <div className="nn-sheet" data-testid="noesis-links">
            <p>{status.detail}</p>
            <div className="nn-rows">
              {status.links.map((l) => (
                <div key={l.id} className="nn-row">
                  <span className="nn-tag">{l.role}</span>
                  <b style={{ fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{l.name}</b>
                  <span className={`nn-tag ${l.reachable === false ? "warn" : l.reads_first ? "acc" : ""}`}>{l.reachable === false ? "届かない" : l.reads_first ? "ここから読む" : l.is_primary ? "ここへ書く" : "待機"}</span>
                  <small>
                    {[l.machine, l.is_local ? "この機械" : "", l.lag !== null ? `遅れ ${l.lag.toLocaleString()} 件` : "", l.slow ? "続けて遅い" : "", expert && l.last_ms !== null ? `直近 ${Math.round(l.last_ms)} ms` : "", expert ? l.url : ""].filter(Boolean).join(" ・ ")}
                  </small>
                </div>
              ))}
            </div>
            {status.last_sync_at && <p className="nn-muted">記事の同期: {relativeTime(status.last_sync_at)}{status.sync_error && `（直近の失敗: ${status.sync_error}）`}</p>}
            <div className="nn-acts">
              <OpenInNoesis href={noesisUrl(status.open_url, "home")} label="Noesis を開く" />
              <Link to="/settings/news?tab=hub" className="nn-btn">つなぎ先の設定</Link>
            </div>
          </div>
        </BottomSheet>
      )}
    </>
  );
}

/** 要対応のときだけ出る 1 行（届かない・写しが遅れている・遅い・確認待ち）。未接続は、今日の先頭に控えめな案内を 1 行。 */
export function NoesisBand({ status, showOff }: { status?: NoesisStatus; showOff: boolean }) {
  if (!status || status.state === "ok" || (status.state === "off" && !showOff)) return null;
  return (
    <div className="nn-band" data-state={status.state} data-testid="noesis-band" role="status">
      <p><b>{status.label}</b>　{status.detail}</p>
      {(status.state === "off" || status.state === "unverified") && <Link to="/settings/news?tab=hub" className="nn-link">設定へ</Link>}
    </div>
  );
}

/* ---- 今日: 変化と食い違いの 1 行・分野ごとの今週の流れ ---- */
function FieldCard({ field, index }: { field: TodayField; index: number }) {
  const open = useNoesisOpen();
  const [more, setMore] = useState(false);
  return (
    <article className="nn-card nn-field" data-open={more} data-testid="noesis-field" style={{ "--c": field.color || undefined, "--i": index } as CSSProperties}>
      <h3>{field.name}</h3>
      {field.flow && <p className="nn-flow" onClick={() => setMore((v) => !v)}>{field.flow}</p>}
      <div className="nn-heads">
        {field.cards.map((c) => (
          <div key={c.key || c.headline}>
            <button type="button" className="nn-head" disabled={!c.article_id || !open} onClick={() => c.article_id && open?.article(c.article_id)}>
              <span>{c.headline}</span>
              <small className="num">{c.n_sources > 1 ? `${c.n_sources} 社` : c.source}</small>
            </button>
            {c.things.length > 0 && <div className="nn-chips" style={{ margin: "0 0 6px" }}>{c.things.slice(0, 3).map((t) => <ThingChip key={t.id} thing={t} onClick={open ? () => open.thing(t.id) : undefined} />)}</div>}
          </div>
        ))}
      </div>
    </article>
  );
}

/** part: pulse＝変化と食い違いの 1 行（今日の先頭）・week＝分野ごとの今週の流れ（今日の要点の次）。 */
export function TodayPanel({ part, status, onChanges }: { part: "pulse" | "week"; status?: NoesisStatus; onChanges: () => void }) {
  const on = noesisUsable(status);
  const today = useNoesisToday(on);
  const watch = useNoesisWatch(on);
  const [all, setAll] = useState(false);
  if (!on) return null;
  const w = watch.data?.ok ? watch.data : null;
  const moved = w ? w.things.filter((t) => !t.quiet || t.n_conflicts > 0) : [];
  if (part === "pulse") return (
    <>
      {w && w.n_things > 0 && (
        <button type="button" className="nn-pulse" data-warn={w.n_conflicts > 0} data-testid="noesis-pulse" onClick={onChanges}>
          <strong>{moved.length === 0 ? `見張り ${w.n_things} 件は変化なし` : [w.n_changed ? `変化 ${w.n_changed} 件` : "", w.n_conflicts ? `食い違い ${w.n_conflicts} 組` : ""].filter(Boolean).join("・")}</strong>
          <span className="nn-things">{moved.slice(0, 6).map((t) => <span key={t.id} className="nn-thing" style={{ "--c": THING_COLOR[t.type] ?? THING_COLOR.other } as CSSProperties}>{t.name}</span>)}</span>
          <Chev />
        </button>
      )}
    </>
  );
  return (
    <div data-testid="noesis-today">
      {today.isLoading ? <div className="nn-skel nn-sec" aria-busy="true" aria-label="読み込み中" /> : today.data?.ok && today.data.fields.length > 0 ? (
        <section className="nn-sec" aria-labelledby="nn-week">
          <div className="nn-h">
            <h2 id="nn-week">今週の流れ</h2>
            <span className="nn-origin">Noesis</span>
            <a className="nn-link" href={noesisUrl(status!.open_url, "home")} target="_blank" rel="noopener noreferrer">Noesis で見る</a>
          </div>
          <div className="nn-fields" data-all={all} data-testid="noesis-fields">{today.data.fields.map((f, i) => <FieldCard key={f.id} field={f} index={i} />)}</div>
          {today.data.fields.length > 3 && <button type="button" className="nn-link nn-more" aria-expanded={all} onClick={() => setAll((v) => !v)}>{all ? "分野をたたむ" : `ほかの分野 ${today.data.fields.length - 3} 件`}</button>}
        </section>
      ) : today.data && !today.data.ok && status?.state === "ok" ? <p className="nn-muted nn-sec" role="status">{failText(today.data.reason, today.data.message)}</p> : null}
    </div>
  );
}

/* ---- 変化と食い違い（見張りの物） ---- */
const LINE_LABEL: Record<ChangeLine["kind"], [string, string]> = { point: ["変化点", "acc"], metric: ["数値", "acc"], version: ["版", "ok"], claim: ["主張", ""], relation: ["関係", ""], event: ["出来事", ""] };

function WatchCard({ thing, index }: { thing: WatchThing; index: number }) {
  const open = useNoesisOpen();
  return (
    <article className="nn-card" data-testid="noesis-watch-thing" data-conflicts={thing.n_conflicts} style={{ "--i": Math.min(index, 8) } as CSSProperties}>
      <div className="nn-wt">
        <h3>{thing.name}</h3>
        <span className="nn-tag">{THING_LABEL[thing.type] ?? thing.type}</span>
        {open && <button type="button" className="nn-link" onClick={() => open.thing(thing.id)}>くわしく</button>}
      </div>
      {thing.conflicts.map((g, i) => (
        <div key={i} className="nn-conf" data-testid="noesis-conflict">
          <h4><span className="nn-tag warn">食い違い</span>{g.metric}<span className="nn-muted" style={{ fontWeight: 400 }}>{g.n} 件の値</span></h4>
          <ul className="nn-vs">
            {g.entries.map((e, k) => <li key={k}><b>{e.value}</b><span title={e.title || e.text}>{day(e.at)}{(e.title || e.text) && ` ・ ${e.title || e.text}`}</span></li>)}
          </ul>
        </div>
      ))}
      {thing.lines.length > 0 ? (
        <ul className="nn-lines">
          {thing.lines.map((l, i) => (
            <li key={i}>
              <span className={`nn-tag ${LINE_LABEL[l.kind][1]}`}>{LINE_LABEL[l.kind][0]}</span>
              <span>{l.direction === "up" ? "↑ " : l.direction === "down" ? "↓ " : ""}{l.text}</span>
              <time>{day(l.at).slice(5)}</time>
            </li>
          ))}
        </ul>
      ) : thing.conflicts.length === 0 && <p className="nn-muted">{thing.since ? `${day(thing.since)} 以降の変化はありません` : "変化はありません"}</p>}
    </article>
  );
}

export function ChangesPanel({ status }: { status?: NoesisStatus }) {
  const on = noesisUsable(status);
  const watch = useNoesisWatch(on);
  if (!on) return <p className="nn-empty">Noesis とつなぐと、見張りの物の変化と食い違いがここに出ます。</p>;
  if (watch.isLoading) return <div className="nn-skel" aria-busy="true" aria-label="読み込み中" />;
  if (watch.isError) return <p className="nn-empty" role="status">{watch.error instanceof ApiError && watch.error.status === 403 ? "見張りの中身は、管理の権限のある利用者だけが見られます。" : "変化を読み込めませんでした。"}</p>;
  const data = watch.data;
  if (!data || !data.ok) return <p className="nn-empty" role="status" data-testid="noesis-unavailable">{data ? failText(data.reason, data.message) : ""}</p>;
  const w: NoesisWatch = data;
  if (w.n_things === 0) return (
    <div className="nn-empty">
      <p>見張りの物がまだありません。Noesis で物を「見張る」に入れると、変化と食い違いがここに出ます。</p>
      <div style={{ marginTop: 12 }}><OpenInNoesis href={noesisUrl(status!.open_url, "watch")} label="Noesis の見張りを開く" /></div>
    </div>
  );
  const active = w.things.filter((t) => !t.quiet || t.n_conflicts > 0), quiet = w.things.filter((t) => t.quiet && t.n_conflicts === 0);
  return (
    <div data-testid="noesis-changes">
      <div className="nn-stats">
        <div className="nn-stat"><b>{w.n_things}</b><span>見張りの物</span></div>
        <div className="nn-stat"><b>{w.n_changed}</b><span>変化あり</span></div>
        <div className="nn-stat" data-warn={w.n_conflicts > 0}><b>{w.n_conflicts}</b><span>食い違い（組）</span></div>
      </div>
      {!w.conflicts_supported && <p className="nn-muted nn-sec" data-testid="conflicts-unsupported">この Noesis はまだ食い違いを返しません（Noesis を更新すると出ます）。変化は出ています。</p>}
      {w.n_conflicts > 0 && <p className="nn-muted nn-sec">食い違いは、同じ項目について別の文書が別の値を述べたものです。どちらが正しいかは判定しません。</p>}
      <div className="nn-watch">{active.map((t, i) => <WatchCard key={t.id} thing={t} index={i} />)}</div>
      {active.length === 0 && <p className="nn-empty">前回見てからの変化はありません。</p>}
      {quiet.length > 0 && (
        <details className="nn-quiet">
          <summary>変化なし {quiet.length} 件</summary>
          <div className="nn-chips" style={{ padding: "4px 0 8px" }}><QuietChips things={quiet} /></div>
        </details>
      )}
      <div className="nn-acts" style={{ display: "flex", gap: 8, marginTop: 12 }}><OpenInNoesis href={noesisUrl(status!.open_url, "watch")} label="Noesis の見張りを開く" /></div>
    </div>
  );
}
function QuietChips({ things }: { things: WatchThing[] }) {
  const open = useNoesisOpen();
  return <>{things.map((t) => <ThingChip key={t.id} thing={t} onClick={open ? () => open.thing(t.id) : undefined} />)}</>;
}

/* ---- 検索（Noesis）: 行ごとに出どころと種類の札 ---- */
const KIND_LABEL = { article: "記事", thing: "物", event: "出来事" } as const;
export function NoesisSearchResults({ q, status }: { q: string; status?: NoesisStatus }) {
  const open = useNoesisOpen();
  const res = useNoesisSearch(q, noesisUsable(status));
  if (res.isLoading) return <div className="nn-skel" aria-busy="true" aria-label="読み込み中" />;
  if (res.isError || !res.data) return <p className="nn-empty" role="status">検索できませんでした。</p>;
  if (!res.data.ok) return <p className="nn-empty" role="status" data-testid="noesis-unavailable">{failText(res.data.reason, res.data.message)}</p>;
  const rows = res.data.rows;
  if (rows.length === 0) return <p className="nn-empty">Noesis には見つかりませんでした。語を減らすか、英語と日本語の両方で試してください。</p>;
  return (
    <div className="nn-results" data-testid="noesis-results">
      {rows.map((r, i) => {
        const go = r.kind === "article" ? () => r.id && open?.article(r.id) : r.kind === "thing" ? () => open?.thing(r.id) : () => window.open(noesisUrl(status!.open_url, "event", r.id), "_blank", "noopener");
        return (
          <button key={`${r.link}-${r.kind}-${r.id}-${i}`} type="button" className="nn-res" data-kind={r.kind} style={{ "--i": i } as CSSProperties} onClick={go}>
            <span className="nn-res-meta">
              <span className="nn-tag acc">{KIND_LABEL[r.kind]}</span>
              <span className="nn-origin" data-testid="origin-badge">Noesis・{r.origin}</span>
              {r.source && <span>{r.kind === "thing" ? THING_LABEL[r.source] ?? r.source : r.source}</span>}
              {r.date && <span className="num">{day(r.date)}</span>}
            </span>
            <h3>{r.title}</h3>
            {r.point && <p>{r.point}</p>}
          </button>
        );
      })}
    </div>
  );
}

/* ---- 地図 ---- */
const PRESET_NAMES: MapPreset[] = ["銀河", "星座", "恒星系", "天の川"];
const LS_PRESET = "control-deck:news-map-preset";
const readPreset = (): MapPreset => { try { const v = localStorage.getItem(LS_PRESET) as MapPreset | null; return v && PRESET_NAMES.includes(v) ? v : "銀河"; } catch { return "銀河"; } };

export function MapPanel({ status, focusId }: { status?: NoesisStatus; focusId: number | null }) {
  const on = noesisUsable(status);
  const map = useNoesisMap(on);
  const open = useNoesisOpen();
  const expert = useExpert();
  const [preset, setPreset] = useState<MapPreset>(readPreset);
  const [find, setFind] = useState("");
  const [query, setQuery] = useState("");
  const [pick, setPick] = useState<MapPick | null>(null);
  const [stat, setStat] = useState<MapStat | null>(null);
  const [iso, setIso] = useState(false);
  useEffect(() => { const t = setTimeout(() => setQuery(find), 250); return () => clearTimeout(t); }, [find]);
  useEffect(() => { try { localStorage.setItem(LS_PRESET, preset); } catch { /* 保存できなくても動く */ } }, [preset]);
  const data = map.data && "nodes" in map.data ? map.data : null;
  const failed = map.data && "ok" in map.data && !map.data.ok ? map.data : null;
  return (
    <div className="nn-map" data-testid="noesis-map-panel" data-preset={preset}>
      {data ? (
        <Suspense fallback={<div className="nn-map-state">地図を用意しています…</div>}>
          <MapCanvas data={data} preset={preset} showIsolated={expert && iso} query={query} focusId={focusId} onPick={setPick} onStat={expert ? setStat : undefined} />
        </Suspense>
      ) : (
        <div className="nn-map-state" role="status" data-testid={failed || !on ? "noesis-unavailable" : undefined}>
          {!on ? "Noesis とつなぐと、知識の地図がここに出ます。" : map.isLoading ? "地図を読み込んでいます…" : failed ? failText(failed.reason, failed.message) : "地図を読み込めませんでした。"}
        </div>
      )}
      {data && (
        <div className="nn-map-top">
          <div className="nn-seg nn-glass" role="group" aria-label="見え方">
            {PRESET_NAMES.map((p) => <button key={p} type="button" aria-pressed={preset === p} onClick={() => setPreset(p)}>{p}</button>)}
          </div>
          <label className="nn-map-find nn-glass">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            <input type="search" aria-label="地図で探す" placeholder="地図で探す" value={find} onChange={(e) => setFind(e.target.value)} />
          </label>
          {expert && <button type="button" className="nn-btn nn-glass" aria-pressed={iso} onClick={() => setIso((v) => !v)}>孤立した点{iso ? "を隠す" : "も出す"}</button>}
        </div>
      )}
      {data && !pick && (
        <p className="nn-map-note num" data-testid="map-note">
          点 {data.nodes.length.toLocaleString()}・線 {data.edges.length.toLocaleString()}{expert && stat ? `・描画 ${stat.ms} ms・名前 ${stat.labels}・孤立 ${stat.isolated.toLocaleString()}` : ""}
        </p>
      )}
      {pick && (
        <div className="nn-map-pick nn-glass" data-testid="map-pick">
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            <h3>{pick.name}</h3>
            <span className="nn-tag">{THING_LABEL[pick.type] ?? pick.type}</span>
          </div>
          <p className="nn-muted num">記事 {pick.article_count.toLocaleString()} 件・つながり {pick.degree}{pick.neighbors.length > 0 && `（${pick.neighbors.slice(0, 3).map((n) => `${REL_LABEL[n.rel] ?? n.rel} ${n.name}`).join("、")}）`}</p>
          <div className="nn-acts">
            <button type="button" className="nn-btn pri" onClick={() => open?.thing(pick.id)} data-testid="map-pick-open">記事と関係を見る</button>
            <OpenInNoesis href={noesisUrl(status!.open_url, "map", pick.id)} label="Noesis の地図で" />
          </div>
        </div>
      )}
    </div>
  );
}
