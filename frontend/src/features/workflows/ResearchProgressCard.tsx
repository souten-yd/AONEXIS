/** Only show denominators from the server, not timers or model confidence. */
import type { DeepResearchResult, ResearchProgress } from "./chatState";
import { useExpert } from "../../components/ExpertSwitch";
import { LiveChoiceLine, type Rerun } from "./ResearchShape";
import { ResearchEvidencePanel } from "./ResearchEvidencePanel";

const STAGES = [
  ["strategy", "戦略策定"], ["collection", "情報収集"],
  ["analysis", "要約・分析"], ["verification", "根拠検証"],
] as const;
type Stage = (typeof STAGES)[number][0];
const phases: Record<string, Stage> = {
  preview: "strategy", plan: "strategy", plan_fallback: "strategy", style: "strategy", plan_ready: "strategy",
  round: "collection", search: "collection", fetch: "collection", github: "collection",
  notes: "collection", assess: "collection", coverage: "collection", snowball: "collection", snowball_done: "collection",
  discover: "collection", discovered: "collection", synthesize: "analysis", section_ready: "analysis", synthesize_missing: "analysis", links: "verification", verify: "verification", verify_claims: "verification",
};
const unitLabels: Record<string, string> = { steps: "工程", search_calls: "台帳単位", sections: "章", claims: "件" };
const countPrefix: Record<string, string> = { search_calls: "探索枠 ", sections: "完結した章 ", claims: "初回判定 " };

function revision(event: ResearchProgress): number {
  const raw = event.details?.research_progress as { revision?: unknown } | undefined;
  return typeof raw?.revision === "number" && Number.isSafeInteger(raw.revision) && raw.revision > 0 ? raw.revision : 0;
}

export function restoreResearchProgress(existing: ResearchProgress[] | undefined, raw: unknown): ResearchProgress[] | undefined {
  if (!Array.isArray(raw) || raw.length > 4) return existing;
  const events = raw.filter((value): value is ResearchProgress => value != null
    && typeof value.phase === "string" && typeof value.label === "string"
    && typeof value.iteration === "number" && revision(value) > 0);
  return events.length ? [...(existing ?? []), ...events] : existing;
}

export function isDeepPhase(events: readonly ResearchProgress[] = []) {
  return events.some((e) => e.phase === "plan_ready" || e.phase === "verify_claims" || e.details?.research_progress != null);
}

/** 黙って欠けさせないための知らせ: 固定の検索語に落ちた理由と、書けなかった章（最後の知らせが正）。 */
function researchNotices(events: readonly ResearchProgress[]): string[] {
  const out: string[] = [];
  const plan = events.find((e) => e.phase === "plan_fallback");
  if (plan) out.push(plan.label);
  const missing = [...events].reverse().find((e) => Array.isArray(e.details?.sections_missing))?.details?.sections_missing;
  const titles = Array.isArray(missing) ? missing.filter((t): t is string => typeof t === "string") : [];
  if (titles.length) out.push(`書けなかった章: ${titles.join("、")}`);
  return out;
}

/** 見つけた言葉と、書けた所。照合の前の途中の内容なので、報告が出来たら消える（報告が正）。 */
function ResearchDraft({ events, streaming }: { events: readonly ResearchProgress[]; streaming?: boolean }) {
  const strings = (value: unknown) => (Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : []);
  const words = [...new Set(events.filter((e) => e.phase === "discovered").flatMap((e) => strings(e.details?.words)))];
  const parts = events.filter((e) => e.phase === "section_ready" && typeof e.details?.title === "string" && typeof e.details?.text === "string")
    .map((e) => ({ title: e.details!.title as string, lines: (e.details!.text as string).split("\n").map((l) => l.replace(/^[-*]\s*/, "").replace(/\[\d+\]/g, "").trim()).filter(Boolean) }));
  if (!words.length && !parts.length) return null;
  return (
    <div data-research-draft className="mt-2 border-t border-zinc-200 pt-2 text-xs dark:border-zinc-700">
      {words.length > 0 && <p className="break-words"><span className="text-zinc-500">見つけた言葉 </span>{words.join("・")}</p>}
      {parts.length > 0 && <p className="mt-1 text-[11px] text-zinc-500">{streaming ? "書けた所から出しています。根拠との照合はこれからです。" : "途中までの内容です。根拠との照合は終わっていません。"}</p>}
      {parts.map((part, i) => (
        <details key={part.title} open={i === parts.length - 1} className="mt-1">
          <summary className="cursor-pointer py-1 font-medium">{part.title}<span className="ml-1 font-normal text-zinc-500">{part.lines.length} 件</span></summary>
          <ul className="list-disc space-y-0.5 pl-5">{part.lines.map((line) => <li key={line} className="break-words">{line}</li>)}</ul>
        </details>
      ))}
    </div>
  );
}

