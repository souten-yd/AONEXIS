/** 特許の案件ページ（/patents/:id）。浮いたシートではなく AONEXIS のページとして開く
 *  （2026-11-21 利用者「開発フローがフローティングウィンドウになっている。コントロールデックと統合してほしい」）。
 *  2026-12-26 の刷新（docs/design-knowledge-ux.md §7）:
 *  - 頭は「いま」のカード 1 枚（どの幅でも同じ）: 段階・次にやること・その段階で使う区画へのボタン・次の期限・未処理の候補の数。
 *    前は段階の帯・期限の帯（〜1279px）・右の欄（1280px〜）に同じ事が分かれていた。
 *  - 区画は 6 つ（概要・ヒアリング・請求項・先行文献・期限・AI 支援）。「文献」「ウォッチ」「分析」は「先行文献」の 1 つの流れにまとめた。
 *    PC（1024px〜）は左に区画の一覧、それより狭い幅は折り返す札（390px で 1 行・320px で 2 行。横に隠さない）。
 *  旧 URL（?s=refs|watch|similar）は ?s=prior へ移す。 */
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { patentsApi, type CaseDetail, type PatentMeta } from "../api/patents";
import { useAuth, useToasts } from "../stores";
import { ConfirmDialog, DropdownMenu, EmptyState, Skeleton, primaryButtonClass, type MenuItem } from "../components/ui";
import { IconChevronLeft, IconChevronRight, IconDots, IconLock } from "../components/icons";
import { useMediaQuery } from "../hooks/useMediaQuery";
import "../features/patents/patents-desk.css";
import { PageHeader } from "../components/PageHeader";
import { AssistTab, ClaimsTab, DeadlinesTab, HearingTab, SummaryTab } from "../features/patents/CaseSections";
import { PriorArtSection, pendingHits, watchesKey } from "../features/patents/CasePriorArt";
import { DeadlineChip, StageTrack, card, daysText, errorText, needsAction, sortDeadlines } from "../features/patents/shared";

type Section = "summary" | "hearing" | "claims" | "prior" | "deadlines" | "assist";
const SECTIONS: ReadonlyArray<readonly [Section, string]> = [
  ["summary", "概要"], ["hearing", "ヒアリング"], ["claims", "請求項"], ["prior", "先行文献"], ["deadlines", "期限"], ["assist", "AI 支援"],
];
const SECTION_HINT: Record<Section, string> = {
  summary: "発明の名称・段階・課題と解決手段",
  hearing: "発明を話して記録し、AI で整理する",
  claims: "請求項の版と構成要件、クレームチャート",
  prior: "登録した文献・候補（新着と近い公報）・自分で探す",
  deadlines: "出来事の記録と期限の目安",
  assist: "ローカルの AI による下書きと確認",
};
/** 旧い区画の名前（文献・ウォッチ・分析）は「先行文献」へ */
const LEGACY_SECTION: Record<string, Section> = { refs: "prior", watch: "prior", similar: "prior" };
/** 段階ごとに、いま使う区画とボタンの言葉（backend/app/patents/domain.py の STAGES の id）。知らない段階はボタンを出さない。 */
const STAGE_ACTION: Record<string, readonly [Section, string]> = {
  disclosure: ["hearing", "話して記録する"], prior_art: ["prior", "先行文献を探す"], patentability: ["claims", "請求項と文献を照らす"],
  strategy: ["assist", "AI 支援で方針を整理する"], drafting: ["claims", "請求項を書く"], filing: ["deadlines", "出願日を記録する"],
  publication: ["deadlines", "期限を確かめる"], exam_request: ["deadlines", "期限を確かめる"], office_action: ["assist", "AI 支援で応答を下書きする"],
  allowance: ["deadlines", "期限を確かめる"], registered: ["prior", "新着を見張る"],
};

