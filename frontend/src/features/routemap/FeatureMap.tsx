/** 機能マップ: 機能ごとに「画面・API・ファイル・試験・資料・ルートマップのルート・オプション機能」を引く。
 * 正本は backend/app/feature_map.py（GET /api/v1/feature-map。コードから作る）。画面は読むだけで、ルートマップの部品（検索・要対応の印・RouteRow）を使う。
 * 最初は機能の一覧（まとまりごと）と検索。機能を選ぶと詳細で、ファイルの一覧などは押して開く（エキスパートでは API の全経路も出す）。
 * 根拠: 2026-11-29 利用者「機能マップのようなものがあれば開発が効率的にならないか」。 */
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { EmptyState } from "../../components/ui";
import { useExpert, ExpertHint } from "../../components/ExpertSwitch";
import { OpenBadge, RouteRow } from "./RouteDetail";
import { shortLabel, type RouteMapData } from "./model";

export interface FmApi { method: string; path: string; file: string }
export interface FmFeature {
  id: string; label: string; group: string; summary: string;
  screens: { path: string; file: string; label: string }[]; api: FmApi[]; files: string[]; tests: string[]; e2e: string[];
  docs: string[]; routes: { id: string; area: string; label: string }[]; addons: string[];
}
export interface FeatureMapData {
  features: FmFeature[]; groups: { id: string; label: string }[];
  stats: { features: number; api: number; screens: number; files: number; docs: number; addons: number; routes: number };
  unassigned: { api: string[]; screens: string[]; files: string[]; addons: string[]; docs: string[]; tests: string[]; e2e: string[] };
  problems: { target: string; check: string; detail: string; known: boolean; reason: string }[];
}

const card = "rounded-2xl border border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900";
const chip = "inline-flex items-center gap-1 rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] tabular-nums text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300";

/** 検索に当たる語（機能の名前・説明・id・画面・API・ファイル・試験・資料・ルート・オプション機能）。 */
function haystack(f: FmFeature): { text: string; kind: string }[] {
  return [
    { text: `${f.label} ${f.id} ${f.summary}`, kind: "名前" },
    ...f.screens.map((s) => ({ text: `${s.path} ${s.file} ${s.label}`, kind: "画面" })),
    ...f.api.map((a) => ({ text: `${a.method} ${a.path} ${a.file}`, kind: "API" })),
    ...f.files.map((p) => ({ text: p, kind: "ファイル" })),
    ...[...f.tests, ...f.e2e].map((p) => ({ text: p, kind: "試験" })),
    ...f.docs.map((p) => ({ text: p, kind: "資料" })),
    ...f.routes.map((r) => ({ text: `${r.id} ${r.label}`, kind: "ルート" })),
    ...f.addons.map((p) => ({ text: p, kind: "オプション機能" })),
  ];
}

export function searchFeatures(data: FeatureMapData, query: string): { feature: FmFeature; hits: string[] }[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return data.features.map((feature) => ({ feature, hits: [] }));
  const out: { feature: FmFeature; hits: string[] }[] = [];
  for (const feature of data.features) {
    const rows = haystack(feature).map((h) => ({ ...h, low: h.text.toLowerCase() }));
    const all = rows.map((r) => r.low).join("\n");
    if (!words.every((w) => all.includes(w))) continue;
    const hits = rows.filter((r) => r.kind !== "名前" && words.some((w) => r.low.includes(w))).slice(0, 3).map((r) => `${r.kind}: ${shortLabel(r.text, 56)}`);
    out.push({ feature, hits });
  }
  return out;
}