export function ResearchProgressCard({ events = [], status, streaming, onRerun }: {
  events?: readonly ResearchProgress[]; status?: string; streaming?: boolean;
  /** 止めた・失敗した調査を、勧められた形で調べ直す */
  onRerun?: Rerun;
}) {
  const stages = new Set(STAGES.map(([id]) => id));
  const seen = new Map<Stage, { count?: { done: number; total: number; unit: string }; complete?: boolean }>();
  let current: Stage | undefined;
  let latestRevision = 0;
  const revisions = new Map<Stage, number>();
  for (const event of events) {
    const raw = event.details?.research_progress as { stage?: Stage; completed?: unknown; total?: unknown; unit?: unknown } | undefined;
    const id = raw?.stage && stages.has(raw.stage) ? raw.stage : Object.prototype.hasOwnProperty.call(phases, event.phase) ? phases[event.phase] : undefined;
    if (!id) continue;
    const rev = revision(event);
    if ((revisions.get(id) ?? 0) > rev) continue;
    revisions.set(id, rev);
    if (rev >= latestRevision && STAGES.findIndex(([stage]) => stage === id) >= STAGES.findIndex(([stage]) => stage === current)) {
      current = id;
      latestRevision = rev;
    }
    const done = raw?.completed, total = raw?.total, unit = raw?.unit;
    const count = typeof done === "number" && Number.isSafeInteger(done) && done >= 0
      && typeof total === "number" && Number.isSafeInteger(total) && total > 0 && done <= total
      && typeof unit === "string" && Object.prototype.hasOwnProperty.call(unitLabels, unit) ? { done, total, unit } : undefined;
    const previous = seen.get(id);
    const stableCount = previous?.count && count && previous.count.unit === count.unit && previous.count.total === count.total
      ? { ...count, done: Math.max(count.done, previous.count.done) } : count ?? previous?.count;
    seen.set(id, { count: stableCount, complete: event.phase === "plan_ready" || previous?.complete });
  }
  const expert = useExpert();
  const terminal = status === "canceled" || status === "failed" || status === "interrupted";
  const success = !streaming && status === "completed";
  return (
    <section aria-label="調査の進捗" className="my-1 w-full max-w-xl min-w-0 rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700">
      <h3 className="text-xs font-semibold">調査の進捗</h3>
      <LiveChoiceLine events={events} streaming={streaming} onRerun={onRerun} />
      {researchNotices(events).map((text) => <p key={text} role="status" className="mt-0.5 break-words text-[11px] text-amber-600 dark:text-amber-400">{text}</p>)}
      {expert && <p className="mt-0.5 text-[11px] text-zinc-500">根拠充足率: 未計測</p>}
      {seen.get("verification")?.count && (
        <p className="mt-0.5 text-[11px] text-zinc-500">判定数には、根拠を確認できなかったものも含みます。</p>
      )}
      <ol className="mt-2 grid min-w-0 grid-cols-1 gap-x-4 gap-y-1.5 sm:grid-cols-2">
        {STAGES.map(([id, label], idx) => {
          const value = seen.get(id);
          const done = Boolean(value?.complete || (value && (success || STAGES.findIndex(([x]) => x === current) > idx)));
          const active = current === id && Boolean(streaming) && !done;
          const count = value?.count;
          // 「十分」判定などで枠を残して終えた収集は、途中停止に見えないよう理由を言葉にする
          const early = id === "collection" && done && !terminal && count?.unit === "search_calls" && count.done < count.total;
          const state = terminal && current === id && !done ? "中断" : done ? (id === "analysis" || id === "verification" ? "工程終了" : "完了") : active ? "実行中" : success ? "未実施" : current === undefined && idx === 0 && streaming ? "開始待ち" : "待機";
          return (
            <li className="min-w-0" key={id} data-research-stage={id}>
              <div className="flex flex-wrap justify-between gap-x-2 text-[11px]"><span>{label}</span>
                <span className="tabular-nums text-zinc-600 dark:text-zinc-300">{early && count ? `十分な資料で終了（${count.done} 回）` : <>{count ? `${countPrefix[count.unit] ?? ""}${count.done}/${count.total} ${unitLabels[count.unit]} · ` : ""}{state}</>}</span>
              </div>
              {(count || active) && !early && <progress aria-label={label} className="block h-1.5 w-full accent-accent-500 motion-reduce:transition-none"
                value={count?.done} max={count?.total} />}
            </li>
          );
        })}
      </ol>
      {!success && <ResearchDraft events={events} streaming={streaming} />}
    </section>
  );
}