export default function PatentCasePage() {
  const { id: raw } = useParams();
  const id = Number(raw);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const show = useToasts((s) => s.show);
  const can = useAuth((s) => s.can);
  const editable = can("workflows.edit");
  const [params, setParams] = useSearchParams();
  const rawSection = params.get("s") ?? "";
  const section: Section = (SECTIONS.find(([s]) => s === rawSection)?.[0]) ?? LEGACY_SECTION[rawSection] ?? "summary";
  const setSection = (next: Section) => setParams(next === "summary" ? {} : { s: next }, { replace: true });
  useEffect(() => { if (LEGACY_SECTION[rawSection]) setParams({ s: LEGACY_SECTION[rawSection] }, { replace: true }); }, [rawSection]); // eslint-disable-line react-hooks/exhaustive-deps
  // 未処理の候補（ウォッチの新着）の数。「先行文献」の区画と同じ問い合わせを使い回す
  const watches = useQuery({ queryKey: watchesKey(id), queryFn: () => patentsApi.watches(id), enabled: Number.isFinite(id), staleTime: 30_000 });
  const pending = pendingHits(watches.data?.hits).length;
  const [deleting, setDeleting] = useState(false);
  const { data: meta } = useQuery({ queryKey: ["patents-meta"], queryFn: patentsApi.meta, staleTime: 30_000 });
  const { data: c, isError } = useQuery({
    queryKey: ["patent", id],
    queryFn: () => patentsApi.get(id),
    enabled: Number.isFinite(id),
    // AI 支援の実行中だけ見に行く
    refetchInterval: (q) => (q.state.data?.assists.some((a) => a.status === "queued" || a.status === "running") ? 3000 : false),
  });
  const set = (next: CaseDetail) => {
    qc.setQueryData(["patent", id], next);
    qc.invalidateQueries({ queryKey: ["patents"] });
  };
  const fail = (e: unknown) => show(errorText(e), "error");
  const remove = useMutation({
    mutationFn: () => patentsApi.remove(id),
    onSuccess: () => { show("削除しました"); qc.invalidateQueries({ queryKey: ["patents"] }); navigate("/patents", { replace: true }); },
    onError: fail,
  });
  const stageIndex = meta && c ? meta.stages.findIndex((s) => s.id === c.stage) : -1;
  const nextStage = meta && stageIndex >= 0 ? meta.stages[stageIndex + 1] : undefined;
  const advance = useMutation({
    mutationFn: () => patentsApi.patch(id, { stage: nextStage!.id }),
    onSuccess: (next) => { set(next); show(`「${next.stage_label}」へ進めました`); },
    onError: fail,
  });
  const menu: MenuItem[] = [
    ...(nextStage ? [{ label: `次の段階へ（${nextStage.label}）`, onSelect: () => advance.mutate() }] : []),
    { label: "案件を削除", danger: true, separated: Boolean(nextStage), onSelect: () => setDeleting(true) },
  ];

  const back = (
    <Link to="/patents" aria-label="Patent の一覧へ" title="Patent の一覧へ"
      className="cd-icon-button relative -ml-1 grid h-10 w-10 shrink-0 place-items-center rounded-full text-lg text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100">
      <IconChevronLeft />
    </Link>
  );

  // PC の姿（docs/design-lux-desktop.md 4.3・幅 1360px〜）: 案件の机。左に区画、中央に本文、右に「いま」（段階・次にやること・期限・守り）。
  const pc = useMediaQuery("(min-width: 1360px)");
  const header = (
    <PageHeader title={c?.title ?? "案件"} leading={back} actions={editable && c && (
      <DropdownMenu ariaLabel="案件のその他の操作" trigger={<IconDots />} items={menu} />
    )} />
  );
  const failed = (
    <EmptyState actions={<Link to="/patents" className="text-sm text-accent-700 dark:text-accent-300">一覧へ戻る</Link>}>
      案件を開けませんでした。削除されたか、見る権限がありません。
    </EmptyState>
  );
  const body = c && meta && (
    <>
      <header className="mb-4">
        <h2 id="patent-section-title" className="text-base font-semibold">{SECTIONS.find(([s]) => s === section)?.[1]}</h2>
        <p className="mt-0.5 text-xs text-zinc-500">{SECTION_HINT[section]}</p>
      </header>
      {section === "summary" && <SummaryTab c={c} meta={meta} editable={editable} onSaved={set} onError={fail} />}
      {section === "hearing" && <HearingTab c={c} meta={meta} editable={editable} onSaved={set} onError={fail} onOpenAssist={() => setSection("assist")} />}
      {section === "claims" && <ClaimsTab c={c} meta={meta} editable={editable} onSaved={set} onError={fail} />}
      {section === "prior" && <PriorArtSection c={c} meta={meta} editable={editable} onSaved={set} onError={fail} />}
      {section === "deadlines" && <DeadlinesTab c={c} meta={meta} editable={editable} onSaved={set} onError={fail} />}
      {section === "assist" && <AssistTab c={c} meta={meta} editable={editable} onSaved={set} onError={fail} />}
    </>
  );
  const confirm = deleting && (
    <ConfirmDialog title="案件を削除しますか？" message="期限・請求項の版・先行文献・AI 支援の記録も削除されます。取り込んだ文献は残ります。取り消せません。"
      confirmLabel="削除する" busy={remove.isPending} onConfirm={() => remove.mutate()} onClose={() => setDeleting(false)} />
  );

  if (pc) {
    return (
      <div data-testid="patent-case" data-layout="desk" className="flex h-full min-h-0 flex-col">
        {header}
        {isError ? <div className="p-[var(--lx-pad)]">{failed}</div> : !c || !meta ? <div className="p-[var(--lx-pad)]"><Skeleton className="h-64" /></div> : (
          <div className="pt-desk">
            <div className="pt-desk-nav">
              <p className="lx-eyebrow">区画</p>
              <SectionNav value={section} onChange={setSection} pending={pending} rich />
            </div>
            <section aria-labelledby="patent-section-title" className="pt-desk-main" data-testid="patent-desk-main">
              <div key={section} className="pt-desk-paper lx-enter">{body}</div>
            </section>
            <CaseSide meta={meta} c={c} pending={pending} section={section} onOpen={setSection} />
          </div>
        )}
        {confirm}
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-5xl p-4 md:p-6">
      {header}
      {isError ? failed : !c || !meta ? <Skeleton className="h-64" /> : (
        <>
          <NowCard meta={meta} c={c} pending={pending} section={section} onOpen={setSection} />
          <SectionTabs value={section} onChange={setSection} pending={pending} />
          <div className="items-start lg:grid lg:grid-cols-[11rem_minmax(0,1fr)] lg:gap-6">
            <SectionNav value={section} onChange={setSection} pending={pending} />
            <section aria-labelledby="patent-section-title" className={`${card} min-w-0 md:p-5`}>
              {body}
            </section>
          </div>
        </>
      )}
      {confirm}
    </div>
  );
}

/** PC の机の右: 「いま」。NowCard と同じ値を、段階・次にやること・期限・候補・守り・数の区画に分けて並べる（面を持たない）。 */
function CaseSide({ meta, c, pending, section, onOpen }: { meta: PatentMeta; c: CaseDetail; pending: number; section: Section; onOpen: (s: Section) => void }) {
  const index = Math.max(0, meta.stages.findIndex((s) => s.id === c.stage));
  const total = meta.stages.length;
  const nextStage = meta.stages[index + 1];
  const deadlines = sortDeadlines(c.deadlines);
  const action = STAGE_ACTION[c.stage];
  const facts: [string, number, Section][] = [["請求項の版", c.claims.length, "claims"], ["登録した文献", c.refs.length, "prior"], ["出来事", c.events.length, "deadlines"], ["AI 支援", c.assists.length, "assist"]];
  return (
    <aside aria-label="いま" data-testid="patent-now" className="pt-desk-side">
      <section className="lx-section">
        <div className="lx-section-h"><h2>段階</h2><span className="lx-section-x num">{index + 1}/{total}</span></div>
        <p className="pt-stage-now">{c.stage_label}</p>
        <StageTrack index={index} total={total} labels={meta.stages.map((s) => s.label)} className="mt-3" />
        {nextStage && <p className="pt-none mt-2 !pl-0">次は {nextStage.label}</p>}
      </section>
      {c.stage_info && (
        <section className="lx-section">
          <div className="lx-section-h"><h2>次にやること</h2></div>
          <p className="pt-goal" data-testid="patent-now-goal">{c.stage_info.goal}</p>
          {action && section !== action[0] && (
            <button type="button" className="lx-btn mt-3" data-primary="" onClick={() => onOpen(action[0])} data-testid="patent-now-action">
              {action[1]}<IconChevronRight aria-hidden />
            </button>
          )}
        </section>
      )}
      <section className="lx-section">
        <div className="lx-section-h"><h2>近い期限</h2>{deadlines.length > 0 && <button type="button" className="lx-section-x lx-more" onClick={() => onOpen("deadlines")}>すべて<IconChevronRight /></button>}</div>
        {deadlines.length === 0 ? <p className="pt-none !pl-0">まだ期限はありません。出願日などの出来事を「期限」に記録すると、目安が出ます。</p> : (
          <ul className="pt-due">
            {deadlines.slice(0, 4).map((d, i) => (
              <li key={d.key}>
                <button type="button" className="lx-row" data-alert={needsAction(d.days_left) || undefined} onClick={() => onOpen("deadlines")}
                  aria-label={i === 0 ? `次の期限: ${d.label}、${daysText(d.days_left)}。期限を開く` : `${d.label}、${daysText(d.days_left)}。期限を開く`}>
                  <span className="min-w-0 flex-1"><span className="block truncate">{d.label}</span><span className="num block text-xs text-zinc-500">{d.due}</span></span>
                  <DeadlineChip days={d.days_left} />
                </button>
              </li>
            ))}
          </ul>
        )}
        {deadlines.length > 4 && <p className="pt-none !pl-0 num">ほか {deadlines.length - 4} 件</p>}
      </section>
      {pending > 0 && (
        <section className="lx-section">
          <div className="lx-section-h"><h2>先行文献の候補</h2></div>
          <button type="button" onClick={() => onOpen("prior")} data-testid="patent-now-pending" aria-label={`先行文献の候補が ${pending} 件あります。先行文献を開く`} className="lx-row pt-pending">
            <span className="min-w-0 flex-1">新しい候補 <span className="num font-semibold">{pending}</span> 件</span><IconChevronRight aria-hidden />
          </button>
        </section>
      )}
      <section className="lx-section">
        <div className="lx-section-h"><h2>この案件</h2></div>
        <div className="pt-facts">
          {facts.map(([k, v, to]) => (
            <button key={k} type="button" className="lx-stat" onClick={() => onOpen(to)}><span className="k">{k}</span><span className="v">{v}</span></button>
          ))}
        </div>
      </section>
      <section className="lx-section">
        <div className="lx-section-h"><h2>守り</h2></div>
        <p className="pt-guard"><span className="lx-tag" data-tone="lock"><IconLock />守る案件</span>案件の内容は外部へ送りません。</p>
        <p className="pt-guard mt-1.5">{meta.local_ai_available ? "AI 支援は、手元のモデルだけで動きます。" : "手元のモデルが無いので、AI 支援は使えません（Models で登録すると使えます）。"}</p>
      </section>
    </aside>
  );
}

/** 「いま」のカード: 段階（帯）・次にやること・その段階で使う区画へのボタン・次の期限・未処理の候補。
 *  空の物は出さない（期限が無ければ期限の行は無い）。過ぎた・14 日以内の期限は琥珀色の枠で知らせる。 */
function NowCard({ meta, c, pending, section, onOpen }: { meta: PatentMeta; c: CaseDetail; pending: number; section: Section; onOpen: (s: Section) => void }) {
  const index = Math.max(0, meta.stages.findIndex((s) => s.id === c.stage));
  const total = meta.stages.length;
  const nextStage = meta.stages[index + 1];
  const deadlines = sortDeadlines(c.deadlines);
  const next = deadlines[0];
  const alert = next ? needsAction(next.days_left) : false;
  const action = STAGE_ACTION[c.stage];
  const chipRow = "flex min-h-11 min-w-0 items-center gap-2 rounded-xl border px-3 py-1.5 text-left text-sm transition-colors";
  return (
    <section aria-label="いま" data-testid="patent-now" className={`${card} mb-4 space-y-3`}>
      <div>
        <p className="flex items-baseline gap-2 text-sm">
          <span className="num shrink-0 text-xs font-medium text-zinc-500">{index + 1}/{total}</span>
          <span className="min-w-0 truncate font-medium">{c.stage_label}</span>
          {nextStage && <span className="ml-auto hidden shrink-0 text-xs text-zinc-500 sm:inline">次は {nextStage.label}</span>}
        </p>
        <StageTrack index={index} total={total} labels={meta.stages.map((s) => s.label)} className="mt-2" />
      </div>
      {c.stage_info && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <p className="min-w-0 flex-1 basis-64 text-sm leading-relaxed" data-testid="patent-now-goal">
            <span className="mr-2 text-xs font-semibold text-zinc-500">次にやること</span>{c.stage_info.goal}
          </p>
          {action && section !== action[0] && (
            <button type="button" className={`${primaryButtonClass} shrink-0`} onClick={() => onOpen(action[0])} data-testid="patent-now-action">
              {action[1]}<IconChevronRight aria-hidden />
            </button>
          )}
        </div>
      )}
      {(next || pending > 0) && (
        <div className="flex flex-wrap gap-2">
          {next && (
            <button type="button" aria-label={`次の期限: ${next.label}、${daysText(next.days_left)}。期限を開く`} onClick={() => onOpen("deadlines")}
              className={`${chipRow} flex-1 basis-64 ${alert ? "border-amber-400/60 bg-amber-50 dark:border-amber-500/40 dark:bg-amber-900/15" : "border-zinc-200 hover:border-zinc-300 dark:border-zinc-800 dark:hover:border-zinc-700"}`}>
              <span className="min-w-0 flex-1">
                <span className="block text-[11px] font-semibold text-zinc-500">次の期限{deadlines.length > 1 && <span className="num font-normal">（ほか {deadlines.length - 1} 件）</span>}</span>
                <span className="block truncate">{next.label}<span className="num ml-2 text-xs text-zinc-500">{next.due}</span></span>
              </span>
              <DeadlineChip days={next.days_left} />
              <IconChevronRight aria-hidden className="shrink-0 text-zinc-400" />
            </button>
          )}
          {pending > 0 && (
            <button type="button" onClick={() => onOpen("prior")} data-testid="patent-now-pending" aria-label={`先行文献の候補が ${pending} 件あります。先行文献を開く`}
              className={`${chipRow} border-accent-500/40 bg-accent-50 dark:border-accent-400/40 dark:bg-accent-500/10`}>
              <span className="min-w-0 flex-1">新しい候補 <span className="num font-semibold">{pending}</span> 件</span>
              <IconChevronRight aria-hidden className="shrink-0 text-zinc-400" />
            </button>
          )}
        </div>
      )}
    </section>
  );
}