export function FeatureOverview({ data, q, go }: { data: FeatureMapData; q: string; go: (v: string) => void }) {
  const results = useMemo(() => searchFeatures(data, q), [data, q]);
  const bad = data.problems.filter((p) => !p.known).length;
  const searching = q.trim() !== "";
  return (
    <div className="space-y-4" data-testid="feature-overview">
      <section aria-label="全体" className={`${card} rm-rise flex flex-wrap items-center gap-x-6 gap-y-2 p-4`}>
        <p className="flex items-baseline gap-2">
          <span data-testid="feature-total" className="text-4xl font-semibold tracking-tight tabular-nums">{data.stats.features}</span>
          <span className="text-sm text-zinc-500">の機能に、画面 {data.stats.screens}・API {data.stats.api} 本・ファイル {data.stats.files} 件を結んでいます</span>
        </p>
        {bad > 0
          ? <p className="ml-auto inline-flex min-h-11 items-center gap-2 rounded-xl border border-red-300 bg-red-50 px-3 text-sm font-semibold text-red-700 dark:border-red-500/40 dark:bg-red-500/10 dark:text-red-300"><OpenBadge count={bad} />機能マップにずれ</p>
          : <p data-testid="feature-ok" className="ml-auto inline-flex min-h-11 items-center rounded-xl bg-emerald-50 px-3 text-sm font-medium text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">すべての API・画面・ファイルが、どれかの機能に属しています</p>}
      </section>
      {searching && <p data-testid="feature-count" aria-live="polite" className="px-1 text-xs text-zinc-500">「{q.trim()}」に当たる機能 {results.length} 件</p>}
      {data.groups.map((g) => {
        const rows = results.filter((r) => r.feature.group === g.id);
        if (!rows.length) return null;
        return (
          <section key={g.id} aria-label={g.label}>
            <h2 className="mb-2 px-1 text-sm font-semibold">{g.label}</h2>
            <ul className="rm-feat grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {rows.map(({ feature: f, hits }, i) => (
                <li key={f.id} className="rm-rise" style={{ "--i": i + 1 } as React.CSSProperties}>
                  <button type="button" data-testid={`feature-card-${f.id}`} onClick={() => go(`feature:${f.id}`)}
                    className={`${card} flex h-full w-full flex-col gap-2 p-3 text-left transition duration-200 hover:-translate-y-0.5 hover:border-zinc-400 hover:shadow-md dark:hover:border-zinc-600`}>
                    <span className="break-words text-sm font-semibold leading-5">{f.label}</span>
                    <span className="line-clamp-2 break-words text-xs text-zinc-500">{f.summary}</span>
                    <span className="flex flex-wrap gap-1">
                      {f.screens.length > 0 && <span className={chip}>画面 {f.screens.length}</span>}
                      {f.api.length > 0 && <span className={chip}>API {f.api.length}</span>}
                      <span className={chip}>ファイル {f.files.length}</span>
                      {f.tests.length + f.e2e.length > 0 && <span className={chip}>試験 {f.tests.length + f.e2e.length}</span>}
                      {f.routes.length > 0 && <span className={chip}>ルート {f.routes.length}</span>}
                    </span>
                    {hits.length > 0 && <span className="w-full space-y-0.5 text-[11px] text-zinc-500">{hits.map((h) => <span key={h} className="block truncate">{h}</span>)}</span>}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
      {searching && results.length === 0 && <EmptyState>条件に合う機能はありません</EmptyState>}
    </div>
  );
}

function Fold({ title, count, children, open = false, testId }: { title: string; count: number; children: React.ReactNode; open?: boolean; testId?: string }) {
  if (!count) return null;
  return (
    <details open={open} data-testid={testId} className={`${card} group p-3`}>
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 text-sm font-semibold [&::-webkit-details-marker]:hidden">
        <span aria-hidden className="text-zinc-400 transition-transform group-open:rotate-90">›</span>{title}
        <span className="font-normal tabular-nums text-zinc-500">{count}</span>
      </summary>
      <div className="pt-1">{children}</div>
    </details>
  );
}

const codeList = "space-y-0.5 text-xs [&_code]:break-all";

export function FeatureDetail({ feature: f, routeData, go }: { feature: FmFeature; routeData?: RouteMapData; go: (v: string) => void }) {
  const expert = useExpert();
  const apiGroups = useMemo(() => {
    const map = new Map<string, FmApi[]>();
    for (const a of f.api) { const k = "/" + a.path.split("/").slice(1, 3).join("/"); map.set(k, [...(map.get(k) ?? []), a]); }
    return [...map.entries()];
  }, [f]);
  const routes = routeData ? f.routes.map((r) => routeData.routes.find((x) => x.id === r.id)).filter((r): r is NonNullable<typeof r> => Boolean(r)) : [];
  return (
    <div className="space-y-3" data-testid="feature-detail">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button type="button" data-testid="feature-back" onClick={() => go("features")} className="-ml-2 inline-flex min-h-11 items-center rounded-xl px-3 text-sm text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">← 機能一覧</button>
        <h2 className="min-w-0 flex-1 break-words text-base font-semibold">{f.label}</h2>
        {expert && <code className="text-[11px] text-zinc-400">{f.id}</code>}
      </div>
      <p className="px-1 text-sm text-zinc-600 dark:text-zinc-300">{f.summary}</p>
      {f.screens.length > 0 && (
        <section aria-label="画面" className={`${card} p-3`}>
          <h3 className="mb-1 text-sm font-semibold">画面</h3>
          <ul className="space-y-0.5">{f.screens.map((s) => (
            <li key={s.path} className="flex min-h-11 flex-wrap items-center gap-x-3 text-xs">
              <Link to={s.path.includes(":") ? "/" : s.path} className="font-medium text-accent-600 hover:underline dark:text-accent-400">{s.path}{s.label && ` （${s.label}）`}</Link>
              <code className="break-all text-zinc-500">{s.file}</code>
            </li>))}</ul>
        </section>
      )}
      <Fold title="API" count={f.api.length} open testId="feature-api">
        <ul className={codeList}>{apiGroups.map(([k, rows]) => (
          <li key={k} className="py-0.5"><code className="font-medium">{k}</code> <span className="tabular-nums text-zinc-500">{rows.length} 本</span>
            {expert && <ul className="mt-0.5 space-y-0.5 pl-3 text-zinc-500">{rows.map((a) => <li key={a.method + a.path}><code>{a.method} {a.path}</code></li>)}</ul>}
          </li>))}</ul>
      </Fold>
      {routes.length > 0 && (
        <Fold title="ルートマップのルート" count={routes.length} open testId="feature-routes">
          <ul>{routes.map((r) => <RouteRow key={r.id} route={r} data={routeData!} onSelect={() => go(`area:${r.area}`)} lockMark={false} />)}</ul>
        </Fold>
      )}
      <Fold title="ファイル" count={f.files.length} testId="feature-files"><ul className={codeList}>{f.files.map((p) => <li key={p}><code>{p}</code></li>)}</ul></Fold>
      <Fold title="試験（backend）" count={f.tests.length}><ul className={codeList}>{f.tests.map((p) => <li key={p}><code>{p}</code></li>)}</ul></Fold>
      <Fold title="E2E" count={f.e2e.length}><ul className={codeList}>{f.e2e.map((p) => <li key={p}><code>{p}</code></li>)}</ul></Fold>
      <Fold title="資料" count={f.docs.length}><ul className={codeList}>{f.docs.map((p) => <li key={p}><code>{p}</code></li>)}</ul></Fold>
      <Fold title="オプション機能" count={f.addons.length}><ul className={codeList}>{f.addons.map((p) => <li key={p}><code>{p}</code></li>)}</ul></Fold>
      {!expert && <ExpertHint items={["API の全経路", "機能の id"]} />}
    </div>
  );
}
