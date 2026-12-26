/** ルートマップ: 情報の伝達ルート（誰から・どの道で・どこへ・何が・どんな守りで）の地図。
 * 正本は backend/app/route_map.py（GET /api/v1/route-map）。画面は読むだけ。
 * 根拠: 2026-11-29 利用者「ルートマップって可視化できないか？」「UI/UX はデザイン性と利便性を備えて欲しい」。
 *
 * 画面の組み立て（作り直し）:
 * - 最初の画面 = 俯瞰。全体の本数と守りの無いルート（要対応の印）、道の内訳の帯、分野ごとのカード（小さな図・本数・主な所）。
 * - 分野・ノードを選ぶと、その範囲だけの図（同じ元・先・道は 1 本の太い線＋本数）。PC 幅は図の横に一覧／詳細、狭い幅は下からのシート。
 * - 全 127 本の図・道ごとの図・同じ組の一覧・id などはエキスパートの中だけ。
 * 見ている範囲は URL（?v=area:llm・?q=）に持つので、戻るボタンで俯瞰へ戻れる。 */
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { PageHeader } from "../components/PageHeader";
import { BottomSheet, EmptyState, SegmentedTabs, Skeleton } from "../components/ui";
import { ExpertHint, ExpertSwitch, useExpert } from "../components/ExpertSwitch";
import { IconLock } from "../components/icons";
import { MiniDiagram, RouteDiagram, useWidth } from "../features/routemap/RouteDiagram";
import { DetailBody, detailTitle, OpenBadge, RouteRow, Swatch } from "../features/routemap/RouteDetail";
import { FeatureDetail, FeatureOverview, type FeatureMapData } from "../features/routemap/FeatureMap";
import { LockSummary } from "../features/routemap/LockSummary";
import { MacSummary } from "../features/routemap/MacView";
import {
  bundleRoutes, channelColor, channelMix, degreeRank, isLocked, lockIndex, macBroken, macView, macWeak, searchRoutes, shortLabel,
  type RmRoute, type RouteMapData, type Selection,
} from "../features/routemap/model";
import "../features/routemap/routemap-desk.css";

const card = "rounded-2xl border border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900";
const ghost = "inline-flex min-h-11 items-center rounded-xl px-3 text-sm text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800";
/** 図に描く束の上限（検索の結果など、範囲が広すぎるときは一覧だけにする）。全体の図（エキスパート）は除く。 */
const DIAGRAM_LIMIT = 45;

/** 道の内訳の帯（色＝道、幅＝本数）。 */
function ChannelBar({ mix, className = "h-2.5" }: { mix: { id: string; label: string; count: number }[]; className?: string }) {
  return (
    <div aria-hidden className={`flex w-full gap-px overflow-hidden rounded-full ${className}`}>
      {mix.map((c) => <span key={c.id} title={`${c.label} ${c.count} 本`} style={{ flexGrow: c.count, background: channelColor(c.id) }} className="min-w-1 basis-0" />)}
    </div>
  );
}

