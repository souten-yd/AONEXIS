import { Link } from "react-router-dom";
import type { CastSummary } from "../../../api/projectCast";
import { useMachine } from "../../../api/machine";
import { bandParts, type BandPart } from "./castState";

const TONE: Record<BandPart["tone"], string> = {
  review: "text-orange-700 dark:text-orange-300 [text-shadow:0_0_8px_rgba(251,146,60,0.7)]",
  stale: "text-amber-700 dark:text-amber-300",
  warn: "text-orange-700 dark:text-orange-300",
  fail: "text-red-600 dark:text-red-400",
  work: "text-indigo-600 dark:text-indigo-300",
  plain: "text-zinc-500",
};

/** Project Lab の見出しの下の「声と立ち絵」の帯（全体が押せる 1 枚のカード）。人物が 0 人なら出さない。 */
export function CastBand({ project, summary }: { project: string; summary: CastSummary | undefined }) {
  const { link } = useMachine();
  const band = bandParts(summary);
  if (!band) return null;
  return (
    <Link to={link(`/project-lab/${encodeURIComponent(project)}/cast`)} data-testid="cast-band"
      className="mx-2 mb-2 flex min-h-12 shrink-0 items-center gap-x-3 gap-y-0.5 rounded-2xl border border-zinc-200 bg-white px-3 py-1.5 hover:bg-zinc-50 md:mx-3 dark:border-zinc-800 dark:bg-zinc-900 dark:hover:bg-zinc-800">
      <span className="min-w-0 flex-1">
        <span className="flex items-baseline gap-2 text-sm font-semibold"><span aria-hidden>🎙</span>声と立ち絵<span className="tabular-nums font-normal text-zinc-500">{band.count}</span></span>
        {band.parts.length > 0 && (
          <span className="flex flex-wrap gap-x-3 text-xs font-medium">
            {band.parts.map((p) => <span key={p.text} className={TONE[p.tone]}>{p.tone === "review" ? "● " : ""}{p.text}</span>)}
          </span>
        )}
      </span>
      <span aria-hidden className="shrink-0 text-zinc-400">開く ›</span>
    </Link>
  );
}
