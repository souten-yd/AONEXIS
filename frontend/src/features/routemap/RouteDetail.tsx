/** ルートマップの詳細（ノード・束・ルート）と、ルートの行。PC 幅では図の横の欄、狭い幅では下からのシートの中身になる。
 * 普段: 元 → 先・道・流れるもの・守り・ファイル。エキスパート: 備考・呼び出し元・道具・通知の種類・同じ組・id。 */
import { useMemo } from "react";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { IconLock } from "../../components/icons";
import { MacBadges, MacDetail } from "./MacView";
import { bundleKey, channelColor, GUARD_GLYPH, isLocked, lockIndex, shortLabel, type RmRoute, type RouteMapData, type Selection } from "./model";

export function Swatch({ channel, className = "h-2.5 w-2.5" }: { channel: string; className?: string }) {
  return <span aria-hidden className={`inline-block shrink-0 rounded-full ${className}`} style={{ background: channelColor(channel) }} />;
}

export function OpenBadge({ count, className = "" }: { count?: number; className?: string }) {
  return (
    <span data-unguarded className={`inline-flex shrink-0 items-center gap-1 rounded-full bg-red-50 px-2 py-0.5 text-[11px] font-semibold text-red-700 dark:bg-red-500/15 dark:text-red-300 ${className}`}>
      <span aria-hidden className="cd-calm rm-alert inline-block h-1.5 w-1.5 rounded-full bg-red-500" />守りなし{count !== undefined && ` ${count}`}
    </span>
  );
}

const glyph = "inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-full border border-zinc-300 px-1 text-[10px] text-zinc-600 dark:border-zinc-600 dark:text-zinc-300";

export function RouteRow({ route, data, selected, onSelect, anchor, lockMark = true }: {
  route: RmRoute; data: RouteMapData; selected?: boolean; onSelect: (s: Selection) => void;
  /** このノードから見た向きで書く（→ 相手 / ← 相手） */
  anchor?: string;
  /** 行ごとの鍵の印（鍵の図では要約の関所で示すので出さない） */
  lockMark?: boolean;
}) {
  const expert = useExpert();
  const names = useMemo(() => new Map(data.nodes.map((n) => [n.id, n.label])), [data]);
  const name = (id: string, max = 16) => shortLabel(names.get(id) ?? id, max);
  return (
    <li>
      <button type="button" data-route-row={route.id} onClick={() => onSelect({ kind: "route", id: route.id })} aria-pressed={selected}
        className={`flex min-h-11 w-full items-start gap-2 rounded-xl px-2 py-1.5 text-left text-xs transition-colors ${selected ? "bg-accent-50 dark:bg-accent-600/15" : "hover:bg-zinc-100 dark:hover:bg-zinc-800"}`}>
        <Swatch channel={route.channel} className="mt-1 h-2.5 w-2.5" />
        <span className="min-w-0 flex-1">
          <span className="block break-words font-medium text-zinc-800 dark:text-zinc-100">
            {anchor ? (route.src === anchor ? `→ ${name(route.dst, 24)}` : `← ${name(route.src, 24)}`) : `${name(route.src)} → ${name(route.dst)}`}
          </span>
          <span className="line-clamp-2 break-words text-zinc-500 dark:text-zinc-400">{route.carries}</span>
          {expert && <code className="break-all text-[10px] text-zinc-400">{route.id}</code>}
          <MacBadges data={data} id={route.id} />
        </span>
        {lockMark && isLocked(lockIndex(data), route.id) && <span data-locked title="鍵が効く道" className="mt-0.5 shrink-0 text-zinc-500 dark:text-zinc-400"><IconLock aria-label="鍵が効く道" className="h-3.5 w-3.5" /></span>}
        {!route.guards.length && <OpenBadge className="mt-0.5" />}
      </button>
    </li>
  );
}

export function detailTitle(data: RouteMapData, selection: Selection, routes: RmRoute[]): string {
  if (!selection) return "";
  const name = (id: string) => shortLabel(data.nodes.find((n) => n.id === id)?.label ?? id, 30);
  if (selection.kind === "node") return name(selection.id);
  const r = selection.kind === "route" ? [...data.routes, ...routes].find((x) => x.id === selection.id) : routes.find((x) => bundleKey(x) === selection.key);
  return r ? `${name(r.src)} → ${name(r.dst)}` : "";
}