/** 未処理の候補の数の印（区画の札の横）。 */
function PendingMark({ n }: { n: number }) {
  if (n <= 0) return null;
  return <span className="num ml-1 inline-grid h-5 min-w-5 place-items-center rounded-full bg-accent-600 px-1 text-[11px] font-semibold text-white" aria-label={`未処理 ${n} 件`}>{n}</span>;
}

/** 区画の札（〜1023px）。ラベルは切らず・隠さず、入りきらない幅では折り返す（390px で 1 行・320px で 2 行）。 */
function SectionTabs({ value, onChange, pending }: { value: Section; onChange: (s: Section) => void; pending: number }) {
  return (
    <div role="group" aria-label="案件の区画" data-testid="patent-section-tabs" className="mb-4 flex flex-wrap gap-1 rounded-xl bg-zinc-100 p-1 lg:hidden dark:bg-zinc-800/80">
      {SECTIONS.map(([id, label]) => (
        <button key={id} type="button" aria-pressed={value === id} onClick={() => onChange(id)}
          className={`inline-flex min-h-11 flex-auto items-center justify-center whitespace-nowrap rounded-lg px-2 text-xs font-medium transition ${value === id
            ? "bg-white text-zinc-900 shadow-sm dark:bg-zinc-950 dark:text-zinc-50" : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"}`}>
          {label}{id === "prior" && <PendingMark n={pending} />}
        </button>
      ))}
    </div>
  );
}

