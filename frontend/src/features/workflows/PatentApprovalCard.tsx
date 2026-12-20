/** 特許検索の承認カード（2026-12-20 配線の統廃合 S2）。
 *
 * AI が特許を語で探すと、その語は外の検索サービスへ送られる。承認はモデルの引数ではなく、このカードを利用者が押したときだけ付く
 * （サーバーが会話・検索語に結び付けた 1 回きりの承認を持つ）。作りは OpenCode の許可カード（PermissionPrompt）に合わせ、
 * 携帯でも押しやすいよう各ボタンは高さ 44px 以上・幅いっぱいにする。 */
import { useState } from "react";

export interface PatentApproval {
  id: string;
  query: string;
  /** pending / approved / rejected / used / expired */
  status: string;
}

const DONE: Record<string, string> = {
  approved: "承認しました（次の検索で使います）", used: "承認して検索しました", rejected: "拒否しました", expired: "時間切れ（答える前に終わりました）",
};

export function PatentApprovalCard({ item, busy, onAnswer }: {
  item: PatentApproval; busy: boolean; onAnswer: (decision: "approve" | "reject") => Promise<void>;
}) {
  const [sending, setSending] = useState(false);
  const answer = async (decision: "approve" | "reject") => {
    setSending(true);
    try { await onAnswer(decision); } finally { setSending(false); }
  };
  if (item.status !== "pending") {
    const reject = item.status === "rejected";
    return (
      <p className="flex min-w-0 items-center gap-2 px-3 font-mono text-[11px] leading-5 text-zinc-500">
        <span aria-hidden className={`w-2 shrink-0 text-center ${reject ? "text-red-500" : item.status === "expired" ? "text-zinc-400" : "text-emerald-500"}`}>
          {reject ? "✕" : item.status === "expired" ? "–" : "✓"}
        </span>
        <span className="shrink-0">特許検索:</span>
        <code className="min-w-0 truncate font-mono">{item.query}</code>
        <span className="shrink-0">— {DONE[item.status] ?? item.status}</span>
      </p>
    );
  }
  const disabled = sending || busy;
  const options: { decision: "approve" | "reject"; label: string }[] = [
    { decision: "approve", label: "はい（この語を外へ送って検索する）" },
    { decision: "reject", label: "いいえ（検索しない）" },
  ];
  return (
    <div role="alertdialog" aria-label="特許検索の承認" data-testid="patent-approval"
      className="min-w-0 overflow-hidden rounded-lg border border-l-[3px] border-zinc-200 border-l-amber-500 bg-white font-mono shadow-sm dark:border-zinc-800 dark:border-l-amber-400 dark:bg-zinc-900/70">
      <div className="px-3 pb-2 pt-2.5">
        <p className="text-[10px] font-semibold tracking-wider text-amber-600 dark:text-amber-400">承認の確認</p>
        <p className="mt-0.5 font-sans text-sm font-semibold text-zinc-900 dark:text-zinc-50">この検索語を外の特許検索へ送りますか？</p>
        <pre className="mt-2 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-md bg-zinc-100 px-2.5 py-2 text-xs leading-snug text-zinc-800 dark:bg-black/40 dark:text-zinc-100">
          {item.query}
        </pre>
        <p className="mt-1.5 font-sans text-[11px] leading-snug text-zinc-500">案件・自分のアイデアの文章が入っていないか確かめてください。</p>
      </div>
      <div className="flex flex-col border-t border-zinc-100 p-1 dark:border-zinc-800">
        {options.map((option, index) => (
          <button key={option.decision} type="button" disabled={disabled} onClick={() => void answer(option.decision)}
            className={`flex min-h-11 w-full min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-left text-[13px] leading-snug focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/50 disabled:opacity-50 ${
              index === 0
                ? "bg-accent-50 font-semibold text-accent-700 hover:bg-accent-100 dark:bg-accent-500/15 dark:text-accent-300 dark:hover:bg-accent-500/25"
                : "text-zinc-700 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-white/[0.06]"
            }`}>
            <span aria-hidden className="w-3 shrink-0 text-accent-600 dark:text-accent-400">{index === 0 ? "❯" : ""}</span>
            <span className={`shrink-0 ${index === 0 ? "" : "text-zinc-400 dark:text-zinc-500"}`}>{index + 1}.</span>
            <span className="min-w-0 break-words font-sans">{option.label}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
