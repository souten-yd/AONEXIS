/** Patent（特許調査・検討）の入口。「案件」「公報」「分析」を切り替える（公報は Knowledge の「資料 › 特許」と同じ一覧。分析はその公報から作る）。
 *  2026-12-26: 毎回 3 行を使っていた頭の説明文をやめた（案件が空のときの案内に書く）。案件は /patents/:id のページで開く
 *  （2026-11-21 利用者「開発フローがフローティングウィンドウになっている。コントロールデックと統合してほしい」）。
 *  PatentBuddy Add-on を本体へ統合したもの。案件の内容は外部へ送らない（AI 支援は Host 管理のローカルモデルだけ）。
 *  案件の一覧は、上に全案件の期限の線（DeadlineRail）、下に期限の近い順のカード（段階の帯つき）。
 *  2026-11-29 利用者「使いやすい UI/UX・見てて楽しくなるデザイン」: 超過した案件が作成順の一覧に埋もれていたのを直した。 */
import { lazy, Suspense, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { patentsApi, type CaseSummary, type PatentMeta } from "../api/patents";
import { useAuth, useToasts } from "../stores";
import { BottomSheet, EmptyState, IconButton, SegmentedTabs, Skeleton, primaryButtonClass } from "../components/ui";
import { IconBookOpen, IconChevronRight, IconFile, IconLock, IconPlus } from "../components/icons";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { PageHeader } from "../components/PageHeader";
import { FlowEntry } from "../features/knowledge/FlowEntry";
import { DeadlineHero, DeadlineRail } from "../features/patents/DeadlineTimeline";
import "../features/patents/patents-desk.css";
import { DeadlineChip, StageTrack, card, errorText, input, urgencyOf } from "../features/patents/shared";
import { PublicationsPanel } from "../features/patents/PublicationsPanel";

const AnalyticsDashboard = lazy(() => import("../features/patents/AnalyticsDashboard").then((m) => ({ default: m.AnalyticsDashboard })));

type Tab = "cases" | "analysis" | "docs";
const TABS: ReadonlyArray<readonly [Tab, string]> = [["cases", "案件"], ["docs", "公報"], ["analysis", "分析"]];
type Order = "deadline" | "updated";
const ORDERS: ReadonlyArray<readonly [Order, string]> = [["deadline", "期限が近い順"], ["updated", "更新が新しい順"]];

/** 期限が近い順: 期限のある案件を近い順（超過が先頭）、期限の無い案件はその後ろに新しい順。 */
function sortCases(cases: CaseSummary[], order: Order) {
  const byUpdated = (a: CaseSummary, b: CaseSummary) => b.updated - a.updated;
  if (order === "updated") return [...cases].sort(byUpdated);
  return [...cases].sort((a, b) => {
    if (a.next_deadline && b.next_deadline) return a.next_deadline.days_left - b.next_deadline.days_left || byUpdated(a, b);
    return a.next_deadline ? -1 : b.next_deadline ? 1 : byUpdated(a, b);
  });
}

export default function PatentsPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const show = useToasts((s) => s.show);
  const can = useAuth((s) => s.can);
  const [params, setParams] = useSearchParams();
  const tab: Tab = (TABS.find(([id]) => id === params.get("tab"))?.[0]) ?? "cases";
  const setTab = (next: Tab) => setParams(next === "cases" ? {} : { tab: next }, { replace: true });
  const [creating, setCreating] = useState(false);
  const [adding, setAdding] = useState<"menu" | "fetch" | "paste" | null>(null);
  const [title, setTitle] = useState("");
  const [order, setOrder] = useState<Order>("deadline");
  const { data: cases, isLoading } = useQuery({ queryKey: ["patents"], queryFn: patentsApi.list });
  const { data: meta } = useQuery({ queryKey: ["patents-meta"], queryFn: patentsApi.meta, staleTime: 30_000 });
  const create = useMutation({
    mutationFn: () => patentsApi.create(title.trim()),
    onSuccess: (c) => {
      setCreating(false);
      setTitle("");
      qc.invalidateQueries({ queryKey: ["patents"] });
      navigate(`/patents/${c.id}`);
    },
    onError: (e) => show(errorText(e), "error"),
  });

  // PC の姿（docs/design-lux-desktop.md・幅 1360px〜）: 案件は盤（期限が主役）、公報は一覧＋詳細、分析は広い格子。それより狭い幅は前のまま。
  const pc = useMediaQuery("(min-width: 1360px)");
  const [hot, setHot] = useState<number | null>(null);
  const docRef = params.get("doc");
  const setDoc = (ref: string | null) => { const next = new URLSearchParams(params); if (ref) next.set("doc", ref); else next.delete("doc"); setParams(next, { replace: !ref }); };
  const header = (
    <PageHeader
      title="Patent"
      actions={can("workflows.edit") && (
        <IconButton variant="primary" label="案件を作成" onClick={() => setCreating(true)}><IconPlus /></IconButton>
      )}
    />
  );
  const sheets = creating && (
    <BottomSheet title="案件を作成" onClose={() => setCreating(false)}>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (title.trim()) create.mutate(); }}>
        <input className={input} autoFocus placeholder="発明の名称" aria-label="発明の名称" value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} />
        <p className="text-xs text-zinc-500">案件の内容は外部へ送りません（AI 支援は手元のモデルだけ）。</p>
        <button className={`${primaryButtonClass} w-full`} disabled={!title.trim() || create.isPending}>作成</button>
      </form>
    </BottomSheet>
  );
  const analysis = (
    <Suspense fallback={<Skeleton className="h-56" />}>
      <AnalyticsDashboard onOpenDocs={() => { setTab("docs"); if (can("workflows.edit")) setAdding("menu"); }} />
    </Suspense>
  );

  if (pc) {
    const split = tab === "docs";
    return (
      <div data-testid="patents-page" data-layout={split ? "split" : tab === "cases" ? "board" : "charts"} className={split ? "flex h-full min-h-0 flex-col" : ""}>
        {header}
        <div className="flex shrink-0 items-center border-b border-zinc-200/70 px-[var(--lx-pad)] py-2.5 dark:border-white/[0.07]">
          <SegmentedTabs tabs={TABS} value={tab} onChange={setTab} ariaLabel="Patent の入口" className="lx-seg w-fit min-w-80" />
        </div>
        {tab === "cases" && (isLoading ? <div className="lx-board"><Skeleton className="h-64" /></div> : (
          <div className="lx-board pt-board" data-testid="patent-board">
            {cases && cases.length > 0 ? (
              <>
                <DeadlineHero cases={cases} hot={hot} onHot={setHot} />
                <section className="lx-section lx-span-8 lx-enter" style={{ "--i": 1 } as React.CSSProperties} data-testid="patent-cases">
                  <div className="lx-section-h">
                    <h2>案件</h2>
                    <span className="lx-section-x"><span className="num">{cases.length} 件</span>
                      {cases.length > 1 && <SegmentedTabs tabs={ORDERS} value={order} onChange={setOrder} ariaLabel="並べ方" className="lx-seg w-fit" />}</span>
                  </div>
                  <ul aria-label="案件" className="pt-cases">
                    {sortCases(cases, order).map((c) => <CaseRow key={c.id} c={c} meta={meta} hot={hot === c.id} onHot={setHot} />)}
                  </ul>
                </section>
                <BoardSide cases={cases} meta={meta} onDocs={() => setTab("docs")} onAnalysis={() => setTab("analysis")} />
              </>
            ) : (
              <>
                <section className="lx-panel lx-span-7 lx-enter" data-hero="" data-testid="patent-empty">
                  <div className="lx-empty">
                    <span className="lx-empty-mark"><IconFile /></span>
                    <p className="lx-empty-t">最初の案件を作りましょう</p>
                    <p className="lx-empty-d">発明の名称から始めて、課題・構成・請求項・先行文献・期限を案件ごとに管理します。期限が決まると、この盤に 1 年先までの線で並びます。</p>
                    {can("workflows.edit") && <div className="lx-empty-acts"><button className="lx-btn" data-primary="" onClick={() => setCreating(true)}>案件を作成</button></div>}
                    <ul className="lx-empty-can">
                      <li>出願日などの出来事を記録すると、期限の目安を自動で出します</li>
                      <li>先行文献の新着を見張り、請求項と照らした対応表を作れます</li>
                      <li>案件の内容は外部へ送りません（AI 支援は手元のモデルだけ）</li>
                    </ul>
                  </div>
                </section>
                <BoardSide cases={[]} meta={meta} span={5} onDocs={() => setTab("docs")} onAnalysis={() => setTab("analysis")} />
              </>
            )}
          </div>
        ))}
        {tab === "analysis" && <div className="pt-charts" data-testid="patent-charts">{analysis}</div>}
        {split && <PublicationsPanel adding={adding} onAdding={setAdding} split docRef={docRef} onDoc={setDoc} onAnalysis={() => setTab("analysis")} />}
        {sheets}
      </div>
    );
  }

  return (
    <div className={`mx-auto p-4 md:p-6 ${tab === "docs" ? "max-w-6xl" : "max-w-5xl"}`}>
      {header}
      <SegmentedTabs tabs={TABS} value={tab} onChange={setTab} ariaLabel="Patent の入口" className="mb-4 max-w-md" />

      {tab === "cases" && (isLoading ? <Skeleton className="h-24" /> : !cases || cases.length === 0 ? (
        <div className="space-y-3">
          <EmptyState actions={can("workflows.edit") && (
            <button className={primaryButtonClass} onClick={() => setCreating(true)}>案件を作成</button>
          )}>案件がありません。発明の名称から始めて、課題・構成・請求項・先行文献・期限を案件ごとに管理します。案件の内容は外部へ送りません。</EmptyState>
          <FlowEntry />
        </div>
      ) : (
        <>
          <DeadlineRail cases={cases} />
          <div className="mb-2 flex items-center gap-2">
            <p className="num min-w-0 flex-1 text-xs text-zinc-500">{cases.length} 件</p>
            {cases.length > 1 && <SegmentedTabs tabs={ORDERS} value={order} onChange={setOrder} ariaLabel="並べ方" className="w-60 max-w-[70%]" />}
          </div>
          <ul aria-label="案件" className="grid gap-3 lg:grid-cols-2">
            {sortCases(cases, order).map((c) => <CaseCard key={c.id} c={c} meta={meta} />)}
          </ul>
          <FlowEntry className="mt-4" />
        </>
      ))}
      {tab === "analysis" && analysis}
      {tab === "docs" && <PublicationsPanel adding={adding} onAdding={setAdding} />}

      {sheets}
    </div>
  );
}