function Overview({ data, go }: { data: RouteMapData; go: (v: string) => void }) {
  const expert = useExpert();
  const names = useMemo(() => new Map(data.nodes.map((n) => [n.id, n.label])), [data]);
  const mix = useMemo(() => channelMix(data.routes, data.channels), [data]);
  // 7 件目からは PC（1360px〜）の右の列だけに出す（routemap-desk.css）
  const hubs = useMemo(() => degreeRank(data.routes).slice(0, 12), [data]);
  const areas = useMemo(() => data.areas.map((a) => {
    const routes = data.routes.filter((r) => r.area === a.id);
    return { ...a, routes, open: routes.filter((r) => !r.guards.length).length, mix: channelMix(routes, data.channels), top: degreeRank(routes).slice(0, 3) };
  }).filter((a) => a.routes.length), [data]);
  const open = data.unguarded.length;
  const lockGates = data.lock?.gates?.length ?? 0;

  return (
    <div className="rm-over space-y-4" data-testid="route-overview">
      {data.mac && <MacSummary data={data} go={go} className={`${card} rm-wide rm-rise`} />}
      <section data-testid="route-summary" aria-label="全体" className={`${card} rm-hero rm-wide rm-rise space-y-4 p-4`}>
        <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
          <p className="flex items-baseline gap-2">
            <span data-testid="route-total" className="rm-total text-4xl font-semibold tracking-tight tabular-nums">{data.routes.length}</span>
            <span className="text-sm text-zinc-500">本のルートが、{data.nodes.length} の所を {areas.length} の分野でつないでいます</span>
          </p>
          <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
            {lockGates > 0 && (
              <button type="button" data-testid="route-lock-open" onClick={() => go("lock")}
                className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-zinc-300 bg-zinc-50 px-3 text-sm font-semibold text-zinc-800 hover:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-800/60 dark:text-zinc-100 dark:hover:border-zinc-500">
                <IconLock aria-hidden className="h-4 w-4" />鍵の関所 {lockGates} つ<span aria-hidden>→</span>
              </button>
            )}
          {open > 0 ? (
            <button type="button" data-testid="route-open" onClick={() => go("unguarded")}
              className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-red-300 bg-red-50 px-3 text-sm font-semibold text-red-700 hover:border-red-400 dark:border-red-500/40 dark:bg-red-500/10 dark:text-red-300">
              <span aria-hidden className="cd-calm rm-alert inline-block h-2 w-2 rounded-full bg-red-500" />守りのないルート {open} 本<span aria-hidden>→</span>
            </button>
          ) : (
            <p data-testid="route-open" className="inline-flex min-h-11 items-center gap-2 rounded-xl bg-emerald-50 px-3 text-sm font-medium text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">すべてのルートに守りがあります</p>
          )}
          </div>
        </div>
        <div className="space-y-2">
          <ChannelBar mix={mix} className="rm-grow h-3" />
          <ul aria-label="道の内訳" className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-zinc-600 dark:text-zinc-300">
            {mix.map((c) => (
              <li key={c.id}>
                {expert
                  ? <button type="button" onClick={() => go(`channel:${c.id}`)} className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-1 hover:bg-zinc-100 dark:hover:bg-zinc-800"><Swatch channel={c.id} />{c.label}<span className="tabular-nums text-zinc-400">{c.count}</span></button>
                  : <span className="inline-flex items-center gap-1.5"><Swatch channel={c.id} />{c.label}<span className="tabular-nums text-zinc-400">{c.count}</span></span>}
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section aria-label="分野" className="rm-areas" data-testid="route-areas">
        <h2 className="rm-h mb-2 px-1 text-sm font-semibold">分野ごとに見る</h2>
        <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {areas.map((a, i) => (
            <li key={a.id} className="rm-rise" style={{ "--i": i + 1 } as React.CSSProperties}>
              <button type="button" data-testid={`area-card-${a.id}`} onClick={() => go(`area:${a.id}`)}
                className={`${card} group flex h-full w-full flex-col gap-2 p-3 text-left transition duration-200 hover:-translate-y-0.5 hover:border-zinc-400 hover:shadow-md dark:hover:border-zinc-600`}>
                <span className="flex w-full items-start gap-2">
                  <span className="min-w-0 flex-1 break-words text-sm font-semibold leading-5">{shortLabel(a.label, 24)}</span>
                  {a.open > 0 && <OpenBadge count={a.open} />}
                  <span className="shrink-0 text-sm tabular-nums text-zinc-500"><span className="text-lg font-semibold text-zinc-900 dark:text-zinc-50">{a.routes.length}</span> 本</span>
                </span>
                <MiniDiagram routes={a.routes} className="rm-mini h-20 w-full opacity-90 transition-opacity group-hover:opacity-100" />
                <ChannelBar mix={a.mix} className="h-1.5" />
                <span className="line-clamp-1 w-full text-xs text-zinc-500">主な所: {a.top.map((t) => shortLabel(names.get(t.id) ?? t.id, 12)).join("・")}</span>
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section aria-label="よく通る所" data-testid="route-hubs" className={`${card} rm-side rm-rise p-3`} style={{ "--i": areas.length + 1 } as React.CSSProperties}>
        <h2 className="rm-h mb-1 px-1 text-sm font-semibold">よく通る所</h2>
        <ul className="grid gap-x-4 sm:grid-cols-2 xl:grid-cols-3">
          {hubs.map((h, i) => (
            <li key={h.id} className={i >= 6 ? "rm-hub-more hidden" : undefined}>
              <button type="button" data-hub={h.id} onClick={() => go(`node:${h.id}`)} className="flex min-h-11 w-full items-center gap-2 rounded-xl px-1 text-left text-xs hover:bg-zinc-100 dark:hover:bg-zinc-800">
                <span className="w-28 shrink-0 truncate font-medium sm:w-32">{shortLabel(names.get(h.id) ?? h.id, 16)}</span>
                <span className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800"><span className="block h-full rounded-full bg-accent-500" style={{ width: `${(h.count / hubs[0].count) * 100}%` }} /></span>
                <span className="w-9 shrink-0 text-right tabular-nums text-zinc-500">{h.count} 本</span>
              </button>
            </li>
          ))}
        </ul>
      </section>

      {expert ? (
        <section aria-label="エキスパート" className={`${card} rm-side space-y-3 p-3`}>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="rm-h min-w-0 flex-1 px-1 text-sm font-semibold">全体と統廃合の候補</h2>
            <button type="button" data-testid="route-all" onClick={() => go("all")} className="inline-flex min-h-11 items-center rounded-xl border border-zinc-300 px-3 text-xs font-medium hover:border-zinc-400 dark:border-zinc-700">全体の図（{data.routes.length} 本）</button>
          </div>
          {data.shared.length > 0 && (
            <div data-testid="route-shared">
              <p className="mb-1 px-1 text-xs text-zinc-500">同じ元・先・道のルートの組（{data.shared.length}）。別々の実装なら統廃合の候補（docs/route-consolidation.md）。同じ関数・出口・守りを通る書き分けだけなら、そのままで構いません。</p>
              <ul className="grid gap-x-4 text-xs lg:grid-cols-2">{data.shared.map((g) => (
                <li key={`${g.src}-${g.dst}-${g.channel}`}>
                  <button type="button" onClick={() => go(`node:${g.src}`)} className="flex min-h-11 w-full items-center gap-2 rounded-xl px-1 text-left hover:bg-zinc-100 dark:hover:bg-zinc-800">
                    <Swatch channel={g.channel} />
                    <span className="min-w-0 flex-1 break-words">{shortLabel(names.get(g.src) ?? g.src, 16)} → {shortLabel(names.get(g.dst) ?? g.dst, 16)}</span>
                    <span className="shrink-0 tabular-nums text-zinc-500">{g.routes.length} 本</span>
                  </button>
                </li>))}</ul>
            </div>
          )}
        </section>
      ) : <div className="rm-side"><ExpertHint items={["全体の図（全ルート）", "道ごとの図", "同じ元・先・道のルートの組", "id・備考・呼び出し元"]} /></div>}
    </div>
  );
}

function Focus({ data, routes, title, note, centre, wide, tabs, go, forceDiagram = false, extra, lockView = false }: {
  data: RouteMapData; routes: RmRoute[]; title: string; note?: string; centre?: string; wide: boolean;
  tabs?: React.ReactNode; go: (v: string) => void; forceDiagram?: boolean; extra?: React.ReactNode;
  /** 鍵の図: 線・行ごとの鍵の印は出さず、要約の関所で示す（断る棒・ローカルへの道は残す） */
  lockView?: boolean;
}) {
  const [selection, setSelection] = useState<Selection>(null);
  const bundles = useMemo(() => bundleRoutes(routes, lockIndex(data)), [routes, data]);
  const locked = bundles.some((b) => b.lock > 0);
  const stops = bundles.some((b) => b.stop > 0);
  const mix = useMemo(() => channelMix(routes, data.channels), [routes, data]);
  const places = useMemo(() => new Set(routes.flatMap((r) => [r.src, r.dst])).size, [routes]);
  const open = routes.filter((r) => !r.guards.length);
  const sorted = useMemo(() => [...routes].sort((a, b) => (a.guards.length ? 1 : 0) - (b.guards.length ? 1 : 0)), [routes]);
  const showDiagram = routes.length > 0 && (forceDiagram || bundles.length <= DIAGRAM_LIMIT);
  const selectedRoute = selection?.kind === "route" ? selection.id : "";
  const close = () => setSelection(null);
  const body = <DetailBody data={data} selection={selection} routes={routes} onSelect={setSelection} onCentre={(id) => go(`node:${id}`)} centre={centre} />;
  const list = (
    <div data-testid="route-list">
      <h3 className="mb-1 px-1 text-sm font-semibold">この範囲のルート <span className="font-normal tabular-nums text-zinc-500">{routes.length} 本</span></h3>
      <ul>{sorted.map((r) => <RouteRow key={r.id} route={r} data={data} selected={selectedRoute === r.id} onSelect={setSelection} lockMark={!lockView} />)}</ul>
    </div>
  );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button type="button" data-testid="route-back" onClick={() => go("")} className={`${ghost} -ml-2`}>← 全体</button>
        <h2 className="order-last min-w-0 basis-full break-words text-base font-semibold sm:order-none sm:flex-1 sm:basis-0">{title}</h2>
        <p data-testid="route-count" aria-live="polite" className="ml-auto flex shrink-0 items-center gap-2 text-xs tabular-nums text-zinc-500 sm:ml-0">
          {routes.length} 本・{places} の所{open.length > 0 && <OpenBadge count={open.length} />}
        </p>
      </div>
      {tabs}
      {extra}
      {note && <p className="px-1 text-xs text-zinc-500">{note}</p>}
      {!routes.length ? <EmptyState>条件に合うルートはありません</EmptyState> : (
        <div className={wide ? "rm-focus grid grid-cols-[minmax(0,1fr)_22rem] items-start gap-4" : "space-y-3"}>
          <div className="min-w-0 space-y-3">
            {showDiagram ? (
              <section aria-label="図" className={`${card} p-2 sm:p-3`}>
                <ul aria-label="この図の道" className="mb-2 flex flex-wrap gap-x-3 gap-y-1 px-1 text-[11px] text-zinc-500">
                  {mix.map((c) => <li key={c.id} className="inline-flex items-center gap-1"><span aria-hidden className="inline-block h-1 w-4 rounded-full" style={{ background: channelColor(c.id) }} />{c.label}</li>)}
                  {open.length > 0 && <li className="inline-flex items-center gap-1"><span aria-hidden className="inline-flex h-3.5 w-3.5 items-center justify-center rounded-full bg-red-500 text-[9px] font-bold text-white">!</span>守りなし</li>}
                  <li className="inline-flex items-center gap-1"><span aria-hidden className="inline-flex h-3.5 min-w-3.5 items-center justify-center rounded-full border border-zinc-400 px-0.5 text-[9px] font-bold">3</span>まとめた本数</li>
                  {locked && !lockView && <li data-legend-lock className="inline-flex items-center gap-1"><IconLock aria-hidden className="h-3.5 w-3.5 text-zinc-700 dark:text-zinc-200" />鍵が効く</li>}
                  {stops && <li className="inline-flex items-center gap-1"><span aria-hidden className="inline-block h-3.5 w-[3px] rounded-full bg-zinc-900 dark:bg-zinc-50" />鍵の会話はここで断る</li>}
                </ul>
                <RouteDiagram data={data} routes={routes} selection={selection} onSelect={setSelection} focus={centre} testId="route-diagram" lockMarks={!lockView} />
                <p className="mt-1 px-1 text-[11px] text-zinc-400">箱や線を押すと詳細が出ます</p>
              </section>
            ) : <p className={`${card} p-3 text-xs text-zinc-500`}>範囲が広いので図は出していません（線が {bundles.length} 本）。語を足すか、分野・所を選ぶと図になります。</p>}
            {!wide && <section className={`${card} p-2`}>{list}</section>}
          </div>
          {wide && (
            <aside className={`${card} sticky top-3 max-h-[calc(100dvh-1.5rem)] overflow-y-auto overscroll-contain p-3`}>
              {selection ? (
                <div data-testid="route-detail" className="rm-fade" key={JSON.stringify(selection)}>
                  <div className="mb-2 flex items-start gap-2">
                    <h3 className="min-w-0 flex-1 break-words pt-2.5 text-sm font-semibold">{detailTitle(data, selection, routes)}</h3>
                    <button type="button" onClick={close} aria-label="詳細を閉じる" className="min-h-11 shrink-0 rounded-xl px-3 text-xs text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800">一覧へ</button>
                  </div>
                  {body}
                </div>
              ) : list}
            </aside>
          )}
        </div>
      )}
      {!wide && selection && (
        <BottomSheet title={detailTitle(data, selection, routes)} onClose={close}>
          <div data-testid="route-detail">{body}</div>
        </BottomSheet>
      )}
    </div>
  );
}

export default function RouteMapPage() {
  const expert = useExpert();
  const { data: loaded, error } = useQuery({ queryKey: ["route-map"], queryFn: () => api<RouteMapData>("/route-map"), staleTime: 5 * 60_000, refetchOnWindowFocus: false });
  const [params, setParams] = useSearchParams();
  const view = params.get("v") ?? "";
  const inFeatures = view === "features" || view.startsWith("feature:");
  const featureQuery = useQuery({ queryKey: ["feature-map"], queryFn: () => api<FeatureMapData>("/feature-map"), enabled: inFeatures, staleTime: 5 * 60_000, refetchOnWindowFocus: false });
  const q = params.get("q") ?? "";
  const [typed, setTyped] = useState(q);
  useEffect(() => { setTyped(q); }, [q]);
  const [ref, width] = useWidth<HTMLDivElement>();
  const wide = width >= 880;
  // Linux / Mac。既定は動いている OS で、違う方を見ているときだけ URL に残す
  const os = params.get("os") === "macos" ? "macos" : params.get("os") === "linux" ? "linux" : loaded?.os === "macos" ? "macos" : "linux";
  const data = useMemo(() => (loaded && os === "macos" ? macView(loaded) : loaded), [loaded, os]);
  const keepOs: Record<string, string> = params.has("os") ? { os } : {};
  const go = (v: string) => { setParams({ ...(v ? { v } : {}), ...keepOs }); ref.current?.scrollIntoView({ block: "start" }); };
  const goFeatures = (v: string) => { setParams({ v, ...keepOs }); ref.current?.scrollIntoView({ block: "start" }); };
  const search = (text: string) => {
    setTyped(text);
    // 打っている間は履歴を積まない（戻るボタンで 1 文字ずつ戻らないように）
    // 機能の一覧では v=features を残したまま絞る（ルートの検索は v を外して全ルートから探す）
    setParams({ ...(inFeatures ? (text.trim() ? { v: "features", q: text } : { v: view }) : text.trim() ? { q: text } : view ? { v: view } : {}), ...keepOs }, { replace: q !== "" });
  };

  const names = useMemo(() => new Map((data?.nodes ?? []).map((n) => [n.id, n.label])), [data]);
  const [kind, id = ""] = view.split(":");
  let content: React.ReactNode = null;
  if (inFeatures) {
    const fm = featureQuery.data;
    const one = kind === "feature" ? fm?.features.find((f) => f.id === id) : undefined;
    content = !fm ? (featureQuery.error ? null : <Skeleton className="h-64" />)
      : one ? <FeatureDetail feature={one} routeData={data} go={(v) => (v.startsWith("feature") ? goFeatures(v) : go(v))} />
      : <FeatureOverview data={fm} q={q} go={goFeatures} />;
  } else if (data) {
    const areaTabs = (
      <SegmentedTabs scroll ariaLabel="分野" value={kind === "area" ? id : ""} onChange={(a) => go(`area:${a}`)}
        tabs={data.areas.filter((a) => data.routes.some((r) => r.area === a.id)).map((a) => [a.id, shortLabel(a.label, 20)] as const)} />
    );
    if (q.trim()) {
      const hits = searchRoutes(data, q);
      const word = q.trim().toLowerCase();
      const nodeHits = data.nodes.filter((n) => n.id.toLowerCase().includes(word) || n.label.toLowerCase().includes(word)).slice(0, 6);
      content = (
        <Focus key={`q:${q}`} data={data} routes={hits} wide={wide} go={go} title={`「${q.trim()}」を含むルート`}
          extra={nodeHits.length > 0 && (
            <p className="flex flex-wrap items-center gap-1.5 text-xs text-zinc-500">所:
              {nodeHits.map((n) => <button key={n.id} type="button" data-node-hit={n.id} onClick={() => go(`node:${n.id}`)} className="inline-flex min-h-11 items-center rounded-xl border border-zinc-300 px-3 font-medium text-zinc-700 hover:border-zinc-400 dark:border-zinc-700 dark:text-zinc-200">{shortLabel(n.label, 18)}</button>)}
            </p>
          )} />
      );
    } else if (kind === "area" && data.areas.some((a) => a.id === id)) {
      content = <Focus key={view} data={data} wide={wide} go={go} tabs={areaTabs} routes={data.routes.filter((r) => r.area === id)} title={data.areas.find((a) => a.id === id)!.label} />;
    } else if (kind === "node" && names.has(id)) {
      content = <Focus key={view} data={data} wide={wide} go={go} centre={id} forceDiagram routes={data.routes.filter((r) => r.src === id || r.dst === id)} title={names.get(id)!} note="この所を通るルート（全分野）" />;
    } else if (kind === "channel" && data.channels.some((c) => c.id === id)) {
      content = <Focus key={view} data={data} wide={wide} go={go} forceDiagram routes={data.routes.filter((r) => r.channel === id)} title={`道: ${data.channels.find((c) => c.id === id)!.label}`} />;
    } else if (kind === "unguarded") {
      content = <Focus key={view} data={data} wide={wide} go={go} routes={data.routes.filter((r) => !r.guards.length)} title="守りのないルート"
        note="守り（秘密の印・許可・監査・パスの検査など）が 1 つも書かれていないルートです。要らない理由が無ければ、地図（route_map.py）とコードに守りを足します。" />;
    } else if (kind === "lock") {
      const lock = lockIndex(data);
      const paths = data.routes.filter((r) => lock.has(r.id) && !isLocked(lock, r.id)).length;
      content = <Focus key={view} data={data} wide={wide} go={go} forceDiagram lockView routes={data.routes.filter((r) => lock.has(r.id))} title="鍵の関所"
        extra={<LockSummary data={data} />}
        note={`鍵は会話の 1 つで、効かせる所は上の関所だけです。図は、その関所が絡む道だけを描いています。外へ出る道では棒の所で断られ、鍵をかけた会話はローカルの LLM へだけ進みます${paths ? `（ローカルの LLM へ続く道 ${paths} 本も添えています）` : ""}。`} />;
    } else if (kind === "mac" && data.mac && loaded) {
      const [by, value] = id.split(".");
      const lines = data.mac;
      const pick = (r: RmRoute) => { const l = lines[r.id]; return by === "kind" ? l.kind === value : l.kind !== "absent" && (by === "level" ? l.evidence.level === value : by === "weak" ? macWeak(l) : macBroken(l)); };
      const from = [...loaded.routes, ...(loaded.macos?.only ?? [])];
      const title = by === "kind" ? loaded.macos?.kinds.find((k) => k.id === value)?.label : by === "level" ? loaded.macos?.levels.find((l) => l.id === value)?.label : by === "weak" ? "守りが弱い線" : "動かない所がある線";
      content = <Focus key={view} data={{ ...data, nodes: [...loaded.nodes, ...(loaded.macos?.nodes ?? [])] }} wide={wide} go={go} routes={from.filter(pick)} title={`Mac: ${title ?? ""}`} />;
    } else if (kind === "all" && expert) {
      content = <Focus key={view} data={data} wide={wide} go={go} forceDiagram routes={data.routes} title="全体の図" note="全ルートを 1 枚に描いています（エキスパート）。線が多いので、箱を押してつながりを濃くして読みます。" />;
    } else {
      content = <Overview data={data} go={go} />;
    }
  }

  return (
    <div ref={ref} className="rm-root mx-auto max-w-6xl space-y-4 p-4 pb-24 sm:p-6" data-testid="route-map-root">
      <PageHeader title="ルートマップ" description="情報の流れ（ルート）と、機能の置き場（機能）の地図です。正本は backend/app/route_map.py と feature_map.py" />
      <SegmentedTabs ariaLabel="見方" className="rm-seg lx-seg" value={inFeatures ? "features" : "route"} onChange={(v) => (v === "features" ? goFeatures("features") : go(""))}
        tabs={[["route", "ルート（情報の流れ）"], ["features", "機能（置き場）"]] as const} />
      {!inFeatures && loaded?.macos && (
        <SegmentedTabs ariaLabel="OS" className="rm-seg lx-seg" value={os} onChange={(next) => setParams({ ...(view && !view.startsWith("mac:") ? { v: view } : {}), ...(q ? { q } : {}), ...(next === (loaded.os ?? "linux") ? {} : { os: next }) })}
          tabs={[["linux", "Linux"], ["macos", "Mac"]] as const} />
      )}
      <div className="rm-bar flex flex-wrap items-center gap-2">
        <Link to="/diagnostics" className={`${ghost} -ml-2 shrink-0`}>← Diagnostics</Link>
        <input type="search" value={typed} onChange={(e) => search(e.target.value)} placeholder={inFeatures ? "検索（機能・画面・API・ファイル・試験・資料）" : "検索（所・流れるもの・ファイル・id）"} aria-label={inFeatures ? "機能を検索" : "ルートを検索"}
          className="order-last min-h-11 min-w-0 basis-full rounded-xl border sm:order-none sm:flex-1 sm:basis-0 border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900" />
        <ExpertSwitch className="ml-auto" />
      </div>
      {inFeatures && featureQuery.error && !featureQuery.data && <p role="alert" className="rounded-xl bg-red-50 p-3 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-400">機能マップを読み込めませんでした: {featureQuery.error instanceof Error ? featureQuery.error.message : String(featureQuery.error)}</p>}
      {error && !data && <p role="alert" className="rounded-xl bg-red-50 p-3 text-sm text-red-700 dark:bg-red-500/10 dark:text-red-400">ルートマップを読み込めませんでした: {error instanceof Error ? error.message : String(error)}</p>}
      {inFeatures ? content : !data ? (!error && <Skeleton className="h-64" />) : content}
    </div>
  );
}