const STAGE_LABEL: Record<Stage, string> = { strategy: "戦略策定", collection: "情報収集", analysis: "要約・分析", verification: "根拠検証" };

/** 工程ごとの所要（秒）。stage_log の「段の開始からの秒」を、次の工程の開始までの差にする。 */
export function stageSeconds(research: DeepResearchResult): { stage: Stage; seconds: number }[] {
  const log = research.stage_log;
  if (!Array.isArray(log) || !log.length) return [];
  const starts = new Map<Stage, number>();
  for (const row of log) {
    const id = typeof row?.phase === "string" && Object.prototype.hasOwnProperty.call(phases, row.phase) ? phases[row.phase] : undefined;
    if (id && typeof row.t === "number" && !starts.has(id)) starts.set(id, row.t);
  }
  const order = STAGES.map(([id]) => id).filter((id) => starts.has(id));
  const end = typeof research.elapsed_s === "number" ? research.elapsed_s : log[log.length - 1]?.t ?? 0;
  return order.map((id, i) => ({ stage: id, seconds: Math.max(0, (i + 1 < order.length ? starts.get(order[i + 1])! : end) - starts.get(id)!) }));
}

const fmt = (s: number) => (s >= 60 ? `${Math.floor(s / 60)}分${Math.round(s % 60)}秒` : `${Math.round(s)}秒`);

/** 完了後に返信の下へ残す 1 行（開けば工程ごとの秒）。 */
export function ResearchSummaryLine({ research, hideEvidence = false }: { research?: DeepResearchResult; hideEvidence?: boolean }) {
  if (!research) return null;
  const rows = stageSeconds(research);
  if (!rows.length) return null;
  const total = typeof research.elapsed_s === "number" ? research.elapsed_s : rows.reduce((a, r) => a + r.seconds, 0);
  return (
    <details data-research-summary className="my-1 w-fit max-w-full rounded-lg border border-zinc-200 px-2.5 py-1 text-[11px] text-zinc-600 open:w-full dark:border-zinc-700 dark:text-zinc-300">
      <summary className="cursor-pointer tabular-nums">調査 {fmt(total)} · 探索 {research.search_calls} 回{research.stop?.reason === "sufficient" ? "（十分な資料で終了）" : ""}</summary>
      <ul className="mt-1 grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        {rows.map((r) => <li key={r.stage} className="flex justify-between gap-2 tabular-nums"><span>{STAGE_LABEL[r.stage]}</span><span>{fmt(r.seconds)}</span></li>)}
      </ul>
      <ResearchEvidencePanel value={research.evidence_stages} hidden={hideEvidence} />
    </details>
  );
}