/** PC の盤の案件の行。面を持たず、線で分ける。指した行は、上の期限の線の点が大きくなる。 */
function CaseRow({ c, meta, hot, onHot }: { c: CaseSummary; meta?: PatentMeta; hot: boolean; onHot: (id: number | null) => void }) {
  const stageIndex = meta ? meta.stages.findIndex((s) => s.id === c.stage) : -1;
  const u = c.next_deadline ? urgencyOf(c.next_deadline.days_left) : null;
  return (
    <li className="min-w-0">
      <Link to={`/patents/${c.id}`} className="pt-case group" data-urgency={u ?? undefined} data-hot={hot || undefined}
        onMouseEnter={() => onHot(c.id)} onMouseLeave={() => onHot(null)} onFocus={() => onHot(c.id)} onBlur={() => onHot(null)}>
        <span className="pt-case-t">{c.title}</span>
        <span className="pt-case-stage">
          {stageIndex >= 0 && meta && (
            <>
              <StageTrack index={stageIndex} total={meta.stages.length} className="w-32 shrink-0" />
              <span className="num shrink-0 text-[11px] text-zinc-400">{stageIndex + 1}/{meta.stages.length}</span>
            </>
          )}
          <span className="min-w-0 truncate">{c.stage_label}</span>
        </span>
        <span className="pt-case-due">
          {c.next_deadline ? (
            <><span className="min-w-0 flex-1 truncate">{c.next_deadline.label}</span><DeadlineChip days={c.next_deadline.days_left} /></>
          ) : <span className="text-zinc-400">期限なし</span>}
        </span>
        <IconChevronRight className="shrink-0 text-zinc-400 transition-transform group-hover:translate-x-0.5" aria-hidden />
      </Link>
    </li>
  );
}