const dt = "text-[11px] font-semibold text-zinc-500 dark:text-zinc-400";

export function DetailBody({ data, selection, routes, onSelect, onCentre, centre }: {
  data: RouteMapData; selection: Selection;
  /** いま図に出しているルート（束の中身・ノードの「この図の中」はここから） */
  routes: RmRoute[];
  onSelect: (s: Selection) => void;
  /** 「ここを中心に見る」 */
  onCentre: (node: string) => void; centre?: string;
}) {
  const expert = useExpert();
  const names = useMemo(() => new Map(data.nodes.map((n) => [n.id, n.label])), [data]);
  const channelLabel = (id: string) => data.channels.find((c) => c.id === id)?.label ?? id;
  if (!selection) return null;

  if (selection.kind === "node") {
    const all = data.routes.filter((r) => r.src === selection.id || r.dst === selection.id);
    const here = routes.filter((r) => r.src === selection.id || r.dst === selection.id);
    const outs = here.filter((r) => r.src === selection.id);
    const ins = here.filter((r) => r.src !== selection.id);
    return (
      <div className="space-y-3 text-xs">
        <p className="break-words text-zinc-600 dark:text-zinc-300">{names.get(selection.id)}{expert && <code className="ml-1 text-[10px] text-zinc-400">{selection.id}</code>}</p>
        <p className="flex flex-wrap items-center gap-2 text-zinc-500">
          <span>出る {outs.length} 本・入る {ins.length} 本</span>
          {here.some((r) => isLocked(lockIndex(data), r.id)) && <span className="inline-flex items-center gap-1"><IconLock aria-hidden className="h-3.5 w-3.5" />鍵が効く道 {here.filter((r) => isLocked(lockIndex(data), r.id)).length} 本</span>}
          {here.some((r) => !r.guards.length) && <OpenBadge count={here.filter((r) => !r.guards.length).length} />}
        </p>
        {centre !== selection.id && (
          <button type="button" data-centre onClick={() => onCentre(selection.id)}
            className="inline-flex min-h-11 w-full items-center justify-center rounded-xl border border-zinc-300 px-3 text-xs font-medium hover:border-zinc-400 dark:border-zinc-700 dark:hover:border-zinc-600">
            ここを中心に見る（全分野で {all.length} 本）
          </button>
        )}
        {outs.length > 0 && <div><p className={dt}>ここから出る</p><ul>{outs.map((r) => <RouteRow key={r.id} route={r} data={data} onSelect={onSelect} anchor={selection.id} />)}</ul></div>}
        {ins.length > 0 && <div><p className={dt}>ここへ入る</p><ul>{ins.map((r) => <RouteRow key={r.id} route={r} data={data} onSelect={onSelect} anchor={selection.id} />)}</ul></div>}
      </div>
    );
  }

  if (selection.kind === "bundle") {
    const list = routes.filter((r) => bundleKey(r) === selection.key);
    if (!list.length) return null;
    return (
      <div className="space-y-2 text-xs">
        <p className="flex flex-wrap items-center gap-2 text-zinc-500">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-zinc-100 px-2 py-0.5 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200"><Swatch channel={list[0].channel} />{channelLabel(list[0].channel)}</span>
          <span>同じ元・先・道のルートが {list.length} 本</span>
        </p>
        <ul>{list.map((r) => <RouteRow key={r.id} route={r} data={data} onSelect={onSelect} />)}</ul>
      </div>
    );
  }

  const r = [...data.routes, ...routes].find((x) => x.id === selection.id);   // Mac に無い線は、一覧（routes）にだけある
  if (!r) return null;
  const group = data.shared.find((g) => g.routes.includes(r.id));
  const lock = lockIndex(data).get(r.id);
  const lockText = (list: { id: string; label: string }[] | undefined, id: string) => list?.find((x) => x.id === id)?.label ?? id;
  const guardLabel = new Map(data.guards.map((g) => [g.id, g.label]));
  const nodeButton = (id: string) => (
    <button type="button" onClick={() => onSelect({ kind: "node", id })} title={names.get(id)}
      className="min-h-11 min-w-0 flex-1 rounded-xl border border-zinc-200 px-2 py-1 text-center text-xs font-medium break-words hover:border-zinc-400 dark:border-zinc-700 dark:hover:border-zinc-500">
      {shortLabel(names.get(id) ?? id, 26)}
    </button>
  );
  return (
    <div className="space-y-3 text-xs">
      <div className="flex items-stretch gap-1.5">
        {nodeButton(r.src)}
        <span aria-hidden className="flex shrink-0 flex-col items-center justify-center gap-0.5 text-zinc-400">
          <span className="h-1 w-6 rounded-full" style={{ background: channelColor(r.channel) }} />→
        </span>
        {nodeButton(r.dst)}
      </div>
      <p className="flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1.5 rounded-full bg-zinc-100 px-2 py-0.5 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200"><Swatch channel={r.channel} />{channelLabel(r.channel)}</span>
        <span className="text-zinc-500">{data.areas.find((a) => a.id === r.area)?.label}</span>
      </p>
      <MacDetail data={data} id={r.id} />
      {lock && (
        <div data-testid="route-lock" className="rounded-xl border border-zinc-300 bg-zinc-50 p-2.5 dark:border-zinc-700 dark:bg-zinc-800/60">
          <p className="flex items-start gap-1.5 font-semibold leading-5 text-zinc-800 dark:text-zinc-100">
            <IconLock aria-hidden className="mt-0.5 h-4 w-4 shrink-0" /><span>鍵: {lockText(data.lock?.roles, lock.role)}</span>
          </p>
          {lock.guards.length > 0 && <ul className="mt-1 space-y-0.5 pl-[22px] leading-relaxed text-zinc-600 dark:text-zinc-300">{lock.guards.map((g) => <li key={g}>{lockText(data.lock?.guards, g)}</li>)}</ul>}
        </div>
      )}
      <dl className="space-y-3">
        <div><dt className={dt}>流れるもの</dt><dd className="mt-0.5 break-words text-sm leading-relaxed">{r.carries}</dd></div>
        <div>
          <dt className={dt}>守り</dt>
          <dd className="mt-1">
            {r.guards.length ? (
              <ul className="space-y-1">{r.guards.map((g) => (
                <li key={g} className="flex items-start gap-1.5"><span className={glyph}>{GUARD_GLYPH[g] ?? "?"}</span><span className="min-w-0 break-words leading-5">{guardLabel.get(g) ?? g}{expert && <code className="ml-1 text-[10px] text-zinc-400">{g}</code>}</span></li>
              ))}</ul>
            ) : (
              <p role="alert" className="rounded-xl bg-red-50 p-2.5 leading-relaxed text-red-700 dark:bg-red-500/10 dark:text-red-300">
                <OpenBadge className="mr-1" />このルートには守りが書かれていません。秘密の印・許可・パスの検査などが要らないか確かめてください。
              </p>
            )}
          </dd>
        </div>
        <div><dt className={dt}>ファイル</dt><dd className="mt-0.5"><ul className="space-y-0.5">{r.owner.map((p) => <li key={p}><code className="break-all text-[11px]">{p}</code></li>)}</ul></dd></div>
        {expert && <>
          <div><dt className={dt}>id</dt><dd><code className="break-all text-[11px]">{r.id}</code></dd></div>
          {r.notes && <div><dt className={dt}>備考</dt><dd className="break-words leading-relaxed">{r.notes}</dd></div>}
          {r.callers.length > 0 && <div><dt className={dt}>呼び出し元（x-control-deck-client）</dt><dd className="break-words">{r.callers.join("・")}</dd></div>}
          {r.tools.length > 0 && <div><dt className={dt}>MCP の道具</dt><dd><ul>{r.tools.map((t) => <li key={t}><code className="break-all text-[11px]">{t}</code></li>)}</ul></dd></div>}
          {r.kinds.length > 0 && <div><dt className={dt}>通知の種類</dt><dd className="break-words">{r.kinds.join("・")}</dd></div>}
          {group && <div><dt className={dt}>同じ元・先・道のルート（統廃合の候補）</dt><dd className="mt-1 flex flex-wrap gap-1">{group.routes.filter((id) => id !== r.id).map((id) => (
            <button key={id} type="button" onClick={() => onSelect({ kind: "route", id })} className="min-h-11 rounded-lg border border-zinc-300 px-2 text-[11px] dark:border-zinc-700">{id}</button>))}</dd></div>}
        </>}
      </dl>
      <ExpertHint items={["id・備考", "呼び出し元・道具・通知の種類", "同じ元・先・道のルート"]} />
    </div>
  );
}
