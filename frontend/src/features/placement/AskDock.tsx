/** 「聞いてから」の問いに、頼んだその場で 1 押しで答える部品（会話・開発・調査・チーム・試験のどこでも、この 1 つ）。
 *  スマートフォンでは指の届く下の端に、PC では頼む欄のある下の中央に出す。画面を奪わない（後ろは触れる）。問いの文は、サーバーの言葉のまま。
 *  起こしている間は、待ちの帯と「待たずに、いまある力で」。問いの台は asks.ts。 */
import { useQuery } from "@tanstack/react-query";
import { createPortal } from "react-dom";
import { api } from "../../api/client";
import { placementKey, type Placement } from "../../api/placement";
import { MOOD, WakingBar } from "../machines/MachineParts";
import { useAskRows, type AskRow } from "./asks";

const primary = "min-h-12 rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white hover:bg-accent-700 disabled:opacity-50";
const quiet = "min-h-12 rounded-xl border border-zinc-300 px-4 text-sm font-medium hover:border-zinc-400 disabled:opacity-50 dark:border-zinc-600 dark:hover:border-zinc-500";

/** 答えの名前。起こす方は、かかる秒（実績）が分かれば添える。 */
export function askLabels(row: AskRow, wake_s?: number | null): { yes: string; no: string } {
  if (row.ask.what === "outside") return { yes: "送る", no: "やめる" };
  return { yes: wake_s ? `${MOOD.resting.act}（約 ${Math.round(wake_s)} 秒）` : MOOD.resting.act, no: row.held ? "起こさずに、いまある力で" : "起こさない" };
}

export function AskDock() {
  const rows = useAskRows();
  const row = rows[0];
  const waking = row?.ask.what === "wake";
  // 起こすのにかかる秒は、機械の一覧（前に起こした時の実績）から。問いが出た時に 1 回だけ読む
  const { data } = useQuery({ queryKey: placementKey, queryFn: () => api<Placement>("/placement"), enabled: waking, staleTime: 60_000, retry: false });
  if (!row) return null;
  const wake_s = waking ? data?.machines.find((one) => one.id === row.ask.target)?.wake_s : null;
  const labels = askLabels(row, wake_s);
  const busy = row.phase === "sending";
  return createPortal(
    <div data-testid="ask-dock" data-ask={row.ask.what} data-phase={row.phase}
      className="pointer-events-none fixed inset-x-0 bottom-0 z-[58] flex justify-center px-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] md:pb-6">
      {row.phase === "waiting"
        ? <WakingBar name={row.ask.name} left_s={wake_s} onSkip={row.skip} className="pointer-events-auto w-full max-w-xl bg-white shadow-xl dark:bg-zinc-900" />
        : <section role="group" aria-labelledby="ask-dock-text"
          className="pointer-events-auto w-full max-w-xl rounded-2xl border border-zinc-200 bg-white p-4 shadow-xl dark:border-zinc-700 dark:bg-zinc-900">
          <p id="ask-dock-text" role="alert" className="break-words text-sm font-semibold leading-relaxed">{row.ask.text}</p>
          {row.blocked && <p className="mt-1 text-xs leading-relaxed text-zinc-600 dark:text-zinc-300" data-ask-else>{row.blocked}</p>}
          {!row.held && !row.blocked && <p className="mt-1 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">答えた後に、もう一度頼んでください。</p>}
          {rows.length > 1 && <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">ほかに {rows.length - 1} 件、答えを待っています。</p>}
          {/* スマートフォンは縦に積み、「はい」を親指にいちばん近い下へ。PC は横に並べて右へ */}
          <div className="mt-3 flex flex-col gap-2 md:flex-row md:justify-end">
            {row.blocked ? <button type="button" data-ask-close className={quiet} onClick={() => row.answer(false)}>閉じる</button> : <>
              <button type="button" data-ask-no className={quiet} disabled={busy} onClick={() => row.answer(false)}>{labels.no}</button>
              <button type="button" data-ask-yes className={primary} disabled={busy} onClick={() => row.answer(true)}>{labels.yes}</button>
            </>}
          </div>
        </section>}
    </div>, document.body);
}