/** PC の盤の脇: 段階ごとの件数（どこに溜まっているか）・次の一手・守り。いまある一覧と meta から数えるだけ。 */
function BoardSide({ cases, meta, span = 4, onDocs, onAnalysis }: { cases: CaseSummary[]; meta?: PatentMeta; span?: 4 | 5; onDocs: () => void; onAnalysis: () => void }) {
  const stages = meta?.stages ?? [];
  const count = (id: string) => cases.filter((c) => c.stage === id).length;
  const top = Math.max(1, ...stages.map((s) => count(s.id)));
  return (
    <aside className={`pt-side ${span === 5 ? "lx-span-5" : "lx-span-4"} lx-enter`} style={{ "--i": 2 } as React.CSSProperties} aria-label="案件の今" data-testid="patent-side">
      {cases.length > 0 && stages.length > 0 && (
        <section className="lx-section">
          <div className="lx-section-h"><h2>段階ごと</h2></div>
          <ol className="pt-stages">
            {stages.map((s, i) => {
              const n = count(s.id);
              return (
                <li key={s.id} data-zero={n === 0 || undefined}>
                  <span className="num pt-stages-i">{i + 1}</span><span className="truncate">{s.label}</span>
                  <span className="lx-bar"><i style={{ "--p": n / top } as React.CSSProperties} /></span><span className="num pt-stages-n">{n || ""}</span>
                </li>
              );
            })}
          </ol>
        </section>
      )}
      {cases.length === 0 && stages.length > 0 && (
        <section className="lx-section">
          <div className="lx-section-h"><h2>案件の流れ</h2><span className="lx-section-x num">{stages.length} 段階</span></div>
          <ol className="pt-stages" data-plain="">
            {stages.map((s, i) => <li key={s.id}><span className="num pt-stages-i">{i + 1}</span><span className="truncate">{s.label}</span></li>)}
          </ol>
        </section>
      )}
      <section className="lx-section">
        <div className="lx-section-h"><h2>次の一手</h2></div>
        <FlowEntry />
        <div className="pt-next">
          <button type="button" className="lx-row" onClick={onDocs}><IconBookOpen aria-hidden /><span><b>公報を読む・入れる</b><small>公開データから取得するか、本文・URL を貼って取り込む</small></span><IconChevronRight aria-hidden /></button>
          <button type="button" className="lx-row" onClick={onAnalysis}><IconFile aria-hidden /><span><b>分析を見る</b><small>年ごとの件数・出願人・IPC・似た公報の地図</small></span><IconChevronRight aria-hidden /></button>
        </div>
      </section>
      <section className="lx-section">
        <div className="lx-section-h"><h2>守り</h2></div>
        <p className="pt-guard"><span className="lx-tag" data-tone="lock"><IconLock />守る案件</span>案件の内容は外部へ送りません。AI 支援は手元のモデルだけで動きます。</p>
      </section>
    </aside>
  );
}

