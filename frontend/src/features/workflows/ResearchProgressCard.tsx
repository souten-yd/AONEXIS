/** Only show denominators from the server, not timers or model confidence. */
import type { ResearchProgress } from "./chatState";

const STAGES = [
  ["strategy", "戦略策定"], ["collection", "情報収集"],
  ["analysis", "要約・分析"], ["verification", "根拠検証"],
] as const;
type Stage = (typeof STAGES)[number][0];
const phases: Record<string, Stage> = {
  preview: "strategy", plan: "strategy", plan_ready: "strategy",
  round: "collection", search: "collection", fetch: "collection", github: "collection",
  notes: "collection", assess: "collection", coverage: "collection", snowball: "collection", snowball_done: "collection",
  synthesize: "analysis", links: "verification", verify: "verification", verify_claims: "verification",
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

export function ResearchProgressCard({ events = [], status, streaming }: {
  events?: readonly ResearchProgress[]; status?: string; streaming?: boolean;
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
  const terminal = status === "canceled" || status === "failed" || status === "interrupted";
  const success = !streaming && status === "completed";
  return (
    <section aria-label="調査の進捗" className="my-1 w-full max-w-xl min-w-0 rounded-xl border border-zinc-200 px-3 py-2 dark:border-zinc-700">
      <h3 className="text-xs font-semibold">調査の進捗</h3>
      <p className="mt-0.5 text-[11px] text-zinc-500">根拠充足率: 未計測</p>
      {seen.get("verification")?.count && (
        <p className="mt-0.5 text-[11px] text-zinc-500">判定数には、根拠を確認できなかったものも含みます。</p>
      )}
      <ol className="mt-2 grid min-w-0 grid-cols-1 gap-x-4 gap-y-1.5 sm:grid-cols-2">
        {STAGES.map(([id, label], idx) => {
          const value = seen.get(id);
          const done = Boolean(value?.complete || (value && (success || STAGES.findIndex(([x]) => x === current) > idx)));
          const active = current === id && Boolean(streaming) && !done;
          const count = value?.count;
          const state = terminal && current === id && !done ? "中断" : done ? (id === "analysis" || id === "verification" ? "工程終了" : "完了") : active ? "実行中" : success ? "未実施" : current === undefined && idx === 0 && streaming ? "開始待ち" : "待機";
          return (
            <li className="min-w-0" key={id} data-research-stage={id}>
              <div className="flex flex-wrap justify-between gap-x-2 text-[11px]"><span>{label}</span>
                <span className="tabular-nums text-zinc-600 dark:text-zinc-300">{count ? `${countPrefix[count.unit] ?? ""}${count.done}/${count.total} ${unitLabels[count.unit]} · ` : ""}{state}</span>
              </div>
              {(count || active) && <progress aria-label={label} className="block h-1.5 w-full accent-accent-500 motion-reduce:transition-none"
                value={count?.done} max={count?.total} />}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