/** PC の左の区画一覧。上下の矢印キーで移れる。 */
function SectionNav({ value, onChange, pending, rich = false }: { value: Section; onChange: (s: Section) => void; pending: number; rich?: boolean }) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKey = (e: KeyboardEvent, i: number) => {
    const step = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const next = (i + step + SECTIONS.length) % SECTIONS.length;
    onChange(SECTIONS[next][0]);
    refs.current[next]?.focus();
  };
  return (
    <nav aria-label="案件の区画" className={rich ? "pt-sections" : "sticky top-4 hidden lg:block"}>
      <ul className="space-y-1">
        {SECTIONS.map(([id, label], i) => {
          const active = id === value;
          return (
            <li key={id}>
              <button ref={(el) => { refs.current[i] = el; }} type="button" aria-current={active ? "page" : undefined}
                tabIndex={active ? 0 : -1} onClick={() => onChange(id)} onKeyDown={(e) => onKey(e, i)}
                className={`flex min-h-11 w-full items-center rounded-xl px-3 text-left text-sm transition-colors ${active
                  ? "bg-accent-50 font-medium text-accent-700 dark:bg-accent-600/15 dark:text-accent-300"
                  : "text-zinc-700 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800/70"}`}>
                {rich ? <span className="min-w-0"><span className="flex items-center">{label}{id === "prior" && <PendingMark n={pending} />}</span><small>{SECTION_HINT[id]}</small></span>
                  : <>{label}{id === "prior" && <PendingMark n={pending} />}</>}
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