/** 案件のカード。左の帯の色で期限の近さ、段階の帯でどこまで進んだか、右下の印で次の期限が分かる。題名は 2 行まで出す。 */
function CaseCard({ c, meta }: { c: CaseSummary; meta?: PatentMeta }) {
  const stageIndex = meta ? meta.stages.findIndex((s) => s.id === c.stage) : -1;
  const u = c.next_deadline ? urgencyOf(c.next_deadline.days_left) : null;
  const edge = u === "over" ? "bg-amber-600" : u === "soon" ? "bg-amber-400" : "bg-transparent";
  return (
    <li className="min-w-0">
      <Link to={`/patents/${c.id}`}
        className={`${card} group relative flex h-full min-h-16 w-full items-center gap-3 overflow-hidden text-left transition hover:border-zinc-300 hover:shadow-md motion-safe:hover:-translate-y-0.5 dark:hover:border-zinc-700`}>
        <span aria-hidden className={`absolute inset-y-0 left-0 w-1 ${edge}`} />
        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 break-words text-sm font-semibold leading-snug">{c.title}</span>
          <span className="mt-2 flex items-center gap-2">
            {stageIndex >= 0 && meta && (
              <>
                <StageTrack index={stageIndex} total={meta.stages.length} className="w-24 shrink-0 min-[380px]:w-32" />
                <span className="num shrink-0 text-[11px] text-zinc-400">{stageIndex + 1}/{meta.stages.length}</span>
              </>
            )}
            <span className="min-w-0 truncate text-xs text-zinc-600 dark:text-zinc-300">{c.stage_label}</span>
          </span>
          {c.next_deadline && (
            <span className="mt-2 flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate text-xs text-zinc-500">{c.next_deadline.label}</span>
              <DeadlineChip days={c.next_deadline.days_left} />
            </span>
          )}
        </span>
        <IconChevronRight className="shrink-0 text-zinc-400 transition-transform group-hover:translate-x-0.5" aria-hidden />
      </Link>
    </li>
  );
}
